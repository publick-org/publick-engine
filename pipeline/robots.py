"""Each host's robots.txt, obeyed by every request the engine's client makes (pipeline/http.py PoliteClient).

A request a host's robots.txt disallows isn't sent: it fails as http.RobotsDisallowed, which the source's step records as
its error. The host's Crawl-delay, where it gives one, is the least time between two requests to it, when that's
longer than the client's own delay. Rules are read as RFC 9309 says, with Google's reading of the parts it leaves
open:

- The group for Publick's product token (PRODUCT_TOKEN, matched case-insensitively against each group's
  user-agent lines) if the file has one, else the group for `*`. Groups that name the same agent are merged.
- The longest matching rule wins; between an allow and a disallow of the same length, allow. `*` matches any run
  of characters and a final `$` the end of the path. Rules match the path with its query.
- A robots.txt that answers 4xx (none, or the host refuses it) allows everything. One that answers 5xx, or
  doesn't answer, after the client's retries, disallows everything for the run, and says so in the error.
- At most MAX_BYTES of the file are read.

A file is read once a process and kept for the run; a run's processes don't share it (a fresh runner has nothing to
share, and one request a host per step is cheap).

EXCEPTIONS are kept in one place, by platform rather than by town, so a new town on the same platform is covered
without a change here: a host (or host suffix) and a path prefix, with why. Two kinds:

- "api": a documented service for programs (an Open311 or statistics API, a published calendar feed). robots.txt is
  written for crawlers, and these keep their own published limits, so neither its rules nor its Crawl-delay apply.
- "linked": documents and listings a public page of the source itself links to or loads, read from where the page
  reads them, whose host's robots.txt disallows crawlers. The rules don't stop them; Crawl-delay still applies.
  Each is listed here, by name, so the readers that need one stay visible.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

PRODUCT_TOKEN = "publick"
# RFC 9309: a crawler must read at least 500 KiB of a robots.txt.
MAX_BYTES = 500 * 1024
# The longest Crawl-delay obeyed, in seconds: past this a host's step would run for hours. A longer one is noted.
MAX_CRAWL_DELAY = 60.0


@dataclass(frozen=True)
class Exempt:
    host: str  # an exact host, a suffix starting with "." (".primegov.com"), or "" for any host
    path: str  # a path prefix; "" for the whole host
    kind: str  # "api" or "linked"
    why: str

    def covers(self, host: str, path: str) -> bool:
        if not self.host:
            host_ok = True
        elif self.host.startswith("."):
            host_ok = host.endswith(self.host)
        else:
            host_ok = host == self.host
        return host_ok and path.startswith(self.path)


EXCEPTIONS = (
    Exempt("seeclickfix.com", "/open311/", "api", "SeeClickFix's Open311 API, for programs"),
    Exempt("seeclickfix.com", "/api/", "api", "SeeClickFix's own API, for programs"),
    Exempt("api.bls.gov", "", "api", "BLS's Public Data API, for programs"),
    Exempt("api.censusreporter.org", "", "api", "Census Reporter's API, for programs"),
    Exempt("calendar.google.com", "/calendar/ical/", "api", "a calendar's published iCal feed, for calendar apps"),
    Exempt(".community.highbond.com", "/Services/MeetingsService.svc/", "linked",
               "Diligent Community's portal page loads its meetings from this service"),
    Exempt(".community.highbond.com", "/document/", "linked", "documents the Diligent Community portal links"),
    Exempt(".primegov.com", "/api/v2/PublicPortal/", "linked", "PrimeGov's portal page loads its meetings here"),
    Exempt(".primegov.com", "/Public/CompiledDocument", "linked", "agendas the PrimeGov portal links"),
    Exempt("", "/portal/svc/ContentItemSvc.asmx/", "linked",
               "a SharpSchool site's document pages load their folders from this service"),
    Exempt("drive.google.com", "/embeddedfolderview", "linked", "a Drive folder a source's page embeds"),
    Exempt("drive.google.com", "/uc", "linked", "a Drive file a source's page links"),
    Exempt("drive.usercontent.google.com", "/download", "linked", "a Drive file a source's page links"),
    Exempt("files.smartsites.parentsquare.com", "", "linked", "documents a ParentSquare school site links"),
    Exempt("", "/Portals/", "linked", "documents a DNN city site links, kept under its /Portals/ folder"),
)


def exception_for(host: str, path: str) -> Exempt | None:
    host = host.lower()
    return next((e for e in EXCEPTIONS if e.covers(host, path)), None)


@dataclass
class Rules:
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)
    crawl_delay: float | None = None
    unreachable: str | None = None  # why everything is disallowed: the robots.txt couldn't be read

    def allows(self, path: str) -> bool:
        if self.unreachable:
            return False
        best: tuple[int, bool] | None = None
        for allow, pattern in self.rules:
            if matches(pattern, path):
                rank = (len(pattern), allow)
                if best is None or rank > best:
                    best = rank
        return True if best is None else best[1]

    def rule_for(self, path: str) -> str | None:
        """The rule that disallows a path, for its error."""
        found = [(len(p), p) for allow, p in self.rules if not allow and matches(p, path)]
        return max(found)[1] if found else None


def _pattern(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    return re.compile(".*".join(re.escape(part) for part in normalise(body).split("*")) + ("$" if anchored else ""))


_compiled: dict[str, re.Pattern] = {}


def matches(pattern: str, path: str) -> bool:
    if pattern not in _compiled:
        _compiled[pattern] = _pattern(pattern)
    return _compiled[pattern].match(normalise(path)) is not None


def normalise(text: str) -> str:
    """A path or pattern with its percent-escapes decoded, except an escaped slash, so "%7E" and "~" compare equal."""
    return unquote(text.replace("%2F", "%252F").replace("%2f", "%252F"))


def parse(text: str, token: str = PRODUCT_TOKEN) -> Rules:
    """The rules of a robots.txt for `token`'s group, or `*`'s when it has none."""
    groups: list[tuple[list[str], list[tuple[bool, str]], list[float]]] = []
    agents_open = False
    for raw in text[:MAX_BYTES].splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not agents_open:
                groups.append(([], [], []))
                agents_open = True
            groups[-1][0].append(value.lower())
            continue
        agents_open = False
        if not groups:
            continue
        if key in ("allow", "disallow"):
            # An empty disallow allows everything: it isn't a rule.
            if value:
                groups[-1][1].append((key == "allow", value))
        elif key == "crawl-delay":
            try:
                groups[-1][2].append(float(value))
            except ValueError:
                pass
    own = [g for g in groups if any(a != "*" and a in token.lower() for a in g[0])]
    chosen = own or [g for g in groups if "*" in g[0]]
    delays = [d for g in chosen for d in g[2] if d > 0]
    return Rules([r for g in chosen for r in g[1]], max(delays) if delays else None)


def target(url: str) -> tuple[str, str]:
    """A URL's host and the path, with its query, that rules are matched against."""
    parts = urlsplit(url)
    return (parts.hostname or "").lower(), (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def robots_url(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/robots.txt"
