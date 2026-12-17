"""Collect a board's meetings, agendas and minutes from its Diligent Community portal.

Burlington School District's School Board and Portland Public Schools' Board
of Public Education post their meetings on Diligent Community portals (see
pipeline/diligent.py). Meetings are recorded alongside the town's under
data/meetings/, as the district's own: the boards are named in
[diligent_meetings] bodies and body.

Each run reads the portal's list of meetings from `since` to days_ahead
(default 90) days ahead, once. A meeting's documents are read when it is new,
upcoming, or recent (recheck_days, default 60) and published: an agenda can be
revised up to the meeting, and minutes are posted as a draft and adopted
later. The agenda is saved as a PDF of the agenda alone, the minutes as the
portal's PDF (or their Word document printed to PDF). A document is downloaded
again only when the portal marks it modified, or, on a portal whose listing
marks none (an older CivicWeb portal), when the HTTP Last-Modified its address
answers a HEAD with changes (update_document); it's saved as a new version,
with the change in the meeting's history, only when its content changed.
Newest meetings first, until a run
has saved max_documents_per_run (default 60): the first run of a long year
reads the rest on later runs. A cancelled meeting's documents aren't read.
An upcoming meeting that leaves the portal is marked as no longer listed, unless
the list is short (pipeline/listing_guard.py: it names no meetings, or far fewer
than on the last run, or would take off most of those ahead): then its meetings
are kept as they were and the step fails.

Meetings with no board are listed in the run's summary, not guessed at.

Usage:
    python -m pipeline.fetch_diligent_meetings [--town burlington]
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from pipeline import diligent, listing_guard, meeting_reader, packets, wordfile
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import (add_document, merge, save_document, slugify,
                                    unique_slug)
from pipeline.filelist import title_for
from pipeline.http import BrowserCheck, FetchError, RateLimited, listing
from pipeline.waiting import Waiting

POSTED_ON = "Diligent Community"


def new_meeting(store: dict, found: dict, settings: dict, stamp: str, source: str = diligent.SOURCE) -> dict:
    meeting = {
        "id": f"{source}-{found['id']}",
        "source": source,
        "source_url": diligent.meeting_page(settings, found["id"]),
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{found['date']}-{slugify(found['body'])}", store),
        "date": found["date"],
        "body": found["body"],
        # As first listed, so the first run's merge records no change.
        "start_time": found["start_time"],
        "end_time": None,
        "location": found["location"],
        "remote_url": found["remote_url"],
        "status": found["status"],
    }
    store[meeting["id"]] = meeting
    return meeting


def wants_documents(meeting: dict, today: str, recent: str) -> bool:
    """Whether to read a meeting's documents this run: never read yet, or still able to change
    (an upcoming meeting's agenda; a recent meeting's minutes, draft then adopted)."""
    if meeting["status"] == "cancelled" or not meeting.get("published"):
        return False
    return "documents_checked" not in meeting or meeting["date"] >= recent or meeting["date"] >= today


def original_filename(disposition: str) -> str | None:
    found = re.search(r'filename="?([^";]+)', disposition or "")
    return found.group(1).strip() if found else None


def saved_text_is(storage, field: str, latest: dict, content: bytes) -> bool:
    """Whether the saved copy of a document holds the same words as `content` (wordfile.same_text); one that can't
    be read doesn't."""
    try:
        saved = storage.get(field, latest["file"])
    except (OSError, FetchError, KeyError):
        return False
    return wordfile.same_text(content, saved)


def header_mark(client, url: str) -> str | None:
    """The Last-Modified a document's address answers a HEAD with (an older CivicWeb portal's, whose listing of a
    meeting's documents gives none), or None where it gives none, the client can't ask, or the HEAD fails (a host
    that refuses HEAD): the document is then read as one with no mark. A listing pass, which downloads no document,
    asks none. A host that refuses the client (a browser check, a long Retry-After) is an error, as a GET's
    refusal is (the meeting's error)."""
    head = getattr(client, "head", None)
    if head is None or listing():
        return None
    try:
        return head(url).headers.get("Last-Modified") or None
    except (BrowserCheck, RateLimited):
        raise
    except FetchError:
        return None


def update_document(client, meeting: dict, kind: str, picked: dict, storage, settings: dict, stamp: str,
                    counts: dict, source: str = diligent.SOURCE, posted_on: str = POSTED_ON) -> None:
    """Save the agenda or minutes the portal lists if it's new or changed, adding to `counts`.

    A document the portal's listing marks modified (LastModified) is downloaded again when the mark changes. One it
    doesn't (an older CivicWeb portal's) is asked for its HTTP Last-Modified with a HEAD each time its meeting's
    documents are read (new, upcoming, or within recheck_days), and downloaded again only when that changes: the
    address and mark last checked are kept on the meeting (checked_documents) once the download is found
    unchanged or saved. Where the address gives no Last-Modified, or the HEAD fails, it's downloaded again only
    while its meeting is today or upcoming, or until it's read once at that address. An unmarked document is saved
    as a new version only if its words differ from the latest saved, from whichever address that came: a draft
    printed from its Word document (type 9) and the PDF posted later (type 10) with the same words are one
    version."""
    field = "agendas" if kind == "agenda" else "minutes"
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    mark = picked["last_modified"]
    unmarked = mark is None
    if not unmarked:
        if latest and latest["source_url"] == picked["url"] and latest.get("last_modified") == mark:
            return
    else:
        mark = header_mark(client, picked["url"])
        checked = meeting.get("checked_documents", {}).get(kind)
        if mark is not None and checked == {"url": picked["url"], "mark": mark}:
            counts["unchanged"] += 1
            return
        # No mark: a past meeting's document already read at this address (saved from it, or found the same as
        # the latest saved) isn't downloaded again.
        if mark is None and meeting["date"] < stamp[:10] and (
                (latest and latest["source_url"] == picked["url"]) or (checked or {}).get("url") == picked["url"]):
            return
    response = client.get(picked["url"])
    content = response.content
    if not content.startswith(b"%PDF"):
        raise FetchError(f"{picked['url']}: not a PDF")
    sha = hashlib.sha256(content).hexdigest()

    def checked_now() -> None:
        # Kept only once the document is found unchanged or saved: a save that fails is tried again next run.
        if unmarked:
            meeting.setdefault("checked_documents", {})[kind] = {"url": picked["url"], "mark": mark}

    if latest and latest["sha256"] == sha:
        # Marked modified with the same content: remember the mark, so it isn't downloaded again.
        if not unmarked:
            latest["last_modified"] = mark
        checked_now()
        counts["unchanged"] += 1
        return
    if unmarked and latest and saved_text_is(storage, field, latest, content):
        # Unmarked, and the same words as the latest saved (printed again as other bytes, or the PDF of the same
        # draft at another address): not a new version.
        checked_now()
        counts["unchanged"] += 1
        return
    doc_id = f"{source}-{picked['id']}-{sha[:8]}"
    doc = save_document(storage, field, doc_id, content, stamp, sha, source_url=picked["url"],
                        posted_by=settings["source_name"], posted_on=posted_on,
                        original_filename=original_filename(response.headers.get("content-disposition", "")),
                        last_modified=mark)
    add_document(meeting, field, kind, doc, stamp)
    checked_now()
    counts["changed" if latest and latest["source_url"] == picked["url"] else "added"] += 1


def read(job: Run, source: str = diligent.SOURCE, posted_on: str = POSTED_ON) -> dict:
    """A run of a Diligent Community portal's reader: [diligent_meetings]'s, or another table's, whose meetings carry
    its own source ("civicweb", pipeline/fetch_civicweb_meetings.py) and whose documents say where they're posted."""
    client, now, stamp, store = job.client, job.now, job.stamp, job.store
    storage, previous = job.storage, job.previous
    today = now.date().isoformat()
    settings = job.settings
    since = str(settings["since"])
    recent = (now.date() - timedelta(days=settings.get("recheck_days", 60))).isoformat()
    until = (now.date() + timedelta(days=settings.get("days_ahead", 90))).isoformat()

    try:
        entries = json.loads(client.get(diligent.listing_url(settings, since, until)).text)
    except ValueError as e:
        raise FetchError(f"{settings['page_url']}: the meetings list isn't JSON ({e})") from None
    if not isinstance(entries, list):
        raise FetchError(f"{settings['page_url']}: the meetings list isn't a list")
    found, unrecognized = diligent.parse_listing(entries, settings)
    # The portal's list, judged against the last run's before it takes meetings off (pipeline/listing_guard.py).
    listings = listing_guard.Listings(previous, [settings["page_url"]])
    listings.read(settings["page_url"], len(found))

    created, listed = 0, set()
    for item in found:
        meeting = store.get(f"{source}-{item['id']}")
        if meeting is None:
            meeting = new_meeting(store, item, settings, stamp, source)
            created += 1
        fields = {k: item[k] for k in ("date", "body", "status", "special", "published", "location", "remote_url")}
        if item["start_time"]:
            fields["start_time"] = item["start_time"]
        merge(meeting, {**fields, "title": title_for(item["body"], item["special"]), "posted_title": item["name"],
                        "listed": True}, stamp, track=True)
        meeting["last_seen"] = stamp
        listed.add(meeting["id"])

    # An upcoming meeting no longer listed was most likely called off or moved.
    listings.unlist((m for m in store.values() if m.get("source") == source), listed, today, stamp,
                    lambda m: settings["page_url"])

    errors, counts = [], {"added": 0, "changed": 0, "checked": 0, "unchanged": 0}
    limit, waiting = settings.get("max_documents_per_run", 60), Waiting()
    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"]), reverse=True):
        if meeting.get("source") != source or meeting["date"] < since:
            continue
        if meeting["id"] not in listed or not wants_documents(meeting, today, recent):
            continue
        if counts["added"] + counts["changed"] >= limit:
            waiting.add(meeting["date"])
            continue
        try:
            listing = json.loads(client.get(diligent.documents_url(settings, meeting["id"].split("-", 1)[1])).text)
            picked = diligent.pick_documents(diligent.document_list(listing), settings)
        except (FetchError, ValueError) as e:
            errors.append(f"{meeting['source_url']}: {e}")
            continue
        counts["checked"] += 1
        failed = False
        if "packet" in picked:
            meeting[packets.FIELD] = picked["packet"]["url"]
        for kind in ("agenda", "minutes"):
            # A board that posts its minutes elsewhere (minutes = false): none are read here.
            if kind in picked and (kind == "agenda" or settings.get("minutes", True)):
                try:
                    update_document(client, meeting, kind, picked[kind], storage, settings, stamp, counts, source,
                                    posted_on)
                except FetchError as e:
                    errors.append(str(e))
                    failed = True
        if not failed:
            meeting["documents_checked"] = stamp

    status = {
        "updated_at": stamp,
        "meetings_listed": len(found),
        "meetings_created": created,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        "meetings_checked": counts["checked"],
        # Documents downloaded or asked for their Last-Modified and found unchanged.
        "documents_unchanged": counts["unchanged"],
        **waiting.status("meetings"),
        "requests": getattr(client, "request_count", None),
        # Meetings with no board: add their name or type to [diligent_meetings.bodies] if they're a board's.
        **new_names("unrecognized", unrecognized, previous),
        "errors": errors,
        **listings.status(),
    }
    return status


READER = Reader("diligent_meetings", "diligent", "The Diligent Community portal", delay=2.0,
                unplaced=("new_unrecognized", "No listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
