"""The command line every meetings platform's reader shares (pipeline/meeting_reader.py)."""

import json

import pytest

from pipeline import meeting_reader
from pipeline.files import save_json
from pipeline.http import FetchError, HostLimiter
from pipeline.meeting_reader import Reader, new_names, previous_status

MEETING = {"id": "example-1", "source": "example", "date": "2026-12-09", "start_time": "18:00",
           "body": "Planning Board", "title": "Planning Board", "status": "scheduled", "slug": "2026-12-09-planning-board"}
CONFIG = {"slug": "town", "site": {"user_agent": "publick-test"}, "example_meetings": {"request_delay": 4.0}}


def test_new_names_are_those_the_last_run_didnt_report(tmp_path):
    assert previous_status(tmp_path, "example_status.json") == {}
    save_json(tmp_path / "meetings" / "example_status.json", {"unrecognized": ["Board of Health"]})
    previous = previous_status(tmp_path, "example_status.json")
    assert new_names("unrecognized", ["Zoning Board", "Board of Health", "Zoning Board"], previous) == {
        "unrecognized": ["Board of Health", "Zoning Board"], "new_unrecognized": ["Zoning Board"]}
    assert new_names("unrecognized", [], {}) == {"unrecognized": [], "new_unrecognized": []}


@pytest.fixture
def made(monkeypatch, tmp_path):
    """The command line run for the town CONFIG, with the clients it makes kept."""
    clients = []
    monkeypatch.setattr(meeting_reader, "load_config", lambda town: CONFIG)
    real = meeting_reader.vendor_client
    monkeypatch.setattr(meeting_reader, "vendor_client", lambda *a, **k: clients.append(real(*a, **k)) or clients[-1])
    monkeypatch.setattr("sys.argv", ["fetch", "--town", "town", "--data", str(tmp_path)])
    return clients


def test_a_run_is_printed_and_warned_about(made, capsys, tmp_path):
    seen = []

    def run(config, client, data_dir):
        seen.append((config, data_dir))
        return {"listed": 3, "long": {"a": 1}, "new_unrecognized": ["Zoning Board"], "more": True,
                "errors": ["one", "two"]}
    reader = Reader("example_meetings", "example", "The example portal", delay=2.0, timeout=90, hidden=("long",),
                    unplaced=("new_unrecognized", "No listed board for {name!r}"),
                    warnings=lambda status: ["More pages."] if status["more"] else [],
                    errors=lambda status: [e for e in status["errors"] if e != "two"])
    assert meeting_reader.main(reader, run, "Collect the example portal's meetings.\n\nMore.") == 0
    assert seen == [(CONFIG, tmp_path)]
    out = capsys.readouterr().out
    printed = json.loads(out[:out.index("::")])
    assert printed == {"listed": 3, "new_unrecognized": ["Zoning Board"], "more": True, "errors": ["one", "two"]}
    assert [line for line in out.splitlines() if line.startswith("::")] == [
        "::warning::No listed board for 'Zoning Board'", "::warning::More pages.", "::warning::one"]
    # The table's pace wins over the reader's; the vendor and timeout are the reader's.
    client = made[-1]
    assert (client.vendor, client.delay, client.timeout, client.limiter) == ("example", 4.0, 90, None)


def test_a_reader_paced_by_its_own_delay_and_across_processes(made):
    reader = Reader("example_meetings", "example", "The example portal", delay=1.0, paced_by_table=False,
                    shared_pace=True)
    assert meeting_reader.main(reader, lambda *a: {"errors": []}, None) == 0
    assert made[-1].delay == 1.0 and isinstance(made[-1].limiter, HostLimiter)


def test_a_town_without_the_table_is_skipped(made, capsys):
    reader = Reader("other_meetings", "other", "The other portal")
    assert meeting_reader.main(reader, lambda *a: pytest.fail("ran"), None) == 0
    assert made == [] and "No [other_meetings]" in capsys.readouterr().out


def test_a_platform_that_cant_be_read_fails_the_step(made, capsys):
    def run(*a):
        raise FetchError("https://portal.example/: HTTP 500", 500)
    reader = Reader("example_meetings", "example", "The example portal")
    assert meeting_reader.main(reader, run, None) == 1
    assert "::error::The example portal could not be read: https://portal.example/: HTTP 500" in capsys.readouterr().out
    told = Reader("example_meetings", "example", "The example portal", failure=lambda e: f"Refused ({e.status})")
    assert meeting_reader.main(told, run, None) == 1
    assert "::error::Refused (500)" in capsys.readouterr().out


def test_a_readers_own_checks_decide_the_step(made):
    checked = []
    reader = Reader("example_meetings", "example", "The example portal",
                    checks=lambda config, status: checked.append(status) or 1)
    assert meeting_reader.main(reader, lambda *a: {"errors": []}, None) == 1
    assert checked == [{"errors": []}]


def test_a_short_listing_fails_the_step(made, capsys, monkeypatch, tmp_path):
    """A listing that answered short (pipeline/listing_guard.py) fails the step, noted for the daily alert as the
    reader's error, whichever reader read it."""
    failed = tmp_path / "failed.tsv"
    monkeypatch.setenv("PUBLICK_FAILED_SOURCES", str(failed))
    short = {"short_listings": {"https://portal.example/": {"listed": 0, "before": 12, "taking_off": 3,
                                                            "upcoming": 3, "runs": 1, "on": "2026-10-01"}},
             "errors": []}
    reader = Reader("example_meetings", "example", "The example portal")
    assert meeting_reader.main(reader, lambda *a: short, None) == 1
    assert ("::error::https://portal.example/ would take off 3 of its 3 upcoming meetings, listing 0 meetings where it "
            "listed 12") in capsys.readouterr().out
    assert failed.read_text().split("\t")[2] == "reader_error"
    assert meeting_reader.main(reader, lambda *a: {**short, "short_listings": {}}, None) == 0


def test_each_readers_table_is_its_sources():
    """A reader's table is the one pipeline/meeting_sources.py names for its source, the one place a source is named."""
    import importlib

    from pipeline import meeting_sources
    readers = [s for s in meeting_sources.SOURCES if s.module and s.module.startswith("pipeline.fetch_")]
    assert readers
    for source in readers:
        assert importlib.import_module(source.module).READER.table == source.table, source.source


def test_a_run_saves_the_store_and_its_status_once_it_ends(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from pipeline.meeting_store import load_store
    config = {**CONFIG, "site": {**CONFIG["site"], "timezone": "America/New_York"}}
    reader = Reader("example_meetings", "example", "The example portal")
    assert reader.status_file == "example_status.json"
    save_json(tmp_path / "meetings" / "example_status.json", {"seen": ["a"]})
    now = datetime(2026, 12, 8, 9, 30, tzinfo=ZoneInfo("America/New_York"))
    opened = []
    monkeypatch.setattr(meeting_reader, "open_documents", lambda config, data_dir: opened.append(data_dir) or "docs")

    def read(job):
        assert (job.settings, job.stamp, job.previous) == ({"request_delay": 4.0}, "2026-12-08T09:30:00-05:00",
                                                           {"seen": ["a"]})
        assert opened == []  # storage is opened when it's first asked for
        assert job.storage == "docs" and job.storage == "docs" and opened == [tmp_path]
        job.store["example-1"] = MEETING
        return {"updated_at": job.stamp, "errors": []}
    assert meeting_reader.run(reader, read, config, None, tmp_path, now) == {
        "updated_at": "2026-12-08T09:30:00-05:00", "errors": []}
    assert load_store(tmp_path) == {"example-1": MEETING}
    assert previous_status(tmp_path, "example_status.json") == {"updated_at": "2026-12-08T09:30:00-05:00",
                                                                "errors": []}

    def fails(job):
        job.store["example-2"] = {**MEETING, "id": "example-2"}
        raise FetchError("down")
    with pytest.raises(FetchError):
        meeting_reader.run(reader, fails, config, None, tmp_path, now)
    assert "example-2" not in load_store(tmp_path)


def test_each_readers_status_file_is_the_one_it_names():
    import importlib

    from pipeline import meeting_sources
    for source in meeting_sources.SOURCES:
        if source.module and source.module.startswith("pipeline.fetch_"):
            assert importlib.import_module(source.module).READER.status_file == source.status_file


@pytest.mark.parametrize("broken", [b"{\"updated_at\": \"2026-12-0", b"\xff\xfe not text", b"[1, 2]", b"null"])
def test_a_broken_status_file_counts_as_none_and_is_replaced(tmp_path, capsys, broken):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    path = tmp_path / "meetings" / "example_status.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(broken)
    assert previous_status(tmp_path, "example_status.json") == {}
    assert "::warning::" in capsys.readouterr().out
    config = {**CONFIG, "site": {**CONFIG["site"], "timezone": "America/New_York"}}
    now = datetime(2026, 12, 8, 9, 30, tzinfo=ZoneInfo("America/New_York"))
    seen = []
    reader = Reader("example_meetings", "example", "The example portal")
    status = meeting_reader.run(reader, lambda job: seen.append(job.previous) or {"errors": []}, config, None,
                                tmp_path, now)
    assert seen == [{}] and status == {"errors": []}
    assert json.loads(path.read_text(encoding="utf-8")) == {"errors": []}


def test_one_rule_names_a_sources_table_and_status_file():
    from pipeline import absences, alerts, browser_checks, meeting_sources
    assert meeting_sources.table_of("boardbook") == "boardbook_meetings"
    assert meeting_sources.source_of_table("boardbook_meetings") == "boardbook"
    assert meeting_sources.status_file("boardbook") == "boardbook_status.json"
    assert meeting_sources.source_of_status_file("boardbook_status.json") == "boardbook"
    assert meeting_sources.source_of_status_file("status.json") is None
    assert meeting_sources.source_of_status_file("_status.json") is None
    for source in meeting_sources.READERS:
        path = f"meetings/{source.status_file}"
        # The freshness rows, the step's file and the alert's table all agree on it.
        assert absences.SOURCE_FILES[path] == source.source and browser_checks.STEP_FILES[source.step] == path
        assert alerts.row_tables({source.table: {}}, {"file": path}) == [source.table]
