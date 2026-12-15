"""Whether a source's first documents are what they're taken for: the town's own agendas or minutes, for the meeting
they're listed with. A source read for the first time is checked this way before its documents are counted as the
town's (pipeline/archive_coverage.py "opening" -> "held").

Each document is checked on the start of its text (HEAD_CHARS):

- the town. Many of a town's own documents never name it (a committee's minutes headed with the committee alone),
  so a document isn't held back for that. Its heading (its first HEADING_LINES lines) decides. A heading that names
  the town (its name as words of it, normalize()d) is the town's, as long as it doesn't give the town another state
  ("Greenfield, MA", "Greenfield MA", or the state on the next line, its code in capitals): a joint board's heading
  names its other towns too. A heading that doesn't name the town is another town's when the first municipality it
  names, as "Town of X" or "X Town" at a line's start or "X, <state>", is one of the known municipalities (known:
  every state's, from pipeline/municipalities.py, matched by their whole names, the longest first, so "Hampton
  Falls" is Hampton Falls and "Highland Park" isn't Highland). Words that are no municipality's name ("Regular City
  Council", a village within the town, a line OCR misread) are passed over. Names are compared written one way
  (normalize(): case, punctuation and "'s" aside; "St"/"Saint", "Mt"/"Mount", "Ft"/"Fort" alike). Where another
  municipality of the state has the same name (Rutland city and Rutland town), the heading must name the town with
  its kind ("City of Rutland", "Rutland Town").
- what it is: an agenda says so, or has an agenda's parts ("call to order", "public comment", "new business", a
  meeting notice); minutes say so, or have the record of a meeting ("present", "attendees", "called to order",
  "motion", "voted", "adjourned"...).
- its meeting: a date in the text (a date written without its year read as the one nearest the meeting) within
  DATE_SLACK days of the meeting's for an agenda; for minutes, from MINUTES_LISTED_LATE days before it, since a town
  can list minutes under a later meeting than the one they record.

verify() reads a source's documents, oldest listed first, until VERIFY_COUNT have text (a scan OCR read nothing of
is passed over, not failed). It passes the source when at least VERIFY_PASS of them pass, since a town posts a
quorum notice, a cancellation or a joint board's agenda where its own go; fails it as soon as more than
VERIFY_COUNT - VERIFY_PASS fail, so two documents that are another town's are enough; and gives no answer before
then, so a source is never taken from one lucky document.

Its limits: a document whose heading names no municipality can't be told from another town's by its text, so a source
whose documents never name their town passes on its kinds and dates alone; the source's own address, the town's
site's, is what says it's the town's. It knows a namesake by name and kind within the state. Where a state has more than one municipality of
the same name and kind (Pennsylvania's townships), or a namesake that is a Census place rather than a county
subdivision (a village in a town), the heading can't tell them apart, and such a source is better checked by its
county or its address than by this.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from pipeline import dates

VERIFY_COUNT = 5
VERIFY_PASS = 4
HEAD_CHARS = 6000
HEADING_LINES = 8
DATE_SLACK = 1
MINUTES_LISTED_LATE = 90
KINDS = ("agenda", "minutes")
STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
          "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida",
          "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
          "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
          "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
          "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
          "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
          "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "PR": "Puerto Rico", "RI": "Rhode Island",
          "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
          "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin",
          "WY": "Wyoming"}
# The ways a state is written after a town's name: its name, its code, and the old abbreviations ("Mass.", "N.H.").
STATE_FORMS = {code: [name, code, ".".join(code) + "."] for code, name in STATES.items()}
for _code, _forms in {"MA": ["Mass."], "CT": ["Conn."], "VT": ["Vt."], "ME": ["Me."]}.items():
    STATE_FORMS[_code] += _forms
KIND_WORDS = {
    "agenda": re.compile(r"\bagendas?\b|\bcall to order\b|\bpublic (?:comment|forum|hearing|input)s?\b|\b(?:old|new|"
                         r"unfinished) business\b|\badjourn|\bmeeting notice\b|\bnotice of (?:the )?meeting\b", re.I),
    "minutes": re.compile(r"\bminutes\b|\bpresent\s*[:—–-]|\battendees?\b|\babsent\s*[:—–-]"
                          r"|\bcalled\s+(?:the\s+meeting\s+)?to\s+order\b|\bcall to order\b|\broll call\b|\bmotion\b"
                          r"|\bvoted\b|\bseconded\b|\badjourned\b", re.I),
}
MUNICIPAL = r"town|city|village|borough|township|plantation"
# "Town of X" at the start of a heading's line, its words capitalized: one inside a sentence ("an appeal by the City of
# Lebanon") is a mention.
OF_HEADING = re.compile(rf"^\s*(?:The\s+|THE\s+)?((?i:{MUNICIPAL}))\s+(?i:of)\s+(?:the\s+)?([^\n,;:()]+)")
# "X Town", "X CITY COUNCIL" at the start of a line, its words capitalized: "a joint meeting with the town" isn't one.
NAME_KIND = re.compile(rf"^\s*((?:[A-Z][\w'.-]*\s+){{1,4}}?)((?i:{MUNICIPAL}))\b(?!\s+(?i:of)\b)")
NAME_STATE = re.compile(r"^\s*([A-Z][^\n,;:()]*?)\s*,\s*([A-Za-z. ]+?)\s*(?:\d{5}(?:-\d{4})?)?\s*$")
MAX_NAME_WORDS = 6


def normalize(name: str) -> str:
    """A name written one way: lower case, no punctuation, hyphens as spaces, no "'s", the short forms spelled out."""
    text = name.lower().replace("\u2019", "'")
    text = re.sub(r"'s\b", "", text)
    text = re.sub(r"[^\w' ]+", " ", text)
    text = " ".join(text.split())
    for short, full in (("st", "saint"), ("mt", "mount"), ("ft", "fort")):
        text = re.sub(rf"(^| ){short}(?= )", rf"\1{full}", text)
    return text


def own_forms(name: str) -> set[str]:
    """The town's name, normalized, as a heading may write it ("Barnstable Town" as "Barnstable" too)."""
    forms = {normalize(name)}
    if name.endswith(" Town"):
        forms.add(normalize(name[:-len(" Town")]))
    return forms


def _state_of(text: str) -> str | None:
    wanted = normalize(text)
    for code, forms in STATE_FORMS.items():
        if any(wanted == normalize(f) for f in forms):
            return code
    return None


def _state_pattern(state: str) -> str:
    """Every other state as written after a town's name: its name (any case) or its code (in capitals)."""
    alts = []
    for code, forms in STATE_FORMS.items():
        if code == state.upper():
            continue
        alts.append(rf"(?i:{re.escape(forms[0])})")
        alts += [re.escape(f) for f in forms[1:]]
    return "|".join(sorted(alts, key=len, reverse=True))


def _own_pattern(name: str) -> str:
    forms = set()
    for form in own_forms(name):
        words = [re.escape(w) for w in form.split()]
        for short, full in (("st", "saint"), ("mt", "mount"), ("ft", "fort")):
            words = [rf"(?:{full}|{short}\.?)" if w == full else w for w in words]
        forms.add(r"[\s.\-]+".join(words))
    return rf"(?i:{'|'.join(sorted(forms, key=len, reverse=True))})"


def heading_of(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()][:HEADING_LINES]


def heading_names(lines: list[str]) -> list[tuple[str, str]]:
    """What a heading's lines may name as a municipality, in order: (words as written, kind or ""). Whether the words
    start with a municipality's name is municipality_of()'s to say."""
    found = []
    for line in lines:
        m = OF_HEADING.match(line)
        if m:
            found.append((m.group(2).strip(), m.group(1).lower()))
            continue
        m = NAME_KIND.match(line)
        if m:
            found.append((m.group(1).strip(), m.group(2).lower()))
            continue
        m = NAME_STATE.match(line)
        if m and _state_of(m.group(2)):
            found.append((m.group(1).strip(), ""))
    return found


def known_names(municipalities: list[dict]) -> dict[str, set[str]]:
    """Every municipality's normalized name, and the states with one of the name, from the rows
    pipeline/municipalities.py writes: a check's known."""
    known: dict[str, set[str]] = {}
    for m in municipalities:
        known.setdefault(normalize(m["name"]), set()).add(m["state"].upper())
    return known


def municipality_of(words: str, own: set[str], known: dict[str, set[str]]) -> str | None:
    """The municipality a heading's words start with, the longest name that fits: "own", the normalized name of
    another, or None for words that start with no municipality's name."""
    tokens = normalize(words).split()
    for n in range(min(MAX_NAME_WORDS, len(tokens)), 0, -1):
        candidate = " ".join(tokens[:n])
        if candidate in own:
            return "own"
        if candidate in known:
            return candidate
    return None


def names_town(text: str, name: str, kind: str, state: str, namesake: bool,
               known: dict[str, set[str]] | None = None) -> list[str]:
    """What's wrong with a text as the town's, from its heading: [] when the heading names the town (in its own
    state, and with its kind where the state has another of the name), or names no known municipality."""
    lines = heading_of(text)
    joined = "\n".join(lines)
    own = own_forms(name)
    own_re = _own_pattern(name)
    # The town named: its name where the longest known name starting there is the town's ("Hampton" in "Hampton
    # Falls" is Hampton Falls).
    if any(municipality_of(joined[m.start():m.start() + 200], own, known or {}) == "own"
           for m in re.finditer(rf"\b(?:{own_re})\b", joined)):
        # Another state after the town's name at a line's start ("Greenfield, MA", "TOWN OF GREENFIELD\nMASSACHUSETTS"):
        # one after an applicant's or a consultant's name further along a line isn't the heading's.
        m = re.search(rf"(?m)^\s*(?:(?:The\s+|THE\s+)?(?i:{MUNICIPAL})\s+(?i:of)\s+)?(?:{own_re})\b[\s,]*(?:\n\s*)?"
                      rf"({_state_pattern(state)})(?!\w)(?!\s+(?i:county|street|st|avenue|ave|road|rd|square)\b)", joined)
        if m:
            return [f"names the town with another state: {_state_of(m.group(1)) or m.group(1)}"]
        if namesake and kind:
            kinds = [k for w, k in heading_names(lines) if k and municipality_of(w, own, {}) == "own"]
            if kind.lower() not in kinds:
                return [f"its heading doesn't say which {normalize(name)}: the state has another of the name"]
        return []
    for words, _ in heading_names(lines):
        which = municipality_of(words, own, known or {})
        if which and which != "own":
            states = (known or {}).get(which, set())
            where = "" if state.upper() in states else f" ({', '.join(sorted(states))})"
            return [f"names another town: {words}{where}"]
    return []


def check(text: str | None, *, name: str, kind: str, state: str, document_kind: str, meeting_date: str,
          namesake: bool = False, known: dict[str, set[str]] | None = None) -> list[str]:
    """What's wrong with a document as the town's agenda or minutes of the meeting: [] when nothing is."""
    if document_kind not in KINDS:
        return [f"not an agenda or minutes: {document_kind}"]
    head = (text or "")[:HEAD_CHARS]
    if not head.strip():
        return ["no text"]
    problems = names_town(head, name, kind, state, namesake, known)
    if not KIND_WORDS[document_kind].search(head):
        problems.append(f"doesn't read as {document_kind}")
    day = date.fromisoformat(meeting_date[:10])
    earliest = day - timedelta(days=MINUTES_LISTED_LATE if document_kind == "minutes" else DATE_SLACK)
    if not any(earliest <= d.day <= day + timedelta(days=DATE_SLACK) for d in dates.find_dates(head, near=day)):
        problems.append("no date of its meeting")
    return problems


IDENTITY = ("names another town", "names the town with another state")


def is_identity(problem: str) -> bool:
    """Whether a problem says the document is another town's."""
    return problem.startswith(IDENTITY)


def verify(documents: list[dict], *, name: str, kind: str, state: str, namesake: bool = False,
           known: dict[str, set[str]] | None = None) -> dict:
    """A source's documents checked, oldest listed first: each {"id", "text", "kind", "date"}. Those with no text,
    or of another kind than agenda or minutes, are passed over. {"passed": True | False | None, "checked": n,
    "failed": [{"id", "problems"}]}: None until VERIFY_COUNT have been checked, unless too many have failed already.
    known: every municipality's name and states (known_names())."""
    failed, checked = [], 0
    for doc in documents:
        if checked >= VERIFY_COUNT:
            break
        if doc.get("kind") not in KINDS or not (doc.get("text") or "").strip():
            continue
        problems = check(doc.get("text"), name=name, kind=kind, state=state, document_kind=doc["kind"],
                         meeting_date=doc["date"], namesake=namesake, known=known)
        checked += 1
        if problems:
            failed.append({"id": doc.get("id"), "problems": problems})
    if len(failed) > VERIFY_COUNT - VERIFY_PASS:
        passed = False
    else:
        passed = True if checked >= VERIFY_COUNT else None
    return {"passed": passed, "checked": checked, "failed": failed}


def namesakes(municipalities: list[dict]) -> set[tuple[str, str]]:
    """The (state, normalized name) pairs that more than one municipality has, from the rows
    pipeline/municipalities.py writes."""
    seen: dict[tuple[str, str], int] = {}
    for m in municipalities:
        key = (m["state"].upper(), normalize(m["name"]))
        seen[key] = seen.get(key, 0) + 1
    return {k for k, n in seen.items() if n > 1}
