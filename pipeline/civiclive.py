"""Every board's agendas and minutes from a city's CivicLive website.

CivicLive (a city's website, "Website by Civiclive", its files on cdnsm*-hosted2.civiclive.com) draws each
document library with the same script and service as SharpSchool (pipeline/contentitems.py). A city files its
boards' meeting notices, agendas and minutes there, a library on each board's page. Lynn, Massachusetts lists its
boards on one page (/community/municipal_meetings_page), each linking the board's own page below it
(/community/municipal_meetings_page/planning_board; a page can redirect elsewhere on the site, as the City
Council's does to /cms/one.aspx?pageId=135503; another city's list can link a page by its number,
/cms/One.aspx?pageId=135583). Each board's library has a folder a year ("2026", "2026 Meetings",
"2025-2026", "FY2026", "Planning Board 2026": the year and nothing else but the board's name and words that say what a
folder of meetings holds; "Budget 2026" and "City Council Meeting Schedule 2026" are folders of something else),
holding the year's files, or folders of them by kind ("Agendas", "Minutes", "MINUTES 2026"). A folder of the top
folder that isn't a year's but holds folders of years is a group (group_board): its board's, by its name, when one
page holds more than one board's files ("Library Board of Trustees/2026" and "Grand Army of the Republic (GAR)/2026"
on the Library and GAR Trustees' page), a committee's ("Ways And Means Committee/2023" on the City Council's), or the
page's own board's for a name that says only what it holds ("Minutes/2026"). A folder that holds a board's files
directly, with no folders of years, is read when its name says whose (flat_board): the page's board's ("MEETING
MINUTES" on the Housing Authority's page), a committee's, or another board's on the list ("Redevelopment Authority
Board" on the EDIC's). A fiscal or calendar year's folder ("FY26", "FY 25-26", "Calendar Year 2026") is a year's, a
fiscal year the year it ends (year_of). [civiclive_meetings.pages] names a page's board otherwise than its link's
label.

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
minutes if its name says so, else the meeting's agenda or notice. "Cancelled", "canceled" or "cancellation", or "No"
(first, after a mark or the town's name) and, within a few words, "Meeting" ("NO CITY COUNCIL MEETINGS 06.16.2026",
"No Regular Meeting", "Planning Board - No Meeting"), cancels the meeting, unless what starts with "No" is a name: a
board's (its page's own included) or a `bodies` name ("No Place for Hate Committee Meeting" on its own page); "postponed" postpones it. A meeting's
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
bodies (the longest); else, beside its page's board's name, another board from the list that the title's first
phrase ends with, after what the file is set off by a mark where the title starts with that (a file misfiled: "Board
of Assessors - Meeting Agenda", "Agenda - Board of Health"; not "City Council Meeting - Assessors Tax Classification
Hearing", "Joint Meeting with School Committee", "Meeting Agenda - City Council Chambers", or the page's board joined
to another, "City Council and Board of Health Joint Meeting"); else a
committee or subcommittee, whichever it names first, named as the title writes it: the words before "Committee" (or
"Subcommittee", "Sub-Committee") back to a mark, a figure or a word that says what the file is, and "of the Whole",
"on ..." or "for ..." after it, "&" read as "and" and a name in capitals as a title. The page's board's own name, with
the town's before it or not, is taken out of the name first, so a committee's name is the same whatever the board is
called in the config. One that shares a word
with its page's board is the board's ("Conservation Committee" for the Conservation Commission); any other is a board
of its own, its page's board's name before its own unless it starts with it ("Ways And Means Committee" on the City
Council's page is the "City Council Ways And Means Committee", "Finance Subcommittee" on the School Committee's the
"School Committee Finance Subcommittee"), and its meetings' ids are made from its page's and its own name. A committee
with no name of its own ("Joint Committee Meeting") is reported, not taken for the page's board's meeting.

This module has the parts that need no network or storage; the run is pipeline/fetch_civiclive_meetings.py.
"""

from __future__ import annotations

import html
import json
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
CANCELLED = re.compile(r"\bcancel(?:l?ed|lation)\b", re.I)
# "No Meeting", or "No" and a known board's name (not one that starts with "No") and "Meeting", first or after a mark:
# "NO LYNN CITY COUNCIL MEETING", "Notice: No Planning Board Meeting", "Planning Board - No Meeting"; not "No Place for
# Hate Committee Meeting" (cancelled()).
NO_MEETING = r"(?:^|[\-–:|]\s*|{town})(?:notice\s*(?:of\s*)?[:\-–]?\s*)?(no)\s+(?:[^\s\d]+\s+){{0,6}}?meetings?\b"
POSTPONED = re.compile(r"\bpostponed\b", re.I)
REVISED = re.compile(r"\b(?:amended|revised|updated|corrected)\b", re.I)
SPECIAL = re.compile(r"\bspecial\b", re.I)
# What a cancellation's or postponement's notice says before the date it moves the meeting to: "POSTPONED to May 12",
# "Next Meeting June 2", "rescheduled for Tuesday, June 9"; "for" only after a word that moves it ("Meeting Cancelled
# for June 2" is June 2's).
ANOTHER_DATE = re.compile(r"(?:\b(?:to|until|next\s+meeting|instead)|\b(?:rescheduled|postponed|moved)\b[^\d]{0,30}?\bfor)"
                          r"\s*[:\-–]?\s*(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s*)?$", re.I)
# A name's words and the marks that part its phrases ("Pickering Middle School - Building Committee").
TOKEN = re.compile(r"[A-Za-z0-9':]+(?<!:)|[-–:|,;()/]")
# Words that end a committee's name before it, or after "on ..." or "for ...": what the file is, the meeting's
# status, how it's held. ("No" isn't one: a cancellation's "No ... Meeting" ends at "Meeting", and "No Place for
# Hate Committee" is a name.)
NOT_A_NAME = frozenset("meeting meetings mtng agenda agendas minutes notice notices posting hearing hearings amended "
                       "revised updated "
                       "corrected cancelled canceled cancellation postponed rescheduled special regular joint pdf "
                       "hybrid virtual remote at".split())
# What a file is, written first and set off by a mark before the board it's of: "Agenda - Board of Health", "Notice of
# Meeting - Planning Board", "Public Hearing - Planning Board" (named_board).
KIND_FIRST = (r"(?:(?:regular|special)\s+)?(?:agenda|minutes|notice(?:\s+of\s+(?:public\s+)?meeting)?|meeting\s+notice|"
              r"meeting\s+agenda|public\s+hearing|hearing|posting|meeting)s?")
# Pairs of words that end an "on ..." or "for ..." after a committee's name.
NOT_A_NAME_PAIRS = (("public", "hearing"), ("executive", "session"))
# Words that join a committee's name and so neither start nor end one.
JOINING = frozenset("and of the for on to at with".split())
# Words that say what a folder of a year's meetings holds (year_of): beside the year and its board's name, a folder's
# name with any other word is a folder of something else ("Budget 2026", "Interview Schedule 2023/2024").
YEAR_FOLDER_WORDS = frozenset("agenda agendas minutes minute meeting meetings document documents notice notices posting "
                              "postings packet packets file files record records archive archives fy cy fiscal "
                              "calendar school year board and of the".split())
# Words for a folder of meetings' files, without a board's name (flat_board): "MEETING MINUTES", "Agendas".
MEETING_FOLDER_WORDS = frozenset("agenda agendas minutes minute meeting meetings notice notices posting postings packet "
                                 "packets".split())
# A fiscal or calendar year written with its prefix, its year in two figures or four, or a fiscal year by the two it
# spans: "FY2026", "FY26", "FY 25-26", "CY2026", "Fiscal Year 26", "Calendar Year 2026" (year_of).
PREFIXED_YEAR = re.compile(r"\b(?:[FC]Y|(?:fiscal|calendar)\s+year)\s?['-]?\s?(20\d{2}|\d{2})"
                           r"(?:\s?[-–/]\s?(20\d{2}|\d{2}))?\b", re.I)


# ---- The list of boards -------------------------------------------------------------------

LINK = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)


def label(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def page_id(url: str) -> str:
    """A board's page's own name in its address, which its meetings' ids are made from, so a link labelled anew
    doesn't change them: ".../municipal_meetings_page/planning_board" -> "planning_board". The name a page's
    meetings' ids are first made from is kept by the page's number on the site (site_page), so an address renamed
    later doesn't change them either."""
    numbered = numbered_page(url)
    if numbered:
        return f"page-{numbered}"
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1].lower()


def numbered_page(url: str) -> str | None:
    """The page a link to the site's page by its number names ("/cms/One.aspx?portalId=109810&pageId=135583" ->
    "135583"), or None for any other link."""
    parts = urlsplit(url)
    if not parts.path.lower().endswith("/one.aspx"):
        return None
    found = SITE_PAGE.search("?" + parts.query)
    return found.group(1) if found else None


SITE_PAGE = re.compile(r"[?&]pageId=(\d+)", re.I)


def site_page(library: dict) -> str:
    """A board's page as the site numbers it, whatever its address is named: its library's settings' PageId
    ("page 136242"), else the pageId of the address the settings were read from, else the library's own folder
    ("folder 142650"), which is the same page's while its library is."""
    settings = library.get("settings") or ""
    try:
        found = str(json.loads(settings).get("PageId") or "")
    except (ValueError, TypeError, AttributeError):
        found = ""
    if not found.isdigit():
        match = SITE_PAGE.search(html.unescape(settings).replace("\\u0026", "&"))
        found = match.group(1) if match else ""
    return f"page {found}" if found.isdigit() else f"folder {library.get('folder')}"


def boards(index_html: str, index_url: str, exclude: list[str] | tuple[str, ...] = (),
           pages: dict | None = None) -> list[dict]:
    """The boards a city's page of them lists: each link to a page right below it on the site
    (/community/municipal_meetings_page/planning_board below /community/municipal_meetings_page), or to a page of
    the site by its number (/cms/One.aspx?pageId=135583), but the list's own, with its label, once each, in the page's
    order: [{"name": "Planning Board", "url": ...}]. A board whose label is in `exclude` (any case) is left out.
    `pages` ([civiclive_meetings.pages]) names a page's board otherwise than its label: its key is the label, the
    page's address, or its page_id; each board's "page" is its page_id."""
    index = urlsplit(index_url)
    below = index.path.rstrip("/").lower() + "/"
    # The list's own number, from the address the page is drawn for ("<base href=...pageId=136134>", or its form's).
    own = next((numbered_page(urljoin(index_url, html.unescape(m))) for m in re.findall(
        r"""<(?:base\b[^>]*\bhref|form\b[^>]*\baction)\s*=\s*["']([^"']+)""", index_html, re.I)
        if numbered_page(urljoin(index_url, html.unescape(m)))), None) or numbered_page(index_url)
    links = LINK.findall(index_html)
    # A list that links its boards' pages below it (Lynn's) has them all so: a page linked by its number there is
    # the site's menu's, not a board's. Only a list with none below it is read by its pages' numbers.
    by_number = not any(
        urlsplit(u).hostname == index.hostname and urlsplit(u).path.lower().startswith(below)
        and urlsplit(u).path.lower()[len(below):].strip("/") and "/" not in urlsplit(u).path.lower()[len(below):].strip("/")
        for u in (urljoin(index_url, html.unescape(h).strip()) for h, _ in links))
    leave_out = {words(e) for e in exclude}
    found, seen = [], set()
    for href, text in links:
        url = urljoin(index_url, html.unescape(href).strip())
        parts = urlsplit(url)
        rest = parts.path.lower()[len(below):] if parts.path.lower().startswith(below) else ""
        name = label(text)
        numbered = numbered_page(url)
        if parts.hostname != index.hostname or not name:
            continue
        if numbered:
            if numbered == own or not by_number:
                continue
            # A page by its number, whatever else the link's address carries.
            url = f"{parts.scheme}://{parts.netloc}{parts.path}?pageId={numbered}"
        elif not rest.strip("/") or "/" in rest.strip("/"):
            continue
        else:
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

def year_of(item: dict, board: str = "", town: str = "") -> int | None:
    """The year a folder of a year is for ("2026 Meetings" -> 2026; a school year's, "2025-2026", its later year), or
    None for another folder or a file. A folder is a year's when its name, without the year, its board's name, and
    words that say what a folder of meetings holds (YEAR_FOLDER_WORDS), is nothing: "2026", "MINUTES 2026", "FY2026",
    "FY26", "Calendar Year 2026", "Planning Board 2026", "Lynn Planning Board 2026" (the town's name too), "2026 Board
    Meetings"; not "Budget 2026", "Election 2026" or "City Council Meeting Schedule 2026", which are folders of
    something else. A fiscal year is the year it ends, as a school year is: FY2026 (July 2025 to June 2026 in most
    towns) is 2026, so its folder is read for a `since` in 2026, and for one in 2025 too, as it holds that year's
    meetings from July."""
    if not contentitems.is_folder(item):
        return None
    name = PREFIXED_YEAR.sub(lambda m: " ".join(f" {full_year(y)} " for y in m.groups() if y), str(item.get("Name") or ""))
    years = sorted({int(y) for y in contentitems.YEAR.findall(name)})
    if not years or len(years) > 2 or (len(years) == 2 and years[1] - years[0] != 1):
        return None
    rest = (set(words(contentitems.YEAR.sub(" ", name)).split()) - set(words(board).split()) - set(words(town).split())
            - YEAR_FOLDER_WORDS)
    return None if rest else years[-1]


def full_year(year: str) -> int:
    """A year written in two figures or four: "26" is 2026, "99" 1999 (a folder older than any `since`)."""
    return int(year) if len(year) == 4 else (1900 if int(year) > 50 else 2000) + int(year)


def other_folders(top: list[dict], board: str = "", town: str = "", known: dict | None = None) -> list[str]:
    """The names of a library's top folder's folders that aren't a year's: not read, but reported, so a library
    whose folders are named some other way is seen."""
    known = known or {}
    return [str(f.get("Name") or "") for f in top if contentitems.is_folder(f) and year_of(f, board, town) is None
            and str(f.get("ItemId")) not in known]


def year_folders(top: list[dict], years: Callable[[int], bool], board: str = "", town: str = "",
                 known: dict | None = None) -> list[dict]:
    """The library's folders of years `years` takes, as {"name", "id", "year"}. A folder `known` read as a year's
    before (its id -> its year) stays one, with that year, whatever it's named now or the board is called."""
    known = known or {}
    found = []
    for f in top:
        folder_id = str(f.get("ItemId"))
        year = year_of(f, board, town) if contentitems.is_folder(f) else None
        if year is None and contentitems.is_folder(f) and folder_id in known:
            year = int(known[folder_id])
        if year is not None and years(year):
            found.append({"name": str(f.get("Name") or ""), "id": folder_id, "year": year})
    return found


def group_board(name: str, board: str, town: str = "") -> tuple[str, str] | None:
    """The board a folder of a library's top folder holding folders of years is of, by its name, and its own name, for
    its meetings' ids ("" for its page's board's), or None for a committee with no name of its own ("Joint Committee"):
    - its page's `board` for a name that, but for words that say what a folder of meetings holds and the town's, is
      nothing or the board's name or initials ("Minutes", "Archive", "Council", "ZBA"), or names no body and shares no
      word with the board's ("Special Meetings", "Budget", "Workshops");
    - a committee as a file's name gives one (committee_of: "Ways And Means Committee" on the City Council's page is
      the "City Council Ways And Means Committee");
    - else, a name with a word for a body (fetch_meetings.BOARD_WORD: "Library Board of Trustees") or that shares a
      word with the board's ("Grand Army of the Republic (GAR)" on the Library and GAR Trustees' page), a board of its
      own, named as the folder is."""
    from pipeline.fetch_meetings import BOARD_WORD
    name = " ".join(name.split())
    town_words = set(words(town).split())
    board_words = set(words(board).split()) - town_words
    rest = set(words(name).split()) - town_words - JOINING - (YEAR_FOLDER_WORDS - {"board"})
    initials = "".join(w[0] for w in words(board).split() if w not in JOINING and w not in town_words)
    if not rest or rest <= board_words or rest == {initials}:
        return board, ""
    if re.search(r"\bcom+it+e+s?\b|\bsub-?\s*com+it+e+s?\b", name, re.I):
        committee = committee_of(name, board, town)
        if committee is None:
            return None
        return (committee[0], committee[1]) if committee[1] else (board, "")
    if BOARD_WORD.search(name) or distinct_words(name, town) & distinct_words(board, town):
        return name, name
    return board, ""


def flat_board(name: str, board: str, others: list[str] | tuple[str, ...] = (), town: str = ""
               ) -> tuple[str, str] | None:
    """The board a folder of a library holding its files directly, with no folders of years, is of, by its name, as
    group_board gives it, or None for a folder of something else, which isn't read. Its name says whose meetings it
    holds: its page's `board`'s whole name or initials ("Human Rights Commission" on that board's page, "LHA Minutes"),
    or words for meetings' files alone ("MEETING MINUTES", "Agendas"); a committee's name ("Charter Review Committee"
    on the City Council's); or another board's whole name from the list, `others` ("Redevelopment Authority Board" on
    the EDIC's page); each with nothing else but words that say what a folder of meetings holds (YEAR_FOLDER_WORDS) and
    the town's name. Any other name is a folder of something else: one with another word ("City Council Meeting
    Schedule 2026", "Statement from the Lynn City Council", "Proposed Ordinances"), part of a board's name only
    ("Council", or "Committee Meetings", not the School Committee's), or no word for meetings ("Documents",
    "Archive")."""
    name = " ".join(name.split())
    town_words = set(words(town).split())

    def words_of(of: str) -> set[str]:
        return {w for w in set(words(contentitems.YEAR.sub(" ", of)).split()) - town_words - JOINING
                if not w.isdigit()}

    found = words_of(name)
    board_words = words_of(board)
    # Its whole name, with or without what it's called for short in brackets: "Grand Army of the Republic (GAR)".
    whole = board_words <= found or words_of(re.sub(r"\([^)]*\)", " ", board)) <= found
    # Its board's initials, with the town's or not: "ZBA", "LHA" for the (Lynn) Housing Authority.
    own = "".join(w[0] for w in words(board).split() if w not in JOINING and w not in town_words)
    initials = ({own, "".join(w[0] for w in words(town).split()) + own}
                | set(words(" ".join(re.findall(r"\(([^)]*)\)", board))).split())) & found
    if found and not found - board_words - initials - YEAR_FOLDER_WORDS and (
            whole or initials or (found & MEETING_FOLDER_WORDS and found <= YEAR_FOLDER_WORDS)):
        return board, ""
    named = [o for o in others if words(o) != words(board) and words_of(o)
             and words_of(o) <= found and not found - words_of(o) - YEAR_FOLDER_WORDS]
    if named:
        other = max(named, key=lambda o: len(words_of(o)))
        return other, other
    if re.search(r"\bcom+it+e+s?\b|\bsub-?\s*com+it+e+s?\b", name, re.I):
        committee = committee_of(name, board, town)
        if committee and committee[1] and not (found - words_of(committee[1]) - YEAR_FOLDER_WORDS
                                               - {"committee", "subcommittee"}):
            return committee[0], committee[1]
    return None


def folder_kind(name: str) -> str | None:
    """The kind of file a folder holds, by its name: "minutes" ("Minutes", "MINUTES 2026"), "agenda" ("Agendas",
    "Meeting Notices"), or None, for a folder that names both ("Agendas & Minutes") or neither."""
    minutes, agendas = bool(MINUTES.search(name)), bool(AGENDA_FOLDER.search(name))
    return None if minutes == agendas else "minutes" if minutes else "agenda"


def walk(folders: list[dict], folder_items: Callable[[str], list[dict]]
         ) -> Iterator[tuple[dict, str, str | None, str]]:
    """Every file in the folders of years given (year_folders), and in their folders one level down (but a board's
    folder with no years, "flat", its own files only): (the file's
    item, the folder it's in, as "2026/Agendas" for showing only, the kind that folder holds, or None, and the id
    of the folder of a year it's in, by which the folder is known whatever it's named). folder_items(id) asks the
    service for a folder's items."""
    for folder in folders:
        for item in folder_items(folder["id"]):
            if not contentitems.is_folder(item):
                # A folder of a year in a folder of a kind ("Minutes/2026"): that kind.
                yield item, folder["name"], folder.get("kind"), folder["id"]
                continue
            if folder.get("flat"):
                # A board's folder with no years: its own files only, so it's a request a run, however it's filled.
                continue
            name = str(item.get("Name") or "")
            kind = folder_kind(name) or folder.get("kind")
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


def committee_phrase(text: str, town: str = "") -> tuple[str, bool, int] | None:
    """The committee or subcommittee a name gives first, as its title writes it: the words before "Committee" (or
    "Subcommittee", "Sub Committee", "Sub-Committee") back to a mark, a figure, a word that says what the file is,
    or the town's name; and after it "of the Whole", or "on ..." or "for ..." to such a word, a time, "Public
    Hearing" or "Executive Session" ("Ways and Means Committee", "Committee on Ordinances", "Subcommittee on
    Budget", "Committee for Community Preservation"). "&" is "and", and a name typed in capitals is written as a
    title ("COMMITTEE ON FINANCE" is "Committee on Finance"). Returns the name, whether it's a subcommittee, and
    where it starts in the text; None for a text that names none."""
    text = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", text)
    # "&" is "and", in capitals between words typed in capitals ("WAYS & MEANS COMMITTEE").
    text = re.sub(r"\b([A-Za-z]+)\s*&\s*(?=([A-Za-z]+)\b)|&", lambda m: (m.group(1) or "") + (
        " AND " if m.group(1) and m.group(1).isupper() and m.group(2).isupper() else " and "), text)
    found = [(m.group(), m.start()) for m in TOKEN.finditer(text)]
    merged = []
    for word, at in found:
        if word.lower() == "committee" and merged and merged[-1][0].lower() == "sub":
            merged[-1] = ("Subcommittee", merged[-1][1])
        else:
            merged.append((word, at))
    tokens = [w for w, _ in merged]
    stop = NOT_A_NAME | set(words(town).split())

    def ends(word: str) -> bool:
        return not word[0].isalnum() or any(c.isdigit() for c in word) or word.lower() in stop

    for i, token in enumerate(tokens):
        if token.lower() not in ("committee", "subcommittee"):
            continue
        sub = token.lower() == "subcommittee"
        start = i
        while start and not ends(tokens[start - 1]):
            start -= 1
        while start < i and tokens[start].lower() in JOINING:
            start += 1
        after = tokens[i + 1:]
        tail = []
        if [w.lower() for w in after[:3]] == ["of", "the", "whole"]:
            tail = after[:3]
        elif after and after[0].lower() in ("on", "for"):
            for j, word in enumerate(after[1:], 1):
                pair = tuple(w.lower() for w in after[j:j + 2])
                # Another committee named after it ("Committee on Finance and Committee on Rules") is its own.
                if ends(word) or pair in NOT_A_NAME_PAIRS or word.lower() in ("committee", "subcommittee"):
                    break
                tail.append(word)
            while tail and tail[-1].lower() in JOINING:
                tail.pop()
            tail = [after[0], *tail] if tail else []
        phrase = [*tokens[start:i], "Subcommittee" if sub else "Committee", *tail]
        if all(w.isupper() for w in phrase if w.isalpha() and w not in ("Committee", "Subcommittee")):
            phrase = [w.lower() if w.lower() in JOINING else w.title() for w in phrase]
        return " ".join(phrase), sub, merged[start][1]
    return None


def board_pattern(board: str, town: str = "", at_start: bool = False) -> re.Pattern:
    """A board's name, by its words, the town's name before it or not (a town's name the board's own name starts
    with left to it); with at_start, only as the text's first words, after marks and figures. Matches nothing for a
    board with no name."""
    town_words = words(town).split()
    core = words(board).split()
    while core and core[0] in town_words:
        core = core[1:]
    if not core:
        return re.compile(r"(?!)")
    town_part = r"(?:" + r"\W+".join(map(re.escape, town_words)) + r"\W+)?" if town_words else ""
    lead = r"[\W\d_]*" if at_start else r"\b"
    return re.compile(lead + town_part + r"\W+".join(map(re.escape, core)) + r"\b", re.I)


def without_board(text: str, board: str, town: str = "") -> str:
    """A name without its page's board's name, matched by its words, a town's name before it or not (board_pattern),
    so the rest is the same whether the board is named "City Council" or "Lynn City Council" in the config or the
    name."""
    return board_pattern(board, town).sub(" - ", text, count=1)


def committee_of(text: str, board: str, town: str = "") -> tuple[str, str, int] | None:
    """The board a committee or subcommittee a name gives (committee_phrase, in the name without its page's board's
    own name: without_board) is, the committee's own name, which its meetings' ids are made from, and where it
    starts: ("", "", -1) for a name that names none; the page's `board` for a committee sharing a word with it
    ("Conservation Committee" for the Conservation Commission, "Pickering Middle School - Building Committee" for the
    Pickering Building Committee); else the board's name and the committee's, unless the committee's starts with it
    ("City Council Ways and Means Committee", "School Committee Finance Subcommittee", "Human Rights Commission
    Subcommittee" for "Lynn Human Rights Sub Committee"). None for a committee with no name of its own ("Joint
    Committee Meeting", "Subcommittee Meeting")."""
    found = committee_phrase(text, town)
    if not found:
        return "", "", -1
    name, sub, at = found
    own = [w for w in name.split() if w not in ("Committee", "Subcommittee")]
    if not own:
        return None
    if sub and re.search(r"\bsub\s*-?\s*committee\b", board, re.I):
        return board, "", at
    if sub:
        # A subcommittee named with its board's own words is the board's: "Human Rights Sub Committee".
        board_words = set(words(board).split())
        parts = name.split()
        while parts and parts[0] != "Subcommittee" and parts[0].lower() in board_words:
            parts = parts[1:]
        name = " ".join(parts)
    elif distinct_words(" ".join(own), town) & distinct_words(board, town):
        return board, "", at
    return (name if words(name).startswith(words(board)) else f"{board} {name}"), name, at


def first_phrase(text: str, town: str = "", kind_first: bool = True) -> tuple[str, int]:
    """A title's first phrase, as meeting_names.words writes it, and where it starts: the words after marks, figures
    and the town's name (a date taken out before), and, with kind_first, after what the file is, set off by a mark
    ("Agenda - Board of Health"), up to a mark or a word that says what the file is. "&" and "/" join words, as
    "and" does."""
    text = text.replace("&", " and ").replace("/", " and ")
    town_part = r"(?:" + r"\W+".join(map(re.escape, words(town).split())) + r"\W+)?" if words(town).strip() else ""
    kinds = r"(?:" + KIND_FIRST + r"\s*[\-–:|]\s*)*" if kind_first else ""
    lead = re.match(r"[\W\d_]*" + town_part + kinds + r"[\W\d_]*" + town_part, text, re.I)
    start = lead.end() if lead else 0
    phrase = []
    for word in TOKEN.findall(text[start:]):
        if not word[0].isalnum() or word.lower() in NOT_A_NAME:
            break
        phrase.append(word)
    return words(" ".join(phrase)), start


def named_board(text: str, others: list[str], town: str = "", kind_first: bool = True) -> tuple[str, int] | None:
    """The listed board a title's first phrase (first_phrase) is the name of, the longest, and where that phrase
    starts: the board's name ends the phrase ("Board of Assessors - Meeting Agenda" names the Assessors, "Agenda -
    Board of Health" the Board of Health). A board named further in ("City Council Meeting - Assessors Tax
    Classification Hearing", "Joint Meeting with School Committee"), or with a place after it ("Meeting Agenda - City
    Council Chambers"), doesn't make it that board's; kind_first False, what the file is isn't skipped (the title
    starts with its page's board: "City Council Meeting - Assessors ...")."""
    first, start = first_phrase(text, town, kind_first)
    if re.match(r" (?:and|with) ", first):
        # "<the page's board> and <another board> Joint Meeting": the page's board's.
        return None
    found = [(-len(words(o).split()), o) for o in others if words(o).strip() and first.endswith(words(o))]
    return (min(found)[1], start) if found else None


def board_of(text: str, board: str, others: list[str], bodies: dict, town: str = ""
             ) -> tuple[str | None, bool, str]:
    """The board a name is of, whether that's another board than its page's, and, for a committee, its own name (for
    its meetings' ids): a name in `bodies` (words in names -> boards) it has, the longest; else, in the name without
    its page's board's name (without_board), whichever it names first of another of the city's boards (`others`) and
    a committee or subcommittee (committee_of; a board named where a committee is, as "Committee of the Whole", is
    the board), or None for a committee with no name of its own; else its page's `board`."""
    named = find_board(text, [], bodies)
    if named:
        return named, words(named) != words(board), ""
    undated = dates.without_dates(text)
    rest = without_board(undated, board, town)
    listed = [o for o in others if words(o) != words(board)]
    # Whether the title starts with its page's board's name: then a kind word after it isn't skipped.
    kind_first = not board_pattern(board, town, at_start=True).match(undated)
    # The page's board joined to another in the title's first phrase ("Regular Meeting - City Council and Planning
    # Board", "Planning Board/City Council"): the page's board's.
    joined, _ = first_phrase(undated, town, kind_first)
    if words(board) in joined and re.search(r" (?:and|with) ", joined) and any(
            words(o).strip() and words(o) in joined for o in listed):
        return board, False, ""
    other = named_board(rest, listed, town, kind_first)
    committee = committee_of(rest, board, town)
    if other and (committee is None or not committee[0] or other[1] <= committee[2]):
        return other[0], True, ""
    if committee is None:
        return None, False, ""
    body, own, _ = committee
    if own and any(words(own) == words(o) for o in listed):
        # Another board of the city's, named further in than the title's start ("Joint Meeting with School
        # Committee"): not a committee of this board's, and the meeting stays this board's.
        return board, False, ""
    return (body or board), bool(body) and body != board, own


def cancelled(text: str, names: list[str], town: str = "") -> bool:
    """Whether a name cancels its meeting: "Cancelled", "Canceled" or "Cancellation" in it, or "No" (first, after a
    mark, or after the town's name) and, within a few words, "Meeting": "NO LYNN CITY COUNCIL MEETING", "No Regular
    Meeting", "Planning Board - No Meeting", "No ZBA Meeting". Not where what starts with "No" is a name: one of
    `names` (the city's boards, its page's board among them, and `bodies`' names), as "No Place for Hate Committee
    Meeting" on its own page is."""
    if CANCELLED.search(text):
        return True
    town_part = r"\b" + r"\W+".join(map(re.escape, words(town).split())) + r"\W+" if words(town).strip() else "^"
    for found in re.finditer(NO_MEETING.format(town=town_part), text, re.I):
        rest = words(text[found.start(1):])
        if not any(words(n).startswith(" no ") and rest.startswith(words(n)) for n in names):
            return True
    return False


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
        known = [board, *(others or []), *settings.get("bodies", {}), *settings.get("bodies", {}).values()]
        status = ("cancelled" if cancelled(text, known, town)
                  else "postponed" if POSTPONED.search(text) else "scheduled")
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
