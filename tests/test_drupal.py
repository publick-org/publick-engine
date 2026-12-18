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
    """boston.gov's JSON:API as saved: the listing (every saved notice, or `listed`, the least recently changed first,
    from a changed time, `per_page` to a page), notices by id (failing with `fail_ids`), and their files (any PDF)."""

    def __init__(self, listed=None, per_page=50, gone=(), changed=None, fail_ids=False):
        self.data = copy.deepcopy(nodes())
        for nid, when in (changed or {}).items():
            self.data[nid]["attributes"]["changed"] = when
        self.listed = list(listed) if listed is not None else list(self.data)
        self.per_page, self.gone, self.fail_ids = per_page, set(gone), fail_ids
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.urls, self.request_count = [], 0

    def answer(self, found: list[dict], nxt: str | None = None) -> FakeResponse:
        doc = {"data": found, "included": SAVED["included"], "links": {"next": {"href": nxt}} if nxt else {}}
        return FakeResponse(json.dumps(doc).encode())

    def listings(self) -> list[dict]:
        return [params for url, params in self.urls if params is None or "filter[since][condition][path]" in params]

    def get(self, url, params=None, headers=None):
        self.urls.append((url, params))
        self.request_count += 1
        if "/sites/default/files/" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        assert url.startswith(f"{SITE}/jsonapi/node/public_notice"), url
        query = params if params is not None else {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if "filter[nids][condition][path]" in query:
            if self.fail_ids:
                raise FetchError(f"{url}: timed out")
            asked = [v for k, v in query.items() if k.startswith("filter[nids][condition][value]")]
            return self.answer([self.data[n] for n in asked if n in self.data and n not in self.gone])
        assert query["sort"] == "changed,drupal_internal__nid"
        since = query["filter[since][condition][value]"]
        changed_from = int(query.get("filter[changed][condition][value]", 0))
        live = sorted((self.data[n] for n in self.listed if n not in self.gone
                       and self.data[n]["attributes"]["field_public_notice_date"]["value"][:10] >= since
                       and drupal.changed_at(self.data[n]["attributes"]) >= changed_from),
                      key=lambda n: (n["attributes"]["changed"], n["attributes"]["drupal_internal__nid"]))
        offset = int(query.get("page[offset]", 0))
        page = live[offset:offset + self.per_page]
        nxt = None
        if offset + self.per_page < len(live):
            nxt = (f"{SITE}/jsonapi/node/public_notice?sort=changed%2Cdrupal_internal__nid"
                   f"&filter%5Bsince%5D%5Bcondition%5D%5Bpath%5D=x&filter%5Bsince%5D%5Bcondition%5D%5Bvalue%5D={since}"
                   f"&filter%5Bchanged%5D%5Bcondition%5D%5Bvalue%5D={changed_from}&page%5Boffset%5D={offset + self.per_page}")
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


COMMITTEES = {
    "Government Operations": "City Council Committee on Government Operations",
    "Arts, Culture": "City Council Committee on Arts, Culture, Entertainment, Tourism, and Special Events",
    "Public Safety and Criminal Justice": "City Council Committee on Public Safety and Criminal Justice",
    "Planning, Development": "City Council Committee on Planning, Development, and Transportation",
    "Post-Audit": "City Council Committee on Post-Audit",
    "Ways and Means": "City Council Committee on Ways and Means",
    "Ways and Means and Government Operations": "City Council Committee on Ways and Means and Government Operations",
}


BOSTON_JOINT = r"\bjoint\b|\bcommittees\b"


def notice(title, departments=()):
    return {"title": title, "departments": list(departments), "cancelled": False}


@pytest.mark.parametrize("title, boards", [
    # Boston's joint hearings, as posted.
    ("City Council Committees on Government Operations and Arts, Culture, Entertainment, Tourism and Special Events "
     "Joint Hearing on Dockets #1236 and #1544", ["Arts, Culture, Entertainment, Tourism, and Special Events",
                                                  "Government Operations"]),
    ("City Council Committees on Public Safety and Criminal Justice and Government Operations Hearing on Dockets "
     "#1708-09 and #1796", ["Government Operations", "Public Safety and Criminal Justice"]),
    ("City Council Committees on Planning, Development, and Transportation and Post-Audit Joint Hearing on Dockets "
     "#0199 and #0205", ["Planning, Development, and Transportation", "Post-Audit"]),
])
def test_a_joint_hearing_is_the_joint_meeting_of_the_committees_it_names(title, boards):
    found = drupal.meeting_info(notice(title), {**SETTINGS, "bodies": COMMITTEES, "joint_pattern": BOSTON_JOINT})
    names = [f"City Council Committee on {b}" for b in boards]
    assert found == {"body": f"Joint {names[0]} and {names[1]}", "status": "scheduled", "special": False}


def test_a_committees_name_inside_another_committees_is_that_committee():
    """'Government Operations' is in 'Ways and Means and Government Operations', a committee of its own."""
    title = "City Council Committee on Ways and Means and Government Operations Hearing on Docket #0412"
    assert drupal.meeting_info(notice(title), {**SETTINGS, "bodies": COMMITTEES})["body"] == COMMITTEES[
        "Ways and Means and Government Operations"]


def test_a_title_not_saying_it_is_joint_is_one_boards_however_many_it_names():
    title = "City Council Committees on Public Safety and Criminal Justice and Government Operations Hearing"
    settings = {**SETTINGS, "bodies": COMMITTEES}
    # By default "joint" says it: this title is the longest name found's, as any title is.
    assert drupal.meeting_info(notice(title), settings)["body"] == COMMITTEES["Public Safety and Criminal Justice"]
    assert drupal.meeting_info(notice(title), {**settings, "joint_pattern": BOSTON_JOINT})["body"].startswith("Joint ")


def test_a_board_whose_name_is_in_a_committees_is_not_a_second_board():
    """"City Council" inside "City Council Committee on Government Operations" is the committee's name."""
    settings = {**SETTINGS, "bodies": {**COMMITTEES, "City Council": "City Council"}, "joint_pattern": BOSTON_JOINT}
    joint = "City Council Committees on Public Safety and Criminal Justice and Government Operations Hearing"
    assert drupal.meeting_info(notice(joint), settings)["body"] == (
        "Joint City Council Committee on Government Operations and City Council Committee on Public Safety and "
        "Criminal Justice")
    one = "City Council Committee on Government Operations Joint Hearing with Boston Public Schools"
    assert drupal.meeting_info(notice(one), settings)["body"] == COMMITTEES["Government Operations"]
    assert drupal.joint_unnamed(one, settings) and not drupal.joint_unnamed(joint, settings)


@pytest.mark.parametrize("title, special", [
    ("City Council Committee on Arts, Culture, Entertainment, Tourism and Special Events Hearing", False),
    ("Special Meeting of the Zoning Board of Appeal", True),
])
def test_special_is_what_the_title_says_beside_its_boards_names(title, special):
    assert drupal.meeting_info(notice(title), {**SETTINGS, "bodies": {**SETTINGS["bodies"], **COMMITTEES}})[
        "special"] is special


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
    ({"joint_pattern": "["}, "joint_pattern isn't a regular expression"),
    ({"joint_pattern": " "}, "joint_pattern can't be empty"),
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


def test_a_joint_hearing_naming_a_committee_not_in_bodies_is_reported_and_renamed_once_named(tmp_path, config):
    joint = ("City Council Committees on Government Operations and Arts, Culture, Entertainment, Tourism and Special "
             "Events Joint Hearing on Dockets #1236 and #1544")
    config["drupal_meetings"]["bodies"] = {"Arts, Culture": COMMITTEES["Arts, Culture"]}
    site = FakeSite()
    site.data[HEARING]["attributes"]["title"] = joint
    fetch_drupal_meetings.run(config, site, tmp_path, now=NOW)
    assert {m["notice_id"]: m["body"] for m in load(tmp_path).values()}[HEARING] == COMMITTEES["Arts, Culture"]
    assert status_of(tmp_path)["joint_unnamed"] == [drupal.name_of(joint)]
    # Government Operations added the next day: read again by its id, though its notice hasn't changed.
    config["drupal_meetings"]["bodies"]["Government Operations"] = COMMITTEES["Government Operations"]
    site = FakeSite(listed=[])
    site.data[HEARING]["attributes"]["title"] = joint
    fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(days=1))
    assert {m["notice_id"]: m["body"] for m in load(tmp_path).values()}[HEARING] == (
        f"Joint {COMMITTEES['Arts, Culture']} and {COMMITTEES['Government Operations']}")
    assert status_of(tmp_path)["joint_unnamed"] == []
    # And not again the day after.
    site = FakeSite(listed=[])
    fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(days=2))
    asked = [v for _, p in site.urls if "filter[nids][condition][path]" in (p or {})
             for k, v in p.items() if k.startswith("filter[nids][condition][value]")]
    assert HEARING not in asked, asked


def test_agendas_past_the_runs_limit_wait_for_the_next_run(tmp_path, config):
    config["drupal_meetings"]["max_documents_per_run"] = 1
    status = fetch_drupal_meetings.run(config, FakeSite(changed=OLD), tmp_path, now=NOW)
    # The meetings are all recorded; only their agendas wait, the newest meeting's saved first. A cancelled
    # meeting's has nothing to wait for.
    assert len(load(tmp_path)) == 4 and status["documents_added"] == 1
    assert set(status["to_read"]) == {COUNCIL, ZBA}
    assert [m["notice_id"] for m in load(tmp_path).values() if m.get("agendas")] == [SOUTH_END]
    site = FakeSite(changed=OLD)
    config["drupal_meetings"]["max_documents_per_run"] = 60
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(days=5))
    assert status["documents_added"] == 2 and status["to_read"] == {}


# Each saved notice last changed five days after the one before it (by node id), so a two-day margin takes in one.
OLD = {nid: f"2026-11-{10 + 5 * i}T12:00:00+00:00" for i, nid in enumerate(sorted(nodes()))}


def test_a_later_run_lists_from_the_last_change_seen_less_two_days(tmp_path, config):
    fetch_drupal_meetings.run(config, FakeSite(changed=OLD), tmp_path, now=NOW)
    assert status_of(tmp_path)["cursor"] == drupal.changed_at({"changed": max(OLD.values())})
    site = FakeSite(changed={**OLD, ZBA: "2026-12-16T15:00:00+00:00"})
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(days=3))
    [params] = site.listings()
    assert int(params["filter[changed][condition][value]"]) == drupal.changed_at({"changed": max(OLD.values())}) - 2 * 86400
    # The last-changed notice comes again in the margin, unchanged: passed over. The changed one is read.
    assert status["notices_listed"] == 2 and status["notices_unchanged"] == 1
    assert status["cursor"] == drupal.changed_at({"changed": "2026-12-16T15:00:00+00:00"})


def test_a_listing_longer_than_a_run_goes_on_where_it_stopped(tmp_path, config, monkeypatch):
    monkeypatch.setattr(fetch_drupal_meetings, "LISTING_PAGES", 2)
    status = fetch_drupal_meetings.run(config, FakeSite(per_page=1, changed=OLD), tmp_path, now=NOW)
    assert status["listing_complete"] is False and status["notices_listed"] == 2 and len(load(tmp_path)) == 2
    site = FakeSite(per_page=1, changed=OLD)
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(hours=1))
    # From the last notice read, exactly (not less the margin): it comes again, then the next.
    assert int(site.listings()[0]["filter[changed][condition][value]"]) == drupal.changed_at({"changed": OLD[sorted(OLD)[1]]})
    assert status["listing_complete"] is False and len(load(tmp_path)) == 3
    status = fetch_drupal_meetings.run(config, FakeSite(per_page=1, changed=OLD), tmp_path, now=NOW + timedelta(hours=2))
    assert status["listing_complete"] is True and len(load(tmp_path)) == 4


def test_a_failed_request_by_id_leaves_its_notices_waiting(tmp_path, config):
    config["drupal_meetings"]["max_documents_per_run"] = 1
    fetch_drupal_meetings.run(config, FakeSite(changed=OLD), tmp_path, now=NOW)
    waiting = set(status_of(tmp_path)["to_read"])
    assert waiting
    status = fetch_drupal_meetings.run(config, FakeSite(changed=OLD, fail_ids=True), tmp_path, now=NOW + timedelta(hours=6))
    assert set(status["to_read"]) == waiting and any("timed out" in e for e in status["errors"])
    config["drupal_meetings"]["max_documents_per_run"] = 60
    status = fetch_drupal_meetings.run(config, FakeSite(changed=OLD), tmp_path, now=NOW + timedelta(hours=12))
    assert status["to_read"] == {} and status["documents_added"] == len(waiting)


def test_a_failing_file_is_tried_a_few_runs_then_the_typed_agenda_is_taken(tmp_path, config):
    class Failing(FakeSite):
        def get(self, url, params=None, headers=None):
            if "/sites/default/files/" in url:
                self.urls.append((url, params))
                raise FetchError(f"{url}: HTTP 500", 500)
            return super().get(url, params, headers)
    for hour in range(fetch_drupal_meetings.FILE_TRIES):
        # The latest changed, so each run lists it again in its margin.
        site = Failing(changed={**OLD, ZBA: "2026-11-30T12:00:00+00:00"})
        status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW + timedelta(hours=6 * hour))
        assert status["notices_listed"] >= 1 and (hour == fetch_drupal_meetings.FILE_TRIES - 1 or ZBA in status["to_read"])
    zba = next(m for m in load(tmp_path).values() if m["notice_id"] == ZBA)
    # Its listing in the margin doesn't start its count again; on the last try its typed agenda is taken.
    assert zba["agendas"][-1]["converted_from"] == "html" and ZBA not in status["to_read"]
    # The file that never downloaded is kept with its tries, for the run record.
    assert any(e["tries"] >= fetch_drupal_meetings.FILE_TRIES and "/sites/default/files/" in url
               for url, e in status["failed_files"].items())


def test_one_notice_that_cant_be_read_doesnt_stop_the_rest(tmp_path, config):
    site = FakeSite()
    site.data[ZBA]["relationships"]["field_links"]["data"] = "not a list of references"
    status = fetch_drupal_meetings.run(config, site, tmp_path, now=NOW)
    assert len(load(tmp_path)) == 3 and any("16690681" in e for e in status["errors"])


def test_a_date_with_no_time_gives_no_start_time():
    renamed = copy.deepcopy(SAVED)
    for node in renamed["data"]:
        node["attributes"]["field_public_notice_date"] = {"value": "2026-12-15", "end_value": None}
    found = {n["nid"]: n for n in drupal.parse_listing(renamed, SETTINGS, TZ)}
    assert (found[ZBA]["date"], found[ZBA]["start_time"]) == ("2026-12-15", None)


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
