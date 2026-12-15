"""A state's archive sources checked again: each town's site read as the new-town helper reads it (step 1, what the
city uses), and what was found written as observations of the town's sources, for pipeline/coverage_state.py to
merge on its next night.

    python -m pipeline.source_check STATE --municipalities FILE --websites FILE
        (--geoids LIST | --due | --unheld) [--bucket NAME] [--network DIR] [--stop-at HH:MM] [--threads N]
        [--dry-run OUT] [--today DATE]

Which towns (one of):
- --geoids: the towns given (comma-separated geoids, or @FILE with one a line).
- --due: the towns with a source whose recheck (pipeline/coverage_state.py recheck()) is due by today in the state
  (state/<st>.json in the coverage bucket); the state's towns with no sources there yet; and a source the engine
  had no reader for, on a platform it now reads (READERS), on its own night of the next READER_SPREAD (the digest of
  its town and id), so a reader's launch is spread over that many nights rather than all checked on the next.
- --unheld: every town of the state that holds nothing: no held source in the state, and no site of its own in the
  network's configs (--network).
A switched-off town (switches.json) is never checked. A town with no website in --websites (columns geoid, website)
is passed over, and said so.

What a town's check is: its homepage fetched with the engine's own client (pipeline/new_town.py Client: the engine's
user agent, robots.txt's Crawl-delay kept, a browser check never worked around), then the helper's find_platform()
and check_minutes(); where no reader matched, the homepage's link to its agendas or minutes, and that page (and at
most one under it) read for dated agenda and minutes links. In Rhode Island, the state's Open Meetings portal too.

Each source the check saw gets one observation (pipeline/archive_coverage.py has the format): {geoid, source, at,
check: "recheck", result: readable | refused | none | error, code, host, platform, vendor, reader, reader_exists,
listing_url, docs_found, newest, listing_read, cause}. A source is named as the archive names it: its scope, its
kind, and the vendor gate's name for where it's read (the reader's vendor, else the host). The rules from one
town's check to its sources:
- each reader the helper found gives a source for each kind it lists (both, where it can't tell);
- with no reader, the listing found gives a source for each kind, at the listing's host; with no listing, one
  minutes source at the site's host, nothing found on a homepage read in full;
- a refusal (a browser check, a network block, robots.txt shutting out the engine's product token, a host asking
  to wait) counts against the sources on the host that gave it; one of the homepage, against every source the
  state has on that host, or the site's minutes source if none;
- a homepage that didn't answer is an error, which confirms nothing either way;
- a source the state has on the homepage's host, refused when last seen and not seen in this check, is readable:
  the host answered.

Pacing: one request at a time to a group, DELAY apart, across the job's threads: a vendor's hosts are one group
(VENDORS, by host suffix), any other host is grouped by the /24 of the address it resolves to, so towns on one
hosting company's servers share one pace. A host's Crawl-delay is kept where longer. The job's towns are its own:
two jobs running at once don't share a pace.

Stopping:
- a host that refuses is asked nothing more in the run; a vendor's group that refuses, or any group that answers a
  429 or asks to wait past the client's cap, likewise, for all of its hosts;
- once STOP_GROUPS groups have asked to wait, no town is started (the job's own address is likely being limited);
- no town is started within TOWN_MARGIN of --stop-at (UTC, the next one after the start), and none is asked
  anything after it, nor after a SIGTERM;
- a town whose check was cut short by any of these has no observations: it wasn't checked.

Written: observations/<st>/<date>/recheck-<run>.jsonl.gz in the coverage bucket (a dry run, to OUT), run being the
Batch job's id, else the start time. Logged: one line for each source observed, and a line of counts at the end.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import signal
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.robotparser
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import archive_coverage as ac
from pipeline import dates, http, linkpage, opengov, robots
from pipeline import new_town as nt
from pipeline.http import BROWSER_CHECK, NETWORK_BLOCK, FetchError, HostLimiter, gate_slug

CHECK = "recheck"
DELAY = 1.5             # seconds between two requests to one group
OPENGOV_DELAY = 5.0     # Rhode Island's Open Meetings portal, which shows a browser check to a fast reader
RETRIES = 1
# The helper's bound on a Revize site's pages, lowered for a check: the boards' pages it finds are enough.
REVIZE_PAGES = 40
STOP_GROUPS = 3
TOWN_MARGIN = timedelta(minutes=20)
DEFAULT_STOP_AT = "07:30"
READER_SPREAD = 14
THREADS = 8
OBSERVATIONS = "observations"
REFUSED_KINDS = {"browser check": "browser_check", http.BROWSER_CHECK_KIND: "browser_check",
                 "block": "network_block", http.NETWORK_BLOCK_KIND: "network_block",
                 http.RATE_LIMITED_KIND: "rate_limited"}

VENDORS = {  # a host's suffix -> its group, which is also the vendor the public file may name
    "civicclerk.com": "civicclerk", "legistar.com": "legistar", "primegov.com": "primegov",
    "granicus.com": "granicus", "iqm2.com": "granicus", "civicplus.com": "civicplus", "revize.com": "revize",
    "laserfiche.com": "laserfiche", "boarddocs.com": "boarddocs", "civicweb.net": "diligent",
    "diligent.community": "diligent", "highbond.com": "diligent", "opengov.sos.ri.gov": "ri-opengov",
    "municodemeetings.com": "municode", "civiclive.com": "civiclive", "virtualtownhall.net": "vts",
    "vt-s.net": "vts", "govoffice.com": "govoffice", "google.com": "google", "googleusercontent.com": "google",
    "wixsite.com": "wix", "squarespace.com": "squarespace",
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
    """A reader the helper finds (its key in NewTown.site): its name in the state, its platform, its vendor (None
    for one read on the town's own host), whether its settings are a person's to set, and the kinds it lists
    (None: both, or it can't tell)."""
    name: str
    platform: str
    vendor: str | None = None
    by_hand: bool = False
    kinds: tuple[str, ...] | None = None


READERS = {
    "agenda_center": Reader("agenda_center", "CivicPlus"),
    "archive": Reader("archive", "CivicPlus", kinds=("minutes",)),
    "civicplus_calendar": Reader("civicplus_calendar", "CivicPlus", kinds=("agendas",)),
    "civicclerk": Reader("civicclerk", "CivicClerk", "civicclerk"),
    "legistar": Reader("legistar", "Legistar", "legistar"),
    "primegov": Reader("primegov", "PrimeGov", "primegov"),
    "proudcity": Reader("proudcity", "ProudCity", "proudcity"),
    "wordpress": Reader("wordpress", "WordPress", "wordpress"),
    "laserfiche": Reader("laserfiche", "Laserfiche", "laserfiche"),
    "civiclive": Reader("civiclive", "CivicLive", "civiclive"),
    "revize": Reader("revize", "Revize", by_hand=True),
    "revize_calendar": Reader("revize_calendar", "Revize", by_hand=True),
}
# The platforms a reader above reads: a source on one, last seen with no reader, is due again (--due).
READ_PLATFORMS = frozenset(r.platform for r in READERS.values())
PAGE_OF_LINKS = Reader("by hand", "page of links", by_hand=True)
PAGE_OF_LINKS_MEETINGS = 3

AGENDA = re.compile(r"\bagendas?\b", re.I)
MINUTES = re.compile(r"\bminutes\b", re.I)
DOC = re.compile(r"\.(?:pdf|docx?)(?:$|\?)|/DocumentCenter/View/|/AgendaCenter/ViewFile/|/Archive\.aspx\?ADID|"
                 r"DownloadFile|/download|/files/|/uploads/|/Docs/|/documents?/|drive\.google\.com/file", re.I)


class Skipped(FetchError):
    """A request not sent: its host or group was stopped in this run, or the run is stopping."""


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def vendor_group(host: str) -> str | None:
    """The vendor a host is one of (VENDORS, by suffix), or None."""
    host = (host or "").lower()
    return next((g for suffix, g in VENDORS.items() if host == suffix or host.endswith("." + suffix)), None)


class Pace:
    """The run's pacing and stops, shared by its threads: each request waits its group's turn (DELAY apart), and a
    stopped host or group is asked nothing more."""

    def __init__(self, directory: Path, resolve=socket.gethostbyname):
        self.limiter = HostLimiter(directory)
        self.resolve = resolve
        self.lock = threading.Lock()
        self.dns: dict[str, str] = {}
        self.stopped_groups: dict[str, str] = {}
        self.limited_groups: set[str] = set()
        self.refused_hosts: set[str] = set()
        self.stopping: str | None = None

    def group(self, host: str) -> str:
        host = (host or "").lower()
        if found := vendor_group(host):
            return found
        with self.lock:
            if host not in self.dns:
                try:
                    self.dns[host] = "net-" + self.resolve(host).rsplit(".", 1)[0]
                except OSError:
                    self.dns[host] = host
            return self.dns[host]

    def why_stopped(self, host: str) -> str | None:
        host = host.lower()
        with self.lock:
            if self.stopping:
                return self.stopping
            if host in self.refused_hosts:
                return f"{host} refused earlier in the run"
        group = self.group(host)
        with self.lock:
            return self.stopped_groups.get(group)

    def refused(self, host: str) -> None:
        """A host refused: it's asked nothing more, nor is its vendor's group, if it's a vendor's."""
        host = host.lower()
        group = vendor_group(host)
        with self.lock:
            self.refused_hosts.add(host)
            if group:
                self.stopped_groups.setdefault(group, f"{group} refused earlier in the run")

    def limited(self, host: str) -> None:
        """A host asked to wait (a 429, or longer than the client waits): its group is asked nothing more."""
        group = self.group(host)
        with self.lock:
            self.limited_groups.add(group)
            self.stopped_groups.setdefault(group, f"{group} asked to wait earlier in the run")

    def stop(self, why: str) -> None:
        with self.lock:
            self.stopping = self.stopping or why

    @property
    def too_limited(self) -> bool:
        with self.lock:
            return len(self.limited_groups) >= STOP_GROUPS


_robots_text = threading.local()
_parse = robots.parse


def _keep_text(text, *args, **kwargs):
    _robots_text.text = text
    return _parse(text, *args, **kwargs)


class Client(nt.Client):
    """The helper's client, its requests paced by group across the run's threads, stopping where the run stops."""

    def __init__(self, pace: Pace):
        super().__init__(delay=DELAY)
        self.retries = RETRIES
        self.pace = pace
        self.robots_seen: dict[str, dict] = {}
        self.skipped: str | None = None
        # robots.txt's text, kept as it's parsed, for whether it shuts out the engine's product token.
        robots.parse = _keep_text

    def _wait(self, host, lane, crawl_delay=None, where=None):
        if why := self.pace.why_stopped(host):
            self.skipped = self.skipped or why
            raise Skipped(f"{where or host}: not asked: {why}", None, "skipped")
        group = self.pace.group(host)
        if group == "ri-opengov":
            crawl_delay = max(crawl_delay or 0, OPENGOV_DELAY)
        super()._wait(host, lane, crawl_delay, where)
        if group != host.lower():
            held = self.pace.limiter.wait("group-" + group, DELAY)
            if held:
                self.pace.limited(host)
                raise http.RateLimited(f"{where or host}: its group {group} was asked to wait", held[1],
                                       http.RATE_LIMITED_KIND)

    def get(self, url, *args, **kwargs):
        try:
            response = super().get(url, *args, **kwargs)
        except Skipped:
            raise
        except nt.BrowserCheck:
            self.pace.refused(_host(url))
            raise
        except FetchError as e:
            if isinstance(e, http.RateLimited) or e.status == 429:
                self.pace.limited(_host(url))
            elif refusal_code(e):
                self.pace.refused(_host(url))
            raise
        if len(response.text) < 20000 and page_refusal(response.text):
            self.pace.refused(_host(response.url or url))
        return response

    def _robots_for(self, url, host, timeout):
        _robots_text.text = None
        rules = super()._robots_for(url, host, timeout)
        key = robots.key(url)
        if key not in self.robots_seen:
            text = getattr(_robots_text, "text", None)
            seen = {"crawl_delay": rules.crawl_delay, "unreachable": bool(rules.unreachable)}
            if text is not None:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(text.splitlines())
                seen["disallows_home"] = not parser.can_fetch(robots.PRODUCT_TOKEN, f"{key}/")
            self.robots_seen[key] = seen
        return rules


def page_refusal(text: str) -> str | None:
    """A page that is a refusal: "browser check" or "block"."""
    head = (text or "")[:20000]
    if BROWSER_CHECK.search(head):
        return "browser check"
    if NETWORK_BLOCK.search(head):
        return "block"
    return None


def refusal_code(error: Exception) -> str | None:
    """The reason code (pipeline/archive_coverage.py REASONS) of a request's failure that is a refusal, or None."""
    if isinstance(error, Skipped):
        return None
    if isinstance(error, nt.BrowserCheck):
        return "browser_check"
    if isinstance(error, http.RateLimited) or getattr(error, "status", None) == 429:
        return "rate_limited"
    if isinstance(error, FetchError):
        kind = page_refusal(error.body or "") or error.kind
        return REFUSED_KINDS.get(kind or "")
    return None


# ---- A town's check (the site check's probe, made a module) -------------------------------------------------------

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


def dated_docs(page: str, url: str, today: date) -> list[dict]:
    """The page's links to dated agendas and minutes files. A link labelled only with its date is what the page is:
    minutes on a page of minutes, an agenda on one of agendas, a "document" on a page of both."""
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
    named = f"{urlsplit(url).path} {title.group(1) if title else ''}".replace("-", " ")
    page_kind = ("document" if MINUTES.search(named) and AGENDA.search(named)
                 else "minutes" if MINUTES.search(named) else "agenda" if AGENDA.search(named) else None)
    found = []
    for link in linkpage.links_in(page, url):
        text = link["text"] or ""
        what = kind_of(text, link["url"]) or page_kind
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
        if DOC.search(url) and not re.search(r"AgendaCenter/?$|/Archive\.aspx$", url, re.I):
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


def get_text(client: Client, url: str, out: dict) -> str | None:
    """A page's text, or None, with a refusal noted in out["refused"]."""
    try:
        response = client.get(url)
    except Skipped:
        raise
    except Exception as e:
        if code := refusal_code(e):
            out.setdefault("refused", []).append({"host": _host(url), "code": code, "url": url})
        return None
    if len(response.text) < 20000 and (kind := page_refusal(response.text)):
        out.setdefault("refused", []).append({"host": _host(response.url or url), "code": REFUSED_KINDS[kind],
                                              "url": url, "status": response.status_code})
        return None
    return response.text


def reader_docs(site: dict) -> dict[str, list[dict]]:
    """Dated agendas and minutes from what each of the helper's readers listed, by reader."""
    found: dict[str, list[dict]] = {}
    for r in site.get("agenda_center") or []:
        found.setdefault("agenda_center", []).append({"kind": "agenda", "date": r.get("date")})
        if r.get("minutes_url"):
            found["agenda_center"].append({"kind": "minutes", "date": r.get("date")})
    cc = site.get("civicclerk")
    for e in (cc or {}).get("events", []):
        files = nt.civicclerk.documents(e, cc["api_url"])
        for kind in ("agenda", "minutes"):
            if f"{kind}_url" in files:
                found.setdefault("civicclerk", []).append({"kind": kind, "date": str(e.get("startDateTime"))[:10]})
    for e in (site.get("legistar") or {}).get("events", []):
        for kind, key in (("agenda", "EventAgendaFile"), ("minutes", "EventMinutesFile")):
            if e.get(key):
                found.setdefault("legistar", []).append({"kind": kind, "date": (e.get("EventDate") or "")[:10]})
    pg = site.get("primegov")
    for m in (pg or {}).get("meetings", []):
        files = nt.primegov.documents(m, pg["client"])
        for kind in ("agenda", "minutes"):
            if f"{kind}_url" in files:
                found.setdefault("primegov", []).append({"kind": kind, "date": str(m.get("dateTime"))[:10]})
    return {k: [d for d in v if d["date"]] for k, v in found.items()}


def reader_url(key: str, site: dict) -> str | None:
    """Where a reader the helper found reads, for its host."""
    value = site.get(key)
    if key == "civicplus_calendar" or key in ("agenda_center", "archive"):
        return site.get("base_url")
    if isinstance(value, dict):
        for field in ("portal_url", "api_url", "site_url", "index_url", "url"):
            if value.get(field):
                return value[field]
    if key in ("legistar", "primegov") and isinstance(value, dict) and value.get("client"):
        return f"https://{value['client']}.{key}.com"
    return site.get("base_url")


def ri_portal(client: Client, town: str, out: dict, today: date) -> None:
    window = (today - timedelta(days=30), today)
    found = []
    for feed, win in (("completed", window), ("upcoming", None)):
        url = opengov.feed_url(feed, town, win)
        try:
            found += [m for m in opengov.parse_feed(client.get(url).text) if m["date"] >= f"{today.year}-01-01"]
        except Skipped:
            raise
        except (FetchError, nt.BrowserCheck, ValueError) as e:
            if code := refusal_code(e):
                out.setdefault("refused", []).append({"host": "opengov.sos.ri.gov", "code": code, "url": url})
            else:
                out["ri_portal_error"] = str(e)[:200]
            return
    out["ri_portal"] = len(found)


def marks(page: str) -> list[str]:
    head = page[:300_000]
    return [name for name, mark in MARKS if re.search(mark, head, re.I)]


def check_town(town: dict, client: Client, today: date) -> dict:
    """A town's check: what step 1 of the new-town helper finds on its site, as the site check recorded it. town:
    {geoid, name, state, website}."""
    out = {"geoid": town["geoid"], "name": town["name"], "website": town.get("website")}
    started = time.time()
    try:
        if town["state"].upper() == "RI":
            ri_portal(client, town["name"], out, today)
        if not town.get("website"):
            out["result"] = "no website"
            return out
        url = town["website"] if town["website"].startswith("http") else "https://" + town["website"]
        out["site_host"] = _host(url)
        try:
            home = client.get(url)
        except Skipped:
            raise
        except Exception as e:
            if code := refusal_code(e):
                out["refused"] = [{"host": _host(url), "code": code, "url": url,
                                   "status": getattr(e, "status", None)}]
                out["result"] = "refused"
            else:
                out["result"] = "homepage error"
                out["error"] = str(e)[:300]
            return out
        page = home.text
        if len(page) < 20000 and (kind := page_refusal(page)):
            out["refused"] = [{"host": _host(home.url), "code": REFUSED_KINDS[kind], "url": home.url,
                               "status": home.status_code}]
            out["result"] = "refused"
            return out
        out["home_url"] = home.url
        out["site_host"] = _host(home.url) or out["site_host"]
        out["marks"] = marks(page)
        helper = nt.NewTown(town["name"], town["state"].upper(), home.url, today=today)
        try:
            pages, nt.REVIZE_PAGES = nt.REVIZE_PAGES, REVIZE_PAGES
            try:
                nt.find_platform(helper, client)
                nt.check_minutes(helper, client, sample=2)
            finally:
                nt.REVIZE_PAGES = pages
        except Skipped:
            raise
        except nt.BrowserCheck as e:
            out.setdefault("refused", []).append({"host": _host(str(e)), "code": "browser_check", "url": str(e)})
        except nt.Stop as e:
            out["stopped"] = f"STOP {e}"[:300]
        except Exception as e:
            out["stopped"] = f"ERROR {type(e).__name__}: {str(e)[:200]}"
        site = helper.site
        out["readers"] = [k for k in READERS if k != "civicplus_calendar" and site.get(k)]
        if any(c.get("chosen") for c in site.get("calendars", [])):
            out["readers"].append("civicplus_calendar")
        out["reader_urls"] = {k: reader_url(k, site) for k in out["readers"]}
        if (site.get("laserfiche") or {}).get("browser_check"):
            out.setdefault("refused", []).append({"host": _host(site["laserfiche"].get("portal_url")),
                                                  "code": "browser_check"})
        out["reader_docs"] = {k: summarize_docs(v, today) for k, v in reader_docs(site).items()}
        docs = [d for k, v in reader_docs(site).items() for d in v]
        found_listing = None
        candidates = listing_links(page, home.url)[:2]
        boards = (site.get("revize") or {}).get("boards") or {}
        if boards and not docs:
            first = sorted(boards.items(), key=lambda kv: not re.search(r"council|select|aldermen|commission",
                                                                        kv[0], re.I))
            candidates = [u for _, u in first[:1]] + candidates[:1]
        for link in candidates if not docs else []:
            found_listing = found_listing or link
            text = get_text(client, link, out)
            if text is None:
                continue
            out["listing_read"] = True
            listed = dated_docs(text, link, today)
            out["page_reader_meetings"] = max(out.get("page_reader_meetings", 0), page_reader(text, link, today))
            if not listed:
                sub = next((u for u in listing_links(text, link) if u not in (link, found_listing)), None)
                if sub and (sub_text := get_text(client, sub, out)):
                    listed = dated_docs(sub_text, sub, today)
                    out["page_reader_meetings"] = max(out["page_reader_meetings"], page_reader(sub_text, sub, today))
                    if listed:
                        link = sub
            if listed:
                found_listing = link
                out["listing_docs"] = summarize_docs(listed, today)
                break
        out["listing_url"] = found_listing
        out["result"] = "read"
    except Skipped as e:
        out["result"] = "skipped"
        out["error"] = str(e)[:300]
    except Exception as e:
        out["result"] = "error"
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        out["trace"] = traceback.format_exc()[-800:]
    finally:
        out["robots"] = client.robots_seen
        out["requests"] = client.request_count
        out["seconds"] = round(time.time() - started)
        if client.skipped and out.get("result") != "skipped":
            # A request cut short by a stop: what was found may be missing what wasn't asked.
            out["result"] = "skipped"
            out["error"] = client.skipped
    return out


def summarize_docs(docs: list[dict], today: date) -> dict:
    """{agendas: n, minutes: n, newest_agendas, newest_minutes} for the last year's dated documents (a document of
    unknown kind counts toward both)."""
    since, until = (today - timedelta(days=365)).isoformat(), (today + timedelta(days=60)).isoformat()
    out = {}
    for kind, plural in (("agenda", "agendas"), ("minutes", "minutes")):
        days = sorted(d["date"] for d in docs if d["kind"] in (kind, "document") and d["date"] <= until)
        out[plural] = sum(1 for d in days if since <= d <= today.isoformat())
        out[f"newest_{plural}"] = days[-1] if days else None
    return out


# ---- From a town's check to its sources' observations -------------------------------------------------------------

def _place(vendor: str | None, url_or_host: str | None) -> str:
    host = url_or_host if url_or_host and "/" not in url_or_host else _host(url_or_host)
    return gate_slug(vendor or host or "")


def observations(check: dict, previous: dict | None, at: str, engine: str | None = None) -> list[dict]:
    """The observations a town's check gives (the rules are in this module's docstring). previous: the town's record
    in the state, or None."""
    result = check.get("result")
    if result in ("skipped", "no website", None):
        return []
    old = (previous or {}).get("sources") or {}
    site_host = check.get("site_host") or _host(check.get("website"))
    site_place = _place(None, site_host)
    on_site = [sid for sid in old if sid.split("/", 2)[2] == site_place]
    out: dict[str, dict] = {}

    def add(sid: str, **fields) -> None:
        o = {"geoid": check["geoid"], "source": sid, "at": at, "check": CHECK, **fields}
        out[sid] = {k: v for k, v in o.items() if v is not None}

    refusals = check.get("refused") or []
    home_robots = next((r for k, r in (check.get("robots") or {}).items() if _host(k) == site_host), {})
    if result in ("refused", "homepage error", "error"):
        refused = next((r for r in refusals if r.get("host") == site_host), refusals[0] if refusals else None)
        for sid in on_site or [f"town/minutes/{site_place}"]:
            if result == "refused" and refused:
                add(sid, result="refused", code=refused["code"], host=refused.get("host") or site_host,
                    vendor=vendor_group(refused.get("host") or site_host))
            else:
                add(sid, result="error", code="site_unreachable", host=site_host)
        _portal(check, add)
        return list(out.values())

    def refusal_on(host: str) -> dict | None:
        return next((r for r in refusals if r.get("host") and r["host"] == host), None)

    for key in check.get("readers") or []:
        reader = READERS[key]
        url = (check.get("reader_urls") or {}).get(key) or check.get("home_url")
        host = _host(url) or site_host
        place = _place(reader.vendor, host)
        docs = (check.get("reader_docs") or {}).get(key)
        kinds = reader.kinds or (tuple(k for k in ac.KINDS if docs.get(k)) if docs else None) or ac.KINDS
        for kind in kinds:
            sid = f"town/{kind}/{place}"
            fields = {"platform": reader.platform, "reader": "by hand" if reader.by_hand else reader.name,
                      "reader_exists": True, "listing_url": url, "vendor": reader.vendor}
            if r := refusal_on(host):
                add(sid, result="refused", code=r["code"], host=host, **fields)
            else:
                found = (docs or {}).get(kind)
                add(sid, result="readable", host=host, docs_found=found,
                    newest=(docs or {}).get(f"newest_{kind}"), **fields,
                    cause=_cause(old.get(sid), reader, engine))
    if not check.get("readers"):
        listing = check.get("listing_url")
        platform = next(iter(check.get("marks") or []), None)
        page_links = (check.get("page_reader_meetings") or 0) >= PAGE_OF_LINKS_MEETINGS
        fields = {"platform": PAGE_OF_LINKS.platform if page_links else platform,
                  "reader": PAGE_OF_LINKS.name if page_links else None, "reader_exists": page_links,
                  "listing_url": listing}
        if listing:
            host = _host(listing)
            place = _place(vendor_group(host), host)
            docs = check.get("listing_docs") or {}
            for kind in ac.KINDS:
                sid = f"town/{kind}/{place}"
                if r := refusal_on(host):
                    add(sid, result="refused", code=r["code"], host=host, vendor=vendor_group(host), **fields)
                elif docs.get(kind):
                    add(sid, result="readable", host=host, docs_found=docs[kind], newest=docs.get(f"newest_{kind}"),
                        vendor=vendor_group(host), **fields)
                else:
                    add(sid, result="none", host=host, docs_found=0, listing_read=bool(check.get("listing_read")),
                        vendor=vendor_group(host), **fields)
        else:
            # No link to agendas or minutes on a homepage read in full.
            add(f"town/minutes/{site_place}", result="none", host=site_host, docs_found=0, listing_read=True,
                **fields)
    if home_robots.get("disallows_home"):
        # robots.txt shuts out the engine's product token: every source on the site's host is refused by it.
        for sid in [s for s in out if out[s].get("host") == site_host] or [f"town/minutes/{site_place}"]:
            kept = {k: v for k, v in (out.get(sid) or {}).items()
                    if k not in ("geoid", "source", "at", "check", "result", "docs_found", "newest", "listing_read",
                                 "cause")}
            add(sid, **{**kept, "result": "refused", "code": "robots_disallow", "host": site_host})
    for sid in on_site:
        # The host answered: a refusal seen last time is over, though this check named its sources otherwise.
        last = next(iter((old[sid].get("observations") or [])), {})
        if sid not in out and last.get("result") == "refused" and last.get("host") == site_host:
            add(sid, result="readable", host=site_host)
    _portal(check, add)
    return list(out.values())


def _cause(old: dict | None, reader: Reader, engine: str | None) -> str | None:
    """A reader's launch, as why a source opens: it was last seen with no reader, or one set by hand."""
    if reader.by_hand or not old or old.get("status") not in ("no_reader", "needs_config"):
        return None
    return f"reader {reader.name}" + (f" in {engine}" if engine else "")


def _portal(check: dict, add) -> None:
    """Rhode Island's Open Meetings portal, where it was read."""
    refused = next((r for r in check.get("refused") or [] if r.get("host") == "opengov.sos.ri.gov"), None)
    if refused:
        for kind in ac.KINDS:
            add(f"state-portal/{kind}/ri-opengov", result="refused", code=refused["code"],
                host="opengov.sos.ri.gov", vendor="ri-opengov", platform="Open Meetings portal")
    elif "ri_portal" in check:
        for kind in ac.KINDS:
            add(f"state-portal/{kind}/ri-opengov", result="readable" if check["ri_portal"] else "none",
                host="opengov.sos.ri.gov", vendor="ri-opengov", platform="Open Meetings portal", reader="opengov",
                reader_exists=True, docs_found=check["ri_portal"], listing_read=True)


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
        return not (record or {}).get("site_town")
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


def select(rows: list[dict], websites: dict[str, str], previous: dict | None, switches: dict, how: str,
           geoids: list[str], sites: dict[str, dict], today: date, problems: list[str]) -> list[dict]:
    """The towns to check, each {geoid, name, state, website}, largest first."""
    towns = (previous or {}).get("towns") or {}
    off = (switches or {}).get("off") or {}
    by_geoid = {r["geoid"]: r for r in rows}
    if how == "geoids":
        for g in geoids:
            if g not in by_geoid:
                problems.append(f"{g} isn't a municipality of the state: not checked")
        chosen = [by_geoid[g] for g in dict.fromkeys(geoids) if g in by_geoid]
    elif how == "due":
        chosen = [r for r in rows if due(r["geoid"], towns.get(r["geoid"]), today) and r["geoid"] not in sites]
    elif how == "unheld":
        chosen = [r for r in rows if not _held(towns.get(r["geoid"]) or {}) and r["geoid"] not in sites]
    else:
        raise ValueError(how)
    out = []
    for r in chosen:
        if r["geoid"] in off:
            problems.append(f"{r['geoid']} {r['name']} is switched off: not checked")
            continue
        site = websites.get(r["geoid"])
        if not site and r["state"].upper() != "RI":
            problems.append(f"{r['geoid']} {r['name']} has no website: not checked")
            continue
        out.append({"geoid": r["geoid"], "name": r["name"], "state": r["state"], "website": site,
                    "population": int(r.get("population") or 0)})
    return sorted(out, key=lambda t: -t["population"])


# ---- The run -------------------------------------------------------------------------------------------------------

def stop_time(start: datetime, stop_at: str) -> datetime:
    """The first stop_at (HH:MM, UTC) after start."""
    h, m = (int(x) for x in stop_at.split(":"))
    found = datetime.combine(start.date(), dtime(h, m), timezone.utc)
    return found if found > start else found + timedelta(days=1)


def run(towns: list[dict], previous: dict | None, pace: Pace, out_file, start: datetime, stop: datetime,
        threads: int = THREADS, engine: str | None = None, now=lambda: datetime.now(timezone.utc),
        make_client=Client, log=print) -> dict:
    """Each town checked, its observations written to out_file (JSON lines) as it ends. Its counts."""
    old = (previous or {}).get("towns") or {}
    lock = threading.Lock()
    counts = {"towns": 0, "checked": 0, "skipped": 0, "not_started": 0, "observations": 0, "results": {}}
    today = start.date()

    def one(town):
        if pace.stopping:
            return town, {"result": "skipped", "error": pace.stopping}
        client = make_client(pace)
        return town, check_town(town, client, today)

    def done(town, check):
        found = observations(check, old.get(town["geoid"]), now().isoformat(timespec="seconds"), engine)
        with lock:
            counts["towns"] += 1
            counts["skipped" if check.get("result") == "skipped" else "checked"] += 1
            for o in found:
                out_file.write(json.dumps(o, sort_keys=True) + "\n")
                counts["observations"] += 1
                counts["results"][o["result"]] = counts["results"].get(o["result"], 0) + 1
                log(json.dumps({"geoid": o["geoid"], "name": town["name"], "source": o["source"],
                                "result": o["result"], "code": o.get("code"), "host": o.get("host"),
                                "docs": o.get("docs_found")}))
            if not found:
                log(json.dumps({"geoid": town["geoid"], "name": town["name"], "result": check.get("result"),
                                "why": check.get("error")}))
            out_file.flush()

    pending = list(towns)
    with ThreadPoolExecutor(threads) as pool:
        running = set()
        while pending or running:
            while pending and len(running) < threads and not pace.stopping:
                if now() >= stop - TOWN_MARGIN:
                    pace.stop(f"within {TOWN_MARGIN} of {stop:%H:%M} UTC")
                    break
                if pace.too_limited:
                    pace.stop(f"{STOP_GROUPS} groups asked to wait")
                    break
                running.add(pool.submit(one, pending.pop(0)))
            if not running:
                break
            finished, running = wait(running, timeout=30, return_when=FIRST_COMPLETED)
            if now() >= stop:
                pace.stop(f"{stop:%H:%M} UTC")
            for f in finished:
                done(*f.result())
    counts["not_started"] = len(pending)
    counts["stopped"] = pace.stopping
    counts["groups_stopped"] = sorted(pace.stopped_groups)
    return counts


def read_websites(path: Path, state: str) -> dict[str, str]:
    with open(path, newline="") as f:
        return {r["geoid"]: (r.get("website") or "").strip() for r in csv.DictReader(f)
                if r.get("geoid") and (r.get("state") or state).upper() == state.upper()}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state")
    p.add_argument("--municipalities", required=True, type=Path)
    p.add_argument("--websites", required=True, type=Path, help="CSV with geoid and website")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--geoids", help="comma-separated geoids, or @FILE with one a line")
    which.add_argument("--due", action="store_true")
    which.add_argument("--unheld", action="store_true")
    p.add_argument("--bucket", help="the coverage bucket")
    p.add_argument("--network", type=Path, help="the network's repository, for its towns with a site of their own")
    p.add_argument("--stop-at", default=DEFAULT_STOP_AT, help="HH:MM UTC: nothing asked after it")
    p.add_argument("--threads", type=int, default=THREADS)
    p.add_argument("--dry-run", type=Path, metavar="OUT", help="write the observations here, not to the bucket")
    p.add_argument("--today")
    a = p.parse_args(argv)
    if not a.dry_run and not a.bucket:
        p.error("--bucket, or --dry-run")
    if (a.due or a.unheld) and not a.bucket:
        p.error("--due and --unheld read the state from --bucket")
    if not re.fullmatch(r"\d{1,2}:\d{2}", a.stop_at):
        p.error("--stop-at is HH:MM")
    start = datetime.now(timezone.utc)
    stop = stop_time(start, a.stop_at)
    today = date.fromisoformat(a.today) if a.today else start.date()
    st = a.state.lower()
    with open(a.municipalities, newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["state"].upper() == a.state.upper()]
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
    if a.geoids:
        text = Path(a.geoids[1:]).read_text() if a.geoids.startswith("@") else a.geoids.replace(",", "\n")
        geoids = [g.strip() for g in text.splitlines() if g.strip()]
    how = "geoids" if a.geoids else "due" if a.due else "unheld"
    towns = select(rows, websites, previous, switches, how, geoids, sites if how != "geoids" else {}, today,
                   problems)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    run_id = os.environ.get("AWS_BATCH_JOB_ID") or start.strftime("%Y%m%dT%H%M%SZ")
    key = f"{OBSERVATIONS}/{st}/{today.isoformat()}/{CHECK}-{run_id}.jsonl.gz"
    pace = Pace(Path(tempfile.mkdtemp(prefix="source-check-rate-")))
    signal.signal(signal.SIGTERM, lambda *_: pace.stop("stopped (SIGTERM)"))
    work = a.dry_run or Path(tempfile.mkdtemp(prefix="source-check-"))
    work.mkdir(parents=True, exist_ok=True)
    lines = work / f"{CHECK}-{run_id}.jsonl"
    engine = os.environ.get("PUBLICK_ENGINE_VERSION")
    with open(lines, "w") as out_file:
        try:
            counts = run(towns, previous, pace, out_file, start, stop, a.threads, engine)
        finally:
            out_file.flush()
            if store is not None and not a.dry_run and lines.stat().st_size:
                store.put(key, gzip.compress(lines.read_bytes()), "application/gzip")
    print(json.dumps({"state": a.state.upper(), "selected": len(towns), **counts, "problems": len(problems),
                      "written": None if a.dry_run else key}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
