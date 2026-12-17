"""Meetings' recordings, found on the town's or its station's own video platform.

Minutes come a week or more after a meeting; its recording, the same night or
the next day. A town with a [recordings] table has each new recording of its
boards' meetings found, matched to its meeting, and transcribed
(pipeline/fetch_recordings.py), so the meeting is summarized from what was
said until its minutes come (pipeline/summarize.py's "recording" kind).

  [recordings]
  since = "2026-10-27"        # meetings on or after this date; optional
  max_age_days = 14           # meetings at most this many days old (default 14)

  [[recordings.sources]]
  platform = "telvue"         # one of PLATFORMS
  ...                         # what the platform needs (its module's docstring)
  boards = { "City Council" = "1757" }

Each source maps the town's boards, named as their meetings are, to a pattern
their recordings' titles match (a regular expression, case ignored); where
several match, the longest match wins ("School Committee Finance
Subcommittee" before "School Committee"). A recording of no board named isn't
read. Or a source's boards are "listed" (LISTED): every board the town
lists meetings for, each recording matched by the name of the board whose
meeting is listed on the recording's date, as its title gives it, with no
pattern per board (board_from_listings()). One line then reads a channel of
every board, and a board the town starts listing is read with no change.

  boards = "listed"

A source whose boards are "listed" can name a board or two by a pattern too
(patterns), for a title that doesn't name its board as the listings do (a
joint meeting titled "Tri-Board Meeting - 12.02.2026"): a title a pattern
matches is that board's, and any other is matched by the listings, so one
channel is one source.

  boards = "listed"
  patterns = { "Joint Meeting of the Finance Committee and Select Board" = '\bTri-Board\b' }

A platform that keeps recordings in playlists or shows reads only those
the source lists. The meeting's date is read from the title too, where the
platform gives none of its own: a recording is often posted days later.

A recording is matched to its meeting by board and date: the board's one
meeting that day, not cancelled (or, where the platform is the town's meeting
portal too, to the meeting it's posted with). Two that day (a special meeting before a
regular one), and it's the one of the kind its title gives ("Special Board of
Education Meeting"), if one is (by_kind()); otherwise, or with none that day, it
isn't matched; it's looked for again each run, since a meeting can be listed
after its recording is up. One whose title, renamed, gives another meeting than
the one it was matched to is matched again, however old (fits(), rematched()).

Every recording found is kept in data/meetings/recordings.json, by its id
("<platform>-<the platform's id>"), with its meeting's id once matched and
its transcript once made. The step that finds and transcribes recordings
runs on its own (Whisper takes 10 to 25 minutes for a three-hour meeting)
and writes only that file, so it never conflicts with the daily run's
commits. The daily run reads it:
listings.read() gives each meeting its recordings and its transcript
(attach()), as it gives its agendas and minutes.

A meeting is transcribed once, from its first recording found; a later one
is skipped. YouTube (BACKUP) is read only for a meeting no other platform has. A meeting recorded in parts (one video each, "Part 1", "Part 2")
is transcribed from every part on the same platform, and its transcript is
their transcripts in order, once each is made; a part found later makes it a
new document, summarized again. A meeting whose minutes came first isn't
transcribed at all.

A town whose calendars don't list its Town Meeting can have its sessions made
from their recordings, with a [recording_meetings] table: a recording, from a
source whose boards are LISTED, whose title names the town's Town Meeting and
nothing else but its date and session ("Essex Fall Town Meeting | November 16,
2026", not "Town Meeting Public Forum", nor another town's), is kept as Town
Meeting's ("makes_meeting"), and the daily run lists that day's meeting from
it (pipeline/fetch_meetings.py), which the recording is
then matched to by its id. Its live stream and its edited recording are one
meeting, transcribed once. See pipeline/recording_meetings.py.
"""

from __future__ import annotations

import hashlib
import importlib
import itertools
import re
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import data_format, dates

FILE = "recordings.json"
STATUS_FILE = "recordings_status.json"
# Each platform's module, which reads its listings:
# - check(source, where): stops on a source that can't work;
# - find(client, source, since, timezone): its recordings of meetings on or after since, each a dict with
#   "id", "platform", "board", "date", "title", "url" (its page), and where known "seconds" (its length),
#   "listing" (the meeting record it's posted with) and whatever media() needs;
# - media(client, source, recording): where its audio is read from ({"url", "headers"}), or None if
#   the platform has none for it yet;
# - and, for a platform whose recordings can't be downloaded, transcript(client, source, recording): the
#   transcript made some other way, and how, or None while it can't be made yet (pipeline/youtube.py), or
#   read (pipeline/zoom.py, from captions); such a module may set LIKELY_SECONDS, the time one takes, and
#   READS_TRANSCRIPT = True where its transcript is read rather than made (chosen() prefers it).
#   Such a transcript() can raise AudioOnly instead, where the recording has no transcript to read but its audio
#   can be transcribed (a Zoom share with neither text track).
PLATFORMS = {
    "telvue": "pipeline.telvue",
    "cablecast": "pipeline.cablecast",
    "castus": "pipeline.castus",
    "civicclerk": "pipeline.civicclerk_media",
    "internet_archive": "pipeline.internet_archive",
    "youtube": "pipeline.youtube",
    "zoom": "pipeline.zoom",
}
# Platforms read only for a meeting the others don't have: YouTube, whose videos Gemini transcribes
# (pipeline/youtube.py), is the backup to the town's or its station's own.
BACKUP = ("youtube",)
MAX_AGE_DAYS = 14
# The folders of the documents bucket a recording's files are kept in (pipeline/documents.py).
AUDIO_FOLDER, TRANSCRIPT_FOLDER = "recordings", "transcripts"


class AudioOnly(Exception):
    """A platform that reads its recordings' transcripts (READS_TRANSCRIPT) has none for this one, but its audio
    can be read and transcribed as other platforms' are (fetch_recordings.transcribe_one()): media as media()
    gives it ({"url", "headers"}, and "keep": False where the audio isn't kept), and the recording's length in
    seconds where known."""

    def __init__(self, media: dict, seconds: int | None = None):
        super().__init__("no transcript to read; its audio is transcribed")
        self.media, self.seconds = media, seconds


def platform(name: str):
    return importlib.import_module(PLATFORMS[name])


def check(config: dict) -> None:
    """A [recordings] table that can't work stops the run before it starts."""
    settings = config.get("recordings")
    if settings is None:
        return
    recent = settings.get("recent_meetings", 1)
    if not isinstance(recent, int) or isinstance(recent, bool) or recent < 1:
        raise SystemExit(f"[recordings] recent_meetings must be a whole number of meetings, 1 or more, not {recent!r}.")
    daily = settings.get("gemini_daily_requests", 0)
    if not isinstance(daily, int) or isinstance(daily, bool) or daily < 0:
        raise SystemExit(f"[recordings] gemini_daily_requests must be a whole number of requests, not {daily!r}.")
    for model, price in (settings.get("gemini_prices") or {}).items():
        if not isinstance(price, dict) or not all(isinstance(price.get(k), (int, float)) and not isinstance(price.get(k), bool)
                                                  and price[k] >= 0 for k in ("input_price", "output_price")):
            raise SystemExit(f"[recordings] gemini_prices {model!r} needs input_price and output_price, "
                             "dollars per million tokens.")
    if settings.get("gemini_prices"):
        # Every model a request may go to, its fallback included, or some of what's paid isn't counted.
        from pipeline import gemini

        models = {s.get("model", gemini.MODEL) for s in settings.get("sources") or [] if s.get("platform") == "youtube"}
        missing = sorted(m for m in models | ({gemini.FALLBACK} if models else set()) if m not in settings["gemini_prices"])
        if missing:
            raise SystemExit(f"[recordings] gemini_prices has no price for {', '.join(missing)}.")
    sources = settings.get("sources")
    if not sources:
        raise SystemExit("[recordings] needs at least one [[recordings.sources]].")
    for i, source in enumerate(sources):
        where = f"[[recordings.sources]] {i + 1}"
        name = source.get("platform")
        if name not in PLATFORMS:
            raise SystemExit(f"{where}: platform must be one of {', '.join(PLATFORMS)}, not {name!r}.")
        boards = source.get("boards")
        if getattr(platform(name), "boards_by_name", lambda source: False)(source):
            # Its recordings come with their meetings (YouTube's linked from the town's listings): only named.
            if "patterns" in source:
                raise SystemExit(f"{where} ({name}): patterns match recordings' titles, and this source's recordings "
                                 "come with their meetings.")
            if boards != LISTED and (not isinstance(boards, list) or not boards
                                     or not all(isinstance(b, str) and b for b in boards)):
                raise SystemExit(f"{where} ({name}): boards must list the boards whose meetings' videos are read, "
                                 f"or be {LISTED!r}.")
            platform(name).check(source, where)
            continue
        if "patterns" in source:
            check_patterns(source["patterns"], boards, where, name)
        if boards == LISTED:
            platform(name).check(source, where)
            continue
        if not isinstance(boards, dict) or not boards or not all(isinstance(v, str) and v for v in boards.values()):
            raise SystemExit(f"{where} ({name}): boards must map each board's name to a pattern its recordings' "
                             f"titles match, or be {LISTED!r}.")
        for board, pattern in boards.items():
            try:
                re.compile(pattern)
            except re.error as e:
                raise SystemExit(f"{where} ({name}): boards {board!r}: {pattern!r} isn't a regular expression ({e}).") from e
        platform(name).check(source, where)


# ---- What a recording's title says ---------------------------------------------------------------------

def title_date(title: str) -> str | None:
    """The first date a title gives, as YYYY-MM-DD, or None (pipeline/dates.py)."""
    day = dates.find_date(title)
    return day.isoformat() if day else None


def check_patterns(patterns, boards, where: str, name: str) -> None:
    """A source's patterns: only beside boards = "listed", a board's name to a pattern of its titles."""
    if boards != LISTED:
        raise SystemExit(f"{where} ({name}): patterns go with boards = {LISTED!r}; a source whose boards map each "
                         "board to a pattern has them there.")
    if not isinstance(patterns, dict) or not patterns or not all(isinstance(b, str) and b and isinstance(v, str) and v
                                                                 for b, v in patterns.items()):
        raise SystemExit(f"{where} ({name}): patterns must map a board's name to a pattern its recordings' titles "
                         "match, like { \"Tri-Board Meeting\" = '\\bTri-Board\\b' }.")
    for board, pattern in patterns.items():
        try:
            re.compile(pattern)
        except re.error as e:
            raise SystemExit(f"{where} ({name}): patterns {board!r}: {pattern!r} isn't a regular expression ({e}).") from e


def board_for_title(title: str, boards: dict | str) -> str | None:
    """The board whose pattern the title matches; where several do, the one whose match is longest
    ("School Committee Finance Subcommittee" before "School Committee"). For a source whose boards are
    LISTED, LISTED: the board is found from the meetings listed on the recording's date
    (board_from_listings(), in fetch_recordings.find())."""
    if boards == LISTED:
        return LISTED
    found = []
    for board, pattern in boards.items():
        m = re.search(pattern, title or "", re.I)
        if m:
            found.append((len(m.group(0)), board))
    return max(found)[1] if found else None


def source_board(title: str, source: dict) -> str | None:
    """The board of a recording of the source by its title (board_for_title()): for a source whose boards are LISTED,
    the board of a pattern of its own (patterns) the title matches, else LISTED."""
    if source["boards"] == LISTED and source.get("patterns"):
        return board_for_title(title, source["patterns"]) or LISTED
    return board_for_title(title, source["boards"])


# A source's boards = "listed": every board the town lists, found by name in each recording's title.
LISTED = "listed"
WORD = re.compile(r"[a-z0-9]+")
# Words a board's name can leave out of a title, or a title add, without naming another board ("Joint
# Planning Commission and Development Review Board", titled "Planning Commission and Development Review
# Board").
FILLER = frozenset("of the and a an for on in to at joint".split())
# Words that name a kind of public body: a title with one the board's name hasn't is another body's
# ("City Council Finance Committee", "Joint Meeting of the City Council and School Committee").
KINDS = frozenset("board committee subcommittee commission council authority trustees".split())
# Abbreviations titles use for boards' names.
ABBREVIATIONS = {
    "zba": "zoning board of appeals", "boe": "board of education", "bos": "board of selectmen",
    "bma": "board of mayor and aldermen", "pzc": "planning and zoning commission",
    "cotw": "committee of the whole", "mtg": "meeting",
}


def words(text: str) -> list[str]:
    """A name's or a title's words, lowercased, with abbreviations spelled out, and "&" as "and" (FILLER), which
    joins a name's words ("Wetlands & Watercourses", own_kind())."""
    out = []
    for word in WORD.findall((text or "").lower().replace("&", " and ")):
        out += ABBREVIATIONS.get(word, word).split()
    return out


# Words a title can have before the board's name without naming another place ("South Burlington
# Planning Commission" on a station that carries several towns' meetings): its date and time, and what
# kind of meeting it is. Besides these, only the town's own name, whole, or its initials ("SK").
LEAD = frozenset(("city town village of the and a am pm regular special live meeting reg rescheduled emergency "
                  "annual fall autumn spring summer winter public hearing monday tuesday wednesday thursday friday saturday sunday january february "
                  "march april may june july august september october november december jan feb mar apr jun jul "
                  "aug sep sept oct nov dec").split())
NUMBER = re.compile(r"\d+(st|nd|rd|th|am|pm)?")


def own_lead(lead: list[str], town: list[str]) -> bool:
    """Whether the words before a board's name in a title are only its date, its kind of meeting, and
    the town's own name or initials."""
    def kept(ws):
        return [w for w in ws if w not in LEAD and not NUMBER.fullmatch(w)]
    rest = kept(lead)
    initials = "".join(w[0] for w in town) if len(town) > 1 else None
    # The town's name goes through the same filter as the lead, so the words it shares with LEAD ("the"
    # and "of" in "Manchester-by-the-Sea") don't keep it from matching itself.
    return not rest or rest == kept(town) or rest == [initials]


def stem(word: str) -> str:
    """A word without a plural's "s", so a title's "Ordinances and Administrations" names the
    "Ordinances & Administration Committee" (and "Assessors" "Assessor")."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


STEMMED_KINDS = frozenset(stem(k) for k in KINDS)
# The kinds of body a board's name can end with that a title can leave out, where it names no kind of body
# at all: 1623 Studios titles the City Council's Budget & Finance Committee "Gloucester Budget & Finance
# Meeting".
BARE_KINDS = frozenset("committee commission board".split())


def said(title: list[str], wanted: set[str], town: set[str]) -> set[str]:
    """What a title says besides its date, its kind of meeting (LEAD), FILLER and the town's name: the
    words of a name, stemmed. A word of the name's own that's in LEAD ("Town Meeting") counts."""
    return {stem(w) for w in title if stem(w) in wanted
            or not (w in LEAD or w in FILLER or NUMBER.fullmatch(w) or stem(w) in town)}


def name_score(name: str, title: list[str], town: list[str] = (), exact: bool = False,
               bare: bool = False) -> int | None:
    """How many of the board's name's words the title has, if it has them all (the town's own name
    aside, and a plural's "s"), names no other kind of body, and names no other place before them; else
    None. exact: the title says nothing else (said()). bare: the name's last word, a kind of body
    (BARE_KINDS), left out, where the title names no kind of body, and the title says nothing else
    ("Budget & Finance Meeting" for the "Budget & Finance Committee", not "Planning Meeting" for the
    "Planning & Development Committee"); or its first, where it's a kind of body "on" its subject ("Ordinances and
    Legislation" for the "Committee on Ordinances and Legislation")."""
    wanted = wanted_words(name, town, bare)
    if wanted is None:
        return None
    town_stems = {stem(w) for w in town}
    have = {stem(w) for w in title}
    if not wanted or not wanted <= have or (have & STEMMED_KINDS) - wanted:
        return None
    if not own_kind(title, wanted, list(town)):
        return None
    # A name left without its kind must keep a word of its own, not only words any title has ("Town Board"
    # isn't "Town Meeting").
    if bare and (have & STEMMED_KINDS or wanted <= {stem(w) for w in LEAD}):
        return None
    if (exact or bare) and said(title, wanted, town_stems) != wanted:
        return None
    if not own_lead(title[:next(i for i, w in enumerate(title) if stem(w) in wanted)], list(town)):
        return None
    return len(wanted)


def own_kind(title: list[str], wanted: set[str], town: list[str]) -> bool:
    """Whether each kind of body a board's name has (wanted, stemmed: "committee") is, somewhere in the title, the
    board's own: the title's first word; after a word of its name, the town's name or initials, a kind of meeting
    or a date (LEAD, NUMBER), FILLER and a possessive's "s" aside; after a word joined to one of its name ("Inland
    Wetlands & Watercourses Commission" for the "Inland Wetlands Commission"); or before a word of its name ("Board
    of Health"). Not "School Building Committee Meeting" for the "School Committee": its committee is another
    body's, named by a word of its own. A title can name the board's kind apart from the rest of its name ("School
    Committee: Curriculum & Student Life/COTW Mtg" for the "School Committee of the Whole")."""
    initials = "".join(w[0] for w in town) if len(town) > 1 else None
    town_stems = {stem(w) for w in town}
    skipped = lambda w: w in FILLER or w == "s"

    def near(i: int, step: int) -> int | None:
        """The index of the word before (step -1) or after (step 1) title[i], FILLER and "s" aside."""
        i += step
        while 0 <= i < len(title) and skipped(title[i]):
            i += step
        return i if 0 <= i < len(title) else None

    def named(i: int | None) -> bool:
        if i is None:
            return False
        w = title[i]
        return (stem(w) in wanted or stem(w) in town_stems or w == initials or w in LEAD or bool(NUMBER.fullmatch(w)))

    def own(i: int) -> bool:
        before, after = near(i, -1), near(i, 1)
        if before is None or named(before):
            return True
        # A word joined to the name's: "and" just before it, a word of the name before that.
        if before > 0 and title[before - 1] == "and" and named(near(before - 1, -1)):
            return True
        return after is not None and stem(title[after]) in wanted and stem(title[after]) not in STEMMED_KINDS
    return all(any(own(i) for i, w in enumerate(title) if stem(w) == kind) for kind in wanted & STEMMED_KINDS)


def wanted_words(name: str, town: list[str] = (), bare: bool = False) -> set[str] | None:
    """The words a title must have to name a board (name_score()): its name's, stemmed, without FILLER and the town's
    name. bare: without its kind (name_score()), or None where the name doesn't end with a kind of body, or start with
    one "on" its subject."""
    every = words(name)
    own = [w for w in every if w not in FILLER]
    if bare:
        if len(own) >= 2 and own[-1] in BARE_KINDS:
            own = own[:-1]
        elif len(own) >= 2 and own[0] in BARE_KINDS and every[1:2] == ["on"]:
            own = own[1:]
        else:
            return None
    return {stem(w) for w in own if w not in town}


def short_names(name: str, bodies: list[list[str]]) -> list[str]:
    """The name, and what follows the name of another body it starts with: a committee listed under
    its board's name ("Board of Public Education Finance Committee") is titled by its own ("Finance
    Committee Meeting")."""
    own = words(name)
    return [name] + [" ".join(own[len(b):]) for b in bodies if len(own) > len(b) and own[:len(b)] == b]


def after_bodies(title: str, bodies: list[list[str]], town: list[str], day: str = "",
                 meetings: dict | None = None) -> list[list[str]]:
    """What a title says after a council's name, where that name comes first (after only the town's name,
    the date and the kind of meeting, own_lead()): "Springfield City Council | Public Safety 11/12/26" says
    "Public Safety 11/12/26" after the City Council's name, the council's committee titled under the
    council's. Only a council's (COUNCIL), whose committees are listed by their own names; and not on a day
    the council meets itself, nor where what follows joins another body to it ("City Council and School
    Committee", "City Council & School Committee", a "joint" meeting), nor where the kind of meeting comes
    first ("City Council November 16, 2026 Regular Meeting - Finance Committee Report"): the title is then
    the council's own."""
    # "&" and "+" join bodies; a slash does only between words, not in a date ("11/17/26").
    title_words = words(re.sub(r"[&+]|(?<!\d)/|/(?!\d)", " and ", title or ""))
    meets = {" ".join(words(n)) for m in (meetings or {}).values()
             if m["date"] == day and m.get("status") != "cancelled" for n in [m["body"], *m.get("body_names", [])]}
    out = []
    for body in bodies:
        n = len(body)
        if COUNCIL not in body or " ".join(body) in meets:
            continue
        start = next((i for i in range(len(title_words) - n) if title_words[i:i + n] == body), None)
        if start is None or not own_lead(title_words[:start], town):
            continue
        rest = title_words[start + n:]
        lead = next((i for i, w in enumerate(rest) if not (NUMBER.fullmatch(w) or w in LEAD)), len(rest))
        if (lead == len(rest) or rest[lead] in JOINING or set(rest[:lead]) & (SITTING_KIND | JOINING)
                or "joint" in rest):
            continue
        out.append(rest)
    return out


# The kind of body whose committees a title can name after it: a city or town council's.
COUNCIL = "council"
# A mark between a council's name and a committee's in a title: a dash with a space on either side ("City Council
# -Ad Hoc Committee"), not a hyphen inside a word; an en or em dash, spaced or not; a colon; a pipe.
SEPARATOR = r"\s*(?:\s-+|-+\s|[–—]+|:|\|)\s*"


def council_committees(title: str, day: str, meetings: dict, town: list[str],
                       bodies: list[list[str]]) -> list[tuple[int, str]]:
    """A council committee's meeting titled under the council's name and a mark (SEPARATOR), then the committee's
    name alone: Fall River Government TV's "City Council - Ordinances and Legislation" for the "City Council
    Committee on Ordinances and Legislation". Read on any day, the council's own meeting that day included, but only
    for a council (a body whose name ends "council", not a "Council on Aging"), only among the meetings that day
    listed under the council's name ("City Council ..."), and only where what follows the mark says nothing but that
    name: not another body ("City Council - School Committee"), a joint meeting, or a kind of sitting ("City Council:
    Budget Hearing", "City Council - Regular Meeting"). Scored as scores() scores, the name exact."""
    raw = (title or "").lower()
    scored = []
    for council in bodies:
        if not council or council[-1] != COUNCIL:
            continue
        found = re.search(r"(?<![a-z0-9])" + r"[\W_]+".join(map(re.escape, council)) + SEPARATOR, raw)
        if not found or not own_lead(words(raw[:found.start()]), town):
            continue
        rest = words(raw[found.end():])
        if not rest or rest[0] in JOINING or "joint" in rest or set(rest) & SITTING_KIND:
            continue
        under = {k: m for k, m in meetings.items()
                 if any(len(w) > len(council) and w[:len(council)] == council
                        for w in (words(n) for n in [m["body"], *m.get("body_names", [])]))}
        scored += scores(rest, day, under, town, bodies, exact=True)
    return scored
# Words that, right after a body's name in a title, join another body to it: a joint meeting's.
JOINING = frozenset("and with joint".split())
# Words that, after a body's name (and its date), say the title is that body's own meeting: what the rest
# names is on its agenda ("City Council Meeting: Finance Committee Report").
SITTING_KIND = frozenset("meeting meetings mtg regular reg special rescheduled emergency annual workshop session "
                         "hearing hearings".split())


def board_from_listings(title: str, day: str, meetings: dict, town: str = "") -> str | None:
    """The board of the meeting listed on day whose name the title gives (body or body_names, or what
    follows another listed body's name it starts with), the fullest name first ("School Committee of the
    Whole" before "School Committee"); None if no meeting that day is named, or two boards' are equally.
    town is the town's name, which a board's name can have and its recordings' titles leave out ("Derry
    School Board", "School Board Meeting"). A title that names no kind of body can name a board without
    its last word, if it names nothing else (name_score(), bare): "Gloucester Budget & Finance Meeting"
    for the "City Council Budget & Finance Committee". Where the whole title names no board listed that
    day, what it says after another listed body's name it starts with can (after_bodies()): "Springfield
    City Council | Public Safety Committee 11/17/26" for the "Public Safety Committee", listed by its own
    name. A joint meeting's title, naming another body the town lists besides a board listed that day, is
that board's only where the title joins the two and its listing is the joint meeting, its posted title
joining the other body's name too (joined()): "South
Portland City Council and BoE - Inauguration" for the Board of Education's "City Council & School Board
Inauguration", not for a Board of Education meeting of its own (joint()). Where none of these finds a board, a
joint board listed that day whose members the title names, and nothing else (joint_boards()); else a board named
before the title's colon, its subject after it (subtitled())."""
    title_words, town_words = words(title), words(town)
    bodies = [words(b) for b in {n for m in meetings.values() for n in [m["body"], *m.get("body_names", [])]}]
    # "City Council - Ordinances and Legislation": the council's committee's, even on a day the council meets itself.
    scored = council_committees(title, day, meetings, town_words, bodies)
    if scored:
        return best_of(scored)
    scored = scores(title_words, day, meetings, town_words, bodies)
    if not scored:
        scored = [s for rest in after_bodies(title, bodies, town_words, day, meetings)
                  for s in scores(rest, day, meetings, town_words, bodies)]
    if not scored:
        scored = [s for rest, other in joint(title, bodies)
                  for s in scores(rest, day, meetings, town_words, bodies, naming=other)]
    if not scored:
        scored = joint_boards(title_words, day, meetings, town_words, bodies)
    if not scored:
        scored = subtitled(title, day, meetings, town_words, bodies)
    if not scored:
        return None
    return best_of(scored)


def members(name: str, bodies: list[list[str]]) -> list[list[str]] | None:
    """The bodies a joint board's name is made of: the town's listed bodies found in it, the longest first, each
    where none found already is ("City Council" inside "City Council Committee on Government Operations" is that
    committee's), where they are two or more and the name says "joint" and nothing else but FILLER ("Joint City Council
    Committee on Arts, ... and City Council Committee on Government Operations", as drupal.joint_name() names a
    joint hearing). None for any other name."""
    own = words(name)
    if "joint" not in own:
        return None
    taken, found = [False] * len(own), []
    for body in sorted(bodies, key=len, reverse=True):
        n = len(body)
        if not n or n >= len(own):
            continue
        at = next((i for i in range(len(own) - n + 1) if own[i:i + n] == body and not any(taken[i:i + n])), None)
        if at is not None:
            taken[at:at + n] = [True] * n
            found.append((at, body))
    if len(found) < 2 or any(not t and w not in FILLER for t, w in zip(taken, own, strict=True)):
        return None
    return [body for _, body in sorted(found)]


def joint_boards(title_words: list[str], day: str, meetings: dict, town_words: list[str],
                 bodies: list[list[str]]) -> list[tuple[int, str]]:
    """A joint board listed on day (members()) whose recording's title names each of its members, by its name or
    its own without the name of another body it starts with (short_names()), with or without its kind (name_score(),
    bare), and says nothing else (said()): "Public Safety & Criminal Justice, and Government Operations Joint
    Hearing" for the "Joint City Council Committee on Government Operations and City Council Committee on Public
    Safety and Criminal Justice". A name without its kind only where the title names no kind of body. Scored by how
    many words the members' names have. "Joint" can lead ("Joint Hearing: ...")."""
    town_stems = {stem(w) for w in town_words}
    have = {stem(w) for w in title_words}
    scored, made_of = [], {}
    kinds = have & STEMMED_KINDS
    for m in meetings.values():
        if m["date"] != day or m.get("status") == "cancelled":
            continue
        if m["body"] not in made_of:
            made_of[m["body"]] = members(m["body"], bodies)
        parts = made_of[m["body"]]
        if not parts:
            continue
        options = []
        for part in parts:
            names = short_names(" ".join(part), bodies)
            ways = [(w, False) for n in names if (w := wanted_words(n, town_words))]
            ways += [(w, True) for n in names if (w := wanted_words(n, town_words, bare=True))
                     and not w <= {stem(x) for x in LEAD}]
            options.append([way for way in ways if way[0] <= have])
        for chosen in itertools.product(*options):
            wanted = set().union(*(w for w, _ in chosen))
            if (kinds - wanted) or (kinds and any(bare for _, bare in chosen)):
                continue
            if said(title_words, wanted, town_stems) != wanted:
                continue
            lead = title_words[:next(i for i, w in enumerate(title_words) if stem(w) in wanted)]
            if not own_lead([w for w in lead if w != "joint"], town_words):
                continue
            scored.append((len(wanted), m["body"]))
            break
    return scored


# The colon before a title's subject: not one inside a clock time ("at 10:00am").
SUBTITLE = re.compile(r"(?<!\d):|:(?!\d)")


def subtitled(title: str, day: str, meetings: dict, town_words: list[str],
              bodies: list[list[str]]) -> list[tuple[int, str]]:
    """A board listed on day named before a title's first colon, its name first (own_lead()), followed there by words
    that name no kind of body and join no other body to it: "Ways & Means FY27 Budget: BPHC on May 21, 2026" for the
    "Committee on Ways and Means", "Post-Audit: Government Accountability ..." for the "Committee on Post Audit". What
    follows the colon is the meeting's subject, and must name no kind of body nor say "joint". The board's listing
    that day must say something the title says besides the board's name (shares()): "FY27 Budget", in "City Council
    Committee on Ways and Means Hearing on Dockets #0733-0740, FY27 Budget: Boston Public Health Commission". Scored as
    scores() scores, the name exact."""
    colon = SUBTITLE.search(title or "")
    if not colon:
        return []
    head, tail = words(title[:colon.start()]), words(title[colon.end():])
    # What follows the colon is a subject, not another body ("City Council Meeting: Finance Committee Report").
    if {stem(w) for w in tail} & STEMMED_KINDS or "joint" in tail:
        return []
    scored = []
    for k in range(1, len(head) + 1):
        rest = head[k:]
        if {stem(w) for w in rest} & STEMMED_KINDS or set(head[k - 1:]) & JOINING:
            continue
        scored += scores(head[:k], day, meetings, town_words, bodies, exact=True)
    # The board's listing that day says something the title says besides the board's name: a program titled
    # "School Spotlight: Holiday Concert" isn't the School Committee's meeting.
    return [(score, body) for score, body in scored
            if any(shares(qualifiers(title, [body]), listed_says(m, [body])) for m in meetings.values()
                   if m["date"] == day and m.get("status") != "cancelled" and same_board(m["body"], body))]


def best_of(scored: list[tuple[int, str]]) -> str | None:
    """The board scored highest, or None where two boards are equally."""
    top = max(score for score, _ in scored)
    boards = {body for score, body in scored if score == top}
    first = next(iter(boards))
    return first if all(same_board(first, b) for b in boards) else None


# Words that join two bodies' names in a joint meeting's title: "City Council and BoE", "Council & School Board".
JOINERS = frozenset(("and", "&", "with", "+"))


def joined_words(text: str) -> list[str]:
    """A title's words (words()), with the signs that join two names ("&", "+") kept as words."""
    return [w for token in re.findall(r"[a-z0-9]+|[&+]", (text or "").lower()) for w in ABBREVIATIONS.get(token, token).split()]


def joined(text: str, body: list[str]) -> bool:
    """Whether a title joins the body's name to another's: "and", "&", "with" or "+" next to it, or
    "joint" in it ("City Council and BoE", "Joint Meeting of the City Council ..."); not a name that's only
    there ("City Council Finance Committee", "Board of Education Meeting - City Council Chambers")."""
    tokens = joined_words(text)
    at = contiguous(tokens, body)
    return at is not None and ("joint" in tokens or (at > 0 and tokens[at - 1] in JOINERS)
                               or (at + len(body) < len(tokens) and tokens[at + len(body)] in JOINERS))


def joint(title: str, bodies: list[list[str]]) -> list[tuple[list[str], list[str]]]:
    """A joint meeting's title's words without each other body's name it joins to another's (joined()),
    and that name: "City Council and BoE Inauguration" -> ("and board of education inauguration", "city
    council"), and ("city council and inauguration", "board of education")."""
    title_words, out = words(title), []
    for body in bodies:
        at = contiguous(title_words, body)
        if body and at is not None and joined(title, body):
            out.append((title_words[:at] + title_words[at + len(body):], body))
    return out


def contiguous(text: list[str], part: list[str]) -> int | None:
    """Where the words of part come together in text, or None."""
    return next((i for i in range(len(text) - len(part) + 1) if text[i:i + len(part)] == part), None)


def scores(title_words: list[str], day: str, meetings: dict, town_words: list[str],
           bodies: list[list[str]], naming: list[str] | None = None, exact: bool = False) -> list[tuple[int, str]]:
    """Each board listed on day whose name the title's words give, with how many of its words they have
    (name_score()): by its full name, or else without its kind (bare). naming: only a meeting whose own
    title joins those words to another body's (a joint meeting's, joint(), joined()). exact: the words say nothing
    besides the board's name (name_score(), exact)."""
    scored = []
    for m in meetings.values():
        if m["date"] != day or m.get("status") == "cancelled":
            continue
        if naming and not any(joined(m.get(k) or "", naming) for k in ("posted_title", "title")):
            continue
        names = [short for n in [m["body"], *m.get("body_names", [])] for short in short_names(n, bodies)]
        best = max((s for s in (name_score(n, title_words, town_words, exact=exact) for n in names) if s is not None),
                   default=None)
        if best is None:
            best = max((s for s in (name_score(n, title_words, town_words, bare=True) for n in names)
                        if s is not None), default=None)
        if best is not None:
            scored.append((best, m["body"]))
    return scored


# A town's Town Meeting, whose sessions a [recording_meetings] table makes from their recordings
# (pipeline/recording_meetings.py).
TOWN_MEETING = "Town Meeting"


# Words that say which sitting of a Town Meeting a recording is ("Night 2", "Session 1", "Part 2", "Continued",
# "Adjourned"), or that it's the live stream, besides LEAD's.
SITTING = frozenset("session night day part continued adjourned reconvened stream livestream one two three four "
                    "five first second third".split())


def town_meeting_title(title: str, town: str) -> bool:
    """Whether a title names the town's Town Meeting and nothing else but its date and its session ("Essex
    Fall Town Meeting | November 16, 2026", "LIVE - Essex Fall Town Meeting (Monday, Nov 16, 2026)", "Essex
    Annual Town Meeting Night 2"): not another town's ("Rockport Fall Town Meeting"), nor an event about it
    ("Town Meeting Public Forum", a public hearing on its articles)."""
    title_words = words(title)
    if "hearing" in title_words:
        return False
    return name_score(TOWN_MEETING, [w for w in title_words if w not in SITTING], words(town), exact=True) is not None


def mentions_town_meeting(title: str, town: str) -> bool:
    """Whether a title names the town and has "Town Meeting" in it, for the status's list of recordings not
    matched: not another town's, on a station that carries several."""
    said_ = " ".join(words(title))
    return "town meeting" in said_ and f" {' '.join(words(town))} " in f" {said_} "


def near_a_listed_board(title: str, day: str, meetings: dict, town: str = "") -> str | None:
    """A board listed on day whose name's own words a title has at least two of, and they more than half of what the
    title says (words not its kind, the town's name, LEAD, FILLER, numbers or single letters), where the title names
    no board (board_from_listings()): a recording to report as not matched, though it names no kind of body
    (names_a_body()). Two, as one ("School" of the "School Committee") is in a channel's other programs' titles too;
    more than half, as "Brockton High School Football vs New Bedford" says more than the "High School Building
    Committee". "Labor, Workforce & Economic
    Development" for the "City Council Committee on Labor and Economic Development", a committee titled by a name it
    no longer has. The board, or None. Not matched by it: a person reads the report."""
    town_stems = {stem(w) for w in words(town)}

    def own(text):
        return {stem(w) for w in words(text) if w not in FILLER and w not in LEAD and len(w) > 1
                and not NUMBER.fullmatch(w)} - STEMMED_KINDS - town_stems
    have = own(title)
    for m in meetings.values():
        if m["date"] != day or m.get("status") == "cancelled":
            continue
        for name in [m["body"], *m.get("body_names", [])]:
            shared = own(name) & have
            if len(shared) >= 2 and 2 * len(shared) > len(have):
                return m["body"]
    return None


def names_a_body(title: str) -> bool:
    """Whether a title names a kind of public body: a recording of a meeting, not some other program."""
    return bool(set(words(title)) & KINDS)


PART = re.compile(r"\bpart\s*(\d{1,2}|one|two|three|four|five)\b", re.I)
PART_WORDS = ("one", "two", "three", "four", "five")


def title_part(title: str) -> int | None:
    """Which part of a meeting recorded in several a title says it is ("Part 2"), or None."""
    m = PART.search(title or "")
    if not m:
        return None
    n = m.group(1).lower()
    return PART_WORDS.index(n) + 1 if n in PART_WORDS else int(n)


def hls_stream(master: str, base_url: str) -> str:
    """Of an HLS master playlist's streams, the one to read a meeting's audio from: its audio track, where
    it lists one apart (EXT-X-MEDIA), or a stream with audio only, else the smallest. A master that is
    itself a stream's playlist is read as it is."""
    from urllib.parse import urljoin
    streams, lines = [], [line.strip() for line in master.splitlines()]
    for line in lines:
        if line.startswith("#EXT-X-MEDIA:") and re.search(r"\bTYPE=AUDIO\b", line):
            uri = re.search(r'\bURI="([^"]+)"', line)
            if uri:
                return urljoin(base_url, uri.group(1))
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:"):
            uri = next((u for u in lines[i + 1:] if u and not u.startswith("#")), None)
            bandwidth = re.search(r"\bBANDWIDTH=(\d+)", line)
            codecs = re.search(r'CODECS="([^"]*)"', line)
            if uri:
                audio_only = bool(codecs) and not re.search(r"avc|hvc|hev|vp0?9|av01", codecs.group(1))
                streams.append((not audio_only, int(bandwidth.group(1)) if bandwidth else 0, urljoin(base_url, uri)))
    return min(streams)[2] if streams else base_url


# ---- Matched to meetings -------------------------------------------------------------------------------

def same_board(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def hhmm_minutes(time: str) -> int:
    hours, minutes = time.split(":")
    return int(hours) * 60 + int(minutes)


def sitting(same: list[dict]) -> dict | None:
    """Of a board's meetings one day, the main one if they're one sitting: each listed as ending when the next
    starts (Methuen's City Council of 2026-11-02, a public hearing 18:45 to 19:00 and the regular meeting
    19:00 to 21:00), which a station records as one. The main one is the one listed as running longest. None
    if any is listed without both times, or with a gap or an overlap: meetings listed by their start times
    alone are as often recorded apart."""
    if any(not (m.get("start_time") and m.get("end_time")) for m in same):
        return None
    timed = sorted(same, key=lambda m: m["start_time"])
    if any(a["end_time"] != b["start_time"] for a, b in zip(timed, timed[1:], strict=False)):
        return None
    return max(timed, key=lambda m: (hhmm_minutes(m["end_time"]) - hhmm_minutes(m["start_time"]), m["start_time"]))


# A meeting's kind, where a title gives it: "Special Meeting", "Regular Session", "Reg. Mtg", or the word just
# before the board's name ("Special Board of Education Meeting"). Not "special" alone, which titles use for
# other things ("Special Permit Hearings", "Special Presentation") and boards for their names ("Special
# Education Advisory Council").
KIND_AFTER = r"\s+(?:(?:meeting|session|mtg)\b|<board>)"
BOTH_KINDS = re.compile(r"\b(?:regular|reg\.?|special)\s*(?:&|and|/|\+)\s*(?:regular|reg\.?|special)\b", re.I)
MEETING_KINDS = {"special": re.compile(r"\bspecial" + KIND_AFTER, re.I),
         "regular": re.compile(r"\breg(?:ular|\.)?" + KIND_AFTER, re.I)}


def kind_said(title: str, names: list[str]) -> str | None:
    """The kind of meeting a title gives ("special" or "regular", MEETING_KINDS), with each of names (the
    board's) read as the board; None where it gives neither, or both ("Regular & Special City Council Meeting")."""
    text = " ".join((title or "").split())
    for name in sorted({" ".join(n.split()) for n in names if n and n.strip()}, key=len, reverse=True):
        text = re.sub(r"(?<!\w)" + re.escape(name) + r"(?!\w)", "<board>", text, flags=re.I)
    if BOTH_KINDS.search(text):
        return None
    said = [kind for kind, pattern in MEETING_KINDS.items() if pattern.search(text)]
    return said[0] if len(said) == 1 else None


def by_kind(recording: dict, same: list[dict]) -> dict | None:
    """Of a board's meetings one day, the one of the kind the recording's title gives (kind_said()): the one
    special meeting (its listing's "special", or its title's kind: some readers never set it) where the title says it's special, the
    one meeting not special where it says it's regular. Bristol's Board of Education of 2026-12-02, a special
    meeting and a regular one, a video of each: "12/02/2026 - Special Board of Education Meeting" and
    "12/02/2026 - Regular Board of Education Meeting". None where the title gives no kind, or where no
    meeting, or several, are of it."""
    names = [recording.get("board", "")] + [n for m in same for n in [m["body"], *m.get("body_names", [])]]
    kind = kind_said(recording.get("title") or "", names)
    if not kind:
        return None
    agree = of_kind(kind, same, names)
    return agree[0] if len(agree) == 1 else None


def of_kind(kind: str, same: list[dict], names: list[str]) -> list[dict]:
    """Of a board's meetings one day, those of kind ("special" or "regular"): its listing's "special", or its
    title's kind (kind_said(), with names read as the board's)."""
    return [m for m in same
            if bool(m.get("special") or kind_said(m.get("title") or "", names) == "special") == (kind == "special")]


# Words a meeting's title or a recording's can have without saying which of a board's meetings that day it is:
# its date and time, its kind (by_kind()'s to tell apart), and filler. Not "public" or "hearing", which do.
PLAIN = (LEAD - {"public", "hearing"}) | FILLER | {"meetings"}


def qualifiers(title: str, names: list[str]) -> set[str]:
    """What a title says of its meeting besides the board's name (names' words) and PLAIN's: "caucus" of
    "City Council Caucus", nothing of "City Council Meeting". Stemmed (stem()), so "Hearings" is "Hearing"."""
    board = {stem(w) for name in names for w in words(name)}
    return {stem(w) for w in words(title) if w not in PLAIN and not NUMBER.fullmatch(w)} - board


def overlaps(said: set[str], own: set[str]) -> bool:
    """Whether a title says anything another's says: a word of each the same, or one the start of the other
    ("Exec" and "Executive", "Caucuses" and "Caucus", which stem() leaves apart)."""
    return any(a.startswith(b) or b.startswith(a) for a in said for b in own if min(len(a), len(b)) >= 4)


def by_title(recording: dict, same: list[dict], alone: bool = False) -> dict | None:
    """Of a board's meetings one day, of the kind the recording's title gives where it gives one (by_kind()),
    the one meeting whose title says something of it (qualifiers()), all of which the recording's says. Where
    none does and the recording is its source's only one of the board that day (alone, as in match()), the one
    whose title says nothing of it, if the recording's says nothing any other's does (overlaps()). Somerville's
    City Council of 2026-12-10, a "City Council Caucus" at 18:30 and a "City Council Meeting" at 19:00, both
    regular: "City Council Caucus 12/10/26" is the caucus's; "Regular City Council Meeting - December 10, 2026",
    the one video of the council that day, is the meeting's, as the caucus names what it doesn't. None where
    several meetings are named so (a video of both), or the recording has no title. Not alone, a title naming
    nothing of either may be either's: two videos titled "City Council 12/10/26" aren't both the meeting's."""
    title = recording.get("title") or ""
    if not title.strip():
        return None
    names = [recording.get("board", "")] + [n for m in same for n in [m["body"], *m.get("body_names", [])]]
    kind = kind_said(title, names)
    said = qualifiers(title, names)
    own = [(m, qualifiers(m.get("title") or "", names)) for m in (of_kind(kind, same, names) if kind else same)]
    named = [m for m, q in own if q and q <= said]
    if named:
        return named[0] if len(named) == 1 else None
    if not alone or any(overlaps(said, q) for _, q in own):
        return None
    plain = [m for m, q in own if not q]
    return plain[0] if len(plain) == 1 else None


# A clock time in a title: "at 10:00am", "2:00 pm", "6pm", "3 p.m.".
CLOCK = re.compile(r"(?<![\d:])(\d{1,2})(?::([0-5]\d))?\s*([ap])\.?\s?m\b\.?", re.I)
# A title giving a span of time ("6-8pm", "6pm to 8pm"), or a time that isn't when the meeting starts ("after
# 6:30pm"): no start time.
NOT_START = re.compile(r"\d\s*(?:[ap]\.?\s?m\.?)?\s*(?:-|–|—|to|until)\s*\d|\b(?:after|before|until|till|ends?|ending)\s+\d",
                       re.I)


def clock_times(title: str) -> set[str]:
    """The clock times a title gives, as HH:MM."""
    out = set()
    for hour, minute, half in CLOCK.findall(title or ""):
        h = int(hour)
        if not 1 <= h <= 12:
            continue
        out.add(f"{h % 12 + (12 if half.lower() == 'p' else 0):02d}:{minute or '00'}")
    return out


def at_time(recording: dict, same: list[dict]) -> dict | None:
    """Of a board's meetings one day, the one listed as starting at the one clock time the recording's title gives:
    Boston's Committee on Public Safety and Criminal Justice of 2026-10-26, a hearing at 10:00 and another at 14:00,
    "Public Safety & Criminal Justice on October 26, 2026 at 2:00pm" the second's. None where the title gives no
    time, or several, or a span ("6-8pm") or a time it doesn't start ("after 6:30pm"), or no meeting or several of
    the kind the title gives (by_kind()) start then."""
    title = recording.get("title") or ""
    times = clock_times(title)
    if len(times) != 1 or NOT_START.search(dates.without_dates(title)):
        return None
    then = [m for m in of_said_kind(recording, same) if m.get("start_time") in times]
    return then[0] if len(then) == 1 else None


def by_subject(recording: dict, same: list[dict]) -> dict | None:
    """Of a board's meetings one day, the one meeting whose title (its posted title, where its reader keeps one) says
    everything the recording's says of it (qualifiers()), word for word: "Ways & Means FY27 Budget: Elections" for
    the "Committee on Ways and Means Hearing on Dockets #0733-0740, FY27 Budget: Election Department", not its
    hearing that day on "Age Strong, VETS". None where the recording's title says nothing besides the board's name,
    or more than one meeting's or none says all it does."""
    title = recording.get("title") or ""
    names = [recording.get("board", "")] + [n for m in same for n in [m["body"], *m.get("body_names", [])]]
    # Not a single letter, as "p.m." gives.
    said_ = {w for w in qualifiers(title, names) if len(w) > 1}
    if not said_:
        return None
    covering = [m for m in of_said_kind(recording, same) if said_ <= listed_says(m, names)]
    return covering[0] if len(covering) == 1 else None


def of_said_kind(recording: dict, same: list[dict]) -> list[dict]:
    """Of a board's meetings one day, those of the kind the recording's title gives (kind_said(), of_kind()), or all
    where it gives none."""
    names = [recording.get("board", "")] + [n for m in same for n in [m["body"], *m.get("body_names", [])]]
    kind = kind_said(recording.get("title") or "", names)
    return of_kind(kind, same, names) if kind else same


def listed_says(meeting: dict, names: list[str]) -> set[str]:
    """What a meeting's listing says of it besides the board's name (qualifiers()): its title's words and its posted
    title's, where its reader keeps one."""
    return qualifiers(meeting.get("title") or "", names) | qualifiers(meeting.get("posted_title") or "", names)


def shares(said: set[str], own: set[str]) -> bool:
    """Whether two titles say a word the same (of three letters or more), or one starting the other (overlaps())."""
    return any(len(w) >= 3 for w in said & own) or overlaps(said, own)


def taken_off(meeting: dict) -> bool:
    """Whether the town took the meeting off its own listing ("listed": False, listings.combine()) before its day,
    as its history dates it: a School Committee listed for 18:45 and for 19:00, the first taken down days before.
    Not one taken off on its day or after, or with no date for it: some readers drop a meeting as it leaves a feed,
    while it's held, and calendars drop meetings once they're past."""
    if meeting.get("listed", True):
        return False
    off = [h["at"] for h in meeting.get("history", []) if h.get("field") == "listed" and h.get("new") is False]
    return bool(off) and max(off)[:10] < meeting["date"]


# Words an event page's address has for the page, or for how the meeting is held, rather than which meeting it is
# ("school-committee-agenda", "school_committee_meeting-_minutes_archive", "school-committee-meeting-zoom"): not
# another kind of meeting.
PAGE_WORDS = frozenset(stem(w) for w in "agenda agendas minutes min event events calendar notice notices posting details "
                       "detail view item page packet archive schedule pdf doc docx zoom hybrid remote virtual online "
                       "person revised updated update amended copy draft new with".split())


def address_says(meeting: dict, names: list[str]) -> set[str]:
    """What the address of a meeting's own page on the town's listing (source_url) says of it after the board's name,
    as qualifiers() reads a title: "caucus" of ".../event/school-committee-caucus-for-2027/". Only an address whose
    last part names the board, every word of one of names (its own names), so a portal's page for every meeting
    ("Calendar.aspx?ID=12") says nothing; only the words after the name, so a town's name before it
    ("holyoke-city-council-...") isn't read; and only words of three letters or more, not PAGE_WORDS'."""
    url = meeting.get("source_url") or ""
    last = next((p for p in reversed(urlsplit(url).path.split("/")) if p), "") if "://" in url else ""
    slug = [stem(w) for w in words(re.sub(r"\.[a-z0-9]{2,5}$", "", last, flags=re.I))]
    ends = []
    for name in names:
        own = {stem(w) for w in words(name) if w not in FILLER}
        seen = set()
        for i, w in enumerate(slug):
            seen.add(w)
            if own and own <= seen:
                ends.append(i + 1)
                break
    if not ends:
        return set()
    rest = " ".join(slug[min(ends):])
    return {w for w in qualifiers(rest, names) if len(w) >= 3 and w.isalpha() and w not in PAGE_WORDS}


def names_another(recording: dict, same: list[dict]) -> set[str]:
    """The ids of a board's meetings one day that the town took off its own listing ("listed": False, whenever it
    did) and whose listing names a kind of meeting the recording's title doesn't: its title, posted title or page's
    address (address_says()) says something none of the meetings still listed says, and the recording's title says
    none of it (shares()). Only where the meetings still listed say nothing the recording's title doesn't, so the
    one left isn't named less by the title than the one left out. Somerville's School Committee of 2026-12-07,
    listed for 18:45 at ".../event/school-committee-caucus-for-2027/" and taken off, and for 19:00 at
    ".../event/regular-school-committee-meeting-8/": "School Committee Meeting - December 7, 2026" isn't the
    caucus's. Nothing where no meeting that day is still listed, or the recording has no title."""
    title = recording.get("title") or ""
    listed = [m for m in same if m.get("listed", True)]
    if not title.strip() or not listed:
        return set()
    names = [recording.get("board", "")] + [n for m in same for n in [m["body"], *m.get("body_names", [])]]
    said = qualifiers(title, names)
    still_say = set().union(*(listed_says(m, names) | address_says(m, names) for m in listed))
    if any(not shares(said, {w}) for w in still_say if len(w) >= 3):
        return set()
    out = set()
    for m in same:
        if m.get("listed", True):
            continue
        own = {w for w in listed_says(m, names) | address_says(m, names) if len(w) >= 3} - still_say
        if own and not shares(said, own) and not overlaps(own, still_say):
            out.add(m["id"])
    return out


def told_apart(recording: dict, same: list[dict], alone: bool) -> dict | None:
    """Of a board's meetings one day, the recording's (match()): the main one of their sitting, if alone; else the
    one of the kind its title gives; else the one its title names; else the one at the time its title gives; else
    the one whose title says all its title says."""
    return (alone and sitting(same) or by_kind(recording, same) or by_title(recording, same, alone)
            or at_time(recording, same) or by_subject(recording, same))


def match(recording: dict, meetings: dict, moved: dict | None = None, alone: bool = False) -> tuple[str | None, str]:
    """The id of the recording's meeting, or None, and why: the meeting whose listing the platform names
    ("listing", a CivicClerk event's record), else the board's one meeting that day that wasn't cancelled.
    Where the board has several that day, the main one of their sitting (sitting()), if alone: the recording
    is its source's only one of the board that day (its parts counted as one), so it isn't one of a recording
    each; else the one of the kind its title gives, special or regular (by_kind()); else the one its title
    names (by_title()); else the one starting at the time its title gives (at_time()); else the one whose title says
    all its title says (by_subject()); else, if alone, of those the town didn't take off its listing before their
    day (taken_off()), where it took some off, the one, or the one these tell apart; else, if alone, of those whose
    listing, taken off, doesn't name another kind of meeting than its title (names_another()), the same."""
    listing = recording.get("listing")
    if listing:
        found = meetings.get((moved or {}).get(listing, listing))
        if found and found.get("status") != "cancelled":
            return found["id"], "matched"
    if not recording.get("date"):
        return None, "no date"
    same = [m for m in meetings.values() if m["date"] == recording["date"]
            and any(same_board(name, recording["board"]) for name in [m["body"], *m.get("body_names", [])])
            and m.get("status") != "cancelled"]
    if len(same) == 1:
        return same[0]["id"], "matched"
    main = told_apart(recording, same, alone) if len(same) > 1 else None
    if not main and alone and len(same) > 1:
        # The source's one recording of the board that day isn't of a meeting the town took off its own listing
        # before its day, where another is still listed (taken_off()). Only once nothing else tells them apart: a
        # title naming it ("Special", "5:00 PM") still says which it is. Not where the source has several: one
        # may be another's (a "School Building Committee" video read as the School Committee's).
        still = [m for m in same if not taken_off(m)]
        if still and len(still) < len(same):
            main = still[0] if len(still) == 1 else told_apart(recording, still, alone)
    if not main and alone and len(same) > 1:
        # Nor of one the town took off its listing (on its day or after, too) whose listing names another kind of
        # meeting than the recording's title (names_another()): a "caucus" listed and taken off, beside the
        # meeting still listed, for "School Committee Meeting - December 7, 2026".
        other = names_another(recording, same)
        still = [m for m in same if m["id"] not in other]
        if other and still:
            main = still[0] if len(still) == 1 else told_apart(recording, still, alone)
    if main:
        return main["id"], "matched"
    return None, "no meeting listed" if not same else f"{len(same)} meetings that day"


# ---- Kept in data/meetings/recordings.json ---------------------------------------------------------

def path(data_dir: Path) -> Path:
    return data_dir / "meetings" / FILE


def load(data_dir: Path) -> dict:
    return data_format.load("recordings", path(data_dir), {})


def save(data_dir: Path, store: dict) -> None:
    """Save the town's recordings. A transcript made by a model keeps the model's name, not the tokens it took
    (one saved before had them, as "usage", and loses them)."""
    for recording in store.values():
        if isinstance(recording.get("transcript"), dict):
            recording["transcript"].pop("usage", None)
    data_format.save("recordings", path(data_dir), store)


# A recording that failed to be read or transcribed this many times is left (pipeline/fetch_recordings.py).
MAX_TRIES = 2
# A recording shorter than this is a clip or a placeholder, not a meeting.
MIN_SECONDS = 120


def usable(recording: dict) -> bool:
    return (recording.get("tries", 0) < MAX_TRIES
            and (recording.get("seconds") or MIN_SECONDS) >= MIN_SECONDS)


def reads_transcript(name: str) -> bool:
    """Whether a platform's transcript is read (a Zoom recording's captions) rather than made from its audio:
    its module's READS_TRANSCRIPT."""
    return name in PLATFORMS and getattr(platform(name), "READS_TRANSCRIPT", False)


def chosen(group: list[dict]) -> list[dict]:
    """Of one meeting's recordings, those its transcript is made from: the one it was transcribed from, or
    else its first one found that can be read, one whose transcript is read (reads_transcript()) before one
    whose transcript is made, and not a backup platform's (BACKUP) unless no other has it; and where that's
    one part of several ("Part 2"), every part from the same source, in order. One its platform has had no
    audio for yet (not_ready_since: a live stream yet to run, or deleted before it did) comes after one it
    has, so a stream scheduled and never used doesn't keep its meeting's upload waiting; and so do the parts
    of a source one of whose parts has none."""
    waiting = {r.get("source") for r in group if "not_ready_since" in r and r.get("part")}
    group = sorted(group, key=lambda r: ("not_ready_since" in r or bool(r.get("part")) and r.get("source") in waiting,
                                         r.get("found_at", ""), r["id"]))
    readable = [r for r in group if r.get("transcript") or usable(r)]
    # The one transcribed for this meeting first: one matched to it again later (its title renamed) after it.
    done = sorted((r for r in readable if r.get("transcript")),
                  key=lambda r: (r.get("matched_at") or r.get("found_at", ""), r["id"]))
    own = sorted((r for r in readable if r["platform"] not in BACKUP), key=lambda r: not reads_transcript(r["platform"]))
    first = (done or own or readable or [None])[0]
    if first is None:
        return []
    if not first.get("part"):
        return [first]
    parts = [r for r in readable if r.get("source") == first.get("source") and r.get("part")]
    return sorted(parts, key=lambda r: (r["part"], r["id"]))


def fits(recording: dict, meeting: dict | None) -> bool:
    """Whether a matched recording still names its meeting: one matched through its listing (the platform's,
    or a session made from it) always does; one matched by its board and date, while its title still gives
    them. A meeting no longer listed is left to the matching that follows; a recording that gives no day or
    board (every one the find step keeps gives both) has nothing to say otherwise."""
    if meeting is None or recording.get("listing") or not (recording.get("date") and recording.get("board")):
        return True
    return recording.get("date") == meeting["date"] and any(
        same_board(name, recording.get("board", "")) for name in [meeting["body"], *meeting.get("body_names", [])])


def rematched(recording: dict, meeting: dict, meetings: dict, moved: dict | None = None,
              alone: bool = False) -> dict | None:
    """The meeting a recording that no longer fits the one it was matched to (fits()) goes to: another, where
    matching it again by what its title gives now finds one; none, where its title gives another day; else
    the same (a board's name that no longer reads as the meeting's, an alias dropped, keeps the match)."""
    again, _ = match({k: v for k, v in recording.items() if k != "meeting"}, meetings, moved, alone=alone)
    if again and again != meeting["id"]:
        return meetings[again]
    if recording.get("date") != meeting["date"]:
        return None
    return meeting


def rematch(recording: dict, meeting_id: str | None, stamp: str) -> None:
    """Match a recording to another meeting (or none), matched again (rematched()). A transcript it has goes
    with it, as a new document of the meeting it goes to (rematched_to, transcript_doc()), so the meeting it
    leaves loses the summary made from it and the one it goes to has one made for it."""
    recording["meeting"] = meeting_id
    if meeting_id:
        recording["matched_at"] = stamp
    else:
        recording.pop("matched_at", None)
    if recording.get("transcript"):
        if meeting_id:
            recording["rematched_to"] = meeting_id
        else:
            recording.pop("rematched_to", None)


def by_meeting(store: dict, meetings: dict, moved: dict | None = None) -> dict[str, list[dict]]:
    """The store's recordings matched to each meeting, by its id."""
    out = {}
    for recording in store.values():
        meeting = meetings.get((moved or {}).get(recording.get("meeting"), recording.get("meeting")))
        if meeting:
            out.setdefault(meeting["id"], []).append(recording)
    return out


def transcript_doc(parts: list[dict]) -> dict:
    """A meeting's transcript, from its recordings' (one, or each part's), as its agendas and minutes are
    listed: a recording whose part comes later makes it a new document."""
    first, ts = parts[0], [r["transcript"] for r in parts]
    sha = ts[0]["sha256"] if len(ts) == 1 else hashlib.sha256(" ".join(t["sha256"] for t in ts).encode()).hexdigest()
    moved_to = sorted({r["rematched_to"] for r in parts if r.get("rematched_to")})
    if moved_to:
        # Transcribed while matched to another meeting (rematch()): its summary was made with that meeting's
        # title, date, and members, so for this one it's a new document, summarized again, not that summary.
        sha = hashlib.sha256(" ".join([sha, *moved_to]).encode()).hexdigest()
    return {"id": first["id"], "title": first.get("title"), "source_url": first.get("url"),
            "file": ts[0]["file"], "sha256": sha, "bytes": sum(t["bytes"] for t in ts),
            # The transcript file's own sha256, for a recording in one part: the document as the town's archive lists
            # it (sha256 above is the summary's, and differs for a recording matched to another meeting since).
            **({"transcript_sha256": ts[0]["sha256"]} if len(ts) == 1 else {}),
            "fetched_at": max(t["transcribed_at"] for t in ts), "seconds": sum(t.get("seconds") or 0 for t in ts),
            "platform": first["platform"],
            **({"parts": [{"file": t["file"], "title": r.get("title"), "url": r.get("url"), "part": r.get("part")}
                           for r, t in zip(parts, ts, strict=True)]}
               if len(parts) > 1 else {})}


def linked_keys(meeting: dict) -> set[tuple]:
    """The recordings a meeting's own listing links, as keys shared with the recordings that are them
    (recording_keys()): a Zoom share by its address's path, a YouTube video by its id and start."""
    keys = set()
    if meeting.get("zoom_url"):
        keys.add(("zoom", urlsplit(meeting["zoom_url"]).path))
    if meeting.get("video_id"):
        keys.add(("youtube", meeting["video_id"], meeting.get("video_start") or 0))
    return keys


def recording_keys(recording: dict) -> set[tuple]:
    if recording.get("platform") == "zoom" and recording.get("url"):
        return {("zoom", urlsplit(recording["url"]).path)}
    if recording.get("platform") == "youtube" and recording.get("video_id"):
        return {("youtube", recording["video_id"], recording.get("video_start") or 0)}
    return set()


def recorded_with(meetings: dict, store: dict, moved: dict | None = None) -> dict[str, str]:
    """Each meeting with no recording of its own whose listing links a recording matched to another meeting
    of the same day (a council's committees, which met as the council did that night and link its
    recording), by id, and that meeting's id. The recording is transcribed and summarized once, for the
    meeting it's matched to; the other's page says it was recorded with that one, and it isn't counted as
    unrecorded (pipeline/recording_line.py, coverage.py, recording_share.py)."""
    grouped = by_meeting(store, meetings, moved)
    matched = {}
    for meeting_id, group in grouped.items():
        for r in group:
            for key in recording_keys(r):
                matched.setdefault(key, meeting_id)
    from pipeline.absences import NOT_HELD
    out = {}
    for m in meetings.values():
        # Its own recording, or not held (cancelled, postponed, rescheduled): not recorded with another.
        if m["id"] in grouped or m.get("status") in NOT_HELD:
            continue
        for key in sorted(linked_keys(m)):
            other = matched.get(key)
            if other and other != m["id"] and meetings[other]["date"] == m["date"]:
                out[m["id"]] = other
                break
    return out


def attach(meetings: dict, data_dir: Path, moved: dict | None = None) -> None:
    """Give each meeting its recordings ("recordings": each one matched to it, for its page to link)
    and its transcript ("transcripts", as its documents are listed, once every part is transcribed),
    from data/meetings/recordings.json; and a meeting recorded with another, that one's id ("recorded_with",
    recorded_with()). moved maps a record's id to the meeting it was put together into
    (listings.combined())."""
    store = load(data_dir)
    for meeting_id, other in recorded_with(meetings, store, moved).items():
        meetings[meeting_id]["recorded_with"] = other
    for meeting_id, group in by_meeting(store, meetings, moved).items():
        meeting = meetings[meeting_id]
        meeting["recordings"] = [{k: r[k] for k in ("id", "platform", "title", "url", "seconds", "part") if r.get(k)}
                                 for r in sorted(group, key=lambda r: (r.get("part") or 0, r.get("found_at", "")))]
        parts = chosen(group)
        if parts and all(r.get("transcript") for r in parts):
            meeting["transcripts"] = [transcript_doc(parts)]
