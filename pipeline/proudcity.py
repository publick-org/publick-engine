"""A city's meetings, agendas and minutes from its ProudCity website.

ProudCity is a WordPress platform for city websites (its plugins are named wp-proud-*). Its Meetings
feature gives each meeting a post of the type "meeting", listed by the site's REST API at
/wp-json/wp/v2/meetings (pipeline/wordpress.py) and shown at /meetings/<slug>/. Holyoke, Massachusetts
posts every board's meetings there: about 550 a year, from the City Council and its committees to the
School Committee, the Planning Board and the License Board.

The API lists each post's id, address, title and when it was last changed (`modified`), but not its
body. Each meeting's page has the rest:
- a header with the meeting's date ("Sep 15 2026"), time ("6:30 pm"), place ("City Hall Holyoke") and
  address ("536 Dwight St, Holyoke 01040"). The date is read from here, not from the title: a title can
  carry the wrong year ("Parent and Community Engagement Committee, October 5, 2025", held 2026-10-05).
  A post whose date and time weren't filled in shows the moment its page was made in their place, in
  UTC (shows_clock): "Board of Health Monthly Meeting 10-22-26" read "Nov 28 2026", "2:43 pm" at 14:43
  UTC on November 28. Its REST post has no date field (nor has a dated one), and the site serves its pages
  uncached (Cache-Control: max-age=0). Its date is then its title's (title_day), if it has one, and it has
  no start time;
- tabs, each shown only when it has something:
  - Agenda: the agenda typed in as text, and an attached file (a PDF, or a Word file) beside it;
  - Agenda Packet: links to the packet's files, or to a Google Drive folder of them;
  - Minutes: the minutes as an attached file;
  - Video: the meeting's recording, a YouTube video.
An attached file is a document box with a Download button (an <a> with a `download` attribute) to a
file in ProudCity's storage (storage.googleapis.com/proudcity/<site>/...).

A meeting's board comes from its title: [proudcity_meetings.bodies] maps names, or words in them, to the
site's boards (the longest found wins), else `body`; a title with neither is reported, not guessed at,
and its page isn't read. exclude_pattern leaves out posts that aren't a board's meeting by their title
(Holyoke's School Committee's school walkthroughs and site councils). "Cancelled" in a title cancels the
meeting (pipeline/meeting_names.py), and "Special" makes it a special meeting.

The agenda is the attached file, else the agenda's text, saved as a PDF of its paragraphs
(pipeline/htmlfile.py). A post can be made months ahead with only the meeting's notice in its Agenda tab
("AGENDA PENDING"), and the agenda filled in days before the meeting. The minutes are the Minutes tab's file. A board can link its minutes only from a
later meeting's packet instead (Holyoke's School Committee: "9.14.26 School Committee Meeting Minutes",
a Google Doc, in the packet of 2026-10-13). A link in the Agenda or Agenda Packet tab whose line says
"minutes" and whose label has a date (pipeline/agenda_minutes.py) is the minutes of the meeting that day
of the board its label names (bodies), or else of the linking meeting's board. Packet files are kept as
links, never downloaded.

This module has the parts that need no network or storage; the run is
pipeline/fetch_proudcity_meetings.py.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import unquote, urljoin, urlsplit

from pipeline import agenda_minutes, dates, htmlfile, wordpress
from pipeline.finalsite import recording
from pipeline.linkpage import links_in, time_of
from pipeline.meeting_names import find_board, parse_name

SOURCE = "proudcity"
# How far a page's header may be from when the page was served (or, for a recorded meeting, after the run
# that read it started: a run reads its pages over minutes) and still be taken for the page's clock. Kept
# close: a real meeting whose start time, read as UTC, is the time its page is read would be taken for it.
CLOCK_BEHIND = timedelta(minutes=2)
CLOCK_AHEAD = timedelta(minutes=1)
RUN_LENGTH = timedelta(hours=2)
# The REST route that lists a ProudCity site's meetings, and the fields read from it.
ROUTE = "wp/v2/meetings"
LISTING_FIELDS = ("id", "link", "title", "date", "modified")
# What on a site's homepage says it's ProudCity: its core plugin's files.
MARK = "wp-proud-core"
# The same, for the daily alert's causes (pipeline/platforms.py).
SITE_MARK = MARK

H1 = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.S)
DATE_BOX = re.compile(r'class="date-box"[^>]*>(.*?)</div>', re.S)
START_TIME = re.compile(r'class="start-time"[^>]*>(.*?)</span>', re.S)
LOCATION = re.compile(r'class="location"[^>]*>(.*?)</span>', re.S)
# The address, the line under the time and place.
ADDRESS = re.compile(r'class="location"[^>]*>[^<]*</span>\s*</h3>\s*<h6\b[^>]*>(.*?)</h6>', re.S)
TAB = re.compile(r'<div\s+id="tab-([\w-]+)"\s+class="tab-pane\b[^>]*>')
# Where an Agenda tab's text ends: the attached file's box beside it.
FILE_BOX = re.compile(r'<div\s+class="col-md-3\b')
DOWNLOAD = re.compile(r'<a\b(?=[^>]*\bdownload\b)[^>]*\bhref="([^"]+)"', re.S)
LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.S)
FRAME = re.compile(r'<iframe\b[^>]*\bsrc="([^"]+)"', re.S)


def text(fragment: str) -> str:
    return wordpress.rendered(fragment)


# ---- The listing --------------------------------------------------------------------------

def listing_params(modified_after: str) -> dict:
    """The listing's query: every meeting post changed after a time, the most recently changed first."""
    return {"orderby": "modified", "order": "desc", "modified_after": modified_after}


def parse_listing(items: list[dict]) -> list[dict]:
    """The listing's posts: their id, address, title as plain text, the day it was published, when last
    changed, and the date in the title, if it has one (which may be the wrong year)."""
    found = []
    for item in items:
        title = wordpress.rendered(item.get("title"))
        day = dates.find_date(title)
        found.append({"id": str(item["id"]), "link": item["link"], "title": title,
                      "posted": str(item.get("date") or "")[:10], "modified": item["modified"],
                      "title_date": day.isoformat() if day else None})
    return found


def before(post: dict, since: str) -> bool:
    """Whether a listed post's meeting is before `since` by its title, without reading its page: its title's
    date is, and the title's year isn't behind the year it was published, as a mistyped year is
    ("October 5, 2025", posted in September 2026 for a meeting in October 2026)."""
    day = post["title_date"]
    return bool(day) and day < since and not (post.get("posted") and day[:4] < post["posted"][:4])


def name_of(title: str) -> str:
    """A title without its date or status, as a board's posts share it: "CANCELLED Holyoke Local Cultural
    Council Meeting November 10, 2026" -> "Holyoke Local Cultural Council Meeting"."""
    return parse_name(dates.without_dates(title))["title"].strip(" ,-–:")


# ---- A meeting's page ---------------------------------------------------------------------

def tabs(page: str) -> dict[str, str]:
    """Each tab's HTML, by its name ("agenda", "agenda-packet", "minutes", "video")."""
    found = list(TAB.finditer(page))
    end = page.find("</main>")
    return {m.group(1): page[m.end():found[i + 1].start() if i + 1 < len(found) else (end if end > 0 else len(page))]
            for i, m in enumerate(found)}


def attached(fragment: str, page_url: str) -> dict | None:
    """A tab's attached file: its address, and its file name."""
    found = DOWNLOAD.search(fragment)
    if not found:
        return None
    url = urljoin(page_url, html.unescape(found.group(1)).strip())
    return {"url": url, "file": unquote(urlsplit(url).path.rsplit("/", 1)[-1])}


def links(fragment: str, page_url: str) -> list[dict]:
    """A tab's links, each with its label: not a file's Download button, a mail address, or a phone number."""
    return [link for link in links_in(fragment, page_url) if link["text"] != "Download"]


def video(fragment: str) -> dict | None:
    """The Video tab's YouTube video: its id, and where in it the meeting starts."""
    for url in FRAME.findall(fragment) + [u for u, _ in LINK.findall(fragment)]:
        url = html.unescape(url).strip()
        found = recording("https:" + url if url.startswith("//") else url)
        if found:
            return found
    return None


def parse_meeting(page: str, page_url: str) -> dict:
    """What a meeting's page says: its title, date, start time, place, agenda (its attached file, and
    its text), minutes (the attached file), packet links, recording, and the minutes of other meetings
    it links (linked_minutes, each with its date, address and label)."""
    title, box = H1.search(page), DATE_BOX.search(page)
    start, place, address = START_TIME.search(page), LOCATION.search(page), ADDRESS.search(page)
    day = dates.find_date(text(box.group(1))) if box else None
    location = ", ".join(part for part in (text(place.group(1)) if place else "",
                                            text(address.group(1)).strip(" ,") if address else "") if part)
    parts = tabs(page)
    agenda = parts.get("agenda", "")
    box_at = FILE_BOX.search(agenda)
    linked = [m for name in ("agenda", "agenda-packet") for m in agenda_minutes.minutes_links(parts.get(name, ""))]
    return {
        "title": text(title.group(1)) if title else "",
        "date": day.isoformat() if day else None,
        "start_time": time_of(text(start.group(1))) if start else None,
        "location": location,
        "agenda_file": attached(agenda, page_url),
        "agenda_text": htmlfile.paragraphs(agenda[:box_at.start()] if box_at else agenda),
        "minutes_file": attached(parts.get("minutes", ""), page_url),
        "links": links(parts.get("agenda-packet", ""), page_url),
        "video": video(parts.get("video", "")),
        "linked_minutes": list({m["url"]: m for m in linked}.values()),
    }


def shows_clock(day: str | None, start: str | None, at: datetime, behind: timedelta = CLOCK_BEHIND,
                ahead: timedelta = CLOCK_AHEAD) -> bool:
    """Whether a header's date and start time (as parse_meeting reads them), read in UTC, are the moment `at`,
    from `behind` before it to `ahead` after: the time the page was made, shown for a meeting post whose date
    and time weren't filled in (WordPress runs PHP in UTC), not the meeting's."""
    if not (day and start):
        return False
    shown = datetime.fromisoformat(f"{day}T{start}").replace(tzinfo=timezone.utc)
    return at - behind <= shown <= at + ahead


# How near the day its post was published a title's date, in that year, must be to be taken for a mistyped year.
MISTYPED_YEAR_DAYS = 90


def title_day(title: str | None, posted: str | None) -> str | None:
    """The date in a title; where its year is behind the year its post was published (`posted`), and the same day
    in that year is within MISTYPED_YEAR_DAYS of it, as a mistyped year is, that day: "October 5, 2025" posted
    2026-09-30 is 2026-10-05, "December 15, 2025" posted 2026-01-02 and "June 3, 2025" posted 2026-01-15 stay."""
    day = dates.find_date(title)
    if day and posted and day.year < int(posted[:4]):
        on = date.fromisoformat(posted[:10])
        try:
            moved = day.replace(year=on.year)
        except ValueError:   # February 29
            moved = None
        if moved and abs((moved - on).days) <= MISTYPED_YEAR_DAYS:
            day = moved
    return day.isoformat() if day else None


def recorded_from_clock(meeting: dict) -> bool:
    """Whether a recorded meeting's date and start time look like the time its page was read (shows_clock), as
    recorded before the reader knew the page's clock: up to RUN_LENGTH after the run that last read it began
    (checked_at), and not the date its title gives. Reading its page again tells."""
    checked = meeting.get("checked_at")
    return (bool(checked) and shows_clock(meeting.get("date"), meeting.get("start_time"),
                                          datetime.fromisoformat(checked), behind=timedelta(minutes=1),
                                          ahead=RUN_LENGTH)
            and title_day(meeting.get("posted_title"), None) != meeting["date"])


def page_url(settings: dict) -> str:
    """The site's list of every meeting post, linked as where the city posts its meetings."""
    return f"{settings['site_url'].rstrip('/')}/meetings/"


# ---- Boards -------------------------------------------------------------------------------

def board_for(title: str, settings: dict) -> str | None:
    """The board a title names ([proudcity_meetings.bodies], the longest found), else `body`."""
    return find_board(dates.without_dates(title), [], settings.get("bodies", {})) or settings.get("body")


def meeting_info(title: str, settings: dict) -> dict | None:
    """A title's board, status and whether it's a special meeting; None for a title exclude_pattern leaves
    out, or one with no board."""
    if excluded(title, settings):
        return None
    body = board_for(title, settings)
    if not body:
        return None
    found = parse_name(dates.without_dates(title), [body], {})
    return {"body": body, "status": found["status"], "special": found["special"]}


def excluded(title: str, settings: dict) -> bool:
    """Whether exclude_pattern leaves a title out."""
    exclude = settings.get("exclude_pattern")
    return bool(exclude and re.search(exclude, title, re.I))


def linked_board(label: str, settings: dict) -> str | None:
    """The board a linked minutes' label names ("6.25.26 Policy and Governance Meeting Minutes"), by
    [proudcity_meetings.bodies]; None if it names none."""
    return find_board(dates.without_dates(label, short_dashed_years=False), [], settings.get("bodies", {}))


# ---- The town's config --------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [proudcity_meetings] table, checked when its config is loaded."""
    settings = config.get("proudcity_meetings")
    if settings is None:
        return
    where = f"[proudcity_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("site_url", "source_name", "since") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the website's address, who posts it, and the first "
                         "meeting date to collect.")
    wordpress.check_site_url(settings["site_url"], where)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-07-01".')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v for v in bodies.values()):
        raise SystemExit(f'{where}: bodies must map meeting titles, or words in them, to board names, like '
                         '"Finance Committee" = "City Council Finance Committee".')
    if not bodies and not settings.get("body"):
        raise SystemExit(f"{where} needs bodies, body, or both: the board each meeting is of.")
    if "exclude_pattern" in settings:
        try:
            re.compile(settings["exclude_pattern"])
        except (re.error, TypeError) as e:
            raise SystemExit(f"{where}: exclude_pattern isn't a regular expression ({e}).") from None
    for key in ("max_documents_per_run", "max_pages_per_run"):
        if key in settings and not (isinstance(settings[key], int) and not isinstance(settings[key], bool)
                                    and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    if not isinstance(settings.get("minutes", True), bool):
        raise SystemExit(f"{where}: minutes must be true or false.")
