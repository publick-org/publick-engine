"""What a town's document archive holds, a source at a time: archive/holdings.json, written at the end of each
archive run (pipeline/document_archive.py) from the manifests as the run left them.

A source is one kind of document (agendas or minutes), for one group of boards, at one place:

    "<scope>/<kind>/<place>"      e.g. "school/minutes/boardbook", "town/agendas/www.example.gov"

- scope: "state-portal" for a state's portal (pipeline/meeting_sources.py state_portal), "school" where the town's
  table for the meeting's source is a school board's (is_school()), else "town" (the city's own listings);
- kind: "agendas" or "minutes"; recordings' transcripts aren't a source's documents and aren't counted;
- place: the vendor gate's name for where the document is read from (document_archive.vendor_of(): its meeting's
  reader's vendor, else the link's host).

The archive writes each document's source on its manifest record as it lists it (source_id()), from the meeting it
has in hand then: the town's data's, the site's, or the listing pass's, each with its `source`. A record listed
before it did is counted from the town's meetings as they are now, by its meeting's id, else as the town's.

For each source: its first and last document (meeting dates, up to the run's day: an upcoming meeting's agenda is
held but not counted), counts by kind, how many were read as scans (by OCR or a language model, or a text layer
too short to be the document's), and the total. Each file is counted once a source, by its sha256: a link that
turned out to be a file the town's data holds is listed beside the held entry and isn't counted again. For each
board: its scope, its counts by kind and its first and last meeting with a document. When a source last grew is
for whoever reads the file night after night: the total changing says so. The file is public, beside the manifests
it's counted from, and carries nothing they don't.
"""

from __future__ import annotations

from collections.abc import Callable

from pipeline import meeting_sources

FORMAT, VERSION = "publick-archive-holdings", 1
FILE = "holdings.json"
SCOPES = ("town", "school", "state-portal")
KINDS = {"agenda": "agendas", "minutes": "minutes"}
SCANNED_FROM = ("ocr", "language model")


def scope_of(meeting: dict, config: dict) -> str:
    """A meeting's group of boards: "state-portal", "school" or "town"."""
    source = meeting.get("source") or ""
    found = meeting_sources.BY_SOURCE.get(source)
    if found and found.state_portal:
        return "state-portal"
    if found and found.is_school(config.get(meeting_sources.table_of(source))):
        return "school"
    return "town"


def source_id(meeting: dict, kind: str, url: str | None, config: dict, place_of: Callable[[dict, str], str]) -> str | None:
    """The source a document of a meeting is from, or None for what isn't a source's (a transcript)."""
    if kind not in KINDS:
        return None
    return f"{scope_of(meeting, config)}/{KINDS[kind]}/{place_of(meeting, url or '') or 'unknown'}"


def _own_source(record: dict) -> str | None:
    """The record's own source, where it's one of the record's kind."""
    found = record.get("source")
    if not isinstance(found, str):
        return None
    parts = found.split("/", 2)
    if len(parts) != 3 or parts[0] not in SCOPES or parts[1] != KINDS.get(record.get("kind")) or not parts[2]:
        return None
    return found


def _counted(key: str, record: dict, held_key: Callable[[str], bool]) -> bool:
    """Whether a manifest entry is a document of its own: not a link that gave a file the town's data holds, which
    the held entry lists."""
    return held_key(key) or not record.get("held")


def summarize(manifests: dict, meetings: dict, config: dict, place_of: Callable[[dict, str], str],
              held_key: Callable[[str], bool], today: str, town: str | None = None) -> dict:
    """The holdings file of a town's manifests ({year: manifest}), its meetings by id (for a record that doesn't
    carry its source), its config, place_of(meeting, url), held_key(key) (whether an entry is a held document's),
    and the run's day."""
    sources, boards, seen = {}, {}, set()
    for year in sorted(manifests):
        for key, record in sorted((manifests[year].get("documents") or {}).items()):
            kind = record.get("kind")
            day = str(record.get("date") or "")[:10]
            if kind not in KINDS or not day or day > today or not _counted(key, record, held_key):
                continue
            meeting = meetings.get(record.get("meeting")) or {"id": record.get("meeting")}
            sid = _own_source(record) or source_id(meeting, kind, record.get("source_url"), config, place_of)
            sha = record.get("sha256")
            if sha and (sid, sha) in seen:
                continue
            seen.add((sid, sha))
            scope = sid.split("/", 1)[0]
            s = sources.setdefault(sid, {"first_document": day, "last_document": day,
                                         "by_kind": {"agenda": 0, "minutes": 0}, "scanned": 0, "total": 0})
            s["first_document"], s["last_document"] = min(s["first_document"], day), max(s["last_document"], day)
            s["by_kind"][kind] += 1
            s["total"] += 1
            s["scanned"] += record.get("text_from") in SCANNED_FROM or bool(record.get("short_text"))
            name = record.get("board") or meeting.get("body") or ""
            b = boards.setdefault((scope, name), {"name": name, "scope": scope, "agendas": 0, "minutes": 0,
                                                  "first": day, "last": day})
            b[KINDS[kind]] += 1
            b["first"], b["last"] = min(b["first"], day), max(b["last"], day)
    return {"format": FORMAT, "version": VERSION, "town": town or config.get("slug"), "as_of": today,
            "sources": dict(sorted(sources.items())), "boards": [boards[k] for k in sorted(boards)]}
