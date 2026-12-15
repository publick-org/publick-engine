"""A state's nightly search files (pipeline/state_search.py), built and staged by the state's coverage job.

Each night, for the state's towns with an archive (slug: the archive's address), either:

- a base, from every town's search file, when the state has none yet, when its base is older than BASE_DAYS, or when
  the last delta has grown past BASE_SHARE of the base's listings; or
- a delta of the current base, from the files of the towns that changed since the last delta (read by the digest
  each town's search/fulltext.json gives), the last delta carrying the rest. A town the base has that isn't one of
  the state's towns any more is removed; one whose file can't be fetched keeps what it had.

The files go to the staging bucket under PREFIX/<st>/: <st>-base-<digest>.sqlite with its manifest
(<...>.manifest.json.gz), <st>-delta-<digest>.sqlite, and last, STAGED (staged.json), which names the state's base and
delta. The state search function's loader (pipeline/state_search_lambda.py load) copies them onto its file system when
STAGED is written. Objects STAGED no longer names are deleted after it's written.

A base that more than FETCH_FAILURE_SHARE of the towns' files can't be fetched for isn't written: the night builds a
delta of the current base instead, if there is one.
"""

from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from pipeline import document_search, state_search
from pipeline.state_search_lambda import STAGED, STAGED_FORMAT, STAGED_VERSION

PREFIX = "statesearch"
BASE_DAYS = 7
BASE_SHARE = 0.05
FETCH_FAILURE_SHARE = 0.2
FETCH_WORKERS = 8
FETCH_TIMEOUT = (10, 120)
USER_AGENT = "Publick state search job"

_local = threading.local()


def _session() -> requests.Session:
    session = getattr(_local, "session", None)
    if session is None:
        session = _local.session = requests.Session()
        session.headers["User-Agent"] = USER_AGENT
    return session


def fetch_about(archive: str) -> tuple[dict | None, str | None]:
    """A town's search/fulltext.json (its file's digest), or None and why not."""
    try:
        response = _session().get(archive + document_search.ABOUT, timeout=FETCH_TIMEOUT)
    except requests.RequestException as e:
        return None, type(e).__name__
    if response.status_code != 200:
        return None, f"HTTP {response.status_code}"
    try:
        about = response.json()
    except ValueError:
        return None, "not JSON"
    return (about, None) if isinstance(about, dict) and isinstance(about.get("digest"), str) else (None, "no digest")


def fetch_file(archive: str, path: Path) -> str | None:
    """A town's search file, unpacked to path (through a .part file); None, or why not."""
    part = path.with_name(path.name + ".part")
    try:
        with _session().get(archive + document_search.FILE, timeout=FETCH_TIMEOUT, stream=True) as response:
            if response.status_code != 200:
                return f"HTTP {response.status_code}"
            response.raw.decode_content = True
            with gzip.GzipFile(fileobj=response.raw) as src, open(part, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
    except (requests.RequestException, OSError, EOFError) as e:
        part.unlink(missing_ok=True)
        return type(e).__name__
    part.replace(path)
    return None


class Staging:
    """The staging bucket's objects under PREFIX/<st>/, through a coverage_job.Store and its S3 client."""

    def __init__(self, store, st: str):
        self.store, self.st = store, st.lower()

    def key(self, name: str) -> str:
        return f"{PREFIX}/{self.st}/{name}"

    def staged(self) -> dict | None:
        body = self.store.get(self.key(STAGED))
        if body is None:
            return None
        staged = json.loads(body)
        return staged if staged.get("format") == STAGED_FORMAT and staged.get("version") == STAGED_VERSION else None

    def download(self, name: str, path: Path) -> None:
        self.store.client.download_file(self.store.bucket, self.key(name), str(path))

    def upload(self, path: Path, name: str) -> None:
        self.store.client.upload_file(str(path), self.store.bucket, self.key(name))


def _name(about: dict) -> str:
    return f"{about['state'].lower()}-{about['kind']}-{about['digest']}.sqlite"


def _manifest_name(base: str) -> str:
    return base.removesuffix(".sqlite") + ".manifest.json.gz"


def _base_due(staged: dict | None, now: datetime) -> str | None:
    """Why tonight builds a base, or None for a delta."""
    if not staged or not staged.get("base"):
        return "no base yet"
    try:
        built = datetime.fromisoformat(staged["base_built_at"])
    except (KeyError, TypeError, ValueError):
        return "the base's age isn't known"
    if now - built >= timedelta(days=BASE_DAYS):
        return f"the base is {BASE_DAYS} days old"
    if (staged.get("delta_changes") or 0) > BASE_SHARE * max(1, staged.get("base_entries") or 0):
        return f"the delta has passed {BASE_SHARE:.0%} of the base"
    return None


def _fetch_all(towns: dict[str, str], folder: Path, fetch: Callable[[str, Path], str | None],
               problems: list[str]) -> dict[str, Path]:
    def one(item):
        slug, archive = item
        path = folder / f"{slug}.sqlite"
        return slug, path, fetch(archive, path)
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        results = list(pool.map(one, sorted(towns.items())))
    got = {}
    for slug, path, error in results:
        if error:
            problems.append(f"{slug}: its search file can't be fetched: {error}")
        else:
            got[slug] = path
    return got


def night(state: str, towns: dict[str, str], staging: Staging, work: Path, now: datetime, problems: list[str],
          fetch_about_=fetch_about, fetch_file_=fetch_file) -> dict:
    """Build and stage tonight's base or delta for the state's towns (slug: archive address). Gives a summary."""
    st = state.lower()
    files = work / "towns"
    files.mkdir(parents=True, exist_ok=True)
    staged = staging.staged()
    why = _base_due(staged, now)
    built_at = now.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    if why:
        got = _fetch_all(towns, files, fetch_file_, problems)
        if len(towns) - len(got) > max(1, len(towns) * FETCH_FAILURE_SHARE):
            problems.append(f"{len(towns) - len(got)} of {len(towns)} towns' files can't be fetched: no base tonight")
            if not (staged and staged.get("base")):
                return {"kind": None, "reason": why, "fetched": len(got)}
        else:
            out = work / "base.sqlite"
            about, manifest = state_search.build_base(out, st, got, problems, built_at)
            name = _name(about)
            if staged and staged.get("base") == name and not staged.get("delta"):
                return {"kind": "base", "reason": why, "unchanged": True}
            staging.upload(out, name)
            manifest_path = work / "manifest.json.gz"
            manifest_path.write_bytes(state_search.manifest_bytes(manifest))
            staging.upload(manifest_path, _manifest_name(name))
            new = {"base": name, "delta": None, "base_built_at": built_at, "base_entries": about["entries"],
                   "delta_changes": 0, "delta_towns": {}}
            return _stage(staging, st, staged, new, {"kind": "base", "reason": why, "towns": about["towns"],
                                                     "entries": about["entries"], "file": name})
    # A delta of the current base.
    manifest_path = work / "manifest.json.gz"
    staging.download(_manifest_name(staged["base"]), manifest_path)
    manifest = state_search.read_manifest(manifest_path.read_bytes())
    previous = None
    if staged.get("delta"):
        previous = work / "previous.sqlite"
        staging.download(staged["delta"], previous)
    known = {s: t.get("digest") for s, t in (manifest.get("towns") or {}).items()}
    last = staged.get("delta_towns") or {}
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        abouts = dict(zip(sorted(towns), pool.map(lambda s: fetch_about_(towns[s]), sorted(towns)), strict=True))
    wanted = {}
    for slug, (about, error) in abouts.items():
        if about is None:
            problems.append(f"{slug}: its search file's about can't be read ({error}): kept as it was")
        elif about["digest"] != (last[slug] if slug in last else known.get(slug)):
            # Changed since what the last delta (or, for a town it doesn't hold, the base) has for it.
            wanted[slug] = towns[slug]
    got = _fetch_all(wanted, files, fetch_file_, problems)
    removed = set(known) - set(towns)
    out = work / "delta.sqlite"
    about = state_search.build_delta(out, st, manifest, got, problems, removed, previous, built_at)
    name = _name(about)
    if staged.get("delta") == name:
        return {"kind": "delta", "unchanged": True, "fetched": len(got)}
    staging.upload(out, name)
    delta_towns = _delta_towns(out)
    new = {**{k: staged[k] for k in ("base", "base_built_at", "base_entries")}, "delta": name,
           "delta_changes": about["entries"] + about["gone"], "delta_towns": delta_towns}
    return _stage(staging, st, staged, new, {"kind": "delta", "fetched": len(got), "entries": about["entries"],
                                             "gone": about["gone"], "removed": len(removed), "file": name})


def _delta_towns(path: Path) -> dict[str, str]:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT slug, digest FROM towns"))
    finally:
        db.close()


def _stage(staging: Staging, st: str, old: dict | None, new: dict, summary: dict) -> dict:
    """Write STAGED, then delete what it no longer names."""
    staged = {"format": STAGED_FORMAT, "version": STAGED_VERSION, "state": st.upper(), **new}
    staging.store.put(staging.key(STAGED), json.dumps(staged, sort_keys=True).encode(), "application/json")
    keep = {staging.key(STAGED), staging.key(new["base"]), staging.key(_manifest_name(new["base"]))}
    if new.get("delta"):
        keep.add(staging.key(new["delta"]))
    stale = [k for k in staging.store.keys(f"{PREFIX}/{st}/") if k not in keep]
    if stale:
        staging.store.delete(stale)
    return {**summary, "deleted": len(stale)}


def towns_of(places: dict[str, dict], archive_towns: dict, public_url: str | None, off: dict) -> dict[str, str]:
    """The state's towns with an archive, slug: archive address: the towns with a site (coverage_job.sites()'s
    places) and the archive-only towns (pipeline/archive_only.py towns()'s list), less the switched-off ones."""
    out = {}
    for geoid, place in places.items():
        if place.get("site_town") and place.get("archive") and geoid not in off:
            out[place["site_town"]] = place["archive"]
    for town in archive_towns.get("towns") or []:
        if public_url and town.get("slug") and town.get("prefix") and town.get("geoid") not in off:
            out[town["slug"]] = f"{public_url.rstrip('/')}/{town['prefix'].strip('/')}/archive/"
    return out


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
