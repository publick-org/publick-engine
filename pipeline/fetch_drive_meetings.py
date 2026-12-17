"""Collect agendas and minutes posted in public Google Drive folders.

Some public bodies post their agendas and minutes in Google Drive instead of on
the city website. In Gloucester that is the School Committee and its
subcommittees: the school district keeps one Drive folder of agendas and one of
minutes, each holding a folder per committee. The current school year's files
sit loose in each committee's folder, and earlier years are in school-year
folders ("2025-2026 School Year").

The meeting date and any variation come from the file name, such as
"SC Agenda 9_9_26.pdf", "Special SC Agenda 7_20_26", "SC Agenda REVISED 6_10_26"
or "Personnel Agenda (Food Service Workers) 3_16_26.pdf". Documents are saved
alongside the city's under data/meetings/ and attached to the meeting on the
city calendar when there is one; otherwise the meeting is recorded from its
documents. Executive session minutes and joint meetings with other boards
are left out; their names are listed in the run's summary.

Agendas are often posted only days before a meeting, so upcoming meetings
come from the district's published meeting schedule ("School Committee -
October 14th and 28th, 2026; ..."), for the next few weeks. Documents attach to
those meetings when they are posted. A scheduled meeting that drops off the
schedule before it happens is marked as no longer listed, not deleted.

Other districts keep a folder per meeting instead (Lewiston's School
Committee, with `meetings_folder`): one folder a school year ("2026-2027 School
Committee") or a calendar year ("2026", Boston's Conservation Commission), and
in it one folder a meeting, named by its date ("04 10-5-26", "01 September 8,
2025", "23_December 9, 2026"). The meeting's agenda is in its folder ("00 10-5-26
Amended Agenda.pdf"), and its minutes come later, in the packet of the meeting
that approves them ("03a 9-21-26 Minutes.pdf"), so each set of minutes is
attached by the date in its own name. A folder named "CANCELED MEETING 3/23/26"
cancels that day's meeting; one named "... NOTICE" holds a notice, not a
meeting, and is left out. A year's folder named before `since`'s year is read
as a board's folders are (below): the newest, for its meetings from `since`
on, and older ones only while the newer held one. So is a committee's
school-year folder in the committees' folders. The time comes from the agenda ("Call meeting to
order on or about 5:30 pm") when its text says so.

Others keep a folder per board, holding its agendas and minutes together (South
Portland's Board of Education committees, with `body_folders`, each board's
folder by its id, or several): loose, or in folders inside it ("Past Agendas",
"Meeting Minutes", "2026", "2025-26"). A folder whose name dates it from
`since` on is read. Of those whose names date them before `since` (their
years, or their date: "Meeting 9.8.25"), the newest are read too, since a
district can keep filing in last year's folder, and the next older ones only
while those held a file dated from `since` on, at most OLDER_READ of them; of
these only the files dated from `since` on are taken. The folders before
`since` read don't grow with the years. A folder deeper than BODY_FOLDER_DEPTH
is listed, not read. A file is an agenda or minutes by its name, the word written
first where it has both ("Agenda incl Approval of Minutes"); one whose name
says neither ("Policy Committee Meeting - December 8, 2026.pdf", "Slides") is
left out and listed. Its date is the first in its name, anywhere in it. A file
in two boards' folders is the first's. A file named by its month alone ("SB Policy Committee MINUTES August
2026.pdf") is dated where `meets` gives its board's regular day ("first Monday"): by the one day the board's
dated files name that month, if they name one (a meeting moved off its day), else by its regular day that month;
it is listed as so dated in the run it is added. A special meeting's or a workshop's isn't dated this way. Without
`meets` it is listed as unreadable.

The same setting reads a board's agendas folder and minutes folder, each a
folder per year (Londonderry School District's School Board: "2026 Agendas",
"2026 Minutes", holding "10-06-2026 School Board Agenda.pdf" and "9-15-2026
Minutes.pdf"): a year is a calendar year or a school year ("2026-2027", by the
year it ends), read as every reader of folders of years reads it
(dates.folder_year). Each folder is read as one board's: a district that files
several boards' agendas in one folder, without the board's name in the file
names, can't be read this way. A schedule posted as a PDF isn't read, so a
board read this way has its meetings listed as their agendas are posted.
Read this way, page_url may be left out: the board's first folder is then
linked as who posts its meetings. So may a folder a meeting's (meetings_folder),
whose folder is then linked; the committees' folders (agendas_folder) need
page_url. posted_on, the phrase a document's record says it was posted on, may
be left out too: "the <body>'s Google Drive" where the table names its body,
else "Google Drive". Every key a layout reads is checked as the config is
loaded (meeting_sources.check_drive).

  [drive_meetings]
  source_name = "South Portland School Department"
  posted_on = "the committees' Google Drive folders"
  since = "2026-01-01"

  [drive_meetings.body_folders]
  "Board of Education Finance Committee" = "<folder id>"
  "Board of Education Buildings & Grounds Committee" = ["<agendas' folder id>", "<minutes' folder id>"]

  [drive_meetings.meets]
  "Board of Education Policy Committee" = "second Tuesday"

A folder page without the folder view's own markup (a sign-in or consent page answered 200) is an error, not an
empty folder. A folder the config names that lists nothing, where it listed entries on the last run
(folders_listed in the status), or whose page isn't a folder's, fails the step every run until it lists entries
again (folders_unread); the other folders are read as ever. A folder inside one whose page isn't a folder's
(one a town keeps private) is warned of, and read as holding nothing.

Usage:
    python -m pipeline.fetch_drive_meetings [--town gloucester]
"""

from __future__ import annotations

import html
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import dates, identity, meeting_reader, meeting_status
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import (add_document, record_change, save_document, slugify, unique_slug)
from pipeline.http import FetchError
from pipeline.pdftext import plain_text

FOLDER_URL = "https://drive.google.com/embeddedfolderview?id={folder}"
FILE_URL = "https://drive.google.com/uc?export=download&id={id}"
VIEW_URL = "https://drive.google.com/file/d/{id}/view"
# The folder view's own markup (its stylesheet, its body's and lists' classes), there whether or not the folder holds
# anything.
FOLDER_VIEW = re.compile(r'class="[^"]*\bflip-(?:embedded|contents|entries)\b|folderlandingpage')
ENTRY = re.compile(r'<div class="flip-entry" id="entry-([\w-]+)".*?<a href="https://drive\.google\.com/([a-z]+)/'
                   r'.*?<div class="flip-entry-title">(.*?)</div>', re.S)
# What may follow a file's date at the end of its name: "SC Agenda 4_8_26.pdf".
AFTER_THE_DATE = re.compile(r"\s*(?:\.pdf)?\s*", re.I)
SCHOOL_YEAR = re.compile(r"\b(\d{4})-(\d{4})\b")
# Words in a file name that describe the document, not which meeting it is.
DOCUMENT_WORDS = re.compile(r"\b(?:agenda|minutes|revised|amended|special|online|sub-?committee)\b", re.I)
LEFT_OUT = re.compile(r"\b(?:ES|executive session|joint)\b", re.I)
# "School Committee - " or "Building and Finance Subcommittee - " starts a committee's dates.
SCHEDULE_ENTRY = re.compile(r"([A-Z][A-Za-z& ]*?(?:Committee|Subcommittee)) ?- ")
CANCELLED = re.compile(r"\bcancell?ed\b", re.I)
NOTICE = re.compile(r"\bnotice\b", re.I)
AGENDA = re.compile(r"\bagenda\b", re.I)
# "03b 10-5-26 Personnel Agenda Cover.pdf" is the cover of a confidential item, not the agenda.
NOT_THE_AGENDA = re.compile(r"\b(?:personnel|cover|executive session)\b", re.I)
MINUTES = re.compile(r"\bminutes\b", re.I)
# "Call meeting to order on or about 5:30 pm", "called to order at 6:00 p.m."
CALL_TO_ORDER = re.compile(r"\border\b\W+(?:\w+\W+){0,4}?(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\b", re.I)
# Folders inside a board's folder read (body_folders): by kind, then year, then month or meeting.
BODY_FOLDER_DEPTH = 4
# How many dates of folders named before since a board's folder read reads at most, newest first, each level.
OLDER_READ = 2
KIND = re.compile(r"\b(?P<minutes>minutes)\b|\b(?P<agendas>agenda)\b", re.I)
# A packet's place in the folder ("00 ", "03a "), left out when telling copies of one document apart.
PACKET_NUMBER = re.compile(r"^\d+[a-z]?\s+", re.I)
# A meeting folder's place in its year, joined to its date by an underscore ("23_December 9, 2026", the Boston
# Conservation Commission's), which would hide the date's first word.
MEETING_NUMBER = re.compile(r"^\d{1,3}[a-z]?_(?=[A-Za-z])", re.I)
# A board's regular day of the month (meets): "second Tuesday", "last Thursday".
MEETS = re.compile(r"(?P<nth>first|second|third|fourth|last)\s+(?P<weekday>(?:mon|tues|wednes|thurs|fri|satur|sun)day)",
                   re.I)
NTH = ("first", "second", "third", "fourth")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# A meeting not on a board's regular day, by its file's name.
OFF_SCHEDULE = re.compile(r"\b(?:special|workshop|emergency|joint)\b", re.I)
# A month and its year, with no day: "MINUTES August 2026", "AGENDA july 2026".
MONTH_AND_YEAR = re.compile(dates.MONTH + r",?\s+(?P<year>\d{4})(?!\d)", re.I)


class NotAFolder(FetchError):
    """A folder's address answered with a page that isn't a folder's (a sign-in or consent page answered 200)."""


def list_folder(page: str, url: str = "a Google Drive folder") -> list[dict]:
    """Entries of a public Drive folder page: files and subfolders. A page without the folder view's own markup (a
    sign-in or consent page answered 200, or a page Google has changed) raises NotAFolder, rather than reading as a
    folder with nothing in it."""
    if not FOLDER_VIEW.search(page):
        raise NotAFolder(f"{url}: not a Drive folder's page (no folder view in it): is the folder still shared?")
    return [{"id": fid, "folder": kind == "drive", "name": html.unescape(name).strip()}
            for fid, kind, name in ENTRY.findall(page)]


def read_folder(client, url: str) -> list[dict]:
    """The entries of the folder page at url (list_folder)."""
    return list_folder(client.get(url).text, url)


def read_old_folder(client, url: str) -> list[dict]:
    """The entries of a folder in an old year's (read_older): one whose page isn't a folder's holds nothing, and the
    rest of the year is read."""
    try:
        return read_folder(client, url)
    except NotAFolder:
        return []


class Folders:
    """The folders the config names (meetings_folder, body_folders, agendas_folder and minutes_folder), each listed
    with how many entries it holds, against the last run's count (folders_listed in the status)."""

    def __init__(self, previous: dict):
        kept = previous.get("folders_listed")
        self.before = ({k: v for k, v in kept.items() if isinstance(v, int) and not isinstance(v, bool)}
                       if isinstance(kept, dict) else {})
        self.listed: dict[str, int] = {}
        # Each configured folder that answers with a page that isn't a folder's, or lists nothing where it listed
        # entries on the last run, with why.
        self.unread: dict[str, str] = {}
        # The folders inside those that couldn't be read as folders.
        self.skipped: list[str] = []

    def entries(self, client, folder_id: str, resource_key: str | None = None) -> list[dict]:
        """A configured folder's entries. One whose page isn't a folder's (NotAFolder), or that lists none where it
        listed some on the last run (a folder unshared, emptied or moved, or a page Google changed, which would
        leave its boards' files unread with no error), is noted (unread), keeps its last count, and fails the step
        (checks()) every run until it lists entries again or leaves the config; the other folders are read as ever.
        """
        url = folder_url(folder_id, resource_key)
        try:
            found = read_folder(client, url)
        except NotAFolder as e:
            self.unread[folder_id] = str(e)
            found = None
        if not found and self.before.get(folder_id):
            self.unread.setdefault(folder_id, f"{url}: the folder lists nothing, where it listed "
                                              f"{self.before[folder_id]} entries before: has it been unshared, "
                                              "emptied or moved?")
        if folder_id in self.unread:
            if folder_id in self.before:
                self.listed[folder_id] = self.before[folder_id]
            return []
        self.listed[folder_id] = len(found)
        return found

    def inside(self, client, url: str) -> list[dict]:
        """The entries of a folder inside one the config names. One whose page isn't a folder's (kept private: a
        sign-in page answered 200) is noted (skipped, a warning, since a town may keep a folder private) and read as
        holding nothing, so the run reads the rest; an error it answers stops the run, as ever."""
        try:
            return read_folder(client, url)
        except NotAFolder as e:
            self.skipped.append(str(e))
            return []


def parse_name(name: str, abbreviations: list[str]) -> dict | None:
    """Meeting date and details from a file name, or None if it has no date.

    'SC Governance Workshop Agenda 4_8_26.pdf' -> 2026-04-08, variant
    'Governance Workshop'. abbreviations are the committees' short names in
    file names ('SC', 'B&F'), removed before the variant is read."""
    text = re.sub(r"\s+", " ", name).strip()
    found = dates.find_dates(text)
    if not found or not AFTER_THE_DATE.fullmatch(text[found[-1].end:]):
        return None
    when = found[-1].day
    words = text[:found[-1].start]
    rest = DOCUMENT_WORDS.sub(" ", words)
    for short in sorted(abbreviations, key=len, reverse=True):
        rest = re.sub(rf"(?<!\w){re.escape(short)}(?!\w)", " ", rest, flags=re.I)
    return {
        "date": when.isoformat(),
        "revised": bool(re.search(r"\b(?:revised|amended)\b", words, re.I)),
        "special": bool(re.search(r"\bspecial\b", words, re.I)),
        "variant": re.sub(r"\s+", " ", rest).strip(" -()"),
        "left_out": bool(LEFT_OUT.search(words)),
    }


def find_date(text: str) -> str | None:
    """The first date in a folder or file name (pipeline/dates.py): '04 10-5-26', '01 September 8, 2025',
    'CANCELED MEETING 3/23/26'."""
    day = dates.find_date(text)
    return day.isoformat() if day else None


def start_time(text: str) -> str | None:
    """The time an agenda calls the meeting to order, as "17:30", or None if it doesn't say."""
    return dates.parse_clock(CALL_TO_ORDER.search(text))


def folder_url(folder_id: str, resource_key: str | None = None) -> str:
    """A public folder's page; an older shared folder also needs its resource key."""
    return FOLDER_URL.format(folder=folder_id) + (f"&resourcekey={resource_key}" if resource_key else "")


def meeting_folders(client, settings: dict, since: str, roots: Folders | None = None) -> dict:
    """What a folder-a-meeting layout holds from `since` on: each meeting's date and whether it was
    cancelled, its agendas, and every set of minutes by the date in its name. A copy of the same
    minutes in a later meeting's packet is the same document: the latest copy is kept. A year's folder named
    before since's year is read as a board's folders are (read_older): only its meetings from since on are
    taken, and its folders before since or without a date aren't reported."""
    roots = roots or Folders({})
    root = roots.entries(client, settings["meetings_folder"], settings.get("resource_key"))
    meetings, agendas, minutes, left_out, unreadable = {}, [], {}, [], []

    def read_year(year: dict, old: bool = False) -> list[str]:
        """The days of the year's meetings from since on, each read into the lists above."""
        days = []
        # An old year's folder that can't be read holds nothing (read_older); this year's is reported (Folders.inside).
        listing = read_old_folder if old else roots.inside
        for folder in listing(client, folder_url(year["id"])):
            if not folder["folder"]:
                continue
            day = find_date(MEETING_NUMBER.sub("", folder["name"]))
            if day is None:
                if not old:
                    unreadable.append(folder["name"])
                continue
            if day < since:
                continue
            if NOTICE.search(folder["name"]):
                left_out.append(folder["name"])
                continue
            days.append(day)
            cancelled = bool(CANCELLED.search(folder["name"]))
            meetings[day] = meetings.get(day, False) or cancelled
            if cancelled:
                continue
            for file in listing(client, folder_url(folder["id"])):
                if file["folder"]:
                    continue
                if LEFT_OUT.search(file["name"]):
                    left_out.append(file["name"])
                elif MINUTES.search(file["name"]):
                    if (when := find_date(file["name"])) is None:
                        unreadable.append(file["name"])
                    elif when >= since:
                        minutes[(when, PACKET_NUMBER.sub("", file["name"]).lower())] = (when, file)
                elif AGENDA.search(file["name"]) and not NOT_THE_AGENDA.search(file["name"]):
                    agendas.append((day, file))
        return days

    older = {}
    for year in root:
        # A school year ("2026-2027 School Committee") by the year it ends, or a calendar year ("2026").
        ends = dates.folder_year(year["name"])
        if not year["folder"] or ends is None:
            continue
        if ends < int(since[:4]):
            older.setdefault(f"{ends}-12-31", []).append(year)
        else:
            read_year(year)
    read_older(older, lambda year: read_year(year, old=True))
    info = lambda day, name: {"date": day, "revised": bool(re.search(r"\b(?:revised|amended)\b", name, re.I)),
                              "special": bool(re.search(r"\bspecial\b", name, re.I)), "variant": "", "left_out": False}
    return {
        "meetings": meetings,
        "documents": [("agendas", f, info(d, f["name"])) for d, f in agendas]
                     + [("minutes", f, info(d, f["name"])) for d, f in minutes.values()],
        "left_out": left_out,
        "unreadable": unreadable,
    }


def committee_files(client, folder_id: str, since: str, roots: Folders | None = None) -> list[dict]:
    """Files in a committee's folder, and in its school-year folders from the year that includes `since` on.
    Of the school years before, the newest are read as a board's folders are (read_older), and only their files
    dated from since on are given."""
    files, older = [], {}
    listing = roots.inside if roots else read_folder
    for entry in listing(client, FOLDER_URL.format(folder=folder_id)):
        if not entry["folder"]:
            files.append(entry)
            continue
        year = SCHOOL_YEAR.search(entry["name"])
        if not year:
            continue
        if int(year.group(2)) >= int(since[:4]):
            files += [e for e in listing(client, FOLDER_URL.format(folder=entry["id"]))
                      if not e["folder"]]
        else:
            older.setdefault(f"{year.group(2)}-12-31", []).append(entry)
    files += read_older(older, lambda entry: [
        e for e in read_folder(client, FOLDER_URL.format(folder=entry["id"]))
        if not e["folder"] and (info := parse_name(e["name"], [])) and info["date"] >= since])
    return files


def file_day(name: str) -> str | None:
    """A board's file's date, the first in its name; underscores for spaces
    ("Committee_meeting_minutes_09-03-2026.pdf") read as spaces."""
    return find_date(name.replace("_", " "))


def read_older(older: dict[str, list[dict]], read) -> list:
    """What the folders named before since hold from since on, by read(folder): older maps the last day each
    folder's name can cover to its folders. The newest are read (every folder of that date), and the next older
    ones only while those before held something, at most OLDER_READ dates of them, so a layout's requests don't
    grow as old years accumulate, whichever layout it is. An old folder that can't be listed (unshared, or
    removed) holds nothing: it doesn't stop the run."""
    def held_by(folder: dict) -> list:
        try:
            return read(folder)
        except FetchError:
            return []
    found = []
    for last in sorted(older, reverse=True)[:OLDER_READ]:
        held = [item for folder in older[last] for item in held_by(folder)]
        found += held
        if not held:
            break
    return found


def regular_day(rule: str | None, year: int, month: int) -> str | None:
    """The day of a month a board's regular schedule (meets) gives: "second Tuesday" of 2026-08 -> 2026-08-11,
    "last Thursday" -> the month's last Thursday; None without a rule, or for a rule that isn't one day a month."""
    found = MEETS.fullmatch(rule.strip()) if isinstance(rule, str) else None
    if not found:
        return None
    weekday = WEEKDAYS.index(found["weekday"].lower())
    first = date(year, month, 1)
    days = [first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * week) for week in range(5)]
    days = [d for d in days if d.month == month]
    nth = found["nth"].lower()
    return (days[-1] if nth == "last" else days[NTH.index(nth)]).isoformat()


def month_day(name: str, rule: str | None) -> str | None:
    """A file named by its month alone ("SB Policy Committee MINUTES August 2026.pdf"): the day of that month its
    board's regular schedule (meets) gives, or None (no month in its name, or no schedule)."""
    for found in MONTH_AND_YEAR.finditer(name.replace("_", " ")):
        if (month := dates.month_number(found["month"], exact=True)):
            return regular_day(rule, int(found["year"]), month)
    return None


def named_before(name: str, since: str) -> str | None:
    """The last day a folder's name says it can cover ("2025" -> 2025-12-31, "Meeting 9.8.25" -> 2025-09-08),
    where that is before since; None for a folder named from since on, or not dated by its name."""
    year, day = dates.folder_year(name), find_date(name)
    if day and day < since:
        return day
    if year and year < int(since[:4]):
        return f"{year}-12-31"
    return None


def board_files(client, folder_id: str, since: str, depth: int = 0,
                old: bool = False, meets: str | None = None, roots: Folders | None = None) -> tuple[list[dict], list[str]]:
    """Each file in a board's folder and the folders in it, and the folders too deep to read
    (BODY_FOLDER_DEPTH). Of the folders their names date before since (their years, or their date), the newest
    are read (each folder that newest date names), and the next older ones only while those before held a
    file dated from since on, at most OLDER_READ dates of them: which are read goes by the dates of the files in
    them. From a folder named before since (old), only the files dated from since on are given, and nothing in
    it is listed as too deep: what it holds from before since isn't the run's to report. A file named by its month
    alone is dated there by the board's regular schedule (meets), as body_folder_documents dates it."""
    files, deep, older = [], [], {}
    # A board's own folder, as the config names it, is counted (Folders); one in it that can't be read is reported
    # (Folders.inside), but in an old folder, which holds nothing then (read_older).
    listed = (read_old_folder(client, folder_url(folder_id)) if old
              else read_folder(client, folder_url(folder_id)) if not roots
              else roots.entries(client, folder_id) if depth == 0 else roots.inside(client, folder_url(folder_id)))
    for entry in listed:
        if not entry["folder"]:
            if not old or ((day := file_day(entry["name"]) or month_day(entry["name"], meets)) and day >= since):
                files.append(entry)
        elif depth + 1 >= BODY_FOLDER_DEPTH:
            # A folder too deep to read is listed, unless its name dates it before since.
            if not old and not named_before(entry["name"], since):
                deep.append(entry["name"])
        elif last := named_before(entry["name"], since):
            older.setdefault(last, []).append(entry)
        else:
            more, too_deep = board_files(client, entry["id"], since, depth + 1, old, meets, roots)
            files, deep = files + more, deep + too_deep
    files += read_older(older, lambda entry: board_files(client, entry["id"], since, depth + 1, True, meets)[0])
    return files, deep


def body_folder_documents(client, settings: dict, since: str, roots: Folders | None = None) -> dict:
    """The agendas and minutes in each board's folder (body_folders), from since on: each by the kind its
    name says (the word written first, where it has both), dated by the first date in its name. A file in
    two boards' folders is the first's. A file named by its month alone is dated, where its board has a regular
    schedule (meets), by the board's one other day that month its files name, or else by its regular day, and
    listed in by_schedule."""
    found, documents, left_out, unreadable, by_schedule, seen = [], [], [], [], [], set()
    meets, by_month = settings.get("meets") or {}, []
    for body, folders in settings["body_folders"].items():
        for folder_id in [folders] if isinstance(folders, str) else folders:
            files, deep = board_files(client, folder_id, since, meets=meets.get(body), roots=roots)
            left_out += [note for note in (f"{name} (a folder too deep to read)" for name in deep) if note not in left_out]
            for file in files:
                if file["id"] in seen:
                    continue
                seen.add(file["id"])
                found.append(file)
                # Underscores for spaces ("Committee_meeting_minutes_09-03-2026.pdf") read as spaces.
                name = file["name"].replace("_", " ")
                kind = KIND.search(name)
                day = file_day(file["name"])
                # A special meeting or workshop isn't held on the board's regular day: its month alone doesn't date it.
                scheduled = day is None and not OFF_SCHEDULE.search(name) and bool(
                    day := month_day(file["name"], meets.get(body)))
                if LEFT_OUT.search(name) or not kind:
                    left_out.append(file["name"])
                elif day is None:
                    unreadable.append(file["name"])
                elif scheduled or day >= since:
                    document = (kind.lastgroup, body, file, {
                        "date": day, "variant": "", "left_out": False, "folder": folder_id,
                        "revised": bool(re.search(r"\b(?:revised|amended)\b", name, re.I)),
                        "special": bool(re.search(r"\bspecial\b", name, re.I))})
                    (by_month if scheduled else documents).append(document)
    # A month's file joins the day the board's dated files name that month, where they name one: a meeting
    # moved off its regular day ("9.8.26 Policy Committee Agenda" after Labor Day) keeps its minutes.
    named = {}
    for _, body, _, info in documents:
        named.setdefault((body, info["date"][:7]), set()).add(info["date"])
    for kind, body, file, info in by_month:
        days = named.get((body, info["date"][:7]), set())
        info["date"] = next(iter(days)) if len(days) == 1 else info["date"]
        if info["date"] >= since:
            by_schedule.append(file["name"])
            documents.append((kind, body, file, info))
    return {"found": found, "documents": documents, "left_out": left_out, "unreadable": unreadable,
            "by_schedule": by_schedule}


def body_for(folder_name: str, bodies: dict) -> str | None:
    """'Program Subcommittee Agendas' -> the configured body for 'Program Subcommittee'.
    'and' and '&' are the same ('Building and Finance Subcommittee')."""
    return next((body for prefix, body in bodies.items() if slugify(folder_name).startswith(slugify(prefix))), None)


def parse_schedule(page: str) -> list[tuple[str, str]]:
    """(committee, date) pairs from the district's meeting schedule page:
    'School Committee - September 9th and 23rd, 2026; October 14th and 28th, 2026'.
    The page's formatting splits numbers and their endings ('2 3rd', '202 6',
    '9t h'), so those are rejoined first."""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S | re.I)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)))
    text = re.sub(r"(?<=\d) (?=\d)", "", text)
    text = re.sub(r"(\d) ?(?:s ?t|n ?d|r ?d|t ?h)\b", r"\1", text)
    entries = list(SCHEDULE_ENTRY.finditer(text))
    found = []
    for i, entry in enumerate(entries):
        # A committee's dates run to the next committee, or to the page footer ("... | Phone").
        end = entries[i + 1].start() if i + 1 < len(entries) else len(text)
        month, pending = None, []
        for token in re.findall(r"[A-Za-z]+|\d+", text[entry.end():end].split("|")[0]):
            if number := dates.month_number(token, exact=True):
                month = number
            elif token.isdigit() and len(token) == 4:
                for m, d in pending:
                    try:
                        found.append((entry.group(1).strip(), date(int(token), m, d).isoformat()))
                    except ValueError:
                        pass
                pending = []
            elif token.isdigit() and month:
                pending.append((month, int(token)))
    return found


def update_schedule(store: dict, page: str, settings: dict, today: date, stamp: str) -> int:
    """Record scheduled meetings from `since` to a few weeks ahead. Returns how many are new."""
    ahead = (today + timedelta(days=settings.get("schedule_days_ahead", 45))).isoformat()
    bodies = settings.get("bodies") or {body: body for body in settings.get("body_folders", {})}
    scheduled = {(body, day) for name, day in parse_schedule(page)
                 if (body := body_for(name, bodies)) and settings["since"] <= day <= ahead}
    added = 0
    for body, day in sorted(scheduled):
        meeting = find_meeting(store, body, day, "")
        if meeting is None:
            new_meeting(store, f"schedule-{slugify(body)}-{day}", body, {"date": day, "variant": "", "special": False},
                        settings, stamp, source_url=settings["schedule_url"])["from_schedule"] = True
            added += 1
        elif not meeting.get("listed", True) and meeting["id"].startswith("schedule-"):
            record_change(meeting, "listed", False, True, stamp)
            meeting["listed"] = True
    # An upcoming meeting known only from the schedule that has left it was probably moved or cancelled.
    if scheduled:
        for m in store.values():
            if (m["id"].startswith("schedule-") and m.get("listed", True) and m["date"] >= today.isoformat()
                    and (m["body"], m["date"]) not in scheduled and not m.get("agendas") and not m.get("minutes")):
                record_change(m, "listed", True, False, stamp)
                m["listed"] = False
    return added


def own_variant(variant: str, body: str, town: str) -> str:
    """A file's variant, unless it only names the file's board again ("School Committee" in a School
    Committee folder's "School Committee Agenda 9_23_26"): that says nothing about which meeting it is,
    and would keep it from the board's meeting that day."""
    return "" if variant and identity.board_key(variant, town) == identity.board_key(body, town) else variant


def same_day(store: dict, body: str, day: str, variant: str) -> list[dict]:
    """The recorded meetings of this board and variant on this day."""
    return [m for m in store.values()
            if m["date"] == day and slugify(m["body"]) == slugify(body) and m.get("variant", "") == variant]


def find_meeting(store: dict, body: str, day: str, variant: str) -> dict | None:
    return next(iter(same_day(store, body, day, variant)), None)


def document_meeting(store: dict, body: str, day: str, variant: str, name: str, ambiguous: list) -> dict | None:
    """The recorded meeting an agenda or minutes file goes with (find_meeting's): of several, one that may have taken
    place (meeting_status.still_on) rather than one called off, taken off its listing or doubtful, so a meeting's
    agenda and minutes go to the same one. Several still left are noted in `ambiguous`, and the first is taken."""
    candidates = same_day(store, body, day, variant)
    if len(candidates) > 1:
        candidates = [m for m in candidates if meeting_status.still_on(m)] or candidates
        if len(candidates) > 1:
            ambiguous.append(f"{name!r} ({body}, {day}): {len(candidates)} meetings that day could be its; attached "
                             f"to {candidates[0]['id']}, not {', '.join(m['id'] for m in candidates[1:])}")
    return candidates[0] if candidates else None


def meetings_folder_page(settings: dict) -> str | None:
    """A folder a meeting's table (meetings_folder): the folder's page, with its resource key, or None."""
    folder = settings.get("meetings_folder")
    if not (isinstance(folder, str) and folder):
        return None
    key = settings.get("resource_key")
    return f"https://drive.google.com/drive/folders/{folder}" + (f"?resourcekey={key}" if key else "")


def new_meeting(store: dict, meeting_id: str, body: str, info: dict, settings: dict, stamp: str,
                source_url: str | None = None) -> dict:
    title = f"{body}: {info['variant']}" if info["variant"] else body
    meeting = {
        "id": meeting_id,
        "source": "drive",
        "source_url": source_url or settings.get("page_url") or (
            f"https://drive.google.com/drive/folders/{info['folder']}" if info.get("folder")
            else meetings_folder_page(settings) or ""),
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "last_seen": stamp,
        "slug": unique_slug(f"{info['date']}-{slugify(title)}", store),
        "date": info["date"],
        "body": body,
        "title": title,
        "variant": info["variant"],
        "status": "scheduled",
        "special": info["special"],
        "listed": True,
        "start_time": None,
        "end_time": None,
        "location": "",
    }
    store[meeting["id"]] = meeting
    return meeting


def posted_on(settings: dict) -> str:
    """Where a document was posted, for its record: posted_on, else the board's Google Drive (a folder a meeting
    names its board), else Google Drive."""
    if settings.get("posted_on"):
        return settings["posted_on"]
    return f"the {settings['body']}'s Google Drive" if settings.get("meetings_folder") and settings.get("body") \
        else "Google Drive"


def download_document(client, file: dict, storage, folder: str, settings: dict, stamp: str) -> tuple[bytes, dict]:
    """Download a Drive file's PDF, save it under `folder`, and return its content and record."""
    content = client.get(FILE_URL.format(id=file["id"])).content
    if not content.startswith(b"%PDF"):
        raise FetchError(f"{file['name']}: not a PDF")
    return content, save_document(storage, folder, file["id"], content, stamp, title=file["name"],
                                  source_url=VIEW_URL.format(id=file["id"]), posted_by=settings["source_name"],
                                  posted_on=posted_on(settings), original_filename=file["name"])


def read(job: Run) -> dict:
    config, client, now, stamp = job.config, job.client, job.now, job.stamp
    store, storage = job.store, job.storage
    settings = job.settings
    since = settings["since"]
    # A meeting first recorded from the district's schedule only dates it (pipeline/identity.py, rule 5),
    # until its documents are posted: those recorded before it was marked are marked here.
    for m in store.values():
        if m["id"].startswith("schedule-"):
            m.setdefault("from_schedule", True)
    known = {doc["id"] for m in store.values() for field in ("agendas", "minutes") for doc in m.get(field, [])}
    scheduled = (update_schedule(store, client.get(settings["schedule_url"]).text, settings, now.date(), stamp)
                 if settings.get("schedule_url") else 0)

    added, created, left_out, unreadable, by_schedule, errors, ambiguous = 0, 0, [], [], [], [], []
    documents, roots = [], Folders(job.previous)
    if settings.get("meetings_folder"):
        body = settings["body"]
        layout = meeting_folders(client, settings, since, roots)
        found, left_out, unreadable = layout["documents"], layout["left_out"], layout["unreadable"]
        # The same minutes copied into another packet: already attached under another file's id.
        copies = {(m["date"], kind, PACKET_NUMBER.sub("", doc["original_filename"]).lower())
                  for m in store.values() if m["body"] == body for kind in ("agendas", "minutes") for doc in m.get(kind, [])}
        for day, cancelled in sorted(layout["meetings"].items()):
            info = {"date": day, "variant": "", "special": False}
            meeting = find_meeting(store, body, day, "")
            if meeting is None:
                meeting = new_meeting(store, f"drive-{slugify(body)}-{day}", body, info, settings, stamp)
                created += 1
            if cancelled and meeting["status"] != "cancelled":
                record_change(meeting, "status", meeting["status"], "cancelled", stamp)
                meeting["status"] = "cancelled"
        documents = [(kind, body, file, info) for kind, file, info in found if file["id"] not in known
                     and (info["date"], kind, PACKET_NUMBER.sub("", file["name"]).lower()) not in copies]
    elif settings.get("body_folders"):
        layout = body_folder_documents(client, settings, since, roots)
        found, left_out, unreadable = layout["found"], layout["left_out"], layout["unreadable"]
        documents = [d for d in layout["documents"] if d[2]["id"] not in known]
        by_schedule = [d[2]["name"] for d in documents if d[2]["name"] in layout["by_schedule"]]
    else:
        found = []
        for kind, root in (("agendas", settings["agendas_folder"]), ("minutes", settings["minutes_folder"])):
            for committee in roots.entries(client, root):
                body = body_for(committee["name"], settings["bodies"])
                if committee["folder"] and body:
                    found += [(kind, body, f) for f in committee_files(client, committee["id"], since, roots)]
        for kind, body, file in found:
            info = parse_name(file["name"], settings.get("abbreviations", []))
            if info is None:
                unreadable.append(file["name"])
            elif info["left_out"]:
                left_out.append(file["name"])
            elif info["date"] >= since and file["id"] not in known:
                documents.append((kind, body, file, info))
    # Originals before revisions, so a meeting's latest version is its last.
    for kind, body, file, info in sorted(documents, key=lambda d: (d[3]["date"], d[3]["revised"], d[2]["name"])):
        try:
            content, doc = download_document(client, file, storage, kind, settings, stamp)
        except FetchError as e:
            errors.append(str(e))
            continue
        info = {**info, "variant": own_variant(info["variant"], body, config["town"]["name"])}
        meeting = document_meeting(store, body, info["date"], info["variant"], file["name"], ambiguous)
        if meeting is None:
            meeting = new_meeting(store, f"drive-{file['id']}", body, info, settings, stamp)
            created += 1
        add_document(meeting, kind, "agenda" if kind == "agendas" else "minutes", doc, stamp)
        # The agenda says when the meeting starts, where no listing does.
        if kind == "agendas" and not meeting.get("start_time") and doc["has_text"]:
            if when := start_time(plain_text(content)):
                meeting["start_time"] = when
        known.add(file["id"])
        added += 1

    reported = job.previous.get("unreadable_names", [])
    status = {
        "updated_at": stamp,
        "files_listed": len(found),
        # The entries in each folder the config names: one that lists none after listing some stops the run.
        "folders_listed": dict(sorted(roots.listed.items())),
        "folders_unread": roots.unread,
        "documents_added": added,
        "meetings_created": created,
        "scheduled_meetings_added": scheduled,
        "left_out": sorted(left_out),
        # File names without a readable date ("B & F Agenda 6_17_2.pdf"): check these by hand.
        "unreadable_names": sorted(unreadable),
        "new_unreadable_names": sorted(set(unreadable) - set(reported)),
        # Files added this run that were named by their month alone, dated by their board's regular schedule (meets).
        "dated_by_schedule": sorted(by_schedule),
        # Files that more than one meeting of their board that day could go with: check these by hand.
        "ambiguous_documents": ambiguous,
        # And the folders inside those the config names that couldn't be read as folders (Folders.inside).
        "errors": errors + roots.skipped,
    }
    return status


def checks(config: dict, status: dict) -> int:
    """Fail the step while a folder the config names can't be read as one, or lists nothing where it listed entries
    (Folders.unread), noted for the daily alert as the reader's error."""
    from pipeline.http import note_failed_source
    for why in (status.get("folders_unread") or {}).values():
        print(f"::error::{why}")
    if status.get("folders_unread"):
        note_failed_source(READER.table, config[READER.table].get("source_name") or READER.table, kind="reader_error")
        return 1
    return 0


READER = Reader("drive_meetings", "google-drive", "Google Drive folders", delay=1.0, timeout=60,
                paced_by_table=False, unplaced=("new_unreadable_names", "No meeting date in the file name {name!r}"),
                warnings=lambda status: [f"A file that more than one meeting could go with: {note}"
                                         for note in status["ambiguous_documents"]],
                checks=checks)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
