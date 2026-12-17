"""A town's full-text search file (pipeline/fulltext_index.py), read by the meetings MCP server.

The archive run builds archive/search/fulltext.sqlite.gz for each town, with archive/search/fulltext.json beside it
(its format, version, digest and sizes). This module reads them over HTTPS with the server's Reader, keeps each
town's file unpacked in a folder (SEARCH_CACHE, the function's /tmp on Lambda) up to a number of bytes
(SEARCH_CACHE_BYTES, least recently used out first, room made before a file is written), and searches it: every
word of three letters or more as the start of a word (porter-stemmed, so "rental" finds "rentals"), a shorter one
whole, a word with marks inside it ("5-0", "3.5%") and any "quoted phrase" as a phrase, newest first or by how well
it matches, with an excerpt marked «like this». A search that runs past SEARCH_SECONDS is stopped, and the town is
searched without its file.

A town with no search file, a file in a format this doesn't read, one larger than the folder may hold, one that
can't be fetched or read, or a Python whose SQLite lacks FTS5, is answered without it: archive_query.py searches the
archive's texts as it did before. Nothing here lists towns: a town's file is at its archive's address, which its
export gives.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import zlib
from pathlib import Path

FORMAT, VERSIONS = "publick-fulltext", {"1"}
ABOUT, FILE = "search/fulltext.json", "search/fulltext.sqlite.gz"
TOKENIZER = "porter unicode61 remove_diacritics 2"
# The towns' files kept unpacked, at most this many bytes in all: Lambda's /tmp is 512 MB unless set larger.
MAX_CACHE_BYTES = int(os.environ.get("SEARCH_CACHE_BYTES") or 400_000_000)
CACHE_FOLDER = Path(os.environ.get("SEARCH_CACHE") or Path(tempfile.gettempdir()) / "publick-search")
# Matches counted for one search, at most: a word in nearly every document is counted to here.
MAX_MATCHES = 5000
# A file's unpacked size where fulltext.json doesn't give it: its gzipped size times this.
UNPACKED_PER_GZIPPED = 4
# A file half written (.part) older than this is from a request cut off: let go.
STALE_PART_SECONDS = 3600
SORTS = ("newest", "best match")
# How long a search waits for another request's fetch of the same file before searching without it.
FETCH_WAIT_SECONDS = 15
# How long one search of a file may run before it's stopped, well inside the server's own time limit.
SEARCH_SECONDS = 15
# SQLite's virtual machine steps between checks of the time.
PROGRESS_STEPS = 10_000
# The characters of text on each side of the first match in an excerpt.
EXCERPT_CHARS = 120
# A word this short or shorter is matched whole: as a prefix, "a" or "th" expands to thousands of terms.
WHOLE_WORD_CHARS = 2

# One process's fetches, whichever server (scope) asks: a file is fetched once at a time, and room made once at a time.
_LOCK = threading.Lock()
_FETCHING: dict[Path, threading.Lock] = {}
# A town's file kept under the digest its own meta gives, by the digest fulltext.json named when it was fetched: the
# two are written minutes apart, and a cache can serve either one longer.
_KEPT_AS: dict[Path, Path] = {}


def fts5_ready() -> bool:
    """Whether this Python's SQLite has FTS5 with the tokenizer the files are built with."""
    try:
        db = sqlite3.connect(":memory:")
        db.execute(f"CREATE VIRTUAL TABLE t USING fts5(x, tokenize='{TOKENIZER}')")
        db.close()
        return True
    except sqlite3.Error:
        return False


FTS5 = fts5_ready()


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[\w']+", text.lower()) if w.strip("'")]


# Alternatives a search's words can give, joined by OR in capitals ("data center" OR moratorium): at most this many.
MAX_ALTERNATIVES = 8
# The longest search text the tools take, in characters, and the most words it may have, its alternatives' together
# (words()): each word is a pass over every text a search without a search file reads, so these bound the work one
# search can ask for.
MAX_TEXT_CHARS = 200
MAX_WORDS = 16
# OR in capitals between words (once or more: "a OR OR b" is a OR b). Matched only outside "quotes", which are
# split off first: a lookahead for them would read the rest of the text again at each OR.
_OR = re.compile(r"\s+(?:OR\s+)+")


def _alternatives(text: str | None) -> list[str]:
    parts, current = [], ""
    for n, piece in enumerate((text or "").split('"')):
        if n:
            current += '"'
        if n % 2:
            current += piece
            continue
        # Spaces around the piece, so an OR at either end of it is found, and taken off again.
        pieces = _OR.split(f" {piece} ")
        pieces[0] = pieces[0][1:]
        pieces[-1] = pieces[-1][:-1]
        current += pieces[0]
        for more in pieces[1:]:
            parts.append(current)
            current = more
    parts.append(current)
    return [p for p in parts if p.strip()]


def alternatives(text: str | None) -> list[str]:
    """text's alternatives, where OR in capitals joins them ("data center" OR moratorium); text whole where it has no
    OR. Only the first MAX_ALTERNATIVES are kept: the tools refuse more (refused())."""
    return _alternatives(text)[:MAX_ALTERNATIVES]


def words(text: str | None) -> list[str]:
    """text's words in lower case, as a search without a search file matches them, each the start of a word."""
    return [w for w in re.split(r"[^\w']+", (text or "").lower()) if w]


def refused(text: str | None, name: str = "text", alternatives: bool = True) -> str | None:
    """Why the tools refuse to search for text: longer than MAX_TEXT_CHARS, more alternatives than
    MAX_ALTERNATIVES, or more than MAX_WORDS words in all; None where they search for it. name: the argument text
    came in, as the message names it. alternatives: whether OR in capitals joins alternatives in it; where it
    doesn't, OR is one of its words."""
    if len(text or "") > MAX_TEXT_CHARS:
        return (f"{name} takes at most {MAX_TEXT_CHARS} characters; this has {len(text):,}. Search for the few "
                "words that matter most.")
    parts = _alternatives(text) if alternatives else [text or ""]
    if len(parts) > MAX_ALTERNATIVES:
        return f"OR joins at most {MAX_ALTERNATIVES} alternatives; {name} has {len(parts)}."
    n = sum(len(words(p)) for p in parts)
    if n > MAX_WORDS:
        together = ", its alternatives' (OR) together" if alternatives else ""
        return (f"{name} takes at most {MAX_WORDS} words{together}; this has {n}. Search for the few words that "
                "matter most.")
    return None


def match_query(text: str | None) -> str | None:
    """An FTS5 query for the words of text, all of them: each "quoted phrase" as it stands, a word with marks
    inside it ("5-0", "3.5%") as the phrase of its parts, a word of WHOLE_WORD_CHARS or fewer whole, every other
    word as the start of a word. Where OR in capitals joins words (alternatives()), a document needs all the words of
    any one of them. None for no words. Each term is quoted, so nothing in text is read as FTS5's own syntax.
    ValueError for text the tools refuse (refused()), which they check first, with its reason for the client."""
    why = refused(text)
    if why:
        raise ValueError(why)
    groups = list(dict.fromkeys(g for g in (_all_of(part) for part in alternatives(text)) if g))
    if len(groups) < 2:
        return groups[0] if groups else None
    return " OR ".join(f"({g})" for g in groups)


def _all_of(text: str) -> str | None:
    parts = []
    for phrase in re.findall(r'"([^"]*)"', text):
        words = _tokens(phrase)
        if words:
            parts.append('"' + " ".join(words) + '"')
    for chunk in re.sub(r'"[^"]*"', " ", text).split():
        words = _tokens(chunk)
        if len(words) > 1 and any(c.isdigit() for c in chunk):
            # A figure ("5-0", "3.5%", "1,000,000"): its parts together.
            parts.append('"' + " ".join(words) + '"')
        else:
            parts += [f'"{w}"' if len(w) <= WHOLE_WORD_CHARS else f'"{w}"*' for w in words]
    return " AND ".join(parts) or None


def terms(query: str) -> list[str]:
    """A match_query()'s terms, each once, as FTS5 reads them ("word"*, "two words")."""
    return list(dict.fromkeys(re.findall(r'"[^"]*"\*?', query)))


class FileError(Exception):
    """A town's search file that couldn't be fetched or read just now: it's searched without it."""


class SearchTooLong(FileError):
    """A search of the file that ran past SEARCH_SECONDS: the town is searched without it."""


class SearchFiles:
    """The towns' search files, fetched with a Reader and kept unpacked in a folder."""

    def __init__(self, reader, folder: Path | None = None, max_bytes: int | None = None):
        self.reader = reader
        self.folder = Path(folder or CACHE_FOLDER)
        self.max_bytes = MAX_CACHE_BYTES if max_bytes is None else max_bytes

    def about(self, base: str) -> dict | None:
        """The file's fulltext.json, or None where there's none or it's in a format this doesn't read."""
        try:
            data = json.loads(self.reader.fetch(base + ABOUT))
        except FileNotFoundError:
            return None
        except (ValueError, UnicodeDecodeError):
            return None
        if (not isinstance(data, dict) or data.get("format") != FORMAT or str(data.get("version")) not in VERSIONS
                or not isinstance(data.get("digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", data["digest"])):
            return None
        return data

    def open(self, base: str) -> tuple[sqlite3.Connection, dict] | None:
        """The town's file, opened read-only, and its meta; None where it has none. Raises FileError, or the Reader's
        ReadError, where there is one that couldn't be fetched, kept or read just now."""
        if not FTS5:
            return None
        about = self.about(base)
        if about is None:
            return None
        town = hashlib.sha256(base.encode()).hexdigest()[:16]
        named = self.folder / f"{town}-{about['digest']}.sqlite"
        with _LOCK:
            fetching = _FETCHING.setdefault(named, threading.Lock())
        # One fetch of a file at a time; other towns' searches don't wait for it, and this one waits only so long.
        if not fetching.acquire(timeout=FETCH_WAIT_SECONDS):
            raise FileError("its search file was still being fetched for another search")
        try:
            path = _KEPT_AS.get(named, named)
            if not path.exists():
                try:
                    size = int(about.get("database_bytes") or 0) or UNPACKED_PER_GZIPPED * int(about.get("bytes") or 0)
                except (TypeError, ValueError):
                    size = 0
                if size > self.max_bytes:
                    raise FileError("its search file is larger than this server keeps")
                self.folder.mkdir(parents=True, exist_ok=True)
                with _LOCK:
                    self._make_room(size)
                try:
                    path = self._fetch(base + FILE, town)
                except FileNotFoundError:
                    return None
                _KEPT_AS[named] = path
                # The town's files of other digests are let go.
                for old in self.folder.glob(f"{town}-*.sqlite"):
                    if old != path:
                        old.unlink(missing_ok=True)
        finally:
            fetching.release()
        try:
            os.utime(path)
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
            meta = dict(db.execute("SELECT key, value FROM meta"))
        except (OSError, sqlite3.Error) as error:
            path.unlink(missing_ok=True)
            raise FileError(f"its search file couldn't be read ({type(error).__name__})") from None
        if meta.get("format") != FORMAT or meta.get("version") not in VERSIONS:
            db.close()
            return None
        return db, meta

    def _fetch(self, url: str, town: str) -> Path:
        """Download and unpack the file, through a .part file, a piece at a time, and keep it under the digest its
        own meta gives: the file as it is, whichever fulltext.json was read."""
        part = self.folder / f"{town}.{os.getpid()}.{threading.get_ident()}.part"
        inflate = zlib.decompressobj(wbits=31)
        written = 0
        try:
            with open(part, "wb") as out:
                for chunk in self._pieces(url):
                    data = inflate.decompress(chunk)
                    written += len(data)
                    if written > self.max_bytes:
                        raise FileError("its search file is larger than this server keeps")
                    out.write(data)
                out.write(inflate.flush())
            if not inflate.eof:
                raise FileError("its search file was cut short")
            try:
                db = sqlite3.connect(f"file:{part}?mode=ro", uri=True)
                digest = dict(db.execute("SELECT key, value FROM meta")).get("digest") or ""
                db.close()
            except sqlite3.Error:
                raise FileError("its search file isn't a database this reads") from None
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise FileError("its search file has no digest")
            path = self.folder / f"{town}-{digest}.sqlite"
            part.replace(path)
            return path
        except zlib.error:
            raise FileError("its search file isn't a gzip file") from None
        except FileNotFoundError:
            raise
        except OSError as error:
            raise FileError(f"its search file couldn't be kept ({type(error).__name__})") from None
        finally:
            part.unlink(missing_ok=True)

    def _pieces(self, url: str):
        stream = getattr(self.reader, "stream", None)
        if stream is not None:
            yield from stream(url)
        else:
            yield self.reader.fetch(url)

    def _make_room(self, size: int) -> None:
        """Let go of the least recently used files, and parts left by requests cut off, until size more fits."""
        now = time.time()
        for part in self.folder.glob("*.part"):
            try:
                if now - part.stat().st_mtime > STALE_PART_SECONDS:
                    part.unlink(missing_ok=True)
            except OSError:
                pass
        files, writing = [], 0
        for part in self.folder.glob("*.part"):
            try:
                writing += part.stat().st_size
            except OSError:
                pass
        for p in self.folder.glob("*.sqlite"):
            try:
                st = p.stat()
                files.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
        # Parts still being written (another request's) take room too.
        total = sum(s for _, s, _ in files) + writing
        for _, s, p in sorted(files):
            if total + size <= self.max_bytes:
                break
            # A file another search has open stays readable to it: unlinking leaves it to that search.
            p.unlink(missing_ok=True)
            total -= s


def search(db: sqlite3.Connection, query: str, kind: str | None, start: str | None, end: str | None,
           board_words: list[str], sort: str, limit: int, matches,
           seconds: float | None = None) -> tuple[list[dict], int]:
    """The listings whose text matches query, within the kind, dates and board (each of board_words starting a
    word of its board or title, as matches(words, board, title) says), newest first or best match first: the first
    limit, each with an excerpt, and how many match in all, counted to MAX_MATCHES. Raises SearchTooLong past
    seconds (SEARCH_SECONDS if not given)."""
    seconds = SEARCH_SECONDS if seconds is None else seconds
    deadline = time.monotonic() + seconds
    db.set_progress_handler(lambda: time.monotonic() > deadline, PROGRESS_STEPS)
    try:
        return _search(db, query, kind, start, end, board_words, sort, limit, matches, deadline)
    except sqlite3.OperationalError as error:
        if time.monotonic() > deadline:
            raise SearchTooLong(f"its search file took longer than {seconds:g} seconds to search") from None
        raise error
    finally:
        db.set_progress_handler(None, 0)


def _search(db, query, kind, start, end, board_words, sort, limit, matches, deadline):
    db.create_function("board_has", 3, lambda words, board, title: matches(json.loads(words), board, title),
                       deterministic=True)
    where, args = ["fulltext MATCH ?"], [query]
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
    joined = "FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid WHERE " + " AND ".join(where)
    total = db.execute(f"SELECT count(*) FROM (SELECT 1 {joined} LIMIT {MAX_MATCHES})", args).fetchone()[0]
    order = "bm25(fulltext)" if sort == "best match" else "e.date DESC, e.meeting DESC, e.kind"
    # The page first, then its excerpts alone: an excerpt for every match would take seconds for a common word.
    page = db.execute(f"SELECT e.rowid, fulltext.rowid {joined} ORDER BY {order} LIMIT ?", [*args, limit]).fetchall()
    found = []
    for entry_id, text_id in page:
        cursor = db.execute("""
            SELECT t.sha256, e.key, e.meeting, e.kind, e.date, e.board, e.title, e.record, e.copy, e.text_from,
                   e.source, e.ocr_pages, e.converted_from FROM entries e JOIN texts t ON t.id = e.text_id
            WHERE e.rowid = ?""", (entry_id,))
        names = [c[0] for c in cursor.description]
        r = dict(zip(names, cursor.fetchone(), strict=True))
        r["ocr_pages"] = json.loads(r["ocr_pages"]) if r["ocr_pages"] else None
        found.append((text_id, r))
    # The page is found: its excerpts never lose it, whatever the time.
    db.set_progress_handler(None, 0)
    texts = dict(db.execute(f"SELECT id, text FROM texts WHERE id IN ({','.join('?' * len(page))})",
                            [text_id for _, text_id in page]))
    excerpts = _excerpts(query, texts, deadline)
    for text_id, r in found:
        r["excerpt"] = excerpts.get(text_id, "")
    return [r for _, r in found], total


def _excerpts(query: str, texts: dict[int, str], deadline: float) -> dict[int, str]:
    """Each text's excerpt for the query, by text id. Made in Python from the text: a snippet() in the file's own
    index loads every term the query matches in every text, once for each row, which for a common word or a short
    prefix takes seconds a row. A text where a term isn't found as written (a match by porter stem, "running" for
    "runs", or one with diacritics) is excerpted by snippet() in a small index of those texts alone, if there's time;
    otherwise from its start."""
    pattern = _pattern(query)
    needed = _needed(query)
    found, unplaced = {}, {}
    for text_id, text in texts.items():
        excerpt = _excerpt(text, pattern, needed=needed) if pattern else None
        if excerpt is None:
            unplaced[text_id] = text
        else:
            found[text_id] = excerpt
    if unplaced and time.monotonic() < deadline:
        page = sqlite3.connect(":memory:")
        page.set_progress_handler(lambda: time.monotonic() > deadline, PROGRESS_STEPS)
        try:
            page.execute(f"CREATE VIRTUAL TABLE page USING fts5(text, tokenize='{TOKENIZER}')")
            page.executemany("INSERT INTO page (rowid, text) VALUES (?, ?)", unplaced.items())
            found.update((rowid, " ".join(excerpt.split())) for rowid, excerpt in page.execute(
                "SELECT rowid, snippet(page, 0, '«', '»', '…', 32) FROM page WHERE page MATCH ?", (query,)))
        except sqlite3.OperationalError:
            pass  # past the deadline: these are excerpted from their start
        finally:
            page.close()
    for text_id, text in unplaced.items():
        if text_id not in found:
            found[text_id] = _around(text, 0, min(len(text), 2 * EXCERPT_CHARS), [])
    return found


def _pattern(query: str) -> re.Pattern | None:
    """A regular expression for the terms of a match_query() query, each its own group (t0, t1, ...): a phrase's
    words with anything not a word between them, a "term"* as a word that starts with it, a "term" whole."""
    found = []
    for term in terms(query):
        phrase, star = term.rstrip("*").strip('"'), term.endswith("*")
        words = phrase.split()
        if words:
            found.append(f"(?P<t{len(found)}>(?<![^\\W_])" + r"[\W_]+".join(map(re.escape, words))
                         + (r"[^\W_]*" if star else r"(?![^\W_])") + ")")
    return re.compile("|".join(found), re.IGNORECASE) if found else None


def _needed(query: str) -> list[set[str]]:
    """For each of a match_query()'s alternatives, the groups of _pattern() that a text holding it has."""
    index = {t: f"t{n}" for n, t in enumerate(t for t in terms(query) if t.rstrip("*").strip('"').split())}
    return [{index[t] for t in terms(part) if t in index} for part in query.split(" OR ")]


def _excerpt(text: str, pattern: re.Pattern, width: int = EXCERPT_CHARS,
             needed: list[set[str]] | None = None) -> str | None:
    """The stretch of text, about 2 × width characters, that holds the most of the query's terms (the first such),
    on one line, each match in it marked «like this»; None where a term isn't found in the text as written (with
    alternatives, needed: where none of them has all its terms found)."""
    hits = list(pattern.finditer(text))
    groups = {m.lastgroup for m in hits}
    if not any(need <= groups for need in (needed or [set(pattern.groupindex)])):
        return None
    # The window of hits with the most different terms: the first, of those with the most.
    best, best_at, seen, j = 0, (0, 0), {}, 0
    for i, first in enumerate(hits):
        while j < len(hits) and hits[j].end() - first.start() <= 2 * width:
            seen[hits[j].lastgroup] = seen.get(hits[j].lastgroup, 0) + 1
            j += 1
        if len(seen) > best:
            best, best_at = len(seen), (i, max(j, i + 1))
        if j > i:
            seen[first.lastgroup] -= 1
            if not seen[first.lastgroup]:
                del seen[first.lastgroup]
        else:
            j = i + 1
    inside = hits[best_at[0]:best_at[1]] if best else hits[:1]  # a match longer than the window stands alone
    span_start, span_end = inside[0].start(), inside[-1].end()
    spare = max(0, 2 * width - (span_end - span_start)) // 2
    return _around(text, max(0, span_start - spare), min(len(text), span_end + spare), inside)


def _around(text: str, start: int, end: int, marked: list[re.Match]) -> str:
    """text[start:end], cut back to whole words, on one line, with the matches marked «like this»."""
    first = marked[0].start() if marked else end
    last = marked[-1].end() if marked else start
    if start > 0 and not text[start - 1].isspace():
        space = re.search(r"\s", text[start:first])
        start = start + space.end() if space else first
    if end < len(text) and not text[end].isspace():
        space = [m.start() for m in re.finditer(r"\s", text[last:end])]
        end = last + space[-1] if space else last
    parts, at = [], start
    for m in marked:
        parts += [text[at:m.start()], "«", m.group(0), "»"]
        at = m.end()
    parts.append(text[at:end])
    return ("…" if start else "") + " ".join("".join(parts).split()) + ("…" if end < len(text) else "")
