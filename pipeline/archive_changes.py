"""A town's archive's recent changes: archive/changes.json, written at the end of each archive run
(pipeline/document_archive.py) beside archive/holdings.json, from the manifests as the run left them.

It lists the documents the manifests listed in the last DAYS days before the run, newest first, so that a reader who
read the archive before reads this one small file to find what's new, rather than every year's manifest. Each entry
is a manifest record whose "archived_at" falls in the window: a document downloaded from the town's listings, or one
the town's data holds listed with its text. A held document is listed again, at its new time, when its listing is
made again (a scan's reading that came since, a text given back after it was withheld); a downloaded document's text
read again keeps its first time, so isn't. A key is listed once, at its latest time: an entry can name a document a
reader saw before. Each is read from the manifests alone, not from a comparison with the last run, so a run with
nothing new writes the same entries, and a missed run loses nothing.

Each entry gives its time ("at"), its meeting's id, date, board and title, its kind ("agenda", "minutes", "packet" or
"transcript"), "document" (its sha256, the id the meetings MCP server's get_document_text takes), "url" (the town's
address for it), how its text was read ("text_from"; none where it has none yet), and where Publick's copy is, as the
manifest gives it: "pdf" under the archive's folder, or "held", the town's own file under its prefix. A withheld
text is marked "withheld". An agenda or minutes carries its source (pipeline/archive_holdings.py).

Not listed: a link that turned out to be a file a held entry lists (that entry is), a document the manifests let go
(its meeting no longer holds it), and the version a revised document replaced: a manifest keeps a key's latest file
alone. An archive-only town's (pipeline/archive_only.py) lists only the agendas and minutes of the sources its
holdings count.

"complete_after" says from when the list is whole: past LIMIT entries, the oldest moments are left out whole, and a
reader who last read the file before then reads the manifests instead.

The format is "publick-archive-changes", version VERSION: a field added keeps the version; one renamed, removed, or
changed in meaning moves it up.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from pipeline import archive_holdings

FORMAT, VERSION = "publick-archive-changes", 1
FILE = "changes.json"
# How far back the file goes, before the run's time, and the most entries it lists, so that a town whose whole
# archive is listed in one night still writes a file a client reads in one request.
DAYS = 30
LIMIT = 2000
KIND_ORDER = {"agenda": 0, "minutes": 1, "packet": 2, "transcript": 3}


def when(value) -> datetime | None:
    """A manifest's time as an aware datetime, or None for one without an offset or not a time."""
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else None


def stamp(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


def changes(manifests: dict, meetings: dict, config: dict, place_of: Callable[[dict, str], str],
            held_key: Callable[[str], bool], now: datetime, only: set[str] | None = None, days: int = DAYS,
            limit: int = LIMIT) -> dict:
    """The archive's changes file, from its manifests ({year: manifest}), its meetings by id, its config,
    place_of(meeting, url), held_key(key) and the run's time (aware). only, given: the sources listed (an archive-only
    town's that checked out), whose agendas and minutes alone are."""
    cutoff = now - timedelta(days=days)
    entries = [(key, record) for year in sorted(manifests)
               for key, record in sorted((manifests[year].get("documents") or {}).items())
               if isinstance(record, dict)]
    held_shas = {r.get("sha256") for k, r in entries if held_key(k) and r.get("sha256")}
    found = []
    for key, record in entries:
        at = when(record.get("archived_at"))
        kind = record.get("kind")
        if not at or not cutoff < at <= now or kind not in KIND_ORDER:
            continue
        sha = record.get("sha256")
        if not held_key(key) and record.get("held") and sha in held_shas:
            continue
        source = None
        if kind in archive_holdings.KINDS:
            source, _ = archive_holdings.record_source(record, meetings, config, place_of)
        if only is not None and source not in only:
            continue
        entry = {"at": stamp(at), "meeting": record.get("meeting"), "date": record.get("date"),
                 "board": record.get("board"), "title": record.get("title"), "kind": kind, "document": sha,
                 "url": record.get("source_url"), "text_from": record.get("text_from")}
        for field in ("pdf", "held"):
            if record.get(field):
                entry[field] = record[field]
        if source:
            entry["source"] = source
        if record.get("withheld"):
            entry["withheld"] = True
        found.append((at, entry))
    found.sort(key=lambda x: (x[0], str(x[1]["date"] or ""), str(x[1]["meeting"] or ""), KIND_ORDER[x[1]["kind"]],
                              str(x[1]["document"] or "")), reverse=True)
    complete_after = cutoff
    if len(found) > limit:
        # Whole moments only: every entry at the first one left out is left out, so none is listed in part.
        complete_after = found[limit][0]
        found = [x for x in found if x[0] > complete_after]
    return {"format": FORMAT, "version": VERSION, "town": config.get("slug"), "updated": stamp(now),
            "complete_after": stamp(complete_after), "changes": [entry for _, entry in found]}
