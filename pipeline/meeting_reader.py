"""What every reader of one meetings platform shares: its command line, and the names it couldn't place.

Each fetch_*_meetings.py module reads one platform's listing into the town's meetings store
(pipeline/meeting_store.py), and describes itself as a Reader: its config table, the vendor it reads
(pipeline/http.py vendor_client), and what its command line says. main() does the rest, the same
for every platform: read the town's config, skip a town without the table, make the client, run, print the
run's status, warn about what it couldn't place (new_names()) and its errors, and fail the step when the
platform can't be read, when one of its listings answers short (pipeline/listing_guard.py), or when it still lists meetings but its documents have stopped coming
(pipeline/documents_missing.py quiet_stretch(), judged from the store once the run is done: the status's
documents_missing, the step's own kind of error), or, for a reader that keeps its failed downloads (the status's
failed_files, pipeline/revize.py Tries), when its files have stopped downloading (documents_missing.
downloads_failing(): the status's downloads_failing, its own kind of error too).

A run with errors keeps the day its runs started having them, one after another, in its status (errors_since): the
network's daily alert reads it from the run record (pipeline/document_gaps.py, pipeline/alerts.py) and asks a
person to look at a reader that has had errors on every run for a week.

Usage, for any reader:
    python -m pipeline.fetch_<platform>_meetings [--town gloucester] [--data data]
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import documents_missing, listing_guard, meeting_sources, revize
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.files import save_json
from pipeline.http import DOCUMENTS_MISSING, DOWNLOADS_FAILING, FetchError, HostLimiter, note_failed_source, vendor_client
from pipeline.meeting_store import load_store, meetings_dir, save_store


@dataclass(frozen=True)
class Reader:
    """A reader of one meetings platform, as its command line runs it."""
    table: str  # its table in the town's config ([boardbook_meetings])
    vendor: str | None  # the service it reads (vendor_client)
    unreadable: str  # what couldn't be read, when the run fails ("The district's BoardBook page")
    delay: float = 3.0  # between requests to a host, unless the table sets request_delay
    timeout: float = 30.0
    paced_by_table: bool = True  # whether the table's request_delay, if any, sets the delay
    shared_pace: bool = False  # the delay kept across processes on the machine (HostLimiter)
    hidden: tuple[str, ...] = ()  # status fields too long to print
    # A warning for each of the run's new names it couldn't place: (status field, message with {name!r}).
    unplaced: tuple[str, str] | None = None
    # Further warnings from the run's status, printed before its errors.
    warnings: Callable[[dict], Iterable[str]] = lambda status: ()
    # The run's errors printed as warnings.
    errors: Callable[[dict], Iterable[str]] = lambda status: status["errors"]
    # Why the run failed, from the error that stopped it.
    failure: Callable[[FetchError], str] | None = None
    # Checks once the run is printed: the step's exit status (0, or 1 to fail it).
    checks: Callable[[dict, dict], int] = lambda config, status: 0
    # Whether its own run judges whether its documents have gone missing, from its listing as it reads it
    # (pipeline/fetch_meetingdocs_meetings.py), in place of the store's judgement after the run (quiet()).
    judges_documents: bool = False
    # For a reader that adds what it read to its store only at its run's end, and is read holding a vendor's turn
    # (pipeline/archive_listing.py): the caps the archive's listing pass gives it, sized to fit a turn, in place of
    # lifting them; and the status fields that pass carries from one pass to the next (what it ruled out: a scratch
    # copy starts with no status), so a pass doesn't spend its turn reading again what an earlier one set aside.
    turn_caps: dict[str, int] | None = None
    carried: tuple[str, ...] = ()
    # The status fields that describe the store it read into (what it has read of its listing, the meetings it
    # listed but hasn't placed): the listing pass keeps them in its kept store's file, beside the meetings they
    # describe, so they're carried only with that store and dropped with it.
    carried_with_store: tuple[str, ...] = ()

    @property
    def status_file(self) -> str:
        """Where its runs' status is kept, under data/meetings ("boardbook_status.json")."""
        return meeting_sources.status_file(meeting_sources.source_of_table(self.table))


@dataclass
class Run:
    """One run of a reader: what it reads into, and what it knows from its last run."""
    config: dict
    client: object
    data_dir: Path
    settings: dict  # the reader's table in the town's config
    now: datetime  # in the town's time
    store: dict  # the town's meetings (pipeline/meeting_store.py), saved when the run ends
    previous: dict  # the status its last run saved
    stamp: str = field(init=False)  # now, to the second, as each record says when it changed

    def __post_init__(self):
        self.stamp = self.now.isoformat(timespec="seconds")

    @cached_property
    def storage(self):
        """The town's document storage (pipeline/documents.py), opened the first time it's asked for."""
        return open_documents(self.config, self.data_dir)

    def save_store(self) -> None:
        """Save the store now, as the run does when it ends: before a reader stops on an error it re-raises,
        keeping what it read."""
        save_store(self.data_dir, self.store, self.config)


def run(reader: Reader, read: Callable[[Run], dict], config: dict, client, data_dir: Path,
        now: datetime | None = None) -> dict:
    """A run of the reader: read(Run) reads the platform into the town's store and returns the run's status; the
    store and the status (Reader.status_file) are saved once it's done. A run that raises saves neither."""
    job = Run(config, client, data_dir, config[reader.table], now or datetime.now(ZoneInfo(config["site"]["timezone"])),
              load_store(data_dir), previous_status(data_dir, reader.status_file))
    status = read(job)
    if not reader.judges_documents and "documents_missing" not in status:
        try:
            missing = quiet(reader, job.store, job.now.date().isoformat())
        except Exception as e:  # a record it can't judge never costs the run what it read
            print(f"::warning::Couldn't judge whether {reader.table}'s documents have stopped: {e!r}")
            missing = None
        if missing:
            status["documents_missing"] = missing
    today = job.now.date().isoformat()
    if "failed_files" in status and "downloads_failing" not in status:
        try:
            failing = downloads(reader, job.store, status, today)
        except Exception as e:  # a record it can't judge never costs the run what it read
            print(f"::warning::Couldn't judge whether {reader.table}'s files have stopped downloading: {e!r}")
            failing = None
        if failing:
            status["downloads_failing"] = failing
    since = errors_since(status, job.previous, today)
    if since:
        status["errors_since"] = since
    job.save_store()
    save_json(meetings_dir(data_dir) / reader.status_file, status)
    return status


def quiet(reader: Reader, store: dict, today: str) -> dict | None:
    """Whether the reader's source still lists meetings but no longer gives their documents, by its own meetings in
    the store (documents_missing.quiet_stretch()); None for a source that only dates meetings."""
    source = meeting_sources.BY_SOURCE.get(meeting_sources.source_of_table(reader.table))
    if source is not None and not source.documents:
        return None
    name = meeting_sources.source_of_table(reader.table)
    return documents_missing.quiet_stretch([m for m in store.values() if m.get("source") == name], today,
                                           documents_missing.documented_days(store))


def downloads(reader: Reader, store: dict, status: dict, today: str) -> dict | None:
    """Whether the reader's files have stopped downloading, from the files its status gave up on and its own
    meetings in the store (documents_missing.downloads_failing())."""
    name = meeting_sources.source_of_table(reader.table)
    return documents_missing.downloads_failing(revize.given_up_files(status.get("failed_files")),
                                               [m for m in store.values() if m.get("source") == name], today)


def errors_since(status: dict, previous: dict, today: str) -> str | None:
    """The day the reader's runs started having errors, one after another, up to this one: the last run's, where it
    had errors too, else today; None for a run without."""
    if not status.get("errors"):
        return None
    kept = previous.get("errors_since")
    return kept if isinstance(kept, str) and documents_missing.DAY.fullmatch(kept) and kept <= today else today


def previous_status(data_dir: Path, status_file: str) -> dict:
    """The status the reader's last run saved (data/meetings/<status_file>), or {}: also, with a warning, for a
    file that can't be read as one. What a status keeps only saves requests (pages already read, what isn't a
    meeting, where a listing was left off), so a run without it reads more, and its own status replaces the file;
    a broken file never stops the town's meetings until someone mends it."""
    path = meetings_dir(data_dir) / status_file
    if not path.exists():
        return {}
    try:
        status = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        status = e
    if isinstance(status, dict):
        return status
    why = status if isinstance(status, Exception) else f"a JSON {type(status).__name__}"
    print(f"::warning::{path} isn't a status this reader can read ({why}); this run reads as if it were the first, "
          "and saves its own.")
    return {}


def new_names(field: str, names: Iterable[str], previous: dict) -> dict:
    """The names a run couldn't place (a board not listed in the config, a file name without a date), as the
    status keeps them: all of them under `field`, and under new_<field> those the last run didn't report, which
    the command line warns about once."""
    names = set(names)
    # A list of names, as a run saves it: anything else (a status edited by hand) is read as none.
    kept = previous.get(field)
    kept = {n for n in kept if isinstance(n, str)} if isinstance(kept, list) else set()
    return {field: sorted(names), f"new_{field}": sorted(names - kept)}


def main(reader: Reader, run: Callable[[dict, object, Path], dict], doc: str | None) -> int:
    """The reader's command line: run(config, client, data_dir) reads the platform and returns the run's status."""
    parser = argparse.ArgumentParser(description=(doc or "").splitlines()[0] if doc else None)
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, reader.table):
        return 0
    client = vendor_client(reader.vendor, config["site"]["user_agent"],
                           settings=config[reader.table] if reader.paced_by_table else None,
                           delay=reader.delay, timeout=reader.timeout,
                           **({"limiter": HostLimiter()} if reader.shared_pace else {}))
    try:
        status = run(config, client, args.data)
    except FetchError as e:
        why = reader.failure(e) if reader.failure else f"{reader.unreadable} could not be read: {e}"
        print(f"::error::{why}")
        return 1
    print(json.dumps({k: v for k, v in status.items() if k not in reader.hidden}, indent=2))
    if reader.unplaced:
        field, message = reader.unplaced
        for name in status[field]:
            print(f"::warning::{message.format(name=name)}")
    for warning in reader.warnings(status):
        print(f"::warning::{warning}")
    for error in reader.errors(status):
        print(f"::warning::{error}")
    failed = reader.checks(config, status)
    # A listing that answered short (pipeline/listing_guard.py) took none of its meetings off: the step fails.
    failed = max(failed, listing_guard.checks(reader.table, config[reader.table].get("source_name") or reader.table,
                                              status))
    name = config[reader.table].get("source_name") or reader.table
    if not reader.judges_documents and status.get("documents_missing"):
        note_failed_source(reader.table, name, kind=DOCUMENTS_MISSING)
        print(f"::error::{reader.unreadable}: {documents_missing.describe(status['documents_missing'])}")
        failed = 1
    if status.get("downloads_failing"):
        note_failed_source(reader.table, name, kind=DOWNLOADS_FAILING)
        print(f"::error::{reader.unreadable}: {documents_missing.describe_downloads(status['downloads_failing'])}")
        failed = 1
    return failed
