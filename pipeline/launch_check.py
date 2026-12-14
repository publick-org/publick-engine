"""Whether a town's meetings have their agendas, before it's announced.

A town whose sources list its meetings but don't give their agendas (the
agendas are filed somewhere the town's config doesn't read, or the reader
saves only minutes) builds, passes its site checks, and publishes a meetings
page of dates and minutes with nothing on what each meeting will take up. That
is plain in its data once its meetings are fetched, and nothing else catches
it. This counts, from the meetings as the site lists them (pipeline/listings.py),
those held in the last WINDOW_DAYS days before the town's today, and those with
an agenda: one saved, or a link to the agenda itself (agenda_url; a link to a
page of the meeting's or the board's documents doesn't count). Left out: a
meeting cancelled, postponed or rescheduled, one no longer listed, and one
known only from a source that gives dates and no documents (a district's
calendar feed or schedule: absences.NO_DOCUMENTS).

It fails when
  - the share with an agenda is below the town's [meetings] min_agenda_share
    (default DEFAULT_MIN_SHARE), or
  - the governing body ([meetings] governing_body) has at least MIN_MEETINGS
    meetings and an agenda for none.
It names the boards with at least MIN_MEETINGS meetings and no agenda for any.
With fewer than MIN_HELD meetings held (a check fetch of a few weeks, a summer
recess) there are too few to tell: it isn't checked ("checked": false), which
isn't a failure. A town that collects no documents ([meetings] documents =
false) isn't checked either. A town whose boards don't post agendas online, or
not all of them, sets a lower min_agenda_share, with a comment saying why, so
the decision is in its config rather than found by a reader.

Where it runs: the add-a-town helper's checks (pipeline/new_town.py), the
guide's checks before a town's pull request is merged (the network's
ADDING-A-TOWN.md), and every fetching run, which records it in the town's run
record (pipeline/network.py, run.json, "agendas"). A new town's first fetches
(the network's add-town.yml) read that record and fail when it doesn't pass,
before the town is announced. It reads only the town's data, so it costs no
requests.

Usage:
    python -m pipeline.launch_check [--town needham] [--data DIR]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import dnn, drupal, listings, proudcity, tribe
from pipeline.absences import NO_DOCUMENTS, NOT_HELD
from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config

WINDOW_DAYS = 60
MIN_MEETINGS = 2
# Every town that has its agendas read has more than this share of its meetings with one (0.74 to 1.0, on
# 2026-12-01); a town with the agendas of only some of its boards is below it.
DEFAULT_MIN_SHARE = 0.7
MIN_HELD = 5
MAX_LISTED = 20
# Sources whose documents_url is the meeting's own page, which every meeting has, agenda or not.
PAGE_SOURCES = {tribe.SOURCE, proudcity.SOURCE, drupal.SOURCE, "legistar"}


def sources(meeting: dict) -> set[str]:
    return {x.get("source", "calendar") for x in meeting.get("listings") or [meeting]}


def has_agenda(meeting: dict) -> bool:
    """A saved agenda, or a link to one: agenda_url, or documents_url, which most readers set only when the
    meeting's agenda or packet is posted (an Agenda Center's, CivicClerk's, PrimeGov's, a file list's). Not
    where documents_url is the page every meeting gets, agenda or not (PAGE_SOURCES), nor a DNN calendar's
    link to a board's page of documents (build_site.check_listing sets it aside the same way)."""
    if meeting.get("agendas") or meeting.get("agenda_url"):
        return True
    url = meeting.get("documents_url")
    if not url or sources(meeting) <= PAGE_SOURCES:
        return False
    return not (meeting["id"].startswith("dnn-") and not dnn.names_day(url, meeting["date"]))


def dates_only(meeting: dict) -> bool:
    """Known only from sources that give dates and no documents: a district's calendar feed or schedule, or a
    Drive reader's entry from a schedule (from_schedule) that no other listing joined."""
    listed = sources(meeting)
    return listed <= set(NO_DOCUMENTS) or (bool(meeting.get("from_schedule")) and len(meeting.get("listings") or [meeting]) == 1)


def town_today(config: dict) -> date:
    """Today where the town is ([site] timezone, which every town has from the network's defaults), so a run in
    the evening doesn't count that evening's meetings as held; UTC's without one."""
    timezone = config.get("site", {}).get("timezone")
    return datetime.now(ZoneInfo(timezone)).date() if timezone else date.today()  # noqa: DTZ011 (a town with no zone)


def agenda_coverage(data_dir: Path, town: str = "", today: date | None = None) -> dict:
    today = today or date.today()  # noqa: DTZ011 (town_record() gives the town's day)
    since = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    meetings, _ = listings.read(data_dir, town=town)
    held = [m for m in meetings.values()
            if since <= m["date"] < today.isoformat() and m.get("status") not in NOT_HELD and m.get("listed", True)
            and not dates_only(m)]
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
        "_without": [b["board"] for b in without],
    }


def check(coverage: dict, min_share: float, governing_body: str = "") -> list[str]:
    """What's wrong with the coverage, as lines to print; empty when it passes or there's too little to tell."""
    if coverage["held"] < MIN_HELD:
        return []
    lines = []
    if coverage["share"] < min_share:
        lines.append(f"{coverage['with_agenda']} of {coverage['held']} meetings held from {coverage['since']} to "
                     f"{coverage['until']} have an agenda ({coverage['share']:.0%}; the town's least is "
                     f"{min_share:.0%}: [meetings] min_agenda_share). Find where these boards post their agendas "
                     "and read them, or set min_agenda_share lower with a comment saying why.")
    if governing_body and governing_body in coverage.get("_without", []):
        lines.append(f"The {governing_body} ([meetings] governing_body) has no agenda for any of its meetings held "
                     f"from {coverage['since']} to {coverage['until']}: find where it posts them and read them.")
    if lines and coverage["boards_without_agendas"]:
        lines.append("Boards with no agenda for any meeting:")
        lines += [f"  {b['board']} ({b['meetings']} meetings)" for b in coverage["boards_without_agendas"]]
        more = coverage["boards_without_agendas_count"] - len(coverage["boards_without_agendas"])
        if more > 0:
            lines.append(f"  and {more} more")
    return lines


def min_share(config: dict) -> float:
    value = config.get("meetings", {}).get("min_agenda_share", DEFAULT_MIN_SHARE)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ValueError(f"[meetings] min_agenda_share is a share from 0 to 1, such as 0.5, not {value!r}")
    return float(value)


def town_record(data_dir: Path, config: dict, today: date | None = None) -> dict:
    """For the run record and the command line: the coverage, the town's least share, whether it was checked
    ("checked": false with too few meetings to tell, or for a town that collects no documents), whether it
    passes ("ok"), and what's wrong ("problems")."""
    meetings = config.get("meetings", {})
    least = min_share(config)
    if not meetings.get("documents", True):
        return {"checked": False, "ok": True, "min_share": least, "problems": [],
                "why": "the town collects no documents ([meetings] documents = false)"}
    coverage = agenda_coverage(data_dir, config.get("town", {}).get("name", ""), today or town_today(config))
    governing = meetings.get("governing_body", "City Council")
    problems = check(coverage, least, governing)
    without = coverage.pop("_without")
    checked = coverage["held"] >= MIN_HELD
    record = {**coverage, "min_share": least, "governing_body": governing,
              "governing_body_without_agendas": governing in without, "checked": checked, "ok": not problems,
              "problems": problems}
    if not checked:
        record["why"] = f"{coverage['held']} meetings held from {coverage['since']} on: too few to tell (fewer than {MIN_HELD})"
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    try:
        record = town_record(args.data, load_config(args.town))
    except (ValueError, KeyError) as e:  # a share that isn't one, a [site] timezone that isn't one
        print(f"::error::{e}")
        return 1
    print(json.dumps({k: v for k, v in record.items() if k != "problems"}, indent=2))
    if not record["checked"]:
        print(f"::warning::Agendas not checked: {record['why']}.")
    for i, line in enumerate(record["problems"]):
        print(f"::error::{line}" if line[0] != " " and not line.startswith("Boards") else line)
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
