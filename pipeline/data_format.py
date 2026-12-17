"""The layout of a town's data files, by format number, and where they're read and written by kind.

A file's format is the version of its layout. An engine knows the formats up to its own (CURRENT): it reads one
of those, upgrading an older one to its own in memory (UPGRADES), and refuses a newer one (FormatError) rather
than read a layout it doesn't know or write over it with its own. Engines of different versions write a town's
data on the same day (a release reaches towns over hours, and an engine can be rolled back), so a file a newer
engine wrote is one an older engine can meet.

The kinds, by the file each is:

    meetings     meetings/meetings.json       the meetings, by id (pipeline/meeting_store.py)
    recordings   meetings/recordings.json     the recordings, by id (pipeline/recordings.py)
    identities   meetings/identities.json     which listings are one meeting (pipeline/identity.py)
    run          run.json                     the daily run's record (pipeline/network.py)
    summary      summaries/<sha256>.json      a document's summary record (pipeline/summarize.py)

A file with no "format" key is format 1, the layout each kind had before formats were numbered, so the data
saved before needs no change. A record (identities, run, summary) carries its format as a "format" key, which
engines from before this module skip as they read the keys they know. The meetings and recordings are each a
map whose keys are its entries' ids, which an engine from before this module reads every value of as an entry: a
"format" key there would be read as a meeting. So at format 1 they carry none, and a later format, which those
engines can't read whatever it says, puts its "format" (a number, never an entry) beside its entries.

A record read here is given without its "format" key: in memory every kind is in this engine's format, and the
key is written again as the file is saved.

Each kind's own module reads and saves its file here (meeting_store.load_store() and save_store(),
recordings.load() and save(), identity.load() and save(), network's run record, summarize.Records), and every other
reader in pipeline/ reads them with load() or parse(): tests/test_data_format_readers.py fails on one that parses
such a file itself. A kind's format can't be raised above 1 until every reader and writer of it is here, those
outside pipeline/ included (.github/scripts/build_time.py's fixture command reads the meetings and summary records
as they are). Nor until no engine from before this module runs on any town:
such an engine keeps a record's "format" as it reads and saves it, so a record it edits would keep a newer number
over its older layout.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from pipeline.files import write_atomic

KEY = "format"

# Each kind's format, as this engine reads and writes it.
CURRENT = {"meetings": 1, "recordings": 1, "identities": 1, "run": 1, "summary": 1}

# Each kind's file under a town's data/.
FILES = {"meetings": "meetings/meetings.json", "recordings": "meetings/recordings.json",
         "identities": "meetings/identities.json", "run": "run.json", "summary": "summaries/<sha256>.json"}

# The kinds whose files are a map of entries by id, with no "format" key at format 1 (see above).
MAPS = ("meetings", "recordings")

# For each kind, the step from each older format to the next: UPGRADES[kind][n] takes data in format n and
# returns it in format n + 1. A kind's format is raised by adding its step here and raising CURRENT.
UPGRADES: dict[str, dict[int, Callable[[dict], dict]]] = {kind: {} for kind in CURRENT}


class FormatError(Exception):
    """A file in a format this engine doesn't know: newer than its own, or no format number. Not a ValueError, so
    a reader that takes an unreadable file for a missing one doesn't take a newer one for missing and write over it."""

    def __init__(self, name: str, kind: str, found, known: int):
        self.name, self.kind, self.found, self.known = name, kind, found, known
        if isinstance(found, int) and not isinstance(found, bool):
            why = f"is in format {found}, newer than this engine's {kind} format {known}: a newer engine wrote it"
        else:
            why = f"has {KEY} {found!r}, not a format number"
        super().__init__(f"{name} {why}")


def format_of(kind: str, data, name: str = "") -> int:
    """The format of a kind's data as read from its file: its "format" key, or 1 without one. In a map
    (MAPS) only a number is a format; anything else under the key would be an entry of format 1's."""
    if not isinstance(data, dict) or KEY not in data:
        return 1
    found = data[KEY]
    if kind in MAPS and not isinstance(found, int):
        return 1
    if not isinstance(found, int) or isinstance(found, bool) or found < 1:
        raise FormatError(name or kind, kind, found, CURRENT[kind])
    return found


def check(kind: str, found: int, name: str = "") -> None:
    """Raise FormatError if a kind's format is newer than this engine's."""
    if found > CURRENT[kind]:
        raise FormatError(name or kind, kind, found, CURRENT[kind])


def newer(formats) -> list[tuple[str, object, int]]:
    """Of the formats a newer or older engine says it saved ({kind: format}, as a town data manifest or a run record
    keeps them), those this engine can't read: (kind, the format found, this engine's), for each kind it knows whose
    format is newer than its own or isn't a format number. A kind it doesn't know is one it doesn't read. Anything
    but a dict says nothing."""
    if not isinstance(formats, dict):
        return []
    found = []
    for kind, n in sorted(formats.items()):
        if kind not in CURRENT:
            continue
        if not isinstance(n, int) or isinstance(n, bool) or n < 1 or n > CURRENT[kind]:
            found.append((kind, n, CURRENT[kind]))
    return found


def newer_text(kind: str, found, known: int) -> str:
    """How a file of a kind in a format this engine can't read is named: its file, and both formats."""
    if isinstance(found, int) and not isinstance(found, bool):
        return f"{FILES.get(kind, kind)} is in format {found}, newer than this engine's {known}"
    return f"{FILES.get(kind, kind)} has format {found!r}, not a format number (this engine's is {known})"


def upgraded(kind: str, data, name: str = ""):
    """A kind's data as read from its file, in this engine's format and without its "format" key; FormatError for
    a newer format."""
    found = format_of(kind, data, name)
    check(kind, found, name)
    if isinstance(data, dict) and KEY in data and (kind not in MAPS or isinstance(data[KEY], int)):
        data = {k: v for k, v in data.items() if k != KEY}
    for n in range(found, CURRENT[kind]):
        data = UPGRADES[kind][n](data)
    return data


def parse(kind: str, text: str | bytes, name: str = ""):
    """A kind's data from its file's text (as the town data bucket gives it, say): upgraded()."""
    return upgraded(kind, json.loads(text), name or kind)


def load(kind: str, path: Path, default=None):
    """A kind's data from its file, upgraded(), or default if there's no file."""
    if not path.exists():
        return default
    return parse(kind, path.read_text(encoding="utf-8"), str(path))


def stamped(kind: str, data: dict) -> dict:
    """A kind's data as it's saved: a record with this engine's format first; a map at format 1 as it is."""
    if kind in MAPS and CURRENT[kind] == 1:
        return data
    return {KEY: CURRENT[kind], **{k: v for k, v in data.items() if k != KEY}}


def dumps(kind: str, data: dict) -> str:
    """A kind's file's text, laid out as each kind's file always has been, with its format (stamped())."""
    data = stamped(kind, data)
    if kind == "meetings":
        return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if kind == "recordings":
        return json.dumps(dict(sorted(data.items())), indent=2, ensure_ascii=False) + "\n"
    if kind == "identities":
        return json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if kind == "run":
        return json.dumps(data, indent=2) + "\n"
    if kind == "summary":
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    raise KeyError(kind)


def save(kind: str, path: Path, data: dict) -> None:
    """Save a kind's file whole (pipeline/files.py), in this engine's format."""
    write_atomic(path, dumps(kind, data))
