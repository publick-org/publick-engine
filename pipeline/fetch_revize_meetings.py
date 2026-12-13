"""Collect a city's meetings, agendas and minutes from its Revize website's "Agendas & Minutes" pages.

Each board posts its meetings on a page of its own, read by the "agendas_minutes" module's rows
(pipeline/revize.py). [revize_meetings] boards maps each board to its page, as an address on the site
(relative to site_url, or whole): Quincy's "Planning Board" = "government/agendas___minutes/planning_board.php".

Each run:
- reads every board's page (one request each), and records each row dated `since` or later as a meeting of
  its board, or updates it with what changed: its date, its note ("Cancelled" cancels it, "Special" makes it
  a special meeting), and its video. A row gives no time, so its meeting has none: "Posted on 11/24/26 at
  2:40 PM" is when a file went up. A board's cancelled row and its notice posted again that day ("(SECOND
  POSTING)", or the same kind of meeting) are one meeting, the first posting's (fold_reposted()); a cancelled
  meeting beside another kind stays its own. A row of minutes and no agenda that's a year's ("Combined 2026
  Minutes", dated December 31) or dated ahead is never a meeting, and is reported (year_minutes()). An upcoming
  meeting whose row is gone from its page (read this run) is marked as no longer listed;
- reads the detail page ("More...") of each row that has one, when the row is new or its links have changed
  since its page was last read, and every run from then until two weeks after the meeting (a clerk attaches
  a file there without changing the row): new and changed rows first, then the meetings just held, then the
  nearest ahead, up to max_details_per_run (default 40) a run; the rest wait for the next. Its "Additional
  Documents" add the minutes or a revised agenda the row lacks; its other files are kept as the meeting's links;
- saves each meeting's agenda and minutes (pipeline/revize.py save_all(): the agenda most revised, of copies the
  one with a text layer; what isn't saved, kept as links), newest meeting first, until the run has saved
  max_documents_per_run (default 60); the rest wait for the next run, which lists them again.

A page that can't be read (an error, a page gone) is reported, and its board's meetings, and what the last run knew
of the page, are left as they were.
Three boards' pages, or detail pages, failing one after another in a way that says the site is down (no answer, a
timeout, a server error; not a 404) stop the run with an error, as three files do (pipeline/revize.py Saver),
rather than spend its hours on retries: the run's status and meetings are saved first, so the tries of files that
failed on their own, and of those not reached, count on (the failures that stopped it aren't counted). A page that listed meetings and lists none now takes none of them for gone, on this run or the next, until it
lists rows again, and the run warns: a maintenance page, or a template the reader doesn't know, isn't every meeting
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

from pipeline import meeting_reader, revize
from pipeline.filelist import title_for
from pipeline.http import FetchError
from pipeline.meeting_names import parse_name, words
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import merge, slugify, unique_slug
from pipeline.waiting import Waiting

SOURCE = revize.PAGES
# How many boards' pages failing one after another stop the run.
PAGES_FAILED_IN_A_ROW = 3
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
    own = [m for m in detail["minutes"] if not revize.EXECUTIVE.search(f"{m['text']} {revize.file_name(m['url'])}")]
    row_own = [m for m in row["minutes"] if not revize.EXECUTIVE.search(f"{m['text']} {revize.file_name(m['url'])}")]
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


# A row's note saying its notice was posted again.
REPOSTED = re.compile(r"\b(?:re-?post(?:ed|ing)?|second\s+posting|posted\s+again|re-?notice[ds]?|new\s+posting)\b", re.I)


def note_kind(row: dict, body: str) -> str:
    """What kind of meeting a row's note says it is, without its status or a reposting ("Regular Meeting",
    "Joint Meeting", or "" for none)."""
    title = parse_name(f"{body} {row['note']}".strip(), [body], {})["title"]
    left = REPOSTED.sub(" ", words(title).replace(words(body), " "))
    return " ".join(w for w in re.sub(r"[()]", " ", left).split() if w not in ("meeting", "notice"))


def fold_reposted(rows: list[tuple[str, str, dict]]) -> tuple[list[tuple[str, str, dict]], int]:
    """A board's cancelled row and its notice posted again, the same day, are one meeting: the other row marked as
    a repost ("(SECOND POSTING)") or of the same kind (the same note, its status aside). It's recorded as the
    cancelled row's meeting (the earlier record, whose page address stays), from the repost's row, with the
    cancelled row's files as its links; the repost's own record is named in `reposted_as`, to be merged away. A
    cancelled row beside a meeting of another kind ("Joint Meeting" cancelled, "Regular Meeting" held) stays its
    own, cancelled. Returns the rows, and how many were folded."""
    by_day: dict[tuple[str, str], list[int]] = {}
    for i, (body, _, row) in enumerate(rows):
        by_day.setdefault((body, row["date"]), []).append(i)
    folded, out = set(), list(rows)
    for (body, _), indexes in by_day.items():
        cancelled = [i for i in indexes if row_info(rows[i][2], body)["status"] == "cancelled"]
        held = [i for i in indexes if i not in cancelled]
        for c in cancelled:
            gone = rows[c][2]
            match = next((h for h in held if h not in folded and (REPOSTED.search(rows[h][2]["note"])
                                                                  or note_kind(rows[h][2], body) == note_kind(gone, body))),
                         None)
            if match is None:
                continue
            repost = rows[match][2]
            keep = {**repost, "record": gone["record"], "reposted_as": repost["record"],
                    "links": repost["links"] + [{"url": x["url"], "text": x["text"]}
                                                for x in gone["agendas"] + gone["minutes"] + gone["links"]]}
            out[c] = (rows[match][0], rows[match][1], keep)
            folded.add(match)
    return [r for i, r in enumerate(out) if i not in folded], len(folded)


def read(job: Run) -> dict:
    client, now, stamp, store, previous = job.client, job.now, job.stamp, job.store, job.previous
    settings = job.settings
    today = now.date().isoformat()
    errors, waiting = [], Waiting()
    state = {"pages": {}, "rows": [], "read_pages": set(), "skipped": [], "folded": 0, "detail_count": 0,
             "details_waiting": 0, "listed": set(), "created": 0, "stopped": False}
    details_read = dict(previous.get("details_read", {}))
    details = dict(previous.get("details", {}))
    saver = revize.Saver(client, job.storage, SOURCE, stamp, settings.get("max_documents_per_run", 60),
                         previous.get("failed_files"))

    def status() -> dict:
        # What's kept of the detail pages: those of rows still listed, and of pages not read this run.
        on_pages = {r["record"] for _, _, r in state["rows"]}

        def kept(record: str) -> bool:
            meeting = store.get(meeting_id(record))
            return record in on_pages or bool(meeting and meeting.get("source_url") not in state["read_pages"])
        return {
            "updated_at": stamp,
            "pages": state["pages"],
            "rows_listed": len(state["rows"]),
            "rows_without_date": sum(p["undated"] for p in state["pages"].values()),
            # Rows not taken for a meeting: minutes and no agenda, of a year ("Combined 2026 Minutes") or dated ahead.
            "rows_skipped": state["skipped"],
            "rows_folded": state["folded"],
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
            # Each file that failed and is still listed, with its tries: one at revize.TRIES isn't asked for again.
            # (A run that stopped, or didn't read every page, keeps the tries of the files it didn't reach.)
            "failed_files": {**({u: t for u, t in previous.get("failed_files", {}).items() if u not in saver.seen}
                                if state["stopped"] or len(state["read_pages"]) < len(settings["boards"]) else {}),
                             **saver.failed_files()},
        }

    try:
        read_pages(job, state, errors)
        read_details(job, state, details, details_read, errors)
        rows, state["folded"] = fold_reposted([(b, u, with_detail(r, details.get(r["record"])))
                                               for b, u, r in state["rows"]])
        for body, url, row in rows:
            meeting, new = record_row(store, row, body, url, settings, stamp)
            state["created"] += new
            state["listed"].add(meeting["id"])
            state.setdefault("plans", []).append((meeting, row))
            if row.get("reposted_as"):
                merge_repost(store, meeting, meeting_id(row["reposted_as"]), stamp)
        # Upcoming meetings whose row is gone from a page read this run.
        for meeting in store.values():
            if (meeting.get("source") == SOURCE and meeting["date"] >= today and meeting["id"] not in state["listed"]
                    and meeting.get("source_url") in state["read_pages"] and meeting.get("listed", True)):
                merge(meeting, {"listed": False}, stamp, track=True)
        for meeting, row in sorted(state.get("plans", []), key=lambda p: (p[0]["date"], p[0]["id"]), reverse=True):
            revize.save_all(saver, meeting, row, settings, row["record"], errors, waiting, today)
    except revize.Stopped:
        # The site seems down: what was read, and each file's tries, are kept for the next run; the step fails.
        state["stopped"] = True
        job.save_store()
        save_status(job, status())
        raise
    except FetchError:
        # A refusal or a browser check: the meetings read are kept; the run stops.
        job.save_store()
        raise
    return status()


def merge_repost(store: dict, meeting: dict, repost_id: str, stamp: str) -> None:
    """A repost recorded as its own meeting before it was folded into the cancelled posting's (`meeting`): taken out,
    where nothing was saved for it; else kept, no longer listed, its documents where they are."""
    other = store.get(repost_id)
    if other is None or other is meeting:
        return
    if not (other.get("agendas") or other.get("minutes")):
        del store[repost_id]
    elif other.get("listed", True):
        merge(other, {"listed": False}, stamp, track=True)


def save_status(job: Run, status: dict) -> None:
    from pipeline.files import save_json
    from pipeline.meeting_store import meetings_dir
    save_json(meetings_dir(job.data_dir) / READER.status_file, status)


# Minutes of a year, not of a meeting: "Combined 2026 Minutes", "Annual Minutes".
YEARLY = re.compile(r"\b(?:combined|annual|yearly|year)\b", re.I)


def year_minutes(row: dict, today: str) -> bool:
    """Whether a row is minutes of a year or a time to come rather than of a meeting: minutes and no agenda, and
    dated ahead, or at a year's end, or labelled as a year's ("Combined 2026 Minutes", which a clerk dates
    December 31). Such a row is never a meeting, before its date or after."""
    if row["agendas"] or not row["minutes"]:
        return False
    labels = " ".join([row["note"]] + [f"{m['text']} {revize.file_name(m['url'])}" for m in row["minutes"]])
    return row["date"] > today or row["date"].endswith("-12-31") or bool(YEARLY.search(labels))


def read_pages(job: Run, state: dict, errors: list) -> None:
    """Read each board's page into state: its rows from `since`, as each page is read, and how it went. A page not
    read keeps what the last run knew of it (its rows, or that it was emptied)."""
    settings, previous, today = job.settings, job.previous, job.now.date().isoformat()
    since = str(settings["since"])
    before = previous.get("pages", {})
    failed_in_a_row = 0
    for body, url in board_pages(settings).items():
        try:
            page = job.client.get(url).text
        except FetchError as e:
            revize.stop_if_refused(e)
            errors.append(f"{body}: {e}")
            if body in before:
                state["pages"][body] = {**before[body], "unread": True}
            failed_in_a_row = failed_in_a_row + 1 if revize.transient(e) else 0
            if failed_in_a_row >= PAGES_FAILED_IN_A_ROW:
                # The site is down, not one page gone: the step fails, rather than spend its hours on retries. The
                # pages not reached keep what the last run knew of them.
                for other in settings["boards"]:
                    if other not in state["pages"] and other in before:
                        state["pages"][other] = {**before[other], "unread": True}
                raise revize.Stopped(f"{failed_in_a_row} boards' pages failed one after another, the last {e}") from None
            continue
        failed_in_a_row = 0
        found = revize.parse_rows(page, url)
        listed = [r for r in found["rows"] if r["date"] >= since]
        state["pages"][body] = {"url": url, "rows": len(found["rows"]), "undated": found["undated"],
                                "unanchored": found["unanchored"], "since": len(listed)}
        had = before.get(body, {})
        if not found["rows"] and (had.get("rows") or had.get("rows_before")):
            # A page that had rows and has none (a maintenance page, a new template): its meetings aren't taken for
            # gone, on this run or the next, until it lists rows again; the run warns.
            state["pages"][body].update(emptied=True, rows_before=had.get("rows_before") or had["rows"])
            continue
        state["read_pages"].add(url)
        for row in listed:
            if year_minutes(row, today):
                # Reported, kept as nothing.
                state["skipped"].append({"board": body, "date": row["date"], "note": row["note"],
                                         "minutes": [m["text"] for m in row["minutes"]]})
                continue
            state["rows"].append((body, url, row))


def read_details(job: Run, state: dict, details: dict, details_read: dict, errors: list) -> None:
    """Read the detail pages of the rows that are new or changed, then of recent meetings', up to the run's limit."""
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

    wanted = sorted((r for _, _, r in state["rows"] if r["detail"] and stale(r)), key=order)
    failed_in_a_row = 0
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
            failed_in_a_row = failed_in_a_row + 1 if revize.transient(e) else 0
            if failed_in_a_row >= PAGES_FAILED_IN_A_ROW:
                raise revize.Stopped(f"{failed_in_a_row} detail pages failed one after another, the last {e}") from None
            continue
        failed_in_a_row = 0
        details_read[row["record"]] = [signature(row), today.isoformat()]
        # Only a detail page that adds something is kept.
        if found["agendas"] or found["minutes"] or found["links"]:
            details[row["record"]] = found
        else:
            details.pop(row["record"], None)


def date_number(day: str) -> int:
    return datetime.fromisoformat(day).toordinal()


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
    for row in status.get("rows_skipped", []):
        found.append(f"{row['board']}: the row of {row['date']} ({row['note'] or 'no note'}) has minutes and no agenda, "
                     "and is a year's or dated ahead, so isn't taken for a meeting")
    return found


# No vendor: each town's pages are on its own address, known by their host (a network's vendor gate keeps one turn a
# host); Revize's shared file servers are taken a turn at as one (revize.FILES_GATE).
READER = Reader("revize_meetings", None, "The city website's agendas and minutes pages", delay=2.0,
                shared_pace=True, hidden=("details_read", "details", "pages", "failed_files"), warnings=warnings, failure=failure)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
