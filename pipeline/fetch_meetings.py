"""Collect public meetings from the city's calendars and archive their agendas.

Writes data/meetings/meetings.json (one record per meeting, never deleted) and
saves each posted agenda PDF under data/meetings/agendas/ (or in the town's
bucket; see pipeline/documents.py); an agenda posted as a Word file (.docx)
is saved as a PDF of its text (pipeline/wordfile.py). Changes the city
makes after posting (new time, new place, revised agenda, cancellation) are
recorded in each meeting's history so they stay visible.

A town's calendars are the tables in [meetings]: a CivicPlus calendar, read
month by month ([meetings.civicplus], which also saves agendas linked from
its events) or from its feed (calendar_feed, which reaches only a week or two
ahead), a CivicPlus Agenda Center
([meetings.agenda_center], which also saves agendas and lists minutes), a
CivicClerk portal ([meetings.civicclerk], which also saves agendas), a
Legistar system's public API ([meetings.legistar], which also saves agendas), a
PrimeGov portal ([meetings.primegov], which also saves agendas), a
DotNetNuke city calendar ([meetings.dnn], which also saves agendas linked as
PDFs named for the meeting's date) and a town website with a meetings calendar
and one documents page for every board's agendas and minutes
([meetings.file_list], which also saves agendas and lists minutes), and a
school district's calendar feed ([ical_meetings]: its board's meetings, as
the district's own, without documents), and a page listing a board's dates
for the year ([schedule_meetings]), and a Town Meeting the town's calendars
don't list, from its recording ([recording_meetings], pipeline/recording_meetings.py). A town can
have several; Manchester's aldermanic meetings are on CivicClerk and its other
boards on the city calendar, and Malden lists its meetings on its calendar and
posts their agendas in its Agenda Center. A meeting listed in more than one
place is kept as one record for each, and shown as one (pipeline/listings.py); which
meeting each record is, is decided as it's saved (save_store, pipeline/identity.py).

A calendar whose site refuses automated readers (a browser check, or a bot manager's or network's block: the
client's BrowserCheck) is never worked around. The run's status names it in refused_calendars, with the kind of
refusal and the boards whose meetings it listed in the last year, and the site's freshness row says why those
boards' documents are behind (pipeline/browser_checks.py).

A calendar that still lists meetings but whose documents have stopped coming (a changed page whose links its reader
no longer finds) fails the step with its own kind of error, documents_missing, judged by its own history
(pipeline/documents_missing.py quiet_stretch()): the status's documents_missing names it. One that only dates meetings
(a calendar feed, a page of dates) never does.

Usage:
    python -m pipeline.fetch_meetings [--town gloucester]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from pipeline import (agendacenter, civicclerk, civicplus, dnn, documents_missing, filelist, finalsite, ical, identity, legistar,
                      meeting_sources, primegov, recording_meetings, revize, schedule, wordfile)
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.files import save_json
from pipeline.http import DOCUMENTS_MISSING, DOWNLOADS_FAILING, BrowserCheck, FetchError, RateLimited, Refused, note_failed_source, vendor_client
from pipeline.meeting_names import GOVERNING, distinct_words, words
from pipeline.meeting_reader import errors_since
from pipeline.meeting_store import (add_document, load_store, meetings_dir, merge, record_change, save_document,
                                    save_store, slugify, unique_slug)

# What a calendar can write after a board's name that doesn't name it: an alias written with it still
# matches the name without it, however the parser reads that name ("…Committee of the Whole Meeting Agenda").
ALIAS_TAIL = re.compile(r"(?:\s+(?:meeting|agenda))+$", re.I)


def normalize_body(body: str, aliases: dict) -> str:
    """The town's name for a board ([meetings.aliases]), compared without case or a trailing "Meeting" or
    "Agenda" (ALIAS_TAIL), so an alias doesn't depend on whether the parser leaves those words in."""
    key = ALIAS_TAIL.sub("", body.strip()).lower()
    for name, alias in aliases.items():
        if key == ALIAS_TAIL.sub("", name.strip()).lower():
            return alias
    return body


def known_body(body: str, known: dict, town: str) -> str:
    """A board's name as already recorded, when this one names the same board (identity.board_key): the
    same words written another way ("Open Space and Recreation Committee" for "Open Space & Recreation
    Committee"), with the town's name before it ("Malden Cultural Council" for "Cultural Council"), in
    the plural, or with "Sub Committee" for "Subcommittee". known maps each recorded board's board_key
    to its name (identity.known_boards)."""
    return known.get(identity.board_key(body, town), body)


def rename(store: dict, town_calendars: list, aliases: dict, town: str, seen: dict,
           recorded: dict[str, str] | None = None, filed: list[str] | None = None) -> int:
    """Name each recorded calendar listing as a new one would be named now, and as the Agenda Center
    names the meeting its event page links. A calendar lists only its upcoming meetings, so a listing it
    no longer lists keeps the name it was recorded with, however the parser, [meetings.aliases] or the
    town's known boards have changed since: its name is read again from its title (Calendar.title_body).
    A listing whose "Download Agenda" link names an Agenda Center listing of the same day (agenda_listing)
    shares one name with it, so the two are one meeting (pipeline/listings.py), where the names share a
    word that isn't only a kind of body (distinct_words): a calendar entry that links another board's
    agenda keeps its own name. The calendar's listing takes the Agenda Center's name ("Beverly Retirement
    Board" takes "Contributory Retirement Board"), except where the Agenda Center names no more than a
    board's subcommittee ("Airport Commission Subcommittee", subcommittee_of: agendacenter.body_for) and
    the calendar names a subcommittee too ("Beverly Regional Airport Commission Subcommittee on Mission"):
    then the Agenda Center's listing takes the calendar's, which says which subcommittee, if no other
    calendar listing links it. A calendar listing titled by its subject, not a board, then takes the name of
    the board whose meeting it's part of (subject_boards), and is described in filed. recorded: each
    listing's board as saved before this run, so a listing this run named from its title and filed back
    under that board isn't counted as renamed. Returns how many were renamed."""
    known = identity.known_boards(store, town)
    renamed = 0
    linkers: dict[str, int] = {}
    for meeting in store.values():
        if meeting.get("agenda_listing"):
            linkers[meeting["agenda_listing"]] = linkers.get(meeting["agenda_listing"], 0) + 1
    names: dict[str, str] = {}
    for meeting in store.values():
        calendar = next((c for c in town_calendars if c.owns(meeting)), None)
        if calendar is None:
            continue
        body = meeting["body"]
        if calendar.title_body and meeting["id"] not in seen:
            body = known_body(normalize_body(calendar.title_body(meeting), aliases), known, town)
        linked = store.get(meeting.get("agenda_listing") or "")
        if (linked and linked["date"] == meeting["date"] and linked["body"] != body
                and distinct_words(linked["body"], town) & distinct_words(body, town)):
            if linked.get("subcommittee_of") and agendacenter.SUBCOMMITTEE.search(body):
                if linkers.get(linked["id"]) == 1:
                    linked["body"] = body
                    renamed += 1
            else:
                body = linked["body"]
        if calendar.title_body:
            names[meeting["id"]] = body
        elif body != meeting["body"]:
            meeting["body"] = body
            renamed += 1
    for i, (board, line) in subject_boards(store, names, town).items():
        names[i] = board
        if filed is not None:
            filed.append(line)
    for i, body in names.items():
        meeting = store[i]
        if body != meeting["body"]:
            renamed += body != (recorded or {}).get(i)
            meeting["body"] = body
    return renamed


# A word that names a kind of public body, or a body by itself, spelled as clerks spell it ("Commision",
# "Committe"). A calendar listing whose title has none, nor the name of a board the town has recorded, is
# titled by its subject, not its board: "FY27 Residential Factor Public Hearing" (Malden's calendar,
# 2026-11-10), the City Council's hearing at its 7 PM meeting.
BODY_WORD = re.compile(r"\b(?:boards?|(?:sub-?)?com+it+e+s?|com+is+ions?|com+is+ioners?|councils?|authority|"
                       r"authorities|trusts?|trustees|departments?|associations?|task force|ZBA|selectboard|selectmen|"
                       r"aldermen|assessors|registrars|town meeting|caucus|delegation|panel|group|team|district|"
                       r"agency|corporation|collaborative|cabinet|legislature|assembly|convention)\b", re.I)
# A word for a public body that meets, in a calendar event's title (matches, with boards_only): the narrower
# part of BODY_WORD, without the words a community event's title has as often as a board's ("Recreation
# Department Egg Hunt", "Book Group", "Historical Association Lecture").
BOARD_WORD = re.compile(r"\b(?:boards?|(?:sub-?)?com+it+e+s?|com+is+ions?|com+is+ioners?|councils?|authority|"
                        r"authorities|trusts?|trustees|task force|ZBA|selectboard|selectmen|aldermen|assessors|"
                        r"registrars|town meeting|teams?|districts?)\b", re.I)
# What a listing titled by its subject says it is: a hearing, or another kind of session a board holds within
# its meeting. A name that says neither ("Youth Advisory") may be a board's, and stays its own.
SUBJECT_KIND = re.compile(r"\b(?:hearings?|workshops?|work sessions?|presentations?|forums?|briefings?|"
                          r"informational|info sessions?|listening sessions?)\b", re.I)


def by_time(store: dict, key) -> tuple[Counter, dict[tuple[str, str], list[dict]]]:
    """How many listings name each board (key(m): its identity.board_key), and the listings that give a start
    time, by their day and time. A listing the calendar no longer shows still names its meeting's time."""
    count: Counter = Counter()
    at: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for m in store.values():
        count[key(m)] += 1
        if m.get("start_time"):
            at[(m["date"], m["start_time"])].append(m)
    return count, at


def subject_boards(store: dict, names: dict[str, str], town: str) -> dict[str, tuple[str, str]]:
    """The calendar listings (names: those whose board is read from their title, to the board read) titled by
    their subject, each with the board whose meeting it's part of and a line for the run's status. A name is a
    subject's when every listing under it is such a calendar listing, each starts on the day and at the time
    of a meeting of one other board, as another listing gives them, each title says it's a hearing or another
    session held within a meeting (SUBJECT_KIND), and none names a board: neither its title nor its name after
    [meetings.aliases] (names_a_board), so an alias can keep a board's name. As Malden's
    calendar listed its tax classification hearing on the dates of the City Council's 7 PM meetings, it's a
    hearing held at that board's meeting: each listing is that board's, so the two are one meeting
    (pipeline/identity.py, by its time). A name with a listing at no other board's meeting, or at two boards'
    meetings, is left as it is."""
    key = lambda m: identity.board_key(names.get(m["id"], m["body"]), town)
    count, at = by_time(store, key)
    under: dict[str, list[dict]] = defaultdict(list)
    for m in store.values():
        under[key(m)].append(m)
    # Names whose listings are all a calendar's, each at another board's listing's time, and none of whose
    # titles or names names a board (looked at last: the time rules out most names).
    subjects = {k for k, ms in under.items()
                if all(m["id"] in names and m.get("start_time")
                       and any(key(o) != k for o in at[(m["date"], m["start_time"])]) for m in ms)
                and all(SUBJECT_KIND.search(m.get("title") or "") for m in ms)
                and not any(names_a_board(m.get("title") or "", k, count, town) or BODY_WORD.search(names[m["id"]])
                            for m in ms)}
    found = {}
    for k in sorted(subjects):
        boards = {}
        for m in under[k]:
            there = {key(o): names.get(o["id"], o["body"]) for o in at[(m["date"], m["start_time"])]
                     if key(o) != k and key(o) not in subjects}
            if len(there) != 1:
                break
            boards[m["id"]] = next(iter(there.values()))
        else:
            for m in under[k]:
                found[m["id"]] = (boards[m["id"]],
                                  f"{m['id']} ({m['date']} {m['start_time']}): {names[m['id']]} -> {boards[m['id']]}")
    return found


def names_a_board(title: str, own: str, count: Counter, town: str) -> bool:
    """Whether a listing's title names a board: a word for one (BODY_WORD), or a board another listing names
    (count: every board key recorded, own: the listing's), as identity.board_key compares names."""
    if BODY_WORD.search(title):
        return True
    text = f" {identity.board_key(title, town)} "
    return any(k and k != own and f" {k} " in text for k in count)


def seen_once_beside_another(store: dict, town: str, since: str) -> list[dict]:
    """Listings from since on whose board no other listing names and that start on the day and at the time of
    another board's meeting, newest first: a meeting listed by its subject, or under a name no other source
    gives its board, that subject_boards didn't file under that board's meeting (its title names a board, or
    two boards meet then). Kept in the run's status, and counted in the network's report of meetings
    (pipeline/document_gaps.py), to be looked at."""
    key = lambda m: identity.board_key(m["body"], town)
    count, at = by_time(store, key)
    found = []
    for (day, time), group in sorted(at.items(), reverse=True):
        if day < since:
            continue
        for m in sorted(group, key=lambda m: m["id"]):
            others = sorted({o["body"] for o in group if key(o) != key(m)})
            if count[key(m)] == 1 and others:
                found.append({"id": m["id"], "date": day, "start_time": time, "board": m["body"], "beside": others})
    return found


def recheck_due(meeting: dict, now: str) -> bool:
    """Whether a saved agenda is downloaded again: the meeting is today or in the next AGENDA_RECHECK_DAYS."""
    today = date.fromisoformat(now[:10])
    return today.isoformat() <= meeting["date"] <= (today + timedelta(days=AGENDA_RECHECK_DAYS)).isoformat()


def fetch_agenda(client, meeting: dict, details: dict, storage, now: str, recheck: bool = False,
                 packets: bool = False) -> None:
    """Save the agenda the details name (agenda_id, agenda_url) as the meeting's latest, if it isn't saved yet.

    Most sources give a revised agenda a new id (an Agenda Center's posting time, a new file). With recheck,
    for a source whose id names the document and not its revision (an Archive Center's ADID, whose file the
    city can replace), an agenda already saved is downloaded again in the AGENDA_RECHECK_DAYS before the
    meeting. When its content changed, it's saved as a new version, "<id>-<first 8 of its hash>"; when it's
    an earlier version again (the city put it back), that version becomes the latest again. A recheck that
    fails keeps the saved agenda, and isn't an error: the next run tries again.

    With packets (the Agenda Center's reader's; the city calendar's links to an Agenda Center agenda don't
    use it), an agenda that's only its items' headings and their files' names (agendacenter.cover()), or blank, is
    saved as its packet, which has those files, when the packet has more pages (agendacenter.agenda_packet()). Not
    with recheck: a packet is put together when it's asked for, so its bytes differ each time, and every recheck would save
    a new version."""
    if packets and recheck:
        raise ValueError("fetch_agenda: packets can't be rechecked (a packet's bytes differ each time it's made)")
    agenda_id = details.get("agenda_id")
    if not agenda_id:
        return
    agendas = meeting.setdefault("agendas", [])
    versions = [a for a in agendas if a["id"] == agenda_id or a.get("revision_of") == agenda_id]
    if versions and not (recheck and recheck_due(meeting, now)):
        return
    try:
        response = client.get(details["agenda_url"])
        content, converted = response.content, None
        if wordfile.is_docx(content):
            # Saved as a PDF of its text (pipeline/wordfile.py); the page links the saved copy. The same text
            # is the same agenda (wordfile.unchanged), so a Word file saved again unchanged isn't a revision.
            content, converted = wordfile.to_pdf(content), "docx"
        if not content.startswith(b"%PDF"):
            raise FetchError(f"agenda {agenda_id} is not a PDF or a Word (.docx) file")
    except FetchError as e:
        if versions:
            return
        e.file_url = details["agenda_url"]   # the file that failed, for the run's failed_files (run())
        raise
    source_url = details["agenda_url"]
    if packets and not converted:
        try:
            packet = agendacenter.agenda_packet(client, content, details["agenda_url"], last_chance(meeting, now))
        except FetchError:
            if versions:
                return
            raise
        if packet:
            response, content, source_url = packet
    sha = hashlib.sha256(content).hexdigest()
    if versions and wordfile.unchanged(versions[-1], content, converted, storage, "agendas"):
        return
    earlier = next((a for a in versions if a["sha256"] == sha), None)
    if earlier:
        # Moved to the end, as the latest; a meeting combined from several listings orders its agendas by
        # when they were fetched (listings.combine), so it's fetched now.
        agendas.remove(earlier)
        record_change(meeting, "agenda", agendas[-1]["id"], earlier["id"], now)
        earlier.setdefault("first_fetched_at", earlier["fetched_at"])
        agendas.append({**earlier, "fetched_at": now})
        return
    doc_id = f"{agenda_id}-{sha[:8]}" if versions else agenda_id
    disposition = response.headers.get("content-disposition", "")
    filename = re.search(r'filename="?([^";]+)', disposition)
    doc = save_document(storage, "agendas", doc_id, content, now, sha,
                        **({"revision_of": agenda_id} if versions else {}), source_url=source_url,
                        original_filename=filename.group(1).strip() if filename else None,
                        **({"converted_from": converted} if converted else {}))
    # The agenda posted as a file, after the same agenda typed into the meeting's page (save_page_agenda), takes
    # its place as the latest without being a revision of it.
    add_document(meeting, "agendas", "agenda", doc, now, track=not all(a.get("from_page") for a in agendas))


# How close to the meeting a packet that still can't be had (the site timing out or failing) stops being waited
# for: the Agenda Center's agendas are fetched only for meetings from today on (agenda_center_calendar), so
# once the day has passed, nothing would be saved at all. 0: the meeting's own day, the last run that asks.
PACKET_LAST_CHANCE_DAYS = 0


def last_chance(meeting: dict, now: str) -> bool:
    """Whether the meeting is within PACKET_LAST_CHANCE_DAYS of now (or past): its agenda is saved this run, as a
    list of its files if its packet can't be had."""
    return meeting.get("date", "") <= (date.fromisoformat(now[:10]) + timedelta(days=PACKET_LAST_CHANCE_DAYS)).isoformat()


# What an event page's description has to be a meeting's agenda (page_agenda).
AGENDA_WORD = re.compile(r"\bagenda\b", re.I)
# How to join the meeting, which a notice has as much as an agenda does: not what the meeting takes up.
JOINING = re.compile(r"\b(?:zoom|webinar|meeting id|passcode|password|dial(?:-in)?|join|one.tap)\b|https?://|www\.|"
                     r"(?:\+1[\s.-]?)?\(?\b\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b|\+\d{10,}", re.I)
# A notice of a hearing, which can be as long as an agenda.
NOTICE = re.compile(r"\bnotice of (?:a )?(?:public )?hearing\b|\blegal notice\b|\bhereby given\b", re.I)
# A page that says the agenda is to come, or that the meeting is off.
NOT_YET = re.compile(r"\bagenda (?:will be|to be|is to be) (?:posted|published|available)|\bagenda to follow\b|"
                     r"\bagenda forthcoming\b", re.I)
CANCELLED_LINE = re.compile(r"^\W*(?:cancel+ed|cancellation)\b", re.I)
PAGE_AGENDA_LINES = 3
PAGE_AGENDA_CHARS = 150
# A description this long, without how to join, is an agenda whether or not it says so (Needham's Planning
# Board's never does).
UNNAMED_AGENDA_CHARS = 600


def page_agenda(lines: list[str]) -> bool:
    """Whether an event page's description is the meeting's agenda: what the meeting takes up, beyond how to
    join it, at least PAGE_AGENDA_LINES lines and PAGE_AGENDA_CHARS characters of it, and saying "agenda" (or
    UNNAMED_AGENDA_CHARS of it); not a page saying the agenda is to come, the meeting is cancelled, or a
    hearing will be held (a legal notice)."""
    substance = [line for line in lines if not JOINING.search(line)]
    size = sum(len(line) for line in substance)
    text = " ".join(lines)
    if NOT_YET.search(text) or NOTICE.search(text) or any(CANCELLED_LINE.search(line) for line in lines[:3]):
        return False
    return (len(substance) >= PAGE_AGENDA_LINES and size >= PAGE_AGENDA_CHARS
            and (bool(AGENDA_WORD.search(text)) or size >= UNNAMED_AGENDA_CHARS))


def save_page_agenda(meeting: dict, lines: list[str], page_url: str, storage, now: str) -> bool:
    """Save the agenda typed into a CivicPlus calendar event's page (its description) as a PDF of its lines,
    for a town whose boards post their agendas that way ([meetings.civicplus] agenda_text): when the page links
    no agenda file, the meeting has no agenda saved from a file,
    and the text says it's an agenda (page_agenda). Saved again, as a new version recorded in the meeting's
    history, when the text changes. Returns whether it saved one."""
    agendas = meeting.get("agendas", [])
    if not page_agenda(lines) or any(not a.get("from_page") for a in agendas):
        return False
    content = wordfile.text_pdf(lines, "Publick (from the agenda on a city web page)")
    latest = agendas[-1] if agendas else None
    if wordfile.unchanged(latest, content, "html", storage, "agendas"):
        return False
    sha = hashlib.sha256(content).hexdigest()
    earlier = next((a for a in agendas if a["sha256"] == sha), None)
    if earlier:
        # The text put back as it was: that version is the latest again.
        agendas.remove(earlier)
        record_change(meeting, "agenda", latest["id"], earlier["id"], now)
        agendas.append({**earlier, "fetched_at": now})
        return True
    doc = save_document(storage, "agendas", f"page-{meeting['id']}-{sha[:8]}", content, now, sha, from_page=True,
                        source_url=page_url, original_filename=None, converted_from="html")
    add_document(meeting, "agendas", "agenda", doc, now)
    return True


def adopt_drive_meeting(store: dict, event: dict) -> dict | None:
    """A meeting first recorded from documents in Google Drive (see
    fetch_drive_meetings) that has now appeared on the calendar. It becomes the
    calendar's record, keeping its page address and documents; the title and
    time are the calendar's, not changes to record."""
    for key, m in list(store.items()):
        if (m.get("source") == "drive" and not m.get("variant") and m["date"] == event["date"]
                and slugify(m["body"]) == slugify(event["body"])):
            del store[key]
            for field in ("source", "source_name", "variant", "title", "start_time", "end_time"):
                m.pop(field, None)
            m["id"] = event["id"]
            store[event["id"]] = m
            return m
    return None


@dataclass
class Calendar:
    """One place the city lists its meetings.

    events(client, today, store) returns the meetings it lists now. owns(meeting)
    says whether a recorded meeting came from it, so one that drops off can be
    marked as removed. details(client, meeting, storage, stamp), if any, reads
    an upcoming meeting's own page; wants(meeting, store, today), if given, says
    whether that page is worth a request this run. title_body(meeting), if given,
    is the board the calendar's parser reads from a recorded meeting's title, so
    a record no longer listed is named as a new listing would be (rename()). unmatched, if given, lists
    the titles of the last events() that read like meetings but name none of the calendar's boards,
    kept in the run's status so a board's new committee isn't left out unseen. rejected, if given, lists by
    reason the document links of the last events() it left out (ical.event_documents), kept in the run's status the same way. past_link(client, meeting,
    storage, stamp), if given, reads a past meeting's own page for the other listing it links (its agenda
    in an Agenda Center, agenda_listing), once (PAST_LINK_DAYS); past_limit, if set, is how many past_link a run asks
    for, counted apart from the other calendars' past pages (max_past_pages: an Agenda Center's past agendas), with those it left
    for later counted in the run's status (past_waiting). filed_by_title, if given, lists the
    listings of the last events() filed under a committee their title names, not under the board the source
    files them under (an Agenda Center's category: agendacenter.body_for), kept in the run's status
    (FILED_BY_TITLE) so a wrong filing is seen in the status, not only on the site. videos(client, today), if
    given, reads only the recordings its listings of the last VIDEO_DAYS days link, in one request, by listing
    id (video_links()), for the recordings run, which comes between the daily runs. on_page, if set by
    events(), is how many entries the source lists, past ones too, where events() keeps only those in a window
    ahead (a year's schedule of dates): a calendar is taken as broken when that count drops to none, not when
    the window ahead is empty because the source's last listed date has passed. table is the config table it's
    read by ("meetings.civicclerk", "schedule_meetings"), noted with its kind of error when it fails
    (http.note_failed_source()) so the daily alert names that source, not another of the town's. last is set by
    run() before events(): the calendar's status from its last successful check, for one that reads only part of
    its source on some runs (an Agenda Center: agenda_center_calendar()). Such a calendar's events() sets before,
    what the part it read this run listed last time, which it's judged broken against in place of the status's
    count, and kept, what its status keeps besides, over what run() gives (its listed and filed_by_title counts,
    of the whole source)."""
    name: str
    events: Callable[..., list[dict]]
    owns: Callable[[dict], bool]
    details: Callable[..., None] | None = None
    wants: Callable[..., bool] | None = None
    title_body: Callable[[dict], str] | None = None
    unmatched: list[str] | None = None
    rejected: dict[str, list[str]] | None = None
    past_link: Callable[..., None] | None = None
    filed_by_title: list[str] | None = None
    past_wants: Callable[..., bool] | None = None
    past_limit: int | None = None
    videos: Callable[..., dict[str, dict]] | None = None
    on_page: int | None = None
    table: str | None = None
    last: dict | None = None
    before: int | None = None
    kept: dict | None = None


# How many listings of each kind the run's status names, after the count of them all: a calendar's filed under
# a committee their title names (Calendar.filed_by_title), and those filed under the board whose meeting they
# share their time with (rename()).
FILED_BY_TITLE = 10
# How many of a calendar's notes with a status word the run's status keeps (status_notes()).
STATUS_NOTES = 10


def status_notes(notes: list[dict], today: str) -> tuple[list[dict], int]:
    """A calendar's listings whose note has a status word no stamp reads (civicplus.status_note()), as the run's
    status keeps them, and how many notes there are, each text once. A text many listings share (a town's
    "Meetings may be cancelled due to weather" on every event) is one entry, its nearest listing's, with how many
    more ("more"), so it doesn't fill the list. The nearest upcoming first, then the latest past, STATUS_NOTES of
    them."""
    by_text: dict[str, list[dict]] = {}
    for n in notes:
        by_text.setdefault(n["note"], []).append(n)
    def nearest(group: list[dict]) -> dict:
        ahead = sorted((n for n in group if n["date"] >= today), key=lambda n: (n["date"], n["id"]))
        return ahead[0] if ahead else max(group, key=lambda n: (n["date"], n["id"]))
    kept = [dict(nearest(g), **({"more": len(g) - 1} if len(g) > 1 else {})) for g in by_text.values()]
    ahead = sorted((n for n in kept if n["date"] >= today), key=lambda n: (n["date"], n["id"]))
    past = sorted((n for n in kept if n["date"] < today), key=lambda n: (n["date"], n["id"]), reverse=True)
    return (ahead + past)[:STATUS_NOTES], len(kept)


def matches(settings: dict, title: str) -> bool:
    """Whether a calendar entry is a public meeting, by the calendar's
    include_pattern and exclude_pattern (both optional). With boards_only, a title
    is kept when it has a word for a public body (BOARD_WORD), or else matches
    include_pattern, which then adds the town's own names to the engine's words."""
    include, exclude = settings.get("include_pattern"), settings.get("exclude_pattern")
    if settings.get("boards_only"):
        kept = bool(BOARD_WORD.search(title)) or bool(include and re.search(include, title, re.I))
    else:
        kept = not include or bool(re.search(include, title, re.I))
    return kept and not (exclude and re.search(exclude, title, re.I))


# How far ahead a CivicPlus calendar's event pages are read for the Agenda Center listing their
# "Download Agenda" link names: a board posts its agenda a week or less before it meets.
AGENDA_LINK_DAYS = 14
# How many days before a meeting a CivicPlus calendar's agenda, already saved, is downloaded again
# (fetch_agenda's recheck): the city can replace the Archive Center file under the same ADID, as
# Gloucester's City Council's was the day before its meeting of 2026-11-24, moving two public hearings.
# One request a run for each meeting this close, on top of its event page, which is read anyway.
AGENDA_RECHECK_DAYS = 7
# How many past listings' pages a run reads for the agenda they link (Calendar.past_link), unless the town sets
# [meetings] max_past_pages: apart from max_event_pages, which the upcoming meetings' pages count toward. A day's
# new past listings are a few; the rest is a town's first runs, which reach back PAST_LINK_DAYS over a few days.
PAST_PAGES = 20
# How far back a calendar's past listings have their event pages read, once each, for the agenda they link
# (Calendar.past_link): the window of the network's report of meetings listed twice
# (document_gaps.WINDOW_DAYS). A listing the calendar showed only after its meeting, or recorded before the
# link was read, is put together with its agenda this way.
PAST_LINK_DAYS = 90


def civicplus_title_body(meeting: dict) -> str:
    """The board a CivicPlus calendar's title names, as parse_title() reads it now: the recorded title is
    the event's, without its time or status, which parse_title() leaves out anyway."""
    return civicplus.parse_title(meeting.get("title") or "")["body"]


def civicplus_calendar(config: dict) -> Calendar:
    """The CivicPlus calendar feed, with each event page's location and agenda."""
    source = config["meetings"]
    base_url = source["base_url"]

    def events(client, today, store):
        feed = client.get(base_url.rstrip("/") + "/" + source["calendar_feed"].lstrip("/"))
        return [e for e in civicplus.parse_calendar_feed(feed.content, base_url) if matches(source, e["title"])]

    def details(client, meeting, storage, stamp):
        page = client.get(meeting["source_url"])
        found = civicplus.parse_event_page(page.text, base_url)
        merge(meeting, {k: found[k] for k in ("location_name", "address", "remote_url") if found.get(k)}, stamp, track=True)
        fetch_agenda(client, meeting, found, storage, stamp, recheck=True)

    return Calendar("city calendar", events, lambda m: m.get("source", "calendar") == "calendar" and not m["id"].startswith("dnn-"),
                    details, title_body=civicplus_title_body)


def civicplus_list_calendar(config: dict) -> Calendar:
    """A CivicPlus city calendar's list view ([meetings.civicplus]), month by month: this
    month and months_ahead (default 2) more, one request each. Only the city's calendars
    named in `calendars` are read ("City Meetings"), or all of them; include_pattern and
    exclude_pattern pick the public meetings among their events. A town with an Agenda
    Center gets its agendas there, so its event pages aren't read; another reads each
    upcoming meeting's page for its online link and its agenda, as from the feed.

    The newer calendar's list (civicplus.parse_day_list) gives no address, so a meeting it
    lists gets its address from its own page (page_address): read with the page's other
    details, and, in a town with an Agenda Center, when the address isn't known or may have
    changed (wants_address)."""
    source = config["meetings"]
    settings = source["civicplus"]
    base_url = settings.get("base_url", source.get("base_url"))
    wanted = {c.lower() for c in settings.get("calendars", [])}
    # The patterns can be given in [meetings], as for the feed.
    rules = {k: settings.get(k, source.get(k)) for k in ("include_pattern", "exclude_pattern", "boards_only")}

    def events(client, today, store):
        month, found, moved = today.replace(day=1), {}, []
        for _ in range(settings.get("months_ahead", 2) + 1):
            for e in civicplus.parse_list(client.get(civicplus.list_url(base_url, month)).text, base_url):
                if (not wanted or e["calendar"].lower() in wanted) and matches(rules, e["raw_title"]):
                    e.pop("calendar"), e.pop("calendar_id")
                    recorded = store.get(e["id"])
                    if ("address" not in e and recorded and e["date"] >= today.isoformat()
                            and (recorded.get("location_name") or "") != e["location_name"]):
                        moved.append(recorded)
                    found[e["id"]] = e
            month = (month + timedelta(days=32)).replace(day=1)
        # An upcoming meeting listed without an address, at another place than recorded, isn't at the address
        # recorded with that place. It is set aside until the meeting's page is read (page_address), once every
        # month has been read, so a calendar that fails partway leaves the record as it was. A past meeting's
        # page may not be read again, so its address stays.
        for recorded in moved:
            if recorded.get("address"):
                recorded["address_before"] = recorded.pop("address")
        return list(found.values())

    def page_address(meeting, found, stamp):
        """The address on the page of a meeting the newer calendar lists. One set aside when the place
        changed (events()) is put back first, so what the page gives is recorded as one change from it: none
        when the new place is at the same address (another room of the building), and its removal when the
        page gives no address. Otherwise a page without one changes nothing."""
        if not civicplus.on_newer_calendar(meeting.get("source_url")):
            return
        before = meeting.pop("address_before", None)
        if before is not None:
            meeting["address"] = before
        address = found.get("address", "")
        if meeting.get("address") in found.get("address_readings", ()):
            address = meeting["address"]
        if address or before is not None:
            merge(meeting, {"address": address}, stamp, track=True)

    def wants_address(meeting, today):
        """Whether a meeting the newer calendar lists has its page read for its address: one whose place
        changed; one with no address, once for the place it is listed at (address_checked); and one with no
        named place in the next AGENDA_LINK_DAYS days, which only its page says the whereabouts of."""
        if not civicplus.on_newer_calendar(meeting.get("source_url")):
            return False
        named = meeting.get("location_name", "")
        if "address_before" in meeting:
            return True
        if not meeting.get("address"):
            return meeting.get("address_checked") != named
        return not named and today.isoformat() <= meeting["date"] <= (today + timedelta(days=AGENDA_LINK_DAYS)).isoformat()

    def details(client, meeting, storage, stamp):
        found = civicplus.parse_event_page(client.get(meeting["source_url"]).text, base_url)
        merge(meeting, {k: found[k] for k in ("remote_url",) if found.get(k)}, stamp, track=True)
        page_address(meeting, found, stamp)
        fetch_agenda(client, meeting, found, storage, stamp, recheck=True)
        if settings.get("agenda_text") and not found.get("agenda_url"):
            save_page_agenda(meeting, found.get("description", []), meeting["source_url"], storage, stamp)

    def text_past_link(client, meeting, storage, stamp):
        """A past meeting's page, read once (PAST_LINK_DAYS) for the agenda typed into it: a meeting recorded
        before agenda_text was set, or listed only after it was held. Only one with no agenda (past_wants): a
        page changed after the meeting (its recording linked, a note added) isn't a revised agenda."""
        found = civicplus.parse_event_page(client.get(meeting["source_url"]).text, base_url)
        if not found.get("agenda_url"):
            save_page_agenda(meeting, found.get("description", []), meeting["source_url"], storage, stamp)

    def read_link(client, meeting, stamp):
        """The page of a meeting in a town with an Agenda Center: its address, and the listing its agenda link names."""
        found = civicplus.parse_event_page(client.get(meeting["source_url"]).text, base_url)
        page_address(meeting, found, stamp)
        if civicplus.on_newer_calendar(meeting.get("source_url")):
            # A page that gives no address for this place isn't read for one again (wants_address).
            if meeting.get("address"):
                meeting.pop("address_checked", None)
            else:
                meeting["address_checked"] = meeting.get("location_name", "")
        if found.get("agenda_center_id"):
            meeting["agenda_listing"] = f"agendacenter-{found['agenda_center_id']}"
        return found

    def agenda_link(client, meeting, storage, stamp):
        # A town with an Agenda Center has its agendas there: the page is read for the listing its
        # "Download Agenda" link names, which can be filed under another name for the board (rename()).
        found = read_link(client, meeting, stamp)
        merge(meeting, {k: found[k] for k in ("remote_url",) if found.get(k)}, stamp, track=True)

    def past_link(client, meeting, storage, stamp):
        read_link(client, meeting, stamp)

    def wants_link(meeting, store, today):
        if wants_address(meeting, today):
            return True
        # Otherwise only a meeting the next AGENDA_LINK_DAYS days, whose link isn't known yet, and whose board
        # the Agenda Center doesn't list that day by the same name: the rest are put together already.
        if meeting.get("agenda_listing") or meeting["date"] > (today + timedelta(days=AGENDA_LINK_DAYS)).isoformat():
            return False
        key = identity.board_key(meeting["body"], town)
        return not any(m.get("source") == "agendacenter" and m["date"] == meeting["date"]
                       and identity.board_key(m["body"], town) == key for m in store.values())

    town = config.get("town", {}).get("name", "")
    owns = lambda m: m.get("source", "calendar") == "calendar" and m["id"].isdigit()
    if "agenda_center" in source:
        return Calendar("city calendar", events, owns, agenda_link, wants_link, civicplus_title_body,
                        past_link=past_link)
    # The older calendar's pages have the description (civicplus.description_lines); the newer one's don't.
    def no_agenda(meeting, store):
        return not meeting.get("agendas") and not civicplus.on_newer_calendar(meeting.get("source_url"))

    return Calendar("city calendar", events, owns, details, title_body=civicplus_title_body,
                    past_link=text_past_link if settings.get("agenda_text") else None, past_wants=no_agenda)


# How many calendar months before the current one an Agenda Center's listing is read from on the days between its
# whole reads (agenda_center_calendar()): minutes are mostly posted within a few months of their meeting; those posted
# later are found by the whole read, once a week (FULL_READ_DAYS).
RECENT_MONTHS = 3
# How often, in days, an Agenda Center's listing is read whole, from `since`. Each town's day is its own
# (full_read_day()), so a network's whole reads are spread over the week.
FULL_READ_DAYS = 7


def recent_start(today: date) -> date:
    """The first day of the month RECENT_MONTHS before today's."""
    month = today.year * 12 + today.month - 1 - RECENT_MONTHS
    return date(month // 12, month % 12 + 1, 1)


def full_read_day(key: str, today: date) -> date:
    """The latest day, today or before it, of a town's weekly whole read of its Agenda Center: a day of the week
    taken from a hash of key (the town's slug), so it stays the same from run to run and differs between towns."""
    offset = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % FULL_READ_DAYS
    return today - timedelta(days=(today.toordinal() - offset) % FULL_READ_DAYS)


def full_read_due(last: dict, since: str, key: str, today: date) -> bool:
    """Whether an Agenda Center's listing is read whole this run, from since, by its status from the last run
    (last): where no whole read is recorded since the town's last day for one (full_read_day()), the first run of
    that day or the next run after a missed one; where the last whole read was from another since; and where what it
    kept (older) isn't whole."""
    older = last.get("older")
    try:
        if older["since"] != since or date.fromisoformat(older["before"]).isoformat() != older["before"]:
            return True
        counts = (last.get("recent"), older["listed"], older["filed_by_title"]["count"])
        if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
            return True
        if not all(isinstance(row, str) for row in older["filed_by_title"]["rows"]):
            return True
        return str(last["full_read"]) < full_read_day(key, today).isoformat()
    except (KeyError, TypeError, ValueError):
        return True


# How many past agendas an Agenda Center's past_agendas asks for a run (max_past_agendas_per_run), the newest
# first: a busy town's first runs reach back as far as these allow before the oldest pass PAST_LINK_DAYS.
MAX_PAST_AGENDAS = 20
# How many runs a past agenda that fails (not refused by the site: a timeout, HTTP 5xx, not a PDF) is tried on.
PAST_AGENDA_TRIES = 3


def agenda_center_calendar(config: dict) -> Calendar:
    """Every board's agendas in a CivicPlus Agenda Center ([meetings.agenda_center])."""
    source = config["meetings"]
    settings = source["agenda_center"]
    excluded = {c.lower() for c in settings.get("exclude_categories", [])}
    town = config.get("town", {}).get("name", "")
    filed_by_title: list[str] = []

    def events(client, today, store):
        # The whole listing from `since`, one search a calendar month (agendacenter.search()), on the town's day of
        # the week (full_read_due()): a board can post its minutes months after the meeting (Lawrence's), and a
        # meeting is only known to have minutes from this listing. The other days, only the months from the
        # first of RECENT_MONTHS before the last whole read's on. What the whole read listed before that first day
        # is kept in the status (older), so the counts it gives are of the whole listing either way.
        last = calendar.last or {}
        since = settings["since"]
        end = today + timedelta(days=settings.get("days_ahead", 60))
        older = None if full_read_due(last, since, config.get("slug") or settings["base_url"], today) else last["older"]
        start = date.fromisoformat(older["before"] if older else since)
        rows = agendacenter.search(client, settings["base_url"], start, end)
        # The boards the town's other sources list each day, the calendars' read this run among them: a row
        # whose title names one of its category's board's committees listed that day is filed under it, so
        # the two listings are one meeting (agendacenter.body_for).
        listed: dict[str, set[str]] = {}
        for m in store.values():
            if m.get("source") != "agendacenter":
                listed.setdefault(m["date"], set()).add(m["body"])
        aliases, committees = source.get("aliases", {}), settings.get("committees", {})
        found = []
        filed_by_title.clear()
        filed_days = []
        for r in rows:
            if r["category"].lower() in excluded:
                continue
            event = agendacenter.to_event(r, aliases, committees, sorted(listed.get(r["date"], ())), town)
            # Filed by the day's other listings, not by the category (or the town's committees) alone.
            if event["body"] != (filed := agendacenter.body_for(r, aliases, committees)):
                filed_by_title.append(f"{event['id']} ({r['date']}): {filed} -> {event['body']}")
                filed_days.append(r["date"])
            found.append(event)
        if older:
            # Judged by what the same months listed last time, not by the whole listing's count.
            calendar.before = last.get("recent", 0)
            calendar.kept = {
                "full_read": last["full_read"], "older": older, "recent": len(found),
                "listed": older["listed"] + len(found),
                "filed_by_title": {"count": older["filed_by_title"]["count"] + len(filed_by_title),
                                   "rows": sorted(filed_by_title + older["filed_by_title"]["rows"])[:FILED_BY_TITLE]}}
        else:
            before = max(recent_start(today), start).isoformat()
            earlier = [line for line, day in zip(filed_by_title, filed_days, strict=True) if day < before]
            calendar.before = None
            calendar.kept = {
                "full_read": today.isoformat(),
                "older": {"since": since, "before": before, "listed": sum(e["date"] < before for e in found),
                          "filed_by_title": {"count": len(earlier), "rows": sorted(earlier)[:FILED_BY_TITLE]}},
                "recent": sum(e["date"] >= before for e in found)}
        return found

    def details(client, meeting, storage, stamp):
        fetch_agenda(client, meeting, meeting, storage, stamp, packets=True)

    def past_agenda(client, meeting, storage, stamp):
        # A past meeting's agenda, which details() saves only while the meeting is today or ahead: with
        # past_agendas, one whose meeting was held before the town's first run, or listed only after it. One the
        # site refuses (HTTP 4xx, not 408 or 429) is reported once; another failure is tried on PAST_AGENDA_TRIES
        # runs, then left, so it doesn't hold the newest-first queue for the 90 days. A browser check or a rate
        # limit, where no request may have been sent, counts no try (run() stops asking for the run).
        try:
            fetch_agenda(client, meeting, meeting, storage, stamp, packets=True)
        except (BrowserCheck, RateLimited):
            raise
        except Exception as e:
            meeting["past_agenda_tries"] = meeting.get("past_agenda_tries", 0) + 1
            # Refused: another process's cool-down on the address, with no request sent.
            refused = (isinstance(e, FetchError) and not isinstance(e, Refused) and e.kind == "http"
                       and e.status is not None and 400 <= e.status < 500 and e.status not in (408, 429))
            if refused or meeting["past_agenda_tries"] >= PAST_AGENDA_TRIES:
                meeting["agenda_link_checked"] = stamp
            raise

    def without_documents(meeting, store):
        # Only a meeting with no agenda saved and no minutes, saved or posted: where minutes are posted,
        # fetch_minutes saves them, and they're what the meeting's summary is made from. (run() also passes over
        # one whose meeting another listing has documents for: past_limit.)
        return not meeting.get("agendas") and not meeting.get("minutes") and not meeting.get("minutes_url")

    calendar = Calendar("Agenda Center", events, lambda m: m.get("source") == "agendacenter", details,
                        filed_by_title=filed_by_title,
                        past_link=past_agenda if settings.get("past_agendas") else None, past_wants=without_documents,
                        past_limit=settings.get("max_past_agendas_per_run", MAX_PAST_AGENDAS))
    return calendar


def civicclerk_calendar(config: dict) -> Calendar:
    """Meetings on the city's CivicClerk portal ([meetings.civicclerk])."""
    source = config["meetings"]
    settings = source["civicclerk"]
    states = {config["town"]["state"]: config["town"]["state_abbr"]}
    # A town that collects documents ([meetings] documents, default true) saves
    # agendas here and minutes in pipeline.fetch_minutes.
    api_url = settings["api_url"] if source.get("documents", True) else None

    def events(client, today, store):
        since = date.fromisoformat(settings["since"])
        # The first run collects every meeting since `since`. Later runs re-read
        # the last few weeks and everything ahead, where changes happen. So does
        # the first run after documents are turned on, for earlier meetings' files.
        # So does the first run that reads notices (notice_url), which re-reads every meeting once:
        # older ones were listed with their notice as an agenda.
        recorded = [m for m in store.values() if m.get("source") == "civicclerk"]
        if (recorded and (not api_url or any("agenda_id" in m for m in recorded))
                and any("notice_url" in m for m in recorded)):
            since = max(since, today - timedelta(days=settings.get("recheck_days", 60)))
        url, found = civicclerk.events_url(settings["api_url"], since), []
        for _ in range(settings.get("max_pages", 200)):
            data = client.get(url).json()
            found += civicclerk.parse_events(data, settings["portal_url"], source.get("boards", []), source.get("aliases", {}),
                                             states, api_url, settings.get("board_from_category", False))
            url = civicclerk.next_page(data)
            if not url:
                break
        # Only to days_ahead (default 90) days out, as the other readers: portals list placeholders a
        # year or more ahead (South Kingstown's to 2028), which the city often moves or renames before
        # they come. One recorded beyond it with no documents yet is forgotten, and comes back in range.
        ahead = (today + timedelta(days=settings.get("days_ahead", 90))).isoformat()
        for key in [k for k, m in store.items() if m.get("source") == "civicclerk" and m["date"] > ahead
                    and not any(m.get(f) for f in ("agenda_id", "agendas", "minutes_id", "minutes"))]:
            del store[key]
        return [e for e in found if e["date"] <= ahead and matches(settings, e["title"])]

    def details(client, meeting, storage, stamp):
        fetch_agenda(client, meeting, meeting, storage, stamp)

    def videos(client, today):
        # Only the events of today and the VIDEO_DAYS before that link a recording, which the API filters, newest
        # first: one page (15 events) holds them where a town's boards meet a few times a week, and the next pages
        # are read where they meet more (every board held in Zoom links its recording).
        url = civicclerk.events_url(settings["api_url"], today - timedelta(days=VIDEO_DAYS), today + timedelta(days=1),
                                    linked=True)
        found = []
        for _ in range(settings.get("max_pages", 200)):
            data = client.get(url).json()
            found += civicclerk.parse_events(data, settings["portal_url"], source.get("boards", []),
                                             source.get("aliases", {}))
            url = civicclerk.next_page(data)
            if not url:
                break
        return {e["id"]: {k: e[k] for k in VIDEO_FIELDS if k in e} for e in found if linked_recording(e)}

    return Calendar("CivicClerk", events, lambda m: m.get("source") == "civicclerk", details if api_url else None,
                    videos=videos)


def legistar_calendar(config: dict) -> Calendar:
    """Meetings in the city's Legistar system ([meetings.legistar]), through its public API: every body
    it lists, or those matching include_pattern and exclude_pattern."""
    source = config["meetings"]
    settings = source["legistar"]
    api = settings.get("api_url") or legistar.api_url(settings["client"])
    # A town that collects documents ([meetings] documents, default true) saves
    # agendas here and minutes in pipeline.fetch_minutes.
    documents = source.get("documents", True)

    def events(client, today, store):
        # The first run collects every meeting since `since`; later runs re-read the last
        # recheck_days (default 60) days and everything ahead, where changes happen.
        since = date.fromisoformat(str(settings["since"]))
        if any(m.get("source") == "legistar" for m in store.values()):
            since = max(since, today - timedelta(days=settings.get("recheck_days", 60)))
        found = []
        for page in range(settings.get("max_pages", 20)):
            data = client.get(legistar.events_url(api, since, page * legistar.PAGE)).json()
            found += legistar.parse_events(data, source.get("boards", []), source.get("aliases", {}), documents)
            if len(data) < legistar.PAGE:
                break
        ahead = (today + timedelta(days=settings.get("days_ahead", 90))).isoformat()
        return [e for e in found if e["date"] <= ahead and matches(settings, e["title"])]

    def details(client, meeting, storage, stamp):
        fetch_agenda(client, meeting, meeting, storage, stamp)

    return Calendar("Legistar", events, lambda m: m.get("source") == "legistar", details if documents else None)


def primegov_calendar(config: dict) -> Calendar:
    """Meetings on the city's PrimeGov portal ([meetings.primegov]), through its public API: every
    board it lists, or those matching include_pattern and exclude_pattern."""
    source = config["meetings"]
    settings = source["primegov"]
    client_name = settings["client"]
    documents = source.get("documents", True)
    patterns = {k: settings[f"{k}_pattern"] for k in ("agenda", "minutes") if f"{k}_pattern" in settings}

    def events(client, today, store):
        # The first run reads every year's past meetings since `since`; later runs this year's (and
        # last year's while recheck_days, default 60, reach back into it), and the meetings ahead.
        since = date.fromisoformat(str(settings["since"]))
        if any(m.get("source") == "primegov" for m in store.values()):
            since = max(since, today - timedelta(days=settings.get("recheck_days", 60)))
        data = []
        for year in range(since.year, today.year + 1):
            data += client.get(primegov.archived_url(client_name, year)).json()
        data += client.get(primegov.upcoming_url(client_name)).json()
        found = {}
        for e in primegov.parse_meetings(data, client_name, source.get("boards", []), source.get("aliases", {}),
                                         documents, **patterns):
            found[e["id"]] = e
        ahead = (today + timedelta(days=settings.get("days_ahead", 90))).isoformat()
        return [e for e in found.values() if since.isoformat() <= e["date"] <= ahead and matches(settings, e["title"])]

    def details(client, meeting, storage, stamp):
        fetch_agenda(client, meeting, meeting, storage, stamp)

    return Calendar("PrimeGov", events, lambda m: m.get("source") == "primegov", details if documents else None)


def dnn_calendar(config: dict) -> Calendar:
    """Meetings on a DotNetNuke city calendar ([meetings.dnn]), month by month."""
    source = config["meetings"]
    settings = source["dnn"]
    calendar_url = settings["calendar_url"]
    # Meetings this calendar links to CivicClerk are collected from CivicClerk.
    portal = source.get("civicclerk", {}).get("portal_url")
    documents = source.get("documents", True)

    def events(client, today, store):
        month = today.replace(day=1)
        if not any(m["id"].startswith("dnn-") for m in store.values()):
            month = date.fromisoformat(settings.get("since", month.isoformat())).replace(day=1)
        last = today.replace(day=1)
        for _ in range(settings.get("months_ahead", 1)):
            last = (last + timedelta(days=32)).replace(day=1)
        found = {}
        while month <= last:
            page = client.get(dnn.month_url(calendar_url, settings["module_id"], month))
            for e in dnn.parse_month(page.text, calendar_url, source.get("boards", []), source.get("aliases", {})):
                links = e.pop("links")
                if (portal and any(link["url"].startswith(portal) for link in links)) or not matches(settings, e["title"]):
                    continue
                e["documents_url"] = next((link["url"] for link in links if "agenda" in link["text"].lower()), None)
                if documents:
                    e.update(dnn.agenda_file(links, e["date"]) or {})
                found[e["id"]] = e
            month = (month + timedelta(days=32)).replace(day=1)
        return list(found.values())

    def details(client, meeting, storage, stamp):
        merge(meeting, dnn.parse_event_page(client.get(meeting["source_url"]).text), stamp, track=True)
        if documents:
            fetch_agenda(client, meeting, meeting, storage, stamp)

    return Calendar("city calendar", events, lambda m: m["id"].startswith("dnn-"), details)


def file_list_calendar(config: dict) -> Calendar:
    """A town website's meetings calendar and its documents page of every board's
    agendas and minutes ([meetings.file_list]): one request for the documents page
    and one for each month, this month and months_ahead (default 1). Documents
    count from `since`; only the boards in [meetings] boards are collected."""
    source = config["meetings"]
    settings = source["file_list"]
    boards, aliases = source.get("boards", []), source.get("aliases", {})
    if not boards:
        raise SystemExit("[meetings.file_list] needs [meetings] boards: the boards to collect.")
    listed_boards = {words(b) for b in boards}
    documents = source.get("documents", True)

    def events(client, today, store):
        month, listed = today.replace(day=1), []
        for _ in range(settings.get("months_ahead", 1) + 1):
            page = client.get(filelist.month_url(settings["calendar_url"], month))
            listed += [e for e in filelist.parse_month(page.text, settings["calendar_url"], boards, aliases)
                       if words(normalize_body(e["body"], aliases)) in listed_boards]
            month = (month + timedelta(days=32)).replace(day=1)
        files = filelist.parse_documents(client.get(settings["documents_url"]).text, settings["documents_url"])
        found = filelist.meeting_documents(files, boards, aliases, settings["since"])
        folders = {words(b) for f in files if (b := filelist.folder_board(f["folders"][0], boards, aliases))}
        filelist.adopt(store, listed)
        recorded = [m for m in store.values() if m.get("source") == filelist.SOURCE]
        return filelist.combine(listed, found, recorded, settings["documents_url"], folders)

    def details(client, meeting, storage, stamp):
        # A calendar meeting's own page gives its location; it is read once.
        if "location_name" not in meeting and meeting["source_url"] != settings["documents_url"]:
            merge(meeting, filelist.parse_event_page(client.get(meeting["source_url"]).text), stamp, track=True)
        if documents:
            fetch_agenda(client, meeting, meeting, storage, stamp)

    def past_agenda(client, meeting, storage, stamp):
        # A past meeting's agenda that wasn't saved while the meeting was upcoming, once (PAST_LINK_DAYS). A file
        # that isn't an agenda the engine reads (not a PDF or a Word file) is reported once, not asked for each run.
        try:
            fetch_agenda(client, meeting, meeting, storage, stamp)
        except FetchError as e:
            if e.kind is None:
                meeting["agenda_link_checked"] = stamp
            raise

    def no_agenda(meeting, store):
        return bool(meeting.get("agenda_id")) and not meeting.get("agendas")

    return Calendar("town website", events, lambda m: m.get("source") == filelist.SOURCE, details,
                    past_link=past_agenda if documents else None, past_wants=no_agenda)


def adopt_dated(store: dict, meeting: dict) -> None:
    """Move a meeting a feed whose UIDs change (Westbrook's) stored under one of its UIDs to its dated id,
    keeping its record (its address, first_seen and history): a stored meeting of the feed's on the
    same date, of the same board, that isn't under a dated id."""
    if meeting["id"] in store:
        return
    old = next((i for i, m in store.items() if m.get("source") == ical.SOURCE and not ical.DATED.match(i)
                and (m["date"], m["body"]) == (meeting["date"], meeting["body"])), None)
    if old:
        store[meeting["id"]] = {**store.pop(old), "id": meeting["id"]}


def ical_calendar(config: dict) -> Calendar:
    """A school district's (or another body's) calendar feed ([ical_meetings]): the meetings of its
    `board` and `committees` (and `bodies`, ical.body_for), from `since` to days_ahead (default 90)
    days out, one request. A repeating event is each of its meetings in that time. With uid_changes
    (a feed whose UIDs change each time it's read), a meeting's id is its date and board
    (ical.dated_id), and one stored under a UID it was read with before moves to it. Titles in that
    time that read like a meeting (ical.MEETING_LIKE) but are none of these are its unmatched.

    An event's agenda and minutes links (ical.event_documents) are its meeting's, but for a file meetings of two
    boards link (ical.shared_across_boards); the links left out are the calendar's rejected, by reason. An upcoming
    meeting's agenda is saved, and saved again if it changes in the AGENDA_RECHECK_DAYS before the meeting (a Google
    Doc is edited in place), under its own id (ical.agenda_id); a past meeting's links are the document archive's
    (pipeline/document_archive.py). A file that isn't to be had (a sign-in page, or Google's 401, 403, 404 or 410)
    isn't linked, nor asked for again for UNAVAILABLE_DAYS (unavailable_links), and is counted in rejected as
    unavailable meanwhile; once its meeting is past it isn't linked at all, and the archive reads it from
    unavailable_links. Minutes linked from a meeting not yet held are another meeting's (rejected as other_date), then
    and once it's past (early_minutes)."""
    settings = config["ical_meetings"]
    unmatched: list[str] = []
    rejected: dict[str, list[str]] = {}

    def events(client, today, store):
        last = today + timedelta(days=settings.get("days_ahead", 90))
        ahead = last.isoformat()
        found = []
        unmatched.clear()
        rejected.clear()
        feed = client.get(settings["ical_url"]).text
        meetings = []
        for event in ical.parse_events(feed, until=last, tz=ZoneInfo(config["site"]["timezone"])):
            meeting = ical.to_meeting(event, settings.get("bodies", {}), settings.get("board"),
                                      settings.get("committees", []))
            if meeting is None:
                if (settings["since"] <= event["date"] <= ahead and ical.MEETING_LIKE.search(event["title"])
                        and not ical.NOT_A_MEETING.search(event["title"])):
                    unmatched.append(event["title"])
                continue
            meetings.append(meeting)
        shared = ical.shared_across_boards(meetings)
        for meeting in meetings:
            listed = settings["since"] <= meeting["date"] <= ahead
            for why, name in meeting.pop("rejected_links", []):
                if listed:
                    rejected.setdefault(why, []).append(name)
            for field in ("agenda_url", "minutes_url"):
                if meeting.get(field) and ical.link_key(meeting[field]) in shared:
                    if listed:
                        rejected.setdefault(ical.OTHER_BOARDS, []).append(f"{meeting['body']} {meeting['date']}")
                    del meeting[field]
            if settings.get("uid_changes"):
                ids = {m["id"] for m in found}
                meeting["id"] = ical.dated_id(meeting["date"], meeting["body"])
                if meeting["id"] in ids:
                    meeting["id"] = ical.dated_id(meeting["date"], meeting["body"], meeting["start_time"] or "0000")
                adopt_dated(store, meeting)
            stored = store.get(meeting["id"]) or {}
            # A link stored before another board's meeting linked the same file is no longer the meeting's (a copy
            # saved stays, unlinked): merge() keeps a field the listing no longer gives.
            for field in ("agenda_url", "minutes_url"):
                if stored.get(field) and ical.link_key(stored[field]) in shared:
                    stored[field] = None
            # Nor is a file held back as unavailable, for the archive to read (document_archive.wanted).
            held = stored.get("unavailable_links") or {}
            for url in [u for u in held if ical.link_key(u) in shared]:
                del held[url]
            # A meeting not yet held (today's included) has no minutes of its own: those it links are an earlier
            # meeting's, to approve, and are remembered (early_minutes) so they aren't taken as its own once it's past.
            upcoming = meeting["date"] >= today.isoformat()
            early = stored.get("early_minutes") or {}
            early_keys = {ical.link_key(u) for u in early}
            url = meeting.get("minutes_url")
            if url and (upcoming or ical.link_key(url) in early_keys):
                if listed:
                    rejected.setdefault(ical.OTHER_DATE, []).append(f"{meeting['body']} {meeting['date']} minutes")
                if upcoming and url not in early:
                    meeting["early_minutes"] = {**early, url: today.isoformat()}
                del meeting["minutes_url"]
            if stored.get("minutes_url") and (upcoming or ical.link_key(stored["minutes_url"]) in early_keys):
                stored["minutes_url"] = None
            url = meeting.get("agenda_url")
            if url and unavailable(stored, url, meeting["date"], today):
                # Counted while it's held back for now; a past meeting's is the archive's.
                if listed and upcoming:
                    rejected.setdefault(ical.UNAVAILABLE, []).append(url)
                del meeting["agenda_url"]
                if stored.get("agenda_url") == url:   # linked before (merge() keeps a field the listing leaves out)
                    stored["agenda_url"] = None
            if listed:
                found.append({**meeting, "source_url": meeting["source_url"] or settings["page_url"],
                              "source_name": settings["source_name"]})
        return found

    def details(client, meeting, storage, stamp):
        url = meeting["agenda_url"]
        try:
            fetch_agenda(PublicFiles(client), meeting,
                         {"agenda_id": ical.agenda_id(meeting["id"], url), "agenda_url": finalsite.download_url(url)},
                         storage, stamp, recheck=True)
        except Unavailable:
            # Not linked, nor asked for again for a while: a sign-in page isn't the meeting's agenda.
            meeting.setdefault("unavailable_links", {})[url] = stamp
            meeting["agenda_url"] = None
            return
        # Had now (shared since, or posted): linked, after the meeting too.
        if (meeting.get("unavailable_links") or {}).pop(url, None) and not meeting["unavailable_links"]:
            del meeting["unavailable_links"]

    def wants(meeting, store, today):
        url = meeting.get("agenda_url")
        if not url or meeting.get("status") == "cancelled":
            return False
        saved = any(a["id"] == ical.agenda_id(meeting["id"], url) or a.get("revision_of") == ical.agenda_id(
            meeting["id"], url) for a in meeting.get("agendas", []))
        return not saved or recheck_due(meeting, today.isoformat())

    return Calendar(settings["source_name"], events, lambda m: m.get("source") == ical.SOURCE, details, wants,
                    unmatched=unmatched, rejected=rejected)


# How long a link that wasn't to be had (a sign-in page, or gone) isn't asked for again: a file may be shared, or
# posted again, since.
UNAVAILABLE_DAYS = 30


def unavailable(stored: dict, url: str, day: str, today: date) -> bool:
    """Whether a meeting's link (its meeting on day) is held back as not to be had (PublicFiles, unavailable_links):
    an upcoming meeting's for UNAVAILABLE_DAYS, after which it's linked and asked for again; a past meeting's for
    good, as only an upcoming meeting's agenda is asked for here. The document archive reads a past meeting's from
    unavailable_links, and keeps its own record of what it can't have."""
    when = (stored.get("unavailable_links") or {}).get(url)
    if not when:
        return False
    return day < today.isoformat() or date.fromisoformat(when[:10]) > today - timedelta(days=UNAVAILABLE_DAYS)


class Counted:
    """A client that counts the requests asked of it (asked), for a limit on requests rather than on meetings: an
    upcoming meeting's details() that ask for nothing (its agenda saved already) count toward no limit."""

    def __init__(self, client):
        self.client = client
        self.asked = 0

    def get(self, *args, **kwargs):
        self.asked += 1
        return self.client.get(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.client, name)


class Unavailable(FetchError):
    """A file that isn't to be had at its link: a sign-in page, Google's 401 or 403 (not shared), or Google's 404 or
    410 (a Google Doc linked by its Drive address, which Drive doesn't download)."""


class PublicFiles:
    """A client whose answer for a file is the file itself (pipeline/document_archive.fetch_file): a large Drive
    file's download confirmed, and a sign-in page, or Google's 401, 403, 404 or 410, raised as Unavailable. Any
    other page Google gives in place of the file (its quota's), another site's 401, 403 or 404 (a file linked before
    it's posted, or a firewall's answer to a reader it doesn't know), and a site's refusal of the reader (a browser
    check, a network block) are errors tried again."""

    def __init__(self, client):
        self.client = client

    def get(self, url: str):
        from pipeline import document_archive
        try:
            content = document_archive.fetch_file(self.client, url)
        except document_archive.NotPublic as e:
            raise Unavailable(str(e)) from e
        except FetchError as e:
            # A plain HTTP error, not a refusal of the reader (BrowserCheck, NetworkBlock, Refused, which carry a 403).
            if (type(e) is FetchError and e.kind == "http" and e.status in (401, 403, 404, 410)
                    and urlsplit(url).hostname in document_archive.GOOGLE_HOSTS):
                raise Unavailable(str(e)) from e
            raise
        return SimpleNamespace(content=content, headers={})


def schedule_calendar(config: dict) -> Calendar:
    """A page listing a board's meeting dates for the year ([schedule_meetings]): its upcoming
    dates, to days_ahead (default 60) days out, one request. Every date the page lists for a board, past ones
    too, is its on_page: a schedule whose last date has passed, the next one not yet posted, lists none ahead
    without having broken. A page whose newest date is more than days_ahead past has gone a whole window
    without listing a meeting in it, so it's taken as no longer kept up: an error, every run until it lists
    newer dates."""
    settings = config["schedule_meetings"]

    def events(client, today, store):
        page = client.get(settings["url"]).text
        window = settings.get("days_ahead", 60)
        dates = {day for day, _ in schedule.board_dates(page, settings)}
        calendar.on_page = len(dates)
        if dates and max(dates) < (today - timedelta(days=window)).isoformat():
            raise ValueError(f"the page's newest date, {max(dates)}, is more than {window} days past")
        return schedule.meetings(page, settings, today.isoformat(), (today + timedelta(days=window)).isoformat())

    calendar = Calendar(f"{settings['source_name']} schedule", events, lambda m: m.get("source") == schedule.SOURCE)
    return calendar


def recording_calendar(config: dict, data_dir: Path) -> Calendar:
    """Town Meeting's sessions the town's calendars don't list, made from their recordings
    ([recording_meetings], pipeline/recording_meetings.py): read from data/meetings/recordings.json, no request."""
    def events(client, today, store):
        return recording_meetings.meetings(data_dir, config[recording_meetings.TABLE])

    return Calendar("Town Meeting recordings", events, lambda m: m.get("source") == recording_meetings.SOURCE,
                    table=recording_meetings.TABLE)


def calendars(config: dict) -> list[Calendar]:
    """The town's meeting calendars, by the tables in [meetings]."""
    source = config["meetings"]
    found = []

    def add(table: str, calendar: Calendar) -> None:
        calendar.table = table  # set on the calendar made, not a copy: its events() may refer to it
        found.append(calendar)

    if "civicplus" in source:
        add("meetings.civicplus", civicplus_list_calendar(config))
    elif "calendar_feed" in source:
        add("meetings.calendar_feed", civicplus_calendar(config))
    if "agenda_center" in source:
        add("meetings.agenda_center", agenda_center_calendar(config))
    if "civicclerk" in source:
        add("meetings.civicclerk", civicclerk_calendar(config))
    if "legistar" in source:
        add("meetings.legistar", legistar_calendar(config))
    if "primegov" in source:
        add("meetings.primegov", primegov_calendar(config))
    if "dnn" in source:
        add("meetings.dnn", dnn_calendar(config))
    if "file_list" in source:
        add("meetings.file_list", file_list_calendar(config))
    if "ical_meetings" in config:
        add("ical_meetings", ical_calendar(config))
    if "schedule_meetings" in config:
        add("schedule_meetings", schedule_calendar(config))
    return found


# A listing's recording, as its reader gives it: the YouTube video and where in it the meeting starts, or the
# recording's share in Zoom's cloud (pipeline/zoom.py).
VIDEO_FIELDS = ("video_id", "video_start", "zoom_url")


def linked_recording(listing: dict) -> bool:
    """Whether a listing links its recording: a YouTube video or a Zoom share."""
    return bool(listing.get("video_id") or listing.get("zoom_url"))
# Days back, before today, a calendar's videos() reads: a recording is linked the night of its meeting, or a
# day or two after.
VIDEO_DAYS = 3


def video_links(config: dict, client, today: date) -> tuple[dict[str, dict], list[str]]:
    """The recordings the town's listings of today and the VIDEO_DAYS before link now, by listing id
    (VIDEO_FIELDS), from each of its calendars whose reader can read them alone (Calendar.videos): a request
    each. Nothing is saved: the daily run records them with the rest of each listing. And the errors, a
    calendar's each."""
    links, errors = {}, []
    if "meetings" not in config:
        return links, errors
    try:
        readers = [c for c in calendars(config) if c.videos]
    except Exception as e:  # a table its reader can't take: the daily run reports it
        return links, [f"video links: {e!r}"]
    for calendar in readers:
        try:
            links.update(calendar.videos(client, today))
        except Exception as e:  # one calendar's failure leaves the links as the daily run saved them
            errors.append(f"{calendar.name} video links: {e}" if isinstance(e, FetchError)
                          else f"{calendar.name} video links: {e!r}")
    return links, errors


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    """Update the meetings store. Returns a summary for logging."""
    tz = ZoneInfo(config["site"]["timezone"])
    now = now or datetime.now(tz)
    stamp = now.isoformat(timespec="seconds")
    today = now.date()
    source = config["meetings"]
    aliases = source.get("aliases", {})

    store = load_store(data_dir)
    # Each listing's board as saved, so one this run names again and files back under it isn't renamed.
    recorded = {i: m["body"] for i, m in store.items()}
    storage = open_documents(config, data_dir)
    status_path = meetings_dir(data_dir) / "status.json"
    previous = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    # Each calendar's last successful check, kept when a check fails.
    checked = {name: c for name, c in previous.get("calendars", {}).items()}
    # The agendas that failed to download, by address, from one run to the next (revize.Tries): a file that fails on
    # every try is reported (downloads_failing), where the run's errors are only warnings.
    tries = revize.Tries(previous.get("failed_files"), today.isoformat())
    errors, failed = list(tries.notes), []
    # The calendars whose site refused automated readers this run (a browser check or a network block), with the
    # boards they list: the site's freshness row and notes name them (pipeline/browser_checks.py).
    refused: dict[str, dict] = {}
    seen: dict[str, Calendar] = {}
    # The calendars read this run, for whether their documents have stopped coming (quiet_calendars()).
    read: list[Calendar] = []
    new_count = 0
    # Each board's name as first recorded, so one listed in two places is one board.
    known = identity.known_boards(store, config["town"]["name"])
    # Meetings made from recordings are read with the calendars, but don't count toward when the meetings were
    # last checked (status): a recording comes days after its meeting.
    made = [recording_calendar(config, data_dir)] if recording_meetings.TABLE in config else []
    for calendar in calendars(config) + made:
        calendar.last = checked.get(calendar.name) or {}
        try:
            events = calendar.events(client, today, store)
        except Exception as e:  # a page it can't read, or can't parse: the other calendars still count
            # Keep what is recorded; the site shows when meetings were last checked.
            errors.append(f"{calendar.name}: {e}" if isinstance(e, FetchError) else f"{calendar.name}: {e!r}")
            failed.append(calendar.name)
            note_failed_source(calendar.table or "", calendar.name, e)
            if isinstance(e, BrowserCheck):
                refused[calendar.name] = {"kind": e.kind, "hosts": refused_hosts(e), "table": calendar.table,
                                          "boards": boards_listed(
                    store, calendar.owns, today, config.get("meetings", {}).get("governing_body"))}
            continue
        # A calendar that listed meetings and now lists none has most likely broken (a moved page, a
        # changed layout), not emptied: it counts as failed, every run until it lists meetings again. One that
        # keeps only the entries ahead of today counts what its page lists (Calendar.on_page).
        last = checked.get(calendar.name) or {}
        before = last.get("on_page", last.get("listed", 0)) if calendar.before is None else calendar.before
        if not (len(events) if calendar.on_page is None else calendar.on_page) and before:
            errors.append(f"{calendar.name}: lists no meetings, after {before} last time")
            failed.append(calendar.name)
            note_failed_source(calendar.table or "", calendar.name)
            continue
        checked[calendar.name] = {"updated_at": stamp, "listed": len(events)}
        read.append(calendar)
        if calendar.on_page is not None:
            checked[calendar.name]["on_page"] = calendar.on_page
        if calendar.unmatched:
            checked[calendar.name]["unmatched"] = sorted(set(calendar.unmatched))
        if calendar.rejected:
            checked[calendar.name]["rejected_links"] = {why: sorted(set(names))
                                                        for why, names in sorted(calendar.rejected.items())}
        if calendar.filed_by_title is not None:
            # Every listing it lists now, not only this run's new ones: a jump from one run to the next is
            # a board's rows filed anew.
            checked[calendar.name]["filed_by_title"] = {"count": len(calendar.filed_by_title),
                                                         "rows": sorted(calendar.filed_by_title)[:FILED_BY_TITLE]}
        if calendar.kept:
            checked[calendar.name].update(calendar.kept)
        # Listings whose note (a CivicPlus event's description) has a status word the reader didn't read as the
        # meeting's status (civicplus.status_note()): kept in the run's status, for the network's report
        # (pipeline/document_gaps.py), so a cancellation written another way is seen, not missed.
        notes = []
        for event in events:
            seen[event["id"]] = calendar
            event["body"] = known_body(normalize_body(event["body"], aliases), known, config["town"]["name"])
            known.setdefault(identity.board_key(event["body"], config["town"]["name"]), event["body"])
            event.pop("raw_title", None)
            if note := event.pop("status_note", None):
                notes.append({"id": event["id"], "date": event["date"], "board": event["body"], "note": note})
            meeting = store.get(event["id"]) or adopt_drive_meeting(store, event)
            if meeting is None:
                meeting = store[event["id"]] = {
                    "id": event["id"],
                    "first_seen": stamp,
                    "slug": unique_slug(f"{event['date']}-{slugify(event['body'])}", store),
                }
                new_count += 1
            merge(meeting, {**event, "listed": True}, stamp, track=True)
            meeting["last_seen"] = stamp
        if notes:
            checked[calendar.name]["status_notes"], checked[calendar.name]["status_notes_count"] = \
                status_notes(notes, today.isoformat())

        # A future meeting that drops off its calendar while other meetings on
        # or after its date are still listed was most likely removed by the city.
        latest_listed = max((e["date"] for e in events), default=None)
        for meeting in store.values():
            if meeting["id"] in seen or not meeting.get("listed", True) or not calendar.owns(meeting):
                continue
            if meeting["date"] >= today.isoformat() and latest_listed and meeting["date"] <= latest_listed:
                merge(meeting, {"listed": False}, stamp, track=True)

    # Event pages hold details the listing leaves out (location, agenda). Only
    # upcoming meetings are re-checked, so a run makes a few dozen requests at most: a page each, and the
    # agenda of those in the next AGENDA_RECHECK_DAYS from a source whose agendas are rechecked. Only a meeting
    # whose details() asked for something counts toward max_event_pages: one whose agenda is saved already (a
    # portal's, read from its listing) costs nothing, so a busy portal's meetings further ahead are still reached.
    pages = 0
    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"])):
        calendar = seen.get(meeting["id"])
        if not calendar or not calendar.details or meeting["date"] < today.isoformat():
            continue
        if calendar.wants and not calendar.wants(meeting, store, today):
            continue
        if pages >= source.get("max_event_pages", 40):
            break
        counted = Counted(client)
        try:
            calendar.details(counted, meeting, storage, stamp)
            meeting["checked_at"] = stamp
        except Exception as e:  # one meeting's page doesn't stop the rest, or the save
            errors.append(str(e) if isinstance(e, FetchError) else f"{meeting['id']}: {e!r}")
            failed_file(tries, e)
        pages += counted.asked > 0

    # A past listing's page, read once for the agenda it links, up to max_past_pages (PAST_PAGES) a run, apart
    # from the upcoming meetings' max_event_pages, so a town with that many upcoming meetings still reads them:
    # newest first, back PAST_LINK_DAYS, and only one whose board the Agenda Center doesn't list that day by the
    # same name (wants). A page that's gone (404, 410) isn't asked for again. A calendar with a past_limit (an
    # Agenda Center's past agendas) counts its own, and what it leaves waits.
    oldest = (today - timedelta(days=PAST_LINK_DAYS)).isoformat()
    past_pages = 0
    town_calendars = calendars(config)
    asked: dict[str, int] = {}
    waiting: dict[str, int] = {}
    # For a calendar with its own limit: the listings whose meeting (as the kept identities place it, by the
    # same rules the site's pages are made by) another listing has an agenda or minutes for, which the site
    # shows; a past link would only give it a second agenda.
    shown: set[str] = set()
    if any(c.past_link and c.past_limit is not None for c in town_calendars):
        documented = lambda m: m.get("agendas") or m.get("minutes") or m.get("minutes_url")
        for entry in ((identity.load(data_dir) or {}).get("meetings") or {}).values():
            listings = [i for i in entry.get("listings", []) if i in store]
            if any(documented(store[i]) for i in listings):
                shown.update(i for i in listings if not documented(store[i]))
    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"]), reverse=True):
        if (not oldest <= meeting["date"] < today.isoformat() or meeting.get("agenda_listing")
                or meeting.get("agenda_link_checked") or not meeting.get("source_url")):
            continue
        calendar = next((c for c in town_calendars if c.past_link and c.owns(meeting)), None)
        # A calendar with its own limit that failed to list this run isn't asked again for its past agendas.
        if (not calendar or (calendar.past_limit is None and past_pages >= source.get("max_past_pages", PAST_PAGES))
                or (calendar.past_limit is not None and (calendar.name in failed or meeting["id"] in shown))
                or (calendar.wants and not calendar.wants(meeting, store, today))
                or (calendar.past_wants and not calendar.past_wants(meeting, store))):
            continue
        if calendar.past_limit is not None and asked.get(calendar.name, 0) >= calendar.past_limit:
            waiting[calendar.name] = waiting.get(calendar.name, 0) + 1
            continue
        counted = Counted(client)
        try:
            if calendar.past_limit is not None:
                asked[calendar.name] = asked.get(calendar.name, 0) + 1
            calendar.past_link(counted, meeting, storage, stamp)
            meeting["agenda_link_checked"] = stamp
        except FetchError as e:
            if e.status in (404, 410):
                meeting["agenda_link_checked"] = stamp
            errors.append(str(e))
            failed_file(tries, e)
            # A refusal of the reader (a browser check) is never worked around, and a rate limit (or a 429 or 503
            # its retries didn't outlast) is waited out: a calendar with its own limit asks for no more this run.
            if (calendar.past_limit is not None
                    and (isinstance(e, (BrowserCheck, RateLimited)) or e.status in (429, 503))):
                asked[calendar.name] = calendar.past_limit
        except Exception as e:  # one meeting's page doesn't stop the rest, or the save
            errors.append(f"{meeting['id']}: {e!r}")
        past_pages += calendar.past_limit is None and counted.asked > 0

    for calendar in town_calendars:
        if calendar.past_link and calendar.past_limit is not None and calendar.name in checked and calendar.name not in failed:
            checked[calendar.name]["past_waiting"] = waiting.get(calendar.name, 0)
    quiet = quiet_calendars(read, store, today.isoformat())
    for name, found in quiet.items():
        checked[name]["documents_missing"] = found
    # An agenda saved now has worked, whatever failed before; those that failed on every try are the files that
    # stopped downloading, judged by the town's own history (documents_missing.downloads_failing()).
    for document in (d for m in store.values() for d in m.get("agendas", [])):
        tries.worked(document.get("source_url") or "")
    try:
        downloads = documents_missing.downloads_failing(revize.given_up_files(tries.kept()), list(store.values()),
                                                        today.isoformat())
    except Exception as e:  # a record it can't judge never costs the run what it read
        print(f"::warning::Couldn't judge whether the files have stopped downloading: {e!r}")
        downloads = None

    filed: list[str] = []
    renamed = rename(store, town_calendars, aliases, config["town"]["name"], seen, recorded, filed)
    beside = seen_once_beside_another(store, config["town"]["name"], (today - timedelta(days=PAST_LINK_DAYS)).isoformat())
    save_store(data_dir, store, config)
    names = [c.name for c in calendars(config)]
    checked = {name: c for name, c in checked.items() if name in names}
    # Meetings are as fresh as the calendar checked longest ago, so the site's
    # "checked" date and the stale-data alert (pipeline/freshness.py) notice
    # one calendar failing day after day. One never checked counts from the last update.
    since_last = previous.get("updated_at", stamp)
    # The day the runs started having errors, one after another (as a platform reader's status keeps it,
    # pipeline/meeting_reader.py), for the daily alert (pipeline/alerts.py reader_errors()): a calendar's link that
    # fails on every run is named after a week, not only warned of in each run's log.
    failing_since = errors_since({"errors": errors}, previous, today.isoformat())
    status = {
        "updated_at": min([checked[n]["updated_at"] if n in checked else since_last for n in names], default=stamp),
        # This run's time, whatever the calendars': what's said of the run (its errors) is this run's
        # (pipeline/document_gaps.py readers_health()).
        "run_at": stamp,
        "listed_in_feed": sum(checked[n]["listed"] for n in names if n in checked and n not in failed),
        "calendars": checked,
        "new_meetings": new_count,
        "event_pages_checked": pages,
        "past_pages_checked": past_pages,
        # Recorded listings given another board's name this run than they were saved with (rename()).
        "renamed": renamed,
        # Calendar listings titled by their subject, filed under the board whose meeting they share their
        # day and time with (subject_boards): every one recorded, the newest named.
        "filed_with_meeting": {"count": len(filed), "listings": sorted(filed, key=listing_day, reverse=True)[:FILED_BY_TITLE]},
        # Listings from PAST_LINK_DAYS days ago on whose board is named only once, at the time of another
        # board's meeting, left under their own name (seen_once_beside_another): all of them, for the network's
        # report (pipeline/document_gaps.py).
        "seen_once_beside_another": beside,
        # Meetings whose agenda was replaced this run (a revised one, from any source): a town whose count stays
        # high may be one whose city serves a different file for each download.
        "agendas_revised": sum(h["field"] == "agenda" and h["at"] == stamp for m in store.values() for h in m.get("history", [])),
        "requests": getattr(client, "request_count", None),
        "errors": errors,
        # Each agenda that failed to download, with its tries (revize.Tries): the run record reports those given up.
        "failed_files": tries.kept(),
        **({"downloads_failing": downloads} if downloads else {}),
        **({"errors_since": failing_since} if failing_since else {}),
        "failed_calendars": failed,
        **({"refused_calendars": refused} if refused else {}),
        # Calendars that list meetings but whose documents have stopped coming (quiet_calendars()).
        **({"documents_missing": quiet} if quiet else {}),
    }
    save_json(status_path, status)
    return status


def quiet_calendars(read: list[Calendar], store: dict, today: str) -> dict[str, dict]:
    """The calendars read this run that still list meetings but whose documents have stopped coming, each judged by
    its own meetings in the store (documents_missing.quiet_stretch()), by name, each noted with its kind of error
    (http.note_failed_source()). One whose source only dates meetings (meeting_sources.DATES_ONLY: a calendar feed, a
    page of dates, a recording) isn't judged."""
    found = {}
    elsewhere = documents_missing.documented_days(store)
    for calendar in read:
        if meeting_sources.source_of_table(calendar.table or "") in meeting_sources.DATES_ONLY:
            continue
        try:
            missing = documents_missing.quiet_stretch([m for m in store.values() if calendar.owns(m)], today,
                                                      elsewhere)
        except Exception as e:  # a record it can't judge never costs the run what it read
            print(f"::warning::Couldn't judge whether {calendar.name}'s documents have stopped: {e!r}")
            continue
        if missing:
            found[calendar.name] = missing
            note_failed_source(calendar.table or "", calendar.name, kind=DOCUMENTS_MISSING)
    return found


# The boards a refused calendar is said to list (boards_listed()): those with a meeting from it within this many days.
REFUSED_BOARDS_DAYS = 365


def failed_file(tries: revize.Tries, error: Exception) -> None:
    """Keep an agenda's failed download (fetch_agenda() names its address) among the run's failed_files."""
    url = getattr(error, "file_url", None)
    if url and isinstance(error, FetchError) and not isinstance(error, Refused):
        tries.failed(url, error)


def refused_hosts(error: Exception) -> list[str]:
    """The host a refusal names (the client's message starts with the address it was refused at)."""
    found = re.match(r"https?://([^/:\s]+)", str(error))
    return [found.group(1).lower()] if found else []


def boards_listed(store: dict, owns: Callable[[dict], bool], today: date, governing: str | None = None) -> list[str]:
    """The boards whose recorded meetings came from a calendar within the last REFUSED_BOARDS_DAYS days: what a
    calendar the site refuses would have kept current. The governing body first ([meetings] governing_body, or a
    name of one, meeting_names.GOVERNING), then those with the most meetings."""
    oldest = (today - timedelta(days=REFUSED_BOARDS_DAYS)).isoformat()
    counts: Counter = Counter()
    unread: Counter = Counter()
    for m in store.values():
        try:
            if m.get("body") and str(m.get("date") or "") >= oldest and owns(m):
                counts[m["body"]] += 1
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            # A record it can't read is left out, and counted: the names are only a note.
            unread[type(e).__name__] += 1
    if unread:
        print(f"::warning::{sum(unread.values())} meeting records couldn't be read for the boards a refused calendar "
              f"lists, and were left out ({', '.join(f'{n} {kind}' for kind, n in sorted(unread.items()))})")
    names = {n.lower() for n in ([governing] if governing else GOVERNING)}
    return [body for body, _ in sorted(counts.items(), key=lambda item: (item[0].lower() not in names, -item[1], item[0]))]


def listing_day(line: str) -> str:
    """The day and time in a status line: '6446 (2026-11-10 19:00): ...' -> '2026-11-10 19:00'."""
    return line.split("(", 1)[1].split(")", 1)[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, "meetings"):
        return 0
    client = vendor_client(None, config["site"]["user_agent"], settings=config["meetings"], delay=3.0)
    status = run(config, client, args.data)
    print(json.dumps(status, indent=2))
    for error in status["errors"]:
        print(f"::warning::{error}")
    if status["failed_calendars"]:
        # Other calendars' updates are kept; the site shows when meetings were last checked.
        print(f"::error::Meetings could not be fetched from: {', '.join(status['failed_calendars'])}")
        return 1
    if status.get("documents_missing"):
        for name, found in status["documents_missing"].items():
            print(f"::error::{name}: {documents_missing.describe(found)}")
        return 1
    if status.get("downloads_failing"):
        note_failed_source("meetings", "the meetings' calendars", kind=DOWNLOADS_FAILING)
        print(f"::error::The meetings' calendars: {documents_missing.describe_downloads(status['downloads_failing'])}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
