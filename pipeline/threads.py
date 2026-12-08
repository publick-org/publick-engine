"""One item across a town's meetings: a decision taken up at another meeting too, by an identifier the documents
share. Each decision shown on a meeting page gets the other meetings that took up the same item ("↳ Also at Budget
& Finance Committee, Nov 19", site/templates/also_at.html), and each item number at two meetings or more gets a
page listing every meeting where it appears, oldest first, with what each did (/meetings/items/<number>/).

The rule, in a line: the same item number, or the same address at the same board within 180 days.

An item is matched only on an identifier the documents share, never on words alone: "Magnolia Avenue" and
"Magnolia Reserve" are different matters.
- Its number, of a shape the town gives its items (Gloucester's "PH2026-015", Nashua's "R-26-028", Manchester's
  "ZBA2026-059", Lawrence's "165/26"). The shapes are learned from the town's own agendas and minutes (shapes()):
  a prefix, a year and a sequence number, or a sequence number and a year, with one prefix (however it's separated
  and its year written) at MIN_MEETINGS meetings or more with MIN_NUMBERS numbers or more. [meetings] item_number, a regular expression, adds a shape the
  documents don't show often enough. A number links meetings of any board: the town gives it to one item.
- Its street address (pipeline/streets.py), with the house number: "27 Addison St." and "27 Addison Street" are one.
  Two items at one address can be different matters (a permit, and years later a sign), and a board other than the
  one that took up an item can take up something else there, so an address links only the same board's meetings,
  within ADDRESS_DAYS days. An address a board meets at, from the listings and the agendas' headers (places()), isn't
  read: an item that names City Hall is about where the meeting is.
Where both have the other identifier too and it differs (the same number at two addresses, a typo in the minutes;
two numbers at one address, two applications), they aren't linked.

What it can't tell apart: two matters at one address before the same board within the 180 days, without numbers
(a conservation commission's certificate for one project and, months later, a new filing there; two events' one-day
licenses at one park).
"""

from __future__ import annotations

import re
from collections import defaultdict
from bisect import bisect_left, bisect_right
from datetime import date, timedelta

from pipeline import streets

# A number with a prefix, a year and a sequence: "PH2026-015", "R-26-028", "ZBA 2026-059", "SP2026-11", and a prefix
# of parts, kept whole: "PZ-FINAL-2026-7".
PREFIXED = re.compile(r"(?<![A-Za-z0-9-])(?P<prefix>[A-Z]{1,6}(?:-[A-Z]{1,6})*)[- ]?(?P<year>(?:19|20)\d{2}|\d{2})-(?P<seq>\d{1,4})\b")
# A sequence and a year: "165/26". A sequence of 31 or less could be a month and a day, and isn't read.
SLASHED = re.compile(r"(?<![/\d])(?P<seq>\d{1,4})/(?P<year>\d{2})(?![/\d])")
FEWEST_SEQ = 32
# A shape is the town's when written at this many meetings, with this many numbers.
MIN_MEETINGS = 3
MIN_NUMBERS = 5
# An address links one board's meetings within this many days.
ADDRESS_DAYS = 180
# The most decisions on one meeting page given a line, so the page stays about its own meeting.
MOST_LINES = 3


def _near_year(year: str, meeting_year: int) -> bool:
    return abs(int(year) % 100 - meeting_year % 100) <= 1


def candidates(text: str, meeting_year: int) -> list[tuple[str, str, str]]:
    """(shape, number, as written) for each item number a text could have, its year within a year of the meeting's.
    The number is written one way ("PH26-15"), so "PH2026-015" and "PH 2026-15" are one, and so is its shape: its
    prefix, whatever separator and year it's written with ("PH-Y-N")."""
    out = []
    for m in PREFIXED.finditer(text or ""):
        if not _near_year(m["year"], meeting_year):
            continue
        shape = f"{m['prefix']}-Y-N"
        out.append((shape, f"{m['prefix']}{int(m['year']) % 100:02d}-{int(m['seq'])}", m.group(0)))
    for m in SLASHED.finditer(text or ""):
        if _near_year(m["year"], meeting_year) and int(m["seq"]) >= FEWEST_SEQ:
            out.append(("N/Y", f"{int(m['seq'])}/{m['year']}", m.group(0)))
    return out


def _board(m: dict) -> str:
    return m.get("body_en") or m["body"]


def _held(m: dict) -> bool:
    return m.get("status") not in ("cancelled", "postponed", "moved")


def _lines(m: dict) -> list[tuple[str, int, str]]:
    """A meeting's decisions and agenda items, in English: ("decision", i, text) for its minutes' decisions,
    ("item", i, text) for its agenda's items, i each one's place in its list."""
    minutes = m.get("minutes_en") or {}
    # A document filed as minutes that isn't (an agenda) has no decisions.
    decided = minutes.get("decisions") or [] if minutes.get("is_minutes") is not False else []
    out = [("decision", i, str(t)) for i, t in enumerate(decided)]
    out += [("item", i, str(t)) for i, t in enumerate((m.get("preview_en") or {}).get("items") or [])]
    return out


def _texts(m: dict) -> list[str]:
    """A meeting's documents' text and summaries' lines, in English, that shapes() learns from."""
    out = [t for _kind, _i, t in _lines(m)]
    for record in (m.get("preview_en"), m.get("minutes_en")):
        out.append((record or {}).get("transcript") or (record or {}).get("plain_text") or "")
    return out


def shapes(meetings: list[dict]) -> set[str]:
    """The shapes of item numbers the town's own documents use: each written at MIN_MEETINGS meetings or more, with
    MIN_NUMBERS numbers or more."""
    seen, numbers = defaultdict(set), defaultdict(set)
    for m in meetings:
        year = int(m["date"][:4])
        for text in _texts(m):
            for shape, number, _written in candidates(text, year):
                seen[shape].add(m["date"] + m.get("slug", ""))
                numbers[shape].add(number)
    return {s for s in seen if len(seen[s]) >= MIN_MEETINGS and len(numbers[s]) >= MIN_NUMBERS}


def numbers_in(text: str, year: int, known: set[str], pattern: re.Pattern | None = None) -> dict[str, str]:
    """The item numbers in a text, of the town's shapes (known), and of its own pattern ([meetings] item_number):
    each number, written one way, and as the text writes it."""
    found = {number: written for shape, number, written in candidates(text, year) if shape in known}
    if pattern:
        for m in pattern.finditer(text or ""):
            # Written one way as a shape's would be, where it has one's form; else as it's written, without spaces.
            own = [(number, written) for _shape, number, written in candidates(m.group(0), year)]
            for number, written in own or [(re.sub(r"\s+", "", m.group(0)).upper(), m.group(0))]:
                found.setdefault(number, written)
    return found


def addresses_at(text: str, town: str) -> set[str]:
    """The street addresses in a text, each with its house number and its street written one way ("27 ADDISON ST")."""
    out = set()
    for address in streets.addresses_in(text):
        house = re.match(r"\d+[A-Za-z]?", address).group(0).upper()
        if house == "0":
            # A vacant lot's: every lot on the street without a number is "0".
            continue
        out |= {f"{house} {key}" for key in streets.street_keys(address, town)}
    return out


class Entry:
    """A decision or an agenda item of one meeting, with the identifiers it carries."""
    __slots__ = ("meeting", "kind", "index", "text", "numbers", "written", "addresses")

    def __init__(self, meeting: dict, kind: str, index: int, text: str, numbers: dict[str, str], addresses: set[str]):
        self.meeting, self.kind, self.index, self.text = meeting, kind, index, text
        # Each number written one way, and as this text writes it.
        self.numbers, self.written, self.addresses = set(numbers), numbers, addresses


def entries(meetings: list[dict], town: str, item_number: str | None = None) -> list[Entry]:
    """Every decision and agenda item of the town's meetings held, with the identifiers each carries."""
    pattern = re.compile(item_number) if item_number else None
    held = [m for m in meetings if _held(m)]
    known = shapes(held)
    out = []
    for m in held:
        year = int(m["date"][:4])
        for kind, i, text in _lines(m):
            nums, addrs = numbers_in(text, year, known, pattern), addresses_at(text, town)
            if nums or addrs:
                out.append(Entry(m, kind, i, text, nums, addrs))
    return out


def _days(a: dict, b: dict) -> int:
    return abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days)


def same_item(e: Entry, o: Entry) -> bool:
    """Whether two entries of different meetings are the same item: a number they share, unless both have addresses
    and none is the same; or, at one board's meetings within ADDRESS_DAYS days, an address they share, unless both
    have numbers and none is the same."""
    if e.meeting is o.meeting:
        return False
    if e.numbers & o.numbers:
        return not (e.addresses and o.addresses and not e.addresses & o.addresses)
    if e.addresses & o.addresses:
        board = _board(e.meeting) == _board(o.meeting)
        return (board and _days(e.meeting, o.meeting) <= ADDRESS_DAYS
                and not (e.numbers and o.numbers and not e.numbers & o.numbers))
    return False


def others(e: Entry, by_id: dict) -> list[dict]:
    """The other meetings that took up an entry's item, nearest in time first."""
    found = {}
    day = date.fromisoformat(e.meeting["date"])
    window = ((day - timedelta(days=ADDRESS_DAYS)).isoformat(), (day + timedelta(days=ADDRESS_DAYS)).isoformat())
    candidates_ = [o for n in e.numbers for o in by_id.get(("n", n), [])]
    for a in e.addresses:
        es = by_id.get(("a", _board(e.meeting), a), [])
        dates = [o.meeting["date"] for o in es]
        candidates_ += es[bisect_left(dates, window[0]):bisect_right(dates, window[1])]
    for o in candidates_:
        if id(o.meeting) not in found and same_item(e, o):
            found[id(o.meeting)] = o.meeting
    return sorted(found.values(), key=lambda m: (_days(e.meeting, m), m["date"]))


def index(all_entries: list[Entry]) -> dict:
    """The entries by what they carry: ("n", number), and ("a", board, address), the latter by date, for others() to
    read only a board's entries within ADDRESS_DAYS days."""
    by_id = defaultdict(list)
    for e in all_entries:
        for n in e.numbers:
            by_id[("n", n)].append(e)
        for a in e.addresses:
            by_id[("a", _board(e.meeting), a)].append(e)
    for key, es in by_id.items():
        if key[0] == "a":
            es.sort(key=lambda e: e.meeting["date"])
    return by_id


# A site visit's place ("In front of 120 Ashland Ave", "At #21 Wrona St"): the meeting's subject, not where boards meet.
SITE_VISIT = re.compile(r"(?i)^\W*(?:(?:in\s+)?front\s+of|at\s+#|site\s+(?:visit|walk))")


def places(meetings: list[dict], town: str) -> set[str]:
    """The addresses the town's boards meet at, from their listings and their agendas' headers, each the place of
    MIN_MEETINGS meetings or more: an item that names one ("City Hall, 9 Dale Avenue") is about where the meeting is,
    not what it's about. A site visit's place is the item itself, and isn't one."""
    held = defaultdict(set)
    for m in meetings:
        for text in (m.get("address"), m.get("location"), m.get("location_name"), (m.get("preview_en") or {}).get("location")):
            if text and not SITE_VISIT.search(text):
                for a in addresses_at(text, town):
                    held[a].add(id(m))
    return {a for a, ms in held.items() if len(ms) >= MIN_MEETINGS}


# Each item number's page.
URL = "/meetings/items/"
# The other meetings a decision's line names: two, or the nearest one and how many more, so the line is one list of
# two ("Planning Board, Nov 18 and City Council, Dec 1"; "Planning Board, Nov 18 and 3 more").
NAMED = 2


def slug(number: str) -> str:
    """'PH26-15' -> 'ph26-15'; '165/26' -> '165-26'."""
    return re.sub(r"[^a-z0-9]+", "-", number.lower()).strip("-")


def shown_line(e: Entry) -> dict:
    """An entry as its meeting page shows it: {"kind", "text", "english": whether it's the English, on another
    language's page}: the decision or item in this language where its list lines up with the English one."""
    record, english = ((e.meeting.get("minutes_summary"), e.meeting.get("minutes_en")) if e.kind == "decision"
                       else (e.meeting.get("preview"), e.meeting.get("preview_en")))
    key = "decisions" if e.kind == "decision" else "items"
    shown, en = (record or {}).get(key) or [], (english or {}).get(key) or []
    if len(shown) == len(en) and e.index < len(shown):
        return {"kind": e.kind, "text": str(shown[e.index]), "english": bool((record or {}).get("english"))}
    return {"kind": e.kind, "text": e.text, "english": True}


def threads(all_entries: list[Entry]) -> dict[str, dict]:
    """Each item number at two meetings or more: {"number", "slug", "url", "rows": [{"meeting", "lines": its decisions
    and agenda items with the number, decisions first (shown_line())}], oldest first, "meetings": their ids, "years":
    whether they span more than one year}."""
    by_number = defaultdict(lambda: defaultdict(list))
    for e in all_entries:
        for n in e.numbers:
            by_number[n][id(e.meeting)].append(e)
    out, slugs = {}, set()
    for n, at in sorted(by_number.items()):
        if len(at) < 2:
            continue
        rows = [{"meeting": es[0].meeting, "lines": [shown_line(e) for e in sorted(es, key=lambda e: (e.kind != "decision", e.index))]}
                for es in at.values()]
        rows.sort(key=lambda r: (r["meeting"]["date"], r["meeting"].get("start_time") or ""))
        # The number as the oldest meeting's line writes it.
        first = min((e for es in at.values() for e in es), key=lambda e: (e.meeting["date"], e.kind != "item", e.index))
        # Two numbers whose slugs are the same ("165/26", "165-26") each keep a page of their own.
        name, k = slug(n), 2
        while name in slugs:
            name, k = f"{slug(n)}-{k}", k + 1
        slugs.add(name)
        out[n] = {"number": first.written[n], "slug": name, "url": f"{URL}{name}/", "rows": rows,
                  "meetings": {id(r["meeting"]) for r in rows},
                  # Whether its rows span more than one year, for their dates to say which.
                  "years": len({r["meeting"]["date"][:4] for r in rows}) > 1}
    return out


def attach(meetings: list[dict], town: str, item_number: str | None = None, pages_built: bool = True) -> list[dict]:
    """Give each decision shown on a meeting page the other meetings that took up its item (Decision.also: {"meetings":
    the nearest, oldest first (NAMED); "more": how many others; "thread": its number's page, or None}), at most
    MOST_LINES decisions of a meeting, its main ones first; and each meeting its first such decision's, for its row on
    the home page (m["also_at"], and that decision's place, m["also_index"]), and the meetings its lines name (m["also_meetings"], for its page's lastmod()). The
    item numbers' pages, by number's order; none where the town's pages don't have them (pages_built)."""
    all_entries = entries(meetings, town, item_number)
    skip = places(meetings, town)
    for e in all_entries:
        e.addresses -= skip
    by_id = index(all_entries)
    pages = threads(all_entries) if pages_built else {}
    decisions = defaultdict(dict)
    for e in all_entries:
        if e.kind == "decision":
            decisions[id(e.meeting)][e.index] = e
    for m in meetings:
        m["also_at"], m["also_meetings"], m["also_index"] = None, [], None
        shown = (m.get("minutes_summary") or {}).get("decisions") or []
        found = decisions.get(id(m))
        if not found or len(shown) != len((m.get("minutes_en") or {}).get("decisions") or []):
            continue
        order = sorted(range(len(shown)), key=lambda i: getattr(shown[i], "main", None) is not True)
        lines = 0
        for i in order:
            e = found.get(i)
            if not e or lines >= MOST_LINES:
                continue
            met = others(e, by_id)
            if not met:
                continue
            # "3 more" links a number's page only where that page has every meeting the line counts.
            thread = next((pages[n]["url"] for n in sorted(e.numbers)
                           if n in pages and {id(o) for o in met} <= pages[n]["meetings"]), None)
            named = met[:NAMED] if len(met) <= NAMED else met[:1]
            also = {"meetings": [{"url": o["url"], "body": o["body"], "date": o["date"], "year": o["date"][:4] != m["date"][:4]}
                                 for o in sorted(named, key=lambda o: o["date"])],
                    "more": len(met) - len(named), "thread": thread}
            try:
                shown[i].also = also
            except AttributeError:
                continue
            lines += 1
            if m["also_at"] is None:
                m["also_at"], m["also_index"] = also, i
            m["also_meetings"] += met
    return sorted(pages.values(), key=lambda p: p["slug"])


def lastmod(m: dict, changed: dict[int, str]) -> str:
    """A meeting page's last change, for the sitemap: its own, or a meeting's its lines name, which can add to them."""
    return max([changed[id(m)]] + [changed[id(o)] for o in m.get("also_meetings", []) if id(o) in changed])


def render(pages, thread_pages: list[dict]) -> None:
    """Each item number's page (site/templates/item_thread.html), with build_site's LanguagePages."""
    for t in thread_pages:
        lastmod = max(pages.changed[id(r["meeting"])] for r in t["rows"])
        pages.render("item_thread.html", t["url"], lastmod=lastmod, thread=t)
