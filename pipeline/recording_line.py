"""Which of a town's boards have no recording found of their recent meetings, for the line their pages show.

A board whose meetings aren't recorded, or not anywhere the town's [recordings]
sources read, would otherwise look like one whose recording was missed: its
meetings' pages wait for the minutes and say nothing about why. Its board page
and its recent held meetings' pages say so in one line
(site/templates/recording_line.html).

A board gets the line when none of its last RECENT_MEETINGS meetings that
count has a recording that can be read (readable()): one transcribed, or one
still to be from its audio. A Zoom recording counts once its captions are read,
since its host may have saved none; a live stream its platform never had audio
for (not_ready_since) doesn't count. A recording of any newer meeting of the
board turns the line off as well.

A meeting counts when it was held (not cancelled, postponed or rescheduled,
still listed), and recordings were looked for it, and long enough ago that its
recording would usually have been found:

- looked for: on or after [recordings] since, and, since each run looks back
  only max_age_days, no earlier than that many days before the first recording
  found; with no recording found and no since, no meeting counts;
- long enough ago: before the last run of the recordings step
  (recordings.STATUS_FILE's updated_at, so a step that stopped running doesn't
  make every board's meetings look unrecorded) less the town's own lag, the
  days after a meeting by which LAG_SHARE of its recordings were found
  (lag_days()), never more than max_age_days. So a meeting held yesterday never
  counts, at a town whose station posts the next morning or two weeks later.

A meeting's page shows the line only for a meeting that could count, from the
oldest of its board's counted ones on, and that has no recording of its own:
never a meeting held since, whose recording may still come.

A town with no [recordings] table, or whose recordings step has never run,
gets no line. How many meetings is [recordings] recent_meetings (which the
network's defaults can set), RECENT_MEETINGS otherwise. Boards are the pages'
own (their slug, as build_site groups them), from the town's own data, in its
own build: no list of boards, and nothing set town by town.
"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

from pipeline import listings, recordings
from pipeline.absences import NOT_HELD
from pipeline.fetch_meetings import slugify

RECENT_MEETINGS = 6
# The share of a town's recordings found within the lag (lag_days()): most, so a slow week's isn't counted early.
LAG_SHARE = 0.9


def day(text) -> date | None:
    """The date at the start of a value ("2026-11-17", "2026-11-17T05:00:00-05:00", a TOML date), or None."""
    try:
        return date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


def readable(recording: dict) -> bool:
    """Whether a recording gives, or can still give, its meeting a summary: one transcribed, or one still to be
    whose transcript is made from its audio, which its platform has. One whose transcript is read (a Zoom
    recording's captions, recordings.reads_transcript()) counts once it is: its host may have saved none."""
    if recording.get("transcript"):
        return True
    # One waiting to be transcribed from its audio (a Zoom share with no text track) counts as one to be.
    return (recordings.usable(recording) and "not_ready_since" not in recording
            and (not recordings.reads_transcript(recording.get("platform", "")) or bool(recording.get("audio_only"))))


def lag_days(store: dict, max_age: int) -> int:
    """Days after its meeting by which LAG_SHARE of the town's recordings were found, at least one and at most
    max_age; max_age with none found yet."""
    lags = []
    for r in store.values():
        found_on, held_on = day(r.get("found_at")), day(r.get("date"))
        if found_on and held_on:
            lags.append(max(0, (found_on - held_on).days))
    if not lags:
        return max_age
    lags.sort()
    return max(1, min(max_age, lags[math.ceil(LAG_SHARE * len(lags)) - 1]))


def held(m: dict) -> bool:
    return m.get("status", "scheduled") not in NOT_HELD and m.get("listed", True)


def last_run(data_dir: Path) -> date | None:
    """The day the recordings step last ran, from its status file; None if it never has."""
    path = data_dir / "meetings" / recordings.STATUS_FILE
    try:
        return day(json.loads(path.read_text(encoding="utf-8")).get("updated_at"))
    except (OSError, ValueError, AttributeError):
        return None


def window(config: dict, store: dict, today: date, ran: date | None) -> tuple[str, str] | None:
    """The meeting dates that can count, (first, last) both included, or None when none can."""
    settings = config.get("recordings")
    if not settings or not ran:
        return None
    max_age = int(settings.get("max_age_days", recordings.MAX_AGE_DAYS))
    since = day(settings.get("since"))
    found_on = [d for d in (day(r.get("found_at")) for r in store.values()) if d]
    starts = [d for d in (since, min(found_on) - timedelta(days=max_age) if found_on else None) if d]
    if not starts:
        return None
    last = min(today, ran) - timedelta(days=lag_days(store, max_age) + 1)
    first = max(starts)
    return (first.isoformat(), last.isoformat()) if first <= last else None


def unrecorded(config: dict, meetings: dict, store: dict, moved: dict, today: date,
               ran: date | None) -> dict[str, tuple[str, str, set[str]]]:
    """The boards (by slug) with no readable recording found of their recent meetings, each with the dates of its
    first and the last meeting that can count, and the ids of its meetings with a recording. meetings and moved as listings.read()
    gives them, store as recordings.load(); ran, the day the recordings step last ran (last_run())."""
    dates = window(config, store, today, ran)
    if not dates:
        return {}
    first, last = dates
    n = int(config["recordings"].get("recent_meetings", RECENT_MEETINGS))
    grouped = recordings.by_meeting(store, meetings, moved)
    boards: dict[str, list[dict]] = {}
    for m in meetings.values():
        if held(m) and first <= m["date"] < today.isoformat():
            boards.setdefault(slugify(m["body"]), []).append(m)
    out = {}
    for slug, ms in boards.items():
        ms.sort(key=lambda m: m["date"], reverse=True)
        counted = [m for m in ms if m["date"] <= last][:n]
        newer = [m for m in ms if m["date"] > last]
        # A meeting recorded with another (recordings.recorded_with()) has that one's recording.
        def of(m):
            return grouped.get(m["id"]) or grouped.get(m.get("recorded_with") or "", [])
        if counted and not any(readable(r) for m in newer + counted for r in of(m)):
            out[slug] = (counted[-1]["date"], last, {m["id"] for m in ms if of(m)})
    return out


_cache: dict = {}


def found(config: dict, data_dir: Path, today: date) -> dict[str, tuple[str, str, set[str]]]:
    """unrecorded() from the town's data folder, read once a build however many languages its pages have."""
    if not config.get("recordings"):
        return {}
    files = [data_dir / "meetings" / f for f in ("meetings.json", recordings.FILE, recordings.STATUS_FILE)]
    key = (str(Path(data_dir).resolve()), today, config["town"]["name"], repr(config["recordings"]),
           tuple(f.stat().st_mtime_ns if f.exists() else 0 for f in files))
    if key not in _cache:
        _cache.clear()
        meetings, moved = listings.read(data_dir, town=config["town"]["name"])
        _cache[key] = unrecorded(config, meetings, recordings.load(data_dir), moved, today, last_run(data_dir))
    return _cache[key]


def checker(config: dict, data_dir: Path, today: date):
    """For the pages (site/templates/recording_line.html): whether a board, by its slug, gets the line; given a
    meeting, on its page, only a held meeting from its board's counted ones on, without a recording of its own."""
    boards = found(config, data_dir, today)

    def shows(slug: str, meeting: dict | None = None) -> bool:
        if slug not in boards:
            return False
        if meeting is None:
            return True
        first, last, recorded = boards[slug]
        return (held(meeting) and first <= meeting["date"] <= last and meeting["id"] not in recorded
                and not meeting.get("recordings") and not meeting.get("recorded_with"))
    return shows
