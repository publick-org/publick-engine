"""Whether a meeting source still lists meetings but has stopped giving their documents: a reader whose page has
changed its markup goes quiet this way, listing meetings while every document link is passed over, and nothing
else fails.

Each source is judged by its own history, not by a threshold for every town: with a share r of its past
meetings having an agenda or minutes, n meetings in a row with none happen by chance (1 - r)^n of the time, and
the source is reported once that falls below MISSING_CHANCE (QUIET_CHANCE for quiet_stretch()). A source that posts
little (r low) needs a long quiet stretch; one that posts for every meeting, a few.

Two forms of the rule:

- documents_missing(): a reader that sees its listing's document links before it saves anything (Somerville's
  events page, pipeline/fetch_meetingdocs_meetings.py) judges the listing's past events directly.
- quiet_stretch(): every other source is judged by its meetings as the store has them once its run is done
  (pipeline/meeting_reader.py for each platform's reader, pipeline/fetch_meetings.py for each of the city's
  calendars). Documents come after a meeting as well as before it (minutes weeks later, an agenda saved on a later
  run), so a meeting's chance of having one by now is the source's rate times the share of its documented meetings
  whose first document had come by that age (document_lag()): a source that posts only minutes, a month late,
  isn't reported for its last month of meetings.

A source with fewer than MIN_HISTORY past meetings to judge by is never reported (a new source, or one that lists
little), nor is one whose history has no document at all (a source that only dates meetings).
"""

from __future__ import annotations

import math
import re
from datetime import date

# A run whose listed past meetings have no document at all is taken for a page the reader no longer reads, not a
# quiet stretch, once the source's own history makes that less likely than this by chance.
MISSING_CHANCE = 0.01
# Never on fewer past meetings than this, however regular the history.
MISSING_MIN_EVENTS = 3
# The same for quiet_stretch(), which judges every source every day: a chance a hundred times smaller, so that across
# thousands of sources a run of meetings that really had no document (listening sessions, a site visit) seldom
# reads as a broken reader. A source that posts for nearly every meeting is still reported within a few meetings
# (r = 0.9: 4; r = 0.75: 7; r = 0.5: 14).
QUIET_CHANCE = 0.0001
# The fewest past meetings before a quiet stretch that quiet_stretch() judges a source's rate by: fewer, and the
# source is too new (or lists too little) to tell a broken reader from a quiet board.
MIN_HISTORY = 10
# How far back before a quiet stretch its history reaches: a source's rate is the one it has now, not years ago.
HISTORY_DAYS = 365

# A meeting's documents, as the store records them: saved copies, or links its listing gives.
DOCUMENT_FIELDS = ("agendas", "minutes", "agenda_url", "minutes_url")
# The saved copies, whose fetched_at says when each was first had.
SAVED_FIELDS = ("agendas", "minutes")
CANCELLED = re.compile(r"cancel", re.I)


def documents_missing(events: list[dict], history: list[dict], today: str) -> dict | None:
    """Whether the listing's documents have gone missing: its past, held events (events, each with its documents
    as the reader found them) have no document at all, though by the source's own history (history: its recorded
    past meetings, from before the documents stopped) that many would have had some. The history's share of
    meetings with an agenda or minutes is the chance an event has one; with rate r, n events with none happen by
    chance (1 - r)^n of the time, so it's reported from the n where that falls below MISSING_CHANCE (at least
    MISSING_MIN_EVENTS). None while any event has a document, or with no history to judge by. Else
    {"events": n listed, "needed": the n it takes, "rate": r}."""
    past = [e for e in events if e["date"] < today and not CANCELLED.search(e.get("title", ""))]
    if not past or any(e["documents"] for e in events):
        return None
    held = [m for m in history if m.get("status", "scheduled") != "cancelled"]
    if not held:
        return None
    rate = sum(1 for m in held if m.get("agendas") or m.get("minutes")) / len(held)
    if rate <= 0:
        return None
    needed = MISSING_MIN_EVENTS if rate >= 1 else max(MISSING_MIN_EVENTS,
                                                      math.ceil(math.log(MISSING_CHANCE) / math.log(1 - rate)))
    if len(past) < needed:
        return None
    return {"events": len(past), "needed": needed, "rate": round(rate, 2)}


def has_document(meeting: dict) -> bool:
    return any(meeting.get(f) for f in DOCUMENT_FIELDS)


def held(meeting: dict, today: str) -> bool:
    """A past meeting the source still lists that took place, as far as the store knows: not one called off (its
    status, or its posted title), nor an upcoming one the source took off its listing before its day."""
    title = meeting.get("posted_title") or meeting.get("title") or ""
    return (bool(meeting.get("date")) and meeting["date"] < today and meeting.get("status", "scheduled") != "cancelled"
            and meeting.get("listed", True) is not False and not CANCELLED.search(title))


def listed_on(meeting: dict) -> date:
    """The day a meeting's documents could first be had: its date, or the day it was first recorded, if later (a
    meeting a run first read after it was held, as a new source's first run reads its past ones)."""
    day = date.fromisoformat(meeting["date"][:10])
    seen = str(meeting.get("first_seen") or "")[:10]
    try:
        return max(day, date.fromisoformat(seen)) if seen else day
    except ValueError:
        return day


def document_lag(meeting: dict) -> int:
    """Days from when a documented meeting's documents could first be had (listed_on()) to its first saved one, or
    0: a link its listing gives, or a document saved before the meeting."""
    saved = [str(d.get("fetched_at") or "")[:10] for f in SAVED_FIELDS for d in meeting.get(f) or []
             if isinstance(d, dict)]
    saved = [s for s in saved if s]
    if not saved:
        return 0
    try:
        return max(0, (date.fromisoformat(min(saved)) - listed_on(meeting)).days)
    except ValueError:
        return 0


def first_saved(meetings: list[dict]) -> str | None:
    """The day the source's first document was saved: its meetings before it were recorded from a listing that
    reaches back further than its documents are read (a reader's `since`), so they have none, whatever its rate."""
    saved = [str(d.get("fetched_at") or "")[:10] for m in meetings for f in SAVED_FIELDS for d in m.get(f) or []
             if isinstance(d, dict)]
    return min((s for s in saved if s), default=None)


def quiet_stretch(meetings: list[dict], today: str) -> dict | None:
    """Whether a source's documents have gone missing, from its meetings as the store has them: its newest past,
    held meetings (held()) have no document, in a row, where its history makes that less likely than
    QUIET_CHANCE by chance.

    The history is its held meetings before the stretch, back HISTORY_DAYS and no further than its first saved
    document (first_saved()): at least MIN_HISTORY of them, or None. Its rate r is the share with a document, counted as if one more had none, so a short history never
    reads as certain. A stretch meeting listed a days ago would have had a document by now with chance
    r * (the share of the history's documented meetings whose first came within a days, document_lag()); the
    chance none of them has one is the product of the rest. Reported from MISSING_MIN_EVENTS meetings on. Else
    {"meetings": n in the stretch, "since": the first's date, "rate": r, "chance": the product}."""
    past = sorted((m for m in meetings if held(m, today)), key=lambda m: m["date"], reverse=True)
    stretch = []
    for m in past:
        if has_document(m):
            break
        stretch.append(m)
    if len(stretch) < MISSING_MIN_EVENTS:
        return None
    first = stretch[-1]["date"]
    oldest = max(date.fromordinal(date.fromisoformat(first[:10]).toordinal() - HISTORY_DAYS).isoformat(),
                 first_saved(meetings) or "")
    history = [m for m in past[len(stretch):] if m["date"] >= oldest]
    if len(history) < MIN_HISTORY:
        return None
    documented = [m for m in history if has_document(m)]
    rate = len(documented) / (len(history) + 1)
    if rate <= 0:
        return None
    lags = sorted(document_lag(m) for m in documented)
    day = date.fromisoformat(today)
    chance = 1.0
    for m in stretch:
        age = (day - listed_on(m)).days
        chance *= 1 - rate * sum(1 for lag in lags if lag <= age) / len(lags)
    if chance >= QUIET_CHANCE:
        return None
    return {"meetings": len(stretch), "since": first, "rate": round(rate, 2), "chance": round(chance, 4)}


def describe(found: dict) -> str:
    """quiet_stretch()'s finding, for the step's error."""
    return (f"no document for its last {found['meetings']} past meetings (since {found['since']}), where its own "
            f"history ({found['rate']:.0%} of meetings with one) makes that a {found['chance']:.2%} chance: has the "
            "page changed?")
