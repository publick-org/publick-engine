"""Collect a city's meetings, and the agendas and minutes they link, from its Granicus video site's listing pages.

A city on Granicus keeps a listing page for each of its views, usually one a board (pipeline/granicus.py).
[granicus_meetings] names the site (`host`), the page this site links for its meetings (`page_url`), who posts
them (`source_name`), the first meeting day to collect (`since`), and its `views`: each a
[[granicus_meetings.views]] table with its `view_id`, its `body` (the board a name that names no other is of),
and its `bodies`, words in its names mapped to boards ("BOR Fiscal Committee" = "Board of Representatives Fiscal
Committee"), the longest named winning, among the town's boards ([meetings] boards) and their aliases too. A view
whose board posts its minutes elsewhere has `minutes = false`: its minutes links aren't saved, and its meetings'
pages don't send readers to the view for them. `exclude_pattern` leaves out rows by name.

Each run:
- reads each view's page, and records each clip and upcoming event from `since` to days_ahead (default 90)
  ahead: the clips of one board's meeting of a day ("Part 1" and "Part 2"; "Pre-" and "Post-Executive
  Session"), by their name without the sitting, status, revision or time, are one meeting (two sessions of a day whose
  names give different times are two), and
  an upcoming event becomes the meeting its clip is later recorded for. A meeting keeps the ids of the rows it was
  recorded from (row_ids), so a row renamed ("CANCELLED - ...") or filed under another board by a change to the
  config stays its meeting; a new one's id is made from its board, its day and that name. A row whose board isn't
  known is reported (unrecognized), not recorded. A view's page that can't be read, or that lists nothing, is the
  run's error, and its meetings are kept as they were; a browser check stops the run, and so does every view
  failing;
- marks a meeting after today of a view read whose row is gone as no longer listed (not today's: an event's
  row can leave the list as the meeting starts, before its recording is posted);
- saves each meeting's agenda and minutes, newest meeting first, up to max_documents_per_run (default 60) a run;
  the rest wait for the next run. A viewer link is asked without following its redirects: each Location is
  unwrapped from Google Docs' viewer and checked before it's asked, and the viewer is never asked: a link that leads to it without an address to read
  back fails as a document. The last target is saved if it's a PDF. An agenda or minutes Granicus publishes as a web
  page (granicus.html_document()) is saved as a PDF of its text (pipeline/htmlfile.py), converted_from "html";
  any other target (a city's page, a page with no text) is kept as the meeting's link, and listed in not_pdf. A
  link that leads to Granicus's empty template ("No Template provided.") is no document: the meeting doesn't keep
  it, and it's listed in no_document and asked again next run. A host that refuses or fails isn't asked again this run:
  it's listed in failed_hosts, and the meeting keeps the link. A document that failed is tried again a week on, and
  the run counts the links it held back (documents_held). One that wasn't a document this reader saves keeps the
  address it led to (target) and what the reader saved (reads, READS): kept by a reader that saved less, it's tried
  again at once (still_failing()).
  A cancelled meeting's documents aren't saved; once saved, a document isn't read again.

Requests are spaced request_delay (default 3) seconds apart per host. A browser check on the Granicus site,
reading a view or a document, is never worked around: the run stops, keeping what it read. Another host's is
that host's failure (failed_hosts).

Usage:
    python -m pipeline.fetch_granicus_meetings [--town stamford]
"""

from __future__ import annotations

import hashlib
import re
import sys
from urllib.parse import urljoin
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import granicus, htmlfile, meeting_reader
from pipeline.filelist import title_for
from pipeline.files import save_json
from pipeline.http import BrowserCheck, FetchError, note_failed_source
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import add_document, meetings_dir, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting
from pipeline.wrapped_links import unwrap

SOURCE = granicus.SOURCE
POSTED_ON = "the city's Granicus site"
# How long a document that failed waits before it's tried again.
RETRY_DAYS = 7
DOCUMENTS = (("agendas", "agenda", "agenda_url"), ("minutes", "minutes", "minutes_url"))
# The error kept for a document whose link led to something other than a PDF or a page this reader reads.
NOT_PDF = "not a PDF"
# What this reader saves a link's document as: a PDF, and a web page Granicus publishes (granicus.html_document()).
# A kind it learns to save is added here, so a NOT_PDF failure kept by a reader that didn't save it is tried again.
READS = ("pdf", "html")
# The most redirects a document's link is followed through, each read before it's asked for.
MAX_HOPS = 4


class DocumentFailed(FetchError):
    """A document whose link leads somewhere this reader never asks (Google Docs' viewer, when its address can't be
    read back), or round in redirects: the document fails, not its host."""


def row_id(row: dict) -> str:
    """A row's own id on the site, which its meeting keeps whatever the row is named: "clip:16467", "event:1127"."""
    return f"{row['kind']}:{row['id']}"


def meeting_id(key: tuple[str, str, str]) -> str:
    board, day, name = key
    return f"{SOURCE}-{day}-{hashlib.sha1(f'{board}|{name}'.encode()).hexdigest()[:10]}"


def read_views(client, settings: dict, boards: list, aliases: dict, since: str, until: str,
               errors: list) -> tuple[dict, set, Counter, list]:
    """The meetings the views list from since to until, as {key: {"view": the view, "rows": its rows}}; the views
    read; the base names of rows whose board isn't known; and the views that failed."""
    groups, read, unknown, failed, seen = {}, set(), Counter(), [], set()
    exclude = settings.get("exclude_pattern")
    for view in settings["views"]:
        url = granicus.view_url(settings["host"], view["view_id"])
        try:
            page = client.get(url).text
        except BrowserCheck:
            raise
        except FetchError as e:
            errors.append(f"view {view['view_id']}: {e}")
            failed.append(view["view_id"])
            note_failed_source("granicus_meetings", f"view {view['view_id']}", e)
            continue
        rows = granicus.parse_listing(page, url)
        if not rows:
            # A page that answers but lists nothing (a maintenance page, another template) isn't an empty view: its
            # meetings are kept, not taken off the list.
            error = FetchError(f"{url}: no recordings or events found on the page")
            errors.append(f"view {view['view_id']}: {error}")
            failed.append(view["view_id"])
            note_failed_source("granicus_meetings", f"view {view['view_id']}")
            continue
        read.add(view["view_id"])
        for row in rows:
            if not (since <= row["date"] <= until) or (exclude and re.search(exclude, row["name"], re.I)):
                continue
            # A clip in two views (a view of every meeting beside a board's) is read once, from the first.
            if row_id(row) in seen:
                continue
            seen.add(row_id(row))
            board = granicus.board_for(row["name"], view, boards, aliases)
            if board is None:
                unknown[granicus.base_name(row["name"])] += 1
                continue
            key = granicus.meeting_key(board, row)
            group = groups.setdefault(key, {"view": view, "rows": []})
            group["rows"].append(row)
    if failed and not read:
        raise FetchError(f"No view could be read: {'; '.join(errors)}")
    return split_sessions(groups), read, unknown, failed


def split_sessions(groups: dict) -> dict:
    """Groups whose rows' names give two or more times ("City Council on 2026-12-16 10:00 AM" and "... 5:30 PM")
    split into a meeting a time, each keyed with its time; a row whose name gives none joins the earliest. A name's
    time is otherwise not part of the key: an event named with its time is the meeting of a clip named without it,
    or of one whose time was moved."""
    found = {}
    for key, group in groups.items():
        times = sorted({t for r in group["rows"] if (t := granicus.time_of(r["name"]))})
        if len(times) < 2:
            found[key] = group
            continue
        for row in group["rows"]:
            at = granicus.time_of(row["name"]) or times[0]
            found.setdefault((*key[:2], f"{key[2]} {at}"), {"view": group["view"], "rows": []})["rows"].append(row)
    return found


def known_rows(store: dict) -> dict[str, str]:
    """Each row id the town's Granicus meetings were recorded from, with its meeting's id (the first recorded, where
    more than one has it)."""
    found = {}
    for m in sorted((m for m in store.values() if m.get("source") == SOURCE), key=lambda m: (m.get("first_seen", ""), m["id"])):
        for rid in m.get("row_ids", []):
            found.setdefault(rid, m["id"])
    return found


def assign(store: dict, groups: dict) -> dict:
    """Each group's meeting id, in two passes, so no group takes a meeting another's rows were recorded for: first
    the meeting its rows were recorded for before, whatever they're named or filed under now (a name marked
    cancelled, a board added to the config), the one most of them were; then, for the rest, the meeting its key
    names, if no group has it; else a new id."""
    known, chosen, taken = known_rows(store), {}, set()
    for key in sorted(groups):
        votes = Counter(known[row_id(r)] for r in groups[key]["rows"] if row_id(r) in known)
        pick = next((m for m, _ in votes.most_common() if m not in taken), None)
        if pick:
            chosen[key] = pick
            taken.add(pick)
    for key in sorted(groups):
        if key in chosen:
            continue
        new_id, n = meeting_id(key), 2
        while new_id in taken or (new_id in store and store[new_id].get("source") != SOURCE):
            new_id, n = f"{meeting_id(key)}-{n}", n + 1
        chosen[key] = new_id
        taken.add(new_id)
    return chosen


def record(store: dict, key: tuple, group: dict, settings: dict, stamp: str, chosen: str) -> tuple[dict, bool]:
    """Record a group's meeting under its chosen id (assign())."""
    board, day, _ = key
    view = group["view"]
    # Clips in the page's order are newest first: the sittings in order are oldest first, part 1 before part 2.
    rows = sorted(group["rows"], key=lambda r: (r["kind"] != "event", int(r["id"])))
    clips = [r for r in rows if r["kind"] == "clip"]
    first = clips[0] if clips else rows[0]
    status, special = granicus.status_of(first["name"], board)
    meeting = store.get(chosen)
    created = meeting is None
    if created:
        meeting = {"id": chosen, "source": SOURCE, "first_seen": stamp,
                   "slug": unique_slug(f"{day}-{slugify(board)}", store), "date": day, "body": board,
                   "start_time": None, "status": status}
        store[meeting["id"]] = meeting
    fields = {"date": day, "body": board, "status": status, "special": special, "title": title_for(board, special),
              "posted_title": first["name"], "source_url": granicus.view_url(settings["host"], view["view_id"]),
              "source_name": settings["source_name"], "view_id": view["view_id"], "listed": True,
              # Whether this site collects the board's minutes from the view (pipeline/absences.py).
              "minutes_collected": view.get("minutes", True),
              "row_ids": sorted(set(meeting.get("row_ids", [])) | {row_id(r) for r in rows})}
    event_time = next((r["start_time"] for r in rows if r["kind"] == "event" and r["start_time"]), None)
    if event_time:
        fields["start_time"] = event_time
    for _, _, link in DOCUMENTS:
        found = next((r[link] for r in rows if r[link]), None)
        if found:
            fields[link] = found
    if clips:
        fields["clip_ids"] = [r["id"] for r in clips]
        fields["video_url"] = next((r["video_url"] for r in clips if r["video_url"]), None)
    row_ids = fields.pop("row_ids")
    merge(meeting, fields, stamp, track=True)
    meeting["row_ids"] = row_ids
    meeting["last_seen"] = stamp
    return meeting, created


def still_failing(failure: dict, retry_after: str) -> bool:
    """Whether a document that failed waits before it's asked again: one tried since retry_after, but not one that
    wasn't a document a reader saving less than this one kept (NOT_PDF, its `reads` not READS, or none, from
    before readers kept it): what it led to may be one this reader saves, such as an agenda Granicus publishes as
    a web page, kept as not a PDF before the reader read them. It's asked again, and waits the week if it fails."""
    try:
        tried = date.fromisoformat(str(failure["tried"]))
    except (TypeError, KeyError, ValueError):
        # An entry that isn't one this reader kept (a status edited by hand): asked again.
        return False
    if tried.isoformat() <= retry_after:
        return False
    return not (failure.get("error") == NOT_PDF and failure.get("reads") != list(READS))


class Saver:
    """Saves meetings' documents, up to a run's limit, skipping hosts that failed this run and documents that
    failed less than RETRY_DAYS ago."""

    def __init__(self, client, storage, settings: dict, stamp: str, today: str, failed_documents: dict):
        self.client, self.storage, self.settings, self.stamp = client, storage, settings, stamp
        self.limit = settings.get("max_documents_per_run", 60)
        self.today = today
        self.retry_after = (date.fromisoformat(today) - timedelta(days=RETRY_DAYS)).isoformat()
        self.failed_documents = {k: v for k, v in failed_documents.items() if still_failing(v, self.retry_after)}
        self.failed_hosts: dict[str, str] = {}
        self.not_pdf: list[str] = []
        # Viewer links that lead to Granicus's empty template (granicus.empty_template()).
        self.no_document: list[str] = []
        # Links not asked this run, their document having failed on an earlier run less than RETRY_DAYS ago.
        self.earlier = set(self.failed_documents)
        self.held: set[str] = set()
        self.added = 0
        self.waiting = Waiting()
        # The address last asked for, whose host a failure is.
        self.asking = ""

    def wants(self, meeting: dict, field: str, link: str) -> bool:
        # A view whose board posts its minutes elsewhere (minutes = false): its minutes links aren't saved.
        if field == "minutes" and meeting.get("minutes_collected") is False:
            return False
        return bool(meeting.get(link)) and not meeting.get(field) and meeting.get("status") != "cancelled"

    def save(self, meeting: dict, field: str, kind: str, link: str, errors: list) -> None:
        viewer = meeting[link]
        if viewer in self.failed_documents:
            if viewer in self.earlier:
                self.held.add(viewer)
            return
        if granicus.host_of(viewer) in self.failed_hosts:
            return
        if self.added >= self.limit:
            self.waiting.add(meeting["date"])
            return
        self.asking = viewer
        try:
            response, target = self.fetch(viewer)
            if response is None:
                return
        except DocumentFailed as e:
            self.failed_documents[viewer] = {"tried": self.today, "error": str(e)[:300]}
            errors.append(str(e))
            return
        except BrowserCheck as e:
            host = granicus.host_of(self.asking)
            # On the Granicus site itself, the run stops, as it does reading a view; another host's is that host's.
            if host == self.settings["host"]:
                raise
            self.fail_host(host, e, errors)
            return
        except FetchError as e:
            # The host of the request that failed, not of the link: a redirect's target refuses, not Granicus.
            host = granicus.host_of(self.asking)
            if e.status in (401, 403, 429) or not e.status:
                self.fail_host(host, e, errors)
            else:
                self.failed_documents[viewer] = {"tried": self.today, "error": str(e)[:300]}
                errors.append(str(e))
            return
        if granicus.empty_template(target):
            # No document behind the link (yet): the meeting has none, rather than a link to Granicus's page that
            # says so. The link comes back with the listing each run, and is asked again.
            meeting.pop(link, None)
            self.no_document.append(viewer)
            return
        content, converted = response.content, {}
        if not content.startswith(b"%PDF"):
            # An agenda Granicus publishes as a web page is saved as a PDF of its text (pipeline/htmlfile.py).
            page = (htmlfile.page_pdf(content, response.headers.get("Content-Type", ""))
                    if granicus.html_document(target) else None)
            if page is None:
                self.not_pdf.append(target)
                self.failed_documents[viewer] = {"tried": self.today, "error": NOT_PDF, "target": target,
                                                 "reads": list(READS)}
                return
            content, converted = page, {"converted_from": "html"}
        sha = hashlib.sha256(content).hexdigest()
        doc_id = f"{SOURCE}-{meeting['date']}-{sha[:12]}"
        doc = save_document(self.storage, field, doc_id, content, self.stamp, sha,
                            title=f"{meeting['body']} {kind}", source_url=target, viewer_url=viewer,
                            posted_by=self.settings["source_name"], posted_on=POSTED_ON, **converted)
        add_document(meeting, field, kind, doc, self.stamp)
        self.added += 1

    @staticmethod
    def allowed(url: str) -> str:
        """The address a link leads to, unwrapped from Google Docs' viewer; one that can't be read back is never
        asked."""
        url = unwrap(url)
        if granicus.never_asked(url):
            raise DocumentFailed(f"{url}: Google Docs' viewer, whose document's address couldn't be read back; not asked")
        return url

    def fetch(self, viewer: str):
        """A viewer link's document, as (the response, its address): each redirect answered, not followed, and its
        Location unwrapped and checked before it's asked, up to MAX_HOPS; (None, address) where it leads to a host
        that failed this run."""
        target = self.allowed(viewer)
        for _ in range(MAX_HOPS + 1):
            if granicus.host_of(target) in self.failed_hosts:
                return None, target
            self.asking = target
            # A file in Granicus's attachments store by its path on S3's host (granicus.asked_as()); the record
            # keeps the address the link gave.
            asked = granicus.asked_as(target)
            response = self.client.get(asked, follow=False)
            if not 300 <= getattr(response, "status_code", 200) < 400:
                return response, target
            following = response.headers.get("Location")
            if not following:
                raise DocumentFailed(f"{target}: a redirect with no Location")
            # A Location is the answer to the address asked for.
            target = self.allowed(urljoin(asked, following))
        raise DocumentFailed(f"{viewer}: more than {MAX_HOPS} redirects")

    def fail_host(self, host: str, error: FetchError, errors: list) -> None:
        if host not in self.failed_hosts:
            self.failed_hosts[host] = str(error)[:300]
            errors.append(f"{host}: {error}; its documents are kept as links")


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings = job.settings
    since = str(settings["since"])
    today = now.date().isoformat()
    until = (now.date() + timedelta(days=settings.get("days_ahead", 90))).isoformat()
    meetings_table = job.config.get("meetings", {})
    errors: list[str] = []
    groups, views_read, unknown, failed_views = read_views(
        client, settings, meetings_table.get("boards", []), meetings_table.get("aliases", {}), since, until, errors)

    listed, created, chosen = set(), 0, assign(store, groups)
    for key, group in sorted(groups.items()):
        meeting, new = record(store, key, group, settings, stamp, chosen[key])
        created += new
        listed.add(meeting["id"])
    for meeting in store.values():
        if (meeting.get("source") == SOURCE and meeting.get("view_id") in views_read and meeting["id"] not in listed
                and today < meeting["date"] <= until and meeting.get("listed", True)):
            # Not today's: an event's row can leave the list as its meeting starts, hours before its recording's comes.
            merge(meeting, {"listed": False}, stamp, track=True)

    saver = Saver(client, job.storage, settings, stamp, today, previous.get("failed_documents", {}))

    def status() -> dict:
        return {
            "updated_at": stamp,
            "views_read": sorted(views_read),
            "views_failed": failed_views,
            "meetings_listed": len(listed),
            "meetings_created": created,
            "documents_added": saver.added,
            **saver.waiting.status("documents"),
            "failed_hosts": saver.failed_hosts,
            "not_pdf": saver.not_pdf,
            "no_document": saver.no_document,
            "documents_held": len(saver.held),
            "requests": getattr(client, "request_count", None),
            **new_names("unrecognized", unknown, previous),
            "errors": errors,
            # Each document that failed, by its viewer link, with when: not asked for again until RETRY_DAYS on.
            "failed_documents": saver.failed_documents,
        }

    try:
        for meeting in sorted((m for m in store.values() if m.get("source") == SOURCE and m["id"] in listed),
                              key=lambda m: (m["date"], m["id"]), reverse=True):
            for field, kind, link in DOCUMENTS:
                if saver.wants(meeting, field, link):
                    saver.save(meeting, field, kind, link, errors)
    except BrowserCheck:
        # The Granicus site checked the browser: what was read is kept, and the step fails.
        job.save_store()
        save_json(meetings_dir(job.data_dir) / READER.status_file, status())
        raise
    return status()


READER = Reader("granicus_meetings", None, "The city's Granicus site", delay=3.0, timeout=90.0,
                hidden=("failed_documents",), unplaced=("new_unrecognized", "No listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
