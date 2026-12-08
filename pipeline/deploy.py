"""Publish a built site to the sites bucket, where the network's Worker serves it.

The bucket (Cloudflare R2, or any S3-compatible store) holds:

  blobs/<sha256>                       every file, stored once by its content and
                                       shared by every site (the engine's CSS,
                                       scripts and fonts are stored once in all)
  sites/<domain>/builds/<build>.json   one build's manifest: each path, its blob,
                                       content type and size, and the addresses
                                       that have moved (redirects), each to its new one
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
run, only what changed), writes the build's manifest, then replaces
current.json in one write, so a visitor sees the old site or the new one,
never a mix. Rolling back writes an earlier manifest to current.json.

    python -m pipeline.deploy publish  [--town gloucester] [--site _site] [--domain ...]
    python -m pipeline.deploy rollback [--town gloucester] [--build BUILD] [--domain ...]
    python -m pipeline.deploy prune    [--keep 10] [--dry-run]
    python -m pipeline.deploy check    [--town gloucester] [--site _site] [--domain ...]

check fetches the live homepage through the Worker until it is the index.html of
the built site, byte for byte, for up to CHECK_SECONDS: a Worker reuses a site's
manifest for a minute. (The Worker's ETag is each file's blob, but Cloudflare
drops it from HTML, so the page itself is compared.) It needs no keys.

prune deletes build manifests beyond the newest --keep for each site (never
the live one), then blobs no remaining manifest uses and that are older than
two days. It is safe while a publish runs: a publish relies only on blobs its
site's live build uses, which prune keeps, and on blobs it has just uploaded,
which are too new to delete.

The bucket comes from the SITES_ENDPOINT and SITES_BUCKET environment
variables, and its keys from SITES_ACCESS_KEY_ID and SITES_SECRET_ACCESS_KEY.
Its region from SITES_REGION, optional: R2 takes "auto", the default; Amazon S3
needs the bucket's own.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit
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
TEXT = ("text/", "application/json", "application/geo+json", "application/manifest+json", "application/xml",
        "image/svg+xml")
# A blob nothing uses is kept this long before prune deletes it, so a publish
# that has uploaded blobs but not yet written its manifest keeps them. Must be
# longer than any publish takes.
BLOB_GRACE = timedelta(days=2)
UPLOAD_THREADS = 16


def content_type(path: str) -> str:
    kind = TYPES.get(Path(path).suffix.lower()) or mimetypes.guess_type(path)[0] or "application/octet-stream"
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


def blob_exists(client, bucket: str, blob: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=f"blobs/{blob}")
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
            now: datetime | None = None, documents: tuple[str, str] | None = None) -> dict:
    """Publish the built site at site_dir as domain's live build. documents, the town's documents bucket's
    hostname and folder (document_store()), stores the build's list of its saved PDFs' pages there too."""
    now = now or datetime.now(timezone.utc)
    files = site_files(site_dir)
    if "index.html" not in files:
        raise SystemExit(f"{site_dir} has no index.html; build the site first.")
    redirects = site_redirects(site_dir, files)
    entries = {}
    for rel, path in files.items():
        entries[rel] = {"blob": sha256(path), "type": content_type(rel), "size": path.stat().st_size}

    # Blobs the live build uses are kept by prune, so they're safe to reuse. Everything else is
    # uploaded, even if the bucket may have it: an old blob could be pruned before this build's
    # manifest is written, and uploading it again makes it new.
    live = get_json(client, bucket, site_key(domain, "current.json"))
    known = {e["blob"] for e in (live or {}).get("files", {}).values()}
    paths = {}
    for rel, entry in entries.items():
        if entry["blob"] not in known:
            paths.setdefault(entry["blob"], files[rel])

    def upload(item) -> None:
        blob, path = item
        client.put_object(Bucket=bucket, Key=f"blobs/{blob}", Body=path.read_bytes(),
                          ContentType="application/octet-stream")

    with ThreadPoolExecutor(UPLOAD_THREADS) as pool:
        list(pool.map(upload, paths.items()))
    uploaded = len(paths)

    pages = document_pages(site_dir, domain, *documents) if documents else None
    pages_key = f"files/{documents[0]}/{documents[1]}.json" if pages is not None else None

    digest = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()[:10]
    build = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{digest}"
    manifest = {"format": FORMAT, "domain": domain, "town": town, "build": build,
                "created_at": now.isoformat(timespec="seconds"), "files": entries,
                "redirects": redirects, "document_pages": [pages_key] if pages_key else []}
    put_json(client, bucket, site_key(domain, f"builds/{build}.json"), manifest)
    put_json(client, bucket, site_key(domain, "current.json"), manifest)
    # After the site is live, so a PDF is never named as belonging to a page that isn't there yet.
    if pages_key:
        put_json(client, bucket, pages_key, {"format": DOCUMENT_PAGES_FORMAT, "domain": domain, "build": build, "pages": pages})
    return {"domain": domain, "build": build, "files": len(entries), "uploaded": uploaded,
            "previous": (live or {}).get("build"), "document_pages": len(pages or {})}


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
    """Make an earlier build live: the given one, or the one before the live build."""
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
    missing = [b for b in {e["blob"] for e in manifest["files"].values()} if not blob_exists(client, bucket, b)]
    if missing:
        raise SystemExit(f"{domain}: build {build} is missing {len(missing)} files; not rolling back")
    put_json(client, bucket, site_key(domain, "current.json"), manifest)
    return {"domain": domain, "build": build, "previous": live}


def prune(client, bucket: str, keep: int = 10, dry_run: bool = False, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    site_keys = [o["Key"] for o in list_keys(client, bucket, "sites/")]
    domains = sorted({k.split("/")[1] for k in site_keys if k.count("/") >= 2})
    old_builds, used = [], set()
    for domain in domains:
        live = get_json(client, bucket, site_key(domain, "current.json"))
        history = build_names(site_keys, site_key(domain, "builds/"))
        kept = set(history[-keep:]) | ({live["build"]} if live else set())
        old_builds += [site_key(domain, f"builds/{b}.json") for b in history if b not in kept]
        for build in sorted(kept):
            manifest = live if live and live["build"] == build else \
                get_json(client, bucket, site_key(domain, f"builds/{build}.json"))
            used |= {e["blob"] for e in (manifest or {}).get("files", {}).values()}
    old_blobs = [o["Key"] for o in list_keys(client, bucket, "blobs/")
                 if o["Key"][len("blobs/"):] not in used and now - o["LastModified"] > BLOB_GRACE]
    if not dry_run:
        # Manifests first, so a failure part-way never leaves a kept build without its blobs.
        for batch in (old_builds, old_blobs):
            for i in range(0, len(batch), 1000):
                response = client.delete_objects(Bucket=bucket, Delete={
                    "Objects": [{"Key": k} for k in batch[i:i + 1000]], "Quiet": True})
                if response.get("Errors"):
                    first = response["Errors"][0]
                    raise SystemExit(f"prune: {len(response['Errors'])} deletions failed, "
                                     f"e.g. {first.get('Key')}: {first.get('Message')}")
    return {"sites": len(domains), "builds_deleted": len(old_builds), "blobs_deleted": len(old_blobs),
            "blobs_kept": len(used), "dry_run": dry_run}


def make_client():
    missing = [k for k in ("SITES_ENDPOINT", "SITES_BUCKET", "SITES_ACCESS_KEY_ID", "SITES_SECRET_ACCESS_KEY")
               if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} to deploy.")
    import boto3

    return boto3.client("s3", endpoint_url=os.environ["SITES_ENDPOINT"],
                        region_name=os.environ.get("SITES_REGION") or "auto",
                        aws_access_key_id=os.environ["SITES_ACCESS_KEY_ID"],
                        aws_secret_access_key=os.environ["SITES_SECRET_ACCESS_KEY"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["publish", "rollback", "prune", "check"])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--domain", help="the site's address (default: the town's [site] domain)")
    parser.add_argument("--site", type=Path, default=TOWN_DIR / "_site", help="the built site (publish)")
    parser.add_argument("--build", help="the build to make live (rollback; default: the one before)")
    parser.add_argument("--keep", type=int, default=10, help="builds kept per site (prune)")
    parser.add_argument("--dry-run", action="store_true", help="report what prune would delete")
    args = parser.parse_args()
    if args.command == "check":
        config = load_config(args.town)
        result = check_live(args.domain or config["site"]["domain"], args.site, config["site"]["user_agent"])
        print(json.dumps(result, indent=2))
        if not result["ok"]:
            print(f"::error::{result['domain']} doesn't serve the build just published (it serves "
                  f"{result.get('served') or 'nothing'}, status {result.get('status')})")
        return 0 if result["ok"] else 1
    client, bucket = make_client(), os.environ["SITES_BUCKET"]
    if args.command == "prune":
        if args.keep < 1:
            raise SystemExit("--keep must be at least 1.")
        result = prune(client, bucket, args.keep, args.dry_run)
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
                             documents=document_store(config, domain) if config else None)
        else:
            result = rollback(client, bucket, domain, args.build)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
