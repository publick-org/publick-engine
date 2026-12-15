"""Why a meeting's minutes, agenda or summary isn't shown, and whether the meetings
calendar is behind (pipeline/absences.py), and how the pages say it."""

import json
from collections import defaultdict
from datetime import date, datetime, timedelta

import pytest
from conftest import BUILT_AT, TZ

from pipeline import absences

TODAY = date(2026, 10, 4)
AGENDA_CENTER = {"meetings": {"agenda_center": {"base_url": "https://example.gov", "since": "2026-01-01"}},
                 "summaries": {"model": "m"}}
# Manchester: aldermanic boards from CivicClerk, every other board from the city calendar, which links no minutes.
CIVICCLERK_AND_CALENDAR = {"meetings": {"civicclerk": {"since": "2026-01-01"}, "dnn": {"since": "2026-01-01"}}}
ARCHIVE = {"meetings": {}, "archive": {"minutes_since": "2026-06-28"}}


def meeting(**fields):
    return {"date": "2026-08-01", "body": "Planning Board", "status": "scheduled", "listed": True,
            "source": "agendacenter", "minutes": [], **fields}


@pytest.mark.parametrize("m", [
    meeting(status="cancelled"),
    meeting(status="postponed"),
    meeting(listed=False),
    meeting(date="2026-10-04"),
    meeting(minutes=[{"id": "x"}]),
], ids=["cancelled", "postponed", "no longer listed", "today", "has minutes"])
def test_no_minutes_gap_to_explain(m):
    assert absences.minutes_gap(AGENDA_CENTER, m, TODAY) is None


def test_minutes_not_posted_says_where_from():
    assert absences.minutes_gap(AGENDA_CENTER, meeting(), TODAY) == {"reason": "not_posted", "source": "agendacenter"}


def test_minutes_the_city_links_but_not_saved():
    gap = absences.minutes_gap(AGENDA_CENTER, meeting(minutes_url="https://example.gov/m.pdf"), TODAY)
    assert gap == {"reason": "linked", "url": "https://example.gov/m.pdf"}


def test_minutes_before_collection_starts():
    gap = absences.minutes_gap(ARCHIVE, meeting(source="calendar", date="2026-06-01"), TODAY)
    assert gap == {"reason": "before", "since": "2026-06-28"}


def test_calendar_board_whose_minutes_no_source_reads():
    """A Manchester calendar board's meeting doesn't say its minutes are coming."""
    assert absences.minutes_gap(CIVICCLERK_AND_CALENDAR, meeting(source="calendar"), TODAY) == {"reason": "not_collected"}
    gap = absences.minutes_gap(CIVICCLERK_AND_CALENDAR, meeting(source="civicclerk"), TODAY)
    assert gap["reason"] == "not_posted" and gap["source"] == "civicclerk"


def test_calendar_meeting_gets_minutes_from_the_agenda_center_or_archive():
    assert absences.minutes_gap(AGENDA_CENTER, meeting(source="calendar"), TODAY)["source"] == "agendacenter"
    assert absences.minutes_gap(ARCHIVE, meeting(source="calendar"), TODAY)["source"] == "archive"


def test_school_board_sources():
    finalsite = {"finalsite_meetings": {"since": "2026-07-01"}}
    assert absences.minutes_gap(finalsite, meeting(source="finalsite"), TODAY)["source"] == "finalsite"
    # A district calendar feed carries no documents, but the same meeting from its Drive folders does.
    drive = {"drive_meetings": {"since": "2026-06-28"}, "ical_meetings": {"since": "2026-06-28"}}
    assert absences.minutes_gap(drive, meeting(source="ical"), TODAY) == {"reason": "not_collected"}
    combined = meeting(source="ical", listings=[{"id": "a", "source": "ical"}, {"id": "b", "source": "drive"}])
    assert absences.minutes_gap(drive, combined, TODAY)["source"] == "drive"


def test_school_board_minutes_gap_names_the_district_website():
    """A district's meeting combined with the city calendar's listing of it: the gap names the district's
    website from the district's listing, not the calendar's record (Waltham, 2026-10-13)."""
    page = {"page_meetings": {"since": "2026-01-01"}}
    combined = meeting(source="calendar", source_url="https://city.example/calendar/1", listings=[
        {"id": "a", "source": "calendar", "source_url": "https://city.example/calendar/1"},
        {"id": "b", "source": "page", "source_url": "https://schools.example/minutes", "source_name": "Example Public Schools"}])
    gap = absences.minutes_gap(page, combined, TODAY)
    assert gap == {"reason": "not_posted", "source": "page",
                   "url": "https://schools.example/minutes", "name": "Example Public Schools"}
    alone = meeting(source="page", source_url="https://schools.example/minutes", source_name="Example Public Schools")
    assert absences.minutes_gap(page, alone, TODAY)["name"] == "Example Public Schools"


WALTHAM = {"meetings": {"agenda_center": {"since": "2026-01-01"}}, "page_meetings": {"since": "2026-01-01"}}
CALENDAR_LISTING = {"id": "621", "source": "calendar", "source_url": "https://city.example/Calendar.aspx?EID=621"}
DISTRICT_LISTING = {"id": "page-2026-08-01-meeting", "source": "page", "source_url": "https://schools.example/minutes",
                    "source_name": "Example Public Schools"}


@pytest.mark.parametrize("first, second", [(CALENDAR_LISTING, DISTRICT_LISTING), (DISTRICT_LISTING, CALENDAR_LISTING)],
                         ids=["calendar first", "district first"])
def test_a_meeting_in_two_sources_awaits_minutes_on_the_boards_own_website(first, second):
    """Waltham's School Committee: the city calendar's listing (whose minutes would be in the Agenda Center)
    and the district's page both collect minutes from the same date. The page names the district's website,
    whichever listing is the meeting's own and whatever order the listings are in; it once depended on the
    order of a set of source names, which changes from run to run with Python's hash seed."""
    m = meeting(source=first["source"], source_url=first["source_url"], listings=[first, second])
    assert absences.minutes_gap(WALTHAM, m, TODAY) == {"reason": "not_posted", "source": "page",
                                                       "url": "https://schools.example/minutes", "name": "Example Public Schools"}


SOMERVILLE = {"meetings": {"legistar": {"since": "2026-01-01"}}, "meetingdocs_meetings": {"since": "2026-07-01"}}
LEGISTAR_LISTING = {"id": "legistar-901", "source": "legistar", "source_url": "https://somervillema.legistar.com/x"}
EVENTS_LISTING = {"id": "meetingdocs-2026-08-01-finance", "source": "meetingdocs",
                  "source_url": "https://www.somervillema.gov/events/2026/08/01/finance", "source_name": "City of Somerville"}


def test_a_fallback_listings_minutes_come_after_the_citys():
    """Somerville's council committees: in Legistar and on the city's events page, read as a fallback. The note
    on minutes not yet posted names Legistar, not the events page, though a board's own source ranks first."""
    m = meeting(source="legistar", listings=[{**EVENTS_LISTING, "fallback": True}, LEGISTAR_LISTING])
    assert absences.minutes_source(SOMERVILLE, m) == ("legistar", "2026-01-01")
    assert absences.minutes_gap(SOMERVILLE, m, TODAY) == {"reason": "not_posted", "source": "legistar"}
    # The School Committee's own listing on the same page still comes first.
    m = meeting(source="legistar", listings=[EVENTS_LISTING, LEGISTAR_LISTING])
    assert absences.minutes_source(SOMERVILLE, m) == ("meetingdocs", "2026-07-01")
    # A joint meeting the School Committee's own listing has too, on the same page: the board's own source, first,
    # and the note links its listing, not the fallback's.
    school = {**EVENTS_LISTING, "id": "meetingdocs-2026-08-01-school", "source_url": "https://www.somervillema.gov/events/school"}
    m = meeting(source="legistar", listings=[{**EVENTS_LISTING, "fallback": True}, school, LEGISTAR_LISTING])
    assert absences.minutes_source(SOMERVILLE, m) == ("meetingdocs", "2026-07-01")
    assert absences.minutes_gap(SOMERVILLE, m, TODAY)["url"] == "https://www.somervillema.gov/events/school"
    # A meeting only the fallback listing has gets its minutes there.
    m = meeting(source="meetingdocs", fallback=True, source_url=EVENTS_LISTING["source_url"])
    assert absences.minutes_source(SOMERVILLE, m) == ("meetingdocs", "2026-07-01")


def test_minutes_source_order_is_documented():
    """The board's own sources (pipeline/meeting_sources.py, in its order) before the city's systems, and the
    city's posting of a meeting before its Archive Center."""
    assert absences.MINUTES_ORDER == ("drive", "finalsite", "page", "diligent", "boardbook", "opengov", "meetingdocs", "proudcity", "drupal", "wordpress",
                                      "revize", "revize_calendar", "govoffice", "laserfiche", "civiclive",
                                      "civicweb", "granicus", "iqm2", "sharpschool", "agendacenter", "civicclerk", "legistar", "primegov", "filelist", "archive")


def test_a_source_that_doesnt_collect_minutes_from_the_meetings_date_yet_is_passed_over():
    m = meeting(source="calendar", listings=[CALENDAR_LISTING, DISTRICT_LISTING])
    later_district = {**WALTHAM, "page_meetings": {"since": "2026-09-01"}}
    assert absences.minutes_gap(later_district, m, TODAY)["source"] == "agendacenter"
    # The district's page collects from the meeting's date on: its minutes are posted there, though the
    # city's Agenda Center started earlier.
    later_city = {"meetings": {"agenda_center": {"since": "2025-01-01"}}, "page_meetings": {"since": "2026-07-01"}}
    assert absences.minutes_gap(later_city, m, TODAY)["source"] == "page"
    # Neither yet: the earliest date either collects from.
    both_later = {"meetings": {"agenda_center": {"since": "2026-09-01"}}, "page_meetings": {"since": "2026-08-15"}}
    assert absences.minutes_gap(both_later, m, TODAY) == {"reason": "before", "since": "2026-08-15"}


def test_agenda_gap():
    assert absences.agenda_gap(meeting(source="calendar"), TODAY) == {"reason": "none_linked"}
    assert absences.agenda_gap(meeting(status="cancelled"), TODAY) == {"reason": "not_held"}
    for fields in ({"agendas": [{"file": "a.pdf"}]}, {"agenda_url": "u"}, {"documents_url": "u"}, {"date": "2026-10-05"}):
        assert absences.agenda_gap(meeting(**fields), TODAY) is None


def test_summary_gap():
    assert absences.summary_gap({}, meeting()) == {"reason": "off"}
    since = {"summaries": {"model": "m", "since": "2026-09-01"}}
    assert absences.summary_gap(since, meeting()) == {"reason": "before", "since": "2026-09-01"}
    assert absences.summary_gap(since, meeting(date="2026-09-15")) is None


def test_calendar_behind():
    config = {"meetings": {}, "freshness": {"sources": [{"file": "meetings/status.json", "max_days": 3}]}}
    now = datetime(2026, 10, 4, 8, 0, tzinfo=TZ)
    read = lambda days: {"updated_at": (now - timedelta(days=days)).isoformat()}
    assert absences.calendar_behind(config, read(2.5), now) is None
    assert absences.calendar_behind(config, read(4), now) == {"since": "2026-09-30"}
    assert absences.calendar_behind(config, None, now) == {"since": None}
    # Without a [freshness] row, two days.
    assert absences.calendar_behind({"meetings": {}}, read(2.5), now) == {"since": "2026-10-01"}
    assert absences.calendar_behind({}, None, now) is None
    # A calendar that failed and has never been read is behind, however recent the status (Laconia, NH,
    # whose site never answered: its first runs' status was stamped by the run that tried).
    tried = {**read(0.1), "calendars": {}, "failed_calendars": ["city calendar", "Agenda Center"]}
    assert absences.calendar_behind(config, tried, now) == {"since": None}
    # One that failed today but was read before counts from its last good read, as before.
    once = {**read(1), "calendars": {"city calendar": {"updated_at": read(1)["updated_at"]}},
            "failed_calendars": ["city calendar"]}
    assert absences.calendar_behind(config, once, now) is None


# ---- On the pages (the fixture town, built on BUILT_AT) ---------------------------

def test_a_cancelled_meeting_doesnt_wait_for_minutes(site_dir):
    page = (site_dir / "meetings" / "2026-09-28-licensing-board" / "index.html").read_text()
    assert "Cancelled" in page
    assert "What was decided" not in page and "not been posted" not in page and "haven't been posted" not in page


def test_missing_minutes_say_where(site_dir, data_dir):
    """A held meeting without minutes says where they'll be posted, but not for how many days they've been awaited,
    which would change its page every day (the meeting's date is on it)."""
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    held = [m for m in store.values() if m["date"] < BUILT_AT.date().isoformat() and not m.get("minutes")
            and m.get("status", "scheduled") == "scheduled" and m.get("listed", True)]
    assert held
    for m in held:
        page = (site_dir / "meetings" / m["slug"] / "index.html").read_text()
        gap = page[page.index('data-gap="not_posted"'):]
        assert gap.startswith('data-gap="not_posted">Minutes haven\'t been posted on the <a'), m["slug"]
        assert "</a> yet. Minutes usually come out" in gap[:400] and "after the meeting" not in gap[:400], m["slug"]


def test_a_calendar_not_read_lately_is_said_not_shown_as_empty(site_dir):
    """The fixture's calendar was last read on September 27, five days before it's built."""
    note = "This site hasn't been able to check the city's meeting listings since September 27, 2026"
    for page in ("index.html", "meetings/index.html"):
        assert note in (site_dir / page).read_text(), page
    assert "Some of this site's data is behind" in (site_dir / "about" / "index.html").read_text()


def test_a_board_page_starts_at_its_own_first_meeting(site_dir, data_dir):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    first = defaultdict(list)
    for m in store.values():
        first[m["slug"].split("-", 3)[3]].append(m["date"])
    slug, dates = next((s, d) for s, d in sorted(first.items()) if min(d)[:7] > min(m["date"] for m in store.values())[:7])
    page = (site_dir / "meetings" / "boards" / slug / "index.html").read_text()
    month = date.fromisoformat(min(dates)).strftime("%B %Y")
    assert f"Meetings recorded here start in {month}." in page



def test_a_calendar_link_to_the_agenda_is_given(tmp_path):
    """Manchester's calendar links some boards' agendas (documents_url) without a copy saved:
    the page links it, rather than leaving the Agenda heading empty."""
    from pipeline import build_site
    data = tmp_path / "data"
    (data / "meetings").mkdir(parents=True)
    record = {"id": "dnn-1", "body": "Planning Board", "date": "2026-09-17", "slug": "2026-09-17-planning-board",
              "title": "Planning Board", "source": "calendar", "first_seen": "2026-09-01T08:00:00-04:00",
              "documents_url": "https://example.gov/2026-09-17_PB_AGENDA.PDF"}
    (data / "meetings" / "meetings.json").write_text(json.dumps({"dnn-1": record}))
    m = build_site.load_meetings(data, BUILT_AT.date())["all"][0]
    absences.annotate({"all": [m]}, {"meetings": {}}, BUILT_AT.date())
    assert m["agenda_gap"] is None and m["minutes_gap"] == {"reason": "not_collected"}


# ---- Sections: behind, and not covered ---------------------------------------------

def test_section_behind_picks_the_sections_own_sources():
    rows = [{"label": "Meetings calendar", "file": "meetings/status.json", "stale": True},
            {"label": "Board of Education meetings", "file": "meetings/finalsite_status.json", "stale": True},
            {"label": "Meeting summaries", "file": "summaries", "stale": True, "waiting": ["agenda"]},
            {"label": "School figures", "file": "schools/schools.json", "stale": True},
            {"label": "Housing figures", "file": "housing/housing.json", "stale": False}]
    # The calendar's own note says when it's behind, where meetings are listed.
    assert [r["label"] for r in absences.section_behind(rows, "meetings")] == ["Board of Education meetings", "Meeting summaries"]
    assert [r["label"] for r in absences.section_behind(rows, "schools")] == ["School figures"]
    assert absences.section_behind(rows, "housing") == [] and absences.section_behind(rows, None) == []


def test_a_meetings_page_names_only_the_sources_that_list_its_meetings():
    rows = [{"label": "Meetings (town website)", "file": "meetings/status.json", "stale": True, "browser_check": {"x": 1}},
            {"label": "Board of Education meetings", "file": "meetings/finalsite_status.json", "stale": True},
            {"label": "Meeting summaries", "file": "summaries", "stale": True, "waiting": ["agenda"]}]
    council = {"source": "filelist", "listings": [{"source": "filelist"}]}
    school = {"source": "finalsite", "listings": [{"source": "schedule"}, {"source": "finalsite"}]}
    labels = lambda meetings: [r["label"] for r in absences.section_behind(rows, "meetings", meetings)]
    # The town's own sources and the summaries are every meeting's; the district's site only its meetings'.
    assert labels([council]) == ["Meetings (town website)", "Meeting summaries"]
    assert labels([school]) == [r["label"] for r in rows]
    assert labels([council, school]) == labels(None) == [r["label"] for r in rows]
    # A record not yet put together with its listings: its own source.
    assert labels([{"source": "finalsite"}]) == [r["label"] for r in rows]


def test_not_covered_says_why_each_section_is_missing():
    from pipeline import states
    config = {"slug": "wallingford", "town": {"state": "Connecticut", "state_abbr": "CT"},
              "sections": [{"slug": s} for s in ("meetings", "schools", "housing", "officials")],
              "absences": {"311": "The town doesn't publish its service requests."}}
    gaps = absences.not_covered(config, states.for_town(config))
    # Connecticut has a budget package, so the town's config just doesn't list the section yet.
    assert gaps == [{"section": "311", "reason": "no_311", "note": "The town doesn't publish its service requests."},
                    {"section": "budget", "reason": "not_added", "note": None}]
    # A state the engine has no package for.
    elsewhere = {**config, "town": {"state": "New York", "state_abbr": "NY"}}
    assert absences.not_covered(elsewhere, states.for_town(elsewhere))[1] == {"section": "budget", "reason": "state", "note": None}
    config["absences"] = {"parks": "No parks."}
    with pytest.raises(SystemExit, match="parks"):
        absences.not_covered(config, states.for_town(config))


def test_officials_at_large_and_dashes(config, data_dir):
    import copy
    from pipeline import officials
    at_large = copy.deepcopy(config)
    for body in at_large["officials"]["bodies"]:
        for m in body["members"]:
            m.pop("ward", None), m.pop("wards", None)
    assert officials.load(at_large, data_dir)["at_large"]
    assert not officials.load(config, data_dir)["at_large"]
    at_large["officials"]["bodies"][0]["members"][0].pop("term_ends", None)
    assert officials.load(at_large, data_dir)["dashes"]
    assert officials.at_large(at_large) and not officials.at_large(config)


def test_officials_seat_column_only_where_seats_differ(config, data_dir):
    import copy
    from pipeline import officials
    same = copy.deepcopy(config)
    for m in same["officials"]["bodies"][1]["members"]:
        m["seat"] = "At-large"
        m.pop("ward", None), m.pop("wards", None)
    assert not officials.load(same, data_dir)["bodies"][1]["show_seat"]
    mayor, council = officials.load(config, data_dir)["bodies"][:2]
    assert not mayor["show_seat"] and council["show_seat"]


def test_a_seat_the_ward_map_doesnt_follow_is_neither_by_ward_nor_citywide(config, data_dir):
    """Worcester's School Committee districts are precincts from several wards: wards = [] lists the seat
    with its body, not under any ward, and not with the members elected citywide."""
    import copy
    from pipeline import officials
    town = copy.deepcopy(config)
    town["officials"]["bodies"].append({"name": "School Committee", "url": "https://example.org/sc", "members": [
        {"name": "Pat District", "seat": "District A", "wards": []},
        {"name": "Sam At-Large", "seat": "At-large"}]})
    found = officials.load(town, data_dir)
    assert [m["name"] for m in found["bodies"][-1]["members"]] == ["Pat District", "Sam At-Large"]
    assert "Pat District" not in {m["name"] for m in found["citywide"]}
    assert "Sam At-Large" in {m["name"] for m in found["citywide"]}
    assert not any(m["name"] == "Pat District" for w in found["wards"] for m in w["members"])


def assert_dashes_explained(site):
    """Every page of a built site with a – in a table has a legend for it (site_checks does the same)."""
    import re
    for path in site.rglob("*.html"):
        html = path.read_text(encoding="utf-8")
        if re.search(r"<td[^>]*>\s*–\s*</td>", html):
            assert "dash-legend" in html, path


def test_dashes_are_explained_on_the_fixture_site(site_dir):
    assert_dashes_explained(site_dir)


def test_section_pages_say_what_is_behind(site_dir, data_dir, config):
    from pipeline import freshness
    behind = absences.section_behind(freshness.check(config, data_dir, BUILT_AT), "311")
    page = (site_dir / "311" / "index.html").read_text()
    assert ('id="data-behind"' in page) == bool(behind)
    for r in behind:
        assert r["label"] in page
