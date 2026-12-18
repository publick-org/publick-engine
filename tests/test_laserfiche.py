"""Every board's agendas and minutes from a town's Laserfiche repository, as Rockport files them on
portal.laserfiche.com. Run offline against the portal's saved answers to its search
(tests/fixtures/laserfiche_*.json, saved 2026-11-29: the first 200 entries named "*Minutes*" and the first
100 named "*Agenda*", the most recently modified first) and its browser check, as it answers a request for
a file (tests/fixtures/laserfiche_browser_check.html); and the town's Agendas page, which links copies of the
agendas on its own website (tests/fixtures/rockport_agendas_page.html, trimmed to those links)."""

import copy
import json
from datetime import datetime, timedelta

import pytest
from conftest import TZ
from fakes import FIXTURES

from pipeline import absences, build_site, fetch_laserfiche_meetings, laserfiche
from pipeline.config import load_config
from pipeline.http import BrowserCheck, FetchError

PORTAL = "https://portal.laserfiche.com/Portal/"
SEARCH = "https://portal.laserfiche.com/Portal/SearchService.aspx/GetSearchListing"
AGENDAS_PAGE = "https://www.rockportma.gov/129/Agendas"
SETTINGS = {
    "portal_url": PORTAL,
    "repository": "r-013b6fdc",
    "page_url": "https://www.rockportma.gov/129/Agendas",
    "source_name": "Town of Rockport",
    "since": "2026-07-01",
    "download": False,
    "bodies": {
        "Select Board": "Select Board",
        "Board of Library Trustees": "Board of Library Trustees",
        "Library Board of Trustees": "Board of Library Trustees",
        "Ad Hoc Water Committee": "Ad Hoc Water Committee",
        "Affordable Housing Trust": "Affordable Housing Trust",
        "Zoning Board of Appeals": "Zoning Board of Appeals",
        "Planning Board": "Planning Board",
        "Council on Aging": "Council on Aging",
        "Finance Committee": "Finance Committee",
        "Conservation Commission": "Conservation Commission",
        "Board of Fire Engineers": "Board of Fire Engineers",
        "School Committee": "School Committee",
    },
}
NOW = datetime(2026, 11, 29, 7, 0, tzinfo=TZ)
# Each search's saved pages, in order.
SAVED = {"*Minutes*": ("laserfiche_minutes_1.json", "laserfiche_minutes_2.json"), "*Agenda*": ("laserfiche_agendas_1.json",)}


def saved_answer(name: str) -> dict:
    """A search's saved pages as one answer: its columns, how many it found, and its results."""
    pages = [json.loads((FIXTURES / page).read_text())["data"] for page in SAVED[name]]
    return {**pages[0], "results": [r for page in pages for r in page["results"]]}


def viewer(entry: str) -> str:
    return f"{PORTAL}DocView.aspx?id={entry}&repo=r-013b6fdc"


class Response:
    def __init__(self, content: bytes, status: int = 200, headers: dict | None = None, url: str = ""):
        self.content, self.status_code, self.headers, self.url = content, status, headers or {}, url
        self.text = content.decode("utf-8", errors="replace")


class JSONResponse(Response):
    def __init__(self, data: dict):
        super().__init__(json.dumps(data).encode(), url=SEARCH)
        self._data = data

    def json(self):
        return self._data


def browser_check(url: str) -> Response:
    """The portal's answer to a request for a file: Cloudflare's check, HTTP 403."""
    return Response((FIXTURES / "laserfiche_browser_check.html").read_bytes(), 403,
                    {"cf-mitigated": "challenge", "server": "cloudflare"}, url)


class FakePortal:
    """Serves each search's saved entries, as many a page as asked for up to `cap` (none past them: the search's
    end), and each file as a distinct PDF; or, with checks, the browser check, and with refuse, a refusal."""

    def __init__(self, checks: bool = False, search_checks: bool = False, refuse: bool = False, cap: int = 100,
                 change=None, viewer_checks: bool = False, pages: int = 2, viewer_after: int | None = None,
                 listed_pages: int | str | None = None):
        """viewer_checks: the viewer answers with the browser check (after viewer_after of its requests, if given);
        pages: each entry's pages in the viewer (0: an electronic file only)."""
        self.checks, self.search_checks, self.refuse, self.cap = checks, search_checks, refuse, cap
        self.viewer_checks, self.pages, self.viewer_after = viewer_checks, pages, viewer_after
        self.viewed, self.blank = [], set()
        self.answers = {name: saved_answer(name) for name in SAVED}
        if change:
            change(self.answers)
        if listed_pages is not None:
            # Each entry's pages as the listing gives them (None: the listing gives none, as some portals' don't).
            for answer in self.answers.values():
                columns = [c["name"] for c in answer["columns"]]
                at = columns.index("PageCount")
                for result in answer["results"]:
                    if result.get("data"):
                        result["data"][at] = "" if listed_pages == "" else str(listed_pages)
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.searches, self.files = [], []
        self.request_count = 0

    def post_json(self, url, body):
        if url.startswith(f"{PORTAL}DocumentService.aspx/"):
            # The viewer's requests: an entry's pages, and a page's text.
            self.request_count += 1
            self.viewed.append((url.rsplit("/", 1)[1], body))
            assert body["repoName"] == "r-013b6fdc"
            if self.viewer_checks and (self.viewer_after is None or len(self.viewed) > self.viewer_after):
                return browser_check(url)
            if url.endswith("/GetBasicDocumentInfo"):
                return JSONResponse({"data": {"id": body["entryId"], "pageCount": self.pages}})
            assert url.endswith("/GetTextHtmlForPage") and body["pageNum"] >= 1
            if body["pageNum"] in self.blank:
                return JSONResponse({"data": {"text": " \r\n"}})
            return JSONResponse({"data": {"text": f"Entry {body['documentId']} page {body['pageNum']}\r\n"
                                                  "Motion to approve the minutes &amp; the warrant. Approved 5-0.\r\n"}})
        assert url == SEARCH and body["repoName"] == "r-013b6fdc" and body["sortColumn"] == "LastModified"
        assert body["searchSyn"].startswith('{LF:Name="') and body["endIdx"] - body["startIdx"] == 100
        self.request_count += 1
        name = body["searchSyn"][len('{LF:Name="'):-2]
        self.searches.append((name, body["startIdx"]))
        if self.search_checks:
            return browser_check(url)
        answer = self.answers[name]
        start = body["startIdx"]
        return JSONResponse({"data": {**answer, "results": answer["results"][start:start + min(self.cap, 100)]}})

    def get(self, url):
        self.request_count += 1
        if url == AGENDAS_PAGE:
            return Response((FIXTURES / "rockport_agendas_page.html").read_bytes(), url=url)
        self.files.append(url)
        if url.startswith("https://www.rockportma.gov/DocumentCenter/View/"):
            return Response(self.pdf + f"\n% {url}\n".encode(), url=url)
        assert url.startswith(f"{PORTAL}ElectronicFile.aspx?docid=") and url.endswith("&repo=r-013b6fdc")
        if self.refuse:
            raise FetchError(f"{url}: HTTP 403", 403)
        return browser_check(url) if self.checks else Response(self.pdf + f"\n% {url}\n".encode(), url=url)


def rockport(config: dict, **changes) -> dict:
    town = copy.deepcopy(config)
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["slug"] = "rockport-ma"
    town["town"].update(name="Rockport", kind="town")
    town["laserfiche_meetings"] = {**copy.deepcopy(SETTINGS), **changes}
    return town


@pytest.fixture
def config():
    return rockport(load_config("gloucester"))


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def status_of(data_dir):
    return json.loads((data_dir / "meetings" / "laserfiche_status.json").read_text())


# ---- An entry's name ----------------------------------------------------------------

@pytest.mark.parametrize("name, expected", [
    ("Meeting Minutes Select Board 10-6-2026 (PDF)", ("minutes", "2026-10-06", "Select Board", None, None)),
    ("Meeting Minutes Rockport Affordable Housing Trust  10-14-2026 (PDF)",
     ("minutes", "2026-10-14", "Affordable Housing Trust", None, None)),
    ("Meeting Minutes Library Board of Trustees 08-12-2026 (PDF)",
     ("minutes", "2026-08-12", "Board of Library Trustees", None, None)),
    ("Select Board Agenda 12-1-26 6pm (PDF)", ("agenda", "2026-12-01", "Select Board", "18:00", "scheduled")),
    ("Affordable Housing Trust Agenda 12-5-26 1030am (PDF)",
     ("agenda", "2026-12-05", "Affordable Housing Trust", "10:30", "scheduled")),
    ("Ad Hoc Water Committee Agenda 11-16-26 4∶30pm (PDF)",
     ("agenda", "2026-11-16", "Ad Hoc Water Committee", "16:30", "scheduled")),
    ("Planning Board Agenda- 4-2-2026 630 pm (PDF)", ("agenda", "2026-04-02", "Planning Board", "18:30", "scheduled")),
    ("Select Board Agenda 11-12-26 9am (PDF) CANCELED", ("agenda", "2026-11-12", "Select Board", "09:00", "cancelled")),
    ("Board of Library Trustees Agenda 11-30-26 6pm REVISED (PDF)",
     ("agenda", "2026-11-30", "Board of Library Trustees", "18:00", "scheduled")),
    ("Planning-Board-Agenda-9-17-2026-630pm (PDF)", ("agenda", "2026-09-17", "Planning Board", "18:30", "scheduled")),
    ("Zoning-Board-of-Appeals-Agenda--9-30-2026-6pm-new-CANCELED-Due-to-unexpected-technical-issue-New-date-and-time-TBD",
     ("agenda", "2026-09-30", "Zoning Board of Appeals", "18:00", "cancelled")),
    ("Conservation-Commission-Agenda-10-7-26-630pm-PDF AMENDED",
     ("agenda", "2026-10-07", "Conservation Commission", "18:30", "scheduled")),
    ("Board of Fire Engineers Agenda 11-4-26 630p (PDF)", ("agenda", "2026-11-04", "Board of Fire Engineers", "18:30", "scheduled")),
    ("School Committee Posting 11 18-2026 7pm (PDF)", ("agenda", "2026-11-18", "School Committee", "19:00", "scheduled")),
    ("School Committee Posting 7pm 01 22 2025 (PDF)", ("agenda", "2025-01-22", "School Committee", "19:00", "scheduled")),
    ("Zoning Board of Appeals Sep 30 2020 Minutes (PDF)", ("minutes", "2020-09-30", "Zoning Board of Appeals", None, None)),
    # Spaces for dashes, and a two-digit year: before the time, after it, or before a status.
    ("School Committee Posting 3 4 26 7pm (PDF)", ("agenda", "2026-03-04", "School Committee", "19:00", "scheduled")),
    ("School Committee Posting 9 16 26 730pm (PDF)", ("agenda", "2026-09-16", "School Committee", "19:30", "scheduled")),
    ("School Committee Posting 9am 8 17 26 (PDF)", ("agenda", "2026-08-17", "School Committee", "09:00", "scheduled")),
    ("School Committee Posting 7pm 12 17 25 (PDF)", ("agenda", "2025-12-17", "School Committee", "19:00", "scheduled")),
    ("Select Board Agenda 3 4 26 CANCELED", ("agenda", "2026-03-04", "Select Board", None, "cancelled")),
    ("Select Board Minutes 3 4 26 - Revised (PDF)", ("minutes", "2026-03-04", "Select Board", None, None)),
])
def test_an_entrys_meeting_from_its_name(name, expected):
    found = laserfiche.parse_entry({"name": name}, SETTINGS)
    assert (found["kind"], found["date"], found["body"], found["start_time"], found["status"]) == expected


def test_a_date_written_with_spaces():
    found = laserfiche.parse_entry({"name": "Historical Commission Agenda 9 24 2026 4pm (PDF)"},
                                   {**SETTINGS, "bodies": {"Historical Commission": "Historical Commission"}})
    assert (found["date"], found["start_time"]) == ("2026-09-24", "16:00")
    # A lot's number and a date's figures aren't taken for a date.
    assert laserfiche.plain("Map 31 Lot 1-16 Stormwater Application 9-23-2025") == "Map 31 Lot 1-16 Stormwater Application 9-23-2025"
    # Nor three short figures with a two-digit year anywhere but right after the name's kind or its time:
    # a ward's, a lot's, an item's or a room's numbers, even before a time or the file's type.
    for name in ("Map 31 Lot 1 16 26 Stormwater Application 9-23-2025", "Item 4 5 26 Agenda", "Ward 3 11 5 26 (PDF)",
                 "Zoning Board Minutes Map 31 Lot 1 16 26 (PDF)", "Planning Board Agenda Map 12 Lot 4 5 26 7pm",
                 "Agenda Item 4 5 26 7pm", "Minutes Room 11 5 26 7pm", "Agenda 3 4 26 1 2"):
        assert laserfiche.plain(name) == name, name
    assert laserfiche.parse_entry({"name": "Select Board Agenda Ward 3 11 5 26 (PDF)"}, SETTINGS) is None


@pytest.mark.parametrize("name", [
    "Meeting Minutes Cultural Council 08-27-2026 (PDF)",   # no board in bodies
    "School Committee Posting 11/18 7pm (PDF)",              # no year
    "Tuna Wharf Rd- Map 36 Lot 36- Stormwater Application- 9-23-2025",   # neither agenda nor minutes
])
def test_a_name_without_a_board_date_or_kind_is_no_meeting(name):
    assert laserfiche.parse_entry({"name": name}, SETTINGS) is None


def test_what_a_name_says_of_its_board():
    assert laserfiche.board_words("Meeting Minutes Rockport Affordable Housing Trust  10-14-2026 (PDF)") == \
        "Rockport Affordable Housing Trust"
    assert laserfiche.board_words("Rights of Way Committee Agenda 11-18-2026 7pm (PDF)") == "Rights of Way Committee"
    # A dash or two of the name's own is kept: only a name with dashes for its spaces is read with spaces.
    assert laserfiche.plain("Meeting Minutes Government & By-Law Committee 07-27-2026") == \
        "Meeting Minutes Government & By-Law Committee 07-27-2026"


def test_a_search_answers_entries_most_recently_modified_first():
    found, returned, total = laserfiche.entries(json.loads((FIXTURES / "laserfiche_minutes_1.json").read_text()))
    assert total == 3143 and returned == len(found) == 100
    assert found[0] == {"id": "372328", "name": "Meeting Minutes Board of Registrars 04-08-2026 (PDF)",
                        "extension": "pdf", "pages": 4, "created": "2026-11-24T19:12:46", "modified": "2026-11-24T19:12:48"}
    assert [e["modified"] for e in found] == sorted((e["modified"] for e in found), reverse=True)
    # A folder is counted as a result the page has, but isn't an entry.
    folder = {"data": {"results": [{"entryId": 1, "name": "2026", "isEdoc": False}], "hitCount": 1}}
    assert laserfiche.entries(folder) == ([], 1, 1)
    with pytest.raises(ValueError, match="parameter is invalid"):
        laserfiche.entries({"data": {"failed": True, "errMsg": "The search parameter is invalid. [9245]"}})


def test_addresses():
    assert laserfiche.viewer_url(SETTINGS, "369129") == viewer("369129")
    assert laserfiche.file_url(SETTINGS, "369129") == f"{PORTAL}ElectronicFile.aspx?docid=369129&repo=r-013b6fdc"
    assert laserfiche.search_body(SETTINGS, "Meeting Minutes*", 100)["searchSyn"] == '{LF:Name="Meeting Minutes*"}'
    page = ('<a href="https://portal.laserfiche.com/Portal/Browse.aspx?id=170445&amp;repo=r-013b6fdc">Minutes</a>'
            '<a href="https://portal.laserfiche.com/Portal/Welcome.aspx?repo=r-013b6fdc&amp;preview=yVrXbg3">Minutes</a>')
    assert laserfiche.links_on(page) == [(PORTAL, "r-013b6fdc")]


@pytest.mark.parametrize("change, message", [
    ({"repository": ""}, "needs repository"),
    ({"page_url": ""}, "needs page_url"),
    ({"portal_url": "https://portal.laserfiche.com/"}, "portal_url must be"),
    ({"repository": "r 013"}, "repository must be"),
    ({"since": "July"}, "since must be a date"),
    ({"names": ['Name="x"']}, "names must be"),
    ({"names": []}, "names must be"),
    ({"bodies": {}, "body": None}, "needs bodies, body, or both"),
    ({"exclude_pattern": "("}, "isn't a regular expression"),
    ({"max_pages_per_run": 0}, "max_pages_per_run must be"),
    ({"download": "no"}, "download must be true or false"),
    ({"copies_from": "https://www.rockportma.gov/129/Agendas"}, "copies_from must be a list"),
    ({"copies_from": ["www.rockportma.gov/129/Agendas"]}, "copies_from must be a list"),
])
def test_check(change, message):
    with pytest.raises(SystemExit, match=message):
        laserfiche.check({"slug": "rockport-ma", "laserfiche_meetings": {**SETTINGS, **change}})




def test_an_entrys_copy_on_the_towns_website():
    found = laserfiche.copies((FIXTURES / "rockport_agendas_page.html").read_text(), AGENDAS_PAGE)
    base = "https://www.rockportma.gov/DocumentCenter/View/"
    # By its name, whatever its case and punctuation; a revised agenda is its own link.
    assert laserfiche.copy_of("Planning Board Agenda 12-3-2026 630pm (PDF)", found) == \
        base + "6505/Planning-Board-Agenda-12-3-2026-630pm-PDF"
    revised = laserfiche.copy_of("Board of Library Trustees Agenda 11-30-26 6pm REVISED (PDF)", found)
    assert revised.startswith(base) and "REVISED" in revised
    assert revised != laserfiche.copy_of("Board of Library Trustees Agenda 11-30-26 6pm (PDF)", found)
    # Else by its kind, day and board, where the page has one such link, and not where it has two.
    assert laserfiche.copy_of("Planning Board Agenda 12-3-2026 (PDF)", found) == base + "6505/Planning-Board-Agenda-12-3-2026-630pm-PDF"
    assert laserfiche.copy_of("Board of Library Trustees Agenda 11-30-26", found) is None
    # A link off the town's site isn't its copy.
    assert laserfiche.copies('<a href="https://elsewhere.example/a.pdf">Select Board Agenda 12-1-26</a>', AGENDAS_PAGE) == \
        {"names": {}, "meetings": {}}


# ---- Collecting ---------------------------------------------------------------------

def links(store: dict) -> dict:
    """Each meeting's links, to compare two runs' meetings."""
    return {k: (m.get("agenda_url"), m.get("minutes_url"), m.get("status"), m.get("start_time")) for k, m in store.items()}


def test_run_records_each_boards_meetings_linking_their_documents(config, tmp_path):
    client = FakePortal()
    status = fetch_laserfiche_meetings.run(config, client, tmp_path, now=NOW)
    # The first run lists back to a month before `since`: the second page of minutes reaches it; the agendas end.
    assert client.searches == [("*Minutes*", 0), ("*Minutes*", 100), ("*Agenda*", 0), ("*Agenda*", 100)]
    assert client.files == []   # download = false: linked, not saved
    assert status["errors"] == [] and status["downloads_blocked"] is None and status["backlog"] == {}
    store = load(tmp_path)
    minutes = store["laserfiche-2026-10-06-select-board"]
    assert minutes["source"] == "laserfiche" and minutes["source_name"] == "Town of Rockport"
    assert minutes["source_url"] == "https://www.rockportma.gov/129/Agendas"
    assert minutes["minutes_url"] == viewer("369129") and "minutes" not in minutes
    assert minutes["title"] == "Select Board Meeting" and minutes["status"] == "scheduled"
    # A cancelled meeting's agenda, filed with "CANCELED" in its name.
    cancelled = store["laserfiche-2026-11-12-select-board"]
    assert cancelled["status"] == "cancelled" and cancelled["agenda_url"] == viewer("369918")
    assert cancelled["start_time"] == "09:00"
    # A revised agenda: the newest filed is linked; both are the one meeting's.
    trustees = store["laserfiche-2026-11-30-board-of-library-trustees"]
    assert trustees["agenda_url"] == trustees["documents_url"] == viewer("372396")
    assert set(trustees["entries"]) == {"372396", "370578"} and trustees["start_time"] == "18:00"
    # One board under two names.
    assert store["laserfiche-2026-08-12-board-of-library-trustees"]["minutes_url"] == viewer("365141")
    # Meetings before `since` aren't recorded, though their minutes were filed this fall.
    assert not any(m["date"] < "2026-07-01" for m in store.values())
    # Agendas are read before minutes: no meeting's time or status is a change from one first known by its minutes.
    # A change is the town's: an agenda filed again, cancelled ("Select Board Agenda 09-22-26 6pm (PDF) CANCELED").
    changes = [(m["id"], h["field"], h["old"], h["new"]) for m in store.values() for h in m.get("history", [])]
    assert changes == [("laserfiche-2026-09-22-select-board", "status", "scheduled", "cancelled")]
    # Boards bodies doesn't name, of meetings from `since` on; not the Board of Registrars', of April.
    assert {"Cultural Council", "Historical Commission", "TSIA"} <= set(status["unrecognized"])
    assert "Board of Registrars" not in status["unrecognized"] and status["new_unrecognized"] == status["unrecognized"]
    assert status["newest_modified"] == "2026-11-25T16:24:59" and status["meetings_created"] == len(store)


def test_a_portal_that_gives_fewer_entries_a_page_is_read_as_far(config, tmp_path):
    fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path / "a", now=NOW)
    client = FakePortal(cap=25)
    fetch_laserfiche_meetings.run(config, client, tmp_path / "b", now=NOW)
    # Each page asked for from where the last ended, not 100 on.
    assert [start for name, start in client.searches if name == "*Agenda*"] == [0, 25, 50, 75, 100]
    assert links(load(tmp_path / "b")) == links(load(tmp_path / "a"))


def test_a_second_run_lists_only_what_was_modified_since(config, tmp_path):
    fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path, now=NOW)
    before = load(tmp_path)
    again = FakePortal()
    status = fetch_laserfiche_meetings.run(config, again, tmp_path, now=NOW + timedelta(days=1))
    # From two days before the newest modified entry seen: the first page of each reaches it.
    assert again.searches == [("*Minutes*", 0), ("*Agenda*", 0)]
    assert status["meetings_created"] == 0 and status["new_unrecognized"] == []
    assert load(tmp_path) == {k: {**m, "last_seen": m["last_seen"]} for k, m in before.items()} or \
        {k: m.get("history") for k, m in load(tmp_path).items()} == {k: m.get("history") for k, m in before.items()}


def test_an_entry_renamed_is_read_again(config, tmp_path):
    fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path, now=NOW)

    def cancel(answers):
        # The clerk adds "CANCELED" to an agenda filed weeks ago: it's modified, so listed first.
        results = answers["*Agenda*"]["results"]
        entry = next(r for r in results if r["entryId"] == 370252)
        entry["name"] = entry["data"][0] = "Select Board Agenda 11-17-26 6pm (PDF) CANCELED"
        entry["data"][4] = "11/29/2026 6:00:00 AM"
        results.remove(entry)
        results.insert(0, entry)

    fetch_laserfiche_meetings.run(config, FakePortal(change=cancel), tmp_path, now=NOW + timedelta(hours=1))
    meeting = load(tmp_path)["laserfiche-2026-11-17-select-board"]
    assert meeting["status"] == "cancelled"
    assert [(h["field"], h["old"], h["new"]) for h in meeting["history"]] == [("status", "scheduled", "cancelled")]


def test_a_listing_cut_short_goes_on_where_it_stopped(config, tmp_path):
    whole = tmp_path / "whole"
    fetch_laserfiche_meetings.run(config, FakePortal(), whole, now=NOW)
    status = fetch_laserfiche_meetings.run(rockport(config, max_pages_per_run=1), FakePortal(), tmp_path, now=NOW)
    assert any("max_pages_per_run" in e for e in status["errors"])
    assert status["backlog"]["*Minutes*"] == {"offset": 100, "cutoff": "2026-05-31"}
    # The next run reads what's new, then goes on from a little before where the last stopped, to where it was to stop.
    client = FakePortal()
    # Two pages of minutes, and three of agendas: the saved agendas end at 100 entries, as their search doesn't.
    status = fetch_laserfiche_meetings.run(rockport(config, max_pages_per_run=3), client, tmp_path, now=NOW)
    assert ("*Minutes*", 90) in client.searches and status["backlog"] == {} and status["errors"] == []
    assert links(load(tmp_path)) == links(load(whole))


def test_a_board_added_to_bodies_takes_in_its_entries_filed_before(config, tmp_path):
    status = fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path, now=NOW)
    assert "Historical Commission" in status["unrecognized"]
    bodies = {**SETTINGS["bodies"], "Historical Commission": "Historical Commission"}
    status = fetch_laserfiche_meetings.run(rockport(config, bodies=bodies), FakePortal(), tmp_path,
                                           now=NOW + timedelta(days=1))
    assert "Historical Commission" not in status["unrecognized"]
    commission = [m for m in load(tmp_path).values() if m["body"] == "Historical Commission"]
    # Its agendas and minutes of the fall, filed before the newest the last run saw.
    assert len(commission) >= 3 and status["meetings_created"] == len(commission)


def entry(entry_id: str, name: str, created: str) -> dict:
    return {"id": entry_id, "name": name, "extension": "pdf", "created": created, "modified": created}


def put(store, entry_id, name, created="2026-11-10T10:00:00"):
    e = entry(entry_id, name, created)
    return fetch_laserfiche_meetings.record(store, laserfiche.parse_entry(e, SETTINGS), e, SETTINGS, NOW.isoformat())[0]


def test_two_meetings_of_a_board_on_one_day_are_kept_apart():
    store = {}
    morning = put(store, "1", "Select Board Agenda 11-20-26 930am (PDF)")
    evening = put(store, "2", "Select Board Agenda 11-20-26 6pm (PDF)")
    assert morning["id"] == "laserfiche-2026-11-20-select-board" and evening["id"] == "laserfiche-2026-11-20-select-board-1800"
    assert (morning["start_time"], evening["start_time"]) == ("09:30", "18:00") and not morning.get("history")
    # Minutes giving a time are that meeting's; an agenda revised to a new time is the meeting's, a change.
    assert put(store, "3", "Meeting Minutes Select Board 11-20-2026 6pm (PDF)") is evening
    moved = put(store, "4", "Select Board Agenda 11-20-26 10am REVISED (PDF)", "2026-11-11T10:00:00")
    assert moved is morning and morning["start_time"] == "10:00"
    assert [(h["field"], h["new"]) for h in morning["history"]] == [("start_time", "10:00")]


def test_an_executive_sessions_minutes_are_linked_not_taken_for_the_meetings():
    store = {}
    put(store, "1", "Meeting Minutes Select Board 10-6-2026 (PDF)")
    meeting = put(store, "2", "Meeting Minutes Select Board 10-6-2026 Executive Session (PDF)", "2026-11-12T10:00:00")
    assert meeting["minutes_url"] == viewer("1")
    assert meeting["links"] == [{"url": viewer("2"), "text": "Meeting Minutes Select Board 10-6-2026 Executive Session (PDF)"}]


def test_an_entry_renamed_to_another_meeting_moves_off_the_first():
    store = {}
    first = put(store, "400", "Select Board Agenda 11-17-26 6pm (PDF)")
    second = put(store, "400", "Select Board Agenda 11-18-26 6pm (PDF)", "2026-11-12T10:00:00")
    assert second is not first and first["entries"] == {} and first["listed"] is False
    assert second["agenda_url"] == viewer("400")


def test_with_download_each_meetings_agenda_and_minutes_are_saved(config, tmp_path):
    client = FakePortal()
    status = fetch_laserfiche_meetings.run(rockport(config, download=True, max_documents_per_run=5), client, tmp_path,
                                           now=NOW)
    assert status["documents_added"] == 5 == len(client.files) and status["documents_waiting"] > 0
    assert status["errors"] == []
    store = load(tmp_path)
    saved = [d for m in store.values() for field in ("agendas", "minutes") for d in m.get(field, [])]
    assert len(saved) == 5 and all(d["has_text"] and d["source_url"].startswith(f"{PORTAL}DocView.aspx") for d in saved)
    # Newest meeting first; the cancelled meeting's agenda isn't asked for.
    assert not any("docid=369918" in url for url in client.files)
    doc = store["laserfiche-2026-12-05-affordable-housing-trust"]["agendas"][0]
    assert doc["entry_id"] == "372532" and doc["posted"] == "2026-11-25T15:23:32"
    assert doc["posted_on"] == "the Town of Rockport Laserfiche portal"
    assert (tmp_path / "meetings" / "agendas" / doc["file"]).exists()
    # The next run saves the next five, not those again.
    again = FakePortal()
    fetch_laserfiche_meetings.run(rockport(config, download=True, max_documents_per_run=5), again, tmp_path, now=NOW)
    assert len(again.files) == 5 and not set(again.files) & set(client.files)


def test_a_refused_download_stops_the_runs_downloads(config, tmp_path):
    town = rockport(config, download=True, max_documents_per_run=5)
    client = FakePortal(refuse=True)
    status = fetch_laserfiche_meetings.run(town, client, tmp_path, now=NOW)
    assert len(client.files) == 1 and status["documents_added"] == 0 and "HTTP 403" in status["errors"][0]
    assert status["documents_waiting"] > 0 and status["downloads_blocked"] is None
    # Tried on the next runs, FILE_TRIES in all, then left linked.
    for day in (1, 2, 3):
        status = fetch_laserfiche_meetings.run(town, FakePortal(refuse=True), tmp_path, now=NOW + timedelta(days=day))
    first = client.files[0]
    # The file that failed each time is kept with its tries, for the run record.
    assert status["failed_files"][first]["tries"] == fetch_laserfiche_meetings.FILE_TRIES
    later = FakePortal()
    fetch_laserfiche_meetings.run(town, later, tmp_path, now=NOW + timedelta(days=4))
    assert first not in later.files and later.files


def test_a_browser_check_on_a_download_is_never_worked_around(config, tmp_path):
    town = rockport(config, download=True)
    client = FakePortal(checks=True)
    status = fetch_laserfiche_meetings.run(town, client, tmp_path, now=NOW)
    # One file asked for, and no other once it's answered with a check: the meetings are recorded, linked.
    assert len(client.files) == 1 and status["documents_added"] == 0
    assert status["downloads_blocked"]["until"] == "2026-12-29" and "never worked around" in status["errors"][0]
    assert load(tmp_path)["laserfiche-2026-10-06-select-board"]["minutes_url"] == viewer("369129")
    # Nothing is asked for again for 30 days; then one file is, to see whether the portal still checks.
    later = FakePortal(checks=True)
    assert fetch_laserfiche_meetings.run(town, later, tmp_path, now=NOW + timedelta(days=1))["downloads_blocked"]
    assert later.files == []
    then = FakePortal()
    status = fetch_laserfiche_meetings.run(town, then, tmp_path, now=NOW + timedelta(days=30))
    assert status["downloads_blocked"] is None and status["documents_added"] > 0


def test_agendas_the_portal_wont_give_are_saved_from_the_towns_website(config, tmp_path):
    client = FakePortal()
    status = fetch_laserfiche_meetings.run(rockport(config, copies_from=[AGENDAS_PAGE]), client, tmp_path, now=NOW)
    # download = false: nothing asked of the portal, the town's copies instead; its minutes have none, and are linked.
    assert client.files and all(u.startswith("https://www.rockportma.gov/DocumentCenter/View/") for u in client.files)
    assert status["errors"] == [] and status["documents_added"] == len(client.files)
    store = load(tmp_path)
    planning = store["laserfiche-2026-12-03-planning-board"]["agendas"][0]
    assert planning["source_url"] == "https://www.rockportma.gov/DocumentCenter/View/6505/Planning-Board-Agenda-12-3-2026-630pm-PDF"
    assert planning["copy_of"] == viewer("372539") and planning["entry_id"] == "372539"
    assert planning["posted_on"] == "the Town of Rockport website" and planning["has_text"]
    # The newest filed agenda's copy: the revised one.
    trustees = store["laserfiche-2026-11-30-board-of-library-trustees"]["agendas"]
    assert len(trustees) == 1 and "REVISED" in trustees[0]["source_url"]
    assert not any(m.get("minutes") for m in store.values())
    # The next run asks for none of them again.
    again = FakePortal()
    fetch_laserfiche_meetings.run(rockport(config, copies_from=[AGENDAS_PAGE]), again, tmp_path, now=NOW + timedelta(days=1))
    assert again.files == []


def test_after_a_browser_check_the_towns_copies_are_saved_instead(config, tmp_path):
    client = FakePortal(checks=True)
    status = fetch_laserfiche_meetings.run(rockport(config, download=True, copies_from=[AGENDAS_PAGE]), client, tmp_path,
                                           now=NOW)
    portal = [u for u in client.files if u.startswith(PORTAL)]
    assert len(portal) == 1 and status["downloads_blocked"]
    assert status["documents_added"] == len(client.files) - 1 > 0


def test_a_browser_check_on_the_search_stops_the_run(config, tmp_path):
    with pytest.raises(BrowserCheck, match="browser check"):
        fetch_laserfiche_meetings.run(config, FakePortal(search_checks=True), tmp_path, now=NOW)


def test_minutes_are_linked_or_awaited_on_the_towns_records_portal(config, tmp_path):
    fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path, now=NOW)
    store = load(tmp_path)
    today = NOW.date()
    linked = {**store["laserfiche-2026-10-06-select-board"], "listings": [store["laserfiche-2026-10-06-select-board"]]}
    # download = false: the portal's copy is all there is.
    assert absences.minutes_gap(config, linked, today) == {"reason": "linked", "url": viewer("369129"), "copies": False}
    assert "copies" not in absences.minutes_gap(rockport(config, download=True), linked, today)
    agenda_only = {**store["laserfiche-2026-11-17-select-board"], "listings": [store["laserfiche-2026-11-17-select-board"]]}
    assert absences.minutes_gap(config, agenda_only, today) == {
        "reason": "not_posted", "source": "laserfiche", "url": "https://www.rockportma.gov/129/Agendas",
        "name": "Town of Rockport"}


# ---- Site ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def rockport_site(tmp_path_factory):
    town = rockport(load_config("gloucester"))
    town["sections"] = [s for s in town["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "storage"):
        town.pop(table, None)
    town["laserfiche_meetings"]["copies_from"] = [AGENDAS_PAGE]
    data_dir = tmp_path_factory.mktemp("rockport-data")
    fetch_laserfiche_meetings.run(town, FakePortal(), data_dir, now=NOW)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        out = tmp_path_factory.mktemp("rockport") / "site"
        build_site.build("rockport-ma", out, data_dir=data_dir, now=NOW)
    return out


def read(site, path: str) -> str:
    """A page's text, as a reader reads it."""
    import html
    import re
    page = (site / path / "index.html").read_text()
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page.replace("(opens in new tab)", ""))).split())


def test_site_links_the_minutes_on_the_portal(rockport_site):
    assert viewer("369129").replace("&", "&amp;") in (rockport_site / "meetings/2026-10-06-select-board/index.html").read_text()
    page = read(rockport_site, "meetings/2026-10-06-select-board")
    assert "The minutes are posted on the town's records portal" in page
    assert "The portal doesn't let this site download a copy, so they aren't summarized here" in page
    # Where it's listed, the portal, in the row of its sources under "About this page".
    assert "Town page linking its records portal" in page[page.index("About this page"):]
    # Its agenda saved from the town's website; one the website has no copy of is linked on the portal.
    assert "Agenda (PDF)" in page and "Saved cop" in page
    assert "on the Town of Rockport calendar" not in page and "Not listed on" not in page and "town website" not in page
    linked = read(rockport_site, "meetings/2026-10-13-council-on-aging")
    assert "A copy of the agenda wasn't saved here. It is on the town's records portal" in linked
    waiting = read(rockport_site, "meetings/2026-11-17-select-board")
    assert "Minutes haven't been posted on the town's records portal yet" in waiting


def test_an_entrys_file_from_its_viewers_address():
    assert laserfiche.file_url_of("https://portal.laserfiche.com/Portal/DocView.aspx?id=373817&repo=r-013b6fdc") == \
        "https://portal.laserfiche.com/Portal/ElectronicFile.aspx?docid=373817&repo=r-013b6fdc"
    assert laserfiche.file_url_of("https://records.town.example/WebLink/DocView.aspx?id=12&dbid=0&repo=Town") == \
        "https://records.town.example/WebLink/ElectronicFile.aspx?docid=12&repo=Town&dbid=0"
    for other in ("https://portal.laserfiche.com/Portal/Browse.aspx?id=1&repo=r-1",
                  "https://portal.laserfiche.com/Portal/DocView.aspx?id=x&repo=r-1",
                  "https://portal.laserfiche.com/Portal/DocView.aspx?id=1",
                  "https://city.example/a.pdf"):
        assert laserfiche.file_url_of(other) is None


# ---- The viewer's text (viewer_text) ---------------------------------------------------

def viewer_town(config, **changes):
    return rockport(config, viewer_text=True, **changes)


def test_with_viewer_text_what_the_portal_wont_give_is_saved_from_its_viewers_text(config, tmp_path):
    from pypdf import PdfReader
    client = FakePortal(listed_pages=2)
    status = fetch_laserfiche_meetings.run(viewer_town(config), client, tmp_path, now=NOW)
    # Never the portal's download; each page's text, as the viewer asks, the listing having given the pages.
    assert not any(u.startswith(PORTAL) for u in client.files)
    asked = [name for name, _ in client.viewed]
    assert set(asked) == {"GetTextHtmlForPage"} and status["errors"] == []
    assert status["documents_added"] == len(asked) // 2
    minutes = load(tmp_path)["laserfiche-2026-10-06-select-board"]["minutes"][0]
    assert minutes["source_url"] == viewer("369129") and minutes["entry_id"] == "369129"
    assert minutes["converted_from"] == "laserfiche-text" and minutes["posted_on"] == "the Town of Rockport Laserfiche portal"
    assert minutes["pages_without_text"] == 0
    pdf = PdfReader(tmp_path / "meetings" / "minutes" / minutes["file"])
    # A page for each of the entry's, with its text.
    assert len(pdf.pages) == 2 and "Entry 369129 page 2" in pdf.pages[1].extract_text()
    assert "minutes & the warrant" in pdf.pages[0].extract_text()
    # The next run reads none of them again: only those past the run's limit (max_documents_per_run).
    first = {body["documentId"] for _, body in client.viewed}
    again = FakePortal(listed_pages=2)
    fetch_laserfiche_meetings.run(viewer_town(config), again, tmp_path, now=NOW + timedelta(days=1))
    assert not first & {body["documentId"] for _, body in again.viewed}


def test_where_the_listing_gives_no_pages_the_viewer_is_asked(config, tmp_path):
    client = FakePortal(listed_pages="", pages=2)
    fetch_laserfiche_meetings.run(viewer_town(config, max_documents_per_run=1), client, tmp_path, now=NOW)
    assert [name for name, _ in client.viewed] == ["GetBasicDocumentInfo", "GetTextHtmlForPage", "GetTextHtmlForPage"]


def test_an_entry_with_no_pages_or_too_many_is_linked_only_and_says_why(config, tmp_path):
    client = FakePortal(listed_pages=0)
    status = fetch_laserfiche_meetings.run(viewer_town(config), client, tmp_path, now=NOW)
    assert client.viewed == [] and status["documents_added"] == 0
    assert set(status["viewer_linked_only"].values()) == {"no pages in the viewer (an electronic file only)"}
    # Not asked for again while the entry is unchanged.
    again = FakePortal(listed_pages=0)
    status = fetch_laserfiche_meetings.run(viewer_town(config), again, tmp_path / "x", now=NOW)
    many = FakePortal(listed_pages=101)
    status = fetch_laserfiche_meetings.run(viewer_town(config), many, tmp_path / "y", now=NOW)
    assert many.viewed == [] and "101 pages, over the 100" in next(iter(status["viewer_linked_only"].values()))


def test_the_viewers_requests_a_run_are_limited(config, tmp_path):
    client = FakePortal(listed_pages=4)
    status = fetch_laserfiche_meetings.run(viewer_town(config, viewer_requests_per_run=10), client, tmp_path, now=NOW)
    # Two entries of four pages each; a third would be past ten requests, and waits, as every later one does.
    assert len(client.viewed) == 8 and status["documents_added"] == 2 and status["documents_waiting"] > 0
    assert any("viewer_requests_per_run" in e for e in status["errors"])
    later = FakePortal(listed_pages=4)
    fetch_laserfiche_meetings.run(viewer_town(config, viewer_requests_per_run=10), later, tmp_path, now=NOW + timedelta(days=1))
    assert not {b["documentId"] for _, b in client.viewed} & {b["documentId"] for _, b in later.viewed}


def test_what_an_entry_of_unknown_pages_didnt_take_is_the_runs_again(config, tmp_path):
    # Each entry is set aside the most it could take (its page count and 100 pages), and given back what it didn't:
    # 3 requests each, so 110 reads four (110, 107, 104, 101) and not just one.
    client = FakePortal(listed_pages="", pages=2)
    status = fetch_laserfiche_meetings.run(viewer_town(config, viewer_requests_per_run=110), client, tmp_path, now=NOW)
    assert len(client.viewed) == 12 and status["documents_added"] == 4
    assert any("viewer_requests_per_run" in e for e in status["errors"])
    # The pages it found are kept with the entry.
    entries = [e for m in load(tmp_path).values() for e in m["entries"].values() if e.get("pages") == 2]
    assert len(entries) == 4
    # One the viewer says has no pages takes only the request for its count.
    none = FakePortal(listed_pages="", pages=0)
    status = fetch_laserfiche_meetings.run(viewer_town(config, viewer_requests_per_run=110), none, tmp_path / "x", now=NOW)
    assert status["documents_added"] == 0 and len(none.viewed) == 10
    assert set(name for name, _ in none.viewed) == {"GetBasicDocumentInfo"}


def test_a_page_with_no_text_keeps_its_place_and_says_so(config, tmp_path):
    from pypdf import PdfReader
    client = FakePortal(listed_pages=3)
    client.blank = {2}
    fetch_laserfiche_meetings.run(viewer_town(config, max_documents_per_run=1), client, tmp_path, now=NOW)
    folder, doc = next((folder, d) for m in load(tmp_path).values() for folder in ("agendas", "minutes")
                       for d in m.get(folder, []))
    pdf = PdfReader(tmp_path / "meetings" / folder / doc["file"])
    assert len(pdf.pages) == 3 and "has no text in the portal" in pdf.pages[1].extract_text()
    assert doc["pages_without_text"] == 1


def test_the_same_text_filed_again_is_no_new_version(config, tmp_path):
    from pipeline.documents import LocalDocuments
    storage = LocalDocuments(tmp_path)
    settings = viewer_town(config)["laserfiche_meetings"]
    meeting = {"id": "m", "entries": {"1": {"name": "Minutes 10-6-2026", "modified": "a", "created": "c", "pages": 2},
                                      "2": {"name": "Minutes 10-6-2026 (renamed)", "modified": "b", "created": "c", "pages": 2}},
               "minutes": []}
    counts = {"added": 0, "changed": 0}

    class SameText(FakePortal):
        def post_json(self, url, body):
            return JSONResponse({"data": {"text": f"Page {body['pageNum']}: Motion carried 5-0."}})
    assert fetch_laserfiche_meetings.save_viewer_text(SameText(), meeting, "minutes", "1", storage, settings, "s", counts) is None
    assert fetch_laserfiche_meetings.save_viewer_text(SameText(), meeting, "minutes", "2", storage, settings, "s", counts) is None
    assert counts == {"added": 1, "changed": 0} and len(meeting["minutes"]) == 1
    # The latest is the renamed entry's, so neither is read again.
    assert meeting["minutes"][0]["entry_id"] == "2"


def test_a_browser_check_on_the_viewer_is_never_worked_around(config, tmp_path):
    town = viewer_town(config)
    # A check on an entry's second page: nothing of it is saved, and nothing more is asked of the viewer.
    client = FakePortal(viewer_checks=True, viewer_after=3, listed_pages=2)
    status = fetch_laserfiche_meetings.run(town, client, tmp_path, now=NOW)
    assert len(client.viewed) == 4 and status["documents_added"] == 1
    assert status["viewer_blocked"]["until"] == (NOW.date() + timedelta(days=30)).isoformat()
    assert any("never worked around" in e for e in status["errors"])
    # Nor on the next runs, until the time is up; then one is, to see whether it still checks.
    later = FakePortal(listed_pages=2)
    fetch_laserfiche_meetings.run(town, later, tmp_path, now=NOW + timedelta(days=1))
    assert later.viewed == []
    then = FakePortal(listed_pages=2)
    status = fetch_laserfiche_meetings.run(town, then, tmp_path, now=NOW + timedelta(days=30))
    assert then.viewed and status["viewer_blocked"] is None


def test_viewer_text_is_for_a_portal_that_wont_give_a_file(config):
    with pytest.raises(SystemExit, match="viewer_text is for a portal that won't give a file"):
        laserfiche.check(rockport(config, viewer_text=True, download=True))
    with pytest.raises(SystemExit, match="viewer_text must be true or false"):
        laserfiche.check(rockport(config, viewer_text="yes"))
    with pytest.raises(SystemExit, match="viewer_requests_per_run must be a whole number"):
        laserfiche.check(rockport(config, viewer_text=True, viewer_requests_per_run=0))


def test_the_viewers_page_text_is_read_as_lines():
    # As the portal's viewer answers (Rockport's Select Board minutes of 2026-10-06, its first page's start).
    real = laserfiche.page_text(json.loads((FIXTURES / "laserfiche_page_text.json").read_text()))
    assert real.splitlines()[:3] == ["Select Board October 6, 2026 Page 1 of 6", "", "Select Board"]
    assert "Absent: Laura Evans" in real
    assert laserfiche.page_text({"data": {"text": "A &amp; B<br/>C</p><p>D  \r\n"}}) == "A & B\nC\nD"
    assert laserfiche.page_count({"data": {"pageCount": 6}}) == 6
    for bad in ({}, {"data": {"pageCount": "6"}}, {"data": None}):
        with pytest.raises(ValueError):
            laserfiche.page_count(bad)
    with pytest.raises(ValueError):
        laserfiche.page_text({"data": {}})


def test_each_page_the_viewer_shows_is_a_page_of_the_saved_pdf():
    import io

    from pypdf import PdfReader

    from pipeline import wordfile
    # Pages of long lines, which at the first size run past a page: set smaller, each stays one page.
    page = "\n".join(f"Line {n} of the minutes, with a sentence long enough to wrap across a letter page at eleven points."
                     for n in range(55))
    pdf = PdfReader(io.BytesIO(wordfile.text_pdf([page] * 6, "test", pages=True)))
    assert len(pdf.pages) == 6 and "Line 54" in pdf.pages[5].extract_text()
