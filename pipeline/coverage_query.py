"""What Publick's document archive holds for a state's municipalities, and what it can't hold and why, from the public
coverage files (pipeline/archive_coverage.py) on the documents host, read by the meetings MCP server.

The coverage job (pipeline/coverage_job.py) writes each state's file, coverage/<st>.json (format `publick-coverage`,
coverage_public.schema.json), and a detail file for each municipality with held documents, coverage/<st>/<geoid>.json
(format `publick-coverage-town`: its boards). Both are public, with no keys, so this reads them as any reader would,
with the server's Reader.

An answer is built from the public schema's fields only: each file is cut to archive_coverage's PUBLIC_SCHEMA or
DETAIL_SCHEMA (a field the schema doesn't name is dropped) and checked against it, and a file that doesn't fit is
refused. A state with no file yet is said to have none.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from pipeline import archive_coverage as ac
from pipeline.meetings_query import (FILES, STATE_CODE, TOWN_SLUG, Meetings, QueryError, ReadError, Town,
                                     town_from_site)

COVERAGE_PATH = "coverage"
MAX_LIMIT, DEFAULT_LIMIT = 500, 100
# A name many municipalities share: at most this many are given, and their detail files read this many at a time.
MAX_MATCHES, BOARD_WORKERS = 20, 8

# Each public status, as an answer explains it.
STATUSES = {
    "held": "the archive holds its agendas or minutes",
    "held_scanned": "the archive holds its agendas or minutes, more than half of them scans (their text read by OCR)",
    "blocked": "its site refuses Publick's reader (reason says how), so the archive can't hold its documents",
    "not_online": "it posts no agendas or minutes online that Publick found, on two checks a week or more apart",
    "not_in_archive": "the archive doesn't hold its documents",
}
# Each public reason a source is blocked.
REASONS = {
    "browser_check": "the site answers Publick's reader with a browser check",
    "network_block": "the site, or its network, refuses Publick's reader",
    "robots_disallow": "the site's robots.txt asks Publick's reader not to read it",
    "sign_in_required": "the documents are behind a sign-in",
    "rate_limited": "the site asks Publick's reader to wait, on every check",
}
NOTE = ("From Publick's coverage file for the state, as of its date (as_of). It covers every municipality in the "
        "state, not only Publick's towns: town is the name these tools give one, and null for one they don't cover. "
        "A blocked or not-online status is confirmed by two checks a week or more apart.")


class Coverage:
    """The states' public coverage files, over the meetings server's Reader and within its Scope."""

    def __init__(self, meetings: Meetings, files: str | None = None):
        self.meetings = meetings
        self.reader = meetings.reader
        host = files or getattr(self.reader, "files", None)
        self.files = (host if isinstance(host, str) else FILES).rstrip("/")
        # Each state's file as last parsed, beside the bytes it was parsed from: while the reader keeps those bytes,
        # a state of thousands of municipalities isn't parsed and checked again for each question.
        self._parsed: dict[str, tuple[bytes, dict]] = {}
        self._lock = threading.Lock()

    def _body(self, url: str, what: str) -> bytes | None:
        try:
            return self.reader.fetch(url)
        except FileNotFoundError:
            return None
        except ReadError:
            raise ReadError(f"{what} couldn't be read just now. Try again shortly.") from None

    @staticmethod
    def _json(body: bytes, what: str):
        try:
            return json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise ReadError(f"{what} isn't JSON just now. Try again shortly.") from None

    def state_file(self, state: str) -> dict:
        """A state's public file, cut to the public schema and checked; QueryError where there's none yet."""
        what = f"Publick's coverage file for {state.upper()}"
        body = self._body(f"{self.files}/{COVERAGE_PATH}/{state}.json", what)
        with self._lock:
            kept = self._parsed.get(state)
        if body is not None and kept and kept[0] is body:
            return kept[1]
        data = None if body is None else self._json(body, what)
        if data is None:
            raise QueryError(f"Publick hasn't published its coverage of {state.upper()} yet: there's no coverage "
                             "file for it. list_towns gives the towns these tools cover there.")
        try:
            if not isinstance(data, dict) or data.get("format") != ac.PUBLIC_FORMAT or data.get("version") != ac.VERSION:
                raise ac.PublicSchemaError("not this format")
            doc = ac._pick(ac.PUBLIC_SCHEMA, data)
            ac.validate_public(doc)
        except (ac.PublicSchemaError, AttributeError, TypeError, ValueError, KeyError):
            raise QueryError(f"Publick's coverage file for {state.upper()} is in a format this server doesn't "
                             "read.") from None
        if doc["state"].lower() != state:
            raise QueryError(f"Publick's coverage file for {state.upper()} is in a format this server doesn't read.")
        with self._lock:
            self._parsed[state] = (body, doc)
        return doc

    def boards(self, state: str, geoid: str) -> list[dict] | None:
        """A municipality's boards from its detail file, or None where it has none (or it can't be read)."""
        try:
            body = self._body(f"{self.files}/{COVERAGE_PATH}/{state}/{geoid}.json", "A town's coverage detail")
            data = None if body is None else self._json(body, "A town's coverage detail")
        except ReadError:
            return None
        if (not isinstance(data, dict) or data.get("format") != ac.DETAIL_FORMAT or data.get("version") != ac.VERSION
                or data.get("geoid") != geoid):
            return None
        try:
            doc = ac._pick(ac.DETAIL_SCHEMA, data)
            ac.validate(ac.DETAIL_SCHEMA, doc)
        except (ac.PublicSchemaError, AttributeError, TypeError, ValueError, KeyError):
            return None
        return doc["boards"]

    # The names these tools give.

    def _listed(self, state: str) -> list[Town]:
        if self.meetings.scope.town:
            # A town's server reads only its own files, not the network's town list.
            return [self.meetings.town(None)]
        try:
            return [t for t in self.reader.towns() if t.state == state and self.meetings.scope.allows(t.slug)]
        except (QueryError, OSError):
            return []

    def _names(self, state: str) -> tuple[dict[str, str], dict[str, str]]:
        """The server's towns in the state: by their site's host, and by name."""
        listed = self._listed(state)
        return ({_host(t.site): t.slug for t in listed if t.site}, {t.slug: t.slug for t in listed})

    def _town_name(self, record: dict, hosts: dict[str, str], slugs: dict[str, str]) -> str | None:
        if record.get("site"):
            slug = hosts.get(_host(record["site"]))
            if not slug:
                found = town_from_site(record["site"], self.reader.network_host, self.reader.scheme)
                slug = found.slug if found else None
            return slug if slug in slugs else None
        return record["slug"] if record.get("slug") in slugs else None

    def populations(self, state: str) -> dict[str, int]:
        """The server's towns in the state by their population, from the state's coverage file; none where it has
        none or it can't be read."""
        try:
            doc = self.state_file(state)
        except QueryError:
            return {}
        hosts, slugs = self._names(state)
        named = ((self._town_name(t, hosts, slugs), t["population"]) for t in doc["towns"])
        return {slug: people for slug, people in named if slug}

    # The questions.

    def answer(self, town: str | None = None, state: str | None = None, status: str | None = None,
               offset: int = 0, limit: int = DEFAULT_LIMIT) -> dict:
        town = (town or "").strip() or None
        state = (state or "").strip().lower() or None
        if state and not STATE_CODE.fullmatch(state):
            raise QueryError(f"{state!r} isn't a state's two-letter code, such as ma.")
        scope = self.meetings.scope
        if scope.town and not town:
            town = scope.town
        if scope.state and not state:
            state = scope.state
        if scope.town and town.lower() != scope.town:
            raise QueryError(f"This server answers only about {scope.describe()}.")
        if town and TOWN_SLUG.fullmatch(town.lower()):
            town = town.lower()
            if state and state != town[-2:]:
                raise QueryError(f"{town} isn't in {state.upper()}: give the town or the state.")
            state = town[-2:]
        if not state:
            raise QueryError("Give a state (ma), or a town: as these tools name it (gloucester-ma), or by its name "
                             "with its state (Gloucester, ma).")
        scope_state = scope.state or (scope.town or "")[-2:] or None
        if scope_state and state != scope_state:
            raise QueryError(f"This server answers only about {scope.describe()}.")
        status = (status or "").strip().lower() or None
        if status and status not in ac.PUBLIC_STATUSES:
            raise QueryError(f"status is one of {', '.join(ac.PUBLIC_STATUSES)}, not {status!r}.")
        doc = self.state_file(state)
        hosts, slugs = self._names(state)
        if town:
            return self._town(doc, state, town, hosts, slugs)
        return self._state(doc, state, status, offset, limit, hosts, slugs)

    def _state(self, doc: dict, state: str, status: str | None, offset: int, limit: int,
               hosts: dict[str, str], slugs: dict[str, str]) -> dict:
        if self.meetings.scope.town:
            raise QueryError(f"This server answers only about {self.meetings.scope.describe()}.")
        towns = [t for t in doc["towns"] if status is None or t["status"] == status]
        towns.sort(key=lambda t: (t["name"].lower(), t["geoid"]))
        offset, limit = max(0, int(offset)), max(1, min(int(limit), MAX_LIMIT))
        page = towns[offset:offset + limit]
        return {
            "state": doc["state"], "as_of": doc["generated"], "counts": doc["counts"],
            # The share of the state's residents whose municipality's documents the archive holds, from the counts.
            "residents_held_share": (round(doc["counts"]["population_held"] / doc["counts"]["population"], 3)
                                     if doc["counts"]["population"] else None),
            "statuses": STATUSES, "total": len(towns), "offset": offset,
            "next_offset": offset + limit if offset + limit < len(towns) else None,
            "towns": [{"name": t["name"], "kind": t["kind"], "population": t["population"], "status": t["status"],
                       "town": self._town_name(t, hosts, slugs), "site": t["site"], "geoid": t["geoid"]}
                      for t in page],
            "note": NOTE + " Give town for a municipality's sources and boards."}

    def _town(self, doc: dict, state: str, town: str, hosts: dict[str, str], slugs: dict[str, str]) -> dict:
        wanted = town.lower()
        if TOWN_SLUG.fullmatch(wanted):
            found = [t for t in doc["towns"]
                     if self._town_name(t, hosts, slugs) == wanted or t.get("slug") == wanted]
        else:
            found = [t for t in doc["towns"] if t["name"].lower() == wanted]
        if not found:
            raise QueryError(f"No municipality {town!r} in Publick's coverage of {state.upper()}. Name it as the "
                             "Census does (Gloucester), or as these tools do (gloucester-ma); with state alone, the "
                             "answer lists them.")
        more = len(found) - MAX_MATCHES
        found = found[:MAX_MATCHES]
        held = [t["geoid"] for t in found if t["status"] in ("held", "held_scanned")]
        # A town's boards come from its detail file, read only when it's asked about.
        with ThreadPoolExecutor(max_workers=BOARD_WORKERS) as pool:
            boards = dict(zip(held, pool.map(lambda g: self.boards(state, g), held), strict=True))
        out = []
        for t in found:
            out.append({
                "name": t["name"], "kind": t["kind"], "population": t["population"], "status": t["status"],
                "town": self._town_name(t, hosts, slugs), "site": t["site"], "archive": t["archive"],
                "geoid": t["geoid"],
                "sources": [_source(s) for s in t["sources"]],
                **({"boards": boards[t["geoid"]]} if t["geoid"] in boards else {})})
        answer = {"state": doc["state"], "as_of": doc["generated"], "statuses": STATUSES, "towns": out,
                "note": NOTE + " Each source is one kind of document (agendas or minutes) for one group of boards "
                        "(scope: town, school, or a state's portal)."}
        if more > 0:
            answer["more"] = {"towns": more, "why": f"more municipalities have that name than the {MAX_MATCHES} given: "
                                                    "list the state to tell them apart (geoid)"}
        return answer


def _source(s: dict) -> dict:
    out = {k: v for k, v in s.items() if v is not None}
    if s.get("reason"):
        out["why"] = REASONS.get(s["reason"])
    return out


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()
