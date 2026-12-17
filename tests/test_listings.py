"""A CivicPlus city calendar read month by month, and one meeting listed in more
than one place shown as one (pipeline/listings.py). Run offline against Malden's
saved calendar (tests/fixtures/civicplus_list_2026-10.html) and Agenda Center."""

import copy
import itertools
import json
from datetime import date, datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse
from test_agendacenter import COMMITTEES, PAGE as AGENDA_PAGE

from pipeline import build_site, civicplus, fetch_meetings, identity, listings, meeting_store, network, summarize
from pipeline.meeting_store import load_store
from pipeline.http import FetchError

BASE = "https://www.cityofmalden.org"
LIST_PAGE = (FIXTURES / "civicplus_list_2026-10.html").read_text(encoding="utf-8")
NOW = datetime(2026, 10, 2, 7, 0, tzinfo=TZ)


# ---- The calendar's list view ------------------------------------------------

def test_list_url():
    assert civicplus.list_url(BASE, date(2026, 11, 1)) == f"{BASE}/Calendar.aspx?CID=0&view=list&month=11&year=2026"


def test_list_events():
    events = civicplus.parse_list(LIST_PAGE, BASE)
    assert len(events) == 33
    assert {e["calendar"] for e in events} == {"Boards and Commissions Meetings", "Main Calendar", "Teen Center"}
    school = next(e for e in events if e["id"] == "6396")
    assert school == {
        "id": "6396", "calendar_id": "26", "calendar": "Boards and Commissions Meetings",
        "source_url": f"{BASE}/Calendar.aspx?EID=6396", "raw_title": "School Committee Meeting",
        "date": "2026-10-05", "start_time": "18:00", "end_time": None,
        "location_name": "Herbert L. Jackson Council Chamber Room 106", "address": "215 Pleasant St., Malden, MA 02148",
        "title": "School Committee Meeting", "body": "School Committee", "status": "scheduled", "special": False,
    }


def test_a_note_in_the_location_box_is_not_a_place():
    """Malden's Affordable Housing Trust gives its Teams link where the place would be."""
    trust = next(e for e in civicplus.parse_list(LIST_PAGE, BASE) if e["body"] == "Affordable Housing Trust Fund")
    assert (trust["start_time"], trust["end_time"]) == ("17:00", "18:00")
    assert trust["location_name"] == "" and trust["address"] == ""


def test_a_cancellation_stamped_in_the_description():
    """Gloucester's clerk leaves the name as it was and stamps the event's description "POSTED: ... ||
    CANCELLED: ..." (its Planning Board calendar, December 2026)."""
    page = (FIXTURES / "civicplus_list_gloucester_2026-12.html").read_text(encoding="utf-8")
    events = {e["id"]: e for e in civicplus.parse_list(page, "https://www.gloucester-ma.gov")}
    assert events["13080"]["title"] == "Planning Board" and events["13080"]["status"] == "cancelled"
    assert events["13083"]["status"] == "cancelled"  # its Subcommittee, December 3
    assert [e["status"] for i, e in events.items() if i not in ("13080", "13083")] == ["scheduled"] * (len(events) - 2)


@pytest.mark.parametrize("description, status", [
    ("POSTED: December 14, 2026 @ 10:14 AM  ||  CANCELLED: December 15, 2026 @ 8:11 AM", "cancelled"),
    ("POSTED 12/3/2026 @ 4:15 PM || CANCELED 12/4/2026 @ 9:36 AM", "cancelled"),
    ("POSTED: December 1, 2026 || Cancelled Dec. 3, 2026", "cancelled"),
    ("POSTED: December 1, 2026\nCANCELLED: December 3, 2026", "cancelled"),  # a stamp a line
    ("*CANCELLED*", "cancelled"),
    ("POSTED: November 3, 2026 || POSTPONED: November 5, 2026", "postponed"),
    # The latest stamp: a meeting cancelled and posted again is held.
    ("POSTED: November 3, 2026 || CANCELLED: November 4, 2026 || REPOSTED: November 5, 2026", "scheduled"),
    ("POSTED: November 3, 2026 || POSTPONED: November 4, 2026 || CANCELLED: November 5, 2026", "cancelled"),
    ("POSTED: November 24, 2026 @ 12:28 PM || REVISED: December 1, 2026", "scheduled"),
    # Not a stamp: the city's own words, or a word with more than a date after it.
    ("Rescheduled from the meeting cancelled on December 3", None),
    ("Postponed June 3 hearing continues tonight", None),
    ("Cancelled May 5 meeting will be held at the library", None),
    ("Cancelled 2025 meetings are listed at the clerk's office", None),
    ("October 7 | Cancelled: due to low enrollment", None),
    # Stamps are read only where they're all the description has.
    ("POSTED: December 1, 2026 || MEETING CANCELLED: December 3, 2026", None),
    ("Agenda\n1. Minutes\n2. 5 Elm St variance\nCANCELLED\n3. Other business", None),
    ("Public hearing: 12 Main St\nPostponed\nPublic hearing: 14 Elm St", None),
    ("CANCELLED\nThe board lacks a quorum", None),
    ("Click More Details for the Teams Link", None),
    ("", None),
])
def test_stamp_status(description, status):
    assert civicplus.stamp_status(description) == status


@pytest.mark.parametrize("description, noted", [
    ("meeting canceled", True),  # Essex's Board of Health, 2026-11-19: no stamp, so the report names it
    ("POSTED: December 1, 2026 || MEETING CANCELLED: December 3, 2026", True),
    ("POSTED: December 14, 2026 || CANCELLED: December 15, 2026", False),  # read as the meeting's status
    ("POSTED: December 1, 2026 @ 10:34 AM", False),
    ("Agenda\n1. Minutes\n2. 5 Elm St variance\nCANCELLED\n3. Other business", True),
    ("Click More Details for the Teams Link", False),
])
def test_status_note(description, noted):
    assert bool(civicplus.status_note(description)) is noted


def test_a_calendars_status_notes_keep_each_text_once_and_the_nearest_first():
    """A town's boilerplate on every event is one entry, with how many more, so it doesn't fill the list; the
    nearest upcoming come before past ones, so next week's aren't cut for next month's."""
    notes = [{"id": str(i), "date": f"2026-12-{i:02d}", "board": "Board", "note": "Meetings may be cancelled due to weather"}
             for i in range(1, 29)]
    notes += [{"id": "a", "date": "2026-12-20", "board": "Board of Health", "note": "meeting canceled"},
              {"id": "b", "date": "2026-11-30", "board": "Conservation Commission", "note": "canceled, see the clerk"}]
    kept, count = fetch_meetings.status_notes(notes, "2026-12-16")
    assert count == 3
    assert [(n["id"], n.get("more")) for n in kept] == [("16", 27), ("a", None), ("b", None)]


def test_a_stamp_in_the_description_shown_where_the_hidden_one_is_left_out():
    """An event with no named place ("Planning Board Subcommittee - REMOTE MEETING") has no hidden schema.org
    data: the description shown before its "More Details" link is read (Gloucester's of 2026-11-19 was stamped
    there)."""
    page = (FIXTURES / "civicplus_list_gloucester_2026-12.html").read_text(encoding="utf-8")
    event = page[page.index('id="eventTitle_13120"'):page.index('aria-labelledby="eventTitle_13120')]
    assert 'itemprop="description"' not in event
    stamped = page.replace("<p>POSTED: December 8, 2026 @ 11:30 AM</p>",
                           "<p>POSTED: December 8, 2026 @ 11:30 AM || CANCELLED: December 9, 2026 @ 9:00 AM</p>")
    assert stamped != page
    before = {e["id"]: e for e in civicplus.parse_list(page, "https://www.gloucester-ma.gov")}
    after = {e["id"]: e for e in civicplus.parse_list(stamped, "https://www.gloucester-ma.gov")}
    assert (before["13120"]["status"], after["13120"]["status"]) == ("scheduled", "cancelled")


def test_a_cancellation_stamped_in_the_feed():
    """The calendar's RSS feed gives the same description, after the event's date, time and place."""
    feed = (FIXTURES / "civicplus_calendar.xml").read_text(encoding="utf-8")
    stamped = feed.replace("POSTED: September 24, 2026 @ 3:42 PM",
                           "POSTED: September 24, 2026 @ 3:42 PM  ||  CANCELLED: September 25, 2026 @ 9:00 AM", 1)
    before = civicplus.parse_calendar_feed(feed, "https://www.gloucester-ma.gov")
    after = civicplus.parse_calendar_feed(stamped, "https://www.gloucester-ma.gov")
    assert [e["status"] for e in before] == ["scheduled"] * len(before)
    assert [e["status"] for e in after] == ["cancelled"] + ["scheduled"] * (len(after) - 1)


@pytest.mark.parametrize("title, body, shown", [
    ("CITY COUNCIL REGULAR MEETING", "City Council", "City Council Regular Meeting"),
    ("PLANNING BOARD - PUBLIC HEARING", "Planning Board", "Planning Board - Public Hearing"),
    ("LAWRENCE SCHOOL COMMITTEE", "Lawrence School Committee", "Lawrence School Committee"),
    ("Regular City Council Meeting", "City Council", "Regular City Council Meeting"),
    ("Community Preservation Committee (CPC)", "Community Preservation Committee", "Community Preservation Committee (CPC)"),
    ("Beverly License Board Meeting - Agenda - October 1, 2026", "Beverly License Board",
     "Beverly License Board Meeting - Agenda - October 1, 2026"),
    ("CANCELLED---Budget/Managment Analyst Preliminary Screening Committee Meeting",
     "Budget/Managment Analyst Preliminary Screening Committee", "Budget/Managment Analyst Preliminary Screening Committee Meeting"),
    # A committee of the board named after it is the committee's meeting, not the board's (Lawrence).
    ("City Council - Ordinance Committee", "City Council Ordinance Committee", "City Council - Ordinance Committee"),
    ("City Council - Committee of the Whole", "City Council Committee of the Whole",
     "City Council - Committee of the Whole"),
    ("City Council - Public Safety and Emergency Management Committee",
     "City Council Public Safety and Emergency Management Committee",
     "City Council - Public Safety and Emergency Management Committee"),
    ("School Committee - Finance Subcommittee Meeting", "School Committee Finance Subcommittee",
     "School Committee - Finance Subcommittee Meeting"),
])
def test_calendar_titles(title, body, shown):
    parsed = civicplus.parse_title(title)
    assert (parsed["body"], parsed["title"]) == (body, shown)


def test_tidy_case_keeps_short_abbreviations():
    assert civicplus.tidy_case("LAWRENCE HOUSING AUTHORITY [LHA] BOARD OF COMMISSIONERS") == \
        "Lawrence Housing Authority [LHA] Board of Commissioners"


# ---- Reading it ---------------------------------------------------------------

class FakeMalden:
    """Malden's calendar for October (other months empty), an empty page for each event, its
    Agenda Center, and a PDF for any agenda."""

    def __init__(self, agenda_page: str = "", list_page: str = LIST_PAGE, event_pages: dict | None = None):
        self.agenda_page = agenda_page
        self.list_page = list_page
        self.event_pages = event_pages or {}
        self.pdf = (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        if "Calendar.aspx?CID=0&view=list" in url:
            return FakeResponse((self.list_page if "month=10&" in url else "<html></html>").encode())
        if "Calendar.aspx?EID=" in url:
            return FakeResponse(self.event_pages.get(url.rsplit("=", 1)[1], "<html></html>").encode())
        if "/AgendaCenter/Search/" in url:
            return FakeResponse(self.agenda_page.encode())
        if "/AgendaCenter/ViewFile/" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def malden(config):
    town = copy.deepcopy(config)
    for table in ("archive", "drive_meetings"):
        town.pop(table, None)
    town["meetings"] = {
        "base_url": BASE,
        "civicplus": {"calendars": ["Boards and Commissions Meetings"]},
        "aliases": {"Rules & Ordinance Committee": "City Council Rules and Ordinance Committee"},
    }
    return town


def test_reads_this_month_and_two_more(malden, tmp_path):
    client = FakeMalden()
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    months = [u.split("month=")[1] for u in client.urls if "view=list" in u]
    assert months == ["10&year=2026", "11&year=2026", "12&year=2026"]
    # Without an Agenda Center, each upcoming meeting's page is read for its online link and agenda.
    assert len([u for u in client.urls if "EID=" in u]) == 10
    assert status["calendars"]["city calendar"]["listed"] == 11
    store = load_store(tmp_path)
    assert {m["body"] for m in store.values()} >= {"School Committee", "City Council", "Malden Housing Authority",
                                                    "City Council Rules and Ordinance Committee"}
    # Only the calendar named in [meetings.civicplus] calendars: no Teen Center, no Main Calendar.
    assert not any("Vaccine" in m["title"] for m in store.values())
    council = store["6395"]
    assert (council["source_url"], council["start_time"], council["listed"]) == (f"{BASE}/Calendar.aspx?EID=6395", "19:00", True)


def test_patterns_pick_meetings_from_every_calendar(malden, tmp_path):
    malden["meetings"]["civicplus"] = {"include_pattern": r"\b(council|committee)\b", "exclude_pattern": r"\bcultural\b"}
    fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    bodies = {m["body"] for m in load_store(tmp_path).values()}
    assert "Food Policy Council" in bodies          # on the Main Calendar
    assert "Malden Cultural Council" not in bodies
    assert "Malden Housing Authority" not in bodies


def test_a_stamped_cancellation_is_recorded_as_the_citys_change_and_a_status_word_unread_is_noted(malden, tmp_path):
    """The meeting's name stays as it was: the stamp is the city's change, in the meeting's history. A description
    with a status word no stamp reads is kept in the run's status for the network's report, and not on the meeting."""
    def described(page, eid, text):
        start = page.index(f'id="eventTitle_{eid}"')
        at = page.index('<p itemprop="description">', start)
        end = page.index("</p>", at)
        return page[:at] + f'<p itemprop="description">{text}' + page[end:]

    fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    assert load_store(tmp_path)["6396"]["status"] == "scheduled"
    page = described(LIST_PAGE, "6396", "POSTED: October 1, 2026 @ 9:00 AM || CANCELLED: October 2, 2026 @ 8:00 AM")
    page = described(page, "6395", "Meeting canceled, see the clerk")
    later = NOW.replace(hour=12)
    status = fetch_meetings.run(malden, FakeMalden(list_page=page), tmp_path, now=later)
    school = load_store(tmp_path)["6396"]
    assert school["status"] == "cancelled" and school["title"] == "School Committee Meeting"
    assert [(h["field"], h["old"], h["new"]) for h in school["history"]] == [("status", "scheduled", "cancelled")]
    assert status["calendars"]["city calendar"]["status_notes"] == [
        {"id": "6395", "date": "2026-10-06", "board": "City Council", "note": "Meeting canceled, see the clerk"}]
    assert status["calendars"]["city calendar"]["status_notes_count"] == 1
    assert load_store(tmp_path)["6395"]["status"] == "scheduled"
    assert not any("status_note" in m for m in load_store(tmp_path).values())


def read_pages(client):
    return sorted(u.rsplit("=", 1)[1] for u in client.urls if "EID=" in u)


def test_a_town_with_an_agenda_center_reads_event_pages_only_for_their_agenda_link(malden, tmp_path):
    """Only the next two weeks' meetings (fetch_meetings.AGENDA_LINK_DAYS), and not one whose board the
    Agenda Center lists that day by the same name: the City Council's of October 6 is there."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    client = FakeMalden(AGENDA_PAGE.replace("09222026-4441", "10062026-4441"))
    fetch_meetings.run(malden, client, tmp_path, now=NOW)
    # And yesterday's (6392, October 1), past now: read once for its link (PAST_LINK_DAYS).
    assert read_pages(client) == ["6309", "6392", "6393", "6394", "6396"]
    # A page with no "Download Agenda" link links no listing.
    store = load_store(tmp_path)
    assert all("agenda_listing" not in m for m in store.values())


def download_agenda(href: str) -> str:
    return f'<a id="ctl00_ctl00_MainContent_ModuleContent_ctl00_ctl04_lnkDownloadAgenda" href="{href}">Download Agenda</a>'


CLIMATE = "Climate Action &amp; Sustainability Commission Meeting"


def test_a_calendar_entry_and_the_agenda_its_page_links_are_one_meeting_whatever_their_names(malden, tmp_path):
    """The calendar calls Malden's climate commission "Climate Action & Sustainability Commission"; the
    Agenda Center files its agendas as "Commission on Climate Action and Sustainability". The event's
    "Download Agenda" link names the Agenda Center's listing, so the meeting is listed once."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    agendas = AGENDA_PAGE.replace("09092026-4408", "10132026-4408")
    calendar = LIST_PAGE.replace("<span>Malden Housing Authority </span>", f"<span>{CLIMATE}</span>", 1)
    page = download_agenda("/AgendaCenter/Commission-on-Climate-Action-and-Sustain-59/#_10132026-4408")
    client = FakeMalden(agendas, calendar, {"6309": page})
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)

    store = load_store(tmp_path)
    assert store["6309"]["agenda_listing"] == "agendacenter-4408"
    assert store["6309"]["body"] == "Commission on Climate Action and Sustainability"
    assert status["renamed"] == 1
    built = build_site.load_meetings(tmp_path, NOW.date())
    [m] = [m for m in built["all"] if m["date"] == "2026-10-13" and "Climate" in m["body"]]
    assert {x["id"] for x in m["listings"]} == {"6309", "agendacenter-4408"}
    assert (m["start_time"], m["agenda"]["source_url"]) == ("08:30", f"{BASE}/AgendaCenter/ViewFile/Agenda/_10132026-4408")

    # The link is known: the next run reads no page for it, and keeps the meeting together.
    again = FakeMalden(agendas, calendar, {"6309": page})
    fetch_meetings.run(malden, again, tmp_path, now=NOW)
    assert "6309" not in read_pages(again)
    assert load_store(tmp_path)["6309"]["body"] == "Commission on Climate Action and Sustainability"


def test_town_meeting_on_the_calendar_and_in_the_agenda_center_is_one_meeting(malden, tmp_path):
    """Sutton's calendar listed its fall session as "Annual Fall Town Meeting"; its Agenda Center files Town
    Meeting's warrants under "Town Meeting". Without aliases, both are the board Town Meeting, and one
    meeting (here, Malden's pages with October 13's entry and a category renamed)."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01"}
    calendar = LIST_PAGE.replace("<span>Malden Housing Authority </span>", "<span>Annual Fall Town Meeting</span>", 1)
    agendas = AGENDA_PAGE.replace('category-panel-2">Board of Appeal</h2>', 'category-panel-2">Town Meeting</h2>')
    agendas = agendas.replace("09162026-4400", "10132026-4400")
    fetch_meetings.run(malden, FakeMalden(agendas, calendar), tmp_path, now=NOW)

    store = load_store(tmp_path)
    assert (store["6309"]["body"], store["agendacenter-4400"]["body"]) == ("Town Meeting", "Town Meeting")
    built = build_site.load_meetings(tmp_path, NOW.date())
    [m] = [m for m in built["all"] if m["date"] == "2026-10-13" and "Town" in m["body"]]
    assert m["body"] == "Town Meeting"
    assert {x["id"] for x in m["listings"]} == {"6309", "agendacenter-4400"}


def test_a_town_meeting_recorded_as_a_board_named_town_joins_town_meetings_meeting(malden, tmp_path):
    """A listing recorded before the parser kept Town Meeting's "Meeting" was filed under a board "Town", a meeting
    of its own. The next run names it again from its title: it joins the Agenda Center's Town Meeting meeting that
    day, and its page leads there."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01"}
    agendas = AGENDA_PAGE.replace('category-panel-2">Board of Appeal</h2>', 'category-panel-2">Town Meeting</h2>')
    agendas = agendas.replace("09162026-4400", "11162026-4400")
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({"7001": {
        "id": "7001", "slug": "2026-11-16-town", "date": "2026-11-16", "start_time": "19:00", "body": "Town",
        "title": "Special Town Meeting", "status": "scheduled", "special": True, "source_url": f"{BASE}/Calendar.aspx?EID=7001",
        "first_seen": "2026-09-20T07:00:00-04:00", "last_seen": "2026-09-30T07:00:00-04:00", "listed": True}}))
    identity.update(tmp_path, load_store(tmp_path), "Malden")
    assert list(identity.load(tmp_path)["meetings"]) == ["2026-11-16-town"]

    status = fetch_meetings.run(malden, FakeMalden(agendas), tmp_path, now=NOW)
    assert load_store(tmp_path)["7001"]["body"] == "Town Meeting" and status["renamed"] == 1
    built = build_site.load_meetings(tmp_path, NOW.date())
    [m] = [m for m in built["all"] if m["date"] == "2026-11-16"]
    assert m["body"] == "Town Meeting"
    assert {x["id"] for x in m["listings"]} == {"7001", "agendacenter-4400"}
    assert "town" not in {b["slug"] for b in built["boards"]}


def test_a_calendar_entry_linking_another_boards_agenda_keeps_its_name(malden, tmp_path):
    """The Housing Authority's entry of October 13 links the climate commission's agenda of that day (a
    clerk's slip): the names share no word but kinds of body, so they stay two meetings."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    agendas = AGENDA_PAGE.replace("09092026-4408", "10132026-4408")
    page = download_agenda("/AgendaCenter/Commission-on-Climate-Action-and-Sustain-59/#_10132026-4408")
    status = fetch_meetings.run(malden, FakeMalden(agendas, event_pages={"6309": page}), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert store["6309"]["agenda_listing"] == "agendacenter-4408"
    assert store["6309"]["body"] == "Malden Housing Authority"
    assert status["renamed"] == 0


def past_listing(eid, day, body, title):
    return {"id": eid, "slug": f"{day}-{eid}", "date": day, "body": body, "title": title,
            "source_url": f"{BASE}/Calendar.aspx?EID={eid}", "start_time": "17:30", "status": "scheduled",
            "first_seen": "2026-08-01T07:00:00-04:00", "last_seen": f"{day}T07:00:00-04:00", "listed": True}


class GonePages(FakeMalden):
    """Malden's site, with some event pages gone (404)."""

    def __init__(self, *args, gone=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.gone = set(gone)

    def get(self, url):
        if "Calendar.aspx?EID=" in url and url.rsplit("=", 1)[1] in self.gone:
            self.urls.append(url)
            raise FetchError(f"{url}: HTTP 404", 404)
        return super().get(url)


def test_a_past_listings_page_is_read_once_for_the_agenda_it_links(malden, tmp_path):
    """The calendar no longer lists September's meetings, so their pages weren't read for the agenda they
    link. Within fetch_meetings.PAST_LINK_DAYS they are, once each: the climate commission's of September 9
    is put together with its Agenda Center listing; a page that's gone isn't asked for again; one older than
    the window isn't read."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-06-01", "committees": COMMITTEES}
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({
        "6200": past_listing("6200", "2026-09-09", "Climate Action & Sustainability Commission", CLIMATE.replace("&amp;", "&")),
        "6201": past_listing("6201", "2026-09-10", "Ward 4 Meeting", "Ward 4 Meeting"),
        "6100": past_listing("6100", "2026-06-10", "Ward 4 Meeting", "Ward 4 Meeting"),
    }))
    page = download_agenda("/AgendaCenter/Commission-on-Climate-Action-and-Sustain-59/#_09092026-4408")
    client = GonePages(AGENDA_PAGE, event_pages={"6200": page}, gone={"6201"})
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert {"6200", "6201"} <= set(read_pages(client)) and "6100" not in read_pages(client)
    store = load_store(tmp_path)
    assert store["6200"]["agenda_listing"] == "agendacenter-4408"
    assert store["6200"]["body"] == "Commission on Climate Action and Sustainability"
    assert "agenda_link_checked" in store["6201"] and "agenda_listing" not in store["6201"]
    assert any("HTTP 404" in e for e in status["errors"])
    # Read once: the next run reads neither page again.
    again = GonePages(AGENDA_PAGE, event_pages={"6200": page}, gone={"6201"})
    fetch_meetings.run(malden, again, tmp_path, now=NOW)
    assert not {"6200", "6201"} & set(read_pages(again))


def past_pages_run(malden, tmp_path, **limits):
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    malden["meetings"].update(limits)
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(
        {str(6100 + i): past_listing(str(6100 + i), f"2026-09-{i + 1:02d}", "Ward 4 Meeting", "Ward 4 Meeting")
         for i in range(5)}))
    client = FakeMalden(AGENDA_PAGE)
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    return read_pages(client), status


def test_past_pages_have_a_limit_of_their_own(malden, tmp_path):
    """Upcoming meetings' pages using up max_event_pages leave past listings' pages their own limit
    (max_past_pages), newest first: yesterday's (6392) and September 5's, and no more."""
    pages, status = past_pages_run(malden, tmp_path, max_event_pages=0, max_past_pages=2)
    assert sorted(pages) == ["6104", "6392"]
    assert (status["event_pages_checked"], status["past_pages_checked"]) == (0, 2)


def test_past_pages_dont_use_the_upcoming_pages(malden, tmp_path):
    """The upcoming meetings' pages (five) are all read beside the past ones, whatever the past ones number."""
    pages, status = past_pages_run(malden, tmp_path, max_event_pages=5)
    assert len(pages) == 5 + 6 and {"6392", "6100", "6104"} <= set(pages)
    assert (status["event_pages_checked"], status["past_pages_checked"]) == (5, 6)


def test_a_subcommittees_agenda_takes_the_calendars_name():
    """Beverly's calendar names the Airport Commission's subcommittee of October 13; its Agenda Center files
    the agenda under the commission, as "Airport Commission Subcommittee" (agendacenter.body_for). The
    calendar's listing links it: the agenda takes the calendar's name, which says which subcommittee."""
    sub = "Beverly Regional Airport Commission Subcommittee on Mission"
    store = {
        "3934": {"id": "3934", "date": "2026-10-13", "body": sub, "agenda_listing": "agendacenter-2943"},
        "agendacenter-2943": {"id": "agendacenter-2943", "source": "agendacenter", "date": "2026-10-13",
                              "body": "Airport Commission Subcommittee", "subcommittee_of": "Airport Commission"},
    }
    calendar = fetch_meetings.Calendar("city calendar", lambda *a: [], lambda m: m["id"].isdigit())
    assert fetch_meetings.rename(store, [calendar], {}, "Beverly", {}) == 1
    assert store["agendacenter-2943"]["body"] == store["3934"]["body"] == sub
    # Linked from two calendar listings, it keeps its own name, and they take it, as any other.
    store["agendacenter-2943"]["body"] = "Airport Commission Subcommittee"
    store["3935"] = {**store["3934"], "id": "3935", "body": "Beverly Regional Airport Commission Subcommittee on Access"}
    fetch_meetings.rename(store, [calendar], {}, "Beverly", {})
    assert store["agendacenter-2943"]["body"] == "Airport Commission Subcommittee"
    # A calendar name that names no subcommittee takes the Agenda Center's, as before.
    store = {
        "3943": {"id": "3943", "date": "2026-10-16", "body": "Beverly Retirement Board", "agenda_listing": "agendacenter-2955"},
        "agendacenter-2955": {"id": "agendacenter-2955", "source": "agendacenter", "date": "2026-10-16",
                              "body": "Contributory Retirement Board", "subcommittee_of": None},
    }
    fetch_meetings.rename(store, [calendar], {}, "Beverly", {})
    assert store["3943"]["body"] == "Contributory Retirement Board"


def test_past_links_reach_back_as_far_as_the_report_of_meetings_listed_twice():
    from pipeline import document_gaps
    assert fetch_meetings.PAST_LINK_DAYS == document_gaps.WINDOW_DAYS


def test_a_listing_no_longer_listed_is_named_as_a_new_one_would_be(malden, tmp_path):
    """A calendar lists only its upcoming meetings, so September's entries aren't read again. An alias
    added since, or a title the parser now reads differently ("City Council - Ordinance Committee" is
    the committee's, since engine v1.80.0), renames them all the same."""
    stored = {
        "6200": {"id": "6200", "slug": "2026-09-09-climate-action-and-sustainability-commission",
                 "date": "2026-09-09", "body": "Climate Action & Sustainability Commission", "title": CLIMATE.replace("&amp;", "&"),
                 "source_url": f"{BASE}/Calendar.aspx?EID=6200", "start_time": "17:30", "status": "scheduled",
                 "first_seen": "2026-09-01T07:00:00-04:00", "last_seen": "2026-09-09T07:00:00-04:00", "listed": True},
        "6201": {"id": "6201", "slug": "2026-09-15-city-council", "date": "2026-09-15", "body": "City Council",
                 "title": "City Council - Ordinance Committee", "source_url": f"{BASE}/Calendar.aspx?EID=6201",
                 "start_time": "18:00", "status": "scheduled", "first_seen": "2026-09-01T07:00:00-04:00",
                 "last_seen": "2026-09-15T07:00:00-04:00", "listed": True},
    }
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(stored))
    malden["meetings"]["aliases"]["Climate Action & Sustainability Commission"] = "Commission on Climate Action and Sustainability"
    status = fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert store["6200"]["body"] == "Commission on Climate Action and Sustainability"
    assert store["6201"]["body"] == "City Council Ordinance Committee"
    assert "history" not in store["6200"] and "history" not in store["6201"]
    assert status["renamed"] == 2
    # Named as they are now, they aren't renamed again.
    assert fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)["renamed"] == 0


@pytest.mark.parametrize("href, number", [
    ("/AgendaCenter/Commission-on-Climate-Action-and-Sustain-59/#_10132026-4408", "4408"),
    ("/AgendaCenter/ViewFile/Agenda/_10132026-4408", "4408"),
    ("/Archive.aspx?ADID=20124", None),
])
def test_an_event_pages_agenda_link_names_its_agenda_center_listing(href, number):
    assert civicplus.parse_event_page(download_agenda(href), BASE).get("agenda_center_id") == number


def test_calendar_and_agenda_center_are_one_meeting(malden, tmp_path):
    """Malden's City Council meeting of October 6 is on the calendar, at 7 PM, and its agenda
    in the Agenda Center (here, the saved September 22 agenda moved to October 6)."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    page = AGENDA_PAGE.replace("09222026-4441", "10062026-4441")
    fetch_meetings.run(malden, FakeMalden(page), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert store["6395"]["date"] == store["agendacenter-4441"]["date"] == "2026-10-06"

    built = build_site.load_meetings(tmp_path, NOW.date())
    council = [m for m in built["all"] if m["date"] == "2026-10-06" and m["body"] == "City Council"]
    assert len(council) == 1
    m = council[0]
    assert (m["start_time"], m["location_name"]) == ("19:00", "Herbert L. Jackson Council Chamber Room 106")
    assert m["agenda"]["source_url"] == f"{BASE}/AgendaCenter/ViewFile/Agenda/_10062026-4441"
    assert m["same_as"] == "one_time"
    assert {x["source"] for x in m["listings"]} == {"calendar", "agendacenter"}
    # The time comes from the calendar, so a missing one is "not listed on the city calendar".
    assert m["source"] == "calendar"


# ---- A calendar listing titled by its subject -----------------------------------

HEARING = "FY27 Residential Factor Public Hearing"


def listing(id, title, day="2026-11-10", time="19:00", **fields):
    """A CivicPlus calendar listing of Malden's, as recorded."""
    return {"id": id, "slug": f"{day}-{meeting_store.slugify(civicplus.parse_title(title)['body'])}", "date": day,
            "start_time": time, "title": title, "body": civicplus.parse_title(title)["body"], "status": "scheduled",
            "source_url": f"{BASE}/Calendar.aspx?EID={id}", "first_seen": "2026-11-03T04:15:02-05:00",
            "last_seen": "2026-11-10T04:15:02-05:00", "listed": True, **fields}


def test_a_hearing_listed_by_its_subject_is_the_council_meeting_it_shares_its_time_with(malden, tmp_path):
    """Malden's calendar listed the City Council's tax classification hearing as "FY27 Residential Factor Public
    Hearing" (6446, 7 PM, November 10), a week before the council's own 7 PM meeting (6453): it was recorded under a
    board "FY27 Residential Factor", a meeting of its own. Its title names no board, and it's at the council's
    meeting: it's the council's, and the two are one meeting. The meeting keeps the address it was given when
    first identified (pipeline/identity.py)."""
    (tmp_path / "meetings").mkdir()
    save = lambda store: (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    save({"6446": listing("6446", HEARING)})
    fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    assert load_store(tmp_path)["6446"]["body"] == "FY27 Residential Factor"

    store = load_store(tmp_path)
    store["6453"] = listing("6453", "City Council Meeting (Revised)", first_seen="2026-11-06T04:24:34-05:00")
    save(store)
    status = fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert store["6446"]["body"] == "City Council"
    assert status["renamed"] == 1
    assert status["filed_with_meeting"] == {
        "count": 1, "listings": ["6446 (2026-11-10 19:00): FY27 Residential Factor -> City Council"]}
    built = build_site.load_meetings(tmp_path, NOW.date())
    [m] = [m for m in built["all"] if m["date"] == "2026-11-10"]
    assert (m["slug"], m["body"], m["start_time"]) == ("2026-11-10-fy27-residential-factor", "City Council", "19:00")
    assert {x["id"] for x in m["listings"]} == {"6446", "6453"}
    assert "fy27-residential-factor" not in {b["slug"] for b in built["boards"]}

    # Named from its title again on the next run, it's filed there again, and not counted as renamed.
    again = fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    assert again["renamed"] == 0 and again["filed_with_meeting"]["count"] == 1
    assert load_store(tmp_path)["6446"]["body"] == "City Council"


def test_a_hearing_listed_the_same_run_as_the_council_meeting_is_that_meeting(malden, tmp_path):
    """Both on the calendar this run, as every listing is when first read: the hearing at the council's 7 PM
    meeting of October 6 is filed with it, and stays there run after run without being counted as renamed."""
    calendar = LIST_PAGE.replace("<span>Rules & Ordinance Committee Meeting</span></a>", f"<span>{HEARING}</span></a>", 1)
    calendar = calendar.replace("October&nbsp;6,&nbsp;2026,&nbsp;6:15 PM&thinsp;-&thinsp;7:00 PM",
                                "October&nbsp;6,&nbsp;2026,&nbsp;7:00 PM", 1)
    status = fetch_meetings.run(malden, FakeMalden(list_page=calendar), tmp_path, now=NOW)
    assert load_store(tmp_path)["6394"]["body"] == "City Council"
    assert status["filed_with_meeting"]["listings"] == ["6394 (2026-10-06 19:00): FY27 Residential Factor -> City Council"]
    built = build_site.load_meetings(tmp_path, NOW.date())
    [m] = [m for m in built["all"] if m["date"] == "2026-10-06" and m["start_time"] == "19:00"]
    assert (m["body"], {x["id"] for x in m["listings"]}) == ("City Council", {"6394", "6395"})
    again = fetch_meetings.run(malden, FakeMalden(list_page=calendar), tmp_path, now=NOW)
    assert again["renamed"] == 0 and load_store(tmp_path)["6394"]["body"] == "City Council"


def subject_calendar(malden):
    return fetch_meetings.civicplus_list_calendar(malden)


def renamed_bodies(malden, *records):
    store = {m["id"]: m for m in records}
    filed = []
    fetch_meetings.rename(store, [subject_calendar(malden)], {}, "Malden", {}, filed=filed)
    return {i: m["body"] for i, m in store.items()}, filed


def test_a_subject_listed_on_two_dates_is_each_dates_meeting(malden):
    """Malden listed the hearing on October 27 too, also at the council's 7 PM meeting."""
    bodies, filed = renamed_bodies(malden, listing("6419", HEARING, "2026-10-27"), listing("6437", "City Council Meeting", "2026-10-27"),
                                   listing("6446", HEARING), listing("6453", "City Council Meeting (Revised)"))
    assert bodies == {"6419": "City Council", "6437": "City Council", "6446": "City Council", "6453": "City Council"}
    assert len(filed) == 2


def test_a_subject_listing_stays_filed_when_the_boards_listing_is_removed(malden):
    """A council listing the calendar no longer shows still says when the council met."""
    bodies, _ = renamed_bodies(malden, listing("6446", HEARING), listing("6453", "City Council Meeting", listed=False))
    assert bodies["6446"] == "City Council"


def test_an_alias_keeps_a_boards_name(malden):
    """A board whose name has no word for a body, at the council's time: an alias giving it one keeps it apart."""
    malden["meetings"]["aliases"] = {"Youth Advisory": "Youth Advisory Council"}
    store = {m["id"]: m for m in (listing("6446", "Youth Advisory Public Hearing"), listing("6453", "City Council Meeting"))}
    fetch_meetings.rename(store, [subject_calendar(malden)], malden["meetings"]["aliases"], "Malden", {})
    assert store["6446"]["body"] == "Youth Advisory Council"


@pytest.mark.parametrize("others, why", [
    # Two boards meet then: which one's it is isn't known.
    ([listing("6453", "City Council Meeting"), listing("6460", "School Committee Meeting")], "two boards"),
    # A date it's listed on has no other board's meeting at its time.
    ([listing("6453", "City Council Meeting"), listing("6419", HEARING, "2026-10-27")], "alone on a date"),
    # Another source lists a board by that name: it's a board.
    ([listing("6453", "City Council Meeting"),
      {"id": "agendacenter-1", "source": "agendacenter", "date": "2026-10-01", "start_time": None,
       "body": "FY27 Residential Factor", "title": "FY27 Residential Factor Meeting"}], "listed elsewhere"),
])
def test_a_subject_listing_stays_where_its_board_isnt_known(malden, others, why):
    bodies, filed = renamed_bodies(malden, listing("6446", HEARING), *others)
    assert bodies["6446"] == "FY27 Residential Factor", why
    assert filed == []


@pytest.mark.parametrize("title", [
    # A word naming a body: a board new to the town, meeting when the council does.
    "Affordable Housing Trust Meeting",
    "Special Town Meeting",
    # A board the town has recorded, named with a subject.
    "Mystic Valley Regional Charter School Budget Hearing",
    # A word for a body, misspelled (Malden's calendar, 2026-06-16, at the Board of Registrars' 5 PM meeting).
    "Malden Traffic Commision",
    # A name that doesn't say it's a hearing or a session held within a meeting may be a board's.
    "Youth Advisory",
])
def test_a_listing_whose_title_names_a_board_keeps_it(malden, title):
    charter = {"id": "agendacenter-2", "source": "agendacenter", "date": "2026-10-01", "start_time": None,
               "body": "Mystic Valley Regional Charter School", "title": "Mystic Valley Regional Charter School Meeting"}
    bodies, filed = renamed_bodies(malden, listing("6446", title), listing("6453", "City Council Meeting"), charter)
    assert bodies["6446"] == civicplus.parse_title(title)["body"]
    assert filed == []


def test_the_status_names_a_board_seen_once_beside_another_boards_meeting(malden, tmp_path):
    """One left where it is (its title names a board) is in the run's status, to be looked at."""
    (tmp_path / "meetings").mkdir()
    store = {"6446": listing("6446", "Affordable Housing Trust Meeting", "2026-11-17"),
             "6453": listing("6453", "City Council Meeting", "2026-11-17"),
             "6454": listing("6454", "City Council Meeting", "2026-11-24"),
             # Too long ago to report.
             "5000": listing("5000", "Ad Hoc Review Panel", "2026-06-02"),
             "5001": listing("5001", "City Council Meeting", "2026-06-02")}
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    status = fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    assert status["seen_once_beside_another"] == [{"id": "6446", "date": "2026-11-17", "start_time": "19:00",
                                                   "board": "Affordable Housing Trust", "beside": ["City Council"]}]
    assert status["filed_with_meeting"] == {"count": 0, "listings": []}


# ---- The rule -----------------------------------------------------------------

def record(id, body="Planning Board", date="2026-10-06", time=None, **fields):
    return {"id": id, "slug": f"{date}-{id}", "date": date, "body": body, "start_time": time, "first_seen": "2026-10-01T07:00:00",
            "title": f"{body} Meeting", "status": "scheduled", **fields}


def ids(store, ledger=None):
    """The records of each meeting listed more than once."""
    return sorted([m["id"] for m in g["records"]] for g in identity.meetings(store, ledger) if len(g["records"]) > 1)


def store_of(*records):
    return {m["id"]: m for m in records}


def test_same_board_day_and_time_is_one_meeting():
    store = store_of(record("1", time="19:00", source="calendar"), record("2", time="19:00", source="civicclerk", special=True))
    assert ids(store) == [["1", "2"]]


def test_different_times_are_two_meetings_and_an_untimed_listing_stays_apart():
    store = store_of(record("1", time="18:00"), record("2", time="19:00"), record("agendacenter-5", source="agendacenter"))
    assert ids(store) == []


def test_an_untimed_listing_goes_with_the_one_timed_meeting():
    store = store_of(record("1", time="19:00"), record("agendacenter-5", source="agendacenter"),
                     record("agendacenter-6", source="agendacenter", posted_title="Planning Board Agenda - REVISED"))
    assert ids(store) == [["1", "agendacenter-5", "agendacenter-6"]]


@pytest.mark.parametrize("other", [
    "Council on Aging Grant Committee Meeting Agenda (PDF)",
    "Mission Statement Subcommittee of the Council on Aging Meeting Agenda (PDF)",
    "Council on Aging Special Meeting",
    "Council on Aging Public Hearing",
])
def test_a_committee_posted_under_its_board_is_its_own_meeting(other):
    """An Agenda Center lists a board's committees under the board: Beverly's Council on Aging
    posts its Board of Directors' and its Grant Committee's agendas for one day."""
    store = store_of(record("agendacenter-1", "Council on Aging", posted_title="Council on Aging Board of Directors Meeting Agenda (PDF)"),
                     record("agendacenter-2", "Council on Aging", posted_title=other))
    assert ids(store) == []


def test_the_same_agenda_posted_twice_is_one_meeting():
    """Malden's Housing Authority posts each agenda twice, under two titles."""
    store = store_of(record("agendacenter-4422", "Malden Housing Authority", posted_title="Board of Commissioners Meeting"),
                     record("agendacenter-4437", "Malden Housing Authority", posted_title="Malden Housing Authority Meeting"))
    assert ids(store) == [["agendacenter-4422", "agendacenter-4437"]]


def test_board_names_match_whatever_their_case():
    store = store_of(record("1", "CITY COUNCIL", time="19:00"), record("agendacenter-2", "City Council", source="agendacenter"))
    assert ids(store) == [["1", "agendacenter-2"]]


def test_a_variant_is_its_own_meeting():
    store = store_of(record("drive-1", "School Committee", source="drive", variant=""),
                     record("drive-2", "School Committee", source="drive", variant="Governance Workshop"))
    assert ids(store) == []


def test_the_first_recorded_keeps_its_page():
    early = record("agendacenter-9", source="agendacenter", first_seen="2026-09-01T07:00:00")
    store = store_of(record("1", time="19:00"), early)
    combined, moved = listings.combined(store)
    assert list(combined) == ["agendacenter-9"] and moved == {"1": "agendacenter-9"}
    assert combined["agendacenter-9"]["slug"] == early["slug"]
    assert combined["agendacenter-9"]["start_time"] == "19:00"


def test_a_new_agenda_after_a_cancellation_notice_is_a_meeting_back_on():
    """Lawrence posted 'BUDGET AND FINANCE COMMITTEE - CANCELLED' (1922), then a revised agenda (1925)."""
    store = store_of(record("agendacenter-1922", source="agendacenter", status="cancelled"),
                     record("agendacenter-1925", source="agendacenter"))
    assert listings.combined(store)[0]["agendacenter-1922"]["status"] == "scheduled"
    store = store_of(record("agendacenter-1922", source="agendacenter"),
                     record("agendacenter-1925", source="agendacenter", status="cancelled"))
    assert listings.combined(store)[0]["agendacenter-1922"]["status"] == "cancelled"


def test_a_cancellation_in_one_place_stands():
    """A city that cancels a meeting on its calendar can leave its agenda as it was."""
    store = store_of(record("1", time="19:00", status="cancelled"), record("agendacenter-2", source="agendacenter"))
    assert listings.combined(store)[0]["1"]["status"] == "cancelled"


def test_documents_and_history_from_every_listing():
    doc = lambda sha, at: {"sha256": sha, "fetched_at": at, "file": f"{sha}.pdf", "bytes": 1}
    calendar = record("1", time="19:00", history=[{"at": "2026-10-03T07:00:00", "field": "start_time", "old": "18:00", "new": "19:00"}])
    first = record("agendacenter-2", source="agendacenter", agendas=[doc("a", "2026-10-01T07:00:00")])
    second = record("agendacenter-3", source="agendacenter", agendas=[doc("b", "2026-10-02T07:00:00"), doc("a", "2026-10-01T07:00:00")])
    m = listings.combined(store_of(calendar, first, second), lambda r: r.get("source", "calendar"))[0]["1"]
    assert [d["sha256"] for d in m["agendas"]] == ["a", "b"]
    assert [(h["field"], h["listing"]) for h in m["history"]] == [("start_time", "calendar")]
    assert [x["id"] for x in m["listings"]] == ["1", "agendacenter-2", "agendacenter-3"]


def test_the_same_meeting_whatever_order_the_store_has_its_records_in():
    """Two timed listings of one kind each, and an untimed listing of the second's kind: it joins them,
    since one of the meeting's listings is of its kind, whichever was recorded first and whatever the
    store's order."""
    records = [record("1", time="19:00"), record("civicclerk-2", time="19:00", source="civicclerk", special=True),
               record("agendacenter-5", source="agendacenter", special=True, agenda_url="https://city.example/a5")]
    results = set()
    for order in itertools.permutations(records):
        store = store_of(*copy.deepcopy(order))
        combined, moved = listings.combined(store)
        results.add(json.dumps([sorted(combined.items()), sorted(moved.items())], sort_keys=True))
    assert len(results) == 1
    assert ids(store_of(*records)) == [["1", "agendacenter-5", "civicclerk-2"]]


def test_links_the_sources_disagree_on_follow_the_listing_order():
    """A district's calendar feed (ical-3) and its Finalsite page (finalsite-1) both link documents for one
    meeting: the board's own posting is linked, and the page lists the feed's listing first. Ids from
    different sources aren't compared (by id, ical-3 would be the newer)."""
    feed = record("ical-3", "Board of Education", time="19:00", source="ical", documents_url="https://schools.example/feed")
    site = record("finalsite-1", "Board of Education", time="19:00", source="finalsite", documents_url="https://schools.example/docs")
    for store in (store_of(feed, site), store_of(site, feed)):
        m = next(iter(listings.combined(copy.deepcopy(store))[0].values()))
        assert m["documents_url"] == "https://schools.example/docs"
        assert [x["id"] for x in m["listings"]] == ["ical-3", "finalsite-1"]


def test_removed_only_when_every_listing_is():
    store = store_of(record("1", time="19:00", listed=False), record("agendacenter-2", source="agendacenter"))
    assert listings.combined(store)[0]["1"]["listed"] is True
    store["agendacenter-2"]["listed"] = False
    assert listings.combined(store)[0]["1"]["listed"] is False


def test_counted_and_summarized_once(tmp_path):
    doc = {"sha256": "a" * 64, "fetched_at": "2026-10-01T07:00:00", "file": "a.pdf", "bytes": 1}
    store = store_of(record("1", time="19:00"), record("agendacenter-2", source="agendacenter", agendas=[doc]),
                     record("agendacenter-3", source="agendacenter", agendas=[{**doc, "sha256": "b" * 64}]))
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    assert network.activity(tmp_path, today=date(2026, 10, 1))["meetings_by_date"] == {"2026-10-06": 1}
    pending = summarize.pending_documents(tmp_path, "2026-10-01", "a-model")
    assert [d["sha256"] for _, _, d in pending] == ["b" * 64]


def save_store(data_dir, store):
    (data_dir / "meetings").mkdir()
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))


def test_an_agenda_posted_again_as_the_minutes_is_the_agenda(tmp_path):
    """Lowell's Agenda Center gave its Board of Parks agenda of 2026-10-28 as the meeting's minutes too: the
    meeting has no minutes yet, and the file is summarized once, as its agenda. Its real minutes come in as
    any do."""
    doc = lambda sha: {"sha256": sha * 64, "fetched_at": "2026-10-29T07:00:00", "file": f"{sha}.pdf", "bytes": 1}
    store = store_of(record("agendacenter-4077", source="agendacenter", date="2026-10-28",
                            agendas=[doc("a")], minutes=[doc("a")]))
    assert listings.combined(store)[0]["agendacenter-4077"]["minutes"] == []
    save_store(tmp_path, store)
    assert [(k, d["sha256"]) for k, _, d in summarize.pending_documents(tmp_path, "2026-11-06", "a-model")] == [("agenda", "a" * 64)]

    store["agendacenter-4077"]["minutes"].append(doc("b"))
    assert [d["sha256"] for d in listings.combined(store)[0]["agendacenter-4077"]["minutes"]] == ["b" * 64]


@pytest.mark.parametrize("name, held, kept", [
    ("10-9-24 Minutes - Reg. meeting.pdf", "2026-10-28", False),                 # Waltham's Budget Workshop
    ("Regular Planning Board Meeting January 13 2025", "2026-01-13", True),      # a year mistyped: Beverly's
    ("Regular Planning Board Meeting January 13 2025", "2026-10-28", False),
    ("Minutes 10-28-26.pdf", "2026-10-28", True),
    ("Board of Commissioners Meeting Recalled from 10-8-26", "2026-10-28", True),  # weeks off: kept
    ("Approved minutes.pdf", "2026-10-28", True),                                # no date: kept
])
def test_minutes_whose_own_name_dates_them_to_another_meeting_are_not_its_minutes(name, held, kept):
    doc = {"sha256": "m" * 64, "fetched_at": "2026-10-29T07:00:00", "file": "m.pdf", "bytes": 1, "original_filename": name}
    agenda = {**doc, "sha256": "a" * 64, "original_filename": "Budget Workshop.pdf"}
    store = store_of(record("page-1", "School Committee", date=held, source="page", agendas=[agenda], minutes=[doc]))
    assert bool(listings.combined(store)[0]["page-1"]["minutes"]) is kept
    # A meeting known only from its minutes keeps them, whatever their name says.
    del store["page-1"]["agendas"]
    assert listings.combined(store)[0]["page-1"]["minutes"] == [doc]


def test_a_minutes_title_dates_them_when_their_file_has_no_name():
    doc = {"sha256": "m" * 64, "fetched_at": "2026-01-14T07:00:00", "file": "m.pdf", "bytes": 1,
           "title": "Board of Assessors Regular Meeting 01/13/2025"}
    agenda = {**doc, "sha256": "a" * 64, "title": "Board of Assessors agenda"}
    store = store_of(record("agendacenter-1", "Board of Assessors", date="2026-01-13", agendas=[agenda], minutes=[doc]))
    assert listings.combined(store)[0]["agendacenter-1"]["minutes"] == [doc]
    store["agendacenter-1"]["minutes"][0] = {**doc, "title": "Board of Assessors Regular Meeting 06/02/2025"}
    assert listings.combined(store)[0]["agendacenter-1"]["minutes"] == []


def test_a_file_one_meeting_has_as_its_agenda_and_another_as_its_minutes_is_summarized_once(tmp_path):
    """A summary is saved by its file's hash: made as an agenda and as minutes, each would replace the other
    every run. It's made as the agenda."""
    doc = {"sha256": "a" * 64, "fetched_at": "2026-10-29T07:00:00", "file": "a.pdf", "bytes": 1}
    save_store(tmp_path, store_of(record("1", date="2026-10-28", minutes=[doc]),
                                  record("2", body="Conservation Commission", date="2026-11-04", agendas=[doc])))
    assert [(k, m["id"]) for k, m, _ in summarize.pending_documents(tmp_path, "2026-11-06", "a-model")] == [("agenda", "2")]


@pytest.mark.parametrize("name, expected", [
    ("Open Space and Recreation Committee", "Open Space & Recreation Committee"),
    ("Malden Cultural Council", "Cultural Council"),
    ("Malden Housing Authority", "Malden Housing Authority"),     # its own name
    ("Board of Health", "Board of Health"),                       # not recorded yet
    ("Board of Assessor", "Board of Assessors"),
    ("City Council Finance Sub Committee", "City Council Finance Subcommittee"),
])
def test_a_board_keeps_the_name_first_recorded(name, expected):
    known = identity.known_boards(store_of(*(record(str(n), b) for n, b in enumerate((
        "Open Space & Recreation Committee", "Cultural Council", "Malden Housing Authority", "Board of Assessors",
        "City Council Finance Subcommittee")))), "Malden")
    assert fetch_meetings.known_body(name, known, "Malden") == expected


def test_a_meeting_posted_three_times_has_two_moved_pages(malden, tmp_path):
    """Each earlier listing's page, published before identities were kept, says where the meeting is now,
    under a title of its own, and the Worker answers its address with a redirect (redirects.json)."""
    from conftest import BUILT_AT
    from test_site import parse
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    page = AGENDA_PAGE.replace("09222026-4441", "10062026-4441").replace("09222026-4442", "10062026-4442")
    page = page.replace("Finance Committee Agenda - September 22, 2026", "City Council Agenda - REVISED")
    fetch_meetings.run(malden, FakeMalden(page), tmp_path, now=NOW)
    # A town whose listings' own pages were published before identities were kept.
    (tmp_path / "meetings" / identity.LEDGER).unlink()
    malden["sections"] = [s for s in malden["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "summaries"):
        malden.pop(table, None)
    out = tmp_path / "site"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: malden)
        build_site.build("malden", out, data_dir=tmp_path, now=BUILT_AT)
    council = next(m for m in build_site.load_meetings(tmp_path, NOW.date())["all"]
                   if m["date"] == "2026-10-06" and m["body"] == "City Council")
    assert len(council["also_urls"]) == 2
    titles = [parse(out / u.strip("/") / "index.html").title for u in council["also_urls"]]
    assert len(set(titles)) == 2 and all("moved (listing" in t for t in titles)
    moved = (out / council["also_urls"][0].strip("/") / "index.html").read_text()
    assert f'url={council["url"]}' in moved and 'name="robots" content="noindex"' in moved
    # A moved page sends the reader on at once, so the browser checks leave it out (site_checks/pages.py);
    # the page it points to stays in.
    from site_checks.pages import redirects
    assert redirects(moved)
    assert not redirects((out / council["url"].strip("/") / "index.html").read_text())
    sitemap = (out / "sitemap.xml").read_text()
    assert council["url"] in sitemap and council["also_urls"][0] not in sitemap
    moves = json.loads((out / build_site.REDIRECTS_FILE).read_text())
    for also in council["also_urls"]:
        assert moves[also] == council["url"]


def test_identities_are_kept_and_every_address_a_meeting_had_still_leads_to_it(malden, tmp_path):
    """A run keeps which meeting each listing is (data/meetings/identities.json). An address a meeting
    had before (a listing's own page, published before identities were kept) sends readers to the
    meeting's page; a listing without a time that could be either of a board's two meetings that day
    is shown on its own, and says so."""
    from conftest import BUILT_AT
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    page = AGENDA_PAGE.replace("09222026-4441", "10062026-4441")
    fetch_meetings.run(malden, FakeMalden(page), tmp_path, now=NOW)
    ledger = identity.load(tmp_path)
    council = next(mid for mid, e in ledger["meetings"].items() if "6395" in e["listings"])
    assert "agendacenter-4441" in ledger["meetings"][council]["listings"]
    ledger["meetings"][council]["addresses"] = ["2026-10-06-city-council-as-first-posted"]
    identity.save(tmp_path, ledger)
    store = load_store(tmp_path)
    seen = "2026-10-02T07:00:00-04:00"
    for id, time, title, source in (("9001", "17:00", "Planning Board Meeting", "calendar"), ("9002", "19:00", "Planning Board Meeting", "calendar"),
                                    ("agendacenter-9003", None, "Planning Board Agenda", "agendacenter")):
        store[id] = {"id": id, "slug": f"2026-10-20-planning-board-{id}", "date": "2026-10-20", "body": "Planning Board",
                     "start_time": time, "title": title, "source": source, "status": "scheduled", "listed": True,
                     "first_seen": seen, "last_seen": seen, "source_url": f"{BASE}/{id}"}
    meeting_store.save_store(tmp_path, store, malden)
    kept = identity.load(tmp_path)["meetings"]
    assert kept["2026-10-20-planning-board-2"] == {"date": "2026-10-20", "board": "planning board",
                                                   "listings": ["agendacenter-9003"], "unplaced": True}
    assert kept["2026-10-20-planning-board"]["listings"] == ["9001"] and kept["2026-10-20-planning-board-1900"]["listings"] == ["9002"]

    malden["sections"] = [s for s in malden["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "summaries"):
        malden.pop(table, None)
    out = tmp_path / "site"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: malden)
        build_site.build("malden", out, data_dir=tmp_path, now=BUILT_AT)
    moved = (out / "meetings" / "2026-10-06-city-council-as-first-posted" / "index.html").read_text()
    assert f'url=/meetings/{council}/' in moved and 'name="robots" content="noindex"' in moved
    assert f'<link rel="canonical" href="https://{malden["site"]["domain"]}/meetings/{council}/">' in moved
    sitemap = (out / "sitemap.xml").read_text()
    assert f"/meetings/{council}/" in sitemap and "as-first-posted" not in sitemap
    alone = (out / "meetings" / "2026-10-20-planning-board-2" / "index.html").read_text()
    assert "the board has more than one meeting this day, so it can't be told which one this is" in alone
    assert "can't be told" not in (out / "meetings" / "2026-10-20-planning-board-1900" / "index.html").read_text()


def test_a_board_listed_under_two_names_has_one_page(malden, tmp_path):
    """A board one source names with the town's name in front is one board, under its name as first
    recorded, with one page; the page its other name had sends readers there."""
    from conftest import BUILT_AT
    malden["town"]["name"] = "Malden"
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    fetch_meetings.run(malden, FakeMalden(AGENDA_PAGE), tmp_path, now=NOW)
    store = load_store(tmp_path)
    for id, body, date_, seen in (("9101", "Tree Board", "2026-10-07", "2026-10-01T07:00:00-04:00"),
                                  ("agendacenter-9102", "Malden Tree Board", "2026-10-21", "2026-10-02T07:00:00-04:00")):
        store[id] = {"id": id, "slug": f"{date_}-{meeting_store.slugify(body)}", "date": date_, "body": body, "start_time": None,
                     "title": f"{body} Meeting", "source": "agendacenter" if "-" in id else "calendar", "status": "scheduled",
                     "listed": True, "first_seen": seen, "last_seen": seen, "source_url": f"{BASE}/{id}"}
    meeting_store.save_store(tmp_path, store, malden)
    built = build_site.load_meetings(tmp_path, NOW.date(), town="Malden")
    tree = [b for b in built["boards"] if "Tree Board" in b["name"]]
    assert [(b["name"], len(b["meetings"]), b["also_urls"]) for b in tree] == [
        ("Tree Board", 2, ["/meetings/boards/malden-tree-board/"])]
    # A later fetch stores the listing under the board's name as first recorded (fetch_meetings.known_body),
    # so "Malden Tree Board" is in no record any more: identities.json keeps the name, and its page.
    store = load_store(tmp_path)
    store["agendacenter-9102"]["body"] = "Tree Board"
    meeting_store.save_store(tmp_path, store, malden)
    built = build_site.load_meetings(tmp_path, NOW.date(), town="Malden")
    assert [(b["name"], b["also_urls"]) for b in built["boards"] if "Tree Board" in b["name"]] == [
        ("Tree Board", ["/meetings/boards/malden-tree-board/"])]

    malden["sections"] = [s for s in malden["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "summaries"):
        malden.pop(table, None)
    out = tmp_path / "site"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: malden)
        build_site.build("malden", out, data_dir=tmp_path, now=BUILT_AT)
    moved = (out / "meetings" / "boards" / "malden-tree-board" / "index.html").read_text()
    assert "url=/meetings/boards/tree-board/" in moved and "This board's page has moved" in moved
    assert json.loads((out / build_site.REDIRECTS_FILE).read_text())["/meetings/boards/malden-tree-board/"] == "/meetings/boards/tree-board/"
    assert "/meetings/boards/malden-tree-board/" not in (out / "sitemap.xml").read_text()


def test_a_name_two_boards_listings_use_is_one_boards_other_address(malden, tmp_path, monkeypatch, capsys):
    """Two boards whose meetings' listings both use a name that's no board's own: the name's address is one
    board's other address, not both boards' (so its moved page is written once), and the build's log says so."""
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}
    fetch_meetings.run(malden, FakeMalden(AGENDA_PAGE), tmp_path, now=NOW)
    read = build_site.listings.read

    def also_named(*args, **kwargs):
        store, moved = read(*args, **kwargs)
        for m in store.values():
            m["body_names"] = [*m.get("body_names", []), "Land Use Board"]
        return store, moved

    monkeypatch.setattr(build_site.listings, "read", also_named)
    boards = build_site.load_meetings(tmp_path, NOW.date(), town="Malden")["boards"]
    assert len(boards) > 1
    alsos = [u for b in boards for u in b["also_urls"]]
    assert alsos.count("/meetings/boards/land-use-board/") == 1 and len(alsos) == len(set(alsos))
    assert 'name a board "land-use-board"' in capsys.readouterr().out


@pytest.mark.parametrize("lang", ["en", "es"])
def test_moved_pages_of_two_meetings_on_one_day_have_titles_of_their_own(lang):
    """A board that meets twice in a day, each meeting with a moved page (an earlier listing's address):
    the moved pages' titles tell the meetings apart as the meetings' own pages do, by start time or by
    order, so a site's titles stay unique (site_checks: test_every_page_has_accessible_structure)."""
    from jinja2 import Environment, FileSystemLoader

    from pipeline import i18n
    e = Environment(loader=FileSystemLoader(str(build_site.SITE_DIR / "templates")), autoescape=True,
                    trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.i18n"])
    e.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True, pgettext=i18n.pgettext, npgettext=i18n.npgettext)
    e.policies["ext.i18n.trimmed"] = True
    e.filters.update(date=build_site.format_date, time=build_site.format_time)
    template = e.get_template("moved.html")

    def title(meeting, part=None):
        # The block alone: the template sets m from meeting at its top, which a block call skips.
        context = template.new_context({"meeting": meeting, "m": meeting, "part": part})
        return "".join(template.blocks["title"](context)).strip()

    base = {"body": "Council on Aging", "date": "2026-11-10", "same_day": True, "day_part": None}
    with i18n.use(lang):
        by_time = [title({**base, "start_time": "09:30"}), title({**base, "start_time": "14:00"})]
        by_order = [title({**base, "start_time": None, "day_part": _part}) for _part in ("1 of 2", "2 of 2")]
        alone = title({**base, "same_day": False, "start_time": "09:30"})
        listings = [title({**base, "start_time": "14:00"}, part=n) for n in (1, 2)]
        # A board's moved pages, where it had two other addresses.
        board = {"name": "Council on Aging"}
        boards = ["".join(template.blocks["title"](template.new_context({"board": board, "part": n}))).strip()
                  for n in (1, 2)]
    assert len(set(boards)) == 2 and all(b.startswith("Council on Aging") for b in boards)
    assert len(set(by_time)) == 2 and len(set(by_order)) == 2 and len(set(listings)) == 2
    assert ("2:00 PM" in by_time[1]) if lang == "en" else ("2:00" in by_time[1])
    assert "(2 of 2)" in by_order[1]
    # A board's only meeting that day keeps the plain title, with no time.
    assert "9:30" not in alone and alone.startswith("Council on Aging")


# ---- An agenda typed into the event's page ([meetings.civicplus] agenda_text) -------------------

def typed_agenda(*items: str) -> str:
    """An event page whose description is the meeting's agenda, as Needham's boards post theirs, with a div inside it."""
    lines = "".join(f"<p>{item}</p>" for item in items)
    return (f'<html><div itemprop="description" class="fr-view"><p>CITY COUNCIL</p><div><p>AGENDA</p></div>{lines}'
            "<p>POSTED 9/28/2026 @ 9:00AM</p></div><div>Other page parts</div></html>")


TYPED_PAGE = typed_agenda("1. Call to order", "2. Approval of the minutes of September 22, 2026",
                           "3. Public hearing: 10 Main Street site plan review")


def test_an_event_pages_description_is_read_as_lines():
    assert civicplus.description_lines(TYPED_PAGE) == [
        "CITY COUNCIL", "AGENDA", "1. Call to order", "2. Approval of the minutes of September 22, 2026",
        "3. Public hearing: 10 Main Street site plan review", "POSTED 9/28/2026 @ 9:00AM"]
    assert civicplus.description_lines("<html><div>No description</div></html>") == []


def test_an_agenda_typed_into_the_page_is_saved_when_the_town_reads_them(malden, tmp_path):
    malden["meetings"]["civicplus"]["agenda_text"] = True
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": TYPED_PAGE}), tmp_path, now=NOW)
    council = load_store(tmp_path)["6395"]
    (agenda,) = council["agendas"]
    assert agenda["from_page"] and agenda["converted_from"] == "html" and agenda["has_text"]
    assert agenda["source_url"] == f"{BASE}/Calendar.aspx?EID=6395" and agenda["id"].startswith("page-6395-")
    assert (tmp_path / "meetings" / "agendas" / agenda["file"]).exists()
    # The same text again isn't saved again; a changed agenda is a new version, in the meeting's history.
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": TYPED_PAGE}), tmp_path, now=NOW)
    assert len(load_store(tmp_path)["6395"]["agendas"]) == 1
    revised = typed_agenda("1. Call to order", "2. Approval of the minutes of September 22, 2026",
                           "3. Public hearing: 10 Main Street site plan review", "4. Fire station bond order")
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": revised}), tmp_path, now=NOW)
    council = load_store(tmp_path)["6395"]
    assert len(council["agendas"]) == 2 and council["history"][-1]["field"] == "agenda"


def test_a_typed_agenda_is_saved_only_where_the_town_reads_them_and_the_page_says_agenda(malden, tmp_path):
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": TYPED_PAGE}), tmp_path, now=NOW)
    assert not load_store(tmp_path)["6395"].get("agendas")
    malden["meetings"]["civicplus"]["agenda_text"] = True
    notice = TYPED_PAGE.replace("AGENDA", "NOTICE")
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": notice}), tmp_path, now=NOW)
    assert not load_store(tmp_path)["6395"].get("agendas")
    short = typed_agenda().replace("POSTED 9/28/2026 @ 9:00AM", "")
    assert not fetch_meetings.page_agenda(civicplus.description_lines(short))


def test_a_past_meetings_page_is_read_once_for_its_typed_agenda(malden, tmp_path):
    fetch_meetings.run(malden, FakeMalden(), tmp_path, now=NOW)
    malden["meetings"]["civicplus"]["agenda_text"] = True
    later = NOW.replace(day=30)
    meeting = load_store(tmp_path)["6395"]
    assert meeting["date"] < later.date().isoformat()
    client = FakeMalden(event_pages={"6395": TYPED_PAGE})
    fetch_meetings.run(malden, client, tmp_path, now=later)
    assert load_store(tmp_path)["6395"]["agendas"][0]["from_page"]
    again = FakeMalden(event_pages={"6395": TYPED_PAGE})
    fetch_meetings.run(malden, again, tmp_path, now=later)
    assert "6395" not in read_pages(again)


def test_an_agenda_file_takes_the_typed_agendas_place(malden, tmp_path):
    """Posted as a file later (an Archive Center's), the agenda is the meeting's latest, not a revision."""
    malden["meetings"]["civicplus"]["agenda_text"] = True
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": TYPED_PAGE}), tmp_path, now=NOW)
    store = load_store(tmp_path)
    council = store["6395"]
    from pipeline import fetch_minutes
    assert not fetch_minutes.posted_elsewhere(store, council["body"], council["date"], council["title"])
    fetch_meetings.fetch_agenda(FakeMalden(), council, {"agenda_id": "777", "agenda_url": f"{BASE}/AgendaCenter/ViewFile/777"},
                                fetch_meetings.open_documents(malden, tmp_path), NOW.isoformat())
    assert [a.get("from_page", False) for a in council["agendas"]] == [True, False]
    assert not any(h["field"] == "agenda" for h in council.get("history", []))
    # And the typed agenda isn't saved over the file afterwards.
    assert not fetch_meetings.save_page_agenda(council, civicplus.description_lines(TYPED_PAGE), council["source_url"],
                                               fetch_meetings.open_documents(malden, tmp_path), NOW.isoformat())


@pytest.mark.parametrize("lines, agenda", [
    (["The agenda will be posted 48 hours before the meeting.", "Join Zoom Meeting", "https://us06web.zoom.us/j/1",
      "Meeting ID: 880 4672 5264", "Passcode: 1234"], False),
    (["CANCELLED", "The Board's meeting of November 12 is cancelled.",
      "Items on the agenda will be taken up at the December 8 meeting.", "Board of Health", "Town Hall"], False),
    # Dates aren't phone numbers, and "Joint" or "Dialogue" isn't how to join.
    (["Agenda", "Approval of minutes of 10.14.2026 and of 2026-11-18", "Joint review with Select Board of the FY28 capital plan",
      "Dialogue with student representatives about the school year"], True),
    # A legal notice, however long.
    (["NOTICE OF PUBLIC HEARING"] + ["The Planning Board will hold a public hearing on the petition of 10 Main Street "
                                     "LLC for site plan approval under Section 7.4 of the Zoning By-Law"] * 6, False),
    # A meeting moved here from another day.
    (["POSTPONED from November 3", "Board of Health Agenda", "1. Call to order and roll call of members",
      "2. Approval of the minutes of October 20", "3. Discussion of the flu clinic schedule"], True),
    # A long agenda that never says so (Needham's Planning Board's).
    (["NEEDHAM PLANNING BOARD", "Tuesday, December 1, 2026 7:00 p.m."]
     + [f"{i}. Public hearing on the site plan for {i}0 Main Street, continued from the last meeting" for i in range(1, 9)],
     True),
])
def test_what_a_pages_description_must_be_to_be_an_agenda(lines, agenda):
    assert fetch_meetings.page_agenda(lines) is agenda


def test_a_file_on_another_listing_stays_the_meetings_agenda(malden, tmp_path):
    """Two listings of one meeting: a typed agenda saved later on one doesn't put the other's file in its past."""
    malden["meetings"]["civicplus"]["agenda_text"] = True
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": TYPED_PAGE}), tmp_path, now=NOW)
    store = load_store(tmp_path)
    council = store["6395"]
    file_agenda = {"id": "15668", "source_url": f"{BASE}/Archive.aspx?ADID=15668", "file": "15668.pdf", "sha256": "f",
                   "bytes": 1, "fetched_at": "2026-10-01T06:00:00-04:00"}
    store["archive-15668"] = {**council, "id": "archive-15668", "source": "archive", "slug": council["slug"] + "-2",
                              "agendas": [file_agenda]}
    combined = listings.combine([council, store["archive-15668"]], "same_time")
    assert [a["id"] for a in combined["agendas"]][-1] == "15668"


def test_a_typed_agenda_put_back_as_it_was_is_the_latest_again(malden, tmp_path):
    malden["meetings"]["civicplus"]["agenda_text"] = True
    revised = TYPED_PAGE.replace("3. Public hearing", "3. Continued public hearing")
    for page in (TYPED_PAGE, revised, TYPED_PAGE):
        fetch_meetings.run(malden, FakeMalden(event_pages={"6395": page}), tmp_path, now=NOW)
    agendas = load_store(tmp_path)["6395"]["agendas"]
    assert len(agendas) == 2 and len({a["id"] for a in agendas}) == 2
    assert agendas[-1]["sha256"] != agendas[0]["sha256"] or agendas[-1]["id"] == agendas[0]["id"]
    first = civicplus.description_lines(TYPED_PAGE)
    assert agendas[-1]["id"].startswith("page-6395-") and fetch_meetings.page_agenda(first)


def test_a_past_page_isnt_read_again_once_its_meeting_has_an_agenda(malden, tmp_path):
    malden["meetings"]["civicplus"]["agenda_text"] = True
    fetch_meetings.run(malden, FakeMalden(event_pages={"6395": TYPED_PAGE}), tmp_path, now=NOW)
    later = NOW.replace(day=30)
    client = FakeMalden(event_pages={"6395": TYPED_PAGE.replace("1. Call", "Recording: 1. Call")})
    fetch_meetings.run(malden, client, tmp_path, now=later)
    assert "6395" not in read_pages(client) and len(load_store(tmp_path)["6395"]["agendas"]) == 1


def test_typed_agendas_arent_read_in_a_town_with_an_agenda_center(malden):
    from pipeline import meeting_sources
    malden["meetings"]["civicplus"]["agenda_text"] = True
    malden["meetings"]["agenda_center"] = {"base_url": BASE, "since": "2026-01-01"}
    with pytest.raises(SystemExit, match="agenda_text"):
        meeting_sources.check(malden)


# ---- A fallback listing beside the city's own (a city events page beside its Legistar) ------------------------

def doc(sha, **fields):
    return {"sha256": sha, "fetched_at": "2026-12-01T07:00:00", "id": sha, **fields}


def legistar_and_fallback(legistar_agendas=(), fallback_agendas=(doc("city-file"),), fallback_minutes=()):  # noqa: B008 (read, never changed)
    """Somerville's Finance Committee of 2026-12-08: in Legistar, and on the city's events page read as a fallback."""
    return [record("legistar-901", "Finance Committee", "2026-12-08", "18:00", source="legistar",
                   documents_url="https://somervillema.legistar.com/MeetingDetail.aspx?ID=901",
                   agenda_url="https://somervillema.legistar.com/View.ashx?M=A&ID=901", agendas=list(legistar_agendas)),
            record("meetingdocs-2026-12-08-finance", "Finance Committee", "2026-12-08", "18:00", source="meetingdocs",
                   fallback=True, documents_url="https://www.somervillema.gov/events/2026/12/08/finance",
                   agenda_url="https://www.somervillema.gov/sites/default/files/finance.pdf",
                   agendas=list(fallback_agendas), minutes=list(fallback_minutes))]


def test_a_fallback_listing_is_the_same_meeting_and_its_links_rank_below_the_citys():
    meetings, _ = listings.combined(store_of(*legistar_and_fallback()))
    (m,) = meetings.values()
    assert m["documents_url"] == "https://somervillema.legistar.com/MeetingDetail.aspx?ID=901"
    assert m["agenda_url"] == "https://somervillema.legistar.com/View.ashx?M=A&ID=901"
    assert m["source"] == "legistar" and "fallback" not in m
    assert [x["source"] for x in m["listings"]] == ["meetingdocs", "legistar"]
    assert m["listings"][0]["fallback"] is True


def test_a_fallback_listings_agenda_is_the_meetings_only_where_no_other_listing_has_one():
    # Legistar has no agenda (it couldn't be read): the city's file is the meeting's.
    meetings, _ = listings.combined(store_of(*legistar_and_fallback()))
    assert [d["sha256"] for d in next(iter(meetings.values()))["agendas"]] == ["city-file"]
    # Legistar has its own: the city's file of the same isn't a second agenda (to show, or to summarize).
    meetings, _ = listings.combined(store_of(*legistar_and_fallback(legistar_agendas=[doc("legistar-file")])))
    m = next(iter(meetings.values()))
    assert [d["sha256"] for d in m["agendas"]] == ["legistar-file"]
    # Each kind on its own: the city's minutes stay where Legistar has none.
    meetings, _ = listings.combined(store_of(*legistar_and_fallback(legistar_agendas=[doc("legistar-file")],
                                                                    fallback_minutes=[doc("city-minutes")])))
    assert [d["sha256"] for d in next(iter(meetings.values()))["minutes"]] == ["city-minutes"]


def test_a_listing_that_isnt_a_fallback_still_ranks_as_its_source_does():
    # The School Committee's listing on the same page: the board's own posting, linked over the city's systems.
    legistar, own = legistar_and_fallback(legistar_agendas=[doc("legistar-file")])
    own.pop("fallback")
    meetings, _ = listings.combined(store_of(legistar, own))
    m = next(iter(meetings.values()))
    assert m["documents_url"] == "https://www.somervillema.gov/events/2026/12/08/finance"
    assert {d["sha256"] for d in m["agendas"]} == {"legistar-file", "city-file"}


def test_a_meeting_only_a_fallback_listing_has_is_marked_so():
    _, only = legistar_and_fallback()
    meetings, _ = listings.combined(store_of(only))
    assert meetings[only["id"]]["fallback"] is True


def test_a_revision_the_fallback_listing_posts_after_the_citys_agenda_is_the_agenda():
    """Legistar saved the agenda before it could no longer be read; the city's page has it too, then a revision."""
    legistar = [doc("leg", fetched_at="2026-12-03T08:00:00-05:00")]
    city = [doc("city1", posted="2026-12-02T16:00", fetched_at="2026-12-04T07:00:00-05:00"),
            doc("city2", posted="2026-12-05T10:14", fetched_at="2026-12-06T07:00:00-05:00")]
    meetings, _ = listings.combined(store_of(*legistar_and_fallback(legistar_agendas=legistar, fallback_agendas=city)))
    m = next(iter(meetings.values()))
    # The first is Legistar's agenda posted again, hidden; the revision since is shown, as the latest.
    assert [d["sha256"] for d in m["agendas"]] == ["leg", "city2"]
    # Without a posted time, when it was first saved.
    city = [doc("city1", fetched_at="2026-12-02T07:00:00-05:00"), doc("city2", fetched_at="2026-12-06T07:00:00-05:00")]
    meetings, _ = listings.combined(store_of(*legistar_and_fallback(legistar_agendas=legistar, fallback_agendas=city)))
    assert [d["sha256"] for d in next(iter(meetings.values()))["agendas"]] == ["leg", "city2"]


def test_a_hidden_fallback_documents_change_isnt_the_meetings():
    legistar, city = legistar_and_fallback(legistar_agendas=[doc("leg", fetched_at="2026-12-03T08:00:00-05:00")],
                                           fallback_agendas=[doc("city1", posted="2026-12-01T16:00"),
                                                             doc("city2", posted="2026-12-02T09:00")])
    city["history"] = [{"at": "2026-12-02T09:30:00-05:00", "field": "agenda", "old": "city1", "new": "city2"},
                       {"at": "2026-12-02T09:30:00-05:00", "field": "start_time", "old": "18:00", "new": "18:30"}]
    meetings, _ = listings.combined(store_of(legistar, city))
    m = next(iter(meetings.values()))
    assert [d["sha256"] for d in m["agendas"]] == ["leg"]
    # "Agenda revised" for a revision not shown is left out; the listing's other changes stay.
    assert [h["field"] for h in m["history"]] == ["start_time"]
    # Once shown (posted after Legistar's), its change is the meeting's.
    city["agendas"][1]["posted"] = "2026-12-04T09:00"
    meetings, _ = listings.combined(store_of(legistar, city))
    assert [h["field"] for h in next(iter(meetings.values()))["history"]] == ["agenda", "start_time"]
