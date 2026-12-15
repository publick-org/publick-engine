"""Whether a source's first documents are what they're taken for: the town's own agendas or minutes, for the meeting
they're listed with. A source read for the first time is checked this way before its documents are counted as the
town's (pipeline/archive_coverage.py "opening" -> "held").

Each document is checked on the start of its text (HEAD_CHARS):

- the town. Many of a town's own documents never name it (a committee's minutes headed with the committee alone),
  so a document isn't held back for that. What decides is the first municipality its heading (its first
  HEADING_LINES lines) names, as "Town of X", "City of X", "X Town Hall" or "X, <state>", where X is one of the
  state's municipalities (others: their names, from pipeline/municipalities.py), or the town: a document whose heading
  first names another municipality, or names the town with another state, is another town's. Words that aren't a
  municipality's name ("Regular City Council", a village within the town, a line OCR misread) are passed over.
  Names are compared written one way (normalize(): case, periods, hyphens and "'s" aside; "St"/"Saint", "Mt"/"Mount",
  "Ft"/"Fort" alike), each the longest it can be, so "Hampton Falls" is Hampton Falls, not Hampton. Where another municipality
  of the state has the same name (Rutland city and Rutland town), the heading must name the town with its kind
  ("City of Rutland", "Rutland Town"); one that names the other kind is the other's. Mentions further on (an item on
  "the City of Lebanon's appeal", an applicant "of Salem, Massachusetts") don't count.
- what it is: an agenda says so, or has an agenda's parts ("call to order", "public comment", "new business", a
  meeting notice); minutes say so, or have the record of a meeting ("present", "attendees", "called to order",
  "motion", "voted", "adjourned"...).
- its meeting: a date in the text (a date written without its year read as the one nearest the meeting) within
  DATE_SLACK days of the meeting's for an agenda; for minutes, from MINUTES_LISTED_LATE days before it, since a town
  can list minutes under a later meeting than the one they record.

verify() reads a source's documents, oldest listed first, until VERIFY_COUNT have text (a scan OCR read nothing of
is passed over, not failed). It fails the source at once for one whose heading is another town's; passes it when at
least VERIFY_PASS of VERIFY_COUNT pass, since a town posts a quorum notice or a cancellation where its agendas go;
fails it when too many don't; and gives no answer before then, so a source is never taken from one lucky document.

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
# Words that end a municipality's name in a heading: the body or place that follows it.
ORGANS = re.compile(r"\s+(?:board|committee|commission|council|department|office|hall|meeting|planning|zoning|"
                    r"select(?:men|board)?|school|conservation|historic(?:al)?|finance|library|special|public|"
                    r"regular|annual|budget|water|sewer|police|fire|housing|recreation|parks?|cemetery|trustees?|"
                    r"agenda|minutes|notice|municipal|government|administrat\w*|clerk|manager|mayor)\b.*$"
                    r"|\s*(?:\band\b|&|/).*$", re.I)
# "Town of X" at the start of a heading's line: one inside a sentence ("an appeal by the City of Lebanon") is a mention.
OF_HEADING = re.compile(rf"^\s*(?:the\s+)?({MUNICIPAL})\s+of\s+(?:the\s+)?([^\n,;:()]+)", re.I)
# "X Town", "X CITY COUNCIL" at the start of a line, its words capitalized: "a joint meeting with the town" isn't one.
NAME_KIND = re.compile(rf"^\s*((?:[A-Z][\w'.-]*\s+){{1,4}}?)({MUNICIPAL})\b(?!\s+of\b)", re.I)
NAME_STATE = re.compile(r"^\s*([A-Za-z][^\n,;:()]*?)\s*,\s*([A-Za-z. ]+?)\s*(?:\d{5}(?:-\d{4})?)?\s*$")


def normalize(name: str) -> str:
    """A name written one way: lower case, no periods, hyphens as spaces, no "'s", the short forms spelled out."""
    text = name.lower().replace("’", "'")
    text = re.sub(r"'s\b", "", text)
    text = re.sub(r"[.\-]", " ", text)
    text = " ".join(text.split())
    for short, full in (("st", "saint"), ("mt", "mount"), ("ft", "fort")):
        text = re.sub(rf"^{short}\b", full, text)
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


AFTER_STATE = re.compile(r"^\s*,\s*([A-Za-z. ]+?)\s*(?:\d{5}(?:-\d{4})?)?\s*$")


def heading_names(text: str) -> list[tuple[str, str, str | None]]:
    """What a document's heading may name as a municipality, in order: (words as written, kind or "", state code or
    None). Whether the words are a municipality's name is municipality_of()'s to say."""
    found = []
    lines = [line.strip() for line in text.splitlines() if line.strip()][:HEADING_LINES]
    for line in lines:
        for m in OF_HEADING.finditer(line):
            after = AFTER_STATE.match(line[m.end():])
            found.append((ORGANS.sub("", m.group(2)).strip(), m.group(1).lower(),
                          _state_of(after.group(1)) if after else None))
        m = NAME_KIND.match(line)
        if m and not OF_HEADING.search(line) and m.group(2)[0].isupper() and all(
                w[0].isupper() for w in m.group(1).split()):
            found.append((ORGANS.sub("", m.group(1)).strip(), m.group(2).lower(), None))
        m = NAME_STATE.match(line)
        if m and (code := _state_of(m.group(2))):
            found.append((ORGANS.sub("", m.group(1)).strip(), "", code))
    return [f for f in found if f[0]]


def municipality_of(words: str, own: set[str], others: set[str]) -> str | None:
    """The municipality a heading's words start with, the longest name that fits: "own", another's normalized name, or
    None for words that start with no municipality's name."""
    text = normalize(words)
    best = None
    for candidate in [*own, *others]:
        if (text == candidate or text.startswith(candidate + " ")) and (best is None or len(candidate) > len(best)):
            best = candidate
    if best is None:
        return None
    return "own" if best in own else best


def names_town(text: str, name: str, kind: str, state: str, namesake: bool, others: set[str] = frozenset()) -> list[str]:
    """What's wrong with a text as the town's, from the first municipality its heading names: [] when it names none,
    or the town (with its kind, where the state has another of the name). others: the state's other municipalities'
    names, normalized."""
    own = own_forms(name)
    others = set(others) - own
    named = [(w, k, st, municipality_of(w, own, others)) for w, k, st in heading_names(text)]
    named = [n for n in named if n[3]]
    if not named:
        return []
    written, its_kind, its_state, which = named[0]
    if which != "own":
        return [f"names another town: {written}"]
    if its_state and its_state != state.upper():
        return [f"names the town with another state: {its_state}"]
    if namesake and kind and its_kind != kind.lower():
        if kind.lower() not in [k for _, k, _, w in named if w == "own" and k]:
            return [f"doesn't name the {kind}: another municipality of the state has the name"]
    return []


def check(text: str | None, *, name: str, kind: str, state: str, document_kind: str, meeting_date: str,
          namesake: bool = False, others: set[str] = frozenset()) -> list[str]:
    """What's wrong with a document as the town's agenda or minutes of the meeting: [] when nothing is."""
    if document_kind not in KINDS:
        return [f"not an agenda or minutes: {document_kind}"]
    head = (text or "")[:HEAD_CHARS]
    if not head.strip():
        return ["no text"]
    problems = names_town(head, name, kind, state, namesake, others)
    if not KIND_WORDS[document_kind].search(head):
        problems.append(f"doesn't read as {document_kind}")
    day = date.fromisoformat(meeting_date[:10])
    earliest = day - timedelta(days=MINUTES_LISTED_LATE if document_kind == "minutes" else DATE_SLACK)
    if not any(earliest <= d.day <= day + timedelta(days=DATE_SLACK) for d in dates.find_dates(head, near=day)):
        problems.append("no date of its meeting")
    return problems


IDENTITY = ("names another town", "names the town with another state", "doesn't name the ")


def is_identity(problem: str) -> bool:
    """Whether a problem says the document is another town's, which fails a source by itself."""
    return problem.startswith(IDENTITY)


def verify(documents: list[dict], *, name: str, kind: str, state: str, namesake: bool = False,
           others: set[str] = frozenset()) -> dict:
    """A source's documents checked, oldest listed first: each {"id", "text", "kind", "date"}. Those with no text,
    or of another kind than agenda or minutes, are passed over. {"passed": True | False | None, "checked": n,
    "failed": [{"id", "problems"}]}: None until VERIFY_COUNT have been checked, unless one is another town's or too
    many have failed already."""
    failed, checked = [], 0
    for doc in documents:
        if checked >= VERIFY_COUNT:
            break
        if doc.get("kind") not in KINDS or not (doc.get("text") or "").strip():
            continue
        problems = check(doc.get("text"), name=name, kind=kind, state=state, document_kind=doc["kind"],
                         meeting_date=doc["date"], namesake=namesake, others=others)
        checked += 1
        if problems:
            failed.append({"id": doc.get("id"), "problems": problems})
    if any(is_identity(p) for f in failed for p in f["problems"]) or len(failed) > VERIFY_COUNT - VERIFY_PASS:
        passed = False
    else:
        passed = True if checked >= VERIFY_COUNT else None
    return {"passed": passed, "checked": checked, "failed": failed}


def names_in_state(municipalities: list[dict], state: str) -> set[str]:
    """The normalized names of a state's municipalities, from the rows pipeline/municipalities.py writes: a check's
    others (the town's own name is set aside by the check)."""
    return {normalize(m["name"]) for m in municipalities if m["state"].upper() == state.upper()}


def namesakes(municipalities: list[dict]) -> set[tuple[str, str]]:
    """The (state, normalized name) pairs that more than one municipality has, from the rows
    pipeline/municipalities.py writes."""
    seen: dict[tuple[str, str], int] = {}
    for m in municipalities:
        key = (m["state"].upper(), normalize(m["name"]))
        seen[key] = seen.get(key, 0) + 1
    return {k for k, n in seen.items() if n > 1}
