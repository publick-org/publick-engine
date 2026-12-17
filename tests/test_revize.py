"""A city's meetings from its Revize website (pipeline/revize.py): its boards' "Agendas & Minutes" pages, read by
pipeline/fetch_revize_meetings.py, and its calendar, read by pipeline/fetch_revize_calendar_meetings.py. Run
offline against pages as the sites answered in December 2026, trimmed to a few rows each (tests/fixtures/revize/):
Fall River's City Council page (cells labelled by their link) and one of its detail pages, Quincy's Planning Board
and City Council pages (columns of agenda-col divs), and Stratham's (cells classed by what they hold); and a
sample of Fall River's and Quincy's calendar events, as the calendar's one JSON request gives them."""

import copy
import json
import re
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse
from test_wordfile import docx, p

from pipeline import fetch_revize_calendar_meetings as calendar_fetch
from pipeline import fetch_revize_meetings as pages_fetch
from pipeline import meeting_sources, revize
from pipeline.config import load_config
from pipeline.http import BrowserCheck, FetchError

SAVED = FIXTURES / "revize"
FALL_RIVER = "https://www.fallriverma.gov"
QUINCY = "https://www.quincyma.gov"
COUNCIL_PAGE = "government/city_council/city_council_agendas.php"
PLANNING_PAGE = "government/agendas___minutes/planning_board.php"
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=TZ)
TEXT_PDF = (FIXTURES / "legistar_minutes.pdf").read_bytes()
SCANNED_PDF = (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()


def page(name: str) -> str:
    return (SAVED / name).read_text()


def rows_of(name: str, url: str) -> list[dict]:
    return revize.parse_rows(page(name), url)["rows"]


# ---- The boards' pages -----------------------------------------------------------------

def test_a_row_of_labelled_cells():
    rows = rows_of("fall_river_city_council.html", f"{FALL_RIVER}/{COUNCIL_PAGE}")
    assert [(r["record"], r["date"], r["note"]) for r in rows][:3] == [
        ("704", "2026-12-08", "Joint Meeting"), ("706", "2026-12-08", "Regular Meeting"), ("705", "2026-11-24", "")]
    row = next(r for r in rows if r["record"] == "705")
    assert row["agendas"] == [{"url": f"{FALL_RIVER}/City Council Agendas/2026/11-24-26/Agenda Packet - November 24, "
                                      "2026.pdf?t=202611201229560", "text": "Agenda Packet", "packet": False,
                               "secondary": False, "revision": 0}]
    assert row["video"] == {"video_id": "itCcbhSWbSc"}
    assert row["detail"] == f"{FALL_RIVER}/agenda_detail_T7_R705.php"
    revised = next(r for r in rows if r["record"] == "690")
    assert [(a["text"], a["revision"]) for a in revised["agendas"]] == [("Agenda Packet", 0), ("Revised Agenda", 1)]
    assert [m["text"] for m in revised["minutes"]] == ["Minutes"]
    assert revize.chosen_agenda(revised["agendas"])[0]["text"] == "Revised Agenda"


def test_a_row_of_columns_takes_its_links_from_the_pages_base_not_its_posted_time():
    rows = rows_of("quincy_planning_board.html", f"{QUINCY}/{PLANNING_PAGE}")
    first = rows[0]
    # The page's <base href> is the site's root: its links aren't relative to the board's page.
    assert first["agendas"][0]["url"] == (f"{QUINCY}/Agendas and Minutes/Planning/Agendas/Planning PBA_2026_12_09.pdf"
                                          "?t=202611241440510")
    # "Posted on 11/24/26 at 2:40 PM" is when the file went up: the row has no time, and no note.
    assert (first["date"], first["note"]) == ("2026-12-09", "")
    amended = rows[1]
    assert [(a["text"], a["revision"]) for a in amended["agendas"]] == [("Agenda", 0), ("Amended", 1)]
    assert rows[3]["minutes"][0]["url"].endswith("Planning_PBM_2026_09_09.pdf?t=202611051605390")


def test_a_row_of_classed_cells():
    rows = rows_of("stratham_hdac.html", "https://www.strathamnh.gov/boards/x/agendas_minutes.php")
    # Each row's record is the anchor in it, not the table's id (which repeats the row before's).
    assert [(r["record"], r["date"], r["note"]) for r in rows] == [
        ("672", "2026-08-12", ""), ("601", "2026-05-12", "Joint Meeting with Heritage Commission"),
        ("564", "2026-04-08", "Regular Meeting"), ("532", "2026-02-11", "Regular Meeting")]
    assert [m["text"] for m in rows[2]["minutes"]] == ["Minutes"]
    # The first cell's link to the row itself isn't one of its documents.
    assert not any(r["links"] for r in rows)


def test_a_link_to_a_page_is_kept_as_a_link():
    rows = rows_of("quincy_city_council.html", f"{QUINCY}/x/city_council.php")
    assert [link["text"] for link in rows[0]["links"]] == ["Calendar"]
    assert not rows[0]["agendas"]


@pytest.mark.parametrize("label, url, cell, kind", [
    ("Agenda", "a/b.pdf", None, "agenda"), ("Agenda Packet", "a/b.pdf", None, "agenda"),
    ("Amended", "a/b.pdf", None, "agenda"), ("Minutes", "a/b.docx", None, "minutes"),
    ("Video", "https://www.youtube.com/watch?v=abcdefgh", None, "video"), ("More...", "agenda_detail_T7_R1.php", None, "detail"),
    ("Calendar", "calendar.php", None, "link"), ("Report", "a/b.pdf", None, "link"), ("", "a/b.pdf", "minutes", "minutes"),
    ("", "a/b.pdf", "packet", "agenda")])
def test_what_a_rows_link_is(label, url, cell, kind):
    assert revize.link_kind(label, url if url.startswith("https://") else f"{QUINCY}/{url}", cell) == kind


@pytest.mark.parametrize("label, revision", [("AGENDA", 0), ("REVISED AGENDA", 1), ("Amended", 1),
                                             ("SECOND REVISED AGENDA- School Committee", 2), ("Third Revised Agenda", 3)])
def test_how_often_an_agenda_was_revised(label, revision):
    assert revize.revision(label) == revision


def test_a_detail_pages_additional_documents():
    found = revize.parse_detail(page("fall_river_detail_705.html"), f"{FALL_RIVER}/agenda_detail_T7_R705.php")
    # The row's own documents aren't read again from it; a budget report is kept as a link.
    assert found["agendas"] == found["minutes"] == []
    assert found["links"] == [{"url": f"{FALL_RIVER}/City Council Agendas/2026/11-10-26/FY2027 Quarter 1 Budget Report.pdf"
                                      "?t=202611201230280",
                               "text": "Fiscal Year 2027 Quarter 1 Budget Report (Finance Item #5)"}]


# ---- The calendar ------------------------------------------------------------------------

def events(name: str, site: str = FALL_RIVER) -> list[dict]:
    return [e for e in (revize.parse_event(i, site) for i in json.loads((SAVED / name).read_text())) if e]


def test_an_event_as_the_calendar_gives_it():
    zba = events("fall_river_calendar.json")[0]
    assert {k: zba[k] for k in ("date", "start_time", "place", "remote_url")} == {
        "date": "2026-10-15", "start_time": "17:30", "remote_url": None,
        "place": "City Council Hearing Room, First Floor, One Government Center, Fall River, MA 02722"}
    assert revize.event_name(zba["title"]) == "Fall River Zoning Board of Appeals"
    assert zba["agendas"][0]["url"] == f"{FALL_RIVER}/AGENDA-Fall River Zoning Board of Appeals 10-15-2026.pdf"


def test_an_events_place_is_none_where_its_description_names_no_town():
    found = {e["title"]: e["place"] for e in events("quincy_calendar.json", QUINCY)}
    assert found["Bicycle Commission Meeting"] is None
    assert found["Planning Board Meeting"] == "1305 Hancock St, Quincy MA 02169"


def test_an_event_that_repeats_is_reported_not_read(config, tmp_path):
    site = fall_river_site()
    series = next(i for i in site.calendar if i.get("rrule"))
    series.update(primary_calendar_name="Official Meetings", title="Licensing Board @ 6:00 PM", start="2026-11-04T18:00:00")
    status = calendar_fetch.run(config, site, tmp_path, now=NOW)
    assert status["repeating"] == ["Licensing Board"]
    assert not any(m["date"] == "2026-11-04" for m in load(tmp_path).values())


def test_an_all_day_event_has_no_time():
    item = {"id": "9", "title": "Town Meeting", "start": "2026-11-02", "allDay": True, "desc": ""}
    assert revize.parse_event(item, FALL_RIVER)["start_time"] is None


def test_the_most_revised_agenda_and_its_accessible_copy_first():
    by_title = {revize.event_name(e["title"]): e for e in events("fall_river_calendar.json")}
    school = by_title["Fall River Public Schools Regular Meeting of the Fall River School Committee"]
    assert [a["text"][:22] for a in revize.chosen_agenda(school["agendas"])] == ["SECOND REVISED AGENDA-"]
    ordinances = by_title["City Council Committee on Ordinances and Legislation"]
    assert [a["text"][:10] for a in revize.chosen_agenda(ordinances["agendas"])] == ["ADA AGENDA", "AGENDA - C"]


def test_the_calendars_one_request():
    assert revize.calendar_url({"site_url": FALL_RIVER, "webspace": "fallriver", "server": "cms2.revize.com"}) == (
        f"{FALL_RIVER}/_assets_/plugins/revizeCalendar/calendar_data_handler.php?webspace=fallriver"
        "&relative_revize_url=//cms2.revize.com&protocol=https:")


# ---- The readers' runs -------------------------------------------------------------------

class FakeSite:
    """A Revize site: its boards' pages and detail page, its calendar, and its files. An agenda whose name doesn't say
    ADA is a scan (no text layer) on the Ordinances committee's event; a .docx is a Word file. `refuse` answers an
    address containing one of its strings with an HTTP 403, `missing` with a 404."""

    def __init__(self, pages: dict | None = None, calendar: list | None = None, refuse: tuple = (), missing: tuple = (),
                 check: tuple = ()):
        self.pages = pages or {}
        self.calendar = calendar
        self.refuse, self.missing, self.check = refuse, missing, check
        self.urls, self.request_count = [], 0

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if any(r in url for r in self.check):
            raise BrowserCheck(f"{url}: answered with a browser check", 403)
        if any(r in url for r in self.refuse):
            raise FetchError(f"{url}: HTTP 403", 403)
        if any(r in url for r in self.missing):
            raise FetchError(f"{url}: HTTP 404", 404)
        parts = urlsplit(url)
        if parts.path.endswith("calendar_data_handler.php"):
            assert parse_qs(parts.query)["relative_revize_url"] == ["//cms2.revize.com"]
            return FakeResponse(json.dumps(self.calendar).encode())
        for path, name in self.pages.items():
            if url.endswith(path):
                # A fixture's name, or a page's own HTML.
                return FakeResponse((name if name.lstrip().startswith("<") else page(name)).encode())
        if ".docx" in url:
            return FakeResponse(docx(p("Community Preservation Committee") + p("Minutes of September 21, 2026")))
        if "Ordinances" in url and "ADA" not in url or "/O&L 10-6-26 Agenda.pdf" in url:
            return FakeResponse(SCANNED_PDF)
        if ".pdf" in url:
            return FakeResponse(TEXT_PDF + f"\n% {url}\n".encode())
        raise FetchError(f"{url}: HTTP 404", 404)


@pytest.fixture
def config():
    town = copy.deepcopy(load_config("gloucester"))
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["revize_meetings"] = {"site_url": FALL_RIVER, "source_name": "City of Fall River", "since": "2026-07-01",
                               "boards": {"City Council": COUNCIL_PAGE}}
    town["revize_calendar_meetings"] = {
        "site_url": FALL_RIVER, "source_name": "City of Fall River", "since": "2026-07-01", "webspace": "fallriver",
        "server": "cms2.revize.com", "calendars": ["Official Meetings"], "exclude_pattern": "Vocational",
        "bodies": {"Zoning Board of Appeals": "Zoning Board of Appeals", "Licensing Board": "Licensing Board",
                   "Watuppa Water Board": "Watuppa Water Board",
                   "Committee on Ordinances and Legislation": "City Council Committee on Ordinances and Legislation"}}
    return town


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def fall_river_site(**options):
    return FakeSite(pages={COUNCIL_PAGE: "fall_river_city_council.html",
                           "agenda_detail_T7_R705.php": "fall_river_detail_705.html",
                           "agenda_detail_T7_R703.php": "fall_river_detail_705.html"},
                    calendar=json.loads((SAVED / "fall_river_calendar.json").read_text()), **options)


def test_the_pages_first_run_records_each_rows_meeting_and_its_documents(config, tmp_path):
    site = fall_river_site()
    status = pages_fetch.run(config, site, tmp_path, now=NOW)
    store = load(tmp_path)
    # The rows from `since`: not June's, or December 2025's.
    assert sorted(m["date"] for m in store.values()) == [
        "2026-07-14", "2026-07-28", "2026-11-10", "2026-11-24", "2026-12-08", "2026-12-08"]
    joint = store["revize-704"]
    assert {k: joint[k] for k in ("source", "date", "start_time", "body", "title", "posted_title", "status",
                                  "documents_url", "source_name")} == {
        "source": "revize", "date": "2026-12-08", "start_time": None, "body": "City Council",
        "title": "City Council Meeting", "posted_title": "Joint Meeting", "status": "scheduled",
        "documents_url": f"{FALL_RIVER}/{COUNCIL_PAGE}", "source_name": "City of Fall River"}
    assert store["revize-691"]["special"] is True
    # The revised agenda is saved, not the first.
    assert store["revize-690"]["agendas"][-1]["title"] == "Revised Agenda"
    assert len(store["revize-690"]["agendas"]) == 1 and store["revize-690"]["minutes"]
    # The detail page's budget report is a link; its row's documents_url is the detail page.
    assert store["revize-705"]["links"][0]["text"].startswith("Fiscal Year 2027")
    assert store["revize-705"]["documents_url"] == f"{FALL_RIVER}/agenda_detail_T7_R705.php"
    assert store["revize-705"]["video_id"] == "itCcbhSWbSc"
    assert status["meetings_created"] == 6 and status["detail_pages_read"] == 2
    # An agenda for each, and minutes for three.
    assert status["documents_added"] == 9 and status["errors"] == []


def test_the_pages_next_run_downloads_nothing_new(config, tmp_path):
    pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    status = pages_fetch.run(config, site, tmp_path, now=NOW.replace(day=14))
    assert status["documents_added"] == status["documents_changed"] == 0
    # The board's page only: its rows' detail pages are unchanged, and their meetings more than two weeks past.
    assert site.urls == [f"{FALL_RIVER}/{COUNCIL_PAGE}"]
    # A meeting within two weeks has its detail page read again, for files attached there.
    site = fall_river_site()
    pages_fetch.run(config, site, tmp_path, now=NOW.replace(day=1))
    assert site.urls == [f"{FALL_RIVER}/{COUNCIL_PAGE}", f"{FALL_RIVER}/agenda_detail_T7_R705.php"]


def test_documents_past_the_runs_limit_wait_for_the_next(config, tmp_path):
    config["revize_meetings"]["max_documents_per_run"] = 3
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert status["documents_added"] == 3 and status["documents_waiting"] == 6
    # Newest meeting first.
    store = load(tmp_path)
    assert sorted((m["date"] for m in store.values() if m.get("agendas")), reverse=True) == [
        "2026-12-08", "2026-12-08", "2026-11-24"]
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert status["documents_added"] == 3 and status["documents_waiting"] == 3


def test_a_page_that_cant_be_read_leaves_its_boards_meetings(config, tmp_path):
    pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    status = pages_fetch.run(config, fall_river_site(missing=(COUNCIL_PAGE,)), tmp_path, now=NOW)
    assert status["errors"] and load(tmp_path)["revize-704"]["listed"] is True


def test_an_upcoming_row_gone_from_its_page_is_no_longer_listed(config, tmp_path):
    before = NOW.replace(day=1)
    pages_fetch.run(config, fall_river_site(), tmp_path, now=before)
    # The Joint Meeting's row taken off the page.
    without = re.sub(r"<table\b(?:(?!</table>).)*agendas_minutes_rz704.*?</table>", "",
                     page("fall_river_city_council.html"), count=1, flags=re.S)
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(without.encode()) if url.endswith(COUNCIL_PAGE)
                else original(url))(site.get)
    pages_fetch.run(config, site, tmp_path, now=before)
    store = load(tmp_path)
    assert store["revize-704"]["listed"] is False and store["revize-706"]["listed"] is True


@pytest.mark.parametrize("options", [{"refuse": (COUNCIL_PAGE,)}, {"refuse": ("Agenda Packet",)},
                                     {"check": ("agenda_detail",)}])
def test_a_refusal_or_browser_check_stops_the_pages_run(config, tmp_path, options):
    with pytest.raises(FetchError):
        pages_fetch.run(config, fall_river_site(**options), tmp_path, now=NOW)
    # The run stops; what it read, and its status, are kept for the next.
    assert (tmp_path / "meetings" / meeting_sources.status_file("revize")).exists()


def test_a_word_file_is_saved_as_a_pdf_of_its_text(config, tmp_path):
    cpc = page("fall_river_city_council.html").replace(
        "Agenda Packet - December 8, 2026.pdf?t=202612041324480", "CPA Agenda December 8 2026.docx?t=1")
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(cpc.encode()) if url.endswith(COUNCIL_PAGE)
                else original(url))(site.get)
    pages_fetch.run(config, site, tmp_path, now=NOW)
    agenda = load(tmp_path)["revize-706"]["agendas"][-1]
    assert agenda["converted_from"] == "docx" and agenda["original_filename"] == "CPA Agenda December 8 2026.docx"


def test_the_calendar_run_records_the_listed_boards_meetings(config, tmp_path):
    site = fall_river_site()
    status = calendar_fetch.run(config, site, tmp_path, now=NOW)
    store = load(tmp_path)
    # One request for the calendar; its events from `since` to 90 days ahead, of the listed boards.
    assert site.urls[0].endswith("protocol=https:") and sum("calendar_data_handler" in u for u in site.urls) == 1
    assert sorted((m["date"], m["body"]) for m in store.values()) == [
        ("2026-10-06", "City Council Committee on Ordinances and Legislation"), ("2026-10-06", "Watuppa Water Board"),
        ("2026-10-07", "Licensing Board"), ("2026-10-15", "Zoning Board of Appeals"),
        ("2026-12-17", "Zoning Board of Appeals")]
    licensing = next(m for m in store.values() if m["body"] == "Licensing Board")
    assert {k: licensing[k] for k in ("source", "start_time", "location", "title", "status")} == {
        "source": "revize_calendar", "start_time": "18:00", "location": "First Floor Atrium, One Government Center, "
        "Fall River, MA 02722", "title": "Licensing Board Meeting", "status": "scheduled"}
    # The names no board in `bodies` takes are reported; exclude_pattern's aren't.
    assert status["unrecognized"] == [
        "Community Development Agency",
        "Fall River Public Schools Regular Meeting of the Fall River School Committee"]
    assert status["events_in_calendar"] == 11


def test_of_two_copies_of_an_agenda_the_one_with_a_text_layer_is_kept(config, tmp_path):
    site = fall_river_site()
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    ordinances = next(m for m in load(tmp_path).values() if "Ordinances" in m["body"])
    agenda = ordinances["agendas"][-1]
    assert agenda["has_text"] is True and "ADA" in agenda["source_url"]
    # The accessible copy had a text layer: the scan wasn't asked for.
    assert not any(u.endswith("O&L 10-6-26 Agenda.pdf") for u in site.urls)
    watuppa = next(m for m in load(tmp_path).values() if m["body"] == "Watuppa Water Board")
    assert watuppa["agendas"][-1]["title"].startswith("REVISED AGENDA")


def test_where_the_accessible_copy_is_a_scan_the_other_is_tried(config, tmp_path):
    calendar = json.loads((SAVED / "fall_river_calendar.json").read_text())
    for item in calendar:
        item["desc"] = item["desc"].replace("ADA%20AGENDA", "ADA%20COPY%20AGENDA")
    site = fall_river_site()
    site.calendar = calendar
    site.get = (lambda original: lambda url: FakeResponse(SCANNED_PDF) if "ADA" in url
                else FakeResponse(TEXT_PDF) if url.endswith("O&L 10-6-26 Agenda.pdf") else original(url))(site.get)
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    ordinances = next(m for m in load(tmp_path).values() if "Ordinances" in m["body"])
    assert ordinances["agendas"][-1]["source_url"].endswith("O&L 10-6-26 Agenda.pdf")
    assert ordinances["agendas"][-1]["has_text"] is True


def test_the_calendars_next_run_downloads_nothing(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    status = calendar_fetch.run(config, site, tmp_path, now=NOW)
    assert len(site.urls) == 1 and status["documents_added"] == 0


def test_an_upcoming_agenda_without_an_upload_time_is_read_again_daily(config, tmp_path):
    """A calendar's file has no ?t=: a corrected agenda put at the same address is saved, as a new version, by the
    next day's run, while its meeting is a week away or less."""
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    asked = []

    def get(url, original=site.get):
        asked.append(url)
        return FakeResponse(TEXT_PDF + b"\n% corrected\n") if "Appeals 12-17-2026" in url else original(url)
    site.get = get
    status = calendar_fetch.run(config, site, tmp_path, now=NOW.replace(day=14))
    zba = next(m for m in load(tmp_path).values() if m["date"] == "2026-12-17")
    assert status["documents_changed"] == 1 and len(zba["agendas"]) == 2
    # Past meetings' agendas, and those more than a week ahead, aren't read again.
    assert [u for u in asked if ".pdf" in u] == [f"{FALL_RIVER}/AGENDA - Zoning Board of Appeals 12-17-2026.pdf"]


def test_a_calendar_board_from_its_calendar(config, tmp_path):
    config["revize_calendar_meetings"].update(
        site_url=QUINCY, webspace="quincyma2024", calendars={"Planning": "Planning Board", "License Board": "License Board"})
    del config["revize_calendar_meetings"]["bodies"]
    site = FakeSite(calendar=json.loads((SAVED / "quincy_calendar.json").read_text()))
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    store = load(tmp_path)
    found = sorted((m["date"], m["body"], m["status"]) for m in store.values())
    assert ("2026-11-10", "License Board", "cancelled") in found
    assert ("2026-11-18", "Planning Board", "scheduled") in found
    # A page that isn't a file is kept as a link, not downloaded.
    assert all(not m.get("agendas") for m in store.values()) and len(site.urls) == 1


def test_an_upcoming_meeting_the_calendar_no_longer_lists(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    site.calendar = [e for e in site.calendar if not e["start"].startswith("2026-12-17")]
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    later = next(m for m in load(tmp_path).values() if m["date"] == "2026-12-17")
    assert later["listed"] is False


@pytest.mark.parametrize("options", [{"refuse": ("calendar_data_handler",)}, {"check": ("calendar_data_handler",)},
                                     {"refuse": ("Licensing Board",)}])
def test_a_refusal_or_browser_check_stops_the_calendars_run(config, tmp_path, options):
    with pytest.raises(FetchError):
        calendar_fetch.run(config, fall_river_site(**options), tmp_path, now=NOW)


def test_a_calendar_that_isnt_json_is_an_error(config, tmp_path):
    site = fall_river_site()
    site.get = lambda url: FakeResponse(b"<html>Not here</html>")
    with pytest.raises(FetchError, match="not the calendar's JSON"):
        calendar_fetch.run(config, site, tmp_path, now=NOW)


# ---- The tables' checks ------------------------------------------------------------------

def test_both_tables_check_as_loaded(config):
    revize.check(config)
    for table, key, value, message in [
            ("revize_meetings", "boards", {"Planning Board": ""}, "boards must map"),
            ("revize_meetings", "site_url", "http://x.gov", "site_url must"),
            ("revize_calendar_meetings", "server", "example.com", "server must"),
            ("revize_calendar_meetings", "calendars", "Official Meetings", "calendars must"),
            ("revize_calendar_meetings", "max_documents_per_run", 0, "at least 1")]:
        broken = copy.deepcopy(config)
        broken[table][key] = value
        with pytest.raises(SystemExit, match=message):
            revize.check(broken)
    broken = copy.deepcopy(config)
    del broken["revize_calendar_meetings"]["bodies"]
    broken["meetings"].pop("boards", None)
    with pytest.raises(SystemExit, match="needs the boards"):
        revize.check(broken)
    broken["meetings"]["boards"] = ["Licensing Board"]
    revize.check(broken)


def test_each_source_is_a_city_website_on_revize():
    for source in ("revize", "revize_calendar"):
        found = meeting_sources.BY_SOURCE[source]
        assert found.platform == "Revize" and not found.school and found.checker == "pipeline.revize"
    assert meeting_sources.operator("Revize") == "Revize"


# ---- A refusal at the file server, through the client --------------------------------------

CHALLENGE = (b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>"
             b"Checking your browser before accessing</body></html>")
BLOCKED = (b"<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title></head><body>"
           b"Sorry, you have been blocked</body></html>")


@pytest.mark.parametrize("status, headers, body, error", [
    (403, {"cf-mitigated": "challenge", "Server": "cloudflare"}, CHALLENGE, BrowserCheck),
    (403, {"Server": "cloudflare"}, BLOCKED, FetchError)])
def test_a_refusal_at_the_file_servers_hop_stops_the_run(config, tmp_path, monkeypatch, status, headers, body, error):
    """Through a real client: a site's file redirects to Revize's file server (cms2.revize.com), which answers with a
    challenge or a block. The run stops with the refusal, never skipping the file for the next."""
    import requests

    from pipeline import http
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    sent = []

    def send(self, request, **kwargs):
        sent.append(request.url)
        r = requests.Response()
        r.url, r.request, r._content_consumed = request.url, request, True
        if request.url.startswith(f"{FALL_RIVER}/government/"):
            r.status_code, r._content = 200, page("fall_river_city_council.html").encode()
        elif request.url.startswith(f"{FALL_RIVER}/agenda_detail"):
            r.status_code, r._content = 200, page("fall_river_detail_705.html").encode()
        elif request.url.startswith(FALL_RIVER):
            r.status_code, r._content = 302, b""
            r.headers["Location"] = "https://cms2.revize.com/revize/fallriver" + urlsplit(request.url).path
        else:
            r.status_code, r._content = status, body
            r.headers.update(headers)
        return r
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    client = http.PoliteClient("test", delay=0, retries=0)
    with pytest.raises(error) as stopped:
        pages_fetch.run(config, client, tmp_path, now=NOW)
    assert stopped.value.status == 403
    # The first file's hop to the file server was the last request: no other file was asked for after it.
    hosts = [urlsplit(u).hostname for u in sent]
    assert hosts[-1] == "cms2.revize.com" and hosts.count("cms2.revize.com") == 1
    # The meetings read before it are kept, and the run's status.
    assert load(tmp_path)["revize-704"]["body"] == "City Council"
    assert (tmp_path / "meetings" / meeting_sources.status_file("revize")).exists()


# ---- What a run doesn't do again -----------------------------------------------------------

def test_a_scanned_file_saved_isnt_downloaded_again(config, tmp_path):
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(SCANNED_PDF) if ".pdf" in url else original(url))(site.get)
    pages_fetch.run(config, site, tmp_path, now=NOW)
    assert all(d["has_text"] is False for m in load(tmp_path).values() for d in m.get("agendas", []))
    site.urls.clear()
    status = pages_fetch.run(config, site, tmp_path, now=NOW)
    assert not [u for u in site.urls if ".pdf" in u] and status["documents_added"] == 0


def test_a_file_gone_isnt_asked_for_again_and_one_failing_is_tried_three_runs(config, tmp_path):
    # A 404 is gone for good only once it has failed its tries, as any failure.
    for _ in range(revize.TRIES):
        site = fall_river_site(missing=("Agenda Packet - November 24",))
        status = pages_fetch.run(config, site, tmp_path, now=NOW)
    gone = [u for u in status["failed_files"] if "November 24" in u]
    assert status["failed_files"][gone[0]]["tries"] == revize.TRIES and status["failed_files"][gone[0]]["gone"]
    assert status["documents_failed"] == 1
    site = fall_river_site(missing=("Agenda Packet - November 24",))
    pages_fetch.run(config, site, tmp_path, now=NOW)
    assert not any("November 24" in u for u in site.urls)

    class Down(FakeSite):
        def get(self, url):
            if "November 24" in url:
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 500", 500)
            return fall_river_site().get(url)
    tmp = tmp_path / "again"
    asked = []
    for _ in range(4):
        site = Down()
        status = pages_fetch.run(config, site, tmp, now=NOW)
        asked.append(sum("November 24" in u for u in site.urls))
    assert asked == [1, 1, 1, 0]


def test_files_failing_one_after_another_stop_the_run(config, tmp_path):
    site = fall_river_site()
    site.get = (lambda original: lambda url: (_ for _ in ()).throw(FetchError(f"{url}: timed out", None, "timeout"))
                if ".pdf" in url else original(url))(site.get)
    with pytest.raises(FetchError, match="3 files failed one after another"):
        pages_fetch.run(config, site, tmp_path, now=NOW)
    assert load(tmp_path)["revize-704"]["body"] == "City Council"


def test_boards_pages_failing_one_after_another_stop_the_run(config, tmp_path):
    config["revize_meetings"]["boards"] = {"City Council": COUNCIL_PAGE, "Planning Board": "a.php",
                                           "Board of Health": "b.php", "Licensing Board": "c.php"}
    down = fall_river_site()
    down.get = (lambda original: lambda url: (_ for _ in ()).throw(FetchError(f"{url}: HTTP 503", 503))
                if url.endswith((".php",)) and "/government/" not in url else original(url))(down.get)
    with pytest.raises(FetchError, match="3 boards' pages failed one after another"):
        pages_fetch.run(config, down, tmp_path, now=NOW)
    # The City Council's page, read before the others failed, has its meetings recorded all the same.
    assert len(load(tmp_path)) == 6
    # Pages gone (404) say nothing of the site: the run goes on. A page is never gone for good: it's tried again.
    status = pages_fetch.run(config, fall_river_site(missing=("/a.php", "/b.php", "/c.php")), tmp_path, now=NOW)
    assert len(status["errors"]) == 3 and status["meetings_listed"] == 6
    assert not any(e["gone"] for u, e in status["failed_files"].items() if u.endswith(".php"))
    # One page failing is reported, and the run goes on.
    config["revize_meetings"]["boards"] = {"Planning Board": "a.php", "City Council": COUNCIL_PAGE}
    status = pages_fetch.run(config, fall_river_site(missing=("/a.php",)), tmp_path / "other", now=NOW)
    assert status["errors"][0].startswith("Planning Board:") and status["meetings_listed"] == 6


def test_a_page_emptied_takes_none_of_its_meetings_for_gone(config, tmp_path):
    before = NOW.replace(day=1)
    pages_fetch.run(config, fall_river_site(), tmp_path, now=before)
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(b"<html><body>Site maintenance</body></html>")
                if url.endswith(COUNCIL_PAGE) else original(url))(site.get)
    status = pages_fetch.run(config, site, tmp_path, now=before)
    assert load(tmp_path)["revize-704"]["listed"] is True
    assert status["pages"]["City Council"]["emptied"] and "lists no meetings" in pages_fetch.warnings(status)[0]


def test_a_template_without_record_anchors_is_warned_of(config, tmp_path):
    site = fall_river_site()
    stripped = re.sub(r'<a name="agendas_minutes_rz\d+"></a>', "", page("fall_river_city_council.html"))
    site.get = (lambda original: lambda url: FakeResponse(stripped.encode()) if url.endswith(COUNCIL_PAGE)
                else original(url))(site.get)
    status = pages_fetch.run(config, site, tmp_path, now=NOW)
    assert status["pages"]["City Council"]["unanchored"] == 8
    assert "with no record" in pages_fetch.warnings(status)[0]


def test_a_calendar_with_no_events_is_an_error(config, tmp_path):
    site = fall_river_site()
    site.calendar = []
    with pytest.raises(FetchError, match="no events at all"):
        calendar_fetch.run(config, site, tmp_path, now=NOW)


def test_a_calendar_renamed_takes_none_of_its_meetings_for_gone(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    for item in site.calendar:
        item["primary_calendar_name"] = "Public Meetings"
    status = calendar_fetch.run(config, site, tmp_path, now=NOW)
    later = next(m for m in load(tmp_path).values() if m["date"] == "2026-12-17")
    assert later["listed"] is True and status["calendars_emptied"] and calendar_fetch.warnings(status)


def test_an_event_moved_past_days_ahead_isnt_taken_for_gone(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    for item in site.calendar:
        if item["start"].startswith("2026-12-17"):
            item["start"] = "2027-06-17T17:30:00"
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    later = next(m for m in load(tmp_path).values() if m["date"] == "2026-12-17")
    assert later["listed"] is True


# ---- What a link is ------------------------------------------------------------------------

def test_a_detail_pages_revised_plan_isnt_the_agenda():
    detail = page("fall_river_detail_705.html").replace(
        "Fiscal Year 2027 Quarter 1 Budget Report (Finance Item #5)", "Revised Site Plan").replace(
        "FY2027 Quarter 1 Budget Report.pdf", "Revised Site Plan.pdf")
    found = revize.parse_detail(detail, f"{FALL_RIVER}/agenda_detail_T7_R705.php")
    assert not found["agendas"] and found["links"][0]["text"] == "Revised Site Plan"


def test_a_file_named_more_isnt_the_detail_page():
    assert revize.link_kind("Morehouse Ave plan", f"{QUINCY}/Morehouse Ave plan.pdf") == "link"
    assert revize.link_kind("More...", f"{QUINCY}/x.php") == "detail"


@pytest.mark.parametrize("label, revision", [("Revised Agenda 2", 2), ("Planning_Revised_ PBA_2026_09_09", 1),
                                             ("Revised Agenda 10-14-26", 1), ("Amended #3", 3)])
def test_a_revisions_number(label, revision):
    assert revize.revision(label) == revision


def test_of_two_agendas_revised_alike_the_last_uploaded_is_taken_not_both():
    agendas = [{"url": f"{QUINCY}/b.pdf?t=202611130000", "text": "Revised Agenda", "revision": 1},
               {"url": f"{QUINCY}/a.pdf?t=202611140000", "text": "Revised Agenda", "revision": 1}]
    assert [a["url"] for a in revize.chosen_agenda(agendas)] == [f"{QUINCY}/a.pdf?t=202611140000"]


def test_a_page_named_for_two_boards_is_refused(config):
    config["revize_meetings"]["boards"] = {"City Council": COUNCIL_PAGE, "Council": COUNCIL_PAGE}
    with pytest.raises(SystemExit, match="names a page twice"):
        revize.check(config)


# ---- Failures, emptied pages, and what's linked ------------------------------------------------

def test_broken_files_are_given_up_so_runs_go_on(config, tmp_path):
    """The newest files failing as if the site were down stop the run, their tries counted; after three runs they're
    given up, and the run goes on to the rest. A week on, they're tried again."""
    broken = ("December 8", "Joint Meeting of the City Council", "November 24")

    def site_now():
        site = fall_river_site()
        original = site.get

        def get(url):
            if any(b in url for b in broken):
                raise FetchError(f"{url}: HTTP 503", 503)
            return original(url)
        site.get = get
        return site
    for _ in range(revize.TRIES):
        with pytest.raises(revize.Stopped):
            pages_fetch.run(config, site_now(), tmp_path, now=NOW)
    status = pages_fetch.run(config, site_now(), tmp_path, now=NOW)
    assert status["documents_added"] == 6 and all(e["tries"] == revize.TRIES for e in status["failed_files"].values())
    # Six days on, they're still given up; a week on, they're tried again, and, still failing, don't stop the run:
    # a retry of what was given up says nothing new of the site.
    for day, retried in ((19, False), (20, True), (21, False)):
        asked = []
        site = site_now()
        site.get = (lambda original: lambda url: asked.append(url) or original(url))(site.get)
        pages_fetch.run(config, site, tmp_path, now=NOW.replace(day=day))
        assert any(any(b in u for b in broken) for u in asked) is retried


def test_a_file_gone_stays_given_up_after_a_week(config, tmp_path):
    for day in (11, 12, 13, 20, 27):
        site = fall_river_site(missing=("Agenda Packet - November 24",))
        pages_fetch.run(config, site, tmp_path, now=NOW.replace(day=day))
        asked = sum("November 24" in u for u in site.urls)
        assert asked == (1 if day <= 13 else 0)


def test_a_file_missing_one_day_is_saved_the_next(config, tmp_path):
    pages_fetch.run(config, fall_river_site(missing=("Agenda Packet - November 24",)), tmp_path, now=NOW.replace(day=10))
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW.replace(day=11))
    assert load(tmp_path)["revize-705"]["agendas"] and not status["failed_files"]


def test_a_stop_keeps_the_tries_of_files_it_didnt_reach(config, tmp_path):
    (tmp_path / "meetings").mkdir(parents=True)
    later = f"{FALL_RIVER}/City Council Agendas/2026/6-23-26/later.pdf"
    (tmp_path / "meetings" / meeting_sources.status_file("revize")).write_text(json.dumps({"failed_files": {later: 2}}))
    site = fall_river_site()
    site.get = (lambda original: lambda url: (_ for _ in ()).throw(FetchError(f"{url}: HTTP 503", 503))
                if ".pdf" in url else original(url))(site.get)
    with pytest.raises(revize.Stopped):
        pages_fetch.run(config, site, tmp_path, now=NOW)
    status = json.loads((tmp_path / "meetings" / meeting_sources.status_file("revize")).read_text())
    assert status["failed_files"][later]["tries"] == 2


def test_a_page_emptied_keeps_its_meetings_until_it_lists_rows_again(config, tmp_path):
    before = NOW.replace(day=1)
    pages_fetch.run(config, fall_river_site(), tmp_path, now=before)
    for _ in range(2):
        site = fall_river_site()
        site.get = (lambda original: lambda url: FakeResponse(b"<html><body>Site maintenance</body></html>")
                    if url.endswith(COUNCIL_PAGE) else original(url))(site.get)
        status = pages_fetch.run(config, site, tmp_path, now=before)
        assert load(tmp_path)["revize-704"]["listed"] is True and status["pages"]["City Council"]["emptied"]


def test_calendars_emptied_keep_their_meetings_until_they_have_events_again(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    for _ in range(2):
        site = fall_river_site()
        for item in site.calendar:
            item["primary_calendar_name"] = "Public Meetings"
        status = calendar_fetch.run(config, site, tmp_path, now=NOW)
        later = next(m for m in load(tmp_path).values() if m["date"] == "2026-12-17")
        assert later["listed"] is True and status["calendars_emptied"]


def test_a_calendars_board_isnt_given_to_another_body_on_it(config, tmp_path):
    config["revize_calendar_meetings"].update(site_url=QUINCY, webspace="quincyma2024",
                                              calendars={"Planning": "Planning Board"})
    del config["revize_calendar_meetings"]["bodies"]
    site = FakeSite(calendar=json.loads((SAVED / "quincy_calendar.json").read_text()))
    status = calendar_fetch.run(config, site, tmp_path, now=NOW)
    assert {m["body"] for m in load(tmp_path).values()} == {"Planning Board"}
    assert "Bicycle Commission Meeting" in status["unrecognized"]


def test_the_towns_boards_name_events_without_bodies(config, tmp_path):
    config["meetings"]["boards"] = ["Licensing Board", "Watuppa Water Board"]
    config["revize_calendar_meetings"]["bodies"] = {"Committee on Ordinances and Legislation":
                                                    "City Council Committee on Ordinances and Legislation"}
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert {m["body"] for m in load(tmp_path).values()} == {
        "Licensing Board", "Watuppa Water Board", "City Council Committee on Ordinances and Legislation"}


@pytest.mark.parametrize("label, url, kind", [
    ("Revised Site Plan", "Revised Site Plan.pdf", "link"), ("Agenda Addendum", "Agenda Addendum.pdf", "agenda"),
    ("Site Plan", "Agenda Item 5 - Site Plan.pdf", "link"), ("", "Agenda Item 5.pdf", "link"), ("Updated", "u.pdf", "link"),
    ("Corrected", "c.pdf", "link"), ("Packet", "p.pdf", "link"), ("Agenda", "Minutes 2026-11-10.pdf", "agenda"),
    ("", "Planning Agenda 2026.pdf", "agenda"), ("", "Agenda_Item_5_Site_Plan.pdf", "link"),
    ("Agenda", "Agenda_and_minutes_2026.pdf", "agenda"), ("", "Council_Minutes_2026-11-10.pdf", "minutes"),
    ("", "Agenda-Addendum.pdf", "agenda"),
    ("Amended", "Council_2026_11_30_Amended_.pdf", "agenda"), ("Revised Agenda", "x.pdf", "agenda"),
    ("Agenda Packet Part 2", "Packet Part 2.pdf", "agenda"), ("REVISED AGENDA - Watuppa", "R.pdf", "agenda")])
def test_only_an_agenda_is_taken_for_one(label, url, kind):
    assert revize.link_kind(label, f"{QUINCY}/{url}") == kind


def test_an_addendum_isnt_a_revision():
    assert revize.revision("Agenda Addendum") == 0


def agenda_row(*labels):
    row = {"record": "1", "date": "2026-11-10", "note": "", "agendas": [], "minutes": [], "video": None, "detail": None,
           "links": []}
    for label in labels:
        revize.add_link(row, {"url": f"{QUINCY}/{label}.pdf", "text": label}, None)
    return row


def test_papers_that_go_with_an_agenda_are_the_agenda_only_where_theres_no_plain_one():
    row = agenda_row("Agenda", "Supplemental Agenda", "Agenda with Backup")
    assert [a["text"] for a in revize.chosen_agenda(row["agendas"])] == ["Agenda"]
    assert {x["text"] for x in revize.not_chosen(row, {f"{QUINCY}/Agenda.pdf"})} == {"Supplemental Agenda",
                                                                                         "Agenda with Backup"}
    row = agenda_row("Agenda Packet (Part 2 of 2)", "Agenda Packet (Part 1 of 2)")
    assert [a["text"] for a in revize.chosen_agenda(row["agendas"])] == ["Agenda Packet (Part 1 of 2)"]
    row = agenda_row("Agenda with Backup")
    assert [a["text"] for a in revize.chosen_agenda(row["agendas"])] == ["Agenda with Backup"]
    # Chosen as any agenda is: by revision, and of copies, the accessible one first.
    row = agenda_row("Supplemental Agenda", "Revised Supplemental Agenda", "ADA Revised Supplemental Agenda")
    assert [a["text"] for a in revize.chosen_agenda(row["agendas"])] == ["ADA Revised Supplemental Agenda",
                                                                          "Revised Supplemental Agenda"]


def test_a_scan_whose_other_copy_was_given_up_isnt_downloaded_again(config, tmp_path):
    def site_now():
        site = fall_river_site(missing=("O&L 10-6-26 ADA Agenda.pdf",))
        site.get = (lambda original: lambda url: FakeResponse(SCANNED_PDF) if url.endswith("O&L 10-6-26 Agenda.pdf")
                    else original(url))(site.get)
        return site
    # The accessible copy's 404 is given up once it has failed its tries; then neither copy is asked for again.
    for _ in range(revize.TRIES):
        calendar_fetch.run(config, site_now(), tmp_path, now=NOW)
    site = site_now()
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    assert not any("O&L" in u for u in site.urls)


def test_what_isnt_saved_is_kept_as_a_link(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    store = load(tmp_path)
    watuppa = next(m for m in store.values() if m["body"] == "Watuppa Water Board")
    assert [link["text"] for link in watuppa["links"]] == ["AGENDA-Watuppa Water Board 10-6-2026"]
    ordinances = next(m for m in store.values() if "Ordinances" in m["body"])
    assert [link["text"][:10] for link in ordinances["links"]] == ["AGENDA - C"]


def test_executive_session_minutes_arent_the_meetings():
    minutes = [{"url": f"{QUINCY}/m.pdf", "text": "Minutes"}, {"url": f"{QUINCY}/e.pdf", "text": "Executive Session Minutes"}]
    assert revize.chosen_minutes(minutes) == minutes[:1]
    assert revize.chosen_minutes(minutes[1:]) == minutes[1:]


@pytest.mark.parametrize("title, name", [
    ("Licensing Board @6:00p.m.", "Licensing Board"), ("Board of Library Trustees at 1:00 p.m.", "Board of Library Trustees"),
    ("Traffic Board - 4 PM", "Traffic Board"), ("Watuppa Water Board@6:30 PM", "Watuppa Water Board"),
    ("Planning Board Meeting", "Planning Board Meeting"), ("Board of Health 2026 Budget Hearing", "Board of Health 2026 Budget Hearing")])
def test_an_events_name_without_its_time(title, name):
    assert revize.event_name(title) == name


def test_minutes_of_a_year_are_never_a_meeting():
    def row(note, minutes, date="2026-12-31", agendas=()):
        return {"date": date, "note": note, "agendas": list(agendas), "video": None, "detail": None, "links": [],
                "minutes": [{"url": f"{FALL_RIVER}/{name}.pdf", "text": "Minutes"} for name in minutes]}
    assert pages_fetch.year_minutes(row("", ["Combined 2026 Minutes"]))
    assert pages_fetch.year_minutes(row("2026 Annual Minutes", ["x"], date="2026-06-30"))
    # Never by its date alone, nor by "annual" or "year" without being a year's minutes.
    assert not pages_fetch.year_minutes(row("", ["12-31-26 City Council"]))
    assert not pages_fetch.year_minutes(row("Annual Meeting", ["Annual Meeting 2026-06-30"], date="2026-06-30"))
    assert not pages_fetch.year_minutes(row("Fiscal Year 2027 Budget", ["FY27 Budget Hearing"], date="2026-06-30"))
    assert not pages_fetch.year_minutes(row("Combined Meeting with School Committee", ["Joint 11-10-26"]))
    assert not pages_fetch.year_minutes(row("", ["Combined 2026 Minutes"], agendas=[{"url": "a", "text": "Agenda"}]))


def test_a_page_that_fails_keeps_what_was_known_of_it(config, tmp_path):
    before = NOW.replace(day=1)
    pages_fetch.run(config, fall_river_site(), tmp_path, now=before)

    def maintenance(site):
        site.get = (lambda original: lambda url: FakeResponse(b"<html>Site maintenance</html>")
                    if url.endswith(COUNCIL_PAGE) else original(url))(site.get)
        return site
    pages_fetch.run(config, maintenance(fall_river_site()), tmp_path, now=before)
    status = pages_fetch.run(config, fall_river_site(missing=(COUNCIL_PAGE,)), tmp_path, now=before)
    assert status["pages"]["City Council"]["emptied"] and status["pages"]["City Council"]["unread"]
    pages_fetch.run(config, maintenance(fall_river_site()), tmp_path, now=before)
    assert load(tmp_path)["revize-704"]["listed"] is True


def test_a_stop_while_reading_pages_keeps_the_detail_pages_read(config, tmp_path):
    pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    config["revize_meetings"]["boards"] = {"City Council": COUNCIL_PAGE, "A": "a.php", "B": "b.php", "C": "c.php"}
    site = fall_river_site()
    site.get = (lambda original: lambda url: (_ for _ in ()).throw(FetchError(f"{url}: HTTP 503", 503))
                if url.endswith(("/a.php", "/b.php", "/c.php")) else original(url))(site.get)
    with pytest.raises(revize.Stopped):
        pages_fetch.run(config, site, tmp_path, now=NOW)
    status = json.loads((tmp_path / "meetings" / meeting_sources.status_file("revize")).read_text())
    assert "705" in status["details_read"] and "705" in status["details"]


def test_a_cancelled_posting_and_its_second_posting_are_two_meetings(config, tmp_path):
    reposted = page("fall_river_city_council.html").replace("Joint Meeting", "Regular Meeting - Cancelled", 1).replace(
        "Regular Meeting", "Regular Meeting (SECOND POSTING)", 2).replace(
        "Regular Meeting (SECOND POSTING) - Cancelled", "Regular Meeting - Cancelled", 1)
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(reposted.encode()) if url.endswith(COUNCIL_PAGE)
                else original(url))(site.get)
    pages_fetch.run(config, site, tmp_path, now=NOW.replace(day=1))
    store = load(tmp_path)
    assert (store["revize-704"]["status"], store["revize-706"]["status"]) == ("cancelled", "scheduled")
    assert store["revize-704"]["listed"] and store["revize-706"]["listed"]


def test_downloads_take_a_turn_at_revizes_file_servers(config, tmp_path, monkeypatch):
    from pipeline import http
    entered = []
    monkeypatch.setattr(http, "vendor_gate", lambda: type("G", (), {"enter": staticmethod(entered.append)})())
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert entered == [revize.FILES_GATE]
    assert calendar_fetch.READER.vendor is None and pages_fetch.READER.vendor is None


# ---- Places, statuses, committees, and checks -------------------------------------------------

@pytest.mark.parametrize("line, ends", [("Fall River, MA 02722", True), ("Fall River, MA 02722.", True),
                                        ("Quincy MA 02169", True), ("Fall River, MA", True), ("6:00 PM", False),
                                        ("Room 6 PM", False), ("Springfield, ZZ 01103", False),
                                        ("City Hall, OR", False), ("Salem, OR 97301", True), ("Portland, ME 04101", True)])
def test_a_line_that_ends_as_an_address_does(line, ends):
    assert revize.town_line(line) is ends


def test_a_time_isnt_a_place():
    item = {"desc": "Regular%20meeting%3Cbr%20%2F%3E6%3A00%20PM%3Cbr%20%2F%3E", "location": ""}
    assert revize.event_place(item) is None
    item = {"desc": "Room%20A%3Cbr%20%2F%3EFall%20River%2C%20MA%2002722.", "location": ""}
    assert revize.event_place(item) == "Room A, Fall River, MA 02722."


@pytest.mark.parametrize("title", ["Licensing Board @ 4:00 PM - CANCELLED", "Licensing Board - 1 PM Cancelled",
                                   "Licensing Board 6:00 POSTPONED"])
def test_a_status_after_the_time_is_read(config, tmp_path, title):
    site = fall_river_site()
    for item in site.calendar:
        if item["title"].startswith("Licensing Board"):
            item["title"] = title
    calendar_fetch.run(config, site, tmp_path, now=NOW)
    licensing = next(m for m in load(tmp_path).values() if m["body"] == "Licensing Board")
    assert licensing["status"] in ("cancelled", "postponed")


def test_a_page_where_a_file_should_be_counts_toward_the_stop(config, tmp_path):
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(b"<html><body>Please sign in</body></html>")
                if ".pdf" in url else original(url))(site.get)
    with pytest.raises(revize.Stopped, match="3 files failed"):
        pages_fetch.run(config, site, tmp_path, now=NOW)
    status = json.loads((tmp_path / "meetings" / meeting_sources.status_file("revize")).read_text())
    # Each file's try is counted: three such runs give them up, to be tried again a week on.
    assert [e["tries"] for e in status["failed_files"].values()] == [1, 1, 1]


@pytest.mark.parametrize("name, bodies, board", [
    ("City Council Committee on Finance", {}, None), ("City Council Meeting", {}, "City Council"),
    ("City Council Finance Subcommittee", {}, None), ("City Council Finance Committee", {}, None),
    ("Joint Meeting of the City Council and School Committee", {}, "City Council"),
    ("City Council Committee of the Whole", {}, "City Council"), ("City Council Committee Reports", {}, "City Council"),
    ("City Council Meeting in Committee Room 2", {}, "City Council"),
    ("City Council Committee on Finance", {"Committee on Finance": "City Council Committee on Finance"},
     "City Council Committee on Finance"),
    # A committee the board's own name has: "Community Preservation" names the Community Preservation Committee.
    ("Community Preservation Committee", {"Community Preservation": "Community Preservation Committee"},
     "Community Preservation Committee"),
    ("Facilities and Operations Subcommittee", {"Facilities and Operations": "School Committee Facilities Subcommittee"},
     "School Committee Facilities Subcommittee")])
def test_a_committee_isnt_filed_under_its_parent(name, bodies, board):
    assert revize.board_for(name, {"bodies": bodies}, None, ["City Council"]) == board


def test_the_meetings_own_minutes_on_its_detail_page_over_an_executive_sessions_in_its_row():
    row = {"record": "1", "date": "2026-11-10", "note": "", "agendas": [], "video": None, "detail": "d", "links": [],
           "minutes": [{"url": f"{QUINCY}/exec.pdf", "text": "Executive Session Minutes"}]}
    detail = {"agendas": [], "links": [], "minutes": [{"url": f"{QUINCY}/m.pdf", "text": "Minutes of November 10"}]}
    found = pages_fetch.with_detail(row, detail)
    assert revize.chosen_minutes(found["minutes"])[0]["url"] == f"{QUINCY}/m.pdf"


def test_each_calendar_of_meetings_emptied_by_itself(config, tmp_path):
    config["revize_calendar_meetings"]["calendars"] = ["Official Meetings", "City Events"]
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    site = fall_river_site()
    site.calendar = [i for i in site.calendar if i["primary_calendar_name"] != "Official Meetings"]
    status = calendar_fetch.run(config, site, tmp_path, now=NOW)
    later = next(m for m in load(tmp_path).values() if m["date"] == "2026-12-17")
    assert status["calendars_emptied"] == ["official meetings"] and later["listed"] is True


def test_a_meetings_check_date_is_written_only_when_its_file_was_read(config, tmp_path):
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    store = load(tmp_path)
    # Saved today: read again tomorrow.
    assert all(m.get("agendas_checked") == "2026-12-13" for m in store.values() if m.get("agendas"))
    calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW.replace(day=20))
    store = load(tmp_path)
    # A week on, only the meetings read again (those a week ahead or less) have a new date.
    assert {m["date"] for m in store.values() if m.get("agendas_checked") == "2026-12-20"} <= {"2026-12-20", "2026-12-27"}


# ---- Pages and detail pages that fail, and what's remembered --------------------------------------

def test_detail_pages_that_fail_for_good_leave_the_meetings_and_are_given_up(config, tmp_path):
    def site_now():
        site = fall_river_site()
        site.get = (lambda original: lambda url: (_ for _ in ()).throw(FetchError(f"{url}: HTTP 500", 500))
                    if "agenda_detail" in url else original(url))(site.get)
        return site
    # Only two rows have detail pages: they fail, the run goes on, and their rows are recorded without them.
    for _ in range(revize.TRIES):
        status = pages_fetch.run(config, site_now(), tmp_path, now=NOW)
        assert status["meetings_listed"] == 6
    detail = [e for u, e in status["failed_files"].items() if "agenda_detail" in u]
    assert len(detail) == 2 and all(e["tries"] == revize.TRIES for e in detail)
    asked = []
    site = site_now()
    site.get = (lambda original: lambda url: asked.append(url) or original(url))(site.get)
    pages_fetch.run(config, site, tmp_path, now=NOW)
    assert not any("agenda_detail" in u for u in asked)


def test_detail_pages_failing_one_after_another_dont_stop_the_documents(config, tmp_path):
    rows = page("fall_river_city_council.html")
    for record in ("704", "706", "703", "691", "690", "687"):
        rows = rows.replace(f'name="agendas_minutes_rz{record}"></a>',
                            f'name="agendas_minutes_rz{record}"></a><a href="agenda_detail_T7_R{record}.php">More...</a>')
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(rows.encode()) if url.endswith(COUNCIL_PAGE)
                else (_ for _ in ()).throw(FetchError(f"{url}: HTTP 500", 500)) if "agenda_detail" in url
                else original(url))(site.get)
    status = pages_fetch.run(config, site, tmp_path, now=NOW)
    # The detail pages stop being read after three in a row; the documents are saved all the same.
    assert len(load(tmp_path)) == 6 and status["documents_added"] == 9
    assert status["detail_pages_read"] == 3 and any("detail pages failed" in e for e in status["errors"])


def test_a_board_page_that_fails_is_read_again_and_reported_while_given_up(config, tmp_path):
    # A 404 once: read again the next run, once the page is back.
    pages_fetch.run(config, fall_river_site(missing=(COUNCIL_PAGE,)), tmp_path, now=NOW)
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW.replace(day=14))
    assert status["meetings_listed"] == 6 and not status["failed_files"]
    # A 404 on three runs: given up, and reported every run until it's read again, a week on.
    other = tmp_path / "other"
    for day in (13, 14, 15, 16, 17):
        status = pages_fetch.run(config, fall_river_site(missing=(COUNCIL_PAGE,)), other, now=NOW.replace(day=day))
        assert any(e.startswith("City Council:") for e in status["errors"])
    site = fall_river_site()
    status = pages_fetch.run(config, site, other, now=NOW.replace(day=22))
    assert status["meetings_listed"] == 6


def test_a_refusal_keeps_what_the_last_run_knew_of_the_pages_not_reached(config, tmp_path):
    config["revize_meetings"]["boards"] = {"Board of Health": "health.php", "City Council": COUNCIL_PAGE}
    before = NOW.replace(day=1)

    def maintenance(site):
        site.get = (lambda original: lambda url: FakeResponse(b"<html>Site maintenance</html>")
                    if url.endswith(COUNCIL_PAGE) else original(url))(site.get)
        return site
    pages_fetch.run(config, fall_river_site(missing=("health.php",)), tmp_path, now=before)
    pages_fetch.run(config, maintenance(fall_river_site(missing=("health.php",))), tmp_path, now=before)
    with pytest.raises(FetchError):
        pages_fetch.run(config, fall_river_site(refuse=("health.php",)), tmp_path, now=before)
    pages_fetch.run(config, maintenance(fall_river_site(missing=("health.php",))), tmp_path, now=before)
    assert load(tmp_path)["revize-704"]["listed"] is True


@pytest.mark.parametrize("note, minutes", [("Annual Meeting", "Annual_Meeting_Minutes_2026"),
                                           ("2026 Annual Meeting Minutes", "FY2027 Budget Hearing"),
                                           ("", "2026 Annual Hearing Minutes")])
def test_a_meetings_own_words_keep_it_a_meeting(note, minutes):
    row = {"date": "2026-06-30", "note": note, "agendas": [], "video": None, "detail": None, "links": [],
           "minutes": [{"url": f"{FALL_RIVER}/{minutes}.pdf", "text": "Minutes"}]}
    assert not pages_fetch.year_minutes(row)


def test_a_years_minutes_are_warned_of_once(config, tmp_path):
    combined = page("fall_river_city_council.html").replace(
        "Joint Meeting of the City Council & School Committee 12-8-2026.pdf", "Combined 2026 Minutes.pdf").replace(
        ">Agenda Packet</A>", ">Minutes</A>", 1).replace("12/08/26\n                Joint Meeting", "12/31/26", 1)
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(combined.encode()) if url.endswith(COUNCIL_PAGE)
                else original(url))(site.get)
    first = pages_fetch.run(config, site, tmp_path, now=NOW)
    second = pages_fetch.run(config, site, tmp_path, now=NOW)
    assert first["new_rows_skipped"] and not second["new_rows_skipped"] and second["rows_skipped"]
    assert len(pages_fetch.warnings(first)) == 1 and not pages_fetch.warnings(second)


@pytest.mark.parametrize("name, board", [
    ("City Council Ways and Means Committee", None), ("City Council Finance and Budget Committee", None),
    ("City Council / School Committee", "City Council"), ("City Council - School Committee", "City Council"),
    ("City Council w/ School Committee", "City Council"), ("Joint City Council School Committee Meeting", "City Council"),
    ("City Council and School Committee Meeting", "City Council")])
def test_joint_meetings_go_to_the_first_board_named(name, board):
    assert revize.board_for(name, {"bodies": {}}, None, ["City Council", "School Committee"]) == board


def test_executive_session_minutes_by_their_file_name():
    minutes = [{"url": f"{QUINCY}/Minutes_11-10-26.pdf", "text": ""},
               {"url": f"{QUINCY}/Executive_Session_Minutes_11-10-26.pdf", "text": ""}]
    assert revize.chosen_minutes(minutes) == minutes[:1]


def test_dashes_are_spaces_in_revisions_and_copies():
    assert revize.revision("Planning-Revised-Agenda") == 1
    agendas = [{"url": f"{QUINCY}/Agenda.pdf", "text": "Agenda", "revision": 0},
               {"url": f"{QUINCY}/Agenda-ADA.pdf", "text": "", "revision": 0}]
    assert [a["url"] for a in revize.chosen_agenda(agendas)][0].endswith("Agenda-ADA.pdf")


def test_an_address_not_listed_for_two_months_is_forgotten():
    tries = revize.Tries({"https://x.gov/a.pdf": {"tries": 1, "last": "2026-09-01", "gone": False, "seen": "2026-09-01"},
                          "https://x.gov/b.pdf": {"tries": 1, "last": "2026-12-01", "gone": False, "seen": "2026-12-01"}},
                         "2026-12-13")
    assert list(tries.kept()) == ["https://x.gov/b.pdf"]


def test_an_earlier_count_is_retried_and_a_broken_entry_dropped():
    tries = revize.Tries({"https://x.gov/a.pdf": 3, "https://x.gov/b.pdf": "three"}, "2026-12-13")
    assert tries.notes and "https://x.gov/b.pdf" not in tries.entries
    # Read as tried last today: given up for a week, then tried again.
    assert tries.given_up("https://x.gov/a.pdf")
    later = revize.Tries(tries.kept(), "2026-12-20")
    assert not later.given_up("https://x.gov/a.pdf")


def test_a_broken_status_entry_doesnt_stop_the_run(config, tmp_path):
    (tmp_path / "meetings").mkdir(parents=True)
    (tmp_path / "meetings" / meeting_sources.status_file("revize")).write_text(
        json.dumps({"failed_files": {"https://x.gov/a.pdf": ["no"]}}))
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert any("can't be read" in e for e in status["errors"]) and status["meetings_listed"] == 6


@pytest.mark.parametrize("label", ["Revised Agenda 3-10-26", "Revised Agenda 3/10/2026", "Revised Agenda 12-1-26",
                                   "Revised Agenda 3-10-2026"])
def test_a_date_isnt_a_revisions_number(label):
    assert revize.revision(label) == 1
    agendas = [{"url": f"{QUINCY}/a.pdf", "text": label, "revision": revize.revision(label)},
               {"url": f"{QUINCY}/b.pdf", "text": "Second Revised Agenda", "revision": revize.revision("Second Revised Agenda")}]
    assert revize.chosen_agenda(agendas)[0]["text"] == "Second Revised Agenda"


@pytest.mark.parametrize("name", ["City Council, Committee on Finance", "City Council - Committee on Finance",
                                  "City Council / Committee on Finance"])
def test_a_board_and_its_own_committee_are_the_committees_meeting(name):
    settings = {"bodies": {"Committee on Finance": "City Council Committee on Finance"}}
    assert revize.board_for(name, settings, None, ["City Council"]) == "City Council Committee on Finance"


def test_entries_with_dates_that_cant_be_read_are_dropped():
    tries = revize.Tries({"https://x.gov/a.pdf": {"tries": 1, "last": "yesterday", "gone": False},
                          "https://x.gov/b.pdf": {"tries": 1, "seen": 5}}, "2026-12-13")
    assert not tries.entries and len(tries.notes) == 2


def test_a_failed_address_keeps_the_day_it_first_failed_and_whether_its_a_file():
    error = FetchError("https://x.gov/a.pdf: not a PDF")
    tries = revize.Tries({"https://x.gov/old.pdf": {"tries": 1, "last": "2026-12-01", "seen": "2026-12-01"},
                          "https://x.gov/odd.pdf": {"tries": 1, "first": "soon"}}, "2026-12-11")
    tries.failed("https://x.gov/a.pdf", error)
    tries.failed("https://x.gov/board.php", error, file=False)
    tries.failed("https://x.gov/old.pdf", error)
    later = revize.Tries(tries.kept(), "2026-12-12")
    later.failed("https://x.gov/a.pdf", error)
    kept = later.kept()
    assert (kept["https://x.gov/a.pdf"]["first"], kept["https://x.gov/a.pdf"]["tries"]) == ("2026-12-11", 2)
    assert kept["https://x.gov/board.php"]["file"] is False and kept["https://x.gov/a.pdf"]["file"] is True
    # An entry kept before first days were, or with one that can't be read, has none: it's never dated by a guess.
    assert kept["https://x.gov/old.pdf"]["first"] is None and kept["https://x.gov/odd.pdf"]["first"] is None


def test_an_earlier_list_of_rows_skipped_is_read_or_dropped(config, tmp_path):
    (tmp_path / "meetings").mkdir(parents=True)
    (tmp_path / "meetings" / meeting_sources.status_file("revize")).write_text(
        json.dumps({"rows_skipped": [{"board": "City Council", "date": "2026-12-31", "note": ""}]}))
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert status["rows_skipped"] == []


@pytest.mark.parametrize("label", ["ExecutiveSession Minutes", "Executive Sessions Minutes", "Executive-Session.pdf"])
def test_executive_sessions_minutes_in_any_spelling(label):
    assert revize.executive({"url": f"{QUINCY}/m.pdf", "text": label})


def test_a_row_is_a_years_minutes_only_when_every_minutes_file_is():
    row = {"date": "2026-12-31", "note": "", "agendas": [], "video": None, "detail": None, "links": [],
           "minutes": [{"url": f"{FALL_RIVER}/Combined 2026 Minutes.pdf", "text": "Minutes"},
                       {"url": f"{FALL_RIVER}/12-31-26 City Council.pdf", "text": "Minutes"}]}
    assert not pages_fetch.year_minutes(row)
    assert not pages_fetch.year_minutes({**row, "note": "Work Sessions", "minutes": row["minutes"][:1]})


@pytest.mark.parametrize("label", ["Revised_Agenda_3_10_26", "Revised Agenda 3 10 26", "Revised_3-10-26",
                                   "Revised Agenda_3-10-26.pdf"])
def test_a_date_in_any_form_isnt_a_revisions_number(label):
    assert revize.revision(label) == 1


def noted_sources(tmp_path, monkeypatch, config, status):
    from pipeline import http, update
    noted = tmp_path / "failed"
    noted.unlink(missing_ok=True)
    monkeypatch.setenv(http.FAILED_SOURCES_ENV, str(noted))
    code = pages_fetch.checks(config, status)
    return code, update.noted_sources(noted)


def test_a_board_page_given_up_reaches_the_daily_alert(config, tmp_path, monkeypatch):
    for day in (11, 12, 13):
        status = pages_fetch.run(config, fall_river_site(missing=(COUNCIL_PAGE,)), tmp_path, now=NOW.replace(day=day))
    code, sources = noted_sources(tmp_path, monkeypatch, config, status)
    assert code == 1 and sources == [{"table": "revize_meetings", "name": "City of Fall River: City Council",
                                      "kind": "http", "status": 404}]
    # Still flagged on the next run, while it's given up; not once it reads again.
    status = pages_fetch.run(config, fall_river_site(missing=(COUNCIL_PAGE,)), tmp_path, now=NOW.replace(day=14))
    assert noted_sources(tmp_path, monkeypatch, config, status)[0] == 1
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW.replace(day=20))
    assert noted_sources(tmp_path, monkeypatch, config, status) == (0, [])


def test_a_page_emptied_for_more_than_a_run_reaches_the_daily_alert(config, tmp_path, monkeypatch):
    before = NOW.replace(day=1)
    pages_fetch.run(config, fall_river_site(), tmp_path, now=before)

    def maintenance():
        site = fall_river_site()
        site.get = (lambda original: lambda url: FakeResponse(b"<html>Site maintenance</html>")
                    if url.endswith(COUNCIL_PAGE) else original(url))(site.get)
        return site
    status = pages_fetch.run(config, maintenance(), tmp_path, now=before)
    assert noted_sources(tmp_path, monkeypatch, config, status) == (0, [])
    status = pages_fetch.run(config, maintenance(), tmp_path, now=before)
    code, sources = noted_sources(tmp_path, monkeypatch, config, status)
    assert code == 1 and sources[0]["kind"] == "reader_error"


def test_a_board_page_with_no_agendas_list_reaches_the_daily_alert(config, tmp_path, monkeypatch):
    config["revize_meetings"]["boards"] = {"City Council": COUNCIL_PAGE, "Planning Board": "planning.php",
                                           "Housing Committee": "housing.php"}
    # Planning's address is a page without the list (a wrong page); the Housing Committee's has the list, no rows yet.
    empty_list = b"<html><body><script>RZ.module = 'agendas_minutes';</script><!--Agenda Minutes List Starts--></body></html>"
    site = fall_river_site()
    site.get = (lambda original: lambda url: FakeResponse(b"<html><body>Planning</body></html>")
                if url.endswith("planning.php") else FakeResponse(empty_list) if url.endswith("housing.php")
                else original(url))(site.get)
    status = pages_fetch.run(config, site, tmp_path, now=NOW)
    code, sources = noted_sources(tmp_path, monkeypatch, config, status)
    assert code == 1 and [s["name"] for s in sources] == ["City of Fall River: Planning Board"]


@pytest.mark.parametrize("label, revision", [
    ("Revised Agenda 2 3-10-26", 2), ("Revised_Agenda_2_3-10-26.pdf", 2), ("Revised Agenda #2 3-10-26", 2),
    ("Revised Agenda 2 3/10/26", 2), ("Revision 2 - 3/10/26", 2), ("Revision", 1),
    ("Revised_Agenda_3_10_26", 1), ("Revised Agenda 3 10 26", 1), ("Revised_3-10-26", 1),
    ("Revised Agenda_3-10-26.pdf", 1)])
def test_a_revisions_number_beside_a_date(label, revision):
    assert revize.revision(label) == revision


# ---- Finding the boards' pages -------------------------------------------------------------

def board_page(heading: str = "Agendas and Minutes", subheader: str = "", rows: bool = True) -> str:
    """A board's page: the module's list (with one row's anchor, or none yet), under a heading."""
    anchor = '<a name="agendas_minutes_rz9001"></a>' if rows else ""
    return (f'<html><head><base href="{QUINCY}/" /></head><body><h1 id="page-title">{heading}</h1>'
            f'<div id="post"><span class="subheader">{subheader}</span><!--Agenda Minutes List Starts-->{anchor}'
            "</div></body></html>")


def list_page(links: list[tuple[str, str]], menu: list[tuple[str, str]] = ()) -> str:
    """A list of boards' pages: links in its text, and in its menu of the section's pages (the "Related Pages")."""
    def anchors(items):
        return "".join(f'<li><a href="{href}">{label}</a></li>' for href, label in items)
    return (f'<html><head><base href="{QUINCY}/" /></head><body><nav><a href="government/index.php">Government</a>'
            f'<a href="government/boards/other_board.php">Other Board</a></nav>'
            f'<aside id="flyout-wrap"><ul>{anchors(menu)}</ul></aside>'
            f'<div id="post"><ul>{anchors(links)}</ul><a href="Documents/roster.pdf">Roster</a>'
            f'<a href="https://elsewhere.example.org/board.php">Regional Board</a></div>'
            '<footer><a href="government/footer_link.php">Footer</a></footer></body></html>')


def test_a_boards_page_is_known_by_its_module_not_its_address():
    assert revize.has_module(page("fall_river_city_council.html"))
    # A board that hasn't posted yet: the module's list, with no row.
    assert revize.has_module(board_page(rows=False))
    # Auburn's page address has the words; a page that only links it isn't a board's.
    assert not revize.has_module('<a href="government/city_council/agendas_minutes.php">Agendas &amp; Minutes</a>')
    assert not revize.parse_rows('<a href="government/city_council/agendas_minutes.php">x</a>', QUINCY)["module"]


def test_a_lists_links_are_its_texts_and_its_menus_not_the_sites_navigation():
    html_page = list_page([("government/agendas___minutes/planning_board.php", "Planning Board"),
                           ("government/agendas___minutes/planning_board.php#2026", "Planning Board again")],
                          menu=[("government/agendas___minutes/lepc.php", "LEPC")])
    found = revize.content_links(html_page, f"{QUINCY}/government/agendas___minutes/index.php", QUINCY)
    assert found == [{"url": f"{QUINCY}/government/agendas___minutes/planning_board.php", "text": "Planning Board"},
                     {"url": f"{QUINCY}/government/agendas___minutes/lepc.php", "text": "LEPC"}]


def test_the_homepages_links_to_its_lists():
    home = (f'<html><head><base href="{QUINCY}/" /></head><body><a href="government/agendas___minutes/index.php">'
            'Agendas and Minutes</a><a href="government/boards___commissions/index.php">Boards &amp; Commissions</a>'
            '<a href="news/item.php">read more about Town seeks three for Boards and Commissions</a>'
            '<a href="https://other.example.org/agendas.php">Agendas &amp; Minutes</a></body></html>')
    assert [link["url"] for link in revize.index_links(home, f"{QUINCY}/", QUINCY)] == [
        f"{QUINCY}/government/agendas___minutes/index.php", f"{QUINCY}/government/boards___commissions/index.php"]


@pytest.mark.parametrize("label, heading, subheader, url, name", [
    ("Planning Board", "Agendas and Minutes", "", "x/planning_board.php", "Planning Board"),
    ("Development Review Board (DRB)", "", "", "x/drb.php", "Development Review Board"),
    ("", "Select Board Agendas &amp; Minutes", "", "x/agendas___minutes.php", "Select Board"),
    ("Agendas &amp; Minutes", "Agendas &amp; Minutes", "", "government/city_council/agendas_minutes.php", "City Council"),
    ("LEPC", "Agendas and Minutes", "Local Emergency Planning Committee", "x/lepc.php", "Local Emergency Planning Committee"),
    ("", "Agendas and Minutes", "Planning Board", "x/a.php", "Planning Board"),
    ("Minutes", "Conservation Commission", "", "x/b.php", "Conservation Commission"),
])
def test_a_boards_name_from_its_list_or_its_page(label, heading, subheader, url, name):
    assert revize.board_name(board_page(heading, subheader), f"{QUINCY}/{url}", label) == name


def lists_site(extra: dict | None = None) -> dict:
    """Quincy's lists: its Agendas and Minutes page, linking two boards' pages, a page that isn't a board's, and the
    City Council's own list of its committees' pages."""
    return {
        f"{QUINCY}/government/agendas___minutes/index.php": list_page(
            [("government/agendas___minutes/planning_board.php", "Planning Board"),
             ("government/agendas___minutes/about.php", "About these pages")],
            menu=[("government/agendas___minutes/lepc.php", "LEPC"),
                  ("government/council/council_agendas___minutes/index.php", "City Council")]),
        f"{QUINCY}/government/agendas___minutes/planning_board.php": board_page(),
        f"{QUINCY}/government/agendas___minutes/lepc.php": board_page(subheader="Local Emergency Planning Committee",
                                                                       rows=False),
        f"{QUINCY}/government/agendas___minutes/about.php": "<html><body><div id='post'>About</div></body></html>",
        f"{QUINCY}/government/council/council_agendas___minutes/index.php": list_page(
            [], menu=[("government/council/council_agendas___minutes/city_council.php", "City Council"),
                      ("government/council/council_agendas___minutes/finance_committee.php", "Finance Committee")]),
        f"{QUINCY}/government/council/council_agendas___minutes/city_council.php": board_page("Quincy City Council"),
        f"{QUINCY}/government/council/council_agendas___minutes/finance_committee.php": board_page("Quincy City Council"),
        **(extra or {})}


def test_the_lists_boards_pages_are_found_and_kept():
    site, asked = lists_site(), []

    def fetch(url, listed):
        asked.append(url)
        return site.get(url)
    index = f"{QUINCY}/government/agendas___minutes/index.php"
    known = {}
    found = revize.find_boards(fetch, [index], QUINCY, known, "2026-12-13", 50)
    assert found == {"boards": {
        f"{QUINCY}/government/agendas___minutes/planning_board.php": "Planning Board",
        f"{QUINCY}/government/agendas___minutes/lepc.php": "Local Emergency Planning Committee",
        f"{QUINCY}/government/council/council_agendas___minutes/city_council.php": "City Council",
        f"{QUINCY}/government/council/council_agendas___minutes/finance_committee.php": "City Council Finance Committee"},
        "waiting": 0, "complete": True}
    assert known[f"{QUINCY}/government/agendas___minutes/about.php"]["kind"] == "other"
    assert known[f"{QUINCY}/government/council/council_agendas___minutes/index.php"]["kind"] == "index"
    # The next time, the lists alone: the pages they link are known.
    asked.clear()
    revize.find_boards(fetch, [index], QUINCY, known, "2026-12-14", 50)
    assert asked == [index, f"{QUINCY}/government/council/council_agendas___minutes/index.php"]
    # A page that wasn't a board's is looked at again a month on: it may carry the module by then.
    asked.clear()
    revize.find_boards(fetch, [index], QUINCY, known, "2027-01-20", 50)
    assert f"{QUINCY}/government/agendas___minutes/about.php" in asked


def test_a_list_that_cant_be_read_drops_no_board_and_the_rest_wait_for_the_next_call():
    site = lists_site()
    index = f"{QUINCY}/government/agendas___minutes/index.php"
    def fetch(url, listed):
        return site.get(url)
    found = revize.find_boards(fetch, [index], QUINCY, known := {}, "2026-12-13", 2)
    assert found["waiting"] == 2 and len(found["boards"]) == 1
    found = revize.find_boards(fetch, [index], QUINCY, known, "2026-12-14", 50)
    assert len(found["boards"]) == 4
    found = revize.find_boards(lambda url, listed: None, [index], QUINCY, known, "2026-12-15", 50)
    assert len(found["boards"]) == 4 and not found["complete"]


@pytest.fixture
def quincy_config(config):
    config["revize_meetings"] = {"site_url": QUINCY, "source_name": "City of Quincy", "since": "2026-07-01",
                                 "boards": {"Planning Board": PLANNING_PAGE},
                                 "index": ["government/agendas___minutes/index.php"]}
    return config


def quincy_site(**changes):
    pages = {path[len(QUINCY) + 1:]: html_page for path, html_page in lists_site().items()}
    pages.update({PLANNING_PAGE: "quincy_planning_board.html", **changes})
    return FakeSite(pages=pages)


def test_a_board_the_list_links_is_read_by_its_name_and_warned_of_once(quincy_config, tmp_path):
    status = pages_fetch.run(quincy_config, quincy_site(), tmp_path, now=NOW)
    assert status["boards_found"] == {
        "Local Emergency Planning Committee": f"{QUINCY}/government/agendas___minutes/lepc.php",
        "City Council": f"{QUINCY}/government/council/council_agendas___minutes/city_council.php",
        "City Council Finance Committee": f"{QUINCY}/government/council/council_agendas___minutes/finance_committee.php"}
    assert status["new_boards_found"] == ["City Council", "City Council Finance Committee",
                                          "Local Emergency Planning Committee"]
    assert any("City Council Finance Committee: a board's page" in w for w in pages_fetch.warnings(status))
    # The found boards' pages are read as the configured one is (they have no rows yet).
    assert set(status["pages"]) == {"Planning Board", "Local Emergency Planning Committee", "City Council",
                                    "City Council Finance Committee"}
    assert {m["body"] for m in load(tmp_path).values()} == {"Planning Board"}
    site = quincy_site()
    status = pages_fetch.run(quincy_config, site, tmp_path, now=NOW.replace(day=14))
    assert status["new_boards_found"] == [] and set(status["boards_found"]) == {
        "Local Emergency Planning Committee", "City Council", "City Council Finance Committee"}
    # The lists, then the boards' pages: nothing looked at again.
    assert f"{QUINCY}/government/agendas___minutes/about.php" not in site.urls


def test_a_found_page_left_out_or_named_as_a_listed_board_is_not_read(quincy_config, tmp_path):
    # The council's own page left out too: the list still links it, so its committees are still the council's.
    quincy_config["revize_meetings"]["skip_pages"] = ["government/agendas___minutes/lepc.php",
                                                      "government/council/council_agendas___minutes/city_council.php"]
    quincy_config["revize_meetings"]["boards"]["City Council Finance Committee"] = "government/finance.php"
    status = pages_fetch.run(quincy_config, quincy_site(**{"government/finance.php": board_page()}), tmp_path, now=NOW)
    assert status["boards_found"] == {}
    assert any("named 'City Council Finance Committee', as another page's board is" in e for e in status["errors"])


def test_a_row_a_found_page_lists_too_is_the_configured_pages(quincy_config, tmp_path):
    # A page of every board's rows, found on the list: its rows are the Planning Board page's.
    every = {"government/agendas___minutes/index.php": list_page([("government/all.php", "All Boards")]),
             "government/all.php": "quincy_planning_board.html"}
    status = pages_fetch.run(quincy_config, quincy_site(**every), tmp_path, now=NOW)
    assert status["boards_found"] == {"All Boards": f"{QUINCY}/government/all.php"}
    assert status["rows_listed_twice"] > 0
    assert {m["body"] for m in load(tmp_path).values()} == {"Planning Board"}


def test_configured_pages_listing_one_row_record_it_as_before(quincy_config, tmp_path):
    quincy_config["revize_meetings"].pop("index")
    quincy_config["revize_meetings"]["boards"]["Every Board"] = "government/all.php"
    status = pages_fetch.run(quincy_config, quincy_site(**{"government/all.php": "quincy_planning_board.html"}), tmp_path,
                             now=NOW)
    assert status["rows_listed_twice"] == 0
    assert {m["body"] for m in load(tmp_path).values()} == {"Every Board"}


def test_a_linked_page_that_refuses_or_fails_never_stops_the_run(quincy_config, tmp_path):
    # The list links a staff page that answers 403 and three that time out: the boards' pages are read all the same.
    extra = {"government/agendas___minutes/index.php": list_page(
        [("government/staff.php", "Staff"), *[(f"government/down{n}.php", f"Down {n}") for n in range(3)],
         ("government/agendas___minutes/planning_board.php", "Planning Board")])}
    site = quincy_site(**extra)
    original = site.get

    def get(url):
        if url.endswith("staff.php"):
            raise FetchError(f"{url}: HTTP 403", 403)
        if "/down" in url:
            raise FetchError(f"{url}: timed out", None, "timeout")
        return original(url)
    site.get = get
    status = pages_fetch.run(quincy_config, site, tmp_path, now=NOW)
    assert status["rows_listed"] > 0 and status["pages"]["Planning Board"]["rows"] > 0
    known = json.loads((tmp_path / "meetings" / "revize_status.json").read_text())["index_pages"]
    # The refusal is kept (asked again a month on); the timeouts aren't (asked again next run).
    assert known[f"{QUINCY}/government/staff.php"]["kind"] == "other"
    assert not any("/down" in u for u in known)


@pytest.mark.parametrize("site_url, link", [
    ("http://www.quincyma.gov", "https://www.quincyma.gov/government/a.php"),
    ("https://quincyma.gov", "https://www.quincyma.gov/government/a.php"),
    ("https://www.quincyma.gov", "https://quincyma.gov/government/a.PHP#top")])
def test_a_linked_page_is_known_at_the_sites_own_address(site_url, link):
    assert revize.site_page(link, site_url) == f"{site_url}/government/a.{'PHP' if 'PHP' in link else 'php'}"


def test_a_configs_index_and_skip_pages_are_checked(config):
    config["revize_meetings"] = {"site_url": QUINCY, "source_name": "City of Quincy", "since": "2026-07-01",
                                 "index": ["government/agendas___minutes/index.php"]}
    revize.check(config)
    for bad in ({"index": "government/agendas___minutes/index.php"}, {"skip_pages": [3]}, {"index": []},
                {"max_index_checks_per_run": 0}):
        broken = copy.deepcopy(config)
        broken["revize_meetings"].update(bad)
        with pytest.raises(SystemExit):
            revize.check(broken)


# ---- A status of the wrong kind ----------------------------------------------------------

def test_a_pages_status_of_the_wrong_kind_is_read_as_none_not_a_crash(config, tmp_path):
    status_file = tmp_path / "meetings" / "revize_status.json"
    status_file.parent.mkdir(parents=True)
    status_file.write_text(json.dumps({
        "details_read": ["not", "a table"], "details": {"705": {"agendas": "x"}}, "pages": {"City Council": 3},
        "rows_skipped": 7, "boards_found": "x", "index_pages": [1], "failed_files": "x"}))
    status = pages_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert status["meetings_created"] == 6
    assert "details_read: a list, not a table; read as empty" in status["errors"]
    assert any(e.startswith("details: an entry for 705") for e in status["errors"])
    assert any(e.startswith("pages: an entry for City Council") for e in status["errors"])


def test_a_calendars_status_of_the_wrong_kind_is_read_as_none_not_a_crash(config, tmp_path):
    status_file = tmp_path / "meetings" / "revize_calendar_status.json"
    status_file.parent.mkdir(parents=True)
    status_file.write_text(json.dumps({"calendar_events": ["official meetings"], "calendar_events_before": {"x": "y"},
                                       "meetings_listed": "many", "unrecognized": 5, "repeating": {"a": 1}}))
    status = calendar_fetch.run(config, fall_river_site(), tmp_path, now=NOW)
    assert status["meetings_created"] and "calendar_events: a list, not a table; read as empty" in status["errors"]


def test_retries_of_what_was_given_up_pause_when_the_site_is_down(config, tmp_path):
    # Ten files given up a week ago come round again on a day the site times out: three are asked for, not ten.
    week_ago = "2026-12-06"
    files = [f"{FALL_RIVER}/City Council Agendas/old-{n}.pdf?t=1" for n in range(10)]
    tries = revize.Tries({u: {"tries": revize.TRIES, "last": week_ago, "gone": False, "seen": week_ago} for u in files},
                         "2026-12-13")

    class Down:
        request_count = 0

        def get(self, url):
            self.request_count += 1
            raise FetchError(f"{url}: timed out", None, "timeout")
    saver = revize.Saver(Down(), None, "revize", NOW.isoformat(), 60, tries)
    errors = []
    for n, url in enumerate(files):
        meeting = {"date": "2026-12-01", "status": "scheduled"}
        assert saver.save(meeting, "agendas", [{"url": url, "text": "Agenda"}], str(n), errors) in ("failed", "given up")
    assert saver.client.request_count == revize.FAILURES_IN_A_ROW and tries.paused
    # Asked again on the next run, and the run itself wasn't stopped: retries say nothing new of the site.
    assert tries.again_on(files[-1]) == "2026-12-14" and not tries.again_on(files[0]) is None


@pytest.mark.parametrize("name, board", [
    ("City Council, Finance Committee", "Finance Committee"), ("City Council - Finance Committee", "Finance Committee"),
    ("City Council and Finance Committee", "City Council"), ("City Council / Finance Committee", "City Council"),
    ("Joint Meeting: City Council, Finance Committee", "City Council"),
    ("City Council - School Committee", "City Council"), ("City Council, School Committee", "City Council")])
def test_a_committee_named_after_its_parent_is_the_committees_where_its_a_board_of_its_own(name, board):
    boards = ["City Council", "Finance Committee", "School Committee"]
    assert revize.board_for(name, {"bodies": {}}, None, boards) == board


@pytest.mark.parametrize("label, heading, subheader, town, name", [
    # Quincy's council list: linked as "City Council", headed "Quincy City Council".
    ("City Council", "Quincy City Council", "Agendas and Minutes", "Quincy", "City Council"),
    ("", "Quincy City Council", "Agendas and Minutes", "Quincy", "City Council"),
    ("", "City of Quincy City Council Agendas &amp; Minutes", "", "Quincy", "City Council"),
    # A site's list of every board names no body.
    ("", "Agendas and Minutes", "Agendas and Minutes", "Quincy", None),
    ("Boards &amp; Commissions", "Boards &amp; Commissions", "", "Quincy", None),
    ("Planning Department", "Planning Department", "", "Quincy", None),
])
def test_a_lists_body_from_its_label_or_heading(label, heading, subheader, town, name):
    assert revize.list_name(board_page(heading, subheader), label, town) == name


@pytest.mark.parametrize("name, body, named", [
    ("Finance Committee", "City Council", "City Council Finance Committee"),
    ("Joint Convention", "City Council", "City Council Joint Convention"),
    ("City Council", "City Council", "City Council"),
    ("City Council Rules Committee", "City Council", "City Council Rules Committee"),
    ("Special Permit Granting Authority", "City Council", "Special Permit Granting Authority"),
    ("Planning Board", "City Council", "Planning Board"),
    ("Finance Committee", None, "Finance Committee"),
])
def test_a_board_on_a_bodys_own_list_is_that_bodys(name, body, named):
    assert revize.on_list(name, body) == named


def test_a_list_named_for_a_body_that_doesnt_link_its_page_names_none_of_its_boards():
    """A list headed "Council Committees", or one named for a body that lists other bodies' pages but not its own: its
    boards keep their own names."""
    site = lists_site({f"{QUINCY}/government/council/council_agendas___minutes/index.php": list_page(
        [], menu=[("government/council/council_agendas___minutes/finance_committee.php", "Finance Committee")])})
    index = f"{QUINCY}/government/agendas___minutes/index.php"
    found = revize.find_boards(lambda url, listed: site.get(url), [index], QUINCY, {}, "2026-12-13", 50, "Quincy")
    assert found["boards"][f"{QUINCY}/government/council/council_agendas___minutes/finance_committee.php"] == \
        "Finance Committee"


def test_a_board_found_before_lists_were_named_takes_its_lists_name():
    """A status kept before boards were named by their lists: the board's entry has no list, and takes the one it's on
    the next time the list is read, its own name kept."""
    site = lists_site()
    index = f"{QUINCY}/government/agendas___minutes/index.php"
    committee = f"{QUINCY}/government/council/council_agendas___minutes/finance_committee.php"
    known = {committee: {"kind": "board", "name": "Finance Committee", "label": "Finance Committee",
                         "checked": "2026-12-13", "seen": "2026-12-13"},
             f"{QUINCY}/government/council/council_agendas___minutes/index.php": {
                 "kind": "index", "name": None, "label": "City Council", "checked": "2026-12-13", "seen": "2026-12-13"}}
    known = revize.known_pages(known, notes := [])
    found = revize.find_boards(lambda url, listed: site.get(url), [index], QUINCY, known, "2026-12-14", 50, "Quincy")
    assert found["boards"][committee] == "City Council Finance Committee" and not notes
    assert (known[committee]["name"], known[committee]["list"]) == ("Finance Committee", "City Council")
    # Kept as found: the list's name read again doesn't change it.
    assert revize.known_pages(known, [])[committee]["list"] == "City Council"
    assert revize.known_pages({committee: {**known[committee], "list": 3}}, notes) == {} and notes
