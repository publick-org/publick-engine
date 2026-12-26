"""A state's search files, merged from its towns' own search files (pipeline/fulltext_index.py), so one search can
cover every town of a state.

A state has two files, rebuilt at different paces:

  base   every town's documents, rebuilt whole now and then (build_base)
  delta  what changed since the base: each listing that's new or changed, and a list of the base's listings that are
         gone or changed (build_delta), rebuilt each night

A reader searches both: the base without the delta's gone listings, and the delta. The base's manifest (from
build_base) gives each town's file digest and each listing's fingerprint, so a delta is built from the manifest and
the towns' files alone, without the base. Only the towns whose file changed since the last delta need be given: a
town not given keeps what the last delta (of the same base) had for it, or, with none, what the base has. A town is
taken out only when it's named as removed, never for being missing.

Tables, format FORMAT, version VERSION (in meta), in both files:
- meta(key, value): format, version, kind ("base" or "delta"), state, built_at, digest, towns, documents (texts),
  entries; a delta's base (the base's digest) and gone (its count).
- towns(id, slug, digest, built_at): each town file merged, under the name the meetings server gives the town; in a
  delta, each town that differs from the base.
- texts(id, sha256, reading, text): each text once for each way it was read, shared by every town that lists it.
- fulltext: an FTS5 index of texts.text, external content, with the town files' tokenizer.
- entries(town_id, text_id, key, meeting, kind, date, board, title, record, copy, text_from, source, ocr_pages,
  converted_from): each town file's listings, with its town.
- gone(town, key): in a delta, the base's listings it replaces or removes; empty in a base.
- decision_towns(id, slug, digest): each town whose decisions (its site's decisions.csv, meetings_query.DECISIONS_PATH)
  the file holds, with the digest of the file they were read from (NO_DECISIONS for a site with none); in a delta,
  each town whose decisions differ from the base's, which stand for the base's whole.
- decisions(id, town_id, meeting_date, board, kind, decision, meeting_url, minutes_url, source, recording_url,
  document_sha256, words): each town's decisions.csv rows, in the file's order, and words, the decision and the
  board in lower case, as the meetings server matches words in them (meetings_query._has_all()).

A file built with no decisions given has the two tables empty, and no "decisions" in its meta or manifest: a reader
takes it as holding none, as it does a base or delta from a release before them, which has neither table.

A file is built aside (.part) and renamed into place, and its name should never be reused: a reader opens it
immutable.

    python -m pipeline.state_search base OUT STATE SLUG=TOWN_FILE ...
    python -m pipeline.state_search delta OUT STATE --manifest MANIFEST [--previous DELTA] [--removed SLUG ...]
        SLUG=TOWN_FILE ...
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline import fulltext_index
from pipeline.meetings_query import DECISION_COLUMNS

FORMAT, VERSION = "publick-statesearch", 1
MANIFEST_FORMAT = "publick-statesearch-manifest"
TOKENIZER = fulltext_index.TOKENIZER
# The town files' columns, after text_id, as fulltext_index.build() writes them.
COLUMNS = ("key", "meeting", "kind", "date", "board", "title", "record", "copy", "text_from", "source", "ocr_pages",
           "converted_from")
# A town's decisions digest where its site has no decisions.csv: held, with none.
NO_DECISIONS = "none"
# SQLite's page cache while building, in KiB.
CACHE_KIB = 262144


class TownFileError(ValueError):
    """A town's search file that isn't one this reads: it's left out, and named."""


def _uri(path: Path, mode: str = "ro") -> str:
    return f"{path.resolve().as_uri()}?mode={mode}"


def town_about(path: Path) -> dict:
    """A town file's meta, checked: its format and version are fulltext_index's, and it has a digest."""
    try:
        db = sqlite3.connect(_uri(path), uri=True)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta"))
        finally:
            db.close()
    except sqlite3.Error as e:
        raise TownFileError(f"not a search file ({e})") from None
    if meta.get("format") != fulltext_index.FORMAT or meta.get("version") != str(fulltext_index.VERSION):
        raise TownFileError(f"format {meta.get('format')} {meta.get('version')}, not "
                            f"{fulltext_index.FORMAT} {fulltext_index.VERSION}")
    if not meta.get("digest"):
        raise TownFileError("no digest")
    return meta


def digest(parts) -> str:
    """A state file's digest, from what decided its content (its towns' digests, and a delta's base, removed towns
    and towns carried from the last delta), so the same inputs give the same name and any change another."""
    return hashlib.sha256(json.dumps([FORMAT, VERSION, parts], sort_keys=True).encode()).hexdigest()


def _fingerprints(rows: list[tuple]) -> dict[str, str]:
    """Each key's fingerprint: its rows' (text sha256, reading, every column), in order, so any change shows, a key
    listed twice included."""
    by_key: dict[str, list[str]] = {}
    for r in rows:
        by_key.setdefault(r[0], []).append(json.dumps(r, default=str))
    return {k: hashlib.sha256("\n".join(sorted(v)).encode()).hexdigest()[:32] for k, v in by_key.items()}


def _create(db: sqlite3.Connection) -> None:
    db.executescript(f"""
        PRAGMA journal_mode = MEMORY;
        PRAGMA synchronous = OFF;
        PRAGMA cache_size = -{CACHE_KIB};
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE towns (id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, digest TEXT, built_at TEXT);
        CREATE TABLE texts (id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, reading TEXT NOT NULL, text TEXT NOT NULL,
                            UNIQUE (sha256, reading));
        CREATE VIRTUAL TABLE fulltext USING fts5(text, content='texts', content_rowid='id', tokenize='{TOKENIZER}');
        CREATE TABLE entries (town_id INTEGER NOT NULL, text_id INTEGER NOT NULL, key TEXT NOT NULL, meeting TEXT,
                              kind TEXT, date TEXT, board TEXT, title TEXT, record TEXT, copy TEXT, text_from TEXT,
                              source TEXT, ocr_pages TEXT, converted_from TEXT);
        CREATE TABLE gone (town TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY (town, key)) WITHOUT ROWID;
        CREATE TABLE decision_towns (id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, digest TEXT NOT NULL);
        CREATE TABLE decisions (id INTEGER PRIMARY KEY, town_id INTEGER NOT NULL,
                                {', '.join(f'{c} TEXT' for c in DECISION_COLUMNS)}, words TEXT NOT NULL);
        CREATE TEMP TABLE wanted (key TEXT PRIMARY KEY) WITHOUT ROWID;
    """)


def _town_rows(db: sqlite3.Connection, schema: str = "t") -> list[tuple]:
    """A town file's listings: (key, sha256, reading, the other columns...)."""
    cols = ", ".join(f"e.{c}" for c in COLUMNS[1:])
    return db.execute(f"SELECT e.key, s.sha256, s.reading, {cols} "
                      f"FROM {schema}.entries e JOIN {schema}.texts s ON s.id = e.text_id").fetchall()


def _copy(db: sqlite3.Connection, schema: str, town_id: int, where: str, args: tuple = ()) -> None:
    """Copy the listings of schema (an attached file) that match where, with their texts, under town_id."""
    db.execute(f"""INSERT OR IGNORE INTO texts (sha256, reading, text)
                   SELECT s.sha256, s.reading, s.text FROM {schema}.entries e JOIN {schema}.texts s ON s.id = e.text_id
                   WHERE {where}""", args)
    db.execute(f"""INSERT INTO entries (town_id, text_id, {', '.join(COLUMNS)})
                   SELECT ?, m.id, {', '.join('e.' + c for c in COLUMNS)}
                   FROM {schema}.entries e JOIN {schema}.texts s ON s.id = e.text_id
                   JOIN main.texts m ON m.sha256 = s.sha256 AND m.reading = s.reading
                   WHERE {where}""", (town_id, *args))


class _Attached:
    """A town file attached as t for one transaction: committed if all goes well, rolled back if not, and detached
    either way, so a damaged file leaves nothing behind."""

    def __init__(self, db: sqlite3.Connection, path: Path):
        self.db, self.path = db, path

    def __enter__(self):
        self.db.execute("ATTACH ? AS t", (_uri(self.path),))
        self.db.execute("BEGIN")
        return self.db

    def __exit__(self, kind, error, trace):
        self.db.execute("COMMIT" if error is None else "ROLLBACK")
        self.db.execute("DETACH t")
        return False


def decisions_digest(path: Path | None) -> str:
    """The digest of a town's decisions.csv, or NO_DECISIONS for a site with none."""
    if path is None:
        return NO_DECISIONS
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def decision_rows(path: Path | None) -> list[tuple]:
    """A decisions.csv's rows, as the decisions table has them (DECISION_COLUMNS, then words); none for no file.
    ValueError for a file that isn't one (not UTF-8, or not CSV)."""
    if path is None:
        return []
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"its decisions.csv can't be read ({type(e).__name__})") from None
    return [(*(r.get(c) or None for c in DECISION_COLUMNS),
             " ".join(str(f) for f in (r.get("decision"), r.get("board")) if f).lower()) for r in rows]


def _add_decisions(db: sqlite3.Connection, slug: str, digest_: str, rows: list[tuple]) -> None:
    town_id = db.execute("INSERT INTO decision_towns (slug, digest) VALUES (?, ?)", (slug, digest_)).lastrowid
    db.executemany(f"INSERT INTO decisions (town_id, {', '.join(DECISION_COLUMNS)}, words) "
                   f"VALUES (?, {', '.join('?' * (len(DECISION_COLUMNS) + 1))})", [(town_id, *r) for r in rows])


def _write_decisions(db: sqlite3.Connection, decisions: dict[str, Path | None], problems: list[str],
                     wanted=lambda slug, digest_: True) -> dict[str, str]:
    """Write each town's decisions (slug: its decisions.csv, None for a site with none) whose digest wanted takes, one
    town at a time. Gives the digest of each town read (written or not); a file that can't be read is named in
    problems and left out."""
    read = {}
    db.execute("BEGIN")
    try:
        for slug, path in sorted(decisions.items()):
            digest_ = decisions_digest(path)
            if wanted(slug, digest_):
                try:
                    rows = decision_rows(path)
                except ValueError as e:
                    problems.append(f"{slug}: {e}")
                    continue
                _add_decisions(db, slug, digest_, rows)
            read[slug] = digest_
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return read


def _finish(db: sqlite3.Connection, about: dict) -> dict:
    """Index, describe and compact the file; gives its meta."""
    # The journal is held in memory (_create), and VACUUM would copy the whole file into it. Nothing is rolled back
    # from here on: a build that fails leaves only the .part file, which is never read.
    db.execute("PRAGMA journal_mode = OFF")
    db.execute("INSERT INTO fulltext (fulltext) VALUES ('rebuild')")
    db.execute("INSERT INTO fulltext (fulltext) VALUES ('optimize')")
    db.execute("CREATE INDEX entries_text ON entries (text_id)")
    db.execute("CREATE INDEX entries_date ON entries (date)")
    db.execute("CREATE INDEX entries_town_key ON entries (town_id, key)")
    db.execute("CREATE INDEX decisions_town ON decisions (town_id)")
    about = {**about, "towns": db.execute("SELECT count(*) FROM towns").fetchone()[0],
             "documents": db.execute("SELECT count(*) FROM texts").fetchone()[0],
             "entries": db.execute("SELECT count(*) FROM entries").fetchone()[0]}
    db.executemany("INSERT INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in about.items() if v is not None])
    db.execute("VACUUM")
    return about


def _open_aside(out: Path) -> tuple[sqlite3.Connection, Path]:
    part = out.with_name(out.name + ".part")
    part.unlink(missing_ok=True)
    db = sqlite3.connect(_uri(part, "rwc"), uri=True, isolation_level=None)
    _create(db)
    return db, part


def build_base(out: Path, state: str, files: dict[str, Path], problems: list[str],
               built_at: str | None = None, decisions: dict[str, Path | None] | None = None) -> tuple[dict, dict]:
    """Merge the towns' files (by slug) into a base at out, with the towns' decisions, where given (slug: its
    decisions.csv, None for a site with none). A file that can't be read is named in problems and left out. Gives
    the base's meta and its manifest."""
    db, part = _open_aside(out)
    towns: dict[str, dict] = {}
    try:
        for slug, path in sorted(files.items()):
            try:
                meta = town_about(path)
                with _Attached(db, path):
                    town_id = db.execute("INSERT INTO towns (slug, digest, built_at) VALUES (?, ?, ?)",
                                         (slug, meta["digest"], meta.get("built_at"))).lastrowid
                    prints = _fingerprints(_town_rows(db))
                    _copy(db, "t", town_id, "1")
            except (TownFileError, sqlite3.Error) as e:
                problems.append(f"{slug}: {e}")
                continue
            towns[slug] = {"digest": meta["digest"], "prints": prints}
        parts = {"towns": {s: t["digest"] for s, t in towns.items()}}
        if decisions is not None:
            parts["decisions"] = _write_decisions(db, decisions, problems)
        state_digest = digest(parts)
        about = _finish(db, {"format": FORMAT, "version": VERSION, "kind": "base", "state": state.upper(),
                             "built_at": built_at or _now(), "digest": state_digest,
                             "decisions": None if decisions is None else _count(db, "decisions")})
    finally:
        db.close()
    os.replace(part, out)
    manifest = {"format": MANIFEST_FORMAT, "version": VERSION, "state": state.upper(), "digest": state_digest,
                "built_at": about["built_at"], "entries": about["entries"], "towns": towns}
    if decisions is not None:
        manifest["decisions"] = parts["decisions"]
    return about, manifest


def _count(db: sqlite3.Connection, table: str) -> int:
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _previous(previous: Path | None, manifest: dict, problems: list[str]) -> dict[str, str]:
    """The last delta's towns, {slug: digest}, if it's a delta of the same base; else none."""
    if previous is None:
        return {}
    try:
        db = sqlite3.connect(_uri(previous), uri=True)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta"))
            towns = dict(db.execute("SELECT slug, digest FROM towns"))
        finally:
            db.close()
    except sqlite3.Error as e:
        problems.append(f"the last delta can't be read ({e}): towns not given keep the base's listings")
        return {}
    if meta.get("kind") != "delta" or meta.get("base") != manifest["digest"]:
        problems.append("the last delta isn't one of this base: towns not given keep the base's listings")
        return {}
    return towns


def _previous_decisions(previous: Path | None, manifest: dict) -> list[str]:
    """The towns whose decisions the last delta holds, if it's a delta of the same base and has them; else none."""
    if previous is None:
        return []
    try:
        db = sqlite3.connect(_uri(previous), uri=True)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta"))
            if meta.get("kind") != "delta" or meta.get("base") != manifest["digest"]:
                return []
            return [s for (s,) in db.execute("SELECT slug FROM decision_towns")]
        finally:
            db.close()
    except sqlite3.Error:
        # A delta from before the table, or one that can't be read (_previous() names it).
        return []


def build_delta(out: Path, state: str, manifest: dict, files: dict[str, Path], problems: list[str],
                removed: set[str] | frozenset = frozenset(), previous: Path | None = None,
                built_at: str | None = None, decisions: dict[str, Path | None] | None = None) -> dict:
    """What changed since the base whose manifest is given, as a delta at out: for each town given (by slug, its
    file), its listings new or changed since the base, and in gone, the base's listings it changed or no longer
    lists; for each town named in removed, all of its base listings gone. A town neither given nor removed (one not
    downloaded tonight, or whose file can't be read) keeps what the previous delta had for it, if previous is a
    delta of this base, or else the base's listings; a file that can't be read is named in problems. Gives the
    delta's meta.

    decisions, where given (slug: its decisions.csv, None for a site with none): each town's whose digest differs from
    the base's (the manifest's) is held whole; a town not given (one whose file couldn't be fetched tonight) keeps
    what the previous delta held for it, if it's of this base, or else the base's."""
    if manifest.get("format") != MANIFEST_FORMAT or manifest.get("version") != VERSION:
        raise ValueError(f"not a manifest this reads: {manifest.get('format')} {manifest.get('version')}")
    base: dict[str, dict] = manifest.get("towns") or {}
    last = _previous(previous, manifest, problems)
    db, part = _open_aside(out)
    read: dict[str, str] = {}
    carried: dict[str, str] = {}
    gone = 0
    try:
        for slug, path in sorted(files.items()):
            if slug in removed:
                continue
            try:
                meta = town_about(path)
                before = (base.get(slug) or {}).get("prints") or {}
                with _Attached(db, path):
                    now = _fingerprints(_town_rows(db))
                    changed = [k for k, fp in now.items() if before.get(k) != fp]
                    lost = [(slug, k) for k, fp in before.items() if now.get(k) != fp]
                    if changed or lost:
                        town_id = db.execute("INSERT INTO towns (slug, digest, built_at) VALUES (?, ?, ?)",
                                             (slug, meta["digest"], meta.get("built_at"))).lastrowid
                        db.execute("DELETE FROM temp.wanted")
                        db.executemany("INSERT INTO temp.wanted VALUES (?)", [(k,) for k in changed])
                        _copy(db, "t", town_id, "e.key IN (SELECT key FROM temp.wanted)")
                        db.executemany("INSERT INTO gone VALUES (?, ?)", lost)
            except (TownFileError, sqlite3.Error) as e:
                problems.append(f"{slug}: {e}: its listings are kept as they were")
                continue
            gone += len(lost)
            read[slug] = meta["digest"]
        for slug in sorted(removed):
            if slug in base:
                db.executemany("INSERT OR IGNORE INTO gone VALUES (?, ?)", [(slug, k) for k in base[slug]["prints"]])
                gone += len(base[slug]["prints"])
        # Towns neither read nor removed: the previous delta's rows for them, if it has any.
        keep = sorted(s for s in last if s not in read and s not in removed)
        if keep:
            db.execute("ATTACH ? AS p", (_uri(previous),))
            db.execute("BEGIN")
            try:
                for slug in keep:
                    town_id = db.execute("INSERT INTO towns (slug, digest, built_at) "
                                         "SELECT slug, digest, built_at FROM p.towns WHERE slug = ?", (slug,)).lastrowid
                    _copy(db, "p", town_id, "e.town_id = (SELECT id FROM p.towns WHERE slug = ?)", (slug,))
                    gone += db.execute("INSERT INTO gone SELECT town, key FROM p.gone WHERE town = ?",
                                       (slug,)).rowcount
                    carried[slug] = last[slug]
                db.execute("COMMIT")
            except sqlite3.Error:
                db.execute("ROLLBACK")
                raise
            finally:
                db.execute("DETACH p")
        parts = {"base": manifest["digest"], "towns": read, "removed": sorted(set(removed) & set(base)),
                 "carried": carried}
        if decisions is not None:
            parts["decisions"] = _delta_decisions(db, manifest, decisions, removed, previous, problems)
        state_digest = digest(parts)
        about = _finish(db, {"format": FORMAT, "version": VERSION, "kind": "delta", "state": state.upper(),
                             "built_at": built_at or _now(), "digest": state_digest, "base": manifest["digest"],
                             "gone": gone, "decisions": None if decisions is None else _count(db, "decisions")})
    finally:
        db.close()
    os.replace(part, out)
    return about


def _delta_decisions(db: sqlite3.Connection, manifest: dict, decisions: dict[str, Path | None],
                     removed: set[str] | frozenset, previous: Path | None, problems: list[str]) -> dict[str, str]:
    """Write the delta's decisions: tonight's for each town whose digest differs from the base's, and the previous
    delta's for each town it holds that wasn't read tonight. Gives each town's digest, as the delta holds it."""
    base = manifest.get("decisions") or {}
    read = _write_decisions(db, {s: p for s, p in decisions.items() if s not in removed}, problems,
                            lambda slug, digest_: digest_ != base.get(slug))
    held = dict(db.execute("SELECT slug, digest FROM decision_towns"))
    keep = [s for s in _previous_decisions(previous, manifest) if s not in read and s not in removed]
    if keep:
        db.execute("ATTACH ? AS p", (_uri(previous),))
        db.execute("BEGIN")
        try:
            cols = ", ".join(DECISION_COLUMNS)
            for slug in keep:
                town_id, digest_ = db.execute("SELECT id, digest FROM p.decision_towns WHERE slug = ?",
                                              (slug,)).fetchone()
                new_id = db.execute("INSERT INTO decision_towns (slug, digest) VALUES (?, ?)",
                                    (slug, digest_)).lastrowid
                db.execute(f"INSERT INTO decisions (town_id, {cols}, words) SELECT ?, {cols}, words "
                           f"FROM p.decisions WHERE town_id = ? ORDER BY id", (new_id, town_id))
                held[slug] = digest_
            db.execute("COMMIT")
        except sqlite3.Error:
            db.execute("ROLLBACK")
            raise
        finally:
            db.execute("DETACH p")
    return dict(sorted(held.items()))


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
        s.add_argument("towns", nargs="*", metavar="SLUG=TOWN_FILE")
    delta.add_argument("--manifest", required=True, type=Path)
    delta.add_argument("--previous", type=Path, help="the last delta of the same base")
    delta.add_argument("--removed", action="append", default=[], metavar="SLUG", help="a town taken out of the state")
    a = p.parse_args(argv)
    problems: list[str] = []
    if a.kind == "base":
        about, manifest = build_base(a.out, a.state, _files(a.towns), problems)
        target = a.out.with_name(a.out.stem + ".manifest.json.gz")
        aside = target.with_name(target.name + ".part")
        aside.write_bytes(manifest_bytes(manifest))
        os.replace(aside, target)
    else:
        about = build_delta(a.out, a.state, read_manifest(a.manifest.read_bytes()), _files(a.towns), problems,
                            set(a.removed), a.previous)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    print(json.dumps(about))
    return 0


if __name__ == "__main__":
    sys.exit(main())
