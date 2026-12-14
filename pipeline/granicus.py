"""Meetings from a city's Granicus video site's listing pages (<city>.granicus.com/ViewPublisher.php).

A city on Granicus's meeting video service publishes a page for each "view" it keeps, often one per board
(Stamford's Board of Representatives is view 14, its Board of Education view 3). The page lists the view's
archived recordings ("clips"), newest first, each a table row with its name, its date, and links to its agenda
(AgendaViewer.php), its minutes (MinutesViewer.php) and its video (MediaPlayer.php), each by its clip_id; and,
where the city schedules them there, its upcoming events, each linking its agenda by its event_id. A page
holds every clip the view ever had: Stamford's Board of Representatives' runs to 3 MB.

Sites lay the page out from one of several templates, but each row names its cells by their column
(headers="Name", headers="Date ..."): the name is the Name cell's text, without the words only a screen
reader is given ("Event, "); the date is the Date cell's, written out ("Dec  7, 2026", "December 11, 2025 -
6:00 PM"). An upcoming event's time is its listing's; a clip's is when its recording started, not kept.

A meeting can be recorded in more than one clip ("Part 1", "Part 2"; "Pre-Executive Session" and
"Post-Executive Session"): the clips of one board's meeting of a day, by the same name without the sitting,
are one meeting. Its agenda is the first clip's that links one, its minutes the first that links them.

AgendaViewer and MinutesViewer answer with a redirect, to the PDF on the city's own site, to a file Granicus
keeps (DocumentViewer.php), or to Google Docs' viewer of either (pipeline/wrapped_links.py reads the address
back; the viewer is never asked for it). A city that writes its agendas in Granicus's agenda software has them
published as web pages, each an .html file in Granicus's attachments store
(granicus_production_attachments.s3.amazonaws.com/bristolct/<key>.html, Bristol's): html_document(). Its PDFs
are there too. That host, a bucket's name with underscores before S3's, is one no certificate check passes for (a
wildcard, *.s3.amazonaws.com, matches no name with an underscore), so a file there is asked for by its path on S3's
own host: asked_as(). A viewer link whose document isn't there leads to Granicus's empty template
(panes/EmptyTemplate.php?template_id=, "No Template provided."): empty_template().

This module has the parts that need no network or storage; the run is pipeline/fetch_granicus_meetings.py.
"""

from __future__ import annotations

import html
import re
from urllib.parse import urljoin, urlsplit

from pipeline import dates
from pipeline.civicplus import REVISED_LEAD, REVISED_TAIL, without_status
from pipeline.meeting_names import find_board, parse_name
from pipeline.wrapped_links import GOOGLE_VIEWER, unwrap

SOURCE = "granicus"
HOST = re.compile(r"[a-z0-9-]+\.granicus\.com")
# Where Granicus publishes the agendas and minutes written in its agenda software, as web pages.
ATTACHMENTS = "granicus_production_attachments.s3.amazonaws.com"
# A file in an S3 bucket addressed by the bucket's own host: the bucket, and S3's host ("s3.amazonaws.com",
# "s3.us-east-1.amazonaws.com", "s3-external-1.amazonaws.com").
# Only S3's own endpoints, which serve a bucket's files by path too (not its website or accelerate endpoints).
S3_BUCKET_HOST = re.compile(r"(?P<bucket>[^.]+)\.(?P<s3>s3(?:-external-1|[.-][a-z]{2}(?:-gov)?-[a-z]+-\d)?"
                            r"\.amazonaws\.com)", re.I)

ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
# A cell, by the column its headers attribute names first ("Date BOR-Regular-Board-Meeting" is the Date column's).
CELL = re.compile(r"<td\b([^>]*)>(.*?)</td>", re.S | re.I)
HEADERS = re.compile(r'\bheaders="\s*([A-Za-z]+)', re.I)
# The words a screen reader is given before a cell's text ("Event, ", "Date, ").
HIDDEN = re.compile(r'<span[^>]*class="visuallyHidden"[^>]*>.*?</span>', re.S | re.I)
# A hidden sort key some templates put before the date ("<span style="display:none;">1796630400</span>").
SORT_KEY = re.compile(r'<span[^>]*display:\s*none[^>]*>.*?</span>', re.S | re.I)
# A row's links to its agenda, minutes and video: written as they are, or inside Google Docs' viewer, encoded or not.
LINK = re.compile(r"""(?:href=|window\.open\()\s*["']([^"']*(?:/|%2F)(AgendaViewer|MinutesViewer|MediaPlayer)\.php(?:\?|%3F)"""
                  r"""[^"']*)["']""", re.I)
CLIP = re.compile(r"\bclip_id=(\d+)")
EVENT = re.compile(r"\bevent_id=(\d+)")
TIME = re.compile(r"\b(\d{1,2}):(\d{2})\s*([AP])\.?M\b\.?", re.I)

# A sitting of a meeting recorded in several clips, as a name gives it after the meeting's own: "- Part 2",
# "(Part 1)", "Pt. 2", "pt.2", "Session 2", "- (Pre-Executive Session)", "Post-Executive Session".
SITTING = re.compile(r"[\s\-–:(]*\b(?:(?:part|pt\.?|session|night)\s*\d+|(?:pre|post)[\s-]*executive\s+session)\b\)?",
                     re.I)
# Dates run together in figures ("12102026 BOF Regular Monthly Meeting"), which without_dates() leaves, and times.
FIGURES = re.compile(r"\b\d{6,8}\b")


def text(fragment: str) -> str:
    fragment = SORT_KEY.sub(" ", HIDDEN.sub(" ", fragment))
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def view_url(host: str, view_id: int) -> str:
    return f"https://{host}/ViewPublisher.php?view_id={view_id}"


def page_url(settings: dict) -> str:
    """The page this site links as where the meetings are listed: the table's page_url."""
    return settings["page_url"]


def time_of(value: str) -> str | None:
    found = TIME.search(value)
    if not found:
        return None
    hour, minute, half = int(found.group(1)), found.group(2), found.group(3).upper()
    if not 1 <= hour <= 12:
        return None
    return f"{hour % 12 + (12 if half == 'P' else 0):02d}:{minute}"


def parse_row(row: str, page: str) -> dict | None:
    """A row of the listing: {"kind": "clip" or "event", "id", "name", "date", "start_time", "agenda_url",
    "minutes_url", "video_url"}, or None for a row that isn't one (a header, "no upcoming events")."""
    cells = {}
    for attributes, content in CELL.findall(row):
        column = HEADERS.search(attributes)
        if column:
            cells.setdefault(column.group(1).lower(), content)
    if "name" not in cells or "date" not in cells:
        return None
    links = {}
    for url, kind in LINK.findall(row):
        # Read back from Google Docs' viewer, where the page writes it inside one (pipeline/wrapped_links.py).
        links.setdefault(kind.lower(), unwrap(urljoin(page, html.unescape(url))))
    ids = " ".join(links.values())
    clip, event = CLIP.search(ids), EVENT.search(ids)
    if not (clip or event):
        return None
    name, when = text(cells["name"]), text(cells["date"])
    day = dates.find_date(when)
    if not name or day is None:
        return None
    kind = "clip" if clip else "event"
    return {"kind": kind, "id": (clip or event).group(1), "name": name, "date": day.isoformat(),
            # A clip's time is when its recording started; an event's, when it's scheduled.
            "start_time": time_of(when) if kind == "event" else None,
            "agenda_url": links.get("agendaviewer"), "minutes_url": links.get("minutesviewer"),
            "video_url": links.get("mediaplayer")}


def parse_listing(page: str, url: str) -> list[dict]:
    """Every clip and upcoming event a view's page lists, as parse_row() reads them, in the page's order."""
    return [found for row in ROW.findall(page) if (found := parse_row(row, url))]


def base_name(name: str) -> str:
    """A clip's name without its sitting, its dates, its status ("CANCELLED -") or a revision: what's the same of
    every clip of one meeting. '12102026 BOF Regular Monthly Meeting - Pre-Executive Session' -> 'BOF Regular
    Monthly Meeting'. A time is left out too: an event can name one its clip doesn't, or move; two sessions of a
    day that differ by their times are told apart by the reader (fetch_granicus_meetings.split_sessions())."""
    name = REVISED_TAIL.sub("", REVISED_LEAD.sub("", without_status(name).strip()))
    name = SITTING.sub(" ", name)
    name = FIGURES.sub(" ", dates.without_dates(name))
    name = TIME.sub(" ", name)
    name = re.sub(r"\(\s*\)", " ", name)
    return re.sub(r"\s{2,}", " ", re.sub(r"^[\s\-–:,]+|[\s\-–:,(]+$", "", name)).strip()


def board_for(name: str, view: dict, boards: list[str], aliases: dict) -> str | None:
    """A row's board: the longest of the view's `bodies` (words in its names -> a board), the town's boards and
    their aliases named in it, else the view's `body`."""
    return find_board(name, list(boards), {**aliases, **view.get("bodies", {})}) or view.get("body")


def meeting_key(board: str, row: dict) -> tuple[str, str, str]:
    """What the clips of one meeting share: its board, its day, and its name without its sitting, in lower case."""
    return board, row["date"], base_name(row["name"]).lower()


def status_of(name: str, board: str) -> tuple[str, bool]:
    """A row's status ("cancelled" where its name says so), and whether it's a special meeting: its name says
    "Special", where the board's own name doesn't ("BOF Special Meeting" of the Board of Finance)."""
    special = bool(re.search(r"\bspecial\b", name, re.I)) and not re.search(r"\bspecial\b", board, re.I)
    return parse_name(name, [board], {})["status"], special


def host_of(url: str | None) -> str:
    """A URL's host, in lower case and without a trailing dot ("docs.google.com." is docs.google.com)."""
    try:
        return (urlsplit(url or "").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def html_document(url: str | None) -> bool:
    """Whether an address is an agenda or minutes Granicus publishes as a web page: an .html file in its
    attachments store, by the bucket's host or by its path on S3's (asked_as()). Any other page a viewer link
    leads to (a city's page about the document, a sign-in or error page) isn't the document."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    host, path = host_of(url), parts.path
    if host == "s3.amazonaws.com" and path.startswith(f"/{ATTACHMENTS.split('.')[0]}/"):
        host = ATTACHMENTS
    return host == ATTACHMENTS and path.lower().endswith((".html", ".htm"))


def empty_template(url: str | None) -> bool:
    """Whether an address is the page a Granicus site shows for a viewer link with no document behind it
    (panes/EmptyTemplate.php, "No Template provided.")."""
    try:
        path = urlsplit(url or "").path
    except ValueError:
        return False
    return bool(HOST.fullmatch(host_of(url))) and path.lower().endswith("/emptytemplate.php")


def asked_as(url: str) -> str:
    """The address a document is asked for at: a file in an S3 bucket whose name isn't a host name's (an
    underscore), addressed by the bucket's host, by its path on S3's host instead ("https://s3.amazonaws.com/
    granicus_production_attachments/bristolct/<key>.html"), the same file; any other address (one with a port or
    a user too) as it is."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    found = S3_BUCKET_HOST.fullmatch(parts.netloc.rstrip("."))
    if not found or "_" not in found["bucket"]:
        return url
    return parts._replace(netloc=found["s3"].lower(), path=f"/{found['bucket']}{parts.path or '/'}").geturl()


def never_asked(url: str) -> bool:
    """Whether an address is one the reader never requests: Google Docs' viewer, whatever its path."""
    return bool(GOOGLE_VIEWER.fullmatch(host_of(url)))


# ---- The town's config ------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [granicus_meetings] table, checked when its config is loaded."""
    settings = config.get("granicus_meetings")
    if settings is None:
        return
    where = f"[granicus_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("host", "page_url", "source_name", "since", "views") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the city's Granicus site, the page this site links "
                         "for its meetings, who posts them, the first meeting date to collect, and the views to read.")
    if not HOST.fullmatch(str(settings["host"])):
        raise SystemExit(f'{where}: host must be a Granicus site\'s name, like "cityofstamford.granicus.com".')
    if not re.match(r"https?://", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be a web address, like '
                         '"https://cityofstamford.granicus.com/ViewPublisher.php?view_id=14".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    views = settings["views"]
    if not isinstance(views, list) or not all(isinstance(v, dict) for v in views):
        raise SystemExit(f"{where}: views must be a list of tables ([[granicus_meetings.views]]), each with its "
                         "view_id.")
    seen = set()
    for view in views:
        view_id = view.get("view_id")
        if not (isinstance(view_id, int) and not isinstance(view_id, bool) and view_id > 0) or view_id in seen:
            raise SystemExit(f"{where}: each view needs its own view_id, a whole number (the page's ?view_id=).")
        seen.add(view_id)
        bodies = view.get("bodies", {})
        if not isinstance(bodies, dict) or not all(isinstance(v, str) and v and str(k).strip()
                                                   for k, v in bodies.items()):
            raise SystemExit(f'{where}: view {view_id}\'s bodies must map words in its names to board names, like '
                             '"BOR Fiscal Committee" = "Board of Representatives Fiscal Committee".')
        if "body" in view and not (isinstance(view["body"], str) and view["body"]):
            raise SystemExit(f"{where}: view {view_id}'s body must be a board's name.")
        if "minutes" in view and not isinstance(view["minutes"], bool):
            raise SystemExit(f"{where}: view {view_id}'s minutes must be true or false.")
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None
    for key in ("max_documents_per_run", "days_ahead"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    delay = settings.get("request_delay", 1)
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay <= 0:
        raise SystemExit(f"{where}: request_delay must be a number of seconds above 0.")
