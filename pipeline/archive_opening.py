"""An archive-only town's sources opened: each one's first documents checked (pipeline/archive_verify.py), at the end
of the town's archive run, before its holdings file is written.

A town with no site of its own (pipeline/archive_only.py) has no site to say its documents are its own. So the
archive saves a new source's documents, but counts the source in archive/holdings.json, which is public, only once
its first documents have checked out as the town's agendas or minutes, of the meetings they're listed for. The
coverage job then reads the check (verify/<st>/<geoid>.json in the coverage bucket) and the holdings together, and
switches the source on (pipeline/coverage_state.py).

- Each source's documents are the manifests' agendas and minutes, counted under a source as the holdings file counts
  them (pipeline/archive_holdings.py record_source()), up to the run's day, oldest meeting first, a file once (for
  its earliest meeting).
- A source checked already and passed stays passed. One that failed, or had no answer yet (too few documents with
  text), keeps its result while its first documents (those the check looked at, "documents") are the same and,
  for one with no answer, no more have come: a failure is the person's to look at (the coverage tracker lists it),
  not the next night's to repeat. Any other is checked (pipeline/archive_verify.py verify()), from its documents'
  texts in the archive, read only until VERIFY_COUNT with text are in hand. A text that can't be read stops the
  check, as an error: it's never taken for a document with no text, which would check the source on later ones.
- A source the town's entry switches off ("off") isn't checked, and isn't counted.
- The town's name is checked against every municipality's (pipeline/municipalities.py's rows, every state's), and
  against its namesakes in its own state.

The file it writes (FORMAT, VERSION): {"format", "version", "geoid", "state", "at", "sources": {source id:
{"passed": true | false | null, "checked", "failed": [{"id", "problems"}], "documents": [ids looked at], "at"}}}.
A file of another town, or one that can't be read, is an error (ValueError), not a file to start over from.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

from pipeline import archive_holdings, archive_verify

FORMAT, VERSION = "publick-archive-verify", 1
KINDS = archive_verify.KINDS


def documents_by_source(manifests: dict, meetings: dict, config: dict, place_of: Callable[[dict, str], str],
                        today: str) -> dict[str, list[dict]]:
    """Each source's agendas and minutes in the manifests ({year: manifest}), oldest meeting first, a file once."""
    entries = []
    for year in sorted(manifests):
        for key, record in (manifests[year].get("documents") or {}).items():
            day = str(record.get("date") or "")[:10]
            if record.get("kind") in KINDS and day and day <= today:
                entries.append((day, key, record))
    found: dict[str, list[dict]] = {}
    seen: set[tuple[str, str]] = set()
    # Oldest meeting first, so a file listed for two meetings is checked against its first.
    for _, key, record in sorted(entries, key=lambda e: (e[0], e[1])):
        sid, _ = archive_holdings.record_source(record, meetings, config, place_of)
        sha = record.get("sha256") or key
        if (sid, sha) not in seen:
            seen.add((sid, sha))
            found.setdefault(sid, []).append(record)
    return found


def _with_text(records: list[dict], read_text: Callable[[str], str], looked: list) -> Iterator[dict]:
    """Each record as verify() reads it, its text read only when it's asked for: no more than the VERIFY_COUNT with
    text that verify() checks. looked gets each one's id."""
    with_text = 0
    for record in records:
        if with_text >= archive_verify.VERIFY_COUNT:
            return
        path = record.get("text")
        text = read_text(path) if isinstance(path, str) and path else ""
        with_text += bool(text.strip())
        looked.append(record.get("sha256"))
        yield {"id": record.get("sha256"), "text": text, "kind": record.get("kind"), "date": record["date"]}


def _still(result: dict, records: list[dict]) -> bool:
    """Whether a result stands for the source as it is: passed; or its first documents the same, and for one with no
    answer, no more of them."""
    if result.get("passed") is True:
        return True
    looked = result.get("documents")
    if not isinstance(looked, list) or [r.get("sha256") for r in records[:len(looked)]] != looked:
        return False
    return result.get("passed") is False or len(records) == len(looked)


def check(town: dict, by_source: dict[str, list[dict]], previous: dict | None, municipalities: list[dict],
          read_text: Callable[[str], str], at: str) -> dict:
    """The town's verify file: town is its entry in its state's list (pipeline/archive_only.py towns()), previous
    the file the last run wrote (or None); read_text(path) a text of the archive, raising where it can't be read."""
    for field in ("geoid", "name", "state"):
        if not isinstance(town.get(field), str) or not town[field]:
            raise ValueError(f"the town's entry has no {field}")
    off = set(town.get("off") or [])
    known = archive_verify.known_names(municipalities)
    namesake = (town["state"].upper(), archive_verify.normalize(town["name"])) in archive_verify.namesakes(
        [m for m in municipalities if m["state"].upper() == town["state"].upper()])
    before = (previous or {}).get("sources") or {}
    sources = {}
    for sid, records in sorted(by_source.items()):
        if sid in off:
            continue
        if isinstance(before.get(sid), dict) and _still(before[sid], records):
            sources[sid] = before[sid]
            continue
        looked: list = []
        result = archive_verify.verify(_with_text(records, read_text, looked), name=town["name"],
                                       kind=town.get("kind") or "", state=town["state"], namesake=namesake, known=known)
        sources[sid] = {**result, "documents": looked, "at": at}
    return {"format": FORMAT, "version": VERSION, "geoid": town["geoid"], "state": town["state"].lower(), "at": at,
            "sources": sources}


def passed(verified: dict) -> set[str]:
    """The sources whose check passed: the ones the holdings file counts."""
    return {sid for sid, r in (verified.get("sources") or {}).items() if isinstance(r, dict) and r.get("passed") is True}


def read_previous(path: Path, town: dict) -> dict | None:
    """The last run's file for the town, or None where there's none yet; ValueError for one that can't be read, or
    is another town's."""
    if not path.exists():
        return None
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"the last check ({path}) can't be read: {e}") from e
    if not isinstance(found, dict) or found.get("format") != FORMAT or found.get("version") != VERSION:
        raise ValueError(f"the last check ({path}) isn't a {FORMAT} file of version {VERSION}")
    if found.get("geoid") != town.get("geoid") or str(found.get("state")) != str(town.get("state")).lower():
        raise ValueError(f"the last check ({path}) is {found.get('geoid')}'s, not {town.get('geoid')}'s")
    return found
