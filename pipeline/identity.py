"""Which meeting each listing is, decided once and kept: a meeting's identity.

A meeting is a board's meeting on a day. Whichever sources list it (a city calendar, an Agenda
Center, CivicClerk, a school district's page, Drive folders or portal, an Archive Center, a
calendar feed, a page of dates), its listings are matched by what they say about it, the same
way for every source, never by which source listed it first:

  board  the listing's board, after the town's board mapping ([meetings.aliases] and the
         sources' own `bodies`), compared in a normal form (board_key): case, punctuation and
         "&"/"and" aside, without "the", the town's name in front ("Waltham School Committee"),
         plurals ("Historic Districts Commission"), or "Sub Committee" written apart. A joint
         meeting's board is every board it names (joint_boards): "School Committee and City
         Council Joint Meeting", posted under the City Council, and "Joint Meeting - City
         Council" on the school district's page are one meeting of both. A listing that says only
         that it's a joint meeting ("Joint Meeting", on a board's own page, which names no other
         board) is the joint meeting's that day naming its board, where the town's listings that day
         name one such joint meeting, two or more boards' (unnamed_joint): Fall River's City
         Council page lists its "Joint Meeting" of December 8, and its calendar the "Joint Meeting
         of the City Council and School Committee". Decided from the listings themselves, so it's
         the same whichever is found first; one placed before the other was found moves to the
         joint meeting's board, and is joined as any meeting moved to a board is (join_moved).
  kind   the words of its title, beyond its boards' names, that tell one meeting of a board
         from another on a day (listing_kind): special, hearing, workshop, executive, joint,
         committee, subcommittee, walk; and a Drive file's own variant ("Governance Workshop").
  time   its start time, where it gives one; and for one that doesn't (an Agenda Center's listing),
         the time its agenda gives, from the agenda's summary (agenda_times).

The listings of one board on one day are put into meetings by these rules, in this order:

  1. Listings that give the same start time are one meeting. A listing without a time whose agenda
     gives one joins the meeting that starts then, if one meeting of the board that day does: Derry's
     calendar lists the Conservation Commission's 7 PM meeting, and its Agenda Center that meeting
     and a site walk, neither with a time, but their agendas say 7 PM and 3 PM. Where no meeting
     starts then, the listing is placed by the rules below, as one without a time: an agenda and a
     calendar can give one meeting's time half an hour apart.
  2. A listing without a time joins the meeting with a listing of its own kind, if one meeting
     of the board that day has one.
  3. Otherwise it joins the only meeting of the board that day that it could be: one whose
     listings' kinds differ from its own only in saying it's special or a hearing (SAME_MEETING),
     with no listing from the same source. A calendar's "Conservation Commission Meeting" and an
     Agenda Center's "Conservation Commission Special Meeting Agenda" name one meeting
     differently; but one source's two listings of different kinds are two meetings (Lowell's
     Agenda Center posts a School Committee meeting and a special meeting for one day), and a
     site walk, a workshop, an executive session, a committee's meeting or a Drive file's own
     variant is a meeting of its own.
  4. Otherwise, if the board has two or more meetings that day that it could be (two of its
     kind, or by rule 3 several listed elsewhere), it's shown on its own, and its page says it
     couldn't be told which it is (unplaced); a meeting already identified that way becomes so
     when the second meeting it could be is found. If it could be none of them, it's a meeting of
     its own.
  5. Across boards: a meeting only calendars list (a city calendar, a district's feed or page of
     dates, a Drive reader's entry from the district's schedule), with no documents, joins the one
     meeting that day, from another source, with documents, of a board its name names another
     way (named_apart): the same words that tell a board from others, and the same kind of body.
     Gloucester's district schedule lists its "School Committee Building & Finance Subcommittee",
     and the city calendar, having renamed it, posts that meeting's agenda as the "Gloucester
     Schools Building & Finance Subcommittee"; Beverly's calendar lists the "Financial Forecast
     Committee" at 6:30 PM, and its Agenda Center the "Financial Forecasting Committee" with the
     agenda. The meeting is kept under the board of the one identified first, with the other's
     board as also_boards, so the next run places either's listings with it. A time both give
     must agree; where it could be two meetings, it's left apart, and document_gaps lists the
     pair for a person.
  6. Across boards, by their agendas: two meetings that day, from no source in common, of boards
     of the same kind of body that start at the same time (their listings', or their agendas'),
     whose agendas list the same items (same_agenda: their summaries' items, AGENDA_MATCH of them
     alike, MIN_ITEMS or more alike, so a short agenda of items any meeting has, public comment and
     a report, doesn't make two meetings one), are one meeting whose agenda each source posted,
     where neither could be another meeting that way, and neither is already two boards' meeting
     (rule 5's or this rule's), so a third listing found later stays apart as it would have had all
     three been found at once. Gloucester's district posts its "School Committee
     Building & Finance Subcommittee" agenda to its Drive, and the city calendar the same
     meeting's agenda as the "Gloucester Public Schools B&F Subcommittee": names rule 5 can't tell
     are one board's, and both with documents. It's kept as rule 5 keeps a meeting. The items
     are read only for the meetings that could be one this way (AgendaItems), and an agenda's
     summary is made after its listing is placed, so two meetings identified apart are joined on
     the run after both agendas are summarized, the address of the one identified later leading
     to the other's.

The decision is kept in data/meetings/identities.json, written with the meetings
(save_store in pipeline/meeting_store.py), and never made again: a listing found the next
day joins the meeting it matches, and one already placed stays where it is. But an agenda's
summary is made after its listing is placed: a meeting none of whose listings gives a time, whose
agenda's time is found to be that of the board's only other meeting that day, is that meeting
(rule 1, join_at_agenda_time); and two meetings identified apart are one when rule 5 finds them one
board's under two names (join_listed_elsewhere), or rule 6 finds they have one agenda (join_same_agenda). The one identified first keeps its address, and the other's leads
to it, as below. Each meeting is kept under its id, which is its page's address, fixed when it's
first identified:

  - the date and the board, as the page shows it: 2026-10-07-school-committee;
  - for a board's second meeting that day (one already has the address), its start time,
    2026-10-06-planning-commission-1915, or without one the next free number, -2, -3, in the
    order the meetings were first recorded.

So a meeting's address doesn't depend on which source listed it, nor change when another
source lists it later. The meetings already published when this file was first written kept
their addresses (the address of their first recorded listing); every other address a
meeting's listings had (`addresses`) leads to the meeting's page: a permanent redirect from the
network's Worker, and a page that sends readers on (moved.html) on any other host
(build_site.REDIRECTS_FILE). A new town's meetings have their own addresses from its first run.

A board is shown under its name as first recorded (known_boards), whichever of its names a
meeting's listings give, so it has one page; a page another of its names had leads there.

When a listing changes after it's placed:

  - its time, place, title or status: it stays in its meeting; the page shows the change in
    its history.
  - its date or board (a meeting moved to another day): when every listing of the meeting
    moves, the meeting moves with them and keeps its address (as a meeting listed in one
    place always has), unless they moved to another board, which already has a meeting that
    day that its listings would have joined had they been recorded so (join_moved): then the
    two are one, and the address of the one identified later leads to the other's. A meeting
    moved only to another day keeps its address beside the board's meetings there, unless none of its
    listings gives a time and the board's meeting there is the one its listings would have joined had they
    been recorded so, with no listing from a source of theirs: minutes an Archive Center first dated
    the 16th, and then, retitled, the 10th, are the 10th's meeting's (join_moved), which keeps its address, and
    the moved meeting's leads there (so a meeting found later on the 16th takes the next free address, -2).
    One source's two listings of a board that day stay two meetings, and so does a meeting kept for two boards'
    names. An Agenda Center's listing
    first filed under its category's board (the City Council's), and then under the council's
    committee its title names, joins the calendar's listing of the committee's meeting that
    way. When only some listings move, those leave the meeting and are placed again on their
    new day, by the rules above, and the meeting stays with the listings that didn't move.
  - a listing given a new id by its source, keeping its own address (a district's Drive
    meeting taken over by the city calendar): it goes back to the meeting at that address.
  - a listing its source made another board's, while that board still has listings of its own
    (Beverly's school district edited its Curriculum, Instruction and Student Life Subcommittee's
    calendar events into the Finance and Facilities Subcommittee's, and posted new events for the
    Curriculum subcommittee, whose meetings then took addresses ending -2): an address names the
    board it was made for (give_back()). Where that board has one meeting that day, that meeting
    takes the address back as its page, and its own address leads there; the moved meeting gets an
    address of its own, for the board its listings now name. Where that board has no meeting that
    day, or several, the moved meeting gets its own address, and the old one leads to it. A board
    renamed (its listings all under its new name: a town's board mapping changed) isn't this: its
    meetings keep their addresses. The move is known when it's found (its listings' board isn't
    the one the meeting is kept for), or later, from a listing's history: its title named that
    board, and now names the one it's kept for.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from pipeline.files import write_atomic
from pipeline.meeting_names import abbreviated, abbreviations, distinct_words, words

LEDGER = "identities.json"

# Words in a listing's title that make it a different meeting of the board than one without them:
# its Grant Committee, a subcommittee, a special meeting, a hearing.
KIND_WORDS = {"committee", "subcommittee", "workshop", "hearing", "special", "joint", "executive", "walk"}
# Kinds that tell nothing apart: a listing that says its meeting is special or has a hearing, where
# another source's listing doesn't, can be the same meeting (rule 3).
SAME_MEETING = {"special", "hearing"}
PLURALS = {"committees": "committee", "subcommittees": "subcommittee", "hearings": "hearing", "workshops": "workshop"}
# Words a Drive file's variant can have that say nothing of which meeting it is.
PLAIN_VARIANT = {"meeting", "mtg", "regular", "agenda", "minutes", "and", "the", "of", "a"}
# Sources that list a meeting's date (and maybe its time) with no documents of their own: a city calendar, a
# district's calendar feed, a page of dates. A Drive reader's entry from the district's schedule
# (from_schedule) is one too.
CALENDARS = ("calendar", "ical", "schedule")
# The words a board's name ends with that say what kind of body it is: "... Subcommittee" isn't "... Board".
BODY_KINDS = {"committee", "subcommittee", "board", "commission", "council", "authority", "trust", "department",
              "commissioner", "association", "task", "force"}
# A start time as an agenda's summary gives it (pipeline/summarize.py), as build_site.from_agenda reads it.
HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
# Rule 6: two agendas are one meeting's where both list MIN_ITEMS items or more alike, and of the items either lists,
# AGENDA_MATCH or more (as a share) both list, compared in a normal form (meeting_names.words). Five: a summary leaves
# out the call to order, roll call, minutes and adjournment (pipeline/summarize.py), but an agenda of a few items can
# still be the public comment, a report and other business any meeting has.
MIN_ITEMS = 5
AGENDA_MATCH = 0.8


def first_recorded(m: dict) -> tuple:
    """The order listings were recorded in: by first_seen, then (first seen in the same run) by id in
    number order, agendacenter-999 before agendacenter-1000, whatever order the store lists them in."""
    return m.get("first_seen", ""), tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", m["id"]))


def source(m: dict) -> str:
    return m.get("source", "calendar")


def _singular(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w


def board_key(body: str, town: str = "") -> str:
    """A board's name in the form compared: 'Waltham Historical Commission' (in Waltham) and
    'Historical Commission' -> 'historical commission'; 'City Council Finance Sub Committee' ->
    'city council finance subcommittee'; 'Board of Assessor' and 'Board of Assessors' -> 'board of assessor'."""
    text = words(body)
    prefix = words(town) if town.strip() else None
    if prefix and text.startswith(prefix) and len(text) > len(prefix):
        text = text[len(prefix) - 1:]
    text = text.replace(" sub committee ", " subcommittee ")
    return " ".join(_singular(w) for w in text.split() if w != "the")


def _key_text(text: str, town: str) -> str:
    return f" {board_key(text, town)} "


def joint_boards(m: dict, known: dict[str, str], town: str = "") -> list[str]:
    """The boards a joint meeting's listing names, as board keys, or [] for one board's meeting.
    A listing is a joint meeting's when its title says "joint" and names another of the town's boards,
    unless the town's board mapping already gave it a joint board of its own (known: every board key recorded, to its name). 'School Committee and City
    Council Joint Meeting', for the City Council -> ['city council', 'school committee']. A board is
    named in full or by its letters: 'Joint BMA and BOSC Meeting', for the Board of School Committee ->
    ['board of mayor and alderman', 'board of school committee']."""
    title = m.get("posted_title") or m.get("title") or ""
    own = board_key(m["body"], town)
    # A board the town's mapping already names as a joint one ("Joint City Council and School
    # Committee") is that board.
    if " joint " in f" {own} " or " joint " not in words(title):
        return []
    haystack = _key_text(title, town)
    # A board named by its letters: "Joint BMA and BOSC Meeting" (meeting_names.abbreviations).
    letters = abbreviated(title)
    found = {k for k in known if " joint " not in f" {k} "
             and (f" {k} " in haystack or abbreviations(known[k]) & letters)} | {own}
    # "City Council" inside "City Council Finance Committee" is the committee's name, not a second board.
    found = {k for k in found if not any(k != o and f" {k} " in f" {o} " for o in found)}
    return sorted(found) if len(found) >= 2 else []


def says_only_joint(x: Listing) -> bool:
    """Whether a listing, of one board, says it's a joint meeting and names no other body: its kind (listing_kind) is
    "joint", with "special" at most, and its title, beyond its board's name, has no word for a kind of body (BODY_KINDS).
    "Joint Meeting", and its reposts ("Joint Meeting - Revised", "Joint Meeting Cancelled", "Joint Meeting
    (Remote)"); not "Joint Committee on Ordinances" or "Joint Meeting with the Somerset Board of Selectmen", which
    name a body, known to the town or not."""
    if len(x.boards) != 1 or "joint" not in x.kind or not x.kind <= {"joint", "special"}:
        return False
    title = x.record.get("posted_title") or x.record.get("title") or ""
    rest = {PLURALS.get(w, w) for w in words(title).split()} - set(words(x.record["body"]).split())
    return not rest & BODY_KINDS


def unnamed_joint(listings: list[Listing]) -> list[tuple[Listing, str]]:
    """Give each listing that says only that it's a joint meeting (says_only_joint), of one board, the boards of the
    one joint meeting that day the town's listings name with its board (two or more boards'), where a time both give
    agrees; where they name none, or two, or its time is another's, it stays its board's. listings: every listing the
    store has, read before any is changed, so it's the same whichever was found first. Returns each listing given
    another board, with the board it had (for update()'s log)."""
    moved = []
    joints: dict[tuple[str, str], dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for x in listings:
        if len(x.boards) > 1:
            for b in x.boards:
                joints[(x.date, b)][x.board].add(x.time)
    for x in [x for x in listings if says_only_joint(x)]:
        found = joints.get((x.date, x.board), {})
        if len(found) != 1:
            continue
        board, times = next(iter(found.items()))
        if x.time and x.time not in times and times - {None}:
            continue
        moved.append((x, x.board))
        x.board, x.boards = board, board.split(" + ")
        # Its "joint" is said by its boards now, as a joint listing's is (listing_kind).
        x.kind = x.kind - {"joint"}
    return moved


def listing_kind(m: dict, board_words: set[str] | None = None) -> frozenset[str]:
    """The words of a listing's title, beyond its boards' names, that say what kind of meeting of
    the board it is. 'Council on Aging Grant Committee Meeting Agenda (PDF)' for the Council on Aging
    -> {'committee'}; 'Board of Commissioners Meeting' for the Malden Housing Authority -> {}. A
    Drive file's variant ('Governance Workshop') counts as its title, and words of it that say no
    kind ('Governance') make a kind of their own."""
    title = m.get("posted_title") or m.get("title") or ""
    normal = lambda text: {PLURALS.get(w, w) for w in words(text).split()}
    board = board_words if board_words is not None else normal(m["body"])
    variant = m.get("variant") or ""
    found = (normal(f"{title} {variant}") - board) & KIND_WORDS
    rest = normal(variant) - board - KIND_WORDS - PLAIN_VARIANT
    if rest:
        found.add("variant " + " ".join(sorted(rest)))
    return frozenset(found | ({"special"} if m.get("special") else set()))


def agenda_times(store: dict, data_dir: Path, records=None) -> dict[str, str]:
    """The start time each listing without one of its own has from its agenda, by listing id: the time
    the summary of its latest agenda gives (summaries/<sha256>.json), as the meeting's page shows it.
    A listing whose agenda has no summary, or one that gives no time, has none. records: a summary run's
    summarize.Records, which reads each summary once; without it, they're read from their files."""
    # Imported here: pipeline.summarize reads the meetings through pipeline.listings, which uses this module.
    from pipeline import summarize
    times = {}
    for i, m in store.items():
        if m.get("start_time") or not m.get("agendas"):
            continue
        summary = summarize.cached(data_dir, m["agendas"][-1]["sha256"], "agenda", current=False, records=records) or {}
        if HHMM.fullmatch(summary.get("start_time") or ""):
            times[i] = summary["start_time"]
    return times


class AgendaItems:
    """The items each listing's latest agenda lists, from its summary (summaries/<sha256>.json), by listing id, in a
    normal form (agenda_items), or None where it has no agenda, no summary, or fewer than MIN_ITEMS items. Read when
    asked (rule 6 asks only of meetings that could be one), each once. records: a summary run's summarize.Records."""

    def __init__(self, store: dict, data_dir: Path, records=None):
        self.store, self.data_dir, self.records = store, data_dir, records
        self.read: dict[str, frozenset[str] | None] = {}

    def __call__(self, listing_id: str) -> frozenset[str] | None:
        if listing_id not in self.read:
            self.read[listing_id] = self._items(self.store.get(listing_id) or {})
        return self.read[listing_id]

    def _items(self, m: dict) -> frozenset[str] | None:
        if not m.get("agendas"):
            return None
        from pipeline import summarize
        summary = summarize.cached(self.data_dir, m["agendas"][-1]["sha256"], "agenda", current=False,
                                   records=self.records) or {}
        return agenda_items(summary.get("items"))


def agenda_items(items) -> frozenset[str] | None:
    """An agenda summary's items in the form compared (meeting_names.words), or None for fewer than MIN_ITEMS."""
    found = frozenset(w for i in items or [] if isinstance(i, str) and (w := words(i).strip()))
    return found if len(found) >= MIN_ITEMS else None


def same_agenda(a: frozenset[str] | None, b: frozenset[str] | None) -> bool:
    """Whether two agendas' items (agenda_items) are one agenda's: AGENDA_MATCH of the items either lists, both list."""
    return bool(a and b) and len(a & b) >= MIN_ITEMS and len(a & b) / len(a | b) >= AGENDA_MATCH


class Listing:
    """What a record says about which meeting it is. agenda_time: the start time its agenda gives
    (agenda_times), used only when the record gives none."""

    def __init__(self, m: dict, known: dict[str, str], town: str, agenda_time: str | None = None):
        self.record = m
        self.id = m["id"]
        self.date = m["date"]
        self.time = m.get("start_time") or None
        self.agenda_time = None if self.time else agenda_time
        self.source = source(m)
        self.order = first_recorded(m)
        joint = joint_boards(m, known, town)
        self.boards = joint or [board_key(m["body"], town)]
        self.board = " + ".join(self.boards)
        names = [known.get(k, k) for k in self.boards]
        board_words = {w for name in [m["body"], *names] for w in words(name).split()} | ({"joint"} if joint else set())
        self.kind = listing_kind(m, {PLURALS.get(w, w) for w in board_words})
        self.documented = bool(m.get("agendas") or m.get("minutes"))
        self.dates_only = not self.documented and (self.source in CALENDARS or bool(m.get("from_schedule")))


class Cluster:
    """The listings of one meeting, while they're being placed."""

    def __init__(self, listings: list[Listing], meeting: str | None = None, unplaced: bool = False,
                 board: str | None = None, also_boards: set[str] | None = None):
        self.listings = listings
        self.meeting = meeting
        self.unplaced = unplaced
        # The board it's kept under (its first listing's, unless kept otherwise), and other boards whose
        # listings it took because they name it another way (rule 5).
        self._board = board
        self.also_boards = set(also_boards or ())

    @property
    def board(self) -> str:
        return self._board or self.first.board

    @property
    def times(self) -> set[str]:
        return {x.time for x in self.listings if x.time}

    @property
    def starts(self) -> set[str]:
        """When it starts: its listings' times, or where none gives one, their agendas'."""
        return self.times or {x.agenda_time for x in self.listings if x.agenda_time}

    @property
    def kinds(self) -> set[frozenset]:
        return {x.kind for x in self.listings}

    @property
    def sources(self) -> set[str]:
        return {x.source for x in self.listings}

    @property
    def first(self) -> Listing:
        return min(self.listings, key=lambda x: x.order)


AMBIGUOUS = object()


def place(x: Listing, clusters: list[Cluster]):
    """The meeting an untimed listing is, among a board's meetings that day (its agenda's time, then rules
    2 to 4): a cluster, None for a meeting of its own, or AMBIGUOUS when it could be more than one."""
    at = [c for c in clusters if x.agenda_time in c.starts and not c.unplaced] if x.agenda_time else []
    if len(at) == 1:
        return at[0]
    same = [c for c in clusters if x.kind in c.kinds and not c.unplaced]
    if len(same) == 1:
        return same[0]
    if len(same) > 1:
        return AMBIGUOUS
    could = [c for c in clusters if not c.unplaced and any(x.kind ^ k <= SAME_MEETING for k in c.kinds)]
    elsewhere = [c for c in could if x.source not in c.sources]
    if len(elsewhere) == 1 and len(could) == 1:
        return elsewhere[0]
    return AMBIGUOUS if elsewhere else None


def cluster_day(existing: list[Cluster], new: list[Listing]) -> list[Cluster]:
    """A board's meetings on a day: its meetings already identified (existing, never merged with one
    another) with its new listings placed among them. Returns the new clusters."""
    clusters = list(existing)
    created: list[Cluster] = []
    timed = sorted((x for x in new if x.time), key=lambda x: x.order)
    untimed = sorted((x for x in new if not x.time), key=lambda x: x.order)
    # 1. The same start time.
    by_time: dict[str, Cluster] = {}
    for x in timed:
        home = next((c for c in clusters if x.time in c.times), None) or by_time.get(x.time)
        if home is None:
            home = by_time[x.time] = Cluster([])
            created.append(home)
        home.listings.append(x)
    # A meeting already identified without a time takes the new timed listing it would have gone
    # with had both been recorded at once, so the order sources list a meeting in doesn't matter.
    taken = set()
    for c in [c for c in existing if not c.times and not c.unplaced]:
        others = [o for o in clusters + created if o is not c]
        target = place(c.first, others)
        if isinstance(target, Cluster) and target in created and id(target) not in taken \
                and all(place(x, others) is target for x in c.listings):
            taken.add(id(target))
            c.listings += target.listings
            created.remove(target)
        elif target is AMBIGUOUS:
            # It could now be either of two meetings, as it would have been found to be had they been
            # recorded first.
            c.unplaced = True
    clusters += created
    # 2-4. Listings without a time: first those of a kind one meeting has, then the rest in the order
    # recorded, so a listing never goes where it would have gone only for another's being placed first.
    rest = []
    for x in untimed:
        target = place(x, clusters)
        if isinstance(target, Cluster) and x.kind in target.kinds:
            target.listings.append(x)
        else:
            rest.append(x)
    for x in rest:
        target = place(x, clusters)
        if isinstance(target, Cluster):
            target.listings.append(x)
            continue
        unplaced = target is AMBIGUOUS
        # A repost of a listing already shown on its own goes with it.
        home = next((c for c in clusters if c.unplaced and x.kind in c.kinds), None) if unplaced else None
        if home is None:
            home = Cluster([], unplaced=unplaced)
            clusters.append(home)
            created.append(home)
        home.listings.append(x)
    return created


def join_at_agenda_time(clusters: list[Cluster]) -> list[tuple[Cluster, Cluster]]:
    """A board's meetings on a day that are one by rule 1, though identified apart: a meeting none of whose
    listings gives a time, whose agendas give one, and the board's only other meeting that day at that time.
    An agenda's summary is made after its listing is placed, so its time is found after the listing has
    been identified as a meeting of its own. The meeting identified before the other keeps its address (a
    meeting already kept, before one only now placed). Returns (gone, home) pairs, home having gone's listings."""
    joined = []
    live = list(clusters)
    for c in sorted(clusters, key=lambda c: c.first.order):
        if c not in live or c.times or len(c.starts) != 1:
            continue
        at = [o for o in live if o is not c and not o.unplaced and c.starts <= o.starts]
        if len(at) != 1:
            continue
        home, gone = sorted((c, at[0]), key=lambda k: (k.meeting is None, k.first.order))
        home.listings += gone.listings
        # Its agenda's time tells which meeting it is.
        home.unplaced = False
        live.remove(gone)
        joined.append((gone, home))
    return joined


def join_moved(clusters: list[Cluster], moved: set[str], redated: frozenset[str] = frozenset()) -> list[tuple[Cluster, Cluster]]:
    """A board's meetings on a day that are one because one of them moved there: a meeting every listing of
    which moved to this board (moved: the addresses of such meetings), and the board's meeting that day
    that its listings would have joined had they been recorded so: one that starts when it does (rule 1),
    or for one without a time, the meeting place() puts each of its listings in (rules 2 and 3). A moved
    meeting with a time that no meeting there shares is joined instead by the one meeting without a time
    every listing of which place() would put in it. redated: the addresses of meetings without a time every
    listing of which moved to this day, its board's still; each joins the meeting place() puts its listings in,
    where none of that meeting's listings is from a source of its own (one source's two listings of a board on
    a day are two meetings), and that meeting keeps its address. Otherwise the meeting identified before the
    other keeps its address. Returns (gone, home)
    pairs, home having gone's listings."""
    joined = []
    live = list(clusters)
    for c in sorted((c for c in clusters if c.meeting in moved or c.meeting in redated), key=lambda c: c.first.order):
        if c not in live or c.unplaced:
            continue
        others = [o for o in live if o is not c]
        if c.times:
            at = [o for o in others if c.times & o.times and not o.unplaced]
            untimed = [o for o in others if not o.times and not o.unplaced
                       and all(place(x, [c, *(p for p in others if p is not o)]) is c for x in o.listings)]
            found = at if at else untimed
        else:
            target = place(c.first, others)
            found = [target] if isinstance(target, Cluster) and all(place(x, others) is target for x in c.listings) else []
            if c.meeting in redated and c.meeting not in moved and found and c.sources & found[0].sources:
                found = []
        if len(found) != 1:
            continue
        # The meeting on that day keeps its address where the moved one was only redated: its old date was a mistake.
        home, gone = ((found[0], c) if c.meeting in redated and c.meeting not in moved
                      else sorted((c, found[0]), key=lambda k: (k.meeting is None, k.first.order)))
        home.listings += gone.listings
        live.remove(gone)
        joined.append((gone, home))
    return joined


def body_kind(board: str) -> str | None:
    """The kind of body a board's name says it is, by its last word that names one: 'school committee building
    and finance subcommittee' -> 'subcommittee'; 'planning board' -> 'board'."""
    return next((w for w in reversed(board.split()) if w in BODY_KINDS), None)


def named_apart(a: str, b: str, town: str) -> bool:
    """Whether two boards' names (board keys) name one board two ways: the same words that tell a board from
    others (meeting_names.distinct_words: the district's "School Committee Building & Finance Subcommittee"
    and the city calendar's "Gloucester Schools Building & Finance Subcommittee"), and the same kind of body,
    so a board's subcommittee isn't the board ("Planning Board", "Planning Board Subcommittee")."""
    if " + " in a or " + " in b:
        return False
    words_a = distinct_words(a, town)
    return bool(words_a) and words_a == distinct_words(b, town) and body_kind(a) is not None and body_kind(a) == body_kind(b)


def join_listed_elsewhere(clusters: list[Cluster], town: str) -> list[tuple[Cluster, Cluster]]:
    """Rule 5: a meeting only calendars list, with no documents, and the one meeting that day of a board named
    another way (named_apart) with documents, from another source, are one: the city calendar renamed the
    board, and a district's schedule kept its name. A time where both give one must agree. Where the board
    could be two meetings that day, they're left apart, and document_gaps lists them as a pair to look at.
    clusters: one day's meetings, every board's. The meeting identified first keeps its address. Returns
    (gone, home) pairs, home having gone's listings."""
    joined = []
    live = list(clusters)
    for c in sorted(clusters, key=lambda c: c.first.order):
        if c not in live or c.unplaced or not all(x.dates_only for x in c.listings):
            continue
        could = [o for o in live if o is not c and not o.unplaced and o.board != c.board
                 and any(x.documented for x in o.listings) and not (o.sources & c.sources)
                 and not (c.times and o.starts and not c.times & o.starts)
                 and named_apart(c.board, o.board, town)]
        if len(could) != 1:
            continue
        home, gone = sorted((c, could[0]), key=lambda k: (k.meeting is None, k.first.order))
        home._board = home.board
        home.also_boards |= {gone.board} | gone.also_boards
        home.listings += gone.listings
        live.remove(gone)
        joined.append((gone, home))
    return joined


def join_same_agenda(clusters: list[Cluster], items) -> list[tuple[Cluster, Cluster]]:
    """Rule 6: two meetings on a day, of different boards of the same kind of body (body_kind), from no source in
    common, starting at the same time, whose agendas are one (same_agenda), are one meeting, where neither could be
    another meeting that way. clusters: one day's meetings, every board's; items: a listing's agenda items by its id
    (AgendaItems), or None. The meeting identified first keeps its address. Returns (gone, home) pairs, home having
    gone's listings."""
    if items is None:
        return []

    def agendas(c: Cluster) -> list[frozenset[str]]:
        return [found for x in c.listings if x.documented and (found := items(x.id))]

    def could_be(c: Cluster, o: Cluster) -> bool:
        # The cheap tests first: an agenda is read only for meetings that pass them.
        return (o is not c and o.board != c.board and not (o.sources & c.sources) and bool(c.starts & o.starts)
                and body_kind(c.board) is not None and body_kind(c.board) == body_kind(o.board)
                and any(same_agenda(a, b) for a in agendas(c) for b in agendas(o)))

    joined = []
    # Not a meeting already two boards' (also_boards): what it is was decided with what was found then.
    live = [c for c in clusters if not c.unplaced and not c.also_boards and c.starts
            and any(x.documented for x in c.listings)]
    for c in sorted(live, key=lambda c: c.first.order):
        if c not in live:
            continue
        could = [o for o in live if could_be(c, o)]
        if len(could) != 1 or [o for o in live if could_be(could[0], o)] != [c]:
            continue
        home, gone = sorted((c, could[0]), key=lambda k: (k.meeting is None, k.first.order))
        home._board = home.board
        home.also_boards |= {gone.board} | gone.also_boards
        home.listings += gone.listings
        live.remove(gone)
        joined.append((gone, home))
    return joined


def load(data_dir: Path) -> dict | None:
    """The kept identities, or None if this town has none yet."""
    path = data_dir / "meetings" / LEDGER
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save(data_dir: Path, ledger: dict) -> None:
    write_atomic(data_dir / "meetings" / LEDGER, json.dumps(ledger, indent=1, ensure_ascii=False, sort_keys=True) + "\n")


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower().replace("&", "and")).strip("-")


def display_body(records: list[dict], known: dict[str, str], town: str, board: str | None = None) -> str:
    """The board a meeting is shown under: the board's name as first recorded (known_boards), so
    'Waltham Historical Commission' on the calendar and 'Historical Commission' in the Agenda Center
    are one board, with one page; or, for a joint meeting posted under each of its boards, 'Joint
    City Council and School Committee'. board: the board a meeting of one board named two ways is kept
    under (rule 5), whose name it's shown under. If no record names that board any more (its listings renamed
    since), the meeting is still one board's, shown under its first listing's name, however many names its
    listings now give it."""
    if board:
        name = known.get(board) or next((m["body"] for m in records if board_key(m["body"], town) == board), None)
        if name:
            return name
        if " + " not in board:
            first = min(records, key=first_recorded)
            return known.get(board_key(first["body"], town), first["body"])
    first = min(records, key=first_recorded)
    if len({board_key(m["body"], town) for m in records}) == 1:
        return known.get(board_key(first["body"], town), first["body"])
    names = sorted({known.get(k, k) for k in joint_boards(first, known, town)} or {m["body"] for m in records})
    return "Joint " + (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0])


def with_ids(store: dict) -> dict:
    """The store with each record's id in it, as saved (a test's store may leave it to the key)."""
    return {i: m if "id" in m else {**m, "id": i} for i, m in store.items()}


def known_boards(store: dict, town: str) -> dict[str, str]:
    """Every board recorded, by board_key, to its name as first recorded."""
    known: dict[str, str] = {}
    for m in sorted(store.values(), key=first_recorded):
        known.setdefault(board_key(m["body"], town), m["body"])
    return known


def assign(store: dict, ledger: dict | None, town: str = "", times: dict[str, str] | None = None,
           items=None, joint_moves: list | None = None) -> dict:
    """The identities of every listing in the store: those kept in ledger, with every other listing
    placed by the rules above. ledger None is a town whose meetings were published before identities
    were kept: each meeting identified now keeps the address its first recorded listing had. times:
    the start times listings' agendas give (agenda_times); items, a listing's agenda items by its id (AgendaItems),
    for rule 6, which without them joins none."""
    first_time = ledger is None
    ledger = ledger or {}
    store = with_ids(store)
    town = town or ledger.get("town", "")
    known = known_boards(store, town)
    # Every name each board's listings have been recorded under, kept when a listing is later renamed:
    # a board page published under any of them stays reachable (build_site, moved pages).
    names = {k: set(v) for k, v in ledger.get("boards", {}).items()}
    for m in store.values():
        names.setdefault(board_key(m["body"], town), set()).add(m["body"])
    listing = {i: Listing(m, known, town, (times or {}).get(i)) for i, m in store.items()}
    moved_joint = unnamed_joint(list(listing.values()))
    if joint_moves is not None:
        # (listing id, date, the board it had, the joint meeting's board)
        joint_moves[:] = [(x.id, x.date, before, x.board) for x, before in moved_joint]
    meetings: dict[str, dict] = {}
    placed: dict[str, str] = {}
    # Kept meetings every listing of which has moved to another board (join_moved), and the board each was kept for
    # before (give_back()).
    moved: set[str] = set()
    moved_from: dict[str, str] = {}
    # Kept meetings without a time every listing of which has moved to another day, still one of its boards' (join_moved).
    redated: set[str] = set()
    # Each kept meeting keeps the listings that still fit it, or, when every one has moved to another
    # day (or board), moves with them.
    for mid, entry in sorted(ledger.get("meetings", {}).items()):
        xs = sorted((listing[i] for i in entry.get("listings", []) if i in listing and i not in placed), key=lambda x: x.order)
        boards = {entry["board"], *entry.get("also_boards", [])}
        # A listing a person joined to it (join()) is its listing, whatever board it names.
        person = {i for group in entry.get("joined", []) for i in group}

        def ours(x: Listing) -> bool:
            return x.board in boards or x.id in person

        fit = [x for x in xs if x.date == entry["date"] and ours(x)]
        if xs and not fit and ours(xs[0]):
            # Moved to another day, still one of its boards': it keeps every board it's kept for, so a meeting of
            # two boards' names (rule 5, or joined by a person: join()) moves as one.
            fit = [x for x in xs if x.date == xs[0].date and ours(x)]
            entry = {**entry, "date": xs[0].date}
            if not any(x.time for x in fit) and not entry.get("joined") and not entry.get("also_boards"):
                # (A meeting a person joined is joined again by rejoin(), on its own terms; one kept for two boards'
                # names is left apart, as it's kept under each.)
                redated.add(mid)
        elif xs and not fit:
            fit = [x for x in xs if (x.date, x.board) == (xs[0].date, xs[0].board)]
            entry = {**entry, "date": xs[0].date, "board": xs[0].board}
            if xs[0].board not in boards:
                # Now another board's: the boards it was kept for besides its own no longer name it.
                entry.pop("also_boards", None)
                moved.add(mid)
                moved_from[mid] = ledger["meetings"][mid]["board"]
        meetings[mid] = {**entry, "listings": [x.id for x in fit]}
        for x in fit:
            placed[x.id] = mid
    # A listing given a new id, keeping its own address, goes back to the meeting at that address.
    for x in sorted((x for x in listing.values() if x.id not in placed), key=lambda x: x.order):
        mid = x.record.get("slug")
        if mid in meetings and not meetings[mid]["listings"]:
            meetings[mid].update(listings=[x.id], date=x.date, board=x.board)
            placed[x.id] = mid

    days: dict[tuple, list[Listing]] = defaultdict(list)
    for x in listing.values():
        if x.id not in placed:
            days[(x.date, x.board)].append(x)
    kept: dict[tuple, list[Cluster]] = defaultdict(list)
    for mid, e in sorted(meetings.items()):
        if e["listings"]:
            c = Cluster([listing[i] for i in e["listings"]], mid, e.get("unplaced", False), e["board"], set(e.get("also_boards", [])))
            # Under each board it's kept for, so a listing of either is placed with it.
            for board in [e["board"], *e.get("also_boards", [])]:
                kept[(e["date"], board)].append(c)
    created: list[Cluster] = []
    on_day: dict[str, list[Cluster]] = defaultdict(list)
    for day in sorted(set(days) | set(kept)):
        existing = kept[day]
        new = cluster_day(existing, days[day]) if days[day] else []
        gone = []
        joined = join_at_agenda_time(existing + new)
        joined += join_moved([c for c in existing + new if all(c is not g for g, _ in joined)], moved, frozenset(redated))
        for c, home in joined:
            gone.append(c)
            if c.meeting:
                # Its address leads to the meeting it's part of, as its other addresses did.
                e = meetings.pop(c.meeting)
                meetings[home.meeting]["addresses"] = meetings[home.meeting].get("addresses", []) + [c.meeting] + e.get("addresses", [])
                keep_joined(meetings[home.meeting], e)
        created += [c for c in new if c not in gone]
        for c in [*existing, *new]:
            if c not in gone and all(o is not c for o in on_day[day[0]]):
                on_day[day[0]].append(c)
    # 5. A meeting only calendars list, and the board's meeting with documents under another of its names; and 6, two
    # boards' meetings that have one agenda.
    for date in sorted(on_day):
        # Rule 6 among the meetings rule 5 leaves.
        for rule in (lambda day: join_listed_elsewhere(day, town), lambda day: join_same_agenda(day, items)):
            for gone, home in rule(on_day[date]):
                if gone in created:
                    created.remove(gone)
                elif gone.meeting:
                    # Its address leads to the meeting it's part of (home, identified first, has one too).
                    e = meetings.pop(gone.meeting)
                    meetings[home.meeting]["addresses"] = meetings[home.meeting].get("addresses", []) + [gone.meeting] + e.get("addresses", [])
                    keep_joined(meetings[home.meeting], e)
                on_day[date].remove(gone)
    for c in (c for date in sorted(on_day) for c in on_day[date] if c.meeting in meetings):
        e = meetings[c.meeting]
        e["listings"] = [x.id for x in sorted(c.listings, key=lambda x: x.order)]
        if c.also_boards:
            e["board"], e["also_boards"] = c.board, sorted(c.also_boards)
        if c.unplaced:
            e["unplaced"] = True
        else:
            e.pop("unplaced", None)

    # Addresses: every page address already given, and every listing's own (published as a meeting's
    # page or a moved page before identities were kept), are never given to another meeting.
    taken = {mid for mid in meetings} | {a for e in meetings.values() for a in e.get("addresses", [])}
    own = {i: m.get("slug") for i, m in store.items() if m.get("slug")}
    reserved = taken | set(own.values())
    for c in sorted(created, key=lambda c: (c.listings[0].date, c.listings[0].board, min(c.times, default="~"), c.first.order)):
        xs = sorted(c.listings, key=lambda x: x.order)
        mine = {own[x.id] for x in xs if x.id in own}
        if first_time and xs[0].id in own and own[xs[0].id] not in taken:
            mid = own[xs[0].id]
        else:
            natural = f"{xs[0].date}-{slugify(display_body([x.record for x in xs], known, town, c.board if c.also_boards else None))}"
            mid = free_address(natural, min(c.times, default=None), taken, reserved, mine)
        taken.add(mid)
        entry = {"date": xs[0].date, "board": c.board, "listings": [x.id for x in xs]}
        if c.also_boards:
            entry["also_boards"] = sorted(c.also_boards)
        if first_time:
            # In the order the meeting's page lists its listings, as their moved pages were numbered.
            from pipeline.listings import posted
            entry["addresses"] = [own[x.id] for x in sorted(xs, key=lambda x: posted(x.record)) if own.get(x.id, mid) != mid]
        if c.unplaced:
            entry["unplaced"] = True
        meetings[mid] = entry
    if not first_time:
        # A town's first identities keep the addresses its meetings were published at; the next run gives any back.
        give_back(meetings, listing, names, known, town, moved_from, taken, reserved)
    return {"town": town, "boards": {k: sorted(v) for k, v in sorted(names.items())},
            "meetings": dict(sorted(meetings.items()))}


def free_address(natural: str, time: str | None, taken: set[str], reserved: set[str], mine: set[str] = frozenset()) -> str:
    """A meeting's address: natural (its date and board), or with its start time, or the next free number, never one
    taken (a page or a moved page) nor reserved (a listing's own address, unless it's one of the meeting's own: mine)."""
    free = lambda s: s not in taken and (s not in reserved or s in mine)
    candidates = [natural] + ([f"{natural}-{time.replace(':', '')}"] if time else [])
    found = next((s for s in candidates if free(s)), None)
    n = 2
    while found is None:
        found = f"{natural}-{n}" if free(f"{natural}-{n}") else None
        n += 1
    return found


# What follows a board's name in an address made for it: a second meeting's start time (-1915) or number (-2).
ADDRESS_SUFFIX = re.compile(r"(?:-\d+)?")


def names_board(address: str, board_names) -> bool:
    """Whether a meeting's address (date, then board) is one made for a board by one of its names: the name, alone or
    with a time or number after it."""
    rest = address[11:]
    return any(rest.startswith(s) and ADDRESS_SUFFIX.fullmatch(rest[len(s):]) for name in board_names if (s := slugify(name)))


def another_board(a: str, b: str) -> bool:
    """Whether two board keys are two boards, not one board's names: neither's words all in the other's. "school committee"
    and "school committee organizational", or "economic development committee" and "december economic development
    committee", are a board and its meeting retitled."""
    wa, wb = set(a.split()), set(b.split())
    return not (wa <= wb or wb <= wa)


def board_named(title: str, by_words: list[tuple[str, str]]) -> str | None:
    """The board a listing's title names: the board key of the longest of the town's board names in its words.
    by_words: each name's words (meeting_names.words), with its key, longest first."""
    text = words(title or "")
    return next((key for name, key in by_words if name in text), None)


def give_back(meetings: dict, listing: dict, names: dict[str, set[str]], known: dict[str, str], town: str,
              moved_from: dict[str, str], taken: set[str], reserved: set[str]) -> None:
    """An address a meeting has that names another board, which its listings were made by their source, back to the
    board it names (see the module docstring). A meeting is looked at only where its address is made for another of the
    town's boards (a lookup, so a run doesn't read every listing's history): one found moved to another board this run
    (moved_from, with the board it was kept for), or one of whose listings' titles named that board and now names its
    own. Only where that board still has listings on or after the meeting's day, so a board renamed keeps its addresses.
    meetings is changed in place; taken has every new address."""
    # Each board name as an address writes it, to its board key; and the town's board names' words, longest first.
    by_slug = {slugify(n): k for k, ns in names.items() for n in ns if slugify(n)}
    by_words = sorted(((words(n).strip(), k) for k, ns in names.items() for n in ns if words(n).strip()),
                      key=lambda nk: -len(nk[0]))
    # The last day each board has a listing.
    last: dict[str, str] = {}
    for x in listing.values():
        last[x.board] = max(last.get(x.board, ""), x.date)

    def address_board(mid: str) -> str | None:
        rest = mid[11:]
        bare = re.sub(r"-\d+$", "", rest)
        return by_slug.get(rest) or by_slug.get(bare)

    found: dict[str, str] = {}
    for mid, e in meetings.items():
        old = address_board(mid)
        mine = {e["board"], *e.get("also_boards", [])}
        if not old or old in mine or not e.get("listings") or e.get("unplaced"):
            continue
        if moved_from.get(mid) == old:
            found[mid] = old
            continue
        for i in e["listings"]:
            for h in listing[i].record.get("history", []) if i in listing else []:
                if h.get("field") == "title" and board_named(h.get("old"), by_words) == old \
                        and board_named(h.get("new"), by_words) in mine:
                    found[mid] = old
    found = {mid: old for mid, old in found.items()
             if last.get(old, "") >= meetings[mid]["date"] and names_board(mid, names.get(old, ()))
             and all(another_board(old, b) for b in {meetings[mid]["board"], *meetings[mid].get("also_boards", [])})}
    if not found:
        return
    # Each board's meetings by day, kept under it (not those it's only an also_board of), that aren't moving themselves.
    by_day: dict[tuple, list[str]] = defaultdict(list)
    for k, o in meetings.items():
        if o.get("listings"):
            by_day[(o["date"], o["board"])].append(k)
    done: set[str] = set()
    for mid, old in sorted(found.items()):
        if mid in done:
            continue
        e = meetings[mid]
        theirs = [k for k in by_day[(e["date"], old)] if k != mid]
        if len(theirs) == 1 and found.get(theirs[0]) == e["board"] and not meetings[theirs[0]].get("unplaced"):
            # Two meetings whose listings swapped boards: each takes the other's address.
            other = theirs[0]
            meetings[mid], meetings[other] = meetings[other], meetings[mid]
            done |= {mid, other}
            continue
        own = [a for a in e.get("addresses", []) if names_board(a, names.get(e["board"], ())) and a[:10] == e["date"]]
        if own:
            # An address it already has names its own board (a meeting it was joined to had it): that's its page.
            home = own[0]
            e = {**e, "addresses": [a for a in e.get("addresses", []) if a != home]}
        else:
            xs = [listing[i] for i in e["listings"] if i in listing]
            body = display_body([x.record for x in xs], known, town, e["board"] if e.get("also_boards") else None)
            home = free_address(f"{e['date']}-{slugify(body)}", min((x.time for x in xs if x.time), default=None),
                                taken, reserved, {x.record.get("slug") for x in xs})
            taken.add(home)
        del meetings[mid]
        meetings[home] = e
        done.add(mid)
        theirs = [k for k in theirs if k not in found and k in meetings]
        if len(theirs) == 1 and not meetings[theirs[0]].get("unplaced"):
            # The meeting the address was made for takes it back; its own address leads there.
            other = meetings.pop(theirs[0])
            meetings[mid] = {**other, "addresses": [*other.get("addresses", []), theirs[0]]}
        else:
            meetings[home]["addresses"] = [*meetings[home].get("addresses", []), mid]


def keep_joined(home: dict, gone: dict) -> None:
    """A meeting the rules join to another keeps the listings a person joined (merge()), so they stay together."""
    if gone.get("joined"):
        home["joined"] = home.get("joined", []) + gone["joined"]


def holders(meetings: dict) -> dict[str, str]:
    """Each address to the kept meeting at it: the meeting whose page it is, or the one it leads to (its
    `addresses`)."""
    out = {a: mid for mid, e in meetings.items() for a in e.get("addresses", [])}
    out.update({mid: mid for mid in meetings})
    return out


def address(value) -> str | None:
    """A meeting's address as a person may give it: `2026-10-27-finance-committee`, or its page's path."""
    from urllib.parse import urlparse

    from pipeline.i18n import LANGUAGES

    if not isinstance(value, str):
        return None
    value = value.strip()
    path = urlparse(value if "://" in value else f"//{value}" if "." in value.split("/")[0] else value).path
    parts = [p for p in path.split("/") if p and p != "index.html"]
    if parts and parts[0] in LANGUAGES:
        parts = parts[1:]
    if parts and parts[0] == "meetings":
        parts = parts[1:]
    return "/".join(parts) or None


def merge(meetings: dict, keep: str, gone: str, town: str) -> None:
    """gone's meeting becomes part of keep's, as a person said (join()): its listings, its addresses, its board
    where the two name one board (named_apart(), as rule 5 decides: a board named another way is one the meeting
    is kept for too, so its listings found later are placed with it; a board of its own, such as the governing
    board an Agenda Center files a committee's agenda under, isn't, or its own meetings that day would be taken
    for this one), and the listings each side had, so the meeting is joined again if one side's source moves it
    to another day before the other's does."""
    home, e = meetings[keep], meetings.pop(gone)
    listed = home.get("listings", [])
    home["listings"] = listed + [i for i in e.get("listings", []) if i not in listed]
    home["addresses"] = home.get("addresses", []) + [gone] + e.get("addresses", [])
    named = {home["board"], *home.get("also_boards", [])}
    boards = {b for b in {e["board"], *e.get("also_boards", [])} if any(named_apart(n, b, town) for n in named)}
    boards = (boards | set(home.get("also_boards", []))) - {home["board"]}
    if boards:
        home["also_boards"] = sorted(boards)
    groups = (home.get("joined") or [listed]) + (e.get("joined") or [e.get("listings", [])])
    home["joined"] = [sorted(g) for g in groups if g]
    home.pop("unplaced", None)


def join(ledger: dict, joins, apply: bool = True) -> list[str]:
    """Join kept meetings a person has found to be one ([[meetings.joins]] in the town's config): each entry's
    `join` meeting becomes part of its `meeting` (merge()), in place of editing identities.json by hand. The
    meeting keeps its address; the joined one's address, and every address it had, lead to it. Each address is
    followed to the meeting that has it now, so an entry already applied, or two meetings since joined by the
    rules or by another entry, is left as it is. A meeting a person joined that one source has moved to another
    day, and the other's since too, is joined again, whether or not its entry is still in the config. Returns
    the problems found: an entry that isn't a table of two addresses, one naming an address no meeting has, or
    meetings on different days. apply False only finds them (the build reports them, as it does corrections)."""
    problems = []
    meetings = ledger.get("meetings", {})
    town = ledger.get("town", "")
    if not isinstance(joins, list):
        return ["[[meetings.joins]] is a list of tables, each with `meeting` and `join`, so none is joined."]
    at = holders(meetings)
    for entry in joins:
        if not isinstance(entry, dict):
            problems.append(f"[[meetings.joins]] {entry!r}: each is a table with `meeting` and `join`, so it isn't "
                            f"joined.")
            continue
        keep_at, gone_at = address(entry.get("meeting")), address(entry.get("join"))
        what = f"[[meetings.joins]] {entry.get('join')} into {entry.get('meeting')}"
        if not keep_at or not gone_at or keep_at == gone_at:
            problems.append(f"{what}: give two addresses, `meeting` and `join`, so it isn't joined.")
            continue
        keep, gone = at.get(keep_at), at.get(gone_at)
        missing = [a for a, m in ((keep_at, keep), (gone_at, gone)) if m is None]
        if missing:
            problems.append(f"{what}: no meeting has the address {', '.join(missing)}, so it isn't joined.")
            continue
        if keep == gone:
            continue
        home, e = meetings[keep], meetings[gone]
        if home["date"] != e["date"]:
            problems.append(f"{what}: they're on different days ({home['date']}, {e['date']}), so it isn't joined.")
            continue
        if not apply:
            continue
        merge(meetings, keep, gone, town)
        at.update({a: keep for a, m in at.items() if m == gone})
    if apply:
        rejoin(meetings, town)
    return problems


def rejoin(meetings: dict, town: str = "") -> None:
    """Join again each meeting a person joined whose listings are now in two meetings on one day: one source
    moved it to another day, and the other followed on a later run. A meeting of one of its boards there is
    the same meeting (its other sources' listings moved with it), so it's joined whole; from a meeting of
    another board only the listings the person joined come back, and it goes only if none are left (its
    address then leads to this one)."""
    meeting_of = {i: mid for mid, e in meetings.items() for i in e.get("listings", [])}
    for mid in list(meetings):
        e = meetings.get(mid)
        if not e:
            continue
        for i in sorted({i for group in e.get("joined", []) for i in group}):
            other = meeting_of.get(i)
            if other in (None, mid) or other not in meetings or meetings[other]["date"] != e["date"]:
                continue
            o = meetings[other]
            if o["board"] in {e["board"], *e.get("also_boards", [])}:
                merge(meetings, mid, other, town)
                e = meetings[mid]
                meeting_of.update({x: mid for x in e["listings"]})
                continue
            o["listings"] = [x for x in o["listings"] if x != i]
            e["listings"] = e.get("listings", []) + [i]
            meeting_of[i] = mid
            if not o["listings"]:
                meetings.pop(other)
                e["addresses"] = e.get("addresses", []) + [other] + o.get("addresses", [])
                keep_joined(e, o)


def joined(entry: dict, ids: set[str]) -> bool:
    """Whether a meeting's listings are of two or more meetings a person joined (merge()'s groups)."""
    return sum(bool(ids & set(group)) for group in entry.get("joined", [])) > 1


def update(data_dir: Path, store: dict, town: str, previous: dict | None = None,
           joins: list[dict] | None = None) -> dict:
    """Place the store's new listings, and keep the result (pipeline/meeting_store.save_store).
    previous is the store as it was before this run: a town's first identities are those of the
    meetings it had published, before this run's new listings are placed among them; a new town's
    (no meetings before this run) have their own addresses from the start. joins: the meetings a person
    has found to be one ([[meetings.joins]], join()), joined once the new listings are placed, so each
    joined meeting's board is the one its listings now give."""
    ledger = load(data_dir)
    kept = json.loads(json.dumps(ledger)) if ledger else None
    times = agenda_times({**(previous or {}), **store}, data_dir)
    items = AgendaItems(with_ids({**(previous or {}), **store}), data_dir)
    if ledger is None:
        ledger = assign(previous or {}, None, town, times, items)
    moves: list = []
    ledger = assign(store, ledger, town, times, items, joint_moves=moves)
    before = json.dumps(ledger, sort_keys=True)
    for problem in join(ledger, joins or []):
        print(f"::warning::{problem}")
    if json.dumps(ledger, sort_keys=True) != before:
        # Placed again, as the next run would, so a join is kept as it'll stay (its listings in order).
        ledger = assign(store, ledger, town, times, items, joint_moves=moves)
    log_joint_moves(kept, ledger, town, moves)
    save(data_dir, ledger)
    return ledger


def log_joint_moves(kept: dict | None, ledger: dict, town: str, moves: list) -> None:
    """A line in the run's log for each listing that says only that it's a joint meeting (unnamed_joint) and is now
    the joint meeting's, where the identities kept before this run didn't have it under that board: on the first run
    with the rule, every such listing; after, only those new to it. Each names the town, the day, the listing, its
    board and the joint meeting's, and the meeting's address. moves: the run's last assign()'s joint_moves."""
    held = {i: (mid, e) for mid, e in ledger["meetings"].items() for i in e["listings"]}
    before = {i: e for e in (kept or {}).get("meetings", {}).values() for i in e["listings"]}
    for listing_id, day, board, joint in moves:
        mid, entry = held.get(listing_id, (None, {}))
        if joint not in {entry.get("board"), *entry.get("also_boards", [])}:
            continue
        was = before.get(listing_id)
        if was and joint in {was["board"], *was.get("also_boards", [])}:
            continue
        print(f"Identity: {town} {day}: {listing_id}, a joint meeting posted under {board}, is the joint meeting of "
              f"{joint} at {mid}")


def meetings(store: dict, ledger: dict | None, town: str = "", times: dict[str, str] | None = None,
             items=None) -> list[dict]:
    """Each meeting with listings: {"id" (its address), "records" (first recorded first), "addresses"
    (its other addresses), "unplaced", "joined" (its listings are of meetings a person joined: join()), "body"
    (the board it's shown under), "body_names" (the boards
    its listings name, which may have had pages of their own), "kinds_differ", "kinds_apart" (they differ
    in more than saying it's special or a hearing)}. ledger is
    the kept identities, from which any listing not yet placed is placed as assign() would; times, the
    start times listings' agendas give (agenda_times); items, their agendas' items (AgendaItems)."""
    town = town or (ledger or {}).get("town", "")
    store = with_ids(store)
    full = assign(store, ledger, town, times, items)
    known = known_boards(store, town)
    out = []
    for mid, e in full["meetings"].items():
        records = sorted((store[i] for i in e["listings"]), key=first_recorded)
        if not records:
            continue
        kinds = {Listing(m, known, town).kind for m in records}
        out.append({"id": mid, "records": records, "addresses": e.get("addresses", []), "unplaced": e.get("unplaced", False), "joined": joined(e, {m["id"] for m in records}),
                    "body": display_body(records, known, town, e["board"] if e.get("also_boards") else None), "body_names": sorted({n for m in records
                                                        for n in full["boards"].get(board_key(m["body"], town), [m["body"]])}),
                    "kinds_differ": len(kinds) > 1, "kinds_apart": any((a ^ b) - SAME_MEETING for a in kinds for b in kinds)})
    return out
