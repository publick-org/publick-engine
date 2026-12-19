"""A town's archive's recent changes (pipeline/archive_changes.py), and the archive run writing them
(pipeline/document_archive.py)."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from test_document_archive import AGENDA, NOW, PREFIX, bucket, meeting, run, store_of, town, use_buckets  # noqa: F401

from pipeline import archive_changes as changes
from pipeline import document_archive as archive
from pipeline import documents

ZONE = ZoneInfo("America/New_York")
AT = datetime(2026, 12, 10, 3, 0, tzinfo=ZONE)


def place(meeting, url):
    return "host"


def record(meeting_id, kind, at, **extra):
    return {"meeting": meeting_id, "kind": kind, "date": "2026-11-02", "board": "City Council", "title": "Meeting",
            "source_url": f"https://city.example/{meeting_id}-{kind}", "sha256": f"{meeting_id}-{kind}",
            "pdf": f"pdf/{meeting_id}-{kind}.pdf", "text": "text/x.txt", "text_from": "layout",
            "archived_at": at.isoformat(timespec="seconds"), **extra}


def manifests(*entries):
    """{year: manifest} of (key, record) pairs, or records keyed as links are."""
    out = {}
    for i, e in enumerate(entries):
        key, r = e if isinstance(e, tuple) else (f"{e['meeting']}|{e['kind']}|https://x.example/{i}", e)
        out.setdefault(r["date"][:4], {"documents": {}})["documents"][key] = r
    return out


def feed(found, now=AT, **kw):
    return changes.changes(found, {}, town(), place, archive.is_held_key, now, **kw)


def test_the_window_newest_first():
    found = feed(manifests(
        record("1", "agenda", AT - timedelta(days=1)),
        record("2", "minutes", AT - timedelta(hours=1)),
        record("3", "minutes", AT - timedelta(days=30)),     # the cutoff itself is out
        record("4", "minutes", AT - timedelta(days=29, hours=23)),
        record("5", "minutes", AT + timedelta(hours=1)),      # after the run's time: not this run's
        record("6", "minutes", AT, archived_at="2026-12-10T03:00:00"),  # no offset: not a time this reads
    ))
    assert found["format"] == changes.FORMAT and found["version"] == changes.VERSION
    assert found["town"] == town()["slug"] and found["updated"] == "2026-12-10T03:00:00-05:00"
    assert found["complete_after"] == "2026-11-10T03:00:00-05:00"
    assert [(c["meeting"], c["kind"]) for c in found["changes"]] == [("2", "minutes"), ("1", "agenda"),
                                                                     ("4", "minutes")]
    first = found["changes"][0]
    assert first == {"at": "2026-12-10T02:00:00-05:00", "meeting": "2", "date": "2026-11-02",
                     "board": "City Council", "title": "Meeting", "kind": "minutes", "document": "2-minutes",
                     "url": "https://city.example/2-minutes", "text_from": "layout", "pdf": "pdf/2-minutes.pdf",
                     "source": "town/minutes/host"}


def test_held_documents_transcripts_and_withheld_texts():
    found = feed(manifests(
        ("1|minutes|held", record("1", "minutes", AT, pdf=None, held="minutes/1.pdf")),
        ("1|transcript|r1", record("1", "transcript", AT, pdf=None, held="transcripts/r1.txt",
                                   text_from="machine transcript")),
        ("2|minutes|held", record("2", "minutes", AT, pdf=None, held="minutes/2.pdf", text=None, text_from=None,
                                  withheld=True)),
    ))
    by = {(c["meeting"], c["kind"]): c for c in found["changes"]}
    assert by[("1", "minutes")]["held"] == "minutes/1.pdf" and "pdf" not in by[("1", "minutes")]
    # A transcript is no source's.
    assert by[("1", "transcript")]["text_from"] == "machine transcript" and "source" not in by[("1", "transcript")]
    assert by[("2", "minutes")]["withheld"] is True and by[("2", "minutes")]["text_from"] is None


def test_a_link_to_a_held_file_is_listed_once():
    found = feed(manifests(
        ("1|minutes|held", record("1", "minutes", AT, pdf=None, held="minutes/1.pdf")),
        ("1|minutes|https://city.example/m1", record("1", "minutes", AT, pdf=None, held="minutes/1.pdf")),
    ))
    assert len(found["changes"]) == 1


def test_only_the_sources_counted():
    found = feed(manifests(record("1", "agenda", AT), record("1", "minutes", AT), record("1", "packet", AT)),
                 only={"town/minutes/host"})
    assert [c["kind"] for c in found["changes"]] == ["minutes"]


def test_past_the_limit_whole_moments_are_left_out():
    later, earlier = AT - timedelta(hours=1), AT - timedelta(days=2)
    found = feed(manifests(record("1", "agenda", later), record("2", "agenda", earlier),
                           record("3", "agenda", earlier)), limit=2)
    assert [c["meeting"] for c in found["changes"]] == ["1"]
    assert found["complete_after"] == earlier.isoformat(timespec="seconds")


def test_no_manifests():
    found = feed({})
    assert found["changes"] == [] and found["complete_after"] == "2026-11-10T03:00:00-05:00"


def test_the_run_writes_its_changes_beside_the_holdings(tmp_path, bucket):  # noqa: F811
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    store_ = archive.ArchiveStore(documents.open_documents(town(), tmp_path))
    assert archive.write_changes(store_, town(), {}, NOW) == {
        "changes": 1, "complete_after": changes.stamp(NOW - timedelta(days=changes.DAYS))}
    written = json.loads(bucket.objects[f"{PREFIX}/archive/changes.json"]["body"])
    [entry] = written["changes"]
    assert entry["meeting"] == "1" and entry["kind"] == "agenda" and entry["url"] == "https://city.example/a1"
    assert entry["source"] == "town/agendas/city.example" and entry["pdf"].startswith("pdf/")


def test_a_changes_file_that_cant_be_saved_is_a_warning(tmp_path, bucket, monkeypatch):  # noqa: F811
    store_ = archive.ArchiveStore(documents.open_documents(town(), tmp_path))

    def fail(found):
        raise RuntimeError("bucket down")

    monkeypatch.setattr(store_, "write_changes", fail)
    assert archive.write_changes(store_, town(), {}, NOW) == {
        "error": "The changes file could not be built or saved: RuntimeError: bucket down"}
