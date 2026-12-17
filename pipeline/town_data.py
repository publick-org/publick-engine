"""A town's data folder kept in an object store (S3, R2, MinIO, or any S3 API), synced file by file.

A town without TOWN_DATA_BUCKET set, or whose config says nothing of it, keeps its data in its own
folder, as it always has: every command here does nothing for it. That is how one town runs on its own,
with no bucket and no keys.

A town whose config has `[town_data] mode = "both"` or `"store"` (in its own file, or for every town in its
network's defaults/network.toml: pipeline/config.py) keeps a copy in the bucket named by TOWN_DATA_BUCKET, under its prefix (the [storage] prefix,
as the private store's: cost_log.town_prefix()). The bucket must be private: nothing serves it.

    <prefix>/data/<path>               each file under data/, as it is in the folder
    <prefix>/manifests/<writer>.json   the sha256 and size of each file the writer owns, and the town's name
    <prefix>/locks/<writer>.json       held by the one run of that writer at work on the town
    <prefix>/snapshots/<date>.tar.gz   the whole folder, compressed, once a week; only ever created
    <prefix>/refused.json              the last pull refused for data in a newer format, and why (refuse_newer())

"both" runs from the folder (git's copy) and keeps the bucket's copy the same, so the two can be compared
before a town moves; "store" runs from the bucket's copy alone. "store" without TOWN_DATA_BUCKET is an error,
never a run from whatever the folder has.

Three writers own different files, so they can run on a town at once without one writing over another:
the recordings run owns its two files (RECORDINGS_FILES), a push or a rebuild (a run that publishes without
fetching, outside the daily job) its record of that (PUBLISH_FILES), and the daily run every other file it writes. Files
people write once, at setup (data/README.md, data/static/), stay in git, as do the 311 files the documents
bucket keeps (pipeline/bucket_data.py); cost records are never uploaded (cost_log: they stay private).

- `lock`: take the town's lock for a writer, or fail if another run holds it. A lock lasts `--hours` (as long
  as the job may run) and is taken over once that's past; the same run taking it again renews it. Conditional
  writes (If-None-Match, If-Match on the lock as read) make taking it safe when two runs try at once.
- `pull`: read every writer's manifest and, in "store" mode, download the files whose sha256 the folder
  doesn't already have, a few at once. With `--compare`, write how the folder's files differ from the
  manifests' (by sha256, nothing downloaded). A town the store can't be read for isn't built: the command
  fails. In "store" mode, a writer with no manifest fails too (its data would start from empty), unless the
  store has none of its files and no deleted manifest, and it's the recordings or publish writer (its first run
  since the town moved), or `--first` says it's the town's first run (the daily writer, with no snapshot
  either). A town any of whose manifests says a file is in a format newer than this engine's (pipeline/data_format.py:
  each push keeps in its manifest the formats its engine saves the writer's files in) fails too, in either mode,
  before anything is downloaded, naming the file and both formats: an engine rolled back onto data a newer one saved
  never runs on it. A pull that finishes leaves a mark in the folder
  (data/.town-data/), which push needs.
- `push`: only by the run holding the writer's lock, from a folder a pull finished in, while the writer's
  manifest is still the one pulled. Upload the files the writer owns that differ from its manifest or that
  the bucket lacks (run.json last, as the sign the run finished), then the manifest of what's saved, then
  delete what's gone from the folder (never a file another writer's manifest lists); then, for the daily
  writer, a snapshot if the last is a week old. A file that couldn't be uploaded is left as the manifest had
  it, and the push fails. With `--no-snapshot` (NO_SNAPSHOT), no snapshot: for a push that must end within seconds
  (a job stopped by its host's shutdown), since a snapshot uploads the whole folder; the next push makes it.
  With `--only NAME` (repeatable), upload those files alone, and the manifest with them: for a file a step after the
  run changed (the daily job's address alerts send writes its outcome in run.json), without hashing the folder or
  listing the store. Only after this folder's last push saved every file, so the manifest lists the rest as the
  folder has them; nothing is deleted and no snapshot is made. A name that isn't the writer's, or isn't in the
  folder, is refused. (A run saves a file alone while it goes on, before its own push, with push()'s mid_run: the
  summaries' batch file, pipeline/summarize.py's save_batch_file().)
- `unlock`: let the lock go, if this run still holds it.

`--run` names the job, uniquely: in GitHub Actions, its run id, attempt and job.

Credentials: TOWN_DATA_ACCESS_KEY_ID and TOWN_DATA_SECRET_ACCESS_KEY if set, else boto3's own (the
environment's AWS_* variables, as GitHub's OIDC sets them, or a profile). TOWN_DATA_REGION and
TOWN_DATA_ENDPOINT name the store's region and address where boto3's defaults aren't it.

Usage:
    python -m pipeline.town_data lock|pull|push|unlock --town TOWN --writer daily|recordings|publish --run ID
                                [--hours H] [--compare FILE] [--first] [--only NAME ...]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from pipeline import cost_log, data_format
from pipeline.config import DATA_DIR, DEFAULT_TOWN, load_config
from pipeline.files import TEMP_SUFFIX, write_atomic

MODES = ("both", "store")
# Under the town's prefix: the last pull refused for data in a newer format (refuse_newer()), kept by the writers
# whose runs may write there. The recordings run may write only its own files: its refusal isn't kept, nor ended by it.
# The daily pull reads the recordings manifest too, so the same newer file refuses it, and it keeps the refusal.
REFUSED = "refused.json"
REFUSAL_WRITERS = ("daily", "publish")
WRITERS = ("daily", "recordings", "publish")
RECORDINGS_FILES = ("meetings/recordings.json", "meetings/recordings_status.json")
PUBLISH_FILES = ("published.json",)  # pipeline/network.py's PUBLISHED_RECORD
# Under data/, kept in git: written by people at setup, not by runs.
IN_GIT = ("README.md", "static/")
# Under data/, never uploaded: what the town's requests cost (pipeline/cost_log.py keeps them private), and its
# record of matters kept without the private store (pipeline/matters.py's FOLDER).
PRIVATE = (f"{cost_log.FOLDER}/", cost_log.LEDGER, "matters/")
# The folder a pull leaves its mark in, under data/: never uploaded, and not the town's data.
MARK_DIR = ".town-data/"
MARK = MARK_DIR + "pulled.json"
# The daily run's sign that it finished, uploaded after its other files.
LAST = "run.json"
# How long a lock lasts unless the run asks for longer (--hours): longer than the daily run's longest job.
LOCK_HOURS = 7
MOST_HOURS = 24 * 7  # A lock lasts at most a week: longer than any job.
# How long a lock must still last for its run to save: longer than a push takes.
MARGIN = timedelta(minutes=15)
SNAPSHOT_DAYS = 7
# push's option for no snapshot, which a caller can look for to know this engine has it.
NO_SNAPSHOT = "--no-snapshot"
# Files downloaded or uploaded at once.
AT_ONCE = 16
# The answers to a conditional write that didn't hold, and to a read of an object that isn't there.
CONFLICT = ("PreconditionFailed", "412", "ConditionalRequestConflict", "409")
MISSING = ("NoSuchKey", "404", "NotFound", "NoSuchVersion")


class TownDataError(RuntimeError):
    """The store couldn't be read or written, or a rule above refused: the town isn't built from it."""


class Locked(TownDataError):
    """Another run of the same writer is at work on the town."""


class Conflict(TownDataError):
    """A conditional write or delete didn't hold: the object isn't as it was read."""


def mode(config: dict, env=None) -> str | None:
    """"both" or "store" for a town kept in the store, else None (a dry run never uses the store)."""
    env = os.environ if env is None else env
    value = (config.get("town_data") or {}).get("mode")
    if value is None or value == "git":
        return None
    if value not in MODES:
        raise TownDataError(f"[town_data] mode is git, both or store, not {value!r}")
    if dry_run():
        return None
    if not env.get("TOWN_DATA_BUCKET"):
        if value == "store":
            raise TownDataError("[town_data] mode is store, and TOWN_DATA_BUCKET isn't set: the town's data is only "
                                "in the store, so it isn't built from its folder")
        return None
    return value


def prefix(config: dict) -> str:
    return cost_log.town_prefix(config)


def town_name(config: dict) -> str:
    """The town as its manifests record it, so two towns given the same prefix by mistake are told apart."""
    town = config.get("town") or {}
    return f"{config.get('slug', '')}-{town.get('state_abbr') or ''}".lower().strip("-")


def safe(path: str) -> bool:
    """A relative path under data/, with forward slashes, that stays there."""
    parts = PurePosixPath(path).parts
    return (bool(parts) and str(PurePosixPath(path)) == path and "\\" not in path and not path.startswith("/")
            and ".." not in parts)


def dry_run() -> bool:
    # Imported here, as bucket_data is in kept_here(): the network workflow's readers (pipeline/network.py's
    # run_record()) read town data with boto3 alone, without the engine's other requirements.
    from pipeline.http import dry_run as dry
    return dry()


def kept_here(path: str) -> bool:
    """Whether a file under data/ is the town's data the store keeps: neither git's, nor private, nor the mark."""
    from pipeline import bucket_data
    return (safe(path) and not path.startswith(IN_GIT + PRIVATE + (MARK_DIR,)) and path not in bucket_data.FILES
            and not path.endswith(TEMP_SUFFIX))


def owner(path: str) -> str:
    return "recordings" if path in RECORDINGS_FILES else "publish" if path in PUBLISH_FILES else "daily"


def owned(path: str, writer: str) -> bool:
    """Whether a file under data/ (its path there, with forward slashes) is the writer's to upload."""
    return kept_here(path) and owner(path) == writer


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local_files(data_dir: Path, writer: str) -> dict[str, Path]:
    """The writer's files in the folder, by their path under data/."""
    if not data_dir.exists():
        return {}
    out = {}
    for path in sorted(data_dir.rglob("*")):
        name = path.relative_to(data_dir).as_posix()
        if path.is_file() and owned(name, writer) and inside(data_dir, path):
            out[name] = path
    return out


def inside(data_dir: Path, path: Path) -> bool:
    """Whether a path in the folder is its own file: not a link, nor under a linked folder (which could be a
    file anywhere, a cost record or a file of another town's)."""
    return path.resolve() == data_dir.resolve() / path.relative_to(data_dir)


def make_client(quick: bool = False):
    """boto3's client for the store. quick: one that gives up within seconds (short timeouts, one retry), for a save
    a run can go on without (push()'s mid_run)."""
    import boto3
    from botocore.config import Config

    keys = {}
    given = [bool(os.environ.get(k)) for k in ("TOWN_DATA_ACCESS_KEY_ID", "TOWN_DATA_SECRET_ACCESS_KEY")]
    if any(given) and not all(given):
        raise TownDataError("town data: TOWN_DATA_ACCESS_KEY_ID and TOWN_DATA_SECRET_ACCESS_KEY are set together, "
                            "or neither (boto3's own credentials)")
    if all(given):
        keys = {"aws_access_key_id": os.environ["TOWN_DATA_ACCESS_KEY_ID"],
                "aws_secret_access_key": os.environ["TOWN_DATA_SECRET_ACCESS_KEY"]}
    # Many towns' runs at once: S3 answers a burst with 503 SlowDown while it adjusts, which adaptive retries wait out.
    config = (Config(connect_timeout=5, read_timeout=15, retries={"mode": "standard", "max_attempts": 2}) if quick
              else Config(retries={"mode": "adaptive", "max_attempts": 8}, max_pool_connections=AT_ONCE * 2))
    return boto3.client("s3", endpoint_url=os.environ.get("TOWN_DATA_ENDPOINT") or None,
                        region_name=os.environ.get("TOWN_DATA_REGION") or None, config=config, **keys)


def error_code(e: Exception) -> str:
    return str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))


class Store:
    """The town's objects in the bucket."""

    def __init__(self, config: dict, client=None, bucket: str | None = None):
        self.client = client or make_client()
        self.bucket = bucket or os.environ["TOWN_DATA_BUCKET"]
        self.prefix = prefix(config)
        self.town = town_name(config)

    def key(self, *parts: str) -> str:
        return "/".join([self.prefix, *parts])

    def read(self, key: str, version: str | None = None) -> tuple[bytes, str] | None:
        """The object's bytes and ETag (the version given, in a versioned bucket), or None if there's none."""
        try:
            answer = self.client.get_object(Bucket=self.bucket, Key=key, **({"VersionId": version} if version else {}))
            return answer["Body"].read(), answer.get("ETag", "")
        except Exception as e:  # botocore's errors
            if error_code(e) in MISSING:
                return None
            raise TownDataError(f"town data: couldn't read {key}: {e}") from e

    def get(self, key: str, version: str | None = None) -> bytes | None:
        found = self.read(key, version)
        return None if found is None else found[0]

    def deleted(self, key: str) -> bool:
        """Whether the object was there and was deleted: in a versioned bucket, its current version is a delete
        marker, which S3 says when it's read (x-amz-delete-marker), while its old versions are kept."""
        try:
            self.client.get_object(Bucket=self.bucket, Key=key)
            return False
        except Exception as e:  # botocore's errors
            if error_code(e) not in MISSING:
                raise TownDataError(f"town data: couldn't read {key}: {e}") from e
            headers = getattr(e, "response", {}).get("ResponseMetadata", {}).get("HTTPHeaders", {})
            return str(headers.get("x-amz-delete-marker", "")).lower() == "true"

    def put(self, key: str, body: bytes, content_type: str = "application/octet-stream", **conditions) -> dict:
        """Save the object; returns S3's answer (its ETag, and VersionId in a versioned bucket). Raises Conflict
        if a condition (IfNoneMatch, IfMatch) didn't hold."""
        try:
            return self.client.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType=content_type,
                                          **conditions) or {}
        except Exception as e:
            # If-Match on an object gone since it was read is answered 404 by S3.
            if error_code(e) in CONFLICT or (conditions and error_code(e) in MISSING):
                raise Conflict(f"town data: {key} changed since it was read") from e
            raise TownDataError(f"town data: couldn't save {key}: {e}") from e

    def delete(self, key: str, if_match: str | None = None) -> None:
        """Delete the object (none there is fine); with if_match, only if it's still the one read, or Conflict."""
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key, **({"IfMatch": if_match} if if_match else {}))
        except Exception as e:
            if error_code(e) in MISSING:
                return
            if error_code(e) in CONFLICT:
                raise Conflict(f"town data: {key} changed since it was read") from e
            raise TownDataError(f"town data: couldn't delete {key}: {e}") from e

    def keys(self, under: str) -> dict[str, str]:
        """The keys under one of the town's folders (never the whole bucket), each with its ETag."""
        out, token = {}, None
        try:
            while True:
                page = self.client.list_objects_v2(Bucket=self.bucket, Prefix=self.key(under) + "/",
                                                   **({"ContinuationToken": token} if token else {}))
                out.update({o["Key"]: o.get("ETag", "") for o in page.get("Contents", [])})
                if not page.get("IsTruncated"):
                    return out
                token = page["NextContinuationToken"]
        except Exception as e:
            raise TownDataError(f"town data: couldn't list {self.key(under)}: {e}") from e

    def stored(self) -> dict[str, str]:
        """The paths under data/ the store has objects for, each with its object's ETag."""
        start = len(self.key("data")) + 1
        return {k[start:]: etag for k, etag in self.keys("data").items()}

    def manifest(self, writer: str) -> tuple[dict | None, str | None]:
        """The writer's manifest and its ETag, or (None, None) if it has none. One another town wrote (the same
        prefix given to two towns) is refused."""
        found = self.read(self.key("manifests", f"{writer}.json"))
        if found is None:
            return None, None
        try:
            manifest = json.loads(found[0])
            files = manifest["files"]
            if not isinstance(files, dict) or not all(isinstance(e, dict) and "sha256" in e for e in files.values()):
                raise ValueError("its files aren't each a sha256 and size")
        except (ValueError, KeyError, TypeError) as e:
            raise TownDataError(f"town data: {self.prefix}'s {writer} manifest can't be read ({e})") from e
        if manifest.get("town") not in (None, self.town):
            raise TownDataError(f"town data: {self.prefix}'s {writer} manifest is {manifest['town']}'s, not "
                                f"{self.town}'s: two towns have the same storage prefix")
        return manifest, found[1]


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


# ---- The lock ----------------------------------------------------------------------------------------

def lock_key(store: Store, writer: str) -> str:
    return store.key("locks", f"{writer}.json")


def parse_lock(body: bytes) -> dict:
    try:
        held = json.loads(body)
        return held if isinstance(held, dict) else {}
    except ValueError:
        return {}


def expired(held: dict, at: datetime) -> bool:
    """Whether a lock is past its time (one that can't be read is)."""
    try:
        until = held.get("until") or stamp(datetime.fromisoformat(held["taken_at"]) + timedelta(hours=LOCK_HOURS))
        return at >= datetime.fromisoformat(until)
    except (KeyError, TypeError, ValueError):
        return True


def lock(store: Store, writer: str, run: str, hours: float = LOCK_HOURS, at: datetime | None = None) -> None:
    """Take the town's lock for the writer for this run, for hours, or raise Locked. The same run taking it
    again renews it."""
    at = at or now()
    key = lock_key(store, writer)
    body = json.dumps({"run": run, "town": store.town, "taken_at": stamp(at),
                       "until": stamp(at + timedelta(hours=hours))}).encode()
    for _ in range(4):
        try:
            store.put(key, body, "application/json", IfNoneMatch="*")
            return
        except Conflict:
            pass
        found = store.read(key)
        if found is None:
            continue  # Let go since: try again.
        held, etag = parse_lock(found[0]), found[1]
        if held.get("run") != run and not expired(held, at):
            raise Locked(f"town data: {store.prefix}'s {writer} lock is held by run {held.get('run')} until "
                         f"{held.get('until') or held.get('taken_at')}")
        # This run's own (renewed), or one past its time (taken over): only if it's still the lock read, so of
        # two runs taking it at once one does, and the other reads it again. A write of ours that was answered
        # "failed" but saved (a retry after a lost answer) reads as ours.
        try:
            store.put(key, body, "application/json", IfMatch=etag)
        except Conflict:
            continue
        if held.get("run") != run:
            print(f"::warning::Took over {store.prefix}'s {writer} lock, held by run {held.get('run')} until "
                  f"{held.get('until') or held.get('taken_at')}, not let go.")
        return
    raise Locked(f"town data: {store.prefix}'s {writer} lock changed each time it was read; not taken")


def held_by(store: Store, writer: str) -> dict | None:
    found = store.read(lock_key(store, writer))
    return None if found is None else parse_lock(found[0])


def holds(store: Store, writer: str, run: str, at: datetime | None = None) -> None:
    """Raise unless run holds the writer's lock for MARGIN more at least, so it isn't taken over while the run
    saves (a run whose lock is nearly out locks again first, which renews it)."""
    held = held_by(store, writer)
    if not held or held.get("run") != run:
        raise TownDataError(f"town data: run {run} doesn't hold {store.prefix}'s {writer} lock, so it saves nothing")
    if expired(held, (at or now()) + MARGIN):
        raise TownDataError(f"town data: run {run}'s {store.prefix} {writer} lock runs out at {held.get('until')}, so "
                            f"it saves nothing (lock again to renew it)")


def unlock(store: Store, writer: str, run: str) -> None:
    """Let the lock go, if this run still holds it (never one another run has taken since)."""
    found = store.read(lock_key(store, writer))
    if found is None or parse_lock(found[0]).get("run") != run:
        return
    try:
        store.delete(lock_key(store, writer), if_match=found[1])
    except Conflict:
        pass  # Taken by another run since: theirs.
    except TownDataError as e:
        # A store without conditional deletes: never deleted unconditionally (it could be another run's by now);
        # it runs out at its time.
        print(f"::warning::{e}; the lock is left to run out.")


# ---- The pull's mark ---------------------------------------------------------------------------------

def read_mark(data_dir: Path) -> dict | None:
    try:
        mark = json.loads((data_dir / MARK).read_text())
        return mark if isinstance(mark, dict) and isinstance(mark.get("manifests"), dict) else None
    except (OSError, ValueError):
        return None


def write_mark(data_dir: Path, etags: dict, unfinished_by: list[str] | None = None,
               recorded: bool | None = None, pushed: list[str] | None = None, saving: dict | None = None) -> None:
    """The pull's mark: each writer's manifest's ETag (none: no manifest), the writers whose manifest is a first
    push's, stopped before its own (unfinished()), whether the daily manifest lists the run record (LAST: a run
    that finished saved it), if known, the writers whose last push from this folder saved every file (a push
    with --only needs it), and a mid-run save's manifest being written, by writer: its saved_at (saved_mid_run())."""
    # Its own .gitignore keeps the mark out of a commit of the folder, as data/costs/ is kept out.
    ignore = data_dir / MARK_DIR / ".gitignore"
    if not ignore.exists():
        write_atomic(ignore, "*\n")
    mark = {"manifests": etags, "unfinished": sorted(unfinished_by or []), "pushed": sorted(pushed or [])}
    if recorded is not None:
        mark["recorded"] = recorded
    if saving:
        mark["saving"] = saving
    write_atomic(data_dir / MARK, json.dumps(mark, indent=1, sort_keys=True) + "\n")


def has_saved(data_dir: Path, writer: str) -> bool:
    """Whether the pull the folder's mark records found a finished manifest of the writer's: its data was saved
    before."""
    mark = read_mark(data_dir) or {}
    return bool((mark.get("manifests") or {}).get(writer)) and writer not in (mark.get("unfinished") or [])


def record_listed(data_dir: Path) -> bool:
    """Whether the pull the folder's mark records found the run record (LAST) listed by the daily manifest: a run
    that finished saved it. A run stopped before it, or whose upload of it failed, leaves a manifest without it. A
    mark from before this was kept says no."""
    return (read_mark(data_dir) or {}).get("recorded") is True


# ---- Pull --------------------------------------------------------------------------------------------

def why_not_empty(store: Store, writer: str, listed: set[str], first: bool = False) -> str | None:
    """Why a writer with no manifest may not start from empty in "store" mode, or None if it may: only if its manifest
    was never deleted and the store has none of its files, so none was ever saved (a first push saves an empty
    manifest before any file, so one stopped partway leaves a manifest). The recordings and publish writers may, which
    a town may run for the first time long after it moved (its first recording, its first push). The daily writer only
    with `first` (--first, a town's first fetch: a town kept in "store" from the start), and only if the town has no
    snapshot either, which only a daily push makes and the engine never deletes: a town that moved to "store" after
    its daily runs saved its data, and whose daily manifest is gone, has lost it, and --first doesn't start it over.
    listed: the files the other writers' manifests list, which aren't this writer's though it would own them (a newer
    engine moved them)."""
    # What says the writer saved before, first: only a store with none of it is a town's first run, so only then is
    # --first the answer.
    if writer == "daily" and snapshot_dates(store):
        return "it has snapshots, so its daily data was saved before"
    if store.deleted(store.key("manifests", f"{writer}.json")):
        return "its manifest was deleted"
    if any(owned(name, writer) and name not in listed for name in store.stored()):
        return f"the store has {writer} files"
    if writer == "daily" and not first:
        return "--first for a town's first run"
    return None


def unfinished(manifest: dict | None) -> bool:
    """Whether a manifest is the empty one a first push saves before its files (push()), left by a push stopped
    before its own: its files may be in the store, listed by none."""
    return bool(manifest and manifest.get("first"))


def formats(writer: str) -> dict[str, int]:
    """The format of each kind of file the writer owns, as this engine saves it (pipeline/data_format.py): its
    manifest keeps them, so an engine that can't read them is refused at its pull (refuse_newer())."""
    return {kind: data_format.CURRENT[kind] for kind, path in sorted(data_format.FILES.items()) if owner(path) == writer}


def refuse_newer(store: Store, manifests: dict, writer: str, at: datetime | None = None) -> None:
    """Refuse a town any of whose writers' manifests says a file is in a format this engine can't read (newer than
    its own, saved by a newer engine): run on it, this engine would read a layout it doesn't know, or save its own
    over the newer one. A manifest from before formats were kept says nothing: its files are format 1.

    The refusal is kept in the store (REFUSED: when, which writer's run, and each file with both formats), where the
    readers of every town's run record read it (pipeline/network.py's stored_records()), so the daily alert names the
    town and why: a refused run writes no run record of its own. It stays until that writer's next pull isn't refused
    (clear_refusal()). One that can't be saved is a warning; the town is refused all the same."""
    found = [(w, *n) for w in WRITERS for n in data_format.newer((manifests[w][0] or {}).get("formats"))]
    if not found:
        return
    newer = [f"{w} manifest: {data_format.newer_text(*n)}" for w, *n in found]
    body = {"at": stamp(at or now()), "writer": writer, "newer": newer}
    try:
        if writer in REFUSAL_WRITERS:
            store.put(store.key(REFUSED), (json.dumps(body, indent=1) + "\n").encode(), "application/json")
    except TownDataError as e:
        print(f"::warning::{e}: the daily alert won't say why {store.prefix} isn't run.")
    raise TownDataError(f"town data: {store.prefix}'s data was saved by a newer engine than this one, which isn't "
                        f"run on it ({'; '.join(newer)})")


def refused_files(store: Store) -> list[str] | None:
    """The files the town's last refused pull named (REFUSED, each with both formats), if it has one: None for no
    refusal, or one that names none. One that can't be read raises: TownDataError from the bucket, ValueError for a
    body that isn't JSON."""
    body = store.get(store.key(REFUSED))
    found = json.loads(body) if body else None
    if isinstance(found, dict) and isinstance(found.get("newer"), list) and found["newer"]:
        return [str(n) for n in found["newer"]]
    return None


def clear_refusal(store: Store, writer: str) -> None:
    """End the writer's last refusal (REFUSED), if it has one: this pull of it wasn't refused. Another writer's is
    left for that writer's next pull to end. One that can't be read or deleted is a warning, and stays listed. The
    recordings writer keeps none (REFUSAL_WRITERS), so it reads none."""
    if writer not in REFUSAL_WRITERS:
        return
    try:
        body = store.get(store.key(REFUSED))
        if body and json.loads(body).get("writer") == writer:
            store.delete(store.key(REFUSED))
    except (TownDataError, ValueError, AttributeError) as e:
        print(f"::warning::town data: {store.prefix}'s refused pull couldn't be cleared ({e}): the daily alert may "
              f"still list it.")


def pull(store: Store, data_dir: Path, writer: str, store_only: bool, first: bool = False,
         compare: bool = False) -> dict:
    """Read every writer's manifest and, store_only, download into data_dir the files whose sha256 it doesn't
    have. Returns what was done, and with compare, how the folder's files differ from the manifests': changed,
    only_here (in the folder, a file a run writes, not in the store), only_in_store, and missing (listed by a
    manifest, with no object in the store)."""
    (data_dir / MARK).unlink(missing_ok=True)
    manifests = {w: store.manifest(w) for w in WRITERS}
    refuse_newer(store, manifests, writer)
    clear_refusal(store, writer)
    if store_only and manifests[writer][0] is None:
        listed = {n for w, (m, _) in manifests.items() if w != writer for n in (m or {}).get("files", {})}
        if why := why_not_empty(store, writer, listed, first):
            raise TownDataError(f"town data: the store has no {writer} manifest for {store.prefix}, which keeps its "
                                f"data only there (a manifest lost, or deleted, or a writer that must have one); its "
                                f"data isn't started from empty: {why}")
        print(f"::notice::town data: {store.prefix}'s {writer} data starts from empty: the store has none of its files and no deleted manifest.")
    files: dict[str, dict] = {}
    for w, (manifest, _) in manifests.items():
        for name, entry in (manifest or {}).get("files", {}).items():
            if not kept_here(name):
                print(f"::warning::town data: {store.prefix}'s {w} manifest lists {name!r}, which isn't a file the "
                      f"store keeps; left out.")
            elif name not in files or owner(name) == w:
                files[name] = entry
    stored = store.stored() if files else {}
    missing = sorted(set(files) - set(stored))
    for name in missing:
        print(f"::warning::town data: {store.prefix}'s manifest lists data/{name}, which the store doesn't have; "
              f"the next push saves it again from the folder, or takes it off the manifest.")
    here = {n: p for w in WRITERS for n, p in local_files(data_dir, w).items()}
    differ = sorted(n for n in files if n not in here or sha256(here[n]) != files[n]["sha256"])
    out = {"files": len(files), "empty": not files, "pulled": 0}
    if store_only:
        # The folder is the store's copy: a file a writer's manifest doesn't list was deleted by a run (git's
        # copy of the folder, or one left from before, still has it), so it isn't saved back. A writer with no
        # manifest yet (its first run), or only a first push's unfinished one, keeps the folder's.
        stale = [n for n in sorted(set(here) - set(files))
                 if manifests[owner(n)][0] is not None and not unfinished(manifests[owner(n)][0])]
        for name in stale:
            here.pop(name).unlink()
        out["removed"] = len(stale)
        # A file with no current object may still have the version its manifest names.
        fetch = [n for n in differ if n not in missing or files[n].get("version")]
        root = data_dir.resolve()

        def download(name: str) -> bool:
            body = read_entry(store, name, files[name])
            if body is None:
                if name in missing:
                    return False  # Warned of above.
                raise TownDataError(f"town data: {store.prefix}'s data/{name} went missing while it was pulled")
            write_entry(store, data_dir, root, name, body)
            return True

        with ThreadPoolExecutor(AT_ONCE) as pool:
            out["pulled"] = sum(pool.map(download, fetch))
        # A first push stopped before its manifest left the files it saved listed by none: they're the folder's
        # now (their run's), and the writer's next push lists them.
        stopped = [w for w, (m, _) in manifests.items() if unfinished(m)]
        if stopped:
            left = sorted(n for n in store.stored() if owner(n) in stopped and n not in files and kept_here(n))
            for name in left:
                body = store.get(store.key("data", name))
                if body is None:
                    continue
                path = data_dir / name
                temp = path.with_name(path.name + TEMP_SUFFIX)
                if path.parent.resolve() != root / PurePosixPath(name).parent or temp.is_symlink():
                    raise TownDataError(f"town data: {store.prefix}'s data/{name} would be written through a link")
                write_atomic(path, body)
                out["pulled"] += 1
            print(f"::notice::town data: {store.prefix}'s first {', '.join(stopped)} push stopped before its "
                  f"manifest; the {len(left)} files it saved are pulled.")
    if compare:
        out.update(changed=[n for n in differ if n in here], only_here=sorted(set(here) - set(files)),
                   only_in_store=[n for n in differ if n not in here], missing=missing)
    write_mark(data_dir, {w: etag for w, (_, etag) in manifests.items()},
               [w for w, (m, _) in manifests.items() if unfinished(m)],
               LAST in ((manifests["daily"][0] or {}).get("files") or {}))
    return out


def read_entry(store: Store, name: str, entry: dict) -> bytes | None:
    """The file a manifest's entry names: its version, or the current object if that version expired and it's the
    same file; None if the store has neither."""
    key, version = store.key("data", name), entry.get("version")
    body = store.get(key, version)
    if body is None and version:
        # The version is gone (old versions expire): the current object, if it's the same file.
        body = store.get(key)
        if body is not None and hashlib.sha256(body).hexdigest() != entry["sha256"]:
            raise TownDataError(f"town data: {store.prefix}'s data/{name}: the version its manifest names "
                                f"is gone, and the store's copy is another file")
    if body is not None and hashlib.sha256(body).hexdigest() != entry["sha256"]:
        if version:
            raise TownDataError(f"town data: {store.prefix}'s data/{name} isn't the file its manifest lists")
        # A bucket without versions: saved by a run stopped before its manifest. The newest copy.
        print(f"::warning::town data: {store.prefix}'s data/{name} differs from its manifest; the store's "
              f"copy is used (a bucket with versioning gives the manifest's).")
    return body


def write_entry(store: Store, data_dir: Path, root: Path, name: str, body: bytes) -> None:
    """Write a file downloaded into the folder (root: the folder, resolved), never through a link."""
    path = data_dir / name
    temp = path.with_name(path.name + TEMP_SUFFIX)
    # The file itself may be a link: it's replaced, not written through. Its temporary file is written to.
    if path.parent.resolve() != root / PurePosixPath(name).parent or temp.is_symlink():
        raise TownDataError(f"town data: {store.prefix}'s data/{name} would be written through a link")
    write_atomic(path, body)


def get(store: Store, data_dir: Path, names: list[str]) -> dict:
    """Download the files named, as the writers' manifests list them (the owner's first, as pull reads them), into
    data_dir: no lock, and nothing else in the folder changed. Returns the files got, those no manifest lists, and
    those listed that the store doesn't have (warned of)."""
    for name in names:
        if not kept_here(name):
            raise TownDataError(f"town data: data/{name} isn't a file the store keeps")
    manifests = {w: (store.manifest(w)[0] or {}).get("files", {}) for w in WRITERS}
    out: dict[str, list[str]] = {"got": [], "unlisted": [], "missing": []}
    root = data_dir.resolve()
    for name in names:
        listed = [manifests[owner(name)]] + [m for w, m in manifests.items() if w != owner(name)]
        entry = next((m[name] for m in listed if name in m), None)
        if entry is None:
            out["unlisted"].append(name)
            continue
        body = read_entry(store, name, entry)
        if body is None:
            print(f"::warning::town data: {store.prefix}'s manifest lists data/{name}, which the store doesn't have.")
            out["missing"].append(name)
            continue
        write_entry(store, data_dir, root, name, body)
        out["got"].append(name)
    return out


# ---- Push --------------------------------------------------------------------------------------------

def push(store: Store, data_dir: Path, writer: str, run: str, at: datetime | None = None,
         only: list[str] | None = None, mid_run: bool = False, make_snapshot: bool = True) -> dict:
    """Upload the writer's files that changed since its manifest or that the store lacks, run.json last, then
    the manifest of what's saved, then delete those gone; for the daily writer, then a snapshot if one is due,
    unless make_snapshot is False (the next push makes it).
    Only with the writer's lock held by run, from a folder a pull finished in, while the manifest is the one
    pulled. The manifest is written only if it's still that one (If-Match), so a run whose lock was taken over
    never writes over the next run's; in a versioned bucket it names each file's version, so a file such a run
    uploads late isn't the one a pull downloads. With only, the files named alone (push_only()), and with mid_run
    too, while the run that pulled the folder still goes on."""
    given, at = at, at or now()
    holds(store, writer, run, at)
    old_manifest, etag = store.manifest(writer)
    mark = read_mark(data_dir)
    if not mark or writer not in mark["manifests"]:
        raise TownDataError(f"town data: {store.prefix}'s folder wasn't pulled whole from the store (pull first), "
                            f"so nothing is saved over it")
    if mark["manifests"][writer] != etag and saved_mid_run(data_dir, mark, writer, run, old_manifest, etag):
        mark = read_mark(data_dir)
    if mark["manifests"][writer] != etag:
        raise TownDataError(f"town data: {store.prefix}'s {writer} manifest changed since the folder was pulled, so "
                            f"nothing is saved over it")
    if only is not None:
        return push_only(store, data_dir, writer, run, only, old_manifest, etag, mark, given, at, mid_run)
    # Until this push saves every file, the folder's last push didn't: a push stopped partway, however it stops,
    # leaves the writer out of the mark's pushed, so no push --only follows it. A push that saves them all puts it back.
    if writer in (mark.get("pushed") or []):
        write_mark(data_dir, mark["manifests"], mark.get("unfinished"), mark.get("recorded"),
                   [w for w in mark["pushed"] if w != writer])
    old = (old_manifest or {}).get("files", {})
    if old_manifest is None:
        # A first push: an empty manifest before any file, marked as a first push's, so one stopped partway leaves
        # a manifest: the files it saved are never taken for a writer that never saved (why_not_empty()), and
        # the next pull takes them (unfinished()).
        empty = {"writer": writer, "town": store.town, "run": run, "saved_at": stamp(at), "files": {}, "first": True}
        try:
            etag = store.put(store.key("manifests", f"{writer}.json"),
                             (json.dumps(empty, indent=1, sort_keys=True) + "\n").encode(), "application/json",
                             IfNoneMatch="*").get("ETag", "")
        except Conflict as e:
            found, found_etag = store.manifest(writer)
            if found != empty:
                raise TownDataError(f"town data: {store.prefix}'s {writer} manifest was saved by another run since "
                                    f"this one pulled; nothing is saved over it") from e
            etag = found_etag
    here = local_files(data_dir, writer)
    sums = {name: sha256(path) for name, path in here.items()}
    if not here and old:
        raise TownDataError(f"town data: {store.prefix}'s folder has none of the {writer} files the store has; "
                            f"nothing is saved over them")
    # The run record, which the manifest lists, isn't in the folder: the store lost it (the pull couldn't get it), so
    # the run was refused (pipeline/network.py's lost_record()). Saving now would take it off the manifest, and the
    # town would read as never started: nothing is saved, so it stays refused until the record is restored.
    if writer == "daily" and LAST in old and LAST not in here:
        raise TownDataError(f"town data: {store.prefix}'s folder has no {LAST}, which the store's daily manifest "
                            f"lists; nothing is saved over it (restore {LAST} from its earlier version)")
    others = [w for w in WRITERS if w != writer]
    other_files = {n: e for w in others for n, e in ((store.manifest(w)[0] or {}).get("files", {})).items()}
    stored = store.stored()
    # Saved again: a file changed since the manifest, one the store lacks, and one whose object isn't the one the
    # manifest names (a run whose lock was taken over saved over it late), so the current object is always the
    # manifest's and a pull never depends on an old version, which expires.
    changed = sorted(n for n, digest in sums.items()
                     if old.get(n, {}).get("sha256") != digest or n not in stored
                     or not same_object(old[n], stored[n]))
    uploaded: dict[str, dict] = {}
    failed: dict[str, str] = {}

    def upload(name: str) -> None:
        body = here[name].read_bytes()
        try:
            answer = store.put(store.key("data", name), body, content_type(name))
        except TownDataError as e:
            failed[name] = str(e)
            return
        uploaded[name] = entry_for(body, answer)

    with ThreadPoolExecutor(AT_ONCE) as pool:
        list(pool.map(upload, [n for n in changed if n != LAST]))
    if LAST in changed:
        if failed:
            failed[LAST] = "not saved, since other files weren't"
        else:
            upload(LAST)
    # What the store has now: each file saved, and as it was for one that wasn't. A file now another writer's
    # (a newer engine moved it) stays on this manifest until that writer's lists it, so a pull still finds it.
    saved = {n: old[n] for n in sums if n not in changed}
    saved.update(uploaded)
    saved.update({n: old[n] for n in failed if n in old})
    saved.update({n: e for n, e in old.items() if owner(n) != writer and kept_here(n) and n not in other_files})
    gone = sorted(n for n in set(old) - set(saved) if n not in other_files)
    if failed:
        saved.update({n: old[n] for n in gone})
        gone = []
    holds(store, writer, run, given)  # Now (unless a time was given), after the uploads, which can take a while.
    new_etag = save_manifest(store, writer, run, saved, etag, at)
    write_mark(data_dir, {**mark["manifests"], writer: new_etag},
               [w for w in mark.get("unfinished") or [] if w != writer],
               mark.get("recorded") if writer != "daily" else LAST in saved,
               [w for w in mark.get("pushed") or [] if w != writer] + ([] if failed else [writer]))
    if failed:
        first = sorted(failed)[0]
        raise TownDataError(f"town data: {len(failed)} of {store.prefix}'s files weren't saved (data/{first}: "
                            f"{failed[first]}); its manifest lists them as they were")
    deleted = 0
    for name in gone:
        if not kept_here(name):
            continue  # Never a key outside the town's data/, whatever an old manifest listed.
        try:
            store.delete(store.key("data", name))
            deleted += 1
        except TownDataError as e:
            print(f"::warning::{e}; it's no longer on the manifest, so it's never pulled.")
    out = {"uploaded": len(uploaded), "deleted": deleted, "files": len(saved)}
    if writer == "daily" and make_snapshot:
        try:
            out["snapshot"] = snapshot(store, data_dir, at)
        except (TownDataError, OSError, tarfile.TarError) as e:
            print(f"::warning::town data: no snapshot ({e}); the data is saved, and the snapshot is tried again on "
                  f"the next run.")
            out["snapshot"] = None
    return out


def entry_for(body: bytes, answer: dict) -> dict:
    """A manifest's entry for a file uploaded: its sha256 and size, and the object's ETag and version as the put
    answered them."""
    entry = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    if answer.get("ETag"):
        entry["etag"] = answer["ETag"]
    if answer.get("VersionId") and answer["VersionId"] != "null":
        entry["version"] = answer["VersionId"]
    return entry


def save_manifest(store: Store, writer: str, run: str, files: dict, etag: str | None, at: datetime) -> str:
    """Write the writer's manifest of files, only if it's still the one whose ETag is given (none: there's none).
    Returns its new ETag."""
    manifest = {"writer": writer, "town": store.town, "run": run, "saved_at": stamp(at), "files": files,
                "formats": formats(writer)}
    try:
        answer = store.put(store.key("manifests", f"{writer}.json"),
                           (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode(), "application/json",
                           **({"IfMatch": etag} if etag else {"IfNoneMatch": "*"}))
    except Conflict as e:
        # A retry of this write whose first answer was lost is refused, though the first was saved: it's ours if
        # it's this manifest.
        found, new_etag = store.manifest(writer)
        if found != manifest:
            raise TownDataError(f"town data: {store.prefix}'s {writer} manifest was saved by another run since this "
                                f"one pulled; nothing is saved over it") from e
        return new_etag or ""
    return answer.get("ETag", "")


def push_only(store: Store, data_dir: Path, writer: str, run: str, only: list[str], old_manifest: dict | None,
              etag: str | None, mark: dict, given: datetime | None, at: datetime, mid_run: bool = False) -> dict:
    """push() of the files named alone, after push()'s checks of the lock, the pull's mark and the manifest: each
    uploaded (run.json last), then the manifest, with every other entry as it was. For a file a step after the run
    changed: the folder isn't hashed whole and the store isn't listed, so the time it takes doesn't grow with the
    town's data. Only after this folder's last push saved every file of the writer's, so the manifest's other entries
    are the folder's files. Nothing is deleted, and no snapshot is made. The other files' objects aren't checked
    against the manifest (that needs the store listed): a file a run whose lock was taken over saved late is saved
    again by the next full push, as it is now. A file that couldn't be uploaded fails the push, with the manifest as
    it was.

    mid_run: a file saved while the run goes on, before its own push (the summaries' batch file, the moment the batch
    is sent, so a run stopped before its push doesn't lose it), from a folder only pulled too: the manifest's other
    entries stay what the store has, as pulled or last saved, for the run's own push to save over. Never the run
    record (LAST), the sign a run finished, which is saved only with or after the rest. The mark notes the manifest
    being written first, so a manifest saved whose answer was lost (a timeout, the run stopped or killed before the
    mark had its ETag) is taken for this run's by its next push (saved_mid_run()), not refused as changed since the
    pull."""
    if (old_manifest is None or unfinished(old_manifest)
            or (not mid_run and writer not in (mark.get("pushed") or []))):
        raise TownDataError(f"town data: {store.prefix}'s folder hasn't had a push that saved all its {writer} files, "
                            f"so it can't save some alone (push without --only)")
    if mid_run and LAST in only:
        raise TownDataError(f"town data: data/{LAST} is saved only with or after the rest of a run's files")
    names = sorted(set(only), key=lambda n: (n == LAST, n))
    for name in names:
        path = data_dir / name
        if not owned(name, writer):
            raise TownDataError(f"town data: data/{name} isn't the {writer} writer's to save")
        if not path.is_file() or not inside(data_dir, path):
            raise TownDataError(f"town data: data/{name} isn't in {store.prefix}'s folder, so it isn't saved")
    old = old_manifest.get("files", {})
    uploaded: dict[str, dict] = {}
    for name in names:
        body = (data_dir / name).read_bytes()
        answer = store.put(store.key("data", name), body, content_type(name))
        uploaded[name] = entry_for(body, answer)
    holds(store, writer, run, given)  # Now (unless a time was given), after the uploads.
    saved = {**old, **uploaded}
    if mid_run:
        write_mark(data_dir, mark["manifests"], mark.get("unfinished"), mark.get("recorded"), mark.get("pushed"),
                   {**(mark.get("saving") or {}), writer: stamp(at)})
    new_etag = save_manifest(store, writer, run, saved, etag, at)
    write_mark(data_dir, {**mark["manifests"], writer: new_etag}, mark.get("unfinished"),
               mark.get("recorded") if writer != "daily" else LAST in saved, mark.get("pushed"))
    return {"uploaded": len(uploaded), "deleted": 0, "files": len(saved)}


def saved_mid_run(data_dir: Path, mark: dict, writer: str, run: str, manifest: dict | None, etag: str | None) -> bool:
    """Whether the store's manifest, not the one the mark names, is the one a mid-run save from this folder wrote
    (push_only()'s mid_run) though the mark never got its ETag: written by this run (which holds the lock) at the time
    the mark noted before writing it. If so, the mark takes its ETag, and the push goes on from it."""
    noted = (mark.get("saving") or {}).get(writer)
    if not noted or not manifest or manifest.get("run") != run or manifest.get("saved_at") != noted:
        return False
    write_mark(data_dir, {**mark["manifests"], writer: etag}, mark.get("unfinished"),
               mark.get("recorded") if writer != "daily" else LAST in manifest.get("files", {}), mark.get("pushed"))
    return True


def same_object(entry: dict, listed: str) -> bool:
    """Whether the store's object (its ETag as listed) is the one a manifest entry names. An entry without an
    ETag isn't known to be, so its file is saved once more; a store that lists no ETags is taken at its word."""
    return not listed or entry.get("etag", "").strip('"') == listed.strip('"')


def content_type(name: str) -> str:
    return {".json": "application/json", ".txt": "text/plain; charset=utf-8", ".geojson": "application/geo+json",
            ".md": "text/markdown; charset=utf-8"}.get(Path(name).suffix, "application/octet-stream")


def snapshot_dates(store: Store) -> list[str]:
    dates = []
    for key in store.keys("snapshots"):
        name = key.rsplit("/", 1)[-1].removesuffix(".tar.gz")
        try:
            dates.append(datetime.strptime(name, "%Y-%m-%d").date().isoformat())
        except ValueError:
            continue  # Not one of ours.
    return sorted(dates)


def snapshot(store: Store, data_dir: Path, at: datetime) -> str | None:
    """The whole folder (every writer's files) as a compressed tar, if the last snapshot is SNAPSHOT_DAYS old or
    there's none. Only ever created, never written over (If-None-Match), in one request (the bucket's policy
    may refuse a snapshot written any other way). Returns its key, or None."""
    dates = snapshot_dates(store)
    today = at.date()
    if dates and today - datetime.fromisoformat(dates[-1]).date() < timedelta(days=SNAPSHOT_DAYS):
        return None
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, path in sorted({n: p for w in WRITERS for n, p in local_files(data_dir, w).items()}.items()):
            info = tar.gettarinfo(str(path), arcname=f"data/{name}")
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with path.open("rb") as f:
                tar.addfile(info, f)
    key = store.key("snapshots", f"{today.isoformat()}.tar.gz")
    try:
        store.put(key, buffer.getvalue(), "application/gzip", IfNoneMatch="*")
    except Conflict:
        return None  # Made by another run today.
    return key


# ---- The command line --------------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["lock", "pull", "push", "unlock"])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--writer", choices=WRITERS, default="daily")
    parser.add_argument("--run", help="the job's id, unique to it, as the lock records it (lock, push, unlock)")
    parser.add_argument("--hours", type=float, default=LOCK_HOURS,
                        help=f"lock: how long the lock lasts if not let go, as long as the job may run "
                             f"(default {LOCK_HOURS})")
    parser.add_argument("--compare", type=Path, help="pull: write how the folder's files differ from the store's here")
    parser.add_argument("--first", action="store_true",
                        help="pull: the town's first fetch, so the daily writer may start from empty while the store "
                             "has none of its data and no snapshot")
    parser.add_argument("--only", action="append", metavar="NAME",
                        help="push: upload this file (its path under data/) alone, with the manifest; repeatable")
    parser.add_argument(NO_SNAPSHOT, dest="no_snapshot", action="store_true",
                        help="push: make no snapshot, even if one is due (the next push makes it)")
    args = parser.parse_args()
    if not (MARGIN.total_seconds() / 3600 < args.hours <= MOST_HOURS):  # NaN fails it too.
        parser.error(f"--hours is more than {MARGIN.total_seconds() / 3600:g} and at most {MOST_HOURS}")
    config = load_config(args.town)
    try:
        kept = mode(config)
    except TownDataError as e:
        print(f"::error::{e}")
        return 1
    if kept is None:
        print(f"::notice::{args.town}: a dry run, which doesn't use the store." if dry_run() and config.get("town_data")
              else f"::notice::{args.town} keeps its data in its folder alone.")
        return 0
    if args.command != "pull" and not args.run:
        parser.error(f"{args.command} needs --run")
    if args.only and args.command != "push":
        parser.error("--only is for push")
    if args.no_snapshot and args.command != "push":
        parser.error(f"{NO_SNAPSHOT} is for push")
    try:
        store = Store(config)
        if args.command == "lock":
            lock(store, args.writer, args.run, hours=args.hours)
            result = {"locked": args.writer}
        elif args.command == "unlock":
            unlock(store, args.writer, args.run)
            result = {"unlocked": args.writer}
        elif args.command == "pull":
            result = pull(store, args.data, args.writer, kept == "store", first=args.first, compare=bool(args.compare))
            if args.compare:
                args.compare.parent.mkdir(parents=True, exist_ok=True)
                args.compare.write_text(json.dumps({"town": args.town, **result}, indent=2) + "\n")
                differ = sum(len(result[k]) for k in ("changed", "only_here", "only_in_store", "missing"))
                if differ:
                    print(f"::warning::{args.town}: {differ} files differ between the folder and the store "
                          f"({args.compare}).")
        else:
            result = push(store, args.data, args.writer, args.run, only=args.only,
                          make_snapshot=not args.no_snapshot)
    except TownDataError as e:
        print(f"::error::{e}")
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
