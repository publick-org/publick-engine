"""Every board's agendas and minutes from a city's CivicLive website.

CivicLive (a city's website, "Website by Civiclive", its files on cdnsm*-hosted2.civiclive.com) draws each
document library with the same script and service as SharpSchool (pipeline/contentitems.py). A city files its
boards' meeting notices, agendas and minutes there, a library on each board's page. Lynn, Massachusetts lists its
boards on one page (/community/municipal_meetings_page), each linking the board's own page below it
(/community/municipal_meetings_page/planning_board; a page can redirect elsewhere on the site, as the City
Council's does to /cms/one.aspx?pageId=135503). Each board's library has a folder a year ("2026", "2026 Meetings";
any folder whose name has a year, or a school or fiscal year's, "2025-2026", "FY2026"), holding the year's files, or
folders of them by kind ("Agendas", "Minutes", "MINUTES 2026"). [civiclive_meetings.pages] names a page's board
otherwise than its link's label.

The service gives each file its name as the clerk typed it, when it was filed (CreationDate) and last changed
(ModifiedDate), its extension, and its download link. There is no calendar of meetings: a meeting is known when
its notice is filed. So the meeting is read from the name, and the name is typed by hand:

  "Planning Board Meeting & Agenda - April 7, 2026"            the Planning Board's notice for 2026-04-07
  "LYNN CITY COUNCIL MEETING MINUTES 1132026"                   the Council's minutes; January 13 or November 3,
                                                                read from when the file was filed (below)
  "NO LYNN CITY COUNCIL MEETING  April 21, 2026"               a cancelled meeting's notice
  "May 5, 2026 POSTPONED to May 12, 2026"                       a postponed meeting's notice, for May 5
  "Amended City Council Meeting 5.26.26"                        an amended agenda: it replaces the one before
  "Board of Assessors - Meeting Agenda April 17, 2026"          filed in another board's library: the
                                                                Assessors' (another board's name, from the list)
  "Budget Committee Agenda May 19, 2026"                        filed in the Council's library: the "City Council
                                                                Budget Committee"
  "20260220111947665"                                           a scanner's name for the file: no date, not read

A file's kind is the folder's, where it's in a folder of minutes or of agendas (not one that names both), else
minutes if its name says so, else the meeting's agenda or notice. "Cancelled", "canceled", "cancellation", or "No ...
meeting" first ("NO CITY COUNCIL MEETINGS 06.16.2026", "Notice: No Planning Board Meeting") cancels the meeting; "postponed" postpones it. A meeting's
newest agenda filed replaces the one before, whether or not its name says "amended" or "revised" (kept as
`revised`). Its date is the name's (dates.find_dates): an agenda's latest, minutes' first, and a cancellation's or
postponement's first that isn't the date it moves to ("to", "until", "next meeting", or "rescheduled ... for" before
it). It's checked against
when the file was filed: an agenda is filed up to AGENDA_RANGE days around its meeting, minutes within MINUTES_RANGE
after theirs. Figures run together ("1132026", "152026") are read only where one reading falls in the kind's window
from the day the file was filed (dates.undecided): an agenda is filed up to 30 days before its meeting, minutes up to
a year after. A name with no date, a date it can't decide between, or one that contradicts when it was filed
("Zoning Board of Appeals Meeting and Agenda March 17, 2025" filed in March 2026, minutes dated a year before they
were filed) isn't guessed at or corrected: it's reported (unread).

A file's board is the board whose page it's on, unless its name says otherwise: a name in [civiclive_meetings]
bodies (the longest); else, beside its page's board's name, another board from the list (a file misfiled); else a
committee or subcommittee, named as the title writes it: the words before "Committee" (or "Subcommittee") back to a
mark, a figure or a word that says what the file is, and "of the Whole" or "on ..." after it. One that shares a word
with its page's board is the board's ("Conservation Committee" for the Conservation Commission); any other is a board
of its own, its page's board's name before its own unless it starts with it ("Ways And Means Committee" on the City
Council's page is the "City Council Ways And Means Committee", "Finance Subcommittee" on the School Committee's the
"School Committee Finance Subcommittee"), and its meetings' ids are made from its page's and its own name. A committee
with no name of its own ("Joint Committee Meeting") is reported, not taken for the page's board's meeting.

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
# four months ahead or two months late (a notice filed after the meeting, for the record); minutes filed within 300
# days after the meeting, or the next day's date (filed late at night). Minutes dated a year or more before they were
# filed are as often last year's date typed for this year's: reported, not taken.
AGENDA_RANGE = (-60, 120)
MINUTES_RANGE = (-300, 1)

# A copy's number the site adds to a name filed twice: "NO CITY COUNCIL MEETINGS 622026 (1)".
COPY = re.compile(r"\s*\(\d+\)\s*$")
MINUTES = re.compile(r"\bminutes?\b", re.I)
AGENDA_FOLDER = re.compile(r"\b(?:agendas?|notices?|postings?)\b", re.I)
# "Cancelled", "cancellation", or "No ... meeting" as a phrase first ("NO LYNN CITY COUNCIL MEETING", "Notice: No
# Planning Board Meeting"), not a name that starts with "No" ("No Place for Hate Committee").
CANCELLED = re.compile(r"\bcancel(?:l?ed|lation)\b|^\s*(?:notice\s*(?:of\s*)?[:\-–]?\s*)?no\s+(?:[^\s\d]+\s+){0,6}?"
                       r"meetings?\b", re.I)
POSTPONED = re.compile(r"\bpostponed\b", re.I)
REVISED = re.compile(r"\b(?:amended|revised|updated|corrected)\b", re.I)
SPECIAL = re.compile(r"\bspecial\b", re.I)
# What a cancellation's or postponement's notice says before the date it moves the meeting to: "POSTPONED to May 12",
# "Next Meeting June 2", "rescheduled for Tuesday, June 9"; "for" only after a word that moves it ("Meeting Cancelled
# for June 2" is June 2's).
ANOTHER_DATE = re.compile(r"(?:\b(?:to|until|next\s+meeting|instead)|\b(?:rescheduled|postponed|moved)\b[^\d]{0,30}?\bfor)"
                          r"\s*[:\-–]?\s*(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s*)?$", re.I)
# A name's words and the marks that part its phrases ("Pickering Middle School - Building Committee").
TOKEN = re.compile(r"[A-Za-z0-9'&]+|[-–:|,;()/]")
COMMITTEE_TOKEN = re.compile(r"^(?:sub-?committee|committee)$", re.I)
# Words that end a committee's name before it, or after "on ...": what the file is, the meeting's status, how it's held.
NOT_A_NAME = frozenset("meeting meetings mtng agenda agendas minutes notice notices posting amended revised updated "
                       "corrected cancelled canceled cancellation postponed rescheduled special regular joint no pdf "
                       "hybrid virtual remote".split())
# Words that join a committee's name and so don't start one.
JOINING = frozenset("and & of the for on to at".split())
# A folder of a year is one whose name has a year (or a school or fiscal year's: "2025-2026", "FY2026"): "2026",
# "2026 Meetings", "MINUTES 2026", "Planning Board 2026". A name with years further apart ("2019-2026") isn't one.
FISCAL_YEAR = re.compile(r"\bFY\s?-?(20\d{2})\b", re.I)


# ---- The list of boards -------------------------------------------------------------------

LINK = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)


def label(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def page_id(url: str) -> str:
    """A board's page's own name in its address, which its meetings' ids are made from, so a link labelled anew
    doesn't change them: ".../municipal_meetings_page/planning_board" -> "planning_board"."""
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1].lower()


def boards(index_html: str, index_url: str, exclude: list[str] | tuple[str, ...] = (),
           pages: dict | None = None) -> list[dict]:
    """The boards a city's page of them lists: each link to a page right below it on the site
    (/community/municipal_meetings_page/planning_board below /community/municipal_meetings_page), with its label,
    once each, in the page's order: [{"name": "Planning Board", "url": ...}]. A board whose label is in `exclude`
    (any case) is left out. `pages` ([civiclive_meetings.pages]) names a page's board otherwise than its label: its
    key is the label, the page's address, or its page_id; each board's "page" is its page_id."""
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
            renamed = {words(k): v for k, v in (pages or {}).items()}
            name = next((renamed[k] for k in (words(name), words(url), words(page_id(url))) if k in renamed), name)
            found.append({"name": name, "url": url, "page": page_id(url)})
    return found


# ---- A board's library --------------------------------------------------------------------

def year_of(item: dict) -> int | None:
    """The year a folder of a year is for ("2026 Meetings" -> 2026; a school year's, "2025-2026", its later year), or
    None for another folder or a file."""
    if not contentitems.is_folder(item):
        return None
    name = FISCAL_YEAR.sub(r" \1 ", str(item.get("Name") or ""))
    years = sorted({int(y) for y in contentitems.YEAR.findall(name)})
    if not years or len(years) > 2 or (len(years) == 2 and years[1] - years[0] != 1):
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
    "Meeting Notices"), or None, for a folder that names both ("Agendas & Minutes") or neither."""
    minutes, agendas = bool(MINUTES.search(name)), bool(AGENDA_FOLDER.search(name))
    return None if minutes == agendas else "minutes" if minutes else "agenda"


def walk(folders: list[dict], folder_items: Callable[[str], list[dict]]
         ) -> Iterator[tuple[dict, str, str | None, str]]:
    """Every file in the folders of years given (year_folders), and in their folders one level down: (the file's
    item, the folder it's in, as "2026/Agendas" for showing only, the kind that folder holds, or None, and the id
    of the folder of a year it's in, by which the folder is known whatever it's named). folder_items(id) asks the
    service for a folder's items."""
    for folder in folders:
        for item in folder_items(folder["id"]):
            if not contentitems.is_folder(item):
                yield item, folder["name"], None, folder["id"]
                continue
            name = str(item.get("Name") or "")
            kind = folder_kind(name)
            for inner in folder_items(str(item.get("ItemId"))):
                if not contentitems.is_folder(inner):
                    yield inner, f"{folder['name']}/{name}", kind, folder["id"]


# ---- A file's name ------------------------------------------------------------------------

def clean(name: str) -> str:
    """A name as read: its HTML entities decoded ("Planning Board Meeting  &amp; Agenda"), a copy's number
    taken off ("(1)"), ".pdf" typed into it taken out, underscores for spaces, and its spaces made single."""
    name = COPY.sub("", html.unescape(name or ""))
    name = re.sub(r"\.(?:pdf|docx?)\b", " ", name, flags=re.I).replace("_", " ")
    return " ".join(name.split())


def committee_phrase(text: str, town: str = "") -> tuple[list[str], bool] | None:
    """The committee or subcommittee a name gives, as its title writes it: the words before "Committee" (or
    "Subcommittee", "Sub Committee") back to a mark, a figure, a word that says what the file is, or the town's name,
    and after it "of the Whole" or "on ..." ("Ways And Means Committee", "Committee on Ordinances", "Subcommittee on
    Budget"); and whether it's a subcommittee. None for a name that names none."""
    tokens = TOKEN.findall(text)
    stop = NOT_A_NAME | set(words(town).split())
    for i, token in enumerate(tokens):
        sub = token.lower() in ("subcommittee", "sub-committee") or (
            token.lower() == "committee" and i and tokens[i - 1].lower() == "sub")
        if not COMMITTEE_TOKEN.match(token):
            continue
        start = i - 1 if sub and token.lower() == "committee" else i
        before = []
        for word in reversed(tokens[:start]):
            if not word[0].isalnum() or word.isdigit() or word.lower() in stop:
                break
            before.insert(0, word)
        while before and before[0].lower() in JOINING:
            before.pop(0)
        after = []
        rest = tokens[i + 1:]
        if [w.lower() for w in rest[:3]] == ["of", "the", "whole"]:
            after = rest[:3]
        elif rest and rest[0].lower() == "on":
            for word in rest[1:]:
                if not word[0].isalnum() or word.isdigit() or word.lower() in stop:
                    break
                after.append(word)
            after = ["on", *after] if after else []
        return [*before, "Subcommittee" if sub else "Committee", *after], sub
    return None


def committee_of(text: str, board: str, town: str = "") -> tuple[str, str] | None:
    """The board a committee or subcommittee a name gives (committee_phrase, in the name without its page's board's
    own name) is, and the committee's own name, which its meetings' ids are made from: ("", "") for a name that
    names none; the page's `board` for a committee sharing a word with it ("Conservation Committee" for the
    Conservation Commission, "Pickering Middle School - Building Committee" for the Pickering Building Committee);
    else the board's name and the committee's ("City Council Ways And Means Committee", "School Committee Finance
    Subcommittee", "Human Rights Commission Subcommittee" for "Lynn Human Rights Sub Committee"). None for a committee
    with no name of its own ("Joint Committee Meeting")."""
    found = committee_phrase(text, town)
    if not found:
        return "", ""
    phrase, sub = found
    own = [w for w in phrase if w not in ("Committee", "Subcommittee")]
    if not own and not sub:
        return None
    board_words = set(words(board).split())
    if sub:
        kind = re.search(r"\bsub\s*-?\s*committee\b", board, re.I)
        if kind:
            return board, ""
        # A subcommittee named with its board's own words is the board's: "Human Rights Sub Committee".
        while phrase and phrase[0] not in ("Subcommittee",) and phrase[0].lower() in board_words:
            phrase = phrase[1:]
    elif distinct_words(" ".join(own), town) & distinct_words(board, town):
        return board, ""
    # A name typed in capitals ("ENVIRONMENTAL AFFAIRS COMMITTEE") is written as a title.
    name = " ".join(w.title() if all(o.isupper() for o in own if o.isalpha()) else w for w in phrase)
    return (name if words(name).startswith(words(board)) else f"{board} {name}"), name


def board_of(text: str, board: str, others: list[str], bodies: dict, town: str = ""
             ) -> tuple[str | None, bool, str]:
    """The board a name is of, whether that's another board than its page's, and, for a committee, its own name (for
    its meetings' ids): a name in `bodies` (words in names -> boards) it has, the longest; else, beside its page's
    board's name, another of the city's boards it names (`others`), the longest; else a committee or subcommittee it
    names (committee_of), or None for one with no name of its own; else its page's `board`."""
    named = find_board(text, [], bodies)
    if named:
        return named, words(named) != words(board), ""
    rest = dates.without_dates(text)
    own_name = re.compile(r"\b" + r"\W+".join(map(re.escape, words(board).split())) + r"\b", re.I)
    rest = own_name.sub(" - ", rest, count=1) if words(board).strip() else rest
    other = find_board(rest, [o for o in others if words(o) != words(board)], {})
    if other:
        return other, True, ""
    committee = committee_of(rest, board, town)
    if committee is None:
        return None, False, ""
    body, own = committee
    return (body or board), bool(body) and body != board, own


def meeting_date(text: str, kind: str, created: date | None, first: bool = False) -> tuple[date | None, str | None]:
    """The meeting's date in a name, and why there's none (None when there's one): an agenda's latest date, minutes'
    first, and a cancellation's or postponement's first ("May 5 POSTPONED to May 12" is May 5's). Figures run together are read in the kind's window from `created`, the day the file was filed; a date that
    contradicts that day (AGENDA_RANGE, MINUTES_RANGE) isn't the meeting's."""
    written = dates.find_dates(text)
    if first:
        # A cancellation's or postponement's notice can give the meeting it moves to as well: not this meeting's.
        moved = [f for f in written if ANOTHER_DATE.search(text[:f.start])]
        if moved and len(moved) == len(written):
            return None, "gives only the date of another meeting"
        written = [f for f in written if f not in moved]
    found = [f.day for f in written]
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
    day = found[0] if kind == "minutes" or first else max(found)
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
    status = "scheduled"
    if kind == "agenda":
        status = "cancelled" if CANCELLED.search(text) else "postponed" if POSTPONED.search(text) else "scheduled"
    day, why = meeting_date(text, kind, date.fromisoformat(created[:10]) if created else None, status != "scheduled")
    if why:
        return None, why
    body, misfiled, committee = board_of(text, board, others or [], settings.get("bodies", {}), town)
    if body is None:
        return None, "names a committee, but not which"
    rest = dates.without_dates(text)
    return {"kind": kind, "status": status, "revised": bool(REVISED.search(text)), "date": day.isoformat(),
            "start_time": start_time(rest), "body": body, "special": bool(SPECIAL.search(text)),
            "misfiled": misfiled, "committee": committee}, None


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
    pages = settings.get("pages", {})
    if not isinstance(pages, dict) or not all(isinstance(v, str) and v.strip() for v in pages.values()):
        raise SystemExit(f"{where}: pages must map a board's page (its label on the list, or its address) to the "
                         'board\'s name, like "Assessors" = "Board of Assessors".')
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None
    for key in ("max_documents_per_run", "agenda_days"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
