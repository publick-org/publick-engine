"""Every board's agendas and minutes from a city's CivicLive website.

CivicLive (a city's website, "Website by Civiclive", its files on cdnsm*-hosted2.civiclive.com) draws each
document library with the same script and service as SharpSchool (pipeline/contentitems.py). A city files its
boards' meeting notices, agendas and minutes there, a library on each board's page. Lynn, Massachusetts lists its
boards on one page (/community/municipal_meetings_page), each linking the board's own page below it
(/community/municipal_meetings_page/planning_board; a page can redirect elsewhere on the site, as the City
Council's does to /cms/one.aspx?pageId=135503). Each board's library has a folder a year ("2026", "2026 Meetings"),
holding the year's files, or folders of them by kind ("Agendas", "Minutes", "MINUTES 2026").

The service gives each file its name as the clerk typed it, when it was filed (CreationDate) and last changed
(ModifiedDate), its extension, and its download link. There is no calendar of meetings: a meeting is known when
its notice is filed. So the meeting is read from the name, and the name is typed by hand:

  "Planning Board Meeting & Agenda - April 7, 2026"            the Planning Board's notice for 2026-04-07
  "LYNN CITY COUNCIL MEETING MINUTES 1132026"                   the Council's minutes; January 13 or November 3,
                                                                read from when the file was filed (below)
  "NO LYNN CITY COUNCIL MEETING  April 21, 2026"               a cancelled meeting's notice
  "Amended City Council Meeting 5.26.26"                        an amended agenda: it replaces the one before
  "Board of Assessors - Meeting Agenda April 17, 2026"          filed in another board's library: the
                                                                Assessors' (another board's name, from the list)
  "Budget Committee Agenda May 19, 2026"                        filed in the Council's library: a committee
                                                                that isn't the Council's, read only if `bodies`
                                                                names it
  "20260220111947665"                                           a scanner's name for the file: no date, not read

A file's kind is the folder's, where it's in one of minutes or agendas, else minutes if its name says so, else the
meeting's agenda or notice. "Cancelled", "canceled", "cancellation", or "No" first ("NO CITY COUNCIL MEETINGS
06.16.2026") cancels the meeting; "postponed" postpones it. A meeting's newest agenda filed replaces the one before,
whether or not its name says "amended" or "revised" (kept as `revised`). Its date is the name's (dates.find_dates), checked against when it was filed:
an agenda is filed up to AGENDA_RANGE days around its meeting, minutes within MINUTES_RANGE after theirs. Figures
run together ("1132026", "152026") are read only where one reading falls in the kind's window from the day the file
was filed (dates.undecided): an agenda is filed up to 30 days before its meeting, minutes up to a year after. A name
with no date, a date it can't decide between, or one that contradicts when it was filed ("Zoning Board of Appeals
Meeting and Agenda March 17, 2025" filed in March 2026) isn't guessed at or corrected: it's reported (unread).

A file's board is the board whose page it's on, unless its name says otherwise: a name in [civiclive_meetings]
bodies (the longest), else, where the name doesn't name its page's board, another board from the list; a name
that names a committee or subcommittee the page's board isn't, sharing no word with it ("Budget Committee" on the
City Council's page), is reported, not taken for the page's board's meeting.

This module has the parts that need no network or storage; the run is pipeline/fetch_civiclive_meetings.py.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator
from datetime import date
from urllib.parse import urljoin, urlsplit

from pipeline import contentitems, dates
from pipeline.laserfiche import start_time
from pipeline.meeting_names import distinct_words, find_board, words

SOURCE = "civiclive"
# What on a site's homepage says it's CivicLive: its file servers, which serve the site's own pages (not a link to
# another body's site on CivicLive, a school district's).
MARK = r"//cdnsm\d*-[\w-]+\.civiclive\.com/"
# How far, in days, the date figures run together can be from the day the file was filed (dates.undecided): an
# agenda or notice filed up to 30 days before its meeting, minutes up to a year after theirs.
AGENDA_WINDOW = (0, 30)
MINUTES_WINDOW = (-365, 0)
# How far a date written out can be from the day the file was filed before it contradicts it: an agenda filed up to
# four months ahead or two months late (a notice filed after the meeting, for the record); minutes filed within two
# years after the meeting, or the next day's date (a clerk's typo, or filed late at night).
AGENDA_RANGE = (-60, 120)
MINUTES_RANGE = (-730, 1)

# A copy's number the site adds to a name filed twice: "NO CITY COUNCIL MEETINGS 622026 (1)".
COPY = re.compile(r"\s*\(\d+\)\s*$")
MINUTES = re.compile(r"\bminutes?\b", re.I)
AGENDA_FOLDER = re.compile(r"\b(?:agendas?|notices?|postings?)\b", re.I)
CANCELLED = re.compile(r"\bcancel(?:l?ed|lation)\b|^\s*no\s+(?![.#\d])", re.I)
POSTPONED = re.compile(r"\bpostponed\b", re.I)
REVISED = re.compile(r"\b(?:amended|revised|updated|corrected)\b", re.I)
SPECIAL = re.compile(r"\bspecial\b", re.I)
COMMITTEE = re.compile(r"\b(?:sub\s*-?\s*)?committee\b", re.I)
SUBCOMMITTEE = re.compile(r"\bsub\s*-?\s*committee\b", re.I)
# A folder of a year is named for the year (or a school or fiscal year: "2025-2026", "FY2026") and, beside it, at
# most words that say what a folder of meetings holds ("2026", "2026 Meetings", "MINUTES 2026", "2026 Agendas &
# Minutes"), not a folder of something else that has a year ("City Council Meeting Schedule 2026").
YEAR_FOLDER_WORDS = frozenset("meeting meetings agenda agendas minutes notice notices posting postings document "
                              "documents and of the school fiscal year fy archive archives".split())
FISCAL_YEAR = re.compile(r"\bFY\s?-?(20\d{2})\b", re.I)


# ---- The list of boards -------------------------------------------------------------------

LINK = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)


def label(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def boards(index_html: str, index_url: str, exclude: list[str] | tuple[str, ...] = ()) -> list[dict]:
    """The boards a city's page of them lists: each link to a page right below it on the site
    (/community/municipal_meetings_page/planning_board below /community/municipal_meetings_page), with its label,
    once each, in the page's order: [{"name": "Planning Board", "url": ...}]. A board whose label is in `exclude`
    (any case) is left out."""
    index = urlsplit(index_url)
    below = index.path.rstrip("/").lower() + "/"
    leave_out = {words(e) for e in exclude}
    found, seen = [], set()
    for href, text in LINK.findall(index_html):
        url = urljoin(index_url, html.unescape(href).strip())
        parts = urlsplit(url)
        rest = parts.path.lower()[len(below):] if parts.path.lower().startswith(below) else ""
        name = label(text)
        if parts.hostname != index.hostname or not rest.strip("/") or "/" in rest.strip("/") or not name:
            continue
        # The same page linked with a slash at its end and without, in the site's menu and the page's list.
        url = f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
        if url.lower() in seen:
            continue
        seen.add(url.lower())
        if words(name) not in leave_out:
            found.append({"name": name, "url": url})
    return found


# ---- A board's library --------------------------------------------------------------------

def year_of(item: dict) -> int | None:
    """The year a folder of a year is for ("2026 Meetings" -> 2026; a school year's, "2025-2026", its later year), or
    None for another folder or a file."""
    if not contentitems.is_folder(item):
        return None
    name = FISCAL_YEAR.sub(r" \1 ", str(item.get("Name") or ""))
    years = sorted({int(y) for y in contentitems.YEAR.findall(name)})
    rest = set(words(contentitems.YEAR.sub(" ", name)).split())
    if not years or len(years) > 2 or (len(years) == 2 and years[1] - years[0] != 1) or not rest <= YEAR_FOLDER_WORDS:
        return None
    return years[-1]


def other_folders(top: list[dict]) -> list[str]:
    """The names of a library's top folder's folders that aren't a year's: not read, but reported, so a library
    whose folders are named some other way is seen."""
    return [str(f.get("Name") or "") for f in top if contentitems.is_folder(f) and year_of(f) is None]


def year_folders(top: list[dict], years: Callable[[int], bool]) -> list[dict]:
    """The library's folders of years `years` takes, as {"name", "id", "year"}."""
    return [{"name": str(f.get("Name") or ""), "id": str(f.get("ItemId")), "year": y}
            for f in top if (y := year_of(f)) is not None and years(y)]


def folder_kind(name: str) -> str | None:
    """The kind of file a folder holds, by its name: "minutes" ("Minutes", "MINUTES 2026"), "agenda" ("Agendas",
    "Meeting Notices"), or None."""
    return "minutes" if MINUTES.search(name) else "agenda" if AGENDA_FOLDER.search(name) else None


def walk(folders: list[dict], folder_items: Callable[[str], list[dict]]) -> Iterator[tuple[dict, str, str | None]]:
    """Every file in the folders of years given (year_folders), and in their folders one level down: (the file's
    item, the folder it's in, as "2026/Agendas", and the kind that folder holds, or None). folder_items(id) asks the
    service for a folder's items."""
    for folder in folders:
        for item in folder_items(folder["id"]):
            if not contentitems.is_folder(item):
                yield item, folder["name"], None
                continue
            name = str(item.get("Name") or "")
            kind = folder_kind(name)
            for inner in folder_items(str(item.get("ItemId"))):
                if not contentitems.is_folder(inner):
                    yield inner, f"{folder['name']}/{name}", kind


# ---- A file's name ------------------------------------------------------------------------

def clean(name: str) -> str:
    """A name as read: its HTML entities decoded ("Planning Board Meeting  &amp; Agenda"), a copy's number
    taken off ("(1)"), ".pdf" typed into it taken out, underscores for spaces, and its spaces made single."""
    name = COPY.sub("", html.unescape(name or ""))
    name = re.sub(r"\.(?:pdf|docx?)\b", " ", name, flags=re.I).replace("_", " ")
    return " ".join(name.split())


def board_of(text: str, board: str, others: list[str], bodies: dict, town: str = "") -> tuple[str | None, bool]:
    """The board a name is of, and whether that's another board than its page's: a name in `bodies` (words in names
    -> boards) it has, the longest; else its page's `board` where the name names it; else another of the city's
    boards it names (`others`), the longest; else, for a name that names a committee or subcommittee the page's
    board isn't, sharing no word with it, None; else its page's board."""
    named = find_board(text, [], bodies)
    if named:
        return named, words(named) != words(board)
    if words(board) in words(text):
        return board, False
    other = find_board(text, [o for o in others if words(o) != words(board)], {})
    if other:
        return other, True
    if SUBCOMMITTEE.search(text) and not SUBCOMMITTEE.search(board):
        return None, False
    if COMMITTEE.search(text) and not COMMITTEE.search(board) and not (
            distinct_words(text, town) & distinct_words(board, town)):
        return None, False
    return board, False


def meeting_date(text: str, kind: str, created: date | None) -> tuple[date | None, str | None]:
    """The meeting's date in a name, and why there's none (None when there's one): an agenda's latest date, minutes'
    first. Figures run together are read in the kind's window from `created`, the day the file was filed; a date that
    contradicts that day (AGENDA_RANGE, MINUTES_RANGE) isn't the meeting's."""
    found = [f.day for f in dates.find_dates(text)]
    if not found and created:
        window = MINUTES_WINDOW if kind == "minutes" else AGENDA_WINDOW
        # Only figures run together: a date with no year ("December 17") isn't read from a file's name.
        found = [f.day for f in dates.find_dates(text, near=created, window=window)
                 if dates.COMPACT.fullmatch(text[f.start:f.end])]
        if not found:
            unsure = dates.undecided(text, near=created, window=window)
            if unsure:
                figures, readings = unsure[0]
                read = " or ".join(d.isoformat() for d in readings)
                return None, f"{figures!r} can be {read}; none, or more than one, fits a file filed {created}"
    if not found:
        return None, "no date"
    day = found[0] if kind == "minutes" else max(found)
    if created:
        low, high = MINUTES_RANGE if kind == "minutes" else AGENDA_RANGE
        if not low <= (day - created).days <= high:
            return None, f"dated {day.isoformat()}, but filed {created.isoformat()}"
    return day, None


def parse_name(name: str, created: str, settings: dict, board: str = "", others: list[str] | None = None,
               kind: str | None = None, town: str = "") -> tuple[dict | None, str | None]:
    """A file's meeting from its name: (its kind, "minutes" or "agenda"; the meeting's status, "scheduled",
    "cancelled" or "postponed"; whether it revises an agenda filed before; the date; the start time; the board; and
    whether it's a special meeting, or filed with another board's), and None; or None and why it isn't read.
    `created` is when the file was filed ("2026-04-30T09:12"), `board` the board whose library it's in, `others` the
    city's other boards, and `kind` the kind its folder holds, if any."""
    text = clean(name)
    exclude = settings.get("exclude_pattern")
    if exclude and re.search(exclude, text, re.I):
        return None, None
    kind = kind or ("minutes" if MINUTES.search(text) else "agenda")
    day, why = meeting_date(text, kind, date.fromisoformat(created[:10]) if created else None)
    if why:
        return None, why
    body, misfiled = board_of(text, board, others or [], settings.get("bodies", {}), town)
    if body is None:
        return None, f"names a committee that isn't the {board}'s"
    rest = dates.without_dates(text)
    status = "scheduled"
    if kind == "agenda":
        status = "cancelled" if CANCELLED.search(text) else "postponed" if POSTPONED.search(text) else "scheduled"
    return {"kind": kind, "status": status, "revised": bool(REVISED.search(text)), "date": day.isoformat(),
            "start_time": start_time(rest), "body": body, "special": bool(SPECIAL.search(text)),
            "misfiled": misfiled}, None


# ---- The town's config --------------------------------------------------------------------

def page_url(settings: dict) -> str:
    """The city's page that lists its boards, linked as where it posts their agendas and minutes."""
    return settings["index_url"]


def check(config: dict) -> None:
    """A town's [civiclive_meetings] table, checked when its config is loaded."""
    settings = config.get("civiclive_meetings")
    if settings is None:
        return
    where = f"[civiclive_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("index_url", "source_name", "since") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the city's page listing its boards, who posts there, "
                         "and the first meeting date to collect.")
    if not re.match(r"https://[\w.-]+/", str(settings["index_url"])):
        raise SystemExit(f'{where}: index_url must be the page listing the boards, like '
                         '"https://www.lynnma.gov/community/municipal_meetings_page".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    exclude = settings.get("exclude", [])
    if not (isinstance(exclude, list) and all(isinstance(e, str) and e.strip() for e in exclude)):
        raise SystemExit(f'{where}: exclude must be a list of the labels of pages that aren\'t a board\'s, like '
                         '["Emergency Management"].')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v for v in bodies.values()):
        raise SystemExit(f'{where}: bodies must map names, or words in them, to board names, like '
                         '"Budget Committee" = "City Council Budget Committee".')
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None
    for key in ("max_documents_per_run", "agenda_days"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
