"""A page listing a board's meeting dates for the year (Malden Public Schools' School
Committee Meetings page, saved and trimmed: tests/fixtures/schedule_page.html), read
for its upcoming dates (pipeline/schedule.py)."""

import copy
import json
from datetime import datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import build_site, fetch_meetings, schedule
from pipeline.fetch_meetings import load_store

PAGE = (FIXTURES / "schedule_page.html").read_text(encoding="utf-8")
URL = "https://www.maldenps.org/district-information/school-committee/school-committee-meetings"
SETTINGS = {"url": URL, "source_name": "Malden Public Schools", "body": "School Committee"}
NOW = datetime(2026, 10, 2, 7, 0, tzinfo=TZ)


def test_dates():
    found = [day for day, _ in schedule.parse_dates(PAGE)]
    assert found[:6] == ["2026-08-03", "2026-08-31", "2026-10-05", "2026-11-09", "2026-12-07", "2027-01-04"]
    assert "2025-08-07" in found        # an earlier year's list, further down


@pytest.mark.parametrize("text, expected", [
    ("Monday, November 9, 2026", [("2026-11-09", "")]),
    ("Nov. 9th, 2026 - Finance", [("2026-11-09", "Finance")]),
    ("10/26/26 BOE Meeting", [("2026-10-26", "BOE Meeting")]),
    ("11-11-2026 Regular Board Meeting", [("2026-11-11", "Regular Board Meeting")]),
    # Dashes with a two-digit year, a yyyy-mm-dd date, and a phone number aren't read as month, day and year.
    ("11-11-26 Board Meeting", []), ("Call 802-655-6410", []),
])
def test_date_forms(text, expected):
    assert schedule.parse_dates(f"<p>{text}</p>") == expected


def test_only_upcoming_dates_are_meetings():
    found = schedule.meetings(PAGE, SETTINGS, "2026-10-02", "2026-12-01")
    assert [(m["id"], m["date"], m["body"]) for m in found] == [
        ("schedule-school-committee-2026-10-05", "2026-10-05", "School Committee"),
        ("schedule-school-committee-2026-11-09", "2026-11-09", "School Committee")]
    assert (found[0]["source"], found[0]["source_url"], found[0]["start_time"]) == ("schedule", URL, None)


def test_names_after_the_dates_pick_the_board():
    page = "<p>10/19/26 Operations Comm.</p><p>10/26/26 BOE Meeting</p><p>10/27/26 Holiday</p>"
    settings = {"url": URL, "source_name": "Wallingford Public Schools",
                "names": {"BOE": "Board of Education", "Operations": "Board of Education Operations Committee"}}
    found = schedule.meetings(page, settings, "2026-10-02", "2026-12-01")
    assert [(m["date"], m["body"]) for m in found] == [("2026-10-19", "Board of Education Operations Committee"),
                                                       ("2026-10-26", "Board of Education")]


class FakeSchedule:
    def get(self, url):
        assert url == URL
        return FakeResponse(PAGE.encode())


@pytest.fixture
def malden(config):
    town = copy.deepcopy(config)
    for table in ("archive", "drive_meetings"):
        town.pop(table, None)
    town["meetings"] = {"aliases": {}}
    town["schedule_meetings"] = dict(SETTINGS)
    return town


def test_a_scheduled_meeting_and_its_agenda_are_one(malden, tmp_path):
    """The schedule lists November 9; the agenda, posted later, is listed in the Agenda Center."""
    fetch_meetings.run(malden, FakeSchedule(), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert {m["date"] for m in store.values()} == {"2026-10-05", "2026-11-09"}
    store["agendacenter-4500"] = {**store["schedule-school-committee-2026-11-09"], "id": "agendacenter-4500",
                                  "source": "agendacenter", "slug": "2026-11-09-school-committee-2",
                                  "first_seen": "2026-11-05T07:00:00-05:00", "posted_title": "School Committee Agenda"}
    (tmp_path / "meetings" / "meetings.json").write_text(__import__("json").dumps(store))
    built = build_site.load_meetings(tmp_path, NOW.date())
    november = [m for m in built["all"] if m["date"] == "2026-11-09"]
    assert len(november) == 1 and november[0]["id"] == "schedule-school-committee-2026-11-09"
    assert november[0]["listing"] == "published schedule" or november[0]["source"] == "schedule"


def test_config_is_checked():
    with pytest.raises(SystemExit, match="needs url, source_name, and the board"):
        schedule.check({"slug": "malden", "schedule_meetings": {"url": URL, "source_name": "Malden Public Schools"}})


# A district's page listing one calendar year's dates (Bristol Public Schools' BOE Calendar, saved December 8, 2026
# and trimmed to its schedule: tests/fixtures/schedule_page_year.html), its last date December 2.
YEAR_PAGE = (FIXTURES / "schedule_page_year.html").read_text(encoding="utf-8")
YEAR_URL = "https://www.bristol.k12.ct.us/boe-calendar"
YEAR_SETTINGS = {"url": YEAR_URL, "source_name": "Bristol Public Schools", "body": "Board of Education"}
YEAR_NAME = "Bristol Public Schools schedule"


class FakePage:
    def __init__(self, page):
        self.page = page

    def get(self, url):
        assert url == YEAR_URL
        return FakeResponse(self.page.encode())


@pytest.fixture
def bristol(malden):
    malden["schedule_meetings"] = dict(YEAR_SETTINGS)
    return malden


def test_a_years_dates_are_read_past_ones_too():
    found = schedule.board_dates(YEAR_PAGE, YEAR_SETTINGS)
    assert {day for day, _ in found} >= {"2026-01-07", "2026-09-09", "2026-11-04", "2026-12-02"}
    assert max(day for day, _ in found) == "2026-12-02"
    assert schedule.meetings(YEAR_PAGE, YEAR_SETTINGS, "2026-12-08", "2027-02-06") == []


def test_a_schedule_whose_last_date_has_passed_hasnt_broken(bristol, tmp_path):
    """The page lists the year's dates, the last on December 2, and not yet the next year's: after that day it
    lists none ahead, and the calendar is checked, not failed."""
    first = fetch_meetings.run(bristol, FakePage(YEAR_PAGE), tmp_path, now=datetime(2026, 12, 1, 7, 0, tzinfo=TZ))
    assert first["calendars"][YEAR_NAME]["listed"] == 1 and not first["failed_calendars"]
    later = datetime(2026, 12, 8, 7, 0, tzinfo=TZ)
    status = fetch_meetings.run(bristol, FakePage(YEAR_PAGE), tmp_path, now=later)
    assert not status["failed_calendars"] and not status["errors"]
    checked = status["calendars"][YEAR_NAME]
    assert checked["listed"] == 0 and checked["on_page"] == 12
    assert checked["updated_at"] == later.isoformat(timespec="seconds")
    assert load_store(tmp_path)["schedule-board-of-education-2026-12-02"].get("listed", True)


@pytest.mark.parametrize("page, failed", [(YEAR_PAGE, []), ("<p>This page has moved.</p>", [YEAR_NAME])])
def test_a_status_from_before_on_page_is_read(bristol, tmp_path, page, failed):
    """A status saved before on_page was kept, one meeting listed: the page's dates are compared with that count,
    so the page past its last date is checked, and a page with no dates fails."""
    folder = tmp_path / "meetings"
    folder.mkdir()
    (folder / "status.json").write_text(json.dumps(
        {"updated_at": "2026-12-02T04:11:03-05:00",
         "calendars": {YEAR_NAME: {"listed": 1, "updated_at": "2026-12-02T04:11:03-05:00"}}}))
    status = fetch_meetings.run(bristol, FakePage(page), tmp_path, now=datetime(2026, 12, 8, 7, 0, tzinfo=TZ))
    assert status["failed_calendars"] == failed
    assert not failed or "lists no meetings, after 1 last time" in status["errors"][0]


@pytest.mark.parametrize("day, failed", [(datetime(2027, 1, 31, 7, 0, tzinfo=TZ), []),
                                         (datetime(2027, 2, 1, 7, 0, tzinfo=TZ), [YEAR_NAME])])
def test_a_schedule_no_longer_kept_up_fails(bristol, tmp_path, day, failed):
    """A page whose newest date is more than days_ahead (60) past has listed no meeting for a whole window ahead:
    it counts as failed, not checked."""
    status = fetch_meetings.run(bristol, FakePage(YEAR_PAGE), tmp_path, now=day)
    assert status["failed_calendars"] == failed
    assert not failed or "newest date, 2026-12-02, is more than 60 days past" in status["errors"][0]


def test_only_dates_naming_a_board_are_counted():
    page = "<p>10/19/26 Operations Comm.</p><p>10/26/26 BOE Meeting</p><p>10/27/26 Holiday</p>"
    settings = {"url": URL, "source_name": "Wallingford Public Schools",
                "names": {"BOE": "Board of Education", "Operations": "Board of Education Operations Committee"}}
    assert [day for day, _ in schedule.board_dates(page, settings)] == ["2026-10-19", "2026-10-26"]


def test_a_schedule_page_that_loses_its_dates_has_broken(bristol, tmp_path):
    """A page that listed dates and lists none (a moved page, a changed layout) counts as failed, every run, and
    its last check is kept."""
    first = fetch_meetings.run(bristol, FakePage(YEAR_PAGE), tmp_path, now=datetime(2026, 12, 8, 7, 0, tzinfo=TZ))
    moved = "<html><body><p>This page has moved.</p></body></html>"
    for day in (9, 10):
        status = fetch_meetings.run(bristol, FakePage(moved), tmp_path, now=datetime(2026, 12, day, 7, 0, tzinfo=TZ))
        assert status["failed_calendars"] == [YEAR_NAME]
        assert f"lists no meetings, after {first['calendars'][YEAR_NAME]['on_page']} last time" in status["errors"][0]
        assert status["calendars"][YEAR_NAME] == first["calendars"][YEAR_NAME]
