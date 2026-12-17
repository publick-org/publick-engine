"""Collect a board's meetings, agendas and minutes from a city's listing of its events' documents.

Somerville's School Committee posts its agendas, minutes and recordings on the city's
"Agendas, Minutes, & More" page (see pipeline/meetingdocs.py). Meetings are recorded
alongside the town's under data/meetings/, as posted by [meetingdocs_meetings] source_name:
the boards are named in its bodies and body.

A town may read several listings, one a department (meetingdocs.listings()): each is read in turn.
An event two of them show is kept as the first that names it does; one a listing leaves out or can't
name, a later listing may name, and a title is reported only if no listing names it. Each meeting
keeps the listing that named it, and each run marks the meetings of a listing with fallback = true so,
read that run or not (mark_fallbacks(); meetingdocs.py, pipeline/listings.py).

Each run reads each listing from `since` on, a page at a time, newest first, until a page
reaches back past `since` or is the last (at most max_pages, default 10), and keeps meetings
to days_ahead (default 90) days ahead. A meeting's agenda and minutes are saved when first
posted, and again, as a new version with the change in the meeting's history, when a newer
one is posted (a revised agenda, the minutes once adopted) and its content differs. Minutes
posted as a Word file are saved as a PDF of their text. A cancelled meeting's documents
aren't saved. Newest meetings first, until a run has saved max_documents_per_run (default
60). An upcoming meeting that leaves the listing that named it is marked as no longer listed, unless
that listing is short (pipeline/listing_guard.py: it lists no meetings, or far fewer than on the last run,
or would take off most of those ahead): then its meetings are kept as they were and the step fails.

Meetings with no board are listed in the run's summary, not guessed at.

Events whose documents cell links documents this reader finds none in (a layout it doesn't know)
are listed in the status's unread_documents; more than a quarter of those that link documents
(meetingdocs.UNREAD_SHARE) fails the step, so a change to the page isn't passed over unseen. So does a run whose listed past events have no document at all, when the
source's own history says that many would have had one (documents_missing.documents_missing(): the
status's documents_missing). Both are the step's own kind of error, documents_missing.

Usage:
    python -m pipeline.fetch_meetingdocs_meetings [--town somerville]
"""

from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timedelta
from pathlib import Path

from pipeline import documents_missing, listing_guard, meeting_reader, meetingdocs, wordfile
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import (add_document, merge, save_document, slugify,
                                    unique_slug)
from pipeline.filelist import title_for
from pipeline.http import DOCUMENTS_MISSING, FetchError, note_failed_source
from pipeline.waiting import Waiting



def new_meeting(store: dict, found: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": f"{meetingdocs.SOURCE}-{found['id']}",
        "source": meetingdocs.SOURCE,
        "source_url": found["url"],
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{found['date']}-{slugify(found['body'])}", store),
        "date": found["date"],
        "body": found["body"],
        # As first listed, so the first run's merge records no change.
        "start_time": found["start_time"],
        "end_time": None,
        "status": found["status"],
    }
    store[meeting["id"]] = meeting
    return meeting


def update_document(client, meeting: dict, kind: str, picked: dict, storage, settings: dict, stamp: str,
                    counts: dict) -> None:
    """Save the agenda or minutes the listing names if it's new or newer, adding to `counts`."""
    field = "agendas" if kind == "agenda" else "minutes"
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    if latest and latest["source_url"] == picked["url"] and latest.get("posted") == picked["posted"]:
        return
    # A Word file is saved as a PDF of its text (pipeline/wordfile.py); the page links the city's own file too. One
    # that can't be read raises wordfile.Unreadable, a FetchError: that one file is reported, and the rest are read.
    content, converted = wordfile.as_pdf(client.get(picked["url"]).content, picked["url"])
    sha = hashlib.sha256(content).hexdigest()
    if wordfile.unchanged(latest, content, converted, storage, field):
        # Posted again with the same content (or, converted, the same text: pipeline/wordfile.py): remember it,
        # so it isn't downloaded again.
        latest.update(source_url=picked["url"], posted=picked["posted"])
        return
    doc_id = f"{meetingdocs.SOURCE}-{meetingdocs.posted_stamp(picked['posted']) or 'undated'}-{sha[:8]}"
    doc = save_document(storage, field, doc_id, content, stamp, sha, title=picked["label"] or picked["file"],
                        source_url=picked["url"], original_filename=picked["file"] or None, posted=picked["posted"],
                        **({"converted_from": converted} if converted else {}))
    counts["changed" if add_document(meeting, field, kind, doc, stamp) else "added"] += 1


def mark_fallbacks(store: dict, settings: dict) -> None:
    """Mark each of the source's meetings a fallback listing's or not, as the config says now: every one, read this
    run or not (one past max_pages, or no longer listed), so a listing made a fallback, or no longer one, is so for
    all its meetings at once. A meeting recorded before records named their listing is the table's own first
    listing's."""
    found = meetingdocs.listings(settings)
    fallback = {listing["page_url"]: bool(listing.get("fallback")) for listing in found}
    for meeting in store.values():
        if meeting.get("source") != meetingdocs.SOURCE:
            continue
        if fallback.get(meeting.get("listing_url") or found[0]["page_url"], False):
            meeting["fallback"] = True
        else:
            meeting.pop("fallback", None)


def read_listing(client, settings: dict, since: str) -> list[dict]:
    """Every event the listing has from `since` on, newest first."""
    events = []
    for page in range(settings.get("max_pages", 10)):
        text = client.get(meetingdocs.listing_url(settings, since, page)).text
        found = meetingdocs.parse_listing(text, settings["page_url"])
        events += found
        if not found or not meetingdocs.has_next(text) or min(e["date"] for e in found) < since:
            break
    return events


def read(job: Run) -> dict:
    client, now, stamp, store = job.client, job.now, job.stamp, job.store
    storage, previous = job.storage, job.previous
    today = now.date().isoformat()
    settings = job.settings
    since = str(settings["since"])
    until = (now.date() + timedelta(days=settings.get("days_ahead", 90))).isoformat()

    events, found, unnamed = {}, {}, {}
    # Each listing, judged against the last run's before it takes meetings off (pipeline/listing_guard.py).
    keys = [listing["page_url"] for listing in meetingdocs.listings(settings)]
    listings, first = listing_guard.Listings(previous, keys), keys[0]
    for listing in meetingdocs.listings(settings):
        # One event can be on two pages as the listing moves between requests, or in two listings (a joint
        # meeting of two departments): kept as the first listing that names it does. One an earlier listing
        # left out (exclude_pattern) or couldn't name is this one's to name.
        read_now = {e["id"]: e for e in read_listing(client, listing, since) if since <= e["date"] <= until}
        listings.read(listing["page_url"], len(read_now))
        for key, e in read_now.items():
            events.setdefault(key, e)
        candidates = [e for key, e in read_now.items() if key not in found]
        mapped, missed = meetingdocs.to_meetings(candidates, listing)
        for item in mapped:
            found[item["id"]] = {**item, "listing_url": listing["page_url"]}
        unnamed.update({e["id"]: e["title"] for e in candidates if e["title"] in missed})
    # Titles no listing names: one another listing named isn't missing a board.
    unrecognized = [title for key, title in unnamed.items() if key not in found]
    events, found = list(events.values()), list(found.values())

    created, listed = 0, {}
    for item in found:
        meeting = store.get(f"{meetingdocs.SOURCE}-{item['id']}")
        if meeting is None:
            meeting = new_meeting(store, item, settings, stamp)
            created += 1
        fields = {k: item[k] for k in ("date", "body", "status", "special")}
        if item["start_time"]:
            fields["start_time"] = item["start_time"]
        fields.update(item.get("video") or {})
        merge(meeting, {**fields, "title": title_for(item["body"], item["special"]), "posted_title": item["title"],
                        "documents_url": item["url"], "listed": True}, stamp, track=True)
        # Which listing named it, not a change the city made: kept with no history.
        meeting["listing_url"] = item["listing_url"]
        meeting["last_seen"] = stamp
        listed[meeting["id"]] = item

    mark_fallbacks(store, settings)

    # An upcoming meeting no longer listed was most likely called off or moved: judged by the listing that named it
    # (one recorded before records named their listing, or named by a listing no longer in the config, is the first
    # listing's).
    listings.unlist((m for m in store.values() if m.get("source") == meetingdocs.SOURCE and m["date"] >= since),
                    set(listed), today, stamp, lambda m: m["listing_url"] if m.get("listing_url") in keys else first)

    errors, counts = [], {"added": 0, "changed": 0}
    limit, waiting = settings.get("max_documents_per_run", 60), Waiting()
    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"]), reverse=True):
        if meeting.get("source") != meetingdocs.SOURCE or meeting["date"] < since:
            continue
        # An upcoming meeting no longer listed was most likely called off or moved.
        if meeting["id"] not in listed:
            continue
        item = listed[meeting["id"]]
        if item["status"] == "cancelled":
            continue
        for kind in ("agenda", "minutes"):
            if kind not in item:
                continue
            if counts["added"] + counts["changed"] >= limit:
                waiting.add(meeting["date"])
                continue
            try:
                update_document(client, meeting, kind, item[kind], storage, settings, stamp, counts)
            except FetchError as e:
                errors.append(str(e))

    # When a run last read any document: the history the next runs judge a missing stretch by ends there, so a
    # long one doesn't lower the town's own rate (documents_missing.documents_missing()).
    seen_at = stamp if any(e["documents"] for e in events) else previous.get("documents_seen_at")
    history = [m for m in store.values() if m.get("source") == meetingdocs.SOURCE and m["date"] < today
               and (not seen_at or m["date"] < seen_at[:10])]
    missing = documents_missing.documents_missing(events, history, today)
    status = {
        "updated_at": stamp,
        "meetings_listed": len(found),
        "meetings_created": created,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # Titles with no board: add them, or words in them, to [meetingdocs_meetings.bodies] if they're a board's.
        **new_names("unrecognized", unrecognized, previous),
        "errors": errors,
        # Events whose documents cell has links this reader found no document in: the page's layout has changed.
        "unread_documents": sorted(e["id"] for e in events if e.get("unread_documents")),
        # Of the events that link documents, how many, for the share unread (meetingdocs.UNREAD_SHARE).
        "events_with_documents": sum(1 for e in events if e["documents"] or e.get("unread_documents")),
        # Documents whose label says none of the types the reader knows (meetingdocs.TYPES).
        "untyped_documents": sum(1 for e in events for d in e["documents"] if not d["type"]),
        **({"documents_seen_at": seen_at} if seen_at else {}),
        # No document across more listed past events than the town's history makes likely (documents_missing()).
        **({"documents_missing": missing} if missing else {}),
        **listings.status(),
    }
    return status


def documents_checks(config: dict, status: dict) -> int:
    """Fail the step when its documents would be passed over unseen: with its own kind of error, so the run,
    checks.json and the daily alert say so."""
    name = config["meetingdocs_meetings"].get("source_name", "")
    unread = status["unread_documents"]
    if unread and len(unread) > meetingdocs.UNREAD_SHARE * max(status["events_with_documents"], 1):
        note_failed_source("meetingdocs_meetings", name, kind=DOCUMENTS_MISSING)
        print(f"::error::{len(unread)} of {status['events_with_documents']} events link documents this reader can't "
              f"read (a changed layout?): {', '.join(unread)}")
        return 1
    if unread:
        print(f"::warning::Events whose document links this reader can't read: {', '.join(unread)}")
    if status.get("documents_missing"):
        missing = status["documents_missing"]
        note_failed_source("meetingdocs_meetings", name, kind=DOCUMENTS_MISSING)
        print(f"::error::No document across {missing['events']} listed past events, where the town's history "
              f"({missing['rate']:.0%} of meetings with one) makes {missing['needed']} enough to tell: has the page changed?")
        return 1
    return 0


# Its listing's documents are judged as it reads them (documents_checks()), not from the store after the run.
READER = Reader("meetingdocs_meetings", "meetingdocs", "The city's listing of meeting documents", delay=2.0,
                unplaced=("new_unrecognized", "No listed board for {name!r}"), checks=documents_checks,
                judges_documents=True)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
