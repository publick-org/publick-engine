"""A school district's calendar feed (Beverly Public Schools', saved and trimmed:
tests/fixtures/ical_district.ics), read for its board's meetings (pipeline/ical.py); and one whose
events' UIDs are random UUIDs (Westbrook School Department's, on Apptegy)."""

import copy
import re
from datetime import date, datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import build_site, fetch_meetings, ical, identity
from pipeline.http import FetchError
from pipeline.meeting_store import load_store

FEED = (FIXTURES / "ical_district.ics").read_text(encoding="utf-8")
ICAL_URL = "https://www.beverlyschools.org/apps/events/ical/?id=0"
PAGE_URL = "https://www.beverlyschools.org/apps/pages/index.jsp?uREC_ID=2083091&type=d"
BODIES = {"School Committee": "School Committee", "Committee of the Whole": "School Committee of the Whole",
          "Policy Subcommittee": "School Committee Policy Subcommittee",
          "Finance & Facilities": "School Committee Finance and Facilities Subcommittee"}
NOW = datetime(2026, 10, 2, 7, 0, tzinfo=TZ)


def test_events():
    events = ical.parse_events(FEED)
    assert len(events) == 24
    # Long lines are folded in the feed; an escaped comma is a comma.
    regular = next(e for e in events if e["uid"].startswith("54210334@"))
    links = regular.pop("links")
    assert regular == {"uid": "54210334@www.beverlyschools.org#20261014", "date": "2026-10-14", "start_time": "18:00",
                       "title": "Regular School Committee Meeting-BMS Library", "location": "",
                       "url": "https://www.beverlyschools.org/apps/events/54210334/", "cancelled": False}
    # Its description links its Zoom meeting, which is no document.
    assert len(links) == 1 and ical.event_documents({"links": links, "date": "2026-10-14"}) == ({}, [])
    holiday = next(e for e in events if e["title"].startswith("No School-Columbus"))
    assert holiday["start_time"] is None


@pytest.mark.parametrize("title, body, status", [
    ("Regular School Committee Meeting-BMS Library", "School Committee", "scheduled"),
    ("Additional School Committee Meeting-ZOOM", "School Committee", "scheduled"),
    ("Committee of the Whole Meeting", "School Committee of the Whole", "scheduled"),
    ("CANCELED - Committee of the Whole Meeting", "School Committee of the Whole", "cancelled"),
    ("Policy Subcommittee Meeting-BMS Library", "School Committee Policy Subcommittee", "scheduled"),
])
def test_meetings_named_by_their_boards(title, body, status):
    found = ical.to_meeting({"uid": "1@x", "date": "2026-10-14", "start_time": "18:00", "title": title, "location": "",
                             "url": None, "cancelled": False}, BODIES)
    assert (found["body"], found["status"], found["id"]) == (body, status, "ical-1")


def test_other_events_are_left_out():
    assert ical.to_meeting({"uid": "2@x", "date": "2026-10-12", "start_time": None,
                            "title": "No School-Columbus/Indigenous Peoples' Day", "location": "", "url": None,
                            "cancelled": False}, BODIES) is None


class FakeDistrict:
    def __init__(self):
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        assert url == ICAL_URL
        return FakeResponse(FEED.encode())


@pytest.fixture
def beverly(config):
    town = copy.deepcopy(config)
    town.pop("archive", None)
    town.pop("drive_meetings", None)
    town["meetings"] = {"agenda_center": {"base_url": "https://www.beverlyma.gov", "since": "2026-01-01"}}
    town["ical_meetings"] = {"ical_url": ICAL_URL, "page_url": PAGE_URL, "source_name": "Beverly Public Schools",
                             "since": "2026-09-01", "bodies": BODIES}
    return town


def test_fetch_records_the_board_s_meetings(beverly, tmp_path):
    beverly["meetings"].pop("agenda_center")
    fetch_meetings.run(beverly, FakeDistrict(), tmp_path, now=NOW)
    store = load_store(tmp_path)
    upcoming = sorted((m["date"], m["start_time"], m["body"]) for m in store.values())
    assert ("2026-10-14", "18:00", "School Committee") in upcoming
    assert ("2026-10-28", "19:15", "School Committee of the Whole") in upcoming
    # From `since`, and up to 90 days ahead.
    assert min(d for d, _, _ in upcoming) >= "2026-09-01" and max(d for d, _, _ in upcoming) <= "2026-12-31"
    m = next(m for m in store.values() if m["date"] == "2026-10-14")
    assert (m["source"], m["source_name"], m["source_url"]) == (
        "ical", "Beverly Public Schools", "https://www.beverlyschools.org/apps/events/54210334/")


def test_the_meeting_page_says_where_it_s_from(beverly, tmp_path):
    beverly["meetings"].pop("agenda_center")
    fetch_meetings.run(beverly, FakeDistrict(), tmp_path, now=NOW)
    m = next(m for m in build_site.load_meetings(tmp_path, NOW.date())["all"] if m["date"] == "2026-10-14")
    assert m["listing"] == "school district's website"


def test_the_about_page_names_the_board(config, beverly, tmp_path):
    """A feed read by its board and committees, with no bodies."""
    beverly["meetings"].pop("agenda_center")
    beverly["ical_meetings"] = {**{k: v for k, v in beverly["ical_meetings"].items() if k != "bodies"},
                                "board": "School Committee", "committees": ["School Committee of the Whole"]}
    data = tmp_path / "data"
    fetch_meetings.run(beverly, FakeDistrict(), data, now=NOW)
    town = {**copy.deepcopy(config), "ical_meetings": beverly["ical_meetings"]}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("beverly", tmp_path / "site", data_dir=data, now=NOW)
    about = (tmp_path / "site" / "about" / "index.html").read_text()
    assert "<strong>School Committee meetings:</strong> Beverly Public Schools" in about


# ---- Ids --------------------------------------------------------------------------------------

@pytest.mark.parametrize("uid, expected", [
    ("48810607@www.beverlyschools.org#20261125", "ical-48810607"),         # Beverly (Edlio)
    ("934-1793646000-1793646000@www.somerville.k12.ma.us", "ical-934"),    # Somerville
    ("1@x", "ical-1"), ("1020", "ical-1020"),
    ("300ab2c1-0d4e-4a7b-9c1f-2b3c4d5e6f70", "ical-300ab2c1-0d4e-4a7b-9c1f-2b3c4d5e6f70"),  # Westbrook (Apptegy)
    ("d4c7509e-37df-4e45-8ce0-02a72b99c709", "ical-d4c7509e-37df-4e45-8ce0-02a72b99c709"),
    ("9756723c-cb64-4415-ada8-b08b71349db7", "ical-9756723c-cb64-4415-ada8-b08b71349db7"),
])
def test_a_meetings_id_from_its_uid(uid, expected):
    assert ical.meeting_id(uid) == expected


def uuid_feed(*events: tuple[str, str, str]) -> str:
    """A feed as Westbrook's: (uid, DTSTART, SUMMARY) an event."""
    body = "".join(f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTART:{start}\r\nSUMMARY:{title}\r\nEND:VEVENT\r\n"
                   for uid, start, title in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n"


class FakeFeed:
    """A feed read once a run: `feeds` in turn, the last again after."""
    def __init__(self, *feeds: str):
        self.feeds = list(feeds)

    def get(self, url):
        assert url == ICAL_URL
        return FakeResponse((self.feeds.pop(0) if len(self.feeds) > 1 else self.feeds[0]).encode())


@pytest.fixture
def westbrook(beverly):
    beverly["meetings"].pop("agenda_center")
    beverly["ical_meetings"]["bodies"] = {"School Committee": "School Committee",
                                          "Ed Programs Committee": "School Committee Educational Programs Committee"}
    return beverly


def test_events_whose_uids_start_alike_are_two_meetings(westbrook, tmp_path):
    feed = uuid_feed(("3b111579-0dea-4a20-9339-2f5422f5b1d5", "20261118T190000", "School Committee Meeting"),
                     ("3a37fc5d-957a-407a-ac5a-7203ccd1ecf2", "20261209T190000", "Ed Programs Committee Meeting"))
    fetch_meetings.run(westbrook, FakeFeed(feed), tmp_path, now=NOW)
    assert sorted(load_store(tmp_path)) == ["ical-3a37fc5d-957a-407a-ac5a-7203ccd1ecf2",
                                            "ical-3b111579-0dea-4a20-9339-2f5422f5b1d5"]


# Westbrook's feed read twice: each time, every event has a new UID.
FIRST = uuid_feed(("2dbfcb31-63ed-4214-85a8-c3739c691d12", "20261118T190000", "School Committee Meeting"),
                  ("62206e13-91f1-47f0-ba15-b667b4b0e379", "20261118T170000", "Ed Programs Committee Meeting"),
                  ("77f52502-6bdf-4722-ba6f-507262bb919a", "20261209T190000", "School Committee Meeting"))
SECOND = uuid_feed(("52da6800-de83-4cc5-8416-10731ad54b6d", "20261118T190000", "School Committee Meeting"),
                   ("839e9f3a-be75-4f14-8960-f18be4913d41", "20261118T170000", "Ed Programs Committee Meeting"),
                   ("183ae4ac-4b31-4a28-bb26-6208e34c8acd", "20261209T190000", "School Committee Meeting"))


def test_a_feed_whose_uids_change_is_read_by_date(westbrook, tmp_path):
    westbrook["ical_meetings"]["uid_changes"] = True
    client = FakeFeed(FIRST, SECOND)
    fetch_meetings.run(westbrook, client, tmp_path, now=NOW)
    first = load_store(tmp_path)
    fetch_meetings.run(westbrook, client, tmp_path, now=NOW.replace(day=3))
    store = load_store(tmp_path)
    assert sorted(store) == sorted(first) == ["ical-2026-11-18-school-committee",
                                              "ical-2026-11-18-school-committee-educational-programs-committee",
                                              "ical-2026-12-09-school-committee"]
    assert all(m.get("listed", True) and not m.get("history") for m in store.values())


def test_a_boards_second_meeting_that_day_is_named_by_its_time(westbrook, tmp_path):
    westbrook["ical_meetings"]["uid_changes"] = True
    feed = uuid_feed(("a", "20261118T190000", "School Committee Meeting"), ("b", "20261118T170000", "School Committee Meeting"))
    fetch_meetings.run(westbrook, FakeFeed(feed), tmp_path, now=NOW)
    assert sorted(load_store(tmp_path)) == ["ical-2026-11-18-school-committee", "ical-2026-11-18-school-committee-1700"]


def test_meetings_stored_under_uids_move_to_their_dated_ids(westbrook, tmp_path):
    """A town's meetings recorded before uid_changes was set keep their records and addresses."""
    client = FakeFeed(FIRST, SECOND)
    fetch_meetings.run(westbrook, client, tmp_path, now=NOW)
    before = load_store(tmp_path)
    ledger = identity.load(tmp_path)["meetings"]
    address = {e["listings"][0]: mid for mid, e in ledger.items()}
    westbrook["ical_meetings"]["uid_changes"] = True
    fetch_meetings.run(westbrook, client, tmp_path, now=NOW.replace(day=3))
    store = load_store(tmp_path)
    assert len(store) == 3 and all(i.startswith("ical-2026-") for i in store)
    old = before["ical-77f52502-6bdf-4722-ba6f-507262bb919a"]
    moved = store["ical-2026-12-09-school-committee"]
    assert (moved["slug"], moved["first_seen"], moved.get("history")) == (old["slug"], old["first_seen"], None)
    assert all(m.get("listed", True) for m in store.values())
    ledger = identity.load(tmp_path)["meetings"]
    assert ledger[address["ical-77f52502-6bdf-4722-ba6f-507262bb919a"]]["listings"] == ["ical-2026-12-09-school-committee"]


@pytest.mark.parametrize("change, message", [
    ({"ical_url": None}, "needs ical_url"),
    ({"since": "September"}, "since must be a date"),
    ({"bodies": ["School Committee"]}, "bodies must map"),
    ({"uid_changes": "yes"}, "uid_changes must be true or false"),
    ({"bodies": None}, "needs board"),
    ({"board": ["School Committee"]}, "board must be the board's name"),
    ({"board": "School Committee", "committees": "Policy Subcommittee"}, "committees must be a list"),
    ({"committees": ["School Committee Policy Subcommittee"]}, "committees needs board"),
])
def test_config_is_checked(change, message):
    settings = {"ical_url": ICAL_URL, "page_url": PAGE_URL, "source_name": "Beverly Public Schools",
                "since": "2026-09-01", "bodies": BODIES}
    settings = {k: v for k, v in {**settings, **change}.items() if v is not None}
    with pytest.raises(SystemExit, match=message):
        ical.check({"slug": "beverly", "ical_meetings": settings})


# ---- A board and its committees, named as the site names them: titles read without a list of them

MANCHESTER = {"board": "Board of School Committee", "committees": [
    "School Committee Finance and Facilities Committee", "School Committee Student Conduct Committee",
    "School Committee Teaching and Learning Committee", "Special Committee on Athletics",
    "School Committee Strategic Plan Ad Hoc Committee", "Committee on Joint School Buildings"]}
BEVERLY = {"board": "School Committee", "committees": [
    "School Committee of the Whole", "School Committee Policy Subcommittee",
    "School Committee Finance and Facilities Subcommittee",
    "School Committee Curriculum, Instruction and Student Life Subcommittee"]}
SOMERVILLE = {"board": "School Committee", "committees": [
    "School Committee Finance and Facilities Subcommittee",
    "School Committee School Building Facilities and Maintenance Subcommittee"]}


@pytest.mark.parametrize("settings, title, body", [
    # The board in full, without "Board of", or by its letters.
    (MANCHESTER, "Board of School Committee Meeting - Approval of the Budget", "Board of School Committee"),
    (MANCHESTER, "BOSC - PUBLIC HEARING - BUDGET", "Board of School Committee"),
    (MANCHESTER, "Inaugural Meeting of the BOSC", "Board of School Committee"),
    (SOMERVILLE, "School Committee Executive Session", "School Committee"),
    # A committee by the words of its name that aren't the board's, in any order, or by its letters.
    (MANCHESTER, "Finance and Facilities", "School Committee Finance and Facilities Committee"),
    (MANCHESTER, "Committee on Student Conduct - Non-Public Meeting", "School Committee Student Conduct Committee"),
    (MANCHESTER, "Teaching and Learning Committee (Was C&I)", "School Committee Teaching and Learning Committee"),
    (MANCHESTER, "BoSC Special Committee on Athletics Meeting", "Special Committee on Athletics"),
    (MANCHESTER, "Strategic Plan AD HOC Committee", "School Committee Strategic Plan Ad Hoc Committee"),
    (MANCHESTER, "Joint School Building Meeting", "Committee on Joint School Buildings"),
    (BEVERLY, "Curriculum, Instruction & Student Life-Library", "School Committee Curriculum, Instruction and Student Life Subcommittee"),
    (BEVERLY, "Finance & Facilities Meeting, BMS Library, 502 Cabot Street", "School Committee Finance and Facilities Subcommittee"),
    (BEVERLY, "Policy Committee Meeting", "School Committee Policy Subcommittee"),
    (BEVERLY, "School Committee COTW Retreat", "School Committee of the Whole"),
    # Of two committees whose words a title has, the one named by more of them.
    (SOMERVILLE, "School Building Facilities and Maintenance Subcommittee", "School Committee School Building Facilities and Maintenance Subcommittee"),
    # A joint meeting, on the board's calendar, is the board's.
    (BEVERLY, "Joint Meeting with City Council", "School Committee"),
    (MANCHESTER, "Joint BMA and BOSC Meeting - Budget Discussion", "Board of School Committee"),
    # Not a meeting, whoever's: a non-meeting (RSA 91-A:2, I) and office hours.
    (MANCHESTER, "Non-Meeting of the Board of School Committee - Meeting with Legal Counsel for legal Advise", None),
    (MANCHESTER, "Teaching and Learning Non Meeting with Legal Counsel", None),
    (SOMERVILLE, "School Committee Office Hours", None),
    # Other events, and two letters that aren't an abbreviation of the board's.
    (BEVERLY, "Student Advisory- Optional to SC members", None),
    (BEVERLY, "BMS Band Spring Concert, 502 Cabot Street", None),
    (MANCHESTER, "Memorial Day", None),
])
def test_a_title_is_its_boards_or_a_committees(settings, title, body):
    assert ical.body_for(title, {}, settings["board"], settings["committees"]) == body


def test_bodies_names_what_the_rules_dont():
    """Westbrook's "Ed Programs", for its Educational Programs Committee; and Winooski's board, whose
    titles name it only as "Board"."""
    assert ical.body_for("Ed Programs Committee Meeting", {"Ed Programs": "School Committee Educational Programs Committee"},
                         "School Committee", ["School Committee Educational Programs Committee"]) \
        == "School Committee Educational Programs Committee"
    wsd = {"Board Meeting WSD": "School Board"}
    assert ical.body_for("Regularly Scheduled Board Meeting WSD", wsd, "School Board") == "School Board"
    assert ical.body_for("Heart of Winooski Board Meeting", wsd, "School Board") is None


def test_a_committees_special_meeting():
    finance = ical.to_meeting({"uid": "1@x", "date": "2026-03-23", "start_time": "17:00", "location": "", "url": None,
                               "title": "Finance and Facilities Special Committee Meeting - Audit Approval",
                               "cancelled": False}, {}, MANCHESTER["board"], MANCHESTER["committees"])
    athletics = ical.to_meeting({"uid": "2@x", "date": "2026-03-23", "start_time": "17:00", "location": "", "url": None,
                                 "title": "CANCELLED - BoSC Special Committee on Athletics Meeting",
                                 "cancelled": False}, {}, MANCHESTER["board"], MANCHESTER["committees"])
    assert (finance["special"], finance["title"]) == (True, "School Committee Finance and Facilities Committee Special Meeting")
    assert (athletics["special"], athletics["status"]) == (False, "cancelled")


def test_titles_like_a_meeting_of_no_listed_board_are_reported(beverly, tmp_path):
    """With only the Committee of the Whole listed, the two other committees' meetings are reported, and
    the feed's other events (holidays, early release days) aren't."""
    beverly["ical_meetings"] = {**{k: v for k, v in beverly["ical_meetings"].items() if k != "bodies"},
                                "board": "School Committee", "committees": ["School Committee of the Whole"],
                                "since": "2025-09-01"}
    status = fetch_meetings.run(beverly, FakeDistrict(), tmp_path, now=NOW)
    assert status["calendars"]["Beverly Public Schools"]["unmatched"] == [
        "CANCELED - Curriculum, Instruction & Student Life Meeting", "CANCELED - Finance & Facilities Meeting"]
    bodies = {m["body"] for m in load_store(tmp_path).values() if m["source"] == "ical"}
    assert bodies == {"School Committee", "School Committee of the Whole"}


# ---- A repeating event (Winooski School District's Google calendar, saved and trimmed: tests/fixtures/ical_google.ics)

GOOGLE = (FIXTURES / "ical_google.ics").read_text(encoding="utf-8")
WSD = {"Board Meeting WSD": "School Board", "School Board Meeting": "School Board"}


def board_meetings(feed=GOOGLE, until=date(2026, 12, 31)):
    found = [ical.to_meeting(e, WSD) for e in ical.parse_events(feed, until=until, tz=TZ)]
    return sorted((m for m in found if m), key=lambda m: m["date"])


def test_a_repeating_event_is_each_of_its_meetings():
    found = [m for m in board_meetings() if m["date"] >= "2026-01-01"]
    # The second Wednesday of each month from March 11, 2026, at 6 p.m., but July 8 (EXDATE).
    assert [m["date"] for m in found] == ["2026-03-11", "2026-04-08", "2026-05-13", "2026-06-10", "2026-08-12",
                                         "2026-09-09", "2026-10-14", "2026-11-11", "2026-12-09"]
    assert {m["start_time"] for m in found} == {"18:00"} and {m["status"] for m in found} == {"scheduled"}
    # A meeting changed from the rule (September 9 and October 14 have events of their own) is listed once, and
    # every meeting's id is the series' (without Google's "_R<date>") and its date under the rule.
    assert [m["id"] for m in found if m["date"] in ("2026-10-14", "2026-11-11")] == [
        "ical-1o4b4qef9ngoopgpl46l5qghmc-20261014", "ical-1o4b4qef9ngoopgpl46l5qghmc-20261111"]
    assert len({m["id"] for m in found}) == len(found)


def test_a_repeating_event_is_read_to_until():
    assert board_meetings(until=date(2026, 11, 30))[-1]["date"] == "2026-11-11"
    # Its rule ends in March 2028 (UNTIL, in UTC: the evening of March 8 here).
    assert board_meetings(until=date(2030, 1, 1))[-1]["date"] == "2028-03-08"


def test_a_meeting_moved_from_its_date_keeps_its_id():
    # The 2021-22 series' July 13, 2022 meeting was moved to July 20.
    series = [m for m in board_meetings() if m["posted_title"] == "School Board Meeting - Regular"]
    dates = [m["date"] for m in series]
    assert dates[0] == "2021-10-13" and "2022-07-13" not in dates and dates[-1] == "2022-07-20"
    moved = series[-1]
    assert (moved["id"], moved["start_time"]) == ("ical-k7gnfkae0r34ojh7o450fq8iv4-20220713", "18:30")


def test_a_time_in_utc_is_the_towns_time():
    heart = next(e for e in ical.parse_events(GOOGLE, tz=TZ) if e["title"] == "Heart of Winooski Board Meeting")
    assert (heart["date"], heart["start_time"]) == ("2026-06-16", "10:00")   # DTSTART:20260616T140000Z
    # Not the School Board's: only the names in bodies are taken.
    assert ical.to_meeting(heart, {"Board Meeting WSD": "School Board"}) is None


def test_a_cancelled_meeting_of_a_repeating_event():
    feed = "\r\n".join([
        "BEGIN:VCALENDAR", "BEGIN:VEVENT", "DTSTART;TZID=America/New_York:20261007T190000",
        "RRULE:FREQ=WEEKLY;COUNT=3", "UID:abc@google.com", "SUMMARY:School Board Meeting", "END:VEVENT",
        "BEGIN:VEVENT", "DTSTART;TZID=America/New_York:20261014T190000", "UID:abc@google.com",
        "RECURRENCE-ID;TZID=America/New_York:20261014T190000", "STATUS:CANCELLED", "SUMMARY:School Board Meeting",
        "END:VEVENT", "END:VCALENDAR", ""])
    assert [(m["date"], m["status"], m["id"]) for m in board_meetings(feed)] == [
        ("2026-10-07", "scheduled", "ical-abc-20261007"), ("2026-10-14", "cancelled", "ical-abc-20261014"),
        ("2026-10-21", "scheduled", "ical-abc-20261021")]


def test_other_feeds_ids_are_their_events_numbers():
    assert ical.event_id({"uid": "54210334@www.beverlyschools.org#20261014"}) == "54210334"
    assert ical.event_id({"uid": "934-1793646000-1793646000@www.somerville.k12.ma.us"}) == "934"


def test_fetch_lists_a_repeating_events_meetings(beverly, tmp_path):
    town = beverly
    town["meetings"].pop("agenda_center")
    town["ical_meetings"].update(bodies=WSD, source_name="Winooski School District")

    class Calendar:
        def get(self, url):
            return FakeResponse(GOOGLE.encode())

    fetch_meetings.run(town, Calendar(), tmp_path, now=NOW)
    listed = sorted((m["date"], m["start_time"], m["body"]) for m in load_store(tmp_path).values())
    # From since (September 1) to 90 days ahead.
    assert listed == [("2026-09-09", "18:00", "School Board"), ("2026-10-14", "18:00", "School Board"),
                      ("2026-11-11", "18:00", "School Board"), ("2026-12-09", "18:00", "School Board")]


# ---- An event's agenda and minutes: attached, or linked in its description

DOC_ID = "15eUNug5tiWTyvyIDqCPCwVvTrthZA0vx8QMFgLegrck"
STEERING_PDF = "https://boardofreps.org/Data/Sites/43/userfiles/committees/steering/notices/2026/261214.pdf"
STEERING_MINUTES = "https://boardofreps.org/Data/Sites/43/userfiles/committees/steering/reports/2026/261214.pdf"


def feed(*events: list[str]) -> str:
    """A feed of events, each its lines between BEGIN:VEVENT and END:VEVENT, folded at 75 characters as Google's are."""
    lines = ["BEGIN:VCALENDAR"]
    for event in events:
        lines.append("BEGIN:VEVENT")
        for line in event:
            first, rest = line[:75], line[75:]
            lines.append(first)
            lines += [" " + rest[i:i + 74] for i in range(0, len(rest), 74)]
        lines.append("END:VEVENT")
    return "\r\n".join(lines + ["END:VCALENDAR", ""])


# Montpelier Roxbury Public Schools' board meeting: its agenda attached as a Google Doc, by its Drive address.
MONTPELIER = ["DTSTART;TZID=America/New_York:20261216T183000", "UID:4ta1qc0v8k2l3m4n5o6p7q8r9s@google.com",
              "SUMMARY:MRPS School Board Meeting",
              f"ATTACH;FILENAME=12-16-2026 MRPS School Board Meeting Agenda;FMTTYPE=application/vnd.google-apps.doc"
              f"ument:https://drive.google.com/open?id={DOC_ID}"]
# Winooski School District's: Google Meet's recording and transcript attached, a FILENAME with a colon quoted.
WINOOSKI = ["DTSTART;TZID=America/New_York:20261014T180000", "UID:1o4b4qef9ngoopgpl46l5qghmc@google.com",
            "SUMMARY:Regularly Scheduled Board Meeting WSD",
            'ATTACH;FILENAME="Regularly Scheduled Board Meeting WSD - 2026/10/14 17:50 EDT - Recording";FMTTYPE=vid'
            'eo/mp4:https://drive.google.com/file/d/1CMSkFNhynTYhARX5oBTnBphlGriJZ9yu/view?usp=drive_web',
            'ATTACH;FILENAME="Regularly Scheduled Board Meeting WSD - 2026/10/14 17:50 EDT - Transcript";FMTTYPE=ap'
            'plication/vnd.google-apps.document:https://docs.google.com/document/d/1jladVxEtiSpFcSkHoWV45YLHUx9Z409'
            'pyO3WqPkRsv0/edit?usp=meet_tnfm_calendar',
            "DESCRIPTION:Join with Google Meet: https://meet.google.com/szx-gwkh-oee"]
# Beverly Public Schools' (Edlio): a Drive file linked in the description, its address after a space, and Zoom.
BEVERLY = ["DTSTART;TZID=America/New_York:20261118T180000", "UID:56110231@www.beverlyschools.org",
           "SUMMARY:Curriculum\\, Instruction & Student Life Meeting",
           "DESCRIPTION:<a href=\"https://drive.google.com/file/d/1JBlrj-WcoXzHj5YGdV2eOkRrnibFN7yy/view?usp=sharin"
           "g\">2026 11 18 Agenda</a><br><br><a href=' https://us06web.zoom.us/j/81812345678'>Zoom link</a>"]
# Somerville Public Schools' (The Events Calendar): an image attached.
SOMERVILLE = ["DTSTART;TZID=America/New_York:20261216T180000", "UID:934-1797000000-1797000000@www.somerville.k12.ma.us",
              "SUMMARY:School Committee Finance and Facilities Subcommittee",
              "ATTACH;FMTTYPE=image/jpeg:https://www.somerville.k12.ma.us/wp-content/uploads/2026/10/TEMPLATE-for-W"
              "ebsite.jpg"]


def steering(description: str) -> list[str]:
    """The Stamford Board of Representatives' Steering Committee meeting of December 14, 2026, with a description."""
    return ["DTSTART;TZID=America/New_York:20261214T190000", "UID:26865gg68oapfd4umhts78dtad@google.com",
            "SUMMARY:BOR Steering Committee ", f"DESCRIPTION:{description}"]


STEERING_AGENDA = steering(f'<a href="{STEERING_PDF}">Agenda</a>')
STEERING_HELD = steering(f'<a href="{STEERING_MINUTES}">Minutes</a> and <a href="https://cityofstamford.granicus.c'
                         f'om/player/clip/16500?view_id=14&amp;redirect=true">Video</a>')
STAMFORD = {"board": "Board of Representatives", "committees": ["Board of Representatives Steering Committee"]}


def documents(event: list[str], board: str = "School Board", committees: list[str] = (), bodies=None) -> dict:
    found = ical.parse_events(feed(event), tz=TZ)
    meeting = ical.to_meeting(found[0], bodies or {}, board, committees)
    return {k: v for k, v in meeting.items() if k in ("agenda_url", "minutes_url", "rejected_links")}


def test_an_attached_google_doc_is_the_agenda():
    # Attached by its Drive address, it's linked and saved as the Doc it is (exported as a PDF).
    assert documents(MONTPELIER) == {"agenda_url": f"https://docs.google.com/document/d/{DOC_ID}/edit"}


def test_a_recording_a_transcript_an_image_or_a_meeting_link_is_no_document():
    events = ical.parse_events(feed(WINOOSKI), tz=TZ)
    # The quoted FILENAME's colon doesn't end it.
    assert [x["name"] for x in events[0]["links"]] == [
        "Regularly Scheduled Board Meeting WSD - 2026/10/14 17:50 EDT - Recording",
        "Regularly Scheduled Board Meeting WSD - 2026/10/14 17:50 EDT - Transcript"]
    assert documents(WINOOSKI, bodies=WSD) == {}
    assert documents(SOMERVILLE, "School Committee", ["School Committee Finance and Facilities Subcommittee"]) == {}


def test_a_google_sheet_or_slides_is_no_document():
    sheet = [line.replace("vnd.google-apps.document", "vnd.google-apps.spreadsheet") for line in MONTPELIER]
    assert documents(sheet) == {"rejected_links": [("not_a_file", "12-16-2026 MRPS School Board Meeting Agenda")]}


def test_a_drive_file_linked_in_the_description_is_the_agenda():
    assert documents(BEVERLY, "School Committee", ["School Committee Curriculum, Instruction and Student Life "
                                                   "Subcommittee"]) == {
        "agenda_url": "https://drive.google.com/file/d/1JBlrj-WcoXzHj5YGdV2eOkRrnibFN7yy/view?usp=sharing"}


def test_a_links_address_is_unescaped():
    # As Beverly's feed writes it: "&amp;" in the address.
    linked = steering('<a href="https://drive.google.com/file/d/1JBlrj-WcoXzHj5YGdV2eOkRrnibFN7yy/view?usp=drive_li'
                      'nk&amp;ouid=104">Agenda</a>')
    assert documents(linked, **STAMFORD)["agenda_url"] == ("https://drive.google.com/file/d/1JBlrj-WcoXzHj5YGdV2eOkRrn"
                                                           "ibFN7yy/view?usp=drive_link&ouid=104")


def test_a_data_href_is_no_link():
    assert documents(steering(f'<a data-href="{STEERING_PDF}" href="#">Agenda</a>'), **STAMFORD) == {}


def test_a_pdf_linked_as_the_agenda_then_the_minutes():
    assert documents(STEERING_AGENDA, **STAMFORD) == {"agenda_url": STEERING_PDF}
    # Once the meeting is held, the link is the minutes, and the video is no document.
    assert documents(STEERING_HELD, **STAMFORD) == {"minutes_url": STEERING_MINUTES}


@pytest.mark.parametrize("name, kind", [("SB_Agenda_2026-12-14.pdf", "agenda_url"), ("121426Agenda.pdf", "agenda_url"),
                                        ("Board_Minutes_Dec.pdf", "minutes_url"), ("AGENDAS", "agenda_url")])
def test_a_kind_run_together_in_a_files_name(name, kind):
    assert documents(steering(f'<a href="{STEERING_PDF}">{name}</a>'), **STAMFORD) == {kind: STEERING_PDF}


@pytest.mark.parametrize("name", ["Agenda & Minutes", "Agenda (recording)", "Schedule", "", "Agendaitem"])
def test_a_link_named_for_both_or_neither_is_no_document(name):
    assert documents(steering(f'<a href="{STEERING_PDF}">{name}</a>'), **STAMFORD) == {}


def test_a_link_to_a_page_is_no_document():
    found = documents(steering('<a href="https://www.boardofreps.org/steering-agendas-minutes.aspx">Agenda</a>'),
                      **STAMFORD)
    assert found == {"rejected_links": [("not_a_file", "Agenda")]}


def test_a_link_dated_for_another_meeting_is_left_out():
    # The last meeting's minutes, linked for approval, aren't this meeting's; nor an agenda of another day.
    linked = steering(f'<a href="{STEERING_MINUTES}">Minutes of 11-09-2026 for approval</a> '
                      f'<a href="{STEERING_PDF}">2026 12 14 Agenda</a>')
    assert documents(linked, **STAMFORD) == {"agenda_url": STEERING_PDF, "rejected_links": [
        ("other_date", "Minutes of 11-09-2026 for approval")]}
    assert documents(MONTPELIER[:3] + [MONTPELIER[3].replace("12-16-2026", "12-02-2026")]) == {
        "rejected_links": [("other_date", "12-02-2026 MRPS School Board Meeting Agenda")]}


def test_a_link_named_just_for_its_kind_is_taken_over_one_that_says_more():
    backup = "https://boardofreps.org/Data/Sites/43/userfiles/committees/steering/notices/2026/item4.pdf"
    linked = steering(f'<a href="{backup}">Agenda Item 4 - Budget backup.pdf</a> '
                      f'<a href="{STEERING_PDF}">BOR Steering Committee Agenda 12/14/2026</a>')
    assert documents(linked, **STAMFORD) == {"agenda_url": STEERING_PDF}


def test_a_repeating_events_attachment_is_no_meetings_own():
    # One agenda Doc attached to a series: its meetings have none, but one changed from the rule has its own.
    series = ["DTSTART;TZID=America/New_York:20261007T183000", "RRULE:FREQ=WEEKLY;COUNT=3",
              "UID:4ta1qc0v8k2l3m4n5o6p7q8r9s@google.com", "SUMMARY:MRPS School Board Meeting",
              f"ATTACH;FILENAME=School Board Agenda;FMTTYPE=application/vnd.google-apps.document:https://drive.goog"
              f"le.com/open?id={DOC_ID}"]
    changed = ["DTSTART;TZID=America/New_York:20261014T183000", "UID:4ta1qc0v8k2l3m4n5o6p7q8r9s@google.com",
               "RECURRENCE-ID;TZID=America/New_York:20261014T183000", "SUMMARY:MRPS School Board Meeting",
               f"ATTACH;FILENAME=10-14-2026 Agenda;FMTTYPE=application/pdf:{STEERING_PDF}"]
    found = sorted((ical.to_meeting(e, {}, "School Board") for e in ical.parse_events(feed(series, changed), tz=TZ)),
                   key=lambda m: m["date"])
    assert [(m["date"], m.get("agenda_url")) for m in found] == [
        ("2026-10-07", None), ("2026-10-14", STEERING_PDF), ("2026-10-21", None)]


def test_a_file_two_boards_meetings_link_is_neithers():
    # Beverly's calendar of September 23, 2026: the Curriculum Subcommittee's agenda linked from the Finance and
    # Facilities Subcommittee's event too.
    drive = "https://drive.google.com/file/d/1Gd18OFeiLBf4CIJnAi7UgnjiT5nCk5h0/view?usp=sharing"
    curriculum, finance = ([f"DTSTART;TZID=America/New_York:20260923T{time}", f"UID:{uid}@www.beverlyschools.org",
                            f"SUMMARY:{title}", f'DESCRIPTION:<a href="{drive}">2026 09 23 Agenda</a>']
                           for time, uid, title in (("180000", "55000001", "Curriculum\\, Instruction & Student Life Meeting"),
                                                    ("190000", "55000002", "Finance & Facilities Meeting")))
    committees = ["School Committee Curriculum, Instruction and Student Life Subcommittee",
                  "School Committee Finance and Facilities Subcommittee"]
    meetings = [ical.to_meeting(e, {}, "School Committee", committees)
                for e in ical.parse_events(feed(curriculum, finance), tz=TZ)]
    assert ical.shared_across_boards(meetings) == {"1Gd18OFeiLBf4CIJnAi7UgnjiT5nCk5h0"}


PDF = (FIXTURES / "finalsite_doc.pdf").read_bytes()
SIGN_IN = "https://accounts.google.com/v3/signin/identifier?continue=https://docs.google.com/document/d/x"


class FeedAndFiles:
    """Serves a feed, and any document as the same PDF; a Google address in `private` as Google does a file that
    isn't shared: a 401, or a redirect to its sign-in page."""

    def __init__(self, text: str, private: dict | None = None):
        self.text, self.urls, self.private = text, [], private or {}

    def get(self, url):
        self.urls.append(url)
        if url == ICAL_URL:
            return FakeResponse(self.text.encode())
        if isinstance(self.private.get(url), int):
            raise FetchError(f"{url}: HTTP {self.private[url]}", status=self.private[url])
        if self.private.get(url) == "sign-in":
            response = FakeResponse(b"<html><form><input type=password></form></html>")
            response.url = SIGN_IN
            return response
        return FakeResponse(PDF)


@pytest.fixture
def stamford(beverly):
    beverly["meetings"].pop("agenda_center")
    beverly["ical_meetings"] = {"ical_url": ICAL_URL, "page_url": "https://www.boardofreps.org/calendar.aspx",
                                "source_name": "Stamford Board of Representatives", "since": "2026-12-01", **STAMFORD}
    return beverly


def at(day: int):
    return datetime(2026, 12, day, 7, 0, tzinfo=TZ)


def test_an_upcoming_meetings_agenda_is_saved_and_kept_when_its_link_is_gone(stamford, tmp_path):
    client = FeedAndFiles(feed(STEERING_AGENDA))
    status = fetch_meetings.run(stamford, client, tmp_path, now=at(12))
    assert status["errors"] == [] and STEERING_PDF in client.urls
    meeting = next(iter(load_store(tmp_path).values()))
    assert meeting["agenda_url"] == STEERING_PDF and len(meeting["agendas"]) == 1
    # After the meeting the calendar links its minutes instead: the meeting keeps its agenda, and is still listed.
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(STEERING_HELD)), tmp_path, now=at(16))
    assert status["errors"] == [] and status["failed_calendars"] == []
    meeting = next(iter(load_store(tmp_path).values()))
    assert (meeting["agenda_url"], meeting["minutes_url"], meeting["listed"]) == (STEERING_PDF, STEERING_MINUTES, True)
    assert len(meeting["agendas"]) == 1


def test_an_attached_doc_is_saved_as_its_pdf(stamford, tmp_path):
    stamford["ical_meetings"].update(board="School Board", committees=[])
    client = FeedAndFiles(feed(MONTPELIER))
    fetch_meetings.run(stamford, client, tmp_path, now=at(12))
    assert f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf" in client.urls
    assert len(next(iter(load_store(tmp_path).values()))["agendas"]) == 1


def test_one_file_linked_by_several_meetings_is_saved_for_each(stamford, tmp_path):
    # A Doc kept up to date for every meeting, linked from each: each meeting's copy is its own file.
    stamford["ical_meetings"].update(board="School Board", committees=[])
    days = [MONTPELIER[:1] + [f"UID:m{d}@google.com", MONTPELIER[2], MONTPELIER[3].replace("12-16-2026 ", "")]
            for d in (16, 17)]
    days[1][0] = days[1][0].replace("20261216", "20261217")
    fetch_meetings.run(stamford, FeedAndFiles(feed(*days)), tmp_path, now=at(12))
    saved = [a["id"] for m in load_store(tmp_path).values() for a in m["agendas"]]
    assert len(saved) == 2 and len(set(saved)) == 2


def test_a_saved_agenda_is_asked_for_again_only_in_the_days_before(stamford, tmp_path):
    fetch_meetings.run(stamford, FeedAndFiles(feed(STEERING_AGENDA)), tmp_path, now=datetime(2026, 11, 30, 7, 0,
                                                                                               tzinfo=TZ))
    later = FeedAndFiles(feed(STEERING_AGENDA))
    fetch_meetings.run(stamford, later, tmp_path, now=datetime(2026, 12, 1, 7, 0, tzinfo=TZ))
    assert later.urls == [ICAL_URL]
    due = FeedAndFiles(feed(STEERING_AGENDA))
    fetch_meetings.run(stamford, due, tmp_path, now=at(10))
    assert STEERING_PDF in due.urls


def test_a_cancelled_meetings_agenda_isnt_asked_for(stamford, tmp_path):
    cancelled = STEERING_AGENDA + ["STATUS:CANCELLED"]
    client = FeedAndFiles(feed(cancelled))
    fetch_meetings.run(stamford, client, tmp_path, now=at(12))
    assert client.urls == [ICAL_URL]


@pytest.mark.parametrize("answer", [401, "sign-in"])
def test_a_file_that_isnt_public_isnt_linked_or_asked_for_again(stamford, tmp_path, answer):
    stamford["ical_meetings"].update(board="School Board", committees=[])
    export = f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf"
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER), {export: answer}), tmp_path, now=at(12))
    assert status["errors"] == []
    meeting = next(iter(load_store(tmp_path).values()))
    assert not meeting.get("agenda_url") and not meeting.get("agendas")
    again = FeedAndFiles(feed(MONTPELIER), {export: answer})
    fetch_meetings.run(stamford, again, tmp_path, now=at(13))
    assert again.urls == [ICAL_URL] and not next(iter(load_store(tmp_path).values())).get("agenda_url")


def test_links_left_out_are_counted_in_the_status(stamford, tmp_path):
    linked = steering(f'<a href="{STEERING_MINUTES}">Minutes of 11-09-2026 for approval</a>')
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(linked)), tmp_path, now=at(12))
    assert status["calendars"]["Stamford Board of Representatives"]["rejected_links"] == {
        "other_date": ["Minutes of 11-09-2026 for approval"]}


def test_a_past_meetings_agenda_is_left_to_the_archive(stamford, tmp_path):
    client = FeedAndFiles(feed(STEERING_AGENDA))
    fetch_meetings.run(stamford, client, tmp_path, now=at(15))
    meeting = next(iter(load_store(tmp_path).values()))
    assert meeting["agenda_url"] == STEERING_PDF and "agendas" not in meeting and client.urls == [ICAL_URL]


# ---- Review of the second change

def test_a_date_with_year_nought_leaves_the_calendar_read(stamford, tmp_path):
    from pipeline import dates
    assert dates.find_dates("12/14/0000") == []   # no year to read, and no error
    linked = steering(f'<a href="{STEERING_PDF}">Agenda 00/00/0000</a> <a href="{STEERING_PDF}">Agenda 12/14/0000</a>')
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(linked)), tmp_path, now=at(12))
    assert status["failed_calendars"] == [] and len(load_store(tmp_path)) == 1


@pytest.mark.parametrize("first, second, taken", [
    ("Agenda", "Revised Agenda", "second"), ("Revised Agenda", "Agenda", "first"),
    ("Agenda", "Updated Agenda", "second"), ("Agenda", "Agenda", "second"),
    ("Agenda Item 4 - Budget backup", "Agenda December 14, 2026", "second"),
    ("Agenda Monday, Dec. 14", "Agenda Item 4 - Budget backup", "first"),
])
def test_a_revision_or_the_later_link_is_taken(first, second, taken):
    one, two = STEERING_PDF.replace("261214", "one"), STEERING_PDF.replace("261214", "two")
    linked = steering(f'<a href="{one}">{first}</a> <a href="{two}">{second}</a>')
    assert documents(linked, **STAMFORD)["agenda_url"] == (one if taken == "first" else two)


@pytest.mark.parametrize("name", ["Minutes - November 9", "Draft Minutes of Previous Meeting",
                                  "Minutes of the last meeting", "Minutes of Previous Meetings"])
def test_another_meetings_minutes_are_left_out(name):
    assert documents(steering(f'<a href="{STEERING_MINUTES}">{name}</a>'), **STAMFORD) == {
        "rejected_links": [("other_date", name)]}


def test_a_camel_case_files_name():
    assert documents(steering(f'<a href="{STEERING_PDF}">MeetingAgenda.pdf</a>'), **STAMFORD) == {
        "agenda_url": STEERING_PDF}


def test_a_workspace_domains_drive_file():
    drive = "https://drive.google.com/a/mansd.org/file/d/1JBlrj-WcoXzHj5YGdV2eOkRrnibFN7yy/view"
    assert documents(steering(f'<a href="{drive}">Agenda</a>'), **STAMFORD) == {"agenda_url": drive}
    assert ical.link_key(drive) == "1JBlrj-WcoXzHj5YGdV2eOkRrnibFN7yy"


def test_an_agendas_id_is_a_files_name():
    found = ical.agenda_id("ical-a/b?c#d%20e@calendar.example.org", STEERING_PDF)
    assert re.fullmatch(r"[A-Za-z0-9_-]+", found) and found.startswith("ical-a-b-c-d-20e-calendar-example-org-")


def test_a_google_page_that_isnt_a_sign_in_is_tried_again(stamford, tmp_path):
    # Drive's page saying a file's downloads are over quota for now: the file is public, and asked for next run.
    stamford["ical_meetings"].update(board="School Board", committees=[])
    export = f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf"

    class Quota(FeedAndFiles):
        def get(self, url):
            if url == export:
                self.urls.append(url)
                response = FakeResponse(b"<html><title>Google Drive - Quota exceeded</title></html>")
                response.url = export
                return response
            return super().get(url)

    status = fetch_meetings.run(stamford, Quota(feed(MONTPELIER)), tmp_path, now=at(12))
    assert status["errors"] and next(iter(load_store(tmp_path).values()))["agenda_url"]
    again = FeedAndFiles(feed(MONTPELIER))
    fetch_meetings.run(stamford, again, tmp_path, now=at(13))
    assert export in again.urls


class Answers(FeedAndFiles):
    """Serves the feed, and each address in `answers` by raising its error."""

    def __init__(self, text: str, answers: dict):
        super().__init__(text)
        self.answers = answers

    def get(self, url):
        answer = self.answers.get(url)
        if isinstance(answer, Exception):
            self.urls.append(url)
            raise answer
        return super().get(url)


@pytest.mark.parametrize("code", [404, 410])
def test_googles_404_for_a_doc_is_left_without_a_warning(stamford, tmp_path, code):
    # A Doc linked by its Drive address in a description: Drive's download of it answers 404.
    stamford["ical_meetings"].update(board="School Board", committees=[])
    drive = f"https://drive.google.com/open?id={DOC_ID}"
    linked = MONTPELIER[:3] + [f'DESCRIPTION:<a href="{drive}">Agenda</a>']
    download = f"https://drive.google.com/uc?export=download&id={DOC_ID}"
    client = Answers(feed(linked), {download: FetchError(f"{download}: HTTP {code}", status=code)})
    status = fetch_meetings.run(stamford, client, tmp_path, now=at(12))
    assert status["errors"] == [] and not next(iter(load_store(tmp_path).values())).get("agenda_url")


def test_an_agenda_posted_a_day_after_its_link_is_saved(stamford, tmp_path):
    # The clerk links the PDF before uploading it: a 404 the first day is an error, tried again the next.
    first = Answers(feed(STEERING_AGENDA), {STEERING_PDF: FetchError(f"{STEERING_PDF}: HTTP 404", status=404)})
    status = fetch_meetings.run(stamford, first, tmp_path, now=at(12))
    assert status["errors"] and next(iter(load_store(tmp_path).values()))["agenda_url"] == STEERING_PDF
    second = FeedAndFiles(feed(STEERING_AGENDA))
    fetch_meetings.run(stamford, second, tmp_path, now=at(13))
    assert STEERING_PDF in second.urls and len(next(iter(load_store(tmp_path).values()))["agendas"]) == 1


def test_a_link_that_fails_on_every_run_keeps_the_day_its_errors_began(stamford, tmp_path):
    """The meetings status keeps errors_since, as a platform reader's does, so the daily alert names a link that
    fails on every run (pipeline/alerts.py reader_errors()) rather than only warning in each run's log."""
    broken = {STEERING_PDF: FetchError(f"{STEERING_PDF}: HTTP 500", status=500)}
    assert fetch_meetings.run(stamford, Answers(feed(STEERING_AGENDA), broken), tmp_path, now=at(12))["errors_since"] == (
        "2026-12-12")
    assert fetch_meetings.run(stamford, Answers(feed(STEERING_AGENDA), broken), tmp_path, now=at(14))["errors_since"] == (
        "2026-12-12")
    # Saved at last: a run without errors keeps none. The status keeps the run's own time apart from its calendars'.
    clean = fetch_meetings.run(stamford, FeedAndFiles(feed(STEERING_AGENDA)), tmp_path, now=at(15))
    assert "errors_since" not in clean and clean["run_at"].startswith("2026-12-15")


def test_a_sites_refusal_of_the_reader_is_tried_again(stamford, tmp_path):
    from pipeline.http import BrowserCheck
    refused = Answers(feed(STEERING_AGENDA), {STEERING_PDF: BrowserCheck(f"{STEERING_PDF}: a browser check",
                                                                         status=403)})
    fetch_meetings.run(stamford, refused, tmp_path, now=at(12))
    meeting = next(iter(load_store(tmp_path).values()))
    assert meeting["agenda_url"] == STEERING_PDF and not meeting.get("unavailable_links")


def test_a_past_meetings_private_link_stays_off_the_site_and_is_the_archives(stamford, tmp_path):
    # Not public on December 12: after the meeting, and after 30 days, the site still doesn't link it; the archive
    # reads it from unavailable_links.
    from pipeline import document_archive
    stamford["ical_meetings"].update(board="School Board", committees=[])
    export = f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf"
    doc = f"https://docs.google.com/document/d/{DOC_ID}/edit"
    fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER), {export: 401}), tmp_path, now=at(12))
    fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER)), tmp_path, now=at(20))
    assert not next(iter(load_store(tmp_path).values())).get("agenda_url")
    later = FeedAndFiles(feed(MONTPELIER))
    fetch_meetings.run(stamford, later, tmp_path, now=datetime(2027, 1, 20, 7, 0, tzinfo=TZ))
    store = load_store(tmp_path)
    meeting = next(iter(store.values()))
    assert not meeting.get("agenda_url") and later.urls == [ICAL_URL] and doc in meeting["unavailable_links"]
    assert [(w["kind"], w["url"]) for w in document_archive.wanted(store, "2026-12-01", "2027-01-20")] == [
        ("agenda", doc)]


def test_an_upcoming_meetings_link_is_asked_for_again_after_the_wait(stamford, tmp_path):
    # Not public on November 1; shared by December 12: saved, and still linked once the meeting is past.
    stamford["ical_meetings"].update(board="School Board", committees=[], since="2026-11-01")
    export = f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf"
    fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER), {export: 403}), tmp_path,
                       now=datetime(2026, 11, 1, 7, 0, tzinfo=TZ))
    assert next(iter(load_store(tmp_path).values())).get("unavailable_links")
    shared = FeedAndFiles(feed(MONTPELIER))
    fetch_meetings.run(stamford, shared, tmp_path, now=at(12))
    meeting = next(iter(load_store(tmp_path).values()))
    assert export in shared.urls and len(meeting["agendas"]) == 1 and "unavailable_links" not in meeting
    fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER)), tmp_path, now=at(20))
    assert next(iter(load_store(tmp_path).values()))["agenda_url"] == f"https://docs.google.com/document/d/{DOC_ID}/edit"


@pytest.mark.parametrize("code", [401, 403])
def test_another_sites_401_or_403_is_tried_again(stamford, tmp_path, code):
    # A town's firewall answering a reader it doesn't know: not a file held back for 30 days.
    first = Answers(feed(STEERING_AGENDA), {STEERING_PDF: FetchError(f"{STEERING_PDF}: HTTP {code}", status=code)})
    status = fetch_meetings.run(stamford, first, tmp_path, now=at(12))
    meeting = next(iter(load_store(tmp_path).values()))
    assert status["errors"] and meeting["agenda_url"] == STEERING_PDF and not meeting.get("unavailable_links")
    second = FeedAndFiles(feed(STEERING_AGENDA))
    fetch_meetings.run(stamford, second, tmp_path, now=at(13))
    assert STEERING_PDF in second.urls and len(next(iter(load_store(tmp_path).values()))["agendas"]) == 1


def test_minutes_linked_before_the_meeting_are_another_meetings(stamford, tmp_path):
    linked = steering(f'<a href="{STEERING_MINUTES}">Minutes</a>')
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(linked)), tmp_path, now=at(12))
    assert not next(iter(load_store(tmp_path).values())).get("minutes_url")
    assert status["calendars"]["Stamford Board of Representatives"]["rejected_links"] == {
        "other_date": ["Board of Representatives Steering Committee 2026-12-14 minutes"]}
    # Still linked after the meeting, they're still the earlier meeting's; minutes linked then are its own.
    fetch_meetings.run(stamford, FeedAndFiles(feed(linked)), tmp_path, now=at(15))
    assert not next(iter(load_store(tmp_path).values())).get("minutes_url")
    own = STEERING_MINUTES.replace("261214", "261214m")
    fetch_meetings.run(stamford, FeedAndFiles(feed(steering(f'<a href="{own}">Minutes</a>'))), tmp_path, now=at(16))
    assert next(iter(load_store(tmp_path).values()))["minutes_url"] == own


def test_a_past_meetings_link_relinked_before_is_taken_off(stamford, tmp_path):
    # Linked again by the earlier version after its 30 days (or before a retry could run): taken off once past.
    stamford["ical_meetings"].update(board="School Board", committees=[])
    export = f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf"
    doc = f"https://docs.google.com/document/d/{DOC_ID}/edit"
    fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER), {export: 401}), tmp_path, now=at(12))
    store = load_store(tmp_path)
    next(iter(store.values()))["agenda_url"] = doc
    fetch_meetings.save_store(tmp_path, store, stamford)
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER)), tmp_path,
                                now=datetime(2027, 1, 20, 7, 0, tzinfo=TZ))
    assert not next(iter(load_store(tmp_path).values())).get("agenda_url")
    assert "rejected_links" not in status["calendars"]["Stamford Board of Representatives"]


def test_links_held_back_are_counted_as_unavailable(stamford, tmp_path):
    stamford["ical_meetings"].update(board="School Board", committees=[])
    export = f"https://docs.google.com/document/d/{DOC_ID}/export?format=pdf"
    fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER), {export: 401}), tmp_path, now=at(12))
    status = fetch_meetings.run(stamford, FeedAndFiles(feed(MONTPELIER)), tmp_path, now=at(13))
    assert status["calendars"]["Stamford Board of Representatives"]["rejected_links"] == {
        "unavailable": [f"https://docs.google.com/document/d/{DOC_ID}/edit"]}


@pytest.mark.parametrize("name", ["Draft Minutes for Approval", "Draft Minutes 12-14-2026 for Approval"])
def test_minutes_for_approval_are_read_as_minutes(name):
    # Whose they are is the meeting's date's to say (test_undated_minutes_for_approval_before_the_meeting).
    assert documents(steering(f'<a href="{STEERING_MINUTES}">{name}</a>'), **STAMFORD) == {
        "minutes_url": STEERING_MINUTES}


def test_undated_minutes_for_approval_before_the_meeting_are_an_earlier_meetings(stamford, tmp_path):
    early = steering(f'<a href="{STEERING_MINUTES}">Draft Minutes for Approval</a>')
    fetch_meetings.run(stamford, FeedAndFiles(feed(early)), tmp_path, now=at(12))
    fetch_meetings.run(stamford, FeedAndFiles(feed(early)), tmp_path, now=at(15))
    assert not next(iter(load_store(tmp_path).values())).get("minutes_url")
    # Posted after the meeting, the meeting's own.
    own = STEERING_MINUTES.replace("261214", "261214d")
    later = steering(f'<a href="{own}">Draft Minutes for Approval</a>')
    fetch_meetings.run(stamford, FeedAndFiles(feed(later)), tmp_path, now=at(16))
    assert next(iter(load_store(tmp_path).values()))["minutes_url"] == own


@pytest.mark.parametrize("name, field", [("BoardMeetingAgenda", "agenda_url"), ("SchoolBoardMinutes", "minutes_url")])
def test_an_attachments_camel_case_name_without_an_extension(name, field):
    doc = f"https://docs.google.com/document/d/{DOC_ID}/edit"
    event = MONTPELIER[:3] + [f"ATTACH;FILENAME={name};FMTTYPE=application/vnd.google-apps.document:{doc}"]
    assert documents(event)[field] == doc


@pytest.mark.parametrize("name", ["AgendaCenter", "NovusAGENDA", "eMinutes"])
def test_a_vendors_word_is_no_documents_name(name):
    assert documents(steering(f'<a href="{STEERING_PDF}">{name}</a>'), **STAMFORD) == {}


def test_a_stored_link_another_boards_meeting_now_links_is_taken_off(beverly, tmp_path):
    beverly["meetings"].pop("agenda_center")
    committees = ["School Committee Curriculum, Instruction and Student Life Subcommittee",
                  "School Committee Finance and Facilities Subcommittee"]
    beverly["ical_meetings"].update(board="School Committee", committees=committees, since="2026-12-01")
    beverly["ical_meetings"].pop("bodies")
    drive = "https://drive.google.com/file/d/1Gd18OFeiLBf4CIJnAi7UgnjiT5nCk5h0/view?usp=sharing"

    def event(time, uid, title):
        return [f"DTSTART;TZID=America/New_York:20261216T{time}", f"UID:{uid}@www.beverlyschools.org",
                f"SUMMARY:{title}", f'DESCRIPTION:<a href="{drive}">2026 12 16 Agenda</a>']

    curriculum = event("180000", "55000001", "Curriculum\\, Instruction & Student Life Meeting")
    fetch_meetings.run(beverly, FeedAndFiles(feed(curriculum)), tmp_path, now=at(12))
    assert next(iter(load_store(tmp_path).values()))["agenda_url"] == drive
    both = feed(curriculum, event("190000", "55000002", "Finance & Facilities Meeting"))
    fetch_meetings.run(beverly, FeedAndFiles(both), tmp_path, now=at(13))
    store = load_store(tmp_path)
    assert [m.get("agenda_url") for m in store.values()] == [None, None]
    # The copy saved the day before is kept.
    assert len(store["ical-55000001"]["agendas"]) == 1


def test_a_held_back_file_another_boards_meeting_links_isnt_the_archives(beverly, tmp_path):
    from pipeline import document_archive
    beverly["meetings"].pop("agenda_center")
    committees = ["School Committee Curriculum, Instruction and Student Life Subcommittee",
                  "School Committee Finance and Facilities Subcommittee"]
    beverly["ical_meetings"].update(board="School Committee", committees=committees, since="2026-12-01")
    beverly["ical_meetings"].pop("bodies")
    drive = "https://drive.google.com/file/d/1Gd18OFeiLBf4CIJnAi7UgnjiT5nCk5h0/view?usp=sharing"

    def event(time, uid, title):
        return [f"DTSTART;TZID=America/New_York:20261216T{time}", f"UID:{uid}@www.beverlyschools.org",
                f"SUMMARY:{title}", f'DESCRIPTION:<a href="{drive}">2026 12 16 Agenda</a>']

    curriculum = event("180000", "55000001", "Curriculum\\, Instruction & Student Life Meeting")
    download = "https://drive.google.com/uc?export=download&id=1Gd18OFeiLBf4CIJnAi7UgnjiT5nCk5h0"
    fetch_meetings.run(beverly, FeedAndFiles(feed(curriculum), {download: 403}), tmp_path, now=at(12))
    assert load_store(tmp_path)["ical-55000001"]["unavailable_links"]
    both = feed(curriculum, event("190000", "55000002", "Finance & Facilities Meeting"))
    fetch_meetings.run(beverly, FeedAndFiles(both), tmp_path, now=at(20))
    store = load_store(tmp_path)
    assert not store["ical-55000001"].get("unavailable_links")
    assert document_archive.wanted(store, "2026-12-01", "2026-12-20") == []
