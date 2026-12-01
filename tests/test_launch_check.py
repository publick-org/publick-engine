"""Tests for the check that a town's meetings have their agendas before it launches, offline."""

import json
import sys
from datetime import date, timedelta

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
    assert record["held"] >= launch_check.MIN_HELD and record["share"] >= launch_check.DEFAULT_MIN_SHARE
    assert record["checked"] and record["ok"] and not record["problems"]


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
    config["meetings"]["governing_body"] = "No such board"
    assert not launch_check.town_record(data, config, TODAY)["ok"]
    config["meetings"]["min_agenda_share"] = 0.05
    record = launch_check.town_record(data, config, TODAY)
    assert record["ok"] and record["min_share"] == 0.05


@pytest.mark.parametrize("change", [{"status": "cancelled"}, {"status": "postponed"}, {"status": "rescheduled"},
                                    {"listed": False}, {"source": "ical"}, {"from_schedule": True}])
def test_meetings_not_held_or_with_no_documents_arent_counted(data, change):
    without_agendas(data)
    meetings = store(data)
    for m in meetings.values():
        m.update(change)
    save(data, meetings)
    assert launch_check.town_record(data, load_config("gloucester"), TODAY)["held"] == 0


def test_the_window_is_the_days_before_today(data):
    meetings = store(data)
    days = sorted({m["date"] for m in meetings.values()})
    # The first day's meetings are held on the window's first day; the last day's, today, aren't held yet.
    today = date.fromisoformat(days[-1])
    first = (today - timedelta(days=launch_check.WINDOW_DAYS)).isoformat()
    for m in meetings.values():
        if m["date"] == days[0]:
            m["date"] = first
    save(data, meetings)
    record = launch_check.town_record(data, load_config("gloucester"), today)
    assert record["since"] == first
    assert record["held"] == sum(1 for m in meetings.values() if first <= m["date"] < days[-1])


@pytest.mark.parametrize("source, counts", [("calendar", True), ("agendacenter", True), ("civicclerk", True),
                                             ("wordpress", False), ("proudcity", False), ("legistar", False)])
def test_a_documents_link_counts_unless_every_meeting_has_one(data, source, counts):
    """Most readers set documents_url only once the agenda or packet is posted; a WordPress or ProudCity post, or a
    Legistar meeting page, is every meeting's, agenda or not."""
    meetings = store(data)
    for m in meetings.values():
        m.pop("agendas", None)
        m.pop("agenda_url", None)
        m["source"] = source
        m["documents_url"] = "https://www.example.gov/meeting/documents"
    save(data, meetings)
    record = launch_check.town_record(data, load_config("gloucester"), TODAY)
    assert (record["with_agenda"] == record["held"] > 0) == counts


def test_the_governing_body_without_agendas_fails_however_many_others_have(data):
    meetings = store(data)
    board = sorted(meetings.values(), key=lambda m: (m["date"], m["id"]))[0]
    for i in (7, 14):
        day = date.fromordinal(date.fromisoformat(board["date"]).toordinal() + i).isoformat()
        meetings[f"council-{i}"] = {**board, "id": f"council-{i}", "slug": f"{board['slug']}-{i}", "date": day}
    for m in meetings.values():
        if m["body"] == board["body"]:
            for key in ("agendas", "agenda_url"):
                m.pop(key, None)
    save(data, meetings)
    config = load_config("gloucester")
    config["meetings"]["governing_body"] = board["body"]
    config["meetings"]["min_agenda_share"] = 0.1
    record = launch_check.town_record(data, config, TODAY)
    assert record["governing_body_without_agendas"] and not record["ok"]
    assert any(line.startswith(f"The {board['body']} ([meetings] governing_body)") for line in record["problems"])


@pytest.mark.parametrize("value", ["half", 1.5, -0.1, True])
def test_a_share_that_isnt_one_is_refused(data, value):
    config = load_config("gloucester")
    config["meetings"]["min_agenda_share"] = value
    with pytest.raises(ValueError, match="min_agenda_share"):
        launch_check.town_record(data, config, TODAY)


def test_a_town_that_collects_no_documents_isnt_checked(data):
    config = load_config("gloucester")
    config["meetings"]["documents"] = False
    record = launch_check.town_record(data, config, TODAY)
    assert not record["checked"] and record["ok"] and "documents = false" in record["why"]
    # Before the meetings, nothing has been held yet.
    assert launch_check.town_record(data, load_config("gloucester"), date(2026, 9, 1))["held"] == 0


def test_too_few_meetings_to_tell_passes(data):
    without_agendas(data)
    meetings = store(data)
    kept = dict(sorted(meetings.items())[:launch_check.MIN_HELD - 1])
    save(data, kept)
    record = launch_check.town_record(data, load_config("gloucester"), TODAY)
    assert record["held"] < launch_check.MIN_HELD and record["ok"] and not record["checked"]
    assert "too few to tell" in record["why"]


def test_no_meetings_yet_passes(tmp_path):
    record = launch_check.town_record(tmp_path, load_config("gloucester"), TODAY)
    assert record["held"] == 0 and record["share"] is None and record["ok"] and not record["checked"]


def test_the_command_fails_and_names_what_to_do(data, monkeypatch, capsys):
    without_agendas(data)
    monkeypatch.setattr(launch_check, "town_today", lambda config: TODAY)
    monkeypatch.setattr(sys, "argv", ["launch_check", "--town", "gloucester", "--data", str(data)])
    assert launch_check.main() == 1
    out = capsys.readouterr().out
    assert "::error::0 of " in out and '"ok": false' in out
    config = load_config("gloucester")
    config["meetings"]["min_agenda_share"] = 0
    config["meetings"]["governing_body"] = "No such board"
    monkeypatch.setattr(launch_check, "load_config", lambda town: config)
    assert launch_check.main() == 0 and "::error::" not in capsys.readouterr().out
