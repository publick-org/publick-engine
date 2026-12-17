"""Whether a meetings reader may take an upcoming meeting off the town's listing: the step every reader shares.

A reader marks an upcoming meeting its source no longer lists as no longer listed ("listed": False): the site
shows it as taken off, and the digest and the meetings server say so. A listing that answers but lists nothing,
far fewer meetings than it did, or none of those ahead (a maintenance page, a changed query or template, a page
that failed partway) says nothing of the meetings it leaves out. So each listing a reader reads (a page, a
portal's list, a calendar, a query) is judged here, and its meetings are taken off here (Listings.unlist()).

A listing is short where it lists none where it last listed some, or (where it last listed more than SMALL) fewer
than half as many; where it would take off more than half of its upcoming meetings, of more than SMALL; where it
lists none at all and would take meetings off; or where it was read only in part (a page whose other pages or
folders failed) and would take meetings off. A listing that couldn't be read at all takes nothing off.

A short listing that would take meetings off keeps them as they were, is reported, and fails the step (checks(),
from pipeline/meeting_reader.py), until it has been short on SHORT_RUNS days in a row of the runs that read it:
then it's taken as it is, and said so, as a CivicLive board gone from its list is
(pipeline/fetch_civiclive_meetings.py ABSENT_RUNS). A run again the same day doesn't count, and a run that finds
it not short starts the count again. A listing of none is never
taken as it is (but where it last listed SMALL or fewer: the one meeting ahead called off), as a calendar or a
Revize page that lists none isn't (pipeline/fetch_meetings.py, fetch_revize_meetings.py): it fails the step every
run until it lists meetings again, or leaves the config.

A listing far shorter than on the last run that would take nothing off (a page of this year's meetings in
January) fails nothing; its count is taken as the one to judge by once it has held for SHORT_RUNS days in a row.

What each listing last listed is kept in the reader's status (listings, by the listing's own address), with the
days each short one has been short (short_listings). A listing the config still names that the run doesn't read
keeps both; one it no longer names is dropped.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from pipeline.http import note_failed_source
from pipeline.meeting_store import merge

# How many days a listing must be short on, in a row of the runs that read it, before it's taken as it is
# (CivicLive's ABSENT_RUNS).
SHORT_RUNS = 2
# A listing that last listed this many meetings or fewer is short only when it lists none, and one with this many
# upcoming meetings or fewer may take them all off: one of two meetings called off is half of them.
SMALL = 2


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class Listings:
    """The listings a reader reads in a run (`keys`, those its config names now), judged against what each listed
    on the last run (its status)."""

    def __init__(self, previous: dict, keys: Iterable[str]):
        self.keys = set(keys)
        kept = previous.get("listings")
        self.before = ({k: n for k, v in kept.items() if k in self.keys and (n := _count(v)) is not None}
                       if isinstance(kept, dict) else {})
        short = previous.get("short_listings")
        self.short_before = ({k: v for k, v in short.items()
                              if k in self.keys and isinstance(v, dict) and _count(v.get("runs"))}
                             if isinstance(short, dict) else {})
        # The listings read this run, each with what it listed (None for a lookup by id); those read only in part.
        self.read_now: dict[str, int | None] = {}
        self.partial: set[str] = set()
        self.counts: dict[str, int] = {}
        self.short: dict[str, dict] = {}
        self.accepted: dict[str, dict] = {}

    def read(self, key: str, count: int, whole: bool = True) -> None:
        """A listing read this run, which listed `count` meetings; `whole` False where part of it couldn't be read
        (a page's other pages or folders)."""
        self.read_now[key] = count
        if not whole:
            self.partial.add(key)

    def asked(self, key: str) -> None:
        """A lookup of the meetings it expects, by id (ProudCity's upcoming posts), answered this run: judged only by
        what it would take off."""
        self.read_now[key] = None

    def _fewer(self, key: str) -> dict | None:
        count, before = self.read_now[key], self.before.get(key, 0)
        if count is not None and key not in self.partial and before and (
                count == 0 or (before > SMALL and count * 2 < before)):
            return {"listed": count, "before": before}
        return None

    def _runs(self, key: str, today: str) -> int:
        """The days the listing has been short on, today's included, in a row of the runs that read it: a run again
        the same day doesn't count, and a run that finds it not short starts the count again."""
        last = self.short_before.get(key) or {}
        return last.get("runs", 0) + (last.get("on") != today)

    def unlist(self, meetings: Iterable[dict], listed: set, today: str, stamp: str,
               key_of: Callable[[dict], str | None], until: str | None = None) -> int:
        """Mark the upcoming meetings (today to `until`, if given) still listed that their listing (key_of) no longer
        lists as no longer listed, where that listing was read this run and isn't short. Returns how many."""
        ahead: dict[str, list[dict]] = {key: [] for key in self.read_now}
        for meeting in meetings:
            if meeting["date"] < today or (until and meeting["date"] > until) or not meeting.get("listed", True):
                continue
            key = key_of(meeting)
            if key in ahead:
                ahead[key].append(meeting)
        taken = 0
        for key, upcoming in sorted(ahead.items()):
            count, before = self.read_now[key], self.before.get(key, 0)
            going = [m for m in upcoming if m["id"] not in listed]
            fewer, partial = self._fewer(key), key in self.partial
            if not going:
                if fewer:
                    # Nothing at stake: its shorter count is the one to judge by once it's held SHORT_RUNS days.
                    runs = self._runs(key, today)
                    if runs < SHORT_RUNS:
                        self.short[key] = {**fewer, "taking_off": 0, "upcoming": len(upcoming), "runs": runs,
                                           "on": today}
                        continue
                if not partial and count is not None:
                    self.counts[key] = count
                continue
            if not (fewer or partial or count == 0 or (len(upcoming) > SMALL and len(going) * 2 > len(upcoming))):
                if count is not None:
                    self.counts[key] = count
            else:
                entry = {**(fewer or {}), **({"read_in_part": True} if partial else {}),
                         "taking_off": len(going), "upcoming": len(upcoming), "runs": self._runs(key, today),
                         "on": today}
                # A listing of none says nothing of what it leaves out (but the one meeting ahead of a small one).
                if count == 0 and not 0 < before <= SMALL:
                    entry["never"] = True
                if entry.get("never") or entry["runs"] < SHORT_RUNS:
                    self.short[key] = entry
                    continue
                self.accepted[key] = entry
                if count is not None and not partial:
                    self.counts[key] = count
            for meeting in going:
                merge(meeting, {"listed": False}, stamp, track=True)
            taken += len(going)
        return taken

    def status(self) -> dict:
        """What the reader's status keeps: each listing's count (what it listed when last taken as it was), and those
        short, with their days. A listing the config names that wasn't read this run keeps both."""
        counts = {**self.before, **self.counts}
        # A listing not read this run keeps its days, marked unread: its error is the failed read's, not this.
        short = {**{k: {**v, "unread": True} for k, v in self.short_before.items() if k not in self.read_now},
                 **self.short}
        found = {"listings": dict(sorted(counts.items())), "short_listings": dict(sorted(short.items()))}
        if self.accepted:
            found["short_listings_accepted"] = dict(sorted(self.accepted.items()))
        return found


def describe(key: str, entry: dict) -> str:
    """What a short listing's status entry says, in words."""
    what = f"{key} would take off {entry.get('taking_off', '?')} of its {entry.get('upcoming', '?')} upcoming meetings"
    if "listed" in entry:
        what += f", listing {entry['listed']} meetings where it listed {entry['before']}"
    if entry.get("read_in_part"):
        what += ", read only in part (its other pages or folders failed)"
    return what


def checks(table: str, name: str, status: dict) -> int:
    """Print the run's short listings, and fail the step (noted for the daily alert as the reader's error) while
    one would take meetings off; one taken as it is this run is a warning."""
    for key, entry in (status.get("short_listings_accepted") or {}).items():
        print(f"::warning::{describe(key, entry)}, on {entry['runs']} days in a row: taken as it is, and those "
              "meetings taken off")
    failing = 0
    for key, entry in (status.get("short_listings") or {}).items():
        if entry.get("unread"):
            continue
        if not entry.get("taking_off", 1):
            print(f"::warning::{key} lists {entry['listed']} meetings, where it listed {entry['before']}; none of its "
                  "upcoming meetings would be taken off")
            continue
        days = (f"short on {entry['runs']} days in a row; a listing of none is never taken as it is"
                if entry.get("never")
                else f"short on {entry['runs']} of the {SHORT_RUNS} days in a row that take it as it is")
        print(f"::error::{describe(key, entry)}: they are kept as they were ({days}). Has the page changed, or is the "
              "site down for maintenance?")
        failing += 1
    if failing:
        note_failed_source(table, name, kind="reader_error")
        return 1
    return 0
