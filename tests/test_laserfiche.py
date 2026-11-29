"""Every board's agendas and minutes from a town's Laserfiche repository, as Rockport files them on
portal.laserfiche.com. Run offline against the portal's saved answers to its search
(tests/fixtures/laserfiche_*.json, pages of 25 entries, newest filed first, saved 2026-11-29) and its
browser check, as it answers a request for a file (tests/fixtures/laserfiche_browser_check.html)."""

import copy
import json
from datetime import datetime, timedelta

import pytest
from conftest import TZ
from fakes import FIXTURES

from pipeline import absences, build_site, fetch_laserfiche_meetings, laserfiche
from pipeline.config import load_config

PORTAL = "https://portal.laserfiche.com/Portal/"
SEARCH = "https://portal.laserfiche.com/Portal/SearchService.aspx/GetSearchListing"
SETTINGS = {
    "portal_url": PORTAL,
    "repository": "r-013b6fdc",
    "page_url": "https://www.rockportma.gov/129/Agendas",
    "source_name": "Town of Rockport",
    "since": "2026-07-01",
    "names": ["Meeting Minutes*", "*Agenda*"],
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
    },
}
NOW = datetime(2026, 11, 29, 7, 0, tzinfo=TZ)
# The saved pages of each search, by where they start: a run asks for 100 entries at a time.
PAGES = {
    ("Meeting Minutes*", 0): "laserfiche_minutes_1.json",
    ("Meeting Minutes*", 100): "laserfiche_minutes_2.json",
    ("*Agenda*", 0): "laserfiche_agendas_1.json",
}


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
    """Serves the saved pages of the searches (none past them: the search's end), and each file as a distinct
    PDF, or, with checks, the browser check."""

    def __init__(self, checks: bool = False, search_checks: bool = False):
        self.checks, self.search_checks = checks, search_checks
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.searches, self.files = [], []
        self.request_count = 0

    def post_json(self, url, body):
        assert url == SEARCH and body["repoName"] == "r-013b6fdc" and body["sortColumn"] == "CreationDate"
        assert body["searchSyn"].startswith('{LF:Name="') and body["endIdx"] - body["startIdx"] == 100
        self.request_count += 1
        name = body["searchSyn"][len('{LF:Name="'):-2]
        self.searches.append((name, body["startIdx"]))
        if self.search_checks:
            return browser_check(url)
        page = PAGES.get((name, body["startIdx"]))
        if page is None:
            return JSONResponse({"data": {"failed": False, "results": [], "hitCount": 0}})
        return JSONResponse(json.loads((FIXTURES / page).read_text()))

    def get(self, url):
        self.request_count += 1
        self.files.append(url)
        assert url.startswith(f"{PORTAL}ElectronicFile.aspx?docid=") and url.endswith("&repo=r-013b6fdc")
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
    ("Zoning Board of Appeals Sep 30 2020 Minutes (PDF)", ("minutes", "2020-09-30", "Zoning Board of Appeals", None, None)),
])
def test_an_entrys_meeting_from_its_name(name, expected):
    found = laserfiche.parse_entry({"name": name}, SETTINGS)
    assert (found["kind"], found["date"], found["body"], found["start_time"], found["status"]) == expected


@pytest.mark.parametrize("name", [
    "Meeting Minutes Cultural Council 08-27-2026 (PDF)",   # no board in bodies
    "School Committee Posting 11 18-2026 7pm (PDF)",        # no date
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


def test_a_search_answers_entries_newest_filed_first():
    found, total = laserfiche.entries(json.loads((FIXTURES / "laserfiche_minutes_1.json").read_text()))
    assert total == 706 and len(found) == 25
    assert found[0] == {"id": "372328", "name": "Meeting Minutes Board of Registrars 04-08-2026 (PDF)",
                        "extension": "pdf", "created": "2026-11-24T19:12:46"}
    assert [e["created"] for e in found] == sorted((e["created"] for e in found), reverse=True)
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
])
def test_check(change, message):
    with pytest.raises(SystemExit, match=message):
        laserfiche.check({"slug": "rockport-ma", "laserfiche_meetings": {**SETTINGS, **change}})


# ---- Collecting ---------------------------------------------------------------------

def test_run_records_each_boards_meetings_linking_their_documents(config, tmp_path):
    client = FakePortal()
    status = fetch_laserfiche_meetings.run(config, client, tmp_path, now=NOW)
    # The first run lists back to a month before `since`: every saved page of each search.
    assert client.searches == [("Meeting Minutes*", 0), ("Meeting Minutes*", 100), ("Meeting Minutes*", 200),
                               ("*Agenda*", 0), ("*Agenda*", 100)]
    assert client.files == []   # download = false: linked, not saved
    assert status["errors"] == [] and status["downloads_blocked"] is None
    store = load(tmp_path)
    minutes = store["laserfiche-2026-10-06-select-board"]
    assert minutes["source"] == "laserfiche" and minutes["source_name"] == "Town of Rockport"
    assert minutes["source_url"] == "https://www.rockportma.gov/129/Agendas"
    assert minutes["minutes_url"] == viewer("369129") and "agenda_url" not in minutes and "minutes" not in minutes
    assert minutes["title"] == "Select Board Meeting" and minutes["status"] == "scheduled"
    # A cancelled meeting's agenda, filed with "CANCELED" in its name.
    cancelled = store["laserfiche-2026-11-12-select-board"]
    assert cancelled["status"] == "cancelled" and cancelled["agenda_url"] == viewer("369918")
    assert cancelled["start_time"] == "09:00"
    # A revised agenda: the newest filed is linked; both are the one meeting's.
    trustees = store["laserfiche-2026-11-30-board-of-library-trustees"]
    assert trustees["agenda_url"] == trustees["documents_url"] == viewer("372396")
    assert set(trustees["entries"]) == {"372396", "370578"} and trustees["start_time"] == "18:00"
    # One board under two names, its minutes and its agendas.
    assert store["laserfiche-2026-08-12-board-of-library-trustees"]["minutes_url"] == viewer("365141")
    # Meetings before `since` aren't recorded, though their minutes were filed this fall.
    assert not any(m["date"] < "2026-07-01" for m in store.values())
    assert "laserfiche-2024-12-03-select-board" not in store
    assert {"Board of Registrars", "Cultural Council", "Historical Commission", "TSIA"} <= set(status["unrecognized"])
    assert status["new_unrecognized"] == status["unrecognized"]
    assert status["newest_filed"] == "2026-11-25T16:24:58" and status["meetings_created"] == len(store)


def test_a_second_run_lists_only_what_was_filed_since(config, tmp_path):
    fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path, now=NOW)
    before = load(tmp_path)
    again = FakePortal()
    status = fetch_laserfiche_meetings.run(config, again, tmp_path, now=NOW + timedelta(days=1))
    # From two days before the newest entry seen: the first page of each reaches it.
    assert again.searches == [("Meeting Minutes*", 0), ("*Agenda*", 0)]
    assert status["meetings_created"] == 0 and status["new_unrecognized"] == []
    after = load(tmp_path)
    assert {k: m.get("history") for k, m in after.items()} == {k: m.get("history") for k, m in before.items()}


def test_a_listing_cut_short_is_listed_again_from_the_newest(config, tmp_path):
    status = fetch_laserfiche_meetings.run(rockport(config, max_pages_per_run=1), FakePortal(), tmp_path, now=NOW)
    assert any("max_pages_per_run" in e for e in status["errors"])
    assert status["newest_filed"] is None


def test_with_download_each_meetings_agenda_and_minutes_are_saved(config, tmp_path):
    client = FakePortal()
    status = fetch_laserfiche_meetings.run(rockport(config, download=True, max_documents_per_run=5), client, tmp_path,
                                           now=NOW)
    assert status["documents_added"] == 5 and status["documents_waiting"] > 0 and status["errors"] == []
    store = load(tmp_path)
    saved = [d for m in store.values() for field in ("agendas", "minutes") for d in m.get(field, [])]
    assert len(saved) == 5 and all(d["has_text"] and d["source_url"].startswith(f"{PORTAL}DocView.aspx") for d in saved)
    # Newest meeting first; the cancelled meeting's agenda isn't asked for.
    assert "laserfiche-2026-12-05-affordable-housing-trust" in {m["id"] for m in store.values() if m.get("agendas")}
    assert not any("docid=369918" in url for url in client.files)
    doc = store["laserfiche-2026-12-05-affordable-housing-trust"]["agendas"][0]
    assert doc["entry_id"] == "372532" and doc["posted"] == "2026-11-25T15:23:32"
    assert doc["posted_on"] == "the Town of Rockport Laserfiche portal"
    assert (tmp_path / "meetings" / "agendas" / doc["file"]).exists()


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


def test_a_browser_check_on_the_search_stops_the_run(config, tmp_path):
    with pytest.raises(fetch_laserfiche_meetings.Blocked, match="browser check"):
        fetch_laserfiche_meetings.run(config, FakePortal(search_checks=True), tmp_path, now=NOW)


def test_the_clients_hook_stops_at_a_browser_check_before_it_is_taken_for_a_refusal():
    with pytest.raises(fetch_laserfiche_meetings.Blocked):
        fetch_laserfiche_meetings.stop_at_browser_check(browser_check(f"{PORTAL}ElectronicFile.aspx?docid=1"))
    fetch_laserfiche_meetings.stop_at_browser_check(Response(b"%PDF-1.7"))


def test_minutes_are_linked_or_awaited_on_the_towns_records_portal(config, tmp_path):
    fetch_laserfiche_meetings.run(config, FakePortal(), tmp_path, now=NOW)
    store = load(tmp_path)
    today = NOW.date()
    linked = {**store["laserfiche-2026-10-06-select-board"], "listings": [store["laserfiche-2026-10-06-select-board"]]}
    assert absences.minutes_gap(config, linked, today) == {"reason": "linked", "url": viewer("369129")}
    agenda_only = {**store["laserfiche-2026-11-17-select-board"], "listings": [store["laserfiche-2026-11-17-select-board"]]}
    assert absences.minutes_gap(config, agenda_only, today) == {
        "reason": "not_posted", "days": 12, "source": "laserfiche", "url": "https://www.rockportma.gov/129/Agendas",
        "name": "Town of Rockport"}


# ---- Site ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def rockport_site(tmp_path_factory):
    town = rockport(load_config("gloucester"))
    town["sections"] = [s for s in town["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "storage"):
        town.pop(table, None)
    data_dir = tmp_path_factory.mktemp("rockport-data")
    fetch_laserfiche_meetings.run(town, FakePortal(), data_dir, now=NOW)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        out = tmp_path_factory.mktemp("rockport") / "site"
        build_site.build("rockport-ma", out, data_dir=data_dir, now=NOW)
    return out


def test_site_links_the_minutes_on_the_portal(rockport_site):
    page = (rockport_site / "meetings" / "2026-10-06-select-board" / "index.html").read_text()
    assert viewer("369129").replace("&", "&amp;") in page
    waiting = (rockport_site / "meetings" / "2026-11-17-select-board" / "index.html").read_text()
    assert "town&#39;s records portal" in waiting or "town's records portal" in waiting
