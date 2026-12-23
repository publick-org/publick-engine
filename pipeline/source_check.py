"""A state's archive sources checked again: each town's site read as the new-town helper reads it (step 1, what the
city uses), and what was found written as observations of the town's sources, for pipeline/coverage_state.py to
merge on a later night.

    python -m pipeline.source_check STATE --municipalities FILE --websites FILE
        (--geoids LIST | --due | --unheld) [--bucket NAME] [--network DIR] [--hours HH:MM-HH:MM] [--start-by HH:MM]
        [--threads N] [--dry-run OUT] [--today DATE]
    python -m pipeline.source_check seed STATE PROBES --municipalities FILE --websites FILE --at DATE --check NAME
        --out FILE

Which towns (one of):
- --geoids: the towns given (comma-separated geoids, @FILE with one a line, or bucket:KEY, a file of them in the
  coverage bucket).
- --due: the towns with a source whose recheck (pipeline/coverage_state.py recheck()) is due by today in the state
  (state/<st>.json in the coverage bucket); the state's towns with no sources there yet; and a source last seen with
  no reader, on a platform a reader here now reads (READ_PLATFORMS), on its own night of the next READER_SPREAD (the
  digest of its town and id), so a reader's launch is spread over that many nights.
- --unheld: every town of the state that holds nothing: no held source in the state, and no site of its own in the
  network's configs (--network).
A switched-off town (switches.json) is never checked; nor is a town with no website in --websites (columns geoid,
website), but in a state with a portal of its own (PORTALS), whose portal is still read.

A town's check: its homepage fetched with the engine's own client (pipeline/new_town.py Client: the engine's user
agent, robots.txt's Crawl-delay kept, a browser check never worked around), then the helper's find_platform() and
check_minutes(); where no reader matched, the homepage's links to its agendas or minutes, and a page of them (and
at most one under it) read for dated agenda and minutes links. In a state with a portal, the portal too.

A town whose homepage refused: its meetings looked for where they may live on a vendor's host, which can be found
without the homepage (vendor_portals()): the helper's guessed tenant, <name><st>, on CivicClerk, Legistar, PrimeGov
and IQM2; and <name>, cityof<name> and townof<name> on Granicus, and <name> on CivicWeb (Diligent Community), taken
only where the vendor's page names the town in its state ("Stamford, CT"), since a name without its state is shared
across states. A town whose name more than one of the state's municipalities has is guessed at nowhere: its tenant
could be the other's. BoardDocs isn't guessed: its sites are named for districts, not towns. These requests are
paced and stopped as every other (below), and only a refused homepage's town makes them.
A Granicus or CivicWeb site found so is readable, its documents not counted: which of its views or boards hold
the town's agendas and minutes is a person's to set in its table. A run that stops during the guesses keeps the
homepage's refusal, and a guess that fails says nothing.

Each source the check saw gets one observation (the format pipeline/coverage_state.py merge() reads): {geoid,
source, at, check, result: readable | refused | error, code, host, website, platform, vendor, reader,
reader_exists, listing_url, docs_found, newest, cause}. A source is named as the archive names it
(pipeline/document_archive.py vendor_of()): its scope, its kind, and the reader's vendor where the reader has one,
else the host its documents are on. The rules from a town's check to its sources:
- each reader the helper found gives a source for each kind it lists (both, where it can't tell); where several
  give the same source (a CivicPlus site's Agenda Center, Archive Center and calendar are on one host), it names
  one that listed documents over one that listed none;
- with no reader, the listing read gives a source for each kind it has dated documents of, at their host (named as
  the archive names a source on a vendor's host); a listing with no dated documents, or no listing, gives nothing:
  this check never says nothing is posted ("none"), since a page of boards, documents it can't date, or a list a
  script builds all look the same to it as a page with nothing on it;
- a refusal (a browser check or a network block, as pipeline/http.py tells them from an answer's status and
  page, or a host asking to wait) counts against the sources on the host that gave it; robots.txt's rules aren't
  a refusal (its Crawl-delay is kept); one of the homepage, against every source the
  state has on that host, or the site's minutes source if none;
- a homepage that didn't answer is an error, which confirms nothing either way;
- a source the state has on the homepage's host, refused when last seen and not seen in this check, is readable:
  the host answered;
- a check that was partial (a request to the town's own host, or to a vendor its homepage links, not sent because
  it was stopped earlier in the run; a step of the helper that failed; a helper result this module doesn't know)
  ends no refusal, and a reader it found that listed nothing says nothing. A request not sent to a vendor the
  helper only guessed at (a tenant named for the town) leaves the check whole.

Pacing: requests to one host are kept DELAY apart (or its Crawl-delay, where longer) across the run's threads, and
requests to one group too: a vendor's hosts are one group (VENDORS, by host suffix); any other host is grouped by
the /24 of the address it resolves to, so towns on one hosting company's servers share one pace. The pace is the
run's own: two runs at once don't share it, so runs are to be started one after another (a chain of jobs, each
starting when the one before ends).

Stopping:
- a host that refuses is asked nothing more in the run (the town that was refused carries on with its other hosts);
- a group that answers a 429 or asks to wait past the client's cap is asked nothing more (a refusal stops only its
  host: the helper asks vendors for tenants a town may not have); a town that would have asked it is checked
  without it (partial);
- once too_limited() (two vendors, or a share of the groups seen, have asked to wait: the run's own address is
  likely being limited), no town is started;
- no town is started outside --hours, or after --start-by, nor within TOWN_MARGIN of the hours' end, and nothing is
  asked after the end, nor after a SIGTERM; a town cut short by these has no observations.

Written: the observations to the coverage bucket as they're made, in parts (PART_TOWNS towns, or PART_SECONDS),
each its own key, observations/<st>/<date>/recheck-<run>-<attempt>-<part>.jsonl.gz, so a job stopped part way
keeps what it found and a retried job's keys are new. A dry run writes them to OUT. Logged: a line for each source
observed, or each town that gave none, and a line of counts at the end.

seed: the same observations from a file of the helper's step-1 results (one JSON line a town, as an earlier run
recorded them: state, town, website, result, refused, readers, listing_url, ...), joined to the municipalities by
their website, with the check name and day given.
"""

from __future__ import annotations

import argparse
import collections
import csv
import gzip
import hashlib
import html
import itertools
import json
import math
import os
import re
import signal
import socket
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import archive_coverage as ac
from pipeline import dates, http, iqm2, legistar, linkpage, opengov
from pipeline import new_town as nt
from pipeline.http import FetchError, HostLimiter, gate_slug

CHECK = "recheck"
DELAY = 1.5             # seconds between two requests to one host, or one group
RETRIES = 1
# The helper's bound on a Revize site's pages, lowered for a check: the boards' pages it finds are enough.
REVIZE_PAGES = 40
# The run stops when this many vendors' groups, or this share of the groups it has asked (and at least
# LIMITED_MIN), have asked to wait.
LIMITED_VENDORS, LIMITED_SHARE, LIMITED_MIN = 2, 0.1, 3
TOWN_MARGIN = timedelta(minutes=20)
DEFAULT_HOURS = "14:35-07:30"
DEFAULT_START_BY = "06:00"
READER_SPREAD = 14
NEW_TOWN_PERIOD = 30
THREADS = 8
PART_TOWNS, PART_SECONDS = 50, 600
OBSERVATIONS = "observations"
# The exit status of a run refused for the time it started: nothing was done, and the job says so.
OUTSIDE_HOURS = 3
REFUSED_KINDS = {"browser check": "browser_check", http.BROWSER_CHECK_KIND: "browser_check",
                 "block": "network_block", http.NETWORK_BLOCK_KIND: "network_block",
                 http.RATE_LIMITED_KIND: "rate_limited"}


@dataclass(frozen=True)
class Portal:
    """A state's own portal of its municipalities' meetings: its host, its reader's vendor (the source's place),
    the pace it's read at, and how a town's meetings there are counted."""
    host: str
    vendor: str
    delay: float


# Rhode Island's Open Meetings portal shows a browser check to a fast reader.
PORTALS = {"RI": Portal("opengov.sos.ri.gov", "opengov", 5.0)}

VENDORS = {  # a host's suffix -> its group, and the vendor an observation names
    "civicclerk.com": "civicclerk", "legistar.com": "legistar", "legistar1.com": "legistar",
    "primegov.com": "primegov", "granicus.com": "granicus", "iqm2.com": "granicus", "civicplus.com": "civicplus",
    "revize.com": "revize", "laserfiche.com": "laserfiche", "boarddocs.com": "boarddocs", "boardbook.org": "boardbook",
    "civicweb.net": "diligent", "diligent.community": "diligent", "highbond.com": "diligent",
    "opengov.sos.ri.gov": "opengov", "municodemeetings.com": "municode", "ecode360.com": "ecode360",
    "civiclive.com": "civiclive", "virtualtownhall.net": "vts", "vt-s.net": "vts", "govoffice.com": "govoffice",
    "google.com": "google", "googleusercontent.com": "google", "wixsite.com": "wix", "squarespace.com": "squarespace",
}

# A host's suffix -> the vendor the archive names a source on it by (the reader's vendor, Reader.vendor in each
# pipeline/fetch_*_meetings.py), where a reader of the engine's reads it: a listing found on such a host is that
# vendor's source, as the archive will name it.
ARCHIVE_VENDORS = {
    "iqm2.com": "iqm2", "civicweb.net": "diligent", "diligent.community": "diligent", "highbond.com": "diligent",
    "drive.google.com": "google-drive", "boardbook.org": "boardbook", "laserfiche.com": "laserfiche",
    "civiclive.com": "civiclive", "opengov.sos.ri.gov": "opengov", "finalsite.com": "finalsite",
    "sharpschool.com": "sharpschool", "sharpschool.net": "sharpschool",
}

# Marks on a homepage, for the platform of a site no reader matched.
MARKS = [
    ("CivicPlus", r"civicplus|/AgendaCenter|/Archive\.aspx"),
    ("Revize", r"RZ\.webspace|revize\.com|cms\d*\.revize"),
    ("Virtual Towns & Schools", r"virtualtownhall\.net|vt-s\.net|Virtual Towns (?:&|&amp;) Schools"),
    ("Catalis GovOffice", r"govoffice\d*\.com|GovOffice|/index\.asp\?SEC="),
    ("Granicus GovAccess", r"govaccess|visioninternet|vision\s*internet"),
    ("CivicLive", r"civiclive\.com"),
    ("ProudCity", r"wp-proud-core"),
    ("Municode Meetings", r"municodemeetings\.com"),
    ("Granicus", r"[\w-]+\.granicus\.com"),
    ("IQM2", r"\.iqm2\.com"),
    ("Legistar", r"\.legistar\.com"),
    ("CivicClerk", r"civicclerk\.com"),
    ("PrimeGov", r"primegov\.com"),
    ("BoardDocs", r"boarddocs\.com"),
    ("Diligent Community", r"civicweb\.net|diligent\.community|community\.highbond\.com"),
    ("Laserfiche", r"/WebLink/|laserfiche"),
    ("Google Drive", r"drive\.google\.com/(?:drive/)?folders"),
    ("WordPress", r"/wp-content/|/wp-json/"),
    ("Drupal", r'content="Drupal|/sites/default/files/|drupal-settings-json'),
    ("Wix", r"wixstatic|_wixCssImports|wix\.com"),
    ("Squarespace", r"squarespace"),
    ("SharpSchool", r"sharpschool"),
    ("Finalsite", r"finalsite"),
    ("DotNetNuke", r"DotNetNuke|dnn_ctr"),
]


@dataclass(frozen=True)
class Reader:
    """A reader the helper finds (its key in NewTown.site): its name in the state, its platform, its meeting source
    (pipeline/meeting_sources.py, whose reader's vendor is the source's place), whether its settings are a
    person's to set, and the kinds it lists (None: both, or it can't tell)."""
    name: str
    platform: str
    source: str | None = None
    by_hand: bool = False
    kinds: tuple[str, ...] | None = None


READERS = {
    "agenda_center": Reader("agenda_center", "CivicPlus"),
    "archive": Reader("archive", "CivicPlus", kinds=("minutes",)),
    "civicplus_calendar": Reader("civicplus_calendar", "CivicPlus", kinds=("agendas",)),
    "civicclerk": Reader("civicclerk", "CivicClerk"),
    "legistar": Reader("legistar", "Legistar"),
    "primegov": Reader("primegov", "PrimeGov"),
    "proudcity": Reader("proudcity", "ProudCity", "proudcity"),
    "wordpress": Reader("wordpress", "WordPress", "wordpress"),
    "laserfiche": Reader("laserfiche", "Laserfiche", "laserfiche"),
    "civiclive": Reader("civiclive", "CivicLive", "civiclive"),
    "revize": Reader("revize", "Revize", "revize", by_hand=True),
    "revize_calendar": Reader("revize_calendar", "Revize", "revize_calendar", by_hand=True),
    # Found only past a refused homepage (vendor_portals()): each read from a table written by hand.
    "granicus": Reader("granicus", "Granicus", "granicus", by_hand=True),
    "iqm2": Reader("iqm2", "IQM2", "iqm2", by_hand=True),
    "civicweb": Reader("civicweb", "Diligent Community", "civicweb", by_hand=True),
}
# What else the helper's step 1 keeps in NewTown.site. A key in neither list is a reader this module doesn't know:
# the check is partial.
NOT_READERS = frozenset({"base_url", "boards", "calendars", "colors", "colors_how", "home", "minutes", "platforms",
                         "resets", "school_site", "seeclickfix"})
# The platforms a reader above reads: a source on one, last seen with no reader, is due again (--due).
READ_PLATFORMS = frozenset(r.platform for r in READERS.values())
PAGE_OF_LINKS = Reader("by hand", "page of links", by_hand=True)
PAGE_OF_LINKS_MEETINGS = 3

AGENDA = re.compile(r"\bagendas?\b", re.I)
MINUTES = re.compile(r"\bminutes\b", re.I)
# A link to a document (on a page of documents).
DOC = re.compile(r"\.(?:pdf|docx?)(?:$|\?)|/DocumentCenter/View/|/AgendaCenter/ViewFile/|/Archive\.aspx\?ADID|"
                 r"DownloadFile|/download|/files/|/uploads/|/Docs/|/documents?/|drive\.google\.com/file", re.I)
# A link that is a file, never a page listing documents.
FILE = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?)(?:$|\?)|/DocumentCenter/View/|/ViewFile/|DownloadFile|"
                  r"drive\.google\.com/file", re.I)


class Skipped(FetchError):
    """A request not sent because the run is stopping: the town's check is cut short."""


class NotAsked(FetchError):
    """A request not sent because its host or group was stopped earlier in the run: the town's check goes on
    without it."""


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def _address(website: str | None) -> str:
    website = str(website or "")
    return website if website.startswith("http") else "https://" + website


def vendor_group(host: str) -> str | None:
    """The vendor a host is one of (VENDORS, by suffix), or None."""
    host = (host or "").lower()
    return next((g for suffix, g in VENDORS.items() if host == suffix or host.endswith("." + suffix)), None)


def archive_place(host: str) -> str:
    """A source's place for documents on a host, as the archive names it: its reader's vendor, else the host."""
    host = (host or "").lower()
    vendor = next((v for suffix, v in ARCHIVE_VENDORS.items() if host == suffix or host.endswith("." + suffix)), None)
    return gate_slug(vendor or host)


def portal_of(host: str) -> Portal | None:
    return next((p for p in PORTALS.values() if p.host == (host or "").lower()), None)


class Pace:
    """The run's pacing and stops, shared by its threads. Each request waits its host's turn and its group's, and a
    stopped host or group is asked nothing more. stop() takes no lock, so a signal handler may call it."""

    def __init__(self, directory: Path, resolve=socket.gethostbyname, deadline: datetime | None = None,
                 now=lambda: datetime.now(timezone.utc)):
        self.limiter = HostLimiter(directory)
        self.resolve, self.deadline, self.now = resolve, deadline, now
        self.lock = threading.Lock()
        self.dns: dict[str, str] = {}
        self.stopped_groups: dict[str, str] = {}
        self.limited_groups: set[str] = set()
        self.groups_seen: set[str] = set()
        self.refused_hosts: dict[str, int] = {}
        self.ids = itertools.count(1)
        self.stopping: str | None = None
        self._stop = threading.Event()

    def group(self, host: str) -> str:
        host = (host or "").lower()
        if found := vendor_group(host):
            return found
        with self.lock:
            known = self.dns.get(host)
        if known is None:
            try:
                known = "net-" + self.resolve(host).rsplit(".", 1)[0]
            except OSError:
                known = host
            with self.lock:
                self.dns[host] = known
        return known

    def stop(self, why: str) -> None:
        if not self._stop.is_set():
            self.stopping = why
            self._stop.set()

    def stopped(self) -> str | None:
        if not self._stop.is_set() and self.deadline and self.now() >= self.deadline:
            self.stop(f"the hours ended at {self.deadline:%H:%M} UTC")
        return self.stopping if self._stop.is_set() else None

    def why_stopped(self, host: str, asker: int) -> tuple[str, str] | None:
        """Why a request to host isn't sent, and whether the run is stopping ("run"), the asker's own check was
        refused by the host earlier ("own"), or the host or its group was stopped by another's ("other")."""
        if why := self.stopped():
            return why, "run"
        host = host.lower()
        group = self.group(host)
        with self.lock:
            self.groups_seen.add(group)
            if host in self.refused_hosts:
                return f"{host} refused earlier in the run", "own" if self.refused_hosts[host] == asker else "other"
            if group in self.stopped_groups:
                return self.stopped_groups[group], "other"
        return None

    def refused(self, host: str, asker: int) -> None:
        """A host refused: it's asked nothing more."""
        with self.lock:
            self.refused_hosts.setdefault(host.lower(), asker)

    def limited(self, host: str) -> None:
        """A host asked to wait (a 429, or longer than the client waits): its group is asked nothing more."""
        group = self.group(host)
        with self.lock:
            self.limited_groups.add(group)
            self.stopped_groups.setdefault(group, f"{group} asked to wait earlier in the run")

    def too_limited(self) -> bool:
        with self.lock:
            vendors = sum(1 for g in self.limited_groups if g in VENDORS.values())
            share = max(LIMITED_MIN, math.ceil(len(self.groups_seen) * LIMITED_SHARE))
            return vendors >= LIMITED_VENDORS or len(self.limited_groups) >= share


class Client(nt.Client):
    """The helper's client, its requests paced by host and group across the run's threads (the run's limiter),
    noting each refusal it's given, and stopping where the run stops."""

    def __init__(self, pace: Pace):
        super().__init__(delay=DELAY)
        self.retries = RETRIES
        self.limiter = pace.limiter
        self.pace = pace
        self.id = next(pace.ids)
        self.refusals: list[dict] = []
        # Requests not sent because their host or group was stopped by another town's check: (host, why).
        self.partial: list[tuple[str, str]] = []
        self.skipped: str | None = None
        # Requests really sent, and the host the last one went to (a redirect's hop included).
        self.sends, self.last_host = 0, None
        send = self.session.send

        def counted(request, **kwargs):
            self.sends, self.last_host = self.sends + 1, _host(request.url)
            return send(request, **kwargs)
        self.session.send = counted

    def _wait(self, host, lane, crawl_delay=None, where=None):
        if stopped := self.pace.why_stopped(host, self.id):
            why, kind = stopped
            if kind == "run":
                self.skipped = self.skipped or why
                raise Skipped(f"{where or host}: not asked: {why}", None, "skipped")
            if kind == "other":
                self.partial.append((host.lower(), why))
            raise NotAsked(f"{where or host}: not asked: {why}", None, "not_asked")
        group = self.pace.group(host)
        portal = portal_of(host)
        if portal:
            crawl_delay = max(crawl_delay or 0, portal.delay)
        super()._wait(host, lane, crawl_delay, where)
        if group != host.lower():
            self.pace.limiter.wait("group-" + group, max(DELAY, crawl_delay or 0))
        if why := self.pace.stopped():
            # The run stopped while this request waited its turn.
            self.skipped = self.skipped or why
            raise Skipped(f"{where or host}: not asked: {why}", None, "skipped")

    def _refusal(self, host: str, code: str, url: str, status=None) -> None:
        self.refusals.append({"host": host, "code": code, "url": url, **({"status": status} if status else {})})
        if code == "rate_limited":
            self.pace.limited(host)
        else:
            self.pace.refused(host, self.id)

    def get(self, url, *args, **kwargs):
        sent = self.sends
        try:
            response = super().get(url, *args, **kwargs)
        except (Skipped, NotAsked):
            raise
        except http.RateLimited as e:
            if self.sends == sent:
                # Held back before it was sent (another town's request was asked to wait): not this town's refusal.
                self.partial.append((_host(url), f"{_host(url)} was asked to wait earlier in the run"))
                raise NotAsked(str(e), None, "not_asked") from e
            self._refusal(self.last_host or _host(url), "rate_limited", url, e.status)
            raise
        except nt.BrowserCheck as e:
            # Raised for the page that showed it, which a redirect may have taken to another host.
            self._refusal(_host(str(e)) or _host(url), "browser_check", str(e) or url)
            raise
        except FetchError as e:
            if code := refusal_code(e):
                # The host that answered: a redirect's last hop, where the request was sent.
                self._refusal((self.last_host if self.sends > sent else None) or _host(url), code, url, e.status)
            raise
        return response


def refusal_code(error: Exception) -> str | None:
    """The reason code (pipeline/archive_coverage.py REASONS) of a request's failure that is a refusal, or None."""
    if isinstance(error, (Skipped, NotAsked)):
        return None
    if isinstance(error, nt.BrowserCheck):
        return "browser_check"
    if isinstance(error, http.RateLimited) or getattr(error, "status", None) == 429:
        return "rate_limited"
    if isinstance(error, FetchError):
        # pipeline/http.py's own kinds: a browser check or block page on a 403, 429 or 503 (or Cloudflare's
        # challenge header), never the words alone on a page that answered, nor on any other error.
        return REFUSED_KINDS.get(error.kind or "")
    return None


# ---- A town's check -----------------------------------------------------------------------------------------------

def doc_date(text: str, url: str, today: date) -> date | None:
    for candidate in (text, urlsplit(url).path.rsplit("/", 1)[-1], url):
        try:
            found = dates.find_date(candidate)
        except Exception:
            found = None
        if found and date(2000, 1, 1) <= found <= today + timedelta(days=90):
            return found
    return None


def kind_of(text: str, url: str) -> str | None:
    """"minutes" or "agenda", by the link's label, then its file's name, then its folders (a folder named for both,
    "Agendas & Minutes", says nothing)."""
    path = urlsplit(url).path.replace("%20", " ").replace("_", " ").replace("-", " ")
    folders, name = path.rsplit("/", 1) if "/" in path else ("", path)
    for part in (text, name, urlsplit(url).query.replace("_", " ").replace("-", " "), folders):
        minutes, agenda = bool(MINUTES.search(part)), bool(AGENDA.search(part))
        if minutes != agenda:
            return "minutes" if minutes else "agenda"
        if minutes and part is not folders:
            return "minutes"
    return None


def page_kind(page: str, url: str) -> str | None:
    """What a page is, by its address and title: "minutes", "agenda", "document" (both), or None."""
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
    named = f"{urlsplit(url).path} {title.group(1) if title else ''}".replace("-", " ").replace("_", " ")
    return ("document" if MINUTES.search(named) and AGENDA.search(named)
            else "minutes" if MINUTES.search(named) else "agenda" if AGENDA.search(named) else None)


def dated_docs(page: str, url: str, today: date) -> list[dict]:
    """The page's links to dated agendas and minutes files, of any age. A link labelled only with its date is what
    the page is: minutes on a page of minutes, an agenda on one of agendas, a "document" on a page of both."""
    kind = page_kind(page, url)
    found = []
    for link in linkpage.links_in(page, url):
        text = link["text"] or ""
        what = kind_of(text, link["url"]) or kind
        if not what or not DOC.search(link["url"]):
            continue
        if day := doc_date(text, link["url"], today):
            found.append({"kind": what, "date": day.isoformat(), "url": link["url"]})
    return found


def listing_links(page: str, page_url: str) -> list[str]:
    """The homepage's links to its agendas or minutes, best first: one naming both, then minutes, then agendas."""
    base = nt.site_domain(_host(page_url))
    scored = []
    for link in linkpage.links_in(page, page_url):
        text, url = link["text"] or "", link["url"]
        if FILE.search(url):
            continue
        both = bool(AGENDA.search(text) and MINUTES.search(text)) or bool(
            re.search(r"agendas?[-_ ]*(?:&|and|-)?[-_ ]*minutes", url, re.I))
        score = 3 if both else 2 if MINUTES.search(text) else 1 if AGENDA.search(text) else 0
        if not score and re.search(r"agenda|minutes", urlsplit(url).path, re.I):
            score = 1
        if score:
            scored.append((-score, nt.site_domain(_host(url)) != base, url))
    return list(dict.fromkeys(u for _, _, u in sorted(scored)))


def page_reader(page: str, url: str, today: date) -> int:
    """How many meetings of the last year with an agenda or minutes the page-of-links reader finds on a page."""
    since = (today - timedelta(days=365)).isoformat()
    try:
        found, _ = linkpage.meetings(page, url, {"body": "Board", "since": since})
    except Exception:
        return 0
    return sum(1 for m in found if m["date"] >= since and (m.get("agenda_url") or m.get("minutes_url")))


def get_text(client: Client, url: str) -> str | None:
    """A page's text, or None (a refusal is noted by the client)."""
    try:
        response = client.get(url)
    except Skipped:
        raise
    except Exception:
        return None
    return response.text


def reader_docs(site: dict) -> dict[str, list[dict]]:
    """Dated agendas and minutes, with their links, from what each of the helper's readers listed, by reader."""
    found: dict[str, list[dict]] = collections.defaultdict(list)
    base = site.get("base_url") or ""
    for r in site.get("agenda_center") or []:
        found["agenda_center"].append({"kind": "agenda", "date": r.get("date"), "url": r.get("agenda_url") or base})
        if r.get("minutes_url"):
            found["agenda_center"].append({"kind": "minutes", "date": r.get("date"), "url": r["minutes_url"]})
    cc = site.get("civicclerk")
    for e in (cc or {}).get("events", []):
        files = nt.civicclerk.documents(e, cc["api_url"])
        for kind in ("agenda", "minutes"):
            if f"{kind}_url" in files:
                found["civicclerk"].append({"kind": kind, "date": str(e.get("startDateTime") or "")[:10],
                                            "url": files[f"{kind}_url"]})
    for e in (site.get("legistar") or {}).get("events", []):
        for kind, key in (("agenda", "EventAgendaFile"), ("minutes", "EventMinutesFile")):
            if e.get(key):
                found["legistar"].append({"kind": kind, "date": (e.get("EventDate") or "")[:10], "url": e[key]})
    pg = site.get("primegov")
    for m in (pg or {}).get("meetings", []):
        files = nt.primegov.documents(m, pg["client"])
        for kind in ("agenda", "minutes"):
            if f"{kind}_url" in files:
                found["primegov"].append({"kind": kind, "date": str(m.get("dateTime") or "")[:10],
                                          "url": files[f"{kind}_url"]})
    if docs := (site.get("iqm2") or {}).get("docs"):
        found["iqm2"] += docs
    return {k: [d for d in v if d["date"]] for k, v in found.items()}


def reader_url(key: str, site: dict) -> str | None:
    """Where a reader the helper found reads, for its host where it lists no documents."""
    value = site.get(key)
    if key in ("civicplus_calendar", "agenda_center", "archive"):
        return site.get("base_url")
    if key == "civicclerk" and isinstance(value, dict) and value.get("api_url"):
        return value["api_url"]
    if key in ("legistar", "primegov") and isinstance(value, dict) and value.get("client"):
        return f"https://{value['client']}.{key}.com"
    if isinstance(value, dict):
        for field in ("portal_url", "site_url", "index_url", "url"):
            if value.get(field):
                return value[field]
    return site.get("base_url")


def summarize_docs(docs: list[dict], today: date) -> dict:
    """For each kind: the last year's count, the newest date, the count of any age, and the hosts its documents
    are on, most first. A document of unknown kind counts toward both."""
    since, until = (today - timedelta(days=365)).isoformat(), (today + timedelta(days=60)).isoformat()
    out = {}
    for kind, plural in (("agenda", "agendas"), ("minutes", "minutes")):
        mine = [d for d in docs if d["kind"] in (kind, "document") and d["date"] <= until]
        days = sorted(d["date"] for d in mine)
        out[plural] = sum(1 for d in days if since <= d <= today.isoformat())
        out[f"newest_{plural}"] = days[-1] if days else None
        out[f"all_{plural}"] = len(days)
        out[f"hosts_{plural}"] = [h for h, _ in collections.Counter(_host(d.get("url")) for d in mine
                                                                    if d.get("url")).most_common()]
    return out


def ri_like_portal(client: Client, town: dict, portal: Portal, out: dict, today: date) -> None:
    """A state portal's meetings for the town this year: its completed meetings of the last 30 days and its upcoming
    ones (pipeline/opengov.py's feeds). Only meetings found say anything: none found in that window says nothing."""
    window = (today - timedelta(days=30), today)
    found = []
    for feed, win in (("completed", window), ("upcoming", None)):
        url = opengov.feed_url(feed, town["name"], win)
        try:
            found += [m for m in opengov.parse_feed(client.get(url).text) if m["date"] >= f"{today.year}-01-01"]
        except Skipped:
            raise
        except (FetchError, nt.BrowserCheck, ValueError) as e:
            if not refusal_code(e):
                out["portal_error"] = str(e)[:200]
            return
    out["portal"] = len(found)


def marks(page: str) -> list[str]:
    head = page[:300_000]
    return [name for name, mark in MARKS if re.search(mark, head, re.I)]


def check_town(town: dict, client: Client, today: date) -> dict:
    """A town's check: what step 1 of the new-town helper finds on its site. town: {geoid, name, state, website}.
    Its result: "read", "refused" (the homepage), "homepage error", "no website", "skipped" (the run stopped), or
    "error" (this check failed: nothing is observed)."""
    out = {"geoid": town["geoid"], "name": town["name"], "website": town.get("website")}
    started = time.time()
    try:
        portal = PORTALS.get(town["state"].upper())
        if portal:
            ri_like_portal(client, town, portal, out, today)
        if not town.get("website"):
            out["result"] = "no website"
            return out
        url = _address(town["website"])
        out["site_host"] = _host(url)
        try:
            home = client.get(url)
        except Skipped:
            raise
        except NotAsked as e:
            # Its host was refused in another town's check: this town's isn't checked tonight.
            out["result"], out["error"] = "skipped", str(e)[:300]
            return out
        except Exception as e:
            out["result"] = "refused" if refusal_code(e) else "homepage error"
            out["error"] = str(e)[:300]
            if out["result"] == "refused":
                guess_portals(town, client, out, today)
            return out
        page = home.text
        out["home_page"] = page[:300_000]
        out["home_url"] = home.url
        out["site_host"] = _host(home.url) or out["site_host"]
        out["marks"] = marks(page)
        helper = nt.NewTown(town["name"], town["state"].upper(), home.url, today=today)
        try:
            nt.find_platform(helper, client)
            nt.check_minutes(helper, client, sample=2)
        except Skipped:
            raise
        except nt.BrowserCheck:
            out["partial"] = "the helper was refused"
        except nt.Stop as e:
            out["stopped"] = str(e)[:300]
        except Exception as e:
            out["partial"] = f"the helper failed: {type(e).__name__}: {str(e)[:200]}"
        site = helper.site
        unknown = sorted(k for k, v in site.items() if v and k not in READERS and k not in NOT_READERS)
        if unknown:
            out["partial"] = f"helper results not known here: {', '.join(unknown)}"
        out["readers"] = [k for k in READERS if k != "civicplus_calendar" and site.get(k)]
        if any(c.get("chosen") for c in site.get("calendars") or []):
            out["readers"].append("civicplus_calendar")
        out["reader_urls"] = {k: reader_url(k, site) for k in out["readers"]}
        if (site.get("laserfiche") or {}).get("browser_check"):
            client.refusals.append({"host": _host(site["laserfiche"].get("portal_url")), "code": "browser_check"})
        docs = reader_docs(site)
        out["reader_docs"] = {k: summarize_docs(v, today) for k, v in docs.items()}
        if not out["readers"]:
            listing(client, page, home.url, out, today)
        out["result"] = "read"
    except Skipped as e:
        out["result"], out["error"] = "skipped", str(e)[:300]
    except Exception as e:
        out["result"], out["error"] = "error", f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        out["refused"] = client.refusals
        out["requests"] = client.request_count
        out["seconds"] = round(time.time() - started)
        if why := next((w for h, w in client.partial if mattered(h, out.get("site_host"), out.get("home_page"))),
                       None):
            out["partial"] = out.get("partial") or why
        out.pop("home_page", None)
        if client.skipped and out.get("result") != "skipped":
            out["result"], out["error"] = "skipped", client.skipped
    return out


# ---- Past a refused homepage: the town's meetings on a vendor's host ----------------------------------------------

GRANICUS_NAMES = ("{name}", "cityof{name}", "townof{name}")
# Capitalized words that may come before a town's name without being part of another's ("Town of Andover").
LEAD_WORDS = {"of", "the", "town", "city", "welcome", "to", "in"}


def tenant_names(town: dict) -> tuple[str, str]:
    """The names a vendor's tenant may have for a town: its name's letters ('easthartford'), and those with its
    state's ('easthartfordct', the helper's guess)."""
    name = re.sub(r"[^a-z]", "", town["name"].lower())
    return name, name + town["state"].lower()


def names_town(page: str, town: dict) -> bool:
    """Whether a vendor's page names the town in its state: "Stamford, CT", "Hartford CT 06103", "Town of Andover,
    Connecticut". A tenant named without its state may be another state's town of the name."""
    text = " ".join(re.sub(r"<[^>]+>", " ", html.unescape(page or "")).split())
    st = town["state"].upper()
    state = nt.STATES[st].name if st in nt.STATES else st
    name = r"[\s-]+".join(re.escape(w) for w in re.split(r"[\s-]+", town["name"].strip()))
    for found in re.finditer(rf"(?i:\b{name}\b)[\s,]+(?:{st}\b|(?i:{re.escape(state)})\b)", text):
        before = re.search(r"([\w.'-]+)[\s-]*$", text[:found.start()])
        word = before.group(1) if before else ""
        # "North Andover, MA" isn't Andover: a capitalized word before the name is part of another's.
        if not word[:1].isupper() or word.lower() in LEAD_WORDS:
            return True
    return False


def _iqm2(client, town: dict, today: date) -> dict | None:
    host = f"{tenant_names(town)[1]}.iqm2.com"
    url = iqm2.calendar_url(host, today - timedelta(days=365), today + timedelta(days=60))
    rows = iqm2.parse_calendar(client.get(url).text, host)
    if not rows:
        return None  # no such portal answers with its error page
    docs = [{"kind": kind, "date": r["date"], "url": r[f"{kind}_url"]}
            for r in rows for kind in ("agenda", "minutes") if r.get(f"{kind}_url")]
    return {"url": f"https://{host}/Citizens/", "meetings": len(rows), "docs": docs}


def _granicus(client, town: dict, today: date) -> dict | None:
    for name in GRANICUS_NAMES:
        url = f"https://{name.format(name=tenant_names(town)[0])}.granicus.com/"
        try:
            response = client.get(url)
        except Skipped:
            raise
        except (FetchError, nt.BrowserCheck):
            continue  # no such site answers Not Found
        if "/core/error/" not in urlsplit(response.url).path.lower() and names_town(response.text, town):
            return {"url": url}
    return None


def _civicweb(client, town: dict, today: date) -> dict | None:
    url = f"https://{tenant_names(town)[0]}.civicweb.net/Portal/"
    response = client.get(url)  # no such portal's host has no address
    return {"url": url} if names_town(response.text, town) else None


def _civicclerk(client, town: dict, today: date) -> dict | None:
    api = f"https://{tenant_names(town)[1]}.api.civicclerk.com/v1"
    events = nt.read_civicclerk(client, api, today)
    return {"api_url": api, "portal_url": api.replace(".api.", ".portal.").removesuffix("/v1"),
            "events": events} if events else None


def _legistar(client, town: dict, today: date) -> dict | None:
    name = tenant_names(town)[1]
    events = nt.read_legistar(client, legistar.api_url(name), today)
    return {"client": name, "events": events} if events else None


def _primegov(client, town: dict, today: date) -> dict | None:
    name = tenant_names(town)[1]
    meetings = nt.read_primegov(client, name, today)
    return {"client": name, "meetings": meetings} if meetings else None


# The guesses, in order: the helper's own readers at its tenant name, then the vendors read by hand.
GUESSES = (("civicclerk", _civicclerk), ("legistar", _legistar), ("primegov", _primegov), ("iqm2", _iqm2),
           ("granicus", _granicus), ("civicweb", _civicweb))


def vendor_portals(town: dict, client: Client, out: dict, today: date) -> None:
    """A town whose homepage refused: its readers found on vendors' hosts, as check_town() gives a read homepage's
    (readers, reader_urls, reader_docs). A town not known to have a name of its own in the state (select()'s
    name_repeats) is guessed at nowhere. A guess that fails is left out, and noted."""
    if town.get("name_repeats") is not False:
        out["portals"] = f"not guessed: {town['name']} may name more than one of the state's municipalities"
        return
    site: dict = {}
    failed, not_asked = [], len(client.partial)
    for key, find in GUESSES:
        try:
            found = find(client, town, today)
        except Skipped:
            raise
        except (FetchError, nt.BrowserCheck):
            found = None  # no such tenant, or a refusal the client has noted
        except Exception as e:  # an answer the reader can't read: this guess says nothing
            failed.append(f"{key}: {type(e).__name__}")
            found = None
        if client.skipped:
            raise Skipped(client.skipped, None, "skipped")
        if found:
            site[key] = found
    out["readers"] = [k for k in READERS if site.get(k)]
    out["reader_urls"] = {k: reader_url(k, site) for k in out["readers"]}
    out["reader_docs"] = {k: summarize_docs(v, today) for k, v in reader_docs(site).items()}
    note = ", ".join(READERS[k].platform for k in out["readers"]) or "none found"
    if len(client.partial) > not_asked:
        note += f"; {len(client.partial) - not_asked} requests not asked (their vendor was stopped earlier)"
    if failed:
        note += f"; failed: {', '.join(failed)}"
    out["portals"] = note


def guess_portals(town: dict, client: Client, out: dict, today: date) -> None:
    """vendor_portals(), for check_town(): whatever the guesses do, the homepage's refusal stands. A run that stops
    during them leaves the town refused, its portals not looked for."""
    try:
        vendor_portals(town, client, out, today)
    except Skipped as e:
        for key in ("readers", "reader_urls", "reader_docs"):
            out.pop(key, None)
        out["portals"] = f"cut short: {str(e)[:200]}"
        client.skipped = None  # the refusal was seen before the run stopped: it's kept
    except Exception as e:  # a bug here mustn't lose the refusal
        for key in ("readers", "reader_urls", "reader_docs"):
            out.pop(key, None)
        out["portals"] = f"failed: {type(e).__name__}: {str(e)[:200]}"


def mattered(host: str, site_host: str | None, page: str | None) -> bool:
    """Whether a request not sent to host leaves a town's check partial: it was to the town's own host, or to a
    vendor whose host the homepage links. The helper's guesses at a vendor (a tenant named for the town) don't."""
    host = (host or "").lower()
    if not site_host or host == site_host or nt.site_domain(host) == nt.site_domain(site_host):
        return True
    suffix = next((s for s in VENDORS if host == s or host.endswith("." + s)), None)
    return bool(page) and ((suffix and suffix in page.lower()) or host in page.lower())


def listing(client: Client, page: str, page_url: str, out: dict, today: date) -> None:
    """Where no reader matched: the homepage's best links to agendas or minutes, read until one lists dated
    documents. listing_url is the page read last, listing_read whether any was."""
    candidates = listing_links(page, page_url)[:2]
    out["listing_links"] = len(candidates)
    for link in candidates:
        text = get_text(client, link)
        if text is None:
            out["listing_unread"] = out.get("listing_unread", 0) + 1
            if "listing_url" not in out and any(r.get("host") == _host(link) for r in client.refusals):
                # A listing its host refused: the refusal counts against it, unless another is read.
                out["listing_url"] = link
            continue
        out["listing_read"], out["listing_url"] = True, link
        listed = dated_docs(text, link, today)
        out["page_reader_meetings"] = max(out.get("page_reader_meetings", 0), page_reader(text, link, today))
        if not listed:
            sub = next((u for u in listing_links(text, link) if u != link), None)
            if sub:
                sub_text = get_text(client, sub)
                if sub_text is None:
                    out["listing_unread"] = out.get("listing_unread", 0) + 1
                else:
                    listed = dated_docs(sub_text, sub, today)
                    out["page_reader_meetings"] = max(out["page_reader_meetings"], page_reader(sub_text, sub, today))
                    if listed:
                        out["listing_url"] = sub
        if listed:
            out["listing_docs"] = summarize_docs(listed, today)
            return


# ---- From a town's check to its sources' observations -------------------------------------------------------------

def _latest(source: dict) -> dict:
    return next(iter(source.get("observations") or []), {})


def reader_place(key: str, reader: Reader, url: str | None, docs: dict | None, kind: str) -> str:
    """A reader's source's place, as the archive names it: the reader's vendor (its meeting source's), else the host
    its documents of that kind are on, else where it reads."""
    if reader.source:
        from pipeline.document_archive import reader_vendor
        if vendor := reader_vendor(reader.source):
            return gate_slug(vendor)
    hosts = (docs or {}).get(f"hosts_{kind}") or (docs or {}).get("hosts_agendas") or (docs or {}).get(
        "hosts_minutes") or []
    return gate_slug(hosts[0] if hosts else _host(url))


def observations(check: dict, previous: dict | None, at: str, engine: str | None = None,
                 name: str = CHECK) -> list[dict]:
    """The observations a town's check gives (the rules are in this module's docstring). previous: the town's record
    in the state, or None."""
    result = check.get("result")
    if result in ("skipped", "error", None):
        return []
    old = (previous or {}).get("sources") or {}
    site_host = check.get("site_host") or _host(check.get("website"))
    site_place = gate_slug(site_host or "")
    partial = bool(check.get("partial"))
    refusals = check.get("refused") or []
    out: dict[str, dict] = {}

    def add(sid: str, **fields) -> None:
        o = {"geoid": check["geoid"], "source": sid, "at": at, "check": name, "website": check.get("website"),
             **fields}
        out[sid] = {k: v for k, v in o.items() if v is not None}

    def refusal_on(host: str) -> dict | None:
        return next((r for r in refusals if r.get("host") == host), None)

    listed: set[str] = set()  # the sources a reader listed documents of

    def readers() -> None:
        for key in check.get("readers") or []:
            reader = READERS[key]
            url = (check.get("reader_urls") or {}).get(key) or check.get("home_url")
            docs = (check.get("reader_docs") or {}).get(key)
            kinds = reader.kinds or (tuple(k for k in ac.KINDS if (docs or {}).get(f"all_{k}")) if docs else None) \
                or ac.KINDS
            for kind in kinds:
                place = reader_place(key, reader, url, docs, kind)
                host = ((docs or {}).get(f"hosts_{kind}") or [_host(url)])[0]
                sid = f"town/{kind}/{place}"
                fields = {"platform": reader.platform, "reader": "by hand" if reader.by_hand else reader.name,
                          "reader_exists": True, "listing_url": url, "vendor": vendor_group(host)}
                if docs and docs.get(f"all_{kind}"):
                    # It listed documents: readable, whatever else on the host refused.
                    listed.add(sid)
                    add(sid, result="readable", host=host, docs_found=docs.get(kind),
                        newest=docs.get(f"newest_{kind}"), cause=_cause(old.get(sid), reader, engine), **fields)
                elif sid in listed:
                    # Another reader on the same host listed this source's documents (a CivicPlus site's Agenda
                    # Center, beside its Archive Center and calendar): the source stays that reader's.
                    continue
                elif r := refusal_on(host) or refusal_on(_host(url)):
                    add(sid, result="refused", code=r["code"], host=r["host"], **fields)
                elif partial:
                    continue  # found, but listing nothing in a check cut short: it says nothing
                else:
                    add(sid, result="readable", host=host, docs_found=(docs or {}).get(kind),
                        newest=(docs or {}).get(f"newest_{kind}"), cause=_cause(old.get(sid), reader, engine),
                        **fields)

    # The state's sources on the site's host: named for it, or last observed there.
    on_site = [sid for sid, s in old.items()
               if sid.startswith(("town/", "school/")) and (sid.split("/", 2)[2] == site_place
                                                           or _latest(s).get("host") == site_host)]
    if result == "no website":
        _portal(check, add)
        return list(out.values())
    if result in ("refused", "homepage error"):
        refused = refusal_on(site_host) or next((r for r in refusals if not portal_of(r.get("host"))), None)
        for sid in on_site or [f"town/minutes/{site_place}"]:
            if result == "refused" and refused:
                host = refused.get("host") or site_host
                add(sid, result="refused", code=refused["code"], host=host, vendor=vendor_group(host))
            else:
                add(sid, result="error", code="site_unreachable", host=site_host)
        readers()  # found on vendors' hosts past a refused homepage (vendor_portals())
        _portal(check, add)
        return list(out.values())

    readers()
    if not check.get("readers"):
        listing_url = check.get("listing_url")
        platform = next(iter(check.get("marks") or []), None)
        page_links = (check.get("page_reader_meetings") or 0) >= PAGE_OF_LINKS_MEETINGS
        fields = {"platform": PAGE_OF_LINKS.platform if page_links else platform,
                  "reader": PAGE_OF_LINKS.name if page_links else None, "reader_exists": page_links}
        docs = check.get("listing_docs") or {}
        if docs:
            for kind in ac.KINDS:
                if not docs.get(f"all_{kind}"):
                    continue  # this page lists none of this kind: another page may
                host = docs[f"hosts_{kind}"][0] if docs.get(f"hosts_{kind}") else _host(listing_url)
                sid = f"town/{kind}/{archive_place(host)}"
                if r := refusal_on(host):
                    add(sid, result="refused", code=r["code"], host=host, vendor=vendor_group(host),
                        listing_url=listing_url, **fields)
                else:
                    add(sid, result="readable", host=host, docs_found=docs.get(kind),
                        newest=docs.get(f"newest_{kind}"), vendor=vendor_group(host), listing_url=listing_url,
                        **fields)
        elif listing_url and (r := refusal_on(_host(listing_url))):
            # The listing's host refused it: every source the state has there, or its minutes if none.
            host = _host(listing_url)
            place = archive_place(host)
            named = [sid for sid, src in old.items() if sid.split("/", 2)[2] == place
                     or _latest(src).get("host") == host] or [f"town/minutes/{place}"]
            for sid in named:
                add(sid, result="refused", code=r["code"], host=host, vendor=vendor_group(host),
                    listing_url=listing_url, **fields)
        # A listing with no dated documents says nothing: a page of boards, documents this module can't date, a
        # list a page builds with a script or a frame all look the same as a page with nothing posted.
    if not partial:
        # The homepage answered (this is a check that read it): a refusal of its host seen last time is over, though
        # this check named the host's sources otherwise, unless the host refused something in this check too.
        for sid in on_site:
            # The host answered: a refusal seen last time is over, though this check named its sources otherwise.
            last = _latest(old[sid])
            if (sid not in out and last.get("result") == "refused" and last.get("host") == site_host
                    and not refusal_on(site_host)):
                add(sid, result="readable", host=site_host)
    _portal(check, add)
    return list(out.values())


def _cause(old: dict | None, reader: Reader, engine: str | None) -> str | None:
    """A reader's launch, as why a source opens: it was last seen with no reader, or one set by hand."""
    if reader.by_hand or not old or old.get("status") not in ("no_reader", "needs_config"):
        return None
    return f"reader {reader.name}" + (f" in {engine}" if engine else "")


def _portal(check: dict, add) -> None:
    """A state portal's source, where the town's check read it. Meetings found there are readable; a refusal is
    refused; none found in its window says nothing."""
    for portal in PORTALS.values():
        refused = next((r for r in check.get("refused") or [] if r.get("host") == portal.host), None)
        fields = {"host": portal.host, "vendor": portal.vendor, "platform": "state portal", "reader": portal.vendor,
                  "reader_exists": True}
        for kind in ac.KINDS:
            sid = f"state-portal/{kind}/{gate_slug(portal.vendor)}"
            if refused:
                add(sid, result="refused", code=refused["code"], **fields)
            elif check.get("portal"):
                add(sid, result="readable", docs_found=check["portal"], **fields)


# ---- Which towns ---------------------------------------------------------------------------------------------------

def spread(key: str, period: int) -> int:
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % max(period, 1)


def _held(record: dict) -> bool:
    return bool(record.get("site_town")) or any(
        s.get("status") == "held" for s in (record.get("sources") or {}).values())


def due(geoid: str, record: dict | None, today: date) -> bool:
    """Whether a town's check is due (--due)."""
    sources = (record or {}).get("sources") or {}
    if not sources:
        # A town whose checks have observed nothing yet: on its own night of each NEW_TOWN_PERIOD.
        return not (record or {}).get("site_town") and (
            today.toordinal() - spread(geoid, NEW_TOWN_PERIOD)) % NEW_TOWN_PERIOD == 0
    for sid, s in sources.items():
        if s.get("status") in ("held", "switched_off"):
            continue
        next_at = (s.get("recheck") or {}).get("next_at")
        if not next_at or str(next_at)[:10] <= today.isoformat():
            return True
        last = next((o for o in s.get("observations") or [] if str(o.get("check", "")).startswith(CHECK)), {})
        if (s.get("status") in ("no_reader", "needs_config") and s.get("platform") in READ_PLATFORMS
                and not last.get("reader_exists")
                and (today.toordinal() - spread(f"{geoid}:{sid}", READER_SPREAD)) % READER_SPREAD == 0):
            return True
    return False


def _population(row: dict) -> int:
    try:
        return int(str(row.get("population") or 0).replace(",", ""))
    except ValueError:
        return 0


def select(rows: list[dict], websites: dict[str, str], previous: dict | None, switches: dict, how: str,
           geoids: list[str], sites: dict[str, dict], today: date, problems: list[str]) -> list[dict]:
    """The towns to check, each {geoid, name, state, website, population}, largest first."""
    towns = (previous or {}).get("towns") or {}
    off = (switches or {}).get("off") or {}
    by_geoid = {r["geoid"]: r for r in rows}
    if how == "geoids":
        missing = [g for g in geoids if g not in by_geoid]
        if missing:
            problems.append(f"{len(missing)} geoids aren't the state's municipalities, not checked: "
                            f"{', '.join(missing[:10])}")
        chosen = [by_geoid[g] for g in dict.fromkeys(geoids) if g in by_geoid]
    elif how == "due":
        chosen = [r for r in rows if due(r["geoid"], towns.get(r["geoid"]), today) and r["geoid"] not in sites]
    elif how == "unheld":
        chosen = [r for r in rows if not _held(towns.get(r["geoid"]) or {}) and r["geoid"] not in sites]
    else:
        raise ValueError(how)
    names = collections.Counter(tenant_names(r)[0] for r in rows)
    out, switched_off, no_site = [], [], []
    for r in chosen:
        if r["geoid"] in off:
            switched_off.append(r["geoid"])
            continue
        site = websites.get(r["geoid"])
        if not site and r["state"].upper() not in PORTALS:
            no_site.append(r["geoid"])
            continue
        out.append({"geoid": r["geoid"], "name": r["name"], "state": r["state"], "website": site,
                    "population": _population(r), "name_repeats": names[tenant_names(r)[0]] > 1})
    for what, found in (("switched off", switched_off), ("with no website", no_site)):
        if found:
            problems.append(f"{len(found)} towns {what}, not checked: {', '.join(found[:10])}"
                            + (" ..." if len(found) > 10 else ""))
    return sorted(out, key=lambda t: -t["population"])


# ---- The run -------------------------------------------------------------------------------------------------------

def hours(start: datetime, spec: str) -> tuple[datetime, datetime] | None:
    """The run's hours (HH:MM-HH:MM, UTC, the end the next day where it's earlier) that start is within, as
    (opened, ends); None when start is outside them."""
    first, last = (clock(part) for part in spec.split("-"))
    for day in (start.date() - timedelta(days=1), start.date()):
        opened = datetime.combine(day, first, timezone.utc)
        ends = datetime.combine(day if last > first else day + timedelta(days=1), last, timezone.utc)
        if opened <= start < ends:
            return opened, ends
    return None


def clock(text: str) -> dtime:
    """HH:MM, a time of day."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text.strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValueError(f"not a time of day (HH:MM): {text!r}")
    return dtime(int(match[1]), int(match[2]))


def run(towns: list[dict], previous: dict | None, pace: Pace, write, ends: datetime, threads: int = THREADS,
        engine: str | None = None, now=lambda: datetime.now(timezone.utc), make_client=Client, log=print,
        today: date | None = None, start_by: datetime | None = None) -> dict:
    """Each town checked, its observations given to write (a list of JSON lines, in parts: PART_TOWNS towns, or
    PART_SECONDS, and the rest at the end). Its counts."""
    old = (previous or {}).get("towns") or {}
    lock = threading.Lock()
    counts = {"towns": 0, "checked": 0, "skipped": 0, "partial": 0, "failed": 0, "observations": 0, "results": {},
              "refused_with_portal": 0}
    today = today or now().date()
    part: list[str] = []
    since_part = [time.monotonic(), 0]
    nt.REVIZE_PAGES = REVIZE_PAGES

    def one(town):
        if pace.stopped():
            return town, {"result": "skipped", "error": pace.stopping}
        return town, check_town(town, make_client(pace), today)

    def flush() -> None:
        if part:
            write(list(part))
            part.clear()
        since_part[:] = [time.monotonic(), 0]

    def done(town, check):
        found = observations(check, old.get(town["geoid"]), now().isoformat(timespec="seconds"), engine)
        with lock:
            counts["towns"] += 1
            result = check.get("result")
            counts["skipped" if result == "skipped" else "failed" if result == "error" else "checked"] += 1
            counts["partial"] += bool(check.get("partial"))
            counts["refused_with_portal"] += result == "refused" and bool(check.get("readers"))
            for o in found:
                part.append(json.dumps(o, sort_keys=True))
                counts["observations"] += 1
                counts["results"][o["result"]] = counts["results"].get(o["result"], 0) + 1
                log(json.dumps({"geoid": o["geoid"], "name": town["name"], "source": o["source"],
                                "result": o["result"], "code": o.get("code"), "host": o.get("host"),
                                "docs": o.get("docs_found"), "partial": check.get("partial"),
                                **({"portals": check["portals"]} if check.get("portals") else {})}))
            if not found:
                log(json.dumps({"geoid": town["geoid"], "name": town["name"], "result": result,
                                "why": check.get("error") or check.get("partial")}))
            since_part[1] += 1
            if (since_part[1] >= PART_TOWNS or time.monotonic() - since_part[0] >= PART_SECONDS
                    or pace.stopped()):
                flush()

    pending = list(towns)
    try:
        with ThreadPoolExecutor(max(1, threads)) as pool:
            running = set()
            while pending or running:
                while (pending and len(running) < threads and not pace.stopped()
                       and not counts.get("start_by")):
                    if now() >= ends - TOWN_MARGIN:
                        pace.stop(f"within {TOWN_MARGIN} of {ends:%H:%M} UTC")
                        break
                    if start_by and now() >= start_by:
                        # Towns under way finish; none is started.
                        counts["start_by"] = f"{start_by:%H:%M} UTC"
                        break
                    if pace.too_limited():
                        pace.stop("too many groups asked to wait")
                        break
                    running.add(pool.submit(one, pending.pop(0)))
                if not running and (not pending or pace.stopped() or counts.get("start_by")):
                    break
                finished, running = wait(running, timeout=10, return_when=FIRST_COMPLETED)
                if pace.stopped():
                    with lock:
                        flush()  # a stopping job may be killed before its threads end: keep what's in
                for f in finished:
                    try:
                        done(*f.result())
                    except Exception as e:  # a bug here mustn't lose the night's other towns
                        log(json.dumps({"error": f"{type(e).__name__}: {e}"}))
                        counts["failed"] += 1
    finally:
        with lock:
            flush()
    counts["not_started"] = len(pending)
    counts["stopped"] = pace.stopping
    counts["groups_stopped"] = sorted(pace.stopped_groups)
    return counts


def read_websites(path: Path, state: str) -> dict[str, str]:
    with open(path, newline="") as f:
        return {r["geoid"]: (r.get("website") or "").strip() for r in csv.DictReader(f)
                if r.get("geoid") and (r.get("state") or state).upper() == state.upper()}


def _municipalities(path: Path, state: str) -> list[dict]:
    with open(path, newline="") as f:
        return [r for r in csv.DictReader(f) if r["state"].upper() == state.upper()]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["seed"]:
        return seed_main(argv[1:])
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state")
    p.add_argument("--municipalities", required=True, type=Path)
    p.add_argument("--websites", required=True, type=Path, help="CSV with geoid and website")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--geoids", help="comma-separated geoids, @FILE with one a line, or bucket:KEY, a file in "
                                        "the coverage bucket with one a line")
    which.add_argument("--due", action="store_true")
    which.add_argument("--unheld", action="store_true")
    p.add_argument("--bucket", help="the coverage bucket")
    p.add_argument("--network", type=Path, help="the network's repository, for its towns with a site of their own")
    p.add_argument("--hours", default=DEFAULT_HOURS, help="HH:MM-HH:MM UTC: the hours it may run")
    p.add_argument("--start-by", default=DEFAULT_START_BY, help="HH:MM UTC: it doesn't start after this")
    p.add_argument("--threads", type=int, default=THREADS)
    p.add_argument("--dry-run", type=Path, metavar="OUT", help="write the observations here, not to the bucket")
    p.add_argument("--today")
    a = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z]{2}", a.state):
        p.error(f"not a state: {a.state!r}")
    if not a.dry_run and not a.bucket:
        p.error("--bucket, or --dry-run")
    if (a.due or a.unheld) and not a.bucket:
        p.error("--due and --unheld read the state from --bucket")
    if a.threads < 1:
        p.error("--threads is at least 1")
    start = datetime.now(timezone.utc)
    try:
        window = hours(start, a.hours)
        start_by = clock(a.start_by)
        today = date.fromisoformat(a.today) if a.today else start.date()
    except ValueError as e:
        p.error(str(e))
    if window is None:
        print(f"It's {start:%H:%M} UTC, outside the hours {a.hours}: nothing done.", file=sys.stderr)
        return OUTSIDE_HOURS
    late = hours(start, f"{start_by:%H:%M}-{window[0]:%H:%M}") if start_by != window[0].time() else None
    if late:
        print(f"It's {start:%H:%M} UTC, after --start-by {a.start_by}: nothing done.", file=sys.stderr)
        return OUTSIDE_HOURS
    st = a.state.lower()
    rows = _municipalities(a.municipalities, a.state)
    if not rows:
        p.error(f"no municipalities of {a.state.upper()} in {a.municipalities}")
    websites = read_websites(a.websites, a.state)
    problems: list[str] = []
    store = previous = None
    switches = {}
    if a.bucket:
        import boto3

        from pipeline.coverage_job import SWITCHES, Store
        store = Store(boto3.client("s3"), a.bucket)
        body = store.get(f"state/{st}.json")
        previous = json.loads(body) if body else None
        body = store.get(SWITCHES)
        if body is None:
            print(f"error: {SWITCHES} isn't in the coverage bucket", file=sys.stderr)
            return 1
        switches = json.loads(body)
    sites = {}
    if a.network:
        from pipeline.coverage_job import sites as network_sites
        sites = network_sites(a.network, a.state, rows, problems)
    geoids = []
    if a.geoids and a.geoids.startswith("bucket:"):
        if store is None:
            p.error("--geoids bucket:KEY reads the list from --bucket")
        if (body := store.get(a.geoids.removeprefix("bucket:"))) is None:
            print(f"error: {a.geoids} isn't in the coverage bucket", file=sys.stderr)
            return 1
        geoids = [g.strip() for g in body.decode().splitlines() if g.strip()]
    elif a.geoids:
        text = Path(a.geoids[1:]).read_text() if a.geoids.startswith("@") else a.geoids.replace(",", "\n")
        geoids = [g.strip() for g in text.splitlines() if g.strip()]
    how = "geoids" if a.geoids else "due" if a.due else "unheld"
    towns = select(rows, websites, previous, switches, how, geoids, sites if how != "geoids" else {}, today,
                   problems)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    run_id = os.environ.get("AWS_BATCH_JOB_ID") or start.strftime("%Y%m%dT%H%M%SZ")
    attempt = os.environ.get("AWS_BATCH_JOB_ATTEMPT") or "1"
    prefix = f"{OBSERVATIONS}/{st}/{today.isoformat()}/{CHECK}-{run_id}-{attempt}"
    pace = Pace(Path(tempfile.mkdtemp(prefix="source-check-rate-")), deadline=window[1])
    signal.signal(signal.SIGTERM, lambda *_: pace.stop("stopped (SIGTERM)"))
    written, parts, lost = [], [0], []

    def write(lines: list[str]) -> None:
        parts[0] += 1
        body = ("\n".join(lines) + "\n").encode()
        key = f"{prefix}-{parts[0]:03d}.jsonl.gz"
        if a.dry_run:
            a.dry_run.mkdir(parents=True, exist_ok=True)
            (a.dry_run / Path(key).name).write_bytes(gzip.compress(body))
        else:
            for attempt in range(3):
                try:
                    store.put(key, gzip.compress(body), "application/gzip")
                    break
                except Exception as e:  # tried again; then the next part is tried still, and these are logged lost
                    if attempt == 2:
                        print(f"error: {key} not written ({len(lines)} observations): {type(e).__name__}: {e}",
                              file=sys.stderr)
                        lost.append(key)
                        return
                    time.sleep(5)
        written.append(key)

    last_start = datetime.combine(window[0].date() + timedelta(days=start_by < window[0].time()), start_by,
                                  timezone.utc)
    counts = run(towns, previous, pace, write, window[1], a.threads, os.environ.get("PUBLICK_ENGINE_VERSION"),
                 today=today, start_by=last_start if last_start < window[1] else None)
    print(json.dumps({"state": a.state.upper(), "selected": len(towns), **counts, "problems": len(problems),
                      "written": written, "lost": lost}))
    return 1 if lost else 0


# ---- seed: another run of the helper's step 1, as observations ----------------------------------------------------

def from_probe(line: dict, geoid: str, today: date) -> dict:
    """A town's check, from a line an earlier run of the helper's step 1 recorded for it (one JSON object a town:
    state, town, website, result, refused, readers, listing_url, docs_source, newest_agenda, agenda_12mo, ...)."""
    check = {"geoid": geoid, "name": line.get("town"), "website": line.get("website") or None,
             "site_host": _host(line.get("home_url")) or _host(_address(line.get("website"))),
             "home_url": line.get("home_url"), "marks": line.get("marks") or [],
             # Its robots.txt test read rules for every agent, not the product token's: it isn't taken.
             "refused": [{"host": r["host"], "code": REFUSED_KINDS[r["kind"]], "url": r.get("url")}
                         for r in line.get("refused") or [] if r.get("host") and r.get("kind") in REFUSED_KINDS]}
    result = line.get("result")
    check["result"] = {"read": "read", "refused": "refused", "homepage error": "homepage error",
                       "no website": "no website"}.get(result, "error")
    portal = (line.get("ri_portal") or {}).get("meetings_last_30_days_and_ahead")
    if portal is not None:
        check["portal"] = portal
    if check["result"] != "read":
        return check
    stopped = str(line.get("stopped") or "")
    if stopped.startswith(("ERROR", "BROWSER CHECK")):
        check["partial"] = stopped[:200]
    summary = {"agendas": line.get("agenda_12mo") or 0, "minutes": line.get("minutes_12mo") or 0,
               "newest_agendas": line.get("newest_agenda"), "newest_minutes": line.get("newest_minutes"),
               "all_agendas": line.get("agenda_12mo") or (1 if line.get("newest_agenda") else 0),
               "all_minutes": line.get("minutes_12mo") or (1 if line.get("newest_minutes") else 0)}
    found = [r for r in line.get("readers") or [] if r in READERS]
    # Legistar's and PrimeGov's sources are named by the host their files are on, which the line doesn't give:
    # they're left for a recheck to name. The line's documents are the readers' together.
    readers = [r for r in found if r not in ("legistar", "primegov")]
    if len(readers) < len(found):
        check["partial"] = "readers whose documents' host isn't known"
    check["readers"] = readers
    urls, hosts = {}, {}
    for key in readers:
        if key == "civicclerk" and line.get("listing_url"):
            tenant = _host(line["listing_url"]).split(".", 1)[0]
            urls[key] = f"https://{tenant}.api.civicclerk.com/v1"
        else:
            urls[key] = line.get("home_url")
        hosts[key] = {"hosts_agendas": [_host(urls[key])], "hosts_minutes": [_host(urls[key])]}
    check["reader_urls"] = urls
    if line.get("docs_source") == "engine reader" and len(found) == 1 and readers:
        check["reader_docs"] = {k: {**summary, **hosts[k]} for k in readers}
    if not found and line.get("listing_url") and line.get("docs_source") == "site page":
        # Read and dated; a listing the line names without dated documents gives nothing, as in a check.
        host = _host(line["listing_url"])
        check["listing_url"], check["listing_read"] = line["listing_url"], True
        check["page_reader_meetings"] = line.get("page_reader_meetings") or 0
        check["listing_docs"] = {**summary, "hosts_agendas": [host], "hosts_minutes": [host]}
    elif not found:
        check["listing_unread"] = 1
    return check


def seed_main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="pipeline.source_check seed",
                                description="Observations from an earlier run of the helper's step 1.")
    p.add_argument("state")
    p.add_argument("probes", type=Path, help="JSON lines, one a town (gzipped where it ends .gz)")
    p.add_argument("--municipalities", required=True, type=Path)
    p.add_argument("--websites", required=True, type=Path)
    p.add_argument("--at", required=True, help="the day the run was made (YYYY-MM-DD)")
    p.add_argument("--check", required=True, help="the check's name, for the observations")
    p.add_argument("--out", required=True, type=Path, help="the observations, JSON lines (gzipped where .gz)")
    a = p.parse_args(argv)
    try:
        day = date.fromisoformat(a.at)
    except ValueError:
        p.error(f"not a day: {a.at!r}")
    rows = {r["geoid"]: r for r in _municipalities(a.municipalities, a.state)}
    sites = read_websites(a.websites, a.state)
    by_site = collections.defaultdict(list)
    for geoid, site in sites.items():
        if site:
            by_site[site.rstrip("/").lower()].append(geoid)
    by_name = collections.defaultdict(list)
    for geoid, r in rows.items():
        by_name[r["name"].lower()].append(geoid)
    opener = gzip.open if a.probes.suffix == ".gz" else open
    lines, unmatched, counts = [], [], collections.Counter()
    with opener(a.probes, "rt") as f:
        for text in f:
            if not text.strip():
                continue
            probe = json.loads(text)
            site = str(probe.get("website") or "").rstrip("/").lower()
            named = by_name.get(str(probe.get("town") or "").lower(), [])
            found = [g for g in by_site.get(site, []) if g in named] or (named if len(named) == 1 else [])
            if len(found) != 1:
                unmatched.append(f"{probe.get('town')} ({probe.get('website')})")
                continue
            check = from_probe(probe, found[0], day)
            for o in observations(check, None, f"{day.isoformat()}T12:00:00+00:00", name=a.check):
                lines.append(json.dumps(o, sort_keys=True))
                counts[o["result"]] += 1
    body = ("\n".join(lines) + "\n").encode() if lines else b""
    a.out.write_bytes(gzip.compress(body) if a.out.suffix == ".gz" else body)
    for town in unmatched:
        print(f"warning: no one municipality of {a.state.upper()} matches {town}", file=sys.stderr)
    print(json.dumps({"state": a.state.upper(), "observations": len(lines), "results": dict(counts),
                      "unmatched": len(unmatched)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
