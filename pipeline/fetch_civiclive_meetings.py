"""Collect every board's agendas and minutes from a city's CivicLive website.

A city's CivicLive website lists its boards on one page ([civiclive_meetings] index_url), each board's page
holding a library of its meeting notices, agendas and minutes, a folder a year (see pipeline/civiclive.py).
Meetings are recorded alongside the town's under data/meetings/, as posted by source_name, a meeting a board's
day, so a meeting also on another of the town's listings is shown once (pipeline/identity.py), with these
documents.

Each run reads the list of boards (one request), leaving out the pages in `exclude`, which aren't a board's. For
each board, it needs the library's folder and settings, which its page's script gives, and the library's folders
of years, which the service gives for its top folder: these are kept in the status file (libraries) and read
again after CACHE_DAYS (a page and a request), or sooner once a request with them fails. Then it asks the service
for the folders of this year's and, until RECENT_YEAR_DAYS into a year, last year's files, and for each folder
in them one level down; once the libraries are read again, for every year from `since` on. Lynn's 32 boards take
about 40 requests a run, and about 110 once a week. Requests to the site are spaced request_delay apart (default
1.2 seconds).

A file's meeting is read from its name (pipeline/civiclive.py parse_name): its kind, date, board, start time, and
whether the meeting is cancelled or postponed. A meeting's agenda is its newest agenda or notice filed that isn't
a cancellation, its minutes its newest minutes, and its status its newest notice's: an amended agenda filed after
the first replaces it, saved as a new version with the change in the meeting's history, and a copy filed twice
("(1)") is the same file again. A file renamed so that it's another meeting's is moved off the one it was; a file
gone from a folder read is taken off its meeting, and a meeting left with no files is no longer listed. Names
that can't be read (no date, a date that can't be decided or contradicts when the file was filed, a committee that
isn't its page's board) are listed in the status file (unread), as "<board>: <name> (<why>)", and warned about once.

Each file is downloaded and saved, newest meeting first, until a run has asked for max_documents_per_run
(default 60): the minutes of every meeting from `since`, and the agendas of meetings from agenda_days ago
(default 30) on, a cancelled meeting's not. A Word (.docx) file is saved as a PDF of its text (pipeline/wordfile.py);
a file of a kind that isn't read (an old .doc) is listed in the status (unreadable) and not asked for again until
it changes.

A browser check, or a network's block, is never worked around (pipeline/http.py): the run stops, keeping the
documents it saved before.

Usage:
    python -m pipeline.fetch_civiclive_meetings [--town lynn-ma]
"""

from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

from pipeline import civiclive, contentitems, meeting_reader, wordfile
from pipeline.filelist import title_for
from pipeline.http import BrowserCheck, FetchError
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import add_document, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting

# How long a board's library (its folder, settings and folders of years) is kept before its page is read again.
CACHE_DAYS = 7
# How far into a year last year's folder is still read each run: minutes are filed weeks after their meeting.
RECENT_YEAR_DAYS = 60
# How far into a year a board whose library has no folder for it yet has its top folder read each run, for the new
# year's folder; after that, a folder added is found when the library is read again (CACHE_DAYS).
NEW_YEAR_DAYS = 31
# Agendas of meetings from this many days ago on are saved, by default (agenda_days).
AGENDA_DAYS = 30
# How far ahead a meeting may be: further is a mistyped year.
AHEAD = timedelta(days=366)
KINDS = ("agenda", "minutes")


# ---- Reading the libraries ----------------------------------------------------------------

def read_library(client, board: dict, stamp: str) -> dict | None:
    """A board's library as kept: its page's address (after redirects), the top folder's id, the settings the
    service is posted, and the top folder's folders of years; None for a page with no library."""
    response = client.get(board["url"])
    found = contentitems.library(response.text)
    if not found:
        return None
    page_url = getattr(response, "url", None) or board["url"]
    library = {"page_url": page_url, "folder": found[0], "settings": found[1], "read_at": stamp}
    top = folder_items(client, library, found[0])
    library["years"] = civiclive.year_folders(top, lambda year: True)
    return library


def folder_items(client, library: dict, folder: str) -> list[dict]:
    url = contentitems.service_url(library["page_url"])
    try:
        return contentitems.items(client.post_json(url, contentitems.request_body(str(folder), library["settings"])).json())
    except ValueError as e:
        raise FetchError(f"{url}: not JSON ({e})") from None


def fresh(library: dict | None, now: datetime) -> bool:
    if not library or not library.get("read_at"):
        return False
    try:
        read = datetime.fromisoformat(library["read_at"])
    except ValueError:
        return False
    return now - read < timedelta(days=CACHE_DAYS) and not (
        now.timetuple().tm_yday <= NEW_YEAR_DAYS and not any(y["year"] == now.year for y in library.get("years", [])))


def board_files(client, board: dict, kept: dict | None, job: Run, since_year: int) -> tuple[dict | None, list, list]:
    """A board's library (as kept: read again when it's old, or once when a folder can't be read with it), its files
    in the folders of years read this run, as (item, folder, kind), and the folders read ("2026")."""
    now = job.now
    library = kept if fresh(kept, now) else None
    cold = library is None
    for attempt in (0, 1):
        if library is None:
            library = read_library(client, board, job.stamp)
            if library is None:
                return None, [], []
        if cold:
            years = lambda y: y >= since_year  # noqa: E731
        else:
            recent = (now - timedelta(days=RECENT_YEAR_DAYS)).year
            years = lambda y: y >= max(since_year, recent)  # noqa: E731
        folders = [f for f in library["years"] if years(f["year"])]
        try:
            files = list(civiclive.walk(folders, lambda folder: folder_items(client, library, folder)))
            return library, files, [f["name"] for f in folders]
        except BrowserCheck:
            raise
        except FetchError:
            if cold or attempt:
                raise
            # The kept settings or folders may be out of date: read the page again, once.
            library, cold = None, True
    raise AssertionError("unreachable")


# ---- Meetings -----------------------------------------------------------------------------

def base_id(found: dict) -> str:
    return f"{civiclive.SOURCE}-{found['date']}-{slugify(found['body'])}"


def new_meeting(store: dict, found: dict, board: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": base_id(found),
        "source": civiclive.SOURCE,
        "source_url": board.get("page_url") or board["url"],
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
    store[meeting["id"]] = meeting
    return meeting


def newest(meeting: dict, kind: str, notices: bool = False) -> str | None:
    """The id of the meeting's newest filed entry of a kind (by when filed, then the higher id): for an agenda, not
    a cancellation's or a postponement's notice, unless `notices`."""
    found = [(e["created"], int(i) if str(i).isdigit() else 0, i) for i, e in meeting.get("entries", {}).items()
             if e["kind"] == kind and (notices or e.get("status", "scheduled") == "scheduled")]
    return max(found)[2] if found else None


def refresh(meeting: dict, stamp: str) -> None:
    """The meeting's fields from its entries: its status from its newest notice, its newest agenda's time and link,
    its newest minutes' link. A meeting given its first agenda takes its time and status from it as first read, not
    as a change; one left with no entries is no longer listed."""
    entries = meeting["entries"]
    if not entries:
        merge(meeting, {"listed": False}, stamp, track=True)
        return
    notice, agenda, minutes = newest(meeting, "agenda", True), newest(meeting, "agenda"), newest(meeting, "minutes")
    special = any(e["special"] for e in entries.values())
    named = notice or minutes
    fields = {"special": special, "title": title_for(meeting["body"], special), "posted_title": entries[named]["name"],
              "listed": True}
    if notice:
        fields["status"] = entries[notice]["status"]
    if agenda:
        fields.update(agenda_url=entries[agenda]["url"], documents_url=entries[agenda]["url"])
        if entries[agenda]["start_time"]:
            fields["start_time"] = entries[agenda]["start_time"]
    elif meeting.get("agenda_url"):
        fields.update(agenda_url=None, documents_url=None)
    if notice and not meeting.get("noticed"):
        # Its first notice: what the meeting is, as first read, not a change to one known from its minutes.
        meeting.update(status=fields["status"], start_time=fields.get("start_time", meeting.get("start_time")),
                       noticed=True)
    if minutes:
        fields["minutes_url"] = entries[minutes]["url"]
    elif meeting.get("minutes_url"):
        fields["minutes_url"] = None
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp


def holders(store: dict) -> dict:
    """Each entry's meeting, by the entry's id."""
    return {i: m for m in store.values() if m.get("source") == civiclive.SOURCE for i in m.get("entries", {})}


def record(store: dict, held: dict, found: dict, entry: dict, board: dict, settings: dict, stamp: str) -> tuple[dict, bool]:
    """Record an entry with its meeting, moving it off another it was recorded with. Returns the meeting, and
    whether it's new."""
    was = held.get(entry["id"])
    meeting = store.get(base_id(found))
    created = meeting is None
    if created:
        meeting = new_meeting(store, found, board, settings, stamp)
    previous = meeting["entries"].get(entry["id"], {})
    meeting["entries"][entry["id"]] = {
        **{k: entry[k] for k in ("name", "created", "modified", "extension", "url", "board_url", "folder")},
        "kind": found["kind"], "status": found["status"], "revised": found["revised"], "special": found["special"],
        "start_time": found["start_time"],
        # A file of a kind that isn't read, kept while the entry is unchanged.
        **({"unreadable": True} if previous.get("unreadable") and previous.get("modified") == entry["modified"] else {}),
    }
    held[entry["id"]] = meeting
    if was is not None and was is not meeting:
        del was["entries"][entry["id"]]
        refresh(was, stamp)
    refresh(meeting, stamp)
    return meeting, created


def forget(held: dict, entry_id: str, stamp: str) -> None:
    """An entry gone from its folder, or renamed so that it's no meeting's: off its meeting."""
    was = held.pop(entry_id, None)
    if was is not None:
        del was["entries"][entry_id]
        refresh(was, stamp)


# ---- Saving -------------------------------------------------------------------------------

def to_save(meeting: dict, kind: str, first_agenda_day: str) -> str | None:
    """The entry of a kind to save for a meeting: its newest, unless it's saved as it is (the same entry, not
    changed since) or it's of a kind that isn't read; an agenda only for a meeting from first_agenda_day on that
    isn't cancelled."""
    if kind == "agenda" and (meeting["date"] < first_agenda_day or meeting.get("status") == "cancelled"):
        return None
    wanted = newest(meeting, kind)
    if not wanted:
        return None
    entry = meeting["entries"][wanted]
    if entry.get("unreadable"):
        return None
    saved = meeting.get("agendas" if kind == "agenda" else "minutes", [])
    if any(d.get("entry_id") == wanted and d.get("entry_modified") == entry["modified"] for d in saved):
        return None
    return wanted


def save_file(client, meeting: dict, kind: str, entry_id: str, storage, settings: dict, stamp: str,
              counts: dict) -> None:
    """Save an entry's file as the meeting's newest of its kind, adding to `counts`."""
    field = "agendas" if kind == "agenda" else "minutes"
    entry = meeting["entries"][entry_id]
    content, converted = wordfile.as_pdf(client.get(entry["url"]).content, f"{entry['url']} ({entry['name']})")
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    sha = hashlib.sha256(content).hexdigest()
    if latest and latest["sha256"] == sha:
        # Filed again (a copy, "(1)"), or changed, with the same content: remember it, so it isn't downloaded again.
        latest.update(entry_id=entry_id, entry_modified=entry["modified"], source_url=entry["url"])
        return
    doc = save_document(storage, field, f"{civiclive.SOURCE}-{entry_id}-{sha[:8]}", content, stamp, sha,
                        entry_id=entry_id, entry_modified=entry["modified"], title=entry["name"],
                        source_url=entry["url"], original_filename=f"{entry['name']}.{entry['extension'] or 'pdf'}",
                        posted=entry["created"], posted_by=settings["source_name"],
                        posted_on=f"the {settings['source_name']} website",
                        **({"converted_from": converted} if converted else {}))
    counts["changed" if add_document(meeting, field, kind, doc, stamp) else "added"] += 1


def save_documents(job: Run, held: dict, errors: list) -> tuple[dict, Waiting, list[str]]:
    """Save the meetings' agendas and minutes not saved yet, newest meeting first, up to max_documents_per_run
    downloads. Returns the counts, what's left, and the files of a kind that isn't read."""
    settings = job.settings
    counts, waiting, unreadable = {"added": 0, "changed": 0}, Waiting(), []
    limit, asked = settings.get("max_documents_per_run", 60), 0
    first_agenda_day = (job.now.date() - timedelta(days=settings.get("agenda_days", AGENDA_DAYS))).isoformat()
    meetings = sorted({m["id"]: m for m in held.values()}.values(), key=lambda m: (m["date"], m["id"]), reverse=True)
    for meeting in meetings:
        if meeting["date"] < str(settings["since"]) or not meeting.get("listed", True):
            continue
        for kind in KINDS:
            entry_id = to_save(meeting, kind, first_agenda_day)
            if not entry_id:
                continue
            if asked >= limit:
                waiting.add(meeting["date"])
                continue
            asked += 1
            entry = meeting["entries"][entry_id]
            try:
                save_file(job.client, meeting, kind, entry_id, job.storage, settings, job.stamp, counts)
            except BrowserCheck:
                raise
            except wordfile.Unreadable as e:
                entry["unreadable"] = True
                errors.append(str(e))
            except FetchError as e:
                errors.append(str(e))
    for meeting in meetings:
        unreadable += [f"{e['url']} {e['modified']}" for e in meeting["entries"].values() if e.get("unreadable")]
    return counts, waiting, sorted(unreadable)


# ---- The run ------------------------------------------------------------------------------

def read(job: Run) -> dict:
    client, settings, stamp, store = job.client, job.settings, job.stamp, job.store
    timezone_name = job.config["site"]["timezone"]
    town = job.config.get("town", {}).get("name", "")
    since = str(settings["since"])
    latest_day = (job.now.date() + AHEAD).isoformat()
    index_url = settings["index_url"]
    listed_boards = civiclive.boards(client.get(index_url).text, index_url, settings.get("exclude", []))
    if not listed_boards:
        raise FetchError(f"{index_url}: no boards' pages linked")
    names = [b["name"] for b in listed_boards]
    kept = job.previous.get("libraries", {})
    libraries, read_folders, no_library = {}, set(), []
    listed, unread, misfiled, per_board = {}, set(), set(), {}
    errors: list[str] = []
    for board in listed_boards:
        try:
            library, files, folders = board_files(client, board, kept.get(board["url"]), job, int(since[:4]))
        except BrowserCheck:
            raise
        except FetchError as e:
            # One board's library that can't be read is the run's error; its meetings stay as they were.
            errors.append(f"{board['name']}: {e}")
            if board["url"] in kept:
                libraries[board["url"]] = kept[board["url"]]
            continue
        if library is None:
            no_library.append(board["name"])
            continue
        libraries[board["url"]] = library
        read_folders |= {(board["url"], f) for f in folders}
        board = {**board, "page_url": library["page_url"]}
        per_board[board["name"]] = {"files": len(files)}
        for item, folder, kind in files:
            if not item.get("DownloadLink"):
                continue
            name = str(item.get("Name") or "").strip()
            created = contentitems.created(item, timezone_name)
            found, why = civiclive.parse_name(name, created, settings, board["name"], names, kind, town)
            if found is None:
                if why:
                    unread.add(f"{board['name']}: {civiclive.clean(name)} ({why})")
                continue
            if not since <= found["date"] <= latest_day:
                continue
            if found["misfiled"]:
                misfiled.add(f"{board['name']}: {civiclive.clean(name)} (read as {found['body']})")
            entry = {"id": str(item.get("ItemId")), "name": civiclive.clean(name), "created": created,
                     "modified": contentitems.changed(item, timezone_name),
                     "extension": str(item.get("Extension") or "").lower(),
                     "url": urljoin(library["page_url"], item["DownloadLink"]),
                     "board_url": board["url"], "folder": folder}
            listed[entry["id"]] = (found, entry, board)

    held = holders(store)
    # Entries in a folder read this run that aren't listed now, or no longer read as a meeting's: off their meetings.
    for entry_id, meeting in list(held.items()):
        entry = meeting["entries"][entry_id]
        if entry_id not in listed and (entry.get("board_url"), str(entry.get("folder", "")).split("/")[0]) in read_folders:
            forget(held, entry_id, stamp)
    # Agendas first, oldest filed first: a meeting's time and status are its first notice's as first read, and its
    # newest is linked.
    created_count, meetings = 0, {}
    for found, entry, board in sorted(listed.values(), key=lambda p: (p[0]["kind"] != "agenda", p[1]["created"],
                                                                     p[1]["id"])):
        meeting, new = record(store, held, found, entry, board, settings, stamp)
        created_count += new
        meetings[meeting["id"]] = meeting
        per_board.setdefault(board["name"], {"files": 0})
        per_board[board["name"]].setdefault("meetings", set()).add(meeting["id"])

    try:
        counts, waiting, unreadable = save_documents(job, held, errors)
    except BrowserCheck:
        job.save_store()
        raise
    for board, counted in per_board.items():
        ids = counted.pop("meetings", set())
        counted.update(meetings=len(ids), with_agenda=sum(1 for i in ids if store[i].get("agenda_url")),
                       with_minutes=sum(1 for i in ids if store[i].get("minutes_url")))
    status = {
        "updated_at": stamp,
        "boards": per_board,
        "files_listed": sum(b["files"] for b in per_board.values()),
        "meetings_listed": len(meetings),
        "meetings_created": created_count,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # Files whose names can't be read as a meeting's: "<board>: <name> (<why>)".
        **new_names("unread", unread, job.previous),
        # Files read as another board's than the page's they're on.
        "misfiled": sorted(misfiled),
        # Boards' pages with no library on them.
        "no_library": no_library,
        # Files of a kind that isn't read (an old Word .doc), by address and when changed: not downloaded again.
        "unreadable": unreadable,
        "errors": errors,
        # Each board's library: its page, folder, settings and folders of years, read again after CACHE_DAYS.
        "libraries": libraries,
    }
    return status


READER = Reader("civiclive_meetings", "civiclive", "The city's CivicLive website", delay=1.2,
                hidden=("libraries",), unplaced=("new_unread", "A file whose name isn't read: {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
