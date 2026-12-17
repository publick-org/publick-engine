"""The daily update's list of sources, and how a run handles a failing step."""

import json
import re
import sys
from pathlib import Path

import pytest

from pipeline import browser_checks, http, update

TOWN_WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "town.yml"


def workflow_steps() -> list[dict]:
    """The update job's steps in town.yml that run a pipeline command, in order."""
    text = TOWN_WORKFLOW.read_text()
    job = text.split("\n  update:\n", 1)[1].split("\n  build:\n", 1)[0]
    steps = []
    for block in re.split(r"\n      - ", job)[1:]:
        run = re.search(r"run: python -m (pipeline\.\w+)((?: \w+)*) --town \"\$TOWN\"", block)
        if not run:
            continue
        name = re.search(r"name: (.+)", block)
        condition = re.search(r"if: (.+)", block)
        steps.append({
            "name": name.group(1).strip() if name else None,
            "module": run.group(1),
            "args": tuple(run.group(2).split()),
            "if": condition.group(1).strip() if condition else None,
            "continue_on_error": "continue-on-error: true" in block,
            "secrets": tuple(sorted(re.findall(r"(\w+): \$\{\{ secrets\.", block))),
        })
    return steps


def test_town_workflow_runs_the_same_sources():
    """town.yml runs each source as its own step; pipeline.update runs the same list."""
    # town.yml offers all, meetings, and 311; the figures run under meetings, as they always have.
    group_condition = {"meetings": "inputs.sources != '311'", "figures": "inputs.sources != '311'",
                       "311": "inputs.sources != 'meetings'"}
    steps = [s for s in workflow_steps() if s["module"] != "pipeline.freshness"]
    expected = [{"name": s.name, "module": s.module, "args": s.args, "if": group_condition[s.group],
                 "continue_on_error": not s.required, "secrets": tuple(sorted(s.secrets))}
                for s in update.SOURCES]
    assert steps == expected


@pytest.fixture
def fake_steps(monkeypatch, tmp_path):
    """Replace each step's command with a small script: 'ok', 'fail', 'hang', or 'env' (records its environment)."""
    behaviour = {}

    def command(source, town):
        kind = behaviour.get(source.name, "ok")
        script = {
            "ok": "pass",
            "fail": "import sys; sys.exit(3)",
            "hang": "import time; time.sleep(30)",
            "env": f"import json, os; open({str(tmp_path / 'env.json')!r}, 'w').write(json.dumps(dict(os.environ)))",
            # A reader that meets a browser check and, as some do with a page's error, goes on and exits 0.
            "check": "from pipeline import http; http.note_browser_check('https://example.org/meetings')",
            # Writes a file into the data folder it was given.
            "write": "import os, pathlib; p = pathlib.Path(os.environ['PUBLICK_TOWN_DIR']) / 'data' / 'written'; "
                     "p.write_text('x')",
            # A reader that read a page whose site it recognized.
            "seen": "import os; open(os.environ['PUBLICK_PLATFORMS'], 'a').write('www.d.org\\tFinalsite\\n')",
            # A reader whose last request failed with HTTP 404, then stopped.
            "http": "import sys; from pipeline import http; "
                    "http.note_fetch_error(http.FetchError('x', 500), 'https://example.org/a'); "
                    "http.note_fetch_error(http.FetchError('x', 404), 'https://example.org/b'); sys.exit(1)",
            # A meetings step one of whose calendars failed, noted twice.
            "sources": "import sys; from pipeline import http; "
                       "[http.note_failed_source('schedule_meetings', 'District schedule') for _ in range(2)]; "
                       "http.note_failed_source('meetings.civicclerk', 'CivicClerk', http.FetchError('x', 503)); "
                       "sys.exit(1)",
            # A reader a host asked to keep away for longer than is waited (pipeline/http.py RATE_LIMITED_KIND), which
            # goes on without it and exits 0.
            "rate_limited": "from pipeline import http; "
                            "http.note_browser_check('https://example.org/a.pdf', kind=http.RATE_LIMITED_KIND); "
                            "http.note_browser_check('https://example.org/b.pdf', True, http.RATE_LIMITED_KIND); "
                            "http.note_fetch_error(http.RateLimited('x', 429, 'rate_limited'), 'https://example.org/a.pdf')",
            "checks": "import sys; from pipeline import http; "
                      "[http.note_browser_check(f'https://example.org/Town Meeting {n}.pdf') for n in range(5)]; "
                      "sys.exit(1)",
        }[kind]
        return [sys.executable, "-c", script]

    monkeypatch.setattr(update, "command", command)
    return behaviour


def test_all_steps_run_and_pass(fake_steps):
    result = update.run("gloucester")
    assert result["ok"] and [s["name"] for s in result["steps"]] == [s.name for s in update.SOURCES]


def test_only_named_steps_run(fake_steps):
    """A step put off because its vendor was busy is run again on its own, later (publick.org's daily workers)."""
    result = update.run("gloucester", only=("Fetch Open Meetings portal meetings",))
    assert [s["name"] for s in result["steps"]] == ["Fetch Open Meetings portal meetings"]
    assert result["sources"] == "steps" and result["ok"]
    with pytest.raises(ValueError, match="no update step named Fetch nothing"):
        update.run("gloucester", only=("Fetch nothing",))


def test_named_steps_busy_again_run_no_follow_on_steps(fake_steps, monkeypatch):
    """A put-off run of a step and the summary steps after it: when the step finds its vendor busy again, the
    summary steps aren't run (nothing new to summarize, and no share of the allowance spent)."""
    from pipeline.http import VENDOR_BUSY_KIND
    real = update.run_step
    ran = []

    def run_step(source, *args, **kwargs):
        ran.append(source.name)
        if source.name == "Fetch Open Meetings portal meetings":
            return {"name": source.name, "ok": False, "required": False, "error": "busy", "seconds": 0,
                    "error_kind": VENDOR_BUSY_KIND}
        return real(source, *args, **kwargs)

    monkeypatch.setattr(update, "run_step", run_step)
    named = ("Fetch Open Meetings portal meetings", "Summarize agendas", "Write digest subject")
    result = update.run("gloucester", only=named)
    assert ran == ["Fetch Open Meetings portal meetings"]
    assert [s.get("skipped") for s in result["steps"][1:]] == ["nothing fetched: its vendor was busy"] * 2
    # Fetched this time: the summary steps run.
    ran.clear()
    monkeypatch.setattr(update, "run_step", lambda source, *a, **k: ran.append(source.name) or real(source, *a, **k))
    update.run("gloucester", only=named)
    assert ran == list(named)


def test_failing_source_does_not_stop_the_rest(fake_steps):
    fake_steps["Fetch meetings"] = "fail"
    result = update.run("gloucester")
    assert result["ok"]
    assert len(result["steps"]) == len(update.SOURCES)
    assert result["steps"][0] == {**result["steps"][0], "ok": False, "error": "exited with status 3"}


def test_failing_required_step_fails_the_run(fake_steps, capsys):
    fake_steps["Compute 311 scorecard"] = "fail"
    assert not update.run("gloucester")["ok"]
    assert "::error::gloucester: Compute 311 scorecard" in capsys.readouterr().out


def test_a_browser_check_is_the_steps_error_whatever_the_reader_did(fake_steps):
    fake_steps["Fetch meetings"] = "check"
    step, *others = update.run("gloucester")["steps"]
    assert (step["ok"], step["browser_check"]) == (False, ["https://example.org/meetings"])
    assert step["error"] == "answered with a browser check: https://example.org/meetings"
    assert all("browser_check" not in s and s["ok"] for s in others)


def test_a_failed_step_says_what_kind_of_error_stopped_it(fake_steps):
    """For the daily alert's causes (pipeline/alerts.py): a browser check, the last failed request's HTTP status,
    a timeout, or a reader error (no failed request)."""
    fake_steps.update({"Fetch meetings": "check", "Fetch minutes": "http", "Summarize agendas": "fail"})
    steps = {s["name"]: s for s in update.run("gloucester", timeout=5)["steps"]}
    assert (steps["Fetch meetings"]["error_kind"], steps["Fetch meetings"]["error_status"]) == ("browser_check", None)
    assert (steps["Fetch minutes"]["error_kind"], steps["Fetch minutes"]["error_status"]) == ("http", 404)
    assert steps["Fetch minutes"]["fetch_errors"] == [{"kind": "http", "status": 500, "url": "https://example.org/a"},
                                                      {"kind": "http", "status": 404, "url": "https://example.org/b"}]
    assert steps["Summarize agendas"]["error_kind"] == "reader_error" and "fetch_errors" not in steps["Summarize agendas"]
    assert all("error_kind" not in s for s in steps.values() if s["ok"])
    assert update.error_kind(True, [], []) == ("timeout", None)
    assert update.error_kind(False, ["https://x.org"], [{"kind": "browser_check", "status": 403, "url": ""}]) == (
        "browser_check", 403)
    noted = [{"table": "page_meetings", "kind": "downloads_failing"}]
    assert update.error_kind(False, [], [], sources=noted) == ("downloads_failing", None)


def test_a_failed_step_names_the_sources_it_couldnt_read(fake_steps):
    fake_steps["Fetch meetings"] = "sources"
    step, *others = update.run("gloucester")["steps"]
    assert (step["ok"], step["error_kind"]) == (False, "reader_error")
    assert step["failed_sources"] == [
        {"table": "schedule_meetings", "name": "District schedule", "kind": "reader_error", "status": None},
        {"table": "meetings.civicclerk", "name": "CivicClerk", "kind": "http", "status": 503}]
    assert all("failed_sources" not in s for s in others)


def test_a_step_gives_the_platforms_its_pages_showed(fake_steps):
    fake_steps["Fetch meetings"] = "seen"
    step, *others = update.run("gloucester")["steps"]
    assert step["ok"] and step["platforms"] == {"www.d.org": "Finalsite"}
    assert all("platforms" not in s for s in others)


def test_a_steps_many_browser_checks_are_counted_and_its_exit_kept(fake_steps):
    fake_steps["Fetch meetings"] = "checks"
    step = update.run("gloucester")["steps"][0]
    assert step["browser_check"][0] == "https://example.org/Town Meeting 0.pdf" and len(step["browser_check"]) == 5
    assert step["error"] == ("answered with a browser check: https://example.org/Town Meeting 0.pdf, "
                             "https://example.org/Town Meeting 1.pdf, https://example.org/Town Meeting 2.pdf "
                             "and 2 more; exited with status 1")


def test_a_host_that_asked_for_a_longer_wait_than_is_kept_is_the_steps_error_but_not_held(fake_steps):
    fake_steps["Fetch meetings"] = "rate_limited"
    step = update.run("gloucester")["steps"][0]
    assert not step["ok"] and step["rate_limited"] == ["https://example.org/a.pdf", "https://example.org/b.pdf"]
    assert step["rate_limited_held"] == ["https://example.org/b.pdf"]
    assert step["error"] == ("asked for no requests for longer than 300s (Retry-After): https://example.org/a.pdf, "
                             "https://example.org/b.pdf")
    assert (step["error_kind"], step["error_status"]) == ("rate_limited", 429)
    # Not a screening: nothing for checks.json to hold the host back by on the next run.
    assert not any(step.get(f) for f in browser_checks.FIELDS)
    assert http.parse_note(http.note_line("https://example.org/a b.pdf", True, http.RATE_LIMITED_KIND)) == (
        http.RATE_LIMITED_KIND, True, "https://example.org/a b.pdf")


def test_hung_step_is_stopped(fake_steps):
    fake_steps["Fetch minutes"] = "hang"
    result = update.run("gloucester", timeout=1)
    hung = next(s for s in result["steps"] if s["name"] == "Fetch minutes")
    assert hung["error"] == "stopped after 1 seconds" and hung["seconds"] < 10
    assert result["ok"] and len(result["steps"]) == len(update.SOURCES)


def test_a_town_without_a_source_skips_its_steps_without_starting_them(fake_steps, monkeypatch):
    started = []
    real = update.run_step
    monkeypatch.setattr(update, "run_step", lambda source, town, timeout, dry_run=None, held=None: started.append(source.name) or real(source, town, timeout, dry_run, held))
    from pipeline.config import load_config
    config = load_config("gloucester")
    for table in ("archive", "drive_meetings", "permits", "seeclickfix"):
        del config[table]
    result = update.run("gloucester", config=config)
    skipped = {s["name"]: s["skipped"] for s in result["steps"] if s.get("skipped")}
    assert skipped == {"Fetch School Committee documents": "no [drive_meetings] in the config",
                       "Fetch school board meetings": "no [finalsite_meetings] in the config",
                       "Fetch school board documents": "no [page_meetings] in the config",
                       "Fetch Diligent Community meetings": "no [diligent_meetings] in the config",
                       "Fetch BoardBook meetings": "no [boardbook_meetings] in the config",
                       "Fetch Open Meetings portal meetings": "no [opengov_meetings] in the config",
                       "Fetch the city website's meetings": "no [proudcity_meetings] in the config",
                       "Fetch the city website's meeting notices": "no [drupal_meetings] in the config",
                       "Fetch the city's WordPress meetings": "no [wordpress_meetings] in the config",
                       "Fetch the city's meeting documents": "no [meetingdocs_meetings] in the config",
                       "Fetch the town's Laserfiche documents": "no [laserfiche_meetings] in the config",
                       "Fetch the city website's agendas and minutes pages": "no [revize_meetings] in the config",
                       "Fetch the city website's calendar": "no [revize_calendar_meetings] in the config",
                       "Fetch the city's CivicWeb meetings": "no [civicweb_meetings] in the config",
                       "Fetch the city's CivicLive meetings": "no [civiclive_meetings] in the config",
                       "Fetch the city's Granicus meetings": "no [granicus_meetings] in the config",
                       "Fetch the city's IQM2 meetings": "no [iqm2_meetings] in the config",
                       "Fetch the school district's minutes library": "no [sharpschool_meetings] in the config",
                       "Fetch council roll calls": "no [drupal_votes] in the config",
                       "Keep matters record": "no [matters] in the config",
                       "Fetch building permits": "no [permits] in the config",
                       "Fetch 311 requests": "no [seeclickfix] in the config",
                       "Fetch 311 requests from an open data portal": "no [socrata_311] in the config",
                       "Fetch 311 requests from a CKAN portal": "no [ckan_311] in the config",
                       "Compute 311 scorecard": "no [seeclickfix] or [socrata_311] or [ckan_311] in the config"}
    assert result["ok"] and not set(skipped) & set(started)
    assert "Move saved documents to storage" in started
    # Minutes linked from Agenda Center and CivicClerk meetings need no [archive].
    assert "Fetch minutes" in started


def test_sources_pick_a_group(fake_steps):
    only_311 = update.run("gloucester", sources="311")["steps"]
    assert [s["name"] for s in only_311] == ["Fetch 311 requests", "Fetch 311 requests from an open data portal",
                                              "Fetch 311 requests from a CKAN portal", "Compute 311 scorecard"]
    meetings = update.run("gloucester", sources="meetings")["steps"]
    assert len(meetings) + len(only_311) == len(update.SOURCES)
    figures = [s["name"] for s in update.run("gloucester", sources="figures")["steps"]]
    assert figures == ["Fetch tax bill", "Fetch unemployment", "Fetch school figures", "Fetch budget figures",
                       "Fetch housing figures", "Fetch place", "Fetch council districts",
                       "Fetch address ranges", "Fetch building permits"]
    assert set(figures) < {s["name"] for s in meetings}, "meetings is still everything but 311"


def test_each_key_goes_only_to_its_step(fake_steps, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("BLS_API_KEY", "b")
    monkeypatch.setenv("STORAGE_ACCESS_KEY_ID", "c")
    fake_steps["Fetch meetings"] = "env"
    update.run("gloucester", sources="meetings")
    env = json.loads((tmp_path / "env.json").read_text())
    assert "ANTHROPIC_API_KEY" not in env and "BLS_API_KEY" not in env and env["STORAGE_ACCESS_KEY_ID"] == "c"
    fake_steps.clear()
    fake_steps["Summarize agendas"] = "env"
    update.run("gloucester", sources="meetings")
    env = json.loads((tmp_path / "env.json").read_text())
    assert env["ANTHROPIC_API_KEY"] == "a" and "BLS_API_KEY" not in env


def test_the_bucket_keys_go_only_to_the_steps_that_use_them(monkeypatch):
    keys = ("ANTHROPIC_API_KEY", "BLS_API_KEY", *update.STORAGE, *update.SITES)
    for k in keys:
        monkeypatch.setenv(k, "x")
    given = {s.name: sorted(k for k in keys if k in update.step_env(s)) for s in update.SOURCES}
    storage = sorted(update.STORAGE)
    # The steps that save or read agendas and minutes, or the 311 requests and scorecard, in the document bucket.
    assert {n for n, k in given.items() if k and set(storage) <= set(k)} == {
        "Fetch meetings", "Fetch minutes", "Fetch School Committee documents", "Fetch school board meetings",
        "Fetch school board documents", "Fetch Diligent Community meetings", "Fetch BoardBook meetings",
        "Fetch Open Meetings portal meetings", "Fetch the city's meeting documents",
        "Fetch the city website's meetings", "Fetch the city website's meeting notices",
        "Fetch the city's WordPress meetings", "Fetch the town's Laserfiche documents",
        "Fetch the city website's agendas and minutes pages", "Fetch the city website's calendar",
            "Fetch the city's CivicLive meetings", "Fetch the city's CivicWeb meetings", "Fetch the city's Granicus meetings",
            "Fetch the city's IQM2 meetings",
        "Fetch the school district's minutes library", "Summarize agendas", "Move saved documents to storage", "Fetch 311 requests",
        "Fetch 311 requests from an open data portal", "Fetch 311 requests from a CKAN portal", "Compute 311 scorecard"}
    assert given["Summarize agendas"] == sorted(["ANTHROPIC_API_KEY", *storage])
    assert given["Fetch unemployment"] == ["BLS_API_KEY"]
    assert given["Fetch 311 requests"] == given["Compute 311 scorecard"] == storage
    assert given["Fetch tax bill"] == []
    # No step publishes.
    assert not any(k in update.SITES for ks in given.values() for k in ks)


def test_command_runs_the_module_for_the_town():
    upload = next(s for s in update.SOURCES if s.module == "pipeline.documents")
    assert update.command(upload, "gloucester")[1:] == ["-m", "pipeline.documents", "upload", "--town", "gloucester"]


# The steps a dry run leaves out: they use the model, write to the bucket, or read in a browser.
NOT_DRY = {"Summarize agendas", "Keep matters record", "Write digest subject", "Check officials", "Move saved documents to storage",
           "Compute 311 scorecard"}


def test_each_step_is_named_for_the_request_log(fake_steps, tmp_path):
    fake_steps["Fetch tax bill"] = "env"
    update.run("gloucester", sources="figures")
    assert json.loads((tmp_path / "env.json").read_text())["PUBLICK_STEP"] == "Fetch tax bill"


def test_a_dry_run_leaves_out_the_steps_that_dont_only_fetch(fake_steps, tmp_path):
    result = update.run("gloucester", dry_run=update.dry_run_env(tmp_path, tmp_path / "copy"))
    assert result["ok"] and result["dry_run"] is True
    assert [s["name"] for s in result["steps"]] == [s.name for s in update.SOURCES if s.name not in NOT_DRY]
    assert {s.name for s in update.SOURCES if not s.dry_run} == NOT_DRY
    assert "dry_run" not in update.run("gloucester", sources="figures")


def test_a_dry_runs_steps_get_no_key_that_writes(fake_steps, monkeypatch, tmp_path):
    for key in ("ANTHROPIC_API_KEY", "BLS_API_KEY", *update.STORAGE, *update.COSTS, *update.SITES,
                "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(key, "x")
    copy = tmp_path / "copy" / "gloucester"
    fake_steps["Fetch meetings"] = "env"
    update.run("gloucester", dry_run=update.dry_run_env(tmp_path / "gloucester", copy))
    env = json.loads((tmp_path / "env.json").read_text())
    assert not update.SECRETS & set(env)
    assert not {"GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "GEMINI_API_KEY"} & set(env)
    assert env["PUBLICK_DRY_RUN"] == "1" and env["PUBLICK_TOWN_DIR"] == str(copy)
    assert env["PUBLICK_STEP"] == "Fetch meetings" and env["TOWN"] == "gloucester"
    # The keys that only read still go to their own step.
    fake_steps.clear()
    fake_steps["Fetch unemployment"] = "env"
    update.run("gloucester", dry_run=update.dry_run_env(tmp_path / "gloucester", copy))
    env = json.loads((tmp_path / "env.json").read_text())
    assert set(env) & update.SECRETS == {"BLS_API_KEY"}


def test_a_dry_run_works_on_a_copy_in_the_towns_network(tmp_path):
    town = tmp_path / "network" / "towns" / "gloucester-ma"
    for part in ("config", "data", "site"):
        (town / part).mkdir(parents=True)
        (town / part / "file").write_text(part)
    copy = update.copy_town(town, tmp_path / "copy")
    assert copy == tmp_path / "copy" / "gloucester-ma"
    assert sorted(p.name for p in copy.iterdir()) == ["config", "data"]
    assert (copy / "data" / "file").read_text() == "data"
    env = update.dry_run_env(town, copy)
    assert env["PUBLICK_NETWORK_DIR"] == str((tmp_path / "network").resolve())
    assert "PUBLICK_STATE_DIR" not in env
    # The network's statewide sources, read as a network run reads them, not asked for again.
    (tmp_path / "network" / "states").mkdir()
    assert update.dry_run_env(town, copy)["PUBLICK_STATE_DIR"] == str((tmp_path / "network" / "states").resolve())
    assert "PUBLICK_NETWORK_DIR" not in update.dry_run_env(tmp_path / "gloucester", copy)


def test_a_dry_run_copies_what_links_point_to(tmp_path):
    town, elsewhere = tmp_path / "gloucester", tmp_path / "elsewhere"
    (town / "data").mkdir(parents=True)
    elsewhere.mkdir()
    (town / "data" / "linked").symlink_to(elsewhere)
    copy = update.copy_town(town, tmp_path / "copy")
    assert not (copy / "data" / "linked").is_symlink() and (copy / "data" / "linked").is_dir()


def test_a_dry_run_fails_when_any_step_does(fake_steps, tmp_path):
    fake_steps["Fetch tax bill"] = "fail"
    dry = update.dry_run_env(tmp_path, tmp_path / "copy")
    assert not update.run("gloucester", sources="figures", dry_run=dry)["ok"]
    assert update.run("gloucester", sources="figures")["ok"], "outside a dry run, only required steps fail it"


def test_the_command_dry_runs_on_a_copy_and_keeps_it_when_asked(fake_steps, monkeypatch, tmp_path):
    fake_steps["Fetch meetings"] = "write"
    real = update.TOWN_DIR / "data"
    before = sorted(p.name for p in real.iterdir())
    report = tmp_path / "report.json"
    argv = ["update", "--town", "gloucester", "--sources", "meetings", "--dry-run", "--report", str(report)]
    monkeypatch.setattr(sys, "argv", [*argv, "--keep-copy", str(tmp_path / "kept")])
    assert update.main() == 0
    assert (tmp_path / "kept" / update.TOWN_DIR.name / "data" / "written").read_text() == "x"
    assert json.loads(report.read_text())["dry_run"] is True
    assert sorted(p.name for p in real.iterdir()) == before
    # Without --keep-copy, the copy is thrown away.
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(update.tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    assert update.main() == 0
    assert sorted(p.name for p in real.iterdir()) == before and not list((tmp_path / "tmp").iterdir())


def test_a_dry_run_asks_for_no_data_folder_of_its_own(monkeypatch):
    for argv, message in ((["--dry-run", "--data", "elsewhere"], "leave out --data"),
                          (["--keep-copy", "elsewhere"], "goes with --dry-run")):
        monkeypatch.setattr(sys, "argv", ["update", "--town", "gloucester", *argv])
        with pytest.raises(SystemExit, match=message):
            update.main()


def test_the_job_credentials_setting_goes_only_with_the_storage_keys(fake_steps, monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_CREDENTIALS", "default")
    monkeypatch.setenv("STORAGE_SESSION_TOKEN", "t")
    fake_steps["Fetch meetings"] = "env"
    update.run("gloucester", sources="meetings")
    env = json.loads((tmp_path / "env.json").read_text())
    assert env["STORAGE_CREDENTIALS"] == "default" and env["STORAGE_SESSION_TOKEN"] == "t"
    fake_steps.clear()
    fake_steps["Fetch unemployment"] = "env"
    update.run("gloucester", sources="meetings")
    env = json.loads((tmp_path / "env.json").read_text())
    assert "STORAGE_CREDENTIALS" not in env and "STORAGE_SESSION_TOKEN" not in env


def test_a_step_stopped_at_its_timeout_is_stopped_with_its_children(tmp_path):
    """A child the step started (a vendor gate's acquire still waiting) doesn't outlive it."""
    import os
    import time
    pid_file = tmp_path / "child"
    script = ("import subprocess, sys, time; "
              f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
              f"open({str(pid_file)!r}, 'w').write(str(p.pid)); time.sleep(60)")
    code, timed_out = update.run_alone([sys.executable, "-c", script], dict(os.environ), 2)
    assert timed_out and code is None
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the step's child outlived it")


def test_a_step_given_a_grace_is_asked_to_stop_and_saves_before_its_killed(tmp_path):
    import os
    saved = tmp_path / "saved"
    script = ("import signal, sys, time\n"
              "def stop(*a):\n"
              f"    open({str(saved)!r}, 'w').write('kept')\n"
              "    sys.exit(3)\n"
              "signal.signal(signal.SIGTERM, stop)\n"
              "time.sleep(60)\n")
    code, timed_out = update.run_alone([sys.executable, "-c", script], dict(os.environ), 2, grace=10)
    assert timed_out and code is None and saved.read_text() == "kept"
    # One that doesn't stop within its grace is killed all the same.
    stubborn = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    code, timed_out = update.run_alone([sys.executable, "-c", stubborn], dict(os.environ), 1, grace=1)
    assert timed_out and code is None



def test_a_step_given_a_grace_saves_when_the_run_itself_is_stopped(tmp_path):
    """The run stopped while a step runs (document_archive raises SystemExit at SIGTERM): the step is asked to stop
    and given its grace to save, then the stop goes on."""
    import os
    import signal
    import time
    saved, ready = tmp_path / "saved", tmp_path / "ready"
    script = ("import signal, sys, time\n"
              "def stop(*a):\n"
              f"    open({str(saved)!r}, 'w').write('kept')\n"
              "    sys.exit(3)\n"
              "signal.signal(signal.SIGTERM, stop)\n"
              f"open({str(ready)!r}, 'w').write('')\n"
              "time.sleep(60)\n")

    def stopped(signum, frame):
        # The run's stop, once the step is far enough along to have its own handler.
        if ready.exists():
            signal.setitimer(signal.ITIMER_REAL, 0)
            raise SystemExit(143)
    previous = signal.signal(signal.SIGALRM, stopped)
    started = time.monotonic()
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.2, 0.2)
        with pytest.raises(SystemExit):
            update.run_alone([sys.executable, "-c", script], dict(os.environ), None, grace=10)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert saved.read_text() == "kept" and time.monotonic() - started < 10


def test_a_run_stopped_while_a_step_saves_lets_it_finish_then_stops(tmp_path):
    """The run's stop arriving in a step's grace (it's saving after its time) doesn't leave the step running."""
    import os
    import signal
    import time
    saved, saving = tmp_path / "saved", tmp_path / "saving"
    script = ("import signal, sys, time\n"
              "def stop(*a):\n"
              f"    open({str(saving)!r}, 'w').write('')\n"
              "    time.sleep(1)\n"
              f"    open({str(saved)!r}, 'w').write('kept')\n"
              "    sys.exit(3)\n"
              "signal.signal(signal.SIGTERM, stop)\n"
              "time.sleep(60)\n")

    def stopped(signum, frame):
        if saving.exists():
            signal.setitimer(signal.ITIMER_REAL, 0)
            raise SystemExit(143)
    previous = signal.signal(signal.SIGALRM, stopped)
    started = time.monotonic()
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.1, 0.1)
        with pytest.raises(SystemExit):
            update.run_alone([sys.executable, "-c", script], dict(os.environ), 0.5, grace=30)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert saved.read_text() == "kept" and time.monotonic() - started < 15
