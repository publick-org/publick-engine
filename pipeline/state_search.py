"""A state's search files, merged from its towns' own search files (pipeline/fulltext_index.py), so one search can
cover every town of a state.

A state has two files, rebuilt at different paces:

  base   every town's documents, rebuilt whole now and then (build_base)
  delta  what changed since the base: each listing that's new or changed, and a list of the base's listings that are
         gone or changed (build_delta), rebuilt from the towns' files each night

A reader searches both (pipeline/state_query.py): the base without its gone listings, and the delta. The base's
manifest (manifest()) lists each listing's fingerprint by town and key, so a delta is built from the base's manifest
and the towns' files alone, without the base.

Tables, format FORMAT, version VERSION (in meta), in both files:
- meta(key, value): format, version, kind ("base" or "delta"), state, built_at, digest, towns, documents (texts),
  entries; a delta's base (the base's digest).
- towns(id, slug, digest, built_at): each town file merged, under the name the meetings server gives the town.
- texts(id, sha256, reading, text): each text once, shared by every town that lists it.
- fulltext: an FTS5 index of texts.text, external content, with the town files' tokenizer.
- entries(town_id, text_id, key, meeting, kind, date, board, title, record, copy, text_from, source, ocr_pages,
  converted_from): each town file's listings, with its town.
- gone(town, key): in a delta, the base's listings it replaces or removes; empty in a base.

A file is written once under a name of its own and never changed, so a reader can open it immutable.

    python -m pipeline.state_search base OUT STATE SLUG=TOWN_FILE ...
    python -m pipeline.state_search delta OUT STATE --manifest BASE_MANIFEST SLUG=TOWN_FILE ...
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline import fulltext_index

FORMAT, VERSION = "publick-statesearch", 1
MANIFEST_FORMAT = "publick-statesearch-manifest"
TOKENIZER = fulltext_index.TOKENIZER
# The town files' columns, after text_id, as fulltext_index.build() writes them.
COLUMNS = ("key", "meeting", "kind", "date", "board", "title", "record", "copy", "text_from", "source", "ocr_pages",
           "converted_from")
# SQLite's page cache while building, in KiB (negative: kibibytes).
CACHE_KIB = 262144


class TownFileError(ValueError):
    """A town's search file that isn't one this reads: it's left out, and named."""


def town_about(path: Path) -> dict:
    """A town file's meta, checked: its format and version are fulltext_index's, and it has a digest."""
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta"))
        finally:
            db.close()
    except sqlite3.Error as e:
        raise TownFileError(f"{path.name}: not a search file ({e})") from None
    if meta.get("format") != fulltext_index.FORMAT or meta.get("version") != str(fulltext_index.VERSION):
        raise TownFileError(f"{path.name}: format {meta.get('format')} {meta.get('version')}, not "
                            f"{fulltext_index.FORMAT} {fulltext_index.VERSION}")
    if not meta.get("digest"):
        raise TownFileError(f"{path.name}: no digest")
    return meta


def digest(towns: dict[str, str], base: str | None = None) -> str:
    """A state file's digest: its towns' slugs and their files' digests, and a delta's base, so the same towns give
    the same name and any town's change gives another."""
    return hashlib.sha256(json.dumps([FORMAT, VERSION, base, sorted(towns.items())]).encode()).hexdigest()


def fingerprint(row: tuple) -> str:
    """A listing's fingerprint: its text's sha256 and reading and every column, so any change shows."""
    return hashlib.sha256(json.dumps(row, default=str).encode()).hexdigest()[:32]


def _create(db: sqlite3.Connection) -> None:
    db.executescript(f"""
        PRAGMA journal_mode = OFF;
        PRAGMA synchronous = OFF;
        PRAGMA cache_size = -{CACHE_KIB};
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE towns (id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, digest TEXT, built_at TEXT);
        CREATE TABLE texts (id INTEGER PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, reading TEXT NOT NULL,
                            text TEXT NOT NULL);
        CREATE VIRTUAL TABLE fulltext USING fts5(text, content='texts', content_rowid='id', tokenize='{TOKENIZER}');
        CREATE TABLE entries (town_id INTEGER NOT NULL, text_id INTEGER NOT NULL, key TEXT NOT NULL, meeting TEXT,
                              kind TEXT, date TEXT, board TEXT, title TEXT, record TEXT, copy TEXT, text_from TEXT,
                              source TEXT, ocr_pages TEXT, converted_from TEXT);
        CREATE TABLE gone (town TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY (town, key)) WITHOUT ROWID;
    """)


def _town_rows(db: sqlite3.Connection) -> list[tuple]:
    """The attached town file's listings: (key, sha256, reading, the other columns...)."""
    cols = ", ".join(f"e.{c}" for c in COLUMNS[1:])
    return db.execute(f"SELECT e.key, s.sha256, s.reading, {cols} FROM t.entries e JOIN t.texts s ON s.id = e.text_id"
                      ).fetchall()


def _add(db: sqlite3.Connection, slug: str, meta: dict, keys: set[str] | None) -> dict[str, str]:
    """Copy the attached town file's listings in (only those whose key is in keys, unless keys is None), with their
    texts, under the town; gives every listing's fingerprint by key."""
    town_id = db.execute("INSERT INTO towns (slug, digest, built_at) VALUES (?, ?, ?)",
                         (slug, meta.get("digest"), meta.get("built_at"))).lastrowid
    rows = _town_rows(db)
    prints = {r[0]: fingerprint(r) for r in rows}
    wanted = None if keys is None else [k for k in prints if k in keys]
    if wanted is not None and not wanted:
        return prints
    db.execute("CREATE TEMP TABLE IF NOT EXISTS wanted (key TEXT PRIMARY KEY) WITHOUT ROWID")
    db.execute("DELETE FROM temp.wanted")
    if wanted is not None:
        db.executemany("INSERT INTO temp.wanted VALUES (?)", [(k,) for k in wanted])
    only = "" if wanted is None else "WHERE e.key IN (SELECT key FROM temp.wanted)"
    db.execute(f"""INSERT OR IGNORE INTO texts (sha256, reading, text)
                   SELECT s.sha256, s.reading, s.text FROM t.entries e JOIN t.texts s ON s.id = e.text_id {only}""")
    cols = ", ".join(COLUMNS)
    db.execute(f"""INSERT INTO entries (town_id, text_id, {cols})
                   SELECT ?, m.id, {', '.join('e.' + c for c in COLUMNS)}
                   FROM t.entries e JOIN t.texts s ON s.id = e.text_id JOIN main.texts m ON m.sha256 = s.sha256
                   {only}""", (town_id,))
    return prints


def _finish(db: sqlite3.Connection, about: dict) -> dict:
    """Index, describe and compact the file; gives its meta."""
    db.execute("INSERT INTO fulltext (fulltext) VALUES ('rebuild')")
    db.execute("INSERT INTO fulltext (fulltext) VALUES ('optimize')")
    db.execute("CREATE INDEX entries_text ON entries (text_id)")
    db.execute("CREATE INDEX entries_date ON entries (date)")
    db.execute("CREATE INDEX entries_town_key ON entries (town_id, key)")
    about = {**about, "towns": db.execute("SELECT count(*) FROM towns").fetchone()[0],
             "documents": db.execute("SELECT count(*) FROM texts").fetchone()[0],
             "entries": db.execute("SELECT count(*) FROM entries").fetchone()[0]}
    db.executemany("INSERT INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in about.items() if v is not None])
    db.execute("VACUUM")
    return about


def _towns(files: dict[str, Path], problems: list[str]) -> dict[str, tuple[Path, dict]]:
    """The town files that can be read, by slug; the others named in problems and left out."""
    out = {}
    for slug, path in sorted(files.items()):
        try:
            out[slug] = (path, town_about(path))
        except TownFileError as e:
            problems.append(f"{slug}: {e}")
    return out


def build_base(out: Path, state: str, files: dict[str, Path], problems: list[str],
               built_at: str | None = None) -> tuple[dict, dict]:
    """Merge the towns' files (by slug) into a base at out. Gives its meta and its manifest."""
    towns = _towns(files, problems)
    out.unlink(missing_ok=True)
    db = sqlite3.connect(out.resolve().as_uri(), uri=True, isolation_level=None)
    prints: dict[str, dict[str, str]] = {}
    try:
        _create(db)
        for slug, (path, meta) in towns.items():
            db.execute("ATTACH ? AS t", (path.resolve().as_uri() + "?mode=ro",))
            db.execute("BEGIN")
            try:
                prints[slug] = _add(db, slug, meta, None)
                db.execute("COMMIT")
            finally:
                db.execute("DETACH t")
        state_digest = digest({s: m["digest"] for s, (_, m) in towns.items()})
        about = _finish(db, {"format": FORMAT, "version": VERSION, "kind": "base", "state": state.upper(),
                             "built_at": built_at or _now(), "digest": state_digest})
    finally:
        db.close()
    return about, {"format": MANIFEST_FORMAT, "version": VERSION, "state": state.upper(), "digest": state_digest,
                   "built_at": about["built_at"], "entries": about["entries"], "towns": prints}


def build_delta(out: Path, state: str, manifest: dict, files: dict[str, Path], problems: list[str],
                built_at: str | None = None) -> dict:
    """What changed since the base whose manifest is given, from the towns' files (by slug), as a delta at out:
    each listing new or changed since the base, and in gone, each of the base's listings changed or no longer listed
    (a town no longer given: all of its). Gives its meta, with changed (the delta's listings) and gone counted.

    A town file that can't be read is left out of the delta and its base listings kept, as the base has them."""
    if manifest.get("format") != MANIFEST_FORMAT or manifest.get("version") != VERSION:
        raise ValueError(f"not a manifest this reads: {manifest.get('format')} {manifest.get('version')}")
    unreadable = {s for s in files}
    towns = _towns(files, problems)
    unreadable -= set(towns)
    base_towns: dict[str, dict[str, str]] = manifest.get("towns") or {}
    out.unlink(missing_ok=True)
    db = sqlite3.connect(out.resolve().as_uri(), uri=True, isolation_level=None)
    gone: list[tuple[str, str]] = []
    try:
        _create(db)
        for slug, (path, meta) in towns.items():
            before = base_towns.get(slug) or {}
            db.execute("ATTACH ? AS t", (path.resolve().as_uri() + "?mode=ro",))
            db.execute("BEGIN")
            try:
                now = {r[0]: fingerprint(r) for r in _town_rows(db)}
                changed = {k for k, fp in now.items() if before.get(k) != fp}
                gone += [(slug, k) for k, fp in before.items() if now.get(k) != fp]
                if changed:
                    _add(db, slug, meta, changed)
                db.execute("COMMIT")
            finally:
                db.execute("DETACH t")
        # A town the base has that isn't given tonight, and isn't one whose file couldn't be read: all of its
        # listings are gone.
        for slug, before in base_towns.items():
            if slug not in towns and slug not in unreadable:
                gone += [(slug, k) for k in before]
        db.executemany("INSERT INTO gone VALUES (?, ?)", gone)
        state_digest = digest({s: m["digest"] for s, (_, m) in towns.items()}, manifest["digest"])
        about = _finish(db, {"format": FORMAT, "version": VERSION, "kind": "delta", "state": state.upper(),
                             "built_at": built_at or _now(), "digest": state_digest, "base": manifest["digest"],
                             "gone": len(gone)})
    finally:
        db.close()
    return about


def manifest_bytes(manifest: dict) -> bytes:
    """A manifest, gzipped JSON, as it's kept beside its base."""
    return gzip.compress(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode(), 6)


def read_manifest(body: bytes) -> dict:
    return json.loads(gzip.decompress(body))


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _files(pairs: list[str]) -> dict[str, Path]:
    out = {}
    for pair in pairs:
        slug, sep, path = pair.partition("=")
        if not sep or not slug or not path:
            raise SystemExit(f"not SLUG=FILE: {pair}")
        out[slug] = Path(path)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="kind", required=True)
    base = sub.add_parser("base", help="merge the towns' files into a base, and write its manifest beside it")
    delta = sub.add_parser("delta", help="build what changed since a base, from its manifest")
    for s in (base, delta):
        s.add_argument("out", type=Path)
        s.add_argument("state")
        s.add_argument("towns", nargs="+", metavar="SLUG=TOWN_FILE")
    delta.add_argument("--manifest", required=True, type=Path)
    a = p.parse_args(argv)
    problems: list[str] = []
    if a.kind == "base":
        about, manifest = build_base(a.out, a.state, _files(a.towns), problems)
        a.out.with_suffix(".manifest.json.gz").write_bytes(manifest_bytes(manifest))
    else:
        about = build_delta(a.out, a.state, read_manifest(a.manifest.read_bytes()), _files(a.towns), problems)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    print(json.dumps(about))
    return 0


if __name__ == "__main__":
    sys.exit(main())
