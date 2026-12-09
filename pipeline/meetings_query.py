"""Questions about the network's meetings, answered from the files each town's site already publishes.

Every site publishes its meetings as /data/meetings.json (the open-data export, format `publick-meetings`,
written by build_site.meetings_export() and documented on its Data page) and its decisions as
/meetings/data/decisions.csv. This module reads those files and answers from them: the towns covered,
a town's upcoming meetings, a search of its meetings, one meeting whole, and a search of decisions
in one town, one state, or every town. It makes no model calls; what's said about a meeting is what
its pages say, with the links they give.

Where the files come from is behind one small interface, Reader: towns() and read(). SiteReader reads
the live sites over HTTPS, listing the towns from the network's sitemap index (publick.org/sitemap.xml,
which lists every live town from its first build), so no list of towns is kept here. Another reader
(the sites' bucket, say) only has to give the same two methods.

A Scope narrows every answer to one town or one state: a server for gloucester-ma answers only about
Gloucester, one for "ma" only about Massachusetts's towns. scope_for_request() reads the scope from a
request's address (gloucester-ma.publick.org/mcp, publick.org/mcp/ma), so it comes from the town list
and the address, never from a list typed here.

Searching decisions across many towns reads each town's decisions.csv (about 200 KB for a town with a
year of minutes). SiteReader reads them in parallel and keeps them for a while, and refuses a search
over more than MAX_TOWNS_PER_SEARCH towns at once; a reader with one index of every town's decisions
can answer any scope by giving decisions_for() itself.
"""

from __future__ import annotations

import csv
import io
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Protocol
from urllib.parse import urlparse

import requests

NETWORK = "https://publick.org"
USER_AGENT = "Publick meetings query (+https://publick.org)"

MEETINGS_PATH = "/data/meetings.json"
DECISIONS_PATH = "/meetings/data/decisions.csv"
EXPORT_FORMAT = "publick-meetings"
EXPORT_VERSIONS = {1}

# A town's site is <town>-<state>.publick.org: the town's name in lowercase words joined by hyphens,
# then its state's two-letter code.
TOWN_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*-[a-z]{2}$")
STATE_CODE = re.compile(r"^[a-z]{2}$")

# How many towns one search of decisions may read file by file. Past this, the question has to name a
# state or a town; a reader with one index of every town's decisions has no such limit.
MAX_TOWNS_PER_SEARCH = 100

SUMMARY_NOTE = ("Written by a language model from the document linked beside it, which is the record. "
                "Quote and cite the document, not the summary.")


class QueryError(ValueError):
    """A question that can't be answered as asked, with what to change. Its message is meant for the
    person or the model that asked."""


@dataclass(frozen=True)
class Town:
    slug: str
    site: str

    @property
    def state(self) -> str:
        return self.slug[-2:]


def town_from_site(url: str, network_host: str) -> Town | None:
    """The town whose site is at url (https://gloucester-ma.publick.org/...), or None for any other
    address."""
    host = (urlparse(url).hostname or "").lower()
    suffix = "." + network_host
    if not host.endswith(suffix):
        return None
    slug = host[: -len(suffix)]
    if not TOWN_SLUG.match(slug):
        return None
    return Town(slug=slug, site=f"https://{host}/")


@dataclass(frozen=True)
class Scope:
    """Which towns a server answers about: one town, one state's towns, or every town."""
    town: str | None = None
    state: str | None = None

    def __post_init__(self):
        if self.town and not TOWN_SLUG.match(self.town):
            raise QueryError(f"{self.town!r} isn't a town's name as its site gives it, such as gloucester-ma.")
        if self.state and not STATE_CODE.match(self.state):
            raise QueryError(f"{self.state!r} isn't a state's two-letter code, such as ma.")
        if self.town and self.state and self.town[-2:] != self.state:
            raise QueryError(f"{self.town} isn't in {self.state.upper()}.")

    def allows(self, slug: str) -> bool:
        if self.town:
            return slug == self.town
        if self.state:
            return slug[-2:] == self.state
        return True

    def describe(self) -> str:
        if self.town:
            return f"the town {self.town}"
        if self.state:
            return f"the towns in {self.state.upper()}"
        return "every town Publick covers"


def scope_for_request(host: str, path: str, network_host: str = "publick.org") -> Scope:
    """The scope a request's address asks for: a town's own host (gloucester-ma.publick.org/mcp) is
    that town, the network's host with a state (publick.org/mcp/ma) that state, and the network's
    host alone (publick.org/mcp) every town."""
    host = (host or "").split(":")[0].lower()
    parts = [p for p in (path or "").lower().split("/") if p]
    if parts[:1] == ["mcp"]:
        parts = parts[1:]
    if host == network_host or host == "www." + network_host:
        if not parts:
            return Scope()
        if len(parts) == 1 and STATE_CODE.match(parts[0]):
            return Scope(state=parts[0])
        if len(parts) == 1 and TOWN_SLUG.match(parts[0]):
            return Scope(town=parts[0])
        raise QueryError(f"No scope at {path}: use /mcp, /mcp/<state> or /mcp/<town>.")
    town = town_from_site(f"https://{host}/", network_host)
    if town is None or parts:
        raise QueryError(f"No scope at {host}{path}.")
    return Scope(town=town.slug)


class Reader(Protocol):
    def towns(self) -> list[Town]: ...
    def read(self, town: Town, path: str) -> bytes: ...


class _Cache:
    """The last few files read, each kept for ttl seconds."""

    def __init__(self, ttl: float, size: int):
        self.ttl = ttl
        self.size = size
        self._items: OrderedDict[str, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            item = self._items.get(key)
            if item is None or time.monotonic() - item[0] > self.ttl:
                return None
            self._items.move_to_end(key)
            return item[1]

    def put(self, key: str, value) -> None:
        with self._lock:
            self._items[key] = (time.monotonic(), value)
            self._items.move_to_end(key)
            while len(self._items) > self.size:
                self._items.popitem(last=False)


class SiteReader:
    """Reads the towns' published files from their sites, and the town list from the network's
    sitemap index."""

    def __init__(self, network: str = NETWORK, ttl: float = 600, cache_size: int = 256,
                 session: requests.Session | None = None, timeout: float = 30):
        self.network = network.rstrip("/")
        self.network_host = urlparse(self.network).hostname or ""
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self.timeout = timeout
        self._cache = _Cache(ttl, cache_size)

    def _get(self, url: str) -> bytes:
        cached = self._cache.get(url)
        if cached is not None:
            return cached
        response = self.session.get(url, timeout=self.timeout)
        if response.status_code == 404:
            raise FileNotFoundError(url)
        response.raise_for_status()
        self._cache.put(url, response.content)
        return response.content

    def towns(self) -> list[Town]:
        root = ET.fromstring(self._get(self.network + "/sitemap.xml"))
        found = {}
        for loc in root.iter():
            if loc.tag.endswith("loc") and loc.text:
                town = town_from_site(loc.text.strip(), self.network_host)
                if town:
                    found[town.slug] = town
        return sorted(found.values(), key=lambda t: t.slug)

    def read(self, town: Town, path: str) -> bytes:
        return self._get(town.site.rstrip("/") + path)


class Meetings:
    """The questions, over a Reader, within a Scope."""

    def __init__(self, reader: Reader, scope: Scope = Scope(), today: date | None = None):
        self.reader = reader
        self.scope = scope
        self._today = today

    # The towns.

    def towns(self, state: str | None = None) -> list[Town]:
        state = (state or "").strip().lower() or None
        if state and not STATE_CODE.match(state):
            raise QueryError(f"{state!r} isn't a state's two-letter code, such as ma.")
        scope_state = self.scope.state or (self.scope.town or "")[-2:] or None
        if state and scope_state and state != scope_state:
            raise QueryError(f"This server answers only about {self.scope.describe()}.")
        return [t for t in self.reader.towns()
                if self.scope.allows(t.slug) and (state is None or t.state == state)]

    def town(self, slug: str | None) -> Town:
        slug = (slug or self.scope.town or "").strip().lower()
        if not slug:
            raise QueryError("Name a town, as its site gives it (gloucester-ma); list_towns gives them all.")
        if not self.scope.allows(slug):
            raise QueryError(f"This server answers only about {self.scope.describe()}.")
        for town in self.reader.towns():
            if town.slug == slug:
                return town
        raise QueryError(f"No town {slug!r}. list_towns gives the towns covered, such as gloucester-ma.")

    def list_towns(self, state: str | None = None) -> list[dict]:
        return [{"town": t.slug, "state": t.state.upper(), "site": t.site,
                 "meetings_data": t.site + MEETINGS_PATH.lstrip("/")} for t in self.towns(state)]

    # One town's meetings.

    def export(self, town: Town) -> dict:
        try:
            data = json.loads(self.reader.read(town, MEETINGS_PATH))
        except FileNotFoundError:
            raise QueryError(f"{town.slug}'s site doesn't publish its meetings as data yet.") from None
        if data.get("format") != EXPORT_FORMAT or data.get("version") not in EXPORT_VERSIONS:
            raise QueryError(f"{town.slug}'s meetings data is in a format this server doesn't read "
                             f"({data.get('format')} version {data.get('version')}).")
        return data

    def today(self, export: dict) -> date:
        """The town's own date: the export's build time carries its offset from UTC."""
        if self._today:
            return self._today
        try:
            built = datetime.fromisoformat(export["built_at"])
        except (KeyError, TypeError, ValueError):
            return date.today()
        return datetime.now(built.tzinfo).date()

    def upcoming(self, town: str | None, days: int = 14) -> dict:
        days = max(1, min(int(days), 90))
        place = self.town(town)
        export = self.export(place)
        start = self.today(export)
        end = start + timedelta(days=days)
        meetings = [m for m in export.get("meetings", [])
                    if start.isoformat() <= (m.get("date") or "") <= end.isoformat()]
        meetings.sort(key=lambda m: (m.get("date") or "", m.get("start_time") or "", m.get("board") or ""))
        return {**_about(export), "from": start.isoformat(), "to": end.isoformat(),
                "meetings": [_brief(m) for m in meetings]}

    def search_meetings(self, town: str | None, text: str | None = None, board: str | None = None,
                        date_from: str | None = None, date_to: str | None = None, limit: int = 20) -> dict:
        place = self.town(town)
        export = self.export(place)
        start, end = _date(date_from, "date_from"), _date(date_to, "date_to")
        words = _words(text)
        board_words = _words(board)
        found = []
        for m in export.get("meetings", []):
            day = m.get("date") or ""
            if (start and day < start) or (end and day > end):
                continue
            if board_words and not _has_all(board_words, m.get("board"), m.get("title")):
                continue
            if words and not _has_all(words, *_meeting_text(m)):
                continue
            found.append(m)
        found.sort(key=lambda m: (m.get("date") or "", m.get("start_time") or ""), reverse=True)
        limit = max(1, min(int(limit), 100))
        return {**_about(export), "count": len(found), "meetings": [_brief(m) for m in found[:limit]]}

    def get_meeting(self, town: str | None, meeting: str) -> dict:
        place = self.town(town)
        export = self.export(place)
        wanted = (meeting or "").strip().rstrip("/")
        for m in export.get("meetings", []):
            if wanted and wanted in (m.get("id"), (m.get("url") or "").rstrip("/"),
                                     (m.get("url") or "").rstrip("/").rsplit("/", 1)[-1]):
                return {**_about(export), "meeting": _whole(m)}
        raise QueryError(f"No meeting {meeting!r} in {place.slug}: give its id or page address, "
                         "as search_meetings or upcoming_meetings give them.")

    # Decisions, across towns.

    def decisions_for(self, towns: list[Town]) -> Iterable[tuple[Town, dict]]:
        if len(towns) > MAX_TOWNS_PER_SEARCH:
            raise QueryError(f"That would search {len(towns)} towns' decisions; name a state or a town.")

        def one(town: Town):
            try:
                text = self.reader.read(town, DECISIONS_PATH).decode("utf-8-sig")
            except FileNotFoundError:
                return town, []
            return town, list(csv.DictReader(io.StringIO(text)))

        with ThreadPoolExecutor(max_workers=8) as pool:
            for town, rows in pool.map(one, towns):
                for row in rows:
                    yield town, row

    def search_decisions(self, text: str, town: str | None = None, state: str | None = None,
                         kind: str | None = None, date_from: str | None = None, date_to: str | None = None,
                         limit: int = 25) -> dict:
        words = _words(text)
        if not words:
            raise QueryError("Give some words to search the decisions for, such as \"short-term rentals\".")
        towns = [self.town(town)] if town else self.towns(state)
        start, end = _date(date_from, "date_from"), _date(date_to, "date_to")
        kind = (kind or "").strip().lower() or None
        found = []
        for place, row in self.decisions_for(towns):
            day = row.get("meeting_date") or ""
            if (start and day < start) or (end and day > end):
                continue
            if kind and (row.get("kind") or "").lower() != kind:
                continue
            if not _has_all(words, row.get("decision"), row.get("board")):
                continue
            found.append({"town": place.slug, "date": day, "board": row.get("board"), "kind": row.get("kind"),
                          "decision": row.get("decision"), "meeting_page": row.get("meeting_url"),
                          "record": row.get("minutes_url") or None, "from": row.get("source") or None,
                          "recording": row.get("recording_url") or None})
        found.sort(key=lambda d: (d["date"], d["town"]), reverse=True)
        limit = max(1, min(int(limit), 100))
        return {"searched": [t.slug for t in towns], "count": len(found), "decisions": found[:limit],
                "note": "Each decision is as a language model read it from the record linked beside it."}


def _date(value: str | None, name: str) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise QueryError(f"{name} should be a date as YYYY-MM-DD, not {value!r}.") from None


def _words(text: str | None) -> list[str]:
    return [w for w in re.split(r"[^\w']+", (text or "").lower()) if w]


def _has_all(words: list[str], *fields) -> bool:
    haystack = " ".join(str(f) for f in fields if f).lower()
    return all(w in haystack for w in words)


def _documents(m: dict) -> list[dict]:
    return [m[k] for k in ("agenda", "minutes") if m.get(k)]


def _meeting_text(m: dict) -> list:
    out = [m.get("board"), m.get("title")]
    for doc in _documents(m):
        s = doc.get("summary") or {}
        out += [s.get("headline"), s.get("summary")]
        out += [d.get("text") for d in s.get("decisions") or []]
        out += [i if isinstance(i, str) else json.dumps(i) for i in s.get("items") or []]
    return out


def _about(export: dict) -> dict:
    town = export.get("town") or {}
    return {"town": {"name": town.get("name"), "state": town.get("state"), "site": town.get("site")},
            "documentation": export.get("documentation"), "license": export.get("license")}


def _brief(m: dict) -> dict:
    """A meeting in a list: when and where, and a link to everything else."""
    out = {k: m.get(k) for k in ("id", "date", "start_time", "board", "title", "status", "special")}
    out["location"] = m.get("location")
    out["remote_url"] = m.get("remote_url")
    out["page"] = m.get("url")
    for kind in ("agenda", "minutes"):
        doc = m.get(kind)
        if doc:
            s = doc.get("summary") or {}
            out[kind] = {"record": doc.get("url"), "saved_copy": doc.get("saved_copy_url"),
                         "headline": s.get("headline")}
    if m.get("correction"):
        out["correction"] = m["correction"]
    return out


def _whole(m: dict) -> dict:
    """A meeting whole, as the export gives it, with each summary labeled for what it is."""
    out = json.loads(json.dumps(m))
    for kind in ("agenda", "minutes"):
        doc = out.get(kind)
        if doc and doc.get("summary"):
            doc["summary"]["note"] = SUMMARY_NOTE
    return out
