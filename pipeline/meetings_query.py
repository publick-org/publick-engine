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

With archive-only towns on (ARCHIVE_ONLY_ENV, or archive_only=True), SiteReader also lists the towns with no
site of their own whose document archive holds a source: each state's public coverage file
(<files>/coverage/<st>.json, pipeline/archive_coverage.py) gives them, with their name (slug) and the archive's
address, for each state the sites are in. A name the sitemap has is a site's, never an archive-only town's (a site
that went live since the file was written). Such a town has an archive and no site files: the archive tools
(pipeline/archive_query.py) read its archive, and the tools that read a site's files say it has none. A state's
file is kept COVERAGE_TTL seconds, and one that couldn't be read isn't asked for again for FAILED_TTL. A town
listed since the coverage file was written is in the state's listed file too (<files>/archive-only/<st>/listed.json,
format publick-archive-listed: each town's slug and archive), kept LISTED_TTL seconds, so it's answered for within
minutes of its archive's first listing; the coverage file's entry wins where both name a town. Off, the
town list is the sitemap's alone. sites() is the sitemap's list either way: what a town's own server needs.

A Scope narrows every answer to one town or one state: a server for gloucester-ma answers only about
Gloucester, one for "ma" only about Massachusetts's towns. A town's server reads only that town's
files, not the network's town list.

Searching decisions across towns asks the state search function (pipeline/state_search_lambda.py, through the
state_search Meetings is given) for each state's towns: it searches the decisions each state's search files hold,
read nightly from the towns' sites (pipeline/state_search.py). The towns it has no decisions for (a town new since),
and every town of a state it can't answer for (not set up, a release before decisions, files without them, an
error), are read from the reader (Reader.decisions()). SiteReader reads each town's decisions.csv (about 200 KB for
a town with a year of minutes), eight at a time, and refuses a search over more than its max_towns towns at once; a
town it can't read is left out and named in the answer. One town is always read from its own site.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol
from urllib.parse import urlparse, urlsplit

import requests
from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from pipeline.document_search import alternatives, refused
from pipeline.document_search import words as search_words

NETWORK = "https://publick.org"
# The documents host, where each state's public coverage file is (coverage/<st>.json).
FILES = "https://files.publick.org"
# Whether SiteReader lists archive-only towns ("1", "true" or "on"), and the documents host it reads them from.
ARCHIVE_ONLY_ENV, FILES_ENV = "PUBLICK_MCP_ARCHIVE_ONLY", "PUBLICK_MCP_FILES"
COVERAGE_FORMAT = "publick-coverage"
# A town's public status in the coverage file when its archive holds a source.
ARCHIVE_HELD = ("held", "held_scanned")
# How long a state's coverage file is kept (it's written nightly), how long one that couldn't be read waits before
# it's asked for again, how many are kept, and the longest one read may take.
COVERAGE_TTL, FAILED_TTL, COVERAGE_FILES, COVERAGE_TIMEOUT = 3600, 60, 64, 5
# The archive-only towns whose archive was listed, written as each is (archive-only/<st>/listed.json), and how long
# one is kept: a town is answered for soon after its first listing, before the nightly coverage file names it.
LISTED_FORMAT, LISTED_VERSION, LISTED_TTL = "publick-archive-listed", 1, 600
USER_AGENT = "Publick meetings query (+https://publick.org)"

MEETINGS_PATH = "/data/meetings.json"
DECISIONS_PATH = "/meetings/data/decisions.csv"
# The decisions read from a town's archive's minutes (pipeline/archive_decisions.py), in decisions.csv's columns,
# with "archive" as their source and no meeting page: a town without them has none.
ARCHIVE_DECISIONS_PATH = "/meetings/data/archive-decisions.csv"
EXPORT_FORMAT = "publick-meetings"
EXPORT_VERSIONS = {1}

# A town's site is <town>-<state>.publick.org: the town's name in lowercase words joined by hyphens,
# then its state's two-letter code.
TOWN_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-[a-z]{2}")
STATE_CODE = re.compile(r"[a-z]{2}")

# A decision's kind, as decisions.csv gives it (build_site.decision_kind()).
DECISION_KINDS = ("decided", "recommended", "procedural")
# decisions.csv's columns (build_site.meeting_downloads()), as the state's search files keep them too.
DECISION_COLUMNS = ("meeting_date", "board", "kind", "decision", "meeting_url", "minutes_url", "source",
                    "recording_url", "document_sha256")
# The towns with a matching decision a search across towns gives, most matches first: at most this many.
DECISIONS_BY_TOWN_LIMIT = 50
DECISIONS_NOTE = ("Each decision is as a language model read it from the record linked beside it. One from "
                  "\"archive\" was read from minutes in the town's archive, which have no meeting page.")
# A search of decisions across towns, where some of them have an archive but no site.
NO_DECISIONS_NOTE = ("These towns have an archive of their documents but no site, so no decisions are read from "
                     "them and this search left them out. To search their minutes, use search_documents with the "
                     "state and kind minutes.")
# A search of one town for a time before its decisions begin.
EARLIER_NOTE = ("The town's decisions don't go back that far (decisions_from gives the first). For meetings before "
                "it, search the minutes themselves: search_documents with kind minutes.")
NONE_YET_NOTE = ("The town has no decisions read yet. Search its minutes themselves: search_documents with kind "
                 "minutes.")
# A search of decisions across towns that asks the state search function ends within this (its wait and the towns
# then read one at a time together), inside the hosted server's own deadline (meetings_lambda.DEADLINE_SECONDS).
DECISIONS_TOTAL_SECONDS = 38
# Towns read one at a time in each step of such a search (SiteReader reads eight at a time): it stops between steps.
READ_AT_ONCE = 8
STATE_FILE_NOTE = ("These states' decisions were searched in Publick's search file for the state, read nightly from "
                   "the towns' sites: a decision added since is found by a search of its town.")

# How many towns one search of decisions may read file by file (SiteReader). A reader with one index of
# every town's decisions has no such limit.
MAX_TOWNS_PER_SEARCH = 100

# A document the town posted and links, of which no copy is saved here, and so no summary.
LINKED_NOTE = ("Posted by the town, at the link given (the record). No copy is saved here and it has no summary: the "
               "town's site doesn't let one be downloaded, or it isn't saved yet.")
SUMMARY_NOTE = ("Written by a language model from the document linked beside it, which is the record. "
                "Quote and cite the document, not the summary: get_document_text gives its full text (document).")
RECORDING_NOTE = ("Written by a language model from a machine transcript of the recording linked beside it, which "
                  "is the record until the minutes are posted. Cite the recording, not the summary.")
# Added to a summary's note where its fact check failed: what "failed" means, as each site's /data/ page says it. The
# parts that failed are already left out (pipeline/factcheck.py: shown()), so "failed" doesn't mean what's given is wrong.
FAILED_NOTE = ("Its fact_check \"failed\": the check found something in it that the document doesn't support, and that "
               "part is left out here (not_shown counts the decisions or items left out).")
LATER_NOTE = ("Meetings listed after today (cancelled ones too) with no agenda, minutes or recording posted yet, "
              "left out of this list. Give date_to to include them, or use upcoming_meetings for the coming weeks.")
# A meeting's documents in the export, each with a summary: its agenda, its minutes, and its recording's transcript.
DOCUMENTS = ("agenda", "minutes", "recording")
# A listed meeting's status as these tools give it (_status()): the export's "scheduled" becomes "held" where the record
# shows the meeting took place, or "past" once its day has ended in the town without that; the export's other statuses
# ("cancelled", "postponed", "rescheduled") are given as they are.
HELD, PAST = "held", "past"


class QueryError(ValueError):
    """A question that can't be answered as asked, with what to change. Its message is meant for the
    person or the model that asked."""


@dataclass(frozen=True)
class Town:
    slug: str
    # The town's site, or "" for an archive-only town.
    site: str
    # An archive-only town's archive: <files>/<prefix>/archive/. A town with a site finds its own from its export.
    archive: str | None = None

    @property
    def state(self) -> str:
        return self.slug[-2:]


def town_from_site(url: str, network_host: str, scheme: str = "https") -> Town | None:
    """The town whose site is at url (https://gloucester-ma.publick.org/...), or None for any other
    address."""
    host = (urlparse(url).hostname or "").lower()
    suffix = "." + network_host
    if not host.endswith(suffix):
        return None
    slug = host[: -len(suffix)]
    if not TOWN_SLUG.fullmatch(slug):
        return None
    return Town(slug=slug, site=f"{scheme}://{host}/")


def archive_only_towns(body: bytes, state: str) -> list[Town]:
    """The towns a state's public coverage file gives with an archive holding a source and no site, by the name the
    file gives them (slug, the coverage job's: pipeline/archive_only.py). A file that isn't one gives none."""
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return []
    if not isinstance(data, dict) or data.get("format") != COVERAGE_FORMAT or not isinstance(data.get("towns"), list):
        return []
    return [town for t in data["towns"]
            if isinstance(t, dict) and t.get("status") in ARCHIVE_HELD and (town := archive_town(t, state))]


def archive_town(t: dict, state: str) -> Town | None:
    """An archive-only town from a state file's entry: a town of the state's name, its archive an https address
    ending /archive/, and no site; else None."""
    if not isinstance(t, dict) or t.get("site"):
        return None
    slug, archive = t.get("slug"), t.get("archive")
    if not isinstance(slug, str) or not TOWN_SLUG.fullmatch(slug) or slug[-2:] != state:
        return None
    if not isinstance(archive, str) or not archive.startswith("https://") or not archive.endswith("/archive/"):
        return None
    return Town(slug, "", archive)


def archive_listed_towns(body: bytes, state: str) -> list[Town]:
    """The towns a state's listed file gives (archive-only/<st>/listed.json), read as the coverage file's are. A file
    that isn't one, or is another state's, gives none."""
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return []
    if (not isinstance(data, dict) or data.get("format") != LISTED_FORMAT or data.get("version") != LISTED_VERSION
            or data.get("state") != state or not isinstance(data.get("towns"), list)):
        return []
    return [town for t in data["towns"] if (town := archive_town(t, state))]


def no_site(town: Town) -> QueryError:
    return QueryError(f"{town.slug} has no site: Publick keeps only its archive of agendas and minutes, which "
                      "search_documents and get_document_text read. It has no meetings or decisions to give.")


@dataclass(frozen=True)
class Scope:
    """Which towns a server answers about: one town, one state's towns, or every town."""
    town: str | None = None
    state: str | None = None

    def __post_init__(self):
        if self.town == "" or self.state == "":
            raise QueryError("Give a town (gloucester-ma) or a state (ma), or neither for every town.")
        if self.town and not TOWN_SLUG.fullmatch(self.town):
            raise QueryError(f"{self.town!r} isn't a town's name as its site gives it, such as gloucester-ma.")
        if self.state and not STATE_CODE.fullmatch(self.state):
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


class Reader(Protocol):
    network_host: str
    scheme: str

    def towns(self) -> list[Town]:
        """Every town the network covers."""

    def read(self, town: Town, path: str) -> bytes:
        """One of a town's published files; FileNotFoundError when it has none, ReadError when it can't
        be read."""

    def decisions(self, towns: list[Town]) -> tuple[list[tuple[Town, dict]], list[str]]:
        """Each of the towns' decisions, as decisions.csv's rows, and the towns that couldn't be read."""

    def fetch(self, url: str) -> bytes:
        """A file at a public address a town's files give (its document archive's, pipeline/archive_query.py);
        FileNotFoundError when there's none, ReadError when it can't be read."""


class ReadError(QueryError):
    """A file that couldn't be read or understood: the site down, or an answer that isn't the file."""


class StateUnavailable(Exception):
    """The state search function couldn't answer: the state is searched town by town instead."""


class StateDecisions(Protocol):
    def decisions(self, state: str, text: str, towns: list[str], kind: str | None, start: str | None,
                  end: str | None, limit: int) -> dict:
        """The state search function's answer for the towns' decisions: {"decisions": true, "total", "results"
        (decisions.csv's rows, each with its town), "by_town", "missing"}; StateUnavailable where it can't give one."""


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


_MISSING = object()


class SiteReader:
    """Reads the towns' published files from their sites, and the town list from the network's
    sitemap index."""

    def __init__(self, network: str = NETWORK, ttl: float = 600, cache_size: int = 256,
                 session: requests.Session | None = None, timeout: float = 30,
                 max_towns: int = MAX_TOWNS_PER_SEARCH, fetch_cache_size: int = 64, files: str | None = None,
                 archive_only: bool | None = None):
        self.network = network.rstrip("/")
        self.files = (files or os.environ.get(FILES_ENV) or FILES).rstrip("/")
        self.archive_only = (archive_only if archive_only is not None
                             else os.environ.get(ARCHIVE_ONLY_ENV, "").strip().lower() in ("1", "true", "on"))
        self.network_host = urlparse(self.network).hostname or ""
        self.scheme = urlparse(self.network).scheme or "https"
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self.timeout = timeout
        self.max_towns = max_towns
        self._cache = _Cache(ttl, cache_size)
        # The archive's files have a cache of their own, so a search's texts don't push the towns' files out.
        self._fetched = _Cache(ttl, fetch_cache_size)
        # The states' coverage files, parsed, and those that couldn't be read just now.
        self._coverage = _Cache(COVERAGE_TTL, COVERAGE_FILES)
        self._failed = _Cache(FAILED_TTL, COVERAGE_FILES)
        # The states' listed files, the same way.
        self._listed = _Cache(LISTED_TTL, COVERAGE_FILES)
        self._listed_failed = _Cache(FAILED_TTL, COVERAGE_FILES)

    def _get(self, url: str, cache: _Cache | None = None, keep_missing: bool = False) -> bytes:
        cache = cache or self._cache
        cached = cache.get(url)
        if cached is _MISSING:
            raise FileNotFoundError(url)
        if cached is not None:
            return cached
        try:
            response = self.session.get(url, timeout=self.timeout)
        except requests.RequestException as error:
            raise ReadError(f"Couldn't read {url}: {type(error).__name__}. Try again shortly.") from None
        if response.status_code == 404:
            if keep_missing:
                cache.put(url, _MISSING)
            raise FileNotFoundError(url)
        if response.status_code >= 400:
            raise ReadError(f"Couldn't read {url}: it answered {response.status_code}. Try again shortly.")
        cache.put(url, response.content)
        return response.content

    def towns(self) -> list[Town]:
        return self._with_archive_only(self.sites())

    def sites(self) -> list[Town]:
        """The towns with a site of their own: the sitemap's."""
        url = self.network + "/sitemap.xml"
        body = self._get(url)
        # The list parsed from those bytes is kept beside them, so a network of thousands of towns isn't parsed
        # again for each question.
        parsed = self._cache.get("towns:" + url)
        if parsed is not None and parsed[0] is body:
            return list(parsed[1])
        try:
            root = ET.fromstring(body)
        except (ET.ParseError, DefusedXmlException):
            raise ReadError(f"The network's sitemap index ({self.network}/sitemap.xml) isn't XML.") from None
        found = {}
        for loc in root.iter():
            if loc.tag.endswith("loc") and loc.text:
                town = town_from_site(loc.text.strip(), self.network_host, self.scheme)
                if town:
                    found[town.slug] = town
        towns = sorted(found.values(), key=lambda t: t.slug)
        self._cache.put("towns:" + url, (body, tuple(towns)))
        return list(towns)

    def _with_archive_only(self, sites: list[Town]) -> list[Town]:
        if not self.archive_only:
            return list(sites)
        return sorted(sites + self._archive_only(sites), key=lambda t: t.slug)

    def _archive_only(self, sites: list[Town]) -> list[Town]:
        """The archive-only towns of the states the sites are in, from each state's coverage file and then its listed
        file (a town in both is the coverage file's), but for a name a site has; a state whose file isn't there, or
        can't be read just now, gives none from it."""
        taken = {t.slug for t in sites}
        states = sorted({t.state for t in sites})
        files = [(self._coverage, self._failed, "coverage/{}.json", archive_only_towns),
                 (self._listed, self._listed_failed, "archive-only/{}/listed.json", archive_listed_towns)]
        kept = {(i, st): cache.get(st) for i, (cache, *_) in enumerate(files) for st in states}
        wanted = [(i, st) for (i, st), found in kept.items() if found is None and files[i][1].get(st) is None]
        if wanted:
            with ThreadPoolExecutor(max_workers=8) as pool:
                read = pool.map(lambda w: self._read_state_file(w[1], *files[w[0]]), wanted)
                for w, found in zip(wanted, read, strict=True):
                    kept[w] = found
        found = []
        for st in states:
            for i in range(len(files)):
                for t in kept[i, st] or ():
                    if t.slug not in taken:
                        taken.add(t.slug)
                        found.append(t)
        return found

    def _read_state_file(self, state: str, cache: _Cache, failed: _Cache, path: str, parse) -> tuple[Town, ...] | None:
        """A state's file of archive-only towns, parsed and kept; () where there's none, None (and not asked for
        again for FAILED_TTL) where it can't be read just now."""
        url = f"{self.files}/{path.format(state)}"
        try:
            response = self.session.get(url, timeout=min(self.timeout, COVERAGE_TIMEOUT))
        except requests.RequestException:
            response = None
        if response is None or (response.status_code >= 400 and response.status_code != 404):
            failed.put(state, True)
            return None
        found = tuple(parse(response.content, state)) if response.status_code == 200 else ()
        cache.put(state, found)
        return found

    def read(self, town: Town, path: str) -> bytes:
        if not town.site:
            raise FileNotFoundError(f"{town.slug} has no site")
        # Few towns have archive-decisions.csv: one that hasn't isn't asked for again while that's kept.
        return self._get(town.site.rstrip("/") + path, keep_missing=path == ARCHIVE_DECISIONS_PATH)

    def fetch(self, url: str) -> bytes:
        if urlsplit(url).scheme != "https":
            raise ReadError(f"{url} isn't an https address.")
        # A file that isn't there (a year with no archive manifest) isn't asked for again while it's kept.
        return self._get(url, self._fetched, keep_missing=True)

    def stream(self, url: str, max_seconds: float = 30, chunk: int = 1 << 20):
        """A large file (a town's search file, pipeline/document_search.py) a piece at a time, never kept whole in
        memory, within max_seconds in all."""
        if urlsplit(url).scheme != "https":
            raise ReadError(f"{url} isn't an https address.")
        ends = time.monotonic() + max_seconds
        try:
            with self.session.get(url, timeout=self.timeout, stream=True) as response:
                if response.status_code == 404:
                    raise FileNotFoundError(url)
                if response.status_code >= 400:
                    raise ReadError(f"Couldn't read {url}: it answered {response.status_code}. Try again shortly.")
                for piece in response.iter_content(chunk):
                    if time.monotonic() > ends:
                        raise ReadError(f"Reading {url} took too long. Try again shortly.")
                    yield piece
        except requests.RequestException as error:
            raise ReadError(f"Couldn't read {url}: {type(error).__name__}. Try again shortly.") from None

    def decisions(self, towns: list[Town]) -> tuple[list[tuple[Town, dict]], list[str]]:
        if len(towns) > self.max_towns:
            raise QueryError(f"That would search {len(towns)} towns' decisions, more than {self.max_towns} "
                             "at once: name a town, or a state with fewer towns.")

        def one(town: Town):
            found = []
            try:
                for path in (DECISIONS_PATH, ARCHIVE_DECISIONS_PATH):
                    try:
                        text = self.read(town, path).decode("utf-8-sig")
                    except FileNotFoundError:
                        continue
                    found += csv.DictReader(io.StringIO(text))
                return town, found, True
            except (QueryError, UnicodeDecodeError, csv.Error):
                return town, [], False

        rows, unread = [], []
        with ThreadPoolExecutor(max_workers=8) as pool:
            for town, found, ok in pool.map(one, towns):
                rows += [(town, row) for row in found]
                if not ok:
                    unread.append(town.slug)
        return rows, unread


class Meetings:
    """The questions, over a Reader, within a Scope."""

    def __init__(self, reader: Reader, scope: Scope = Scope(), today: date | None = None,
                 state_search: StateDecisions | None = None):
        self.reader = reader
        self.scope = scope
        self._today = today
        # The state search function, for decisions across towns; None reads every town's file.
        self.state_search = state_search

    # The towns.

    def towns(self, state: str | None = None) -> list[Town]:
        state = (state or "").strip().lower() or None
        if state and not STATE_CODE.fullmatch(state):
            raise QueryError(f"{state!r} isn't a state's two-letter code, such as ma.")
        scope_state = self.scope.state or (self.scope.town or "")[-2:] or None
        if state and scope_state and state != scope_state:
            raise QueryError(f"This server answers only about {self.scope.describe()}.")
        covered = [t for t in self.reader.towns() if self.scope.allows(t.slug)]
        towns = [t for t in covered if state is None or t.state == state]
        if state and not towns:
            # A state with no towns is a mistake to say, not an empty answer: the states are in the town list.
            states = sorted({t.state for t in covered})
            raise QueryError(f"No towns in {state.upper()}. The states covered are "
                             f"{', '.join(s.upper() for s in states) or 'none yet'}; give one as two letters (ma).")
        return towns

    def town(self, slug: str | None) -> Town:
        slug = (slug or self.scope.town or "").strip().lower()
        if not slug:
            raise QueryError("Name a town, as its site gives it (gloucester-ma); list_towns gives them all.")
        if not self.scope.allows(slug):
            raise QueryError(f"This server answers only about {self.scope.describe()}.")
        if self.scope.town:
            if getattr(self.reader, "archive_only", False):
                # An archive-only town's server (run by hand: the hosted ones serve towns with sites) reads its archive.
                found = next((t for t in self.reader.towns() if t.slug == slug and not t.site), None)
                if found:
                    return found
            # A town's server needs only that town's files, not the network's list.
            return town_from_site(f"{self.reader.scheme}://{slug}.{self.reader.network_host}/",
                                  self.reader.network_host, self.reader.scheme)
        for town in self.reader.towns():
            if town.slug == slug:
                return town
        raise QueryError(f"No town {slug!r}. list_towns gives the towns covered, such as gloucester-ma.")

    def list_towns(self, state: str | None = None, offset: int = 0, limit: int = 200) -> dict:
        if self.scope.town:
            towns = [self.town(None)]
            if state and state.strip().lower() != towns[0].state:
                raise QueryError(f"This server answers only about {self.scope.describe()}.")
        else:
            towns = self.towns(state)
        offset, limit = max(0, int(offset)), max(1, min(int(limit), 500))
        page = towns[offset:offset + limit]
        return {"total": len(towns), "offset": offset,
                "next_offset": offset + limit if offset + limit < len(towns) else None,
                "towns": [{"town": t.slug, "state": t.state.upper(), "site": t.site or None,
                           **({"archive": t.archive} if not t.site else {})} for t in page]}

    # One town's meetings.

    def export(self, town: Town) -> dict:
        if not town.site:
            raise no_site(town)
        try:
            data = json.loads(self.reader.read(town, MEETINGS_PATH))
        except FileNotFoundError:
            raise QueryError(f"{town.slug}'s site doesn't publish its meetings as data yet.") from None
        except (ValueError, UnicodeDecodeError):
            raise ReadError(f"{town.slug}'s meetings data isn't JSON. Try again shortly.") from None
        if not isinstance(data, dict):
            raise ReadError(f"{town.slug}'s meetings data isn't in the format this server reads.")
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
            return date.today()  # noqa: DTZ011 (an export without its build time)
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
                "meetings": [_brief(m, start) for m in meetings]}

    def search_meetings(self, town: str | None, text: str | None = None, board: str | None = None,
                        date_from: str | None = None, date_to: str | None = None, limit: int = 20) -> dict:
        words, board_words = _words(text), _words(board, "board")
        start, end = _dates(date_from, date_to)
        place = self.town(town)
        export = self.export(place)
        # With no end date, meetings after the town's today that have nothing posted yet are left out (and
        # counted), so they don't come ahead of the meetings that have something to read; unless the dates
        # asked for start today or later. date_to, or upcoming_meetings, gives them.
        day_now = self.today(export)
        today = day_now.isoformat()
        hide_later = not end and not (start and start >= today)
        found, later = [], 0
        for m in export.get("meetings", []):
            day = m.get("date") or ""
            if (start and day < start) or (end and day > end):
                continue
            if board_words and not _has_all(board_words, m.get("board"), m.get("title")):
                continue
            if words and not _has_all(words, *_meeting_text(m)):
                continue
            if hide_later and day > today and not _posted(m):
                later += 1
                continue
            found.append(m)
        found.sort(key=lambda m: (m.get("date") or "", m.get("start_time") or ""), reverse=True)
        limit = max(1, min(int(limit), 100))
        out = {**_about(export), "count": len(found),
               "meetings": [{**_brief(m, day_now), "matched": _matched(words, m)} if words else _brief(m, day_now)
                            for m in found[:limit]]}
        if later:
            out["later_scheduled"] = {"count": later, "note": LATER_NOTE}
        return out

    def get_meeting(self, town: str | None, meeting: str) -> dict:
        place = self.town(town)
        export = self.export(place)
        wanted = (meeting or "").strip().rstrip("/")
        for m in export.get("meetings", []):
            if wanted and wanted in (m.get("id"), (m.get("url") or "").rstrip("/"),
                                     (m.get("url") or "").rstrip("/").rsplit("/", 1)[-1]):
                return {**_about(export), "meeting": _whole(m, self.today(export))}
        raise QueryError(f"No meeting {meeting!r} in {place.slug}: give its id or page address, "
                         "as search_meetings or upcoming_meetings give them.")

    # Decisions, across towns.

    def search_decisions(self, text: str, town: str | None = None, state: str | None = None,
                         kind: str | None = None, date_from: str | None = None, date_to: str | None = None,
                         limit: int = 25) -> dict:
        why = refused(text)
        if why:
            raise QueryError(why)
        groups = _any_of(text)
        if not groups:
            raise QueryError("Give some words to search the decisions for, such as \"short-term rentals\".")
        start, end = _dates(date_from, date_to)
        kind = (kind or "").strip().lower() or None
        if kind and kind not in DECISION_KINDS:
            raise QueryError(f"kind is {', '.join(DECISION_KINDS[:-1])} or {DECISION_KINDS[-1]}, not {kind!r}.")
        town = (town or "").strip().lower() or None
        state = (state or "").strip().lower() or None
        if state and not STATE_CODE.fullmatch(state):
            raise QueryError(f"{state!r} isn't a state's two-letter code, such as ma.")
        one = bool(town or self.scope.town)
        archive_only = 0
        if one:
            place = self.town(town)
            # A town's server reads only its own files, so a state is checked against the town, not the town list.
            if state and state != place.state:
                raise QueryError(f"{place.slug} isn't in {state.upper()}: give the town or the state.")
            if not place.site:
                raise no_site(place)
            towns = [place]
        else:
            # An archive-only town has no decisions: it's left out of the search, and counted in the answer.
            covered = self.towns(state)
            towns = [t for t in covered if t.site]
            archive_only = len(covered) - len(towns)
        limit = max(1, min(int(limit), 100))
        found, total, counts = [], 0, {}
        answered, missing, left, whys, skipped = [], [], towns, {}, []
        asked = not one and self.state_search is not None
        began = time.monotonic()
        if asked:
            answered, missing, left, whys, total = self._from_state_files(towns, text, kind, start, end, limit, found,
                                                                          counts)
        most = getattr(self.reader, "max_towns", None)
        if most is not None and len(missing) > most:
            # More towns than can be read one at a time aren't in the state's files yet: named, not read.
            skipped, missing = missing, []
        if whys and most is not None and len(left) + len(missing) > most:
            why = "; ".join(f"{st.upper()}: {w}" for st, w in sorted(whys.items()))
            raise QueryError(f"Publick's search of the state's decisions couldn't be used just now ({why}), and "
                             f"reading {len(left) + len(missing)} towns' decisions one at a time is more than {most} "
                             "at once: name a town, or try again shortly.")
        left = left + missing
        late: list[str] = []
        if not left:
            rows, unread = [], []
        elif asked:
            rows, unread, late = self._read_within(left, DECISIONS_TOTAL_SECONDS - (time.monotonic() - began))
            if len(late) == len(left) and not answered:
                raise QueryError(f"Reading {len(left)} towns' decisions one at a time took too long just now: name "
                                 "a town, or try again shortly.")
        else:
            rows, unread = self.reader.decisions(left)
        earliest = ""
        for place, row in rows:
            day = row.get("meeting_date") or ""
            if day and (not earliest or day < earliest):
                earliest = day
            if (start and day < start) or (end and day > end):
                continue
            if kind and (row.get("kind") or "").lower() != kind:
                continue
            if not _has_any(groups, row.get("decision"), row.get("board")):
                continue
            found.append(_decision(place.slug, row))
            total += 1
            _count(counts, place.slug, 1, day, day)
        found.sort(key=lambda d: (d["date"], d["town"]), reverse=True)
        out = {"towns_searched": len(towns) - len(unread) - len(skipped) - len(late), "count": total,
               "decisions": found[:limit], "note": DECISIONS_NOTE}
        if one and not unread and (not earliest or (start and start < earliest) or (end and end < earliest)):
            # A town's decisions begin with its site's summaries (and its archive's minutes where they're read): for
            # the time before, its archive's minutes are searched as text.
            out["earlier"] = {"decisions_from": earliest or None, "why": EARLIER_NOTE if earliest else NONE_YET_NOTE}
        if not one:
            top = sorted(counts, key=lambda t: (-counts[t][0], t))[:DECISIONS_BY_TOWN_LIMIT]
            out["towns_matched"] = len(counts)
            out["by_town"] = [{"town": t, "count": counts[t][0], "newest": counts[t][1] or None,
                               "oldest": counts[t][2] or None} for t in top]
        if not one and archive_only:
            out["no_decisions"] = {"towns": archive_only, "why": NO_DECISIONS_NOTE}
        if answered:
            out["state_file"] = {"states": [st.upper() for st in sorted(answered)], "note": STATE_FILE_NOTE}
        if whys:
            out["town_by_town"] = {"states": [st.upper() for st in sorted(whys)],
                                   "why": "Publick's search of these states' decisions couldn't be used just now ("
                                          + "; ".join(f"{st.upper()}: {w}" for st, w in sorted(whys.items()))
                                          + "), so their towns' decisions were read one at a time."}
        if unread or late:
            out["not_searched"] = {"towns": sorted(unread + late),
                                   "why": "their decisions couldn't be read just now" + (", or in time" if late else "")}
        if skipped:
            out["not_in_state_file"] = {
                "towns": sorted(t.slug for t in skipped),
                "why": "Publick's search file for their state doesn't hold their decisions yet (it's built nightly), "
                       f"and there are more than {most} to read one at a time: search them by town."}
        return out

    def _read_within(self, towns: list[Town], seconds: float
                     ) -> tuple[list[tuple[Town, dict]], list[str], list[str]]:
        """reader.decisions() for the towns, a few at a time, for at most seconds (at least one): the rows read, the
        towns that couldn't be read, and those not read in time. The reads go on in the background only to the end of
        the few under way."""
        ends = time.monotonic() + max(1.0, seconds)
        lock, stop = threading.Lock(), threading.Event()
        rows: list[tuple[Town, dict]] = []
        unread: list[str] = []
        done: set[str] = set()

        def work():
            for i in range(0, len(towns), READ_AT_ONCE):
                if stop.is_set():
                    return
                part = towns[i:i + READ_AT_ONCE]
                try:
                    got, bad = self.reader.decisions(part)
                except Exception:  # noqa: BLE001 - those towns are named as unread
                    got, bad = [], [t.slug for t in part]
                with lock:
                    if stop.is_set():
                        return
                    rows.extend(got)
                    unread.extend(bad)
                    done.update(t.slug for t in part)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(max(0.0, ends - time.monotonic()))
        with lock:
            stop.set()
            return list(rows), list(unread), [t.slug for t in towns if t.slug not in done]

    def _from_state_files(self, towns: list[Town], text: str, kind: str | None, start: str | None, end: str | None,
                          limit: int, found: list[dict], counts: dict
                          ) -> tuple[list[str], list[Town], list[Town], dict, int]:
        """Each state's decisions from the state search function, added to found (its first limit) and counts (each
        town's). Gives the states it answered for, the towns it holds no decisions for, every town of a state it
        couldn't answer for, why for each such state, and the decisions counted."""
        by_state: dict[str, list[Town]] = {}
        for t in towns:
            by_state.setdefault(t.state, []).append(t)

        def ask(st: str):
            slugs = sorted(t.slug for t in by_state[st])
            try:
                return st, self.state_search.decisions(st, text, slugs, kind, start, end, limit), None
            except StateUnavailable as why:
                return st, None, str(why)

        with ThreadPoolExecutor(max_workers=max(1, min(8, len(by_state)))) as pool:
            answers = list(pool.map(ask, sorted(by_state)))
        answered, missing, left, whys, total = [], [], [], {}, 0
        for st, answer, why in answers:
            if answer is None:
                whys[st] = why
                left += by_state[st]
                continue
            listed = {t.slug: t for t in by_state[st]}
            answered.append(st)
            total += answer["total"]
            found += [_decision(r["town"], r) for r in answer["results"]
                      if isinstance(r, dict) and r.get("town") in listed]
            for t in answer.get("by_town") or []:
                if isinstance(t, dict) and t.get("town") in listed and isinstance(t.get("count"), int):
                    _count(counts, t["town"], t["count"], t.get("newest") or "", t.get("oldest") or "")
            held_not = {s for s in answer.get("missing") or [] if isinstance(s, str)}
            missing += [t for slug, t in listed.items() if slug in held_not]
        return answered, missing, left, whys, total


def _decision(slug: str, row: dict) -> dict:
    """One of decisions.csv's rows, as search_decisions gives it."""
    return {"town": slug, "date": row.get("meeting_date") or "", "board": row.get("board"), "kind": row.get("kind"),
            "decision": row.get("decision"), "meeting_page": row.get("meeting_url") or None,
            "record": row.get("minutes_url") or None, "from": row.get("source") or None,
            "recording": row.get("recording_url") or None,
            # Its document's full text, for get_document_text (a decisions.csv from before it has none).
            "document": row.get("document_sha256") or None}


def _count(counts: dict, slug: str, n: int, newest: str, oldest: str) -> None:
    """Add n matches to a town's [count, newest, oldest]."""
    c = counts.setdefault(slug, [0, "", ""])
    c[0] += n
    if newest and newest > c[1]:
        c[1] = newest
    if oldest and (not c[2] or oldest < c[2]):
        c[2] = oldest


def _date(value: str | None, name: str) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise QueryError(f"{name} should be a date as YYYY-MM-DD, not {value!r}.") from None


def _dates(date_from: str | None, date_to: str | None) -> tuple[str | None, str | None]:
    """date_from and date_to as YYYY-MM-DD, the first no later than the second."""
    start, end = _date(date_from, "date_from"), _date(date_to, "date_to")
    if start and end and start > end:
        raise QueryError(f"date_from ({start}) is after date_to ({end}): give the earlier date first.")
    return start, end


def _words(text: str | None, name: str = "text") -> list[str]:
    """text's words in lower case (document_search.words()), each once, OR in capitals among them. A QueryError,
    naming the argument (name), for text the tools refuse (document_search.refused()): each word is a pass over
    every text searched."""
    why = refused(text, name, alternatives=False)
    if why:
        raise QueryError(why)
    return list(dict.fromkeys(search_words(text)))


def _has_all(words: list[str], *fields) -> bool:
    """Whether every word starts a word in the fields: "rental" finds "rentals", "art" doesn't find "start"."""
    haystack = " ".join(str(f) for f in fields if f).lower()
    return all(re.search(r"(?<![\w'])" + re.escape(w), haystack) for w in words)


def _any_of(text: str | None) -> list[list[str]]:
    """The words of each of text's alternatives, where OR in capitals joins them (document_search.alternatives()):
    data center OR moratorium gives [["data", "center"], ["moratorium"]]. A QueryError for text the tools refuse
    (document_search.refused())."""
    why = refused(text)
    if why:
        raise QueryError(why)
    groups = [_words(part) for part in alternatives(text)]
    return [g for n, g in enumerate(groups) if g and g not in groups[:n]]


def _has_any(groups: list[list[str]], *fields) -> bool:
    """Whether the fields have every word of one of the groups (_any_of()), as _has_all() finds them."""
    return any(_has_all(g, *fields) for g in groups)


def _posted(m: dict) -> bool:
    """Whether anything of a meeting is posted: its agenda, minutes or recording, saved or only linked (a cancelled
    meeting's recording address aside, which _brief doesn't give)."""
    return bool(_documents(m) or m.get("agenda_url") or m.get("minutes_url")
                or (m.get("recording_url") and m.get("status") != "cancelled"))


def _documents(m: dict) -> list[dict]:
    return [m[k] for k in DOCUMENTS if m.get(k)]


def _meeting_fields(m: dict) -> list[tuple[str, list]]:
    """The text a search by words reads, by where it is in the meeting: board, title, and each document's
    headline, summary, decisions and items (minutes.summary)."""
    out = [("board", [m.get("board")]), ("title", [m.get("title")])]
    for kind in DOCUMENTS:
        s = (m.get(kind) or {}).get("summary") or {}
        out += [(f"{kind}.headline", [s.get("headline")]), (f"{kind}.summary", [s.get("summary")]),
                (f"{kind}.decisions", [d.get("text") for d in s.get("decisions") or []]),
                (f"{kind}.items", [i if isinstance(i, str) else json.dumps(i) for i in s.get("items") or []])]
    return out


def _meeting_text(m: dict) -> list:
    return [t for _, texts in _meeting_fields(m) for t in texts]


def _matched(words: list[str], m: dict) -> list[str]:
    """Where in a meeting the words are found, by field name (minutes.summary), so a meeting whose headline doesn't
    show why it was found says where to read: the fields that hold every word, or, where no one field does, those
    that hold any."""
    fields = _meeting_fields(m)
    return ([name for name, texts in fields if _has_all(words, *texts)]
            or [name for name, texts in fields if any(_has_all([w], *texts) for w in words)])


def _about(export: dict) -> dict:
    town = export.get("town") or {}
    return {"town": {"name": town.get("name"), "state": town.get("state"), "site": town.get("site")},
            "documentation": export.get("documentation"), "license": export.get("license")}


def _held(m: dict) -> bool:
    """Whether the record shows a meeting took place: its minutes (saved, or linked by the town where none is saved), or
    a recording of it, transcribed or matched to it with a length. Not a saved file the summary found wasn't minutes
    (is_minutes false: an agenda or a notice filed as minutes), a matched stream with no length (one yet to run, or
    that never did), or an agenda, which is posted before the meeting."""
    minutes = m.get("minutes")
    if minutes and minutes.get("is_minutes") is not False:
        return True
    if not minutes and m.get("minutes_url"):
        return True
    return bool(m.get("recording") or any(r.get("seconds") for r in m.get("recordings") or []))


def _status(m: dict, today: date) -> str | None:
    """A meeting's status as of the town's today: "held" for a "scheduled" meeting on or before today whose record shows
    it took place (_held()); "past" for one whose day has ended without that; else the export's own."""
    status, day = m.get("status"), m.get("date")
    if status != "scheduled" or not isinstance(day, str) or not day or day[:10] > today.isoformat():
        return status
    if _held(m):
        return HELD
    return PAST if day[:10] < today.isoformat() else status


def _brief(m: dict, today: date) -> dict:
    """A meeting in a list: when and where, and a link to everything else."""
    out = {k: m.get(k) for k in ("id", "date", "start_time", "board", "title", "status", "special")}
    out["status"] = _status(m, today)
    if m.get("agenda_start_time"):
        # The agenda's first page gives another start time than the listing's.
        out["agenda_start_time"] = m["agenda_start_time"]
    if m.get("listed") is False:
        out["removed_from_town_listing"] = True
    out["location"] = m.get("location")
    out["remote_url"] = m.get("remote_url")
    out["page"] = m.get("url")
    moved = _moved_from(m)
    if moved:
        out["moved_from"] = moved
    for kind in DOCUMENTS:
        doc = m.get(kind)
        # Null, not left out, when the town hasn't posted it yet.
        out[kind] = None
        if doc:
            s = doc.get("summary") or {}
            record = doc.get("url") or (m.get("recording_url") if kind == "recording" else None)
            out[kind] = {"record": record, "saved_copy": doc.get("saved_copy_url") or doc.get("transcript_url"),
                         "headline": s.get("headline"),
                         # Its full text, for get_document_text: the record to read before quoting the summary.
                         **({"document": _document(kind, doc)} if _document(kind, doc) else {})}
        elif kind != "recording" and m.get(f"{kind}_url"):
            # Posted, and linked, with no copy saved here (yet, or ever, from a portal that won't let one be downloaded).
            out[kind] = {"record": m[f"{kind}_url"], "saved_copy": None, "headline": None, "note": LINKED_NOTE}
    # A recording that isn't transcribed (or an export from before "recording"): its address. Not for a cancelled
    # meeting, whose page shows none.
    if m.get("recording_url") and not out.get("recording") and m.get("status") != "cancelled":
        out["recording"] = {"record": m["recording_url"]}
    # Each recording of the meeting (an export written before they were in it has none).
    if m.get("recordings"):
        out["recordings"] = [{k: r.get(k) for k in ("url", "title", "seconds", "part")} for r in m["recordings"]]
    if m.get("correction"):
        out["correction"] = m["correction"]
    return out


def _document(kind: str, doc: dict) -> str | None:
    """A document's id for get_document_text: an agenda's or minutes' sha256, or a recording's transcript file's
    (transcript_sha256: none for one in parts, or an export from before it)."""
    return doc.get("transcript_sha256") if kind == "recording" else doc.get("sha256")


def _whole(m: dict, today: date) -> dict:
    """A meeting whole, as the export gives it, with each summary labeled for what it is, and its status as of the town's
    today (_status())."""
    out = json.loads(json.dumps(m))
    out["status"] = _status(m, today)
    if out.get("listed") is False:
        out["removed_from_town_listing"] = True
    moved = _moved_from(out)
    if moved:
        out["moved_from"] = moved
    for kind in DOCUMENTS:
        doc = out.get(kind)
        if doc and _document(kind, doc):
            # Its full text, for get_document_text.
            doc["document"] = _document(kind, doc)
        if doc and doc.get("summary"):
            doc["summary"]["note"] = RECORDING_NOTE if kind == "recording" else SUMMARY_NOTE
            if doc["summary"].get("fact_check") == "failed":
                doc["summary"]["note"] += " " + FAILED_NOTE
        elif not doc and kind != "recording" and out.get(f"{kind}_url"):
            out[kind] = {"url": out[f"{kind}_url"], "saved_copy_url": None, "summary": None, "note": LINKED_NOTE}
    return out


def _moved_from(m: dict) -> str | None:
    """The date a meeting was first listed for, where its listing has moved it to another day since (its export's
    changes; an export written before they were in it has none)."""
    moves = [c for c in m.get("changes") or [] if c.get("field") == "date" and c.get("old")]
    first = moves[0]["old"] if moves else None
    return first if first and first != m.get("date") else None
