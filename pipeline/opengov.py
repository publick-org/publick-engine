"""A public body's meetings from Rhode Island's Open Meetings portal (opengov.sos.ri.gov).

Every Rhode Island public body files its meeting notices, agendas and minutes
with the Secretary of State's Open Meetings portal (R.I. Gen. Laws 42-46-6
and 42-46-7), so one reader serves any of them: South Kingstown's School
Committee, which the town's own meeting portal doesn't carry, among them.

The portal's RSS feeds list meetings of the public bodies whose names begin
with `PublicBodies=` (a prefix: "Central Falls" is every Central Falls body,
"Pawtucket School Committee" the committee and its subcommittees; a comma
list is read as one name): upcoming (feedType=1), completed (3, the whole
history, a few hundred kilobytes for one body and megabytes for a city) and
cancelled (4). `FromDate` and `ToDate` filter by month and day, in every year
the portal has (12/01-12/13 is December 1 to 13 of each year since 2004), so
a window's other years are dropped here, by date. Each item links the
meeting's page (`MeetingInformation?MeetingID=`) and gives its date and
time, and its location before "Filed on"; only an upcoming item's title names
its body ("Central Falls City Council - 12/14/2026 06:00 PM"), a completed or
cancelled one's is " - 12/14/2026 06:00 PM". The meeting's page names the body and lists the
agendas filed for it, an amended agenda after the first, and the minutes,
each a file the portal serves from `/Common/DownloadMeetingFiles?FilePath=`.
A page marked "Annual Calendar" (the year's list of regular meetings) or
"Public Announcement" (a hearing or other posting that isn't a meeting
notice) isn't a meeting.

This module has the parts that need no network or storage; the run is
pipeline/fetch_opengov_meetings.py.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from pipeline import clerkbase

SOURCE = "opengov"
BASE = "https://opengov.sos.ri.gov"
# The portal's page of every body's meetings, linked as who posts them.
DASHBOARD = f"{BASE}/OpenMeetingsPublic/OpenMeetingDashboard?subtopmenuId=201"
FEEDS = {"upcoming": 1, "completed": 3, "cancelled": 4}

# "Agenda filed on Oct  8 2026, 03:43PM by ...", "SC Approved - 9.22.2026, Minutes filed on Sep 22 2026, 06:47PM by ..."
FILE_LINK = re.compile(r"DownloadMeetingFiles\('([^']+)'\)[^>]*>([^<]*)</a>")
FILED_ON = re.compile(r"filed on ([A-Z][a-z]{2})\s+(\d{1,2}) (\d{4}), (\d{1,2}):(\d{2})\s*([AP]M)", re.I)
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


# A town read by prefix ([opengov_meetings] prefix): its completed meetings' feed is read for the last WINDOW_DAYS,
# its cancelled meetings' from then to CANCELLED_AHEAD_DAYS ahead (a meeting called off before its day).
WINDOW_DAYS = 21
CANCELLED_AHEAD_DAYS = 60
# Every RECONCILE_EVERY_DAYS, the window reaches back RECONCILE_DAYS: a meeting filed weeks after its day.
RECONCILE_EVERY_DAYS = 30
RECONCILE_DAYS = 120
# A prefix's whole history is read a quarter's months and days at a time (every year's), each a request of a
# fourth of the whole feed's size, so a city's history isn't one request of megabytes.
QUARTERS = ((1, 1, 3, 31), (4, 1, 6, 30), (7, 1, 9, 30), (10, 1, 12, 31))


def normalize(name: str) -> str:
    """A public body's name as compared: entities read, runs of spaces one ("Pawtucket Personnel  Board", as the
    portal writes it in a feed, is its page's "Pawtucket Personnel Board")."""
    return " ".join(html.unescape(name).split())


def feed_url(feed: str, body: str, window: tuple[date, date] | None = None) -> str:
    """A feed of the meetings of the bodies whose names begin with `body`, within window's months and days (of
    every year) if given."""
    start, end = (d.strftime("%m/%d/%Y") for d in window) if window else ("", "")
    return (f"{BASE}/RSSFeed/Rss?feedType={FEEDS[feed]}&entityID=0&filter1=&filter2=&Keywords=&FromDate={start}"
            f"&ToDate={end}&RefineSearch=&PublicBodies={quote(body)}")


def windows(feed: str, today: date, last: date | None = None, back: int = WINDOW_DAYS) -> list[tuple[date, date]]:
    """The completed or cancelled feed's windows for a run on `today`, from `back` days before the last run
    (`last`, or today), split at New Year: the portal's dates are months and days, so 12/28-01/10 isn't one
    window."""
    start = min(last or today, today) - timedelta(days=back)
    end = today + timedelta(days=CANCELLED_AHEAD_DAYS if feed == "cancelled" else 0)
    found = []
    while start.year < end.year:
        found.append((start, date(start.year, 12, 31)))
        start = date(start.year + 1, 1, 1)
    return found + [(start, end)]


def quarters(today: date) -> list[tuple[date, date]]:
    """The windows a whole history is read in: each quarter's months and days, of every year (QUARTERS)."""
    return [(date(today.year, a, b), date(today.year, c, d)) for a, b, c, d in QUARTERS]


def prefixes(settings: dict) -> list[str]:
    """[opengov_meetings] prefix as a list: [] for a town read body by body."""
    prefix = settings.get("prefix")
    return [prefix] if isinstance(prefix, str) else list(prefix or [])


# A name under a prefix whose rest names a body shared with other places keeps its whole name as its board
# ("Bristol Warren Regional School District School Committee", "Newport County ..."), as does one whose rest isn't
# a name.
SHARED = re.compile(r"\b(?:regional|county)\b", re.I)


def under(name: str, prefix: str) -> bool:
    """Whether a body's name begins with the prefix as a word ("Newport City Council" is under "Newport";
    "Newportville Library" isn't), compared as normalize() writes names, case aside."""
    name, prefix = normalize(name).lower(), normalize(prefix).lower()
    return name.startswith(prefix) and (len(name) == len(prefix) or not name[len(prefix)].isalnum())


def board_name(name: str, prefixes: list[str]) -> str:
    """The board a body is shown as when a town reads every body under its prefix (every_body): the portal's name
    less the town's prefix it begins with, "Bristol Town Council" -> "Town Council". A body shared with other
    places (SHARED), or whose name is the prefix alone, keeps its whole name."""
    name = normalize(name)
    for prefix in sorted(prefixes, key=len, reverse=True):
        if under(name, prefix):
            rest = name[len(normalize(prefix)):].lstrip(" -\u2013:,")
            if rest[:1].isupper() and not SHARED.search(rest):
                return rest
            return name
    return name


class Bodies:
    """A town's public bodies, by the portal's names (compared as normalize() writes them): those [opengov_meetings]
    bodies maps to a board, and with every_body = true, every other body under one of its prefixes, shown as
    board_name() gives it. `name in bodies` says whether a body is the town's; bodies[name] gives its board."""

    def __init__(self, settings: dict):
        mapped = settings.get("bodies") or {}
        self.mapped = {normalize(k): v for k, v in mapped.items()}
        self.portal = {normalize(k): k for k in mapped}
        self.every = settings.get("every_body") is True
        self.prefixes = prefixes(settings)

    def board(self, name: str) -> str | None:
        name = normalize(name or "")
        if name in self.mapped:
            return self.mapped[name]
        if self.every and name and any(under(name, p) for p in self.prefixes):
            return board_name(name, self.prefixes)
        return None

    def portal_name(self, name: str) -> str:
        """The body's name as the town's config gives it, if it maps it, else as the portal does."""
        return self.portal.get(normalize(name), normalize(name))

    def __contains__(self, name: str) -> bool:
        return self.board(name) is not None

    def __getitem__(self, name: str) -> str:
        found = self.board(name)
        if found is None:
            raise KeyError(name)
        return found


def meeting_url(meeting_id: int | str) -> str:
    return f"{BASE}/OpenMeetingsPublic/MeetingInformation?MeetingID={meeting_id}"


def file_url(path: str) -> str:
    """A filed document's address: '\\Notices\\3959\\2026\\568418.pdf' -> .../DownloadMeetingFiles?FilePath=%5CNotices..."""
    return f"{BASE}/Common/DownloadMeetingFiles?FilePath={quote(path, safe='')}"


def parse_feed(text: str) -> list[dict]:
    """A feed's meetings: id, date, start time, and location, and the body's name where the item gives it (an
    upcoming meeting's), in the feed's order. An empty feed ("No Upcoming Meetings found.") has none."""
    try:
        root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except (ET.ParseError, DefusedXmlException) as e:
        raise ValueError(f"not a feed ({e})") from None
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError(f"not a feed (<{root.tag}>)")
    found = []
    for item in root.iter("item"):
        link = re.search(r"MeetingID=(\d+)", item.findtext("link") or "")
        published = item.findtext("pubDate") or ""
        try:
            when = parsedate_to_datetime(published)
        except (TypeError, ValueError):
            continue
        if not link or when is None:
            continue
        description = html.unescape(item.findtext("description") or "")
        place = re.split(r"<br\s*/?>|Filed on:", description)[0]
        # "Pawtucket School Committee - Ad Hoc Subcommittee - 12/14/2026 06:00 PM": the name is before the last " - ".
        name = normalize((item.findtext("title") or "").rpartition(" - ")[0])
        found.append({"id": int(link.group(1)), "date": when.date().isoformat(), "start_time": when.strftime("%H:%M"),
                      "location": " ".join(place.split()).strip(" ,"), **({"name": name} if name else {})})
    return found


def _cell(page: str, label: str) -> str:
    """The value beside a label in the meeting page's table: 'Public Body Name:' -> 'South Kingstown School Committee'."""
    found = re.search(rf"{re.escape(label)}\s*</label>.*?</td>\s*<td[^>]*>(.*?)</td>", page, re.S)
    return normalize(re.sub(r"<[^>]+>", " ", found.group(1))) if found else ""


def filed_at(label: str) -> str | None:
    """'Agenda filed on Oct  8 2026, 03:43PM by ...' -> '2026-10-08T15:43'."""
    found = FILED_ON.search(label)
    if not found:
        return None
    month, day, year, hour, minute, half = found.groups()
    hour = int(hour) % 12 + (12 if half.upper() == "PM" else 0)
    try:
        return datetime(int(year), MONTHS.index(month[:3].lower()) + 1, int(day), hour, int(minute)).isoformat(timespec="minutes")
    except ValueError:
        return None


def parse_meeting(page: str) -> dict:
    """What a meeting's page says: its public body, whether it's a meeting at all (not an annual
    calendar or a public announcement), whether it was cancelled, and its agendas and minutes,
    oldest filed first, each with its path, label, and when it was filed."""
    documents = {"agendas": [], "minutes": []}
    for path, label in FILE_LINK.findall(page):
        path = path.replace("\\\\", "\\")
        # The label ends with who filed it ("... by <name>"); only what and when are kept.
        label = re.sub(r"\s+by\s+.*$", "", " ".join(html.unescape(label).split()))
        kind = "minutes" if re.search(r"\\Minutes\\", path, re.I) or re.search(r"\bminutes filed\b", label, re.I) else "agendas"
        number = re.search(r"(\d+)\.\w+$", path)
        documents[kind].append({"path": path, "label": label, "filed": filed_at(label) or "",
                                "number": number.group(1) if number else None})
    for docs in documents.values():
        docs.sort(key=lambda d: d["filed"])
    cancelled = re.search(r'id="HdnCancelMeetingFlag"[^>]*value="1"', page)
    return {
        "body": _cell(page, "Public Body Name:"),
        "annual_calendar": _cell(page, "Annual Calendar:").lower().startswith("yes"),
        "announcement": _cell(page, "Public Announcement:").lower().startswith("yes"),
        "cancelled": bool(cancelled),
        "address": _cell(page, "Address:"),
        **documents,
    }


# ---- The town's config ------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [opengov_meetings] table, checked when its config is loaded."""
    settings = config.get("opengov_meetings")
    if settings is None:
        return
    where = f"[opengov_meetings] in config/{config['slug']}.toml"
    every = settings.get("every_body", False)
    if not isinstance(every, bool):
        raise SystemExit(f"{where}: every_body must be true or false.")
    if every and "prefix" not in settings:
        raise SystemExit(f"{where}: every_body reads every public body under the town's prefix, so needs prefix.")
    needed = ("page_url", "source_name", "since") + (() if every else ("bodies",))
    missing = [key for key in needed if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the page the site links for these boards, who posts "
                         "them, the first meeting date to collect, and the public bodies to read (or every_body = "
                         "true, with prefix).")
    if not re.match(r"https?://", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be a web address, like "https://www.skschools.net/school-committee".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-01-01".')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v for v in bodies.values()):
        raise SystemExit(f'{where}: bodies must map public bodies, named exactly as the portal has them, to board '
                         'names, like "South Kingstown School Committee" = "School Committee".')
    if "prefix" in settings:
        given = settings["prefix"]
        listed = [given] if isinstance(given, str) else given
        if not (isinstance(listed, list) and listed and all(isinstance(p, str) and p.strip() for p in listed)):
            raise SystemExit(f"{where}: prefix must be how its public bodies' names begin, like \"Central Falls\", "
                             "or a list of them.")
        outside = [b for b in bodies if not any(b.startswith(p) for p in listed)]
        if outside:
            raise SystemExit(f"{where}: {', '.join(repr(b) for b in outside)} begin with no prefix, so would never "
                             "be read: add a prefix they begin with.")
    for key in ("recheck_days", "recheck_every_days", "max_documents_per_run", "max_pages_per_run",
                "max_rechecks_per_run"):
        if key in settings and not (isinstance(settings[key], int) and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    if "dockets" in settings:
        clerkbase.check(settings["dockets"], where)
