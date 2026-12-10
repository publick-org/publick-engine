"""A board's meetings, agendas and minutes from a city's listing of its events' documents.

Somerville posts its School Committee's agendas, minutes, presentations and recordings on
the city website's "Agendas, Minutes, & More" page (`/meetingdocs`, a Drupal view of the
city's events), filtered by department (`?title_1=School Committee`) and by date
(`field_event_date_value[min]`), 50 rows to a page (`&page=1`, ...), newest first. Each row
is an event: its date and time as the city writes it ("Mon, 10/19/2026 - 7:00pm"), its
title, linked to the event's own page ("School Committee Regular Meeting"), its
department, and every document posted for it, each with a type the city picks from a list
(Agenda, Revised Agenda, Minutes, Presentation, Meeting Materials, Video Recording, Meeting
Notice), the time it was posted, and a label of the clerk's own ("Amended Agenda- Regular
School Committee Meeting 10-19-2026"). The page repeats an event's row once for each of
its documents, each with all of them.

Since November 2026 the page lists an event's documents as a list of links instead ("View Meeting
Documents": `<ul class="event-document-list">`), each with its label and the time it was posted,
and no type. The type is then read from the label (document_type()): "Agenda" or "Amended Agenda-
Regular School Committee Meeting 12-7-2026" is an agenda, "Meeting Minutes" minutes, "Regular Meeting
Video Recording" (or a YouTube link) a recording, "Meeting Notice" a notice. Both layouts are read.

The machine-readable times beside each date and each document's posting aren't reliable
(an event's repeated rows can differ by hours), so times are read from the text, which is
the city's local time.

The agenda is the newest posted document of type Agenda or Revised Agenda whose label or
file name says it's an agenda (agenda_pattern, default "agenda") and doesn't match
not_agenda_pattern: Somerville types its "Call for the Week" notices Agenda too, one
document for every meeting of a week, which would be summarized as each meeting's agenda.
A meeting with only such a notice has no agenda here; its page links the event's. The minutes are the newest of type Minutes. A YouTube Video
Recording is the meeting's recording. The board comes from the title, as
[meetingdocs_meetings.bodies] maps names, or words in them, to the site's boards (the
longest found wins), then `body`; a title with none is reported, not guessed at. "CANCELLED"
in a title cancels the meeting.

The page filters by one department at a time, so a town that reads two departments (the School
Committee's and the City Council's) gives each its own listing: [meetingdocs_meetings] page_url,
with its body, bodies, exclude_pattern and fallback, is the first, and each
[[meetingdocs_meetings.listings]] another, with its own (listings()). source_name, since, days_ahead
and max_documents_per_run are the table's, for every listing; max_pages and the agenda patterns are
the table's unless a listing sets its own (LISTING_KEYS). An event two listings both show is kept as
the first that names it does; one that a listing leaves out or can't name, a later listing may.

A listing with fallback = true posts boards another of the town's sources already lists (a city's
Legistar): its meetings rank below every other source's, so their links stay the other source's, and
its agenda or minutes are the meeting's only where posted after every other listing's of the kind
(pipeline/listings.py combine()). A board known only from such a listing isn't named as a school
district's source.

With a default `body`, a title `bodies` doesn't name that is named for another body (names_another())
is reported, not filed under the default: a new committee is added to `bodies`, not shown as the
default board's meeting.

This module has the parts that need no network or storage; the run is
pipeline/fetch_meetingdocs_meetings.py.
"""

from __future__ import annotations

import html
import math
import re
from datetime import date
from urllib.parse import unquote, urlencode, urljoin, urlsplit

from pipeline.finalsite import recording
from pipeline.meeting_names import find_board, parse_name

SOURCE = "meetingdocs"

ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
CELL = re.compile(r'<td[^>]*class="([^"]*)"[^>]*>(.*?)</td>', re.S)
# "Mon, 10/19/2026 - 7:00pm"
WHEN = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})(?:\s*-\s*(\d{1,2}):(\d{2})\s*([ap])m)?", re.I)
DOCUMENT = re.compile(r'<div\s+class="paragraph paragraph--type--event-document.*?(?=<div\s+class="paragraph paragraph--type--event-document|$)', re.S)
# A field of a document: its machine name, and the HTML of its value.
FIELD = re.compile(r'field--name-field-([\w-]+).*?<div\s+class="field__item">(.*?)</div>', re.S)
LINK = re.compile(r'<a\b[^>]*?\bhref="([^"]+)"')
POSTED = re.compile(r'field--name-field-event-document-time-posted.*?<time[^>]*>([^<]+)</time>', re.S)
URL_FIELD = re.compile(r'field--name-field-url.*?<a\s+href="([^"]+)"', re.S)
# The list layout: each document a link (its label after a marker) and the time it was posted.
LIST_ITEM = re.compile(r'<li\b[^>]*>\s*<a\b[^>]*?\bhref="([^"]+)"[^>]*>(.*?)</a>(.*?)</li>', re.S)
LIST_POSTED = re.compile(r'class="doc-posted-time"[^>]*>([^<]+)<')
# A document's type, from its label, where the page gives none: the first that matches. One that matches none is
# counted in the run's status (untyped_documents), so labels it doesn't know are seen.
# An agenda before minutes: "Agenda - Approval of Minutes" is an agenda.
TYPES = (("Agenda", re.compile(r"\bagendas?\b", re.I)),
         ("Minutes", re.compile(r"\bminutes\b", re.I)),
         ("Video Recording", re.compile(r"\bvideos?\b|\brecord(?:ed|ings?)\b|\brecoding\b", re.I)),
         ("Meeting Notice", re.compile(r"\bnotice\b", re.I)),
         ("Presentation", re.compile(r"\bpresentation\b", re.I)))


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


# A listing's own keys: never shared with the town's other listings, so one department's boards can't name
# another's events, and one listing's fallback isn't another's.
OWN_KEYS = ("page_url", "body", "bodies", "exclude_pattern", "fallback")
# The keys a [[meetingdocs_meetings.listings]] table may set: its own, and those it may set for itself rather
# than take from the table. Every other key (source_name, since, days_ahead, max_documents_per_run) is the table's.
LISTING_KEYS = (*OWN_KEYS, "max_pages", "agenda_pattern", "not_agenda_pattern")


def listings(settings: dict) -> list[dict]:
    """The listings a town's [meetingdocs_meetings] reads, each as settings of its own: the table's page_url (with
    its body, bodies and exclude_pattern) first, if it has one, then each of its listings. The table's other keys
    are every listing's, unless a listing sets its own (OWN_KEYS never are; check() allows only LISTING_KEYS)."""
    shared = {k: v for k, v in settings.items() if k not in OWN_KEYS and k != "listings"}
    first = {**shared, **{k: settings[k] for k in OWN_KEYS if k in settings}}
    return [first] + [{**shared, **listing} for listing in settings.get("listings") or []]


def listing_url(settings: dict, since: str, page: int = 0) -> str:
    """A page of the listing: page_url (with the department filter) from `since` on."""
    parts = urlsplit(settings["page_url"])
    query = (parts.query + "&" if parts.query else "") + urlencode({"field_event_date_value[min]": since})
    if page:
        query += f"&page={page}"
    return parts._replace(query=query).geturl()


def has_next(page: str) -> bool:
    return "pager__item--next" in page


def when(cell: str) -> tuple[str, str | None] | None:
    """('2026-10-19', '19:00') from a date cell's text; None if it has no date."""
    found = WHEN.search(text(cell))
    if not found:
        return None
    month, day, year, hour, minute, half = found.groups()
    try:
        day_iso = date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None
    if hour is None:
        return day_iso, None
    clock = int(hour) % 12 + (12 if half.lower() == "p" else 0)
    return day_iso, f"{clock:02d}:{minute}"


def document_type(label: str, url: str) -> str:
    """A document's type, read from its label (TYPES), or a recording for a video link; "" for none of them."""
    if recording(url):
        return "Video Recording"
    return next((name for name, pattern in TYPES if pattern.search(label)), "")


def listed_documents(cell: str, page_url: str) -> list[dict]:
    """The documents of a cell in the list layout (event-document-list): label, address, posting time, and the type
    its label says."""
    found = []
    for href, label, rest in LIST_ITEM.findall(cell[cell.find("event-document-list"):]):
        url = urljoin(page_url, html.unescape(href))
        label = text(re.sub(r'<span[^>]*aria-hidden[^>]*>.*?</span>', " ", label, flags=re.S))
        posted = LIST_POSTED.search(rest)
        posted = when(posted.group(1)) if posted else None
        found.append({
            "type": document_type(label, url),
            "label": label,
            "file": unquote(urlsplit(url).path.rsplit("/", 1)[-1]),
            "url": url,
            "posted": f"{posted[0]}T{posted[1] or '00:00'}" if posted else "",
        })
    return found


def documents(cell: str, page_url: str) -> list[dict]:
    """Every document in a row's documents cell: its type, label, address, and when it was posted."""
    if "event-document-list" in cell:
        return listed_documents(cell, page_url)
    found = []
    for block in DOCUMENT.findall(cell):
        fields = {name: value for name, value in FIELD.findall(block)}
        link = LINK.search(fields.get("event-document", "")) or URL_FIELD.search(block)
        posted = POSTED.search(block)
        posted = when(posted.group(1)) if posted else None
        if not link:
            continue
        url = urljoin(page_url, html.unescape(link.group(1)))
        found.append({
            "type": text(fields.get("event-document-type", "")),
            "label": text(fields.get("custom-document-type", "")),
            "file": text(fields.get("event-document", "")),
            "url": url,
            # Local time, as the page writes it: "2026-10-16T10:14".
            "posted": f"{posted[0]}T{posted[1] or '00:00'}" if posted else "",
        })
    return found


def parse_listing(page: str, page_url: str) -> list[dict]:
    """The events on a page of the listing, once each: their id (the event page's path), title,
    date, time, page and documents; unread_documents for one whose documents cell has links but no
    document this reader can read (a changed layout)."""
    events = {}
    body = page[page.find("<tbody"):page.find("</tbody>")] if "<tbody" in page else page
    for row in ROW.findall(body):
        cells = {k: v for k, v in CELL.findall(row)}
        date_cell = next((v for k, v in cells.items() if "event-date" in k), "")
        title_cell = next((v for k, v in cells.items() if "views-field-title" in k), "")
        link = LINK.search(title_cell)
        day = when(date_cell)
        if not link or not day:
            continue
        path = urlsplit(html.unescape(link.group(1))).path
        event = events.setdefault(path, {
            "id": path.strip("/").removeprefix("events/").replace("/", "-"),
            "title": text(title_cell), "date": day[0], "start_time": day[1],
            "url": urljoin(page_url, path), "documents": [],
        })
        docs_cell = next((v for k, v in cells.items() if "event-documents" in k), "")
        docs = documents(docs_cell, page_url)
        if not docs and "<a " in docs_cell:
            # Links this reader found no document in: a layout it doesn't know, reported, not passed over.
            event["unread_documents"] = True
        for doc in docs:
            if doc["url"] not in {d["url"] for d in event["documents"]}:
                event["documents"].append(doc)
    return list(events.values())


# The share of a page's events with document links this reader can't read above which the step fails (a changed
# layout); fewer are listed as a warning (pipeline/fetch_meetingdocs_meetings.py).
UNREAD_SHARE = 0.25
# A run whose listed past events have no document at all is taken for a page this reader no longer reads, not a
# quiet stretch, once the town's own history makes that less likely than this by chance (documents_missing()).
MISSING_CHANCE = 0.01
# Never on fewer listed past events than this, however regular the history.
MISSING_MIN_EVENTS = 3


def documents_missing(events: list[dict], history: list[dict], today: str) -> dict | None:
    """Whether the listing's documents have gone missing: its past, held events (events, parse_listing()) have no
    document at all, though by the source's own history (history: its recorded past meetings, from before the
    documents stopped) that many would have had some. The history's share of meetings with an agenda or minutes is
    the chance an event has one; with rate r, n events with none happen by chance (1 - r)^n of the time, so it's
    reported from the n where that falls below MISSING_CHANCE (at least MISSING_MIN_EVENTS). A board that posts
    little (r low) needs a long quiet stretch; one that posts for every meeting, a few. None while any event has a
    document, or with no history to judge by. Else {"events": n listed, "needed": the n it takes, "rate": r}."""
    past = [e for e in events if e["date"] < today and not re.search(r"cancel", e.get("title", ""), re.I)]
    if not past or any(e["documents"] for e in events):
        return None
    held = [m for m in history if m.get("status", "scheduled") != "cancelled"]
    if not held:
        return None
    rate = sum(1 for m in held if m.get("agendas") or m.get("minutes")) / len(held)
    if rate <= 0:
        return None
    needed = MISSING_MIN_EVENTS if rate >= 1 else max(MISSING_MIN_EVENTS,
                                                      math.ceil(math.log(MISSING_CHANCE) / math.log(1 - rate)))
    if len(past) < needed:
        return None
    return {"events": len(past), "needed": needed, "rate": round(rate, 2)}


def newest(docs: list[dict]) -> dict | None:
    return max(docs, key=lambda d: d["posted"]) if docs else None


def pick_documents(docs: list[dict], settings: dict) -> dict:
    """The meeting's agenda, minutes and recording: {"agenda": doc, "minutes": doc, "video": {...}}."""
    pattern, other = settings.get("agenda_pattern", r"\bagenda\b"), settings.get("not_agenda_pattern")
    agendas = [d for d in docs if d["type"].lower() in ("agenda", "revised agenda")
               and (re.search(pattern, d["label"], re.I) or re.search(pattern, d["file"], re.I))
               and not (other and (re.search(other, d["label"], re.I) or re.search(other, d["file"], re.I)))]
    minutes = [d for d in docs if d["type"].lower() == "minutes"]
    picked = {k: v for k, v in (("agenda", newest(agendas)), ("minutes", newest(minutes))) if v}
    for d in docs:
        video = recording(d["url"]) if d["type"].lower() == "video recording" else None
        if video:
            picked["video"] = video
            break
    return picked


# Words that name a body of its own in a title ("Zoning Board of Appeals", "Council on Aging", "Housing Authority").
BODY_WORDS = ("subcommittee", "committee", "commission", "board", "council", "authority", "task force", "trustees")
# Where a title turns to its subject ("Public Hearing on ...", "Hearing Regarding ...", "Public Hearing: ..."): a
# body named after it is what the meeting is about, not who holds it.
SUBJECT = re.compile(r"\b(?:on|regarding|about|concerning|re)\b|:", re.I)


def names_another(title: str, default: str) -> bool:
    """Whether a title is named for a body besides the listing's default one ("Committee of the Whole" or "Zoning
    Board of Appeals" under "City Council"), so it's reported rather than filed under the default: a body word
    (BODY_WORDS, less the default's own words) before the title turns to its subject (SUBJECT). "City Council hearing
    on Conservation Commission appointments" is the council's."""
    own = set(default.lower().split())
    words = [w for w in BODY_WORDS if not set(w.split()) & own]
    head = SUBJECT.split(re.sub(re.escape(default), " ", title, flags=re.I), maxsplit=1)[0]
    return bool(words) and bool(re.search(r"\b(?:" + "|".join(w.replace(" ", r"\s+") for w in words) + r")\b", head, re.I))


def to_meetings(events: list[dict], settings: dict) -> tuple[list[dict], list[str]]:
    """The events as meetings of the town's boards, and the titles with no board. A title `bodies` doesn't name
    is the default `body`'s, unless it names another committee or commission (names_another())."""
    bodies, default = settings.get("bodies", {}), settings.get("body")
    exclude = settings.get("exclude_pattern")
    found, unrecognized = [], []
    for e in events:
        if exclude and re.search(exclude, e["title"], re.I):
            continue
        body = find_board(e["title"], [], bodies) or (default if default and not names_another(e["title"], default)
                                                       else None)
        if not body:
            unrecognized.append(e["title"])
            continue
        info = parse_name(e["title"], [body], {})
        found.append({**e, "body": body, "status": info["status"], "special": info["special"],
                      **pick_documents(e["documents"], settings)})
    return found, unrecognized


def check(config: dict) -> None:
    """A town's [meetingdocs_meetings] table, checked when its config is loaded: the table itself, then each listing
    (listings())."""
    settings = config.get("meetingdocs_meetings")
    if settings is None:
        return
    where = f"[meetingdocs_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("page_url", "source_name", "since") if not settings.get(key)]
    extra = settings.get("listings")
    if extra is not None and (not isinstance(extra, list) or not all(isinstance(e, dict) for e in extra)):
        raise SystemExit(f"{where}: listings must be [[meetingdocs_meetings.listings]] tables, each with its own "
                         "page_url and body or bodies.")
    for number, listing in enumerate(extra or [], start=1):
        stray = sorted(set(listing) - set(LISTING_KEYS))
        if stray:
            raise SystemExit(f"{where}, listing {number} of its listings: {', '.join(stray)} can't be set for one "
                             f"listing (only {', '.join(LISTING_KEYS)}); set it in [meetingdocs_meetings] for all.")
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the listing's address (with its department "
                         "filter), who posts it, and the first meeting date to collect.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    for number, listing in enumerate(listings(settings)):
        check_listing(listing, f"{where}, listing {number} of its listings" if number else where)


def check_listing(settings: dict, where: str) -> None:
    """One listing's own keys (listings()): its address, its boards, and its patterns."""
    if not settings.get("page_url"):
        raise SystemExit(f"{where} needs page_url: the listing's address, with its department filter.")
    if not re.match(r"https://[\w.-]+/", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be the listing\'s address, like '
                         '"https://www.somervillema.gov/meetingdocs?title_1=School+Committee".')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v for v in bodies.values()):
        raise SystemExit(f'{where}: bodies must map meeting titles, or words in them, to board names, like '
                         '"Regular Meeting" = "School Committee".')
    if not bodies and not settings.get("body"):
        raise SystemExit(f"{where} needs bodies, body, or both: the board each meeting is of.")
    if not isinstance(settings.get("fallback", False), bool):
        raise SystemExit(f"{where}: fallback must be true or false.")
    for key in ("exclude_pattern", "agenda_pattern", "not_agenda_pattern"):
        if key in settings:
            try:
                re.compile(settings[key])
            except (re.error, TypeError) as e:
                raise SystemExit(f"{where}: {key} isn't a regular expression ({e}).") from None


def posted_stamp(posted: str) -> str:
    """'2026-10-16T10:14' -> '202610161014', for a document's id."""
    return re.sub(r"\D", "", posted)[:12]
