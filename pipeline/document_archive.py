"""Keep a copy of each agenda and minutes the town's meetings link, with its text, apart from the site.

The daily run saves a meeting's agenda in the week or so before the meeting, and its minutes as they're posted,
from `since` on. The listings link many more: past meetings' agendas, and documents from before a reader's
`since`. This command saves those to the town's document bucket, under <prefix>/archive/, with each one's text,
for readers of the record (the meetings MCP server) rather than the site. The build, the summaries and the site
don't read the archive, and only a dry run writes in the town's data folder (below). Run one at a time for a town:
two at once each write the year's manifest, and the later one's wins (what the other saved is downloaded again).

  [document_archive]
  since = "2026-01-01"   # the first meeting date kept
  max_per_run = 200      # documents downloaded a run (default 200)

What's kept, under the town's [storage] prefix:
- archive/pdf/<sha256>.pdf: each file once, named for its content, so it's never written over;
- archive/text/<sha256>.txt: its text, laid out as pipeline/pdftext.py lays out a supported style, else the PDF's
  text layer, else (a scan) Tesseract's reading of its pages where the machine has Tesseract and pdftoppm, up to
  OCR_PAGES pages and OCR_SECONDS a document (ocr_pages records the pages read and the PDF's pages, when not all;
  a reading cut short is kept as it is);
- archive/listing.json: the listing pass's findings (pipeline/archive_listing.py): the links the town's own
  listings gave from since on, read back past its readers' windows, that its data doesn't hold or link;
- archive/manifests/<year>.json: the documents of that year's meetings: their meeting, board, date, kind, the
  town's address for the file, its sha256, and its PDF and text above; and the addresses that couldn't be read,
  with their tries. Only a year with a change is written again, every SAVE_EVERY documents and SAVE_SECONDS
  as the run goes, so a job stopped partway keeps what it saved.

A document is archived for a past meeting (from `since` to yesterday, not cancelled) that links an agenda or minutes
(agenda_url, minutes_url) and holds none of that kind in the town's data, or that the town's listings gave when read
back to since by the listing pass, run once a town before its first run with that since
(pipeline/archive_listing.py), and the data doesn't hold or link; a link to a viewer (a Laserfiche portal's
DocView.aspx) is downloaded from its file's address (FILE_LINKS), unless the town's reader doesn't download from its
portal ([laserfiche_meetings] download = false: the portal answers with a browser check, never worked around), when
it's left linked and not asked for ("linked_only"). A file whose sha256 the town's data already holds isn't uploaded
again; it's listed as held, with the town's own file for it (agendas/<id>.pdf). One already in the manifests
(another meeting's, or a link under a new address) is listed for its meeting and not uploaded again. A town whose
listings link nothing its data doesn't hold, with no manifest yet, gets an empty one for its newest past meeting's
year, so the archive is seen to have run. Newest meetings first, up to max_per_run downloads a run; no download
starts after --hours, and the document being read then takes its download's retries and at most OCR_SECONDS of OCR
more. What's left is the next run's. The summary's "kept" counts the documents the archive lists in all; "data_from"
gives the first meeting in the town's data, "listed_from" how far back its listings were read, and "listed" the
links that gave still wanted; "more_now" says a run now would have more to do; "done" that nothing is left but links
given up; "next_retry_at" when the first link waiting to be tried again is due. A link that fails is tried again on
a later run, RETRY_HOURS or more after, MAX_TRIES times in all. A host that refuses the reader (a browser check, a
network block, a refused lane, a vendor with no turn free) isn't asked again in the run, and that costs no try: such
a town isn't done until the host lets the reader in. A host that times out or can't be reached costs the link asked
a try, and isn't asked again in the run.

A Word file (.docx) is kept as a PDF of its text (pipeline/wordfile.py), as the daily run keeps it. A file of a
kind that isn't read (an old .doc, an image) isn't tried again; anything else that isn't a PDF is a failed try.

The manifests are read with the bucket's keys, from the bucket itself: a town without [storage], or a run without
the keys, archives nothing, and a town whose data has no meetings.json is an error, not a town with nothing to
archive. A dry run (PUBLICK_DRY_RUN) starts from no manifests and keeps what it would save under the data folder's
meetings/archive/ (pipeline/documents.py DryRunDocuments), which a real run never reads. It takes no vendor's turn
(pipeline/http.py VendorGate): a turn is held until the process ends, and a run of hours would keep the town's daily
steps from the vendor. Its requests are spaced as its client spaces a host's, and how many towns are archived at
once is the scheduler's to keep small. So a vendor the network limits (a limit for the gate) would be read around
its limit: until the archive takes a turn a request, a network that sets one passes the vendor's name in
--skip-vendors, whose links wait (the summary's "skipped") and leave the town not done. A link's vendor is the
gate's name for it: its meeting's reader's (pipeline/meeting_reader.py Reader.vendor, "boardbook"), or, for a
reader of any site, the link's host, as pipeline/http.py vendor_of() names it.

Usage:
    python -m pipeline.document_archive [--town gloucester] [--max-documents N] [--hours H] [--skip-vendors boardbook,a.example,...]
"""

from __future__ import annotations

import argparse
import functools
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pipeline import archive_listing, browser_checks, laserfiche, meeting_sources, pdftext, rhythms, wordfile
from pipeline.config import CONFIG_DIR, DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import BucketDocuments, DryRunDocuments, open_documents
from pipeline.http import (VENDOR_BUSY_KIND, VENDOR_GATE_ENV, BrowserCheck, FetchError, Refused, dry_run, gate_slug,
                           vendor_client)
from pipeline.meeting_store import load_store, meetings_dir, sha256

TABLE = "document_archive"
FOLDER = "archive"
MANIFESTS = f"{FOLDER}/manifests"
# The listing pass's findings (pipeline/archive_listing.py), at archive/listing.json.
LISTING = "listing.json"
FORMAT, VERSION = "publick-archive", 1
MAX_PER_RUN = 200
MAX_TRIES = 3
# A failed link is tried again no sooner than this after its last try, so a site down for a day doesn't use them up.
RETRY_HOURS = 20
# The manifests are saved as the run goes, after this many documents or seconds, whichever comes first.
SAVE_EVERY = 25
SAVE_SECONDS = 300
# The kinds of document archived: the manifest's kind, the meeting's saved documents, and its link.
KINDS = (("agenda", "agendas", "agenda_url"), ("minutes", "minutes", "minutes_url"))
# A manifest changes as documents come; readers through the files host see it within minutes, not a day.
MANIFEST_CACHE = "public, max-age=300"
# Below this many letters, a PDF's text layer is taken as a scan's.
MIN_TEXT = 200
# Pages read by Tesseract, at most, the resolution they're rendered at, and the time a document's reading may take.
OCR_PAGES = 60
OCR_DPI = 200
OCR_SECONDS = 300


class ArchiveStore:
    """The archive's files in the town's document bucket (pipeline/documents.py), under archive/."""

    def __init__(self, storage: BucketDocuments):
        self.storage = storage

    def manifest_years(self) -> list[str]:
        """The years with a manifest. A dry run's bucket can't be listed: it has none."""
        if isinstance(self.storage, DryRunDocuments):
            return []
        prefix = self.storage.key(MANIFESTS, "")
        years, token = [], None
        while True:
            args = {"Bucket": self.storage.bucket, "Prefix": prefix, **({"ContinuationToken": token} if token else {})}
            try:
                page = self.storage.client.list_objects_v2(**args)
            except Exception as e:
                raise FetchError(f"storage: could not list the archive's manifests: {e}") from e
            for item in page.get("Contents", []):
                name = item["Key"][len(prefix):]
                if name.endswith(".json") and name[:-5].isdigit():
                    years.append(name[:-5])
            if not page.get("IsTruncated"):
                return sorted(years)
            token = page.get("NextContinuationToken")

    def read_manifest(self, year: str) -> dict:
        """The year's manifest from the bucket itself, never a file of the same name in the data folder (a dry
        run's)."""
        try:
            body = self.storage.client.get_object(Bucket=self.storage.bucket,
                                                  Key=self.storage.key(MANIFESTS, f"{year}.json"))["Body"].read()
        except Exception as e:
            raise FetchError(f"storage: could not read the archive's {year} manifest: {e}") from e
        return json.loads(body)

    def read_listing(self) -> dict | None:
        """The listing pass's last findings, or None: none yet, or a dry run's (which has no bucket to read)."""
        if isinstance(self.storage, DryRunDocuments):
            return None
        try:
            body = self.storage.client.get_object(Bucket=self.storage.bucket,
                                                  Key=self.storage.key(FOLDER, LISTING))["Body"].read()
        except Exception as e:
            if "NoSuchKey" in str(e) or "404" in str(e) or "Not Found" in str(e):
                return None
            raise FetchError(f"storage: could not read the archive's listing: {e}") from e
        try:
            found = json.loads(body)
        except ValueError as e:
            # Read again from the start, and written over: never a town stopped by a file it can't read.
            print(f"::warning::The archive's listing isn't JSON ({e}): the town's listings are read again.")
            return None
        return found if isinstance(found, dict) and found.get("format") == archive_listing.FORMAT else None

    def write_listing(self, listing: dict) -> None:
        body = json.dumps(listing, indent=1, sort_keys=True, ensure_ascii=False).encode("utf-8")
        self.storage.put(FOLDER, LISTING, body, cache_control=MANIFEST_CACHE)

    def write_manifest(self, year: str, manifest: dict) -> None:
        body = json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False).encode("utf-8")
        self.storage.put(MANIFESTS, f"{year}.json", body, cache_control=MANIFEST_CACHE)

    def put_pdf(self, sha: str, content: bytes) -> str:
        self.storage.put(f"{FOLDER}/pdf", f"{sha}.pdf", content)
        return f"pdf/{sha}.pdf"

    def put_text(self, sha: str, text: str) -> str:
        self.storage.put(f"{FOLDER}/text", f"{sha}.txt", text.encode("utf-8"))
        return f"text/{sha}.txt"


def clock() -> float:
    """The run's clock (time.monotonic), its own so a test can set it."""
    return time.monotonic()


def new_manifest(town: str, year: str) -> dict:
    return {"format": FORMAT, "version": VERSION, "town": town, "year": year, "documents": {}, "failed": {}}


def held_files(store: dict) -> dict[str, str]:
    """The town's own file (agendas/<id>.pdf) for the sha256 of each document its data holds."""
    return {doc["sha256"]: f"{field}/{doc['file']}" for m in store.values() for _, field, _ in KINDS
            for doc in m.get(field) or [] if doc.get("sha256") and doc.get("file")}


def wanted(store: dict, since: str, today: str) -> list[dict]:
    """The documents to archive, newest meeting first: for each past meeting from since on, not cancelled, each kind
    it links and holds none of. Each is {"key", "kind", "url", "meeting"}, keyed by meeting, kind and address."""
    found = []
    for meeting in store.values():
        day = meeting.get("date") or ""
        if not since <= day < today or meeting.get("status") == "cancelled":
            continue
        for kind, field, link in KINDS:
            url = meeting.get(link)
            if url and not meeting.get(field):
                found.append({"key": f"{meeting['id']}|{kind}|{url}", "kind": kind, "url": url, "meeting": meeting})
    found.sort(key=lambda w: (w["meeting"]["date"], w["meeting"]["id"], w["kind"]), reverse=True)
    return found


def ocr_available() -> bool:
    return bool(shutil.which("tesseract") and shutil.which("pdftoppm"))


def page_count(pdf: pdftext.Pdf) -> int:
    try:
        return len(pdf.reader().pages)
    except Exception:
        return 0


def ocr(pdf: pdftext.Pdf, seconds: float = OCR_SECONDS) -> tuple[str | None, int, int]:
    """Tesseract's reading of the PDF's pages, a page at a time, up to OCR_PAGES and for `seconds` in all: (its text
    or None, the pages read, the PDF's pages). A page Tesseract can't read is passed over; one that takes too long
    ends the reading. None without Tesseract, or where no page could be read."""
    total = page_count(pdf)
    pages = min(total, OCR_PAGES)
    if not ocr_available() or not pages:
        return None, 0, total
    ends, texts, read = clock() + seconds, [], 0
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "file.pdf"
        source.write_bytes(pdf.data)
        for number in range(1, pages + 1):
            left = ends - clock()
            if left <= 0:
                break
            image = Path(folder) / f"page-{number}"
            try:
                subprocess.run(["pdftoppm", "-r", str(OCR_DPI), "-f", str(number), "-l", str(number), "-singlefile",
                                "-png", str(source), str(image)], check=True, capture_output=True, timeout=left)
                done = subprocess.run(["tesseract", f"{image}.png", "stdout"], check=True, capture_output=True,
                                      timeout=max(ends - clock(), 1))
            except subprocess.CalledProcessError:
                continue
            except (subprocess.SubprocessError, OSError):
                break
            finally:
                Path(f"{image}.png").unlink(missing_ok=True)
            texts.append(done.stdout.decode("utf-8", "replace").strip())
            read += 1
    return "\n\n".join(t for t in texts if t).strip() or None, read, total


def text_of(content: bytes) -> tuple[str | None, str | None, list[int] | None]:
    """(text, how it was read, [pages read, pages] where OCR read only some): how is "layout" (pdftext's), "text
    layer" or "ocr"; (None, None, None) for a scan without OCR."""
    pdf = pdftext.read(content)
    try:
        laid_out, _ = pdftext.readable(pdf)
    except Exception:
        laid_out = None
    if laid_out:
        return laid_out, "layout", None
    plain = pdftext.plain_text(pdf)
    if sum(c.isalnum() for c in plain) >= MIN_TEXT:
        return plain, "text layer", None
    read, pages_read, pages = ocr(pdf)
    if read:
        return read, "ocr", None if pages_read == pages else [pages_read, pages]
    return (plain, "text layer", None) if plain.strip() else (None, None, None)


def retry_due(failed: dict | None, now: datetime) -> bool:
    """Whether a link that failed (its manifest's "failed" entry) is tried again now."""
    if not failed:
        return True
    if failed.get("tries", 0) >= MAX_TRIES:
        return False
    try:
        last = datetime.fromisoformat(failed.get("at") or "")
    except ValueError:
        return True
    return (now - last).total_seconds() >= RETRY_HOURS * 3600


# A meeting's link that opens a viewer rather than the file (a Laserfiche portal's DocView.aspx, as a daily run links
# it): each gives the file's address for a link of its form, else None. The manifest keeps the meeting's link.
FILE_LINKS = (laserfiche.file_url_of,)


def linked_only(config: dict, url: str) -> bool:
    """Whether a link's file is one the town's reader doesn't download, so neither does the archive: a Laserfiche
    viewer's, where the town's [laserfiche_meetings] says download = false."""
    return (laserfiche.file_url_of(url) is not None
            and config.get("laserfiche_meetings", {}).get("download", True) is False)


def file_link(url: str) -> str:
    """Where a meeting's link to a document is downloaded from: the file behind a viewer, else the link itself."""
    for of in FILE_LINKS:
        found = of(url)
        if found:
            return found
    return url


@functools.cache
def reader_vendor(source: str | None) -> str | None:
    """The vendor the meeting source's reader names (Reader.vendor), or None for a source without one of its own."""
    found = meeting_sources.BY_SOURCE.get(source or "")
    if not found or not found.module:
        return None
    return importlib.import_module(found.module).READER.vendor


def vendor_of(meeting: dict, url: str) -> str:
    """The gate's name for the vendor a link is read from: its meeting's reader's, else the link's host."""
    return gate_slug(reader_vendor(meeting.get("source")) or (urlsplit(url).hostname or "").lower())


def run(config: dict, client, store: dict, archive: ArchiveStore, now: datetime, max_documents: int,
        deadline: float | None = None, skip_vendors: tuple[str, ...] = (), listing: dict | None = None) -> dict:
    """Archive what the town's data links and, with the listing pass's findings (listing), what its listings gave
    from since on beyond that, newest first, within the run's limits; give the run's summary."""
    settings = config[TABLE]
    since, today = str(settings["since"]), now.date().isoformat()
    stamp = now.isoformat(timespec="seconds")
    town = config["slug"]
    manifests = {year: archive.read_manifest(year) for year in archive.manifest_years()}
    by_url, by_sha = {}, {}
    for manifest in manifests.values():
        for key, doc in manifest["documents"].items():
            by_url[key] = doc
            if doc.get("pdf"):
                by_sha.setdefault(doc["sha256"], doc)
    held = held_files(store)

    def failed_entry(item: dict) -> dict | None:
        return manifests.get(item["meeting"]["date"][:4], {}).get("failed", {}).get(item["key"])

    own = wanted(store, since, today)
    keys = {w["key"] for w in own}
    listed = [w for w in archive_listing.still_wanted((listing or {}).get("links") or [], store, since, today)
              if w["key"] not in keys]
    both = sorted(own + listed, key=lambda w: (w["meeting"]["date"], w["meeting"]["id"], w["kind"]), reverse=True)
    found = [w for w in both if w["key"] not in by_url]
    remaining = [w for w in found if not linked_only(config, w["url"])]
    given_up = sum(1 for w in remaining if (failed_entry(w) or {}).get("tries", 0) >= MAX_TRIES)
    # A link that failed and isn't due again (retry_due) waits for a later run.
    todo = [w for w in remaining if retry_due(failed_entry(w), now)]
    counts = {"archived": 0, "already_archived": 0, "held": 0, "failed": 0, "refused": 0, "unreachable": 0, "skipped": 0,
              "waiting": 0, "retry_later": len(remaining) - given_up - len(todo), "given_up": given_up, "ocr": 0,
              "no_text": 0, "linked_only": len(found) - len(remaining)}
    errors, changed, written = [], set(), set()
    # Hosts not asked again this run: those that refused the reader, and those that couldn't be reached.
    refused_hosts, unreachable_hosts = set(), set()
    saved_at, unsaved, downloads = clock(), 0, 0

    def save() -> None:
        nonlocal saved_at, unsaved
        for year in sorted(changed):
            manifests[year]["updated_at"] = stamp
            archive.write_manifest(year, manifests[year])
            written.add(year)
        changed.clear()
        saved_at, unsaved = clock(), 0

    def fail(item: dict, manifest: dict, e: Exception) -> None:
        nonlocal unsaved
        failed = manifest["failed"].setdefault(item["key"], {"tries": 0})
        # The same address gives the same file of a kind that isn't read: it isn't tried again.
        tries = MAX_TRIES if isinstance(e, wordfile.Unreadable) else failed["tries"] + 1
        error = str(e) if isinstance(e, FetchError) else f"{type(e).__name__}: {e}"
        failed.update(tries=tries, error=error[:300], at=stamp, meeting=item["meeting"]["id"], kind=item["kind"])
        counts["failed"] += 1
        errors.append(f"{item['url']}: {error}")
        changed.add(item["meeting"]["date"][:4])
        unsaved += 1

    try:
        for i, item in enumerate(todo):
            if downloads >= max_documents or (deadline is not None and clock() > deadline):
                counts["waiting"] = len(todo) - i
                break
            if unsaved >= SAVE_EVERY or (unsaved and clock() - saved_at > SAVE_SECONDS):
                save()
            host = (urlsplit(item["url"]).hostname or "").lower()
            if skip_vendors and vendor_of(item["meeting"], item["url"]) in skip_vendors:
                counts["skipped"] += 1
                continue
            if host in refused_hosts:
                counts["refused"] += 1
                continue
            if host in unreachable_hosts:
                counts["unreachable"] += 1
                continue
            meeting, year = item["meeting"], item["meeting"]["date"][:4]
            manifest = manifests.setdefault(year, new_manifest(town, year))
            record = {"kind": item["kind"], "meeting": meeting["id"], "date": meeting["date"],
                      "board": meeting.get("body"), "title": meeting.get("title"), "source_url": item["url"],
                      "archived_at": stamp}
            downloads += 1
            try:
                url = file_link(item["url"])
                content, converted = wordfile.as_pdf(client.get(url).content, url)
            except FetchError as e:
                if isinstance(e, (BrowserCheck, Refused)) or getattr(e, "kind", None) == VENDOR_BUSY_KIND:
                    # The host refused the reader: not asked again this run, and the link isn't charged a try.
                    refused_hosts.add(host)
                    counts["refused"] += 1
                    errors.append(f"{item['url']}: {e}")
                    continue
                if getattr(e, "kind", None) in ("timeout", "connection"):
                    # A host that can't be reached isn't asked for its other links this run.
                    unreachable_hosts.add(host)
                fail(item, manifest, e)
                continue
            except Exception as e:  # a file that broke its conversion
                fail(item, manifest, e)
                continue
            sha = sha256(content)
            record.update(sha256=sha, bytes=len(content), **({"converted_from": converted} if converted else {}))
            if sha in held:
                record["held"] = held[sha]
                counts["held"] += 1
            elif sha in by_sha:
                record.update({k: by_sha[sha][k] for k in ("pdf", "text", "text_from", "ocr_pages")
                               if k in by_sha[sha]})
                counts["already_archived"] += 1
            else:
                text, how, pages = text_of(content)
                try:
                    record["pdf"] = archive.put_pdf(sha, content)
                    record["text"] = archive.put_text(sha, text) if text else None
                except FetchError as e:
                    # The bucket refused a write: nothing more is saved this run, and what's archived so far is
                    # recorded.
                    errors.append(str(e))
                    counts["waiting"] = len(todo) - i
                    break
                record["text_from"] = how
                if pages:
                    record["ocr_pages"] = pages
                counts["ocr"] += how == "ocr"
                counts["no_text"] += text is None
                by_sha[sha] = record
                counts["archived"] += 1
            manifest["documents"][item["key"]] = record
            manifest["failed"].pop(item["key"], None)
            by_url[item["key"]] = record
            changed.add(year)
            unsaved += 1
    except BaseException:
        # Stopped partway (an error, the job's signal): what was archived since the last save is saved, if it can be.
        try:
            save()
        except Exception as e:
            print(f"::warning::The archive's manifests could not be saved as the run stopped: {e}", file=sys.stderr)
        raise
    # A town whose listings link nothing beyond what its data holds has nothing to archive: it gets a manifest,
    # empty, once, so a reader can tell an archive that has run from one that hasn't. Its year is its newest past
    # meeting's from since on (this year's with none), a year its site's export lists and a reader asks for.
    if not manifests and not found and not errors:
        year = max((d for m in store.values() if since <= (d := m.get("date") or "") < today), default=today)[:4]
        manifests[year] = new_manifest(town, year)
        changed.add(year)
    save()
    left = [w for w in remaining if w["key"] not in by_url and (failed_entry(w) or {}).get("tries", 0) < MAX_TRIES]
    due = [failed_entry(w) for w in left if failed_entry(w) and not retry_due(failed_entry(w), now)]
    later = min((datetime.fromisoformat(f["at"]) + timedelta(hours=RETRY_HOURS) for f in due if f.get("at")),
                default=None)
    return {"updated_at": stamp, "since": since, "wanted": len(todo), **counts,
            # The documents the archive lists in all, this run's and earlier runs'.
            "kept": sum(len(m["documents"]) for m in manifests.values()),
            # A run now would have documents to download: what this run's cap, deadline or bucket left.
            "more_now": bool(counts["waiting"]),
            "done": not left, "next_retry_at": later.isoformat(timespec="seconds") if later else None,
            "manifests_written": sorted(written), "ocr_available": ocr_available(),
            # The first meeting the town's data has, and how far back its listings were read for the archive (the
            # listing pass's since, None before one) and the links that gave beyond the data, still wanted.
            "data_from": min((m.get("date") for m in store.values() if m.get("date")), default=None),
            "listed_from": (listing or {}).get("listed_from"),
            "listed": sum(1 for w in listed if w["key"] not in by_url),
            "listing_complete": (listing or {}).get("complete") if listing else None,
            "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--max-documents", type=int, default=None, help="documents downloaded at most (default: the table's max_per_run)")
    parser.add_argument("--hours", type=float, default=None, help="start no download after this many hours")
    parser.add_argument("--skip-vendors", default="", help="vendors not asked, by the gate's names, comma-separated")
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, TABLE):
        return 0
    if "since" not in config[TABLE]:
        raise SystemExit(f"[{TABLE}] needs since, the first meeting date archived.")
    if not (meetings_dir(args.data) / "meetings.json").exists():
        print(f"::error::No meetings/meetings.json in {args.data}: the town's data must be there (a store-only "
              "town's pulled first) before its documents can be archived.")
        return 1
    storage = open_documents(config, args.data)
    if not isinstance(storage, BucketDocuments):
        print(f"::error::[{TABLE}] needs the town's [storage] bucket: the archive is kept there, not in the data folder.")
        return 1
    max_documents = args.max_documents if args.max_documents is not None else config[TABLE].get("max_per_run", MAX_PER_RUN)
    # No vendor's turn, even where the job's environment names a gate (above).
    os.environ.pop(VENDOR_GATE_ENV, None)
    client = vendor_client(None, config["site"]["user_agent"], settings=config.get("meetings", {}), delay=3.0)
    now = datetime.now(ZoneInfo(config["site"]["timezone"]))
    deadline = clock() + args.hours * 3600 if args.hours else None
    try:
        skip_vendors = tuple(gate_slug(v) for v in args.skip_vendors.split(",") if v.strip())
        archive, store, since = ArchiveStore(storage), load_store(args.data), str(config[TABLE]["since"])
        listing = archive.read_listing()
        if archive_listing.due(listing, since, now, config):
            # The town's listings read back to since (pipeline/archive_listing.py), within the job's hours: the
            # hosts the daily run holds back aren't asked, and a vendor held back tonight waits.
            # A first pass may take the night's hours; a later one at most a share (archive_listing.SHARE), the rest
            # being tonight's downloads'. Without --hours, a pass has no limit (a run by hand).
            share = 1.0 if listing is None else archive_listing.SHARE
            timeout = max(deadline - clock(), 0.0) * share if deadline is not None else None
            held = browser_checks.hold(rhythms.load_checks(args.data), now, config["slug"])
            print(f"::group::Listing {config['slug']}'s documents from {since} (pipeline/archive_listing.py)",
                  flush=True)
            listing = archive_listing.list_documents(args.town, CONFIG_DIR, args.data, config, store, since, now,
                                                     listing, timeout, skip_vendors, held)
            print("::endgroup::", flush=True)
            for name, step in listing["steps"].items():
                if not step["ok"]:
                    print(f"::warning::Listing {config['slug']}: {name}: {step.get('error')}", flush=True)
            archive.write_listing(listing)
        summary = run(config, client, store, archive, now, max_documents, deadline, skip_vendors, listing)
    except FetchError as e:
        print(f"::error::The archive could not be read or saved: {e}")
        return 1
    print(json.dumps(summary, indent=2))
    for error in summary["errors"]:
        print(f"::warning::{error}")
    if dry_run():
        print(f"Dry run: what would be archived is in {args.data / 'meetings' / FOLDER}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
