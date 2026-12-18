"""Meetings, agendas and minutes from a CivicPlus Agenda Center (Malden's, saved)."""

import copy
import json
import re
from datetime import date, datetime, timedelta

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import agendacenter, data_format, fetch_meetings, fetch_minutes, files, identity
from pipeline.http import BrowserCheck, FetchError, RateLimited, Refused
from pipeline.meeting_store import load_store

BASE = "https://www.cityofmalden.org"
PAGE = (FIXTURES / "agendacenter_search.html").read_text(encoding="utf-8")
NOW = datetime(2026, 9, 20, 7, 0, tzinfo=TZ)
COMMITTEES = {"City Council": {
    "Finance Committee": "City Council Finance Committee",
    "License Committee": "City Council License Committee",
    "Rules and Ordinance Committee": "City Council Rules and Ordinance Committee",
}}
ALIASES = {"Transportation Commission (formerly Traffic Commission)": "Transportation Commission"}


SEARCH_DATES = re.compile(r"startDate=(\d\d)/(\d\d)/(\d{4})&endDate=(\d\d)/(\d\d)/(\d{4})")
ROW_DATE = re.compile(r'<tr id="row[^"]*" class="catAgendaRow">.*?<a id="(\d\d)(\d\d)(\d{4})-\d+".*?</tr>', re.S)


def within(page: str, url: str) -> str:
    """The page with only the rows of meetings in the search's dates, as the Agenda Center lists them."""
    m, d, y, m2, d2, y2 = SEARCH_DATES.search(url).groups()
    start, end = f"{y}{m}{d}", f"{y2}{m2}{d2}"
    return ROW_DATE.sub(lambda r: r.group(0) if start <= r.group(3) + r.group(1) + r.group(2) <= end else "", page)


class FakeAgendaCenter:
    """Serves the saved search page, with the rows of the search's dates, and a distinct PDF for every
    agenda or minutes link."""

    def __init__(self, page: str = PAGE):
        self.page = page
        self.pdf = (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        if "/AgendaCenter/Search/" in url:
            return FakeResponse(within(self.page, url).encode())
        if "/AgendaCenter/ViewFile/" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def malden(config):
    town = copy.deepcopy(config)
    town.pop("archive", None)
    town["meetings"] = {"aliases": ALIASES, "agenda_center": {
        "base_url": BASE, "since": "2026-08-01", "committees": COMMITTEES}}
    return town


def rows():
    return agendacenter.parse_listing(PAGE, BASE)


def test_search_url_covers_the_dates():
    url = agendacenter.search_url(BASE, datetime(2026, 8, 1).date(), datetime(2026, 11, 19).date())
    assert url == f"{BASE}/AgendaCenter/Search/?term=&CIDs=all&startDate=08/01/2026&endDate=11/19/2026&dateRange=&dateSelector="


def listing(*rows: tuple[str, str, str, str]) -> str:
    """A made-up search page: (category, number, meeting date as mmddyyyy, title) for each row, each
    category's rows under its heading, in the order given."""
    out, heads = [], {}
    for category, number, day, title in rows:
        heads.setdefault(category, []).append(
            f'<tr id="row{number}" class="catAgendaRow"><td><a id="{day}-{number}" '
            f'href="/AgendaCenter/ViewFile/Agenda/_{day}-{number}">{title}</a></td></tr>')
    for i, (category, trs) in enumerate(heads.items()):
        out.append(f'<h2 tabindex="0" role="button" aria-controls="category-panel-{i + 1}">{category}</h2>'
                   f'<table>{"".join(trs)}</table>')
    return "".join(out)


class MonthlyAgendaCenter(FakeAgendaCenter):
    """Serves a page for each search's dates (start, end), as given, an empty page for any other search,
    and a distinct PDF for every agenda or minutes link."""

    def __init__(self, pages: dict):
        super().__init__()
        self.pages = {agendacenter.search_url(BASE, *dates): page for dates, page in pages.items()}

    def get(self, url):
        if "/AgendaCenter/Search/" in url:
            self.urls.append(url)
            return FakeResponse(self.pages.get(url, "").encode())
        return super().get(url)


def test_months_cut_a_range_at_each_months_end():
    assert agendacenter.months(date(2026, 1, 15), date(2026, 3, 2)) == [
        (date(2026, 1, 15), date(2026, 1, 31)), (date(2026, 2, 1), date(2026, 2, 28)),
        (date(2026, 3, 1), date(2026, 3, 2))]
    assert agendacenter.months(date(2026, 12, 10), date(2027, 1, 1)) == [
        (date(2026, 12, 10), date(2026, 12, 31)), (date(2027, 1, 1), date(2027, 1, 1))]
    assert agendacenter.months(date(2026, 5, 3), date(2026, 5, 3)) == [(date(2026, 5, 3), date(2026, 5, 3))]
    assert agendacenter.months(date(2026, 5, 3), date(2026, 5, 2)) == []


def test_a_long_range_is_searched_a_month_at_a_time():
    """A search over a long range leaves rows out (Salem's, Lawrence's), so each month is a search of its own,
    and the rows are every month's."""
    client = MonthlyAgendaCenter({
        (date(2026, 1, 20), date(2026, 1, 31)): listing(("City Council", "101", "01222026", "Agenda")),
        (date(2026, 2, 1), date(2026, 2, 28)): listing(("City Council", "102", "02122026", "Agenda"),
                                                       ("Planning Board", "103", "02192026", "Agenda")),
        (date(2026, 3, 1), date(2026, 3, 31)): "",
        (date(2026, 4, 1), date(2026, 4, 5)): listing(("City Council", "104", "04022026", "Agenda")),
    })
    rows = agendacenter.search(client, BASE, date(2026, 1, 20), date(2026, 4, 5))
    assert client.urls == list(client.pages)
    assert [(r["number"], r["category"], r["date"]) for r in rows] == [
        ("101", "City Council", "2026-01-22"), ("102", "City Council", "2026-02-12"),
        ("103", "Planning Board", "2026-02-19"), ("104", "City Council", "2026-04-02")]


def test_a_row_two_months_list_is_kept_once():
    """A row two months' searches list (a meeting on the first of a month, listed by the month before's
    search too) is one row, in the first search's place, as the search of its meeting's month lists it."""
    client = MonthlyAgendaCenter({
        (date(2026, 1, 1), date(2026, 1, 31)): listing(("City Council", "201", "01282026", "Agenda"),
                                                       ("City Council", "202", "02012026", "Agenda")),
        (date(2026, 2, 1), date(2026, 2, 28)): listing(("City Council", "202", "02012026", "Agenda (revised)"),
                                                       ("Board of Health", "203", "02092026", "Agenda"),
                                                       ("Board of Health", "204", "03022026", "Agenda")),
        (date(2026, 3, 1), date(2026, 3, 31)): listing(("Board of Health", "204", "03022026", "Agenda (revised)"),
                                                       ("Board of Health", "203", "02092026", "Agenda (later)")),
    })
    rows = agendacenter.search(client, BASE, date(2026, 1, 1), date(2026, 3, 31))
    assert [(r["number"], r["title"]) for r in rows] == [
        ("201", "Agenda"), ("202", "Agenda (revised)"), ("203", "Agenda"), ("204", "Agenda (revised)")]


def test_a_range_in_one_month_is_one_search():
    client = MonthlyAgendaCenter({(date(2026, 9, 3), date(2026, 9, 28)): PAGE})
    assert agendacenter.search(client, BASE, date(2026, 9, 3), date(2026, 9, 28)) == rows()
    assert client.urls == [agendacenter.search_url(BASE, date(2026, 9, 3), date(2026, 9, 28))]


def test_the_meetings_every_months_search_lists_are_recorded(malden, tmp_path):
    """fetch_meetings reads its window (since to days_ahead) a month a search, and records the meetings
    of every month, each once."""
    malden["meetings"]["agenda_center"].update(since="2026-07-15", days_ahead=20)
    client = MonthlyAgendaCenter({
        (date(2026, 7, 15), date(2026, 7, 31)): listing(("City Council", "301", "07282026", "Agenda")),
        (date(2026, 8, 1), date(2026, 8, 31)): listing(("City Council", "302", "08112026", "Agenda"),
                                                       ("City Council", "303", "09012026", "Agenda")),
        (date(2026, 9, 1), date(2026, 9, 30)): listing(("City Council", "303", "09012026", "Agenda"),
                                                       ("Planning Board", "304", "09082026", "Agenda")),
        (date(2026, 10, 1), date(2026, 10, 10)): listing(("City Council", "305", "10062026", "Agenda")),
    })
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert not status["errors"]
    assert [u for u in client.urls if "/AgendaCenter/Search/" in u] == list(client.pages)
    assert sorted(m["id"] for m in load_store(tmp_path).values()) == [
        f"agendacenter-{n}" for n in ("301", "302", "303", "304", "305")]


def test_listing_rows():
    found = rows()
    assert len(found) == 15
    assert {r["category"] for r in found} == {"Board of Appeal", "City Council", "Commission on Climate Action and Sustainability",
                                              "Transportation Commission (formerly Traffic Commission)"}
    finance = next(r for r in found if r["number"] == "4453")
    assert finance == {"category": "City Council", "category_id": "37", "number": "4453", "date": "2026-09-29",
                       "posted_at": "2026-09-24T12:17", "title": "Finance Committee Agenda",
                       "agenda_url": f"{BASE}/AgendaCenter/ViewFile/Agenda/_09292026-4453", "minutes_url": None,
                       "packet_url": None, "media": []}
    with_minutes = [r for r in found if r["minutes_url"]]
    assert [r["number"] for r in with_minutes] == ["4400", "4378", "4410"]
    assert with_minutes[0]["minutes_url"] == f"{BASE}/AgendaCenter/ViewFile/Minutes/_09162026-4400"


def test_committees_and_board_names():
    events = {r["number"]: agendacenter.to_event(r, ALIASES, COMMITTEES) for r in rows()}
    assert events["4453"]["body"] == "City Council Finance Committee"
    assert events["4453"]["title"] == "City Council Finance Committee Meeting"
    assert events["4441"]["body"] == "City Council"            # "City Council Agenda - September 22, 2026"
    assert events["4429"]["body"] == "City Council License Committee"
    traffic = next(e for e in events.values() if e["body"] == "Transportation Commission")
    assert traffic["title"] == "Transportation Commission Meeting"
    assert events["4453"]["posted_title"] == "Finance Committee Agenda"


@pytest.mark.parametrize("category, board", [
    # Beverly's Agenda Center categories.
    ("Health, Board of", "Board of Health"),
    ("Appeals, Zoning Board of", "Zoning Board of Appeals"),
    ("Aging, Council on", "Council on Aging"),
    ("Registrars of Voters, Board of", "Board of Registrars of Voters"),
    ("Trust Funds, Commissioners of", "Commissioners of Trust Funds"),
    ("Disabilities, Commission on", "Commission on Disabilities"),
    # Not written last-name-first: kept as they are.
    ("Water Supply Board, Salem and Beverly", "Water Supply Board, Salem and Beverly"),
    ("Planning Board", "Planning Board"),
    ("Parks & Recreation Commission", "Parks & Recreation Commission"),
])
def test_categories_written_last_name_first_are_turned_round(category, board):
    row = {"category": category, "title": f"{category} Meeting Agenda"}
    assert agendacenter.body_for(row, {}, {}) == board


def test_an_alias_comes_before_turning_a_name_round():
    row = {"category": "Health, Board of", "title": "Agenda"}
    assert agendacenter.body_for(row, {"Health, Board of": "Beverly Board of Health"}, {}) == "Beverly Board of Health"


# A category for one of Town Meeting's sessions is Town Meeting's, as the calendar's listing of it is
# (civicplus.town_meeting). Sutton's Agenda Center files "Spring Town Meeting Warrant" under "Town Meeting".
@pytest.mark.parametrize("category, title", [
    ("Town Meeting", "Spring Town Meeting Warrant"),
    ("Special Town Meeting", "Warrant"),
    ("Annual Town Meeting", "Annual Town Meeting Warrant"),
])
def test_a_category_for_a_town_meeting_session_is_town_meetings(category, title):
    assert agendacenter.body_for({"category": category, "title": title}, {}, {}) == "Town Meeting"
    # Its title doesn't say "Meeting" twice.
    assert agendacenter.to_event(row_of(category, title))["title"] == "Town Meeting"


def subcommittee_row(category, title):
    return {"category": category, "title": title, "number": "2943", "date": "2026-10-13", "posted_at": None,
            "agenda_url": "https://example.gov/AgendaCenter/ViewFile/Agenda/_10132026-2943", "minutes_url": None}


# An Agenda Center files a board's subcommittees under the board: Beverly's and Bangor's.
@pytest.mark.parametrize("category, title, body, of", [
    ("Airport Commission", "Beverly Regional Airport Subcommittee on Mission Meeting Agenda (PDF)",
     "Airport Commission Subcommittee", "Airport Commission"),
    ("Commission on Cultural Development", "Commission on Cultural Development Sub-Committee Meeting Agenda (PDF)",
     "Commission on Cultural Development Subcommittee", "Commission on Cultural Development"),
    # The board's own meeting, and a category that's a subcommittee already, stay as they are.
    ("Airport Commission", "Beverly Regional Airport Commission Meeting Agenda (PDF)", "Airport Commission", None),
    ("Finance Subcommittee", "Finance Subcommittee Meeting", "Finance Subcommittee", None),
])
def test_a_subcommittees_row_is_the_boards_subcommittee(category, title, body, of):
    event = agendacenter.to_event(subcommittee_row(category, title))
    assert (event["body"], event["subcommittee_of"]) == (body, of)


def test_a_committee_the_town_lists_comes_before_the_subcommittee_rule():
    committees = {"Conservation Commission": {"Rapid Response Subcommittee": "Conservation Commission Rapid Response Subcommittee"}}
    row = subcommittee_row("Conservation Commission", "Conservation Commission: Rapid Response Subcommittee Meeting (PDF)")
    event = agendacenter.to_event(row, {}, committees)
    assert (event["body"], event["subcommittee_of"]) == ("Conservation Commission Rapid Response Subcommittee", None)


def row_of(category, title, number="2978", day="2026-11-09"):
    return {**subcommittee_row(category, title), "number": number, "date": day}


# A committee of the category's board named in a row's title, as a board the town's calendar lists that day:
# November 9, 2026, each also on its city's calendar under the committee's name.
@pytest.mark.parametrize("town, title, known, body", [
    ("Beverly", "City Council Budget Analyst Screening Committee Meeting Agenda (PDF)",
     ["City Council", "City Council Budget Analyst Screening Committee"], "City Council Budget Analyst Screening Committee"),
    ("Salem", "Salem City Council Committee of the Whole",
     ["City Council", "Salem City Council Committee of the Whole"], "Salem City Council Committee of the Whole"),
    ("Methuen", "City Council Workshop Agenda, 6pm", ["City Council", "City Council Workshop"], "City Council Workshop"),
    # A title naming no board stays the category's board's (Salem's Board of Registrars, posting under City Council).
    ("Salem", "For the purpose of counting Federal Write-In Absentee Ballots (FWAB) and ballots mailed by voters from "
              "outside the U.S., postmarked on or before November 3, 2026, and received by 5:00 P.M. on Nov. 13, 2026. "
              "(This meeting will be held only if necessary.)",
     ["City Council", "Salem City Council Committee of the Whole", "Board of Registrars"], "City Council"),
    # Another board named in the title isn't the category's board's committee: a joint meeting stays the council's.
    ("Fitchburg", "Joint Convention City Council and School Committee January 20, 2026",
     ["City Council", "School Committee"], "City Council"),
    ("South Burlington", "City Council Meeting - Joint with Planning Commission", ["City Council", "Planning Commission"],
     "City Council"),
    # Names compared as boards are: the town's name, "Sub Committee", plurals.
    ("Salem", "City Council Committee of the Whole Agenda", ["City Council", "Salem City Council Committee of the Whole"],
     "Salem City Council Committee of the Whole"),
    ("Lowell", "City Council Sub Committee on Ordinances", ["City Council Subcommittee on Ordinances"],
     "City Council Subcommittee on Ordinances"),
    # A committee named beside a longer name of another board is still found.
    ("Methuen", "City Council Workshop on Conservation Commission Appointments",
     ["City Council", "City Council Workshop", "Conservation Commission"], "City Council Workshop"),
    # Nor is a name that adds only words naming no board of their own to the category's board's.
    ("Salem", "Salem City Council Special Meeting", ["City Council", "City Council Special"], "City Council"),
    ("Malden", "Mystic Valley Regional Charter School Board of Trustees Meeting",
     ["Mystic Valley Regional Charter School Board"], None),
])
def test_a_committee_the_town_knows_named_in_a_title(town, title, known, body):
    category = "Mystic Valley Regional Charter School" if town == "Malden" else "City Council"
    event = agendacenter.to_event(row_of(category, title), {}, {}, known, town)
    assert event["body"] == (body or category)
    # Without the day's listings, the category's board's (or its subcommittee's, by the subcommittee rule).
    assert agendacenter.to_event(row_of(category, title))["body"] in (category, f"{category} Subcommittee")


def test_a_known_committee_doesnt_take_a_subcommittees_row():
    """A row naming a subcommittee is still its board's subcommittee, not a committee it names without one;
    a subcommittee the town knows takes it."""
    row = row_of("City Council", "City Council Workshop Subcommittee Agenda")
    event = agendacenter.to_event(row, {}, {}, ["City Council Workshop"], "Methuen")
    assert (event["body"], event["subcommittee_of"]) == ("City Council Subcommittee", "City Council")
    known = ["City Council Workshop", "City Council Workshop Subcommittee"]
    event = agendacenter.to_event(row, {}, {}, known, "Methuen")
    assert (event["body"], event["subcommittee_of"]) == ("City Council Workshop Subcommittee", None)


def test_the_status_counts_the_rows_filed_under_a_committee_their_title_names(malden, tmp_path):
    """The run's status gives how many rows the day's other listings filed under a committee, and names
    them, so a wrong filing shows in the status; a row filed by the town's committees isn't one."""
    page = PAGE.replace("City Council Agenda - September 22, 2026", "City Council Workshop Agenda, 6pm")
    (tmp_path / "meetings").mkdir()
    files.save_json(tmp_path / "meetings" / "meetings.json", {"2121": {
        "id": "2121", "date": "2026-09-22", "body": "City Council Workshop", "title": "City Council Workshop",
        "start_time": "18:00", "first_seen": "2026-09-01T07:00:00-04:00", "slug": "2026-09-22-city-council-workshop",
        "status": "scheduled", "listed": True}})
    status = fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=NOW)
    assert status["calendars"]["Agenda Center"]["filed_by_title"] == {
        "count": 1, "rows": ["agendacenter-4441 (2026-09-22): City Council -> City Council Workshop"]}
    # None, in a town whose rows are all filed by category: counted as none, not left out.
    status = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path / "other", now=NOW)
    assert status["calendars"]["Agenda Center"]["filed_by_title"] == {"count": 0, "rows": []}


def test_only_a_committee_another_source_lists_that_day_takes_a_row(malden, tmp_path):
    """A committee another source listed on another day ("Leach Library Trustees Non-Public", one evening on the
    calendar) doesn't take the board's rows of other days: they stay the category's board's."""
    page = PAGE.replace("City Council Agenda - September 22, 2026", "City Council Workshop Agenda, 6pm")
    (tmp_path / "meetings").mkdir()
    files.save_json(tmp_path / "meetings" / "meetings.json", {"2121": {
        "id": "2121", "date": "2026-09-23", "body": "City Council Workshop", "title": "City Council Workshop",
        "start_time": "18:00", "first_seen": "2026-09-01T07:00:00-04:00", "slug": "2026-09-23-city-council-workshop",
        "status": "scheduled", "listed": True}})
    fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=NOW)
    assert load_store(tmp_path)["agendacenter-4441"]["body"] == "City Council"


def test_a_committee_the_town_lists_comes_before_one_it_knows():
    committees = {"City Council": {"Preliminary Screening": "City Council Budget/Management Analyst Screening Committee"}}
    row = row_of("City Council", "City Council Budget Analyst Preliminary Screening Committee Meeting Agenda (PDF)")
    event = agendacenter.to_event(row, {}, committees, ["City Council Budget Analyst Screening Committee"], "Beverly")
    assert event["body"] == "City Council Budget/Management Analyst Screening Committee"


def test_a_row_filed_under_its_category_joins_the_calendars_committee_meeting_on_the_next_run(malden, tmp_path):
    """Methuen's November 9 workshop: its Agenda Center row was filed under City Council, beside the calendar's
    listing of the City Council Workshop, so the meeting had two pages. The next run files the row under the
    workshop, the two are one meeting, and the row's page leads to the calendar's."""
    page = PAGE.replace("City Council Agenda - September 22, 2026", "City Council Workshop Agenda, 6pm")
    fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=NOW)
    store = load_store(tmp_path)
    row = store["agendacenter-4441"]
    assert row["body"] == "City Council"
    # As recorded before: the calendar's listing, recorded the same run, a meeting of its own.
    store["2121"] = {"id": "2121", "date": "2026-09-22", "body": "City Council Workshop", "title": "City Council Workshop",
                     "start_time": "18:00", "first_seen": row["first_seen"], "slug": "2026-09-22-city-council-workshop",
                     "status": "scheduled", "listed": True}
    files.save_json(tmp_path / "meetings" / "meetings.json", store)
    (tmp_path / "meetings" / "identities.json").unlink()
    identity.update(tmp_path, store, "Gloucester", previous={})
    ours = {"2121", "agendacenter-4441"}
    pages = {m["id"]: [r["id"] for r in m["records"]] for m in identity.meetings(store, identity.load(tmp_path))
             if ours & {r["id"] for r in m["records"]}}
    assert pages == {"2026-09-22-city-council": ["agendacenter-4441"], "2026-09-22-city-council-workshop": ["2121"]}

    fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=NOW.replace(day=21))
    store = load_store(tmp_path)
    assert store["agendacenter-4441"]["body"] == "City Council Workshop"
    meetings = [m for m in identity.meetings(store, identity.load(tmp_path)) if ours & {r["id"] for r in m["records"]}]
    assert [(m["id"], [r["id"] for r in m["records"]], m["addresses"]) for m in meetings] == [
        ("2026-09-22-city-council-workshop", ["2121", "agendacenter-4441"], ["2026-09-22-city-council"])]


def test_an_agenda_made_in_the_builder_is_read_as_its_pdf():
    """An agenda written in the Agenda Center's builder (Lowell's council, Beverly's Council on
    Aging) is linked as a web page, "?html=true"; the same address without it is the PDF."""
    builder = PAGE.replace('href="/AgendaCenter/ViewFile/Agenda/_09292026-4453" target',
                           'href="/AgendaCenter/ViewFile/Agenda/_09292026-4453?html=true" target', 1)
    assert builder != PAGE
    found = agendacenter.parse_listing(builder, BASE)
    assert len(found) == 15
    finance = next(r for r in found if r["number"] == "4453")
    assert finance["agenda_url"] == f"{BASE}/AgendaCenter/ViewFile/Agenda/_09292026-4453"
    assert finance["title"] == "Finance Committee Agenda"


def test_cancelled_meeting():
    cancelled = agendacenter.to_event(next(r for r in rows() if r["number"] == "4392"))
    assert cancelled["status"] == "cancelled" and cancelled["body"] == "Commission on Climate Action and Sustainability"


def test_revised_agenda_gets_a_new_id():
    row = next(r for r in rows() if r["number"] == "4453")
    first = agendacenter.to_event(row)
    revised = agendacenter.to_event({**row, "posted_at": "2026-09-25T09:00"})
    assert first["id"] == revised["id"] == "agendacenter-4453"
    assert first["agenda_id"] == "4453-202609241217" and revised["agenda_id"] == "4453-202609250900"


def test_fetch_meetings_records_every_board_and_saves_upcoming_agendas(malden, tmp_path):
    client = FakeAgendaCenter()
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert status["new_meetings"] == 15 and not status["errors"]
    searches = [u for u in client.urls if "/AgendaCenter/Search/" in u]
    assert searches == [agendacenter.search_url(BASE, date(2026, 8, 1), date(2026, 8, 31)),
                        agendacenter.search_url(BASE, date(2026, 9, 1), date(2026, 9, 30)),
                        agendacenter.search_url(BASE, date(2026, 10, 1), date(2026, 10, 31)),
                        agendacenter.search_url(BASE, date(2026, 11, 1), date(2026, 11, 19))]
    store = load_store(tmp_path)
    for m in store.values():
        assert bool(m.get("agendas")) == (m["date"] >= "2026-09-20"), m["id"]
    finance = store["agendacenter-4453"]
    assert finance["agendas"][0]["id"] == "4453-202609241217"
    assert finance["slug"] == "2026-09-29-city-council-finance-committee"
    assert (tmp_path / "meetings" / "agendas" / "4453-202609241217.pdf").exists()


def test_later_runs_reread_from_the_start_and_record_revised_agendas(malden, tmp_path):
    malden["meetings"]["agenda_center"]["since"] = "2026-06-01"
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    revised = PAGE.replace("Sep</abbr> 24, 2026 12:17 PM", "Sep</abbr> 25, 2026 9:00 AM")
    client = FakeAgendaCenter(revised)
    fetch_meetings.run(malden, client, tmp_path, now=NOW.replace(day=21))
    assert "startDate=06/01/2026" in client.urls[0]
    finance = load_store(tmp_path)["agendacenter-4453"]
    assert [a["id"] for a in finance["agendas"]] == ["4453-202609241217", "4453-202609250900"]
    assert finance["history"][-1]["field"] == "agenda"


def first_search(client) -> str:
    """The first day a run's searches start from, as mm/dd/yyyy."""
    return SEARCH_DATES.search(next(u for u in client.urls if "/AgendaCenter/Search/" in u)).group(0)[10:20]


def whole_read_day(config, on_or_before: datetime) -> datetime:
    """The town's day for reading its whole listing, on or in the six days before on_or_before."""
    day = fetch_meetings.full_read_day(config["slug"], on_or_before.date())
    return on_or_before.replace(year=day.year, month=day.month, day=day.day)


def test_between_whole_reads_only_the_recent_months_are_read(malden, tmp_path):
    """The town's day of the week reads the listing from since; the other days only from the first of the month
    RECENT_MONTHS before the whole read's (June, for September), about half the searches. The status counts the whole
    listing either way."""
    malden["meetings"]["agenda_center"]["since"] = "2026-03-01"
    day = whole_read_day(malden, NOW.replace(day=23))  # and the next one in September too
    whole = FakeAgendaCenter()
    status = fetch_meetings.run(malden, whole, tmp_path, now=day)
    assert first_search(whole) == "03/01/2026"
    kept = status["calendars"]["Agenda Center"]
    assert (kept["listed"], kept["recent"], kept["full_read"]) == (15, 15, day.date().isoformat())
    assert kept["older"] == {"since": "2026-03-01", "before": "2026-06-01", "listed": 0,
                             "filed_by_title": {"count": 0, "rows": []}}

    for later in (day + timedelta(days=1), day + timedelta(days=6), (day + timedelta(days=7)).replace(hour=9)):
        recent = FakeAgendaCenter()
        status = fetch_meetings.run(malden, recent, tmp_path, now=later)
        assert first_search(recent) == "06/01/2026" and not status["failed_calendars"]
        assert len([u for u in recent.urls if "/AgendaCenter/Search/" in u]) < len(
            [u for u in whole.urls if "/AgendaCenter/Search/" in u])
        assert status["calendars"]["Agenda Center"]["listed"] == 15
        assert status["calendars"]["Agenda Center"]["older"] == kept["older"]
        if later.day == (day + timedelta(days=6)).day:
            # The next week's day: its first run reads the whole listing again (the run at 9 the same day doesn't).
            again = FakeAgendaCenter()
            fetch_meetings.run(malden, again, tmp_path, now=day + timedelta(days=7))
            assert first_search(again) == "03/01/2026"


def test_a_missed_whole_read_is_made_on_the_next_run(malden, tmp_path):
    malden["meetings"]["agenda_center"]["since"] = "2026-03-01"
    day = whole_read_day(malden, NOW.replace(day=26))
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=day)
    client = FakeAgendaCenter()
    fetch_meetings.run(malden, client, tmp_path, now=day + timedelta(days=8))
    assert first_search(client) == "03/01/2026"


def test_a_changed_since_reads_the_whole_listing(malden, tmp_path):
    malden["meetings"]["agenda_center"]["since"] = "2026-03-01"
    day = whole_read_day(malden, NOW.replace(day=26))
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=day)
    malden["meetings"]["agenda_center"]["since"] = "2026-02-01"
    client = FakeAgendaCenter()
    fetch_meetings.run(malden, client, tmp_path, now=day + timedelta(days=1))
    assert first_search(client) == "02/01/2026"


def test_whole_read_days_are_spread_over_the_week():
    """Each town keeps one day of the week, from its slug; a network's towns fall on every day of it."""
    start = date(2026, 12, 14)
    for slug in ("gloucester", "malden", "beverly"):
        days = {fetch_meetings.full_read_day(slug, start + timedelta(days=i)) for i in range(7, 14)}
        assert len({d.weekday() for d in days}) == 1
        assert all(d <= start + timedelta(days=i) < d + timedelta(days=7)
                   for i in range(7, 14) for d in [fetch_meetings.full_read_day(slug, start + timedelta(days=i))])
    assert len({fetch_meetings.full_read_day(f"town-{i}", start).weekday() for i in range(100)}) == 7


def test_a_recent_read_that_lists_none_counts_as_failed(malden, tmp_path):
    """Judged by what the recent months listed last time: none after some is broken, and keeps the status."""
    day = whole_read_day(malden, NOW.replace(day=26))
    first = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=day)
    status = fetch_meetings.run(malden, FakeAgendaCenter(""), tmp_path, now=day + timedelta(days=1))
    assert status["failed_calendars"] == ["Agenda Center"]
    assert "lists no meetings, after 15 last time" in status["errors"][0]
    assert status["calendars"]["Agenda Center"] == first["calendars"]["Agenda Center"]


def test_a_town_with_no_recent_meetings_isnt_failed_between_whole_reads(malden, tmp_path):
    """A town whose Agenda Center lists nothing in the recent months (its rows all before them) lists none on the
    days between its whole reads without being taken as broken; the whole listing is still counted."""
    day = whole_read_day(malden, datetime(2027, 6, 20, 7, 0, tzinfo=TZ))
    malden["meetings"]["agenda_center"]["days_ahead"] = 0
    first = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=day)
    assert first["calendars"]["Agenda Center"]["recent"] == 0
    status = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=day + timedelta(days=1))
    assert not status["failed_calendars"] and status["calendars"]["Agenda Center"]["listed"] == 15
    # Its whole read listing none is still broken.
    status = fetch_meetings.run(malden, FakeAgendaCenter(""), tmp_path, now=day + timedelta(days=7))
    assert status["failed_calendars"] == ["Agenda Center"]


def test_rows_filed_by_title_are_counted_over_the_whole_listing(malden, tmp_path):
    """The count of rows filed under a committee their title names is of the whole listing on every run, so the
    days between whole reads don't drop the older rows from it (the daily alert watches it for jumps)."""
    page = PAGE.replace("City Council Agenda - September 22, 2026", "City Council Workshop Agenda, 6pm")
    (tmp_path / "meetings").mkdir()
    files.save_json(tmp_path / "meetings" / "meetings.json", {"2121": {
        "id": "2121", "date": "2026-09-22", "body": "City Council Workshop", "title": "City Council Workshop",
        "start_time": "18:00", "first_seen": "2026-09-01T07:00:00-04:00", "slug": "2026-09-22-city-council-workshop",
        "status": "scheduled", "listed": True}})
    # In January the recent months start October 1: September's rows are older.
    day = whole_read_day(malden, datetime(2027, 1, 10, 7, 0, tzinfo=TZ))
    row = "agendacenter-4441 (2026-09-22): City Council -> City Council Workshop"
    for later in (day, day + timedelta(days=1)):
        status = fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=later)
        assert status["calendars"]["Agenda Center"]["filed_by_title"] == {"count": 1, "rows": [row]}
        assert status["calendars"]["Agenda Center"]["listed"] == 15
    assert status["calendars"]["Agenda Center"]["older"]["before"] == "2026-10-01"


def test_minutes_posted_months_late_are_found(malden, tmp_path):
    """Minutes a board posts long after its meeting are linked on a later run, and downloaded."""
    malden["meetings"]["agenda_center"]["since"] = "2026-06-01"
    unposted = PAGE.replace("/AgendaCenter/ViewFile/Minutes/_08192026", "/AgendaCenter/ViewFile/Nothing/_08192026")
    fetch_meetings.run(malden, FakeAgendaCenter(unposted), tmp_path, now=NOW)
    late = next(m for m in load_store(tmp_path).values() if m["date"] == "2026-08-19" and m.get("source") == "agendacenter")
    assert not late.get("minutes_url")
    later = NOW.replace(month=12)
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=later)
    fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=later)
    assert load_store(tmp_path)[late["id"]]["minutes"]


def test_past_agendas_are_saved_only_where_the_town_asks(malden, tmp_path):
    """By default a past meeting's agenda isn't saved (only upcoming ones, while they're upcoming); with
    past_agendas, one with no minutes, saved or posted, is saved once, from PAST_LINK_DAYS ago on."""
    malden["meetings"]["agenda_center"]["since"] = "2026-06-01"
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    store = load_store(tmp_path)
    past = [m for m in store.values() if m["date"] < "2026-09-20"]
    assert past and not any(m.get("agendas") for m in past)

    malden["meetings"]["agenda_center"]["past_agendas"] = True
    client = FakeAgendaCenter()
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert not status["errors"]
    store = load_store(tmp_path)
    for m in store.values():
        if m["date"] >= "2026-09-20":
            continue
        wanted = not m.get("minutes_url") and m["date"] >= "2026-06-22"  # NOW less PAST_LINK_DAYS
        assert bool(m.get("agendas")) == wanted, m["id"]
        assert bool(m.get("agenda_link_checked")) == wanted, m["id"]
    saved = [m for m in store.values() if m["date"] < "2026-09-20" and m.get("agendas")]
    assert saved, "the fixture has past meetings without minutes"
    assert all(a["source_url"] == m["agenda_url"] for m in saved for a in m["agendas"])
    # Once: the next run doesn't ask for them again.
    again = FakeAgendaCenter()
    fetch_meetings.run(malden, again, tmp_path, now=NOW)
    assert not any(m["agenda_url"] in u for m in saved for u in again.urls)


def test_past_agendas_reach_back_past_link_days(malden, tmp_path):
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True)
    later = NOW.replace(month=12, day=10)  # PAST_LINK_DAYS back: 2026-09-11
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=later)
    saved = {m["date"] for m in load_store(tmp_path).values() if m["date"] < "2026-09-20" and m.get("agendas")}
    assert saved == {"2026-09-15"}, "the Climate Action meetings of 9/09, 8/25 and 8/12 are older"


def test_past_agendas_have_a_limit_of_their_own(malden, tmp_path):
    # Upcoming pages using up max_event_pages don't stop them; their own limit leaves the rest for later.
    malden["meetings"]["max_event_pages"] = 1
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True, max_past_agendas_per_run=2)
    status = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    saved = sorted(m["date"] for m in load_store(tmp_path).values() if m["date"] < "2026-09-20" and m.get("agendas"))
    assert saved == ["2026-09-15", "2026-09-15"], "the newest first"
    assert status["calendars"]["Agenda Center"]["past_waiting"] == 4
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    saved = [m for m in load_store(tmp_path).values() if m["date"] < "2026-09-20" and m.get("agendas")]
    assert len(saved) == 4


def test_a_past_agenda_that_isnt_a_pdf_is_tried_on_a_few_runs(malden, tmp_path):
    # An error page in its place can be the site's for now: asked for on PAST_AGENDA_TRIES runs, then left.
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True)

    class Pages(FakeAgendaCenter):
        def get(self, url):
            if "/AgendaCenter/ViewFile/Agenda/" in url:
                self.urls.append(url)
                return FakeResponse(b"<html>Not here</html>")
            return super().get(url)

    past, asked, errors = None, [], []
    for _ in range(fetch_meetings.PAST_AGENDA_TRIES + 1):
        client = Pages()
        errors.append(fetch_meetings.run(malden, client, tmp_path, now=NOW)["errors"])
        past = past or [m["agenda_url"] for m in load_store(tmp_path).values() if m["date"] < "2026-09-20"]
        asked.append(sum(1 for u in client.urls if any(url in u for url in past)))
    assert asked == [6] * fetch_meetings.PAST_AGENDA_TRIES + [0]
    assert sum(1 for e in errors[0] if "PDF" in e) >= 6 and not any(url in e for e in errors[-1] for url in past)


class FailingAgendas(FakeAgendaCenter):
    """Answers every agenda with the given HTTP status; the search as the Agenda Center does."""

    def __init__(self, status):
        super().__init__()
        self.status = status

    def get(self, url):
        if "/AgendaCenter/ViewFile/Agenda/" in url:
            self.urls.append(url)
            raise FetchError(f"HTTP {self.status} for {url}", status=self.status)
        return super().get(url)


@pytest.mark.parametrize("status, runs", [(403, 1), (500, fetch_meetings.PAST_AGENDA_TRIES)])
def test_a_past_agenda_that_fails_is_tried_on_a_few_runs(malden, tmp_path, status, runs):
    # A refusal of the file once; another failure on PAST_AGENDA_TRIES runs: the queue isn't held for 90 days.
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True)
    past = None
    asked = []
    for _ in range(fetch_meetings.PAST_AGENDA_TRIES + 1):
        client = FailingAgendas(status)
        fetch_meetings.run(malden, client, tmp_path, now=NOW)
        past = past or [m["agenda_url"] for m in load_store(tmp_path).values() if m["date"] < "2026-09-20"]
        asked.append(sum(1 for u in client.urls if any(url in u for url in past)))
    assert asked[:runs] == [6] * runs and not any(asked[runs:])


@pytest.mark.parametrize("error", [BrowserCheck, RateLimited])
def test_a_refusal_or_rate_limit_stops_the_runs_past_agendas_and_counts_no_try(malden, tmp_path, error):
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True)

    class Held(FakeAgendaCenter):
        def get(self, url):
            if "/AgendaCenter/ViewFile/Agenda/" in url:
                self.urls.append(url)
                raise error(f"held: {url}", status=403 if error is BrowserCheck else 429)
            return super().get(url)

    for _ in range(fetch_meetings.PAST_AGENDA_TRIES + 1):
        client = Held()
        status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
        past = [m for m in load_store(tmp_path).values() if m["date"] < "2026-09-20"]
        assert sum(1 for u in client.urls if any(m["agenda_url"] in u for m in past)) == 1
        assert status["calendars"]["Agenda Center"]["past_waiting"] == 5
    assert not any(m.get("agenda_link_checked") or m.get("past_agenda_tries") for m in past)


@pytest.mark.parametrize("status", [429, 503])
def test_a_429_or_503_stops_the_runs_past_agendas_and_counts_a_try(malden, tmp_path, status):
    # The client's retries didn't outlast it: no more this run; the meeting is tried again on the next.
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True)
    client = FailingAgendas(status)
    status_ = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    past = [m for m in load_store(tmp_path).values() if m["date"] < "2026-09-20"]
    assert sum(1 for u in client.urls if any(m["agenda_url"] in u for m in past)) == 1
    assert status_["calendars"]["Agenda Center"]["past_waiting"] == 5
    tried = [m for m in past if m.get("past_agenda_tries")]
    assert len(tried) == 1 and not tried[0].get("agenda_link_checked")


def test_a_cool_down_refusal_doesnt_mark_a_past_agenda_checked(malden, tmp_path):
    malden["meetings"]["agenda_center"].update(since="2026-06-01", past_agendas=True)

    class CoolingDown(FakeAgendaCenter):
        def get(self, url):
            if "/AgendaCenter/ViewFile/Agenda/" in url:
                raise Refused(f"cooling down: {url}", 403)
            return super().get(url)

    fetch_meetings.run(malden, CoolingDown(), tmp_path, now=NOW)
    past = [m for m in load_store(tmp_path).values() if m["date"] < "2026-09-20"]
    assert past and not any(m.get("agenda_link_checked") for m in past)


def test_no_past_agendas_are_asked_for_when_the_agenda_center_fails(malden, tmp_path):
    # Recorded before past_agendas was set, then the Agenda Center is down: its past agendas wait.
    malden["meetings"]["agenda_center"]["since"] = "2026-06-01"
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    malden["meetings"]["agenda_center"]["past_agendas"] = True

    class Down(FakeAgendaCenter):
        def get(self, url):
            self.urls.append(url)
            raise FetchError(f"HTTP 503 for {url}", status=503)

    client = Down()
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert status["failed_calendars"] == ["Agenda Center"]
    assert not any("/ViewFile/" in u for u in client.urls)


def test_a_meeting_another_listing_has_minutes_for_isnt_given_a_past_agenda(malden, tmp_path):
    # The kept identities place a calendar listing with its minutes saved with the Agenda Center's 9/09 listing:
    # the site shows that meeting with the minutes, so it isn't given a second document. The others are.
    malden["meetings"]["agenda_center"]["since"] = "2026-06-01"
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    store, ledger = load_store(tmp_path), identity.load(tmp_path)
    climate = next(m for m in store.values() if m["date"] == "2026-09-09")
    other = {**climate, "id": "6201", "source": "calendar", "minutes": [{"id": "m", "sha256": "0" * 64}]}
    other.pop("minutes_url", None)
    store["6201"] = other
    entry = next(e for e in ledger["meetings"].values() if climate["id"] in e["listings"])
    entry["listings"].append("6201")
    data_format.save("meetings", tmp_path / "meetings" / "meetings.json", store)
    identity.save(tmp_path, ledger)

    malden["meetings"]["agenda_center"]["past_agendas"] = True
    client = FakeAgendaCenter()
    fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert not any(climate["agenda_url"] in u for u in client.urls)
    saved = {m["date"] for m in load_store(tmp_path).values() if m["date"] < "2026-09-20" and m.get("agendas")}
    assert saved == {"2026-09-15", "2026-08-25", "2026-08-12"}


def test_a_past_meeting_with_minutes_saved_isnt_given_its_agenda(malden, tmp_path):
    malden["meetings"]["agenda_center"]["past_agendas"] = True
    calendar = fetch_meetings.agenda_center_calendar(malden)
    meeting = {"id": "agendacenter-1", "source": "agendacenter", "date": "2026-09-01", "body": "City Council"}
    assert calendar.past_wants(meeting, {})
    assert not calendar.past_wants({**meeting, "minutes": [{"id": "x"}]}, {})
    assert not calendar.past_wants({**meeting, "minutes_url": f"{BASE}/AgendaCenter/ViewFile/Minutes/_x"}, {})
    assert not calendar.past_wants({**meeting, "agendas": [{"id": "x"}]}, {})
    assert fetch_meetings.agenda_center_calendar({**malden, "meetings": {
        "agenda_center": {k: v for k, v in malden["meetings"]["agenda_center"].items() if k != "past_agendas"}}}).past_link is None


def test_a_calendar_that_goes_empty_counts_as_failed(malden, tmp_path, monkeypatch):
    """A calendar that listed meetings and lists none has most likely broken: the check fails,
    every run until it lists meetings again, and the meetings recorded stay as they were."""
    import dataclasses
    first = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    before = load_store(tmp_path)
    real = fetch_meetings.calendars
    monkeypatch.setattr(fetch_meetings, "calendars",
                        lambda config: [dataclasses.replace(c, events=lambda *a: []) for c in real(config)])
    for day in (21, 22):
        status = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW.replace(day=day))
        assert status["failed_calendars"] == ["Agenda Center"]
        assert status["calendars"]["Agenda Center"] == first["calendars"]["Agenda Center"]
        assert "lists no meetings, after 15 last time" in status["errors"][0]
    assert all(m.get("listed", True) == before[k].get("listed", True) for k, m in load_store(tmp_path).items())


def test_a_calendar_that_cant_be_parsed_doesnt_stop_the_others(malden, tmp_path, monkeypatch):
    """A layout change that breaks one calendar's parser (an error, not a failed request) counts that
    calendar as failed; the others' meetings are still saved."""
    real = fetch_meetings.calendars

    def broken(*args):
        raise ValueError("time data '7:00 PM EST' does not match format")
    monkeypatch.setattr(fetch_meetings, "calendars", lambda config: [
        fetch_meetings.Calendar("Broken", broken, lambda m: False), *real(config)])
    status = fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    assert status["failed_calendars"] == ["Broken"] and "ValueError" in status["errors"][0]
    assert "agendacenter-4453" in load_store(tmp_path)


def test_only_upcoming_meetings_whose_details_ask_count_toward_max_event_pages(malden, tmp_path, monkeypatch):
    """A portal's upcoming meetings whose agendas are saved already ask for nothing, so they don't use up
    max_event_pages: the meetings past them that still have an agenda to fetch are reached."""
    upcoming = [{"id": f"p{i:02d}", "date": f"2026-10-{i + 1:02d}", "body": "City Council", "title": "City Council",
                 "start_time": None, "status": "scheduled"} for i in range(30)]
    fetched = [f"p{i:02d}" for i in (3, 17, 25, 29)]

    class Portal:
        def __init__(self):
            self.urls = []

        def get(self, url):
            self.urls.append(url)
            return FakeResponse(b"page")

    def details(client, meeting, storage, stamp):
        if meeting["id"] in fetched:
            client.get(f"https://portal.example/{meeting['id']}")

    monkeypatch.setattr(fetch_meetings, "calendars", lambda config: [fetch_meetings.Calendar(
        "Portal", lambda *a: [dict(e) for e in upcoming], lambda m: m["id"].startswith("p"), details)])
    malden["meetings"]["max_event_pages"] = 3
    client = Portal()
    status = fetch_meetings.run(malden, client, tmp_path, now=NOW)
    assert client.urls == [f"https://portal.example/{i}" for i in fetched[:3]]
    assert status["event_pages_checked"] == 3
    store = load_store(tmp_path)
    assert "checked_at" in store["p24"] and "checked_at" not in store["p26"]


def test_excluded_categories_are_skipped(malden, tmp_path):
    malden["meetings"]["agenda_center"]["exclude_categories"] = ["Board of Appeal"]
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    assert not any(m["body"] == "Board of Appeal" for m in load_store(tmp_path).values())


def test_minutes_are_downloaded_for_meetings_since_the_start(malden, tmp_path):
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    client = FakeAgendaCenter()
    summary = fetch_minutes.run_linked(malden, client, tmp_path, now=NOW)
    assert summary == {"minutes_added": 3, "minutes_waiting": 0, "waiting_newest": None, "errors": []}
    store = load_store(tmp_path)
    appeal = store["agendacenter-4400"]
    assert appeal["minutes"][0]["id"] == "agendacenter-4400"
    assert appeal["minutes"][0]["source_url"] == f"{BASE}/AgendaCenter/ViewFile/Minutes/_09162026-4400"
    assert (tmp_path / "meetings" / "minutes" / "agendacenter-4400.pdf").exists()
    # Already saved: nothing is downloaded again.
    assert fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=NOW)["minutes_added"] == 0


def test_minutes_before_the_start_are_left(malden, tmp_path):
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    malden["meetings"]["agenda_center"]["since"] = "2026-09-01"
    summary = fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    assert summary["minutes_added"] == 2  # 8/19 is before the start


def test_minutes_per_run_limit(malden, tmp_path):
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    malden["meetings"]["agenda_center"]["max_minutes_per_run"] = 1
    summary = fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    assert summary == {"minutes_added": 1, "minutes_waiting": 2, "waiting_newest": "2026-09-08", "errors": []}
    # The newest first.
    assert load_store(tmp_path)["agendacenter-4400"].get("minutes")


def test_an_agenda_posted_twice_is_one_meeting(malden, tmp_path):
    """A clerk posting the same meeting's agenda again, under a new number, lists it twice;
    with no times to tell them apart, the same board on the same day is one meeting, at the
    board's address for the day (pipeline/identity.py), with both agendas. Both were first recorded
    in this run, so neither listing's own page was ever published, and none says it moved."""
    from pipeline import build_site
    page = PAGE.replace("4452", "9452")
    page = page.replace("Joint Finance Rules and Ordinance Agenda", "Finance Committee Agenda (second posting)")
    fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=NOW)
    built = build_site.load_meetings(tmp_path, NOW.date())
    finance = [m for m in built["all"] if m["date"] == "2026-09-29" and m["body"] == "City Council Finance Committee"]
    assert len(finance) == 1
    m = finance[0]
    assert m["id"] == "agendacenter-4453" and not m["same_day"]
    assert [x["id"] for x in m["listings"]] == ["agendacenter-4453", "agendacenter-9452"]
    assert m["same_as"] == "no_time"
    assert len(m["agendas"]) == 2
    assert m["url"] == "/meetings/2026-09-29-city-council-finance-committee/" and m["also_urls"] == []


def test_same_day_meetings_of_different_kinds_are_numbered(malden, tmp_path):
    """A board's hearing and its meeting on one day, with no times, stay two meetings, told apart by order."""
    from pipeline import build_site
    page = PAGE.replace("4452", "9452")
    page = page.replace("Joint Finance Rules and Ordinance Agenda", "Finance Committee Public Hearing Agenda")
    fetch_meetings.run(malden, FakeAgendaCenter(page), tmp_path, now=NOW)
    meetings = build_site.load_meetings(tmp_path, NOW.date())["all"]
    finance = sorted((m for m in meetings if m["date"] == "2026-09-29" and m["body"] == "City Council Finance Committee"),
                     key=lambda m: m["day_part"])
    assert [m["day_part"] for m in finance] == ["1 of 2", "2 of 2"]
    assert [m["id"] for m in finance] == ["agendacenter-4453", "agendacenter-9452"]
    alone = next(m for m in meetings if m["id"] == "agendacenter-4441")
    assert not alone["same_day"] and alone["day_part"] is None


def test_minutes_left_for_a_later_run_are_counted_as_waiting(malden, tmp_path):
    from pipeline import waiting

    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    malden["meetings"]["agenda_center"]["max_minutes_per_run"] = 1
    summary = fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    status = fetch_minutes.write_status(tmp_path, [summary], now=NOW)
    assert status["minutes_waiting"] == 2 and status["waiting_newest"] == "2026-09-08"
    assert waiting.readers(tmp_path)["minutes_status"] == {"count": 2, "unit": "minutes", "newest": "2026-09-08"}
    assert waiting.total(tmp_path) == 2

    summary = fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    fetch_minutes.write_status(tmp_path, [summary], now=NOW)
    summary = fetch_minutes.run_linked(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    fetch_minutes.write_status(tmp_path, [summary], now=NOW)
    assert waiting.total(tmp_path) == 0


# A builder agenda that's only its items' headings and its files' names: Augusta's City Council's of
# December 3, 2026 ("1. Agenda And Packet / Documents: AGENDA.PDF PACKET.PDF").
COVER = (FIXTURES / "agendacenter_builder_cover.pdf").read_bytes()
COVER_URL = "https://www.augustamaine.gov/AgendaCenter/ViewFile/Agenda/_12032026-146"
PACKET_URL = COVER_URL + "?packet=true"


def pdf_of(*pages: str) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="letter")
    pdf.set_font("helvetica", size=11)
    for text in pages:
        pdf.add_page()
        pdf.multi_cell(0, 6, text)
    return bytes(pdf.output())


PACKET = pdf_of("1. Agenda And Packet\nDocuments:\nAGENDA.PDF\nPACKET.PDF",
                "CITY COUNCIL BUSINESS MEETING AGENDA\nCONSENT AGENDA\n26-183 Minutes of November 5",
                "PACKET: Order 26-186, a Community Development Block Grant application")


@pytest.mark.parametrize("text, is_cover", [
    ("Agenda And Packet\nAGENDA.PDF\nPACKET.PDF\n1.\nDocuments:", True),
    # Two items, a file each, read in the layout's order.
    ("1. Agenda\n\nDocuments:\n\n09-08-2026 PLANNING BOARD MEETING - AGENDA.PDF\n\n2. Meeting Materials\n\n"
     "Documents:\n\n09-08-2026 GENERAL REZONE - APPLICATION.PDF\nSIGNED FINDINGS.PDF", True),
    # An item's text under its heading, in lines as a PDF's text has them: the agenda is here.
    ("Agenda\n2026-12-08_PLANNINGBOARDAGENDA.PDF\nPublic Hearing\nAmended Major Development and Conditional Use.\n"
     "Application of Kennebec Savings Bank to alter the parking lot design\nand landscaping.\n"
     "APPLICATION.PDF\n1.\nDocuments:\n2.\nDocuments:", False),
    ("1. Public Hearing\nApplication of Kennebec Savings Bank to alter the parking lot design at\n"
     "123 Western Ave, Map 12 Lot 4.\nDocuments:\nAPPLICATION.PDF\n2. Other business\n3. Adjourn", False),
    # Items that are the meeting's business, some with files.
    ("City Council Regular Meeting\nDecember 3, 2026 6:00 PM\n1. Call To Order\n2. Pledge of Allegiance\n"
     "3. Approval of Minutes\nDocuments:\nMINUTES 11-19.PDF\n4. Order 26-183 Authorizing a lease\nDocuments:\n"
     "ORDER 26-183.PDF\n5. Adjourn", False),
    # Files only, but nothing says the agenda is among them.
    ("1. Exhibits\nDocuments:\nSITE PLAN.PDF", False),
    # The meeting's name, date and place before the first item aren't headings.
    ("City Council Business Meeting\nDecember 3, 2026 7:00 PM\nCouncil Chambers, 16 Cony Street\n"
     "1. Agenda And Packet\nDocuments:\nAGENDA.PDF\nPACKET.PDF", True),
    # A file named for the agenda among other words.
    ("1. Materials\nDocuments:\n12-03-2026_MEETING_AGENDA.PDF", True),
    ("1. Materials\nDocuments:\nAGENDAITEMS.PDF", False),
    # The agenda's title says "agenda", but its items are its business, each with its file.
    ("PLANNING BOARD AGENDA\n1. 12 Main St site plan\nDocuments:\nSITE PLAN.PDF\n2. 40 Elm St subdivision\n"
     "Documents:\nPLAT.PDF", False),
    ("No Agenda\nThere is no agenda available for this meeting. Please review the minutes.\n1.", False),
    ("", False),
    ("CITY COUNCIL AGENDA\n1. Call to order\n2. Roll call", False),
])
def test_a_builder_agenda_of_only_headings_and_files_is_a_cover(text, is_cover):
    assert agendacenter.cover(text) is is_cover


# Augusta's City Council's of December 10, 2026: a builder agenda whose PDF is a page with nothing on it.
BLANK = (FIXTURES / "agendacenter_builder_blank.pdf").read_bytes()


def scan_of(words: str) -> bytes:
    """A page that's an image of its words, as a scanner makes it."""
    import io

    from fpdf import FPDF
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (850, 1100), "white")
    ImageDraw.Draw(image).text((60, 60), words, fill="black")
    png = io.BytesIO()
    image.save(png, "PNG")
    pdf = FPDF(format="letter")
    pdf.add_page()
    pdf.image(io.BytesIO(png.getvalue()), x=0, y=0, w=pdf.w, h=pdf.h)
    return bytes(pdf.output())


@pytest.mark.parametrize("content, is_blank", [
    (BLANK, True),
    (pdf_of(""), True),
    (COVER, False),
    (PACKET, False),
    # A scan has no text layer, but it's an image of the agenda.
    (scan_of("CITY COUNCIL AGENDA 1. Call to order"), False),
    (b"%PDF-1.4 not a pdf", False),
])
def test_a_pdf_with_nothing_on_it_is_blank(content, is_blank):
    assert agendacenter.blank(agendacenter.pdftext.Pdf(content)) is is_blank


def test_is_agenda_file():
    assert agendacenter.is_agenda_file(COVER_URL) and agendacenter.is_agenda_file(PACKET_URL)
    assert not agendacenter.is_agenda_file("https://www.augustamaine.gov/AgendaCenter/ViewFile/Minutes/_12032026-146")
    assert agendacenter.is_agenda_file(COVER_URL.lower()) and agendacenter.is_agenda_file(COVER_URL + "#page=1")
    assert not agendacenter.is_agenda_file("https://city.example/agendas/AgendaCenter.pdf")


def test_packet_url():
    assert agendacenter.packet_url(COVER_URL) == PACKET_URL
    assert agendacenter.packet_url(COVER_URL + "?html=true") == PACKET_URL
    assert agendacenter.packet_url(COVER_URL + "#page=1") == PACKET_URL


class Saves:
    """A documents store that keeps what's put in it."""
    def __init__(self):
        self.files = {}

    def put(self, folder, name, content):
        self.files[f"{folder}/{name}"] = content


class Streamed(FakeResponse):
    """An answer asked for with stream, read in chunks (http.read_limited)."""
    def __init__(self, content: bytes, headers: dict | None = None):
        super().__init__(content, headers)
        self.closed = False

    def iter_content(self, size):
        for i in range(0, len(self.content), size):
            yield self.content[i:i + size]

    def close(self):
        self.closed = True


class Packets:
    """Serves an agenda and its packet, or fails the packet's request with error."""
    def __init__(self, agenda: bytes, packet: bytes = PACKET, error: Exception | None = None,
                 headers: dict | None = None):
        self.agenda, self.packet, self.error, self.headers, self.urls = agenda, packet, error, headers, []
        self.answers = []

    def get(self, url, stream=False):
        self.urls.append(url)
        if url == PACKET_URL:
            assert stream
            if self.error:
                raise self.error
            self.answers.append(Streamed(self.packet, self.headers))
            return self.answers[-1]
        return FakeResponse(self.agenda)


def save_agenda(client, packets=True, date="2026-12-03"):
    meeting, store = {"date": date}, Saves()
    fetch_meetings.fetch_agenda(client, meeting, {"agenda_id": "146", "agenda_url": COVER_URL}, store,
                                "2026-12-01T09:00:00-05:00", packets=packets)
    return meeting, store


def test_an_agenda_that_only_lists_its_files_is_saved_as_its_packet():
    client = Packets(COVER)
    meeting, store = save_agenda(client)
    assert client.urls == [COVER_URL, PACKET_URL] and client.answers[0].closed
    assert store.files == {"agendas/146.pdf": PACKET}
    assert meeting["agendas"][-1]["id"] == "146" and meeting["agendas"][-1]["source_url"] == PACKET_URL


def test_a_blank_builder_agenda_is_saved_as_its_packet():
    client = Packets(BLANK)
    meeting, store = save_agenda(client)
    assert client.urls == [COVER_URL, PACKET_URL]
    assert store.files == {"agendas/146.pdf": PACKET} and meeting["agendas"][-1]["source_url"] == PACKET_URL


def test_a_blank_agenda_whose_packet_is_no_longer_is_kept():
    meeting, store = save_agenda(Packets(BLANK, packet=BLANK + b"\n% the packet\n"))
    assert store.files == {"agendas/146.pdf": BLANK}


def test_an_agenda_with_its_text_is_saved_as_it_is():
    agenda = pdf_of("CITY COUNCIL AGENDA\n1. Call to order\n2. Public hearing on the budget\nDocuments:\n"
                    "BUDGET AGENDA.PDF\n3. Adjourn")
    client = Packets(agenda)
    meeting, store = save_agenda(client)
    assert client.urls == [COVER_URL] and store.files == {"agendas/146.pdf": agenda}
    assert meeting["agendas"][-1]["source_url"] == COVER_URL


def test_a_packet_the_site_cant_give_now_is_an_error_and_saves_nothing():
    """As the agenda's own download failing would be: the next run tries again, rather than keeping the list
    of files for good."""
    client, store = Packets(COVER, error=fetch_meetings.FetchError("HTTP 503", 503)), Saves()
    meeting = {"date": "2026-12-10"}
    with pytest.raises(fetch_meetings.FetchError):
        fetch_meetings.fetch_agenda(client, meeting, {"agenda_id": "146", "agenda_url": COVER_URL}, store,
                                    "2026-12-01T09:00:00-05:00", packets=True)
    assert store.files == {} and not meeting.get("agendas")
    # The next run has the packet.
    meeting, store = save_agenda(Packets(COVER), date="2026-12-10")
    assert store.files == {"agendas/146.pdf": PACKET}


@pytest.mark.parametrize("error", [fetch_meetings.FetchError("HTTP 503", 503),
                                   fetch_meetings.FetchError("timed out", None, "timeout")])
def test_by_the_meeting_an_agenda_whose_packet_cant_be_had_is_saved_as_it_is(error, capsys):
    """The Agenda Center's agendas are fetched only for meetings from today on: on the meeting's day, the list of
    files is kept rather than nothing."""
    meeting, store = save_agenda(Packets(COVER, error=error), date="2026-12-01")
    assert store.files == {"agendas/146.pdf": COVER} and meeting["agendas"][-1]["source_url"] == COVER_URL
    assert "couldn't be had by its last try" in capsys.readouterr().out


@pytest.mark.parametrize("client, said", [
    # The city turned packets off: a page answers.
    (Packets(COVER, packet=b"<!DOCTYPE html><html><body>Not found</body></html>"), "isn't a PDF"),
    (Packets(COVER, error=fetch_meetings.FetchError("HTTP 404", 404)), "was refused"),
    (Packets(COVER, headers={"Content-Length": str(agendacenter.MAX_PACKET_BYTES + 1)}), "is larger than"),
])
def test_a_packet_that_wont_do_leaves_the_agenda_as_it_is(client, said, capsys):
    meeting, store = save_agenda(client)
    assert store.files == {"agendas/146.pdf": COVER} and meeting["agendas"][-1]["source_url"] == COVER_URL
    assert said in capsys.readouterr().out


def test_a_packet_past_the_limit_isnt_read_further(monkeypatch):
    """With no Content-Length, reading stops once the limit is passed."""
    monkeypatch.setattr(agendacenter, "MAX_PACKET_BYTES", 1000)
    client = Packets(COVER)
    meeting, store = save_agenda(client)
    assert store.files == {"agendas/146.pdf": COVER} and client.answers[0].closed


def test_a_browser_check_on_the_packet_stops_the_reader():
    with pytest.raises(fetch_meetings.BrowserCheck):
        save_agenda(Packets(COVER, error=fetch_meetings.BrowserCheck("browser check", 403)), date="2026-12-01")


def test_packets_arent_rechecked():
    """A packet is made when it's asked for, with other bytes each time: a recheck would save a new version
    every run."""
    with pytest.raises(ValueError):
        fetch_meetings.fetch_agenda(Packets(COVER), {"date": "2026-12-03"},
                                    {"agenda_id": "146", "agenda_url": COVER_URL}, Saves(),
                                    "2026-12-01T09:00:00-05:00", recheck=True, packets=True)


def test_a_packet_no_longer_than_its_agenda_isnt_kept():
    """Nothing attached, or the city's packet is the headings again (Augusta's of October 1, 2026)."""
    meeting, store = save_agenda(Packets(COVER, packet=COVER + b"\n% the packet\n"))
    assert store.files == {"agendas/146.pdf": COVER}


def test_other_sources_agendas_arent_saved_as_packets():
    client = Packets(COVER)
    meeting, store = save_agenda(client, packets=False)
    assert client.urls == [COVER_URL] and store.files == {"agendas/146.pdf": COVER}


def test_the_agenda_centers_reader_saves_packets(malden, tmp_path):
    """The Agenda Center's agendas are fetched with packets: one that's only its files' names is saved as its
    packet."""
    class Covers(FakeAgendaCenter):
        def get(self, url, stream=False):
            if "/AgendaCenter/ViewFile/Agenda/" in url:
                self.urls.append(url)
                return Streamed(PACKET) if url.endswith("?packet=true") else FakeResponse(COVER)
            return super().get(url)

    client = Covers()
    fetch_meetings.run(malden, client, tmp_path, now=NOW)
    packets = [u for u in client.urls if u.endswith("?packet=true")]
    agendas = [u for u in client.urls if "/ViewFile/Agenda/" in u and not u.endswith("?packet=true")]
    assert packets and len(packets) == len(agendas)
    saved = [a for m in load_store(tmp_path).values() for a in m.get("agendas", [])]
    assert saved and all(a["source_url"].endswith("?packet=true") for a in saved)


class DeadMinutes(FakeAgendaCenter):
    """Its minutes for one agenda number are gone: the link answers 404 every time."""

    def get(self, url):
        if "/Minutes/" in url and url.endswith("-4400"):
            self.urls.append(url)
            raise FetchError(f"{url}: HTTP 404")
        return super().get(url)


def test_a_minutes_link_that_always_fails_stops_taking_a_place_in_the_batch(malden, tmp_path):
    fetch_meetings.run(malden, FakeAgendaCenter(), tmp_path, now=NOW)
    malden["meetings"]["agenda_center"]["max_minutes_per_run"] = 1
    dead = f"{BASE}/AgendaCenter/ViewFile/Minutes/_09162026-4400"

    def run_once(client, now):
        summary = fetch_minutes.run_linked(malden, client, tmp_path, now=now)
        fetch_minutes.write_status(tmp_path, [summary], now=now)
        return summary

    # The newest meeting's minutes fail, and fill the batch of one on each run, for as many tries as it has.
    for _ in range(3):
        client = DeadMinutes()
        summary = run_once(client, NOW)
        assert summary["minutes_added"] == 0 and dead in client.urls
    status = json.loads((tmp_path / "meetings" / "minutes_status.json").read_text())
    assert status["failed_files"][dead]["tries"] == 3

    # Then the batch goes to the next meeting, and the dead link is neither tried nor counted waiting.
    client = DeadMinutes()
    summary = run_once(client, NOW)
    assert dead not in client.urls
    assert summary["minutes_added"] == 1
    assert summary["minutes_waiting"] == 1

    # A week after its last try it is tried again.
    client = DeadMinutes()
    run_once(client, NOW + timedelta(days=8))
    assert dead in client.urls
