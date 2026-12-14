"""What each network run of a town cost (pipeline/cost_log.py's save_run, pipeline/network.py's run_costs): kept with
the town's costs, in the private store or out of git, never in its public run record, which has the run's seconds."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from fakes import FakePrivateBucket
from test_cost_log import private
from test_network import make_root, steps  # noqa: F401 (a fixture)

from pipeline import cost_log, data_format, network

MONTH = "2026-09"
STARTED = datetime(2026, 9, 15, 13, 0, tzinfo=timezone.utc)
# A request's made-up cost in the run below: an amount no run's seconds (rounded to a tenth) can show.
COST = 0.4321


def test_a_line_written_in_a_run_names_it(tmp_path, monkeypatch):
    log = cost_log.Log(cost_log.LocalStore(tmp_path), MONTH)
    log.add("summary", "msg_1", 0.5, doc="a", usage={"input_tokens": 100, "output_tokens": 10})
    monkeypatch.setenv(cost_log.RUN_ENV, "20260915T130000Z")
    log.add("translation", "msg_2", 0.25, doc="a", lang="es", usage={"input_tokens": 50, "output_tokens": 20})
    log.close()
    entries = cost_log.read_month(cost_log.LocalStore(tmp_path), MONTH)
    assert ["run" in e for e in entries] == [False, True] and entries[1]["run"] == "20260915T130000Z"


def test_a_runs_usage_adds_up_its_own_lines_by_kind():
    entries = [{"kind": "summary", "cost": 0.5, "run": "r", "usage": {"input_tokens": 100, "output_tokens": 10}},
               {"kind": "summary", "cost": 0.25, "run": "r", "usage": {"input_tokens": 40}},
               {"kind": "recording", "cost": 0.125, "run": "r", "usage": {"prompt_token_count": 7}},
               {"kind": "summary", "cost": 9.0, "run": "other", "usage": {"input_tokens": 1}},
               {"kind": "summary", "cost": 9.0, "usage": {"input_tokens": 1}}]
    assert cost_log.run_usage(entries, "r") == {
        "requests": 3, "cost": 0.875, "input_tokens": 140, "output_tokens": 10, "prompt_token_count": 7,
        "kinds": {"recording": {"requests": 1, "cost": 0.125, "prompt_token_count": 7},
                  "summary": {"requests": 2, "cost": 0.75, "input_tokens": 140, "output_tokens": 10}}}


def test_a_run_over_a_months_end_reads_both_months():
    assert cost_log.run_months(datetime(2026, 9, 30, 23, 0, tzinfo=timezone.utc),
                               datetime(2026, 10, 1, 1, 0, tzinfo=timezone.utc)) == ["2026-09", "2026-10"]


def spending(monkeypatch):
    """Steps that log one request each (in the run's environment, as a step's process would), the fetch two."""
    calls = []

    def fake(name, cmd, env, cwd, timeout):
        calls.append(env)
        with monkeypatch.context() as m:
            m.setenv(cost_log.RUN_ENV, env[cost_log.RUN_ENV])
            store = cost_log.LocalStore(cwd / "data") if not cost_log.private_configured() else cost_log.open_store(
                network.town_config(cwd.parent.parent, cwd.name), cwd / "data")
            for month in (datetime.now(timezone.utc).strftime("%Y-%m"),):
                log = cost_log.Log(store, month)
                for i in range(2 if name == "Fetch new data" else 1):
                    log.add("summary", f"{name}-{month}-{i}", COST, doc=f"{name}-{i}",
                            usage={"input_tokens": 100, "output_tokens": 10})
                log.close()
        return {"name": name, "ok": True, "error": None, "seconds": 0.0}
    monkeypatch.setattr(network, "step", fake)
    return calls


def test_a_runs_costs_are_kept_out_of_its_public_run_record(tmp_path, monkeypatch):
    calls = spending(monkeypatch)
    root = make_root(tmp_path)
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=tmp_path / "reports")
    data = root / "towns" / "gloucester-ma" / "data"
    record = data_format.load("run", data / network.RUN_RECORD)
    # The run record: its seconds, start to end, and no amount, token or request count.
    assert record["seconds"] >= 0 and record == result
    assert not {"cost", "requests", "usage", "input_tokens", "kinds"} & set(record)
    assert str(COST) not in (data / network.RUN_RECORD).read_text()
    # Its costs, with the town's, out of git: every step's requests, named for the run.
    run = calls[0][cost_log.RUN_ENV]
    assert all(c[cost_log.RUN_ENV] == run for c in calls)
    kept = json.loads((data / "costs" / "runs" / f"{run}.json").read_text())
    assert kept["run"] == run and kept["requests"] == len(calls) + 1 and kept["cost"] == pytest.approx(COST * (len(calls) + 1))
    assert kept["input_tokens"] == 100 * kept["requests"] and kept["started_at"] <= kept["finished_at"]
    assert (data / "costs" / ".gitignore").exists()


def test_with_the_private_store_a_runs_costs_are_kept_there(tmp_path, monkeypatch):
    bucket = private(monkeypatch)
    calls = spending(monkeypatch)
    root = make_root(tmp_path)
    network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    prefix = cost_log.town_prefix(network.town_config(root, "gloucester-ma"), network.slug(root, "gloucester-ma"))
    run = calls[0][cost_log.RUN_ENV]
    kept = json.loads(bucket.objects[f"costs/{prefix}/runs/{run}.json"])
    assert kept["requests"] == len(calls) + 1
    assert not (root / "towns" / "gloucester-ma" / "data" / "costs" / "runs").exists()


def test_a_store_that_cant_be_written_is_reported_without_amounts_and_the_run_goes_on(tmp_path, monkeypatch, capsys):
    root = make_root(tmp_path)
    (root / "towns" / "gloucester-ma" / "data").mkdir(exist_ok=True)
    prefix = cost_log.town_prefix(network.town_config(root, "gloucester-ma"), network.slug(root, "gloucester-ma"))
    line = {"at": STARTED.isoformat(), "kind": "summary", "key": "k", "doc": "d", "cost": 0.5, "run": "r"}
    bucket = FakePrivateBucket({f"costs/{prefix}/{MONTH}/{cost_log.run_name(STARTED)}.jsonl": json.dumps(line) + "\n"})
    bucket.put_object = lambda **kw: (_ for _ in ()).throw(RuntimeError("down"))
    assert network.run_costs(root, "gloucester-ma", "r", STARTED, STARTED + timedelta(minutes=3), client=bucket) is None
    out = capsys.readouterr().out
    assert "::warning::gloucester-ma: the run's costs weren't kept" in out and "$" not in out


def test_a_run_that_only_builds_keeps_no_costs(tmp_path, steps):  # noqa: F811
    root = make_root(tmp_path)
    network.run_town(root, "gloucester-ma", fetch=False, deploy=False, reports=None)
    assert not (root / "towns" / "gloucester-ma" / "data" / "costs" / "runs").exists()
    assert os.environ.get(cost_log.RUN_ENV) is None


def test_a_run_that_logged_nothing_keeps_no_record(tmp_path):
    store = cost_log.LocalStore(tmp_path)
    assert cost_log.save_run(store, "r", STARTED, STARTED + timedelta(minutes=1)) is None
    assert not (tmp_path / "costs" / "runs").exists()


def test_lines_still_only_in_this_machines_copy_count(tmp_path):
    """A step stopped, or an upload that failed: its copy waits on disk for the next run to upload it."""
    store = cost_log.BucketStore(FakePrivateBucket(), "b", "gloucester", tmp_path)
    copy = tmp_path / "costs" / cost_log.PENDING / MONTH / f"{cost_log.run_name(STARTED)}.jsonl"
    copy.parent.mkdir(parents=True)
    copy.write_text(json.dumps({"at": STARTED.isoformat(), "kind": "summary", "key": "k", "doc": "d", "cost": 0.5,
                                "run": "r"}) + "\n")
    assert cost_log.save_run(store, "r", STARTED, STARTED + timedelta(minutes=1))["requests"] == 1


def test_a_count_given_in_parts_is_kept_by_part():
    entries = [{"kind": "summary", "cost": 0.5, "run": "r",
                "usage": {"input_tokens": 3, "cache_creation": {"ephemeral_5m_input_tokens": 7}}}]
    usage = cost_log.run_usage(entries, "r")
    assert usage["input_tokens"] == 3 and usage["cache_creation.ephemeral_5m_input_tokens"] == 7


def test_a_runs_costs_are_kept_when_it_stops_on_an_error(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    kept = []
    monkeypatch.setattr(network, "town_run", lambda *a: (_ for _ in ()).throw(RuntimeError("stopped")))
    monkeypatch.setattr(network, "run_costs", lambda *a, **kw: kept.append(a))
    with pytest.raises(RuntimeError):
        network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert len(kept) == 1


def test_the_run_record_names_the_run_its_costs_are_kept_by(tmp_path, monkeypatch):
    calls = spending(monkeypatch)
    root = make_root(tmp_path)
    result = network.run_town(root, "gloucester-ma", fetch=True, deploy=False, reports=None)
    assert result["run"] == calls[0][cost_log.RUN_ENV]
    data = root / "towns" / "gloucester-ma" / "data"
    assert (data / "costs" / "runs" / f"{result['run']}.json").exists()
