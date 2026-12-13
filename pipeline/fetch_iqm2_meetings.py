"""Collect a city's meetings, and their agendas and minutes, from its Granicus IQM2 meeting portal.

A city on IQM2 lists every board's meetings on one calendar (pipeline/iqm2.py). [iqm2_meetings] names the
portal (`host`, "providenceri.iqm2.com"), the page this site links for its meetings (`page_url`), who posts them
(`source_name`) and the first meeting day to collect (`since`). Every body the calendar lists is read: `bodies`
maps the portal's name of a body (its board, or the board's committee a row's Type names) to the site's board
name, a committee of a mapped board taking the board's site name ("Providence School Board" = "School Board"
names its "Finance Committee" "School Board Finance Committee"), and any other keeps the portal's name.
`exclude` leaves bodies out by the portal's name. `minutes = false` leaves the minutes out, for a city that posts
them elsewhere.

Each run:
- reads the calendar in requests of at most `max_days_per_request` (default 92) days, newest first: the recent
  window, from `recheck_days` (default 120) ago to `days_ahead` (default 60) ahead, then, until it has been read
  once, the rest back to `since`, at most `max_history_requests` (default 6) a run. A page that isn't the whole
  list asked for (another page, another range, another number of rows than it says it shows:
  iqm2.listing_problem()) is a failed request. One in the recent window stops the run, keeping the meetings as
  they were: a part of it missing would read as its meetings withdrawn. One in the history stops reading history
  there; the next run goes on from it (history_from, the oldest day read). A row that can't be read is the run's
  error, and its meeting, if recorded, is left as it was;
- records each meeting by its id on the portal ("iqm2-16138"), with its board, day, time, place, status
  (cancelled, postponed or rescheduled, as the row says) and the links to its agenda, its minutes and its video
  (the portal's player);
- marks a meeting after today, within the recent window, that's no longer listed as no longer listed (not
  today's: the portal keeps a meeting listed as it's held), and one listed again as listed. The meetings of a
  body the config leaves out are taken out of the store (by the portal's names each meeting keeps), not marked
  withdrawn: the city didn't withdraw them;
- saves agendas and minutes, newest meeting first, of every listed meeting from `since` that has a link not yet
  saved, read this run or before (a first run's backlog goes on run after run), up to max_documents_per_run
  (default 30) requests a run, saved or not; the rest wait for the next. A document whose link changes (posted
  again, under a new id) is saved again as the meeting's newest, unless it's the same file. One that's missing
  (404, 410) or isn't a PDF is tried again a week on, then after twice as long each time it fails again, up to
  MAX_RETRY_DAYS; the others go on. Any other failure (a refusal, a rate limit, a server error, a timeout, a lost
  connection) is the portal's: it ends the run's downloads, keeping the links, and the next run tries again. A
  cancelled meeting's documents aren't saved. Links a row gives besides the agenda and the minutes (and their
  packets and video) are listed in the status (other_links), not read.
  A document is asked for once more where it fails, not three times. The meetings and the run's status are saved
  every SAVE_EVERY documents, so a run stopped for time keeps what it read and what failed.
- stops reading history and documents once it has run `max_run_minutes` (default 25), keeping what it read: the
  rest waits for the next run. A listing pass of the document archive (pipeline/archive_listing.py) reads
  everything, and fails its step where the history couldn't be read back to `since`, so the pass tries again.

Requests are spaced request_delay (default 3) seconds apart, or the portal's Crawl-delay where its robots.txt
asks for longer (IQM2's asks for 60 seconds): a day's run is two calendar requests and the day's new documents,
`max_run_minutes` at most. The reader's vendor is "iqm2", so a network can limit how many towns read IQM2 at
once (pipeline/http.py vendor_gate). A browser check is never worked around: the run stops, keeping what it read.

Usage:
    python -m pipeline.fetch_iqm2_meetings [--town providence]
"""

from __future__ import annotations

import hashlib
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import iqm2, meeting_reader
from pipeline.filelist import title_for
from pipeline.files import save_json
from pipeline.http import BrowserCheck, FetchError, listing
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import add_document, meetings_dir, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting

SOURCE = iqm2.SOURCE
POSTED_ON = "the city's IQM2 portal"
# How long a document that's missing or isn't a PDF waits before it's tried again: a week, then twice as long
# each time it fails again, up to MAX_RETRY_DAYS.
RETRY_DAYS = 7
MAX_RETRY_DAYS = 112
# The meetings are saved after this many documents, so a run stopped for time keeps them.
SAVE_EVERY = 10
DOCUMENTS = (("agendas", "agenda", "agenda_url"), ("minutes", "minutes", "minutes_url"))
# A document is asked for once more, not the client's usual three times: at a minute between requests, a host that
# times out would take a run's whole time.
DOCUMENT_RETRIES = 1
# The clock a run's time is kept by (a test's to set).
clock = time.monotonic


def ranges(start: date, end: date, days: int) -> list[tuple[date, date]]:
    """start to end, both included, in spans of at most `days` days, newest first."""
    found = []
    while start <= end:
        first = max(start, end - timedelta(days=days - 1))
        found.append((first, end))
        end = first - timedelta(days=1)
    return found


def read_span(client, host: str, first: date, last: date, unread: list) -> list[dict]:
    """The meetings the calendar lists from first to last; a page that isn't the whole list asked for raises. The
    ids of rows that can't be read are added to `unread`."""
    url = iqm2.calendar_url(host, first, last)
    page = client.get(url).text
    problem = iqm2.listing_problem(page, first, last, iqm2.row_count(page))
    if problem:
        raise FetchError(f"{url}: {problem}")
    unread.extend(iqm2.unread_ids(page, host))
    return iqm2.parse_calendar(page, host)


def read_calendar(client, settings: dict, window: tuple[date, date], since: date, history_from: date | None,
                  errors: list, unread: list, out_of_time) -> tuple[list[dict], date]:
    """The rows of the recent window (a failure raises), then of the history not yet read back to since, at most
    max_history_requests (default 6) a run (a failure, or the run's time running out, stops there), and the oldest
    day read without a gap since the window."""
    host, days = settings["host"], settings.get("max_days_per_request", 92)
    most = None if listing() else settings.get("max_history_requests", 6)
    rows, seen = [], set()

    def add(found):
        for row in found:
            if row["id"] not in seen:
                seen.add(row["id"])
                rows.append(row)

    for first, last in ranges(*window, days):
        add(read_span(client, host, first, last, unread))
    # Read before, without a gap from the window: the history from history_from on.
    oldest = min(window[0], history_from) if history_from else window[0]
    if oldest <= since:
        return rows, oldest
    asked = 0
    for first, last in ranges(since, oldest - timedelta(days=1), days):
        if (most is not None and asked >= most) or out_of_time():
            errors.append(f"history before {oldest} is read by the next runs")
            break
        asked += 1
        before = len(unread)
        try:
            add(read_span(client, host, first, last, unread))
        except BrowserCheck:
            raise
        except FetchError as e:
            errors.append(f"history before {last + timedelta(days=1)}: {e}; the next run reads it")
            break
        if len(unread) > before:
            # A row that can't be read: the history stops here, and the next run asks for the span again, so its
            # meeting isn't passed by.
            errors.append(f"history from {first} to {last} has rows that can't be read; the next run asks for it again")
            break
        oldest = first
    return rows, oldest


def posted_title(row: dict) -> str:
    """The row as the portal names it, with its status: what a change of status shows in the meeting's history."""
    name, kind = iqm2.portal_name(row), row["type"]
    title = name if not kind or name.endswith(kind) else f"{name} - {kind}"
    return title if row["status"] == "scheduled" else f"{title} ({row['status'].capitalize()})"


def record(store: dict, row: dict, board: str, settings: dict, stamp: str) -> tuple[dict, bool]:
    meeting_id = f"{SOURCE}-{row['id']}"
    meeting = store.get(meeting_id)
    created = meeting is None
    if created:
        meeting = {"id": meeting_id, "source": SOURCE, "first_seen": stamp,
                   "slug": unique_slug(f"{row['date']}-{slugify(board)}", store), "date": row["date"], "body": board,
                   "start_time": row["start_time"], "end_time": None, "location": row["location"],
                   "status": row["status"]}
        store[meeting_id] = meeting
    special = iqm2.special(row) and "special" not in board.lower()
    fields = {"date": row["date"], "body": board, "start_time": row["start_time"], "location": row["location"],
              "status": row["status"], "special": special, "title": title_for(board, special),
              "posted_title": posted_title(row), "source_url": iqm2.meeting_url(settings["host"], row["id"]),
              "source_name": settings["source_name"], "listed": True,
              "minutes_collected": settings.get("minutes", True),
              # The portal's own names, so a body the config leaves out later is known by them.
              "portal_board": row["board"], "portal_type": row["type"]}
    for _, _, link in DOCUMENTS:
        if row[link]:
            fields[link] = row[link]
    if row["video_url"]:
        fields["video_url"] = row["video_url"]
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp
    return meeting, created


def retry_days(tries: int) -> int:
    """How long a document that failed `tries` times waits: RETRY_DAYS, doubling each time, at most MAX_RETRY_DAYS."""
    return min(MAX_RETRY_DAYS, RETRY_DAYS * 2 ** max(0, tries - 1))


class Saver:
    """Saves meetings' documents, up to a run's limit of requests, until the portal refuses or fails (the rest wait
    for the next run); a document that's missing or isn't a PDF waits (retry_days())."""

    def __init__(self, client, storage, settings: dict, stamp: str, today: str, failed_documents: dict,
                 out_of_time=lambda: False):
        self.client, self.storage, self.settings, self.stamp = client, storage, settings, stamp
        self.out_of_time = out_of_time
        self.limit = settings.get("max_documents_per_run", 30)
        self.today = date.fromisoformat(today)
        self.failed_documents = dict(failed_documents)
        self.stopped: str | None = None
        self.not_pdf: list[str] = []
        self.added = self.asked = 0
        self.waiting = Waiting()

    def wants(self, meeting: dict, field: str, link: str) -> bool:
        """Whether the meeting's document is to be saved: linked, not saved from that link already (a document posted
        again has a new link), not a cancelled meeting's, and minutes only where the table collects them."""
        url = meeting.get(link)
        if not url or meeting.get("status") == "cancelled":
            return False
        if field == "minutes" and meeting.get("minutes_collected") is False:
            return False
        saved = meeting.get(field) or []
        return not saved or saved[-1].get("source_url") != url

    def resting(self, url: str) -> bool:
        """Whether a document that failed before is still waiting to be tried again."""
        failed = self.failed_documents.get(url)
        if not failed:
            return False
        tried = date.fromisoformat(str(failed.get("tried", "1970-01-01"))[:10])
        return self.today < tried + timedelta(days=retry_days(failed.get("tries", 1)))

    def fail(self, url: str, error: str, errors: list) -> None:
        tries = self.failed_documents.get(url, {}).get("tries", 0) + 1
        self.failed_documents[url] = {"tried": self.today.isoformat(), "tries": tries, "error": error[:300]}
        errors.append(f"{error} (tried {tries} time{'s' if tries > 1 else ''}; next in {retry_days(tries)} days)")

    def save(self, meeting: dict, field: str, kind: str, link: str, errors: list) -> None:
        url = meeting[link]
        if self.resting(url):
            return
        if self.stopped or self.asked >= self.limit or self.out_of_time():
            self.waiting.add(meeting["date"])
            return
        self.asked += 1
        try:
            response = self.client.get(url, retries=DOCUMENT_RETRIES)
        except BrowserCheck:
            raise
        except FetchError as e:
            if e.status in (404, 410):
                # Not there: this document waits, the others go on.
                self.fail(url, str(e), errors)
            else:
                # A refusal, a rate limit, a server error, a timeout or a lost connection: the portal's, not the
                # document's. The run's downloads end, keeping the links, and the next run tries again.
                self.stopped = f"{str(e)[:300]}; the rest wait for the next run"
                errors.append(self.stopped)
                self.waiting.add(meeting["date"])
            return
        content = response.content
        if not content.startswith(b"%PDF"):
            self.not_pdf.append(url)
            self.fail(url, f"{url}: not a PDF", errors)
            return
        self.failed_documents.pop(url, None)
        sha = hashlib.sha256(content).hexdigest()
        saved = meeting.get(field) or []
        if saved and saved[-1].get("sha256") == sha:
            # The same file under a new link: the link is noted, not a new version.
            saved[-1]["source_url"] = url
            return
        doc_id = f"{SOURCE}-{meeting['date']}-{sha[:12]}"
        doc = save_document(self.storage, field, doc_id, content, self.stamp, sha, title=f"{meeting['body']} {kind}",
                            source_url=url, posted_by=self.settings["source_name"], posted_on=POSTED_ON)
        add_document(meeting, field, kind, doc, self.stamp)
        self.added += 1


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings = job.settings
    since = date.fromisoformat(str(settings["since"])[:10])
    today = now.date()
    until = today + timedelta(days=settings.get("days_ahead", 60))
    window = (max(since, today - timedelta(days=settings.get("recheck_days", 120))), until)
    history = previous.get("history_from")
    # The run's time: max_run_minutes (default 25) from its start, so a slow day ends with what it read saved, not
    # stopped by its step's time limit. A listing pass (pipeline/archive_listing.py) has its own.
    deadline = clock() + 60 * settings.get("max_run_minutes", 25)

    def out_of_time() -> bool:
        return not listing() and clock() >= deadline

    errors: list[str] = []
    unread: list[str] = []
    rows, oldest = read_calendar(client, settings, window, since, date.fromisoformat(history) if history else None,
                                 errors, unread, out_of_time)
    if unread:
        errors.append(f"{len(unread)} of the calendar's rows couldn't be read: "
                      + ", ".join(iqm2.meeting_url(settings["host"], i) for i in unread if i))

    bodies, exclude = settings.get("bodies", {}), settings.get("exclude", [])
    listed, left_out, created, excluded = set(), set(), 0, set()
    other_links = sorted({label for row in rows for label in row.get("other_links", [])})
    left_out |= {f"{SOURCE}-{i}" for i in unread if i}
    for row in rows:
        if row["date"] < since.isoformat():
            continue
        board = iqm2.board_for(row, bodies, exclude)
        if board is None:
            excluded.add(iqm2.portal_name(row))
            left_out.add(f"{SOURCE}-{row['id']}")
            continue
        meeting, new = record(store, row, board, settings, stamp)
        created += new
        listed.add(meeting["id"])
    # A body the config now leaves out: its meetings recorded before are taken off the site, not marked withdrawn.
    for meeting_id in [m["id"] for m in store.values() if m.get("source") == SOURCE and "portal_board" in m
                       and iqm2.board_for({"board": m["portal_board"], "type": m.get("portal_type", "")},
                                          bodies, exclude) is None]:
        del store[meeting_id]
    # A row that can't be read and gives no id could be any meeting's: none is marked no longer listed this run.
    unlisting = "" not in unread
    for meeting in store.values():
        if (unlisting and meeting.get("source") == SOURCE and meeting["id"] not in listed | left_out
                and meeting.get("listed", True)
                and today.isoformat() < meeting["date"] <= until.isoformat()
                and meeting["date"] >= window[0].isoformat()):
            merge(meeting, {"listed": False}, stamp, track=True)

    saver = Saver(client, job.storage, settings, stamp, today.isoformat(), previous.get("failed_documents", {}),
                  out_of_time)
    linked = {m.get(link) for m in store.values() if m.get("source") == SOURCE for _, _, link in DOCUMENTS} - {None}

    def status() -> dict:
        return {
            "updated_at": stamp,
            "read_from": oldest.isoformat(),
            "read_to": until.isoformat(),
            # The oldest day read without a gap: once it's since, runs read only the recent window.
            "history_from": oldest.isoformat(),
            "meetings_listed": len(listed),
            "meetings_created": created,
            "excluded": sorted(excluded),
            # Links rows give besides the agenda and the minutes (and their packets and video), not read.
            "other_links": other_links,
            "documents_added": saver.added,
            "documents_asked": saver.asked,
            **saver.waiting.status("documents"),
            "stopped": saver.stopped,
            "not_pdf": saver.not_pdf,
            "requests": getattr(client, "request_count", None),
            "errors": errors,
            # Each document that failed, by its link, with when and how often: not asked for again until
            # retry_days() on. Links no meeting has any more are dropped.
            "failed_documents": {url: v for url, v in saver.failed_documents.items() if url in linked},
        }

    # Every listed meeting from since with a document to save, read this run or before: a backlog goes on.
    due = sorted((m for m in store.values() if m.get("source") == SOURCE and m["date"] >= since.isoformat()
                  and m.get("listed", True) and m["id"] not in left_out),
                 key=lambda m: (m["date"], m["id"]), reverse=True)
    try:
        for meeting in due:
            for field, kind, link in DOCUMENTS:
                if saver.wants(meeting, field, link):
                    before = saver.asked
                    saver.save(meeting, field, kind, link, errors)
                    if saver.asked != before and saver.asked % SAVE_EVERY == 0:
                        # What the run has read and tried so far, kept if its step is stopped for time.
                        job.save_store()
                        save_json(meetings_dir(job.data_dir) / READER.status_file, status())
    except BrowserCheck:
        # The portal checked the browser: what was read is kept, and the step fails.
        job.save_store()
        save_json(meetings_dir(job.data_dir) / READER.status_file, status())
        raise
    return status()


def unfinished_listing(config: dict, status: dict) -> int:
    """A listing pass (pipeline/archive_listing.py) that didn't read the history back to since fails its step, so
    the pass tries it again rather than taking it as done."""
    return 1 if listing() and status["history_from"] > str(config["iqm2_meetings"]["since"])[:10] else 0


READER = Reader("iqm2_meetings", "iqm2", "The city's IQM2 portal", delay=3.0, timeout=90.0,
                hidden=("failed_documents",), checks=unfinished_listing)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
