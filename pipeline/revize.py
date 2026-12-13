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
A file of any kind is kept (a Word .docx is saved as a PDF of its text, pipeline/wordfile.py); a link to a
page that isn't a file is kept as one of the meeting's links. The links are relative to the page's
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
from datetime import date
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from pipeline import wordfile
from pipeline.civicplus import is_zoom_link
from pipeline.finalsite import recording
from pipeline.http import BrowserCheck, FetchError
from pipeline.meeting_names import find_board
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
# A div of the column template: what it holds is said by its link's label alone.
COLUMN = re.compile(r"""<div\s+class=["']col agenda-col["']\s*>(.*?)</div>""", re.S | re.I)
# The classes of the classed-cell template's cells.
CELL_KINDS = {"agenda_doc": "agenda", "packet_doc": "packet", "minutes_doc": "minutes", "video_url": "video"}
# The files a link can be: anything else is a page, kept as a link.
FILE = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|rtf|txt)$", re.I)
REVISED = re.compile(r"\b(revised|amended|updated|corrected|addendum)\b", re.I)
# "SECOND REVISED AGENDA": how many times it was revised.
ORDINALS = {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
# An accessible copy of an agenda: tried before another copy for a text layer.
ACCESSIBLE = re.compile(r"\bADA\b")
# The line of an event's place that isn't one.
# The last line of a place: a town and its state, with or without a ZIP code.
TOWN_LINE = re.compile(r"\w,\s*[A-Z]{2}\.?(\s+\d{5}(-\d{4})?)?$")
NOT_PLACE = re.compile(r"subject to change|for more information|please visit|meeting end time", re.I)


def site_of(page: str) -> dict | None:
    """A Revize site's webspace and server, from any of its pages; None for a page of another platform."""
    webspace, server = WEBSPACE.search(page), SERVER.search(page)
    if not webspace:
        return None
    return {"webspace": webspace.group(1), "server": server.group(1) if server else None}


def stop_if_refused(error: FetchError) -> None:
    """Raise a refusal or a browser check again, to stop the run: never read around one."""
    if isinstance(error, BrowserCheck) or error.status in REFUSED:
        raise error


def refused(error: FetchError) -> bool:
    return isinstance(error, BrowserCheck) or error.status in REFUSED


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
    label = label.replace("_", " ")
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
    if "minute" in words or (cell_kind == "minutes" and "agenda" not in words):
        return "minutes"
    if "agenda" in words or "packet" in words or "amended" in words or "revised" in words or cell_kind in (
            "agenda", "packet"):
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
    return {"rows": rows, "undated": undated, "unanchored": unanchored}


def add_link(row: dict, link: dict, cell_kind: str | None, attached: bool = False) -> None:
    """Add a link to a row (or an event, or a detail page's findings) as what it is. An attached file (`attached`:
    a detail page's, an event's) is an agenda only if its label or file name says "agenda": a "Revised Site Plan"
    attached to a meeting isn't its agenda."""
    kind = link_kind(link["text"], link["url"], cell_kind)
    label = link["text"]
    if kind == "agenda" and attached and "agenda" not in f"{label} {file_name(link['url'])}".lower():
        kind = "link"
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
        add_link(found, {**link, "text": link["text"] or file_name(link["url"])}, None, attached=True)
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
    top = max(a["revision"] for a in agendas)
    found = [(i, a) for i, a in enumerate(agendas) if a["revision"] == top]

    def best(group):
        return max(group, key=lambda x: (not x[1].get("packet", False), uploaded(x[1]["url"]), x[0]))[1] if group else None

    accessible = best([x for x in found if ACCESSIBLE.search(f"{x[1]['text']} {file_name(x[1]['url'])}")])
    other = best([x for x in found if not ACCESSIBLE.search(f"{x[1]['text']} {file_name(x[1]['url'])}")])
    return [a for a in (accessible, other) if a]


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
    lines = [line for line in lines if line and not NOT_PLACE.search(line)]
    end = next((i for i, line in enumerate(lines) if TOWN_LINE.search(line)), None)
    if end is None or any(len(line) > 80 for line in lines[:end + 1]):
        return None
    return ", ".join(lines[:end + 1])


def event_name(title: str) -> str:
    """An event's title without the time after "@": "Licensing Board @6:00p.m." -> "Licensing Board"."""
    return re.split(r"\s*@", title, maxsplit=1)[0].strip() or title.strip()


def parse_event(item: dict, site_url: str) -> dict | None:
    """An event as the calendar gives it, or None for one that repeats or has no date."""
    start = str(item.get("start") or "")
    if item.get("rrule") or not re.match(r"\d{4}-\d{2}-\d{2}", start):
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
            add_link(event, {**link, "text": link["text"] or file_name(link["url"])}, None, attached=True)
    return event if event["id"] else None


def board_for(name: str, settings: dict, calendar: str | None = None) -> str | None:
    """A meeting's board: the longest of `bodies` its name names, else its calendar's board, if `calendars`
    gives one."""
    found = find_board(name, [], settings.get("bodies", {}))
    if found:
        return found
    calendars = settings.get("calendars")
    return calendars.get(calendar) if isinstance(calendars, dict) and calendar else None


def excluded(name: str, settings: dict) -> bool:
    exclude = settings.get("exclude_pattern")
    return bool(exclude and re.search(exclude, name, re.I))


# ---- Saving documents --------------------------------------------------------------------

class Saver:
    """Saves meetings' agendas and minutes from the site's files, counting what it saved. A document is known by
    its address (a Revize file's carries ?t=<when it was uploaded>, so a file replaced has a new one).

    A file that fails is tried on the next runs, up to TRIES in all, and one that can't be read (a file of a kind
    that isn't read, Unreadable; or one gone, HTTP 404 or 410) isn't tried again: `failed` keeps each address's
    tries, from the last run's status (failed_files) to the next's. A failure counts toward the run's limit, as a
    save does. FAILURES_IN_A_ROW failures one after another (the file server down) stop the run with an error,
    rather than spend its hours on retries: the step fails, and the next run tries them again."""

    def __init__(self, client, storage, source: str, stamp: str, limit: int, failed: dict | None = None):
        self.client, self.storage, self.source, self.stamp, self.limit = client, storage, source, stamp, limit
        self.added = self.changed = self.downloads = self.failures = self.in_a_row = 0
        self.failed = dict(failed or {})
        # The addresses asked about this run: the status keeps only their tries.
        self.seen: set[str] = set()

    @property
    def saved(self) -> int:
        return self.added + self.changed

    @property
    def full(self) -> bool:
        return self.saved + self.failures >= self.limit

    def failed_files(self) -> dict:
        """The tries of each file that failed and is still listed, for the status file."""
        return {url: tries for url, tries in self.failed.items() if url in self.seen}

    @staticmethod
    def up_to_date(meeting: dict, field: str, copies: list[dict]) -> bool:
        """Whether the meeting's latest document of `field` is one of these copies, and, if it has no text layer,
        every copy was tried."""
        saved = meeting.get(field) or []
        if not saved or not copies:
            return not copies
        latest = saved[-1]
        urls = {c["url"] for c in copies}
        if latest.get("source_url") not in urls:
            return False
        tried = set(latest.get("copies_tried") or [latest["source_url"]])
        return latest.get("has_text") is not False or urls <= tried

    def fetch(self, url: str) -> tuple[bytes, str | None]:
        self.downloads += 1
        return wordfile.as_pdf(self.client.get(url).content, url)

    def save(self, meeting: dict, field: str, copies: list[dict], record_id: str, errors: list) -> str:
        """Save one of a document's copies, the first with a text layer (else the first read), unless it's the
        meeting's latest already. Returns "saved", "same", "waiting" (the run has saved its most), "failed", or
        "given up" (every copy has failed its tries)."""
        self.seen.update(c["url"] for c in copies)
        if self.up_to_date(meeting, field, copies):
            return "same"
        copies = [c for c in copies if self.failed.get(c["url"], 0) < TRIES]
        if not copies:
            return "given up"
        if self.full:
            return "waiting"
        kept, tried = None, []
        for copy in copies:
            try:
                content, converted = self.fetch(copy["url"])
            except FetchError as e:
                stop_if_refused(e)
                errors.append(str(e))
                gone = isinstance(e, wordfile.Unreadable) or e.status in (404, 410)
                self.failed[copy["url"]] = TRIES if gone else self.failed.get(copy["url"], 0) + 1
                self.failures += 1
                self.in_a_row += 0 if gone else 1
                if self.in_a_row >= FAILURES_IN_A_ROW:
                    raise FetchError(f"{FAILURES_IN_A_ROW} files failed one after another, the last {e}") from None
                continue
            self.in_a_row = 0
            self.failed.pop(copy["url"], None)
            tried.append(copy["url"])
            if kept is None:
                kept = (copy, content, converted)
            if converted or pdf_has_text(content) is not False:
                kept = (copy, content, converted)
                break
        if kept is None:
            return "failed"
        copy, content, converted = kept
        record = {"title": copy["text"] or file_name(copy["url"]), "source_url": copy["url"],
                  "original_filename": file_name(copy["url"]), **({"converted_from": converted} if converted else {}),
                  "copies_tried": tried}
        saved = meeting.get(field) or []
        latest = saved[-1] if saved else None
        if wordfile.unchanged(latest, content, converted, self.storage, field):
            # The same file at a new address (uploaded again): remember the address, so it isn't read again.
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
    _check_common(settings, where, ("site_url", "source_name", "since", "boards"),
                  "the website's address, who posts it, the first meeting date to collect, and each board's page")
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
        _names(settings["bodies"], where, "bodies", '"Licensing Board" = "Licensing Board"')
    elif not isinstance(calendars, dict):
        raise SystemExit(f"{where} needs bodies, the boards whose events are meetings, by a name their titles use, "
                         'like "Licensing Board" = "Licensing Board", unless calendars maps each calendar to its board.')
