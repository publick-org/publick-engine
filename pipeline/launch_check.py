"""Whether a town's meetings have their agendas, before it launches.

A town whose sources list its meetings but don't give their agendas (the
agendas are filed somewhere the town's config doesn't read, or the reader
saves only minutes) builds, passes its site checks, and publishes a meetings
page of dates and minutes with nothing on what each meeting will take up. That
is plain in its data once its meetings are fetched, and nothing else catches
it. This counts, from the meetings as the site lists them (pipeline/listings.py),
those held in the last WINDOW_DAYS days (not today's, and not one cancelled,
postponed or rescheduled), and those with an agenda: one saved, or a link to one
(document_gaps.has_agenda). It fails when too small a share have one, and
names the boards with at least MIN_MEETINGS meetings and no agenda for any.

The share a town must reach is [meetings] min_agenda_share in its config
(default DEFAULT_MIN_SHARE). A town whose boards don't post agendas online, or
not all of them, sets a lower one, with a comment saying why, so the decision
is in the config rather than found by a reader.

It runs before a town launches: in the add-a-town helper's checks
(pipeline/new_town.py) and in the guide's checks before merging (the network's
ADDING-A-TOWN.md). Every fetching run also records it in the town's run record
(pipeline/network.py, run.json, "agendas"), where the first fetches (the
network's add-town.yml) read it and fail when it doesn't pass. It reads only
the town's data, so it costs no requests.

Usage:
    python -m pipeline.launch_check [--town needham] [--data DIR]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from pipeline import listings
from pipeline.absences import NOT_HELD
from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config
from pipeline.document_gaps import has_agenda

WINDOW_DAYS = 60
MIN_MEETINGS = 2
DEFAULT_MIN_SHARE = 0.5
# Fewer meetings than this in the window says too little either way (a new town fetched for a few weeks, a
# town in its summer recess): the check reports the counts and passes.
MIN_HELD = 5
MAX_LISTED = 20


def agenda_coverage(data_dir: Path, town: str = "", today: date | None = None) -> dict:
    today = today or date.today()
    since = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    meetings, _ = listings.read(data_dir, town=town)
    held = [m for m in meetings.values()
            if since <= m["date"] < today.isoformat() and m.get("status") not in NOT_HELD]
    by_board: dict[str, list[dict]] = {}
    for m in held:
        by_board.setdefault(m["body"], []).append(m)
    without = sorted(({"board": board, "meetings": len(group)} for board, group in by_board.items()
                      if len(group) >= MIN_MEETINGS and not any(has_agenda(m) for m in group)),
                     key=lambda b: (-b["meetings"], b["board"]))
    with_agenda = sum(1 for m in held if has_agenda(m))
    return {
        "since": since,
        "until": (today - timedelta(days=1)).isoformat(),
        "held": len(held),
        "with_agenda": with_agenda,
        "share": round(with_agenda / len(held), 3) if held else None,
        "boards_without_agendas": without[:MAX_LISTED],
        "boards_without_agendas_count": len(without),
    }


def check(coverage: dict, min_share: float) -> list[str]:
    """What's wrong with the coverage, as lines to print; empty when it passes."""
    if coverage["held"] < MIN_HELD or coverage["share"] >= min_share:
        return []
    lines = [f"{coverage['with_agenda']} of {coverage['held']} meetings held from {coverage['since']} to "
             f"{coverage['until']} have an agenda ({coverage['share']:.0%}; the town's least is {min_share:.0%}: "
             "[meetings] min_agenda_share). Find where these boards post their agendas and read them, or set "
             "min_agenda_share lower with a comment saying why."]
    if coverage["boards_without_agendas"]:
        lines.append("Boards with no agenda for any meeting:")
        lines += [f"  {b['board']} ({b['meetings']} meetings)" for b in coverage["boards_without_agendas"]]
        more = coverage["boards_without_agendas_count"] - len(coverage["boards_without_agendas"])
        if more > 0:
            lines.append(f"  and {more} more")
    return lines


def min_share(config: dict) -> float:
    return float(config.get("meetings", {}).get("min_agenda_share", DEFAULT_MIN_SHARE))


def town_record(data_dir: Path, config: dict, today: date | None = None) -> dict:
    """The coverage, the town's least share, whether it passes ("ok"), and what's wrong ("problems"), for the
    run record and the command line."""
    coverage = agenda_coverage(data_dir, config.get("town", {}).get("name", ""), today)
    least = min_share(config)
    problems = check(coverage, least)
    return {**coverage, "min_share": least, "ok": not problems, "problems": problems}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    record = town_record(args.data, load_config(args.town))
    print(json.dumps({k: v for k, v in record.items() if k != "problems"}, indent=2))
    for i, line in enumerate(record["problems"]):
        print(f"::error::{line}" if i == 0 else line)
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
