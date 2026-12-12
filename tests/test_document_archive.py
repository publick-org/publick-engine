"""The archive of agendas and minutes the meetings link but the town's data doesn't hold (pipeline/document_archive.py)."""

import copy
import io
import json
import subprocess
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_wordfile import MINUTES

from pipeline import document_archive as archive
from pipeline import documents, pdftext, wordfile
from pipeline.config import load_config
from pipeline.http import VENDOR_BUSY_KIND, BrowserCheck, FetchError, NetworkBlock, Refused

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
        return {"Contents": [{"Key": k} for k in page], "IsTruncated": more,
                **({"NextContinuationToken": str(start + self.page_size)} if more else {})}

    def manifest(self, year: str) -> dict:
        return json.loads(self.objects[f"{PREFIX}/archive/manifests/{year}.json"]["body"])


class Response:
    def __init__(self, content: bytes):
        self.content = content


class Client:
    """The town's site: a file for each address, a FetchError for any other."""

    def __init__(self, files: dict):
        self.files = files
        self.asked = []

    def get(self, url):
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


def run(config, files, store, tmp_path, max_documents=200, deadline=None, now=NOW):
    storage = documents.open_documents(config, tmp_path)
    client = Client(files)
    summary = archive.run(config, client, store, archive.ArchiveStore(storage), now, max_documents, deadline)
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


def test_a_second_run_downloads_nothing_already_archived(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    written = dict(bucket.objects)
    summary, client = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert client.asked == [] and summary["wanted"] == 0 and summary["manifests_written"] == []
    assert summary["kept"] == 1
    assert bucket.objects == written


def test_a_town_with_nothing_to_archive_gets_one_empty_manifest(tmp_path, bucket):
    held = {"id": "77", "file": "77.pdf", "sha256": archive.sha256(AGENDA)}
    store = store_of(meeting("1", "2026-03-02", agendas=[held]))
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
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a.doc"))
    run(town(), {"https://city.example/a.doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 an old Word file"}, store, tmp_path)
    assert bucket.manifest("2026")["failed"]["1|agenda|https://city.example/a.doc"]["tries"] == archive.MAX_TRIES
    summary, client = run(town(), {}, store, tmp_path)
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
        if "/manifests/" in kw["Key"]:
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

    def get(url):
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


@pytest.mark.parametrize("refusal", [Refused("lane refused", 403), FetchError("no turn", None, VENDOR_BUSY_KIND)])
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

    def slow_get(url):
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
