"""Meetings from a city's Granicus IQM2 meeting portal (<city>.iqm2.com/Citizens).

A city on IQM2 (Providence's City Clerk: providenceri.iqm2.com) lists every board's meetings on one calendar,
Calendar.aspx, which takes a range of dates (?From=10/1/2026&To=12/31/2026&View=List) and answers with a row
for each meeting in it, of every board. A row links its meeting's page (Detail_Meeting.aspx?ID=16138, the
meeting's id on the portal), and its title attribute gives the rest, one line each:

    TUESDAY, OCTOBER 6, 2026  4:45 PM
    Board:  Historic District Commission
    Type:   Special Meeting
    Status: Scheduled
            444 Westminster St., 1st Fl., Conf. Room
            Joseph A. Doorley, Jr. Municipal Building, Providence, RI  02903

Its links, beside it, are its agenda ("Agenda", FileOpen.aspx?Type=14&ID=13173), its agenda packet, its minutes
("Minutes", Type=15) and its minutes packet, each a link with no address where there's none yet, and its video,
a window opening SplitView.aspx?Mode=Video&MeetingID=16149 where there's one. The packets aren't saved: an
agenda with every attachment, often hundreds of pages. The agenda's packet is linked (packet_url), for the document
archive to keep (pipeline/packets.py); the minutes' packet isn't. A file is served as itself, a PDF.

A row's Type is either what kind of meeting it is ("Regular Meeting", "Special Meeting", "Public Hearing") or,
for a board that files its committees' meetings under its own name, the committee ("Finance Committee" of the
Providence School Board): a Type that names a kind of body (a committee, subcommittee, commission, board, task
force or council) is the board's committee, named after it ("Providence School Board Finance Committee").

The list says what it shows ("Displaying 106 meetings from 10/1/2026 to 12/31/2026 for All Meeting Groups"): a
page that doesn't, or shows another range, other groups or another number of rows, isn't read as the list
(listing_problem()), since its missing meetings would read as withdrawn.

This module has the parts that need no network or storage; the run is pipeline/fetch_iqm2_meetings.py.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime
from urllib.parse import urljoin

SOURCE = "iqm2"
HOST = re.compile(r"[a-z0-9-]+\.iqm2\.com")

# A meeting's row on the calendar, up to the next row or the end of the list.
ROW = re.compile(r'<div class="Row MeetingRow[^"]*"[^>]*>(.*?)(?=<div class="Row MeetingRow|</form>|\Z)', re.S)
# The link to the meeting's page, with the title that describes it. The portal doesn't escape quotes
# in a title (a location such as Committee "B" (City Hall 3rd Floor)), so the title ends at the quote
# that closes the tag or comes before the tag's next attribute.
DETAIL = re.compile(r'<a href="([^"]*Detail_Meeting\.aspx\?ID=(\d+))"[^>]*?\btitle="(.*?)"(?=\s*/?>|\s+[\w-]+=)',
                    re.S | re.I)
# A document's link: its address (empty where there's no document yet) and its label.
FILE_LINK = re.compile(r"<a href='([^']*)'[^>]*>([^<]+)</a>", re.I)
VIDEO = re.compile(r"SplitView\.aspx\?Mode=Video&(?:amp;)?MeetingID=(\d+)", re.I)
WHEN = re.compile(r"^[A-Z]+,\s+([A-Z]+ \d{1,2}, \d{4})\s+(\d{1,2}:\d{2}\s*[AP]M)?", re.I)
FIELD = re.compile(r"^(Board|Type|Status):\s*(.*)$", re.I)
# The list's own summary of what it shows, there with or without meetings in its range: "Displaying 106 meetings
# from 10/1/2026 to 12/31/2026 for All Meeting Groups".
SUMMARY = re.compile(r'id="ContentPlaceholder1_lblFilterSummary"[^>]*>\s*Displaying\s+(\d+)\s+meetings?\s+from\s+'
                     r'(\d{1,2})/(\d{1,2})/(\d{4})\s+to\s+(\d{1,2})/(\d{1,2})/(\d{4})([^<]*)<', re.I)
# The documents a row links, by their labels: the agenda and the minutes, and the agenda's packet (only linked:
# pipeline/packets.py). Not the minutes' packet: the minutes with the agenda's papers again.
DOCUMENTS = {"agenda": "agenda_url", "minutes": "minutes_url", "agenda packet": "packet_url"}
# A Type, without a last word "Meeting", that names a committee, commission or task force is the board's committee
# ("Finance Committee", "Public Safety Committee Meeting", "Special Committee on Education"); so is one that ends in
# a council, board or authority ("Advisory Board"). Not one that, without a first word naming a kind of meeting,
# is only a kind of body ("Regular Council Meeting", "Special Committee Meeting", "Board Meeting"), or the end of the
# board's own name ("Council Meeting" of the City Council): those are the board's own meetings.
COMMITTEE_WORD = re.compile(r"\b(?:committee|sub-?committee|commission|task force)\b", re.I)
BODY_END = re.compile(r"\b(?:council|board|authority)$", re.I)
MEETING_START = re.compile(r"^(?:(?:regular|special|emergency|annual|adjourned|continued|organizational|joint)\s+)+",
                           re.I)
# A Type's last words naming the kind of meeting ("Meeting", "Special Meeting"), left out of a committee's name.
MEETING_END = re.compile(r"(?:\s+(?:regular|special|emergency|annual|joint))*\s+meeting$", re.I)
# A Type's first words naming the meeting of a body ("Special Meeting of the City Council", "Regular Meeting -
# Ordinance Committee"), left out so the body's name is what's left.
MEETING_OF = re.compile(r"^(?:(?:regular|special|emergency|annual|adjourned|continued|organizational)\s+)*"
                        r"meeting\s*(?:of(?:\s+the)?\b|-|:)\s*", re.I)
# The words for an occasion of a committee's meeting, left out of its name: not "Joint", "Annual" (bodies of
# their own, or part of their names).
OCCASION_START = re.compile(r"^(?:(?:regular|special|emergency)\s+)+", re.I)
# A committee's own name, after a first word naming the kind of meeting ("Committee on Education" of "Special
# Committee on Education"): the whole Type is its name.
NAMED_COMMITTEE = re.compile(r"(?:committee|sub-?committee|commission|task force)\b", re.I)
BARE_BODY = re.compile(r"(?:committee|sub-?committee|commission|task force|council|board|authority)", re.I)
# The links a row may have besides its agenda and minutes, which aren't read: not reported as unknown.
KNOWN_LINKS = {"minutes packet", "video", "audio/video", "audio"}
# A row's Status, other than scheduled, as the site's statuses.
STATUSES = (("cancel", "cancelled"), ("postpon", "postponed"), ("reschedul", "rescheduled"))


def calendar_url(host: str, start: date, end: date) -> str:
    """The calendar's list of every board's meetings from start to end, both included."""
    return (f"https://{host}/Citizens/Calendar.aspx?From={start.month}/{start.day}/{start.year}"
            f"&To={end.month}/{end.day}/{end.year}&View=List")


def meeting_url(host: str, meeting_id: int | str) -> str:
    return f"https://{host}/Citizens/Detail_Meeting.aspx?ID={meeting_id}"


def video_url(host: str, meeting_id: int | str) -> str:
    return f"https://{host}/Citizens/SplitView.aspx?Mode=Video&MeetingID={meeting_id}"


def page_url(settings: dict) -> str:
    """The page this site links as where the meetings are listed: the table's page_url."""
    return settings["page_url"]


def _lines(title: str) -> list[str]:
    return [" ".join(line.split()) for line in re.split(r"[\r\n]+", html.unescape(title)) if line.strip()]


def parse_row(row: str, host: str) -> dict | None:
    """A meeting's row: {"id", "date", "start_time", "board", "type", "status", "location", "agenda_url",
    "minutes_url", "packet_url", "video_url"}, or None for one that can't be read (no meeting page, date or board)."""
    detail = DETAIL.search(row)
    if not detail:
        return None
    lines = _lines(detail.group(3))
    when = WHEN.match(lines[0]) if lines else None
    if not when:
        return None
    try:
        day = datetime.strptime(when.group(1).title(), "%B %d, %Y").date()
    except ValueError:
        return None
    start = None
    clock = re.match(r"(\d{1,2}):(\d{2})\s*([AP])M", when.group(2) or "", re.I)
    if clock and 1 <= int(clock.group(1)) <= 12:
        start = f"{int(clock.group(1)) % 12 + (12 if clock.group(3).upper() == 'P' else 0):02d}:{clock.group(2)}"
    fields, place = {}, []
    for line in lines[1:]:
        found = FIELD.match(line)
        if found:
            fields[found.group(1).lower()] = found.group(2).strip()
        elif fields:
            place.append(line)
    if not fields.get("board"):
        return None
    base = f"https://{host}/Citizens/"
    links, others = {}, []
    for href, label in FILE_LINK.findall(row):
        name = " ".join(html.unescape(label).split())
        key = DOCUMENTS.get(name.lower())
        if key and href.strip() and key not in links:
            links[key] = urljoin(base, html.unescape(href.strip()))
        elif not key and href.strip() and name.lower() not in KNOWN_LINKS:
            # A document this reader doesn't read (a label of a portal's own): reported, not saved.
            others.append(name)
    video = VIDEO.search(row)
    return {"id": detail.group(2), "date": day.isoformat(),
            # A row listed at midnight has no time: a deadline, or a meeting whose time isn't set.
            "start_time": None if start == "00:00" else start,
            "board": fields["board"], "type": fields.get("type", ""),
            "status": next((s for word, s in STATUSES if fields.get("status", "").lower().startswith(word)), "scheduled"),
            "location": ", ".join(place), "agenda_url": links.get("agenda_url"),
            "minutes_url": links.get("minutes_url"), "packet_url": links.get("packet_url"), "video_url": video_url(host, video.group(1)) if video else None,
            "other_links": others}


def parse_calendar(page: str, host: str) -> list[dict]:
    """Every meeting the calendar's list gives, as parse_row() reads them, in the page's order."""
    return [found for row in ROW.findall(page) if (found := parse_row(row, host))]


def summary(page: str) -> tuple[int, date, date, str] | None:
    """The list's summary of itself: how many meetings it shows, from and to what day, and for which groups."""
    found = SUMMARY.search(page)
    if not found:
        return None
    n, m1, d1, y1, m2, d2, y2, rest = found.groups()
    try:
        groups = re.sub(r"^for\s+", "", " ".join(rest.split()), flags=re.I)
        return int(n), date(int(y1), int(m1), int(d1)), date(int(y2), int(m2), int(d2)), groups
    except ValueError:
        return None


def row_count(page: str) -> int:
    """How many meeting rows a page has, read or not."""
    return len(ROW.findall(page))


def unread_rows(page: str, host: str) -> list[dict]:
    """The rows on a page that parse_row() can't read: each with the portal's id of its meeting ("" where the row
    gives none), its day where it can be read (else None), and its place on the page (1 for the first row)."""
    found = []
    for position, row in enumerate(ROW.findall(page), 1):
        if parse_row(row, host) is None:
            detail = re.search(r"Detail_Meeting\.aspx\?ID=(\d+)", row)
            when = re.search(r"[A-Z]+,\s+([A-Z]+ \d{1,2}, \d{4})", html.unescape(row), re.I)
            try:
                day = datetime.strptime(when.group(1).title(), "%B %d, %Y").date().isoformat() if when else None
            except ValueError:
                day = None
            found.append({"id": detail.group(1) if detail else "", "date": day, "position": position})
    return found


def unread_name(row: dict, host: str) -> str:
    """How an error names a row that can't be read: its meeting's page, else its day, else its place on the page."""
    if row["id"]:
        return meeting_url(host, row["id"])
    return f"a row of {row['date']} with no meeting page" if row["date"] else f"row {row['position']} with no date"


def listing_problem(page: str, start: date, end: date, rows: int) -> str | None:
    """Why a page isn't the whole list of every board's meetings from start to end, or None where it is: a page
    without the list's summary (a maintenance or error page, the month view), one for another range or only some
    groups (the portal fell back to its own), or one with fewer or more rows than it says it shows (a list cut
    short). Each would read as meetings withdrawn. `rows` is the page's number of rows, read or not (row_count())."""
    found = summary(page)
    if found is None:
        return "not the portal's calendar list"
    count, first, last, groups = found
    if (first, last) != (start, end):
        return f"the list is for {first} to {last}, not the range asked for"
    if groups and not re.search(r"\ball\b", groups, re.I):
        return f"the list is only {groups!r}"
    if count != rows:
        return f"the list says {count} meetings and shows {rows}"
    return None


def committee(row: dict) -> str | None:
    """The committee of its board a row's Type names, without a last word "Meeting" ("Finance Committee"), or None
    where the Type is the kind of meeting ("Regular Meeting", "Regular Council Meeting", "Public Hearing")."""
    kind = MEETING_OF.sub("", MEETING_END.sub("", " ".join(row["type"].split())))
    rest = MEETING_START.sub("", kind)
    if not rest or BARE_BODY.fullmatch(rest) or f" {row['board']}".lower().endswith(f" {rest}".lower()):
        return None
    if not (COMMITTEE_WORD.search(kind) or BODY_END.search(kind)):
        return None
    # "Special Finance Committee Meeting" is a special meeting of the Finance Committee (special() says so);
    # "Special Committee on Education" is that committee's name, and a joint committee is one of its own.
    name = OCCASION_START.sub("", kind)
    return kind if NAMED_COMMITTEE.match(name) else name


def portal_name(row: dict) -> str:
    """The body a row is of, as the portal names it: its board, or the board's committee its Type names
    ("Providence School Board" and "Finance Committee": "Providence School Board Finance Committee")."""
    kind = committee(row)
    return f"{row['board']} {kind}" if kind else row["board"]


def board_for(row: dict, bodies: dict, exclude: list) -> str | None:
    """A row's board on the site: the portal's name of its body (portal_name()) as `bodies` maps it, a committee
    of a mapped board named after the board's site name ("School Board Finance Committee"), else the portal's
    name; None for a board in `exclude` (by the portal's board name or the body's)."""
    name = portal_name(row)
    if row["board"] in exclude or name in exclude:
        return None
    if name in bodies:
        return bodies[name]
    if name != row["board"] and row["board"] in bodies:
        return f"{bodies[row['board']]} {committee(row)}"
    return name


def special(row: dict) -> bool:
    return bool(re.search(r"\bspecial\b", row["type"], re.I))


# ---- The town's config ------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [iqm2_meetings] table, checked when its config is loaded."""
    settings = config.get("iqm2_meetings")
    if settings is None:
        return
    where = f"[iqm2_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("host", "page_url", "source_name", "since") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the city's IQM2 portal, the page this site links for "
                         "its meetings, who posts them, and the first meeting date to collect.")
    if not HOST.fullmatch(str(settings["host"])):
        raise SystemExit(f'{where}: host must be an IQM2 portal\'s name, like "providenceri.iqm2.com".')
    if not re.match(r"https?://", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be a web address, like '
                         '"https://providenceri.iqm2.com/Citizens/Default.aspx".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v and str(k).strip() for k, v in bodies.items()):
        raise SystemExit(f'{where}: bodies must map the portal\'s names of its bodies to board names, like '
                         '"Special Committee on Ways and Means" = "City Council Special Committee on Ways and Means".')
    exclude = settings.get("exclude", [])
    if not isinstance(exclude, list) or not all(isinstance(v, str) and v for v in exclude):
        raise SystemExit(f"{where}: exclude must be a list of the portal's names of bodies to leave out.")
    for key in ("max_documents_per_run", "days_ahead", "recheck_days", "max_days_per_request", "max_run_minutes",
                "max_history_requests"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    if "minutes" in settings and not isinstance(settings["minutes"], bool):
        raise SystemExit(f"{where}: minutes must be true or false.")
    delay = settings.get("request_delay", 1)
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay <= 0:
        raise SystemExit(f"{where}: request_delay must be a number of seconds above 0.")
