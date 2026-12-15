"""Whether a source's first documents are what they're taken for: the town's own agendas or minutes, for the meeting
they're listed with. A source read for the first time is checked this way before its documents are counted as the
town's (pipeline/archive_coverage.py "opening" -> "held").

Each of a source's first VERIFY_COUNT documents is checked on the start of its text (HEAD_CHARS):

- the town: many of a town's own documents never name it (a committee's minutes headed with the committee alone), so
  a text isn't held back for not naming it, only for naming another: a heading such as "Town of X" or "City of X" for
  an X that isn't the town, in its first HEADING_CHARS (its name as the Census gives it without its kind, "Saint" read as "St." too, "Barnstable
  Town" as "Barnstable" too), or the town named with another state ("Salem, New Hampshire"). Where another
  municipality of the state has the same name (Rutland city and Rutland town), a text that names the town must name
  it with its kind ("City of Rutland", "Rutland Town");
- what it is: an agenda says so, or has an agenda's parts ("call to order", "public comment", "new business"...);
  minutes say so, or have the record of a meeting ("present", "attendees", "called to order", "motion", "voted",
  "adjourned"...);
- its meeting: a date in the text within DATE_SLACK days of the meeting's (a meeting's minutes name its day; an
  agenda, its meeting's).

A text that couldn't be read (a scan whose OCR read nothing) can't be checked, and fails. verify() reads a source's
first VERIFY_COUNT documents. It fails the source at once for one that's another town's (IDENTITY); passes it when
at least VERIFY_PASS of them pass, since a town posts a quorum notice or a cancellation where its agendas go; fails
it when too many don't; and gives no answer while it has fewer than VERIFY_COUNT, so a source is never taken from
one lucky document.
"""

from __future__ import annotations

import re
from datetime import date

from pipeline import dates

VERIFY_COUNT = 5
VERIFY_PASS = 4
HEAD_CHARS = 6000
# Where a document's heading is: the town a "Town of X" here names is the document's, one named further on is only
# mentioned ("the Town of Danvers IT Department").
HEADING_CHARS = 400
DATE_SLACK = 1
STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
          "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
          "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
          "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
          "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
          "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
          "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
          "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
          "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
          "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"}
KIND_WORDS = {
    "agenda": re.compile(r"\bagendas?\b|\bcall to order\b|\bpublic (?:comment|forum|hearing)s?\b|\b(?:old|new|unfinished)"
                         r" business\b|\badjourn", re.I),
    "minutes": re.compile(r"\bminutes\b|\bpresent\s*:|\battendees?\b|\babsent\s*:|\bcalled\s+(?:the\s+meeting\s+)?to\s+order\b"
                          r"|\bcall to order\b|\broll call\b|\bmotion\b|\bvoted\b|\bseconded\b|\badjourned\b", re.I),
}
# A heading that names a municipality: "Town of X", "City of X", "X Town Hall" isn't one.
HEADING = re.compile(r"\b(?i:town|city|village|borough|township|plantation)\s+(?i:of)\s+((?:(?:St|Mt)\.\s+)?[A-Z][\w'.-]*"
                     r"(?:\s+(?!Meeting|Board|Council|Committee|Commission|Planning|Zoning|Select|School)[A-Z][\w'.-]*){0,2})")


def name_forms(name: str) -> list[str]:
    """The ways a town's name is written: "St. Albans" and "Saint Albans"; "Barnstable Town" and "Barnstable"."""
    forms = {name}
    for a, b in (("Saint ", "St. "), ("St. ", "Saint "), ("St ", "Saint ")):
        if name.startswith(a):
            forms.add(b + name[len(a):])
    if name.endswith(" Town"):
        forms.add(name[:-len(" Town")])
    return sorted(forms, key=len, reverse=True)


def _names(name: str) -> str:
    return "|".join(re.escape(f).replace(r"\ ", r"\s+") for f in name_forms(name))


def names_town(text: str, name: str, kind: str, state: str, namesake: bool) -> list[str]:
    """What's wrong with a text as the town's: [] when it names the town (with its kind, where the state has
    another of the name) and doesn't name it with another state."""
    names = _names(name)
    own = re.compile(rf"^(?:{names})\b", re.I)
    named = [m.group(1) for m in HEADING.finditer(text[:HEADING_CHARS])]
    if named and not any(own.match(n) for n in named):
        return [f"names another town: {named[0]}"]
    if not re.search(rf"\b(?:{names})\b", text, re.I):
        return []
    others = [s for code, s in STATES.items() if code != state.upper()]
    other_state = rf"\b(?:{names})\s*,?\s+(?:{'|'.join(map(re.escape, others))})\b"
    if re.search(other_state, text, re.I) and not re.search(
            rf"\b(?:{names})\s*,?\s+(?:{re.escape(STATES.get(state.upper(), state))}|{re.escape(state)})\b", text, re.I):
        return ["names the town with another state"]
    if namesake and kind:
        k = re.escape(kind)
        if not re.search(rf"\b{k}\s+of\s+(?:{names})\b|\b(?:{names})\s+{k}\b", text, re.I):
            return [f"doesn't name the {kind}: another municipality of the state has the name"]
    return []


def check(text: str | None, *, name: str, kind: str, state: str, document_kind: str, meeting_date: str,
          namesake: bool = False) -> list[str]:
    """What's wrong with a document as the town's agenda or minutes of the meeting: [] when nothing is."""
    head = (text or "")[:HEAD_CHARS]
    if not head.strip():
        return ["no text"]
    problems = names_town(head, name, kind, state, namesake)
    if not KIND_WORDS[document_kind].search(head):
        problems.append(f"doesn't read as {document_kind}")
    day = date.fromisoformat(meeting_date[:10])
    if not any(abs((d.day - day).days) <= DATE_SLACK for d in dates.find_dates(head)):
        problems.append("no date of its meeting")
    return problems


def is_identity(problem: str) -> bool:
    """Whether a problem says the document is another town's, which fails a source by itself."""
    return problem.startswith(IDENTITY)


IDENTITY = ("names another town", "names the town with another state", "doesn't name the ")


def verify(documents: list[dict], *, name: str, kind: str, state: str, namesake: bool = False) -> dict:
    """A source's first documents checked, oldest listed first: each {"id", "text", "kind", "date"}.
    {"passed": True | False | None, "checked": n, "failed": [{"id", "problems"}]}: None while fewer than
    VERIFY_COUNT have been checked, unless one is another town's or too many have failed already."""
    failed, checked = [], 0
    for doc in documents[:VERIFY_COUNT]:
        problems = check(doc.get("text"), name=name, kind=kind, state=state, document_kind=doc["kind"],
                         meeting_date=doc["date"], namesake=namesake)
        checked += 1
        if problems:
            failed.append({"id": doc.get("id"), "problems": problems})
    if any(is_identity(p) for f in failed for p in f["problems"]) or len(failed) > VERIFY_COUNT - VERIFY_PASS:
        passed = False
    else:
        passed = True if checked >= VERIFY_COUNT else None
    return {"passed": passed, "checked": checked, "failed": failed}


def namesakes(municipalities: list[dict]) -> set[tuple[str, str]]:
    """The (state, name) pairs that more than one municipality has, from pipeline/municipalities.py's rows."""
    seen: dict[tuple[str, str], int] = {}
    for m in municipalities:
        key = (m["state"].upper(), m["name"].lower())
        seen[key] = seen.get(key, 0) + 1
    return {k for k, n in seen.items() if n > 1}
