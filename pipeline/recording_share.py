"""How many of a town's meetings of the last four weeks have a recording found.

Where a meeting is recorded, its summary comes the day after, from the
recording (pipeline/fetch_recordings.py, pipeline/summarize.py); otherwise it
waits for the minutes, often for weeks. This counts, for the meetings held in
the last WINDOW_DAYS days (not today, in the town's time), how many have a
recording matched to them in data/meetings/recordings.json, three ways:

  all          every meeting held
  governing    the governing body's
  main         the main boards': the governing body, the school boards,
               [meetings] main_boards, and planning and zoning boards
               (coverage.is_main(), the rule pipeline/coverage.py counts by)

Held means not cancelled, postponed, or rescheduled (absences.NOT_HELD) and
still listed. A meeting listed in more than one place counts once
(listings.read()), and a board's meetings one day count once, by the one a
recording is matched to where there is one (as pipeline/coverage.py counts
them: a public hearing and the regular meeting after it are recorded as one).

The governing body is [meetings] governing_body. A town without it set takes
the first of GOVERNING (meeting_names.py, the first tier of its one list of
governing bodies' names: City Council, the engine's default everywhere else,
then Town Council, Board of Aldermen, Select Board and the rest) whose meetings its listings have, at any date, so the report names it even
when it didn't meet in the window. A town with none of them has no
governing-body figure and is never flagged for it. No board is named per town.

A town is flagged (flags()) when its governing body held meetings in the window
and none has a recording found, and when it held meetings and none at all has
one. Each daily run keeps the counts in the town's run record (network.py,
run.json, "recording_share"), so the network's report and status page read
only the run records: the count is one pass over the town's meetings, with no
request, however many towns there are.

    python -m pipeline.recording_share --root NETWORK [--today 2026-12-07] [--days 21] [--towns a,b]
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

WINDOW_DAYS = 28
KINDS = ("all", "governing", "main")
# The counting needs the readers' packages, so it imports them when it runs: the network's report and
# status page read the counts from run records with the standard library only (flags(), report_text()).


def held(m: dict) -> bool:
    from pipeline.absences import NOT_HELD
    return m.get("status", "scheduled") not in NOT_HELD and m.get("listed", True)


def governing_body(config: dict, meetings: list[dict]) -> str | None:
    """The town's governing body: [meetings] governing_body, or else the first of GOVERNING its meetings have."""
    from pipeline.meeting_names import GOVERNING
    named = (config.get("meetings") or {}).get("governing_body")
    if named:
        return named
    bodies = {" ".join(n.lower().split()) for m in meetings for n in [m["body"], *m.get("body_names", [])]}
    return next((g for g in GOVERNING if g.lower() in bodies), None)


def share(config: dict, data_dir: Path, today: date | None = None, days: int = WINDOW_DAYS) -> dict:
    """The town's meetings held in the `days` days before today, and how many have a recording found:
    {"since", "until", "governing_body", "all": {"held", "found"}, "governing": {...}, "main": {...}}."""
    from pipeline import coverage, listings
    from pipeline.build_site import main_boards
    from pipeline.recordings import same_board
    today = today or datetime.now(ZoneInfo(config["site"]["timezone"])).date()
    since, until = (today - timedelta(days=days)).isoformat(), (today - timedelta(days=1)).isoformat()
    meetings, _ = listings.read(data_dir)
    governing = governing_body(config, list(meetings.values()))
    boards = main_boards(config)
    if governing and not any(same_board(governing, b) for b in boards):
        boards = [governing, *boards]
    out = {"since": since, "until": until, "governing_body": governing, **{k: {"held": 0, "found": 0} for k in KINDS}}
    seen = {k: set() for k in KINDS}
    # A meeting with a recording first, so it's the one a board's day is counted by. Each kind keeps its own:
    # a committee listed under the council's name ("City Council - Ordinance Committee") the same day counts
    # among all meetings, never in the council's place.
    for m in sorted(meetings.values(), key=lambda m: (m["date"], not (m.get("recordings") or m.get("recorded_with")),
                                                      m["id"])):
        if not since <= m["date"] <= until or not held(m):
            continue
        key = (m["date"], " ".join(m["body"].lower().split()))
        kinds = ["all"]
        if coverage.is_main(m, boards):
            kinds.append("main")
            if governing and coverage.is_main(m, [governing], planning=False):
                kinds.append("governing")
        for k in kinds:
            if key not in seen[k]:
                seen[k].add(key)
                out[k]["held"] += 1
                # Recorded with another meeting that day (recordings.recorded_with()): its recording was found.
                out[k]["found"] += bool(m.get("recordings") or m.get("recorded_with"))
    return out


def flags(counts: dict | None) -> list[str]:
    """Why a town's recordings need a look: "governing", its governing body held meetings in the window
    and none has a recording found; "none", it held meetings and none at all has one."""
    if not counts:
        return []
    found = []
    if counts["governing"]["held"] and not counts["governing"]["found"]:
        found.append("governing")
    if counts["all"]["held"] and not counts["all"]["found"]:
        found.append("none")
    return found


def fraction(c: dict) -> str:
    """'12 of 19 (63%)', or a dash for no meetings."""
    return f"{c['found']} of {c['held']} ({c['found'] / c['held']:.0%})" if c["held"] else "–"


def status_line(counts: dict | None) -> str | None:
    """The town's counts in a sentence, for its section of the network's status page; None without counts."""
    if not counts:
        return None
    parts = [f"Meetings in the last {weeks(counts)} with a recording found: {fraction(counts['all'])}"]
    if counts["governing_body"] and counts["governing"]["held"]:
        parts.append(f"the {counts['governing_body']}'s, {fraction(counts['governing'])}")
    if counts["main"]["held"]:
        parts.append(f"the main boards', {fraction(counts['main'])}")
    return "; ".join(parts) + "."


def status_notes(counts: dict | None) -> list[str]:
    """The town's flags in a reader's words, for the network's status page."""
    notes = []
    for f in flags(counts):
        if f == "governing":
            notes.append(f"No recording of a {counts['governing_body']} meeting was found in the last "
                         f"{weeks(counts)}, so summaries of its meetings wait for the minutes.")
        else:
            notes.append(f"No recording of any meeting was found in the last {weeks(counts)}, so every "
                         "summary waits for the minutes.")
    return notes


def weeks(counts: dict) -> str:
    days = (date.fromisoformat(counts["until"]) - date.fromisoformat(counts["since"])).days + 1
    return f"{days // 7} weeks" if days % 7 == 0 else f"{days} days"


# Towns listed by name in the report's table, the lowest shares first; the rest are counted.
REPORT_TOWNS = 100
FLAG_WORDS = {"governing": "governing body: none found", "none": "no recording found"}


def report_text(counted: list[tuple[str, dict]]) -> str:
    """Every town's counts as one Markdown table, with the network's totals and the towns flagged first.
    At most REPORT_TOWNS rows, the towns with the lowest shares of their main boards' meetings first."""
    if not counted:
        return ""
    total = {k: {"held": sum(c[k]["held"] for _, c in counted), "found": sum(c[k]["found"] for _, c in counted)}
             for k in KINDS}
    since = min(c["since"] for _, c in counted)
    until = max(c["until"] for _, c in counted)
    flagged = [(n, flags(c)) for n, c in counted if flags(c)]
    lines = [f"Meetings held {since} to {until} with a recording found: **{fraction(total['all'])}**; "
             f"the governing body's, {fraction(total['governing'])}; the main boards', {fraction(total['main'])}.", ""]
    if flagged:
        lines += ["Towns to look at: " + "; ".join(f"{n} ({', '.join(FLAG_WORDS[f] for f in fs)})"
                                                    for n, fs in flagged[:REPORT_TOWNS])
                  + (f"; and {len(flagged) - REPORT_TOWNS} more." if len(flagged) > REPORT_TOWNS else "."), ""]
    rate = lambda c: c["found"] / c["held"] if c["held"] else 2
    rows = sorted(counted, key=lambda nc: (rate(nc[1]["main"]), rate(nc[1]["all"]), nc[0]))
    lines += ["| Town | All meetings | Governing body | Main boards |", "|---|---|---|---|"]
    for name, c in rows[:REPORT_TOWNS]:
        body = f"{c['governing_body']}: {fraction(c['governing'])}" if c["governing_body"] else "not known"
        lines.append(f"| {name} | {fraction(c['all'])} | {body} | {fraction(c['main'])} |")
    if len(rows) > REPORT_TOWNS:
        lines.append(f"\nAnd {len(rows) - REPORT_TOWNS} more towns.")
    return "\n".join(lines) + "\n"


def main() -> int:
    from pipeline import network
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("."), help="the network repository")
    parser.add_argument("--today", type=date.fromisoformat, help="count the days before this one (default: today)")
    parser.add_argument("--days", type=int, default=WINDOW_DAYS)
    parser.add_argument("--towns", help="comma-separated town folders (default: every town)")
    args = parser.parse_args()
    root = args.root.resolve()
    names = args.towns.split(",") if args.towns else network.town_dirs(root)
    counted = [(n, share(network.town_config(root, n), root / network.TOWNS / n / "data", args.today, args.days))
               for n in names]
    print(report_text(counted), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
