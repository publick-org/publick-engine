"""Which public body a calendar entry is for, from its name.

CivicPlus titles follow one pattern (see civicplus.parse_title). Other
calendars don't: Manchester's lists one Board of Mayor and Aldermen meeting as
"Board of Mayor and Aldermen", "PH-1 Board of Mayor and Aldermen", "Special
Meeting-Board of Mayor and Aldermen" or "Road Hearing - Board of Mayor and
Aldermen". So a town lists its boards in [meetings] boards, and a name is
matched to the longest listed board it contains. [meetings.aliases] adds other
spellings ("ZBA" for the Zoning Board of Adjustment). A name that matches none
is cleaned up by rule instead.
"""

from __future__ import annotations

import re

from pipeline.civicplus import board_part, clean_text, status_of, town_meeting, without_status

# Names a governing body goes by, in general terms: the one list the engine reads them from. By tier, most sure
# first: a council or select board; names as often another board's (a library's trustees, a water district's
# commissioners); a town meeting, as a town's select board leads where it has both. The engine assumes "City
# Council" unless told otherwise ([meetings] governing_body).
GOVERNING_BODIES = (
    ("City Council", "Town Council", "Board of Mayor and Aldermen", "Board of Aldermen", "Select Board",
     "Board of Selectmen", "Selectboard", "Common Council", "Legislative Council", "Borough Council",
     "Mayor and Board of Aldermen", "Board of Alderpersons", "Mayor and City Council", "Selectmen",
     "Board of Selectpersons", "City Commission", "Town Commission", "Village Board", "Town Board",
     "Township Committee", "Board of Mayor and Commissioners", "Board of Burgesses"),
    ("Council", "Board of Commissioners", "Board of Supervisors", "Board of Trustees", "Village Board of Trustees"),
    ("Town Meeting", "Representative Town Meeting", "Annual Town Meeting", "Special Town Meeting"),
)
# The first tier, in its order: the names recording_share.governing_body() tries, and those the new-town helper
# looks for in a calendar's titles (new_town.choose_calendars()).
GOVERNING = GOVERNING_BODIES[0]
# What a meeting is, as opposed to who is meeting: "Planning Board Public Hearings".
KIND_SUFFIX = re.compile(r"\s+(?:(?:regular|business|organizational)\s+)?"
                         r"(?:meeting|public hearings?|hearing|work session|workshop)$", re.I)
SPECIAL_MEETING_OF = re.compile(r"^(?:special\s+)?meeting\s+of\s+(?:the\s+)?", re.I)


def words(text: str) -> str:
    """'Committee on Lands & Buildings' -> ' committee on lands and buildings ', for matching."""
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and ")).strip() + " "


# GOVERNING_BODIES' tiers as words() writes them, for governing_check.tier().
GOVERNING_TERMS = tuple(frozenset(words(n).strip() for n in names) for names in GOVERNING_BODIES)


# Words that say what kind of body a board is, or join a name's words. Two names that share none of
# the rest name different boards ("Malden Housing Authority", "City Council Committee of the Whole").
NAME_FILLER = frozenset("of the and a an for on in to at meeting agenda city town board boards committee subcommittee "
                        "commission council authority trustees".split())


def distinct_words(body: str, town: str) -> set[str]:
    """A board's name's words that tell it from other boards, each by its first five letters, so
    "License" and "Licensing" are one word."""
    leave_out = NAME_FILLER | set(words(town).split())
    return {w[:5] for w in words(body).split() if w not in leave_out}


def singular(word: str) -> str:
    """'buildings' -> 'building', 'athletics' -> 'athletic'; 'business', 'campus' and 'basis' stay."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")) else word


def name_words(name: str) -> set[str]:
    """A name's words that aren't NAME_FILLER, singular: 'Committee on Joint School Buildings' ->
    {'joint', 'school', 'building'}."""
    return {singular(w) for w in words(name).split() if w not in NAME_FILLER}


# Words that join a name's other words: "Board of School Committee" is abbreviated "BOSC" or "BSC".
JOINING = frozenset("of the and a an for on in to at".split())


def abbreviations(name: str) -> set[str]:
    """The ways a name can be written by its words' first letters, lowercase, three letters or more:
    the whole name's, and each ending of it that starts with a word that isn't JOINING, each with
    and without the joining words' letters. 'Board of School Committee' -> {'bosc', 'bsc'}; 'School
    Committee of the Whole' -> {'scotw', 'scw', 'cotw'}; 'Board of Mayor and Aldermen' -> {'bomaa',
    'bma', 'maa'}."""
    parts = words(name).split()
    found = set()
    for i, word in enumerate(parts):
        if word in JOINING:
            continue
        for form in (parts[i:], [w for w in parts[i:] if w not in JOINING]):
            letters = "".join(w[0] for w in form)
            if len(letters) >= 3:
                found.add(letters)
    return found


def abbreviated(text: str) -> set[str]:
    """The words in a text that can be abbreviations, lowercase: words of three to eight letters with
    two capitals or more. 'Joint BMA and BOSC Meeting' -> {'bma', 'bosc'}; 'BoSC Special Committee on
    Athletics' -> {'bosc'}."""
    return {w.lower() for w in re.findall(r"\b[A-Za-z]{3,8}\b", text) if sum(c.isupper() for c in w) >= 2}


def find_board(name: str, boards: list[str], aliases: dict) -> str | None:
    """The longest listed board (or alias) named in a calendar entry's name."""
    text = words(name)
    candidates = [(b, b) for b in boards] + list(aliases.items())
    found = [(len(words(k)), target) for k, target in candidates if words(k) in text]
    return max(found)[1] if found else None


def parse_name(raw: str, boards: list[str] | None = None, aliases: dict | None = None) -> dict:
    """Title, public body, status, and whether it is a special meeting.

    'CANCELED - Committee on Joint School Buildings' -> body 'Committee on
    Joint School Buildings', status 'cancelled'. A board whose own name starts
    with "Special" ('Special Committee on Airport Activities') is not a special
    meeting of it."""
    aliases = aliases or {}
    title = clean_text(raw)
    status = status_of(title)
    title = without_status(title)
    title = re.sub(r"\s{2,}", " ", re.sub(r"^[\s\-–:*]+|[\s\-–:*]+$", "", title))

    body = find_board(title, boards or [], aliases)
    if body is None:
        body = board_part(re.sub(r"\s*\([^)]*\)", "", title))
        body = re.split(r"\s+[-–:]\s+", body)[0]
        body = SPECIAL_MEETING_OF.sub("", body)
        # Town Meeting is a board, whichever session it is (civicplus.town_meeting).
        body = town_meeting(body) or KIND_SUFFIX.sub("", body)
        body = re.sub(r"^special\s+", "", body, flags=re.I).strip() or title
        body = next((target for name, target in aliases.items() if name.lower() == body.lower()), body)
    special = " special " in words(title).replace(words(body), " ")
    return {"title": title, "body": body, "status": status, "special": special}


# The kinds of meeting a meeting's page names after its board ("Planning Board public hearing"),
# in the order looked for: a listing's "Public Hearing" before its "Hearing".
KINDS = {"public_hearing": "public hearing", "hearing": "hearing", "workshop": "workshop", "work_session": "work session"}
# Words of a listing's name that say nothing its page's name doesn't: "Remote Rent Board Meeting",
# "City Council Meeting (Revised Agenda)", or its date.
PLAIN_WORDS = frozenset("""a an and the of meeting mtg regular public remote hybrid online virtual special revised updated
    agenda board commission committee subcommittee session january february march april may june july august september
    october november december jan feb mar apr jun jul aug sep sept oct nov dec""".split())
# An abbreviation of the board's name after it: "Technical Review Committee (TRC)".
ABBREVIATION = re.compile(r"\s*\([A-Z]{2,6}\)")


def kind(title: str, body: str, special: bool) -> str | None:
    """What kind of meeting a listing's name says it is, besides its board's: a key of KINDS, "special"
    for another special meeting, or None. Not one the board's own name has (Bangor's "City Council
    Workshop" is a board), nor one held with a regular meeting ("City Council Workshop & Meeting")."""
    text, board = words(title), words(body)
    for key, phrase in KINDS.items():
        for form in (phrase + "s", phrase):
            if f" {form} " in text and f" {form} " not in board:
                if f" {form} and meeting " in text or f" meeting and {form} " in text:
                    return "special" if special else None
                return key
    return "special" if special else None


def says_more(title: str, body: str, town: str) -> bool:
    """Whether a listing's name says more than its page's name (the board, and the kind of meeting): a
    topic, a place, the board it meets with. "Special Meeting of the Board of Mayor and Aldermen: Public
    Hearing on the FY27 Budget" does; "Gloucester School Committee Meeting" doesn't."""
    known = set(words(body).split()) | set(words(town).split()) | PLAIN_WORDS
    found = kind(title, body, False)
    if found:
        known |= set(KINDS[found].split())
    return any(not w.isdigit() and w not in known and w.removesuffix("s") not in known and w + "s" not in known
               for w in words(ABBREVIATION.sub("", title)).split())
