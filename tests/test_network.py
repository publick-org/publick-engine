"""Running many towns from one repository: planning batches, running a town, and the run's report."""

import io
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pipeline import alerts, data_format, network


def make_root(tmp_path, towns=("gloucester-ma", "manchester-nh", "salem-ma")):
    for name in towns:
        (tmp_path / "towns" / name / "config").mkdir(parents=True)
        (tmp_path / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text("")
    return tmp_path


def batches(result):
    return [b["towns"].split() for b in result["include"]]


def test_loads_with_the_standard_library_only():
    """The network workflow's plan and home jobs run this module without installing the engine's
    requirements, so importing it mustn't need any of them (v1.31.0 broke both jobs so)."""
    names = [line.split("==")[0].strip().replace("-", "_").lower()
             for line in (network.ENGINE_DIR / "requirements.txt").read_text().splitlines() if line.strip()]
    blocker = ("import sys\n"
               f"BLOCKED = {set(names)!r}\n"
               "class Block:\n"
               "    def find_spec(self, name, path=None, target=None):\n"
               "        if name.split('.')[0].lower() in BLOCKED:\n"
               "            raise ModuleNotFoundError(name + ' is not installed in this job')\n"
               "sys.meta_path.insert(0, Block())\n"
               "import pipeline.network\n"
               # run_record() reads a town kept in the town data bucket with its module, and boto3 alone.
               "import pipeline.town_data\n")
    result = subprocess.run([sys.executable, "-c", blocker], capture_output=True, text=True,
                            cwd=network.ENGINE_DIR, env={**os.environ, "PYTHONPATH": str(network.ENGINE_DIR)})
    assert result.returncode == 0, result.stderr


def test_finds_towns_and_their_config_names(tmp_path):
    root = make_root(tmp_path)
    (root / "towns" / "not-a-town").mkdir()
    assert network.town_dirs(root) == ["gloucester-ma", "manchester-nh", "salem-ma"]
    assert network.slug(root, "gloucester-ma") == "gloucester"


def test_plan_batches_every_town(tmp_path):
    root = make_root(tmp_path)
    assert batches(network.plan(root, batch_size=2)) == [["gloucester-ma", "salem-ma"], ["manchester-nh"]]
    assert network.plan(root, batch_size=2)["include"][0]["name"] == "gloucester-ma +1"
    assert batches(network.plan(root, batch_size=4)) == [["gloucester-ma", "manchester-nh", "salem-ma"]]
    assert network.plan(make_root(tmp_path / "empty", ()))["include"] == []


def test_plan_spreads_the_slow_towns_over_the_jobs(tmp_path):
    """The 2026-10-07 daily run, by the time each town's last fetching run took: in order, the three
    slow 311 towns and Lewiston made one job of over two hours, whose runner was lost."""
    minutes = {"malden-ma": 45, "manchester-nh": 44, "burlington-vt": 47, "lewiston-me": 5, "lawrence-ma": 3,
               "wallingford-ct": 8, "beverly-ma": 5, "gloucester-ma": 16, "bangor-me": 28, "south-kingstown-ri": 5}
    root = make_root(tmp_path, tuple(minutes))
    for name, took in minutes.items():
        write_record(root, name, started_at="2026-10-06T09:00:00+00:00",
                     finished_at=f"2026-10-06T{9 + took // 60:02d}:{took % 60:02d}:00+00:00")
    jobs = batches(network.plan(root, batch_size=4))
    assert len(jobs) == 3 and all(len(job) <= 4 for job in jobs)
    assert sorted(sum(jobs, [])) == sorted(minutes)
    assert all(len({"malden-ma", "manchester-nh", "burlington-vt"} & set(job)) == 1 for job in jobs)
    assert max(sum(minutes[t] for t in job) for job in jobs) <= 75
    # A town with no record, or one that can't be read, counts as UNKNOWN_RUN_SECONDS.
    (root / "towns" / "lewiston-me" / "data" / network.RUN_RECORD).write_text("{")
    assert network.last_run_seconds(root, "lewiston-me") == network.UNKNOWN_RUN_SECONDS
    assert network.last_run_seconds(make_root(tmp_path / "new", ("salem-ma",)), "salem-ma") == network.UNKNOWN_RUN_SECONDS


def test_slots_split_towns_stably(tmp_path):
    towns = [f"town{i}-ma" for i in range(40)]
    root = make_root(tmp_path, towns)
    runs = [sum(batches(network.plan(root, slots=4, run_slot=k, batch_size=100)), []) for k in range(4)]
    assert sorted(sum(runs, [])) == sorted(towns)
    assert all(runs), "each of the day's runs has some towns"
    # A town's slot depends only on its own name, so adding towns never moves it.
    assert network.slot("gloucester-ma", 4) == network.slot("gloucester-ma", 4)
    assert all(network.slot(t, 4) == k for k, run in enumerate(runs) for t in run)


def test_plan_only_named_towns(tmp_path):
    root = make_root(tmp_path)
    assert batches(network.plan(root, only=["salem-ma"])) == [["salem-ma"]]
    with pytest.raises(SystemExit, match="nowhere-ma"):
        network.plan(root, only=["nowhere-ma"])


def test_changes_rebuild_the_towns_they_touch(tmp_path):
    towns = ["gloucester-ma", "manchester-nh", "salem-ma"]
    assert network.changed_towns(["towns/salem-ma/config/salem.toml"], towns) == ["salem-ma"]
    assert network.changed_towns(["towns/salem-ma/site/static/share/salem.png", "README.md"], towns) == ["salem-ma"]
    assert network.changed_towns(["towns/salem-ma/data/311/requests.json"], towns) == []
    assert network.changed_towns(["engine-version"], towns) == towns
    assert network.changed_towns(["home/index.html"], towns) == []
    root = make_root(tmp_path)
    assert batches(network.plan(root, changed=["towns/salem-ma/config/salem.toml"])) == [["salem-ma"]]


def test_only_what_a_town_s_build_reads_rebuilds_it():
    """The rule names what a build reads; everything else, the workflows among them, touches no town."""
    towns = ["gloucester-ma", "manchester-nh", "salem-ma"]
    states = {"gloucester-ma": "ma", "manchester-nh": "nh", "salem-ma": "ma"}
    # A workflow alone, any workflow (coverage.yml was on no hand-made list), or another file under .github/.
    assert network.changed_towns([".github/workflows/network.yml"], towns) == []
    assert network.changed_towns([".github/workflows/coverage.yml"], towns) == []
    assert network.changed_towns([".github/FUNDING.yml", ".github/workflows/engine-image.yml"], towns) == []
    assert network.changed_towns(["scripts/build_home.py", "workers/archive_aws.py", "coverage/ma.csv",
                                  "states/ma/dls/rates.json", "README.md"], towns) == []
    # What every town's build reads.
    assert network.changed_towns(["engine-version"], towns) == towns
    assert network.changed_towns(["defaults/network.toml"], towns) == towns
    assert network.changed_towns(["workers/daily-town.sh"], towns) == towns
    assert network.changed_towns(["workers/daily_aws.py"], towns) == towns
    # A state's layer: its towns alone; without the towns' states, every town.
    assert network.changed_towns(["defaults/states/ma.toml"], towns, states) == ["gloucester-ma", "salem-ma"]
    assert network.changed_towns(["defaults/states/nh.toml", ".github/workflows/coverage.yml"], towns, states) \
        == ["manchester-nh"]
    assert network.changed_towns(["defaults/states/ma.toml"], towns) == towns
    # A workflow beside a town's change doesn't widen it.
    assert network.changed_towns([".github/workflows/network.yml", "towns/salem-ma/config/salem.toml"], towns) \
        == ["salem-ma"]


def test_build_inputs_are_the_rule_as_a_paths_filter():
    assert network.build_inputs() == ["engine-version", "workers/daily-town.sh", "workers/daily_aws.py",
                                      "defaults/**", "towns/**", "!towns/*/data/**"]


def test_a_config_changed_in_its_runs_table_alone_builds_nothing():
    old = '[town]\nname = "Salem"\n\n[runs]\ndaily = "aws"\n'
    assert not network.config_builds(old, old + 'archive = "aws"\n')
    assert not network.config_builds('[town]\nname = "Salem"\n', old)
    assert network.config_builds(old, old.replace("Salem", "Salem, MA"))
    assert network.config_builds(old, "not toml [")


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})


def test_a_runs_only_change_plans_no_town(tmp_path):
    root = make_root(tmp_path)
    salem = root / "towns" / "salem-ma" / "config" / "salem.toml"
    gloucester = root / "towns" / "gloucester-ma" / "config" / "gloucester.toml"
    salem.write_text('[town]\nname = "Salem"\n')
    gloucester.write_text('[town]\nname = "Gloucester"\n')
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    since = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    salem.write_text('[town]\nname = "Salem"\n\n[runs]\narchive = "aws"\n')
    gloucester.write_text('[town]\nname = "Gloucester"\nstate_abbr = "MA"\n')
    changed = ["towns/salem-ma/config/salem.toml", "towns/gloucester-ma/config/gloucester.toml"]
    assert batches(network.plan(root, changed=changed, since=since)) == [["gloucester-ma"]]
    # Without the commit to compare with, a config change is a change.
    assert sorted(sum(batches(network.plan(root, changed=changed)), [])) == ["gloucester-ma", "salem-ma"]
    # A new town's config is a change, whatever it holds.
    new = root / "towns" / "nashua-nh" / "config"
    new.mkdir(parents=True)
    (new / "nashua.toml").write_text('[runs]\ndaily = "aws"\n')
    assert batches(network.plan(root, changed=["towns/nashua-nh/config/nashua.toml"], since=since)) \
        == [["nashua-nh"]]


def test_a_layer_changed_in_its_runs_table_alone_plans_no_town(tmp_path):
    """Every town's runs moved in the network's layer, or a state's, publish none; any other change to a layer
    publishes the towns that take it."""
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma"))
    for folder, name in (("salem-ma", "Salem"), ("gloucester-ma", "Gloucester")):
        (root / "towns" / folder / "config" / f"{name.lower()}.toml").write_text(
            f'[town]\nname = "{name}"\nstate_abbr = "MA"\n')
    layer = root / "defaults" / "network.toml"
    state = root / "defaults" / "states" / "ma.toml"
    state.parent.mkdir(parents=True)
    layer.write_text('[town_data]\nmode = "store"\n\n[runs]\ndaily = "aws"\n')
    state.write_text('[town]\nstate = "Massachusetts"\n')
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    since = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    layer.write_text('[town_data]\nmode = "store"\n\n[runs]\ndaily = "github"\narchive = "aws"\n')
    state.write_text('[town]\nstate = "Massachusetts"\n\n[runs]\nrecordings = "aws"\n')
    changed = ["defaults/network.toml", "defaults/states/ma.toml"]
    assert batches(network.plan(root, changed=changed, since=since)) == []
    # Anything else in a layer is what a build reads.
    layer.write_text('[town_data]\nmode = "both"\n\n[runs]\ndaily = "aws"\n')
    assert sorted(sum(batches(network.plan(root, changed=["defaults/network.toml"], since=since)), [])) \
        == ["gloucester-ma", "salem-ma"]
    state.write_text('[town]\nstate = "Mass."\n')
    assert sorted(sum(batches(network.plan(root, changed=["defaults/states/ma.toml"], since=since)), [])) \
        == ["gloucester-ma", "salem-ma"]


@pytest.fixture(autouse=True)
def no_second_bucket(monkeypatch, tmp_path_factory):
    """No second sites bucket, unless a test sets one, whatever the shell running the tests has; and a job of its own
    for the note that one failed."""
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path_factory.mktemp("runner-temp")))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    for k in network.MIRROR_KEYS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def launched_by_default(monkeypatch, request):
    """A test town with no run record is published as one already launched, unless the test is about the launch gate
    (the mark launch_gate), which runs launch_held() itself."""
    if "launch_gate" not in request.keywords:
        monkeypatch.setattr(network, "launch_held", lambda root, name: None)


@pytest.fixture
def steps(monkeypatch):
    """Record each step instead of running it; a step named in `failing` fails."""
    calls, failing = [], set()

    def fake(name, cmd, env, cwd, timeout):
        calls.append({"name": name, "cmd": cmd, "env": env, "cwd": cwd, "timeout": timeout})
        ok = name not in failing
        return {"name": name, "ok": ok, "error": None if ok else "exited with status 1", "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    return calls, failing


def test_run_builds_checks_and_publishes_a_town(tmp_path, steps):
    calls, _ = steps
    root = make_root(tmp_path)
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=tmp_path / "reports")
    assert [c["name"] for c in calls] == ["Fetch new data", "Check data freshness", "Build site", "Check site",
                                          "Publish site", "Check live site"]
    assert result["ok"] and result["deployed"] and not result["stale"]
    env = calls[0]["env"]
    assert env["TOWN"] == "gloucester" and env["PUBLICK_TOWN_DIR"] == str(root / "towns" / "gloucester-ma")
    assert str(network.ENGINE_DIR) in env["PYTHONPATH"].split(":")
    assert "GITHUB_STEP_SUMMARY" not in env
    assert calls[3]["env"]["PUBLICK_SITE_DIR"] == str(root / "towns" / "gloucester-ma" / "_site")
    assert json.loads((tmp_path / "reports" / "gloucester-ma.json").read_text()) == result
    assert calls[0]["cmd"][calls[0]["cmd"].index("--sources") + 1] == "all"
    assert calls[3]["cmd"][calls[3]["cmd"].index("-n") + 1] == network.check_workers(calls[3]["env"]), \
        "the browser checks run on every core the memory allows"


def test_a_forced_run_checks_every_figure_source(tmp_path, steps):
    # A figure source checked weekly, whose calculation changed: a run by hand can check it now.
    calls, _ = steps
    network.run_town(make_root(tmp_path), "gloucester-ma", fetch=True, deploy=False, reports=None, force=True)
    assert "--force" in calls[0]["cmd"]
    calls.clear()
    network.run_town(make_root(tmp_path / "again"), "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert "--force" not in calls[0]["cmd"]


def test_each_step_gets_only_the_keys_it_uses(tmp_path, steps, monkeypatch):
    calls, _ = steps
    for k in network.FETCH_KEYS + network.PUBLISH_KEYS:
        monkeypatch.setenv(k, "x")
    network.run_town(make_root(tmp_path), "gloucester-ma", fetch=True, deploy=True, reports=None)
    given = {c["name"]: {k for k in network.FETCH_KEYS + network.PUBLISH_KEYS if k in c["env"]} for c in calls}
    assert given == {"Fetch new data": set(network.FETCH_KEYS), "Check data freshness": set(), "Build site": set(),
                     "Check site": set(), "Publish site": set(network.PUBLISH_KEYS), "Check live site": set()}
    # Everything else is passed on.
    assert all(c["env"]["TOWN"] and c["env"]["PATH"] for c in calls)


def test_a_second_sites_bucket_is_published_to_with_its_own_keys(tmp_path, steps, monkeypatch, capsys):
    calls, failing = steps
    for k in network.FETCH_KEYS + network.PUBLISH_KEYS:
        monkeypatch.setenv(k, "first")
    for k in ("BUCKET", "REGION", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "SESSION_TOKEN"):
        monkeypatch.setenv(f"SITES_MIRROR_{k}", "second")
    result = network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    names = [c["name"] for c in calls]
    assert names[-4:] == ["Publish site", "Publish site to the mirror", "Prune site on the mirror", "Check live site"]
    assert result["ok"] and result["deployed"] and result["mirror"]["ok"]
    assert [s["name"] for s in result["steps"]][-2:] == ["Publish site", "Check live site"]
    mirror = calls[names.index("Publish site to the mirror")]
    # Its own settings, and none of the first bucket's: not its endpoint (R2's), credentials or layout. Each
    # site's files are its own there.
    assert {k: mirror["env"].get(k) for k in network.PUBLISH_KEYS} == {
        "SITES_ENDPOINT": None, "SITES_BUCKET": "second", "SITES_ACCESS_KEY_ID": "second",
        "SITES_SECRET_ACCESS_KEY": "second", "SITES_SESSION_TOKEN": "second", "SITES_REGION": "second",
        "SITES_CREDENTIALS": None, "SITES_BLOBS": "site"}
    assert mirror["cmd"][-4:] == ["--town", "gloucester", "--site", mirror["cmd"][-1]]
    assert calls[names.index("Prune site on the mirror")]["cmd"][-5:] == [
        "prune", "--town", "gloucester", "--slack", str(network.MIRROR_PRUNE_SLACK)]
    # The second bucket's keys reach no other step, and no step gets both buckets'.
    for c in calls:
        assert not any(k in c["env"] for k in network.MIRROR_KEYS), c["name"]
    assert calls[names.index("Publish site")]["env"]["SITES_BUCKET"] == "first"

    assert {c["name"]: c["timeout"] for c in calls if "mirror" in c["name"]} == dict.fromkeys(
        ["Publish site to the mirror", "Prune site on the mirror"], network.MIRROR_TIMEOUT)

    # The second bucket failing is warned of once, leaves the town's run and publish as they were, and isn't
    # tried again for the towns after.
    calls.clear()
    capsys.readouterr()
    failing.add("Prune site on the mirror")
    result = network.run_town(make_root(tmp_path / "again"), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert result["ok"] and result["deployed"] and not result["mirror"]["ok"]
    assert "::warning::The second sites bucket (its settings are SITES_MIRROR_*) failed" in capsys.readouterr().out
    calls.clear()
    later = network.run_town(make_root(tmp_path / "later"), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert later["ok"] and later["mirror"]["skipped"].startswith("gloucester: Prune site on the mirror")
    assert not any("mirror" in c["name"] for c in calls) and "::warning::" not in capsys.readouterr().out


def test_a_second_bucket_s_failure_holds_for_the_job_s_later_processes(tmp_path, steps, monkeypatch):
    # network.yml runs each town, and each collect pass, in a process of its own: the note is a file in the job's
    # RUNNER_TEMP, read again by each.
    calls, failing = steps
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "second")
    monkeypatch.setenv("GITHUB_RUN_ID", "41")
    failing.add("Publish site to the mirror")
    network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    note = network.mirror_failed_path()
    assert note.parent == Path(os.environ["RUNNER_TEMP"]) and "Publish site to the mirror" in note.read_text()
    failing.clear()
    calls.clear()
    later = network.run_town(make_root(tmp_path / "later"), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert later["mirror"]["skipped"].startswith("gloucester: Publish site to the mirror")
    assert not any("mirror" in c["name"] for c in calls)
    # Another run's note, or an old one, is no failure of this job's.
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    assert network.mirror_failed() is None
    monkeypatch.setenv("GITHUB_RUN_ID", "41")
    old = time.time() - (network.MIRROR_FAILED_HOURS + 1) * 3600
    os.utime(note, (old, old))
    assert network.mirror_failed() is None


def test_a_second_bucket_is_tried_only_after_the_first_and_never_with_shared_files(tmp_path, steps, monkeypatch, capsys):
    calls, failing = steps
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "second")
    failing.add("Publish site")
    result = network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert "mirror" not in result and not any("mirror" in c["name"] for c in calls)
    failing.clear()
    monkeypatch.setenv("SITES_MIRROR_BLOBS", "shared")
    result = network.run_town(make_root(tmp_path / "again"), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert result["ok"] and not result["mirror"]["ok"] and "never pruned" in result["mirror"]["skipped"]
    assert not any("mirror" in c["name"] for c in calls)


def test_the_second_bucket_is_in_the_run_s_summary_and_not_the_town_s_record(tmp_path, steps, monkeypatch):
    calls, failing = steps
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "second")
    failing.add("Publish site to the mirror")
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir(exist_ok=True)
    reports = tmp_path / "reports"
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=reports)
    assert not result["mirror"]["ok"] and "mirror" in json.loads((reports / "gloucester-ma.json").read_text())
    assert "mirror" not in json.loads((root / "towns" / "gloucester-ma" / "data" / network.RUN_RECORD).read_text())
    summary, ok = network.report(reports)
    assert "**1 not published to the second sites bucket**: gloucester-ma" in summary and ok


def test_without_a_second_sites_bucket_there_is_no_mirror(tmp_path, steps, monkeypatch):
    calls, _ = steps
    for k in network.MIRROR_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SITES_MIRROR_ACCESS_KEY_ID", "a key without its bucket")
    result = network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert "mirror" not in result and not any("mirror" in c["name"] for c in calls)


def test_a_run_can_fetch_only_some_sources(tmp_path, steps, monkeypatch):
    calls, _ = steps
    root = make_root(tmp_path)
    monkeypatch.setattr("sys.argv", ["network", "run", "--root", str(root), "--towns", "salem-ma", "--fetch",
                                     "--sources", "figures"])
    network.main()
    fetch = calls[0]["cmd"]
    assert fetch[fetch.index("--sources") + 1] == "figures"


def test_a_fetching_run_records_its_result_for_the_status_page(tmp_path, steps, monkeypatch):
    calls, failing = steps
    rows = [{"label": "311 requests", "updated_at": "2026-09-28T23:45:55-04:00", "max_days": 2, "stale": False},
            {"label": "Meeting summaries", "updated_at": None, "max_days": 2, "stale": True,
             "waiting": [f"agenda {i}" for i in range(25)]}]
    fake = network.step

    def step(name, cmd, env, cwd, timeout):
        if name == "Check data freshness":
            Path(cmd[cmd.index("--report") + 1]).write_text(json.dumps(rows))
        return fake(name, cmd, env, cwd, timeout)

    monkeypatch.setattr(network, "step", step)
    failing.update({"Check data freshness", "Publish site"})
    root = make_root(tmp_path)
    (root / "engine-version").write_text("v1.5.0\n")
    town = root / "towns" / "gloucester-ma"
    (town / "data").mkdir()
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    record = json.loads((town / "data" / network.RUN_RECORD).read_text())
    # Saved in this engine's run record format (pipeline/data_format.py), which its readers leave out.
    assert record.pop("format") == data_format.CURRENT["run"]
    assert record == result
    assert record["engine"] == "v1.5.0" and record["started_at"] <= record["finished_at"]
    assert record["stale"] and not record["ok"] and not record["deployed"]
    summaries = record["sources"][1]
    assert len(summaries["waiting"]) == network.WAITING_KEPT and summaries["waiting_count"] == 25
    assert record["sources"][0] == rows[0]
    assert record["fact_checks"]["summaries"] == 0
    # A town with no meetings yet has nothing missing (pipeline/document_gaps.py).
    assert record["documents"]["held"] == 0 and record["documents"]["counts"]["no_documents"] == 0
    assert record["agendas"]["held"] == 0 and record["agendas"]["ok"] and not record["agendas"]["checked"]
    assert record["agendas"]["min_share"] == 0.7
    assert not (town / ".freshness-report.json").exists()


def test_a_run_without_fetching_records_nothing(tmp_path, steps):
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir()
    result = network.run_town(root, "gloucester-ma", fetch=False, deploy=False, reports=None)
    assert result["engine"] is None and result["sources"] is None
    assert not (root / "towns" / "gloucester-ma" / "data" / network.RUN_RECORD).exists()


def test_a_town_that_fails_its_checks_is_not_published(tmp_path, steps):
    calls, failing = steps
    failing.add("Check site")
    result = network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert [c["name"] for c in calls] == ["Build site", "Check site"]
    assert not result["ok"] and not result["deployed"]


def test_a_site_the_worker_doesnt_serve_isnt_counted_as_published(tmp_path, steps):
    calls, failing = steps
    failing.add("Check live site")
    result = network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert calls[-1]["cmd"][2:4] == ["pipeline.deploy", "check"]
    assert not result["ok"] and not result["deployed"]
    failing.clear()
    failing.add("Publish site")
    calls.clear()
    network.run_town(make_root(tmp_path / "again"), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert "Check live site" not in [c["name"] for c in calls], "nothing published, nothing to check"


def test_a_failed_build_is_not_checked(tmp_path, steps):
    calls, failing = steps
    failing.add("Build site")
    network.run_town(make_root(tmp_path), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert [c["name"] for c in calls] == ["Build site"]


def test_stale_data_is_reported_but_still_published(tmp_path, steps):
    _, failing = steps
    failing.add("Check data freshness")
    result = network.run_town(make_root(tmp_path), "gloucester-ma", fetch=True, deploy=True, reports=None)
    assert result["ok"] and result["stale"] and result["deployed"]


@pytest.mark.parametrize("in_git", [True, False])
def test_failed_update_leaves_311_data_as_it_was(tmp_path, monkeypatch, in_git):
    """With or without git: a town kept in the town data bucket alone has no data in git."""
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data" / "311"
    data.mkdir(parents=True)
    (data / "requests.json").write_text("before")
    (data / "old.json").write_text("kept")
    if in_git:
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org"]
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run([*git, "commit", "-qm", "data"], cwd=root, check=True)

    def fake(name, cmd, env, cwd, timeout):
        if name == "Fetch new data":
            # The step changes the folder, then fails.
            (data / "requests.json").write_text("half-updated")
            (data / "new.json").write_text("partial")
            (data / "old.json").unlink()
            return {"name": name, "ok": False, "error": "exited with status 1", "seconds": 0.0}
        return {"name": name, "ok": True, "error": None, "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert not result["ok"]
    assert (data / "requests.json").read_text() == "before" and (data / "old.json").read_text() == "kept"
    assert not (data / "new.json").exists()


def test_failed_update_takes_away_a_311_folder_it_started(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data" / "311"

    def fake(name, cmd, env, cwd, timeout):
        if name == "Fetch new data":
            data.mkdir(parents=True)
            (data / "requests.json").write_text("partial")
        return {"name": name, "ok": name != "Fetch new data", "error": None, "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert not data.exists()


def test_failed_update_puts_back_a_311_folder_it_deleted(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data" / "311"
    data.mkdir(parents=True)
    (data / "requests.json").write_text("kept")

    def fake(name, cmd, env, cwd, timeout):
        if name == "Fetch new data":
            shutil.rmtree(data)
        return {"name": name, "ok": name != "Fetch new data", "error": None, "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert (data / "requests.json").read_text() == "kept"


def test_run_continues_after_a_failing_town(tmp_path, steps, monkeypatch):
    calls, failing = steps
    failing.add("Build site")
    root = make_root(tmp_path)
    monkeypatch.setattr("sys.argv", ["network", "run", "--root", str(root), "--towns", "gloucester-ma,salem-ma"])
    assert network.main() == 1
    assert [c["env"]["TOWN"] for c in calls] == ["gloucester", "salem"]


def test_report_lists_every_town_and_fails_once(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    good = {"town": "gloucester", "folder": "gloucester-ma", "ok": True, "stale": False, "deployed": True,
            "steps": [{"name": "Build site", "ok": True}],
            "update": {"steps": [{"name": "Fetch tax bill", "ok": False}]}}
    bad = {"town": "salem", "folder": "salem-ma", "ok": False, "stale": True, "deployed": False, "update": None,
           "steps": [{"name": "Build site", "ok": False}]}
    (reports / "gloucester-ma.json").write_text(json.dumps(good))
    table, ok = network.report(reports)
    assert ok and "| gloucester-ma | published | fresh | Fetch tax bill (fetch) |" in table
    (reports / "salem-ma.json").write_text(json.dumps(bad))
    table, ok = network.report(reports)
    assert not ok and "2 towns; 1 need attention" in table
    assert "| salem-ma | **failed** | **stale** | Build site |" in table


def test_report_sums_the_agenda_item_actions_taken_away(tmp_path):
    """The run's report gives the agenda item actions the check took away over all its towns, and the towns with the
    most: a town's own alert names it only once most of its actions are taken away."""
    reports = tmp_path / "reports"
    reports.mkdir()
    base = {"ok": True, "stale": False, "deployed": True, "steps": [], "update": None}
    counts = {"lynn-ma": (40, 13), "salem-ma": (30, 0), "gloucester-ma": (20, 7), "malden-ma": None}
    for town, c in counts.items():
        record = {**base, "town": town, "folder": town,
                  "agenda_actions": {"agendas": 2, "given": c[0], "taken_away": c[1]} if c else None}
        (reports / f"{town}.json").write_text(json.dumps(record))
    table, ok = network.report(reports)
    assert ok and (f"Agenda item actions, last {network.ACTIONS_DAYS} days: 20 of 90 given taken away by the check, in 2 "
                   "of 3 towns; most: lynn-ma (13), gloucester-ma (7).") in table
    # None counted: no line.
    for town in counts:
        (reports / f"{town}.json").write_text(json.dumps({**base, "town": town, "folder": town}))
    assert "Agenda item actions" not in network.report(reports)[0]


def test_real_step_reports_exit_status_and_timeout(tmp_path):
    env = {"TOWN": "t"}
    assert network.step("ok", ["true"], env, tmp_path, 10)["ok"]
    assert network.step("fail", ["false"], env, tmp_path, 10)["error"] == "exited with status 1"
    assert network.step("hang", ["sleep", "30"], env, tmp_path, 0.5)["error"] == "stopped after 0.5 seconds"


def test_engine_dir_is_this_checkout():
    assert (network.ENGINE_DIR / "pipeline" / "network.py").exists()
    assert Path(network.__file__).resolve().parent.parent == network.ENGINE_DIR


def test_daily_runs_sample_the_browser_checks(tmp_path, steps, monkeypatch):
    calls, _ = steps
    monkeypatch.setenv("PUBLICK_CHECK_PAGES", "sample")  # left over in the environment: must not sample a full run
    root = make_root(tmp_path)
    network.run_town(root, "gloucester-ma", fetch=False, deploy=False, reports=None)
    network.run_town(root, "salem-ma", fetch=False, deploy=False, reports=None, sample_checks=True)
    checks = [c["env"] for c in calls if c["name"] == "Check site"]
    assert "PUBLICK_CHECK_PAGES" not in checks[0]
    assert checks[1]["PUBLICK_CHECK_PAGES"] == "sample"


def test_a_fetching_run_succeeds_when_a_town_fails(tmp_path, steps, monkeypatch, capsys):
    _, failing = steps
    failing.add("Build site")
    root = make_root(tmp_path)
    monkeypatch.setattr("sys.argv", ["network", "run", "--root", str(root), "--towns", "salem-ma", "--fetch"])
    # The data is still committed, and the daily alert lists the town; the run doesn't fail for it.
    assert network.main() == 0
    assert "::warning::salem-ma: Build site" in capsys.readouterr().out


def test_report_fails_only_for_a_town_that_failed_without_fetching(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    fetched = {"town": "salem", "folder": "salem-ma", "ok": False, "stale": True, "deployed": False,
               "fetched": True, "update": {"steps": []}, "steps": [{"name": "Build site", "ok": False}]}
    published = {"town": "lynn", "folder": "lynn-ma", "ok": True, "stale": False, "deployed": True,
                 "fetched": True, "update": {"steps": []}, "steps": [{"name": "Publish site", "ok": True}]}
    (reports / "salem-ma.json").write_text(json.dumps(fetched))
    (reports / "lynn-ma.json").write_text(json.dumps(published))
    table, ok = network.report(reports)
    assert ok and "| salem-ma | **failed** | **stale** | Build site |" in table
    assert "**1 not published**: salem-ma" in table


def test_a_fetching_run_that_published_no_town_fails(tmp_path):
    """The 2026-10-02 daily run finished green with 3 of 3 towns not published."""
    reports = tmp_path / "reports"
    reports.mkdir()
    for town in ("gloucester-ma", "malden-ma"):
        (reports / f"{town}.json").write_text(json.dumps({
            "town": town, "folder": town, "ok": False, "stale": False, "deployed": False, "fetched": True,
            "update": {"steps": []}, "steps": [{"name": "Check site", "ok": False}]}))
    table, ok = network.report(reports)
    assert not ok and "**2 not published**" in table and "No town in this run was published" in table


def test_a_run_that_publishes_without_fetching_updates_the_run_record(tmp_path, steps, monkeypatch):
    """A daily run that couldn't publish, then a fix published by a push: the run record says
    the town is published, and when, so the status page and the alert don't wait for the next day."""
    _, failing = steps
    clock = {"at": "2026-10-02T09:00:00+00:00"}
    monkeypatch.setattr(network, "now", lambda: clock["at"])
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir()
    failing.add("Check site")
    daily = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    record_path = root / "towns" / "gloucester-ma" / "data" / network.RUN_RECORD
    assert not daily["deployed"] and json.loads(record_path.read_text())["last_good_at"] is None
    failing.clear()
    clock["at"] = "2026-10-02T11:00:00+00:00"
    push = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None)
    # Recorded in a file of its own: run.json is the fetching run's alone (pipeline/town_data.py's writers).
    raw = json.loads(record_path.read_text())
    assert not raw["deployed"] and "published_at" not in raw and raw["finished_at"] == daily["finished_at"]
    published = json.loads((record_path.parent / network.PUBLISHED_RECORD).read_text())
    assert published["fetched_at"] == daily["finished_at"] and published["published_at"] == push["finished_at"]
    record = network.run_record(root, "gloucester-ma")
    assert record["deployed"] and record["ok"] and record["published_at"] == push["finished_at"]
    # Its last good update is the fetch the push put up, not the push.
    assert record["last_good_at"] == daily["finished_at"] and record["finished_at"] == daily["finished_at"]
    assert [s["name"] for s in record["steps"]] == ["Fetch new data", "Build site", "Check site", "Publish site",
                                                    "Check live site"]
    behind = {r["folder"]: r for r in network.behind(root, at=network.datetime.fromisoformat(push["finished_at"]))}
    # Published, so not behind; the town here has no meetings, which its record says and the alert names.
    assert behind["gloucester-ma"]["problems"] == [network.NO_MEETINGS]
    assert behind["gloucester-ma"]["last_good_at"] == daily["finished_at"]


def test_a_publish_is_past_once_the_town_fetches_again_and_its_last_good_update_is_kept(tmp_path, steps,
                                                                                         monkeypatch):
    _, failing = steps
    from datetime import datetime, timedelta, timezone
    from itertools import count
    minutes = count()
    start = datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(network, "now", lambda: (start + timedelta(minutes=next(minutes))).isoformat())
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir()
    failing.add("Check site")
    first = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    failing.clear()
    network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None)
    failing.add("Check site")
    daily = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    record = network.run_record(root, "gloucester-ma")
    # The new fetching run's own result: the publish before it doesn't stand in for its failed checks.
    assert not record["deployed"] and record["finished_at"] == daily["finished_at"] and "published_at" not in record
    # The fetch the push put up.
    assert record["last_good_at"] == first["finished_at"]
    assert (root / "towns" / "gloucester-ma" / "data" / network.PUBLISHED_RECORD).exists()


def test_a_town_republished_without_fetching_is_behind_from_its_last_good_fetch(tmp_path, steps, monkeypatch):
    """A town whose daily runs die before they record anything, while an engine's move republishes it each day: the
    same data put up again isn't an update, so it's behind BEHIND_HOURS after its last good fetch."""
    from datetime import datetime, timedelta, timezone
    start = datetime(2026, 12, 15, 9, 33, tzinfo=timezone.utc)
    clock = {"at": start}
    monkeypatch.setattr(network, "now", lambda: clock["at"].isoformat())
    monkeypatch.setattr(network, "no_meetings", lambda *a, **k: False)  # A town with meetings: listed only if behind.
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir()
    daily = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    for hours in (8, 20, 29):
        clock["at"] = start + timedelta(hours=hours)
        push = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None)
    record = network.run_record(root, "gloucester-ma")
    assert record["published_at"] == push["finished_at"] and record["last_good_at"] == daily["finished_at"]
    assert "gloucester-ma" not in {r["folder"] for r in network.behind(root, at=start + timedelta(hours=29))}
    at = start + timedelta(hours=network.BEHIND_HOURS, minutes=1)
    row = {r["folder"]: r for r in network.behind(root, at=at)}["gloucester-ma"]
    assert row["last_good_at"] == daily["finished_at"]


def test_a_publish_of_a_record_without_its_time_is_not_merged(tmp_path):
    """A run record with no finished_at (a hand-made or damaged run.json) can't be matched to a publish: the record
    stands as it is, and is read, rather than fail every town's listing."""
    record = {"deployed": False, "last_good_at": "2026-10-01T09:00:00+00:00", "steps": []}
    published = {"fetched_at": None, "published_at": "2026-10-02T09:00:00+00:00", "steps": []}
    assert network.with_published(record, published) is record


def test_a_publish_is_read_with_its_run_record(tmp_path):
    record = {"finished_at": "2026-10-02T09:00:00+00:00", "deployed": False, "ok": False, "stale": False,
              "steps": [{"name": "Fetch new data", "ok": True}, {"name": "Check site", "ok": False}],
              "corrections": ["one"]}
    published = {"fetched_at": "2026-10-02T09:00:00+00:00", "published_at": "2026-10-02T11:00:00+00:00",
                 "seconds": 60, "engine": "v2", "corrections": [],
                 "steps": [{"name": "Build site", "ok": True}, {"name": "Publish site", "ok": True}]}
    merged = network.with_published(record, published)
    assert merged["deployed"] and merged["ok"] and merged["last_good_at"] == "2026-10-02T09:00:00+00:00"
    assert merged["published_engine"] == "v2" and merged["published_seconds"] == 60 and merged["corrections"] == []
    assert [s["name"] for s in merged["steps"]] == ["Fetch new data", "Build site", "Publish site"]
    assert not record["deployed"]  # The record read isn't changed.
    # One that followed an earlier fetching run, none, or no record at all.
    assert network.with_published(record, published | {"fetched_at": "2026-10-01T09:00:00+00:00"}) == record
    assert network.with_published(record, None) == record and network.with_published({}, published) == {}
    # One the record's own later publish (a collect's, or an older engine's) has replaced.
    later = record | {"published_at": "2026-10-02T12:00:00+00:00", "deployed": True}
    assert network.with_published(later, published) == later
    # One that came after the record's own publish stands in for it.
    earlier = record | {"published_at": "2026-10-02T10:00:00+00:00", "deployed": True}
    assert network.with_published(earlier, published)["published_at"] == "2026-10-02T11:00:00+00:00"


def test_a_run_that_collects_summaries_records_its_publish_in_the_run_record(tmp_path, steps, monkeypatch):
    """A collect is the daily job's, which writes run.json, so its publish is recorded there (town_data's writers)."""
    from datetime import datetime, timedelta, timezone
    from itertools import count
    minutes = count()
    start = datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(network, "now", lambda: (start + timedelta(minutes=next(minutes))).isoformat())
    _, failing = steps
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    failing.add("Check site")
    daily = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    failing.clear()
    push = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None)
    (data / network.SUMMARY_BATCH).write_text("{}")
    collect = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None, collect=True)
    raw = json.loads((data / network.RUN_RECORD).read_text())
    assert raw["deployed"] and raw["published_at"] == collect["finished_at"] and raw["finished_at"] == daily["finished_at"]
    assert json.loads((data / network.PUBLISHED_RECORD).read_text())["published_at"] == push["finished_at"]
    # The push's publish is older than the collect's, so it doesn't stand in for it.
    assert network.run_record(root, "gloucester-ma")["published_at"] == collect["finished_at"]


def test_run_record_keeps_the_last_good_update_and_the_datas_size(tmp_path, steps):
    _, failing = steps
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    (data / "a.json").write_text("x" * 100)
    first = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    assert first["last_good_at"] == first["finished_at"]
    assert first["data_bytes"] == 100 and first["data_bytes_added"] == 0
    failing.add("Check site")
    second = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    assert not second["deployed"] and second["last_good_at"] == first["finished_at"]
    # The first run's record counts as data too; this run's steps (stand-ins) added nothing.
    assert second["data_bytes"] > 100 and second["data_bytes_added"] == 0


def write_record(root, name, **record):
    path = root / "towns" / name / "data" / network.RUN_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record))


def test_behind_lists_towns_without_a_good_update(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    at = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)
    write_record(root, "gloucester-ma", finished_at="2026-10-02T09:00:00+00:00", deployed=True, stale=False,
                 fetched=True, steps=[])
    write_record(root, "manchester-nh", finished_at="2026-10-02T10:00:00+00:00", deployed=False, stale=True,
                 fetched=True, last_good_at="2026-09-30T10:00:00+00:00",
                 steps=[{"name": "Check site", "ok": False}],
                 sources=[{"label": "Meetings", "stale": True}, {"label": "311 requests", "stale": False}])
    rows = network.behind(root, 30, at)
    assert [r["folder"] for r in rows] == ["manchester-nh", "salem-ma"]
    assert rows[0]["problems"] == ["Check site", "Meetings behind"]
    assert rows[1] == {"folder": "salem-ma", "last_good_at": None, "last_run_at": None, "problems": []}
    text = network.behind_text(rows, 30)
    assert "2 of the network's towns need attention" in text and "| salem-ma | never | never | no run since |" in text
    assert network.behind_text([], 30) == ""
    write_record(root, "gloucester-ma", finished_at="2026-10-02T09:00:00+00:00", deployed=True, stale=False,
                 fetched=True, steps=[], failing=["Average tax bill (Mass. DLS)"])
    assert network.behind(root, 30, at)[0]["problems"] == ["Average tax bill (Mass. DLS): checks failing"]


def test_the_alert_names_gemini_when_it_refuses_many_towns_public_videos_and_transcribes_none(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    at = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)
    good = dict(finished_at="2026-11-07T09:00:00+00:00", last_good_at="2026-11-07T09:00:00+00:00", steps=[])

    def gemini(name, refused, transcribed=0, when="2026-11-07T08:00:00+00:00"):
        write_record(root, name, **good, gemini={"at": when, "refused": refused, "transcribed": transcribed,
                                                 "last_transcribed_at": "2026-11-05T08:00:00+00:00"})

    gemini("gloucester-ma", 2)
    gemini("manchester-nh", 1)
    gemini("salem-ma", 0)
    rows = network.gemini_refusals(root, 30, at)
    assert rows == [{"folder": "Gemini (YouTube recordings)", "last_good_at": "2026-11-05T08:00:00+00:00",
                     "last_run_at": "2026-11-07T08:00:00+00:00",
                     "problems": ["refused 3 YouTube videos the Data API reads as public, in 2 towns, and transcribed "
                                  "none: its key may have lost permission"]}]
    assert network.behind(root, 30, at) == rows
    # Any video transcribed: the key works, and the ones refused aren't public to Gemini yet.
    gemini("salem-ma", 0, transcribed=1)
    assert network.gemini_refusals(root, 30, at) == []
    # One town's, however many: its videos, not the key.
    gemini("salem-ma", 0)
    gemini("manchester-nh", 0)
    gemini("gloucester-ma", 5)
    assert network.gemini_refusals(root, 30, at) == []
    # A run record older than the alert's hours isn't counted.
    gemini("manchester-nh", 4, when="2026-11-05T08:00:00+00:00")
    assert network.gemini_refusals(root, 30, at) == []


def test_a_towns_run_record_keeps_how_gemini_answered(tmp_path):
    data = tmp_path / "data"
    (data / "meetings").mkdir(parents=True)
    assert network.gemini_counts(data) is None
    (data / "meetings" / "recordings_status.json").write_text(json.dumps(
        {"updated_at": "2026-11-07T08:00:00-05:00", "refused": ["youtube-a", "youtube-b"],
         "transcribed": ["youtube-c", "telvue-1"]}))
    (data / "meetings" / "recordings.json").write_text(json.dumps({
        "youtube-c": {"platform": "youtube", "transcript": {"transcribed_at": "2026-11-07T08:00:00-05:00"}},
        "youtube-d": {"platform": "youtube", "transcript": {"transcribed_at": "2026-11-01T08:00:00-05:00"}},
        "telvue-1": {"platform": "telvue", "transcript": {"transcribed_at": "2026-11-07T09:00:00-05:00"}}}))
    assert network.gemini_counts(data) == {"at": "2026-11-07T08:00:00-05:00", "refused": 2, "transcribed": 1,
                                           "last_transcribed_at": "2026-11-07T08:00:00-05:00"}


def test_behind_lists_a_town_with_no_meetings_even_after_a_good_update(tmp_path):
    # A city's site that never answers: the meeting fetch is optional, so the run is good, but the
    # town has no meetings at all (Laconia, NH, on its first runs).
    from datetime import datetime, timezone
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma"))
    at = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)
    for name in ("gloucester-ma", "salem-ma"):
        write_record(root, name, finished_at="2026-10-02T09:00:00+00:00", deployed=True, stale=False,
                     fetched=True, steps=[{"name": "Fetch meetings", "ok": False}] if name == "salem-ma" else [])
    meetings = root / "towns" / "salem-ma" / "data" / "meetings"
    meetings.mkdir(parents=True, exist_ok=True)
    (meetings / "meetings.json").write_text('{"meetings": {}}')
    rows = network.behind(root, 30, at)
    assert [r["folder"] for r in rows] == ["salem-ma"]
    assert rows[0]["problems"] == ["no meetings: none has ever been fetched", "Fetch meetings"]
    (meetings / "meetings.json").write_text('{"meetings": {"m-1": {"date": "2026-10-01"}}}')
    assert network.behind(root, 30, at) == []


def test_the_alert_comments_only_on_causes_new_to_it_or_reaching_more_towns(tmp_path):
    """The issue is edited after each run, which sends no email; a comment names each cause that wasn't in it
    before, or that reaches more towns than it said, and nothing is said about one already listed."""
    root = make_root(tmp_path)
    write_record(root, "manchester-nh", finished_at="2026-10-02T10:00:00+00:00", deployed=False, stale=False,
                 fetched=True, last_good_at="2026-09-30T10:00:00+00:00", steps=[{"name": "Check site", "ok": False}])
    rows = network.behind(root)
    found = network.alert_causes(root, rows)
    before = alerts.what_broke_text(found) + "\n" + network.behind_text(rows, 30)
    assert alerts.listed_causes(before) == {"step:Check site|site_failed": 1, "no_run|no_run": 2}
    assert alerts.new_causes_text(found, before) == ""
    # The same text without the town that has no run: that cause is new.
    without = alerts.what_broke_text([c for c in found if c["key"] != "no_run|no_run"])
    # A town more for a cause it lists: worse.
    fewer = alerts.what_broke_text([{**c, "town_count": 1} if c["key"] == "no_run|no_run" else c for c in found])
    assert "worse: 2 towns, up from 1" in alerts.new_causes_text(found, fewer)
    comment = alerts.new_causes_text(found, without)
    assert comment.startswith("Newly needing attention:") and "**No run yet**" in comment and "Check site" not in comment
    # The command the workflow runs, with the issue's text saved to a file.
    saved = tmp_path / "issue.md"
    saved.write_text(without)
    out = subprocess.run([sys.executable, "-m", "pipeline.network", "behind", "--root", str(root), "--new-since", str(saved)],
                         capture_output=True, text=True, check=True).stdout
    assert out == comment
    # The issue itself: what broke, above the table of towns as before.
    body = subprocess.run([sys.executable, "-m", "pipeline.network", "behind", "--root", str(root)],
                          capture_output=True, text=True, check=True).stdout
    assert body.startswith("## What broke") and "| Town | Last good update | Last run | What went wrong |" in body
    assert body.index("## What broke") < body.index("| Town |")


def test_the_alerts_command_prints_every_cause_as_json(tmp_path):
    root = make_root(tmp_path)
    write_record(root, "manchester-nh", finished_at="2026-10-02T10:00:00+00:00", deployed=False, stale=False,
                 fetched=True, last_good_at="2026-09-30T10:00:00+00:00", steps=[{"name": "Check site", "ok": False}])
    out = json.loads(subprocess.run([sys.executable, "-m", "pipeline.network", "alerts", "--root", str(root), "--json"],
                                    capture_output=True, text=True, check=True).stdout)
    assert out["towns"] == 3
    keys = {c["key"]: c for c in out["causes"]}
    assert set(keys) == {"step:Check site|site_failed", "no_run|no_run"}
    assert keys["no_run|no_run"]["towns"] == ["gloucester-ma", "salem-ma"]
    assert all(isinstance(c["new"], bool) and isinstance(c["worse"], bool) for c in out["causes"])


def test_the_alerts_table_is_capped_and_counts_the_rest():
    rows = [{"folder": f"town-{n:03}", "last_good_at": None, "last_run_at": None, "problems": []} for n in range(120)]
    rows[0]["problems"] = [f"not shown: correction {n} " + "x" * 50 for n in range(20)]
    text = network.behind_text(rows, 30)
    assert len(text.splitlines()[4]) < network.ROW_TEXT + 80 and text.splitlines()[4].endswith("… |")
    assert text.count("\n| town-") == network.TABLE_ROWS
    assert "And 20 more" in text and "120 of the network's towns need attention" in text


def test_a_fetching_run_keeps_when_each_problem_was_first_found(tmp_path, steps, monkeypatch):
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir(parents=True)
    report = {"steps": [{"name": "Fetch meetings", "ok": False, "error": "answered with a browser check: "
                         "https://example.org/m", "browser_check": ["https://example.org/m"],
                         "error_kind": "browser_check", "error_status": 403}]}

    def fetch(name, cmd, env, cwd, timeout):
        if "pipeline.update" in cmd:
            Path(cmd[cmd.index("--report") + 1]).write_text(json.dumps(report))
        return {"name": name, "ok": True, "seconds": 0}

    monkeypatch.setattr(network, "step", fetch)
    record = root / "towns" / "gloucester-ma" / "data" / network.RUN_RECORD
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    first = json.loads(record.read_text())["problems_since"]
    # The platforms the last good fetch saw are kept while the site is refused.
    assert json.loads(record.read_text())["platforms"] == {}
    report["steps"][0]["platforms"] = {"www.d.org": "Finalsite"}
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    del report["steps"][0]["platforms"]
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert json.loads(record.read_text())["platforms"] == {"www.d.org": "Finalsite"}
    assert list(first) == ["step:Fetch meetings|browser_check"]
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert json.loads(record.read_text())["problems_since"] == first
    # Gone, it's dropped: if it comes back, it's new again.
    report["steps"] = []
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert json.loads(record.read_text())["problems_since"] == {}


def test_an_older_run_record_counts_as_a_good_update_when_it_was_one(tmp_path):
    record = {"finished_at": "2026-09-29T17:38:19+00:00", "deployed": True, "stale": False, "update": {}}
    assert network.last_good(record) == "2026-09-29T17:38:19+00:00"
    assert network.last_good({**record, "stale": True}) is None


def test_summary_budget_splits_whats_left_of_the_month(tmp_path):
    from datetime import date
    root = make_root(tmp_path)
    for name, cost in (("gloucester-ma", 6.97), ("manchester-nh", 4.5)):
        path = root / "towns" / name / "data" / network.SUMMARY_LEDGER
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"2026-08": {"cost": 30.0}, "2026-10": {"cost": cost, "failed_cost": 0.53}}))
    budget = network.summary_budget(root, 50.0, towns_in_run=2, today=date(2026, 10, 11))
    assert budget["spent"] == 12.53 and budget["left"] == 37.47
    # Each town's floor is half its even share of a day: 50 / 31 days / 3 towns / 2 = 0.2688. Kept back:
    # every town's for the 20 days after today, and today's for the town not in the run (16.40).
    assert budget["floor"] == 0.26 and budget["kept_for_floors"] == 16.4
    # (37.47 - 16.40) between the 2 towns in the run.
    assert budget["allowance"] == 10.53
    # (37.47 - 10 kept for new documents) over 21 days left and 3 towns in the network.
    assert budget["backlog_allowance"] == 0.43
    spent = network.summary_budget(root, 12.0, towns_in_run=1, today=date(2026, 10, 11))
    assert spent["left"] == 0 and spent["allowance"] == 0 and spent["backlog_allowance"] == 0


def write_ledger(root, name, month, cost):
    path = root / "towns" / name / "data" / network.SUMMARY_LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({month: {"cost": cost}}))


def test_one_town_cant_spend_the_other_towns_floors(tmp_path):
    """A town launching early in the month, alone in its run, gets what's left beyond every other town's
    floor for the rest of the month, not the whole month's budget."""
    from datetime import date
    towns = ("beverly-ma", "gloucester-ma", "lawrence-ma", "malden-ma", "manchester-nh", "wallingford-ct")
    root = make_root(tmp_path, towns)
    write_ledger(root, "beverly-ma", "2026-11", 5.0)
    budget = network.summary_budget(root, 50.0, towns_in_run=1, today=date(2026, 11, 2))
    # 50 / 30 days / 6 towns / 2 = 0.1389 a town a day; kept: 6 towns for the 28 days after today, and
    # today's for the 5 towns not in the run.
    floor = 0.5 * 50 / 30 / 6
    assert budget["kept_for_floors"] == round(floor * 6 * 28 + floor * 5, 2) == 24.03
    assert budget["allowance"] == 20.97
    # Spent to the floors, the town still gets its own floor for today; the others keep theirs.
    write_ledger(root, "beverly-ma", "2026-11", 26.0)
    tight = network.summary_budget(root, 50.0, towns_in_run=1, today=date(2026, 11, 2))
    assert tight["allowance"] == tight["floor"] == 0.13


def test_the_floors_dont_hold_back_more_than_is_left(tmp_path):
    from datetime import date
    root = make_root(tmp_path)
    write_ledger(root, "gloucester-ma", "2026-10", 49.0)
    # $1 left on the 30th, less than the floors: each town in the run gets its floor, never more than its
    # share of what's left.
    budget = network.summary_budget(root, 50.0, towns_in_run=3, today=date(2026, 10, 30))
    assert budget["allowance"] == budget["floor"] == 0.26
    budget = network.summary_budget(root, 50.0, towns_in_run=3, today=date(2026, 10, 31))
    # The last day keeps nothing back for later days: what's left, split among the run's towns.
    assert budget["kept_for_floors"] == 0 and budget["allowance"] == 0.33
    write_ledger(root, "gloucester-ma", "2026-10", 49.9)
    assert network.summary_budget(root, 50.0, towns_in_run=3, today=date(2026, 10, 30))["allowance"] == 0.03


def test_a_share_under_a_cent_isnt_lost(tmp_path):
    """The shares are made from the unrounded amounts: a backlog share worth less than a cent a town stays
    above 0, and the amounts shown are rounded down to the cent."""
    from datetime import date
    towns = tuple(f"town-{i:03}-ma" for i in range(200))
    root = make_root(tmp_path, towns)
    write_ledger(root, towns[0], "2026-10", 9.0)
    budget = network.summary_budget(root, 50.0, towns_in_run=200, today=date(2026, 10, 11))
    # (41 - 10 kept for new documents) over 21 days left and 200 towns: 0.0074 a town.
    backlog = (41.0 - 50.0 * network.NEW_DOCUMENTS_RESERVE) / 21 / 200
    assert budget["backlog_allowance"] == 0.0
    assert budget["backlog_share"] == round(backlog / 50.0, 10) > 0
    assert budget["allowance_share"] * 50.0 >= budget["allowance"]
    # Printed in fixed point, never as "7.4e-06", for the network's workflow to pass on.
    printed = network.printed_shares(budget)
    assert "e" not in printed["backlog_share"] and float(printed["backlog_share"]) == budget["backlog_share"]

def test_ledgers_checks_each_towns_cost_log_without_keys(tmp_path, steps, monkeypatch):
    calls, failing = steps
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a key")
    root = make_root(tmp_path)
    assert network.check_ledgers(root)
    assert [c["cmd"][1:] for c in calls] == [["-m", "pipeline.summarize", "ledger", "--check", "--town", town]
                                             for town in ("gloucester", "manchester", "salem")]
    assert calls[0]["cwd"] == root / "towns" / "gloucester-ma" and "ANTHROPIC_API_KEY" not in calls[0]["env"]
    failing.add("Check the cost log")
    assert not network.check_ledgers(root, ["salem-ma"])


def test_network_reads_the_ledger_summarize_writes():
    from pipeline import summarize
    assert network.SUMMARY_LEDGER == summarize.LEDGER


def test_a_daily_run_takes_the_towns_that_are_due(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    at = datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)
    write_record(root, "gloucester-ma", finished_at="2026-10-01T10:00:00+00:00")  # 23 hours ago: due
    write_record(root, "manchester-nh", finished_at="2026-10-02T08:00:00+00:00")  # an hour ago: not due
    # salem-ma has never run: due, and first.
    assert batches(network.plan(root, due_hours=18, at=at)) == [["salem-ma", "gloucester-ma"]]
    # A second start finds nothing more to do once they've run.
    write_record(root, "gloucester-ma", finished_at="2026-10-02T09:30:00+00:00")
    write_record(root, "salem-ma", finished_at="2026-10-02T09:40:00+00:00")
    assert network.plan(root, due_hours=18, at=datetime(2026, 10, 2, 10, 0, tzinfo=timezone.utc))["include"] == []
    # Named towns are only taken when due too.
    assert batches(network.plan(root, only=["manchester-nh", "salem-ma"], due_hours=18,
                                at=datetime(2026, 10, 3, 9, 0, tzinfo=timezone.utc))) == [["manchester-nh", "salem-ma"]]


def test_run_record_keeps_the_last_full_fetch_through_a_partial_one(tmp_path, steps, monkeypatch):
    # Each call a minute later, so the partial run finishes after the full one.
    from datetime import datetime, timedelta, timezone
    from itertools import count
    minutes = count()
    start = datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(network, "now", lambda: (start + timedelta(minutes=next(minutes))).isoformat())
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir()
    full = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    assert full["full_fetch_at"] == full["finished_at"]
    meetings = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None, sources="meetings")
    assert meetings["finished_at"] > full["finished_at"] and meetings["full_fetch_at"] == full["finished_at"]
    assert network.last_fetched(root, "gloucester-ma") == full["finished_at"]
    # So does a run of a step put off because its vendor was busy, which update is asked for by name.
    again = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None,
                             only_steps=("Fetch Open Meetings portal meetings",))
    assert again["full_fetch_at"] == full["finished_at"]
    fetched = [c["cmd"] for c in steps[0] if c["name"] == "Fetch new data"][-1]
    assert fetched[-2:] == ["--step", "Fetch Open Meetings portal meetings"]

    # A run that only rebuilds and publishes leaves it as it was.
    network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert network.last_fetched(root, "gloucester-ma") == full["finished_at"]


def test_a_partial_fetch_the_evening_before_doesnt_keep_a_town_from_the_morning(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    morning = datetime(2026, 11, 25, 9, 5, tzinfo=timezone.utc)
    # Fetched in full the morning before, then only its meetings at 7:46 pm Eastern: due.
    write_record(root, "gloucester-ma", finished_at="2026-11-25T00:46:20+00:00",
                 full_fetch_at="2026-11-24T09:10:00+00:00", update={"sources": "meetings"})
    # A record from before full_fetch_at, of a meetings run: due (when it was last fetched in full is unknown).
    write_record(root, "manchester-nh", finished_at="2026-11-25T01:46:12+00:00", update={"sources": "meetings"})
    # A record from before full_fetch_at, of a full run this morning: not due.
    write_record(root, "salem-ma", finished_at="2026-11-25T09:00:00+00:00", update={"sources": "all"})
    assert network.due(root, network.town_dirs(root), network.DUE_HOURS, morning) == ["manchester-nh", "gloucester-ma"]


def test_a_full_fetch_the_evening_before_is_due_by_the_last_morning_start(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    # Fetched in full at 9 pm Eastern (02:05 UTC): due again by the last start, 14:05 UTC.
    write_record(root, "gloucester-ma", finished_at="2026-11-25T02:05:00+00:00")
    assert network.due(root, ["gloucester-ma"], network.DUE_HOURS,
                       datetime(2026, 11, 25, 14, 5, tzinfo=timezone.utc)) == ["gloucester-ma"]
    # One fetched at the first start (09:05 UTC) isn't taken again by the last.
    write_record(root, "gloucester-ma", finished_at="2026-11-25T09:30:00+00:00", full_fetch_at="2026-11-25T09:30:00+00:00")
    assert network.due(root, ["gloucester-ma"], network.DUE_HOURS,
                       datetime(2026, 11, 25, 14, 5, tzinfo=timezone.utc)) == []


def test_run_record_counts_boards_and_coming_meetings_for_the_homepage(tmp_path):
    from datetime import date
    meetings = tmp_path / "meetings"
    meetings.mkdir()
    store = {
        "a": {"date": "2026-10-01", "body": "City Council"},
        "b": {"date": "2026-10-01", "body": "Planning Board"},
        "c": {"date": "2026-10-03", "body": "City Council", "status": "cancelled"},
        "d": {"date": "2026-10-05", "body": "Board of Health", "listed": False},
        "e": {"date": "2026-10-14", "body": "Licensing Board"},
        "f": {"date": "2026-10-15", "body": "City Council"},
        "g": {"date": "2026-09-30", "body": "Harbor Commission"},
    }
    (meetings / "meetings.json").write_text(json.dumps(store))
    counts = network.activity(tmp_path, today=date(2026, 10, 1))
    assert counts == {"boards": 5, "meetings_by_date": {"2026-10-01": 2, "2026-10-14": 1}}
    assert network.activity(tmp_path / "nothing") == {"boards": 0, "meetings_by_date": {}}


@pytest.fixture
def nine_pm_eastern(monkeypatch, tmp_path):
    """A network with one town in America/New_York, and a clock at 02:00 UTC on 2026-12-15: 9 PM on 2026-12-14
    there. The town has a meeting that evening, and one the evening before."""
    from datetime import date

    from pipeline import document_gaps, launch_check

    moment = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    class Today(date):
        @classmethod
        def today(cls):
            return moment.date()

    for module in (network, launch_check):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(document_gaps, "date", Today)
    root = make_root(tmp_path, towns=("gloucester-ma",))
    (root / "towns" / "gloucester-ma" / "config" / "gloucester.toml").write_text(
        '[town]\nname = "Gloucester"\n\n[site]\ntimezone = "America/New_York"\n')
    meetings = root / "towns" / "gloucester-ma" / "data" / "meetings"
    meetings.mkdir(parents=True)
    (meetings / "meetings.json").write_text(json.dumps({
        "a": {"date": "2026-12-14", "body": "City Council"},
        "b": {"date": "2026-12-13", "body": "Planning Board"},
    }))
    return root


def test_the_towns_day_is_its_own_not_utcs(nine_pm_eastern):
    from datetime import date
    assert network.town_today(nine_pm_eastern, "gloucester-ma") == date(2026, 12, 14)
    # A town whose config can't be read: no day, and the counts take UTC's.
    assert network.town_today(nine_pm_eastern, "nowhere-ma") is None


def test_an_evening_run_counts_that_evenings_meeting_as_coming(nine_pm_eastern, steps):
    """At 9 PM in the town it's already the next day in UTC: the run record's counts for the network homepage
    still list that evening's meeting."""
    network.run_town(nine_pm_eastern, "gloucester-ma", fetch=True, deploy=False, reports=None)
    record = json.loads((nine_pm_eastern / "towns" / "gloucester-ma" / "data" / network.RUN_RECORD).read_text())
    assert record["activity"]["meetings_by_date"] == {"2026-12-14": 1}


def test_an_evening_run_doesnt_count_that_evenings_meeting_as_held(nine_pm_eastern):
    """document_gaps counts meetings held before the town's today: at 9 PM there, not that evening's."""
    found = network.document_coverage(nine_pm_eastern, "gloucester-ma")
    assert found["held"] == 1


def test_run_record_counts_what_the_fact_check_holds_back(tmp_path):
    summaries = tmp_path / "summaries"
    (summaries / "es").mkdir(parents=True)

    def check(result, *problems, source="pdf"):
        return {"version": 2, "source": source, "result": result, "problems": list(problems)}

    records = {
        "ok": {"kind": "minutes", "headline": "Approved the budget.", "summary": "", "decisions": ["Approved it, 3-2."],
               "fact_check": check("ok", {"field": "decisions", "entry": 1, "kind": "tally", "what": "3-2"})},
        "failed": {"kind": "minutes", "headline": "Approved a grant.", "summary": "",
                   "decisions": ["Accepted $500.", "Accepted $900.", "Approved the minutes."],
                   "fact_check": check("failed", {"field": "decisions", "entry": 1, "kind": "number", "what": "500"},
                                       {"field": "decisions", "entry": 2, "kind": "number", "what": "900"})},
        "weak": {"kind": "agenda", "headline": "Kowalczyk's permit.", "summary": "", "items": [],
                 "fact_check": check("weak", {"field": "headline", "kind": "name", "what": "Kowalczyk"}, source="ai"),
                 # A PDF pdfplumber couldn't read (pipeline/summarize.py's with_failures()), read this week.
                 "read_failures": {"pdfplumber": "PSSyntaxError"}, "read_at": "2026-12-10T09:00:00-05:00",
                 # Text in a font with no map to characters on two pages (factcheck.pages()).
                 "read_decoded": {"unmapped font": 2}},
        # Not checked yet, and writing about what the model was given (factcheck.input_problems()).
        "not yet": {"kind": "agenda", "headline": "No agenda for this meeting appears in the document provided.",
                    "summary": "", "items": [], "read_at": "2026-12-12T09:00:00+00:00"},
        "not minutes": {"kind": "minutes", "is_minutes": False, "headline": "", "summary": "", "decisions": []},
    }
    for name, record in records.items():
        (summaries / f"{name}.json").write_text(json.dumps(record))
    # Translations are in their own folder, and aren't counted again.
    (summaries / "es" / "failed.json").write_text(json.dumps({"headline": "Aprobó una subvención."}))
    assert network.fact_checks(tmp_path, now=datetime(2026, 12, 13, tzinfo=timezone.utc)) == {
        "summaries": 4, "ok": 1, "failed": 1, "weak": 1, "unchecked": 0, "not_yet": 1,
        "held_back": 1, "entries_not_shown": 2, "vote_counts_left_out": 1, "read_failures": 1,
        "read": 2, "read_recently": 2, "read_failures_recently": 1, "read_decoded": 1, "about_input": 1}
    # A week later, none was read lately.
    later = network.fact_checks(tmp_path, now=datetime(2026, 12, 20, tzinfo=timezone.utc))
    assert (later["read_failures"], later["read_recently"], later["read_failures_recently"]) == (1, 0, 0)
    assert network.fact_checks(tmp_path / "nothing")["summaries"] == 0


def test_canaries_cover_every_kind_of_town_with_the_fewest(tmp_path):
    root = make_root(tmp_path, ("gloucester-ma", "salem-ma", "beverly-ma", "manchester-nh", "keene-nh"))
    configs = {
        "gloucester": '[town]\nstate = "Massachusetts"\n[meetings.civicplus]\nurl = "x"\n[permits]\nfile = "x"\n',
        "salem": '[town]\nstate = "Massachusetts"\n[meetings.civicplus]\nurl = "x"\n',
        "beverly": '[town]\nstate = "Massachusetts"\n[meetings.agenda_center]\nurl = "x"\n[meetings.aliases]\nA = "B"\n',
        "manchester": '[town]\nstate = "New Hampshire"\n[meetings.civicclerk]\nurl = "x"\n[seeclickfix]\nplace = 1\n',
        "keene": '[town]\nstate = "New Hampshire"\n[meetings.civicclerk]\nurl = "x"\n',
    }
    for name, text in configs.items():
        next((root / "towns").glob(f"{name}-*/config")).joinpath(f"{name}.toml").write_text(text)
    assert network.town_features(network.town_config(root, "beverly-ma")) == {
        "state:Massachusetts", "table:meetings", "meetings:agenda_center"}
    # Salem and Keene have nothing the others don't (aliases aren't a source).
    assert network.canaries(root) == ["beverly-ma", "gloucester-ma", "manchester-nh"]
    assert network.canaries(root, ["salem-ma", "keene-nh"]) == ["keene-nh", "salem-ma"]
    # A town whose daily runs on another runner (the daily worker's AWS) is a kind of town of its own.
    salem = root / "towns" / "salem-ma" / "config" / "salem.toml"
    salem.write_text(salem.read_text() + '[runs]\ndaily = "aws"\nmemory = 7168\n')
    assert network.town_features(network.town_config(root, "salem-ma")) == {
        "state:Massachusetts", "table:meetings", "meetings:civicplus", "table:runs", "runs:daily=aws"}
    assert network.canaries(root) == ["beverly-ma", "gloucester-ma", "manchester-nh", "salem-ma"]


def test_collecting_a_towns_batch_of_summaries_publishes_it_again(tmp_path, steps, monkeypatch):
    calls, _ = steps
    for k in network.FETCH_KEYS + network.PUBLISH_KEYS:
        monkeypatch.setenv(k, "x")
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    # No batch waiting: nothing to do.
    result = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None, collect=True)
    assert calls == [] and result["ok"] and not result["collected"]
    (data / network.SUMMARY_BATCH).write_text("{}")
    result = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None, collect=True)
    assert [c["name"] for c in calls] == ["Collect summaries", "Write digest subject", "Build site", "Check site",
                                          "Publish site", "Check live site"]
    collect = calls[0]
    assert collect["cmd"][2:] == ["pipeline.summarize", "--town", "gloucester"]
    assert collect["env"]["PUBLICK_SUMMARY_COLLECT"] == "1"
    assert {k for k in network.FETCH_KEYS + network.PUBLISH_KEYS if k in collect["env"]} == set(network.COLLECT_KEYS)
    # The summaries collected may change what the week's digest leads with: its subject is asked about again, with the
    # model's key and the cost log's, and not the summaries' budget.
    subject = calls[1]
    assert subject["cmd"][2:] == ["pipeline.digest_subject", "--town", "gloucester"]
    assert {k for k in network.FETCH_KEYS + network.PUBLISH_KEYS if k in subject["env"]} == \
        {"ANTHROPIC_API_KEY", *network.PRIVATE_KEYS}
    assert result["collected"] and result["deployed"]


def test_a_town_kept_in_the_bucket_alone_is_run_only_from_a_folder_a_pull_finished_in(tmp_path, steps, monkeypatch):
    from pipeline import town_data
    calls, _ = steps
    monkeypatch.delenv("PUBLICK_DRY_RUN", raising=False)
    monkeypatch.setattr(town_data, "dry_run", lambda: False)
    root = make_root(tmp_path, towns=("salem-ma",))
    (root / "towns" / "salem-ma" / "config" / "salem.toml").write_text('[town_data]\nmode = "store"\n')
    data = root / "towns" / "salem-ma" / "data"
    data.mkdir()
    (data / network.RUN_RECORD).write_text('{"finished_at": "an old copy"}')
    reports = tmp_path / "reports"
    # No pull: not run, never from the folder, for a fetch, a publish, or a collect, and nothing written in the
    # folder. The run needs no bucket or keys of its own: the job's sync pulls.
    monkeypatch.delenv("TOWN_DATA_BUCKET", raising=False)
    for kwargs in ({"fetch": True}, {"fetch": False}, {"fetch": False, "collect": True}):
        result = network.run_town(root, "salem-ma", deploy=True, reports=reports, **kwargs)
        assert calls == [] and not result["ok"] and not result["deployed"]
        assert result["steps"][0]["name"] == "Pull town data" and "no pull of it finished" in result["steps"][0]["error"]
        assert json.loads((reports / "salem-ma.json").read_text())["deployed"] is False
    assert (data / network.RUN_RECORD).read_text() == '{"finished_at": "an old copy"}'
    assert sorted(p.name for p in data.iterdir()) == [network.RUN_RECORD]
    # Once a pull finished there, it runs.
    town_data.write_mark(data, {"daily": '"e"'})
    assert network.run_town(root, "salem-ma", fetch=False, deploy=True, reports=None)["ok"]
    assert [c["name"] for c in calls][:1] == ["Build site"]
    # A dry run never uses the bucket, and runs from the folder, unless it publishes.
    calls.clear()
    monkeypatch.setattr(town_data, "dry_run", lambda: True)
    (data / town_data.MARK).unlink()
    assert network.run_town(root, "salem-ma", fetch=False, deploy=False, reports=None)["ok"] and calls
    calls.clear()
    assert not network.run_town(root, "salem-ma", fetch=False, deploy=True, reports=None)["ok"] and not calls
    # A config that can't be read is its steps' failure, as before, not the run's exception.
    (root / "towns" / "salem-ma" / "config" / "salem.toml").write_text("[town_data\n")
    network.run_town(root, "salem-ma", fetch=False, deploy=True, reports=reports)
    assert calls and json.loads((reports / "salem-ma.json").read_text())["steps"][0]["name"] != "Pull town data"


def test_the_batch_file_is_the_one_summarize_keeps():
    from pipeline import summarize
    assert network.SUMMARY_BATCH == summarize.BATCH_FILE


def test_collecting_only_a_ready_batch_leaves_a_running_one_and_the_site(tmp_path, steps):
    calls, _ = steps
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    (data / network.SUMMARY_BATCH).write_text("{}")
    # The stand-in step leaves the batch file: still running.
    result = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None, collect=True,
                              ready_only=True)
    assert [c["name"] for c in calls] == ["Collect summaries"]
    assert calls[0]["env"]["PUBLICK_SUMMARY_COLLECT"] == "ready"
    assert result["ok"] and not result["collected"] and not result["deployed"]


def test_a_ready_batch_followed_by_the_next_one_publishes_the_town_again(tmp_path, monkeypatch):
    """Collecting a batch that has ended may send the next (the reviews of the translations it saved): the
    batch file is then another batch's, and the town is built and published with what was collected."""
    calls = []

    def fake(name, cmd, env, cwd, timeout):
        calls.append(name)
        if name == "Collect summaries":
            (data / network.SUMMARY_BATCH).write_text(json.dumps({"id": "batch-2"}))
        return {"name": name, "ok": True, "error": None, "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    for k in network.FETCH_KEYS + network.PUBLISH_KEYS:
        monkeypatch.setenv(k, "x")
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    (data / network.SUMMARY_BATCH).write_text(json.dumps({"id": "batch-1"}))
    result = network.run_town(root, "gloucester-ma", fetch=False, deploy=True, reports=None, collect=True,
                              ready_only=True)
    assert calls == ["Collect summaries", "Write digest subject", "Build site", "Check site", "Publish site",
                     "Check live site"]
    assert result["collected"] and result["deployed"]



def write_status(data, count, listed=120, rows=None):
    (data / "meetings").mkdir(parents=True, exist_ok=True)
    rows = rows if rows is not None else [f"agendacenter-{i} (2026-11-09): City Council -> City Council Budget Committee"
                                          for i in range(min(count, 10))]
    (data / "meetings" / "status.json").write_text(json.dumps({"calendars": {
        "Agenda Center": {"updated_at": "2026-11-09T08:00:00-05:00", "listed": listed,
                          "filed_by_title": {"count": count, "rows": rows}},
        "city calendar": {"updated_at": "2026-11-09T08:00:00-05:00", "listed": 40}}}))


def test_the_run_record_keeps_the_listings_filed_by_their_title(tmp_path):
    data = tmp_path / "data"
    assert network.filed_by_title(data, {}) is None
    write_status(data, 2, rows=["agendacenter-1 (2026-11-09): City Council -> City Council Budget Committee"])
    first = network.filed_by_title(data, {})
    assert first == {"Agenda Center": {"count": 2, "listed": 120, "baseline": 2,
                                       "rows": ["agendacenter-1 (2026-11-09): City Council -> City Council Budget Committee"]}}
    # A jump keeps the count from before it as the baseline, run after run, until the count comes back down.
    write_status(data, 40)
    jumped = network.filed_by_title(data, {"filed_by_title": first})
    assert jumped["Agenda Center"]["baseline"] == 2
    write_status(data, 41)
    still = network.filed_by_title(data, {"filed_by_title": jumped})
    assert still["Agenda Center"]["baseline"] == 2
    write_status(data, 3)
    assert network.filed_by_title(data, {"filed_by_title": still})["Agenda Center"]["baseline"] == 3


def test_the_alert_names_a_jump_in_listings_filed_by_their_title_until_it_comes_down(tmp_path):
    """Every listing is counted again each run: 2 to 40 is a board's rows filed anew, 2 to 3 a new meeting."""
    from datetime import datetime, timezone
    root = make_root(tmp_path, towns=("gloucester-ma",))
    data = root / "towns" / "gloucester-ma" / "data"
    at = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)
    good = dict(finished_at="2026-11-09T09:00:00+00:00", last_good_at="2026-11-09T09:00:00+00:00", steps=[])
    record = {}

    def run(count, listed=120):
        write_status(data, count, listed)
        record["filed_by_title"] = network.filed_by_title(data, record)
        write_record(root, "gloucester-ma", **good, **record)
        return network.behind(root, 30, at)

    assert run(2) == []
    rows = run(40)
    assert [r["folder"] for r in rows] == ["gloucester-ma"]
    [problem] = rows[0]["problems"]
    assert problem.startswith("Agenda Center: 2 to 40 listings filed under a committee their title names, of 120 (")
    assert problem.count("agendacenter-") == network.FILED_BY_TITLE_LISTED
    # Named on the next run too, unfixed; not once the count is back.
    assert run(40) == rows
    assert run(2) == []
    assert run(3) == []
    # A few more in a short calendar is a share of it.
    record.clear()
    run(0, listed=20)
    assert run(3, listed=20) != []


def write_agenda(data, name, actions, taken=(), version=8, made="2026-11-20T09:00:00-05:00"):
    (data / "summaries").mkdir(parents=True, exist_ok=True)
    record = {"kind": "agenda", "prompt_version": version, "headline": "h", "summary": "s", "generated_at": made,
              "items": [f"Item {i}" for i in range(len(actions))], "item_actions": list(actions),
              "fact_check": {"result": "ok", "source": "text", "problems": [
                  {"field": "item_actions", "entry": i + 1, "kind": "action", "what": "x"} for i in taken]}}
    (data / "summaries" / f"{name}.json").write_text(json.dumps(record))


AT = network.datetime(2026, 11, 30, 12, 0, tzinfo=network.timezone.utc)


def test_the_run_record_counts_the_recent_agendas_item_actions(tmp_path):
    data = tmp_path / "data"
    assert network.agenda_actions(data, {}, "v1.0.0", AT) is None
    write_agenda(data, "a", ["vote", "vote", "referred", "information"], taken=[3])
    write_agenda(data, "b", ["vote"] * 5)
    write_agenda(data, "c", ["unstated", "unstated", "vote"])
    write_agenda(data, "old-prompt", ["vote", "referred"], version=6)
    # Summarized before the window: not counted, so a fix shows as new agendas come in.
    write_agenda(data, "old", ["vote", "vote", "vote", "vote"], taken=[0, 1, 2, 3], made="2026-10-01T09:00:00-04:00")
    counts = network.agenda_actions(data, {}, "v1.0.0", AT)
    assert {k: v for k, v in counts.items() if k not in ("shown", "mix", "baseline")} == {
        "agendas": 3, "given": 10, "taken_away": 1, "grouped": 1, "counted": 2, "one_action": 1}
    # Agenda a's: the item whose action was taken away (its last) is shown as unstated. b and c aren't grouped (one
    # action, and fewer than half stated).
    assert counts["shown"] == {"vote": 2, "hearing": 0, "continued": 0, "referred": 1, "information": 0, "unstated": 1}
    # Too few items for a baseline.
    assert counts["mix"]["shown"] == counts["shown"] and counts["baseline"] is None


def mix(vote, referred, information=10):
    return {"vote": vote, "hearing": 0, "continued": 0, "referred": referred, "information": information, "unstated": 0}


def write_made(data, name, model, made, vote, referred, information=0):
    """An agenda of vote + referred + information items, each shown under its action, made by `model` at `made`."""
    write_agenda(data, name, ["vote"] * vote + ["referred"] * referred + ["information"] * information, made=made)
    path = data / "summaries" / f"{name}.json"
    record = json.loads(path.read_text())
    record["model"] = model
    record["fact_check"].update(version=11, item_action_version=1)
    path.write_text(json.dumps(record))


def test_the_mix_is_compared_by_what_made_the_summaries(tmp_path):
    """The window holds the earlier way's summaries for a while after a change: the newest group is compared with the
    one before it once it has enough items, and the earlier one's mix is kept until then, and while they differ."""
    data = tmp_path / "data"
    write_made(data, "old", "model-a", "2026-11-10T09:00:00-05:00", 10, 40, 10)
    first = {"agenda_actions": network.agenda_actions(data, {}, "v1", AT)}
    a = "prompt 8 on model-a, check 11.1"
    assert first["agenda_actions"]["baseline"] == first["agenda_actions"]["mix"] == {
        "made_by": a, "shown": mix(10, 40)}
    # The new way's first summaries: too few items to compare, so the baseline waits and nothing is named.
    write_made(data, "new-1", "model-b", "2026-11-28T09:00:00-05:00", 10, 5)
    waiting = {"agenda_actions": network.agenda_actions(data, first, "v2", AT)}
    assert waiting["agenda_actions"]["mix"]["made_by"] == "prompt 8 on model-b, check 11.1"
    assert waiting["agenda_actions"]["baseline"]["made_by"] == a
    assert network.agenda_action_problems(waiting) == []
    # Enough of them, and moved: named, and still named on the next run.
    write_made(data, "new-2", "model-b", "2026-11-29T09:00:00-05:00", 20, 15, 10)
    moved = {"agenda_actions": network.agenda_actions(data, waiting, "v2", AT)}
    assert network.agenda_action_problems(moved) == [
        "agenda item actions: referred went from 67% to 33% of the items shown, from summaries made with "
        "prompt 8 on model-a, check 11.1 to prompt 8 on model-b, check 11.1",
        "agenda item actions: vote went from 17% to 50% of the items shown, from summaries made with "
        "prompt 8 on model-a, check 11.1 to prompt 8 on model-b, check 11.1"]
    again = {"agenda_actions": network.agenda_actions(data, moved, "v3", AT)}
    assert network.agenda_action_problems(again) == network.agenda_action_problems(moved)
    # A newer way back near the first: it becomes the baseline, and nothing is named.
    write_made(data, "fixed", "model-c", "2026-11-30T09:00:00-05:00", 11, 39, 10)
    fixed = {"agenda_actions": network.agenda_actions(data, again, "v4", AT)}
    assert fixed["agenda_actions"]["baseline"]["made_by"] == "prompt 8 on model-c, check 11.1"
    assert network.agenda_action_problems(fixed) == []
    # A quiet month: nothing in the window, and the baseline is kept, not emptied.
    later = network.datetime(2027, 2, 1, tzinfo=network.timezone.utc)
    quiet = network.agenda_actions(data, fixed, "v5", later)
    assert quiet["agendas"] == 0 and quiet["baseline"] == fixed["agenda_actions"]["baseline"]
    assert network.agenda_action_problems({"agenda_actions": quiet}) == []


def test_the_alert_names_a_town_whose_agenda_item_actions_go_wrong():
    def problems(**counts):
        base = {"agendas": 10, "given": 40, "taken_away": 2, "grouped": 8, "counted": 10, "one_action": 1,
                "shown": mix(30, 20), "mix": {"made_by": "b", "shown": mix(30, 20)},
                "baseline": {"made_by": "b", "shown": mix(30, 20)}}
        return network.agenda_action_problems({"engine": "v1.2.0", "agenda_actions": {**base, **counts}})

    assert problems() == []
    assert network.agenda_action_problems({"engine": "v1.2.0", "agenda_actions": None}) == []
    # Most given actions taken away; a few agendas' worth doesn't count.
    assert problems(taken_away=30) == ["agenda item actions: 30 of 40 given in the last 30 days taken away by the check"]
    assert problems(given=10, taken_away=10) == []
    # Nearly every item under one action, in most agendas.
    assert problems(one_action=9) == ["agenda item actions: 9 of 10 agendas in the last 30 days give nearly every item "
                                      "one action"]
    assert problems(counted=4, one_action=4) == []
    # A mix that moved within one group isn't named; nor one on too few items.
    assert problems(baseline={"made_by": "b", "shown": mix(10, 40)}) == []
    assert problems(baseline={"made_by": "a", "shown": mix(5, 20, 0)}) == []
    assert problems(baseline={"made_by": "a", "shown": mix(10, 40)}) != []


def test_a_count_that_fails_keeps_its_baseline_and_is_named(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone
    root = make_root(tmp_path, towns=("gloucester-ma",))
    data = root / "towns" / "gloucester-ma" / "data"
    write_status(data, 2)
    previous = {"filed_by_title": {"Agenda Center": {"count": 40, "listed": 120, "baseline": 2, "rows": []}}}

    def broken(data, previous, engine=None, at=None):
        raise ValueError("bad summary")

    monkeypatch.setattr(network, "agenda_actions", broken)
    result = {"engine": "v1.2.0"}
    network.count_watched(result, data, {**previous, "agenda_actions": {"kept": True}}, "gloucester-ma")
    assert result["agenda_actions"] == {"kept": True}
    assert result["count_errors"] == {"agenda_actions": "bad summary"}
    assert "gloucester-ma: agenda item actions not counted: bad summary" in capsys.readouterr().out
    good = dict(finished_at="2026-11-09T09:00:00+00:00", last_good_at="2026-11-09T09:00:00+00:00", steps=[])
    write_record(root, "gloucester-ma", **good, count_errors={"agenda_actions": "bad summary"})
    rows = network.behind(root, 30, datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc))
    assert rows[0]["problems"] == ["couldn't count agenda item actions: bad summary"]


def test_a_malformed_record_doesnt_stop_the_alert(tmp_path, capsys):
    from datetime import datetime, timezone
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma"))
    good = dict(finished_at="2026-11-09T09:00:00+00:00", last_good_at="2026-11-09T09:00:00+00:00", steps=[])
    write_record(root, "gloucester-ma", **good, agenda_actions={"given": 5}, filed_by_title={"Agenda Center": {}})
    write_record(root, "salem-ma", **good, count_errors={"filed_by_title": "status.json: bad JSON"})
    rows = network.behind(root, 30, datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc))
    assert [r["folder"] for r in rows] == ["salem-ma"]
    assert "gloucester-ma: its run record's counts couldn't be read" in capsys.readouterr().out


def test_a_run_records_the_counts_for_the_alert(tmp_path, steps):
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    write_status(data, 2)
    write_agenda(data, "a", ["vote", "vote", "referred", "information"], made=network.now())
    network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    write_status(data, 40)
    network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    record = json.loads((data / network.RUN_RECORD).read_text())
    assert record["filed_by_title"]["Agenda Center"]["baseline"] == 2
    assert record["agenda_actions"]["shown"]["vote"] == 2 and record["count_errors"] is None
    assert network.filed_by_title_jumps(record)


def test_an_agenda_count_that_fails_is_recorded_as_one(tmp_path, monkeypatch):
    """A count that raises leaves the run going, and says so in the record, so a new town's first fetches don't take
    it for an engine without the check."""
    from pipeline import launch_check
    root = make_root(tmp_path)

    def broken(data_dir, config, today=None):
        raise ValueError("[meetings] min_agenda_share is a share from 0 to 1")
    monkeypatch.setattr(launch_check, "town_record", broken)
    record = network.agenda_coverage(root, "gloucester-ma")
    assert record == {"checked": False, "ok": False, "error": "[meetings] min_agenda_share is a share from 0 to 1"}


def counting(bucket):
    """The stand-in private store, counting the objects read."""
    reads = []
    get = bucket.get_object
    bucket.get_object = lambda Bucket, Key: (reads.append(Key), get(Bucket, Key))[1]
    return reads


def store_ledger(bucket, root, name, month, cost):
    prefix = network.cost_log.town_prefix(network.town_config(root, name), network.slug(root, name))
    bucket.objects[f"costs/{prefix}/summary-costs.json"] = json.dumps({month: {"cost": cost}}).encode()
    return prefix


def network_total(bucket, month):
    return json.loads(bucket.objects[f"costs/_network/{month}.json"])


def test_the_budget_reads_one_total_not_every_ledger(tmp_path, monkeypatch):
    """The first month with a total fills it from each town's ledger, once; after that the budget is one read."""
    from datetime import date

    from fakes import FakePrivateBucket
    monkeypatch.setenv("PRIVATE_BUCKET", "private-test")
    root = make_root(tmp_path)
    bucket = FakePrivateBucket()
    prefixes = [store_ledger(bucket, root, name, "2026-10", cost)
                for name, cost in (("gloucester-ma", 6.97), ("manchester-nh", 4.5))]
    budget = network.summary_budget(root, 50.0, 1, today=date(2026, 10, 11), client=bucket)
    assert budget["spent"] == 11.47
    total = network_total(bucket, "2026-10")
    assert total["complete"] and total["towns"][prefixes[0]] == 6.97 and len(total["towns"]) == 3
    reads = counting(bucket)
    # A town's run writes its own cost; the budget then reads the total alone.
    network.cost_log.NetworkTotal(bucket, "private-test").record("2026-10", prefixes[1], 5.5)
    reads.clear()
    assert network.summary_budget(root, 50.0, 1, today=date(2026, 10, 12), client=bucket)["spent"] == 12.47
    assert reads == ["costs/_network/2026-10.json"]


def test_a_new_month_after_a_complete_one_reads_no_ledger(tmp_path, monkeypatch):
    from datetime import date

    from fakes import FakePrivateBucket
    monkeypatch.setenv("PRIVATE_BUCKET", "private-test")
    root = make_root(tmp_path)
    bucket = FakePrivateBucket()
    bucket.objects["costs/_network/2026-10.json"] = json.dumps({"towns": {}, "complete": True}).encode()
    reads = counting(bucket)
    budget = network.summary_budget(root, 50.0, 1, today=date(2026, 11, 1), client=bucket)
    assert budget["spent"] == 0 and network_total(bucket, "2026-11")["complete"]
    assert not [k for k in reads if k.endswith("summary-costs.json")]


def test_a_town_new_to_the_store_has_its_ledger_imported_into_the_total(tmp_path, monkeypatch):
    from datetime import date

    from fakes import FakePrivateBucket
    monkeypatch.setenv("PRIVATE_BUCKET", "private-test")
    root = make_root(tmp_path)
    bucket = FakePrivateBucket()
    bucket.objects["costs/_network/2026-10.json"] = json.dumps({"towns": {}, "complete": True}).encode()
    write_ledger(root, "salem-ma", "2026-10", 2.25)
    assert network.summary_budget(root, 50.0, 1, today=date(2026, 10, 3), client=bucket)["spent"] == 2.25
    assert any(k.endswith("summary-costs.json") for k in bucket.objects)


def test_a_write_another_run_beat_is_tried_again(tmp_path):
    """Two towns' runs writing the total at once: the one that lost reads it again, and both entries stay."""
    from fakes import FakePrivateBucket
    bucket = FakePrivateBucket()
    total = network.cost_log.NetworkTotal(bucket, "private-test", sleep=lambda s: None)
    total.record("2026-10", "a-ma", 1.0)
    bucket.before_put = lambda: network.cost_log.NetworkTotal(bucket, "private-test").record("2026-10", "b-ma", 2.0)
    total.record("2026-10", "a-ma", 3.0)
    assert network_total(bucket, "2026-10")["towns"] == {"a-ma": 3.0, "b-ma": 2.0}


def test_a_total_that_keeps_changing_gives_up_with_a_store_error():
    from fakes import FakePrivateBucket
    bucket = FakePrivateBucket()
    total = network.cost_log.NetworkTotal(bucket, "private-test", sleep=lambda s: None)
    total.record("2026-10", "a-ma", 1.0)
    real = bucket.put_object

    def always_beaten(**kwargs):
        bucket.objects[kwargs["Key"]] = bucket.objects[kwargs["Key"]] + b" "
        return real(**kwargs)

    bucket.put_object = always_beaten
    with pytest.raises(network.cost_log.StoreError):
        total.record("2026-10", "a-ma", 2.0)


def test_a_write_the_store_asks_to_slow_down_is_tried_again():
    from fakes import FakePrivateBucket
    bucket = FakePrivateBucket()
    real, refused = bucket.put_object, []

    def slow_down(**kwargs):
        if not refused:
            refused.append(1)
            raise FakePrivateBucket.Conflict(429)
        return real(**kwargs)

    bucket.put_object = slow_down
    network.cost_log.NetworkTotal(bucket, "private-test", sleep=lambda s: None).record("2026-10", "a-ma", 1.5)
    assert network_total(bucket, "2026-10")["towns"] == {"a-ma": 1.5}


def test_an_unreadable_total_falls_back_to_every_ledger(tmp_path, monkeypatch, capsys):
    from datetime import date

    from fakes import FakePrivateBucket
    monkeypatch.setenv("PRIVATE_BUCKET", "private-test")
    root = make_root(tmp_path)
    bucket = FakePrivateBucket()
    store_ledger(bucket, root, "gloucester-ma", "2026-10", 6.97)
    bucket.objects["costs/_network/2026-10.json"] = b"not json"
    assert network.summary_budget(root, 50.0, 1, today=date(2026, 10, 11), client=bucket)["spent"] == 6.97
    assert "read from each town's ledger" in capsys.readouterr().err


def test_a_budget_that_cant_write_the_total_still_counts_it(tmp_path, monkeypatch, capsys):
    from datetime import date

    from fakes import FakePrivateBucket
    monkeypatch.setenv("PRIVATE_BUCKET", "private-test")
    root = make_root(tmp_path)
    bucket = FakePrivateBucket()
    store_ledger(bucket, root, "gloucester-ma", "2026-10", 6.97)
    bucket.failing = None
    assert network.summary_budget(root, 50.0, 1, today=date(2026, 10, 11), client=bucket)["spent"] == 6.97
    assert "counted without writing it" in capsys.readouterr().err


def test_no_town_prefix_starts_with_an_underscore():
    with pytest.raises(ValueError):
        network.cost_log.town_prefix({"storage": {"prefix": "_network"}})


def test_the_alert_reads_whether_a_town_has_meetings_from_its_run_record(tmp_path):
    """The network workflow's home job checks out each town's run record alone, not its meetings: a town with
    none is found from the record's count of boards with meetings."""
    from datetime import datetime, timezone
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma"))
    at = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)
    for name, boards in (("gloucester-ma", 3), ("salem-ma", 0)):
        write_record(root, name, finished_at="2026-10-02T09:00:00+00:00", deployed=True, stale=False, fetched=True,
                     steps=[], activity={"boards": boards, "meetings_by_date": {}})
    rows = network.behind(root, 30, at)
    assert [(r["folder"], r["problems"]) for r in rows] == [("salem-ma", [network.NO_MEETINGS])]


class RecordsS3:
    """A bucket of run records, counting the reads."""

    def __init__(self, objects):
        self.objects, self.gets = objects, []

    def get_object(self, Bucket, Key, **kwargs):
        from botocore.exceptions import ClientError
        self.gets.append(Key)
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": '"e"'}


def test_a_town_kept_in_the_bucket_alone_has_its_run_record_read_from_there(tmp_path, monkeypatch, capsys):
    from pipeline import town_data
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma", "lynn-ma"))
    for name in ("salem-ma", "lynn-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    write_record(root, "gloucester-ma", finished_at="2026-10-02T09:00:00+00:00")
    write_record(root, "salem-ma", finished_at="an old copy in git")
    s3 = RecordsS3({"salem-ma/data/run.json": json.dumps({"finished_at": "2026-10-02T10:00:00+00:00"}).encode()})
    s3.objects["salem-ma/data/published.json"] = json.dumps(
        {"fetched_at": "2026-10-01T10:00:00+00:00", "published_at": "2026-10-01T12:00:00+00:00"}).encode()
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    assert network.run_record(root, "salem-ma") == {"finished_at": "2026-10-02T10:00:00+00:00"}
    assert network.run_record(root, "gloucester-ma") == {"finished_at": "2026-10-02T09:00:00+00:00"}
    assert network.run_record(root, "lynn-ma") == {}  # none yet
    assert network.last_fetched(root, "salem-ma") == "2026-10-02T10:00:00+00:00"
    # Read once a process, both at once, with a publish only for a town with a record (salem's is past).
    # Lynn has no record: its daily manifest is asked for too (none: its first fetches haven't run). And each town's
    # refused pull, if any (pipeline/town_data.py's REFUSED).
    assert sorted(s3.gets) == ["lynn-ma/data/run.json", "lynn-ma/manifests/daily.json", "lynn-ma/refused.json",
                               "salem-ma/data/published.json", "salem-ma/data/run.json", "salem-ma/refused.json"]
    network._STORED_RECORDS.clear()
    s3.objects["salem-ma/data/published.json"] = json.dumps(
        {"fetched_at": "2026-10-02T10:00:00+00:00", "published_at": "2026-10-02T12:00:00+00:00"}).encode()
    assert network.run_record(root, "salem-ma")["published_at"] == "2026-10-02T12:00:00+00:00"


def test_without_the_bucket_a_town_kept_there_is_read_from_its_folder_with_a_warning(tmp_path, monkeypatch, capsys):
    root = make_root(tmp_path, towns=("salem-ma",))
    (root / "towns" / "salem-ma" / "config" / "salem.toml").write_text('[town_data]\nmode = "store"\n')
    write_record(root, "salem-ma", finished_at="2026-10-02T09:00:00+00:00")
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.delenv("TOWN_DATA_BUCKET", raising=False)
    assert network.run_record(root, "salem-ma")["finished_at"] == "2026-10-02T09:00:00+00:00"
    assert "TOWN_DATA_BUCKET isn't set" in capsys.readouterr().err  # Not in a matrix or issue printed to stdout.


def test_get_stored_reads_the_files_of_every_town_kept_in_the_bucket_alone(tmp_path, monkeypatch, capsys):
    from pipeline import town_data
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma", "lynn-ma"))
    for name in ("salem-ma", "lynn-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    asked = []

    def get(store, data_dir, names):
        asked.append((data_dir.relative_to(root).as_posix(), names))
        if store.prefix == "lynn-ma":
            raise town_data.TownDataError("lynn-ma's daily manifest can't be read")
        print("::warning::a warning of town_data's")
        return {"got": names, "unlisted": [], "missing": ["meetings/recordings_status.json"]}
    monkeypatch.setattr(town_data, "get", get)
    monkeypatch.setattr(town_data, "make_client", lambda: object())
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    out = network.get_stored(root, ["words.txt"])
    # Only the towns kept in the bucket alone; one that can't be read is named, and the rest are read all the same.
    assert sorted(asked) == [("towns/lynn-ma/data", ["words.txt"]), ("towns/salem-ma/data", ["words.txt"])]
    assert out == {"towns": 2, "got": 1, "unlisted": {}, "missing": {"salem-ma": ["meetings/recordings_status.json"]},
                   "failed": ["lynn-ma"]}
    captured = capsys.readouterr()
    assert "a warning of town_data's" in captured.err and "lynn-ma" in captured.err and not captured.out
    # Without the bucket, every such town fails, and none is read.
    monkeypatch.delenv("TOWN_DATA_BUCKET")
    asked.clear()
    assert network.get_stored(root, ["words.txt"])["failed"] == ["lynn-ma", "salem-ma"] and not asked
    # No such town: nothing to do.
    assert network.get_stored(make_root(tmp_path / "other", towns=("gloucester-ma",)), ["words.txt"])["towns"] == 0


def test_a_town_kept_in_the_bucket_whose_record_can_t_be_read_isn_t_taken_as_due(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone

    from pipeline import town_data
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma", "lynn-ma"))
    for name in ("salem-ma", "lynn-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    at = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)
    write_record(root, "gloucester-ma", finished_at="2026-10-01T09:00:00+00:00")
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    # Salem's record can't be read (its folder has none, as a town kept in the bucket alone); Lynn has none yet.
    s3 = RecordsS3({"salem-ma/data/run.json": b"not json"})
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    # Lynn, with no record yet, hasn't had its first fetches: not run either.
    assert network.due(root, ["gloucester-ma", "salem-ma", "lynn-ma"], 20, at) == ["gloucester-ma"]
    err = capsys.readouterr().err
    assert "1 towns kept in the town data bucket alone aren't run" in err
    assert "1 towns kept in the town data bucket alone haven't had their first fetches" in err and "lynn-ma" in err
    # Without the bucket's keys, neither is.
    def unreachable():
        raise town_data.TownDataError("no keys")
    monkeypatch.setattr(town_data, "make_client", unreachable)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    assert network.due(root, ["gloucester-ma", "salem-ma", "lynn-ma"], 20, at) == ["gloucester-ma"]
    # Read, it's due as any town.
    s3.objects["salem-ma/data/run.json"] = json.dumps({"finished_at": "2026-09-30T09:00:00+00:00"}).encode()
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    assert network.due(root, ["gloucester-ma", "salem-ma", "lynn-ma"], 20, at) == ["salem-ma", "gloucester-ma"]
    # The plan lists the towns it couldn't tell about, for the workflow to raise.
    s3.objects["salem-ma/data/run.json"] = b"not json"
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr("sys.argv", ["network", "plan", "--root", str(root), "--due-hours", "20",
                                     "--unread", str(tmp_path / "unread.txt")])
    assert network.main() == 0
    assert (tmp_path / "unread.txt").read_text() == "salem-ma\n"
    s3.objects["salem-ma/data/run.json"] = json.dumps({"finished_at": "2026-09-30T09:00:00+00:00"}).encode()
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    assert network.main() == 0
    assert (tmp_path / "unread.txt").read_text() == ""


def test_a_bad_publish_record_or_a_record_of_another_shape_is_its_own_town_s(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone

    from pipeline import town_data
    root = make_root(tmp_path, towns=("salem-ma", "lynn-ma", "peabody-ma", "beverly-ma", "danvers-ma"))
    for name in ("salem-ma", "lynn-ma", "peabody-ma", "beverly-ma", "danvers-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    at = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    fetched = json.dumps({"finished_at": "2026-09-30T09:00:00+00:00"}).encode()
    s3 = RecordsS3({"salem-ma/data/run.json": fetched, "salem-ma/data/published.json": b"not json",
                    "lynn-ma/data/run.json": fetched, "lynn-ma/data/published.json": b"[]",
                    "peabody-ma/data/run.json": b'"a string"',
                    # A publish of this run's that lacks what with_published() reads.
                    "beverly-ma/data/run.json": fetched,
                    "beverly-ma/data/published.json": json.dumps({"fetched_at": "2026-09-30T09:00:00+00:00"}).encode(),
                    # A record whose time isn't one.
                    "danvers-ma/data/run.json": json.dumps({"finished_at": "yesterday"}).encode()})
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    # A publish record that can't be read leaves the fetching run's, which says when the town is due.
    towns = ["salem-ma", "lynn-ma", "peabody-ma", "beverly-ma", "danvers-ma"]
    assert network.due(root, towns, 20, at) == ["salem-ma", "lynn-ma", "beverly-ma"]
    assert network.run_record(root, "salem-ma") == {"finished_at": "2026-09-30T09:00:00+00:00"}
    assert network.run_record(root, "beverly-ma") == {"finished_at": "2026-09-30T09:00:00+00:00"}
    err = capsys.readouterr().err
    assert "3 towns' later publishes couldn't be read" in err
    # A run record that isn't one, or whose time isn't one, is that town's alone, not every reader's.
    assert network.unread_records(root) == {"peabody-ma", "danvers-ma"}
    # The daily alert says why.
    rows = {r["folder"]: r for r in network.behind(root, at=at)}
    assert rows["danvers-ma"]["problems"] == [network.UNREAD_RECORD]
    causes = network.alert_causes(root, list(rows.values()), at)
    unread_cause = [c for c in causes if "danvers-ma" in json.dumps(c)]
    assert unread_cause and "town data bucket" in json.dumps(unread_cause).lower()
    # The plan lists only the towns it left out: none for a run naming its towns, which runs them.
    monkeypatch.setattr("sys.argv", ["network", "plan", "--root", str(root), "--towns", "peabody-ma",
                                     "--unread", str(tmp_path / "unread.txt")])
    assert network.main() == 0
    assert (tmp_path / "unread.txt").read_text() == ""


def test_a_town_s_bad_config_or_an_unreadable_bucket_never_stops_the_readers(tmp_path, monkeypatch, capsys):
    from pipeline import town_data
    root = make_root(tmp_path, towns=("gloucester-ma", "salem-ma", "lynn-ma"))
    (root / "towns" / "gloucester-ma" / "config" / "gloucester.toml").write_text("[sumaries]\n")
    for name in ("salem-ma", "lynn-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
        write_record(root, name, finished_at=f"{name} in git")
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    # One record the bucket can't give: that town's folder is read.
    s3 = RecordsS3({"salem-ma/data/run.json": b"not json"})
    s3.objects["lynn-ma/data/run.json"] = json.dumps({"finished_at": "2026-10-02T10:00:00+00:00"}).encode()
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    assert network.run_record(root, "salem-ma") == {"finished_at": "salem-ma in git"}
    assert network.run_record(root, "lynn-ma") == {"finished_at": "2026-10-02T10:00:00+00:00"}
    assert "1 of 2 towns' run records couldn't be read" in capsys.readouterr().err
    network.plan(root)  # The bad config is its own job's failure, not every reader's.
    # The bucket out of reach: every such town's folder.
    def unreachable():
        raise town_data.TownDataError("no keys")
    monkeypatch.setattr(town_data, "make_client", unreachable)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    assert network.run_record(root, "lynn-ma") == {"finished_at": "lynn-ma in git"}
    assert "can't be reached" in capsys.readouterr().err


def test_check_workers_are_one_a_core_as_far_as_memory_holds(monkeypatch):
    monkeypatch.setattr(network.os, "sched_getaffinity", lambda pid: {0, 1, 2, 3}, raising=False)
    monkeypatch.setattr(network, "memory_limit_mib", lambda: 16_000)
    assert network.check_workers({}) == "4"
    # A Batch job's cores, as its job definition sets them.
    assert network.check_workers({"PYTEST_XDIST_AUTO_NUM_WORKERS": "2"}) == "2"
    assert network.check_workers({"PYTEST_XDIST_AUTO_NUM_WORKERS": "two"}) == "4"
    # Fewer workers than cores where the memory holds fewer, and never none.
    monkeypatch.setattr(network, "memory_limit_mib", lambda: network.CHECK_BASE_MIB + network.CHECK_WORKER_MIB * 2 + 100)
    assert network.check_workers({}) == "2"
    # A Batch job's 3,584 MiB holds its two cores' workers, as 2,000 MiB holds only one.
    monkeypatch.setattr(network, "memory_limit_mib", lambda: 3584)
    assert network.check_workers({"PYTEST_XDIST_AUTO_NUM_WORKERS": "2"}) == "2"
    monkeypatch.setattr(network, "memory_limit_mib", lambda: 2000)
    assert network.check_workers({"PYTEST_XDIST_AUTO_NUM_WORKERS": "2"}) == "1"
    monkeypatch.setattr(network, "memory_limit_mib", lambda: 500)
    assert network.check_workers({}) == "1"
    monkeypatch.setattr(network, "memory_limit_mib", lambda: None)
    assert network.check_workers({}) == "4"


def test_memory_limit_is_the_control_groups_or_the_machines(monkeypatch, tmp_path):
    limits = {"/sys/fs/cgroup/memory.max": "3758096384\n", "/sys/fs/cgroup/memory/memory.limit_in_bytes": None}
    real = network.Path

    def fake(path, *rest):
        if str(path) in limits:
            target = tmp_path / str(path).strip("/").replace("/", "_")
            if limits[str(path)] is None:
                return target  # missing: reading it fails
            target.write_text(limits[str(path)])
            return target
        return real(path, *rest)

    monkeypatch.setattr(network, "Path", fake)
    monkeypatch.setattr(network.os, "sysconf", lambda name: {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": 4 * 2**30 // 4096}[name])
    assert network.memory_limit_mib() == 3584
    limits["/sys/fs/cgroup/memory.max"] = "max\n"  # no limit of its own: the machine's
    assert network.memory_limit_mib() == 4096


def meetings_of(root, name, meetings):
    data = root / "towns" / name / "data" / "meetings"
    data.mkdir(parents=True, exist_ok=True)
    (data / "meetings.json").write_text(json.dumps(meetings))


def test_launched_reads_the_record_and_takes_an_older_engine_s_record_as_launched():
    assert not network.launched({})
    assert not network.launched({"finished_at": "2026-12-01T09:00:00+00:00", "launched_at": None})
    assert network.launched({"finished_at": "2026-12-01T09:00:00+00:00", "launched_at": "2026-11-01T09:00:00+00:00"})
    # A record written before launched_at: the town was up.
    assert network.launched({"finished_at": "2026-12-01T09:00:00+00:00"})


@pytest.mark.launch_gate
def test_a_town_not_launched_is_published_only_once_its_data_passes_the_launch_check(tmp_path, steps, monkeypatch):
    calls, _ = steps
    root = make_root(tmp_path, towns=("brockton-ma",))
    # No meetings yet (a new town's pull request merged, before its first fetch): built and checked, not published.
    result = network.run_town(root, "brockton-ma", fetch=False, deploy=True, reports=None)
    assert "Publish site" not in [c["name"] for c in calls]
    assert not result["deployed"] and result["launched_at"] is None
    assert result["held_back"] == "not launched: its listings have no meetings yet"
    # Meetings, but the launch check fails: still not published, and the record says why.
    meetings_of(root, "brockton-ma", {"m1": {"body": "City Council", "date": "2026-12-01", "time": "", "title": "City Council"}})
    check = {"checked": True, "ok": False, "problems": ["City Council: no agendas"], "held": 9, "with_agenda": 0}
    monkeypatch.setattr(network, "agenda_coverage", lambda root, name: check)
    calls.clear()
    result = network.run_town(root, "brockton-ma", fetch=True, deploy=True, reports=None)
    assert "Publish site" not in [c["name"] for c in calls]
    assert result["held_back"] == "not launched: its launch check failed: City Council: no agendas"
    record = json.loads((root / "towns" / "brockton-ma" / "data" / "run.json").read_text())
    assert record["launched_at"] is None and not network.launched(record)
    # Too few held to tell, and none with an agenda: held. One with an agenda: published, and launched from then on.
    check.update(checked=False, ok=True, problems=[], held=2, with_agenda=0, why="2 meetings held: too few to tell")
    calls.clear()
    assert network.run_town(root, "brockton-ma", fetch=True, deploy=True, reports=None)["held_back"].startswith(
        "not launched: no meeting held has an agenda yet")
    check.update(with_agenda=1)
    calls.clear()
    result = network.run_town(root, "brockton-ma", fetch=True, deploy=True, reports=None)
    assert "Publish site" in [c["name"] for c in calls] and result["deployed"]
    assert result["launched_at"] == result["finished_at"] and "held_back" not in result
    first = result["launched_at"]
    # Launched, it publishes whatever its check says, and keeps when it was launched.
    check.update(checked=True, ok=False, problems=["x"])
    calls.clear()
    result = network.run_town(root, "brockton-ma", fetch=True, deploy=True, reports=None)
    assert "Publish site" in [c["name"] for c in calls] and result["launched_at"] == first


@pytest.mark.launch_gate
def test_a_town_launched_before_the_gate_keeps_publishing(tmp_path, steps):
    calls, _ = steps
    root = make_root(tmp_path, towns=("salem-ma",))
    data = root / "towns" / "salem-ma" / "data"
    data.mkdir(parents=True)
    (data / "run.json").write_text(json.dumps({"finished_at": "2026-12-01T09:00:00+00:00", "deployed": True}))
    result = network.run_town(root, "salem-ma", fetch=True, deploy=True, reports=None)
    assert "Publish site" in [c["name"] for c in calls]
    assert result["launched_at"] == "2026-12-01T09:00:00+00:00"


@pytest.mark.launch_gate
def test_a_publish_without_a_fetch_records_the_launch_for_the_record_s_readers(tmp_path, steps, monkeypatch):
    root = make_root(tmp_path, towns=("brockton-ma",))
    data = root / "towns" / "brockton-ma" / "data"
    meetings_of(root, "brockton-ma", {"m1": {"body": "City Council", "date": "2026-12-01", "time": "", "title": "City Council"}})
    (data / "run.json").write_text(json.dumps({"finished_at": "2026-12-01T09:00:00+00:00", "launched_at": None,
                                               "deployed": False, "steps": []}))
    monkeypatch.setattr(network, "agenda_coverage", lambda root, name: {"checked": True, "ok": True, "problems": []})
    result = network.run_town(root, "brockton-ma", fetch=False, deploy=True, reports=None)
    assert result["deployed"]
    record = network.folder_record(data)
    assert record["launched_at"] == result["finished_at"] and network.launched(record)


@pytest.mark.launch_gate
def test_the_daily_alert_says_why_a_town_isn_t_launched_and_where_its_first_fetches_stand(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from pipeline import town_data
    root = make_root(tmp_path, towns=("gloucester-ma", "lynn-ma", "salem-ma", "brockton-ma"))
    for name in ("lynn-ma", "salem-ma", "brockton-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    at = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    # Gloucester, in git, ran and was held back: the reason is listed.
    write_record(root, "gloucester-ma", finished_at="2026-12-14T09:00:00+00:00", launched_at=None,
                 held_back="not launched: its listings have no meetings yet")
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    s3 = RecordsS3({
        # Lynn's first fetches stopped; Salem's went quiet two days ago; Brockton's last run ended an hour ago.
        "lynn-ma/first-fetches.json": json.dumps({"state": "stopped", "why": "run 2 couldn't fetch meetings from: x"}).encode(),
        "salem-ma/first-fetches.json": json.dumps({"state": "going", "at": "2026-12-12T09:00:00+00:00",
                                                   "why": "run 1 done, 40 waiting: run 2 sent"}).encode(),
        "brockton-ma/first-fetches.json": json.dumps({"state": "going", "at": "2026-12-14T11:00:00+00:00",
                                                      "why": "run 3 done"}).encode(),
    })
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    rows = {r["folder"]: r["problems"] for r in network.behind(root, 20, at)}
    assert rows["gloucester-ma"][0] == "not launched: its listings have no meetings yet"
    assert rows["lynn-ma"] == ["first fetches stopped: run 2 couldn't fetch meetings from: x"]
    assert rows["salem-ma"][0].startswith("first fetches stuck: going, last run ended 2026-12-12T09:00:00+00:00")
    # Brockton's first fetches are going: nothing to do yet, so it isn't listed.
    assert "brockton-ma" not in rows
    # Each its own cause.
    keys = {c["key"] for c in network.alert_causes(root, network.behind(root, 20, at), at)}
    assert {"not_launched|not_launched", "first_fetches_stopped|first_fetches_stopped",
            "first_fetches_stuck|first_fetches_stuck"} <= keys
    # A stuck town's cause is dated from when its state was written, not its last run.
    causes = {c["key"]: c for c in network.alert_causes(root, network.behind(root, 20, at), at)}
    assert causes["first_fetches_stuck|first_fetches_stuck"]["since"].startswith("2026-12-12T09:00:00")
    # A time with no zone is UTC: 08:00 on the 13th is stuck (over 24 hours before 12:00 UTC on the 14th) as UTC,
    # but wouldn't be as New York's local time (13:00 UTC).
    import os
    import time
    tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    try:
        s3.objects["salem-ma/first-fetches.json"] = json.dumps({"state": "going", "at": "2026-12-13T08:00:00",
                                                                "why": "run 1 done"}).encode()
        rows = {r["folder"]: r["problems"] for r in network.behind(root, 20, at)}
        assert rows["salem-ma"][0].startswith("first fetches stuck")
    finally:
        if tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = tz
        time.tzset()
    # Brockton, going but its runs failing: listed, not launched, with its failed step.
    write_record(root, "brockton-ma", finished_at="2026-12-14T11:00:00+00:00", launched_at=None,
                 steps=[{"name": "Build site", "ok": False}])
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    s3.objects["brockton-ma/data/run.json"] = (root / "towns" / "brockton-ma" / "data" / "run.json").read_bytes()
    rows = {r["folder"]: r["problems"] for r in network.behind(root, 20, at)}
    assert rows["brockton-ma"] == ["not launched", "Build site"]
    # Lynn with no state yet (merged, not started), and Salem's unreadable: each its own cause.
    del s3.objects["lynn-ma/first-fetches.json"]
    s3.objects["salem-ma/first-fetches.json"] = b"not json"
    rows = {r["folder"]: r["problems"] for r in network.behind(root, 20, at)}
    assert rows["lynn-ma"] == ["first fetches: not started"]
    assert rows["salem-ma"][0].startswith("first fetches: their state couldn't be read")
    keys = {c["key"] for c in network.alert_causes(root, network.behind(root, 20, at), at)}
    assert {"first_fetches_not_started|first_fetches_not_started", "first_fetches_unread|first_fetches_unread"} <= keys
    # A state this doesn't know is "not launched", named.
    s3.objects["salem-ma/first-fetches.json"] = json.dumps({"state": "paused", "at": "2026-12-14T11:00:00+00:00"}).encode()
    rows = {r["folder"]: r["problems"] for r in network.behind(root, 20, at)}
    assert rows["salem-ma"] == ["not launched: first fetches 'paused'"]


@pytest.mark.launch_gate
def test_a_town_published_is_launched_even_if_visitors_check_failed(tmp_path, steps, monkeypatch):
    _, failing = steps
    root = make_root(tmp_path, towns=("brockton-ma",))
    meetings_of(root, "brockton-ma", {"m1": {"body": "City Council", "date": "2026-12-01", "time": "", "title": "City Council"}})
    monkeypatch.setattr(network, "agenda_coverage", lambda root, name: {"checked": True, "ok": True, "problems": []})
    failing.add("Check live site")
    result = network.run_town(root, "brockton-ma", fetch=True, deploy=True, reports=None)
    assert not result["deployed"] and result["launched_at"] == result["finished_at"]
    assert network.launched(json.loads((root / "towns" / "brockton-ma" / "data" / "run.json").read_text()))


@pytest.mark.launch_gate
def test_a_town_that_collects_no_documents_is_published_once_it_has_meetings(tmp_path, steps):
    calls, _ = steps
    root = make_root(tmp_path, towns=("brockton-ma",))
    (root / "towns" / "brockton-ma" / "config" / "brockton.toml").write_text("[meetings]\ndocuments = false\n")
    assert network.launch_held(root, "brockton-ma") == "its listings have no meetings yet"
    meetings_of(root, "brockton-ma", {"m1": {"body": "City Council", "date": "2026-12-01", "time": "", "title": "City Council"}})
    assert network.launch_held(root, "brockton-ma") is None
    # An older listing's shape, empty, has none.
    meetings_of(root, "brockton-ma", {"meetings": []})
    assert network.launch_held(root, "brockton-ma") == "its listings have no meetings yet"


def test_a_bucket_town_whose_record_was_lost_is_unread_not_unstarted(tmp_path, monkeypatch, capsys):
    from datetime import datetime, timezone

    from pipeline import town_data
    root = make_root(tmp_path, towns=("salem-ma", "lynn-ma"))
    for name in ("salem-ma", "lynn-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    # Salem's daily manifest lists its record, which is gone; Lynn has none: its first fetches haven't run (a manifest
    # without run.json, a first run stopped short, is the same).
    s3 = RecordsS3({"salem-ma/manifests/daily.json": json.dumps({"files": {"run.json": {"sha256": "x"}}}).encode(),
                    "lynn-ma/manifests/daily.json": json.dumps({"files": {"meetings/meetings.json": {"sha256": "y"}}}).encode()})
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    assert network.unread_records(root) == {"salem-ma"}
    assert network.due(root, ["salem-ma", "lynn-ma"], 20, datetime(2026, 12, 14, tzinfo=timezone.utc)) == []
    err = capsys.readouterr().err
    assert "aren't run: their run records couldn't be read" in err and "salem-ma" in err
    assert "haven't had their first fetches" in err and "lynn-ma" in err


def write_library_status(data, unread, files=200, **status):
    (data / "meetings").mkdir(parents=True, exist_ok=True)
    names = [f"City Council: 2026{i:013d} (no date)" for i in range(unread)]
    (data / "meetings" / "civiclive_status.json").write_text(json.dumps({
        "updated_at": "2026-11-09T08:00:00-05:00", "files_listed": files, "unread": names, "new_unread": names[-2:],
        **status}))


def test_a_document_librarys_names_not_read_boards_failing_and_new_folders_are_named(tmp_path):
    from datetime import datetime, timezone
    data = tmp_path / "data"
    assert network.library_names(data, {}) is None
    at = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)
    write_library_status(data, 10, boards={"city_council": {"name": "City Council", "other_folders": ["Rules Committee"]}})
    first = {"library_names": network.library_names(data, {}, at=at)}
    # A town's first count: its unread files are the baseline, and its folders with no year seen long before.
    assert network.library_problems(first) == []
    write_library_status(data, 40, no_library=["Board of Health"],
                         failing={"planning_board": {"name": "Planning Board", "since": "2026-11-06T08:00:00-05:00"}},
                         boards={"city_council": {"name": "City Council",
                                                  "other_folders": ["Rules Committee", "Budget Committee"]}})
    later = {"library_names": network.library_names(data, first, at=at)}
    assert network.library_problems(later) == [
        "document libraries: 10 to 40 files whose names aren't read, of 200 (City Council: 20260000000000038 (no date); "
        "City Council: 20260000000000039 (no date))",
        "document libraries: no library on the page of Board of Health",
        "document libraries: Planning Board's library not read since 2026-11-06",
        "document libraries: folders with no year, not read: City Council: Budget Committee"]
    # The baseline is kept while the count stays a jump above it, so the town is named until it's fixed.
    assert network.library_names(data, later, at=at)["civiclive_status.json"]["baseline"] == 10
    # A folder first seen a week ago is no longer named.
    week = network.library_names(data, later, at=datetime(2026, 11, 17, 13, 0, tzinfo=timezone.utc))
    assert not any("folders with no year" in p for p in network.library_problems({"library_names": week}))


def test_a_document_librarys_problems_are_a_check_for_a_persons_eye():
    from pipeline import alerts
    found = alerts.town_problems({}, {}, ["document libraries: no library on the page of Board of Health"])
    assert [(p["kind"], p["severity"]) for p in found] == [("library_names", alerts.REVIEW)]


def test_a_document_librarys_boards_gone_and_other_minutes_are_named_once(tmp_path):
    from datetime import datetime, timezone
    data = tmp_path / "data"
    at = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)
    write_library_status(data, 0, new_vanished=["Planning Board"], cut_short="4 of the 6 boards known before ...",
                         new_minutes_not_replaced=["City Council 2026-04-14: Minutes final (minutes saved from 'A')"])
    problems = network.library_problems({"library_names": network.library_names(data, {}, at=at)})
    assert problems == ["document libraries: 4 of the 6 boards known before ...",
                        "document libraries: gone from the list, or their library from their page: Planning Board",
                        "document libraries: other minutes for a meeting with minutes saved, not taken: "
                        "City Council 2026-04-14: Minutes final (minutes saved from 'A')"]
    # The next run's status names none of them anew: the alert doesn't either.
    write_library_status(data, 0, vanished=["Planning Board"])
    assert network.library_problems({"library_names": network.library_names(data, {}, at=at)}) == []


def test_a_document_librarys_boards_with_no_meeting_are_named_from_the_first_count(tmp_path):
    from datetime import datetime, timezone
    data = tmp_path / "data"
    at = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)
    write_library_status(data, 0, boards_without_meetings=["Off Street Parking"],
                         new_boards_without_meetings=["Off Street Parking"])
    first = {"library_names": network.library_names(data, {}, at=at)}
    assert network.library_problems(first) == [
        "document libraries: boards read with no meeting (no folders of years, or none of their files read): "
        "Off Street Parking"]
    # Named once: the next run's status names it, but not anew.
    write_library_status(data, 0, boards_without_meetings=["Off Street Parking"], new_boards_without_meetings=[])
    assert network.library_problems({"library_names": network.library_names(data, first, at=at)}) == []


def test_a_boards_folders_are_known_by_its_page_not_its_label(tmp_path):
    from datetime import datetime, timezone
    data = tmp_path / "data"
    at = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)
    write_library_status(data, 0, boards={"city_council": {"name": "City Council", "other_folders": ["Rules Committee"]}})
    first = {"library_names": network.library_names(data, {}, at=at)}
    write_library_status(data, 0, boards={"city_council": {"name": "Lynn City Council",
                                                           "other_folders": ["Rules Committee"]}})
    renamed = {"library_names": network.library_names(data, first, at=at)}
    assert network.library_problems(renamed) == []


def test_the_library_status_files_are_the_sources_that_report_them():
    from pipeline import meeting_sources
    assert network.LIBRARY_STATUS_FILES == tuple(s.status_file for s in meeting_sources.SOURCES
                                                 if s.reports_libraries) == ("civiclive_status.json",)


def test_a_document_librarys_status_not_written_again_isnt_named_again(tmp_path):
    from datetime import datetime, timezone
    data = tmp_path / "data"
    at = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)
    write_library_status(data, 0, new_vanished=["Planning Board"],
                         short_list_accepted="the list at ... taken as it is")
    first = {"library_names": network.library_names(data, {}, at=at)}
    assert network.library_problems(first) == ["document libraries: the list at ... taken as it is",
                                               "document libraries: gone from the list, or their library from their "
                                               "page: Planning Board"]
    # The reader failed the next day, so its status is the same file: nothing named anew.
    again = {"library_names": network.library_names(data, first, at=at)}
    assert network.library_problems(again) == []


def test_a_library_with_no_years_is_named_daily_and_a_page_with_none_once(tmp_path):
    from datetime import datetime, timezone
    data = tmp_path / "data"
    at = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)
    write_library_status(data, 0, no_years={"school_committee_all": {"name": "School Committee",
                                                                     "since": "2026-11-06T08:00:00-05:00"}},
                         new_pages_without_library=["Emergency Management"])
    first = {"library_names": network.library_names(data, {}, at=at)}
    assert network.library_problems(first) == [
        "document libraries: School Committee's library has no folders of years since 2026-11-06",
        "document libraries: pages on the list with no library, not read as boards: Emergency Management"]
    again = {"library_names": network.library_names(data, first, at=at)}
    assert network.library_problems(again) == [
        "document libraries: School Committee's library has no folders of years since 2026-11-06"]


@pytest.mark.launch_gate
def test_a_bucket_town_that_lost_its_record_isn_t_run_but_one_whose_first_run_stopped_short_is(tmp_path, steps):
    import shutil

    from test_town_data import FakeS3

    from pipeline import town_data
    calls, _ = steps
    root = make_root(tmp_path, towns=("nashua-nh",))
    (root / "towns" / "nashua-nh" / "config" / "nashua.toml").write_text(
        '[storage]\nprefix = "nashua-nh"\n[town_data]\nmode = "store"\n')
    config = {"slug": "nashua", "town": {"state_abbr": "NH"}, "storage": {"prefix": "nashua-nh"},
              "town_data": {"mode": "store"}}
    s3 = FakeS3()
    s3.versioned = True
    store = town_data.Store(config, client=s3, bucket="town-data")
    data = root / "towns" / "nashua-nh" / "data"
    meetings = {"m1": {"body": "City Council", "date": "2026-12-01", "time": "", "title": "City Council"}}

    def first_run(fail_record: bool = False):
        town_data.lock(store, "daily", "d")
        town_data.pull(store, data, "daily", store_only=True, first=True)
        meetings_of(root, "nashua-nh", meetings)
        if fail_record:
            (data / "run.json").write_text("{}")
            s3.broken.add(("put", "nashua-nh/data/run.json"))
        try:
            town_data.push(store, data, "daily", "d")
        except town_data.TownDataError:
            pass  # the upload that failed
        s3.broken.clear()
        town_data.unlock(store, "daily", "d")

    def next_run():
        shutil.rmtree(data)
        town_data.pull(store, data, "daily", store_only=True, first=True)
        calls.clear()
        return network.run_town(root, "nashua-nh", fetch=False, deploy=False, reports=None)

    # (a) A first run stopped before its record: the manifest has no run.json. Its next run goes on.
    first_run()
    assert "run.json" not in json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    assert network.lost_record(root, "nashua-nh") is None
    assert next_run()["ok"] and calls
    # (b) A run whose upload of run.json failed: the same.
    first_run(fail_record=True)
    assert "run.json" not in json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    assert next_run()["ok"] and calls
    # A run that saved its record, then the record lost from the bucket: not run, and nothing written.
    town_data.lock(store, "daily", "d")
    (data / "run.json").write_text('{"finished_at": "2026-12-01T09:00:00+00:00"}')
    town_data.push(store, data, "daily", "d")
    town_data.unlock(store, "daily", "d")
    assert "run.json" in json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    # The current object deleted, its version kept: the pull gets it back by the manifest's version id, and it runs.
    del s3.objects["nashua-nh/data/run.json"]
    assert next_run()["ok"] and calls and (data / "run.json").exists()
    # Lost, versions too: not run, and nothing written.
    s3.objects.pop("nashua-nh/data/run.json", None)
    s3.versions.pop("nashua-nh/data/run.json", None)
    result = next_run()
    assert not calls and not result["ok"] and result["steps"][0]["name"] == "Read run record"
    assert not (data / "run.json").exists()
    # The push after it (the job's, whatever the run did) saves nothing, so the manifest still lists the record and
    # the next day's pull and run find it lost again, rather than a town never started.
    town_data.lock(store, "daily", "d")
    with pytest.raises(town_data.TownDataError, match="has no run.json, which the store's daily manifest lists"):
        town_data.push(store, data, "daily", "d")
    town_data.unlock(store, "daily", "d")
    assert "run.json" in json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    assert not next_run()["ok"] and not calls
    # A mark from before "recorded" was kept says nothing is lost.
    mark = town_data.read_mark(data)
    town_data.write_mark(data, mark["manifests"], mark["unfinished"])
    assert network.lost_record(root, "nashua-nh") is None


def test_the_daily_alert_lists_a_town_whose_address_alerts_send_failed_or_is_overdue(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    for name in ("gloucester-ma", "manchester-nh", "salem-ma"):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text('[alerts]\nfollow = true\n[runs]\ndaily = "aws"\n')
    at = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
    good = dict(finished_at="2026-12-14T10:00:00+00:00", last_good_at="2026-12-14T10:00:00+00:00", steps=[],
                launched_at="2026-10-01T10:00:00+00:00", problems_since={})
    # Gloucester's send went; Manchester's failed, two days in a row; Salem's last was tried three days ago.
    write_record(root, "gloucester-ma", **good, alerts_send={"at": "2026-12-14T10:05:00+00:00", "result": "sent"})
    write_record(root, "manchester-nh", **good, alerts_send={
        "at": "2026-12-14T10:05:00+00:00", "result": "failed", "why": "HTTP 403: {\"ok\": false}\n | x",
        "failed_since": "2026-12-13T10:05:00+00:00", "last_ok_at": "2026-12-12T10:05:00+00:00"})
    write_record(root, "salem-ma", **good, alerts_send={"at": "2026-12-11T10:05:00+00:00", "result": "nothing"})
    rows = {r["folder"]: r for r in network.behind(root, 30, at)}
    assert "gloucester-ma" not in rows
    assert rows["manchester-nh"]["problems"] == [
        "address alerts: the last send failed (HTTP 403: {\"ok\": false} \\| x), 2026-12-14T10:05:00+00:00"]
    assert rows["salem-ma"]["problems"] == ["address alerts: none sent since 2026-12-11T10:05:00+00:00"]
    # One cause for every town, dated from when each town's sends started failing, or it became overdue (48 hours
    # after its last); and nothing else of their records, which didn't list them.
    found = network.alert_causes(root, list(rows.values()), at)
    assert [c["key"] for c in found] == [network.ALERTS_SEND_KEY]
    assert found[0]["towns"] == ["manchester-nh", "salem-ma"]
    assert found[0]["since"].startswith("2026-12-13T10:05:00") and found[0]["since_known"]
    assert "Address alerts" in alerts.what_broke_text(found)
    # Overdue with no good update since its last send: listed for that, not for its alerts, which weren't due.
    write_record(root, "salem-ma", **{**good, "last_good_at": "2026-12-11T09:00:00+00:00"},
                 alerts_send={"at": "2026-12-11T10:05:00+00:00", "result": "nothing"})
    assert network.alerts_send_problem(network.run_record(root, "salem-ma"), at) is None
    # A town moved back to the towns job, whose sends aren't recorded: its last AWS send says nothing now.
    (root / "towns" / "manchester-nh" / "config" / "manchester.toml").write_text("[alerts]\nfollow = true\n")
    assert "manchester-nh" not in {r["folder"] for r in network.behind(root, 30, at)}
    # A town that no longer follows alerts says nothing of its last send.
    write_record(root, "salem-ma", **good, alerts_send={"at": "2026-12-14T10:05:00+00:00", "result": "failed"})
    assert "salem-ma" in {r["folder"] for r in network.behind(root, 30, at)}
    (root / "towns" / "salem-ma" / "config" / "salem.toml").write_text('[runs]\ndaily = "aws"\n')
    assert "salem-ma" not in {r["folder"] for r in network.behind(root, 30, at)}
    # Nor does a record without one: a town whose sends aren't recorded (run on GitHub Actions).
    assert network.alerts_send_problem(good, at) is None


def test_a_fetching_run_keeps_the_last_address_alerts_send_in_its_record(tmp_path, steps):
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    assert network.ALERTS_SEND not in json.loads((data / network.RUN_RECORD).read_text())
    # The send, after the run, writes its result in the record; the next run keeps it, until the next send.
    record = json.loads((data / network.RUN_RECORD).read_text())
    send = {"at": "2026-12-14T10:05:00+00:00", "result": "failed", "why": "HTTP 500"}
    (data / network.RUN_RECORD).write_text(json.dumps({**record, network.ALERTS_SEND: send}))
    network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)
    assert json.loads((data / network.RUN_RECORD).read_text())[network.ALERTS_SEND] == send


def test_a_run_of_named_steps_keeps_the_days_other_steps(tmp_path, monkeypatch):
    """The record of a run of a step put off from the day's run keeps the day's other steps' results."""
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    day = [{"name": "Fetch meetings", "ok": False, "error_kind": "timeout"},
           {"name": "Fetch Open Meetings portal meetings", "ok": False, "error_kind": "vendor_busy"}]
    (data / network.RUN_RECORD).write_text(json.dumps({"update": {"steps": day}}))

    def fake(name, cmd, env, cwd, timeout):
        if name == "Fetch new data":
            report = Path(cmd[cmd.index("--report") + 1])
            report.write_text(json.dumps({"sources": "steps", "steps": [
                {"name": "Fetch Open Meetings portal meetings", "ok": True}]}))
        return {"name": name, "ok": True, "error": None, "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None,
                              only_steps=("Fetch Open Meetings portal meetings",))
    assert result["update"]["steps"] == [day[0], {"name": "Fetch Open Meetings portal meetings", "ok": True}]


def test_run_record_counts_the_saved_pdfs_whose_check_failed(tmp_path):
    meetings = tmp_path / "meetings"
    meetings.mkdir()
    doc = lambda has_text, at: {"file": "a.pdf", "has_text": has_text, "fetched_at": at}
    (meetings / "meetings.json").write_text(json.dumps({
        "a": {"agendas": [doc(True, "2026-12-10T09:00:00+00:00"), doc(None, "2026-12-11T09:00:00+00:00")],
              "minutes": [doc(None, "2026-10-01T09:00:00+00:00"), doc(False, "2026-12-12T09:00:00+00:00")]},
        # A document saved before has_text was kept isn't counted; nor is a record of another shape.
        "b": {"agendas": [{"file": "b.pdf"}, "c.pdf"], "minutes": 3},
        "c": "not a meeting"}))
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    assert network.fetched_reads(tmp_path, now) == {"read": 4, "read_failures": 2, "read_recently": 3,
                                                    "read_failures_recently": 1}
    assert network.fetched_reads(tmp_path / "nothing", now)["read"] == 0
    (meetings / "meetings.json").write_text("{not json")
    assert network.fetched_reads(tmp_path, now)["read"] == 0


def test_a_town_whose_share_of_unreadable_documents_jumps_is_named():
    def counts(read, failed, recent, failed_recently):
        return {"read": read, "read_failures": failed, "read_recently": recent,
                "read_failures_recently": failed_recently}
    jump = network.read_failure_jump
    # A town whose documents all read, then a week where half fail: named, against its own earlier share.
    assert jump(counts(110, 5, 10, 5)) == (5, 10, 0.5, 0.0)
    assert jump(counts(130, 22, 30, 12)) == (12, 30, 0.4, 0.1)
    # A town that's always had many it can't read isn't named for having them again.
    assert jump(counts(200, 40, 20, 5)) is None
    # Too few to say, or nothing read lately.
    assert jump(counts(100, 2, 4, 2)) is None and jump(counts(100, 2, 0, 0)) is None
    # A move of exactly 20 points is one.
    assert jump(counts(110, 13, 10, 3)) == (3, 10, 0.3, 0.1)
    # Too few earlier documents for a share: named only where half or more of those read lately failed.
    assert jump(counts(12, 5, 10, 3)) is None
    assert jump(counts(12, 5, 10, 5)) == (5, 10, 0.5, None)
    # A record from before the counts, or of another shape.
    assert jump(None) is None and jump({}) is None and jump(counts("x", 0, 1, 1)) is None
    record = {"fact_checks": counts(110, 7, 10, 5), "fetched_reads": counts(100, 0, 20, 0)}
    assert network.read_failure_problems(record) == [
        "documents read: in the last 7 days, failed a reading: 5 of 10 summaries' readings of their PDFs (50%, from 2% "
        "before)"]
    # Both at once: one line, as the alert keeps one a kind.
    both = {"fact_checks": counts(110, 7, 10, 5), "fetched_reads": counts(5, 4, 4, 4)}
    assert network.read_failure_problems(both) == [
        "documents read: in the last 7 days, failed a reading: 5 of 10 summaries' readings of their PDFs (50%, from 2% "
        "before); 4 of 4 PDFs saved (100%, too few before to compare)"]
    assert network.watched_problems(record, "salem-ma") == network.read_failure_problems(record)
    notes = network.read_failure_notes(record)
    assert len(notes) == 1 and notes[0].startswith("5 of the 10 agendas and minutes read for a summary in the last 7 days")
    assert network.read_failure_notes(None) == [] and network.read_failure_notes({}) == []
    # The daily alert files it as a check to make, one cause for every town it reaches.
    problems = alerts.town_problems(record, {}, network.read_failure_problems(record))
    assert [(p["key"], p["subject"]) for p in problems] == [("read_failures|read_failures", "Documents read")]


def test_a_record_the_bucket_cant_give_is_warned_of_with_why(tmp_path, monkeypatch, capsys):
    from pipeline import town_data
    names = ("salem-ma", "lynn-ma")
    root = make_root(tmp_path, towns=names)
    for name in names:
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    fetched = json.dumps({"finished_at": "2026-09-30T09:00:00+00:00"}).encode()
    s3 = RecordsS3({"salem-ma/data/run.json": b"not json", "lynn-ma/data/run.json": fetched,
                    "lynn-ma/data/published.json": b"{"})
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    network.stored_records(root)
    err = capsys.readouterr().err
    assert "salem-ma (JSONDecodeError: " in err and "lynn-ma (JSONDecodeError: " in err
    # An error that isn't a record's (a fault of the reader's own) isn't taken for one: it's raised.
    def broken(*args, **kwargs):
        raise ZeroDivisionError("a bug")
    monkeypatch.setattr(network, "full_fetch_at", broken)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    with pytest.raises(ZeroDivisionError):
        network.stored_records(root)
    # Nothing is kept of the reading that raised: the next call reads again.
    assert str(root.resolve()) not in network._STORED_RECORDS


def test_a_job_reads_the_buckets_run_records_once_with_a_records_file(tmp_path, monkeypatch, capsys):
    """With PUBLICK_RUN_RECORDS set (publick.org's home job), the first process to read the run records of the towns
    kept in the bucket alone keeps them in that file, and the job's later processes read it, not the bucket."""
    from pipeline import town_data
    names = [f"town{i:02d}-ma" for i in range(20)]
    root = make_root(tmp_path / "network", towns=(*names, "gloucester-ma"))
    objects = {}
    for i, name in enumerate(names):
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
        objects[f"{name}/data/run.json"] = json.dumps({"finished_at": f"2026-12-{i + 1:02d}T09:00:00+00:00"}).encode()
        objects[f"{name}/data/published.json"] = json.dumps(
            {"fetched_at": f"2026-12-{i + 1:02d}T09:00:00+00:00", "published_at": f"2026-12-{i + 1:02d}T10:00:00+00:00",
             "steps": [{"name": "deploy", "ok": True}]}).encode()
    objects["town03-ma/refused.json"] = json.dumps({"writer": "daily", "newer": ["meetings.json (3, reads 2)"]}).encode()
    write_record(root, "gloucester-ma", finished_at="2026-12-16T09:00:00+00:00")
    s3 = RecordsS3(objects)
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    for var, value in (("GITHUB_RUN_ID", "7"), ("GITHUB_RUN_ATTEMPT", "1"), ("GITHUB_JOB", "home")):
        monkeypatch.setenv(var, value)
    kept = tmp_path / "runner" / "run-records.json"

    def new_process():
        for cache in ("_STORED_RECORDS", "_STORE_TOWNS", "_UNREAD_RECORDS", "_REFUSALS", "_NEWER_RECORDS"):
            monkeypatch.setattr(network, cache, {})

    def job(steps):
        """The GETs of a job whose steps each read every town's run record, as the home job's do."""
        s3.gets.clear()
        seen = []
        for _ in range(steps):
            new_process()
            seen.append(({n: network.run_record(root, n) for n in (*names, "gloucester-ma")},
                         network.refusals(root), network.unread_records(root)))
        assert all(s == seen[0] for s in seen)
        return len(s3.gets), seen[0]

    # Without the file, each of the home job's nine readers reads every town's three files: 540 GETs for 20 towns.
    monkeypatch.delenv(network.RECORDS_FILE_ENV, raising=False)
    before, read = job(9)
    assert before == 9 * 3 * len(names)
    # With it, the first reads them and the others read the file: 60 GETs, and the same records, refusals and
    # (no) unread towns in every step.
    monkeypatch.setenv(network.RECORDS_FILE_ENV, str(kept))
    after, kept_read = job(9)
    assert after == 3 * len(names) and kept_read == read
    assert read[0]["town05-ma"]["published_at"] == "2026-12-06T10:00:00+00:00"
    assert read[0]["gloucester-ma"]["finished_at"] == "2026-12-16T09:00:00+00:00"  # its folder's, as before
    assert read[1] == {"town03-ma": ["meetings.json (3, reads 2)"]} and read[2] == set()

    # Another job's file (a runner's folder that wasn't emptied), or one read for other towns, isn't used.
    monkeypatch.setenv("GITHUB_RUN_ID", "8")
    assert job(2)[0] == 3 * len(names)
    (root / "towns" / "town19-ma" / "config" / "town19.toml").write_text("")
    assert job(1)[0] == 3 * (len(names) - 1)
    capsys.readouterr()
    # A file that can't be read is warned of, and the bucket read again (and the file written over).
    kept.write_text("{not json")
    assert job(2)[0] == 3 * (len(names) - 1)
    assert "can't be read (JSONDecodeError" in capsys.readouterr().err

    # A reading with a town the bucket couldn't give isn't kept: each process reads again, and may get it.
    kept.unlink()
    s3.objects["town07-ma/data/run.json"] = b"not json"
    new_process()
    assert "town07-ma" in network.unread_records(root) and not kept.exists()
    s3.objects["town07-ma/data/run.json"] = objects["town00-ma/data/run.json"]
    new_process()
    assert network.unread_records(root) == set() and kept.exists()
    # Nor is one whose later publish or refused pull couldn't be read.
    for key in ("town02-ma/data/published.json", "town02-ma/refused.json"):
        kept.unlink(missing_ok=True)
        s3.objects[key] = b"{"
        new_process()
        network.stored_records(root)
        assert not kept.exists()
        del s3.objects[key]


def test_a_run_record_a_newer_engine_wrote_is_that_towns_alone(tmp_path, monkeypatch, capsys):
    """Towns move to an engine at different times: a town's run record in a format newer than this engine's is read
    as one that can't be read, with why, and every other town's is read."""
    from pipeline import town_data
    names = ("salem-ma", "lynn-ma")
    root = make_root(tmp_path, towns=names)
    for name in names:
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    newer = data_format.CURRENT["run"] + 1
    s3 = RecordsS3({"salem-ma/data/run.json": json.dumps({"format": newer, "finished_at": "2026-09-30T09:00:00+00:00"}).encode(),
                    "lynn-ma/data/run.json": json.dumps({"format": 1, "finished_at": "2026-09-30T09:00:00+00:00"}).encode()})
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    records = network.stored_records(root)
    assert records == {"lynn-ma": {"finished_at": "2026-09-30T09:00:00+00:00"}}
    err = capsys.readouterr().err
    assert f"salem-ma (FormatError: salem-ma's run.json is in format {newer}, newer than this engine's run format" in err


def test_a_warning_names_a_few_towns_and_counts_the_rest():
    why = {"a": "TownDataError: refused"}
    assert network.named(["a", "b"], why) == "a (TownDataError: refused); b"
    assert network.named([str(i) for i in range(8)], {}) == "0; 1; 2; 3; 4 and 3 more"


def test_a_run_of_named_steps_busy_again_builds_nothing(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    day = {"update": {"steps": [{"name": "Fetch Open Meetings portal meetings", "ok": False, "error_kind": "vendor_busy"}]},
           "finished_at": "2026-12-14T09:00:00+00:00"}
    (data / network.RUN_RECORD).write_text(json.dumps(day))
    ran = []

    def fake(name, cmd, env, cwd, timeout):
        ran.append(name)
        if name == "Fetch new data":
            Path(cmd[cmd.index("--report") + 1]).write_text(json.dumps({"sources": "steps", "steps": [
                {"name": "Fetch Open Meetings portal meetings", "ok": False, "error_kind": "vendor_busy"}]}))
        return {"name": name, "ok": True, "error": None, "seconds": 0.0}

    monkeypatch.setattr(network, "step", fake)
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=tmp_path / "reports",
                              only_steps=("Fetch Open Meetings portal meetings",))
    assert ran == ["Fetch new data"] and result["put_off"] and not result["ok"]
    # The day's record stands; the report says the step was busy, for the worker to put it off again.
    assert json.loads((data / network.RUN_RECORD).read_text()) == day
    report = json.loads((tmp_path / "reports" / "gloucester-ma.json").read_text())
    assert report["update"]["steps"][0]["error_kind"] == "vendor_busy"


def test_a_run_of_named_steps_with_no_update_report_keeps_the_days_steps(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    data = root / "towns" / "gloucester-ma" / "data"
    data.mkdir()
    day = [{"name": "Fetch meetings", "ok": False, "error_kind": "timeout"}]
    (data / network.RUN_RECORD).write_text(json.dumps({"update": {"steps": day}}))
    monkeypatch.setattr(network, "step", lambda name, *a: {"name": name, "ok": name != "Fetch new data",
                                                            "error": None, "seconds": 0.0})
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None,
                              only_steps=("Fetch Open Meetings portal meetings",))
    # The step it was to run is failed, not busy: a crash isn't put off again as a busy vendor.
    assert result["update"]["steps"] == day + [{"name": "Fetch Open Meetings portal meetings", "ok": False,
                                                "error": "not run: the update stopped before reporting",
                                                "error_kind": "reader_error"}]
    assert not result.get("put_off")


def test_a_folder_run_record_a_newer_engine_wrote_is_that_towns_alone(tmp_path, monkeypatch, capsys):
    """A town kept in its folder whose run record is in a newer format isn't run, is named in the daily alert, and
    leaves every other town's plan as it was."""
    root = make_root(tmp_path, towns=("salem-ma", "lynn-ma"))
    monkeypatch.setattr(network, "_STORED_RECORDS", {})
    monkeypatch.setattr(network, "_STORE_TOWNS", {})
    monkeypatch.setattr(network, "_UNREAD_RECORDS", {})
    monkeypatch.setattr(network, "_LEFT_OUT", {})
    monkeypatch.setattr(network, "_NEWER_RECORDS", {})
    for name, fmt in (("salem-ma", data_format.CURRENT["run"] + 1), ("lynn-ma", 1)):
        (root / "towns" / name / "data").mkdir()
        (root / "towns" / name / "data" / network.RUN_RECORD).write_text(json.dumps(
            {"format": fmt, "finished_at": "2026-09-30T09:00:00+00:00", "started_at": "2026-09-30T08:00:00+00:00"}))
    at = datetime(2026, 10, 2, tzinfo=timezone.utc)
    assert network.due(root, ["salem-ma", "lynn-ma"], network.DUE_HOURS, at) == ["lynn-ma"]
    assert network.last_run_seconds(root, "lynn-ma") == 3600
    assert "salem-ma's run record can't be read by this engine" in capsys.readouterr().err
    rows = {r["folder"]: r for r in network.behind(root, at=at)}
    newer = data_format.CURRENT["run"] + 1
    assert rows["salem-ma"]["problems"] == [
        f"{network.NEWER_RECORD} (run.json is in format {newer}, newer than this engine's {newer - 1})"]
    assert [c["key"] for c in network.alert_causes(root, [rows["salem-ma"]], at)] == ["data_format|newer_format"]



def test_the_daily_alert_names_a_town_whose_pull_was_refused_for_a_newer_format(tmp_path, monkeypatch, capsys):
    """A pull refused for data a newer engine saved (pipeline/town_data.py) leaves its reason in the bucket, as the
    refused run writes no record: the daily alert lists the town with each file and both formats, under its own
    cause, whatever its last record says. The record itself may be the newer one."""
    from pipeline import town_data
    names = ("salem-ma", "lynn-ma", "beverly-ma")
    root = make_root(tmp_path, towns=names)
    for name in names:
        (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text(
            f'[storage]\nprefix = "{name}"\n[town_data]\nmode = "store"\n')
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    good = {"finished_at": "2026-10-02T09:00:00+00:00", "last_good_at": "2026-10-02T09:00:00+00:00", "deployed": True,
            "fetched": True, "steps": [], "launched_at": "2026-09-01T09:00:00+00:00"}
    named = "recordings manifest: meetings/recordings.json is in format 2, newer than this engine's 1"
    refused = json.dumps({"at": "2026-10-02T11:00:00+00:00", "writer": "daily", "newer": [named]}).encode()
    s3 = RecordsS3({
        # Refused after its last run, a good one: listed, though its last good update is recent.
        "salem-ma/data/run.json": json.dumps(good).encode(), "salem-ma/refused.json": refused,
        # Its record is the newer engine's too: listed for the refusal, not as a record the bucket couldn't give.
        "lynn-ma/data/run.json": json.dumps({**good, "format": data_format.CURRENT["run"] + 1}).encode(),
        "lynn-ma/refused.json": refused,
        # A refusal that can't be read: warned of, and the town is as its record says.
        "beverly-ma/data/run.json": json.dumps(good).encode(), "beverly-ma/refused.json": b"{not json"})
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    for state in ("_STORED_RECORDS", "_STORE_TOWNS", "_UNREAD_RECORDS", "_REFUSALS", "_NEWER_RECORDS"):
        monkeypatch.setattr(network, state, {})
    at = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)
    rows = network.behind(root, 30, at)
    assert [(r["folder"], r["problems"]) for r in rows] == [("lynn-ma", [f"data format: {named}"]),
                                                             ("salem-ma", [f"data format: {named}"])]
    causes = network.alert_causes(root, rows, at)
    assert [(c["key"], c["town_count"]) for c in causes] == [("data_format|newer_format", 2)]
    text = alerts.what_broke_text(causes) + "\n" + network.behind_text(rows, 30)
    assert "**Data format**: saved by a newer engine than this one, which refuses to run on it" in text
    assert "| salem-ma | " in text and named in text
    assert "1 towns' refused pulls couldn't be read from the town data bucket" in capsys.readouterr().err


def test_busy_again_leaves_out_the_steps_that_follow_on():
    busy = {"name": "Fetch Open Meetings portal meetings", "ok": False, "error_kind": "vendor_busy"}
    summarized = {"name": "Summarize agendas", "ok": True}
    named = ("Fetch Open Meetings portal meetings", "Summarize agendas", "Write digest subject")
    assert network.all_busy([busy, summarized, {"name": "Write digest subject", "ok": True}], named)
    assert not network.all_busy([{**busy, "ok": True, "error_kind": None}, summarized], named)
    assert not network.all_busy([summarized], ("Summarize agendas",))


def test_the_plan_command_takes_since_and_prints_the_build_inputs(tmp_path, monkeypatch, capsys):
    root = make_root(tmp_path)
    salem = root / "towns" / "salem-ma" / "config" / "salem.toml"
    salem.write_text('[town]\nname = "Salem"\n')
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    salem.write_text('[town]\nname = "Salem"\n\n[runs]\ndaily = "aws"\n')
    changed = tmp_path / "changed.txt"
    changed.write_text("towns/salem-ma/config/salem.toml\n.github/workflows/coverage.yml\n")
    monkeypatch.setattr(sys, "argv", ["network", "plan", "--root", str(root), "--changed", str(changed),
                                      "--since", "HEAD"])
    assert network.main() == 0
    assert json.loads(capsys.readouterr().out) == {"include": []}
    monkeypatch.setattr(sys, "argv", ["network", "build-inputs"])
    assert network.main() == 0
    assert capsys.readouterr().out.split() == network.build_inputs()


def test_a_build_the_live_site_has_skips_visitors_check_once_it_passed(tmp_path, steps, monkeypatch):
    calls, failing = steps
    monkeypatch.setenv("SITES_MIRROR_BUCKET", "second")
    fake = network.step

    def publish_unchanged(name, cmd, env, cwd, timeout):
        if name == "Publish site":
            Path(cmd[cmd.index("--result") + 1]).write_text(json.dumps({"build": "x-abc", "unchanged": True}))
        return fake(name, cmd, env, cwd, timeout)

    monkeypatch.setattr(network, "step", publish_unchanged)
    root = make_root(tmp_path)
    town = root / "towns" / "gloucester-ma"
    (town / "data").mkdir()
    run = lambda: network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None)  # noqa: E731
    # No check of it recorded yet: checked. The second bucket is published to all the same (its own publish writes
    # nothing if it has the build).
    result = run()
    names = [c["name"] for c in calls]
    assert names[-3:] == ["Publish site to the mirror", "Prune site on the mirror", "Check live site"]
    assert result["ok"] and result["deployed"] and result["unchanged"]
    assert not (town / ".publish-result.json").exists()
    # Its check passed: the same build again isn't checked, and the record keeps a passed check.
    calls.clear()
    result = run()
    assert "Check live site" not in [c["name"] for c in calls] and "Publish site to the mirror" in [c["name"] for c in calls]
    live = [s for s in result["steps"] if s["name"] == "Check live site"]
    assert live[0]["ok"] and live[0]["skipped"] and result["deployed"]
    # A check that failed is run again on the next run, unchanged or not.
    calls.clear()
    monkeypatch.setattr(network, "step", fake)
    failing.add("Check live site")
    run()
    failing.clear()
    monkeypatch.setattr(network, "step", publish_unchanged)
    calls.clear()
    run()
    assert "Check live site" in [c["name"] for c in calls]
    # A publish that wrote a new build: checked, as before.
    calls.clear()
    monkeypatch.setattr(network, "step", fake)
    result = network.run_town(make_root(tmp_path / "new"), "gloucester-ma", fetch=False, deploy=True, reports=None)
    assert [c["name"] for c in calls][-1] == "Check live site" and "unchanged" not in result


def test_the_checks_are_skipped_for_a_build_they_passed_on_the_same_engine(tmp_path, steps):
    calls, failing = steps
    root = make_root(tmp_path)
    town = root / "towns" / "gloucester-ma"
    (town / "data").mkdir()
    (town / "_site").mkdir()
    (town / "_site" / "index.html").write_text("<h1>Gloucester</h1>")
    (root / "engine-version").write_text("v1.0.0\n")

    def checks_run():
        calls.clear()
        result = network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None, sample_checks=True)
        assert result["ok"]
        return "Check site" in [c["name"] for c in calls]

    assert checks_run()
    record = json.loads((town / "data" / network.RUN_RECORD).read_text())
    assert record["checked"]["digest"] == network.site_digest(town / "_site") and record["checked"]["engine"] == "v1.0.0"
    # The same build on the same engine: not checked again, and what was checked is kept.
    assert not checks_run()
    assert json.loads((town / "data" / network.RUN_RECORD).read_text())["checked"] == record["checked"]
    # Another engine, or another build: checked.
    (root / "engine-version").write_text("v1.0.1\n")
    assert checks_run()
    (town / "_site" / "index.html").write_text("<h1>Gloucester, again</h1>")
    assert checks_run()
    # Checks that failed aren't a build checked.
    (town / "_site" / "index.html").write_text("<h1>Gloucester, a third time</h1>")
    failing.add("Check site")
    calls.clear()
    network.run_town(root, "gloucester-ma", fetch=True, deploy=True, reports=None, sample_checks=True)
    failing.clear()
    assert checks_run()


def test_a_sample_checked_doesn_t_stand_for_every_page():
    last = {"digest": "abc", "engine": "v1", "pages": "sample", "at": "2026-12-15T10:00:00+00:00"}
    assert network.checked_before({"checked": last}, {"digest": "abc", "engine": "v1", "pages": "sample"}) == last
    assert network.checked_before({"checked": last}, {"digest": "abc", "engine": "v1", "pages": "all"}) is None
    every = {**last, "pages": "all"}
    assert network.checked_before({"checked": every}, {"digest": "abc", "engine": "v1", "pages": "sample"}) == every
    assert network.checked_before({}, {"digest": "abc", "engine": "v1", "pages": "sample"}) is None
    assert network.checked_before({"checked": last}, {"digest": "abc", "engine": None, "pages": "sample"}) is None


def test_an_engine_move_s_publish_takes_the_canaries_alone(tmp_path):
    root = make_root(tmp_path, ("gloucester-ma", "salem-ma", "beverly-ma", "manchester-nh", "keene-nh"))
    configs = {
        "gloucester": '[town]\nstate = "Massachusetts"\n[meetings.civicplus]\nurl = "x"\n[permits]\nfile = "x"\n',
        "salem": '[town]\nstate = "Massachusetts"\n[meetings.civicplus]\nurl = "x"\n',
        "beverly": '[town]\nstate = "Massachusetts"\n[meetings.agenda_center]\nurl = "x"\n',
        "manchester": '[town]\nstate = "New Hampshire"\n[meetings.civicclerk]\nurl = "x"\n[seeclickfix]\nplace = 1\n',
        "keene": '[town]\nstate = "New Hampshire"\n[meetings.civicclerk]\nurl = "x"\n',
    }
    for name, text in configs.items():
        next((root / "towns").glob(f"{name}-*/config")).joinpath(f"{name}.toml").write_text(text)
    (root / "engine-version").write_text("v1.9.0\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    since = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    (root / "engine-version").write_text("v1.10.0\n")
    planned = lambda changed, **kw: sorted(sum(batches(network.plan(root, changed=changed, **kw)), []))  # noqa: E731
    canaries = ["beverly-ma", "gloucester-ma", "manchester-nh"]
    assert planned(["engine-version"], since=since, engine_canaries=True) == canaries
    # With a town's own change: that town too.
    keene = root / "towns" / "keene-nh" / "config" / "keene.toml"
    keene.write_text(keene.read_text() + "[permits]\nfile = \"y\"\n")
    assert planned(["engine-version", "towns/keene-nh/config/keene.toml"], since=since, engine_canaries=True) \
        == sorted(canaries + ["keene-nh"])
    # Another shared input still takes every town; and a pull request's plan (no engine_canaries) checks them all.
    assert len(planned(["engine-version", "defaults/network.toml"], since=since, engine_canaries=True)) == 5
    assert len(planned(["engine-version"], since=since)) == 5
    # The network's canaries, among the towns asked for.
    assert planned(["engine-version"], since=since, engine_canaries=True, only=["salem-ma", "beverly-ma"]) \
        == ["beverly-ma"]
    # A rollback, a move that isn't between releases, or no commit to compare with: every town.
    (root / "engine-version").write_text("v1.8.2\n")
    assert len(planned(["engine-version"], since=since, engine_canaries=True)) == 5
    (root / "engine-version").write_text("my-branch\n")
    assert len(planned(["engine-version"], since=since, engine_canaries=True)) == 5
    (root / "engine-version").write_text("v1.10.0\n")
    assert len(planned(["engine-version"], engine_canaries=True)) == 5


def test_an_engine_move_with_other_inputs_and_versions_that_can_t_be_told(tmp_path):
    root = make_root(tmp_path, ("gloucester-ma", "salem-ma", "manchester-nh", "keene-nh"))
    for name, text in {"gloucester": '[town]\nstate_abbr = "MA"\n[permits]\nfile = "x"\n',
                       "salem": '[town]\nstate_abbr = "MA"\n',
                       "manchester": '[town]\nstate_abbr = "NH"\n[seeclickfix]\nplace = 1\n',
                       "keene": '[town]\nstate_abbr = "NH"\n'}.items():
        next((root / "towns").glob(f"{name}-*/config")).joinpath(f"{name}.toml").write_text(text)
    (root / "engine-version").write_text("v1.150.9\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    since = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    planned = lambda changed, **kw: sorted(sum(batches(network.plan(root, changed=changed, **kw)), []))  # noqa: E731
    canaries = network.canaries(root)
    (root / "engine-version").write_text("v1.150.10\n")
    assert planned(["engine-version"], since=since, engine_canaries=True) == sorted(canaries)
    # With a state's layer: the canaries and that state's towns; with the daily worker: the canaries alone.
    assert planned(["engine-version", "defaults/states/nh.toml"], since=since, engine_canaries=True) \
        == sorted(set(canaries) | {"manchester-nh", "keene-nh"})
    assert planned(["engine-version", "workers/daily-town.sh"], since=since, engine_canaries=True) == sorted(canaries)
    # The same version, or a commit to compare with that isn't there: every town.
    (root / "engine-version").write_text("v1.150.9 \n")
    assert len(planned(["engine-version"], since=since, engine_canaries=True)) == 4
    (root / "engine-version").write_text("v1.150.10\n")
    assert len(planned(["engine-version"], since="0" * 40, engine_canaries=True)) == 4


def test_a_daily_worker_change_s_publish_takes_the_canaries_alone(tmp_path, capsys):
    root = make_root(tmp_path, ("gloucester-ma", "salem-ma", "manchester-nh", "keene-nh"))
    for name, text in {"gloucester": '[town]\nstate_abbr = "MA"\n[permits]\nfile = "x"\n',
                       "salem": '[town]\nstate_abbr = "MA"\n',
                       "manchester": '[town]\nstate_abbr = "NH"\n[seeclickfix]\nplace = 1\n',
                       "keene": '[town]\nstate_abbr = "NH"\n'}.items():
        next((root / "towns").glob(f"{name}-*/config")).joinpath(f"{name}.toml").write_text(text)
    (root / "engine-version").write_text("v1.150.9\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    since = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    planned = lambda changed, **kw: sorted(sum(batches(network.plan(root, changed=changed, **kw)), []))  # noqa: E731
    canaries = sorted(network.canaries(root))
    assert len(canaries) < 4
    # The daily worker alone, either file or both: the canaries, with a notice that the rest take it at their next run.
    capsys.readouterr()
    assert planned(["workers/daily-town.sh"], since=since, engine_canaries=True) == canaries
    assert "workers/daily-town.sh" in capsys.readouterr().err
    assert planned(["workers/daily_aws.py"], since=since, engine_canaries=True) == canaries
    assert planned(list(network.WORKER_FILES), since=since, engine_canaries=True) == canaries
    # With an engine moved to a newer release: still the canaries alone.
    (root / "engine-version").write_text("v1.150.10\n")
    assert planned(["workers/daily-town.sh", "engine-version"], since=since, engine_canaries=True) == canaries
    # With an engine moved back: every town.
    (root / "engine-version").write_text("v1.150.8\n")
    assert len(planned(["workers/daily-town.sh", "engine-version"], since=since, engine_canaries=True)) == 4
    (root / "engine-version").write_text("v1.150.9\n")
    # With a layer every town reads: every town, and no notice about the worker.
    capsys.readouterr()
    assert len(planned(["workers/daily_aws.py", "defaults/network.toml"], since=since, engine_canaries=True)) == 4
    assert "daily worker" not in capsys.readouterr().err
    # With a state's layer: the canaries and that state's towns.
    assert planned(["workers/daily_aws.py", "defaults/states/nh.toml"], since=since, engine_canaries=True) \
        == sorted(set(canaries) | {"manchester-nh", "keene-nh"})
    # With a town's own change: the canaries and that town.
    other = next(t for t in ("salem-ma", "keene-nh") if t not in canaries)
    config = next((root / "towns" / other / "config").glob("*.toml"))
    config.write_text(config.read_text() + 'name = "Elsewhere"\n')
    changed = ["workers/daily-town.sh", str(config.relative_to(root))]
    assert planned(changed, since=since, engine_canaries=True) == sorted(canaries + [other])
    # A pull request's plan (no engine_canaries), or no commit to compare with: every town, as before.
    assert len(planned(["workers/daily-town.sh"], since=since)) == 4
    assert len(planned(["workers/daily-town.sh"], engine_canaries=True)) == 4
    # Among the towns asked for, the network's canaries there.
    assert planned(["workers/daily-town.sh"], since=since, engine_canaries=True, only=canaries[:1]) == canaries[:1]


def test_a_rotating_sample_takes_every_town_within_its_turns():
    towns = [f"town-{i:03}" for i in range(60)]
    # The same towns and turn, the same sample, in any order given.
    assert network.sample(towns, 6, 3) == network.sample(list(reversed(towns)), 6, 3)
    # 60 // 6 = 10 slices: any 10 turns in a row take every town once, whichever turn they start from.
    for first in (0, 5, 97):
        taken = [network.sample(towns, 6, t) for t in range(first, first + 10)]
        assert sorted(sum(taken, [])) == towns
    assert network.sample(towns, 6, 3) == network.sample(towns, 6, 13)
    # Within a number of turns: fewer slices, so larger samples, once the towns are more than size x within.
    assert sorted(sum((network.sample(towns, 2, t, within=5) for t in range(5)), [])) == towns
    assert sorted(sum((network.sample(towns, 0, t, within=4) for t in range(4)), [])) == towns
    # While the number of slices holds, a town added or removed moves no other town.
    more = towns + ["town-new"]
    for t in range(5):
        assert set(network.sample(towns, 2, t, within=5)) == set(network.sample(more, 2, t, within=5)) - {"town-new"}
    # Fewer towns than a sample: all of them. No size and no within: none.
    assert network.sample(towns[:3], 6, 7) == towns[:3]
    assert network.sample(towns, 0, 1) == [] and network.sample([], 6, 1) == []


def test_an_engine_move_s_check_takes_the_canaries_and_a_rotating_sample(tmp_path, capsys):
    names = ("gloucester-ma", "salem-ma", "beverly-ma", "manchester-nh", "keene-nh", "lynn-ma", "peabody-ma")
    root = make_root(tmp_path, names)
    for name in names:
        town = name.split("-")[0]
        state = "New Hampshire" if name.endswith("-nh") else "Massachusetts"
        extra = {"gloucester": "[permits]\nfile = \"x\"\n", "manchester": "[seeclickfix]\nplace = 1\n"}.get(town, "")
        (root / "towns" / name / "config" / f"{town}.toml").write_text(f'[town]\nstate = "{state}"\n{extra}')
    (root / "engine-version").write_text("v1.9.0\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    since = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           check=True).stdout.strip()
    (root / "engine-version").write_text("v1.10.0\n")
    planned = lambda changed, **kw: sorted(sum(batches(network.plan(root, changed=changed, **kw)), []))  # noqa: E731
    canaries = network.canaries(root)
    others = [t for t in sorted(names) if t not in canaries]
    assert len(others) >= 4
    check = dict(since=since, engine_canaries=True, sample_size=2)
    # The canaries and two others, the same two for the same turn, and the next two the next turn.
    first = planned(["engine-version"], turn=0, **check)
    assert set(canaries) <= set(first) and first == sorted(set(canaries) | set(network.sample(others, 2, 0)))
    assert planned(["engine-version"], turn=0, **check) == first
    assert "Turn 0's sample" in capsys.readouterr().err
    turns = len(others) // 2
    seen = set().union(*(planned(["engine-version"], turn=t, **check) for t in range(5, 5 + turns)))
    assert seen == set(names)
    # Within a number of turns: as many as that takes.
    assert len(planned(["engine-version"], since=since, engine_canaries=True, sample_within=1)) == len(names)
    # A rollback, or another input every town reads: every town, as before.
    assert len(planned(["engine-version", "defaults/network.toml"], turn=0, **check)) == len(names)
    (root / "engine-version").write_text("v1.8.0\n")
    assert len(planned(["engine-version"], turn=0, **check)) == len(names)
    (root / "engine-version").write_text("v1.10.0\n")
    # Without a sample, the canaries alone (a publish).
    assert planned(["engine-version"], since=since, engine_canaries=True) == sorted(canaries)
    # Among the towns asked for alone.
    assert set(planned(["engine-version"], turn=0, only=others, **check)) <= set(others)


def test_only_a_release_is_a_version_to_compare():
    assert network.release("v1.150.3") == (1, 150, 3) and network.release("v1.150.10") > network.release("v1.150.9")
    for other in ("", "v", "1234567", "V1.2.3", "v1.150.3-rc1", "v1.²", "my-branch", None):
        assert network.release(other) is None


def write_calendars(data, **calendars):
    (data / "meetings").mkdir(parents=True, exist_ok=True)
    (data / "meetings" / "status.json").write_text(json.dumps({"calendars": calendars}))


def test_the_run_record_keeps_each_calendars_links_left_out_and_past_agendas_waiting(tmp_path):
    data = tmp_path / "data"
    assert network.calendar_feeds(data, {}, "2026-12-01T07:00:00-05:00") is None
    feed = {"updated_at": "2026-12-01T07:00:00-05:00", "listed": 40}
    write_calendars(data, **{"School feed": {**feed, "rejected_links": {"other_date": ["a", "b"]}},
                             "Agenda Center": {**feed, "past_waiting": 30}})
    first = network.calendar_feeds(data, {}, "2026-12-01T07:00:00-05:00")
    # A calendar's first count is its own baseline; a calendar with nothing left out is kept, to count from 0.
    assert first == {
        "Agenda Center": {"checked_at": feed["updated_at"], "listed": 40, "rejected": {}, "past_waiting": 30,
                          "past_low": 30, "past_low_since": "2026-12-01T07:00:00-05:00"},
        "School feed": {"checked_at": feed["updated_at"], "listed": 40,
                        "rejected": {"other_date": {"count": 2, "baseline": 2}}}}
    # A new reason, jumping from 0; more waiting than the fewest so far keeps that and its day.
    feed["updated_at"] = "2026-12-02T07:00:00-05:00"
    write_calendars(data, **{"School feed": {**feed, "rejected_links": {"other_date": ["a", "b", "c"],
                                                                        "unavailable": list("abcdef")}},
                             "Agenda Center": {**feed, "past_waiting": 34}})
    second = network.calendar_feeds(data, {"calendar_feeds": first}, "2026-12-02T07:00:00-05:00")
    assert second["School feed"]["rejected"] == {"other_date": {"count": 3, "baseline": 3},
                                                 "unavailable": {"count": 6, "baseline": 0}}
    assert (second["Agenda Center"]["past_low"], second["Agenda Center"]["past_low_since"]) == (
        30, "2026-12-01T07:00:00-05:00")
    # A calendar whose read failed keeps its status, and its counts are the last run's.
    assert network.calendar_feeds(data, {"calendar_feeds": second}, "2026-12-03T07:00:00-05:00") == second
    # Fewer waiting starts the day again; none waiting drops it.
    feed["updated_at"] = "2026-12-03T07:00:00-05:00"
    write_calendars(data, **{"Agenda Center": {**feed, "past_waiting": 12}})
    third = network.calendar_feeds(data, {"calendar_feeds": second}, "2026-12-03T07:00:00-05:00")
    assert (third["Agenda Center"]["past_low"], third["Agenda Center"]["past_low_since"]) == (
        12, "2026-12-03T07:00:00-05:00")
    feed["updated_at"] = "2026-12-04T07:00:00-05:00"
    write_calendars(data, **{"Agenda Center": {**feed, "past_waiting": 0}})
    assert network.calendar_feeds(data, {"calendar_feeds": third}, "2026-12-04T07:00:00-05:00") == {
        "Agenda Center": {"checked_at": feed["updated_at"], "listed": 40, "rejected": {}, "past_waiting": 0}}
    (data / "meetings" / "status.json").write_text("{")
    assert network.calendar_feeds(data, {}, "2026-12-04T07:00:00-05:00") is None


def test_behind_lists_a_town_with_a_good_update_for_what_only_its_record_says_with_each_cause(tmp_path):
    from datetime import datetime, timezone
    root = make_root(tmp_path)
    at = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    good = dict(finished_at="2026-12-08T09:00:00+00:00", last_good_at="2026-12-08T09:00:00+00:00", deployed=True,
                stale=False, fetched=True, steps=[])
    missing = {"name": "Fetch meetings", "ok": False, "error": "exited with status 1", "error_kind": "documents_missing"}
    write_record(root, "gloucester-ma", **good, update={"steps": [missing]})
    write_record(root, "manchester-nh", **good, documents={"reader_errors": {"status": {"errors": 2, "since": "2026-12-01"}}},
                 calendar_feeds={"School feed": {"listed": 40, "rejected": {"unavailable": {"count": 9, "baseline": 0}},
                                                 "past_waiting": 25, "past_low": 20,
                                                 "past_low_since": "2026-12-04T09:00:00+00:00"}})
    # Errors for less than a week, and no jump: a good town, not listed.
    write_record(root, "salem-ma", **good, documents={"reader_errors": {"status": {"errors": 1, "since": "2026-12-07"}}},
                 calendar_feeds={"School feed": {"listed": 40, "rejected": {"other_date": {"count": 3, "baseline": 3}}}})
    rows = {r["folder"]: r["problems"] for r in network.behind(root, 30, at)}
    assert rows == {
        "gloucester-ma": ["Fetch meetings: lists meetings but none of their documents (has the page changed?)"],
        "manchester-nh": ["reader errors: status: 2 errors in its last run, and errors on every run since 2026-12-01",
                          "School feed: links left out, by reason: unavailable 0 to 9, of 40 listings",
                          "School feed: 25 past agendas waiting to be read, none fewer than 20 since 2026-12-04"]}
    causes = {c["key"]: c["towns"] for c in network.alert_causes(root, network.behind(root, 30, at), at)}
    assert causes == {"step:Fetch meetings|documents_missing": ["gloucester-ma"],
                      "reader_errors|reader_errors": ["manchester-nh"],
                      "rejected_links|rejected_links": ["manchester-nh"],
                      "past_waiting|past_waiting": ["manchester-nh"]}
    # A town not updating comes before those listed only for what their records say, so the table's first rows
    # are the towns behind.
    write_record(root, "salem-ma", **{**good, "last_good_at": "2026-12-01T09:00:00+00:00", "stale": True})
    assert [r["folder"] for r in network.behind(root, 30, at)] == ["salem-ma", "gloucester-ma", "manchester-nh"]
