"""Collect a city's meetings, agendas and minutes from its Revize website's "Agendas & Minutes" pages.

Each board posts its meetings on a page of its own, read by the "agendas_minutes" module's rows
(pipeline/revize.py). [revize_meetings] boards maps each board to its page, as an address on the site
(relative to site_url, or whole): Quincy's "Planning Board" = "government/agendas___minutes/planning_board.php".

Each run:
- reads every board's page (one request each), and records each row dated `since` or later as a meeting of
  its board, or updates it with what changed: its date, its note ("Cancelled" cancels it, "Special" makes it
  a special meeting), its links, and its video. A row gives no time, so its meeting has none: "Posted on
  11/24/26 at 2:40 PM" is when a file went up. An upcoming meeting whose row is gone from its page (read this
  run) is marked as no longer listed;
- reads the detail page ("More...") of each row that has one, when the row is new or its links have changed
  since its page was last read, and every run from then until two weeks after the meeting (a clerk attaches
  a file there without changing the row), newest meeting first, up to max_details_per_run (default 40) a run; the
  rest wait for the next. Its "Additional Documents" add the minutes or a revised agenda the row lacks; its
  other files are kept as the meeting's links;
- saves each meeting's agenda (the most revised: an amended agenda over the first, the agenda itself over
  its packet) and minutes, newest meeting first, until the run has saved max_documents_per_run (default
  60); the rest wait for the next run, which lists them again. A document is known by its address, which
  a Revize file changes when it's uploaded again (?t=...), and saved as a new version only when its content
  changed. A cancelled meeting's agenda isn't saved. `minutes = false` leaves minutes out.

A page that can't be read (an error, a page gone) is reported, and its board's meetings are left as they were.
The status file counts each page's rows, and the rows with no date (a page's rows all undated is the sign
that its template has changed, and the run warns of it).

Requests are spaced request_delay (default 2) seconds apart, across every process on the machine that reads
the same host (pipeline/http.py HostLimiter); a file's redirect to Revize's file server waits its turn there
too. A refusal (HTTP 401, 403, or 429 after the client's retries) or a browser check stops the run with an
error: Publick never works around one.

Usage:
    python -m pipeline.fetch_revize_meetings [--town quincy]
"""

from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

from pipeline import meeting_reader, revize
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
              "documents_url": row["detail"] or url, "source_url": url, "links": row["links"], "listed": True}
    fields.update(row["video"] or {})
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp
    return meeting, created


def with_detail(row: dict, detail: dict | None) -> dict:
    """A row, with what its detail page adds: minutes or a revised agenda it lacks, and links."""
    if not detail:
        return row
    row = {**row, "links": list(row["links"])}
    if not row["minutes"]:
        row["minutes"] = detail["minutes"]
    top = max((a["revision"] for a in row["agendas"]), default=-1)
    row["agendas"] = row["agendas"] + [a for a in detail["agendas"] if a["revision"] > top or not row["agendas"]]
    known = {x["url"] for x in row["links"]}
    row["links"] += [x for x in detail["links"] if x["url"] not in known]
    return row


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings = job.settings
    since = str(settings["since"])
    today = now.date().isoformat()
    errors, waiting = [], Waiting()
    pages, rows, read_pages = {}, [], set()
    for body, url in board_pages(settings).items():
        try:
            page = client.get(url).text
        except FetchError as e:
            if revize.refused(e):
                job.save_store()
                raise
            errors.append(f"{body}: {e}")
            continue
        read_pages.add(url)
        found = revize.parse_rows(page, url)
        listed = [r for r in found["rows"] if r["date"] >= since]
        pages[body] = {"url": url, "rows": len(found["rows"]), "undated": found["undated"], "since": len(listed)}
        rows += [(body, url, r) for r in listed]

    # The detail pages of rows that are new or changed, newest first, up to the run's limit.
    details_read = dict(previous.get("details_read", {}))
    details = dict(previous.get("details", {}))
    limit = settings.get("max_details_per_run", 40)
    recent = (now.date() - timedelta(days=DETAIL_RECHECK_DAYS)).isoformat()

    def stale(row: dict) -> bool:
        """A row's detail page is read when the row is new or changed, and daily while its meeting is recent:
        a clerk attaches a file there without changing the row."""
        sig, day = (details_read.get(row["record"]) or [None, None])
        return sig != signature(row) or (row["date"] >= recent and day != today)

    wanted = [(b, u, r) for b, u, r in rows if r["detail"] and stale(r)]
    wanted.sort(key=lambda x: x[2]["date"], reverse=True)
    detail_count, details_waiting = 0, 0
    for _, _, row in wanted:
        if detail_count >= limit:
            details_waiting += 1
            continue
        detail_count += 1
        try:
            found = revize.parse_detail(client.get(row["detail"]).text, row["detail"])
        except FetchError as e:
            if revize.refused(e):
                job.save_store()
                raise
            errors.append(str(e))
            continue
        details_read[row["record"]] = [signature(row), today]
        details[row["record"]] = found

    listed, created = set(), 0
    plans = []
    for body, url, row in rows:
        row = with_detail(row, details.get(row["record"]))
        meeting, new = record_row(store, row, body, url, settings, stamp)
        created += new
        listed.add(meeting["id"])
        plans.append((meeting, row))

    # Upcoming meetings whose row is gone from a page read this run.
    for meeting in store.values():
        if (meeting.get("source") == SOURCE and meeting["date"] >= today and meeting["id"] not in listed
                and meeting.get("source_url") in read_pages and meeting.get("listed", True)):
            merge(meeting, {"listed": False}, stamp, track=True)

    saver = revize.Saver(client, job.storage, SOURCE, stamp, settings.get("max_documents_per_run", 60))
    try:
        for meeting, row in sorted(plans, key=lambda p: (p[0]["date"], p[0]["id"]), reverse=True):
            wanted_docs = []
            if meeting["status"] != "cancelled":
                wanted_docs.append(("agendas", revize.chosen_agenda(row["agendas"])))
            if settings.get("minutes", True) and row["minutes"]:
                wanted_docs.append(("minutes", row["minutes"][-1:]))
            for field, copies in wanted_docs:
                if copies and saver.save(meeting, field, copies, row["record"], errors) == "waiting":
                    waiting.add(meeting["date"])
    except FetchError:
        # A refusal or a browser check (the only errors saving re-raises): the meetings read are kept; the run stops.
        job.save_store()
        raise

    # What's kept of the detail pages: only those of rows still listed.
    on_pages = {r["record"] for _, _, r in rows}
    return {
        "updated_at": stamp,
        "pages": pages,
        "rows_listed": len(rows),
        "rows_without_date": sum(p["undated"] for p in pages.values()),
        "meetings_listed": len(listed),
        "meetings_created": created,
        "detail_pages_read": detail_count,
        "detail_pages_waiting": details_waiting,
        "documents_added": saver.added,
        "documents_changed": saver.changed,
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        "errors": errors,
        "details_read": {k: v for k, v in details_read.items() if k in on_pages},
        "details": {k: v for k, v in details.items() if k in on_pages},
    }


def failure(e: FetchError) -> str:
    return (f"The city website's agendas and minutes pages could not be read: {e}"
            + (". The site refused or checked the browser; Publick doesn't work around that." if revize.refused(e) else ""))


def warnings(status: dict) -> list[str]:
    return [f"{body}: none of the {page['undated']} rows of {page['url']} has a date: has the page's template changed?"
            for body, page in status["pages"].items() if page["undated"] and not page["rows"]]


READER = Reader("revize_meetings", "revize", "The city website's agendas and minutes pages", delay=2.0,
                shared_pace=True, hidden=("details_read", "details", "pages"), warnings=warnings, failure=failure)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
