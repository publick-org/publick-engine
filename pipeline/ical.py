"""Parser for an iCalendar feed (.ics), as a school district's website publishes its calendar.

Beverly Public Schools' website (on Edlio) publishes its district calendar at
/apps/events/ical/?id=0, school holidays and sports alongside the School
Committee's meetings: "Regular School Committee Meeting-BMS Library",
"Committee of the Whole Meeting", "Policy Subcommittee Meeting-BMS Library".
Each event has an id (UID), a start (DTSTART, local time or a whole day), a
title (SUMMARY) and sometimes a place (LOCATION) and a page (URL). Lines are
folded at 75 characters and commas escaped, as the standard has it.

A Google Calendar feed (Winooski School District's) has a board's regular
meetings as one repeating event: a start, a rule (RRULE,
"FREQ=MONTHLY;BYDAY=2WE;UNTIL=..."), the dates left out (EXDATE), and an event
of its own for each meeting changed from the rule (RECURRENCE-ID, the date it
replaces). Each repeating event is read as its meetings, up to `until`: one a
date the rule gives, less those left out, with each changed meeting in place
of the one it replaces. Each has the event's UID with the date it has under the
rule ("...@google.com#20261014"), so a meeting keeps its id when it's changed
or moved. A time in UTC ("20260616T140000Z") is the town's local time; a time
with a TZID is that zone's, a time with neither is local already.
A meeting's id is its event's UID: the number a numbered UID starts with
(Beverly's "48810607@www.beverlyschools.org#20261125"), or the whole UID. A
feed that gives its events a new UID each time it's read (Westbrook School
Department's, on Apptegy) sets [ical_meetings] uid_changes, and its meetings'
ids are their dates and boards (dated_id).

An event can link its meeting's agenda and minutes (event_documents): as an attachment (ATTACH,
named by its FILENAME: Montpelier Roxbury Public Schools' Google Calendar attaches each meeting's
agenda as a Google Doc, "12-16-2026 MRPS School Board Meeting Agenda") or as a link in its
description (Beverly's: <a href="https://drive.google.com/file/d/...">2026 11 18 Agenda</a>; the
Stamford Board of Representatives' "Agenda", a PDF, replaced by "Minutes" and "Video" once the
meeting is held). A link is the agenda when its name says agenda, the minutes when it says
minutes, and neither when it says both or names a recording, a transcript or a video
(Winooski's calendar attaches its meetings' Google Meet recordings and transcripts), or isn't a
file that can be saved (finalsite.is_document: a PDF, a Google Doc or a Drive file).
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr

from pipeline import finalsite
from pipeline.civicplus import clean_text, status_of, without_status
from pipeline.meeting_names import abbreviated, abbreviations, find_board, name_words, singular, words

SOURCE = "ical"
# How far a repeating event with no end is read when the caller gives no `until`.
OPEN_ENDED_YEARS = 2
# A Google Calendar event's UID, its "_R<date>" naming a series split from an earlier one
# ("1o4b4qef9ngoopgpl46l5qghmc_R20260311T220000@google.com"), and an occurrence's "#<date>".
GOOGLE_UID = re.compile(r"([\w-]+?)(?:_R\d{8}T\d{6})?@google\.com(?:#(\d{8}))?")


def unescape(value: str) -> str:
    return re.sub(r"\\([\\,;nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), value).strip()


def properties(block: str) -> list[tuple[str, dict, str]]:
    """Each line of an event: its name, its parameters ("TZID", "VALUE"), and its raw value."""
    found = []
    for line in block.splitlines():
        head, _, value = line.partition(":")
        name, *params = head.split(";")
        found.append((name.upper(), dict(p.partition("=")[::2] for p in params), value.strip()))
    return found


def when(value: str, params: dict) -> datetime | date | None:
    """A DTSTART, RECURRENCE-ID or EXDATE value: a date for a whole day; a time aware of its zone when it's
    UTC ("Z") or names a zone (TZID) Python knows; otherwise a local time, naive."""
    found = re.fullmatch(r"(\d{8})(?:T(\d{6})(Z?))?", value)
    if not found:
        return None
    if not found.group(2):
        return datetime.strptime(found.group(1), "%Y%m%d").date()
    moment = datetime.strptime(found.group(1) + found.group(2), "%Y%m%d%H%M%S")
    if found.group(3):
        return moment.replace(tzinfo=timezone.utc)
    try:
        return moment.replace(tzinfo=ZoneInfo(params["TZID"])) if params.get("TZID") else moment
    except (ZoneInfoNotFoundError, ValueError):
        return moment


def instant(moment: datetime | date) -> datetime | date:
    """A value to compare an occurrence with an EXDATE or a RECURRENCE-ID, whatever zone each is written in."""
    return moment.astimezone(timezone.utc) if isinstance(moment, datetime) and moment.tzinfo else moment


def local(moment: datetime | date, tz: tzinfo | None) -> tuple[str, str | None]:
    """(date, "HH:MM" or None) in the town's time zone."""
    if not isinstance(moment, datetime):
        return moment.isoformat(), None
    if moment.tzinfo and tz:
        moment = moment.astimezone(tz)
    return moment.date().isoformat(), moment.strftime("%H:%M")


def occurrences(rule: str, start: datetime | date, until: date) -> list[datetime | date]:
    """The starts a repeating event's RRULE gives, from its first to `until` (inclusive), in its own zone."""
    if isinstance(start, datetime):
        first = start
        if not start.tzinfo:
            rule = re.sub(r"(UNTIL=\d{8}T\d{6})Z", r"\1", rule)   # a local start's end is local too
    else:
        first = datetime.combine(start, datetime.min.time())
        rule = re.sub(r"(UNTIL=\d{8})T\d{6}Z?", r"\1", rule)
    last = datetime.combine(until, datetime.max.time()).replace(tzinfo=first.tzinfo)
    found = rrulestr(rule, dtstart=first).between(first, last, inc=True)
    return found if isinstance(start, datetime) else [d.date() for d in found]


def parse_events(content: str, until: date | None = None, tz: tzinfo | None = None) -> list[dict]:
    """Every event: its uid, start date and time, title, place and page, and whether it's cancelled. A
    repeating event is each of its meetings to `until` (by default OPEN_ENDED_YEARS after its first, where
    its rule doesn't end), each marked `recurring`. Times in UTC are given in `tz`."""
    text = re.sub(r"\r?\n[ \t]", "", content)
    events, rules, changed = [], [], {}
    for block in re.findall(r"BEGIN:VEVENT\r?\n(.*?)END:VEVENT", text, re.S):
        props = properties(block)
        fields, params = {}, {}
        for name, param, value in props:
            fields.setdefault(name, unescape(value))
            params.setdefault(name, param)
        start = when(fields.get("DTSTART", ""), params.get("DTSTART", {}))
        if start is None or not fields.get("UID"):
            continue
        day, time = local(start, tz)
        event = {
            "uid": fields["UID"], "date": day, "start_time": time,
            "title": fields.get("SUMMARY", ""), "location": fields.get("LOCATION", ""), "url": fields.get("URL") or None,
            "cancelled": fields.get("STATUS", "").upper() == "CANCELLED",
            "links": attachments(block) + description_links(fields.get("DESCRIPTION", "")),
        }
        replaces = when(fields.get("RECURRENCE-ID", ""), params.get("RECURRENCE-ID", {}))
        if replaces is not None:
            # One meeting of a repeating event, changed: it takes the place of the one on its old date.
            changed[(fields["UID"], instant(replaces))] = {
                **event, "uid": f"{fields['UID']}#{local(replaces, tz)[0].replace('-', '')}", "recurring": True}
        elif fields.get("RRULE"):
            left_out = {instant(w) for name, param, value in props if name == "EXDATE"
                        for v in value.split(",") if (w := when(v, param)) is not None}
            rules.append((event, fields["RRULE"], start, left_out))
        else:
            events.append(event)
    for event, rule, start, left_out in rules:
        first = start.date() if isinstance(start, datetime) else start
        last = until or first + timedelta(days=366 * OPEN_ENDED_YEARS)
        try:
            starts = occurrences(rule, start, last)
        except (ValueError, TypeError):
            starts = [start]   # a rule that can't be read: its first meeting only
        for moment in starts:
            if instant(moment) in left_out or (event["uid"], instant(moment)) in changed:
                continue
            day, time = local(moment, tz)
            events.append({**event, "uid": f"{event['uid']}#{day.replace('-', '')}", "date": day, "start_time": time,
                           "recurring": True})
    events += changed.values()
    return events


# An attachment's line: its parameters (a FILENAME with a colon in it is quoted: "... 2026/09/09 17:30 EDT -
# Recording") and its address.
ATTACH_LINE = re.compile(r'^ATTACH((?:;[^=;:]+=(?:"[^"]*"|[^;:"]*))*):(.+)$', re.I | re.M)
ATTACH_PARAM = re.compile(r';([^=;:]+)=("[^"]*"|[^;:"]*)')
# A link in an event's description: <a href="...">its name</a>.
ANCHOR = re.compile(r"""<a\s[^>]*?href\s*=\s*["']\s*([^"'\s]+)\s*["'][^>]*>(.*?)</a\s*>""", re.I | re.S)
AGENDA = re.compile(r"\bagendas?\b", re.I)
MINUTES = re.compile(r"\bminutes\b", re.I)
# A link that's none of a meeting's documents, whatever else its name says.
NOT_A_DOCUMENT = re.compile(r"\b(?:recordings?|transcripts?|videos?)\b", re.I)
GOOGLE_DOC_TYPE = "application/vnd.google-apps.document"


def attachments(block: str) -> list[dict]:
    """An event's attachments (ATTACH with an address), as {"url", "name" (its FILENAME), "type" (its FMTTYPE)}. A
    Google Doc attached by its Drive address ("drive.google.com/open?id=<id>", FMTTYPE a Google document) is given
    by the Doc's own, which exports as a PDF."""
    found = []
    for head, value in ATTACH_LINE.findall(block):
        params = {k.upper(): v.strip('"') for k, v in ATTACH_PARAM.findall(head)}
        url = value.strip()
        if not re.match(r"https?://", url):
            continue
        key = finalsite.file_key(url)
        if params.get("FMTTYPE", "").lower() == GOOGLE_DOC_TYPE and key and not finalsite.is_google_doc(url):
            url = f"https://docs.google.com/document/d/{key}/edit"
        found.append({"url": url, "name": params.get("FILENAME", ""), "type": params.get("FMTTYPE", "").lower()})
    return found


def description_links(description: str) -> list[dict]:
    """The links in an event's description (HTML, as Google Calendar keeps it), as {"url", "name" (its text)}."""
    return [{"url": url, "name": clean_text(re.sub(r"<[^>]+>", " ", text)), "type": ""}
            for url, text in ANCHOR.findall(description) if re.match(r"https?://", url)]


def event_documents(event: dict) -> dict:
    """The agenda and minutes an event links (module docstring), as the meeting's agenda_url and agenda_id (for
    fetch_meetings.fetch_agenda) and minutes_url; only those it links, so a link the calendar takes down later (an
    agenda replaced by the minutes) leaves what the meeting has."""
    found = {}
    for kind, pattern, other in (("agenda", AGENDA, MINUTES), ("minutes", MINUTES, AGENDA)):
        link = next((x for x in event.get("links", [])
                     if pattern.search(x["name"]) and not other.search(x["name"])
                     and not NOT_A_DOCUMENT.search(x["name"])
                     and not x["type"].startswith(("image/", "video/", "audio/"))
                     and finalsite.is_document(x["url"])), None)
        if link:
            found[f"{kind}_url"] = link["url"]
            if kind == "agenda":
                key = finalsite.file_key(link["url"]) or hashlib.sha256(link["url"].encode()).hexdigest()[:16]
                found["agenda_id"] = f"{SOURCE}-{key}"
    return found


# A UID that's a number, alone or with more numbers, a host or a date after it: Beverly's (Edlio)
# "48810607@www.beverlyschools.org#20261125", Somerville's "934-1793646000-1793646000@www.somerville.k12.ma.us".
NUMBERED = re.compile(r"(\d+)(?:-\d+)*(?:[@#]|$)")


def event_id(event: dict) -> str:
    """A meeting's id from its event's UID: its number, for a UID NUMBERED, else the whole UID (Westbrook's
    Apptegy feed: "2319c3cf-cdd4-48cd-89f7-e7d35837163c"), so two events whose UIDs merely start with the same
    digits are two meetings. Edlio's ("54210334@www.beverlyschools.org#20261014") and The Events
    Calendar's ("934-1793646000-1793646000@www.somerville.k12.ma.us") start with the event's number; a Google
    Calendar event's is its id, without the "_R<date>" of a series split from another, with the date of a
    repeating event's meeting ("1o4b4qef9ngoopgpl46l5qghmc-20261014"). Another repeating event's meeting is its
    number, or UID, and its date."""
    uid = event["uid"]
    google = GOOGLE_UID.fullmatch(uid)
    if google:
        return "-".join(g for g in google.groups() if g)
    base = uid.split("#")[0] if event.get("recurring") else uid
    number = NUMBERED.match(base)
    occurrence = re.search(r"#(\d{8})$", uid) if event.get("recurring") else None
    return (number.group(1) if number else base) + (f"-{occurrence.group(1)}" if occurrence else "")


def meeting_id(uid: str) -> str:
    """The id of the meeting a single (not repeating) event with this UID is: event_id's, with the source."""
    return f"{SOURCE}-{event_id({'uid': uid})}"

def dated_id(date: str, body: str, start_time: str | None = None) -> str:
    """A meeting's id from its date and board (and its time, for a board's second meeting that day),
    for a feed that gives its events a new UID each time it's read ([ical_meetings] uid_changes):
    Westbrook School Department's (Apptegy) gives its "Policy Committee Meeting" of January 27, 2027
    a new random UUID with every request."""
    slug = "-".join(re.findall(r"[a-z0-9]+", body.lower()))
    return f"{SOURCE}-{date}-{slug}" + (f"-{start_time.replace(':', '')}" if start_time else "")


DATED = re.compile(rf"{SOURCE}-\d{{4}}-\d{{2}}-\d{{2}}-")


# What isn't a meeting of a body, whichever body it names: a non-meeting (New Hampshire's word, RSA 91-A:2, I,
# for a board's consultation with legal counsel or on negotiations: "Non-Meeting of the Board of School
# Committee - Meeting with Legal Counsel") and members' office hours ("School Committee Office Hours").
NOT_A_MEETING = re.compile(r"\bnon[\s-]*meetings?\b|\boffice hours\b", re.I)
# A title that reads like some body's meeting: one that names none of a calendar's is reported (unmatched).
MEETING_LIKE = re.compile(r"\b(?:meetings?|hearings?|sessions?|committees?|subcommittees?|boards?|commissions?)\b",
                          re.I)


def names_board(title: str, board: str) -> bool:
    """Whether a title names the calendar's board: in full, without "Board of" in front ("School
    Committee" for the Board of School Committee), or by its letters ("BOSC"); or a joint meeting
    ("Joint Meeting with City Council"), which on a board's calendar is the board's with another."""
    text = words(title)
    short = re.sub(r"^board of ", "", board.strip(), flags=re.I)
    return (any(words(name) in text for name in (board, short)) or bool(abbreviations(board) & abbreviated(title))
            or (" joint " in text and " meeting " in text))


def body_for(title: str, bodies: dict, board: str | None = None, committees: list[str] = ()) -> str | None:
    """The board an event's title is a meeting of, or None for an event that isn't one.

    `bodies` maps names in titles to boards, the longest found winning; one mapped to "" is left out.
    A calendar with a `board` and its `committees` (as the site names them) needs it only for a name
    neither rule below reads ("Ed Programs" for the Educational Programs Committee). A title is:
      - no meeting, if it says it isn't one (NOT_A_MEETING);
      - a committee's meeting, if it has each word of the committee's name that the board's name and
        NAME_FILLER don't ("Finance & Facilities Meeting" for the School Committee Finance and Facilities
        Subcommittee), or its letters ("COTW", the School Committee of the Whole); of two, the one
        named by more words;
      - otherwise the board's, if it names the board (names_board)."""
    if NOT_A_MEETING.search(title):
        return None
    named = find_board(title, [], bodies)
    if named is not None or not board:
        return named or None
    found = {singular(w) for w in words(title).split()}
    letters = abbreviated(title)
    own = name_words(board)
    matched = []
    for committee in committees:
        distinct = name_words(committee) - own
        if (distinct and distinct <= found) or abbreviations(committee) & letters:
            matched.append((len(distinct), committee))
    if matched:
        return max(matched)[1]
    return board if names_board(title, board) else None


def to_meeting(event: dict, bodies: dict, board: str | None = None, committees: list[str] = ()) -> dict | None:
    """An event as a meeting record for pipeline.fetch_meetings, if its title is a meeting of a board
    (body_for), or None."""
    body = body_for(event["title"], bodies, board, committees)
    if not body:
        return None
    title = clean_text(event["title"])
    special = " special " in words(without_status(title)).replace(words(body), " ")
    return {
        "id": f"{SOURCE}-{event_id(event)}",
        "source": SOURCE,
        "source_url": event["url"],
        "date": event["date"],
        "start_time": event["start_time"],
        "end_time": None,
        "body": body,
        "title": f"{body} {'Special Meeting' if special else 'Meeting'}",
        "posted_title": event["title"],
        "location_name": event["location"],
        "status": "cancelled" if event["cancelled"] else status_of(title),
        "special": special,
        **event_documents(event),
    }


def check(config: dict) -> None:
    """A town's [ical_meetings] table, checked when its config is loaded."""
    settings = config.get("ical_meetings")
    if settings is None:
        return
    where = f"[ical_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("ical_url", "page_url", "source_name", "since") if not settings.get(key)]
    if not settings.get("board") and not settings.get("bodies"):
        missing.append("board")
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the calendar feed, the page it's on, who keeps it, "
                         "the first meeting date to collect, and the board whose meetings it lists.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-07-01".')
    if not isinstance(settings.get("uid_changes", False), bool):
        raise SystemExit(f"{where}: uid_changes must be true or false.")
    if not isinstance(settings.get("board", ""), str):
        raise SystemExit(f"{where}: board must be the board's name, like \"School Committee\".")
    committees = settings.get("committees", [])
    if not isinstance(committees, list) or not all(isinstance(c, str) and c.strip() for c in committees):
        raise SystemExit(f"{where}: committees must be a list of the board's committees' names, like "
                         '["School Committee Policy Subcommittee"].')
    if committees and not settings.get("board"):
        raise SystemExit(f"{where}: committees needs board, the board they're committees of.")
    if not isinstance(settings.get("bodies", {}), dict):
        raise SystemExit(f'{where}: bodies must map names in event titles to board names, like '
                         '"Committee of the Whole" = "School Committee of the Whole".')
