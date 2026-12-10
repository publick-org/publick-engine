"""Keep a copy of each agenda and minutes the town's meetings link, with its text, apart from the site.

The daily run saves a meeting's agenda in the week or so before the meeting, and its minutes as they're posted,
from `since` on. The listings link many more: past meetings' agendas, and documents from before a reader's
`since`. This command saves those to the town's document bucket, under <prefix>/archive/, with each one's text,
for readers of the record (the meetings MCP server) rather than the site. It never writes the town's data folder:
the build, the summaries and the site don't read the archive.

  [document_archive]
  since = "2026-01-01"   # the first meeting date kept
  max_per_run = 200      # documents downloaded a run (default 200)

What's kept, under the town's [storage] prefix:
- archive/pdf/<sha256>.pdf: each file once, named for its content, so it's never written over;
- archive/text/<sha256>.txt: its text, laid out as pipeline/pdftext.py lays out a supported style, else the PDF's
  text layer, else (a scan) Tesseract's reading of its pages where the machine has Tesseract and pdftoppm;
- archive/manifests/<year>.json: the documents of that year's meetings: their meeting, board, date, kind, the
  town's address for the file, its sha256, and its PDF and text above; and the addresses that couldn't be read,
  with their tries. Only a year with a change is written again.

A document is archived for a past meeting (from `since` to yesterday, not cancelled) that links an agenda or minutes
(agenda_url, minutes_url) and holds none of that kind in the town's data. A file whose sha256 the town's data
already holds isn't uploaded again; it's listed as held, with the town's own file for it (agendas/<id>.pdf). One already in the manifests (another meeting's, or a
link under a new address) is listed for its meeting and not uploaded again. Newest meetings first, up to
max_per_run a run, and no later than --hours after the start; what's left is the next run's. A link that fails
is tried again on later runs, MAX_TRIES times in all.

A Word file (.docx) is kept as a PDF of its text (pipeline/wordfile.py), as the daily run keeps it. A file of a
kind that isn't read (an old .doc, an image) isn't tried again; anything else that isn't a PDF is a failed try.

The manifests are read with the bucket's keys: a town without [storage], or a run without the keys, archives
nothing. A dry run (PUBLICK_DRY_RUN) starts from no manifests and keeps what it would save in its copy of the
town's folder (pipeline/documents.py DryRunDocuments).

Usage:
    python -m pipeline.document_archive [--town gloucester] [--max-documents N] [--hours H]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import pdftext, wordfile
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import BucketDocuments, DryRunDocuments, open_documents
from pipeline.http import FetchError, dry_run, vendor_client
from pipeline.meeting_store import load_store, sha256

TABLE = "document_archive"
FOLDER = "archive"
MANIFESTS = f"{FOLDER}/manifests"
FORMAT, VERSION = "publick-archive", 1
MAX_PER_RUN = 200
MAX_TRIES = 3
# The kinds of document archived: the manifest's kind, the meeting's saved documents, and its link.
KINDS = (("agenda", "agendas", "agenda_url"), ("minutes", "minutes", "minutes_url"))
# A manifest changes as documents come; readers through the files host see it within minutes, not a day.
MANIFEST_CACHE = "public, max-age=300"
# Below this many letters, a PDF's text layer is taken as a scan's.
MIN_TEXT = 200
# Pages read by Tesseract, at most, and the resolution they're rendered at.
OCR_PAGES = 60
OCR_DPI = 200
OCR_SECONDS = 600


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
        return json.loads(self.storage.get(MANIFESTS, f"{year}.json"))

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


def ocr(content: bytes) -> str | None:
    """Tesseract's reading of the PDF's first OCR_PAGES pages, or None without Tesseract or if it fails."""
    if not ocr_available():
        return None
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "file.pdf"
        source.write_bytes(content)
        try:
            subprocess.run(["pdftoppm", "-r", str(OCR_DPI), "-l", str(OCR_PAGES), "-png", str(source),
                            str(Path(folder) / "page")], check=True, capture_output=True, timeout=OCR_SECONDS)
            texts = []
            for image in sorted(Path(folder).glob("page*.png")):
                done = subprocess.run(["tesseract", str(image), "stdout"], check=True, capture_output=True,
                                      timeout=OCR_SECONDS)
                texts.append(done.stdout.decode("utf-8", "replace").strip())
        except (subprocess.SubprocessError, OSError):
            return None
    return "\n\n".join(t for t in texts if t).strip() or None


def text_of(content: bytes) -> tuple[str | None, str | None]:
    """(text, how it was read): "layout" (pdftext's), "text layer", "ocr"; (None, None) for a scan without OCR."""
    try:
        laid_out, _ = pdftext.readable(content)
    except Exception:
        laid_out = None
    if laid_out:
        return laid_out, "layout"
    plain = pdftext.plain_text(content)
    if sum(c.isalnum() for c in plain) >= MIN_TEXT:
        return plain, "text layer"
    read = ocr(content)
    if read:
        return read, "ocr"
    return (plain, "text layer") if plain.strip() else (None, None)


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
    todo = [w for w in wanted(store, since, today) if w["key"] not in by_url
            and manifests.get(w["meeting"]["date"][:4], {}).get("failed", {}).get(w["key"], {}).get("tries", 0) < MAX_TRIES]
    counts = {"archived": 0, "already_archived": 0, "held": 0, "failed": 0, "waiting": 0, "ocr": 0, "no_text": 0}
    errors, changed = [], set()
    for i, item in enumerate(todo):
        if i >= max_documents or (deadline is not None and time.monotonic() > deadline):
            counts["waiting"] = len(todo) - i
            break
        meeting, year = item["meeting"], item["meeting"]["date"][:4]
        manifest = manifests.setdefault(year, new_manifest(town, year))
        record = {"kind": item["kind"], "meeting": meeting["id"], "date": meeting["date"], "board": meeting.get("body"),
                  "title": meeting.get("title"), "source_url": item["url"], "archived_at": stamp}
        try:
            content, converted = wordfile.as_pdf(client.get(item["url"]).content, item["url"])
        except FetchError as e:
            failed = manifest["failed"].setdefault(item["key"], {"tries": 0})
            # The same address gives the same file of a kind that isn't read: it isn't tried again.
            tries = MAX_TRIES if isinstance(e, wordfile.Unreadable) else failed["tries"] + 1
            failed.update(tries=tries, error=str(e)[:300], at=stamp, meeting=meeting["id"], kind=item["kind"])
            counts["failed"] += 1
            errors.append(f"{item['url']}: {e}")
            changed.add(year)
            continue
        sha = sha256(content)
        record.update(sha256=sha, bytes=len(content), **({"converted_from": converted} if converted else {}))
        if sha in held:
            record["held"] = held[sha]
            counts["held"] += 1
        elif sha in by_sha:
            record.update({k: by_sha[sha].get(k) for k in ("pdf", "text", "text_from")})
            counts["already_archived"] += 1
        else:
            text, how = text_of(content)
            try:
                record["pdf"] = archive.put_pdf(sha, content)
                record["text"] = archive.put_text(sha, text) if text else None
            except FetchError as e:
                # The bucket refused a write: nothing more is saved this run, and what's archived so far is recorded.
                errors.append(str(e))
                counts["waiting"] = len(todo) - i
                break
            record["text_from"] = how
            counts["ocr"] += how == "ocr"
            counts["no_text"] += text is None
            by_sha[sha] = record
            counts["archived"] += 1
        manifest["documents"][item["key"]] = record
        manifest["failed"].pop(item["key"], None)
        by_url[item["key"]] = record
        changed.add(year)
    written = []
    for year in sorted(changed):
        manifests[year]["updated_at"] = stamp
        archive.write_manifest(year, manifests[year])
        written.append(year)
    return {"updated_at": stamp, "since": since, "wanted": len(todo), **counts, "manifests_written": written,
            "ocr_available": ocr_available(), "errors": errors}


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
    storage = open_documents(config, args.data)
    if not isinstance(storage, BucketDocuments):
        print(f"::error::[{TABLE}] needs the town's [storage] bucket: the archive is kept there, not in the data folder.")
        return 1
    max_documents = args.max_documents if args.max_documents is not None else config[TABLE].get("max_per_run", MAX_PER_RUN)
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
