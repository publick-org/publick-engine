"""A town's recent changes, for /data/changes.json: what the site's meetings gained or changed in the last
CHANGES_DAYS days, newest first, so a reader who checked before need not read /data/meetings.json again to find
what's new.

Each change is read from the meetings' own record (when a listing was first seen, its history, when each document
was saved, when each summary was written), not from a comparison with the last build, so a build with nothing new
writes the same file, and a missed build loses nothing: the next one lists the same changes.

The kinds, in "kind":
- "listed": a meeting first seen in the town's listings.
- "changed": a new date, time, place or status (the export's "changes", build_site.EXPORT_CHANGES), with the value
  before and after.
- "document": an agenda, minutes or recording's transcript saved ("document_kind"), with "document", the id the
  meetings MCP server's get_document_text takes (none for a recording transcribed in parts); "replaces", the version
  before, for an agenda or minutes revised. Each version saved in the window is listed.
- "summary": a summary written of one (its headline, and the decisions read from minutes or a recording). A summary
  written again, with a newer prompt or model, is listed again, at its new time.

Not listed: a correction of a listing or a summary, a summary taken down, a translation, and a meeting taken off the
town's listing; those show in /data/meetings.json alone.

The format is "publick-changes", version CHANGES_VERSION, described on the site's /data/ page with the export's:
a field added keeps the version; one renamed, removed, or changed in meaning moves it up.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

CHANGES_FORMAT = "publick-changes"
CHANGES_VERSION = 1
# How far back the file goes, before the newest data's time; and the most changes it lists, so that a town that
# posts its whole archive at once still writes a file a client reads in one request.
CHANGES_DAYS = 30
CHANGES_LIMIT = 2000

DOCUMENT_KINDS = ("agenda", "minutes", "recording")
# Where each kind's saved PDFs are (build_site's document_url folders).
FOLDERS = {"agenda": "agendas", "minutes": "minutes"}
# Changes at the same moment, in the order a reader takes them: the meeting, then its documents, then their summaries.
KIND_ORDER = {"listed": 0, "changed": 1, "document": 2, "summary": 3}


def when(value, zone: ZoneInfo) -> datetime | None:
    """A recorded time as an aware datetime in the town's zone; one recorded without an offset is the town's own."""
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (at if at.tzinfo else at.replace(tzinfo=zone)).astimezone(zone)


def stamp(at: datetime) -> str:
    return at.isoformat(timespec="seconds")


def meeting_changes(m: dict, row: dict, zone: ZoneInfo, saved_copy=None) -> list[tuple[datetime, dict]]:
    """Every change one meeting's record gives, each with its time: m is the meeting as the site builds it, row its
    line in the export (build_site.meetings_export()). saved_copy(folder, file): a saved PDF's address, for a version
    the export no longer gives."""
    about = {"meeting": row["id"], "board": row["board"], "date": row["date"], "meeting_url": row["url"]}
    out = []

    def add(value, entry):
        at = when(value, zone)
        if at:
            out.append((at, {"at": stamp(at), **entry, **about}))

    add(m.get("first_seen"), {"kind": "listed", "title": row["title"], "status": row["status"]})
    for c in row["changes"]:
        add(c["at"], {"kind": "changed", "field": c["field"], "old": c["old"], "new": c["new"]})
    versions = {"agenda": m.get("agendas") or [], "minutes": m.get("minutes") or []}
    for kind in DOCUMENT_KINDS:
        doc = row[kind]
        if not doc:
            continue
        # The id get_document_text takes: a recording's is its transcript's (none for one in parts).
        document = doc.get("transcript_sha256") if kind == "recording" else doc.get("sha256")
        current = {"kind": "document", "document_kind": kind, "document": document, "url": doc.get("url"),
                   "saved_copy_url": doc.get("transcript_url") if kind == "recording" else doc.get("saved_copy_url")}
        # Each version the city posted, at the time it was saved: the last is the one the export gives; one revised
        # and then put back is a version of its own, saved again.
        saved = versions.get(kind) or [{"sha256": doc.get("sha256"), "fetched_at": doc.get("saved_at")}]
        for i, v in enumerate(saved):
            if i == len(saved) - 1:
                entry, at = dict(current), doc.get("saved_at")
            else:
                entry, at = {**current, "document": v.get("sha256"), "url": v.get("source_url"),
                             "saved_copy_url": saved_copy(FOLDERS[kind], v["file"]) if saved_copy and v.get("file")
                             else None}, v.get("fetched_at")
            earlier = [e.get("sha256") for e in saved[:i] if e.get("sha256") != v.get("sha256")]
            if earlier:
                entry["replaces"] = earlier[-1]
            add(at, entry)
        summary = doc.get("summary")
        if summary:
            entry = {"kind": "summary", "document_kind": kind, "document": document, "headline": summary.get("headline")}
            if "decisions" in summary:
                entry["decisions"] = [{"kind": d["kind"], "text": d["text"]} for d in summary["decisions"]]
            add(summary.get("generated_at"), entry)
    return out


def changes_feed(meetings: list[dict], export: dict, zone: ZoneInfo, days: int = CHANGES_DAYS,
                 limit: int = CHANGES_LIMIT, saved_copy=None) -> dict:
    """The town's changes for /data/changes.json, from the meetings the site lists and their export
    (build_site.meetings_export(), whose rows are in the meetings' order): those within `days` before the export's
    built_at, the newest data's time, newest first, at most `limit`. "complete_after" says from when the list is whole:
    a reader who last read it before then reads /data/meetings.json again instead."""
    updated = when(export["built_at"], zone)
    cutoff = updated - timedelta(days=days)
    found = [(at, entry) for m, row in zip(meetings, export["meetings"], strict=True)
             for at, entry in meeting_changes(m, row, zone, saved_copy) if at > cutoff]
    found.sort(key=lambda x: (x[0], x[1]["meeting"], KIND_ORDER[x[1]["kind"]],
                              DOCUMENT_KINDS.index(x[1].get("document_kind", "agenda")), x[1].get("field", "")),
               reverse=True)
    complete_after = cutoff
    if len(found) > limit:
        # Whole moments only: every change at the first one left out is left out, so none is listed in part.
        complete_after = found[limit][0]
        found = [x for x in found if x[0] > complete_after]
    base_url = export["town"]["site"].rstrip("/")
    return {
        "format": CHANGES_FORMAT, "version": CHANGES_VERSION, "documentation": f"{base_url}/data/#changes",
        "town": export["town"], "meetings_export": f"{base_url}/data/meetings.json",
        "updated": export["built_at"], "complete_after": stamp(complete_after),
        "changes": [entry for _, entry in found],
    }
