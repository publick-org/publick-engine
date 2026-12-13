"""The start time a meeting's agenda gives on its first page, read from the agenda's text (no model).

A town's listing and its agenda can give different start times: Worcester's City Council
meeting of December 15, 2026 is listed at 6:30 PM, and its agenda's first page says 6:00 P.M.
Neither is always right (a listing can be stale; an agenda can give a hearing's time), so the
listing's time is kept, and the agenda's is said beside it where the two differ.

The text read is the agenda's saved text (its summary record's: the PDF's own text, or a
transcription of a scan), which keeps no page breaks, so the first page is taken as its first
OPENING characters: the heading, where an agenda gives its meeting's date, time and place.

A first page also gives times that aren't the meeting's start: an executive session before it,
a hearing or public forum "time certain", a deadline for written comments, a clerk's
received or amended stamp, when the meeting is broadcast again, office hours, the next meeting.
So a time is taken only where it's tied to the meeting's opening, and only where the agenda is
about this meeting (its date is in the heading):

- beside the meeting's date, with nothing but a weekday, "at", "@", "from" or punctuation
  between them ("Monday, December 14, 2026 at 6:00 PM", "6:00 PM, DECEMBER 14, 2026"); on the
  next line, only where the time's line names nothing but the meeting ("7:00 PM Regular Meeting");
- given as the meeting's time ("Time: 6:00 PM", "Meeting time: 5:00 PM"), or its call to
  order ("7:00 PM Call to order");
- on a line of its own in the heading, a few lines below the date and before the agenda's items
  begin (Worcester's "6:00 P.M."), when it is the only such line.

A time is never taken where its line, or for a label or a line of its own the line above, names
something else (a session, a hearing, a deadline, a stamp, a site visit, a ceremony, another
meeting), nor where it ends a range ("7:00 - 9:00 p.m."). Where the times taken disagree, the
agenda gives no clear time, and none is said. A time is said to differ from the listing's only
where the listing's time isn't anywhere in the heading at all: an agenda that gives 6:45 PM for an
executive session and 7:00 PM for the meeting doesn't contradict a listing of 6:45. The build
(build_site.agenda_start()) also checks it against the start time the summary's model read from
the same agenda, where the summary has one.
"""

from __future__ import annotations

import functools
import re
from datetime import date

from pipeline import dates

# How much of an agenda's text is its first page's heading: enough for a letterhead, a list of members and
# the date, time and place, short of most agendas' items.
OPENING = 1500

# A clock time: "6:00 PM", "6 p.m.", "6:00P.M.", "7PM", "12:00 noon". Not "16:00" (agendas give a.m./p.m.), nor
# a figure run into one before it ("1:09" in a stamp is still read: the stamp's words rule it out).
TIME = re.compile(r"(?<![\d:])(?P<hour>\d{1,2})(?:[:.](?P<minute>\d{2}))?\s*(?:(?P<ampm>[ap])\.?\s*m\b\.?"
                  r"|(?P<noon>noon)\b)", re.I)
# What may stand between a meeting's date and its time: a weekday, "at", "@", "from", "time", and punctuation.
BETWEEN = re.compile(r"(?:[\s,.;:|@\-–—·/]|\b(?:at|from|on|time|beginning|starting)\b"
                     r"|\b(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?\b)*", re.I)
# Words that say a time is the meeting's own: "Time:" or "Meeting time:" (not "Posting Time:"), its call to order,
# "will meet at", "begins at".
LABELED = re.compile(r"(?:^\W*|\b(?:meeting|start(?:ing)?)\s+|\bdate\s*(?:&|and|/)\s*)time\s*:\s*$"
                     r"|\b(?:call(?:ed)?\s+(?:the\s+)?(?:meeting\s+)?to\s+order|convene[sd]?|(?:will\s+)?meet"
                     r"|will\s+be\s+held|(?:meeting\s+)?(?:begins?|starts?))\b[^|\n]{0,20}?(?:at|@|about)?\s*$", re.I)
# A time that ends a range ("7:00 - 9:00 p.m.", "from 7 – 7:30pm", "Hours: 8:30 a.m. –" and "5:00 p.m." on the next
# line): what comes before it, to its left.
RANGE_END = re.compile(r"(?:(?<![\d,/])\d{1,2}(?::\d{2}\s*(?:[ap]\.?\s*m\b\.?)?|\s*[ap]\.?\s*m\b\.?)"
                       r"|\bfrom\s+\d{1,2})\s*(?:-|–|—|to|until|till)\s*$", re.I)
CALL_TO_ORDER_AFTER = re.compile(r"^\W{0,6}call(?:ed)?\s+(?:the\s+)?(?:meeting\s+)?to\s+order\b", re.I)
# What may follow a time on its line when the meeting's date is on another: nothing, or words naming the meeting
# itself ("7:00 PM Regular Meeting", "7:00 PM Call to order").
MEETING_AFTER = re.compile(r"\W*(?:(?:regular|special|public|business|open|board|council)\s+)*"
                           r"(?:meeting|session)?\W*|" + CALL_TO_ORDER_AFTER.pattern[1:] + r".*", re.I)
# Words beside a time that say it's the time of something else: a session or hearing apart from the meeting's
# opening, a deadline, a stamp (received, posted, amended, printed), a broadcast, another meeting, hours of
# business, or an event before the meeting (a site visit, a ceremony). A regular or open session is the meeting.
ELSEWHERE = re.compile(
    r"\b(?:executive|non-?public|closed|(?<!regular\s)(?<!open\s)(?<!public\s)session|hearings?|forum|workshop"
    r"|time\s+certain|recess|by|before|prior|until|no\s+later|later\s+than|deadline|due|received|posted|posting"
    r"|published|filed|stamp|amended|revised|rev|updated|printed|prepared|generated|created|modified|as\s+of"
    r"|clerk|next|future|upcoming|following|rebroadcast|broadcast|repeat\w*|air(?:s|ed)?|channel"
    r"|adjourn\w*|end|halt|hours|open(?!\s+(?:session|meeting))|close[sd]?|extend\w*|comments?|request\w*|email"
    r"|submit\w*|in\s+advance|reception|tour|site\s+(?:walk|visit)|inspection|field\s+trip|ceremony|swearing"
    r"|inauguration|lighting|dinner|training)\b", re.I)
# A heading's agenda items have begun: a numbered line ("1. Call to order", "IV. Minutes") or the call to order.
ITEMS = re.compile(r"^\s*(?:\d{1,2}|[IVX]{1,4}|[A-H])[.)]\s|^\W*call(?:ed)?\s+(?:the\s+)?(?:meeting\s+)?to\s+order",
                   re.I | re.M)
# How far below the meeting's date a time alone on a line may be, in lines (Worcester's is ten lines down, below
# the members' names).
ALONE_LINES = 15
# How much of a time's line, either side of it, is read for the words above.
NEAR = 80


def clock(found: re.Match) -> str | None:
    """A TIME match as "HH:MM", or None where it isn't a time of day."""
    if found["noon"]:
        return "12:00" if int(found["hour"]) == 12 and int(found["minute"] or 0) == 0 else None
    hour, minute = int(found["hour"]), int(found["minute"] or 0)
    if not (1 <= hour <= 12 and minute < 60):
        return None
    return f"{hour % 12 + (12 if found['ampm'].lower() == 'p' else 0):02d}:{minute:02d}"


def line_at(text: str, start: int, end: int) -> tuple[str, str, str]:
    """The text before a span on its line, the span, and the text after it on its line."""
    begin = text.rfind("\n", 0, start) + 1
    stop = text.find("\n", end)
    stop = len(text) if stop < 0 else stop
    return text[begin:start], text[start:end], text[end:stop]


def heading(text: str | None) -> str:
    """The agenda's first page's heading, as read here: its first OPENING characters, with Markdown's marks and
    a laid-out letterhead's " · " as line breaks."""
    head = (text or "")[:OPENING]
    return re.sub(r"\s+·\s+|\s*\|\s*", "\n", re.sub(r"[*#_]+", " ", head))


def times(text: str | None) -> list[str]:
    """Every clock time in the agenda's heading, as "HH:MM", in order."""
    return [t for t in (clock(f) for f in TIME.finditer(heading(text))) if t]


def line_before(text: str, start: int) -> str:
    """The last line before the one at start that has words on it."""
    lines = [line for line in text[:text.rfind("\n", 0, start) + 1].split("\n") if re.search(r"\w", line)]
    return lines[-1] if lines else ""


def stamped(head: str, found: dates.Found) -> bool:
    """Whether a date's line, or the line above it, says it's when something else happened: "Posted" over
    "12/15/2026", then "3:15 PM" below."""
    before, _, after = line_at(head, found.start, found.end)
    return bool(ELSEWHERE.search(before + " " + after) or ELSEWHERE.search(line_before(head, found.start)))


def start_time(text: str | None, day: str) -> str | None:
    """The time the agenda's heading gives for the meeting on day (YYYY-MM-DD) to start, as "HH:MM", or None
    where it gives none clearly: no time tied to the meeting's opening, two that disagree, or a heading
    that isn't this meeting's (its date isn't there)."""
    return _start_time(heading(text), day)


@functools.lru_cache(maxsize=4096)
def _start_time(head: str, day: str) -> str | None:
    """start_time() of a heading. Kept, as a build reads the same agendas once for each of a town's languages."""
    meeting = date.fromisoformat(day)
    ours = [d for d in dates.find_dates(head, near=meeting) if d.day == meeting]
    if not ours:
        return None
    # The meeting's date a time alone on a line below it is read with: the first not given as a stamp's.
    anchor = next((d for d in ours if not stamped(head, d)), None)
    taken, alone = set(), set()
    for found in TIME.finditer(head):
        when = clock(found)
        if not when or RANGE_END.search(head[max(0, found.start() - 40):found.start()]):
            continue
        before, _, after = line_at(head, found.start(), found.end())
        before, after = before[-NEAR:], after[:NEAR]
        if ELSEWHERE.search(before + " " + after) and not CALL_TO_ORDER_AFTER.match(after):
            continue
        # Where the date is on another line, the time's line says nothing else, or names the meeting.
        beside_date = any((d.end <= found.start() and BETWEEN.fullmatch(head[d.end:found.start()])
                           and ("\n" not in head[d.end:found.start()]
                                or (MEETING_AFTER.fullmatch(after) and not stamped(head, d))))
                          or (found.end() <= d.start and BETWEEN.fullmatch(head[found.end():d.start])
                              and ("\n" not in head[found.end():d.start] or not before.strip()))
                          for d in ours)
        # The meeting called to order at the time, whatever the line above says ("6:45 PM Non-Public Session").
        if beside_date or CALL_TO_ORDER_AFTER.match(after):
            taken.add(when)
        elif ELSEWHERE.search(line_before(head, found.start())):
            # A label on the line above ("EXECUTIVE SESSION", "Site Visit", "Received").
            continue
        elif LABELED.search(before):
            taken.add(when)
        elif (anchor and not before.strip() and not after.strip(" .") and anchor.end <= found.start()
              and head.count("\n", anchor.end, found.start()) <= ALONE_LINES
              and not ITEMS.search(head, anchor.end, found.start())):
            alone.add(when)
    if taken:
        return taken.pop() if len(taken) == 1 else None
    return alone.pop() if len(alone) == 1 else None


def differs(text: str | None, day: str, listed: str | None) -> str | None:
    """The agenda's start time (start_time()) where it differs from the listing's (listed, "HH:MM"), and the
    listing's time isn't anywhere in the agenda's heading; None otherwise, or where the listing gives none."""
    if not listed:
        return None
    found = start_time(text, day)
    if not found or found == listed or listed in times(text):
        return None
    return found
