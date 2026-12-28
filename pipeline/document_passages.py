"""The passages of one document's text around some words, for get_document_text's find (pipeline/archive_query.py).

The words are read as search_documents reads them (pipeline/document_search.py: quoted phrases, OR between
alternatives, each word the start of a word) and matched the way a town's search file matches them, by the same FTS5
tokenizer, so a document a search found by "rentals" is found here by the "rental" it says. Where a search needs every
word, a passage needs only one: the words of a question are seldom all in one place.

Each passage is the text as it stands, with its offset: text[offset:offset + len(passage)]. Where there's more than
fits, the passages kept are those with the most of the words, a rarer word counting for more, and the offsets of the
rest are given, so nothing is left out unsaid."""

from __future__ import annotations

import math
import re
import sqlite3
from bisect import bisect_left, bisect_right

from pipeline import document_search

# The characters of text on each side of a word found: enough for the motion above a vote and the roll call under it.
AROUND = 900
# The longest a run of matches close together is before it's cut in two, each kept or left out on its own; two
# that meet, both kept, are given as one passage.
LONGEST = 2400
# The offsets given of passages left out: at most this many.
MAX_LEFT_OUT = 50
# A word as the FTS5 tokenizer splits them (unicode61: letters and digits, with the accents that follow them).
_WORD = re.compile(r"(?:[^\W_]|[\u0300-\u036f])+")
_SPACE = re.compile(r"\s")


def hits(text: str, find: str) -> dict[str, list[tuple[int, int]]]:
    """Where each of find's terms is in text: the term as the search reads it ("5-0" is the phrase "5 0"): its
    (start, end)s.
    A ValueError for a find the tools refuse (document_search.refused()); {} for one with no words."""
    query = document_search.match_query(find)
    if not query:
        return {}
    terms = document_search.terms(query)
    names = {t: t.rstrip("*") if " " in t else t.rstrip("*").strip('"') for t in terms}
    if not document_search.FTS5:
        return {names[t]: [m.span() for m in p.finditer(text)] if (p := document_search._pattern(t)) else []
                for t in terms}
    words = [(m.group(), m.start(), m.end()) for m in _WORD.finditer(text)]
    at: dict[str, list[int]] = {}
    for n, (word, _, _) in enumerate(words):
        at.setdefault(word, []).append(n)
    different = list(at)
    found: dict[str, list[tuple[int, int]]] = {name: [] for name in names.values()}
    # The tokenizer reads each different word once, and each place is found from the words: highlight() on the whole
    # text marks the same words, but takes many seconds on a long text full of common words.
    db = sqlite3.connect(":memory:")
    try:
        db.execute(f"CREATE VIRTUAL TABLE word USING fts5(text, tokenize='{document_search.TOKENIZER}')")
        db.executemany("INSERT INTO word (rowid, text) VALUES (?, ?)", enumerate(different))
        for t in terms:
            parts = _WORD.findall(t)
            matching = [{different[n] for (n,) in db.execute(
                "SELECT rowid FROM word WHERE word MATCH ?",
                (f'"{part}"' + ("*" if t.endswith("*") and part is parts[-1] else ""),))} for part in parts]
            if not matching:
                continue
            last = len(parts) - 1
            found[names[t]] += sorted(
                (words[n][1], words[n + last][2]) for first in matching[0] for n in at[first]
                if n + last < len(words) and all(words[n + i][0] in matching[i] for i in range(1, last + 1)))
    finally:
        db.close()
    return found


def passages(text: str, find: str, most: int, offset: int = 0) -> dict:
    """The passages of text from offset on around find's words, at most `most` characters together, in the
    document's order: {"passages": [{"offset", "text", "words"}], "left_out" (where the words are that no passage given
    has, the first MAX_LEFT_OUT), "left_out_count" (how many such places), "not_found" (the words nowhere in the text from offset
    on)}."""
    where = {name: [s for s in spans if s[0] >= offset] for name, spans in hits(text, find).items()}
    out = {"passages": [], "left_out": [], "left_out_count": 0,
           "not_found": [name for name, spans in where.items() if not spans]}
    marks = sorted((start, end, name) for name, spans in where.items() for start, end in spans)
    if not marks:
        return out
    # A word on every page says less of where to look than one that's there twice.
    weight = {name: 1 / (1 + math.log(len(spans))) for name, spans in where.items() if spans}
    # Less on each side where little may be given, so that a passage fits.
    around = min(AROUND, most // 3)
    longest = min(LONGEST, most - 2 * around)
    groups: list[list] = []
    for mark in marks:
        last = groups[-1] if groups else None
        if last and mark[0] - around <= last[-1][1] + around and mark[1] - last[0][0] <= longest:
            last.append(mark)
        else:
            groups.append([mark])
    pieces = []
    for group in groups:
        ends = max(m[1] for m in group)
        names = {m[2] for m in group}
        # Each with all its surroundings: where two overlap and both are given, they're joined.
        pieces.append((sum(weight[name] for name in names), _word_start(text, group[0][0], around, offset),
                       _word_end(text, ends, around)))
    given: list[tuple[int, int]] = []
    size = 0
    for _, start, end in sorted(pieces, key=lambda p: (-p[0], p[1])):
        more = _joined([*given, (start, end)])
        total = sum(e - s for s, e in more)
        if total <= most or not given:
            given, size = more, total
        if size >= most - around:
            break
    starts = [m[0] for m in marks]
    for start, end in given:
        inside = {name for _, e, name in marks[bisect_left(starts, start):bisect_left(starts, end)] if e <= end}
        out["passages"].append({"offset": start, "text": text[start:end],
                                "words": [name for name in where if name in inside]})
    # A run of matches with one that isn't in a passage given: where the first such is.
    left = []
    for group in groups:
        first = next((m[0] for m in group if not _within(given, m[0], m[1])), None)
        if first is not None:
            left.append(first)
    out["left_out"], out["left_out_count"] = left[:MAX_LEFT_OUT], len(left)
    return out


def _joined(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The spans in order, those that meet joined."""
    joined: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(end, joined[-1][1]))
        else:
            joined.append((start, end))
    return joined


def _within(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    """Whether start to end is inside one of the spans, in order and apart."""
    n = bisect_right(spans, (start, float("inf"))) - 1
    return n >= 0 and end <= spans[n][1]


def _word_start(text: str, match: int, around: int, first: int) -> int:
    """The start of a word at most around characters before a match, and no earlier than first."""
    at = match - around
    if at <= first:
        return first
    space = _SPACE.search(text, at - 1, match)
    return space.end() if space else match


def _word_end(text: str, match: int, around: int) -> int:
    """The end of a word at most around characters after a match."""
    at = match + around
    if at >= len(text):
        return len(text)
    spaces = [m.start() for m in _SPACE.finditer(text, match, at + 1)]
    return spaces[-1] if spaces else match
