"""Collect a board's minutes from a document library on a school district's SharpSchool website.

Springfield Public Schools posts its School Committee's minutes in a library of a folder a year
(see pipeline/sharpschool.py). Meetings are recorded alongside the town's under data/meetings/,
as posted by [sharpschool_meetings] source_name, each of the board named in `body`, so a
meeting also on the city's calendar or meeting portal is shown once (pipeline/identity.py), with
these minutes.

Each run reads the library's page for its settings, the library's top folder, and the folders
of years from `since` on. Each file of minutes is saved when first posted, and again, as a new
version with the change in the meeting's history, when the file is changed and its content
differs. Newest meetings first, until a run has saved max_documents_per_run (default 60).

Files that aren't any meeting's minutes are listed in the run's summary, not guessed at.

With agendas_url, the board's agendas come from a second library of the same kind (Needham Public
Schools': a folder a school year, "2026-2027 Agendas", each file named with the meeting's date anywhere,
"November 17, 2026 School Committee Meeting Agenda" or "SC Agenda 7-28-26"). Each is saved as the agenda
of the board's meeting that day, upcoming ones too: the one recorded from these minutes, or another
source's listing of it (the town calendar's), or, with neither, a meeting of its own. An agenda typed into
the calendar's page (fetch_meetings.save_page_agenda) gives way to the file, which isn't a revision of it.

Usage:
    python -m pipeline.fetch_sharpschool_meetings [--town springfield]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import identity, sharpschool, wordfile
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.fetch_meetings import load_store, meetings_dir, merge, pdf_has_text, record_change, save_json, save_store, slugify, unique_slug
from pipeline.filelist import title_for
from pipeline.http import FetchError, PoliteClient
from pipeline.waiting import Waiting

STATUS_FILE = "sharpschool_status.json"


def meeting_id(found: dict) -> str:
    """A meeting's record, by its date and kind as the file names it, so a file posted again,
    under a new item, is a new version of the same minutes."""
    return f"{sharpschool.SOURCE}-{slugify(' '.join(filter(None, (found['date'], found['kind'], found['start_time']))))}"


def new_meeting(store: dict, found: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": meeting_id(found),
        "source": sharpschool.SOURCE,
        "source_url": settings["page_url"],
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{found['date']}-{slugify(settings['body'])}", store),
        "date": found["date"],
        "body": settings["body"],
        "start_time": found["start_time"],
        "end_time": None,
        "status": "scheduled",
    }
    store[meeting["id"]] = meeting
    return meeting


def read_library(client, settings: dict) -> list[dict]:
    """Every item in the library's top folder and its folders of years from `since` on."""
    page = client.get(settings["page_url"]).text
    found = sharpschool.library(page)
    if not found:
        raise FetchError(f"{settings['page_url']}: no document library on the page")
    folder, library_settings = found
    url = sharpschool.service_url(settings["page_url"])

    def folder_items(folder_id) -> list[dict]:
        try:
            answer = client.post_json(url, sharpschool.request_body(str(folder_id), library_settings)).json()
        except ValueError as e:
            raise FetchError(f"{url}: not JSON ({e})") from None
        return sharpschool.items(answer)

    top = folder_items(folder)
    every = list(top)
    for year in sharpschool.year_folders(top, str(settings["since"])):
        every += folder_items(year["ItemId"])
    return every


def board_meeting(store: dict, body: str, day: str, special: bool, town: str = "") -> dict | None:
    """The board's recorded meeting that day (its name compared as identity.board_key does, so a calendar's
    "Needham School Committee" is the School Committee): only a special one for a special meeting's agenda, a
    regular one first for a regular meeting's, and the one these minutes recorded before another source's
    listing."""
    key = identity.board_key(body, town)
    found = [m for m in store.values() if m["date"] == day and identity.board_key(m["body"], town) == key]
    # A special meeting's agenda goes only with a special meeting; a regular one's with either.
    found = [m for m in found if bool(m.get("special")) == special] or ([] if special else found)
    found.sort(key=lambda m: (m.get("source") != sharpschool.SOURCE, m["id"]))
    return found[0] if found else None


def another_sources_file(meeting: dict, settings: dict) -> bool:
    """Whether the meeting has an agenda file from another source (the city's): the district's isn't a revision
    of it."""
    return any(not a.get("from_page") and a.get("posted_by") != settings["source_name"] for a in meeting.get("agendas", []))


def save_minutes(client, meeting: dict, found: dict, storage, settings: dict, stamp: str, counts: dict,
                 field: str = "minutes") -> None:
    """Save the meeting's minutes (or, with field "agendas", its agenda) if the file is new or changed, adding
    to `counts`."""
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    if latest and latest["source_url"] == found["url"] and latest.get("posted") == found["changed"]:
        return
    # A Word (.docx) file is saved as a PDF of its text (pipeline/wordfile.py); anything else is an error.
    content, converted = wordfile.as_pdf(client.get(found["url"]).content, f"{found['url']} ({found['name']})")
    sha = hashlib.sha256(content).hexdigest()
    if latest and latest["sha256"] == sha:
        # Changed in the library, or posted again, with the same content: remember it, so it isn't downloaded again.
        latest.update(source_url=found["url"], posted=found["changed"])
        return
    doc_id = f"{sharpschool.SOURCE}-{sharpschool.posted_stamp(found['changed']) or 'undated'}-{sha[:8]}"
    storage.put(field, f"{doc_id}.pdf", content)
    doc = {
        "id": doc_id,
        "title": found["name"],
        "source_url": found["url"],
        "file": f"{doc_id}.pdf",
        "original_filename": f"{found['name']}.{found['extension'] or 'pdf'}",
        "sha256": sha,
        "bytes": len(content),
        "has_text": pdf_has_text(content),
        "posted": found["changed"],
        "posted_by": settings["source_name"],
        "posted_on": f"the {settings['source_name']} website",
        "fetched_at": stamp,
        **({"converted_from": converted} if converted else {}),
    }
    if latest and not latest.get("from_page"):
        record_change(meeting, "minutes" if field == "minutes" else "agenda", latest["id"], doc_id, stamp)
        counts["changed"] += 1
    else:
        counts["added"] += 1
    meeting.setdefault(field, []).append(doc)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    timezone_name = config["site"]["timezone"]
    now = now or datetime.now(ZoneInfo(timezone_name))
    stamp = now.isoformat(timespec="seconds")
    settings = config["sharpschool_meetings"]
    since = str(settings["since"])
    store = load_store(data_dir)
    storage = open_documents(config, data_dir)

    found, unrecognized = sharpschool.files(read_library(client, settings), settings, timezone_name)
    found = [f for f in found if since <= f["date"] <= now.date().isoformat()]

    created, listed = 0, {}
    for item in found:
        meeting = store.get(meeting_id(item))
        if meeting is None:
            meeting = new_meeting(store, item, settings, stamp)
            created += 1
        fields = {"date": item["date"], "body": settings["body"], "special": item["special"]}
        if item["start_time"]:
            fields["start_time"] = item["start_time"]
        merge(meeting, {**fields, "title": title_for(settings["body"], item["special"]), "posted_title": item["kind"],
                        "listed": True}, stamp, track=True)
        meeting["last_seen"] = stamp
        listed[meeting["id"]] = item

    errors, counts = [], {"added": 0, "changed": 0}
    limit, waiting = settings.get("max_documents_per_run", 60), Waiting()
    for meeting in sorted((store[i] for i in listed), key=lambda m: (m["date"], m["id"]), reverse=True):
        if counts["added"] + counts["changed"] >= limit:
            waiting.add(meeting["date"])
            continue
        try:
            save_minutes(client, meeting, listed[meeting["id"]], storage, settings, stamp, counts)
        except FetchError as e:
            errors.append(str(e))

    agenda_count, not_agendas, failed = 0, [], []
    if settings.get("agendas_url"):
        # A library that can't be read is an error of the run's, which keeps the minutes it saved.
        try:
            library = read_library(client, {**settings, "page_url": settings["agendas_url"]})
        except FetchError as e:
            errors.append(f"agendas: {e}")
            library = []
        agendas, not_agendas = sharpschool.agenda_files(library, settings, timezone_name)
        agendas = [a for a in agendas if a["date"] >= since]
        agenda_count = len(agendas)
        town = config.get("town", {}).get("name", "")
        tried = 0
        # A file that couldn't be read is tried again only once it's changed in the library.
        previous = json.loads((meetings_dir(data_dir) / STATUS_FILE).read_text(encoding="utf-8")) \
            if (meetings_dir(data_dir) / STATUS_FILE).exists() else {}
        unreadable = set(previous.get("unreadable", []))
        for item in sorted(agendas, key=lambda a: a["date"], reverse=True):
            meeting = board_meeting(store, settings["body"], item["date"], item["special"], town)
            if meeting and (another_sources_file(meeting, settings) or any(
                    a.get("source_url") == item["url"] and a.get("posted") == item["changed"]
                    for a in meeting.get("agendas", []))):
                continue
            if f"{item['url']} {item['changed']}" in unreadable:
                failed.append(f"{item['url']} {item['changed']}")
                continue
            # Downloads, saved or not (a file that isn't a PDF or Word file fails every time), count to the limit.
            if counts["added"] + counts["changed"] + tried >= limit:
                waiting.add(item["date"])
                continue
            if meeting is None:
                found = {"date": item["date"], "kind": "Special Meeting" if item["special"] else "Meeting",
                         "start_time": None}
                meeting = new_meeting(store, found, settings, stamp)
                merge(meeting, {"special": item["special"], "title": title_for(settings["body"], item["special"]),
                                "source_url": settings["agendas_url"], "listed": True}, stamp, track=False)
                meeting["last_seen"] = stamp
                created += 1
            before = counts["added"] + counts["changed"]
            try:
                save_minutes(client, meeting, item, storage, settings, stamp, counts, field="agendas")
            except wordfile.Unreadable as e:
                errors.append(str(e))
                failed.append(f"{item['url']} {item['changed']}")
            except FetchError as e:
                errors.append(str(e))
            tried += counts["added"] + counts["changed"] == before

    save_store(data_dir, store, config)
    status_path = meetings_dir(data_dir) / STATUS_FILE
    reported = json.loads(status_path.read_text(encoding="utf-8")).get("unrecognized", []) if status_path.exists() else []
    status = {
        "updated_at": stamp,
        "files_listed": len(found),
        "agendas_listed": agenda_count,
        "meetings_created": created,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # Files that aren't a meeting's minutes by their names: a date first, and "Minutes".
        "unrecognized": sorted(set(unrecognized)),
        # Files in the agendas library that aren't an agenda by their names: a date, and "Agenda".
        "not_agendas": sorted(set(not_agendas)),
        # Agenda files of a kind that isn't read (an old Word .doc), by address and when changed: not downloaded again.
        "unreadable": sorted(set(failed)),
        "new_unrecognized": sorted(set(unrecognized) - set(reported)),
        "errors": errors,
    }
    save_json(status_path, status)
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, "sharpschool_meetings"):
        return 0
    client = PoliteClient(config["site"]["user_agent"], delay=config["sharpschool_meetings"].get("request_delay", 2.0))
    try:
        status = run(config, client, args.data)
    except FetchError as e:
        print(f"::error::The district's library of minutes could not be read: {e}")
        return 1
    print(json.dumps(status, indent=2))
    for name in status["new_unrecognized"]:
        print(f"::warning::Not a meeting's minutes by its name: {name!r}")
    for error in status["errors"]:
        print(f"::warning::{error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
