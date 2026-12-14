"""Tests for the meetings pipeline, run offline against saved city pages."""

import hashlib
import io
import json
import zipfile
from datetime import datetime

import pytest

from conftest import FETCHED_AT, FIXTURES
from fakes import FakeCityClient, FakeResponse, convert_with_another_fpdf2
from pipeline import civicplus, fetch_meetings, listings, meeting_names, meeting_store
from pipeline.http import FetchError
from pipeline.config import load_config

BASE = "https://www.gloucester-ma.gov"


@pytest.mark.parametrize("title, expected", [
    ("6:00 PM Human Rights Commission", ("Human Rights Commission", "Human Rights Commission", "scheduled", False)),
    ("6:00 PM Licensing Board Special Meeting", ("Licensing Board Special Meeting", "Licensing Board", "scheduled", True)),
    ("Board of Health Meeting, 5:30 PM", ("Board of Health Meeting", "Board of Health", "scheduled", False)),
    ("CANCELLED - 6:00 PM Planning Board", ("Planning Board", "Planning Board", "cancelled", False)),
    ("6:30 PM Joint Special City Council & Planning Board Meeting",
     ("Joint Special City Council & Planning Board Meeting", "Joint City Council & Planning Board", "scheduled", True)),
])
def test_parse_title(title, expected):
    t = civicplus.parse_title(title)
    assert (t["title"], t["body"], t["status"], t["special"]) == expected


# A city's calendars can write each meeting's date, or who else it's posted for, into its name.
@pytest.mark.parametrize("title, body", [
    ("Planning Board Meeting, December 17, 2026", "Planning Board"),
    ("Board of Health Meeting 10/13/2026", "Board of Health"),
    ("Food Policy Council Meeting 10/5/2026", "Food Policy Council"),
    ("City Council Regular Meeting October 8, 2026", "City Council"),
    ("Affordable Housing Trust Meeting, November 16, 2026 ( from 10/6/2026 regular meeting)", "Affordable Housing Trust"),
    ("RESCHEDULED TO 10/21/2026 Commission on Disabilities Meeting", "Commission on Disabilities"),
    # A date without its year after a status word (Beverly's calendar, 2026-10-13).
    ("RESCHEDULED to 10-14-Beverly Regional Airport Commission Subcommittee on Mission Meeting",
     "Beverly Regional Airport Commission Subcommittee on Mission"),
    ("City Council Committee on Administration and Finance Co-posted with the Committee of the Whole, "
     "October 8, 2026", "City Council Committee on Administration and Finance"),
    ("City Council Committee on Ordinances, Licenses and Legal Affairs co-posted COW October 15, 2026",
     "City Council Committee on Ordinances, Licenses and Legal Affairs"),
    ("Tuesday, Oct. 6 Conservation Commission", "Conservation Commission"),
    ("Planning Board 2026-11-05", "Planning Board"),
    # A number that isn't a date stays: a ward, or a year in a board's own name.
    ("Ward 2 Neighborhood Association", "Ward 2 Neighborhood Association"),
    ("America 250 Committee", "America 250 Committee"),
])
def test_parse_title_leaves_dates_out_of_the_board(title, body):
    assert civicplus.parse_title(title)["body"] == body


# A time at the start or end of a name says when, not which board (Gloucester's calendar, 2026-11-08:
# "6:30 Licensing Board Meeting" was recorded under a board "6:30 Licensing Board"), however it's written.
@pytest.mark.parametrize("title, body", [
    ("6:30 Licensing Board Meeting", "Licensing Board"),
    ("6:30pm - Licensing Board", "Licensing Board"),
    ("6 PM Licensing Board", "Licensing Board"),
    ("10:00 a.m. Planning Board", "Planning Board"),
    ("November 9, 2026 Gloucester Schools Building & Finance Subcommittee Meeting",
     "Gloucester Schools Building & Finance Subcommittee"),
    ("November 9, 2026 6:30 PM Licensing Board Meeting", "Licensing Board"),
    ("Planning Board, 7:00 PM", "Planning Board"),
    ("City Council at 7 pm", "City Council"),
    # A number that isn't a time stays.
    ("Ward 6 Neighborhood Association", "Ward 6 Neighborhood Association"),
    ("Route 128 Committee", "Route 128 Committee"),
    ("Committee of 100", "Committee of 100"),
    ("6 Amenities Board", "6 Amenities Board"),
])
def test_a_time_isnt_part_of_the_board(title, body):
    assert civicplus.parse_title(title)["body"] == body
    # The other platforms' names too (meeting_names.parse_name, through board_part).
    assert meeting_names.parse_name(title)["body"] == body


# Town Meeting is a board, "Meeting" and all; the words before it say which session (Sutton's calendar listed
# its fall session as "Annual Fall Town Meeting", recorded under a board "Annual Fall Town").
@pytest.mark.parametrize("title, body, special", [
    ("Town Meeting", "Town Meeting", False),
    ("Special Town Meeting", "Town Meeting", True),
    ("Annual Fall Town Meeting", "Town Meeting", False),
    ("Annual Spring Town Meeting", "Town Meeting", False),
    ("Fall Town Meeting", "Town Meeting", False),
    ("Spring Town Meeting", "Town Meeting", False),
    ("Adjourned Annual Town Meeting", "Town Meeting", False),
    ("October Special Town Meeting", "Town Meeting", True),
    ("2026 Annual Town Meeting", "Town Meeting", False),
    ("TOWN MEETING", "Town Meeting", False),
    ("CANCELLED - Special Town Meeting", "Town Meeting", True),
    ("7:00 PM Annual Town Meeting", "Town Meeting", False),
    ("Annual Town Meeting - Night 2", "Town Meeting", False),
    ("Annual Fall Town Meeting (Continued)", "Town Meeting", False),
    ("Special Town Meeting #2", "Town Meeting", True),
    ("Annual Town Meeting, Night 2", "Town Meeting", False),
    ("Second Special Town Meeting", "Town Meeting", True),
    ("2nd Special Town Meeting", "Town Meeting", True),
    ("Open Town Meeting", "Town Meeting", False),
    ("First Session of Annual Town Meeting (Deliberative Session)", "Town Meeting", False),
    ("Adjourned Session of the Annual Town Meeting", "Town Meeting", False),
    ("Representative Town Meeting", "Representative Town Meeting", False),
    ("Special Representative Town Meeting", "Representative Town Meeting", True),
    # The town's name stays, for identity.board_key to compare without it.
    ("Sutton Annual Town Meeting", "Sutton Town Meeting", False),
    # Other names keep the rules they had.
    ("Town Council Meeting", "Town Council", False),
    ("Town Meeting Day", "Town Meeting Day", False),
    ("Town Meeting Day 2026", "Town Meeting Day 2026", False),
    ("Downtown Meeting", "Downtown", False),
])
def test_town_meeting_is_a_board_whichever_session(title, body, special):
    parsed = civicplus.parse_title(title)
    assert (parsed["body"], parsed["special"]) == (body, special)
    # The other platforms' names too (meeting_names.parse_name).
    named = meeting_names.parse_name(title)
    assert (named["body"], named["special"]) == (body, special)


# What follows a colon isn't the board's name (Waltham's calendar), unless it names one of its committees.
@pytest.mark.parametrize("title, body", [
    ("Waltham School Committee: FY28 Budget Workshop", "Waltham School Committee"),
    ("Planning Commission Public Hearing: plan amendment", "Planning Commission"),
    ("Conservation Commission: Rapid Response Subcommittee", "Conservation Commission Rapid Response Subcommittee"),
    # "Agenda" doesn't end a board's name either (Beverly's calendar).
    ("Human Rights Committee Meeting Agenda", "Human Rights Committee"),
    # A time's colon isn't one.
    ("Board of Health Meeting, 5:30 PM", "Board of Health"),
    ("6:00 PM Licensing Board", "Licensing Board"),
])
def test_parse_title_leaves_what_follows_a_colon_out_of_the_board(title, body):
    assert civicplus.parse_title(title)["body"] == body


# What a clerk writes about the posting rather than the board (Needham's calendar, 2026): that the agenda was
# revised, how the meeting is held, that the listing is its notice, or the month. None of it is the board's.
@pytest.mark.parametrize("title, body", [
    ("REVISED - SELECT BOARD - REGULAR MEETING (HYBRID)", "Select Board"),
    ("Second Revised - Park and Recreation Commission (hybrid)", "Park and Recreation Commission"),
    ("REVISED AGENDA FOR Needham Commission on Disabilities", "Needham Commission on Disabilities"),
    ("Revised Board of Health", "Board of Health"),
    ("Select Board & Park and Recreation Commission Appointment Subcommittee(revised 8/25/26",
     "Select Board & Park and Recreation Commission Appointment Subcommittee"),
    ("Taxation Aid Committee/ Property Tax Assistance Committee (Hybrid)- REVISED 5/20/2026",
     "Taxation Aid Committee/ Property Tax Assistance Committee"),
    ("PARK AND RECREATION COMMISSION - HYBRID - Revised Agenda11/13/26", "Park and Recreation Commission"),
    ("SELECT BOARD AGENDA - Special Meeting", "Select Board"),
    ("SELECT BOARD AGENDA Special Meeting", "Select Board"),
    ("PARK and RECREATION COMMISSION", "Park and Recreation Commission"),
    ("Norfolk County Conservation District Public Meeting", "Norfolk County Conservation District"),
    ("NEEDHAM HUMAN RIGHTS COMMITTEE- HYBRID", "Needham Human Rights Committee"),
    ("Solid Waste Disposal & Recycling Advisory Committee -Hybrid", "Solid Waste Disposal & Recycling Advisory Committee"),
    ("Needham School Committee Policy Subcommittee Virtual Meeting", "Needham School Committee Policy Subcommittee"),
    ("Conservation Commission Zoom Virtual Meeting Platform", "Conservation Commission"),
    ("Water and Sewer Rate Structure Committee Meeting Notice - Hybrid", "Water and Sewer Rate Structure Committee"),
    ("Board of Assessors Posting and Agenda - Hybrid", "Board of Assessors"),
    ("July 2026 Retirement Board Meeting - Hybrid", "Retirement Board"),
    # A dash within a word, a word that only starts like one of these, and Town Meeting stay.
    ("Town-Financed Community Housing Oversight Committee - Hybrid", "Town-Financed Community Housing Oversight Committee"),
    ("Remote Participation Study Committee", "Remote Participation Study Committee"),
    ("Annual Town Meeting - Virtual", "Town Meeting"),
    ("Charter Revision Committee", "Charter Revision Committee"),
    ("Planning Board Revised Agenda October 1, 2026", "Planning Board"),
    ("Third Revised - Board of Health", "Board of Health"),
    ("Personnel Subcommittee Online Meeting", "Personnel Subcommittee"),
    ("Finance Committee - Remote Only", "Finance Committee"),
    # A dash set off on one side, but not before how the meeting is held, a word at the start that
    # only says how some meet, and one at the end that isn't followed by "Meeting", are the board's.
    ("Water- Sewer Commission", "Water- Sewer Commission"),
    ("Pre- K Advisory Council", "Pre- K Advisory Council"),
    ("Online Learning Advisory Committee", "Online Learning Advisory Committee"),
    ("Virtual Learning Academy Board", "Virtual Learning Academy Board"),
    ("Digital Equity Online", "Digital Equity Online"),
    ("Committee on Remote", "Committee on Remote"),
    ("Planning Board (in person) and (online", "Planning Board and (online"),
    # A board named by an acronym stays in capitals.
    ("BIDA Meeting", "BIDA"),
    ("EVERSOURCE GAS - King St.", "EVERSOURCE GAS"),
])
def test_parse_title_leaves_the_postings_words_out_of_the_board(title, body):
    assert civicplus.parse_title(title)["body"] == body


def test_a_cancellation_is_a_status():
    parsed = civicplus.parse_title("Cancellation: Finance Committee")
    assert (parsed["body"], parsed["status"]) == ("Finance Committee", "cancelled")
    assert civicplus.parse_title("CANCELLATION - Conservation Commission")["status"] == "cancelled"
    # Not where it's the subject.
    for title in ("Hearing on Cancellation of Easement", "Licensing Board - License Cancellation: Joe's Pub",
                  "Conservation Commission - Order of Conditions Cancellation - 5 Elm St",
                  "Tax Title Cancellation - Public Hearing"):
        assert civicplus.parse_title(title)["status"] == "scheduled", title
    # The other platforms' names too (meeting_names.parse_name).
    assert meeting_names.parse_name("Cancellation: Finance Committee")["status"] == "cancelled"


@pytest.mark.parametrize("value, expected", [
    ("06:00 PM - 11:59 PM", ("18:00", None)),       # CivicPlus default end time means "not given"
    ("06:30 PM - 08:30 PM", ("18:30", "20:30")),
    ("12:00 AM - 11:59 PM", (None, None)),           # all-day event
    ("6:00 P.M. - 8:30 p. m.", ("18:00", "20:30")),
    ("6 PM - 8 PM", ("18:00", "20:00")),             # a time without minutes
    ("Traffic Board - 4 PM", (None, "16:00")),       # each part is a time and nothing else
    ("", (None, None)),
])
def test_parse_times(value, expected):
    assert civicplus.parse_times(value) == expected


def test_parse_calendar_feed():
    events = civicplus.parse_calendar_feed((FIXTURES / "civicplus_calendar.xml").read_bytes(), BASE)
    assert len(events) == 21
    hrc = next(e for e in events if e["id"] == "12928")
    assert hrc["date"] == "2026-09-28"
    assert hrc["start_time"] == "18:00"
    assert hrc["source_url"] == f"{BASE}/Calendar.aspx?EID=12928"


def test_parse_event_page():
    details = civicplus.parse_event_page((FIXTURES / "civicplus_event.html").read_text(), BASE)
    assert details == {
        "agenda_url": f"{BASE}/Archive.aspx?ADID=20124",
        "agenda_id": "20124",
        "start": "2026-09-28T18:00:00",
        "location_name": "City Council Committee Room",
        "address": "9 Dale Ave, 1st Floor, Gloucester, MA 01930",
        "remote_url": "https://gloucester-ma-gov.zoom.us/j/86129893412",
    }


@pytest.mark.parametrize("href, kept", [
    ("https://gloucester-ma-gov.zoom.us/j/86129893412", "https://gloucester-ma-gov.zoom.us/j/86129893412"),
    ("https://us02web.zoom.us/webinar/register/WN_abc", "https://us02web.zoom.us/webinar/register/WN_abc"),
    ("/1183/Traffic-Operations-Committee", None),
    ("https://www.concordnh.gov/Archive.aspx?AMID=40", None),
    ("https://www.youtube.com/@CityofConcordNH/streams", None),
    ("https://zoom.us.example.com/j/1", None),
])
def test_parse_event_page_keeps_only_zoom_links(href, kept):
    page = f'<a id="ctl00_lnkLink" href="{href}">Link</a>'
    assert civicplus.parse_event_page(page, BASE).get("remote_url") == kept


def test_parse_event_page_without_agenda():
    assert civicplus.parse_event_page("<html><body>No details</body></html>", BASE) == {}


@pytest.fixture
def config():
    return load_config("gloucester")


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def test_run_keeps_meetings_and_skips_community_events(config, tmp_path):
    status = fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    titles = {m["title"] for m in store.values()}
    assert "The Backyard Growcery" not in titles
    assert "Community Safety Day" not in titles
    assert "Planning Board" in titles
    assert status["new_meetings"] == len(store) == 17
    assert status["errors"] == []


def test_run_saves_agenda_once(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    agenda = load(tmp_path)["12928"]["agendas"][0]
    saved = tmp_path / "meetings" / "agendas" / agenda["file"]
    assert saved.read_bytes().startswith(b"%PDF")
    assert agenda["has_text"] is False  # the city's agendas are scanned images
    assert agenda["original_filename"] == "September 28 2026.pdf"

    # Two days before the meeting, the agenda is downloaded again, and the same file isn't saved twice.
    second = FakeCityClient()
    fetch_meetings.run(config, second, tmp_path, now=FETCHED_AT)
    assert any("Archive.aspx?ADID=20124" in u for u in second.urls)
    assert len(load(tmp_path)["12928"]["agendas"]) == 1
    assert "history" not in load(tmp_path)["12928"]


def test_agenda_isnt_downloaded_again_before_the_recheck_days(config, tmp_path, monkeypatch):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    monkeypatch.setattr(fetch_meetings, "AGENDA_RECHECK_DAYS", 1)  # the meeting is two days off
    second = FakeCityClient()
    fetch_meetings.run(config, second, tmp_path, now=FETCHED_AT)
    assert not any("Archive.aspx" in u for u in second.urls), "agenda should not be downloaded again"


def test_agenda_revised_under_the_same_adid_is_a_new_version(config, tmp_path):
    # Gloucester replaced its City Council agenda of 2026-11-24 the day before, under the same ADID.
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    first = load(tmp_path)["12928"]["agendas"][0]
    revised = FakeCityClient()
    revised.agenda += b"\n% REVISED\n"
    fetch_meetings.run(config, revised, tmp_path, now=FETCHED_AT.replace(day=27))
    m = load(tmp_path)["12928"]
    new = m["agendas"][-1]
    assert [a["id"] for a in m["agendas"]] == ["20124", new["id"]]
    assert new["id"].startswith("20124-") and new["revision_of"] == "20124" and new["sha256"] != first["sha256"]
    assert (tmp_path / "meetings" / "agendas" / new["file"]).read_bytes().endswith(b"% REVISED\n")
    assert (tmp_path / "meetings" / "agendas" / first["file"]).exists()  # the first version is kept
    assert {"field": "agenda", "old": "20124", "new": new["id"]}.items() <= m["history"][-1].items()

    # The revision, downloaded again unchanged, isn't saved again.
    again = FakeCityClient()
    again.agenda = revised.agenda
    fetch_meetings.run(config, again, tmp_path, now=FETCHED_AT.replace(day=27))
    assert len(load(tmp_path)["12928"]["agendas"]) == 2


def test_run_records_revised_agenda(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    revised = (FIXTURES / "civicplus_event.html").read_text().replace("ADID=20124", "ADID=20200")
    fetch_meetings.run(config, FakeCityClient(event_page=revised), tmp_path, now=FETCHED_AT.replace(day=27))
    m = load(tmp_path)["12928"]
    assert [a["id"] for a in m["agendas"]] == ["20124", "20200"]
    assert {"field": "agenda", "old": "20124", "new": "20200"}.items() <= m["history"][-1].items()


class Stored:
    """A documents store that keeps what's put in it."""
    def __init__(self):
        self.files = {}

    def put(self, folder, name, content):
        self.files[f"{folder}/{name}"] = content

    def get(self, folder, name):
        if f"{folder}/{name}" not in self.files:
            raise FileNotFoundError(f"{folder}/{name}")
        return self.files[f"{folder}/{name}"]


class Serves:
    """A client that serves one file for the agenda, or fails."""
    def __init__(self, content=None, error=None):
        self.content, self.error = content, error

    def get(self, url):
        if self.error:
            raise self.error
        return FakeResponse(self.content)


def word_file(text: str, extra: bytes = b"") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
        if extra:
            z.writestr("docProps/core.xml", extra)  # saved again: other bytes, the same text
    return out.getvalue()


AGENDA = {"agenda_id": "20291", "agenda_url": f"{BASE}/Archive.aspx?ADID=20291"}
PDF_A, PDF_B = b"%PDF-1.7 first", b"%PDF-1.7 revised"


def recheck(meeting, content=None, error=None, day=23, store=None):
    store = Stored() if store is None else store
    fetch_meetings.fetch_agenda(Serves(content, error), meeting, AGENDA, store, f"2026-11-{day}T09:00:00-05:00", recheck=True)
    return store


def test_an_agenda_put_back_is_the_latest_again():
    m = {"date": "2026-11-24"}
    recheck(m, PDF_A, day=20)
    recheck(m, PDF_B, day=22)
    stored = recheck(m, PDF_A)
    assert [a["id"] for a in m["agendas"]] == [f"20291-{hashlib.sha256(PDF_B).hexdigest()[:8]}", "20291"]
    assert m["agendas"][-1]["fetched_at"].startswith("2026-11-23") and m["agendas"][-1]["first_fetched_at"].startswith("2026-11-20")
    assert m["history"][-1]["new"] == "20291" and stored.files == {}  # nothing saved again
    # Combined with another listing, the agenda put back is still the latest (listings.combine).
    other = {"id": "agendacenter-1", "source": "agendacenter", "date": "2026-11-24", "slug": "b", "agendas": []}
    combined = listings.combine([{**m, "id": "12357", "slug": "a"}, other], "the same meeting")
    assert combined["agendas"][-1]["sha256"] == hashlib.sha256(PDF_A).hexdigest()


def test_a_word_agenda_saved_again_with_the_same_text_isnt_a_revision():
    m = {"date": "2026-11-24"}
    recheck(m, word_file("City Council agenda"), day=20)
    recheck(m, word_file("City Council agenda", b"<modified>2026-11-23</modified>"))
    assert len(m["agendas"]) == 1 and "history" not in m


def test_a_word_agenda_converted_again_by_another_fpdf2_isnt_a_revision(monkeypatch):
    """A new fpdf2 writes the same text as other bytes: the agenda's text is the same, so it's the same agenda."""
    m, store = {"date": "2026-11-24"}, Stored()
    recheck(m, word_file("City Council agenda"), day=20, store=store)
    saved = dict(store.files)
    convert_with_another_fpdf2(monkeypatch)
    recheck(m, word_file("City Council agenda"), day=22, store=store)
    assert len(m["agendas"]) == 1 and "history" not in m and store.files == saved
    # Its text changed: a revision.
    recheck(m, word_file("City Council agenda, amended"), store=store)
    assert len(m["agendas"]) == 2 and m["history"][-1]["field"] == "agenda"
    # Its saved copy can't be read: taken as changed, as before.
    monkeypatch.undo()
    store.files.clear()
    recheck(m, word_file("City Council agenda, amended"), day=24, store=store)
    assert len(m["agendas"]) == 3


@pytest.mark.parametrize("error", [FetchError("503 from the city"), None])
def test_a_failed_recheck_keeps_the_saved_agenda(error):
    m = {"date": "2026-11-24"}
    recheck(m, PDF_A, day=20)
    # A server error, or a page in place of the file (None: HTML served), isn't an error, and changes nothing.
    recheck(m, b"<html>not found</html>" if error is None else None, error=error)
    assert len(m["agendas"]) == 1 and "history" not in m


def test_a_first_download_that_fails_is_still_an_error():
    with pytest.raises(FetchError):
        recheck({"date": "2026-11-24"}, b"<html>not found</html>")


def test_run_records_changes_and_keeps_links_stable(data_dir):
    store = load(data_dir)  # built by conftest: second run cancels one meeting and drops another
    licensing = store["12963"]
    assert licensing["status"] == "cancelled"
    assert licensing["history"][0]["field"] == "status"
    assert licensing["slug"] == "2026-09-28-licensing-board"
    arts = store["12172"]
    assert arts["listed"] is False
    assert arts["history"][0] == {"at": "2026-09-27T12:00:00-04:00", "field": "listed", "old": True, "new": False}


def test_a_status_read_again_from_the_same_name_isnt_a_change():
    """The city's listing names the meeting as before: a status read differently from it is Publick's
    reading, not the city's change (#170)."""
    name = "Port Authority Meeting - Special Meeting, in place of the regular meeting that was canceled"
    meeting = {"posted_title": name, "title": "Port Authority Meeting - Special Meeting", "status": "cancelled"}
    meeting_store.merge(meeting, {"posted_title": name, "title": name, "status": "scheduled"}, "2026-10-28", track=True)
    assert meeting["status"] == "scheduled" and meeting["title"] == name and "history" not in meeting
    meeting_store.merge(meeting, {"posted_title": "CANCELED - " + name, "status": "cancelled"}, "2026-10-29", track=True)
    assert [h["field"] for h in meeting["history"]] == ["status"]


def test_run_does_not_recheck_past_meetings(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    later = FakeCityClient()
    fetch_meetings.run(config, later, tmp_path, now=datetime(2026, 10, 6, 12, tzinfo=FETCHED_AT.tzinfo))
    checked = {u.split("EID=")[1] for u in later.urls if "EID=" in u}
    past = {m["id"] for m in load(tmp_path).values() if m["date"] < "2026-10-06"}
    assert checked and not checked & past


def test_placeholder_location_is_dropped():
    page = (FIXTURES / "civicplus_event.html").read_text().replace("City Council Committee Room", "Event Location")
    assert "location_name" not in civicplus.parse_event_page(page, BASE)


def test_an_alias_matches_without_a_trailing_meeting_or_agenda():
    """Beverly's alias for "Public Services/Committee of the Whole Meeting Agenda", written as the parser
    once read the name, still matches it as the parser reads it now, without "Meeting Agenda"."""
    aliases = {"Public Services/Committee of the Whole Meeting Agenda": "City Council Public Services Committee"}
    for name in ("Public Services/Committee of the Whole", "Public Services/Committee of the Whole Meeting Agenda"):
        assert fetch_meetings.normalize_body(name, aliases) == "City Council Public Services Committee"
    assert fetch_meetings.normalize_body("Public Services", aliases) == "Public Services"


@pytest.mark.parametrize("settings, title, kept", [
    ({"boards_only": True}, "Affordable Housing Trust", True),
    ({"boards_only": True}, "Coastal Stream Team Meeting", True),
    ({"boards_only": True}, "Fall Town Meeting", True),
    ({"boards_only": True}, "Public Meeting for ZBA", True),
    ({"boards_only": True}, "Capital Projects Committeee", True),
    ({"boards_only": True}, "Halloween Parade", False),
    # Community events whose titles have a broader word for an organization.
    ({"boards_only": True}, "Recreation Department Egg Hunt", False),
    ({"boards_only": True}, "Historical Association Lecture", False),
    ({"boards_only": True}, "Book Group", False),
    # A town's include_pattern adds its own names to the engine's words.
    ({"boards_only": True, "include_pattern": r"\bbeautify londonderry\b"}, "Beautify Londonderry", True),
    ({"boards_only": True, "include_pattern": r"\bbeautify londonderry\b"}, "Planning Board", True),
    ({"boards_only": True, "exclude_pattern": r"\bopen house\b"}, "Planning Board Open House", False),
    # Without boards_only, include_pattern alone decides, as before.
    ({"include_pattern": r"\bbeautify londonderry\b"}, "Planning Board", False),
    ({}, "Halloween Parade", True),
])
def test_boards_only_keeps_titles_naming_a_body(settings, title, kept):
    assert fetch_meetings.matches(settings, title) is kept
