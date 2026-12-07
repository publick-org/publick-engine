"""The daily update's list of sources, and how a run handles a failing step."""

import json
import re
import sys
from pathlib import Path

import pytest

from pipeline import update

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


def test_a_steps_many_browser_checks_are_counted_and_its_exit_kept(fake_steps):
    fake_steps["Fetch meetings"] = "checks"
    step = update.run("gloucester")["steps"][0]
    assert step["browser_check"][0] == "https://example.org/Town Meeting 0.pdf" and len(step["browser_check"]) == 5
    assert step["error"] == ("answered with a browser check: https://example.org/Town Meeting 0.pdf, "
                             "https://example.org/Town Meeting 1.pdf, https://example.org/Town Meeting 2.pdf "
                             "and 2 more; exited with status 1")


def test_hung_step_is_stopped(fake_steps):
    fake_steps["Fetch minutes"] = "hang"
    result = update.run("gloucester", timeout=1)
    hung = next(s for s in result["steps"] if s["name"] == "Fetch minutes")
    assert hung["error"] == "stopped after 1 seconds" and hung["seconds"] < 10
    assert result["ok"] and len(result["steps"]) == len(update.SOURCES)


def test_a_town_without_a_source_skips_its_steps_without_starting_them(fake_steps, monkeypatch):
    started = []
    real = update.run_step
    monkeypatch.setattr(update, "run_step", lambda source, town, timeout, dry_run=None: started.append(source.name) or real(source, town, timeout, dry_run))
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
                       "Fetch the city's WordPress meetings": "no [wordpress_meetings] in the config",
                       "Fetch the city's meeting documents": "no [meetingdocs_meetings] in the config",
                       "Fetch the town's Laserfiche documents": "no [laserfiche_meetings] in the config",
                       "Fetch the school district's minutes library": "no [sharpschool_meetings] in the config",
                       "Fetch building permits": "no [permits] in the config",
                       "Fetch 311 requests": "no [seeclickfix] in the config",
                       "Fetch 311 requests from an open data portal": "no [socrata_311] in the config",
                       "Compute 311 scorecard": "no [seeclickfix] or [socrata_311] in the config"}
    assert result["ok"] and not set(skipped) & set(started)
    assert "Move saved documents to storage" in started
    # Minutes linked from Agenda Center and CivicClerk meetings need no [archive].
    assert "Fetch minutes" in started


def test_sources_pick_a_group(fake_steps):
    only_311 = update.run("gloucester", sources="311")["steps"]
    assert [s["name"] for s in only_311] == ["Fetch 311 requests", "Fetch 311 requests from an open data portal",
                                              "Compute 311 scorecard"]
    meetings = update.run("gloucester", sources="meetings")["steps"]
    assert len(meetings) + len(only_311) == len(update.SOURCES)
    figures = [s["name"] for s in update.run("gloucester", sources="figures")["steps"]]
    assert figures == ["Fetch tax bill", "Fetch unemployment", "Fetch school figures", "Fetch budget figures",
                       "Fetch housing figures", "Fetch place", "Fetch address ranges", "Fetch building permits"]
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
        "Fetch the city website's meetings", "Fetch the city's WordPress meetings", "Fetch the town's Laserfiche documents",
            "Fetch the school district's minutes library", "Summarize agendas", "Move saved documents to storage", "Fetch 311 requests",
        "Fetch 311 requests from an open data portal", "Compute 311 scorecard"}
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
NOT_DRY = {"Summarize agendas", "Write digest subject", "Check officials", "Move saved documents to storage",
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
    for key in ("ANTHROPIC_API_KEY", "BLS_API_KEY", *update.STORAGE, *update.COSTS, *update.SITES):
        monkeypatch.setenv(key, "x")
    copy = tmp_path / "copy" / "gloucester"
    fake_steps["Fetch meetings"] = "env"
    update.run("gloucester", dry_run=update.dry_run_env(tmp_path / "gloucester", copy))
    env = json.loads((tmp_path / "env.json").read_text())
    assert not update.SECRETS & set(env)
    assert env["PUBLICK_DRY_RUN"] == "1" and env["PUBLICK_TOWN_DIR"] == str(copy)
    assert env["PUBLICK_STEP"] == "Fetch meetings"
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
    assert "PUBLICK_NETWORK_DIR" not in update.dry_run_env(tmp_path / "gloucester", copy)


def test_a_dry_run_writes_its_checks_in_the_copy(fake_steps, tmp_path):
    from pipeline.config import load_config
    town, copy = tmp_path / "gloucester", tmp_path / "copy" / "gloucester"
    (town / "data").mkdir(parents=True)
    (copy / "data").mkdir(parents=True)
    update.run("gloucester", sources="figures", config=load_config("gloucester"), data_dir=copy / "data",
               force=True, dry_run=update.dry_run_env(town, copy))
    assert (copy / "data" / "checks.json").exists() and not list((town / "data").iterdir())


def test_a_dry_run_asks_for_no_data_folder_of_its_own(monkeypatch):
    for argv in (["--dry-run", "--data", "elsewhere"], ["--keep-copy", "elsewhere"]):
        monkeypatch.setattr(sys, "argv", ["update", "--town", "gloucester", *argv])
        with pytest.raises(SystemExit):
            update.main()
