"""Collect every board's agendas and minutes from a city's CivicLive website.

A city's CivicLive website lists its boards on one page ([civiclive_meetings] index_url), each board's page
holding a library of its meeting notices, agendas and minutes, a folder a year (see pipeline/civiclive.py).
Meetings are recorded alongside the town's under data/meetings/, as posted by source_name, a meeting a board's
day, so a meeting also on another of the town's listings is shown once (pipeline/identity.py), with these
documents. A meeting's id is made from its board's page's own name in its address (civiclive.page_id), not the
page's label, so a page labelled anew, or renamed in [civiclive_meetings.pages], keeps its meetings. That name is
kept by the page's number on the site (civiclive.site_page, in the status: page_ids), so a page whose address is
renamed keeps its meetings' ids too, and with them their public links and the documents saved; a status from before
page_ids was kept has them from the addresses its libraries were read at.

Each run reads the list of boards (one request), leaving out the pages in `exclude`, which aren't a board's. For
each board, it needs the library's folder and settings, which its page's script gives, and the library's folders,
which the service gives for its top folder: these are kept in the status file (libraries) and read again after
five to CACHE_DAYS days, a board's own number of them so that the boards' libraries aren't all read again on the
same run (a page and a request), or sooner once a request with them fails; in the first NEW_YEAR_DAYS of a year, a
library with no folder for it yet has its top folder read each run (but not its other folders, read with the
library for groups of folders of years: civiclive.group_board). Then it asks the service for the folders of a
year (civiclive.year_of) from `since` on, and for each folder in them one level down: each run, this year's and,
until RECENT_YEAR_DAYS into a year, last year's; when the library is read again, each year's that ended less than
REREAD_DAYS ago (minutes are filed months late); and an older folder the first time it's seen, then again with its
library once it's gone OLD_FOLDER_DAYS unread, so a file deleted from it is taken off in about two months (missing on
ABSENT_RUNS reads). A folder that holds a board's files with no folders of years, named for the board or its
meetings ("MEETING MINUTES", "Redevelopment Authority Board": civiclive.flat_board), is read each run (flat). A
library's other folders with no year aren't read, and are named in the status (boards, other_folders). Lynn's 32
boards take about 35 requests a run; a library read again takes a few more (its page, its top folder, last year's folders, and older
folders gone a month unread). Requests to the site are
spaced request_delay apart (default 1.2 seconds).

A file's meeting is read from its name (pipeline/civiclive.py parse_name): its kind, date, board, start time, and
whether the meeting is cancelled or postponed. A meeting's agenda is its newest agenda or notice filed that isn't
a cancellation, and its status its newest notice's: an amended agenda filed after the first replaces it, saved as a
new version with the change in the meeting's history, and a copy filed twice ("(1)") is the same file again. Its
minutes are its newest saved, while their file is listed; another file of minutes for the same meeting isn't taken
for them, and is reported (minutes_not_replaced). A file renamed so that it's another meeting's is moved off the one
it was.

A meeting is taken off the list only on fresh evidence. A file is gone once it's been missing on ABSENT_RUNS runs on
which its board's library was read anew (not from what was kept), its folder read or no longer in the library (by its
id, whatever the folder is named now); a folder of the kept library that answers with nothing, where it had files the
last time it was read, has the library read anew first. If the files so gone would take more than half the town's
listed meetings off at once, none is taken off (cut_short) until that has held for SHORT_LIST_DAYS (accepted). A board the list no longer has, or that's excluded, has its files gone after ABSENT_RUNS runs; but while
more than half the boards the list had on the last run (but those excluded) are missing at once, in a town of more than
SMALL_TOWN boards, nothing is taken off: that's an error of the run's (cut_short), until the same shorter list has
held for SHORT_LIST_DAYS, when it's taken as it is, and said so (short_list_accepted). Boards gone are reported either
way (vanished). A board whose page has no library (no_library), or whose library can't be read, is the run's error:
it keeps its meetings and what the status said of it, and is named in the status (failing) with when it began to fail.
A board read that holds no meeting listed (its library has no folders of years, no files in those read, or none read
as a meeting's) is named in the status every run, from the first (boards_without_meetings, and why under boards), and
warned about once.
A library that had folders of years and shows none is the run's error once; it's kept as it is, so later runs read a
library with no folders of years (no_years, named in the daily alert each day); its files may be posted still,
under folders not read, so its meetings stay listed until it's excluded or its folders of years come back. A page on the list that has never had a library, and holds no meetings, isn't a board's: it's reported once
(pages_without_library) and asked again after CACHE_DAYS. A folder read as a year's stays one (known_years), whatever
it's named later or its board is called. A meeting left with no files is no longer listed.

Names that can't be read (no date, a date that can't be decided or contradicts when the file was filed, a committee
with no name of its own) are listed in the status file (unread), as "<board>: <name> (<why>)", and warned about once;
files dated before `since` are listed too (before_since), and files read as another board's than their page's
(misfiled). What a folder gave is kept with it (reports), by its id, so a folder not read on every run stays reported. New
misfiled files, other minutes and boards gone are warned about once.
pipeline/network.py watches these for the daily alert (library_names()).

Each file is downloaded and saved, newest meeting first, until a run has asked for max_documents_per_run
(default 60): the minutes of every meeting from `since`, and the agendas of meetings from agenda_days ago
(default 30) on, a cancelled meeting's not. A file whose content is one of the meeting's saved versions already (an
original filed again after its amended agenda) isn't saved again. A Word (.docx) file is saved as a PDF of its text
(pipeline/wordfile.py); a file of a kind that isn't read (an old .doc) is listed in the status (unreadable) and not
asked for again until it changes.

A browser check, or a network's block, is never worked around (pipeline/http.py): the run stops, keeping the
documents it saved before.

Usage:
    python -m pipeline.fetch_civiclive_meetings [--town lynn-ma]
"""

from __future__ import annotations

import hashlib
import sys
import zlib
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

from pipeline import civiclive, contentitems, meeting_reader, wordfile
from pipeline.filelist import title_for
from pipeline.http import BrowserCheck, FetchError
from pipeline.meeting_names import words
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import add_document, merge, save_document, slugify, unique_slug
from pipeline.waiting import Waiting

# The most days a board's library (its folder, settings and folders) is kept before its page is read again; each
# board's is kept for between CACHE_DAYS - CACHE_SPREAD + 1 and CACHE_DAYS days, by its address, so the boards'
# libraries are read again on different runs.
CACHE_DAYS = 7
CACHE_SPREAD = 3
# How far into a year last year's folder is still read each run: minutes are filed weeks after their meeting.
RECENT_YEAR_DAYS = 60
# How long after a year's end its folder is still read whenever the library is read again: minutes are filed months
# after their meeting, and a folder's files deleted or renamed.
REREAD_DAYS = 400
# How long an older folder goes unread before it's read again, when its library is: a file deleted from it is missing
# on ABSENT_RUNS of these reads, about two months, before it's taken off.
OLD_FOLDER_DAYS = 30
# How far into a year a board whose library has no folder for it yet has its top folder read each run (a request), for
# the new year's folder; after that, a folder added is found when the library is read again.
NEW_YEAR_DAYS = 31
# How many runs in a row a board, its library, or a folder of it must be missing before its files are taken off their
# meetings: a list or a page cut short once doesn't take a board's meetings away.
ABSENT_RUNS = 2
# A town with this many boards or fewer known has a board's going missing taken as it is, not as a list cut short: one
# of two boards is half of them. It's reported either way (vanished).
SMALL_TOWN = 2
# How long the same shorter list of boards must hold before it's taken as it is, and its boards gone unlisted.
SHORT_LIST_DAYS = 7
# Agendas of meetings from this many days ago on are saved, by default (agenda_days).
AGENDA_DAYS = 30
# How far ahead a meeting may be: further is a mistyped year.
AHEAD = timedelta(days=366)
KINDS = ("agenda", "minutes")


# ---- Reading the libraries ----------------------------------------------------------------

class NoLibrary(FetchError):
    """A board's page with no document library on it: the board's error for the run, never taken for a board with
    no meetings."""


class LostYears(FetchError):
    """A library that had folders of years and shows none now: the board's error for this run, which keeps its
    meetings. The library as it is now is kept (`library`), so the next run reads a library with no folders of years,
    and its meetings go only on fresh evidence."""

    def __init__(self, message: str, library: dict):
        super().__init__(message)
        self.library = library


def read_library(client, board: dict, stamp: str, kept: dict | None = None, town: str = "",
                 others: list[str] | tuple[str, ...] = ()) -> dict:
    """A board's library as kept: its page's address (after redirects), the top folder's id, the settings the
    service is posted, its folders of years, its folders of a board's files with no years (flat), the names of its
    other folders (not read), and the folders read before (from what was kept). `others` are the list's boards' names.
    NoLibrary for a page with none."""
    response = client.get(board["url"])
    found = contentitems.library(response.text)
    if not found:
        raise NoLibrary(f"{board['url']}: no document library on the page")
    page_url = getattr(response, "url", None) or board["url"]
    library = {"page_url": page_url, "folder": found[0], "settings": found[1], "read_at": stamp,
               **{k: (kept or {})[k] for k in ("read_folders", "folders_read_at", "known_years", "sizes", "had_years", "groups", "top_years", "years", "flat") if k in (kept or {})}}
    read_top(client, library, board["name"], town, others=others)
    return library


def read_top(client, library: dict, board: str, town: str = "", groups: bool = True,
             others: list[str] | tuple[str, ...] = ()) -> None:
    """The library's folders of years, and its other folders' names, from its top folder. A folder read as a year's
    before stays one (known_years: its id -> its year), whatever it's named now or the board is called. Each other
    folder of the top folder is read too (a request each): one holding folders of years ("Library Board of Trustees/
    2026", "Ways And Means Committee/2023") is a group, its folders of years read as its board's (civiclive.group_board,
    by the group's name when first read, "group"), and its other folders named as the top folder's are. A folder of a
    year read at the top before (top_years) stays the page's board's wherever it's moved, so its meetings keep their
    ids. A group that can't be read, or answers with nothing, keeps its folders of years as they were. A folder of the
    top folder that holds files and no folders of years ("MEETING MINUTES" on the Housing Authority's page,
    "Redevelopment Authority Board" on the EDIC's), or a group's folder that isn't a year's and holds files, is a
    board's folder with no years (flat: its own files read each run, not its folders; its files its board's) when its
    name says whose (civiclive.flat_board, by its name when first read); else it's named as another folder. Without `groups` (the new year's folder looked for daily in
    January), the other folders aren't read: the groups and flat folders kept stay."""
    top = folder_items(client, library, library["folder"])
    known = library.get("known_years") or {}
    years = civiclive.year_folders(top, lambda year: True, board, town, known)
    kept_groups = [f for f in library.get("years", []) if f.get("group")]
    top_ids = {f["id"] for f in years}
    library["top_years"] = sorted(set(library.get("top_years") or []) | top_ids)
    if not groups:
        library["years"] = years + [f for f in kept_groups if f["id"] not in top_ids]
        library["known_years"] = {**known, **{f["id"]: f["year"] for f in library["years"]}}
        return
    other, groups_named, flat = [], dict(library.get("groups") or {}), []
    kept_flat = library.get("flat") or []

    def flat_folder(folder_name: str, folder_id: str, found: tuple[str, str], kind: str | None) -> dict:
        return {"name": folder_name, "id": folder_id, "flat": True, "body": found[0], "committee": found[1],
                **({"kind": kind} if kind else {})}

    def has_files(folder_id: str) -> bool | None:
        """Whether a folder holds files (a request), or None when it can't be read."""
        try:
            return any(not contentitems.is_folder(i) for i in folder_items(client, library, folder_id))
        except BrowserCheck:
            raise
        except FetchError:
            return None
    for folder in top:
        name, group_id = str(folder.get("Name") or ""), str(folder.get("ItemId"))
        if not contentitems.is_folder(folder) or group_id in top_ids:
            continue
        # A group is known by its folder's id, by the name it had when first read, so a folder renamed later keeps
        # its meetings' board and ids.
        group = groups_named.get(group_id, name)
        if civiclive.group_board(group, board, town) is None:
            other.append(name)
            continue
        try:
            inner = folder_items(client, library, group_id)
        except BrowserCheck:
            raise
        except FetchError:
            inner = None
        grouped = civiclive.year_folders(inner or [], lambda year: True, f"{board} {group}", town, known)
        if not inner and group_id in groups_named:
            # Couldn't be read, or answered with nothing: its folders of years as they were, not taken for gone.
            years += [f for f in kept_groups if f.get("group_id") == group_id]
            flat += [f for f in kept_flat if f["id"] == group_id]
            continue
        kind = civiclive.folder_kind(group)
        if not grouped:
            found = civiclive.flat_board(group, board, others, town) if any(
                not contentitems.is_folder(i) for i in inner or []) else None
            if found:
                groups_named[group_id] = group
                flat.append(flat_folder(name, group_id, found, kind))
            else:
                other.append(name if inner is not None else f"{name} (not read)")
            continue
        groups_named[group_id] = group
        moved = [f for f in grouped if f["id"] in library["top_years"]]
        years += [{**f, "name": f"{name}/{f['name']}"} for f in moved]
        years += [{**f, "name": f"{name}/{f['name']}", "group": group, "group_id": group_id,
                   **({"kind": kind} if kind else {})} for f in grouped if f not in moved]
        # The group's folders that aren't a year's: its board's with no years when its name says so and it holds files
        # (a request each, when the library is read), or named as other folders. Known by the name it had when first
        # read, as a group is.
        body = civiclive.group_board(group, board, town)
        for inner_folder in inner:
            inner_id = str(inner_folder.get("ItemId"))
            if not contentitems.is_folder(inner_folder) or inner_id in {f["id"] for f in grouped}:
                continue
            inner_name = groups_named.get(inner_id, str(inner_folder.get("Name") or ""))
            found = civiclive.flat_board(inner_name, body[0], others, town)
            holds = has_files(inner_id) if found else False
            if holds is None and inner_id in groups_named:
                flat += [f for f in kept_flat if f["id"] == inner_id]
            elif found and holds:
                groups_named[inner_id] = inner_name
                flat.append(flat_folder(f"{name}/{inner_folder.get('Name')}", inner_id, found if found[1] else body,
                                        civiclive.folder_kind(inner_name) or kind))
            else:
                other.append(f"{name}/{inner_folder.get('Name')}")
    library["years"] = years
    library["flat"] = flat
    library["other_folders"] = other
    library["groups"] = groups_named
    library["known_years"] = {**known, **{f["id"]: f["year"] for f in library["years"]}}
    library["had_years"] = bool(library.get("had_years") or top_years(library))


def top_years(library: dict | None) -> list[dict]:
    """A library's folders of years at its top (and those read there before), not a group's."""
    return [f for f in (library or {}).get("years", []) if not f.get("group")]


def folder_items(client, library: dict, folder: str) -> list[dict]:
    url = contentitems.service_url(library["page_url"])
    try:
        return contentitems.items(client.post_json(url, contentitems.request_body(str(folder), library["settings"])).json())
    except ValueError as e:
        raise FetchError(f"{url}: not a folder's items ({e})") from None


def kept_for(board_url: str) -> timedelta:
    """How long a board's library is kept: CACHE_DAYS less a number of days its address gives, the same every run."""
    return timedelta(days=CACHE_DAYS - zlib.crc32(board_url.encode()) % CACHE_SPREAD)


def fresh(library: dict | None, board_url: str, now: datetime) -> bool:
    if not library or not library.get("read_at") or any(k not in library for k in ("years", "groups", "flat")):
        # A library kept before its groups (civiclive.group_board) or its folders with no years (flat) were read is
        # read again once, for them.
        return False
    try:
        read = datetime.fromisoformat(library["read_at"])
    except ValueError:
        return False
    return now - read < kept_for(board_url)


def board_files(client, board: dict, kept: dict | None, job: Run, since_year: int, town: str = "",
                others: list[str] | tuple[str, ...] = ()) -> tuple[dict, list, list, bool]:
    """A board's library (as kept: read again when it's old, once when a request with it fails, and once when a
    folder it lists answers with nothing in it), its files in the folders of years read this run, as civiclive.walk
    gives them, the folders read ({"id", "name", "year"}), and whether the library was read anew this run: only then
    is a file not found taken as gone (absence). A folder that answers with nothing has the library read anew only if
    it had files the last time it was read (sizes). NoLibrary for a page with none; LostYears for a library that had
    folders of years and shows none now, which keeps the board's meetings this run."""
    now = job.now
    library = kept if fresh(kept, board["url"], now) else None
    reread = library is None
    recent = (now - timedelta(days=RECENT_YEAR_DAYS)).year
    for attempt in (0, 1, 2):
        empty, sizes = [], {}

        def items_of(folder: str, top: set) -> list[dict]:
            found = folder_items(client, library, folder)
            if folder in top:
                sizes[folder] = len(found)
                if not found and (library.get("sizes") or {}).get(folder):
                    empty.append(folder)
            return found

        try:
            if library is None:
                library = read_library(client, board, job.stamp, kept, town, others)
            elif now.timetuple().tm_yday <= NEW_YEAR_DAYS and not any(y["year"] == now.year for y in library["years"]):
                # The new year's folder, once the clerk adds it: the top folder only.
                library = {**library}
                read_top(client, library, board["name"], town, groups=False)
            if top_years(kept) and not top_years(library):
                raise LostYears(f"{board['url']}: its library shows no folders of years now, where it had "
                                f"{len(top_years(kept))}", library)
            done = set(library.get("read_folders", []))
            # A library kept before folders_read_at: its folders read as of when it was read, so an upgrade
            # doesn't read every older folder at once.
            read_at = library.get("folders_read_at") or {f: str(library.get("read_at", ""))[:10] for f in done}

            def wanted(folder: dict) -> bool:
                year = folder["year"]
                ended = (now.date() - date(year, 12, 31)).days
                # An older folder not read for OLD_FOLDER_DAYS (or not known when it was) is read with its library.
                stale = read_at.get(folder["id"], "") < (now.date() - timedelta(days=OLD_FOLDER_DAYS)).isoformat()
                return year >= since_year and (year >= recent or folder["id"] not in done
                                               or (reread and (ended < REREAD_DAYS or stale)))

            # A board's folder with no years (flat), every run: a request each.
            folders = [f for f in library["years"] if wanted(f)] + library.get("flat", [])
            top_ids = {f["id"] for f in folders}
            files = list(civiclive.walk(folders, lambda folder: items_of(folder, top_ids)))
        except (BrowserCheck, LostYears):
            raise
        except FetchError:
            if reread or attempt:
                raise
            # The kept settings or folders may be out of date: read the page again, once.
            library, reread = None, True
            continue
        if empty and not reread:
            # A folder the kept library lists answered with nothing: the library may have moved its files. Read it anew.
            library, reread = None, True
            continue
        library["read_folders"] = sorted(done | {f["id"] for f in folders})
        library["folders_read_at"] = {**read_at, **{f["id"]: now.date().isoformat() for f in folders}}
        library["sizes"] = {**(library.get("sizes") or {}), **sizes}
        return library, files, folders, reread
    raise AssertionError("unreachable")


# ---- Meetings -----------------------------------------------------------------------------

def base_id(found: dict, board: dict, pages: dict) -> str:
    """A meeting's id: its date and its board's page's own name (civiclive.page_id), the page's whose board the file
    is of; for a committee, the page's it's on and the committee's own name, without its board's (so a board renamed
    in [civiclive_meetings.pages] keeps its committees' ids); for a board `bodies` gives, the page's and the board's
    name."""
    page = pages.get(found["body"])
    key = page or f"{board['page']}-{found.get('committee') or found['body']}"
    return f"{civiclive.SOURCE}-{found['date']}-{slugify(key)}"


def new_meeting(store: dict, meeting_id: str, found: dict, board: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": meeting_id,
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
    store[meeting_id] = meeting
    return meeting


def newest(meeting: dict, kind: str, notices: bool = False) -> str | None:
    """The id of the meeting's newest filed entry of a kind (by when filed, then the higher id): for an agenda, not
    a cancellation's or a postponement's notice, unless `notices`."""
    found = [(e["created"], int(i) if str(i).isdigit() else 0, i) for i, e in meeting.get("entries", {}).items()
             if e["kind"] == kind and (notices or e.get("status", "scheduled") == "scheduled")]
    return max(found)[2] if found else None


def minutes_entry(meeting: dict) -> str | None:
    """The entry that is the meeting's minutes: the one its newest saved minutes are from, while it's listed, else
    its newest; another file of minutes doesn't replace saved ones (minutes_conflicts)."""
    saved = meeting.get("minutes") or []
    latest = saved[-1].get("entry_id") if saved else None
    if latest in meeting.get("entries", {}):
        return latest
    return newest(meeting, "minutes")


def refresh(meeting: dict, stamp: str) -> None:
    """The meeting's fields from its entries: its status from its newest notice, its newest agenda's time and link,
    its minutes' link. A meeting given its first notice takes its time and status from it as first read, not as a
    change; one left with no entries is no longer listed."""
    entries = meeting["entries"]
    if not entries:
        merge(meeting, {"listed": False}, stamp, track=True)
        return
    notice, agenda, minutes = newest(meeting, "agenda", True), newest(meeting, "agenda"), minutes_entry(meeting)
    special = any(e["special"] for e in entries.values())
    named = notice or minutes
    fields = {"special": special, "title": title_for(meeting["body"], special), "posted_title": entries[named]["name"],
              "listed": True}
    # The newest notice's, or, with none left (only minutes), held as scheduled.
    fields["status"] = entries[notice]["status"] if notice else "scheduled"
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


def record(store: dict, held: dict, found: dict, entry: dict, board: dict, pages: dict, settings: dict,
           stamp: str) -> tuple[dict, bool]:
    """Record an entry with its meeting, moving it off another it was recorded with. Returns the meeting, and
    whether it's new. A meeting's board renamed ([civiclive_meetings.pages]) is a change to it; its slug stays."""
    was = held.get(entry["id"])
    meeting_id = base_id(found, board, pages)
    meeting = store.get(meeting_id)
    created = meeting is None
    if created:
        meeting = new_meeting(store, meeting_id, found, board, settings, stamp)
    elif meeting["body"] != found["body"]:
        merge(meeting, {"body": found["body"]}, stamp, track=True)
    previous = meeting["entries"].get(entry["id"], {})
    meeting["entries"][entry["id"]] = {
        **{k: entry[k] for k in ("name", "created", "modified", "extension", "url", "board_url", "board_name", "folder",
                                 "folder_id")},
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

def fetched(meeting: dict, entry_id: str) -> bool:
    """Whether the entry's file, as it is now, was downloaded before."""
    return meeting.get("fetched", {}).get(entry_id) == meeting["entries"][entry_id]["modified"]


def to_save(meeting: dict, kind: str, first_agenda_day: str) -> str | None:
    """The entry of a kind to save for a meeting: its newest agenda, or its minutes (minutes_entry), unless it was
    downloaded as it is or it's of a kind that isn't read; an agenda only for a meeting from first_agenda_day on that
    isn't cancelled."""
    if kind == "agenda" and (meeting["date"] < first_agenda_day or meeting.get("status") == "cancelled"):
        return None
    wanted = newest(meeting, kind) if kind == "agenda" else minutes_entry(meeting)
    if not wanted or meeting["entries"][wanted].get("unreadable") or fetched(meeting, wanted):
        return None
    return wanted


def minutes_conflicts(meeting: dict) -> list[str]:
    """The files of minutes a meeting has besides those its saved minutes are from: not taken for its minutes, and
    reported, for a person to say which they are."""
    saved = meeting.get("minutes") or []
    if not saved:
        return []
    kept = saved[-1].get("entry_id")
    return [f"{meeting['body']} {meeting['date']}: {e['name']} (minutes saved from {saved[-1].get('title')!r})"
            for i, e in meeting["entries"].items() if e["kind"] == "minutes" and i != kept]


def save_file(client, meeting: dict, kind: str, entry_id: str, storage, settings: dict, stamp: str,
              counts: dict) -> None:
    """Save an entry's file as the meeting's newest of its kind, adding to `counts`, unless its content is one of the
    meeting's saved versions already (filed again: a copy, "(1)", or the original after its amended agenda)."""
    field = "agendas" if kind == "agenda" else "minutes"
    entry = meeting["entries"][entry_id]
    content, converted = wordfile.as_pdf(client.get(entry["url"]).content, f"{entry['url']} ({entry['name']})")
    meeting.setdefault("fetched", {})[entry_id] = entry["modified"]
    sha = hashlib.sha256(content).hexdigest()
    if any(d.get("sha256") == sha for d in meeting.get(field, [])):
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

REPORTS = ("unread", "misfiled", "before_since")


def read(job: Run) -> dict:
    client, settings, stamp, store = job.client, job.settings, job.stamp, job.store
    timezone_name = job.config["site"]["timezone"]
    town = job.config.get("town", {}).get("name", "")
    since = str(settings["since"])
    latest_day = (job.now.date() + AHEAD).isoformat()
    index_url = settings["index_url"]
    index = client.get(index_url).text
    listed_boards = civiclive.boards(index, index_url, settings.get("exclude", []), settings.get("pages", {}))
    if not listed_boards:
        raise FetchError(f"{index_url}: no boards' pages linked")
    excluded = {b["url"] for b in civiclive.boards(index, index_url)} - {b["url"] for b in listed_boards}
    names = [b["name"] for b in listed_boards]
    kept = job.previous.get("libraries", {})
    # The name each board's page's meetings' ids are made from, by the page's number on the site (site_page): the
    # page_id of its address when first read, kept when the address is renamed. A status from before this was kept
    # has it from the address each library kept was read at, the name its meetings' ids were made from.
    page_ids = dict(job.previous.get("page_ids") or {})
    for url, library in kept.items():
        page_ids.setdefault(civiclive.site_page(library), civiclive.page_id(url))

    def page_of(board: dict, library: dict) -> str:
        """The name a board's page's meetings' ids are made from. A page not known by its number yet (its settings
        no longer give it, say) is the page kept at the same address, or with the same library's folder, if either is
        known: only a page never seen takes its own address's name."""
        key = civiclive.site_page(library)
        if key not in page_ids:
            same = [kept[board["url"]]] if board["url"] in kept else []
            same += [k for k in kept.values() if library.get("folder") and k.get("folder") == library.get("folder")]
            page_ids[key] = next((page_ids[civiclive.site_page(k)] for k in same if civiclive.site_page(k) in page_ids),
                                 civiclive.page_id(board["url"]))
        return page_ids[key]

    for board in listed_boards:
        if board["url"] in kept:
            board["page"] = page_of(board, kept[board["url"]])
    kept_boards = job.previous.get("boards") or {}
    libraries, read_folders, no_library, failed, read_anew, no_years = {}, set(), [], {}, set(), {}
    listed, per_board = {}, {}
    # What each folder of a year gave that wasn't read, was another board's, or was dated before `since`, by
    # "<board's page> <folder's id>": kept for the folders not read this run, so a name is reported every run and
    # warned about once.
    reports = {}
    errors: list[str] = []
    # Pages linked from the list that have never had a library, and hold no meetings: not a board's. Each is
    # reported once (not_boards) and asked again after CACHE_DAYS, not every run.
    held_urls = {e.get("board_url") for m in store.values() if m.get("source") == civiclive.SOURCE
                 for e in m.get("entries", {}).values()}
    not_boards_before = job.previous.get("not_boards") or {}
    not_boards = {}
    # The pages read this run: a page the list links twice (by its address and by its number) is read once.
    # A page's link read this run, by the page; and each other link to a page read, by its address.
    read_pages, twice = {}, {}
    for board in listed_boards:
        if board["page"] in read_pages and board["url"] in kept:
            libraries[board["url"]] = kept[board["url"]]
            twice[board["url"]] = board["page"]
            continue
        checked = (not_boards_before.get(board["url"]) or {}).get("checked")
        if checked and board["url"] not in kept and board["url"] not in held_urls and (
                job.now - datetime.fromisoformat(checked) < timedelta(days=CACHE_DAYS)):
            not_boards[board["url"]] = not_boards_before[board["url"]]
            continue
        try:
            library, files, folders, anew = board_files(client, board, kept.get(board["url"]), job, int(since[:4]),
                                                        town, names)
        except BrowserCheck:
            raise
        except FetchError as e:
            if isinstance(e, NoLibrary) and board["url"] not in kept and board["url"] not in held_urls:
                not_boards[board["url"]] = {"name": board["name"], "checked": stamp}
                continue
            if isinstance(e, LostYears):
                board["page"] = page_of(board, e.library)
            # One board's library that can't be read, a page with none, or a library that's lost its folders of
            # years, is the run's error; its meetings, and what the status said of it, stay as they were.
            errors.append(f"{board['name']}: {e}")
            if isinstance(e, NoLibrary):
                no_library.append(board["name"])
            since_when = (job.previous.get("failing") or {}).get(board["page"], {}).get("since", stamp)
            failed[board["page"]] = {"name": board["name"], "since": since_when, "error": str(e)[:200]}
            if isinstance(e, LostYears):
                # Kept as it is now: the next run reads a library with no folders of years (no_years), not this error.
                libraries[board["url"]] = e.library
            elif board["url"] in kept:
                libraries[board["url"]] = kept[board["url"]]
            if board["page"] in kept_boards:
                per_board[board["page"]] = {**kept_boards[board["page"]], "name": board["name"]}
            continue
        if anew:
            read_anew.add(board["url"])
        board["page"] = page_of(board, library)
        libraries[board["url"]] = library
        if board["page"] in read_pages:
            twice[board["url"]] = board["page"]
            continue
        read_pages[board["page"]] = board["url"]
        if library.get("had_years") and not top_years(library):
            no_years[board["page"]] = {"name": board["name"], "since": (job.previous.get("no_years") or {}).get(
                board["page"], {}).get("since", stamp)}
        read_folders |= {(board["url"], f["id"]) for f in folders}
        board = {**board, "page_url": library["page_url"]}
        per_board[board["page"]] = {"name": board["name"], "files": len(files)}
        if library.get("other_folders"):
            per_board[board["page"]]["other_folders"] = library["other_folders"]
        for folder in folders:
            reports[f"{board['url']} {folder['id']}"] = {k: [] for k in REPORTS}
        groups = {f["id"]: f.get("group") for f in library["years"]}
        flat = {f["id"]: (f["body"], f["committee"]) for f in library.get("flat", [])}
        for item, folder, kind, folder_id in files:
            report = reports[f"{board['url']} {folder_id}"]
            if not item.get("DownloadLink") or item.get("ItemId") is None:
                continue
            name = str(item.get("Name") or "").strip()
            created = contentitems.created(item, timezone_name)
            found, why = civiclive.parse_name(name, created, settings, board["name"], names, kind, town)
            group = groups.get(folder_id)
            if found and folder_id in flat and (not found["misfiled"] or words(found["body"]) == words(
                    flat[folder_id][0])):
                # Filed in a board's folder with no years, and its name says no other board, or that folder's board
                # (the Redevelopment Authority Board's file in its folder on the EDIC's page): that folder's board, and
                # not misfiled.
                found["body"], found["committee"] = flat[folder_id]
                found["misfiled"] = False
            elif found and group and not found["misfiled"]:
                # Filed in a group's folder of a year, and its name says no other board: the group's board.
                found["body"], found["committee"] = civiclive.group_board(group, board["name"], town) or (
                    board["name"], "")
            if found is None:
                if why:
                    report["unread"].append(f"{board['name']}: {civiclive.clean(name)} ({why})")
                continue
            if found["date"] < since:
                report["before_since"].append(f"{board['name']}: {civiclive.clean(name)} ({found['date']})")
                continue
            if found["date"] > latest_day:
                report["unread"].append(f"{board['name']}: {civiclive.clean(name)} (dated {found['date']}, more "
                                        "than a year ahead)")
                continue
            if found["misfiled"]:
                report["misfiled"].append(f"{board['name']}: {civiclive.clean(name)} (read as {found['body']})")
            entry = {"id": str(item["ItemId"]), "name": civiclive.clean(name), "created": created,
                     "modified": contentitems.changed(item, timezone_name),
                     "extension": str(item.get("Extension") or "").lower(),
                     "url": urljoin(library["page_url"], item["DownloadLink"]),
                     "board_url": board["url"], "board_name": board["name"], "folder": folder, "folder_id": folder_id}
            listed[entry["id"]] = (found, entry, board)

    pages = {b["name"]: b["page"] for b in listed_boards}

    def has_folder(library: dict | None, folder_id) -> bool:
        return bool(library) and any(str(f["id"]) == str(folder_id)
                                     for f in library.get("years", []) + library.get("flat", []))

    # The reports of folders not read this run, kept while their board's library still has them.
    for key, report in (job.previous.get("reports") or {}).items():
        board_url, _, folder_id = key.partition(" ")
        if key not in reports and has_folder(libraries.get(board_url), folder_id):
            reports[key] = report
    found_reports = {k: sorted({n for r in reports.values() for n in r.get(k, [])}) for k in REPORTS}

    held = holders(store)
    # Pages on the list, not read this run and with no library kept, which could be a board's under a renamed address:
    # any first seen this run, and, on any run, one with a board's label.
    unread_pages = [b for b in listed_boards if b["url"] not in kept and (b["page"] in failed or b["url"] in not_boards)]
    # Town-wide only for SHORT_LIST_DAYS after the page began to fail, so a page that never reads (a members' page)
    # doesn't hold every board's going for good.
    recent = (job.now - timedelta(days=SHORT_LIST_DAYS)).isoformat(timespec="seconds")
    unknown = any(failed[b["page"]]["since"] > recent if b["page"] in failed
                  else not_boards[b["url"]].get("checked") == stamp for b in unread_pages)
    unknown_names = {words(b["name"]) for b in unread_pages}
    # The boards the list had on the last run (but those excluded now) that it doesn't have now: more than half of
    # them at once, in a town of more than SMALL_TOWN boards, is a list cut short, which takes nothing off, until the
    # same shorter list has held for SHORT_LIST_DAYS (accepted, and said so). Either way they're reported (vanished).
    current = {b["url"]: b for b in listed_boards}
    leave_out = {words(e) for e in settings.get("exclude", [])}
    before = {u: n for u, n in (job.previous.get("listed_boards") or {}).items()
              if u not in excluded and words(n) not in leave_out}
    # A board's page whose address was renamed is the same board's, not one gone: its library kept from its old
    # address is its new address's page.
    current_pages = {b["page"] for b in listed_boards}
    gone = {u: n for u, n in before.items() if u not in current
            and not (u in kept and page_ids.get(civiclive.site_page(kept[u])) in current_pages)}
    cut_short, short_list, accepted = None, None, None
    if len(before) > SMALL_TOWN and len(gone) * 2 > len(before):
        last = job.previous.get("short_list") or {}
        same = last.get("boards") == sorted(current)
        short_list = {"since": last["since"] if same else stamp, "boards": sorted(current)}
        if datetime.fromisoformat(short_list["since"]) <= job.now - timedelta(days=SHORT_LIST_DAYS):
            accepted = (f"the list at {index_url} has had {len(gone)} of the {len(before)} boards it had fewer since "
                        f"{short_list['since'][:10]}: taken as it is")
            short_list = None
        else:
            cut_short = (f"{len(gone)} of the {len(before)} boards the list at {index_url} had aren't linked from it "
                         "now; their meetings stay as they were")
            errors.append(cut_short)
    vanished = sorted(gone.values())
    # Off their meetings, once missing on ABSENT_RUNS runs in a row: a file not listed in its board's library when
    # that library was read anew this run (so not on what a kept library says), or one of a board the list no longer
    # has, or excludes. A board that failed this run, a page with no library included, keeps its meetings; so does a
    # board read from its kept library, and every board while the list is cut short. A count not added to is kept.
    absent_before, absent, by_board = job.previous.get("absent") or {}, {}, set()
    for entry_id, meeting in list(held.items()):
        entry = meeting["entries"][entry_id]
        board_url = entry.get("board_url")
        # Filed under another link to a page read this run: that read's.
        board_url = read_pages.get(twice.get(board_url), board_url)
        if entry_id in listed:
            continue
        excluded_now = board_url in excluded or words(entry.get("board_name") or "") in leave_out
        if excluded_now or board_url not in current:
            # The board's going is the list's (or the config's), which the guard above weighs. While a page new to the
            # list can't be read, it may be this board's under a renamed address: no evidence until it's read.
            by_board.add(entry_id)
            evidence = not cut_short and (excluded_now or not (
                unknown or words(entry.get("board_name") or "") in unknown_names))
        elif current[board_url]["page"] in no_years or current[board_url]["page"] in failed:
            # A library that's lost its folders of years, or failed this run: its files may be posted still, under
            # folders not read. No evidence, until it's excluded or its years come back.
            evidence = False
        else:
            # Read anew, and the file's folder read this run, or no longer in the library (by its id).
            folder_id = entry.get("folder_id")
            evidence = board_url in read_anew and (
                (board_url, folder_id) in read_folders or not has_folder(libraries.get(board_url), folder_id))
        absent[entry_id] = absent_before.get(entry_id, 0) + (1 if evidence else 0)
        if not absent[entry_id]:
            del absent[entry_id]
    # The files gone now; but if those gone from libraries read (not with their board) would take more than half the
    # town's listed meetings off at once (of more than SMALL_TOWN), none of those is taken off (files_cut_short, the
    # run's error) until that has held for SHORT_LIST_DAYS, when it's taken as it is, and said so.
    going = [i for i, n in absent.items() if n >= ABSENT_RUNS]
    listed_meetings = {m["id"]: m for m in held.values() if m.get("listed", True)}
    from_files = {i for i in going if i not in by_board}
    emptied = [m for m in listed_meetings.values() if set(m["entries"]) & from_files
               and set(m["entries"]) <= set(going)]
    files_cut_short, files_accepted, mass_unlist = None, None, None
    if len(listed_meetings) > SMALL_TOWN and len(emptied) * 2 > len(listed_meetings):
        last = job.previous.get("mass_unlist") or {}
        mass_unlist = {"since": last.get("since", stamp)}
        if datetime.fromisoformat(mass_unlist["since"]) <= job.now - timedelta(days=SHORT_LIST_DAYS):
            files_accepted = (f"{len(emptied)} of the {len(listed_meetings)} meetings listed have had their files gone "
                              f"since {mass_unlist['since'][:10]}: taken off")
            mass_unlist = None
        else:
            files_cut_short = (f"{len(emptied)} of the {len(listed_meetings)} meetings listed would be taken off at "
                               "once; they stay as they were")
            errors.append(files_cut_short)
            going = [i for i in going if i in by_board]
    for entry_id in going:
        forget(held, entry_id, stamp)
        del absent[entry_id]
    # Agendas first, oldest filed first: a meeting's time and status are its first notice's as first read, and its
    # newest is linked.
    created_count, meetings = 0, {}
    for found, entry, board in sorted(listed.values(), key=lambda p: (p[0]["kind"] != "agenda", p[1]["created"],
                                                                     p[1]["id"])):
        meeting, new = record(store, held, found, entry, board, pages, settings, stamp)
        created_count += new
        meetings[meeting["id"]] = meeting
        per_board.setdefault(board["page"], {"name": board["name"], "files": 0})
        per_board[board["page"]].setdefault("meetings", set()).add(meeting["id"])

    # Every board read this run that holds no meeting listed, from the first run on, with why: a board whose library
    # gives nothing isn't taken for one with no meetings unsaid.
    holding = {e.get("board_url") for m in store.values() if m.get("source") == civiclive.SOURCE and m.get("listed", True)
               for e in m.get("entries", {}).values()}
    empty = []
    for board in listed_boards:
        library, counted = libraries.get(board["url"]), per_board.get(board["page"])
        if board["page"] in failed or not library or not counted or board["url"] in holding or board["url"] in twice:
            continue
        if not library.get("years") and not library.get("flat"):
            why = "its library has no folders of years"
        elif not counted.get("files"):
            why = "no files in its folders of years read this run"
        else:
            why = f"{counted['files']} files, none read as a meeting's from {since} on"
        if library.get("other_folders"):
            why += f" (folders not read: {', '.join(library['other_folders'])})"
        counted["no_meetings"] = why
        empty.append(board["name"])

    try:
        counts, waiting, unreadable = save_documents(job, held, errors)
    except BrowserCheck:
        job.save_store()
        raise
    for counted in per_board.values():
        if "meetings" in counted and isinstance(counted["meetings"], set):
            ids = counted.pop("meetings")
            counted.update(meetings=len(ids), with_agenda=sum(1 for i in ids if store[i].get("agenda_url")),
                           with_minutes=sum(1 for i in ids if store[i].get("minutes_url")))
    conflicts = sorted(c for m in {m["id"]: m for m in held.values()}.values() for c in minutes_conflicts(m))
    status = {
        "updated_at": stamp,
        # Each board, by its page's own name: its label, files listed, meetings, and its folders with no year; a
        # board not read this run (failing, or no library) as the last run that read it said.
        "boards": per_board,
        "files_listed": sum(b.get("files", 0) for p, b in per_board.items() if p not in failed),
        "meetings_listed": len(meetings),
        "meetings_created": created_count,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # Files whose names can't be read as a meeting's: "<board>: <name> (<why>)".
        **new_names("unread", found_reports["unread"], job.previous),
        # Files read as another board's than the page's they're on (a committee's included).
        **new_names("misfiled", found_reports["misfiled"], job.previous),
        # Files of meetings before `since`, left out.
        "before_since": found_reports["before_since"],
        # Files of minutes besides those saved for their meeting: not taken for them.
        **new_names("minutes_not_replaced", conflicts, job.previous),
        # Boards' pages with no library on them.
        "no_library": no_library,
        # Boards read that hold no meeting listed (why: boards, no_meetings).
        **new_names("boards_without_meetings", empty, job.previous),
        # Boards the list had on the last run that it doesn't now.
        **new_names("vanished", vanished, job.previous),
        # Why nothing was taken off this run, when too many boards went missing at once; and, once the same shorter
        # list has held for SHORT_LIST_DAYS, that it's taken as it is.
        "cut_short": cut_short or files_cut_short,
        "short_list_accepted": accepted or files_accepted,
        "mass_unlist": mass_unlist,
        # Boards whose library had folders of years and shows none now, by their page's own name: since when.
        "no_years": no_years,
        # Pages linked from the list that have never had a library: not a board's (asked again after CACHE_DAYS).
        "not_boards": not_boards,
        **new_names("pages_without_library", [n["name"] for n in not_boards.values()], job.previous),
        "short_list": short_list,
        # The boards on the list this run (or, while it's cut short, those it had before), by address: their labels.
        "listed_boards": ({**before, **{u: b["name"] for u, b in current.items()}} if cut_short
                          else {u: b["name"] for u, b in current.items()}),
        # Boards whose library couldn't be read, by their page's own name: since when, and the last error.
        "failing": failed,
        # Files of a kind that isn't read (an old Word .doc), by address and when changed: not downloaded again.
        "unreadable": unreadable,
        "errors": errors,
        # Each board's library: its page, folder, settings and folders, read again after CACHE_DAYS at most.
        "libraries": libraries,
        # The name each board's page's meetings' ids are made from, by the page's number on the site.
        "page_ids": page_ids,
        # What each folder read gave that's reported above (unread, misfiled, before_since), kept for the folders not
        # read each run.
        "reports": reports,
        # The files missing, by their ids, and on how many runs in a row with evidence (absence).
        "absent": absent,
    }
    return status


def warnings(status: dict) -> list[str]:
    """What the run's command line warns about once: files newly read as another board's, other minutes newly found
    for a meeting with minutes saved, boards newly missing, and boards newly read with no meeting."""
    why = {b["name"]: b.get("no_meetings") for b in status["boards"].values()}
    return ([f"Read as another board's: {n}" for n in status["new_misfiled"]]
            + [f"Not taken for the meeting's minutes: {n}" for n in status["new_minutes_not_replaced"]]
            + [f"A board gone from the list, or its library from its page: {n}" for n in status["new_vanished"]]
            + [f"A board with no meeting read from its library: {n} ({why.get(n) or 'no files'})"
               for n in status["new_boards_without_meetings"]])


READER = Reader("civiclive_meetings", "civiclive", "The city's CivicLive website", delay=1.2,
                hidden=("libraries", "reports", "absent", "page_ids"),
                unplaced=("new_unread", "A file whose name isn't read: {name!r}"), warnings=warnings)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
