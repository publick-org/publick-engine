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
received stamp, when the meeting is broadcast again, the next meeting. So a time is taken only
where it's tied to the meeting's opening, and only where the agenda is about this meeting (its
date is in the heading):

- beside the meeting's date, with nothing but a weekday, "at", "@", "from" or punctuation
  between them ("Monday, December 14, 2026 at 6:00 PM", "6:00 PM, DECEMBER 14, 2026");
- given as the meeting's time ("Time: 6:00 PM", "Meeting time: 5:00 PM"), or its call to
  order ("7:00 PM Call to order", "Call meeting to order on or about 5:30 pm");
- on a line of its own in the heading, after the date (Worcester's "6:00 P.M."), when it is the
  only such line.

A time that ends a range ("7:00 - 9:00 p.m.") isn't a start. A time on a line that names something else (a session, a hearing, a forum, a deadline, a stamp,
another meeting) is never taken. Where the times taken disagree, the agenda gives no clear time,
and none is said. A time is said to differ from the listing's only where the listing's time isn't
anywhere in the heading at all: an agenda that gives 6:45 PM for an executive session and 7:00 PM
for the meeting doesn't contradict a listing of 6:45.
"""

from __future__ import annotations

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
# Words that say a time is the meeting's own.
LABELED = re.compile(r"(?:\b(?:meeting\s+)?time|date\s*(?:&|and|/)\s*time)\s*:\s*$"
                     r"|\b(?:call(?:ed)?\s+(?:the\s+)?(?:meeting\s+)?to\s+order|convene[sd]?|(?:will\s+)?meet"
                     r"|will\s+be\s+held|(?:meeting\s+)?(?:begins?|starts?))\b[^|\n]{0,20}?(?:at|@|about)?\s*$", re.I)
# A time that ends a range ("7:00 - 9:00 p.m.", "from 7 – 7:30pm", "Hours: 8:30 a.m. –" and "5:00 p.m." on the next
# line): what comes before it, to its left.
RANGE_END = re.compile(r"(?:(?<![\d,/])\d{1,2}(?::\d{2}\s*(?:[ap]\.?\s*m\b\.?)?|\s*[ap]\.?\s*m\b\.?)"
                       r"|\bfrom\s+\d{1,2})\s*(?:-|–|—|to|until|till)\s*$", re.I)
CALL_TO_ORDER_AFTER = re.compile(r"^\W{0,6}call(?:ed)?\s+(?:the\s+)?(?:meeting\s+)?to\s+order\b", re.I)
# Words on a time's line that say it's the time of something else: a session or hearing apart from the
# meeting's opening, a deadline, a stamp, a broadcast, another meeting, or hours of business.
ELSEWHERE = re.compile(
    r"\b(?:executive|non-?public|closed|session|hearings?|forum|workshop|time\s+certain|recess"
    r"|by|before|prior|until|no\s+later|later\s+than|deadline|due|received|posted|published|filed|stamp"
    r"|clerk|next|future|upcoming|following|rebroadcast|broadcast|repeat\w*|air(?:s|ed)?|channel"
    r"|adjourn\w*|end|halt|hours|open|close[sd]?|extend\w*|comments?|request\w*|email|submit\w*"
    r"|in\s+advance|reception|tour|site\s+walk|dinner|training)\b", re.I)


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


def start_time(text: str | None, day: str) -> str | None:
    """The time the agenda's heading gives for the meeting on day (YYYY-MM-DD) to start, as "HH:MM", or None
    where it gives none clearly: no time tied to the meeting's opening, two that disagree, or a heading
    that isn't this meeting's (its date isn't there)."""
    head = heading(text)
    meeting = date.fromisoformat(day)
    ours = [d for d in dates.find_dates(head, near=meeting) if d.day == meeting]
    if not ours:
        return None
    taken, alone = set(), set()
    for found in TIME.finditer(head):
        when = clock(found)
        if not when:
            continue
        before, _, after = line_at(head, found.start(), found.end())
        if RANGE_END.search(head[max(0, found.start() - 40):found.start()]):
            continue
        if ELSEWHERE.search(before + " " + after) and not CALL_TO_ORDER_AFTER.match(after):
            continue
        beside_date = any((d.end <= found.start() and BETWEEN.fullmatch(head[d.end:found.start()]))
                          or (found.end() <= d.start and BETWEEN.fullmatch(head[found.end():d.start])) for d in ours)
        if beside_date or LABELED.search(before) or CALL_TO_ORDER_AFTER.match(after):
            taken.add(when)
        elif not before.strip() and not after.strip(" .") and ours[0].end <= found.start():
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
