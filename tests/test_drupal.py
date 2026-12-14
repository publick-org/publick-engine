"""A city's meetings from the meeting notices on its Drupal website (pipeline/drupal.py,
pipeline/fetch_drupal_meetings.py). Run offline against four of boston.gov's public notices as its JSON:API
served them on 2026-12-14 (tests/fixtures/drupal/notices.json, trimmed to the fields read): the City
Council's meeting of 2026-12-09 (its agenda typed in as topics, no file), a cancelled council committee
hearing with its dockets, the Zoning Board of Appeal's hearing of 2026-12-15 (a filed posting and its
revision), and a South End Landmark District Commission subcommittee hearing."""

import copy
import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import drupal, fetch_drupal_meetings
from pipeline.config import load_config
from pipeline.http import FetchError

SAVED = json.loads((FIXTURES / "drupal" / "notices.json").read_text())
SITE = "https://www.boston.gov"
NOW = datetime(2026, 12, 14, 7, 0, tzinfo=TZ)
SETTINGS = {
    "site_url": SITE, "page_url": f"{SITE}/public-notices", "source_name": "City of Boston", "since": "2026-11-01",
    "exclude_pattern": "Charter",
    "bodies": {"City Council Meeting": "City Council", "Zoning Board of Appeal": "Zoning Board of Appeal",
               "Committee on Arts, Culture": "City Council Committee on Arts, Culture, Entertainment, Tourism, and "
                                             "Special Events"},
    "departments": {"Landmarks Commission": "Boston Landmarks Commission"},
}
COUNCIL, HEARING, ZBA, SOUTH_END = "16553006", "16642551", "16690681", "16691111"


def nodes() -> dict[str, dict]:
    return {str(n["attributes"]["drupal_internal__nid"]): n for n in SAVED["data"]}


def notices(settings=None) -> dict[str, dict]:
    return {n["nid"]: n for n in drupal.parse_listing(SAVED, settings or SETTINGS, TZ)}


class FakeSite:
    """boston.gov's JSON:API as saved: the listing (every saved notice, or `listed`, most recently changed first,
    `per_page` to a page), notices by id, and their files (any PDF)."""

    def __init__(self, listed=None, per_page=50, gone=(), changed=None):
        self.data = copy.deepcopy(nodes())
        for nid, when in (changed or {}).items():
            self.data[nid]["attributes"]["changed"] = when
        self.listed = list(listed) if listed is not None else list(self.data)
        self.per_page, self.gone = per_page, set(gone)
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.urls, self.request_count = [], 0

    def answer(self, found: list[dict], nxt: str | None = None) -> FakeResponse:
        doc = {"data": found, "included": SAVED["included"], "links": {"next": {"href": nxt}} if nxt else {}}
        return FakeResponse(json.dumps(doc).encode())

    def get(self, url, params=None, headers=None):
        self.urls.append((url, params))
        self.request_count += 1
        if "/sites/default/files/" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        assert url.startswith(f"{SITE}/jsonapi/node/public_notice"), url
        query = params if params is not None else {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if "filter[nids][condition][path]" in query:
            asked = [v for k, v in query.items() if k.startswith("filter[nids][condition][value]")]
            return self.answer([self.data[n] for n in asked if n in self.data and n not in self.gone])
        since = query["filter[since][condition][value]"]
        live = sorted((self.data[n] for n in self.listed if n not in self.gone
                       and self.data[n]["attributes"]["field_public_notice_date"]["value"][:10] >= since),
                      key=lambda n: n["attributes"]["changed"], reverse=True)
        offset = int(query.get("page[offset]", 0))
        page = live[offset:offset + self.per_page]
        more = offset + self.per_page < len(live)
        nxt = f"{SITE}/jsonapi/node/public_notice?filter%5Bsince%5D%5Bcondition%5D%5Bvalue%5D={since}" \
              f"&page%5Boffset%5D={offset + self.per_page}" if more else None
        return self.answer(page, nxt)


@pytest.fixture
def config():
    town = copy.deepcopy(load_config("gloucester"))
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["drupal_meetings"] = copy.deepcopy(SETTINGS)
    return town


def load(data_dir) -> dict:
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def status_of(data_dir) -> dict:
    return json.loads((data_dir / "meetings" / "drupal_status.json").read_text())


# ---- A notice -----------------------------------------------------------------------------

def test_a_notice_gives_its_meeting_in_the_towns_time():
    zba = notices()[ZBA]
    assert zba["title"] == "Zoning Board of Appeal Hearing"
    assert zba["url"] == f"{SITE}/public-notices/16690681"
    assert (zba["date"], zba["start_time"]) == ("2026-12-15", "09:30")
    assert zba["departments"] == ["Inspectional Services"] and not zba["cancelled"]
    assert zba["location"].startswith("1 CITY HALL SQUARE")
    council = notices()[COUNCIL]
    assert (council["date"], council["start_time"], council["end_time"]) == ("2026-12-09", "12:00", None)
    assert council["neighborhoods"] == ["Citywide"]


def test_the_agenda_is_the_latest_filed_posting():
    zba = notices()[ZBA]
    assert zba["agenda_file"]["title"] == "Revised Official Filed Posting"
    assert zba["agenda_file"]["url"].startswith(f"{SITE}/sites/default/files/")
    # The first posting stays a link; the revision is the agenda.
    assert [x["text"] for x in zba["links"]] == ["Official Filed Posting"]


def test_a_cancelled_posting_is_never_the_agenda():
    files = [{"title": "Official Filed Posting", "url": "a", "file": "a.pdf", "type": "application/pdf"},
             {"title": "Official Cancelled Filed Posting", "url": "b", "file": "b.pdf", "type": "application/pdf"},
             {"title": "Docket #2207", "url": "c", "file": "c.pdf", "type": "application/pdf"}]
    assert drupal.agenda_file(files, SETTINGS)["url"] == "a"
    assert drupal.agenda_file(files[2:], SETTINGS) is None
    assert drupal.agenda_file([{**files[0], "type": "image/png"}], SETTINGS) is None


def test_a_notice_with_no_file_has_its_topics_for_its_agenda():
    council = notices()[COUNCIL]
    assert council["agenda_file"] is None
    text = drupal.agenda_text(council)
    assert text[0].startswith("All weekly City Council meetings are held at 12 p.m.")
    assert "APPROVAL OF THE DECEMBER 2, 2026 CITY COUNCIL MEETING MINUTES" in text
    assert any(p.startswith("COMMUNICATIONS FROM HER HONOR, THE MAYOR") for p in text)


def test_a_notice_with_no_topics_has_no_agenda_yet():
    """The council's meetings are posted in January for the year: their notice's text alone isn't an agenda."""
    council = {**notices()[COUNCIL], "topics": []}
    assert drupal.agenda_text(council) == []


def test_a_cancelled_hearing_keeps_its_dockets_as_links():
    hearing = notices()[HEARING]
    assert hearing["cancelled"]
    assert any(x["text"].startswith("Docket") for x in hearing["links"])


@pytest.mark.parametrize("title, name", [
    ("City Council Committee on Labor and Economic Development Hearing on Dockets #1776, #1785-1786, #1966, #2025, "
     "and #2086", "City Council Committee on Labor and Economic Development Hearing"),
    ("City Council Committees on Public Safety and Criminal Justice and Government Operations Hearing on Docket "
     "#0408-09 and #1796", "City Council Committees on Public Safety and Criminal Justice and Government Operations Hearing"),
    ("City Council Committee on Education Hearing on Docket #1772, and #1773", "City Council Committee on Education Hearing"),
    ("CANCELLED Zoning Board of Appeal Hearing December 8, 2026", "Zoning Board of Appeal Hearing"),
])
def test_a_titles_name_leaves_out_its_dockets_and_dates(title, name):
    assert drupal.name_of(title) == name


def test_the_board_is_the_titles_else_the_departments():
    found = notices()
    assert drupal.meeting_info(found[ZBA], SETTINGS) == {"body": "Zoning Board of Appeal", "status": "scheduled",
                                                         "special": False}
    # No board in its title: its department's.
    assert drupal.meeting_info(found[SOUTH_END], SETTINGS)["body"] == "Boston Landmarks Commission"
    # Cancelled by its field, though its title doesn't say so.
    assert drupal.meeting_info(found[HEARING], SETTINGS)["status"] == "cancelled"
    assert drupal.meeting_info(found[SOUTH_END], {**SETTINGS, "departments": {}}) is None
    assert drupal.meeting_info(found[ZBA], {**SETTINGS, "exclude_pattern": "Zoning"}) is None


def test_another_sites_field_names_are_read():
    renamed = json.loads(json.dumps(SAVED).replace('"field_public_notice_date"', '"field_meeting_date"'))
    settings = {**SETTINGS, "fields": {"date": "field_meeting_date"}}
    found = {n["nid"]: n for n in drupal.parse_listing(renamed, settings, TZ)}
    assert found[ZBA]["date"] == "2026-12-15"
    assert notices({**SETTINGS, "fields": {"date": "field_other"}})[ZBA]["date"] is None


@pytest.mark.parametrize("change, message", [
    ({"page_url": None}, "needs page_url"),
    ({"since": "July 2026"}, "since must be a date"),
    ({"bodies": {}, "departments": {}}, "needs bodies, departments, or both"),
    ({"fields": {"when": "field_date"}}, "fields may only name"),
    ({"exclude_pattern": "("}, "exclude_pattern isn't a regular expression"),
    ({"content_type": "Public Notice"}, "content_type must be"),
    ({"max_documents_per_run": 0}, "max_documents_per_run must be"),
])
def test_the_config_check_stops_a_table_that_cant_work(change, message):
    settings = {k: v for k, v in {**SETTINGS, **change}.items() if v is not None}
    with pytest.raises(SystemExit, match=message):
        drupal.check({"slug": "boston", "drupal_meetings": settings})
    drupal.check({"slug": "boston", "drupal_meetings": SETTINGS})


# ---- A run --------------------------------------------------------------------------------

def test_a_first_run_records_each_boards_meetings_and_their_agendas(tmp_path, config):
    site = FakeSite()
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW)
    meetings = {m["notice_id"]: m for m in load(tmp_path).values()}
    assert set(meetings) == {COUNCIL, HEARING, ZBA, SOUTH_END}
    zba = meetings[ZBA]
    assert (zba["body"], zba["date"], zba["start_time"], zba["source"]) == ("Zoning Board of Appeal", "2026-12-15",
                                                                           "09:30", "drupal")
    assert zba["documents_url"] == f"{SITE}/public-notices/16690681" and zba["listed"]
    assert zba["agendas"][-1]["title"] == "Revised Official Filed Posting"
    # The council's agenda is its topics, as a PDF of their text; a cancelled hearing's isn't saved.
    assert meetings[COUNCIL]["agendas"][-1]["converted_from"] == "html"
    assert meetings[HEARING]["status"] == "cancelled" and not meetings[HEARING].get("agendas")
    assert meetings[SOUTH_END]["neighborhoods"] == ["Downtown", "South End"]
    assert status["documents_added"] == 3 and status["errors"] == [] and status["to_read"] == {}


def test_a_notice_with_no_board_is_reported_and_taken_in_once_named(tmp_path, config):
    config["drupal_meetings"]["departments"] = {}
    fetch_drupal_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    status = status_of(tmp_path)
    assert status["unrecognized"] == ["South End Landmark District Commission Subcommittee Hearing"]
    assert SOUTH_END in status["skipped"] and SOUTH_END not in {m["notice_id"] for m in load(tmp_path).values()}
    # Named in bodies the next day: read by its id, though its notice hasn't changed.
    config["drupal_meetings"]["bodies"]["South End Landmark"] = "South End Landmark District Commission"
    site = FakeSite(listed=[])
    fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(days=1))
    assert {m["notice_id"]: m["body"] for m in load(tmp_path).values()}[SOUTH_END] == \
        "South End Landmark District Commission"
    assert status_of(tmp_path)["skipped"] == {} and status_of(tmp_path)["new_unrecognized"] == []


def test_agendas_past_the_runs_limit_wait_for_the_next_run(tmp_path, config):
    config["drupal_meetings"]["max_documents_per_run"] = 1
    status = fetch_drupal_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    # The meetings are all recorded; only their agendas wait, the newest meeting's saved first. A cancelled
    # meeting's has nothing to wait for.
    assert len(load(tmp_path)) == 4 and status["documents_added"] == 1
    assert set(status["to_read"]) == {COUNCIL, ZBA}
    assert [m["notice_id"] for m in load(tmp_path).values() if m.get("agendas")] == [SOUTH_END]
    site = FakeSite(listed=[])
    config["drupal_meetings"]["max_documents_per_run"] = 60
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(hours=6))
    assert status["documents_added"] == 2 and status["to_read"] == {} and status["notices_read_again"] == 2


def test_a_later_run_lists_only_what_changed_and_stops_there(tmp_path, config):
    before = {nid: "2026-12-01T12:00:00+00:00" for nid in nodes()}
    fetch_drupal_meetings.run(config, FakeSite(changed=before), tmp_path, now=NOW)
    later = NOW + timedelta(days=3)
    site = FakeSite(per_page=1, changed={**before, ZBA: "2026-12-16T15:00:00+00:00"})
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=later)
    # The changed notice is first; the next, changed before the last run less two days, ends the listing.
    listing = [u for u, params in site.urls if "nids" not in json.dumps(params)]
    assert len(listing) == 2 and status["notices_listed"] == 1
    assert status["documents_added"] == 0 and status["documents_changed"] == 0


def test_a_revised_posting_is_a_new_version(tmp_path, config):
    fetch_drupal_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    site = FakeSite(changed={ZBA: "2026-12-14T13:00:00+00:00"})
    site.pdf += b"\n% revised again\n"
    node = site.data[ZBA]
    node["relationships"]["field_links"]["data"] = list(reversed(node["relationships"]["field_links"]["data"]))
    fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(hours=1))
    zba = next(m for m in load(tmp_path).values() if m["notice_id"] == ZBA)
    assert [a["title"] for a in zba["agendas"]] == ["Revised Official Filed Posting", "Official Filed Posting"]


def test_an_upcoming_meeting_whose_notice_is_gone_is_no_longer_listed(tmp_path, config):
    fetch_drupal_meetings.run(config, FakeSite(), tmp_path, now=NOW)
    fetch_drupal_meetings.run(config, FakeSite(listed=[], gone={ZBA, COUNCIL}), tmp_path, now=NOW + timedelta(hours=1))
    meetings = {m["notice_id"]: m for m in load(tmp_path).values()}
    assert meetings[ZBA]["listed"] is False
    # A past meeting's notice may come down: it isn't asked after.
    assert meetings[COUNCIL]["listed"] is True


def test_a_site_without_json_api_fails_the_run(tmp_path, config):
    class Page(FakeSite):
        def get(self, url, params=None, headers=None):
            return FakeResponse(b"<html><body>Page not found</body></html>")
    with pytest.raises(FetchError, match="not JSON"):
        fetch_drupal_meetings.run(config, Page(), tmp_path, now=NOW)
