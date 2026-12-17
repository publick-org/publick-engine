"""What a town's document archive holds, a source at a time: archive/holdings.json, written at the end of each
archive run (pipeline/document_archive.py) from the manifests as the run left them.

A source is one kind of document (agendas or minutes), for one group of boards, at one place:

    "<scope>/<kind>/<place>"      e.g. "school/minutes/boardbook", "town/agendas/www.example.gov"

- scope: "state-portal" for a state's portal (pipeline/meeting_sources.py state_portal), "school" where the town's
  table for the meeting's source is a school board's (is_school()), else "town" (the city's own listings);
- kind: "agendas" or "minutes"; recordings' transcripts and meetings' packets (pipeline/packets.py) aren't a source's
  documents and aren't counted;
- place: the vendor gate's name for where the document is read from (document_archive.vendor_of(): its meeting's
  reader's vendor, else the link's host).

Each document is counted under the source its meeting gives now, from the town's config as it is: so a table set to
the city's, or a board moved to another reader, moves its documents with it. The meetings are the town's data's, the
site's and the listing pass's, by id. A document whose meeting none of them has any more is counted under the
source the archive wrote on its manifest record when it listed it (source_id()), or else as the town's.

For each source: its first and last document (meeting dates, up to the run's day: an upcoming meeting's agenda is
held but not counted), counts by kind, how many were read as scans (by OCR or a language model, or a text layer
too short to be the document's), and the total. Each file is counted once a source, by its sha256: a link that
turned out to be a file a held entry lists isn't counted again. For each board: its scope, its counts by kind and
its first and last meeting with a document, a file posted for two boards' meetings counting for each. The total
changing between runs says a source grew. The file is public, beside the manifests it's counted from, and carries
nothing they don't.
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
    source = meeting.get("source")
    source = source if isinstance(source, str) else ""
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


def record_source(record: dict, meetings: dict, config: dict,
                  place_of: Callable[[dict, str], str]) -> tuple[str, dict]:
    """The source a manifest record of an agenda or minutes is counted under, and its meeting: the one its meeting
    gives now, else the one written on the record, else the town's."""
    kind = record.get("kind")
    meeting = meetings.get(record.get("meeting"))
    if meeting:
        return source_id(meeting, kind, record.get("source_url"), config, place_of), meeting
    meeting = {"id": record.get("meeting")}
    return _own_source(record) or source_id(meeting, kind, record.get("source_url"), config, place_of), meeting


def summarize(manifests: dict, meetings: dict, config: dict, place_of: Callable[[dict, str], str],
              held_key: Callable[[str], bool], today: str, town: str | None = None,
              only: set[str] | None = None) -> dict:
    """The holdings file of a town's manifests ({year: manifest}), its meetings by id (the data's, the site's and the
    listing pass's), its config, place_of(meeting, url), held_key(key) (whether an entry is a held document's), and
    the run's day. only, given: the sources counted, the rest left out of the sources and the boards alike."""
    entries = [(key, record) for year in sorted(manifests)
               for key, record in sorted((manifests[year].get("documents") or {}).items())]
    # The files the held entries list: a link that gave one of them is that entry's document, not one of its own.
    held_shas = {r.get("sha256") for k, r in entries if held_key(k) and r.get("sha256")}
    sources, boards, seen, seen_boards = {}, {}, set(), set()
    for key, record in entries:
        kind = record.get("kind")
        day = str(record.get("date") or "")[:10]
        if kind not in KINDS or not day or day > today:
            continue
        sha = record.get("sha256")
        if not held_key(key) and record.get("held") and sha in held_shas:
            continue
        sid, meeting = record_source(record, meetings, config, place_of)
        if only is not None and sid not in only:
            continue
        scope = sid.split("/", 1)[0]
        name = record.get("board") or meeting.get("body") or ""
        if not sha or (scope, name, sha) not in seen_boards:
            seen_boards.add((scope, name, sha))
            b = boards.setdefault((scope, name), {"name": name, "scope": scope, "agendas": 0, "minutes": 0,
                                                  "first": day, "last": day})
            b[KINDS[kind]] += 1
            b["first"], b["last"] = min(b["first"], day), max(b["last"], day)
        s = sources.setdefault(sid, {"first_document": day, "last_document": day,
                                     "by_kind": {"agenda": 0, "minutes": 0}, "scanned": 0, "total": 0})
        s["first_document"], s["last_document"] = min(s["first_document"], day), max(s["last_document"], day)
        if sha and (sid, sha) in seen:
            continue
        seen.add((sid, sha))
        s["by_kind"][kind] += 1
        s["total"] += 1
        s["scanned"] += record.get("text_from") in SCANNED_FROM or bool(record.get("short_text"))
    return {"format": FORMAT, "version": VERSION, "town": town or config.get("slug"), "as_of": today,
            "sources": dict(sorted(sources.items())), "boards": [boards[k] for k in sorted(boards)]}
