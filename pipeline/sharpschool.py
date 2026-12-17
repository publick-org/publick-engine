"""A board's minutes from a document library on a school district's SharpSchool website.

Springfield Public Schools posts its School Committee's minutes in a document library on its
SharpSchool website (/school_committee/school_committee_meeting-_minutes_archive): a folder a
year ("2026 Meeting Minutes"), each holding a PDF a meeting, named by the clerk with the
meeting's date and kind: "09.10.26 Minutes Regular Meeting", "02.26.26 Minutes Chapter 74
Meeting", and, for a day with two special meetings, its start time ("03.30.26 Minutes Special
Meeting 515", at 5:15 PM).

The page draws the library with a script that asks the site's content service
(/portal/svc/ContentItemSvc.asmx/GetItemList) for a folder's items, posting the folder's id
and the library's settings, which the page writes into that script:
new ContentItemListUI('<folder id>', null, '[]', {<settings>}, selectMultiSwitch...). Without
the settings the service refuses (HTTP 500). Each item has its name, type (a folder or a
file), file extension, the time it was last changed ("/Date(1791577344000)/", in milliseconds),
and its download link (common/pages/GetFile.ashx?key=...).

A file is a meeting's minutes when its name starts with a date and says "minutes". The rest of
the name, beyond "Minutes", is the meeting's kind as the clerk wrote it ("Special Meeting"),
which, with the date, keeps a meeting's record and tells two meetings of a day apart; a time
at its end ("515", "5:15", "5:15 PM") is the start time, in the afternoon for an hour from 1
to 7 without "am" or "pm" (the board doesn't meet at 1 to 7 in the morning). A file with
neither is reported, not guessed at.

The library's service is pipeline/contentitems.py. This module has the parts that need no network or
storage; the run is pipeline/fetch_sharpschool_meetings.py.

A district can instead give each meeting a page of its own, under its board's page of agendas and minutes:
Quincy Public Schools' /school_committee/agendas_and_minutes has a page a school year (".../2026-2027"), and
under it a page a meeting (".../2026-2027/november_18__2026_school_committee_meeting"), titled with its date
("November 18, 2026 School Committee Meeting"), whose content gives its time ("November 18, 2026 at 6:30 pm")
and links its agenda and minutes (Google Docs) and embeds its recording (YouTube). Every page of the site
links the pages under it in its menu. [page_meetings] child_pages reads such a board's page this way
(pipeline/fetch_page_meetings.py): child_pages() finds the pages under it, and meeting_entry() reads a
meeting's page as one entry of the board's list (pipeline/linkpage.py meetings()).
"""

from __future__ import annotations

import html
import re
from urllib.parse import urljoin, urlsplit

from pipeline import dates, packets
# The library's service, shared with CivicLive's sites (pipeline/contentitems.py), and named here too for this
# module's callers.
from pipeline.contentitems import (LIBRARY, SERVICE, changed, is_folder, items, library,  # noqa: F401
                                  request_body, service_url, year_folders)
from pipeline.meeting_names import words

SOURCE = "sharpschool"

MINUTES = re.compile(r"\bminutes?\b", re.I)
# A start time at the end of the name: "515", "5:15", "5:15 PM", "530pm".
TIME = re.compile(r"\s+(\d{1,2}):?(\d{2})\s*(?:([ap])\.?\s*m\.?)?\s*$", re.I)
# A school board meets after school: a start time without a.m. or p.m. before 8 is in the evening ("515").
EVENING_BEFORE = 8


def parse_name(name: str) -> dict | None:
    """A file's meeting from its name: '03.30.26 Minutes Special Meeting 515' ->
    {"date": "2026-03-30", "kind": "Special Meeting", "start_time": "17:15", "special": True};
    None for a name that doesn't start with a date ("09.10.26", "9-10-2026") or doesn't say "minutes"."""
    found = dates.find_dates(name)
    if not found or name[:found[0].start].strip():
        return None
    rest = name[found[0].end:]
    if not MINUTES.search(rest):
        return None
    day_iso = found[0].day.isoformat()
    rest = " ".join(MINUTES.sub(" ", rest).split())
    clock = TIME.search(f" {rest}")
    time = dates.parse_clock(clock, evening_before=EVENING_BEFORE)
    if time:
        rest = TIME.sub("", f" {rest}").strip()
    return {"date": day_iso, "kind": rest or "Meeting", "start_time": time, "special": "special" in words(rest).split()}


AGENDA = re.compile(r"\bagenda\b", re.I)
# The number a clerk puts first to order a folder's files: "0_SC Agenda 7-13-26".
ORDER_NUMBER = re.compile(r"^\d+_")
# The agenda with its packet, one file: the meeting's agenda (parse_agenda_name()).
AGENDA_AND_PACKET = re.compile(r"\bagenda\s*(?:and|&)\s*packet\b", re.I)
# An agenda's supporting papers, or a closed session's: not the meeting's own agenda.
NOT_THE_AGENDA = re.compile(r"^(?!.*\bagenda\s*(?:and|&)\s*packet\b).*\bpacket\b|\bexecutive session agenda\b", re.I)


def parse_agenda_name(name: str) -> dict | None:
    """An agenda file's meeting from its name, which says "agenda" and gives the date anywhere:
    'November 17, 2026 School Committee Meeting Agenda', 'SC Agenda 7-28-26', '0_SC Agenda 7-13-26',
    'SC_Agenda_11-17-26', 'SC Special Joint Hybrid Meeting Agenda 6-10-25' -> {"date": "2025-06-10",
    "special": True}. With two dates ("Revised 11/14/26 Agenda for November 17, 2026"), the later is the
    meeting's. None for a name without both, or for a packet's or an executive session's."""
    name = ORDER_NUMBER.sub("", name).replace("_", " ")
    found = dates.find_dates(name) if AGENDA.search(name) and not NOT_THE_AGENDA.search(name) else []
    if not found:
        return None
    return {"date": max(f.day for f in found).isoformat(), "special": "special" in words(name).split()}


def parse_packet_name(name: str) -> dict | None:
    """A packet file's meeting from its name, which names a packet (and not the agenda with its packet, which
    parse_agenda_name() takes) and gives the date anywhere: 'SC Packet 7-13-26', 'SC Agenda Packet 11-17-26',
    'November 17, 2026 School Committee Meeting Packet' -> {"date": "2026-11-17", "special": False}. With two dates,
    the later is the meeting's. None for a name without both, or an executive session's."""
    name = ORDER_NUMBER.sub("", name).replace("_", " ")
    if (not packets.is_packet(name) or AGENDA_AND_PACKET.search(name)
            or re.search(r"\bexecutive session\b", name, re.I)):
        return None
    found = dates.find_dates(name)
    if not found:
        return None
    return {"date": max(f.day for f in found).isoformat(), "special": "special" in words(name).split()}


def packet_files(found: list[dict], settings: dict) -> list[dict]:
    """The packets among an agendas library's items, for packets.attach(): {"board" (the reader's board), "date",
    "special", "url", "title"}."""
    exclude = settings.get("exclude_pattern")
    out = []
    for item in found:
        name = str(item.get("Name") or "").strip()
        if is_folder(item) or not item.get("DownloadLink") or (exclude and re.search(exclude, name, re.I)):
            continue
        meeting = parse_packet_name(name)
        if meeting:
            out.append({**meeting, "board": settings["body"], "url": item["DownloadLink"], "title": name})
    return out


def agenda_files(found: list[dict], settings: dict, timezone_name: str) -> tuple[list[dict], list[str]]:
    """The agendas among a library's items, the newest change for a meeting posted twice (by its day, and
    whether it's special), and the names of files that aren't any meeting's agenda."""
    exclude = settings.get("exclude_pattern")
    agendas, unrecognized = {}, []
    for item in found:
        if is_folder(item) or not item.get("DownloadLink"):
            continue
        name = str(item.get("Name") or "").strip()
        if exclude and re.search(exclude, name, re.I):
            continue
        meeting = parse_agenda_name(name)
        if not meeting:
            unrecognized.append(name)
            continue
        entry = {**meeting, "name": name, "item_id": item.get("ItemId"), "url": item["DownloadLink"],
                 "extension": str(item.get("Extension") or "").lower(), "changed": changed(item, timezone_name)}
        key = (meeting["date"], meeting["special"])
        if key not in agendas or entry["changed"] > agendas[key]["changed"]:
            agendas[key] = entry
    return list(agendas.values()), unrecognized


def files(found: list[dict], settings: dict, timezone_name: str) -> tuple[list[dict], list[str]]:
    """The minutes among a folder's items, newest change first for a meeting posted twice, and the
    names of files that aren't any meeting's minutes."""
    exclude = settings.get("exclude_pattern")
    minutes, unrecognized = {}, []
    for item in found:
        if is_folder(item) or not item.get("DownloadLink"):
            continue
        name = str(item.get("Name") or "").strip()
        if exclude and re.search(exclude, name, re.I):
            continue
        meeting = parse_name(name)
        if not meeting:
            unrecognized.append(name)
            continue
        key = f"{meeting['date']} {meeting['kind']} {meeting['start_time'] or ''}"
        entry = {**meeting, "name": name, "item_id": item.get("ItemId"), "url": item["DownloadLink"],
                 "extension": str(item.get("Extension") or "").lower(), "changed": changed(item, timezone_name)}
        if key not in minutes or entry["changed"] > minutes[key]["changed"]:
            minutes[key] = entry
    return list(minutes.values()), unrecognized


def check(config: dict) -> None:
    """A town's [sharpschool_meetings] table, checked when its config is loaded."""
    settings = config.get("sharpschool_meetings")
    if settings is None:
        return
    where = f"[sharpschool_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("page_url", "source_name", "since", "body") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the library's page, who posts it, the first "
                         "meeting date to collect, and the board whose minutes it holds.")
    if "agendas_url" in settings and not re.match(r"https://[\w.-]+/", str(settings["agendas_url"])):
        raise SystemExit(f"{where}: agendas_url must be the page of the library of the board's agendas.")
    if not re.match(r"https://[\w.-]+/", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be the library\'s page, like '
                         '"https://www.springfieldpublicschools.com/school_committee/school_committee_meeting-_minutes_archive".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None


def posted_stamp(posted: str) -> str:
    """'2026-10-09T13:02' -> '202610091302', for a document's id."""
    return re.sub(r"\D", "", posted)[:12]


# ---- A page a meeting ([page_meetings] child_pages) --------------------------------------------------------

# Where a SharpSchool page's own content starts (its portlets, after its menus and breadcrumbs) and ends.
CONTENT = re.compile(r"""<div\b[^>]*\bclass=["'](?:[^"']*\s)?ptl_page(?:\s[^"']*)?["']""", re.I)
CONTENT_END = re.compile(r"""\bid=["']footer["']|<!--\s*END\s+#content-wrapper""", re.I)
# A page's title, as its breadcrumbs end with it.
TITLE = re.compile(r"""<span\b[^>]*\bid=["']spanBreadcrumbPageId["'][^>]*>(.*?)</span>""", re.S | re.I)
# When a news-style portlet's item was posted ("Posted on 11/16/2026"): never the meeting's date.
POSTED = re.compile(r"""<div\b[^>]*\bid=["']news_content_date["'][^>]*>.*?</div>""", re.S | re.I)
LINK = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.S | re.I)
FRAME = re.compile(r"""<iframe\b[^>]*?\bsrc\s*=\s*["']([^"']+)["'][^>]*>""", re.I)
# An embedded player's address, a recording's (not an embedded document's: a Google Doc shown in the page).
VIDEO_FRAME = re.compile(r"^https?://(?:www\.)?(?:youtube(?:-nocookie)?\.com|youtu\.be|player\.vimeo\.com)/", re.I)
# A link label's words for the kind of document, not the meeting ("Policy Subcommittee Meeting Agenda").
DOCUMENT_WORDS = re.compile(r"\b(?:agenda|minutes|packet|materials|video|recording)\b", re.I)
SCRIPT = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
# How far after the meeting's date in its page's text a time is its start ("November 18, 2026 at 6:30 pm").
TIME_AFTER_DATE = 30


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def content(page: str) -> str:
    """A SharpSchool page's own content, without its menus, breadcrumbs and footer; "" for a page without it."""
    start = CONTENT.search(page)
    if not start:
        return ""
    end = CONTENT_END.search(page, start.end())
    return SCRIPT.sub(" ", page[start.start():end.start() if end else len(page)])


def page_title(page: str) -> str:
    found = TITLE.search(page)
    return text(found.group(1)) if found else ""


def under(url: str, parent: str) -> bool:
    """Whether a page is under another in the site's tree: its address is the other's and more."""
    child, top = urlsplit(url), urlsplit(parent)
    path, base = child.path.rstrip("/").lower(), top.path.rstrip("/").lower()
    return child.netloc.lower() == top.netloc.lower() and path.startswith(base + "/")


def child_pages(page: str, page_url: str) -> list[dict]:
    """The pages a board's page links that are under it in the site's tree, each once, in the order linked: {"url",
    "text"} (the first label it's linked by that says anything: "Read More about ..." links one too). Not files."""
    found: dict[str, str] = {}
    for href, label in LINK.findall(SCRIPT.sub(" ", page)):
        url = urljoin(page_url, html.unescape(href).strip()).split("#")[0].rstrip("/")
        if not under(url, page_url) or re.search(r"\.(?:pdf|docx?|xlsx?|pptx?)$", urlsplit(url).path, re.I):
            continue
        label = re.sub(r"^read\s+more\s+about\s+", "", text(label), flags=re.I)
        if url not in found or not found[url]:
            found[url] = label
    return [{"url": url, "text": label} for url, label in found.items()]


def meeting_date(label: str):
    """The date a meeting's page's title gives ("November 18, 2026 School Committee Meeting"), or None."""
    found = dates.find_dates(label, short_dashed_years=False)
    return found[0] if found else None


def another_meetings(label: str, day) -> bool:
    """Whether a link's label dates it, and not as the meeting's day ("Minutes of November 4, 2026" on the November 18
    meeting's page)."""
    said = dates.find_dates(label, short_dashed_years=False)
    return bool(said) and all(found.day != day for found in said)


def meeting_entry(page: str, page_url: str, label: str = "") -> dict:
    """A meeting's page as an entry of its board's list (pipeline/linkpage.py entries()): {"date" (None where its
    title gives none), "name" (its title without the date), "time" (the first time its text gives just after the
    meeting's date: "November 18, 2026 at 6:30 pm" -> "18:30"), "links" (its content's links, and its embedded
    videos' addresses; not a link whose label dates another meeting, such as the last meeting's minutes up for
    approval), "raw" (its title)}. Its title is its breadcrumbs' last, else the label it's linked by."""
    title = page_title(page) or label
    found = meeting_date(title)
    own = POSTED.sub(" ", content(page))
    words = text(own)
    time = None
    if found:
        for said in dates.find_dates(words, short_dashed_years=False):
            if said.day == found.day:
                time = dates.parse_clock(words[said.end:said.end + TIME_AFTER_DATE])
                if time:
                    break
    links = [{"url": urljoin(page_url, html.unescape(href).strip()), "text": text(label_)}
             for href, label_ in LINK.findall(own) if not href.strip().startswith(("#", "mailto:", "tel:", "javascript:"))]
    if found:
        links = [link for link in links if not another_meetings(link["text"], found.day)]
    links += [{"url": url, "text": "Video"} for src in FRAME.findall(own)
              if VIDEO_FRAME.match(url := urljoin(page_url, html.unescape(src).strip()))]
    name = " ".join((title[:found.start] + " " + title[found.end:]).split()).strip(" -–—:,") if found else title
    return {"date": found.day.isoformat() if found else None, "name": name, "time": time or time_after(words, name),
            "links": links, "raw": title}


def time_after(words: str, name: str) -> str | None:
    """The time the page's text gives just after a meeting's name ("Policy Subcommittee Meeting, 6:00 pm"), or None."""
    if not name:
        return None
    for said in re.finditer(re.escape(name), words, re.I):
        clock = re.match(r"\W{0,3}(\d{1,2}(?::\d{2})?\s*[ap]\.?\s*m\b\.?)", words[said.end():said.end() + 20], re.I)
        if clock and (time := dates.parse_clock(clock.group(1))):
            return time
    return None


def meeting_entries(page: str, page_url: str, label: str = "") -> list[dict]:
    """A meeting's page as entries of its board's list: the meeting's own (meeting_entry()) first, then one for each
    other body whose meeting the page carries too, by the links whose labels name it ("Policy Subcommittee Meeting
    Agenda" on the School Committee meeting's page: linkpage.names_another_body()), named by those labels without
    their document words and with the time the text gives after that name, so neither meeting takes the other's
    documents."""
    from pipeline import linkpage
    main = meeting_entry(page, page_url, label)
    if not main["date"]:
        return [main]
    own, others = [], {}
    for link in main["links"]:
        if linkpage.names_another_body(link["text"], main["name"]):
            name = " ".join(DOCUMENT_WORDS.sub(" ", link["text"]).split()).strip(" -–—:,")
            others.setdefault(name, []).append(link)
        else:
            own.append(link)
    words = text(POSTED.sub(" ", content(page)))
    return [{**main, "links": own}, *({"date": main["date"], "name": name, "time": time_after(words, name),
                                       "links": links, "raw": f"{main['raw']}: {name}"}
                                      for name, links in others.items())]
