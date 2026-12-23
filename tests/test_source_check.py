"""The archive sources' recheck (pipeline/source_check.py): a town's check made its sources' observations, in the
form pipeline/coverage_state.py merges and named as the archive names its sources; which towns are checked; and
where a run paces and stops."""

import gzip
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
SITE = "https://www.example.gov"


def check(**fields) -> dict:
    return {"geoid": GEOID, "name": "Example", "website": SITE, "site_host": "www.example.gov",
            "home_url": SITE + "/", "result": "read", **fields}


def by_source(found: list[dict]) -> dict[str, dict]:
    return {o["source"]: o for o in found}


def docs(**counts) -> dict:
    """A summarize_docs() result: counts like agendas=3, hosts like hosts_agendas=[...]."""
    out = {}
    for kind in ("agendas", "minutes"):
        n = counts.get(kind, 0)
        out.update({kind: n, f"all_{kind}": counts.get(f"all_{kind}", n), f"newest_{kind}": "2026-12-01" if n else None,
                    f"hosts_{kind}": counts.get(f"hosts_{kind}", ["www.example.gov"] if n else [])})
    return out


# ---- From a check to observations --------------------------------------------------------------------------------

def test_a_refused_homepage_refuses_the_sites_minutes_source():
    found = sc.observations(check(result="refused", refused=[{"host": "www.example.gov", "code": "browser_check"}]),
                            None, AT)
    assert found == [{"geoid": GEOID, "source": "town/minutes/www.example.gov", "at": AT, "check": "recheck",
                      "website": SITE, "result": "refused", "code": "browser_check", "host": "www.example.gov"}]


def test_a_refused_homepage_refuses_every_source_the_state_has_on_its_host():
    previous = {"sources": {
        "town/agendas/www.example.gov": {}, "town/minutes/www.example.gov": {},
        "town/minutes/wordpress": {"observations": [{"host": "www.example.gov", "result": "readable"}]},
        "town/minutes/civicclerk": {}}}
    found = by_source(sc.observations(
        check(result="refused", refused=[{"host": "www.example.gov", "code": "network_block"}]), previous, AT))
    assert set(found) == {"town/agendas/www.example.gov", "town/minutes/www.example.gov", "town/minutes/wordpress"}
    assert {o["code"] for o in found.values()} == {"network_block"}


def test_a_homepage_that_didnt_answer_is_an_error():
    [o] = sc.observations(check(result="homepage error", error="ConnectTimeout"), None, AT)
    assert (o["result"], o["code"]) == ("error", "site_unreachable")


def test_a_check_cut_short_or_failed_observes_nothing():
    assert sc.observations(check(result="skipped"), None, AT) == []
    assert sc.observations(check(result="error"), None, AT) == []
    assert sc.observations(check(result="no website"), None, AT) == []


def test_readers_name_sources_as_the_archive_does():
    found = by_source(sc.observations(check(
        readers=["civicclerk", "archive", "wordpress"],
        reader_urls={"civicclerk": "https://exampletownma.api.civicclerk.com/v1", "archive": SITE,
                     "wordpress": SITE},
        reader_docs={"civicclerk": docs(agendas=12, hosts_agendas=["exampletownma.api.civicclerk.com"])}),
        None, AT))
    # CivicClerk's documents are on its API host; the Archive Center's on the town's; WordPress's reader has a vendor.
    assert set(found) == {"town/agendas/exampletownma.api.civicclerk.com", "town/minutes/www.example.gov",
                          "town/agendas/wordpress", "town/minutes/wordpress"}
    cc = found["town/agendas/exampletownma.api.civicclerk.com"]
    assert (cc["result"], cc["reader"], cc["reader_exists"], cc["vendor"], cc["docs_found"], cc["newest"]) == (
        "readable", "civicclerk", True, "civicclerk", 12, "2026-12-01")
    assert found["town/minutes/www.example.gov"]["platform"] == "CivicPlus"


@pytest.mark.parametrize("readers", [["agenda_center", "archive", "civicplus_calendar"],
                                     ["archive", "civicplus_calendar", "agenda_center"]])
def test_readers_on_one_host_leave_its_sources_to_the_one_that_listed_documents(readers):
    """A CivicPlus site's Archive Center and calendar are found beside its Agenda Center, on the same host, and list
    no documents in the check: the sources are the Agenda Center's."""
    fields = {"readers": readers, "reader_urls": dict.fromkeys(readers, SITE)}
    found = by_source(sc.observations(check(**fields, reader_docs={"agenda_center": docs(agendas=30, minutes=12)}),
                                      None, AT))
    assert {sid: (o["reader"], o["docs_found"]) for sid, o in found.items()} == {
        "town/agendas/www.example.gov": ("agenda_center", 30), "town/minutes/www.example.gov": ("agenda_center", 12)}
    # A refusal elsewhere on the host doesn't take them either.
    refused = [{"host": "www.example.gov", "code": "network_block", "url": SITE + "/Calendar.aspx"}]
    found = by_source(sc.observations(check(**fields, refused=refused,
                                            reader_docs={"agenda_center": docs(agendas=30, minutes=12)}), None, AT))
    assert {o["result"] for o in found.values()} == {"readable"}
    # An Agenda Center with agendas alone leaves the minutes to the Archive Center.
    found = by_source(sc.observations(check(**fields, reader_docs={"agenda_center": docs(agendas=30)}), None, AT))
    assert {sid: o["reader"] for sid, o in found.items()} == {
        "town/agendas/www.example.gov": "agenda_center", "town/minutes/www.example.gov": "archive"}


def test_a_reader_set_by_hand_is_named_so():
    [o, _] = sc.observations(check(readers=["revize"], reader_urls={"revize": SITE}), None, AT)
    assert o["reader"] == "by hand" and o["reader_exists"] is True and o["source"].endswith("/www.example.gov")


def test_a_reader_on_a_host_that_refused_is_refused():
    found = by_source(sc.observations(check(
        readers=["laserfiche"], reader_urls={"laserfiche": "https://records.example.gov/WebLink"},
        refused=[{"host": "records.example.gov", "code": "browser_check"}]), None, AT))
    assert set(found) == {"town/agendas/laserfiche", "town/minutes/laserfiche"}
    assert {o["result"] for o in found.values()} == {"refused"}


def test_a_listing_gives_the_kinds_it_has_documents_of_at_their_host():
    found = by_source(sc.observations(check(
        readers=[], marks=["Catalis GovOffice"], listing_url=SITE + "/minutes", listing_read=True,
        listing_docs=docs(minutes=9, hosts_minutes=["files.example.gov"])), None, AT))
    # A page of minutes says nothing of agendas, which may be on another page.
    assert set(found) == {"town/minutes/files.example.gov"}
    o = found["town/minutes/files.example.gov"]
    assert (o["result"], o["platform"], o["reader_exists"]) == ("readable", "Catalis GovOffice", False)


def test_old_documents_on_a_listing_are_not_none():
    [o] = sc.observations(check(readers=[], listing_url=SITE + "/minutes", listing_read=True,
                                listing_docs=docs(minutes=0, all_minutes=4, hosts_minutes=["www.example.gov"])),
                          None, AT)
    assert o["result"] == "readable" and o["docs_found"] == 0


@pytest.mark.parametrize("fields", [
    {},                                              # a page read with nothing dated on it
    {"page_reader_meetings": 5},
    {"listing_unread": 1},
])
def test_a_listing_with_no_dated_documents_says_nothing(fields):
    base = {"readers": [], "listing_url": SITE + "/minutes", "listing_read": True, "listing_links": 1}
    assert sc.observations(check(**{**base, **fields}), None, AT) == []


def test_a_refused_listing_refuses_the_sources_on_its_host_and_ends_nothing():
    refused = {"observations": [{"at": "2026-12-08", "result": "refused", "host": "www.example.gov",
                                 "code": "network_block"}]}
    previous = {"sources": {"town/agendas/www.example.gov": refused}}
    found = by_source(sc.observations(check(
        readers=[], listing_url=SITE + "/agendas", listing_unread=1,
        refused=[{"host": "www.example.gov", "code": "network_block"}]), previous, AT))
    assert {sid: o["result"] for sid, o in found.items()} == {"town/agendas/www.example.gov": "refused"}


def test_no_listing_link_on_a_homepage_says_nothing():
    # A menu this module can't follow looks the same as a site with no agendas or minutes.
    assert sc.observations(check(readers=[], marks=[], listing_links=0), None, AT) == []


def test_a_listing_on_a_vendors_host_is_named_by_its_vendor():
    [o] = sc.observations(check(readers=[], listing_url="https://example.iqm2.com/Citizens", listing_read=True,
                                listing_docs=docs(minutes=3, hosts_minutes=["example.iqm2.com"])), None, AT)
    assert o["source"] == "town/minutes/iqm2"


def test_a_reader_that_listed_documents_is_readable_whatever_else_refused():
    found = by_source(sc.observations(check(
        readers=["agenda_center"], reader_urls={"agenda_center": SITE},
        reader_docs={"agenda_center": docs(agendas=3, minutes=2)},
        refused=[{"host": "www.example.gov", "code": "network_block", "url": SITE + "/Calendar.aspx"}]), None, AT))
    assert {o["result"] for o in found.values()} == {"readable"}


def test_a_reader_that_listed_nothing_in_a_partial_check_says_nothing():
    assert sc.observations(check(readers=["wordpress"], reader_urls={"wordpress": SITE}, partial="x"), None, AT) == []


def test_no_observation_is_none():
    for fields in ({"listing_links": 0}, {"listing_url": SITE + "/minutes", "listing_read": True}, {"portal": 0}):
        assert all(o["result"] != "none" for o in sc.observations(check(readers=[], **fields), None, AT))


def test_a_page_of_links_the_reader_reads_needs_its_settings():
    [o, _] = sc.observations(check(readers=[], listing_url=SITE + "/boards", page_reader_meetings=5,
                                   listing_docs=docs(agendas=4, minutes=4)), None, AT)
    assert (o["reader"], o["reader_exists"], o["platform"]) == ("by hand", True, "page of links")


def test_a_refusal_seen_last_time_on_the_sites_host_ends_when_it_answers():
    refused = {"observations": [{"at": "2026-12-08", "result": "refused", "host": "www.example.gov"}]}
    previous = {"sources": {"town/minutes/www.example.gov": refused, "town/agendas/www.example.gov": refused}}
    found = by_source(sc.observations(check(readers=["wordpress"], reader_urls={"wordpress": SITE}), previous, AT))
    assert found["town/agendas/www.example.gov"]["result"] == "readable"
    found = by_source(sc.observations(check(readers=["wordpress"], reader_urls={"wordpress": SITE},
                                            partial="the helper failed"), previous, AT))
    assert "town/agendas/www.example.gov" not in found


def test_a_reader_shipped_since_a_source_was_seen_is_why_it_opens():
    previous = {"sources": {"town/agendas/wordpress": {"status": "no_reader"}}}
    found = by_source(sc.observations(check(readers=["wordpress"], reader_urls={"wordpress": SITE}), previous, AT,
                                      engine="v1.2.3"))
    assert found["town/agendas/wordpress"]["cause"] == "reader wordpress in v1.2.3"
    assert "cause" not in found["town/minutes/wordpress"]


def test_a_state_portal_is_named_as_the_archive_names_it():
    found = by_source(sc.observations(check(readers=[], portal=3), None, AT))
    assert found["state-portal/minutes/opengov"]["result"] == "readable"
    # None found in the portal's window says nothing; a town with no website still has its portal observed.
    assert not [s for s in by_source(sc.observations(check(readers=[], portal=0), None, AT)) if "portal" in s]
    found = by_source(sc.observations(check(result="no website", portal=2), None, AT))
    assert set(found) == {"state-portal/agendas/opengov", "state-portal/minutes/opengov"}


def test_two_rechecks_a_week_apart_confirm_a_block_in_the_coverage_state():
    rows = [{"state": "MA", "name": "Example", "kind": "town", "geoid": GEOID, "geo_type": "cousub",
             "population": "100", "population_vintage": "2025"}]
    refused = check(result="refused", refused=[{"host": "www.example.gov", "code": "browser_check"}])
    first = sc.observations(refused, None, "2026-12-01T23:00:00+00:00")
    state, _ = coverage_state.merge(None, "ma", rows, first, {}, {}, {"off": {}}, {}, date(2026, 12, 1))
    assert state["towns"][GEOID]["sources"]["town/minutes/www.example.gov"]["status"] == "blocked_unconfirmed"
    second = sc.observations(refused, state["towns"][GEOID], "2026-12-08T23:00:00+00:00")
    state, events = coverage_state.merge(state, "ma", rows, second, {}, {}, {"off": {}}, {}, date(2026, 12, 8))
    assert state["towns"][GEOID]["sources"]["town/minutes/www.example.gov"]["status"] == "blocked"
    assert [e["event"] for e in events] == ["blocked"]


# ---- Which towns -------------------------------------------------------------------------------------------------

ROWS = [{"state": "MA", "name": n, "geoid": g, "population": p} for n, g, p in
        (("Small", "2500001", "10"), ("Large", "2500002", "1,000"), ("Held", "2500003", "50"),
         ("Off", "2500004", "20"), ("Nosite", "2500005", "30"))]
WEBSITES = {"2500001": "small.gov", "2500002": "https://large.gov", "2500003": "held.gov", "2500004": "off.gov"}
OFF = {"off": {"2500004": "why"}}


def source(status, next_at=None, **fields):
    return {"status": status, "recheck": {"next_at": next_at}, **fields}


def test_given_towns_largest_first_switched_off_and_websiteless_left_out():
    problems = []
    towns = sc.select(ROWS, WEBSITES, None, OFF, "geoids", ["2500001", "2500002", "2500004", "2500005", "9999999"],
                      {}, TODAY, problems)
    assert [t["name"] for t in towns] == ["Large", "Small"]
    assert len(problems) == 3


def test_a_town_with_no_website_in_a_state_with_a_portal_is_still_checked():
    rows = [{"state": "RI", "name": "Portal", "geoid": "4400001", "population": "5"}]
    assert [t["name"] for t in sc.select(rows, {}, None, {}, "geoids", ["4400001"], {}, TODAY, [])] == ["Portal"]


def test_unheld_leaves_out_held_towns_and_towns_with_sites():
    previous = {"towns": {"2500003": {"sources": {"town/minutes/x": source("held")}}}}
    towns = sc.select(ROWS, WEBSITES, previous, OFF, "unheld", [], {"2500001": {}}, TODAY, [])
    assert [t["name"] for t in towns] == ["Large"]


def test_due_by_the_states_recheck_dates_and_new_towns():
    previous = {"towns": {
        "2500001": {"sources": {"town/minutes/a": source("blocked_unconfirmed", "2026-12-15")}},
        "2500002": {"sources": {"town/minutes/b": source("not_found", "2026-12-20")}},
        "2500003": {"sources": {"town/minutes/c": source("held", "2026-12-01")}},
    }}
    towns = sc.select(ROWS, {**WEBSITES, "2500005": "n.gov"}, previous, {}, "due", [], {}, TODAY, [])
    # Towns the state has no sources for yet come due on their own night of the month.
    new = {r["name"] for r in ROWS if r["geoid"] in ("2500004", "2500005") and sc.due(r["geoid"], None, TODAY)}
    assert sorted(t["name"] for t in towns) == sorted({"Small"} | new)


def test_a_reader_launch_comes_due_on_one_night_of_its_spread():
    s = source("no_reader", "2027-02-01", platform="CivicClerk",
               observations=[{"check": "recheck", "reader_exists": False, "at": "2026-12-01"}])
    record = {"sources": {"town/minutes/x": s}}
    nights = [d for d in range(sc.READER_SPREAD) if sc.due("2500001", record, TODAY + timedelta(days=d))]
    assert len(nights) == 1
    s["platform"] = "Wix"
    assert not any(sc.due("2500001", record, TODAY + timedelta(days=d)) for d in range(sc.READER_SPREAD))


# ---- Pacing and stopping -----------------------------------------------------------------------------------------

def pace(tmp_path, **kwargs):
    return sc.Pace(tmp_path, resolve=lambda host: "203.0.113.7", **kwargs)


def test_a_host_that_refused_is_the_refused_towns_own_and_others_partial(tmp_path):
    p = pace(tmp_path)
    p.refused("www.example.gov", 1)
    assert p.why_stopped("www.example.gov", 1)[1] == "own"
    assert p.why_stopped("www.example.gov", 2)[1] == "other"
    assert p.why_stopped("www.other.gov", 1) is None


def test_a_vendor_host_that_refused_stops_only_itself(tmp_path):
    # The helper asks vendors for tenants a town may not have: one refusal doesn't stop the vendor.
    p = pace(tmp_path)
    p.refused("a.portal.civicclerk.com", 1)
    assert p.why_stopped("b.portal.civicclerk.com", 2) is None


def test_vendors_that_ask_to_wait_stop_the_run_and_a_few_small_hosts_dont(tmp_path):
    p = pace(tmp_path)
    for n in range(40):
        p.why_stopped(f"h{n}.example.org", 1)  # groups seen
    p.groups_seen.update(f"net-198.51.{n}" for n in range(40))
    for n in range(3):
        p.limited(f"x{n}.example.org")
    assert not p.too_limited()
    p.limited("x.legistar.com")
    assert not p.too_limited()
    p.limited("y.primegov.com")
    assert p.too_limited()


def test_the_end_of_the_hours_stops_every_request(tmp_path):
    clock = [datetime(2026, 12, 16, 7, 0, tzinfo=timezone.utc)]
    p = pace(tmp_path, deadline=datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc), now=lambda: clock[0])
    assert p.why_stopped("www.example.gov", 1) is None
    clock[0] += timedelta(minutes=31)
    assert p.why_stopped("www.example.gov", 1)[1] == "run"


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
        response._content_consumed = True
        response.headers.update(headers)
        response.request = request
        return response

    def close(self):
        pass


def client(tmp_path, answers, monkeypatch, p=None):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = sc.Client(p or pace(tmp_path))
    adapter = Canned(answers)
    c.session.mount("https://", adapter)
    return c, adapter


TOWN = {"geoid": GEOID, "name": "Example", "state": "MA", "website": SITE + "/"}


def test_a_block_page_is_refused_and_its_host_not_asked_again(tmp_path, monkeypatch):
    page = (FIXTURES / "akamai_access_denied.html").read_bytes()
    c, adapter = client(tmp_path, {SITE + "/": (403, page, {})}, monkeypatch)
    out = sc.check_town(TOWN, c, TODAY)
    assert out["result"] == "refused"
    assert out["refused"][0]["code"] == "network_block"
    asked = len(adapter.asked)
    with pytest.raises(sc.NotAsked):
        c.get(SITE + "/other")
    assert len(adapter.asked) == asked


def test_a_browser_check_is_refused(tmp_path, monkeypatch):
    page = (FIXTURES / "laserfiche_browser_check.html").read_bytes()
    c, _ = client(tmp_path, {SITE + "/": (403, page, {"cf-mitigated": "challenge"})}, monkeypatch)
    out = sc.check_town({**TOWN, "website": "www.example.gov/"}, c, TODAY)
    assert (out["result"], out["refused"][0]["code"]) == ("refused", "browser_check")


def test_a_refusal_partway_through_a_towns_check_is_kept_and_the_check_goes_on(tmp_path, monkeypatch):
    block = (FIXTURES / "akamai_access_denied.html").read_bytes()
    home = b'<html><a href="/minutes">Minutes</a><a href="/agendas">Agendas</a></html>'
    c, _ = client(tmp_path, {SITE + "/": (200, home, {}), SITE + "/minutes": (403, block, {})}, monkeypatch)
    monkeypatch.setattr(sc.nt, "find_platform", lambda town, client: None)
    monkeypatch.setattr(sc.nt, "check_minutes", lambda town, client, sample: None)
    out = sc.check_town(TOWN, c, TODAY)
    assert out["result"] == "read" and not out.get("partial")
    assert [r["code"] for r in out["refused"]] == ["network_block"]
    found = sc.observations(out, None, AT)
    assert [(o["result"], o["code"]) for o in found] == [("refused", "network_block")]


@pytest.mark.parametrize("linked, partial", [(False, False), (True, True)])
def test_a_vendor_stopped_by_another_town_makes_this_check_partial_where_the_town_links_it(
        tmp_path, monkeypatch, linked, partial):
    p = pace(tmp_path)
    home = (b'<html><a href="https://exampletownma.portal.civicclerk.com">Meetings</a></html>' if linked
            else b"<html><p>Welcome</p></html>")
    c, _ = client(tmp_path, {SITE + "/": (200, home, {})}, monkeypatch, p)

    def find_platform(town, client):
        sc.nt.try_get(client, "https://exampletownma.api.civicclerk.com/v1/Events")
    monkeypatch.setattr(sc.nt, "find_platform", find_platform)
    monkeypatch.setattr(sc.nt, "check_minutes", lambda town, client, sample: None)
    p.limited("other.api.civicclerk.com")
    out = sc.check_town(TOWN, c, TODAY)
    assert out["result"] == "read"
    assert bool(out.get("partial")) is partial
    assert "home_page" not in out


def test_a_429_stops_the_hosts_group(tmp_path, monkeypatch):
    c, _ = client(tmp_path, {"https://x.legistar.com/": (429, b"slow down", {"Retry-After": "86400"})}, monkeypatch)
    with pytest.raises(http.FetchError):
        c.get("https://x.legistar.com/")
    assert "legistar" in c.pace.limited_groups
    with pytest.raises(sc.NotAsked):
        sc.Client(c.pace).get("https://y.legistar.com/")


def test_hosts_are_paced_across_the_runs_clients(tmp_path, monkeypatch):
    p = pace(tmp_path)
    waited = []
    monkeypatch.setattr(p.limiter, "wait", lambda key, interval, *a, **k: waited.append((key, interval)))
    for _ in range(2):
        c, _ = client(tmp_path, {}, monkeypatch, p)
        c._wait("www.example.gov", None, crawl_delay=10)
    assert waited.count(("www.example.gov", 10)) == 2
    assert ("group-net-203.0.113", 10) in waited


# ---- The run -----------------------------------------------------------------------------------------------------

class FakeClient:
    def __init__(self, p):
        self.pace, self.robots_seen, self.request_count, self.skipped = p, {}, 0, None


def towns(n):
    return [{"geoid": f"25{i:05d}", "name": f"T{i}", "state": "MA", "website": f"t{i}.gov"} for i in range(n)]


def refused_town(town, client, today):
    return {"geoid": town["geoid"], "result": "refused", "site_host": town["website"],
            "refused": [{"host": town["website"], "code": "browser_check"}]}


START = datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc)


def test_a_run_writes_its_observations_in_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "check_town", refused_town)
    monkeypatch.setattr(sc, "PART_TOWNS", 2)
    parts, logged = [], []
    counts = sc.run(towns(5), None, pace(tmp_path), parts.append, START + timedelta(hours=8), threads=1,
                    make_client=FakeClient, log=logged.append, now=lambda: START)
    assert [len(p) for p in parts] == [2, 2, 1]
    lines = [json.loads(line) for p in parts for line in p]
    assert counts["checked"] == 5 == len(lines) == len(logged)
    assert {o["source"] for o in lines} == {f"town/minutes/t{i}.gov" for i in range(5)}


def test_a_failing_town_doesnt_lose_the_others(tmp_path, monkeypatch):
    def flaky(town, client, today):
        if town["geoid"].endswith("1"):
            raise RuntimeError("a bug")
        return refused_town(town, client, today)
    monkeypatch.setattr(sc, "check_town", flaky)
    parts = []
    counts = sc.run(towns(3), None, pace(tmp_path), parts.append, START + timedelta(hours=8), threads=1,
                    make_client=FakeClient, log=lambda line: None, now=lambda: START)
    assert counts["failed"] == 1 and sum(len(p) for p in parts) == 2


def test_no_town_starts_near_the_end_of_the_hours(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "check_town", lambda *a: pytest.fail("started"))
    start = datetime(2026, 12, 16, 7, 15, tzinfo=timezone.utc)
    counts = sc.run(towns(2), None, pace(tmp_path), lambda lines: None, datetime(2026, 12, 16, 7, 30,
                                                                                    tzinfo=timezone.utc),
                    make_client=FakeClient, log=lambda line: None, now=lambda: start)
    assert counts["not_started"] == 2 and counts["stopped"]


def test_a_stopped_run_starts_nothing_more(tmp_path, monkeypatch):
    p = pace(tmp_path)
    p.stop("stopped (SIGTERM)")
    monkeypatch.setattr(sc, "check_town", lambda *a: pytest.fail("started"))
    counts = sc.run(towns(2), None, p, lambda lines: None, START + timedelta(hours=8), make_client=FakeClient,
                    log=lambda line: None, now=lambda: START)
    assert counts["checked"] == 0 and counts["stopped"] == "stopped (SIGTERM)"


@pytest.mark.parametrize("at, inside", [("15:00", True), ("23:59", True), ("03:00", True), ("07:29", True),
                                        ("07:31", False), ("12:00", False), ("14:35", True)])
def test_the_hours(at, inside):
    h, m = (int(x) for x in at.split(":"))
    start = datetime(2026, 12, 16, h, m, tzinfo=timezone.utc)
    found = sc.hours(start, "14:35-07:30")
    assert (found is not None) is inside
    if found:
        assert found[1].time().isoformat() == "07:30:00" and found[1] > start


@pytest.mark.parametrize("bad", ["99:99", "7", "24:00", "07:60"])
def test_a_time_that_isnt_one_is_refused(bad):
    with pytest.raises(ValueError):
        sc.clock(bad)


def test_main_refuses_to_start_after_start_by(tmp_path, monkeypatch, capsys):
    class Late(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(sc, "datetime", Late)
    municipalities = tmp_path / "m.csv"
    municipalities.write_text("state,name,geoid,population\nMA,A,2500001,1\n")
    assert sc.main(["ma", "--municipalities", str(municipalities), "--websites", str(municipalities),
                    "--geoids", "2500001", "--dry-run", str(tmp_path / "out")]) == sc.OUTSIDE_HOURS
    assert "after --start-by" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


# ---- seed --------------------------------------------------------------------------------------------------------

def test_seed_makes_an_earlier_runs_lines_observations(tmp_path):
    municipalities = tmp_path / "m.csv"
    municipalities.write_text("state,name,geoid,population\nVT,Barre,5003175,8000\nVT,Barre,5003250,7000\n"
                              "VT,Andover,5001300,500\n")
    websites = tmp_path / "w.csv"
    websites.write_text("state,geoid,website\nVT,5003175,https://www.barrecity.org\nVT,5003250,https://barretown.org\n"
                        "VT,5001300,http://andovervt.org\n")
    probes = tmp_path / "probes.jsonl.gz"
    lines = [
        {"state": "VT", "town": "Barre", "website": "https://barretown.org", "result": "refused",
         "refused": [{"host": "barretown.org", "kind": "browser check"}]},
        {"state": "VT", "town": "Andover", "website": "http://andovervt.org", "result": "read",
         "home_url": "http://andovervt.org/", "readers": [], "listing_url": "http://andovervt.org/minutes",
         "page_reader_meetings": 0, "docs_source": "site page", "minutes_12mo": 6, "newest_minutes": "2026-11-02"},
        {"state": "VT", "town": "Nowhere", "website": "", "result": "no website"},
    ]
    probes.write_bytes(gzip.compress("\n".join(json.dumps(x) for x in lines).encode()))
    out = tmp_path / "obs.jsonl"
    assert sc.main(["seed", "vt", str(probes), "--municipalities", str(municipalities), "--websites", str(websites),
                    "--at", "2026-12-14", "--check", "site-check-2026-12-14", "--out", str(out)]) == 0
    found = by_source(json.loads(line) for line in out.read_text().splitlines())
    assert found["town/minutes/barretown.org"]["geoid"] == "5003250"
    assert found["town/minutes/barretown.org"]["code"] == "browser_check"
    assert found["town/minutes/andovervt.org"]["result"] == "readable"
    assert {o["check"] for o in found.values()} == {"site-check-2026-12-14"}
    assert {o["at"] for o in found.values()} == {"2026-12-14T12:00:00+00:00"}


def test_each_client_of_a_run_has_its_own_id(tmp_path):
    p = pace(tmp_path)
    assert len({sc.Client(p).id for _ in range(20)}) == 20


def test_a_request_held_back_for_another_towns_429_isnt_this_towns_refusal(tmp_path, monkeypatch):
    c, _ = client(tmp_path, {}, monkeypatch)

    def held(self, url, *a, **k):
        raise http.RateLimited(f"{url}: asked to wait", 429, http.RATE_LIMITED_KIND)
    monkeypatch.setattr(sc.nt.Client, "get", held)
    with pytest.raises(sc.NotAsked):
        c.get("https://opengov.sos.ri.gov/x")
    assert c.refusals == [] and c.partial


def test_the_real_helper_on_a_plain_site_isnt_partial(tmp_path, monkeypatch):
    home = b"<html><head><title>Town of Example, Massachusetts</title></head><body>Welcome</body></html>"
    c, _ = client(tmp_path, {SITE + "/": (200, home, {})}, monkeypatch)
    out = sc.check_town(TOWN, c, TODAY)
    assert out["result"] == "read"
    assert not out.get("partial"), out.get("partial")


def test_no_town_starts_after_start_by(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "check_town", refused_town)
    clock = [START]

    def later(town, client, today):
        clock[0] += timedelta(hours=1)
        return refused_town(town, client, today)
    monkeypatch.setattr(sc, "check_town", later)
    counts = sc.run(towns(5), None, pace(tmp_path), lambda lines: None, START + timedelta(hours=8), threads=1,
                    make_client=FakeClient, log=lambda line: None, now=lambda: clock[0],
                    start_by=START + timedelta(hours=2, minutes=30))
    assert counts["checked"] == 3 and counts["not_started"] == 2 and counts["start_by"]


def test_a_town_with_no_sources_yet_is_due_one_night_a_month():
    nights = [d for d in range(sc.NEW_TOWN_PERIOD) if sc.due("2500001", {}, TODAY + timedelta(days=d))]
    assert len(nights) == 1


def test_a_refusal_after_a_redirect_is_the_hosts_that_gave_it(tmp_path, monkeypatch):
    page = (FIXTURES / "akamai_access_denied.html").read_bytes()
    c, _ = client(tmp_path, {SITE + "/minutes": (302, b"", {"Location": "https://records.example.net/m"}),
                             "https://records.example.net/m": (403, page, {})}, monkeypatch)
    with pytest.raises(http.FetchError):
        c.get(SITE + "/minutes")
    assert [r["host"] for r in c.refusals] == ["records.example.net"]


@pytest.mark.parametrize("status, body, headers", [
    # A homepage that answered, with Cloudflare's Turnstile on a contact form.
    (200, b'<html><title>Town of Example</title><div class="cf-turnstile"></div>'
          b'<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>Just a moment</html>', {}),
    # A missing page on a site behind Imperva, whose script is on every page.
    (404, b'<html><script src="/_Incapsula_Resource?SWJIYLWA=1"></script>Not found. Reference #18.0.1.a</html>', {}),
])
def test_block_words_on_a_page_that_isnt_a_refusal_arent_one(tmp_path, monkeypatch, status, body, headers):
    c, _ = client(tmp_path, {SITE + "/": (status, body, headers)}, monkeypatch)
    monkeypatch.setattr(sc.nt, "find_platform", lambda town, client: None)
    monkeypatch.setattr(sc.nt, "check_minutes", lambda town, client, sample: None)
    out = sc.check_town(TOWN, c, TODAY)
    assert out["result"] in ("read", "homepage error") and out["refused"] == []


# ---- Past a refused homepage: the town's meetings on a vendor's host ---------------------------------------------

PTOWN = {**TOWN, "name_repeats": False}


def refused_home(answers: dict) -> dict:
    block = (FIXTURES / "akamai_access_denied.html").read_bytes()
    return {SITE + "/": (403, block, {}), **answers}


def test_a_refused_towns_civicclerk_tenant_is_found_and_read(tmp_path, monkeypatch):
    api = "https://examplema.api.civicclerk.com/v1"
    events = {"value": [{"id": 1, "startDateTime": "2026-12-01T19:00:00",
                         "publishedFiles": [{"type": "Agenda", "fileId": 11}, {"type": "Minutes", "fileId": 12}]}]}
    url = sc.nt.civicclerk.events_url(api, TODAY - timedelta(days=365))
    c, _ = client(tmp_path, refused_home({url: (200, json.dumps(events).encode(), {})}), monkeypatch)
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["result"] == "refused" and out["readers"] == ["civicclerk"]
    found = by_source(sc.observations(out, None, AT))
    assert found["town/minutes/www.example.gov"]["result"] == "refused"
    readable = [o for o in found.values() if o["result"] == "readable"]
    assert {o["platform"] for o in readable} == {"CivicClerk"} and len(readable) == 2
    assert {o["host"] for o in readable} == {"examplema.api.civicclerk.com"}
    assert all(o["docs_found"] == 1 and o["reader_exists"] for o in readable)


def test_a_granicus_site_is_taken_only_where_it_names_the_town_in_its_state(tmp_path, monkeypatch):
    def page(where):
        return (200, f"<html><body><h1>{where}</h1>Granicus - MediaManager Login</body></html>".encode(), {})
    c, _ = client(tmp_path, refused_home({"https://example.granicus.com/": page("Example, CT"),
                                          "https://cityofexample.granicus.com/": page("City of Example, MA")}),
                  monkeypatch)
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["readers"] == ["granicus"]
    assert out["reader_urls"]["granicus"] == "https://cityofexample.granicus.com/"
    found = [o for o in sc.observations(out, None, AT) if o["result"] == "readable"]
    assert {(o["platform"], o["reader"], o["host"]) for o in found} == {
        ("Granicus", "by hand", "cityofexample.granicus.com")}


def test_an_iqm2_portals_dated_documents_are_counted(tmp_path, monkeypatch):
    host = "examplema.iqm2.com"
    row = ('<div class="Row MeetingRow"><a href="Detail_Meeting.aspx?ID=5" title="TUESDAY, DECEMBER 1, 2026  7:00 PM'
           '\nBoard:  Select Board\nType:  Regular Meeting\nStatus:  Scheduled">Select Board</a>'
           "<a href='FileOpen.aspx?Type=14&ID=1'>Agenda</a><a href='FileOpen.aspx?Type=15&ID=2'>Minutes</a></div>")
    url = sc.iqm2.calendar_url(host, TODAY - timedelta(days=365), TODAY + timedelta(days=60))
    c, _ = client(tmp_path, refused_home({url: (200, f"<form>{row}</form>".encode(), {})}), monkeypatch)
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["readers"] == ["iqm2"]
    assert out["reader_docs"]["iqm2"]["agendas"] == 1 == out["reader_docs"]["iqm2"]["minutes"]
    sources = {o["source"] for o in sc.observations(out, None, AT) if o["result"] == "readable"}
    assert sources == {"town/agendas/iqm2", "town/minutes/iqm2"}


def test_no_vendor_is_guessed_for_a_town_whose_name_the_state_repeats(tmp_path, monkeypatch):
    c, adapter = client(tmp_path, refused_home({}), monkeypatch)
    out = sc.check_town({**TOWN, "name_repeats": True}, c, TODAY)
    assert out["result"] == "refused" and not out.get("readers")
    assert "not guessed" in out["portals"]
    assert {sc._host(u) for u in adapter.asked} == {"www.example.gov"}


def test_a_refused_town_with_no_portal_is_only_refused(tmp_path, monkeypatch):
    c, adapter = client(tmp_path, refused_home({}), monkeypatch)
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["portals"] == "none found"
    assert [o["result"] for o in sc.observations(out, None, AT)] == ["refused"]
    asked = {sc._host(u) for u in adapter.asked} - {"www.example.gov"}
    assert asked == {"examplema.api.civicclerk.com", "webapi.legistar.com", "examplema.primegov.com",
                     "examplema.iqm2.com", "example.granicus.com", "cityofexample.granicus.com",
                     "townofexample.granicus.com", "example.civicweb.net"}


def test_a_homepage_that_answers_makes_no_guesses_of_these(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(sc, "vendor_portals", lambda *a: called.append(a))
    c, _ = client(tmp_path, {SITE + "/": (200, b"<html>Welcome</html>", {})}, monkeypatch)
    assert sc.check_town(PTOWN, c, TODAY)["result"] == "read"
    assert not called


@pytest.mark.parametrize("page, named", [
    ("Stamford, CT", True), ("Hartford CT 06103", True), ("Town of Example, Connecticut", True),
    ("City of Example, MA", False), ("Example County, CT", False), ("example, ct", False),
    ("<b>East</b>\n<i>Example</i>, Connecticut", True), ("Welcome to North Example, CT", False),
    ("The Example, CT site", True)])
def test_a_vendors_page_names_the_town_in_its_state(page, named):
    town = {"name": "East Example" if "East" in page else "Example", "state": "CT"}
    if page.startswith(("Stamford", "Hartford")):
        town["name"] = page.split(",")[0].split(" CT")[0]
    assert sc.names_town(page, town) is named


def test_a_name_two_of_a_states_municipalities_have_is_marked():
    rows = [{"geoid": "1", "name": "Washington", "state": "VT", "population": "900"},
            {"geoid": "2", "name": "Washington", "state": "VT", "population": "100"},
            {"geoid": "3", "name": "Barre", "state": "VT", "population": "8000"}]
    towns = sc.select(rows, {"1": "a.gov", "2": "b.gov", "3": "c.gov"}, None, {}, "geoids", ["1", "2", "3"], {},
                      TODAY, [])
    assert {t["geoid"]: t["name_repeats"] for t in towns} == {"1": True, "2": True, "3": False}


def test_a_town_not_known_to_have_its_own_name_is_guessed_at_nowhere(tmp_path, monkeypatch):
    c, adapter = client(tmp_path, refused_home({}), monkeypatch)
    out = sc.check_town(TOWN, c, TODAY)
    assert "not guessed" in out["portals"] and {sc._host(u) for u in adapter.asked} == {"www.example.gov"}


def test_names_that_differ_only_in_punctuation_are_one_tenant():
    rows = [{"geoid": "1", "name": "St. Example", "state": "VT"}, {"geoid": "2", "name": "St Example", "state": "VT"}]
    towns = sc.select(rows, {"1": "a.gov", "2": "b.gov"}, None, {}, "geoids", ["1", "2"], {}, TODAY, [])
    assert all(t["name_repeats"] for t in towns)


def test_a_browser_check_on_a_guess_keeps_the_homepages_refusal(tmp_path, monkeypatch):
    page = (FIXTURES / "laserfiche_browser_check.html").read_bytes()
    api = "https://examplema.api.civicclerk.com/v1"
    url = sc.nt.civicclerk.events_url(api, TODAY - timedelta(days=365))
    c, _ = client(tmp_path, refused_home({url: (403, page, {"cf-mitigated": "challenge"})}), monkeypatch)
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["result"] == "refused" and out["portals"].startswith("none found")
    found = sc.observations(out, None, AT)
    assert [(o["source"], o["result"]) for o in found] == [("town/minutes/www.example.gov", "refused")]


def test_an_answer_a_reader_cant_read_is_a_failed_guess_not_a_lost_town(tmp_path, monkeypatch):
    api = "https://examplema.api.civicclerk.com/v1"
    url = sc.nt.civicclerk.events_url(api, TODAY - timedelta(days=365))
    c, _ = client(tmp_path, refused_home({url: (200, b"[]", {})}), monkeypatch)
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["result"] == "refused" and "failed: civicclerk" in out["portals"]
    assert [o["result"] for o in sc.observations(out, None, AT)] == ["refused"]


def test_a_run_stopping_during_the_guesses_keeps_the_refusal(tmp_path, monkeypatch):
    c, _ = client(tmp_path, refused_home({}), monkeypatch)
    original = sc._iqm2

    def stop_then(client, town, today):
        client.pace.stop("the hours ended")
        return original(client, town, today)
    monkeypatch.setattr(sc, "GUESSES", (("iqm2", stop_then),))
    out = sc.check_town(PTOWN, c, TODAY)
    assert out["result"] == "refused" and out["portals"].startswith("cut short")
    assert [o["result"] for o in sc.observations(out, None, AT)] == ["refused"]
