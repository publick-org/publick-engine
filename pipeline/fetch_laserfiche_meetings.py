"""Collect every board's agendas and minutes from a town's repository on a Laserfiche public portal.

A town files its boards' agendas and minutes in its repository (see pipeline/laserfiche.py), and
the portal's search lists them. Meetings are recorded alongside the town's under data/meetings/,
as filed by [laserfiche_meetings] source_name, a meeting a board's day (its boards named in bodies
and body), so a meeting also on the town's calendar is shown once (pipeline/identity.py), with
these documents.

Each run searches for each of `names` (default "*Minutes*" and "*Agenda*"), a page of 100 entries at
a time, newest filed first, until it reaches entries filed before the newest the last run saw, less
two days (on the first run, before `since`, less 31 days, for an agenda filed weeks ahead), or
max_pages_per_run pages (default 30) of each. A listing cut short by max_pages_per_run is reported,
and the next run lists from the newest again, as this one did. Entries of meetings before `since`
are left out, and so are those of meetings more than a year ahead (a mistyped year). An entry whose
name gives no date, no kind or no board is reported (unrecognized), not guessed at.

Each meeting links its newest filed agenda and minutes at the portal's viewer (agenda_url,
minutes_url), which a reader's browser opens without signing in. With download (the default), each
is also saved, newest meeting first, until a run has saved max_documents_per_run (default 60): saved
again when a newer one is filed (a revised agenda), as a new version with the change in the
meeting's history, if its content differs. A cancelled meeting's agenda is linked, not saved. A file
that isn't a PDF is reported, not saved.

A browser check (pipeline/http.py) is never worked around. One met by a search stops the run. One met
by a download stops the run's downloads: the meetings stay recorded, their agendas and minutes linked,
and no file is asked for again for BLOCKED_DAYS (downloads_blocked in meetings/laserfiche_status.json);
then one is, to see whether the portal still checks. Rockport's portal (portal.laserfiche.com) checks
every download, so its table sets download = false.

Usage:
    python -m pipeline.fetch_laserfiche_meetings [--town rockport-ma]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import dates, laserfiche
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.fetch_meetings import (
    load_store, meetings_dir, merge, pdf_has_text, record_change, save_json, save_store, slugify, unique_slug,
)
from pipeline.filelist import title_for
from pipeline.http import FetchError, PoliteClient, is_browser_check
from pipeline.waiting import Waiting

STATUS_FILE = "laserfiche_status.json"
# How far back of the newest entry the last run saw a run lists from: an entry filed as the last run listed.
OVERLAP = timedelta(days=2)
# How far before `since` the first run lists from: an agenda is filed weeks before its meeting.
FIRST_RUN_BACK = timedelta(days=31)
# How far ahead a meeting may be: further is a mistyped year ("12-1-2062").
AHEAD = timedelta(days=366)
# How long no file is asked for once a download met a browser check.
BLOCKED_DAYS = 30
KINDS = ("agenda", "minutes")


class Blocked(FetchError):
    """The portal answered with a browser check: never read around one."""


def stop_at_browser_check(response, *args, **kwargs):
    """A response hook: a browser check raises Blocked, before the client takes it for a refusal."""
    if is_browser_check(response):
        raise Blocked(f"{response.url}: answered with a browser check", response.status_code)


def meeting_id(found: dict) -> str:
    return f"{laserfiche.SOURCE}-{found['date']}-{slugify(found['body'])}"


def new_meeting(store: dict, found: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": meeting_id(found),
        "source": laserfiche.SOURCE,
        "source_url": laserfiche.page_url(settings),
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{found['date']}-{slugify(found['body'])}", store),
        "date": found["date"],
        "body": found["body"],
        "start_time": found["start_time"],
        "end_time": None,
        "status": found["status"] or "scheduled",
    }
    store[meeting["id"]] = meeting
    return meeting


def list_entries(client, settings: dict, name: str, cutoff: str, max_pages: int) -> tuple[list[dict], int, bool]:
    """A search's entries filed from `cutoff` on, newest first; the pages read; and whether it reached `cutoff`
    (or the search's end) within max_pages."""
    found, start, pages = [], 0, 0
    url = laserfiche.search_url(settings)
    while pages < max_pages:
        response = client.post_json(url, laserfiche.search_body(settings, name, start))
        pages += 1
        if is_browser_check(response):
            raise Blocked(f"{url}: answered with a browser check", getattr(response, "status_code", None))
        try:
            page, total = laserfiche.entries(response.json())
        except ValueError as e:
            raise FetchError(f"{url} ({laserfiche.query(name)}): {e}") from None
        found += [e for e in page if e["created"] >= cutoff]
        start += laserfiche.PAGE_SIZE
        if not page or start >= total or any(e["created"] and e["created"] < cutoff for e in page):
            return found, pages, True
    return found, pages, False


def newest(meeting: dict, kind: str) -> str | None:
    """The id of the meeting's newest filed entry of a kind (the higher id, of two filed at once)."""
    found = [(e["created"], int(i), i) for i, e in meeting.get("entries", {}).items() if e["kind"] == kind]
    return max(found)[2] if found else None


def record(store: dict, found: dict, entry: dict, settings: dict, stamp: str) -> tuple[dict, bool]:
    """Record an entry in its meeting's, and the meeting's fields from its newest entries. Returns the meeting,
    and whether it's new."""
    meeting = store.get(meeting_id(found))
    created = meeting is None
    if created:
        meeting = new_meeting(store, found, settings, stamp)
    meeting.setdefault("entries", {})[entry["id"]] = {"kind": found["kind"], "name": entry["name"],
                                                      "created": entry["created"], "special": found["special"],
                                                      "start_time": found["start_time"], "status": found["status"]}
    entries = meeting["entries"]
    agenda, minutes = newest(meeting, "agenda"), newest(meeting, "minutes")
    special = any(e["special"] for e in entries.values())
    fields = {"date": found["date"], "body": found["body"], "special": special,
              "title": title_for(found["body"], special), "posted_title": entries[agenda or minutes]["name"],
              "listed": True}
    if agenda:
        url = laserfiche.viewer_url(settings, agenda)
        fields.update(status=entries[agenda]["status"] or "scheduled", agenda_url=url, documents_url=url)
        if entries[agenda]["start_time"]:
            fields["start_time"] = entries[agenda]["start_time"]
    if minutes:
        fields["minutes_url"] = laserfiche.viewer_url(settings, minutes)
    merge(meeting, fields, stamp, track=True)
    meeting["last_seen"] = stamp
    return meeting, created


def to_save(meeting: dict, kind: str) -> str | None:
    """The entry of a kind to save for a meeting: its newest filed, unless it's saved; a cancelled meeting's agenda
    isn't saved."""
    if kind == "agenda" and meeting.get("status") == "cancelled":
        return None
    wanted = newest(meeting, kind)
    saved = meeting.get("agendas" if kind == "agenda" else "minutes", [])
    return wanted if wanted and not any(d.get("entry_id") == wanted for d in saved) else None


def save_file(client, meeting: dict, kind: str, entry: str, storage, settings: dict, stamp: str,
              counts: dict) -> None:
    """Save an entry's file as the meeting's newest of its kind, adding to `counts`."""
    field = "agendas" if kind == "agenda" else "minutes"
    url = laserfiche.file_url(settings, entry)
    response = client.get(url)
    if is_browser_check(response):
        raise Blocked(f"{url}: answered with a browser check", getattr(response, "status_code", None))
    content = response.content
    name = meeting["entries"][entry]["name"]
    if not content.startswith(b"%PDF"):
        raise FetchError(f"{url} ({name}): not a PDF")
    docs = meeting.get(field, [])
    latest = docs[-1] if docs else None
    sha = hashlib.sha256(content).hexdigest()
    if latest and latest["sha256"] == sha:
        # Filed again with the same content: remember it, so it isn't downloaded again.
        latest.update(entry_id=entry, source_url=laserfiche.viewer_url(settings, entry))
        return
    doc_id = f"{laserfiche.SOURCE}-{entry}-{sha[:8]}"
    storage.put(field, f"{doc_id}.pdf", content)
    doc = {
        "id": doc_id,
        "entry_id": entry,
        "title": name,
        "source_url": laserfiche.viewer_url(settings, entry),
        "file": f"{doc_id}.pdf",
        "original_filename": f"{name}.pdf",
        "sha256": sha,
        "bytes": len(content),
        "has_text": pdf_has_text(content),
        "posted": meeting["entries"][entry]["created"],
        "posted_by": settings["source_name"],
        "posted_on": f"the {settings['source_name']} Laserfiche portal",
        "fetched_at": stamp,
    }
    if latest:
        record_change(meeting, kind, latest["id"], doc_id, stamp)
        counts["changed"] += 1
    else:
        counts["added"] += 1
    meeting.setdefault(field, []).append(doc)


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    now = now or datetime.now(ZoneInfo(config["site"]["timezone"]))
    stamp = now.isoformat(timespec="seconds")
    today = now.date()
    settings = config["laserfiche_meetings"]
    since = str(settings["since"])
    latest_day = (today + AHEAD).isoformat()
    store = load_store(data_dir)
    status_path = meetings_dir(data_dir) / STATUS_FILE
    previous = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    session = getattr(client, "session", None)
    if session is not None:
        session.hooks["response"].append(stop_at_browser_check)

    seen = previous.get("newest_filed")
    cutoff = ((datetime.fromisoformat(seen) - OVERLAP).isoformat() if seen
              else (date.fromisoformat(since) - FIRST_RUN_BACK).isoformat())
    max_pages = settings.get("max_pages_per_run", 30)
    listed, pages, cut_short, errors = [], 0, [], []
    for name in settings.get("names", list(laserfiche.NAMES)):
        found, read, complete = list_entries(client, settings, name, cutoff, max_pages)
        listed += found
        pages += read
        if not complete:
            cut_short.append(name)
            errors.append(f"{laserfiche.query(name)}: {read} pages read, the most a run reads (max_pages_per_run), "
                          f"before reaching entries filed before {cutoff[:10]}: listed again from the newest next run")

    entries = list({e["id"]: e for e in listed}.values())
    unrecognized, undated, created, touched = set(), set(), 0, {}
    for entry in entries:
        found = laserfiche.parse_entry(entry, settings)
        if found is None:
            name = laserfiche.plain(entry["name"])
            if laserfiche.excluded(name, settings) or not laserfiche.kind_of(name):
                continue
            if dates.find_date(name):
                unrecognized.add(laserfiche.board_words(name))
            else:
                undated.add(entry["name"])
            continue
        if not since <= found["date"] <= latest_day:
            continue
        meeting, new = record(store, found, entry, settings, stamp)
        created += new
        touched[meeting["id"]] = meeting

    counts, waiting = {"added": 0, "changed": 0}, Waiting()
    blocked = previous.get("downloads_blocked")
    if blocked and today.isoformat() >= blocked["until"]:
        blocked = None   # long enough: one file is asked for, to see whether the portal still checks
    if settings.get("download", True) and not blocked:
        limit = settings.get("max_documents_per_run", 60)
        storage = open_documents(config, data_dir)
        meetings = sorted((m for m in store.values() if m.get("source") == laserfiche.SOURCE and m["date"] >= since),
                          key=lambda m: (m["date"], m["id"]), reverse=True)
        for meeting in meetings:
            for kind in KINDS:
                entry = to_save(meeting, kind)
                if not entry:
                    continue
                if blocked or counts["added"] + counts["changed"] >= limit:
                    waiting.add(meeting["date"])
                    continue
                try:
                    save_file(client, meeting, kind, entry, storage, settings, stamp, counts)
                except Blocked as e:
                    until = (today + timedelta(days=BLOCKED_DAYS)).isoformat()
                    blocked = {"at": stamp, "url": laserfiche.file_url(settings, entry), "until": until}
                    errors.append(f"{e}: never worked around; the agendas and minutes are linked, and no file is "
                                  f"asked for before {until} (set download = false if the portal always checks)")
                    waiting.add(meeting["date"])
                except FetchError as e:
                    errors.append(str(e))

    save_store(data_dir, store, config)
    newest_filed = max((e["created"] for e in entries if e["created"]), default=seen)
    reported = previous.get("unrecognized", [])
    status = {
        "updated_at": stamp,
        # The newest entry listed: the next run lists from two days before it. Not moved on when a listing was cut
        # short, so the next run lists that one again from the newest.
        "newest_filed": seen if cut_short else newest_filed,
        "entries_listed": len(entries),
        "pages_read": pages,
        "meetings_created": created,
        "meetings_listed": len(touched),
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # What names with a date and a kind say beyond them, where they name no board in bodies (nor is there a body).
        "unrecognized": sorted(unrecognized),
        "new_unrecognized": sorted(unrecognized - set(reported)),
        # Agendas and minutes whose names give no date.
        "undated": sorted(undated),
        "downloads_blocked": blocked,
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
    if not configured(config, "laserfiche_meetings"):
        return 0
    client = PoliteClient(config["site"]["user_agent"], delay=config["laserfiche_meetings"].get("request_delay", 2.0),
                          timeout=90.0)
    try:
        status = run(config, client, args.data)
    except FetchError as e:
        print(f"::error::The town's Laserfiche repository could not be read: {e}")
        return 1
    print(json.dumps(status, indent=2))
    for name in status["new_unrecognized"]:
        print(f"::warning::No listed board for {name!r}")
    for error in status["errors"]:
        print(f"::warning::{error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
