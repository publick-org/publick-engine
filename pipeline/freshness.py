"""Check that every data source is still updating.

Most update steps are allowed to fail without stopping the daily run, so a
source that breaks (a moved file, a changed page, a server that stops
answering) would otherwise go stale quietly. Sources that change daily
(meetings, 311: [freshness] sources in the town's config) are judged by when
they were last updated. Figure sources (the tax bill, budget, school figures,
unemployment, housing) are judged by the period they cover: they're behind
only when a newer period should have been published by now (pipeline/rhythms.py).
A figure source whose checks keep failing is marked as failing, for the
network's status page, without being behind. The list of elected officials, kept by hand,
is behind when it hasn't been checked since the town's last election, or since
new terms began (pipeline/officials.py, review). A source whose site has put a browser check in front of
its pages, or whose network refuses automated readers, is behind, and says so (pipeline/browser_checks.py). This also looks for new agendas and minutes
still waiting for a summary (a sign the AI summary step is failing); older
documents are summarized a little each day, within the network's budget, so
they don't count.

In the daily workflow it runs last and fails the run when anything is stale,
so GitHub emails the site's owner; the site is still built and deployed. The
About page shows the same table.

Usage:
    python -m pipeline.freshness [--town gloucester] [--report rows.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import browser_checks, bucket_data, officials, rhythms, summarize
from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config
from pipeline.i18n import _, month_year, plain_date


def last_update(data_dir: Path, source: dict, tz: ZoneInfo | None = None) -> datetime | None:
    """When a source's file says it was last updated. A time written without its zone is read in the town's (tz),
    as the readers that left it out wrote it, so it can't stop the build comparing it with an aware time."""
    path = data_dir / source["file"]
    if not path.exists():
        return None
    stamp = json.loads(path.read_text(encoding="utf-8")).get(source.get("field", "updated_at"))
    if not stamp:
        return None
    updated = datetime.fromisoformat(stamp)
    return updated if updated.tzinfo else updated.replace(tzinfo=tz or ZoneInfo("UTC"))


def waiting_summaries(config: dict, data_dir: Path, now: datetime, grace_days: float, records=None) -> list[str]:
    """New agendas and minutes (summarize.is_new) posted more than grace_days ago with no summary at all.

    New documents are summarized first, so one still waiting means the summary step
    isn't working. Older ones are left out: they're worked through a little each day,
    within the network's budget, and waiting is expected. A summary from an older
    prompt still shows on the site while its newer version waits, so only documents
    with nothing to show are counted. records: the build's summarize.Records, which reads each summary once.
    """
    model = config.get("summaries", {}).get("model")
    if not model:
        return []
    cutoff = now - timedelta(days=grace_days)
    return [f"{doc_kind} for {meeting['body']}, {meeting['date']}"
            for doc_kind, meeting, doc in summarize.pending_documents(data_dir, now.date().isoformat(), model,
                                                                      config["summaries"].get("since"), records)
            if datetime.fromisoformat(doc["fetched_at"]) < cutoff
            and summarize.is_new((doc_kind, meeting, doc), now)
            and not summarize.cached(data_dir, doc["sha256"], doc_kind, current=False, records=records)]


def check(config: dict, data_dir: Path, now: datetime | None = None, records=None) -> list[dict]:
    """One row per source: its label, its data file, last update, and whether it is stale. A daily source's row has
    its allowed age (max_days); a figure source's has its latest period, the next and when it usually
    appears, why it's behind if it is, and failing (its run of failed checks, from three). The row of a source
    whose site answers with a browser check has browser_check, and one whose site's network refuses automated readers
    network_block (pipeline/browser_checks.py). records: the build's summarize.Records (waiting_summaries())."""
    now = now or datetime.now(ZoneInfo(config["site"]["timezone"]))
    # A source's file the town keeps in its bucket, not git (pipeline/bucket_data.py), such as the 311 scorecard.
    bucket_data.pull(config, data_dir)
    fresh = {"sources": [], "summary_grace_days": 2, "grace_months": rhythms.GRACE_MONTHS,
             **config.get("freshness", {})}
    checks = rhythms.load_checks(data_dir)
    figures = rhythms.for_town(config)
    rows = []
    # A config row for a file a rhythm covers (from before rhythms) is left out: the rhythm's row replaces it.
    covered = {r.file for r in figures}
    for source in (s for s in fresh["sources"] if s["file"] not in covered):
        updated = last_update(data_dir, source, ZoneInfo(config["site"]["timezone"]))
        age = (now - updated).total_seconds() / 86400 if updated else None
        rows.append({"label": source["label"], "file": source["file"], "updated_at": updated.isoformat() if updated else None,
                     "max_days": source["max_days"], "stale": age is None or age > source["max_days"]})
    rows += [rhythms.row(r, data_dir, now, fresh["grace_months"], checks) for r in figures]
    if (review := officials.review(config, now.date())) is not None:
        rows.append(officials_row(review))
    if "summaries" in config:
        waiting = waiting_summaries(config, data_dir, now, fresh["summary_grace_days"], records)
        rows.append({"label": _("Meeting summaries"), "file": "summaries", "updated_at": None, "max_days": fresh["summary_grace_days"],
                     "stale": bool(waiting), "waiting": waiting})
    # A source whose site answers with a browser check, or refuses automated readers outright (a network block), is
    # behind, and its row says why: for the city's meetings, which of its listings, and the boards they list.
    return browser_checks.annotate(rows, config, checks, {r.step: r.file for r in figures},
                                   browser_checks.refused_listings(data_dir), data_dir)


def officials_row(review: dict) -> dict:
    """The row for the list of elected officials: when it was last checked, and the check it's due."""
    if review["seated"]:
        # Translators: the check the list of elected officials is due, such as "a check once new members take office on December 7, 2026".
        upcoming = _("a check once new members take office on {date}").format(date=plain_date(review["seated"]))
        # Translators: why the list of elected officials is behind, such as "not checked since new members took office on December 7, 2026".
        behind = _("not checked since new members took office on {date}").format(date=plain_date(review["seated"]))
    elif review["terms"]:
        # Translators: the check the list of elected officials is due, such as "a check once new terms begin in January 2028".
        upcoming = _("a check once new terms begin in {month}").format(month=month_year(review["terms"]))
        # Translators: why the list of elected officials is behind, such as "not checked since new terms began in January 2028".
        behind = _("not checked since new terms began in {month}").format(month=month_year(review["terms"]))
    else:
        # Translators: the check the list of elected officials is due, such as "a check after the election of November 2, 2027".
        upcoming = _("a check after the election of {date}").format(date=plain_date(review["election"]))
        # Translators: why the list of elected officials is behind, such as "not checked since the election of November 3, 2026".
        behind = _("not checked since the election of {date}").format(date=plain_date(review["election"]))
    if review["unrecorded"] and not review["behind"]:
        # The election's results aren't recorded yet, though the members elected may not have taken office.
        behind = _("not checked since the election of {date}").format(date=plain_date(review["election"]))
    stale = review["behind"] or review["unrecorded"]
    return {"label": _("Elected officials"), "file": "config", "updated_at": review["checked"].isoformat(),
            "max_days": None, "stale": stale, "latest": None,
            "next": None if review["passed"] or stale else upcoming,
            "behind": behind if stale else None, "passed": review["passed"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--report", type=Path, help="also write the rows to this JSON file")
    args = parser.parse_args()
    rows = check(load_config(args.town), args.data)
    if args.report:
        args.report.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    lines = ["| Source | Last checked | Expected | Status |", "|---|---|---|---|"]
    for r in rows:
        when = r["updated_at"][:16].replace("T", " ") if r["updated_at"] else "–"
        extra = f" ({len(r['waiting'])} waiting)" if r.get("waiting") else ""
        expected = f"{r['max_days']} days" if r.get("max_days") else (r.get("next") or "–")
        status = "STALE" if r["stale"] else "OK"
        if r.get("failing"):
            status += f"; last {r['failing']} checks failed"
        lines.append(f"| {r['label']} | {when} | {expected} | {status}{extra} |")
        if r["stale"]:
            detail = ("; ".join(r["waiting"][:5]) if r.get("waiting")
                      else r.get("behind") or f"last updated {when}")
            print(f"::error::{r['label']} is behind: {detail}")
        if r.get("passed"):
            print(f"::warning::{r['label']}: checked since the election; set [officials] next_election to the next one.")
        if r.get("failing"):
            print(f"::warning::{r['label']}: the last {r['failing']} checks failed; the data may be current, "
                  f"but new figures won't arrive until a check succeeds.")
    report = "\n".join(lines)
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## Data freshness\n\n" + report + "\n")
    return 1 if any(r["stale"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
