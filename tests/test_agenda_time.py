"""The start time an agenda gives on its first page (pipeline/agenda_time.py), said beside the listing's where the two
differ: on the meeting page, in the feed, the calendar, the open data export and the meetings server, and counted for
the run record. The headings here are from towns' posted agendas, as their text is read."""

import json
import shutil
from datetime import date

import pytest

from pipeline import agenda_time, build_site, i18n, meeting_calendar, meetings_query
from pipeline.i18n import _

# Worcester's City Council agenda for December 15, 2026 (PrimeGov), whose listing gives 6:30 PM: the time is on a
# line of its own, below the members' names.
WORCESTER = """CITY OF WORCESTER
Tuesday, December 15, 2026
AGENDA OF THE CITY COUNCIL
AT-LARGE COUNCILORS
Morris A. Bergman
Khrystian E. King
CITY MANAGERCITY CLERK
MAYOR
Joseph M. Petty
 6:00 P.M.
Esther Howland (South) Chamber
www.worcesterma.gov
City Hall - 455 Main Street  Worcester, Massachusetts
To request a reasonable accommodation or interpretation or to submit
written comments or questions in advance of the meeting, please contact
the City Clerk's office by email at clerk@worcesterma.gov. Please note that
interpretation requests must be received no later than 48 hours in advance
of the meeting.
PLEDGE OF ALLEGIANCE"""


@pytest.mark.parametrize("text, day, time", [
    (WORCESTER, "2026-12-15", "18:00"),
    # Beside the date, on its line or the next, with "at", "@", "–" or a comma between.
    ("City of Biddeford\nCity Council\nDecember 15, 2026 at 6:00 PM\nCity Hall Council Chambers", "2026-12-15", "18:00"),
    ("DOWNTOWN PARKING ADVISORY COMMITTEE\nThursday, December 17, 2026 – 5:30 PM\nCity Hall – Council Chambers",
     "2026-12-17", "17:30"),
    ("GLOUCESTER SCHOOL COMMITTEE MEETING\nWEDNESDAY, December 16, 2026\n6:00 pm\nGloucester High School", "2026-12-16",
     "18:00"),
    # The time before the date.
    ("TRAFFIC AUTHORITY\n\nREGULAR MEETING AGENDA\n\n5:30 PM, DECEMBER 14, 2026\n\n", "2026-12-14", "17:30"),
    ("Committee/Board:  Everett Arena Advisory Committee Meeting\n\nDate/Time:   8:00 AM Tuesday, December 15, 2026",
     "2026-12-15", "08:00"),
    # Given as the meeting's time.
    ("MEETING NOTICE\nSCHOOL COMMITTEE AGENDA\nDATE: December 14, 2026\nTIME: 6:00 PM\nLOCATION: Fifield Room",
     "2026-12-14", "18:00"),
    # Its call to order, after an executive session's time, which isn't taken.
    ("Derry Municipal Center 3rd Floor Meeting Room\nDecember 15, 2026\n6:45 PM Non-Public Session- RSA 91-A:3, II\n"
     "7:00 PM Call to order –", "2026-12-15", "19:00"),
    # A range's start, not its end.
    ("Cemeteries Advisory Committee\nTuesday, 15 December 2026 from 5:30pm to 7:00pm\nCity Hall", "2026-12-15", "17:30"),
    # On the line after the date, with words naming the meeting.
    ("Board of Selectmen\nDecember 15, 2026\n7:00 PM Regular Meeting", "2026-12-15", "19:00"),
    ("Board of Selectmen\nDecember 15, 2026\n7:00 PM Open Session", "2026-12-15", "19:00"),
    # A laid-out agenda's Markdown.
    ("# CITY OF MALDEN\n\nTuesday, December 15, 2026 · 7:00 PM · City Council Chambers", "2026-12-15", "19:00"),
])
def test_the_time_the_heading_gives_for_the_meeting(text, day, time):
    assert agenda_time.start_time(text, day) == time


@pytest.mark.parametrize("text, day", [
    # Only a range's end has a.m. or p.m.: "7:00 - 9:00 p.m.", "from 7 – 7:30pm".
    ("Board of Health\nAGENDA\nDecember 15, 2026\n7:00 - 9:00 p.m.\nHybrid Meeting", "2026-12-15"),
    ("Date: Tuesday, January 19, 2027 from 7 – 7:30pm\nLocation: Derry Municipal Center", "2027-01-19"),
    # Office hours over two lines, alone on the second.
    ("License Commission\nThursday, December 17, 2026\nCONTACT\n• Hours: 8:30 a.m. –\n5:00 p.m.\n• Phone", "2026-12-17"),
    # A clerk's received stamp, a posting time, a deadline, a broadcast, the next meeting: none the meeting's.
    ("CITY CLERK\nGLOUCESTER, MA\n2026 DEC 10 PM 1:09\nBoard of Commissioners of Trust Funds Agenda\n"
     "Thursday, December 17, 2026", "2026-12-17"),
    ("HOLYOKE GAS & ELECTRIC COMMISSION MEETING     Posted: 12/11/2026 at 3:03 p.m.\nDate: Tuesday, December 15, 2026",
     "2026-12-15"),
    ("ZONING BOARD OF APPEALS\nThursday, December 17, 2026\nwritten comments may be sent to the clerk by 3:00pm on the "
     "date of the meeting", "2026-12-17"),
    ("Police Commission\nTuesday, December 15, 2026\non Town Meeting TV the Wednesday after the meeting, starting at "
     "8:00 pm and", "2026-12-15"),
    ("Retirement Board\nDecember 16, 2026\nNext Meeting: Monday, January 11, 2027 @ 9:00 AM", "2026-12-16"),
    # A public forum's time certain, apart from the meeting's start.
    ("City Council\nMonday, December 14, 2026\n2. Public Forum: Time Certain: 6:30 pm", "2026-12-14"),
    # The heading is another meeting's: its date isn't the meeting's.
    ("ARCHITECTURAL DESIGN REVIEW COMMITTEE\nMay 5, 2026, 8:30 a.m.\nCity Council Chambers", "2026-12-15"),
    # Stamps dated the meeting's day: amended, revised, printed, prepared, updated, posted.
    ("PLANNING BOARD\nAGENDA\nDecember 15, 2026\nAmended 12/15/2026 9:12 AM", "2026-12-15"),
    ("PLANNING BOARD\nDecember 15, 2026\nRev. 12/15/26 9:12am", "2026-12-15"),
    ("PLANNING BOARD\nPrinted 12/15/2026 9:12 AM", "2026-12-15"),
    ("Date Prepared: December 15, 2026 9:00 AM", "2026-12-15"),
    ("Updated: December 15, 2026 10:05 AM", "2026-12-15"),
    ("Meeting Date: December 15, 2026\nPosting Time: 9:00 AM", "2026-12-15"),
    ("Posted\n12/15/2026\n3:15 PM", "2026-12-15"),
    ("December 15, 2026\nRECEIVED\n10:42 AM", "2026-12-15"),
    # Another event named on the line above the time, or on its own line.
    ("December 15, 2026\nSite Visit\nTime: 4:00 PM", "2026-12-15"),
    ("December 15, 2026\nEXECUTIVE SESSION\nTime: 5:30 PM", "2026-12-15"),
    ("December 15, 2026\n5:00 PM Holiday Ceremony", "2026-12-15"),
    ("Holiday Tree Lighting 5:00 PM\nDecember 15, 2026", "2026-12-15"),
    # Two meetings, one after the other, each with its time: no one start.
    ("December 15, 2026\n6:30 PM Committee of the Whole\n7:00 PM City Council", "2026-12-15"),
    ("December 15, 2026\n5:00 PM Swearing-In Ceremony\n6:00 PM Regular Meeting", "2026-12-15"),
    # An item's time alone on a line, once the items have begun.
    ("December 15, 2026\nTown Hall\n1. Call to order\n2. Pledge\n3. Public Hearing: Liquor license\n7:15 PM",
     "2026-12-15"),
    # Two times given for the meeting: no clear one.
    ("Board of Public Education\nTuesday, December 15, 2026 at 5:00 PM\nTIME: 6:00 PM", "2026-12-15"),
    # No time at all, or none in the heading.
    ("Planning Board\nTuesday, December 15, 2026\nCity Hall", "2026-12-15"),
    ("Planning Board\nTuesday, December 15, 2026\n" + "x " * agenda_time.OPENING + "\nTIME: 6:00 PM", "2026-12-15"),
    ("", "2026-12-15"),
    (None, "2026-12-15"),
])
def test_no_time_where_the_heading_gives_none_for_the_meeting_s_opening(text, day):
    assert agenda_time.start_time(text, day) is None


def test_a_listing_s_time_is_differed_from_only_where_the_heading_doesn_t_give_it():
    assert agenda_time.differs(WORCESTER, "2026-12-15", "18:30") == "18:00"
    assert agenda_time.differs(WORCESTER, "2026-12-15", "18:00") is None
    assert agenda_time.differs(WORCESTER, "2026-12-15", None) is None
    # Portland's Board of Public Education is listed at 6:00 PM: its heading gives an inauguration at 5:00 PM and the
    # business meeting at 6:00, so it doesn't contradict the listing.
    portland = ("Inauguration, Business Meeting & Executive Session Agenda\nTuesday, December 15, 2026 at 5:00 PM\n"
                "Inauguration and reception at 5:00pm\nBusiness meeting and executive session starting at 6:00pm")
    assert agenda_time.start_time(portland, "2026-12-15") == "17:00"
    assert agenda_time.differs(portland, "2026-12-15", "18:00") is None


def listed(**fields):
    return {"id": "primegov-12985", "date": "2026-12-15", "start_time": "18:30", "from_agenda": False,
            "preview": {"plain_text": WORCESTER}, **fields}


def test_the_build_keeps_the_listing_s_time_and_the_agenda_s_beside_it():
    assert build_site.agenda_start(listed()) == "18:00"
    assert build_site.agenda_start(listed(preview={"transcript": WORCESTER, "plain_text": ""})) == "18:00"
    # Nothing to set beside: no listed time, a time taken from the agenda itself, no saved text.
    assert build_site.agenda_start(listed(start_time=None)) is None
    assert build_site.agenda_start(listed(from_agenda=True)) is None
    assert build_site.agenda_start(listed(preview=None)) is None
    # An agenda's time in the middle of the night is most likely its typo.
    night = "Board of Canvassers Meeting\nTuesday, August 4, 2026\n3:00 AM\nPosted on July 31, 2026, at 11:00 PM"
    assert build_site.agenda_start(listed(date="2026-08-04", start_time="15:00", preview={"plain_text": night})) is None
    # Where the summary's model read the agenda's start time, the two must agree.
    assert build_site.agenda_start(listed(preview={"plain_text": WORCESTER, "start_time": "18:00"})) == "18:00"
    assert build_site.agenda_start(listed(preview={"plain_text": WORCESTER, "start_time": "18:30"})) is None
    assert build_site.agenda_start(listed(preview={"plain_text": WORCESTER, "start_time": ""})) == "18:00"


def test_a_correction_of_the_time_takes_its_place():
    m = {**listed(), "body": "City Council", "listed_time": None, "listed": True, "history": [], "listings": [],
         "agenda_start_time": "18:00"}
    build_site.apply_corrections([m], [{"meeting": "primegov-12985", "checked": "2026-12-13", "note": "The agenda says 6.",
                                        "start_time": "18:00"}])
    assert (m["start_time"], m["agenda_start_time"]) == ("18:00", None)


def test_the_calendar_says_the_agenda_s_time_and_keeps_the_listing_s(tmp_path):
    from test_meeting_calendar import BUILT, CONFIG, events, meeting
    path = tmp_path / "calendar.ics"
    meeting_calendar.write(path, [meeting("2026-11-10-city-council", "2026-11-10", start_time="18:30",
                                          agenda_start_time="18:00")],
                           CONFIG, "https://worcester-ma.publick.org", BUILT, format_time=build_site.format_time)
    event, = events(path.read_bytes().decode())
    assert event["DTSTART"] == "20261110T233000Z"
    assert event["DESCRIPTION"] == "The agenda gives 6:00 PM.\\nhttps://worcester-ma.publick.org/meetings/2026-11-10-city-council/"


def test_it_is_said_in_the_town_s_other_languages():
    with i18n.use("es"):
        assert build_site.format_time("17:30") and _("The agenda gives {time}.") == "La agenda dice {time}."
        assert _("The agenda gives %(time)s.") == "La agenda dice %(time)s."
        assert _("Listed for {listed}; the agenda gives {time}.") == "El listado dice {listed}; la agenda dice {time}."


def test_the_run_record_counts_the_upcoming_meetings_whose_agenda_differs():
    def row(id, day, agenda_start_time=None, summary=True, **fields):
        return {"id": id, "date": day, "start_time": "18:30" if id == "a" else "19:00", "status": "scheduled",
                "listed": True, "agenda_start_time": agenda_start_time,
                "agenda": {"sha256": id, "summary": {"headline": "..."} if summary else None}, **fields}
    export = {"built_at": "2026-12-13T07:00:00-05:00", "meetings": [
        row("a", "2026-12-15", "18:00"), row("b", "2026-12-16"),
        # Not counted: no agenda, an agenda with no summary (its text not read), cancelled, no longer listed, past.
        {**row("c", "2026-12-17"), "agenda": None}, row("e", "2026-12-17", summary=False),
        row("f", "2026-12-17", status="cancelled"), row("g", "2026-12-17", listed=False),
        row("d", "2026-12-01", "18:00"),
    ]}
    assert build_site.agenda_time_report(export) == {
        "agendas": 2, "differ": 1,
        "meetings": [{"id": "a", "date": "2026-12-15", "start_time": "18:30", "agenda_start_time": "18:00"}]}


def test_the_meetings_server_gives_it_beside_the_start_time():
    m = {"id": "primegov-12985", "date": "2026-12-15", "start_time": "18:30", "agenda_start_time": "18:00"}
    assert meetings_query._brief(m, date(2026, 12, 13))["agenda_start_time"] == "18:00"
    assert "agenda_start_time" not in meetings_query._brief({**m, "agenda_start_time": None}, date(2026, 12, 13))


def test_a_built_meeting_page_feed_calendar_and_export_give_it(tmp_path):
    """An upcoming meeting whose agenda's heading gives 5:30 P.M., listed at 6:00 PM."""
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    meetings = json.loads((data / "meetings" / "meetings.json").read_text())
    slug = "2026-10-05-city-council-ordinances-and-administration-committee"
    m = next(m for m in (meetings.values() if isinstance(meetings, dict) else meetings) if m["slug"] == slug)
    assert m["start_time"] == "18:00"
    path = data / "summaries" / f"{m['agendas'][-1]['sha256']}.json"
    record = json.loads(path.read_text())
    record["transcript"] = ("# City Council Ordinances and Administration Committee\n\nMonday, October 5, 2026\n\n"
                            "5:30 P.M.\n\nKyrouz Auditorium, City Hall\n\n" + record["transcript"])
    path.write_text(json.dumps(record))
    site = tmp_path / "site"
    build_site.build("gloucester", site, data_dir=data, now=BUILT_AT)
    page = (site / "meetings" / slug / "index.html").read_text()
    assert "The agenda gives 5:30 PM." in page and "6:00 PM" in page
    assert "Listed for 6:00 PM; the agenda gives 5:30 PM." in (site / "feed.xml").read_text()
    assert "The agenda gives 5:30 PM." in (site / "meetings" / "calendar.ics").read_text().replace("\r\n ", "")
    row = next(r for r in json.loads((site / "data" / "meetings.json").read_text())["meetings"] if r["id"] == m["id"])
    assert (row["start_time"], row["agenda_start_time"]) == ("18:00", "17:30")
    others = [r["id"] for r in json.loads((site / "data" / "meetings.json").read_text())["meetings"]
              if r.get("agenda_start_time") and r["id"] != m["id"]]
    assert others == []
