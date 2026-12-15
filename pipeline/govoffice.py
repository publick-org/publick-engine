"""A town's agendas and minutes from its GovOffice website (Catalis's government websites).

A GovOffice site names itself in every page (either mark is enough, as a site's design can change): its design is served from /repository/designs/templates/GO_<site>/,
its pages are /index.asp?SEC=<section id> (or a name the town gave the section, /selectboard-minutes), and its
footer reads "Government Websites by Catalis". Its menu (the <nav> of every page) nests each board's pages under it:
Alna's "Select Board, Assessors, and Board of Overseers" has "Selectboard meeting agendas & ZOOM links" and "Past
meeting minutes/videos"; Charlotte's Planning Commission has "2026 PC Meeting Minutes" and one page a year before it.

A page's own content is its <main>: an <article class="fullDisplay ..."> with the page's title (<h1>) and its
files, each a <div class="attachment"> with a link (class "link") to the file the town uploaded
(/vertical/sites/{<site id>}/uploads/<name>), labelled as the clerk typed it: "October 22, 2026", "December 1,
2026 Minutes.pdf", "Town Plan Hearing Minutes Dec 1, 2026.pdf". A section page that lists its items (Alna's "Past
meeting minutes/videos") links each (index.asp?SEC=<section>&DE=<item>), and the item's page has the files.

What a file is, is read from its label, else its file name (SB_Minutes_07-23-26.pdf): its date, whether it's an
agenda or minutes (else the kind its page's name gives, when the page names one kind), and whether the meeting was
special. A file with no date, or that is neither, isn't a meeting's document. Each page's board is its menu name
less the words for what it holds (agendas, minutes, years, "past", "meeting"), or, where nothing else is left
("Past meeting minutes/videos", "2026 Board Agendas, Minutes and Proposals"), the name of the menu entry it's under.

This module has the parts that need no network or storage; the run is pipeline/fetch_govoffice_meetings.py.
"""

from __future__ import annotations

import html
import re
from datetime import date
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

from pipeline import dates

SOURCE = "govoffice"
# A GovOffice page's marks: its design's folder, its pages' addresses, and its footer.
MARKS = (r"/repository/designs/templates/GO_", r"Government Websites by Catalis")
SECTION = re.compile(r"index\.asp\?SEC=", re.I)

# A menu entry for a page of a board's agendas or minutes, and entries that aren't one though they name them: a form
# to request an agenda item, a page of recordings only.
DOCUMENTS = re.compile(r"\b(?:agendas?|minutes)\b", re.I)
NOT_DOCUMENTS = re.compile(r"\b(?:request|form|forms|applications?\s+only)\b", re.I)
# A warrant isn't taken for an agenda: a board signs payroll and bills warrants, and a town meeting's warrant isn't a
# board's.
KIND = {"agenda": re.compile(r"\bagendas?\b", re.I), "minutes": re.compile(r"\bminutes?\b|\bmintues\b|\bmins?\b", re.I)}
# A special meeting, said so: "Special Meeting" (not a special permit, exception, education or election, nor every
# meeting of an "Emergency Management Committee").
SPECIAL = re.compile(r"\b(?:special|emergency)\s+(?:meeting|mtg|session)s?\b", re.I)
CANCELLED = re.compile(r"\bcancell?ed\b", re.I)
# A meeting moved to another day: its file's date isn't the meeting's.
MOVED = re.compile(r"\b(?:rescheduled|postponed|moved to)\b", re.I)


def moved_off(label: str) -> bool:
    """Whether a label says its meeting moved off its day or was called off: a part of it saying "POSTPONED",
    "Rescheduled to January 5", "moved to 1/5/27"; not "rescheduled from", "moved to the Fire Station", or an aside
    ("(Public Hearing postponed)")."""
    label = re.sub(r"\([^)]*\)|\[[^]]*\]", " ", label)
    for part in re.split(r"\s[-–|:]\s|[,;]", label):
        part = part.strip()
        if re.fullmatch(r"(?i)(?:meeting\s+)?(?:postponed|rescheduled|cancell?ed)(?:\s+to\b.*)?", part):
            return True
        if re.search(rf"(?i)\b(?:postponed|rescheduled|moved)\s+to\s+(?:{MONTH}|\d)", part):
            # Only the meeting's: nothing else in that part ("Smith site plan hearing postponed to 1/7/27" isn't).
            rest = dates.without_dates(part, yearless=True)
            rest = re.sub(r"(?i)\b(?:meeting|mtg|agenda|postponed|rescheduled|moved|to|the|has|been|is)\b|[^A-Za-z]+",
                          " ", rest)
            if not rest.strip():
                return True
    return False
# Words a page's name has besides its board's: what it holds, and when.
NOT_BOARD = re.compile(r"\b(?:agendas?|agenda['’]s|minutes|past|recent|current|archived?|archives|prior|years?'?|"
                       r"unapproved|audio|signed|old|misc|monthly|pending|approval|book|"
                       r"(?<!town )meetings?|videos?|video['’]s|recordings?|zoom|links?|transcripts?|proposals?|"
                       r"documents?|packets?|notices?|draft|approved|applications?|permits?|annual|warrants?|"
                       r"regular|special|workshops?|(?:public )?hearings?|site visits?|executive sessions?|"
                       # (A word before a body's word is the body's name: "Warrant Committee", "Permit Board".)
                       r"fiscal(?:\s+years?)?)\b(?!\s+(?:committees?|boards?|commissions?|council|authority)\b)|"
                       r"\b(?:fy\s*\d{2}(?:\d{2})?|\d{4}(?:\s*[-–]\s*\d{2,4})?|\d{1,2}/\d{1,2}/\d{2,4})\b|[/+,:()]|"
                       r"['’](?!s\b)", re.I)
# "and" or "&" left between words a name dropped ("Agendas and Minutes"), or at either end, isn't the board's.
AND = re.compile(r"(?:^|(?<=\s))(?:and|&)(?=\s|$)", re.I)
# Words that join a board's name to what's left out, at either end of what's left ("Minutes of the ...").
EDGE = re.compile(r"^(?:(?:of|to|for|the|on)\s+)+|(?:\s+(?:of|to|for|the|on))+$|^['’]s\b|\s['’]s$", re.I)
# What's left of a name that names no board, so the entry above names it.
GENERIC = {"", "board", "boards", "committee", "committees", "town", "city", "s", "board s", "government", "departments",
           "services", "home", "town hall", "town office", "town clerk", "boards committees", "boards commissions",
           "town government", "city government", "local government", "boards commissions committees", "calendar"}
ABBREVIATION = re.compile(r"[A-Z]{2,5}")
# The words of a name that names no one board ("Boards, Commissions & Committees", "Town Government").
GENERIC_WORDS = {"board", "boards", "committee", "committees", "commission", "commissions", "town", "city",
                 "government", "departments", "department", "services", "home", "hall", "office", "clerk", "local",
                 "calendar", "and", "s", "information", "info", "public", "municipal", "appointed", "elected",
                 "land", "use", "advisory", "standing", "ad", "hoc", "volunteer", "citizen", "other", "all", "list",
                 "councils", "authorities", "groups"}


def is_generic(name: str) -> bool:
    """Whether a name names no one board: nothing left, or only GENERIC's names or GENERIC_WORDS' words."""
    words = re.findall(r"[a-z]+", name.lower())
    return name.lower() in GENERIC or not words or all(w in GENERIC_WORDS for w in words)
# A page of a year before since's is an archive of what the reader doesn't want: "PC 2019 Meeting Minutes".
YEAR = re.compile(r"\b(20\d\d|19\d\d)\b")
# A two-digit year in a date ("7/24/14"): a page named only so is as old as its year.
SHORT_YEAR = re.compile(r"\b\d{1,2}/\d{1,2}/(\d{2})\b")


# A fiscal or school year ("2025-26", "2025/26", "2025-2026"): it ends in the second year.
SPAN = re.compile(r"\b(20\d\d)\s*[-–/]\s*(\d{2}|20\d\d)\b(?!\s*[-/]\s*\d)")
# A fiscal year by its ending year ("FY 2026", "FY26"): it began the year before.
FISCAL = re.compile(r"\bFY\s*(20\d\d|\d\d)\b(?!\s*[-–/]\s*\d)", re.I)


def years_of(name: str) -> list[int]:
    """The years a name gives: four-digit years, a fiscal or school year's both years, and a date's two-digit year."""
    spans = [int(end) if len(end) == 4 else 2000 + int(end) for _, end in SPAN.findall(name)]
    fiscal = [int(y) if len(y) == 4 else 2000 + int(y) for y in FISCAL.findall(name)]
    return [int(y) for y in YEAR.findall(name)] + spans + [y for end in fiscal for y in (end - 1, end)] + \
        [2000 + int(y) for y in SHORT_YEAR.findall(name)]
FILE_PATH = re.compile(r"\.(?:pdf|docx?|rtf)$", re.I)


def is_govoffice(page: str) -> bool:
    return any(re.search(mark, page) for mark in MARKS)


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def address(href: str, page_url: str) -> str:
    """A link's address, whole and in one form: GovOffice writes them with a newline and spaces before the path,
    without the scheme (//alna.maine.gov/index.asp?...), now and then with a backslash for a slash, and a section's id
    with or without braces, in either case, on a page's address (index.asp?SEC={0a20...} and SEC=0A20... are one
    page); a document manager listing's address is left as its page's script writes it."""
    try:
        url = urljoin(page_url, html.unescape(href).strip().replace("\\", "/"))
        parts = urlsplit(url)
        parts.hostname  # noqa: B018 (raises for a malformed host)
    except ValueError:
        # A malformed link ("http://[object Object]/x"): no address, so not followed.
        return ""
    path = re.sub(r"/{2,}", "/", parts.path)
    # A site's own files, linked in more than one spelling (/vertical/Sites/{...} and /vertical/sites/%7B...%7D): one.
    path = re.sub(r"(?i)^/vertical/sites/", "/vertical/sites/", path).replace("{", "%7B").replace("}", "%7D")
    path = re.sub(r"%[0-9a-f]{2}", lambda m: m.group(0).upper(), path)
    page = urlsplit(page_url)
    if parts.hostname and parts.hostname == page.hostname and page.scheme:
        # The site's own address in its own scheme (pages link it as http:// and https:// both).
        parts = parts._replace(scheme=page.scheme)
    url = parts._replace(path=path).geturl()
    if "index.asp" not in url.lower():
        return url
    return re.sub(r"(?i)\b(SEC|DE)=(?:%7B|\{)?([0-9a-f-]{36})(?:%7D|\})?",
                  lambda m: f"{m.group(1).upper()}={m.group(2).upper()}", url)


class _Menu(HTMLParser):
    """Each link in a page's <nav> menus, with the names of the entries it's under."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0  # inside <nav>
        self.trail: list[str | None] = []  # each open <li>'s own link text
        self.found: list[tuple[str, str, list[str]]] = []
        self.href: str | None = None
        self.words: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "nav":
            self.depth += 1
        elif self.depth and tag == "li":
            self.trail.append(None)
        elif self.depth and tag == "a":
            self.href, self.words = dict(attrs).get("href"), []

    def handle_endtag(self, tag):
        if tag == "nav" and self.depth:
            self.depth -= 1
        elif self.depth and tag == "li" and self.trail:
            self.trail.pop()
        elif self.depth and tag == "a" and self.href is not None:
            name = " ".join(" ".join(self.words).split())
            parents = [t for t in self.trail[:-1] if t]
            if name:
                self.found.append((self.href, name, parents))
            if self.trail and self.trail[-1] is None:
                self.trail[-1] = name
            self.href = None

    def handle_data(self, data):
        if self.href is not None:
            self.words.append(data)


def menu(page: str, page_url: str) -> list[dict]:
    """The site's menu entries, once each, in the menu's order: {"url", "name", "parents"} (the names of the entries
    it's under, outermost first)."""
    parser = _Menu()
    parser.feed(page)
    found: dict[str, dict] = {}
    for href, name, parents in parser.found:
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        url = address(href, page_url)
        if urlsplit(url).hostname != urlsplit(page_url).hostname:
            continue
        entry = found.setdefault(url, {"url": url, "name": name, "parents": parents, "trails": []})
        # Each place the menu links it ("Meeting Agendas > Planning Board" and "Meeting Minutes > Planning Board").
        entry["trails"].append([*parents, name])
    return list(found.values())


def trails_kind(entry: dict, nearest: str) -> str | None:
    """The kind an entry's place in the menu gives it (the nearest entry above naming one), or None where it's linked
    under both kinds' entries: a board's page under "Meeting Agendas" and under "Meeting Minutes" holds both."""
    kinds = {page_kind(next((n for n in reversed(trail) if DOCUMENTS.search(n)), "")) for trail in
             entry.get("trails") or [] if any(DOCUMENTS.search(n) for n in trail)}
    return None if {"agenda", "minutes"} <= kinds else page_kind(nearest)


def page_kind(name: str) -> str | None:
    """The one kind of document a page's name says it holds ("Planning Board minutes"), or None (both, or neither)."""
    kinds = [k for k, pattern in KIND.items() if pattern.search(name)]
    return kinds[0] if len(kinds) == 1 else None


# When, in a name: a month, a time, a span ("January", "6:30 PM", "Jan-Jun"). (A season or weekday is left: "Fall
# River"; what follows a body's name is cut anyway.)
MONTH = (r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
         r"jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\.?")
WHEN = re.compile(rf"\b{MONTH}(?:\s*[-–]\s*{MONTH})?(?![\w])|"
                  r"\b\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)(?!\w)|\b(?:through|thru)\b", re.I)


def board_name(name: str, cut: bool = True) -> str:
    """What's left of a page's name without the words for what it holds and when (dates, months, times), and,
    with `cut`, anything after its body's own word ("Planning Board Information" -> "Planning Board"): "Planning Board minutes" -> "Planning
    Board", "PC 2025 Meeting Minutes" -> "PC", "Selectboard meeting agendas & ZOOM links" -> "Selectboard".
    "and" between a board's words stays ("Parks and Recreation Minutes" -> "Parks and Recreation"); where it joins
    words that are dropped ("Agendas and Minutes"), it goes with them."""
    # Of a name in parts ("Board of Health - Septic Hearing", "Minutes - Select Board"), the part naming a body; of
    # one naming two ("Conservation Commission / Planning Board Joint Meeting"), none: whose it is can't be told.
    name = re.sub(r"(?i)\.(?:pdf|docx?|rtf)\b", " ", name)
    parts = re.split(r"\s+[-–:|/]\s+", name)
    bodies = [p for p in parts if BOARD.search(p)]
    if len(bodies) > 1:
        return ""
    name = bodies[0] if bodies else name
    name = WHEN.sub(" | ", dates.without_dates(name, yearless=True))
    marked = NOT_BOARD.sub(" | ", name)
    # An "and" next to a dropped word, or at either end, goes.
    marked = re.sub(r"\|\s*(?:and|&)\s*(?=\||$)|(?:^|\|)\s*(?:and|&)\s*\|", " | ", marked, flags=re.I)
    left = " ".join(marked.replace("|", " ").split()).strip(" -–&")
    left = re.sub(r"^(?:and|&)\s+|\s+(?:and|&)$", "", left, flags=re.I)
    left = EDGE.sub("", left).strip(" -–")
    # A body's name ends with its body's word, or a phrase that word leads ("Board of Health", "Commission on
    # Aging"): what's after isn't the board's ("Planning Board Information", "Select Board - Town Hall").
    last = None
    for last in BOARD.finditer(left if cut else ""):
        pass
    if last and not re.match(r"\s+(?:of|on|for)\b", left[last.end():], re.I):
        left = left[:last.end()]
    return left


def board_of(entry: dict) -> str | None:
    """A menu entry's board: its own name's (board_name()), else the nearest entry above it that names one."""
    # An entry above names its boards in a list ("Select Board, Assessors, and Board of Overseers"): the first.
    names = [entry["name"], *(p.split(",")[0] for p in reversed(entry.get("parents") or []))]
    # A name left over that doesn't name a body ("Unapproved" of "Unapproved Minutes", "Audio") isn't a board: the
    # entry above names it.
    found = [b for b in (board_name(n) for n in names) if not is_generic(b) and not DOCUMENTS.search(b)
             and (BODY.search(b) or ABBREVIATION.fullmatch(b))]
    own = board_name(entry["name"])
    if not is_generic(own) and not DOCUMENTS.search(own) and not (BODY.search(own) or ABBREVIATION.fullmatch(own)):
        # Its own name names something not a body ("Conservation Minutes", "Library Minutes" under "Planning
        # Board"): the entry above's board only where that board's name starts with it ("Trails" under "Trails
        # Committee"); else it's no board's.
        return next((b for b in found if compact(b).startswith(compact(own))), None)
    if not found:
        return None
    # An abbreviation ("PC 2026 Meeting Minutes", under "Planning Commission") is shown as the entry above names it,
    # where it's that board's initials ("ZBA Agendas" under "Planning Board" is the ZBA's).
    if ABBREVIATION.fullmatch(found[0]):
        return next((b for b in found[1:] if not ABBREVIATION.fullmatch(b) and initials_of(found[0], b, nested=True)),
                    found[0])
    # A short name the entry above spells out ("Trails Minutes Current" under "Trails Committee").
    if len(found) > 1 and compact(found[1]).startswith(compact(found[0])) and len(compact(found[1])) > len(compact(found[0])):
        return found[1]
    return found[0]


# A menu entry for the site's calendar of meetings.
CALENDAR = re.compile(r"(?:meetings?)?calendar(?:ofmeetings|ofevents)?|meetings?(?:&|and)?events?|meetings")


def meeting_items(page: str, page_url: str) -> list[dict]:
    """The meetings a page's listing of meetings shows (Barre's calendar, Bethel's year pages: each a title, its day,
    and its files), each file {"url", "label", "title"}: the meeting's title ("Board of Selectmen Regular Meeting
    (12-01-26)") with it."""
    found = []
    parts = re.split(r'(?=<h2>\s*<a class="item")', main_content(page))
    for part in parts[1:]:
        heading = re.search(r'<a class="item"[^>]*>(.*?)</a>', part, re.S)
        title = text(heading.group(1)) if heading else ""
        found += [{**f, "title": title} for f in attachments(f"<main>{part}</main>", page_url)]
    return found


def compact(name: str) -> str:
    """A name as compared: case, spaces and apostrophes aside, "&" read as "and"."""
    return re.sub(r"[\s'’]+", "", name.replace("&", " and ")).lower()


def document_pages(entries: list[dict], since: str | None = None) -> list[dict]:
    """The menu's pages of a board's agendas or minutes, each {"url", "name", "board", "kind"}: an entry naming
    agendas or minutes, or under one that does (Bridgewater's "Meeting Agendas" lists each board's page, named for
    the board alone), not a form to request an item, and not a year's archive from before since's year ("PC 2019
    Meeting Minutes"). Its board is board_of()'s; a page with none is a hub ("hub": True, board None), listed after
    the others. Its kind is the one its name says, else the nearest entry above it that says one."""
    found = []
    first = int(since[:4]) if since else None
    for entry in entries:
        name = entry["name"]
        named = [n for n in [name, *reversed(entry.get("parents") or [])] if DOCUMENTS.search(n)]
        if NOT_DOCUMENTS.search(name):
            continue
        if not named and CALENDAR.fullmatch(compact(name)):
            # The site's calendar of meetings (Barre's "Meeting Calendar"): each meeting it lists names its board.
            found.append({"url": entry["url"], "name": name, "board": None, "kind": None, "hub": True})
            continue
        if not named:
            # A board's own page: its files say what they are.
            board = board_of(entry) if BOARD.search(name) else None
            if board:
                found.append({"url": entry["url"], "name": name, "board": board, "kind": None, "board_page": True})
            continue
        years = years_of(name)
        if first and years and max(years) < first:
            continue
        board = board_of(entry)
        # A page naming no board (Charlotte's "Meeting Minutes", under "Town Government") is a hub: its folders and
        # items name their boards, and it's read after the boards' own pages.
        found.append({"url": entry["url"], "name": name, "board": board,
                      "kind": page_kind(name) if DOCUMENTS.search(name) else trails_kind(entry, named[0]),
                      **({} if board else {"hub": True})})
    # The pages named for agendas or minutes first, then boards' own pages, then hubs.
    return sorted(found, key=lambda p: (bool(p.get("hub")), bool(p.get("board_page"))))


# A menu entry or link named for a public body, whose page may hold its agendas and minutes though its name doesn't say
# so (Barre's boards' pages; Bethel's "Board of Selectmen", linked from its "Agendas & Minutes").
BOARD = re.compile(r"\b(?:boards?|committees?|commissions?|council|selectmen|selectboard|trustees|authority|"
                   r"commissioners|assessors|listers)\b", re.I)
# A name that names a body, as a board's name must ("Cemetery Commissioner", "Board of Overseers").
BODY = re.compile(rf"{BOARD.pattern}|\b(?:commissioner|overseers|selectpersons|department|dept|comm)\b", re.I)


def follows(name: str, since: str, board: str | None = None) -> bool:
    """Whether a section page's item is one of its pages of agendas or minutes, to be read: one naming them, or named
    for nothing but its years ("2026", "2025-2026"), from since's year on. "Crooker 2026 Blasting Permit" isn't."""
    years = years_of(name)
    if NOT_DOCUMENTS.search(name) or (years and max(years) < int(since[:4])):
        return False
    rest = board_name(name, cut=False)
    # Named for nothing but its years, or its years and a short name ("2026 BOS"), or its years and the page's own
    # board ("2026 Board of Selectmen Meetings", on the Board of Selectmen's page).
    # (Only its years and the words for meetings: "2026 Meeting Packets" or "2026 Warrants" isn't a page of them.)
    bare = re.sub(r"(?i)\b(?:meetings?|mtgs?|archives?|past|current|prior|recent)\b|[^A-Za-z]+", " ",
                  WHEN.sub(" ", re.sub(r"\b(?:19|20)\d\d\b", " ", name)))
    return bool(DOCUMENTS.search(name)) or bool(years and (
        not bare.strip() or re.fullmatch(r"[A-Z]{2,5}", rest) or (board and compact(rest) == compact(board))))


def main_content(page: str) -> str:
    """The page's own content: its <main>, without the menus."""
    found = re.search(r"<main\b.*?</main>", page, re.S | re.I)
    return found.group(0) if found else ""


def title(page: str) -> str:
    found = re.search(r"<h1[^>]*>(.*?)</h1>", main_content(page), re.S | re.I)
    return text(found.group(1)) if found else ""


def attachments(page: str, page_url: str) -> list[dict]:
    """The files a page lists, in its order: {"url", "label"}. A link to another site (a recording) isn't one."""
    found = []
    host = urlsplit(page_url).hostname
    for match in re.finditer(r'<div class="attachment">.*?<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', main_content(page),
                             re.S | re.I):
        url = address(match.group(1), page_url)
        # A document the reader saves: a PDF, or a Word or RTF file (an image or spreadsheet isn't one).
        if urlsplit(url).hostname != host or not FILE_PATH.search(unquote(urlsplit(url).path)):
            continue
        found.append({"url": url, "label": text(match.group(2))})
    return found


def items(page: str, page_url: str) -> list[dict]:
    """The items a section page lists (its own section's pages, index.asp?SEC=<this section>&DE=<item>), each
    {"url", "name"}: Alna's "Past meeting minutes/videos" lists "Selectboard Meeting minutes"."""
    section = re.search(r"SEC=([^&]+)", page_url)
    if not section:
        return []
    found: dict[str, dict] = {}
    for match in re.finditer(r'<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', main_content(page), re.S | re.I):
        url = address(match.group(1), page_url)
        if re.search(rf"SEC={re.escape(section.group(1))}&(?:amp;)?DE=", url, re.I):
            found.setdefault(url, {"url": url, "name": text(match.group(2))})
    return list(found.values())


# A page whose files are kept in the site's document manager: its <main> has a folder, which the page's script fills
# from the folder's listing, /admin/dm/Public/GetFolderById/?folderid=<id>&sec=<section>, a JSON of its folders and
# files (fileId, fileName, FileTitle), each file served at /uploads/dm/<fileId>/<its name, as path_name() writes it>.
DOCMAN = re.compile(r'<div class="docmanContainer" id="(\d+)" sec="([^"]*)"', re.I)


def docman_folders(page: str, page_url: str) -> list[str]:
    """The listing addresses of the document manager folders a page shows (Charlotte's "2026 PC Meeting Minutes")."""
    return [folder_url(page_url, folder, section) for folder, section in DOCMAN.findall(main_content(page))]


def folder_url(page_url: str, folder: int | str, section: str) -> str:
    parts = urlsplit(page_url)
    return f"{parts.scheme}://{parts.netloc}/admin/dm/Public/GetFolderById/?folderid={folder}&sec={section}"


def path_name(name: str) -> str:
    """A file's name as its address writes it, as the site's script does (encodeForPath() in the sites'
    /repository/designs/parts/scripts/global_resp.js, which opens /uploads/dm/<fileId>/<name>): letters, figures,
    dots and spaces kept, everything else (underscores and hyphens too) dropped, runs of spaces made one
    underscore."""
    return re.sub(r" +", "_", re.sub(r"[^A-Za-z0-9. ]", "", name))


def folder(listing: dict, listing_url: str) -> tuple[list[dict], list[dict]]:
    """A document manager folder's files ({"url", "label"}) and its folders ({"url", "name"}), from its listing."""
    parts = urlsplit(listing_url)
    base = f"{parts.scheme}://{parts.netloc}"
    section = re.search(r"[?&]sec=([^&]*)", listing_url)
    files = []
    for file in listing.get("dmfiles") or []:
        name = file.get("fileName") if isinstance(file, dict) and isinstance(file.get("fileName"), str) else ""
        if not name or file.get("fileId") is None or file.get("isPrivate") or file.get("isHidden"):
            continue
        # The address drops what isn't a letter, digit or space ("1-2-2026" is "122026"): its date is read from the
        # file's own name (file).
        files.append({"url": f"{base}/uploads/dm/{file['fileId']}/{path_name(name)}",
                      "label": file.get("FileTitle") if isinstance(file.get("FileTitle"), str) and file["FileTitle"]
                      else name, "file": name})
    folders = [{"url": folder_url(listing_url, f["folderId"], section.group(1) if section else ""),
                "name": f.get("folderName") if isinstance(f.get("folderName"), str) else ""}
               for f in listing.get("dmfolders") or []
               if f.get("folderId") is not None and not f.get("isPrivate") and not f.get("isHidden")]
    return files, folders


def links(page: str, page_url: str) -> list[dict]:
    """The site's own pages a page's content links (its <main>, not its menus), once each, {"url", "name"}: a link's
    text, else its address's last part as words (Bethel's "/2026-bos" is "2026 bos"). Files and the page itself aren't
    among them."""
    host, found = urlsplit(page_url).hostname, {}
    for match in re.finditer(r'<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', main_content(page), re.S | re.I):
        href = html.unescape(match.group(1)).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = address(href, page_url)
        parts = urlsplit(url)
        if parts.hostname != host or "/uploads/" in parts.path.lower() or FILE_PATH.search(parts.path) or \
                url.rstrip("/") == page_url.rstrip("/") or parts.path in ("", "/") and not parts.query:
            continue
        name = text(match.group(2)) or " ".join(re.split(r"[-_]+", unquote(parts.path.rstrip("/").rsplit("/", 1)[-1])))
        found.setdefault(url, {"url": url, "name": name})
    return list(found.values())


def file_name(url: str) -> str:
    """A file's name as words: '.../uploads/SB_Minutes_07-23-26.pdf' -> 'SB Minutes 07-23-26'."""
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return " ".join(re.sub(r"[_+]", " ", FILE_PATH.sub("", name)).split())


# Dates the engine's reader of dates leaves alone, as GovOffice towns name files: "Apr_01_25 Min" (a month's name,
# its day and a two-digit year), "02 03 2026 SB Meeting Transcript" (month, day and year with spaces).
# (Not a two days' meeting's days, "Nov 24-25, 2026".)
MONTH_DAY_YY = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*[ ._-]+(\d{1,2})[ ._,-]+(\d{2})\b"
                          r"(?![\s,._-]*(?:19|20)\d\d)", re.I)
SPACED_YEAR = re.compile(r"(?<![\d-])(\d{1,2}) (\d{1,2}) (20\d\d)\b")


def short_date(words: str) -> date | None:
    found = MONTH_DAY_YY.search(words)
    try:
        if found:
            month = dates.month_number(found.group(1))
            return date(2000 + int(found.group(3)), month, int(found.group(2))) if month else None
        found = SPACED_YEAR.search(words)
        # Not where a month's name is just before ("Nov 3 10 2026" isn't March 10).
        if found and re.search(rf"(?i)\b{MONTH}\s*$", words[:found.start()]):
            return None
        return date(int(found.group(3)), int(found.group(1)), int(found.group(2))) if found else None
    except ValueError:
        return None


# A file that isn't a meeting's agenda or minutes, whatever its words: a transcript, findings, photos; a form to
# request an agenda item, or its deadline ("Agenda Items due by 12/22/26").
NEVER_A_DOCUMENT = re.compile(r"\b(?:transcripts?|findings|photos?|pictures?|requests?|forms?|deadlines?|due|"
                              r"submissions?|templates?)\b", re.I)
# Others filed with them, when a file's own words name neither an agenda nor minutes: a notice, an application, a
# plan or map ("Notice and Agenda for ..." is an agenda; "Site visit notice" isn't one).
NOT_A_DOCUMENT = re.compile(r"\b(?:notices?|applications?|permits?|plans?|maps?|surveys?|reports?|letters?|"
                            r"presentations?|handouts?|rules)\b", re.I)
# Run-together dates in a file's name: "09252025" (month, day, four-digit year), "092525".
RUN_TOGETHER = re.compile(r"(?<!\d)(\d{2})(\d{2})(20\d{2}|\d{2})(?!\d)")
# "20260114": year, month and day run together, read before any other order.
YEAR_FIRST = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)")
# "January 26, 27 2026": a meeting of two days, dated by its first.
TWO_DAYS = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\s*(?:,|&|and)\s*"
                      r"\d{1,2},?\s+(20\d\d)\b|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?[\s_]+(\d{1,2})\s*[-–]\s*"
                      r"\d{1,2},?[\s_]+(20\d\d)\b", re.I)
# How far ahead of the run a file's date may be: an agenda posted for a meeting weeks ahead; minutes are never ahead.
AHEAD_DAYS = {"agenda": 90, "minutes": 0}


def run_together(words: str) -> date | None:
    for year, month, day in YEAR_FIRST.findall(words):
        try:
            return date(int(year), int(month), int(day))
        except ValueError:
            continue
    for month, day, year in RUN_TOGETHER.findall(words):
        if len(year) == 2 and day == "20":
            # "012026" is January 2026 as often as January 20, 2026: which can't be told.
            continue
        try:
            return date(int(year) if len(year) == 4 else 2000 + int(year), int(month), int(day))
        except ValueError:
            continue
    return None


def two_days(words: str) -> date | None:
    """A meeting of two days running ("January 26, 27 2026"): its first. Two days apart ("December 1 & 8") are two
    meetings', not one's."""
    found = TWO_DAYS.search(words)
    if found:
        days = [int(d) for d in re.findall(r"\d{1,2}(?=\s*(?:,|&|and|[-–]|\s+\d|$))", found.group(0))[:2]]
        if len(days) == 2 and days[1] != days[0] + 1:
            return None
    parts = ([g for g in found.groups() if g is not None] if found else [None, None, None])
    month = dates.month_number(parts[0]) if found else None
    try:
        return date(int(parts[2]), month, int(parts[1])) if month else None
    except ValueError:
        return None


def document(label: str, url: str, kind: str | None, near: date, year: int | None = None,
             initials: set[str] | frozenset[str] = frozenset(), file: str | None = None,
             board: str | None = None) -> dict | None:
    """What a file is: {"date", "kind", "special"}; None for one that can't be dated, that isn't an agenda or minutes,
    that's something else filed with them (a transcript, findings, photos; a notice or plan not called an agenda or
    minutes), or dated further ahead of `near` than its kind can be (AHEAD_DAYS). Where it can't tell, it says None:
    a document missed is better than a meeting made up.

    Its kind is the one its own words (label and file name) name; a label naming both ("Agenda ... Minutes of Dec 1
    for approval") is neither. Its page's kind (`kind`) is taken only for a file whose label is a date and nothing
    else that could say what it is ("October 22, 2026", on Alna's page of minutes; the site's boards' `initials` may
    be with it). A label with two dates, or saying the meeting was moved, isn't dated.

    Its date is the first of: a date with its year in its label (a two days' meeting's first day, a short year:
    "Apr_01_25"); a label's day without its year ("October 8") in the year its file's name gives, or else the page's
    or folder's (`year`); a date in the file's name, written out, year first ("20260114"), run together
    ("09252025"), or with a short year. A day with no year to put it in isn't guessed at, nor is a day the page's year
    gives where the same day next year is as near ahead as its kind can be (January's agenda on this year's page in
    December). `file`: the file's own name, where its address isn't (a document manager's)."""
    # A day it was posted or updated isn't its meeting's ("SB_Agenda_posted_11-24-26").
    name = re.split(r"(?i)(?<=\w)\W+(?:posted|updated|uploaded|rev|revised)\b(?=\W*\d)", file_name(file or url))[0]
    label = re.split(r"(?i)(?<=\w)\W+(?:posted|updated|uploaded)\b", " ".join(label.replace("_", " ").split()))[0]
    words = f"{label} {name}"
    in_label = [k for k, pattern in KIND.items() if pattern.search(label)]
    in_file = [k for k, pattern in KIND.items() if pattern.search(name)]
    if len(in_label) == 1 and len(in_file) == 1 and in_label != in_file:
        # "December 1, 2026 Minutes" linking SB_Agenda_12-01-26.pdf: which it is can't be told.
        return None
    kinds = in_label or in_file
    own = kinds[0] if len(kinds) == 1 else None
    chosen = own or (kind if len(kinds) < 2 and only_a_date(label, initials) and says_nothing(name, initials, board)
                     else None)
    if chosen is None or NEVER_A_DOCUMENT.search(words) or (not own and NOT_A_DOCUMENT.search(words)) \
            or MOVED.search(words) or (len({d.day for d in dates.find_dates(label, near=near)}) > 1 or re.search(
            r"\b\d{1,2}[-/.]\d{1,2}(?![-/.]?\d)\s*(?:and|&|,|-)\s*\d{1,2}[-/.]\d{1,2}[-/.]\d", label)) and not two_days(label):
        return None
    if any(re.search(r"(?i)\b(?:approved|adopted|accepted|signed|filed|received)[\s_:-]*(?:on[\s_]+)?(?:\d|"
                     rf"{MONTH})", words) for words in (label, name)):
        # "Minutes - approved December 1, 2026": the day it was approved, not its meeting's.
        return None
    if (len({d.day for d in dates.find_dates(name, near=near)}) > 1 or len(set(re.findall(
            r"\b(\d{1,2})[\s_.-]+(\d{1,2})[\s_.-]+(20\d\d|\d\d)\b", name))) > 1) and not two_days(name):
        # A file's name with two dates ("posted 12-10-26 for 12-22-26"): which is the meeting's can't be told.
        return None
    in_name = None if SCAN.search(name) else (
        two_days(name) or dates.find_date(name) or run_together(name) or short_date(name))
    found = two_days(label) or dates.find_date(label) or short_date(label)
    day = found or dates.find_date(label, near=near)
    in_name_day = in_name or dates.find_date(name, near=near)
    if day and in_name_day and (day.month, day.day) != (in_name_day.month, in_name_day.day):
        # The label and the file's name give different days: which is the meeting's can't be told.
        return None
    if found and in_name and found.year != in_name.year:
        return None
    if year and found and chosen == "agenda" and found.year < year and not (found.year == year - 1 and found.month >= 11):
        # An agenda dated an earlier year than its page's ("March 2, 2026 Agenda" on the 2027 page): as likely a year
        # slipped, or a template reused. (Minutes are posted once approved, often the next year: they're its.)
        return None
    if year and in_name and in_name.year not in (year, year + 1) and not found:
        # The file's name gives another year than its page ("SB_Agenda_01-05-26" on the 2027 page): a name reused.
        return None
    if not found:
        day = dates.find_date(label, near=near)
        in_year = in_name.year if in_name else year
        if day and in_year:
            try:
                found = day.replace(year=in_year)
                ahead = (found.replace(year=in_year + 1) - near).days
            except ValueError:
                found, ahead = None, -1
            if found and not in_name and found.month >= 11:
                # A November or December day on a year's page: last year's meeting's minutes, approved and posted on
                # this year's page, as often as this year's.
                return None
            # The same day next year as near ahead as the kind can be, or (January's and February's) already past: as
            # likely next year's meeting posted on this year's page ("January 4" on 2026's, read in 2027).
            if found and not in_name and (0 <= ahead <= max(AHEAD_DAYS[chosen], 1) or (
                    found.month <= 4 and ahead < 0)):
                return None
        else:
            found = in_name
    elif year and found.year == year - 1 and found.month <= 2 and not in_name:
        # Early in a year, last year's on this year's page ("January 5, 2026" on 2027's) is as likely a slip of the
        # year as a meeting of last year's: which can't be told.
        return None
    if not found or (found - near).days > AHEAD_DAYS[chosen]:
        return None
    named_day = re.search(r"(?i)\b(mon|tue|wed|thu|fri|sat|sun)(?:day|s|sday|nesday|rsday|urday|r|rs)?\.?(?=[\s,])",
                          label)
    if named_day and named_day.group(1).lower() != found.strftime("%a").lower()[:3]:
        # "Tuesday, December 2, 2026" (a Wednesday): which is wrong, the day or the date, can't be told.
        return None
    return {"date": found.isoformat(), "kind": chosen, "special": special(words, board),
            "cancelled": cancels(label, name, board, initials)}


def special(words: str, board: str | None = None) -> bool:
    """Whether a file's words say its meeting is a special one: "Special Meeting", "Special Select Board Meeting", "SB
    sp mtg"; not a special permit, exception, education or election."""
    if SPECIAL.search(words) or re.search(r"(?i)\bsp[\s_.]+mtg\b", words):
        return True
    if not board:
        return False
    # "BOS SM": SM after the board's initials (alone, it may be the Selectmen's Meeting).
    if any(re.search(rf"\b{re.escape(i)}[\s_]+SM\b", words) for i in initials(board)):
        return True
    named = r"[\s_]*".join(re.escape(c) for c in compact(board) if c.isalnum())
    shorts = "|".join(re.escape(i) for i in sorted(initials(board) | {full_initials(board)}))
    # "Special Select Board Meeting", "Special PC agenda": the board's name or initials between.
    return bool(re.search(rf"(?i)\b(?:special|emergency)[\s_]+(?:{named}{'|' + shorts if shorts else ''})[\s_]+"
                          r"(?:meeting|mtg|session|agenda|minutes)s?\b", words))


def new_year_slip(day: date, near: date, kind: str) -> bool:
    """Whether a file dated last January or February, read near the same day this year (four months before it to as
    far ahead as its kind can be), or this January or February, read in November or December near the same day next
    year, is as likely the other year's meeting with the wrong year written ("January 7, 2026" for 2027's, a file name
    reused). The reader takes such a file for neither, then or later."""
    if kind == "agenda" and day.year == near.year - 1 and day.month > 2:
        # An agenda, any month: "March 2, 2026 Agenda" posted in February 2027 for March 1.
        try:
            ahead = (day.replace(year=near.year) - near).days
        except ValueError:
            return False
        return -30 <= ahead <= AHEAD_DAYS[kind]
    if day.month > 2 or day.year not in (near.year - 1, near.year):
        return False
    try:
        # Last year's day as this year's, or (read in November or December) this year's as next year's.
        ahead = (day.replace(year=near.year if day.year < near.year else near.year + 1) - near).days
    except ValueError:
        return False
    if day.year == near.year and near.month < 11:
        return False
    return -120 <= ahead <= max(AHEAD_DAYS[kind], 1)


def cancels(label: str, name: str, board: str | None = None,
            initials: set[str] | frozenset[str] = frozenset()) -> bool:
    """Whether a file's label or name says its meeting was cancelled: "cancelled" and nothing else but the date, the
    board's name or initials, and the words for a meeting or its file ("Agenda - CANCELLED", "CANCELLED Dec 1
    Meeting", "Workshop Agenda (Canceled)"); not "Agenda - Public Hearing (Cancelled)", "Interviews (cancelled)",
    "Item 4 cancelled" or "not cancelled", which cancel a part of it, nor a label naming another meeting beside it
    ("Regular Meeting CANCELLED, Special Meeting at 6 PM")."""
    for words in (label, name):
        if not CANCELLED.search(words) or re.search(r"(?i)\bnot\b", words):
            continue
        parts = re.split(r"\s[-–|:]\s|[()\[\],;]|\s[-–]|[-–]\s", words)
        if sum(bool(re.search(r"(?i)\b(?:meeting|mtg|session|hearing|workshop)\b", p)) for p in parts) > 1:
            return False
        rest = without_board(CANCELLED.sub(" ", WHEN.sub(" ", dates.without_dates(words, yearless=True))), board,
                             initials)
        # A hearing's or workshop's own file ("Workshop Agenda"), not one an agenda names ("- Public Hearing").
        rest = re.sub(r"(?i)\b(?:public hearing|hearing|site visits?|workshop|executive session)\s+(?:agendas?|minutes)\b",
                      " ", rest)
        rest = re.sub(r"(?i)\b(?:agendas?|minutes|meetings?|mtg|regular|special|notice|this|the|is|has|been|was|"
                      r"all|pdf|docx?)\b|[^A-Za-z]+", " ", rest)
        if not rest.strip():
            return True
    return False


def without_board(words: str, board: str | None, known: set[str] | frozenset[str] = frozenset()) -> str:
    """Words without a board's name (its words together or apart: "Select_Board" for "Selectboard") and the site's
    boards' initials."""
    shorts = set(known) | (initials(board) if board else set())
    words = re.sub(r"\b[A-Z]{2,5}\b", lambda m: " " if m.group(0) in shorts else m.group(0), words)
    if board:
        whole = r"[\s_]*".join(re.escape(c) for c in compact(board) if c.isalnum())
        words = re.sub(rf"(?i)\b{whole}(?=\d|\b)", " ", words)
        for word in board.split():
            if len(word) > 2:
                words = re.sub(rf"(?i)\b{re.escape(word)}(?=\d|\b)", " ", words)
    return words


# The words a file's label or name may have besides its date, its board's name or initials and the town's name: what
# it is (its kind, and a meeting's), its standing (draft, approved, revised), a meeting of a kind ("Workshop Agenda"),
# its being cancelled, a time, and a file's words ("Packet", "pdf").
CLEAN_WORDS = re.compile(
    r"(?i)\b(?:agendas?|minutes?|mins?|meetings?|mtgs?|regular|special|emergency|notice|packets?|draft|approved|"
    r"unapproved|final|adopted|amended|revised|updated|corrected|signed|public hearings?|hearings?|site visits?|"
    r"workshops?|executive sessions?|cancell?ed|of|for|the|and|to|on|at|a|an|in|with|from|pdf|docx?|rtf|copy|"
    r"scan|scanned|version|rev|v|am|pm|a\.m|p\.m|noon|evening|morning|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|mon|tues?|wed|thurs?|fri|sat|sun|number|website|sp|sm|rm|filed|town|city|combined|binder|budget|mintues)\b")


def clean(words: str, board: str | None, known: set[str] | frozenset[str] = frozenset(), town: str = "") -> bool:
    """Whether a file's label or name says nothing but what a meeting's agenda or minutes would: its date and time,
    its board (its name, a word of it however written, "Lister" for the "Board of Lister's Assessors", "Comm" for a
    Commission, or its initials), the town's name, CLEAN_WORDS, and a few words naming a hearing's or site visit's
    subject ("Knotweed Site Visit"). Anything else ("Broadband Minutes", "ConCom Agenda", "Agenda - Special Meeting to
    follow", "Warrant Committee Minutes", "POSTPONED") leaves the file out: what it is, or whose, can't be told."""
    if re.search(r"(?i)\bregular\b", words) and re.search(r"(?i)\b(?:special|emergency)\b", words):
        return False  # a regular meeting and a special one named together: which this file is can't be told
    text = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", words.replace("_", " "))
    text = re.sub(r"(?i)(?<=\d)\s*(?:st|nd|rd|th)\b", " ", text)
    text = WHEN.sub(" ", text)
    # A hearing's, site visit's or workshop's subject, a few capitalised words before it: not a body's.
    text = re.sub(r"(?:\b[A-Z][a-z]+\s+){1,4}(?=(?:Public\s+)?(?:Hearings?|Site\s+Visits?|Workshops?)\b)",
                  lambda m: m.group(0) if BODY.search(m.group(0)) else " ", text)
    # (Its own board's initials only: another's, "ZBA" on the Planning Board's page, aren't its.)
    stems = {stem(w) for w in re.findall(r"[A-Za-z]+", f"{board or ''} {town or ''}") if len(w) > 2}
    stems.add(stem(compact(board or "")))
    if select_name(compact(board or "")) == "selectboard":
        stems |= {"selectboard", "selectmen", "selectperson", "selectpeople"}
    for word in re.findall(r"[A-Za-z]+", CLEAN_WORDS.sub(" ", text)):
        if len(word) < 2 or stem(word) in stems or (word.isupper() and board and initials_of(word, board, town,
                                                                                             site=known)):
            continue  # its board's word, or initials (the town's before them: "CCC"; a long name's first: "CPWR")
        if len(word) >= 4 and any(s.startswith(word.lower()) or (len(s) >= 5 and stem(word).startswith(s))
                                  for s in stems):
            continue  # a board's word cut short or made longer ("Comm", "Commissioner")
        return False
    return True


def stem(word: str) -> str:
    """A word as compared with a board's: case, a possessive and a plural aside ("Lister's", "Listers", "Lister")."""
    return re.sub(r"(?:'s|’s|s)$", "", word.lower())


def says_nothing(name: str, initials: set[str] | frozenset[str] = frozenset(), board: str | None = None) -> bool:
    """Whether a file's name says nothing of what it is but its date, its board (its name or initials), its kind, a
    meeting, or its being a scan or a copy ("October_22_2026", "Selectboard_07172025", "Minutes05222025", "SB 10-22-26
    Meeting"): not "Warrant 12-1-26", "Public Hearing 07-07-26" or "Memo"."""
    rest = WHEN.sub(" ", dates.without_dates(name, yearless=True))
    rest = re.sub(r"(?i)(?:agendas?|minutes?|mins?)(?=\d|\b)", " ", rest)
    rest = without_board(rest, board, initials)
    rest = re.sub(r"(?i)\b(?:regular|special|meeting|mtg|final|approved|revised|amended|draft|copy|scan|scanned|img|"
                  r"image|doc|document|file|pdf|docx?|rtf)\b|[^A-Za-z]+", " ", rest)
    # (A letter or two, "v2" or "A", says nothing.)
    return all(len(w) <= 2 for w in rest.split())


# A scan's or copier's file name ("Scan_20261210", "Doc_12102026"): its date is the day it was scanned.
SCAN = re.compile(r"(?i)^(?:scan|scanned|img|image|doc|document)(?=\b|\d)")


def only_a_date(label: str, initials: set[str] | frozenset[str] = frozenset()) -> bool:
    """Whether a label is a date and nothing else that could say what the file is: a meeting's day, and perhaps the
    words for a meeting, its board's initials, or the file's type ("October 22, 2026", "SB 10-22-26 Meeting.pdf")."""
    rest = dates.without_dates(label, yearless=True)
    rest = re.sub(r"(?i)\b(?:regular|special|meeting|mtg|pdf|docx?|rtf)\b", " ", rest)
    # A site's boards' initials, as written ("SB 10-22-26"), not any word in capitals ("STAFF MEMO 11.18.26").
    rest = re.sub(r"\b[A-Z]{2,5}\b", lambda m: " " if m.group(0) in initials else m.group(0), rest)
    rest = re.sub(r"[^A-Za-z]+", " ", rest)
    return not rest.strip() and bool(dates.find_date(label, near=date(2000, 1, 1)) or short_date(label) or
                                     RUN_TOGETHER.search(label) or YEAR_FIRST.search(label))


# A file's standing among others of its kind for a meeting: approved or final above revised, above one that says
# nothing, above a draft.
STANDING = ((re.compile(r"\b(?:approved|final|adopted)\b", re.I), 3),
            (re.compile(r"\b(?:amended|revised|updated|corrected)\b", re.I), 2),
            (re.compile(r"\bdraft\b", re.I), 0))


def standing(label: str, url: str) -> int:
    words = f"{label} {file_name(url)}"
    return next((rank for pattern, rank in STANDING if pattern.search(words)), 1)


def initials(board: str) -> set[str]:
    """A board's initials as files write them: 'Select Board' -> {'SB'}, 'Board of Health' -> {'BH', 'BOH'}; a name of one
    word joined of two ('Selectboard') -> {'SB'}."""
    words = [w for w in re.findall(r"[A-Za-z]+", board) if w.lower() not in ("of", "the", "and")]
    found = {"".join(w[0] for w in words).upper()}
    # "Board of Selectmen" is BOS as often as BS.
    with_of = [w for w in re.findall(r"[A-Za-z]+", board) if w.lower() not in ("the", "and")]
    if len(with_of) > len(words):
        found.add("".join(w[0] for w in with_of).upper())
    if len(words) == 1:
        joined = re.fullmatch(r"(?i)(\w+?)(board|men|committee|council)", words[0])
        if joined:
            found.add((joined.group(1)[0] + joined.group(2)[0]).upper())
    return {i for i in found if len(i) >= 2}


def names_board(words: str, board: str) -> bool:
    """Whether a file's words name a board: its name as whole words, the start of a long name's first word
    or its initials as a word in capitals."""
    spelled = r"\s*".join(re.escape(w) for w in board.split())
    if re.search(rf"(?i)\b{spelled}\b", words):
        return True
    # Initials as a word of their own ("SB_agenda" too), not a time's "PM".
    words = re.sub(r"\d{1,2}(?::\d{2})?\s*[AP]\.?M\.?", " ", words.replace("_", " "))
    return bool(initials(board) & set(re.findall(r"\b[A-Z]{2,5}\b", words)))


def names_another(words: str, board: str, boards: list[str], label: str = "", town: str = "",
                  site: set[str] | frozenset[str] = frozenset()) -> bool:
    """Whether a file's words name another body than its page's board, and not its page's board too: another of the
    site's boards, by its name, its initials ("PB" on the Select Board's page) or a word only its name has
    ("Planning Agenda", "Conservation Minutes"); or, in its label, initials none of the site's boards have ("ZBA
    Agenda"). "DRB PC CCC Joint Meeting" on the Planning Commission's page names it, and is its."""
    if names_board(words, board):
        return False
    others = [o for o in boards if not one_name(o, board)]
    if any(names_board(words, other) for other in others):
        return True
    own = set(re.findall(r"[a-z]+", board.lower()))
    for other in others:
        distinct = {w for w in re.findall(r"[a-z]+", other.lower())
                    if len(w) >= 5 and w not in own and w not in GENERIC_WORDS and not BODY.fullmatch(w)}
        if any(re.search(rf"(?i)\b{w}\b", words) for w in distinct):
            return True
    known = {i for b in boards for i in initials(b)}
    # (Its own board's initials with the town's before them, "CCC" for the Charlotte Conservation Commission, or the
    # first of a long name's, "CPWR" for the Charlotte Park and Wildlife Refuge Oversight Committee, are its.)
    return any(c not in known and c not in DOCUMENT_CAPS and not re.fullmatch(MONTH, c, re.I)
               and not initials_of(c, board, town, site=site)
               for c in re.findall(r"\b[A-Z]{2,5}\b", label.replace("_", " ")))


def initials_of(short: str, board: str, town: str = "", nested: bool = False,
                site: set[str] | frozenset[str] = frozenset()) -> bool:
    """Whether a name written short is a board's initials: as initials() has them, the first of a long name's
    ("CPWR"), or with the town's initial before them ("CCC" for Charlotte's Conservation Commission; with `nested`, a
    menu entry under the board's, any letter: the menu says whose it is), the latter only where the site's menu
    writes it so (`site`) where the board's are two letters: not "RPC" for Rutland's Planning Commission, "ZBA" for a
    Board of Appeals; "CECAC" for Charlotte's ECAC)."""
    found = initials(board) | {full_initials(board)}
    lead = town[:1].upper()
    return any(short == i or (len(short) >= 3 and i.startswith(short) and i == full_initials(board))
               or (lead and short == lead + i and (len(i) >= 3 or short in site))
               or (nested and len(short) == len(i) + 1 and short.endswith(i))
               for i in found if i)


def full_initials(board: str) -> str:
    """A board's initials however long ("CPWROC"): a label's "CPWR" is its first ones."""
    return "".join(w[0] for w in re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)?", board)
                   if w.lower() not in ("of", "the", "and")).upper()


# Capitals a label has that aren't a body's initials.
DOCUMENT_CAPS = {"PDF", "DOC", "AM", "PM", "DRAFT", "FINAL", "REV", "MTG", "REG", "SPEC", "ZOOM", "TBD", "NEW", "ADA",
                 "FY", "NOTE", "AND", "FOR", "THE", "OF", "ON", "TO", "AT", "IN", "A", "I", "II", "III", "IV", "PART",
                 "MINS", "AGND", "DATE", "TIME", "ONLY", "COPY", "SCAN", "RE", "VS", "LLC", "INC", "MEET", "WITH"}


def one_name(one: str, other: str) -> bool:
    """Whether two names are one board's: the same but for case, spaces and apostrophes, or but for what one_board
    allows ("Selectmen", "Board of Selectmen"; "Commission", "Commissioner"), the Select Board's names one ("Board of
    Selectmen", "Selectboard"). Not "Regional Planning Commission" for "Planning Commission"."""
    a, b = select_name(compact(one)), select_name(compact(other))
    short, long = sorted((a, b), key=len)
    return a == b or (short in long and long.replace(short, "", 1) in ("er", "ers", "s", "boardof"))


def select_name(name: str) -> str:
    """The Select Board's names as one: Select Board, Selectboard, Board of Selectmen, Selectpersons."""
    return "selectboard" if re.fullmatch(r"(?:boardof)?select(?:board|men|persons?|people)", name) else name


def page_url(settings: dict) -> str:
    """The page linked as who posts these meetings: the site."""
    return settings["site_url"]


def check(config: dict) -> None:
    """A town's [govoffice_meetings] table, checked when its config is loaded."""
    settings = config.get("govoffice_meetings")
    if settings is None:
        return
    where = f"[govoffice_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("site_url", "source_name", "since") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the site's homepage, who posts the meetings, and the "
                         "first meeting date to collect.")
    if not re.match(r"https?://", str(settings["site_url"])):
        raise SystemExit(f'{where}: site_url must be a web address, like "https://alna.maine.gov".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    pages = settings.get("pages", {})
    if not isinstance(pages, dict) or not all(isinstance(k, str) and re.match(r"https?://", k) and isinstance(v, str)
                                              and v for k, v in pages.items()):
        raise SystemExit(f'{where}: pages maps a page\'s address to its board, like '
                         '"https://alna.maine.gov/index.asp?SEC=..." = "Planning Board".')
    skip = settings.get("skip_pages", [])
    if not isinstance(skip, list) or not all(isinstance(u, str) for u in skip):
        raise SystemExit(f"{where}: skip_pages is a list of pages' addresses the menu links that aren't a board's.")
    for key in ("max_documents_per_run", "max_pages_per_run"):
        if key in settings and not (isinstance(settings[key], int) and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
