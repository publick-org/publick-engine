"""A town's board names, one per board, and the names that may name one board two ways.

A town's sources name a board in more than one way: the Agenda Center's "Open Space & Recreation Committee" and
the calendar's "Open Space and Recreation Committee", "WATERWAYS BOARD" and "Waterways Board", "Board of Assessor"
and "Board of Assessors". Those are one name written differently, and key() makes them one (identity.board_key,
after the town's [meetings.aliases]).

Others may be one board or two, and only someone who knows the town can say: "EDIC" and "EDIC Board", "SFL Board of
Trustees" and "Sawyer Free Library Board", "Licensing Board" and "Licensing Commission", "Contributory Retirement
Board" and "Gloucester Retirement Board". possible_duplicates() lists those, each with the reason it was listed, as
a lead for the network's report (pipeline/document_gaps.py). A town settles one by naming the board in
[meetings.aliases], or by listing the two names as different boards in [meetings] separate_boards.

Two names are listed when, after an abbreviation is spelled out ("SFL" for the "Sawyer Free Library" another name
gives), the words that tell a board from others (meeting_names.distinct_words) are the same, or differ only by
words that don't name a different board (DESCRIBING: "Annual", "System", "Contributory", "Owned"); and the kinds of
body the names end with (identity.body_kind) can be one body's: the same kind, or one name with none, or two kinds a
board itself can be called ("Board", "Commission"). A committee or subcommittee is never its board ("Planning Board"
and "Planning Board Subcommittee"), and a name with a word that names something else is never listed ("Historic
District Commission" and "Historical Commission"; "Waterways Board" and "Waterways Board Public Facilities
Committee").
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from pipeline.fetch_meetings import normalize_body
from pipeline.identity import board_key, body_kind
from pipeline.meeting_names import JOINING, abbreviated, distinct_words, words

# Words a board's name can have or leave out that don't make it another board: "Council on Aging Annual" (its
# annual meeting), "Contributory Retirement System Board", "City-Owned Cemeteries Advisory Committee". As
# distinct_words() writes them: a word's first five letters.
DESCRIBING = frozenset(w[:5] for w in ("annual", "system", "contributory", "owned", "regular"))
# Kinds of body that are part of another body, not another name for it: a board's committee isn't the board.
PART_KINDS = frozenset({"committee", "subcommittee", "task", "force", "department"})


def key(name: str, town: str = "", aliases: dict | None = None) -> str:
    """The form a board's name is compared in: its alias's target where the town gives one, then board_key's."""
    return board_key(normalize_body(name, aliases or {}), town)


def normalize(names: Iterable[str], town: str = "", aliases: dict | None = None) -> dict[str, str]:
    """Each name given, to the name its board is shown by: the town's alias where one applies, else the spelling
    given most often of those that key() makes one, the first given on a tie. names: every listing's or document's
    board, repeated as often as it's used."""
    names = list(names)
    aliases = aliases or {}
    counts = Counter(names)
    order = {n: i for i, n in reversed(list(enumerate(names)))}
    shown: dict[str, str] = {}
    by_key: dict[str, list[str]] = {}
    for name in counts:
        by_key.setdefault(key(name, town, aliases), []).append(name)
    for group in by_key.values():
        aliased = [normalize_body(n, aliases) for n in group if normalize_body(n, aliases) != n]
        best = aliased[0] if aliased else min(group, key=lambda n: (-counts[n], order[n]))
        for name in group:
            shown[name] = best
    return shown


def spelled_out(name: str, other: str) -> list[str]:
    """name's words (words()) with each abbreviation in it (abbreviated()) spelled out as the words of other it
    stands for: 'SFL Board of Trustees', beside 'Sawyer Free Library Board', -> [' sawyer free library board of
    trustees ']. [] where name has no abbreviation that other spells out."""
    found = []
    parts = words(other).split()
    for short in abbreviated(name):
        for i in range(len(parts)):
            for j in range(i + 1, len(parts) + 1):
                run = parts[i:j]
                if run[0] in JOINING or run[-1] in JOINING:
                    continue
                letters = {"".join(w[0] for w in run), "".join(w[0] for w in run if w not in JOINING)}
                if short in letters and len(run) > 1:
                    found.append(words(name).replace(f" {short} ", f" {' '.join(run)} "))
    return found


def kinds_agree(a: str | None, b: str | None) -> bool:
    """Whether two kinds of body (identity.body_kind) can be one body's: the same, one not given, or two kinds
    neither of which is part of another body."""
    return a == b or a is None or b is None or not ({a, b} & PART_KINDS)


def why_alike(a: str, b: str, town: str = "") -> str | None:
    """Why two boards' names may name one board, or None."""
    for left, right, how in [(a, b, ""), *((s, b, "abbreviation") for s in spelled_out(a, b)),
                             *((a, s, "abbreviation") for s in spelled_out(b, a))]:
        mine, theirs = distinct_words(left, town), distinct_words(right, town)
        kind_a, kind_b = body_kind(board_key(left, town)), body_kind(board_key(right, town))
        if not (mine & theirs) or not kinds_agree(kind_a, kind_b):
            continue
        differ = mine ^ theirs
        if differ - DESCRIBING:
            continue
        if how:
            return how
        if differ:
            return "describing words"
        return "same words" if kind_a == kind_b else "no kind" if None in (kind_a, kind_b) else "another kind"
    return None


def separate_pairs(separate: Iterable) -> list[list[str]]:
    """[meetings] separate_boards' entries, each a list of two or more names; an entry written another way (a name
    alone, or the names not in a list of their own) is an error, not a pair quietly never matched."""
    entries = list(separate)
    for entry in entries:
        if isinstance(entry, str) or not isinstance(entry, (list, tuple)) or len(entry) < 2 \
                or not all(isinstance(n, str) for n in entry):
            raise ValueError(f"[meetings] separate_boards: each entry is a list of two or more board names, not {entry!r}")
    return entries


def possible_duplicates(names: Iterable[str], town: str = "", aliases: dict | None = None,
                        separate: Iterable[Iterable[str]] = ()) -> list[dict]:
    """The pairs of a town's boards whose names may name one board, as {"board", "other", "reason"}, by the names
    normalize() shows them by, in order. reason: "abbreviation" (one name abbreviates words the other spells out),
    "describing words" (they differ only by DESCRIBING words), "no kind" (one says what kind of body it is and
    the other doesn't: "EDIC", "EDIC Board"), "another kind" ("Licensing Board", "Licensing Commission"), "same
    words" (the same words that tell a board apart, in another order or with other filler: "Sawyer Free Library
    Board", "Sawyer Free Library Board of Trustees"). separate: pairs of names the town says are different boards
    ([meetings] separate_boards), compared as key() compares them."""
    aliases = aliases or {}
    shown = sorted(set(normalize(names, town, aliases).values()))
    keys = {n: key(n, town, aliases) for n in shown}
    apart = {frozenset(key(n, town, aliases) for n in pair) for pair in separate_pairs(separate)}
    found = []
    for i, a in enumerate(shown):
        for b in shown[i + 1:]:
            if apart and frozenset((keys[a], keys[b])) in apart:
                continue
            reason = why_alike(a, b, town)
            if reason:
                found.append({"board": a, "other": b, "reason": reason})
    return found


def main(argv: list[str] | None = None) -> int:
    """Print the possible duplicates among a holdings file's boards (pipeline/archive_holdings.py), or among the
    names in a text file, one a line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     epilog="A town's [meetings.aliases] and separate_boards aren't applied: every "
                                            "pair is printed, those the town has settled too.")
    parser.add_argument("names", type=Path, help="archive/holdings.json, or a text file of board names, one a line")
    parser.add_argument("--town", default="", help="the town's name, left out of its boards' names")
    args = parser.parse_args(argv)
    text = args.names.read_text(encoding="utf-8")
    if args.names.suffix == ".json":
        names = [b["name"] for b in json.loads(text).get("boards", [])]
    else:
        names = [line.strip() for line in text.splitlines() if line.strip()]
    for pair in possible_duplicates(names, args.town):
        print(f"{pair['board']} / {pair['other']}: {pair['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
