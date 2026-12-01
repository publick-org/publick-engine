"""Tests for the check that a town's meetings have their agendas before it launches, offline."""

import json
from datetime import date

import pytest

from conftest import FETCHED_AT
from fakes import FakeCityClient
from pipeline import fetch_meetings, launch_check
from pipeline.config import load_config

# A few weeks after the fixture's meetings (September and October 2026), so they've been held.
TODAY = date(2026, 11, 20)


@pytest.fixture
def data(tmp_path):
    fetch_meetings.run(load_config("gloucester"), FakeCityClient(), tmp_path, now=FETCHED_AT)
    return tmp_path


def store(data):
    return json.loads((data / "meetings" / "meetings.json").read_text())


def save(data, meetings):
    (data / "meetings" / "meetings.json").write_text(json.dumps(meetings))


def without_agendas(data, keep: int = 0):
    """The fixture's meetings with only the first `keep` (by date) keeping their agendas."""
    meetings = store(data)
    for i, m in enumerate(sorted(meetings.values(), key=lambda m: (m["date"], m["id"]))):
        if i >= keep:
            for key in ("agendas", "agenda_url", "documents_url"):
                m.pop(key, None)
    save(data, meetings)


def test_a_town_whose_meetings_have_agendas_passes(data):
    record = launch_check.town_record(data, load_config("gloucester"), TODAY)
    assert record["held"] >= launch_check.MIN_HELD and record["share"] >= 0.5
    assert record["ok"] and not record["problems"]


def test_a_town_without_agendas_fails_and_names_its_boards(data):
    without_agendas(data)
    meetings = store(data)
    # A second meeting of one board, a week after its first, so a board with no agenda for either is named.
    first = sorted(meetings.values(), key=lambda m: (m["date"], m["id"]))[0]
    day = date.fromisoformat(first["date"]).toordinal() + 7
    meetings["again"] = {**first, "id": "again", "slug": first["slug"] + "-again", "date": date.fromordinal(day).isoformat()}
    save(data, meetings)
    record = launch_check.town_record(data, load_config("gloucester"), TODAY)
    assert record["with_agenda"] == 0 and record["share"] == 0 and not record["ok"]
    assert record["problems"][0].startswith(f"0 of {record['held']} meetings held")
    assert "min_agenda_share" in record["problems"][0]
    assert record["boards_without_agendas"] == [{"board": first["body"], "meetings": 2}]
    assert f"  {record['boards_without_agendas'][0]['board']} (" in "\n".join(record["problems"])


def test_a_town_sets_its_own_least_share(data):
    """A town whose boards don't post agendas online says so in its config, with a lower share."""
    without_agendas(data, keep=3)
    config = load_config("gloucester")
    assert not launch_check.town_record(data, config, TODAY)["ok"]
    config["meetings"]["min_agenda_share"] = 0.05
    record = launch_check.town_record(data, config, TODAY)
    assert record["ok"] and record["min_share"] == 0.05


def test_cancelled_meetings_and_those_ahead_arent_counted(data):
    without_agendas(data)
    meetings = store(data)
    for m in meetings.values():
        m["status"] = "cancelled"
    save(data, meetings)
    assert launch_check.town_record(data, load_config("gloucester"), TODAY)["held"] == 0
    # Before the meetings, nothing has been held yet.
    assert launch_check.town_record(data, load_config("gloucester"), date(2026, 9, 1))["held"] == 0


def test_too_few_meetings_to_tell_passes(data):
    without_agendas(data)
    meetings = store(data)
    kept = dict(sorted(meetings.items())[:launch_check.MIN_HELD - 1])
    save(data, kept)
    record = launch_check.town_record(data, load_config("gloucester"), TODAY)
    assert record["held"] < launch_check.MIN_HELD and record["ok"]


def test_no_meetings_yet_passes(tmp_path):
    record = launch_check.town_record(tmp_path, load_config("gloucester"), TODAY)
    assert record["held"] == 0 and record["share"] is None and record["ok"]
