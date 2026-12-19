"""Keep a copy of each agenda and minutes the town's meetings link, with its text, apart from the site.

The daily run saves a meeting's agenda in the week or so before the meeting, and its minutes as they're posted,
from `since` on. The listings link many more: past meetings' agendas, and documents from before a reader's
`since`. This command saves those to the town's document bucket, under <prefix>/archive/, with each one's text,
for readers of the record (the meetings MCP server) rather than the site. It also keeps the text of each meeting's latest
agenda and minutes that the town's data does hold (below), so a reader of the record has every document's text. The build, the summaries and the site
don't read the archive, and only a dry run writes in the town's data folder (below). Run one at a time for a town:
two at once each write the year's manifest, and the later one's wins (what the other saved is downloaded again).

  [document_archive]
  since = "2026-01-01"   # the first meeting date kept
  max_per_run = 200      # documents downloaded a run (default 200)
  backfill_per_run = 0   # while backfilling, documents downloaded a run: 0, as many as the run's hours fit
  max_texts_per_run = 500  # held documents read from their PDFs a run (default 500)

What's kept, under the town's [storage] prefix:
- archive/pdf/<sha256>.pdf: each file once, named for its content, so it's never written over;
- archive/text/<sha256>.txt: its text, laid out as pipeline/pdftext.py lays out a supported style, else the PDF's
  text layer, else (a scan) Tesseract's reading of its pages where the machine has Tesseract and pdftoppm, up to
  OCR_PAGES pages and OCR_SECONDS a document (ocr_pages records the pages read and the PDF's pages, when not all;
  a reading cut short is kept as it is);
- archive/listing.json: the listing pass's findings (pipeline/archive_listing.py): the links the town's own
  listings gave from since on, read back past its readers' windows, that its data doesn't hold or link; and
  archive/listing-meetings.json.gz, the pass's scratch store, which its next pass goes on from;
- archive/holdings.json: what the manifests hold, a source and a board at a time (pipeline/archive_holdings.py),
  written at the end of each run;
- archive/manifests/index.json: the years with a manifest (format publick-archive-index), for a reader that can't
  list the bucket (pipeline/archive_query.py), written by a run that finds it missing or out of date;
- archive/manifests/<year>.json: the documents of that year's meetings: their meeting, board, date, kind, the
  town's address for the file, its sha256, and its PDF and text above, with when its PDF was read and the readings
  of it that failed (read_at, read_failures; read_record()); and the addresses that couldn't be read,
  with their tries. Only a year with a change is written again, every SAVE_EVERY documents and SAVE_SECONDS
  as the run goes, so a job stopped partway keeps what it saved.

A document is archived for a past meeting (from `since` to yesterday, not cancelled) that links an agenda, minutes or
packet (agenda_url, minutes_url, packet_url) and holds none of that kind in the town's data, or that the town's listings gave when read
back to since by the listing pass, run once a town before its first run with that since
(pipeline/archive_listing.py), and the data doesn't hold or link; a state portal's copy (Rhode Island's Open Meetings portal) of a meeting's
agenda or minutes the town's own listings give, held or still to come, isn't (archive_listing.portal_copies(): the
town's copy is archived, the portal's only where it's missing; "portal_copies" counts those left out), and nor is a
link the listings gave whose document their reader made from a web page's text (an agenda typed into a meeting's
notice): its address is a page, not a file ("from_pages" counts those; made_from_page()); a link to a viewer (a Laserfiche portal's
DocView.aspx, a Google Drive file's or Doc's) is downloaded from its file's address (FILE_LINKS; Google's page for a
large file is confirmed once, and its sign-in for a private one is said as such), unless the town's reader doesn't
download from its portal ([laserfiche_meetings] download = false: the portal answers with a browser check, never
worked around), when it's left linked and not asked for ("linked_only"). A file whose sha256 the town's data already
holds isn't uploaded again; it's listed as held, with the town's own file for it (agendas/<id>.pdf). One already in
the manifests (another meeting's, or a link under a new address) is listed for its meeting and not uploaded again. A
town whose listings link nothing its data doesn't hold, with no manifest yet, gets an empty one for its newest past
meeting's year, so the archive is seen to have run. Newest meetings first, up to max_per_run downloads a run (a
town backfilling, with more due than that, takes up to backfill_per_run, or as many as its hours fit; backfill()); no
download starts after --hours, and the document being read then takes its download's retries and at most OCR_SECONDS
of OCR more. What's left is the next run's. The summary's "kept" counts the documents the archive lists in all;
"data_from" gives the first meeting in the town's data, "listed_from" how far back its listings were read, and
"listed" the links that gave still wanted; "more_now" says a run now would have more to do; "done" that nothing is
left but links given up; "next_retry_at" when the first link waiting to be tried again is due. A link that fails is
tried again on a later run, RETRY_HOURS or more after, MAX_TRIES times in all. A host that refuses the reader (a
browser check, a network block, a refused lane, a vendor with no turn free, a Retry-After past the client's cap) isn't asked again in the run, and that
costs no try: such a town isn't done until the host lets the reader in. A host that times out or can't be reached
costs the link asked a try, and isn't asked again in the run.

The documents the town's data holds (each meeting's latest agenda and minutes, from `since` on, upcoming meetings
included) are listed too, keyed <meeting>|<kind>|held, with the town's own file (held) and their text under
archive/text/, so the archive has the text of every document the town's meetings have. The text is the one the
summaries already read where their record has it (summaries/<sha256>.json: the PDF's laid-out text, or its text
layer), which costs nothing; else it's read from the town's own file, at its public address on the documents host,
as an archived document's is,
up to max_texts_per_run a run. A scan is read by OCR; only where OCR reads nothing is a language model's reading
of it, which its summary's record already has, kept instead ("text_from": "language model"). A held document
whose text a manifest already lists, for its sha256, isn't read again; one a meeting no longer holds as its latest
keeps its entry until the meeting's next is listed under the same key.

Each recording's machine transcript (data/meetings/recordings.json, kept under the town's transcripts/) is listed the
same way, keyed <meeting>|transcript|<recording>, with "held": "transcripts/<file>", its text a copy of the transcript
under archive/text/ and "text_from": "machine transcript", read from its public address within the same cap. It's a
speech-to-text reading of the recording, not the record: the minutes are, once posted.

At the end of a run, the town's search file is built from the manifests (pipeline/fulltext_index.py): every listed
document's text in one SQLite full-text index, at archive/search/fulltext.sqlite.gz.

An Agenda Center agenda that's only a list of its items' files, or blank, is kept as its packet, which has the files,
where the packet has more pages (pipeline/agendacenter.py agenda_packet(): one more request), as the daily run keeps
it; its entry's source_url is the packet's address, and "cover_checked" says the agenda was looked at. A packet the site
can't give now is a failed try, and the last try keeps the agenda as it is. An Agenda Center agenda archived without
"cover_checked" (before packets were kept) is looked at once, from the archive's own copy (no request to the town), up
to max_texts_per_run a run: one that's a list of files or blank is downloaded again, as its packet; any other is
marked checked.

A meeting's packet (packet_url: the papers that go with its agenda, posted as a file of their own; pipeline/packets.py)
is archived as its agenda and minutes links are, as kind "packet", for a past meeting, unless it's the meeting's
agenda (a town that posts one file); the daily run never downloads one, and nothing summarizes it. One longer than
MAX_PACKET_BYTES isn't read further, and one of a page with no words on it isn't kept: each is left unsupported
(fetch_packet()). The summary's "packets_archived" counts those listed
this run ("packets" counts the Agenda Center covers kept as their packets, below). A packet the archive already keeps
as its meeting's agenda (such a cover's) isn't downloaded again (without_covers()).

A Word file (.docx) is kept as a PDF of its text (pipeline/wordfile.py), as the daily run keeps it, and so are an
older Word file (.doc) and an email saved as a file (.eml) (pipeline/oldfiles.py). A file of a kind that isn't read
(an image, a spreadsheet, an encrypted .doc) is "unsupported": not tried again, and not counted as failed. A link
that redirects to a sign-in page (an address naming a login, or a page asking for a password: not_public()) is
"unavailable": the file isn't public, so it isn't failed, and is asked again only UNAVAILABLE_RECHECK_DAYS after.
Anything else that isn't a PDF is a failed try. The summary gives how many links are left unsupported and unavailable, and "held_reasons": why each
file downloaded this run was one the town's data already holds (held_reason()), a count for each reason.

The manifests are read with the bucket's keys, from the bucket itself: a town without [storage], or a run without
the keys, archives nothing, and a town whose data has no meetings.json is an error, not a town with nothing to
archive. A dry run (PUBLICK_DRY_RUN) starts from no manifests and keeps what it would save under the data folder's
meetings/archive/ (pipeline/documents.py DryRunDocuments), which a real run never reads. Where the environment
names a vendor gate (PUBLICK_VENDOR_GATE, pipeline/http.py VendorGate), it holds a vendor's turn only while it reads
that vendor, a slice of its links at a time, the vendors taking turns (in_turns()), and a listing step runs
holding its vendor's turn (archive_listing.list_documents()). A vendor with no turn free goes to the back of the
line, and after a few such asks waits for the next run (the summary's "refused"); its requests are spaced as its client spaces a host's. --skip-vendors names vendors not asked at all,
whose links wait (the summary's "skipped") and leave the town not done. A link's vendor is the
gate's name for it: its meeting's reader's (pipeline/meeting_reader.py Reader.vendor, "boardbook"), or, for a
reader of any site, the link's host, as pipeline/http.py vendor_of() names it.

A town with no site of its own (pipeline/archive_only.py) runs the same way, from a folder made for the run: its
generated config, and a data folder whose meetings store is empty, so every document is the listing pass's and none
is held. With --archive-only (its entry in its state's list), the run then checks each new source's first documents
(pipeline/archive_opening.py), writes the check to --verify, and its holdings file counts only the sources that
passed, so a source whose documents aren't yet known to be the town's isn't listed in a public file. Its listing
steps that ended ok are read again daily (relist_days()); --relist-now reads them all again tonight, whenever they
last ran (for a town whose source is known to have news), and leaves a failing step to its wait.

Usage:
    python -m pipeline.document_archive [--town gloucester] [--max-documents N] [--hours H] [--skip-vendors boardbook,a.example,...]
        [--gate-vendors opengov,...] [--archive-only ENTRY --verify FILE --municipalities CSV... [--relist-now]]
"""

from __future__ import annotations

import argparse
import functools
import importlib
import json
import math
import os
import shlex
import html
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests

from pipeline import (agendacenter, archive_changes, archive_holdings, archive_listing, browser_checks, data_format, finalsite, fulltext_index, htmlfile, laserfiche, linkpage, listings,
                      meeting_sources, oldfiles, packets, pdftext, recordings, rhythms, wordfile)
from pipeline.config import CONFIG_DIR, DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import BucketDocuments, DryRunDocuments, open_documents
from pipeline.http import (GATE_ERROR_KIND, VENDOR_BUSY_KIND, VENDOR_GATE_ENV, BrowserCheck, FetchError, RateLimited, Refused, VendorGate, dry_run, gate_slug,
                           read_limited, vendor_client)
from pipeline.meeting_store import load_store, meetings_dir, sha256

TABLE = "document_archive"
FOLDER = "archive"
MANIFESTS = f"{FOLDER}/manifests"
# The listing pass's findings (pipeline/archive_listing.py), at archive/listing.json, and the scratch copy's store it
# goes on from, at archive/listing-meetings.json.gz.
LISTING = "listing.json"
LISTING_KEPT = "listing-meetings.json.gz"
FORMAT, VERSION = "publick-archive", 1
# The index of the years with a manifest, at archive/manifests/index.json (ArchiveStore.write_index()): a reader over
# HTTPS (pipeline/archive_query.py) can't list the bucket, and the years go back to the town's own since.
INDEX, INDEX_FORMAT, INDEX_VERSION = "index.json", "publick-archive-index", 1
MAX_PER_RUN = 200
# Held documents read from their PDFs a run, at most: their summaries' records give the rest's text, at no cost.
MAX_TEXTS_PER_RUN = 500
# Held files that fail to be read one after another before a run reads no more of them: the host, not the files.
HELD_FAILURES_IN_A_ROW = 5
# Held documents listed between saves of the manifests, in place of SAVE_EVERY: most cost no read, and a town's first
# run can list thousands, each save writing the whole year's manifest.
HELD_SAVE_EVERY = 500
MAX_TRIES = 3
# A failed link is tried again no sooner than this after its last try, so a site down for a day doesn't use them up.
RETRY_HOURS = 20
# The manifests are saved as the run goes, after this many documents or seconds, whichever comes first.
SAVE_EVERY = 25
SAVE_SECONDS = 300
# The kinds of document archived: the manifest's kind, the meeting's saved documents, and its link. A packet
# (pipeline/packets.py) is never saved by the daily run, so it has no saved documents: only its link.
KINDS = (("agenda", "agendas", "agenda_url"), ("minutes", "minutes", "minutes_url"), ("packet", "packets", packets.FIELD))
# A packet longer than this isn't downloaded (a runaway answer, not a long packet): its link is left unsupported.
MAX_PACKET_BYTES = agendacenter.MAX_PACKET_BYTES
# Any other file longer than this isn't downloaded either (fetch_file()'s limit): one whose Content-Length is past
# it isn't read at all, and one that passes it as it's read isn't read further. It's TooLarge, with a warning in the
# run's log: the archive leaves its link unsupported, not asked for again. Past the largest agenda file seen (209 MB),
# so it stops a runaway answer, not a real document.
MAX_FILE_BYTES = 256 * 1024 * 1024
# A download read a piece at a time that breaks off (a dropped connection) is asked for again this many times more,
# this many seconds apart, as the client asks again a request that gets no answer (http.PoliteClient).
STREAM_RETRIES, STREAM_RETRY_SECONDS = 2, 10
# A manifest changes as documents come; readers through the files host see it within minutes, not a day.
MANIFEST_CACHE = "public, max-age=300"
# Below this many letters, a PDF's text layer is taken as a scan's.
MIN_TEXT = 200
# Pages read by Tesseract, at most, the resolution they're rendered at, and the time a document's reading may take.
OCR_PAGES = 60
OCR_DPI = 200
OCR_SECONDS = 300
# A one-page packet whose images cover at least this share of the page is a scan, not an empty page (fetch_packet()).
SCANNED = 0.5


class TooLarge(FetchError):
    """A file not kept for its size: longer than its kind's limit (MAX_FILE_BYTES, MAX_PACKET_BYTES), or an empty
    packet (fetch_packet()). Left unsupported, not asked for again."""


class NotPublic(FetchError):
    """A link that answered with a sign-in page, not its file: the file isn't public ("unavailable"), and isn't asked
    for again."""


# A failed entry's reason, for a link not tried again that isn't a failure: a file of a kind that isn't read, or one
# that isn't public. An entry without one failed MAX_TRIES times ("given_up").
UNSUPPORTED, UNAVAILABLE = "unsupported", "unavailable"
# A link left unavailable is asked again after this many days: a file may be made public, or posted, since.
UNAVAILABLE_RECHECK_DAYS = 30
# The error wordfile.Unreadable gave a file of another kind before a .doc or an .eml was read (oldfiles.py): such an
# entry, given up without a reason, is tried once more.
OLD_UNREADABLE = "a file of a kind that isn't read"


class HostDown(FetchError):
    """The documents host timed out or couldn't be reached: no try is charged, and no more held files are read this
    run."""


class ArchiveStore:
    """The archive's files in the town's document bucket (pipeline/documents.py), under archive/."""

    def __init__(self, storage: BucketDocuments, user_agent: str = "Publick document archive"):
        self.storage = storage
        self.user_agent = user_agent
        self._session = None
        # The years with a manifest, once listed (manifest_years()), with those written since; and the years the
        # index lists, once read (keep_index()).
        self._years: set[str] | None = None
        self._indexed: set[str] | None = None
        self._index_read = False

    def read_held(self, folder: str, name: str) -> bytes:
        """A file the town's data holds (agendas/<file>), read from its public address on the documents host as any
        reader reads it: the archive's own keys read and write archive/ alone. A file the data folder has (a dry run's
        or a town without a bucket's) is read from there."""
        url = self.storage.url(folder, name)
        if not url.startswith("https://"):
            return self.storage.get(folder, name)
        if self._session is None:
            self._session = requests.Session()
            self._session.headers["User-Agent"] = self.user_agent
        try:
            response = self._session.get(url, timeout=60)
        except requests.RequestException as e:
            raise HostDown(f"{url}: {type(e).__name__}", kind="connection") from e
        if response.status_code != 200:
            # A file's own answer, a try for that file: a run's reads stop after HELD_FAILURES_IN_A_ROW of them.
            raise FetchError(f"{url}: it answered {response.status_code}", status=response.status_code)
        return response.content

    def manifest_years(self) -> list[str]:
        """The years with a manifest. A dry run's bucket can't be listed: it has none."""
        if isinstance(self.storage, DryRunDocuments):
            self._years = set()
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
                self._years = set(years)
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
        body = utf8(json.dumps(listing, indent=1, sort_keys=True, ensure_ascii=False))
        self.storage.put(FOLDER, LISTING, body, cache_control=MANIFEST_CACHE)

    def read_listing_kept(self, now: datetime) -> tuple[dict | str | None, dict]:
        """The store the listing pass's last scratch copy left and its readers' notes on it
        (archive_listing.kept_listing()), or (None, {}): none yet, a dry run's, or a stale or broken one.
        archive_listing.UNREADABLE where the bucket couldn't be read: the pass reads from the start tonight, and
        keeps the store as it is (never a town stopped by it)."""
        if isinstance(self.storage, DryRunDocuments):
            return None, {}
        try:
            body = self.storage.client.get_object(Bucket=self.storage.bucket,
                                                  Key=self.storage.key(FOLDER, LISTING_KEPT))["Body"].read()
        except Exception as e:
            if "NoSuchKey" in str(e) or "404" in str(e) or "Not Found" in str(e):
                return None, {}
            print(f"::warning::The archive's kept listing store couldn't be read ({e}): the town's listings are "
                  "read from the start tonight, and the store is kept as it was.", flush=True)
            return archive_listing.UNREADABLE, {}
        return archive_listing.kept_listing(body, now)

    def write_listing_kept(self, meetings: dict, town: str, now: datetime, notes: dict | None = None) -> None:
        """Keep the listing pass's scratch store, with its readers' notes on it, for the next pass; one that can't
        be saved is a warning (the next pass reads from the start, or from the store and notes kept before, which
        are written together), never the night's error."""
        try:
            self.storage.put(FOLDER, LISTING_KEPT, archive_listing.kept_file(meetings, town, now, notes),
                             cache_control=MANIFEST_CACHE)
        except FetchError as e:
            print(f"::warning::{town}: the listing pass's store couldn't be kept: {e}", flush=True)

    def write_holdings(self, holdings: dict) -> None:
        body = utf8(json.dumps(holdings, indent=1, sort_keys=True, ensure_ascii=False))
        self.storage.put(FOLDER, archive_holdings.FILE, body, cache_control=MANIFEST_CACHE)

    def write_changes(self, changes: dict) -> None:
        body = utf8(json.dumps(changes, indent=1, sort_keys=True, ensure_ascii=False))
        self.storage.put(FOLDER, archive_changes.FILE, body, cache_control=MANIFEST_CACHE)

    def write_manifest(self, year: str, manifest: dict) -> None:
        # The index first, so it lists every year with a manifest. One that can't be saved now is a warning: the
        # manifest is saved all the same, and the run's end tries the index again (main()).
        try:
            self.keep_index({year})
        except FetchError as e:
            print(f"::warning::The manifests' index could not be saved: {e}", flush=True)
        body = utf8(json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False))
        self.storage.put(MANIFESTS, f"{year}.json", body, cache_control=MANIFEST_CACHE)
        self._years.add(year)

    def read_index(self) -> set[str] | None:
        """The years the index lists, or None: none yet, one that can't be read (written again), or a dry run's."""
        if isinstance(self.storage, DryRunDocuments):
            return None
        try:
            body = self.storage.client.get_object(Bucket=self.storage.bucket,
                                                  Key=self.storage.key(MANIFESTS, INDEX))["Body"].read()
            years = json.loads(body).get("years")
        except Exception:  # missing (NoSuchKey), unreadable or not an index: written again
            return None
        return set(years) if isinstance(years, list) and all(isinstance(y, str) for y in years) else None

    def write_index(self, years) -> None:
        body = utf8(json.dumps({"format": INDEX_FORMAT, "version": INDEX_VERSION, "years": sorted(set(years))},
                               indent=1))
        self.storage.put(MANIFESTS, INDEX, body, cache_control=MANIFEST_CACHE)

    def keep_index(self, more=()) -> None:
        """Write the index where it doesn't list the years with a manifest (and more, about to have one), and there
        are any: it's read once, and kept as written. Run after the run (main()), for an archive with no index yet."""
        if self._years is None:
            self.manifest_years()
        years = self._years | set(more)
        if not self._index_read:
            self._indexed, self._index_read = self.read_index(), True
        if years and years != self._indexed:
            self.write_index(years)
            self._indexed = years

    def read_pdf(self, path: str) -> bytes:
        """A file the archive saved (pdf/<sha256>.pdf, as its manifest names it), read with the archive's keys."""
        return self.storage.get(FOLDER, path)

    def put_pdf(self, sha: str, content: bytes) -> str:
        self.storage.put(f"{FOLDER}/pdf", f"{sha}.pdf", content)
        return f"pdf/{sha}.pdf"

    def put_text(self, sha: str, text: str, version: str | None = None) -> str:
        """Save a document's text, at text/<sha256>.txt, or text/<sha256>.<version>.txt for a text given again
        after it was withheld: a name of its own, since a cache may still hold the first name's empty file."""
        name = f"{sha}.{version}.txt" if version else f"{sha}.txt"
        self.storage.put(f"{FOLDER}/text", name, utf8(text))
        return f"text/{name}"

    def text_files(self, sha: str) -> list[str]:
        """The names of a document's text files that aren't empty yet (text/<sha256>.txt and any version of it).
        A dry run's bucket can't be listed: it names the first alone."""
        if isinstance(self.storage, DryRunDocuments):
            return [f"{sha}.txt"]
        prefix = self.storage.key(f"{FOLDER}/text", sha)
        try:
            page = self.storage.client.list_objects_v2(Bucket=self.storage.bucket, Prefix=prefix)
        except Exception as e:
            raise FetchError(f"storage: could not list {sha}'s texts: {e}") from e
        names = [item["Key"].rsplit("/", 1)[-1] for item in page.get("Contents", []) if item.get("Size", 1)]
        return [n for n in names if n == f"{sha}.txt" or (n.startswith(f"{sha}.") and n.endswith(".txt"))]

    def blank_text(self, path: str) -> None:
        """Write a text file over, empty and never to be cached (the archive's role writes and never deletes)."""
        folder, _, name = f"{FOLDER}/{path}".rpartition("/")
        self.storage.put(folder, name, b"", cache_control=BLANK_CACHE)


def clock() -> float:
    """The run's clock (time.monotonic), its own so a test can set it."""
    return time.monotonic()


def new_manifest(town: str, year: str) -> dict:
    return {"format": FORMAT, "version": VERSION, "town": town, "year": year, "documents": {}, "failed": {}}


def held_files(store: dict) -> dict[str, str]:
    """The town's own file (agendas/<id>.pdf) for the sha256 of each document its data holds."""
    return {doc["sha256"]: f"{field}/{doc['file']}" for m in store.values() for _, field, _ in KINDS
            for doc in m.get(field) or [] if doc.get("sha256") and doc.get("file")}


def held_by(store: dict) -> dict[str, list[tuple[str, str]]]:
    """The meetings and kinds that hold each sha256 the town's data holds: [(meeting id, kind)]."""
    found: dict[str, list[tuple[str, str]]] = {}
    for m in store.values():
        for kind, field, _ in KINDS:
            for doc in m.get(field) or []:
                if doc.get("sha256") and doc.get("file"):
                    found.setdefault(doc["sha256"], []).append((m.get("id"), kind))
    return found


def held_reason(holders: list[tuple[str, str]], meeting_id: str, kind: str) -> str:
    """Why a downloaded file is one the town's data already holds, from the meetings and kinds that hold it:
    "own_other_kind" (the meeting holds it as its other kind: a minutes link that gives the agenda),
    "other_meeting" (another meeting holds it as the same kind: the same file posted for two meetings), or
    "other_meeting_other_kind"."""
    if any(m == meeting_id for m, _ in holders):
        return "own_other_kind"
    if any(k == kind for _, k in holders):
        return "other_meeting"
    return "other_meeting_other_kind"


TRANSCRIPTS = "transcripts"


def site_meetings(meetings: dict, town_recordings: dict | None = None, moved: dict | None = None) -> dict:
    """The meetings as the site shows them, for the documents it holds: each one's minutes less any that aren't its
    own (listings.its_minutes(): an agenda posted again where the minutes go, or another meeting's), and the
    recordings its transcript is made from ("held_transcripts": pipeline/recordings.py chosen(), once every part is
    transcribed, as recordings.attach() gives the site its transcript). meetings: listings.read()'s, put together
    as the site's are (moved, its records' ids to theirs), or the store's records as they are."""
    out = {}
    for key, meeting in meetings.items():
        meeting = dict(meeting)
        if meeting.get("minutes"):
            try:
                meeting["minutes"] = listings.its_minutes(meeting)
            except (KeyError, TypeError, ValueError):  # a meeting whose date can't be read: its minutes as they are
                pass
        out[key] = meeting
    store = {rid: {"id": rid, "platform": "", **r} for rid, r in (town_recordings or {}).items() if isinstance(r, dict)}
    for meeting_id, group in recordings.by_meeting(store, out, moved).items():
        parts = recordings.chosen(group)
        if parts and all((r.get("transcript") or {}).get("file") and r["transcript"].get("sha256") for r in parts):
            out[meeting_id]["held_transcripts"] = parts
    return out


def held_documents(meetings: dict, since: str) -> list[dict]:
    """Each meeting's latest agenda and minutes, as the site shows them (site_meetings()), from since on (upcoming
    meetings too), and the machine transcript of each recording its transcript is made from, newest meeting first:
    {"key", "kind", "field", "doc", "meeting"}, keyed <meeting>|<kind>|held, or <meeting>|transcript|<recording> for
    a transcript (a meeting's recording can come in parts). So each document a meeting's page, the open data export
    and decisions.csv name is the one listed."""
    found = []
    for meeting in meetings.values():
        if (meeting.get("date") or "") < since:
            continue
        for kind, field, _ in KINDS:
            # The latest, as the site gives it; one without a file of its own has no text to keep.
            docs = meeting.get(field) or []
            if docs and docs[-1].get("sha256") and docs[-1].get("file"):
                found.append({"key": f"{meeting['id']}|{kind}|held", "kind": kind, "field": field, "doc": docs[-1],
                              "meeting": meeting})
        for recording in meeting.get("held_transcripts") or []:
            found.append({"key": f"{meeting['id']}|transcript|{recording['id']}", "kind": "transcript",
                          "field": TRANSCRIPTS, "doc": {**recording["transcript"], "source_url": recording.get("url")},
                          "meeting": meeting})
    found.sort(key=lambda h: (h["meeting"]["date"], h["meeting"]["id"], h["kind"]), reverse=True)
    return found


WITHHELD_TABLE = "full_text"
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# A withheld document's text file, written over: served to no cache.
BLANK_CACHE = "no-store"


def withheld_shas(config: dict) -> set[str]:
    """The documents whose text is withheld by hand ([full_text] withheld: their sha256s, as get_document_text names
    them). A list that isn't one of sha256s is an error (ValueError), as a takedown that might not take shouldn't
    pass unseen."""
    table = config.get(WITHHELD_TABLE)
    if table is None:
        return set()
    listed = table.get("withheld", []) if isinstance(table, dict) else None
    if not isinstance(listed, list):
        raise ValueError(f"[{WITHHELD_TABLE}] withheld must be a list of sha256s.")
    shas = [str(x).strip().lower() for x in listed]
    bad = [x for x, sha in zip(listed, shas, strict=True) if not SHA256_HEX.fullmatch(sha)]
    if bad:
        raise ValueError(f"[{WITHHELD_TABLE}] withheld: {', '.join(repr(x) for x in bad)} isn't a sha256.")
    return set(shas)


def version_of(stamp: str) -> str:
    """A text file's version, from a run's time: its digits (202612120241)."""
    return re.sub(r"\D", "", stamp)[:12]


def withhold(archive: "ArchiveStore", manifests: dict, withheld: set[str], stamp: str) -> dict:
    """Apply [full_text] withheld to the manifests, in place: each listing of a withheld document keeps no text
    ("withheld": true), and each of its text files (any version) is written over, empty; a listing withheld no longer
    is given its text again: an archived file's, read again from the archive's PDF, under a new name (put_text()'s
    version), a held file's by the held pass ("restored"). An archived file whose PDF can't be read again after
    MAX_TRIES runs is let go, to be downloaded again from its link. Gives what it did: withheld, restored, the years
    changed, the withheld sha256s no listing has (unlisted), and errors."""
    out = {"withheld": 0, "restored": 0, "changed": set(), "unlisted": [], "errors": []}
    read, listed, given_up = {}, set(), set()
    for sha in sorted(withheld):
        for name in archive.text_files(sha):
            archive.blank_text(f"text/{name}")
    for year, manifest in manifests.items():
        for key, doc in list(manifest["documents"].items()):
            sha = doc.get("sha256")
            if sha in withheld:
                listed.add(sha)
                if doc.get("withheld"):
                    continue
                doc.update(text=None, withheld=True)
                for k in ("short_text", "restored", "restore_tries"):
                    doc.pop(k, None)
                out["withheld"] += 1
            elif doc.get("withheld"):
                if doc.get("pdf"):
                    if sha not in read:
                        try:
                            text, how, pages = text_of(archive.storage.get(FOLDER, doc["pdf"]))
                            read[sha] = (archive.put_text(sha, text, version_of(stamp)) if text else None, how, pages)
                        except Exception as e:
                            read[sha] = None
                            out["errors"].append(f"{FOLDER}/{doc['pdf']}: its text couldn't be read again ({e})")
                    if read[sha] is None:
                        doc["restore_tries"] = doc.get("restore_tries", 0) + 1
                        if doc["restore_tries"] >= MAX_TRIES:
                            given_up.add(sha)
                        out["changed"].add(year)
                        continue
                    path, how, pages = read[sha]
                    doc.update(text=path, text_from=how)
                    if pages:
                        doc["ocr_pages"] = pages
                    else:
                        doc.pop("ocr_pages", None)
                elif is_held_key(key):
                    doc.update(text=None, restored=stamp)
                # A link to a file the site holds has no text of its own: its held listing has it.
                doc.pop("withheld")
                doc.pop("restore_tries", None)
                out["restored"] += 1
            else:
                continue
            out["changed"].add(year)
    # Every listing of a file whose text can't be read again is let go together, to be downloaded again from its
    # link as any document the archive doesn't list: one left would be copied by the next (run()'s by_sha).
    for year, manifest in manifests.items():
        for key, doc in list(manifest["documents"].items()):
            if doc.get("sha256") in given_up and doc.get("withheld") and doc.get("pdf"):
                del manifest["documents"][key]
                out["changed"].add(year)
    out["unlisted"] = sorted(withheld - listed)
    return out


def utf8(text: str) -> bytes:
    """A text as UTF-8, a character UTF-8 can't hold (a lone surrogate, which a PDF's text or a summary's JSON can
    carry) as "?", so that one document's text can't stop a town's run."""
    return text.encode("utf-8", "replace")


def is_held_key(key: str) -> bool:
    """Whether a manifest key is a held document's or a transcript's (held_documents()), not a link's."""
    parts = key.split("|", 2)
    return key.endswith("|held") or (len(parts) == 3 and parts[1] == "transcript" and "://" not in parts[2])


def letters(text: str | None) -> int:
    return sum(c.isalnum() for c in text or "")


def record_text(record: dict | None) -> tuple[str | None, str | None]:
    """(text, how it was read) from a held document's summary record, where it has its own text: laid out from the
    PDF ("layout"), or the PDF's text layer where it has MIN_TEXT letters ("text layer"); else (None, None). A
    language model's reading of a scan isn't taken here: OCR is tried first (model_reading())."""
    if not record:
        return None, None
    if record.get("transcript") and record.get("transcript_source") == "pdf":
        return record["transcript"], "layout"
    if letters(record.get("plain_text")) >= MIN_TEXT:
        return record["plain_text"], "text layer"
    return None, None


def model_reading(record: dict | None) -> str | None:
    """A language model's reading of a scan, which its summary's record keeps, or None."""
    if record and record.get("transcript_source") == "ai" and record.get("transcript"):
        return record["transcript"]
    return None


def wanted(store: dict, since: str, today: str) -> list[dict]:
    """The documents to archive, newest meeting first: for each past meeting from since on, not cancelled, each kind
    it links and holds none of. Each is {"key", "kind", "url", "meeting"}, keyed by meeting, kind and address. A
    meeting with no agenda link has as its agenda the last of its unavailable_links, if any: an agenda its calendar
    linked that wasn't public before the meeting, kept off the site (fetch_meetings.unavailable)."""
    found = []
    for meeting in store.values():
        day = meeting.get("date") or ""
        if not since <= day < today or meeting.get("status") == "cancelled":
            continue
        for kind, field, link in KINDS:
            # A packet that's the meeting's agenda isn't kept again (packets.wanted_url()).
            url = packets.wanted_url(meeting) if kind == "packet" else meeting.get(link)
            if not url and kind == "agenda" and meeting.get("unavailable_links"):
                url = max(meeting["unavailable_links"].items(), key=lambda u: u[1])[0]
            if url and not meeting.get(field):
                found.append({"key": f"{meeting['id']}|{kind}|{url}", "kind": kind, "url": url, "meeting": meeting})
    found.sort(key=lambda w: (w["meeting"]["date"], w["meeting"]["id"], w["kind"]), reverse=True)
    return found


def without_covers(found: list[dict], by_url: dict) -> list[dict]:
    """The wanted links but a packet the archive already keeps as its meeting's agenda (an Agenda Center agenda that's
    only a list of its files, archived as its packet: agendacenter.agenda_packet()), listed under another key."""
    as_agendas = {d.get("source_url") for k, d in by_url.items() if d.get("kind") == "agenda" and d.get("source_url")}
    return [w for w in found if not (w["kind"] == "packet" and w["key"] not in by_url and w["url"] in as_agendas)]


def after_agendas(found: list[dict]) -> list[dict]:
    """The links to download tonight but an Agenda Center packet whose agenda is among them: the agenda may be kept as
    that packet (agendacenter.agenda_packet()), so the packet waits for a later run, which keeps it unless it's the
    agenda's (without_covers()). An agenda not tried tonight (given up, or not due) holds back no packet."""
    covers = {(w["meeting"]["id"], agendacenter.packet_url(w["url"])) for w in found
              if w["kind"] == "agenda" and agendacenter.is_agenda_file(w["url"])}
    return [w for w in found if not (w["kind"] == "packet" and (w["meeting"]["id"], w["url"]) in covers)]


def ocr_available() -> bool:
    return bool(shutil.which("tesseract") and shutil.which("pdftoppm"))


def page_count(pdf: pdftext.Pdf) -> int:
    """The PDF's pages; 0 where its page tree can't be read (noted in its failures, pdftext.failed())."""
    try:
        return len(pdf.reader().pages)
    except Exception as e:  # pdftext.Unreadable, or pypdf's error reading the page tree, of many types
        pdftext.failed(pdf, "page count", e)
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


def text_of(content: bytes, failures: dict | None = None) -> tuple[str | None, str | None, list[int] | None]:
    """(text, how it was read, [pages read, pages] where OCR read only some): how is "layout" (pdftext's), "text
    layer" or "ocr"; (None, None, None) for a scan without OCR. failures, where given, gets each reading of the PDF
    that failed, and the type of what it raised (pdftext.failed(), which warns of it), for its record (read_record())."""
    pdf = pdftext.read(content)
    try:
        laid_out, _ = pdftext.readable(pdf)
    except Exception as e:  # pdfplumber's or pypdf's error laying out a page, of many types
        pdftext.failed(pdf, "layout", e)
        laid_out = None
    try:
        return _text_of(pdf, laid_out)
    finally:
        if failures is not None:
            failures.update(pdf.failures)


def read_record(record: dict, failures: dict, stamp: str, counts: dict) -> None:
    """Keep on an archived document's record when its PDF was read ("read_at") and the readings of it that failed
    then ("read_failures", as a summary's record keeps them: pipeline/summarize.py's with_failures()), and count it in
    the run's summary ("read", "read_failures"), so a run whose share of documents that can't be read jumps shows."""
    record["read_at"] = stamp
    record.pop("read_failures", None)
    if failures:
        record["read_failures"] = dict(sorted(failures.items()))
    counts["read"] += 1
    counts["read_failures"] += bool(failures)


def _text_of(pdf: pdftext.Pdf, laid_out: str | None) -> tuple[str | None, str | None, list[int] | None]:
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
    """Whether a link that failed (its manifest's "failed" entry) is tried again now. One left as unsupported isn't;
    one left as unavailable is, UNAVAILABLE_RECHECK_DAYS after; one given up as a file of another kind before a .doc
    or an .eml was read is, once."""
    if not failed:
        return True
    if failed.get("reason") == UNAVAILABLE:
        try:
            return (now - datetime.fromisoformat(failed.get("at") or "")).days >= UNAVAILABLE_RECHECK_DAYS
        except ValueError:
            return True
    if failed.get("tries", 0) >= MAX_TRIES:
        return not failed.get("reason") and OLD_UNREADABLE in (failed.get("error") or "")
    try:
        last = datetime.fromisoformat(failed.get("at") or "")
    except ValueError:
        return True
    return (now - last).total_seconds() >= RETRY_HOURS * 3600


# A meeting's link that opens a viewer rather than the file (a Laserfiche portal's DocView.aspx, as a daily run links
# it): each gives the file's address for a link of its form, else None. The manifest keeps the meeting's link.
def google_file_of(url: str) -> str | None:
    """A Google Drive file's download, or a Google Doc's PDF export, from the address a meeting links it by (its
    viewer: drive.google.com/file/d/<id>/view, open?id=<id>, docs.google.com/document/d/<id>/...), as a Finalsite
    reader downloads them (pipeline/finalsite.py download_url); None for any other address."""
    found = finalsite.download_url(url)
    return found if found != url else None


FILE_LINKS = (laserfiche.file_url_of, google_file_of)
# Google's hosts, whose answer for a file can be a page instead: a sign-in (a file that isn't public), or, for a large
# Drive file, a form asking to confirm its download without a virus scan (fetch_file).
GOOGLE_HOSTS = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com", "accounts.google.com")
# The sign-in Google sends a reader to for a file that isn't public.
GOOGLE_SIGN_IN = "accounts.google.com"
FORM = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.S | re.I)
INPUT = re.compile(r"<input\b([^>]*)>", re.I)
ATTRIBUTE = re.compile(r'([\w-]+)\s*=\s*"([^"]*)"')


def attributes(tag: str) -> dict:
    return {name.lower(): html.unescape(value) for name, value in ATTRIBUTE.findall(tag)}


def drive_confirmation(page: str, where: str) -> str | None:
    """The download a large Drive file's page offers once its virus-scan warning is accepted (the form
    id="download-form", its hidden inputs as the query), as a reader's browser asks for it; None for a page without
    that form."""
    for form in FORM.finditer(page):
        tag = attributes(form.group(1))
        if tag.get("id") != "download-form" or not tag.get("action"):
            continue
        inputs = [attributes(i) for i in INPUT.findall(form.group(2))]
        query = urlencode([(i["name"], i.get("value", "")) for i in inputs
                           if i.get("type", "").lower() == "hidden" and i.get("name")])
        action = urljoin(where, tag["action"])
        return f"{action}{'&' if '?' in action else '?'}{query}" if query else action
    return None


def is_page(content: bytes) -> bool:
    return content[:256].lstrip()[:1] == b"<"


# A sign-in address's path: a whole part of it that names a login (login, logon, signin, sign-in, sso, saml, oauth;
# login.aspx too), as a site redirects a reader without access to a file.
SIGN_IN_PATH = re.compile(r"(?i)(?:^|/)(?:log-?in|log-?on|sign-?in|sso|saml2?|oauth2?|authenticate)"
                          r"(?:$|/|\.\w+$)")
PASSWORD_INPUT = re.compile(rb"<input\b[^>]*\btype\s*=\s*[\"']?password\b", re.I)


def not_public(url: str, where: str, content: bytes) -> bool:
    """Whether a link's answer (content, from where, after any redirects) is a sign-in page instead of its file: a
    page a redirect took it to, at an address whose path names a login (SIGN_IN_PATH) or asking for a password. A page
    at the link's own address isn't (a site's template can carry a login form on every page, a 404's too), and a
    file's own bytes (a PDF, a Word file) never are."""
    if where == url or not is_page(content):
        return False
    return bool(SIGN_IN_PATH.search(urlsplit(where).path or "")) or bool(PASSWORD_INPUT.search(content[:262144]))


def too_large(url: str, limit: int) -> TooLarge:
    """A file past its limit, said in the run's log as it's left."""
    error = TooLarge(f"{url}: longer than {limit // (1024 * 1024)} MB: not downloaded")
    print(f"::warning::{error}", flush=True)
    return error


def get_limited(client, url: str, limit: int | None):
    """The answer for url and its body: with limit, asked for with stream and read up to limit bytes (None past it),
    a body that breaks off asked for again (STREAM_RETRIES), since the client's own retries end once the answer has
    begun; without, read whole."""
    if limit is None:
        response = client.get(url)
        return response, response.content
    for attempt in range(STREAM_RETRIES + 1):
        response = client.get(url, stream=True)
        try:
            return response, read_limited(response, limit)
        except FetchError as e:
            if e.kind != "connection" or attempt == STREAM_RETRIES:
                raise
        time.sleep(STREAM_RETRY_SECONDS * (attempt + 1))


def fetch_file(client, url: str, limit: int | None = None) -> bytes:
    """A file's content from its address. Where Google answers with a page instead of the file: a large Drive file's
    confirmation form is followed once (the download a reader's browser offers after the same page); a sign-in (where
    Google sends a reader for a file that isn't public) is a failed try saying so; any other page is a failed try
    saying it was a page, not "not a PDF". With limit (the archive's MAX_FILE_BYTES), the answer is read a piece at a
    time: a file longer than limit bytes is TooLarge, read no further, or not at all where its Content-Length says
    so."""
    response, content = get_limited(client, url, limit)
    if content is None:
        raise too_large(url, limit)
    where = getattr(response, "url", None) or url
    if not_public(url, where, content):
        raise NotPublic(f"{url}: not public: it answered with a sign-in page ({urlsplit(where).hostname})")
    host = urlsplit(where).hostname or ""
    if host not in GOOGLE_HOSTS or not is_page(content):
        return content
    if host == GOOGLE_SIGN_IN:
        raise NotPublic(f"{url}: not public: Google asks to sign in")
    confirmed = drive_confirmation(content.decode("utf-8", "replace"), where)
    if confirmed:
        answer, body = get_limited(client, confirmed, limit)
        if urlsplit(getattr(answer, "url", None) or confirmed).hostname == GOOGLE_SIGN_IN:
            raise NotPublic(f"{url}: not public: Google asks to sign in")
        if body is None:
            raise too_large(url, limit)
        if not is_page(body):
            return body
        raise FetchError(f"{url}: Google's download of a large file, confirmed, still answered with a page")
    raise FetchError(f"{url}: Google answered with a page, not the file")


def fetch_packet(client, url: str) -> bytes:
    """A meeting's packet (pipeline/packets.py) from its address, as fetch_file() gives a file, up to MAX_PACKET_BYTES.
    A PDF of one page with next to no words and no image on it is an empty packet (an Agenda Center agenda with no files
    attached offers one), not kept: unsupported, as a file of a kind that isn't read is. A one-page scan, an image, is
    kept, to be read by OCR."""
    content = fetch_file(client, url, MAX_PACKET_BYTES)
    if content.startswith(b"%PDF"):
        pdf = pdftext.read(content)
        try:
            empty = (page_count(pdf) == 1 and letters(pdftext.plain_text(pdf)) < MIN_TEXT
                     and not any(m["image_share"] >= SCANNED for m in pdftext.page_marks(pdf)))
        except Exception:  # pypdf's errors reading a PDF are of many types: it's read as any other file is
            empty = False
        if empty:
            raise TooLarge(f"{url}: an empty packet (one page, no text): not archived")
    return content


def packet_wanted(item: dict, url: str, converted: str | None) -> bool:
    """Whether an agenda downloaded from url is one whose packet may be the agenda (agendacenter.agenda_packet())."""
    return item["kind"] == "agenda" and not converted and agendacenter.is_agenda_file(url)


def cover_unchecked(item: dict, doc: dict) -> bool:
    """Whether an archived Agenda Center agenda was saved before its packet was looked for, and is the archive's own
    copy (not the town's file, held)."""
    return (not doc.get("cover_checked") and bool(doc.get("pdf"))
            and packet_wanted(item, file_link(item["url"]), doc.get("converted_from")))


def linked_only(config: dict, url: str) -> bool:
    """Whether a link's file is one the town's reader doesn't download, so neither does the archive: a Laserfiche
    viewer's, where the town's [laserfiche_meetings] says download = false."""
    return (laserfiche.file_url_of(url) is not None
            and config.get("laserfiche_meetings", {}).get("download", True) is False)


def page_document(client, url: str) -> tuple[bytes, str]:
    """A document posted as a web page ([page_meetings] page_documents), as its reader saves it: a PDF of the page's
    text (pipeline/htmlfile.py)."""
    page = client.get(url).content.decode("utf-8", "replace")
    if not htmlfile.paragraphs(page):
        raise FetchError(f"{url}: a page with no text")
    return htmlfile.to_pdf(page), "html"


def made_from_page(item: dict, config: dict) -> bool:
    """Whether a link the listing pass gave is one whose document the town's reader made from a web page's text
    (archive_listing.listed_links()'s "page": an agenda typed into a meeting's notice, say): its address is a page,
    not a file, so it isn't downloaded, unless the archive reads that address as a page itself (page_document())."""
    return bool(item.get("page")) and not linkpage.is_page_document(item["url"], config.get("page_meetings", {}))


def without_pages(listed: list[dict], config: dict) -> tuple[list[dict], int]:
    """The listing's links less those made from a page's text (made_from_page()), and how many those are."""
    kept = [w for w in listed if not made_from_page(w, config)]
    return kept, len(listed) - len(kept)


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


def source_field(meeting: dict, kind: str, url: str | None, config: dict) -> dict:
    """A manifest record's source (pipeline/archive_holdings.py), from the meeting it's listed for: {"source": id},
    or {} for a transcript."""
    try:
        found = archive_holdings.source_id(meeting, kind, url, config, vendor_of)
    except Exception:  # a meeting's fields that can't be read: the record is counted by its meeting, as before
        return {}
    return {"source": found} if found else {}


def without_portal_copies(both: list[dict], store: dict, config: dict, by_url: dict,
                          failed_entry: Callable[[dict], dict | None]) -> tuple[list[dict], int]:
    """The wanted links but a state portal's copies of documents the town's own listings give, held or still to come
    (archive_listing.portal_copies(): archived, or neither linked only nor given up), and how many were left out."""
    copies = archive_listing.portal_copies(both, store, lambda w: w["key"] in by_url or (
        not linked_only(config, w["url"]) and (failed_entry(w) or {}).get("tries", 0) < MAX_TRIES),
        archived=lambda w: w["key"] in by_url, town=config.get("town", {}).get("name") or "")
    return [w for w in both if w["key"] not in copies], len(copies)


# A backfilling run's share of its time left, when its downloads would start, that its held documents' texts keep:
# its downloads stop that much before the deadline (backfill()), so the site's own documents are still read.
HELD_SHARE = 0.25


def backfill(settings: dict, due: int, max_documents: int, deadline: float | None,
             backfilling: bool = True, now=None) -> tuple[int, bool, float | None]:
    """The downloads a town's run may make, whether it's backfilling (with backfilling False, never), and when its
    downloads stop: the deadline, or for a backfilling run HELD_SHARE of the time left before it, for its held
    documents' texts (now: the clock, when the downloads start). A town is backfilling while
    more documents are due than a run's max_documents: a first pass back to since, or a listing that read further back.
    Then its run takes up to backfill_per_run ([document_archive], when set), else as many as its hours (the
    deadline) fit, so a large town's backfill takes the nights its hours need rather than its documents over
    max_per_run. A run with no deadline (by hand, without --hours) keeps max_documents. Once fewer are due, the
    town is caught up and its runs keep max_documents."""
    if not backfilling or deadline is None or due <= max_documents:
        return max_documents, False, deadline
    ceiling = backfill_per_run(settings)
    now = clock() if now is None else now
    until = deadline if math.isinf(deadline) else deadline - max(deadline - now, 0.0) * HELD_SHARE
    return (max(ceiling, max_documents) if ceiling else due), True, until


# A vendor's turn is held for a slice of its links at a time: at most TURN_LINKS of them or TURN_SECONDS, then let go,
# and the vendor goes to the back of the line (in_turns()). The run asks for a vendor's turn again no sooner than
# TURN_PAUSE after letting it go, longer than the gate's wait between its asks, so a run waiting for that turn (a
# town's daily step) gets it first. A vendor with no turn free is asked BUSY_TRIES times in a row before its links wait.
TURN_LINKS = 20
TURN_SECONDS = 60
TURN_PAUSE = 25
BUSY_TRIES = 3


def in_turns(gate: VendorGate | None, todo: list[dict], counts: dict, skip: tuple[str, ...] = (),
             until: float | None = None, sleep=time.sleep, gone=lambda item: False):
    """The run's links in the order they're downloaded, each read holding its vendor's turn at the gate (gate, the
    vendor gate, PUBLICK_VENDOR_GATE), a slice at a time: the vendors in the order of their newest link, each one's
    links newest first, a slice of a vendor's links (TURN_LINKS, TURN_SECONDS) for each turn, then the next vendor's,
    round and round. So a town's archive never holds a vendor's turn for long, whatever its backlog, and one vendor's
    backlog doesn't keep another's newest links waiting. A vendor with no turn free (or whose gate failed) goes to the
    back of the line, and after BUSY_TRIES such asks in a row its links are counted refused ("refused", and
    "vendor_busy" for those never given), and wait for the next run. No turn is asked for after until (the run's
    downloads' end): what's left is counted waiting. A vendor in skip (--skip-vendors) takes no turn: its links are
    passed over as they come, and so does a vendor the gate doesn't limit (VendorGate.limits(), --gate-vendors): it
    takes no turn, and is read in its place in the line, a slice at a time, without a pause. A link gone (one whose
    host refused the run or couldn't be reached, which the run passes over without a request) is given without a
    turn. Without a gate, the links as they are."""
    if gate is None:
        yield from todo
        return
    groups: dict[str, list[dict]] = {}
    for item in todo:
        groups.setdefault(vendor_of(item["meeting"], item["url"]), []).append(item)
    # When each vendor's turn was last let go (or found busy): it's asked again TURN_PAUSE after that at the soonest.
    line, busy, let_go = list(groups), dict.fromkeys(groups, 0), {}
    while line:
        if until is not None and clock() > until:
            counts["waiting"] = sum(len(groups[v]) for v in line)
            return
        vendor = line.pop(0)
        links = groups[vendor]
        if vendor in skip or not gate.limits(vendor):
            given = 0
            while links and given < TURN_LINKS:
                given += 1
                yield links.pop(0)
            if links:
                line.append(vendor)
            continue
        while links and gone(links[0]):
            yield links.pop(0)
        if not links:
            continue
        if vendor in let_go and (pause := TURN_PAUSE - (clock() - let_go[vendor])) > 0:
            sleep(pause)
        try:
            gate.enter(vendor)
        except FetchError as e:
            gate.release(vendor)  # forget it was busy: it's asked again
            let_go[vendor] = clock()
            busy[vendor] += 1
            if busy[vendor] < BUSY_TRIES:
                line.append(vendor)
            else:
                # Its links gone are passed over as ever (no request); the others wait.
                yield from (item for item in links if gone(item))
                left = sum(not gone(item) for item in links)
                counts["refused"] += left
                counts["vendor_busy"] = counts.get("vendor_busy", 0) + left
                print(f"::notice::{vendor}: {e}; its {left} links wait for the next run.", flush=True)
            continue
        busy[vendor], started, given = 0, clock(), 0
        try:
            while links and given < TURN_LINKS and clock() - started <= TURN_SECONDS:
                given += not gone(links[0])
                yield links.pop(0)
        finally:
            gate.release(vendor)
            let_go[vendor] = clock()
        if links:
            line.append(vendor)


def archive_gate(limited: tuple[str, ...] | None = None) -> VendorGate | None:
    """The archive's vendor gate, from PUBLICK_VENDOR_GATE (a command, as the daily steps' gate is): None without it,
    or in a dry run. The archive holds a vendor's turn only while it reads the vendor (in_turns(), and around a
    listing step, archive_listing.list_documents()), not as a step holds one, for its whole process. limited
    (--gate-vendors) names the vendors the gate limits, the only ones it takes turns at; None for every vendor."""
    command = os.environ.get(VENDOR_GATE_ENV, "").strip()
    if not command or dry_run():
        return None
    gate = VendorGate(shlex.split(command))
    gate.only = None if limited is None else frozenset(limited)
    return gate


def backfill_per_run(settings: dict) -> int:
    """[document_archive] backfill_per_run: a whole number of documents, 0 (the default) for as many as the run's
    hours fit. Anything else is a ValueError, raised before the night's work starts."""
    ceiling = settings.get("backfill_per_run", 0)
    if not isinstance(ceiling, int) or isinstance(ceiling, bool) or ceiling < 0:
        raise ValueError(f"[{TABLE}] backfill_per_run is a whole number of documents (0 for the run's hours), "
                         f"not {ceiling!r}.")
    return ceiling


def relist_days(settings: dict, store: dict) -> int | None:
    """The days after which the listing pass reads a town's listings again once each step has ended ok
    (archive_listing.step_due): [document_archive] relist_days, a whole number of days from 1; without it,
    archive_listing.ARCHIVE_ONLY_RELIST_DAYS for a town whose data holds no meetings (an archive-only town, whose new
    documents only the listing pass finds), and None (never) for one whose daily run brings them. Anything else is a
    ValueError, raised before the night's work starts."""
    days = settings.get("relist_days")
    if days is None:
        return None if store else archive_listing.ARCHIVE_ONLY_RELIST_DAYS
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise ValueError(f"[{TABLE}] relist_days is a whole number of days from 1, not {days!r}.")
    return days


def stopped(signum, frame) -> None:
    """SIGTERM (a worker stopping the run: a Spot instance taken back, its hours run over) as SystemExit, so what's
    archived since the last save is saved (run()) and the listing pass keeps what it read (archive_listing.
    list_documents()) on the way out; Python's own SIGTERM ends the process without either. A second one ends it
    at once."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    raise SystemExit(128 + signum)


def run(config: dict, client, store: dict, archive: ArchiveStore, now: datetime, max_documents: int,
        deadline: float | None = None, skip_vendors: tuple[str, ...] = (), listing: dict | None = None,
        records=None, max_texts: int | None = None, recordings: dict | None = None, site: dict | None = None,
        withheld: set[str] | None = None, taken_down: dict | None = None, backfilling: bool = False,
        gate: VendorGate | None = None) -> dict:
    """Archive what the town's data links and, with the listing pass's findings (listing), what its listings gave
    from since on beyond that, newest first, within the run's limits; then list the held documents with their text
    (records: a held document's summary record by sha256, or None; max_texts: held documents read from their files;
    recordings: the town's recordings, whose transcripts are listed too; site: the held documents' meetings as the
    site shows them, site_meetings(); without it, the store's records as they are; backfilling: whether a town
    with more due than max_documents takes its backfill allowance, backfill());
    give the run's summary."""
    settings = config[TABLE]
    since, today = str(settings["since"]), now.date().isoformat()
    stamp, town = now.isoformat(timespec="seconds"), config["slug"]
    withheld = withheld_shas(config) if withheld is None else withheld
    if taken_down is not None:
        # take_down() has read the manifests and applied the list this night: its manifests are as saved.
        manifests, took_down = taken_down["manifests"], {**taken_down, "withheld": 0, "restored": 0, "errors": [],
                                                         "changed": set()}
    else:
        manifests = {year: archive.read_manifest(year) for year in archive.manifest_years()}
        # Before anything is read from the manifests: a withheld text is never reused.
        took_down = withhold(archive, manifests, withheld, stamp)
    by_url, by_sha, text_by_sha = {}, {}, {}
    for manifest in manifests.values():
        for key, doc in manifest["documents"].items():
            by_url[key] = doc
            if doc.get("pdf"):
                by_sha.setdefault(doc["sha256"], doc)
            if doc.get("text") and not doc.get("short_text"):
                text_by_sha.setdefault(doc["sha256"], doc)
    held, holders = held_files(store), held_by(store)

    def failed_entry(item: dict) -> dict | None:
        return manifests.get(item["meeting"]["date"][:4], {}).get("failed", {}).get(item["key"])

    own = without_covers(wanted(store, since, today), by_url)
    keys = {w["key"] for w in own}
    # A document made from a page's text isn't a file at its address: not asked for, and counted apart (pages).
    listed, pages = without_pages([w for w in archive_listing.still_wanted((listing or {}).get("links") or [], store,
                                                                           since, today) if w["key"] not in keys], config)
    both, portal_copies = without_portal_copies(
        sorted(own + listed, key=lambda w: (w["meeting"]["date"], w["meeting"]["id"], w["kind"]), reverse=True),
        store, config, by_url, failed_entry)
    max_texts = settings.get("max_texts_per_run", MAX_TEXTS_PER_RUN) if max_texts is None else max_texts
    covers = check_covers(archive, both, by_url, failed_entry, max_texts, deadline)
    found = [w for w in both if w["key"] not in by_url]
    remaining = [w for w in found if not linked_only(config, w["url"])]
    # A link that failed and isn't due again (retry_due) waits for a later run, as does an Agenda Center packet whose
    # agenda is tried tonight (after_agendas()).
    todo = after_agendas([w for w in remaining if retry_due(failed_entry(w), now)])
    due_keys = {w["key"] for w in todo}
    # Due: what a download could be asked for tonight, not a skipped vendor's links.
    max_documents, backfilling, downloads_until = backfill(
        settings, sum(not (skip_vendors and vendor_of(w["meeting"], w["url"]) in skip_vendors) for w in todo),
        max_documents, deadline, backfilling)
    # Given up: failed MAX_TRIES times. Links left unsupported or unavailable are counted apart, at the end.
    stopped = [w for w in remaining if w["key"] not in due_keys and (failed_entry(w) or {}).get("tries", 0) >= MAX_TRIES]
    given_up = sum(1 for w in stopped if not failed_entry(w).get("reason"))
    counts = {"archived": 0, "already_archived": 0, "held": 0, "failed": 0, "refused": 0, "unreachable": 0, "skipped": 0,
              "waiting": 0, "retry_later": len(remaining) - len(stopped) - len(todo), "given_up": given_up, "ocr": 0,
              "no_text": 0, "linked_only": len(found) - len(remaining),
              "held_text": 0, "held_read": 0, "held_ocr": 0, "held_model": 0, "held_no_text": 0, "held_failed": 0,
              "held_waiting": 0, "held_retry_later": 0, "held_given_up": 0, "held_host_down": 0,
              "read": 0, "read_failures": 0, "packets": 0, "covers_checked": covers["checked"],
              "covers_found": covers["found"], "portal_copies": portal_copies, "from_pages": pages}
    errors, changed, written = list(took_down["errors"]), set(took_down["changed"]) | covers["changed"], set()
    errors += covers["errors"]
    counts.update(withheld=took_down["withheld"], restored=took_down["restored"])
    # Hosts not asked again this run: those that refused the reader, and those that couldn't be reached.
    refused_hosts, unreachable_hosts = set(), set()
    held_reasons: dict[str, int] = {}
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
        # The same address gives the same file of a kind that isn't read, or the same sign-in: it isn't tried again,
        # and it isn't a failure.
        reason = (UNSUPPORTED if isinstance(e, (wordfile.Unreadable, TooLarge)) else UNAVAILABLE
                  if isinstance(e, NotPublic) else None)
        tries = MAX_TRIES if reason else failed["tries"] + 1
        error = str(e) if isinstance(e, FetchError) else f"{type(e).__name__}: {e}"
        failed.update(tries=tries, error=error[:300], at=stamp, meeting=item["meeting"]["id"], kind=item["kind"])
        failed.pop("reason", None)
        if reason:
            failed["reason"] = reason
        else:
            counts["failed"] += 1
            errors.append(f"{item['url']}: {error}")
        changed.add(item["meeting"]["date"][:4])
        unsaved += 1

    def free_text(sha: str, summary_record: dict | None) -> tuple[str | None, str | None, list[int] | None]:
        """A held file's text where it costs no read: the archive's for the same file, or its summary record's."""
        known = text_by_sha.get(sha)
        if known:
            return known["text"], known.get("text_from"), known.get("ocr_pages")
        text, how = record_text(summary_record)
        return text, how, None

    def done(held: dict) -> bool:
        """Whether a held document is listed under its key, for the same file, with its text, or with none where
        nothing that costs no read has any (a scan OCR couldn't read, before its summary's reading exists)."""
        doc = manifests.get(held["meeting"]["date"][:4], {}).get("documents", {}).get(held["key"])
        if not doc or doc.get("sha256") != held["doc"]["sha256"] or "text_from" not in doc:
            return False
        if doc["sha256"] in withheld:
            return bool(doc.get("withheld"))
        if doc.get("withheld") or doc.get("restored"):
            return False
        record = records(doc["sha256"]) if records else None
        if doc.get("text"):
            # A text layer too short to be the document's (a scan's stamp) gives way to a reading made since.
            return not (doc.get("short_text") and model_reading(record))
        return free_text(doc["sha256"], record)[0] is None and model_reading(record) is None

    def failed_held(held: dict) -> dict | None:
        """A held file's failed reads, for the file it is now: a new version starts with none."""
        failed = manifests.get(held["meeting"]["date"][:4], {}).get("failed", {}).get(held["key"])
        return failed if failed and failed.get("sha256") == held["doc"]["sha256"] else None

    def held_texts() -> None:
        """List each held document with its text: the archive's for the same file, its record's, or read now. A
        text that costs no read is listed whatever the cap or the deadline; a read waits for them."""
        nonlocal unsaved
        current = held_documents(site if site is not None else site_meetings(store, recordings), since)
        # An entry for a meeting no longer held, or whose date moved to another year, is let go.
        keep = {(h["meeting"]["date"][:4], h["key"]) for h in current}
        for year, manifest in manifests.items():
            for entries in (manifest["documents"], manifest["failed"]):
                for key in [k for k in entries if is_held_key(k) and (year, k) not in keep]:
                    del entries[key]
                    changed.add(year)
        todo_held = [h for h in current if not done(h)]
        # The archive's copies read for check_covers() are reads of this run's cap too.
        reads, in_a_row, host_down = covers["checked"], 0, False
        for i, held in enumerate(todo_held):
            if unsaved >= HELD_SAVE_EVERY or (unsaved and clock() - saved_at > SAVE_SECONDS):
                save()
            meeting, doc, year = held["meeting"], held["doc"], held["meeting"]["date"][:4]
            sha = doc["sha256"]
            manifest = manifests.setdefault(year, new_manifest(town, year))
            record = {"kind": held["kind"], "meeting": meeting["id"], "date": meeting["date"],
                      "board": meeting.get("body"), "title": meeting.get("title"),
                      "source_url": doc.get("source_url") or meeting.get(f"{held['kind']}_url"), "sha256": sha,
                      "held": f"{held['field']}/{doc['file']}", "archived_at": stamp,
                      **source_field(meeting, held["kind"], doc.get("source_url") or meeting.get(f"{held['kind']}_url"),
                                     config)}
            if sha in withheld:
                # Withheld by hand: listed, with no text, and none read.
                record.update(text=None, text_from=None, withheld=True)
                manifest["documents"][held["key"]] = record
                manifest["failed"].pop(held["key"], None)
                counts["withheld"] += 1
                changed.add(year)
                unsaved += 1
                continue
            previous = manifest["documents"].get(held["key"]) or {}
            # A text given again after it was withheld goes under a name of its own (put_text()).
            version = version_of(stamp) if previous.get("restored") and previous.get("sha256") == sha else None
            summary_record = records(sha) if records else None
            text, how, pages = free_text(sha, summary_record)
            if text is None:
                failed = failed_held(held)
                if failed and failed.get("tries", 0) >= MAX_TRIES:
                    counts["held_given_up"] += 1
                    continue
                if not retry_due(failed, now):
                    counts["held_retry_later"] += 1
                    continue
                if host_down or in_a_row >= HELD_FAILURES_IN_A_ROW:
                    counts["held_host_down"] += 1
                    continue
                if reads >= max_texts or (deadline is not None and clock() > deadline):
                    counts["held_waiting"] += 1
                    continue
                reads += 1
                try:
                    content = archive.read_held(held["field"], doc["file"])
                    if held["kind"] == "transcript":
                        # A recording's machine transcript is its own text, read as it is. Its name isn't its content's,
                        # so what's read must be the transcript listed: one made again since is read again later.
                        if sha256(content) != sha:
                            raise FetchError(f"{held['field']}/{doc['file']}: not the transcript listed (made again?)")
                        text, how, pages = content.decode("utf-8", "replace").strip() or None, "machine transcript", None
                    else:
                        failures: dict = {}
                        text, how, pages = text_of(content, failures)
                    in_a_row = 0
                except HostDown as e:
                    # The documents host can't be reached: no try is charged, and nothing more is read this run.
                    host_down = True
                    counts["held_host_down"] += 1
                    errors.append(str(e))
                    continue
                except Exception as e:  # a file missing, or one that can't be read: a try, as a link's
                    in_a_row += 1
                    entry = manifest["failed"].get(held["key"]) or {}
                    tries = (entry.get("tries", 0) if entry.get("sha256") == sha else 0) + 1
                    error = str(e) if isinstance(e, FetchError) else f"{type(e).__name__}: {e}"
                    manifest["failed"][held["key"]] = {"tries": tries, "error": error[:300], "at": stamp,
                                                       "meeting": meeting["id"], "kind": held["kind"], "sha256": sha}
                    counts["held_failed"] += 1
                    errors.append(f"{held['field']}/{doc['file']}: {error}")
                    changed.add(year)
                    unsaved += 1
                    continue
                reading = model_reading(summary_record)
                if how != "ocr" and letters(text) < MIN_TEXT and reading:
                    # OCR read nothing: the language model's reading the summary already has.
                    text, how, pages = reading, "language model", None
                counts["held_read"] += 1
                counts["held_ocr"] += how == "ocr"
                counts["held_model"] += how == "language model"
                if text and how in ("layout", "text layer") and letters(text) < MIN_TEXT:
                    record["short_text"] = True
                try:
                    record["text"] = archive.put_text(sha, text, version) if text else None
                except FetchError as e:
                    errors.append(str(e))
                    counts["held_waiting"] += len(todo_held) - i
                    return
                if held["kind"] != "transcript":
                    read_record(record, failures, stamp, counts)
            else:
                # The archive's text for the same file is already saved; a record's is saved now.
                known = text_by_sha.get(sha)
                try:
                    record["text"] = known["text"] if known else archive.put_text(sha, text, version)
                except FetchError as e:
                    errors.append(str(e))
                    counts["held_waiting"] += len(todo_held) - i
                    return
            record["text_from"] = how
            if pages:
                record["ocr_pages"] = pages
            if record["text"] and not record.get("short_text"):
                text_by_sha.setdefault(sha, record)
            counts["held_no_text"] += not record["text"]
            counts["held_text"] += bool(record["text"])
            manifest["documents"][held["key"]] = record
            manifest["failed"].pop(held["key"], None)
            changed.add(year)
            unsaved += 1

    try:
        for i, item in enumerate(in_turns(gate, todo, counts, skip_vendors, downloads_until, gone=lambda item: (
                (urlsplit(item["url"]).hostname or "").lower() in refused_hosts | unreachable_hosts))):
            if downloads >= max_documents or (downloads_until is not None and clock() > downloads_until):
                counts["waiting"] = len(todo) - i - counts.get("vendor_busy", 0)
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
                      "archived_at": stamp, **source_field(meeting, item["kind"], item["url"], config)}
            downloads += 1
            try:
                if linkpage.is_page_document(item["url"], config.get("page_meetings", {})):
                    content, converted = page_document(client, item["url"])
                else:
                    url = file_link(item["url"])
                    content, converted = oldfiles.as_pdf(
                        fetch_packet(client, url) if item["kind"] == "packet" else fetch_file(client, url,
                                                                                               MAX_FILE_BYTES), url)
                    if packet_wanted(item, url, converted):
                        # Its last try keeps the agenda as it is, where the packet can't be had.
                        last = (failed_entry(item) or {}).get("tries", 0) >= MAX_TRIES - 1
                        try:
                            packet = agendacenter.agenda_packet(client, content, url, last_chance=last)
                        except FetchError as e:
                            if isinstance(e, BrowserCheck) or e.kind not in ("timeout", "connection"):
                                raise
                            # The host gave the agenda: a packet slow to be made costs its link a try, and the host's
                            # other links are still asked this run.
                            raise FetchError(str(e), e.status) from e
                        if packet:
                            downloads += 1
                            content, record["source_url"] = packet[1], packet[2]
                            counts["packets"] += 1
                        record["cover_checked"] = True
            except FetchError as e:
                if isinstance(e, (BrowserCheck, Refused, RateLimited)) or getattr(e, "kind", None) in (VENDOR_BUSY_KIND, GATE_ERROR_KIND):
                    # The host refused the reader, or asked it to stay away (a Retry-After past the client's cap):
                    # not asked again this run, and the link isn't charged a try. (A bare 429 past the client's
                    # retries is the link's: it costs a try, as any other error does.)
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
                record["held_reason"] = held_reason(holders.get(sha, []), meeting["id"], item["kind"])
                counts["held"] += 1
                held_reasons[record["held_reason"]] = held_reasons.get(record["held_reason"], 0) + 1
            elif sha in by_sha:
                # Its withheld flag too, so a listing of a file whose text is given again gets it with the rest.
                record.update({k: by_sha[sha][k] for k in ("pdf", "text", "text_from", "ocr_pages", "withheld",
                                                                     "read_at", "read_failures")
                               if k in by_sha[sha]})
                counts["already_archived"] += 1
            else:
                # A withheld document's text isn't read.
                text, how, pages = None, None, None
                if sha not in withheld:
                    failures = {}
                    text, how, pages = text_of(content, failures)
                try:
                    record["pdf"] = archive.put_pdf(sha, content)
                    record["text"] = archive.put_text(sha, text) if text else None
                except FetchError as e:
                    # The bucket refused a write: nothing more is saved this run, and what's archived so far is
                    # recorded.
                    errors.append(str(e))
                    counts["waiting"] = len(todo) - i - counts.get("vendor_busy", 0)
                    break
                record["text_from"] = how
                if pages:
                    record["ocr_pages"] = pages
                if sha not in withheld:
                    read_record(record, failures, stamp, counts)
                counts["ocr"] += how == "ocr"
                counts["no_text"] += text is None and sha not in withheld
                by_sha[sha] = record
                if record["text"]:
                    text_by_sha[sha] = record
                counts["archived"] += 1
            if sha in withheld:
                record.update(text=None, withheld=True)
                counts["withheld"] += 1
            manifest["documents"][item["key"]] = record
            manifest["failed"].pop(item["key"], None)
            by_url[item["key"]] = record
            changed.add(year)
            unsaved += 1
        held_texts()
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
    # Links still wanted: not given up, or due again (an earlier run's unreadable file, an unavailable one rechecked).
    left = [w for w in remaining if w["key"] not in by_url and ((failed_entry(w) or {}).get("tries", 0) < MAX_TRIES
                                                                 or retry_due(failed_entry(w), now))]
    # Links not archived and not tried again that aren't failures: a file of a kind that isn't read, or one that
    # isn't public.
    reasons = [(failed_entry(w) or {}).get("reason") for w in remaining if w["key"] not in by_url]
    due = [failed_entry(w) for w in left if failed_entry(w) and not retry_due(failed_entry(w), now)]
    # Held files that failed and are tried again later.
    due += [f for m in manifests.values() for k, f in m.get("failed", {}).items()
            if is_held_key(k) and f.get("tries", 0) < MAX_TRIES and not retry_due(f, now)]
    later = min((datetime.fromisoformat(f["at"]) + timedelta(hours=RETRY_HOURS) for f in due if f.get("at")),
                default=None)
    return {"updated_at": stamp, "since": since, "wanted": len(todo), **counts,
            # Whether the town was backfilling (backfill()), and the downloads this run allowed.
            "backfill": backfilling, "max_documents": max_documents,
            "unsupported": reasons.count(UNSUPPORTED), "unavailable": reasons.count(UNAVAILABLE),
            "held_reasons": dict(sorted(held_reasons.items())),
            # Meetings' packets listed this run (pipeline/packets.py).
            "packets_archived": sum(1 for m in manifests.values() for d in m["documents"].values()
                                    if d.get("kind") == "packet" and d.get("archived_at") == stamp),
            # The documents the archive lists in all, this run's and earlier runs'.
            "kept": sum(len(m["documents"]) for m in manifests.values()),
            # A run now would have documents to download: what this run's cap, deadline or bucket left.
            "more_now": bool(counts["waiting"] or counts["held_waiting"]),
            # Withheld sha256s no listing has: a mistyped one, or a document the archive no longer lists.
            "withheld_unlisted": took_down["unlisted"],
            # Nothing left but links and held files given up.
            "done": not left and not any(counts[k] for k in ("held_waiting", "held_retry_later", "held_failed",
                                                             "held_host_down")),
            "next_retry_at": later.isoformat(timespec="seconds") if later else None,
            "manifests_written": sorted(written), "ocr_available": ocr_available(),
            # The first meeting the town's data has, and how far back its listings were read for the archive (the
            # listing pass's since, None before one) and the links that gave beyond the data, still wanted.
            "data_from": min((m.get("date") for m in store.values() if m.get("date")), default=None),
            "listed_from": (listing or {}).get("listed_from"),
            "listed": sum(1 for w in listed if w["key"] not in by_url),
            "listing_complete": (listing or {}).get("complete") if listing else None,
            # A listing step with more to read on its next pass, having got somewhere on this one (archive_listing: a
            # reader capped to its turn, or one stopped for time that was still listing); and one put off for a
            # vendor's turn.
            "listing_more": any((step or {}).get("more") for step in ((listing or {}).get("steps") or {}).values()),
            "listing_turn_wait": any((step or {}).get("turn_wait")
                                     for step in ((listing or {}).get("steps") or {}).values()),
            "errors": errors}


def check_covers(archive: ArchiveStore, items: list[dict], by_url: dict, failed_entry, limit: int,
                 deadline: float | None) -> dict:
    """Look at the Agenda Center agendas archived before their packets were looked for (cover_unchecked()), from the
    archive's own copy, up to limit a run: one that's only a list of its files or blank (agendacenter.cover(), blank())
    is marked packet_due and taken out of by_url, so the run (or a later one, without reading it again) downloads it
    again and keeps its packet; so is one whose copy can't be read; any other is marked cover_checked. One whose
    downloads were given up is left as it is. {"checked", "found", "changed": the years marked, "errors"}."""
    out = {"checked": 0, "found": 0, "changed": set(), "errors": []}
    for item in items:
        doc = by_url.get(item["key"])
        if not doc or not cover_unchecked(item, doc) or (failed_entry(item) or {}).get("tries", 0) >= MAX_TRIES:
            continue
        if doc.get("packet_due"):
            # Found earlier, and not downloaded again yet (the run's cap, a host that refused the reader): downloaded
            # again without being read again.
            del by_url[item["key"]]
            continue
        if out["checked"] >= limit or (deadline is not None and clock() > deadline):
            continue
        out["checked"] += 1
        try:
            pdf = pdftext.Pdf(archive.read_pdf(doc["pdf"]), name=item["url"])
            due = agendacenter.cover(pdftext.plain_text(pdf)) or agendacenter.blank(pdf)
        except Exception as e:  # the archive's copy can't be read (FetchError, a local file missing): downloaded again
            out["errors"].append(f"{doc['pdf']}: {type(e).__name__}: {e}")
            due = True
        if due:
            out["found"] += 1
            doc["packet_due"] = True
            del by_url[item["key"]]
        else:
            doc["cover_checked"] = True
        out["changed"].add(item["meeting"]["date"][:4])
    return out


def take_down(archive: ArchiveStore, config: dict, withheld: set[str], now: datetime) -> dict:
    """withhold() on the archive's manifests as they are, saving those it changed, and the search file brought up to
    date while any text is withheld or one was given again (each night the list isn't empty, so a rebuild that failed
    is tried again, and fails the job, until it's done); a search file that can't be rebuilt then is an error. A
    text the rebuild couldn't read, some other document's, is only a warning, as at the end of the run."""
    manifests = {year: archive.read_manifest(year) for year in archive.manifest_years()}
    done = withhold(archive, manifests, withheld, now.isoformat(timespec="seconds"))
    for year in sorted(done["changed"]):
        archive.write_manifest(year, manifests[year])
    out = {**{k: done[k] for k in ("withheld", "restored", "unlisted", "errors")}, "manifests": manifests}
    if withheld or done["restored"]:
        try:
            for error in fulltext_index.update(archive, config["slug"], now)["errors"]:
                print(f"::warning::{config['slug']}: search file: {error}", flush=True)
        except Exception as e:
            print(f"::error::{config['slug']}: the search file couldn't be rebuilt after a text was withheld or "
                  f"given again ({type(e).__name__}: {e}); it still holds the texts it had.", flush=True)
            out["errors"].append(f"search file: {type(e).__name__}: {e}")
    for error in out["errors"]:
        print(f"::warning::{error}", flush=True)
    for sha in out["unlisted"]:
        print(f"::warning::{config['slug']}: [{WITHHELD_TABLE}] withheld {sha} names no document the archive lists.",
              flush=True)
    return out


def held_meetings(data_dir: Path, config: dict) -> tuple[dict, dict, dict]:
    """The town's meetings put together as the site's are (listings.read()), its recordings, and the records' ids
    to their meetings', for site_meetings()."""
    meetings, moved = listings.read(data_dir, town=(config.get("town") or {}).get("name", ""))
    return meetings, town_recordings(data_dir), moved


def town_recordings(data_dir: Path) -> dict:
    """The town's recordings (data/meetings/recordings.json, pipeline/recordings.py), or none."""
    try:
        found = recordings.load(data_dir)
    except (OSError, ValueError, data_format.FormatError):
        return {}
    return found if isinstance(found, dict) else {}


def summary_record(data_dir: Path, sha: str) -> dict | None:
    """A document's summary record (summaries/<sha256>.json in the town's data), or None."""
    path = data_dir / "summaries" / f"{sha}.json"
    try:
        return data_format.load("summary", path)
    except (OSError, ValueError, data_format.FormatError):
        return None


def read_manifests(archive: ArchiveStore) -> dict:
    """Every year's manifest, {year: manifest}."""
    return {year: archive.read_manifest(year) for year in archive.manifest_years()}


def write_holdings(archive: ArchiveStore, config: dict, store: dict, now: datetime,
                   only: set[str] | None = None, manifests: dict | None = None) -> dict:
    """What the archive holds, a source at a time (pipeline/archive_holdings.py), from the manifests as the run left
    them (read here unless given), saved at archive/holdings.json: {sources, documents}, or {error} where it couldn't
    be built or saved. It's a count of the manifests, so its failure is a warning, as the search file's is. only,
    given: the sources it counts (an archive-only town's that checked out, pipeline/archive_opening.py)."""
    try:
        manifests = read_manifests(archive) if manifests is None else manifests
        holdings = archive_holdings.summarize(manifests, store, config, vendor_of, is_held_key, now.date().isoformat(),
                                              only=only)
        archive.write_holdings(holdings)
    except Exception as e:
        return {"error": f"The holdings file could not be built or saved: {type(e).__name__}: {e}"}
    return {"sources": len(holdings["sources"]), "documents": sum(s["total"] for s in holdings["sources"].values())}


def write_changes(archive: ArchiveStore, config: dict, store: dict, now: datetime,
                  only: set[str] | None = None, manifests: dict | None = None) -> dict:
    """The archive's recent changes (pipeline/archive_changes.py), from the manifests as the run left them (read here
    unless given), saved at archive/changes.json: {changes, complete_after}, or {error} where it couldn't be built or
    saved. It's read from the manifests, so its failure is a warning, as the holdings file's is. only, as
    write_holdings() takes it."""
    try:
        manifests = read_manifests(archive) if manifests is None else manifests
        changes = archive_changes.changes(manifests, store, config, vendor_of, is_held_key, now, only=only)
        archive.write_changes(changes)
    except Exception as e:
        return {"error": f"The changes file could not be built or saved: {type(e).__name__}: {e}"}
    return {"changes": len(changes["changes"]), "complete_after": changes["complete_after"]}


def open_sources(archive: ArchiveStore, config: dict, store: dict, now: datetime, town: dict, verify: Path,
                 municipalities: list[Path]) -> tuple[set[str] | None, dict]:
    """An archive-only town's sources' first documents checked (pipeline/archive_opening.py), the check written to
    verify: the sources to count, and the summary's line. Where the check can't be made, None and the error: the
    holdings file isn't written then (last night's stands), and the run fails."""
    import csv
    from pipeline import archive_opening
    try:
        rows = []
        for path in municipalities:
            with open(path, newline="", encoding="utf-8") as f:
                rows += list(csv.DictReader(f))
        manifests = {year: archive.read_manifest(year) for year in archive.manifest_years()}
        by_source = archive_opening.documents_by_source(manifests, store, config, vendor_of, now.date().isoformat())

        def read_text(path: str) -> str:
            return archive.storage.get(FOLDER, path).decode("utf-8", "replace")

        verified = archive_opening.check(town, by_source, archive_opening.read_previous(verify, town), rows, read_text,
                                         now.isoformat(timespec="seconds"))
        verify.parent.mkdir(parents=True, exist_ok=True)
        verify.write_text(json.dumps(verified, indent=1, sort_keys=True), encoding="utf-8")
    except Exception as e:
        return None, {"error": f"The sources' first documents could not be checked: {type(e).__name__}: {e}"}
    results = verified["sources"].values()
    return archive_opening.passed(verified), {
        "passed": sum(r.get("passed") is True for r in results), "failed": sum(r.get("passed") is False for r in results),
        "waiting": sum(r.get("passed") is None for r in results)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--max-documents", type=int, default=None, help="documents downloaded at most (default: the table's max_per_run)")
    parser.add_argument("--hours", type=float, default=None, help="start no download after this many hours")
    parser.add_argument("--skip-vendors", default="", help="vendors not asked, by the gate's names, comma-separated")
    parser.add_argument("--gate-vendors", default=None,
                        help="the vendors the gate (PUBLICK_VENDOR_GATE) limits, by its names, comma-separated: the "
                             "only ones it takes turns at (default: every vendor)")
    parser.add_argument("--archive-only", type=Path, metavar="ENTRY",
                        help="a town with no site: its entry in its state's list (pipeline/archive_only.py, as JSON); "
                             "its sources' first documents are checked, and its holdings count those that passed")
    parser.add_argument("--verify", type=Path, help="with --archive-only: the check's file, read and written again")
    parser.add_argument("--summary", type=Path, help="also write the run's summary here, as JSON")
    parser.add_argument("--relist-now", action="store_true",
                        help="with --archive-only: read again tonight every listing step that ended ok, whenever it "
                             "last ran (its source has news); a failing step keeps its wait")
    parser.add_argument("--municipalities", type=Path, nargs="*", default=[],
                        help="with --archive-only: every state's municipalities (pipeline/municipalities.py's CSV)")
    args = parser.parse_args()
    if args.archive_only and not (args.verify and args.municipalities):
        parser.error("--archive-only needs --verify and --municipalities")
    if args.relist_now and not args.archive_only:
        parser.error("--relist-now is for a town with no site (--archive-only)")
    signal.signal(signal.SIGTERM, stopped)
    try:
        archive_only = json.loads(args.archive_only.read_text(encoding="utf-8")) if args.archive_only else None
    except (OSError, ValueError) as e:
        parser.error(f"--archive-only {args.archive_only}: {e}")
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
    # A vendor's turn only while the archive reads it (archive_gate()); the steps the listing pass runs take none of
    # their own, so the setting isn't passed on to them.
    gate = archive_gate(None if args.gate_vendors is None else
                        tuple(gate_slug(v) for v in args.gate_vendors.split(",") if v.strip()))
    os.environ.pop(VENDOR_GATE_ENV, None)
    client = vendor_client(None, config["site"]["user_agent"], settings=config.get("meetings", {}), delay=3.0)
    now = datetime.now(ZoneInfo(config["site"]["timezone"]))
    deadline = clock() + args.hours * 3600 if args.hours else None
    try:
        skip_vendors = tuple(gate_slug(v) for v in args.skip_vendors.split(",") if v.strip())
        archive = ArchiveStore(storage, config["site"]["user_agent"])
        store, since = load_store(args.data), str(config[TABLE]["since"])
        try:
            withheld = withheld_shas(config)
            backfill_per_run(config[TABLE])
            # --relist-now: every step that ended ok is due (archive_listing.step_due with 0).
            relist = 0 if args.relist_now else relist_days(config[TABLE], store)
        except ValueError as e:
            print(f"::error::{config['slug']}: {e}")
            return 1
        # A document's text withheld, or given again, at the start of the night and in the search file at once: not
        # after the listing pass and the night's downloads.
        took_down = take_down(archive, config, withheld, now)
        listing = archive.read_listing()
        if archive_listing.due(listing, since, now, config, relist):
            # The town's listings read back to since (pipeline/archive_listing.py), within a share of the job's hours
            # (a first pass too: a step out of time keeps what it read, and goes on the next night), the rest being
            # tonight's downloads' and held documents' texts. The hosts the daily run holds back aren't asked, and a
            # vendor held back tonight waits. Without --hours, a pass has no limit (a run by hand).
            timeout = max(deadline - clock(), 0.0) * archive_listing.SHARE if deadline is not None else None
            held = browser_checks.hold(rhythms.load_checks(args.data), now, config["slug"])
            print(f"::group::Listing {config['slug']}'s documents from {since} (pipeline/archive_listing.py)",
                  flush=True)
            kept, kept_notes = archive.read_listing_kept(now)
            listing = archive_listing.list_documents(
                args.town, CONFIG_DIR, args.data, config, store, since, now, listing, timeout, skip_vendors, held,
                kept=kept, kept_notes=kept_notes, gate=gate, relist_days=relist,
                keep=lambda meetings, notes: archive.write_listing_kept(meetings, config["slug"], now, notes),
                write=archive.write_listing)
            print("::endgroup::", flush=True)
            for name, step in listing["steps"].items():
                if not step["ok"]:
                    print(f"::warning::Listing {config['slug']}: {name}: {step.get('error')}", flush=True)
            archive.write_listing(listing)
        elif (refreshed := archive_listing.refresh(listing, config)) is not None:
            # A reader taken out of the town's config (or put back) since the last pass: its step goes, and whether
            # the listing is complete is worked out again from the readers the config has now.
            listing = refreshed
            try:
                archive.write_listing(listing)
            except FetchError as e:  # the night's downloads go on; the next run refreshes it again
                print(f"::warning::{config['slug']}: the archive's listing couldn't be refreshed: {e}", flush=True)
        try:
            site = site_meetings(*held_meetings(args.data, config))
        except Exception as e:  # the town's data as the site reads it couldn't be: its records as they are
            print(f"::warning::{config['slug']}'s meetings couldn't be read as the site reads them ({type(e).__name__}: "
                  f"{e}); its held documents are listed from its records as they are.", flush=True)
            site = site_meetings(store, town_recordings(args.data))
        summary = run(config, client, store, archive, now, max_documents, deadline, skip_vendors, listing,
                      records=functools.partial(summary_record, args.data), site=site, withheld=withheld,
                      taken_down=took_down, backfilling=args.max_documents is None, gate=gate)
        summary["taken_down"] = {k: took_down[k] for k in ("withheld", "restored", "unlisted", "errors")}
    except FetchError as e:
        print(f"::error::The archive could not be read or saved: {e}")
        return 1
    try:
        # An archive with no index yet (or one out of date) gets it, though the run wrote no manifest; one that can't
        # be saved is a warning, as the search file's is: the reader guesses the years without it.
        archive.keep_index()
    except FetchError as e:
        summary["errors"].append(f"The manifests' index could not be saved: {e}")
    try:
        # The town's search file, from the manifests as the run left them (pipeline/fulltext_index.py).
        summary["search"] = fulltext_index.update(archive, config["slug"], now)
        summary["errors"] += summary["search"].pop("errors")
    except Exception as e:  # the search file is the archive's index, not the archive: its failure is a warning
        summary["errors"].append(f"The search file could not be built or saved: {type(e).__name__}: {e}")
    # The meetings a document can be listed for: the data's records, the site's (held documents carry their ids), and
    # the listing pass's (meetings read back past the readers' windows, which the data needn't have).
    known = {**store, **site, **{link["meeting"]["id"]: link["meeting"] for link in (listing or {}).get("links", [])
                                 if isinstance(link, dict) and isinstance(link.get("meeting"), dict)
                                 and link["meeting"].get("id")}}
    only, not_checked = None, None
    if archive_only is not None:
        only, summary["opened"] = open_sources(archive, config, known, now, archive_only, args.verify,
                                               args.municipalities)
        not_checked = summary["opened"].pop("error", None)
    if not_checked:
        # No holdings file tonight: one without the sources that passed would close them.
        summary["holdings"] = {"error": not_checked}
    else:
        try:
            manifests = read_manifests(archive)
        except Exception:  # each file then reads them itself, and says why it couldn't
            manifests = None
        summary["holdings"] = write_holdings(archive, config, known, now, only, manifests)
        summary["changes"] = write_changes(archive, config, known, now, only, manifests)
    for part in ("holdings", "changes"):
        if error := summary.get(part, {}).pop("error", None):
            summary["errors"].append(error)
    print(json.dumps(summary, indent=2))
    if args.summary:
        # For whatever runs the town next (when it's due again: more_now, errors).
        try:
            args.summary.write_text(json.dumps(summary, sort_keys=True, default=str), encoding="utf-8")
        except OSError as e:
            print(f"::warning::The run's summary could not be written to {args.summary}: {e}")
    for error in summary["errors"]:
        print(f"::warning::{error}")
    if dry_run():
        print(f"Dry run: what would be archived is in {args.data / 'meetings' / FOLDER}.")
    if not_checked:
        # The check not made fails the job, so it's seen, as a warning isn't.
        print(f"::error::{config['slug']}: {not_checked}")
        return 1
    if summary["taken_down"]["errors"]:
        # A text withheld or given again whose step didn't take: the job fails, so it's seen, as a warning isn't.
        print(f"::error::{config['slug']}: withholding or giving back a document's text didn't take: "
              f"{'; '.join(summary['taken_down']['errors'])}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
