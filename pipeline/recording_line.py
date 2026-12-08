"""Which of a town's boards have no recording found of their recent meetings, for the line their pages show.

A board whose meetings aren't recorded, or not anywhere the town's [recordings]
sources read, would otherwise look like one whose recording was missed: its
meetings' pages wait for the minutes and say nothing about why. Its held
meetings' pages and its board page say so in one line
(site/templates/recording_line.html).

A board gets the line when none of its last RECENT_MEETINGS meetings old enough
to have had its recording found has one that can be read: a recording matched
to it that is transcribed, or still to be from its audio (readable()); a Zoom
recording counts once its captions are read, since its host may have saved
none. Any meeting of
the board newer than those with a recording turns it off as well. A meeting
counts when it was held (not cancelled, postponed or rescheduled, still
listed) and on or after the town's [recordings] since.

Old enough is the town's own: the number of days after a meeting by which its
recordings are usually found (lag_days(): LAG_SHARE of them, from each
recording's date and found_at in data/meetings/recordings.json), never more
than the days back recordings are looked for ([recordings] max_age_days); with
no recording found yet, max_age_days. So a meeting held yesterday, whose
recording isn't processed yet, never counts, at a town whose station posts the
next morning or one that posts two weeks later alike.

A town with no [recordings] table reads no recordings, and no board gets the
line: its pages already wait for the minutes, and that is said elsewhere.

How many meetings is [recordings] recent_meetings (the network's defaults can
set it for every town that reads recordings), RECENT_MEETINGS otherwise. It is
all computed in the town's own build, from its own data, with no list of
boards.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path

from pipeline import listings, recordings
from pipeline.absences import NOT_HELD

RECENT_MEETINGS = 6
# The share of a town's recordings found within the lag (lag_days()): most, so a slow week's isn't counted early.
LAG_SHARE = 0.9


def board_key(name: str) -> str:
    """A board's name as compared here: lowercase, its spaces single."""
    return " ".join((name or "").lower().split())


def readable(recording: dict) -> bool:
    """Whether a recording gives, or can still give, its meeting a summary: one transcribed, or one still to be
    whose transcript is made from its audio. One whose transcript is read (a Zoom recording's captions,
    recordings.reads_transcript()) counts once it is: its host may have saved none."""
    if recording.get("transcript"):
        return True
    return recordings.usable(recording) and not recordings.reads_transcript(recording.get("platform", ""))


def lag_days(store: dict, max_age: int) -> int:
    """Days after its meeting by which LAG_SHARE of the town's recordings were found, at least one day and at most
    max_age; max_age with none found yet."""
    lags = sorted(max(0, (date.fromisoformat(r["found_at"][:10]) - date.fromisoformat(r["date"])).days)
                  for r in store.values() if r.get("found_at") and r.get("date"))
    if not lags:
        return max_age
    return max(1, min(max_age, lags[math.ceil(LAG_SHARE * len(lags)) - 1]))


def held(m: dict) -> bool:
    return m.get("status", "scheduled") not in NOT_HELD and m.get("listed", True)


def cutoff(config: dict, store: dict, today: date) -> str:
    """The latest meeting date old enough to count: its recording would usually have been found by today."""
    max_age = int(config["recordings"].get("max_age_days", recordings.MAX_AGE_DAYS))
    return (today - timedelta(days=lag_days(store, max_age))).isoformat()


def unrecorded(config: dict, meetings: dict, store: dict, moved: dict, today: date) -> set[str]:
    """The boards (board_key()) with no readable recording found of their recent meetings. meetings and moved
    as listings.read() gives them, store as recordings.load()."""
    settings = config.get("recordings")
    if not settings:
        return set()
    n = int(settings.get("recent_meetings", RECENT_MEETINGS))
    since = str(settings.get("since") or "")
    last = cutoff(config, store, today)
    grouped = recordings.by_meeting(store, meetings, moved)
    boards: dict[str, list[dict]] = {}
    for m in meetings.values():
        if held(m) and since <= m["date"] < today.isoformat():
            boards.setdefault(board_key(m["body"]), []).append(m)
    out = set()
    for key, ms in boards.items():
        ms.sort(key=lambda m: m["date"], reverse=True)
        newer = [m for m in ms if m["date"] > last]
        counted = [m for m in ms if m["date"] <= last][:n]
        if counted and not any(readable(r) for m in newer + counted for r in grouped.get(m["id"], [])):
            out.add(key)
    return out


def checker(config: dict, data_dir: Path, today: date):
    """For the pages (site/templates/recording_line.html): whether a board, by its English name, gets the line. On a
    meeting's page, given its date, only a meeting the count could take: from when recordings were looked for
    ([recordings] since), and old enough that its own recording would usually have been found (cutoff()), so a
    meeting held yesterday never shows it."""
    if not config.get("recordings"):
        return lambda name, day="": False
    meetings, moved = listings.read(data_dir)
    store = recordings.load(data_dir)
    found = unrecorded(config, meetings, store, moved, today)
    since, last = str(config["recordings"].get("since") or ""), cutoff(config, store, today)
    return lambda name, day="": board_key(name) in found and (not day or since <= day <= last)
