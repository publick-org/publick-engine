"""A town's meetings store: data/meetings/meetings.json, one record per meeting, never deleted.

Every reader of meetings (pipeline/fetch_meetings.py, the fetch_*_meetings.py
modules, and pipeline/fetch_minutes.py) records into the same store with these helpers:
a new meeting's slug (fixed once, so links never break), changes the city makes
after posting kept in the meeting's history (merge, record_change), and the
documents saved for it (save_document, add_document): each a PDF in the town's
document storage (pipeline/documents.py) and a record in the meeting's
"agendas" or "minutes", the last being the latest.
"""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

from pypdf import PdfReader

from pipeline import data_format, identity, pdftext
from pipeline.http import listing

# Fields whose changes are recorded in a meeting's history.
TRACKED_FIELDS = ("title", "date", "start_time", "location_name", "address", "status", "listed")

# Fields read from a listing's name (its posted_title).
READ_FROM_NAME = ("title", "status")


def meetings_dir(data_dir: Path) -> Path:
    return data_dir / "meetings"


# The stores this process has loaded, by data folder, kept only in a listing pass's step (pipeline/http.py
# listing()): a step stopped for time saves what its reader has read so far (open_stores(), pipeline/
# archive_listing.py step_main), so the next night's pass goes on from there.
_OPEN: dict[str, tuple[Path, dict]] = {}


def load_store(data_dir: Path) -> dict:
    store = _read(data_dir)
    if listing():
        _OPEN[str(data_dir)] = (data_dir, store)
    return store


def _read(data_dir: Path) -> dict:
    return data_format.load("meetings", meetings_dir(data_dir) / "meetings.json", {})


def open_stores() -> list[tuple[Path, dict]]:
    """The stores loaded in this listing step, each the last loaded from its folder: what its reader holds."""
    return list(_OPEN.values())


def save_store(data_dir: Path, store: dict, config: dict) -> None:
    """Save the meetings, and the meeting each new listing is (pipeline/identity.py): every step that
    records meetings saves them this way, so a listing is placed once, the day it's first recorded."""
    previous = _read(data_dir) if identity.load(data_dir) is None else None
    data_format.save("meetings", meetings_dir(data_dir) / "meetings.json", store)
    identity.update(data_dir, store, config.get("town", {}).get("name", ""), previous,
                    config.get("meetings", {}).get("joins", []))


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower().replace("&", "and")).strip("-")


def unique_slug(slug: str, store: dict) -> str:
    """Page slugs are fixed when a meeting is first recorded so links never break."""
    taken = {m.get("slug") for m in store.values()}
    candidate, n = slug, 2
    while candidate in taken:
        candidate, n = f"{slug}-{n}", n + 1
    return candidate


def pdf_has_text(content: bytes, name: str = "") -> bool | None:
    """True if the PDF has a text layer; False for a scanned image; None if unreadable (warned of, with the
    document's name where given: pipeline/pdftext.py's failed())."""
    try:
        reader = PdfReader(io.BytesIO(content))
        return any((page.extract_text() or "").strip() for page in reader.pages[:3])
    except Exception as e:  # pypdf's errors for a malformed file are of many types
        pdftext.failed(pdftext.Pdf(content, name), "text layer", e)
        return None


def record_change(meeting: dict, field: str, old, new, at: str) -> None:
    meeting.setdefault("history", []).append({"at": at, "field": field, "old": old, "new": new})


def merge(meeting: dict, updates: dict, at: str, track: bool) -> None:
    # A title or status that changed while the listing's name didn't was read again (by a newer
    # pipeline/meeting_names.py), not changed by the city, so it isn't in the meeting's history.
    reread = "posted_title" in updates and updates["posted_title"] == meeting.get("posted_title")
    for field, new in updates.items():
        old = meeting.get(field)
        if field in meeting and old == new:
            continue
        if track and field in TRACKED_FIELDS and field in meeting and not (reread and field in READ_FROM_NAME):
            record_change(meeting, field, old, new, at)
        meeting[field] = new


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def save_document(storage, field: str, doc_id: str, content: bytes, stamp: str, sha: str | None = None, /,
                  **fields) -> dict:
    """Put a document's PDF in the town's storage under `field` ("agendas" or "minutes") as <doc_id>.pdf, and
    return its record: `fields` (where it came from: source_url, title, ...) and the file's own (file, sha256,
    bytes, has_text, fetched_at), the file's own taking the place of any of `fields` of the same name. The record
    isn't added to a meeting: add_document does that."""
    storage.put(field, f"{doc_id}.pdf", content)
    return {
        "id": doc_id,
        **fields,
        "file": f"{doc_id}.pdf",
        "sha256": sha or sha256(content),
        "bytes": len(content),
        "has_text": pdf_has_text(content, f"{field}/{doc_id}.pdf"),
        "fetched_at": stamp,
    }


def add_document(meeting: dict, field: str, kind: str, doc: dict, stamp: str, track: bool = True) -> dict | None:
    """Add a document's record as the meeting's latest of `field`. With track, a document it follows is recorded in
    the meeting's history as a change of `kind` ("agenda" or "minutes"). Returns the one it follows, if any."""
    docs = meeting.setdefault(field, [])
    latest = docs[-1] if docs else None
    if latest and track:
        record_change(meeting, kind, latest["id"], doc["id"], stamp)
    docs.append(doc)
    return latest
