"""Every board's agendas and minutes from a town's repository on a Laserfiche public portal.

Laserfiche is a document management system. A town's repository on its public portal
(portal.laserfiche.com/Portal/, or a WebLink portal on the town's own server) holds what the clerk
files there, each entry with an id, a name and the date it was filed. Rockport, Massachusetts files
every board's agendas and minutes in repository r-013b6fdc, and links its folders from its Agendas &
Minutes page. Its folders can't be browsed without signing in, but the portal's search
(SearchService.aspx/GetSearchListing, a POST of a JSON body) answers anyone. Each [laserfiche_meetings]
`names` is a pattern the entries' names are searched with ({LF:Name="Meeting Minutes*"}): the answer
lists each matching entry's id, name and extension, its page count and size, its "Date created"
(CreationDate, "11/24/2026 7:12:46 PM", when it was filed, not when the meeting was) and its "Date
modified" (LastModified: an entry renamed, or its file replaced), the most recently modified first.
Rockport's entries have no template or fields, so the meeting is read from the name, as the clerk
wrote it:

  "Meeting Minutes Select Board 10-6-2026 (PDF)"            the Select Board's minutes of 2026-10-06
  "Select Board Agenda 12-1-26 6pm (PDF)"                     its agenda for 2026-12-01 at 6 PM
  "Select Board Agenda 11-12-26 9am (PDF) CANCELED"           a cancelled meeting's agenda
  "Board of Library Trustees Agenda 11-30-26 6pm REVISED"     a revised agenda: the newest filed is linked
  "Planning-Board-Agenda-9-17-2026-630pm (PDF)"               a name with dashes for its spaces

A name is a meeting's minutes when it says "minutes", and its agenda when it says "agenda" (or
"posting"); its date is the first in it; its time ("6pm", "630pm", "1030am", "4:30 pm", "630p") the
one after; its board, the longest of [laserfiche_meetings.bodies] it names, else `body`. A name with no
date, kind or board is reported, not guessed at. A meeting is one board's on one day; where it has
more than one agenda (a revised one), or more than one file of minutes, the newest filed is linked.
Two agendas of a board's day that give different times, neither saying it's revised (amended,
updated, corrected), are two meetings. Minutes of an executive session ("Meeting Minutes Select Board
10-6-2026 Executive Session") are linked with the day's meeting, not taken for its minutes.

Each entry is linked at its viewer (DocView.aspx?id=<entry>&repo=<repository>), which a reader's
browser opens without signing in. Its file is at ElectronicFile.aspx?docid=<entry>&repo=<repository>.
The portal at portal.laserfiche.com answers a request for a file with a browser check (Cloudflare's,
HTTP 403 with cf-mitigated: challenge), though its search answers: Publick never works around one
(pipeline/http.py), so there the agendas and minutes are linked, not saved (download = false, or the
reader finds out and stops asking for a while: pipeline/fetch_laserfiche_meetings.py).

Where the portal won't give a file (download = false), its viewer still shows each page as a reader's browser does:
with viewer_text, the page count (DocumentService.aspx/GetBasicDocumentInfo, a POST of a JSON body) and each page's
text (GetTextHtmlForPage), as the portal's viewer asks for them, answered without a browser check, are read and saved
as a PDF of the text (pipeline/fetch_laserfiche_meetings.py). An entry that's an electronic file only, with no pages
of the portal's own ("pageCount": 0, which the viewer opens with the file's download), or whose pages have no text, is
linked only. A browser check met there too is never worked around.

A town can post the same files on its own website as well: Rockport's Agendas page links each agenda's
PDF in its CivicPlus Document Center ("Planning Board Agenda 12-3-2026 630pm (PDF)", the entry's name),
served as any page of the site is. [laserfiche_meetings] copies_from names such pages: a link on one,
on the page's own site, is an entry's copy when its label is the entry's name (letters and figures,
any case), or else the only link there of the same kind, day and board. A copy is saved where the
portal's file isn't (copies). Rockport posts its minutes only in the repository, so only its agendas
have copies. Rockport's
portal gives a page of up to 100 entries a request, and sorts by either date. The portal's
robots.txt redirects to its error page ("You must specify a repository"): it has no rules.

This module has the parts that need no network or storage; the run is
pipeline/fetch_laserfiche_meetings.py.
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlsplit

from pipeline import dates
from pipeline.linkpage import links_in
from pipeline.meeting_names import find_board, parse_name, words

SOURCE = "laserfiche"
SEARCH = "SearchService.aspx/GetSearchListing"
# What the portal's viewer asks for: an entry's pages, and a page's text (viewer_text).
DOCUMENT_INFO = "DocumentService.aspx/GetBasicDocumentInfo"
PAGE_TEXT = "DocumentService.aspx/GetTextHtmlForPage"
# The most pages of one entry read from the viewer; one with more is linked only. Agendas and minutes run to tens of
# pages; a request a page, so a longer one is a packet's worth of requests to the portal for one document.
VIEWER_MAX_PAGES = 100
# The most of the viewer's requests a run makes (each entry's pages, a request each, and its page count where the
# listing doesn't give it), by default: at the portal's pace (a request every two seconds or so, shared by every town
# on it) about ten minutes, well within a town's job. What's left waits for the next runs. [laserfiche_meetings]
# viewer_requests_per_run sets another.
VIEWER_REQUESTS_PER_RUN = 300
# Said on a page of the saved text the viewer gives no text for (an image: a map, a signed page), so the PDF keeps
# the entry's pages and its summary knows one isn't read.
NO_TEXT = "[This page has no text in the portal's viewer: an image, such as a map or a signed page.]"
# How many entries a search asks for at a time, as the portal's own pages do.
PAGE_SIZE = 100
# The names searched for, by default: every entry whose name says it's minutes or an agenda.
NAMES = ("*Minutes*", "*Agenda*")
# Words that say an agenda replaces one filed before for the same meeting.
REVISED = re.compile(r"\b(?:revised|amended|updated|corrected)\b", re.I)
EXECUTIVE = re.compile(r"\bexecutive\s+session\b", re.I)
# A link to a repository on a Laserfiche portal (Browse.aspx?id=...&repo=r-013b6fdc, Welcome.aspx?repo=...),
# its address up to the portal's folder, and the repository's name.
LINK = re.compile(r"""(https://[\w.-]+/(?:Portal|WebLink)/)(?:Browse|Welcome|DocView|Search)\.aspx\?[^"'<>\s]*?\brepo=([\w-]+)""",
                  re.I)

MINUTES = re.compile(r"\bminutes?\b", re.I)
AGENDA = re.compile(r"\b(?:agenda|posting)\b", re.I)
# A meeting's start time in a name: "6pm", "630pm", "1030am", "530 pm", "4:30pm", "7 PM", "10:00 AM", "630p".
TIME = re.compile(r"(?<![\d:])(\d{1,2})(?::?(\d{2}))?\s*([ap])(?:\.?\s?m\b\.?|(?=[\s)(]|$))", re.I)
# Words of a name that aren't the board's: its kind, the file's type, a revision.
NOT_THE_BOARD = re.compile(r"\((?:pdf|docx?)\)|\b(?:meeting\s+minutes|minutes?|agenda|posting|amended|revised|"
                           r"updated|corrected|new|draft|approved|pdf)\b", re.I)
CREATED = "%m/%d/%Y %I:%M:%S %p"
DASHED = re.compile(r"(?<=[A-Za-z])-(?=[A-Za-z])")
SPACED_DATE = re.compile(r"(?<![\d-])(\d{1,2}) (\d{1,2})[ -](\d{4})(?![\d-])")
# The same with a two-digit year ("School Committee Posting 3 4 26 7pm (PDF)", "Posting 7pm 1 7 26 (PDF)"),
# only where a name's date is: right after its kind ("Posting", "Agenda", "Minutes") or its time, and before
# no other figure but its time (short_date). Anywhere else three short figures are as often a ward's, a
# lot's, an item's or a room's numbers ("Ward 3 11 5 26", "Agenda Map 12 Lot 4 5 26 7pm").
SPACED_SHORT_DATE = re.compile(r"(?<![\d-])(\d{1,2}) (\d{1,2}) (\d{2})(?![\d-])")
# What a name's date comes right after: its kind, or its time ("Posting 7pm 1 7 26").
KIND_BEFORE = re.compile(r"\b(?:agenda|posting|minutes?)\s+$", re.I)
TIME_BEFORE = re.compile(r"(?<![\d:])\d{1,4}(?::\d{2})?\s?[ap]\.?m\b\.?\s+$", re.I)


# ---- The search ---------------------------------------------------------------------------

def search_url(settings: dict) -> str:
    return f"{settings['portal_url'].rstrip('/')}/{SEARCH}"


def query(name: str) -> str:
    """The search for entries by name: {LF:Name="Meeting Minutes*"}."""
    return f'{{LF:Name="{name}"}}'


def search_body(settings: dict, name: str, start: int, size: int = PAGE_SIZE) -> dict:
    """A page of a search's entries, the most recently modified first."""
    return {"repoName": settings["repository"], "searchSyn": query(name), "searchUuid": "",
            "sortColumn": "LastModified", "startIdx": start, "endIdx": start + size, "getNewListing": True,
            "sortOrder": 2, "displayInGridView": False}


def entries(answer: dict) -> tuple[list[dict], int, int]:
    """A page of a search's documents, each its id, name, extension, when it was filed and when last modified
    (ISO, as the portal gives them, in the town's time; "" where it gives none); how many results the page
    has, documents or not; and how many entries the search found. A folder or a shortcut isn't a document,
    and is left out."""
    data = answer.get("data") or {}
    if data.get("failed"):
        raise ValueError(data.get("errMsg") or "the search failed")
    columns = [c.get("name") for c in data.get("columns") or []]
    results = data.get("results") or []

    def column(row: list, name: str) -> str:
        at = columns.index(name) if name in columns else -1
        return str(row[at]) if 0 <= at < len(row) else ""

    found = []
    for item in results:
        if not item.get("isEdoc") or not item.get("entryId"):
            continue
        row = item.get("data") or []
        pages = column(row, "PageCount")
        found.append({"id": str(item["entryId"]), "name": " ".join(str(item.get("name") or "").split()),
                      "extension": str(item.get("extension") or "").lower(),
                      # Its pages of the portal's own, where the listing gives them (0: an electronic file only).
                      **({"pages": int(pages)} if pages.isdigit() else {}),
                      "created": created_at(column(row, "CreationDate")), "modified": created_at(column(row, "LastModified"))})
    return found, len(results), int(data.get("hitCount") or 0)


def created_at(value: str) -> str:
    """The portal's "11/24/2026 7:12:46 PM" -> "2026-11-24T19:12:46"; "" if it isn't one."""
    try:
        return datetime.strptime(value.strip(), CREATED).isoformat()
    except (AttributeError, ValueError):
        return ""


def viewer_url(settings: dict, entry_id: str) -> str:
    """Where a reader opens an entry: the portal's viewer, which needs no sign-in."""
    return f"{settings['portal_url'].rstrip('/')}/DocView.aspx?{urlencode({'id': entry_id, 'repo': settings['repository']})}"


def service_url(settings: dict, path: str) -> str:
    return f"{settings['portal_url'].rstrip('/')}/{path}"


def document_info_body(settings: dict, entry_id: str) -> dict:
    return {"repoName": settings["repository"], "entryId": int(entry_id)}


def page_text_body(settings: dict, entry_id: str, page: int) -> dict:
    return {"repoName": settings["repository"], "documentId": int(entry_id), "pageNum": page, "showAnn": False,
            "searchUuid": ""}


def page_count(answer: dict) -> int:
    """An entry's pages of the portal's own, as its viewer's GetBasicDocumentInfo gives them (0 for an electronic file
    only). ValueError for an answer that isn't one."""
    data = answer.get("data") if isinstance(answer, dict) else None
    count = data.get("pageCount") if isinstance(data, dict) else None
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError("the viewer's answer gives no page count")
    return count


def page_text(answer: dict) -> str:
    """A page's text, as its viewer's GetTextHtmlForPage gives it ("" for a page with none), its lines kept. ValueError
    for an answer that isn't one."""
    data = answer.get("data") if isinstance(answer, dict) else None
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str):
        raise ValueError("the viewer's answer gives no page text")
    # Its text as the portal gives it, lines apart; a line break or a block's end in markup, if any, is one too.
    text = re.sub(r"<br\s*/?>|</(?:p|div|li|tr|h\d)>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()


def file_url(settings: dict, entry_id: str) -> str:
    """An entry's file, as the portal gives it for download."""
    return (f"{settings['portal_url'].rstrip('/')}/ElectronicFile.aspx?"
            f"{urlencode({'docid': entry_id, 'repo': settings['repository']})}")


def file_url_of(viewer: str) -> str | None:
    """An entry's file from its viewer's address (DocView.aspx?id=<entry>&repo=<repository>, on a portal or a
    WebLink server), which is how a meeting links it; None for any other address."""
    parts = urlsplit(viewer)
    if not parts.path.lower().endswith("/docview.aspx"):
        return None
    query = parse_qs(parts.query)
    entry, repository = query.get("id", [""])[0], query.get("repo", [""])[0]
    if not entry.isdigit() or not repository:
        return None
    portal = f"{parts.scheme}://{parts.netloc}{parts.path[:-len('DocView.aspx')]}"
    found = file_url({"portal_url": portal, "repository": repository}, entry)
    # A WebLink server's database, where the link names one.
    dbid = query.get("dbid", [""])[0]
    return f"{found}&{urlencode({'dbid': dbid})}" if dbid else found


def page_url(settings: dict) -> str:
    """The town's page that links its repository (page_url), linked as where it posts its agendas and minutes: the
    portal's own pages ask a visitor to sign in."""
    return settings["page_url"]


def links_on(page: str) -> list[tuple[str, str]]:
    """The Laserfiche portals and repositories a page links: (portal address, repository), each once."""
    return list(dict.fromkeys((m.group(1), m.group(2)) for m in LINK.finditer(page)))


# ---- Copies on the town's website ---------------------------------------------------------

def normal(name: str) -> str:
    """A name's letters and figures, in lower case, for matching an entry to a link's label."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain(name).lower()).split())


def meeting_key(name: str) -> tuple | None:
    """What a name says of its document, whatever the board's name maps to: its kind, day and board's words."""
    kind, day = kind_of(plain(name)), dates.find_date(plain(name))
    return (kind, day.isoformat(), normal(board_words(name))) if kind and day else None


def copies(page: str, page_url: str) -> dict:
    """The agendas and minutes a page of the town's own website links (copies_from), on its own site: each link's
    address by its label's normal() name, and by its meeting_key, a list of them."""
    host = urlsplit(page_url).hostname
    found = {"names": {}, "meetings": {}}
    for link in links_in(page, page_url):
        if urlsplit(link["url"]).hostname != host or not (key := meeting_key(link["text"])):
            continue
        found["names"].setdefault(normal(link["text"]), link["url"])
        found["meetings"].setdefault(key, [])
        if link["url"] not in found["meetings"][key]:
            found["meetings"][key].append(link["url"])
    return found


def copy_of(name: str, found: dict) -> str | None:
    """The address of an entry's copy: the link labelled with its name, or else the only link of its kind, day and
    board; None if there's none, or several."""
    exact = found["names"].get(normal(name))
    if exact:
        return exact
    same = found["meetings"].get(meeting_key(name)) or []
    return same[0] if len(same) == 1 else None


# ---- An entry's name ----------------------------------------------------------------------

def plain(name: str) -> str:
    """A name with dashes for its spaces read with spaces ("Zoning-Board-of-Appeals-Agenda--9-30-2026-6pm" ->
    "Zoning Board of Appeals Agenda 9-30-2026 6pm"), a date with spaces for its dashes read with dashes ("11 18-2026"
    -> "11-18-2026", "3 4 26 7pm" -> "3-4-26 7pm"), a ratio sign read as a colon ("4∶30pm"), and its spaces made single."""
    name = name.replace("∶", ":").replace("_", " ")
    if len(DASHED.findall(name)) >= 2:
        # Words joined by dashes, as a file's name on a web page is ("Planning-Board-Agenda-9-17-2026-630pm"),
        # not a name with a dash or two of its own ("Government & By-Law Committee").
        name = re.sub(r"(?<=[A-Za-z])-+|-+(?=[A-Za-z])", " ", name)
        # A year, or a date's last figures, joined to the time after it: "9-17-2026-630pm", "10-7-26-630pm".
        name = re.sub(r"(?<=\d{4})-+(?=\d)|(?<=\d)-(?=\d{1,4}\s?[ap]\.?m?\b)|-{2,}", " ", name)
    # A date written with spaces for its dashes ("School Committee Posting 11 18-2026", "Agenda 9 24 2026 4pm",
    # "School Committee Posting 3 4 26 7pm").
    name = SPACED_DATE.sub(r"\1-\2-\3", name)
    name = SPACED_SHORT_DATE.sub(lambda found: short_date(found, name), name)
    return " ".join(name.split())


def short_date(found: re.Match, name: str) -> str:
    """A month, day and two-digit year with spaces (SPACED_SHORT_DATE) written with dashes where it's the name's
    date: right after the name's kind or its time, and followed by no figure but its time. Else as it was."""
    before, after = name[:found.start()], name[found.end():]
    if not (KIND_BEFORE.search(before) or TIME_BEFORE.search(before)):
        return found.group(0)
    if re.match(r"\s*\d", after) and not TIME.match(after.lstrip()):
        return found.group(0)
    return "-".join(found.groups())


def kind_of(name: str) -> str | None:
    """"minutes" for a name that says so, "agenda" for one that says agenda (or posting), else None."""
    return "minutes" if MINUTES.search(name) else "agenda" if AGENDA.search(name) else None


def start_time(text: str) -> str | None:
    """The first time in a text, as "18:30": "630pm", "1030am", "4:30 pm", "7 PM"."""
    found = TIME.search(text)
    if not found:
        return None
    hour, minute = int(found.group(1)), int(found.group(2) or 0)
    if not (1 <= hour <= 12 and minute < 60):
        return None
    return f"{hour % 12 + (12 if found.group(3).lower() == 'p' else 0):02d}:{minute:02d}"


def board_words(name: str) -> str:
    """What a name says beyond its date, time, kind and status: the board, as the clerk wrote it
    ("Meeting Minutes Rockport Affordable Housing Trust 10-14-2026 (PDF)" -> "Rockport Affordable Housing
    Trust"), for [laserfiche_meetings.bodies]."""
    rest = TIME.sub(" ", dates.without_dates(plain(name)))
    rest = parse_name(NOT_THE_BOARD.sub(" ", rest))["title"]
    return " ".join(re.sub(r"\s+[-–:,]+(?=\s|$)|^[-–:,\s]+", " ", rest).split())


def excluded(name: str, settings: dict) -> bool:
    """Whether exclude_pattern leaves a name out."""
    exclude = settings.get("exclude_pattern")
    return bool(exclude and re.search(exclude, name, re.I))


def parse_entry(entry: dict, settings: dict) -> dict | None:
    """An entry's meeting, from its name: its kind ("agenda" or "minutes"), date, board, start time, whether it's
    a special meeting, a revised agenda, or an executive session's, and, for an agenda, the meeting's status.
    None for a name without a date, kind or board (or one exclude_pattern leaves out)."""
    name = plain(entry["name"])
    if excluded(name, settings):
        return None
    kind, day = kind_of(name), dates.find_dates(name)
    if not kind or not day:
        return None
    rest = name[day[0].end:]
    body = find_board(board_words(name), [], settings.get("bodies", {})) or settings.get("body")
    if not body:
        return None
    found = parse_name(dates.without_dates(name), [body], {})
    # The time after the date, or else before it ("School Committee Posting 7pm 01 22 2025").
    time = start_time(rest) or start_time(name[:day[0].start])
    return {"kind": kind, "date": day[0].day.isoformat(), "body": body, "start_time": time,
            "status": found["status"] if kind == "agenda" else None,
            "special": "special" in words(board_words(name)).split(),
            "revised": bool(REVISED.search(name)), "executive": bool(EXECUTIVE.search(name))}


# ---- The town's config --------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [laserfiche_meetings] table, checked when its config is loaded."""
    settings = config.get("laserfiche_meetings")
    if settings is None:
        return
    where = f"[laserfiche_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("portal_url", "repository", "page_url", "source_name", "since") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the portal's address, the town's repository on it, the "
                         "town's page that links it, who files there, and the first meeting date to collect.")
    if not re.match(r"https://[\w.-]+/", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be the town\'s page that links the repository, like '
                         '"https://www.rockportma.gov/129/Agendas".')
    url = str(settings["portal_url"])
    if not re.fullmatch(r"https://[\w.-]+/(?:Portal|WebLink)/?", url, re.I) or not urlsplit(url).hostname:
        raise SystemExit(f'{where}: portal_url must be the portal\'s address, like "https://portal.laserfiche.com/Portal/".')
    if not re.fullmatch(r"[\w-]+", str(settings["repository"])):
        raise SystemExit(f'{where}: repository must be the repository\'s name, as its links give it (repo=), like "r-013b6fdc".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    names = settings.get("names", list(NAMES))
    if not (isinstance(names, list) and names and all(isinstance(n, str) and n.strip() and '"' not in n for n in names)):
        raise SystemExit(f'{where}: names must be a list of patterns the entries\' names are searched with, like '
                         '["Meeting Minutes*", "*Agenda*"], with no quotation marks.')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v for v in bodies.values()):
        raise SystemExit(f'{where}: bodies must map names, or words in them, to board names, like '
                         '"Library Board of Trustees" = "Board of Library Trustees".')
    if not bodies and not settings.get("body"):
        raise SystemExit(f"{where} needs bodies, body, or both: the board each entry is of.")
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None
    for key in ("max_documents_per_run", "max_pages_per_run", "viewer_requests_per_run"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    if not isinstance(settings.get("download", True), bool):
        raise SystemExit(f"{where}: download must be true or false.")
    if not isinstance(settings.get("viewer_text", False), bool):
        raise SystemExit(f"{where}: viewer_text must be true or false.")
    if settings.get("viewer_text") and settings.get("download", True):
        raise SystemExit(f"{where}: viewer_text is for a portal that won't give a file (download = false).")
    pages = settings.get("copies_from", [])
    if not (isinstance(pages, list) and all(isinstance(u, str) and re.match(r"https://[\w.-]+/", u) for u in pages)):
        raise SystemExit(f'{where}: copies_from must be a list of the town\'s pages that link copies of its agendas or '
                         'minutes, like ["https://www.rockportma.gov/129/Agendas"].')
