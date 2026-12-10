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
  OCR_PAGES pages and OCR_SECONDS a document (ocr_pages records how many of its pages were read, when not all);
- archive/manifests/<year>.json: the documents of that year's meetings: their meeting, board, date, kind, the
  town's address for the file, its sha256, and its PDF and text above; and the addresses that couldn't be read,
  with their tries. Only a year with a change is written again, every SAVE_EVERY documents and SAVE_SECONDS
  as the run goes, so a job stopped partway keeps what it saved.

A document is archived for a past meeting (from `since` to yesterday, not cancelled) that links an agenda or minutes
(agenda_url, minutes_url) and holds none of that kind in the town's data. A file whose sha256 the town's data
already holds isn't uploaded again; it's listed as held, with the town's own file for it (agendas/<id>.pdf). One
already in the manifests (another meeting's, or a link under a new address) is listed for its meeting and not
uploaded again. Newest meetings first, up to max_per_run a run; no download starts after --hours, and the document
being read then takes at most OCR_SECONDS more. What's left is the next run's: the summary's "done" says whether
anything is. A link that fails is tried again on a later run, RETRY_HOURS or more after, MAX_TRIES times in all. A
host that answers with a browser check or a network block isn't asked again in the run, and that isn't a try.

A Word file (.docx) is kept as a PDF of its text (pipeline/wordfile.py), as the daily run keeps it. A file of a
kind that isn't read (an old .doc, an image) isn't tried again; anything else that isn't a PDF is a failed try.

The manifests are read with the bucket's keys, from the bucket itself: a town without [storage], or a run without
the keys, archives nothing, and a town whose data has no meetings.json is an error, not a town with nothing to
archive. A dry run (PUBLICK_DRY_RUN) starts from no manifests and keeps what it would save under the data folder's
meetings/archive/ (pipeline/documents.py DryRunDocuments), which a real run never reads. Requests take the vendor's
turn (pipeline/http.py, PUBLICK_VENDOR_GATE) as a town's steps do.

Usage:
    python -m pipeline.document_archive [--town gloucester] [--max-documents N] [--hours H]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pipeline import pdftext, wordfile
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import BucketDocuments, DryRunDocuments, open_documents
from pipeline.http import BrowserCheck, FetchError, dry_run, vendor_client
from pipeline.meeting_store import load_store, meetings_dir, sha256
from pipeline.request_log import STEP_ENV

TABLE = "document_archive"
FOLDER = "archive"
MANIFESTS = f"{FOLDER}/manifests"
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

    def write_manifest(self, year: str, manifest: dict) -> None:
        body = json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False).encode("utf-8")
        self.storage.put(MANIFESTS, f"{year}.json", body, cache_control=MANIFEST_CACHE)

    def put_pdf(self, sha: str, content: bytes) -> str:
        self.storage.put(f"{FOLDER}/pdf", f"{sha}.pdf", content)
        return f"pdf/{sha}.pdf"

    def put_text(self, sha: str, text: str) -> str:
        self.storage.put(f"{FOLDER}/text", f"{sha}.txt", text.encode("utf-8"))
        return f"text/{sha}.txt"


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
    or None, the pages read, the pages to read). None without Tesseract, or where no page could be read."""
    pages = min(page_count(pdf), OCR_PAGES)
    if not ocr_available() or not pages:
        return None, 0, pages
    ends, texts, read = time.monotonic() + seconds, [], 0
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "file.pdf"
        source.write_bytes(pdf.data)
        for number in range(1, pages + 1):
            left = ends - time.monotonic()
            if left <= 0:
                break
            image = Path(folder) / f"page-{number}"
            try:
                subprocess.run(["pdftoppm", "-r", str(OCR_DPI), "-f", str(number), "-l", str(number), "-singlefile",
                                "-png", str(source), str(image)], check=True, capture_output=True, timeout=left)
                done = subprocess.run(["tesseract", f"{image}.png", "stdout"], check=True, capture_output=True,
                                      timeout=max(ends - time.monotonic(), 1))
            except (subprocess.SubprocessError, OSError):
                break
            texts.append(done.stdout.decode("utf-8", "replace").strip())
            read += 1
            Path(f"{image}.png").unlink(missing_ok=True)
    return "\n\n".join(t for t in texts if t).strip() or None, read, pages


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


def run(config: dict, client, store: dict, archive: ArchiveStore, now: datetime, max_documents: int,
        deadline: float | None = None) -> dict:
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
    remaining = [w for w in wanted(store, since, today) if w["key"] not in by_url]
    # A link that failed and isn't due again (retry_due) waits; one tried MAX_TRIES times is given up.
    given_up = sum(1 for w in remaining
                   if manifests.get(w["meeting"]["date"][:4], {}).get("failed", {}).get(w["key"], {}).get("tries", 0) >= MAX_TRIES)
    todo = [w for w in remaining
            if retry_due(manifests.get(w["meeting"]["date"][:4], {}).get("failed", {}).get(w["key"]), now)]
    counts = {"archived": 0, "already_archived": 0, "held": 0, "failed": 0, "refused": 0, "waiting": 0,
              "retry_later": len(remaining) - given_up - len(todo), "given_up": given_up, "ocr": 0, "no_text": 0}
    errors, changed, written, refused_hosts = [], set(), set(), set()
    saved_at, unsaved, downloads = time.monotonic(), 0, 0

    def save() -> None:
        nonlocal saved_at, unsaved
        for year in sorted(changed):
            manifests[year]["updated_at"] = stamp
            archive.write_manifest(year, manifests[year])
            written.add(year)
        changed.clear()
        saved_at, unsaved = time.monotonic(), 0

    for i, item in enumerate(todo):
        if downloads >= max_documents or (deadline is not None and time.monotonic() > deadline):
            counts["waiting"] = len(todo) - i
            break
        if unsaved >= SAVE_EVERY or (unsaved and time.monotonic() - saved_at > SAVE_SECONDS):
            save()
        host = urlsplit(item["url"]).hostname or ""
        if host in refused_hosts:
            counts["refused"] += 1
            continue
        meeting, year = item["meeting"], item["meeting"]["date"][:4]
        manifest = manifests.setdefault(year, new_manifest(town, year))
        record = {"kind": item["kind"], "meeting": meeting["id"], "date": meeting["date"], "board": meeting.get("body"),
                  "title": meeting.get("title"), "source_url": item["url"], "archived_at": stamp}
        downloads += 1
        try:
            content, converted = wordfile.as_pdf(client.get(item["url"]).content, item["url"])
        except BrowserCheck as e:
            # The site refused the reader: it isn't asked again this run, and the link isn't charged a try.
            refused_hosts.add(host)
            counts["refused"] += 1
            errors.append(f"{item['url']}: {e}")
            continue
        except Exception as e:  # a FetchError, or a file that broke its conversion
            failed = manifest["failed"].setdefault(item["key"], {"tries": 0})
            # The same address gives the same file of a kind that isn't read: it isn't tried again.
            tries = MAX_TRIES if isinstance(e, wordfile.Unreadable) else failed["tries"] + 1
            error = str(e) if isinstance(e, FetchError) else f"{type(e).__name__}: {e}"
            failed.update(tries=tries, error=error[:300], at=stamp, meeting=meeting["id"], kind=item["kind"])
            counts["failed"] += 1
            errors.append(f"{item['url']}: {error}")
            changed.add(year)
            unsaved += 1
            continue
        sha = sha256(content)
        record.update(sha256=sha, bytes=len(content), **({"converted_from": converted} if converted else {}))
        if sha in held:
            record["held"] = held[sha]
            counts["held"] += 1
        elif sha in by_sha:
            record.update({k: by_sha[sha].get(k) for k in ("pdf", "text", "text_from", "ocr_pages") if k in by_sha[sha]})
            counts["already_archived"] += 1
        else:
            text, how, pages = text_of(content)
            try:
                record["pdf"] = archive.put_pdf(sha, content)
                record["text"] = archive.put_text(sha, text) if text else None
            except FetchError as e:
                # The bucket refused a write: nothing more is saved this run, and what's archived so far is recorded.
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
    save()
    # Done: every document wanted is archived, or its link given up.
    done = all(w["key"] in by_url or manifests.get(w["meeting"]["date"][:4], {}).get("failed", {})
               .get(w["key"], {}).get("tries", 0) >= MAX_TRIES for w in remaining)
    return {"updated_at": stamp, "since": since, "wanted": len(todo), **counts, "done": done,
            "manifests_written": sorted(written), "ocr_available": ocr_available(), "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--max-documents", type=int, default=None, help="documents downloaded at most (default: the table's max_per_run)")
    parser.add_argument("--hours", type=float, default=None, help="start no download after this many hours")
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
    # Requests take the vendor's turn (pipeline/http.py vendor_gate), as a town's steps' do.
    os.environ.setdefault(STEP_ENV, TABLE)
    client = vendor_client(None, config["site"]["user_agent"], settings=config.get("meetings", {}), delay=3.0)
    now = datetime.now(ZoneInfo(config["site"]["timezone"]))
    deadline = time.monotonic() + args.hours * 3600 if args.hours else None
    try:
        summary = run(config, client, load_store(args.data), ArchiveStore(storage), now, max_documents, deadline)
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
