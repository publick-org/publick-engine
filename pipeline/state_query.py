"""Searching a state's search files (pipeline/state_search.py): a base and, beside it, a delta of what changed since.

The files are in a folder (a mounted file system), named by a pointer per state, <st>.json:

  {"format": POINTER_FORMAT, "version": 1, "state": "MA", "base": "<file>", "delta": "<file>" or null,
   "retired": {"<file>": "<when it was let go>"}}

A file is written once and never changed, so it's opened immutable (no locks, and the page cache kept between
searches: over NFS, a lock on each read transaction drops the cached pages). The pointer is read again before each
search, and a state's files reopened when it names others.

A search covers both files in one connection: the base's listings, less those in the delta's gone table, and the
delta's. Newest first, the two halves' pages are merged by date. Best match, the base's rows keep their bm25() score;
the delta's are scored again with the base's statistics (its rows, their average length, and how many rows match each
phrase), since bm25() in the small delta weighs words by the delta's own counts. The words are the engine's
match_query(), with a word of one or two letters matched whole (not as the start of a longer word). The search stops
after document_search.SEARCH_SECONDS.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from pipeline import document_search
from pipeline.document_search import MAX_MATCHES, PROGRESS_STEPS, TOKENIZER, match_query

POINTER_FORMAT, POINTER_VERSION = "publick-statesearch-pointer", 1
FORMAT, VERSION = "publick-statesearch", "1"
SORTS = document_search.SORTS
# FTS5's bm25() constants (its defaults).
K1, B = 1.2, 0.75
# Of the delta's matches, this many times the page are scored again for best match.
DELTA_CANDIDATES = 3
# Phrases whose count of base rows is kept for best match, per base; past this, the counts are forgotten.
MAX_COUNTS = 2000
FIELDS = ("key", "meeting", "kind", "date", "board", "title", "record", "copy", "text_from", "source", "ocr_pages",
          "converted_from")


class StateFileError(Exception):
    """A state's files that can't be found or read just now: the state is searched town by town instead."""


class SearchTooLong(StateFileError):
    """A search that ran past its time: the state is searched town by town instead."""


def guarded_query(text: str | None) -> str | None:
    """match_query(), with a word of one or two letters matched whole: "a"* would read every word starting with a."""
    q = match_query(text)
    return q and re.sub(r'"([^" ]{1,2})"\*', r'"\1"', q)


def read_pointer(folder: Path, state: str) -> dict:
    path = folder / f"{state.lower()}.json"
    try:
        pointer = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise StateFileError(f"no pointer for {state.upper()}: {e}") from None
    if (not isinstance(pointer, dict) or pointer.get("format") != POINTER_FORMAT
            or pointer.get("version") != POINTER_VERSION or not isinstance(pointer.get("base"), str)):
        raise StateFileError(f"{path.name} isn't a pointer this reads")
    for name in (pointer.get("base"), pointer.get("delta")):
        if name is not None and (not isinstance(name, str) or "/" in name or name.startswith(".")):
            raise StateFileError(f"{path.name} names {name!r}")
    return pointer


def _uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro&immutable=1"


def open_files(folder: Path, pointer: dict) -> sqlite3.Connection:
    """One connection to the pointer's base, with its delta attached as d (an empty one if it names none)."""
    db = None
    try:
        db = sqlite3.connect(_uri(folder / pointer["base"]), uri=True, check_same_thread=False)
        meta = dict(db.execute("SELECT key, value FROM meta"))
        if meta.get("format") != FORMAT or meta.get("version") != VERSION or meta.get("kind") != "base":
            raise StateFileError(f"{pointer['base']}: not a base this reads")
        if pointer.get("delta"):
            db.execute("ATTACH ? AS d", (_uri(folder / pointer["delta"]),))
            dmeta = dict(db.execute("SELECT key, value FROM d.meta"))
            if dmeta.get("kind") != "delta" or dmeta.get("base") != meta.get("digest"):
                raise StateFileError(f"{pointer['delta']}: not a delta of {pointer['base']}")
        else:
            # No delta: an empty one in memory, so every search has the same shape.
            db.execute("ATTACH ':memory:' AS d")
            db.executescript(f"""
                CREATE TABLE d.towns (id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, digest TEXT, built_at TEXT);
                CREATE TABLE d.texts (id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, reading TEXT, text TEXT);
                CREATE VIRTUAL TABLE d.fulltext USING fts5(text, content='texts', content_rowid='id',
                                                           tokenize='{TOKENIZER}');
                CREATE TABLE d.entries (town_id INTEGER, text_id INTEGER, key TEXT, meeting TEXT, kind TEXT,
                                        date TEXT, board TEXT, title TEXT, record TEXT, copy TEXT, text_from TEXT,
                                        source TEXT, ocr_pages TEXT, converted_from TEXT);
                CREATE TABLE d.gone (town TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY (town, key)) WITHOUT ROWID;
            """)
        return db
    except (sqlite3.Error, StateFileError) as e:
        if db is not None:
            db.close()
        if isinstance(e, StateFileError):
            raise
        raise StateFileError(f"{pointer.get('base')}: {e}") from None


class StateFiles:
    """Each state's open connection, reopened when its pointer names other files, or after an error; and its base's
    statistics for best match, kept while the base is the same."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._open: dict[str, tuple[tuple, sqlite3.Connection]] = {}
        self._stats: dict[str, tuple[str, dict]] = {}
        self._lock = threading.Lock()

    def get(self, state: str) -> tuple[sqlite3.Connection, dict]:
        st = state.lower()
        pointer = read_pointer(self.folder, st)
        names = (pointer["base"], pointer.get("delta"))
        with self._lock:
            held = self._open.get(st)
            if not held or held[0] != names:
                self.drop(st)
                self._open[st] = (names, open_files(self.folder, pointer))
            if self._stats.get(st, (None,))[0] != pointer["base"]:
                self._stats[st] = (pointer["base"], {})
            return self._open[st][1], self._stats[st][1]

    def drop(self, state: str) -> None:
        """Close and forget a state's connection (one that failed, or whose files changed)."""
        held = self._open.pop(state.lower(), None)
        if held:
            held[1].close()


def _varints(blob: bytes) -> list[int]:
    out, at = [], 0
    while at < len(blob):
        value, n = 0, 0
        while True:
            byte = blob[at + n]
            n += 1
            if n == 9:
                value = (value << 8) | byte
                break
            value = (value << 7) | (byte & 0x7F)
            if not byte & 0x80:
                break
        out.append(value)
        at += n
    return out


def base_sizes(db: sqlite3.Connection, stats: dict) -> tuple[int, float]:
    """The base's rows and their average length in tokens: FTS5's own averages record (what bm25() reads), kept
    while the base is the same."""
    if "rows" not in stats:
        row = db.execute("SELECT block FROM main.fulltext_data WHERE id = 1").fetchone()
        values = _varints(row[0]) if row and row[0] else []
        if len(values) >= 2:
            rows, total = values[0], values[1]
        else:
            # No averages record yet (an index whose writes aren't flushed): from the rows' sizes.
            sizes = [_varints(sz)[0] for (sz,) in db.execute("SELECT sz FROM main.fulltext_docsize")]
            rows, total = len(sizes), sum(sizes)
        stats["rows"], stats["avg"] = rows, (total / rows if rows else 1.0)
    return stats["rows"], stats["avg"]


def phrases(query: str) -> list[str]:
    """A match_query()'s phrases, each as FTS5 reads it ("word"*, "two words"), as often as the query has it: bm25()
    adds up every phrase of the query, in each of its alternatives (OR), those a row doesn't match counting nothing."""
    return re.findall(r'"[^"]*"\*?', query)


def rescore(db: sqlite3.Connection, query: str, texts: dict[int, str], stats: dict,
            deadline: float | None = None) -> dict[int, float]:
    """bm25() for each text (by delta rowid), as the base would score it: the base's rows, average length and rows
    matching each phrase; the text's own length and hits of each phrase, as FTS5 tokenizes and matches them (a
    phrase's overlapping hits, "town town" in "town town town", count once). Lower is better, as bm25() gives it.
    Past the deadline, none: the delta's rows then rank after the base's."""
    if not texts:
        return {}
    rows, avg = base_sizes(db, stats)
    counts = stats.setdefault("n", {})
    if len(counts) > MAX_COUNTS:
        counts.clear()
    page = sqlite3.connect(":memory:")
    if deadline is not None:
        page.set_progress_handler(lambda: time.monotonic() > deadline, PROGRESS_STEPS)
    try:
        page.execute(f"CREATE VIRTUAL TABLE p USING fts5(text, tokenize='{TOKENIZER}')")
        page.executemany("INSERT INTO p (rowid, text) VALUES (?, ?)", texts.items())
        length = {r: _varints(s)[0] for r, s in page.execute("SELECT id, sz FROM p_docsize")}
        score = dict.fromkeys(texts, 0.0)
        for phrase in phrases(query):
            n = counts.get(phrase)
            if n is None:
                n = counts[phrase] = db.execute("SELECT count(*) FROM main.fulltext WHERE fulltext MATCH ?",
                                                (phrase,)).fetchone()[0]
            idf = math.log((rows - n + 0.5) / (n + 0.5)) if rows else 0.0
            idf = idf if idf > 0 else 1e-6
            for rowid, marked in page.execute("SELECT rowid, highlight(p, 0, char(1), char(2)) FROM p WHERE p MATCH ?",
                                              (phrase,)):
                tf = marked.count("\x01")
                dl = length.get(rowid, 0)
                score[rowid] -= idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * dl / avg))
        return score
    except sqlite3.OperationalError:
        if deadline is not None and time.monotonic() > deadline:
            return {}
        raise
    finally:
        page.close()


def _where(prefix: str, towns: list[str] | None, kind, start, end, board_words) -> tuple[str, list]:
    where, args = [], []
    if towns:
        where.append(f"w.slug IN ({','.join('?' * len(towns))})")
        args += towns
    if kind:
        where.append("e.kind = ?")
        args.append(kind)
    if start:
        where.append("e.date >= ?")
        args.append(start)
    if end:
        where.append("e.date <= ?")
        args.append(end)
    if board_words:
        where.append("board_has(?, e.board, e.title)")
        args.append(json.dumps(board_words))
    if prefix == "main.":
        where.append("NOT EXISTS (SELECT 1 FROM d.gone g WHERE g.town = w.slug AND g.key = e.key)")
    return "".join(f" AND {w}" for w in where), args


def search(db: sqlite3.Connection, stats: dict, text: str, towns: list[str] | None, kind: str | None,
           start: str | None, end: str | None, board_words: list[str], sort: str, limit: int, matches,
           seconds: float | None = None) -> tuple[list[dict], int, list[dict] | None]:
    """The listings of both files whose text matches, within the towns (slugs), kind, dates and board, newest first
    or best match first: the first limit, each with its town and an excerpt; how many match in all, counted to
    MAX_MATCHES; and each town with a match, by_town() (None where there wasn't time for it). Raises SearchTooLong
    past seconds (SEARCH_SECONDS if not given)."""
    query = guarded_query(text)
    if not query:
        return [], 0, []
    seconds = document_search.SEARCH_SECONDS if seconds is None else seconds
    deadline = time.monotonic() + seconds
    db.set_progress_handler(lambda: time.monotonic() > deadline, PROGRESS_STEPS)
    db.create_function("board_has", 3, lambda words, board, title: matches(json.loads(words), board, title),
                       deterministic=True)
    try:
        return _search(db, stats, query, towns, kind, start, end, board_words, sort, limit, deadline)
    except sqlite3.OperationalError as error:
        if time.monotonic() > deadline:
            raise SearchTooLong(f"the state's search took longer than {seconds:g} seconds") from None
        raise error
    finally:
        db.set_progress_handler(None, 0)


def _search(db, stats, query, towns, kind, start, end, board_words, sort, limit, deadline):
    halves = {}
    total = 0
    for prefix in ("main.", "d."):
        extra, args = _where(prefix, towns, kind, start, end, board_words)
        joined = (f"FROM {prefix}fulltext f JOIN {prefix}entries e ON e.text_id = f.rowid "
                  f"JOIN {prefix}towns w ON w.id = e.town_id WHERE f.fulltext MATCH ?{extra}")
        args = [query, *args]
        total += db.execute(f"SELECT count(*) FROM (SELECT 1 {joined} LIMIT {MAX_MATCHES})", args).fetchone()[0]
        if sort == "best match":
            take = limit if prefix == "main." else limit * DELTA_CANDIDATES
            page = db.execute(f"SELECT e.rowid, f.rowid, bm25(f.fulltext) {joined} ORDER BY bm25(f.fulltext) LIMIT ?",
                              [*args, take]).fetchall()
        else:
            page = db.execute(f"SELECT e.rowid, f.rowid, e.date, e.meeting, e.kind {joined} "
                              f"ORDER BY e.date DESC, e.meeting DESC, e.kind LIMIT ?", [*args, limit]).fetchall()
        halves[prefix] = page
    # The delta's best-match candidates, scored as the base would score them.
    if sort == "best match" and halves["d."]:
        texts = dict(db.execute(f"SELECT id, text FROM d.texts WHERE id IN ({','.join('?' * len(halves['d.']))})",
                                [t for _, t, _ in halves["d."]]))
        scores = rescore(db, query, texts, stats, deadline)
        halves["d."] = [(e, t, scores.get(t, 0.0)) for e, t, _ in halves["d."]]
    merged = [(prefix, row) for prefix, page in halves.items() for row in page]
    if sort == "best match":
        merged.sort(key=lambda x: x[1][2])
    else:
        # document_search's order: date and meeting newest first, kind ascending within a meeting (two stable sorts).
        merged.sort(key=lambda x: x[1][4] or "")
        merged.sort(key=lambda x: (x[1][2] or "", x[1][3] or ""), reverse=True)
    merged = merged[:limit]
    found = [(prefix, text_id, _listing(db, prefix, entry_id)) for prefix, (entry_id, text_id, *_) in merged]
    try:
        towns_found = by_town(db, stats, query, towns, kind, start, end, board_words, deadline)
    except sqlite3.OperationalError:
        if time.monotonic() <= deadline:
            raise
        towns_found = None
    # The page is found: its excerpts never lose it, whatever the time.
    db.set_progress_handler(None, 0)
    texts = {}
    for prefix in ("main.", "d."):
        ids = [t for p, t, _ in found if p == prefix]
        if ids:
            texts.update({(prefix, i): text for i, text in db.execute(
                f"SELECT id, text FROM {prefix}texts WHERE id IN ({','.join('?' * len(ids))})", ids)})
    keyed = {n: texts[k] for n, k in enumerate(texts)}
    excerpts = document_search._excerpts(query, keyed, deadline)
    by_key = {k: excerpts.get(n, "") for n, k in enumerate(texts)}
    for prefix, text_id, r in found:
        r["excerpt"] = by_key.get((prefix, text_id), "")
    return [r for _, _, r in found], min(total, MAX_MATCHES), towns_found


def _listing(db, prefix: str, entry_id: int) -> dict:
    cursor = db.execute(f"""
        SELECT w.slug AS town, t.sha256, {', '.join('e.' + f for f in FIELDS)}
        FROM {prefix}entries e JOIN {prefix}texts t ON t.id = e.text_id JOIN {prefix}towns w ON w.id = e.town_id
        WHERE e.rowid = ?""", (entry_id,))
    names = [c[0] for c in cursor.description]
    r = dict(zip(names, cursor.fetchone(), strict=True))
    r["ocr_pages"] = json.loads(r["ocr_pages"]) if r["ocr_pages"] else None
    return r


def by_town(db, stats, query, towns, kind, start, end, board_words, deadline) -> list[dict]:
    """Each town with a listing that matches, most matches first: how many (every one, not only MAX_MATCHES), the
    newest and oldest dates, and its best match (by bm25(), the delta's scored as the base would score them), with
    the fields a listing has but its excerpt."""
    count, newest, oldest, best = {}, {}, {}, {}
    delta_best = {}
    for prefix in ("main.", "d."):
        extra, args = _where(prefix, towns, kind, start, end, board_words)
        for slug, entry_id, text_id, day, score in db.execute(
                f"SELECT w.slug, e.rowid, f.rowid, e.date, bm25(f.fulltext) FROM {prefix}fulltext f "
                f"JOIN {prefix}entries e ON e.text_id = f.rowid JOIN {prefix}towns w ON w.id = e.town_id "
                f"WHERE f.fulltext MATCH ?{extra}", [query, *args]):
            count[slug] = count.get(slug, 0) + 1
            if day and (slug not in newest or day > newest[slug]):
                newest[slug] = day
            if day and (slug not in oldest or day < oldest[slug]):
                oldest[slug] = day
            kept = best if prefix == "main." else delta_best
            if slug not in kept or score < kept[slug][2]:
                kept[slug] = (prefix, entry_id, score, text_id)
    # A town's best in the delta, scored as the base would score it, against its best in the base.
    if delta_best:
        ids = sorted({t for *_, t in delta_best.values()})
        texts = dict(db.execute(f"SELECT id, text FROM d.texts WHERE id IN ({','.join('?' * len(ids))})", ids))
        scores = rescore(db, query, texts, stats, deadline)
        for slug, (prefix, entry_id, _, text_id) in delta_best.items():
            score = scores.get(text_id, 0.0)
            if slug not in best or score < best[slug][2]:
                best[slug] = (prefix, entry_id, score, text_id)
    out = []
    for slug in sorted(count, key=lambda t: (-count[t], t)):
        r = _listing(db, best[slug][0], best[slug][1])
        r.pop("town")
        out.append({"town": slug, "count": count[slug], "newest": newest.get(slug), "oldest": oldest.get(slug),
                    "best": r})
    return out


def folder() -> Path:
    return Path(os.environ.get("STATE_SEARCH_FOLDER") or "/mnt/search")
