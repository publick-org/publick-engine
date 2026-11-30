"""Collect posted meeting minutes from the city's Archive Center or Agenda Center.

One request to the Archive Center's main page lists the newest documents in
every board's collection. Minutes dated on or after the configured start
date are downloaded, saved under data/meetings/minutes/ (or in the town's
bucket; see pipeline/documents.py), and attached to the
matching meeting in data/meetings/meetings.json. A meeting that was never on
the calendar feed (usually because it predates this site) gets a record
built from its minutes. With [archive] agendas_since, the agenda collections'
agendas dated on or after it are saved too, each as the agenda of its board's
meeting that day, for a town whose calendar doesn't link its agendas.

A town with an Agenda Center ([meetings.agenda_center]), a CivicClerk portal
([meetings.civicclerk]), a Legistar system ([meetings.legistar]), a PrimeGov portal
([meetings.primegov]) or a documents page of every board's files
([meetings.file_list]) lists each meeting's minutes with its agenda;
pipeline.fetch_meetings records the link, and this downloads the minutes of
meetings since the table's `since` date (a town with [meetings] documents =
false downloads none).

Usage:
    python -m pipeline.fetch_minutes [--town gloucester]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import civicplus, wordfile
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.fetch_meetings import (
    fetch_agenda, load_store, normalize_body, pdf_has_text, record_change, save_store, slugify, unique_slug,
)
from pipeline.http import FetchError, PoliteClient


def body_for(collection_name: str, config: dict) -> str:
    body, _ = civicplus.collection_body(collection_name)
    body = normalize_body(body, config["archive"].get("aliases", {}))
    return normalize_body(body, config["meetings"].get("aliases", {}))


def find_meeting(store: dict, body: str, date: str, title: str) -> dict | None:
    """The recorded meeting of this body on this date. A subcommittee's minutes
    match a subcommittee meeting when there is one."""
    candidates = [m for m in store.values() if m["date"] == date and slugify(m["body"]) == slugify(body)]
    if len(candidates) > 1:
        sub = "subcommittee" in title.lower()
        preferred = [m for m in candidates if ("subcommittee" in m.get("title", "").lower()) == sub]
        candidates = preferred or candidates
    return candidates[0] if candidates else None


def new_meeting_from_archive(store: dict, item: dict, body: str, stamp: str) -> dict:
    """A record for a meeting only the Archive Center's minutes or agenda tell of."""
    title = body + (" Subcommittee Meeting" if "subcommittee" in item["title"].lower() else "")
    meeting = {
        "id": f"archive-{item['id']}",
        "source": "archive",
        "first_seen": stamp,
        "last_seen": stamp,
        "slug": unique_slug(f"{item['date']}-{slugify(title)}", store),
        "date": item["date"],
        "body": body,
        "title": title,
        "status": "scheduled",
        "special": "special" in item["title"].lower(),
        "listed": True,
        "start_time": None,
        "end_time": None,
        "location": "",
    }
    store[meeting["id"]] = meeting
    return meeting


def save_document(client, item: dict, storage, stamp: str) -> dict:
    response = client.get(item["url"])
    content, converted = response.content, None
    if wordfile.is_docx(content):
        # Saved as a PDF of its text (pipeline/wordfile.py); the page links the city's own file too.
        content, converted = wordfile.to_pdf(content), "docx"
    if not content.startswith(b"%PDF"):
        raise FetchError(f"{item['url']}: not a PDF or a Word (.docx) file")
    disposition = response.headers.get("content-disposition", "")
    filename = re.search(r'filename="?([^";]+)', disposition)
    storage.put("minutes", f"{item['id']}.pdf", content)
    return {
        "id": item["id"],
        "title": item["title"],
        "source_url": item["url"],
        "file": f"{item['id']}.pdf",
        "original_filename": filename.group(1).strip() if filename else None,
        "sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
        "has_text": pdf_has_text(content),
        "fetched_at": stamp,
        **({"converted_from": converted} if converted else {}),
    }


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    tz = ZoneInfo(config["site"]["timezone"])
    now = now or datetime.now(tz)
    stamp = now.isoformat(timespec="seconds")
    settings = config["archive"]
    base_url = config["meetings"]["base_url"]
    since = settings["minutes_since"]

    page = client.get(base_url.rstrip("/") + "/" + settings["index"].lstrip("/"))
    collections = civicplus.parse_archive_index(page.text, base_url)
    store = load_store(data_dir)
    storage = open_documents(config, data_dir)
    known = {doc["id"] for m in store.values() for doc in m.get("minutes", [])}

    added, created, errors = 0, 0, []
    for collection in collections:
        if civicplus.collection_body(collection["name"])[1] != "minutes":
            continue
        body = body_for(collection["name"], config)
        for item in collection["items"]:
            if not item["date"] or item["date"] < since or item["id"] in known:
                continue
            try:
                doc = save_document(client, item, storage, stamp)
            except FetchError as e:
                errors.append(str(e))
                continue
            meeting = find_meeting(store, body, item["date"], item["title"])
            if meeting is None:
                meeting = new_meeting_from_archive(store, item, body, stamp)
                created += 1
            minutes = meeting.setdefault("minutes", [])
            if minutes:
                record_change(meeting, "minutes", minutes[-1]["id"], doc["id"], stamp)
            minutes.append(doc)
            known.add(item["id"])
            added += 1

    agendas = save_agendas(config, client, collections, store, storage, stamp, errors) if settings.get("agendas_since") else {}
    save_store(data_dir, store, config)
    return {"minutes_added": added, "meetings_created": created, **agendas, "errors": errors}


# An agenda posted to say the meeting won't be held ("CANCELED: Conservation Commission Agenda").
CANCELLED_ITEM = re.compile(r"^\W*cancell?ed\b", re.I)


def subcommittee(title: str) -> bool:
    return "subcommittee" in title.lower()


def posted_elsewhere(store: dict, body: str, date: str) -> bool:
    """Whether a meeting of this board that day has an agenda from another source (the calendar's own
    link to another site, a CivicClerk portal), saved or only linked: that source posts the board's
    agendas, and an Archive Center copy isn't a revision of it."""
    def elsewhere(url):
        return bool(url) and "Archive.aspx" not in url
    return any(elsewhere(m.get("agenda_url")) or any(elsewhere(a.get("source_url")) for a in m.get("agendas", []))
               for m in store.values() if m["date"] == date and slugify(m["body"]) == slugify(body))


def save_agendas(config: dict, client, collections: list[dict], store: dict, storage, stamp: str,
                 errors: list[str]) -> dict:
    """Save the agenda collections' agendas dated on or after [archive] agendas_since, each as the
    agenda of its board's recorded meeting that day (find_meeting), unless another source posted that
    meeting's agenda (posted_elsewhere). A meeting with no record (one the calendar didn't list, before
    its minutes are posted) gets one, as its minutes would give it. A collection lists each board's newest items, so an agenda revised under a new
    number is read oldest first, and the newest is the meeting's latest; one replaced under its own
    number is downloaded again in the days before the meeting (fetch_agenda's recheck)."""
    since = str(config["archive"]["agendas_since"])
    added, created = 0, 0
    for collection in collections:
        if civicplus.collection_body(collection["name"])[1] != "agendas":
            continue
        body = body_for(collection["name"], config)
        items = [i for i in collection["items"] if i["date"] and i["date"] >= since and not CANCELLED_ITEM.search(i["title"])]
        for item in sorted(items, key=lambda i: int(i["id"])):
            if posted_elsewhere(store, body, item["date"]):
                continue
            meeting = find_meeting(store, body, item["date"], item["title"])
            if meeting and subcommittee(item["title"]) != subcommittee(meeting.get("title", "")):
                # A board's subcommittee meeting the same day as the board's, or the board's beside its subcommittee's.
                meeting = None
            before = len(meeting.get("agendas", [])) if meeting else 0
            try:
                if meeting is None:
                    # Recorded once its agenda is saved, so a file that isn't one leaves no record behind.
                    pending = new_meeting_from_archive({}, item, body, stamp)
                    fetch_agenda(client, pending, {"agenda_id": item["id"], "agenda_url": item["url"]}, storage, stamp)
                    pending["slug"] = unique_slug(pending["slug"], store)
                    store[pending["id"]] = pending
                    created += 1
                    meeting = pending
                else:
                    fetch_agenda(client, meeting, {"agenda_id": item["id"], "agenda_url": item["url"]}, storage, stamp,
                                 recheck=True)
            except FetchError as e:
                errors.append(str(e))
                continue
            added += len(meeting.get("agendas", [])) > before
    return {"agendas_added": added, "meetings_created_from_agendas": created}


# Meeting sources whose listings link each meeting's minutes, by the [meetings]
# table that configures them. Each table's `since` is where minutes start.
LINKED = {"agendacenter": "agenda_center", "civicclerk": "civicclerk", "legistar": "legistar", "primegov": "primegov",
          "filelist": "file_list"}


def run_linked(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    """Download the minutes that Agenda Center, CivicClerk, Legistar, PrimeGov and file list meetings link to,
    for meetings since each source's `since`, newest first, up to
    max_minutes_per_run (default 60) per source a run. Minutes republished under
    a new number replace the old ones, and the change is recorded."""
    tz = ZoneInfo(config["site"]["timezone"])
    now = now or datetime.now(tz)
    stamp = now.isoformat(timespec="seconds")
    tables = {source: config["meetings"][table] for source, table in LINKED.items() if table in config["meetings"]}
    store = load_store(data_dir)
    storage = open_documents(config, data_dir)

    def minutes_id(meeting):
        # Agenda Center minutes are named for the meeting's agenda number.
        return meeting.get("minutes_id") or f"agendacenter-{meeting['id'].removeprefix('agendacenter-')}"

    added, waiting_count, errors = 0, 0, []
    for source, settings in tables.items():
        waiting = sorted((m for m in store.values() if m.get("source") == source and m.get("minutes_url")
                          and m["date"] >= settings["since"]
                          and minutes_id(m) not in {d["id"] for d in m.get("minutes", [])}),
                         key=lambda m: m["date"], reverse=True)
        # The first run can find months of minutes; the rest come on later runs.
        batch = waiting[:settings.get("max_minutes_per_run", 60)]
        for meeting in batch:
            item = {"id": minutes_id(meeting), "title": meeting.get("posted_title") or meeting["title"],
                    "url": meeting["minutes_url"]}
            try:
                doc = save_document(client, item, storage, stamp)
            except FetchError as e:
                errors.append(str(e))
                continue
            minutes = meeting.setdefault("minutes", [])
            if minutes:
                record_change(meeting, "minutes", minutes[-1]["id"], doc["id"], stamp)
            minutes.append(doc)
            added += 1
        waiting_count += len(waiting) - len(batch)
    save_store(data_dir, store, config)
    return {"minutes_added": added, "minutes_waiting": waiting_count, "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    config = load_config(args.town)
    meetings = config.get("meetings", {})
    linked = meetings.get("documents", True) and any(table in meetings for table in LINKED.values())
    if not linked and not configured(config, "archive"):
        return 0
    client = PoliteClient(config["site"]["user_agent"], delay=config["meetings"].get("request_delay", 3.0))
    summaries = []
    if "archive" in config:
        try:
            summaries.append(run(config, client, args.data))
        except FetchError as e:
            print(f"::error::Archive Center could not be fetched: {e}")
            return 1
    if linked:
        summaries.append(run_linked(config, client, args.data))
    for summary in summaries:
        print(json.dumps(summary, indent=2))
        for error in summary["errors"]:
            print(f"::warning::{error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
