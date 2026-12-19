"""Run many towns from one repository: the network's daily update, build, and deploy.

The network repository holds each town in its own folder, laid out as a town
repository is (config/, data/, site/static/), and the settings its towns share
(pipeline/config.py):

  towns/gloucester-ma/config/gloucester.toml
  towns/gloucester-ma/data/...
  defaults/network.toml, defaults/states/ma.toml

plan picks the towns for one run and splits them into batches, printed as a
GitHub Actions matrix. The batches are balanced by how long each town's last
fetching run took, so the slow towns (a long 311 history) don't all land in
one job. run takes one batch and, for each town in turn, fetches
new data (pipeline.update), checks its freshness, builds the site, checks it
(site_checks/; with --sample-checks, the browser checks run on a sample of
pages, as the daily runs do), and publishes it (pipeline.deploy). Every step runs in its own
process, so one town's failure never stops the next. A run that fetches also
writes its result to the town's data/run.json, committed with the data, which
the network's status page reads; one that publishes without fetching (a push,
a rebuild) records that it did in the same file. report writes one table of every town in the
run, and a line counting the agenda item actions the fact check took away in its towns. A run that fetches doesn't fail when a town does: behind lists the towns
without a good update (published, with fresh data) in the last day or so, and
those whose figure checks keep failing, or whose run counted many listings filed anew by their
title or agenda item actions going wrong (filed_by_title(), agenda_actions()), or document libraries whose names
aren't read, pages or folders not read, or boards failing (library_names()), or whose governing body matches no
board in its listings (pipeline/governing_check.py), or whose last address alerts send failed or is overdue
(alerts_send_problem()), for the one daily alert, above
which pipeline/alerts.py groups them by cause ("What broke"); alerts prints those causes, or with --json every one,
new and worse marked. A town held up only by a vendor that refuses the reader for every town on it, kept in the
network's vendor-blocks.toml (VENDOR_BLOCKS), is listed apart, under "Blocked by a vendor, waiting", and not in the
table: the issue closes when no other town needs attention. A run that only builds, as for a pull request, fails if
any town does.

run --collect is the end of a daily job: a town whose fetch sent its summaries
and translations as one batch (pipeline.summarize, PUBLICK_SUMMARY_BATCH) has
them collected, and whatever summary the batch didn't make sent one at a time,
then is built, checked, and published again with them. Collecting may send the
town's next batch, with the reviews of the translations it saved and the
translations of the summaries it saved; that one is collected later in the job
or by the town's next run. A town with no batch waiting is left as it is. With
--ready, between the job's towns, only a batch already ended is collected; one
still running is left for later, and the town isn't built again.

canaries picks the fewest towns that between them have every state, every
config table, every kind of meeting source, and every runner ([runs]) the
network's towns have: the
towns whose every page an engine update's pull request checks, beside a
rotating sample of the rest checked on a sample of their pages (publick.org's
network.yml), so the run's time grows with the kinds of town, not their number.
They are also the towns a publish
(plan --engine-canaries) of an engine moved to a newer release, or of a change
to the daily worker, publishes at once: every other town takes it at its next
daily run. With --sample, such a plan adds a rotating sample of the other towns
(sample()): the check of an engine move's pull request builds the canaries and
those, and each move's turn takes the next slice of them, so every town is
checked within a bounded number of moves.

budget splits what's left of the month's summary budget among the towns in a
run, keeping back every other town's floor for the rest of the month. With the
private store's keys (PRIVATE_*), what's spent is one read: the network's total
for the month, which each town's run keeps up to date (pipeline/cost_log.py,
"The network's total"; network_spent fills it from the ledgers when it isn't
complete), and a town new to the store has its data/summary-costs.json imported
first, once, so the month's total carries on; without the keys, from each
town's data/summary-costs.json. The month's budget
comes from SUMMARY_BUDGET and SUMMARY_BUDGET_MONTH (secrets, so the run's log
never shows them), or --monthly. It prints each town's share for the run as a
fraction of the month's budget, and how much of the budget is used, as a
fraction: never an amount, since the run's log is public. (With --monthly, as
the network's workflow gave it before, the amounts too.)

ledgers checks each town's cost logs (pipeline/cost_log.py), from which its
ledger is made, against the costs its summary and translation files record
(pipeline.summarize ledger --check), and lists every difference; it changes
nothing, and fails if a town has one.

states fetches the statewide sources the network's towns use, once per state
for all of them, into states/ (for Massachusetts, the DLS exports, the
Subsidized Housing Inventory, and DESE's school figures: see
pipeline/states/ma/statewide.py); each town's steps read their rows from there. A
state's statewide checks that keep failing are listed by behind.

words joins every town's ordinary words (towns/*/data/words.txt, which each
town's summary step writes) into the network's, states/words.txt, once a day
before the towns run: every town's translation and fact checks read that one
file beside their own summaries, never another town's (translate.town_words()).

    python -m pipeline.network plan   [--root .] [--due-hours 12 | --slots 4 --slot N] [--towns a,b]
                                      [--changed FILE [--since COMMIT]] [--batch-size 4]
    python -m pipeline.network run    [--root .] --towns a,b [--fetch [--sources all|meetings|figures|311] [--step NAME ...] [--force] | --collect [--ready]]
                                      [--deploy] [--sample-checks] [--reports DIR]
    python -m pipeline.network report DIR
    python -m pipeline.network behind [--root .] [--hours 30] [--new-since FILE]
    python -m pipeline.network alerts [--root .] [--hours 30] [--json]
    python -m pipeline.network budget [--root .] [--monthly 50] --towns-in-run N
    python -m pipeline.network ledgers [--root .] [--towns a,b]
    python -m pipeline.network canaries [--root .]
    python -m pipeline.network build-inputs
    python -m pipeline.network words    [--root .]
    python -m pipeline.network states [--root .]

A daily run takes the towns that are due (--due-hours): those whose last run
that fetched all their data finished more than that many hours ago, or never
ran, oldest first. So a run that starts late, twice, or not at all does no harm: a
second start finds nothing due, and the next run makes up a missed one. (Towns
can also be spread over --slots runs a day by a stable hash of their folder
name.)
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import alerts, cost_log, data_format
from pipeline.config import ENGINE_DIR, LAYERS, NETWORK_ENV, read_config
from pipeline.deploy import MIRROR_SETTINGS, SETTINGS as SITES_SETTINGS
from pipeline.files import write_atomic
from pipeline.request_log import STEP_ENV

TOWNS = "towns"
# Statewide sources, fetched once per state for every town (states/<state>/), and the environment
# variable that tells a town's steps where they are (pipeline.states.ma.dls.STORE_ENV).
STATES = "states"
STATE_DIR_ENV = "PUBLICK_STATE_DIR"
# The states with statewide sources, and the module that fetches them (refresh(state_dir, configs, client, now)).
STATEWIDE = {"MA": "pipeline.states.ma.statewide"}
# A state's statewide checks count as failing, in the daily alert, after this many in a row.
STATE_FAILURES = 3
# What a town's build reads in the network's repository, the only changes that rebuild a town (changed_towns()):
# the engine version, the layers under defaults/ (a state's layer, defaults/states/<st>.toml, its towns alone; the
# rest every town), the town's own folder less its data/, and the daily worker that runs it on AWS Batch. Anything
# else, the workflows under .github/ among them, touches no town. build_inputs() gives the same list as paths for a
# workflow's `paths:` filter. A publish's plan (plan()'s engine_canaries) of an engine-version moved to a newer
# release, or of the daily worker (WORKER_FILES), takes the canaries alone: the other towns take the change at their
# next daily run.
ENGINE_FILE = "engine-version"
# The daily worker that runs a town on AWS Batch. Each daily job checks out the network's main as it starts, so a
# change to it reaches every town at that town's next daily run whether or not the town is published now.
WORKER_FILES = ("workers/daily-town.sh", "workers/daily_aws.py")
SHARED_FILES = (ENGINE_FILE, *WORKER_FILES)
SHARED_FOLDERS = (f"{LAYERS}/",)
STATE_LAYERS = f"{LAYERS}/states/"
# A town's config table that says only where and how the town's runs are done (the daily, recordings and archive
# runners), which no page reads: a change to it alone rebuilds nothing (config_builds()).
RUNS_TABLE = "runs"
# Seconds before one fetch step is stopped. fetch_311 spends up to 40 minutes
# on lookups by default (time_budget_seconds), so this leaves it room.
STEP_TIMEOUT = 3000
# Seconds for a town's build, checks, or publish.
BUILD_TIMEOUT = 1800
# The memory a town's browser checks need, in MiB: CHECK_BASE_MIB for pytest's controller and the site's server, and
# CHECK_WORKER_MIB for each worker (pytest-xdist), its own Chromium with axe. Two workers ran every check of an
# 800-page town in 3.5 GiB; Chromium takes more where there is more. Workers past what the memory holds crash or
# stall each other's browsers.
CHECK_BASE_MIB = 512
CHECK_WORKER_MIB = 1536
# The run's summary page: report writes one table for every town, so town steps don't write to it.
SUMMARY_ENV = "GITHUB_STEP_SUMMARY"
# A fetching run's result, in the town's data/, for the status page.
RUN_RECORD = "run.json"
# A run that publishes a town without fetching (a push, a rebuild) records it here, not in run.json, which only a
# fetching run writes: so the two kinds of run never write the same file (pipeline/town_data.py's writers).
PUBLISHED_RECORD = "published.json"
# Agendas waiting for a summary kept in that record; the rest are counted.
WAITING_KEPT = 10
# Hours without a good update before a town is listed as behind.
BEHIND_HOURS = 30
# Hours after a town's last full fetch before a daily run takes it again. More than the morning's
# starts span (the scheduler's, 09:05 to 14:05 UTC) and a run, so no town is taken twice in a morning;
# few enough that a fetch finished the evening before, up to 02:05 UTC (9 pm Eastern), is due again by
# the last start. At 18, a town fetched after 20:05 UTC missed the next morning's runs altogether.
DUE_HOURS = 12
# A town's expected time in a batch when it has no run record to go by, in seconds.
UNKNOWN_RUN_SECONDS = 30 * 60
# The part of the monthly summary budget older documents can't use, kept for new ones.
NEW_DOCUMENTS_RESERVE = 0.2
# Each town's floor: the part of its even share of each day's budget (the monthly budget over the
# month's days and the network's towns) that's kept for it for every day left in the month, so no
# other town's spending, a launch's history or a big week of agendas, can take it.
TOWN_FLOOR_SHARE = 0.5
# Each town's summary costs by month, as pipeline.summarize makes them from its cost logs: in the private
# store, or else the town's data/ (pipeline/cost_log.py, which needs only the standard library, and boto3
# for the private store: the network's plan and report jobs run without the engine's other packages).
SUMMARY_LEDGER = cost_log.LEDGER
# Towns file each summary's cost under the month in their own time zone, so the budget's month is
# the network's (every town so far is Eastern), not UTC's, which starts a month 4 or 5 hours early.
NETWORK_TZ = ZoneInfo("America/New_York")


def town_dirs(root: Path) -> list[str]:
    """Every town folder under towns/ that has exactly one config file."""
    base = root / TOWNS
    return sorted(d.name for d in base.iterdir() if d.is_dir() and len(list((d / "config").glob("*.toml"))) == 1) \
        if base.is_dir() else []


def slug(root: Path, name: str) -> str:
    """The town's config name (towns/gloucester-ma/config/gloucester.toml -> gloucester)."""
    return next((root / TOWNS / name / "config").glob("*.toml")).stem


def slot(name: str, slots: int) -> int:
    """The run of the day a town belongs to; stable across runs and machines."""
    return int(hashlib.sha256(name.encode()).hexdigest(), 16) % slots


def build_inputs() -> list[str]:
    """The paths a town's build reads, as a workflow's `paths:` filter writes them (SHARED_FILES, SHARED_FOLDERS,
    a town's folder less its data/): a push or pull request that changes none of them has no town to build."""
    return [*SHARED_FILES, *(f"{folder}**" for folder in SHARED_FOLDERS), f"{TOWNS}/**", f"!{TOWNS}/*/data/**"]


def changed_towns(files: list[str], towns: list[str], states: dict[str, str] | None = None) -> list[str]:
    """Towns whose folders a change touched, less their data/; the towns of a state whose layer changed (states:
    each town's [town] state_abbr, lowercase; without it, every town); and every town if a file all of them read
    changed (SHARED_FILES, SHARED_FOLDERS). Any other file touches no town. Data commits aren't changes to rebuild
    for: they come from the daily run, which has already built and published the town."""
    touched = set()
    for f in files:
        parts = f.split("/")
        if f.startswith(STATE_LAYERS):
            if not f.endswith(".toml") or states is None:
                return towns
            touched.update(t for t in towns if states.get(t) == Path(f).stem)
        elif f in SHARED_FILES or f.startswith(SHARED_FOLDERS):
            return towns
        elif len(parts) >= 3 and parts[0] == TOWNS and parts[1] in towns and parts[2] != "data":
            touched.add(parts[1])
    return sorted(touched)


def release(version: str | None) -> tuple[int, ...] | None:
    """An engine release's version (v1.150.0) as numbers to compare; None for anything else (a branch, a commit)."""
    m = re.fullmatch(r"v(\d+(?:\.\d+)*)", (version or "").strip())
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def engine_moved_up(root: Path, since: str | None) -> bool:
    """Whether engine-version moved to a newer release since the commit since: False for one moved back, between
    things that aren't releases, or without the commit to compare with."""
    if not since:
        return False
    try:
        old = subprocess.run(["git", "-C", str(root), "show", f"{since}:{ENGINE_FILE}"], capture_output=True,
                             text=True, check=True).stdout
    except (subprocess.CalledProcessError, OSError):
        return False
    before, after = release(old), release(engine_version(root))
    return before is not None and after is not None and after > before


def config_builds(old: str, new: str) -> bool:
    """Whether a town's config changed in a way its build reads: anything but its [runs] table (RUNS_TABLE). A
    config either side can't read is taken as a change."""
    import tomllib
    try:
        before, after = tomllib.loads(old), tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        return True
    before.pop(RUNS_TABLE, None)
    after.pop(RUNS_TABLE, None)
    return before != after


def runs_only_changes(root: Path, files: list[str], since: str) -> set[str]:
    """The changed files that are a town's config, or a layer (defaults/network.toml, defaults/states/<st>.toml),
    changed in its [runs] table alone since the commit since (git must have it): they rebuild nothing, so moving
    every town's runs in the network's layer publishes none. A file that's new, deleted, or can't be read at either
    commit isn't one of them."""
    found = set()
    for f in files:
        parts = f.split("/")
        town_config = len(parts) == 4 and parts[0] == TOWNS and parts[2] == "config"
        if not ((town_config or f.startswith(SHARED_FOLDERS)) and f.endswith(".toml")):
            continue
        try:
            old = subprocess.run(["git", "-C", str(root), "show", f"{since}:{f}"], capture_output=True, text=True,
                                 check=True).stdout
            new = (root / f).read_text(encoding="utf-8")
        except (subprocess.CalledProcessError, OSError, UnicodeDecodeError):
            continue
        if not config_builds(old, new):
            found.add(f)
    return found


def town_state(root: Path, name: str) -> str:
    """The state a town's own file names ([town] state_abbr), lowercase: which state layer it takes."""
    import tomllib
    config = tomllib.loads(next((root / TOWNS / name / "config").glob("*.toml")).read_text(encoding="utf-8"))
    return config.get("town", {}).get("state_abbr", "").lower()


# Towns' run records read from the town data bucket at once, by network folder and town folder: read once a process.
_STORED_RECORDS: dict[str, dict[str, dict]] = {}
# A file that keeps those records for the rest of a job, when set (publick.org's network workflow's home job, whose
# steps each read every such town's): the first process to read them writes it, and the later ones read it rather
# than the bucket (stored_records()). Set it only in a job that writes no run record while it runs: a process that
# reads the file sees the records as they were when the first one read them.
RECORDS_FILE_ENV = "PUBLICK_RUN_RECORDS"
RECORDS_FILE_FORMAT = 1
# The towns kept in the bucket alone whose run record it couldn't give, by root: their folders were read instead.
_UNREAD_RECORDS: dict[str, set[str]] = {}
# The towns kept in their folders whose run record a newer engine saved (run_record()), with its file and formats.
_NEWER_RECORDS: dict[str, dict[str, str]] = {}
# The towns kept in the bucket alone whose last pull of a writer was refused for data a newer engine saved, and not
# since (pipeline/town_data.py's REFUSED), each file named with both formats, by network root.
_REFUSALS: dict[str, dict[str, list[str]]] = {}
# The towns due() left out of its plan for that (unread_records()), by network root.
_LEFT_OUT: dict[str, set[str]] = {}


def run_record(root: Path, name: str) -> dict:
    """The town's run record (data/run.json), or {} if it has none. A town kept in the town data bucket alone
    ([town_data] mode = "store") has it there, read with every other such town's the first time one is asked for
    (stored_records()); any other town has it in its folder, as git keeps it."""
    stored = stored_records(root)
    if name in stored:
        return stored[name]
    try:
        return folder_record(root / TOWNS / name / "data")
    except data_format.FormatError as e:
        # A newer engine's record: the town's alone, read as one that can't be read (unread_records()), never every
        # town's reader's to fail on.
        if name not in _UNREAD_RECORDS[str(root.resolve())]:
            warn(f"{name}'s run record can't be read by this engine: {e}")
            _UNREAD_RECORDS[str(root.resolve())].add(name)
            _NEWER_RECORDS.setdefault(str(root.resolve()), {})[name] = data_format.newer_text("run", e.found, e.known)
        return {}


def folder_record(data: Path) -> dict:
    """The run record in a town's data folder, with the publish recorded since its fetching run (with_published())."""
    record, published = (data / RUN_RECORD, data / PUBLISHED_RECORD)
    return with_published(data_format.load("run", record, {}),
                          json.loads(published.read_text()) if published.exists() else None)


def with_published(record: dict, published: dict | None) -> dict:
    """The fetching run's record with a later run's publish (published.json, written by republished()) in place of
    its build, checks, and publish, if that publish followed this fetching run and the record's own last publish (a
    collect's, republished()): one that followed an earlier fetching run is past. So a site fixed and published after a daily run that couldn't publish it isn't shown
    as not published, on the status page and in the daily alert, until the next daily run. When the town is next
    due is unchanged (full_fetch_at). Its last good update is the fetching run's time, not the publish's: a publish
    that fetched nothing (an engine's move, a push) puts up the same data again, so a town whose daily runs stop
    recording is still behind (behind())."""
    if not record or not published or not record.get("finished_at") or published.get("fetched_at") != record["finished_at"]:
        return record
    if record.get("published_at") and record["published_at"] >= published.get("published_at", ""):
        return record
    record = dict(record)
    record["steps"] = ([s for s in record.get("steps", []) if s["name"] not in PUBLISH_STEPS]
                       + [s for s in published.get("steps", []) if s["name"] in PUBLISH_STEPS])
    record["deployed"] = True
    record["ok"] = all(s["ok"] for s in record["steps"])
    record["published_at"] = published["published_at"]
    # The fetching run's seconds stay its own; the publishing run's are its own record's.
    record["published_seconds"] = published.get("seconds")
    record["published_engine"] = published.get("engine")
    if published.get("checked"):
        record["checked"] = published["checked"]
    # The publish that first put the town up.
    if published.get("launched_at") and not record.get("launched_at"):
        record["launched_at"] = published["launched_at"]
    # A correction fixed and published since is no longer listed.
    if "corrections" in published:
        record["corrections"] = published["corrections"]
    if good(record):
        record["last_good_at"] = record["finished_at"]
    return record


# The towns kept in the town data bucket alone, by network folder: read once a process, as their run records are.
_STORE_TOWNS: dict[str, dict[str, dict]] = {}


def store_towns(root: Path) -> dict[str, dict]:
    """The towns kept in the town data bucket alone ([town_data] mode = "store"), by folder, with their configs, read
    once a process (the plan, the alert and their readers each ask). A town whose config can't be read is left to its
    own job, which fails on it."""
    key = str(root.resolve())
    if key not in _STORE_TOWNS:
        _STORE_TOWNS[key] = read_store_towns(root)
    return _STORE_TOWNS[key]


def read_store_towns(root: Path) -> dict[str, dict]:
    found = {}
    for name in town_dirs(root):
        try:
            config = town_config(root, name)
        except (SystemExit, OSError, ValueError):
            continue
        if (config.get("town_data") or {}).get("mode") == "store":
            found[name] = config
    return found


def get_stored(root: Path, names: list[str]) -> dict:
    """Download the files named (paths under a town's data/) of every town kept in the town data bucket alone into
    its folder, as the writers' manifests list them, the towns in parallel with one client: for a network reader of
    a few files of every town (the word list, the recordings run's statuses), which reads the other towns' from
    their folders. No lock, and nothing else in the folders changed. Returns the files got, unlisted and missing,
    and the towns that couldn't be read, which the caller decides about; warnings go to stderr."""
    store_only = store_towns(root)
    out = {"towns": len(store_only), "got": 0, "unlisted": {}, "missing": {}, "failed": []}
    if not store_only:
        return out
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import redirect_stdout

    from pipeline import town_data
    try:
        if not os.environ.get("TOWN_DATA_BUCKET"):
            raise town_data.TownDataError("TOWN_DATA_BUCKET isn't set")
        client = town_data.make_client()
    except (town_data.TownDataError, ImportError) as e:
        warn(f"the town data bucket can't be reached ({e}): none of {len(store_only)} towns' files were read.")
        out["failed"] = sorted(store_only)
        return out

    def read(name: str) -> tuple[str, dict | str]:
        try:
            store = town_data.Store(store_only[name], client=client)
            # town_data's warnings are on stdout, where a command's output is: here, stderr.
            with redirect_stdout(sys.stderr):
                return name, town_data.get(store, root / TOWNS / name / "data", names)
        except (town_data.TownDataError, ValueError, OSError) as e:
            return name, str(e)

    with ThreadPoolExecutor(town_data.AT_ONCE) as pool:
        for name, result in pool.map(read, sorted(store_only)):
            if isinstance(result, str):
                warn(f"{name}: its files couldn't be read from the town data bucket: {result}")
                out["failed"].append(name)
                continue
            out["got"] += len(result["got"])
            for kind in ("unlisted", "missing"):
                if result[kind]:
                    out[kind][name] = result[kind]
    return out


def named(names: list[str], why: dict[str, str], shown: int = 5) -> str:
    """The first few of names, each with why it couldn't be read, where known, and how many more: a warning's length
    doesn't grow with the network."""
    text = "; ".join(f"{n} ({why[n]})" if n in why else n for n in names[:shown])
    return text + (f" and {len(names) - shown} more" if len(names) > shown else "")


def stored_records(root: Path) -> dict[str, dict]:
    """The run records of the towns kept in the town data bucket alone, by town folder, read in parallel, once a
    process: about three thousand small reads at a thousand towns (run.json, published.json and a refused pull's record).
    With RECORDS_FILE_ENV set, once a job: the first process keeps a reading with nothing missing in that file, and
    the later ones read it rather than the bucket. Its warnings go to stderr, as the readers' output
    is a matrix or an issue's body. A town whose config can't be read is left to its own job, which fails on it;
    a town whose record can't be read from the bucket (or every such town, without the bucket or its keys) is read
    from its folder, which may be old, with a warning."""
    key = str(root.resolve())
    if key in _STORED_RECORDS:
        return _STORED_RECORDS[key]
    _STORED_RECORDS[key] = records = {}
    _UNREAD_RECORDS[key] = unread = set()
    _REFUSALS[key] = refused = {}
    _NEWER_RECORDS[key] = {}
    store_only = store_towns(root)
    if not store_only:
        return records
    kept = kept_records(key, store_only)
    if kept is not None:
        records.update(kept["records"])
        refused.update(kept["refused"])
        return records
    if not os.environ.get("TOWN_DATA_BUCKET"):
        warn(f"{len(store_only)} towns keep their data in the town data bucket alone, and TOWN_DATA_BUCKET isn't "
             f"set: their run records are read from their folders, which may be old.")
        unread.update(store_only)
        return records
    # Imported only now: the network workflow's plan and home jobs run this module with few packages.
    from concurrent.futures import ThreadPoolExecutor

    from pipeline import town_data
    try:
        client = town_data.make_client()
    except (town_data.TownDataError, ImportError) as e:
        warn(f"the town data bucket can't be reached ({e}): {len(store_only)} towns' run records are read from "
             f"their folders, which may be old.")
        unread.update(store_only)
        return records

    unpublished, unrefused, why = [], [], {}
    # What a town's record, or its publish record, can raise as it's read: the bucket's answer (TownDataError), a body
    # that isn't JSON or a time that isn't one (ValueError), or a record of another shape (TypeError, KeyError,
    # AttributeError, as with_published() and full_fetch_at() read it), or one a newer engine wrote (FormatError). Each
    # is the town's alone: one bad record never stops the readers of every town. Anything else is a fault of this
    # code's, and raised.
    unreadable = (town_data.TownDataError, data_format.FormatError, ValueError, TypeError, KeyError, AttributeError)

    def reason(e: Exception) -> str:
        return f"{type(e).__name__}: {str(e)[:150]}"

    def refusal(name: str, store) -> list[str] | None:
        """The files the town's last refused pull named (town_data.REFUSED: it stays until that writer's next pull
        isn't refused), if it has one. One that can't be read is warned of, as the town's alone."""
        try:
            return town_data.refused_files(store)
        except unreadable as e:
            unrefused.append(name)
            why.setdefault(name, reason(e))
        return None

    def read(name: str) -> tuple[str, dict | None]:
        try:
            store = town_data.Store(store_only[name], client=client)
        except unreadable as e:
            why[name] = reason(e)
            return name, None
        found = read_record(name, store)
        newer = refusal(name, store)
        if newer:
            refused[name] = newer
        return found

    def read_record(name: str, store) -> tuple[str, dict | None]:
        try:
            body = store.get(store.key("data", RUN_RECORD))
            if not body:
                # No record: a town whose first fetch hasn't saved one (its daily manifest, if any, doesn't list it),
                # or a record lost (its manifest lists it), which isn't one to start over or leave out: read as unread.
                daily, _ = store.manifest("daily")
                if RUN_RECORD in ((daily or {}).get("files") or {}):
                    return name, None
                return name, {}
            record = data_format.parse("run", body, f"{name}'s {RUN_RECORD}")
            if not isinstance(record, dict):
                raise ValueError("not a run record")
            # What the plan reads of it (due()): a record it can't read is the town's alone, not the plan's.
            fetched = full_fetch_at(record)
            if fetched is not None:
                datetime.fromisoformat(fetched)
        except unreadable as e:
            why[name] = reason(e)
            return name, None
        # A later publish that can't be read leaves the fetching run's record, which says when the town is due.
        try:
            published = store.get(store.key("data", PUBLISHED_RECORD))
            published = json.loads(published) if published else None
            if published is not None and not isinstance(published, dict):
                raise ValueError("not a publish record")
            return name, with_published(record, published)
        except unreadable as e:
            unpublished.append(name)
            why[name] = reason(e)
            return name, record

    try:
        with ThreadPoolExecutor(town_data.AT_ONCE) as pool:
            found = dict(pool.map(read, sorted(store_only)))
    except BaseException:
        # A fault of this code's: raised, and nothing kept, so a later call reads again rather than finding none.
        _STORED_RECORDS.pop(key, None)
        _UNREAD_RECORDS.pop(key, None)
        _REFUSALS.pop(key, None)
        raise
    if unrefused:
        warn(f"{len(unrefused)} towns' refused pulls couldn't be read from the town data bucket, so the daily alert "
             f"may not say they're refused: {named(sorted(unrefused), why)}")
    if unpublished:
        warn(f"{len(unpublished)} towns' later publishes couldn't be read from the town data bucket, so their "
             f"daily runs' publishes are shown: {named(sorted(unpublished), why)}")
    failed = sorted(n for n, r in found.items() if r is None)
    if failed:
        warn(f"{len(failed)} of {len(found)} towns' run records couldn't be read from the town data bucket, so "
             f"they're read from their folders, which may be old: {named(failed, why)}")
    records.update({n: r for n, r in found.items() if r is not None})
    unread.update(failed)
    if not failed and not unpublished and not unrefused:
        # Only a reading with nothing missing is kept for the job's later processes: one with a town the bucket
        # couldn't give is read again by each, which may then get it.
        keep_records(key, store_only, records, refused)
    return records


def records_file_key(root_key: str, store_only: dict) -> dict:
    """What a records file (RECORDS_FILE_ENV) was read for: the network folder, the bucket, the job (its run, attempt,
    and name, where it's a GitHub Actions job), and the towns kept in the bucket alone. A file read for any other is
    not used."""
    job = "-".join(os.environ.get(v, "") for v in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"))
    return {"format": RECORDS_FILE_FORMAT, "root": root_key, "bucket": os.environ.get("TOWN_DATA_BUCKET", ""),
            "job": job, "towns": sorted(store_only)}


def kept_records(root_key: str, store_only: dict) -> dict | None:
    """The records and refusals an earlier process of this job read from the town data bucket (keep_records()), or
    None: no RECORDS_FILE_ENV, no file yet, or one read for another job, folder, bucket, or list of towns. A file that
    can't be read is warned of, and the bucket read again."""
    path = os.environ.get(RECORDS_FILE_ENV)
    if not path or not Path(path).exists():
        return None
    try:
        kept = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(kept, dict) or kept.get("key") != records_file_key(root_key, store_only):
            return None
        if not isinstance(kept.get("records"), dict) or not isinstance(kept.get("refused"), dict):
            raise ValueError("not a records file")
        return kept
    except (OSError, ValueError) as e:
        warn(f"the run records kept for this job ({path}) can't be read ({type(e).__name__}: {str(e)[:150]}): "
             f"they're read from the town data bucket again.")
        return None


def keep_records(root_key: str, store_only: dict, records: dict, refused: dict) -> None:
    """Write the records and refusals read from the town data bucket to RECORDS_FILE_ENV's file, if it's set, for the
    job's later processes (kept_records()). One that can't be written is a warning: they read the bucket again."""
    path = os.environ.get(RECORDS_FILE_ENV)
    if not path:
        return
    try:
        write_atomic(Path(path), json.dumps({"key": records_file_key(root_key, store_only), "records": records,
                                             "refused": refused}))
    except (OSError, TypeError, ValueError) as e:
        warn(f"the run records read from the town data bucket couldn't be kept for this job ({path}: "
             f"{type(e).__name__}): each later step reads them again.")


def refusals(root: Path) -> dict[str, list[str]]:
    """The towns kept in the town data bucket alone whose last pull of a writer was refused for data a newer engine
    saved, and not since (stored_records()): each file, with both formats."""
    stored_records(root)
    return _REFUSALS.get(str(root.resolve()), {})


def unread_records(root: Path) -> set[str]:
    """The towns kept in the town data bucket alone whose run record it couldn't give (stored_records())."""
    stored_records(root)
    return _UNREAD_RECORDS.get(str(root.resolve()), set())


def warn(text: str) -> None:
    print(f"::warning::{text}", file=sys.stderr)


def last_fetched(root: Path, name: str) -> str | None:
    """When the town's last run that fetched all its data finished (its run record), or None if none has."""
    record = run_record(root, name)
    return full_fetch_at(record) if record else None


def full_fetch_at(record: dict) -> str | None:
    """When the run record's town last had all its data fetched. A run that fetched only some of it (a
    meetings run for new recordings, a manual one) keeps the time of the full fetch before it: it
    doesn't put off the town's next daily one."""
    if "full_fetch_at" in record:
        return record["full_fetch_at"]
    # A record from before full_fetch_at: its run's, unless that run says it fetched only some sources.
    return record.get("finished_at") if (record.get("update") or {}).get("sources", "all") == "all" else None


def due(root: Path, towns: list[str], hours: float, at: datetime | None = None) -> list[str]:
    """The towns whose last full fetch finished more than `hours` ago, or that never had one, oldest first. A town
    kept in the town data bucket alone whose record it couldn't give isn't one: its folder has no record, or an old
    one, and it would be fetched again at every start until the bucket answers. Nor is such a town with no record yet:
    its first fetches haven't run."""
    at = at or datetime.now(timezone.utc)
    unknown = unread_records(root) & set(towns)
    _LEFT_OUT.setdefault(str(root.resolve()), set()).update(unknown)
    if unknown:
        warn(f"{len(unknown)} towns kept in the town data bucket alone aren't run: their run records couldn't be "
             f"read, so whether they're due isn't known: {', '.join(sorted(unknown)[:5])}"
             + (f" and {len(unknown) - 5} more" if len(unknown) > 5 else ""))
        towns = [t for t in towns if t not in unknown]
    # A town kept in the bucket alone that has no run record there yet hasn't had its first fetches, the only runs
    # that may start its data from empty: a daily run of it would be refused. Left out until they've run.
    store = store_towns(root)
    unstarted = sorted(t for t in towns if t in store and not run_record(root, t))
    if unstarted:
        print(f"::notice::{len(unstarted)} towns kept in the town data bucket alone haven't had their first fetches, "
              f"so they aren't run: {', '.join(unstarted[:5])}" + (f" and {len(unstarted) - 5} more"
                                                                   if len(unstarted) > 5 else ""), file=sys.stderr)
        towns = [t for t in towns if t not in unstarted]
    last = {t: last_fetched(root, t) for t in towns}
    # A town whose record in its folder this engine can't read (run_record()) is left out as one the bucket couldn't give.
    newer = unread_records(root) & set(towns) - unknown
    _LEFT_OUT[str(root.resolve())].update(newer)
    towns = [t for t in towns if t not in newer]
    waiting = [t for t in towns if not last[t] or datetime.fromisoformat(last[t]) <= at - timedelta(hours=hours)]
    return sorted(waiting, key=lambda t: (last[t] is not None, last[t] or ""))


def last_run_seconds(root: Path, name: str) -> float:
    """How long the town's last fetching run took (its run record), or UNKNOWN_RUN_SECONDS."""
    try:
        record = run_record(root, name)
        took = datetime.fromisoformat(record["finished_at"]) - datetime.fromisoformat(record["started_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return UNKNOWN_RUN_SECONDS
    return max(took.total_seconds(), 0.0)


def balance(towns: list[str], batch_size: int, seconds: dict[str, float]) -> list[list[str]]:
    """Split towns into as few batches of at most batch_size as they need, the longest town first into
    the batch with the least time so far. One job with every slow town took over two hours on
    2026-10-07, and its runner was lost with all four towns' work. Each batch keeps the towns' order,
    and the batches are in the order of their first town."""
    count = math.ceil(len(towns) / batch_size)
    batches: list[list[str]] = [[] for _ in range(count)]
    totals = [0.0] * count
    for town in sorted(towns, key=lambda t: -seconds[t]):
        i = min((i for i in range(count) if len(batches[i]) < batch_size), key=totals.__getitem__)
        batches[i].append(town)
        totals[i] += seconds[town]
    order = {t: i for i, t in enumerate(towns)}
    batches = [sorted(b, key=order.__getitem__) for b in batches]
    return sorted(batches, key=lambda b: order[b[0]])


def plan(root: Path, slots: int = 1, run_slot: int | None = None, only: list[str] | None = None,
         changed: list[str] | None = None, batch_size: int = 4, due_hours: float | None = None,
         at: datetime | None = None, since: str | None = None, engine_canaries: bool = False,
         sample_size: int = 0, sample_within: int | None = None, turn: int = 0) -> dict:
    _LEFT_OUT[str(root.resolve())] = set()
    towns = town_dirs(root)
    unknown = sorted(set(only or []) - set(towns))
    if unknown:
        raise SystemExit(f"No town folder with one config for: {', '.join(unknown)}")
    if only:
        towns = [t for t in towns if t in only]
    if changed is not None:
        if since:
            # A config or a layer changed in its [runs] table alone: where towns run, not what they build.
            runs_only = runs_only_changes(root, changed, since)
            changed = [f for f in changed if f not in runs_only]
        states = {t: town_state(root, t) for t in towns} if any(f.startswith(STATE_LAYERS) for f in changed) else None
        moved_up = engine_canaries and ENGINE_FILE in changed and engine_moved_up(root, since)
        if engine_canaries and ENGINE_FILE in changed and not moved_up:
            print("::notice::engine-version didn't move to a newer release since the commit compared with (a rollback, "
                  "or a version that isn't a release, or no commit to compare with): every town is taken.",
                  file=sys.stderr)
        # A publish (engine_canaries) of what each town's next daily run takes anyway: an engine moved to a newer
        # release, which that run builds with, and the daily worker, which it runs from main. The canaries take it
        # now, with what else changed; every other town at its next daily run. An engine moved back (a rollback), or
        # whose move can't be told, and any other input every town reads (defaults/), take every town, as before.
        later = {ENGINE_FILE} if moved_up else set()
        if engine_canaries and since:
            later |= set(WORKER_FILES) & set(changed)
        picked = changed_towns([f for f in changed if f not in later], towns, states)
        if later and len(picked) < len(towns):
            canary_towns = set(canaries(root))
            picked = sorted(set(picked) | (canary_towns & set(towns)))
            # A pull request's check of the move: a rotating sample of the other towns too (sample()).
            if sample_size > 0 or sample_within:
                others = [t for t in town_dirs(root) if t not in canary_towns]
                sampled = [t for t in sample(others, sample_size, turn, sample_within) if t in towns]
                print(f"::notice::Turn {turn}'s sample of the {len(others)} towns that aren't canaries: "
                      f"{', '.join(sampled) or 'none'}.", file=sys.stderr)
                picked = sorted(set(picked) | set(sampled))
            if later & set(WORKER_FILES):
                print(f"::notice::The daily worker changed ({', '.join(sorted(later & set(WORKER_FILES)))}): the "
                      "canaries are published now, and every other town runs the change at its next daily run.",
                      file=sys.stderr)
        towns = picked
    if run_slot is not None:
        towns = [t for t in towns if slot(t, slots) == run_slot]
    if due_hours is not None:
        towns = due(root, towns, due_hours, at)
    batches = balance(towns, batch_size, {t: last_run_seconds(root, t) for t in towns})
    return {"include": [{"towns": " ".join(b), "name": b[0] + (f" +{len(b) - 1}" if len(b) > 1 else "")}
                        for b in batches]}


def town_env(root: Path, name: str) -> dict:
    # The check step sets PUBLICK_CHECK_PAGES itself, so a full run is never sampled by accident.
    env = {k: v for k, v in os.environ.items() if k not in (SUMMARY_ENV, "PUBLICK_CHECK_PAGES")}
    env.update(PUBLICK_TOWN_DIR=str(root / TOWNS / name), TOWN=slug(root, name), **{NETWORK_ENV: str(root)},
               PYTHONPATH=os.pathsep.join(filter(None, [str(ENGINE_DIR), os.environ.get("PYTHONPATH")])))
    if (root / STATES).is_dir():
        env[STATE_DIR_ENV] = str(root / STATES)
    return env


# The keys a town's steps use: fetching (pipeline/update.py gives each of its steps only its own; the
# private store's and the budget's go to the summaries alone) and publishing. The freshness check, the
# build, and the checks get none.
PRIVATE_KEYS = cost_log.PRIVATE_KEYS
BUDGET_KEYS = cost_log.BUDGET_KEYS
FETCH_KEYS = ("ANTHROPIC_API_KEY", "BLS_API_KEY", "STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY",
              "STORAGE_SESSION_TOKEN", "STORAGE_CREDENTIALS", *PRIVATE_KEYS, *BUDGET_KEYS,
              *cost_log.MATTERS_CAP_KEYS)
PUBLISH_KEYS = SITES_SETTINGS
# A second sites bucket, published to after the first (mirror_steps()): each SITES_ setting as SITES_MIRROR_.
MIRROR_KEYS = MIRROR_SETTINGS
# How long each of its steps may take: far less than a town's own, so a second bucket that hangs can't keep the
# towns after it from their turn.
MIRROR_TIMEOUT = 600
# How many builds a site has to delete on the second bucket before it's pruned (pipeline/deploy.py kept()): a prune
# reads every kept build's manifest, so it runs once every few publishes rather than after each.
MIRROR_PRUNE_SLACK = 5
# A note that the second bucket failed earlier in this job: if so, it isn't tried again for the towns after. In a
# file, since a job runs each town, and each collect pass, in a process of its own. RUNNER_TEMP is the job's own and
# is emptied after it; elsewhere a note is taken as this run's only while it's recent.
MIRROR_FAILED_HOURS = 12


def mirror_failed_path() -> Path:
    base = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    return Path(base) / f"publick-sites-mirror-failed-{os.environ.get('GITHUB_RUN_ID', 'local')}"


def mirror_failed() -> str | None:
    """Why the second bucket failed earlier in this job, or None."""
    path = mirror_failed_path()
    try:
        if time.time() - path.stat().st_mtime > MIRROR_FAILED_HOURS * 3600:
            return None
        return path.read_text(encoding="utf-8").strip() or "an earlier town"
    except OSError:
        return None


def note_mirror_failed(reason: str) -> None:
    try:
        write_atomic(mirror_failed_path(), reason + "\n")
    except OSError as error:
        print(f"::warning::Couldn't note that the second sites bucket failed: {error}")


def keyed(env: dict, keys: tuple[str, ...] = ()) -> dict:
    """The environment without any step's keys but these."""
    return {k: v for k, v in env.items() if k not in FETCH_KEYS + PUBLISH_KEYS + MIRROR_KEYS or k in keys}


def mirror_steps(env: dict, town: str, site: Path, cwd: Path, python: str = sys.executable) -> dict | None:
    """Publish the town's site to the second sites bucket too, if there is one (SITES_MIRROR_BUCKET), and prune
    the site there: its own settings, as SITES_*, to these steps alone. None without one. Each site's files are
    its own there (SITES_BLOBS=site, the default), since only a site's own are pruned with it. What it says is
    kept apart from the town's steps and its run record: the second bucket failing is warned of once, and named
    in the run's summary (report()), and never fails the town's run, its publish, or its alerts."""
    if not env.get("SITES_MIRROR_BUCKET"):
        return None
    earlier = mirror_failed()
    if earlier:
        return {"ok": False, "steps": [], "skipped": earlier}
    mirror = {**keyed(env), **{k: env[m] for k, m in zip(PUBLISH_KEYS, MIRROR_KEYS) if env.get(m)}}
    mirror["SITES_BLOBS"] = mirror.get("SITES_BLOBS") or "site"
    if mirror["SITES_BLOBS"] != "site":
        reason = "SITES_MIRROR_BLOBS must be \"site\": a second bucket's shared files are never pruned"
        note_mirror_failed(reason)
        print(f"::warning::The second sites bucket isn't published to: {reason}.")
        return {"ok": False, "steps": [], "skipped": reason}
    steps = [step("Publish site to the mirror", [python, "-m", "pipeline.deploy", "publish", "--town", town,
                                                 "--site", str(site)], mirror, cwd, MIRROR_TIMEOUT)]
    if steps[-1]["ok"]:
        steps.append(step("Prune site on the mirror", [python, "-m", "pipeline.deploy", "prune", "--town", town,
                                                       "--slack", str(MIRROR_PRUNE_SLACK)], mirror, cwd, MIRROR_TIMEOUT))
    failed = [s for s in steps if not s["ok"]]
    if failed:
        reason = f"{town}: {failed[0]['name']} {failed[0]['error']}"
        note_mirror_failed(reason)
        print(f"::warning::The second sites bucket (its settings are SITES_MIRROR_*) failed, and isn't tried again "
              f"in this job: {reason}.")
    return {"ok": not failed, "steps": steps}


def memory_limit_mib() -> int | None:
    """The memory this process may use, in MiB: its control group's limit (a container's, such as a Batch job's)
    or the machine's, whichever is less; None if neither can be read."""
    limits = []
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            text = Path(path).read_text().strip()
        except OSError:
            continue
        if text.isdigit():
            limits.append(int(text) // 2**20)
        break
    try:
        limits.append(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20)
    except (AttributeError, ValueError, OSError):
        pass
    return min(limits) if limits else None


def check_workers(env: dict) -> str:
    """How many browser-check workers a town's checks run: one a core (PYTEST_XDIST_AUTO_NUM_WORKERS where it's
    set, as on a Batch job, else the machine's), but no more than the memory holds, CHECK_BASE_MIB and then
    CHECK_WORKER_MIB each, and at least one."""
    try:
        machine = len(os.sched_getaffinity(0))  # as pytest-xdist's auto counts them
    except AttributeError:
        machine = os.cpu_count() or 1
    try:
        cores = int(env.get("PYTEST_XDIST_AUTO_NUM_WORKERS") or 0) or machine
    except ValueError:
        cores = machine
    memory = memory_limit_mib()
    return str(max(1, min(cores, (memory - CHECK_BASE_MIB) // CHECK_WORKER_MIB)) if memory else cores)


def step(name: str, cmd: list[str], env: dict, cwd: Path, timeout: float | None) -> dict:
    print(f"::group::{env['TOWN']}: {name}", flush=True)
    started = time.monotonic()
    try:
        # The step's name, for the request log (pipeline/request_log.py); pipeline.update names each of its own.
        code = subprocess.run(cmd, env={**env, STEP_ENV: name}, cwd=cwd, timeout=timeout).returncode
        error = None if code == 0 else f"exited with status {code}"
    except subprocess.TimeoutExpired:
        error = f"stopped after {timeout:g} seconds"
    print("::endgroup::", flush=True)
    return {"name": name, "ok": error is None, "error": error, "seconds": round(time.monotonic() - started, 1)}


def set_aside(folder: Path, into: Path) -> Path | None:
    """A copy of a data folder as it is before a step, in `into`, to put back if the step fails (restore()); None
    if there's no folder yet. A copy rather than git's, since a town kept in the town data bucket alone has no data
    in git."""
    if not folder.is_dir():
        return None
    kept = into / folder.name
    shutil.copytree(folder, kept, symlinks=True)
    return kept


def restore(folder: Path, kept: Path | None) -> None:
    """Put a data folder back as it was before the step that completes it failed: the copy set_aside() made, or no
    folder, if there was none."""
    if folder.exists():
        shutil.rmtree(folder)
    if kept is not None:
        shutil.copytree(kept, folder, symlinks=True)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def engine_version(root: Path) -> str | None:
    path = root / "engine-version"
    return (path.read_text().strip() or None) if path.exists() else None


def trim_sources(rows: list[dict]) -> list[dict]:
    """Freshness rows for the run record, with long lists of waiting summaries cut short."""
    return [{**r, "waiting": r["waiting"][:WAITING_KEPT], "waiting_count": len(r["waiting"])} if "waiting" in r else r
            for r in rows]


# The town's summaries and translations sent as one batch, waiting to be collected (pipeline/summarize.py's
# BATCH_FILE).
SUMMARY_BATCH = "summary-batch.json"


def batch_id(path: Path) -> str | None:
    """The id of the batch a town's batch file holds; None if it can't be read."""
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("id")
    except (OSError, ValueError):
        return None
# The keys collecting it needs: the model's, the document bucket's, to read each document again, and the
# private store's and the budget's, for its costs.
COLLECT_KEYS = ("ANTHROPIC_API_KEY", "STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY", "STORAGE_SESSION_TOKEN",
                "STORAGE_CREDENTIALS", *PRIVATE_KEYS, *BUDGET_KEYS)


def run_town(root: Path, name: str, fetch: bool, deploy: bool, reports: Path | None,
             step_timeout: float = STEP_TIMEOUT, sample_checks: bool = False, sources: str = "all",
             collect: bool = False, ready_only: bool = False, force: bool = False, only_steps: tuple[str, ...] = ()) -> dict:
    """One town's run (the module docstring). Its result, with its seconds from start to end ("seconds"), is the
    run record (data/run.json) for a run that fetches. What its requests to the models cost is kept with the town's
    costs, not here (run_costs): the run record is committed, and public."""
    began, clock = datetime.now(timezone.utc), time.monotonic()
    # The run's name, from when it started, which each line its steps write to the cost log has (cost_log.RUN_ENV),
    # and its run record, to find its costs by.
    run = cost_log.run_name(began)
    result = None
    try:
        result = town_run(root, name, fetch, deploy, reports, step_timeout, sample_checks, sources, collect,
                          ready_only, force, run, clock, only_steps)
    finally:
        # Kept even when the run stops on an error; not for a collecting run that found no batch to collect.
        if fetch or (collect and (result is None or result.get("collected", True))):
            run_costs(root, name, run, began, datetime.now(timezone.utc))
    return result


def run_costs(root: Path, name: str, run: str, began: datetime, ended: datetime, client=None) -> dict | None:
    """Keep what a town's run cost with its costs (cost_log.save_run): in the private store with its keys (or a
    stand-in client), else in the town's data/costs/, out of git. A store that can't be read or written is reported,
    without amounts, and the run goes on."""
    data = root / TOWNS / name / "data"
    if not data.is_dir():
        return None
    try:
        if client is None and not cost_log.private_configured():
            store = cost_log.LocalStore(data)
        else:
            store = cost_log.BucketStore(client or cost_log.private_client(quick=True), os.environ.get("PRIVATE_BUCKET", ""),
                                         cost_log.town_prefix(town_config(root, name), slug(root, name)), data)
        return cost_log.save_run(store, run, began, ended)
    except Exception as e:  # the store's, or its client's (a key that names no endpoint): never the run's end
        print(f"::warning::{name}: the run's costs weren't kept ({e if isinstance(e, cost_log.StoreError) else type(e).__name__}).")
        return None


def lost_record(root: Path, name: str) -> str | None:
    """Why a town kept in the town data bucket alone has lost its run record, or None: the pull in its folder found
    a finished daily manifest that lists run.json (a run that finished saved it), but no run.json. Restore it from its
    earlier version in the bucket. A manifest without it (a first run stopped, or whose upload of it failed) isn't a
    lost record: the town's next run saves one."""
    try:
        config = town_config(root, name)
    except (SystemExit, OSError, ValueError):
        return None
    if (config.get("town_data") or {}).get("mode") != "store":
        return None
    from pipeline import town_data
    data = root / TOWNS / name / "data"
    if (town_data.read_mark(data) is None or (data / RUN_RECORD).exists() or not town_data.has_saved(data, "daily")
            or not town_data.record_listed(data)):
        return None
    return "its daily manifest in the town data bucket lists its run record (data/run.json), but the bucket hasn't it"


def not_pulled(root: Path, name: str, deploy: bool) -> str | None:
    """Why a town kept in the town data bucket alone ([town_data] mode = "store") can't be run from its folder, or
    None if it can: a pull of it finished there (pipeline/town_data.py's mark, which a job's sync leaves; the run
    itself needs no bucket or keys), or it isn't such a town, or it's a dry run that publishes nothing. A config
    that can't be read is its steps' failure, as for any town."""
    try:
        config = town_config(root, name)
    except (SystemExit, OSError, ValueError):
        return None
    if (config.get("town_data") or {}).get("mode") != "store":
        return None
    from pipeline import town_data
    if town_data.dry_run() and not deploy:
        return None
    if town_data.read_mark(root / TOWNS / name / "data") is None:
        return "its data is kept in the town data bucket alone, and no pull of it finished in its folder"
    return None


# Steps that only make something of what a run's other steps fetched (its summaries, the record of matters, the
# digest's subject): a run of named steps that has them is busy again when every other step it ran found its vendor
# busy.
FOLLOW_ON_STEPS = ("Summarize agendas", "Keep matters record", "Write digest subject")


def all_busy(steps: list[dict], only_steps: tuple[str, ...]) -> bool:
    """Whether every step a run of named steps ran (its own update report's steps), but those FOLLOW_ON_STEPS,
    found its vendor's turns all taken (vendor_busy)."""
    named = set(only_steps) - set(FOLLOW_ON_STEPS)
    ran = [s for s in steps if s["name"] in named]
    return bool(ran) and len(ran) == len(named) and all(s.get("error_kind") == "vendor_busy" for s in ran)


def town_run(root: Path, name: str, fetch: bool, deploy: bool, reports: Path | None, step_timeout: float,
             sample_checks: bool, sources: str, collect: bool, ready_only: bool, force: bool, run: str,
             clock: float, only_steps: tuple[str, ...] = ()) -> dict:
    town_dir = root / TOWNS / name
    env = {**town_env(root, name), cost_log.RUN_ENV: run}
    town = env["TOWN"]
    python = sys.executable
    site = town_dir / "_site"
    result = {"town": town, "folder": name, "run": run, "started_at": now(), "finished_at": None,
              "engine": engine_version(root), "fetched": fetch, "steps": [], "update": None, "stale": False,
              "sources": None, "failing": [], "deployed": False}
    steps = result["steps"]
    # A town kept in the town data bucket alone is built only from a folder a pull of it finished in: otherwise its
    # folder is empty or old, and its site would be published from that.
    unpulled = not_pulled(root, name, deploy)
    if unpulled:
        # Its annotation is the run's (main()), with the step's name.
        print(f"{name}: {unpulled} (pipeline.town_data pull), so it isn't run.")
        steps.append({"name": "Pull town data", "ok": False, "error": unpulled, "seconds": 0.0})
        result.update(ok=False, finished_at=now(), seconds=round(time.monotonic() - clock, 1))
        if collect:
            result["collected"] = False
        if reports:
            reports.mkdir(parents=True, exist_ok=True)
            (reports / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result
    # A town kept in the bucket alone whose data was saved there but whose run record isn't: a record lost. It isn't
    # run, so it's neither published from a guess nor recorded as never launched; the plan and the alert name it.
    lost = lost_record(root, name)
    if lost:
        print(f"::error::{name}: {lost}, so it isn't run.")
        steps.append({"name": "Read run record", "ok": False, "error": lost, "seconds": 0.0})
        result.update(ok=False, finished_at=now(), seconds=round(time.monotonic() - clock, 1))
        if reports:
            reports.mkdir(parents=True, exist_ok=True)
            (reports / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result
    data_before = folder_bytes(town_dir / "data")
    if collect:
        batch_file = town_dir / "data" / SUMMARY_BATCH
        if not batch_file.exists():
            # No batch waiting: the town's site is as its run left it.
            result.update(ok=True, finished_at=now(), collected=False, seconds=round(time.monotonic() - clock, 1))
            return result
        sent = batch_id(batch_file)
        steps.append(step("Collect summaries", [python, "-m", "pipeline.summarize", "--town", town],
                          {**keyed(env, COLLECT_KEYS), "PUBLICK_SUMMARY_COLLECT": "ready" if ready_only else "1"},
                          town_dir, step_timeout))
        # Collected, a batch may be followed by another, with the next step of its translations (the reviews
        # of those it made): the town is built again all the same.
        if ready_only and batch_file.exists() and batch_id(batch_file) == sent:
            # Still running: collected later, and the site stays as its run published it.
            result.update(ok=steps[-1]["ok"], finished_at=now(), collected=False,
                          seconds=round(time.monotonic() - clock, 1))
            return result
        result["collected"] = True
        # The summaries collected can change what the week's digest leads with: its subject is asked about again
        # where they did (pipeline/digest_subject.py, which does nothing outside an issue's weekend).
        steps.append(step("Write digest subject", [python, "-m", "pipeline.digest_subject", "--town", town],
                          keyed(env, ("ANTHROPIC_API_KEY", *PRIVATE_KEYS)), town_dir, step_timeout))

    if fetch:
        update_report = town_dir / ".update-report.json"
        folder_311 = town_dir / "data" / "311"
        with tempfile.TemporaryDirectory() as aside:
            before_311 = set_aside(folder_311, Path(aside))
            steps.append(step("Fetch new data", [python, "-m", "pipeline.update", "--town", town, "--sources", sources,
                                                 "--step-timeout", str(step_timeout), "--report", str(update_report)]
                              + (["--force"] if force else []) + [a for n in only_steps for a in ("--step", n)],
                              keyed(env, FETCH_KEYS), town_dir, None))
            # As in town.yml: without a scorecard, the 311 data isn't kept.
            if not steps[-1]["ok"] and (before_311 is not None or folder_311.exists()):
                restore(folder_311, before_311)
        busy_again = False
        if update_report.exists():
            result["update"] = json.loads(update_report.read_text())
            update_report.unlink()
            # From this run's own report, before the day's other steps are merged in.
            busy_again = bool(only_steps) and all_busy(result["update"].get("steps") or [], only_steps)
            if only_steps:
                # A run of a few steps put off from the day's run: the day's other steps, as that run left them, stay
                # in the record, so its failures still reach the daily alert.
                earlier = (folder_record(town_dir / "data").get("update") or {}).get("steps") or []
                ran = {s["name"]: s for s in result["update"]["steps"]}
                result["update"]["steps"] = [ran.pop(s["name"], s) for s in earlier] + list(ran.values())
        elif only_steps:
            # No report (the update stopped before writing one): the day's run's other steps stay as they were, and
            # the steps it was to run are recorded as failed, not as busy, so they aren't put off again for a crash.
            earlier = folder_record(town_dir / "data").get("update") or {}
            failed = {"ok": False, "error": "not run: the update stopped before reporting", "error_kind": "reader_error"}
            result["update"] = {**earlier, "sources": "steps", "steps": [
                {"name": s["name"], **failed} if s["name"] in only_steps else s for s in earlier.get("steps") or []]
                + [{"name": n, **failed} for n in only_steps
                   if n not in {s["name"] for s in earlier.get("steps") or []}]}
        if busy_again:
            # Every step put off came back busy again: nothing new to build or publish, and the record stays the
            # day's run's. The worker puts the steps off again (publick.org's daily_aws.py busy).
            result.update(put_off=True, ok=False, finished_at=now(), seconds=round(time.monotonic() - clock, 1))
            print(f"::notice::{name}: {', '.join(only_steps)} found their vendor busy again; nothing built or published.")
            if reports:
                reports.mkdir(parents=True, exist_ok=True)
                (reports / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            return result
        freshness_report = town_dir / ".freshness-report.json"
        freshness_report.unlink(missing_ok=True)
        freshness = step("Check data freshness", [python, "-m", "pipeline.freshness", "--town", town,
                                                  "--report", str(freshness_report)], keyed(env), town_dir, BUILD_TIMEOUT)
        result["stale"] = not freshness["ok"]
        if freshness_report.exists():
            result["sources"] = trim_sources(json.loads(freshness_report.read_text()))
            freshness_report.unlink()
            # Figure sources whose checks keep failing: not behind yet, but worth knowing about.
            result["failing"] = [r["label"] for r in result["sources"] if r.get("failing")]

    build_report = town_dir / ".build-report.json"
    build_report.unlink(missing_ok=True)
    steps.append(step("Build site", [python, "-m", "pipeline.build_site", "--town", town, "--out", str(site),
                                     "--report", str(build_report)],
                      keyed(env), town_dir, BUILD_TIMEOUT))
    if build_report.exists():
        # The town's corrections not shown (a summary made again, a listing changed), for the daily alert.
        built = json.loads(build_report.read_text())
        result["corrections"] = built.get("corrections", [])
        # Upcoming meetings whose agenda gives another start time than their listing (build_site.agenda_time_report()).
        result["agenda_times"] = built.get("agenda_times")
        build_report.unlink()
    if steps[-1]["ok"]:
        # The build these checks passed on last (its files' digest, the engine, and whether every page was checked),
        # kept in the run record: the same files checked by the same engine pass the same checks, so they aren't run
        # again (checked_before()).
        this = {"digest": site_digest(site), "engine": result["engine"], "pages": "sample" if sample_checks else "all"}
        last = checked_before(folder_record(town_dir / "data"), this)
        if last:
            steps.append({"name": "Check site", "ok": True, "error": None, "seconds": 0.0,
                          "skipped": f"the same build passed them on {last['at']}"})
            result["checked"] = last
            print(f"{name}: Check site skipped: the same build, on the same engine, passed them on {last['at']}.")
        else:
            # The browser checks take most of a town's time, so they run on every core the memory allows
            # (pytest-xdist).
            steps.append(step("Check site", [python, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-n",
                                             check_workers(env), str(ENGINE_DIR / "site_checks")],
                              {**keyed(env), "PUBLICK_SITE_DIR": str(site),
                               **({"PUBLICK_CHECK_PAGES": "sample"} if sample_checks else {})}, town_dir, BUILD_TIMEOUT))
            if steps[-1]["ok"]:
                result["checked"] = {**this, "at": now()}
    checked = any(s["name"] == "Check site" and s["ok"] for s in steps)
    # A town not yet launched is published only once its data passes the launch check (launch_held()); until then it
    # has no site. A network's own lists of towns can leave it out by launched().
    before = folder_record(town_dir / "data")
    held = None if not (deploy and checked) or launched(before) else launch_held(root, name)
    if held:
        result["held_back"] = f"not launched: {held}"
        print(f"::notice::{name}: not published: {result['held_back']}.")
    if deploy and checked and not held:
        publish_result = town_dir / ".publish-result.json"
        publish_result.unlink(missing_ok=True)
        steps.append(step("Publish site", [python, "-m", "pipeline.deploy", "publish", "--town", town,
                                           "--site", str(site), "--result", str(publish_result)],
                          keyed(env, PUBLISH_KEYS), town_dir, BUILD_TIMEOUT))
        try:
            published_as = json.loads(publish_result.read_text(encoding="utf-8")) if steps[-1]["ok"] else None
        except (OSError, ValueError):
            # An engine's deploy that writes no result: published as before, then checked.
            published_as = None
        publish_result.unlink(missing_ok=True)
        unchanged = bool(published_as and published_as.get("unchanged"))
        if unchanged:
            # The live build has these files already (pipeline/deploy.py publish()): nothing was written.
            result["unchanged"] = True
            print(f"{name}: the live build {published_as.get('build')} has the same files; nothing was published.")
        if steps[-1]["ok"]:
            # The same build in the second bucket, if there is one, before visitors' check, so the two differ as
            # briefly as can be. Even when the first bucket had it already: the second may not (it failed, or is new),
            # and its own publish writes nothing when it has.
            mirror = mirror_steps(env, town, site, town_dir, python)
            if mirror is not None:
                result["mirror"] = mirror
            # What visitors get, through the Worker, is the build just published. A build already live that visitors'
            # check last passed on isn't checked again; one that failed it, or was never checked, is.
            last_live = next((s for s in reversed(before.get("steps") or []) if s.get("name") == "Check live site"), None)
            if unchanged and last_live and last_live.get("ok"):
                steps.append({"name": "Check live site", "ok": True, "error": None, "seconds": 0.0,
                              "skipped": "the build is the one already live, and its last check passed"})
            else:
                steps.append(step("Check live site", [python, "-m", "pipeline.deploy", "check", "--town", town,
                                                      "--site", str(site)], keyed(env), town_dir, BUILD_TIMEOUT))
        result["deployed"] = all(s["ok"] for s in steps if s["name"] in ("Publish site", "Check live site"))
    result["ok"] = all(s["ok"] for s in steps)
    result["finished_at"] = now()
    # When the town was first put up: kept from its record (a record from before launched_at: its run's time), or now,
    # once published.
    # (Published: the site is up from then, whether or not visitors' check of it passed.)
    published = any(s["name"] == "Publish site" and s["ok"] for s in steps)
    result["launched_at"] = ((before.get("launched_at") or before.get("finished_at") or result["finished_at"])
                             if launched(before) else result["finished_at"] if published else None)
    # The run's seconds from start to end: its steps' and the time between them.
    result["seconds"] = round(time.monotonic() - clock, 1)
    if fetch and (town_dir / "data").is_dir():
        record = town_dir / "data" / RUN_RECORD
        previous = folder_record(town_dir / "data")
        result["last_good_at"] = result["finished_at"] if good(result) else last_good(previous)
        result["full_fetch_at"] = result["finished_at"] if sources == "all" and not only_steps else full_fetch_at(previous)
        # What the town's data takes up, and how much this run added, for the status page.
        result["data_bytes"] = folder_bytes(town_dir / "data")
        result["data_bytes_added"] = result["data_bytes"] - data_before
        result["activity"] = activity(town_dir / "data", town_today(root, name))
        result["fact_checks"] = fact_checks(town_dir / "data")
        result["fetched_reads"] = fetched_reads(town_dir / "data")
        result["recordings"] = recording_coverage(root, name)
        result["recording_share"] = recording_share(root, name)
        result["governing_body"] = governing_body(root, name)
        result["documents"] = document_coverage(root, name)
        result["bodies_left_out"] = bodies_left_out(town_dir / "data")
        result["agendas"] = agenda_coverage(root, name)
        result["gemini"] = gemini_counts(town_dir / "data")
        result["officials"] = officials_leads(town_dir / "data")
        count_watched(result, town_dir / "data", previous, name)
        try:
            result["calendar_feeds"] = calendar_feeds(town_dir / "data", previous, result["finished_at"])
        except Exception as e:  # noqa: BLE001 - counts for the alert; never a reason for the town's run to fail
            print(f"::warning::{name}: calendar feeds not counted: {e!r}")
            result["calendar_feeds"] = previous.get("calendar_feeds")
        # The platform each host the town's sources read was last seen on (pipeline/platforms.py), for the daily
        # alert's causes once a site stops answering: its pages' this run, its saved documents', and the last run's.
        result["platforms"] = town_platforms(town_dir / "data", previous, result)
        # The problems this run found, each with when it was first found, so the daily alert can say how long
        # a cause has lasted and what's new (pipeline/alerts.py): kept here, as the alert job reads only the
        # towns' configs and run records.
        result["problems_since"] = alerts.since_map(town_alert_problems(root, name, result), previous.get("problems_since"),
                                                    result["finished_at"], result["last_good_at"])
        # The town's last address alerts send, written after the run that made the record (ALERTS_SEND): kept until
        # the next send replaces it, so a send that stops being made, or saved, shows as overdue.
        if isinstance(previous.get(ALERTS_SEND), dict):
            result[ALERTS_SEND] = previous[ALERTS_SEND]
        # The second bucket's steps are the run's report's alone (report()).
        data_format.save("run", record, {k: v for k, v in result.items() if k != "mirror"})
    elif result["deployed"] and (town_dir / "data" / RUN_RECORD).is_file():
        republished(town_dir / "data", result, collect)
    if reports:
        reports.mkdir(parents=True, exist_ok=True)
        (reports / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


# The steps that put a town's site up, which a later run that doesn't fetch can redo.
PUBLISH_STEPS = ("Build site", "Check site", "Publish site", "Check live site")


def checked_before(record: dict, this: dict) -> dict | None:
    """The record's last passed checks (its "checked") if they were of this build: the same files' digest, on the
    same engine, and of every page if every page is to be checked now (a sample passed doesn't stand for them all).
    None otherwise, or for a build whose digest couldn't be taken."""
    last = record.get("checked") if isinstance(record.get("checked"), dict) else None
    if not last or not this.get("digest") or not this.get("engine"):
        return None
    if last.get("digest") != this["digest"] or last.get("engine") != this["engine"]:
        return None
    if this["pages"] == "all" and last.get("pages") != "all":
        return None
    return last


def site_digest(site: Path) -> str | None:
    """The built site's digest, as pipeline/deploy.py publish() names its build; None if it can't be read."""
    from pipeline import deploy
    try:
        return deploy.site_digest(site)
    except OSError:
        return None


def republished(data: Path, result: dict, collect: bool = False) -> None:
    """Record a run that published the town without fetching: its build, checks, and publish, and the fetching run's
    record it followed. A push or a rebuild records them in published.json, which readers see in that record's
    place (with_published()); a later publish replaces it, and a later fetching run's record makes it past. A run
    that collects the town's summaries is the daily job's, the writer of run.json (pipeline/town_data.py's daily
    writer), so it records them in run.json itself."""
    record = data_format.load("run", data / RUN_RECORD)
    published = {"fetched_at": record.get("finished_at"), "published_at": result["finished_at"],
                 "launched_at": result.get("launched_at"), "seconds": result.get("seconds"), "engine": result["engine"],
                 "steps": [s for s in result["steps"] if s["name"] in PUBLISH_STEPS]}
    if "corrections" in result:
        published["corrections"] = result["corrections"]
    if "checked" in result:
        published["checked"] = result["checked"]
    if collect:
        data_format.save("run", data / RUN_RECORD, with_published(record, published))
    else:
        write_atomic(data / PUBLISHED_RECORD, json.dumps(published, indent=2) + "\n")


# Days of upcoming meetings counted for the network homepage.
ACTIVITY_DAYS = 14


def town_today(root: Path, name: str) -> date | None:
    """Today where the town is (launch_check.town_today()), so an evening run, past midnight in UTC, still counts
    that evening's meetings as today's. None if its config can't be read."""
    try:
        # Imported here, as listings is in activity().
        from pipeline import launch_check
        return launch_check.town_today(town_config(root, name))
    except Exception as e:  # a day for the run record's counts; never a reason for the town's run to fail
        print(f"::warning::{name}: its day not read from its config: {e}")
        return None


def activity(data: Path, today: date | None = None) -> dict:
    """A few counts from the town's meetings for the network homepage, which reads only run
    records: the boards it follows, and how many meetings each coming day has. today: the town's (town_today());
    UTC's if not given."""
    # A meeting listed in more than one place counts once. Imported here: the network workflow's plan
    # and home jobs run this module with the standard library only, and listings needs the readers'.
    from pipeline import listings
    store, _ = listings.read(data)
    today = today or datetime.now(timezone.utc).date()
    last = (today + timedelta(days=ACTIVITY_DAYS - 1)).isoformat()
    upcoming: dict[str, int] = {}
    for m in store.values():
        if today.isoformat() <= m["date"] <= last and m.get("status", "scheduled") == "scheduled" and m.get("listed", True):
            upcoming[m["date"]] = upcoming.get(m["date"], 0) + 1
    return {"boards": len({m["body"] for m in store.values()}), "meetings_by_date": dict(sorted(upcoming.items()))}


def recording_coverage(root: Path, name: str) -> dict | None:
    """The town's main boards' recent meetings by how far each got toward a summary from its recording
    (pipeline/coverage.py), for the network's report (recordings_text()), which reads only run records.
    None, and the run goes on, if it can't be counted."""
    # Imported here, as listings is in activity(): coverage needs the readers' packages.
    from pipeline import coverage
    try:
        return coverage.coverage(town_config(root, name), root / TOWNS / name / "data")
    except Exception as e:  # a count for the report; never a reason for the town's run to fail
        print(f"::warning::{name}: recordings coverage not counted: {e}")
        return None


def recording_share(root: Path, name: str) -> dict | None:
    """How many of the town's meetings of the last four weeks have a recording found, all of them, the governing
    body's, and the main boards' (pipeline/recording_share.py), for the network's report (recordings_text()) and
    status page, which read only run records. None, and the run goes on, if it can't be counted."""
    from pipeline import recording_share
    try:
        return recording_share.share(town_config(root, name), root / TOWNS / name / "data")
    except Exception as e:  # a count for the report; never a reason for the town's run to fail
        print(f"::warning::{name}: recording share not counted: {e}")
        return None


def governing_body(root: Path, name: str) -> dict | None:
    """Whether the town's governing body is a board its recent meetings are listed under, and if not, the boards
    closest to one (pipeline/governing_check.py), for the daily alert, which reads only run records. None, and
    the run goes on, if it can't be checked."""
    from pipeline import governing_check
    try:
        return governing_check.town_check(town_config(root, name), root / TOWNS / name / "data")
    except Exception as e:  # a check for the alert; never a reason for the town's run to fail
        print(f"::warning::{name}: governing body not checked: {e}")
        return None


def document_coverage(root: Path, name: str) -> dict | None:
    """Where the town's recent meetings are missing their agendas and minutes (pipeline/document_gaps.py),
    for the network's report (documents_text()), which reads only run records. None, and the run goes on,
    if it can't be counted."""
    try:
        from pipeline import document_gaps, launch_check
        config = town_config(root, name)
        # The town's day: an evening's meetings aren't counted as held once it's past midnight in UTC.
        return document_gaps.gaps(root / TOWNS / name / "data", config.get("town", {}).get("name", ""),
                                  launch_check.town_today(config),
                                  config.get("meetings", {}).get("separate_boards", []),
                                  config.get("meetings", {}).get("aliases", {}))
    except Exception as e:  # a count for the report; never a reason for the town's run to fail
        print(f"::warning::{name}: documents coverage not counted: {e}")
        return None


def bodies_left_out(data: Path) -> dict | None:
    """The public bodies the town's meeting readers find and don't read, by the reader's config table: those
    Rhode Island's Open Meetings portal lists under the town's prefix that its [opengov_meetings] neither maps
    nor ignores (pipeline/fetch_opengov_meetings.py other_body_names), for the network's report
    (documents_text()), which reads only run records, so a body is named there once, not warned of in each town's
    run. None where no reader names one, or it can't be read."""
    try:
        from pipeline.fetch_opengov_meetings import READER
        path = data / "meetings" / READER.status_file
        if not path.is_file():
            return None
        names = json.loads(path.read_text(encoding="utf-8")).get("other_body_names")
        found = sorted(n for n in names if isinstance(n, str)) if isinstance(names, list) else []
        return {READER.table: found} if found else None
    except Exception as e:  # a list for the report; never a reason for the town's run to fail
        print(f"::warning::{data.parent.name}: bodies left out not listed: {e}")
        return None


def agenda_coverage(root: Path, name: str) -> dict:
    """Whether the town's recent meetings have their agendas (pipeline/launch_check.py), for a new town's first
    fetches (the network's add-town.yml), which read it from the run record. When it can't be counted, the run
    goes on, and the record says why ("error"), so the first fetches don't take it for an engine without the
    check."""
    from pipeline import launch_check
    try:
        return launch_check.town_record(root / TOWNS / name / "data", town_config(root, name))
    except Exception as e:  # a check for the first fetches; never a reason for the town's run to fail
        print(f"::warning::{name}: agenda coverage not counted: {e}")
        return {"checked": False, "ok": False, "error": str(e) or type(e).__name__}


def officials_leads(data: Path) -> dict | None:
    """The town's officials to look at, from its last weekly check (pipeline/check_officials.py), for the
    network's report (officials_text()), which reads only run records. None before its first check."""
    from pipeline import check_officials
    path = data / check_officials.RESULT_FILE
    if not path.exists():
        return None
    checked = json.loads(path.read_text(encoding="utf-8"))
    return {"checked_at": checked["checked_at"], "leads": check_officials.leads(checked)}


def gemini_counts(data: Path) -> dict | None:
    """The town's YouTube recordings as Gemini last answered them, for the daily alert (gemini_refusals()),
    which reads only run records: the videos it refused in the last recordings run (HTTP 403, though the
    Data API reads them as public), those it transcribed then, and when it last transcribed one. None for a
    town whose recordings run hasn't asked Gemini."""
    path = data / "meetings" / "recordings_status.json"
    status = json.loads(path.read_text()) if path.exists() else {}
    store = data / "meetings" / "recordings.json"
    try:
        kept = data_format.load("recordings", store, {})
    except data_format.FormatError:  # a newer engine's: a count is never a reason for the run to fail
        kept = {}
    made = [r["transcript"]["transcribed_at"] for r in kept.values()
            if r.get("platform") == "youtube" and (r.get("transcript") or {}).get("transcribed_at")]
    refused, transcribed = status.get("refused") or [], [i for i in status.get("transcribed") or [] if i.startswith("youtube-")]
    if not (refused or transcribed or made):
        return None
    return {"at": status.get("updated_at"), "refused": len(refused), "transcribed": len(transcribed),
            "last_transcribed_at": max(made, default=None)}


# The counts a fetching run makes for the daily alert (watched_problems()): its run record's key, what the alert calls
# it, and the function, count(data, previous record, this run's engine).
def watched_counts() -> list[tuple[str, str, object]]:
    return [("filed_by_title", "listings filed by their title", filed_by_title),
            ("agenda_actions", "agenda item actions", agenda_actions),
            ("library_names", "document libraries' files", library_names)]


def count_watched(result: dict, data: Path, previous: dict, name: str) -> None:
    """Each of watched_counts() into the run record (result). One that can't be counted keeps the previous run's
    value, so its baseline isn't lost, and its error is kept under "count_errors" for the alert to name; the run
    goes on."""
    errors = {}
    for key, what, count in watched_counts():
        try:
            result[key] = count(data, previous, result.get("engine"))
        except Exception as e:  # a count for the alert; never a reason for the town's run to fail
            print(f"::warning::{name}: {what} not counted: {e}")
            result[key] = previous.get(key)
            errors[key] = str(e)[:200] or type(e).__name__
    result["count_errors"] = errors or None


# The daily alert names a calendar whose listings filed by their title (filed_by_title()) rose above its baseline by
# more than FILED_BY_TITLE_JUMP, or by more than FILED_BY_TITLE_SHARE of the calendar's listings and at least
# FILED_BY_TITLE_LEAST: every listing is counted again each run, so a jump is many filed anew at once (a calendar's
# name read as a committee's, taking a board's whole history), and a few more is a new meeting or two.
FILED_BY_TITLE_JUMP = 5
FILED_BY_TITLE_SHARE = 0.1
FILED_BY_TITLE_LEAST = 2
# The rows the alert names for such a calendar.
FILED_BY_TITLE_LISTED = 3


def jumped(count: int, baseline: int | None, listed: int) -> bool:
    """Whether a calendar's listings filed by their title rose from baseline to count by enough to name it."""
    if baseline is None:
        return False
    rose = count - baseline
    return rose > FILED_BY_TITLE_JUMP or (rose >= FILED_BY_TITLE_LEAST and rose > FILED_BY_TITLE_SHARE * listed)


def filed_by_title(data: Path, previous: dict, engine: str | None = None) -> dict | None:
    """Each calendar's listings filed under a committee their title names, not the board the source files them under
    (pipeline/fetch_meetings.py, "filed_by_title" in data/meetings/status.json), for the daily alert
    (filed_by_title_jumps()), which reads only run records: how many there are now, how many the calendar lists, the
    first rows the status names, and the baseline the count is compared with. The baseline is the count before a
    jump (jumped()), kept from run to run while the count stays that far above it, so the alert names the calendar
    until it's fixed; otherwise it's this run's count. None for a town none of whose calendars files listings so.
    (engine: unused, as every watched count is given it.)"""
    path = data / "meetings" / "status.json"
    calendars = (json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}).get("calendars") or {}
    before = previous.get("filed_by_title") or {}
    found = {}
    for name, checked in sorted(calendars.items()):
        filed = (checked or {}).get("filed_by_title")
        if filed is None:
            continue
        listed = checked.get("listed", 0)
        last = before.get(name) or {}
        base = last.get("baseline", last.get("count"))
        found[name] = {"count": filed["count"], "listed": listed,
                       "baseline": base if jumped(filed["count"], base, listed) else filed["count"],
                       "rows": filed.get("rows") or []}
    return found or None


def calendar_feeds(data: Path, previous: dict, at: str) -> dict | None:
    """What the daily alert reads of each of the city's calendars (pipeline/alerts.py calendar_findings()), from
    data/meetings/status.json's calendars, as the alert job reads only run records: the listings it lists; the links
    it left out by reason (rejected_links), each counted with the baseline it's compared with (jumped(), as
    filed_by_title()'s: kept from run to run while the count stays a jump above it, else this run's count; a reason
    the calendar's last count didn't have starts from 0, and a calendar's first count from itself); and its past
    agendas waiting (past_waiting), with the fewest there have been since they were last none, and since when (at,
    this run's time, when there are fewer than before). A calendar whose status this run didn't read again (its read
    failed) keeps its last counts. None for a town with no calendars in its status."""
    path = data / "meetings" / "status.json"
    try:
        status = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        status = {}
    calendars = status.get("calendars") if isinstance(status, dict) and isinstance(status.get("calendars"), dict) else {}
    before = previous.get("calendar_feeds") if isinstance(previous.get("calendar_feeds"), dict) else {}
    found = {}
    for name, checked in sorted(calendars.items()):
        if not isinstance(checked, dict):
            continue
        last = before.get(name) if isinstance(before.get(name), dict) else {}
        if last and last.get("checked_at") == checked.get("updated_at"):
            found[name] = last  # its read failed this run: what it says is the last run's, counted then
            continue
        listed = checked.get("listed", 0)
        rejected = checked.get("rejected_links") if isinstance(checked.get("rejected_links"), dict) else {}
        counts = {why: len(names) for why, names in rejected.items() if isinstance(names, list)}
        seen = last.get("rejected") if isinstance(last.get("rejected"), dict) else None
        entry: dict = {"checked_at": checked.get("updated_at"), "listed": listed, "rejected": {}}
        for why, count in sorted(counts.items()):
            was = (seen or {}).get(why) or {}
            base = was.get("baseline", was.get("count")) if was else (0 if seen is not None else None)
            if count:
                entry["rejected"][why] = {"count": count, "baseline": base if jumped(count, base, listed) else count}
        waiting = checked.get("past_waiting")
        if isinstance(waiting, int) and not isinstance(waiting, bool) and waiting > 0:
            low = last.get("past_low") if isinstance(last.get("past_low"), int) else None
            fewer = low is None or waiting < low
            entry.update(past_waiting=waiting, past_low=waiting if fewer else low,
                         past_low_since=at if fewer else last.get("past_low_since") or at)
        elif isinstance(waiting, int):
            entry["past_waiting"] = 0
        # Kept for a calendar with nothing left out too, so a reason it starts having is counted from 0.
        found[name] = entry
    return found or None


# The status files of the readers that report what they couldn't read of a site's document libraries
# (meeting_sources.MeetingSource.reports_libraries: pipeline/fetch_civiclive_meetings.py's), which report the files whose
# names they couldn't read (unread), boards' pages with no library (no_library), boards whose library couldn't be
# read and since when (failing), boards gone from the list (vanished) or too many gone at once (cut_short), other
# minutes for a meeting with minutes saved (minutes_not_replaced), boards read with no meeting
# (boards_without_meetings), and each board's folders with no year, not read (boards, other_folders).
LIBRARY_STATUS_FILES = tuple(s.status_file for s in alerts.meeting_sources.SOURCES if s.reports_libraries)
# The daily alert names such a town when its unread files rose above their baseline as jumped() says (counted against
# the files listed), when a board's page has no library, when a board's library has failed for LIBRARY_FAILING_DAYS or
# more, when a board is newly gone from the list, when too many are gone at once, when other minutes are newly found
# for a meeting with minutes saved, when a board is newly read with no meeting (from the town's first count on), or
# for LIBRARY_NEW_FOLDER_DAYS after a folder with no year is first seen; with a few of the names.
LIBRARY_FAILING_DAYS = 2
LIBRARY_NEW_FOLDER_DAYS = 7
LIBRARY_LISTED = 3


def library_names(data: Path, previous: dict, engine: str | None = None, at: datetime | None = None) -> dict | None:
    """What each document libraries' reader's status says needs a person's eye, for the daily alert
    (library_problems()), which reads only run records: its unread files' count, the files listed, and the baseline
    the count is compared with (kept from run to run while the count stays a jump above it, as filed_by_title()'s);
    the newest unread names; the boards' pages with no library; the boards failing, and since when; the boards newly
    gone, and why nothing was taken off if too many were; the other minutes newly found; and each folder with no year,
    by its board's page (not its label, which can change) and name, with when it was first seen. None for a town with
    no such reader. (engine: unused, as every watched count is given it.)"""
    at = at or datetime.now(timezone.utc)
    found = {}
    for file in LIBRARY_STATUS_FILES:
        path = data / "meetings" / file
        if not path.exists():
            continue
        status = json.loads(path.read_text(encoding="utf-8"))
        last = (previous.get("library_names") or {}).get(file) or {}
        unread, files = status.get("unread") or [], status.get("files_listed") or 0
        base = last.get("baseline", last.get("unread"))
        seen = last.get("other_folders") or {}
        boards = status.get("boards") or {}
        # A status the last count read already (the reader failed since): what it names anew was named then.
        again = bool(last) and last.get("status_at") == status.get("updated_at")
        folders = sorted(f"{page}\t{folder}" for page, board in boards.items() for folder in board.get("other_folders") or [])
        found[file] = {"at": at.isoformat(timespec="seconds"), "status_at": status.get("updated_at"),
                       "unread": len(unread), "files": files,
                       "baseline": base if jumped(len(unread), base, files) else len(unread),
                       "rows": (status.get("new_unread") or unread)[:LIBRARY_LISTED],
                       "no_library": status.get("no_library") or [],
                       "failing": {page: {"name": f.get("name", page), "since": f.get("since")}
                                   for page, f in (status.get("failing") or {}).items()},
                       "no_years": {page: {"name": f.get("name", page), "since": f.get("since")}
                                    for page, f in (status.get("no_years") or {}).items()},
                       "pages_without_library": [] if again else status.get("new_pages_without_library") or [],
                       "vanished": [] if again else status.get("new_vanished") or [],
                       "cut_short": status.get("cut_short"),
                       "accepted": None if again else status.get("short_list_accepted"),
                       "minutes_not_replaced": [] if again else status.get("new_minutes_not_replaced") or [],
                       # Boards read with no meeting, named from a town's first count on (no silent zero).
                       "without_meetings": [] if again else status.get("new_boards_without_meetings") or [],
                       "names": {page: board.get("name", page) for page, board in boards.items()},
                       # A town's first count takes its folders as seen long before, so only those added later are named.
                       "other_folders": {f: seen.get(f, at.isoformat() if last else "") for f in folders}}
    return found or None


def library_problems(record: dict) -> list[str]:
    """What the daily alert says about a town's document libraries, from its run record (library_names())."""
    problems = []

    def listed(names: list[str]) -> str:
        names = [n.replace("|", "\\|") for n in names]
        return "; ".join(names[:LIBRARY_LISTED]) + (f" and {len(names) - LIBRARY_LISTED} more"
                                                    if len(names) > LIBRARY_LISTED else "")

    for file, counts in (record.get("library_names") or {}).items():
        at = parse_time(counts.get("at"))
        if jumped(counts["unread"], counts.get("baseline"), counts["files"]):
            rows = listed(counts.get("rows") or [])
            problems.append(f"document libraries: {counts['baseline']} to {counts['unread']} files whose names aren't "
                            f"read, of {counts['files']}" + (f" ({rows})" if rows else ""))
        if counts.get("cut_short"):
            problems.append(f"document libraries: {counts['cut_short']}")
        if counts.get("accepted"):
            problems.append(f"document libraries: {counts['accepted']}")
        if counts.get("vanished"):
            problems.append(f"document libraries: gone from the list, or their library from their page: "
                            f"{listed(counts['vanished'])}")
        if counts.get("no_library"):
            problems.append(f"document libraries: no library on the page of {', '.join(counts['no_library'])}")
        for failing in (counts.get("failing") or {}).values():
            since = parse_time(failing.get("since"))
            if at and since and at - since >= timedelta(days=LIBRARY_FAILING_DAYS):
                problems.append(f"document libraries: {failing['name']}'s library not read since {since.date()}")
        for lost in (counts.get("no_years") or {}).values():
            since = parse_time(lost.get("since"))
            problems.append(f"document libraries: {lost['name']}'s library has no folders of years since "
                            f"{since.date() if since else 'its last read'}")
        if counts.get("pages_without_library"):
            problems.append(f"document libraries: pages on the list with no library, not read as boards: "
                            f"{listed(counts['pages_without_library'])}")
        if counts.get("minutes_not_replaced"):
            problems.append(f"document libraries: other minutes for a meeting with minutes saved, not taken: "
                            f"{listed(counts['minutes_not_replaced'])}")
        if counts.get("without_meetings"):
            problems.append(f"document libraries: boards read with no meeting (no folders of years, or none of their "
                            f"files read): {listed(counts['without_meetings'])}")
        names = counts.get("names") or {}
        new = []
        for key, first in (counts.get("other_folders") or {}).items():
            first_seen = parse_time(first) if first else None
            if at and first_seen and at - first_seen < timedelta(days=LIBRARY_NEW_FOLDER_DAYS):
                page, _, folder = key.partition("\t")
                new.append(f"{names.get(page, page)}: {folder}")
        if new:
            problems.append(f"document libraries: folders with no year, not read: {listed(new)}")
    return problems


def parse_time(stamp: str | None) -> datetime | None:
    try:
        moment = datetime.fromisoformat(stamp) if stamp else None
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=timezone.utc) if moment and moment.tzinfo is None else moment


def filed_by_title_jumps(record: dict) -> list[str]:
    """What the daily alert says about a town's listings filed by their title, from its run record: each calendar
    whose count is above its baseline by a jump (jumped()), with a few of the rows."""
    problems = []
    for name, filed in (record.get("filed_by_title") or {}).items():
        if jumped(filed["count"], filed.get("baseline"), filed["listed"]):
            rows = "; ".join(r.replace("|", "\\|") for r in filed["rows"][:FILED_BY_TITLE_LISTED])
            problems.append(f"{name}: {filed['baseline']} to {filed['count']} listings filed under a committee their "
                            f"title names, of {filed['listed']}" + (f" ({rows})" if rows else ""))
    return problems


# Agenda summaries made with this prompt version or later give each item's action (pipeline/summarize.py
# ITEM_ACTIONS). Typed here: summarize.py keeps only each kind's current version (KINDS), not the one items' actions
# began with.
ITEM_ACTIONS_SINCE = 7
# The agendas counted: those summarized in the last ACTIONS_DAYS days, so a count reflects how the town's agendas fare
# now, and clears as new ones come in after a fix.
ACTIONS_DAYS = 30
# An agenda counts as giving every item one action, or nearly so, when it has at least ONE_ACTION_ITEMS items and one
# action is given for at least ONE_ACTION_SHARE of them.
ONE_ACTION_ITEMS = 4
ONE_ACTION_SHARE = 0.9
# The daily alert names a town whose agendas' item actions go wrong (agenda_actions()), once it has enough of them that
# a few agendas don't decide it: more than ACTIONS_TAKEN_SHARE of the actions given taken away by the check, of at
# least ACTIONS_LEAST given (the agenda's words for them aren't being copied, or found); more than ONE_ACTION_TOWN_SHARE
# of its agendas, of at least ONE_ACTION_AGENDAS, giving nearly every item one action; or the share of the items shown
# as referred or voted on, in the summaries made the newest way (made_by()), moved by ACTION_MIX_MOVE or more from those
# made the way before, of at least ACTION_MIX_LEAST items shown each.
ACTIONS_TAKEN_SHARE = 0.5
ACTIONS_LEAST = 20
ONE_ACTION_TOWN_SHARE = 0.8
ONE_ACTION_AGENDAS = 5
ACTION_MIX_MOVE = 0.2
ACTION_MIX_LEAST = 50
ACTION_MIX_WATCHED = ("referred", "vote")


def mix_moved(shown: dict, baseline: dict) -> list[tuple[str, float, float]]:
    """Each watched action (ACTION_MIX_WATCHED) whose share of the items shown moved from the baseline's by
    ACTION_MIX_MOVE or more: (action, share before, share now). None counted when either has too few items."""
    total, total_before = sum(shown.values()), sum(baseline.values())
    if total < ACTION_MIX_LEAST or total_before < ACTION_MIX_LEAST:
        return []
    moved = []
    for action in ACTION_MIX_WATCHED:
        share, share_before = shown.get(action, 0) / total, baseline.get(action, 0) / total_before
        if abs(share - share_before) >= ACTION_MIX_MOVE:
            moved.append((action, share_before, share))
    return moved


def made_by(record: dict) -> str:
    """What made an agenda summary's item actions as the page shows them, as specifically as the record says: the
    prompt's version and the model that answered it, and the fact check's version and its item actions' version
    (pipeline/factcheck.py VERSION, ITEM_ACTION_VERSION). The record keeps no engine version."""
    fc = record.get("fact_check") or {}
    return (f"prompt {record.get('prompt_version')} on {record.get('model') or 'an unnamed model'}, "
            f"check {fc.get('version')}.{fc.get('item_action_version')}")


def agenda_actions(data: Path, previous: dict, engine: str | None = None, at: datetime | None = None) -> dict | None:
    """How the town's agendas' item actions (pipeline/summarize.py split_items) fare, for the daily alert
    (agenda_action_problems()), which reads only run records. Of the agendas summarized in the last ACTIONS_DAYS with
    ITEM_ACTIONS_SINCE's prompt or later: how many there are; how many items have an action given, and how many of
    those the fact check took away (pipeline/factcheck.py item_action_problems(), kind "action"); how many agendas the
    meeting page groups by action at all (pipeline/build_site.py agenda_groups()); how many have ONE_ACTION_ITEMS items
    or more ("counted"), and how many of those give nearly every item one action ("one_action"); and the items the
    pages show under each action ("shown").

    For a change in that mix to be seen, the items shown are also counted by what made each summary (made_by()):
    "mix" is the newest such group's (the one with the summary made last), and "baseline" the mix of the group before
    it, from the previous run's record (previous). The baseline is kept while the newest group is another and has fewer
    than ACTION_MIX_LEAST items, or has moved from it (mix_moved()), so the alert names the move until it's fixed;
    otherwise it becomes the newest group's mix. It's never replaced by a mix of fewer than ACTION_MIX_LEAST items.
    None for a town with no such agenda and no baseline. (engine: unused, as every watched count is given it.)"""
    # Imported here, as listings is in activity(): the build and the check need the readers' packages.
    from pipeline import build_site, factcheck, summarize
    at = at or datetime.now(timezone.utc)
    since = at - timedelta(days=ACTIONS_DAYS)
    counts = {"agendas": 0, "given": 0, "taken_away": 0, "grouped": 0, "counted": 0, "one_action": 0,
              "shown": {a: 0 for a in summarize.ITEM_ACTIONS}}
    groups_made: dict[str, dict] = {}
    for path in sorted((data / "summaries").glob("*.json")):
        try:
            record = data_format.load("summary", path)
        except data_format.FormatError:  # a newer engine's record: left out of the count
            continue
        actions = record.get("item_actions") or []
        made = record.get("generated_at")
        if (factcheck.kind_of(record) != "agenda" or not actions or not made
                or (record.get("prompt_version") or 0) < ITEM_ACTIONS_SINCE or datetime.fromisoformat(made) < since):
            continue
        counts["agendas"] += 1
        given = [a for a in actions if a != "unstated"]
        counts["given"] += len(given)
        fc = record.get("fact_check") or {}
        counts["taken_away"] += sum(p["field"] == "item_actions" and p["kind"] == "action" for p in fc.get("problems") or [])
        if len(actions) >= ONE_ACTION_ITEMS:
            counts["counted"] += 1
            counts["one_action"] += max(map(given.count, set(given)), default=0) >= ONE_ACTION_SHARE * len(actions)
        group = groups_made.setdefault(made_by(record), {"last": made, "shown": {a: 0 for a in summarize.ITEM_ACTIONS}})
        group["last"] = max(group["last"], made, key=datetime.fromisoformat)
        groups = build_site.agenda_groups(factcheck.shown(record, record, "agenda"))
        if groups:
            counts["grouped"] += 1
            for action, items in groups:
                counts["shown"][action] = counts["shown"].get(action, 0) + len(items)
                group["shown"][action] = group["shown"].get(action, 0) + len(items)
    before = previous.get("agenda_actions") or {}
    base = before.get("baseline")
    newest = max(groups_made.items(), key=lambda g: datetime.fromisoformat(g[1]["last"]), default=None)
    counts["mix"] = {"made_by": newest[0], "shown": newest[1]["shown"]} if newest else before.get("mix")
    mix = counts["mix"]
    enough = mix is not None and sum(mix["shown"].values()) >= ACTION_MIX_LEAST
    if not base:
        # The first count: the group before the newest, if it has enough items, else the newest.
        earlier = [{"made_by": k, "shown": g["shown"]} for k, g in groups_made.items()
                   if mix and k != mix["made_by"] and sum(g["shown"].values()) >= ACTION_MIX_LEAST]
        base = max(earlier, key=lambda b: groups_made[b["made_by"]]["last"]) if earlier else (mix if enough else None)
    elif enough and (mix["made_by"] == base["made_by"] or not mix_moved(mix["shown"], base["shown"])):
        # The same group, counted again, or a newer one that hasn't moved from it: it's the baseline now.
        base = mix
    counts["baseline"] = base
    return counts if counts["agendas"] or base else None


def agenda_action_problems(record: dict) -> list[str]:
    """What the daily alert says about a town's agenda item actions, from its run record (agenda_actions())."""
    counts = record.get("agenda_actions")
    if not counts:
        return []
    problems = []
    if counts["given"] >= ACTIONS_LEAST and counts["taken_away"] > ACTIONS_TAKEN_SHARE * counts["given"]:
        problems.append(f"agenda item actions: {counts['taken_away']} of {counts['given']} given in the last "
                        f"{ACTIONS_DAYS} days taken away by the check")
    if counts["counted"] >= ONE_ACTION_AGENDAS and counts["one_action"] > ONE_ACTION_TOWN_SHARE * counts["counted"]:
        problems.append(f"agenda item actions: {counts['one_action']} of {counts['counted']} agendas in the last "
                        f"{ACTIONS_DAYS} days give nearly every item one action")
    base, mix = counts.get("baseline"), counts.get("mix")
    if base and mix and base["made_by"] != mix["made_by"]:
        for action, before, now in mix_moved(mix["shown"], base["shown"]):
            problems.append(f"agenda item actions: {action} went from {before:.0%} to {now:.0%} of the items shown, "
                            f"from summaries made with {base['made_by']} to {mix['made_by']}")
    return problems


def watched_problems(record: dict, name: str) -> list[str]:
    """What the daily alert says about a town's watched counts (watched_counts()), from its run record: what they
    found, and each that couldn't be counted. A record it can't read is skipped, with a warning, so one town's
    doesn't stop the alert."""
    whats = {key: what for key, what, _ in watched_counts()}
    try:
        problems = (filed_by_title_jumps(record) + agenda_action_problems(record) + library_problems(record)
                    + read_failure_problems(record))
        problems += [f"couldn't count {whats.get(key, key)}: {error}" for key, error in (record.get("count_errors") or {}).items()]
        return problems
    except (KeyError, TypeError, AttributeError, ValueError, ZeroDivisionError) as e:
        print(f"::warning::{name}: its run record's counts couldn't be read: {e!r}")
        return []


# Days back the run record counts the documents read, and those a reading of failed (fact_checks()): a share of
# these, not of every summary a town has, moves when a library update starts failing every new document of a kind.
READ_DAYS = 7


def read_since(at: str | None, since: str) -> bool:
    """Whether a record's read_at (an ISO time with its offset) is at or after since (UTC)."""
    try:
        return bool(at) and datetime.fromisoformat(at) >= datetime.fromisoformat(since)
    except (TypeError, ValueError):  # a read_at that isn't a time: not counted as recent
        return False


def fact_checks(data: Path, now: datetime | None = None) -> dict:
    """How the town's summaries fared against their documents (pipeline/factcheck.py), for the
    status page: how many summaries each result has ("not_yet": no check saved), how many of them
    the site holds something back from, how many decisions or agenda items it leaves out, how
    many vote counts the documents don't give it takes out of the text, and how many of their PDFs
    a reading of failed when last read ("read_failures": pipeline/summarize.py's with_failures()),
    how many were read with when kept ("read": read_at, which records from before it lack), and of
    those read in the last READ_DAYS, how many ("read_recently") and how many failed
    ("read_failures_recently"): a share that jumps when a library update fails every document of
    a kind (read_failure_jump()); how many of them had text the fact check read by a reading that changes it, a
    font with no map to characters or one in the Private Use Area ("read_decoded": factcheck.pages()); and how many
    write about the document the model was given rather than about the meeting ("about_input":
    factcheck.input_problems(), "No agenda appears in the document provided"), checked or not, whose words the site
    leaves out."""
    # Imported here, as listings is in activity(): factcheck needs the readers' packages.
    from pipeline import factcheck
    counts = {"summaries": 0, "ok": 0, "failed": 0, "weak": 0, "unchecked": 0, "not_yet": 0,
              "held_back": 0, "entries_not_shown": 0, "vote_counts_left_out": 0, "read_failures": 0,
              "read": 0, "read_recently": 0, "read_failures_recently": 0, "read_decoded": 0, "about_input": 0}
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=READ_DAYS)).isoformat(timespec="seconds")
    for path in sorted((data / "summaries").glob("*.json")):
        try:
            record = data_format.load("summary", path)
        except data_format.FormatError:  # a newer engine's record: left out of the count
            continue
        # A document filed as minutes that isn't any isn't shown, or checked.
        if record.get("is_minutes") is False:
            continue
        counts["summaries"] += 1
        counts["read_failures"] += bool(record.get("read_failures"))
        counts["read"] += bool(record.get("read_at"))
        counts["read_decoded"] += bool(record.get("read_decoded"))
        if read_since(record.get("read_at"), since):
            counts["read_recently"] += 1
            counts["read_failures_recently"] += bool(record.get("read_failures"))
        counts["about_input"] += bool(factcheck.input_problems(record, factcheck.kind_of(record)))
        fc = record.get("fact_check")
        if not fc:
            counts["not_yet"] += 1
            continue
        counts[fc["result"]] = counts.get(fc["result"], 0) + 1
        shown = factcheck.shown(record, record, factcheck.kind_of(record))
        counts["entries_not_shown"] += shown.get("not_shown", 0)
        counts["vote_counts_left_out"] += sum(p["kind"] == "tally" for p in fc["problems"])
        # Only a check against the document's full text fails, and what fails isn't shown.
        counts["held_back"] += fc["result"] == "failed"
    return counts


def fetched_reads(data: Path, now: datetime | None = None) -> dict:
    """How the PDFs the town's meetings hold fared when they were saved (pipeline/meeting_store.py's save_document():
    "has_text", None where pypdf couldn't read the file), counted as fact_checks() counts its summaries' readings: the
    documents with a check ("read"), those it failed ("read_failures"), and of those saved in the last READ_DAYS, how
    many ("read_recently") and how many failed ("read_failures_recently"). Each meeting's documents of every version
    are counted, from data/meetings/meetings.json; a town with none counts none."""
    counts = {"read": 0, "read_failures": 0, "read_recently": 0, "read_failures_recently": 0}
    path = data / "meetings" / "meetings.json"
    try:
        store = data_format.load("meetings", path, {})
    except (OSError, ValueError, data_format.FormatError) as e:  # the run's other steps say so: a count is never a reason for it to fail
        print(f"::warning::{data}: its saved documents' readings couldn't be counted ({type(e).__name__})")
        return counts
    if not isinstance(store, dict):
        return counts
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=READ_DAYS)).isoformat(timespec="seconds")
    for meeting in store.values():
        if not isinstance(meeting, dict):
            continue
        for field in ("agendas", "minutes"):
            docs = meeting.get(field)
            for doc in docs if isinstance(docs, list) else []:
                if not isinstance(doc, dict) or "has_text" not in doc:
                    continue
                failed = doc["has_text"] is None
                counts["read"] += 1
                counts["read_failures"] += failed
                if read_since(doc.get("fetched_at"), since):
                    counts["read_recently"] += 1
                    counts["read_failures_recently"] += failed
    return counts


# A town's documents whose readings failed are named, in the daily alert and on the status page, when the share of those
# read in the last READ_DAYS that failed is READ_FAILURES_MOVE or more above the share of those read before, and at
# least READ_FAILURES_LEAST failed: a PDF library update, or a source that starts sending something else, fails every
# document of a kind, while a town's few malformed files don't move its share. Each town is measured against its own
# earlier documents; one with fewer than READ_BASELINE_LEAST of them (a new town, or one whose summaries were read
# before read_at was kept) has no share to move from, and is named only when READ_FAILURES_ALONE or more of those
# read lately failed.
READ_FAILURES_MOVE = 0.2
READ_FAILURES_LEAST = 3
READ_BASELINE_LEAST = 20
READ_FAILURES_ALONE = 0.5
# The readings counted (run record key, what the alert calls them, what the status page calls them).
READ_COUNTS = (("fact_checks", "summaries' readings of their PDFs", "agendas and minutes read for a summary"),
               ("fetched_reads", "PDFs saved", "agendas and minutes saved"))


def read_failure_jump(counts: dict | None) -> tuple[int, int, float, float | None] | None:
    """Whether a town's readings jumped (READ_FAILURES_MOVE): (failed, read in the last READ_DAYS, that share, the
    share before, None with too few before to tell), else None. counts: fact_checks()'s or fetched_reads()'s, from
    its run record."""
    if not isinstance(counts, dict):
        return None
    try:
        recent, failed = int(counts.get("read_recently") or 0), int(counts.get("read_failures_recently") or 0)
        before = int(counts.get("read") or 0) - recent
        failed_before = int(counts.get("read_failures") or 0) - failed
    except (TypeError, ValueError):  # a record of another shape: nothing to say
        return None
    if failed < READ_FAILURES_LEAST or not recent:
        return None
    share = failed / recent
    if before < READ_BASELINE_LEAST or failed_before < 0:
        return (failed, recent, share, None) if share >= READ_FAILURES_ALONE else None
    base = failed_before / before
    # Rounded: a move of exactly READ_FAILURES_MOVE (3 of 10 from 10 of 100) is one, whatever the floats' last digit.
    return (failed, recent, share, base) if round(share - base, 9) >= READ_FAILURES_MOVE else None


def read_failure_problems(record: dict) -> list[str]:
    """What the daily alert says about a town whose readings of its documents jumped (read_failure_jump()): one line,
    as the alert keeps one a kind of problem a town."""
    found = []
    for key, what, _ in READ_COUNTS:
        jump = read_failure_jump(record.get(key))
        if jump:
            failed, recent, share, base = jump
            before = f"from {base:.0%} before" if base is not None else "too few before to compare"
            found.append(f"{failed} of {recent} {what} ({share:.0%}, {before})")
    return [f"documents read: in the last {READ_DAYS} days, failed a reading: {'; '.join(found)}"] if found else []


def read_failure_notes(record: dict | None) -> list[str]:
    """What the network's status page says of a town whose readings of its documents jumped (read_failure_jump()), in
    a reader's words: what couldn't be read, and what that leaves out. Empty where none did."""
    notes = []
    for key, _, what in READ_COUNTS:
        jump = read_failure_jump((record or {}).get(key))
        if jump:
            failed, recent, _, _ = jump
            notes.append(f"{failed} of the {recent} {what} in the last {READ_DAYS} days couldn't be read in full, "
                         f"more than before: their summaries and search may miss some of what they say.")
    return notes


def folder_bytes(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) if folder.is_dir() else 0


def launched(record: dict) -> bool:
    """Whether the town's site has been put up: its record's launched_at (set by the first run that published it), or,
    in a record from an engine before launched_at, any record at all (the town was up then; a town in its first
    fetches when this engine came is taken as launched). A town with no record, or whose record's launched_at is null,
    isn't: its site isn't published. For a network's own lists of towns to filter on."""
    if not record:
        return False
    return bool(record["launched_at"]) if "launched_at" in record else True


def launch_held(root: Path, name: str) -> str | None:
    """Why a town not yet launched isn't published by this run, or None if it may be: its listings hold meetings, and
    the launch check of its data as this run leaves it (pipeline/launch_check.py) passes, or has too few meetings held
    to tell and at least one held meeting has its agenda. Read again here, before publishing: the run record's is
    counted after."""
    data = root / TOWNS / name / "data"
    try:
        meetings = data_format.load("meetings", data / "meetings" / "meetings.json", {})
    except (OSError, ValueError, data_format.FormatError):
        meetings = {}
    if isinstance(meetings, dict) and isinstance(meetings.get("meetings"), list):
        meetings = meetings["meetings"]  # an older listing's shape
    if not isinstance(meetings, (dict, list)) or not meetings:
        return "its listings have no meetings yet"
    if (town_config(root, name).get("meetings") or {}).get("documents", True) is False:
        return None  # a town that collects no documents: its meetings are what it posts
    check = agenda_coverage(root, name)
    if check.get("error"):
        return f"its agendas couldn't be counted: {check['error']}"
    if check.get("checked"):
        problems = [p for p in check.get("problems") or [] if not p.startswith((" ", "Boards"))]
        return None if check.get("ok") else "its launch check failed: " + "; ".join(problems or ["see its run record"])
    if check.get("with_agenda", 0) >= 1:
        return None
    return f"no meeting held has an agenda yet ({check.get('why') or 'too few to tell'})"


def good(record: dict) -> bool:
    """A good update: the site was published, and the data isn't behind."""
    return bool(record.get("deployed")) and not record.get("stale")


def last_good(record: dict) -> str | None:
    """When a town last had a good update, from its run record (older records don't say, but may be one)."""
    if record.get("last_good_at"):
        return record["last_good_at"]
    return record.get("finished_at") if record.get("fetched", True) and good(record) else None


def no_meetings(root: Path, name: str, record: dict | None = None) -> bool:
    """Whether a town that has run has no meetings at all: its meeting fetch is an optional step, so a run
    whose every calendar failed (a city's site that never answers) still counts as a good update. From its run
    record's count of boards with meetings (activity()), so the daily alert needs only each town's record; a
    record from before that count, from the town's meetings."""
    record = run_record(root, name) if record is None else record
    if not record:
        return False
    if isinstance(record.get("activity"), dict) and "boards" in record["activity"]:
        return not record["activity"]["boards"]
    path = root / TOWNS / name / "data" / "meetings" / "meetings.json"
    if not path.exists():
        return False
    stored = data_format.load("meetings", path)
    # The store is the meetings by id; a list, or {"meetings": [...]}, in older ones.
    return not (stored["meetings"] if isinstance(stored, dict) and "meetings" in stored else stored)


# What the daily alert says of a town that has run and has no meetings at all.
NO_MEETINGS = "no meetings: none has ever been fetched"
# The corrections not shown that the daily alert lists for a town; the rest are counted.
CORRECTIONS_LISTED = 3


UNREAD_RECORD = "run record couldn't be read from the town data bucket"
# A town kept in its folder whose run record a newer engine wrote (run_record()).
NEWER_RECORD = "run record is in a format newer than this engine's"

# A town's last address alerts send ([alerts] follow), in its run record: written there by the job that sends them
# after its run (publick.org's workers/daily_aws.py alerts, for a town run on AWS), and kept by each later run's
# record until the next send replaces it. {"at": when it was tried, "result": "sent", "nothing" (nothing new to
# send) or "failed", "why": a short reason, "last_ok_at": the last send that didn't fail, "failed_since": the first
# of the failures in a row, for one that failed}. A town run elsewhere has none, and nothing is said of it.
ALERTS_SEND = "alerts_send"
# Hours after a town's last send was tried before the daily alert says none has been: a day's runs start from 09:05
# to 14:05 UTC and run up to 3 hours, so a daily send is never this far apart.
ALERTS_SEND_HOURS = 48
# How the daily alert's rows start a town's line about its address alerts.
ALERTS_SEND_PREFIX = "address alerts: "


def alerts_send_problem(record: dict, at: datetime, hours: float = ALERTS_SEND_HOURS) -> tuple[str, str | None] | None:
    """What the daily alert says of a town's last address alerts send (ALERTS_SEND in its run record), and since when:
    that it failed, and why (since the first of its failures in a row), or that none was tried for `hours` though the
    town has had a good update since its last (the send itself not run, or its result not saved; since it became
    overdue). A town without a good update since is listed for that, which is why no send was due. None for a send
    that went, or a record without one."""
    send = record.get(ALERTS_SEND)
    if not isinstance(send, dict):
        return None
    tried = send.get("at") if isinstance(send.get("at"), str) else None
    if send.get("result") == "failed":
        # One line of the issue's table: a page's newlines and pipes never break it.
        why = " ".join(str(send.get("why") or "no reason given").split())[:200].replace("|", "\\|")
        since = send.get("failed_since") if isinstance(send.get("failed_since"), str) else tried
        return f"{ALERTS_SEND_PREFIX}the last send failed ({why}), {tried or 'unknown'}", since
    when, good = alerts.parse(tried), alerts.parse(last_good(record))
    if when is None:
        return f"{ALERTS_SEND_PREFIX}none sent since unknown", None
    if when < at - timedelta(hours=hours) and good and good > when:
        overdue = (when + timedelta(hours=hours)).isoformat(timespec="seconds")
        return f"{ALERTS_SEND_PREFIX}none sent since {tried}", overdue
    return None


def follows_alerts(root: Path, name: str) -> bool:
    """Whether the town still sends address alerts ([alerts] follow) from the job that records them: its daily runs on
    AWS ([runs] daily = "aws"). A town moved back to the towns job, whose sends aren't recorded, keeps its last AWS
    send in its record, which says nothing now. A config that can't be read is taken to, so a send that failed isn't
    hidden by it."""
    try:
        config = town_config(root, name)
    except (SystemExit, OSError, ValueError, StopIteration):
        return True
    return bool((config.get("alerts") or {}).get("follow")) and (config.get("runs") or {}).get("daily") == "aws"


def behind(root: Path, hours: float = BEHIND_HOURS, at: datetime | None = None) -> list[dict]:
    """Towns without a good update in the last `hours`, whose figure checks keep failing (not behind
    yet, but worth knowing about), that have run and still have no meetings, or with a correction its
    build didn't show ([[meetings.corrections]]: its summary made again, its listing changed), or whose last
    run counted something going wrong in its listings or agendas (filed_by_title_jumps(),
    agenda_action_problems()), or whose governing body matches no board its meetings are listed under
    (governing_body()), or whose last address alerts send failed or is overdue (alerts_send_problem(): only for a town
    that still follows them, whose config is read for it), or whose record says a source's documents went missing or
    stopped downloading, a reader has had errors on every run for a week, or a calendar's links left out jumped or its
    past agendas waiting aren't going down (alerts.listed_alone()), with what their last run says went wrong."""
    at = at or datetime.now(timezone.utc)
    rows, alone_rows = [], []
    unread = unread_records(root)
    statuses = first_fetches_statuses(root, [t for t in town_dirs(root) if t not in unread
                                             and not launched(run_record(root, t))])
    refused = refusals(root)
    for name in town_dirs(root):
        record = run_record(root, name)
        if name in refused:
            # Its runs are refused at their pull for data a newer engine saved (pipeline/town_data.py's refuse_newer()):
            # whatever its last record says, it isn't run until an engine that reads its data is.
            rows.append({"folder": name, "last_good_at": last_good(record) if record else None,
                         "last_run_at": record.get("finished_at") if record else None,
                         "problems": [f"{alerts.NEWER_FORMAT_PREFIX}{n}" for n in refused[name]]})
            continue
        if name in unread:
            # Kept in the town data bucket alone, and its record couldn't be read: its folder's is old or none. Or kept
            # in its folder, whose record a newer engine saved (run_record()).
            newer = _NEWER_RECORDS.get(str(root.resolve()), {}).get(name)
            why = f"{NEWER_RECORD} ({newer})" if newer else UNREAD_RECORD
            rows.append({"folder": name, "last_good_at": None, "last_run_at": None, "problems": [why]})
            continue
        last = last_good(record)
        empty = no_meetings(root, name, record)
        watched = watched_problems(record, name)
        governing = alerts.governing_text(record.get("governing_body"))
        sending = alerts_send_problem(record, at)
        if sending and not follows_alerts(root, name):
            sending = None  # [alerts] follow taken out since: its last send says nothing now
        # A town not yet launched: why, and where its first fetches stand if they stopped or seem stuck.
        status = statuses.get(name, ...)
        unlaunched = not_launched_problems(name, record, at, status) if not launched(record) else []
        failed_steps = any(not s["ok"] for s in record.get("steps", []))
        if not launched(record) and not unlaunched and isinstance(status, dict) and not failed_steps:
            continue  # being added, its first fetches going and not stuck: nothing for anyone to do yet
        if not launched(record) and not unlaunched and status is not ...:
            unlaunched = ["not launched"]  # kept in the bucket alone, its first fetches ended or failing
        alone = alerts.listed_alone(record)
        if (not unlaunched and last and datetime.fromisoformat(last) >= at - timedelta(hours=hours) and not record.get("failing")
                and not empty and not record.get("corrections") and not watched and not governing and not sending
                and not alone):
            continue
        problems = [NO_MEETINGS] if empty else []
        problems += unlaunched
        problems += [s["name"] for s in record.get("steps", []) if not s["ok"]]
        problems += [f"{r['label']} behind" for r in record.get("sources") or [] if r.get("stale")]
        problems += [f"{label}: checks failing" for label in record.get("failing") or []]
        # A few of its corrections not shown, and how many more: the town's build log has each.
        corrections = [c.replace("|", "\\|") for c in record.get("corrections") or []]
        problems += [f"not shown: {c}" for c in corrections[:CORRECTIONS_LISTED]]
        if len(corrections) > CORRECTIONS_LISTED:
            problems.append(f"and {len(corrections) - CORRECTIONS_LISTED} more corrections not shown")
        problems += watched
        problems += alone
        if governing:
            problems.append("governing body: " + governing.replace("|", "\\|"))
        if sending:
            problems.append(sending[0])
        row = {"folder": name, "last_good_at": last, "last_run_at": record.get("finished_at"), "problems": problems}
        if sending and sending[1]:
            row["alerts_send_since"] = sending[1]  # when its sends started failing, or the last was tried, to date it by
        if unlaunched and isinstance(status, dict) and status.get("at"):
            row["first_fetches_at"] = status["at"]  # when its first fetches' state was last written, to date it by
        # A town listed only for what its record says while its update is good comes after those that aren't
        # updating, so the table's first rows (TABLE_ROWS) are the towns behind however many such findings there are.
        (alone_rows if alone and problems == alone else rows).append(row)
    return rows + failing_states(root) + gemini_refusals(root, hours, at) + alone_rows


# A town's first fetches on AWS still "going" this long after their last run ended are taken as stuck.
FIRST_FETCHES_STUCK_HOURS = 24
# Where a town's first fetches stand, under its prefix in the town data bucket (publick.org's workers/daily_aws.py).
FIRST_FETCHES_STATUS = "first-fetches.json"


def first_fetches_statuses(root: Path, names: list[str]) -> dict:
    """Where the first fetches of the towns named stand (<prefix>/first-fetches.json), for those kept in the town data
    bucket alone, read at once with one client: a status (dict), None if there's none, or an error's name. Towns not
    kept in the bucket alone, or with no bucket set, are left out."""
    store = store_towns(root)
    names = [n for n in names if n in store]
    if not names or not os.environ.get("TOWN_DATA_BUCKET"):
        return {}
    from concurrent.futures import ThreadPoolExecutor

    from pipeline import town_data
    try:
        client = town_data.make_client()
    except (town_data.TownDataError, ImportError) as e:
        return {n: type(e).__name__ for n in names}

    def read(name: str):
        try:
            s3 = town_data.Store(store[name], client=client)
            body = s3.get(s3.key(FIRST_FETCHES_STATUS))
            status = json.loads(body) if body else None
            return name, status if status is None or isinstance(status, dict) else "ValueError"
        except Exception as e:  # its own town's, never the report's
            return name, type(e).__name__
    with ThreadPoolExecutor(town_data.AT_ONCE) as pool:
        return dict(pool.map(read, names))


def not_launched_problems(name: str, record: dict, at: datetime, status) -> list[str]:
    """For a town not yet launched: why its last run didn't publish it (held_back), and, for a town kept in the town
    data bucket alone, its first fetches if they stopped, or are still going FIRST_FETCHES_STUCK_HOURS after their
    last run ended. status: first_fetches_statuses()'s for it (... for a town not kept there). None of these (first
    fetches going, no run held back yet): nothing, so towns being added don't fill the alert."""
    problems = [record["held_back"].replace("|", "\\|")] if record.get("held_back") else []
    if status is ...:
        return problems
    if isinstance(status, str):
        return problems + [f"first fetches: their state couldn't be read ({status})"]
    if status is None:
        return problems + ["first fetches: not started"]
    state, why = status.get("state"), str(status.get("why") or "").replace("|", "\\|")
    if state == "stopped":
        problems.append(f"first fetches stopped: {why}")
    elif state != "going" and not problems:
        # Done and not published (a run that didn't reach its publish), or a state this doesn't know: said so.
        problems.append("not launched" if state == "done" else f"not launched: first fetches {state!r}")
    elif state == "going":
        try:
            since = datetime.fromisoformat(status["at"])
            since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)  # a time with no zone is UTC
        except (KeyError, TypeError, ValueError):
            since = None
        if since is None or since < at - timedelta(hours=FIRST_FETCHES_STUCK_HOURS):
            problems.append(f"first fetches stuck: going, last run ended {status.get('at') or 'unknown'} ({why})")
    return problems


def town_config(root: Path, name: str) -> dict:
    """The town's config merged over the network's layers (pipeline/config.py), without its modules' checks."""
    return read_config(next((root / TOWNS / name / "config").glob("*.toml")), root)


def refresh_states(root: Path, now: datetime | None = None) -> dict:
    """Fetch the statewide sources for every state with towns in the network, into states/<state>/, and
    record how it went in states/<state>/status.json. A failure is recorded, not raised: the towns keep
    what was saved, and behind lists a state whose checks keep failing."""
    from importlib import import_module

    from pipeline.http import vendor_client

    now = now or datetime.now(timezone.utc)
    configs = [town_config(root, name) for name in town_dirs(root)]
    results = {}
    for code, module_name in STATEWIDE.items():
        towns = [c for c in configs if c.get("town", {}).get("state_abbr", "").upper() == code]
        if not towns:
            continue
        module = import_module(module_name)
        status_path = root / STATES / code.lower() / "status.json"
        previous = json.loads(status_path.read_text()) if status_path.exists() else {}
        status = {"state": code, "checked_at": now.isoformat(timespec="seconds")}
        try:
            client = vendor_client(None, module.USER_AGENT, delay=2.0)
            result = module.refresh(root / STATES, towns, client, now)
            status.update(ok=True, failures=0, error=None, last_ok_at=status["checked_at"], **result)
        except Exception as e:  # recorded for the daily alert; the towns keep what was saved
            status.update(ok=False, failures=previous.get("failures", 0) + 1, error=str(e)[:300],
                          last_ok_at=previous.get("last_ok_at"))
            print(f"::warning::{code} statewide sources: {e}")
        results[code] = status
        # Nothing fetched and nothing wrong, as before: the file stays as it is, so the run commits nothing.
        if status["ok"] and status.get("fetched") == 0 and previous.get("ok") and previous.get("exports") == status.get("exports"):
            continue
        write_atomic(status_path, json.dumps(status, indent=2) + "\n")
    return results


# The daily alert names Gemini when, in the towns' runs of the last `hours`, it refused at least this many YouTube
# videos the Data API reads as public, in at least GEMINI_REFUSED_TOWNS towns, and transcribed none. One video,
# or one town's, is a video not public to Gemini yet; many towns' at once, with nothing answered, is its key.
GEMINI_REFUSED = 3
GEMINI_REFUSED_TOWNS = 2


def gemini_refusals(root: Path, hours: float = BEHIND_HOURS, at: datetime | None = None) -> list[dict]:
    """A row for the daily alert when Gemini refuses many towns' public YouTube videos and transcribes none
    (GEMINI_REFUSED), from the towns' run records ("gemini", gemini_counts()): one row, not one per town."""
    at = at or datetime.now(timezone.utc)
    counted = []
    for name in town_dirs(root):
        gemini = run_record(root, name).get("gemini")
        if gemini and gemini.get("at") and datetime.fromisoformat(gemini["at"]) >= at - timedelta(hours=hours):
            counted.append(gemini)
    refused = sum(g["refused"] for g in counted)
    towns = sum(1 for g in counted if g["refused"])
    if refused < GEMINI_REFUSED or towns < GEMINI_REFUSED_TOWNS or any(g["transcribed"] for g in counted):
        return []
    return [{"folder": "Gemini (YouTube recordings)",
             "last_good_at": max((g["last_transcribed_at"] for g in counted if g.get("last_transcribed_at")), default=None),
             "last_run_at": max(g["at"] for g in counted),
             "problems": [f"refused {refused} YouTube videos the Data API reads as public, in {towns} towns, and "
                          "transcribed none: its key may have lost permission"]}]


def failing_states(root: Path) -> list[dict]:
    """Rows for the daily alert: states whose statewide checks have failed STATE_FAILURES times in a row."""
    rows = []
    for path in sorted((root / STATES).glob("*/status.json")):
        status = json.loads(path.read_text())
        if status.get("failures", 0) >= STATE_FAILURES:
            rows.append({"folder": f"{status['state']} statewide sources", "last_good_at": status.get("last_ok_at"),
                         "last_run_at": status.get("checked_at"),
                         "problems": [f"checks failing ({status['failures']} in a row): {status.get('error')}"]})
    return rows


# The towns the daily alert's table lists; the rest are counted (alerts.what_broke_text() above it groups every
# town by cause), so the issue stays within GitHub's size for one however many towns need attention.
TABLE_ROWS = 100


def behind_text(rows: list[dict], hours: float, limit: int = TABLE_ROWS) -> str:
    """The daily alert's table: one line per town behind, up to limit of them, or nothing."""
    if not rows:
        return ""
    lines = [f"{len(rows)} of the network's towns need attention: no good update (published, with fresh data) "
             f"in the last {hours:g} hours, a figure source whose checks keep failing, a correction that's no longer "
             f"shown and needs checking again, a jump in listings filed by their title or a problem with agenda item "
             f"actions in its last run, or a source whose documents or downloads stopped, a reader's errors on every "
             f"run for a week, or a calendar's links left out or past agendas falling behind. This issue is updated "
             f"after each daily run and closed when every town is caught up.", "", "| Town | Last good update | Last run | What went wrong |", "|---|---|---|---|"]
    for r in rows[:limit]:
        what = ", ".join(r["problems"]) or "no run since"
        if len(what) > ROW_TEXT:
            what = what[:ROW_TEXT - 1].rsplit(" ", 1)[0] + "…"
        lines.append(f"| {r['folder']} | {r['last_good_at'] or 'never'} | {r['last_run_at'] or 'never'} | {what} |")
    if len(rows) > limit:
        lines += ["", f"And {len(rows) - limit} more: `python -m pipeline.network alerts --json` lists every town by cause."]
    return "\n".join(lines) + "\n"


def town_platforms(data: Path, previous: dict, result: dict) -> dict[str, str]:
    """Each host's platform as last seen (pipeline/platforms.py): the last record's, then what the town's saved
    documents show, then what this run's pages showed. A failure to read them keeps the last record's."""
    seen = dict(previous.get("platforms") or {})
    try:
        from pipeline import platforms
        seen.update(platforms.stored(data))
    except Exception as e:  # noqa: BLE001 - the alert's platforms never stop a run
        print(f"::warning::platforms in the saved meetings couldn't be read: {e!r}")
    for s in (result.get("update") or {}).get("steps") or []:
        seen.update(s.get("platforms") or {})
    return dict(sorted(seen.items()))


def town_alert_problems(root: Path, name: str, record: dict) -> list[dict]:
    """A town's problems by cause, from its run record and config (alerts.town_problems()). A config that can't
    be read leaves its sources' platforms unknown, rather than stopping the alert."""
    try:
        config = town_config(root, name)
    except (SystemExit, OSError, ValueError) as e:
        print(f"::warning::{name}: its config couldn't be read for the alert: {e}")
        config = {}
    return alerts.town_problems(record, config, watched_problems(record, name))


# A row's "What went wrong" in the table, at most: a town's many corrections or sources behind don't take the
# issue past GitHub's size for one.
ROW_TEXT = 300


# The alert rows of a town not launched (not_launched_problems()), each its own cause: (row's start, kind, subject).
LAUNCH_CAUSES = (("not launched", "not_launched", "Not launched"),
                 ("first fetches stopped", "first_fetches_stopped", "First fetches"),
                 ("first fetches stuck", "first_fetches_stuck", "First fetches"),
                 ("first fetches: not started", "first_fetches_not_started", "First fetches"),
                 ("first fetches: their state", "first_fetches_unread", "First fetches"))
LAUNCH_PREFIXES = tuple(start for start, _, _ in LAUNCH_CAUSES)
LAUNCH_KEYS = {f"{kind}|{kind}" for _, kind, _ in LAUNCH_CAUSES}
# The cause of a town's address alerts not sent (alerts_send_problem()).
ALERTS_SEND_KEY = "alerts_send|alerts_send"


def launch_problem(text: str) -> dict:
    """An alert row's line about a town not launched, as its cause's problem."""
    _, kind, subject = next(c for c in LAUNCH_CAUSES if text.startswith(c[0]))
    return alerts.problem(f"{kind}|{kind}", subject, kind, alerts.MEETINGS, text)


# The network's known vendor blocks (pipeline/alerts.py read_blocks()), in its repository's root: kept by hand, an entry
# a vendor, and read by the alert alone, so changing it rebuilds no town (changed_towns()).
VENDOR_BLOCKS = "vendor-blocks.toml"


def vendor_blocks(root: Path) -> list[dict]:
    """The network's known vendor blocks (VENDOR_BLOCKS), or none without the file. An entry that can't be read is
    left out with a warning, so the towns it would cover stay in the alert's table."""
    path = root / VENDOR_BLOCKS
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        warn(f"{VENDOR_BLOCKS} couldn't be read: {e}")
        return []
    blocks, problems = alerts.read_blocks(text)
    for problem in problems:
        warn(f"{VENDOR_BLOCKS}: {problem}")
    return blocks


def alert(root: Path, hours: float = BEHIND_HOURS, at: datetime | None = None) -> dict:
    """The daily alert's parts: every row (behind()); the causes newly or still broken, and those the network's known
    vendor blocks account for (alerts.split_blocked()); the towns held up by those blocks alone (waiting); and the rows
    of every other town, the table's (listed)."""
    at = at or datetime.now(timezone.utc)
    rows = behind(root, hours, at)
    still, blocked = alerts.split_blocked(alert_causes(root, rows, at, hours), vendor_blocks(root))
    waiting = alerts.waiting_towns(still, blocked)
    return {"rows": rows, "listed": [r for r in rows if r["folder"] not in waiting], "causes": still,
            "blocked": blocked, "waiting": waiting}


def alert_causes(root: Path, rows: list[dict], at: datetime | None = None, hours: float = BEHIND_HOURS) -> list[dict]:
    """The causes behind the daily alert's rows (behind()), most urgent first (alerts.causes()): one pass over the
    run records of the towns listed, and a cause each for the network's own rows (a state's sources, Gemini)."""
    at = at or datetime.now(timezone.utc)
    towns, network_rows = [], []
    known = set(town_dirs(root))
    for row in rows:
        name = row["folder"]
        if name not in known:
            network_rows.append(row)
            continue
        record = run_record(root, name)
        launch = [launch_problem(p) for p in row["problems"] if p.startswith(LAUNCH_PREFIXES)]
        if launch and UNREAD_RECORD not in row["problems"] and not any(
                p.startswith((alerts.NEWER_FORMAT_PREFIX, NEWER_RECORD)) for p in row["problems"]):
            # A town not launched: why, and its first fetches, each its own cause; and what its record says, if any.
            problems = launch + (town_alert_problems(root, name, record) if record else [])
        elif any(p.startswith((alerts.NEWER_FORMAT_PREFIX, NEWER_RECORD)) for p in row["problems"]):
            # Refused for data a newer engine saved, or its folder's record is one: what its record says isn't why.
            problems = [alerts.problem("data_format|newer_format", "Data format", "newer_format", alerts.MEETINGS,
                                       "; ".join(p.removeprefix(alerts.NEWER_FORMAT_PREFIX) for p in row["problems"]))]
        elif UNREAD_RECORD in row["problems"]:
            # The bucket couldn't give the record, so what its folder has (none, or an old one) says nothing.
            problems = [alerts.problem("unread_record|unread_record", "Town data bucket", "unread_record",
                                       alerts.MEETINGS, UNREAD_RECORD)]
            record = {}
        elif not record:
            problems = [alerts.problem("no_run|no_run", "No run yet", "no_run", alerts.MEETINGS, "no run since")]
        elif row["problems"] and all(p.startswith(ALERTS_SEND_PREFIX) for p in row["problems"]):
            # Listed for its address alerts alone: what else its record holds didn't list it, so isn't a cause here.
            problems = []
        else:
            problems = town_alert_problems(root, name, record)
        if NO_MEETINGS in row["problems"]:
            problems.append(alerts.problem("no_meetings|no_meetings", "Meetings", "no_meetings", alerts.MEETINGS,
                                           NO_MEETINGS))
        problems += [alerts.problem(ALERTS_SEND_KEY, "Address alerts", "alerts_send", alerts.MEETINGS, p)
                     for p in row["problems"] if p.startswith(ALERTS_SEND_PREFIX)]
        if not problems:
            # Listed for no good update, with nothing in its record to say why.
            problems = [alerts.problem("no_good_update|no_good_update", "No good update", "no_good_update",
                                       alerts.MEETINGS, ", ".join(row["problems"]) or "no good update")]
        stamp = record.get("finished_at") or at.isoformat(timespec="seconds")
        # Without the record's problems_since (from before it), a problem keeping the town from a good update
        # started after its last one; any other, when, isn't known. Nor is it for those the run doesn't keep
        # (no run yet, no meetings).
        unkept = {"no_run|no_run", "no_meetings|no_meetings", "unread_record|unread_record", ALERTS_SEND_KEY,
                  *LAUNCH_KEYS}
        dated = {p["key"] for p in problems if p["key"] not in unkept
                 and ("problems_since" in record or (p["not_good"] and record.get("last_good_at")))}
        good = alerts.parse(record.get("last_good_at"))
        since = alerts.since_map(problems, record.get("problems_since"), stamp, record.get("last_good_at"))
        # A town's first fetches stopped or stuck: since their state was written, not since its last run, so the
        # cause's age doesn't start again every day.
        first_at = alerts.parse(row.get("first_fetches_at"))
        for p in problems:
            if first_at and p["key"].startswith("first_fetches_"):
                since[p["key"]] = first_at.isoformat(timespec="seconds")
                dated.add(p["key"])
        # A town's address alerts: since its sends started failing, or it became overdue.
        send_at = alerts.parse(row.get("alerts_send_since"))
        if send_at and ALERTS_SEND_KEY in since:
            since[ALERTS_SEND_KEY] = send_at.isoformat(timespec="seconds")
            dated.add(ALERTS_SEND_KEY)
        towns.append({"folder": name, "problems": problems, "dated": dated,
                      "listed_after": (good + timedelta(hours=hours)).isoformat() if good else None,
                      "since": since})
    found = alerts.causes(towns, at)
    extra = [alerts.network_cause(f"network:{r['folder']}|{'refused' if 'Gemini' in r['folder'] else 'statewide'}",
                                  r["folder"], "refused" if "Gemini" in r["folder"] else "statewide",
                                  "; ".join(r["problems"]), r.get("last_good_at"), at) for r in network_rows]
    return extra + found


# The steps of pipeline/coverage.py, as the report names them, in its order. Kept here, as the words
# for them: the network's home job runs this module with the standard library only.
COVERAGE_STEPS = {
    "summarized": "Summarized from the recording",
    "minutes": "Minutes came first",
    "transcribed": "Transcribed, not summarized yet",
    "waiting": "Recording found, not transcribed yet",
    "failed": "Recording found, couldn't be read",
    "unmatched": "Recording found, not matched to the meeting",
    "not_found": "No recording found on the town's sources",
    "no_source": "No source reads the board",
    "no_recordings": "The town reads no recordings",
}
COVERAGE_MISSES = [s for s in COVERAGE_STEPS if s not in ("summarized", "minutes")]
# Towns listed by name in the report, the most missed first; the rest are counted.
COVERAGE_TOWNS = 25
# A run record's count older than this isn't added up: the town is named as not counted.
COVERAGE_HOURS = 48


def recordings_text(root: Path, at: datetime | None = None) -> str:
    """The network's main boards' meetings of the last week, counted by how far each got toward a
    summary from its recording, from each town's run record (run.json, "recordings"): totals, the
    boards most often read by no source, and the towns with the most meetings missed. Its length
    doesn't grow with the network: COVERAGE_TOWNS towns are named, and the rest counted."""
    at = at or datetime.now(timezone.utc)
    counted, uncounted, shares = [], [], []
    for name in town_dirs(root):
        record = run_record(root, name)
        cov, finished = record.get("recordings"), record.get("finished_at")
        recent = finished and datetime.fromisoformat(finished) >= at - timedelta(hours=COVERAGE_HOURS)
        if cov and recent:
            counted.append((name, cov))
        else:
            uncounted.append(name)
        # Each town's meetings with a recording found (pipeline/recording_share.py), from the same record.
        if record.get("recording_share") and recent:
            shares.append((name, record["recording_share"]))
    held = sum(c["held"] for _, c in counted)
    steps = {s: sum(c["steps"].get(s, 0) for _, c in counted) for s in COVERAGE_STEPS}
    next_day = sum(c.get("next_day", 0) for _, c in counted)
    since = min((c["since"] for _, c in counted), default="")
    until = max((c["until"] for _, c in counted), default="")
    pct = lambda n: f"{n / held:.0%}" if held else "–"
    lines = [f"Main boards' meetings (governing body, school board, planning and zoning, and each town's "
             f"[meetings] main_boards) held {since} to {until} in {len(counted)} towns: **{held}**. "
             f"Summarized from the recording by the end of the next day: **{next_day}** ({pct(next_day)}).", "",
             "| Furthest step reached | Meetings | Share | Towns |", "|---|---|---|---|"]
    for key, label in COVERAGE_STEPS.items():
        towns = sum(1 for _, c in counted if c["steps"].get(key))
        lines.append(f"| {label} | {steps[key]} | {pct(steps[key])} | {towns} |")
    unread: dict[str, int] = {}
    for _, c in counted:
        for miss in c.get("misses", []):
            if miss["step"] == "no_source":
                board = " ".join(miss["board"].split())
                unread[board] = unread.get(board, 0) + 1
    if unread:
        top = sorted(unread.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        lines += ["", "Boards most often read by no source: " + ", ".join(f"{b} ({n})" for b, n in top) + "."]
    missed = sorted(((n, c) for n, c in counted if any(c["steps"].get(s) for s in COVERAGE_MISSES)),
                    key=lambda nc: (-sum(nc[1]["steps"].get(s, 0) for s in COVERAGE_MISSES), nc[0]))
    if missed:
        lines += ["", "| Town | Meetings | Next day | Where the others stopped |", "|---|---|---|---|"]
        for name, c in missed[:COVERAGE_TOWNS]:
            where = "; ".join(f"{m['date']} {m['board']}: {COVERAGE_STEPS[m['step']].lower()}"
                              + (f" ({m['detail']})" if m.get("detail") else "")
                              for m in c.get("misses", [])[:4])
            more = sum(c["steps"].get(s, 0) for s in COVERAGE_MISSES) - min(len(c.get("misses", [])), 4)
            lines.append(f"| {name} | {c['held']} | {c.get('next_day', 0)} | {where}"
                         + (f"; and {more} more" if more > 0 else "") + " |")
        if len(missed) > COVERAGE_TOWNS:
            lines.append(f"\nAnd {len(missed) - COVERAGE_TOWNS} more towns with meetings missed.")
    if uncounted:
        lines += ["", f"Not counted (no run record with a count from the last {COVERAGE_HOURS} hours): "
                  f"{len(uncounted)} towns" + (f": {', '.join(uncounted)}." if len(uncounted) <= 25 else ".")]
    # recording_share imports the readers' packages only when it counts, so its report runs with the standard
    # library, as this one does.
    from pipeline import recording_share
    if shares:
        lines += ["", f"## Meetings with a recording found, last {recording_share.WINDOW_DAYS // 7} weeks", "",
                  recording_share.report_text(shares).rstrip("\n")]
    return "\n".join(lines) + "\n"


# What pipeline/document_gaps.py counts, as the report names it. Kept here, as COVERAGE_STEPS are.
GAPS = {
    "no_documents": "Boards with no agenda or minutes",
    "no_minutes": "Boards with agendas but no minutes",
    "pairs": "Meetings likely listed twice",
    "beside": "Boards named once, at another board's meeting",
    "board_names": "Board names that may name one board",
}


def waits(found: dict | None) -> list[tuple[int, str, str]]:
    """A run record's readers waiting (document_gaps.waiting()), as (count, unit, reader): "290 meetings
    (opengov)". A record from before units were kept gives counts alone, read as meetings."""
    return [(w, "meetings", k.removesuffix("_status")) if isinstance(w, int)
            else (w["count"], w["unit"], k.removesuffix("_status")) for k, w in (found or {}).items()]


def documents_text(root: Path, at: datetime | None = None) -> str:
    """The network's recent meetings missing their agendas and minutes, from each town's run record
    (run.json, "documents"): how many boards and meetings each kind of gap has, and the towns with the
    most, each with a few of its own; and the public bodies the towns' readers find and leave out
    ("bodies_left_out"). Its length doesn't grow with the network: COVERAGE_TOWNS towns are named, and
    the rest counted."""
    at = at or datetime.now(timezone.utc)
    counted, uncounted, left_out = [], [], []
    for name in town_dirs(root):
        record = run_record(root, name)
        if isinstance(record.get("bodies_left_out"), dict) and record["bodies_left_out"]:
            left_out.append((name, record["bodies_left_out"]))
        gaps, finished = record.get("documents"), record.get("finished_at")
        if gaps and finished and datetime.fromisoformat(finished) >= at - timedelta(hours=COVERAGE_HOURS):
            counted.append((name, gaps))
        else:
            uncounted.append(name)
    since = min((g["since"] for _, g in counted), default="")
    until = max((g["until"] for _, g in counted), default="")
    held = sum(g["held"] for _, g in counted)
    lines = [f"Meetings held {since} to {until} in {len(counted)} towns: **{held}**. A board's documents can be "
             "posted where the town's sources don't read them, or listed under another name, or not posted at "
             "all: each line is a lead to look at.", "",
             "| | Count | Towns |", "|---|---|---|"]
    for key, label in GAPS.items():
        total = sum(g["counts"].get(key, 0) for _, g in counted)
        towns = sum(1 for _, g in counted if g["counts"].get(key))
        lines.append(f"| {label} | {total} | {towns} |")
    behind = [(n, waits(g.get("waiting"))) for n, g in counted if g.get("waiting")]
    if behind:
        units: dict[str, int] = {}
        for _, w in behind:
            for count, unit, _reader in w:
                units[unit] = units.get(unit, 0) + count
        lines.append(f"| Waiting for their documents, in this window | "
                     f"{', '.join(f'{c} {u}' for u, c in sorted(units.items()))} | {len(behind)} |")

    def score(g: dict) -> int:
        return (g["counts"].get("no_documents", 0) * 3 + (g["counts"].get("pairs", 0) + g["counts"].get("beside", 0)) * 2
                + g["counts"].get("no_minutes", 0) + g["counts"].get("board_names", 0))

    listed = sorted(((n, g) for n, g in counted if score(g) or g.get("waiting")), key=lambda ng: (-score(ng[1]), ng[0]))
    if listed:
        lines += ["", "| Town | No agenda or minutes | Likely listed twice | Named once, beside another | No minutes | "
                  "Names that may be one board | Waiting |",
                  "|---|---|---|---|---|---|---|"]
        for name, g in listed[:COVERAGE_TOWNS]:
            def some(key: str, show) -> str:
                items, more = g.get(key, []), g["counts"].get(key, 0)
                text = "; ".join(show(x) for x in items[:3])
                return text + (f"; and {more - 3} more" if more > 3 else "") if items else ""
            lines.append("| " + " | ".join([
                name,
                some("no_documents", lambda b: f"{b['board']} ({b['meetings']})"),
                some("pairs", lambda p: f"{p['date']} {p['board']} / {p['other']}"),
                some("beside", lambda p: f"{p['date']} {p['board']} / {p['other']}"),
                some("no_minutes", lambda b: f"{b['board']} ({b['meetings']})"),
                some("board_names", lambda p: f"{p['board']} / {p['other']}".replace("|", "/")),
                ", ".join(f"{c} {u} ({r})" for c, u, r in waits(g.get("waiting"))),
            ]) + " |")
        if len(listed) > COVERAGE_TOWNS:
            lines.append(f"\nAnd {len(listed) - COVERAGE_TOWNS} more towns.")
    # A meeting the site may show as scheduled that its town has cancelled, from the window's start on, upcoming
    # ones too: apart from the documents' gaps. The towns with an agenda that says so first, then those with a
    # calendar's note only; a few of each town's.
    status = sorted(((n, g) for n, g in counted
                     if g["counts"].get("cancel_notices") or g["counts"].get("status_notes")),
                    key=lambda ng: (-ng[1]["counts"].get("cancel_notices", 0), -ng[1]["counts"].get("status_notes", 0),
                                    ng[0]))
    if status:
        def total(key: str) -> tuple[int, int]:
            return (sum(g["counts"].get(key, 0) for _, g in counted), sum(1 for _, g in counted if g["counts"].get(key)))

        notices, notes = total("cancel_notices"), total("status_notes")
        lines += ["", f"Meetings listed as scheduled, from {since} on, that may be cancelled: **{notices[0]}** whose "
                  f"agenda's summary says so, in {notices[1]} towns, and **{notes[0]}** calendar notes with a status "
                  f"word no stamp reads, in {notes[1]} towns. Each is a lead to look at: a notice or a stamp no rule "
                  "reads as the meeting's status.", "",
                  "| Town | Agenda's summary says cancelled | Calendar's note with a status word |", "|---|---|---|"]

        def few(g: dict, key: str, show) -> str:
            items, more = g.get(key, []), g["counts"].get(key, 0)
            return "; ".join(show(x) for x in items[:3]) + (f"; and {more - 3} more" if more > 3 else "")

        def notice(c: dict) -> str:
            return f"{c['date']} {c['board']}".replace("|", "/")

        def note(c: dict) -> str:
            alike = f" (and {c['more']} more like it)" if c.get("more") else ""
            return f"{c['date']} {c['board']}: {c['note'][:60]}{alike}".replace("|", "/")

        for name, g in status[:COVERAGE_TOWNS]:
            lines.append(f"| {name} | {few(g, 'cancel_notices', notice)} | {few(g, 'status_notes', note)} |")
        if len(status) > COVERAGE_TOWNS:
            lines.append(f"\nAnd {len(status) - COVERAGE_TOWNS} more towns.")
    if left_out:
        left_out.sort(key=lambda nb: (-sum(len(v) for v in nb[1].values()), nb[0]))
        total = sum(len(v) for _, b in left_out for v in b.values())
        lines += ["", f"Public bodies a town's meeting reader finds and leaves out, as its config neither reads nor "
                  f"ignores them: **{total}**, in {len(left_out)} towns. Each is a lead: add one the town's site "
                  "should show to the table's `bodies`, or one left out on purpose to its `ignore`, with why.", "",
                  "| Town | Table | Bodies left out |", "|---|---|---|"]
        for name, found in left_out[:COVERAGE_TOWNS]:
            for table, names in sorted(found.items()):
                shown = "; ".join(names[:5]) + (f"; and {len(names) - 5} more" if len(names) > 5 else "")
                lines.append(f"| {name} | `[{table}]` | {shown.replace('|', '/')} |")
        if len(left_out) > COVERAGE_TOWNS:
            lines.append(f"\nAnd {len(left_out) - COVERAGE_TOWNS} more towns.")
    older = [(n, waits(g["backlog"])) for n, g in counted if g.get("backlog")]
    if older:
        named = "; ".join(f"{n}, " + ", ".join(f"{c} {u} ({r})" for c, u, r in w) for n, w in older[:COVERAGE_TOWNS])
        lines += ["", f"Still reading meetings older than the window, as a new town's first runs do: {named}"
                  + (f"; and {len(older) - COVERAGE_TOWNS} more towns." if len(older) > COVERAGE_TOWNS else ".")]
    if uncounted:
        lines += ["", f"Not counted (no run record with a count from the last {COVERAGE_HOURS} hours): "
                  f"{len(uncounted)} towns" + (f": {', '.join(uncounted)}." if len(uncounted) <= 25 else ".")]
    return "\n".join(lines) + "\n"


def officials_text(root: Path) -> str:
    """The network's officials lists to look at, from each town's run record (run.json, "officials"): a
    member the body's own page doesn't name, a page that names none of its members, or one that couldn't
    be read for a week (check_officials.UNREAD_DAYS). Empty when there's nothing to look at, and the issue is closed. Its length doesn't grow with
    the network: COVERAGE_TOWNS towns are named, and the rest counted."""
    listed, unchecked = [], []
    for name in town_dirs(root):
        checked = run_record(root, name).get("officials")
        if not checked:
            unchecked.append(name)
        elif checked["leads"]:
            listed.append((name, checked))
    if not listed:
        return ""
    lines = [f"{len(listed)} of the network's towns have officials to look at. Each body's members, as the "
             "town's config lists them, are looked for weekly on the body's own page (its `url`). A member the "
             "page doesn't name may have left, or be named another way there; a page that names none of the "
             "members probably doesn't list them, and a better `url` for the body fixes that. Nothing is changed "
             "by itself: once the list or the `url` is fixed, the town's next run checks it again.", "",
             "| Town | Body | Not named on its page | Page | Checked |", "|---|---|---|---|---|"]
    for name, checked in listed[:COVERAGE_TOWNS]:
        for lead in checked["leads"]:
            what = (f"(couldn't be read since {lead['since'][:10]}: {lead['error']})" if "error" in lead
                    else "(names none of its members)" if lead.get("none")
                    else ", ".join(lead["missing"][:5]) + (f", and {len(lead['missing']) - 5} more" if len(lead["missing"]) > 5 else ""))
            lines.append(f"| {name} | {lead['name']} | {what} | [page]({lead['url']}) | {checked['checked_at'][:10]} |")
    if len(listed) > COVERAGE_TOWNS:
        lines.append(f"\nAnd {len(listed) - COVERAGE_TOWNS} more towns.")
    if unchecked:
        lines += ["", f"Not checked yet: {len(unchecked)} towns" + (f": {', '.join(unchecked)}." if len(unchecked) <= 25 else ".")]
    return "\n".join(lines) + "\n"


def town_ledger(root: Path, name: str, client=None) -> dict:
    """The town's ledger: the private store's with its keys (or a stand-in client), its data/summary-costs.json
    imported there first if the store has none for it yet; else that file's."""
    data = root / TOWNS / name / "data"
    if client is None and not cost_log.private_configured():
        return cost_log.read_json(data / SUMMARY_LEDGER) or {}
    prefix = cost_log.town_prefix(town_config(root, name), slug(root, name))
    store = cost_log.BucketStore(client or cost_log.private_client(), os.environ.get("PRIVATE_BUCKET", ""), prefix,
                                 data)
    return store.import_ledger()


def network_spent(root: Path, towns: list[str], today: date, client) -> float:
    """What the network's towns spent this month, from the private store's running total (cost_log's
    NetworkTotal): one read, however many towns.

    The month's total is complete once every town is in it. When it isn't yet, a new month whose previous
    month's total was complete starts from it as it is (every run since has written its town's entry, and a
    town without one has spent nothing); otherwise (the first month with a total) each town missing from it
    is filled from its ledger, once. Either way, a town missing from it whose data/summary-costs.json is still
    in git (new to the private store) has that ledger imported first and its month added."""
    month = today.strftime("%Y-%m")
    store = cost_log.NetworkTotal(client, os.environ.get("PRIVATE_BUCKET", ""))
    prefixes = {name: cost_log.town_prefix(town_config(root, name), slug(root, name)) for name in towns}
    try:
        total, _ = store.read(month)
    except cost_log.StoreError as e:
        # The total can't be read: every town's ledger, as before there was one.
        print(f"::warning::budget: {e}; read from each town's ledger", file=sys.stderr)
        return sum(cost_log.month_cost(town_ledger(root, name, client).get(month, {})) for name in towns)
    found = (total or {}).get("towns", {})
    fill = [name for name, prefix in prefixes.items() if prefix not in found
            and (root / TOWNS / name / "data" / SUMMARY_LEDGER).exists()]
    if not (total or {}).get("complete"):
        previous, _ = store.read((today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m"))
        if not (previous or {}).get("complete"):
            fill = [name for name, prefix in prefixes.items() if prefix not in found]
    costs = {prefixes[name]: round(cost_log.month_cost(town_ledger(root, name, client).get(month, {})), 6)
             for name in fill}

    def change(total):
        total = total or {"towns": {}}
        added = {prefix: cost for prefix, cost in costs.items() if prefix not in total["towns"]}
        if not added and total.get("complete"):
            return None
        total["towns"].update(added)
        total["complete"] = True
        return total

    if costs or not (total or {}).get("complete"):
        try:
            total = store.update(month, change) or {"towns": {}}
        except cost_log.StoreError as e:
            # Towns' runs still writing it: what was read, with the ledgers read here, and complete next time.
            print(f"::warning::budget: {e}; counted without writing it", file=sys.stderr)
            total = {"towns": {**costs, **(total or {}).get("towns", {})}}
    return sum(total["towns"].get(prefix, 0.0) for prefix in prefixes.values())


def summary_budget(root: Path, monthly: float, towns_in_run: int, today: date | None = None, client=None) -> dict:
    """Each town's share, for one run, of what's left of the month's summary budget.

    allowance is what's left beyond the other towns' floors, split among the run's
    towns, which run side by side. Every town has a floor for each day left in the
    month (TOWN_FLOOR_SHARE of its even share of a day): the floors for the days
    after today, and today's for the towns not in this run, are kept back, so one
    town can't spend what the others need for the rest of the month. When what's
    left doesn't cover the floors, each town in the run gets its floor for today.
    backlog_allowance paces older documents over the rest of the month: what's
    left beyond a reserve for new documents, spread over the days left and every
    town in the network (each has one daily run). Both are given as a fraction of the month's budget
    (allowance_share, backlog_share), made from the unrounded amounts so a share under a cent isn't lost,
    which is what the network's workflow passes on, with used_share, the fraction of the budget spent:
    amounts stay out of its public log. The amounts themselves are shown rounded down to the cent."""
    today = today or datetime.now(NETWORK_TZ).date()
    month = today.strftime("%Y-%m")
    towns = town_dirs(root)
    if client is None and cost_log.private_configured():
        client = cost_log.private_client()
    if client is not None:
        spent = network_spent(root, towns, today, client)
    else:
        # A summary (and one made again since), a cut-off request, a transcription, or a translation:
        # all paid for this month (cost_log.COSTS).
        spent = sum(cost_log.month_cost(town_ledger(root, name).get(month, {})) for name in towns)
    left = max(monthly - spent, 0.0)
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_left = days_in_month - today.day + 1
    in_run = max(towns_in_run, 1)
    floor = TOWN_FLOOR_SHARE * monthly / days_in_month / max(len(towns), 1)
    kept = floor * len(towns) * (days_left - 1) + floor * max(len(towns) - in_run, 0)
    allowance = min(left / in_run, max((left - kept) / in_run, floor))
    backlog = max(left - monthly * NEW_DOCUMENTS_RESERVE, 0.0) / days_left / max(len(towns), 1)
    cents = lambda x: math.floor(x * 100) / 100
    share = lambda x: round(x / monthly, 10) if monthly > 0 else 0.0
    backlog = min(backlog, allowance)
    return {"month": month, "budget": monthly, "spent": round(spent, 2), "left": round(left, 2),
            "floor": cents(floor), "kept_for_floors": round(kept, 2),
            "allowance": cents(allowance), "backlog_allowance": cents(backlog),
            "allowance_share": share(allowance), "backlog_share": share(backlog),
            "used_share": round(spent / monthly, 4) if monthly > 0 else 1.0, "within_budget": spent < monthly}


# What the budget step prints for the network's workflow: no amounts.
SHARE_FIELDS = ("month", "allowance_share", "backlog_share", "used_share", "within_budget")


def printed_shares(budget: dict) -> dict:
    """SHARE_FIELDS as the budget step prints them: each town's shares as text in fixed point ("0.0000074000"),
    which a share under 0.0001 of the budget would otherwise be printed in an exponent's form ("7.4e-06"), whose
    "e" the network's workflow, passing the digits on as letters, can't tell from a digit's letter."""
    return {k: f"{budget[k]:.10f}" if k in ("allowance_share", "backlog_share") else budget[k] for k in SHARE_FIELDS}


def budget_note(budget: dict, towns_in_run: int) -> str:
    """The budget in words for the run's log, as fractions of the month's budget."""
    used = f"{budget['used_share']:.0%} of the month's summary budget used"
    if not budget["within_budget"]:
        return f"{budget['month']}: {used}: over budget, so the run's {towns_in_run} towns get no share of it."
    return (f"{budget['month']}: {used}; each of the run's {towns_in_run} towns may use up to "
            f"{budget['allowance_share']:.2%} of it, {budget['backlog_share']:.2%} for older documents.")


def check_ledgers(root: Path, towns: list[str] | None = None) -> bool:
    """Each town's cost logs checked against its files, a step of its own (pipeline.summarize ledger
    --check); whether every town's agree."""
    results = []
    for name in towns or town_dirs(root):
        env = town_env(root, name)
        results.append(step("Check the cost log", [sys.executable, "-m", "pipeline.summarize", "ledger", "--check",
                                                    "--town", env["TOWN"]], keyed(env, PRIVATE_KEYS),
                            root / TOWNS / name, None))
    return all(r["ok"] for r in results)


def report(reports: Path) -> tuple[str, bool]:
    """A table of every town in the run, and whether the run succeeded: a run that fetches does
    (the daily alert lists the towns behind) unless it published none of its towns; one that only
    builds fails if a town does. The towns a fetching run didn't publish are named in the heading."""
    results = sorted((json.loads(p.read_text()) for p in reports.glob("*.json")), key=lambda r: r["folder"])
    lines = ["| Town | Result | Data | Failed steps |", "|---|---|---|---|"]
    for r in results:
        failed = [s["name"] for s in r["steps"] if not s["ok"]]
        failed += [f"{s['name']} (fetch)" for s in (r.get("update") or {}).get("steps", []) if not s["ok"]]
        status = ("published" if r["deployed"] else "built") if r["ok"] else "**failed**"
        data = "**stale**" if r["stale"] else "fresh"
        if r.get("failing"):
            data += f"; **checks failing**: {', '.join(r['failing'])}"
        lines.append(f"| {r['folder']} | {status} | {data} | {', '.join(failed) or '–'} |")
    bad = [r for r in results if not r["ok"] or r["stale"] or r.get("failing")]
    unpublished = [r for r in results if fetched(r) and not r["deployed"]]
    heading = f"{len(results)} towns; {len(bad)} need attention" if results else "No towns ran"
    if unpublished:
        heading += f"; **{len(unpublished)} not published**: {', '.join(r['folder'] for r in unpublished)}"
    mirror = [r["folder"] for r in results if r.get("mirror") and not r["mirror"]["ok"]]
    if mirror:
        heading += (f"; **{len(mirror)} not published to the second sites bucket**: {', '.join(mirror[:5])}"
                    + (" and more" if len(mirror) > 5 else ""))
    failed = [r for r in results if not r["ok"] and not fetched(r)]
    # A run that fetched and published none of its towns fails, so it can't look like success.
    nothing_published = bool(results) and len(unpublished) == len(results)
    if nothing_published:
        heading += "\n\nNo town in this run was published: every site still shows its version from before."
    taken = actions_taken_line(results)
    return (f"## {heading}\n\n" + "\n".join(lines) + "\n" + (f"\n{taken}\n" if taken else ""),
            not failed and not nothing_published)


# The most towns actions_taken_line() names, those whose agendas had the most item actions taken away.
ACTIONS_TAKEN_NAMED = 5


def actions_taken_line(results: list[dict]) -> str | None:
    """One line under the run's table: of the agenda item actions the towns in the run gave in the last ACTIONS_DAYS
    (each run record's agenda_actions()), how many the fact check took away, summed over the towns, and the towns with
    the most. An action taken away leaves its item shown without it, and an agenda with too few left isn't grouped at
    all, which no town's own alert says until most of its actions are taken away (ACTIONS_TAKEN_SHARE). None where no
    town in the run counted any."""
    counted = [(r["folder"], r["agenda_actions"]) for r in results if isinstance(r.get("agenda_actions"), dict)]
    given = sum(c.get("given") or 0 for _, c in counted)
    if not given:
        return None
    taken = sorted(((c.get("taken_away") or 0, folder) for folder, c in counted), key=lambda t: (-t[0], t[1]))
    most = [f"{folder} ({n})" for n, folder in taken[:ACTIONS_TAKEN_NAMED] if n]
    return (f"Agenda item actions, last {ACTIONS_DAYS} days: {sum(n for n, _ in taken)} of {given} given taken away by "
            f"the check, in {sum(1 for n, _ in taken if n)} of {len(counted)} towns" + (f"; most: {', '.join(most)}" if most else "")
            + ".")


def fetched(record: dict) -> bool:
    # Records from before "fetched" was kept: a fetching run's has the update's result.
    return record.get("fetched", record.get("update") is not None)


def town_features(config: dict) -> set[str]:
    """What an engine update or a daily worker change could break in one town but not another: its state, each
    table of its config (311, permits, Drive folders, a digest...), each kind of source its meetings come from, and
    each runner its [runs] table names (its daily runs on AWS, through the daily worker)."""
    meetings = config.get("meetings", {})
    runs = config.get(RUNS_TABLE, {})
    return ({f"state:{config.get('town', {}).get('state')}"}
            | {f"table:{key}" for key in config if key not in ("slug", "site", "town")}
            | {f"meetings:{key}" for key, value in meetings.items() if isinstance(value, dict) and key != "aliases"}
            | ({f"{RUNS_TABLE}:{key}={value}" for key, value in runs.items() if isinstance(value, str)}
               if isinstance(runs, dict) else set()))


def canaries(root: Path, towns: list[str] | None = None) -> list[str]:
    """The fewest towns (picked greedily, the one adding the most first, by name on a tie) that between them
    have every feature (town_features) of the towns given, or of every town."""
    features = {name: town_features(town_config(root, name)) for name in (towns or town_dirs(root))}
    left, picked = set().union(*features.values()) if features else set(), []
    while left:
        name = min(features, key=lambda n: (-len(features[n] & left), n))
        picked.append(name)
        left -= features[name]
    return sorted(picked)


def sample(towns: list[str], size: int, turn: int, within: int | None = None) -> list[str]:
    """A rotating sample of the towns, about size of them: the towns are dealt into slices by each name's hash, as
    many slices as there are runs of size among them (at least one, and at most within, with within), and the turn
    takes slice turn mod slices. So any that many turns in a row take every town once, and a town's slice depends
    only on its name and the number of slices: adding or removing towns moves no other town while that number holds,
    as it does once there are size x within towns or more (then within slices, of about towns / within each). The
    same towns and turn give the same sample on any machine."""
    if size > 0:
        slices = max(1, min(len(towns) // size, within or len(towns)))
    elif within and within > 0:
        slices = within
    else:
        return []
    return sorted(t for t in towns if int(hashlib.sha256(t.encode()).hexdigest(), 16) * slices >> 256 == turn % slices)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--slots", type=int, default=1, help="runs a day the towns are spread over")
    p.add_argument("--slot", type=int, help="which of those runs this is (default: all towns)")
    p.add_argument("--towns", help="only these town folders, comma-separated")
    p.add_argument("--changed", type=Path, help="a file listing changed paths; only towns they touch")
    p.add_argument("--engine-canaries", action="store_true", help="with --changed and --since, a publish's: "
                   "engine-version moved to a newer release, or a change to the daily worker "
                   f"({', '.join(WORKER_FILES)}), publishes the canaries alone, and every other town takes it at its "
                   "next daily run (up to about a day later). To publish every town at once (an urgent fix), plan without "
                   "--changed (the network workflow run by hand with no towns and no fetch)")
    p.add_argument("--sample", type=int, default=0, metavar="N", help="with --engine-canaries, where it takes the "
                   "canaries alone, also N of the other towns, a rotating sample: the check of an engine move's pull "
                   "request")
    p.add_argument("--sample-within", type=int, metavar="TURNS", help="with --sample, a sample large enough that "
                   "every other town is taken within this many turns (more than N once there are more than N x TURNS)")
    p.add_argument("--turn", type=int, default=0, help="with --sample, which turn of the rotation this is (the "
                   "number of moves so far, say): consecutive turns take the next slice of the towns")
    p.add_argument("--since", help="with --changed, the commit they changed since: a town config changed in its "
                   "[runs] table alone touches no town")
    p.add_argument("--batch-size", type=int, default=4)
    p.add_argument("--due-hours", type=float, help="only towns whose last full fetch finished this many hours ago")
    p.add_argument("--unread", type=Path, help="a file to list, one a line, the towns --due-hours left out: kept "
                   "in the town data bucket alone, their run records couldn't be read, so whether they're due isn't known")
    r = sub.add_parser("run")
    r.add_argument("--root", type=Path, default=Path.cwd())
    r.add_argument("--towns", required=True, help="town folders, comma- or space-separated")
    r.add_argument("--fetch", action="store_true", help="fetch new data first")
    r.add_argument("--collect", action="store_true",
                   help="collect each town's batch of summaries, if it has one, then build and publish it again")
    r.add_argument("--ready", action="store_true",
                   help="with --collect, only a batch that has already ended; one still running is left")
    r.add_argument("--sources", choices=["all", "meetings", "figures", "311"], default="all",
                   help="with --fetch, which data to fetch (pipeline.update's groups)")
    r.add_argument("--force", action="store_true",
                   help="with --fetch, check every figure source, due or not (pipeline.update --force)")
    r.add_argument("--step", action="append", default=[], metavar="NAME",
                   help="with --fetch, fetch only this step of pipeline.update (its name, as a run's update lists it: "
                        "a step put off because its vendor was busy); repeatable")
    r.add_argument("--deploy", action="store_true", help="publish each site that passes its checks")
    r.add_argument("--reports", type=Path, help="folder for each town's result")
    r.add_argument("--step-timeout", type=float, default=STEP_TIMEOUT)
    r.add_argument("--sample-checks", action="store_true",
                   help="run the browser checks on a sample of pages (site_checks/pages.py), as a daily run does")
    s = sub.add_parser("report")
    s.add_argument("reports", type=Path)
    b = sub.add_parser("behind")
    b.add_argument("--root", type=Path, default=Path.cwd())
    b.add_argument("--hours", type=float, default=BEHIND_HOURS)
    b.add_argument("--new-since", type=Path, metavar="FILE",
                   help="print only a comment naming the causes not in this earlier text of the issue, or that "
                        "reach more towns than it said")
    al = sub.add_parser("alerts", help="the daily alert's towns grouped by cause, most urgent first, from the run "
                                       "records (pipeline/alerts.py)")
    al.add_argument("--root", type=Path, default=Path.cwd())
    al.add_argument("--hours", type=float, default=BEHIND_HOURS)
    al.add_argument("--json", action="store_true", help="every cause, as JSON, with new and worse marked, "
                    "and apart those a known vendor block accounts for")
    rc = sub.add_parser("recordings", help="the main boards' meetings of the last week by how far each got "
                                           "toward a summary from its recording, and each town's meetings of the "
                                           "last four weeks with a recording found, from the run records")
    rc.add_argument("--root", type=Path, default=Path.cwd())
    dc = sub.add_parser("documents", help="the last 90 days' meetings missing their agendas and minutes, from the "
                                          "run records")
    dc.add_argument("--root", type=Path, default=Path.cwd())
    oc = sub.add_parser("officials", help="the officials lists whose members their bodies' own pages don't all name, "
                                          "from the run records")
    oc.add_argument("--root", type=Path, default=Path.cwd())
    st = sub.add_parser("states")
    st.add_argument("--root", type=Path, default=Path.cwd())
    wd = sub.add_parser("words", help="join every town's ordinary words (towns/*/data/words.txt) into the network's "
                                      "(states/words.txt), which every town's checks read")
    wd.add_argument("--root", type=Path, default=Path.cwd())
    gs = sub.add_parser("get", help="download the files named (paths under a town's data/) of every town kept in the "
                                    "town data bucket alone into its folder; fails if a town couldn't be read")
    gs.add_argument("--file", action="append", required=True, help="a path under data/ (repeat)")
    gs.add_argument("--root", type=Path, default=Path.cwd())
    m = sub.add_parser("budget")
    m.add_argument("--root", type=Path, default=Path.cwd())
    m.add_argument("--monthly", type=float,
                   help="the network's monthly summary budget, in dollars (default: SUMMARY_BUDGET, SUMMARY_BUDGET_MONTH)")
    m.add_argument("--towns-in-run", type=int, required=True)
    sub.add_parser("build-inputs", help="the paths a town's build reads, one a line, as a workflow's paths: filter "
                   "writes them")
    c = sub.add_parser("canaries")
    c.add_argument("--root", type=Path, default=Path.cwd())
    lg = sub.add_parser("ledgers")
    lg.add_argument("--root", type=Path, default=Path.cwd())
    lg.add_argument("--towns", help="only these town folders, comma-separated")
    args = parser.parse_args()

    if args.command == "build-inputs":
        print("\n".join(build_inputs()))
        return 0
    if args.command == "canaries":
        print(" ".join(canaries(args.root.resolve())))
        return 0
    if args.command == "plan":
        if args.slot is not None and not 0 <= args.slot < args.slots:
            raise SystemExit(f"--slot must be between 0 and {args.slots - 1}")
        changed = args.changed.read_text().split() if args.changed else None
        only = args.towns.split(",") if args.towns else None
        print(json.dumps(plan(args.root.resolve(), args.slots, args.slot, only, changed, max(args.batch_size, 1),
                              args.due_hours, since=args.since if changed is not None else None,
                              engine_canaries=args.engine_canaries, sample_size=args.sample,
                              sample_within=args.sample_within, turn=args.turn)))
        if args.unread:
            left_out = _LEFT_OUT.get(str(args.root.resolve()), set())
            args.unread.write_text("".join(f"{t}\n" for t in sorted(left_out)))
        return 0
    if args.command == "run":
        root = args.root.resolve()
        if args.fetch and args.collect:
            raise SystemExit("--collect is a run of its own, after the one that fetched")
        if args.ready and not args.collect:
            raise SystemExit("--ready goes with --collect")
        if args.force and not args.fetch:
            raise SystemExit("--force goes with --fetch")
        if args.step and not args.fetch:
            raise SystemExit("--step goes with --fetch")
        results = [run_town(root, name, args.fetch, args.deploy, args.reports, args.step_timeout, args.sample_checks,
                            args.sources, args.collect, args.ready, args.force, tuple(args.step))
                   for name in args.towns.replace(",", " ").split()]
        for result in results:
            if not result["ok"]:
                level = "warning" if args.fetch or args.collect else "error"
                print(f"::{level}::{result['folder']}: " + ", ".join(s["name"] for s in result["steps"] if not s["ok"]))
        # A fetching run keeps going when a town fails: its data is committed, and the daily alert says so.
        # So does collecting: the site its fetching run published stays up.
        return 0 if args.fetch or args.collect or all(r["ok"] for r in results) else 1
    if args.command == "behind":
        # Towns held up only by a known vendor block aren't the issue's: with no other town listed it prints nothing,
        # and the workflow closes the issue.
        parts = alert(args.root.resolve(), args.hours)
        if args.new_since:
            print(alerts.new_causes_text(parts["causes"], args.new_since.read_text(encoding="utf-8")), end="")
        elif parts["listed"]:
            print(alerts.what_broke_text(parts["causes"]) + "\n" + behind_text(parts["listed"], args.hours)
                  + alerts.blocked_text(parts["blocked"]), end="")
        return 0
    if args.command == "alerts":
        at = datetime.now(timezone.utc)
        parts = alert(args.root.resolve(), args.hours, at)
        if args.json:
            print(json.dumps({"generated_at": at.isoformat(timespec="seconds"), "towns": len(parts["listed"]),
                              "causes": parts["causes"], "blocked_by_vendor": parts["blocked"],
                              "towns_waiting_on_a_vendor": sorted(parts["waiting"])}, indent=2))
        else:
            print(alerts.what_broke_text(parts["causes"]) + alerts.blocked_text(parts["blocked"]), end="")
        return 0
    if args.command == "recordings":
        print(recordings_text(args.root.resolve()), end="")
        return 0
    if args.command == "documents":
        print(documents_text(args.root.resolve()), end="")
        return 0
    if args.command == "officials":
        print(officials_text(args.root.resolve()), end="")
        return 0
    if args.command == "states":
        print(json.dumps(refresh_states(args.root.resolve()), indent=2))
        return 0
    if args.command == "words":
        from pipeline import translate
        print(json.dumps(translate.write_network_words(args.root.resolve()), indent=2))
        return 0
    if args.command == "get":
        result = get_stored(args.root.resolve(), args.file)
        print(json.dumps(result, indent=2))
        return 1 if result["failed"] else 0
    if args.command == "budget":
        month = datetime.now(NETWORK_TZ).strftime("%Y-%m")
        monthly = args.monthly if args.monthly is not None else cost_log.monthly_budget(month)
        if monthly is None:
            raise SystemExit("Set SUMMARY_BUDGET (or give --monthly).")
        budget = summary_budget(args.root.resolve(), monthly, args.towns_in_run)
        if args.monthly is not None:
            # As the network's workflow read it before the budget was a secret.
            print(json.dumps(budget))
            return 0
        print(budget_note(budget, args.towns_in_run), file=sys.stderr)
        print(json.dumps(printed_shares(budget)))
        return 0
    if args.command == "ledgers":
        return 0 if check_ledgers(args.root.resolve(), args.towns.split(",") if args.towns else None) else 1
    table, ok = report(args.reports)
    print(table)
    if os.environ.get(SUMMARY_ENV):
        with open(os.environ[SUMMARY_ENV], "a", encoding="utf-8") as f:
            f.write(table)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
