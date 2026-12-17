"""The daily alert's causes: towns' problems grouped by the platform or reader of their source and the kind of error."""

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from pipeline import alerts, network

AT = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


def stamp(days_ago: float) -> str:
    return (AT - timedelta(days=days_ago)).isoformat(timespec="seconds")


def browser_check(step: str, url: str) -> dict:
    return {"name": step, "ok": False, "error": f"answered with a browser check: {url}; exited with status 1",
            "browser_check": [url], "error_kind": "browser_check", "error_status": 403}


def town(root, name: str, config: str, record: dict) -> None:
    folder = root / "towns" / name
    (folder / "config").mkdir(parents=True)
    (folder / "config" / f"{name.split('-')[0]}.toml").write_text(config)
    (folder / "data").mkdir()
    (folder / "data" / network.RUN_RECORD).write_text(json.dumps(record))


def behind_record(steps: list[dict], since: dict | None = None, sources: list[dict] | None = None, **more) -> dict:
    record = {"finished_at": stamp(0.2), "fetched": True, "deployed": True, "stale": True,
              "last_good_at": stamp(7), "steps": [], "update": {"steps": steps}, "sources": sources or [], **more}
    if since is not None:
        record["problems_since"] = since
    return record


PAGE = '[page_meetings]\npage_url = "https://www.{host}/school-committee/meetings"\nsource_name = "{host}"\n' \
       'since = "2026-07-01"\nbody = "School Committee"\n{extra}'
FINALSITE = '[finalsite_meetings]\npage_url = "https://www.{host}/board/meetings"\nsource_name = "{host}"\n'
SCHEDULE = '[schedule_meetings]\nurl = "https://www.{host}/school-committee/dates"\nsource_name = "{host}"\n{extra}'


def six_finalsite_towns(root, since: dict | None = None, extra: str = "") -> None:
    """Six towns whose school districts' sites are all Finalsite's, read by three readers: the Finalsite reader,
    and, for four, a page of links or a schedule, readers of any site, whose hosts the towns' earlier good fetches
    saw on Finalsite (the run record's platforms, pipeline/platforms.py). No config names a platform."""
    key = "platform:finalsite|browser_check"
    for n in range(2):
        host = f"district{n}.org"
        town(root, f"finalsite{n}-ma", FINALSITE.format(host=host), behind_record(
            [browser_check("Fetch school board meetings", f"https://www.{host}/board/meetings")],
            {key: since[n]} if since else None,
            [{"label": "School Committee (district website)", "file": "meetings/finalsite_status.json",
              "max_days": 3, "stale": True}]))
    for n in range(2, 5):
        host = f"district{n}.org"
        town(root, f"page{n}-ma", PAGE.format(host=host, extra=extra), behind_record(
            [browser_check("Fetch school board documents", f"https://www.{host}/school-committee/meetings")],
            {key: since[n]} if since else None,
            [{"label": "School Committee meetings (school district website)", "file": "meetings/page_status.json",
              "max_days": 3, "stale": True}], platforms={f"www.{host}": "Finalsite"}))
    host = "district5.org"
    town(root, "schedule5-ma", SCHEDULE.format(host=host, extra=extra), behind_record(
        [browser_check("Fetch meetings", f"https://www.{host}/school-committee/dates")],
        {key: since[5]} if since else None,
        [{"label": "Meetings (Agenda Center)", "file": "meetings/status.json", "max_days": 2, "stale": True}],
        platforms={f"www.{host}": "Finalsite"}))


def causes(root):
    return network.alert_causes(root, network.behind(root, 30, AT), AT)


def test_six_towns_of_one_platform_answering_with_a_browser_check_are_one_cause(tmp_path):
    six_finalsite_towns(tmp_path)
    found = causes(tmp_path)
    assert len(found) == 1
    cause = found[0]
    assert cause["key"] == "platform:finalsite|browser_check" and cause["subject"] == "Finalsite"
    assert cause["severity"] == alerts.PLATFORM and cause["town_count"] == 6
    assert cause["kind_text"] == "answered with a browser check (HTTP 403)"
    text = alerts.what_broke_text(found)
    lines = [line for line in text.splitlines() if line.startswith("1. ")]
    assert len(lines) == 1 and text.count("\n2. ") == 0
    assert "**Finalsite**: answered with a browser check (HTTP 403), since Dec 1" in lines[0]
    assert "6 towns (finalsite0-ma, finalsite1-ma, page2-ma and 3 more)" in lines[0]
    # Each town's source behind is the same cause, not one more line: its step failed.
    assert "behind" not in text


def test_without_a_platform_a_source_is_grouped_by_its_reader(tmp_path):
    for n in range(3):
        host = f"district{n}.org"
        town(tmp_path, f"page{n}-ma", PAGE.format(host=host, extra=""), behind_record(
            [browser_check("Fetch school board documents", f"https://www.{host}/school-committee/meetings")]))
    found = causes(tmp_path)
    assert [(c["key"], c["town_count"], c["severity"]) for c in found] == [
        ("reader:page_meetings|browser_check", 3, alerts.PLATFORM)]
    assert found[0]["subject"] == "school district's website ([page_meetings] reader)"


def test_a_citys_own_page_reader_is_named_as_the_citys_website(tmp_path):
    """A city's own [page_meetings] (school = false) is named as the city's website, and grouped apart from the
    school districts' readers that are named otherwise."""
    for n in range(2):
        host = f"district{n}.org"
        town(tmp_path, f"page{n}-ma", PAGE.format(host=host, extra=""), behind_record(
            [browser_check("Fetch school board documents", f"https://www.{host}/school-committee/meetings")]))
    town(tmp_path, "city-ma", PAGE.format(host="city.gov", extra="school = false\n"), behind_record(
        [browser_check("Fetch school board documents", "https://www.city.gov/school-committee/meetings")]))
    found = {c["key"]: c for c in causes(tmp_path)}
    assert found["reader:page_meetings:city|browser_check"]["subject"] == "city's website ([page_meetings] reader)"
    assert found["reader:page_meetings|browser_check"]["town_count"] == 2


def test_a_host_two_steps_read_counts_once_for_its_reader(tmp_path):
    """A district's page and its schedule on one host, both refused: the page's reader and the schedule's (read
    by the city's step) are a cause each, and the officials check refused there is the page's."""
    config = PAGE.format(host="d.org", extra="") + SCHEDULE.format(host="d.org", extra="")
    town(tmp_path, "medford-ma", config, behind_record([
        browser_check("Fetch meetings", "https://www.d.org/school-committee/dates"),
        browser_check("Fetch school board documents", "https://www.d.org/school-committee/meetings")]))
    keys = sorted(c["key"] for c in causes(tmp_path))
    assert keys == ["reader:page_meetings|browser_check", "reader:schedule_meetings|browser_check"]


def test_new_worse_and_ongoing(tmp_path):
    # Every town's problem found in the last day: new.
    six_finalsite_towns(tmp_path / "new", since=[stamp(0.2)] * 6)
    cause = causes(tmp_path / "new")[0]
    assert (cause["new"], cause["worse"], cause["ongoing"]) == (True, False, False)
    assert "**new**" in alerts.what_broke_text([cause])
    # Two towns a week, four today: worse.
    six_finalsite_towns(tmp_path / "worse", since=[stamp(7), stamp(7)] + [stamp(0.2)] * 4)
    cause = causes(tmp_path / "worse")[0]
    assert (cause["new"], cause["worse"], cause["ongoing"]) == (False, True, False)
    assert cause["new_towns"] == ["page2-ma", "page3-ma", "page4-ma", "schedule5-ma"]
    assert cause["since"] == stamp(7) and "**worse**: 4 more today" in alerts.what_broke_text([cause])
    # All a day or two old: ongoing, and not escalated yet.
    six_finalsite_towns(tmp_path / "ongoing", since=[stamp(2)] * 6)
    cause = causes(tmp_path / "ongoing")[0]
    assert (cause["new"], cause["worse"], cause["ongoing"], cause["escalated"]) == (False, False, True, False)
    assert "ongoing, 2 days" in alerts.what_broke_text([cause])


def test_a_cause_ongoing_three_days_is_escalated(tmp_path):
    six_finalsite_towns(tmp_path, since=[stamp(3)] * 6)
    cause = causes(tmp_path)[0]
    assert cause["escalated"] and cause["days_open"] == 3
    assert "**still broken after 3 days**" in alerts.what_broke_text([cause])


def test_a_record_from_before_problems_since_dates_a_failure_by_the_last_good_update(tmp_path):
    six_finalsite_towns(tmp_path)
    cause = causes(tmp_path)[0]
    assert cause["since"] == stamp(7) and cause["since_known"] and cause["escalated"]
    # A check to make has no such date: it's said to be from this run or before, and isn't new.
    town(tmp_path, "lawrence-ma", "", {"finished_at": stamp(0.2), "fetched": True, "deployed": True,
                                       "stale": False, "last_good_at": stamp(0.2), "steps": [],
                                       "corrections": ["City Council 2026-10-27 minutes"]})
    review = next(c for c in causes(tmp_path) if c["kind"] == "correction")
    assert not review["new"] and not review["since_known"]
    assert "or before" in alerts.what_broke_text([review])


def test_severity_orders_the_causes(tmp_path):
    six_finalsite_towns(tmp_path)
    figure = {"label": "City budget", "file": "finance/budget.json", "max_days": None, "cadence": "yearly",
              "stale": True, "behind": "Fiscal year 2027 adopted budget is later than usual"}
    town(tmp_path, "bristol-ct", '[meetings.civicclerk]\nportal_url = "https://bristolct.portal.civicclerk.com"\n',
         behind_record([{"name": "Fetch meetings", "ok": False, "error": "exited with status 1",
                         "error_kind": "http", "error_status": 500,
                         "fetch_errors": [{"kind": "http", "status": 500,
                                           "url": "https://bristolct.api.civicclerk.com/v1/Events"}]}],
                       sources=[figure]))
    town(tmp_path, "nashua-nh", PAGE.format(host="nashua.edu", extra=""), behind_record(
        [{"name": "Fetch school board documents", "ok": False, "error": "stopped after 3000 seconds",
          "error_kind": "timeout"}]))
    town(tmp_path, "lawrence-ma", "", {"finished_at": stamp(0.2), "fetched": True, "deployed": True, "stale": False,
                                       "last_good_at": stamp(0.2), "steps": [],
                                       "corrections": ["City Council 2026-10-27 minutes"]})
    found = causes(tmp_path)
    assert [(c["severity"], c["key"]) for c in found] == [
        (alerts.PLATFORM, "platform:finalsite|browser_check"),
        (alerts.MEETINGS, "platform:civicclerk|http"),
        (alerts.DOCUMENT, "reader:page_meetings|timeout"),
        (alerts.REVIEW, "corrections|correction"),
        (alerts.FIGURE, "figure:finance/budget.json|figure_due"),
    ]
    assert found[1]["kind_text"] == "HTTP 500" and found[1]["subject"] == "CivicClerk"


def test_the_section_is_capped_and_counts_the_rest():
    many = [alerts.network_cause(f"network:s{n}|statewide", f"S{n} statewide sources", "statewide", "failing",
                                 stamp(1), AT) for n in range(alerts.MAX_CAUSES + 5)]
    for cause in many:
        cause.update(towns=[f"t{cause['key']}-{i}" for i in range(2)], town_count=2)
    text = alerts.what_broke_text(many)
    assert text.count("\n1") >= 1 and f"\n{alerts.MAX_CAUSES}. " in text and f"\n{alerts.MAX_CAUSES + 1}. " not in text
    assert "And 5 more causes, in 10 towns" in text


def test_a_line_names_a_few_towns_and_counts_the_rest():
    assert alerts.named([f"town-{n}" for n in range(300)]) == "town-0, town-1, town-2 and 297 more"
    assert alerts.named(["a", "b"]) == "a, b"


def test_five_thousand_towns_one_platform_failing_for_three_hundred(tmp_path):
    """The issue's first section stays a few lines however many towns: one line for the 300, the rest capped."""
    towns = [{"folder": f"town-{n:04}", "dated": None,
              "problems": [alerts.problem("platform:finalsite|browser_check", "Finalsite", "browser_check",
                                          alerts.DOCUMENT, "refused")],
              "since": {"platform:finalsite|browser_check": stamp(5)}} for n in range(300)]
    towns += [{"folder": f"other-{n:04}", "dated": None,
               "problems": [alerts.problem(f"reader:r{n % 40}|reader_error", f"r{n % 40}", "reader_error",
                                           alerts.DOCUMENT, "failed")],
               "since": {f"reader:r{n % 40}|reader_error": stamp(1)}} for n in range(200)]
    found = alerts.causes(towns, AT)
    assert found[0]["town_count"] == 300 and found[0]["severity"] == alerts.PLATFORM
    text = alerts.what_broke_text(found)
    assert len(text.splitlines()) <= alerts.MAX_CAUSES + 8
    assert "300 towns (town-0000, town-0001, town-0002 and 297 more)" in text
    assert "And 31 more causes, in 155 towns" in text


def test_a_failed_step_without_its_kind_is_read_from_its_error():
    assert alerts.kind_of({"error": "answered with a browser check: https://x.org/a; exited with status 1"}) == (
        "browser_check", None)
    assert alerts.kind_of({"error": "stopped after 3000 seconds"}) == ("timeout", None)
    assert alerts.kind_of({"error": "exited with status 1"}) == ("reader_error", None)
    assert alerts.kind_of({"error_kind": "http", "error_status": 404}) == ("http", 404)


def test_a_failure_is_new_the_day_it_first_puts_its_town_in_the_alert(tmp_path):
    """A town good on day 0 that fails on day 1 is listed from day 2 (30 hours without a good update): the cause
    is new then, dated from day 1, the run that found it."""
    found_at = stamp(1.1)
    six_finalsite_towns(tmp_path, since=[found_at] * 6)
    for path in tmp_path.glob("towns/*/data/run.json"):
        record = json.loads(path.read_text())
        path.write_text(json.dumps({**record, "last_good_at": stamp(1.3)}))
    cause = causes(tmp_path)[0]
    assert cause["new"] and cause["since"] == found_at and cause["days_open"] == 1


def test_a_newly_found_problem_is_dated_by_the_run_that_found_it():
    p = alerts.problem("platform:finalsite|browser_check", "Finalsite", "browser_check", alerts.DOCUMENT, "x")
    # A record with problems_since: a key it doesn't have is new at this run.
    assert alerts.since_map([p], {}, stamp(0), stamp(3)) == {p["key"]: stamp(0)}
    # A record from before it: taken to have started at the last good update.
    assert alerts.since_map([p], None, stamp(0), stamp(3)) == {p["key"]: stamp(3)}
    # Kept from the last record's, however its offset is written.
    assert alerts.since_map([p], {p["key"]: "2026-12-01T04:00:00-05:00"}, stamp(0), None) == {
        p["key"]: "2026-12-01T04:00:00-05:00"}


def test_a_quiet_source_in_many_towns_is_not_a_platform_failing(tmp_path):
    for n in range(4):
        host = f"district{n}.org"
        town(tmp_path, f"page{n}-ma", PAGE.format(host=host, extra=""), behind_record([], sources=[
            {"label": "School Committee", "file": "meetings/page_status.json", "max_days": 3, "stale": True}]))
    (cause,) = causes(tmp_path)
    assert cause["kind"] == "no_new_items" and cause["severity"] == alerts.DOCUMENT


def test_causes_past_the_sections_lines_arent_announced_again():
    many = [alerts.network_cause(f"network:s{n}|statewide", f"S{n}", "statewide", "failing", stamp(1), AT)
            for n in range(alerts.MAX_CAUSES + 5)]
    text = alerts.what_broke_text(many)
    assert alerts.new_causes_text(many, text) == ""
    more = many + [alerts.network_cause("network:new|statewide", "New", "statewide", "failing", stamp(0), AT)]
    assert alerts.new_causes_text(more, text) == "Newly needing attention:\n\n- **New**: statewide checks failing, new; failing\n"


def test_a_malformed_record_doesnt_stop_the_alert(tmp_path):
    town(tmp_path, "odd-ma", "", {"finished_at": "not a date", "fetched": True, "deployed": False,
                                  "last_good_at": stamp(3), "update": {"steps": None},
                                  "problems_since": {"x": "garbage"}, "steps": [{"name": "Check site", "ok": False}]})
    (cause,) = causes(tmp_path)
    assert cause["key"] == "step:Check site|site_failed"


def test_a_tables_platform_key_wins_over_what_was_seen(tmp_path):
    six_finalsite_towns(tmp_path, extra='platform = "Other CMS"\n')
    keys = sorted((c["key"], c["town_count"]) for c in causes(tmp_path))
    assert keys == [("platform:finalsite|browser_check", 2), ("platform:other cms|browser_check", 4)]


def test_a_host_never_seen_well_is_grouped_by_its_reader(tmp_path):
    town(tmp_path, "page0-ma", PAGE.format(host="d.org", extra=""), behind_record(
        [browser_check("Fetch school board documents", "https://www.d.org/school-committee/meetings")],
        platforms={"www.other.org": "Finalsite"}))
    assert [c["key"] for c in causes(tmp_path)] == ["reader:page_meetings|browser_check"]


def test_figures_due_and_checks_to_make_are_never_escalated(tmp_path):
    figure = {"label": "City budget", "file": "finance/budget.json", "max_days": None, "cadence": "yearly",
              "stale": True, "behind": "later than usual"}
    town(tmp_path, "hamden-ct", "", behind_record([], since={"figure:finance/budget.json|figure_due": stamp(7)},
                                                  sources=[figure]))
    town(tmp_path, "lawrence-ma", "", {**behind_record([], since={"corrections|correction": stamp(5)}),
                                       "stale": False, "last_good_at": stamp(0.2), "corrections": ["a"]})
    found = {c["kind"]: c for c in causes(tmp_path)}
    figure, review = found["figure_due"], found["correction"]
    assert not figure["escalated"] and not review["escalated"] and figure["days_open"] == 7
    text = alerts.what_broke_text([review, figure])
    assert "City budget: figure due; 1 town (hamden-ct), due since Dec 1." in text
    assert "Corrections: no longer shown, to check again; 1 town (lawrence-ma), waiting since Dec 3." in text
    assert "**" not in text.split("\n\n", 2)[2]


def test_platforms_from_a_sites_pages_and_files():
    from pipeline import platforms
    page = '<link href="https://resources.finalsite.net/images/v1/site.css"><div class="fsElement">'
    assert platforms.of_page(page) == "Finalsite"
    assert platforms.of_page('<link href="/wp-content/plugins/wp-proud-core/x.css">') == "ProudCity"
    assert platforms.of_page("<html><title>Just a moment...</title></html>") is None
    # A city page linking a district's file isn't the district's site: only a file's own host is.
    assert platforms.of_url("https://www.mersd.org/fs/resource-manager/view/1b2c3d4e-0000-0000-0000-000000000000") == \
        "Finalsite"
    assert platforms.of_url("https://www.city.gov/files/agenda.pdf") is None


def test_a_towns_saved_documents_show_their_hosts_platform(tmp_path):
    from pipeline import platforms
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({"1": {"source": "page", "documents": [
        {"url": "https://www.mersd.org/fs/resource-manager/view/1b2c3d4e-0000-0000-0000-000000000000"},
        {"url": "https://drive.google.com/file/d/abc"}]}}))
    assert platforms.stored(tmp_path) == {"www.mersd.org": "Finalsite"}
    assert platforms.stored(tmp_path / "missing") == {}



CITY_AND_SCHEDULE = {"meetings": {"aliases": {}, "civicclerk": {"api_url": "https://town.api.civicclerk.com/v1",
                                                               "portal_url": "https://town.portal.civicclerk.com"}},
                     "schedule_meetings": {"url": "https://www.district.org/boe-calendar",
                                           "source_name": "District", "body": "Board of Education"}}
CIVICCLERK_PAGE = "https://town.api.civicclerk.com/v1/Events/42"
SCHEDULE_FAILED = {"table": "schedule_meetings", "name": "District schedule", "kind": "reader_error", "status": None}


def failed_meetings_step(**more) -> dict:
    return {"name": "Fetch meetings", "ok": False, "error": "exited with status 1", "error_kind": "reader_error",
            **more}


def keys(step: dict, config: dict = CITY_AND_SCHEDULE) -> list[str]:
    return [p["key"] for p in alerts.town_problems({"update": {"steps": [step]}}, config)]


def test_the_alert_names_the_calendar_that_failed(config, tmp_path, monkeypatch):
    """Two calendars, the city's (CivicClerk) and a district's schedule page; the schedule's fails with no request
    failed. The step notes which (pipeline/http.py note_failed_source()), and the alert names its reader, not the
    city's."""
    import copy

    from pipeline import fetch_meetings, update
    from pipeline.http import FAILED_SOURCES_ENV

    town_config = {**copy.deepcopy(config), **copy.deepcopy(CITY_AND_SCHEDULE)}
    for table in ("archive", "drive_meetings"):
        town_config.pop(table, None)
    made = fetch_meetings.calendars(town_config)
    assert [c.table for c in made] == ["meetings.civicclerk", "schedule_meetings"]

    def broken(*args):
        raise ValueError("the page's layout changed")

    made[0].events = lambda *a: []
    made[1].events = broken
    monkeypatch.setattr(fetch_meetings, "calendars", lambda c: made)
    noted = tmp_path / "failed-sources"
    monkeypatch.setenv(FAILED_SOURCES_ENV, str(noted))
    status = fetch_meetings.run(town_config, None, tmp_path / "data", now=AT)
    assert status["failed_calendars"] == ["District schedule"]

    step = failed_meetings_step(failed_sources=update.noted_sources(noted))
    assert step["failed_sources"] == [{**SCHEDULE_FAILED, "name": "District schedule"}]
    found = alerts.town_problems({"update": {"steps": [step]}}, town_config)
    assert [(p["key"], p["subject"]) for p in found] == [
        ("reader:schedule_meetings|reader_error", "published schedule ([schedule_meetings] reader)")]
    # A record from before steps noted their sources: the city's one reader, as before.
    assert keys(failed_meetings_step(), town_config) == ["platform:civicclerk|reader_error"]


def test_each_failed_calendar_is_its_own_cause_with_its_own_kind():
    """CivicClerk answering with a browser check while the schedule page is broken: two causes, CivicClerk's still
    a platform failure that counts toward its towns, whatever else fails beside it."""
    step = failed_meetings_step(
        error="answered with a browser check: " + CIVICCLERK_PAGE + "; exited with status 1",
        error_kind="browser_check", error_status=403, browser_check=[CIVICCLERK_PAGE],
        failed_sources=[{"table": "meetings.civicclerk", "name": "CivicClerk", "kind": "browser_check",
                         "status": 403}, SCHEDULE_FAILED])
    found = {p["key"]: p for p in alerts.town_problems({"update": {"steps": [step]}}, CITY_AND_SCHEDULE)}
    assert sorted(found) == ["platform:civicclerk|browser_check", "reader:schedule_meetings|reader_error"]
    assert found["platform:civicclerk|browser_check"]["failure"] and found["platform:civicclerk|browser_check"][
        "status"] == 403


def test_what_the_notes_dont_account_for_is_still_a_cause():
    """The step's own error beside a noted calendar's: a time limit reached, or a browser check met on another
    source's host (a meeting's own page), is still named from the step, not given to the noted calendar."""
    timed_out = failed_meetings_step(error="stopped after 900 seconds", error_kind="timeout",
                                     failed_sources=[SCHEDULE_FAILED])
    assert sorted(keys(timed_out)) == ["platform:civicclerk|timeout", "reader:schedule_meetings|reader_error"]
    checked = failed_meetings_step(error_kind="browser_check", browser_check=[CIVICCLERK_PAGE],
                                   failed_sources=[SCHEDULE_FAILED])
    assert sorted(keys(checked)) == ["platform:civicclerk|browser_check", "reader:schedule_meetings|reader_error"]
    # A request that failed outside a calendar (a meeting's page) doesn't fail the step: the notes say why it did.
    page_error = failed_meetings_step(error_kind="http", error_status=500,
                                      fetch_errors=[{"kind": "http", "status": 500, "url": CIVICCLERK_PAGE}],
                                      failed_sources=[SCHEDULE_FAILED])
    assert keys(page_error) == ["reader:schedule_meetings|reader_error"]


def test_a_noted_city_calendar_is_named_by_its_platform():
    step = failed_meetings_step(failed_sources=[{"table": "meetings.civicclerk", "name": "CivicClerk",
                                                 "kind": "timeout", "status": None}])
    assert keys(step) == ["platform:civicclerk|timeout"]
    # A CivicPlus calendar read from its feed (a key of [meetings], not a table) is CivicPlus's.
    feed = {"meetings": {"base_url": "https://www.town.gov", "calendar_feed": "/RSSFeed.aspx?ModID=58"}}
    step = failed_meetings_step(failed_sources=[{"table": "meetings.calendar_feed", "name": "city calendar",
                                                 "kind": "reader_error", "status": None}])
    assert keys(step, feed) == ["platform:civicplus|reader_error"]


def test_a_noted_table_the_config_lacks_falls_back():
    step = failed_meetings_step(failed_sources=[{**SCHEDULE_FAILED, "table": "ical_meetings"}])
    assert keys(step) == ["platform:civicclerk|reader_error"]


def test_every_calendar_is_read_by_a_table_the_alert_knows(config, tmp_path):
    """Each calendar the meetings step reads, of every reader, carries its config table, one
    alerts.noted_sources() accepts."""
    from pipeline import fetch_meetings, recording_meetings
    site = {"api_url": "https://t.api.civicclerk.com/v1", "portal_url": "https://t.portal.civicclerk.com",
            "url": "https://t.gov/x", "base_url": "https://t.gov", "client": "t", "page_url": "https://t.gov/x",
            "calendar_url": "https://t.gov/calendar"}
    readers = {k: dict(site) for k in ("civicplus", "agenda_center", "civicclerk", "legistar", "primegov", "dnn",
                                       "file_list")}
    every = {**config, "meetings": {**config["meetings"], **readers, "boards": ["School Committee"]},
             "ical_meetings": {"url": "https://d.org/cal.ics", "source_name": "D"},
             "schedule_meetings": {"url": "https://d.org/dates", "source_name": "D", "body": "School Committee"},
             recording_meetings.TABLE: {}}
    cases = [(config, fetch_meetings.calendars(config)),  # the CivicPlus calendar feed
             (every, fetch_meetings.calendars(every) + [fetch_meetings.recording_calendar(every, tmp_path)])]
    tables = []
    for town_config, made in cases:
        for calendar in made:
            tables.append(calendar.table)
            step = {"failed_sources": [{"table": calendar.table, "name": calendar.name, "kind": "reader_error"}]}
            assert [n["table"] for n in alerts.noted_sources(town_config, step)] == [calendar.table]
    assert set(tables) == {"meetings.calendar_feed", "meetings.civicplus", "meetings.agenda_center",
                           "meetings.civicclerk", "meetings.legistar", "meetings.primegov", "meetings.dnn",
                           "meetings.file_list", "ical_meetings", "schedule_meetings", recording_meetings.TABLE}


def civicclerk_failed(kind: str, status: int | None = None) -> dict:
    return {"table": "meetings.civicclerk", "name": "CivicClerk", "kind": kind, "status": status}


def test_a_time_limit_is_never_given_to_a_calendar_that_had_failed():
    """The calendars are read one after another: one that noted its failure isn't the one the step's time limit
    stopped. With the town's one city reader noted, the time limit is the step's own cause; a request's own
    timeout (noted) doesn't stand for it; and it's found after a browser check in the error too."""
    stopped = "stopped after 900 seconds"
    for noted, error in ((civicclerk_failed("reader_error"), stopped), (civicclerk_failed("timeout"), stopped),
                         (civicclerk_failed("browser_check", 403),
                          f"answered with a browser check: {CIVICCLERK_PAGE}; {stopped}")):
        step = failed_meetings_step(error=error, error_kind="timeout", failed_sources=[noted],
                                    browser_check=[CIVICCLERK_PAGE] if noted["kind"] == "browser_check" else [])
        assert sorted(keys(step)) == [f"platform:civicclerk|{noted['kind']}", "step:Fetch meetings|timeout"]


def test_a_browser_check_on_a_host_no_table_names_is_the_noted_calendars():
    """A Legistar calendar's config names no address (only its client), so its host maps to no table: its browser
    check, noted by the calendar, is that calendar's alone, also in a town with a second city reader."""
    town_config = {"meetings": {"base_url": "https://www.town.gov", "civicplus": {"cid": 1},
                                "legistar": {"client": "town"}}}
    url = "https://webapi.legistar.com/v1/town/events"
    noted = {"table": "meetings.legistar", "name": "Legistar", "kind": "browser_check", "status": 403}
    step = failed_meetings_step(error_kind="browser_check", error_status=403, browser_check=[url],
                                failed_sources=[noted])
    assert keys(step, town_config) == ["platform:legistar|browser_check"]
    # Not noted by any calendar (met on a meeting's page): the step's, as before.
    other = failed_meetings_step(error_kind="browser_check", error_status=403, browser_check=[url],
                                 failed_sources=[{**noted, "table": "meetings.civicplus", "kind": "reader_error"}])
    assert sorted(keys(other, town_config)) == ["platform:civicplus|reader_error", "step:Fetch meetings|browser_check"]


PAGE_CONFIG = {"page_meetings": {"page_url": "https://www.district.org/school-committee/meetings",
                                 "source_name": "district.org", "body": "School Committee"}}
FAILING = {"files": 4, "since": "2026-12-05", "saved_last": "2026-11-30", "rate": 0.09, "chance": 6.8e-05}


def test_a_reader_whose_files_stopped_downloading_is_one_cause_with_its_failed_step():
    """The step that judged it fails noting its source with the kind (pipeline/meeting_reader.py), and the run
    record's documents keep the finding (pipeline/document_gaps.py): one cause, the reader's, failing."""
    step = {"name": "Fetch school board documents", "ok": False, "error": "exited with status 1",
            "error_kind": "downloads_failing",
            "failed_sources": [{"table": "page_meetings", "name": "district.org", "kind": "downloads_failing"}]}
    documents = {"downloads": {"page_status": {"given_up": 4, "failing": FAILING}}}
    for record in ({"update": {"steps": [step]}, "documents": documents}, {"documents": documents}):
        found = alerts.town_problems(record, PAGE_CONFIG)
        assert [(p["key"], p["kind"], p["severity"], p["failure"]) for p in found] == [
            ("reader:page_meetings|downloads_failing", "downloads_failing", alerts.DOCUMENT, True)]
    assert alerts.town_problems({"documents": documents}, PAGE_CONFIG)[0]["detail"] == (
        "page_status: 4 files given up since 2026-12-05")
    # Files given up with no finding are counted, not a cause; nor is a record without documents, or an odd one.
    for documents in ({"downloads": {"page_status": {"given_up": 2}}}, None, {"downloads": ["x"], "reader_errors": 3}):
        assert alerts.town_problems({"documents": documents}, PAGE_CONFIG) == []


def test_a_readers_errors_on_every_run_for_a_week_are_a_check_to_make():
    record = {"finished_at": "2026-12-08T09:00:00+00:00", "documents": {"reader_errors": {
        "page_status": {"errors": 2, "since": "2026-12-01"}, "revize_status": {"errors": 1, "since": "2026-12-05"},
        "odd_status": {"errors": 1, "since": "soon"}}}}
    found = alerts.town_problems(record, PAGE_CONFIG)
    assert [(p["key"], p["severity"], p["detail"]) for p in found] == [
        ("reader_errors|reader_errors", alerts.REVIEW,
         "page_status: 2 errors in its last run, and errors on every run since 2026-12-01")]
    assert alerts.town_problems({**record, "finished_at": "2026-12-07T09:00:00+00:00"}, PAGE_CONFIG) == []
    assert alerts.town_problems({**record, "finished_at": None}, PAGE_CONFIG) == []


def feeds(**calendar) -> dict:
    return {"finished_at": "2026-12-08T09:00:00+00:00", "calendar_feeds": {"Beverly Public Schools": calendar}}


def test_a_jump_in_a_calendar_feeds_links_left_out_is_a_check_to_make():
    # pipeline/network.py calendar_feeds() keeps a reason's baseline below its count while the jump lasts.
    record = feeds(listed=40, rejected={"unavailable": {"count": 9, "baseline": 1}, "other_date": {"count": 3, "baseline": 3}})
    found = alerts.town_problems(record, {})
    assert [(p["key"], p["kind"], p["severity"], p["detail"]) for p in found] == [
        ("rejected_links|rejected_links", "rejected_links", alerts.REVIEW,
         "Beverly Public Schools: links left out, by reason: unavailable 1 to 9, of 40 listings")]
    assert alerts.listed_alone(record) == [found[0]["detail"]]
    # No jump, or an odd count: nothing.
    for rejected in ({"unavailable": {"count": 9, "baseline": 9}}, {"unavailable": {"count": "9", "baseline": 1}}, None):
        assert alerts.town_problems(feeds(listed=40, rejected=rejected), {}) == []


def test_past_agendas_waiting_that_dont_go_down_for_days_are_a_source_falling_behind():
    record = feeds(past_waiting=35, past_low=30, past_low_since="2026-12-05T04:00:00-05:00")
    found = alerts.town_problems(record, {})
    assert [(p["key"], p["subject"], p["severity"], p["detail"]) for p in found] == [
        ("past_waiting|past_waiting", "Past agendas", alerts.DOCUMENT,
         "Beverly Public Schools: 35 past agendas waiting to be read, none fewer than 30 since 2026-12-05")]
    assert not found[0]["failure"] and not found[0]["not_good"]
    # Fewer within PAST_WAITING_DAYS, none waiting, or a record without a time: nothing.
    assert alerts.town_problems({**record, "finished_at": "2026-12-08T08:59:00+00:00"}, {}) == []
    assert alerts.town_problems(feeds(past_waiting=0), {}) == []
    assert alerts.town_problems({**record, "finished_at": None}, {}) == []
    assert alerts.town_problems({"calendar_feeds": ["x"]}, {}) == []


def test_a_town_is_listed_alone_for_its_sources_documents_downloads_and_errors_not_for_other_failures():
    missing = {"name": "Fetch meetings", "ok": False, "error": "exited with status 1", "error_kind": "documents_missing",
               "failed_sources": [{"table": "meetings.civicplus", "name": "CivicPlus", "kind": "documents_missing"}]}
    downloads = {"name": "Fetch school board documents", "ok": False, "error_kind": "downloads_failing"}
    timeout = {"name": "Fetch minutes", "ok": False, "error": "stopped after 3000 seconds", "error_kind": "timeout"}
    record = {"finished_at": "2026-12-08T09:00:00+00:00", "update": {"steps": [missing, downloads, timeout]},
              "documents": {"downloads": {"page_status": {"given_up": 4, "failing": FAILING}},
                            "reader_errors": {"status": {"errors": 2, "since": "2026-12-01"}}}}
    assert alerts.listed_alone(record) == [
        "Fetch meetings: CivicPlus: lists meetings but none of their documents (has the page changed?)",
        "Fetch school board documents: its files stopped downloading (a sign-in page, or files moved or gone?)",
        "reader errors: status: 2 errors in its last run, and errors on every run since 2026-12-01"]
    # A reader's finding with no step failing for it is named from the record's documents.
    assert alerts.listed_alone({"documents": record["documents"]})[0] == "page_status: 4 files given up since 2026-12-05"
    # A timeout, or a step that's ok, lists no town alone: its source going stale does.
    assert alerts.listed_alone({"update": {"steps": [timeout, {**missing, "ok": True}]}}) == []
    assert alerts.listed_alone({}) == []


BLOCKS = '''
[[block]]
platform = "Finalsite"
since = 2026-12-01
reason = "Finalsite's sites answer automated readers with a browser check."

[[block]]
platform = "Legistar"
kinds = ["network_block"]
since = "2026-12-06"
reason = "Legistar refuses automated readers."
asked = 2026-12-08
'''


def run_alert(root, *args: str) -> str:
    return subprocess.run([sys.executable, "-m", "pipeline.network", *args, "--root", str(root)], capture_output=True,
                          text=True, check=True).stdout


def test_towns_held_up_by_a_known_vendor_block_alone_are_listed_apart(tmp_path):
    """Six towns refused by Finalsite, a block the network knows: none is in the table or "What broke", and with no
    other town listed the issue's text is empty, so the workflow closes it. The alert's own command lists them."""
    six_finalsite_towns(tmp_path)
    (tmp_path / network.VENDOR_BLOCKS).write_text(BLOCKS)
    parts = network.alert(tmp_path, 30, AT)
    assert parts["causes"] == [] and parts["listed"] == [] and len(parts["waiting"]) == 6
    assert [c["key"] for c in parts["blocked"]] == ["platform:finalsite|browser_check"]
    assert run_alert(tmp_path, "behind") == ""
    text = run_alert(tmp_path, "alerts")
    assert alerts.BLOCKED_HEADING in text and "## What broke" not in text
    assert ("- **Finalsite**: answered with a browser check (HTTP 403), since Dec 1; 6 towns (finalsite0-ma, "
            "finalsite1-ma, page2-ma and 3 more). Finalsite's sites answer automated readers with a browser check.") in text
    out = json.loads(run_alert(tmp_path, "alerts", "--json"))
    assert out["causes"] == [] and out["towns"] == 0 and len(out["towns_waiting_on_a_vendor"]) == 6
    assert out["blocked_by_vendor"][0]["vendor_block"]["since"] == "2026-12-01"


def test_a_blocked_town_with_another_cause_stays_in_the_table_for_it(tmp_path):
    six_finalsite_towns(tmp_path)
    (tmp_path / network.VENDOR_BLOCKS).write_text(BLOCKS)
    figure = {"label": "City budget", "file": "finance/budget.json", "max_days": None, "cadence": "yearly",
              "stale": True, "behind": "later than usual"}
    town(tmp_path, "wallingford-ct", FINALSITE.format(host="wallingford.org"), behind_record(
        [browser_check("Fetch school board meetings", "https://www.wallingford.org/board/meetings")],
        sources=[figure]))
    parts = network.alert(tmp_path, 30, AT)
    assert [r["folder"] for r in parts["listed"]] == ["wallingford-ct"]
    assert [c["key"] for c in parts["causes"]] == ["figure:finance/budget.json|figure_due"]
    assert parts["blocked"][0]["town_count"] == 7 and "wallingford-ct" not in parts["waiting"]
    body = run_alert(tmp_path, "behind")
    assert body.startswith("## What broke") and "1 of the network's towns need attention" in body
    assert body.index("| wallingford-ct |") < body.index(alerts.BLOCKED_HEADING)
    assert "**Finalsite**" not in body.split(alerts.BLOCKED_HEADING)[0]
    assert "7 towns" in body.split(alerts.BLOCKED_HEADING)[1]
    # A known block's cause is never announced as new in the comment.
    assert "Finalsite" not in alerts.new_causes_text(parts["causes"], "")


def test_a_block_covers_only_its_platform_and_kinds(tmp_path):
    """Legistar's block covers its network block, not a timeout at Legistar; nor a refusal at a source whose
    platform isn't known."""
    (tmp_path / network.VENDOR_BLOCKS).write_text(BLOCKS)
    legistar = '[meetings.legistar]\nclient = "{name}"\n'
    for name, kind in (("somerville-ma", "network_block"), ("concord-nh", "timeout")):
        town(tmp_path, name, legistar.format(name=name), behind_record(
            [{"name": "Fetch meetings", "ok": False, "error": "failed", "error_kind": kind}]))
    town(tmp_path, "methuen-ma", PAGE.format(host="methuen.org", extra=""), behind_record(
        [browser_check("Fetch school board documents", "https://www.methuen.org/school-committee/meetings")]))
    parts = network.alert(tmp_path, 30, AT)
    assert [c["key"] for c in parts["blocked"]] == ["platform:legistar|network_block"]
    assert parts["waiting"] == {"somerville-ma"}
    assert {c["key"] for c in parts["causes"]} == {"platform:legistar|timeout", "reader:page_meetings|browser_check"}
    text = alerts.blocked_text(parts["blocked"])
    assert "**Legistar**: refused by a bot manager or network block, since Dec 6; 1 town (somerville-ma)." in text
    assert text.rstrip().endswith("Access asked for Dec 8.")


def test_an_entry_that_cant_say_what_it_covers_is_left_out(tmp_path, capsys):
    blocks, problems = alerts.read_blocks(BLOCKS + '''
[[block]]
platform = "Granicus"
kinds = ["timed out"]
since = "soon"
vendor = "Granicus"
''')
    assert [b["platform"] for b in blocks] == ["Finalsite", "Legistar"]
    assert blocks[0]["kinds"] == sorted(alerts.BLOCK_KINDS) and blocks[0]["asked"] is None
    assert blocks[1] == {"platform": "Legistar", "kinds": ["network_block"], "since": "2026-12-06",
                         "reason": "Legistar refuses automated readers.", "asked": "2026-12-08"}
    assert len(problems) == 1 and problems[0].startswith("block 3: unknown key 'vendor'")
    assert "kinds must be" in problems[0] and "since must be" in problems[0] and "reason must" in problems[0]
    assert alerts.read_blocks("[[block]\n") [0] == []
    # The file unread, or with a bad entry: the towns stay listed, with a warning.
    six_finalsite_towns(tmp_path)
    (tmp_path / network.VENDOR_BLOCKS).write_text('[[block]]\nplatform = "Finalsite"\n')
    assert len(network.alert(tmp_path, 30, AT)["listed"]) == 6
    assert "vendor-blocks.toml: block 1" in capsys.readouterr().err
    (tmp_path / network.VENDOR_BLOCKS).unlink()
    assert network.vendor_blocks(tmp_path) == []


def test_a_refused_hosts_own_row_is_its_refusal_not_a_figure_due(tmp_path):
    """The row pipeline/browser_checks.py adds for a refused host ("What this site reads from <host>") is the cause
    of the tables on that host, or the step's refused there; not a figure due."""
    row = {"label": "What this site reads from www.district.org", "file": "", "updated_at": None, "max_days": None,
           "stale": True, "browser_check": {"since": stamp(9), "hosts": ["www.district.org"]}}
    config = PAGE.format(host="district.org", extra="")
    # Its source's step failed there: the same cause, once.
    town(tmp_path, "nashua-nh", config, behind_record(
        [browser_check("Fetch school board documents", "https://www.district.org/school-committee/meetings")],
        sources=[row], platforms={"www.district.org": "Finalsite"}))
    # No step failed this run (its host held): the row alone, by its host's table.
    town(tmp_path, "essex-ma", config, behind_record([], sources=[row], platforms={"www.district.org": "Finalsite"}))
    # A host no table reads, refused by the officials check: that step's cause.
    other = {**row, "label": "What this site reads from www.city.gov",
             "browser_check": {"since": stamp(1), "hosts": ["www.city.gov"]}}
    town(tmp_path, "boston-ma", "", behind_record([browser_check("Check officials", "https://www.city.gov/council")],
                                                  sources=[other]))
    # A host no table reads and no step failed at: by the host.
    town(tmp_path, "lynn-ma", "", behind_record([], sources=[other]))
    # A row filed under a step's folder ("meetings/", Fetch minutes'), its step refused at a Legistar host.
    town(tmp_path, "somerville-ma", '[meetings.legistar]\nclient = "somervillema"\n', behind_record(
        [{"name": "Fetch minutes", "ok": False, "error": "refused by a bot manager", "error_kind": "network_block",
          "network_block": ["https://webapi.legistar.com/v1/somervillema/events"],
          "failed_sources": [{"table": "meetings.legistar", "kind": "network_block"}]}],
        sources=[{**row, "file": "meetings/", "label": "What this site reads from webapi.legistar.com",
                  "browser_check": None, "network_block": {"since": stamp(9), "hosts": ["webapi.legistar.com"]}}]))
    found = {c["key"]: c["towns"] for c in causes(tmp_path)}
    assert found == {"platform:finalsite|browser_check": ["essex-ma", "nashua-nh"],
                     "platform:legistar|network_block": ["somerville-ma"],
                     "step:Check officials|browser_check": ["boston-ma"],
                     "host:www.city.gov|browser_check": ["lynn-ma"]}


def test_five_thousand_towns_three_hundred_waiting_on_vendors(tmp_path):
    """The vendors' section stays a few lines however many towns: a line a vendor with its count, capped."""
    blocked = [{"key": f"platform:v{n}|browser_check", "kind_text": "answered with a browser check",
                "towns": [f"t{n}-{i:03}" for i in range(300 if n == 0 else 2)],
                "vendor_block": {"platform": f"V{n}", "kinds": ["browser_check"], "since": "2026-12-01",
                                 "reason": "Refuses automated readers.", "asked": None}}
               for n in range(alerts.MAX_CAUSES + 4)]
    text = alerts.blocked_text(blocked)
    assert len(text.splitlines()) <= alerts.MAX_CAUSES + 8
    assert "- **V0**: answered with a browser check, since Dec 1; 300 towns (t0-000, t0-001, t0-002 and 297 more)." in text
    assert "And 4 more vendors, in 8 towns" in text
    assert alerts.blocked_text([]) == ""
