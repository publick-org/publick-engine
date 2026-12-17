"""A board's meetings from a page that links each meeting's documents: Methuen Public Schools'
table (Finalsite), Waltham Public Schools' list (ParentSquare SmartSites), Nashua's lines of
dates with their documents under them (Finalsite), Hamden Public Schools' tables with dates in
figures (ParentSquare SmartSites), Westbrook's table of links labelled only with their dates, and
Biddeford's columns, a board's each (both Apptegy), saved and trimmed: tests/fixtures/linkpage_*.html."""

import copy
import json
import re
import shutil
from datetime import datetime, timedelta
from urllib.parse import urlparse

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeLinkPage

from pipeline import (agenda_minutes, apptegy, build_site, fetch_page_meetings, finalsite, htmlfile, linkpage,
                      listing_guard, pdftext, sharpschool)
from pipeline.http import FetchError
from pipeline.meeting_store import load_store

NOW = datetime(2026, 10, 12, 7, 0, tzinfo=TZ)
DRIVE = "https://drive.google.com/file/d/{}/view?usp=sharing"


def methuen() -> dict:
    """[page_meetings] as Methuen's config has it."""
    return {"page_url": FakeLinkPage.METHUEN, "source_name": "Methuen Public Schools", "since": "2026-01-01",
            "body": "School Committee",
            "bodies": {"Policy Subcommittee": "School Committee Policy Subcommittee",
                       "Finance Subcommittee": "School Committee Finance Subcommittee",
                       "Joint Meeting - City Council": "Joint City Council and School Committee"}}


def waltham() -> dict:
    """[page_meetings] for Waltham's page: the Spanish agendas left out, and the agendas it names
    after their meetings ("June 10, 2026 Special Meeting") taken as agendas."""
    return {"page_url": FakeLinkPage.WALTHAM, "source_name": "Waltham Public Schools", "since": "2026-01-01",
            "body": "School Committee", "exclude_pattern": "Español",
            "agenda_pattern": r"\bagenda\b|special meeting|workshop|public hearing"}


def nashua() -> dict:
    """[page_meetings] for Nashua's Board of Education: its own page, and its Policy committee's.
    Only "Minutes" are the minutes: "Non-Public Minutes" are kept as a link."""
    return {"page_url": FakeLinkPage.NASHUA, "source_name": "Nashua School District", "since": "2026-01-01",
            "body": "Board of Education", "minutes_pattern": r"^\s*minutes\s*$",
            "pages": {FakeLinkPage.NASHUA_POLICY: "Board of Education Policy Committee"}}


FIXTURE = {FakeLinkPage.METHUEN: "linkpage_methuen.html", FakeLinkPage.WALTHAM: "linkpage_waltham.html",
           FakeLinkPage.NASHUA: "linkpage_nashua.html", FakeLinkPage.NASHUA_POLICY: "linkpage_nashua_policy.html"}


def parsed(settings: dict, url: str | None = None, board: str | None = None) -> tuple[dict, list]:
    url = url or settings["page_url"]
    found, unrecognized = linkpage.meetings((FIXTURES / FIXTURE[url]).read_text(encoding="utf-8"), url, settings, board)
    return {m["key"]: m for m in found}, unrecognized


@pytest.fixture
def district(config):
    town = copy.deepcopy(config)
    town["page_meetings"] = methuen()
    return town


def run(town, tmp_path, client=None, now=NOW):
    client = client or FakeLinkPage()
    status = fetch_page_meetings.run(town, client, tmp_path, now=now)
    return status, load_store(tmp_path), client


# ---- The page -------------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("2026-10-13", "2026-10-13"), ("2026-08-17*", "2026-08-17"), ("September 16, 2026 Minutes", "2026-09-16"),
    ("June 10 2026 Special Meeting Minutes", "2026-06-10"), ("Sept. 2, 2026 Agenda", "2026-09-02"),
    ("10/13/26", "2026-10-13"), ("9/8/26 Board of Education Meeting", "2026-09-08"), ("Minutes 9/8/2026", "2026-09-08"),
    # The first date in the text, whichever way it's written.
    ("10/13/26 Rescheduled from October 6, 2026", "2026-10-13"), ("October 6, 2026 (was 9/29/26)", "2026-10-06"),
    # Month, day and year (Winooski School District's labels).
    ("Agenda 10-14-2026 WSD Regular Board Meeting", "2026-10-14"), ("Minutes 9-9-2026 Regular Board Meeting", "2026-09-09"),
    ("Agenda 1-7-2026 WSD Special Board Meeting", "2026-01-07"),
    # Bristol Public Schools' minutes, dated in figures with dots.
    ("01.14.26 – Special BoE Meeting Minutes – APPROVED", "2026-01-14"),
    ("05.06.2026-Regular Board of Education Minutes – APPROVED", "2026-05-06"),
    ("03.18.26- Special BOE Meeting Minutes", "2026-03-18"),
])
def test_dates(value, expected):
    assert day_of(value) == expected


def day_of(value: str) -> str | None:
    found = linkpage.find_date(value)
    return found.day.isoformat() if found else None


def test_no_date():
    assert linkpage.find_date("October Additional Resources") is None
    assert linkpage.find_date("2026-02-30") is None
    # A day and month without a year, a fraction, or figures and slashes that aren't one date.
    for value in ("Rescheduled from 8/10", "1/2 day", "Policy 1/2/3/4", "13/1/26 Agenda"):
        assert linkpage.find_date(value) is None, value
    assert linkpage.find_date("Agenda 2-30-2026") is None


@pytest.mark.parametrize("value, expected", [
    # Not month, day and year: a two-digit year after dashes (on a page, as often a phone number's), a
    # phone number, part of a yyyy-mm-dd date, a file's version.
    ("Agenda 10-14-26", None), ("Call 802-655-6410", None), ("2026-10-14", "2026-10-14"), ("Budget v1.10-14-2026", None),
])
def test_figures_that_arent_a_month_day_and_year(value, expected):
    assert day_of(value) == expected
    # Not a date: a version number, or a date without its year.
    assert linkpage.find_date("Policy 6114.3 revised") is None and linkpage.find_date("Version 1.2.3.4") is None
    assert linkpage.find_date("13.02.26 Minutes") is None


ROCKPORT_MINUTES = "https://www.rpk12.org/minutes-and-resources-2"


def test_a_links_label_reads_a_date_with_spaces_and_a_short_year():
    """Rockport Public Schools labels its School Committee minutes "Minutes 10 21 26". A link's own
    label is read so, as its last words; a page's other text isn't, nor figures after another figure."""
    assert linkpage.label_date("Minutes 10 21 26").day.isoformat() == "2026-10-21"
    assert linkpage.label_date("October 21, 2026").day.isoformat() == "2026-10-21"
    # A year first is a date anywhere in a label that names its document, as the date reader takes it.
    assert linkpage.label_date("Minutes 2026 1 15 Draft").day.isoformat() == "2026-01-15"
    assert linkpage.find_date("Minutes 10 21 26") is None
    # Not figures after another figure, nor in a label that names no document, nor dashes with a short year.
    for value in ("Minutes Room 11 5 26 City Hall", "Minutes Ward 3 11 5 26", "Agenda 10-14-26", "Minutes 10 21 26 7",
                  "Policy 5 1 25", "Bus Route 3 4 26", "Report Card Grades 9 10 11", "10 21 26"):
        assert linkpage.label_date(value) is None, value
    # So a cell of "10 21 26" isn't a date that its column's heading would name.
    assert not linkpage.only_a_date("10 21 26")


def test_an_undated_document_under_a_dated_line_stays_its_meetings():
    """A link whose label ends in figures but names no document ("Policy 5 1 25") is still the
    document of the meeting of the dated line above it, not a meeting of its own."""
    page = """<p>October 21, 2026 School Committee Meeting</p>
<ul><li><a href="/files/agenda.pdf">Agenda</a></li><li><a href="/files/policy.pdf">Policy 5 1 25</a></li>
<li><a href="/files/grades.pdf">Report Card Grades 9 10 11</a></li></ul>"""
    found = linkpage.entries(page, ROCKPORT_MINUTES)
    assert [(e["date"], [link["text"] for link in e["links"]]) for e in found] == \
        [("2026-10-21", ["Agenda", "Policy 5 1 25", "Report Card Grades 9 10 11"])]


def test_a_list_of_links_labelled_with_spaced_dates():
    """Rockport Public Schools' Minutes and Resources page, as it lists a school year's documents:
    each meeting's slides and minutes, each link labelled with its meeting's date."""
    page = """<li class="ss-accordion-record"><h2>2026-2027</h2><div>
<p><a href="https://files.smartsites.parentsquare.com/12981/sc_meeting_slide_deck_10-7-26.pdf">SC Meeting Slide Deck 10 7 26</a></p>
<p><a href="https://files.smartsites.parentsquare.com/12981/2_minutes_10_7_26.pdf">Minutes 10 7 26</a></p>
<p><a href="https://files.smartsites.parentsquare.com/12981/sc_meeting_slide_deck_10-21-26.pdf">SC Meeting Slide Deck 10 21 26</a></p>
<p><a href="https://files.smartsites.parentsquare.com/12981/2_minutes_10_21_26.pdf">Minutes 10 21 26</a></p>
</div></li>"""
    settings = {"page_url": ROCKPORT_MINUTES, "source_name": "Rockport Public Schools", "since": "2026-07-01",
                "body": "School Committee", "exclude_pattern": r"\bslide deck\b"}
    found, unrecognized = linkpage.meetings(page, ROCKPORT_MINUTES, settings, None)
    assert not unrecognized
    minutes = {m["date"]: m["minutes_url"] for m in found}
    assert minutes == {"2026-10-07": "https://files.smartsites.parentsquare.com/12981/2_minutes_10_7_26.pdf",
                       "2026-10-21": "https://files.smartsites.parentsquare.com/12981/2_minutes_10_21_26.pdf"}


@pytest.mark.parametrize("value, expected", [
    ("Business Meeting 6:00 PM", "18:00"), ("Workshop, 6 p.m.", "18:00"), ("Policy Subcommittee 9:30am", "09:30"),
    ("Business Meeting", None),
])
def test_times(value, expected):
    assert linkpage.time_of(value) == expected


def test_a_table_row_a_meeting():
    found, unrecognized = parsed(methuen())
    assert list(found) == [
        "2026-10-13-business-meeting", "2026-10-02-policy-subcommittee", "2026-09-28-workshop-business-session",
        "2026-09-28-executive-session", "2026-09-25-policy-subcommittee", "2026-09-22-finance-subcommittee",
        "2026-08-17-school-committee-special-meeting", "2026-02-25-workshop-business-session",
        "2026-02-25-special-meeting", "2026-02-23-workshop-business-session", "2026-02-23-special-meeting",
        "2026-01-21-joint-meeting-city-council", "2026-01-12-regular-meeting", "2025-12-11-regular-meeting",
        "2025-12-11-special-meeting"]
    # The name, without the empty cells that repeat their column's heading ("Packet", "Minutes").
    upcoming = found["2026-10-13-business-meeting"]
    assert (upcoming["name"], upcoming["body"], upcoming["status"], upcoming["special"]) == (
        "Business Meeting", "School Committee", "scheduled", False)
    assert upcoming["agenda_url"] == DRIVE.format("1TYN0ZAMOqQXosXkcS60BwkoNu1gI5fb1")
    assert upcoming["documents_url"] == upcoming["agenda_url"] and "minutes_url" not in upcoming
    assert upcoming["links"] == [{"url": DRIVE.format("1lcXjEMBEhKp3WUf7GujcMeH3u1WXdE1h").replace("sharing", "drive_link"),
                                  "text": "Posting"}]
    # A subcommittee by its name; its recording on Drive is a link, not a document.
    policy = found["2026-09-25-policy-subcommittee"]
    assert policy["body"] == "School Committee Policy Subcommittee"
    assert policy["minutes_url"] == DRIVE.format("1kvCaa9USinBVyE6k1jm0pja-wOHe26DL")
    assert [link["text"] for link in policy["links"]] == ["Posting", "Video"] and "video_id" not in policy
    assert found["2026-01-21-joint-meeting-city-council"]["body"] == "Joint City Council and School Committee"
    # A YouTube recording is the meeting's.
    assert found["2026-09-28-workshop-business-session"]["video_id"] == "9f7QLsRGf1k"
    # A row without a date is reported, not guessed at.
    assert unrecognized == ["2015- Executive Sessions Posting Agenda Minutes"]


def test_another_bodys_row_the_bodies_dont_map_is_reported_not_filed_under_the_board():
    settings = methuen()
    settings["bodies"] = {k: v for k, v in settings["bodies"].items() if k != "Finance Subcommittee"}
    found, unrecognized = parsed(settings)
    assert "2026-09-22-finance-subcommittee" not in found
    assert any(row.startswith("2026-09-22 Finance Subcommittee") for row in unrecognized), unrecognized
    # From before since, it isn't kept either way, so isn't reported.
    assert parsed({**settings, "since": "2026-10-01"})[1] == unrecognized[-1:] == [
        "2015- Executive Sessions Posting Agenda Minutes"]


@pytest.mark.parametrize("name,board,another", [
    ("Curriculum Subcommittee", "School Committee", True),
    ("POLICY SUB-COMMITTEE", "School Committee", True),
    ("Negotiation Team", "School Committee", True),
    ("Curriculum Committee", "Board of Education", True),
    ("Town Council/ School Board Joint Session", "Derry School Board", True),
    # The board's own name, whole or as its last words, or only its own kind of body.
    ("School Committee Special Meeting", "School Committee", False),
    ("School Committees Meeting", "School Committee", False),
    ("School Board Meeting", "Derry School Board", False),
    ("Winooski Board Meeting", "School Board", False),
    ("Emergency Board Meeting", "Board of Education", False),
    ("WSD Board Retreat", "School Board", False),
    ("Finance Committee", "School Committee", False),
    ("Business Meeting", "School Committee", False),
    ("Policy & Advocacy", "School Committee", False),
    ("Committee of the Whole", "School Board", False),
])
def test_names_another_body(name, board, another):
    assert linkpage.names_another_body(name, board) is another


def test_a_rows_status():
    found, _ = parsed(methuen())
    assert found["2026-09-22-finance-subcommittee"]["status"] == "cancelled"
    assert found["2026-02-23-special-meeting"]["status"] == "cancelled"
    # "Rescheduled from 8/10": this is the meeting's new date.
    moved = found["2026-08-17-school-committee-special-meeting"]
    assert (moved["status"], moved["special"], moved["video_id"]) == ("scheduled", True, "Fko-RbI6xmA")


def test_two_rows_for_one_meeting():
    """An amended posting gets a row above the original's: one meeting, the amended agenda its own."""
    regular = parsed(methuen())[0]["2025-12-11-regular-meeting"]
    assert regular["agenda_url"] == DRIVE.format("1YeYuG1I5M49_3POVuuBZQ4rBO0tSFkFc")
    assert regular["minutes_url"] == DRIVE.format("1wapUQp2jEQq6o97JD3heFXhGxpl12OgI")
    assert regular["video_id"] == "Ckq5HNaqTY0"
    assert {"url": DRIVE.format("19EgxwGKGvcmPjFha1zw0rWjOtbhSZGNm"), "text": "Agenda"} in regular["links"]


def test_a_list_of_links_by_meeting():
    found, unrecognized = parsed(waltham())
    assert not unrecognized
    assert list(found)[:4] == ["2026-10-07-meeting", "2026-09-30-meeting", "2026-09-16-meeting", "2026-09-02-meeting"]
    sept = found["2026-09-16-meeting"]
    assert (sept["body"], sept["name"], sept["special"]) == ("School Committee", "", False)
    assert sept["agenda_url"] == DRIVE.format("1Q5nFidhE77sYy-Q3oWZBap_ruZ5UMajw")
    assert sept["minutes_url"] == DRIVE.format("1o7mQRV_hBKLpVmUNVm_DXozMKShJlLAg")
    # The Spanish agenda is left out, and the month's folder of resources names no meeting.
    assert sept["links"] == []
    # A special meeting's agenda is named after it; its minutes, written another way, are the same meeting's.
    special = found["2026-06-10-special-meeting"]
    assert special["special"] and special["agenda_url"] == DRIVE.format("1UfyBINVE8fFy-9CkmjBLgIzJ-fDVuEGF")
    assert special["minutes_url"] == DRIVE.format("1vJGZfIWq3g7dH9jJNlXV8Xlx_xJ2pNn4")
    # A public hearing the same day as a meeting is a meeting of its own.
    hearing = found["2026-05-06-public-hearing-northeast-elementary-school"]
    assert hearing["agenda_url"] == DRIVE.format("1ZdzqB9FaMCOcYUeI-odwapymDHre2hy2")
    assert "minutes_url" in found["2026-05-06-meeting"]
    # Two agendas for one day: the first listed (the newest) is the agenda, the other a link.
    january = found["2026-01-07-meeting"]
    assert january["agenda_url"] == DRIVE.format("1vHWrdQ9WzAhylyc7bOcA9ZGnn7ZObLWV")
    assert january["links"] == [{"url": DRIVE.format("17qE5J4Zaf0Lx39J-sYceHnz6CYvbWFlg"),
                                 "text": "January 7, 2026 Agenda - 1"}]


def test_lines_of_dates_with_their_documents_under_them():
    """Nashua's page: a line with a date ("August 24, 2026 - Public Hearing"), then a list of
    links labelled "Agenda and Attachments" and "Minutes"."""
    found, unrecognized = parsed(nashua())
    assert not unrecognized
    assert list(found) == ["2026-10-13-meeting", "2026-08-24-meeting", "2026-08-24-public-hearing",
                           "2026-08-03-special-boe", "2026-07-20-meeting", "2026-07-13-special-boe",
                           "2026-04-27-meeting", "2016-04-13-meeting", "2026-02-17-public-hearing", "2026-02-09-meeting"]
    regular = found["2026-08-24-meeting"]
    assert (regular["body"], regular["name"], regular["special"]) == ("Board of Education", "", False)
    assert regular["agenda_url"] == DRIVE.format("1WSBsHw4lXvim0EpwFSf1P9S7LN4hUviE").replace("sharing", "drive_link")
    assert regular["minutes_url"] == DRIVE.format("1nUJde7VHDbfhGuww2l5lYyMvKfDrJIly").replace("sharing", "drive_link")
    assert [link["text"] for link in regular["links"]] == ["Non-Public Minutes"]
    # "(Special BOE)" and "- Special BOE" alike.
    assert found["2026-07-13-special-boe"]["special"] and found["2026-07-13-special-boe"]["name"] == "Special BOE"
    assert found["2026-08-24-public-hearing"]["minutes_url"]
    # Other documents of the meeting are links; a cancelled meeting with nothing posted isn't one.
    assert [link["text"] for link in found["2026-07-20-meeting"]["links"]] == ["F&O Committee", "HR Committee"]
    assert not any(key.startswith("2026-02-23") for key in found)


def test_a_page_of_one_boards_meetings():
    found, _ = parsed(nashua(), FakeLinkPage.NASHUA_POLICY, "Board of Education Policy Committee")
    assert len(found) == 8 and all(m["body"] == "Board of Education Policy Committee" for m in found.values())
    # The key names the board, so the Board of Education's meeting the same day is another.
    meeting = found["2026-09-22-board-of-education-policy-committee-meeting"]
    assert meeting["agenda_url"] and meeting["minutes_url"]
    # A page of one board's meetings takes no names from bodies.
    assert parsed({**nashua(), "bodies": {"Minutes": "Somewhere else"}}, FakeLinkPage.NASHUA_POLICY,
                  "Board of Education Policy Committee")[0] == found


def test_the_default_kinds_need_the_words():
    """Without its agenda_pattern, Waltham's special meeting has its minutes and no agenda."""
    settings = {k: v for k, v in waltham().items() if k != "agenda_pattern"}
    special = parsed(settings)[0]["2026-06-10-special-meeting"]
    assert "agenda_url" not in special and special["minutes_url"]


# Medford Public Schools' table (Finalsite): a cell of documents has words of its own, which change as
# its minutes are posted, and its files are in Finalsite's resource manager.
MEDFORD = "https://www.mps02155.org/about/school-committee/meetings"
MEDFORD_ROW = ('<tr><td>October 5, 2026</td><td>Regular Meeting</td><td>Agenda and Zoom Link (<a href="https://www.mps02155'
               '.org/news/agenda">News Post</a>, <a href="/fs/resource-manager/view/f7c06576-7462-44d2-a1bc-7ed8aec34e07">PDF</a>)'
               '{minutes}</td><td><a href="https://drive.google.com/drive/folders/1IUb0rRVya81vujkVeoeWWa8RlHVmEm7V">Meeting '
               'Materials</a></td></tr>')
MEDFORD_PAGE = ('<table><tr><th>Date</th><th>Purpose</th><th>Meeting Agenda &amp; Minutes</th><th>Materials &amp; Presentations'
                '</th></tr>{row}</table><table><tr><th>Date</th><th>Subcommittee</th><th>Meeting Agenda &amp; Minutes</th>'
                '<th>Materials &amp; Presentations</th></tr><tr><td>October 15, 2026</td><td>Curriculum &amp; Instruction</td>'
                '<td>Agenda (<a href="/fs/resource-manager/view/8a3082ab-c8eb-4cbb-9317-5f36204099d4">PDF</a>)</td><td></td>'
                '</tr></table>')
MINUTES = (' and <a href="/fs/resource-manager/view/15504832-7c4b-4cbd-8de9-5d0be229bbfc">Meeting Minutes</a>')


def medford(minutes: str = "") -> dict:
    settings = {"body": "School Committee", "agenda_pattern": "^PDF$", "name_columns": ["Purpose", "Subcommittee"],
                "bodies": {"Curriculum & Instruction": "School Committee Curriculum & Instruction Subcommittee"}}
    page = MEDFORD_PAGE.format(row=MEDFORD_ROW.format(minutes=minutes))
    return {m["key"]: m for m in linkpage.meetings(page, MEDFORD, settings)[0]}


def test_a_finalsite_resource_is_a_document():
    assert finalsite.is_document("https://www.mps02155.org/fs/resource-manager/view/f7c06576-7462-44d2-a1bc-7ed8aec34e07")
    assert not finalsite.is_document("https://www.mps02155.org/fs/resource-manager/")


def test_name_columns_name_the_meeting_whatever_the_document_cells_say():
    before, after = medford(), medford(MINUTES)
    assert list(before) == list(after) == ["2026-10-05-regular-meeting", "2026-10-15-curriculum-instruction"]
    meeting = after["2026-10-05-regular-meeting"]
    assert meeting["name"] == "Regular Meeting" and meeting["body"] == "School Committee"
    assert meeting["agenda_url"] == "https://www.mps02155.org/fs/resource-manager/view/f7c06576-7462-44d2-a1bc-7ed8aec34e07"
    assert meeting["minutes_url"].endswith("/15504832-7c4b-4cbd-8de9-5d0be229bbfc")
    assert "minutes_url" not in before["2026-10-05-regular-meeting"]
    assert after["2026-10-15-curriculum-instruction"]["body"] == "School Committee Curriculum & Instruction Subcommittee"


def test_without_name_columns_the_document_cells_words_are_in_the_name():
    """Why Medford names its columns: the key would change when the minutes are posted."""
    settings = {"body": "School Committee", "agenda_pattern": "^PDF$"}
    keys = [linkpage.meetings(MEDFORD_PAGE.format(row=MEDFORD_ROW.format(minutes=m)), MEDFORD, settings)[0][0]["key"]
            for m in ("", MINUTES)]
    assert keys[0] != keys[1]


# Hamden Public Schools' page (ParentSquare SmartSites): a table under each month, its dates written
# 10/13/26, its recordings on Zoom.
HAMDEN = "https://www.hamden.org/boe-meeting-agendas-minutes"


def test_a_table_with_dates_in_figures():
    page = (FIXTURES / "linkpage_hamden.html").read_text()
    settings = {"body": "Board of Education",
                "bodies": {"Finance Committee": "Board of Education Finance Committee",
                           "Goals and Evaluations": "Board of Education Goals and Evaluations Committee"}}
    found, unrecognized = linkpage.meetings(page, HAMDEN, settings)
    found = {m["key"]: m for m in found}
    assert unrecognized == []
    assert list(found) == ["2026-10-19-goals-and-evaluations-committe-meeting", "2026-10-13-board-of-education-meeting",
                           "2026-10-13-finance-committee-meeting", "2026-09-08-board-of-education-meeting",
                           "2026-05-28-special-board-of-education-meeting"]
    boe = found["2026-10-13-board-of-education-meeting"]
    assert (boe["body"], boe["status"], boe["special"], boe["start_time"]) == ("Board of Education", "scheduled", False, None)
    assert boe["agenda_url"] == "https://files.smartsites.parentsquare.com/13638/boeagenda_oct132026_rev.pdf"
    # A Zoom recording is kept as a link.
    assert [link["text"] for link in boe["links"]] == ["Recording"] and "video_id" not in boe
    assert boe["links"][0]["url"].startswith("https://hamden.zoom.us/rec/share/")
    assert found["2026-10-13-finance-committee-meeting"]["body"] == "Board of Education Finance Committee"
    assert found["2026-10-19-goals-and-evaluations-committe-meeting"]["body"] == (
        "Board of Education Goals and Evaluations Committee")
    # The note by the minutes isn't the meeting's name, so its key stays when the note goes.
    september = found["2026-09-08-board-of-education-meeting"]
    assert september["name"] == "Board of Education Meeting"
    assert september["minutes_url"] == "https://files.smartsites.parentsquare.com/13638/boe_minutes_09082026.pdf"
    cancelled = found["2026-05-28-special-board-of-education-meeting"]
    assert (cancelled["status"], cancelled["special"]) == ("cancelled", True)


# Worcester Public Schools' page (Apptegy): its table is HTML escaped inside the JSON of a script, the
# page's own scripts kept, trimmed to three meetings.
WORCESTER = "https://www.worcesterschools.org/o/wps/page/agenda-and-minutes"


def test_a_table_escaped_inside_a_scripts_json():
    page = (FIXTURES / "linkpage_worcester.html").read_text()
    assert linkpage.ESCAPED_LINK.search(page)
    found = {m["key"]: m for m in linkpage.meetings(page, WORCESTER, {"body": "School Committee",
                                                                       "name_columns": ["Date"]})[0]}
    assert list(found) == ["2026-01-02-meeting", "2026-01-08-meeting", "2026-01-22-meeting"]
    meeting = found["2026-01-02-meeting"]
    assert meeting["body"] == "School Committee"
    assert meeting["agenda_url"] == "https://drive.google.com/file/d/11mo4mv7ef6bFEC7nWAeudXFP-gp2Hb3Y/view?usp=sharing"
    assert meeting["minutes_url"].startswith("https://drive.google.com/file/d/")
    assert meeting["video_id"] == "Te7u7yEDeCE"


def test_a_page_without_escaped_links_drops_its_scripts():
    page = '<script>var x = "<a href=\\"/a.pdf\\">October 5, 2026 Agenda</a>";</script><p>No meetings.</p>'
    assert linkpage.entries(page.replace('\\"', '"'), WORCESTER) == []


# Westbrook School Department's School Committee page (Apptegy), trimmed: its meeting announcement, and
# the 2025-2026 table, whose links are each labelled only with the meeting's date, under the columns
# "AGENDA/BACK-UP INFORMATION" and "APPROVED MINUTES".
WESTBROOK = "https://www.westbrookschools.org/o/wsd/page/westbrook-school-committee"
WESTBROOK_POLICY = "https://www.westbrookschools.org/o/wsd/page/policy-committee"


def westbrook() -> dict:
    """[page_meetings] as Westbrook's config has it: the remote participation policy linked under the
    announcement left out."""
    return {"page_url": WESTBROOK, "source_name": "Westbrook School Department", "since": "2026-01-01",
            "body": "School Committee", "exclude_pattern": "Remote Participation", "one_meeting_a_day": True}


def westbrook_page() -> str:
    return (FIXTURES / "linkpage_westbrook.html").read_text(encoding="utf-8")


def test_links_labelled_only_with_a_date_are_named_by_their_column():
    found = {m["key"]: m for m in linkpage.meetings(westbrook_page(), WESTBROOK, westbrook())[0]}
    # June 10, 2026's row has no links yet: no meeting.
    assert list(found) == ["2026-10-14-school-committee", "2025-12-18-school-committee",
                           "2026-01-14-school-committee", "2026-04-08-school-committee"]
    january = found["2026-01-14-school-committee"]
    assert january["agenda_url"] == "https://drive.google.com/file/d/1oTQFeFYsw7t3c49ZfJ0LghKA_OCqn099/view?usp=drive_link"
    assert january["minutes_url"] == "https://drive.google.com/file/d/1jFkqgGBZI0ax4L9poZ_wZZYb6Bt8qHRv/view?usp=drive_link"
    assert (january["body"], january["name"], january["links"]) == ("School Committee", "", [])
    april = found["2026-04-08-school-committee"]
    assert april["agenda_url"].startswith("https://drive.google.com/file/d/1a13Tye5X1_USLQu0B2nspD70EP7W33cE/")
    assert "minutes_url" not in april
    # The announcement: the next meeting, its time, and its agenda by the link's own label.
    october = found["2026-10-14-school-committee"]
    assert october["agenda_url"].startswith("https://drive.google.com/file/d/19QuAviIlqf5zkaLz_B7lmarS6vYl9SBP/")
    assert (october["start_time"], october["status"], october["special"], october["links"]) == ("19:00", "scheduled", False, [])


def test_without_its_heading_a_date_labelled_link_is_only_a_link():
    """A table without a row of headings says nothing of what its links are: they're kept as links."""
    page = re.sub(r"DATE.*?APPROVED MINUTES", "", westbrook_page(), flags=re.S)
    found = {m["key"]: m for m in linkpage.meetings(page, WESTBROOK, westbrook())[0]}
    january = found["2026-01-14-school-committee"]
    assert "agenda_url" not in january and [link["text"] for link in january["links"]] == ["January 14, 2026"] * 2


def test_one_meeting_a_day_takes_the_announcement_and_the_row_as_one():
    row = ('<table><tr><td>DATE</td><td>AGENDA/BACK-UP INFORMATION</td><td>APPROVED MINUTES</td></tr>'
           '<tr><td>October 14, 2026</td><td><a href="https://drive.google.com/file/d/1AgendaAgendaAgendaAgendaAgenda01/view">October 14, 2026</a></td>'
           '<td><a href="https://drive.google.com/file/d/1MinutesMinutesMinutesMinutes0001/view">October 14, 2026</a></td></tr></table>')
    page = westbrook_page().replace("</body>", row + "</body>")
    found = {m["key"]: m for m in linkpage.meetings(page, WESTBROOK, westbrook())[0]}
    october = found["2026-10-14-school-committee"]
    assert october["minutes_url"] == "https://drive.google.com/file/d/1MinutesMinutesMinutesMinutes0001/view"
    # The announcement is listed first, so its agenda is the meeting's; the row's is kept as a link.
    assert october["agenda_url"].startswith("https://drive.google.com/file/d/19QuAviIlqf5zkaLz_B7lmarS6vYl9SBP/")
    assert october["links"] == [{"url": "https://drive.google.com/file/d/1AgendaAgendaAgendaAgendaAgenda01/view", "text": "AGENDA/BACK-UP INFORMATION"}]
    assert (october["name"], october["start_time"]) == ("", "19:00")
    # Without it, the announcement's sentence and the row's empty name are two meetings.
    settings = {k: v for k, v in westbrook().items() if k != "one_meeting_a_day"}
    keys = [m["key"] for m in linkpage.meetings(page, WESTBROOK, settings)[0] if m["date"] == "2026-10-14"]
    assert len(keys) == 2 and "2026-10-14-meeting" in keys


def test_one_meeting_a_day_keeps_a_cancellation_the_shorter_name_doesnt_say():
    # The announcement says CANCELLED; the table row, whose shorter (empty) name is shown, doesn't.
    row = ('<table><tr><td>DATE</td><td>AGENDA/BACK-UP INFORMATION</td><td>APPROVED MINUTES</td></tr>'
           '<tr><td>October 14, 2026</td><td><a href="https://drive.google.com/file/d/1AgendaAgendaAgendaAgendaAgenda01/view">October 14, 2026</a></td>'
           '<td></td></tr></table>')
    page = westbrook_page().replace("School Committee will meet", "School Committee meeting is CANCELLED. It will meet", 1)
    page = page.replace("</body>", row + "</body>")
    october = {m["key"]: m for m in linkpage.meetings(page, WESTBROOK, westbrook())[0]}["2026-10-14-school-committee"]
    assert (october["name"], october["status"]) == ("", "cancelled")


def test_minutes_an_agenda_links():
    # Biddeford School Committee's packet of October 14, 2026: its minutes item links September 23's.
    page = (FIXTURES / "linkpage_biddeford_packet.html").read_text(encoding="utf-8")
    assert agenda_minutes.minutes_in(page) == [
        ("2026-09-23", "https://docs.google.com/document/d/1MtsFhMA-iR8_WaZK0IRoocrLxJuIUg5qbkh8ZDY-z1k/edit?usp=sharing")]
    # A dated link in a paragraph that isn't about minutes, or a minutes item without a dated link, isn't one.
    assert agenda_minutes.minutes_in('<p>Workshop <a href="https://example.org/a.pdf">9/30/2026</a></p>'
                                      '<p>Minutes: <a href="https://example.org/b.pdf">see here</a></p>') == []


def test_minutes_in_agendas_go_to_the_earlier_meeting():
    class Packets:
        def __init__(self):
            self.urls = []

        def get(self, url):
            from fakes import FakeResponse
            self.urls.append(url)
            body = (FIXTURES / "linkpage_biddeford_packet.html").read_bytes() if "OCTOBER" in url else b"<p>Agenda</p>"
            return FakeResponse(body)

    doc = "https://docs.google.com/document/d/{}/edit"
    found = [{"body": "School Committee", "date": "2026-10-14", "agenda_url": doc.format("1OCTOBERxxxxxxxxxxxxxxxxxxxxxxx")},
             {"body": "School Committee", "date": "2026-09-23", "agenda_url": doc.format("1SEPTEMBERxxxxxxxxxxxxxxxxxxxxx")},
             {"body": "School Committee", "date": "2026-11-12", "agenda_url": doc.format("1NOVEMBERxxxxxxxxxxxxxxxxxxxxxx")}]
    client, known, errors = Packets(), {}, []
    agenda_minutes.link(client, found, "2026-06-01", "2026-11-01", known, errors)
    assert found[1]["minutes_url"].startswith("https://docs.google.com/document/d/1MtsFhMA")
    assert "minutes_url" not in found[0] and errors == []
    # A past packet without minutes is remembered as none; an upcoming one is read again next run.
    assert known[doc.format("1SEPTEMBERxxxxxxxxxxxxxxxxxxxxx")] == [] and doc.format("1NOVEMBERxxxxxxxxxxxxxxxxxxxxxx") not in known
    client.urls.clear()
    agenda_minutes.link(client, found, "2026-06-01", "2026-11-01", known, errors)
    assert client.urls == [f"https://docs.google.com/document/d/1NOVEMBER{'x' * 22}/export?format=html"]


# Westbrook's Policy Committee page, its announcement 125 characters long, and the Educational Programs
# Committee's table, a cell's date split by its link ("J" and a link "anuary 14, 2026"), and its third column
# the committee's reports.
COMMITTEE_PAGE = (
    '<p>MEETING ANNOUNCEMENT</p><p>The Policy Committee will meet on Wednesday, October 28, 2026 at 5:00 PM in room 114 '
    'at Central Office (117 Stroudwater Street)</p><p><a href="https://drive.google.com/file/d/1PolicyAgendaPolicyAgendaPolicy01/view">AGENDA &amp; '
    'Backup Information</a></p>'
    '<table><tr><th>Agenda &amp; Information</th><th>Meeting Report</th></tr>'
    '<tr><td><p>J<a href="https://drive.google.com/file/d/1JanuaryAgendaJanuaryAgendaJanu01/view">anuary 14, 2026</a></p></td>'
    '<td><p><a href="https://drive.google.com/file/d/1JanuaryReportJanuaryReportJanu01/view">January 14, 2026</a></p></td></tr></table>')


def test_a_committees_page_of_date_labelled_links():
    found = {m["key"]: m for m in linkpage.meetings(COMMITTEE_PAGE, WESTBROOK_POLICY, westbrook(),
                                                    "School Committee Policy Committee")[0]}
    assert list(found) == ["2026-10-28-school-committee-policy-committee", "2026-01-14-school-committee-policy-committee"]
    announced = found["2026-10-28-school-committee-policy-committee"]
    assert (announced["agenda_url"], announced["start_time"]) == ("https://drive.google.com/file/d/1PolicyAgendaPolicyAgendaPolicy01/view", "17:00")
    january = found["2026-01-14-school-committee-policy-committee"]
    assert january["agenda_url"] == "https://drive.google.com/file/d/1JanuaryAgendaJanuaryAgendaJanu01/view" and "minutes_url" not in january
    # A report isn't the minutes: it's kept as a link, named by its column.
    assert january["links"] == [{"url": "https://drive.google.com/file/d/1JanuaryReportJanuaryReportJanu01/view", "text": "Meeting Report"}]


def test_a_column_heading_names_only_links_labelled_with_a_date():
    """A link with words of its own keeps them, whatever its column ("Posting" under "Agenda")."""
    page = ('<table><tr><th>Date</th><th>Agenda</th><th>Minutes</th></tr><tr><td>2026-10-13</td>'
            '<td><a href="https://drive.google.com/file/d/1PostingPostingPostingPostingPost/view">Posting</a></td>'
            '<td><a href="https://drive.google.com/file/d/1MinutesMinutesMinutesMinutesMinu/view">2026-10-13</a></td></tr></table>')
    meeting = linkpage.meetings(page, WESTBROOK, {"body": "School Committee"})[0][0]
    assert "agenda_url" not in meeting and meeting["links"] == [{"url": "https://drive.google.com/file/d/1PostingPostingPostingPostingPost/view",
                                                                  "text": "Posting"}]
    assert meeting["minutes_url"] == "https://drive.google.com/file/d/1MinutesMinutesMinutesMinutesMinu/view"


# Biddeford Schools' "Agendas and Minutes" page (Apptegy), trimmed: a row of four headings, and under it
# a row of four columns, each an accordion of school years, with a link a meeting to its packet.
BIDDEFORD = "https://www.biddefordschools.me/o/biddeford/page/agendas-and-minutes"


def biddeford() -> dict:
    """[page_meetings] as Biddeford's config has it: a link labelled with its meeting's time is its
    packet, the agenda."""
    return {"page_url": BIDDEFORD, "source_name": "Biddeford Schools", "since": "2026-06-01",
            "body": "School Committee", "one_meeting_a_day": True,
            "agenda_pattern": r"\(\s*\d{1,2}(:\d{2})?\s*[ap]\.?m",
            "columns": {"School Committee": "School Committee",
                        "Standing Committee on Finance/Building & Grounds": "School Committee Finance/Building and Grounds Committee",
                        "Advisory Committee on Curriculum": "School Committee Advisory Committee on Curriculum",
                        "Advisory Committee on Policy": "School Committee Policy Committee"}}


def biddeford_page() -> str:
    return (FIXTURES / "linkpage_biddeford.html").read_text(encoding="utf-8")


def test_an_apptegy_pages_columns_by_their_headings():
    columns = apptegy.columns(biddeford_page())
    assert list(columns) == ["School Committee", "Standing Committee on Finance/Building & Grounds",
                             "Advisory Committee on Curriculum", "Advisory Committee on Policy"]
    assert "October 28, 2026(7:00pm)" in columns["School Committee"]
    assert "October 28, 2026" not in columns["Advisory Committee on Policy"]
    assert apptegy.columns(westbrook_page()) == {}  # its content has no columns with headings
    assert apptegy.structure("<html><body>No script</body></html>") is None


def test_each_column_is_its_boards():
    found = {m["key"]: m for m in linkpage.meetings(biddeford_page(), BIDDEFORD, biddeford())[0]}
    assert list(found) == [
        "2026-04-01-school-committee", "2026-06-10-school-committee", "2026-08-12-school-committee",
        "2026-10-28-school-committee", "2026-04-08-school-committee-finance-building-and-grounds-committee",
        "2026-04-27-school-committee-finance-building-and-grounds-committee",
        "2026-01-14-school-committee-advisory-committee-on-curriculum",
        "2026-08-12-school-committee-policy-committee", "2026-10-14-school-committee-policy-committee"]
    october = found["2026-10-28-school-committee"]
    assert october["agenda_url"] == "https://docs.google.com/document/d/1lA_EpH9qo9-XJoEysqT0PGIMdv4tPGzS3yRS4JudaAI/edit?usp=sharing"
    assert (october["body"], october["start_time"], october["links"]) == ("School Committee", "19:00", [])
    # Two boards' meetings on one day are two meetings.
    assert found["2026-08-12-school-committee-policy-committee"]["start_time"] == "16:30"
    assert found["2026-08-12-school-committee"]["start_time"] == "17:00"
    curriculum = found["2026-01-14-school-committee-advisory-committee-on-curriculum"]
    assert curriculum["agenda_url"].startswith("https://drive.google.com/file/d/1oPeh5yLjoG2zxS6PJ9b0Xnin6EpTXvu1/")
    assert curriculum["minutes_url"].startswith("https://drive.google.com/file/d/1sR876DcNM_NTLkB9hfBxi4_68O1J4F0T/")


def test_a_column_not_on_the_page_is_reported():
    settings = {**biddeford(), "columns": {"School Committee": "School Committee", "Negotiations": "Negotiations"}}
    found, unrecognized = linkpage.meetings(biddeford_page(), BIDDEFORD, settings)
    assert {m["body"] for m in found} == {"School Committee"}
    assert unrecognized == ["(no column headed 'Negotiations')"]


def test_a_run_takes_minutes_from_the_next_agenda(config, tmp_path):
    """minutes_in_agenda through a run: October 28's packet links August 12's minutes, which are saved as
    that meeting's, and what each agenda linked is kept, so only an upcoming agenda that linked none is
    read again."""
    export = "https://docs.google.com/document/d/{}/export?format=html"
    packet = (FIXTURES / "linkpage_biddeford_packet.html").read_text(encoding="utf-8").replace("9/23/2026", "8/12/2026")
    agendas = {"1lA_EpH9qo9-XJoEysqT0PGIMdv4tPGzS3yRS4JudaAI": packet,   # School Committee, October 28
               "17diVUGGyyl2fAjGPp3g9CMlyOVbAnAXW9qZlHSbatXY": "<p>Agenda</p>",   # June 10
               "1Gm2PHdbgUa2yWWySYeE_rAw7d2PfCRJnsukfWvJrvNo": "<p>Agenda</p>",   # August 12
               "158exIDfFN7rzkP65I2YoDNs5oBd0C145HPV6Hi-u8c4": "<p>Agenda</p>",   # Policy Committee, August 12
               "1o21bZCMukK6i1so1SsJ33pcU_8539fcbw5Fr4_q1ujo": "<p>Agenda</p>"}   # Policy Committee, October 14
    town = copy.deepcopy(config)
    town["page_meetings"] = {**biddeford(), "minutes_in_agenda": True}
    client = FakeLinkPage(replaced={BIDDEFORD: biddeford_page(), **{export.format(d): a for d, a in agendas.items()}})
    status, store, _ = run(town, tmp_path, client)
    minutes = "https://docs.google.com/document/d/1MtsFhMA-iR8_WaZK0IRoocrLxJuIUg5qbkh8ZDY-z1k/edit?usp=sharing"
    august = store["page-2026-08-12-school-committee"]
    assert august["minutes_url"] == minutes and august["minutes"]
    assert "minutes_url" not in store["page-2026-08-12-school-committee-policy-committee"]
    saved = json.loads((tmp_path / "meetings" / fetch_page_meetings.READER.status_file).read_text(encoding="utf-8"))
    assert not status["errors"] and saved["agenda_minutes"] == {
        "https://docs.google.com/document/d/1Gm2PHdbgUa2yWWySYeE_rAw7d2PfCRJnsukfWvJrvNo/edit?usp=sharing": [],
        "https://docs.google.com/document/d/158exIDfFN7rzkP65I2YoDNs5oBd0C145HPV6Hi-u8c4/edit?usp=sharing": [],
        "https://docs.google.com/document/d/17diVUGGyyl2fAjGPp3g9CMlyOVbAnAXW9qZlHSbatXY/edit?usp=sharing": [],
        "https://docs.google.com/document/d/1lA_EpH9qo9-XJoEysqT0PGIMdv4tPGzS3yRS4JudaAI/edit?usp=sharing": [["2026-08-12", minutes]]}
    client.urls.clear()
    status, store, _ = run(town, tmp_path, client)
    assert [u for u in client.urls if u.endswith("format=html")] == [export.format("1o21bZCMukK6i1so1SsJ33pcU_8539fcbw5Fr4_q1ujo")]
    assert store["page-2026-08-12-school-committee"]["minutes_url"] == minutes


# ---- Collecting -------------------------------------------------------------------------------

def test_first_run_records_meetings_and_saves_documents(district, tmp_path):
    status, store, client = run(district, tmp_path)
    page = [m for m in store.values() if m.get("source") == "page"]
    # Meetings from `since` on: 2025's aren't recorded, and none of their documents is fetched.
    assert len(page) == 13 and min(m["date"] for m in page) == "2026-01-12"
    assert status["meetings_created"] == 13 and not status["errors"]
    meeting = store["page-2026-09-25-policy-subcommittee"]
    assert (meeting["body"], meeting["title"], meeting["posted_title"]) == (
        "School Committee Policy Subcommittee", "School Committee Policy Subcommittee Meeting", "Policy Subcommittee")
    assert (meeting["source_url"], meeting["source_name"], meeting["listed"]) == (
        FakeLinkPage.METHUEN, "Methuen Public Schools", True)
    agenda, minutes = meeting["agendas"][0], meeting["minutes"][0]
    assert agenda["posted_on"] == "Google Drive" and agenda["posted_by"] == "Methuen Public Schools"
    assert minutes["source_url"] == DRIVE.format("1kvCaa9USinBVyE6k1jm0pja-wOHe26DL") and minutes["has_text"]
    assert (tmp_path / "meetings" / "minutes" / minutes["file"]).exists()
    # A cancelled meeting's agenda is linked, not saved.
    assert not store["page-2026-09-22-finance-subcommittee"].get("agendas")
    assert store["page-2026-09-22-finance-subcommittee"]["status"] == "cancelled"
    assert store["page-2026-01-12-regular-meeting"]["video_id"] == "w0LHPKmJbkk"
    assert not any("2025" in u or "uc?export=download&id=1YeYuG1I5M49" in u for u in client.urls)
    assert status["documents_added"] == 14
    assert json.loads((tmp_path / "meetings" / "page_status.json").read_text())["unrecognized"] == [
        "2015- Executive Sessions Posting Agenda Minutes"]


def test_later_runs_fetch_only_whats_new(district, tmp_path):
    run(district, tmp_path)
    status, store, client = run(district, tmp_path)
    assert client.urls == [FakeLinkPage.METHUEN]
    assert status["documents_added"] == 0 and status["meetings_created"] == 0
    assert status["new_unrecognized"] == []


def test_documents_wait_for_later_runs(district, tmp_path):
    district["page_meetings"]["max_documents_per_run"] = 4
    status, store, _ = run(district, tmp_path)
    # The newest meetings first.
    assert status["documents_added"] == 4 and status["documents_waiting"] == 10
    assert store["page-2026-10-13-business-meeting"].get("agendas") and not store["page-2026-01-12-regular-meeting"].get("agendas")
    # A meeting's agenda and minutes are saved together, so a run can go one over.
    status, _, _ = run(district, tmp_path)
    assert status["documents_added"] == 5 and status["documents_waiting"] == 5


def test_a_document_that_isnt_a_pdf(district, tmp_path):
    status, store, _ = run(district, tmp_path, FakeLinkPage(missing=("1TYN0ZAMOqQXosXkcS60BwkoNu1gI5fb1",)))
    assert status["errors"] == [f"{DRIVE.format('1TYN0ZAMOqQXosXkcS60BwkoNu1gI5fb1')}: not a PDF"]
    assert not store["page-2026-10-13-business-meeting"].get("agendas")
    # It's tried again on the next run.
    status, store, _ = run(district, tmp_path)
    assert store["page-2026-10-13-business-meeting"]["agendas"]


BUSINESS_AGENDA = "1TYN0ZAMOqQXosXkcS60BwkoNu1gI5fb1"
MOVED = "1MovedAgendaFileId00000000"


class MovedFile(FakeLinkPage):
    """The Methuen page with the business meeting's agenda at a new Drive address, serving the same file."""
    def __init__(self):
        page = (FIXTURES / "linkpage_methuen.html").read_text(encoding="utf-8")
        super().__init__(page=page.replace(BUSINESS_AGENDA, MOVED))

    def get(self, url):
        if url.endswith(f"id={MOVED}"):
            response = super().get(url.replace(MOVED, BUSINESS_AGENDA))
            self.urls[-1] = url
            return response
        return super().get(url)


def test_the_same_file_at_a_new_address_is_downloaded_once(district, tmp_path):
    run(district, tmp_path)
    status, store, client = run(district, tmp_path, MovedFile())
    assert [u for u in client.urls if MOVED in u] == [f"https://drive.google.com/uc?export=download&id={MOVED}"]
    assert status["documents_added"] == status["documents_changed"] == 0 and status["downloads"] == 1
    agendas = store["page-2026-10-13-business-meeting"]["agendas"]
    assert len(agendas) == 1 and agendas[0]["source_url"] == DRIVE.format(MOVED)
    # Its new address is the saved file's: it isn't downloaded again.
    status, _, client = run(district, tmp_path, MovedFile())
    assert client.urls == [FakeLinkPage.METHUEN] and status["downloads"] == 0


def test_a_file_that_keeps_failing_is_given_up_for_a_week(district, tmp_path):
    run(district, tmp_path)
    store = load_store(tmp_path)
    del store["page-2026-10-13-business-meeting"]["agendas"]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store), encoding="utf-8")
    download = f"https://drive.google.com/uc?export=download&id={BUSINESS_AGENDA}"
    for day in range(3):
        status, _, client = run(district, tmp_path, FakeLinkPage(missing=(BUSINESS_AGENDA,)), now=NOW + timedelta(days=day))
        assert client.urls == [FakeLinkPage.METHUEN, download]
        assert status["failed_files"][DRIVE.format(BUSINESS_AGENDA)]["tries"] == day + 1
    # Three tries: not asked for again, or counted as waiting, until a week after the last.
    status, _, client = run(district, tmp_path, FakeLinkPage(missing=(BUSINESS_AGENDA,)), now=NOW + timedelta(days=3))
    assert client.urls == [FakeLinkPage.METHUEN] and status["errors"] == [] and status["downloads"] == 0
    status, store, client = run(district, tmp_path, now=NOW + timedelta(days=9))
    assert client.urls == [FakeLinkPage.METHUEN, download]
    assert store["page-2026-10-13-business-meeting"]["agendas"] and status["failed_files"] == {}


def test_failed_downloads_count_toward_the_runs_limit(district, tmp_path):
    district["page_meetings"]["max_documents_per_run"] = 2
    # Every file on the page answers with a sign-in page.
    missing = tuple(set(re.findall(r"drive\.google\.com/file/d/([\w-]+)",
                                   (FIXTURES / "linkpage_methuen.html").read_text(encoding="utf-8"))))
    status, store, client = run(district, tmp_path, FakeLinkPage(missing=missing))
    # A meeting's agenda and minutes are read together, so a run can go one over.
    assert status["downloads"] in (2, 3) and len(client.urls) == 1 + status["downloads"]
    assert status["documents_added"] == 0 and len(status["errors"]) == status["downloads"]
    assert status["documents_waiting"] > 0


class Down(FakeLinkPage):
    """The Methuen page, its files' host not answering."""
    def get(self, url):
        if "drive.google.com/uc" in url:
            self.urls.append(url)
            raise FetchError(f"{url}: timed out", kind="timeout")
        return super().get(url)


def test_a_host_that_doesnt_answer_leaves_the_rest_for_the_next_run(district, tmp_path):
    status, _, client = run(district, tmp_path, Down())
    assert status["downloads"] == len(client.urls) - 1 == 3 and len(status["failed_files"]) == 3
    assert status["errors"][-1].startswith("3 downloads in a row had no answer")
    # The files not asked for keep their tries, and wait.
    assert status["documents_waiting"] > 0
    status, store, _ = run(district, tmp_path, now=NOW + timedelta(days=1))
    assert status["failed_files"] == {} and store["page-2026-10-13-business-meeting"]["agendas"]


def test_retries_of_files_given_up_dont_stop_the_run(district, tmp_path):
    """Files given up and retried a week on that time out say nothing new of the host: they pause the other retries,
    and the run's new files are still read."""
    run(district, tmp_path)
    store = load_store(tmp_path)
    old = sorted((m for m in store.values() if m.get("agendas")), key=lambda m: m["date"])[:4]
    for m in old:
        del m["agendas"]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store), encoding="utf-8")
    status = json.loads((tmp_path / "meetings" / "page_status.json").read_text(encoding="utf-8"))
    status["failed_files"] = {m["agenda_url"]: {"tries": 3, "last": "2026-10-01", "gone": False, "seen": "2026-10-01"}
                              for m in old}
    (tmp_path / "meetings" / "page_status.json").write_text(json.dumps(status), encoding="utf-8")

    class OldDown(FakeLinkPage):
        def get(self, url):
            if any(m["agenda_url"].split("/d/")[1].split("/")[0] in url for m in old):
                self.urls.append(url)
                raise FetchError(f"{url}: timed out", kind="timeout")
            return super().get(url)

    page = (FIXTURES / "linkpage_methuen.html").read_text(encoding="utf-8")
    status, store, client = run(district, tmp_path, OldDown(page=page.replace(BUSINESS_AGENDA, MOVED)))
    # The new address is read; three retries fail, and the fourth waits for another day.
    assert any(MOVED in u for u in client.urls) and status["downloads"] == 4
    assert not any(e.startswith("3 downloads in a row") for e in status["errors"])


def test_a_meeting_that_leaves_the_page(district, tmp_path):
    run(district, tmp_path)
    page = (FIXTURES / "linkpage_methuen.html").read_text(encoding="utf-8")
    without = page.replace("2026-10-13", "2026-10-31").replace("Business Meeting<br />", "Workshop<br />", 1)
    status, store, _ = run(district, tmp_path, FakeLinkPage(page=without))
    assert store["page-2026-10-13-business-meeting"]["listed"] is False
    assert store["page-2026-10-31-workshop"]["listed"]
    # A past meeting that leaves the page stays as it was.
    assert all(m["listed"] for m in store.values() if m.get("source") == "page" and m["date"] < "2026-10-12")


def test_a_page_without_meetings_fails(district, tmp_path):
    with pytest.raises(fetch_page_meetings.FetchError):
        run(district, tmp_path, FakeLinkPage(page="<html><body>Moved</body></html>"))
    assert not (tmp_path / "meetings" / "meetings.json").exists()


def test_nashua_and_its_committees_page(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = nashua()
    status, store, client = run(town, tmp_path)
    page = [m for m in store.values() if m.get("source") == "page"]
    assert status["meetings_created"] == 9 + 7 and not status["errors"]
    committee = store["page-2026-09-22-board-of-education-policy-committee-meeting"]
    assert committee["source_url"] == FakeLinkPage.NASHUA_POLICY and committee["minutes"]
    assert store["page-2026-08-24-meeting"]["source_url"] == FakeLinkPage.NASHUA
    assert sum(len(m.get("agendas", [])) + len(m.get("minutes", [])) for m in page) == 9 + 8 + 7 + 7
    assert client.urls[:2] == [FakeLinkPage.NASHUA, FakeLinkPage.NASHUA_POLICY]


def test_a_committees_page_that_lists_nothing_is_reported(config, tmp_path):
    """The board's own page listing nothing stops the run (test_a_page_without_meetings_fails);
    a committee's page listing nothing is an error in the run's summary, and the rest is collected."""
    town = copy.deepcopy(config)
    town["page_meetings"] = nashua()
    client = FakeLinkPage(replaced={FakeLinkPage.NASHUA_POLICY: "<html><body>Moved</body></html>"})
    status, store, _ = run(town, tmp_path, client)
    assert status["errors"] == [f"{FakeLinkPage.NASHUA_POLICY}: no meetings found"]
    assert status["meetings_created"] == 9


class Failing(FakeLinkPage):
    """Answers HTTP 503 for the pages it names."""
    def __init__(self, failing=(), **kwargs):
        super().__init__(**kwargs)
        self.failing = set(failing)

    def get(self, url):
        if url in self.failing:
            self.urls.append(url)
            raise fetch_page_meetings.FetchError(f"{url}: HTTP 503", 503)
        return super().get(url)


SEPTEMBER = datetime(2026, 9, 1, 7, 0, tzinfo=TZ)
POLICY_MEETING = "page-2026-09-22-board-of-education-policy-committee-meeting"


def test_a_committees_page_that_fails_keeps_its_upcoming_meetings(config, tmp_path):
    """A committee's page that answers 503 says nothing of its meetings: they stay listed, with no change recorded."""
    town = copy.deepcopy(config)
    town["page_meetings"] = nashua()
    run(town, tmp_path, now=SEPTEMBER)
    status, store, _ = run(town, tmp_path, Failing([FakeLinkPage.NASHUA_POLICY]), now=SEPTEMBER)
    assert status["errors"] == [f"{FakeLinkPage.NASHUA_POLICY}: HTTP 503"]
    assert store[POLICY_MEETING]["listed"] is True and not store[POLICY_MEETING].get("history")
    # What the page listed last is kept, to judge its next listing by.
    assert status["listings"][FakeLinkPage.NASHUA_POLICY] == 8 and status["short_listings"] == {}


def test_a_committees_page_that_answers_empty_keeps_its_upcoming_meetings(config, tmp_path, capsys):
    town = copy.deepcopy(config)
    town["page_meetings"] = nashua()
    run(town, tmp_path, now=SEPTEMBER)
    moved = FakeLinkPage(replaced={FakeLinkPage.NASHUA_POLICY: "<html><body>Moved</body></html>"})
    for runs in (1, 2, 3):
        status, store, _ = run(town, tmp_path, moved, now=SEPTEMBER.replace(day=runs))
        assert store[POLICY_MEETING]["listed"] is True and not store[POLICY_MEETING].get("history")
        # Reported, and failing the step, every run until it lists meetings again: a listing of none is never
        # taken as it is.
        assert status["short_listings"] == {FakeLinkPage.NASHUA_POLICY: {
            "listed": 0, "before": 8, "taking_off": 1, "upcoming": 1, "runs": runs, "on": f"2026-09-0{runs}",
            "never": True}}
        assert listing_guard.checks("page_meetings", "Nashua School District", status) == 1
    assert "listing 0 meetings where it listed 8" in capsys.readouterr().out
    status, store, _ = run(town, tmp_path, now=SEPTEMBER)
    assert status["short_listings"] == {} and store[POLICY_MEETING]["listed"] is True


def test_a_page_taken_out_of_the_config_leaves_its_meetings_to_the_main_page(config, tmp_path):
    """Its meetings are judged as the main page's: one the main page doesn't list is taken off."""
    town = copy.deepcopy(config)
    town["page_meetings"] = nashua()
    run(town, tmp_path, now=SEPTEMBER)
    town["page_meetings"] = {k: v for k, v in nashua().items() if k != "pages"}
    status, store, _ = run(town, tmp_path, now=SEPTEMBER)
    assert store[POLICY_MEETING]["listed"] is False and store["page-2026-10-13-meeting"]["listed"] is True
    assert list(status["listings"]) == [FakeLinkPage.NASHUA]


def test_a_page_whose_other_page_fails_takes_none_of_its_meetings_off(config, tmp_path):
    """A page read with another (its minutes on one, its agendas on the other) that fails is read only in part: its
    meetings stay listed, and the step fails, until both are read again (or it has held for SHORT_RUNS days)."""
    extra = FakeLinkPage.NASHUA + "/minutes"
    town = copy.deepcopy(config)
    town["page_meetings"] = {**nashua(), "other_pages": [extra]}
    empty = "<html><body></body></html>"
    run(town, tmp_path, FakeLinkPage(replaced={extra: empty}), now=SEPTEMBER)
    moved = (FIXTURES / "linkpage_nashua.html").read_text(encoding="utf-8").replace("October 13, 2026", "October 31, 2026")
    status, store, _ = run(town, tmp_path, Failing([extra], page=moved), now=SEPTEMBER)
    assert store["page-2026-10-13-meeting"]["listed"] is True and store["page-2026-10-31-meeting"]["listed"]
    assert status["errors"] == [f"{extra}: HTTP 503"]
    # Reported, and failing the step, while it would take a meeting off.
    assert status["short_listings"][FakeLinkPage.NASHUA]["read_in_part"]
    assert listing_guard.checks("page_meetings", "Nashua School District", status) == 1
    _, store, _ = run(town, tmp_path, FakeLinkPage(page=moved, replaced={extra: empty}), now=SEPTEMBER)
    assert store["page-2026-10-13-meeting"]["listed"] is False


def test_westbrook(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = westbrook()
    status, store, client = run(town, tmp_path, FakeLinkPage(replaced={WESTBROOK: westbrook_page()}))
    assert status["meetings_created"] == 3 and not status["errors"] and not status["unrecognized"]
    january = store["page-2026-01-14-school-committee"]
    assert len(january["agendas"]) == 1 and len(january["minutes"]) == 1
    october = store["page-2026-10-14-school-committee"]
    # The time the page gives is the meeting's from its first record, not a change to it.
    assert october["start_time"] == "19:00" and not october.get("history")
    assert "page-2025-12-18-school-committee" not in store  # before since


def test_waltham(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = waltham()
    status, store, client = run(town, tmp_path)
    page = [m for m in store.values() if m.get("source") == "page"]
    assert status["meetings_created"] == 16 and not status["errors"] and not status["unrecognized"]
    assert sum(len(m.get("agendas", [])) for m in page) == 16 and sum(len(m.get("minutes", [])) for m in page) == 10
    assert not any("1TeZPpVRgFpSu-QaCNBdG20a5ph96THrp" in u for u in client.urls)  # the Spanish agenda


@pytest.mark.parametrize("change, message", [
    ({"page_url": None}, "needs page_url"),
    ({"body": None}, "needs body"),
    ({"since": "July 2026"}, "since must be a date"),
    ({"bodies": ["School Committee"]}, "bodies must map"),
    ({"agenda_pattern": "(agenda"}, "agenda_pattern isn't a regular expression"),
    ({"max_documents_per_run": 0}, "max_documents_per_run must be"),
    ({"pages": {"policy": "Board of Education Policy Committee"}}, "pages must map"),
    ({"other_pages": "https://www.wsdvt.org/school-board/board-minutes/"}, "other_pages must list"),
    ({"name_ignore_pattern": "(WSD"}, "name_ignore_pattern isn't a regular expression"),
    ({"one_meeting_a_day": "yes"}, "one_meeting_a_day must be true or false"),
    ({"minutes_in_agenda": "yes"}, "minutes_in_agenda must be true or false"),
    ({"columns": ["School Committee"]}, "columns must map"),
    ({"page_documents": "view_agenda.php?("}, "page_documents isn't a regular expression"),
])
def test_config_is_checked(change, message):
    settings = {k: v for k, v in {**methuen(), **change}.items() if v is not None}
    with pytest.raises(SystemExit, match=message):
        linkpage.check({"slug": "methuen", "page_meetings": settings})


# ---- Winooski: agendas and minutes on two pages, dated mm-dd-yyyy ----------------------------------

def winooski() -> dict:
    """[page_meetings] as Winooski's config has it: the minutes' page read with the agendas', the regional
    CESA's and the Act 170 merger committee's documents left out, and "WSD" and "Board", which the agendas
    and minutes write differently, left out of the meetings' names when they're compared."""
    return {"page_url": FakeLinkPage.WINOOSKI, "other_pages": [FakeLinkPage.WINOOSKI_MINUTES],
            "source_name": "Winooski School District", "since": "2026-01-01", "body": "School Board",
            "bodies": {"Finance Committee": "School Board Finance Committee",
                       "Student Board Committee": "Student Board Committee"},
            "exclude_pattern": r"\bCESA\b|\bAct 170\b", "name_ignore_pattern": r"\bWSD\b|\bboard\b"}


def test_agendas_and_minutes_on_two_pages_are_one_meetings():
    page = (FIXTURES / "linkpage_winooski_agendas.html").read_text(encoding="utf-8")
    minutes = (FIXTURES / "linkpage_winooski_minutes.html").read_text(encoding="utf-8")
    found, unrecognized = linkpage.meetings(page, FakeLinkPage.WINOOSKI, winooski(),
                                            more=[(minutes, FakeLinkPage.WINOOSKI_MINUTES)])
    found = {m["key"]: m for m in found}
    regular = found["2026-10-14-regular-meeting"]
    assert (regular["body"], regular["name"], regular["special"]) == ("School Board", "WSD Regular Board Meeting", False)
    assert regular["agenda_url"].startswith("https://docs.google.com/document/d/1pKIdntbMOeaeYQwl1JeODtULgBJSAHA5_rMlZ")
    assert regular["minutes_url"].startswith("https://docs.google.com/document/d/1gJsgKKcupR4h84v3Z6mwQ8apyR0zUO9sV1gT8")
    # "WSD Special Board Meeting" and "Special Board Meeting" minutes, and two meetings on February 16.
    assert found["2026-02-16-special-meeting"]["special"] and found["2026-02-16-special-meeting"]["minutes_url"]
    assert found["2026-02-16-finance-committee-meeting"]["body"] == "School Board Finance Committee"
    assert found["2026-08-27-retreat"]["agenda_url"] and found["2026-08-27-retreat"]["minutes_url"]
    # The CESA's and the merger committee's documents aren't the board's.
    assert not [k for k in found if k.startswith(("2026-10-26", "2026-10-20", "2026-10-22", "2026-09-28"))]
    assert not unrecognized
    # Without name_ignore_pattern, the agenda's and the minutes' names differ: two meetings.
    apart, _ = linkpage.meetings(page, FakeLinkPage.WINOOSKI, {**winooski(), "name_ignore_pattern": None},
                                 more=[(minutes, FakeLinkPage.WINOOSKI_MINUTES)])
    assert len([m for m in apart if m["date"] == "2026-10-14"]) == 2


def test_winooski(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = winooski()
    status, store, client = run(town, tmp_path)
    page = [m for m in store.values() if m.get("source") == "page"]
    assert status["meetings_created"] == len(page) == 19 and not status["errors"] and not status["unrecognized"]
    assert client.urls[:2] == [FakeLinkPage.WINOOSKI_MINUTES, FakeLinkPage.WINOOSKI]
    meeting = store["page-2026-10-14-regular-meeting"]
    assert meeting["source_url"] == FakeLinkPage.WINOOSKI and meeting["agendas"] and meeting["minutes"]
    assert meeting["agendas"][0]["posted_on"] == "Google Docs"
    # A PDF on the district's own site.
    assert store["page-2026-03-11-regular-meeting"]["agendas"][0]["posted_on"] == "the Winooski School District website"


def test_rechecked_docs_dont_hold_up_the_backlog(config, tmp_path):
    """Google Docs read again while they can change don't count toward max_documents_per_run: a page with more of
    them than the limit still saves its older meetings' documents."""
    town = copy.deepcopy(config)
    town["page_meetings"] = winooski()
    run(town, tmp_path)
    store = load_store(tmp_path)
    del store["page-2026-03-11-regular-meeting"]["agendas"]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store), encoding="utf-8")
    town["page_meetings"]["max_documents_per_run"] = 1
    status, store, _ = run(town, tmp_path)
    assert status["documents_rechecked"] > 1 and status["documents_added"] == 1
    assert status["documents_waiting"] == 0 and store["page-2026-03-11-regular-meeting"]["agendas"]


# ---- South Burlington: Apptegy short links ---------------------------------------------------------

def south_burlington() -> dict:
    """[page_meetings] as South Burlington's config has it."""
    return {"page_url": FakeLinkPage.SOUTH_BURLINGTON, "source_name": "South Burlington School District",
            "since": "2026-01-01", "body": "School Board", "name_columns": ["Meeting"]}


def test_a_short_link_is_its_file():
    page = (FIXTURES / "linkpage_south_burlington.html").read_text(encoding="utf-8")
    client = FakeLinkPage()
    found = {m["date"]: m for m in linkpage.meetings(page, FakeLinkPage.SOUTH_BURLINGTON, south_burlington(),
                                                    resolve=client.location)[0]}
    assert found["2026-11-04"]["agenda_url"] == FakeLinkPage.SHORT_LINKS["https://aptg.co/LJKxnt"]
    assert found["2026-10-21"]["minutes_url"] == FakeLinkPage.SHORT_LINKS["https://aptg.co/7ddYQz"]
    assert found["2026-10-21"]["agenda_url"].startswith(FakeLinkPage.THRILLSHARE)
    # Without following them, the short links aren't documents: November 4 has no other link that is.
    unresolved = {m["date"]: m for m in linkpage.meetings(page, FakeLinkPage.SOUTH_BURLINGTON, south_burlington())[0]}
    assert "2026-11-04" not in unresolved and not unresolved["2026-10-21"].get("minutes_url")
    # Only entries from `since` on are followed.
    client = FakeLinkPage()
    linkpage.meetings(page, FakeLinkPage.SOUTH_BURLINGTON, {**south_burlington(), "since": "2026-10-15"},
                      resolve=client.location)
    assert client.heads == ["https://aptg.co/LJKxnt", "https://aptg.co/7ddYQz"]


def test_short_links_are_followed_once(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = south_burlington()
    status, store, client = run(town, tmp_path)
    assert status["meetings_created"] == 3 and not status["errors"]
    assert sorted(client.heads) == sorted(FakeLinkPage.SHORT_LINKS) and status["short_links"] == FakeLinkPage.SHORT_LINKS
    november = next(m for m in store.values() if m["date"] == "2026-11-04")
    agenda = november["agendas"][0]
    assert agenda["source_url"] == FakeLinkPage.SHORT_LINKS["https://aptg.co/LJKxnt"]
    assert agenda["posted_on"] == "the South Burlington School District website"
    assert next(m for m in store.values() if m["date"] == "2026-10-07")["minutes"]
    # The next run asks none of them again.
    _, _, again = run(town, tmp_path)
    assert again.heads == []


def test_a_short_link_that_leads_nowhere(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = south_burlington()

    class Broken(FakeLinkPage):
        def location(self, url):
            if url == "https://aptg.co/LJKxnt":
                return None   # it doesn't redirect
            return super().location(url)

    status, store, _ = run(town, tmp_path, Broken())
    assert status["errors"] == ["https://aptg.co/LJKxnt: doesn't lead to a file"]
    assert "https://aptg.co/LJKxnt" not in status["short_links"]
    assert not any(m["date"] == "2026-11-04" for m in store.values())


# ---- On the site -------------------------------------------------------------------------------

def test_site_shows_the_districts_meetings(config, data_dir, tmp_path, monkeypatch):
    from conftest import BUILT_AT
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    town = copy.deepcopy(config)  # the session's config, shared with other tests
    town["page_meetings"] = {**methuen(), "since": "2026-09-01"}
    fetch_page_meetings.run(town, FakeLinkPage(), data, now=NOW)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    shown = {m["id"]: m for m in build_site.load_meetings(data, BUILT_AT.date())["all"]}

    page = (out / "meetings" / shown["page-2026-09-25-policy-subcommittee"]["slug"] / "index.html").read_text()
    assert "Minutes on Google Drive (PDF)" in page and "Agenda on Google Drive (PDF)" in page
    assert "Methuen Public Schools website<" in page and "isn't on the City of Gloucester calendar" in page
    assert "Not listed on the city calendar" not in page
    about = (out / "about" / "index.html").read_text()
    assert ("<strong>School Committee meetings, agendas, and minutes:</strong> Methuen Public Schools, "
            f'from the documents linked on its <a href="{FakeLinkPage.METHUEN}"') in about
    board = (out / "meetings" / "boards" / "school-committee-policy-subcommittee" / "index.html").read_text()
    assert "Methuen Public Schools website" in board


# ---- Apptegy document folders (Manchester School District) ------------------------------------------

MANSD = "https://www.mansd.org/documents/board-of-school-committee"
FILES = "https://files-backend.assets.thrillshare.com/documents/asset/uploaded_file/3235/Msd/"


def nuxt_page(folder_id: str, items: list[dict], name: str = "") -> str:
    """An Apptegy document folder's page as the site serves it: its items only in the Nuxt payload, an array
    whose containers hold the indexes of their values, its root wrapped ("ShallowReactive", index). `name` is
    the folder's own, the last of its breadcrumbs."""
    data: list = []

    def put(value) -> int:
        i = len(data)
        data.append(None)
        if isinstance(value, dict):
            data[i] = {k: put(v) for k, v in value.items()}
        elif isinstance(value, list):
            data[i] = [put(v) for v in value]
        else:
            data[i] = value
        return i

    data.append(None)
    root = put({"data": ["Reactive", None], "serverRendered": True})
    data[0] = ["ShallowReactive", root]
    folder = put({f"document-folder-id-{folder_id}": {"foldersAndDocuments": items,
                                                            "folderBreadcrumbs": [{"name": "Resources", "link": "/documents"}]
                                                            + ([{"name": name, "link": ""}] if name else [])}})
    data[data[root]["data"]] = ["Reactive", folder]
    return ('<html><body><div id="__nuxt"><p>Documents</p></div>'
            f'<script type="application/json" data-nuxt-data="nuxt-app" id="__NUXT_DATA__">{json.dumps(data)}</script>'
            "</body></html>")


def mansd_file(name: str, position: int) -> dict:
    return {"folder_id": "24536539", "file_name": name, "file_extension": "pdf",
            "url": f"{FILES}{position:04d}/{name.replace(' ', '-')}.pdf?disposition=inline",
            "short_url": f"https://aptg.co/x{position}", "position": str(position)}


def mansd_year(year: str, url: str, position: int) -> dict:
    return {"id": url.rsplit("/", 1)[1], "folder_name": year, "parent_id": "3235", "isFolder": "True",
            "position": str(position), "url": url.removeprefix("https://www.mansd.org")}


MANSD_AGENDAS = f"{MANSD}/agendas/full-board-agendas/24536449"
MANSD_AGENDAS_2025, MANSD_AGENDAS_2026 = f"{MANSD}/agendas/full-board-agendas/2025/24536530", f"{MANSD}/agendas/full-board-agendas/2026/24536539"
MANSD_MINUTES = f"{MANSD}/minutes/full-board/24536894"
MANSD_MINUTES_2026 = f"{MANSD}/minutes/full-board/2026/864646"
MANSD_PAGES = {
    # A folder of years, the newest last, and a link to the archive of earlier years on Drive.
    MANSD_AGENDAS: nuxt_page("24536449", [
        {"folder_name": None, "url": "https://drive.google.com/drive/folders/0B6cNHOSIYKNZ", "position": "0"},
        mansd_year("2025", MANSD_AGENDAS_2025, 1), mansd_year("2026", MANSD_AGENDAS_2026, 2)]),
    # A year's files, oldest first: a revised agenda after the one it replaces, a public hearing's agenda
    # the same evening, a memo filed with the agendas, and a date written without zeros.
    MANSD_AGENDAS_2026: nuxt_page("24536539", [
        mansd_file("2026-9-14 BOSC Agenda", 30), mansd_file("2026-10-26 BOSC Agenda - PH on Donation", 41),
        mansd_file("2026-10-26 BOSC Agenda", 42), mansd_file("2026-10-26 BOSC Agenda - Revised", 44),
        mansd_file("2026-10-26 Memo - Super Communications", 45)]),
    MANSD_AGENDAS_2025: nuxt_page("24536530", [mansd_file("2025-12-8 BOSC Agenda", 20)]),
    MANSD_MINUTES: nuxt_page("24536894", [mansd_year("2026", MANSD_MINUTES_2026, 1)]),
    MANSD_MINUTES_2026: nuxt_page("864646", [mansd_file("2026-09-14 BOSC Minutes", 12),
                                       mansd_file("2026-10-26 BOSC Special (PH on Donation) Minutes", 13)]),
}
MANSD_BOARD = {"board": "Board of School Committee", "source_name": "Manchester School District",
               "one_meeting_a_day": False, "other_pages": [MANSD_MINUTES],
               "name_ignore_pattern": r"\b(?:special|public\s+hearing|ph|hearing|meeting)\b"}


@pytest.mark.parametrize("value, expected", [
    ("2026-9-14 BOSC Agenda", "2026-09-14"), ("2026-1-6 BOSC Organizational Meeting Agenda", "2026-01-06"),
    ("0. 2026-8-31 BOSC Retreat Agenda", "2026-08-31"), ("2026-10-13 BOSC Minutes", "2026-10-13"),
])
def test_iso_dates_without_zeros(value, expected):
    assert day_of(value) == expected


def test_an_apptegy_document_folder():
    items = apptegy.folder(MANSD_PAGES[MANSD_AGENDAS_2026])
    assert [i["file_name"] for i in items][:2] == ["2026-9-14 BOSC Agenda", "2026-10-26 BOSC Agenda - PH on Donation"]
    # Its agendas, newest first, as links: the memo isn't one.
    links = linkpage.LINK.findall(linkpage.as_links(MANSD_PAGES[MANSD_AGENDAS_2026], {}))
    assert [label for _, label in links] == ["2026-10-26 BOSC Agenda - Revised", "2026-10-26 BOSC Agenda",
                                             "2026-10-26 BOSC Agenda - PH on Donation", "2026-9-14 BOSC Agenda"]
    # A page that isn't a folder is read as it is.
    assert apptegy.folder("<html><a href='x.pdf'>Agenda</a></html>") is None
    assert linkpage.as_links("<p>page</p>", {}) == "<p>page</p>"


def test_an_apptegy_folder_of_years_from_since_on():
    assert apptegy.year_folders(MANSD_PAGES[MANSD_AGENDAS], MANSD_AGENDAS, "2026-01-01") == [MANSD_AGENDAS_2026]
    assert apptegy.year_folders(MANSD_PAGES[MANSD_AGENDAS], MANSD_AGENDAS, "2025-07-01") == [MANSD_AGENDAS_2026, MANSD_AGENDAS_2025]
    assert apptegy.year_folders(MANSD_PAGES[MANSD_AGENDAS_2026], MANSD_AGENDAS_2026, "2026-01-01") == []


def test_a_boards_folders_of_agendas_and_minutes():
    page = MANSD_PAGES[MANSD_AGENDAS_2026]
    settings = {"since": "2026-01-01", "name_ignore_pattern": MANSD_BOARD["name_ignore_pattern"]}
    found, unrecognized = linkpage.meetings(page, MANSD_AGENDAS_2026, settings, "Board of School Committee",
                                            more=[(MANSD_PAGES[MANSD_MINUTES_2026], MANSD_MINUTES_2026)])
    found = {m["key"]: m for m in found}
    assert not unrecognized
    assert sorted(found) == ["2026-09-14-board-of-school-committee-bosc",
                             "2026-10-26-board-of-school-committee-bosc",
                             "2026-10-26-board-of-school-committee-bosc-on-donation"]
    regular = found["2026-10-26-board-of-school-committee-bosc"]
    # The revised agenda, listed above the one it replaces, is the meeting's; the other is kept as a link.
    assert regular["agenda_url"].endswith("2026-10-26-BOSC-Agenda---Revised.pdf?disposition=inline")
    assert [link["text"] for link in regular["links"]] == ["2026-10-26 BOSC Agenda"]
    # The hearing's agenda and its minutes name it two ways, and are one meeting.
    hearing = found["2026-10-26-board-of-school-committee-bosc-on-donation"]
    assert hearing["agenda_url"] and hearing["minutes_url"]
    assert found["2026-09-14-board-of-school-committee-bosc"]["minutes_url"]



# Sutton Public Schools' School Committee folder (Apptegy), as read 2026-12-14: a folder a school year, holding
# an "Agendas" and a "Minutes" folder whose files are named by their meeting's date alone, beside its
# subcommittees' folders and its packets'.
SUTTON = "https://www.suttonschools.net/documents/school-committee"
SUTTON_FILES = "https://files-backend.assets.thrillshare.com/documents/asset/uploaded_file/3430/Ssd/"
SUTTON_TOP = f"{SUTTON}/23839199"
SUTTON_2027, SUTTON_2026, SUTTON_2025 = f"{SUTTON}/2026-2027/28258242", f"{SUTTON}/2025-2026/23839554", f"{SUTTON}/2024-2025/23839462"
SUTTON_AGENDAS, SUTTON_MINUTES = f"{SUTTON}/2026-2027/agendas/28258243", f"{SUTTON}/2026-2027/minutes/28258245"
SUTTON_PACKETS = f"{SUTTON}/2026-2027/school-committee-packets/28258250"
SUTTON_BUDGET = f"{SUTTON}/2026-2027/budget-finance-subcommittee/29551069"


def sutton_folder(name: str, url: str, position: int) -> dict:
    return {"id": url.rsplit("/", 1)[1], "folder_name": name, "parent_id": 3430, "isFolder": True,
            "position": position, "url": url.removeprefix("https://www.suttonschools.net")}


def sutton_file(name: str, file: str, position: int) -> dict:
    return {"folder_id": 1, "file_name": name, "file_extension": "pdf", "position": position,
            "url": f"{SUTTON_FILES}{position:04d}/{file}.pdf?disposition=inline"}


SUTTON_PAGES = {
    SUTTON_TOP: nuxt_page("23839199", [
        sutton_file("Notice of Meetings 2026-2027", "Notice-of-Meetings", 1),
        sutton_folder("Online Policy Manual", f"{SUTTON}/online-policy-manual/23839288", 2),
        sutton_folder("2026-2027", SUTTON_2027, 3), sutton_folder("2025-2026", SUTTON_2026, 4),
        sutton_folder("2024-2025", SUTTON_2025, 5), sutton_folder("SC Goals", f"{SUTTON}/sc-goals/23839653", 12)],
        name="School Committee"),
    SUTTON_2027: nuxt_page("28258242", [
        sutton_folder("Agendas", SUTTON_AGENDAS, 1), sutton_folder("Minutes", SUTTON_MINUTES, 2),
        sutton_folder("School Committee Packets", SUTTON_PACKETS, 3),
        sutton_folder("Budget & Finance Subcommittee", SUTTON_BUDGET, 4),
        # A folder that names a board besides its kind is that board's, not the School Committee's.
        sutton_folder("Policy Subcommittee Minutes", f"{SUTTON}/2026-2027/policy-minutes/30546936", 5)], name="2026-2027"),
    # The year before holds its agendas, minutes and packets in one folder, named for both, which isn't read.
    SUTTON_2026: nuxt_page("23839554", [
        sutton_folder("Agenda, Minutes & School Committee Packets", f"{SUTTON}/2025-2026/agenda/23839555", 1),
        sutton_file("00  - Notice of Meetings 2025-2026", "Notice", 2)], name="2025-2026"),
    # Newest first, as Sutton lists them; a handout filed with them says what it is, and isn't an agenda.
    SUTTON_AGENDAS: nuxt_page("28258243", [
        sutton_file("October 26, 2026", "01---Agenda-10-26-26", 1), sutton_file("October 5, 2026", "01---Agenda-10-05-26", 2),
        sutton_file("Budget Presentation October 5, 2026", "Budget", 3), sutton_file("June 1, 2026", "01---Agenda-06-01-26", 4),
        sutton_file("June 1, 2026 - Revised", "01---Agenda-06-01-26-Revised", 0)],
        name="Agendas"),
    SUTTON_MINUTES: nuxt_page("28258245", [sutton_file("October 5, 2026", "Minutes-10-05-26", 1)], name="Minutes"),
}
SUTTON_BOARD = {"board": "School Committee", "source_name": "Sutton Public Schools"}


def test_an_apptegy_folder_of_school_years():
    # A school year is kept while it ends in since's year or later; folders named otherwise aren't years.
    assert apptegy.year_folders(SUTTON_PAGES[SUTTON_TOP], SUTTON_TOP, "2026-07-01") == [SUTTON_2027, SUTTON_2026]
    assert apptegy.year_folders(SUTTON_PAGES[SUTTON_TOP], SUTTON_TOP, "2027-01-01") == [SUTTON_2027]
    # Manchester's calendar years read as before.
    assert apptegy.year_folders(MANSD_PAGES[MANSD_AGENDAS], MANSD_AGENDAS, "2026-01-01") == [MANSD_AGENDAS_2026]


def test_an_apptegy_years_folders_of_agendas_and_minutes():
    assert apptegy.folder_name(SUTTON_PAGES[SUTTON_AGENDAS]) == "Agendas"
    assert [apptegy.folder_kind(n) for n in ("Agendas", "Minutes", "2026 Agendas", "School Committee Packets",
                                             "Agenda, Minutes & School Committee Packets")] == [
        "agenda", "minutes", "agenda", None, None]
    # Only the year's folders named for one kind are read: not its packets' or a subcommittee's.
    assert apptegy.kind_folders(SUTTON_PAGES[SUTTON_2027], SUTTON_2027) == [SUTTON_AGENDAS, SUTTON_MINUTES]
    assert apptegy.kind_folders(SUTTON_PAGES[SUTTON_2026], SUTTON_2026) == []


def test_a_file_named_by_its_date_alone_is_the_kind_its_folder_says():
    links = linkpage.LINK.findall(linkpage.as_links(SUTTON_PAGES[SUTTON_AGENDAS], {}))
    # The handout's name says what it is, and it isn't an agenda.
    # Newest meeting first; a date with a version's word ("Revised") is still named by its date, and comes first.
    assert [label for _, label in links] == ["October 26, 2026 Agenda", "October 5, 2026 Agenda",
                                             "June 1, 2026 - Revised Agenda", "June 1, 2026 Agenda"]
    assert [label for _, label in linkpage.LINK.findall(linkpage.as_links(SUTTON_PAGES[SUTTON_MINUTES], {}))] == [
        "October 5, 2026 Minutes"]
    # A folder that doesn't say what it holds gives its files no kind: a date alone isn't read.
    assert linkpage.LINK.findall(linkpage.as_links(nuxt_page("1", [sutton_file("October 5, 2026", "x", 1)],
                                                             name="School Committee Packets"), {})) == []
    # Manchester's files, whose names say what they are, read as before.
    assert [label for _, label in linkpage.LINK.findall(linkpage.as_links(
        nuxt_page("24536539", [mansd_file("2026-9-14 BOSC Agenda", 30), mansd_file("2026-9-14 Memo", 31)],
                  name="Full Board Agendas"), {}))] == ["2026-9-14 BOSC Agenda"]



@pytest.mark.parametrize("listed", ["newest first", "oldest first"])
def test_a_meetings_latest_file_is_first_whatever_order_the_folder_keeps(listed):
    # Two agendas of one meeting, neither revised, and other meetings', in a folder listing newest first
    # (as Sutton's do) or oldest first (as Manchester's do): the one listed as newer comes first, either way.
    files = [("October 26, 2026", "oct26"), ("October 5, 2026", "oct5-second"), ("October 5, 2026", "oct5-first"),
             ("September 14, 2026", "sep14")]
    if listed == "oldest first":
        files.reverse()
    items = [sutton_file(name, file, i + 1) for i, (name, file) in enumerate(files)]
    links = linkpage.LINK.findall(apptegy.folder_links(items, lambda name: "agenda", "agenda"))
    assert [url.split("/")[-1].split(".")[0] for url, _ in links] == ["oct26", "oct5-second", "oct5-first", "sep14"]
    # A revised one comes first wherever it's listed.
    revised = [sutton_file("October 5, 2026 - Revised", "oct5-revised", 1 if listed == "oldest first" else 9), *items]
    links = linkpage.LINK.findall(apptegy.folder_links(revised, lambda name: "agenda", "agenda"))
    assert [url.split("/")[-1].split(".")[0] for url, _ in links][1] == "oct5-revised"
    found, _ = linkpage.meetings(apptegy.folder_links(revised, lambda name: "agenda", "agenda"), SUTTON_AGENDAS,
                                 {"since": "2026-01-01", "one_meeting_a_day": True}, "School Committee")
    assert next(m for m in found if m["date"] == "2026-10-05")["agenda_url"].endswith("oct5-revised.pdf?disposition=inline")

def test_a_school_committees_folder_of_school_years(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = {**methuen(), "pages": {SUTTON_TOP: SUTTON_BOARD}}
    linkpage.check(town)
    status, store, client = run(town, tmp_path, FakeLinkPage(replaced=SUTTON_PAGES), now=datetime(2026, 12, 14, 7, 0, tzinfo=TZ))
    assert not status["errors"]
    # The school years from since on, and the current year's agendas and minutes folders, are read; the
    # packets', a subcommittee's and an older year's aren't.
    assert {SUTTON_TOP, SUTTON_2027, SUTTON_2026, SUTTON_AGENDAS, SUTTON_MINUTES} <= set(client.urls)
    assert not {SUTTON_PACKETS, SUTTON_BUDGET, SUTTON_2025} & set(client.urls)
    school = {m["date"]: m for m in store.values() if m["source_name"] == "Sutton Public Schools"}
    assert sorted(school) == ["2026-06-01", "2026-10-05", "2026-10-26"]
    assert {m["body"] for m in school.values()} == {"School Committee"}
    assert school["2026-10-05"]["agenda_url"].endswith("01---Agenda-10-05-26.pdf?disposition=inline")
    assert school["2026-10-05"]["minutes_url"].endswith("Minutes-10-05-26.pdf?disposition=inline")
    assert school["2026-10-05"]["agendas"] and school["2026-10-05"]["minutes"]
    assert school["2026-10-26"]["agendas"] and not school["2026-10-26"].get("minutes_url")
    # The revised agenda is the meeting's, though Sutton lists it last.
    assert school["2026-06-01"]["agenda_url"].endswith("01---Agenda-06-01-26-Revised.pdf?disposition=inline")

def test_a_page_with_settings_of_its_own(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = {**methuen(), "pages": {MANSD_AGENDAS: MANSD_BOARD}}
    linkpage.check(town)
    status, store, client = run(town, tmp_path, FakeLinkPage(replaced=MANSD_PAGES))
    assert not status["errors"]
    # The folders of years are read through 2026 (since), not 2025.
    assert MANSD_AGENDAS_2026 in client.urls and MANSD_MINUTES_2026 in client.urls and MANSD_AGENDAS_2025 not in client.urls
    school = {k: m for k, m in store.items() if m["body"] == "Board of School Committee"}
    assert sorted(school) == ["page-2026-09-14-board-of-school-committee-bosc",
                              "page-2026-10-26-board-of-school-committee-bosc",
                              "page-2026-10-26-board-of-school-committee-bosc-on-donation"]
    meeting = school["page-2026-09-14-board-of-school-committee-bosc"]
    assert meeting["source_name"] == "Manchester School District" and meeting["source_url"] == MANSD_AGENDAS
    assert meeting["agendas"][0]["posted_on"] == meeting["minutes"][0]["posted_on"] == "the Manchester School District website"
    # The table's own page is read as before, with its own source.
    methuen_meetings = [m for m in store.values() if m["body"] == "School Committee"]
    assert methuen_meetings and {m["source_name"] for m in methuen_meetings} == {"Methuen Public Schools"}
    assert all(d["posted_on"] != "the Manchester School District website"
               for m in methuen_meetings for d in m.get("agendas", []) + m.get("minutes", []))
    # Its source is named on the About page once, with its page.
    assert build_site.page_sources(town) == [{"name": "Manchester School District", "url": MANSD_AGENDAS}]
    town["ical_meetings"] = {"source_name": "Manchester School District", "page_url": "https://www.mansd.org/page/calendar-bosc"}
    assert build_site.page_sources(town) == []


# ---- Documents posted as web pages: Cambridge Public Schools' agendas -----------------------------

CAMBRIDGE = "https://portal.cpsd.us/school_committee/"
CAMBRIDGE_AGENDA = CAMBRIDGE + "view_agenda.php?meetingID=592"
# A row of the School Committee's table, trimmed: its agenda is a page of the portal, its minutes a PDF.
CAMBRIDGE_PAGE = """<table><tr><th>Date</th><th>Title</th><th>Start Time</th><th></th></tr>
<tr><td>2026-10-20</td><td>Regular Meeting</td><td>06:00 pm</td>
<td><a href="notices/627_2026-10-20_2026-10-15.pdf" title="Notice">Notice (pdf)</a>
<a href="view_agenda.php?meetingID=592" title="Agenda">Agenda</a>
<a href="admin/minutes/627_2026-10-20.pdf" title="Minutes">Minutes</a></td></tr></table>"""
CAMBRIDGE_AGENDA_PAGE = """<html><head><script>var x = 1;</script></head><body>
<h2>Regular Meeting | Agenda</h2><p>October 20, 2026 | 06:00 pm</p>
<p>1. Public Comment (3 Minutes):</p><p>2. Student School Committee Report:</p></body></html>"""


def cambridge(**more) -> dict:
    """[page_meetings] for Cambridge's School Committee: its agendas are pages of the portal."""
    return {"page_url": CAMBRIDGE, "source_name": "Cambridge Public Schools", "since": "2026-01-01",
            "body": "School Committee", "name_columns": ["Title"], "page_documents": r"/view_agenda\.php\?", **more}


def test_a_web_page_named_by_page_documents_is_a_document():
    found, _ = linkpage.meetings(CAMBRIDGE_PAGE, CAMBRIDGE, cambridge())
    assert found[0]["agenda_url"] == CAMBRIDGE_AGENDA
    assert found[0]["minutes_url"] == CAMBRIDGE + "admin/minutes/627_2026-10-20.pdf"
    # Without page_documents, the page is only a link.
    found, _ = linkpage.meetings(CAMBRIDGE_PAGE, CAMBRIDGE, {k: v for k, v in cambridge().items() if k != "page_documents"})
    assert "agenda_url" not in found[0] and "Agenda" in [link["text"] for link in found[0]["links"]]


def test_a_web_page_document_under_a_dated_line_is_its_meetings():
    # Lines of dates with each meeting's links under them, outside a table.
    page = """<p>October 20, 2026 Regular Meeting</p><p><a href="view_agenda.php?meetingID=592">Agenda</a></p>
<p><a href="admin/minutes/627_2026-10-20.pdf">Minutes</a></p>"""
    found, unrecognized = linkpage.meetings(page, CAMBRIDGE, cambridge(name_columns=None))
    assert not unrecognized and len(found) == 1
    assert (found[0]["date"], found[0]["agenda_url"]) == ("2026-10-20", CAMBRIDGE_AGENDA)
    assert found[0]["minutes_url"] == CAMBRIDGE + "admin/minutes/627_2026-10-20.pdf"


def test_a_web_page_document_is_saved_as_a_pdf_of_its_text(config, tmp_path, monkeypatch):
    town = copy.deepcopy(config)
    town["page_meetings"] = cambridge()
    linkpage.check(town)
    pages = {CAMBRIDGE: CAMBRIDGE_PAGE, CAMBRIDGE_AGENDA: CAMBRIDGE_AGENDA_PAGE}
    status, store, _ = run(town, tmp_path, FakeLinkPage(replaced=pages))
    assert not status["errors"] and status["documents_added"] == 2
    agenda = store["page-2026-10-20-regular-meeting"]["agendas"][0]
    assert (agenda["source_url"], agenda["converted_from"], agenda["has_text"]) == (CAMBRIDGE_AGENDA, "html", True)
    assert agenda["posted_on"] == "the Cambridge Public Schools website"
    text = pdftext.plain_text((tmp_path / "meetings" / "agendas" / agenda["file"]).read_bytes())
    assert "Public Comment (3 Minutes)" in text and "var x" not in text
    # While the meeting is upcoming its page is read again, and saved again only if its text changed.
    status, store, client = run(town, tmp_path, FakeLinkPage(replaced=pages))
    assert CAMBRIDGE_AGENDA in client.urls and status["documents_rechecked"] == 1 and status["documents_added"] == 0
    assert len(store["page-2026-10-20-regular-meeting"]["agendas"]) == 1
    # A page whose markup changed but not its text, made as other bytes (as another fpdf2 might write it), is unchanged.
    real = htmlfile.to_pdf
    monkeypatch.setattr(htmlfile, "to_pdf", lambda page: real(page) + b"\n% another writer\n")
    reworded = {**pages, CAMBRIDGE_AGENDA: CAMBRIDGE_AGENDA_PAGE.replace("<p>", '<p class="item">')}
    status, store, _ = run(town, tmp_path, FakeLinkPage(replaced=reworded))
    assert status["documents_rechecked"] == 1 and status["documents_changed"] == 0
    assert len(store["page-2026-10-20-regular-meeting"]["agendas"]) == 1
    monkeypatch.setattr(htmlfile, "to_pdf", real)
    changed = {**pages, CAMBRIDGE_AGENDA: CAMBRIDGE_AGENDA_PAGE.replace("3 Minutes", "2 Minutes")}
    status, store, _ = run(town, tmp_path, FakeLinkPage(replaced=changed))
    assert status["documents_changed"] == 1 and len(store["page-2026-10-20-regular-meeting"]["agendas"]) == 2
    # Once the meeting has passed, it isn't read again.
    _, _, client = run(town, tmp_path, FakeLinkPage(replaced=changed), now=datetime(2026, 10, 21, 7, 0, tzinfo=TZ))
    assert CAMBRIDGE_AGENDA not in client.urls


def test_a_web_page_document_with_no_text_is_an_error(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = cambridge()
    status, store, _ = run(town, tmp_path, FakeLinkPage(replaced={CAMBRIDGE: CAMBRIDGE_PAGE,
                                                                   CAMBRIDGE_AGENDA: "<html><body></body></html>"}))
    assert status["errors"] == [f"{CAMBRIDGE_AGENDA}: a page with no text"]
    assert not store["page-2026-10-20-regular-meeting"].get("agendas")


@pytest.mark.parametrize("page, message", [
    ({"source_name": "Manchester School District"}, "needs a board"),
    ({"board": "Board of School Committee", "body": "x"}, "not body"),
    ({"board": "Board of School Committee", "one_meeting_a_day": "no"}, "one_meeting_a_day must be true or false"),
    ({"board": "Board of School Committee", "other_pages": ["minutes"]}, "other_pages must list addresses"),
    ({"board": "Board of School Committee", "exclude_pattern": "("}, "exclude_pattern isn't a regular expression"),
    ({"board": "Board of School Committee", "name_ignore_pattern": "("}, "name_ignore_pattern isn't a regular expression"),
    # The table's patterns hold for its pages: no town's page has patterns of its own.
    ({"board": "Board of School Committee", "agenda_pattern": "Agenda"}, "not agenda_pattern"),
])
def test_a_pages_own_settings_are_checked(config, page, message):
    town = copy.deepcopy(config)
    town["page_meetings"] = {**methuen(), "pages": {MANSD_AGENDAS: page}}
    with pytest.raises(SystemExit, match=message):
        linkpage.check(town)


SQUARESPACE_AGENDAS = "https://www.mrpsvt.org/2026-agendas-meeting-documents"
SQUARESPACE_MINUTES = "https://www.mrpsvt.org/2026-minutes"


def squarespace() -> tuple[list[dict], list[str]]:
    """Montpelier Roxbury Public Schools' agendas and minutes blogs (Squarespace), read as one list, one
    meeting a day, as its [page_meetings] would."""
    settings = {"page_url": SQUARESPACE_AGENDAS, "source_name": "Montpelier Roxbury Public Schools",
                "since": "2026-01-01", "body": "School Board", "one_meeting_a_day": True}
    minutes = (FIXTURES / "linkpage_squarespace_minutes.html").read_text(encoding="utf-8")
    return linkpage.meetings((FIXTURES / "linkpage_squarespace_agendas.html").read_text(encoding="utf-8"),
                             SQUARESPACE_AGENDAS, settings, more=[(minutes, SQUARESPACE_MINUTES)])


def test_squarespace_blog_posts_are_dated_by_their_titles():
    # Each post is its title's meeting ("12-2-26" too), never the day it was posted (its meta's
    # <time>: December 11, November 30, December 3), and the footer's phone number is no date.
    found, unrecognized = squarespace()
    assert [m["date"] for m in found] == ["2026-12-16", "2026-12-02", "2026-06-17"]
    assert unrecognized == []
    assert {m["body"] for m in found} == {"School Board"}


def test_squarespace_blog_posts_link_their_bodies_documents():
    found, _ = squarespace()
    by_date = {m["date"]: m for m in found}
    doc = "https://docs.google.com/document/d/{}/edit?usp=sharing"
    assert by_date["2026-12-16"]["agenda_url"] == doc.format("15eUNug5tiWTyvyIDqCPCwVvTrthZA0vx8QMFgLegrck")
    assert "minutes_url" not in by_date["2026-12-16"]
    assert by_date["2026-12-02"]["agenda_url"] == doc.format("15UXjIxRJrCwYw81ibFDWAULx2BRQSeoHSPdmI640l1M")
    assert by_date["2026-12-02"]["minutes_url"] == doc.format("1S-HphEMyjR-PykxwXonFSs-bi6e57qe_64-E2vZ23J4")
    # A link labelled only with its date is what the post's title says it is: "06-17-2026 Minutes".
    assert by_date["2026-06-17"]["minutes_url"] == doc.format("16ud8n5FTaPhXcs3_N_ycZSn-76lN7eE9Ldj2tInrPyw")
    # The packet folders are kept as links; the posts' own pages, categories and tags aren't.
    assert by_date["2026-12-16"]["links"] == [
        {"url": "https://drive.google.com/drive/folders/1h0pKP5YXSQAnH3UtxUQZTZhc10wV2MFP?usp=sharing",
         "text": "Meeting Docs"}]
    assert not any(urlparse(link["url"]).hostname == "www.mrpsvt.org" for m in found for link in m["links"])


def test_squarespace_blog_post_names_leave_out_document_words():
    # "Agenda and Meeting Docs", "Agenda & Meeting Documents", "Minutes (draft)": words for the post's
    # documents, so a day's agenda and minutes posts name one meeting, with one_meeting_a_day or without.
    entries = linkpage.entries((FIXTURES / "linkpage_squarespace_agendas.html").read_text(encoding="utf-8"),
                               SQUARESPACE_AGENDAS)
    assert [(e["date"], e["name"]) for e in entries] == [("2026-12-16", ""), ("2026-12-02", ""), ("2026-06-17", "")]
    settings = {"page_url": SQUARESPACE_AGENDAS, "source_name": "Montpelier Roxbury Public Schools",
                "since": "2026-01-01", "body": "School Board"}
    minutes = (FIXTURES / "linkpage_squarespace_minutes.html").read_text(encoding="utf-8")
    found, _ = linkpage.meetings((FIXTURES / "linkpage_squarespace_agendas.html").read_text(encoding="utf-8"),
                                 SQUARESPACE_AGENDAS, settings, more=[(minutes, SQUARESPACE_MINUTES)])
    assert [(m["date"], "agenda_url" in m, "minutes_url" in m) for m in found] == [
        ("2026-12-16", True, False), ("2026-12-02", True, True), ("2026-06-17", True, True)]


def post(title: str, body: str, meta: str = '<div class="Blog-meta BlogList-item-meta"><time>December 11, 2026</time>'
         '<a href="/blog/tag/x">12-16-2026</a></div>') -> str:
    return f'<article class="BlogList-item hentry">{title}<div class="BlogList-item-body">{body}</div>{meta}</article>'


DOC = '<a href="https://docs.google.com/document/d/{}/edit">{}</a>'


def test_squarespace_blog_post_reads_a_short_dated_link_and_a_heading_title():
    page = (post('<h1 class="BlogList-item-title"><a href="/blog/m">12-2-26 Minutes</a></h1>', DOC.format("m1" * 11, "12-2-26"))
            + post('<a class="BlogList-item-title" href="/blog/a">12-2-26 Agenda</a>', DOC.format("a1" * 11, "Agenda")))
    found, _ = linkpage.meetings(page, "https://example.org/blog", {"page_url": "https://example.org/blog",
                                 "source_name": "District", "since": "2026-01-01", "body": "School Board"})
    assert [(m["date"], m.get("minutes_url"), m.get("agenda_url")) for m in found] == [
        ("2026-12-02", "https://docs.google.com/document/d/m1m1m1m1m1m1m1m1m1m1m1/edit", "https://docs.google.com/document/d/a1a1a1a1a1a1a1a1a1a1a1/edit")]


def test_squarespace_blog_post_without_a_dated_title_is_read_as_any_links():
    # A post whose title has no date leaves its links to the page's other rules: here, a link dated by its label.
    page = post('<a class="BlogList-item-title" href="/blog/n">News</a>', DOC.format("n1" * 11, "October 5, 2026 Agenda"))
    assert ("2026-10-05", "https://docs.google.com/document/d/n1n1n1n1n1n1n1n1n1n1n1/edit") in [
        (e["date"], e["links"][0]["url"]) for e in linkpage.entries(page, "https://example.org/blog")]


def test_squarespace_blog_post_runs_to_its_meta_past_an_inner_article():
    page = post('<a class="BlogList-item-title" href="/blog/a">12-16-2026 Agenda</a>',
                '<article class="embed"><a href="/y">Read more</a></article>' + DOC.format("a2" * 11, "Agenda"))
    [entry] = linkpage.entries(page, "https://example.org/blog")
    assert [link["text"] for link in entry["links"]] == ["Read more", "Agenda"]


def test_squarespace_blog_posts_leave_the_lines_around_them_apart():
    # A dated line before the blog heads the undated document after it, without the blog's text in between.
    page = ("<div>October 5, 2026 Board" + post('<a class="BlogList-item-title" href="/blog/a">12-16-2026 Agenda</a>',
                                                 DOC.format("a3" * 11, "Agenda"))
            + ' Special notes<p><a href="https://example.org/packet.pdf">Packet</a></p></div>')
    names = {e["date"]: e["name"] for e in linkpage.entries(page, "https://example.org/blog")}
    assert names["2026-10-05"] == "Board"


def test_squarespace_blog_post_names_keep_their_own_ands():
    # Only the words for the post's documents go: "Finance & Facilities Committee" keeps its "&", and is the
    # committee [page_meetings.bodies] names.
    page = post('<a class="BlogList-item-title" href="/blog/f">12-16-2026 Finance & Facilities Committee Agenda</a>',
                DOC.format("f1" * 11, "Agenda"))
    settings = {"page_url": "https://example.org/blog", "source_name": "District", "since": "2026-01-01",
                "body": "School Board", "bodies": {"Finance & Facilities Committee": "School Board Finance Committee"}}
    found, unrecognized = linkpage.meetings(page, "https://example.org/blog", settings)
    assert [(m["body"], m["name"]) for m in found] == [("School Board Finance Committee", "Finance & Facilities Committee")]
    assert unrecognized == []


def test_squarespace_blog_posts_of_a_special_meeting_name_one_meeting():
    page = (post('<a class="BlogList-item-title" href="/blog/a">12-16-2026 Special Meeting Docs</a>',
                 DOC.format("a4" * 11, "Agenda"))
            + post('<a class="BlogList-item-title" href="/blog/m">12-16-2026 Special Meeting Minutes</a>',
                   DOC.format("m4" * 11, "Minutes")))
    found, _ = linkpage.meetings(page, "https://example.org/blog", {"page_url": "https://example.org/blog",
                                 "source_name": "District", "since": "2026-01-01", "body": "School Board"})
    assert [(m["name"], m["special"], "agenda_url" in m, "minutes_url" in m) for m in found] == [
        ("Special Meeting", True, True, True)]


def test_squarespace_last_blog_post_without_meta_runs_past_an_inner_article():
    page = ("<section>" + post('<a class="BlogList-item-title" href="/blog/a">12-16-2026 Agenda</a>',
                               '<article class="embed"><a href="/y">R</a></article>' + DOC.format("a5" * 11, "Agenda"),
                               meta="")
            + '</section><footer><a href="https://example.org/blog/a">Read More</a></footer>')
    [entry] = linkpage.entries(page, "https://example.org/blog")
    assert [link["text"] for link in entry["links"]] == ["R", "Agenda"]


def test_squarespace_blog_post_leaves_out_its_read_more_link():
    page = post('<a class="BlogList-item-title" href="/blog/a">12-16-2026 Agenda</a>',
                DOC.format("a6" * 11, "Agenda") + '<a class="BlogList-item-readmore" href="/blog/a">Read More</a>')
    [entry] = linkpage.entries(page, "https://example.org/blog")
    assert [link["text"] for link in entry["links"]] == ["Agenda"]


def test_a_rows_date_with_no_year_its_weekday_dates():
    """A row that gives its weekday but not its year ("Monday, October 26") is in the year, near the row
    before it in its table, where that day is that weekday, and its name is without them; a weekday that
    fits no such year, or a word that only starts like one, isn't guessed at, nor is a row of another table."""
    row = '<tr><td>{}</td><td><a href="https://example.org/{}.pdf">Agenda</a></td></tr>'

    def table(*names):
        return "<table>" + "".join(row.format(name, name.replace(" ", "")) for name in names) + "</table>"
    page = table("Regular Meeting: Monday, November 9, 2026", "Special Meeting: Monday, October 26",
                 "Special Meeting: Wednesday, October 13", "Special Meeting: October 5", "Monthly October 26",
                 "Annual Meeting: Mon. May 4")
    found = linkpage.entries(page, "https://example.org/board")
    assert [(e["date"], e["name"]) for e in found] == [
        ("2026-11-09", "Regular Meeting: Monday"), ("2026-10-26", "Special Meeting"),
        (None, "Special Meeting: Wednesday, October 13"), (None, "Special Meeting: October 5"),
        (None, "Monthly October 26"), ("2026-05-04", "Annual Meeting")]
    # 2020's calendar is 2026's from March on: an older year's table isn't dated by the newer one's rows.
    page = table("Regular Meeting: Monday, November 9, 2026") + "<h2>2020</h2>" + table("Monday, October 26")
    assert [e["date"] for e in linkpage.entries(page, "https://example.org")] == ["2026-11-09", None]


# ---- An Apptegy page's accordion, a panel a meeting ---------------------------------------------

ANDOVER = "https://www.aps1.net/page/presentations"
ANDOVER_FILES = "https://files-backend.assets.thrillshare.com/documents/asset/uploaded_file/4617/Aps/"


def apptegy_page(tree: dict) -> str:
    """An Apptegy page as the site serves it: its content only in its script's JSON
    (window.clientWorkStateTemp = JSON.parse("...")), its panels' titles in their properties."""
    state = json.dumps(json.dumps({"page": {"content": {"structure": tree}}}))[1:-1]
    return f'<html><body><div id="app"></div><script>window.clientWorkStateTemp = JSON.parse("{state}")</script></body></html>'


def panel(title: str, body: str) -> dict:
    return {"type": "CONTENT_NODE_PANEL", "name": "Accordion Panel", "properties": {"text": title, "panelExpanded": True},
            "nodes": [{"type": "CONTENT_NODE_TEXT", "content": {"html": body}}]}


def andover_page() -> str:
    """Andover Public Schools' "School Committee Meeting Archive" (Apptegy), trimmed: an accordion, a panel a meeting
    titled by its date, linking its agenda (a file, or a short link), its presentations (short links) and its
    video. One panel's year is mistyped ("October 1, 2027", between October 15 and September 17, 2026)."""
    return apptegy_page({"type": "BASE_COLUMN", "nodes": [
        {"type": "CONTENT_NODE_HEADING", "content": {"html": "<h3>School Committee Meeting Archive</h3>"}},
        {"type": "CONTENT_NODE_ACCORDION", "nodes": [
            panel("December 10, 2026",
                  f'<p><a href="{ANDOVER_FILES}ce6c/SC-Agenda-12.10.26-final.pdf?disposition=inline">Agenda and Meeting '
                  'Materials</a></p><p>Presentations</p><ul><li><p><a href="https://aptg.co/Gp6Nt8">FY28 Preliminary Budget '
                  'Presentation</a></p></li></ul><p><a href="https://www.youtube.com/live/eSIhuPphIcA?si=x">Video</a></p>'),
            panel("November 12, 2026",
                  '<p><a href="https://aptg.co/QxyP5y">Agenda and Meeting Materials</a></p><ul><li><p>'
                  '<a href="https://aptg.co/DtMGJZ">APS Bullying Presentation</a></p></li></ul>'
                  '<p><a href="https://www.youtube.com/live/ZpDIQvM0axk">Video</a></p>'),
            panel("October 1, 2027", '<p><a href="https://youtu.be/kd9ZfInQXX4">Video</a></p>'),
            panel("September 17, 2026", f'<p><a href="{ANDOVER_FILES}9f0a/SC-Agenda-9.17.26.pdf">Agenda</a></p>')]}]})


def andover() -> dict:
    return {"page_url": ANDOVER, "source_name": "Andover Public Schools", "since": "2026-07-01", "body": "School Committee"}


def test_an_apptegy_accordions_panels_are_read_by_their_own_titles():
    asked = []

    def resolve(url):
        asked.append(url)
        return f"{ANDOVER_FILES}resolved/{url.rsplit('/', 1)[1]}.pdf"

    found, unrecognized = linkpage.meetings(andover_page(), ANDOVER, andover(), resolve=resolve)
    found = {m["date"]: m for m in found}
    assert sorted(found) == ["2026-09-17", "2026-11-12", "2026-12-10", "2027-10-01"] and not unrecognized
    december = found["2026-12-10"]
    assert december["agenda_url"] == f"{ANDOVER_FILES}ce6c/SC-Agenda-12.10.26-final.pdf?disposition=inline"
    assert (december["video_id"], december["body"]) == ("eSIhuPphIcA", "School Committee")
    # A short link labelled as the agenda is followed, and is the agenda; a presentation's isn't followed.
    assert found["2026-11-12"]["agenda_url"] == f"{ANDOVER_FILES}resolved/QxyP5y.pdf"
    assert asked == ["https://aptg.co/QxyP5y"]
    # Without panels, or with panels titled otherwise than by a date ("FAQ"), an Apptegy page is read as it is drawn.
    assert apptegy.content_html(apptegy_page({"type": "BASE_COLUMN", "nodes": []})) is None
    assert apptegy.content_html(apptegy_page({"type": "CONTENT_NODE_ACCORDION", "nodes": [
        panel("Meeting Schedule", "<p>Thursdays</p>"), panel("2025-2026", "<p>See the calendar</p>")]})) is None
    assert "<h4>December 10, 2026</h4>" in apptegy.content_html(andover_page())


def test_a_meeting_dated_far_ahead_with_a_recording_is_reported_not_recorded(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = andover()
    client = FakeLinkPage(replaced={ANDOVER: andover_page()})
    client.SHORT_LINKS = {**FakeLinkPage.SHORT_LINKS, "https://aptg.co/QxyP5y": f"{ANDOVER_FILES}c1/SC-Agenda-11.12.26.pdf"}
    status, store, _ = run(town, tmp_path, client, now=datetime(2026, 12, 15, 7, 0, tzinfo=TZ))
    assert sorted(m["date"] for m in store.values()) == ["2026-09-17", "2026-11-12", "2026-12-10"]
    assert status["new_unrecognized"] == [
        "School Committee (2027-10-01): dated more than 90 days ahead, with a recording or minutes"]


@pytest.mark.parametrize("name, year", [
    ("2026", True), ("2025-2026", True), ("2025-26", True), ("SC Minutes SY: 2025-2026", True), ("2026 Agendas", True),
    ("School Year 2025-2026", True),
    # Another body's folder, an archive of many years, a year and a month, two years.
    ("Policy Subcommittee 2025-2026", False), ("SC Minutes  Archive: 2009-2020", False), ("2026-03", False),
    ("2024 and 2025", False), ("Resources", False)])
def test_a_folder_of_years_name(name, year):
    assert apptegy.year_name(name) is year


def test_an_apptegy_folder_of_years_named_with_words():
    top = "https://www.aps1.net/documents/school-committee/meeting-minutes/school-committee-minutes/18904148"
    folder = lambda name, i: {"id": i, "folder_name": name, "isFolder": True, "position": i,
                              "url": f"/documents/school-committee/x/{i}"}
    page = nuxt_page("18904148", [folder("SC Minutes SY: 2026-2027", 1), folder("SC Minutes SY: 2025-2026", 2),
                                  folder("SC Minutes SY: 2024-2025", 3), folder("SC Minutes  Archive: 2009-2020", 4),
                                  folder("Policy Subcommittee 2026-2027", 5)])
    assert apptegy.year_folders(page, top, "2026-07-01") == ["https://www.aps1.net/documents/school-committee/x/1",
                                                             "https://www.aps1.net/documents/school-committee/x/2"]


def test_an_underscore_parts_a_labels_words():
    assert linkpage.kind_of("10-1-2026 SC Minutes_", {}) == "minutes"
    assert linkpage.kind_of("SC_Agenda_11-17-26", {}) == "agenda"


# ---- A SharpSchool page a meeting ([page_meetings] child_pages) ------------------------------------

QPS = "https://www.quincypublicschools.com"
QPS_BOARD = f"{QPS}/school_committee/agendas_and_minutes"
QPS_YEAR = f"{QPS_BOARD}/2026-2027"


def sharpschool_page(title: str, content: str, menu: list[tuple[str, str]] = ()) -> str:
    """A SharpSchool page as Quincy Public Schools' site serves it, trimmed: its menu of the site's pages (every page
    under the board's), its breadcrumbs ending with its title, its portlets, and its footer."""
    links = "".join(f'<li><a href="{path}">{label}</a></li>' for path, label in menu)
    return (f'<html><body><div id="sub-content-left"><ul>{links}</ul></div><div id="main-content"><div id="breadcrumbs">'
            f'<nav><a href="/">Quincy Public Schools</a> &raquo; <span aria-label="Current Page" '
            f'id="spanBreadcrumbPageId">{title}</span></nav></div><div class="ptl_page">{content}</div></div>'
            '<!-- END #content-wrapper --><div id="footer"><a href="/our_district/accessibility.pdf">Accessibility '
            'Policy 1/1/2026</a></div></body></html>')


def qps_meeting(day: str, minutes: bool = True) -> str:
    """A meeting's page: its title, when it was posted, its time, its agenda and minutes (Google Docs), its video."""
    docs = "https://docs.google.com/document/d/{}/edit?usp=sharing"
    key = day.replace(" ", "").replace(",", "")
    return sharpschool_page(f"{day} School Committee Meeting", (
        f'<div id="news_content_title">{day} School Committee Meeting</div><div id="news_content_date">Posted on '
        f'11/16/2026</div><div id="news_content_body"><h3>School Committee Regular Meeting</h3><h3>{day} at 6:30 pm</h3>'
        f'<p><a href="{docs.format("Agenda" + key + "x" * 20)}">Meeting Agenda</a></p>'
        + (f'<p><a href="{docs.format("Minutes" + key + "x" * 20)}">Meeting Minutes</a></p>' if minutes else "")
        + '</div><iframe src="https://www.youtube.com/embed/zfxEMoxhUmU?si=x" title="YouTube video player"></iframe>'))


QPS_MENU = [("/school_committee", "School Committee"), ("/school_committee/agendas_and_minutes", "Agendas and Minutes"),
            ("/school_committee/agendas_and_minutes/2026-2027", "2026-2027"),
            ("/school_committee/agendas_and_minutes/2026-2027/december_9__2026_school_committee_meeting",
             "December 9, 2026 School Committee Meeting"),
            ("/school_committee/agendas_and_minutes/2026-2027/november_18__2026_school_committee_meeting",
             "November 18, 2026 School Committee Meeting"),
            ("/school_committee/agendas_and_minutes/2025-2026", "2025-2026"),
            ("/school_committee/agendas_and_minutes/2025-2026/june_10__2026_school_committe_meeting",
             "June 10, 2026 School Committee Meeting"),
            ("/school_committee/agendas_and_minutes/2025-2026/committee_page_template", "Committee Page Template"),
            ("/school_committee/quincy_school_committee_members", "School Committee Members")]
QPS_PAGES = {
    QPS_BOARD: sharpschool_page("Agendas and Minutes", (
        '<p>All agendas and approved minutes are posted here, sorted by school year.</p>'
        '<a href="/school_committee/agendas_and_minutes/2026-2027/december_9__2026_school_committee_meeting">Read More '
        'about December 9, 2026 School Committee Meeting</a>'), QPS_MENU),
    f"{QPS_YEAR}/december_9__2026_school_committee_meeting": qps_meeting("December 9, 2026", minutes=False),
    f"{QPS_YEAR}/november_18__2026_school_committee_meeting": qps_meeting("November 18, 2026"),
}


def quincy_schools() -> dict:
    return {"page_url": QPS_BOARD, "source_name": "Quincy Public Schools", "since": "2026-07-01",
            "body": "School Committee", "child_pages": True}


def test_a_sharpschool_meetings_page_is_read_as_its_meeting():
    entry = sharpschool.meeting_entry(QPS_PAGES[f"{QPS_YEAR}/november_18__2026_school_committee_meeting"],
                                      f"{QPS_YEAR}/november_18__2026_school_committee_meeting")
    assert (entry["date"], entry["name"], entry["time"]) == ("2026-11-18", "School Committee Meeting", "18:30")
    assert [link["text"] for link in entry["links"]] == ["Meeting Agenda", "Meeting Minutes", "Video"]
    # The pages under the board's page, not its siblings or the site's other pages, each once.
    assert [c["url"] for c in sharpschool.child_pages(QPS_PAGES[QPS_BOARD], QPS_BOARD)] == [
        f"{QPS_BOARD}/{path.rsplit('agendas_and_minutes/', 1)[1]}" for path, _ in QPS_MENU[2:8]]


def test_a_meetings_page_leaves_out_another_meetings_links_and_reads_a_content_block_of_more_classes():
    page = qps_meeting("December 9, 2026", minutes=False).replace(
        '<p><a href="https://docs.google.com/document/d/Agenda', '<p><a href="https://docs.google.com/document/d/Nov18'
        'Minutesxxxxxxxxxxxxxxxxxxxx/edit">Minutes of November 18, 2026</a></p><p><a href="https://docs.google.com/'
        'document/d/Agenda').replace('class="ptl_page"', 'class="ptl_page clearfix"')
    entry = sharpschool.meeting_entry(page, f"{QPS_YEAR}/december_9__2026_school_committee_meeting")
    # The last meeting's minutes, up for approval, aren't this meeting's.
    assert [link["text"] for link in entry["links"]] == ["Meeting Agenda", "Video"]
    assert entry["time"] == "18:30"


def test_a_meetings_page_carrying_a_subcommittees_meeting_too_gives_each_its_own_documents(config, tmp_path):
    """Quincy's October 14, 2026 page: the Policy Subcommittee's meeting at 6:00, then the School Committee's at 6:30,
    each with its agenda and minutes, and an embedded Google Doc (not a recording)."""
    docs = "https://docs.google.com/document/d/{}xxxxxxxxxxxxxxxxxxxx/edit"
    october = f"{QPS_YEAR}/october_14__2026_school_committee_meeting"
    page = sharpschool_page("October 14, 2026 School Committee Meeting", (
        '<div id="news_content_date">Posted on 10/09/2026</div><h3>Policy Subcommittee Meeting, 6:00 pm</h3>'
        f'<p><a href="{docs.format("PolicyAgenda")}">Policy Subcommittee Meeting Agenda</a></p>'
        f'<p><a href="{docs.format("PolicyMinutes")}">Policy Subcommittee Meeting Minutes</a></p>'
        f'<h3>School Committee Meeting, 6:30 pm</h3><p><a href="{docs.format("Agenda")}">School Committee Meeting '
        f'Agenda</a></p><p><a href="{docs.format("Minutes")}">School Committee Meeting Minutes</a></p>'
        f'<iframe src="https://www.youtube.com/embed/_5EELb7HxuA"></iframe><iframe src="{docs.format("Agenda")}"></iframe>'))
    entries = sharpschool.meeting_entries(page, october)
    assert [(e["name"], e["time"], [link["text"] for link in e["links"]]) for e in entries] == [
        ("School Committee Meeting", "18:30", ["School Committee Meeting Agenda", "School Committee Meeting Minutes",
                                               "Video"]),
        ("Policy Subcommittee Meeting", "18:00", ["Policy Subcommittee Meeting Agenda",
                                                 "Policy Subcommittee Meeting Minutes"])]
    town = copy.deepcopy(config)
    town["page_meetings"] = {**quincy_schools(), "bodies": {"Policy Subcommittee": "School Committee Policy Subcommittee"}}
    menu = [*QPS_MENU[:3], ("/school_committee/agendas_and_minutes/2026-2027/october_14__2026_school_committee_meeting",
                            "October 14, 2026 School Committee Meeting")]
    client = FakeLinkPage(replaced={QPS_BOARD: sharpschool_page("Agendas and Minutes", "", menu), october: page})
    status, store, _ = run(town, tmp_path, client, now=datetime(2026, 12, 15, 7, 0, tzinfo=TZ))
    assert not status["errors"] and not status.get("new_unrecognized")
    assert sorted((m["body"], m["start_time"]) for m in store.values()) == [
        ("School Committee", "18:30"), ("School Committee Policy Subcommittee", "18:00")]


class FailingPages(FakeLinkPage):
    """The district's site, with some pages failing (a 404 or a timeout)."""

    def __init__(self, failing=(), **kwargs):
        super().__init__(**kwargs)
        self.failing = set(failing)

    def get(self, url):
        if url in self.failing:
            self.urls.append(url)
            raise FetchError(f"{url}: HTTP 404", 404)
        return super().get(url)


def test_a_meetings_page_that_keeps_failing_is_given_up_for_a_week(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = quincy_schools()
    december = f"{QPS_YEAR}/december_9__2026_school_committee_meeting"
    client = FailingPages(failing={december}, replaced=QPS_PAGES)
    now = datetime(2026, 12, 15, 7, 0, tzinfo=TZ)
    for day in range(3):
        status, _, _ = run(town, tmp_path, client, now=now + timedelta(days=day))
        assert any(december in e for e in status["errors"])
    # Given up: not asked for, nor reported, until a week after its last try.
    client.urls.clear()
    status, store, _ = run(town, tmp_path, client, now=now + timedelta(days=3))
    assert december not in client.urls and not status["errors"]
    assert {m["date"] for m in store.values()} == {"2026-11-18"}
    client.urls.clear()
    run(town, tmp_path, client, now=now + timedelta(days=9))
    assert december in client.urls


def test_a_pages_meetings_pages_are_kept_while_the_page_cant_be_read(config, tmp_path):
    town = copy.deepcopy(config)
    main = "https://www.quincypublicschools.com/school_committee"
    town["page_meetings"] = {**quincy_schools(), "page_url": main,
                             "pages": {QPS_BOARD: {"board": "School Committee", "child_pages": True}}}
    town["page_meetings"].pop("child_pages")
    home = '<html><body><p>September 3, 2026 <a href="/sc/agenda-9-3-26.pdf">Agenda</a></p></body></html>'
    client = FailingPages(replaced={**QPS_PAGES, main: home})
    now = datetime(2026, 12, 15, 7, 0, tzinfo=TZ)
    status, _, _ = run(town, tmp_path, client, now=now)
    kept = status["child_pages"]
    assert len(kept) == 2
    client.failing = {QPS_BOARD}
    status, _, _ = run(town, tmp_path, client, now=now + timedelta(days=1))
    assert status["child_pages"] == kept
    # Read again, the board's page reads only the meeting still without minutes, not every one as new.
    client.failing, client.urls = set(), []
    run(town, tmp_path, client, now=now + timedelta(days=2))
    assert [u for u in client.urls if "_meeting" in u] == [f"{QPS_YEAR}/december_9__2026_school_committee_meeting"]


def test_a_boards_meetings_each_on_a_page_of_its_own(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = quincy_schools()
    client = FakeLinkPage(replaced=QPS_PAGES)
    now = datetime(2026, 12, 15, 7, 0, tzinfo=TZ)
    status, store, _ = run(town, tmp_path, client, now=now)
    assert not status["errors"] and not status.get("new_unrecognized")
    november = store["page-2026-11-18-school-committee-meeting"]
    assert (november["body"], november["start_time"], november["video_id"]) == ("School Committee", "18:30", "zfxEMoxhUmU")
    assert november["agendas"] and november["minutes"]
    assert store["page-2026-12-09-school-committee-meeting"]["agendas"]
    # Only the meetings from since on are read (June's isn't), and no year's page: the board's page links its meetings.
    assert not any("june" in u or u == QPS_YEAR for u in client.urls)
    # The next run reads again only the meeting with no minutes yet.
    client.urls.clear()
    status, store, _ = run(town, tmp_path, client, now=now + timedelta(days=1))
    assert [u for u in client.urls if "school_committee" in u] == [QPS_BOARD, f"{QPS_YEAR}/december_9__2026_school_committee_meeting"]
    assert "page-2026-11-18-school-committee-meeting" in store and store["page-2026-11-18-school-committee-meeting"]["listed"]


def test_a_years_page_is_read_where_the_boards_page_doesnt_link_its_meetings(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = quincy_schools()
    top = sharpschool_page("Agendas and Minutes", "<p>Sorted by school year.</p>", QPS_MENU[:3])
    year = sharpschool_page("2026-2027", "", QPS_MENU[:5])
    client = FakeLinkPage(replaced={**QPS_PAGES, QPS_BOARD: top, QPS_YEAR: year})
    status, store, _ = run(town, tmp_path, client, now=datetime(2026, 12, 15, 7, 0, tzinfo=TZ))
    assert QPS_YEAR in client.urls and not status["errors"]
    assert {m["date"] for m in store.values()} == {"2026-11-18", "2026-12-09"}
