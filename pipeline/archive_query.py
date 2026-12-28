"""Questions about a town's document archive (pipeline/document_archive.py), read over HTTPS from the files host.

The archive keeps the agendas and minutes a town's listings link beyond what its site saved, with each one's text,
under the town's [storage] prefix: archive/manifests/<year>.json lists them (format `publick-archive`), and
archive/pdf/<sha256>.pdf and archive/text/<sha256>.txt hold each file and its text. The bucket is served at its
public address with no keys, so this reads it as any reader would, with the meetings server's Reader.

Where a town's archive is comes from what its site already publishes: each saved copy in its meetings export
(/data/meetings.json) is at <public_url>/<prefix>/<folder>/<file>, and the archive is <public_url>/<prefix>/archive/.
So nothing here lists towns or their prefixes, and a town is covered once it has a saved copy in the bucket and its
archive has run. The years to read are those the archive's index lists (archive/manifests/index.json, written by
each archive run: every year with a manifest, back to the town's own `since`). An archive whose run hasn't written one
yet is read from FIRST_YEAR through next year, with any other year of the town's meetings in the export; a year with no
manifest is skipped.

Text is the town's own document as it was read: from the PDF's text (laid out by pipeline/pdftext.py, or its text
layer as it is), or by OCR for a scan, or, for a scan OCR couldn't read, a language model's reading of it. It's never
a summary, and an answer says which reading it is. The archive lists the documents the site holds too ("held"), with
their text, so a search reads them as it reads the rest.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from concurrent.futures import wait
from urllib.parse import urlsplit

from pipeline import document_passages, document_search, state_search_lambda
from pipeline.coverage_query import Coverage
from pipeline.meetings_query import (STATE_CODE, Meetings, QueryError, ReadError, StateUnavailable, Town, _any_of, _dates, _has_all,
                                     _has_any, _words)

ARCHIVE_FORMAT = "publick-archive"
ARCHIVE_VERSIONS = {1}
KINDS = ("agenda", "minutes")
# The archive's index of its manifests' years (document_archive.ArchiveStore.write_index()).
INDEX_FORMAT, INDEX_VERSIONS = "publick-archive-index", {1}
# Only for an archive with no index yet (a town whose archive hasn't run since the index was added): the first year
# read, the network's default [document_archive] since. An index follows each town's own since.
FIRST_YEAR = 2025
# The kinds a search can ask for: the documents', the packets a town posts beside its agendas (pipeline/packets.py),
# and recordings' machine transcripts.
SEARCH_KINDS = (*KINDS, "packet", "transcript")
# Kinds whose texts run long (a recording's transcript, a packet of hundreds of pages): a search with no search file
# reads them only when asked for them, so they don't take the texts it reads (MAX_TEXTS_PER_SEARCH) from the agendas
# and minutes.
LONG_KINDS = ("packet", "transcript")

# How many documents' texts one search reads, newest first; narrower dates or a board search the rest.
MAX_TEXTS_PER_SEARCH = 200
# How much of a document's text one answer gives, at most and when not asked.
MAX_CHARS = 100_000
DEFAULT_CHARS = 30_000
# The most characters of passages given around the words asked for (find), if max_chars is left out.
PASSAGES_CHARS = 15_000
SHA256 = re.compile(r"[0-9a-f]{64}")
YEAR = re.compile(r"[0-9]{4}")

# The state search function (pipeline/state_search_lambda.py search), by the name this setting gives; unset, a
# search by state goes town by town.
STATE_SEARCH_ENV = "STATE_SEARCH_FUNCTION"
# How long a search by state waits for the function before it goes town by town, and how long the function's own
# search may run: less, so its answer that it took too long arrives in time.
STATE_SEARCH_SECONDS = 15
STATE_FUNCTION_SECONDS = 10
# Town by town, at most this many towns, the largest first where the state's coverage file gives their populations,
# this many at a time, for at most this long: the rest of the state isn't searched, and the answer says so.
STATE_FALLBACK_TOWNS = 8
STATE_FALLBACK_WORKERS = 4
STATE_FALLBACK_SECONDS = 20
# A search by state, the function's wait and the towns searched one at a time together, ends within this, inside the
# hosted server's own deadline (meetings_lambda.DEADLINE_SECONDS); the populations are waited for this long at most.
STATE_TOTAL_SECONDS = 38
POPULATION_SECONDS = 3

TEXT_NOTE = ("The town's own document, its text as read from the PDF by text extraction: not a summary. "
             "Quote it as the town's, and cite the record (the town's address for it) or the archive copy.")
OCR_NOTE = ("The town's own document, its text read by OCR from a scanned PDF: not a summary. OCR can misread "
            "words, names and figures, so check the archive copy before quoting a figure, and say the text is "
            "an OCR reading.")
MODEL_NOTE = ("The town's own document, a scanned PDF that OCR couldn't read: this text is a language model's reading "
              "of it, not a summary, and can misread words, names and figures. Check the PDF before quoting it, and "
              "say the text is a language model's reading.")
TRANSCRIPT_NOTE = ("A machine transcript of the meeting's recording (speech to text), not a summary and not the official "
                   "record: the minutes are, once posted. It can mishear words, names and figures, so check the "
                   "recording (record) before quoting it, and say the text is a machine transcript.")
HELD_NOTE = ("The town's site already holds this file, for the meeting named in same_as: get_meeting gives it "
             "with its summary. The archive has no text for it yet.")
PACKET_NOTE = ("It's the meeting's packet: the papers the town posted with its agenda (reports, memos, plans), not "
               "its agenda or minutes, and it has no summary.")
PASSAGES_NOTE = ("Only the passages around the words in find, as they stand in the text, each with its offset; the rest of the "
                 "document isn't here. To read on around one, call again with an offset a little before it and no find. "
                 "A document can say the same in other words: before saying it doesn't say something, read it whole "
                 "(no find).")
LEFT_OUT_NOTE = ("The words are in more places than fit in max_chars: the passages with the most of the words, and the "
                 "rarest, are given. These are where the words are in the others (the first of them, where there are "
                 "many): call again with find and one as the offset, or a larger max_chars.")
NO_PASSAGES_NOTE = ("None of the words in find is in this text from the offset asked for on. The document can say the "
                    "same in other words: try others, or read it whole (no find).")
NO_TEXT_NOTE = "A scan whose text couldn't be read: only the PDF has it."
WITHHELD_NOTE = ("Publick doesn't give this document's text here. The town's own document (record) is the record; "
                 "read it there.")
STATE_NOTE = ("Each document is the town's own, or a recording's machine transcript; the snippet marks the words found "
              "«like this». get_document_text (with the document's town) gives the whole text, the record and "
              "Publick's copy: check them before quoting a figure, a date or a name. get_meeting gives the meeting.")


# The towns with a match a state's search gives, most matches first: at most this many.
BY_TOWN_LIMIT = 50
BY_TOWN_NOTE = ("by_town gives each town whose documents match (most first, at most "
                f"{BY_TOWN_LIMIT}; towns_matched counts them all): how many of its documents match, the newest and "
                "oldest dates, and its best match. A town not in it has no document matching these words in the "
                "state's search file, within the board, kind and dates asked for.")


class StateSearch:
    """The state search function, invoked by its name (STATE_SEARCH_ENV); or, with no name, none."""

    def __init__(self, function: str | None = None, client=None, seconds: float = STATE_SEARCH_SECONDS):
        self.function = function
        self.seconds = seconds
        self._client = client
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> StateSearch:
        return cls((os.environ.get(STATE_SEARCH_ENV) or "").strip() or None)

    def client(self):
        with self._lock:
            if self._client is None:
                # Lambda's Python runtime has boto3; the function's package doesn't carry it.
                import boto3
                from botocore.config import Config
                self._client = boto3.client("lambda", config=Config(
                    connect_timeout=3, read_timeout=self.seconds, retries={"total_max_attempts": 1}))
            return self._client

    def search(self, state: str, text: str, towns: list[str] | None, kind: str | None, start: str | None,
               end: str | None, board: str | None, sort: str, limit: int) -> dict:
        """{"total", "results"} from the function; StateUnavailable where it isn't set up, fails, answers with an
        error, or doesn't answer within its seconds."""
        out = self._invoke({"state": state, "query": text, "towns": towns, "kind": kind, "start": start, "end": end,
                            "board": board, "sort": sort, "limit": limit, "seconds": STATE_FUNCTION_SECONDS,
                            "town_limit": BY_TOWN_LIMIT})
        if " OR " in (document_search.match_query(text) or "") and out.get("alternatives") is not True:
            raise StateUnavailable("its release reads OR as a word, not as alternatives")
        return out

    def decisions(self, state: str, text: str, towns: list[str], kind: str | None, start: str | None,
                  end: str | None, limit: int) -> dict:
        """{"decisions": true, "total", "results", "by_town", "missing"} from the function's search of the state's
        decisions; StateUnavailable as search() gives it, and where its release or the state's files have no
        decisions."""
        if len(towns) > state_search_lambda.MAX_TOWNS:
            raise StateUnavailable(f"the state has more towns than one search names ({len(towns)})")
        out = self._invoke({"state": state, "decisions": text, "towns": towns, "kind": kind, "start": start,
                            "end": end, "limit": limit, "seconds": STATE_FUNCTION_SECONDS})
        if out.get("decisions") is not True:
            raise StateUnavailable("its release doesn't search decisions")
        return out

    def _invoke(self, event: dict) -> dict:
        """The function's answer to event, with "total" and "results"; StateUnavailable where there's none."""
        if not self.function:
            raise StateUnavailable("it isn't set up for this server")

        def invoke():
            answer = self.client().invoke(FunctionName=self.function, InvocationType="RequestResponse",
                                          Payload=json.dumps(event).encode())
            return answer, answer["Payload"].read()

        # A thread of its own, so the wait is bounded whatever the client does.
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            answer, body = pool.submit(invoke).result(timeout=self.seconds)
        except FutureTimeout:
            raise StateUnavailable(f"it didn't answer within {self.seconds:g} seconds") from None
        except Exception as error:  # noqa: BLE001 - whatever the client raises, the state is searched town by town
            raise StateUnavailable(f"it couldn't be reached ({type(error).__name__})") from None
        finally:
            pool.shutdown(wait=False)
        if answer.get("FunctionError"):
            raise StateUnavailable("it failed")
        try:
            out = json.loads(body)
        except (ValueError, UnicodeDecodeError, TypeError):
            raise StateUnavailable("its answer wasn't JSON") from None
        if not isinstance(out, dict) or out.get("error"):
            why = out.get("reason") if isinstance(out, dict) else None
            raise StateUnavailable("it answered with an error" + (f" ({why})" if isinstance(why, str) else ""))
        if not isinstance(out.get("total"), int) or not isinstance(out.get("results"), list):
            raise StateUnavailable("its answer wasn't one this reads")
        return out


# What a document converted to a PDF of its text was posted as, by its converted_from (pipeline/oldfiles.py,
# wordfile.py, htmlfile.py, and the readers that save a page as a PDF), and what of the town's is the record.
POSTED_AS = {"docx": ("a Word file", "file"), "doc": ("a Word file", "file"), "eml": ("an email", "email"),
             "html": ("a web page", "page")}


def converted_note(converted_from: str) -> str:
    """What an answer says of a document the archive holds as a PDF Publick made of its text, by what it was
    converted from (converted_from)."""
    if converted_from == "laserfiche-text":
        return ("The town's portal shows it in its document viewer: the archive's copy is a PDF Publick made of the "
                "viewer's text, and the town's document in the portal is the record.")
    posted, own = POSTED_AS.get(converted_from, ("a file that isn't a PDF", "file"))
    return (f"The town posted it as {posted}: the archive's copy is a PDF Publick made of its text, and the town's "
            f"own {own} is the record.")


def read_by(entry: dict) -> str | None:
    """How a document's text was read, as an answer says it: "text extraction", "OCR", or None for no text."""
    how = entry.get("text_from")
    if not entry.get("text") or not how:
        return None
    return {"ocr": "OCR", "language model": "a language model's reading of a scan",
            "machine transcript": "machine transcript"}.get(how, "text extraction")


class Archive:
    """A town's document archive, over the meetings server's Reader and within its Scope."""

    def __init__(self, meetings: Meetings, workers: int = 8, search_files: document_search.SearchFiles | None = None,
                 state_search: StateSearch | None = None, coverage: Coverage | None = None):
        self.meetings = meetings
        self.reader = meetings.reader
        self.workers = workers
        # The towns' full-text search files (pipeline/document_search.py): a word search reads one where a town has it.
        self.search_files = search_files or document_search.SearchFiles(self.reader)
        # The states' search files, through the state search function: a word search by state asks it.
        self.state_search = state_search or StateSearch.from_env()
        # The states' coverage files, for the towns' populations when a state is searched town by town.
        self.coverage = coverage or Coverage(meetings)

    # Where it is.

    def export(self, town: Town) -> dict:
        """The town's export, or, for an archive-only town (no site), one with no meetings."""
        return self.meetings.export(town) if town.site else {"meetings": []}

    def base(self, town: Town, export: dict) -> str:
        """The archive's address: an archive-only town's own, else from the saved copies in the town's export:
        <public_url>/<prefix>/archive/."""
        if town.archive and not town.site:
            return town.archive
        site_host = urlsplit(town.site).hostname
        for m in export.get("meetings", []):
            for kind in KINDS:
                url = (m.get(kind) or {}).get("saved_copy_url") or ""
                parts = urlsplit(url)
                # A copy in the site itself (a town without a bucket) has no archive beside it.
                if parts.scheme != "https" or not parts.hostname or parts.hostname == site_host:
                    continue
                folders = parts.path.strip("/").split("/")
                if len(folders) >= 2:  # [<prefix...>/]<folder>/<file>
                    return f"https://{parts.netloc}/" + "".join(f + "/" for f in folders[:-2]) + "archive/"
        raise QueryError(f"{town.slug} has no document archive: its site keeps no saved documents in a bucket.")

    def fetch(self, url: str) -> bytes | None:
        try:
            return self.reader.fetch(url)
        except FileNotFoundError:
            return None

    def indexed_years(self, base: str) -> list[str] | None:
        """The years the archive's index lists, or None where it has no index it can be read from (a town whose archive
        hasn't run since the index was added, or one this server doesn't read): its years are then guessed."""
        body = self.fetch(f"{base}manifests/index.json")
        if body is None:
            return None
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict) or data.get("format") != INDEX_FORMAT or data.get("version") not in INDEX_VERSIONS:
            return None
        years = data.get("years")
        if not isinstance(years, list) or not all(isinstance(y, str) and YEAR.fullmatch(y) for y in years):
            return None
        return sorted(set(years))

    def years(self, base: str, export: dict) -> list[str]:
        """The years whose manifests to read: the index's, with this year and next (a manifest a run wrote without
        the index, an older engine's); with no index, every year the archive can have, not only the export's: an
        export can start later than the archive (a site's data from 2026 on, its archive from 2025). A year with no
        manifest is a 404, skipped (Archive.manifests), and kept as missing (Reader.fetch)."""
        this = self.meetings.today(export).year
        recent = {str(this), str(this + 1)}
        listed = self.indexed_years(base)
        if listed is not None:
            return sorted(set(listed) | recent)
        return sorted({str(y) for y in range(FIRST_YEAR, this)} | recent
                      | ({(m.get("date") or "")[:4] for m in export.get("meetings", [])} - {""}))

    def manifests(self, base: str, years: list[str]) -> list[dict]:
        """Each year's manifest the archive has; a year with none is left out."""
        def one(year: str):
            body = self.fetch(f"{base}manifests/{year}.json")
            if body is None:
                return None
            try:
                data = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                raise ReadError(f"The archive's {year} manifest isn't JSON. Try again shortly.") from None
            if (not isinstance(data, dict) or data.get("format") != ARCHIVE_FORMAT
                    or data.get("version") not in ARCHIVE_VERSIONS):
                raise QueryError(f"The archive's {year} manifest is in a format this server doesn't read.")
            return data

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            return [m for m in pool.map(one, years) if m]

    def documents(self, town: str | None, date_from: str | None = None, date_to: str | None = None):
        """(the town, its export, the archive's address, each document it lists within the dates, and whether the
        archive has run for those years and found nothing to keep: a manifest for them, and none with a document
        or a failed link)."""
        place = self.meetings.town(town)
        export = self.export(place)
        base = self.base(place, export)
        years = self.years(base, export)
        if date_from:
            years = [y for y in years if y >= date_from[:4]]
        if date_to:
            years = [y for y in years if y <= date_to[:4]]
        found = []
        manifests = self.manifests(base, years)
        nothing = bool(manifests) and not any(m.get("documents") or m.get("failed") for m in manifests)
        for manifest in manifests:
            documents = manifest.get("documents") or {}
            if not isinstance(documents, dict):
                raise QueryError("The archive's manifest is in a format this server doesn't read.")
            for key, entry in sorted(documents.items()):
                if isinstance(entry, dict) and entry.get("sha256"):
                    found.append(entry)
        return place, export, base, found, nothing

    # What an answer says of a document.

    def describe(self, entry: dict, base: str, pages: dict[str, str], saved: dict[str, str]) -> dict:
        held = entry.get("held")
        copy = entry.get("pdf")
        if held:
            # The site's own copy, as its export gives it (in the bucket, or in the site itself).
            copy_url = saved.get(entry["sha256"]) or base.removesuffix("archive/") + held
        else:
            copy_url = base + copy if copy else None
        if entry.get("withheld") and entry.get("kind") == "transcript":
            # A transcript's copy is its text.
            copy_url = None
        return {
            "document": entry["sha256"], "date": entry.get("date"), "board": entry.get("board"),
            "title": entry.get("title"), "kind": entry.get("kind"), "meeting": entry.get("meeting"),
            "meeting_page": pages.get(entry.get("meeting")),
            "record": entry.get("source_url"),
            "archive_copy": copy_url,
            "text_read_by": read_by(entry),
            **({"ocr_pages": {"read": entry["ocr_pages"][0], "of": entry["ocr_pages"][1]}}
               if entry.get("ocr_pages") else {}),
            **({"held_by_site": True} if held else {}),
            **({"text_withheld": True} if entry.get("withheld") else {}),
            # A Word file, an email or a web page is kept as a PDF Publick made of its text: the town's own is
            # the record (converted_note()).
            **({"converted_from": entry["converted_from"]} if entry.get("converted_from") else {}),
        }

    @staticmethod
    def site_files(export: dict) -> tuple[dict[str, str], dict[str, str]]:
        """The meetings' pages by id, and the site's saved copies by sha256."""
        pages = {m.get("id"): m.get("url") for m in export.get("meetings", [])}
        saved = {d["sha256"]: d["saved_copy_url"] for m in export.get("meetings", []) for kind in KINDS
                 if (d := m.get(kind) or {}).get("sha256") and d.get("saved_copy_url")}
        return pages, saved

    # The questions.

    def search(self, town: str | None, text: str | None = None, board: str | None = None,
               kind: str | None = None, date_from: str | None = None, date_to: str | None = None,
               limit: int = 20, sort: str | None = None, state: str | None = None) -> dict:
        why = document_search.refused(text) or document_search.refused(board, "board", alternatives=False)
        if why:
            raise QueryError(why)
        start, end = _dates(date_from, date_to)
        kind = (kind or "").strip().lower() or None
        if kind and kind not in SEARCH_KINDS:
            raise QueryError(f"kind is agenda, minutes, packet or transcript, not {kind!r}.")
        # Best match first by default where there are words: newest first buries an older record under the newer
        # documents that mention the same words.
        sort = (sort or ("best match" if document_search.match_query(text) else "newest")).strip().lower()
        if sort not in document_search.SORTS:
            raise QueryError(f"sort is newest or best match, not {sort!r}.")
        limit = max(1, min(int(limit), 100))
        town = (town or "").strip().lower() or None
        state = (state or "").strip().lower() or None
        if state and not STATE_CODE.fullmatch(state):
            raise QueryError(f"{state!r} isn't a state's two-letter code, such as ma.")
        one = town or self.meetings.scope.town
        if state and not one:
            return self.search_state(state, text, board, kind, start, end, sort, limit)
        if not one:
            raise QueryError("Name a town, as its site gives it (gloucester-ma), or a state (ma) to search Publick's "
                             "towns there; list_towns gives them all.")
        if state and one[-2:] != state:
            raise QueryError(f"{one} isn't in {state.upper()}: give the town or the state.")
        fallback = None
        if document_search.match_query(text):
            place = self.meetings.town(town)
            export = self.export(place)
            base = self.base(place, export)
            try:
                found = self.full_text(place, export, base, text, board, kind, start, end, sort, limit)
            except (ReadError, document_search.FileError, sqlite3.Error) as error:
                why = str(error) if isinstance(error, document_search.FileError) else ""
                found, fallback = None, why or "its search file couldn't be read just now"
            if found is not None:
                return found
            fallback = fallback or "it has no search file yet"
        out = self.scan(town, text, board, kind, start, end, limit)
        if fallback:
            out["full_text"] = {
                "searched": False,
                "why": f"The town's archive texts were searched one by one, newest first: {fallback}. That way a "
                       "search reads transcripts and packets only when asked for them (kind=transcript, "
                       "kind=packet)."}
        return out

    def full_text(self, place: Town, export: dict, base: str, text: str, board: str | None, kind: str | None,
                  start: str | None, end: str | None, sort: str, limit: int) -> dict | None:
        """A word search of the town's search file, or None where it has none this can read."""
        opened = self.search_files.open(base)
        if opened is None:
            return None
        db, meta = opened
        try:
            rows, total = document_search.search(db, document_search.match_query(text), kind, start, end,
                                                 _words(board, "board"), sort, limit,
                                                 lambda w, b, t: _has_all(w, b, t))
        finally:
            db.close()
        pages, saved = self.site_files(export)
        home = base.removesuffix("archive/")
        documents = []
        for r in rows:
            entry = {"text": True, "text_from": r["text_from"]}
            documents.append({
                "document": r["sha256"], "date": r["date"], "board": r["board"], "title": r["title"],
                "kind": r["kind"], "meeting": r["meeting"], "meeting_page": pages.get(r["meeting"]),
                "record": r["record"],
                "archive_copy": saved.get(r["sha256"]) or (home + r["copy"] if r["copy"] else None),
                "text_read_by": read_by(entry), "source": r["source"],
                **({"ocr_pages": {"read": r["ocr_pages"][0], "of": r["ocr_pages"][1]}} if r["ocr_pages"] else {}),
                **({"held_by_site": True} if r["source"] == "site" else {}),
                **({"converted_from": r["converted_from"]} if r["converted_from"] else {}),
                "snippet": r["excerpt"]})
        built = meta.get("built_at") or ""
        newer = sum(1 for m in export.get("meetings", []) for k in (*KINDS, "recording")
                    if (m.get(k) or {}).get("saved_at", "") > built)
        out = {"town": place.slug, "archive": base, "count": total, "documents": documents,
               "full_text": {"searched": True, "as_of": built, "sort": sort}}
        if total >= document_search.MAX_MATCHES:
            out["full_text"]["count_capped_at"] = document_search.MAX_MATCHES
        if newer:
            out["not_yet_searchable"] = {
                "documents": newer,
                "why": "saved since the town's search file was built (nightly): search_meetings searches their "
                       "summaries, and get_document_text reads them once the archive lists them"}
        out["note"] = ("Each document is the town's own, or a recording's machine transcript; the snippet marks the "
                       "words found «like this». get_document_text gives the whole text: check it, and the record, "
                       "before quoting a figure, a date or a name.")
        return out

    def scan(self, town: str | None, text: str | None, board: str | None, kind: str | None, start: str | None,
             end: str | None, limit: int) -> dict:
        """The search, without a search file: the manifests, and each candidate's text read in turn."""
        place, export, base, entries, nothing = self.documents(town, start, end)
        pages, saved = self.site_files(export)
        groups, board_words = _any_of(text), _words(board, "board")
        words = list(dict.fromkeys(w for g in groups for w in g))
        candidates = []
        for e in entries:
            day = e.get("date") or ""
            if (start and day < start) or (end and day > end) or (kind and e.get("kind") != kind):
                continue
            # A recording's transcript runs to a hundred thousand characters or more, and a packet can too (LONG_KINDS).
            if not kind and e.get("kind") in LONG_KINDS:
                continue
            if board_words and not _has_all(board_words, e.get("board"), e.get("title")):
                continue
            candidates.append(e)
        candidates.sort(key=lambda e: (e.get("date") or "", e.get("meeting") or "", e.get("kind") or ""),
                        reverse=True)
        # A file listed twice for one meeting (a link to a file the site holds, and the held file with its text) is
        # one document: the listing with text is kept.
        best: dict[tuple, dict] = {}
        for e in candidates:
            k = (e.get("meeting"), e.get("kind"), e["sha256"])
            if k not in best or (e.get("text") and not best[k].get("text")):
                best[k] = e
        candidates = [e for e in candidates if best[(e.get("meeting"), e.get("kind"), e["sha256"])] is e]
        out = {"town": place.slug, "archive": base}
        if not words:
            found = candidates
        else:
            readable = [e for e in candidates if e.get("text")]
            searched = readable[:MAX_TEXTS_PER_SEARCH]

            def one(e: dict):
                try:
                    body = self.fetch(base + e["text"])
                except ReadError:
                    body = None
                return e, body.decode("utf-8", "replace") if body is not None else None

            found, snippets, unread = [], {}, 0
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                for e, body in pool.map(one, searched):
                    if body is None:
                        unread += 1
                    elif _has_any(groups, e.get("board"), e.get("title"), body):
                        found.append(e)
                        snippets[id(e)] = _snippet(body, words)
            why = []
            if len(readable) > len(searched):
                why.append(f"one search reads the newest {MAX_TEXTS_PER_SEARCH} documents' text: narrow the dates "
                           "or the board to search the rest")
            if unread:
                why.append(f"{unread} documents' text couldn't be read just now")
            if why:
                out["not_searched"] = {"documents": len(readable) - len(searched) + unread, "why": "; ".join(why)}
            without = len(candidates) - len(readable)
            if without:
                out["without_archive_text"] = {
                    "documents": without,
                    "why": "files the site holds with no text in the archive (not read yet, or an earlier "
                           "version; search_meetings searches their summaries), scans whose text couldn't be read, or "
                           "texts withheld by hand"}
        results = []
        for e in found[:limit]:
            d = self.describe(e, base, pages, saved)
            if words and id(e) in snippets:
                d["snippet"] = snippets[id(e)]
            results.append(d)
        out.update(count=len(found), documents=results)
        if not entries and nothing and (start or end):
            out["note"] = f"{place.slug}'s archive has run and holds no documents for those dates."
        elif not entries and nothing:
            out["note"] = (f"{place.slug}'s archive has run and holds no documents: the town's listings link none "
                           "beyond those its site already holds, and none of those is listed with its text yet.")
        elif not entries and (start or end):
            out["note"] = f"{place.slug}'s archive has no documents for those dates yet."
        elif not entries:
            out["note"] = f"{place.slug}'s archive has no documents yet."
        else:
            out["note"] = ("Each document is the town's own; get_document_text gives its text, read from the PDF, "
                           "and says when that was by OCR.")
        return out

    def text(self, town: str | None, document: str, offset: int = 0, max_chars: int | None = None,
             find: str | None = None) -> dict:
        """A document's text, a part at a time; or with find, the passages of it around those words
        (pipeline/document_passages.py)."""
        if find is not None and find.strip():
            why = document_search.refused(find, "find")
            if why:
                raise QueryError(why)
            if not document_search.match_query(find):
                raise QueryError("Give some words to find in the document, or leave find out to read its text.")
        else:
            find = None
        sha = (document or "").strip().lower()
        if not SHA256.fullmatch(sha):
            raise QueryError("document is a document's sha256, as search_documents gives it.")
        place, export, base, entries, _ = self.documents(town)
        listed = [e for e in entries if e["sha256"] == sha]
        if not listed:
            raise QueryError(f"No document {sha} in {place.slug}'s archive: search_documents gives them.")
        # A listing with the archive's text first, then one the site holds.
        listed.sort(key=lambda e: (not e.get("text"), not e.get("held")))
        pages, saved = self.site_files(export)
        first = self.describe(listed[0], base, pages, saved)
        out = {"town": place.slug, **first,
               # The same file can be linked by more than one meeting (a packet posted twice, say).
               "listed_for": list({(d["meeting"], d["kind"]): {k: d[k] for k in ("meeting", "date", "board", "kind",
                                                                                   "meeting_page", "record")}
                                   for d in reversed([self.describe(e, base, pages, saved) for e in listed])}.values())[::-1]}
        entry = listed[0]
        if entry.get("withheld"):
            out.update(text=None, note=WITHHELD_NOTE)
            return out
        if entry.get("kind") == "transcript" and not entry.get("text"):
            out.update(text=None, note="The recording's machine transcript is empty: the recording (record) has it all.")
            return out
        if entry.get("held") and not entry.get("text"):
            out["same_as"] = [{"meeting": m.get("id"), "meeting_page": m.get("url"), "kind": kind}
                              for m in export.get("meetings", []) for kind in KINDS
                              if (m.get(kind) or {}).get("sha256") == sha]
            out.update(text=None, note=HELD_NOTE)
            return out
        if not entry.get("text"):
            out.update(text=None, note=NO_TEXT_NOTE)
            return out
        body = self.fetch(base + entry["text"])
        if body is None:
            raise ReadError(f"The archive lists {sha}'s text, but it couldn't be read. Try again shortly.")
        whole = body.decode("utf-8", "replace")
        offset = max(0, int(offset))
        if max_chars is None:
            max_chars = PASSAGES_CHARS if find else DEFAULT_CHARS
        max_chars = max(1000, min(int(max_chars), MAX_CHARS))
        note = {"ocr": OCR_NOTE, "language model": MODEL_NOTE,
                "machine transcript": TRANSCRIPT_NOTE}.get(entry.get("text_from"), TEXT_NOTE)
        if entry.get("converted_from"):
            note += " " + converted_note(entry["converted_from"])
        if entry.get("ocr_pages"):
            read, total = entry["ocr_pages"]
            note += f" OCR read only {read} of the PDF's {total} pages: the rest is in the PDF alone."
        if entry.get("kind") == "packet":
            note += " " + PACKET_NOTE
        if find:
            got = document_passages.passages(whole, find, max_chars, offset)
            out.update(find=find, passages=got["passages"], chars=len(whole))
            if got["not_found"]:
                out["not_found"] = got["not_found"]
            if got["left_out_count"]:
                out["left_out"] = {"count": got["left_out_count"], "offsets": got["left_out"], "why": LEFT_OUT_NOTE}
            out["note"] = f"{PASSAGES_NOTE if got['passages'] else NO_PASSAGES_NOTE} {note}"
            return out
        out.update(text=whole[offset:offset + max_chars], chars=len(whole), offset=offset,
                   next_offset=offset + max_chars if offset + max_chars < len(whole) else None, note=note)
        return out

    # A search by state.

    def search_state(self, state: str, text: str | None, board: str | None, kind: str | None, start: str | None,
                     end: str | None, sort: str, limit: int) -> dict:
        """A word search of every Publick town in the state at once, through the state search function; where it
        can't answer, a search of some of the state's towns, one at a time (state_by_town())."""
        if not document_search.match_query(text):
            raise QueryError("A search of a state's documents needs words (text). Name a town to list its documents "
                             "by board, kind or dates alone.")
        began = time.monotonic()
        towns = self.meetings.towns(state)
        listed = {t.slug: t for t in towns}
        # The state's files hold each town with an archive (archive-only towns too): the function is asked for the
        # towns these tools list, so its page and count are theirs alone.
        try:
            if len(listed) > state_search_lambda.MAX_TOWNS:
                raise StateUnavailable(f"the state has more towns than one search names ({len(listed)})")
            answer = self.state_search.search(state, text, sorted(listed), kind, start, end, board, sort, limit)
        except StateUnavailable as why:
            left = STATE_TOTAL_SECONDS - (time.monotonic() - began)
            return self.state_by_town(state, towns, text, board, kind, start, end, sort, limit, str(why),
                                      seconds=max(1.0, min(STATE_FALLBACK_SECONDS, left)))
        documents = [_state_document(r) for r in answer["results"]
                     if isinstance(r, dict) and r.get("town") in listed and isinstance(r.get("sha256"), str)]
        total = min(answer["total"], document_search.MAX_MATCHES)
        out = {"state": state.upper(), "towns": len(listed), "count": total}
        # Each town with a match, where the function gives them (one from an earlier release doesn't).
        if isinstance(answer.get("by_town"), list):
            matched = [_state_town(t) for t in answer["by_town"]
                       if isinstance(t, dict) and t.get("town") in listed and isinstance(t.get("best"), dict)
                       and isinstance(t["best"].get("sha256"), str)]
            counted = answer.get("towns_matched")
            out["towns_matched"] = counted if isinstance(counted, int) and counted >= len(matched) else len(matched)
            out["by_town"] = matched[:BY_TOWN_LIMIT]
        out.update({"documents": documents[:limit],
                    "full_text": {"searched": True, "sort": sort,
                                  "why": "Every town's documents in the state's search file, built nightly from the "
                                         "towns' own: a document saved since then is found by a search of its town."}})
        if total >= document_search.MAX_MATCHES:
            out["full_text"]["count_capped_at"] = document_search.MAX_MATCHES
        out["note"] = STATE_NOTE + (" " + BY_TOWN_NOTE if "by_town" in out else "")
        return out

    def state_by_town(self, state: str, towns: list[Town], text: str, board: str | None, kind: str | None,
                      start: str | None, end: str | None, sort: str, limit: int, why: str,
                      seconds: float = STATE_FALLBACK_SECONDS) -> dict:
        """Some of the state's towns searched by their own search files, STATE_FALLBACK_WORKERS at a time: at most
        STATE_FALLBACK_TOWNS of them, the largest first where the state's coverage file gives populations, for at most
        seconds in all. Newest first, as a town searched without its file is. A QueryError where none could be."""
        ends = time.monotonic() + seconds
        people = _within(lambda: self.coverage.populations(state), min(POPULATION_SECONDS, seconds / 4)) or {}
        chosen = sorted(towns, key=lambda t: (-people.get(t.slug, -1), t.slug))[:STATE_FALLBACK_TOWNS]

        def one(place: Town) -> dict | None:
            export = self.export(place)
            base = self.base(place, export)
            return self.full_text(place, export, base, text, board, kind, start, end, "newest", limit)

        pool = ThreadPoolExecutor(max_workers=STATE_FALLBACK_WORKERS)
        futures = {pool.submit(one, t): t for t in chosen}
        done, _ = wait(futures, timeout=max(0.0, ends - time.monotonic()))
        # A town not started is let go; one still being read finishes on its own, its file kept for the next search.
        pool.shutdown(wait=False, cancel_futures=True)
        searched, found, total = [], [], 0
        for future, place in futures.items():
            if future not in done:
                continue
            try:
                answer = future.result()
            except Exception:  # noqa: BLE001 - one town that can't be searched leaves the others' answer standing
                continue
            if answer is None:
                continue
            searched.append(place.slug)
            total += answer["count"]
            # The fields a search through the function gives: the meeting's page and Publick's copy are left to
            # get_meeting and get_document_text, as there.
            found += [{"town": place.slug, **{k: v for k, v in d.items() if k not in ("meeting_page", "archive_copy")}}
                      for d in answer["documents"]]
        if not searched:
            raise QueryError(f"None of {state.upper()}'s towns could be searched just now: Publick's search of the "
                             f"whole state couldn't be used ({why}), nor the largest towns' own search files in time. "
                             "Name a town, or try again shortly.")
        # document_search's order: date and meeting newest first, kind ascending within a meeting (two stable sorts).
        found.sort(key=lambda d: d.get("kind") or "")
        found.sort(key=lambda d: (d.get("date") or "", d.get("meeting") or ""), reverse=True)
        searched.sort()
        out = {"state": state.upper(), "towns": len(towns), "count": min(total, document_search.MAX_MATCHES),
               "documents": found[:limit],
               "full_text": {"searched": False, "sort": "newest",
                             "why": f"Publick's search of the whole state couldn't be used just now ({why}), so "
                                    "its towns were searched one at a time, newest first."},
               "partial": {"towns_searched": searched, "towns_not_searched": len(towns) - len(searched),
                           "why": f"Only part of {state.upper()} was searched: at most {STATE_FALLBACK_TOWNS} towns, "
                                  "the largest first where known, each by its own search file. Name a town to "
                                  "search it, or ask again shortly to search the whole state."},
               "note": STATE_NOTE}
        if total >= document_search.MAX_MATCHES:
            out["full_text"]["count_capped_at"] = document_search.MAX_MATCHES
        return out


def _within(fn, seconds: float):
    """fn's answer, or None where it fails or takes longer than seconds (it's left to finish on its own)."""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(fn).result(timeout=seconds)
    except Exception:  # noqa: BLE001 - only an ordering is lost
        return None
    finally:
        pool.shutdown(wait=False)


def _state_document(r: dict) -> dict:
    """One listing from the state's files, as an answer gives it: the town-level search's fields, with its town, but
    for the meeting's page and Publick's copy, which get_meeting and get_document_text give."""
    ocr = r.get("ocr_pages")
    return {
        "town": r["town"], "document": r["sha256"], "date": r.get("date"), "board": r.get("board"),
        "title": r.get("title"), "kind": r.get("kind"), "meeting": r.get("meeting"), "record": r.get("record"),
        "text_read_by": read_by({"text": True, "text_from": r.get("text_from")}), "source": r.get("source"),
        **({"ocr_pages": {"read": ocr[0], "of": ocr[1]}} if isinstance(ocr, list) and len(ocr) == 2 else {}),
        **({"held_by_site": True} if r.get("source") == "site" else {}),
        **({"converted_from": r["converted_from"]} if r.get("converted_from") else {}),
        "snippet": r.get("excerpt") or ""}


def _state_town(t: dict) -> dict:
    """One town of a state search's by_town, as an answer gives it: its best match as a listing is, but its snippet."""
    best = _state_document({**t["best"], "town": t["town"]})
    for k in ("town", "snippet"):
        best.pop(k, None)
    return {"town": t["town"], "count": t.get("count"), "newest": t.get("newest"), "oldest": t.get("oldest"),
            "best": best}


def _snippet(text: str, words: list[str], width: int = 160) -> str:
    """The text around the first of the words found, on one line."""
    match = None
    for w in words:
        found = re.search(r"(?<![\w'])" + re.escape(w), text, re.IGNORECASE)
        if found and (match is None or found.start() < match.start()):
            match = found
    if match is None:
        return " ".join(text[:width * 2].split())
    start, end = max(0, match.start() - width), min(len(text), match.end() + width)
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")
