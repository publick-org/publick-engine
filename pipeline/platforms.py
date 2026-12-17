"""Which platform a site is on, from what its pages and files show, for the daily alert's causes.

A source's failures are grouped across towns by its platform (pipeline/alerts.py). A reader of one platform
knows its own (meeting_sources.MeetingSource.platform); a reader of any site (a page of links, a schedule)
doesn't, and once the site answers with a browser check its pages show nothing of it. So the platform is
recognized whenever the site answers well, from its own marks, and kept: pipeline/http.py notes the platform of
each page it gets (PLATFORMS_ENV), pipeline/update.py gives each step's in its result, and pipeline/network.py
keeps every host's last one in the town's run record (platforms), with those its saved documents' addresses show
(stored()), for when the site stops answering.

The marks are each platform's reader module's own, so a platform is named in one place: a reader module may have
SITE_MARK, a pattern its sites' pages carry in their markup (their stylesheets' and scripts' host, the classes
its templates give), and URL_MARK, one its files' addresses match on the site's own host. The platform's name
is the reader's (MeetingSource.platform). A town's table can still name it (platform = "..."), which wins.
"""

from __future__ import annotations

import importlib
import re
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import data_format, meeting_sources

# How much of a page is looked through for its marks.
PAGE_CHARS = 200_000


@cache
def marks() -> tuple[tuple[str, re.Pattern | None, re.Pattern | None], ...]:
    """(platform, page mark, address mark) for each reader module that has either."""
    found = []
    for source in meeting_sources.SOURCES:
        if not (source.platform and source.checker):
            continue
        module = importlib.import_module(source.checker)
        site, url = getattr(module, "SITE_MARK", None), getattr(module, "URL_MARK", None)
        if site or url:
            found.append((source.platform, re.compile(site, re.I) if site else None,
                          re.compile(url, re.I) if url else None))
    return tuple(found)


def of_page(text: str) -> str | None:
    """The platform a page's markup shows, or None."""
    head = text[:PAGE_CHARS]
    return next((name for name, site, _ in marks() if site and site.search(head)), None)


def of_url(url: str) -> str | None:
    """The platform a file's address shows (a file in its resource manager), or None."""
    return next((name for name, _, mark in marks() if mark and mark.search(url)), None)


def urls_in(value) -> list[str]:
    if isinstance(value, str):
        return [value] if value.startswith(("http://", "https://")) else []
    if isinstance(value, dict):
        return [u for v in value.values() for u in urls_in(v)]
    if isinstance(value, list):
        return [u for v in value for u in urls_in(v)]
    return []


def stored(data: Path) -> dict[str, str]:
    """Each host the town's saved meetings link a file on that shows its platform (of_url()), and the platform."""
    path = data / "meetings" / "meetings.json"
    try:
        store = data_format.load("meetings", path, {})
    except (OSError, ValueError, data_format.FormatError):
        return {}
    found = {}
    for url in urls_in(store):
        host = urlsplit(url).netloc.lower()
        if host and host not in found and (name := of_url(url)):
            found[host] = name
    return found
