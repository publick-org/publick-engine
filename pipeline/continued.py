"""An agenda item continued from an earlier meeting, linked to that meeting's page: "Cont. from 10/13/2026" on a
City Council agenda links 10/13/2026 to the council's meeting of October 13, 2026.

The date is linked only where the same board (the board as the city writes its name, m["body_en"]) has exactly one
meeting page on that day, before the meeting the item is on. A date with none, or with two of the board's meetings
that day, stays plain text: Publick doesn't guess which meeting an item came from. "Tabled from" isn't read: a town
writes it for the meeting that sent an item to a committee, which is another board's.

The words are read as the agenda summary gives them, in English ("continued from 9/8/2026", "cont. from October
7", "continued from the September 22, 2026 meeting") or in a Spanish translation ("continuada desde el 8 de
septiembre de 2026"). A date without its year is in the year of the meeting, or the one before when that would put
it after the meeting, and no more than half a year back.
"""

from __future__ import annotations

import re
from datetime import date

from markupsafe import Markup, escape

from pipeline import dates

_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
          r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_ES_MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
              "noviembre", "diciembre")
# "continued from", "cont. from", "cont from", then the date, written 9/8/2026, 9/8/26, 9/8, or September 8, 2026.
ENGLISH = re.compile(
    r"(?i)\b(?:continued|cont\.?)\s+from\s+(?:the\s+)?(?:meeting\s+(?:of|on)\s+)?"
    r"(?P<date>(?P<m>\d{1,2})/(?P<d>\d{1,2})(?:/(?P<y>\d{4}|\d{2}))?(?![/\d])"
    r"|(?P<month>" + _MONTH + r")\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<year>\d{4}))?)")
# "continuada desde el 8 de septiembre de 2026", "continuado del 13 de octubre", "continuación del tema del 1.º de
# octubre de 2026".
SPANISH = re.compile(
    r"(?i)\b(?:continuad[oa]s?\s+(?:desde\s+(?:el|la\s+reuni[oó]n\s+del)|de\s+la\s+reuni[oó]n\s+del|del)"
    r"|continuaci[oó]n\s+del(?:\s+tema\s+del)?)\s+"
    r"(?P<date>(?P<day>\d{1,2})(?:\.?º|ro)?\s+de\s+(?P<month>" + "|".join(_ES_MONTHS) + r")(?:\s+de\s+(?P<year>\d{4}))?)\b")

# How far back a date written without its year can be.
NO_YEAR_DAYS = 183


def pages(meetings: list[dict]) -> dict[tuple[str, str], str | None]:
    """Each board's meeting page on each day: (the board's name as the city writes it, the day) -> the page's address,
    or None where the board has more than one meeting that day."""
    out: dict[tuple[str, str], str | None] = {}
    for m in meetings:
        key = (m.get("body_en") or m["body"], m["date"])
        out[key] = None if key in out else m["url"]
    return out


def _day(match: re.Match, spanish: bool, before: str) -> str | None:
    """The day a match names, as an ISO date, or None if it isn't a date or isn't before the meeting (before)."""
    g = match.groupdict()
    if g.get("m"):
        month, day, year = int(g["m"]), int(g["d"]), g.get("y")
    else:
        word = g["month"].lower().rstrip(".")
        month = _ES_MONTHS.index(word) + 1 if spanish else dates.month_number(word)
        day, year = int(g["day"]), g.get("year")
    meeting = date.fromisoformat(before)
    if year and len(year) == 4:
        candidates = [int(year)]
    elif year:
        # "9/8/99": the century that puts it before the meeting.
        candidates = [meeting.year // 100 * 100 + int(year), (meeting.year // 100 - 1) * 100 + int(year)]
    else:
        candidates = [meeting.year, meeting.year - 1]
    for y in candidates:
        try:
            d = date(y, month, day)
        except (TypeError, ValueError):
            continue
        if d == meeting:
            return None
        if d < meeting:
            # A date without its year is at most half a year back: "continued from 11/10" on an October agenda is
            # a slip for "continued to", not last November.
            return d.isoformat() if year or (meeting - d).days <= NO_YEAR_DAYS else None
    return None


def link_dates(text, meeting: dict, index: dict[tuple[str, str], str | None]) -> Markup:
    """An agenda item's text, as HTML, with the date of each "continued from" linked to the board's meeting that day.
    index is pages() of the town's meetings."""
    if isinstance(text, Markup):
        # Already HTML: left as it is.
        return text
    plain = str(text)
    body = meeting.get("body_en") or meeting["body"]
    spans = []
    for pattern, spanish in ((ENGLISH, False), (SPANISH, True)):
        for match in pattern.finditer(plain):
            day = _day(match, spanish, meeting["date"])
            url = index.get((body, day)) if day else None
            if url and url != meeting.get("url"):
                spans.append((match.start("date"), match.end("date"), url))
    if not spans:
        return escape(plain)
    out, at = [], 0
    for start, end, url in sorted(spans):
        if start < at:
            continue
        out.append(str(escape(plain[at:start])))
        out.append(f'<a href="{escape(url)}">{escape(plain[start:end])}</a>')
        at = end
    out.append(str(escape(plain[at:])))
    return Markup("".join(out))


def linker(meetings: list[dict]):
    """link_dates() for the town's meetings, for the templates: continued_from(item, meeting)."""
    index = pages(meetings)
    return lambda text, meeting: link_dates(text, meeting, index)
