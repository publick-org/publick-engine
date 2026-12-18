"""A city's meetings from its Revize website: each board's "Agendas & Minutes" page, and the site's calendar.

Revize is a hosted website platform for cities and towns. Its pages are PHP pages on the city's own
address (www.quincyma.gov), made from templates the platform keeps for the site, its "webspace"
(quincyma2024), on one of its servers (cms7.revize.com). A site's files are linked under its own
address and redirect to the platform's file servers (cms2.revize.com, cms7files1.revize.com), so a
document's request is answered by another host than the page's; the client paces each host it reaches
(pipeline/http.py PoliteClient._before_hop). A page names its webspace (RZ.webspace) and server
(RZ.protocolRelativeRevizeBaseUrl) in a script near its top, which is how the new-town helper knows a
Revize site (pipeline/new_town.py).

Two of its modules post meetings, each read by a source of its own:

The "agendas_minutes" module ([revize_meetings], pipeline/fetch_revize_meetings.py). A board's page lists
its meetings, newest first, under a heading for each year. Each meeting is a row of its own: a small
<table>, whose first cell is its date (MM/DD/YY, or MM/DD/YYYY) and a note ("Joint Meeting", "Regular
Meeting", "Cancelled"), and whose other cells are the meeting's links, one column each. Every row carries
the module's record id, as an anchor named agendas_minutes_rz<id>. The site's template draws the columns
one of three ways, and the reader takes them from each:
- cells of a table, labelled by their link ("Agenda Packet", "Revised Agenda", "Minutes", "Video",
  "More..."): Fall River's;
- one cell of <div class="col agenda-col"> columns, each link followed by when it was posted ("Agenda",
  "Amended", "Minutes", "Video"): Quincy's. "Posted on 11/24/26 at 2:40 PM" is when the file went up, never
  the meeting's time: no row gives a time;
- cells classed by what they hold (agenda_doc, packet_doc, minutes_doc, video_url, additionalContent), in a
  table classed agenda_list_table, under a collapsing heading for each year.
A link is known by its label, else its cell's class: a revised or amended agenda, an agenda (or agenda
packet), minutes, a video, or the row's detail page ("More...", agenda_detail_T<template>_R<record>.php).
A file is the agenda where its label is an agenda column's ("Agenda Packet", "Revised Agenda", "Amended"), or its
label or file name says "agenda" and it isn't an addendum, attachment or part (link_kind()); a "Revised Site
Plan" is a link. A Word .docx is saved as a PDF of its text (pipeline/wordfile.py); what isn't saved (another
copy, an agenda revised since, a packet, a .doc) and a link to a page that isn't a file are kept as the meeting's
links. A packet beside the agenda (a packet cell's file, or a label naming a packet and not the agenda) is linked
on the meeting too (packet_url: packet()), for the document archive to keep (pipeline/packets.py). The links are relative to the page's
<base href> where it has one (every Revize page does: the site's root), not to the page's own address.

The detail page ("More...") lists the row's documents again, and under "Additional Documents" the others
the clerk attached: a budget report, a later notice. Its minutes or revised agenda, if the row has none,
are the meeting's; its other files are kept as links.

The calendar ([revize_calendar_meetings], pipeline/fetch_revize_calendar_meetings.py). The calendar page
draws itself from one JSON request, calendar_data_handler.php?webspace=<webspace>&relative_revize_url=//
<server>&protocol=https: (the page's own script makes it; without relative_revize_url it answers with
nothing). It answers with every event the site's calendars have ever had, whatever else it's asked (it takes
no date range: start, end, and their like are ignored): 2 to 4 MB, Fall River's 1,900 events back to 2023
and Quincy's 3,400. Each event has:
- `id` (and `rid`, the same), `title` ("Conservation Commission @ 5:30PM", "License Board Hearing -
  Cancelled");
- `start` and, unless it's `allDay`, `end`, in the site's local time ("2026-10-15T17:30:00"). The end is
  the calendar's default length, not the meeting's: Fall River's "ends" four hours after it starts,
  "*Meeting end time is subject to change", so it isn't kept;
- `primary_calendar_name`, the calendar it's filed under ("Official Meetings", a board's own: "Planning");
- `location`, often empty, and `desc`, percent-encoded HTML: the agenda's links, relative to the site's
  root ("./City Clerk Agendas/2026/AGENDA - Licensing Board 10-07-2026.pdf"), and the place, line by line;
- `rrule`, for an event that repeats; such an event is the first of its series, and isn't read.
An event can link more than one agenda: a revised one over the first ("REVISED AGENDA", "SECOND REVISED
AGENDA"), and two copies of one, the clerk's scan and an accessible copy ("ADA AGENDA"). The most revised is
the meeting's agenda, and of its copies the one with a text layer (the accessible copy is tried first).

This module is what the two readers share: the parsers, the documents' saving, and the tables' checks.
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from pipeline import packets, wordfile
from pipeline.civicplus import is_zoom_link
from pipeline.finalsite import recording
from pipeline import http
from pipeline.http import GATE_ERROR_KIND, VENDOR_BUSY_KIND, BrowserCheck, FetchError
from pipeline.meeting_names import words
from pipeline.meeting_store import add_document, pdf_has_text, save_document

PAGES = "revize"
CALENDAR = "revize_calendar"
# The calendar's data, relative to the site's root.
CALENDAR_HANDLER = "_assets_/plugins/revizeCalendar/calendar_data_handler.php"
# What on a page says it's a Revize site: its webspace, and the server it's kept on.
WEBSPACE = re.compile(r"""RZ\.webspace\s*=\s*["']([\w-]+)["']""")
SERVER = re.compile(r"""RZ\.protocolRelativeRevizeBaseUrl\s*=\s*["']//([\w.-]+\.revize\.com)["']""")
# A site's refusals: the run stops rather than ask again.
REFUSED = (401, 403, 429)
# How many runs a file that fails is tried on, and how many failures one after another stop a run.
TRIES = 3
FAILURES_IN_A_ROW = 3
# How long a file given up for a failure that may pass (a server error, a timeout, a page where it should be) waits
# before it's tried again.
RETRY_GIVEN_UP_DAYS = 7
# How long an address that failed is remembered after a page read last listed it.
FORGET_AFTER_DAYS = 60
# How many days ahead a meeting's file without ?t= is read again each run (Saver).
RECHECK_DAYS = 7

BASE = re.compile(r"""<base\b[^>]*\bhref\s*=\s*["']([^"']+)["']""", re.I)
SCRIPT = re.compile(r"<script\b.*?</script\b[^>]*>", re.S | re.I)
TABLE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.S | re.I)
CELL = re.compile(r"<td\b([^>]*)>(.*?)</td>", re.S | re.I)
# Each row's record: the anchor the module's edit buttons are placed by.
RECORD = re.compile(r"""<a\s+name=["']agendas_minutes_rz(\d+)["']""", re.I)
# A link: Revize writes "href= " with a space on a detail page.
LINK = re.compile(r"""<a\b([^>]*?)\bhref\s*=\s*["']([^"']+)["']([^>]*)>(.*?)</a>""", re.S | re.I)
ROW_DATE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?!\d)")
DETAIL = re.compile(r"agenda_detail_T\d+_R\d+\.php", re.I)
# The classes of the classed-cell template's cells.
CELL_KINDS = {"agenda_doc": "agenda", "packet_doc": "packet", "minutes_doc": "minutes", "video_url": "video"}
# The files a link can be: anything else is a page, kept as a link.
FILE = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|rtf|txt)$", re.I)
REVISED = re.compile(r"\b(revised|revision|amended|updated|corrected)\b", re.I)
# A column's own label for the agenda ("Agenda", "Agenda Packet", "Revised Agenda", "Amended"): a link labelled so is
# the agenda wherever it is. Any other file is an agenda only if its label or file name says "agenda", and isn't one
# of the papers that go with it (an addendum, an attachment, a part of a packet).
COLUMN_LABEL = re.compile(r"(?:(?:revised|amended|updated|corrected)\s+)?agenda(?:\s+packet)?|agenda\s+packet|amended|revised",
                          re.I)
# A paper that goes with an agenda, not the agenda itself: an agenda only where the meeting has no plain agenda
# (secondary(): "Agenda with Backup", "Supplemental Agenda", "Agenda Packet (Part 1 of 2)", of which the first part).
SECONDARY = re.compile(r"\b(?:addend(?:um|a)|supplement(?:al)?|backup|part\s*\(?\d+)", re.I)
# Not an agenda at all, whatever it names: an attachment, an exhibit, an item of one ("Agenda Item 5 - Site Plan").
NOT_AGENDA = re.compile(r"\b(?:attachments?|exhibits?|agenda\s+item)\b", re.I)
# Minutes that aren't the meeting's own record: an executive session's, read in its place only when they're all there is.
EXECUTIVE = re.compile(r"(?<![a-z])executive[\s_\-]*sessions?(?![a-z])", re.I)
# "SECOND REVISED AGENDA": how many times it was revised.
ORDINALS = {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
# An accessible copy of an agenda ("ADA AGENDA"): only the order its copies are tried in. Which is kept is the text
# layer's to decide (Saver.save), so a town that names its copies otherwise loses nothing but a download.
ACCESSIBLE = re.compile(r"(?<![A-Za-z])ADA(?![A-Za-z])")
# The last line of a place as a US address ends it: a town and its state, with or without a ZIP code ("Fall River,
# MA 02722", "Quincy MA 02169").
# The states' and DC's postal abbreviations: a line's last word is one where it ends as an address does.
STATES = frozenset("""AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY
    NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY""".split())
TOWN_LINE = re.compile(r"\w(?P<comma>,)?\s+(?P<state>[A-Z]{2})\.?(?P<zip>\s+\d{5}(?:-\d{4})?)?\.?$")
# A line of a description that's a sentence, not a line of an address: words ending in a full stop, or a link's.
SENTENCE = re.compile(r"(?:\S+\s+){3,}\S*[.!?]\W*$|https?://")
# A time after an event's name: "Licensing Board @6:00p.m.", "Board of Library Trustees at 1:00 p.m.",
# "Traffic Board - 4 PM".
TIME_TAIL = re.compile(r"\s*(?:@.*|(?:\bat\b|[-–—,])?\s*\d{1,2}(?::\d{2})?\s*[ap]\.?\s?m\b\.?.*"
                       r"|(?:\bat\b|[-–—,])?\s*\d{1,2}:\d{2}\b.*)$", re.I)
# A meetings platform's vendor-gate key for Revize's file servers (cms*.revize.com), which every Revize site's files
# redirect to: taken before a run's first download (http.vendor_gate()), so a network can limit how many towns
# download from them at once, while each town's own pages are known by their own host.
FILES_GATE = "revize-files"


def site_of(page: str) -> dict | None:
    """A Revize site's webspace and server, from any of its pages; None for a page of another platform."""
    webspace, server = WEBSPACE.search(page), SERVER.search(page)
    if not webspace:
        return None
    return {"webspace": webspace.group(1), "server": server.group(1) if server else None}


def stop_if_refused(error: FetchError) -> None:
    """Raise a refusal, a browser check, or a vendor's turn not given again, to stop the run: never read around one."""
    if refused(error) or error.kind in (VENDOR_BUSY_KIND, GATE_ERROR_KIND):
        raise error


def refused(error: FetchError) -> bool:
    return isinstance(error, BrowserCheck) or error.status in REFUSED


def transient(error: FetchError) -> bool:
    """Whether a failure says the site is down (no answer, a timeout, a server error, or a page where a file should
    be: a maintenance or sign-in page answered 200), rather than that one address is wrong (a 404, a file of a kind
    that isn't read): only these, one after another, stop a run."""
    if isinstance(error, wordfile.Unreadable):
        return False
    return (error.kind in ("timeout", "connection") or (error.status or 0) >= 500
            or (error.status is None and error.kind is None))


def town_line(line: str) -> bool:
    """Whether a line ends as a US address does: a town, then a state's abbreviation after a comma or before a ZIP
    code ("Fall River, MA 02722", "Quincy MA 02169", "Fall River, MA"), not a time ("6:00 PM")."""
    found = TOWN_LINE.search(line)
    if not found or found["state"] not in STATES:
        return False
    # "OR", "IN" and "ME" are words too ("City Hall, OR"): a ZIP code says they're a state.
    return bool(found["zip"] or (found["comma"] and found["state"] not in ("OR", "IN", "ME")))


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def base_of(page: str, page_url: str) -> str:
    """What a page's links are relative to: its <base href>, else its own address."""
    found = BASE.search(page)
    return urljoin(page_url, html.unescape(found.group(1)).strip()) if found else page_url


def site_root(site_url: str) -> str:
    return site_url.rstrip("/") + "/"


def file_name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def is_file(url: str) -> bool:
    return bool(FILE.search(urlsplit(url).path))


def links(fragment: str, base: str) -> list[dict]:
    """A fragment's links, each with its label and its tag's class: not an anchor, a mail address, a phone
    number, or a script's."""
    found = []
    for before, href, after, label in LINK.findall(fragment):
        href = html.unescape(href).strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        classes = re.search(r"""class=["']([^"']*)["']""", before + after)
        found.append({"url": urljoin(base, href), "text": text(label), "class": classes.group(1) if classes else ""})
    return found


def revision(label: str) -> int:
    """How many times an agenda was revised, by its label or file name: 0 for the first. "SECOND REVISED AGENDA"
    and "Revised Agenda 2" are 2; a file name's underscores part its words ("Planning_Revised_PBA")."""
    # A date isn't a revision's number ("Revised Agenda 3-10-26", "Revised_Agenda_3_10_26", "Revised Agenda 3 10 26").
    label = label.replace("_", " ")
    # The same mark between a date's parts, so a revision's number isn't taken into one ("Revised Agenda 2 3-10-26").
    label = re.sub(r"(?<!\d)\d{1,4}([-/. ])\d{1,2}\1\d{1,4}(?!\d)", " ", label)
    label = re.sub(r"-+", " ", label)
    found = REVISED.search(label)
    if not found:
        return 0
    words = label.lower().split()
    ordinal = next((ORDINALS[w] for w in words if w in ORDINALS), None)
    if ordinal:
        return ordinal
    # A number after the word ("Revised Agenda 2", "Amended #3"), not a date's ("Revised Agenda 10-14-26").
    number = re.match(r"\s+(?:agenda\s+)?#?(\d)(?![\d./-])", label[found.end():], re.I)
    return int(number.group(1)) if number else 1


def link_kind(label: str, url: str, cell_kind: str | None = None) -> str:
    """What a row's link is: "detail", "video", "minutes", "agenda", or "link" (anything else, kept as a link).
    Its label says, else the class of the cell it's in."""
    words = label.lower()
    if DETAIL.search(urlsplit(url).path) or (re.match(r"more\b", words) and not is_file(url)):
        return "detail"
    if recording(url) or words == "video" or cell_kind == "video":
        return "video" if recording(url) else "link"
    if not is_file(url):
        return "link"
    name = re.sub(r"[_\-]+", " ", file_name(url).lower())
    # A label says what a file is; its file name only where it has no label. A minutes file is never an agenda.
    said = re.sub(r"[_\-]+", " ", words).strip() or name
    if "minute" in said or (cell_kind == "minutes" and "agenda" not in said):
        return "minutes"
    if NOT_AGENDA.search(said):
        return "link"
    if cell_kind in ("agenda", "packet") or COLUMN_LABEL.fullmatch(said) or "agenda" in said:
        return "agenda"
    return "link"


def row_date(cell: str) -> tuple[str | None, str]:
    """A row's date, and the note after it ("Joint Meeting", "Cancelled")."""
    words = text(cell)
    found = ROW_DATE.search(words)
    if not found:
        return None, words
    month, day, year = (int(g) for g in found.groups())
    year = year + 2000 if year < 100 else year
    try:
        day_of = date(year, month, day).isoformat()
    except ValueError:
        return None, words
    return day_of, " ".join((words[:found.start()] + " " + words[found.end():]).split())


def parse_rows(page: str, page_url: str) -> dict:
    """A board's "Agendas & Minutes" page: its rows, how many had no date, and how many tables were dated with no
    record's anchor (unanchored: not rows the reader knows). Each row is
    {"record", "date", "note", "agendas": [{"url", "text", "revision"}], "minutes": [...], "video": {...} or
    None, "detail": url or None, "links": [{"url", "text"}]}."""
    base = base_of(page, page_url)
    # Whether the page has the module at all, even with no rows: a board that hasn't posted yet, not a wrong page.
    module = has_module(page)
    page = SCRIPT.sub("", page)
    rows, undated, unanchored, seen = [], 0, 0, set()
    for table in TABLE.findall(page):
        record = RECORD.findall(table)
        cells = CELL.findall(table)
        if not cells:
            continue
        if not record:
            # A dated row with no record's anchor: the template has changed (the anchor is the row's identity).
            unanchored += bool(row_date(cells[0][1])[0])
            continue
        record = record[-1]
        day, note = row_date(cells[0][1])
        if day is None:
            undated += 1
            continue
        if record in seen:
            continue
        seen.add(record)
        row = {"record": record, "date": day, "note": note, "agendas": [], "minutes": [], "video": None,
               "detail": None, "links": []}
        for attributes, cell in cells[1:]:
            classes = re.search(r"""class=["']([^"']*)["']""", attributes)
            cell_kind = next((k for c, k in CELL_KINDS.items() if classes and c in classes.group(1).split()), None)
            for link in links(cell, base):
                add_link(row, link, cell_kind)
        rows.append(row)
    return {"rows": rows, "undated": undated, "unanchored": unanchored, "module": module}


def add_link(row: dict, link: dict, cell_kind: str | None) -> None:
    """Add a link to a row (or an event, or a detail page's findings) as what it is (link_kind())."""
    kind = link_kind(link["text"], link["url"], cell_kind)
    label = link["text"]
    if kind == "detail":
        row["detail"] = row["detail"] or link["url"]
    elif kind == "video":
        row["video"] = row["video"] or recording(link["url"])
    elif kind == "minutes":
        row["minutes"].append({"url": link["url"], "text": label})
    elif kind == "agenda":
        # A packet holds the agenda: the agenda itself is taken first, at the same revision.
        packet = cell_kind == "packet" or ("packet" in label.lower() and "agenda" not in label.lower())
        row["agendas"].append({"url": link["url"], "text": label, "packet": packet,
                               "secondary": bool(SECONDARY.search(re.sub(r"[_\-]+", " ", label or file_name(link["url"])))),
                               "revision": revision(f"{label} {file_name(link['url'])}")})
    elif link["url"] not in {x["url"] for x in row["links"]}:
        row["links"].append({"url": link["url"], "text": label})


def parse_detail(page: str, page_url: str) -> dict:
    """A row's detail page ("More..."): the files under its "Additional Documents", each as a row's links are
    ({"agendas", "minutes", "links"}, from their titles)."""
    base = base_of(page, page_url)
    page = SCRIPT.sub("", page)
    found = {"agendas": [], "minutes": [], "video": None, "detail": None, "links": []}
    start = re.search(r"Additional\s+Documents", page, re.I)
    if not start:
        return found
    section = page[start.end():]
    end = re.search(r"</main>|<section\b|<footer\b", section, re.I)
    for link in links(section[:end.start()] if end else section, base):
        add_link(found, {**link, "text": link["text"] or file_name(link["url"])}, None)
    return found


def uploaded(url: str) -> str:
    """When a Revize file was uploaded, by its address's ?t=, or "" for an address without one."""
    return (parse_qs(urlsplit(url).query).get("t") or [""])[0]


def chosen_agenda(agendas: list[dict]) -> list[dict]:
    """The copies of a row's or event's agenda to save, in the order to try them. The agenda is the most revised;
    of two at the same revision, the agenda itself over its packet, then the last uploaded (?t=), then the last
    listed. An accessible copy (ADA) of it is another copy of the same agenda, tried first: the other is tried
    only where it has no text layer."""
    if not agendas:
        return []
    # The papers that go with an agenda only where there's no plain agenda; of those, the first part.
    plain = [a for a in agendas if not a.get("secondary")]
    if not plain:
        # The first part's files, chosen as any agenda's are: by revision, and of copies, by text layer.
        first = min(part_number(a) for a in agendas)
        plain = [a for a in agendas if part_number(a) == first]
    agendas = plain
    top = max(a["revision"] for a in agendas)
    found = [(i, a) for i, a in enumerate(agendas) if a["revision"] == top]

    def best(group):
        return max(group, key=lambda x: (not x[1].get("packet", False), uploaded(x[1]["url"]), x[0]))[1] if group else None

    accessible = best([x for x in found if ACCESSIBLE.search(f"{x[1]['text']} {file_name(x[1]['url'])}")])
    other = best([x for x in found if not ACCESSIBLE.search(f"{x[1]['text']} {file_name(x[1]['url'])}")])
    return [a for a in (accessible, other) if a]


def packet(agendas: list[dict], saved_urls: set[str]) -> str | None:
    """The address of a row's or event's packet (an agenda link flagged packet: a packet cell's, or a label that names a
    packet and not the agenda) that isn't the agenda saved: the most revised, of its parts the first, of copies the
    last uploaded. None where there's none, or where the packet is what was saved as the agenda (a row with no other)."""
    found = [(i, a) for i, a in enumerate(agendas) if a.get("packet") and a["url"] not in saved_urls]
    if not found:
        return None
    return max(found, key=lambda x: (x[1]["revision"], -part_number(x[1]), uploaded(x[1]["url"]), x[0]))[1]["url"]


def part_number(agenda: dict) -> int:
    """Which part of a packet a file is ("Part 2 of 3"), or 1."""
    found = re.search(r"\bpart\s*\(?(\d+)", re.sub(r"[_\-]+", " ", f"{agenda['text']} {file_name(agenda['url'])}"), re.I)
    return int(found.group(1)) if found else 1


def executive(minutes: dict) -> bool:
    """Whether minutes are an executive session's, by their label or file name."""
    return bool(EXECUTIVE.search(f"{minutes['text']} {file_name(minutes['url'])}"))


def chosen_minutes(minutes: list[dict]) -> list[dict]:
    """The minutes to save: the last listed that are the meeting's own, not an executive session's (those only where
    they're all there is)."""
    own = [m for m in minutes if not executive(m)]
    return (own or minutes)[-1:]


def not_chosen(row: dict, saved_urls: set[str]) -> list[dict]:
    """A row's or event's agendas and minutes not saved (another copy, an agenda revised since, a packet, a file that
    can't be read, a cancelled meeting's agenda), and its other links: all kept as the meeting's links."""
    found, seen = [], set(saved_urls)
    for link in row["agendas"] + row["minutes"] + row["links"]:
        if link["url"] not in seen:
            seen.add(link["url"])
            found.append({"url": link["url"], "text": link["text"] or file_name(link["url"])})
    return found


# ---- The calendar ------------------------------------------------------------------------

def calendar_url(settings: dict) -> str:
    """The calendar's one request: every event its calendars have."""
    return (f"{site_root(settings['site_url'])}{CALENDAR_HANDLER}?webspace={settings['webspace']}"
            f"&relative_revize_url=//{settings['server']}&protocol=https:")


def event_links(desc: str, site_url: str) -> list[dict]:
    """An event's links, from its percent-encoded description, relative to the site's root."""
    return links(unquote(desc or ""), site_root(site_url))


def event_place(event: dict) -> str | None:
    """Where an event is: its location, else its description's lines up to the one that ends with a town and
    state ("Fall River, MA 02722"): a description that names no such line (a note, "Remote meeting of the
    Bicycle Commission. For more information...") gives none."""
    if (event.get("location") or "").strip():
        return " ".join(event["location"].split())
    desc = LINK.sub("\n", unquote(event.get("desc") or ""))
    desc = re.sub(r"<br\s*/?>|</p>|</div>|</h\d>", "\n", desc, flags=re.I)
    lines = [text(line).strip(" *") for line in desc.split("\n")]
    lines = [line for line in lines if line and (town_line(line) or not SENTENCE.search(line))]
    end = next((i for i, line in enumerate(lines) if town_line(line)), None)
    if end is None or any(len(line) > 80 for line in lines[:end + 1]):
        return None
    return ", ".join(lines[:end + 1])


def event_name(title: str) -> str:
    """An event's title without a time after it (TIME_TAIL): "Licensing Board @6:00p.m." -> "Licensing Board"."""
    return TIME_TAIL.sub("", title).strip() or title.strip()


def parse_event(item: dict, site_url: str) -> dict | None:
    """An event as the calendar gives it, or None for one with no date. An event that repeats (rrule) is its
    series' first occurrence: the reader reports it rather than read it."""
    start = str(item.get("start") or "")
    if not re.match(r"\d{4}-\d{2}-\d{2}", start):
        return None
    timed = not item.get("allDay") and re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", start)
    found = event_links(item.get("desc"), site_url)
    event = {"id": str(item.get("id") or item.get("rid") or ""), "title": " ".join(html.unescape(str(item.get("title") or "")).split()),
             "calendar": str(item.get("primary_calendar_name") or ""), "date": start[:10],
             "start_time": start[11:16] if timed and start[11:16] != "00:00" else None,
             "place": event_place(item), "agendas": [], "minutes": [], "video": None, "detail": None, "links": []}
    remote = [link["url"] for link in found if is_zoom_link(link["url"])]
    event["remote_url"] = remote[0] if remote else None
    for link in found:
        if link["url"] not in remote:
            add_link(event, {**link, "text": link["text"] or file_name(link["url"])}, None)
    return event if event["id"] else None


def board_for(name: str, settings: dict, calendar: str | None = None, boards: list[str] | tuple = ()) -> str | None:
    """A meeting's board: the longest of the town's boards ([meetings] boards) or of `bodies` (the names that differ
    from a board's) its name names; else its calendar's board, where `calendars` gives one, if the name names no
    other body ("Planning Board Meeting" on the Planning calendar, not "Bicycle Commission Meeting" on it)."""
    found = longest_board(name, list(boards), settings.get("bodies", {}))
    if found:
        board, key = found
        # "City Council Committee on Finance" or "City Council Finance Committee" isn't the City Council's meeting
        # where only the council is listed: a committee named right after the matched name is another body's,
        # reported, not filed under it. Not "Joint Meeting of the City Council and School Committee", "Committee of
        # the Whole", "Committee Room".
        known = list(boards) + list(settings.get("bodies", {})) + list(settings.get("bodies", {}).values())
        if not COMMITTEE.search(key) and not COMMITTEE.search(board) and committee_of(name, key, known):
            return None
        return board
    calendars = settings.get("calendars")
    board = calendars.get(calendar) if isinstance(calendars, dict) and calendar else None
    if board is None:
        return None
    from pipeline.fetch_meetings import BOARD_WORD
    named = set(words(name).split())
    return board if set(words(board).split()) <= named or not BOARD_WORD.search(name) else None


COMMITTEE = re.compile(r"\b(?:sub-?)?committees?\b", re.I)
# Words between a board's name and "Committee" that say it isn't the board's committee ("the City Council of ...").
JOINING = frozenset("or with of the to at for w".split())


def committee_of(name: str, key: str, known: list[str] | tuple = ()) -> bool:
    """Whether a name is of a committee of the body its matched name (key) names: "Committee" or "Subcommittee" right
    after it ("City Council Committee on Finance"), or after a few words of a subject ("City Council Finance
    Committee", "City Council Ways and Means Committee"). Not a joint meeting: "Joint" in the name, or another known
    board's name after it ("City Council and School Committee", "City Council / School Committee"); nor "Committee
    of the Whole", "Committee Room", "Committee Reports"."""
    text, matched = words(name), words(key)
    if " joint " in text:
        return False
    others = [words(k) for k in known if words(k) != matched]
    found = re.search(re.escape(matched.strip()) + r"((?:\s+\w+){0,4}?)\s+(sub\s?committee|committee)\b(.*)$", text.strip())
    if not found:
        return False
    between, after = found.group(1).split(), found.group(3).split()
    if any(w in JOINING for w in between):
        return False
    # Another body's name after the matched one, with what follows it: a joint meeting of the two.
    rest = " " + " ".join(between + [found.group(2)] + after) + " "
    if any(other in rest for other in others):
        return False
    return not (after[:3] == ["of", "the", "whole"] or after[:1] in (["room"], ["rooms"], ["reports"], ["report"]))


# What joins two bodies' names in a joint meeting's: "and", "&", "/", a dash, a comma, "w/", "with".
JOINED = re.compile(r"/|&|\s[-–—]\s|,|\band\b|\bw/|\bwith\b", re.I)


def joined(name: str, first: str, second: str) -> bool:
    """Whether two names a meeting's name has are of a joint meeting's two bodies: "Joint" in it, or a joining word
    or mark between them ("City Council / School Committee"), not one name run on into the other ("City Council
    Committee on Finance")."""
    if re.search(r"\bjoint\b", name, re.I):
        return True

    low = name.lower().replace("&", " and ")

    def place(key: str):
        return re.search(r"(?<![a-z0-9])" + r"[\W_]+".join(map(re.escape, words(key).split())) + r"(?![a-z0-9])", low)
    one, two = place(first), place(second)
    if not one or not two:
        return False
    return bool(JOINED.search(low[one.end():two.start()]))


# A body of its own, never another's committee, though its name says committee: a school district's.
SCHOOL_BODY = re.compile(r"\bschool\b|\bboard\s+of\s+education\b", re.I)


def own_committee(name: str, first: str, second: str, second_board: str) -> bool:
    """Whether a name naming two boards is the second's meeting, as the first's committee: the second is a committee
    (not a school district's), and only a comma or a spaced dash parts them ("City Council, Finance Committee", "City
    Council - Finance Committee"); not "and", "&", "/", "with", or "Joint" in the name, which make a joint meeting."""
    if re.search(r"\bjoint\b", name, re.I) or not COMMITTEE.search(f"{second} {second_board}"):
        return False
    if SCHOOL_BODY.search(f"{second} {second_board}"):
        return False
    low = name.lower().replace("&", " and ")

    def place(key: str):
        return re.search(r"(?<![a-z0-9])" + r"[\W_]+".join(map(re.escape, words(key).split())) + r"(?![a-z0-9])", low)
    one, two = place(first), place(second)
    if not one or not two or one.end() > two.start():
        return False
    return bool(re.fullmatch(r"\s*,\s*|\s+[-–—]+\s+", low[one.end():two.start()]))


def longest_board(name: str, boards: list[str], aliases: dict) -> tuple[str, str] | None:
    """The board a name names, as find_board() finds it (the longest of the boards or aliases named), but a joint
    meeting's (two boards named) is the first named's: (its board, the name matched)."""
    text_words = words(name)
    found = [(words(k), target, k) for k, target in [(b, b) for b in boards] + list(aliases.items())
             if words(k) in text_words]
    if not found:
        return None
    # The names not part of a longer one found ("Council" in "City Council"): two or more of them, of different
    # boards, are a joint meeting's, which is the board named first ("City Council / School Committee"); else the
    # longest, as find_board() takes it.
    whole = sorted((f for f in found if not any(f[0] != g[0] and f[0] in g[0] for g in found)),
                   key=lambda f: text_words.index(f[0]))
    # Not where the second's board is the first's own committee ("City Council, Committee on Finance" with
    # "Committee on Finance" = "City Council Committee on Finance"): that's the committee's meeting.
    if (len({target for _, target, _ in whole}) > 1 and joined(name, whole[0][2], whole[1][2])
            and words(whole[0][1]) not in words(whole[1][1])):
        if own_committee(name, whole[0][2], whole[1][2], whole[1][1]):
            # "City Council, Finance Committee", where "Finance Committee" is a board of its own: the committee's.
            _, target, key = whole[1]
            return target, key
        _, target, key = whole[0]
        return target, key
    _, target, key = max(found, key=lambda f: (len(f[0]), f[1]))
    return target, key


def excluded(name: str, settings: dict) -> bool:
    exclude = settings.get("exclude_pattern")
    return bool(exclude and re.search(exclude, name, re.I))


# ---- Saving documents --------------------------------------------------------------------

class Tries:
    """The addresses that failed (files, boards' pages, detail pages), each with its tries, from one run's status
    (failed_files) to the next's: {"tries", "last" (the day of the last try), "gone" (for good: a file of a kind that
    isn't read, at once, or one that answered 404 or 410 once it has failed its tries), "seen" (the last day a page
    read listed it), "kind" and "status" (of its last failure), "first" (the day it first failed, None for an entry
    kept before that was), "file" (False for a page)}. One that has failed TRIES times is given up: for good where
    it's gone, else until RETRY_GIVEN_UP_DAYS after its last try, so a site down for days only delays it. An entry
    not listed for FORGET_AFTER_DAYS is forgotten. An entry kept as a bare count (an earlier version's) is read as
    its tries, tried last today; one that can't be read is dropped, and noted."""

    def __init__(self, kept: dict | None, today: str):
        self.today = today
        self.entries: dict[str, dict] = {}
        self.notes: list[str] = []
        # Set once retries of what was given up fail one after another (Streak): the rest wait for another day.
        self.paused = False
        for url, entry in (kept or {}).items() if isinstance(kept, dict) else ():
            if isinstance(entry, int) and not isinstance(entry, bool):
                entry = {"tries": entry, "last": today, "gone": False, "seen": today}
            try:
                if not isinstance(entry.get("tries"), int):
                    raise ValueError("no tries")
                last, seen = entry.get("last") or today, entry.get("seen") or today
                date.fromisoformat(last), date.fromisoformat(seen)
            except (AttributeError, TypeError, ValueError):
                self.notes.append(f"failed_files: an entry for {url} that can't be read was dropped")
                continue
            first = entry.get("first")
            try:
                first = date.fromisoformat(first).isoformat() if isinstance(first, str) else None
            except ValueError:
                first = None
            self.entries[url] = {"tries": entry["tries"], "last": last, "gone": bool(entry.get("gone")), "seen": seen,
                                 "kind": entry.get("kind"), "status": entry.get("status"), "first": first,
                                 "file": entry.get("file") is not False}

    def seen(self, url: str) -> None:
        if url in self.entries:
            self.entries[url]["seen"] = self.today

    def given_up(self, url: str) -> bool:
        entry = self.entries.get(url)
        if not entry or entry["tries"] < TRIES:
            return False
        if entry["gone"] or self.paused:
            return True
        return (date.fromisoformat(self.today) - date.fromisoformat(entry["last"])).days < RETRY_GIVEN_UP_DAYS

    def retrying(self, url: str) -> bool:
        """Whether an address is tried again after it was given up (a week on): its failure says nothing new of the
        site, so it doesn't count toward a stop."""
        entry = self.entries.get(url)
        return bool(entry and entry["tries"] >= TRIES)

    def failed(self, url: str, error: FetchError, file: bool = True, final: bool = False) -> None:
        """Count a failed try, and keep what kind it was. Only a file can be gone for good: one of a kind that isn't
        read at once, one that answered 404 or 410 once it has failed its tries. A board's page or a detail page,
        given up, is always tried again a week on (the calendar's one request isn't counted here: it fails its run
        every day it fails). A `final` failure is the reader's last try of the address by its own count (a reader
        that counts tries by notice or entry, not by address), so the address counts as having failed its tries."""
        before = self.entries.get(url)
        tries = (before or {"tries": 0})["tries"] + 1
        if final:
            tries = max(tries, TRIES)
        gone = file and (isinstance(error, wordfile.Unreadable)
                         or (error.status in (404, 410) and tries >= TRIES))
        self.entries[url] = {"tries": TRIES if gone else tries, "last": self.today, "gone": gone, "seen": self.today,
                             "kind": error.kind or "reader_error", "status": error.status,
                             "first": before["first"] if before else self.today, "file": file}

    def worked(self, url: str) -> None:
        self.entries.pop(url, None)

    def again_on(self, url: str) -> str | None:
        """The day an address given up is tried again, or None for one not given up or gone for good."""
        entry = self.entries.get(url)
        if not entry or entry["tries"] < TRIES or entry["gone"]:
            return None
        # A retry due today and paused (Streak) is due again tomorrow.
        return max(date.fromisoformat(entry["last"]) + timedelta(days=RETRY_GIVEN_UP_DAYS),
                   date.fromisoformat(self.today) + timedelta(days=1)).isoformat()

    def kept(self) -> dict:
        """The entries for the status file: those listed within FORGET_AFTER_DAYS."""
        oldest = (date.fromisoformat(self.today) - timedelta(days=FORGET_AFTER_DAYS)).isoformat()
        return {url: entry for url, entry in self.entries.items() if entry["seen"] >= oldest}


def given_up_files(kept) -> dict[str, dict]:
    """The files a status's failed_files (Tries) gave up on, each failed on TRIES runs, by address, whose last
    failure says the file isn't there to be had: a page where the file should be (a sign-in page, a page the file
    moved from) or an HTTP error short of a server's. Not a page; not a file gone at once for its kind
    (wordfile.Unreadable), which no change at its host explains; and not one that last had no answer, a timeout or
    a server error (a site down, which stops the run, Streak) or a refusal, each its own cause. An entry that can't
    be read is left out."""
    found = {}
    for url, entry in (kept or {}).items() if isinstance(kept, dict) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("tries"), int) or entry["tries"] < TRIES:
            continue
        if entry.get("file") is False or (entry.get("gone") and entry.get("status") not in (404, 410)):
            continue
        status = entry.get("status") if isinstance(entry.get("status"), int) else None
        if entry.get("kind") == "reader_error" or (entry.get("kind") == "http" and status is not None and status < 500):
            found[url] = entry
    return found


class Streak:
    """Failures one after another that say the site is down (transient()): FAILURES_IN_A_ROW of them stop a run
    (Stopped). A retry of an address given up doesn't count toward that: it says nothing new. But retries failing so
    one after another pause the run's retries (Tries.paused), so a site down on the day a week's given-up files come
    round again isn't asked for each of them, a timeout apiece: they wait for a later run."""

    def __init__(self, what: str, tries: Tries | None = None):
        self.what, self.count, self.tries, self.retries = what, 0, tries, 0

    def failed(self, error: FetchError, retrying: bool) -> None:
        if retrying:
            self.retries = self.retries + 1 if transient(error) else 0
            if self.retries >= FAILURES_IN_A_ROW and self.tries is not None:
                self.tries.paused = True
            return
        self.count = self.count + 1 if transient(error) else 0
        if self.count >= FAILURES_IN_A_ROW:
            raise Stopped(f"{FAILURES_IN_A_ROW} {self.what} failed one after another, the last {error}") from None

    def worked(self) -> None:
        self.count = self.retries = 0


class Saver:
    """Saves meetings' agendas and minutes from the site's files, counting what it saved. A document is known by
    its address: a Revize file's carries ?t=<when it was uploaded>, so a file replaced has a new one. A file whose
    address has none (a calendar's) is downloaded again each run while its meeting is RECHECK_DAYS away or less, so
    a corrected agenda put in its place is saved; it's a new version only where its content changed.

    A file that fails is tried on the next runs, up to TRIES in all, then given up: for good where it can't be read
    (a file of a kind that isn't read, Unreadable; or one gone, HTTP 404 or 410), else tried again once
    RETRY_GIVEN_UP_DAYS after its last try, so a site down for days only delays it. `failed` keeps each address's
    tries, from the last run's status (failed_files) to the next's. A failure counts toward the run's limit, as a
    save does, and its try is always counted. FAILURES_IN_A_ROW failures that say the site is down (transient()),
    one after another, stop the run with an error (Stopped), rather than spend its hours on retries.

    Before its first download, the run takes its turn at Revize's file servers (FILES_GATE), where a network limits
    how many towns download from them at once (pipeline/http.py VendorGate)."""

    def __init__(self, client, storage, source: str, stamp: str, limit: int, tries: Tries | None = None):
        self.client, self.storage, self.source, self.stamp, self.limit = client, storage, source, stamp, limit
        self.added = self.changed = self.downloads = self.failures = 0
        # The addresses that failed (Tries), shared with the reader's pages where it has them.
        self.tries = tries or Tries({}, stamp[:10])
        self.streak = Streak("files", self.tries)
        self.gated = False

    @property
    def saved(self) -> int:
        return self.added + self.changed

    @property
    def full(self) -> bool:
        return self.saved + self.failures >= self.limit

    def given_up(self, url: str) -> bool:
        return self.tries.given_up(url)

    def up_to_date(self, meeting: dict, field: str, copies: list[dict]) -> bool:
        """Whether the meeting's latest document of `field` is one of these copies, and, if it has no text layer,
        every other copy was tried or given up on."""
        saved = meeting.get(field) or []
        if not saved or not copies:
            return not copies
        latest = saved[-1]
        urls = {c["url"] for c in copies}
        if latest.get("source_url") not in urls:
            return False
        tried = set(latest.get("copies_tried") or [latest["source_url"]])
        return latest.get("has_text") is not False or all(u in tried or self.given_up(u) for u in urls)

    def fetch(self, url: str) -> tuple[bytes, str | None]:
        if not self.gated:
            self.gated = True
            if gate := http.vendor_gate():
                gate.enter(FILES_GATE)
        self.downloads += 1
        return wordfile.as_pdf(self.client.get(url).content, url)

    def save(self, meeting: dict, field: str, copies: list[dict], record_id: str, errors: list,
             recheck: bool = False) -> str:
        """Save one of a document's copies, the first with a text layer (else the first read), unless it's the
        meeting's latest already (or, with recheck, read again to see). Returns "saved", "same" (the latest, read
        again or not), "kept" (the latest, not read again: the run is full, or its copies failed), "waiting" (the run
        has saved its most), "failed", or "given up" (every copy has failed its tries)."""
        for c in copies:
            self.tries.seen(c["url"])
        current = self.up_to_date(meeting, field, copies)
        if current and not recheck:
            return "same"
        copies = [c for c in copies if not self.given_up(c["url"])]
        if not copies:
            return "kept" if current else "given up"
        if self.full:
            return "kept" if current else "waiting"
        if current:
            # Read again: the copy saved, alone.
            latest = meeting[field][-1]["source_url"]
            copies = [c for c in copies if c["url"] == latest] or copies[:1]
        kept, tried = None, []
        for copy in copies:
            try:
                content, converted = self.fetch(copy["url"])
            except FetchError as e:
                stop_if_refused(e)
                errors.append(str(e))
                retrying = self.tries.retrying(copy["url"])
                self.tries.failed(copy["url"], e)
                self.failures += 1
                self.streak.failed(e, retrying)
                continue
            self.streak.worked()
            self.tries.worked(copy["url"])
            tried.append(copy["url"])
            if kept is None:
                kept = (copy, content, converted)
            if converted or pdf_has_text(content) is not False:
                kept = (copy, content, converted)
                break
        if kept is None:
            return "failed"
        copy, content, converted = kept
        saved = meeting.get(field) or []
        latest = saved[-1] if saved else None
        if latest and current:
            tried = sorted(set(tried) | set(latest.get("copies_tried") or []))
        record = {"title": copy["text"] or file_name(copy["url"]), "source_url": copy["url"],
                  "original_filename": file_name(copy["url"]), **({"converted_from": converted} if converted else {}),
                  "copies_tried": tried}
        if wordfile.unchanged(latest, content, converted, self.storage, field):
            # The same file at a new address (uploaded again), or read again unchanged: remember the address, so
            # it isn't read again.
            latest.update(source_url=copy["url"], copies_tried=tried)
            return "same"
        sha = hashlib.sha256(content).hexdigest()
        doc = save_document(self.storage, field, f"{self.source}-{record_id}-{sha[:8]}", content, self.stamp, sha,
                            **record)
        if add_document(meeting, field, "agenda" if field == "agendas" else "minutes", doc, self.stamp):
            self.changed += 1
        else:
            self.added += 1
        return "saved"


class Stopped(FetchError):
    """A run stopped because the site seems down (FAILURES_IN_A_ROW failures one after another): the reader saves
    its status and its meetings before it raises, so the next run knows each file's tries."""


def recheck(meeting: dict, field: str, today: str) -> bool:
    """Whether a meeting's latest document of `field`, saved from an address without ?t= (a calendar's file, which
    a corrected one can take the place of), is read again this run: its meeting is today or up to RECHECK_DAYS
    ahead, and it wasn't read today."""
    saved = meeting.get(field) or []
    if not saved or uploaded(saved[-1].get("source_url", "")):
        return False
    ahead = (date.fromisoformat(meeting["date"]) - date.fromisoformat(today)).days
    return 0 <= ahead <= RECHECK_DAYS and meeting.get(f"{field}_checked") != today


def save_all(saver: Saver, meeting: dict, row: dict, settings: dict, record_id: str, errors: list, waiting,
             today: str) -> None:
    """Save a row's or event's agenda (not a cancelled meeting's) and minutes to its meeting, and keep what isn't
    saved as the meeting's links."""
    from pipeline.meeting_store import merge
    wanted = []
    if meeting["status"] != "cancelled":
        wanted.append(("agendas", chosen_agenda(row["agendas"])))
    if settings.get("minutes", True):
        wanted.append(("minutes", chosen_minutes(row["minutes"])))
    for field, copies in wanted:
        if not copies:
            continue
        again = recheck(meeting, field, today)
        outcome = saver.save(meeting, field, copies, record_id, errors, recheck=again)
        source_url = (meeting.get(field) or [{}])[-1].get("source_url")
        if (again or outcome == "saved") and outcome in ("same", "saved") and source_url and not uploaded(source_url):
            # A file without ?t= read today: read again tomorrow, not later today.
            meeting[f"{field}_checked"] = today
        if outcome == "waiting":
            waiting.add(meeting["date"])
    saved = {d["source_url"] for field in ("agendas", "minutes") for d in (meeting.get(field) or [])[-1:]}
    # A packet beside the agenda is linked for the document archive to keep (pipeline/packets.py), and listed with
    # the links too, as before. A cancelled meeting's isn't.
    chosen = {a["url"] for a in chosen_agenda(row["agendas"])}
    found = packet(row["agendas"], saved | chosen) if meeting["status"] != "cancelled" else None
    merge(meeting, {"links": not_chosen(row, saved), **({packets.FIELD: found} if found else {})}, saver.stamp,
          track=True)


# ---- Finding the boards' pages -----------------------------------------------------------
#
# A Revize site lists its boards' pages on a page of its own, its "Agendas & Minutes" (Quincy's
# government/agendas___minutes/index.php, Bennington's government/agendas___minutes_.php) or "Boards & Commissions"
# page: in its text, or in its menu of the section's pages (the "Related Pages" beside it, <aside id="flyout-wrap">).
# A page there that carries the agendas_minutes module is a board's; one that doesn't, but whose label or address says
# agendas and minutes, lists more of them (Quincy's City Council committees, under the council's own index).

# The module on a page, even one with no rows yet: the comment its list starts with, or a row's anchor. Not the words
# "agendas_minutes" alone, which a page's own address can have (Auburn's city_council/agendas_minutes.php).
MODULE = re.compile(r"Agenda Minutes List Starts|<a\s+name=[\"']agendas_minutes_rz\d+", re.I)
# A link to a page of the boards' agendas and minutes, or to the boards: by its label.
INDEX_LABEL = re.compile(r"agendas?\s*(?:&|and|\+|,|/)?\s*minutes|public\s+meetings|\bboards?\s*(?:&|and|,|/)\s*"
                         r"(?:commissions?|committees?)", re.I)
# The same, by its address ("council_agendas___minutes/index.php", "agendas_minutes.php").
INDEX_PATH = re.compile(r"agendas?[_\-]+(?:and[_\-]+)?minutes", re.I)
# Words that name the list, not the board: taken out of a label or heading ("Select Board Agendas & Minutes").
LIST_WORDS = re.compile(r"\b(?:agendas?\s*(?:&|and|\+|,|/)?\s*minutes|meeting\s+agendas?|agendas?|minutes)\b", re.I)
# A label that names no board once those words are out ("Agendas & Minutes", "click here", "More...").
NO_NAME = re.compile(r"^(?:click\s+here|here|more|public\s+meetings?|meetings?|home|links?|related\s+pages)?$", re.I)
# Where a page's own text is: its post, else its <main>, else its entry (which holds the breadcrumbs too).
CONTENT = (re.compile(r"""\bid=["']post["']""", re.I), re.compile(r"<main\b", re.I),
           re.compile(r"""\bid=["']entry["']""", re.I))
CONTENT_END = re.compile(r"</main>|<footer\b|id=[\"']footer", re.I)
MENU = re.compile(r"""<aside\b[^>]*\bid=["']flyout-wrap["'][^>]*>(.*?)</aside>""", re.S | re.I)
HEADING = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.S | re.I)
SUBHEADER = re.compile(r"""<span\s+class=["']subheader["'][^>]*>(.*?)</span>""", re.S | re.I)


def has_module(page: str) -> bool:
    """Whether a page carries the agendas_minutes module: a board's page, with rows or not yet."""
    return bool(MODULE.search(page))


def host(url: str) -> str:
    """A page's host, without "www.": a site links itself under either."""
    found = urlsplit(url).netloc.lower()
    return found[4:] if found.startswith("www.") else found


def same_site(url: str, site_url: str) -> bool:
    return host(url) == host(site_url)


def site_page(url: str, site_url: str) -> str | None:
    """A link's page on the site, at the site's own address (site_url's scheme and host, whichever the link has),
    without its #anchor, or None for a file, another site's page, or the platform's own (a sign-in)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not same_site(url, site_url) or is_file(url):
        return None
    path = parts.path.lower()
    if "/revize/" in path or not (path.endswith((".php", "/")) or path == ""):
        return None
    site = urlsplit(site_url)
    return f"{site.scheme}://{site.netloc}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")


def content_links(page: str, page_url: str, site_url: str) -> list[dict]:
    """The site's pages a page links in its text and its menu of the section's pages, in that order, each once:
    {"url", "text"}. Not the site's navigation, header or footer, which every page repeats."""
    base = base_of(page, page_url)
    page = SCRIPT.sub("", page)
    parts = []
    start = next((found for found in (c.search(page) for c in CONTENT) if found), None)
    if start:
        body = page[start.start():]
        end = CONTENT_END.search(body)
        parts.append(body[:end.start()] if end else body)
    parts += MENU.findall(page)
    found, seen = [], {site_page(page_url, site_url)}
    for part in parts:
        for link in links(part, base):
            url = site_page(link["url"], site_url)
            if url and url not in seen:
                seen.add(url)
                found.append({"url": url, "text": link["text"]})
    return found


def index_links(page: str, page_url: str, site_url: str) -> list[dict]:
    """A page's links to the site's lists of boards ("Agendas & Minutes", "Boards & Commissions"), anywhere on it
    (the homepage's menus included): {"url", "text"}, each once. Not a news item's ("read more about Town seeks
    three for Boards and Commissions")."""
    found, seen = [], set()
    for link in links(SCRIPT.sub("", page), base_of(page, page_url)):
        url = site_page(link["url"], site_url)
        if url and url not in seen and INDEX_LABEL.search(link["text"]) and len(link["text"].split()) <= 6:
            seen.add(url)
            found.append({"url": url, "text": link["text"]})
    return found


def is_index(url: str, label: str) -> bool:
    """Whether a page without the module lists boards' pages, by its label or its own name in its address (its file's,
    or its folder's for an index.php: "council_agendas___minutes/index.php"), not the folder it's filed in."""
    parts = [p for p in urlsplit(url).path.split("/") if p]
    own = parts[-2] if len(parts) > 1 and parts[-1].lower() == "index.php" else (parts[-1] if parts else "")
    return bool(INDEX_LABEL.search(label) or INDEX_PATH.search(own))


def board_name(page: str, page_url: str, label: str = "") -> str:
    """A board's name for its page: the label the site's list gives it ("Planning Board", "Development Review Board
    (DRB)" without its initials), else the page's heading without "Agendas & Minutes" ("Select Board Agendas &
    Minutes"), else the first subheader of its text (Quincy's), else its folder or file name ("city_council")."""
    def cleaned(value: str) -> str:
        value = LIST_WORDS.sub(" ", text(value).replace("\xa0", " "))
        value = re.sub(r"\s*\([A-Z&]{2,10}\)\s*$", "", " ".join(value.split()))
        return value.strip(" -–—:|,&")

    names = [cleaned(c) for c in (label, *HEADING.findall(SCRIPT.sub("", page))[:1], *SUBHEADER.findall(page)[:1])]
    names = [n for n in names if n and not NO_NAME.match(n)]
    # Initials ("LEPC") give way to a name the page spells out ("Local Emergency Planning Committee").
    spelled = [n for n in names if not re.fullmatch(r"[A-Z&]{2,8}", n)]
    if names:
        return (spelled or names)[0]
    path = [p for p in urlsplit(page_url).path.split("/") if p]
    for part in reversed(path):
        stem = re.sub(r"\.php$", "", part)
        name = cleaned(" ".join(w for w in re.split(r"_+", stem) if w))
        if stem != "index" and name and not NO_NAME.match(name):
            return name.title()
    return urlsplit(page_url).path


# Words that name a kind of public body. A list whose name has one is that body's own list (the City Council's of its
# committees); a page there whose name has one but a committee's is a body of its own.
BODY_WORDS = re.compile(r"\b(?:councils?|boards?|committees?|sub-?committees?|commissions?|authority|authorities|"
                        r"trustees|selectmen|aldermen)\b", re.I)
OWN_BODY_WORDS = re.compile(r"\b(?:councils?|boards?|commissions?|authority|authorities|trustees|selectmen|aldermen)\b",
                            re.I)


def list_name(page: str, label: str = "", town: str = "") -> str | None:
    """The body whose own list of pages a list is, by the label a list links it by, else its heading, else its
    subheader, each without the list's words and the town's name in front: Quincy's council_agendas___minutes/index.php,
    linked as "City Council" and headed "Quincy City Council", is the City Council's. None for a list that names no
    body: a site's list of every board ("Agendas and Minutes", "Boards & Commissions")."""
    for value in (label, *HEADING.findall(SCRIPT.sub("", page))[:1], *SUBHEADER.findall(page)[:1]):
        name = " ".join(LIST_WORDS.sub(" ", text(value).replace("\xa0", " ")).split()).strip(" -–—:|,&")
        if town:
            name = re.sub(rf"^(?:(?:city|town)\s+of\s+)?{re.escape(town)}\s+", "", name, flags=re.I)
        if name and not NO_NAME.match(name) and not INDEX_LABEL.search(name) and BODY_WORDS.search(name):
            return name
    return None


def on_list(name: str, body: str | None) -> str:
    """A board's name as the list it's found on makes it: on a body's own list (list_name()), a committee, or a page
    whose name names no body ("Joint Convention"), is that body's, its name first ("Finance Committee" on the City
    Council's list is the "City Council Finance Committee"); a name that has the body's already, or names a body of
    its own kind ("Special Permit Granting Authority", "Planning Board"), is kept as it is."""
    if not body or words(body) in words(name) or OWN_BODY_WORDS.search(name):
        return name
    return f"{body} {name}"


def own_lists(known: dict) -> set[str]:
    """The lists (by list_name()) that are a body's own: those linking that body's own page, a board's page of the
    same name (Quincy's council list links the City Council's page). A list named for a body that doesn't link its
    page ("Council Committees", or a board's list of other bodies' pages) names none of its boards."""
    return {words(e["list"]) for e in known.values() if e.get("kind") == "board" and e.get("list")
            and words(e["list"]) == words(e.get("name") or "")}


def listed_name(entry: dict, own: set[str]) -> str:
    """A board's name from what find_boards() keeps of its page: its own name, on the list it was found on when that
    list is the body's own (own_lists())."""
    body = entry.get("list")
    return on_list(entry["name"], body if body and words(body) in own else None)


# How long a linked page that isn't a board's is left before it's looked at again (it may carry the module by then).
OTHER_RECHECK_DAYS = 30
# How deep lists of boards are followed: the pages given (0), and the lists they link (1).
INDEX_DEPTH = 1


def find_boards(fetch, indexes: list[str], site_url: str, known: dict, today: str, limit: int, town: str = "") -> dict:
    """The boards' pages the site's lists link (`indexes`, read each time, and the lists they link): what each linked
    page is, looked at once and kept in `known` ({url: {"kind": "board", "index" or "other", "name", "label", "list",
    "checked", "seen"}}, updated in place), so a later call reads only the lists and the pages new to them. A board's
    name is its page's own (board_name()), on the list it was first found on ("list": the body whose own list that is,
    list_name(), town the town's name to leave out of it; on_list()), when that list links the body's own page
    (own_lists()). A page
    that isn't a board's is looked at again OTHER_RECHECK_DAYS on; at most `limit` pages are looked at a call, the
    rest on the next. fetch(url, listed) gives a page's text, or None for one that couldn't be read; listed is whether
    the page is a list (read each time) or a linked page looked at once. A linked page that answers for good that it
    can't be read (fetch gives "": gone, refused) is kept as one that isn't a board's, looked at again a month on, so
    a broken link costs a request a month; one that may answer later (None: a timeout, a server error) is looked at
    again on the next call. A list linked from a list, read again, counts toward `limit` too.

    Returns {"boards": {url: name} (in the order the lists link them), "waiting": pages not looked at yet,
    "complete": whether every list was read}. Where a list couldn't be read, the boards known from earlier calls
    stay among the boards, so a list down for a day drops none."""
    linked: dict[str, str] = {}
    queue = [(url, 0, None) for url in indexes]
    queued = set(indexes)
    # The label a list links each list by, for its name (list_name()).
    labels: dict[str, str] = {}
    looked = waiting = 0
    complete = True
    while queue:
        url, depth, page = queue.pop(0)
        if page is None:
            if depth and looked >= limit:
                waiting += 1
                complete = False
                continue
            looked += depth > 0
            page = fetch(url, True)
        if page is None:
            complete = False
            continue
        body = list_name(page, labels.get(url, ""), town)
        for link in content_links(page, url, site_url):
            if link["url"] in queued:
                labels.setdefault(link["url"], link["text"])
                continue
            if link["url"] in linked:
                continue
            linked[link["url"]] = link["text"]
            entry = known.get(link["url"])
            if entry:
                entry["seen"] = today
                if entry["kind"] == "board" and "list" not in entry:
                    # Found before lists were read for their names: on the list it's on now, from then on.
                    entry["list"] = body
            fresh = entry and (entry["kind"] != "other" or (date.fromisoformat(today)
                                                             - date.fromisoformat(entry["checked"])).days < OTHER_RECHECK_DAYS)
            if fresh:
                if entry["kind"] == "index" and depth < INDEX_DEPTH:
                    queued.add(link["url"])
                    labels.setdefault(link["url"], link["text"])
                    queue.append((link["url"], depth + 1, None))
                continue
            if looked >= limit:
                waiting += 1
                continue
            looked += 1
            found = fetch(link["url"], False)
            if found is None:
                continue
            kind = ("other" if not found else "board" if has_module(found)
                    else "index" if is_index(link["url"], link["text"]) else "other")
            known[link["url"]] = {"kind": kind, "name": board_name(found, link["url"], link["text"]) if kind == "board" else None,
                                  "label": link["text"], "checked": today, "seen": today}
            if kind == "board":
                known[link["url"]]["list"] = body
            if kind == "index" and depth < INDEX_DEPTH:
                queued.add(link["url"])
                labels.setdefault(link["url"], link["text"])
                queue.append((link["url"], depth + 1, found))
    oldest = (date.fromisoformat(today) - timedelta(days=FORGET_AFTER_DAYS)).isoformat()
    for url in [u for u, e in known.items() if e.get("seen", "") < oldest]:
        del known[url]
    own = own_lists(known)
    boards = {u: listed_name(known[u], own) for u in linked if u in known and known[u]["kind"] == "board"}
    if not complete:
        boards.update({u: listed_name(e, own) for u, e in known.items() if e["kind"] == "board" and u not in boards})
    return {"boards": boards, "waiting": waiting, "complete": complete}


def known_pages(kept, notes: list[str]) -> dict:
    """The pages the lists linked, as a status kept them (find_boards()), each entry checked: one that can't be read
    is dropped, and noted, so the page is looked at again."""
    found = {}
    for url, entry in (kept or {}).items() if isinstance(kept, dict) else ():
        try:
            if entry["kind"] not in ("board", "index", "other") or (entry["kind"] == "board" and not
                                                                      (isinstance(entry["name"], str) and entry["name"].strip())):
                raise ValueError(entry["kind"])
            if not isinstance(entry.get("list"), (str, type(None))):
                raise ValueError(entry["list"])
            date.fromisoformat(entry["checked"]), date.fromisoformat(entry["seen"])
        except (KeyError, TypeError, ValueError):
            notes.append(f"index_pages: an entry for {url} that can't be read was dropped")
            continue
        found[url] = {k: entry.get(k) for k in ("kind", "name", "label", "checked", "seen")}
        if "list" in entry:
            found[url]["list"] = entry["list"]
    if kept is not None and not isinstance(kept, dict):
        notes.append(f"index_pages: a {type(kept).__name__}, not a table of pages; read as none")
    return found


def kept_table(previous: dict, key: str, valid, notes: list[str]) -> dict:
    """A table the last run's status kept ({name: entry}), with only the entries valid(entry) accepts: one that isn't
    a table is read as empty, and an entry of the wrong kind dropped, each noted, so a status edited by hand or written
    by an earlier version costs requests (what it saved is asked for again), never every run."""
    value = previous.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        notes.append(f"{key}: a {type(value).__name__}, not a table; read as empty")
        return {}
    found = {}
    for name, entry in value.items():
        if valid(entry):
            found[name] = entry
        else:
            notes.append(f"{key}: an entry for {name} that can't be read was dropped")
    return found


def kept_list(previous: dict, key: str) -> list:
    """A list the last run's status kept, or [] for anything else."""
    value = previous.get(key)
    return value if isinstance(value, list) else []


def count_of(value) -> int:
    """A count the last run's status kept, or 0 for anything else (a string, a bool, a negative number)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


# ---- The town's config -------------------------------------------------------------------

def page_url(settings: dict) -> str:
    """The page linked as where the city posts these meetings."""
    return settings.get("page_url") or settings["site_url"].rstrip("/") + "/"


def _check_common(settings: dict, where: str, needs: tuple[str, ...], what: str) -> None:
    missing = [key for key in needs if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: {what}.")
    if not re.fullmatch(r"https://[^/\s]+/?", str(settings["site_url"])):
        raise SystemExit(f'{where}: site_url must be the website\'s address, like "https://www.quincyma.gov".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-07-01".')
    for key in ("max_documents_per_run", "max_details_per_run", "days_ahead"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    if not isinstance(settings.get("minutes", True), bool):
        raise SystemExit(f"{where}: minutes must be true or false.")
    if "page_url" in settings and not str(settings["page_url"]).startswith("https://"):
        raise SystemExit(f"{where}: page_url must be a page's address, starting https://.")
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None


def _names(table, where: str, key: str, example: str) -> None:
    if not isinstance(table, dict) or not table or not all(
            isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in table.items()):
        raise SystemExit(f"{where}: {key} must map names to names, like {example}.")


def check(config: dict) -> None:
    """A town's [revize_meetings] and [revize_calendar_meetings] tables, checked when its config is loaded (each
    source's checker is this module, so this runs twice; both are quick)."""
    check_calendar(config)
    settings = config.get("revize_meetings")
    if settings is None:
        return
    where = f"[revize_meetings] in config/{config['slug']}.toml"
    _check_common(settings, where, ("site_url", "source_name", "since"),
                  "the website's address, who posts it, and the first meeting date to collect")
    if not settings.get("boards") and not settings.get("index"):
        raise SystemExit(f"{where} needs boards, each board's page, or index, the site's pages that list them "
                         '(like ["government/agendas___minutes/index.php"]), or both.')
    for key in ("index", "skip_pages"):
        value = settings.get(key, [])
        if not (isinstance(value, list) and all(isinstance(p, str) and p.strip() for p in value)):
            raise SystemExit(f'{where}: {key} must list pages of the site, like ["government/agendas___minutes/index.php"].')
    if "max_index_checks_per_run" in settings and not (isinstance(settings["max_index_checks_per_run"], int) and not
                                                      isinstance(settings["max_index_checks_per_run"], bool)
                                                      and settings["max_index_checks_per_run"] > 0):
        raise SystemExit(f"{where}: max_index_checks_per_run must be a whole number of at least 1.")
    if "boards" not in settings:
        return
    _names(settings["boards"], where, "boards",
           '"Planning Board" = "government/agendas___minutes/planning_board.php"')
    pages = [str(p).strip().lstrip("/").lower() for p in settings["boards"].values()]
    if len(set(pages)) < len(pages):
        raise SystemExit(f"{where}: boards names a page twice; each board's page is its own, and one page is one "
                         "board's.")


def check_calendar(config: dict) -> None:
    """A town's [revize_calendar_meetings] table, checked when its config is loaded."""
    settings = config.get("revize_calendar_meetings")
    if settings is None:
        return
    where = f"[revize_calendar_meetings] in config/{config['slug']}.toml"
    _check_common(settings, where, ("site_url", "source_name", "since", "webspace", "server", "calendars"),
                  "the website's address, who posts it, the first meeting date to collect, the site's webspace and "
                  "server (RZ.webspace and RZ.protocolRelativeRevizeBaseUrl on any of its pages), and the calendars "
                  "of meetings")
    if not re.fullmatch(r"[\w-]+", str(settings["webspace"])):
        raise SystemExit(f'{where}: webspace must be the site\'s webspace, like "fallriver".')
    if not re.fullmatch(r"[\w.-]+\.revize\.com", str(settings["server"])):
        raise SystemExit(f'{where}: server must be the site\'s Revize server, like "cms2.revize.com".')
    calendars = settings["calendars"]
    if isinstance(calendars, dict):
        _names(calendars, where, "calendars", '"Planning" = "Planning Board"')
    elif not (isinstance(calendars, list) and calendars and all(isinstance(c, str) and c.strip() for c in calendars)):
        raise SystemExit(f'{where}: calendars must list the calendars of meetings, like ["Official Meetings"], or map '
                         'each to its board, like "Planning" = "Planning Board".')
    if "bodies" in settings:
        _names(settings["bodies"], where, "bodies", '"Committee on Finance" = "City Council Committee on Finance"')
    elif not isinstance(calendars, dict) and not config.get("meetings", {}).get("boards"):
        raise SystemExit(f"{where} needs the boards whose events are meetings: [meetings] boards, the town's boards as "
                         "their titles name them; bodies, for names that differ (\"Committee on Finance\" = \"City "
                         "Council Committee on Finance\"); or calendars mapping each calendar to its board.")
