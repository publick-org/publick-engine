"""A town's full-text search file (pipeline/fulltext_index.py), built from its archive's manifests and texts."""

import gzip
import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_document_archive import PREFIX, Bucket, town

from pipeline import document_archive as archive
from pipeline import documents
from pipeline import fulltext_index as fi

NOW = datetime(2026, 12, 12, 3, 0, tzinfo=ZoneInfo("America/New_York"))
A, B, C = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
def bucket(monkeypatch):
    monkeypatch.delenv("DOCUMENTS_LOCAL", raising=False)
    monkeypatch.delenv("PUBLICK_DRY_RUN", raising=False)
    bucket = Bucket()
    monkeypatch.setattr(documents, "make_client", lambda settings: bucket)
    return bucket


def store(tmp_path):
    return archive.ArchiveStore(documents.open_documents(town(), tmp_path))


def put(bucket, path, body):
    bucket.objects[f"{PREFIX}/{path}"] = {"body": body if isinstance(body, bytes) else body.encode(),
                                          "type": "", "cache": ""}


def manifest(bucket, year, documents_):
    put(bucket, f"archive/manifests/{year}.json",
        json.dumps({"format": "publick-archive", "version": 1, "year": year, "documents": documents_, "failed": {}}))


def entry(sha, date, kind, meeting, **more):
    return {"sha256": sha, "date": date, "kind": kind, "meeting": meeting, "board": "Planning Board",
            "title": "Planning Board", "source_url": f"https://town.example/{sha[:4]}", "text": f"text/{sha}.txt",
            **more}


def setup(bucket):
    manifest(bucket, "2026", {
        "1|minutes|held": entry(A, "2026-03-02", "minutes", "1", held="minutes/1.pdf", text_from="layout"),
        "2|agenda|https://town.example/b": entry(B, "2026-02-01", "agenda", "2", pdf=f"pdf/{B}.pdf",
                                                  text_from="ocr", ocr_pages=[60, 75]),
        "2|agenda|held": entry(B, "2026-02-01", "agenda", "2", held="agendas/2.pdf", text_from="ocr"),
        "1|transcript|youtube-x": entry(C, "2026-03-02", "transcript", "1", held="transcripts/youtube-x.txt",
                                        text_from="machine transcript"),
        "3|minutes|https://town.example/scan": {**entry("d" * 64, "2026-01-05", "minutes", "3"), "text": None},
    })
    put(bucket, f"archive/text/{A}.txt", "The board voted 5-0 to approve the short-term rentals ordinance.")
    put(bucket, f"archive/text/{B}.txt", "Public hearing: variance for 12 Main Street.")
    put(bucket, f"archive/text/{C}.txt", "[0:12:03] Councilor Beck moved to approve the rentals ordinance.")


def opened(bucket):
    body = gzip.decompress(bucket.objects[f"{PREFIX}/archive/search/fulltext.sqlite.gz"]["body"])
    db = sqlite3.connect(":memory:")
    db.deserialize(body)
    return db


def test_builds_one_file_of_every_listed_text(tmp_path, bucket):
    setup(bucket)
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert summary["written"] and summary["documents"] == 3 and summary["entries"] == 3 and summary["texts_read"] == 3
    saved = bucket.objects[f"{PREFIX}/archive/search/fulltext.sqlite.gz"]
    assert saved["cache"] == fi.SEARCH_CACHE and saved["type"] == "application/gzip"
    db = opened(bucket)
    meta = dict(db.execute("SELECT key, value FROM meta"))
    assert meta["format"] == fi.FORMAT and meta["version"] == "1" and meta["town"] == "gloucester"
    assert meta["built_at"] == "2026-12-12T03:00:00-05:00"
    rows = db.execute("""SELECT e.kind, e.source, e.text_from, e.copy, e.record FROM fulltext
                         JOIN entries e ON e.text_id = fulltext.rowid
                         WHERE fulltext MATCH 'rental ordinance' ORDER BY e.kind""").fetchall()
    assert rows == [("minutes", "site", "layout", "minutes/1.pdf", f"https://town.example/{A[:4]}"),
                    ("transcript", "recording", "machine transcript", "transcripts/youtube-x.txt",
                     f"https://town.example/{C[:4]}")]
    # A file listed for a meeting twice (its link and the site's own) is one entry, the site's; its text is kept once.
    listings = db.execute("SELECT source, copy, ocr_pages FROM entries WHERE kind = 'agenda'").fetchall()
    assert listings == [("site", "agendas/2.pdf", None)]
    assert db.execute("SELECT count(*) FROM texts").fetchone() == (3,)


def test_an_unchanged_archive_writes_nothing_and_a_change_reads_only_new_texts(tmp_path, bucket):
    setup(bucket)
    fi.update(store(tmp_path), "gloucester", NOW)
    written = bucket.objects[f"{PREFIX}/archive/search/fulltext.sqlite.gz"]
    # An unchanged night reads the small file of its digest, not the search file.
    asked = []
    get = bucket.get_object
    bucket.get_object = lambda Bucket, Key: (asked.append(Key), get(Bucket=Bucket, Key=Key))[1]
    again = fi.update(store(tmp_path), "gloucester", NOW)
    bucket.get_object = get
    assert not again["written"] and bucket.objects[f"{PREFIX}/archive/search/fulltext.sqlite.gz"] is written
    assert not any(k.endswith("fulltext.sqlite.gz") for k in asked)
    about = json.loads(bucket.objects[f"{PREFIX}/archive/search/fulltext.json"]["body"])
    assert about["format"] == fi.FORMAT and about["documents"] == 3 and about["bytes"] == len(written["body"])
    assert about["database_bytes"] == len(gzip.decompress(written["body"]))
    # A document gone from the manifests is gone from the file; the texts it keeps aren't read again.
    data = json.loads(bucket.objects[f"{PREFIX}/archive/manifests/2026.json"]["body"])
    del data["documents"]["1|transcript|youtube-x"]
    manifest(bucket, "2026", data["documents"])
    del bucket.objects[f"{PREFIX}/archive/text/{A}.txt"]
    changed = fi.update(store(tmp_path), "gloucester", NOW)
    assert changed["written"] and changed["texts_read"] == 0 and changed["documents"] == 2
    assert opened(bucket).execute("SELECT count(*) FROM entries WHERE kind = 'transcript'").fetchone() == (0,)


def test_a_text_that_cant_be_read_is_left_out_and_read_again_next_night(tmp_path, bucket):
    setup(bucket)
    del bucket.objects[f"{PREFIX}/archive/text/{C}.txt"]
    first = fi.update(store(tmp_path), "gloucester", NOW)
    assert first["written"] and first["documents"] == 2 and first["errors"]
    put(bucket, f"archive/text/{C}.txt", "[0:12:03] The transcript, readable now.")
    second = fi.update(store(tmp_path), "gloucester", NOW)
    assert second["written"] and second["texts_read"] == 1 and second["documents"] == 3


# Gzipped with no time in their header, and named, so every worker collects the same tests.
@pytest.mark.parametrize("body", [b"not gzip", gzip.compress(b"x" * 1000, mtime=0)[:12] + b"\xff" * 40,
                                  gzip.compress(b"not sqlite", mtime=0)],
                         ids=["not gzip", "damaged", "not sqlite"])
def test_a_last_file_that_cant_be_read_is_built_again_from_the_texts(tmp_path, bucket, body):
    setup(bucket)
    put(bucket, "archive/search/fulltext.sqlite.gz", body)
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert summary["written"] and summary["texts_read"] == 3


def test_a_text_read_again_under_the_same_sha_is_taken_anew(tmp_path, bucket):
    setup(bucket)
    data = json.loads(bucket.objects[f"{PREFIX}/archive/manifests/2026.json"]["body"])
    data["documents"]["1|minutes|held"].update(text_from="text layer", short_text=True)
    manifest(bucket, "2026", data["documents"])
    put(bucket, f"archive/text/{A}.txt", "RECEIVED")
    fi.update(store(tmp_path), "gloucester", NOW)
    # The scan's stamp gives way to a reading, saved under the same sha256.
    data["documents"]["1|minutes|held"].update(text_from="language model")
    del data["documents"]["1|minutes|held"]["short_text"]
    manifest(bucket, "2026", data["documents"])
    put(bucket, f"archive/text/{A}.txt", "Minutes, read by a model: the rentals ordinance passed.")
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert summary["written"] and summary["texts_read"] == 1
    assert opened(bucket).execute("SELECT text FROM texts WHERE sha256 = ?", (A,)).fetchone()[0].startswith("Minutes")


def test_a_change_to_any_field_kept_is_built(tmp_path, bucket):
    setup(bucket)
    fi.update(store(tmp_path), "gloucester", NOW)
    data = json.loads(bucket.objects[f"{PREFIX}/archive/manifests/2026.json"]["body"])
    data["documents"]["2|agenda|held"]["ocr_pages"] = [10, 12]
    manifest(bucket, "2026", data["documents"])
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert summary["written"] and summary["texts_read"] == 0


def test_a_dry_run_builds_nothing(tmp_path, bucket, monkeypatch):
    monkeypatch.setattr(fi, "dry_run", lambda: True)
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert not summary["written"] and summary["skipped"] and not bucket.objects


def test_a_town_with_no_archive_gets_an_empty_file(tmp_path, bucket):
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert summary["written"] and summary["documents"] == 0
    assert dict(opened(bucket).execute("SELECT key, value FROM meta"))["entries"] == "0"


def test_the_archive_run_builds_the_search_file(tmp_path, bucket, monkeypatch, capsys):
    setup(bucket)
    config = town()
    monkeypatch.setattr(archive, "load_config", lambda name: config)
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text("{}")
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    assert archive.main() == 0
    out = capsys.readouterr().out
    summary = json.loads(out[out.index("{"):out.rindex("}") + 1])
    # The run lets go of held entries whose meetings the data no longer has (none here): the archive's own remains.
    assert summary["search"]["written"] and summary["search"]["documents"] == 1
    assert opened(bucket).execute("SELECT kind, source FROM entries").fetchall() == [("agenda", "archive")]


def test_a_search_file_that_fails_is_a_warning_not_a_failed_run(tmp_path, bucket, monkeypatch, capsys):
    config = town()
    monkeypatch.setattr(archive, "load_config", lambda name: config)
    monkeypatch.setattr(archive.archive_listing, "due", lambda *a: False)
    monkeypatch.setattr(archive.ArchiveStore, "read_listing", lambda self: None)
    monkeypatch.setattr(fi, "update", lambda *a: 1 / 0)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text("{}")
    monkeypatch.setattr("sys.argv", ["document_archive", "--town", "gloucester", "--data", str(tmp_path)])
    assert archive.main() == 0
    assert "::warning::The search file could not be built or saved: ZeroDivisionError" in capsys.readouterr().out


def test_a_withheld_document_is_left_out_of_the_search_file(tmp_path, bucket):
    setup(bucket)
    fi.update(store(tmp_path), "gloucester", NOW)
    data = json.loads(bucket.objects[f"{PREFIX}/archive/manifests/2026.json"]["body"])
    data["documents"]["1|minutes|held"].update(text=None, withheld=True)
    manifest(bucket, "2026", data["documents"])
    summary = fi.update(store(tmp_path), "gloucester", NOW)
    assert summary["written"] and summary["documents"] == 2
    db = opened(bucket)
    assert db.execute("SELECT count(*) FROM texts WHERE sha256 = ?", (A,)).fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM fulltext WHERE fulltext MATCH 'ordinance'").fetchone() == (1,)
