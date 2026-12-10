"""The archive of agendas and minutes the meetings link but the town's data doesn't hold (pipeline/document_archive.py)."""

import copy
import io
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_wordfile import MINUTES

from pipeline import document_archive as archive
from pipeline import documents, wordfile
from pipeline.config import load_config
from pipeline.http import FetchError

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


def run(config, files, store, tmp_path, max_documents=200, deadline=None):
    storage = documents.open_documents(config, tmp_path)
    client = Client(files)
    summary = archive.run(config, client, store, archive.ArchiveStore(storage), NOW, max_documents, deadline)
    return summary, client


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
    assert bucket.objects == written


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
        summary, client = run(town(), {}, store, tmp_path)
        assert client.asked == ["https://city.example/gone"] and summary["failed"] == 1
        failed = bucket.manifest("2026")["failed"]["1|agenda|https://city.example/gone"]
        assert failed["tries"] == attempt and "404" in failed["error"]
    summary, client = run(town(), {}, store, tmp_path)
    assert client.asked == [] and summary["wanted"] == 0


def test_a_link_that_works_later_is_archived_and_no_longer_failed(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {}, store, tmp_path)
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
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


def test_stops_at_the_deadline(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, client = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path, deadline=0.0)
    assert client.asked == [] and summary["waiting"] == 1 and summary["manifests_written"] == []


def test_a_bucket_that_refuses_writes_stops_the_run(tmp_path, bucket):
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"),
                     meeting("2", "2026-02-02", agenda_url="https://city.example/a2"))
    bucket.fail_puts = True
    summary, client = run(town(), {"https://city.example/a1": AGENDA, "https://city.example/a2": OTHER}, store, tmp_path)
    assert client.asked == ["https://city.example/a1"] and summary["waiting"] == 2
    assert "could not save archive/pdf" in summary["errors"][0] and summary["manifests_written"] == []


def test_manifests_are_listed_page_by_page(tmp_path, bucket):
    bucket.page_size = 1
    for year in ("2024", "2025", "2026"):
        bucket.objects[f"{PREFIX}/archive/manifests/{year}.json"] = {"body": b"{}"}
    bucket.objects[f"{PREFIX}/archive/manifests/notes.txt"] = {"body": b""}
    storage = documents.open_documents(town(), tmp_path)
    assert archive.ArchiveStore(storage).manifest_years() == ["2024", "2025", "2026"]


def test_a_scan_is_read_by_tesseract_where_there_is_one(tmp_path, bucket, monkeypatch):
    scan = wordfile.text_pdf([""], "Scanner")
    monkeypatch.setattr(archive, "ocr", lambda content: "Minutes of the Board of Health, read from the scan.")
    store = store_of(meeting("1", "2026-03-02", minutes_url="https://city.example/m1"))
    summary, _ = run(town(), {"https://city.example/m1": scan}, store, tmp_path)
    record = bucket.manifest("2026")["documents"]["1|minutes|https://city.example/m1"]
    assert summary["ocr"] == 1 and record["text_from"] == "ocr"
    assert bucket.objects[f"{PREFIX}/archive/{record['text']}"]["body"].startswith(b"Minutes of the Board")


def test_a_scan_without_tesseract_is_kept_without_text(tmp_path, bucket):
    scan = wordfile.text_pdf([""], "Scanner")
    store = store_of(meeting("1", "2026-03-02", minutes_url="https://city.example/m1"))
    summary, _ = run(town(), {"https://city.example/m1": scan}, store, tmp_path)
    record = bucket.manifest("2026")["documents"]["1|minutes|https://city.example/m1"]
    assert summary["no_text"] == 1 and record["text"] is None and record["pdf"]


def test_ocr_reads_a_rendered_page(monkeypatch):
    monkeypatch.undo()
    if not archive.ocr_available():
        pytest.skip("no Tesseract here")
    text = archive.ocr(text_pdf("The Board of Health met on Tuesday."))
    assert "Board of Health" in text


def test_a_dry_run_keeps_what_it_would_save_in_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLICK_DRY_RUN", "1")
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert summary["archived"] == 1
    assert (tmp_path / "meetings" / "archive" / "manifests" / "2026.json").exists()
