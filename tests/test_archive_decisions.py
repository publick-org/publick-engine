"""The decisions read from the minutes in a town's document archive (pipeline/archive_decisions.py)."""

import json

import pytest

from conftest import FETCHED_AT
from fakes import FakeAnthropic

from pipeline import archive_decisions, cost_log, matters, summarize
from pipeline.config import load_config
from test_cost_log import lines as log_lines

BASE = "https://files.example.org/gloucester-ma/archive/"
MINUTES_TEXT = ("Planning Board minutes. Motion to approve the site plan for 12 Main St. Motion carried 5-0. "
                "Adjourned at 8:10 PM.")


def entry(sha, day, kind="minutes", **kw):
    return {"sha256": sha, "date": day, "board": "Planning Board", "kind": kind, "title": "Planning Board",
            "source_url": f"https://town.example.org/{sha}.pdf", "text": f"text/{sha}.txt", "text_from": "text layer",
            **kw}


def archive(*entries, texts=None):
    """A fetch of an archive whose manifests list the entries, each with MINUTES_TEXT unless texts says otherwise."""
    by_year = {}
    for e in entries:
        by_year.setdefault(e["date"][:4], {})[f"{e['date']}-{e['sha256']}"] = e
    files = {f"{BASE}manifests/{y}.json": json.dumps({"documents": d}).encode() for y, d in by_year.items()}
    for e in entries:
        files[BASE + e["text"]] = (texts or {}).get(e["sha256"], MINUTES_TEXT).encode()
    fetched = []

    def fetch(url):
        fetched.append(url)
        value = files.get(url)
        if isinstance(value, Exception):
            raise value
        return value
    fetch.files, fetch.fetched = files, fetched
    return fetch


def town(since="2025-01-01"):
    config = load_config("gloucester")
    config["storage"] = {**(config.get("storage") or {}), "public_url": "https://files.example.org",
                         "prefix": "gloucester-ma"}
    config["document_archive"] = {"since": "2025-01-01", **({"decisions_since": since} if since else {})}
    return config


def steps(tmp_path, config, client=None):
    run = summarize.SummaryRun(config, client or FakeAnthropic(), tmp_path, now=FETCHED_AT)
    run.start()
    return run


def test_without_decisions_since_nothing_is_read(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, town(since=None), client)
    fetch = archive(entry("a" * 64, "2025-03-04"))
    assert archive_decisions.read(run, fetch) == 0
    assert fetch.fetched == [] and client.calls == []
    run.result()


def test_the_archives_minutes_are_read_newest_first_and_their_decisions_shown(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, town(), client)
    older, newer = "a" * 64, "b" * 64
    fetch = archive(entry(older, "2025-03-04"), entry(newer, "2026-02-10"), entry("c" * 64, "2025-05-01", kind="agenda"),
                    entry("d" * 64, "2024-12-01"))
    assert archive_decisions.read(run, fetch) == 2 and run.archive_decisions == 2
    # Minutes only, from decisions_since on, newest first; the request asks for the decisions alone.
    assert [c["messages"][0]["content"][-1]["text"].splitlines()[0] for c in client.calls] == [
        "These are the posted minutes for: Planning Board, 2026-02-10.",
        "These are the posted minutes for: Planning Board, 2025-03-04."]
    assert set(client.calls[0]["output_config"]["format"]["schema"]["properties"]) == {"is_minutes", "decisions"}
    saved = archive_decisions.saved(tmp_path)
    assert set(saved) == {older, newer}
    assert saved[newer]["decisions"] == ["Approved the site plan for 12 Main St, 5-0"]
    assert saved[newer]["fact_check"]["source"] == "pdf"
    assert not any("cost" in k for k in saved[newer])
    assert archive_decisions.shown_decisions(tmp_path) == [
        {"date": "2026-02-10", "board": "Planning Board", "decision": "Approved the site plan for 12 Main St, 5-0",
         "source_url": f"https://town.example.org/{newer}.pdf", "sha256": newer},
        {"date": "2025-03-04", "board": "Planning Board", "decision": "Approved the site plan for 12 Main St, 5-0",
         "source_url": f"https://town.example.org/{older}.pdf", "sha256": older}]
    # Logged as the archive's decisions, and counted on their own.
    run.result()
    assert {e["kind"] for e in log_lines(tmp_path)} == {cost_log.ARCHIVE_DECISIONS}
    assert cost_log.totals(log_lines(tmp_path))["archive_decisions_cost"] > 0
    # Read once: the next run sends nothing.
    again = FakeAnthropic()
    assert archive_decisions.read(steps(tmp_path, town(), again), fetch) == 0 and again.calls == []


def test_a_withheld_or_removed_minutes_loses_its_decisions(tmp_path):
    run = steps(tmp_path, town())
    kept, gone = "a" * 64, "b" * 64
    archive_decisions.read(run, archive(entry(kept, "2025-03-04"), entry(gone, "2025-04-04")))
    assert set(archive_decisions.saved(tmp_path)) == {kept, gone}
    # Withheld in the town's config: not shown at once, removed at the next read.
    assert {d["sha256"] for d in archive_decisions.shown_decisions(tmp_path, {gone})} == {kept}
    archive_decisions.read(steps(tmp_path, town()), archive(entry(kept, "2025-03-04"),
                                                            entry(gone, "2025-04-04", withheld=True)))
    assert set(archive_decisions.saved(tmp_path)) == {kept}


def test_a_manifest_that_answers_nothing_keeps_its_years_decisions(tmp_path):
    """A year's manifest missing just now (a 403 while it's written) doesn't say its minutes were removed."""
    older, newer = "a" * 64, "b" * 64
    fetch = archive(entry(older, "2025-03-04"), entry(newer, "2026-02-10"))
    archive_decisions.read(steps(tmp_path, town()), fetch)
    del fetch.files[f"{BASE}manifests/2025.json"]
    client = FakeAnthropic()
    archive_decisions.read(steps(tmp_path, town(), client), fetch)
    assert set(archive_decisions.saved(tmp_path)) == {older, newer} and client.calls == []
    # One from before decisions_since, once it's moved later, goes.
    archive_decisions.read(steps(tmp_path, town(since="2026-01-01")), fetch)
    assert set(archive_decisions.saved(tmp_path)) == {newer}


def test_a_minutes_the_site_summarized_is_left_to_the_site(tmp_path):
    client = FakeAnthropic()
    run = steps(tmp_path, town(), client)
    sha = "a" * 64
    summarize.summaries_dir(tmp_path).mkdir(parents=True, exist_ok=True)
    (summarize.summaries_dir(tmp_path) / f"{sha}.json").write_text("{}")
    assert archive_decisions.read(run, archive(entry(sha, "2025-03-04"))) == 0 and client.calls == []


def test_reading_waits_for_the_summaries_and_the_budget(tmp_path):
    client = FakeAnthropic()
    fetch = archive(entry("a" * 64, "2025-03-04"))
    run = steps(tmp_path, town(), client)
    run.waiting_count = 1
    assert archive_decisions.read(run, fetch) == 0
    run = steps(tmp_path, town(), client)
    run.spent = run.settings["max_cost_per_run"]
    assert archive_decisions.read(run, fetch) == 0
    assert client.calls == [] and run.stopped == "archive decisions wait: this run's budget for them is spent"
    run.result()


def test_at_most_per_run_are_read(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_decisions, "PER_RUN", 2)
    client = FakeAnthropic()
    fetch = archive(*(entry(f"{i:064x}", f"2025-03-{i + 1:02d}") for i in range(4)))
    assert archive_decisions.read(steps(tmp_path, town(), client), fetch) == 2 and len(client.calls) == 2


def test_a_text_too_long_or_empty_is_noted_and_not_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_decisions, "MAX_CHARS", 50)
    client = FakeAnthropic()
    long_, empty = "a" * 64, "b" * 64
    fetch = archive(entry(long_, "2025-03-04"), entry(empty, "2025-04-04"), texts={empty: "  "})
    assert archive_decisions.read(steps(tmp_path, town(), client), fetch) == 0 and client.calls == []
    saved = archive_decisions.saved(tmp_path)
    assert saved[long_]["skipped"] == "too long" and saved[empty]["skipped"] == "no text"
    assert archive_decisions.shown_decisions(tmp_path) == []


def test_a_skipped_minutes_is_read_once_what_skipped_it_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_decisions, "MAX_CHARS", 50)
    long_, empty = "a" * 64, "b" * 64
    fetch = archive(entry(long_, "2025-03-04"), entry(empty, "2025-04-04"), texts={empty: "  "})
    archive_decisions.read(steps(tmp_path, town()), fetch)
    # The same: not fetched again.
    fetch.fetched.clear()
    archive_decisions.read(steps(tmp_path, town()), fetch)
    assert not any("/text/" in u for u in fetch.fetched)
    # A longer limit reads the long one; a new text (OCR'd since) reads the empty one.
    monkeypatch.setattr(archive_decisions, "MAX_CHARS", 300_000)
    fetch = archive(entry(long_, "2025-03-04"), entry(empty, "2025-04-04", text=f"text/{empty}-ocr.txt"))
    client = FakeAnthropic()
    assert archive_decisions.read(steps(tmp_path, town(), client), fetch) == 2 and len(client.calls) == 2
    assert not any(r.get("skipped") for r in archive_decisions.saved(tmp_path).values())


def test_a_run_stops_when_texts_cant_be_fetched_in_a_row(tmp_path):
    shas = [f"{i:064x}" for i in range(6)]
    fetch = archive(*(entry(s, f"2025-03-{i + 1:02d}") for i, s in enumerate(shas)))
    for s in shas:
        fetch.files[BASE + f"text/{s}.txt"] = matters.TextError("timed out", transient=True)
    run = steps(tmp_path, town())
    assert archive_decisions.read(run, fetch) == 0
    assert sum("/text/" in u for u in fetch.fetched) == archive_decisions.FAILED_IN_A_ROW


def test_a_text_that_cant_be_fetched_is_left_for_the_next_run(tmp_path):
    client = FakeAnthropic()
    sha = "a" * 64
    fetch = archive(entry(sha, "2025-03-04"))
    fetch.files[BASE + f"text/{sha}.txt"] = matters.TextError("503", transient=True)
    run = steps(tmp_path, town(), client)
    assert archive_decisions.read(run, fetch) == 0 and client.calls == []
    assert "couldn't be read" in run.errors[0] and archive_decisions.saved(tmp_path) == {}


def test_a_manifest_that_isnt_json_is_an_error(tmp_path):
    fetch = archive(entry("a" * 64, "2025-03-04"))
    fetch.files[f"{BASE}manifests/2025.json"] = b"<html>"
    run = steps(tmp_path, town())
    assert archive_decisions.read(run, fetch) == 0
    assert run.errors == ["archive decisions: the archive's list couldn't be read (the archive's 2025 manifest isn't JSON)"]


def test_an_answer_that_stops_early_is_tried_again_only_so_often(tmp_path):
    sha = "a" * 64
    fetch = archive(entry(sha, "2025-03-04"))
    for _ in range(5):
        archive_decisions.read(steps(tmp_path, town(), FakeAnthropic(stop_reason="max_tokens")), fetch)
    client = FakeAnthropic(stop_reason="max_tokens")
    run = steps(tmp_path, town(), client)
    archive_decisions.read(run, fetch)
    assert client.calls == [] and archive_decisions.saved(tmp_path) == {}


@pytest.mark.parametrize("record, shown", [
    ({"is_minutes": False}, False),
    ({"fact_check": {"source": "none"}}, False),
    ({"skipped": "too long"}, False),
    ({}, True),
])
def test_only_checked_minutes_decisions_are_shown(tmp_path, record, shown):
    sha = "a" * 64
    archive_decisions.save(tmp_path, sha, {"date": "2025-03-04", "board": "Planning Board", "source_url": "u",
                                           "is_minutes": True, "decisions": ["Approved a site plan, 5-0"],
                                           "fact_check": {"source": "pdf", "result": "pass", "problems": []},
                                           **record})
    assert bool(archive_decisions.shown_decisions(tmp_path)) == shown


def test_the_summary_run_reads_them_last(tmp_path, monkeypatch):
    sha = "a" * 64
    fetch = archive(entry(sha, "2025-03-04"))
    monkeypatch.setattr(matters, "http_get", fetch)
    config = town()
    config.setdefault("summaries", {})
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["archive_decisions"] == 1 and set(archive_decisions.saved(tmp_path)) == {sha}


def test_the_site_lists_them_in_their_own_csv(tmp_path, monkeypatch):
    """The town's site writes them to archive-decisions.csv, beside decisions.csv and with its columns, and on no
    page; without decisions_since, it has no such file."""
    import csv
    import shutil

    from conftest import BUILT_AT, DATA_DIR
    from pipeline import build_site

    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    archive_decisions.save(data, "a" * 64, {"date": "2025-03-04", "board": "Planning Board",
                                            "source_url": "https://town.example/m.pdf", "is_minutes": True,
                                            "decisions": ["Approved a site plan for Quillbrook Lane, 5-0"],
                                            "fact_check": {"source": "pdf", "result": "pass", "problems": []}})
    build_site.build("gloucester", tmp_path / "off", data_dir=data, now=BUILT_AT)
    assert not (tmp_path / "off" / "meetings" / "data" / "archive-decisions.csv").exists()
    monkeypatch.setattr(archive_decisions, "enabled", lambda config: "2025-01-01")
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    out = tmp_path / "site" / "meetings" / "data"
    rows = list(csv.reader((out / "archive-decisions.csv").open()))
    assert rows[0] == list(csv.reader((out / "decisions.csv").open()))[0]
    assert rows[1:] == [["2025-03-04", "Planning Board", "decided", "Approved a site plan for Quillbrook Lane, 5-0", "",
                         "https://town.example/m.pdf", "archive", "", "a" * 64]]
    pages = "".join(p.read_text() for p in (tmp_path / "site").rglob("*.html"))
    assert "Quillbrook Lane" not in pages
