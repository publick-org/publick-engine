"""A state's nightly coverage job: its inputs gathered, pipeline/coverage_state.py's merge run, its outputs saved.

    python -m pipeline.coverage_job STATE --municipalities FILE --network DIR --bucket NAME --documents-bucket NAME
        [--since DATE] [--today DATE] [--dry-run OUT]

- The state's towns with a site of their own are read from the network's configs (DIR/towns/*/config/*.toml): each
  is placed at its municipality by its [housing] census_geo (a county subdivision's code, or a Census place's whose
  code is the subdivision's), else by its name where only one municipality of the state has it; one that can't be
  placed is named and left out. Its site is its [site] domain; its archive, its [storage] public_url and prefix.
- Each placed town's holdings are read over HTTPS from its archive (holdings.json, pipeline/archive_holdings.py):
  one that can't be read is left out of the night's holdings, so what it held stands.
- From the coverage bucket (private): the previous state (state/<st>.json); the switches (switches.json, which must
  be there: without it every switched-off town would be switched on); the observations written since the last run
  (observations/<st>/..., read past the key the last run read to, observations_through); and the verifications
  (verify/<st>/<geoid>.json, each {source id: pipeline/archive_verify.py verify()'s result}).
- The merge's state and events go back to the coverage bucket; the public file, its CSV and the towns' detail files
  (pipeline/archive_coverage.py public_view()) to the documents bucket, under coverage/, where they're served.

The buckets are reached with the job's own credentials (boto3's usual chain). A dry run reads the coverage bucket
and writes the outputs to OUT, not to either bucket.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import tempfile
import tomllib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import requests

from pipeline import archive_verify, coverage_state
from pipeline.config import read_config

HOLDINGS_WORKERS = 8
HOLDINGS_TIMEOUT = 30
USER_AGENT = "Publick coverage job"
SWITCHES, OBSERVATIONS, VERIFY, STATE, EVENTS = "switches.json", "observations", "verify", "state", "events"
PUBLIC_PREFIX = "coverage"


class Store:
    """A bucket's keys: get (None for a key that isn't there), put, and the keys under a prefix, in order."""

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

    def keys(self, prefix: str, after: str | None = None) -> list[str]:
        found, token = [], None
        while True:
            args = {"Bucket": self.bucket, "Prefix": prefix, **({"StartAfter": after} if after else {}),
                    **({"ContinuationToken": token} if token else {})}
            page = self.client.list_objects_v2(**args)
            found += [item["Key"] for item in page.get("Contents", [])]
            if not page.get("IsTruncated"):
                return sorted(found)
            token = page.get("NextContinuationToken")


def geoid_of(config: dict, rows: list[dict]) -> str | None:
    """A town's municipality: by its census_geo (06000US + state, county, subdivision; or 16000US + state, place),
    else by its name, where one municipality of its state has it."""
    state = str(config.get("town", {}).get("state_abbr", "")).upper()
    by_geoid = {r["geoid"]: r for r in rows if r["state"].upper() == state}
    geo = str((config.get("housing") or {}).get("census_geo") or "")
    if geo.startswith("06000US") and len(geo) == 17:
        geoid = geo[7:9] + geo[12:17]
    elif geo.startswith("16000US") and len(geo) == 14:
        geoid = geo[7:14]
    else:
        geoid = None
    if geoid in by_geoid:
        return geoid
    name = archive_verify.normalize(str(config.get("town", {}).get("name", "")))
    named = [g for g, r in by_geoid.items() if archive_verify.normalize(r["name"]) in (name, name + " town")]
    return named[0] if len(named) == 1 else None


def sites(network: Path, state: str, rows: list[dict], problems: list[str]) -> dict[str, dict]:
    """{geoid: {site_town, site, archive}} for the state's towns with a site of their own."""
    out = {}
    for path in sorted((network / "towns").glob("*/config/*.toml")):
        try:
            config = read_config(path, network)
        except (OSError, ValueError, tomllib.TOMLDecodeError, SystemExit) as e:
            problems.append(f"{path}: its config can't be read: {e}")
            continue
        if str(config.get("town", {}).get("state_abbr", "")).upper() != state.upper():
            continue
        slug = path.parent.parent.name
        geoid = geoid_of(config, rows)
        if not geoid:
            problems.append(f"{slug}: no municipality of {state.upper()} matches its census_geo or name")
            continue
        storage = config.get("storage") or {}
        archive = (f"{storage['public_url'].rstrip('/')}/{storage.get('prefix', path.stem).strip('/')}/archive/"
                   if storage.get("public_url") else None)
        domain = (config.get("site") or {}).get("domain")
        out[geoid] = {"site_town": slug, "site": f"https://{domain}" if domain else None, "archive": archive}
    return out


def fetch_holdings(places: dict[str, dict], get: Callable[[str], dict | None]) -> dict[str, dict]:
    """Each town's holdings file, read from its archive; a town whose file can't be read is left out."""
    wanted = {g: s["archive"] + "holdings.json" for g, s in places.items() if s.get("archive")}
    with ThreadPoolExecutor(HOLDINGS_WORKERS) as pool:
        found = dict(zip(wanted, pool.map(get, wanted.values()), strict=True))
    return {g: h for g, h in found.items() if isinstance(h, dict) and h.get("format") == "publick-archive-holdings"}


def http_json(url: str) -> dict | None:
    try:
        response = requests.get(url, timeout=HOLDINGS_TIMEOUT, headers={"User-Agent": USER_AGENT})
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def run(state: str, rows: list[dict], places: dict[str, dict], holdings: dict[str, dict], coverage: Store,
        documents: Store | None, out: Path, today: date, since: str | None, problems: list[str]) -> dict:
    """The night's merge, from the coverage bucket's inputs; its outputs saved (to the buckets, or under out when
    documents is None, a dry run). Its summary: towns, sources, events by kind."""
    st = state.lower()
    switches_body = coverage.get(SWITCHES)
    if switches_body is None:
        raise coverage_state.InputError(f"{SWITCHES} isn't in the coverage bucket: run the switches' copy first")
    switches = json.loads(switches_body)
    previous_body = coverage.get(f"{STATE}/{st}.json")
    previous = json.loads(previous_body) if previous_body else None
    through = (previous or {}).get("observations_through")
    keys = coverage.keys(f"{OBSERVATIONS}/{st}/", after=through)
    observations = []
    for key in keys:
        body = coverage.get(key) or b""
        if key.endswith(".gz"):
            body = gzip.decompress(body)
        observations += [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    verifications = {}
    for key in coverage.keys(f"{VERIFY}/{st}/"):
        geoid = key.rsplit("/", 1)[-1].removesuffix(".json")
        verifications[geoid] = json.loads(coverage.get(key) or b"{}")
    new, events = coverage_state.merge(previous, state, rows, observations, holdings, verifications, switches, places,
                                       today, since, problems)
    new["observations_through"] = keys[-1] if keys else through
    rejected = coverage_state.write_outputs(out, new, events, holdings, today)
    problems += [f"{g} left out of the public file: {e}" for g, e in rejected]
    if documents is not None:
        coverage.put(f"{STATE}/{st}.json", (out / STATE / f"{st}.json").read_bytes(), "application/json")
        coverage.put(f"{EVENTS}/{st}/{today.isoformat()}.jsonl",
                     (out / EVENTS / st / f"{today.isoformat()}.jsonl").read_bytes(), "application/x-ndjson")
        public = out / PUBLIC_PREFIX
        for path in sorted(public.rglob("*")):
            if path.is_file():
                kind = "text/csv" if path.suffix == ".csv" else "application/json"
                documents.put(f"{PUBLIC_PREFIX}/{path.relative_to(public).as_posix()}", path.read_bytes(), kind,
                              "public, max-age=3600")
    return {"towns": len(new["towns"]), "sources": sum(len(t["sources"]) for t in new["towns"].values()),
            "observations": len(observations), "events": {e: sum(1 for x in events if x["event"] == e)
                                                          for e in coverage_state.EVENTS}}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state")
    p.add_argument("--municipalities", required=True, type=Path)
    p.add_argument("--network", required=True, type=Path, help="the network's repository (its towns/ and defaults/)")
    p.add_argument("--bucket", required=True, help="the coverage bucket")
    p.add_argument("--documents-bucket", help="the documents bucket the public files go to")
    p.add_argument("--dry-run", type=Path, metavar="OUT", help="write the outputs here, to neither bucket")
    p.add_argument("--since")
    p.add_argument("--today")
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
    places = sites(a.network, a.state, rows, problems)
    holdings = fetch_holdings(places, http_json)
    client = boto3.client("s3")
    coverage = Store(client, a.bucket)
    documents = None if a.dry_run else Store(client, a.documents_bucket)
    out = a.dry_run or Path(tempfile.mkdtemp(prefix="coverage-"))
    try:
        summary = run(a.state, rows, places, holdings, coverage, documents, out, today, a.since, problems)
    except (coverage_state.InputError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    print(json.dumps({"state": a.state.upper(), **summary, "sites": len(places), "holdings": len(holdings),
                      "problems": len(problems)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
