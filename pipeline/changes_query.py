"""What changed in the towns' records after a moment: the meetings MCP server's list_changes tool.

It reads the change feeds the runs publish: a town's site's /data/changes.json (pipeline/change_feed.py: a meeting
listed, a date, time, place or status changed, a document posted or replaced, a summary written) and its archive's
changes.json (pipeline/archive_changes.py: an agenda, minutes, packet or transcript added to the archive). Each lists
a town's last 30 days or so, newest first, and says from when it is whole (complete_after).

For a state it reads the state's changes index (coverage/changes/<st>.json on the files host,
pipeline/changes_index.py), which gives each town's newest change, and reads only the feeds of the towns that changed
after the moment asked for, at most MAX_TOWNS_PER_SEARCH of them, newest first, within READ_SECONDS. The others are
named, for a reader to ask for by town.

Changes are given oldest first, a page at a time: next_since is the moment to ask from for the next page. A page
never ends inside a group of changes at the same moment, so asking from next_since leaves out none of the read towns' changes.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from pipeline.archive_query import Archive
from pipeline.meetings_query import (FILES, MAX_TOWNS_PER_SEARCH, STATE_CODE, Meetings, QueryError, ReadError,
                                     Town)

SITE_FEED = "/data/changes.json"
ARCHIVE_FEED = "changes.json"
SITE_FORMAT, SITE_VERSIONS = "publick-changes", (1,)
ARCHIVE_FORMAT, ARCHIVE_VERSIONS = "publick-archive-changes", (1,)
INDEX_FORMAT, INDEX_VERSIONS = "publick-changes-index", (1,)
INDEX_PATH = "coverage/changes"
# The index's word for a feed that wasn't there when it was built (changes_index.MISSING).
INDEX_MISSING = "HTTP 404"
DEFAULT_LIMIT, MAX_LIMIT = 100, 500
# How long a state's towns' feeds are read for, within the hosted server's deadline, and how many at once.
READ_SECONDS = 25
READ_AT_ONCE = 8
SOURCES = ("site", "archive")


def parse_since(since: str | None) -> datetime:
    """The moment asked for: a date (YYYY-MM-DD) is its start in UTC, which is no later than its start in any US
    town, so nothing from that day is left out; a time must carry its offset from UTC (2026-12-18T14:00:00-05:00, or
    Z)."""
    text = (since or "").strip()
    if not text:
        raise QueryError("since: a date (YYYY-MM-DD) or a time with its offset (2026-12-18T14:00:00-05:00); the "
                         "changes after it are given.")
    try:
        if len(text) == 10:
            return datetime.combine(date.fromisoformat(text), datetime.min.time(), UTC)
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise QueryError(f"since: {text!r} isn't a date (YYYY-MM-DD) or a time with its offset "
                         "(2026-12-18T14:00:00-05:00).") from None
    if moment.tzinfo is None:
        raise QueryError(f"since: {text!r} has no offset from UTC: add it (2026-12-18T14:00:00-05:00, or Z), or give "
                         "a date.")
    return moment


def when(value) -> datetime | None:
    """A feed's time, or None for one with no offset or none at all."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def read_feed(body: bytes, source: str) -> dict:
    """A feed's body, checked: its format and version, and a list of changes. ReadError for anything else."""
    fmt, versions = (SITE_FORMAT, SITE_VERSIONS) if source == "site" else (ARCHIVE_FORMAT, ARCHIVE_VERSIONS)
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ReadError("its change feed isn't JSON.") from None
    if not isinstance(data, dict) or data.get("format") != fmt or data.get("version") not in versions:
        raise ReadError("its change feed is in a format this server doesn't read.")
    if not isinstance(data.get("changes"), list):
        raise ReadError("its change feed lists no changes.")
    return data


class Changes:
    """The list_changes tool, over the meetings server's Meetings and Archive, within its Scope."""

    def __init__(self, meetings: Meetings, archive: Archive, files: str | None = None,
                 read_seconds: float = READ_SECONDS, max_towns: int = MAX_TOWNS_PER_SEARCH):
        self.meetings = meetings
        self.archive = archive
        self.reader = meetings.reader
        host = files or getattr(self.reader, "files", None)
        self.files = (host if isinstance(host, str) else FILES).rstrip("/")
        self.read_seconds = read_seconds
        self.max_towns = max_towns

    def answer(self, town: str | None = None, state: str | None = None, since: str | None = None,
               limit: int = DEFAULT_LIMIT) -> dict:
        moment = parse_since(since)
        limit = max(1, min(int(limit), MAX_LIMIT))
        state = (state or "").strip().lower() or None
        scope = self.meetings.scope
        if scope.town or (town or "").strip():
            place = self.meetings.town(town)
            if state and state != place.state:
                raise QueryError(f"{place.slug} isn't in {state.upper()}.")
            feeds, found = self._town(place, moment)
            return self._page({"town": place.slug}, moment, limit, found, feeds)
        if not state:
            raise QueryError("Name a town (gloucester-ma), or a state (ma) for every Publick town in it.")
        return self._state(state, moment, limit)

    # One town.

    def _town(self, town: Town, moment: datetime, archive_url: str | None = None) -> tuple[list[dict], list[dict]]:
        """A town's feeds, as listed in the answer, and their changes after moment, each with its town and source.
        archive_url: the archive's feed's address, where the state's index gives it; else found from the town's
        export."""
        feeds, found = [], []
        if town.site:
            feeds.append(self._feed(town, "site", f"{town.site.rstrip('/')}{SITE_FEED}",
                                    lambda: self.reader.read(town, SITE_FEED), moment, found))
        url = archive_url
        if url is None and town.archive and not town.site:
            url = town.archive + ARCHIVE_FEED
        elif url is None:
            try:
                url = self.archive.base(town, self.meetings.export(town)) + ARCHIVE_FEED
            except QueryError as why:
                feeds.append({"source": "archive", "note": f"its archive can't be found: {why}"})
        if url is not None:
            feeds.append(self._feed(town, "archive", url, lambda: self.reader.fetch(url), moment, found))
        return feeds, found

    @staticmethod
    def _feed(town: Town, source: str, url: str, get: Callable[[], bytes], moment: datetime,
              found: list[dict]) -> dict:
        """One feed, read: what the answer says of it, with its changes after moment added to found."""
        about = {"source": source, "url": url}
        try:
            data = read_feed(get(), source)
        except FileNotFoundError:
            return {**about, "note": "not published yet: its changes can't be listed here."}
        except QueryError as why:
            return {**about, "note": f"couldn't be read just now ({why}) Try again shortly."}
        about["updated"] = data.get("updated")
        about["complete_after"] = data.get("complete_after")
        whole = when(data.get("complete_after"))
        if whole is None or moment < whole:
            about["incomplete"] = True
        unreadable = 0
        for entry in data["changes"]:
            at = when(entry.get("at")) if isinstance(entry, dict) else None
            if at is None:
                unreadable += 1
            elif at > moment:
                found.append({**entry, "town": town.slug, "source": source, "_at": at})
        if unreadable:
            about["unreadable"] = unreadable
        return about

    def _page(self, head: dict, moment: datetime, limit: int, found: list[dict], feeds: list[dict],
              extra: dict | None = None) -> dict:
        """The answer: the first page of found, oldest first, never cut inside a moment's group."""
        found.sort(key=lambda c: (c["_at"], c["town"], c["source"]))
        end = min(limit, len(found))
        while 0 < end < len(found) and found[end]["_at"] == found[end - 1]["_at"]:
            end += 1
        page, more = found[:end], end < len(found)
        notes = []
        if any(f.get("incomplete") for f in feeds):
            notes.append("A feed marked incomplete lists only the changes after its complete_after (about its last "
                         "30 days, or fewer where it changed a lot): for what changed before, use search_meetings "
                         "or search_documents with date_from.")
        notes.append("Feeds are read as published, and kept here for up to 10 minutes; a change shows once the town's "
                      "run has published it.")
        out = {**head, "since": stamp(moment), "total": len(found), "more": more,
               "next_since": stamp(page[-1]["_at"]) if more else None,
               "changes": [{k: v for k, v in c.items() if k != "_at"} for c in page],
               "feeds": feeds, **(extra or {}), "notes": notes}
        return out

    # A state.

    def _index(self, state: str) -> dict:
        url = f"{self.files}/{INDEX_PATH}/{state}.json"
        try:
            body = self.reader.fetch(url)
        except FileNotFoundError:
            raise QueryError(f"Publick hasn't published {state.upper()}'s changes index yet: name a town "
                             "instead.") from None
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise ReadError(f"{state.upper()}'s changes index isn't JSON. Try again shortly.") from None
        if (not isinstance(data, dict) or data.get("format") != INDEX_FORMAT
                or data.get("version") not in INDEX_VERSIONS or data.get("state") != state
                or not isinstance(data.get("towns"), list)):
            raise ReadError(f"{state.upper()}'s changes index is in a format this server doesn't read.")
        return data

    def _state(self, state: str, moment: datetime, limit: int) -> dict:
        if not STATE_CODE.fullmatch(state):
            raise QueryError(f"{state!r} isn't a state's two-letter code, such as ma.")
        covered = {t.slug: t for t in self.meetings.towns(state)}
        index = self._index(state)
        listed = {t["town"]: t for t in index["towns"] if isinstance(t, dict) and t.get("town") in covered}
        changed, quiet = [], 0
        for slug, entry in listed.items():
            latest = when(entry.get("latest"))
            feeds = [f for f in (entry.get("feeds") or []) if isinstance(f, dict)]
            # A feed the index couldn't read, for a reason other than its not being there, may hold anything.
            unknown = latest is None and any(f.get("unread") not in (None, INDEX_MISSING) for f in feeds)
            if (latest is not None and latest > moment) or unknown:
                changed.append((latest, slug, feeds))
            else:
                quiet += 1
        changed.sort(key=lambda c: (c[0] is not None, c[0] or moment), reverse=True)
        chosen, left = changed[:self.max_towns], changed[self.max_towns:]
        results, late = self._read_within(covered, chosen, moment)
        feeds, found = [], []
        for _, slug, _ in chosen:
            if slug in results:
                town_feeds, town_found = results[slug]
                feeds += [{"town": slug, **f} for f in town_feeds]
                found += town_found
        not_read = [{"town": slug, "latest": stamp(latest) if latest else None}
                    for latest, slug, _ in [c for c in chosen if c[1] in late] + left]
        extra = {"index_built_at": index.get("built_at"), "towns_read": len(chosen) - len(late),
                 "towns_unchanged": quiet, "towns_not_in_index": len(set(covered) - set(listed))}
        if not_read:
            extra["towns_not_read"] = not_read
        answer = self._page({"state": state}, moment, limit, found, feeds, extra)
        if not_read:
            # Their changes aren't in this answer, nor in one from next_since.
            answer["more"] = True
        answer["notes"].insert(0, "Towns are chosen by the state's changes index as of index_built_at: a town whose "
                               "first change after since came later is in none of this, and is read when asked for "
                               "by town.")
        if not_read:
            answer["notes"].insert(0, "towns_not_read changed after since but weren't read in this answer (too many, "
                                   "or out of time): next_since covers only the towns read. Ask for each of them by "
                                   "town, with the same since: a call from next_since leaves out their changes before it.")
        return answer

    def _read_within(self, covered: dict[str, Town], chosen: list[tuple], moment: datetime
                     ) -> tuple[dict, set[str]]:
        """The chosen towns' feeds, a few at a time, for at most read_seconds: each town's (feeds, changes), and those
        not read in time."""
        ends = time.monotonic() + self.read_seconds
        lock, stop = threading.Lock(), threading.Event()
        results: dict[str, tuple[list[dict], list[dict]]] = {}
        todo = list(chosen)

        def archive_url(feeds: list[dict]) -> tuple[str | None, bool]:
            """The archive feed's address the index gives, if one this server reads; and whether it lists one."""
            listed = False
            for f in feeds:
                if f.get("kind") != "archive":
                    continue
                listed, url = True, f.get("url")
                if isinstance(url, str) and urlsplit(url).scheme == "https" \
                        and url.endswith("/archive/" + ARCHIVE_FEED):
                    return url, True
            return None, listed

        def work():
            while True:
                with lock:
                    if stop.is_set() or not todo:
                        return
                    _, slug, feeds = todo.pop(0)
                town = covered[slug]
                url, listed = archive_url(feeds)
                try:
                    if url is None and town.site:
                        # No archive feed this server reads in the index: the town's site's feed alone, without
                        # reading its export, and a note that its archive's wasn't read.
                        got = self._site_only(town, moment)
                        got[0].append({"source": "archive", "note": (
                            "listed in the state's changes index at an address this server doesn't read"
                            if listed else "not in the state's changes index") + ": not read here. Ask for the town "
                            "by name for its archive's changes."})
                    else:
                        got = self._town(town, moment, archive_url=url)
                except Exception as error:  # noqa: BLE001 - the town is named, with why
                    got = ([{"note": f"couldn't be read just now ({type(error).__name__}). Try again shortly."}], [])
                with lock:
                    if stop.is_set():
                        return
                    results[slug] = got

        threads = [threading.Thread(target=work, daemon=True) for _ in range(min(READ_AT_ONCE, len(chosen)))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0.0, ends - time.monotonic()))
        with lock:
            stop.set()
            return dict(results), {slug for _, slug, _ in chosen if slug not in results}

    def _site_only(self, town: Town, moment: datetime) -> tuple[list[dict], list[dict]]:
        found: list[dict] = []
        feed = self._feed(town, "site", f"{town.site.rstrip('/')}{SITE_FEED}",
                          lambda: self.reader.read(town, SITE_FEED), moment, found)
        return [feed], found
