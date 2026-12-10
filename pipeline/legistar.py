"""Parsers for Legistar, the legislative system some city councils post their agendas and minutes in.

Somerville posts its City Council and the council's standing committees there.
Legistar's public web API (`webapi.legistar.com/v1/<client>`, OData) lists each meeting with its body, date, time, place,
and the agenda and minutes files the system makes from the clerk's records, up to
1,000 meetings to a request.

Dates come as local midnight ("2026-10-08T00:00:00") and times as text ("7:00 PM").
The clerk's comment on a meeting says what its name doesn't: "Cancelled", "Special
Meeting", "Joint meeting with the Planning Board", or the online meeting's link.

A revised agenda or the minutes once adopted are published again, often at the same
address; each file's id names its publication time, so a new publication is a new
file and the change is recorded.

A city's API can be asked with a token (`?token=`), which the city's Legistar can issue for reading its public
data. The network keeps every city's in one secret, LEGISTAR_TOKENS: a JSON object by client name
(`{"somervillema": "..."}`), given to the meetings step alone (pipeline/update.py). A client with no token there
is asked without one, as before. A token is a key: it's never written into a record, a log or an error
(without_token()).
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from urllib.parse import quote, urlsplit

from pipeline.civicplus import status_of, without_status
from pipeline.meeting_names import parse_name

API = "https://webapi.legistar.com/v1"
# The most the API returns to a request.
PAGE = 1000
# Characters an OData query keeps as they are.
SAFE = "$=&',"
# The network's tokens for the Web API, a JSON object by client name (the module's docstring).
TOKENS_ENV = "LEGISTAR_TOKENS"


def api_url(client: str) -> str:
    """The city's API, by its Legistar client name ("somervillema")."""
    return f"{API}/{client}"


def site_url(client: str) -> str:
    """The city's public Legistar site, where each meeting has its page."""
    return f"https://{client}.legistar.com/Calendar.aspx"


def token(client: str | None) -> str | None:
    """The client's Web API token from LEGISTAR_TOKENS, or None: when it isn't set, isn't a JSON object, or has
    none for this client. Client names match whatever their case. Under GitHub Actions the token is masked in the
    job's log before it's returned (the secret's whole value is masked, not each token in it); a value that isn't a
    JSON object is warned of once, without the value."""
    raw = os.environ.get(TOKENS_ENV, "").strip()
    if not raw or not client:
        return None
    try:
        tokens = json.loads(raw)
    except ValueError:
        tokens = None
    if not isinstance(tokens, dict):
        _warn_once(f"{TOKENS_ENV} is set but isn't a JSON object of tokens by Legistar client name; "
                   "every city is asked without a token")
        return None
    wanted = client.strip().lower()
    value = next((v for k, v in tokens.items() if isinstance(k, str) and k.strip().lower() == wanted), None)
    value = value.strip() or None if isinstance(value, str) else None
    if value and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{value}", flush=True)
    return value


_WARNED: set[str] = set()


def _warn_once(message: str) -> None:
    """A warning in the job's log (a GitHub Actions annotation), once a process."""
    if message not in _WARNED:
        _WARNED.add(message)
        print(f"::warning::{message}", flush=True)


def for_api(api: str, key: str | None) -> str | None:
    """The token, only when the API asked is Legistar's own (API's host): never sent to another host a town's
    `api_url` names."""
    return key if key and urlsplit(api).hostname == urlsplit(API).hostname else None


def events_url(api: str, since: date, skip: int = 0, key: str | None = None) -> str:
    """A page of meetings on or after a date, oldest first; with key, asked with that token."""
    query = f"$filter=EventDate ge datetime'{since.isoformat()}'&$orderby=EventDate,EventId&$top={PAGE}"
    if skip:
        query += f"&$skip={skip}"
    url = f"{api.rstrip('/')}/events?{quote(query, safe=SAFE)}"
    return f"{url}&token={quote(key, safe='')}" if key else url


def without_token(text: str, key: str | None) -> str:
    """Text (an error, which may quote the address asked) with the token taken out, as it was sent and as given."""
    if not key:
        return text
    for form in {quote(key, safe=""), key}:
        text = text.replace(form, "[token]")
    return text


def clock(text: str | None) -> str | None:
    """'6:00 PM' -> '18:00'; None when no time is given."""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*([AaPp])\.?[Mm]\.?\s*", text or "")
    if not match:
        return None
    hour, minute, half = int(match[1]) % 12, match[2], match[3].lower()
    return f"{hour + (12 if half == 'p' else 0):02d}:{minute}"


def stamp(published: str | None) -> str:
    """A publication time as digits ('2026-10-25T15:07:06.407' -> '20261025150706'), for a file's id."""
    try:
        return datetime.fromisoformat(published).strftime("%Y%m%d%H%M%S") if published else ""
    except ValueError:
        return re.sub(r"\D", "", published or "")[:14]


def documents(event: dict) -> dict:
    """The agenda and minutes a meeting has published, as fields for its meeting record."""
    found = {}
    for kind, field in (("agenda", "Agenda"), ("minutes", "Minutes")):
        url = event.get(f"Event{field}File")
        if url:
            when = stamp(event.get(f"Event{field}LastPublishedUTC"))
            found[f"{kind}_id"] = f"legistar-{event['EventId']}-{kind}" + (f"-{when}" if when else "")
            found[f"{kind}_url"] = url
    return found


def parse_events(data: list[dict], boards: list[str] | None = None, aliases: dict | None = None,
                 with_documents: bool = True) -> list[dict]:
    """One page of the events API as meeting records. With with_documents, each record also
    names its agenda and minutes files, for a town that collects them."""
    events = []
    for e in data:
        day = (e.get("EventDate") or "")[:10]
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        name = (e.get("EventBodyName") or "").strip()
        if not name:
            continue
        # The comment can be a link to the online meeting, a note, or both.
        comment = re.sub(r"\s+", " ", e.get("EventComment") or "").strip()
        link = re.search(r"https?://\S+", comment)
        note = (comment[:link.start()] + comment[link.end():]).strip() if link else comment
        # The comment's status ("Cancelled") is the meeting's; what else it says is part of its name.
        status = status_of(note) if note else "scheduled"
        rest = re.sub(r"^[\s,;:\-–]+|[\s,;:\-–]+$", "", without_status(note)) if note else ""
        event = {
            "id": f"legistar-{e['EventId']}",
            "source": "legistar",
            "source_url": e.get("EventInSiteURL") or None,
            "date": day,
            "start_time": clock(e.get("EventTime")),
            "end_time": None,
            "location_name": (e.get("EventLocation") or "").strip(),
            "address": "",
            "documents_url": (e.get("EventInSiteURL") or None)
            if e.get("EventAgendaFile") or e.get("EventMinutesFile") else None,
        }
        # The board is the body's own name; the comment only adds to the title.
        parsed = parse_name(name, boards, aliases)
        event.update(parsed)
        if rest:
            event["title"] = f"{parsed['title']} - {rest}"
            event["special"] = parsed["special"] or bool(re.search(r"\bspecial\b", rest, re.I))
        if status != "scheduled":
            event["status"] = status
        if link:
            event["remote_url"] = link.group().rstrip(".,;)")
        if with_documents:
            event.update(documents(e))
        events.append(event)
    return events
