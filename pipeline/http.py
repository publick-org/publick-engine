"""A small HTTP client that is gentle with public servers.

City websites rate-limit aggressively, so every request identifies the
project, waits between calls, and backs off on errors instead of hammering.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import ssl
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

RETRY_STATUS = {429, 500, 502, 503, 504}
# A page that checks the visitor's browser before showing the site (Cloudflare's, Imperva's). Publick never
# works around one: a reader that meets one stops.
BROWSER_CHECK = re.compile(r"Just a moment(?:\.\.\.|…)|Checking your browser|cf-browser-verification|"
                           r"challenges\.cloudflare\.com|_Incapsula_Resource", re.I)


# A file each browser check met is noted in, a line each (the address without its query), when the
# environment names one: pipeline/update.py gives each step its own, and records what it noted as the
# step's error, whatever the reader made of the exception.
BROWSER_CHECKS_ENV = "PUBLICK_BROWSER_CHECKS"
# Likewise, a file each request that failed is noted in, a line each: the kind of failure (browser_check, http,
# timeout, connection), its HTTP status if any, and the address without its query, tab-separated. A step that
# fails is given the last as its kind of error (pipeline/update.py), for the daily alert's causes.
FETCH_ERRORS_ENV = "PUBLICK_FETCH_ERRORS"
# And a file the platform of each host whose page it got is noted in (pipeline/platforms.py), a line each: the
# host and the platform, tab-separated. Kept in the town's run record for when the site stops answering.
PLATFORMS_ENV = "PUBLICK_PLATFORMS"
# The hosts not asked at all for now, because they answered an earlier run with a browser check, as JSON:
# {host: {"since": when first met, "until": when it's asked again}} (pipeline/update.py gives every step the
# town's, from data/checks.json). A request to one raises BrowserCheck without being sent, and is noted as held
# (HELD, before the address), so the step still reports it. Each is asked again about once a week, so a check
# that's lifted is noticed.
BROWSER_CHECK_HOLD_ENV = "PUBLICK_BROWSER_CHECK_HOLD"
HELD = "held "
# A file each host that answered a request normally is noted in, once a client, a line each: a host that answers
# some requests and screens others (a portal that screens only its downloads) isn't held back.
ANSWERED_ENV = "PUBLICK_ANSWERED_HOSTS"
# A file the step notes each source it couldn't read in, one a line: its config table ("meetings.civicclerk",
# "schedule_meetings"), its name, and its kind of error and HTTP status, tab-separated (note_failed_source()).
# The daily alert names each failing source by it, with its own kind of error (pipeline/alerts.py
# noted_sources()).
FAILED_SOURCES_ENV = "PUBLICK_FAILED_SOURCES"

# A source's kind of error when it still lists meetings but its documents can no longer be read: links it can't
# read, or none at all where its own history says there would be (pipeline/meetingdocs.py documents_missing()).
DOCUMENTS_MISSING = "documents_missing"

# Set by pipeline.update --dry-run for each step it runs: the step reads its sources as usual, but saves
# nothing to the document bucket (pipeline/documents.py, pipeline/bucket_data.py). Its data folder is a
# copy, so what it writes there is thrown away.
DRY_RUN_ENV = "PUBLICK_DRY_RUN"


def dry_run() -> bool:
    return bool(os.environ.get(DRY_RUN_ENV))


def is_browser_check(response) -> bool:
    """Whether a response is a browser check instead of the page asked for: Cloudflare's header for it, or
    a refusal whose page says so."""
    return response.headers.get("cf-mitigated") == "challenge" or (
        response.status_code in (403, 429, 503) and bool(BROWSER_CHECK.search((getattr(response, "text", "") or "")[:20000])))
# The longest a server's Retry-After is waited for, in seconds.
MAX_RETRY_AFTER = 300


def retry_after(value: str, now: datetime | None = None) -> float | None:
    """A Retry-After header in seconds, given as seconds ("120") or as a date
    ("Wed, 21 Oct 2026 07:28:00 GMT"), at most MAX_RETRY_AFTER; None if it has neither."""
    value = (value or "").strip()
    if value.isdigit():
        return min(int(value), MAX_RETRY_AFTER)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    seconds = (when - (now or datetime.now(timezone.utc))).total_seconds()
    return min(max(seconds, 0.0), MAX_RETRY_AFTER)


# The folder of HostLimiter's files: by default one in the system's temporary folder, shared by
# every process on the machine (the towns of one network job, each run in its own process).
RATE_DIR_ENV = "PUBLICK_RATE_DIR"


class HostLimiter:
    """Spaces requests to a host across every process on this machine, so towns that share a
    source share its rate limit rather than each keeping its own. Each host has a small file:
    when it was last asked, and until when it asked us to wait (Retry-After), read and written
    under a lock. A process waits its turn holding the lock, so the others queue behind it."""

    def __init__(self, directory: Path | str | None = None):
        self.directory = Path(directory or os.environ.get(RATE_DIR_ENV) or Path(tempfile.gettempdir()) / "publick-rate")

    def _update(self, host: str, change) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with open(self.directory / f"{host}.json", "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            try:
                state = json.loads(f.read() or "{}")
            except ValueError:
                state = {}
            state = change(state)
            f.seek(0)
            f.truncate()
            f.write(json.dumps(state))
            f.flush()

    def wait(self, host: str, interval: float, lane: str | None = None, lane_interval: float = 0.0) -> None:
        """Wait until interval seconds after the host was last asked by any process, and past any
        Retry-After it gave; then mark it asked now. A request in a lane (one path of the host, such
        as an API's listing) also waits lane_interval after the lane was last asked."""
        def turn(state: dict) -> dict:
            lanes = state.get("lanes", {})
            ready = max(state.get("last", 0.0) + interval, state.get("until", 0.0),
                        lanes.get(lane, 0.0) + lane_interval if lane else 0.0)
            # Never longer than the longest Retry-After honoured, should the clock have jumped.
            wait = min(ready - time.time(), max(interval, lane_interval, MAX_RETRY_AFTER))
            if wait > 0:
                time.sleep(wait)
            asked = time.time()
            return {**state, "last": asked, **({"lanes": {**lanes, lane: asked}} if lane else {})}
        self._update(host, turn)

    def hold(self, host: str, seconds: float) -> None:
        """The host asked for no requests for this many seconds (Retry-After): every process waits."""
        self._update(host, lambda state: {**state, "until": max(state.get("until", 0.0), time.time() + seconds)})

    def refuse(self, host: str, lane: str, seconds: float) -> None:
        """The host refused a lane: no process asks it again for this many seconds."""
        self._update(host, lambda state: {**state, "refused": {**state.get("refused", {}), lane: time.time() + seconds}})

    def refused_until(self, host: str, lane: str) -> float | None:
        """When the host's refusal of a lane ends (a time.time()), or None if it isn't refused."""
        found = []

        def read(state: dict) -> dict:
            found.append(state.get("refused", {}).get(lane, 0.0))
            return state
        self._update(host, read)
        return found[0] if found[0] > time.time() else None


# Hosts whose server sends a certificate chain that stops short of any root in the trust store, each
# with the one certificate (in pipeline/certs/) that joins it to a root the store has. SAU 10's website
# (Derry Cooperative School District) sends its certificate and Let's Encrypt's YR1, issued by ISRG Root
# YR, which no trust store had yet in 2026 (certifi 2026.10.23 hasn't it); Let's Encrypt publishes Root
# YR cross-signed by ISRG Root X1, which every store has, as the chain's next link. That intermediate
# is added for these hosts alone, to the trust store requests uses (certifi, or REQUESTS_CA_BUNDLE):
# verification stays on, and every other host is verified as before.
EXTRA_CERTIFICATES = {
    "www.sau10.nh.gov": "isrg-root-yr-by-x1.pem",
    "sau10.nh.gov": "isrg-root-yr-by-x1.pem",
}
CERTS_DIR = Path(__file__).parent / "certs"


class ExtraCertificate(HTTPAdapter):
    """Requests to one host verified with one more certificate than the trust store has: an
    intermediate the host's server leaves out of its chain (EXTRA_CERTIFICATES). The trust store
    requests would use is still loaded, as for any host, and the certificate must chain to it."""

    def __init__(self, pem: str, **kwargs):
        self.pem = pem
        super().__init__(**kwargs)

    def context(self):
        context = create_urllib3_context()
        # A certificate in the store is trusted as it stands when partial chains are allowed (urllib3
        # allows them): without, the chain must still end at a root of the store, so the added
        # certificate is only a link to one.
        context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
        context.load_verify_locations(cadata=self.pem)
        return context

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self.context()
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        # Through a proxy (HTTPS_PROXY), the connection to the host is made by the proxy manager.
        kwargs.setdefault("ssl_context", self.context())
        return super().proxy_manager_for(proxy, **kwargs)


def mount_extra_certificates(session: requests.Session) -> None:
    """Give each host in EXTRA_CERTIFICATES its certificate, on this session only."""
    for host, name in EXTRA_CERTIFICATES.items():
        session.mount(f"https://{host}/", ExtraCertificate((CERTS_DIR / name).read_text(encoding="ascii")))


class FetchError(Exception):
    def __init__(self, message: str, status: int | None = None, kind: str | None = None):
        super().__init__(message)
        self.status = status
        # browser_check, http, timeout or connection (note_fetch_error()); None for one that isn't a request's.
        self.kind = kind or ("http" if status else None)


class BrowserCheck(FetchError):
    """The site answered with a browser check (is_browser_check). It isn't asked again: the reader stops, and
    the site is asked to let the project in. Publick never works around one."""


def note_browser_check(where: str, held: bool = False) -> None:
    """Note a browser check met (or, held, one a request wasn't sent for) in the step's file, if it has one."""
    path = os.environ.get(BROWSER_CHECKS_ENV)
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write((HELD if held else "") + where + "\n")
        except OSError:
            pass  # The BrowserCheck raised still says so.


def note_fetch_error(error: FetchError, where: str) -> None:
    path = os.environ.get(FETCH_ERRORS_ENV)
    if path and error.kind:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{error.kind}\t{error.status or ''}\t{where}\n")
        except OSError:
            pass  # The error raised still says so.


def note_platform(host: str, response) -> None:
    """Note the platform a page shows, if it shows one (pipeline/platforms.py), when the environment names a file."""
    path = os.environ.get(PLATFORMS_ENV)
    if not path or "html" not in (response.headers.get("content-type") or "").lower():
        return
    try:
        from pipeline import platforms
        name = platforms.of_page(getattr(response, "text", "") or "")
        if name:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{host}\t{name}\n")
    except Exception:  # noqa: BLE001 - a note for the alert never stops a fetch
        pass


def note_failed_source(table: str, name: str, error: Exception | None = None, kind: str | None = None) -> None:
    """Note a source the step couldn't read (FAILED_SOURCES_ENV), when the environment names a file: its kind of
    error is kind if given (DOCUMENTS_MISSING), else a failed request's (FetchError.kind), else reader_error (a page
    it couldn't parse, or one that lists nothing after listing meetings)."""
    path = os.environ.get(FAILED_SOURCES_ENV)
    if not path or not table:
        return
    kind = kind or (error.kind if isinstance(error, FetchError) else None) or "reader_error"
    status = error.status if isinstance(error, FetchError) else None
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{table}\t{name}\t{kind}\t{status or ''}\n")
    except OSError:
        pass  # The step's own error still says so.


def note_answered(host: str) -> None:
    path = os.environ.get(ANSWERED_ENV)
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(host + "\n")
        except OSError:
            pass  # Only the hold is less precise.


def browser_check_hold() -> dict:
    """The hosts held back (BROWSER_CHECK_HOLD_ENV): {host: {"since", "until"}}, those whose hold hasn't ended."""
    try:
        hold = json.loads(os.environ.get(BROWSER_CHECK_HOLD_ENV) or "{}")
    except ValueError:
        return {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {host: h for host, h in hold.items() if isinstance(h, dict) and str(h.get("until", "")) > now}


class Refused(FetchError):
    """A lane the host refused (Lane): this request, or another process's within the cool-down."""


@dataclass(frozen=True)
class Lane:
    """Requests to one path of a host (an API's listing, not the lookups under it) that keep their
    own, longer interval between them, and that the host may refuse on their own. A 403, or a 429
    still answered after every retry, is a refusal: no process on the machine asks the path again
    for cooldown seconds, and each request in that time raises Refused without being sent."""
    path: str
    interval: float
    cooldown: float


class PoliteClient:
    def __init__(self, user_agent: str, delay: float = 3.0, retries: int = 3, timeout: float = 30.0,
                 limiter: HostLimiter | None = None, lanes: tuple[Lane, ...] = ()):
        """With a limiter, the delay is kept between any two requests to a host from any process
        on the machine using one, not only this client's own, and so are the lanes' intervals and
        refusals. Without one, they're kept by this client alone."""
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        mount_extra_certificates(self.session)
        self.delay = delay
        self.retries = retries
        self.timeout = timeout
        self.limiter = limiter
        self.lanes = {lane.path: lane for lane in lanes}
        self._last = 0.0
        self._lane_last: dict[str, float] = {}
        self._refused: dict[str, float] = {}
        self.request_count = 0
        self.held = browser_check_hold()
        self._answered: set[str] = set()

    def _refused_until(self, host: str, lane: Lane) -> float | None:
        if self.limiter:
            return self.limiter.refused_until(host, lane.path)
        until = self._refused.get(lane.path, 0.0)
        return until if until > time.time() else None

    def _refuse(self, host: str, lane: Lane, status: int) -> Refused:
        if self.limiter:
            self.limiter.refuse(host, lane.path, lane.cooldown)
        else:
            self._refused[lane.path] = time.time() + lane.cooldown
        # The host and path only: never the query, which may carry a key.
        return Refused(f"{host}{lane.path}: HTTP {status}", status)

    def _wait(self, host: str, lane: Lane | None) -> None:
        if self.limiter:
            self.limiter.wait(host, self.delay, lane.path if lane else None, lane.interval if lane else 0.0)
            return
        ready = max(self._last + self.delay, self._lane_last.get(lane.path, 0.0) + lane.interval if lane else 0.0)
        wait = ready - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        if lane:
            self._lane_last[lane.path] = time.monotonic()

    def get(self, url: str) -> requests.Response:
        return self._request(url)

    def location(self, url: str) -> str | None:
        """Where a link that redirects leads (a short link's file): the Location it answers with, read with a
        HEAD request (a GET without following it where the host refuses HEAD), spaced and retried as a GET is.
        None when it doesn't redirect."""
        try:
            response = self._request(url, method="HEAD")
        except FetchError as e:
            if e.status not in (405, 501):
                raise
            response = self._request(url, method="GET", follow=False)
        target = response.headers.get("Location") if 300 <= response.status_code < 400 else None
        return urljoin(url, target) if target else None

    def post_json(self, url: str, body: dict) -> requests.Response:
        """A POST of a JSON body, as a web service asks for its answer (a SharpSchool site's
        listing of a folder), spaced and retried as a GET is."""
        return self._request(url, body)

    def _request(self, url: str, body: dict | None = None, method: str = "GET",
                 follow: bool = True) -> requests.Response:
        try:
            return self._send(url, body, method, follow)
        except FetchError as e:
            parts = urlsplit(url)
            # The host and path only: never the query, which may carry a key.
            note_fetch_error(e, f"{parts.scheme}://{parts.hostname or ''}{parts.path}")
            raise

    def _send(self, url: str, body: dict | None, method: str, follow: bool) -> requests.Response:
        last_error, asked = None, None
        parts = urlsplit(url)
        host = parts.hostname or ""
        lane = self.lanes.get(parts.path.rstrip("/"))
        if lane and (until := self._refused_until(host, lane)):
            ends = datetime.fromtimestamp(until, timezone.utc).strftime("%H:%M UTC")
            raise Refused(f"{host}{lane.path}: refused earlier, not asked again before {ends}", 403)
        if host in self.held:
            # Answered an earlier run with a browser check: not asked until the weekly check.
            where = f"{parts.scheme}://{host}{parts.path}"
            note_browser_check(where, held=True)
            hold = self.held[host]
            raise BrowserCheck(f"{where}: answered with a browser check since {str(hold.get('since', ''))[:10]}; "
                               f"not asked again before {str(hold['until'])[:10]}", None, "browser_check")
        for attempt in range(self.retries + 1):
            if attempt:
                # 10s, 30s, 90s, or longer if the server asked for longer.
                time.sleep(max(10 * 3 ** (attempt - 1), asked or 0))
            self._wait(host, lane)
            self._last = time.monotonic()
            self.request_count += 1
            try:
                if body is not None:
                    response = self.session.post(url, json=body, timeout=self.timeout)
                elif method == "HEAD":
                    response = self.session.head(url, timeout=self.timeout, allow_redirects=False)
                elif not follow:
                    response = self.session.get(url, timeout=self.timeout, allow_redirects=False)
                else:
                    response = self.session.get(url, timeout=self.timeout)
            except requests.RequestException as e:
                last_error, asked = e, None
                continue
            if is_browser_check(response):
                # The host and path only: never the query, which may carry a key.
                where = f"{parts.scheme}://{host}{parts.path}"
                note_browser_check(where)
                raise BrowserCheck(f"{where}: answered with a browser check", response.status_code, "browser_check")
            if response.status_code in RETRY_STATUS:
                last_error = FetchError(f"HTTP {response.status_code}", response.status_code)
                asked = retry_after(response.headers.get("Retry-After", ""))
                if asked and self.limiter:
                    self.limiter.hold(host, asked)
                continue
            if lane and response.status_code == 403:
                raise self._refuse(host, lane, 403)
            if response.status_code >= 400:
                raise FetchError(f"{url}: HTTP {response.status_code}", response.status_code)
            note_platform(host.lower(), response)
            if host not in self._answered:
                self._answered.add(host)
                note_answered(host)
            return response
        if lane and getattr(last_error, "status", None) == 429:
            # Still too many after every retry and every Retry-After: refused.
            raise self._refuse(host, lane, 429)
        status = getattr(last_error, "status", None)
        kind = "http" if status else "timeout" if isinstance(last_error, requests.Timeout) else "connection"
        raise FetchError(f"{url}: {last_error}", status, kind)
