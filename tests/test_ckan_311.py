"""Tests for 311 requests from a city's CKAN open data portal ([ckan_311]), run offline against real
rows of Boston's resource (tests/fixtures/ckan_311_rows.json)."""

import copy
import json
import re
import shutil
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from conftest import BUILT_AT, DATA_DIR
from fakes import FakeCKAN, ckan_rows
from pipeline import build_site, ckan, compute_311, fetch_ckan_311, source_311, update
from pipeline.config import load_config
from pipeline.http import FetchError

TZ = ZoneInfo("America/New_York")
# The day after the saved rows were read: the newest was opened on December 13, 2026.
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=TZ)
ROWS = ckan_rows()
WARDS_FILE = "test-wards.geojson"


def portal_config(config: dict) -> dict:
    """Gloucester's config with Boston's portal for its 311 requests instead of SeeClickFix."""
    config = copy.deepcopy(config)
    del config["seeclickfix"]
    config["ckan_311"] = {"domain": "data.boston.gov", "dataset": "311-service-requests",
                          "resource": "254adca6-64ab-4c5c-9fc0-a6da622be185", "since": "2025-08",
                          "publisher": "City of Boston", "wards_file": WARDS_FILE,
                          "license": "ODC PDDL", "license_url": "https://opendatacommons.org/licenses/pddl/1-0/"}
    ckan.check(config)
    return config


@pytest.fixture
def config():
    return portal_config(load_config("gloucester"))


@pytest.fixture
def data(tmp_path):
    # Boston's 22 wards with made-up populations, as a ward file gives them (no shapes: nothing is looked up in it).
    static = tmp_path / "static"
    static.mkdir()
    features = [{"type": "Feature", "geometry": None, "properties": {"ward": str(w), "precinct": "1", "district": f"{w}-1",
                                                                       "population_2020": 30000 + 100 * w}} for w in range(1, 23)]
    (static / WARDS_FILE).write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    return tmp_path


def load(data_dir):
    return json.loads((data_dir / "311" / "requests.json").read_text())


def status(data_dir):
    return json.loads((data_dir / "311" / "status.json").read_text())


def queries(client) -> list[dict]:
    return [{k: v[0] for k, v in parse_qs(urlsplit(u).query).items()} for u in client.urls]


def opened(row: dict, at: str, case: str, status: str = "In progress") -> dict:
    """A new request like row, opened at a time."""
    return {**row, "case_id": case, "open_date": at, "case_status": status, "close_date": None}


def test_every_request_since_the_first_month_is_saved(config, data):
    summary = fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    store = load(data)
    assert len(store) == len(ROWS) == summary["requests_total"] == summary["new"]
    assert summary["caught_up"] and summary["not_found"] == 0 and summary["looked_up"] == 0
    row = next(r for r in ROWS if r["case_status"] == "Closed")
    record = store[row["case_id"]]
    assert record["status"] == "closed" and record["status_detail"] == "Closed"
    # The city's local times, with the town's offset; a closed request's close date is when it was closed.
    assert record["created_at"] == row["open_date"] + record["created_at"][19:]
    assert record["created_at"][19:] in ("-04:00", "-05:00")
    assert record["updated_at"].startswith(row["close_date"][:19])
    assert compute_311.closed_time(record).isoformat() == record["updated_at"]
    assert record["category"] == row["case_topic"] and record["origin"] == row["report_source"]
    # The ward as the city numbers it, as text; a request with none isn't placed in one.
    assert record["ward"] == str(row["ward"])
    assert any(r["ward"] is None for r in store.values())
    # In progress, Submit and Needs Reallocation are open, with no date of their last change.
    assert {store[r["case_id"]]["status"] for r in ROWS if r["case_status"] != "Closed"} == {"open"}
    assert all(r["updated_at"] is None for r in store.values() if r["status"] == "open")
    # Nothing the pages don't use: no address, map point, or the areas not asked for.
    assert not any({"lat", "lng", "address", "detail", "type", "precinct", "district", "neighborhood"} & set(r)
                   for r in store.values())
    # The newest request's creation time, the resource's own local time, with the town's offset: freshness
    # compares it with an aware time.
    assert summary["portal_updated_at"] == max(r["open_date"] for r in ROWS) + "-05:00"
    assert datetime.fromisoformat(summary["portal_updated_at"]).tzinfo is not None


def test_the_reader_asks_only_for_the_columns_it_keeps(config, data):
    client = FakeCKAN()
    fetch_ckan_311.run(config, client, data, now=NOW)
    assert all(u.startswith("https://data.boston.gov/api/3/action/datastore_search?resource_id=254adca6-") for u in client.urls)
    pages = [q for q in queries(client) if q.get("limit") == str(fetch_ckan_311.PAGE_SIZE)]
    assert pages[0]["sort"] == "open_date asc, case_id asc"
    assert pages[0]["fields"] == "case_id,open_date,case_status,close_date,case_topic,report_source,ward"
    # The open requests, by the statuses that don't close one.
    open_page = next(q for q in pages if "filters" in q)
    assert set(json.loads(open_page["filters"])["case_status"]) == {"In progress", "Submit", "Needs Reallocation"}


def test_the_areas_the_town_names_are_kept(config, data):
    config["ckan_311"]["fields"] = {"precinct": "precinct", "district": "city_council_district",
                                    "neighborhood": "neighborhood", "type": "service_name"}
    ckan.check(config)
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    record = load(data)["BCS-00419808"]
    assert (record["ward"], record["precinct"], record["district"], record["neighborhood"]) == ("5", "4", "8", "Beacon Hill")
    assert record["type"] == "Dead Animal General"


def test_a_daily_run_reads_whats_new_and_whats_closed(config, data, monkeypatch):
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)
    rows = ckan_rows()
    client = FakeCKAN(rows)
    fetch_ckan_311.run(config, client, data, now=NOW)
    # The next day: two new requests, one closed of the newest, and one of the oldest still open.
    template = rows[-1]
    rows += [opened(template, "2026-12-14T08:00:00", "BCS-00500001"),
             opened(template, "2026-12-14T09:00:00", "BCS-00500002", "Closed") | {"close_date": "2026-12-14T11:00:00"}]
    newest_open = next(r for r in reversed(rows[:-2]) if r["case_status"] == "In progress")
    oldest_open = next(r for r in rows if r["case_status"] == "In progress")
    for r, closed in ((newest_open, "2026-12-14T10:00:00"), (oldest_open, "2026-12-14T10:30:00")):
        r.update(case_status="Closed", close_date=closed)
    client.urls.clear()
    later = NOW + timedelta(days=1)
    summary = fetch_ckan_311.run(config, client, data, now=later)
    store = load(data)
    assert summary["new"] == 2 and summary["changed"] == 2 and summary["caught_up"]
    assert store["BCS-00500002"]["status"] == "closed" and store["BCS-00500001"]["status"] == "open"
    for r in (newest_open, oldest_open):
        assert store[r["case_id"]]["status"] == "closed"
        assert store[r["case_id"]]["updated_at"] == r["close_date"] + "-05:00"
    # The new requests start after the last run's newest less three days, found back from the end: at
    # most a page more than those is read again.
    first_page = next(q for q in queries(client) if q.get("limit") == str(fetch_ckan_311.PAGE_SIZE))
    assert int(first_page["offset"]) > 0
    new_since = (datetime.fromisoformat(max(r["open_date"] for r in ROWS)) - fetch_ckan_311.OVERLAP).isoformat()
    wanted = sum(1 for r in rows if r["open_date"] >= new_since)
    read_new = summary["rows_read"] - summary["open_read"] - (summary["looked_up"] - summary["not_found"])
    assert wanted <= read_new <= wanted + fetch_ckan_311.PAGE_SIZE
    # Only the oldest, read as open in neither part, is looked up by id.
    lookups = [json.loads(q["filters"])["case_id"] for q in queries(client) if "case_id" in q.get("filters", "")]
    assert lookups == [[oldest_open["case_id"]]] and summary["looked_up"] == 1
    assert status(data)["portal_updated_at"] == "2026-12-14T09:00:00-05:00"


def test_a_request_the_city_loads_late_is_still_read(config, data, monkeypatch):
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)
    rows = ckan_rows()
    client = FakeCKAN(rows)
    fetch_ckan_311.run(config, client, data, now=NOW)
    template = rows[-1]
    # Opened before the last run's newest, and loaded after it ran: one within the overlap, one before it,
    # still open, and one before it, closed (missed: the city loads rows the day they're opened).
    rows += [opened(template, "2026-12-12T09:00:00", "BCS-00500003"),
             opened(template, "2026-01-15T09:00:00", "BCS-00500004"),
             opened(template, "2026-01-15T10:00:00", "BCS-00500005", "Closed") | {"close_date": "2026-01-16T10:00:00"}]
    fetch_ckan_311.run(config, client, data, now=NOW + timedelta(days=1))
    store = load(data)
    assert "BCS-00500003" in store and "BCS-00500004" in store and "BCS-00500005" not in store


def test_a_request_gone_from_the_resource_stays_as_it_was(config, data):
    rows = ckan_rows()
    client = FakeCKAN(rows)
    fetch_ckan_311.run(config, client, data, now=NOW)
    gone = next(r for r in rows if r["case_status"] == "In progress")
    rows.remove(gone)
    summary = fetch_ckan_311.run(config, client, data, now=NOW + timedelta(days=1))
    assert summary["not_found"] == 1 and load(data)[gone["case_id"]]["status"] == "open"


def test_a_long_history_is_read_over_runs_from_the_cursor(config, data, monkeypatch):
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)
    client = FakeCKAN()
    first = fetch_ckan_311.run(config, client, data, now=NOW, max_pages=12)
    # Finding where the first day starts, then pages until the cap: the open requests and lookups wait
    # until the history is read.
    assert not first["caught_up"] and first["portal_updated_at"] is None and first["open_read"] == 0
    assert 0 < first["new"] < len(ROWS) and first["new"] % 40 == 0
    cursor = json.loads((data / "311" / "sync.json").read_text())["cursor"]
    assert cursor == sorted(r["open_date"] for r in ROWS)[first["new"] - 1]
    second = fetch_ckan_311.run(config, client, data, now=NOW, max_pages=100)
    assert second["caught_up"] and len(load(data)) == len(ROWS) and second["open_read"] > 0


def test_a_row_moved_while_the_run_reads_is_read_next_run(config, data, monkeypatch):
    """The city's load adds an open request before the rows being paged, partway through each part: the
    pages after it start a row early, so none is skipped. The one added while the new requests are read
    is read with the open ones; the one added while those are read, the next run."""
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)
    rows = ckan_rows()
    template = rows[-1]

    pages = {"new": 0, "open": 0}

    def load_runs(portal):
        query = queries(portal)[-1]
        if query.get("limit") != "40":
            return
        part = "open" if "case_status" in query.get("filters", "") else "new"
        pages[part] += 1
        # The third page of each part: a row added at the start of both orders.
        if pages[part] == 3:
            rows.append(opened(template, "2025-08-01T00:00:01", f"BCS-0000000{part[0]}"))
    client = FakeCKAN(rows, on_page=load_runs)
    fetch_ckan_311.run(config, client, data, now=NOW)
    assert set(load(data)) == {r["case_id"] for r in ROWS} | {"BCS-0000000n"}
    client.on_page = None
    fetch_ckan_311.run(config, client, data, now=NOW)
    assert set(load(data)) == {r["case_id"] for r in rows} and len(rows) == len(ROWS) + 2


def test_a_failed_read_keeps_what_was_read_and_fails_the_step(config, data, monkeypatch):
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)

    def fail_late(portal):
        # The third page of new requests.
        portal.failing = sum(q.get("limit") == "40" for q in queries(portal)) == 3
    with pytest.raises(FetchError, match="503"):
        fetch_ckan_311.run(config, FakeCKAN(on_page=fail_late), data, now=NOW)
    saved = len(load(data))
    assert 0 < saved < len(ROWS)
    assert status(data)["errors"] and not status(data)["caught_up"]
    # A failed run isn't an update: the first one has none yet.
    assert status(data)["updated_at"] is None and status(data)["checked_at"] == NOW.isoformat(timespec="seconds")
    # The next run goes on from the last row saved.
    assert fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)["new"] == len(ROWS) - saved


def test_a_portal_that_answers_without_success_fails_the_step(config, data):
    config["ckan_311"]["resource"] = "00000000-0000-0000-0000-000000000000"
    with pytest.raises(FetchError, match="datastore_search failed"):
        fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)


def test_requests_before_the_first_month_are_left_out_until_it_moves(config, data):
    config["ckan_311"]["since"] = "2026-09"
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    later = {r["case_id"] for r in ROWS if r["open_date"] >= "2026-09-01"}
    assert set(load(data)) == later
    config["ckan_311"]["since"] = "2025-08"
    summary = fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    assert summary["new"] == len(ROWS) - len(later) and len(load(data)) == len(ROWS)


def test_an_old_request_kept_while_open_is_still_closed(config, data, monkeypatch):
    """A request from before the first day kept (the chart's first month moved past it) is kept while
    open, and read when it closes, not looked up every day after."""
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)
    rows = ckan_rows()
    client = FakeCKAN(rows)
    fetch_ckan_311.run(config, client, data, now=NOW)
    oldest_open = next(r for r in rows if r["case_status"] == "In progress")
    later = datetime(2027, 9, 1, 12, 0, tzinfo=TZ)
    assert fetch_ckan_311.first_day(config["ckan_311"], later) > oldest_open["open_date"]
    fetch_ckan_311.run(config, client, data, now=later)
    assert load(data)[oldest_open["case_id"]]["status"] == "open"
    oldest_open.update(case_status="Closed", close_date="2027-09-01T09:00:00")
    summary = fetch_ckan_311.run(config, client, data, now=later + timedelta(days=1))
    assert load(data)[oldest_open["case_id"]]["status"] == "closed" and summary["looked_up"] == 1
    assert fetch_ckan_311.run(config, client, data, now=later + timedelta(days=2))["looked_up"] == 0


def test_missing_saved_requests_stop_the_run(config, data):
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    (data / "311" / "requests.json").unlink()
    with pytest.raises(FetchError, match="saved 311 requests are missing"):
        fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)


@pytest.mark.parametrize("change, message", [
    ({"since": "2025"}, "since must be a month"),
    ({"domain": "https://data.boston.gov"}, "domain must be the portal's host name"),
    ({"resource": "311-service-requests"}, "resource must be the resource's id"),
    ({"dataset": "311 Service Requests"}, "dataset must be the dataset's name"),
    ({"resource": None}, "needs resource"),
    ({"publisher": ""}, "needs publisher"),
    ({"fields": {"address": "full_address"}}, "fields names address"),
    ({"fields": {"closed": ""}}, "can't leave out closed"),
    ({"fields": {"status": "case status"}}, "columns the reader can't ask for"),
    ({"wards_file": None}, "needs wards_file"),
    ({"license_url": None}, "license and license_url go together"),
    ({"closed_statuses": []}, "closed_statuses must be a list"),
    ({"max_pages_per_run": 0}, "max_pages_per_run must be"),
])
def test_a_table_that_cant_work_stops_the_load(config, change, message):
    config["ckan_311"].update(change)
    config["ckan_311"] = {k: v for k, v in config["ckan_311"].items() if v is not None}
    with pytest.raises(SystemExit, match=message):
        ckan.check(config)


@pytest.mark.parametrize("other", ["seeclickfix", "socrata_311"])
def test_a_town_has_one_311_source(config, other):
    config[other] = {}
    with pytest.raises(SystemExit, match=f"also has \\[{other}\\]"):
        ckan.check(config)


def test_a_resource_without_wards(config, data):
    config["ckan_311"]["fields"] = {"ward": ""}
    del config["ckan_311"]["wards_file"]
    ckan.check(config)
    assert not source_311.has_areas(config)
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    assert not any("ward" in r for r in load(data).values())
    sc = compute_311.compute(config, data, now=NOW)
    assert sc["by_ward"] == [] and sc["wards"] == []


def test_the_scorecard_leaves_out_what_the_portal_doesnt_record(config, data):
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    sc = compute_311.compute(config, data, now=NOW)
    in_year = [r for r in ROWS if r["open_date"] >= "2025-12-14"]
    assert sc["overall"]["received"] == len(in_year)
    assert sc["overall"]["closed"] == sum(r["case_status"] == "Closed" for r in in_year)
    assert sc["overall"]["time_to_close"]["median"] is not None
    assert sc["overall"]["time_to_acknowledge"]["median"] is None and "repeats" not in sc
    # No date of an open request's last change: none counted as without an update, though some are open over a year.
    assert sc["backlog"]["no_update"]["count"] == 0 and sc["backlog"]["buckets"][-1]["count"] > 0
    wards = {w["ward"]: w for w in sc["by_ward"]}
    assert "5" in wards and "outside" in wards and wards["outside"]["per_1000_residents"] is None
    assert wards["5"]["per_1000_residents"] == round(wards["5"]["received"] / 30500 * 1000, 1)
    assert sc["data_since"] == "2025-08-01"


def test_a_closed_request_without_a_close_date_is_left_out_of_the_time_to_close(config, data):
    rows = ckan_rows()
    for r in rows:
        if r["case_status"] == "Closed":
            r["close_date"] = None
            break
    fetch_ckan_311.run(config, FakeCKAN(rows), data, now=NOW)
    sc = compute_311.compute(config, data, now=NOW)
    in_year = [r for r in rows if r["case_status"] == "Closed" and r["open_date"] >= "2025-12-14"]
    assert sc["overall"]["closed"] == len(in_year)
    assert sc["overall"]["time_to_close"]["n"] == sum(1 for r in in_year if r["close_date"])
    # Nor counted as open a week ago: only requests open now or closed since were.
    week_ago = (NOW - timedelta(days=7)).replace(tzinfo=None).isoformat()
    assert sc["backlog"]["open_week_ago"] == sum(
        1 for r in rows if r["open_date"] <= week_ago and (r["case_status"] != "Closed" or (r["close_date"] or "") > week_ago))


def test_the_update_runs_the_portals_steps(config):
    steps = {s.name: s for s in update.SOURCES}
    fetch = steps["Fetch 311 requests from a CKAN portal"]
    assert fetch.module == "pipeline.fetch_ckan_311" and fetch.tables() == ("ckan_311",)
    assert "ckan_311" in steps["Compute 311 scorecard"].tables()
    assert source_311.table(config) == "ckan_311"


# Links to this site's own pages and anchors, as site_checks/test_town_site.py checks them.
LINK = re.compile(r'href="(/[^"#?]*)(?:#([^"]*))?"')


def test_a_ckan_towns_311_pages(config, data, tmp_path, monkeypatch):
    fetch_ckan_311.run(config, FakeCKAN(), data, now=BUILT_AT)
    site_data = tmp_path / "site-data"
    shutil.copytree(DATA_DIR, site_data)
    shutil.rmtree(site_data / "311")
    shutil.copytree(data / "311", site_data / "311")
    shutil.copy(data / "static" / WARDS_FILE, site_data / "static" / WARDS_FILE)
    sc = compute_311.compute(config, site_data, now=BUILT_AT)
    # A big city's month: more open requests than the page lists.
    recent = sc["recent_open"]["requests"]
    assert recent
    sc["recent_open"]["requests"] = [{**recent[0], "id": f"R{i}", "category": f"Kind {i:03d}"} for i in range(250)]
    compute_311.save_json(site_data / "311" / "scorecard.json", sc)
    config["ckan_311"]["report_url"] = "https://www.boston.gov/departments/boston-311"
    config["site"]["languages"] = ["en", "es"]
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=site_data, now=BUILT_AT)

    page = (out / "311" / "index.html").read_text()
    plain = re.sub(r' class="external" target="_blank" rel="noopener"|<span class="visually-hidden"> \(opens in new tab\)</span>', "", page)
    assert "cknowledg" not in page and "leaflet" not in page and 'id="repeats"' not in page
    assert 'id="no-update"' not in page
    assert 'href="https://www.boston.gov/departments/boston-311"' in page
    assert ("Data from City of Boston's open data portal, "
            '<a href="https://data.boston.gov/dataset/311-service-requests">data.boston.gov</a>, used under the '
            '<a href="https://opendatacommons.org/licenses/pddl/1-0/">ODC PDDL</a> license.') in plain
    assert "seeclickfix" not in page.lower()
    # The newest 200 listed, and every one in the download.
    listed = page[page.index('id="recent"'):page.index('id="recent"') + page[page.index('id="recent"'):].index("</ol>")]
    assert listed.count("<li>") == 200 and "250 requests from the past 30 days are still open." in page
    assert "Kind 199" in listed and "Kind 200" not in listed
    assert "The newest 200 are listed. Every one is in the CSV download." in page
    assert len((out / "311" / "data" / "recent-open.csv").read_text().splitlines()) == 251

    methodology = (out / "311" / "methodology" / "index.html").read_text()
    assert "Every request since August 2025, checked daily." in methodology
    assert "its latest status, and when it was closed" in methodology and "when it was set" not in methodology
    assert "No update in over a year" not in methodology and "seeclickfix" not in methodology.lower()
    about = (out / "about" / "index.html").read_text()
    assert "<strong>311 requests:</strong> City of Boston's" in about and "SeeClickFix" not in about
    assert "311 requests keep the city's open data license" in about
    assert "cuándo se cerró" in (out / "es" / "311" / "methodology" / "index.html").read_text()

    for path in (out / "311").rglob("*.html"):
        html = path.read_text()
        for href, anchor in LINK.findall(html):
            if href.startswith("/static/"):
                continue
            target = out / href.lstrip("/") / ("index.html" if href.endswith("/") else "")
            assert target.exists(), f"{path}: {href}"
            if anchor:
                assert f'id="{anchor}"' in target.read_text(), f"{path}: {href}#{anchor}"


@pytest.mark.parametrize("first, probes", [(9970, 1), (9000, 10), (10, 15)])
def test_where_new_requests_start_is_found_a_row_at_a_time(first, probes):
    """A row an hour: the start of the newest is found with one row asked for, an older one by
    stepping back and halving, never more than a page early."""
    hours = [datetime(2025, 1, 1) + timedelta(hours=h) for h in range(10000)]
    client = FakeCKAN([{"case_id": f"C{h:05d}", "open_date": t.isoformat()} for h, t in enumerate(hours)])
    portal = ckan.Portal({"domain": "data.boston.gov", "resource": client.resource}, client)
    offset = portal.start_of(hours[first].isoformat(), 40)
    assert first - 40 <= offset <= first
    assert sum(q.get("limit") == "1" for q in queries(client)) == probes


def test_a_portal_that_serves_fewer_rows_than_asked_is_read_to_the_end(config, data, monkeypatch):
    """A portal whose rows_max is below the page asked for: each page is short of the limit asked, not of
    the one used, so the run reads on."""
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 100)
    summary = fetch_ckan_311.run(config, FakeCKAN(rows_max=30), data, now=NOW)
    assert summary["caught_up"] and len(load(data)) == len(ROWS) and summary["open_read"] == sum(
        r["case_status"] != "Closed" for r in ROWS)


def test_a_row_without_a_creation_time_or_after_now_doesnt_move_the_cursor(config, data):
    rows = ckan_rows()
    rows += [opened(rows[-1], None, "BCS-00500006"), opened(rows[-1], "2027-12-13T10:00:00", "BCS-00500007")]
    client = FakeCKAN(rows)
    fetch_ckan_311.run(config, client, data, now=NOW)
    assert json.loads((data / "311" / "sync.json").read_text())["cursor"] == max(r["open_date"] for r in ROWS)
    # The next run starts from there, and reads a request opened since.
    rows.append(opened(rows[0], "2026-12-14T08:00:00", "BCS-00500008"))
    assert fetch_ckan_311.run(config, client, data, now=NOW + timedelta(days=1))["caught_up"]
    assert "BCS-00500008" in load(data)


def test_a_request_gone_from_the_resource_is_removed_after_a_few_runs(config, data):
    rows = ckan_rows()
    client = FakeCKAN(rows)
    fetch_ckan_311.run(config, client, data, now=NOW)
    gone = next(r for r in rows if r["case_status"] == "In progress")
    rows.remove(gone)
    for day in range(1, fetch_ckan_311.GONE_AFTER + 1):
        summary = fetch_ckan_311.run(config, client, data, now=NOW + timedelta(days=day))
        assert summary["not_found"] == 1
    record = load(data)[gone["case_id"]]
    assert record["removed"] and record["status"] == "open"
    open_now = compute_311.compute(config, data, now=NOW)["backlog"]["open"]
    assert open_now == sum(r["case_status"] != "Closed" for r in rows)
    # No longer looked up; read again, as any request, if it comes back.
    assert fetch_ckan_311.run(config, client, data, now=NOW + timedelta(days=9))["looked_up"] == 0
    rows.append(gone)
    fetch_ckan_311.run(config, client, data, now=NOW + timedelta(days=10))
    assert not {"removed", "missing_lookups"} & set(load(data)[gone["case_id"]])


def test_since_moved_earlier_reads_again_only_when_the_first_day_moves(config, data, monkeypatch):
    monkeypatch.setattr(fetch_ckan_311, "PAGE_SIZE", 40)

    def new_rows(summary):
        return summary["rows_read"] - summary["open_read"] - (summary["looked_up"] - summary["not_found"])
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    # Earlier than the first day read: every request since the new one is read again.
    config["ckan_311"]["since"] = "2024-01"
    assert fetch_ckan_311.first_day(config["ckan_311"], NOW) == "2024-12-01"
    assert new_rows(fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)) == len(ROWS)
    # Earlier still, but before the monthly chart's first month: the first day kept is the same, and
    # only the last few days' are read (here, the day the saved rows end on, which holds most of them).
    config["ckan_311"]["since"] = "2023-01"
    newest = sum(r["open_date"] >= "2026-12-10" for r in ROWS)
    assert newest <= new_rows(fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)) <= newest + 40 < len(ROWS)


def test_lookups_fit_in_an_address():
    ids = [f"{i:08d}-0000-0000-0000-000000000000" for i in range(500)]
    batches = list(fetch_ckan_311.batches(ids))
    assert sum(batches, []) == ids and len(batches) > 1
    assert all(len(json.dumps(b)) <= fetch_ckan_311.LOOKUP_CHARS for b in batches)


def test_a_portal_time_saved_without_its_zone_is_kept_with_the_towns_offset(config, data, monkeypatch):
    """A status.json written before the time had its offset ("2026-12-14T11:26:33"): a run that doesn't read every
    part keeps the last one's, now with the town's offset."""
    fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW)
    path = data / "311" / "status.json"
    saved = json.loads(path.read_text())
    path.write_text(json.dumps({**saved, "portal_updated_at": "2026-12-14T11:26:33"}))
    summary = fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW, max_pages=0)
    assert not summary["caught_up"] and summary["portal_updated_at"] == "2026-12-14T11:26:33-05:00"
    # One that doesn't read as a time is dropped, not a stop.
    path.write_text(json.dumps({**saved, "portal_updated_at": "yesterday"}))
    assert fetch_ckan_311.run(config, FakeCKAN(), data, now=NOW, max_pages=0)["portal_updated_at"] is None
