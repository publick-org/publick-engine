"""Each host's Crawl-delay, read from its robots.txt and waited by the engine's client (pipeline/http.py PoliteClient).

robots.txt never stops a request: its allow and disallow rules aren't read, and a file that can't be read blocks
nothing. The only part used is Crawl-delay, the least time between two requests to the host, waited when it's longer
than the client's own delay and capped at MAX_CRAWL_DELAY. It's taken from the group for Publick's product token
(PRODUCT_TOKEN: a user-agent line whose product token, before any "/", is it, case-insensitively) if the file has
one, else the group for `*`, as RFC 9309 groups a file. Lines other than user-agent, allow, disallow and crawl-delay
(a sitemap) are skipped without closing a group, and a byte-order mark is ignored. At most MAX_BYTES are read.

The file is asked for once, before the first request to a scheme and host. One that's missing (4xx), redirects more
than the client follows, errs (5xx), asks to wait (429) or doesn't answer gives no Crawl-delay: the client's own delay
applies. A 429's Retry-After is still waited: by every process with the same HostLimiter, or by the client. An answer
is kept for a day (KEEP), one that couldn't be read for an hour (KEEP_UNREACHABLE), by the client and, with a
HostLimiter, in its directory for every process on the machine, by scheme and host, so towns on one platform read its
file once. While the file can't be read, the last good copy's Crawl-delay still applies.

EXCEPTIONS are the documented services for programs (an Open311 or statistics API, a published calendar feed),
kept in one place by platform rather than by town. They keep their own published limits, so their robots.txt isn't
read and no Crawl-delay applies.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

PRODUCT_TOKEN = "publick"
# RFC 9309: a crawler must read at least 500 KiB of a robots.txt.
MAX_BYTES = 500 * 1024
# The longest Crawl-delay obeyed, in seconds: past this a host's step would run for hours. A longer one is noted.
MAX_CRAWL_DELAY = 60.0
# How long a file read is kept (RFC 9309 allows a day), and an answer that couldn't be read.
KEEP = 24 * 3600.0
KEEP_UNREACHABLE = 3600.0


@dataclass(frozen=True)
class Exempt:
    host: str  # an exact host
    path: str  # a path prefix; "" for the whole host
    why: str

    def covers(self, host: str, path: str) -> bool:
        return host == self.host and path.startswith(self.path)


EXCEPTIONS = (
    Exempt("seeclickfix.com", "/open311/", "SeeClickFix's Open311 API, for programs"),
    Exempt("seeclickfix.com", "/api/", "SeeClickFix's own API, for programs"),
    Exempt("api.bls.gov", "", "BLS's Public Data API, for programs"),
    Exempt("api.censusreporter.org", "", "Census Reporter's API, for programs"),
    Exempt("calendar.google.com", "/calendar/ical/", "a calendar's published iCal feed, for calendar apps"),
)


def exception_for(host: str, path: str) -> Exempt | None:
    host = host.lower()
    return next((e for e in EXCEPTIONS if e.covers(host, path)), None)


@dataclass
class Rules:
    """What a host's robots.txt says the client keeps to: its Crawl-delay, if it gives one."""
    crawl_delay: float | None = None
    unreachable: str | None = None  # why there's no file to go by: it couldn't be read

    def to_json(self) -> dict:
        return {"crawl_delay": self.crawl_delay, "unreachable": self.unreachable}

    @classmethod
    def from_json(cls, data: dict) -> Rules:
        delay = data.get("crawl_delay")
        return cls(float(delay) if delay is not None else None, data.get("unreachable"))


def parse(text: str, token: str = PRODUCT_TOKEN) -> Rules:
    """The Crawl-delay of a robots.txt for `token`'s group, or `*`'s when it has none."""
    groups: list[tuple[list[str], list[float]]] = []
    agents_open = False
    for raw in text[:MAX_BYTES].lstrip("\ufeff").splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not agents_open:
                groups.append(([], []))
                agents_open = True
            groups[-1][0].append(value.lower())
            continue
        if key not in ("allow", "disallow", "crawl-delay"):
            # Another record (a sitemap, or one this reader doesn't know) neither belongs to a group nor ends one.
            continue
        agents_open = False
        if groups and key == "crawl-delay":
            try:
                groups[-1][1].append(float(value))
            except ValueError:
                pass
    own = [g for g in groups if any(product(a) == token.lower() for a in g[0])]
    chosen = own or [g for g in groups if "*" in g[0]]
    delays = [d for g in chosen for d in g[1] if d > 0]
    return Rules(max(delays) if delays else None)


def product(agent: str) -> str:
    """A user-agent line's product token: "publick" of "Publick/1.0"."""
    return agent.split("/", 1)[0].strip().lower()


def decode(content: bytes) -> str:
    """A robots.txt's text: UTF-8 (RFC 9309), its byte-order mark dropped, a byte that isn't UTF-8 replaced."""
    return content[:MAX_BYTES].decode("utf-8-sig", errors="replace")


def target(url: str) -> tuple[str, str]:
    """A URL's host and the path, with its query, that EXCEPTIONS are matched against."""
    parts = urlsplit(url)
    return (parts.hostname or "").lower(), (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def key(url: str) -> str:
    """Which robots.txt a URL is under: its scheme and host, with any port (RFC 9309)."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def robots_url(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/robots.txt"
