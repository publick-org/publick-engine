"""Collect a city's meetings, and the agendas and minutes their events link, from its Revize website's calendar.

The calendar is one JSON request, every event the site's calendars have ever had (pipeline/revize.py): it
takes no date range, so each run reads it whole, 2 to 4 MB, and keeps only the events it records.
[revize_calendar_meetings] names the site (site_url), its webspace and server (as its pages name them), and
the calendars of meetings: a list (["Official Meetings"]), or a table of each calendar's board (Quincy's
"Planning" = "Planning Board"). An event's name is its title without a time after it ("Licensing Board
@6:00p.m."). Its board is the longest of the town's boards ([meetings] boards) or of `bodies` (names that
differ from a board's) its name names, else its calendar's board where `calendars` gives one, if the name names
no other body; an event with neither isn't recorded, and the names such events share are reported (unrecognized),
so a person can add them to `bodies` or leave them out with exclude_pattern (a region's planning group, a school
district's own meetings read from its own portal).

Each run:
- reads the calendar, and records each meeting from `since` to days_ahead (default 90) ahead, or updates it
  with what changed: its date, time, place, status ("Cancelled" in its title cancels it, "Special" makes it a
  special meeting), its Zoom link and other links. The time is the event's start, unless it's an all-day
  event; its end is the calendar's default length, not the meeting's, and isn't kept. An event that repeats
  isn't read, and is reported (repeating). An upcoming meeting whose event the calendar no longer has is marked
  as no longer listed (one moved past days_ahead is still listed). A calendar with no events at all is an
  error; calendars of meetings with none, where an earlier run listed meetings in them (a calendar renamed),
  take none for gone until they have events again, and the run warns;
- saves each meeting's agenda and minutes that its event links (pipeline/revize.py save_all()), newest meeting
  first, until the run has saved max_documents_per_run (default 60); the rest wait for the next run, which lists
  them again. The agenda is the most revised its event links ("SECOND REVISED AGENDA" over "REVISED AGENDA"
  over "AGENDA"), and of two copies of it, the one with a text layer: the accessible copy ("ADA AGENDA") is tried
  first, and the other only where it has none. What isn't saved is kept as the meeting's links. A calendar's
  file has no upload time in its address, so an upcoming meeting's agenda is read again each day from a week
  before it, and saved as a new version only where it changed. Three files failing one after another (the site
  down) stop the run, its status saved first.

The run keeps one copy of the calendar while it reads it: the response's bytes, then the events it records;
the rest are dropped as they're read.

Requests are spaced request_delay (default 2) seconds apart, across every process on the machine that reads
the same host (pipeline/http.py HostLimiter); a file's redirect to Revize's file server waits its turn there
too. The reader names no vendor: each town's calendar is known by its own host; downloads take a turn at Revize's
file servers (revize.FILES_GATE). A refusal (HTTP 401, 403, or 429 after the client's retries) or a browser check
stops the run with an error: Publick never works around one.

Usage:
    python -m pipeline.fetch_revize_calendar_meetings [--town fall-river]
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from pipeline import dates, meeting_reader, revize
from pipeline.filelist import title_for
from pipeline.http import FetchError
from pipeline.meeting_names import parse_name
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import merge, slugify, unique_slug
from pipeline.waiting import Waiting

SOURCE = revize.CALENDAR
# The calendar's answer is every event it has: more than this is an error, not read.
MAX_BYTES = 64 * 1024 * 1024


def meeting_id(event_id: str) -> str:
    return f"{SOURCE}-{event_id}"


def calendar_names(settings: dict) -> set[str]:
    return {c.strip().lower() for c in settings["calendars"]}


def read_events(client, settings: dict, start: str, end: str, boards: list[str] | tuple = ()
                ) -> tuple[list[dict], dict, Counter]:
    """The events of the calendars of meetings from start to end; what the calendar has ({"total": its events,
    "in_calendars": those in the calendars of meetings, "ids": their ids, whatever their date}); and the names of
    those whose board isn't known (by their title without dates and times). A calendar with no events at all is an
    error: the handler answers so when it's asked wrongly, never for a site with a calendar."""
    url = revize.calendar_url(settings)
    response = client.get(url)
    content = response.content
    if len(content) > MAX_BYTES:
        raise FetchError(f"{url}: {len(content):,} bytes, more than the {MAX_BYTES:,} a calendar is read up to")
    try:
        items = json.loads(content)
    except ValueError as e:
        raise FetchError(f"{url}: not the calendar's JSON ({e})") from None
    del content, response
    if not isinstance(items, list):
        raise FetchError(f"{url}: not a list of events")
    if not items:
        raise FetchError(f"{url}: no events at all; are webspace and server the site's?")
    wanted, unknown = calendar_names(settings), Counter()
    found = {"total": len(items), "in_calendars": 0, "ids": set(), "repeating": Counter(), "by_calendar": Counter()}
    events = []
    # Each item is read and dropped in turn: what's kept is the events recorded.
    while items:
        item = items.pop()
        if not isinstance(item, dict) or str(item.get("primary_calendar_name") or "").strip().lower() not in wanted:
            continue
        found["in_calendars"] += 1
        found["by_calendar"][str(item.get("primary_calendar_name")).strip().lower()] += 1
        found["ids"].add(str(item.get("id") or item.get("rid") or ""))
        day = str(item.get("start") or "")[:10]
        if not (start <= day <= end):
            continue
        event = revize.parse_event(item, settings["site_url"])
        if event is None:
            continue
        name = revize.event_name(event["title"])
        if revize.excluded(name, settings):
            continue
        if item.get("rrule"):
            # A series (its first occurrence's date, and a rule for the rest) isn't read as one meeting: reported.
            found["repeating"][" ".join(dates.without_dates(parse_name(name)["title"]).split())] += 1
            continue
        calendar = next((c for c in settings["calendars"] if c.strip().lower() == event["calendar"].strip().lower()), None)
        event["body"] = revize.board_for(name, settings, calendar, boards)
        if event["body"] is None:
            unknown[" ".join(dates.without_dates(parse_name(name)["title"]).split())] += 1
            continue
        events.append(event)
    events.sort(key=lambda e: (e["date"], e["id"]))
    return events, found, unknown


def record_event(store: dict, event: dict, settings: dict, stamp: str) -> tuple[dict, bool]:
    name = revize.event_name(event["title"])
    found = parse_name(name, [event["body"]], {})
    # The status from the whole title: "… @ 4:00 PM - CANCELLED" has it after the time the name leaves out.
    status = parse_name(event["title"], [event["body"]], {})["status"]
    meeting = store.get(meeting_id(event["id"]))
    created = meeting is None
    if created:
        meeting = {"id": meeting_id(event["id"]), "source": SOURCE, "source_url": revize.page_url(settings),
                   "source_name": settings["source_name"], "event_id": event["id"], "first_seen": stamp,
                   "slug": unique_slug(f"{event['date']}-{slugify(event['body'])}", store), "date": event["date"],
                   "body": event["body"], "start_time": event["start_time"], "status": status}
        store[meeting["id"]] = meeting
    fields = {"date": event["date"], "body": event["body"], "status": status, "special": found["special"],
              "title": title_for(event["body"], found["special"]), "posted_title": event["title"],
              "start_time": event["start_time"], "location": event["place"], "remote_url": event["remote_url"],
              "calendar": event["calendar"].strip().lower(), "listed": True}
    fields.update(event["video"] or {})
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp
    return meeting, created


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings = job.settings
    since = str(settings["since"])
    today = now.date().isoformat()
    until = (now.date() + timedelta(days=settings.get("days_ahead", 90))).isoformat()
    boards = job.config.get("meetings", {}).get("boards", [])
    events, calendar, unknown = read_events(client, settings, since, until, boards)

    listed, created = set(), 0
    plans = []
    for event in events:
        meeting, new = record_event(store, event, settings, stamp)
        created += new
        listed.add(meeting["id"])
        plans.append((meeting, event))
    # Upcoming meetings whose event is gone from the calendar: not one moved past days_ahead, which it still has.
    # Calendars of meetings with no events, where an earlier run listed meetings in them (renamed, or their events
    # moved to another), take none for gone, on this run or the next, until they have events again: the run warns.
    # Each calendar of meetings by itself: one with no events, where an earlier run had some, is emptied until it has
    # events again (its count kept as it was, in calendar_events_before).
    counts = {c.strip().lower(): calendar["by_calendar"][c.strip().lower()] for c in settings["calendars"]}
    # The last run's counts, each checked: a table or count of the wrong kind (a status edited by hand) is read as
    # none, and noted, rather than stop every run.
    notes: list[str] = []
    before = {c: revize.count_of(n) for key in ("calendar_events", "calendar_events_before")
              for c, n in revize.kept_table(previous, key, lambda n: True, notes).items()}
    if not before and revize.count_of(previous.get("meetings_listed")) and not calendar["in_calendars"]:
        before = {c: previous["meetings_listed"] for c in counts}  # a status from before calendars were counted
    emptied = sorted(c for c, n in counts.items() if not n and before.get(c))
    for meeting in store.values():
        held = meeting.get("calendar") in emptied or (emptied and not meeting.get("calendar"))
        if (not held and meeting.get("source") == SOURCE and today <= meeting["date"] <= until
                and meeting["id"] not in listed and meeting.get("event_id") not in calendar["ids"]
                and meeting.get("listed", True)):
            merge(meeting, {"listed": False}, stamp, track=True)

    errors, waiting = notes, Waiting()
    tries = revize.Tries(previous.get("failed_files"), today)
    errors += tries.notes
    saver = revize.Saver(client, job.storage, SOURCE, stamp, settings.get("max_documents_per_run", 60), tries)

    def status() -> dict:
        return {
            "updated_at": stamp,
            "events_in_calendar": calendar["total"],
            "events_in_calendars_of_meetings": calendar["in_calendars"],
            "calendar_events": counts,
            # The calendars of meetings with no events where an earlier run had some: their meetings are kept.
            "calendars_emptied": emptied,
            "calendar_events_before": {c: before[c] for c in emptied},
            "meetings_listed": len(listed),
            "meetings_created": created,
            "documents_added": saver.added,
            "documents_changed": saver.changed,
            "documents_failed": saver.failures,
            "downloads": saver.downloads,
            **waiting.status("documents"),
            "requests": getattr(client, "request_count", None),
            **new_names("unrecognized", unknown, previous),
            # Series of events (rrule), by name: not read as meetings.
            **new_names("repeating", calendar["repeating"], previous),
            "errors": errors,
            # Each file that failed, with its tries (revize.Tries): one given up isn't asked for again until a week on,
            # or ever, where it's gone.
            "failed_files": tries.kept(),
        }

    try:
        for meeting, event in sorted(plans, key=lambda p: (p[0]["date"], p[0]["id"]), reverse=True):
            revize.save_all(saver, meeting, event, settings, event["id"], errors, waiting, today)
    except FetchError:
        # The site seems down (revize.Stopped), or refused, or checked the browser: what was read, and each file's
        # tries, are kept for the next run; the step fails.
        job.save_store()
        from pipeline.files import save_json
        from pipeline.meeting_store import meetings_dir
        save_json(meetings_dir(job.data_dir) / READER.status_file, status())
        raise
    return status()


def failure(e: FetchError) -> str:
    return (f"The city website's calendar could not be read: {e}"
            + (". The site refused or checked the browser; Publick doesn't work around that." if revize.refused(e) else ""))


def warnings(status: dict) -> list[str]:
    found = []
    if status["calendars_emptied"]:
        found.append(f"Calendars of meetings with no events, where an earlier run had some: {', '.join(status['calendars_emptied'])}. "
                     "Their meetings are kept as they were. Has a calendar been renamed?")
    found += [f"A series of events, not read as meetings: {name!r}" for name in status.get("new_repeating", [])]
    return found


# No vendor: each town's calendar is on its own address, known by its host; Revize's shared file servers are taken a
# turn at as one (revize.FILES_GATE).
READER = Reader("revize_calendar_meetings", None, "The city website's calendar", delay=2.0, timeout=90.0,
                shared_pace=True, hidden=("failed_files",), unplaced=("new_unrecognized", "No listed board for {name!r}"),
                warnings=warnings, failure=failure)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
