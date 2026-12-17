"""A source that answers with a browser check, kept as its own kind (pipeline/browser_checks.py): recorded in
checks.json and the step's result, asked again weekly, and said plainly on the site's freshness rows."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline import absences, browser_checks, freshness, http, rhythms, update
from pipeline.config import load_config

FIXTURES = Path(__file__).parent / "fixtures"
# A Cloudflare challenge page, as a screened site answers every request.
CHALLENGE = (FIXTURES / "laserfiche_browser_check.html").read_text(encoding="utf-8")
FIRST = "2026-12-01T06:00:00+00:00"
STEP = "Fetch school board meetings"
URL = "https://www.district.example/school-committee/meetings"
# The test town's school board step (Gloucester's Google Drive folders).
DRIVE = "Fetch School Committee documents"


def screened(monkeypatch):
    """A client whose server answers every request with the challenge page, and the addresses it was asked."""
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    asked = []
    c = http.PoliteClient("test", delay=0)
    c.session = SimpleNamespace(get=lambda url, timeout: asked.append(url) or SimpleNamespace(
        status_code=403, headers={}, text=CHALLENGE))
    return c, asked


# ---- The client -------------------------------------------------------------------------

def test_the_challenge_page_is_a_browser_check(monkeypatch, tmp_path):
    noted = tmp_path / "checks"
    monkeypatch.setenv(http.BROWSER_CHECKS_ENV, str(noted))
    monkeypatch.delenv(http.BROWSER_CHECK_HOLD_ENV, raising=False)
    c, asked = screened(monkeypatch)
    with pytest.raises(http.BrowserCheck):
        c.get(URL)
    assert asked == [URL] and noted.read_text() == URL + "\n"


def test_a_held_host_is_not_asked_and_is_noted_as_held(monkeypatch, tmp_path):
    noted = tmp_path / "checks"
    monkeypatch.setenv(http.BROWSER_CHECKS_ENV, str(noted))
    until = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(timespec="seconds")
    monkeypatch.setenv(http.BROWSER_CHECK_HOLD_ENV, json.dumps({"www.district.example": {"since": FIRST, "until": until}}))
    c, asked = screened(monkeypatch)
    with pytest.raises(http.BrowserCheck, match="since 2026-12-01; not asked again before") as e:
        c.get(URL + "?page=2")
    assert asked == [] and c.request_count == 0 and e.value.status is None
    assert noted.read_text() == http.HELD + URL + "\n"
    # Another host is asked as usual.
    with pytest.raises(http.BrowserCheck):
        c.get("https://other.example/")
    assert asked == ["https://other.example/"]


def test_a_hold_that_has_ended_is_asked_again(monkeypatch):
    ended = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
    monkeypatch.setenv(http.BROWSER_CHECK_HOLD_ENV, json.dumps({"www.district.example": {"since": FIRST, "until": ended}}))
    monkeypatch.delenv(http.BROWSER_CHECKS_ENV, raising=False)
    c, asked = screened(monkeypatch)
    with pytest.raises(http.BrowserCheck):
        c.get(URL)
    assert asked == [URL]


def test_an_unreadable_hold_holds_nothing(monkeypatch):
    monkeypatch.setenv(http.BROWSER_CHECK_HOLD_ENV, "not json")
    assert http.browser_check_hold() == {}


# ---- checks.json --------------------------------------------------------------------------

def step(ok=False, met=(), held=()):
    return {"name": STEP, "ok": ok, "error": None if ok else "answered with a browser check",
            **({"browser_check": sorted({*met, *held})} if met or held else {}),
            **({"browser_check_held": sorted(held)} if held else {})}


def test_a_check_is_recorded_with_since_and_kept_while_it_lasts(tmp_path):
    rhythms.record_checks(tmp_path, [step(met=[URL])], FIRST)
    entry = rhythms.load_checks(tmp_path)[STEP]
    assert entry["browser_check"] == {"since": FIRST, "checked_at": FIRST, "hosts": ["www.district.example"],
                                      "checked": {"www.district.example": FIRST}, "runs": {"www.district.example": 1},
                                      "urls": [URL]}
    # Its own kind: not counted as a failed check.
    assert entry["failures"] == 0 and entry["last_failed"] == FIRST
    # A run that held it back doesn't move checked_at; one that asked again does. since stays.
    rhythms.record_checks(tmp_path, [step(held=[URL])], "2026-12-02T06:00:00+00:00")
    assert rhythms.load_checks(tmp_path)[STEP]["browser_check"]["checked_at"] == FIRST
    rhythms.record_checks(tmp_path, [step(met=[URL])], "2026-12-08T06:00:00+00:00")
    found = rhythms.load_checks(tmp_path)[STEP]["browser_check"]
    assert (found["since"], found["checked_at"]) == (FIRST, "2026-12-08T06:00:00+00:00")


def test_a_check_is_cleared_once_the_step_succeeds_and_kept_through_another_failure(tmp_path):
    rhythms.record_checks(tmp_path, [step(met=[URL])], FIRST)
    rhythms.record_checks(tmp_path, [{"name": STEP, "ok": False, "error": "exited with status 1"}],
                          "2026-12-02T06:00:00+00:00")
    entry = rhythms.load_checks(tmp_path)[STEP]
    assert entry["browser_check"]["since"] == FIRST and entry["failures"] == 1
    rhythms.record_checks(tmp_path, [step(ok=True)], "2026-12-09T06:00:00+00:00")
    assert "browser_check" not in rhythms.load_checks(tmp_path)[STEP]


def test_a_check_is_cleared_when_the_town_no_longer_has_the_source(tmp_path):
    rhythms.record_checks(tmp_path, [step(met=[URL])], FIRST)
    rhythms.record_checks(tmp_path, [{"name": STEP, "ok": True, "skipped": "no table", "unconfigured": True}],
                          "2026-12-02T06:00:00+00:00")
    assert "browser_check" not in rhythms.load_checks(tmp_path)[STEP]


def test_a_host_that_also_answered_normally_is_not_held(tmp_path):
    """A portal that screens its downloads but answers its search lets readers in: its reader deals with the
    downloads, and the search isn't held back for a week."""
    rhythms.record_checks(tmp_path, [{**step(met=[URL]), "answered": ["www.district.example"]}], FIRST)
    assert "browser_check" not in rhythms.load_checks(tmp_path)[STEP]
    assert browser_checks.hold(rhythms.load_checks(tmp_path), datetime.fromisoformat(FIRST)) == {}


def test_a_one_off_challenge_is_never_held_and_is_cleared_when_the_site_answers(tmp_path):
    """Cloudflare challenges now and then on sites that don't screen: one run's challenge is recorded and reported,
    but the next run asks as usual, and the site answering clears it."""
    rhythms.record_checks(tmp_path, [step(met=[URL])], FIRST)
    checks = rhythms.load_checks(tmp_path)
    assert checks[STEP]["browser_check"]["runs"] == {"www.district.example": 1}
    assert browser_checks.hold(checks, datetime.fromisoformat(FIRST) + timedelta(hours=1)) == {}
    assert browser_checks.annotate([ROW], {"finalsite_meetings": {}}, checks) == [ROW]
    rhythms.record_checks(tmp_path, [step(ok=True)], "2026-12-02T06:00:00+00:00")
    assert "browser_check" not in rhythms.load_checks(tmp_path)[STEP]


def test_two_runs_refused_in_a_row_start_the_hold(tmp_path):
    rhythms.record_checks(tmp_path, [step(met=[URL])], FIRST)
    rhythms.record_checks(tmp_path, [step(met=[URL])], "2026-12-02T06:00:00+00:00")
    checks = rhythms.load_checks(tmp_path)
    assert checks[STEP]["browser_check"]["since"] == FIRST
    held = browser_checks.hold(checks, datetime.fromisoformat("2026-12-02T07:00:00+00:00"))
    assert list(held) == ["www.district.example"] and held["www.district.example"]["since"] == FIRST
    assert browser_checks.annotate([ROW], {"finalsite_meetings": {}}, checks)[0]["browser_check"]["since"] == FIRST


def test_every_step_named_for_its_file_is_an_update_step():
    """A step renamed in pipeline/update.py would otherwise lose its row silently."""
    assert set(browser_checks.STEP_FILES) <= {s.name for s in update.SOURCES}


def test_a_step_first_held_takes_the_hold_dates_not_its_own():
    """Two steps on one host: the second, held the day after the first met the check, keeps the first's dates,
    so the host is still asked again a week after it was asked."""
    held = {"www.district.example": {"since": FIRST, "checked_at": FIRST, "until": "2026-12-08T06:00:00+00:00"}}
    entry = {}
    browser_checks.record(entry, {**step(held=[URL]), "name": "Fetch minutes"}, "2026-12-02T06:00:00+00:00", held)
    assert (entry["browser_check"]["since"], entry["browser_check"]["checked_at"]) == (FIRST, FIRST)


def test_each_host_keeps_its_own_week():
    """A step held back from one host that meets a check on another doesn't restart the first host's week."""
    other = "https://other.example/agendas"
    held = {"www.district.example": {"since": FIRST, "checked_at": FIRST, "until": "2026-12-08T06:00:00+00:00"}}
    entry = {"browser_check": {"since": FIRST, "checked_at": FIRST, "hosts": ["www.district.example"],
                               "checked": {"www.district.example": FIRST}, "urls": [URL]}}
    browser_checks.record(entry, step(met=[other], held=[URL]), "2026-12-03T06:00:00+00:00", held)
    assert entry["browser_check"]["checked"] == {"other.example": "2026-12-03T06:00:00+00:00",
                                                 "www.district.example": FIRST}


def test_a_host_is_held_for_about_a_week_after_it_was_last_asked():
    checks = {STEP: {"failures": 0, "browser_check": {"since": FIRST, "checked_at": FIRST,
                                                      "hosts": ["www.district.example"], "urls": [URL],
                                                      "runs": {"www.district.example": 2}}},
              "Fetch meetings": {"failures": 0}}
    first = datetime.fromisoformat(FIRST)
    spread = browser_checks.spread("essex", "www.district.example")
    assert abs(spread) <= timedelta(hours=browser_checks.SPREAD_HOURS)
    held = browser_checks.hold(checks, first + timedelta(days=5), "essex")["www.district.example"]
    assert held["since"] == FIRST and held["until"] == (first + browser_checks.RECHECK + spread).isoformat()
    # The daily run a week later asks it, even starting a little earlier in the day than the run that asked.
    assert browser_checks.hold(checks, first + timedelta(days=7, seconds=-5) + spread + timedelta(hours=12), "essex") == {}
    assert browser_checks.hold(checks, first + timedelta(days=7, hours=-11) + timedelta(hours=24), "essex") == {}
    # The same day each week for one town and host; other towns' rechecks are spread around it.
    assert len({browser_checks.spread(f"town{n}", "www.district.example") for n in range(50)}) > 10


def test_an_entry_that_cant_be_read_holds_nothing_and_stops_nothing():
    checks = {STEP: {"browser_check": {"since": FIRST, "checked_at": "not a date", "hosts": ["a.example"]}},
              "Fetch minutes": {"browser_check": "?"}, "Fetch meetings": "?"}
    assert browser_checks.hold(checks, datetime.fromisoformat(FIRST)) == {}


def test_a_step_the_update_no_longer_has_is_forgotten(tmp_path):
    rhythms.record_checks(tmp_path, [step(met=[URL])], FIRST)
    rhythms.record_checks(tmp_path, [], "2026-12-02T06:00:00+00:00", known={"Fetch meetings"})
    assert "browser_check" not in rhythms.load_checks(tmp_path)[STEP]


# ---- The daily update ---------------------------------------------------------------------

@pytest.fixture
def steps(monkeypatch, tmp_path):
    """Each step a small script: the school board's meets a browser check (or is held back), and records
    the hold it was given."""
    hold_file = tmp_path / "hold.json"

    def command(source, town):
        if source.name != DRIVE:
            return [sys.executable, "-c", "pass"]
        script = ("import json, os, sys; from pipeline import http; "
                  f"open({str(hold_file)!r}, 'w').write(os.environ.get(http.BROWSER_CHECK_HOLD_ENV, '{{}}')); "
                  f"c = http.PoliteClient('t', delay=0); "
                  f"c.session.get = lambda url, timeout: type('R', (), {{'status_code': 403, 'headers': {{}}, "
                  f"'text': 'Just a moment...'}})(); "
                  f"\ntry:\n    c.get({URL!r})\nexcept http.BrowserCheck:\n    sys.exit(1)")
        return [sys.executable, "-c", script]

    monkeypatch.setattr(update, "command", command)
    return hold_file


def test_the_update_records_a_check_and_holds_its_host_until_the_weekly_check(steps, tmp_path):
    config = load_config("gloucester")
    data = tmp_path / "data"
    data.mkdir()
    first = datetime.fromisoformat(FIRST)
    result = update.run("gloucester", "meetings", config=config, data_dir=data, now=first)
    ran = next(s for s in result["steps"] if s["name"] == DRIVE)
    assert ran["browser_check"] == [URL] and "browser_check_held" not in ran and not ran["ok"]
    assert json.loads(steps.read_text()) == {}
    found = rhythms.load_checks(data)[DRIVE]["browser_check"]
    assert found["hosts"] == ["www.district.example"]

    assert ran["error_kind"] == "browser_check" and ran["error_status"] == 403
    # Refused once: no hold, nothing said on the site yet.
    assert browser_checks.hold(rhythms.load_checks(data), first + timedelta(hours=1), "gloucester") == {}
    assert not browser_checks.screening(found)

    # The next run asks as usual, and is refused again: now it's held.
    update.run("gloucester", "meetings", config=config, data_dir=data,
               now=datetime.fromisoformat(found["checked_at"]) + timedelta(minutes=1))
    assert json.loads(steps.read_text()) == {}
    found = rhythms.load_checks(data)[DRIVE]["browser_check"]
    assert found["runs"] == {"www.district.example": 2} and browser_checks.screening(found)

    # The next day: given the hold, so the reader doesn't ask. Still a browser check, for the daily alert.
    result = update.run("gloucester", "meetings", config=config, data_dir=data,
                        now=datetime.fromisoformat(found["checked_at"]) + timedelta(days=1))
    assert list(json.loads(steps.read_text())) == ["www.district.example"]
    held = next(s for s in result["steps"] if s["name"] == DRIVE)
    assert (held["browser_check_held"], held["error_kind"]) == ([URL], "browser_check")

    # --force (figures due or not) still holds it; a dry run asks.
    update.run("gloucester", "meetings", config=config, data_dir=data, force=True,
               now=datetime.fromisoformat(found["checked_at"]) + timedelta(days=1))
    assert list(json.loads(steps.read_text())) == ["www.district.example"]

    # About a week after it was asked: asked again.
    update.run("gloucester", "meetings", config=config, data_dir=data,
               now=datetime.fromisoformat(found["checked_at"]) + timedelta(days=8, hours=1))
    assert json.loads(steps.read_text()) == {}


# ---- What the site says -----------------------------------------------------------------

FOUND = {"since": FIRST, "checked_at": "2026-12-08T06:00:00+00:00", "hosts": ["www.district.example"],
         "runs": {"www.district.example": 2}, "urls": [URL]}
ROW = {"label": "School board meetings", "file": "meetings/finalsite_status.json", "updated_at": "2026-11-30T06:00:00+00:00",
       "max_days": 2, "stale": True}


def test_the_sources_own_row_says_the_site_no_longer_lets_readers_in():
    config = {"finalsite_meetings": {}}
    rows = browser_checks.annotate([ROW, {"label": "Meetings calendar", "file": "meetings/status.json", "stale": False}],
                                   config, {STEP: {"browser_check": FOUND}})
    assert len(rows) == 2 and rows[1]["stale"] is False
    assert rows[0] == {**ROW, "stale": True, "browser_check": FOUND,
                       "behind": "the school district's website (www.district.example, hosted by Finalsite) has blocked "
                                 "automated readers, including Publick, since December 1, 2026, so what it posts may "
                                 "be missing here"}
    # The meetings section's pages say it in their "out of date" note.
    assert absences.section_behind(rows, "meetings") == [rows[0]]


def test_the_row_names_where_the_documents_come_from_instead():
    config = {"finalsite_meetings": {}, "diligent_meetings": {}}
    rows = browser_checks.annotate([ROW], config, {STEP: {"browser_check": FOUND}})
    assert rows[0]["behind"].endswith("school board documents come from the school district's meeting portal instead")


def test_a_source_without_a_row_gets_one():
    rows = browser_checks.annotate([], {"wordpress_meetings": {}},
                                   {"Fetch the city's WordPress meetings": {"browser_check": FOUND}})
    assert rows == [{"label": "Meetings on the city's website", "file": "meetings/wordpress_status.json",
                     "updated_at": None, "max_days": None, "stale": True, "browser_check": FOUND,
                     # WordPress is the site's software, not its host, so no operator is named.
                     "behind": "the website (www.district.example) has blocked automated readers, including Publick, since "
                               "December 1, 2026, so what it posts may be missing here"}]
    # The steps that share the city's files and host get one row, in the meetings section, named by the host.
    rows = browser_checks.annotate([], {}, {"Fetch meetings": {"browser_check": FOUND},
                                            "Fetch minutes": {"browser_check": FOUND}})
    assert len(rows) == 1 and rows[0]["label"] == "What this site reads from www.district.example"
    assert rows[0]["file"] == "meetings/" and absences.section_behind(rows, "meetings") == rows


def test_the_since_date_is_the_towns_own_day():
    late = {**FOUND, "since": "2026-12-02T03:00:00+00:00"}
    rows = browser_checks.annotate([ROW], {"finalsite_meetings": {}, "site": {"timezone": "America/New_York"}},
                                   {STEP: {"browser_check": late}})
    assert "since December 1, 2026" in rows[0]["behind"]


def test_freshness_marks_the_row(tmp_path):
    config = load_config("gloucester")
    (tmp_path / "checks.json").write_text(json.dumps({DRIVE: {
        "failures": 0, "browser_check": FOUND}}))
    rows = freshness.check(config, tmp_path, datetime(2026, 12, 8, 9, tzinfo=timezone.utc))
    drive = next(r for r in rows if r["file"] == "meetings/drive_status.json")
    assert drive["stale"] and drive["browser_check"] == FOUND and "has blocked automated readers, including Publick" in drive["behind"]


# ---- Who blocked automated readers, and since when ------------------------------------------------------

def test_the_reason_names_when_publick_last_read_the_source(tmp_path):
    # The step's own status file is left as it was by a refused run: its last update is the last full read.
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "finalsite_status.json").write_text(json.dumps({"updated_at": "2026-11-30T21:21:10-05:00"}))
    rows = browser_checks.annotate([ROW], {"finalsite_meetings": {}, "site": {"timezone": "America/New_York"}},
                                   {STEP: {"browser_check": FOUND}}, data_dir=tmp_path)
    assert rows[0]["behind"] == ("the school district's website (www.district.example, hosted by Finalsite) has "
                                 "blocked automated readers, including Publick, which last read it on November 30, 2026, so what it has posted "
                                 "since then may be missing here")


def test_a_listings_last_read_is_its_calendars_last_update(tmp_path):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "status.json").write_text(json.dumps({"calendars": {
        "Malden Public Schools schedule": {"updated_at": "2026-11-30T21:21:34-05:00"}}}))
    listings = {"Fetch meetings": {"Malden Public Schools schedule": {
        "kind": "browser_check", "hosts": ["www.district.example"], "boards": ["School Committee"]}}}
    config = {"schedule_meetings": {"source_name": "Malden Public Schools", "platform": "Finalsite"},
              "site": {"timezone": "America/New_York"}}
    rows = browser_checks.annotate([], config, {"Fetch meetings": {"browser_check": FOUND}}, None, listings, tmp_path)
    assert rows[0]["behind"] == ("Malden Public Schools schedule (www.district.example, hosted by Finalsite) has "
                                 "blocked automated readers, including Publick, which last read it on November 30, 2026, so what it has posted "
                                 "for the School Committee since then may be missing here")


def test_a_read_after_the_refusal_doesnt_change_the_date(tmp_path):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "finalsite_status.json").write_text(json.dumps({"updated_at": "2026-12-05T09:00:00+00:00"}))
    rows = browser_checks.annotate([ROW], {"finalsite_meetings": {}}, {STEP: {"browser_check": FOUND}},
                                   data_dir=tmp_path)
    assert "has blocked automated readers, including Publick, since December 1, 2026" in rows[0]["behind"]


def test_the_host_is_named_from_what_the_engine_last_saw(tmp_path):
    # The platform last seen on the host (the run record's platforms), for a reader of any site.
    (tmp_path / "run.json").write_text(json.dumps({"platforms": {"www.district.example": "Finalsite"}}))
    rows = browser_checks.annotate([], {"page_meetings": {}}, {"Fetch school board documents": {"browser_check": FOUND}},
                                   data_dir=tmp_path)
    assert "(www.district.example, hosted by Finalsite) has blocked automated readers, including Publick" in rows[0]["behind"]
    # A table's own platform = "..." names it too; with nothing known, only the host is named.
    rows = browser_checks.annotate([], {"page_meetings": {"platform": "Finalsite"}},
                                   {"Fetch school board documents": {"browser_check": FOUND}})
    assert "hosted by Finalsite" in rows[0]["behind"]
    rows = browser_checks.annotate([], {"page_meetings": {}}, {"Fetch school board documents": {"browser_check": FOUND}})
    assert "(www.district.example) has blocked automated readers, including Publick" in rows[0]["behind"]


def test_a_request_for_access_is_said_once_recorded():
    config = {"finalsite_meetings": {}, "access_requested": {"www.district.example": "2026-12-03"}}
    rows = browser_checks.annotate([ROW], config, {STEP: {"browser_check": FOUND}})
    assert rows[0]["behind"].endswith("; Publick has asked for access")
    other = {"finalsite_meetings": {}, "access_requested": {"www.other.example": "2026-12-03"}}
    assert "asked for access" not in browser_checks.annotate([ROW], other, {STEP: {"browser_check": FOUND}})[0]["behind"]


def test_a_request_older_than_the_refusal_isnt_this_ones():
    """A request for access made for an earlier block, left in the config, isn't said of a block that began later."""
    import datetime as dt
    for day in ("2024-05-01", dt.date(2026, 11, 30)):
        config = {"finalsite_meetings": {}, "access_requested": {"www.district.example": day}}
        behind = browser_checks.annotate([ROW], config, {STEP: {"browser_check": FOUND}})[0]["behind"]
        assert "asked for access" not in behind
    # The same day as the refusal began, in the town's time zone, is this one's.
    config = {"finalsite_meetings": {}, "access_requested": {"www.district.example": dt.date(2026, 12, 1)},
              "site": {"timezone": "America/New_York"}}
    assert browser_checks.annotate([ROW], config, {STEP: {"browser_check": FOUND}})[0]["behind"].endswith(
        "asked for access")


@pytest.mark.parametrize("requested, says", [
    ({"www": {"district": {"example": "2026-12-03"}}}, '"www.district.example" = '),
    ({"https://www.district.example/": "2026-12-03"}, "isn't a host name"),
    ({"www.district.example\n": "2026-12-03"}, "isn't a host name"),
    ({"www.district.example": "soon"}, "isn't a date"),
    ("www.district.example", "a table of hosts"),
])
def test_an_access_request_that_cant_say_what_it_means_stops_the_config(requested, says):
    with pytest.raises(SystemExit, match=says):
        browser_checks.check({"slug": "t", "access_requested": requested})
    import datetime as dt
    browser_checks.check({"access_requested": {"www.district.example": "2026-12-03",
                                               "maldenps.org": dt.date(2026, 12, 3)}})
    browser_checks.check({})


def test_a_request_keyed_in_capitals_is_the_same_host():
    config = {"finalsite_meetings": {}, "access_requested": {"WWW.District.Example": "2026-12-03"}}
    browser_checks.check(config)
    assert browser_checks.annotate([ROW], config, {STEP: {"browser_check": FOUND}})[0]["behind"].endswith(
        "asked for access")


def test_a_readers_platform_names_several_hosts_none_was_seen_on():
    """Google Drive's step refused on two of Google's hosts: the reader's platform names them both."""
    found = {**FOUND, "hosts": ["docs.google.com", "drive.google.com"]}
    behind = browser_checks.annotate([], {"drive_meetings": {}}, {DRIVE: {"browser_check": found}})[0]["behind"]
    assert "(docs.google.com, drive.google.com, hosted by Google)" in behind


def test_a_time_written_without_a_zone_compares_with_one_written_with():
    """The refusal's since and the source's last read may be written either way; neither stops the build."""
    config = {"site": {"timezone": "America/New_York"}}
    for since, read in (("2026-12-02T11:00:00", datetime(2026, 11, 30, 15, tzinfo=timezone.utc)),
                        ("2026-12-02T11:00:00+00:00", datetime(2026, 11, 30, 15)),
                        ("2026-12-06", datetime(2026, 12, 1, 9, tzinfo=timezone.utc))):
        text = browser_checks.blocked_text(config, {"since": since}, ["www.district.example"], "the website",
                                           "www.district.example", read)
        assert "which last read it on November 30, 2026" in text or "on December 1, 2026" in text


def test_several_hosts_name_an_operator_only_when_they_share_its_platform(tmp_path):
    (tmp_path / "run.json").write_text(json.dumps({"platforms": {"www.town.gov": "CivicPlus"}}))
    found = {**FOUND, "hosts": ["webapi.legistar.com", "www.town.gov"]}
    behind = browser_checks.annotate([], {"page_meetings": {}}, {"Fetch school board documents": {"browser_check": found}},
                                     data_dir=tmp_path)[0]["behind"]
    assert "(webapi.legistar.com, www.town.gov) has blocked automated readers, including Publick" in behind and "hosted by" not in behind
    found = {**FOUND, "hosts": ["a.finalsite.net", "b.finalsite.com"]}
    behind = browser_checks.annotate([], {"page_meetings": {}}, {"Fetch school board documents": {"browser_check": found}},
                                     data_dir=tmp_path)[0]["behind"]
    assert "hosted by Finalsite" in behind


def test_software_a_town_runs_itself_names_no_host():
    from pipeline import meeting_sources
    for software in ("WordPress", "Laserfiche", "DotNetNuke"):
        assert meeting_sources.operator(software) is None
    assert meeting_sources.operator("Legistar") == "Granicus"
    assert meeting_sources.operator("Google Drive") == "Google"
    assert meeting_sources.operator("Finalsite") == "Finalsite"
    # A platform only a table names is a hosted service of that name.
    assert meeting_sources.operator("Edlio") == "Edlio"
    assert browser_checks.where_text("www.city.gov", "WordPress") == "www.city.gov"
    # Every platform a reader declares is said one way or the other.
    for source in meeting_sources.SOURCES:
        meeting_sources.operator(source.platform)


def test_a_city_listing_reads_its_own_tables_platform():
    config = {"meetings": {"civicplus": {"platform": "Revize"}, "agenda_center": {}}}
    assert browser_checks.platform_of(config, None, "Fetch meetings", ["www.town.gov"], "city calendar") == "Revize"
    assert browser_checks.platform_of(config, None, "Fetch meetings", ["www.town.gov"], "Agenda Center") == "CivicPlus"
    # The table the status names wins over a guess from the listing's name.
    assert browser_checks.platform_of({"meetings": {"dnn": {}}}, None, "Fetch meetings", ["www.town.gov"],
                                      "city calendar", "meetings.dnn") == "DotNetNuke"
    # A source's listing by its exact name, not one that starts the same.
    config = {"ical_meetings": {"source_name": "Schools", "platform": "Finalsite"},
              "schedule_meetings": {"source_name": "Schools board", "platform": "Edlio"}}
    assert browser_checks.platform_of(config, None, "Fetch meetings", ["x.example"], "Schools board schedule") == "Edlio"
    assert browser_checks.platform_of(config, None, "Fetch meetings", ["x.example"], "Schools") == "Finalsite"


def test_a_shared_files_step_was_last_read_when_it_last_succeeded(tmp_path):
    (tmp_path / "checks.json").write_text(json.dumps({"Fetch 311 requests": {"last_ok": "2026-11-28T09:00:00+00:00"}}))
    assert browser_checks.last_read(tmp_path, "Fetch 311 requests") == datetime(2026, 11, 28, 9, tzinfo=timezone.utc)
    assert browser_checks.last_read(tmp_path, "Fetch minutes") is None


def test_a_run_record_a_newer_engine_saved_gives_no_platform_and_stops_nothing(tmp_path):
    """The run record is read through pipeline/data_format.py: one in a format newer than this engine's is read as
    none, as one that can't be read is, since a platform's name is only a hint."""
    from pipeline import data_format
    record = tmp_path / "run.json"
    record.write_text(json.dumps({"format": 1, "platforms": {"www.town.gov": "CivicPlus"}}))
    assert browser_checks.run_record(tmp_path) == {"platforms": {"www.town.gov": "CivicPlus"}}
    record.write_text(json.dumps({"format": data_format.CURRENT["run"] + 1, "platforms": {"www.town.gov": "CivicPlus"}}))
    assert browser_checks.run_record(tmp_path) == {}
    record.write_text("not json")
    assert browser_checks.run_record(tmp_path) == {}
    assert browser_checks.run_record(tmp_path / "none") == {}
