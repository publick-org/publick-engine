"""Meetings of the last four weeks with a recording found (pipeline/recording_share.py), and the network's
report of them (network.recordings_text())."""

import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline import network, recording_share, recordings

TODAY = date(2026, 12, 7)


def meeting(id, day, body, **extra):
    return {"id": id, "slug": id, "source": "agendacenter", "date": day, "body": body, "title": body,
            "status": "scheduled", "listed": True, "history": [], "agendas": [], "minutes": [], **extra}


def town(tmp_path, meetings, recorded=(), governing_body="City Council", **meetings_config):
    """A town's config and data folder: its meetings, and a recording matched to each id in recorded."""
    data = tmp_path / "data"
    (data / "meetings").mkdir(parents=True)
    (data / "meetings" / "meetings.json").write_text(json.dumps({m["id"]: m for m in meetings}))
    recordings.save(data, {f"rec-{i}": {"id": f"rec-{i}", "platform": "youtube", "meeting": i, "found_at": "2026-12-01"}
                           for i in recorded})
    config = {"site": {"timezone": "America/New_York"},
              "meetings": {**({"governing_body": governing_body} if governing_body else {}), **meetings_config}}
    return config, data


def counts(result):
    return {k: (result[k]["found"], result[k]["held"]) for k in recording_share.KINDS}


def test_a_town_with_recordings_of_its_governing_body(tmp_path):
    config, data = town(tmp_path, [
        meeting("council-1", "2026-11-17", "Town Council"),
        meeting("council-2", "2026-12-01", "Town Council"),
        meeting("ord", "2026-12-02", "Town Council", title="Town Council - Ordinance Committee"),  # a committee's
        meeting("school", "2026-11-18", "School Committee"),
        meeting("zba", "2026-11-19", "Zoning Board of Appeals"),
        meeting("cons", "2026-11-20", "Conservation Commission"),
        meeting("library", "2026-11-21", "Library Trustees"),
    ], recorded=("council-1", "council-2", "zba", "library"), governing_body="Town Council")
    result = recording_share.share(config, data, today=TODAY)
    assert (result["since"], result["until"]) == ("2026-11-09", "2026-12-06")
    assert result["governing_body"] == "Town Council"
    assert counts(result) == {"all": (4, 7), "governing": (2, 2), "main": (3, 4)}
    assert recording_share.flags(result) == []
    assert recording_share.status_notes(result) == []
    assert recording_share.status_line(result) == ("Meetings in the last 4 weeks with a recording found: 4 of 7 (57%); "
                                                   "the Town Council's, 2 of 2 (100%); the main boards', 3 of 4 (75%).")


def test_a_town_whose_governing_body_has_no_recording_is_flagged(tmp_path):
    config, data = town(tmp_path, [
        meeting("council", "2026-11-17", "City Council"),
        meeting("planning", "2026-11-18", "Planning Board"),
    ], recorded=("planning",))
    result = recording_share.share(config, data, today=TODAY)
    assert counts(result) == {"all": (1, 2), "governing": (0, 1), "main": (1, 2)}
    assert recording_share.flags(result) == ["governing"]
    assert recording_share.status_notes(result) == [
        "No recording of a City Council meeting was found in the last 4 weeks, so summaries of its meetings wait "
        "for the minutes."]


def test_a_town_with_no_recording_at_all_is_flagged_twice(tmp_path):
    config, data = town(tmp_path, [meeting("council", "2026-11-17", "City Council"),
                                   meeting("cons", "2026-11-18", "Conservation Commission")])
    result = recording_share.share(config, data, today=TODAY)
    assert recording_share.flags(result) == ["governing", "none"]
    # A town that held nothing in the window isn't flagged: there was nothing to record.
    config, data = town(tmp_path / "quiet", [meeting("council", "2026-10-01", "City Council")])
    assert recording_share.flags(recording_share.share(config, data, today=TODAY)) == []


def test_without_governing_body_set_the_first_governing_name_its_meetings_have_is_taken(tmp_path):
    # Listed under a spelling of its own in the window, the Select Board is found, and flagged for no recording.
    config, data = town(tmp_path, [
        meeting("sb-old", "2026-09-01", "Select Board"),
        meeting("sb", "2026-11-20", "Select  board"),
        meeting("council-on-aging", "2026-11-20", "Council on Aging"),
    ], recorded=("council-on-aging",), governing_body=None)
    result = recording_share.share(config, data, today=TODAY)
    assert result["governing_body"] == "Select Board"
    assert counts(result) == {"all": (1, 2), "governing": (0, 1), "main": (0, 1)}
    assert recording_share.flags(result) == ["governing"]
    # City Council, the engine's default, comes first where a town has both.
    config, data = town(tmp_path / "city", [meeting("sb", "2026-11-20", "Select Board"),
                                            meeting("cc", "2026-11-21", "City Council")], governing_body=None)
    assert recording_share.share(config, data, today=TODAY)["governing_body"] == "City Council"


def test_a_town_with_no_known_governing_body_has_no_figure_for_it(tmp_path):
    config, data = town(tmp_path, [meeting("trustees", "2026-11-20", "Board of Trustees")], recorded=("trustees",),
                        governing_body=None)
    result = recording_share.share(config, data, today=TODAY)
    assert result["governing_body"] is None
    assert counts(result) == {"all": (1, 1), "governing": (0, 0), "main": (0, 0)}
    assert recording_share.flags(result) == []
    assert "not known" in recording_share.report_text([("trustees-ma", result)])


def test_meetings_not_held_are_not_counted(tmp_path):
    config, data = town(tmp_path, [
        meeting("held", "2026-11-17", "City Council"),
        meeting("cancelled", "2026-11-18", "City Council", status="cancelled"),
        meeting("postponed", "2026-11-19", "City Council", status="postponed"),
        meeting("rescheduled", "2026-11-20", "City Council", status="rescheduled"),
        meeting("unlisted", "2026-11-21", "City Council", listed=False),
    ], recorded=("held",))
    assert counts(recording_share.share(config, data, today=TODAY)) == {"all": (1, 1), "governing": (1, 1),
                                                                         "main": (1, 1)}


def test_the_window_is_the_four_weeks_before_today(tmp_path):
    first, last = TODAY - timedelta(days=recording_share.WINDOW_DAYS), TODAY - timedelta(days=1)
    config, data = town(tmp_path, [
        meeting("before", (first - timedelta(days=1)).isoformat(), "City Council"),
        meeting("first", first.isoformat(), "City Council"),
        meeting("last", last.isoformat(), "City Council"),
        meeting("today", TODAY.isoformat(), "City Council"),
    ], recorded=("before", "first", "today"))
    result = recording_share.share(config, data, today=TODAY)
    assert (result["since"], result["until"]) == (first.isoformat(), last.isoformat())
    assert counts(result)["all"] == (1, 2)
    assert recording_share.share(config, data, today=TODAY, days=21)["since"] == "2026-11-16"


def test_a_committee_listed_under_the_councils_name_never_takes_its_place(tmp_path):
    for committee in ("budget", "ord"):  # its id sorting before the council's, and after
        config, data = town(tmp_path / committee, [
            meeting("council", "2026-11-17", "City Council"),
            meeting(committee, "2026-11-17", "City Council", title="City Council - Ordinance Committee"),
        ], recorded=(committee,))
        result = recording_share.share(config, data, today=TODAY)
        assert counts(result) == {"all": (1, 1), "governing": (0, 1), "main": (0, 1)}
        assert recording_share.flags(result) == ["governing"]


def test_a_boards_meetings_one_day_count_once_by_the_one_recorded(tmp_path):
    config, data = town(tmp_path, [meeting("a-hearing", "2026-11-17", "City Council"),
                                   meeting("regular", "2026-11-17", "City Council")], recorded=("regular",))
    assert counts(recording_share.share(config, data, today=TODAY))["governing"] == (1, 1)


def record(root, name, counts, finished="2026-12-07T12:00:00+00:00"):
    (root / "towns" / name / "config").mkdir(parents=True)
    (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text("")
    (root / "towns" / name / "data").mkdir()
    (root / "towns" / name / "data" / "run.json").write_text(json.dumps({"finished_at": finished,
                                                                         "recording_share": counts}))


def window(all, governing, main, body="City Council"):
    return {"since": "2026-11-09", "until": "2026-12-06", "governing_body": body,
            **{k: {"found": f, "held": h} for k, (f, h) in (("all", all), ("governing", governing), ("main", main))}}


def test_the_network_report_lists_every_town_from_the_run_records(tmp_path):
    record(tmp_path, "worcester-ma", window((12, 16), (2, 2), (5, 6)))
    record(tmp_path, "gloucester-ma", window((1, 31), (0, 2), (1, 6)))
    record(tmp_path, "westford-ma", window((0, 27), (0, 1), (0, 4), body="Select Board"))
    record(tmp_path, "stale-ma", window((5, 5), (1, 1), (1, 1)), finished="2026-11-20T12:00:00+00:00")
    text = network.recordings_text(tmp_path, at=datetime(2026, 12, 7, 13, tzinfo=timezone.utc))
    assert "## Meetings with a recording found, last 4 weeks" in text
    assert ("Meetings held 2026-11-09 to 2026-12-06 with a recording found: **13 of 74 (18%)**; the governing "
            "body's, 2 of 5 (40%); the main boards', 6 of 16 (38%).") in text
    assert ("Towns to look at: gloucester-ma (governing body: none found); westford-ma (governing body: none found, "
            "no recording found).") in text
    rows = [line for line in text.splitlines() if line.startswith("| ") and "of" in line and "Town" not in line]
    assert rows == ["| westford-ma | 0 of 27 (0%) | Select Board: 0 of 1 (0%) | 0 of 4 (0%) |",
                    "| gloucester-ma | 1 of 31 (3%) | City Council: 0 of 2 (0%) | 1 of 6 (17%) |",
                    "| worcester-ma | 12 of 16 (75%) | City Council: 2 of 2 (100%) | 5 of 6 (83%) |"]


def test_the_report_names_at_most_report_towns(tmp_path):
    shares = [(f"town{i:03d}-ma", window((1, 2), (1, 1), (1, 1))) for i in range(recording_share.REPORT_TOWNS + 3)]
    text = recording_share.report_text(shares)
    assert text.count("| town") == recording_share.REPORT_TOWNS
    assert "And 3 more towns." in text


def test_the_report_and_flags_need_only_the_standard_library():
    """The network's report and status page read the counts in jobs without the engine's requirements."""
    names = [line.split("==")[0].strip().replace("-", "_").lower()
             for line in (network.ENGINE_DIR / "requirements.txt").read_text().splitlines() if line.strip()]
    script = ("import sys\n"
              f"BLOCKED = {set(names)!r}\n"
              "class Block:\n"
              "    def find_spec(self, name, path=None, target=None):\n"
              "        if name.split('.')[0].lower() in BLOCKED:\n"
              "            raise ModuleNotFoundError(name + ' is not installed in this job')\n"
              "sys.meta_path.insert(0, Block())\n"
              "from pipeline import recording_share as r\n"
              f"c = {window((0, 3), (0, 1), (0, 2))!r}\n"
              "assert r.flags(c) == ['governing', 'none'] and r.status_notes(c) and r.status_line(c)\n"
              "assert 'Towns to look at' in r.report_text([('a-ma', c)])\n")
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                            cwd=network.ENGINE_DIR, env={**os.environ, "PYTHONPATH": str(network.ENGINE_DIR)})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("days,words", [(28, "4 weeks"), (21, "3 weeks"), (10, "10 days")])
def test_the_window_in_words(days, words):
    since = (TODAY - timedelta(days=days)).isoformat()
    assert recording_share.weeks({"since": since, "until": (TODAY - timedelta(days=1)).isoformat()}) == words
