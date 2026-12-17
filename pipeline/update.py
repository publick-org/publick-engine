"""Fetch a town's new data from every source, in order.

Each source runs in its own process, as its own command would, so one that
fails or hangs doesn't stop the others. A failed source is reported and the
run goes on; only a step marked required (the 311 scorecard) fails the run.
Nothing is committed: the caller commits data/ afterwards.

This is the list of sources a town's daily update runs. The engine's
town.yml runs the same steps one by one (tests/test_update.py keeps the two
in step), and the network workflow runs this command for each town.

A figure source with a rhythm (pipeline/rhythms.py: the tax bill, budget,
school figures, unemployment, housing) is checked only when it's due, weekly
or monthly by how often it publishes; --force checks everything. Each step's
run of failures is kept in data/checks.json.

--dry-run reads the town's sources and keeps nothing (with --force, every
figure source, due or not): the steps that fetch run on a copy of the town's
config and data folders, made in a temporary folder (or in
--keep-copy's, which is kept), with none of the keys that write (the document
bucket's, the model's, the private store's, or anything named like a
credential). What they would save to the
document bucket stays in the copy. The steps that don't fetch from a source
are left out: the summaries and the digest's subject (the model), moving
documents to the bucket, the 311 scorecard, and the officials check (a
browser, whose requests a request log can't see). With PUBLICK_REQUEST_LOG
set, every request is logged (pipeline/request_log.py). A dry run fails if
any of its steps did.

Usage:
    python -m pipeline.update [--town gloucester] [--sources all|meetings|figures|311]
                              [--step-timeout SECONDS] [--report report.json] [--force]
                              [--dry-run [--keep-copy FOLDER]]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import browser_checks, cost_log, meeting_sources, rhythms, source_311
from pipeline.config import DATA_DIR, DEFAULT_TOWN, NETWORK_ENV, TOWN_DIR, load_config, network_dir
from pipeline.deploy import MIRROR_SETTINGS, SETTINGS as SITES_SETTINGS
from pipeline.http import (
    ANSWERED_ENV, BROWSER_CHECK_HOLD_ENV, BROWSER_CHECKS_ENV, DOCUMENTS_MISSING, DOWNLOADS_FAILING, DRY_RUN_ENV, FAILED_SOURCES_ENV,
    FETCH_ERRORS_ENV, PLATFORMS_ENV, RATE_LIMITED_KIND, REFUSED_AS, parse_note,
)
from pipeline.network import FOLLOW_ON_STEPS, STATE_DIR_ENV, STATES
from pipeline.request_log import STEP_ENV


@dataclass(frozen=True)
class Source:
    name: str
    module: str
    # "meetings", "figures" (the indicators: tax, budget, schools, unemployment, housing, permits), or "311".
    # --sources picks them (GROUPS): "meetings" is everything but 311, and "figures" the indicators alone,
    # which are quick, for a run that only needs a town's figures refreshed.
    group: str
    args: tuple[str, ...] = ()
    # A required step failing fails the run; any other failure is a warning.
    required: bool = False
    # Keys only this step is given. Every other step runs without them.
    secrets: tuple[str, ...] = ()
    # The config table the step reads, or the tables of which it reads whichever the town has. A town
    # without it skips the step without starting it.
    table: str | tuple[str, ...] | None = None
    # Whether --dry-run runs it: a step that only reads the town's sources and writes only its data folder.
    # A new step is left out of dry runs until it's checked to be one.
    dry_run: bool = False

    def tables(self) -> tuple[str, ...]:
        return (self.table,) if isinstance(self.table, str) else self.table or ()


# The document bucket's keys (pipeline/documents.py), for the steps that save or read agendas and minutes,
# and the 311 steps, which save the requests and scorecard there (pipeline/bucket_data.py).
STORAGE = ("STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY", "STORAGE_SESSION_TOKEN")
# The private store's, where the summaries' costs are kept, and the network's budget for them
# (pipeline/cost_log.py): for the summaries alone.
COSTS = (*cost_log.PRIVATE_KEYS, *cost_log.BUDGET_KEYS)
# The sites buckets' (pipeline/deploy.py): no step here publishes, so none is given them.
SITES = (*SITES_SETTINGS, *MIRROR_SETTINGS)

SOURCES = [
    Source("Fetch meetings", "pipeline.fetch_meetings", "meetings", secrets=STORAGE, table="meetings", dry_run=True),
    # Minutes from the Archive Center ([archive]), or linked from Agenda Center, CivicClerk, Legistar, PrimeGov and file list
    # meetings ([meetings]); the step does nothing for a town with none of them.
    Source("Fetch minutes", "pipeline.fetch_minutes", "meetings", secrets=STORAGE, table="meetings", dry_run=True),
    # Each meeting source with a reader of its own (pipeline/meeting_sources.py), in its order there.
    *(Source(s.step, s.module, "meetings", secrets=STORAGE, table=s.table, dry_run=True)
      for s in meeting_sources.READERS),
    # A council's roll call votes from the city website's feed, placed at the meetings its notices reader recorded
    # (pipeline/fetch_drupal_votes.py): after the readers, for that reader's meetings.
    Source("Fetch council roll calls", "pipeline.fetch_drupal_votes", "meetings", table="drupal_votes", dry_run=True),
    Source("Summarize agendas", "pipeline.summarize", "meetings", secrets=("ANTHROPIC_API_KEY", *STORAGE, *COSTS),
           table="summaries"),
    # The weekly digest's subject and top story, from the summaries just made (pipeline/digest_subject.py): only
    # between an issue's Saturday build and its Sunday send, for a town whose digest is emailed.
    Source("Write digest subject", "pipeline.digest_subject", "meetings",
           secrets=("ANTHROPIC_API_KEY", *cost_log.PRIVATE_KEYS),
           table="digest"),
    Source("Fetch tax bill", "pipeline.fetch_finance", "figures", table="finance", dry_run=True),
    Source("Fetch unemployment", "pipeline.fetch_labor", "figures", secrets=("BLS_API_KEY",), table="labor", dry_run=True),
    Source("Fetch school figures", "pipeline.fetch_schools", "figures", table="schools", dry_run=True),
    Source("Fetch budget figures", "pipeline.fetch_budget", "figures", table="finance", dry_run=True),
    Source("Fetch housing figures", "pipeline.fetch_housing", "figures", table="housing", dry_run=True),
    # Whether the town is a city or a town, from the place [housing] names: once, when not yet recorded.
    Source("Fetch place", "pipeline.fetch_place", "figures", table="housing", dry_run=True),
    # Council districts beside the wards, from the boundary file [officials.districts] names: monthly at most,
    # before the address ranges, which give each address its district too.
    Source("Fetch council districts", "pipeline.fetch_districts", "figures", table="officials", dry_run=True),
    # The address box's house number ranges, each given its ward: when the Census Bureau publishes a
    # new year, or the ward file changes; a town without ward seats skips it.
    Source("Fetch address ranges", "pipeline.fetch_addresses", "figures", table="officials", dry_run=True),
    Source("Fetch building permits", "pipeline.fetch_permits", "figures", table="permits", dry_run=True),
    # Each body's members looked for on its own page, weekly: what doesn't match goes to the network's issue.
    Source("Check officials", "pipeline.check_officials", "meetings", table="officials"),
    Source("Move saved documents to storage", "pipeline.documents", "meetings", args=("upload",), secrets=STORAGE),
    # The town's private record of matters, from its agendas and minutes (pipeline/matters.py): its own caps, and its
    # record in the private store; the archive's documents are read from its public address. It writes nothing the
    # data commit takes, so town.yml runs it after that commit.
    Source("Keep matters record", "pipeline.matters", "meetings",
           secrets=("ANTHROPIC_API_KEY", *cost_log.PRIVATE_KEYS, *cost_log.MATTERS_CAP_KEYS), table="matters"),
    Source("Fetch 311 requests", "pipeline.fetch_311", "311", secrets=STORAGE, table="seeclickfix", dry_run=True),
    # A town's 311 requests from its Socrata open data portal, instead of SeeClickFix.
    Source("Fetch 311 requests from an open data portal", "pipeline.fetch_socrata_311", "311", secrets=STORAGE,
           table="socrata_311", dry_run=True),
    # Or from its CKAN open data portal.
    Source("Fetch 311 requests from a CKAN portal", "pipeline.fetch_ckan_311", "311", secrets=STORAGE,
           table="ckan_311", dry_run=True),
    Source("Compute 311 scorecard", "pipeline.compute_311", "311", required=True, secrets=STORAGE,
           table=source_311.TABLES),
]

GROUPS = {"all": ("meetings", "figures", "311"), "meetings": ("meetings", "figures"), "figures": ("figures",),
          "311": ("311",)}
# Not a key, but it lets a step use the job's own AWS credentials for the document bucket (pipeline/documents.py):
# given with the bucket's keys, and to no other step.
STORAGE_SETTING = "STORAGE_CREDENTIALS"
SECRETS = {key for source in SOURCES for key in source.secrets} | set(SITES) | {STORAGE_SETTING}
# The only keys a dry run's steps are given, each still only to its own step: they read, and write nowhere.
DRY_RUN_KEYS = ("BLS_API_KEY",)
# In a dry run, any other variable named like a credential is left out too, whoever set it (a token, a cloud
# provider's keys), not only the steps' own keys.
CREDENTIAL = re.compile(r"(^AWS_|_KEY$|_KEY_ID$|_TOKEN$|_SECRET$|_PASSWORD$)")


def command(source: Source, town: str) -> list[str]:
    return [sys.executable, "-m", source.module, *source.args, "--town", town]


def step_env(source: Source, dry_run: bool = False) -> dict:
    """The environment for one step: everything but the keys other steps are given, and in a dry run
    only those that read."""
    if not dry_run:
        own = set(source.secrets) | ({STORAGE_SETTING} if STORAGE[0] in source.secrets else set())
        return {k: v for k, v in os.environ.items() if k not in SECRETS or k in own}
    given = [k for k in source.secrets if k in DRY_RUN_KEYS]
    return {k: v for k, v in os.environ.items() if (k not in SECRETS and not CREDENTIAL.search(k)) or k in given}


# The addresses a step's browser-check error names; the rest are counted (all are in browser_check).
SHOWN_CHECKS = 3
# The failed requests a failed step's result keeps (fetch_errors), the last ones.
KEPT_FETCH_ERRORS = 5


def fetch_errors(path: Path) -> list[dict]:
    """The requests a step noted as failed (pipeline/http.py note_fetch_error()), in order."""
    found = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        kind, status, url = (line.split("\t") + ["", ""])[:3]
        if kind:
            found.append({"kind": kind, "status": int(status) if status.isdigit() else None, "url": url})
    return found


def noted_sources(path: Path) -> list[dict]:
    """The sources a step noted as failed (pipeline/http.py note_failed_source()), each once, in order, with its
    kind of error and HTTP status."""
    found: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        table, name, kind, status = (line.split("\t") + ["", "", ""])[:4]
        if table:
            found.setdefault(f"{table}\t{name}", {"table": table, "name": name, "kind": kind or "reader_error",
                                                    "status": int(status) if status.isdigit() else None})
    return list(found.values())


def error_kind(timed_out: bool, checked: list[str], failed: list[dict],
               blocked: list[str] = (), sources: list[dict] = (),
               rate_limited: list[str] = ()) -> tuple[str, int | None]:
    """A failed step's kind of error, for the daily alert's causes (pipeline/alerts.py KINDS), and its HTTP
    status if any: a browser check it met, else a network block, else a host that asked for no requests for longer
    than a reader waits (pipeline/http.py RATE_LIMITED_KIND), else its timeout, else the last request that
    failed, else the kind a source it couldn't read noted (sources: documents_missing, downloads_failing), else reader_error (it
    stopped without a failed request: most often a page it couldn't parse)."""
    for kind, met in ((browser_checks.FIELD, checked), (browser_checks.BLOCK_FIELD, blocked),
                      (RATE_LIMITED_KIND, rate_limited)):
        found = [e for e in failed if e["kind"] == kind]
        if met or found:
            return kind, (found[-1]["status"] if found else None)
    if timed_out:
        return "timeout", None
    if failed:
        return failed[-1]["kind"], failed[-1]["status"]
    # A source whose documents went missing (it still lists meetings), or whose files stopped downloading, has that
    # kind of its own; any other noted source's kind is its failed request's, said above.
    for kind in (DOCUMENTS_MISSING, DOWNLOADS_FAILING):
        if any(n.get("kind") == kind for n in sources):
            return kind, None
    return "reader_error", None


def descendants(pid: int) -> list[int]:
    """The processes a process started, and theirs, from /proc (Linux, where the workers run); [] elsewhere."""
    parents: dict[int, list[int]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        parents.setdefault(int(fields[1]), []).append(int(stat.parent.name))
    found, todo = [], [pid]
    while todo:
        for child in parents.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


def signal_each(pids: list[int], sig: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def hold_children(pid: int) -> list[int]:
    """A pidfd for each process under pid, each stopped (SIGSTOP) through it; [] where pidfds aren't had (not
    Linux)."""
    held = []
    for child in descendants(pid):
        try:
            fd = os.pidfd_open(child)
        except (AttributeError, OSError):
            continue
        held.append(fd)
        pidfd_signal(fd, signal.SIGSTOP)
    return held


def pidfd_signal(fd: int, sig: int) -> None:
    try:
        signal.pidfd_send_signal(fd, sig)
    except (AttributeError, OSError):
        pass


# The most of its grace a step is given to save what it has when the run itself is stopped (an exception while it
# runs: Ctrl-C, or a worker's SIGTERM as pipeline/document_archive.py raises it), not at its own time: a stopped
# worker is killed soon after, and the run has its own saving to do after the step's.
STOPPED_GRACE = 30


def run_alone(cmd: list[str], env: dict, timeout: float | None, grace: float = 0.0) -> tuple[int | None, bool]:
    """Run a step's command: (its exit status, whether it was stopped at `timeout`). A step stopped is stopped with
    every process it started, so no child of it (a vendor gate's acquire still waiting for a turn, pipeline/http.py
    VendorGate) goes on to take a turn for a step that's gone. It stays in the run's process group, so a worker that
    stops the run stops it too. With a grace, the step is first asked to stop (SIGTERM) and given that many seconds
    to save what it has (a listing pass's step, pipeline/archive_listing.py step_main) before it's killed."""
    process = subprocess.Popen(cmd, env=env)
    try:
        return process.wait(timeout=timeout), False
    except subprocess.TimeoutExpired:
        ended = False
        if grace > 0:
            # Its children held where they are (none takes a turn while it saves), by pidfd, so none is signalled
            # under an id freed and given to another process while the step unwinds; and the step asked to stop.
            held = hold_children(process.pid)
            try:
                process.terminate()
                try:
                    process.wait(timeout=grace)
                    ended = True
                except subprocess.TimeoutExpired:
                    pass
            except BaseException:
                # The run itself stopped while the step saves: up to STOPPED_GRACE more to finish, then it's killed,
                # and its held children with it (below), before the stop goes on.
                try:
                    process.wait(timeout=STOPPED_GRACE)
                except subprocess.TimeoutExpired:
                    pass
                process.kill()
                process.wait()
                raise
            finally:
                for fd in held:
                    pidfd_signal(fd, signal.SIGKILL)
                    os.close(fd)
        if ended:
            # Gone, and its id may be another's by now. A child it started after its children were held and left
            # running isn't found: a step given a grace (a listing step, a dry run) starts none of its own.
            return None, True
        # Stopped first, the step and then each process found under it, until none new is found, so none can start
        # another before all are killed.
        stopped = [process.pid]
        signal_each(stopped, signal.SIGSTOP)
        for _ in range(10):
            new = [p for p in descendants(process.pid) if p not in stopped]
            if not new:
                break
            signal_each(new, signal.SIGSTOP)
            stopped += new
        signal_each(stopped, signal.SIGKILL)
        process.wait()
        return None, True
    except BaseException:
        # As subprocess.run: a step interrupted (Ctrl-C, the run's own stop) is stopped, not left running. One with a
        # grace is asked to stop first, as at its time, and given up to STOPPED_GRACE of it to save what it has: a
        # worker's stop reaches the whole process group, so it's most likely saving already.
        if grace > 0 and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=min(grace, STOPPED_GRACE))
            except subprocess.TimeoutExpired:
                pass
        process.kill()
        process.wait()
        raise


def run_step(source: Source, town: str, timeout: float | None, dry_run: dict | None = None,
             held: dict | None = None, grace: float = 0.0) -> dict:
    """Run one step. A browser check or network block it met (pipeline/http.py notes each) is its error, whether
    or not the reader stopped at it: the site is asked to let the project in, never worked around. The hosts in
    held (browser_checks.hold()) aren't asked: a request to one is noted as held, and is the step's error too. In a
    dry run, dry_run is what the step's environment adds (dry_run_env()). grace is run_alone()'s: the seconds a step
    out of time is given to save what it has, after timeout."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as folder:
        noted = Path(folder) / "browser-checks"
        failures = Path(folder) / "fetch-errors"
        seen = Path(folder) / "platforms"
        answered_file = Path(folder) / "answered"
        sources_file = Path(folder) / "failed-sources"
        env = {**step_env(source, dry_run is not None), **(dry_run or {}), "TOWN": town, STEP_ENV: source.name,
               BROWSER_CHECKS_ENV: str(noted), FETCH_ERRORS_ENV: str(failures), PLATFORMS_ENV: str(seen),
               ANSWERED_ENV: str(answered_file), FAILED_SOURCES_ENV: str(sources_file),
               **({BROWSER_CHECK_HOLD_ENV: json.dumps(held)} if held else {})}
        timed_out = False
        code, timed_out = run_alone(command(source, town), env, timeout, grace)
        error = (f"stopped after {timeout:g} seconds" if timed_out
                 else None if code == 0 else f"exited with status {code}")
        lines = set(noted.read_text(encoding="utf-8").splitlines()) - {""} if noted.exists() else set()
        answered = sorted(set(answered_file.read_text(encoding="utf-8").splitlines()) - {""}
                          if answered_file.exists() else set())
        failed = fetch_errors(failures)
        failed_sources = noted_sources(sources_file)
        # The platform each host's pages showed (pipeline/platforms.py), the last noted for each.
        platforms = dict(line.split("\t", 1) for line in seen.read_text(encoding="utf-8").splitlines()
                         if "\t" in line) if seen.exists() else {}
    # Each kind of refusal (browser_checks.FIELDS) the step met, by address. A request to a host held back since an
    # earlier run's (pipeline/browser_checks.py) is noted as held: one of the step's refusals all the same.
    refused: dict[str, dict[str, list[str]]] = {}
    for kind, held_note, where in sorted(parse_note(line) for line in lines):
        if kind == browser_checks.BLOCK_FIELD and not held_note and urlsplit(where).hostname in answered:
            # A host that answered the step's other requests normally refused only this one: its owner's own rule
            # for a path (a private file) more likely than a network refusing readers. The reader deals with it.
            continue
        found = refused.setdefault(kind, {"met": [], "held": []})
        found["met"].append(where)
        if held_note:
            found["held"].append(where)
    fields = {}
    # A host that asked for no requests for longer than a reader waits (pipeline/http.py RATE_LIMITED_KIND) is the
    # step's error too, said after its screening; unlike a screening, it's not kept in checks.json, so the next run
    # asks the host as usual.
    for kind in (RATE_LIMITED_KIND, *reversed(browser_checks.FIELDS)):
        if kind not in refused:
            continue
        met = sorted(set(refused[kind]["met"]))
        shown = ", ".join(met[:SHOWN_CHECKS]) + (f" and {len(met) - SHOWN_CHECKS} more" if len(met) > SHOWN_CHECKS else "")
        error = f"{REFUSED_AS[kind]}: {shown}" + (f"; {error}" if error else "")
        fields[kind] = met
        if refused[kind]["held"]:
            fields[f"{kind}_held"] = sorted(set(refused[kind]["held"]))
    checked = fields.get(browser_checks.FIELD, [])
    result = {"name": source.name, "ok": error is None, "required": source.required, "error": error,
              "seconds": round(time.monotonic() - started, 1), **dict(sorted(fields.items())),
              # The hosts that answered normally, which a refusal met elsewhere on them doesn't hold back.
              **({"answered": answered} if fields and answered else {}),
              **({"platforms": platforms} if platforms else {})}
    if error:
        kind, status = error_kind(timed_out, checked, failed, fields.get(browser_checks.BLOCK_FIELD, []),
                                  failed_sources, fields.get(RATE_LIMITED_KIND, []))
        result.update(error_kind=kind, error_status=status)
        if failed:
            result["fetch_errors"] = failed[-KEPT_FETCH_ERRORS:]
        if failed_sources:
            # The sources the step couldn't read, by config table: what the daily alert names as the cause.
            result["failed_sources"] = failed_sources
    return result


def copy_town(town_dir: Path, into: Path) -> Path:
    """The town's config and data folders, copied into a folder of the same name for a dry run to work in."""
    copy = into / town_dir.name
    for part in ("config", "data"):
        if (town_dir / part).is_dir():
            # Links copied as what they point to, so no write in the copy can reach the town's own files.
            shutil.copytree(town_dir / part, copy / part)
    return copy


def dry_run_env(town_dir: Path, copy: Path) -> dict:
    """What a dry run's steps add to their environment: the copy as the town's folder, still in the town's
    network (its shared settings and statewide sources, as pipeline.network gives a town), and the dry run's
    flag, so nothing is saved to the document bucket."""
    network = network_dir(town_dir)
    env = {"PUBLICK_TOWN_DIR": str(copy), DRY_RUN_ENV: "1"}
    if network:
        env[NETWORK_ENV] = str(network)
        if (network / STATES).is_dir():
            env[STATE_DIR_ENV] = str(network / STATES)
    return env


def run(town: str, sources: str = "all", timeout: float | None = None, config: dict | None = None,
        data_dir: Path | None = None, force: bool = False, now: datetime | None = None,
        dry_run: dict | None = None, only: tuple[str, ...] = ()) -> dict:
    """Run the town's update steps. With its config and data folder, figure steps that aren't due are
    skipped, and each step's result is added to data/checks.json. In a dry run, dry_run is what each step's
    environment adds (dry_run_env()), data_dir is the copy's, and the steps a dry run leaves out aren't run. With
    `only`, just the steps so named run (a step put off because its vendor was busy, run again later): the result's
    sources is then "steps", a run that fetched only some."""
    unknown = sorted(set(only) - {s.name for s in SOURCES})
    if unknown:
        raise ValueError(f"no update step named {', '.join(unknown)}")
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    now = now or datetime.now(timezone.utc)
    by_step = {r.step: r for r in rhythms.for_town(config)} if config is not None else {}
    # Hosts that answered a recent run with a browser check or a network block aren't asked again until their weekly
    # check (pipeline/browser_checks.py); a dry run asks them all the same.
    checks = rhythms.load_checks(data_dir) if data_dir is not None else {}
    held = browser_checks.hold(checks, now, town) if dry_run is None else {}
    steps = []
    for source in (s for s in SOURCES if s.group in GROUPS[sources] and (dry_run is None or s.dry_run)
                   and (not only or s.name in only)):
        rhythm = by_step.get(source.name)
        cadence = rhythm.cadence if rhythm else "continuous"
        fetched = [s for s in steps if s["name"] not in FOLLOW_ON_STEPS]
        if (only and source.name in FOLLOW_ON_STEPS and fetched
                and all(s.get("error_kind") == "vendor_busy" for s in fetched)):
            # A run of named steps whose every other step found its vendor busy fetched nothing to summarize: its
            # follow-on steps aren't run, nor do they spend the run's share of the summaries' allowance.
            steps.append({"name": source.name, "ok": True, "required": source.required, "error": None, "seconds": 0,
                          "cadence": cadence, "skipped": "nothing fetched: its vendor was busy"})
            continue
        if config is not None and source.tables() and not any(t in config for t in source.tables()):
            # The town doesn't have this source (most towns have no 311, permits file, or Drive folders).
            steps.append({"name": source.name, "ok": True, "required": source.required, "error": None, "seconds": 0,
                          "cadence": cadence, "unconfigured": True,
                          "skipped": f"no {' or '.join(f'[{t}]' for t in source.tables())} in the config"})
            continue
        if rhythm and data_dir is not None and not force:
            due, why = rhythms.due(rhythm, data_dir, now)
            if not due:
                print(f"{source.name}: skipped, {why}.", flush=True)
                steps.append({"name": source.name, "ok": True, "required": source.required, "error": None,
                              "seconds": 0, "cadence": cadence, "skipped": why})
                continue
        print(f"::group::{source.name}", flush=True)
        step = {**run_step(source, town, timeout, dry_run, held), "cadence": cadence}
        print("::endgroup::", flush=True)
        if not step["ok"]:
            level = "error" if source.required else "warning"
            print(f"::{level}::{town}: {source.name} {step['error']}", flush=True)
        steps.append(step)
    if data_dir is not None:
        rhythms.record_checks(data_dir, steps, started, held, {s.name for s in SOURCES})
    # A dry run is for seeing what each source answers, and none of its steps is required: it fails if any did.
    ok = all(s["ok"] for s in steps if s["required"] or dry_run is not None)
    return {"town": town, "sources": "steps" if only else sources, "started_at": started, "ok": ok, "steps": steps,
            **({"dry_run": True} if dry_run is not None else {})}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--sources", choices=list(GROUPS), default="all")
    parser.add_argument("--step-timeout", type=float, help="seconds before a step is stopped (default: no limit)")
    parser.add_argument("--report", type=Path, help="write each step's result to this JSON file")
    parser.add_argument("--force", action="store_true", help="check every figure source, due or not")
    parser.add_argument("--step", action="append", default=[], metavar="NAME",
                        help="run only this step (by its name, as a report lists it); repeatable")
    parser.add_argument("--data", type=Path, help="the town's data folder (default: data/ in the town's folder)")
    parser.add_argument("--dry-run", action="store_true",
                        help="fetch on a copy of the town's folder, saving nothing (see above)")
    parser.add_argument("--keep-copy", type=Path, metavar="FOLDER",
                        help="with --dry-run, make the copy in this folder and keep it")
    args = parser.parse_args()
    if not args.town:
        raise SystemExit("Pass --town or set TOWN.")
    if args.dry_run and args.data:
        raise SystemExit("--dry-run copies the town's own data folder: leave out --data.")
    if args.keep_copy and not args.dry_run:
        raise SystemExit("--keep-copy goes with --dry-run.")
    config = load_config(args.town)
    if args.dry_run:
        if args.keep_copy and (args.keep_copy / TOWN_DIR.name).exists():
            raise SystemExit(f"{args.keep_copy / TOWN_DIR.name} already exists.")
        with tempfile.TemporaryDirectory() as folder:
            copy = copy_town(TOWN_DIR, args.keep_copy or Path(folder))
            result = run(args.town, args.sources, args.step_timeout, config=config, data_dir=copy / "data",
                         force=args.force, dry_run=dry_run_env(TOWN_DIR, copy), only=tuple(args.step))
    else:
        result = run(args.town, args.sources, args.step_timeout, config=config, data_dir=args.data or DATA_DIR,
                     force=args.force, only=tuple(args.step))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    failed = [s["name"] for s in result["steps"] if not s["ok"]]
    skipped = [s["name"] for s in result["steps"] if s.get("skipped")]
    print(f"{args.town}: {len(result['steps']) - len(failed)} of {len(result['steps'])} steps succeeded"
          + (f" ({len(skipped)} not due)" if skipped else "") + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
