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

Each night also reads the decisions.csv of each of the state's towns with a site (slug: the site's address), with
the rows of its archive-decisions.csv where it has one (fetch_decisions()), and puts them in tonight's file: a base holds every town's; a delta, each town's that differs from the base's. A town
whose decisions.csv can't be fetched keeps what it had: a base that's due is put off (a delta instead) while a town
whose decisions it holds can't be fetched. Each file is saved under the night's folder and read one town at a time.
A base from a release before decisions (no decisions in its manifest) is built again the first night.
"""

from __future__ import annotations

import csv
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
from pipeline.meetings_query import ARCHIVE_DECISIONS_PATH, DECISION_COLUMNS, DECISIONS_PATH
from pipeline.state_search_lambda import STAGED, STAGED_FORMAT, STAGED_VERSION

PREFIX = "statesearch"
BASE_DAYS = 7
# A base that's due is put off while a town's decisions can't be fetched, but not past this age: then it's built
# without them (that town's decisions are read from its site until a night fetches them).
BASE_MAX_DAYS = 14
BASE_SHARE = 0.05
FETCH_FAILURE_SHARE = 0.2
# More of the state's towns than this missing from tonight's list stages nothing: a short list, not towns gone.
REMOVE_SHARE = 0.2
FETCH_WORKERS = 8
FETCH_TIMEOUT = (10, 120)
USER_AGENT = "Publick state search job"
# A town whose archive has no search file yet (a 404): not a failure.
MISSING = "no search file yet"
# A town's decisions.csv longer than this isn't read (a year of minutes is about 200 KB).
MAX_DECISIONS_BYTES = 32 << 20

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
    if response.status_code == 404:
        return None, MISSING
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
            if response.status_code == 404:
                return MISSING
            if response.status_code != 200:
                return f"HTTP {response.status_code}"
            response.raw.decode_content = True
            with gzip.GzipFile(fileobj=response.raw) as src, open(part, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
    except Exception as e:  # noqa: BLE001 - any failure of one town's download is that town's, not the night's
        part.unlink(missing_ok=True)
        return type(e).__name__
    part.replace(path)
    return None


def fetch_decisions(site: str, path: Path) -> str | None:
    """A site's decisions, saved to path (through .part files): None, MISSING for a site with none (a 404), or why
    they can't be fetched. Its decisions.csv, then the rows of its archive-decisions.csv (the decisions read from its
    archive's minutes) where it has one: MISSING only where it has neither."""
    parts = [path.with_name(path.name + ".part"), path.with_name(path.name + ".archive.part")]
    try:
        got = []
        for url_path, part in zip((DECISIONS_PATH, ARCHIVE_DECISIONS_PATH), parts, strict=True):
            why = _fetch_csv(site.rstrip("/") + url_path, part)
            if why not in (None, MISSING):
                return why
            got.append(why is None)
        if not any(got):
            return MISSING
        if all(got):
            # The archive's rows after the site's, in decisions.csv's columns.
            with open(parts[1], encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            with open(parts[0], encoding="utf-8-sig", newline="") as f:
                columns = next(csv.reader(f), None) or list(DECISION_COLUMNS)
            with open(parts[0], "a", encoding="utf-8", newline="") as f:
                csv.DictWriter(f, columns, extrasaction="ignore", lineterminator="\n").writerows(rows)
        (parts[0] if got[0] else parts[1]).replace(path)
        return None
    except (UnicodeDecodeError, csv.Error) as e:
        return f"its decisions can't be read ({type(e).__name__})"
    finally:
        for part in parts:
            part.unlink(missing_ok=True)


def _fetch_csv(url: str, part: Path) -> str | None:
    """One of a site's decision files, saved to part: None, MISSING for a 404, or why it can't be fetched."""
    try:
        with _session().get(url, timeout=FETCH_TIMEOUT, stream=True) as response:
            if response.status_code == 404:
                return MISSING
            if response.status_code != 200:
                return f"HTTP {response.status_code}"
            size = 0
            with open(part, "wb") as f:
                for chunk in response.iter_content(1 << 16):
                    size += len(chunk)
                    if size > MAX_DECISIONS_BYTES:
                        return f"longer than {MAX_DECISIONS_BYTES} bytes"
                    f.write(chunk)
    except requests.RequestException as e:
        return type(e).__name__
    return None


def _fetch_decisions(sites: dict[str, str], folder: Path, fetch: Callable[[str, Path], str | None],
                     problems: list[str]) -> dict[str, Path | None]:
    """Each site's decisions.csv, saved in folder: slug: its file, or None for a site with none. One that can't be
    fetched is named and left out."""
    folder.mkdir(parents=True, exist_ok=True)

    def one(item):
        slug, site = item
        path = folder / f"{slug}.csv"
        try:
            return slug, path, fetch(site, path)
        except Exception as e:  # noqa: BLE001 - one town's failure is that town's alone
            return slug, path, type(e).__name__
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        results = list(pool.map(one, sorted(sites.items())))
    got = {}
    for slug, path, error in results:
        if error is None:
            try:
                # Read once here, so a file that can't be read counts as one that can't be fetched.
                state_search.decision_rows(path)
            except ValueError as e:
                error = str(e)
        if error is None:
            got[slug] = path
        elif error == MISSING:
            got[slug] = None
        else:
            problems.append(f"{slug}: its decisions can't be fetched: {error}: kept as they were")
    return got


class Staging:
    """The staging bucket's objects under PREFIX/<st>/, through a coverage_job.Store and its S3 client."""

    def __init__(self, store, st: str):
        self.store, self.st = store, st.lower()

    def key(self, name: str) -> str:
        return f"{PREFIX}/{self.st}/{name}"

    def staged(self, problems: list[str]) -> dict | None:
        body = self.store.get(self.key(STAGED))
        if body is None:
            return None
        try:
            staged = json.loads(body)
        except ValueError:
            staged = None
        if not isinstance(staged, dict) or staged.get("format") != STAGED_FORMAT \
                or staged.get("version") != STAGED_VERSION:
            problems.append(f"state search: {STAGED} isn't one this reads: a base again")
            return None
        return staged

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


def _base_age(staged: dict | None, now: datetime) -> timedelta:
    """How old the staged base is; past any limit where that isn't known."""
    try:
        return now - datetime.fromisoformat(staged["base_built_at"])
    except (KeyError, TypeError, ValueError):
        return timedelta.max


def _fetch_all(towns: dict[str, str], folder: Path, fetch: Callable[[str, Path], str | None],
               problems: list[str], held: set[str] = frozenset()) -> tuple[dict[str, Path], set[str]]:
    """Each town's file, fetched: those fetched, and those that failed. A town with no search file yet (404) that
    the state's files don't hold is neither, and isn't named; one they hold has failed."""
    def one(item):
        slug, archive = item
        path = folder / f"{slug}.sqlite"
        try:
            return slug, path, fetch(archive, path)
        except Exception as e:  # noqa: BLE001 - one town's failure is that town's alone
            return slug, path, type(e).__name__
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        results = list(pool.map(one, sorted(towns.items())))
    got, failed = {}, set()
    for slug, path, error in results:
        if error is None:
            got[slug] = path
        elif error not in (MISSING, "HTTP 404") or slug in held:
            problems.append(f"{slug}: its search file can't be fetched: {error}")
            failed.add(slug)
    return got, failed


def night(state: str, towns: dict[str, str], staging: Staging, work: Path, now: datetime, problems: list[str],
          fetch_about_=fetch_about, fetch_file_=fetch_file, allow_remove: int = 0, sites: dict[str, str] | None = None,
          fetch_decisions_=fetch_decisions) -> dict:
    """Build and stage tonight's base or delta for the state's towns (slug: archive address), with the decisions of
    the towns with a site (sites, slug: the site's address; None for none). Gives a summary.

    A base again is built only when every town the state's files hold could be fetched; otherwise the night builds a
    delta, so no town drops out for a night. A night that would remove more than REMOVE_SHARE of the base's towns
    stages nothing (a town list that came out short, not towns gone from the state), unless allow_remove allows that
    many; a night that stages nothing for a reason like that says stalled, so its job can fail and be seen."""
    st = state.lower()
    if not towns:
        problems.append("state search: the state has no towns with an archive tonight: nothing staged")
        return {"kind": None, "reason": "no towns"}
    files = work / "towns"
    files.mkdir(parents=True, exist_ok=True)
    staged = staging.staged(problems)
    manifest = None
    if staged and staged.get("base"):
        manifest_path = work / "manifest.json.gz"
        try:
            staging.download(_manifest_name(staged["base"]), manifest_path)
            manifest = state_search.read_manifest(manifest_path.read_bytes())
            if (not isinstance(manifest, dict) or manifest.get("format") != state_search.MANIFEST_FORMAT
                    or manifest.get("version") != state_search.VERSION):
                raise ValueError("not a manifest this reads")
        except Exception as e:  # noqa: BLE001 - a base is built again instead
            manifest = None
            problems.append(f"state search: the base's manifest can't be read ({type(e).__name__}): a base again")
    why = _base_due(staged, now) if manifest else "no base yet" if not staged else "no manifest for the base"
    if not why and sites is not None and "decisions" not in manifest:
        why = "the base has no decisions"
    built_at = now.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    held = set((manifest or {}).get("towns") or {}) | set((staged or {}).get("delta_towns") or {})
    removed = held - set(towns)
    if len(removed) > max(1, len(held) * REMOVE_SHARE, allow_remove):
        problems.append(f"state search: tonight's towns leave out {len(removed)} of the {len(held)} the state's files "
                        f"hold: nothing staged (--allow-drop to go ahead)")
        return {"kind": None, "reason": "too many towns left out", "removed": len(removed), "stalled": True}
    decisions = _fetch_decisions(sites, work / "decisions", fetch_decisions_, problems) if sites is not None else None
    read = {} if decisions is None else {"decisions": len(decisions), "decisions_failed": len(sites) - len(decisions)}
    # A town whose decisions the base holds and can't be fetched tonight would lose them in a base: a delta instead.
    unfetched = set((manifest or {}).get("decisions") or {}) & set(sites or {}) - set(decisions or {})
    if why and manifest is not None and unfetched and _base_age(staged, now) < timedelta(days=BASE_MAX_DAYS):
        problems.append(f"state search: {len(unfetched)} towns' decisions can't be fetched: a delta tonight, "
                        f"not a base")
        why = None
    if why:
        got, failed = _fetch_all(towns, files, fetch_file_, problems, held)
        if manifest is None and (not got or len(failed) > max(1, len(towns) * FETCH_FAILURE_SHARE)):
            problems.append(f"state search: {len(failed)} of {len(towns)} towns' files can't be fetched, "
                            f"{len(got)} fetched: no base")
            return {"kind": None, "reason": why, "fetched": len(got), "stalled": True}
        if manifest is not None and failed & held:
            problems.append(f"state search: {len(failed & held)} towns' files can't be fetched: a delta tonight, "
                            f"not a base")
        else:
            out = work / "base.sqlite"
            about, built = state_search.build_base(out, st, got, problems, built_at, decisions)
            name = _name(about)
            if not (staged and staged.get("base") == name):
                staging.upload(out, name)
            # The manifest each time (it's small): a base under the same name may have lost its manifest.
            manifest_path = work / "manifest.json.gz"
            manifest_path.write_bytes(state_search.manifest_bytes(built))
            staging.upload(manifest_path, _manifest_name(name))
            new = {"base": name, "delta": None, "base_built_at": built_at, "base_entries": about["entries"],
                   "delta_changes": 0, "delta_towns": {}}
            return _stage(staging, st, new, {"kind": "base", "reason": why, "towns": about["towns"],
                                             "entries": about["entries"], "file": name, **read})
    # A delta of the current base.
    previous = None
    if staged.get("delta"):
        previous = work / "previous.sqlite"
        try:
            staging.download(staged["delta"], previous)
        except Exception as e:  # noqa: BLE001 - the delta is built from the base's manifest alone
            problems.append(f"state search: the last delta can't be read ({type(e).__name__})")
            previous = None
    known = {s: t.get("digest") for s, t in (manifest.get("towns") or {}).items()}
    last = (staged.get("delta_towns") or {}) if previous else {}
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        abouts = dict(zip(sorted(towns), pool.map(lambda s: fetch_about_(towns[s]), sorted(towns)), strict=True))
    wanted = {}
    for slug, (about, error) in abouts.items():
        if about is None:
            if error not in (MISSING, "HTTP 404"):
                problems.append(f"{slug}: its search file's about can't be read ({error}): kept as it was")
        elif about["digest"] != (last[slug] if slug in last else known.get(slug)):
            # Changed since what the last delta (or, for a town it doesn't hold, the base) has for it.
            wanted[slug] = towns[slug]
    got, _ = _fetch_all(wanted, files, fetch_file_, problems)
    out = work / "delta.sqlite"
    about = state_search.build_delta(out, st, manifest, got, problems, removed, previous, built_at, decisions)
    name = _name(about)
    if staged.get("delta") != name:
        staging.upload(out, name)
    # Each town's file digest as tonight's delta stands on it: read tonight, or carried from the last delta; so a
    # town is fetched again only when its file changes.
    delta_towns = {s: d for s, d in last.items() if s not in removed and s not in got}
    for slug, path in got.items():
        try:
            delta_towns[slug] = state_search.town_about(path)["digest"]
        except state_search.TownFileError:
            pass
    delta_towns.update(_delta_towns(out))
    new = {**{k: staged[k] for k in ("base", "base_built_at", "base_entries")}, "delta": name,
           "delta_changes": about["entries"] + about["gone"], "delta_towns": delta_towns}
    return _stage(staging, st, new, {"kind": "delta", "fetched": len(got), "entries": about["entries"],
                                     "gone": about["gone"], "removed": len(removed), "file": name, **read})


def _delta_towns(path: Path) -> dict[str, str]:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return dict(db.execute("SELECT slug, digest FROM towns"))
    finally:
        db.close()


def _stage(staging: Staging, st: str, new: dict, summary: dict) -> dict:
    """Write STAGED (each night, so a load that failed is tried again), then delete what it no longer names."""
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


def sites_of(places: dict[str, dict], off: dict) -> dict[str, str]:
    """The state's towns with a site of their own (coverage_job.sites()'s places), slug: the site's address, less
    the switched-off ones: the towns whose decisions the state's files hold."""
    return {p["site_town"]: p["site"] for geoid, p in places.items()
            if p.get("site_town") and p.get("site") and geoid not in off}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
