"""Whether the built site names a meeting as on when its own page says it's off.

A meeting cancelled, postponed, taken off the town's listing, or doubted by a
correction (pipeline/meeting_status.py) is never confirmed in a
meetings calendar file (/meetings/calendar.ics, and each language's), and is
never a board's "Next meeting", on its page or the boards list (the elements
marked data-next-meeting). Each meeting's state is read from the site's open
data export (/data/meetings.json), which gives what its English page shows;
every language's pages are of the same meetings, by the same slugs.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path

from pipeline import meeting_status


def slug(url: str) -> str:
    """A meeting's slug, from its page's address in any language: the last part of its path."""
    return url.split("?", 1)[0].split("#", 1)[0].rstrip("/").rsplit("/", 1)[-1]


def exported(site_dir: Path) -> dict[str, dict] | None:
    """The site's meetings by slug, from its open data export; None where the site has none."""
    path = site_dir / "data" / "meetings.json"
    if not path.exists():
        return None
    return {slug(m["url"]): m for m in json.loads(path.read_text(encoding="utf-8"))["meetings"]}


def why_off(m: dict) -> str:
    """What makes a meeting not still on, for a failure's message."""
    return ", ".join(w for w, off in (("status " + str(m.get("status")), meeting_status.called_off(m)),
                                      ("not listed", meeting_status.removed(m)),
                                      ("doubtful", meeting_status.doubtful(m))) if off)


def calendar_problems(text: str, meetings: dict[str, dict]) -> list[str]:
    """Each event of a calendar file that's confirmed for a meeting that isn't still on."""
    problems, event = [], None
    for line in text.replace("\r\n ", "").replace("\r\n\t", "").split("\r\n"):
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT" and event is not None:
            m = meetings.get(slug(event.get("URL", "")))
            if event.get("STATUS") == "CONFIRMED" and m and not meeting_status.still_on(m):
                problems.append(f"{event.get('URL')} is confirmed in the calendar file, but it isn't on ({why_off(m)})")
            event = None
        elif event is not None:
            key, _, value = line.partition(":")
            event[key.split(";", 1)[0]] = value
    return problems


class _NextMeetings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag, attrs):
        url = dict(attrs).get("data-next-meeting")
        if url:
            self.found.append(url)


def next_meeting_problems(html: str, meetings: dict[str, dict]) -> list[str]:
    """Each "Next meeting" on a page (data-next-meeting) that names a meeting that isn't still on, or one the export
    doesn't have."""
    parser = _NextMeetings()
    parser.feed(html)
    problems = []
    for url in parser.found:
        m = meetings.get(slug(url))
        if m is None:
            problems.append(f"the next meeting {url} isn't in the open data export")
        elif not meeting_status.still_on(m):
            problems.append(f"the next meeting {url} isn't on ({why_off(m)})")
    return problems


def site_problems(site_dir: Path, prefixes) -> list[str]:
    """Every problem above on the built site, in each language (prefixes: "" for English, "/es", ...)."""
    meetings = exported(site_dir)
    if meetings is None:
        return []
    problems = []
    for prefix in prefixes:
        folder = site_dir / prefix.lstrip("/") / "meetings"
        calendar = folder / "calendar.ics"
        if calendar.exists():
            problems += [f"{prefix}/meetings/calendar.ics: {p}" for p in
                         calendar_problems(calendar.read_bytes().decode("utf-8"), meetings)]
        boards = folder / "boards"
        for page in sorted(boards.rglob("index.html")) if boards.exists() else []:
            where = f"{prefix}/{page.parent.relative_to(site_dir / prefix.lstrip('/')).as_posix()}/"
            problems += [f"{where}: {p}" for p in next_meeting_problems(page.read_text(encoding="utf-8"), meetings)]
    return problems
