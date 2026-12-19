"""A state's nightly coverage job: its inputs gathered, pipeline/coverage_state.py's merge run, its outputs saved.

    python -m pipeline.coverage_job STATE --municipalities FILE --network DIR --bucket NAME --documents-bucket NAME
        [--since DATE] [--today DATE] [--dry-run OUT]

- The state's towns with a site of their own are read from the network's configs (DIR/towns/*/config/*.toml): each
  is placed at its municipality by its [housing] census_geo: a county subdivision's code (06000US), or a Census
  place's (16000US) where the place is the whole of one subdivision (pipeline/place_subdivisions.py's table). A
  place that's only part of a subdivision (Groton city in Groton town), spans several, or isn't in the table isn't
  placed: it's named and left out, never guessed at. A town with no census_geo is placed by its name, with a
  warning, where only one municipality of the state has it. Its site is its [site] domain; its archive, its [storage] public_url and prefix.
- Each placed town with a [document_archive] has its holdings read over HTTPS from its archive (holdings.json, pipeline/archive_holdings.py),
  but not a switched-off town's. One that can't be read, or isn't a holdings file's shape, is named and left out of
  the night's holdings (its detail file kept), so what it held stands for a few nights (coverage_state.ABSENT_NIGHTS),
  as does that of a town whose site is gone; more than
  HOLDINGS_FAILURE_SHARE of them stops the night.
- From the coverage bucket (private): the previous state (state/<st>.json), refused where it isn't this version's,
  ran today already (then it does nothing but build the state's search files again, and says so), or names towns the municipalities drop (coverage_state.check_previous()); the switches
  (switches.json, which must be there: without it every switched-off town would be switched on); and the
  observations not yet read (observations/<st>/..., each key not in the state's observations_read, the keys read
  that are still there). A file of observations that can't be read is named and passed over; so is a bad line.
  And the archive's verifications (verify/<st>/<geoid>.json, its "sources" each {source id: pipeline/archive_verify.py
  verify()'s result}), read for the towns with a source opening, the only ones a verification can change.
- Archive-only towns (no site, a source opening or held in the previous state) are placed by the state itself: their
  archive is the network's [storage] public_url + archive-only/<st>/<geoid>/archive/, and their holdings are read
  from it like a site's. Theirs don't count towards HOLDINGS_FAILURE_SHARE: an opening source's town has no holdings
  until its first archive night.
- What's written, in this order, so the state is written last and a night that stops part way runs again from the
  same previous state: the night's events (events/<st>/<date>.jsonl, coverage bucket); the public files
  (pipeline/archive_coverage.py public_view()) to the documents bucket under coverage/, where they're served, the
  towns' detail files first and coverage/<st>.json last, and a detail file no longer written deleted; the state's
  towns with no site of their own that the archive runs (archive-towns/<st>.json, coverage bucket:
  pipeline/archive_only.py towns(), each with its slug, kept by the state as first given, so a town's name in the
  meetings server never changes); then the state (state/<st>.json).

- After the night is saved and the state's search built, the state's index of its towns' change files (pipeline/changes_index.py): each town's
  site's data/changes.json and archive's changes.json read over HTTPS, and where to find them, with their newest
  change's time, written to the documents bucket at coverage/changes/<st>.json. Its failure is a warning, and leaves
  the index of the night before.

The buckets are reached with the job's own credentials (boto3's usual chain). A dry run reads the coverage bucket
and writes the outputs to OUT, not to either bucket.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import shutil
import sys
import tempfile
import threading
import tomllib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import requests

from pipeline import archive_only as archive_only_mod
from pipeline import archive_verify, changes_index, coverage_state, place_subdivisions, state_search_job
from pipeline.config import read_config
from pipeline.municipalities import KINDS

HOLDINGS_WORKERS = 8
HOLDINGS_TIMEOUT = (10, 30)
# More of the towns' holdings files than this share unreadable stops the night: what they held would stand unseen.
HOLDINGS_FAILURE_SHARE = 0.2
PUT_WORKERS = 16
USER_AGENT = "Publick coverage job"
SWITCHES, OBSERVATIONS, VERIFY, STATE, EVENTS = "switches.json", "observations", "verify", "state", "events"
ARCHIVE_TOWNS = "archive-towns"
VERIFY_WORKERS = 16
# A verification file: {"format": VERIFY_FORMAT, "version", "geoid", "state", "at", "sources": {source id: result}};
# a bare {source id: result} is read too.
VERIFY_FORMAT, VERIFY_VERSION = "publick-archive-verify", 1
# An archive-only town's archive, under the network's [storage] public_url.
ARCHIVE_ONLY_PREFIX = "archive-only"
PUBLIC_PREFIX = "coverage"
PUBLIC_CACHE = "public, max-age=3600"
# The exit code of a night whose coverage was saved but whose state search failed.
STATE_SEARCH_FAILED = 3


class Store:
    """A bucket's keys: get (None for a key that isn't there), put, delete, and the keys under a prefix, in order."""

    def __init__(self, client, bucket: str):
        self.client, self.bucket = client, bucket

    def get(self, key: str) -> bytes | None:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def put(self, key: str, body: bytes, content_type: str, cache_control: str | None = None) -> None:
        extra = {"CacheControl": cache_control} if cache_control else {}
        self.client.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType=content_type, **extra)

    def delete(self, keys: list[str]) -> None:
        for i in range(0, len(keys), 1000):
            answer = self.client.delete_objects(
                Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]], "Quiet": True})
            if errors := (answer or {}).get("Errors"):
                raise OSError(f"{len(errors)} keys not deleted, the first {errors[0].get('Key')}: "
                              f"{errors[0].get('Code')}")

    def keys(self, prefix: str) -> list[str]:
        found, token = [], None
        while True:
            args = {"Bucket": self.bucket, "Prefix": prefix, **({"ContinuationToken": token} if token else {})}
            page = self.client.list_objects_v2(**args)
            found += [item["Key"] for item in page.get("Contents", [])]
            if not page.get("IsTruncated"):
                return sorted(found)
            token = page.get("NextContinuationToken")


def _bare(name: str) -> str:
    """A municipality's name without a kind for its last word ("Barnstable Town" -> "barnstable")."""
    name = archive_verify.normalize(name)
    for kind in sorted(KINDS, key=len, reverse=True):
        if name.endswith(" " + kind):
            return name[:-len(kind) - 1]
    return name


def geoid_of(config: dict, rows: list[dict], problems: list[str] | None = None,
             places: dict[str, list[dict]] | None = None) -> str | None:
    """A town's municipality, by its census_geo: a county subdivision's code (06000US + state, county, subdivision),
    or a Census place's (16000US + state, place) where the place is the whole of one subdivision (places, by
    default pipeline/place_subdivisions.py's table). With no census_geo, by its name, where one municipality of its
    state has it (with or without a kind for its last word). problems, given, says why a town given a code wasn't
    placed, and that one was placed by its name."""
    state = str(config.get("town", {}).get("state_abbr", "")).upper()
    by_geoid = {r["geoid"]: r for r in rows if r["state"].upper() == state}
    geo = str((config.get("housing") or {}).get("census_geo") or "").strip()
    town = str(config.get("town", {}).get("name", ""))

    def refuse(why: str) -> None:
        if problems is not None:
            problems.append(f"{town}: its census_geo {geo} {why}")

    if geo.startswith("06000US") and len(geo) == 17 and geo[7:].isdigit():
        geoid = geo[7:9] + geo[12:17]
        if geoid in by_geoid:
            return geoid
        return refuse(f"is no municipality of {state}'s")
    if geo.startswith("16000US") and len(geo) == 14 and geo[7:].isdigit():
        found = (place_subdivisions.load() if places is None else places).get(geo[7:], [])
        if not found:
            return refuse(f"is a place not in the place-to-subdivision table ({place_subdivisions.PLACES.name}): "
                          "give its county subdivision's 06000US code, or add its state to the table")
        if len(found) > 1:
            return refuse(f"is {found[0]['name']}, a place in {len(found)} county subdivisions "
                          f"({', '.join(sorted(r['geoid'] for r in found))}): give the 06000US code of its own")
        part = found[0]
        if not part["fills"]:
            return refuse(f"is {part['name']}, only part of the county subdivision {part['geoid']}: not placed "
                          "there, so its documents aren't counted as the subdivision's")
        if part["geoid"] not in by_geoid:
            return refuse(f"is {part['name']}, whose county subdivision {part['geoid']} is no municipality of "
                          f"{state}'s")
        return part["geoid"]
    if geo:
        return refuse("is neither a county subdivision's code (06000US) nor a place's (16000US)")
    name = _bare(town)
    named = [g for g, r in by_geoid.items() if _bare(r["name"]) == name]
    found_by_name = named[0] if len(named) == 1 else None
    if found_by_name and problems is not None:
        problems.append(f"{town}: no census_geo; placed by its name at {found_by_name}")
    return found_by_name


def sites(network: Path, state: str, rows: list[dict], problems: list[str],
          left_out: list[str] | None = None) -> dict[str, dict]:
    """{geoid: {site_town, site, archive}} for the state's towns with a site of their own. left_out, given, gets
    each config left out (one that can't be read, placed nowhere, or placed where another is); problems gets those
    and the warnings about towns that were placed."""
    left_out = left_out if left_out is not None else []
    out = {}
    for path in sorted((network / "towns").glob("*/config/*.toml")):
        try:
            config = read_config(path, network)
        except (OSError, ValueError, tomllib.TOMLDecodeError, SystemExit) as e:
            problems.append(f"{path}: its config can't be read: {e}")
            left_out.append(path.parent.parent.name)        # its folder: its state can't be read, so it counts in each
            continue
        if str(config.get("town", {}).get("state_abbr", "")).upper() != state.upper():
            continue
        slug = path.parent.parent.name
        geoid = geoid_of(config, rows, problems)
        if not geoid:
            problems.append(f"{slug}: no municipality of {state.upper()} matches its census_geo or name")
            left_out.append(slug)
            continue
        if geoid in out:
            problems.append(f"{slug}: placed at {geoid}, as {out[geoid]['site_town']} is: left out")
            left_out.append(slug)
            continue
        storage, archiving = config.get("storage") or {}, config.get("document_archive")
        archive = (f"{storage['public_url'].rstrip('/')}/{storage.get('prefix', path.stem).strip('/')}/archive/"
                   if storage.get("public_url") and archiving is not None else None)
        domain = (config.get("site") or {}).get("domain")
        out[geoid] = {"site_town": slug, "site": f"https://{domain}" if domain else None, "archive": archive,
                      "since": (archiving or {}).get("since")}
    return out


def network_archive(network: Path) -> tuple[str | None, str | None]:
    """The network's [storage] public_url and [document_archive] since (defaults/network.toml), for archive-only
    towns."""
    try:
        with open(network / "defaults" / "network.toml", "rb") as f:
            defaults = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None, None
    return (defaults.get("storage") or {}).get("public_url"), (defaults.get("document_archive") or {}).get("since")


def archive_only_places(previous: dict | None, state: str, places: dict[str, dict], public_url: str | None,
                        since: str | None, off: dict) -> dict[str, dict]:
    """{geoid: {site_town: None, site: None, archive, since, held}} for the previous state's towns that have never
    had a site of their own, with a source opening or held, not switched off (held: whether one is held)."""
    if not public_url:
        return {}
    out = {}
    for geoid, town in ((previous or {}).get("towns") or {}).items():
        if geoid in places or geoid in off or town.get("site_town") or town.get("had_site"):
            continue
        statuses = {s.get("status") for sid, s in (town.get("sources") or {}).items() if f"{geoid}:{sid}" not in off}
        if statuses & {"opening", "held"}:
            out[geoid] = {"site_town": None, "site": None, "since": since, "held": "held" in statuses,
                          "archive": f"{public_url.rstrip('/')}/{ARCHIVE_ONLY_PREFIX}/{state.lower()}/{geoid}/archive/"}
    return out


def read_verifications(coverage: Store, st: str, previous: dict | None, observed: set[str],
                       problems: list[str]) -> dict[str, dict]:
    """{geoid: {source id: verify()'s result}}, from verify/<st>/<geoid>.json, for the towns with a source opening
    in the previous state, or observed tonight (an opening's first night). One that can't be read is named and
    passed over."""
    towns = (previous or {}).get("towns") or {}
    wanted = {g for g, t in towns.items() if any(s.get("status") == "opening" for s in (t.get("sources") or {}).values())}
    wanted |= observed
    prefix = f"{VERIFY}/{st}/"
    keys = [k for k in coverage.keys(prefix) if k[len(prefix):].removesuffix(".json") in wanted]

    def read(key):
        try:
            body = json.loads(coverage.get(key) or b"{}")
        except ValueError as e:
            return key, None, f"isn't JSON: {e}"
        except Exception as e:  # the bucket's own errors (throttling, a 5xx): this town waits a night
            return key, None, f"can't be read: {type(e).__name__}: {e}"
        at = None
        if isinstance(body, dict) and body.get("format") == VERIFY_FORMAT:
            if body.get("version") != VERIFY_VERSION:
                return key, None, f"is version {body.get('version')}, not {VERIFY_VERSION}"
            at, body = body.get("at"), body.get("sources")
        # passed is None for a source with too few documents to answer yet (archive_verify.verify()): kept, and
        # not held (coverage_state holds only passed true), so it doesn't take the town's other sources with it.
        if not isinstance(body, dict) or not all(isinstance(v, dict) and "passed" in v
                                                 and (v["passed"] is None or isinstance(v["passed"], bool))
                                                 for v in body.values()):
            return key, None, "isn't {source id: result}, each with passed true, false or null"
        return key, {sid: {**v, "at": v.get("at") or at} if at or v.get("at") else v for sid, v in body.items()}, None
    with ThreadPoolExecutor(VERIFY_WORKERS) as pool:
        found = list(pool.map(read, keys))
    out = {}
    for key, body, why in found:
        if why:
            problems.append(f"{key} left out: {why}")
        else:
            out[key[len(prefix):].removesuffix(".json")] = body
    return out


def holdings_problem(h) -> str | None:
    """Why a holdings file can't be used (it isn't one, or a source's counts or dates aren't), or None."""
    if not isinstance(h, dict) or h.get("format") != "publick-archive-holdings":
        return "not a holdings file"
    sources = h.get("sources")
    if not isinstance(sources, dict):
        return "its sources aren't an object"
    for sid, s in sources.items():
        if not isinstance(s, dict):
            return f"{sid}: not an object"
        by_kind = s.get("by_kind") or {}
        if not isinstance(by_kind, dict):
            return f"{sid}: its counts aren't counts"
        counts = [s.get("total"), s.get("scanned", 0), *by_kind.values()]
        if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
            return f"{sid}: its counts aren't counts"
        for field in ("first_document", "last_document"):
            if s.get(field) is not None:
                try:
                    date.fromisoformat(str(s[field])[:10])
                except ValueError:
                    return f"{sid}: its {field} isn't a date"
    if not isinstance(h.get("boards", []), list | type(None)):
        return "its boards aren't a list"
    return None


def fetch_holdings(places: dict[str, dict], get: Callable[[str], tuple[dict | None, str | None]],
                   problems: list[str]) -> tuple[dict[str, dict], set[str]]:
    """Each town's holdings file, read from its archive, and the towns whose file couldn't be read or used: each of
    those is left out and named in problems."""
    wanted = {g: s["archive"] + "holdings.json" for g, s in places.items() if s.get("archive")}
    with ThreadPoolExecutor(HOLDINGS_WORKERS) as pool:
        found = dict(zip(wanted, pool.map(get, wanted.values()), strict=True))
    holdings, failed = {}, set()
    for geoid, (body, error) in sorted(found.items()):
        why = error or holdings_problem(body)
        if why:
            failed.add(geoid)
            problems.append(f"{geoid}: its holdings ({wanted[geoid]}) left out: {why}")
        else:
            holdings[geoid] = body
    return holdings, failed


_local = threading.local()


def http_json(url: str) -> tuple[dict | None, str | None]:
    """A URL's JSON, or None and why not."""
    session = getattr(_local, "session", None)
    if session is None:
        session = _local.session = requests.Session()
        session.headers["User-Agent"] = USER_AGENT
    try:
        response = session.get(url, timeout=HOLDINGS_TIMEOUT)
    except requests.RequestException as e:
        return None, type(e).__name__
    if response.status_code != 200:
        return None, f"HTTP {response.status_code}"
    try:
        return response.json(), None
    except ValueError:
        return None, "not JSON"


def read_observations(coverage: Store, keys: list[str], problems: list[str]) -> list[dict]:
    """The observations in keys (JSON lines, gzipped where a key ends .gz); a file or line that can't be read is
    named in problems and passed over."""
    observations = []
    for key in keys:
        try:
            body = coverage.get(key) or b""
            text = (gzip.decompress(body) if key.endswith(".gz") else body).decode()
        except (OSError, EOFError, ValueError) as e:
            problems.append(f"{key} can't be read: {type(e).__name__}: {e}")
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except ValueError as e:
                problems.append(f"{key}:{n} isn't JSON: {e}")
                continue
            if isinstance(o, dict):
                observations.append(o)
            else:
                problems.append(f"{key}:{n} isn't an object")
    return observations


def _put_all(store: Store, files: list[tuple[str, Path]]) -> None:
    def put(item):
        key, path = item
        kind = "text/csv; charset=utf-8" if path.suffix == ".csv" else "application/json"
        store.put(key, path.read_bytes(), kind, PUBLIC_CACHE)
    with ThreadPoolExecutor(PUT_WORKERS) as pool:
        list(pool.map(put, files))


def run(state: str, rows: list[dict], places: dict[str, dict], get: Callable[[str], tuple[dict | None, str | None]],
        coverage: Store, documents: Store | None, out: Path, today: date, since: str | None, problems: list[str],
        allow_drop: int = 0, public_url: str | None = None) -> dict:
    """The night's merge, from the towns' holdings (read with get) and the coverage bucket's inputs; its outputs
    saved (to the buckets, or under out when documents is None, a dry run). Its summary: towns, sources,
    observations, holdings read and not, towns left out of the public file, events by kind."""
    st = state.lower()
    switches_body = coverage.get(SWITCHES)
    if switches_body is None:
        raise coverage_state.InputError(f"{SWITCHES} isn't in the coverage bucket: run the switches' copy first")
    switches = json.loads(switches_body)
    previous_body = coverage.get(f"{STATE}/{st}.json")
    previous = json.loads(previous_body) if previous_body else None
    coverage_state.check_previous(previous, rows, allow_drop)
    off = (switches or {}).get("off") or {}
    if previous and previous.get("generated_at") == today.isoformat():
        # A night runs once: a second run (a retry after the state was written) would count it twice. Its search
        # files are built all the same (main()): the run before may have been stopped while building them, after
        # the state was saved, and a build from the same towns is the same files. The towns are tonight's: the
        # state written today is the one they were listed from.
        problems.append(f"{STATE}/{st}.json was written today already: nothing done but the state's search")
        towns_list = archive_only_mod.towns(previous, rows, since or "", today)
        return {"done_already": True,
                "search_towns": state_search_job.towns_of(places, towns_list, public_url, off),
                "search_sites": state_search_job.sites_of(places, off)}
    holdings, failed = fetch_holdings({g: p for g, p in places.items() if g not in off}, get, problems)
    if len(failed) > max(1, (len(holdings) + len(failed)) * HOLDINGS_FAILURE_SHARE):
        raise coverage_state.InputError(f"{len(failed)} of {len(holdings) + len(failed)} towns' holdings can't be read")
    archive_only = archive_only_places(previous, state, places, public_url, since, off)
    if not public_url and archive_only_places(previous, state, places, "https://x", since, off):
        raise coverage_state.InputError("archive-only towns, but no [storage] public_url in the network's defaults")
    quiet: list[str] = []
    more, more_failed = fetch_holdings(archive_only, get, quiet)
    # An opening-only town has no holdings until its first archive night: its failure is counted, not named.
    problems += [p for p in quiet if archive_only[p.split(":", 1)[0]]["held"]]
    held_only = [g for g, p in archive_only.items() if p["held"]]
    held_failed = more_failed & set(held_only)
    if len(held_failed) > max(1, len(held_only) * HOLDINGS_FAILURE_SHARE):
        raise coverage_state.InputError(
            f"{len(held_failed)} of {len(held_only)} held archive-only towns' holdings can't be read")
    holdings, failed = {**holdings, **more}, failed | more_failed
    listed = coverage.keys(f"{OBSERVATIONS}/{st}/")
    read = set((previous or {}).get("observations_read") or [])
    observations = read_observations(coverage, [k for k in listed if k not in read], problems)
    verifications = read_verifications(coverage, st, previous, {str(o.get("geoid")) for o in observations}, problems)
    new, events = coverage_state.merge(previous, state, rows, observations, holdings, verifications, switches,
                                       {**{g: {k: v for k, v in p.items() if k != "held"} for g, p in
                                           archive_only.items()}, **places}, today, since, problems)
    new["observations_read"] = listed
    # Each archive-only town's name in the meetings server, kept in the state as first given (archive_only.py).
    archive_only_mod.name_towns(new, rows, {p["site_town"] for p in places.values() if p.get("site_town")}, problems)
    rejected = coverage_state.write_outputs(out, new, events, holdings, today)
    # The towns with no site of their own that the archive runs (pipeline/archive_only.py), for the archive's sends.
    towns_list = archive_only_mod.towns(new, rows, since or "", today)
    if not since and towns_list["towns"]:
        raise coverage_state.InputError("archive-only towns, but no [document_archive] since in the network's defaults")
    (out / ARCHIVE_TOWNS).mkdir(parents=True, exist_ok=True)
    (out / ARCHIVE_TOWNS / f"{st}.json").write_text(json.dumps(towns_list, indent=1, sort_keys=True))
    problems += [f"{g} left out of the public file: {e}" for g, e in rejected]
    left_out = {g for g, _ in rejected}
    if documents is not None:
        coverage.put(f"{EVENTS}/{st}/{today.isoformat()}.jsonl",
                     (out / EVENTS / st / f"{today.isoformat()}.jsonl").read_bytes(), "application/x-ndjson")
        public = out / PUBLIC_PREFIX
        details = [(f"{PUBLIC_PREFIX}/{st}/{p.name}", p) for p in sorted((public / st).glob("*.json"))]
        _put_all(documents, details)
        _put_all(documents, [(f"{PUBLIC_PREFIX}/{st}.csv", public / f"{st}.csv")])
        _put_all(documents, [(f"{PUBLIC_PREFIX}/{st}.json", public / f"{st}.json")])
        coverage.put(f"{ARCHIVE_TOWNS}/{st}.json", (out / ARCHIVE_TOWNS / f"{st}.json").read_bytes(), "application/json")
        # A held town's file stays where its holdings weren't read tonight (they stand a few nights).
        held = {g for g, t in new["towns"].items()
                if any(s.get("status") == "held" for s in (t.get("sources") or {}).values())}
        keep = {k for k, _ in details} | {f"{PUBLIC_PREFIX}/{st}/{g}.json" for g in failed & held}
        documents.delete([k for k in documents.keys(f"{PUBLIC_PREFIX}/{st}/") if k not in keep])
        coverage.put(f"{STATE}/{st}.json", (out / STATE / f"{st}.json").read_bytes(), "application/json")
    # The state's towns with an archive, for its search files (pipeline/state_search_job.py), which main() builds
    # after the night is saved.
    search_towns = state_search_job.towns_of(places, towns_list, public_url, off)
    return {"towns": len(new["towns"]), "sources": sum(len(t["sources"]) for t in new["towns"].values()),
            "observations": len(observations), "holdings": len(holdings), "holdings_failed": len(failed),
            "archive_only": len(archive_only), "archive_only_unread": len(more_failed),
            "archive_towns": len(towns_list["towns"]),
            "verifications": len(verifications),
            "public_left_out": len(left_out),
            "events": {e: sum(1 for x in events if x["event"] == e) for e in coverage_state.EVENTS},
            "search_towns": search_towns, "search_sites": state_search_job.sites_of(places, off)}


def write_changes_index(state: str, sites: dict[str, str], archives: dict[str, str],
                        get: Callable[[str], tuple[dict | None, str | None]], documents: Store | None, out: Path,
                        now: datetime, problems: list[str], public_url: str | None = None) -> dict:
    """The state's index of its towns' change files (pipeline/changes_index.py), saved to the documents bucket at
    coverage/changes/<st>.json, or under out in a dry run. Its summary: towns, feeds read, missing and failed; or the
    error that stopped it, which is named in problems and leaves the index of the night before. A feed that can't
    be read keeps what the night before's index, read from public_url where it's served, had read of it."""
    key = f"{PUBLIC_PREFIX}/{changes_index.key(state)}"
    previous, why = get(f"{public_url.rstrip('/')}/{key}") if public_url else (None, None)
    if why and why != changes_index.MISSING:
        problems.append(f"changes index: the night before's can't be read: {why}")
    try:
        index = changes_index.build(state, sites, archives, get, now, problems,
                                    previous if isinstance(previous, dict) else None)
        body = json.dumps(index, indent=1).encode()
        if documents is None:
            (out / key).parent.mkdir(parents=True, exist_ok=True)
            (out / key).write_bytes(body)
        else:
            documents.put(key, body, "application/json", PUBLIC_CACHE)
    except Exception as e:  # noqa: BLE001 - named, and the night's own files are already saved
        problems.append(f"changes index: {type(e).__name__}: {e}")
        return {"error": type(e).__name__}
    feeds = [f for t in index["towns"] for f in t["feeds"]]
    return {"towns": len(index["towns"]), "feeds": sum(1 for f in feeds if "unread" not in f),
            "feeds_missing": sum(1 for f in feeds if f.get("unread") == changes_index.MISSING),
            "feeds_failed": sum(1 for f in feeds if f.get("unread") not in (None, changes_index.MISSING))}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state")
    p.add_argument("--municipalities", required=True, type=Path)
    p.add_argument("--network", required=True, type=Path, help="the network's repository (its towns/ and defaults/)")
    p.add_argument("--bucket", required=True, help="the coverage bucket")
    p.add_argument("--documents-bucket", help="the documents bucket the public files go to")
    p.add_argument("--dry-run", type=Path, metavar="OUT", help="write the outputs here, to neither bucket")
    p.add_argument("--since", help="the archive's first meeting date, for a town whose config gives none")
    p.add_argument("--today")
    p.add_argument("--allow-drop", type=int, default=0, metavar="N",
                   help="go ahead though up to N of last night's towns aren't municipalities any more (and, with "
                        "--state-search, though up to N of the towns the state's search files hold are left out)")
    p.add_argument("--state-search", action="store_true", default=os.environ.get("STATE_SEARCH") == "1",
                   help="after the night, build and stage the state's search files in the coverage bucket "
                        "(pipeline/state_search_job.py); also STATE_SEARCH=1")
    a = p.parse_args(argv)
    if not a.dry_run and not a.documents_bucket:
        p.error("--documents-bucket, or --dry-run")
    import boto3
    today = date.fromisoformat(a.today) if a.today else datetime.now(timezone.utc).date()
    with open(a.municipalities) as f:
        rows = [r for r in csv.DictReader(f) if r["state"].upper() == a.state.upper()]
    if not rows:
        p.error(f"no municipalities of {a.state.upper()} in {a.municipalities}")
    problems: list[str] = []
    unplaced: list[str] = []
    places = sites(a.network, a.state, rows, problems, unplaced)
    public_url, network_since = network_archive(a.network)
    client = boto3.client("s3")
    coverage = Store(client, a.bucket)
    documents = None if a.dry_run else Store(client, a.documents_bucket)
    out = a.dry_run or Path(tempfile.mkdtemp(prefix="coverage-"))
    try:
        summary = run(a.state, rows, places, http_json, coverage, documents, out, today, a.since or network_since,
                      problems, a.allow_drop, public_url)
    except (coverage_state.InputError, ValueError) as e:
        for problem in problems:
            print(f"warning: {problem}", file=sys.stderr)
        print(f"error: {e}", file=sys.stderr)
        return 1
    search_towns = summary.pop("search_towns", None)
    search_sites = summary.pop("search_sites", None)
    search_failed = False
    if a.state_search and not a.dry_run and search_towns is not None:
        # After the night is saved, so a failure here never stops the coverage files; it's named, and the state's
        # search keeps its files of the night before.
        work = out / "state-search"
        try:
            summary["state_search"] = state_search_job.night(
                a.state, search_towns, state_search_job.Staging(coverage, a.state), work,
                state_search_job.now_utc(), problems, allow_remove=a.allow_drop, sites=search_sites)
            search_failed = bool(summary["state_search"].get("stalled"))
        except Exception as e:  # noqa: BLE001 - reported, and the job's own outputs are already saved
            problems.append(f"state search: {type(e).__name__}: {e}")
            summary["state_search"] = {"error": type(e).__name__}
            search_failed = True
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if search_towns is not None:
        # The state's index of its towns' change files: after the night and its search, so its failure stops
        # neither.
        summary["changes_index"] = write_changes_index(a.state, search_sites or {}, search_towns, http_json,
                                                       documents, out, state_search_job.now_utc(), problems,
                                                       public_url)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    # One line: the night's counts, with the towns left out (configs not placed, holdings not read, records not in
    # the public file), so a state's log says at a glance what its warnings add up to.
    print(json.dumps({"state": a.state.upper(), **summary, "sites": len(places), "sites_left_out": len(unplaced),
                      "problems": len(problems)}))
    # The coverage files are saved either way; a state search that failed is the job's failure, so it's seen.
    return STATE_SEARCH_FAILED if search_failed else 0


if __name__ == "__main__":
    sys.exit(main())
