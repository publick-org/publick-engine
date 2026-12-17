"""Publish a built site to the sites bucket, where the network's Worker serves it.

The bucket (Cloudflare R2, Amazon S3, or any S3-compatible store) holds:

  blobs/<sha256>                       every file, stored once by its content and
                                       shared by every site (the engine's CSS,
                                       scripts and fonts are stored once in all);
                                       or, with SITES_BLOBS=site, each site's own
                                       files under sites/<domain>/blobs/<sha256>,
                                       so a site can be pruned on its own
  sites/<domain>/builds/<build>.json   one build's manifest: each path, its blob,
                                       content type and size, the addresses that
                                       have moved (redirects), each to its new one,
                                       and where its blobs are (blobs: "blobs/" or
                                       "sites/<domain>/blobs/"; a manifest without
                                       it, written before, means the first)
  sites/<domain>/current.json          the live build's manifest; the Worker
                                       (worker/index.js) reads this
  files/<host>/<prefix>.json           each of a town's saved PDFs' paths on <host>
                                       (its documents bucket, files.publick.org) under
                                       its [storage] prefix, to its meeting's page: the
                                       Worker names that page as the PDF's canonical
                                       address. Written only by a publish of the town's
                                       own site (document_store()); its key is in the
                                       manifest's document_pages, for remove-site.

Publishing uploads every file the live build doesn't already use (on a daily
run, only what changed; every file, when the live build's blobs are under the
other prefix), writes the build's manifest, then replaces current.json in one
write, so a visitor sees the old site or the new one, never a mix. Rolling
back writes an earlier manifest to current.json, once its blobs are all where
it says. Whatever serves the bucket reads each build's blobs from its
manifest's prefix, so a site can change layout with any publish.

    python -m pipeline.deploy publish  [--town gloucester] [--site _site] [--domain ...]
    python -m pipeline.deploy rollback [--town gloucester] [--build BUILD] [--domain ...]
    python -m pipeline.deploy prune    [--keep 10] [--dry-run] [--domain ... | --town ... [--slack 5]]
    python -m pipeline.deploy check    [--town gloucester] [--site _site] [--domain ...] [--wait 120]
    python -m pipeline.deploy queue    [--dry-run] [--domain ... | --town ...]
    python -m pipeline.deploy compare  [--ignore 'preview-*' ...]

check fetches the live homepage through the Worker until it is the index.html of
the built site, byte for byte, for up to --wait seconds (CHECK_SECONDS): a Worker
reuses a site's manifest for a minute, and a server that learns of a new build
some other way may take longer. (The Worker's ETag is each file's blob, but Cloudflare
drops it from HTML, so the page itself is compared.) It needs no keys.

prune deletes each site's old build manifests, then blobs no remaining
manifest uses and that are older than two days. It keeps a site's live build,
every build of the last two days, the newest build of each of the last seven
days (UTC), and the newest --keep whatever their age (for a site that seldom
publishes), so a rollback reaches back a week however often a site publishes;
a build's time is the start of its name. It is safe while a publish runs: a publish relies only on blobs its
site's live build uses, which prune keeps, and on blobs it has just uploaded,
which are too new to delete. It isn't safe beside a rollback of the same site
to a build it may delete, or two publishes of the same site at once: run a
site's publish, rollback and prune one at a time. With --domain it prunes that
site alone, reading only its own keys: its old manifests and its own unused
blobs. The shared blobs are left to a prune of the whole bucket, since another
site may use them; it prunes each site in turn, and the shared blobs only if
it could read every site.

queue sends each site in the bucket (or the one named) to the queue of the edge's
store (SITES_QUEUE_URL, Amazon SQS), as the bucket's own notice of its
current.json being written: the store's updater (worker/edge/updater.mjs) then
reads that current.json and writes the site's live build to the store, as after a
publish. It fills the store for sites published before the bucket's notices went
to the queue, and puts right one the updater gave up on. It writes nothing to the
bucket, and the updater reads each site as it is when its turn comes, so it is
safe beside publishes. It takes the bucket's settings below, and Amazon's
credentials (not an S3-compatible store's endpoint).

compare checks that a second bucket, named by the same settings with
SITES_MIRROR_ in place of SITES_ (pipeline/network.py publishes to it after
each publish), serves every site as the first does: each site's live build
there has the same files, read from the start of each current.json. A build's
name ends in the digest of its files, the same in both buckets; its time is each
publish's own. It names the sites that differ, those missing from either, and
those it couldn't read, and fails if there are any. --ignore leaves out the
sites whose address matches a pattern (sites published to the first bucket
alone, such as previews). It writes nothing.

The bucket comes from the SITES_BUCKET environment variable. An S3-compatible
store (R2) is named by its endpoint, SITES_ENDPOINT, and takes its own keys,
SITES_ACCESS_KEY_ID and SITES_SECRET_ACCESS_KEY, in the region "auto" unless
SITES_REGION says otherwise. Amazon S3 is named by the bucket's region,
SITES_REGION, without an endpoint, and takes the keys, or, with
SITES_CREDENTIALS=default, the job's own AWS credentials (boto3's: AWS_*
variables, a web identity token, an instance's role), never by default. Where a publish puts a site's files comes from SITES_BLOBS:
"shared" (the default) or "site" (above).
"""

from __future__ import annotations

import argparse
from fnmatch import fnmatch
import hashlib
import json
import mimetypes
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlsplit
from pathlib import Path

from pipeline.config import DEFAULT_TOWN, TOWN_DIR, load_config

FORMAT = 1
# The build's moved pages, each address to the one it sends readers to (build_site.REDIRECTS_FILE): put in
# the manifest, where the Worker answers them with a permanent redirect, rather than published as a file.
REDIRECTS = "redirects.json"
# The build's saved PDFs, each to its meeting's page (build_site.DOCUMENT_PAGES_FILE): stored apart from the
# site, by the PDFs' own host and folder (document_pages()), rather than published as a file.
DOCUMENT_PAGES = "document-pages.json"
DOCUMENT_PAGES_FORMAT = 1
# A town's folder in its documents bucket, as the Worker looks it up (worker/sites.js documentPage()).
FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Files a GitHub Pages build needs that the Worker doesn't.
SKIPPED = {"CNAME", ".nojekyll", REDIRECTS, DOCUMENT_PAGES}
# Content types Python's table lacks or gets wrong on some systems.
TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
         ".geojson": "application/geo+json", ".webmanifest": "application/manifest+json",
         ".xml": "application/xml", ".csv": "text/csv", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".woff2": "font/woff2",
         ".ics": "text/calendar", ".txt": "text/plain", ".md": "text/markdown", ".wasm": "application/wasm",
         # The search index's own files (pipeline/search_index.py), which its script reads as bytes.
         ".pagefind": "application/octet-stream", ".pf_meta": "application/octet-stream",
         ".pf_index": "application/octet-stream", ".pf_fragment": "application/octet-stream",
         ".pf_filter": "application/octet-stream"}
# Files under .well-known/ with no extension whose type isn't plain text.
WELL_KNOWN = {"http-message-signatures-directory": "application/http-message-signatures-directory+json",
              "apple-app-site-association": "application/json"}
TEXT = ("text/", "application/json", "application/geo+json", "application/manifest+json", "application/xml",
        "image/svg+xml")
# A blob nothing uses is kept this long before prune deletes it, so a publish
# that has uploaded blobs but not yet written its manifest keeps them. Must be
# longer than any publish takes.
BLOB_GRACE = timedelta(days=2)
# The builds a prune keeps besides the live one and the newest --keep (kept()): every build this recent, so a bad
# build and those just before it stay while it may take to notice; and the newest build of each of this many days
# (UTC), so a site can go back to how it was on any day of the week before.
KEEP_RECENT = timedelta(days=2)
KEEP_DAYS = 7
UPLOAD_THREADS = 16


def content_type(path: str) -> str:
    """The type a file is served with. A file under .well-known/ with no extension is the type its name is known
    by (WELL_KNOWN), or else plain text, as a domain-verification token is: the services that read one expect
    text, and a guess would make it a download."""
    suffix = Path(path).suffix.lower()
    if not suffix and path.startswith(".well-known/"):
        return WELL_KNOWN.get(path[len(".well-known/"):], "text/plain; charset=utf-8")
    kind = TYPES.get(suffix) or mimetypes.guess_type(path)[0] or "application/octet-stream"
    return f"{kind}; charset=utf-8" if kind.startswith(TEXT) else kind


def site_files(site_dir: Path) -> dict[str, Path]:
    """Every file to publish, by its path in the site ("meetings/index.html")."""
    return {rel: p for p in sorted(site_dir.rglob("*"))
            if p.is_file() and (rel := p.relative_to(site_dir).as_posix()) not in SKIPPED}


def site_redirects(site_dir: Path, files: dict[str, Path]) -> dict[str, str]:
    """The build's moved pages ("/meetings/old/" -> "/meetings/new/"), each sending readers to a page the
    build has. A build without the file (an older engine's) has none."""
    path = site_dir / REDIRECTS
    redirects = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    missing = sorted(to for to in redirects.values() if to.strip("/") + "/index.html" not in files)
    if missing:
        raise SystemExit(f"{site_dir}/{REDIRECTS} sends readers to pages the build doesn't have: {', '.join(missing[:5])}")
    return dict(sorted(redirects.items()))


def document_store(config: dict, domain: str) -> tuple[str, str] | None:
    """The town's documents bucket's hostname and its folder there ("files.publick.org", "gloucester-ma"), for
    a publish of the town's own site whose PDFs the Worker can name pages for: the bucket at the root of an https
    address, and the town's PDFs in a folder of their own, the first part of their path, as the Worker looks them
    up. None otherwise: a preview, another site, a town without a bucket."""
    from pipeline.documents import BucketDocuments

    if "storage" not in config or domain.lower() != config["site"]["domain"].lower():
        return None
    store = BucketDocuments(config["storage"], config["slug"], Path())
    parts = urlsplit(store.public_url)
    if parts.scheme != "https" or not parts.hostname or parts.path.strip("/") or not FOLDER.fullmatch(store.prefix):
        return None
    return parts.hostname.lower(), store.prefix


def document_pages(site_dir: Path, domain: str, host: str, prefix: str) -> dict[str, str] | None:
    """The build's saved PDFs' pages, for files/<host>/<prefix>.json: each PDF's path ("/gloucester-ma/minutes/x.pdf",
    unquoted, as the Worker compares it) to its page's address. Only PDFs in the town's own folder on its own bucket,
    and pages on the site being published: a list naming anything else is the build's mistake, and is left out.
    None for a build without the list (an older engine's, or a preview's)."""
    path = site_dir / DOCUMENT_PAGES
    if not path.exists():
        return None
    pages = {}
    for url, page in json.loads(path.read_text(encoding="utf-8")).items():
        parts = urlsplit(url)
        pdf = unquote(parts.path)
        if parts.scheme == "https" and (parts.hostname or "").lower() == host and pdf.startswith(f"/{prefix}/") \
                and isinstance(page, str) and page.startswith(f"https://{domain}/"):
            pages[pdf] = page
    return pages


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def site_key(domain: str, name: str) -> str:
    return f"sites/{domain}/{name}"


# Where a site's files are kept: one store shared by every site, or each site's own (SITES_BLOBS).
LAYOUTS = ("shared", "site")
# The settings a publish reads (make_client(), layout_from_env()), for the steps that run it to keep from the rest;
# and a second bucket's, each as SITES_MIRROR_ (pipeline/network.py mirror_steps()).
SETTINGS = ("SITES_ENDPOINT", "SITES_BUCKET", "SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY", "SITES_SESSION_TOKEN",
            "SITES_REGION", "SITES_CREDENTIALS", "SITES_BLOBS")
MIRROR_SETTINGS = tuple(k.replace("SITES_", "SITES_MIRROR_", 1) for k in SETTINGS)


def blob_prefix(domain: str, layout: str = "shared") -> str:
    if layout not in LAYOUTS:
        raise SystemExit(f"SITES_BLOBS is {layout!r}: it must be one of {', '.join(LAYOUTS)}.")
    return site_key(domain, "blobs/") if layout == "site" else "blobs/"


def manifest_blobs(manifest: dict | None, domain: str) -> str:
    """Where a build's blobs are, as its manifest says: one of the two prefixes, the shared one for a manifest
    written before they could be either."""
    prefix = (manifest or {}).get("blobs", "blobs/")
    if prefix not in (blob_prefix(domain, layout) for layout in LAYOUTS):
        raise SystemExit(f"{domain}: a manifest puts its files under {prefix!r}, which isn't one of this site's")
    return prefix


def is_missing(error: Exception) -> bool:
    response = getattr(error, "response", None) or {}
    return str(response.get("Error", {}).get("Code")) in ("404", "NoSuchKey", "NotFound")


def get_json(client, bucket: str, key: str) -> dict | None:
    try:
        return json.loads(client.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception as e:
        if is_missing(e):
            return None
        raise


def put_json(client, bucket: str, key: str, data: dict) -> None:
    body = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
    client.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json",
                      CacheControl="no-store")


def blob_exists(client, bucket: str, key: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except Exception as e:
        if is_missing(e):
            return False
        raise


def list_keys(client, bucket: str, prefix: str) -> list[dict]:
    """Every object under prefix: [{"Key": ..., "LastModified": ...}]."""
    objects, token = [], None
    while True:
        page = client.list_objects_v2(Bucket=bucket, Prefix=prefix, **({"ContinuationToken": token} if token else {}))
        objects += page.get("Contents", [])
        if not page.get("IsTruncated"):
            return objects
        token = page["NextContinuationToken"]


def publish(client, bucket: str, site_dir: Path, domain: str, town: str = "",
            now: datetime | None = None, documents: tuple[str, str] | None = None, layout: str = "shared") -> dict:
    """Publish the built site at site_dir as domain's live build. documents, the town's documents bucket's
    hostname and folder (document_store()), stores the build's list of its saved PDFs' pages there too.
    layout: where its files go (blob_prefix())."""
    now = now or datetime.now(timezone.utc)
    prefix = blob_prefix(domain, layout)
    files = site_files(site_dir)
    if "index.html" not in files:
        raise SystemExit(f"{site_dir} has no index.html; build the site first.")
    redirects = site_redirects(site_dir, files)
    entries = {}
    for rel, path in files.items():
        entries[rel] = {"blob": sha256(path), "type": content_type(rel), "size": path.stat().st_size}

    # Blobs the live build uses are kept by prune, so they're safe to reuse. Everything else is
    # uploaded, even if the bucket may have it: an old blob could be pruned before this build's
    # manifest is written, and uploading it again makes it new. A live build whose blobs are under the
    # other prefix (the site's layout changed) has none here.
    live = get_json(client, bucket, site_key(domain, "current.json"))
    digest = files_digest(entries)
    # The saved PDFs' pages' list the manifest would name: written only for a build that has one (document_pages()).
    pages_named = [f"files/{documents[0]}/{documents[1]}.json"] if documents and (site_dir / DOCUMENT_PAGES).exists() else []
    if unchanged(live, digest, prefix, redirects, pages_named):
        # The same files as the live build (a build with nothing new is the same byte for byte): nothing is written,
        # so no new build, no current.json, and the site's cached pages stay as they are.
        return {"domain": domain, "build": live["build"], "files": len(entries), "uploaded": 0,
                "previous": live["build"], "document_pages": len(live.get("document_pages") or []), "unchanged": True}
    known = {e["blob"] for e in live["files"].values()} if live and live.get("blobs", "blobs/") == prefix else set()
    paths = {}
    for rel, entry in entries.items():
        if entry["blob"] not in known:
            paths.setdefault(entry["blob"], files[rel])

    # After a failed upload, the uploads not yet started never start: the error is raised once those under way end,
    # not after every other file has been tried against a bucket that's failing. A thread can pick up the next upload
    # before the error reaches this thread, so each one checks first.
    failed = threading.Event()

    def upload(item) -> None:
        if failed.is_set():
            return
        blob, path = item
        try:
            client.put_object(Bucket=bucket, Key=f"{prefix}{blob}", Body=path.read_bytes(),
                              ContentType="application/octet-stream")
        except BaseException:
            failed.set()
            raise

    pool = ThreadPoolExecutor(UPLOAD_THREADS)
    try:
        list(pool.map(upload, paths.items()))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    uploaded = len(paths)

    pages = document_pages(site_dir, domain, *documents) if documents else None
    pages_key = f"files/{documents[0]}/{documents[1]}.json" if pages is not None else None

    build = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{digest}"
    manifest = {"format": FORMAT, "domain": domain, "town": town, "build": build,
                "created_at": now.isoformat(timespec="seconds"), "files": entries,
                "redirects": redirects, "document_pages": [pages_key] if pages_key else [], "blobs": prefix}
    put_json(client, bucket, site_key(domain, f"builds/{build}.json"), manifest)
    put_json(client, bucket, site_key(domain, "current.json"), manifest)
    # After the site is live, so a PDF is never named as belonging to a page that isn't there yet.
    if pages_key:
        put_json(client, bucket, pages_key, {"format": DOCUMENT_PAGES_FORMAT, "domain": domain, "build": build, "pages": pages})
    return {"domain": domain, "build": build, "files": len(entries), "uploaded": uploaded,
            "previous": (live or {}).get("build"), "document_pages": len(pages or {}), "unchanged": False}


def files_digest(entries: dict) -> str:
    """A build's files' digest, the end of its name (build_digest()): the same for the same files."""
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()[:10]


def site_digest(site_dir: Path) -> str:
    """The digest publish() would give the built site at site_dir."""
    return files_digest({rel: {"blob": sha256(path), "type": content_type(rel), "size": path.stat().st_size}
                         for rel, path in site_files(site_dir).items()})


def unchanged(live: dict | None, digest: str, prefix: str, redirects: dict, pages_named: list[str]) -> bool:
    """Whether the live build is the one about to be published: the same files (its digest), under the same blobs
    prefix, with the same redirects and naming the same list of saved PDFs' pages (made from the build's meetings,
    whose data/meetings.json is among its files)."""
    if not live or not live.get("build"):
        return False
    return (live.get("format") == FORMAT and build_digest(live["build"]) == digest and live.get("blobs", "blobs/") == prefix
            and (live.get("redirects") or {}) == redirects and (live.get("document_pages") or []) == pages_named)


# How long check waits for the Worker to serve a new build (it reuses a manifest for 60 seconds).
CHECK_SECONDS = 120
CHECK_EVERY = 10


def check_live(domain: str, site_dir: Path, user_agent: str, get=None, seconds: float = CHECK_SECONDS,
               every: float = CHECK_EVERY, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Whether https://<domain>/ serves the built site's index.html, asked again every `every`
    seconds for up to `seconds`. ok is False if it never does: what's live isn't what was built."""
    import requests
    expected = sha256(site_dir / "index.html")
    url = f"https://{domain}/"
    get = get or (lambda u: requests.get(u, timeout=30, allow_redirects=False, headers={
        "User-Agent": user_agent, "Accept-Language": "en", "Accept-Encoding": "identity", "Cache-Control": "no-cache"}))
    started, served, status = clock(), None, None
    while True:
        try:
            response = get(url)
            status, served = response.status_code, hashlib.sha256(response.content).hexdigest()
        except requests.RequestException as e:
            status, served = str(e)[:200], None
        if status == 200 and served == expected:
            return {"domain": domain, "ok": True, "blob": expected, "seconds": round(clock() - started)}
        if clock() - started + every > seconds:
            return {"domain": domain, "ok": False, "blob": expected, "served": served, "status": status,
                    "seconds": round(clock() - started)}
        sleep(every)


def build_names(keys: list[str], prefix: str) -> list[str]:
    """Build names from manifest keys under prefix, oldest first (names start with their UTC time)."""
    return sorted(k[len(prefix):-len(".json")] for k in keys if k.startswith(prefix) and k.endswith(".json"))


def builds(client, bucket: str, domain: str) -> list[str]:
    prefix = site_key(domain, "builds/")
    return build_names([o["Key"] for o in list_keys(client, bucket, prefix)], prefix)


def rollback(client, bucket: str, domain: str, build: str | None = None) -> dict:
    """Make an earlier build live: the given one, or the one before the live build, if its blobs are all
    where its manifest says."""
    live = (get_json(client, bucket, site_key(domain, "current.json")) or {}).get("build")
    history = builds(client, bucket, domain)
    if build is None:
        earlier = [b for b in history if live and b < live]
        if not earlier:
            raise SystemExit(f"{domain}: no build before {live}")
        build = earlier[-1]
    manifest = get_json(client, bucket, site_key(domain, f"builds/{build}.json"))
    if manifest is None:
        raise SystemExit(f"{domain}: no build {build}; builds kept: {', '.join(history) or 'none'}")
    prefix = manifest_blobs(manifest, domain)
    missing = [b for b in {e["blob"] for e in manifest["files"].values()}
               if not blob_exists(client, bucket, f"{prefix}{b}")]
    if missing:
        raise SystemExit(f"{domain}: build {build} is missing {len(missing)} files; not rolling back")
    put_json(client, bucket, site_key(domain, "current.json"), manifest)
    return {"domain": domain, "build": build, "previous": live}


def build_time(build: str) -> datetime | None:
    """When a build was published, from the start of its name (publish()); None for a name that doesn't start so."""
    try:
        return datetime.strptime(build[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def kept(history: list[str], keep: int, now: datetime) -> set[str]:
    """The builds of history (oldest first) a prune keeps, from their names alone: the newest `keep`, every one
    published within KEEP_RECENT of now, and the newest of each of the last KEEP_DAYS days (UTC, today's included).
    The live build is kept as well (kept_builds()). A name with no time is kept only as one of the newest `keep`."""
    days = {(now - timedelta(days=i)).date() for i in range(KEEP_DAYS)}
    result = set(history[-keep:]) if keep > 0 else set()
    newest = {}
    for build in history:
        published = build_time(build)
        if published is None:
            continue
        if now - published <= KEEP_RECENT:
            result.add(build)
        if published.date() in days:
            newest[published.date()] = build
    return result | set(newest.values())


def kept_builds(client, bucket: str, domain: str, keep: int, now: datetime,
                history: list[str] | None = None) -> tuple[list[str], set[str]]:
    """A site's build manifests to delete (all but those kept(), never the live one), and the blobs the builds
    kept use, by their keys (each build's under its own prefix). history: its builds, if already listed."""
    live = get_json(client, bucket, site_key(domain, "current.json"))
    history = builds(client, bucket, domain) if history is None else history
    kept_names = kept(history, keep, now) | ({live["build"]} if live else set())
    old = [site_key(domain, f"builds/{b}.json") for b in history if b not in kept_names]
    used = set()
    for build in sorted(kept_names):
        manifest = live if live and live["build"] == build else \
            get_json(client, bucket, site_key(domain, f"builds/{build}.json"))
        if manifest:
            prefix = manifest_blobs(manifest, domain)
            used |= {f"{prefix}{e['blob']}" for e in manifest.get("files", {}).values()}
    return old, used


def unused_blobs(client, bucket: str, prefix: str, used: set[str], now: datetime) -> list[str]:
    """The blobs under prefix that nothing kept uses (used: their keys), and old enough that no publish still
    in progress needs them."""
    return [o["Key"] for o in list_keys(client, bucket, prefix)
            if o["Key"] not in used and now - o["LastModified"] > BLOB_GRACE]


def delete(client, bucket: str, *batches: list[str]) -> None:
    """Delete each batch of keys in turn, a thousand to a request, stopping at the first failure."""
    for batch in batches:
        for i in range(0, len(batch), 1000):
            response = client.delete_objects(Bucket=bucket, Delete={
                "Objects": [{"Key": k} for k in batch[i:i + 1000]], "Quiet": True})
            if response.get("Errors"):
                first = response["Errors"][0]
                raise SystemExit(f"prune: {len(response['Errors'])} deletions failed, "
                                 f"e.g. {first.get('Key')}: {first.get('Message')}")


def site_domains(client, bucket: str) -> list[str]:
    """Every site in the bucket, from its folders under sites/: one listing entry a site, however many files
    each has."""
    domains, token = [], None
    while True:
        page = client.list_objects_v2(Bucket=bucket, Prefix="sites/", Delimiter="/",
                                      **({"ContinuationToken": token} if token else {}))
        domains += [p["Prefix"][len("sites/"):-1] for p in page.get("CommonPrefixes", [])]
        if not page.get("IsTruncated"):
            return sorted(domains)
        token = page["NextContinuationToken"]


def prune(client, bucket: str, keep: int = 10, dry_run: bool = False, now: datetime | None = None,
          log=None) -> dict:
    """Prune every site in the bucket, one at a time: each one's old builds and its own unused blobs. Then the
    shared blobs no kept build of any site uses, unless a site couldn't be read: its builds may use any of them.
    A site that fails is logged and left; the rest are pruned."""
    now = now or datetime.now(timezone.utc)
    log = log or (lambda line: print(line, file=sys.stderr))
    domains = site_domains(client, bucket)
    totals = {"builds_deleted": 0, "blobs_deleted": 0, "blobs_kept": 0}
    shared, failed = set(), []
    for domain in domains:
        try:
            result, used = _prune_site(client, bucket, domain, keep, dry_run, now)
        except (Exception, SystemExit) as e:
            log(f"prune: {domain}: {e}")
            failed.append(domain)
            continue
        for name in totals:
            totals[name] += result[name]
        shared |= {k for k in used if k.startswith("blobs/")}
    if not failed:
        old_blobs = unused_blobs(client, bucket, "blobs/", shared, now)
        if not dry_run:
            delete(client, bucket, old_blobs)
        totals["blobs_deleted"] += len(old_blobs)
        totals["blobs_kept"] += len(shared)
    return {"sites": len(domains), **totals, "failed": failed, "dry_run": dry_run}


def _prune_site(client, bucket: str, domain: str, keep: int, dry_run: bool, now: datetime,
                history: list[str] | None = None) -> tuple[dict, set[str]]:
    old_builds, used = kept_builds(client, bucket, domain, keep, now, history)
    own = blob_prefix(domain, "site")
    old_blobs = unused_blobs(client, bucket, own, used, now)
    if not dry_run:
        # Manifests first, so a failure part-way never leaves a kept build without its blobs.
        delete(client, bucket, old_builds, old_blobs)
    return {"domain": domain, "builds_deleted": len(old_builds), "blobs_deleted": len(old_blobs),
            "blobs_kept": sum(k.startswith(own) for k in used), "dry_run": dry_run}, used


def prune_site(client, bucket: str, domain: str, keep: int = 10, dry_run: bool = False,
               now: datetime | None = None, slack: int = 0) -> dict:
    """Prune one site: its old builds, and its own blobs (SITES_BLOBS=site) that no kept build uses. Reads only
    that site's keys, so a site's job can prune it however many sites share the bucket. A site with no more than
    slack builds to delete (by kept(), before its live build is read) is left as it is, and only its builds are
    listed: with slack, a site pruned after each publish reads its kept builds' manifests once every few publishes,
    not every time. One with no builds (a preview whose builds were deleted) may have files left."""
    now = now or datetime.now(timezone.utc)
    history = builds(client, bucket, domain)
    if history and len(set(history) - kept(history, keep, now)) <= slack:
        return {"domain": domain, "builds_deleted": 0, "blobs_deleted": 0, "blobs_kept": None, "dry_run": dry_run}
    return _prune_site(client, bucket, domain, keep, dry_run, now, history)[0]


# A manifest's build, its second key (put_json sorts them, after "blobs"), read from the start of its current.json
# so a large site's manifest isn't downloaded whole; the whole manifest when it isn't there.
BUILD_KEY = re.compile(rb'"build":"([^"\\]+)"')
BUILD_HEAD_BYTES = 1024
COMPARE_THREADS = 16


def live_build(client, bucket: str, domain: str) -> str | None:
    """The site's live build in the bucket, or None if it has none."""
    key = site_key(domain, "current.json")
    try:
        head = client.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{BUILD_HEAD_BYTES - 1}")["Body"].read()
    except Exception as e:
        if is_missing(e):
            return None
        # A store that sends the whole object's checksum with a part of it fails boto3's check: read it whole.
        if type(e).__name__ != "FlexibleChecksumError":
            raise
        head = b""
    match = BUILD_KEY.search(head)
    if match:
        return match.group(1).decode()
    manifest = get_json(client, bucket, key)
    return manifest["build"] if manifest else None


def build_digest(build: str) -> str:
    """The digest of a build's files, the end of its name: the same for the same files, whenever published."""
    return build.rsplit("-", 1)[-1]


def compare_sites(first, first_bucket: str, second, second_bucket: str, threads: int = COMPARE_THREADS,
                  ignore: tuple[str, ...] = ()) -> dict:
    """Whether the second bucket serves each site as the first does: the sites (in either bucket) whose live
    builds have the same files, those whose don't ("differ"), those live only in the first ("missing") or only in
    the second ("extra"), and those that couldn't be read ("failed", with why). Sites whose address matches one
    of the ignore patterns (fnmatch's, such as "preview-*") aren't compared."""
    domains = sorted(d for d in set(site_domains(first, first_bucket)) | set(site_domains(second, second_bucket))
                     if not any(fnmatch(d, pattern) for pattern in ignore))

    def builds(domain):
        try:
            return domain, live_build(first, first_bucket, domain), live_build(second, second_bucket, domain), None
        except Exception as e:  # noqa: BLE001 (one site that can't be read doesn't stop the rest)
            return domain, None, None, f"{type(e).__name__}: {e}"

    result = {"sites": 0, "same": 0, "differ": [], "missing": [], "extra": [], "failed": {}}
    with ThreadPoolExecutor(threads) as pool:
        for domain, ours, theirs, error in pool.map(builds, domains):
            if error:
                result["failed"][domain] = error
            elif ours is None and theirs is None:
                continue  # A folder with no live build in either: a site taken down.
            elif theirs is None:
                result["missing"].append(domain)
            elif ours is None:
                result["extra"].append(domain)
            elif build_digest(ours) == build_digest(theirs):
                result["same"] += 1
            else:
                result["differ"].append(domain)
            result["sites"] += 1
    return result


# SQS's most messages in one request.
QUEUE_BATCH = 10


def store_notice(bucket: str, domain: str) -> str:
    """A site's turn at the edge store's updater: the bucket's notice of its current.json written, which the
    updater reads only for the site it names (worker/edge/updater.mjs, changedSites())."""
    key = quote(site_key(domain, "current.json"), safe="/")
    return json.dumps({"Records": [{"eventSource": "aws:s3", "s3": {"bucket": {"name": bucket}, "object": {"key": key}}}]})


def queue_sites(client, bucket: str, queue, queue_url: str, domains: list[str] | None = None,
                dry_run: bool = False) -> dict:
    """Sends each site (every one in the bucket, unless domains are named) to the edge store's queue, a message
    a site, QUEUE_BATCH a request; a message SQS turns down is sent once more. The sites it couldn't send are
    in "failed"; a request that fails outright (credentials, the network) stops it, with the rest failed and the
    error in "error"."""
    domains = sorted(set(domains)) if domains is not None else site_domains(client, bucket)
    result = {"queue": queue_url, "sites": len(domains), "queued": 0, "failed": []}
    if dry_run:
        return {**result, "domains": domains}
    for i in range(0, len(domains), QUEUE_BATCH):
        entries = {str(n): domain for n, domain in enumerate(domains[i:i + QUEUE_BATCH])}
        for _ in range(2):
            try:
                response = queue.send_message_batch(QueueUrl=queue_url, Entries=[
                    {"Id": n, "MessageBody": store_notice(bucket, domain)} for n, domain in entries.items()])
            except Exception as e:
                result["error"] = str(e)
                result["failed"] += sorted(entries.values()) + domains[i + QUEUE_BATCH:]
                return result
            failed = {f["Id"] for f in response.get("Failed", [])}
            result["queued"] += len(entries) - len(failed)
            entries = {n: domain for n, domain in entries.items() if n in failed}
            if not entries:
                break
        result["failed"] += sorted(entries.values())
    return result


def make_client(service: str = "s3", prefix: str = "SITES_"):
    """The sites bucket's client: an S3-compatible store's (SITES_ENDPOINT) with its keys, or Amazon S3's in
    SITES_REGION, with the keys or, with SITES_CREDENTIALS=default, the job's own AWS credentials (boto3's). Says
    on stderr which bucket, endpoint and credentials it uses. With service="sqs", the edge store's queue's
    client in the same region, with the same credentials. With prefix="SITES_MIRROR_", the second bucket's
    (pipeline/network.py mirror_steps()), from its own settings."""
    bucket = os.environ.get(f"{prefix}BUCKET")
    if not bucket:
        raise SystemExit(f"Set {prefix}BUCKET to deploy.")
    keys = [k for k in (f"{prefix}ACCESS_KEY_ID", f"{prefix}SECRET_ACCESS_KEY") if os.environ.get(k)]
    if len(keys) == 1:
        raise SystemExit(f"Only {keys[0]} is set: set both keys.")
    endpoint = os.environ.get(f"{prefix}ENDPOINT") or None
    region = os.environ.get(f"{prefix}REGION") or None
    credentials = os.environ.get(f"{prefix}CREDENTIALS") or None
    if credentials not in (None, "default"):
        raise SystemExit(f"{prefix}CREDENTIALS is {credentials!r}: it may only be \"default\".")
    if keys and credentials:
        raise SystemExit(f"Set the {prefix}* keys or {prefix}CREDENTIALS=default, not both.")
    if endpoint and service != "s3":
        raise SystemExit(f"{prefix}ENDPOINT names an S3-compatible store: {service} is Amazon's, named by {prefix}REGION.")
    if endpoint and not keys:
        raise SystemExit(f"{prefix}ENDPOINT names an S3-compatible store: set {prefix}ACCESS_KEY_ID and "
                         f"{prefix}SECRET_ACCESS_KEY for it.")
    if not keys and not credentials:
        raise SystemExit(f"Set {prefix}ACCESS_KEY_ID and {prefix}SECRET_ACCESS_KEY, or {prefix}CREDENTIALS=default to use "
                         "the job's own AWS credentials.")
    if not endpoint and (not region or region == "auto"):
        raise SystemExit(f"Set {prefix}ENDPOINT for an S3-compatible store, or {prefix}REGION to the bucket's region "
                         "for Amazon S3.")
    import boto3
    from botocore.config import Config

    options = {"aws_access_key_id": os.environ[f"{prefix}ACCESS_KEY_ID"],
               "aws_secret_access_key": os.environ[f"{prefix}SECRET_ACCESS_KEY"]} if keys else {}
    if keys and os.environ.get(f"{prefix}SESSION_TOKEN"):
        # A role's keys for this job, as GitHub's OIDC gives them.
        options["aws_session_token"] = os.environ[f"{prefix}SESSION_TOKEN"]
    # A bucket that doesn't answer fails a request within minutes, not after boto3's five tries of a minute each
    # to connect and a minute to read.
    config = Config(connect_timeout=10, read_timeout=60, retries={"max_attempts": 3, "mode": "standard"},
                    # A connection for each thread that uploads or compares.
                    max_pool_connections=max(UPLOAD_THREADS, COMPARE_THREADS))
    client = boto3.client(service, endpoint_url=endpoint, region_name=region or "auto", config=config, **options)
    if service != "s3":
        return client
    print(f"Sites bucket {bucket} at {client.meta.endpoint_url}, with "
          f"{'its keys' if keys else 'the job’s own AWS credentials'}", file=sys.stderr)
    return client


def layout_from_env() -> str:
    layout = os.environ.get("SITES_BLOBS") or "shared"
    blob_prefix("", layout)
    return layout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["publish", "rollback", "prune", "check", "queue", "compare"])
    parser.add_argument("--town", help="the town (default: TOWN, except for prune and queue, which take the town's "
                                       "site alone only when it's named)")
    parser.add_argument("--domain", help="the site's address (default: the town's [site] domain)")
    parser.add_argument("--site", type=Path, default=TOWN_DIR / "_site", help="the built site (publish)")
    parser.add_argument("--result", type=Path, help="a file to write publish's result to, as JSON (its "
                        "\"unchanged\": the live build had the same files, and nothing was written)")
    parser.add_argument("--build", help="the build to make live (rollback; default: the one before)")
    parser.add_argument("--keep", type=int, default=10,
                        help="the newest builds kept per site whatever their age, besides the last two days' and "
                             "the newest of each of the last seven (prune)")
    parser.add_argument("--slack", type=int, default=0,
                        help="builds a site may have to delete before it's pruned (prune of one site)")
    parser.add_argument("--dry-run", action="store_true", help="report what prune would delete, or the sites queue would send")
    parser.add_argument("--ignore", action="append", default=[], metavar="PATTERN",
                        help="sites whose address matches (fnmatch, such as 'preview-*') compare leaves out; repeatable")
    parser.add_argument("--wait", type=float, default=CHECK_SECONDS,
                        help="seconds check waits for the new build to be served")
    args = parser.parse_args()
    for name in ("domain", "town"):
        if getattr(args, name) is not None and not getattr(args, name).strip():
            raise SystemExit(f"--{name} is empty.")
    # prune's and queue's town is the one named, never TOWN's: one of the whole bucket stays so where TOWN is set.
    named_town = args.town
    if args.town is None:
        args.town = DEFAULT_TOWN
    if args.command == "check":
        config = load_config(args.town)
        result = check_live(args.domain or config["site"]["domain"], args.site, config["site"]["user_agent"],
                            seconds=args.wait)
        print(json.dumps(result, indent=2))
        if not result["ok"]:
            print(f"::error::{result['domain']} doesn't serve the build just published (it serves "
                  f"{result.get('served') or 'nothing'}, status {result.get('status')})")
        return 0 if result["ok"] else 1
    if args.command == "compare":
        if not os.environ.get("SITES_MIRROR_BUCKET"):
            raise SystemExit("Set SITES_MIRROR_BUCKET and the second bucket's other SITES_MIRROR_ settings to compare.")
        first, second = make_client(), make_client(prefix="SITES_MIRROR_")
        result = compare_sites(first, os.environ["SITES_BUCKET"], second, os.environ["SITES_MIRROR_BUCKET"],
                               ignore=tuple(args.ignore))
        print(json.dumps(result, indent=2))
        for name, what in (("differ", "serves another build of"), ("missing", "has no live build of"),
                           ("extra", "still serves")):
            if result[name]:
                print(f"::warning::The second sites bucket {what} {len(result[name])} sites: "
                      f"{', '.join(result[name][:10])}{' and more' if len(result[name]) > 10 else ''}")
        if result["failed"]:
            domain, error = next(iter(result["failed"].items()))
            print(f"::warning::{len(result['failed'])} sites couldn't be compared, e.g. {domain}: {error}")
        return 1 if any(result[k] for k in ("differ", "missing", "extra", "failed")) else 0
    layout = layout_from_env() if args.command == "publish" else None
    queue_url = os.environ.get("SITES_QUEUE_URL") if args.command == "queue" else None
    if args.command == "queue" and not queue_url:
        raise SystemExit("Set SITES_QUEUE_URL to the edge store's queue (the sites module's current_queue_url).")
    client, bucket = make_client(), os.environ["SITES_BUCKET"]
    if args.command == "queue":
        # A town's site alone when it's named, as for prune; else every site in the bucket.
        domain = args.domain or (load_config(named_town)["site"]["domain"] if named_town else None)
        if domain and domain != domain.lower():
            # The store's keys are lowercase hostnames, as the viewer reads them; the updater passes over another.
            raise SystemExit(f"--domain {domain!r}: a site's address is lowercase.")
        result = queue_sites(client, bucket, make_client("sqs"), queue_url, [domain] if domain else None,
                             args.dry_run)
        print(json.dumps(result, indent=2))
        if result["failed"]:
            print(f"::error::{len(result['failed'])} sites weren't queued, e.g. {', '.join(result['failed'][:5])}"
                  + (f": {result['error']}" if result.get("error") else ""))
            return 1
        return 0
    if args.command == "prune":
        if args.keep < 1:
            raise SystemExit("--keep must be at least 1.")
        if args.slack < 0:
            raise SystemExit("--slack can't be negative.")
        # A town's prune is its site's alone, never the whole bucket's.
        domain = args.domain or (load_config(named_town)["site"]["domain"] if named_town else None)
        if domain:
            result = prune_site(client, bucket, domain, args.keep, args.dry_run, slack=args.slack)
        else:
            result = prune(client, bucket, args.keep, args.dry_run)
            if result["failed"]:
                print(json.dumps(result, indent=2))
                print(f"::error::prune left {len(result['failed'])} sites it couldn't read, and the shared files: "
                      f"{', '.join(result['failed'][:5])}")
                return 1
    else:
        if not args.domain and not args.town:
            raise SystemExit("Pass --domain, or --town (or set TOWN).")
        config = None
        if args.town and not args.domain:
            config = load_config(args.town)
        elif args.town and args.command == "publish":
            # Only for its documents bucket: a site published at an address of its own (publick.org) needn't be a town's.
            try:
                config = load_config(args.town)
            except (SystemExit, Exception) as e:
                print(f"No town config to name its saved PDFs' pages from: {e}", file=sys.stderr)
        domain = args.domain or config["site"]["domain"]
        if args.command == "publish":
            result = publish(client, bucket, args.site, domain, town=args.town or "",
                             documents=document_store(config, domain) if config else None, layout=layout)
            if args.result:
                args.result.write_text(json.dumps(result) + "\n", encoding="utf-8")
        else:
            result = rollback(client, bucket, domain, args.build)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
