"""Every board's agendas and minutes from a city's CivicLive website, as Lynn files them. Run offline against Lynn's
page of boards and four boards' pages, trimmed (tests/fixtures/civiclive_*.html), and saved answers of the site's
content service for their libraries' top folders and their folders of 2026 (tests/fixtures/civiclive_*.json)."""

import copy
import json
import re
from datetime import datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeJSONResponse, FakeResponse

from pipeline import civiclive, contentitems, fetch_civiclive_meetings
from pipeline.config import load_config
from pipeline.http import BrowserCheck, FetchError

INDEX = "https://www.lynnma.gov/community/municipal_meetings_page"
SERVICE = "https://www.lynnma.gov/portal/svc/ContentItemSvc.asmx/GetItemList"
# The Council's link redirects to the site's page for it.
COUNCIL = "https://www.lynnma.gov/cms/one.aspx?pageId=135503"
BOARDS = ("city_council", "school_committee_all", "health_department", "zoning_board_of_appeals")
EXCLUDE = ["Lynn PAC", "Emergency Management"]
SETTINGS = {"index_url": INDEX, "source_name": "City of Lynn", "since": "2026-01-01", "exclude": EXCLUDE}
NOW = datetime(2026, 12, 13, 7, 0, tzinfo=TZ)
# The Assessors' page: a library with nothing in it yet.
ASSESSORS = ("<script>var l = new ContentItemListUI('139685', null, '[]', {\"InstanceId\":\"17814\"}, selectMultiSwitch, "
             "selectedItems);</script>")


def saved(slug: str) -> dict:
    return json.loads((FIXTURES / f"civiclive_{slug}.json").read_text())


def page(slug: str) -> str:
    return (FIXTURES / f"civiclive_{slug}.html").read_text()


def folder_answers() -> dict:
    """Each saved folder's answer, by the folder's id: a library's top folder by its page's id, and each folder in it
    by its id in its parent's answer."""
    found = {"139685": {"d": {"DataObject": []}}}
    for slug in BOARDS:
        answers = saved(slug)
        found[contentitems.library(page(slug))[0]] = answers["top"]
        for path, answer in answers.items():
            if path == "top":
                continue
            parent, _, name = path.rpartition("/")
            listing = answers[parent] if parent else answers["top"]
            item = next(i for i in contentitems.items(listing) if i["Name"] == name)
            found[str(item["ItemId"])] = answer
    return found


def item(answers: dict, name: str) -> dict:
    return next(i for a in answers.values() for i in contentitems.items(a) if i["Name"] == name)


class Response(FakeResponse):
    def __init__(self, content: bytes, url: str):
        super().__init__(content)
        self.url = url


class FakeSite:
    """Serves Lynn's page of boards, the boards' pages, the service's answers for their folders (none for a folder not
    saved), and each file as a distinct PDF."""

    def __init__(self, answers: dict | None = None):
        self.answers = folder_answers() if answers is None else answers
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.urls, self.posted = [], []
        self.request_count = 0
        self.stale = set()   # settings the service no longer takes (HTTP 500)

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if url == INDEX:
            return Response((FIXTURES / "civiclive_index.html").read_bytes(), url)
        if "/common/pages/GetFile.ashx?key=" in url:
            return Response(self.pdf + f"\n% {url}\n".encode(), url)
        slug = url.rsplit("/", 1)[-1]
        if slug == "assessors":
            return Response(ASSESSORS.encode(), url)
        if slug in BOARDS:
            return Response(page(slug).encode(), COUNCIL if slug == "city_council" else url)
        if url.startswith(INDEX + "/"):
            # Another page on the list: one with no library on it.
            return Response(b"<html><p>Call the department.</p></html>", url)
        raise AssertionError(f"unexpected URL {url}")

    def post_json(self, url, body):
        assert url == SERVICE and json.loads(body["Params"])["InstanceId"]
        self.request_count += 1
        self.posted.append(body["parentId"])
        if body["Params"] in self.stale:
            raise FetchError(f"{url}: HTTP 500", 500)
        return FakeJSONResponse(copy.deepcopy(self.answers.get(body["parentId"], {"d": {"DataObject": []}})))

    def downloads(self) -> list[str]:
        return [u for u in self.urls if "GetFile" in u]


def lynn(config: dict, **settings) -> dict:
    town = copy.deepcopy(config)
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["town"].update(name="Lynn")
    town["civiclive_meetings"] = {**copy.deepcopy(SETTINGS), **settings}
    return town


@pytest.fixture
def config():
    return lynn(load_config("gloucester"))


def load(data_dir) -> dict:
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def status_of(data_dir) -> dict:
    return json.loads((data_dir / "meetings" / "civiclive_status.json").read_text())


def names() -> list[str]:
    return [b["name"] for b in civiclive.boards((FIXTURES / "civiclive_index.html").read_text(), INDEX)]


# ---- The list of boards -------------------------------------------------------------------

def test_the_boards_from_the_page_that_lists_them():
    boards = civiclive.boards((FIXTURES / "civiclive_index.html").read_text(), INDEX, EXCLUDE)
    # Once each, though the site's menu links some with a slash at the end; not a page further down, another site's,
    # or one excluded.
    assert boards == [{"name": "Assessors", "url": f"{INDEX}/assessors", "page": "assessors"},
                      {"name": "City Council", "url": f"{INDEX}/city_council", "page": "city_council"},
                      {"name": "Board of Health", "url": f"{INDEX}/health_department", "page": "health_department"},
                      {"name": "School Committee", "url": f"{INDEX}/school_committee_all", "page": "school_committee_all"},
                      {"name": "Zoning Board of Appeals", "url": f"{INDEX}/zoning_board_of_appeals",
                       "page": "zoning_board_of_appeals"}]
    assert "Lynn PAC" in names()


def test_pages_names_a_pages_board_by_its_label_or_address():
    renamed = civiclive.boards((FIXTURES / "civiclive_index.html").read_text(), INDEX, EXCLUDE,
                               {"Assessors": "Board of Assessors", f"{INDEX}/health_department": "Lynn Board of Health"})
    assert [(b["name"], b["page"]) for b in renamed][:3] == [
        ("Board of Assessors", "assessors"), ("City Council", "city_council"), ("Lynn Board of Health", "health_department")]


# ---- A board's library --------------------------------------------------------------------

def test_folders_of_years_are_named_for_a_year():
    top = contentitems.items(saved("city_council")["top"])
    # A folder named with a year and nothing else but what a folder of meetings holds; "City Council Meeting
    # Schedule 2026" is a folder of something else.
    assert [(f["name"], f["year"]) for f in civiclive.year_folders(top, lambda y: y >= 2025, "City Council")] == [
        ("2025 Meetings", 2025), ("2026 Meetings", 2026)]
    assert len(civiclive.other_folders(top, "City Council")) == 32 - 5
    assert civiclive.year_of({"Type": "content_folder", "Name": "MINUTES 2026"}) == 2026
    assert civiclive.year_of({"Type": "file", "Name": "2026"}) is None


@pytest.mark.parametrize("name, kind", [("Agendas", "agenda"), ("MINUTES 2026", "minutes"), ("Meeting Notices", "agenda"),
                                        ("Agendas &amp; Minutes", None), ("Agendas & Minutes", None), ("Misc", None)])
def test_a_folders_kind_by_its_name(name, kind):
    assert civiclive.folder_kind(name) == kind


def test_walk_reads_the_folders_one_level_down_and_their_kinds():
    answers = folder_answers()
    top = contentitems.items(saved("health_department")["top"])
    folders = civiclive.year_folders(top, lambda y: y == 2026)
    asked = []

    def items(folder):
        asked.append(folder)
        return contentitems.items(answers.get(folder, {}))

    files = list(civiclive.walk(folders, items))
    assert len(asked) == 3 and len(files) == 13
    kinds = {(folder, kind) for _, folder, kind, _ in files}
    assert kinds == {("2026/Agendas", "agenda"), ("2026/MINUTES 2026", "minutes")}


# ---- A file's name ------------------------------------------------------------------------

@pytest.mark.parametrize("name, created, board, kind, expected", [
    ("Planning Board Meeting  &amp; Agenda - April 7, 2026", "2026-03-30T10:00", "Planning Board", None,
     ("agenda", "2026-04-07", "scheduled", False, "Planning Board", False, None)),
    # Figures run together: January 13 or November 3, and only January 13 is within a year before it was filed.
    ("LYNN CITY COUNCIL MEETING MINUTES 1132026", "2026-04-30T13:12", "City Council", "minutes",
     ("minutes", "2026-01-13", "scheduled", False, "City Council", False, None)),
    ("CITY COUNCIL MEETING MINUTES 152026", "2026-01-28T09:00", "City Council", "minutes",
     ("minutes", "2026-01-05", "scheduled", False, "City Council", False, None)),
    ("NO CITY COUNCIL MEETINGS 622026 (1)", "2026-05-28T09:00", "City Council", "agenda",
     ("agenda", "2026-06-02", "cancelled", False, "City Council", False, None)),
    ("NO LYNN CITY COUNCIL MEETING  April 21, 2026", "2026-04-16T09:00", "City Council", "agenda",
     ("agenda", "2026-04-21", "cancelled", False, "City Council", False, None)),
    ("Park Commission Meeting April 7, 2026.pdf CANCELLED", "2026-04-01T09:00", "Park Commission", None,
     ("agenda", "2026-04-07", "cancelled", False, "Park Commission", False, None)),
    ("Board of Park Commission Meeting Cancellation July 7, 2026", "2026-06-30T09:00", "Park Commission", None,
     ("agenda", "2026-07-07", "cancelled", False, "Park Commission", False, None)),
    ("Postponed Date to Follow - Traffic Commisison - Meeting-Agenda - March 17, 2026", "2026-03-17T09:00",
     "Traffic Commission", None, ("agenda", "2026-03-17", "postponed", False, "Traffic Commission", False, None)),
    ("Amended City Council Meeting 5.26.26", "2026-05-26T09:00", "City Council", "agenda",
     ("agenda", "2026-05-26", "scheduled", True, "City Council", False, None)),
    ("Council on Aging -Updated  Meeting and Agenda - March 25, 2026", "2026-03-23T09:00", "Council On Aging", None,
     ("agenda", "2026-03-25", "scheduled", True, "Council On Aging", False, None)),
    ("Water and Sewer Special Meeting March 23, 2026 (1)", "2026-03-19T09:00", "Water Sewer Commission", None,
     ("agenda", "2026-03-23", "scheduled", False, "Water Sewer Commission", True, None)),
    ("SPECIAL MEETING 3.17.26 MINUTES", "2026-03-19T09:00", "Park Commission", None,
     ("minutes", "2026-03-17", "scheduled", False, "Park Commission", True, None)),
    ("Housing Authority June_16_2026 Minutes", "2026-07-16T09:00", "Housing Authority", None,
     ("minutes", "2026-06-16", "scheduled", False, "Housing Authority", False, None)),
    # A subcommittee is its own board, named for the page's board.
    ("Lynn Human Rights Sub Committee November 17, 2026. 6pm pdf", "2026-11-13T09:00", "Human Rights Commission",
     None, ("agenda", "2026-11-17", "scheduled", False, "Human Rights Commission Subcommittee", False, True)),
    ("School Committee Finance Subcommittee Meeting May 5, 2026", "2026-05-01T09:00", "School Committee", None,
     ("agenda", "2026-05-05", "scheduled", False, "School Committee Finance Subcommittee", False, True)),
    ("Policy Committee Meeting May 5, 2026", "2026-05-01T09:00", "School Committee", None,
     ("agenda", "2026-05-05", "scheduled", False, "School Committee Policy Committee", False, True)),
    # A cancellation's or postponement's own date, not the date it moves to.
    ("May 5, 2026 POSTPONED to May 12, 2026", "2026-05-01T09:00", "Planning Board", None,
     ("agenda", "2026-05-05", "postponed", False, "Planning Board", False, None)),
    # "for" is a move only after a word that moves the meeting.
    ("Meeting Cancelled for June 2, 2026", "2026-05-28T09:00", "Planning Board", None,
     ("agenda", "2026-06-02", "cancelled", False, "Planning Board", False, None)),
    ("Notice: No Planning Board Meeting on June 2, 2026", "2026-05-28T09:00", "Planning Board", None,
     ("agenda", "2026-06-02", "cancelled", False, "Planning Board", False, None)),
    # A committee named as its title writes it, with "and", "on ..." or "of the Whole", after its board's name.
    ("City Council Ways And Means Committee Meeting May 5, 2026", "2026-05-01T09:00", "City Council", None,
     ("agenda", "2026-05-05", "scheduled", False, "City Council Ways And Means Committee", False, True)),
    ("Public Safety and Health Committee Agenda May 5, 2026", "2026-05-01T09:00", "City Council", None,
     ("agenda", "2026-05-05", "scheduled", False, "City Council Public Safety and Health Committee", False, True)),
    ("City Council Committee of the Whole May 5, 2026", "2026-05-01T09:00", "City Council", None,
     ("agenda", "2026-05-05", "scheduled", False, "City Council Committee of the Whole", False, True)),
    ("Committee on Ordinances May 5, 2026", "2026-05-01T09:00", "City Council", None,
     ("agenda", "2026-05-05", "scheduled", False, "City Council Committee on Ordinances", False, True)),
    ("Subcommittee on Budget May 5, 2026", "2026-05-01T09:00", "School Committee", None,
     ("agenda", "2026-05-05", "scheduled", False, "School Committee Subcommittee on Budget", False, True)),
    ("Subcommittee on Policy May 5, 2026", "2026-05-01T09:00", "School Committee", None,
     ("agenda", "2026-05-05", "scheduled", False, "School Committee Subcommittee on Policy", False, True)),
    ("ENVIRONMENTAL AFFAIRS COMMITTEE CANCELED 982026", "2026-09-08T09:00", "City Council", None,
     ("agenda", "2026-09-08", "cancelled", False, "City Council Environmental Affairs Committee", False, True)),
    # On its own page, a committee is the page's board.
    ("Community Preservation Committee Meeting May 5, 2026", "2026-05-01T09:00", "Community Preservation Committee",
     None, ("agenda", "2026-05-05", "scheduled", False, "Community Preservation Committee", False, None)),
    # A board whose name starts with "No" isn't a cancellation.
    ("No Place for Hate Committee Agenda May 5, 2026", "2026-05-01T09:00", "No Place for Hate Committee", None,
     ("agenda", "2026-05-05", "scheduled", False, "No Place for Hate Committee", False, None)),
    # A folder of agendas makes a file without the word an agenda, and a "Minutes" folder minutes.
    ("Board of Health October 6, 2026", "2026-09-30T09:00", "Board of Health", "agenda",
     ("agenda", "2026-10-06", "scheduled", False, "Board of Health", False, None)),
    ("Retirement Baord-Agenda - Auguts 25, 2026", "2026-08-20T09:00", "Retirement Board", None,
     ("agenda", "2026-08-25", "scheduled", False, "Retirement Board", False, None)),
    # Filed in another board's library: the board it names.
    ("Board of Assessors - Meeting Agenda April 17, 2026", "2026-04-14T09:00", "Zoning Board of Appeals", None,
     ("agenda", "2026-04-17", "scheduled", False, "Assessors", False, True)),
    ("Lynn Cultural Council Meeting Agenda December 14, 2026 7:00 PM", "2026-12-10T09:00", "Cultural Council", None,
     ("agenda", "2026-12-14", "scheduled", False, "Cultural Council", False, None)),
])
def test_a_files_meeting_from_its_name(name, created, board, kind, expected):
    others = ["Assessors", "City Council", "Zoning Board of Appeals", "Human Rights Commission"]
    found, why = civiclive.parse_name(name, created, {}, board, others, kind, "Lynn")
    if expected is None:
        assert found is None and why
        return
    assert why is None
    got = (found["kind"], found["date"], found["status"], found["revised"], found["body"], found["special"],
           found["misfiled"] or None)
    assert got == expected
    if "7:00 PM" in name:
        assert found["start_time"] == "19:00"


def test_a_folders_kind_comes_before_the_name():
    # An agenda that names the minutes it approves is still an agenda, in a folder of agendas.
    found, _ = civiclive.parse_name("Agenda: Approval of Minutes March 3, 2026; Meeting April 7, 2026",
                                    "2026-04-01T09:00", {}, "Planning Board", [], "agenda")
    assert (found["kind"], found["date"]) == ("agenda", "2026-04-07")


@pytest.mark.parametrize("name, year", [
    ("2026", 2026), ("2026 Meetings", 2026), ("MINUTES 2026", 2026), ("2025-2026", 2026), ("FY2026", 2026),
    # A fiscal year is the year it ends, its year in two figures or four; a calendar year its own.
    ("FY26", 2026), ("FY 26", 2026), ("FY-26", 2026), ("FY 25-26", 2026), ("FY2025-26", 2026), ("FY26 Minutes", 2026),
    ("Fiscal Year 2025-2026", 2026), ("Fiscal Year 26", 2026), ("Calendar Year 2026", 2026), ("CY26", 2026),
    ("FY26 Budget", None), ("FY24-26", None), ("FY99", None),
    ("2026 Meeting Agendas and Minutes", 2026), ("School Year 2025-2026", 2026),
    ("2026 Board Meetings", 2026), ("Planning Board 2026", 2026), ("Charter Review Committee", None),
    ("2019-2026", None),
    # Folders of something else that have a year: not read, and reported.
    ("City Council Meeting Schedule 2026", None), ("Superintendent Search Committee - 2022/2023", None),
    ("Budget 2026", None), ("Interview Schedule 2023/2024", None), ("Election 2026", None),
    ("City Council Meeting Schedule 2022–2026", None),
])
def test_a_folder_of_a_year_by_its_name(name, year):
    assert civiclive.year_of({"Type": "content_folder", "Name": name}, "Planning Board") == year


@pytest.mark.parametrize("name, created, kind, why", [
    # A scanner's name for the file.
    ("20260220111947665", "2026-02-22T09:00", "agenda", "no date"),
    ("2026 Lynn City Council Meeting Schedule", "2026-01-06T09:00", "agenda", "no date"),
    # A year typed wrong: neither reading is within 30 days after it was filed.
    ("LYNN CITY COUNCIL AGENDA 2242025 AMENDED (2)", "2026-02-24T09:00", "agenda",
     "'2242025' can be 2025-02-24; none, or more than one, fits a file filed 2026-02-24"),
    # Minutes of October 9, filed in March.
    ("10092026 BOH Minutes", "2026-03-09T09:00", "minutes",
     "'10092026' can be 2026-10-09; none, or more than one, fits a file filed 2026-03-09"),
    ("Zoning Board of Appeals Meeting and Agenda March 17, 2025", "2026-03-11T09:00", "agenda",
     "dated 2025-03-17, but filed 2026-03-11"),
    ("Park Commission Meeting Agenda- Cancelled August 2026", "2026-08-03T09:00", None, "no date"),
    # Minutes with last year's date: as often a year typed wrong as minutes filed a year late.
    ("City Council Minutes January 6, 2025", "2026-01-20T09:00", "minutes", "dated 2025-01-06, but filed 2026-01-20"),
    # A cancellation that gives only the next meeting's date.
    ("Cancelled - Next Meeting June 2, 2026", "2026-05-01T09:00", None, "gives only the date of another meeting"),
])
def test_a_name_that_cant_be_read_says_why(name, created, kind, why):
    assert civiclive.parse_name(name, created, {}, "City Council", [], kind, "Lynn") == (None, why)


def test_a_committee_that_isnt_the_pages_board_is_its_own():
    name, created = "Budget Committee Agenda May 19, 2026", "2026-05-13T09:00"
    found, why = civiclive.parse_name(name, created, {}, "City Council", [], "agenda", "Lynn")
    assert found["body"] == "City Council Budget Committee" and found["committee"] == "Budget Committee"
    assert found["misfiled"]
    # One with no name of its own isn't read.
    assert civiclive.parse_name("Committee Meeting May 19, 2026", created, {}, "City Council", [], "agenda") == (
        None, "names a committee, but not which")
    bodies = {"bodies": {"Budget Committee": "City Council Budget Committee"}}
    found, why = civiclive.parse_name(name, created, bodies, "City Council", [], "agenda", "Lynn")
    assert found["body"] == "City Council Budget Committee" and found["misfiled"]
    # A committee sharing a word with the page's board is its own (a clerk's "Conservation Committee").
    found, _ = civiclive.parse_name("Conservation Committee Meeting July 21, 2026", "2026-07-16T09:00", {},
                                    "Conservation Commission", [], None, "Lynn")
    assert found["body"] == "Conservation Commission"
    # And a committee page's own.
    found, _ = civiclive.parse_name("Pickering Middle School - Building Committee Meeting No 46 January 14, 2026",
                                    "2026-01-08T09:00", {}, "Pickering Building Committee", [], None, "Lynn")
    assert found["body"] == "Pickering Building Committee" and found["status"] == "scheduled"


def test_a_committee_with_no_name_of_its_own_isnt_read():
    assert civiclive.parse_name("Joint Committee Meeting May 5, 2026", "2026-05-01T09:00", {}, "City Council", []) == (
        None, "names a committee, but not which")


@pytest.mark.parametrize("name, board, body, committee", [
    ("Finance Sub-Committee Meeting May 5, 2026", "School Committee", "School Committee Finance Subcommittee",
     "Finance Subcommittee"),
    ("Committee-of-the-Whole May 5, 2026", "City Council", "City Council Committee of the Whole", "Committee of the Whole"),
    ("Ways &amp; Means Committee May 5, 2026", "City Council", "City Council Ways and Means Committee",
     "Ways and Means Committee"),
    ("Ways and Means Committee May 5, 2026", "City Council", "City Council Ways and Means Committee",
     "Ways and Means Committee"),
    ("Committee for Community Preservation Meeting May 5, 2026", "City Council",
     "City Council Committee for Community Preservation", "Committee for Community Preservation"),
    ("Committee on Finance Public Hearing May 5, 2026", "City Council", "City Council Committee on Finance",
     "Committee on Finance"),
    ("Committee on Finance at 6pm May 5, 2026", "City Council", "City Council Committee on Finance", "Committee on Finance"),
    ("Committee on Finance Executive Session May 5, 2026", "City Council", "City Council Committee on Finance",
     "Committee on Finance"),
    ("Committee on Rules and May 5, 2026", "City Council", "City Council Committee on Rules", "Committee on Rules"),
    ("COMMITTEE ON FINANCE May 5, 2026", "City Council", "City Council Committee on Finance", "Committee on Finance"),
    ("No Place for Hate Committee May 5, 2026", "City Council", "City Council No Place for Hate Committee",
     "No Place for Hate Committee"),
    # The first committee named wins.
    ("Joint Meeting of the Ways and Means Committee and School Committee May 5, 2026", "City Council",
     "City Council Ways and Means Committee", "Ways and Means Committee"),
])
def test_a_committee_as_its_title_writes_it(name, board, body, committee):
    found, why = civiclive.parse_name(name, "2026-05-01T09:00", {}, board, ["School Committee", "City Council"],
                                      None, "Lynn")
    assert (found["body"], found["committee"]) == (body, committee), why


def test_a_committees_id_doesnt_depend_on_its_boards_name_in_the_config():
    site = {"page": "city_council"}
    found = {}
    for configured, title in (("City Council", "Lynn City Council Budget Committee May 5, 2026"),
                              ("Lynn City Council", "City Council Budget Committee May 5, 2026"),
                              ("Lynn City Council", "Lynn City Council Budget Committee May 5, 2026"),
                              ("City Council", "City Council Budget Committee May 5, 2026")):
        meeting, _ = civiclive.parse_name(title, "2026-05-01T09:00", {}, configured, [], None, "Lynn")
        found[(configured, title)] = (fetch_civiclive_meetings.base_id(meeting, site, {}), meeting["body"])
    assert {i for i, _ in found.values()} == {"civiclive-2026-05-05-city-council-budget-committee"}
    assert {b for _, b in found.values()} == {"City Council Budget Committee", "Lynn City Council Budget Committee"}
    assert all(b == f"{c} Budget Committee" for (c, _), (_, b) in found.items())


def test_a_bare_subcommittee_isnt_read():
    assert civiclive.parse_name("Subcommittee Meeting May 5, 2026", "2026-05-01T09:00", {}, "School Committee", []) == (
        None, "names a committee, but not which")


def test_no_meeting_after_a_mark_cancels():
    found, _ = civiclive.parse_name("Planning Board - No Meeting June 2, 2026", "2026-05-28T09:00", {}, "Planning Board",
                                    [])
    assert (found["status"], found["date"]) == ("cancelled", "2026-06-02")


def test_exclude_pattern_leaves_a_file_out_unreported():
    assert civiclive.parse_name("2026 Schedule", "2026-01-01T09:00", {"exclude_pattern": "schedule"}, "Park Commission",
                                [], None) == (None, None)


@pytest.mark.parametrize("change, message", [
    ({"index_url": None}, "needs index_url"),
    ({"index_url": "www.lynnma.gov"}, "index_url must be"),
    ({"since": "2026"}, "since must be a date"),
    ({"exclude": "Lynn PAC"}, "exclude must be a list"),
    ({"bodies": {"Budget Committee": ""}}, "bodies must map"),
    ({"exclude_pattern": "("}, "isn't a regular expression"),
    ({"agenda_days": 0}, "agenda_days must be"),
])
def test_a_table_that_cant_work_stops_the_config(change, message):
    with pytest.raises(SystemExit, match=message):
        civiclive.check({"slug": "lynn-ma", "civiclive_meetings": {**SETTINGS, **change}})
    civiclive.check({"slug": "lynn-ma", "civiclive_meetings": SETTINGS})


# ---- Collecting ---------------------------------------------------------------------------

def test_a_run_records_every_boards_meetings(config, tmp_path):
    site = FakeSite()
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    store = load(tmp_path)
    assert status["errors"] == [] and status["no_library"] == []
    # The list, each board's page and top folder, its top folder's other folders (27 of the Council's, 3 of the School
    # Committee's: read for folders of years in them), and its folders of 2026 and those in them.
    assert status["requests"] == 1 + 5 + 5 + 30 + (3 + 1 + 3 + 1) + len(site.downloads())
    boards = status["boards"]
    assert set(boards) == {"assessors", "city_council", "health_department", "school_committee_all",
                           "zoning_board_of_appeals"}
    # A scanner's file read as no meeting's, and two meetings filed twice (February 12, and May 14 amended).
    assert boards["school_committee_all"] == {"name": "School Committee", "files": 22, "meetings": 19,
                                              "with_agenda": 19, "with_minutes": 0, "other_folders": [
                                                  "Interview Schedule 2023", "Interview Schedule 2024",
                                                  "Superintendent Search Committee - 2022/2023"]}
    # The Council's folders with no year aren't read, and are reported.
    assert "Charter Review Committee" in boards["city_council"]["other_folders"]
    council = {m["date"]: m for m in store.values() if m["body"] == "City Council"}
    # Cancelled, by its notice; its notice isn't its agenda.
    assert council["2026-11-17"]["status"] == "cancelled" and not council["2026-11-17"].get("agenda_url")
    # Its minutes read from figures run together.
    assert council["2026-01-13"]["minutes_url"].startswith("https://www.lynnma.gov/common/pages/GetFile.ashx?key=")
    assert council["2026-01-13"]["source_url"] == COUNCIL and council["2026-01-13"]["source_name"] == "City of Lynn"
    # The amended agenda, filed after the first, is the meeting's.
    amended = council["2026-11-24"]
    assert amended["posted_title"] == "Amended LYNN CITY COUNCIL MEETING Novemeber 24, 2026"
    assert [d["title"] for d in amended["agendas"]] == ["Amended LYNN CITY COUNCIL MEETING Novemeber 24, 2026"]
    # Filed in the Zoning Board's library, it's the Assessors' meeting.
    assessors = [m for m in store.values() if m["body"] == "Assessors"]
    assert [m["date"] for m in assessors] == ["2026-04-17"]
    assert ("Zoning Board of Appeals: Board of Assessors - Meeting Agenda April 17, 2026 (read as Assessors)"
            in status["misfiled"])
    # The Council's committees, filed in its folder of agendas.
    budget = store["civiclive-2026-05-19-city-council-budget-committee"]
    assert budget["body"] == "City Council Budget Committee" and len(status["misfiled"]) == 4
    # A folder of minutes one level down, named for its year.
    health = {m["date"]: m for m in store.values() if m["body"] == "Board of Health"}
    assert health["2026-07-07"]["status"] == "scheduled" and health["2026-07-07"].get("agenda_url")
    assert "Board of Health: 03 03 26 BOH Minutes (no date)" in status["unread"]
    assert status["unread"] == status["new_unread"] and len(status["unread"]) == 15


def test_what_is_downloaded(config, tmp_path):
    site = FakeSite()
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    store = load(tmp_path)
    # Every meeting's minutes from `since`, and the agendas of meetings from 30 days ago on, a cancelled one's not.
    minutes = [m for m in store.values() if m.get("minutes")]
    agendas = [m for m in store.values() if m.get("agendas")]
    assert all(m["date"] >= "2026-11-13" and m["status"] != "cancelled" for m in agendas)
    assert len(minutes) == sum(1 for m in store.values() if m.get("minutes_url"))
    assert status["documents_added"] == len(site.downloads()) == len(minutes) + len(agendas)
    doc = store["civiclive-2026-01-13-city-council"]["minutes"][0]
    assert doc["original_filename"] == "LYNN CITY COUNCIL MEETING MINUTES 1132026.pdf"
    assert doc["posted_on"] == "the City of Lynn website" and doc["posted"] == "2026-04-30T19:27"
    assert (tmp_path / "meetings" / "minutes" / doc["file"]).exists()


def test_at_most_max_documents_a_run_newest_first(config, tmp_path):
    site = FakeSite()
    status = fetch_civiclive_meetings.run(lynn(config, max_documents_per_run=3), site, tmp_path, now=NOW)
    assert len(site.downloads()) == 3 and status["documents_waiting"]
    status = fetch_civiclive_meetings.run(lynn(config, max_documents_per_run=500), FakeSite(), tmp_path, now=NOW)
    assert status["documents_added"] > 0 and not status.get("documents_waiting")


def test_a_second_run_reads_the_kept_libraries_and_downloads_nothing_new(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    again = FakeSite()
    status = fetch_civiclive_meetings.run(config, again, tmp_path, now=NOW)
    # The list of boards, and the folders of this year and those in them: no page, no top folder, no file.
    assert status["requests"] == again.request_count == 1 + 3 + 1 + 3 + 1
    assert not again.downloads() and status["documents_added"] == status["meetings_created"] == 0
    assert status["new_unread"] == [] and len(status["unread"]) == 15
    # After a week, each library is read again.
    later = FakeSite()
    fetch_civiclive_meetings.run(config, later, tmp_path, now=NOW.replace(day=21))
    assert sum(1 for u in later.urls if u.startswith(INDEX + "/")) == 5


def test_kept_settings_the_service_refuses_are_read_again(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    site = FakeSite()
    site.stale.add(contentitems.library(page("school_committee_all"))[1])
    original = site.post_json

    def post_json(url, body):
        # The page gives the same settings, which the service takes again once read anew.
        if body["Params"] in site.stale and site.urls[-1].endswith("school_committee_all"):
            site.stale.clear()
        return original(url, body)

    site.post_json = post_json
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert status["errors"] == [] and f"{INDEX}/school_committee_all" in site.urls


def test_an_amended_agenda_filed_later_is_saved_as_a_new_version(config, tmp_path):
    answers = folder_answers()
    amended = item(answers, "Amended LYNN CITY COUNCIL MEETING Novemeber 24, 2026")
    for answer in answers.values():
        answer["d"]["DataObject"] = [i for i in contentitems.items(answer) if i is not amended]
    fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    first = load(tmp_path)["civiclive-2026-11-24-city-council"]
    assert [d["title"] for d in first["agendas"]] == ["LYNN CITY COUNCIL MEETING Novemeber 24, 2026"]
    status = fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    meeting = load(tmp_path)["civiclive-2026-11-24-city-council"]
    assert status["documents_changed"] == 1 and len(meeting["agendas"]) == 2
    assert meeting["history"][-1]["field"] == "agenda"


def test_a_cancellation_filed_later_cancels_the_meeting(config, tmp_path):
    answers = folder_answers()
    notice = copy.deepcopy(item(answers, "Zoning Board of Appeals Meeting and Agenda November 17, 2026"))
    notice.update(Name="Canceled Zoning Board of Appeals Meeting and Agenda November 17, 2026", ItemId=999999,
                  CreationDate="/Date(1795500000000)/")
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    folder = next(a for a in answers.values() if any(i["ItemId"] == notice["ParentId"] for i in contentitems.items(a))
                  or any(i["Name"].startswith("Zoning Board of Appeals Meeting") for i in contentitems.items(a)))
    folder["d"]["DataObject"].append(notice)
    fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    meeting = load(tmp_path)["civiclive-2026-11-17-zoning-board-of-appeals"]
    assert meeting["status"] == "cancelled"
    assert any(h["field"] == "status" for h in meeting["history"])


def test_a_file_gone_from_its_folder_is_taken_off_its_meeting(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    answers = folder_answers()
    gone = item(answers, "School Committee Meeting December 10, 2026")
    for answer in answers.values():
        answer["d"]["DataObject"] = [i for i in contentitems.items(answer) if i is not gone]
    # Not on a run that reads the kept library: only when the library is read anew, twice.
    fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    assert load(tmp_path)["civiclive-2026-12-10-school-committee-all"]["listed"] is True
    for day in (21, 29):
        fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=day))
    meeting = load(tmp_path)["civiclive-2026-12-10-school-committee-all"]
    assert meeting["listed"] is False and meeting["entries"] == {}


def test_a_browser_check_stops_the_run(config, tmp_path):
    site = FakeSite()

    def get(url):
        raise BrowserCheck(f"{url}: answered with a browser check", 403)

    site.get = get
    with pytest.raises(BrowserCheck):
        fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert not (tmp_path / "meetings" / "civiclive_status.json").exists()


def test_a_board_whose_library_cant_be_read_is_the_runs_error(config, tmp_path):
    site = FakeSite()
    original = site.get

    def get(url):
        if url.endswith("health_department"):
            raise FetchError(f"{url}: HTTP 503", 503)
        return original(url)

    site.get = get
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert status["errors"] == [f"Board of Health: {INDEX}/health_department: HTTP 503"]
    assert "health_department" not in status["boards"] and "city_council" in status["boards"]
    assert status["failing"] == {"health_department": {"name": "Board of Health", "since": status["updated_at"],
                                                       "error": f"{INDEX}/health_department: HTTP 503"}}
    # Failing again the next day, since when is kept.
    later = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=14))
    assert later["failing"]["health_department"]["since"] == status["updated_at"]


def test_last_years_folders_are_read_again_when_the_library_is(config, tmp_path):
    spring = datetime(2027, 4, 1, 7, 0, tzinfo=TZ)
    status = fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=spring)
    assert len(status["unread"]) == 15 and status["files_listed"] == 143
    tops = {contentitems.library(page(b))[0] for b in BOARDS} | {"139685"}
    # The next day, 2026's folders aren't read (no 2027 folder yet): its names are still reported, not warned of again.
    site = FakeSite()
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=spring.replace(day=2))
    assert len(status["unread"]) == 15 and status["new_unread"] == [] and not set(site.posted) - tops
    # Minutes of December filed in April, into 2026's folder: read once the library is read again.
    answers = folder_answers()
    late = copy.deepcopy(item(answers, "City Council Minutes 4142026"))
    late.update(Name="City Council Minutes December 15, 2026", ItemId=999998, CreationDate="/Date(1807185600000)/",
                ModifiedDate="/Date(1807185600000)/", DownloadLink=late["DownloadLink"] + "late")
    next(a for a in answers.values() if any(i["Name"] == "City Council Minutes 4142026"
                                            for i in contentitems.items(a)))["d"]["DataObject"].append(late)
    site = FakeSite(answers)
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=spring.replace(day=10))
    assert set(site.posted) - tops and status["new_unread"] == []
    assert load(tmp_path)["civiclive-2026-12-15-city-council"]["minutes_url"].endswith("late")


def test_in_january_a_library_without_the_new_years_folder_has_only_its_top_read(config, tmp_path):
    january = datetime(2027, 1, 10, 7, 0, tzinfo=TZ)
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=january)
    site = FakeSite()
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=january.replace(day=11))
    # The list, each library's top folder, and last year's folders.
    assert status["requests"] == 1 + 5 + (3 + 1 + 3 + 1) and not site.downloads()


def test_a_board_left_out_on_two_runs_has_its_meetings_no_longer_listed(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    without = lynn(config, exclude=EXCLUDE + ["Zoning Board of Appeals"])

    def zoning():
        return [m for m in load(tmp_path).values() if m["body"] == "Zoning Board of Appeals"]

    status = fetch_civiclive_meetings.run(without, FakeSite(), tmp_path, now=NOW)
    # Each of its files missing once.
    assert all(m["listed"] for m in zoning()) and len(status["absent"]) == 23 and set(status["absent"].values()) == {1}
    fetch_civiclive_meetings.run(without, FakeSite(), tmp_path, now=NOW)
    assert zoning() and not any(m["listed"] for m in zoning())


def cut_index(site: FakeSite, *slugs: str) -> FakeSite:
    """The site, its list of boards without the links to these boards' pages."""
    original = site.get
    index = (FIXTURES / "civiclive_index.html").read_text()
    for slug in slugs:
        index = "\n".join(line for line in index.splitlines() if f"/{slug}" not in line)
    site.get = lambda url: Response(index.encode(), url) if url == INDEX else original(url)
    return site


def test_a_list_cut_short_takes_nothing_off_until_it_holds_a_week(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))

    def council():
        return [m for m in load(tmp_path).values() if m["body"] == "City Council"]

    for day in range(2, 10):
        status = fetch_civiclive_meetings.run(config, cut_index(FakeSite(), "city_council", "health_department",
                                                                "zoning_board_of_appeals"),
                                              tmp_path, now=NOW.replace(day=day))
        if day == 2:
            assert status["cut_short"].startswith("3 of the 5 boards the list at")
            assert status["cut_short"] in status["errors"]
            assert status["vanished"] == ["Board of Health", "City Council", "Zoning Board of Appeals"]
        assert all(m["listed"] for m in council())
    # A week after the same shorter list was first seen, it's taken as it is: the error clears, and its boards go.
    assert status["cut_short"] is None and status["short_list_accepted"].startswith("the list at")
    assert not any(status["cut_short"] in e for e in status["errors"] if status["cut_short"])
    fetch_civiclive_meetings.run(config, cut_index(FakeSite(), "city_council", "health_department",
                                                   "zoning_board_of_appeals"), tmp_path, now=NOW.replace(day=10))
    assert not any(m["listed"] for m in council())


def test_boards_excluded_dont_count_toward_a_list_cut_short(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    only = lynn(config, exclude=EXCLUDE + ["City Council", "Board of Health", "Zoning Board of Appeals"])
    for _ in range(2):
        status = fetch_civiclive_meetings.run(only, FakeSite(), tmp_path, now=NOW)
    assert status["cut_short"] is None
    assert not any(m["listed"] for m in load(tmp_path).values() if m["body"] == "City Council")


def test_a_page_without_its_library_is_a_failure_and_keeps_its_meetings(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    site = FakeSite()
    original = site.get
    site.get = lambda url: (Response(b"<html>New look</html>", url) if url != INDEX and "GetFile" not in url
                            else original(url))
    # A week on, each library is read again, and none is on its page: each board fails, day after day.
    for day in (13, 14, 20):
        status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=day))
    assert len(status["no_library"]) == 5 and set(status["failing"]) == {
        "assessors", "city_council", "health_department", "school_committee_all", "zoning_board_of_appeals"}
    assert status["cut_short"] is None and status["absent"] == {}
    assert all(m["listed"] for m in load(tmp_path).values())


def test_a_board_losing_its_library_while_the_others_are_kept_keeps_its_meetings(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    site = FakeSite()
    original = site.get
    site.get = lambda url: Response(b"<html>New look</html>", url) if url.endswith("city_council") else original(url)
    # Each board's library is read again on its own day: the Council's has gone, the others are kept or read anew.
    for day in range(2, 16):
        status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=day))
    assert "city_council" in status["failing"]
    assert all(m["listed"] for m in load(tmp_path).values())


def test_a_folder_moved_to_a_new_id_keeps_its_meetings_every_day(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    answers = folder_answers()
    top = answers[contentitems.library(page("zoning_board_of_appeals"))[0]]
    folder = next(i for i in contentitems.items(top) if i["Name"] == "2026")
    answers["777777"] = answers.pop(str(folder["ItemId"]))
    folder["ItemId"] = 777777
    for day in range(2, 16):
        fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=day))
        zoning = [m for m in load(tmp_path).values() if m["body"] == "Zoning Board of Appeals"]
        assert len(zoning) == 19 and all(m["listed"] for m in zoning), day


def test_a_library_showing_no_years_where_it_had_some_is_the_boards_error_once(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    # The library is restructured: "Agendas" and "Minutes" folders at its top, no folder of a year.
    site = FakeSite()
    site.answers[contentitems.library(page("school_committee_all"))[0]] = {"d": {"DataObject": [
        {"Name": "Agendas", "Type": "content_folder", "ItemId": 880001},
        {"Name": "Minutes", "Type": "content_folder", "ItemId": 880002}]}}
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert "school_committee_all" in status["failing"] and "shows no folders of years now" in status["errors"][0]
    assert status["libraries"][f"{INDEX}/school_committee_all"]["years"] == []
    # What the status said of the board is kept, so its folders aren't taken for new ones.
    assert status["boards"]["school_committee_all"]["files"] == 22
    for day in (14, 15):
        status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=day))
        # Not an error again: a library with no folders of years, named every day, since the day it was found.
        assert status["errors"] == [] and status["failing"] == {}
        assert status["no_years"] == {"school_committee_all": {"name": "School Committee",
                                                                "since": status["no_years"]["school_committee_all"]["since"]}}
    assert all(m["listed"] for m in load(tmp_path).values() if m["body"] == "School Committee")


def test_a_small_towns_boards_gone_are_reported_and_taken_off(config, tmp_path):
    index = (FIXTURES / "civiclive_index.html").read_text()

    def only(*slugs):
        lines = [line for line in index.splitlines() if "municipal_meetings_page/" not in line
                 or any(f"/{s}" in line for s in slugs)]
        return "\n".join(lines).encode()

    def site(listed):
        fake = FakeSite()
        original = fake.get
        fake.get = lambda url: Response(listed, url) if url == INDEX else original(url)
        return fake

    fetch_civiclive_meetings.run(config, site(only("school_committee_all", "zoning_board_of_appeals")), tmp_path, now=NOW)
    # Both boards it had are gone, and another is listed: in a town of two boards, that's taken as it is.
    status = fetch_civiclive_meetings.run(config, site(only("assessors")), tmp_path, now=NOW)
    assert status["cut_short"] is None and status["new_vanished"] == ["School Committee", "Zoning Board of Appeals"]
    fetch_civiclive_meetings.run(config, site(only("assessors")), tmp_path, now=NOW)
    assert not any(m["listed"] for m in load(tmp_path).values() if m["body"] == "Zoning Board of Appeals")


def test_a_page_without_its_library_on_one_run_keeps_its_meetings(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    site = FakeSite()
    original = site.get
    site.get = lambda url: Response(b"<html>Moved</html>", url) if url.endswith("health_department") else original(url)
    # A week on, each library is read again: the Board of Health's page has none, this once.
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert status["no_library"] == ["Board of Health"]
    assert all(m["listed"] for m in load(tmp_path).values() if m["body"] == "Board of Health")


def test_a_malformed_answer_is_the_boards_error_and_keeps_its_meetings(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    site = FakeSite()
    # The School Committee's folder of 2026, answered with nothing in it but null.
    folder = next(k for k, v in site.answers.items()
                  if any(i["Name"] == "School Committee October 29, 2026" for i in contentitems.items(v)))
    site.answers[folder] = {"d": None}
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert status["failing"] and "not a folder's items" in status["errors"][0]
    assert all(m["listed"] for m in load(tmp_path).values() if m["body"] == "School Committee")


def test_other_minutes_for_a_meeting_dont_replace_those_saved(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    answers = folder_answers()
    other = copy.deepcopy(item(answers, "City Council Minutes 4142026"))
    other.update(Name="City Council Minutes April 14, 2026 corrected", ItemId=999997, DownloadLink=other["DownloadLink"] + "2",
                 CreationDate="/Date(1793030400000)/")
    next(a for a in answers.values() if any(i["Name"] == "City Council Minutes 4142026"
                                            for i in contentitems.items(a)))["d"]["DataObject"].append(other)
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    meeting = load(tmp_path)["civiclive-2026-04-14-city-council"]
    assert len(meeting["minutes"]) == 1 and not meeting["minutes_url"].endswith("2")
    assert status["minutes_not_replaced"] == [
        "City Council 2026-04-14: City Council Minutes April 14, 2026 corrected (minutes saved from "
        "'City Council Minutes 4142026')"]


def test_an_original_filed_again_after_its_amended_agenda_isnt_saved_over_it(config, tmp_path):
    answers = folder_answers()
    amended = item(answers, "Amended LYNN CITY COUNCIL MEETING Novemeber 24, 2026")
    agendas = next(a for a in answers.values() if any(i is amended for i in contentitems.items(a)))
    agendas["d"]["DataObject"].remove(amended)
    fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW)
    agendas["d"]["DataObject"].append(amended)
    fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW)
    # The original filed again, after the amended one: the same file (the site serves a file by its link).
    again = copy.deepcopy(item(answers, "LYNN CITY COUNCIL MEETING Novemeber 24, 2026"))
    again.update(ItemId=999996, CreationDate="/Date(1795600000000)/", ModifiedDate="/Date(1795600000000)/")
    agendas["d"]["DataObject"].append(again)
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    meeting = load(tmp_path)["civiclive-2026-11-24-city-council"]
    assert status["documents_changed"] == status["documents_added"] == 0
    assert [d["title"] for d in meeting["agendas"]] == ["LYNN CITY COUNCIL MEETING Novemeber 24, 2026",
                                                         "Amended LYNN CITY COUNCIL MEETING Novemeber 24, 2026"]


def test_each_boards_library_is_kept_its_own_number_of_days():
    kept = {fetch_civiclive_meetings.kept_for(f"{INDEX}/{b}").days for b in BOARDS + ("assessors", "planning_board")}
    assert kept <= {5, 6, 7} and len(kept) > 1



def test_a_folder_of_years_named_with_a_slash_is_read(config, tmp_path):
    site = FakeSite()
    top = site.answers[contentitems.library(page("school_committee_all"))[0]]
    folder = next(i for i in contentitems.items(top) if i["Name"] == "2026")
    folder["Name"] = "2025/2026"
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert status["errors"] == [] and status["boards"]["school_committee_all"]["meetings"] == 19
    stored = load(tmp_path)["civiclive-2026-12-10-school-committee-all"]
    assert {e["folder"] for e in stored["entries"].values()} == {"2025/2026"}
    # And again, from what the last run kept.
    assert fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)["errors"] == []


def test_an_older_folder_renamed_keeps_its_meetings(config, tmp_path):
    later = datetime(2028, 3, 1, 7, 0, tzinfo=TZ)
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=later)
    site = FakeSite()
    top = site.answers[contentitems.library(page("zoning_board_of_appeals"))[0]]
    next(i for i in contentitems.items(top) if i["Name"] == "2026")["Name"] = "2026 Meetings"
    for day in (9, 10, 20):
        status = fetch_civiclive_meetings.run(config, site, tmp_path, now=later.replace(day=day))
    assert status["absent"] == {}
    zoning = [m for m in load(tmp_path).values() if m["body"] == "Zoning Board of Appeals"]
    assert len(zoning) == 19 and all(m["listed"] for m in zoning)


def test_a_board_renamed_in_pages_keeps_its_meetings_and_committees(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    before = load(tmp_path)
    renamed = lynn(config, pages={"City Council": "Lynn City Council"})
    status = fetch_civiclive_meetings.run(renamed, FakeSite(), tmp_path, now=NOW)
    after = load(tmp_path)
    assert status["meetings_created"] == 0
    council = after["civiclive-2026-01-13-city-council"]
    assert council["body"] == "Lynn City Council" and council["slug"] == before["civiclive-2026-01-13-city-council"]["slug"]
    budget = after["civiclive-2026-05-19-city-council-budget-committee"]
    assert budget["body"] == "Lynn City Council Budget Committee"


def test_minutes_are_the_newest_saved_while_listed(config, tmp_path):
    """A's minutes saved; A taken down and B filed: B is saved; then C filed beside B: C isn't taken for them."""
    answers = folder_answers()
    a = item(answers, "City Council Minutes 4142026")
    folder = next(f for f in answers.values() if any(i is a for i in contentitems.items(f)))
    fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=1))
    b = copy.deepcopy(a)
    b.update(Name="City Council Minutes April 14, 2026", ItemId=999990, DownloadLink=a["DownloadLink"] + "b",
             CreationDate="/Date(1790000000000)/", ModifiedDate="/Date(1790000000000)/")
    folder["d"]["DataObject"] = [i for i in contentitems.items(folder) if i is not a] + [b]
    # A is taken as gone once the library has been read anew twice without it.
    for day in (9, 17):
        fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=day))
    c = copy.deepcopy(b)
    c.update(Name="City Council Minutes April 14, 2026 final", ItemId=999991, DownloadLink=a["DownloadLink"] + "c",
             CreationDate="/Date(1791000000000)/", ModifiedDate="/Date(1791000000000)/")
    folder["d"]["DataObject"].append(c)
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=18))
    meeting = load(tmp_path)["civiclive-2026-04-14-city-council"]
    assert [d["title"] for d in meeting["minutes"]] == ["City Council Minutes 4142026", "City Council Minutes April 14, 2026"]
    assert meeting["minutes_url"].endswith("b")
    assert status["new_minutes_not_replaced"] == [
        "City Council 2026-04-14: City Council Minutes April 14, 2026 final (minutes saved from "
        "'City Council Minutes April 14, 2026')"]


def test_files_read_as_another_boards_are_warned_about_once(config, tmp_path):
    first = fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    again = fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    assert first["new_misfiled"] == first["misfiled"] and again["new_misfiled"] == [] and again["misfiled"]
    assert fetch_civiclive_meetings.warnings(again) == []



def test_a_folder_read_as_a_years_stays_one_when_its_board_is_renamed(config, tmp_path):
    answers = folder_answers()
    top = answers[contentitems.library(page("zoning_board_of_appeals"))[0]]
    next(i for i in contentitems.items(top) if i["Name"] == "2026")["Name"] = "Zoning Board of Appeals 2026"
    fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=1))
    renamed = lynn(config, pages={"Zoning Board of Appeals": "ZBA"})
    for day in range(2, 16):
        status = fetch_civiclive_meetings.run(renamed, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=day))
        assert status["errors"] == [], day
    zoning = [m for m in load(tmp_path).values() if m["source_url"].endswith("zoning_board_of_appeals")
              and m["body"] == "ZBA"]
    assert len(zoning) == 19 and all(m["listed"] for m in zoning)


def test_a_folder_named_with_the_towns_name_and_the_boards_is_a_years():
    folder = {"Type": "content_folder", "Name": "Lynn Planning Board 2026"}
    assert civiclive.year_of(folder, "Planning Board", "Lynn") == 2026
    assert civiclive.year_of(folder, "Planning Board") is None


@pytest.mark.parametrize("name, board", [
    ("No Regular Meeting December 11, 2026", "City Council"),
    ("No Committee of the Whole Meeting December 11, 2026", "City Council"),
    ("No City Council Budget Committee Meeting December 11, 2026", "City Council"),
    ("No ZBA Meeting December 11, 2026", "Zoning Board of Appeals"),
    ("No Parks &amp; Recreation Commission Meeting December 11, 2026", "Park Commission"),
    ("No Meeting December 11, 2026", "No Place for Hate Committee"),
    ("NO LYNN CITY COUNCIL MEETING December 11, 2026", "City Council"),
    ("Lynn No City Council Meeting December 11, 2026", "City Council"),
    ("No Quorum Committee Meeting December 11, 2026", "City Council"),
])
def test_no_and_meeting_cancels(name, board):
    found, why = civiclive.parse_name(name, "2026-12-08T09:00", {}, board, ["Planning Board", "City Council"], None,
                                      "Lynn")
    assert found["status"] == "cancelled", why


def test_a_name_that_starts_with_no_isnt_a_cancellation():
    name = "No Place for Hate Committee Meeting December 11, 2026"
    # Its board's page, or a board `bodies` names.
    found, _ = civiclive.parse_name(name, "2026-12-08T09:00", {}, "No Place for Hate Committee", [], None, "Lynn")
    assert found["status"] == "scheduled"
    bodies = {"bodies": {"No Place for Hate Committee": "No Place for Hate Committee"}}
    found, _ = civiclive.parse_name(name, "2026-12-08T09:00", bodies, "Human Rights Commission", [], None, "Lynn")
    assert found["status"] == "scheduled"
    # Elsewhere, "No ... Meeting" reads as a cancellation.
    found, _ = civiclive.parse_name(name, "2026-12-08T09:00", {}, "Human Rights Commission", [], None, "Lynn")
    assert found["status"] == "cancelled"


def test_minutes_named_no_meeting_dont_stop_a_cancellation(config, tmp_path):
    answers = folder_answers()
    minutes = item(answers, "City Council Minutes 4142026")
    folder = next(f for f in answers.values() if any(i is minutes for i in contentitems.items(f)))
    other = copy.deepcopy(minutes)
    other.update(Name="No Meeting Minutes 5.5.26", ItemId=999980, DownloadLink=minutes["DownloadLink"] + "n")
    folder["d"]["DataObject"].append(other)
    for day in (11, 12, 13):
        fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=day))
        assert load(tmp_path)["civiclive-2026-06-16-city-council"]["status"] == "cancelled", day


@pytest.mark.parametrize("name, board, body", [
    ("City Council Meeting - Assessors Tax Classification Hearing December 11, 2026", "City Council", "City Council"),
    ("City Council Joint Meeting with School Committee December 11, 2026", "City Council", "City Council"),
    ("Board of Assessors - Meeting Agenda December 11, 2026", "Zoning Board of Appeals", "Assessors"),
    ("Lynn Board of Assessors Agenda December 11, 2026", "Zoning Board of Appeals", "Assessors"),
    # What the file is, first and set off by a mark.
    ("Agenda - Board of Health December 11, 2026", "Zoning Board of Appeals", "Board of Health"),
    ("Notice of Meeting - Planning Board December 11, 2026", "Zoning Board of Appeals", "Planning Board"),
    ("Public Hearing - Planning Board December 11, 2026", "Zoning Board of Appeals", "Planning Board"),
    # The page's board's joint meeting with another.
    ("City Council and Board of Health Joint Meeting December 11, 2026", "City Council", "City Council"),
    ("Regular Meeting - City Council and Planning Board December 11, 2026", "Planning Board", "Planning Board"),
    ("Planning Board/City Council Joint Hearing December 11, 2026", "Planning Board", "Planning Board"),
    ("City Council &amp; Planning Board December 11, 2026", "Planning Board", "Planning Board"),
    # A place after another board's name isn't that board.
    ("Meeting Agenda - City Council Chambers December 11, 2026", "Planning Board", "Planning Board"),
    ("Planning Board Hearing - City Council Chambers December 11, 2026", "Planning Board", "Planning Board"),
    # Another board's name, then what the file is: that board's.
    ("Agenda - City Council Special Meeting December 11, 2026", "Planning Board", "City Council"),
])
def test_another_boards_name_moves_a_file_only_at_the_titles_start(name, board, body):
    found, _ = civiclive.parse_name(name, "2026-12-08T09:00", {}, board, ["Assessors", "School Committee", "City Council",
                                                                          "Board of Health", "Planning Board"],
                                    None, "Lynn")
    assert found["body"] == body


def test_a_folder_empty_last_time_too_doesnt_make_the_library_read_anew(config, tmp_path):
    answers = folder_answers()
    for slug, folder_id in (("school_committee_all", 990001), ("health_department", 990002)):
        top = answers[contentitems.library(page(slug))[0]]
        top["d"]["DataObject"].append({"Name": "2027", "Type": "content_folder", "ItemId": folder_id})
    fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=1))
    for day in (2, 3):
        site = FakeSite(copy.deepcopy(answers))
        status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=day))
        # The list, and the folders of 2026 and 2027: no page read again.
        assert status["requests"] == site.request_count == 1 + 3 + (1 + 1) + (3 + 1) + 1
        assert not [u for u in site.urls if u.startswith(INDEX + "/")]


def test_files_gone_from_every_library_at_once_take_nothing_off_until_it_holds_a_week(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    answers = folder_answers()
    for slug in BOARDS:
        for item in contentitems.items(answers[contentitems.library(page(slug))[0]]):
            if item["Name"] in ("2026", "2026 Meetings"):
                answers[str(item["ItemId"])] = {"d": {"DataObject": []}}

    def listed():
        return sum(1 for m in load(tmp_path).values() if m.get("listed", True))

    before = listed()
    # Gone once a library is read anew twice without its files: on day 2 (its folders answer with nothing), and when
    # its kept library is read again, five to seven days on. Then nearly every meeting would go at once.
    for day in range(2, 14):
        status = fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path,
                                              now=NOW.replace(day=day))
        assert listed() == before, day
    assert re.match(rf"\d+ of the {before} meetings listed would be taken off at once", status["cut_short"])
    assert status["cut_short"] in status["errors"]
    # A week after it was first found, it's taken as it is.
    status = fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=14))
    assert status["short_list_accepted"].startswith(f"{before} of the {before} meetings listed have had their files")
    assert status["cut_short"] is None and listed() == 0


def test_a_page_on_the_list_that_never_had_a_library_isnt_a_board(config, tmp_path):
    with_emergency = lynn(config, exclude=["Lynn PAC"])
    status = fetch_civiclive_meetings.run(with_emergency, FakeSite(), tmp_path, now=NOW)
    assert status["errors"] == [] and status["failing"] == {}
    assert status["new_pages_without_library"] == ["Emergency Management"]
    site = FakeSite()
    status = fetch_civiclive_meetings.run(with_emergency, site, tmp_path, now=NOW.replace(day=14))
    assert status["new_pages_without_library"] == [] and status["pages_without_library"] == ["Emergency Management"]
    assert f"{INDEX}/emergency_management_department" not in site.urls



def test_a_library_that_loses_its_years_keeps_its_meetings(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=1))
    # The School Committee's top becomes one "Agendas" folder, holding an "Archive" folder that holds the folders of
    # years as they were: two levels down, not read.
    answers = folder_answers()
    top_id = contentitems.library(page("school_committee_all"))[0]
    answers["880002"] = answers[top_id]
    answers["880001"] = {"d": {"DataObject": [{"Name": "Archive", "Type": "content_folder", "ItemId": 880002}]}}
    answers[top_id] = {"d": {"DataObject": [{"Name": "Agendas", "Type": "content_folder", "ItemId": 880001}]}}
    for day in range(13, 31):
        status = fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=day))
        school = [m for m in load(tmp_path).values() if m["body"] == "School Committee"]
        assert len(school) == 19 and all(m["listed"] for m in school), day
    assert "school_committee_all" in status["no_years"] and status["absent"] == {}


def test_a_pages_number_on_the_site_is_read_from_its_librarys_settings():
    council = contentitems.library(page("city_council"))
    assert civiclive.site_page({"folder": council[0], "settings": council[1]}) == "page 135503"
    # Settings with no PageId: the address they were read from, else the library's folder.
    assert civiclive.site_page({"folder": "1", "settings": '{"ThisRequest": "https://x.gov/cms/One.aspx?portalId=1'
                                                           '\\u0026pageId=136242"}'}) == "page 136242"
    assert civiclive.site_page({"folder": "139685", "settings": '{"InstanceId": "17814"}'}) == "folder 139685"


def renamed_address(site: FakeSite, slug: str, new: str) -> FakeSite:
    """The site, the link to a board's page and the page's address renamed."""
    original = site.get
    index = (FIXTURES / "civiclive_index.html").read_text().replace(f"/{slug}\"", f"/{new}\"")
    assert index != (FIXTURES / "civiclive_index.html").read_text()

    def get(url):
        if url == INDEX:
            return Response(index.encode(), url)
        if url == f"{INDEX}/{new}":
            return Response(page(slug).encode(), url)
        assert url != f"{INDEX}/{slug}"
        return original(url)
    site.get = get
    return site


def test_a_boards_page_whose_address_is_renamed_keeps_its_meetings(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    before = load(tmp_path)
    zoning = {i: m["slug"] for i, m in before.items() if m["body"] == "Zoning Board of Appeals"}
    assert zoning and all(i.endswith("-zoning-board-of-appeals") for i in zoning)
    for day in (14, 15, 16):
        site = renamed_address(FakeSite(), "zoning_board_of_appeals", "zba")
        status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=day))
        after = load(tmp_path)
        # The same meetings, ids and public links; nothing downloaded again, and the board isn't gone.
        assert status["meetings_created"] == 0 and site.downloads() == [], day
        assert {i: after[i]["slug"] for i in zoning} == zoning and all(after[i]["listed"] for i in zoning)
        assert status["vanished"] == [] and status["absent"] == {} and status["errors"] == []
        assert "zoning_board_of_appeals" in status["boards"] and "zba" not in status["boards"]
    assert set(after) == set(before)


def test_ids_made_before_page_ids_was_kept_stay_the_same_when_an_address_is_renamed(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    before = load(tmp_path)
    # A status saved before the pages' numbers were kept.
    path = tmp_path / "meetings" / "civiclive_status.json"
    old = json.loads(path.read_text())
    del old["page_ids"]
    path.write_text(json.dumps(old))
    site = renamed_address(FakeSite(), "zoning_board_of_appeals", "zba")
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=14))
    assert status["meetings_created"] == 0 and site.downloads() == [] and set(load(tmp_path)) == set(before)
    assert status["page_ids"]["page 136282"] == "zoning_board_of_appeals"


def test_a_board_read_with_no_meeting_is_reported_from_the_first_run(config, tmp_path):
    status = fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    # The Assessors' library has nothing in it yet.
    assert status["boards_without_meetings"] == status["new_boards_without_meetings"] == ["Assessors"]
    assert status["boards"]["assessors"]["no_meetings"] == "its library has no folders of years"
    assert "A board with no meeting read from its library: Assessors (its library has no folders of years)" in (
        fetch_civiclive_meetings.warnings(status))
    status = fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW.replace(day=14))
    assert status["boards_without_meetings"] == ["Assessors"] and status["new_boards_without_meetings"] == []
    # A board whose folders of years have no files.
    answers = folder_answers()
    answers["139685"] = {"d": {"DataObject": [{"Name": "2026", "Type": "content_folder", "ItemId": 990001}]}}
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=21))
    assert status["boards"]["assessors"]["no_meetings"] == "no files in its folders of years read this run"


def test_a_board_linked_by_the_sites_number_for_its_page_is_read():
    index = ('<html><head><base href="https://www.lynnma.gov/cms/One.aspx?portalId=109810&amp;pageId=136134" />'
             '</head><body><a href="/cms/One.aspx?portalId=109810&amp;pageId=136134">Municipal Meetings</a>'
             '<a href="/cms/One.aspx?portalId=109810&amp;pageId=135583">Planning Board</a>'
             '<a href="https://cityoflynn.hosted2.civiclive.com/cms/One.aspx?pageId=146641">Meeting Archive</a>'
             '</body></html>')
    # Not the list's own page, nor another host's.
    assert civiclive.boards(index, INDEX) == [
        {"name": "Planning Board", "url": "https://www.lynnma.gov/cms/One.aspx?pageId=135583", "page": "page-135583"}]
    # A list with its boards' pages below it (Lynn's) has links by number in its menu only: not boards.
    below = index.replace("</body>", f'<a href="{INDEX}/city_council">City Council</a></body>')
    assert civiclive.boards(below, INDEX) == [{"name": "City Council", "url": f"{INDEX}/city_council",
                                               "page": "city_council"}]
    # The list's own number from its form, with no <base>.
    form = index.replace('<base href="https://www.lynnma.gov/cms/One.aspx?portalId=109810&amp;pageId=136134" />',
                         '<form action="./One.aspx?portalId=109810&amp;pageId=136134"></form>')
    assert [b["name"] for b in civiclive.boards(form, INDEX)] == ["Planning Board"]


def test_a_page_linked_at_two_addresses_is_read_once(config, tmp_path):
    zba = f'<a href="{INDEX}/zba">ZBA</a>'

    def site_with(answers=None, first=False):
        site = FakeSite(answers)
        original, index = site.get, (FIXTURES / "civiclive_index.html").read_text()
        index = index.replace("<body>", "<body>" + zba) if first else index.replace("</body>", zba + "</body>")

        def get(url):
            if url == INDEX:
                return Response(index.encode(), url)
            if url == f"{INDEX}/zba":
                return Response(page("zoning_board_of_appeals").encode(), url)
            return original(url)
        site.get = get
        return site

    status = fetch_civiclive_meetings.run(config, site_with(), tmp_path, now=NOW)
    assert status["errors"] == [] and "zba" not in status["boards"]
    assert "ZBA" not in status["boards_without_meetings"]
    assert all(not m["id"].endswith("-zba") for m in load(tmp_path).values())
    # The list's order flips, and a file is deleted: it's taken off all the same.
    answers = folder_answers()
    gone = item(answers, "Zoning Board of Appeals  Meeting and Agenda August 4, 2026")
    for a in answers.values():
        a["d"]["DataObject"] = [i for i in contentitems.items(a) if i["ItemId"] != gone["ItemId"]]
    for day in range(14, 30):
        fetch_civiclive_meetings.run(config, site_with(copy.deepcopy(answers), first=True), tmp_path,
                                     now=NOW.replace(day=day))
    assert all(str(gone["ItemId"]) not in m["entries"] for m in load(tmp_path).values())


def test_an_older_folder_is_read_again_about_monthly(config, tmp_path):
    # 2026's folders, two years on: past REREAD_DAYS, read the first time, then again with their library once a
    # month has gone by, so a file deleted from one is taken off its meeting in about two months.
    later = datetime(2028, 6, 1, 7, 0, tzinfo=TZ)
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=later)
    council = contentitems.library(page("city_council"))[0]
    folders = {i["ItemId"] for i in contentitems.items(folder_answers()[council]) if civiclive.year_of(i)}
    answers = folder_answers()
    gone = item(answers, "City Council Minutes 4142026")
    for a in answers.values():
        a["d"]["DataObject"] = [i for i in contentitems.items(a) if i is not gone and i["ItemId"] != gone["ItemId"]]
    for day in range(2, 30):
        site = FakeSite(copy.deepcopy(answers))
        fetch_civiclive_meetings.run(config, site, tmp_path, now=later.replace(day=day))
        assert not {str(f) for f in folders} & set(site.posted), day
    assert str(gone["ItemId"]) in load(tmp_path)["civiclive-2026-04-14-city-council"]["entries"]
    # Missing on two reads of its folder (ABSENT_RUNS), a month or so apart.
    for month, day in [(m, d) for m in (7, 8) for d in range(1, 16)]:
        fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=later.replace(month=month, day=day))
    assert str(gone["ItemId"]) not in load(tmp_path)["civiclive-2026-04-14-city-council"]["entries"]


@pytest.mark.parametrize("name, committee", [
    ("WAYS &amp; MEANS COMMITTEE MEETING June 2, 2026", "Ways and Means Committee"),
    ("Committee on Finance and Committee on Rules June 2, 2026", "Committee on Finance"),
])
def test_committee_names_typed_in_capitals_or_two_at_once(name, committee):
    assert civiclive.committee_phrase(civiclive.clean(name))[0] == committee


@pytest.mark.parametrize("fails", ["error", "no library"])
def test_a_renamed_page_that_cant_be_read_keeps_its_boards_meetings(config, tmp_path, fails):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    zoning = [i for i, m in load(tmp_path).items() if m["body"] == "Zoning Board of Appeals"]
    for day in range(14, 24):
        site = renamed_address(FakeSite(), "zoning_board_of_appeals", "zba")
        get = site.get

        def broken(url, get=get):
            if url == f"{INDEX}/zba":
                if fails == "error":
                    raise FetchError(f"{url}: HTTP 500", 500)
                return Response(b"<p>Under construction.</p>", url)
            return get(url)
        site.get = broken
        fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=day))
        store = load(tmp_path)
        assert all(store[i]["listed"] for i in zoning), day
    # Read again, it's the same board's, with the same meetings.
    site = renamed_address(FakeSite(), "zoning_board_of_appeals", "zba")
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=24))
    assert status["meetings_created"] == 0 and all(load(tmp_path)[i]["listed"] for i in zoning)


def test_a_renamed_page_whose_settings_lose_its_number_keeps_its_ids(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    before = set(load(tmp_path))
    site = renamed_address(FakeSite(), "zoning_board_of_appeals", "zba")
    get = site.get

    def numberless(url):
        found = get(url)
        if url.endswith("/zba"):
            return Response(re.sub(r'"PageId":"\d+"|pageId=\d+', "", found.text).encode(), url)
        return found
    site.get = numberless
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=14))
    assert status["meetings_created"] == 0 and set(load(tmp_path)) == before and site.downloads() == []


def grouped_library(answers: dict, groups: dict) -> dict:
    """The Assessors' empty library given top folders, each holding folders by name, each of files by name:
    {"Library Board of Trustees": {"2026": ["Library Meeting and Agenda May 13, 2026"]}}."""
    template = item(answers, "City Council Minutes 4142026")
    ids = iter(range(970001, 979999))
    top = []
    for group, folders in groups.items():
        group_id = next(ids)
        top.append({"Name": group, "Type": "content_folder", "ItemId": group_id})
        inner = []
        for folder, files in folders.items():
            folder_id = next(ids)
            inner.append({"Name": folder, "Type": "content_folder", "ItemId": folder_id})
            answers[str(folder_id)] = {"d": {"DataObject": [
                {**template, "Name": name, "ItemId": next(ids), "DownloadLink": f"{template['DownloadLink']}{name[:6]}"}
                for name in files]}}
        answers[str(group_id)] = {"d": {"DataObject": inner}}
    answers["139685"] = {"d": {"DataObject": top}}
    return answers


def test_a_top_folder_holding_folders_of_years_is_its_boards(config, tmp_path):
    # One page for two boards, a folder each, their folders of years in them (Lynn's Library and GAR Trustees').
    answers = grouped_library(folder_answers(), {
        "Library Board of Trustees": {"2026": ["Library Meeting and Agenda May 13, 2026"]},
        "Grand Army of the Republic (GAR)": {"2026": ["Grand Army of the Republic May 19, 2026"],
                                             "Meeting Minutes - Grand Army of the Republic": ["Minutes"]},
        # Folders of the page's board's own, not boards: "Special Meetings", "Trustees".
        "Special Meetings": {"2026": ["Meeting Agenda June 2, 2026"]},
        "Trustees": {"2026": ["Meeting Agenda June 9, 2026"]}})
    # The Assessors' page, as Lynn's Library and GAR Trustees'.
    config = lynn(config, pages={"Assessors": "Library and GAR Trustees"})
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    store = load(tmp_path)
    library = store["civiclive-2026-05-13-assessors-library-board-of-trustees"]
    assert library["body"] == "Library Board of Trustees" and library["slug"] == "2026-05-13-library-board-of-trustees"
    gar = store["civiclive-2026-05-19-assessors-grand-army-of-the-republic-gar"]
    assert gar["body"] == "Grand Army of the Republic (GAR)"
    assert store["civiclive-2026-06-02-assessors"]["body"] == store["civiclive-2026-06-09-assessors"]["body"] == (
        "Library and GAR Trustees")
    # Neither is reported as another board's file, nor the page as one with no meeting; the folder that isn't a
    # year's, in a group, and whose name is the group's board's minutes, is read as that board's (flat).
    assert status["misfiled"] == fetch_civiclive_meetings.run(config, FakeSite(), tmp_path / "x", now=NOW)["misfiled"]
    assert "Library and GAR Trustees" not in status["boards_without_meetings"]
    assert "other_folders" not in status["boards"]["assessors"]
    assert "Library and GAR Trustees: Minutes (no date)" in status["unread"]
    flat = status_of(tmp_path)["libraries"][f"{INDEX}/assessors"]["flat"]
    assert [(f["name"], f["body"], f["kind"]) for f in flat] == [
        ("Grand Army of the Republic (GAR)/Meeting Minutes - Grand Army of the Republic",
         "Grand Army of the Republic (GAR)", "minutes")]


def test_a_top_folder_of_a_kind_holding_folders_of_years_is_the_pages_board(config, tmp_path):
    answers = grouped_library(folder_answers(), {"Minutes": {"2026": ["Assessors Meeting April 14, 2026"]}})
    fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    meeting = load(tmp_path)["civiclive-2026-04-14-assessors"]
    # The page's board's, and minutes, as their folder says.
    assert meeting["body"] == "Assessors" and meeting.get("minutes_url") and not meeting.get("agenda_url")


def test_a_committee_folder_holding_folders_of_years_is_the_committees(config, tmp_path):
    answers = folder_answers()
    council = contentitems.library(page("city_council"))[0]
    ways = next(i for i in contentitems.items(answers[council]) if i["Name"] == "Ways And Means Committee")
    template = item(answers, "City Council Minutes 4142026")
    answers[str(ways["ItemId"])] = {"d": {"DataObject": [{"Name": "2026", "Type": "content_folder", "ItemId": 981001}]}}
    answers["981001"] = {"d": {"DataObject": [{**template, "Name": "Meeting Agenda June 9, 2026", "ItemId": 981002,
                                               "DownloadLink": template["DownloadLink"] + "ways"}]}}
    fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    meeting = load(tmp_path)["civiclive-2026-06-09-city-council-ways-and-means-committee"]
    assert meeting["body"] == "City Council Ways And Means Committee"


def test_a_group_renamed_keeps_its_meetings(config, tmp_path):
    groups = {"Library Board of Trustees": {"2026": ["Library Meeting and Agenda May 13, 2026"]}}
    fetch_civiclive_meetings.run(config, FakeSite(grouped_library(folder_answers(), groups)), tmp_path, now=NOW)
    before = set(load(tmp_path))
    answers = grouped_library(folder_answers(), groups)
    answers["139685"]["d"]["DataObject"][0]["Name"] = "Trustees of the Public Library"
    # Read anew a week on, its library and the group with it.
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=21))
    assert status["meetings_created"] == 0 and set(load(tmp_path)) == before
    assert load(tmp_path)["civiclive-2026-05-13-assessors-library-board-of-trustees"]["listed"]


def test_a_library_kept_before_groups_were_read_is_read_again_for_them(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    before = load(tmp_path)
    # A status from before groups were read: its libraries have no "groups".
    path = tmp_path / "meetings" / "civiclive_status.json"
    old = json.loads(path.read_text())
    for library in old["libraries"].values():
        library.pop("groups", None)
    path.write_text(json.dumps(old))
    answers = grouped_library(folder_answers(), {"Library Board of Trustees": {"2026": ["Library Meeting and Agenda May 13, 2026"]}})
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=14))
    after = load(tmp_path)
    # The next day, not a week on; and the meetings there were are as they were.
    assert status["meetings_created"] == 1 and "civiclive-2026-05-13-assessors-library-board-of-trustees" in after
    assert all(after[i]["slug"] == m["slug"] and after[i].get("agendas") == m.get("agendas") for i, m in before.items())


def test_a_folder_of_a_year_moved_into_a_group_keeps_its_meetings(config, tmp_path):
    answers = grouped_library(folder_answers(), {"Library Board of Trustees": {"2026": ["Meeting Agenda May 13, 2026"]}})
    # First at the top, as the page's board's.
    group = answers["139685"]["d"]["DataObject"][0]
    year = answers[str(group["ItemId"])]["d"]["DataObject"][0]
    answers["139685"] = {"d": {"DataObject": [year]}}
    fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW)
    assert "civiclive-2026-05-13-assessors" in load(tmp_path)
    # Moved into a group: the same meeting.
    answers["139685"] = {"d": {"DataObject": [group]}}
    answers[str(group["ItemId"])] = {"d": {"DataObject": [year]}}
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=21))
    assert status["meetings_created"] == 0 and load(tmp_path)["civiclive-2026-05-13-assessors"]["listed"]


def test_a_group_that_cant_be_read_keeps_its_meetings_and_the_board_is_read(config, tmp_path):
    groups = {"Library Board of Trustees": {"2026": ["Library Meeting and Agenda May 13, 2026"]}}
    fetch_civiclive_meetings.run(config, FakeSite(grouped_library(folder_answers(), groups)), tmp_path, now=NOW)
    answers = grouped_library(folder_answers(), groups)
    group_id = str(answers["139685"]["d"]["DataObject"][0]["ItemId"])
    answers[group_id] = {"d": None}
    for day in (21, 28):
        status = fetch_civiclive_meetings.run(config, FakeSite(copy.deepcopy(answers)), tmp_path, now=NOW.replace(day=day))
        assert "assessors" not in status["failing"]
        assert load(tmp_path)["civiclive-2026-05-13-assessors-library-board-of-trustees"]["listed"]


def flat_library(answers: dict, folders: dict) -> dict:
    """The Assessors' empty library given top folders, each holding files by name and no folders:
    {"MEETING MINUTES": ["Assessors Meeting April 14, 2026"]}."""
    template = item(answers, "City Council Minutes 4142026")
    ids = iter(range(960001, 969999))
    top = []
    for folder, files in folders.items():
        folder_id = next(ids)
        top.append({"Name": folder, "Type": "content_folder", "ItemId": folder_id})
        answers[str(folder_id)] = {"d": {"DataObject": [
            {**template, "Name": name, "ItemId": next(ids), "DownloadLink": f"{template['DownloadLink']}{name[:9]}"}
            for name in files]}}
    answers["139685"] = {"d": {"DataObject": top}}
    return answers


def test_a_boards_folder_of_files_with_no_years_is_read_each_run(config, tmp_path):
    # Lynn's Housing Authority's "MEETING MINUTES", the EDIC's "Redevelopment Authority Board" (another board on the
    # list), and folders of something else beside them.
    folders = {"MEETING MINUTES": ["Assessors Meeting April 14, 2026"],
               "Board of Health": ["Meeting Agenda June 23, 2026", "Board of Health Agenda June 30, 2026"],
               "Assessors Meeting Schedule 2026": ["Meeting Agenda June 9, 2026"],
               "Statement from the Board of Assessors": ["Meeting Agenda June 16, 2026"],
               "Empty Minutes": []}
    status = fetch_civiclive_meetings.run(config, FakeSite(flat_library(folder_answers(), folders)), tmp_path, now=NOW)
    store = load(tmp_path)
    # The page's board's minutes, as the folder says; and the other board's agenda, as that board's.
    minutes = store["civiclive-2026-04-14-assessors"]
    assert minutes["body"] == "Assessors" and minutes.get("minutes_url") and not minutes.get("agenda_url")
    assert store["civiclive-2026-06-23-health-department"]["body"] == "Board of Health"
    # A file there that names the folder's board is that board's, not reported as filed with another board's.
    assert store["civiclive-2026-06-30-health-department"]["body"] == "Board of Health"
    assert not any("June 30, 2026" in n for n in status["misfiled"])
    assert "civiclive-2026-06-09-assessors" not in store and "civiclive-2026-06-16-assessors" not in store
    assert status["boards"]["assessors"]["other_folders"] == [
        "Assessors Meeting Schedule 2026", "Statement from the Board of Assessors", "Empty Minutes"]
    assert "Assessors" not in status["boards_without_meetings"]
    # The next day, with the library kept: the folder is read again, and a file added to it is read.
    answers = flat_library(folder_answers(), folders)
    files = answers["960001"]["d"]["DataObject"]
    files.append({**files[0], "Name": "Assessors Meeting March 10, 2026", "ItemId": 969001,
                  "DownloadLink": files[0]["DownloadLink"] + "may"})
    site = FakeSite(answers)
    status = fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW.replace(day=14))
    assert "960001" in site.posted and "960004" not in site.posted
    assert status["meetings_created"] == 1 and load(tmp_path)["civiclive-2026-03-10-assessors"].get("minutes_url")


def test_a_library_kept_before_folders_with_no_years_were_read_is_read_again_for_them(config, tmp_path):
    fetch_civiclive_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    path = tmp_path / "meetings" / "civiclive_status.json"
    old = json.loads(path.read_text())
    for library in old["libraries"].values():
        library.pop("flat", None)
    path.write_text(json.dumps(old))
    answers = flat_library(folder_answers(), {"Minutes": ["Assessors Meeting April 14, 2026"]})
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW.replace(day=14))
    assert status["meetings_created"] == 1 and "civiclive-2026-04-14-assessors" in load(tmp_path)


@pytest.mark.parametrize("name, board, found", [
    ("MEETING MINUTES", "Housing Authority", ("Housing Authority", "")),
    ("Agendas", "Planning Board", ("Planning Board", "")),
    ("Human Rights Commission", "Human Rights Commission", ("Human Rights Commission", "")),
    ("LHA Minutes", "Housing Authority", ("Housing Authority", "")),
    ("ZBA", "Zoning Board of Appeals", ("Zoning Board of Appeals", "")),
    ("Redevelopment Authority Board", "EDIC", ("Redevelopment Authority Board", "Redevelopment Authority Board")),
    ("Off-Street Parking Agendas", "EDIC", ("Off Street Parking", "Off Street Parking")),
    ("Charter Review Committee", "City Council", ("City Council Charter Review Committee", "Charter Review Committee")),
    ("Meeting Minutes - Grand Army of the Republic", "Grand Army of the Republic (GAR)",
     ("Grand Army of the Republic (GAR)", "")),
    ("GAR Minutes", "Grand Army of the Republic (GAR)", ("Grand Army of the Republic (GAR)", "")),
    ("School Committee Minutes", "City Council", ("School Committee", "School Committee")),
    # Folders of something else.
    ("City Council Meeting Schedule 2026", "City Council", None),
    ("STATEMENT FROM THE LYNN CITY COUNCIL", "City Council", None),
    ("Inauguration Ceremonies - City of Lynn", "City Council", None),
    ("Proposed Ordinances", "City Council Ordinance Committee", None),
    ("Interview Schedule 2023", "School Committee", None),
    ("Special Meetings", "Planning Board", None),
    ("Joint Committee", "City Council", None),
    ("Committee Reports", "City Council", None),
    # Part of a board's name only, or no word for meetings.
    ("Committee Meetings", "Planning Board", None), ("Committee Minutes", "City Council", None),
    ("Council", "City Council", None), ("Documents", "Planning Board", None), ("Archive", "Planning Board", None),
    ("Files", "Planning Board", None),
])
def test_a_folder_with_no_years_is_a_boards_by_its_name(name, board, found):
    others = ["City Council", "EDIC", "Redevelopment Authority Board", "Housing Authority", "Off Street Parking",
              "School Committee"]
    assert civiclive.flat_board(name, board, others, "Lynn") == found


def test_a_folder_with_no_years_is_read_for_its_own_files_only(config, tmp_path):
    # A folder of the page's board's minutes that holds another folder too: that isn't read, each run or ever.
    answers = flat_library(folder_answers(), {"Minutes": ["Assessors Meeting April 14, 2026"]})
    answers["960001"]["d"]["DataObject"].append({"Name": "Old Files", "Type": "content_folder", "ItemId": 968001})
    site = FakeSite(answers)
    fetch_civiclive_meetings.run(config, site, tmp_path, now=NOW)
    assert "civiclive-2026-04-14-assessors" in load(tmp_path) and "968001" not in site.posted


def test_a_groups_folder_with_no_years_is_read_only_when_it_holds_files(config, tmp_path):
    answers = grouped_library(folder_answers(), {
        "Library Board of Trustees": {"2026": ["Library Meeting and Agenda May 13, 2026"], "Minutes": []}})
    config = lynn(config, pages={"Assessors": "Library and GAR Trustees"})
    status = fetch_civiclive_meetings.run(config, FakeSite(answers), tmp_path, now=NOW)
    assert status["boards"]["assessors"]["other_folders"] == ["Library Board of Trustees/Minutes"]
    assert status_of(tmp_path)["libraries"][f"{INDEX}/assessors"]["flat"] == []
