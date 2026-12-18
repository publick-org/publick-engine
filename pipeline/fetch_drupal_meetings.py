"""Collect a city's meetings and agendas from the meeting notices on its Drupal website.

A Drupal site serves its notices through JSON:API, each with its meeting's date, board, files and agenda
(see pipeline/drupal.py). Meetings are recorded alongside the town's under data/meetings/, as posted by
[drupal_meetings] source_name: the boards are named in its bodies and departments.

Each run reads only what changed. It lists the notices of meetings from `since` on, the least recently changed
first, with everything each refers to in the same answer, from the latest change the previous run saw, less two
days (MARGIN): one or two requests on most days, at about a hundred notices a month. A city adds an agenda,
revises it, or cancels a meeting by editing its notice, so a changed notice is all there is to read again; one
listed again in the margin that hasn't changed since it was read is passed over. The first run lists every
notice from `since` on: on boston.gov, about 1,200 in a year, 24 requests. A run lists at most LISTING_PAGES
pages; a longer listing (years of notices, or a site's bulk edit) goes on where it stopped on the next run
(cursor and listing_complete in meetings/drupal_status.json). A city posts some boards' agendas only two or three
days ahead, so the run is meant to be made several times a day.

Every listed notice whose board is known is recorded as a meeting, with its date, time, place, status, links and
neighborhoods. Notices whose title has no board, and none of whose departments is mapped to one, aren't recorded:
they're kept in the status file (skipped) until their meeting is a year past, and recorded once bodies or
departments takes them in, and the names they share are reported (unrecognized). exclude_pattern leaves notices
out for good. A notice that can't be read (a field of an unexpected shape) is reported, and the rest are read.

Then each recorded notice's agenda is saved (pipeline/drupal.py agenda_file, agenda_text): newest meeting first,
those more than a week ahead last, until the run has saved, or tried, max_documents_per_run (default 60)
documents. Those left over are kept in the status file (to_read), and as many as a run may save are read again by
their ids on the next run, the nearest meetings' first, 50 to a request. A notice missing from an answered request
is taken to be gone; a request that fails leaves its notices waiting. A cancelled meeting's agenda isn't saved. A
file that can't be read (a kind that isn't read, or gone: HTTP 404, 410) is reported, and the notice's typed
agenda is taken in its place where it has one; a download that fails otherwise is tried again on the next
FILE_TRIES - 1 runs, its count starting again if the notice changes.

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

from pipeline import drupal, meeting_reader, revize, wordfile
from pipeline.filelist import title_for
from pipeline.http import FetchError, Refused
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import add_document, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting

# The most pages of notices one run lists (PAGE_SIZE each): a listing longer than that (a first run of years of
# notices, or a site's bulk edit) is read over several runs, each going on from where the last stopped.
LISTING_PAGES = 100
# How far before the latest change the last run saw a listing goes back: a notice changed while that run listed, or
# served from a cache a little stale, is listed again.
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


def list_changed(client, settings: dict, since: str, changed_from: int | None, tz: ZoneInfo,
                 errors: list) -> tuple[list[dict], bool]:
    """The notices of meetings from `since` on changed at or after `changed_from` (all of them, on a first run), the
    least recently changed first, up to LISTING_PAGES pages; and whether that's all of them."""
    url, params = drupal.api_url(settings), drupal.listing_params(settings, since, changed_from)
    found = []
    for _ in range(LISTING_PAGES):
        doc = get_json(client, url, params)
        found += drupal.parse_listing(doc, settings, tz, errors)
        url, params = drupal.next_page(doc), None
        if not url:
            return found, True
    return found, False


def by_ids(client, settings: dict, nids: list[str], tz: ZoneInfo, errors: list) -> tuple[list[dict], set[str]]:
    """The notices of these node ids the site still lists, with what each refers to; and the ids asked for in
    requests that were answered, so that a notice missing from an answer, and only then, is taken to be gone. A
    request that fails is reported in `errors`, and the rest are still made."""
    found, answered = [], set()
    for start in range(0, len(nids), drupal.PAGE_SIZE):
        batch = nids[start:start + drupal.PAGE_SIZE]
        try:
            doc = get_json(client, drupal.api_url(settings), drupal.by_id_params(settings, batch))
        except Refused:
            raise
        except FetchError as e:
            errors.append(str(e))
            continue
        found += drupal.parse_listing(doc, settings, tz, errors)
        answered.update(batch)
    return found, answered


class Saver:
    """Saves a meeting's agendas, counting what it saved."""

    def __init__(self, client, storage, stamp: str, tries: revize.Tries | None = None):
        self.client, self.storage, self.stamp = client, storage, stamp
        # The files that failed, by address (revize.Tries), kept in the status's failed_files.
        self.tries = tries or revize.Tries({}, stamp[:10])
        # Documents saved, and downloads tried and typed agendas made, saved or not: a run stops at
        # max_documents_per_run of either, so a host that times out on every file doesn't hold the run for hours.
        self.added = self.changed = self.tried = 0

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

    def agenda_file(self, meeting: dict, file: dict, errors: list, last_try: bool = False) -> str:
        """The notice's agenda file, unless the latest saved is from the same address. Returns "saved" (or saved
        before), "unreadable" for a file of a kind that isn't read or one that's gone (HTTP 404, 410), or "failed"
        for a download that failed otherwise; either is reported in `errors`, and kept in `tries` (on the `last_try`,
        or for one that isn't read or is gone, as given up). A refusal is raised."""
        docs = meeting.get("agendas", [])
        if docs and docs[-1]["source_url"] == file["url"]:
            return "saved"
        self.tried += 1
        try:
            content, converted = wordfile.as_pdf(self.client.get(file["url"]).content, file["url"])
        except Refused:
            raise
        except FetchError as e:
            errors.append(str(e))
            unreadable = isinstance(e, wordfile.Unreadable) or e.status in (404, 410)
            self.tries.failed(file["url"], e, final=unreadable or last_try)
            return "unreadable" if unreadable else "failed"
        self.tries.worked(file["url"])
        self.keep(meeting, content, {"title": file["title"] or file["file"], "source_url": file["url"],
                                     "original_filename": file["file"],
                                     **({"converted_from": converted} if converted else {})})
        return "saved"

    def agenda_text(self, meeting: dict, paragraphs: list[str], page_url: str) -> None:
        """The agenda typed into the notice, saved as a PDF of its paragraphs."""
        self.tried += 1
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
    outcome = saver.agenda_file(meeting, notice["agenda_file"], errors, last_try) if notice["agenda_file"] else None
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


def has_agenda(notice: dict, meeting: dict) -> bool:
    """Whether a notice has an agenda to save: a file, or topics typed in, and its meeting isn't cancelled."""
    return meeting["status"] != "cancelled" and bool(notice["agenda_file"] or drupal.agenda_text(notice))


def recorded_notices(store: dict, keep_from: str) -> list[dict]:
    """The meetings recorded from notices, from keep_from on."""
    return [m for m in store.values() if m.get("source") == drupal.SOURCE and m.get("notice_id")
            and (m.get("date") or "") >= keep_from and m.get("posted_title")]


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings, tz = job.settings, now.tzinfo
    today, since = now.date().isoformat(), str(settings["since"])
    keep_from = max(since, (now.date() - timedelta(days=SKIPPED_DAYS)).isoformat())
    limit = settings.get("max_documents_per_run", 60)
    errors = []

    # What changed since the latest change the last run saw, less MARGIN; or, where the last run's listing was cut
    # short, from the last notice it read; or, on a first run, every notice from `since` on.
    cursor = previous.get("cursor")
    if isinstance(cursor, int) and not isinstance(cursor, bool):
        changed_from = cursor if previous.get("listing_complete") is False else cursor - int(MARGIN.total_seconds())
    else:
        changed_from = None
    listed, complete = list_changed(client, settings, since, changed_from, tz, errors)
    newest = max((drupal.changed_at(n) for n in listed), default=None)
    if not complete and newest is not None and newest == changed_from:
        errors.append(f"{drupal.api_url(settings)}: more than {LISTING_PAGES} pages of notices changed in the same "
                      "second; the listing can't go past them")

    # Notices left from earlier runs: those whose agenda is still to save, the nearest meetings' first, as many as a
    # run may save; and those with no board that bodies or departments now names. Read again by their ids, unless
    # this listing has them.
    to_read = {k: v for k, v in previous.get("to_read", {}).items() if isinstance(v, dict)}
    skipped = {k: v for k, v in previous.get("skipped", {}).items()
               if isinstance(v, dict) and v.get("date") and v["date"] >= keep_from}
    listed_ids = {n["nid"] for n in listed}
    waiting = sorted((k for k in to_read if k not in listed_ids),
                     key=lambda k: reading_order({"date": to_read[k].get("date") or ""}, today), reverse=True)
    taken = [k for k, v in skipped.items() if k not in listed_ids and not drupal.excluded(v["title"], settings)
             and drupal.board_for(v["title"], v.get("departments", []), settings)]
    # And meetings recorded whose title the config now gives another board: a committee added to bodies that a
    # joint hearing named.
    renamed = [m["notice_id"] for m in recorded_notices(store, keep_from) if m["notice_id"] not in listed_ids
               and drupal.board_for(m["posted_title"], [], settings) not in (None, m.get("body"))]
    again = sorted(set(waiting[:limit]) | set(taken) | set(renamed))
    found, answered = by_ids(client, settings, again, tz, errors)
    for nid in answered - {n["nid"] for n in found}:
        # Unpublished or deleted: its meeting, if upcoming, is marked by mark_gone().
        to_read.pop(nid, None)
        skipped.pop(nid, None)

    recorded, created, unchanged = [], 0, 0
    for notice in listed + found:
        nid = notice["nid"]
        if not notice["date"] or notice["date"] < since or drupal.excluded(notice["title"], settings):
            to_read.pop(nid, None)
            skipped.pop(nid, None)
            continue
        info = drupal.meeting_info(notice, settings)
        if info is None:
            to_read.pop(nid, None)
            skipped[nid] = {"title": notice["title"], "departments": notice["departments"], "date": notice["date"]}
            continue
        skipped.pop(nid, None)
        meeting = store.get(meeting_id(nid))
        pending = to_read.get(nid)
        if pending and pending.get("changed") != notice["changed"]:
            pending.pop("tries", None)   # changed since: its files are tried afresh
        if (meeting is not None and meeting.get("notice_changed") == notice["changed"] and pending is None
                and meeting.get("listed", True) and meeting.get("body") == info["body"]):
            unchanged += 1   # listed again in the margin, and done with when it was last read
            continue
        meeting, new = record(store, notice, info, settings, stamp)
        created += new
        recorded.append((notice, meeting))

    tries = revize.Tries(previous.get("failed_files"), today)
    errors += tries.notes
    saver, left = Saver(client, job.storage, stamp, tries), Waiting()
    for notice, meeting in sorted(recorded, key=lambda x: reading_order(x[0], today), reverse=True):
        nid = notice["nid"]
        if not has_agenda(notice, meeting):
            to_read.pop(nid, None)   # nothing to save: a cancelled meeting, or no agenda posted yet
            continue
        done = to_read.get(nid, {}).get("tries", 0)
        if saver.saved >= limit or saver.tried >= limit:
            to_read[nid] = {"changed": notice["changed"], "date": notice["date"], "tries": done}
            continue
        if save_agenda(saver, meeting, notice, errors, last_try=done + 1 >= FILE_TRIES):
            to_read[nid] = {"changed": notice["changed"], "date": notice["date"], "tries": done + 1}
        else:
            to_read.pop(nid, None)
    for entry in to_read.values():
        left.add(entry.get("date") or today)

    try:
        mark_gone(client, store, settings, today, stamp)
    except Refused:
        raise
    except FetchError as e:
        errors.append(str(e))

    return {
        "updated_at": stamp,
        # The latest change this run's listing saw (a Unix time): the next run lists from there, less MARGIN; or,
        # where this listing was cut short (listing_complete false), from there exactly, going on with it.
        "cursor": newest if newest is not None else cursor,
        "listing_complete": complete,
        "notices_listed": len(listed),
        "notices_unchanged": unchanged,
        "notices_read_again": len(found),
        "meetings_created": created,
        "documents_added": saver.added,
        "documents_changed": saver.changed,
        **left.status("meetings"),
        "requests": getattr(client, "request_count", None),
        # Notices with no board: add their titles, or words in them, to [drupal_meetings.bodies], or their
        # department to [drupal_meetings.departments], if they're a board's.
        **new_names("unrecognized", {drupal.name_of(v["title"]) for v in skipped.values()}, previous),
        # Titles that say they're joint but name fewer than two boards of bodies: a committee to add to
        # [drupal_meetings.bodies], if the town follows it.
        **new_names("joint_unnamed", {drupal.name_of(m["posted_title"]) for m in recorded_notices(store, keep_from)
                                      if drupal.joint_unnamed(m["posted_title"], settings)}, previous),
        "errors": errors,
        # Each agenda file that failed, with its tries (revize.Tries): the run record reports those given up.
        "failed_files": tries.kept(),
        "to_read": to_read,
        "skipped": skipped,
    }


READER = Reader("drupal_meetings", "drupal", "The city website's meeting notices", delay=1.5,
                hidden=("to_read", "skipped", "failed_files"),
                unplaced=("new_unrecognized", "No listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
