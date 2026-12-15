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
again when the archive's since moves earlier than listed_from; the links found are kept from pass to pass. A reader whose vendor is held back that night waits, and the hosts the
daily run holds back (pipeline/browser_checks.py) aren't asked. The archive's nightly runs download from the
listing within their limits, newest meeting first with the town's own links, as they do those. Nothing here writes
meetings.json or anything the build, the summaries or the sites read.

A town's first pass from since (no listing yet, or one from another since: pass_share) may take all its hours that
night; a later one at most SHARE, so the night's downloads have the rest. A step fails when its reader exits with an
error or meets a refusal (pipeline/update.py run_step); the errors it keeps in its status file (one past meeting's
page gone, one link that failed) are kept with the step as warnings. A step isn't started with less than
MIN_STEP_SECONDS left. The minutes step waits for the meetings step it reads against (NEEDS). A reader's blocks (the
*_blocked of its status file: a portal it holds off asking) go into the scratch copy, and nothing else of its
status, so it reads from the start. A Laserfiche reader whose documents are linked only (download = false) isn't
run: the archive wouldn't download what it lists. A reader named by its hosts (the city's listings, with no vendor of
its own) waits while one of the hosts its config tables give as web addresses is held back (step_hosts).

Its limits: a reader killed for time saves nothing, so a reader that needs more than the pass's share on its own
isn't read back; after MAX_TIMEOUTS nights it's tried weekly, and its step's error says so. A document's address
answered with a stub before it's asked (pipeline/http.py DOCUMENT_ADDRESS) is listed even if the link is dead,
costing the nightly runs its tries.
"""

from __future__ import annotations

import copy
import importlib
import json
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import meeting_sources, update
from pipeline.http import LISTING_ENV, gate_slug
from pipeline.meeting_store import load_store, meetings_dir

FORMAT, VERSION = "publick-archive-listing", 1
# The settings that start a reader's window, moved back to the archive's since where later.
SINCE_KEYS = ("since", "minutes_since", "agendas_since")
# The per-run caps a meeting reader reads from its table, lifted for the pass whether or not the town sets them (a
# reader stopped at its cap leaves the rest for a next run, which a pass doesn't have). tests/test_archive_listing.py
# checks every max_ setting the pipeline reads is here or in NOT_CAPS.
CAP_KEYS = ("max_documents_per_run", "max_pages_per_run", "max_minutes_per_run", "max_agendas_per_run",
            "max_posts_per_run", "max_details_per_run", "viewer_requests_per_run", "max_pages", "max_event_pages",
            "max_rechecks_per_run", "max_index_checks_per_run", "max_collections_per_run")
NOT_CAPS = ("max_per_run", "max_cost_per_run", "max_days", "max_age_days", "max_texts_per_run", "max_days_per_request",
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
# A step stopped for time this many nights running is tried again after RELIST_DAYS, not nightly.
MAX_TIMEOUTS = 3
# A step isn't started with less time left than this: it would only be stopped, and charged a timeout.
MIN_STEP_SECONDS = 600
# A pass with a failed step is tried again after this many days, so a host that refused it isn't asked nightly.
RELIST_DAYS = 7
# A reader's listing version, by its step's name and the config table it's read for: raised when a change to the
# reader lists documents an earlier pass couldn't, so the step runs once more in each town whose config has the table,
# its links added to those kept (step_due). Each step records the version it ran at; a step with none ran at 1.
# Fetch minutes 2: an Archive Center collection the main page cuts short is read from its own page
# (pipeline/fetch_minutes.py read_collections).
STEP_VERSIONS = {("Fetch minutes", "archive"): 2}
# The kinds of document: the manifest's kind, the meeting's saved documents, and its link (as the archive's).
KINDS = (("agenda", "agendas", "agenda_url"), ("minutes", "minutes", "minutes_url"))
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
    return opened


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
    found = []
    for meeting in listed.values():
        for kind, field, link in KINDS:
            urls = [u for u in (doc_url(d) for d in meeting.get(field) or []) if u]
            url = urls[-1] if urls else meeting.get(link)
            if url:
                found.append({"key": f"{meeting['id']}|{kind}|{url}", "kind": kind, "url": url,
                              "meeting": {k: meeting.get(k) for k in MEETING_FIELDS if meeting.get(k) is not None}})
    return still_wanted(found, store, since, today)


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


def step_due(step: dict | None, now: datetime, version: int = 1) -> bool:
    """Whether a step of the pass is to run: never run, run at an earlier version than its reader's now (version,
    step_version()), stopped for time (it runs again the next night), or failed RELIST_DAYS or more ago (a host
    that refused it isn't asked nightly)."""
    if not step:
        return True
    if step.get("ok"):
        ran = step.get("version", 1)
        return not isinstance(ran, int) or ran < version
    if step.get("not_run") or (step.get("timed_out") and step.get("timeouts", 1) < MAX_TIMEOUTS):
        return True
    try:
        return now - datetime.fromisoformat(step["at"]) >= timedelta(days=RELIST_DAYS)
    except (KeyError, TypeError, ValueError):
        return True


def pass_share(listing: dict | None, since: str) -> float:
    """The share of a town's hours tonight's pass may take: all of them for a first pass from since (no listing yet,
    or one read from another since, as when since moves earlier and every reader reads back further), else SHARE,
    so the night's downloads have the rest."""
    if not listing or str(listing.get("listed_from")) != since:
        return 1.0
    return SHARE


def due_steps(steps: dict, names: list[str], now: datetime, config: dict | None) -> set[str]:
    """The names of the steps to run tonight: each that's due (step_due), less one whose needed step (NEEDS) last
    failed and isn't due itself (it waits out that step's RELIST_DAYS or its weekly retries rather than bringing it
    back every night), with the needed step of each that's left."""
    found = {n for n in names if step_due(steps.get(n), now, step_version(n, config))}
    for name in list(found):
        needed = NEEDS.get(name)
        if needed and needed not in found and steps.get(needed) and not steps[needed].get("ok"):
            found.discard(name)
    return found | {NEEDS[n] for n in found if n in NEEDS}


def due(listing: dict | None, since: str, now: datetime, config: dict | None = None) -> bool:
    """Whether the town's listings should be read now: never read back to since (or read from later than it), or a
    step of the town's is due (step_due), a reader added since the last pass included."""
    if not listing or str(listing.get("listed_from") or "9999") > since:
        return True
    steps = listing.get("steps") or {}
    if not isinstance(steps, dict):
        return True
    names = [s.name for s in sources(config)] if config is not None else list(steps)
    return bool(due_steps(steps, names, now, config))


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


def list_documents(town: str, config_dir: Path, data_dir: Path, config: dict, store: dict, since: str,
                   now: datetime, earlier: dict | None = None, timeout: float | None = None,
                   skip_vendors: tuple[str, ...] = (), held: dict | None = None,
                   run_step=update.run_step) -> dict:
    """Run the town's meeting readers that are due (step_due) on a scratch copy with their windows opened back to
    since, and give the listing, the earlier pass's (earlier, when from the same since) carried on: {"format",
    "version", "town", "listed_from", "listed_at", "complete", "steps", "links"}. A step's links are kept from the
    pass that ran it; a reader whose vendor is held back (skip_vendors) waits, and the hosts in held (pipeline/
    browser_checks.py) aren't asked. timeout is the whole pass's, in seconds, shared among the steps as they go."""
    today = now.date().isoformat()
    stamp = now.isoformat(timespec="seconds")
    same = (bool(earlier) and str(earlier.get("listed_from")) == since and isinstance(earlier.get("steps"), dict)
            and isinstance(earlier.get("links"), list))
    steps = dict(earlier["steps"]) if same else {}
    found = {w["key"]: w for w in earlier["links"] if isinstance(w, dict) and "key" in w} if same else {}
    started = datetime.now().timestamp()  # noqa: DTZ005 (a duration: no day of any town's)
    with tempfile.TemporaryDirectory() as folder:
        scratch = scratch_copy(config_dir, data_dir, Path(folder))
        env = {**update.dry_run_env(config_dir.parent, scratch), LISTING_ENV: since}
        readers = sources(config)
        # The minutes linked from the city's listings are read against the meetings those listings give.
        due_names = due_steps(steps, [s.name for s in readers], now, config)
        for source in readers:
            if source.name not in due_names:
                continue
            vendor = step_vendor(source)
            if skip_vendors and (vendor in skip_vendors
                                 or vendor is None and step_hosts(source, config) & set(skip_vendors)):
                # A reader named by its hosts (the city's listings) waits when one of the hosts it's set to read is
                # held back; a vendor held back elsewhere doesn't hold it up.
                steps[source.name] = {"ok": False, "not_run": True, "at": stamp, **(
                    {"timeouts": steps[source.name]["timeouts"]} if (steps.get(source.name) or {}).get("timeouts")
                    else {}), "error": f"not run: {vendor or 'a vendor'} is held back tonight"}
                continue
            if (needed := NEEDS.get(source.name)) and not (steps.get(needed) or {}).get("ok"):
                steps[source.name] = {"ok": False, "not_run": True, "at": stamp, "error": f"not run: {needed} failed"}
                continue
            earlier_step = steps.get(source.name) or {}
            carried = {"timeouts": earlier_step["timeouts"]} if earlier_step.get("timeouts") else {}
            left = None if timeout is None else timeout - (datetime.now().timestamp() - started)  # noqa: DTZ005 (a duration)
            if left is not None and left < MIN_STEP_SECONDS:
                steps[source.name] = {"ok": False, "not_run": True, "at": stamp, **carried,
                                      "error": "not run: the pass's time was up"}
                continue
            folder_now = meetings_dir(scratch / "data")
            before = {p.name: p.stat().st_mtime for p in folder_now.glob("*status.json")}
            result = run_step(source, town, left, env, held or None)
            error = result.get("error") if not result.get("ok") else None
            warnings = status_errors(folder_now, before)
            timed_out = "stopped after" in str(error or "")
            timeouts = earlier_step.get("timeouts", 0) + 1 if timed_out else 0
            if timed_out and timeouts >= MAX_TIMEOUTS:
                error = f"{error}; {timeouts} nights running, so tried weekly from now"
            version = step_version(source.name, config)
            steps[source.name] = {"ok": error is None, "at": stamp, **({"version": version} if version > 1 else {}),
                                  **({"error": error} if error else {}),
                                  **({"timed_out": True, "timeouts": timeouts} if timed_out else {}),
                                  **({"warnings": len(warnings), "first_warnings": warnings[:3]} if warnings else {})}
            for item in links(load_store(scratch / "data"), store, since, today):
                found.setdefault(item["key"], item)
    kept = still_wanted(list(found.values()), store, since, today)
    names = [s.name for s in sources(config)]
    return {"format": FORMAT, "version": VERSION, "town": config.get("slug", town), "listed_from": since,
            "listed_at": stamp, "complete": all((steps.get(n) or {}).get("ok") for n in names),
            "steps": {n: steps[n] for n in names if n in steps}, "links": kept}


def step_main(argv: list[str]) -> int:
    """A step of the pass: open the WINDOWS constants, then run the reader's own main with its arguments."""
    import os

    since = os.environ.get(LISTING_ENV)
    if not since:
        raise SystemExit(f"{LISTING_ENV} isn't set: a listing step runs inside the archive's listing pass.")
    module, *rest = argv
    open_constants(since, date.today())  # noqa: DTZ011 (a window's width, with a month to spare)
    sys.argv = [module, *rest]
    return importlib.import_module(module).main()


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "step":
        return step_main(sys.argv[2:])
    raise SystemExit("Usage: python -m pipeline.archive_listing step <module> --town <town> (run by the archive)")


if __name__ == "__main__":
    sys.exit(main())
