"""A city's own boards' minutes from plain department pages and a public Drive folder, read by [page_meetings] and
[drive_meetings] marked as the city's (school = false): boston.gov's Zoning Board of Appeal, Licensing Board and Back
Bay Architectural Commission pages, and the Conservation Commission's Drive folder, saved and trimmed
(tests/fixtures/boston/linkpage_*.html, tests/fixtures/drive/). The meetings themselves are the city's notices'
([drupal_meetings]); the minutes from these pages join them."""

import copy
import json
from datetime import datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeDrive, FakeResponse

from pipeline import (browser_checks, build_site, fetch_drive_meetings, fetch_page_meetings, identity, linkpage,
                      listings, meeting_sources)
from pipeline.meeting_store import load_store

NOW = datetime(2026, 12, 14, 7, 0, tzinfo=TZ)
BOSTON = "https://www.boston.gov"
ZBA = f"{BOSTON}/departments/inspectional-services/zoning-board-appeal"
LICENSING = f"{BOSTON}/departments/licensing-board/licensing-board-information-and-members"
BACK_BAY = f"{BOSTON}/historic-district/back-bay-architectural-district"
PAGES = {ZBA: "linkpage_zoning-board-appeal.html", LICENSING: "linkpage_licensing-board-information-and-members.html",
         BACK_BAY: "linkpage_back-bay-architectural-district.html"}
CONSERVATION = "19_k-3D0kns_n13G0cq0XzdDLgOLsDAO3"


def page(url: str) -> str:
    return (FIXTURES / "boston" / PAGES[url]).read_text(encoding="utf-8")


def city_pages() -> dict:
    """[page_meetings] for three of the city's boards, each on its department's page: only the minutes' and the
    recordings' sections read, a day's entries one meeting (the ZBA's minutes and its hearing's video)."""
    return {"page_url": ZBA, "school": False, "source_name": "City of Boston", "since": "2026-01-01",
            "body": "Zoning Board of Appeal", "sections": "^meeting minutes$|^full board meeting videos$",
            "one_meeting_a_day": True,
            "pages": {LICENSING: {"board": "Licensing Board", "sections": "^voting minutes$"},
                      BACK_BAY: {"board": "Back Bay Architectural Commission", "sections": "meeting minutes|recordings"}}}


class FakeBoston:
    """The city's department pages, saved and trimmed, and the PDFs they link, each a distinct PDF."""

    def __init__(self):
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if url in PAGES:
            return FakeResponse(page(url).encode())
        if url.startswith(f"{BOSTON}/sites/default/files/") and url.lower().endswith(".pdf"):
            return FakeResponse(self.pdf + f"\n% {url}\n".encode(), {"content-type": "application/pdf"})
        raise AssertionError(f"unexpected URL {url}")


def parsed(url: str, settings: dict, board: str | None = None) -> dict:
    found, _ = linkpage.meetings(page(url), url, settings, board)
    return {m["date"]: m for m in found if m["date"] >= "2025-01-01"}


# ---- The pages -------------------------------------------------------------------------------------------

def test_sections_read_only_the_parts_under_their_headings():
    html = ("<h2>Hearing dates</h2><p>Thursday, April 8, 2027</p>"
            "<h2>Meeting minutes</h2><h3>2026</h3><p>a</p><h3>2025</h3><p>b</p>"
            "<h2>Members</h2><p>c</p><h1>Footer</h1><p>d</p>")
    kept = linkpage.sections(html, "^meeting minutes$")
    assert "a" in kept and "b" in kept and "Hearing dates" not in kept and "Members" not in kept
    # A heading inside a section kept is read once, with it.
    assert linkpage.sections(html, "minutes|^2025$").count("<p>b</p>") == 1
    assert linkpage.sections(html, "^agendas$") == ""
    assert linkpage.sections(html, None) == html


def test_the_zoning_board_of_appeals_minutes_and_hearing_videos():
    settings = city_pages()
    # The whole page: its list of hearing dates ("Thursday, April 8, 2027") is read as meetings.
    assert any(day >= "2027-01-01" for day in parsed(ZBA, {**settings, "sections": None}))
    found = parsed(ZBA, settings)
    assert all(day < "2027-01-01" for day in found)
    november = found["2026-11-17"]
    assert november["body"] == "Zoning Board of Appeal" and november["key"] == "2026-11-17-zoning-board-of-appeal"
    assert november["minutes_url"] == (f"{BOSTON}/sites/default/files/file/2026/12/"
                                       "Official%20Hearing%20Minutes%20for%20November%2017th%2C%202026.pdf")
    # The day's hearing video, in another section, is the same meeting's (one_meeting_a_day).
    assert november["video_id"] == "2NU54_qiXz4"


def test_a_label_with_no_year_is_dated_by_the_year_its_section_names():
    """The Licensing Board's "Voting Minutes" drawers are each a year ("2026"), and their labels give a weekday, a
    month and a day: "Voting Minutes: Thursday, January 8"."""
    found = parsed(LICENSING, {**city_pages(), "sections": "^voting minutes$"}, "Licensing Board")
    assert found["2026-01-08"]["minutes_url"].endswith("/2026/01/Voting%20Minutes%201-9-26.docx.pdf")
    assert found["2026-01-08"]["name"] == "Voting"
    assert "2025-01-09" in found
    # Without the year's line, a label with no year is no date.
    assert linkpage.entries('<a href="/m.pdf">Voting Minutes: Thursday, January 8</a>', BOSTON,
                            settings={"sections": "."}) == []


def test_a_label_with_a_month_and_a_year_is_dated_by_its_file_name():
    """The Back Bay Architectural Commission labels its minutes "BBAC January 2026", under "2026 meeting minutes";
    the file's name gives the day, "(1_14_26) Back Bay - Approved Meeting Minutes.pdf"."""
    found = parsed(BACK_BAY, {**city_pages(), "sections": "meeting minutes|recordings"}, "Back Bay Architectural Commission")
    january = found["2026-01-14"]
    assert january["minutes_url"].endswith("/2026/02/%281_14_26%29%20Back%20Bay%20-%20Approved%20Meeting%20Minutes.pdf")
    assert january["name"] == "BBAC" and january["video_id"] == "sUl1NzBqlf0"
    # A file whose name dates another month isn't read as the label's.
    assert linkpage.month_label_date("BBAC January 2026", f"{BOSTON}/f/(2_11_26) Minutes.pdf") is None
    assert linkpage.month_label_date("BBAC January 2026", f"{BOSTON}/f/minutes.pdf") is None


def test_a_line_that_names_a_kind_of_document_says_what_its_links_are():
    html = ('<h5>2026 meeting minutes</h5><ul><li><a href="/a/(1_14_26)%20BBAC.pdf">BBAC January 2026</a></li></ul>'
            '<h5>2026 agendas</h5><ul><li><a href="/a/(1_14_26)%20Agenda.pdf">BBAC January 2026</a></li></ul>'
            '<h5>Agendas and minutes</h5><ul><li><a href="/a/(2_11_26)%20x.pdf">BBAC February 2026</a></li></ul>')
    found, _ = linkpage.meetings(html, BOSTON, {"body": "Back Bay Architectural Commission", "since": "2026-01-01",
                                               "one_meeting_a_day": True, "sections": "minutes|agendas"})
    by_day = {m["date"]: m for m in found}
    assert by_day["2026-01-14"]["minutes_url"].endswith("(1_14_26)%20BBAC.pdf")
    assert by_day["2026-01-14"]["agenda_url"].endswith("(1_14_26)%20Agenda.pdf")
    # A line that names both kinds doesn't say which a link is: the link is the previous line's kind, agendas.
    assert "minutes_url" not in by_day["2026-02-11"]


def test_a_page_not_read_by_its_sections_reads_its_lines_as_before():
    """A page's title, navigation or month headings say nothing of the links after them: only a page read by its
    sections takes a year, a kind of document or a month's day from them."""
    settings = {"body": "School Committee", "since": "2026-01-01"}
    # A title naming one kind of document doesn't make a dated link that names none an agenda or minutes.
    found, _ = linkpage.meetings('<p>Minutes and Documentation</p><a href="/w.pdf">January 28, 2026 Budget Workshop</a>',
                                 BOSTON, settings)
    assert "minutes_url" not in found[0] and found[0]["links"][0]["text"] == "January 28, 2026 Budget Workshop"
    # A month heading with a year doesn't take a yearless weekday label away from the dated line it's under.
    page = ('<p>October 2026</p><p>October 26, 2026 - Regular Meeting</p><a href="/a.pdf">Agenda for Monday, October 26</a>'
            '<a href="/m.pdf">Minutes</a>')
    [meeting], _ = linkpage.meetings(page, BOSTON, settings)
    assert meeting["key"] == "2026-10-26-regular-meeting" and meeting["agenda_url"] and meeting["minutes_url"]
    # A link labelled with a month isn't a meeting of its own.
    page = '<p>October 13, 2026 Regular Meeting</p><a href="/a.pdf">Agenda</a><a href="/news_10_13_26.pdf">Newsletter October 2026</a>'
    [meeting], _ = linkpage.meetings(page, BOSTON, settings)
    assert meeting["key"] == "2026-10-13-regular-meeting" and len(meeting["links"]) == 1


def test_sections_of_a_page_escaped_in_a_scripts_json():
    page = ('<script>{"html":"<h2 class=\\"t\\">Meeting minutes<\\/h2><a href=\\"/m.pdf\\">October 13, 2026 Minutes'
            '<\\/a><h2>Other<\\/h2><a href=\\"/x.pdf\\">October 20, 2026 Minutes<\\/a>"}</script>')
    found, _ = linkpage.meetings(page, BOSTON, {"body": "Board", "since": "2026-01-01", "sections": "^meeting minutes$"})
    assert [m["date"] for m in found] == ["2026-10-13"]


@pytest.mark.parametrize("change, message", [
    ({"sections": "(minutes"}, "sections isn't a regular expression"),
    ({"pages": {LICENSING: {"board": "Licensing Board", "sections": "(voting"}}}, "sections isn't a regular expression"),
])
def test_sections_are_checked(change, message):
    with pytest.raises(SystemExit, match=message):
        linkpage.check({"slug": "boston", "page_meetings": {**city_pages(), **change}})


# ---- A run, and the city's notices' meetings ------------------------------------------------------------

def drupal_notice(store: dict, nid: str, day: str, body: str, title: str, time: str) -> dict:
    """A meeting as pipeline/fetch_drupal_meetings.py records a public notice: the meeting and its agenda, no minutes."""
    store[f"drupal-{nid}"] = {
        "id": f"drupal-{nid}", "source": "drupal", "source_url": f"{BOSTON}/public-notices/{nid}",
        "source_name": "City of Boston", "notice_id": nid, "first_seen": "2026-11-01T07:00:00-04:00",
        "last_seen": "2026-11-20T07:00:00-05:00", "slug": f"{day}-{identity.slugify(body)}", "date": day, "body": body,
        "title": body, "posted_title": title, "start_time": time, "end_time": None, "location": "Boston City Hall",
        "status": "scheduled", "special": False, "listed": True, "documents_url": f"{BOSTON}/public-notices/{nid}",
        "agendas": [{"id": f"drupal-{nid}-agenda", "sha256": f"{nid}0" * 8, "file": f"drupal-{nid}.pdf",
                     "fetched_at": "2026-11-01T07:00:00-04:00", "source_url": f"{BOSTON}/public-notices/{nid}"}],
    }
    return store[f"drupal-{nid}"]


def test_a_run_reads_each_boards_page_and_its_minutes_join_the_citys_notice(config, tmp_path):
    town = copy.deepcopy(config)
    town["page_meetings"] = city_pages()
    meetings = tmp_path / "meetings"
    meetings.mkdir()
    store = {}
    drupal_notice(store, "16627001", "2026-11-17", "Zoning Board of Appeal", "Zoning Board of Appeal Hearing", "09:30")
    drupal_notice(store, "16627002", "2026-01-14", "Back Bay Architectural Commission",
                  "Back Bay Architectural Commission Public Hearing", "17:00")
    (meetings / "meetings.json").write_text(json.dumps(store))

    status = fetch_page_meetings.run(town, FakeBoston(), tmp_path, now=NOW)
    assert status["errors"] == []
    saved = load_store(tmp_path)
    page_meetings = {(m["body"], m["date"]): m for m in saved.values() if m["source"] == "page"}
    # Each page's meetings are its board's.
    assert {body for body, _ in page_meetings} == {"Zoning Board of Appeal", "Licensing Board",
                                                   "Back Bay Architectural Commission"}
    zba = page_meetings[("Zoning Board of Appeal", "2026-11-17")]
    assert zba["source_name"] == "City of Boston" and zba["source_url"] == ZBA
    assert len(zba["minutes"]) == 1
    assert page_meetings[("Licensing Board", "2026-01-08")]["source_url"] == LICENSING

    # The minutes join the meeting the city's notice recorded: one meeting, its agenda the notice's, its minutes the
    # page's, its time and place the notice's.
    shown, moved = listings.combined(saved)
    meeting = shown["drupal-16627001"]
    assert moved[zba["id"]] == "drupal-16627001"
    assert [d["id"] for d in meeting["agendas"]] == ["drupal-16627001-agenda"]
    assert meeting["minutes"] == zba["minutes"]
    assert meeting["start_time"] == "09:30" and meeting["source"] == "drupal"
    assert {x["source"] for x in meeting["listings"]} == {"drupal", "page"}
    back_bay = shown["drupal-16627002"]
    assert back_bay["minutes"] == page_meetings[("Back Bay Architectural Commission", "2026-01-14")]["minutes"]
    # The hearing's video, which only the page links, is the meeting's recording.
    assert back_bay["video_id"] == "sUl1NzBqlf0" and meeting["video_id"] == "2NU54_qiXz4"
    # The board's other meetings, from its page alone, are meetings of their own.
    assert not any(m["id"] in moved for m in saved.values() if m["source"] == "page" and m["date"] != "2026-11-17"
                   and m["body"] == "Zoning Board of Appeal")


# ---- The city's own table --------------------------------------------------------------------------------

def test_a_city_table_is_named_as_the_citys():
    city = {"page_meetings": city_pages()}
    school = {"page_meetings": {**city_pages(), "school": True, "source_name": "Example Public Schools"}}
    page = meeting_sources.BY_SOURCE["page"]
    assert not page.is_school(city["page_meetings"]) and page.is_school(school["page_meetings"])
    assert meeting_sources.listings(city)["page"] == "city's website"
    assert meeting_sources.listings(school)["page"] == "school district's website"
    assert build_site.listings_for(city)["page"] == "city's website"
    assert build_site.listings_for(city)["legistar"] == build_site.LISTINGS["legistar"]
    assert "page" in meeting_sources.city_sources(city) and "page" not in meeting_sources.city_sources(school)
    # Not a school board's source on the meetings page ("School board meetings from ..."), and its pages' boards
    # aren't either.
    assert build_site.page_sources(city) == []
    leave_out = meeting_sources.city_sources(city)
    assert meeting_sources.posted_by(city, leave_out=leave_out) == []
    # One department's page of minutes isn't the website of every board's meetings.
    assert meeting_sources.city_website(city) is None
    assert build_site.city_page_boards(city) == ["Zoning Board of Appeal", "Licensing Board",
                                                 "Back Bay Architectural Commission"]
    assert build_site.city_page_boards(school) == []
    [note] = meeting_sources.minutes_sources(city)
    assert note["listing"] == "city's website" and note["url"] == ZBA
    assert note["note"] == 'on the <a href="%(url)s">%(listing)s</a>'


def test_a_city_table_beside_the_citys_website():
    """The city's notices' website is the city's website the meetings page links; the page of minutes is one of the
    places minutes come from."""
    config = {"page_meetings": city_pages(),
              "drupal_meetings": {"site_url": BOSTON, "page_url": f"{BOSTON}/public-notices",
                                  "source_name": "City of Boston", "since": "2026-01-01"}}
    assert meeting_sources.city_website(config) == f"{BOSTON}/public-notices"
    assert meeting_sources.city_website({"page_meetings": city_pages()}) is None


def test_a_city_drive_folder():
    table = {"source_name": "City of Boston", "page_url": f"{BOSTON}/departments/environment/conservation-commission",
             "meetings_folder": CONSERVATION, "body": "Conservation Commission", "since": "2026-01-01", "school": False}
    [note] = meeting_sources.minutes_sources({"drive_meetings": table})
    assert note["listing"] == "city's Google Drive" and note["note"] == 'on the <a href="%(url)s">%(listing)s</a>'
    # A school district's keeps its own note.
    [school] = meeting_sources.minutes_sources({"drive_meetings": {**table, "school": True}})
    assert school["note"] == meeting_sources.BY_SOURCE["drive"].note


@pytest.mark.parametrize("table, change, message", [
    ("page_meetings", {"school": "no"}, "school .* must be true or false"),
    ("diligent_meetings", {"school": False}, r"school = false .* is read only for \[drive_meetings\], \[page_meetings\]"),
])
def test_the_city_flag_is_checked(table, change, message):
    with pytest.raises(SystemExit, match=message):
        meeting_sources.check({"slug": "boston", table: {**city_pages(), **change}})


def test_a_city_tables_reader_isnt_named_as_a_school_boards_when_its_site_refuses():
    step = meeting_sources.BY_SOURCE["page"].step
    city = {"page_meetings": city_pages()}
    assert browser_checks.school_source(step, city) is None
    assert browser_checks.school_source(step, {"page_meetings": {**city_pages(), "school": True}}) is not None
    assert browser_checks.label(step, {"hosts": ["www.boston.gov"]}, None, city) == "Meetings on the city's website"
    assert browser_checks.instead({"page_meetings": city_pages(), "finalsite_meetings": {}},
                                  meeting_sources.BY_SOURCE["finalsite"].step, set()) is None


# ---- The Conservation Commission's Drive folder ------------------------------------------------------------

def test_a_folder_a_calendar_year_and_a_folder_a_meeting(config, tmp_path):
    """The Conservation Commission's folder: a folder a year ("2026"), and in it a folder a meeting, numbered
    ("23_December 9, 2026"), holding its agenda, a presentation, and the previous meeting's minutes."""
    town = copy.deepcopy(config)
    town["drive_meetings"] = {"source_name": "City of Boston", "school": False,
                              "posted_on": "the Conservation Commission's Google Drive",
                              "page_url": f"{BOSTON}/departments/environment/conservation-commission",
                              "meetings_folder": CONSERVATION, "body": "Conservation Commission", "since": "2026-11-01"}
    status = fetch_drive_meetings.run(town, FakeDrive(), tmp_path, now=NOW)
    assert status["errors"] == [] and status["unreadable_names"] == []
    commission = {m["date"]: m for m in load_store(tmp_path).values() if m["body"] == "Conservation Commission"}
    assert sorted(commission) == ["2026-11-18", "2026-12-09"]
    assert [d["original_filename"] for d in commission["2026-12-09"]["agendas"]] == [
        "12.9.2026 Agenda - Conservation Commission_rev. 2026-12-10.pdf"]
    # The minutes, in the next meeting's folder, are the meeting's of their own date; the presentation is neither.
    assert [d["original_filename"] for d in commission["2026-11-18"]["minutes"]] == ["November 18, 2026 Meeting Minutes.pdf"]
    assert "minutes" not in commission["2026-12-09"]
    assert all(m["source_name"] == "City of Boston" for m in commission.values())


@pytest.mark.parametrize("name, day", [
    ("23_December 9, 2026", "2026-12-09"), ("04 10-5-26", "2026-10-05"), ("01 September 8, 2025", "2025-09-08"),
])
def test_a_meeting_folders_number_before_its_date(name, day):
    assert fetch_drive_meetings.find_date(fetch_drive_meetings.MEETING_NUMBER.sub("", name)) == day
