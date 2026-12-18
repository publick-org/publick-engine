"""The document archive's listing pass: the agendas and minutes a town's own listings give from the archive's `since`,
back before the windows its readers keep.

The daily readers read a window: from each reader's own `since` (a reader added partway through a year starts
there), and a few weeks back for listings that only look ahead. The archive (pipeline/document_archive.py) saves
what the town's data links, so a document from before a reader's window is never seen. This pass runs the town's own
meeting readers once more, on a scratch copy of the town, with their windows opened back to [document_archive]
since, and gives the archive each document they list that the town's data doesn't hold or link:

- the copy has the town's config and data, its meetings folder empty but for identities.json, so the readers list
  every meeting from the archive's since as new; the town's own folder is never written;
- its readers' `since`, `minutes_since` and `agendas_since`, wherever later than the archive's, are set back to it,
  and their per-run caps lifted (open_window, applied by pipeline/config.py's load_config while LISTING_ENV is
  set); the module constants that bound how far back some readers look (WINDOWS) are opened by the step's runner
  (`python -m pipeline.archive_listing step <module>`);
- each step runs as a dry run (pipeline/update.py's dry_run_env: nothing reaches the document bucket), with
  LISTING_ENV set, so a document the reader asks for is answered with a stub and never downloaded
  (pipeline/http.py Session.send): its headers are read, at the host's pace, and its body isn't;
- a browser check or network block a reader meets stops that reader and is the step's error, as in the daily run:
  never worked around.

What a pass finds is kept in the archive as archive/listing.json (listed_from, each step's result, the links), so
each reader is read back once a town: a step stopped for time runs again the next night, one that failed (a host
that refused it) after RELIST_DAYS, one whose reader has changed to list more (STEP_VERSIONS) once more, and all
again when the archive's since moves earlier than listed_from; the links found are kept from pass to pass, whatever
the since. A town whose own data holds no meetings (an archive-only town, pipeline/archive_only.py) has no daily run
to bring its new documents, so its steps that ended ok are read again once they're relist_days old (step_due;
pipeline/document_archive.py relist_days(), daily by default: ARCHIVE_ONLY_RELIST_DAYS; all of them at once with
its --relist-now, while a failing step keeps its wait): each goes on from the kept store below, so it reads the listings again
and only the meetings it hadn't read, or hadn't read all of, with the recent ones its reader rechecks as in a daily
run (late minutes within its recheck window). Each relist keeps the store fresh, so it isn't dropped at KEPT_DAYS.

A step stopped for time keeps what it read. It's asked to stop (SIGTERM) STOP_GRACE seconds before its time is up,
and saves the scratch copy's store as its reader holds it then (step_main); the pass keeps the scratch copy's
store, every step's, in the archive as archive/listing-meetings.json.gz (KEPT_FORMAT), and the next pass's scratch
copy starts from it. The store and the listing are given to be kept after each step (keep, write), not only at the
end, and when the run itself is stopped (SystemExit: pipeline/document_archive.py's SIGTERM) the step running is
given its STOP_GRACE to save what it read (update.run_alone), recorded as stopped (due the next night), and both
are given again, so a run stopped partway keeps the steps it finished and what the last one read. A reader goes on from there by its own rules, as a daily run does from the town's store: a
past meeting whose documents it has read isn't read again. So a portal that needs more than a night's share is
read back over several nights, and a since moved earlier reads only the meetings before the last one's. The kept
store is the scratch copy's, never the town's: its documents are the pass's stubs. A reader's notes on its store
(Reader.carried_with_store: the Open Meetings portal's history of its feeds read, and the meetings it listed but
hasn't placed) are kept in the same file, beside the store, and put back in its status file with it: so a pass goes
on from where the last one read its feeds, and never has those notes without the store they describe (a store
dropped, stale at KEPT_DAYS, or of another format drops them too, and the reader reads its feeds from the start).

A reader whose vendor is held back that night waits, and the hosts the daily run holds back (pipeline/
browser_checks.py) aren't asked. The archive's nightly runs download from the listing within their limits, newest
meeting first with the town's own links, as they do those. Nothing here writes meetings.json or anything the build,
the summaries or the sites read.

A pass takes at most SHARE of the town's hours that night, a first pass too (what it doesn't finish, it goes on
with the next night), so the night's downloads and held documents' texts have the rest. A step fails when its
reader exits with an error or meets a refusal (pipeline/update.py run_step); the errors it keeps in its status file
(one past meeting's page gone, one link that failed) are kept with the step as warnings. A step isn't started with less than
MIN_STEP_SECONDS left. The minutes step waits for the meetings step it reads against (NEEDS). A reader's blocks (the
*_blocked of its status file: a portal it holds off asking) go into the scratch copy, with what an earlier pass's
step set aside (Reader.carried) and its notes on the kept store (above), and nothing else of its status. A Laserfiche reader whose documents are linked only (download = false) isn't
run: the archive wouldn't download what it lists. A reader named by its hosts (the city's listings, with no vendor of
its own) waits while one of the hosts its config tables give as web addresses is held back (step_hosts).

Its limits: a reader that doesn't stop within STOP_GRACE, or that saves its store some other way than
pipeline/meeting_store.py's load_store and save_store, keeps nothing of a night it was stopped; and what a reader
keeps in its status file (a listing's pages read) isn't kept, unless it names it (Reader.carried,
carried_with_store), so it lists from the start each night and goes on by its store. A step stopped for time MAX_TIMEOUTS nights running without listing a document it hadn't (no progress)
is tried weekly, and its step's error says so. A document's address answered with a stub before it's asked
(pipeline/http.py DOCUMENT_ADDRESS) is listed even if the link is dead, costing the nightly runs its tries.
"""

from __future__ import annotations

import copy
import gzip
import importlib
import json
import shutil
import signal
import sys
import tempfile
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import data_format, identity, meeting_sources, meeting_store, packets, update
from pipeline.http import GATE_ERROR_KIND, LISTING_ENV, FetchError, gate_slug
from pipeline.meeting_store import load_store, meetings_dir

FORMAT, VERSION = "publick-archive-listing", 1
# The settings that start a reader's window, moved back to the archive's since where later.
SINCE_KEYS = ("since", "minutes_since", "agendas_since")
# The per-run caps a meeting reader reads from its table, lifted for the pass whether or not the town sets them (a
# reader stopped at its cap leaves the rest for a next run, which a pass doesn't have). tests/test_archive_listing.py
# checks every max_ setting the pipeline reads is here or in NOT_CAPS.
CAP_KEYS = ("max_documents_per_run", "max_pages_per_run", "max_minutes_per_run", "max_agendas_per_run",
            "max_posts_per_run", "max_details_per_run", "viewer_requests_per_run", "max_pages", "max_event_pages",
            "max_rechecks_per_run", "max_index_checks_per_run", "max_collections_per_run", "max_past_agendas_per_run",
            "max_past_pages", "max_page_reads_per_run", "max_child_pages_per_run")
NOT_CAPS = ("max_per_run", "backfill_per_run", "max_cost_per_run", "max_days", "max_age_days", "max_texts_per_run", "max_days_per_request",
            "max_run_minutes", "max_history_requests")
CAP = 100_000
# The tables meeting readers read: the city's listings, the Archive Center's minutes, and each meeting source's own
# (pipeline/meeting_sources.py, the one place sources are named).
READER_TABLES = ("meetings", "archive", *(s.table for s in meeting_sources.SOURCES))
# Module constants that bound how far back a reader looks or how many pages it reads: (module, name, what), where
# what is "days" (set to the days since the archive's since, and a month more) or "pages" (set to PAGES).
WINDOWS = (
    ("pipeline.fetch_meetings", "PAST_LINK_DAYS", "days"),
    ("pipeline.fetch_minutes", "DEFAULT_MAX_AGENDAS_PER_RUN", "pages"),
    ("pipeline.fetch_proudcity_meetings", "LISTING_PAGES", "pages"),
    ("pipeline.fetch_drupal_meetings", "LISTING_PAGES", "pages"),
    ("pipeline.fetch_wordpress_meetings", "EVENT_PAGES", "pages"),
    ("pipeline.fetch_wordpress_meetings", "DOCUMENT_PAGES", "pages"),
)
PAGES = 5000
# A step that runs only after another in the same pass: the minutes the city's listings link (pipeline/fetch_minutes.py)
# are matched to the meetings those listings give (pipeline/fetch_meetings.py), so the second is run with the first.
NEEDS = {"Fetch minutes": "Fetch meetings"}
# The share of a town's hours the pass may take: the rest is the night's downloads', so a pass that doesn't finish
# never keeps a town from archiving what it has.
SHARE = 0.5
# A step stopped for time this many nights running, listing no document it hadn't, is tried again after RELIST_DAYS,
# not nightly. A night that lists one isn't counted: the step is getting there.
MAX_TIMEOUTS = 3
# The seconds a step out of time is given to save what its reader has read (step_main), within its time: saving the
# scratch store and placing its meetings (pipeline/identity.py) is seconds for a town of a few thousand meetings.
STOP_GRACE = 120
# The scratch copy's store as the last pass left it (archive/listing-meetings.json.gz): the next pass starts from it.
KEPT_FORMAT, KEPT_VERSION = "publick-archive-listing-meetings", 1
# A kept store older than this isn't started from: its readers read from the start, so a document posted or replaced
# since for a meeting it had read (late minutes) is found. Long enough for a pass to go on night after night, or
# from a weekly retry, and for since moved earlier soon after a pass to read only the meetings before the old one.
KEPT_DAYS = 30
# What reading the kept store gives when it couldn't be read (a storage error, not a file missing): the pass starts
# from an empty store and leaves the kept one as it is, rather than writing one night's over several nights'.
UNREADABLE = "unreadable"
# A step isn't started with less time left than this: it would only be stopped, and charged a timeout.
MIN_STEP_SECONDS = 600
# The longest a listing step runs holding a vendor's turn at the gate.
TURN_STEP_SECONDS = MIN_STEP_SECONDS
# A pass with a failed step is tried again after this many days, so a host that refused it isn't asked nightly.
RELIST_DAYS = 7
# How often a town with no daily run of its own (an archive-only town) has the steps that ended ok read again, by
# default: the listing pass is what finds its new documents, so daily. Each relist goes on from the kept store, so it
# reads the listings and only the meetings it hadn't read, or hadn't read all of.
ARCHIVE_ONLY_RELIST_DAYS = 1
# A step that ended ok is due relist_days less this after it ran: a nightly job that starts a few minutes earlier
# than the last one still finds a step read a day before due.
RELIST_SLACK_HOURS = 3
# A step's first QUICK_RETRIES failures in a row are tried again after RETRY_HOURS instead: a host that answered one
# request wrong (a page that wasn't a feed, a server error) costs a town a night, not a week. A step that stopped for
# time or got nowhere within its turn waits RELIST_DAYS, as before.
QUICK_RETRIES = 2
RETRY_HOURS = 12
# A reader's listing version, by its step's name and the config table it's read for: raised when a change to the
# reader lists documents an earlier pass couldn't, so the step runs once more in each town whose config has the table,
# its links added to those kept (step_due). Each step records the version it ran at; a step with none ran at 1.
# Fetch minutes 2: an Archive Center collection the main page cuts short is read from its own page
# (pipeline/fetch_minutes.py read_collections).
STEP_VERSIONS = {("Fetch minutes", "archive"): 2}
# The kinds of document: the manifest's kind, the meeting's saved documents, and its link (as the archive's). A
# packet is only ever linked (pipeline/packets.py).
KINDS = (("agenda", "agendas", "agenda_url"), ("minutes", "minutes", "minutes_url"), ("packet", "packets", packets.FIELD))
# What a listed link keeps of its meeting: what the archive's manifest records.
MEETING_FIELDS = ("id", "date", "body", "title", "source", "status")


def settings_table(table: dict) -> bool:
    """Whether a table is a reader's settings (it names an address, a start or a cap), not a mapping of names (a
    reader's aliases or bodies), which no setting is added to."""
    return any(k.endswith("url") or k in SINCE_KEYS or k in CAP_KEYS for k in table)


def open_window(config: dict, since: str) -> dict:
    """The config with every meeting reader's window opened back to since, in the reader tables (READER_TABLES):
    each SINCE_KEYS setting later than since set to it (a date stays a date), and each of CAP_KEYS set to CAP in each
    reader's settings, set by the town or not. Every other table is left as it is."""
    opened = copy.deepcopy(config)
    start = date.fromisoformat(since)

    def walk(table: dict, settings: bool) -> None:
        if settings:
            table.update({key: CAP for key in CAP_KEYS})
        for key, value in table.items():
            if isinstance(value, dict):
                walk(value, settings_table(value))
            elif isinstance(value, list):
                # A list's items (a source's listings) keep their own settings: only those they set are lifted.
                for item in value:
                    if isinstance(item, dict):
                        walk(item, False)
                        item.update({key: CAP for key in CAP_KEYS if key in item})
            elif key in SINCE_KEYS and isinstance(value, (str, date)) and str(value)[:10] > since:
                table[key] = start if isinstance(value, date) and not isinstance(value, datetime) else since

    for name in READER_TABLES:
        if isinstance(opened.get(name), dict):
            walk(opened[name], True)
            # A reader that adds what it read to its store only at its run's end, read holding a vendor's turn (its
            # step stopped after TURN_STEP_SECONDS, saving nothing, since it holds nothing yet), has its caps set to
            # what fits a turn instead (Reader.turn_caps): the step ends within it and saves what it read, and the
            # pass's kept store carries those meetings to the next pass, which goes on from them.
            caps = getattr(reader_of_table(name), "turn_caps", None)
            if caps:
                opened[name].update(caps)
    return opened


def reader_of_table(table: str):
    """The Reader (pipeline/meeting_reader.py) of the meeting source whose table this is, or None."""
    found = next((s for s in meeting_sources.SOURCES if s.table == table), None)
    return getattr(importlib.import_module(found.module), "READER", None) if found and found.module else None


def reader_of_step(source: update.Source):
    """The Reader of the meeting source a step of the pass runs, or None (the city's listings, the Archive Center)."""
    module = source.args[1] if source.args[:1] == ("step",) else source.module
    found = next((s for s in meeting_sources.SOURCES if s.module == module), None)
    return getattr(importlib.import_module(module), "READER", None) if found else None


def open_constants(since: str, today: date) -> None:
    """Open the module constants in WINDOWS for this process: a step's runner calls it before the reader's main."""
    days = (today - date.fromisoformat(since)).days + 31
    for module, name, what in WINDOWS:
        found = importlib.import_module(module)
        if not hasattr(found, name):
            raise SystemExit(f"{module} has no {name}: archive_listing.WINDOWS needs updating.")
        setattr(found, name, max(getattr(found, name), days if what == "days" else PAGES))


def sources(config: dict) -> list[update.Source]:
    """The town's meeting readers, as the daily update runs them in a dry run, each run by this module's step."""
    found = []
    for source in update.SOURCES:
        if source.group != "meetings" or not source.dry_run:
            continue
        if source.tables() and not any(t in config for t in source.tables()):
            continue
        if source.table == "laserfiche_meetings" and config["laserfiche_meetings"].get("download", True) is False:
            # Its documents are linked only (pipeline/document_archive.py linked_only): none would be archived.
            continue
        found.append(update.Source(source.name, __name__, "meetings", args=("step", source.module, *source.args),
                                   secrets=source.secrets, table=source.table, dry_run=True))
    return found


def step_vendor(source: update.Source) -> str | None:
    """The gate's name for the vendor a step's reader names (Reader.vendor), or None for a reader without one (the
    city's listings, read from the town's own hosts)."""
    module = source.args[1] if source.args[:1] == ("step",) else source.module
    found = next((s for s in meeting_sources.SOURCES if s.module == module), None)
    if not found:
        return None
    vendor = getattr(importlib.import_module(module), "READER", None)
    return gate_slug(vendor.vendor) if vendor is not None and getattr(vendor, "vendor", None) else None


def step_hosts(source: update.Source, config: dict) -> set[str]:
    """The hosts a reader without a vendor of its own is set to read, as the gate names them: those of every web
    address (a string starting http:// or https://) in its config tables (the city's listings' calendars and pages).
    Its requests are known by their hosts (pipeline/http.py vendor_of), so only these can be held back. A host the
    config gives otherwise (a bare server name, a platform's client name a reader builds an address from) isn't
    found."""
    found: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and value.startswith(("http://", "https://")):
            host = urlsplit(value).hostname
            if host:
                found.add(gate_slug(host))

    for table in source.tables():
        walk(config.get(table))
    return found


def scratch_copy(config_dir: Path, data_dir: Path, into: Path) -> Path:
    """The town's config and data copied for the pass, as a town folder of their own, its meetings folder empty but
    for identities.json (which meetings are the same, so a meeting keeps its id). Links are copied as what they point
    to, so no write in the copy reaches the town's own files."""
    copied = into / "town"
    shutil.copytree(config_dir, copied / "config")
    meetings = meetings_dir(data_dir)

    def ignore(folder: str, names: list[str]) -> list[str]:
        if Path(folder) == meetings:
            return [n for n in names if n != "identities.json"]
        return []

    shutil.copytree(data_dir, copied / "data", ignore=ignore)
    meetings_dir(copied / "data").mkdir(parents=True, exist_ok=True)
    # A reader's blocks (a portal it holds off asking, its *_blocked) go with it; nothing else of its status does,
    # since the rest (how far it read) would keep it from reading back.
    for path in meetings.glob("*status.json"):
        try:
            status = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        blocked = {k: v for k, v in status.items() if k.endswith("_blocked")} if isinstance(status, dict) else {}
        if blocked:
            (meetings_dir(copied / "data") / path.name).write_text(json.dumps(blocked), encoding="utf-8")
    return copied


def written_statuses(folder: Path, before: dict[str, float]) -> dict[str, dict]:
    """The status files a step's readers wrote (any written since before, their times), by name."""
    found = {}
    for path in folder.glob("*status.json"):
        if before.get(path.name) == path.stat().st_mtime:
            continue
        try:
            status = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(status, dict):
            found[path.name] = status
    return found


def left_more(statuses: dict[str, dict]) -> bool:
    """Whether a capped reader's run left meetings waiting for its caps (Waiting's meetings_waiting): pages not read
    to place them, or documents not saved. A page that failed isn't waiting: its reader tries it on its own terms."""
    return any((status.get("meetings_waiting") or 0) > 0 for status in statuses.values())


def carried_notes(reader, statuses: dict[str, dict]) -> dict[str, dict]:
    """The fields of a reader's status (Reader.carried) the pass carries to the next, by status file."""
    keys = getattr(reader, "carried", ()) or ()
    return {name: {k: status[k] for k in keys if k in status} for name, status in statuses.items()
            if any(k in status for k in keys)}


def store_notes(reader, statuses: dict[str, dict]) -> dict[str, dict]:
    """The fields of a reader's status that describe the store it read into (Reader.carried_with_store), by status
    file: kept with the scratch store (kept_file()), never with the step."""
    keys = getattr(reader, "carried_with_store", ()) or ()
    return {name: {k: status[k] for k in keys if k in status} for name, status in statuses.items()
            if any(k in status for k in keys)}


def notes_for(reader, notes: dict) -> dict[str, dict]:
    """Of the notes kept with the store (store_notes(), by status file), the reader's own fields."""
    keys = set(getattr(reader, "carried_with_store", ()) or ())
    return {name: {k: v for k, v in found.items() if k in keys} for name, found in (notes or {}).items()
            if isinstance(found, dict) and keys & set(found)}


def put_carried(folder: Path, carried: dict) -> None:
    """An earlier pass's carried notes written into the scratch copy's status files, beside what's there (a reader's
    blocks): the reader's run reads them as its last status."""
    for name, notes in (carried or {}).items():
        if not isinstance(notes, dict) or "/" in name or not name.endswith("status.json"):
            continue
        path = folder / name
        try:
            status = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            status = {}
        path.write_text(json.dumps({**(status if isinstance(status, dict) else {}), **notes}), encoding="utf-8")


def status_errors(folder: Path, before: dict[str, float]) -> list[str]:
    """The errors a step's readers kept in the status files they wrote (any written since before, their times): mostly
    one item's (a past meeting's page gone, a link that failed), which the daily run prints and goes on from, so the
    pass keeps them with the step as warnings, not as its failure."""
    found = []
    for path in sorted(folder.glob("*status.json")):
        if before.get(path.name) == path.stat().st_mtime:
            continue
        try:
            errors = json.loads(path.read_text(encoding="utf-8")).get("errors")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(errors, dict):
            errors = [f"{k}: {v}" for k, v in errors.items()]
        found += [str(e) for e in errors or [] if e]
    return found


def doc_url(doc: dict) -> str | None:
    return doc.get("source_url") or doc.get("url")


def links(listed: dict, store: dict, since: str, today: str) -> list[dict]:
    """The documents the pass listed that the town's data doesn't hold or link: for each past meeting from since on,
    not cancelled, each kind it has a document of (one a kind, the latest), unless the town's data holds or links
    that meeting's document of the kind, or holds or links the same address for another meeting. Each is {"key",
    "kind", "url", "meeting"}, as pipeline/document_archive.py's wanted()."""
    return still_wanted(listed_links(listed), store, since, today)


def listed_links(listed: dict) -> list[dict]:
    """Each kind of document each meeting the pass listed has (one a kind, the latest), wanted or not (links()). One
    its reader made from a web page's text (converted_from "html": an agenda typed into a meeting's notice, a page
    posted as a document) is marked "page": its address is a page, not a file, and the archive downloads it only
    where it reads such pages itself (pipeline/document_archive.py's made_from_page())."""
    found = []
    for meeting in listed.values():
        for kind, field, link in KINDS:
            docs = [d for d in meeting.get(field) or [] if doc_url(d)]
            # A packet that's the meeting's agenda isn't listed again (packets.wanted_url()).
            url = (doc_url(docs[-1]) if docs else packets.wanted_url(meeting) if kind == "packet"
                   else meeting.get(link))
            if url:
                found.append({"key": f"{meeting['id']}|{kind}|{url}", "kind": kind, "url": url,
                              "meeting": {k: meeting.get(k) for k in MEETING_FIELDS if meeting.get(k) is not None},
                              # Its start, to tell a board's meetings of a day apart (portal_copies()).
                              **({"start_time": meeting["start_time"]} if meeting.get("start_time") else {}),
                              **({"page": True} if docs and docs[-1].get("converted_from") == "html" else {})})
    return found


# The sources that are a state's portal (Rhode Island's Open Meetings portal): every public body files its documents
# there, and many post the same ones on the town's own listings too.
STATE_PORTALS = frozenset(s.source for s in meeting_sources.SOURCES if s.state_portal)


def portal_copies(wanted: list[dict], store: dict, counts: Callable[[dict], bool],
                  archived: Callable[[dict], bool] = lambda w: False, town: str = "") -> set[str]:
    """The keys of the wanted links (pipeline/document_archive.py's, the town's and the listing's) that are a state
    portal's copy of a document the town's own listings give: the portal and the town's own platform are separate
    sources, but where both have a meeting's agenda or minutes, the town's is the one archived, and the portal's
    fills only what the town's lack.

    The town's documents of a board (compared as pipeline/identity.py compares boards, the town's name in front aside:
    Bristol's "Bristol Town Council" is the portal's "Town Council"; a regional body naming the town later isn't the
    town's own board of that name), day and kind are those of its
    meetings from other sources, not cancelled, held in its data or wanted and counted (counts(): archived, or still
    to be downloaded, not linked only or given up). The portal's links of the same board, day and kind, not yet
    archived (archived()), are paired with them one for one: first those with the same start time; then, where one
    side gives no time, only where the pairing can't be wrong: one portal link left, and a town document left for
    it. Where it's ambiguous (a town agenda with no time, and the board's work session and regular meeting on the
    portal), every portal link is kept: a document twice is better than one lost. Links kept in listing.json are
    never dropped for this: a copy left out tonight is wanted again if the town's own document is given up."""
    portal: dict[tuple, list[dict]] = {}
    for item in wanted:
        if (item.get("meeting") or {}).get("source") in STATE_PORTALS and not archived(item):
            portal.setdefault(day_board_kind(item["meeting"], item["kind"], town), []).append(item)
    if not portal:
        return set()
    own: dict[tuple, list[str | None]] = {}
    for meeting in store.values():
        if meeting.get("source") in STATE_PORTALS or meeting.get("status") == "cancelled":
            continue
        for kind, field, _ in KINDS:
            if meeting.get(field):
                own.setdefault(day_board_kind(meeting, kind, town), []).append(meeting.get("start_time"))
    fields = {k: f for k, f, _ in KINDS}
    for item in wanted:
        meeting = item.get("meeting") or {}
        if meeting.get("source") in STATE_PORTALS or meeting.get("status") == "cancelled" or not counts(item):
            continue
        record = store.get(meeting.get("id")) or {}
        if record.get(fields.get(item["kind"], "")):
            continue  # its held document is counted above
        own.setdefault(day_board_kind(meeting, item["kind"], town), []).append(
            item.get("start_time") or meeting.get("start_time") or record.get("start_time"))
    copies = set()
    for key, items in portal.items():
        starts = list(own.get(key) or [])
        left = []
        for item in sorted(items, key=lambda w: w["key"]):
            start = item.get("start_time") or (store.get(item["meeting"].get("id")) or {}).get("start_time")
            if start and start in starts:
                starts.remove(start)
                copies.add(item["key"])
            else:
                left.append((item, start))
        if len(left) == 1 and starts:
            item, start = left[0]
            if not start or any(not s for s in starts):
                copies.add(item["key"])
    return copies


def day_board_kind(meeting: dict, kind: str, town: str = "") -> tuple[str, str, str]:
    return meeting.get("date") or "", identity.board_key(meeting.get("body") or "", town), kind


def still_wanted(found: list[dict], store: dict, since: str, today: str) -> list[dict]:
    """The listed links (links()) still wanted, newest meeting first: from since to yesterday, not cancelled, and not
    held or linked by the town's data, by address or by meeting and kind (its readers may since have read back that
    far, or link the same document under another address)."""
    held = {doc_url(d) for m in store.values() for _, field, _ in KINDS for d in m.get(field) or []} - {None}
    linked = {m.get(link) for m in store.values() for _, _, link in KINDS} - {None}
    kinds = {kind: (field, link) for kind, field, link in KINDS}
    kept = []
    for item in found:
        meeting = item.get("meeting") or {}
        if not since <= (meeting.get("date") or "") < today or meeting.get("status") == "cancelled":
            continue
        if item.get("url") in held or item.get("url") in linked or item.get("kind") not in kinds:
            continue
        own = store.get(meeting.get("id")) or {}
        field, link = kinds[item["kind"]]
        if own.get(field) or own.get(link):
            continue
        kept.append(item)
    kept.sort(key=lambda w: (w["meeting"]["date"], w["meeting"]["id"], w["kind"]), reverse=True)
    return kept


def step_version(name: str, config: dict | None) -> int:
    """The listing version of the step named name in the town's config (STEP_VERSIONS): 1 unless its reader has
    changed since, for a table the config has."""
    return max((v for (step, table), v in STEP_VERSIONS.items() if step == name and table in (config or {})), default=1)


def ran_days_ago(step: dict, now: datetime, days: float) -> bool:
    """Whether the step ran days or more before now: True for a step with no time it ran that can be read."""
    try:
        return now - datetime.fromisoformat(step["at"]) >= timedelta(days=days)
    except (KeyError, TypeError, ValueError):
        return True


def step_due(step: dict | None, now: datetime, version: int = 1, relist_days: int | None = None) -> bool:
    """Whether a step of the pass is to run: never run, run at an earlier version than its reader's now (version,
    step_version()), stopped for time or with the run (it runs again the next night, going on from what it read,
    unless MAX_TIMEOUTS nights running listed nothing new), ended with more to read (a reader capped to its turn),
    failed RETRY_HOURS or more ago, for its first QUICK_RETRIES failures in a row, else RELIST_DAYS or more ago (a host
    that refused it isn't asked nightly), or, with relist_days (a town with no daily run of its own), ended ok
    relist_days or more ago (less RELIST_SLACK_HOURS; relist_days 0: every step that ended ok). A failed step from before failures were counted counts as a first failure."""
    if not step:
        return True
    if step.get("ok"):
        ran = step.get("version", 1)
        if not isinstance(ran, int) or ran < version:
            return True
        return relist_days is not None and ran_days_ago(step, now, relist_days - RELIST_SLACK_HOURS / 24)
    if step.get("not_run") or step.get("stopped") or step.get("more") or (step.get("timed_out")
                                                      and step.get("timeouts", 1) < MAX_TIMEOUTS):
        return True
    failures = step.get("failures", 1)
    soon = (not step.get("timed_out") and not step.get("got_nowhere") and isinstance(failures, int)
            and failures <= QUICK_RETRIES)
    return ran_days_ago(step, now, RETRY_HOURS / 24 if soon else RELIST_DAYS)


def due_steps(steps: dict, names: list[str], now: datetime, config: dict | None,
              relist_days: int | None = None) -> set[str]:
    """The names of the steps to run tonight: each that's due (step_due), less one whose needed step (NEEDS) last
    failed and isn't due itself (it waits out that step's RELIST_DAYS or its weekly retries rather than bringing it
    back every night), with the needed step of each that's left."""
    found = {n for n in names if step_due(steps.get(n), now, step_version(n, config), relist_days)}
    for name in list(found):
        needed = NEEDS.get(name)
        if needed and needed not in found and steps.get(needed) and not steps[needed].get("ok"):
            found.discard(name)
    return found | {NEEDS[n] for n in found if n in NEEDS}


def due(listing: dict | None, since: str, now: datetime, config: dict | None = None,
        relist_days: int | None = None) -> bool:
    """Whether the town's listings should be read now: never read back to since (or read from later than it), or a
    step of the town's is due (step_due, with relist_days), a reader added since the last pass included."""
    if not listing or str(listing.get("listed_from") or "9999") > since:
        return True
    steps = listing.get("steps") or {}
    if not isinstance(steps, dict):
        return True
    names = [s.name for s in sources(config)] if config is not None else list(steps)
    return bool(due_steps(steps, names, now, config, relist_days))


def refresh(listing: dict | None, config: dict) -> dict | None:
    """The listing as the town's readers stand now, when that differs from it, else None: its steps for readers no
    longer in the town's config dropped, and complete worked out again from the rest, as list_documents() gives them.
    A pass that isn't due (due()) leaves the listing as the last pass wrote it, so a reader taken out of the config
    after it failed would keep complete false until the next pass, which may be weeks off or never."""
    if not listing or not isinstance(listing.get("steps"), dict):
        return None
    names = [s.name for s in sources(config)]
    steps = {n: listing["steps"][n] for n in names if n in listing["steps"]}
    complete = all((steps.get(n) or {}).get("ok") for n in names)
    if steps == listing["steps"] and complete == listing.get("complete"):
        return None
    return {**listing, "steps": steps, "complete": complete}


def turns(gate, names: list[str], why: list | None = None) -> list[str] | None:
    """Each named vendor's (or host's) turn at the gate, taken for a listing step: the names held, [] without a
    gate, or None if one had no turn free (or its gate failed), with those taken before it let go, and the
    FetchError's kind added to why. A name the gate doesn't limit (VendorGate.limits()) takes none."""
    if gate is None:
        return []
    taken = []
    for name in filter(gate.limits, names):
        try:
            gate.enter(name)
        except FetchError as e:
            for held in [*taken, name]:
                gate.release(held)
            if why is not None:
                why.append(e.kind)
            return None
        taken.append(name)
    return taken


def list_documents(town: str, config_dir: Path, data_dir: Path, config: dict, store: dict, since: str,
                   now: datetime, earlier: dict | None = None, timeout: float | None = None,
                   skip_vendors: tuple[str, ...] = (), held: dict | None = None,
                   run_step=update.run_step, kept: dict | str | None = None, keep=None, gate=None,
                   relist_days: int | None = None, write=None, kept_notes: dict | None = None) -> dict:
    """Run the town's meeting readers that are due (step_due) on a scratch copy with their windows opened back to
    since, and give the listing, the earlier pass's (earlier) carried on: {"format", "version", "town",
    "listed_from", "listed_at", "complete", "steps", "links"}. Its steps are carried from a pass from the same since;
    its links from any. The scratch copy's store starts as kept (the store the last pass left, kept_meetings()), and
    is given to keep after each step that ran, to start the next pass from, and the listing as it then stands to
    write; kept UNREADABLE starts it empty and keeps nothing. kept_notes (kept_listing()'s) are the readers' notes
    on that store (Reader.carried_with_store), put in their status files before they run, and given to keep with the
    store, keep(meetings, notes), so they're carried only with the store they describe. Stopped (SystemExit, the run's SIGTERM), the step
    running is recorded as stopped, due the next night, and both are given once more before the stop goes on.
    relist_days is step_due()'s. A step's links are kept from the pass that
    ran it; a reader whose vendor is held back (skip_vendors) waits, and the hosts in held (pipeline/
    browser_checks.py) aren't asked. timeout is the whole pass's, in seconds, shared among the steps as they go: a
    step out of time is asked to stop STOP_GRACE seconds before its share is up, to save what it read. gate (the
    archive's vendor gate, pipeline/http.py's VendorGate): a step runs holding its vendor's turn (or, for a reader
    named by its hosts, each host's), taken before it and let go after it (turns()); one with no turn free isn't run
    tonight."""
    today = now.date().isoformat()
    stamp = now.isoformat(timespec="seconds")
    carried = (bool(earlier) and isinstance(earlier.get("steps"), dict) and isinstance(earlier.get("links"), list))
    same = carried and str(earlier.get("listed_from")) == since
    steps = dict(earlier["steps"]) if same else {}
    found = {w["key"]: w for w in earlier["links"] if isinstance(w, dict) and "key" in w} if carried else {}
    started = datetime.now().timestamp()  # noqa: DTZ005 (a duration: no day of any town's)
    ran = False
    running = None
    names = [s.name for s in sources(config)]
    if kept == UNREADABLE:
        kept, keep = None, None
    # Notes on a store go only with it: none without one (dropped, stale, unread, or never kept).
    notes = ({n: dict(v) for n, v in kept_notes.items() if isinstance(v, dict)}
             if isinstance(kept, dict) and isinstance(kept_notes, dict) else {})

    def listing_now() -> dict:
        return {"format": FORMAT, "version": VERSION, "town": config.get("slug", town), "listed_from": since,
                "listed_at": stamp, "complete": all((steps.get(n) or {}).get("ok") for n in names),
                "steps": {n: steps[n] for n in names if n in steps},
                "links": still_wanted(list(found.values()), store, since, today)}

    def save(scratch: Path) -> None:
        # The scratch store first: a listing whose step is recorded ok goes on from it the next time. A listing that
        # can't be written partway is a warning: the pass goes on, and is written whole at its end.
        if keep is not None:
            keep(load_store(scratch / "data"), notes)
        if write is not None:
            try:
                write(listing_now())
            except FetchError as e:
                print(f"::warning::{config.get('slug', town)}: the listing couldn't be written as it went: {e}",
                      flush=True)

    with tempfile.TemporaryDirectory() as folder:
        scratch = scratch_copy(config_dir, data_dir, Path(folder))
        if kept:
            data_format.save("meetings", meetings_dir(scratch / "data") / "meetings.json", kept)
        env = {**update.dry_run_env(config_dir.parent, scratch), LISTING_ENV: since}
        readers = sources(config)
        # The minutes linked from the city's listings are read against the meetings those listings give.
        due_names = due_steps(steps, [s.name for s in readers], now, config, relist_days)
        try:
            for source in readers:
                if source.name not in due_names:
                    continue
                vendor = step_vendor(source)
                earlier_step = steps.get(source.name) or {}
                # What an earlier pass's run of the step set aside (Reader.carried), kept on whatever this one does.
                carried = {"carried": earlier_step["carried"]} if earlier_step.get("carried") else {}
                failed_before = earlier_step.get("failures")
                failed_before = failed_before if isinstance(failed_before, int) and failed_before > 0 else 0
                kept_failures = {"failures": failed_before} if failed_before else {}
                counted = {**({"timeouts": earlier_step["timeouts"]} if earlier_step.get("timeouts") else {}),
                           **kept_failures, **carried}
                if skip_vendors and (vendor in skip_vendors
                                     or vendor is None and step_hosts(source, config) & set(skip_vendors)):
                    # A reader named by its hosts (the city's listings) waits when one of the hosts it's set to read
                    # is held back; a vendor held back elsewhere doesn't hold it up.
                    steps[source.name] = {"ok": False, "not_run": True, "at": stamp, **counted,
                                          "error": f"not run: {vendor or 'a vendor'} is held back tonight"}
                    continue
                if (needed := NEEDS.get(source.name)) and not (steps.get(needed) or {}).get("ok"):
                    why = "wasn't run" if (steps.get(needed) or {}).get("not_run") else "failed"
                    steps[source.name] = {"ok": False, "not_run": True, "at": stamp, **kept_failures, **carried,
                                          "error": f"not run: {needed} {why}"}
                    continue
                # The step's turns first: a wait for one is the pass's time too.
                why = []
                if (taken := turns(gate, [vendor] if vendor else sorted(step_hosts(source, config)), why)) is None:
                    # Put off for a turn: due the next pass (turn_wait: the run says so, and waits its turn longer).
                    # A gate that failed isn't a busy vendor: due the next pass, but no reason to come back sooner.
                    failed = GATE_ERROR_KIND in why
                    steps[source.name] = {"ok": False, "not_run": True, **({} if failed else {"turn_wait": True}),
                                          "at": stamp, **counted,
                                          "error": f"not run: the vendor gate failed at {vendor or 'its hosts'}"
                                          if failed else f"not run: no turn free at {vendor or 'its hosts'} tonight"}
                    continue
                try:
                    left = None if timeout is None else timeout - (datetime.now().timestamp() - started)  # noqa: DTZ005 (a duration)
                    if left is not None and left < MIN_STEP_SECONDS:
                        steps[source.name] = {"ok": False, "not_run": True, "at": stamp, **counted,
                                              "error": "not run: the pass's time was up"}
                        continue
                    # A step holding a vendor's turn runs at most TURN_STEP_SECONDS, so another run waiting for it
                    # (a town's daily step) isn't held up for long; a step stopped for that goes on the next night,
                    # and the stop doesn't count towards MAX_TIMEOUTS.
                    capped = bool(taken) and (left is None or left > TURN_STEP_SECONDS)
                    left = TURN_STEP_SECONDS if capped else left
                    folder_now = meetings_dir(scratch / "data")
                    put_carried(folder_now, earlier_step.get("carried"))
                    put_carried(folder_now, notes_for(reader_of_step(source), notes))
                    before = {p.name: p.stat().st_mtime for p in folder_now.glob("*status.json")}
                    store_before = load_store(scratch / "data")
                    listed_before = {w["key"] for w in listed_links(store_before)}
                    # Asked to stop STOP_GRACE before its share is up, to save what it read within it.
                    running = (source.name, counted)
                    result = run_step(source, town, None if left is None else max(left - STOP_GRACE, 1.0), env,
                                      held or None, grace=STOP_GRACE)
                finally:
                    for name in taken:
                        gate.release(name)
                ran = True
                error = result.get("error") if not result.get("ok") else None
                warnings = status_errors(folder_now, before)
                timed_out = "stopped after" in str(error or "")
                listed = load_store(scratch / "data")
                new = len({w["key"] for w in listed_links(listed)} - listed_before)
                # A night stopped for time that listed nothing new counts towards MAX_TIMEOUTS; one that did starts
                # over.
                timeouts = (0 if new else earlier_step.get("timeouts", 0) + (not capped)) if timed_out else 0
                if timed_out:
                    error = f"{error}; went on from what it had read" + (f", listing {new} documents more" if new
                                                                        else ", listing nothing more")
                    if timeouts >= MAX_TIMEOUTS:
                        error = f"{error}; {timeouts} nights running, so tried weekly from now"
                reader = reader_of_step(source)
                statuses = written_statuses(folder_now, before)
                carried = carried_notes(reader, statuses) or earlier_step.get("carried")
                for name, found_notes in store_notes(reader, statuses).items():
                    notes[name] = {**notes.get(name, {}), **found_notes}
                # A reader capped to its turn (Reader.turn_caps) that left meetings waiting for its caps ends with more
                # to read: not done, so the next pass runs it again, if this one got somewhere (a meeting placed, a
                # document listed). One that got nowhere fails, and is tried after RELIST_DAYS, not every pass.
                capped_out = error is None and bool(getattr(reader, "turn_caps", None)) and left_more(statuses)
                # Somewhere: a document listed, a page read, or what it set aside changed (a page that failed counted
                # towards its tries, a meeting found another body's). With no kept store each pass starts over, so
                # none is.
                progressed = kept != UNREADABLE and (
                    bool(new) or any((s.get("pages_read") or 0) > 0 for s in statuses.values())
                    or carried_notes(reader, statuses) != (earlier_step.get("carried") or {}))
                if capped_out:
                    error = ("read what fits its turn; more to read, on the next pass" if progressed
                             else "read what fits its turn, and got no further: tried again later")
                version = step_version(source.name, config)
                # A failure (not a stop for time, not a turn that got nowhere): counted, with those in a row before
                # it, so its first QUICK_RETRIES are tried again soon (step_due).
                failed = error is not None and not timed_out and not capped_out
                failures = failed_before + 1 if failed else 0
                for item in links(listed, store, since, today):
                    found.setdefault(item["key"], item)
                steps[source.name] = {"ok": error is None, "at": stamp, **({"version": version} if version > 1 else {}),
                                      **({"error": error} if error else {}),
                                      **({"more": True} if (capped_out and progressed) or (timed_out and new) else {}),
                                      **({"got_nowhere": True} if capped_out and not progressed else {}),
                                      **({"failures": failures} if failures else {}),
                                      **({"carried": carried} if carried else {}),
                                      **({"timed_out": True, "timeouts": timeouts, "listed": new} if timed_out else {}),
                                      **({"warnings": len(warnings), "first_warnings": warnings[:3]} if warnings else {})}
                running = None
                # Kept as it goes: a run stopped later (a Spot instance taken back) keeps this step's work.
                save(scratch)
        except SystemExit:
            # The run stopped (pipeline/document_archive.py's SIGTERM). The step running was given its grace to save
            # what it read (update.run_alone): it goes on from there the next night, as one stopped for time does,
            # and what the steps before it found is kept as it was.
            if running is not None:
                name, counted = running
                steps[name] = {"ok": False, "stopped": True, "at": stamp, **counted,
                               "error": "stopped with the run; goes on from what it had read"}
                ran = True
                # Its notes on the store, if it wrote its status in its grace, go with the store it saved.
                try:
                    for note_name, found_notes in store_notes(reader_of_step(source),
                                                              written_statuses(folder_now, before)).items():
                        notes[note_name] = {**notes.get(note_name, {}), **found_notes}
                except Exception as e:  # the stop goes on: the older notes are kept, which reads more, not less
                    print(f"::warning::The stopped step's notes couldn't be read: {type(e).__name__}: {e}", flush=True)
            if ran:
                try:
                    for item in links(load_store(scratch / "data"), store, since, today):
                        found.setdefault(item["key"], item)
                    save(scratch)
                except Exception as e:  # the stop goes on: the next pass reads again what wasn't kept
                    print(f"::warning::The listing couldn't be kept as the run stopped: {type(e).__name__}: {e}",
                          flush=True)
            raise
    return listing_now()


def kept_file(meetings: dict, town: str, now: datetime, notes: dict | None = None) -> bytes:
    """The scratch copy's store as the archive keeps it (archive/listing-meetings.json.gz): gzipped JSON, with its
    readers' notes on it (Reader.carried_with_store, by status file), if any."""
    body = {"format": KEPT_FORMAT, "version": KEPT_VERSION, "town": town,
            "saved_at": now.isoformat(timespec="seconds"), "meetings": meetings, **({"notes": notes} if notes else {})}
    return gzip.compress(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), mtime=0)


def kept_meetings(content: bytes | None, now: datetime | None = None) -> dict | None:
    """The store a kept file holds (kept_file()), or None for none, one saved KEPT_DAYS or more before now, or a file
    this code can't read: the pass then starts from an empty store, and its readers read from the start."""
    return kept_listing(content, now)[0]


def kept_listing(content: bytes | None, now: datetime | None = None) -> tuple[dict | None, dict]:
    """The store a kept file holds and its readers' notes on it (kept_file()): (None, {}) wherever kept_meetings()
    gives None, so notes are never had without their store; a file without notes gives {}."""
    if not content:
        return None, {}
    try:
        found = json.loads(gzip.decompress(content))
    except (OSError, EOFError, ValueError) as e:
        print(f"::warning::The archive's kept listing store can't be read ({e}): the town's listings are read from "
              "the start.")
        return None, {}
    if not (isinstance(found, dict) and found.get("format") == KEPT_FORMAT and found.get("version") == KEPT_VERSION
            and isinstance(found.get("meetings"), dict)):
        return None, {}
    try:
        if now is not None and now - datetime.fromisoformat(found["saved_at"]) >= timedelta(days=KEPT_DAYS):
            return None, {}
    except (KeyError, TypeError, ValueError):
        return None, {}
    notes = found.get("notes")
    return found["meetings"], notes if isinstance(notes, dict) else {}


class Stopped(BaseException):
    """A listing step asked to stop (SIGTERM): not an Exception, so no reader's handler of its own errors keeps it."""


def stop(signum, frame) -> None:
    # Once: a second ask (the run's stop reaching the process group, then the run asking the step itself) doesn't
    # interrupt the save.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise Stopped


def step_main(argv: list[str]) -> int:
    """A step of the pass: open the WINDOWS constants, then run the reader's own main with its arguments. Asked to
    stop (SIGTERM, update.run_alone's grace), it saves each store its reader loaded (pipeline/meeting_store.py
    open_stores()) as the reader holds it (save_read()), and exits."""
    import os

    since = os.environ.get(LISTING_ENV)
    if not since:
        raise SystemExit(f"{LISTING_ENV} isn't set: a listing step runs inside the archive's listing pass.")
    module, *rest = argv
    open_constants(since, date.today())  # noqa: DTZ011 (a window's width, with a month to spare)
    sys.argv = [module, *rest]
    signal.signal(signal.SIGTERM, stop)
    try:
        return importlib.import_module(module).main()
    except Stopped:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        return save_read()


def save_read() -> int:
    """Save what a stopped step's reader had read: each store it loaded, written as it holds it. Not placed
    (pipeline/identity.py), which takes longer the larger a city's store and is the scratch copy's only: each store
    is placed when its reader next saves it, as every run's is. 0 once saved, 1 if a store couldn't be."""
    saved = 0
    try:
        for folder, held_store in meeting_store.open_stores():
            data_format.save("meetings", meetings_dir(folder) / "meetings.json", held_store)
            saved += len(held_store)
    except Exception as e:  # what it read is lost, as when it's killed: the next night reads it again
        print(f"::warning::The listing step couldn't save what it had read as it stopped: {type(e).__name__}: {e}",
              flush=True)
        return 1
    print(f"Stopped for time: saved the {saved} meetings read so far, for the next night's pass to go on from.",
          flush=True)
    return 0


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "step":
        return step_main(sys.argv[2:])
    raise SystemExit("Usage: python -m pipeline.archive_listing step <module> --town <town> (run by the archive)")


if __name__ == "__main__":
    sys.exit(main())
