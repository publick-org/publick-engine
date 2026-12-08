"""The daily alert's causes: towns' problems grouped by the platform or reader of their source and the kind of error."""

import json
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
