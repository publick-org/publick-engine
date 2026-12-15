"""The archive sources' recheck (pipeline/source_check.py): a town's check made its sources' observations, in the
form pipeline/coverage_state.py merges; which towns are checked; and where a run stops."""

import io
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
from requests.adapters import BaseAdapter

from pipeline import coverage_state, http
from pipeline import source_check as sc

FIXTURES = Path(__file__).parent / "fixtures"
TODAY = date(2026, 12, 15)
AT = "2026-12-15T23:00:00+00:00"
GEOID = "2507000"


def check(**fields) -> dict:
    return {"geoid": GEOID, "name": "Example", "website": "https://www.example.gov", "site_host": "www.example.gov",
            "home_url": "https://www.example.gov/", "result": "read", **fields}


def by_source(found: list[dict]) -> dict[str, dict]:
    return {o["source"]: o for o in found}


# ---- From a check to observations --------------------------------------------------------------------------------

def test_a_refused_homepage_refuses_the_sites_minutes_source():
    found = sc.observations(check(result="refused", refused=[{"host": "www.example.gov", "code": "browser_check"}]),
                            None, AT)
    assert found == [{"geoid": GEOID, "source": "town/minutes/www.example.gov", "at": AT, "check": "recheck",
                      "result": "refused", "code": "browser_check", "host": "www.example.gov"}]


def test_a_refused_homepage_refuses_every_source_the_state_has_on_its_host():
    previous = {"sources": {"town/agendas/www.example.gov": {}, "town/minutes/www.example.gov": {},
                            "town/minutes/civicclerk": {}}}
    found = by_source(sc.observations(
        check(result="refused", refused=[{"host": "www.example.gov", "code": "network_block"}]), previous, AT))
    assert set(found) == {"town/agendas/www.example.gov", "town/minutes/www.example.gov"}
    assert {o["code"] for o in found.values()} == {"network_block"}


def test_a_homepage_that_didnt_answer_is_an_error():
    [o] = sc.observations(check(result="homepage error", error="ConnectTimeout"), None, AT)
    assert (o["result"], o["code"]) == ("error", "site_unreachable")


def test_a_check_cut_short_or_with_no_website_observes_nothing():
    assert sc.observations(check(result="skipped"), None, AT) == []
    assert sc.observations(check(result="no website"), None, AT) == []


def test_each_reader_gives_a_source_for_each_kind_it_lists_at_its_vendor():
    found = by_source(sc.observations(check(
        readers=["civicclerk", "archive"],
        reader_urls={"civicclerk": "https://exampletownma.portal.civicclerk.com", "archive": "https://www.example.gov"},
        reader_docs={"civicclerk": {"agendas": 12, "minutes": 0, "newest_agendas": "2026-12-01",
                                    "newest_minutes": None}}), None, AT))
    assert set(found) == {"town/agendas/civicclerk", "town/minutes/www.example.gov"}
    cc = found["town/agendas/civicclerk"]
    assert (cc["result"], cc["reader"], cc["reader_exists"], cc["vendor"], cc["docs_found"], cc["newest"]) == (
        "readable", "civicclerk", True, "civicclerk", 12, "2026-12-01")
    assert found["town/minutes/www.example.gov"]["platform"] == "CivicPlus"


def test_a_reader_set_by_hand_is_named_so():
    [o, _] = sc.observations(check(readers=["revize"], reader_urls={"revize": "https://www.example.gov"}), None, AT)
    assert o["reader"] == "by hand" and o["reader_exists"] is True


def test_a_reader_on_a_host_that_refused_is_refused():
    found = by_source(sc.observations(check(
        readers=["laserfiche"], reader_urls={"laserfiche": "https://records.example.gov/WebLink"},
        refused=[{"host": "records.example.gov", "code": "browser_check"}]), None, AT))
    assert {o["result"] for o in found.values()} == {"refused"}
    assert set(found) == {"town/agendas/laserfiche", "town/minutes/laserfiche"}


def test_a_listing_with_dated_documents_and_one_with_none():
    found = by_source(sc.observations(check(
        readers=[], marks=["Catalis GovOffice"], listing_url="https://www.example.gov/minutes", listing_read=True,
        listing_docs={"agendas": 0, "minutes": 9, "newest_agendas": None, "newest_minutes": "2026-11-20"}), None, AT))
    assert found["town/minutes/www.example.gov"]["result"] == "readable"
    assert found["town/minutes/www.example.gov"]["platform"] == "Catalis GovOffice"
    assert found["town/minutes/www.example.gov"]["reader_exists"] is False
    agendas = found["town/agendas/www.example.gov"]
    assert (agendas["result"], agendas["listing_read"]) == ("none", True)


def test_no_listing_on_a_homepage_read_in_full_is_nothing_found_there():
    [o] = sc.observations(check(readers=[], marks=[]), None, AT)
    assert (o["source"], o["result"], o["listing_read"]) == ("town/minutes/www.example.gov", "none", True)


def test_a_page_of_links_the_reader_reads_needs_its_settings():
    [o, _] = sc.observations(check(readers=[], listing_url="https://www.example.gov/boards", page_reader_meetings=5,
                                   listing_docs={"agendas": 4, "minutes": 4}), None, AT)
    assert (o["reader"], o["reader_exists"], o["platform"]) == ("by hand", True, "page of links")


def test_robots_shutting_out_the_engine_refuses_the_sites_sources():
    found = sc.observations(check(readers=[], robots={"https://www.example.gov": {"disallows_home": True}}), None, AT)
    assert [(o["result"], o["code"]) for o in found] == [("refused", "robots_disallow")]
    assert "listing_read" not in found[0]


def test_a_refusal_seen_last_time_on_the_sites_host_ends_when_it_answers():
    refused = {"observations": [{"at": "2026-12-08", "result": "refused", "host": "www.example.gov"}]}
    previous = {"sources": {"town/minutes/www.example.gov": refused, "town/agendas/www.example.gov": refused}}
    found = by_source(sc.observations(check(readers=["civicclerk"], reader_urls={
        "civicclerk": "https://x.portal.civicclerk.com"}), previous, AT))
    assert found["town/minutes/www.example.gov"]["result"] == "readable"
    assert found["town/agendas/www.example.gov"]["result"] == "readable"


def test_a_reader_shipped_since_a_source_was_seen_is_why_it_opens():
    previous = {"sources": {"town/agendas/civicclerk": {"status": "no_reader"}}}
    found = by_source(sc.observations(check(readers=["civicclerk"], reader_urls={
        "civicclerk": "https://x.portal.civicclerk.com"}), previous, AT, engine="v1.2.3"))
    assert found["town/agendas/civicclerk"]["cause"] == "reader civicclerk in v1.2.3"
    assert "cause" not in found["town/minutes/civicclerk"]


def test_rhode_islands_portal_is_its_own_source():
    found = by_source(sc.observations(check(readers=[], ri_portal=3), None, AT))
    assert found["state-portal/minutes/ri-opengov"]["result"] == "readable"
    found = by_source(sc.observations(check(result="refused", ri_portal=0, refused=[
        {"host": "www.example.gov", "code": "browser_check"}]), None, AT))
    assert found["state-portal/agendas/ri-opengov"]["result"] == "none"


def test_two_rechecks_a_week_apart_confirm_a_block_in_the_coverage_state():
    rows = [{"state": "MA", "name": "Example", "kind": "town", "geoid": GEOID, "geo_type": "cousub",
             "population": "100", "population_vintage": "2025"}]
    refused = check(result="refused", refused=[{"host": "www.example.gov", "code": "browser_check"}])
    first = sc.observations(refused, None, "2026-12-01T23:00:00+00:00")
    state, _ = coverage_state.merge(None, "ma", rows, first, {}, {}, {"off": {}}, {}, date(2026, 12, 1))
    source = state["towns"][GEOID]["sources"]["town/minutes/www.example.gov"]
    assert source["status"] == "blocked_unconfirmed"
    second = sc.observations(refused, state["towns"][GEOID], "2026-12-08T23:00:00+00:00")
    state, events = coverage_state.merge(state, "ma", rows, second, {}, {}, {"off": {}}, {}, date(2026, 12, 8))
    assert state["towns"][GEOID]["sources"]["town/minutes/www.example.gov"]["status"] == "blocked"
    assert [e["event"] for e in events] == ["blocked"]


# ---- Which towns -------------------------------------------------------------------------------------------------

ROWS = [{"state": "MA", "name": n, "geoid": g, "population": p} for n, g, p in
        (("Small", "2500001", "10"), ("Large", "2500002", "1000"), ("Held", "2500003", "50"),
         ("Off", "2500004", "20"), ("Nosite", "2500005", "30"))]
WEBSITES = {"2500001": "small.gov", "2500002": "https://large.gov", "2500003": "held.gov", "2500004": "off.gov"}


def source(status, next_at=None, **fields):
    return {"status": status, "recheck": {"next_at": next_at}, **fields}


def test_given_towns_largest_first_switched_off_and_websiteless_left_out():
    problems = []
    towns = sc.select(ROWS, WEBSITES, None, {"off": {"2500004": "why"}}, "geoids",
                      ["2500001", "2500002", "2500004", "2500005", "9999999"], {}, TODAY, problems)
    assert [t["name"] for t in towns] == ["Large", "Small"]
    assert len(problems) == 3


def test_unheld_leaves_out_held_towns_and_towns_with_sites():
    previous = {"towns": {"2500003": {"sources": {"town/minutes/x": source("held")}}}}
    towns = sc.select(ROWS, WEBSITES, previous, {"off": {"2500004": "why"}}, "unheld", [], {"2500001": {}}, TODAY, [])
    assert [t["name"] for t in towns] == ["Large"]


def test_due_by_the_states_recheck_dates_and_new_towns():
    previous = {"towns": {
        "2500001": {"sources": {"town/minutes/a": source("blocked_unconfirmed", "2026-12-15")}},
        "2500002": {"sources": {"town/minutes/b": source("not_found", "2026-12-20")}},
        "2500003": {"sources": {"town/minutes/c": source("held", "2026-12-01")}},
    }}
    towns = sc.select(ROWS, {**WEBSITES, "2500005": "n.gov"}, previous, {}, "due", [], {}, TODAY, [])
    assert sorted(t["name"] for t in towns) == ["Nosite", "Off", "Small"]


def test_a_reader_launch_comes_due_on_one_night_of_its_spread():
    s = source("no_reader", "2027-02-01", platform="CivicClerk",
               observations=[{"check": "recheck", "reader_exists": False, "at": "2026-12-01"}])
    record = {"sources": {"town/minutes/x": s}}
    nights = [d for d in range(sc.READER_SPREAD) if sc.due("2500001", record, TODAY + timedelta(days=d))]
    assert len(nights) == 1
    s["platform"] = "Wix"
    assert not any(sc.due("2500001", record, TODAY + timedelta(days=d)) for d in range(sc.READER_SPREAD))


# ---- Pacing and stopping -----------------------------------------------------------------------------------------

def pace(tmp_path):
    return sc.Pace(tmp_path, resolve=lambda host: "203.0.113.7")


def test_a_town_host_that_refused_stops_only_that_host(tmp_path):
    p = pace(tmp_path)
    p.refused("www.example.gov")
    assert p.why_stopped("www.example.gov")
    assert not p.why_stopped("www.other.gov")


def test_a_vendor_that_refused_stops_all_its_hosts(tmp_path):
    p = pace(tmp_path)
    p.refused("a.portal.civicclerk.com")
    assert p.why_stopped("b.portal.civicclerk.com")


def test_groups_that_ask_to_wait_stop_the_run(tmp_path):
    p = pace(tmp_path)
    for host in ("x.legistar.com", "y.primegov.com"):
        p.limited(host)
    assert not p.too_limited
    p.limited("z.granicus.com")
    assert p.too_limited


class Canned(BaseAdapter):
    """A transport answering each address with a saved response: (status, body, headers) by address."""

    def __init__(self, answers: dict):
        super().__init__()
        self.answers, self.asked = answers, []

    def send(self, request, **kwargs):
        self.asked.append(request.url)
        status, body, headers = self.answers.get(request.url, (404, b"", {}))
        response = requests.Response()
        response.status_code, response._content, response.url = status, body, request.url
        response.headers.update(headers)
        response.request = request
        return response

    def close(self):
        pass


def client(tmp_path, answers, monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = sc.Client(pace(tmp_path))
    adapter = Canned(answers)
    c.session.mount("https://", adapter)
    return c, adapter


def test_a_block_page_is_refused_and_its_host_not_asked_again(tmp_path, monkeypatch):
    page = (FIXTURES / "akamai_access_denied.html").read_bytes()
    c, adapter = client(tmp_path, {"https://www.example.gov/": (403, page, {})}, monkeypatch)
    out = sc.check_town({"geoid": GEOID, "name": "Example", "state": "MA", "website": "https://www.example.gov/"},
                        c, TODAY)
    assert out["result"] == "refused"
    assert out["refused"][0]["code"] == "network_block"
    asked = len(adapter.asked)
    with pytest.raises(sc.Skipped):
        c.get("https://www.example.gov/other")
    assert len(adapter.asked) == asked


def test_a_browser_check_is_refused(tmp_path, monkeypatch):
    page = (FIXTURES / "laserfiche_browser_check.html").read_bytes()
    c, _ = client(tmp_path, {"https://www.example.gov/": (403, page, {"cf-mitigated": "challenge"})}, monkeypatch)
    out = sc.check_town({"geoid": GEOID, "name": "Example", "state": "MA", "website": "www.example.gov/"}, c, TODAY)
    assert (out["result"], out["refused"][0]["code"]) == ("refused", "browser_check")


def test_a_429_stops_the_hosts_group(tmp_path, monkeypatch):
    c, _ = client(tmp_path, {"https://x.legistar.com/": (429, b"slow down", {"Retry-After": "86400"})}, monkeypatch)
    with pytest.raises(http.FetchError):
        c.get("https://x.legistar.com/")
    assert "legistar" in c.pace.limited_groups
    with pytest.raises(sc.Skipped):
        c.get("https://y.legistar.com/")


# ---- The run -----------------------------------------------------------------------------------------------------

class FakeClient:
    def __init__(self, p):
        self.pace, self.robots_seen, self.request_count, self.skipped = p, {}, 0, None


def towns(n):
    return [{"geoid": f"25{i:05d}", "name": f"T{i}", "state": "MA", "website": f"t{i}.gov"} for i in range(n)]


def test_a_run_writes_each_towns_observations(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "check_town", lambda town, client, today: {
        "geoid": town["geoid"], "result": "refused", "site_host": town["website"],
        "refused": [{"host": town["website"], "code": "browser_check"}]})
    out, logged = io.StringIO(), []
    start = datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc)
    counts = sc.run(towns(3), None, pace(tmp_path), out, start, start + timedelta(hours=8), threads=2,
                    make_client=FakeClient, log=logged.append, now=lambda: start)
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(lines) == 3 == counts["checked"] == len(logged)
    assert {o["source"] for o in lines} == {f"town/minutes/t{i}.gov" for i in range(3)}


def test_no_town_starts_near_the_stop_time(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "check_town", lambda *a: pytest.fail("started"))
    start = datetime(2026, 12, 16, 7, 15, tzinfo=timezone.utc)
    counts = sc.run(towns(2), None, pace(tmp_path), io.StringIO(), start, sc.stop_time(start, "07:30"),
                    make_client=FakeClient, log=lambda line: None, now=lambda: start)
    assert counts["not_started"] == 2 and counts["stopped"]


def test_a_stopped_run_starts_nothing_more(tmp_path, monkeypatch):
    p = pace(tmp_path)
    p.stop("stopped (SIGTERM)")
    monkeypatch.setattr(sc, "check_town", lambda *a: pytest.fail("started"))
    start = datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc)
    counts = sc.run(towns(2), None, p, io.StringIO(), start, start + timedelta(hours=8),
                    make_client=FakeClient, log=lambda line: None, now=lambda: start)
    assert counts["checked"] == 0 and counts["stopped"] == "stopped (SIGTERM)"


def test_the_stop_time_is_the_next_one():
    assert sc.stop_time(datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc), "07:30") == datetime(
        2026, 12, 16, 7, 30, tzinfo=timezone.utc)
    assert sc.stop_time(datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc), "07:30") == datetime(
        2026, 12, 16, 7, 30, tzinfo=timezone.utc)
