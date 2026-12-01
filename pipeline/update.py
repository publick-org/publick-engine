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

Usage:
    python -m pipeline.update [--town gloucester] [--sources all|meetings|figures|311]
                              [--step-timeout SECONDS] [--report report.json] [--force]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pipeline import cost_log, meeting_sources, rhythms, source_311
from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config
from pipeline.http import BROWSER_CHECKS_ENV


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

    def tables(self) -> tuple[str, ...]:
        return (self.table,) if isinstance(self.table, str) else self.table or ()


# The document bucket's keys (pipeline/documents.py), for the steps that save or read agendas and minutes,
# and the 311 steps, which save the requests and scorecard there (pipeline/bucket_data.py).
STORAGE = ("STORAGE_ACCESS_KEY_ID", "STORAGE_SECRET_ACCESS_KEY")
# The private store's, where the summaries' costs are kept, and the network's budget for them
# (pipeline/cost_log.py): for the summaries alone.
COSTS = (*cost_log.PRIVATE_KEYS, *cost_log.BUDGET_KEYS)
# The sites bucket's (pipeline/deploy.py): no step here publishes, so none is given them.
SITES = ("SITES_ENDPOINT", "SITES_BUCKET", "SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY")

SOURCES = [
    Source("Fetch meetings", "pipeline.fetch_meetings", "meetings", secrets=STORAGE, table="meetings"),
    # Minutes from the Archive Center ([archive]), or linked from Agenda Center, CivicClerk, Legistar, PrimeGov and file list
    # meetings ([meetings]); the step does nothing for a town with none of them.
    Source("Fetch minutes", "pipeline.fetch_minutes", "meetings", secrets=STORAGE, table="meetings"),
    # Each meeting source with a reader of its own (pipeline/meeting_sources.py), in its order there.
    *(Source(s.step, s.module, "meetings", secrets=STORAGE, table=s.table) for s in meeting_sources.READERS),
    Source("Summarize agendas", "pipeline.summarize", "meetings", secrets=("ANTHROPIC_API_KEY", *STORAGE, *COSTS),
           table="summaries"),
    # The weekly digest's subject and top story, from the summaries just made (pipeline/digest_subject.py): only
    # between an issue's Saturday build and its Sunday send, for a town whose digest is emailed.
    Source("Write digest subject", "pipeline.digest_subject", "meetings",
           secrets=("ANTHROPIC_API_KEY", *cost_log.PRIVATE_KEYS),
           table="digest"),
    Source("Fetch tax bill", "pipeline.fetch_finance", "figures", table="finance"),
    Source("Fetch unemployment", "pipeline.fetch_labor", "figures", secrets=("BLS_API_KEY",), table="labor"),
    Source("Fetch school figures", "pipeline.fetch_schools", "figures", table="schools"),
    Source("Fetch budget figures", "pipeline.fetch_budget", "figures", table="finance"),
    Source("Fetch housing figures", "pipeline.fetch_housing", "figures", table="housing"),
    # Whether the town is a city or a town, from the place [housing] names: once, when not yet recorded.
    Source("Fetch place", "pipeline.fetch_place", "figures", table="housing"),
    # The address box's house number ranges, each given its ward: when the Census Bureau publishes a
    # new year, or the ward file changes; a town without ward seats skips it.
    Source("Fetch address ranges", "pipeline.fetch_addresses", "figures", table="officials"),
    Source("Fetch building permits", "pipeline.fetch_permits", "figures", table="permits"),
    # Each body's members looked for on its own page, weekly: what doesn't match goes to the network's issue.
    Source("Check officials", "pipeline.check_officials", "meetings", table="officials"),
    Source("Move saved documents to storage", "pipeline.documents", "meetings", args=("upload",), secrets=STORAGE),
    Source("Fetch 311 requests", "pipeline.fetch_311", "311", secrets=STORAGE, table="seeclickfix"),
    # A town's 311 requests from its Socrata open data portal, instead of SeeClickFix.
    Source("Fetch 311 requests from an open data portal", "pipeline.fetch_socrata_311", "311", secrets=STORAGE,
           table="socrata_311"),
    Source("Compute 311 scorecard", "pipeline.compute_311", "311", required=True, secrets=STORAGE,
           table=source_311.TABLES),
]

GROUPS = {"all": ("meetings", "figures", "311"), "meetings": ("meetings", "figures"), "figures": ("figures",),
          "311": ("311",)}
SECRETS = {key for source in SOURCES for key in source.secrets} | set(SITES)


def command(source: Source, town: str) -> list[str]:
    return [sys.executable, "-m", source.module, *source.args, "--town", town]


def step_env(source: Source) -> dict:
    """The environment for one step: everything but the keys other steps are given."""
    return {k: v for k, v in os.environ.items() if k not in SECRETS or k in source.secrets}


# The addresses a step's browser-check error names; the rest are counted (all are in browser_check).
SHOWN_CHECKS = 3


def run_step(source: Source, town: str, timeout: float | None) -> dict:
    """Run one step. A browser check it met (pipeline/http.py notes each) is its error, whether or not the
    reader stopped at it: the site is asked to let the project in, never worked around."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as folder:
        noted = Path(folder) / "browser-checks"
        try:
            code = subprocess.run(command(source, town), env={**step_env(source), BROWSER_CHECKS_ENV: str(noted)},
                                  timeout=timeout).returncode
            error = None if code == 0 else f"exited with status {code}"
        except subprocess.TimeoutExpired:
            error = f"stopped after {timeout:g} seconds"
        checked = sorted(set(noted.read_text(encoding="utf-8").splitlines()) - {""}) if noted.exists() else []
    if checked:
        shown = ", ".join(checked[:SHOWN_CHECKS]) + (f" and {len(checked) - SHOWN_CHECKS} more"
                                                     if len(checked) > SHOWN_CHECKS else "")
        error = f"answered with a browser check: {shown}" + (f"; {error}" if error else "")
    return {"name": source.name, "ok": error is None, "required": source.required, "error": error,
            "seconds": round(time.monotonic() - started, 1), **({"browser_check": checked} if checked else {})}


def run(town: str, sources: str = "all", timeout: float | None = None, config: dict | None = None,
        data_dir: Path | None = None, force: bool = False, now: datetime | None = None) -> dict:
    """Run the town's update steps. With its config and data folder, figure steps that aren't due are
    skipped, and each step's result is added to data/checks.json."""
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    now = now or datetime.now(timezone.utc)
    by_step = {r.step: r for r in rhythms.for_town(config)} if config is not None else {}
    steps = []
    for source in (s for s in SOURCES if s.group in GROUPS[sources]):
        rhythm = by_step.get(source.name)
        cadence = rhythm.cadence if rhythm else "continuous"
        if config is not None and source.tables() and not any(t in config for t in source.tables()):
            # The town doesn't have this source (most towns have no 311, permits file, or Drive folders).
            steps.append({"name": source.name, "ok": True, "required": source.required, "error": None, "seconds": 0,
                          "cadence": cadence, "skipped": f"no {' or '.join(f'[{t}]' for t in source.tables())} in the config"})
            continue
        if rhythm and data_dir is not None and not force:
            due, why = rhythms.due(rhythm, data_dir, now)
            if not due:
                print(f"{source.name}: skipped, {why}.", flush=True)
                steps.append({"name": source.name, "ok": True, "required": source.required, "error": None,
                              "seconds": 0, "cadence": cadence, "skipped": why})
                continue
        print(f"::group::{source.name}", flush=True)
        step = {**run_step(source, town, timeout), "cadence": cadence}
        print("::endgroup::", flush=True)
        if not step["ok"]:
            level = "error" if source.required else "warning"
            print(f"::{level}::{town}: {source.name} {step['error']}", flush=True)
        steps.append(step)
    if data_dir is not None:
        rhythms.record_checks(data_dir, steps, started)
    return {"town": town, "sources": sources, "started_at": started,
            "ok": all(s["ok"] for s in steps if s["required"]), "steps": steps}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--sources", choices=list(GROUPS), default="all")
    parser.add_argument("--step-timeout", type=float, help="seconds before a step is stopped (default: no limit)")
    parser.add_argument("--report", type=Path, help="write each step's result to this JSON file")
    parser.add_argument("--force", action="store_true", help="check every figure source, due or not")
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    if not args.town:
        raise SystemExit("Pass --town or set TOWN.")
    result = run(args.town, args.sources, args.step_timeout, config=load_config(args.town), data_dir=args.data,
                 force=args.force)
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
