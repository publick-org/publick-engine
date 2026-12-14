"""Collect a city's meetings and agendas from the meeting notices on its Drupal website.

A Drupal site serves its notices through JSON:API, each with its meeting's date, board, files and agenda
(see pipeline/drupal.py). Meetings are recorded alongside the town's under data/meetings/, as posted by
[drupal_meetings] source_name: the boards are named in its bodies and departments.

Each run reads only what changed. It lists the notices of meetings from `since` on, the most recently
changed first, with everything each refers to in the same answer, until it reaches those changed before the
previous run started, less two days (MARGIN): one or two requests on most days, at about a hundred notices a
month. A city adds an agenda, revises it, or cancels a meeting by editing its notice, so a changed notice is
all there is to read again. The first run lists every notice from `since` on: on boston.gov, about 1,200 in a
year, 24 requests. A city posts some boards' agendas only two or three days ahead, so the run is meant to be
made several times a day.

Every listed notice whose board is known is recorded as a meeting, with its date, time, place, status, links and
neighborhoods. Notices whose title has no board, and none of whose departments is mapped to one, aren't recorded:
they're kept in meetings/drupal_status.json (skipped) until their meeting is a year past, and recorded once bodies
or departments takes them in, and the names they share are reported (unrecognized). exclude_pattern leaves
notices out for good.

Then each recorded notice's agenda is saved (pipeline/drupal.py agenda_file, agenda_text): newest meeting first,
those more than a week ahead last, until the run has saved max_documents_per_run (default 60) documents. Those
left over are kept in the status file (to_read) and read again by their ids on later runs, 50 to a request. A
cancelled meeting's agenda isn't saved. A file that can't be read (a kind that isn't read, or gone: HTTP 404,
410) is reported, and the notice's typed agenda is taken in its place where it has one; a download that fails
otherwise is tried again on the next FILE_TRIES - 1 runs.

A document is saved again, as a new version with the change in the meeting's history, only when its content
changed: a revised posting at a new address that's the same file is not a change.

An upcoming meeting whose notice the site no longer lists (unpublished, or deleted) is marked as no longer
listed: its ids are asked of the API, 50 to a request.

Usage:
    python -m pipeline.fetch_drupal_meetings [--town boston]
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import drupal, meeting_reader, wordfile
from pipeline.filelist import title_for
from pipeline.http import FetchError, Refused
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import add_document, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting

# The most pages of notices one listing reads: more is an error, not a part of the listing (PAGE_SIZE each).
LISTING_PAGES = 100
# How far before the previous run's start a listing goes back, for a notice changed while that run listed.
MARGIN = timedelta(days=2)
# How many runs a notice is read on while its agenda file fails to download, before the typed agenda is taken.
FILE_TRIES = 3
# Meetings more than this far ahead are read last: their agendas are often filled in later.
AHEAD_DAYS = 7
# How long a skipped notice is kept after its meeting, for a board named later to take it in.
SKIPPED_DAYS = 366


def meeting_id(nid: str) -> str:
    return f"{drupal.SOURCE}-{nid}"


def get_json(client, url: str, params: dict | None = None) -> dict:
    """A JSON:API answer. A site that answers with a page (JSON:API turned off, or a check) is an error naming
    the address."""
    response = client.get(url, params=params, headers={"Accept": "application/vnd.api+json"})
    try:
        doc = json.loads(response.text)
    except ValueError:
        raise FetchError(f"{url}: not JSON (is the site's JSON:API module turned off?)") from None
    if not isinstance(doc, dict) or "data" not in doc:
        raise FetchError(f"{url}: not a JSON:API answer")
    return doc


def list_changed(client, settings: dict, since: str, after: datetime | None, tz: ZoneInfo) -> list[dict]:
    """The notices of meetings from `since` on changed after `after` (all of them, on a first run), the most
    recently changed first."""
    url, params, found = drupal.api_url(settings), drupal.listing_params(settings, since), []
    for _ in range(LISTING_PAGES):
        doc = get_json(client, url, params)
        notices = drupal.parse_listing(doc, settings, tz)
        found += [n for n in notices if after is None or drupal_changed(n) > after]
        nxt = drupal.next_page(doc)
        if not nxt or not notices or (after is not None and drupal_changed(notices[-1]) <= after):
            return found
        url, params = nxt, None
    raise FetchError(f"{drupal.api_url(settings)}: more than {LISTING_PAGES} pages of changed notices")


def drupal_changed(notice: dict) -> datetime:
    return datetime.fromisoformat(str(notice["changed"]).replace("Z", "+00:00"))


def by_ids(client, settings: dict, nids: list[str], tz: ZoneInfo) -> list[dict]:
    """The notices of these node ids the site still lists, with what each refers to."""
    found = []
    for start in range(0, len(nids), drupal.PAGE_SIZE):
        doc = get_json(client, drupal.api_url(settings), drupal.by_id_params(settings, nids[start:start + drupal.PAGE_SIZE]))
        found += drupal.parse_listing(doc, settings, tz)
    return found


class Saver:
    """Saves a meeting's agendas, counting what it saved."""

    def __init__(self, client, storage, stamp: str):
        self.client, self.storage, self.stamp = client, storage, stamp
        self.added = self.changed = 0

    @property
    def saved(self) -> int:
        return self.added + self.changed

    def keep(self, meeting: dict, content: bytes, record: dict) -> None:
        """Save an agenda unless it's the same as the meeting's latest."""
        docs = meeting.get("agendas", [])
        latest = docs[-1] if docs else None
        if wordfile.unchanged(latest, content, record.get("converted_from"), self.storage, "agendas"):
            latest.update(source_url=record["source_url"])
            return
        sha = hashlib.sha256(content).hexdigest()
        doc = save_document(self.storage, "agendas", f"{meeting['id']}-{sha[:8]}", content, self.stamp, sha, **record)
        if add_document(meeting, "agendas", "agenda", doc, self.stamp):
            self.changed += 1
        else:
            self.added += 1

    def agenda_file(self, meeting: dict, file: dict, errors: list) -> str:
        """The notice's agenda file, unless the latest saved is from the same address. Returns "saved" (or saved
        before), "unreadable" for a file of a kind that isn't read or one that's gone (HTTP 404, 410), or "failed"
        for a download that failed otherwise; either is reported in `errors`. A refusal is raised."""
        docs = meeting.get("agendas", [])
        if docs and docs[-1]["source_url"] == file["url"]:
            return "saved"
        try:
            content, converted = wordfile.as_pdf(self.client.get(file["url"]).content, file["url"])
        except Refused:
            raise
        except FetchError as e:
            errors.append(str(e))
            return "unreadable" if isinstance(e, wordfile.Unreadable) or e.status in (404, 410) else "failed"
        self.keep(meeting, content, {"title": file["title"] or file["file"], "source_url": file["url"],
                                     "original_filename": file["file"],
                                     **({"converted_from": converted} if converted else {})})
        return "saved"

    def agenda_text(self, meeting: dict, paragraphs: list[str], page_url: str) -> None:
        """The agenda typed into the notice, saved as a PDF of its paragraphs."""
        content = wordfile.text_pdf(paragraphs, "Publick (from the agenda on a city web page)")
        self.keep(meeting, content, {"title": "Agenda", "source_url": page_url, "original_filename": None,
                                     "converted_from": "html"})


def record(store: dict, notice: dict, info: dict, settings: dict, stamp: str) -> tuple[dict, bool]:
    """Record a notice's meeting, new or changed. Returns it, and whether it's new."""
    meeting = store.get(meeting_id(notice["nid"]))
    created = meeting is None
    if created:
        meeting = {
            "id": meeting_id(notice["nid"]), "source": drupal.SOURCE, "source_url": notice["url"],
            "source_name": settings["source_name"], "notice_id": notice["nid"], "first_seen": stamp,
            "slug": unique_slug(f"{notice['date']}-{slugify(info['body'])}", store),
            # As first read, so the first run's merge records no change.
            "date": notice["date"], "body": info["body"], "start_time": notice["start_time"],
            "end_time": notice["end_time"], "location": notice["location"], "status": info["status"],
        }
        store[meeting["id"]] = meeting
    merge(meeting, {"date": notice["date"], "body": info["body"], "status": info["status"],
                    "special": info["special"], "title": title_for(info["body"], info["special"]),
                    "posted_title": notice["title"], "documents_url": notice["url"],
                    "start_time": notice["start_time"], "end_time": notice["end_time"],
                    "location": notice["location"], "links": notice["links"],
                    "neighborhoods": notice["neighborhoods"], "listed": True}, stamp, track=True)
    meeting.update(notice_changed=notice["changed"], last_seen=stamp, checked_at=stamp)
    return meeting, created


def save_agenda(saver: Saver, meeting: dict, notice: dict, errors: list, last_try: bool) -> bool:
    """Save a notice's agenda: its file, else (or where the file is given up on, and no file was saved before) its
    typed agenda. Returns whether the file's download failed, for the notice to be read again."""
    if meeting["status"] == "cancelled":
        return False
    outcome = saver.agenda_file(meeting, notice["agenda_file"], errors) if notice["agenda_file"] else None
    latest = (meeting.get("agendas") or [None])[-1]
    from_file = latest is not None and latest.get("converted_from") != "html"
    given_up = outcome == "unreadable" or (outcome == "failed" and last_try)
    typed = drupal.agenda_text(notice)
    if typed and (outcome is None or (given_up and not from_file)):
        saver.agenda_text(meeting, typed, notice["url"])
    return outcome == "failed" and not last_try


def reading_order(notice: dict, today: str) -> tuple:
    """Agendas are saved newest meeting first, those more than AHEAD_DAYS ahead last."""
    later = notice["date"] > (date.fromisoformat(today) + timedelta(days=AHEAD_DAYS)).isoformat()
    return (not later, "" if later else notice["date"], notice["date"])


def mark_gone(client, store: dict, settings: dict, today: str, stamp: str) -> None:
    """Mark upcoming meetings whose notice the site no longer lists as no longer listed."""
    upcoming = sorted(m["notice_id"] for m in store.values()
                      if m.get("source") == drupal.SOURCE and m["date"] >= today and m.get("listed", True))
    for start in range(0, len(upcoming), drupal.PAGE_SIZE):
        nids = upcoming[start:start + drupal.PAGE_SIZE]
        doc = get_json(client, drupal.api_url(settings), drupal.by_id_params(settings, nids, full=False))
        data = doc.get("data") or []
        listed = {str(n.get("attributes", {}).get("drupal_internal__nid")) for n in data}
        for nid in nids:
            if nid not in listed:
                merge(store[meeting_id(nid)], {"listed": False}, stamp, track=True)


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings, tz = job.settings, now.tzinfo
    today, since = now.date().isoformat(), str(settings["since"])
    keep_from = max(since, (now.date() - timedelta(days=SKIPPED_DAYS)).isoformat())

    listed_at = previous.get("listed_at")
    after = datetime.fromisoformat(listed_at) - MARGIN if listed_at else None
    listed = list_changed(client, settings, since, after, tz)
    listed_ids = {n["nid"] for n in listed}

    # Notices left from earlier runs: those whose agenda wasn't saved yet, and those with no board, now taken in
    # if bodies or departments names it. Read again by their ids, unless this listing has them.
    to_read = {k: v for k, v in previous.get("to_read", {}).items() if k not in listed_ids}
    skipped = {k: v for k, v in previous.get("skipped", {}).items()
               if k not in listed_ids and v.get("date") and v["date"] >= keep_from}
    taken = [k for k, v in skipped.items()
             if not drupal.excluded(v["title"], settings) and drupal.board_for(v["title"], v["departments"], settings)]
    again = sorted(set(to_read) | set(taken))
    errors = []
    try:
        notices = listed + by_ids(client, settings, again, tz)
    except FetchError as e:
        errors.append(str(e))
        notices = listed
    found_ids = {n["nid"] for n in notices}
    for nid in again:
        if nid not in found_ids:   # unpublished or deleted: its meeting, if upcoming, is marked by mark_gone()
            to_read.pop(nid, None)
            skipped.pop(nid, None)

    recorded, created = [], 0
    for notice in notices:
        if not notice["date"] or notice["date"] < since:
            continue
        if drupal.excluded(notice["title"], settings):
            skipped.pop(notice["nid"], None)
            continue
        info = drupal.meeting_info(notice, settings)
        if info is None:
            skipped[notice["nid"]] = {"title": notice["title"], "departments": notice["departments"],
                                      "date": notice["date"]}
            continue
        skipped.pop(notice["nid"], None)
        meeting, new = record(store, notice, info, settings, stamp)
        created += new
        recorded.append((notice, meeting))

    saver, waiting = Saver(client, job.storage, stamp), Waiting()
    limit = settings.get("max_documents_per_run", 60)
    for notice, meeting in sorted(recorded, key=lambda x: reading_order(x[0], today), reverse=True):
        nid = notice["nid"]
        if meeting["status"] == "cancelled" or not (notice["agenda_file"] or drupal.agenda_text(notice)):
            to_read.pop(nid, None)   # nothing to save: a cancelled meeting, or no agenda posted yet
            continue
        if saver.saved >= limit:
            to_read.setdefault(nid, {"changed": notice["changed"]})
            waiting.add(notice["date"])
            continue
        tries = to_read.get(nid, {}).get("tries", 0)
        if save_agenda(saver, meeting, notice, errors, last_try=tries + 1 >= FILE_TRIES):
            to_read[nid] = {"changed": notice["changed"], "tries": tries + 1}
        else:
            to_read.pop(nid, None)

    try:
        mark_gone(client, store, settings, today, stamp)
    except FetchError as e:
        errors.append(str(e))

    return {
        "updated_at": stamp,
        # When this run listed the changed notices: the next run lists those changed since, less MARGIN.
        "listed_at": now.isoformat(timespec="seconds"),
        "notices_listed": len(listed),
        "notices_read_again": len(notices) - len(listed),
        "meetings_created": created,
        "documents_added": saver.added,
        "documents_changed": saver.changed,
        **waiting.status("meetings"),
        "requests": getattr(client, "request_count", None),
        # Notices with no board: add their titles, or words in them, to [drupal_meetings.bodies], or their
        # department to [drupal_meetings.departments], if they're a board's.
        **new_names("unrecognized", {drupal.name_of(v["title"]) for v in skipped.values()}, previous),
        "errors": errors,
        "to_read": to_read,
        "skipped": skipped,
    }


READER = Reader("drupal_meetings", "drupal", "The city website's meeting notices", delay=1.5,
                hidden=("to_read", "skipped"),
                unplaced=("new_unrecognized", "No listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
