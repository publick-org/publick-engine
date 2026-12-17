"""Collect a city's meetings, agendas and minutes from its Revize website's "Agendas & Minutes" pages.

Each board posts its meetings on a page of its own, read by the "agendas_minutes" module's rows
(pipeline/revize.py). [revize_meetings] boards maps each board to its page, as an address on the site
(relative to site_url, or whole): Quincy's "Planning Board" = "government/agendas___minutes/planning_board.php".
`index` names the site's own lists of the boards' pages (Quincy's "government/agendas___minutes/index.php"): each
run reads them, and every board's page they link (in their text, or their menu of the section's pages, and in the
lists they link in turn: Quincy's City Council committees) that `boards` doesn't name is read too, named as the list
or its page names it (revize.find_boards()), kept under that name, and warned of once (boards_found). A committee on a
body's own list (one named for the body that links the body's own page) is named as that body's: Quincy's council
list, linked as "City Council" and linking the council's page, makes its "Finance Committee" the "City Council Finance
Committee" (revize.on_list()). A page each list
links is looked at once (whether it carries the module), and a page that isn't a board's again a month on, up to
max_index_checks_per_run (default 60) a run; what each is, is kept in the status (index_pages). skip_pages leaves a
page out; a page found under a name `boards` gives another page isn't read, and is reported. A list that can't be read
drops none of the boards found on it before. A row two pages list (one record) is the first page's, `boards` first.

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
    """Each board's page the config names, as a whole address."""
    root = revize.site_root(settings["site_url"])
    return {body: urljoin(root, path.strip()) for body, path in settings.get("boards", {}).items()}


def pages_of(settings: dict, key: str) -> list[str]:
    """The pages a list of the config names (index, skip_pages), as whole addresses."""
    root = revize.site_root(settings["site_url"])
    return [urljoin(root, str(path).strip()) for path in settings.get(key, [])]


def read_index(job: Run, state: dict, errors: list, tries: revize.Tries, known: dict) -> dict[str, str]:
    """The boards' pages the site's lists (`index`) link that the config doesn't name: {board: page}, each named as the
    list or the page names it (revize.find_boards()), and kept under that name from then on. A page in skip_pages
    isn't read, nor a page whose name is a board's in `boards` (reported). A list's page fails as a board's does
    (revize.Tries, and three one after another that say the site is down stop the run). A page a list links fails
    alone: a refusal, a browser check or an error there is noted, never stops the run, and the page isn't asked for
    again for a month (revize.find_boards())."""
    settings = job.settings
    indexes = pages_of(settings, "index")
    if not indexes:
        return {}
    today = job.now.date().isoformat()
    streak = revize.Streak("lists' and boards' pages", tries)

    def fetch(url: str, listed: bool) -> str | None:
        if url not in indexes:
            try:
                return job.client.get(url).text
            except FetchError as e:
                errors.append(f"{url}, linked from the site's list of boards: {e}")
                # Gone or refused: not asked again for a month; a failure that may pass: asked again next run.
                return None if revize.transient(e) and not revize.refused(e) else ""
        tries.seen(url)
        if tries.given_up(url):
            if url in indexes:
                errors.append(f"{url} failed on {revize.TRIES} runs; asked again on {tries.again_on(url)}")
            return None
        try:
            page = job.client.get(url).text
        except FetchError as e:
            revize.stop_if_refused(e)
            errors.append(str(e))
            retrying = tries.retrying(url)
            tries.failed(url, e, file=False)
            streak.failed(e, retrying)
            return None
        streak.worked()
        tries.worked(url)
        return page

    before = {u: e["name"] for u, e in known.items() if e["kind"] == "board"}
    found = revize.find_boards(fetch, indexes, settings["site_url"], known, today,
                               settings.get("max_index_checks_per_run", 60), job.config.get("town", {}).get("name", ""))
    state["index_waiting"] = found["waiting"]
    configured = board_pages(settings)
    skipped = set(pages_of(settings, "skip_pages")) | set(configured.values())
    boards = {}
    own = revize.own_lists(known)
    for url in found["boards"]:
        # The name it was first found by, kept: a heading edited later doesn't move its meetings to another board. On
        # a body's own list, it's that body's ("Finance Committee" on the City Council's: revize.on_list()).
        known[url]["name"] = before.get(url) or known[url]["name"]
        name = revize.listed_name(known[url], own)
        if url in skipped:
            continue
        if name in configured or name in boards:
            errors.append(f"{url}: a board's page named {name!r}, as another page's board is; not read. Name it in "
                          "[revize_meetings] boards, or leave it out with skip_pages.")
            continue
        boards[name] = url
    return boards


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
    # What the last run kept, each table's entries checked: one of the wrong kind (a file edited by hand, an earlier
    # version's) is dropped and noted, and what it saved is asked for again, rather than stop every run.
    details_read = revize.kept_table(previous, "details_read", read_entry, errors)
    details = revize.kept_table(previous, "details", detail_entry, errors)
    before_pages = revize.kept_table(previous, "pages", page_entry, errors)
    found_before = revize.kept_table(previous, "boards_found", lambda v: isinstance(v, str), errors)
    tries = revize.Tries(previous.get("failed_files"), today)
    errors += tries.notes
    known = revize.known_pages(previous.get("index_pages"), errors)
    saver = revize.Saver(client, job.storage, SOURCE, stamp, settings.get("max_documents_per_run", 60), tries)
    state.update(boards=board_pages(settings), found={}, index_waiting=0, twice=0, known=known)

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
                n for n in revize.kept_list(previous, "rows_skipped") if isinstance(n, str)]}),
            # The rows a page lists that an earlier page listed too (one record, two pages): the first page's.
            "rows_listed_twice": state["twice"],
            # The boards' pages found on the site's lists (index), read as the boards named here, and those new.
            "boards_found": state["found"],
            "new_boards_found": sorted(set(state["found"]) - set(found_before)),
            "index_pages_waiting": state["index_waiting"],
            "index_pages": known,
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
            state["found"] = read_index(job, state, errors, tries, known)
            state["boards"].update(state["found"])
            read_pages(job, state, errors, tries, before_pages)
        finally:
            # The rows of the pages read are recorded, whether or not the rest could be, and the pages not reached
            # (a stop, a refusal) keep what the last run knew of them.
            record()
            for body in set(state["boards"]) | set(found_before):
                if body not in state["pages"] and body in before_pages:
                    state["pages"][body] = {**before_pages[body], "unread": True}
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


def read_entry(entry) -> bool:
    """A detail page's entry in details_read: [the row's signature, the day it was read]."""
    return (isinstance(entry, list) and len(entry) == 2 and all(isinstance(x, str) for x in entry))


def detail_entry(entry) -> bool:
    """A detail page's findings in details (revize.parse_detail())."""
    def files(value) -> bool:
        return isinstance(value, list) and all(isinstance(x, dict) and isinstance(x.get("url"), str)
                                               and isinstance(x.get("text"), str) for x in value)
    return (isinstance(entry, dict) and all(files(entry.get(k)) for k in ("agendas", "minutes", "links"))
            and all(isinstance(a.get("revision"), int) for a in entry["agendas"]))


def page_entry(entry) -> bool:
    """A board's page's entry in pages: its url and counts."""
    return (isinstance(entry, dict) and isinstance(entry.get("url"), str)
            and all(isinstance(entry.get(k, 0), int) and not isinstance(entry.get(k, 0), bool)
                    for k in ("rows", "rows_before", "emptied_runs", "undated", "unanchored", "since")))


def read_pages(job: Run, state: dict, errors: list, tries: revize.Tries, before: dict) -> None:
    """Read each board's page into state: its rows from `since`, as each page is read, and how it went. A page not
    read keeps what the last run knew of it (its rows, or that it was emptied). A page that fails has its tries counted
    as a file's are (revize.Tries): given up after three runs, and tried again a week on, whatever it answered; while
    it's given up, every run reports it."""
    since = str(job.settings["since"])
    streak = revize.Streak("boards' pages", tries)
    records = set()
    for body, url in state["boards"].items():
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
            if body in state["found"]:
                # A found page that no longer carries the module: not a board's page now, and looked at again later.
                url_entry = state["known"].get(url)
                if url_entry:
                    url_entry.update(kind="other", checked=job.now.date().isoformat())
        state["read_pages"].add(url)
        for row in listed:
            if row["record"] in records and body in state["found"]:
                # A row an earlier page listed, on a page found on the site's lists (a page of every board's rows):
                # the earlier page's. A page the config names records its rows as it always has.
                state["twice"] += 1
                continue
            records.add(row["record"])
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
    streak = revize.Streak("detail pages", tries)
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
    found = status.get("boards_found") if isinstance(status.get("boards_found"), dict) else {}
    for body, url in {**board_pages(settings), **found}.items():
        page, entry = status["pages"].get(body, {}), status.get("failed_files", {}).get(url) or {}
        name = f"{settings['source_name']}: {body}"
        if entry.get("tries", 0) >= revize.TRIES:
            note_failed_source(READER.table, name, FetchError(url, entry.get("status"), entry.get("kind") or "reader_error"))
            print(f"::error::{body}: {url} has failed on {revize.TRIES} runs and is given up until a week after its last try")
        elif page.get("emptied") and page.get("emptied_runs", 1) > 1:
            note_failed_source(READER.table, name, kind="reader_error")
            print(f"::error::{body}: {url} has listed no meetings for {page['emptied_runs']} runs, where it listed some "
                  "before: has the page's template changed?")
        elif page.get("never_listed") and body not in found:
            # (A page found on the lists that lost its list is dropped on the next run, not alerted.)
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
    for name in status.get("new_boards_found", []):
        found.append(f"{name}: a board's page the site's list of boards links ({status['boards_found'][name]}), read "
                     "from now on. Name it in [revize_meetings] boards to name its board otherwise, or leave it out "
                     "with skip_pages.")
    if status.get("index_pages_waiting"):
        found.append(f"{status['index_pages_waiting']} pages the site's lists of boards link are left to look at on "
                     "the next run (max_index_checks_per_run).")
    return found


# No vendor: each town's pages are on its own address, known by their host (a network's vendor gate keeps one turn a
# host); Revize's shared file servers are taken a turn at as one (revize.FILES_GATE).
READER = Reader("revize_meetings", None, "The city website's agendas and minutes pages", delay=2.0,
                shared_pace=True, hidden=("details_read", "details", "pages", "failed_files", "index_pages"),
                warnings=warnings, failure=failure,
                checks=checks)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
