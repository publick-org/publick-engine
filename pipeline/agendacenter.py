"""Parsers for CivicPlus Agenda Center, where many CivicPlus cities post
agendas and minutes instead of (or as well as) on the city calendar.

Malden posts every board there. The Agenda Center's search page lists every
board's agendas for a date range, grouped by board (the Agenda Center's
categories), one row per meeting: the meeting date, when the agenda was
posted, its title, and links to the agenda and (once posted) the minutes.
There are no times or places; those are only in the agenda itself. A search
over a long range leaves out most of a busy category's rows (Salem's, over
thirteen months, listed one City Council meeting of 95), so a range is read
one calendar month at a time (search()).

Row titles are typed by each board's clerk ("Agenda for PCAC Meeting
9/16/2026", "CANCELLED: CASC 8/12/26 agenda"), so the board comes from the
category, and the title only for a committee of the category's board: one the
town lists ([meetings.agenda_center.committees]), so "Finance Committee Agenda"
under City Council is the City Council Finance Committee; or a board another
source lists that day, whose name is the category's board's and more ("City
Council Workshop Agenda, 6pm" under City Council is the City Council Workshop
that the city calendar lists that day). A row whose title names a
subcommittee, under a board whose name doesn't, is the board's subcommittee's
("Airport Commission Subcommittee"), not the board's: an Agenda Center files
a board's subcommittees under the board. Which subcommittee comes from the
city calendar's listing that links the row, where there is one
(fetch_meetings.rename()), not from the clerk's wording of the title.

An agenda keeps its number when the city posts a revised version; its posted
time changes, so each version is told apart by both.

An agenda written in the Agenda Center's builder can be nothing but its items' headings, each with the names of
the files attached to it ("1. Agenda And Packet / Documents: AGENDA.PDF PACKET.PDF": Augusta's City Council):
its PDF then holds no agenda at all, and the agenda is in the attachments, which the packet (the same address,
"?packet=true") puts after the headings in one PDF. Such an agenda is saved as its packet (cover(), packet_url(),
agenda_packet(); fetch_meetings.fetch_agenda()), by this reader: the city calendar's links to an Agenda Center agenda
aren't. So is one whose PDF is blank (blank(): Augusta's City Council's of December 10, 2026, a page with nothing on
it). The document archive (pipeline/document_archive.py) keeps such an agenda's packet too, whichever listing links it.
Any other builder agenda's packet, where its row's Download menu offers one, is linked on its meeting (packet_url),
and the document archive keeps it beside the agenda (pipeline/packets.py).
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta

from pipeline import identity, packets, pdftext
from pipeline.civicplus import town_meeting
from pipeline.http import BrowserCheck, FetchError, read_limited
from pipeline.meeting_names import PLAIN_WORDS, find_board, parse_name

ROW = re.compile(r'<tr id="row[^"]*" class="catAgendaRow">(.*?)</tr>', re.S)
CATEGORY = re.compile(r'<h2 tabindex="0" role="button"[^>]*aria-controls="category-panel-(\d+)"[^>]*>(.*?)</h2>', re.S)
# An agenda written in the Agenda Center's own builder is linked as its web page ("?html=true"), with
# the PDF and the packet in the row's Download menu; the same address without the query is the PDF.
AGENDA_LINK = re.compile(r'<a id="(\d{8})-(\d+)"[^>]*href="(/AgendaCenter/ViewFile/Agenda/_\d{8}-\d+)(?:\?html=true)?"[^>]*>(.*?)</a>',
                         re.S)
MINUTES_LINK = re.compile(r'href="(/AgendaCenter/ViewFile/Minutes/_\d{8}-\d+)(?:\?html=true)?"')
# The packet in a builder agenda's Download menu: the agenda's headings, then every file attached to its items.
PACKET_LINK = re.compile(r'href="(/AgendaCenter/ViewFile/Agenda/_\d{8}-\d+)\?packet=true"')
POSTED = re.compile(r"Posted\s+(.*?\d{4}\s+\d{1,2}:\d{2}\s*[AP]M)", re.S)
# The row's media cell: the links to its meeting's recordings (a video, a Zoom cloud recording's share).
MEDIA = re.compile(r'<td\b[^>]*\bclass="[^"]*\bmedia\b[^"]*"[^>]*>(.*?)</td>', re.S)
HREF = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)


# A builder agenda's lines (cover()): an item's number, alone or before its heading ("1.", "1. Agenda And
# Packet"), the label over each item's files, and a file's name.
ITEM_NUMBER = re.compile(r"^(\d{1,3})\.(?:\s+(.+))?$")
DOCUMENTS_LABEL = re.compile(r"^Documents:$", re.I)
FILE_NAME = re.compile(r"^.{1,200}\.(?:pdf|docx?|xlsx?|pptx?|txt|rtf|jpe?g|png|tiff?)$", re.I)
# What a heading of such an agenda is at most: an item's title, not its text.
HEADING_CHARS = 80
# Lines before the first item that name the meeting (its board, date, place) rather than an item: not headings.
HEADER_LINES = 3
# What says the agenda is in the files: a heading or a file named for it ("Agenda And Packet", "AGENDA.PDF",
# "MEETING_AGENDA.PDF").
AGENDA_IN_FILES = re.compile(r"(?<![A-Za-z])(?:agenda|packet)(?![A-Za-z])", re.I)


def cover(text: str) -> bool:
    """Whether a builder agenda's text is only its items' headings and their attached files' names, so its packet
    (packet_url()) is the agenda: Augusta's City Council's "1. Agenda And Packet / Documents: AGENDA.PDF
    PACKET.PDF". Every item has files ("Documents:"), there's a heading at most an item, each short, and a
    heading or a file says it's the agenda or the packet. Up to HEADER_LINES short lines before the first item
    (the meeting's name, date and place), in text read in the page's order, aren't headings. An agenda whose
    items are its business (Augusta's Planning Board's, each hearing described under its heading; "1. Call To
    Order", "2. Pledge of Allegiance"...), or with an item without files, isn't one."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    lines = [line for line in lines if line]
    numbered = [ITEM_NUMBER.match(line) for line in lines]
    items = sum(1 for m in numbered if m)
    labels = sum(1 for line in lines if DOCUMENTS_LABEL.match(line))
    files = [line for line in lines if FILE_NAME.match(line)]
    # A heading: a line that's none of the above, or the text after an item's number.
    headings = [(n, m.group(2) if m else line) for n, (line, m) in enumerate(zip(lines, numbered, strict=True))
                if (m and m.group(2)) or not (m or DOCUMENTS_LABEL.match(line) or FILE_NAME.match(line))]
    first_item = next((n for n, m in enumerate(numbered) if m), len(lines))
    first_file = next((n for n, line in enumerate(lines) if FILE_NAME.match(line)), len(lines))
    # Only where the text is in the page's order, each item's number before its files: read in another (pypdf's,
    # every heading and file before the numbers), the lines before the first item are the items' headings.
    header = [h for n, h in headings if n < first_item][:HEADER_LINES] if first_item < first_file else []
    headings = [h for _, h in headings]
    if all(len(h) <= HEADING_CHARS for h in header):
        headings = headings[len(header):]
    return (items > 0 and labels == items and len(files) >= labels and len(headings) <= items
            and all(len(h) <= HEADING_CHARS for h in headings)
            and any(AGENDA_IN_FILES.search(line) for line in headings + files))


def packet_url(agenda_url: str) -> str:
    """The packet of an Agenda Center agenda: its headings, then every file attached to its items, in one PDF."""
    return re.split(r"[?#]", agenda_url, maxsplit=1)[0] + "?packet=true"


# An Agenda Center agenda's address, whose packet is packet_url()'s.
AGENDA_FILE = re.compile(r"/AgendaCenter/ViewFile/Agenda/_\d{8}-\d+/?(?:[?#]|$)", re.I)


def is_agenda_file(url: str) -> bool:
    return bool(AGENDA_FILE.search(url))


def blank(pdf: pdftext.Pdf) -> bool:
    """Whether a PDF shows nothing: no text, no image, no drawing on any page (Augusta's City Council's builder agenda
    of December 10, 2026, whose items and files didn't make it into the PDF). Not a scan, which is an image. A PDF
    that can't be read isn't blank."""
    try:
        return (not pdftext.plain_text(pdf) and not pdftext.lines(pdf)
                and all(not m["image_share"] and not m["drawn"] for m in pdftext.page_marks(pdf)))
    except Exception:  # pdftext.Unreadable, or pdfplumber's errors of many types: not a blank page to replace
        return False


# A packet longer than this isn't downloaded: its agenda is kept as it is. Well past the packets seen (Augusta's
# longest, 212 pages, is 7 MB; its largest, 17 MB), so it stops a runaway answer, not a long packet.
MAX_PACKET_BYTES = 50 * 1024 * 1024


def agenda_packet(client, content: bytes, agenda_url: str, last_chance: bool = False):
    """(response, content, url) of an Agenda Center agenda's packet, where the agenda is only its items'
    headings and their files' names (cover()) or blank (blank()), and the packet has more pages; None otherwise, and
    the agenda is kept as it is (with a warning, where the packet was asked for and not kept): a packet that
    isn't a PDF (the city turned packets off, and a page answers), one longer than MAX_PACKET_BYTES or that
    pypdf can't read, one the site refuses (HTTP 4xx). A packet the site can't give now (no answer, HTTP 5xx or
    429) raises the FetchError, so the caller tries again later, until it's its last chance (last_chance): then the
    agenda is kept as it is. A browser check always raises: the reader stops."""
    pdf = pdftext.Pdf(content, name=agenda_url)
    if not (cover(pdftext.plain_text(pdf)) or blank(pdf)):
        return None
    try:
        pages = len(pdf.reader().pages)
    except Exception:  # pypdf's errors reading a PDF are of many types: then it's no cover to replace
        return None
    url = packet_url(agenda_url)

    def keep_cover(why: str) -> None:
        print(f"::warning::The agenda at {agenda_url} only lists its files, and its packet {why}: "
              "the agenda is kept as it is")

    try:
        response = client.get(url, stream=True)
        packet = read_limited(response, MAX_PACKET_BYTES)
    except BrowserCheck:
        raise
    except FetchError as e:
        if e.status and 400 <= e.status < 500 and e.status != 429:
            keep_cover(f"was refused ({e})")
            return None
        if last_chance:
            keep_cover(f"couldn't be had by its last try ({e})")
            return None
        raise
    if packet is None:
        keep_cover(f"is larger than {MAX_PACKET_BYTES // (1024 * 1024)} MB")
        return None
    if not packet.startswith(b"%PDF"):
        keep_cover("isn't a PDF")
        return None
    try:
        longer = len(pdftext.Pdf(packet, name=url).reader().pages) > pages
    except Exception as e:  # A packet pypdf can't read isn't kept
        keep_cover(f"couldn't be read ({type(e).__name__})")
        return None
    return (response, packet, url) if longer else None


def search_url(base_url: str, start: date, end: date) -> str:
    """Every board's agendas for meetings from start to end."""
    return (f"{base_url.rstrip('/')}/AgendaCenter/Search/?term=&CIDs=all&startDate={start:%m/%d/%Y}"
            f"&endDate={end:%m/%d/%Y}&dateRange=&dateSelector=")


def months(start: date, end: date) -> list[tuple[date, date]]:
    """start to end, cut at the end of each calendar month: (start, its month's last day), ..., (the first
    of end's month, end). One range, for start and end in one month; none, for end before start."""
    out = []
    while start <= end:
        following = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        out.append((start, min(end, following - timedelta(days=1))))
        start = following
    return out


def search(client, base_url: str, start: date, end: date) -> list[dict]:
    """Every row (parse_listing()) of meetings from start to end, read with one search a calendar month
    (months()): a search over a long range leaves rows out. A row that two months' searches list, by its
    agenda number, is kept once: as the search of its meeting's month lists it, else as the first does."""
    rows, at, own = [], {}, set()
    for first, last in months(start, end):
        for row in parse_listing(client.get(search_url(base_url, first, last)).text, base_url):
            number, in_month = row["number"], first.isoformat() <= row["date"] <= last.isoformat()
            if number not in at:
                at[number] = len(rows)
                rows.append(row)
            elif in_month and number not in own:
                rows[at[number]] = row
            else:
                continue
            if in_month:
                own.add(number)
    return rows


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def posted_at(row: str) -> str | None:
    """'Posted Sep 24, 2026 11:54 AM' -> '2026-09-24T11:54'."""
    found = POSTED.search(row)
    if not found:
        return None
    try:
        return datetime.strptime(text(found.group(1)), "%b %d, %Y %I:%M %p").isoformat(timespec="minutes")
    except ValueError:
        return None


def parse_listing(page: str, base_url: str) -> list[dict]:
    """Every row of an Agenda Center page, with the category it is listed under, the packet its Download menu
    offers (a builder agenda's, packet_url) and the links in its media cell (its meeting's recordings:
    pipeline/zoom.py reads a Zoom cloud recording's)."""
    base = base_url.rstrip("/")
    heads = list(CATEGORY.finditer(page))
    rows = []
    for i, head in enumerate(heads):
        section = page[head.end():heads[i + 1].start() if i + 1 < len(heads) else len(page)]
        for row in ROW.finditer(section):
            agenda = AGENDA_LINK.search(row.group(1))
            if not agenda:
                continue
            stamp, number, path, title = agenda.groups()
            try:
                day = datetime.strptime(stamp, "%m%d%Y").date()
            except ValueError:
                continue
            minutes = MINUTES_LINK.search(row.group(1))
            packet = PACKET_LINK.search(row.group(1))
            media = MEDIA.search(row.group(1))
            rows.append({
                "category": text(head.group(2)),
                "category_id": head.group(1),
                "number": number,
                "date": day.isoformat(),
                "posted_at": posted_at(row.group(1)),
                "title": text(title),
                "agenda_url": base + path,
                "minutes_url": base + minutes.group(1) if minutes else None,
                # Only the agenda's own packet: its address is the agenda's, asked for as a packet.
                "packet_url": packet_url(base + path) if packet and packet.group(1) == path else None,
                "media": [html.unescape(h) for h in HREF.findall(media.group(1))] if media else [],
            })
    return rows


# A category named last-name-first, as many cities' Agenda Centers sort them:
# "Health, Board of", "Appeals, Zoning Board of", "Aging, Council on".
INVERTED = re.compile(r"^(?P<subject>[^,]+),\s+(?P<board>.+\b(?:of|on|for))$", re.I)


def natural_name(category: str) -> str:
    """'Health, Board of' -> 'Board of Health'. Other names are kept as they are."""
    m = INVERTED.match(category.strip())
    return f"{m['board']} {m['subject']}" if m else category


# A subcommittee, however it's written ("Sub-Committee", "Sub Committee").
SUBCOMMITTEE = re.compile(r"\bsub[\s-]?committees?\b", re.I)


def board_of(row: dict, aliases: dict) -> str:
    """The category's board: a town's alias for it, or its name the right way round. A category for one of
    Town Meeting's sessions ("Special Town Meeting") is Town Meeting's (civicplus.town_meeting)."""
    name = natural_name(row["category"])
    return next((target for alias, target in aliases.items() if alias.lower() == row["category"].lower()),
                town_meeting(name) or name)


def names_more(named: str, body: str, town: str = "") -> bool:
    """Whether a board's name is another board's and more, beyond words that name no board of their own
    (meeting_names.PLAIN_WORDS: "Meeting", "Special", "Board"), compared as identity.board_key() compares
    them: "Salem City Council Committee of the Whole" and "City Council Workshop" are the City Council's
    and more; "City Council Special" isn't, nor is "Mystic Valley Regional Charter School Board" the
    Mystic Valley Regional Charter School's; "School Committee" isn't the City Council's."""
    mine, theirs = f" {identity.board_key(named, town)} ", f" {identity.board_key(body, town)} "
    if mine == theirs or theirs not in mine:
        return False
    return any(not w.isdigit() and w not in PLAIN_WORDS for w in mine.replace(theirs, " ", 1).split())


def body_for(row: dict, aliases: dict, committees: dict, known: list[str] | tuple = (), town: str = "") -> str:
    """The category's board (board_of), or a committee of it named in the row's title: one the town lists
    (committees), or a board another of the town's sources lists that day (known: the city calendar's
    listing of the same meeting, under the committee's name) whose name is the category's board's and more
    (names_more), so that the two listings have the same board. Else, where the title names a subcommittee and the board's name
    doesn't, the board's subcommittee ("Airport Commission Subcommittee"), not the board: which of its
    subcommittees is named by a calendar listing that links the row, where there is one
    (fetch_meetings.rename()). A title naming another board ("Joint Meeting of the City Council and School
    Committee"), or none ("For the purpose of counting Federal Write-In Absentee Ballots"), stays the
    category's board's."""
    body = board_of(row, aliases)
    listed = committees.get(row["category"]) or committees.get(body) or {}
    named = find_board(row["title"], [], listed)
    if named:
        return named
    subcommittee = SUBCOMMITTEE.search(row["title"]) and not SUBCOMMITTEE.search(body)
    # Only the category's board's committees, so that another board the title names ("Conservation Commission
    # Appointments") doesn't hide its committee's name; for a subcommittee's row, only subcommittees. Names
    # are compared as identity compares boards (board_key): "Sub Committee", plurals, the town's name before.
    title = f" {identity.board_key(row['title'], town)} "
    named = [(len(key), b) for b in known if names_more(b, body, town) and (not subcommittee or SUBCOMMITTEE.search(b))
             and f" {(key := identity.board_key(b, town))} " in title]
    if named:
        return max(named)[1]
    if subcommittee:
        return f"{body} Subcommittee"
    return body


def to_event(row: dict, aliases: dict | None = None, committees: dict | None = None, known: list[str] | tuple = (),
             town: str = "") -> dict:
    """A row as a meeting record for pipeline.fetch_meetings. known: the boards the town's other sources
    list on the row's day (body_for)."""
    parsed = parse_name(row["title"])
    board = board_of(row, aliases or {})
    body = body_for(row, aliases or {}, committees or {}, known, town)
    hearing = re.search(r"\bhearings?\b", row["title"], re.I) and not re.search(r"\bmeeting\b", row["title"], re.I)
    kind = "Special Meeting" if parsed["special"] else "Public Hearing" if hearing else "Meeting"
    posted = (row["posted_at"] or "").replace("-", "").replace(":", "").replace("T", "")
    return {
        "id": f"agendacenter-{row['number']}",
        "source": "agendacenter",
        "source_url": row["agenda_url"],
        "date": row["date"],
        "start_time": None,
        "end_time": None,
        "body": body,
        # The board whose subcommittee this is, where the row names no more of it than that (body_for).
        "subcommittee_of": board if body == f"{board} Subcommittee" else None,
        # Town Meeting's own name says "Meeting".
        "title": body if kind == "Meeting" and body.endswith(" Meeting") else f"{body} {kind}",
        "posted_title": row["title"],
        "status": parsed["status"],
        "special": parsed["special"],
        "documents_url": row["agenda_url"],
        "minutes_url": row["minutes_url"],
        "minutes_id": f"agendacenter-{row['number']}" if row["minutes_url"] else None,
        # A revised agenda keeps its number but gets a new posted time.
        "agenda_id": f"{row['number']}-{posted}" if posted else row["number"],
        "agenda_url": row["agenda_url"],
        # Kept by the document archive, not saved here (pipeline/packets.py); an agenda that's only a list of its
        # files is saved as this packet (agenda_packet()), and isn't kept again.
        **({packets.FIELD: row["packet_url"]} if row.get("packet_url") else {}),
    }
