"""Collect a city's meetings, agendas and minutes from its Revize website's "Agendas & Minutes" pages.

Each board posts its meetings on a page of its own, read by the "agendas_minutes" module's rows
(pipeline/revize.py). [revize_meetings] boards maps each board to its page, as an address on the site
(relative to site_url, or whole): Quincy's "Planning Board" = "government/agendas___minutes/planning_board.php".

Each run:
- reads every board's page (one request each), and records each row dated `since` or later as a meeting of
  its board, or updates it with what changed: its date, its note ("Cancelled" cancels it, "Special" makes it
  a special meeting), and its video. A row gives no time, so its meeting has none: "Posted on 11/24/26 at
  2:40 PM" is when a file went up. Each row is a meeting of its own: a cancelled posting and its notice posted
  again the same day are two, one cancelled and one held. A row of minutes and no agenda worded as a year's
  ("Combined 2026 Minutes", which a clerk dates December 31) is never a meeting, and is reported once
  (year_minutes()). The rows of the pages read are recorded before any detail page is read. An upcoming meeting whose row is gone from its page (read this run) is marked as no longer listed;
- reads the detail page ("More...") of each row that has one, when the row is new or its links have changed
  since its page was last read, and every run from then until two weeks after the meeting (a clerk attaches
  a file there without changing the row): new and changed rows first, then the meetings just held, then the
  nearest ahead, up to max_details_per_run (default 40) a run; the rest wait for the next. Its "Additional
  Documents" add the minutes or a revised agenda the row lacks; its other files are kept as the meeting's links;
- saves each meeting's agenda and minutes (pipeline/revize.py save_all(): the agenda most revised, of copies the
  one with a text layer; what isn't saved, kept as links), newest meeting first, until the run has saved
  max_documents_per_run (default 60); the rest wait for the next run, which lists them again.

A page that can't be read (an error, a page gone) is reported, and its board's meetings, and what the last run knew
of the page, are left as they were. A board's page or a detail page that fails has its tries counted as a file's
are (pipeline/revize.py Tries): given up after three runs, and tried again a week on, whatever it answered (only a
file is ever gone for good); a board's page given up is reported every run until it's read again. While a board's
page is given up, has listed nothing for more than one run, or has no agendas and minutes list, the step fails and notes the
board for the daily alert (checks()). A detail
page given up leaves its row without what it adds.
Three boards' pages failing one after another in a way that says the site is down (no answer, a timeout, a server
error; not a 404) stop the run with an error, as three files do (pipeline/revize.py Saver), rather than spend its
hours on retries; three detail pages end only the reading of detail pages for the run. A run that stops (there, or
at a refusal) saves its status and meetings first, so every address's tries count on, and the boards' pages it
didn't reach keep what the last run knew of them. A retry of what was given up doesn't count toward the stop.

A page that listed meetings and lists none now takes none of them for gone, on this run or the next, until it lists
rows again, and the run warns: a maintenance page, or a template the reader doesn't know, isn't every meeting
cancelled. The status file counts each page's rows, the rows with no date, and the dated tables with no record's
anchor (a page with no row the reader can read is the sign that its template has changed, and the run warns of it).

Requests are spaced request_delay (default 2) seconds apart, across every process on the machine that reads
the same host (pipeline/http.py HostLimiter); a file's redirect to Revize's file server waits its turn there
too. The reader names no vendor: each town's pages are known by their own host, so a network's vendor gate doesn't
make one Revize town wait for another's pages; downloads take a turn at Revize's file servers (revize.FILES_GATE).
A refusal (HTTP 401, 403, or 429 after the client's retries) or a browser check stops the run with an error:
Publick never works around one.

Usage:
    python -m pipeline.fetch_revize_meetings [--town quincy]
"""

from __future__ import annotations

import hashlib
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

from pipeline import dates, meeting_reader, revize
from pipeline.filelist import title_for
from pipeline.http import FetchError
from pipeline.meeting_names import parse_name
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import merge, slugify, unique_slug
from pipeline.waiting import Waiting

SOURCE = revize.PAGES
# How long after a meeting its detail page is read every day, for the files attached there.
DETAIL_RECHECK_DAYS = 14


def meeting_id(record: str) -> str:
    return f"{SOURCE}-{record}"


def board_pages(settings: dict) -> dict[str, str]:
    """Each board's page, as a whole address."""
    root = revize.site_root(settings["site_url"])
    return {body: urljoin(root, path.strip()) for body, path in settings["boards"].items()}


def signature(row: dict) -> str:
    """What a row links, to know when it changed."""
    urls = [d["url"] for d in row["agendas"] + row["minutes"]] + [row["detail"] or ""]
    return hashlib.sha256("\n".join(urls).encode()).hexdigest()[:16]


def row_info(row: dict, body: str) -> dict:
    """A row's meeting: its status and whether it's special, from its note."""
    found = parse_name(f"{body} {row['note']}".strip(), [body], {})
    return {"status": found["status"], "special": found["special"]}


def record_row(store: dict, row: dict, body: str, url: str, settings: dict, stamp: str) -> tuple[dict, bool]:
    """Record or update a row's meeting. Returns it, and whether it was created."""
    info = row_info(row, body)
    meeting = store.get(meeting_id(row["record"]))
    created = meeting is None
    if created:
        meeting = {"id": meeting_id(row["record"]), "source": SOURCE, "source_url": url,
                   "source_name": settings["source_name"], "record": row["record"], "first_seen": stamp,
                   "slug": unique_slug(f"{row['date']}-{slugify(body)}", store), "date": row["date"], "body": body,
                   "start_time": None, "status": info["status"]}
        store[meeting["id"]] = meeting
    fields = {"date": row["date"], "body": body, "status": info["status"], "special": info["special"],
              "title": title_for(body, info["special"]), "posted_title": row["note"] or None,
              "documents_url": row["detail"] or url, "source_url": url, "listed": True}
    fields.update(row["video"] or {})
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp
    return meeting, created


def with_detail(row: dict, detail: dict | None) -> dict:
    """A row, with what its detail page adds: minutes or a revised agenda it lacks, and links."""
    if not detail:
        return row
    row = {**row, "links": list(row["links"])}
    extra = []
    own = [m for m in detail["minutes"] if not revize.executive(m)]
    row_own = [m for m in row["minutes"] if not revize.executive(m)]
    if not row["minutes"]:
        row["minutes"] = detail["minutes"]
    elif not row_own and own:
        # The row links an executive session's minutes; the detail page, the meeting's own: those are its minutes.
        row["minutes"] = row["minutes"] + own
        extra += [m for m in detail["minutes"] if m not in own]
    else:
        extra += detail["minutes"]
    top = max((a["revision"] for a in row["agendas"]), default=-1)
    newer = [a for a in detail["agendas"] if a["revision"] > top or not row["agendas"]]
    row["agendas"] = row["agendas"] + newer
    extra += [a for a in detail["agendas"] if a not in newer]
    known = {x["url"] for x in row["links"]}
    row["links"] += [{"url": x["url"], "text": x["text"]} for x in extra + detail["links"] if x["url"] not in known]
    return row


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings = job.settings
    today = now.date().isoformat()
    errors, waiting = [], Waiting()
    state = {"pages": {}, "rows": [], "read_pages": set(), "skipped": [], "detail_count": 0,
             "details_waiting": 0, "listed": set(), "created": 0}
    details_read = dict(previous.get("details_read", {}))
    details = dict(previous.get("details", {}))
    tries = revize.Tries(previous.get("failed_files"), today)
    errors += tries.notes
    saver = revize.Saver(client, job.storage, SOURCE, stamp, settings.get("max_documents_per_run", 60), tries)

    def status() -> dict:
        # What's kept of the detail pages: those of rows still listed, and of pages not read this run.
        on_pages = {r["record"] for _, _, r in state["rows"]}

        def kept(record: str) -> bool:
            meeting = store.get(meeting_id(record))
            return record in on_pages or bool(meeting and meeting.get("source_url") not in state["read_pages"])
        skipped = [f"{r['board']} {r['date']} {r['note']}".strip() for r in state["skipped"]]
        return {
            "updated_at": stamp,
            "pages": state["pages"],
            "rows_listed": len(state["rows"]),
            "rows_without_date": sum(p.get("undated", 0) for p in state["pages"].values()),
            # Rows not taken for a meeting: a year's minutes ("Combined 2026 Minutes"), with no agenda.
            **meeting_reader.new_names("rows_skipped", skipped, {"rows_skipped": [
                n for n in previous.get("rows_skipped", []) if isinstance(n, str)]}),
            "meetings_listed": len(state["listed"]),
            "meetings_created": state["created"],
            "detail_pages_read": state["detail_count"],
            "detail_pages_waiting": state["details_waiting"],
            "documents_added": saver.added,
            "documents_changed": saver.changed,
            "documents_failed": saver.failures,
            **waiting.status("documents"),
            "requests": getattr(client, "request_count", None),
            "errors": errors,
            "details_read": {k: v for k, v in details_read.items() if kept(k)},
            "details": {k: v for k, v in details.items() if kept(k)},
            # Each file, board's page or detail page that failed, with its tries (revize.Tries): one given up isn't
            # asked for again until a week on, or ever, where it's gone.
            "failed_files": tries.kept(),
        }

    def record() -> None:
        """Record the rows read so far, with the detail pages known: done before the detail pages are read, so a run
        that stops there keeps them, and again after."""
        state["listed"] = set()
        state["plans"] = []
        for body, url, row in state["rows"]:
            row = with_detail(row, details.get(row["record"]))
            meeting, new = record_row(store, row, body, url, settings, stamp)
            if new:
                state["created"] += 1
            state["listed"].add(meeting["id"])
            state["plans"].append((meeting, row))

    try:
        try:
            read_pages(job, state, errors, tries)
        finally:
            # The rows of the pages read are recorded, whether or not the rest could be, and the pages not reached
            # (a stop, a refusal) keep what the last run knew of them.
            record()
            before = previous.get("pages", {})
            for body in settings["boards"]:
                if body not in state["pages"] and body in before:
                    state["pages"][body] = {**before[body], "unread": True}
        read_details(job, state, details, details_read, errors, tries)
        record()
        # Upcoming meetings whose row is gone from a page read this run.
        for meeting in store.values():
            if (meeting.get("source") == SOURCE and meeting["date"] >= today and meeting["id"] not in state["listed"]
                    and meeting.get("source_url") in state["read_pages"] and meeting.get("listed", True)):
                merge(meeting, {"listed": False}, stamp, track=True)
        for meeting, row in sorted(state["plans"], key=lambda p: (p[0]["date"], p[0]["id"]), reverse=True):
            revize.save_all(saver, meeting, row, settings, row["record"], errors, waiting, today)
    except FetchError:
        # The site seems down (revize.Stopped), or refused, or checked the browser: what was read, and each address's
        # tries, are kept for the next run; the step fails.
        job.save_store()
        save_status(job, status())
        raise
    return status()


def save_status(job: Run, status: dict) -> None:
    from pipeline.files import save_json
    from pipeline.meeting_store import meetings_dir
    save_json(meetings_dir(job.data_dir) / READER.status_file, status)


# Minutes of a year, not of a meeting: "Combined 2026 Minutes", "2026 Annual Minutes", "Minutes for the Year 2026".
YEARLY = re.compile(r"\b(?:combined|annual|yearly|year)\b", re.I)
A_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
# A meeting's own words: a row or file that says it is one isn't a year's minutes.
A_MEETING = re.compile(r"(?:meetings?|hearings?|sessions?)\b", re.I)


def year_label(label: str) -> bool:
    """Whether a label is a year's minutes': "minutes", combined, annual or year, a year, no other date, and not a
    meeting's, hearing's or session's."""
    label = re.sub(r"[_\-]+", " ", label)
    return bool(re.search(r"\bminutes\b", label, re.I) and YEARLY.search(label) and A_YEAR.search(label)
                and not A_MEETING.search(label) and not dates.find_date(label))


def year_minutes(row: dict) -> bool:
    """Whether a row is a year's minutes rather than a meeting's: minutes and no agenda, a note that doesn't say
    meeting, hearing or session, and every minutes file worded as a year's ("Combined 2026 Minutes": combined,
    annual or year, with "minutes" and a year, no other date, not a meeting's), by its label and file name or the
    row's note, whatever its date says (a clerk dates it December 31). Never by its date alone: a meeting on December
    31, an "Annual Meeting", a "Fiscal Year 2027 Budget" hearing, a "Combined Meeting with School Committee" are
    meetings."""
    if row["agendas"] or not row["minutes"] or A_MEETING.search(row["note"]):
        return False
    noted = year_label(row["note"])
    return all(noted or year_label(f"{m['text']} {revize.file_name(m['url'])}") for m in row["minutes"])


def read_pages(job: Run, state: dict, errors: list, tries: revize.Tries) -> None:
    """Read each board's page into state: its rows from `since`, as each page is read, and how it went. A page not
    read keeps what the last run knew of it (its rows, or that it was emptied). A page that fails has its tries counted
    as a file's are (revize.Tries): given up after three runs, and tried again a week on, whatever it answered; while
    it's given up, every run reports it."""
    settings, previous = job.settings, job.previous
    since = str(settings["since"])
    before = previous.get("pages", {})
    streak = revize.Streak("boards' pages")
    for body, url in board_pages(settings).items():
        tries.seen(url)
        if tries.given_up(url):
            # Reported every run until it reads again, so the daily alert names it.
            errors.append(f"{body}: {url} failed on {revize.TRIES} runs; asked again on {tries.again_on(url)}")
            if body in before:
                state["pages"][body] = {**before[body], "unread": True}
            continue
        try:
            page = job.client.get(url).text
        except FetchError as e:
            revize.stop_if_refused(e)
            errors.append(f"{body}: {e}")
            if body in before:
                state["pages"][body] = {**before[body], "unread": True}
            retrying = tries.retrying(url)
            tries.failed(url, e, file=False)
            # Three failing one after another: the site is down, not one page gone (revize.Stopped): the step fails,
            # rather than spend its hours on retries; the pages not reached keep what the last run knew of them.
            streak.failed(e, retrying)
            continue
        streak.worked()
        tries.worked(url)
        found = revize.parse_rows(page, url)
        listed = [r for r in found["rows"] if r["date"] >= since]
        state["pages"][body] = {"url": url, "rows": len(found["rows"]), "undated": found["undated"],
                                "unanchored": found["unanchored"], "since": len(listed)}
        had = before.get(body, {})
        if not found["rows"] and (had.get("rows") or had.get("rows_before")):
            # A page that had rows and has none (a maintenance page, a new template): its meetings aren't taken for
            # gone, on this run or the next, until it lists rows again; the run warns, and after a run more, fails.
            state["pages"][body].update(emptied=True, rows_before=had.get("rows_before") or had["rows"],
                                        emptied_runs=had.get("emptied_runs", 0) + 1)
            continue
        if not found["rows"] and not found["module"]:
            # A page with no agendas and minutes list at all: a wrong address in the config. (A page with the list and
            # no rows yet is a board that hasn't posted any: Quincy has several.)
            state["pages"][body]["never_listed"] = True
        state["read_pages"].add(url)
        for row in listed:
            if year_minutes(row):
                # Reported, kept as nothing.
                state["skipped"].append({"board": body, "date": row["date"], "note": row["note"],
                                         "minutes": [m["text"] for m in row["minutes"]]})
                continue
            state["rows"].append((body, url, row))


def read_details(job: Run, state: dict, details: dict, details_read: dict, errors: list, tries: revize.Tries) -> None:
    """Read the detail pages of the rows that are new or changed, then of recent meetings', up to the run's limit. A
    detail page that fails leaves its row without what it adds, its tries counted (revize.Tries); three failing one
    after another stop the reading of detail pages for the run, which goes on to save the documents."""
    settings, today = job.settings, job.now.date()
    limit = settings.get("max_details_per_run", 40)
    recent = (today - timedelta(days=DETAIL_RECHECK_DAYS)).isoformat()

    def known(row: dict) -> bool:
        return (details_read.get(row["record"]) or [None])[0] == signature(row)

    def stale(row: dict) -> bool:
        """A row's detail page is read when the row is new or changed, and daily while its meeting is recent: a
        clerk attaches a file there without changing the row."""
        day = (details_read.get(row["record"]) or [None, None])[1]
        return not known(row) or (row["date"] >= recent and day != today.isoformat())

    def order(row: dict) -> tuple:
        # New or changed rows first, newest first; then the recent ones read again, those just held first (when
        # files are attached), then the nearest ahead.
        if not known(row):
            return (0, -date_number(row["date"]))
        ahead = date_number(row["date"]) - date_number(today.isoformat())
        return (1, ahead > 0, abs(ahead))

    for _, _, row in state["rows"]:
        if row["detail"]:
            tries.seen(row["detail"])
    wanted = sorted((r for _, _, r in state["rows"] if r["detail"] and stale(r) and not tries.given_up(r["detail"])),
                    key=order)
    streak = revize.Streak("detail pages")
    for row in wanted:
        if state["detail_count"] >= limit:
            state["details_waiting"] += 1
            continue
        state["detail_count"] += 1
        try:
            found = revize.parse_detail(job.client.get(row["detail"]).text, row["detail"])
        except FetchError as e:
            revize.stop_if_refused(e)
            errors.append(str(e))
            retrying = tries.retrying(row["detail"])
            tries.failed(row["detail"], e, file=False)
            try:
                streak.failed(e, retrying)
            except revize.Stopped as stop:
                # Detail pages are extras: failing one after another, they're left for the next run, and this one
                # goes on to save the documents.
                errors.append(str(stop))
                break
            continue
        streak.worked()
        tries.worked(row["detail"])
        details_read[row["record"]] = [signature(row), today.isoformat()]
        # Only a detail page that adds something is kept.
        if found["agendas"] or found["minutes"] or found["links"]:
            details[row["record"]] = found
        else:
            details.pop(row["record"], None)


def date_number(day: str) -> int:
    return datetime.fromisoformat(day).toordinal()


def checks(config: dict, status: dict) -> int:
    """Fail the step, and note each source for the daily alert (pipeline/http.py note_failed_source(), grouped by
    cause as Revize | kind), while a board's page has been given up (its last failure's kind), has been emptied for
    more than one run, or has no agendas and minutes list at all (a wrong page in `boards`): until it reads again, or
    its `boards` entry is mended."""
    from pipeline.http import note_failed_source
    settings = config["revize_meetings"]
    failed = 0
    for body, url in board_pages(settings).items():
        page, entry = status["pages"].get(body, {}), status.get("failed_files", {}).get(url) or {}
        name = f"{settings['source_name']}: {body}"
        if entry.get("tries", 0) >= revize.TRIES:
            note_failed_source(READER.table, name, FetchError(url, entry.get("status"), entry.get("kind") or "reader_error"))
            print(f"::error::{body}: {url} has failed on {revize.TRIES} runs and is given up until a week after its last try")
        elif page.get("emptied") and page.get("emptied_runs", 1) > 1:
            note_failed_source(READER.table, name, kind="reader_error")
            print(f"::error::{body}: {url} has listed no meetings for {page['emptied_runs']} runs, where it listed some "
                  "before: has the page's template changed?")
        elif page.get("never_listed"):
            note_failed_source(READER.table, name, kind="reader_error")
            print(f"::error::{body}: {url} has no agendas and minutes list: is it the board's page ([revize_meetings] boards)?")
        else:
            continue
        failed += 1
    return 1 if failed else 0


def failure(e: FetchError) -> str:
    return (f"The city website's agendas and minutes pages could not be read: {e}"
            + (". The site refused or checked the browser; Publick doesn't work around that." if revize.refused(e) else ""))


def warnings(status: dict) -> list[str]:
    found = []
    for body, page in status["pages"].items():
        if page.get("unread"):
            continue  # Not read this run: its error says why.
        if page.get("emptied"):
            found.append(f"{body}: {page['url']} lists no meetings, where it listed some on the last run: its meetings "
                         "are kept as they were. Has the page's template changed, or is the site down for maintenance?")
        elif not page["rows"] and (page["undated"] or page.get("unanchored")):
            found.append(f"{body}: none of the rows of {page['url']} could be read ({page['undated']} with no date, "
                         f"{page.get('unanchored', 0)} with no record): has the page's template changed?")
    for name in status.get("new_rows_skipped", []):
        found.append(f"{name}: a year's minutes, with no agenda, so not taken for a meeting")
    return found


# No vendor: each town's pages are on its own address, known by their host (a network's vendor gate keeps one turn a
# host); Revize's shared file servers are taken a turn at as one (revize.FILES_GATE).
READER = Reader("revize_meetings", None, "The city website's agendas and minutes pages", delay=2.0,
                shared_pace=True, hidden=("details_read", "details", "pages", "failed_files"), warnings=warnings, failure=failure,
                checks=checks)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
