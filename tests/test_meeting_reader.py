"""The command line every meetings platform's reader shares (pipeline/meeting_reader.py)."""

import json

import pytest

from pipeline import meeting_reader
from pipeline.files import save_json
from pipeline.http import FetchError, HostLimiter
from pipeline.meeting_reader import Reader, new_names, previous_status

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


def test_each_readers_table_is_its_sources():
    """A reader's table is the one pipeline/meeting_sources.py names for its source, the one place a source is named."""
    import importlib

    from pipeline import meeting_sources
    readers = [s for s in meeting_sources.SOURCES if s.module and s.module.startswith("pipeline.fetch_")]
    assert readers
    for source in readers:
        assert importlib.import_module(source.module).READER.table == source.table, source.source
