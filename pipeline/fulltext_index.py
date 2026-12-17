"""A town's full-text search file: every document its archive lists with text, in one SQLite FTS5 database.

The document archive (pipeline/document_archive.py) keeps the text of each document a town's meetings have: the
agendas and minutes its data holds and those beyond it, the packets posted beside its agendas, and its recordings'
machine transcripts, each under archive/text/<sha256>.txt and listed in archive/manifests/<year>.json. This builds one file from them, for a reader
that searches a town's documents (the meetings MCP server) without reading every text:

  archive/search/fulltext.sqlite.gz   gzipped SQLite, served with a five-minute Cache-Control (SEARCH_CACHE)
  archive/search/fulltext.json        what it holds and its digest, written after it

It's built at the end of each archive run, from the manifests as the run left them, and rebuilt whole, so a document
the manifests no longer list is gone from it the same night. A text the last file already has, for the same sha256,
and read the same way, is taken from it rather than read again, so a night reads only the texts that are new. It's
written only when what it holds has changed (its digest, kept in fulltext.json, which a night reads first).

Tables, format FORMAT, version VERSION (in meta):
- meta(key, value): format, version, town, built_at, digest, documents (texts), entries.
- texts(id, sha256, reading, text): each text once, with how it was read (reading()).
- fulltext: an FTS5 index of texts.text (porter stemming, unicode61, diacritics folded), external content.
- entries(text_id, key, meeting, kind, date, board, title, record, copy, text_from, source, ocr_pages,
  converted_from): each listing of a text, one per meeting and kind; source is "site" (a document the town's site
  holds), "archive" (one beyond it) or "recording" (a machine transcript); copy is the file's path under the town's
  prefix (archive/pdf/<sha256>.pdf, or the site's agendas/<file>, minutes/<file>, transcripts/<file>).

The file holds only what the archive's public files hold: the town's own documents and their texts.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import shutil
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from pipeline.http import FetchError, dry_run

FORMAT, VERSION = "publick-fulltext", 1
SEARCH_FOLDER = "archive/search"
SEARCH_FILE = "fulltext.sqlite.gz"
# What the file holds and its digest, written after it: a night with nothing new reads this alone.
SEARCH_ABOUT = "fulltext.json"
# Rewritten when it changes: a reader sees the new file within minutes, not a year.
SEARCH_CACHE = "public, max-age=300"
TOKENIZER = "porter unicode61 remove_diacritics 2"
FIELDS = ("meeting", "kind", "date", "board", "title")
# Texts read at once from the bucket.
READERS = 8


def source_of(entry: dict) -> str:
    """Where a listed document comes from: the site's own, a recording's transcript, or the archive's."""
    if entry.get("kind") == "transcript":
        return "recording"
    return "site" if entry.get("held") else "archive"


def copy_of(entry: dict) -> str | None:
    """The file's path under the town's prefix: the archive's PDF, or the site's own file."""
    if entry.get("held"):
        return entry["held"]
    return f"archive/{entry['pdf']}" if entry.get("pdf") else None


def listed(manifests: list[dict]) -> list[dict]:
    """Each listing with text, once for each meeting, kind and file (the site's own listing where there are two: a
    link to a file the site holds, and the held file), newest first."""
    best: dict[tuple, dict] = {}
    for manifest in manifests:
        for key, entry in sorted((manifest.get("documents") or {}).items()):
            if not isinstance(entry, dict) or not entry.get("sha256") or not entry.get("text"):
                continue
            k = (entry.get("meeting"), entry.get("kind"), entry["sha256"])
            if k not in best or (entry.get("held") and not best[k].get("held")):
                best[k] = {**entry, "key": key}
    found = list(best.values())
    found.sort(key=lambda e: (e.get("date") or "", e.get("meeting") or "", e.get("kind") or ""), reverse=True)
    return found


def reading(entry: dict) -> str:
    """How a listing's text was read, which a text read again under the same sha256 changes (a scan's stamp giving
    way to a reading of it): a text is taken from the last file only for the same reading."""
    return f"{entry.get('text_from')}|{bool(entry.get('short_text'))}"


def digest(entries: list[dict]) -> str:
    """What a file built from these listings holds: every field it keeps, each text's sha256 and reading, and the
    index's format, so an unchanged night writes nothing and any change is built."""
    rows = [[e["key"], e["sha256"], reading(e), source_of(e), copy_of(e), e.get("source_url"), e.get("ocr_pages"),
             e.get("converted_from"), *(e.get(f) for f in FIELDS)] for e in entries]
    return hashlib.sha256(json.dumps([FORMAT, VERSION, TOKENIZER, rows], sort_keys=True).encode()).hexdigest()


def previous_texts(gz: bytes | None, wanted: dict[str, str]) -> dict[str, str]:
    """Of the texts wanted (sha256 to reading), those the last file holds for the same reading; none for no file, a
    file of another format, or one that can't be read."""
    if not gz or not wanted:
        return {}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "last.sqlite"
        try:
            with gzip.open(io.BytesIO(gz)) as source, open(path, "wb") as out:
                shutil.copyfileobj(source, out, 1 << 20)
            db = sqlite3.connect(path)
            try:
                meta = dict(db.execute("SELECT key, value FROM meta"))
                if meta.get("format") != FORMAT or str(meta.get("version")) != str(VERSION):
                    return {}
                found = {}
                for sha, how, text in db.execute("SELECT sha256, reading, text FROM texts"):
                    if wanted.get(sha) == how:
                        found[sha] = text
                return found
            finally:
                db.close()
        except Exception:  # a damaged or foreign file: every text is read again
            return {}


def build(path: Path, town: str, entries: list[dict], texts: dict[str, str], built_at: str, digest_: str) -> dict:
    """Write the database to path from the listings and their texts (sha256 to text). A listing whose text isn't
    in texts is left out. Gives what it holds."""
    db = sqlite3.connect(path)
    try:
        db.executescript(f"""
            PRAGMA journal_mode = OFF;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE texts (id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, reading TEXT NOT NULL,
                                text TEXT NOT NULL);
            CREATE VIRTUAL TABLE fulltext USING fts5(text, content='texts', content_rowid='id',
                                                     tokenize='{TOKENIZER}');
            CREATE TABLE entries (text_id INTEGER NOT NULL REFERENCES texts(id), key TEXT NOT NULL, meeting TEXT,
                                  kind TEXT, date TEXT, board TEXT, title TEXT, record TEXT, copy TEXT,
                                  text_from TEXT, source TEXT, ocr_pages TEXT, converted_from TEXT);
        """)
        ids, count = {}, 0
        for e in entries:
            sha = e["sha256"]
            if sha not in texts:
                continue
            if sha not in ids:
                ids[sha] = db.execute("INSERT INTO texts (sha256, reading, text) VALUES (?, ?, ?)",
                                      (sha, reading(e), texts[sha])).lastrowid
            db.execute("INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (ids[sha], e["key"], *(e.get(f) for f in FIELDS), e.get("source_url"), copy_of(e),
                        e.get("text_from"), source_of(e),
                        json.dumps(e["ocr_pages"]) if e.get("ocr_pages") else None, e.get("converted_from")))
            count += 1
        db.execute("INSERT INTO fulltext (fulltext) VALUES ('rebuild')")
        db.execute("INSERT INTO fulltext (fulltext) VALUES ('optimize')")
        db.execute("CREATE INDEX entries_date ON entries (date)")
        db.execute("CREATE INDEX entries_text ON entries (text_id)")
        about = {"format": FORMAT, "version": VERSION, "town": town, "built_at": built_at, "digest": digest_,
                 "documents": len(ids), "entries": count}
        db.executemany("INSERT INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in about.items()])
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()
    return about


def update(archive, town: str, now: datetime) -> dict:
    """Build the town's search file from its archive (document_archive.ArchiveStore) and save it if it changed. Gives
    a summary: whether it was written, what it holds, the texts read, and any errors. A text that can't be read
    leaves its document out of tonight's file; the next night reads it again.

    The file's digest is kept beside it too, in SEARCH_ABOUT, written after it, so an unchanged night reads that
    small file alone. The file is read only to take the texts it already has."""
    if dry_run():
        # A dry run lists no manifests (ArchiveStore.manifest_years()): it has nothing to build from.
        return {"written": False, "skipped": "a dry run", "errors": []}
    manifests = [archive.read_manifest(year) for year in archive.manifest_years()]
    entries = listed(manifests)
    want = digest(entries)
    summary = {"written": False, "documents": len({e["sha256"] for e in entries}), "entries": len(entries),
               "texts_read": 0, "errors": []}
    try:
        about = json.loads(archive.storage.get(SEARCH_FOLDER, SEARCH_ABOUT))
    except (FetchError, ValueError, UnicodeDecodeError):
        about = {}
    if isinstance(about, dict) and about.get("digest") == want:
        return summary
    needed = {e["sha256"]: e for e in entries}
    try:
        last = archive.storage.get(SEARCH_FOLDER, SEARCH_FILE)
    except FetchError:
        last = None
    kept = previous_texts(last, {sha: reading(e) for sha, e in needed.items()})
    del last
    def read(e: dict):
        try:
            return e["sha256"], archive.storage.get("archive", e["text"]).decode("utf-8", "replace"), None
        except FetchError as error:
            return e["sha256"], None, f"archive/{e['text']}: {error}"

    # New texts, a few at a time: a town's first file reads them all.
    with ThreadPoolExecutor(max_workers=READERS) as pool:
        for sha, text, error in pool.map(read, [e for sha, e in needed.items() if sha not in kept]):
            if error:
                summary["errors"].append(error)
            else:
                kept[sha] = text
                summary["texts_read"] += 1
    # A text left unread changes what the file holds: its digest says so, so the next night builds it again.
    built_digest = want if len(kept) == len(needed) else digest([e for e in entries if e["sha256"] in kept])
    with tempfile.TemporaryDirectory() as folder:
        path, packed = Path(folder) / "fulltext.sqlite", Path(folder) / "fulltext.sqlite.gz"
        built = build(path, town, entries, kept, now.isoformat(timespec="seconds"), built_digest)
        kept.clear()
        unpacked = path.stat().st_size
        with open(path, "rb") as source, gzip.GzipFile(packed, "wb", 6, mtime=0) as out:
            shutil.copyfileobj(source, out, 1 << 20)
        body = packed.read_bytes()
    archive.storage.put(SEARCH_FOLDER, SEARCH_FILE, body, cache_control=SEARCH_CACHE)
    about = {"format": FORMAT, "version": VERSION, "digest": built_digest, "built_at": built["built_at"],
             "bytes": len(body), "database_bytes": unpacked, "documents": built["documents"],
             "entries": built["entries"]}
    archive.storage.put(SEARCH_FOLDER, SEARCH_ABOUT, json.dumps(about, indent=1).encode(), cache_control=SEARCH_CACHE)
    summary.update(written=True, bytes=len(body), documents=built["documents"], entries=built["entries"])
    return summary
