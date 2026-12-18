"""Collect every board's agendas and minutes from a town's repository on a Laserfiche public portal.

A town files its boards' agendas and minutes in its repository (see pipeline/laserfiche.py), and
the portal's search lists them. Meetings are recorded alongside the town's under data/meetings/,
as filed by [laserfiche_meetings] source_name, a meeting a board's day (its boards named in bodies
and body), so a meeting also on the town's calendar is shown once (pipeline/identity.py), with
these documents.

Each run searches for each of `names` (default "*Minutes*" and "*Agenda*"), the most recently
modified first, a page at a time (as many as the portal gives, up to 100), until it reaches entries
modified before the newest the last run saw, less two days: an entry filed, renamed, or given a new
file since. The first run reads back to a month before `since`. A run reads at most
max_pages_per_run pages (default 30) of each search; one cut short goes on from a little before where
it stopped on the next runs (backlog in meetings/laserfiche_status.json), until it reaches where it
was to stop: an entry modified in between moves to the top, so those not read yet only move down. Entries of meetings before `since` are left out,
and so are those of meetings more than a year ahead (a mistyped year). A name that says neither
agenda nor minutes isn't a meeting's document, and is left out too.

An entry whose name says agenda or minutes but gives no date, or no board in bodies, is kept
(skipped, for a year) and read again each run, so a board added to bodies takes in its entries filed
before; the boards those name are reported (unrecognized, for meetings from `since` on), and those
with no date (undated). An entry renamed so that it's another meeting's, or no meeting's, is moved
off the meeting it was.

Each meeting links its newest filed agenda and minutes at the portal's viewer (agenda_url,
minutes_url), which a reader's browser opens without signing in. Agendas are read before minutes, so
a meeting's time and status come from its agenda, not as a change to one first recorded from its
minutes. With download (the default), each is also saved, newest meeting first, until a run has
asked for max_documents_per_run (default 60) files: saved again when a newer one is filed (a revised
agenda) or the file is replaced, as a new version with the change in the meeting's history, if its
content differs. A cancelled meeting's agenda, an executive session's minutes, and a file that isn't
a PDF (by its extension) are linked, not saved. Where the portal gives no file (download = false, or
a browser check), the copy the town's own website posts is saved instead, if one of copies_from
(read once a run) links it (pipeline/laserfiche.py copies): Rockport's Agendas page has its agendas. A download that fails is tried on the next runs,
FILE_TRIES in all, and one the portal refuses (HTTP 401, 403, 429) stops the run's downloads.

With viewer_text (only with download = false), an entry neither the portal's download nor a copy gives is read
from the portal's viewer instead, as a reader's browser shows it: its page count, then each page's text, a request a
page, spaced as every request to the portal is (pipeline/laserfiche.py), and saved as a PDF of that text
(converted_from "laserfiche-text"), which is summarized as any saved document is. Its record is still the viewer's
address. An entry with no pages of the portal's own (an electronic file only), more than VIEWER_MAX_PAGES, or no text
on any page is linked only, and not read again while it's unchanged. The viewer's reads count toward
max_documents_per_run as files do.

A browser check (pipeline/http.py) is never worked around. One met by a search stops the run. One met
by a download stops the run's downloads: the meetings stay recorded, their agendas and minutes linked,
and no file is asked for again for BLOCKED_DAYS (downloads_blocked in the status file); then one is,
to see whether the portal still checks. One met by the viewer stops the run's viewer reads in the same way
(viewer_blocked in the status file). Rockport's portal (portal.laserfiche.com) checks every
download, so its table sets download = false. Requests to a portal are spaced across every town on
the machine (pipeline/http.py HostLimiter): many towns share one portal.

Usage:
    python -m pipeline.fetch_laserfiche_meetings [--town rockport-ma]
"""

from __future__ import annotations

import hashlib
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import dates, laserfiche, meeting_reader, revize
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import (add_document, merge, save_document, slugify,
                                    unique_slug)
from pipeline.filelist import title_for
from pipeline.http import BrowserCheck, FetchError, is_browser_check
from pipeline.waiting import Waiting

# How far back of the newest modified entry the last run saw a run lists from: one modified as the last run listed.
OVERLAP = timedelta(days=2)
# How far before `since` the first run lists from: an agenda is filed weeks before its meeting.
FIRST_RUN_BACK = timedelta(days=31)
# How far ahead a meeting may be: further is a mistyped year ("12-1-2062").
AHEAD = timedelta(days=366)
# How far before where a listing cut short stopped the next run goes on from: entries deleted since move the rest up.
RESUME_BACK = 10
# How long an entry that names no board, or no date, is kept to read again.
SKIPPED_FOR = timedelta(days=366)
# How long no file is asked for once a download met a browser check.
BLOCKED_DAYS = 30
# How many runs a file is asked for while its download fails.
FILE_TRIES = 3
# A refusal: the run asks for no more files.
REFUSED = (401, 403, 429)
KINDS = ("agenda", "minutes")


# ---- Listing ----------------------------------------------------------------------------

def list_entries(client, settings: dict, name: str, cutoff: str, max_pages: int, start: int = 0
                 ) -> tuple[list[dict], int, bool, int]:
    """A search's entries from `start` on, the most recently modified first, until those modified before `cutoff`;
    the pages read; whether it reached `cutoff` (or the search's end) within max_pages; and where it stopped. An
    entry the portal gives no date modified is listed whatever `cutoff` is."""
    found, pages = [], 0
    url = laserfiche.search_url(settings)
    while pages < max_pages:
        response = client.post_json(url, laserfiche.search_body(settings, name, start))
        pages += 1
        if is_browser_check(response):
            raise BrowserCheck(f"{url}: answered with a browser check", getattr(response, "status_code", None))
        try:
            page, returned, total = laserfiche.entries(response.json())
        except ValueError as e:
            raise FetchError(f"{url} ({laserfiche.query(name)}): {e}") from None
        found += [e for e in page if not e["modified"] or e["modified"] >= cutoff]
        start += returned
        if not returned or start >= total or any(e["modified"] and e["modified"] < cutoff for e in page):
            return found, pages, True, start
    return found, pages, False, start


def listing(client, settings: dict, name: str, cutoff: str, backlog: dict | None, max_pages: int
            ) -> tuple[list[dict], int, dict | None]:
    """A search's entries modified since `cutoff`, and those still to read from a listing cut short before
    (`backlog`: where it stopped, and where it was to stop), within max_pages; the pages read; and what's left
    to read on the next run, or None."""
    found, pages, complete, stopped = list_entries(client, settings, name, cutoff, max_pages)
    if not complete:
        # The newest are read; what's past them is read from here on the next runs, to where this run was to stop
        # (or where the listing cut short before was).
        return found, pages, {"offset": stopped, "cutoff": backlog["cutoff"] if backlog else cutoff}
    if not backlog:
        return found, pages, None
    if pages >= max_pages:
        return found, pages, backlog
    # From a little before where it stopped. An entry modified since moves to the top, so those not read yet can only
    # have moved further down; an entry deleted moves them up one.
    more, read, complete, stopped = list_entries(client, settings, name, backlog["cutoff"], max_pages - pages,
                                                 start=max(0, backlog["offset"] - RESUME_BACK))
    return found + more, pages + read, None if complete else {"offset": stopped, "cutoff": backlog["cutoff"]}


# ---- Meetings ---------------------------------------------------------------------------

def base_id(found: dict) -> str:
    return f"{laserfiche.SOURCE}-{found['date']}-{slugify(found['body'])}"


def new_meeting(store: dict, meeting_id: str, found: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": meeting_id,
        "source": laserfiche.SOURCE,
        "source_url": laserfiche.page_url(settings),
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{found['date']}-{slugify(found['body'])}", store),
        "date": found["date"],
        "body": found["body"],
        "start_time": None,
        "end_time": None,
        "status": "scheduled",
        "entries": {},
    }
    store[meeting_id] = meeting
    return meeting


def agenda_time(meeting: dict) -> str | None:
    """The start time the meeting's newest agenda gives."""
    agenda = newest(meeting, "agenda")
    return meeting["entries"][agenda]["start_time"] if agenda else None


def meeting_for(store: dict, found: dict, settings: dict, stamp: str) -> dict:
    """The meeting an entry is of: the board's that day, or, for an agenda giving another time than the day's
    agenda gives, and not saying it replaces it (revised), a meeting of its own that day (its id ends in the
    time); a document giving the time of one of the day's meetings is that one's."""
    first = base_id(found)
    day = [m for m in store.values() if m.get("source") == laserfiche.SOURCE and m["id"].startswith(first)
           and m["date"] == found["date"] and m["body"] == found["body"]]
    time = found["start_time"]
    if time:
        same = next((m for m in day if agenda_time(m) == time), None)
        if same:
            return same
    base = store.get(first)
    if base is None:
        return new_meeting(store, first, found, settings, stamp)
    other = agenda_time(base)
    if found["kind"] == "agenda" and time and other and other != time and not found["revised"]:
        meeting_id = f"{first}-{time.replace(':', '')}"
        return store.get(meeting_id) or new_meeting(store, meeting_id, found, settings, stamp)
    return base


def newest(meeting: dict, kind: str) -> str | None:
    """The id of the meeting's newest filed entry of a kind (the higher id, of two filed at once); an executive
    session's minutes aren't the meeting's."""
    found = [(e["created"], int(i), i) for i, e in meeting.get("entries", {}).items()
             if e["kind"] == kind and not e.get("executive")]
    return max(found)[2] if found else None


def refresh(meeting: dict, settings: dict, stamp: str) -> None:
    """The meeting's fields from its entries: its newest agenda's time, status and link, its newest minutes'
    link, and its executive sessions' minutes as links. A meeting given its first agenda takes its time and
    status from it as first read, not as a change; one left with no entries is no longer listed."""
    entries = meeting["entries"]
    if not entries:
        merge(meeting, {"listed": False}, stamp, track=True)
        return
    agenda, minutes = newest(meeting, "agenda"), newest(meeting, "minutes")
    special = any(e["special"] for e in entries.values())
    named = agenda or minutes or max(entries, key=lambda i: (entries[i]["created"], int(i)))
    fields = {"special": special, "title": title_for(meeting["body"], special), "posted_title": entries[named]["name"],
              "listed": True}
    if agenda:
        url = laserfiche.viewer_url(settings, agenda)
        fields.update(status=entries[agenda]["status"] or "scheduled", agenda_url=url, documents_url=url)
        if entries[agenda]["start_time"]:
            fields["start_time"] = entries[agenda]["start_time"]
        if not meeting.get("agenda_url"):
            # Its first agenda: what the meeting is, as first read, not a change to one known from its minutes.
            meeting.update(status=fields["status"], start_time=fields.get("start_time", meeting.get("start_time")))
    elif meeting.get("agenda_url"):
        fields.update(agenda_url=None, documents_url=None)
    if minutes:
        fields["minutes_url"] = laserfiche.viewer_url(settings, minutes)
    elif meeting.get("minutes_url"):
        fields["minutes_url"] = None
    executive = sorted((i for i, e in entries.items() if e.get("executive")), key=int)
    if executive or meeting.get("links"):
        fields["links"] = [{"url": laserfiche.viewer_url(settings, i), "text": entries[i]["name"]} for i in executive]
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp


def holding(store: dict, entry_id: str) -> dict | None:
    """The meeting an entry was recorded with, if any."""
    return next((m for m in store.values() if m.get("source") == laserfiche.SOURCE and entry_id in m.get("entries", {})),
                None)


def record(store: dict, found: dict, entry: dict, settings: dict, stamp: str) -> tuple[dict, bool]:
    """Record an entry with its meeting, moving it off another it was recorded with. Returns the meeting, and
    whether it's new."""
    was = holding(store, entry["id"])
    before = set(store)
    meeting = meeting_for(store, found, settings, stamp)
    created = meeting["id"] not in before
    previous = meeting["entries"].get(entry["id"], {})
    meeting["entries"][entry["id"]] = {
        "kind": found["kind"], "name": entry["name"], "created": entry["created"], "modified": entry["modified"],
        "extension": entry["extension"], **({"pages": entry["pages"]} if "pages" in entry else {}),
        "special": found["special"], "start_time": found["start_time"],
        "status": found["status"], "executive": found["executive"],
        # Tries at a file that failed to download, kept while the entry is unchanged.
        **({"tries": previous["tries"]} if previous.get("tries") and previous.get("modified") == entry["modified"] else {}),
    }
    if was is not None and was is not meeting:
        del was["entries"][entry["id"]]
        refresh(was, settings, stamp)
    refresh(meeting, settings, stamp)
    return meeting, created


def forget(store: dict, entry_id: str, settings: dict, stamp: str) -> None:
    """An entry renamed so that it's no meeting's (no date, kind or board, before `since`): off its meeting."""
    was = holding(store, entry_id)
    if was is not None:
        del was["entries"][entry_id]
        refresh(was, settings, stamp)


# ---- Saving -----------------------------------------------------------------------------

def to_save(meeting: dict, kind: str) -> str | None:
    """The entry of a kind to save for a meeting: its newest filed, unless it's saved as it is (the same entry,
    not modified since), it isn't a PDF, its download has failed FILE_TRIES times, or it's a cancelled meeting's
    agenda."""
    if kind == "agenda" and meeting.get("status") == "cancelled":
        return None
    wanted = newest(meeting, kind)
    if not wanted:
        return None
    entry = meeting["entries"][wanted]
    if entry.get("extension", "pdf") != "pdf" or entry.get("tries", 0) >= FILE_TRIES:
        return None
    saved = meeting.get("agendas" if kind == "agenda" else "minutes", [])
    if any(d.get("entry_id") == wanted and d.get("entry_modified") == entry["modified"] for d in saved):
        return None
    return wanted


def save_file(client, meeting: dict, kind: str, entry_id: str, storage, settings: dict, stamp: str,
              counts: dict, copy: str | None = None) -> None:
    """Save an entry's file as the meeting's newest of its kind, adding to `counts`: the portal's, or its copy on the
    town's website (`copy`, an address there)."""
    field = "agendas" if kind == "agenda" else "minutes"
    url = copy or laserfiche.file_url(settings, entry_id)
    response = client.get(url)
    if is_browser_check(response):
        raise BrowserCheck(f"{url}: answered with a browser check", getattr(response, "status_code", None))
    content = response.content
    entry = meeting["entries"][entry_id]
    if not content.startswith(b"%PDF"):
        raise FetchError(f"{url} ({entry['name']}): not a PDF")
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    sha = hashlib.sha256(content).hexdigest()
    if latest and latest["sha256"] == sha:
        # Filed again, or modified, with the same content: remember it, so it isn't downloaded again.
        latest.update(entry_id=entry_id, entry_modified=entry["modified"], source_url=copy or laserfiche.viewer_url(settings, entry_id))
        return
    doc_id = f"{laserfiche.SOURCE}-{entry_id}-{sha[:8]}"
    doc = save_document(storage, field, doc_id, content, stamp, sha, entry_id=entry_id, entry_modified=entry["modified"],
                        title=entry["name"], source_url=copy or laserfiche.viewer_url(settings, entry_id),
                        original_filename=f"{entry['name']}.pdf", posted=entry["created"],
                        posted_by=settings["source_name"],
                        posted_on=f"the {settings['source_name']} {'website' if copy else 'Laserfiche portal'}",
                        **({"copy_of": laserfiche.viewer_url(settings, entry_id)} if copy else {}))
    counts["changed" if add_document(meeting, field, kind, doc, stamp) else "added"] += 1


def viewer_requests(entry: dict) -> int:
    """The viewer's requests reading an entry takes: a page each, and its page count where the listing gave none."""
    pages = entry.get("pages")
    return 1 + laserfiche.VIEWER_MAX_PAGES if pages is None else pages if 0 < pages <= laserfiche.VIEWER_MAX_PAGES else 0


def save_viewer_text(client, meeting: dict, kind: str, entry_id: str, storage, settings: dict, stamp: str,
                     counts: dict) -> str | None:
    """Save an entry as the text its portal's viewer shows, a PDF of it with a page for each of the entry's, as the
    meeting's newest of its kind, adding to `counts`. Returns why there's nothing to save that way, for an entry that's
    then linked only and not asked for again while it's unchanged (no pages of the portal's own, more than
    VIEWER_MAX_PAGES, no text, or a PDF that can't be made of it), or None. Its pages are the listing's, where it gave
    them, else the viewer's. BrowserCheck for a check met; FetchError for an answer that isn't the viewer's."""
    from pipeline import wordfile
    entry = meeting["entries"][entry_id]

    def ask(path: str, body: dict) -> dict:
        url = laserfiche.service_url(settings, path)
        response = client.post_json(url, body)
        if is_browser_check(response):
            raise BrowserCheck(f"{url}: answered with a browser check", getattr(response, "status_code", None))
        try:
            return response.json()
        except ValueError:
            raise FetchError(f"{url} ({entry['name']}): not the viewer's answer") from None

    def linked_only(why: str) -> str:
        entry["tries"] = FILE_TRIES   # until the entry changes
        return why

    try:
        pages = entry.get("pages")
        if pages is None:
            pages = laserfiche.page_count(ask(laserfiche.DOCUMENT_INFO, laserfiche.document_info_body(settings, entry_id)))
            entry["pages"] = pages   # so save_documents can give the run back what the entry didn't take
        if not pages:
            return linked_only("no pages in the viewer (an electronic file only)")
        if pages > laserfiche.VIEWER_MAX_PAGES:
            return linked_only(f"{pages} pages, over the {laserfiche.VIEWER_MAX_PAGES} read from the viewer")
        texts = [laserfiche.page_text(ask(laserfiche.PAGE_TEXT, laserfiche.page_text_body(settings, entry_id, page)))
                 for page in range(1, pages + 1)]
    except ValueError as e:
        raise FetchError(f"{laserfiche.viewer_url(settings, entry_id)} ({entry['name']}): {e}") from None
    if not any(t.strip() for t in texts):
        return linked_only("no text on its pages in the viewer")
    try:
        # A page of the PDF for each of the entry's, so a decision's page is the original's; one with no text says so.
        content = wordfile.text_pdf([t if t.strip() else laserfiche.NO_TEXT for t in texts],
                                    "Publick (from the text a Laserfiche portal's viewer shows)", pages=True)
    except Exception as e:  # one entry's text must not stop the run's others
        return linked_only(f"its text couldn't be made a PDF ({e})")
    field = "agendas" if kind == "agenda" else "minutes"
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    sha = hashlib.sha256(content).hexdigest()
    viewer = laserfiche.viewer_url(settings, entry_id)
    if wordfile.unchanged(latest, content, "laserfiche-text", storage, field):
        # The same text filed again, or renamed: remember it, so it isn't read again.
        latest.update(entry_id=entry_id, entry_modified=entry["modified"], source_url=viewer)
        return None
    doc = save_document(storage, field, f"{laserfiche.SOURCE}-{entry_id}-{sha[:8]}", content, stamp, sha,
                        entry_id=entry_id, entry_modified=entry["modified"], title=entry["name"], source_url=viewer,
                        original_filename=None, converted_from="laserfiche-text", posted=entry["created"],
                        posted_by=settings["source_name"], posted_on=f"the {settings['source_name']} Laserfiche portal",
                        pages_without_text=sum(1 for t in texts if not t.strip()))
    counts["changed" if add_document(meeting, field, kind, doc, stamp) else "added"] += 1
    return None


def read_copies(client, settings: dict, errors: list) -> dict | None:
    """The copies the town's pages (copies_from) link, or None for a town with none. A page that can't be read, or that
    answers with a browser check, gives none, and is reported."""
    if not settings.get("copies_from"):
        return None
    found = {"names": {}, "meetings": {}}
    for url in settings["copies_from"]:
        try:
            page = laserfiche.copies(client.get(url).text, url)
        except FetchError as e:   # a browser check (BrowserCheck) too: never worked around
            errors.append(f"{url}: {e}; its copies aren't read this run")
            continue
        for name, link in page["names"].items():
            found["names"].setdefault(name, link)
        for key, links in page["meetings"].items():
            found["meetings"].setdefault(key, [])
            found["meetings"][key] += [link for link in links if link not in found["meetings"][key]]
    return found


def save_documents(client, store: dict, storage, settings: dict, stamp: str, today: date,
                   blocked: dict | None, errors: list, copies: dict | None = None,
                   viewer_blocked: dict | None = None,
                   tries: revize.Tries | None = None) -> tuple[dict, Waiting, dict | None, dict | None]:
    """Save the meetings' agendas and minutes not saved yet, newest meeting first, up to max_documents_per_run
    files asked for: from the portal, unless download = false or it answered a download with a browser check, and
    otherwise from their copies on the town's website (copies), where it has them, or else from the portal's viewer
    (viewer_text, unless it answered with a browser check: viewer_blocked); one without any is linked only. Returns the
    counts, what's left, and the browser checks met, the download's and the viewer's, if any was. A download that
    fails is kept in `tries` (revize.Tries), as given up on its FILE_TRIES-th failure."""
    counts, waiting = {"added": 0, "changed": 0}, Waiting()
    tries = tries if tries is not None else revize.Tries({}, today.isoformat())
    limit, asked, refused, copies_refused, viewer_refused = settings.get("max_documents_per_run", 60), 0, False, False, False
    portal = settings.get("download", True)
    viewer = bool(settings.get("viewer_text")) and not portal
    # The viewer's requests left this run (viewer_requests_per_run), and why entries it was asked for are linked only.
    budget = settings.get("viewer_requests_per_run", laserfiche.VIEWER_REQUESTS_PER_RUN)
    linked = {}
    meetings = sorted((m for m in store.values() if m.get("source") == laserfiche.SOURCE and m["date"] >= str(settings["since"])
                       and m.get("listed", True)), key=lambda m: (m["date"], m["id"]), reverse=True)
    for meeting in meetings:
        for kind in KINDS:
            entry_id = to_save(meeting, kind)
            if not entry_id:
                continue
            from_portal = portal and not blocked
            copy = None if from_portal or copies is None else laserfiche.copy_of(meeting["entries"][entry_id]["name"], copies)
            from_viewer = not (from_portal or copy) and viewer and not viewer_blocked
            if not (from_portal or copy or from_viewer):
                continue   # linked only
            if (refused if from_portal else viewer_refused if from_viewer else copies_refused) or asked >= limit:
                waiting.add(meeting["date"])
                continue
            asked += 1
            if from_viewer:
                needs = viewer_requests(meeting["entries"][entry_id])
                if needs > budget:
                    # Waits for the next run, as one past the run's limit does; so does every later one this run.
                    asked -= 1
                    viewer_refused = True
                    errors.append("the viewer's requests this run are spent (viewer_requests_per_run); the rest wait")
                    waiting.add(meeting["date"])
                    continue
                budget -= needs
                counted = meeting["entries"][entry_id].get("pages") is None
                try:
                    why = save_viewer_text(client, meeting, kind, entry_id, storage, settings, stamp, counts)
                    if why:
                        linked[entry_id] = why
                    else:
                        tries.worked(laserfiche.viewer_url(settings, entry_id))
                    # An entry whose pages weren't known was given the most it could take; with its pages known now,
                    # what it didn't take is the run's again. (Not after a failed request: how many were made isn't.)
                    budget += needs - (counted + viewer_requests(meeting["entries"][entry_id]))
                except BrowserCheck as e:
                    until = (today + timedelta(days=BLOCKED_DAYS)).isoformat()
                    viewer_blocked = {"at": stamp, "url": laserfiche.viewer_url(settings, entry_id), "until": until}
                    errors.append(f"{e}: never worked around; the agendas and minutes are linked, and the viewer isn't "
                                  f"read before {until}")
                    waiting.add(meeting["date"])
                except FetchError as e:
                    errors.append(str(e))
                    entry = meeting["entries"][entry_id]
                    entry["tries"] = entry.get("tries", 0) + 1
                    tries.failed(laserfiche.viewer_url(settings, entry_id), e, final=entry["tries"] >= FILE_TRIES)
                    if e.status in REFUSED:
                        viewer_refused = True
                        waiting.add(meeting["date"])
                continue
            try:
                save_file(client, meeting, kind, entry_id, storage, settings, stamp, counts, copy)
                tries.worked(copy or laserfiche.file_url(settings, entry_id))
            except BrowserCheck as e:
                if copy:
                    copies_refused = True
                    errors.append(f"{e}: never worked around; the town's copies aren't read again this run")
                else:
                    until = (today + timedelta(days=BLOCKED_DAYS)).isoformat()
                    blocked = {"at": stamp, "url": laserfiche.file_url(settings, entry_id), "until": until}
                    errors.append(f"{e}: never worked around; the agendas and minutes are linked, or saved from the "
                                  f"town's copies, and no file is asked for before {until} (set download = false if "
                                  "the portal always checks)")
                waiting.add(meeting["date"])
            except FetchError as e:
                errors.append(str(e))
                entry = meeting["entries"][entry_id]
                entry["tries"] = entry.get("tries", 0) + 1
                tries.failed(copy or laserfiche.file_url(settings, entry_id), e, final=entry["tries"] >= FILE_TRIES)
                if e.status in REFUSED:
                    # Asked again on the next run, not now.
                    if copy:
                        copies_refused = True
                    else:
                        refused = True
                    waiting.add(meeting["date"])
    if linked:
        counts["viewer_linked_only"] = linked
    return counts, waiting, blocked, viewer_blocked


# ---- The run ----------------------------------------------------------------------------

def read(job: Run) -> dict:
    client, now, stamp, store = job.client, job.now, job.stamp, job.store
    previous = job.previous
    today = now.date()
    settings = job.settings
    since = str(settings["since"])
    latest_day = (today + AHEAD).isoformat()

    seen = previous.get("newest_modified")
    cutoff = ((datetime.fromisoformat(seen) - OVERLAP).isoformat() if seen
              else (date.fromisoformat(since) - FIRST_RUN_BACK).isoformat())
    max_pages = settings.get("max_pages_per_run", 30)
    listed, pages, backlog, errors = [], 0, {}, []
    for name in settings.get("names", list(laserfiche.NAMES)):
        found, read, left = listing(client, settings, name, cutoff, previous.get("backlog", {}).get(name), max_pages)
        listed += found
        pages += read
        if left:
            backlog[name] = left
            errors.append(f"{laserfiche.query(name)}: {read} pages read, the most a run reads (max_pages_per_run); "
                          f"the rest, back to {left['cutoff'][:10]}, on the next runs")
    undated_entries = sum(1 for e in listed if not e["modified"])
    if undated_entries:
        errors.append(f"{undated_entries} entries listed with no date modified, read every run")

    # Entries not taken before (no date or no board), read again with this run's: a board added to bodies takes
    # in its entries filed before. Those modified more than a year ago are let go.
    year_ago = (now - SKIPPED_FOR).replace(tzinfo=None).isoformat()
    skipped = {i: e for i, e in previous.get("skipped", {}).items() if (e.get("modified") or e.get("created") or "") >= year_ago}
    entries = {**skipped, **{e["id"]: e for e in listed}}
    parsed = {}
    for entry in entries.values():
        found = laserfiche.parse_entry(entry, settings)
        if found is None:
            forget(store, entry["id"], settings, stamp)
            name = laserfiche.plain(entry["name"])
            if laserfiche.kind_of(name) and not laserfiche.excluded(name, settings):
                skipped[entry["id"]] = entry
            else:
                skipped.pop(entry["id"], None)
            continue
        skipped.pop(entry["id"], None)
        if since <= found["date"] <= latest_day:
            parsed[entry["id"]] = (found, entry)
        else:
            forget(store, entry["id"], settings, stamp)

    # Agendas first, oldest filed first: a meeting's time and status are its agenda's as first read, and its newest
    # filed is linked.
    created, touched = 0, {}
    for found, entry in sorted(parsed.values(), key=lambda p: (p[0]["kind"] != "agenda", p[1]["created"], int(p[1]["id"]))):
        meeting, new = record(store, found, entry, settings, stamp)
        created += new
        touched[meeting["id"]] = meeting

    blocked = previous.get("downloads_blocked")
    if blocked and today.isoformat() >= blocked["until"]:
        blocked = None   # long enough: one file is asked for, to see whether the portal still checks
    viewer_blocked = previous.get("viewer_blocked")
    if viewer_blocked and today.isoformat() >= viewer_blocked["until"]:
        viewer_blocked = None   # likewise: one entry is read from the viewer, to see whether it still checks
    counts, waiting = {"added": 0, "changed": 0}, Waiting()
    tries = revize.Tries(previous.get("failed_files"), today.isoformat())
    errors += tries.notes
    # The town's copies, read once a run where it has them: what the portal doesn't give is saved from them.
    copies = read_copies(client, settings, errors)
    from_viewer = settings.get("viewer_text") and not settings.get("download", True) and not viewer_blocked
    if (settings.get("download", True) and not blocked) or copies is not None or from_viewer:
        counts, waiting, blocked, viewer_blocked = save_documents(client, store, job.storage, settings, stamp, today,
                                                                  blocked, errors, copies, viewer_blocked, tries)

    unrecognized, undated = set(), set()
    for entry in skipped.values():
        name = laserfiche.plain(entry["name"])
        day = dates.find_date(name)
        if day is None:
            undated.add(entry["name"])
        elif day.isoformat() >= since:
            unrecognized.add(laserfiche.board_words(name))
    status = {
        "updated_at": stamp,
        # The most recent modification listed: the next run lists from two days before it.
        "newest_modified": max((e["modified"] for e in listed if e["modified"]), default=seen),
        "entries_listed": len(listed),
        "pages_read": pages,
        "meetings_created": created,
        "meetings_listed": len(touched),
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        # The entries the viewer was asked for that are linked only, and why (no pages, too many, no text).
        **({"viewer_linked_only": counts["viewer_linked_only"]} if counts.get("viewer_linked_only") else {}),
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # The boards named by entries of meetings from `since` on that bodies doesn't name (nor is there a body).
        **new_names("unrecognized", unrecognized, previous),
        # Agendas and minutes whose names give no date.
        "undated": sorted(undated),
        "downloads_blocked": blocked,
        "viewer_blocked": viewer_blocked,
        "errors": errors,
        # Each file that failed, with its tries (revize.Tries): the run record reports those given up.
        "failed_files": tries.kept(),
        # Listings cut short by max_pages_per_run: where each stopped, and where it was to stop.
        "backlog": backlog,
        # Entries whose names give no date or no board, read again each run.
        "skipped": skipped,
    }
    return status


READER = Reader("laserfiche_meetings", "laserfiche", "The town's Laserfiche repository", delay=2.0,
                timeout=90.0, shared_pace=True, hidden=("skipped", "failed_files"),
                unplaced=("new_unrecognized", "No listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
