"""The archive of agendas and minutes the meetings link but the town's data doesn't hold (pipeline/document_archive.py)."""

import copy
import gzip
import io
import json
import sqlite3
import subprocess
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_oldfiles import AGENDA_DOC, EML
from test_wordfile import MINUTES

from pipeline import document_archive as archive
from pipeline import documents, pdftext, wordfile
from pipeline.config import load_config
from pipeline.http import VENDOR_BUSY_KIND, BrowserCheck, FetchError, NetworkBlock, RateLimited, Refused

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=ZoneInfo("America/New_York"))
PREFIX = "gloucester"


def text_pdf(words: str) -> bytes:
    return wordfile.text_pdf([words] * 8, "Test")


AGENDA = text_pdf("Call to order. Approval of the minutes of the previous meeting. Public comment. Adjourn.")
OTHER = text_pdf("Planning Board agenda: the site plan for 12 Main Street, and a hearing on the zoning change.")


class Bucket:
    """The S3 calls the archive makes, kept in a dict."""

    def __init__(self, page_size: int = 1000):
        self.objects = {}
        self.page_size = page_size
        self.fail_puts = False

    def put_object(self, Bucket, Key, Body, ContentType, CacheControl):
        if self.fail_puts:
            raise RuntimeError("bucket unavailable")
        self.objects[Key] = {"body": bytes(Body), "type": ContentType, "cache": CacheControl}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise RuntimeError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key]["body"])}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + self.page_size]
        more = start + self.page_size < len(keys)
        return {"Contents": [{"Key": k, "Size": len(self.objects[k]["body"])} for k in page], "IsTruncated": more,
                **({"NextContinuationToken": str(start + self.page_size)} if more else {})}

    def manifest(self, year: str) -> dict:
        return json.loads(self.objects[f"{PREFIX}/archive/manifests/{year}.json"]["body"])


class Response:
    """An answer, read whole or, asked for with stream, a piece at a time (http.read_limited)."""

    def __init__(self, content: bytes, headers: dict | None = None):
        self.content = content
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, size):
        for i in range(0, len(self.content), size):
            yield self.content[i:i + size]

    def close(self):
        self.closed = True


class Client:
    """The town's site: a file for each address, a FetchError for any other."""

    def __init__(self, files: dict):
        self.files = files
        self.asked = []

    def get(self, url, stream=False):
        self.asked.append(url)
        if url not in self.files:
            raise FetchError(f"{url}: 404")
        if isinstance(self.files[url], Exception):
            raise self.files[url]
        return Response(self.files[url])


@pytest.fixture(autouse=True)
def use_buckets(monkeypatch):
    monkeypatch.delenv("DOCUMENTS_LOCAL", raising=False)
    monkeypatch.delenv("PUBLICK_DRY_RUN", raising=False)
    # No Tesseract unless a test gives it.
    monkeypatch.setattr(archive, "ocr_available", lambda: False)


@pytest.fixture
def bucket(monkeypatch):
    bucket = Bucket()
    monkeypatch.setattr(documents, "make_client", lambda settings: bucket)
    return bucket


def town(since: str = "2026-01-01", **settings) -> dict:
    config = copy.deepcopy(load_config("gloucester"))
    config["storage"] = {"endpoint": "https://account.r2.example", "bucket": "documents",
                         "public_url": "https://files.publick.example/"}
    config["document_archive"] = {"since": since, **settings}
    return config


def meeting(id: str, date: str, **fields) -> dict:
    return {"id": id, "date": date, "body": "City Council", "title": "City Council", **fields}


def store_of(*meetings) -> dict:
    return {m["id"]: m for m in meetings}


def run(config, files, store, tmp_path, max_documents=200, deadline=None, now=NOW, backfilling=False):
    storage = documents.open_documents(config, tmp_path)
    client = Client(files)
    summary = archive.run(config, client, store, archive.ArchiveStore(storage), now, max_documents, deadline,
                          backfilling=backfilling)
    return summary, client


def days(n: int) -> datetime:
    return NOW + timedelta(days=n)


def test_wanted_is_past_meetings_from_since_with_a_link_and_no_document():
    store = store_of(
        meeting("1", "2026-03-02", agenda_url="https://city.example/a1", minutes_url="https://city.example/m1"),
        meeting("2", "2026-05-04", agenda_url="https://city.example/a2", agendas=[{"id": "x", "file": "x.pdf"}]),
        meeting("3", "2025-12-30", agenda_url="https://city.example/a3"),
        meeting("4", "2026-12-10", agenda_url="https://city.example/a4"),
        meeting("5", "2026-06-01", agenda_url="https://city.example/a5", status="cancelled"),
        meeting("6", "2026-07-06"),
    )
    found = archive.wanted(store, "2026-01-01", "2026-12-10")
    assert [(w["meeting"]["id"], w["kind"]) for w in found] == [("1", "minutes"), ("1", "agenda")]
    assert found[0]["key"] == "1|minutes|https://city.example/m1"


def test_a_meetings_unavailable_agenda_link_is_wanted():
    # An agenda its calendar linked that wasn't public before the meeting, kept off the site: the latest one.
    links = {"https://docs.google.com/document/d/old/edit": "2026-03-01T07:00:00-05:00",
             "https://docs.google.com/document/d/new/edit": "2026-03-01T09:00:00-05:00"}
    store = store_of(meeting("1", "2026-03-02", unavailable_links=links),
                     meeting("2", "2026-03-03", agenda_url="https://city.example/a2", unavailable_links=links),
                     meeting("3", "2026-03-04", agendas=[{"id": "x", "file": "x.pdf"}], unavailable_links=links))
    found = archive.wanted(store, "2026-01-01", "2026-12-10")
    assert [(w["meeting"]["id"], w["kind"], w["url"]) for w in found] == [
        ("2", "agenda", "https://city.example/a2"), ("1", "agenda", "https://docs.google.com/document/d/new/edit")]


def test_newest_meetings_first():
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/a{i}") for i in range(1, 6)))
    assert [w["meeting"]["id"] for w in archive.wanted(store, "2026-01-01", "2026-12-10")] == ["5", "4", "3", "2", "1"]


def test_archives_the_pdf_and_its_text_with_a_manifest_for_the_year(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    sha = archive.sha256(AGENDA)
    assert summary["archived"] == 1 and summary["manifests_written"] == ["2026"]
    pdf = bucket.objects[f"{PREFIX}/archive/pdf/{sha}.pdf"]
    assert pdf["body"] == AGENDA and pdf["type"] == "application/pdf" and "immutable" in pdf["cache"]
    text = bucket.objects[f"{PREFIX}/archive/text/{sha}.txt"]["body"].decode()
    assert "Approval of the minutes" in text
    saved = bucket.objects[f"{PREFIX}/archive/manifests/2026.json"]
    assert saved["type"] == "application/json" and saved["cache"] == archive.MANIFEST_CACHE
    manifest = bucket.manifest("2026")
    assert manifest["format"] == "publick-archive" and manifest["town"] == "gloucester" and manifest["year"] == "2026"
    record = manifest["documents"]["1|agenda|https://city.example/a1"]
    assert record["pdf"] == f"pdf/{sha}.pdf" and record["text"] == f"text/{sha}.txt"
    assert record["sha256"] == sha and record["kind"] == "agenda" and record["date"] == "2026-03-02"
    assert record["board"] == "City Council" and record["source_url"] == "https://city.example/a1"
    assert record["text_from"] == "text layer"
    # Nothing in the town's data folder.
    assert not list(tmp_path.rglob("*"))


def test_a_document_posted_as_a_web_page_is_archived_as_its_reader_saves_it(tmp_path, bucket):
    # [page_meetings] page_documents: the agenda is a page of the district's portal, not a file.
    config = town()
    config["page_meetings"] = {"page_documents": r"/view_agenda\.php\?"}
    url = "https://portal.example/school_committee/view_agenda.php?meetingID=592"
    store = store_of(meeting("1", "2026-03-02", agenda_url=url))
    page = b"<html><body><h2>Regular Meeting | Agenda</h2><p>1. Public Comment (3 Minutes):</p></body></html>"
    summary, _ = run(config, {url: page}, store, tmp_path)
    assert summary["archived"] == 1 and not summary["errors"]
    record = bucket.manifest("2026")["documents"][f"1|agenda|{url}"]
    assert record["converted_from"] == "html"
    assert "Public Comment (3 Minutes)" in bucket.objects[f"{PREFIX}/archive/text/{record['sha256']}.txt"]["body"].decode()


def test_a_second_run_downloads_nothing_already_archived(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    written = dict(bucket.objects)
    summary, client = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert client.asked == [] and summary["wanted"] == 0 and summary["manifests_written"] == []
    assert summary["kept"] == 1
    assert bucket.objects == written


def test_a_town_with_nothing_to_archive_gets_one_empty_manifest(tmp_path, bucket):
    # A meeting with nothing linked and nothing held (a held document would be listed with its text).
    store = store_of(meeting("1", "2026-03-02"))
    summary, client = run(town(), {}, store, tmp_path)
    assert client.asked == [] and summary["wanted"] == 0 and summary["done"]
    assert summary["manifests_written"] == ["2026"] and summary["kept"] == 0
    manifest = bucket.manifest("2026")
    assert manifest["documents"] == {} and manifest["failed"] == {} and manifest["town"] == "gloucester"
    # Written once: a later run with nothing to do writes nothing.
    written = dict(bucket.objects)
    assert run(town(), {}, store, tmp_path)[0]["manifests_written"] == [] and bucket.objects == written


def test_the_empty_manifest_is_for_the_newest_past_meetings_year(tmp_path, bucket):
    # Early January, before the new year's first meeting: the year a reader asks for is last year's.
    store = store_of(meeting("1", "2026-12-15"), meeting("2", "2027-01-20"), meeting("3", "2025-11-03"))
    summary, _ = run(town(), {}, store, tmp_path, now=datetime(2027, 1, 3, 9, 0, tzinfo=NOW.tzinfo))
    assert summary["manifests_written"] == ["2026"]


def test_links_left_unasked_mean_no_empty_manifest(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {}, store, tmp_path, max_documents=0)
    assert summary["manifests_written"] == [] and not bucket.objects


def test_a_file_the_town_holds_is_listed_not_uploaded(tmp_path, bucket):
    held = {"id": "77", "file": "77.pdf", "sha256": archive.sha256(AGENDA)}
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"),
                     meeting("2", "2026-03-09", agendas=[held]))
    summary, _ = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert summary["held"] == 1 and summary["archived"] == 0
    assert not any("/archive/pdf/" in k for k in bucket.objects)
    record = bucket.manifest("2026")["documents"]["1|agenda|https://city.example/a1"]
    assert record["held"] == "agendas/77.pdf" and "pdf" not in record
    assert record["held_reason"] == "other_meeting" and summary["held_reasons"] == {"other_meeting": 1}


def test_the_summary_counts_why_each_file_was_one_the_town_holds(tmp_path, bucket):
    agenda = {"id": "77", "file": "77.pdf", "sha256": archive.sha256(AGENDA)}
    minutes = {"id": "78", "file": "78.pdf", "sha256": archive.sha256(OTHER)}
    store = store_of(
        # Its minutes link gives its own agenda.
        meeting("1", "2026-03-02", agendas=[agenda], minutes_url="https://city.example/m1"),
        # Its agenda link gives another meeting's minutes.
        meeting("2", "2026-03-09", agenda_url="https://city.example/a2"),
        meeting("3", "2026-03-16", minutes=[minutes]))
    summary, _ = run(town(), {"https://city.example/m1": AGENDA, "https://city.example/a2": OTHER}, store, tmp_path)
    assert summary["held"] == 2
    assert summary["held_reasons"] == {"other_meeting_other_kind": 1, "own_other_kind": 1}


def test_the_same_file_for_two_meetings_is_uploaded_once(tmp_path, bucket):
    store = store_of(meeting("1", "2025-12-01", agenda_url="https://city.example/a1"),
                     meeting("2", "2026-02-02", agenda_url="https://city.example/a2"))
    summary, _ = run(town(since="2025-01-01"), {"https://city.example/a1": AGENDA, "https://city.example/a2": AGENDA},
                     store, tmp_path)
    assert summary["archived"] == 1 and summary["already_archived"] == 1
    assert summary["manifests_written"] == ["2025", "2026"]
    assert len([k for k in bucket.objects if "/archive/pdf/" in k]) == 1
    older = bucket.manifest("2025")["documents"]["1|agenda|https://city.example/a1"]
    assert older["pdf"] == bucket.manifest("2026")["documents"]["2|agenda|https://city.example/a2"]["pdf"]


def test_a_file_archived_on_an_earlier_run_isnt_uploaded_again(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    store["2"] = meeting("2", "2026-04-06", agenda_url="https://city.example/a2")
    puts = []
    original = bucket.put_object
    bucket.put_object = lambda **kw: (puts.append(kw["Key"]), original(**kw))
    summary, _ = run(town(), {"https://city.example/a2": AGENDA}, store, tmp_path)
    assert summary["already_archived"] == 1 and puts == [f"{PREFIX}/archive/manifests/2026.json"]


def test_a_word_file_is_kept_as_a_pdf(tmp_path, bucket):
    store = store_of(meeting("1", "2026-07-15", minutes_url="https://city.example/m.docx"))
    summary, _ = run(town(), {"https://city.example/m.docx": MINUTES}, store, tmp_path)
    record = bucket.manifest("2026")["documents"]["1|minutes|https://city.example/m.docx"]
    assert summary["archived"] == 1 and record["converted_from"] == "docx"
    assert bucket.objects[f"{PREFIX}/archive/{record['pdf']}"]["body"].startswith(b"%PDF")


def test_a_failed_link_is_tried_again_up_to_max_tries(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/gone"))
    for attempt in range(1, archive.MAX_TRIES + 1):
        summary, client = run(town(), {}, store, tmp_path, now=days(attempt))
        assert client.asked == ["https://city.example/gone"] and summary["failed"] == 1
        failed = bucket.manifest("2026")["failed"]["1|agenda|https://city.example/gone"]
        assert failed["tries"] == attempt and "404" in failed["error"]
        assert summary["done"] is (attempt == archive.MAX_TRIES)
    summary, client = run(town(), {}, store, tmp_path, now=days(9))
    assert client.asked == [] and summary["wanted"] == 0 and summary["given_up"] == 1 and summary["done"]


def test_a_failed_link_waits_before_its_next_try(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/gone"))
    run(town(), {}, store, tmp_path)
    # A run soon after (a backfill run again and again) doesn't spend the link's tries on a site down for the day.
    summary, client = run(town(), {}, store, tmp_path, now=NOW + timedelta(hours=1))
    assert client.asked == [] and summary["retry_later"] == 1 and not summary["done"] and not summary["more_now"]
    assert summary["next_retry_at"] == (NOW + timedelta(hours=archive.RETRY_HOURS)).isoformat(timespec="seconds")
    assert bucket.manifest("2026")["failed"]["1|agenda|https://city.example/gone"]["tries"] == 1
    summary, client = run(town(), {}, store, tmp_path, now=NOW + timedelta(hours=archive.RETRY_HOURS))
    assert client.asked == ["https://city.example/gone"]


def test_a_link_that_works_later_is_archived_and_no_longer_failed(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {}, store, tmp_path)
    summary, _ = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path, now=days(1))
    assert summary["done"]
    manifest = bucket.manifest("2026")
    assert manifest["failed"] == {} and "1|agenda|https://city.example/a1" in manifest["documents"]


def test_a_file_of_a_kind_that_isnt_read_isnt_tried_again(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a.xls"))
    summary, _ = run(town(), {"https://city.example/a.xls": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 an Excel file"},
                     store, tmp_path)
    failed = bucket.manifest("2026")["failed"]["1|agenda|https://city.example/a.xls"]
    assert failed["tries"] == archive.MAX_TRIES and failed["reason"] == "unsupported"
    # Not a failure: unsupported, and the town is done.
    assert summary["failed"] == 0 and summary["unsupported"] == 1 and summary["errors"] == [] and summary["done"]
    summary, client = run(town(), {}, store, tmp_path, now=days(5))
    assert client.asked == [] and summary["unsupported"] == 1 and summary["given_up"] == 0


@pytest.mark.parametrize("content, kind, words", [(AGENDA_DOC, "doc", "BOARD OF SELECTMEN"),
                                                  (EML, "eml", "Call to order")])
def test_an_old_word_file_or_an_email_is_kept_as_a_pdf_of_its_text(tmp_path, bucket, content, kind, words):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a"))
    summary, _ = run(town(), {"https://city.example/a": content}, store, tmp_path)
    record = bucket.manifest("2026")["documents"]["1|agenda|https://city.example/a"]
    assert summary["archived"] == 1 and record["converted_from"] == kind
    assert words in bucket.objects[f"{PREFIX}/archive/{record['text']}"]["body"].decode()


def test_a_file_given_up_as_unreadable_before_doc_was_read_is_tried_once_more(tmp_path, bucket):
    key = "1|agenda|https://city.example/a"
    old = {"tries": archive.MAX_TRIES, "at": NOW.isoformat(), "meeting": "1", "kind": "agenda",
           "error": "https://city.example/a: a file of a kind that isn't read (not a PDF or a Word .docx file)"}
    manifest = {**archive.new_manifest("gloucester", "2026"), "failed": {key: old}}
    bucket.objects[f"{PREFIX}/archive/manifests/2026.json"] = {"body": json.dumps(manifest).encode()}
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a"))
    summary, client = run(town(), {"https://city.example/a": AGENDA_DOC}, store, tmp_path)
    assert client.asked == ["https://city.example/a"] and summary["archived"] == 1 and summary["given_up"] == 0
    # One that's still a file of a kind that isn't read is left as unsupported, and not asked again.
    bucket.objects[f"{PREFIX}/archive/manifests/2026.json"] = {"body": json.dumps(manifest).encode()}
    summary, client = run(town(), {"https://city.example/a": b"\x89PNG\r\n"}, store, tmp_path)
    assert summary["unsupported"] == 1 and bucket.manifest("2026")["failed"][key]["reason"] == "unsupported"
    summary, client = run(town(), {}, store, tmp_path, now=days(5))
    assert client.asked == []


def test_a_sign_in_page_is_a_failed_try(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": b"<html>Sign in</html>"}, store, tmp_path)
    assert bucket.manifest("2026")["failed"]["1|agenda|https://city.example/a1"]["tries"] == 1


def test_stops_at_max_documents_newest_first(tmp_path, bucket):
    files = {f"https://city.example/a{i}": text_pdf(f"Agenda number {i} of the City Council.") for i in range(1, 6)}
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/a{i}") for i in range(1, 6)))
    summary, client = run(town(), files, store, tmp_path, max_documents=2)
    assert client.asked == ["https://city.example/a5", "https://city.example/a4"]
    assert summary["archived"] == 2 and summary["waiting"] == 3
    summary, client = run(town(), files, store, tmp_path, max_documents=2)
    assert client.asked == ["https://city.example/a3", "https://city.example/a2"]


# A deadline far off but finite, so a backfilling run's download cut-off is a real time.
FAR = 1e12


def five_agendas():
    files = {f"https://city.example/a{i}": text_pdf(f"Agenda number {i} of the City Council.") for i in range(1, 6)}
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/a{i}") for i in range(1, 6)))
    return files, store


def test_a_backfilling_town_takes_what_its_hours_fit(tmp_path, bucket):
    # More due (5) than max_documents (2), with hours: as many as the deadline fits, all 5 here.
    files, store = five_agendas()
    summary, client = run(town(), files, store, tmp_path, max_documents=2, deadline=FAR, backfilling=True)
    assert len(client.asked) == 5 and summary["archived"] == 5 and summary["waiting"] == 0
    assert summary["backfill"] is True and summary["max_documents"] == 5


def test_backfill_per_run_bounds_a_backfilling_run(tmp_path, bucket):
    files, store = five_agendas()
    summary, client = run(town(backfill_per_run=3), files, store, tmp_path, max_documents=2, deadline=FAR,
                          backfilling=True)
    assert client.asked == ["https://city.example/a5", "https://city.example/a4", "https://city.example/a3"]
    assert summary["archived"] == 3 and summary["waiting"] == 2 and summary["max_documents"] == 3


def test_backfill_per_run_below_max_documents_keeps_max_documents(tmp_path, bucket):
    files, store = five_agendas()
    summary, client = run(town(backfill_per_run=1), files, store, tmp_path, max_documents=2, deadline=FAR,
                          backfilling=True)
    assert len(client.asked) == 2 and summary["backfill"] is True and summary["max_documents"] == 2


def test_backfill_leaves_the_held_texts_a_share_of_the_time():
    # Backfilling: the downloads stop HELD_SHARE of the time left before the deadline.
    assert archive.backfill({}, 5, 2, 1000.0, now=600.0) == (5, True, 900.0)
    assert archive.backfill({"backfill_per_run": 3}, 5, 2, 1000.0, now=600.0) == (3, True, 900.0)
    # A deadline already past: no time left, none kept.
    assert archive.backfill({}, 5, 2, 1000.0, now=1200.0) == (5, True, 1000.0)
    # Not backfilling (caught up, a limit given, no hours): the limit and the deadline as they are.
    assert archive.backfill({}, 2, 2, 1000.0, now=600.0) == (2, False, 1000.0)
    assert archive.backfill({}, 5, 2, 1000.0, backfilling=False, now=600.0) == (2, False, 1000.0)
    assert archive.backfill({}, 5, 2, None) == (2, False, None)
    # An unbounded deadline stays unbounded, rather than a time no clock passes.
    assert archive.backfill({}, 5, 2, float("inf"), now=600.0) == (5, True, float("inf"))


def test_a_bare_429_costs_its_link_a_try(tmp_path, bucket):
    # One file that answers 429 past the client's retries: the link's error, given up after MAX_TRIES, not the host's.
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": FetchError("HTTP 429", 429)}, store, tmp_path)
    assert summary["failed"] == 1 and summary["refused"] == 0


def test_a_skipped_vendors_links_dont_make_a_town_backfill(tmp_path, bucket, monkeypatch):
    files, store = five_agendas()
    monkeypatch.setattr(archive, "vendor_of", lambda meeting, url: "skipped" if url[-1] in "345" else "city")
    client = Client(files)
    summary = archive.run(town(), client, store, archive.ArchiveStore(documents.open_documents(town(), tmp_path)), NOW,
                          2, FAR, ("skipped",), backfilling=True)
    # 2 due that could be asked for: not more than max_documents.
    assert summary["backfill"] is False and summary["skipped"] == 3


def test_main_backfills_unless_a_limit_is_given(tmp_path, bucket, monkeypatch):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store_of()))
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    monkeypatch.setattr(archive, "load_config", lambda name: town())
    seen = []
    real_run = archive.run
    monkeypatch.setattr(archive, "run", lambda *a, **k: (seen.append(k["backfilling"]), real_run(*a, **k))[1])
    base = ["document_archive", "--town", "gloucester", "--data", str(tmp_path), "--hours", "1"]
    monkeypatch.setattr("sys.argv", base)
    assert archive.main() == 0
    monkeypatch.setattr("sys.argv", [*base, "--max-documents", "5"])
    assert archive.main() == 0
    assert seen == [True, False]


def test_main_writes_its_summary_where_asked(tmp_path, bucket, monkeypatch):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store_of()))
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    monkeypatch.setattr(archive, "load_config", lambda name: town())
    out = tmp_path / "summary.json"
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path),
                                     "--hours", "1", "--summary", str(out)])
    assert archive.main() == 0
    written = json.loads(out.read_text())
    assert written["more_now"] is False and "errors" in written


def test_a_run_sent_sigterm_saves_what_it_archived_and_exits_143(tmp_path, bucket, monkeypatch):
    """A worker stops the run with SIGTERM (a Spot instance taken back): Python's own would end it without saving."""
    import os
    import signal
    monkeypatch.setattr(archive, "SAVE_EVERY", 2)
    files, store = five_agendas()
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    monkeypatch.setattr(archive, "load_config", lambda name: town())
    stopping = Client(files)
    real_get = stopping.get

    def get(url, stream=False):
        if url.endswith("a2"):
            os.kill(os.getpid(), signal.SIGTERM)
        return real_get(url)
    stopping.get = get
    monkeypatch.setattr(archive, "vendor_client", lambda *a, **k: stopping)
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    previous = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit) as stopped:
            archive.main()
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert stopped.value.code == 143
    # What it archived before the signal is saved as it stops, the last since the last save included.
    assert len(bucket.manifest("2026")["documents"]) == 3


def test_an_archive_only_towns_listing_is_read_again_daily_and_kept_as_it_goes(tmp_path, bucket, monkeypatch):
    config = town(since="2025-01-01")
    monkeypatch.setattr(archive, "load_config", lambda name: config)
    earlier = {"format": archive.archive_listing.FORMAT, "listed_from": "2025-01-01", "steps": {}, "links": []}
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: earlier)
    asked, given = [], {}

    def due(listing, since, now, config_, relist_days=None):
        asked.append(relist_days)
        return True

    def list_documents(*args, **kwargs):
        given.update(kwargs)
        return {**earlier, "complete": True}
    monkeypatch.setattr(archive.archive_listing, "due", due)
    monkeypatch.setattr(archive.archive_listing, "list_documents", list_documents)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text("{}")   # no meetings of its own: no daily run
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    assert archive.main() == 0
    assert asked == [archive.archive_listing.ARCHIVE_ONLY_RELIST_DAYS] and given["relist_days"] == asked[0]
    assert given["write"].__func__ is archive.ArchiveStore.write_listing
    # --relist-now (its source has news): every step that ended ok is due tonight.
    entry = tmp_path / "entry.json"
    entry.write_text("{}")
    monkeypatch.setattr(archive, "open_sources", lambda *args: (None, {}))
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path),
                                     "--archive-only", str(entry), "--verify", str(tmp_path / "verify.json"),
                                     "--municipalities", str(tmp_path / "m.csv"), "--relist-now"])
    assert archive.main() == 0 and asked[-1] == 0 and given["relist_days"] == 0
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    # A town with a daily run of its own: never again once done, unless its config says.
    files, store = five_agendas()
    monkeypatch.setattr(archive, "vendor_client", lambda *a, **k: Client(files))
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    assert archive.main() == 0 and asked[-1] is None
    config["document_archive"]["relist_days"] = 14
    assert archive.main() == 0 and asked[-1] == 14


def test_relist_now_is_only_for_a_town_with_no_site(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path),
                                     "--relist-now"])
    with pytest.raises(SystemExit) as stopped:
        archive.main()
    assert stopped.value.code == 2


@pytest.mark.parametrize("value", [0, -1, 1.5, "7", True])
def test_relist_days_must_be_a_whole_number_of_days(value):
    with pytest.raises(ValueError, match="relist_days"):
        archive.relist_days({"relist_days": value}, {})
    assert archive.relist_days({}, {}) == archive.archive_listing.ARCHIVE_ONLY_RELIST_DAYS
    assert archive.relist_days({}, {"1": {}}) is None
    assert archive.relist_days({"relist_days": 3}, {"1": {}}) == 3


def test_no_backfill_without_hours(tmp_path, bucket):
    # A run by hand, without --hours: max_documents.
    files, store = five_agendas()
    summary, client = run(town(), files, store, tmp_path, max_documents=2, backfilling=True)
    assert len(client.asked) == 2 and summary["backfill"] is False and summary["max_documents"] == 2


def test_no_backfill_with_a_given_limit(tmp_path, bucket):
    # --max-documents given: main() passes backfilling=False (test_main_backfills_unless_a_limit_is_given), and
    # the limit is kept.
    files, store = five_agendas()
    summary, client = run(town(), files, store, tmp_path, max_documents=2, deadline=FAR)
    assert len(client.asked) == 2 and summary["backfill"] is False


def test_a_caught_up_town_keeps_max_documents(tmp_path, bucket):
    # No more due than max_documents: not backfilling.
    files, store = five_agendas()
    summary, client = run(town(), files, store, tmp_path, max_documents=5, deadline=FAR, backfilling=True)
    assert len(client.asked) == 5 and summary["backfill"] is False and summary["max_documents"] == 5


@pytest.mark.parametrize("value", [-1, 1.5, "100", True])
def test_backfill_per_run_must_be_a_whole_number(value):
    with pytest.raises(ValueError, match="backfill_per_run"):
        archive.backfill_per_run({"backfill_per_run": value})
    assert archive.backfill_per_run({}) == 0


def test_stops_at_a_deadline_already_past(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, client = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path, deadline=0.0)
    assert client.asked == [] and summary["waiting"] == 1 and summary["manifests_written"] == []


def test_a_bucket_that_refuses_a_file_stops_the_run_and_keeps_what_it_saved(tmp_path, bucket):
    third = text_pdf("Conservation Commission minutes: the wetlands hearing on Lincoln Street, continued.")
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"),
                     meeting("2", "2026-02-02", agenda_url="https://city.example/a2"),
                     meeting("3", "2026-01-05", agenda_url="https://city.example/a3"))
    original = bucket.put_object

    def put_object(**kw):
        # The second document's PDF is refused; the bucket takes everything else.
        if kw["Key"].endswith(f"{archive.sha256(OTHER)}.pdf"):
            raise RuntimeError("bucket unavailable")
        return original(**kw)

    bucket.put_object = put_object
    files = {"https://city.example/a1": AGENDA, "https://city.example/a2": OTHER, "https://city.example/a3": third}
    summary, client = run(town(), files, store, tmp_path)
    assert client.asked == ["https://city.example/a1", "https://city.example/a2"] and summary["waiting"] == 2
    assert "could not save archive/pdf" in summary["errors"][0] and summary["manifests_written"] == ["2026"]
    assert list(bucket.manifest("2026")["documents"]) == ["1|agenda|https://city.example/a1"]


def test_manifests_are_saved_as_the_run_goes(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "SAVE_EVERY", 2)
    files = {f"https://city.example/a{i}": text_pdf(f"Agenda number {i} of the City Council.") for i in range(1, 6)}
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/a{i}") for i in range(1, 6)))
    saved = []
    original = bucket.put_object

    def put_object(**kw):
        if "/manifests/" in kw["Key"] and not kw["Key"].endswith("/index.json"):
            saved.append(len(json.loads(kw["Body"])["documents"]))
        return original(**kw)

    bucket.put_object = put_object
    run(town(), files, store, tmp_path)
    assert saved == [2, 4, 5]


def test_a_job_stopped_partway_keeps_what_it_saved(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "SAVE_EVERY", 2)
    files = {f"https://city.example/a{i}": text_pdf(f"Agenda number {i} of the City Council.") for i in range(1, 6)}
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/a{i}") for i in range(1, 6)))
    stopping = Client(files)
    real_get = stopping.get

    def get(url, stream=False):
        if url.endswith("a2"):
            raise KeyboardInterrupt  # the job's instance taken away mid-run
        return real_get(url)

    stopping.get = get
    with pytest.raises(KeyboardInterrupt):
        archive.run(town(), stopping, store, archive.ArchiveStore(documents.open_documents(town(), tmp_path)), NOW, 200)
    # What it archived before it stopped is saved as it stops, the last two since the last save included.
    assert len(bucket.manifest("2026")["documents"]) == 3
    summary, client = run(town(), files, store, tmp_path)
    assert client.asked == ["https://city.example/a2", "https://city.example/a1"]
    assert summary["done"]


def test_a_host_that_refuses_the_reader_isnt_asked_again_in_the_run(tmp_path, bucket):
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://blocked.example/a{i}") for i in range(1, 4)),
                     meeting("9", "2026-01-15", agenda_url="https://city.example/a9"))
    files = {f"https://blocked.example/a{i}": NetworkBlock("blocked", 403, "network_block") for i in range(1, 4)}
    files["https://city.example/a9"] = AGENDA
    summary, client = run(town(), files, store, tmp_path)
    assert client.asked == ["https://blocked.example/a3", "https://city.example/a9"]
    assert summary["refused"] == 3 and summary["archived"] == 1 and not summary["done"]
    # No try is charged: the next run asks again.
    assert bucket.manifest("2026")["failed"] == {}
    summary, client = run(town(), {"https://blocked.example/a3": BrowserCheck("check", 403)}, store, tmp_path)
    assert client.asked == ["https://blocked.example/a3"]


@pytest.mark.parametrize("refusal", [Refused("lane refused", 403), FetchError("no turn", None, VENDOR_BUSY_KIND),
                                     RateLimited("asked for no requests", 429)])
def test_a_refused_lane_or_a_busy_vendor_costs_no_try(tmp_path, bucket, refusal):
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://busy.example/a{i}") for i in range(1, 4)))
    summary, client = run(town(), {f"https://busy.example/a{i}": refusal for i in range(1, 4)}, store, tmp_path)
    assert client.asked == ["https://busy.example/a3"] and summary["refused"] == 3
    assert summary["manifests_written"] == [] and not summary["done"]


def test_a_host_that_cant_be_reached_costs_one_link_a_try(tmp_path, bucket):
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://down.example/a{i}") for i in range(1, 4)))
    files = {f"https://down.example/a{i}": FetchError("timed out", None, "timeout") for i in range(1, 4)}
    summary, client = run(town(), files, store, tmp_path)
    assert client.asked == ["https://down.example/a3"] and summary["failed"] == 1 and summary["unreachable"] == 2
    assert list(bucket.manifest("2026")["failed"]) == ["3|agenda|https://down.example/a3"]


def test_a_file_that_breaks_its_conversion_is_a_failed_try_not_the_end_of_the_run(tmp_path, bucket, monkeypatch):
    def broken(content):
        raise ValueError("a font the PDF writer can't take")

    monkeypatch.setattr(wordfile, "to_pdf", broken)
    store = store_of(meeting("1", "2026-07-15", minutes_url="https://city.example/m.docx"),
                     meeting("2", "2026-07-01", agenda_url="https://city.example/a2"))
    summary, _ = run(town(), {"https://city.example/m.docx": MINUTES, "https://city.example/a2": AGENDA}, store, tmp_path)
    assert summary["failed"] == 1 and summary["archived"] == 1
    failed = bucket.manifest("2026")["failed"]["1|minutes|https://city.example/m.docx"]
    assert failed["tries"] == 1 and failed["error"].startswith("ValueError:")


def test_stops_at_the_deadline_partway(tmp_path, bucket, monkeypatch):
    files = {f"https://city.example/a{i}": text_pdf(f"Agenda number {i} of the City Council.") for i in range(1, 4)}
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/a{i}") for i in range(1, 4)))
    times = {"now": 0.0}
    monkeypatch.setattr(archive, "clock", lambda: times["now"])
    storage = archive.ArchiveStore(documents.open_documents(town(), tmp_path))
    client = Client(files)
    real_get = client.get

    def slow_get(url, stream=False):
        times["now"] += 100.0  # each download takes a while
        return real_get(url)

    client.get = slow_get
    summary = archive.run(town(), client, store, storage, NOW, 200, deadline=50.0)
    assert client.asked == ["https://city.example/a3"] and summary["waiting"] == 2
    assert summary["more_now"] and not summary["done"]
    assert list(bucket.manifest("2026")["documents"]) == ["3|agenda|https://city.example/a3"]


def test_a_real_run_never_reads_a_dry_runs_manifest(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    leftover = tmp_path / "meetings" / "archive" / "manifests" / "2026.json"
    leftover.parent.mkdir(parents=True)
    fake = archive.new_manifest("gloucester", "2026")
    fake["documents"]["9|agenda|https://city.example/a9"] = {"sha256": "x", "pdf": "pdf/never-uploaded.pdf"}
    leftover.write_text(json.dumps(fake))
    bucket.objects[f"{PREFIX}/archive/manifests/2026.json"] = {"body": json.dumps(
        archive.new_manifest("gloucester", "2026")).encode()}
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert list(bucket.manifest("2026")["documents"]) == ["1|agenda|https://city.example/a1"]


def test_manifests_are_listed_page_by_page(tmp_path, bucket):
    bucket.page_size = 1
    for year in ("2024", "2025", "2026"):
        bucket.objects[f"{PREFIX}/archive/manifests/{year}.json"] = {"body": b"{}"}
    bucket.objects[f"{PREFIX}/archive/manifests/notes.txt"] = {"body": b""}
    storage = documents.open_documents(town(), tmp_path)
    assert archive.ArchiveStore(storage).manifest_years() == ["2024", "2025", "2026"]


def test_a_scan_is_read_by_tesseract_where_there_is_one(tmp_path, bucket, monkeypatch):
    scan = wordfile.text_pdf([""], "Scanner")
    monkeypatch.setattr(archive, "ocr", lambda pdf: ("Minutes of the Board of Health, read from the scan.", 1, 1))
    store = store_of(meeting("1", "2026-03-02", minutes_url="https://city.example/m1"))
    summary, _ = run(town(), {"https://city.example/m1": scan}, store, tmp_path)
    record = bucket.manifest("2026")["documents"]["1|minutes|https://city.example/m1"]
    assert summary["ocr"] == 1 and record["text_from"] == "ocr" and "ocr_pages" not in record
    assert bucket.objects[f"{PREFIX}/archive/{record['text']}"]["body"].startswith(b"Minutes of the Board")


def test_a_scan_without_tesseract_is_kept_without_text(tmp_path, bucket):
    scan = wordfile.text_pdf([""], "Scanner")
    store = store_of(meeting("1", "2026-03-02", minutes_url="https://city.example/m1"))
    summary, _ = run(town(), {"https://city.example/m1": scan}, store, tmp_path)
    record = bucket.manifest("2026")["documents"]["1|minutes|https://city.example/m1"]
    assert summary["no_text"] == 1 and record["text"] is None and record["pdf"]


def test_a_scan_read_only_in_part_says_how_much(tmp_path, bucket, monkeypatch):
    scan = wordfile.text_pdf([""], "Scanner")
    monkeypatch.setattr(archive, "ocr", lambda pdf: ("The first pages of the minutes.", 12, 40))
    store = store_of(meeting("1", "2026-03-02", minutes_url="https://city.example/m1"))
    run(town(), {"https://city.example/m1": scan}, store, tmp_path)
    assert bucket.manifest("2026")["documents"]["1|minutes|https://city.example/m1"]["ocr_pages"] == [12, 40]


def test_ocr_reads_a_rendered_page_and_stops_at_its_time(monkeypatch):
    monkeypatch.undo()
    if not archive.ocr_available():
        pytest.skip("no Tesseract here")
    pdf = pdftext.read(wordfile.text_pdf(["The Board of Health met on Tuesday."] * 2, "Test"))
    text, read, pages = archive.ocr(pdf)
    assert "Board of Health" in text and read == pages == 1
    long = pdftext.read(wordfile.text_pdf(["The Board of Health met on Tuesday.\n" * 60] * 3, "Test"))
    total = archive.page_count(long)
    assert total > 1
    assert archive.ocr(long, seconds=0) == (None, 0, total)


def test_ocr_stops_at_its_time_and_gives_the_pdfs_pages(monkeypatch):
    long = pdftext.read(wordfile.text_pdf(["The Board of Health met on Tuesday.\n" * 60] * 3, "Test"))
    total = archive.page_count(long)
    monkeypatch.setattr(archive, "OCR_PAGES", 2)
    monkeypatch.setattr(archive, "ocr_available", lambda: True)
    times = {"now": 0.0}
    monkeypatch.setattr(archive, "clock", lambda: times["now"])

    def fake_run(command, **kwargs):
        if command[0] == "pdftoppm":
            Path(command[-1] + ".png").write_bytes(b"png")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        times["now"] += 200.0  # each page takes 200 s of the 300 s
        return subprocess.CompletedProcess(command, 0, b"Page text", b"")

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    assert archive.ocr(long) == ("Page text\n\nPage text", 2, total)
    times["now"] = 0.0
    assert archive.ocr(long, seconds=150) == ("Page text", 1, total)


def test_ocr_passes_over_a_page_tesseract_cant_read(monkeypatch):
    long = pdftext.read(wordfile.text_pdf(["The Board of Health met on Tuesday.\n" * 60] * 3, "Test"))
    monkeypatch.setattr(archive, "ocr_available", lambda: True)
    pages = iter(["bad", "Second page"])

    def fake_run(command, **kwargs):
        if command[0] == "pdftoppm":
            Path(command[-1] + ".png").write_bytes(b"png")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        text = next(pages)
        if text == "bad":
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, text.encode(), b"")

    monkeypatch.setattr(archive, "OCR_PAGES", 2)
    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    text, read, total = archive.ocr(long)
    assert text == "Second page" and read == 1


def test_a_dry_run_keeps_what_it_would_save_in_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLICK_DRY_RUN", "1")
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    sha = archive.sha256(AGENDA)
    assert summary["archived"] == 1
    kept = tmp_path / "meetings" / "archive"
    manifest = json.loads((kept / "manifests" / "2026.json").read_text())
    assert manifest["documents"]["1|agenda|https://city.example/a1"]["pdf"] == f"pdf/{sha}.pdf"
    assert (kept / "pdf" / f"{sha}.pdf").read_bytes() == AGENDA and (kept / "text" / f"{sha}.txt").exists()


def test_a_town_without_its_meetings_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(archive, "load_config", lambda town: town_config)
    town_config = town()
    monkeypatch.setattr("sys.argv", ["document_archive", "--data", str(tmp_path)])
    assert archive.main() == 1
    assert "No meetings/meetings.json" in capsys.readouterr().out


def test_vendors_held_back_wait_and_leave_the_town_not_done(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://go.boardbook.example/a1", source="boardbook"),
                     meeting("2", "2026-02-20", agenda_url="https://Files.Town.example/a2", source="page"),
                     meeting("3", "2026-02-02", agenda_url="https://city.example/a3", source="agendacenter"))
    storage = archive.ArchiveStore(documents.open_documents(town(), tmp_path))
    client = Client({"https://city.example/a3": AGENDA})
    summary = archive.run(town(), client, store, storage, NOW, 200, skip_vendors=("boardbook", "files.town.example"))
    assert client.asked == ["https://city.example/a3"] and summary["skipped"] == 2 and not summary["done"]


def test_a_links_vendor_is_its_readers_or_its_host():
    assert archive.vendor_of({"source": "drive"}, "https://drive.google.com/x") == "google-drive"
    assert archive.vendor_of({"source": "page"}, "https://Docs.District.example/a.pdf") == "docs.district.example"
    assert archive.vendor_of({"source": "agendacenter"}, "https://city.example/a") == "city.example"
    assert archive.vendor_of({}, "https://city.example/a") == "city.example"


def test_a_link_to_a_laserfiche_viewer_is_downloaded_from_its_file(tmp_path, bucket):
    viewer = "https://portal.laserfiche.com/Portal/DocView.aspx?id=373817&repo=r-013b6fdc"
    file = "https://portal.laserfiche.com/Portal/ElectronicFile.aspx?docid=373817&repo=r-013b6fdc"
    store = store_of(meeting("1", "2026-03-01", agenda_url=viewer))
    summary, client = run(town(), {file: AGENDA}, store, tmp_path)
    assert client.asked == [file] and summary["archived"] == 1
    # Listed under the meeting's own link, the town's address for it.
    assert bucket.manifest("2026")["documents"][f"1|agenda|{viewer}"]["source_url"] == viewer


def test_any_other_link_is_downloaded_as_it_is():
    for url in ("https://city.example/AgendaCenter/ViewFile/Agenda/_03052026-3827",
                "https://portal.laserfiche.com/Portal/Browse.aspx?id=1&repo=r-1",
                "https://portal.laserfiche.com/Portal/DocView.aspx?repo=r-1"):
        assert archive.file_link(url) == url


def test_a_laserfiche_link_the_towns_reader_doesnt_download_isnt_asked_for(tmp_path, bucket):
    viewer = "https://portal.laserfiche.com/Portal/DocView.aspx?id=373817&repo=r-013b6fdc"
    config = town()
    config["laserfiche_meetings"] = {"download": False}
    store = store_of(meeting("1", "2026-03-01", minutes_url=viewer),
                     meeting("2", "2026-03-02", agenda_url="https://city.example/a2"))
    summary, client = run(config, {"https://city.example/a2": AGENDA}, store, tmp_path)
    assert client.asked == ["https://city.example/a2"]
    assert summary["linked_only"] == 1 and summary["archived"] == 1 and summary["done"]


# The documents the town's data holds: listed with their text.

HELD_SHA = archive.sha256(OTHER)


def held_meeting(id="9", date="2026-03-09", kind_field="agendas", file="9.pdf", sha=HELD_SHA, **fields):
    return meeting(id, date, **{kind_field: [{"id": id, "file": file, "sha256": sha,
                                              "source_url": f"https://city.example/{file}"}]}, **fields)


def run_held(config, store, tmp_path, records=None, max_texts=None, deadline=None, now=NOW):
    storage = documents.open_documents(config, tmp_path)
    return archive.run(config, Client({}), store, archive.ArchiveStore(storage), now, 200, deadline,
                       records=(records or {}).get, max_texts=max_texts)


@pytest.fixture(autouse=True)
def held_files_from_the_bucket(monkeypatch, request):
    """The town's own files read from the fake bucket, where the archive reads them from their public address."""
    if "bucket" not in request.fixturenames:
        return

    def read_held(self, folder, name):
        key = f"{PREFIX}/{folder}/{name}"
        bucket = request.getfixturevalue("bucket")
        if key not in bucket.objects:
            raise FetchError(f"{key}: 404")
        return bucket.objects[key]["body"]
    monkeypatch.setattr(archive.ArchiveStore, "read_held", read_held)


def put_held(bucket, folder, file, content):
    bucket.objects[f"{PREFIX}/{folder}/{file}"] = {"body": content, "type": "application/pdf", "cache": ""}


class Session:
    def __init__(self, status, body=b"%PDF"):
        self.status, self.body, self.asked, self.headers = status, body, [], {}

    def get(self, url, timeout):
        self.asked.append(url)
        return type("R", (), {"status_code": self.status, "content": self.body})()


def test_a_held_file_is_read_from_its_public_address(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "make_client", lambda settings: Bucket())
    store = archive.ArchiveStore(documents.open_documents(town(), tmp_path), "UA")
    store._session = Session(200)
    assert store.read_held("agendas", "9.pdf") == b"%PDF"
    assert store._session.asked == ["https://files.publick.example/gloucester/agendas/9.pdf"]
    store._session = Session(404)
    with pytest.raises(FetchError):
        store.read_held("agendas", "9.pdf")


def test_held_documents_are_each_meetings_latest_from_since_upcoming_included():
    older = {"id": "a", "file": "a.pdf", "sha256": "1" * 64}
    newer = {"id": "b", "file": "b.pdf", "sha256": "2" * 64}
    store = store_of(meeting("1", "2026-03-02", agendas=[older, newer], minutes=[{"id": "m", "file": "m.pdf"}]),
                     meeting("2", "2025-12-30", agendas=[older]),
                     meeting("3", "2026-12-20", agendas=[older]))
    found = archive.held_documents(store, "2026-01-01")
    assert [(h["meeting"]["id"], h["kind"], h["doc"]["id"]) for h in found] == [("3", "agenda", "a"),
                                                                                ("1", "agenda", "b")]
    assert found[1]["key"] == "1|agenda|held" and found[1]["field"] == "agendas"


def test_a_held_documents_text_comes_from_its_summary_record_without_reading_the_pdf(tmp_path, bucket):
    store = store_of(held_meeting())
    record = {"transcript": "Planning Board agenda, laid out.", "transcript_source": "pdf"}
    summary = run_held(town(), store, tmp_path, records={HELD_SHA: record})
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert entry["held"] == "agendas/9.pdf" and entry["text_from"] == "layout" and "pdf" not in entry
    assert entry["sha256"] == HELD_SHA and entry["source_url"] == "https://city.example/9.pdf"
    assert bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"] == b"Planning Board agenda, laid out."
    assert summary["held_text"] == 1 and summary["held_read"] == 0


def test_a_records_text_layer_is_used_where_it_has_enough_letters(tmp_path, bucket):
    store = store_of(held_meeting())
    record = {"plain_text": "Site plan for 12 Main Street. " * 20}
    run_held(town(), store, tmp_path, records={HELD_SHA: record})
    assert bucket.manifest("2026")["documents"]["9|agenda|held"]["text_from"] == "text layer"


def test_a_held_document_without_a_record_is_read_from_the_towns_file(tmp_path, bucket):
    put_held(bucket, "agendas", "9.pdf", OTHER)
    summary = run_held(town(), store_of(held_meeting()), tmp_path)
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert summary["held_read"] == 1 and entry["text_from"] == "text layer"
    assert b"12 Main Street" in bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"]


def test_a_held_scan_is_read_by_ocr_before_a_language_models_reading(tmp_path, bucket, monkeypatch):
    put_held(bucket, "minutes", "9.pdf", wordfile.text_pdf([""], "Scanner"))
    monkeypatch.setattr(archive, "ocr", lambda pdf: ("Minutes, read by Tesseract.", 1, 1))
    record = {"transcript": "Minutes, read by a model.", "transcript_source": "ai", "plain_text": ""}
    summary = run_held(town(), store_of(held_meeting(kind_field="minutes")), tmp_path, records={HELD_SHA: record})
    entry = bucket.manifest("2026")["documents"]["9|minutes|held"]
    assert entry["text_from"] == "ocr" and summary["held_ocr"] == 1
    assert bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"] == b"Minutes, read by Tesseract."


def test_a_language_models_reading_is_kept_only_where_ocr_reads_nothing(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "ocr", lambda pdf: (None, 1, 1))
    put_held(bucket, "minutes", "9.pdf", wordfile.text_pdf([""], "Scanner"))
    record = {"transcript": "Minutes, read by a model.", "transcript_source": "ai", "plain_text": ""}
    summary = run_held(town(), store_of(held_meeting(kind_field="minutes")), tmp_path, records={HELD_SHA: record})
    entry = bucket.manifest("2026")["documents"]["9|minutes|held"]
    assert entry["text_from"] == "language model" and summary["held_model"] == 1
    assert bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"] == b"Minutes, read by a model."


def test_a_held_scan_with_no_reading_is_listed_without_text_and_not_read_again(tmp_path, bucket):
    put_held(bucket, "minutes", "9.pdf", wordfile.text_pdf([""], "Scanner"))
    store = store_of(held_meeting(kind_field="minutes"))
    summary = run_held(town(), store, tmp_path)
    entry = bucket.manifest("2026")["documents"]["9|minutes|held"]
    assert entry["text"] is None and summary["held_no_text"] == 1
    assert run_held(town(), store, tmp_path)["held_read"] == 0


def test_held_texts_already_listed_arent_read_again_and_a_new_version_is(tmp_path, bucket):
    put_held(bucket, "agendas", "9.pdf", OTHER)
    store = store_of(held_meeting())
    run_held(town(), store, tmp_path)
    again = run_held(town(), store, tmp_path)
    assert again["held_read"] == 0 and again["manifests_written"] == []
    put_held(bucket, "agendas", "9b.pdf", AGENDA)
    store["9"]["agendas"].append({"id": "9b", "file": "9b.pdf", "sha256": archive.sha256(AGENDA)})
    assert run_held(town(), store, tmp_path)["held_read"] == 1
    assert bucket.manifest("2026")["documents"]["9|agenda|held"]["sha256"] == archive.sha256(AGENDA)


def test_a_held_file_the_archive_already_read_reuses_its_text(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": OTHER}, store, tmp_path)
    store["9"] = held_meeting()
    summary = run_held(town(), store, tmp_path)
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert summary["held_read"] == 0 and entry["text"] == f"text/{HELD_SHA}.txt"


def test_held_reads_stop_at_max_texts_and_say_more_is_left(tmp_path, bucket):
    for i in range(3):
        put_held(bucket, "agendas", f"{i}.pdf", text_pdf(f"Agenda number {i} of the Planning Board, with items."))
    store = store_of(*(held_meeting(str(i), f"2026-03-0{i + 1}", file=f"{i}.pdf",
                                    sha=archive.sha256(text_pdf(f"Agenda number {i} of the Planning Board, with items.")))
                       for i in range(3)))
    summary = run_held(town(), store, tmp_path, max_texts=2)
    assert summary["held_read"] == 2 and summary["held_waiting"] == 1 and summary["more_now"]
    assert sorted(bucket.manifest("2026")["documents"]) == ["1|agenda|held", "2|agenda|held"]


def test_a_held_file_that_cant_be_read_is_a_try_and_waits(tmp_path, bucket):
    store = store_of(held_meeting())
    summary = run_held(town(), store, tmp_path)
    failed = bucket.manifest("2026")["failed"]["9|agenda|held"]
    assert summary["held_failed"] == 1 and failed["tries"] == 1
    assert run_held(town(), store, tmp_path)["held_failed"] == 0  # not due again yet
    put_held(bucket, "agendas", "9.pdf", OTHER)
    later = run_held(town(), store, tmp_path, now=NOW + timedelta(hours=archive.RETRY_HOURS))
    assert later["held_text"] == 1 and "9|agenda|held" not in bucket.manifest("2026")["failed"]


def test_held_texts_stop_at_the_deadline(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "clock", lambda: 100.0)
    summary = run_held(town(), store_of(held_meeting()), tmp_path, deadline=50.0)
    assert summary["held_waiting"] == 1 and summary["held_text"] == 0


def test_summary_record_reads_the_towns_summaries(tmp_path):
    (tmp_path / "summaries").mkdir()
    (tmp_path / "summaries" / f"{HELD_SHA}.json").write_text('{"plain_text": "x"}')
    (tmp_path / "summaries" / f"{'e' * 64}.json").write_text("not json")
    assert archive.summary_record(tmp_path, HELD_SHA) == {"plain_text": "x"}
    assert archive.summary_record(tmp_path, "e" * 64) is None and archive.summary_record(tmp_path, "f" * 64) is None


def test_a_new_version_of_a_held_file_given_up_is_read(tmp_path, bucket):
    store = store_of(held_meeting())
    for n in range(archive.MAX_TRIES):
        run_held(town(), store, tmp_path, now=NOW + timedelta(hours=archive.RETRY_HOURS * n))
    late = NOW + timedelta(hours=archive.RETRY_HOURS * archive.MAX_TRIES)
    given_up = run_held(town(), store, tmp_path, now=late)
    assert given_up["held_given_up"] == 1 and given_up["held_read"] == 0
    put_held(bucket, "agendas", "9b.pdf", AGENDA)
    store["9"]["agendas"].append({"id": "9b", "file": "9b.pdf", "sha256": archive.sha256(AGENDA)})
    assert run_held(town(), store, tmp_path, now=late)["held_text"] == 1


def test_a_documents_host_thats_down_costs_no_try_and_stops_the_reads(tmp_path, bucket, monkeypatch):
    asked = []

    def down(self, folder, name):
        asked.append(name)
        raise archive.HostDown("files host: ConnectTimeout", kind="timeout")
    monkeypatch.setattr(archive.ArchiveStore, "read_held", down)
    store = store_of(held_meeting("1", "2026-03-02", file="1.pdf", sha="1" * 64),
                     held_meeting("2", "2026-03-03", file="2.pdf", sha="2" * 64))
    summary = run_held(town(), store, tmp_path)
    assert asked == ["2.pdf"] and summary["held_host_down"] == 2 and not summary["done"]
    assert not summary["more_now"] and f"{PREFIX}/archive/manifests/2026.json" not in bucket.objects


def test_read_held_tells_a_missing_file_from_a_host_thats_down(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "make_client", lambda settings: Bucket())
    store = archive.ArchiveStore(documents.open_documents(town(), tmp_path), "UA")
    for status in (404, 403, 503):
        store._session = Session(status)
        with pytest.raises(FetchError) as raised:
            store.read_held("agendas", "9.pdf")
        assert not isinstance(raised.value, archive.HostDown) and raised.value.status == status

    class Down(Session):
        def get(self, url, timeout):
            raise archive.requests.ConnectionError("no route")
    store._session = Down(0)
    with pytest.raises(archive.HostDown):
        store.read_held("agendas", "9.pdf")


def test_a_held_scan_without_text_is_read_again_once_its_summary_has_a_reading(tmp_path, bucket):
    put_held(bucket, "minutes", "9.pdf", wordfile.text_pdf([""], "Scanner"))
    store = store_of(held_meeting(kind_field="minutes"))
    records = {}
    run_held(town(), store, tmp_path, records=records)
    assert bucket.manifest("2026")["documents"]["9|minutes|held"]["text"] is None
    records[HELD_SHA] = {"transcript": "Minutes, read by a model.", "transcript_source": "ai"}
    summary = run_held(town(), store, tmp_path, records=records)
    assert summary["held_model"] == 1
    assert bucket.manifest("2026")["documents"]["9|minutes|held"]["text_from"] == "language model"


def test_texts_that_cost_no_read_are_listed_past_the_cap_and_the_deadline(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "clock", lambda: 100.0)
    store = store_of(held_meeting("1", "2026-03-02", file="1.pdf", sha="1" * 64),
                     held_meeting("2", "2026-03-03", file="2.pdf", sha="2" * 64))
    records = {"1" * 64: {"transcript": "Agenda one.", "transcript_source": "pdf"}}
    summary = run_held(town(), store, tmp_path, records=records, max_texts=0, deadline=50.0)
    assert summary["held_text"] == 1 and summary["held_waiting"] == 1 and summary["more_now"]
    assert list(bucket.manifest("2026")["documents"]) == ["1|agenda|held"]


def test_held_entries_of_meetings_no_longer_held_are_let_go(tmp_path, bucket):
    store = store_of(held_meeting(), held_meeting("8", "2025-12-29", file="8.pdf", sha="8" * 64))
    records = {HELD_SHA: {"transcript": "Agenda.", "transcript_source": "pdf"},
               "8" * 64: {"transcript": "Agenda.", "transcript_source": "pdf"}}
    run_held(town(since="2025-01-01"), store, tmp_path, records=records)
    store["8"]["date"] = "2026-01-05"
    del store["9"]
    run_held(town(since="2025-01-01"), store, tmp_path, records=records)
    assert "8|agenda|held" not in bucket.manifest("2025")["documents"]
    assert list(bucket.manifest("2026")["documents"]) == ["8|agenda|held"]


def test_a_file_that_keeps_failing_is_a_try_and_doesnt_hold_up_the_others(tmp_path, bucket, monkeypatch):
    put_held(bucket, "agendas", "1.pdf", OTHER)

    def read(self, folder, name):
        if name == "2.pdf":
            raise FetchError("files host: it answered 403", status=403)
        return bucket.objects[f"{PREFIX}/{folder}/{name}"]["body"]
    monkeypatch.setattr(archive.ArchiveStore, "read_held", read)
    store = store_of(held_meeting("1", "2026-03-02", file="1.pdf", sha=HELD_SHA),
                     held_meeting("2", "2026-03-03", file="2.pdf", sha="2" * 64))
    summary = run_held(town(), store, tmp_path)
    assert summary["held_text"] == 1 and summary["held_failed"] == 1
    assert not summary["done"] and summary["next_retry_at"] is not None
    assert bucket.manifest("2026")["failed"]["2|agenda|held"]["tries"] == 1


def test_reads_stop_after_failures_in_a_row(tmp_path, bucket, monkeypatch):
    asked = []

    def read(self, folder, name):
        asked.append(name)
        raise FetchError("files host: it answered 503", status=503)
    monkeypatch.setattr(archive.ArchiveStore, "read_held", read)
    store = store_of(*(held_meeting(str(i), f"2026-03-{i + 10}", file=f"{i}.pdf", sha=str(i) * 64) for i in range(8)))
    summary = run_held(town(), store, tmp_path)
    assert len(asked) == archive.HELD_FAILURES_IN_A_ROW and summary["held_host_down"] == 8 - len(asked)


def test_a_bucket_that_refuses_a_text_leaves_the_rest_waiting(tmp_path, bucket):
    store = store_of(held_meeting("1", "2026-03-02", file="1.pdf", sha="1" * 64),
                     held_meeting("2", "2026-03-03", file="2.pdf", sha="2" * 64))
    records = {s * 64: {"transcript": "Agenda.", "transcript_source": "pdf"} for s in "12"}
    bucket.fail_puts = True
    summary = run_held(town(), store, tmp_path, records=records)
    assert summary["held_waiting"] == 2 and summary["more_now"] and not summary["done"] and summary["errors"]


def test_a_stamp_on_a_scan_gives_way_to_a_reading_made_later(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "ocr", lambda pdf: (None, 1, 1))
    put_held(bucket, "minutes", "9.pdf", wordfile.text_pdf(["RECEIVED"], "Scanner"))
    store = store_of(held_meeting(kind_field="minutes"))
    records = {}
    run_held(town(), store, tmp_path, records=records)
    entry = bucket.manifest("2026")["documents"]["9|minutes|held"]
    assert entry["short_text"] and entry["text_from"] == "text layer"
    records[HELD_SHA] = {"transcript": "Minutes, read by a model.", "transcript_source": "ai"}
    run_held(town(), store, tmp_path, records=records)
    assert bucket.manifest("2026")["documents"]["9|minutes|held"]["text_from"] == "language model"


def test_failed_reads_of_meetings_no_longer_held_are_let_go(tmp_path, bucket):
    store = store_of(held_meeting())
    run_held(town(), store, tmp_path)
    del store["9"]
    run_held(town(), store, tmp_path)
    assert bucket.manifest("2026")["failed"] == {}


def test_a_latest_document_without_a_file_isnt_replaced_by_an_older_one():
    store = store_of(meeting("1", "2026-03-02", agendas=[{"id": "a", "file": "a.pdf", "sha256": "1" * 64},
                                                          {"id": "b", "sha256": "2" * 64}]))
    assert archive.held_documents(store, "2026-01-01") == []


# The listing pass's findings (pipeline/archive_listing.py).

def listed(id, day, url, kind="agenda"):
    return {"key": f"{id}|{kind}|{url}", "kind": kind, "url": url,
            "meeting": {"id": id, "date": day, "body": "Planning Board", "title": "Planning Board"}}


def test_the_listings_links_are_archived_with_the_datas_newest_first(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    found = {"listed_from": "2025-01-01", "links": [listed("old", "2025-04-07", "https://city.example/old")]}
    storage = documents.open_documents(town(since="2025-01-01"), tmp_path)
    minutes = text_pdf("Minutes of the Planning Board. Members present. The board voted to approve the plan.")
    client = Client({"https://city.example/a1": AGENDA, "https://city.example/old": minutes})
    summary = archive.run(town(since="2025-01-01"), client, store, archive.ArchiveStore(storage), NOW, 200,
                          listing=found)
    assert client.asked == ["https://city.example/a1", "https://city.example/old"]
    # listed counts what's left of the listing's links: none, once archived.
    assert summary["archived"] == 2 and summary["listed"] == 0 and summary["listed_from"] == "2025-01-01"
    assert summary["data_from"] == "2026-03-02" and summary["manifests_written"] == ["2025", "2026"]
    record = bucket.manifest("2025")["documents"]["old|agenda|https://city.example/old"]
    assert record["board"] == "Planning Board" and record["date"] == "2025-04-07"
    # A second run downloads nothing again.
    summary = archive.run(town(since="2025-01-01"), Client({}), store, archive.ArchiveStore(storage), NOW, 200,
                          listing=found)
    assert summary["wanted"] == 0 and summary["listed"] == 0
    assert summary["listing_more"] is False
    # A listing step with more to read on its next pass is said.
    more = {**found, "complete": False, "steps": {"Fetch Open Meetings portal meetings": {"ok": False, "more": True}}}
    summary = archive.run(town(since="2025-01-01"), Client({}), store, archive.ArchiveStore(storage), NOW, 200,
                          listing=more)
    assert summary["listing_more"] is True and summary["listing_complete"] is False
    assert summary["listing_turn_wait"] is False
    # One put off for a vendor's turn is said apart.
    wait = {**found, "complete": False,
            "steps": {"Fetch Open Meetings portal meetings": {"ok": False, "not_run": True, "turn_wait": True}}}
    summary = archive.run(town(since="2025-01-01"), Client({}), store, archive.ArchiveStore(storage), NOW, 200,
                          listing=wait)
    assert summary["listing_turn_wait"] is True and summary["listing_more"] is False


def test_a_listed_document_made_from_a_page_isnt_downloaded_unless_read_as_a_page(tmp_path, bucket):
    # An agenda its reader made from a meeting notice's typed topics: the notice's address is a web page, not a file.
    notice = "https://city.example/public-notices/16502871"
    portal = "https://portal.example/view_agenda.php?meetingID=592"
    found = {"listed_from": "2025-01-01", "links": [{**listed("n", "2025-04-07", notice), "page": True},
                                                    {**listed("p", "2025-04-08", portal), "page": True}]}
    page = b"<html><body><h2>Regular Meeting | Agenda</h2><p>1. Public Comment (3 Minutes):</p></body></html>"
    config = town(since="2025-01-01")
    config["page_meetings"] = {"page_documents": r"/view_agenda\.php\?"}
    storage = documents.open_documents(config, tmp_path)
    client = Client({notice: page, portal: page})
    summary = archive.run(config, client, store_of(), archive.ArchiveStore(storage), NOW, 200, listing=found)
    # A page the town's config says is a document is read as one; the notice isn't asked for, nor failed.
    assert client.asked == [portal] and summary["archived"] == 1 and summary["from_pages"] == 1
    assert summary["listed"] == 0 and summary["failed"] == 0 and not summary["errors"]
    assert list(bucket.manifest("2025")["documents"]) == [f"p|agenda|{portal}"]
    assert bucket.manifest("2025")["failed"] == {}


def test_a_file_past_the_cap_isnt_read_and_is_left_unsupported(tmp_path, bucket, monkeypatch, capsys):
    monkeypatch.setattr(archive, "MAX_FILE_BYTES", 1000)
    big, said = "https://city.example/big", "https://city.example/said"
    store = store_of(meeting("1", "2026-03-02", agenda_url=big), meeting("2", "2026-03-03", agenda_url=said))

    class Sized(Client):
        answers = []

        def get(self, url, stream=False):
            response = super().get(url, stream)
            assert stream
            if url == said:
                response.headers = {"Content-Length": str(len(response.content))}
            self.answers.append(response)
            return response

    client = Sized({big: AGENDA, said: OTHER})
    summary = archive.run(town(), client, store, archive.ArchiveStore(documents.open_documents(town(), tmp_path)),
                          NOW, 200)
    assert summary["archived"] == 0 and summary["unsupported"] == 2 and summary["failed"] == 0
    assert all(r.closed for r in client.answers)
    failed = bucket.manifest("2026")["failed"]
    assert failed[f"1|agenda|{big}"]["reason"] == "unsupported"
    assert failed[f"2|agenda|{said}"]["error"].startswith(f"{said}: longer than")
    assert capsys.readouterr().out.count("::warning::") == 2
    # Not asked for again.
    client = Sized({big: AGENDA, said: OTHER})
    archive.run(town(), client, store, archive.ArchiveStore(documents.open_documents(town(), tmp_path)), NOW, 200)
    assert client.asked == []


def test_a_download_that_breaks_off_is_asked_for_again(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "STREAM_RETRY_SECONDS", 0)
    url = "https://city.example/a1"

    class Breaking(Response):
        def iter_content(self, size):
            yield self.content[:10]
            raise archive.requests.exceptions.ChunkedEncodingError("connection broken")

    class Flaky(Client):
        breaks = 1

        def get(self, url, stream=False):
            response = super().get(url, stream)
            if self.breaks:
                self.breaks -= 1
                return Breaking(response.content)
            return response

    store = store_of(meeting("1", "2026-03-02", agenda_url=url))
    client = Flaky({url: AGENDA})
    summary = archive.run(town(), client, store, archive.ArchiveStore(documents.open_documents(town(), tmp_path)),
                          NOW, 200)
    assert client.asked == [url, url] and summary["archived"] == 1
    # Breaking off every time, it's a failed try, as a request with no answer is.
    client = Flaky({url: AGENDA})
    client.breaks = archive.STREAM_RETRIES + 1
    with pytest.raises(FetchError, match="connection broken"):
        archive.fetch_file(client, url, archive.MAX_FILE_BYTES)
    assert len(client.asked) == archive.STREAM_RETRIES + 1


def test_the_index_lists_the_years_with_a_manifest(tmp_path, bucket):
    def index():
        return json.loads(bucket.objects[f"{PREFIX}/archive/manifests/index.json"]["body"])

    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(since="2025-01-01"), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert index() == {"format": "publick-archive-index", "version": 1, "years": ["2026"]}
    assert bucket.objects[f"{PREFIX}/archive/manifests/index.json"]["cache"] == archive.MANIFEST_CACHE
    # A year added is indexed before its manifest is written.
    puts = []
    original = bucket.put_object
    bucket.put_object = lambda **kw: (puts.append(kw["Key"]), original(**kw))[1]
    store["2"] = meeting("2", "2025-06-02", agenda_url="https://city.example/a2")
    run(town(since="2025-01-01"), {"https://city.example/a2": OTHER}, store, tmp_path)
    assert index()["years"] == ["2025", "2026"]
    manifests = [k.rsplit("/", 1)[-1] for k in puts if "/manifests/" in k]
    assert manifests == ["index.json", "2025.json"]
    # Up to date, it isn't written again; missing (an archive from before it), it's written after a run that wrote no
    # manifest (main()).
    def after_run():
        storage = archive.ArchiveStore(documents.open_documents(town(since="2025-01-01"), tmp_path))
        archive.run(town(since="2025-01-01"), Client({}), store, storage, NOW, 200)
        storage.keep_index()

    puts.clear()
    after_run()
    assert puts == []
    del bucket.objects[f"{PREFIX}/archive/manifests/index.json"]
    after_run()
    assert puts == [f"{PREFIX}/archive/manifests/index.json"] and index()["years"] == ["2025", "2026"]
    # An index that can't be saved is a warning: the manifest is saved all the same.
    def no_index(**kw):
        if kw["Key"].endswith("/index.json"):
            raise RuntimeError("bucket unavailable")
        return original(**kw)

    bucket.put_object = no_index
    store["3"] = meeting("3", "2024-06-03", agenda_url="https://city.example/a3")
    summary, _ = run(town(since="2024-01-01"), {"https://city.example/a3": OTHER}, store, tmp_path)
    assert summary["manifests_written"] == ["2024"] and index()["years"] == ["2025", "2026"]
    bucket.put_object = original
    # An archive with no manifest gets none.
    other = town()
    other["storage"]["prefix"] = "other"
    archive.ArchiveStore(documents.open_documents(other, tmp_path)).keep_index()
    assert not any(k.startswith("other/") for k in bucket.objects)
    # It isn't a year's manifest.
    assert archive.ArchiveStore(documents.open_documents(town(), tmp_path)).manifest_years() == ["2024", "2025", "2026"]


def test_a_listed_link_the_data_has_since_held_isnt_downloaded(tmp_path, bucket):
    store = store_of(meeting("old", "2025-04-07", agendas=[{"id": "9", "file": "9.pdf", "sha256": "a" * 64}]))
    found = {"listed_from": "2025-01-01", "links": [listed("old", "2025-04-07", "https://city.example/old")]}
    storage = documents.open_documents(town(since="2025-01-01"), tmp_path)
    summary = archive.run(town(since="2025-01-01"), Client({}), store, archive.ArchiveStore(storage), NOW, 200,
                          listing=found)
    assert summary["wanted"] == 0 and summary["listed"] == 0


def test_listed_links_count_against_the_runs_cap(tmp_path, bucket):
    found = {"listed_from": "2025-01-01",
             "links": [listed(str(i), f"2025-0{i}-01", f"https://city.example/{i}") for i in range(1, 6)]}
    storage = documents.open_documents(town(since="2025-01-01"), tmp_path)
    client = Client({f"https://city.example/{i}": AGENDA for i in range(1, 6)})
    summary = archive.run(town(since="2025-01-01"), client, {}, archive.ArchiveStore(storage), NOW, 2,
                          listing=found)
    assert client.asked == ["https://city.example/5", "https://city.example/4"] and summary["more_now"]


def test_the_listing_is_kept_in_the_archive(tmp_path, bucket):
    store = archive.ArchiveStore(documents.open_documents(town(), tmp_path))
    assert store.read_listing() is None
    found = {"format": "publick-archive-listing", "version": 1, "listed_from": "2025-01-01", "links": []}
    store.write_listing(found)
    assert store.read_listing() == found
    assert bucket.objects[f"{PREFIX}/archive/listing.json"]["cache"] == archive.MANIFEST_CACHE
    # One that can't be read is read again from the start, never stopping the town.
    bucket.objects[f"{PREFIX}/archive/listing.json"]["body"] = b"{not json"
    assert store.read_listing() is None


def test_the_backfill_goes_newest_to_oldest_across_nights(tmp_path, bucket):
    # The town's own links (2026) and the listing pass's (2025), more than one night's cap: each night takes the newest
    # still missing, so the 2026 backlog is done before any of 2025, and 2025 from December back.
    store = store_of(*(meeting(f"own{m}", f"2026-0{m}-02", agenda_url=f"https://city.example/own{m}")
                       for m in (2, 5, 3)))
    found = {"listed_from": "2025-01-01",
             "links": [listed(f"old{m}", f"2025-{m:02d}-01", f"https://city.example/old{m}") for m in (3, 11, 7)]}
    files = {f"https://city.example/{name}": AGENDA for name in ("own2", "own3", "own5", "old3", "old7", "old11")}
    storage = documents.open_documents(town(since="2025-01-01"), tmp_path)
    nights = []
    for night in range(3):
        client = Client(files)
        archive.run(town(since="2025-01-01"), client, store, archive.ArchiveStore(storage), NOW + timedelta(days=night),
                    2, listing=found)
        nights.append([url.rsplit("/", 1)[-1] for url in client.asked])
    assert nights == [["own5", "own3"], ["own2", "old11"], ["old7", "old3"]]


# Recordings' machine transcripts: listed with their text.

TRANSCRIPT = b"[0:00:20] The time is now 7:15. This is the regularly scheduled meeting of the City Council."
TX_SHA = archive.sha256(TRANSCRIPT)


def recordings_of(meeting_id="9", rec_id="youtube-abc", sha=TX_SHA, **more):
    return {rec_id: {"id": rec_id, "meeting": meeting_id, "url": f"https://www.youtube.com/watch?v={rec_id}",
                     "transcript": {"file": f"{rec_id}.txt", "sha256": sha}, **more}}


def run_with_recordings(config, store, tmp_path, recordings, **kwargs):
    storage = documents.open_documents(config, tmp_path)
    return archive.run(config, Client({}), store, archive.ArchiveStore(storage), NOW, 200, None,
                       records={}.get, recordings=recordings, **kwargs)


def test_a_recordings_transcript_is_listed_with_its_text(tmp_path, bucket):
    put_held(bucket, "transcripts", "youtube-abc.txt", TRANSCRIPT)
    store = store_of(meeting("9", "2026-03-09"))
    summary = run_with_recordings(town(), store, tmp_path, recordings_of())
    entry = bucket.manifest("2026")["documents"]["9|transcript|youtube-abc"]
    assert entry["kind"] == "transcript" and entry["text_from"] == "machine transcript"
    assert entry["held"] == "transcripts/youtube-abc.txt" and entry["sha256"] == TX_SHA
    assert entry["source_url"] == "https://www.youtube.com/watch?v=youtube-abc" and "short_text" not in entry
    assert bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"] == TRANSCRIPT
    assert summary["held_text"] == 1 and summary["held_read"] == 1


def test_a_transcript_listed_isnt_read_again_and_one_without_its_meeting_isnt_listed(tmp_path, bucket):
    put_held(bucket, "transcripts", "youtube-abc.txt", TRANSCRIPT)
    store = store_of(meeting("9", "2026-03-09"))
    recordings = {**recordings_of(), **recordings_of(meeting_id="gone", rec_id="youtube-x"),
                  "untranscribed": {"meeting": "9", "url": "https://www.youtube.com/watch?v=u"}}
    run_with_recordings(town(), store, tmp_path, recordings)
    assert list(bucket.manifest("2026")["documents"]) == ["9|transcript|youtube-abc"]
    assert run_with_recordings(town(), store, tmp_path, recordings)["held_read"] == 0


def test_a_transcript_whose_recording_is_gone_is_let_go(tmp_path, bucket):
    put_held(bucket, "transcripts", "youtube-abc.txt", TRANSCRIPT)
    store = store_of(meeting("9", "2026-03-09"))
    run_with_recordings(town(), store, tmp_path, recordings_of())
    run_with_recordings(town(), store, tmp_path, {})
    assert bucket.manifest("2026")["documents"] == {}


def test_town_recordings_reads_the_towns_recordings(tmp_path):
    (tmp_path / "meetings").mkdir()
    assert archive.town_recordings(tmp_path) == {}
    (tmp_path / "meetings" / "recordings.json").write_text(json.dumps(recordings_of()))
    assert list(archive.town_recordings(tmp_path)) == ["youtube-abc"]
    (tmp_path / "meetings" / "recordings.json").write_text("[]")
    assert archive.town_recordings(tmp_path) == {}


def test_held_keys_are_told_from_links():
    assert archive.is_held_key("9|agenda|held") and archive.is_held_key("9|transcript|youtube-abc")
    assert not archive.is_held_key("9|agenda|https://city.example/a|b")
    assert not archive.is_held_key("9|minutes|https://city.example/m1")
    assert not archive.is_held_key("9|transcript|https://city.example/x|y")


def test_a_transcript_read_that_isnt_the_one_listed_is_a_try(tmp_path, bucket):
    put_held(bucket, "transcripts", "youtube-abc.txt", b"An older transcript, since made again.")
    summary = run_with_recordings(town(), store_of(meeting("9", "2026-03-09")), tmp_path, recordings_of())
    assert summary["held_failed"] == 1 and summary["held_text"] == 0 and summary["next_retry_at"]
    assert bucket.manifest("2026")["failed"]["9|transcript|youtube-abc"]["sha256"] == TX_SHA


def test_only_the_transcripts_the_site_uses_are_listed(tmp_path, bucket):
    put_held(bucket, "transcripts", "youtube-abc.txt", TRANSCRIPT)
    other = archive.sha256(b"another")
    recordings = {**recordings_of(platform="youtube", found_at="2026-03-10", matched_at="2026-03-10"),
                  **recordings_of(rec_id="youtube-later", sha=other, platform="youtube", found_at="2026-03-11",
                                  matched_at="2026-03-12")}
    run_with_recordings(town(), store_of(meeting("9", "2026-03-09")), tmp_path, recordings)
    assert list(bucket.manifest("2026")["documents"]) == ["9|transcript|youtube-abc"]


# The held documents are those the site shows: its minutes, and its recordings' meetings.

def test_an_agenda_posted_again_where_the_minutes_go_isnt_held_as_the_minutes():
    agenda = {"id": "a", "file": "a.pdf", "sha256": "1" * 64}
    minutes = {"id": "m", "file": "m.pdf", "sha256": "2" * 64, "original_filename": "Minutes March 2 2026.pdf"}
    # The city posted its agenda again in the minutes' place after the minutes (the site leaves it out).
    store = store_of(meeting("1", "2026-03-02", agendas=[agenda], minutes=[minutes, {**agenda, "id": "a2"}]))
    held = archive.held_documents(archive.site_meetings(store), "2026-01-01")
    assert [(h["kind"], h["doc"]["sha256"]) for h in held] == [("minutes", "2" * 64), ("agenda", "1" * 64)]
    # Raw, the store's latest minutes would be the agenda.
    assert [h["doc"]["sha256"] for h in archive.held_documents(store, "2026-01-01")] == ["1" * 64, "1" * 64]


def test_a_recording_of_a_record_put_together_with_another_is_held_for_the_site_meeting():
    store = store_of(meeting("1", "2026-03-09"))
    recs = recordings_of(meeting_id="1-b", platform="youtube", found_at="2026-03-10")
    held = archive.held_documents(archive.site_meetings(store, recs, moved={"1-b": "1"}), "2026-01-01")
    assert [h["key"] for h in held] == ["1|transcript|youtube-abc"] and held[0]["doc"]["sha256"] == TX_SHA


def test_a_recording_not_every_part_of_which_is_transcribed_isnt_held_yet():
    store = store_of(meeting("9", "2026-03-09"))
    recs = {**recordings_of(rec_id="p1", platform="youtube", part=1, source=0),
            "p2": {"id": "p2", "meeting": "9", "platform": "youtube", "part": 2, "source": 0,
                   "url": "https://www.youtube.com/watch?v=p2"}}
    assert archive.held_documents(archive.site_meetings(store, recs), "2026-01-01") == []


def test_held_meetings_reads_the_towns_meetings_as_the_site_does(tmp_path):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store_of(meeting("1", "2026-03-02"))))
    recs = recordings_of(meeting_id="1", platform="youtube")
    recs["youtube-abc"]["transcript"].update(bytes=10, transcribed_at="2026-03-03T00:00:00-05:00")
    (tmp_path / "meetings" / "recordings.json").write_text(json.dumps(recs))
    meetings, recs, moved = archive.held_meetings(tmp_path, town())
    assert list(meetings) == ["1"] and list(recs) == ["youtube-abc"] and moved == {}


def test_run_lists_the_held_documents_of_the_meetings_it_is_given(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02"), meeting("ac-2", "2026-03-02"))
    put_held(bucket, "transcripts", "youtube-abc.txt", TRANSCRIPT)
    # The site's meeting 1, put together from records 1 and ac-2, whose recording was found for ac-2.
    site = archive.site_meetings(store_of(meeting("1", "2026-03-02")),
                                 recordings_of(meeting_id="ac-2", platform="youtube"), moved={"ac-2": "1"})
    run_with_recordings(town(), store, tmp_path, None, site=site)
    assert list(bucket.manifest("2026")["documents"]) == ["1|transcript|youtube-abc"]


def test_a_town_whose_meetings_cant_be_read_as_the_site_reads_them_is_archived_from_its_records(
        tmp_path, bucket, monkeypatch, capsys):
    config = town()
    monkeypatch.setattr(archive, "load_config", lambda name: config)
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store_of(held_meeting())))
    (tmp_path / "meetings" / "recordings.json").write_text(json.dumps({"x": None}))
    (tmp_path / "summaries").mkdir()
    (tmp_path / "summaries" / f"{HELD_SHA}.json").write_text(json.dumps({"transcript": "Agenda.",
                                                                        "transcript_source": "pdf"}))
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    assert archive.main() == 0
    assert "couldn't be read as the site reads them" in capsys.readouterr().out
    assert "9|agenda|held" in bucket.manifest("2026")["documents"]


def test_a_meeting_whose_date_cant_be_read_keeps_its_minutes_as_they_are():
    m = meeting("1", "not a date", minutes=[{"id": "m", "file": "m.pdf", "sha256": "2" * 64}],
                agendas=[{"id": "a", "file": "a.pdf", "sha256": "1" * 64}])
    assert archive.site_meetings(store_of(m))["1"]["minutes"] == m["minutes"]


# Documents whose text is withheld by hand ([full_text] withheld).

def withholding(*shas):
    return {**town(), "full_text": {"withheld": list(shas)}}


def test_a_withheld_documents_text_is_taken_down_and_not_listed_again(tmp_path, bucket):
    store = store_of(held_meeting())
    record = {"transcript": "Planning Board agenda, laid out.", "transcript_source": "pdf"}
    run_held(town(), store, tmp_path, records={HELD_SHA: record})
    assert bucket.manifest("2026")["documents"]["9|agenda|held"]["text"]
    summary = run_held(withholding(HELD_SHA.upper()), store, tmp_path, records={HELD_SHA: record})
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert entry["withheld"] and entry["text"] is None and summary["withheld"] == 1
    blank = bucket.objects[f"{PREFIX}/archive/text/{HELD_SHA}.txt"]
    assert blank["body"] == b"" and blank["cache"] == archive.BLANK_CACHE
    again = run_held(withholding(HELD_SHA), store, tmp_path, records={HELD_SHA: record})
    assert again["withheld"] == 0 and again["manifests_written"] == []


def test_a_withheld_document_is_listed_without_text_from_the_first(tmp_path, bucket):
    put_held(bucket, "agendas", "9.pdf", OTHER)
    summary = run_held(withholding(HELD_SHA), store_of(held_meeting()), tmp_path)
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert entry["withheld"] and entry["text"] is None and summary["held_read"] == 0
    assert f"{PREFIX}/archive/text/{HELD_SHA}.txt" not in bucket.objects


def test_a_linked_document_withheld_is_archived_without_its_text_and_none_read(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "text_of", lambda content: pytest.fail("a withheld document's text was read"))
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    storage = documents.open_documents(withholding(archive.sha256(AGENDA)), tmp_path)
    summary = archive.run(withholding(archive.sha256(AGENDA)), Client({"https://city.example/a1": AGENDA}), store,
                          archive.ArchiveStore(storage), NOW, 200)
    entry = bucket.manifest("2026")["documents"]["1|agenda|https://city.example/a1"]
    assert entry["withheld"] and entry["text"] is None and entry["pdf"] and summary["withheld"] == 1


def test_a_linked_document_given_again_gets_its_text_from_the_archives_pdf_under_a_new_name(tmp_path, bucket):
    sha = archive.sha256(AGENDA)
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(withholding(sha), {"https://city.example/a1": AGENDA}, store, tmp_path)
    # The town's link is gone since: the archive's own PDF gives the text again.
    summary, client = run(town(), {}, store, tmp_path)
    entry = bucket.manifest("2026")["documents"]["1|agenda|https://city.example/a1"]
    assert summary["restored"] == 1 and not entry.get("withheld") and client.asked == []
    assert entry["text"] == f"text/{sha}.{archive.version_of(NOW.isoformat(timespec='seconds'))}.txt"
    assert b"Approval of the minutes" in bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"]


def test_another_meeting_linking_a_file_given_again_gets_its_text(tmp_path, bucket):
    sha = archive.sha256(AGENDA)
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(withholding(sha), {"https://city.example/a1": AGENDA}, store, tmp_path)
    store["2"] = meeting("2", "2026-04-06", agenda_url="https://city.example/a2")
    run(town(), {"https://city.example/a2": AGENDA}, store, tmp_path)
    docs = bucket.manifest("2026")["documents"]
    assert docs["2|agenda|https://city.example/a2"]["text"] == docs["1|agenda|https://city.example/a1"]["text"]
    assert docs["2|agenda|https://city.example/a2"]["text"]


def test_a_held_document_given_again_is_listed_again_under_a_new_name(tmp_path, bucket):
    store = store_of(held_meeting())
    record = {"transcript": "Planning Board agenda, laid out.", "transcript_source": "pdf"}
    run_held(withholding(HELD_SHA), store, tmp_path, records={HELD_SHA: record})
    summary = run_held(town(), store, tmp_path, records={HELD_SHA: record})
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert summary["restored"] == 1 and not entry.get("withheld") and not entry.get("restored")
    assert entry["text"] != f"text/{HELD_SHA}.txt" and entry["text"].startswith(f"text/{HELD_SHA}.")
    assert bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"] == b"Planning Board agenda, laid out."


def test_a_withheld_sha256_no_listing_has_is_reported_and_its_texts_blanked(tmp_path, bucket):
    # An earlier version's text, no longer listed, and one given again under a version: both written over.
    put_held(bucket, "archive/text", f"{'e' * 64}.txt", b"old text")
    put_held(bucket, "archive/text", f"{'e' * 64}.202612110000.txt", b"given again")
    summary = run_held(withholding("e" * 64), store_of(), tmp_path)
    assert summary["withheld_unlisted"] == ["e" * 64]
    assert bucket.objects[f"{PREFIX}/archive/text/{'e' * 64}.txt"]["body"] == b""
    assert bucket.objects[f"{PREFIX}/archive/text/{'e' * 64}.202612110000.txt"]["body"] == b""
    # Blank, they aren't written again.
    puts = []
    put = bucket.put_object
    bucket.put_object = lambda **kw: (puts.append(kw["Key"]), put(**kw))[1]
    run_held(withholding("e" * 64), store_of(), tmp_path)
    assert not any("/archive/text/" in k for k in puts)


@pytest.mark.parametrize("table", [{"withheld": ["not a sha"]}, {"withheld": "x"}, "x", True])
def test_a_withheld_list_that_isnt_one_of_sha256s_is_an_error(table):
    with pytest.raises(ValueError):
        archive.withheld_shas({"full_text": table})
    assert archive.withheld_shas({}) == set()


def test_a_night_takes_down_withheld_text_and_rebuilds_the_search_file_first(tmp_path, bucket, monkeypatch, capsys):
    store = store_of(held_meeting())
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    (tmp_path / "summaries").mkdir()
    (tmp_path / "summaries" / f"{HELD_SHA}.json").write_text(json.dumps({"transcript": "Agenda text.",
                                                                        "transcript_source": "pdf"}))
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    monkeypatch.setattr(archive, "load_config", lambda name: town())
    assert archive.main() == 0
    def searched():
        body = gzip.decompress(bucket.objects[f"{PREFIX}/archive/search/fulltext.sqlite.gz"]["body"])
        db = sqlite3.connect(":memory:")
        db.deserialize(body)
        return db.execute("SELECT count(*) FROM entries JOIN fulltext ON fulltext.rowid = entries.text_id WHERE fulltext MATCH 'agenda'").fetchone()[0]

    assert searched() == 1
    order, found = [], []
    real_update = archive.fulltext_index.update
    monkeypatch.setattr(archive.fulltext_index, "update",
                        lambda *a: (order.append("search"), real_update(*a), found.append(searched()))[1])
    real_run = archive.run
    monkeypatch.setattr(archive, "run", lambda *a, **k: (order.append("run"), real_run(*a, **k))[1])
    monkeypatch.setattr(archive, "load_config", lambda name: withholding(HELD_SHA))
    assert archive.main() == 0
    assert order[:2] == ["search", "run"] and found[0] == 0
    assert bucket.manifest("2026")["documents"]["9|agenda|held"]["withheld"]
    monkeypatch.setattr(archive, "load_config", lambda name: {**town(), "full_text": {"withheld": ["x"]}})
    assert archive.main() == 1 and "isn't a sha256" in capsys.readouterr().out


def test_an_archived_pdf_that_cant_be_read_again_is_tried_then_downloaded_again(tmp_path, bucket):
    sha = archive.sha256(AGENDA)
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(withholding(sha), {"https://city.example/a1": AGENDA}, store, tmp_path)
    del bucket.objects[f"{PREFIX}/archive/pdf/{sha}.pdf"]
    key = "1|agenda|https://city.example/a1"
    for n in range(1, archive.MAX_TRIES):
        summary, _ = run(town(), {}, store, tmp_path)
        assert bucket.manifest("2026")["documents"][key]["restore_tries"] == n and summary["errors"]
    # Let go on the last try, it's downloaded again from its link in the same run.
    summary, client = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    doc = bucket.manifest("2026")["documents"][key]
    assert client.asked == ["https://city.example/a1"] and doc["text"] and "restore_tries" not in doc


def test_a_link_to_a_file_the_site_holds_given_again_keeps_no_marker(tmp_path, bucket):
    held = {"id": "77", "file": "77.pdf", "sha256": archive.sha256(AGENDA)}
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"), meeting("2", "2026-03-09", agendas=[held]))
    put_held(bucket, "agendas", "77.pdf", AGENDA)
    run(withholding(held["sha256"]), {"https://city.example/a1": AGENDA}, store, tmp_path)
    run(town(), {}, store, tmp_path)
    link = bucket.manifest("2026")["documents"]["1|agenda|https://city.example/a1"]
    assert not link.get("withheld") and not link.get("restored") and link["held"] == "agendas/77.pdf"


def test_a_take_down_that_doesnt_take_fails_the_job(tmp_path, bucket, monkeypatch):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text("{}")
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    sha = archive.sha256(AGENDA)
    manifest_ = archive.new_manifest("gloucester", "2026")
    manifest_["documents"]["1|agenda|x"] = {"sha256": sha, "date": "2026-03-02", "kind": "agenda", "meeting": "1",
                                            "pdf": f"pdf/{sha}.pdf", "text": None, "withheld": True}
    bucket.objects[f"{PREFIX}/archive/manifests/2026.json"] = {"body": json.dumps(manifest_).encode(), "type": "",
                                                               "cache": ""}
    monkeypatch.setattr(archive, "load_config", lambda name: town())
    # Its PDF is gone: given back, its text can't be read again tonight.
    assert archive.main() == 1


def test_every_listing_of_a_pdf_that_cant_be_read_again_is_let_go_together(tmp_path, bucket):
    sha = archive.sha256(AGENDA)
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(withholding(sha), {"https://city.example/a1": AGENDA}, store, tmp_path)
    del bucket.objects[f"{PREFIX}/archive/pdf/{sha}.pdf"]
    run(town(), {}, store, tmp_path)
    # A second link to the same file, archived after the first failed try, copies its listing.
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"),
                     meeting("2", "2026-03-09", agenda_url="https://city.example/a2"))
    run(town(), {"https://city.example/a2": AGENDA}, store, tmp_path)
    keys = ["1|agenda|https://city.example/a1", "2|agenda|https://city.example/a2"]
    assert bucket.manifest("2026")["documents"][keys[1]]["withheld"]
    files = {"https://city.example/a1": AGENDA, "https://city.example/a2": AGENDA}
    run(town(), files, store, tmp_path)
    docs = bucket.manifest("2026")["documents"]
    assert all(docs[k]["text"] and not docs[k].get("withheld") for k in keys)


def test_a_text_with_a_lone_surrogate_is_saved_and_searchable(tmp_path, bucket):
    # A summary's JSON can carry half of an emoji ("\ud83d") in its text, and a meeting's title too.
    store = store_of(held_meeting(title="Budget \ud83d hearing"))
    record = {"transcript": "Planning Board agenda \ud83d laid out.", "transcript_source": "pdf"}
    summary = run_held(town(), store, tmp_path, records={HELD_SHA: record})
    assert summary["held_text"] == 1 and not summary["errors"]
    entry = bucket.manifest("2026")["documents"]["9|agenda|held"]
    assert bucket.objects[f"{PREFIX}/archive/{entry['text']}"]["body"] == b"Planning Board agenda ? laid out."
    assert entry["title"] == "Budget ? hearing"
    search = archive.fulltext_index.update(archive.ArchiveStore(documents.open_documents(town(), tmp_path)),
                                           "gloucester", NOW)
    assert search["written"] and not search["errors"]



DRIVE_ID = "1g-lpEMx4Livx_1O6LB63Sg6V-dvgi7XG"
DRIVE_VIEW = f"https://drive.google.com/file/d/{DRIVE_ID}/view"
DRIVE_FILE = f"https://drive.google.com/uc?export=download&id={DRIVE_ID}"


def test_a_google_drive_viewer_link_is_downloaded_from_its_file(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url=DRIVE_VIEW))
    summary, client = run(town(), {DRIVE_FILE: AGENDA}, store, tmp_path)
    assert client.asked == [DRIVE_FILE] and summary["archived"] == 1
    assert bucket.manifest("2026")["documents"][f"1|agenda|{DRIVE_VIEW}"]["source_url"] == DRIVE_VIEW
    assert archive.file_link("https://drive.google.com/open?id=" + DRIVE_ID) == DRIVE_FILE
    assert archive.file_link("https://docs.google.com/document/d/" + DRIVE_ID + "/edit") == (
        f"https://docs.google.com/document/d/{DRIVE_ID}/export?format=pdf")
    assert archive.google_file_of("https://drive.google.com/drive/folders/" + DRIVE_ID) is None


def test_a_large_drive_files_confirmation_is_followed_once(tmp_path, bucket):
    page = (b'<html><body>Google Drive can\'t scan this file for viruses.'
            b'<form id="download-form" action="https://drive.usercontent.google.com/download" method="get">'
            b'<input type="hidden" name="id" value="' + DRIVE_ID.encode() + b'">'
            b'<input type="hidden" name="export" value="download">'
            b'<input type="hidden" name="confirm" value="t">'
            b'<input type="hidden" name="uuid" value="ab-12"></form></body></html>')
    confirmed = f"https://drive.usercontent.google.com/download?id={DRIVE_ID}&export=download&confirm=t&uuid=ab-12"
    store = store_of(meeting("1", "2026-03-02", agenda_url=DRIVE_VIEW))
    summary, client = run(town(), {DRIVE_FILE: page, confirmed: AGENDA}, store, tmp_path)
    assert client.asked == [DRIVE_FILE, confirmed] and summary["archived"] == 1


class Redirecting(Client):
    """Client, with some addresses answered from another (a redirect), as the real client follows them."""

    def __init__(self, files: dict, redirects: dict):
        super().__init__(files)
        self.redirects = redirects

    def get(self, url, stream=False):
        if url in self.redirects:
            self.asked.append(url)
            response = Response(self.files[self.redirects[url]])
            response.url = self.redirects[url]
            return response
        return super().get(url)


def run_with(client, store, tmp_path, config=None):
    storage = documents.open_documents(config or town(), tmp_path)
    return archive.run(config or town(), client, store, archive.ArchiveStore(storage), NOW, 200, None)


def test_a_file_that_isnt_public_says_so(tmp_path, bucket):
    sign_in = "https://accounts.google.com/v3/signin/identifier?continue=x"
    store = store_of(meeting("1", "2026-03-02", agenda_url=DRIVE_VIEW))
    client = Redirecting({sign_in: b"<html>Sign in - Google Accounts</html>"}, {DRIVE_FILE: sign_in})
    summary = run_with(client, store, tmp_path)
    assert summary["failed"] == 0 and summary["unavailable"] == 1
    failed = bucket.manifest("2026")["failed"][f"1|agenda|{DRIVE_VIEW}"]
    assert "not public" in failed["error"] and failed["reason"] == "unavailable"


LOGIN_PAGE = (b'<html><form method="post"><input id="Input_Email" name="Input.Email" type="email">'
              b'<input autocomplete="current-password" type="password" name="Input.Password"></form></html>')


@pytest.mark.parametrize("where, page", [
    # A redirect to a sign-in service's login, its page asking for a password.
    ("https://auth.vendor.example/Identity/Account/Login?ReturnUrl=x", LOGIN_PAGE),
    # A redirect to the site's own sign-in address, whatever its page says.
    ("https://city.example/Admin/SignIn?https=on", b"<html><p>Please wait</p></html>"),
    ("https://city.example/login.aspx?from=a1", b"<html>Members</html>"),
])
def test_a_link_that_redirects_to_a_sign_in_is_unavailable_and_not_tried_again(tmp_path, bucket, where, page):
    store = store_of(meeting("1", "2026-03-02", minutes_url="https://city.example/a1"))
    client = Redirecting({where: page}, {"https://city.example/a1": where})
    summary = run_with(client, store, tmp_path)
    assert summary["failed"] == 0 and summary["unavailable"] == 1 and summary["errors"] == [] and summary["done"]
    assert bucket.manifest("2026")["failed"]["1|minutes|https://city.example/a1"]["reason"] == "unavailable"
    client = Redirecting({where: page}, {"https://city.example/a1": where})
    storage = documents.open_documents(town(), tmp_path)
    summary = archive.run(town(), client, store, archive.ArchiveStore(storage), days(5), 200, None)
    assert client.asked == [] and summary["unavailable"] == 1 and summary["given_up"] == 0


def test_a_redirect_to_a_page_asking_for_a_password_is_unavailable(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    client = Redirecting({"https://city.example/members/a1": LOGIN_PAGE},
                         {"https://city.example/a1": "https://city.example/members/a1"})
    summary = run_with(client, store, tmp_path)
    assert summary["unavailable"] == 1 and summary["failed"] == 0


def test_a_page_with_a_login_form_at_the_files_own_address_is_a_failed_try(tmp_path, bucket):
    # A site's template can carry a login form on every page, its 404 page's too: only a redirect says sign in.
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": LOGIN_PAGE}, store, tmp_path)
    assert summary["unavailable"] == 0 and summary["failed"] == 1


def test_an_unavailable_link_is_asked_again_after_its_recheck_days(tmp_path, bucket):
    where = "https://city.example/Account/Login?ReturnUrl=a1"
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run_with(Redirecting({where: LOGIN_PAGE}, {"https://city.example/a1": where}), store, tmp_path)
    summary, client = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path,
                          now=days(archive.UNAVAILABLE_RECHECK_DAYS))
    assert client.asked == ["https://city.example/a1"] and summary["archived"] == 1 and summary["unavailable"] == 0
    assert bucket.manifest("2026")["failed"] == {}


@pytest.mark.parametrize("where", ["https://city.example/DocumentCenter/View/12/Login-Ordinance",
                                   "https://city.example/catalog/item", "https://city.example/a1"])
def test_a_redirect_to_another_page_isnt_taken_for_a_sign_in(tmp_path, bucket, where):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    client = Redirecting({where: b"<html><a href='/login'>Log in</a> Not found</html>"},
                         {"https://city.example/a1": where})
    summary = run_with(client, store, tmp_path)
    assert summary["failed"] == 1 and summary["unavailable"] == 0


def test_another_google_page_says_it_was_a_page(tmp_path, bucket):
    # Drive's pages carry a sign-in link: a page with one is still only a page, not a file that isn't public.
    page = (b"<html><a href='https://accounts.google.com/ServiceLogin?continue=x'>Sign in</a>"
            b"Sorry, the file you have requested does not exist.</html>")
    store = store_of(meeting("1", "2026-03-02", agenda_url=DRIVE_VIEW))
    summary, _ = run(town(), {DRIVE_FILE: page}, store, tmp_path)
    error = bucket.manifest("2026")["failed"][f"1|agenda|{DRIVE_VIEW}"]["error"]
    assert summary["failed"] == 1 and "answered with a page, not the file" in error


def test_a_confirmation_with_a_sign_in_link_and_its_attributes_in_any_order_is_followed(tmp_path, bucket):
    page = (b"<html><a href='https://accounts.google.com/ServiceLogin'>Sign in</a>"
            b'<form method="get" action="/download" id="download-form">'
            b'<input value="' + DRIVE_ID.encode() + b'" name="id" type="hidden">'
            b'<input type="hidden" name="confirm" value="t&amp;x"><input type="submit" value="Download anyway">'
            b"</form></html>")
    confirmed = f"https://drive.google.com/download?id={DRIVE_ID}&confirm=t%26x"
    store = store_of(meeting("1", "2026-03-02", agenda_url=DRIVE_VIEW))
    summary, client = run(town(), {DRIVE_FILE: page, confirmed: AGENDA}, store, tmp_path)
    assert client.asked == [DRIVE_FILE, confirmed] and summary["archived"] == 1


def test_a_confirmation_answered_by_another_page_is_a_failed_try(tmp_path, bucket):
    page = (b'<html><form id="download-form" action="https://drive.usercontent.google.com/download">'
            b'<input type="hidden" name="id" value="x"></form></html>')
    store = store_of(meeting("1", "2026-03-02", agenda_url=DRIVE_VIEW))
    summary, _ = run(town(), {DRIVE_FILE: page, "https://drive.usercontent.google.com/download?id=x": page},
                     store, tmp_path)
    assert summary["failed"] == 1 and "confirmed, still answered with a page" in (
        bucket.manifest("2026")["failed"][f"1|agenda|{DRIVE_VIEW}"]["error"])


def test_a_google_doc_is_archived_from_its_pdf_export(tmp_path, bucket):
    doc = f"https://docs.google.com/document/d/{DRIVE_ID}/edit?usp=sharing"
    export = f"https://docs.google.com/document/d/{DRIVE_ID}/export?format=pdf"
    store = store_of(meeting("1", "2026-03-02", agenda_url=doc))
    summary, client = run(town(), {export: AGENDA}, store, tmp_path)
    assert client.asked == [export] and summary["archived"] == 1


def test_another_hosts_page_is_read_as_before(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": b"<html>a page</html>"}, store, tmp_path)
    assert summary["failed"] == 1
    assert "not a PDF" in bucket.manifest("2026")["failed"]["1|agenda|https://city.example/a1"]["error"]


@pytest.mark.parametrize("listed_from", ["2026-01-01", "2025-01-01"])
def test_a_pass_takes_a_share_of_the_nights_hours_a_first_one_too(tmp_path, bucket, monkeypatch, listed_from):
    share = archive.archive_listing.SHARE
    config = town(since="2025-01-01")
    monkeypatch.setattr(archive, "load_config", lambda name: config)
    monkeypatch.setattr(archive, "clock", lambda: 1000.0)
    earlier = {"format": archive.archive_listing.FORMAT, "listed_from": listed_from, "steps": {}, "links": []}
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: earlier)
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: True)
    given = {}

    def list_documents(town_, config_dir, data, config_, store, since, now, listing, timeout, *rest, **kwargs):
        given["timeout"] = timeout
        return {**earlier, "listed_from": since, "complete": True, "steps": {}, "links": []}
    monkeypatch.setattr(archive.archive_listing, "list_documents", list_documents)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text("{}")
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path),
                                     "--hours", "1"])
    assert archive.main() == 0
    assert given["timeout"] == pytest.approx(3600 * share)


def test_a_listing_whose_failed_reader_left_the_config_is_complete_without_a_pass(tmp_path, bucket, monkeypatch,
                                                                                  capsys):
    config = town(since="2025-01-01")
    monkeypatch.setattr(archive, "load_config", lambda name: config)
    names = [s.name for s in archive.archive_listing.sources(config)]
    at = datetime.now(ZoneInfo(config["site"]["timezone"])).isoformat()
    earlier = {"format": archive.archive_listing.FORMAT, "version": archive.archive_listing.VERSION,
               "listed_from": "2025-01-01", "complete": False, "links": [],
               "steps": {**{n: {"ok": True, "at": at, "version": 2} for n in names},
                         "A reader taken out": {"ok": False, "error": "refused", "at": at}}}
    archive.ArchiveStore(documents.open_documents(config, tmp_path)).write_listing(earlier)

    def list_documents(*args, **kwargs):
        raise AssertionError("no pass is due")
    monkeypatch.setattr(archive.archive_listing, "list_documents", list_documents)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text("{}")
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    assert archive.main() == 0
    out = "\n" + capsys.readouterr().out
    summary, _ = json.JSONDecoder().raw_decode(out[out.index("\n{\n") + 1:])
    assert summary["listing_complete"] is True
    kept = archive.ArchiveStore(documents.open_documents(config, tmp_path)).read_listing()
    assert kept["complete"] is True and set(kept["steps"]) == set(names)


def test_an_archived_pdf_whose_reading_fails_is_noted_on_its_record_and_counted(monkeypatch):
    monkeypatch.setattr(archive, "ocr_available", lambda: False)
    monkeypatch.setattr(pdftext, "_warned", pdftext.WARNINGS_MAX)  # no warning printed: the record keeps it
    failures = {}
    assert archive.text_of(b"%PDF-1.7 not a PDF", failures) == (None, None, None)
    assert failures and all(isinstance(kind, str) for kind in failures.values())
    good = {}
    text, how, _ = archive.text_of(wordfile.text_pdf(["The Board of Health met on Tuesday.\n" * 20], "Test"), good)
    assert text and how in ("layout", "text layer") and good == {}
    counts = {"read": 0, "read_failures": 0}
    record = {"read_failures": {"pypdf": "PdfReadError"}}
    archive.read_record(record, failures, "2026-12-13T09:00:00-05:00", counts)
    assert record["read_at"] == "2026-12-13T09:00:00-05:00" and record["read_failures"] == dict(sorted(failures.items()))
    # A later reading that works clears what an earlier one noted.
    archive.read_record(record, good, "2026-12-14T09:00:00-05:00", counts)
    assert "read_failures" not in record and counts == {"read": 2, "read_failures": 1}


def test_a_page_tree_that_cant_be_read_is_no_pages_and_noted(monkeypatch):
    monkeypatch.setattr(pdftext, "_warned", pdftext.WARNINGS_MAX)
    pdf = pdftext.Pdf(wordfile.text_pdf(["The Board of Health met."], "Test"), "minutes/1.pdf")

    class Reader:
        @property
        def pages(self):
            raise KeyError("/Kids")
    monkeypatch.setattr(pdf, "reader", lambda: Reader())
    assert archive.page_count(pdf) == 0 and pdf.failures == {"page count": "KeyError"}


# An Agenda Center agenda that's only a list of its files, or blank: the archive keeps its packet
# (agendacenter.agenda_packet()).
from test_agendacenter import BLANK, COVER, COVER_URL, PACKET, PACKET_URL, Streamed  # noqa: E402


class Packets(Client):
    """The town's site, whose Agenda Center gives a packet, asked for with stream."""

    def get(self, url, stream=False):
        response = super().get(url)
        # A packet is asked for with stream, as every file the archive downloads is (fetch_file()).
        assert stream or url != PACKET_URL
        return Streamed(response.content) if stream else response


def run_packets(files, store, tmp_path, now=NOW, max_documents=200, **settings):
    storage = documents.open_documents(town(**settings), tmp_path)
    client = Packets(files)
    summary = archive.run(town(**settings), client, store, archive.ArchiveStore(storage), now, max_documents)
    return summary, client


def agenda_center_meeting() -> dict:
    return meeting("1", "2026-12-03", agenda_url=COVER_URL)


@pytest.mark.parametrize("agenda", [COVER, BLANK])
def test_an_agenda_center_agenda_of_only_its_files_is_archived_as_its_packet(tmp_path, bucket, agenda):
    summary, client = run_packets({COVER_URL: agenda, PACKET_URL: PACKET}, store_of(agenda_center_meeting()), tmp_path)
    assert client.asked == [COVER_URL, PACKET_URL] and summary["packets"] == 1 and summary["archived"] == 1
    record = bucket.manifest("2026")["documents"][f"1|agenda|{COVER_URL}"]
    assert record["source_url"] == PACKET_URL and record["sha256"] == archive.sha256(PACKET)
    assert record["cover_checked"] is True
    assert bucket.objects[f"{PREFIX}/archive/{record['pdf']}"]["body"] == PACKET


def test_an_agenda_center_agenda_with_its_text_is_archived_as_it_is(tmp_path, bucket):
    summary, client = run_packets({COVER_URL: AGENDA}, store_of(agenda_center_meeting()), tmp_path)
    assert client.asked == [COVER_URL] and summary["packets"] == 0
    record = bucket.manifest("2026")["documents"][f"1|agenda|{COVER_URL}"]
    assert record["source_url"] == COVER_URL and record["sha256"] == archive.sha256(AGENDA)
    assert record["cover_checked"] is True


def test_only_agenda_center_agendas_are_looked_at_for_a_packet(tmp_path, bucket):
    url = "https://city.example/agendas/1.pdf"
    minutes = COVER_URL.replace("/Agenda/", "/Minutes/")
    store = store_of(meeting("1", "2026-12-03", agenda_url=url, minutes_url=minutes))
    summary, client = run_packets({url: COVER, minutes: COVER}, store, tmp_path)
    assert sorted(client.asked) == sorted([url, minutes]) and summary["packets"] == 0
    assert not any("cover_checked" in d for d in bucket.manifest("2026")["documents"].values())


def test_a_packet_the_site_cant_give_now_is_a_failed_try_and_the_last_keeps_the_agenda(tmp_path, bucket):
    files = {COVER_URL: COVER, PACKET_URL: FetchError("HTTP 503", 503)}
    key = f"1|agenda|{COVER_URL}"
    for attempt in range(1, archive.MAX_TRIES):
        summary, _ = run_packets(files, store_of(agenda_center_meeting()), tmp_path, now=days(attempt))
        assert summary["failed"] == 1 and bucket.manifest("2026")["failed"][key]["tries"] == attempt
        assert key not in bucket.manifest("2026")["documents"]
    summary, client = run_packets(files, store_of(agenda_center_meeting()), tmp_path, now=days(archive.MAX_TRIES))
    assert summary["archived"] == 1 and summary["packets"] == 0
    record = bucket.manifest("2026")["documents"][key]
    assert record["source_url"] == COVER_URL and record["sha256"] == archive.sha256(COVER) and record["cover_checked"]
    assert key not in bucket.manifest("2026")["failed"]


def archived_as_it_is(files, store, tmp_path) -> None:
    """Archive the agendas as they are (the site refuses their packets)."""
    refused = {f + "?packet=true": FetchError("HTTP 404", 404) for f in files}
    run_packets({**files, **refused}, store, tmp_path)


def without_cover_checked(bucket) -> None:
    """The manifest as an archive before packets were kept left it."""
    manifest = bucket.manifest("2026")
    for doc in manifest["documents"].values():
        doc.pop("cover_checked", None)
        doc["source_url"] = doc["source_url"].replace("?packet=true", "")
    bucket.objects[f"{PREFIX}/archive/manifests/2026.json"]["body"] = json.dumps(manifest).encode()


def test_a_list_of_files_archived_before_is_looked_at_once_and_replaced_by_its_packet(tmp_path, bucket):
    other = COVER_URL.replace("_12032026-146", "_11052026-141")
    store = store_of(agenda_center_meeting(), meeting("2", "2026-11-05", agenda_url=other))
    # Archived before packets were kept: the list of files, and an agenda with its text.
    archived_as_it_is({COVER_URL: COVER, other: AGENDA}, store, tmp_path)
    without_cover_checked(bucket)
    summary, client = run_packets({COVER_URL: COVER, PACKET_URL: PACKET, other: AGENDA}, store, tmp_path,
                                  now=days(1))
    # Each read from the archive's own copy; only the list of files is downloaded again, with its packet.
    assert client.asked == [COVER_URL, PACKET_URL]
    assert summary["covers_checked"] == 2 and summary["covers_found"] == 1 and summary["packets"] == 1
    documents_ = bucket.manifest("2026")["documents"]
    assert documents_[f"1|agenda|{COVER_URL}"]["sha256"] == archive.sha256(PACKET)
    assert documents_[f"1|agenda|{COVER_URL}"]["source_url"] == PACKET_URL
    assert documents_[f"2|agenda|{other}"]["sha256"] == archive.sha256(AGENDA)
    assert all(d["cover_checked"] for d in documents_.values())
    # Once: the next run reads and downloads nothing.
    summary, client = run_packets({COVER_URL: COVER, PACKET_URL: PACKET, other: AGENDA}, store, tmp_path, now=days(2))
    assert client.asked == [] and summary["covers_checked"] == 0 and summary["manifests_written"] == []


def test_a_list_of_files_whose_download_again_fails_keeps_its_entry(tmp_path, bucket):
    store = store_of(agenda_center_meeting())
    archived_as_it_is({COVER_URL: COVER}, store, tmp_path)
    without_cover_checked(bucket)
    summary, _ = run_packets({}, store, tmp_path, now=days(1))
    assert summary["failed"] == 1 and summary["kept"] == 1
    assert bucket.manifest("2026")["documents"][f"1|agenda|{COVER_URL}"]["sha256"] == archive.sha256(COVER)


def test_lists_of_files_archived_before_are_looked_at_up_to_the_runs_cap(tmp_path, bucket):
    urls = [COVER_URL.replace("-146", f"-{n}") for n in range(3)]
    store = store_of(*(meeting(str(n), "2026-12-03", agenda_url=u) for n, u in enumerate(urls)))
    archived_as_it_is({u: AGENDA + f"% {u}".encode() for u in urls}, store, tmp_path)
    without_cover_checked(bucket)
    summary, client = run_packets({}, store, tmp_path, now=days(1), max_texts_per_run=2)
    assert summary["covers_checked"] == 2 and client.asked == []
    assert sum(1 for d in bucket.manifest("2026")["documents"].values() if d.get("cover_checked")) == 2


def test_a_list_of_files_found_and_not_downloaded_yet_isnt_read_again(tmp_path, bucket):
    store = store_of(agenda_center_meeting())
    archived_as_it_is({COVER_URL: COVER}, store, tmp_path)
    without_cover_checked(bucket)
    # The run's cap leaves it: it's marked, and the next run downloads it without reading the archive's copy again.
    summary, client = run_packets({}, store, tmp_path, now=days(1), max_documents=0)
    assert summary["covers_found"] == 1 and client.asked == []
    assert bucket.manifest("2026")["documents"][f"1|agenda|{COVER_URL}"]["packet_due"] is True
    storage = documents.open_documents(town(), tmp_path)
    client = Packets({COVER_URL: COVER, PACKET_URL: PACKET})
    summary = archive.run(town(), client, store, archive.ArchiveStore(storage), days(2), 200)
    assert summary["covers_checked"] == 0 and summary["packets"] == 1
    record = bucket.manifest("2026")["documents"][f"1|agenda|{COVER_URL}"]
    assert record["sha256"] == archive.sha256(PACKET) and "packet_due" not in record


def test_an_archived_copy_that_cant_be_read_is_downloaded_again(tmp_path, bucket):
    store = store_of(agenda_center_meeting())
    archived_as_it_is({COVER_URL: COVER}, store, tmp_path)
    without_cover_checked(bucket)
    del bucket.objects[f"{PREFIX}/archive/pdf/{archive.sha256(COVER)}.pdf"]
    summary, client = run_packets({COVER_URL: COVER, PACKET_URL: PACKET}, store, tmp_path, now=days(1))
    assert client.asked == [COVER_URL, PACKET_URL] and summary["packets"] == 1


def test_a_packet_that_times_out_doesnt_stop_the_hosts_other_links(tmp_path, bucket):
    other = COVER_URL.replace("_12032026-146", "_11052026-141")
    store = store_of(agenda_center_meeting(), meeting("2", "2026-11-05", agenda_url=other))
    files = {COVER_URL: COVER, PACKET_URL: FetchError("timed out", None, "timeout"), other: AGENDA}
    summary, client = run_packets(files, store, tmp_path)
    assert client.asked == [COVER_URL, PACKET_URL, other]
    assert summary["failed"] == 1 and summary["archived"] == 1 and summary["unreachable"] == 0


def test_the_listing_passs_store_is_kept_in_the_archive_and_read_back(tmp_path, bucket):
    config = town(since="2025-01-01")
    store = archive.ArchiveStore(documents.open_documents(config, tmp_path))
    now = datetime(2026, 12, 10, tzinfo=ZoneInfo("America/New_York"))
    assert store.read_listing_kept(now) == (None, {})
    meetings = {"1": meeting("1", "2025-02-03", agenda_url="https://city.example/a1")}
    store.write_listing_kept(meetings, "gloucester", now)
    assert store.read_listing_kept(now) == (meetings, {})
    # The readers' notes on the store are kept with it, in the same file.
    notes = {"opengov_status.json": {"history": {"Foster": {"read": "2026-12-09"}}}}
    store.write_listing_kept(meetings, "gloucester", now, notes)
    assert store.read_listing_kept(now) == (meetings, notes)


def test_a_kept_listing_store_the_bucket_cant_read_is_kept_as_it_is(tmp_path, bucket, monkeypatch):
    config = town(since="2025-01-01")
    store = archive.ArchiveStore(documents.open_documents(config, tmp_path))

    def fails(**kwargs):
        raise RuntimeError("SlowDown: please reduce your request rate")
    monkeypatch.setattr(store.storage.client, "get_object", fails)
    assert store.read_listing_kept(datetime(2026, 12, 10, tzinfo=ZoneInfo("America/New_York"))) == \
        (archive.archive_listing.UNREADABLE, {})


class Gate:
    """A stand-in for the archive's vendor gate: each enter and release, in order. busy: per vendor, how many times
    it has no turn free (True: always); only: the vendors it limits (None: all)."""

    def __init__(self, busy=None, only=None):
        self.busy, self.calls, self.only = dict(busy or {}), [], only

    def limits(self, vendor):
        return self.only is None or vendor in self.only

    def enter(self, vendor):
        self.calls.append(("enter", vendor))
        left = self.busy.get(vendor, 0)
        if left is True or left:
            if left is not True:
                self.busy[vendor] = left - 1
            raise FetchError(f"{vendor}: no turn free", None, VENDOR_BUSY_KIND)

    def release(self, vendor):
        self.calls.append(("release", vendor))


def vendors_by_letter(monkeypatch):
    # The link's last letter names its vendor: a, b.
    monkeypatch.setattr(archive, "vendor_of", lambda meeting, url: url[-1])


def items(*urls):
    return [{"meeting": {}, "url": u} for u in urls]


def test_links_are_read_a_vendor_at_a_time_holding_its_turn(monkeypatch):
    vendors_by_letter(monkeypatch)
    gate, counts = Gate(), {"refused": 0}
    got = [w["url"] for w in archive.in_turns(gate, items("1a", "2b", "3a", "4b"), counts)]
    # The vendors in the order of their newest link, each one's links in order.
    assert got == ["1a", "3a", "2b", "4b"]
    assert gate.calls == [("enter", "a"), ("release", "a"), ("enter", "b"), ("release", "b")]
    # Without a gate: as they are.
    assert [w["url"] for w in archive.in_turns(None, items("1a", "2b", "3a"), counts)] == ["1a", "2b", "3a"]


def test_a_busy_vendor_is_asked_again_after_the_others_then_waits(monkeypatch):
    vendors_by_letter(monkeypatch)
    paused = []
    gate, counts = Gate(busy={"a": 1}), {"refused": 0}
    got = archive.in_turns(gate, items("1a", "2b"), counts, sleep=paused.append)
    assert [w["url"] for w in got] == ["2b", "1a"] and counts["refused"] == 0
    # Busy BUSY_TRIES times: its links are refused, and counted as never given.
    gate, counts = Gate(busy={"a": True}), {"refused": 0}
    got = archive.in_turns(gate, items("1a", "2b", "3a"), counts, sleep=paused.append)
    assert [w["url"] for w in got] == ["2b"]
    assert counts["refused"] == 2 and counts["vendor_busy"] == 2
    assert [c for c in gate.calls if c == ("enter", "a")] == [("enter", "a")] * archive.BUSY_TRIES


def test_a_vendors_turn_is_held_a_slice_at_a_time(monkeypatch):
    vendors_by_letter(monkeypatch)
    monkeypatch.setattr(archive, "TURN_LINKS", 1)
    paused, gate = [], Gate()
    got = archive.in_turns(gate, items("1a", "2a", "3b", "4a"), {"refused": 0}, sleep=paused.append)
    # A slice of each vendor in turn, round and round: one vendor's backlog doesn't hold another's links back.
    assert [w["url"] for w in got] == ["1a", "3b", "2a", "4a"]
    assert gate.calls == [("enter", "a"), ("release", "a"), ("enter", "b"), ("release", "b"),
                          ("enter", "a"), ("release", "a"), ("enter", "a"), ("release", "a")]
    # Before taking a vendor's turn again, a pause long enough for a run waiting at the gate to take it: TURN_PAUSE
    # from when it was let go (b's slice here took no time).
    assert len(paused) == 2 and all(archive.TURN_PAUSE - 1 < p <= archive.TURN_PAUSE for p in paused)


def test_no_turn_is_asked_for_after_the_downloads_end(monkeypatch):
    vendors_by_letter(monkeypatch)
    gate, counts = Gate(), {"refused": 0}
    assert list(archive.in_turns(gate, items("1a", "2b"), counts, until=-1.0)) == []
    assert gate.calls == [] and counts["waiting"] == 2


def test_a_run_counts_a_busy_vendors_links_refused_not_waiting(tmp_path, bucket, monkeypatch):
    vendors_by_letter(monkeypatch)
    monkeypatch.setattr(archive, "TURN_PAUSE", 0)
    store = store_of(*(meeting(str(i), f"2026-0{i}-01", agenda_url=f"https://city.example/{i}{v}")
                       for i, v in ((3, "a"), (2, "b"), (1, "b"))))
    files = {f"https://city.example/{i}{v}": AGENDA for i, v in ((3, "a"), (2, "b"), (1, "b"))}
    summary = archive.run(town(), Client(files), store,
                          archive.ArchiveStore(documents.open_documents(town(), tmp_path)), NOW, 3,
                          gate=Gate(busy={"a": True}))
    # a stays busy: its link is refused, not left waiting; b's two are read.
    assert summary["refused"] == 1 and summary["archived"] + summary["already_archived"] == 2
    assert summary["waiting"] == 0


def test_a_skipped_vendor_takes_no_turn(monkeypatch):
    vendors_by_letter(monkeypatch)
    gate = Gate()
    assert [w["url"] for w in archive.in_turns(gate, items("1a", "2b"), {"refused": 0}, ("a",))] == ["1a", "2b"]
    assert ("enter", "a") not in gate.calls


def test_a_turn_is_let_go_when_the_run_stops_partway(tmp_path, bucket):
    files, store = five_agendas()
    gate = Gate()
    summary = archive.run(town(), Client(files), store,
                          archive.ArchiveStore(documents.open_documents(town(), tmp_path)), NOW, 2, gate=gate)
    # The cap stops the loop partway through the vendor's links: its turn is let go then, not at the process's end.
    assert summary["archived"] == 2 and gate.calls[-1][0] == "release"
    assert [k for k, _ in gate.calls].count("enter") == [k for k, _ in gate.calls].count("release")


def test_a_run_downloads_with_the_gate_and_counts_a_busy_vendors_links_refused(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(archive, "TURN_PAUSE", 0)
    files, store = five_agendas()
    summary = archive.run(town(), Client(files), store,
                          archive.ArchiveStore(documents.open_documents(town(), tmp_path)), NOW, 200,
                          gate=Gate(busy={archive.vendor_of({}, "https://city.example/a1"): True}))
    assert summary["refused"] == 5 and summary["archived"] == 0


def test_the_archive_gate_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("PUBLICK_DRY_RUN", raising=False)
    monkeypatch.setenv(archive.VENDOR_GATE_ENV, "python3 gate.py gate")
    gate = archive.archive_gate()
    assert gate.command == ["python3", "gate.py", "gate"] and gate.limits("anyone")
    gate = archive.archive_gate(("opengov",))
    assert gate.limits("opengov") and not gate.limits("civicplus")
    monkeypatch.setenv("PUBLICK_DRY_RUN", "1")
    assert archive.archive_gate() is None
    monkeypatch.delenv(archive.VENDOR_GATE_ENV)
    monkeypatch.delenv("PUBLICK_DRY_RUN")
    assert archive.archive_gate() is None


def test_a_vendor_the_gate_doesnt_limit_takes_no_turn_and_no_pause(monkeypatch):
    vendors_by_letter(monkeypatch)
    monkeypatch.setattr(archive, "TURN_LINKS", 1)
    paused, gate = [], Gate(only={"a"})
    got = archive.in_turns(gate, items("1b", "2b", "3a", "4b"), {"refused": 0}, sleep=paused.append)
    # b isn't limited: read a slice at a time in its place in the line, with no turn asked and no pause.
    assert [w["url"] for w in got] == ["1b", "3a", "2b", "4b"]
    assert gate.calls == [("enter", "a"), ("release", "a")] and paused == []


def test_links_gone_take_no_turn_and_dont_fill_a_slice(monkeypatch):
    vendors_by_letter(monkeypatch)
    monkeypatch.setattr(archive, "TURN_LINKS", 1)
    gone = {"1a", "2a", "3a"}
    paused, gate = [], Gate()
    got = archive.in_turns(gate, items("1a", "2a", "3a"), {"refused": 0}, sleep=paused.append,
                           gone=lambda item: item["url"] in gone)
    # A host that refused the run: its links are passed over with no turn and no pause.
    assert [w["url"] for w in got] == ["1a", "2a", "3a"] and gate.calls == [] and paused == []
    gone, gate = {"2a", "3a"}, Gate()
    got = archive.in_turns(gate, items("1a", "2a", "3a", "4a"), {"refused": 0}, sleep=paused.append,
                           gone=lambda item: item["url"] in gone)
    # Within a held slice, a link gone doesn't count towards it.
    assert [w["url"] for w in got] == ["1a", "2a", "3a", "4a"]
    assert gate.calls == [("enter", "a"), ("release", "a"), ("enter", "a"), ("release", "a")]


def test_a_turn_is_let_go_when_the_run_breaks_on_an_error(monkeypatch):
    vendors_by_letter(monkeypatch)
    gate = Gate()
    try:
        for _ in archive.in_turns(gate, items("1a", "2a"), {"refused": 0}):
            raise RuntimeError("a bug in the loop")
    except RuntimeError:
        pass
    assert gate.calls == [("enter", "a"), ("release", "a")]


def test_a_vendors_pause_isnt_skipped_for_a_slice_of_another_that_took_no_time(monkeypatch):
    vendors_by_letter(monkeypatch)
    monkeypatch.setattr(archive, "TURN_LINKS", 1)
    paused, gate = [], Gate(only={"a"})
    gone = {"2b", "4b"}
    got = archive.in_turns(gate, items("1a", "2b", "3a", "4b"), {"refused": 0}, sleep=paused.append,
                           gone=lambda item: item["url"] in gone)
    # b's slice between a's two turns asked nothing: a still waits TURN_PAUSE after it let go before asking again.
    assert [w["url"] for w in got] == ["1a", "2b", "3a", "4b"]
    assert len(paused) == 1 and archive.TURN_PAUSE - 1 < paused[0] <= archive.TURN_PAUSE


def test_a_busy_vendors_links_gone_are_passed_over_not_counted_waiting(monkeypatch):
    vendors_by_letter(monkeypatch)
    counts = {"refused": 0}
    got = archive.in_turns(Gate(busy={"a": True}), items("1a", "2a"), counts, sleep=lambda s: None,
                           gone=lambda item: item["url"] == "2a")
    assert [w["url"] for w in got] == ["2a"] and counts["refused"] == 1 and counts["vendor_busy"] == 1
