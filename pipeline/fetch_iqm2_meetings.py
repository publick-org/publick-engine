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
  error, named by its meeting's page, its day or its place, and its meeting, if recorded, is left as it was; one
  in the window with no meeting id leaves its day's meetings' listings as they were (every meeting's where its day
  can't be read either). A history span with such rows stops the history there, asked for again the next run,
  until UNREAD_RUNS runs in a row: then it's passed, its rows kept in the status (history_passed);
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
  MAX_RETRY_DAYS; the others go on, unless MISSES_IN_A_ROW are so with none saved between (the portal's fault
  more likely): then the downloads end, the last not marked. A refusal or a rate limit is the portal's: it ends
  the run's downloads, keeping the links, and the next run tries again. So does a server error, a timeout or a
  lost connection, but a document that does so STALLED_RUNS runs in a row (stalled_documents) waits as a missing
  one does, so the documents after it aren't held up for good. A
  cancelled meeting's documents aren't saved. The agenda's packet is linked on the meeting (packet_url), for the
  document archive to keep (pipeline/packets.py), not downloaded. Links a row gives besides the agenda and the
  minutes (and their packets and video) are listed in the status (other_links), not read.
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

from pipeline import iqm2, meeting_reader, packets
from pipeline.filelist import title_for
from pipeline.files import save_json
from pipeline.http import BrowserCheck, FetchError, RateLimited, listing
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import add_document, meetings_dir, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting

SOURCE = iqm2.SOURCE
POSTED_ON = "the city's IQM2 portal"
# How long a document that's missing or isn't a PDF waits before it's tried again: a week, then twice as long
# each time it fails again, up to MAX_RETRY_DAYS.
RETRY_DAYS = 7
MAX_RETRY_DAYS = 112
# A history span with rows that can't be read is asked for again this many runs in a row before it's passed.
UNREAD_RUNS = 3
# A document whose server error or timeout ends the run's downloads this many runs in a row is taken as broken, not
# the portal: it waits (retry_days()), and the documents after it are read.
STALLED_RUNS = 3
# Documents missing or not a PDF this many in a row, with none saved between, end the run's downloads: the portal's
# fault more likely than theirs (a maintenance page served for every file), so the last isn't marked.
MISSES_IN_A_ROW = 3
# Documents that failed before and fail again, this many in a row with none saved between, end the run's downloads
# too, the last not marked: so a portal's outage doesn't push a whole run's worth further into their wait.
REPEATS_IN_A_ROW = 10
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
    rows that can't be read (iqm2.unread_rows()) are added to `unread`."""
    url = iqm2.calendar_url(host, first, last)
    page = client.get(url).text
    problem = iqm2.listing_problem(page, first, last, iqm2.row_count(page))
    if problem:
        raise FetchError(f"{url}: {problem}")
    unread.extend(iqm2.unread_rows(page, host))
    return iqm2.parse_calendar(page, host)


def read_calendar(client, settings: dict, window: tuple[date, date], since: date, previous: dict, errors: list,
                  out_of_time) -> dict:
    """The calendar's rows: the recent window's (a failure raises), then the history's not yet read back to since,
    at most max_history_requests (default 6) a run (a failure, or the run's time running out, stops there). A
    history span with rows that can't be read stops the history there, the next run asking for it again, until
    it has done so UNREAD_RUNS runs in a row: then it's passed, its rows kept in the status (history_passed), so a
    row that never can be read doesn't stop the history for good.

    Returns {"rows", "oldest" (the oldest day read without a gap since the window), "unread" (the window's rows
    that can't be read), "history_unread" (the span the history stopped at, and how many runs in a row),
    "history_passed" (rows of spans passed, kept from run to run)}."""
    host, days = settings["host"], settings.get("max_days_per_request", 92)
    most = None if listing() else settings.get("max_history_requests", 6)
    rows, seen, unread = [], set(), []
    history = previous.get("history_from")
    stuck = previous.get("history_unread") or {}
    passed = list(previous.get("history_passed", []))
    found = {"rows": rows, "unread": unread, "history_unread": None, "history_passed": passed}

    def add(listed):
        for row in listed:
            if row["id"] not in seen:
                seen.add(row["id"])
                rows.append(row)

    for first, last in ranges(*window, days):
        add(read_span(client, host, first, last, unread))
    # Read before, without a gap from the window: the history from history_from on.
    oldest = min(window[0], date.fromisoformat(history)) if history else window[0]
    found["oldest"] = oldest
    if oldest <= since:
        return found
    asked = 0
    for first, last in ranges(since, oldest - timedelta(days=1), days):
        if (most is not None and asked >= most) or out_of_time():
            errors.append(f"history before {oldest} is read by the next runs")
            break
        asked += 1
        span_unread: list[dict] = []
        try:
            add(read_span(client, host, first, last, span_unread))
        except BrowserCheck:
            raise
        except FetchError as e:
            errors.append(f"history before {last + timedelta(days=1)}: {e}; the next run reads it")
            break
        if span_unread:
            names = ", ".join(iqm2.unread_name(r, host) for r in span_unread)
            runs = stuck.get("runs", 0) + 1 if stuck.get("from") == first.isoformat() else 1
            # A listing pass keeps no status from run to run, so it passes such a span at once (its error still said).
            if runs < UNREAD_RUNS and not listing():
                # The history stops here; the next run asks for the span again, so its meetings aren't passed by.
                errors.append(f"history from {first} to {last} has rows that can't be read ({names}); the next run "
                              f"asks for it again ({runs} of {UNREAD_RUNS})")
                found["history_unread"] = {"from": first.isoformat(), "runs": runs}
                break
            errors.append(f"history from {first} to {last} has rows that couldn't be read in {runs} run{'s' if runs > 1 else ''} ({names}); "
                          "passed, and kept in the status")
            passed.extend({**r, "span": [first.isoformat(), last.isoformat()]} for r in span_unread)
        oldest = first
    found["oldest"] = oldest
    return found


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
    packets.with_packet(fields, row.get("packet_url"))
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
                 out_of_time=lambda: False, stalled: dict | None = None):
        self.client, self.storage, self.settings, self.stamp = client, storage, settings, stamp
        self.out_of_time = out_of_time
        self.limit = settings.get("max_documents_per_run", 30)
        self.today = date.fromisoformat(today)
        self.failed_documents = dict(failed_documents)
        # Documents whose server error or timeout ended a run's downloads, with how many runs in a row.
        self.stalled = dict(stalled or {})
        self.stopped: str | None = None
        self.not_pdf: list[str] = []
        self.added = self.asked = 0
        # Documents missing or not a PDF since the last one saved: first failures, and documents that failed before.
        self.misses = self.repeats = 0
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

    def stop(self, why: str, meeting: dict, errors: list) -> None:
        self.stopped = f"{why}; the rest wait for the next run"
        errors.append(self.stopped)
        self.waiting.add(meeting["date"])

    def fail(self, url: str, error: str, meeting: dict, errors: list) -> None:
        """A document missing or not a PDF: it waits (retry_days()), unless it's the MISSES_IN_A_ROW-th first failure
        since the last saved, when the portal's own fault is likelier (a maintenance page served for every file): then the
        run's downloads end, and it isn't marked."""
        # A document that failed before is evidence about itself, not the portal: only a first failure counts.
        if url not in self.failed_documents:
            self.misses += 1
            if self.misses >= MISSES_IN_A_ROW:
                self.stop(f"{self.misses} documents in a row missing or not a PDF, the last {error}", meeting, errors)
                return
        else:
            self.repeats += 1
            if self.repeats >= REPEATS_IN_A_ROW:
                self.stop(f"{self.repeats} documents in a row that failed before failed again, the last {error}",
                          meeting, errors)
                return
        self.mark(url, error, errors)

    def mark(self, url: str, error: str, errors: list) -> None:
        tries = self.failed_documents.get(url, {}).get("tries", 0) + 1
        self.failed_documents[url] = {"tried": self.today.isoformat(), "tries": tries, "error": error[:300]}
        self.stalled.pop(url, None)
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
        except RateLimited as e:
            # The portal asked for no requests for a while: its own, not the document's.
            self.stop(str(e)[:300], meeting, errors)
            return
        except FetchError as e:
            if e.status in (404, 410):
                # Not there: this document waits, the others go on.
                self.fail(url, str(e), meeting, errors)
            elif e.status in (401, 403, 429):
                # A refusal: the portal's. The run's downloads end, keeping the links.
                self.stop(str(e)[:300], meeting, errors)
            else:
                # A server error, a timeout or a lost connection: the run's downloads end, and the next run tries
                # again, but a document that does so STALLED_RUNS runs in a row (while the calendar answers) is
                # taken as the document's: it waits, so the documents after it aren't held up for good.
                stall = self.stalled.get(url, {})
                runs = stall.get("runs", 0) + (stall.get("last") != self.today.isoformat())
                if runs >= STALLED_RUNS:
                    self.mark(url, f"{e} ({runs} runs in a row)", errors)
                    return
                self.stalled[url] = {"runs": runs, "last": self.today.isoformat(), "error": str(e)[:300]}
                self.stop(str(e)[:300], meeting, errors)
            return
        content = response.content
        if not content.startswith(b"%PDF"):
            self.not_pdf.append(url)
            self.fail(url, f"{url}: not a PDF", meeting, errors)
            return
        self.misses = self.repeats = 0
        self.failed_documents.pop(url, None)
        self.stalled.pop(url, None)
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
    # The run's time: max_run_minutes (default 25) from its start, so a slow day ends with what it read saved, not
    # stopped by its step's time limit. A listing pass (pipeline/archive_listing.py) has its own.
    deadline = clock() + 60 * settings.get("max_run_minutes", 25)

    def out_of_time() -> bool:
        return not listing() and clock() >= deadline

    errors: list[str] = []
    calendar = read_calendar(client, settings, window, since, previous, errors, out_of_time)
    rows, oldest, unread = calendar["rows"], calendar["oldest"], calendar["unread"]
    if unread:
        errors.append(f"{len(unread)} of the calendar's rows couldn't be read: "
                      + ", ".join(iqm2.unread_name(r, settings["host"]) for r in unread))

    bodies, exclude = settings.get("bodies", {}), settings.get("exclude", [])
    listed, left_out, created, excluded = set(), set(), 0, set()
    other_links = sorted({label for row in rows for label in row.get("other_links", [])})
    left_out |= {f"{SOURCE}-{r['id']}" for r in unread if r["id"]}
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
    # A row of the window that can't be read and gives no id could be any meeting's of its day: none of that day's is
    # marked no longer listed this run, nor any meeting's where the row's day can't be read either.
    unknown = [r for r in unread if not r["id"]]
    unlisting = all(r["date"] for r in unknown)
    unknown_days = {r["date"] for r in unknown}
    for meeting in store.values():
        if (unlisting and meeting["date"] not in unknown_days and meeting.get("source") == SOURCE
                and meeting["id"] not in listed | left_out
                and meeting.get("listed", True)
                and today.isoformat() < meeting["date"] <= until.isoformat()
                and meeting["date"] >= window[0].isoformat()):
            merge(meeting, {"listed": False}, stamp, track=True)

    saver = Saver(client, job.storage, settings, stamp, today.isoformat(), previous.get("failed_documents", {}),
                  out_of_time, previous.get("stalled_documents", {}))
    linked = {m.get(link) for m in store.values() if m.get("source") == SOURCE for _, _, link in DOCUMENTS} - {None}

    def status() -> dict:
        return {
            "updated_at": stamp,
            "read_from": oldest.isoformat(),
            "read_to": until.isoformat(),
            # The oldest day read without a gap: once it's since, runs read only the recent window.
            "history_from": oldest.isoformat(),
            # The history span stopped at for rows that can't be read, and how many runs in a row; and the rows of
            # spans passed after UNREAD_RUNS runs, kept from run to run.
            "history_unread": calendar["history_unread"],
            "history_passed": calendar["history_passed"],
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
            # Each document whose server error or timeout ended a run's downloads, with how many runs in a row.
            "stalled_documents": {url: v for url, v in saver.stalled.items() if url in linked},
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
                hidden=("failed_documents", "stalled_documents", "history_passed"), checks=unfinished_listing)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
