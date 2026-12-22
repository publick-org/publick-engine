"""Collect posted meeting minutes from the city's Archive Center or Agenda Center.

One request to the Archive Center's main page lists the newest documents in
every board's collection: those most recently posted, 15 a collection. A
collection's own page lists them all, and with [archive]
max_collections_per_run (none by default; the archive's listing pass reads
every one) a run reads that page for each collection whose start date the
main page's list may not reach. Minutes dated on or after the configured start
date are downloaded, saved under data/meetings/minutes/ (or in the town's
bucket; see pipeline/documents.py), and attached to the
matching meeting in data/meetings/meetings.json. A meeting that was never on
the calendar feed (usually because it predates this site) gets a record
built from its minutes. With [archive] agendas_since, the agenda collections'
agendas dated on or after it are saved too, each as the agenda of its board's
meeting that day, for a town whose calendar doesn't link its agendas. The
packets the collections list apart from the agendas (a board's packet
collection, or packets filed among its agendas) are linked on their board's
meeting that day, from agendas_since (else minutes_since) on, for the document
archive to keep (pipeline/packets.py); one that no recorded meeting matches is
counted in the run's summary (packets), not guessed at.

A town with an Agenda Center ([meetings.agenda_center]), a CivicClerk portal
([meetings.civicclerk]), a Legistar system ([meetings.legistar]), a PrimeGov portal
([meetings.primegov]) or a documents page of every board's files
([meetings.file_list]) lists each meeting's minutes with its agenda;
pipeline.fetch_meetings records the link, and this downloads the minutes of
meetings since the table's `since` date (a town with [meetings] documents =
false downloads none).

A run saves at most max_minutes_per_run of each linked table's minutes (and
[archive] max_agendas_per_run agendas; the Archive Center's minutes are all
saved), newest first. What it leaves for a later run is
counted in data/meetings/minutes_status.json, as "minutes_waiting" and
"agendas_waiting" (pipeline.waiting).

A file that fails to download is kept in the status's failed_files (pipeline/revize.py Tries), by address. One that
has failed TRIES times in a row isn't asked for again until RETRY_GIVEN_UP_DAYS after its last try (for good, once
it's gone: HTTP 404, 410), so a link that always fails doesn't take a place in each run's batch, nor count among
the minutes waiting; it's reported where files given up stop the files from downloading (downloads_failing).

Usage:
    python -m pipeline.fetch_minutes [--town gloucester]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import civicplus, documents_missing, meeting_status, packets, revize, wordfile
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.fetch_meetings import fetch_agenda, normalize_body
from pipeline.files import save_json
from pipeline.meeting_store import (add_document, load_store, meetings_dir, record_change, save_document, save_store,
                                    slugify, unique_slug)
from pipeline.http import DOWNLOADS_FAILING, BrowserCheck, FetchError, Refused, note_failed_source, vendor_client
from pipeline.waiting import Waiting


def body_for(collection_name: str, config: dict) -> str:
    body, _ = civicplus.collection_body(collection_name)
    body = normalize_body(body, config["archive"].get("aliases", {}))
    return normalize_body(body, config["meetings"].get("aliases", {}))


def find_meeting(store: dict, body: str, date: str, title: str, ambiguous: list | None = None) -> dict | None:
    """The recorded meeting of this body on this date. A subcommittee's minutes
    match a subcommittee meeting when there is one; of several, minutes go with one
    that may have taken place (meeting_status.still_on) rather than one called off,
    taken off its listing, or doubtful.
    Several still left are noted in `ambiguous`, and the first is taken."""
    candidates = [m for m in store.values() if m["date"] == date and slugify(m["body"]) == slugify(body)]
    if len(candidates) > 1:
        sub = "subcommittee" in title.lower()
        preferred = [m for m in candidates if ("subcommittee" in m.get("title", "").lower()) == sub]
        candidates = preferred or candidates
    if len(candidates) > 1:
        candidates = [m for m in candidates if meeting_status.still_on(m)] or candidates
        if len(candidates) > 1 and ambiguous is not None:
            ambiguous.append(f"{title!r} ({body}, {date}): {len(candidates)} meetings that day could be its; "
                             f"attached to {candidates[0]['id']}, not {', '.join(m['id'] for m in candidates[1:])}")
    return candidates[0] if candidates else None


def new_meeting_from_archive(store: dict, item: dict, body: str, stamp: str) -> dict:
    """A record for a meeting only the Archive Center's minutes or agenda tell of."""
    title = body + (" Subcommittee Meeting" if subcommittee(item["title"], body) else "")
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


def failed_tries(data_dir: Path, today: str) -> revize.Tries:
    """The addresses that failed in the last run (minutes_status.json's failed_files), to go on counting."""
    try:
        last = json.loads((meetings_dir(data_dir) / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    return revize.Tries(last.get("failed_files") if isinstance(last, dict) else None, today)


def download_document(client, item: dict, storage, stamp: str) -> dict:
    """Download a minutes file, save it as a PDF (a Word file as a PDF of its text), and return its record."""
    response = client.get(item["url"])
    content, converted = response.content, None
    if wordfile.is_docx(content):
        # Saved as a PDF of its text (pipeline/wordfile.py); the page links the city's own file too.
        content, converted = wordfile.to_pdf(content), "docx"
    if not content.startswith(b"%PDF"):
        raise FetchError(f"{item['url']}: not a PDF or a Word (.docx) file")
    disposition = response.headers.get("content-disposition", "")
    filename = re.search(r'filename="?([^";]+)', disposition)
    return save_document(storage, "minutes", item["id"], content, stamp, title=item["title"], source_url=item["url"],
                         original_filename=filename.group(1).strip() if filename else None,
                         **({"converted_from": converted} if converted else {}))


def run(config: dict, client, data_dir: Path, now: datetime | None = None, tries: revize.Tries | None = None) -> dict:
    tz = ZoneInfo(config["site"]["timezone"])
    now = now or datetime.now(tz)
    stamp = now.isoformat(timespec="seconds")
    # The files that failed to download, by address, kept from run to run (`tries`, shared with run_linked()).
    tries = tries if tries is not None else failed_tries(data_dir, now.date().isoformat())
    settings = config["archive"]
    # The Archive Center's site: [archive] base_url where [meetings] names none (a town whose other reader is a
    # portal), else [meetings]'.
    base_url = settings.get("base_url") or config["meetings"]["base_url"]
    since = settings["minutes_since"]

    page = client.get(base_url.rstrip("/") + "/" + settings["index"].lstrip("/"))
    collections = civicplus.parse_archive_index(page.text, base_url)
    errors = []
    read = read_collections(client, collections, settings, base_url, errors)
    store = load_store(data_dir)
    storage = open_documents(config, data_dir)
    known = {doc["id"] for m in store.values() for doc in m.get("minutes", [])}

    minutes = [c for c in collections if civicplus.collection_body(c["name"])[1] == "minutes"]
    # Retitled items first, so new minutes posted with them find their meetings on the right days.
    redated = sum(redate(store, item, stamp) for c in minutes for item in c["items"]
                  if item["id"] in known and item["date"] and item["date"] >= since)
    added, created, ambiguous = 0, 0, []
    for collection in minutes:
        body = board_name(store, body_for(collection["name"], config))
        for item in collection["items"]:
            if not item["date"] or item["date"] < since or item["id"] in known:
                continue
            tries.seen(item["url"])
            if tries.given_up(item["url"]):
                continue   # failed every try: asked for again a week after its last (revize.Tries)
            try:
                doc = download_document(client, item, storage, stamp)
            except FetchError as e:
                errors.append(str(e))
                tries.failed(item["url"], e)
                continue
            tries.worked(item["url"])
            meeting = find_meeting(store, body, item["date"], item["title"], ambiguous)
            if meeting is None:
                meeting = new_meeting_from_archive(store, item, body, stamp)
                created += 1
            add_document(meeting, "minutes", "minutes", doc, stamp)
            known.add(item["id"])
            added += 1

    agendas = save_agendas(config, client, collections, store, storage, stamp, errors, tries) if settings.get("agendas_since") else {}
    packets_found = attach_packets(config, collections, store, str(settings.get("agendas_since") or since))
    save_store(data_dir, store, config)
    return {"minutes_added": added, "meetings_created": created, "meetings_redated": redated, **agendas, **read,
            # The packets the collections list apart from the agendas (pipeline/packets.py), and those skipped.
            "packets": packets_found,
            # Minutes that more than one meeting of their board that day could go with: check these by hand.
            "ambiguous_minutes": ambiguous, "errors": errors + tries.notes,
            **({"failed_files": tries.kept()} if tries.kept() else {})}


# How many collections a run reads in full ([archive] max_collections_per_run): none in a daily run, whose window
# the main page's newest items cover; the archive's listing pass (pipeline/archive_listing.py) reads them all.
DEFAULT_MAX_COLLECTIONS_PER_RUN = 0


def read_collections(client, collections: list[dict], settings: dict, base_url: str, errors: list[str]) -> dict:
    """Read in full, from its own page (civicplus.collection_url), each minutes collection, and each agenda
    collection with [archive] agendas_since, whose items from its start the main page may leave out
    (civicplus.collection_truncated), up to max_collections_per_run (default DEFAULT_MAX_COLLECTIONS_PER_RUN), and
    give it every item: the page's, with any the main page lists that it doesn't. A page that can't be read keeps the
    main page's items and is an error of the run's; a browser check or refusal stops the run, as the main page's
    would. A page that lists fewer items than the main page does for its collection is taken as one that couldn't be
    read (a layout this doesn't know). Returns the counts read, failed and left for the summary; collections_failed
    makes the run's exit status 1, so the archive's listing pass tries its step again later rather than counting it
    done."""
    starts = {"minutes": str(settings["minutes_since"])}
    if settings.get("agendas_since"):
        starts["agendas"] = str(settings["agendas_since"])
    most = civicplus.index_items(collections)
    due = [c for c in collections if (start := starts.get(civicplus.collection_body(c["name"])[1]))
           and civicplus.collection_truncated(c, start, most)]
    limit = settings.get("max_collections_per_run", DEFAULT_MAX_COLLECTIONS_PER_RUN)
    if not due or not limit:
        return {}
    read, failed = 0, 0
    for collection in due[:limit]:
        url = civicplus.collection_url(base_url, collection["id"])
        try:
            items = civicplus.parse_archive_collection(client.get(url).text, base_url)
        except (BrowserCheck, Refused):
            raise
        except FetchError as e:
            errors.append(f"{collection['name']}: {e}")
            failed += 1
            continue
        if len(items) < len(collection["items"]):
            errors.append(f"{collection['name']}: {url} lists {len(items)} items, fewer than the main page's "
                          f"{len(collection['items'])}: its layout isn't read")
            failed += 1
            continue
        listed = {i["id"] for i in items}
        collection["items"] = items + [i for i in collection["items"] if i["id"] not in listed]
        read += 1
    return {"collections_read": read, "collections_failed": failed, "collections_not_read": max(len(due) - limit, 0)}


def redate(store: dict, item: dict, stamp: str) -> bool:
    """Date a meeting known only from an Archive Center item's minutes as the item's title now does, where the
    city has retitled it for another day since ("November 16, 2026", then "November 10, 2026": the minutes' own
    first page says the 10th). Only a meeting built from this item (new_meeting_from_archive) with nothing else
    on it: a calendar's date stands, and so does a meeting with an agenda of its own. The dates it had before are
    kept in its titled_dates, not its history: the meeting didn't move, its minutes were misdated, so its page
    doesn't say it moved. identity.py joins it to the board's meeting that day, if there's one it would have
    been, and its old address leads there. It reads only the index page each run reads already, and it follows
    the title, so a second run changes nothing. Returns whether it was redated."""
    meeting = store.get(f"archive-{item['id']}")
    if (not meeting or meeting.get("source") != "archive" or meeting["date"] == item["date"] or meeting.get("agendas")
            or [d["id"] for d in meeting.get("minutes", [])] != [item["id"]]):
        return False
    meeting.setdefault("titled_dates", []).append({"at": stamp, "date": meeting["date"]})
    meeting["date"] = item["date"]
    return True


# An item of an agenda collection posted to say the meeting won't be held: the word first or last
# ("CANCELED: Conservation Commission Agenda", "... Agenda - November 12 - CANCELLED"), not an agenda
# item ("Cancellation of Taxes") or a mention ("rescheduled from the cancelled meeting").
CANCELLED_ITEM = re.compile(r"^\W*cancel+(?:ed|ation)\b|\bcancel+ed\W*$", re.I)
# Items of an agenda collection that aren't a meeting's agenda (minutes, packets, presentations), unless
# the title says it's the agenda ("Agenda & Packet", "Agenda - approve minutes").
NOT_AN_AGENDA = re.compile(r"\b(?:minutes|packets?|presentations?)\b", re.I)
AGENDA_WORD = re.compile(r"\bagenda", re.I)
DEFAULT_MAX_AGENDAS_PER_RUN = 60
# Under data/meetings/: what the last run left for the next (pipeline.waiting).
STATUS_FILE = "minutes_status.json"


def subcommittee(title: str, body: str) -> bool:
    """Whether a title names a subcommittee of the board, beyond what the board's own name says."""
    return "subcommittee" in title.lower() and "subcommittee" not in body.lower()


def archive_meeting(store: dict, body: str, date: str, title: str) -> dict | None:
    """The recorded meeting of this board that day that an Archive Center item titled title goes with:
    its subcommittee's when the title names a subcommittee, otherwise the board's own."""
    sub = subcommittee(title, body)
    return next((m for m in store.values() if m["date"] == date and slugify(m["body"]) == slugify(body)
                 and subcommittee(m.get("title", ""), m["body"]) == sub), None)


def posted_elsewhere(store: dict, body: str, date: str, title: str) -> bool:
    """Whether the meeting an item goes with (the board's, or its subcommittee's) has an agenda from
    another source that day (the calendar's own link to another site, a CivicClerk portal), saved or only
    linked: that source posts the board's agendas, and an Archive Center copy isn't a revision of it. An agenda
    typed into a calendar event's page (fetch_meetings.save_page_agenda) isn't one: the file takes its place."""
    def elsewhere(url):
        return bool(url) and "Archive.aspx" not in url
    sub = subcommittee(title, body)
    return any(elsewhere(m.get("agenda_url")) or any(elsewhere(a.get("source_url")) for a in m.get("agendas", [])
                                                      if not a.get("from_page"))
               for m in store.values() if m["date"] == date and slugify(m["body"]) == slugify(body)
               and subcommittee(m.get("title", ""), m["body"]) == sub)


def board_name(store: dict, body: str) -> str:
    """The board a collection names, as the town's other sources name it: "Planning Board Meeting"
    ("Planning Board Meeting Agendas", "Planning Board Meeting Minutes") is the Planning Board when the
    store knows that board and not the other; "Town Meeting" stays Town Meeting."""
    short = re.sub(r"\s+Meeting$", "", body, flags=re.I)
    if short == body:
        return body
    known = {slugify(m["body"]) for m in store.values()}
    return short if slugify(short) in known and slugify(body) not in known else body


def wanted_item(item: dict) -> bool:
    title = item["title"]
    return not NOT_AN_AGENDA.search(title) or bool(AGENDA_WORD.search(title))


def packet_items(collections: list[dict], config: dict, since: str) -> list[dict]:
    """The packets the Archive Center lists apart from the agendas, dated since or later, each with its board and
    date for packets.attach(): every item of a board's packet collection ("Select Board Agenda Packets"), and an
    item of its agenda collection that names a packet and not the agenda ("December 3, 2026 Packet", beside
    "December 3, 2026 Agenda"). An item that names both is the agenda ("Agenda/Info Packet"), as save_agendas()
    takes it. A collection that names no board ("2026 Packets") gives none."""
    found = []
    for collection in collections:
        kind = civicplus.collection_body(collection["name"])[1]
        if kind not in ("packets", "agendas"):
            continue
        body = body_for(collection["name"], config)
        if not re.search(r"[^\W\d_]", body):
            continue
        for item in collection["items"]:
            title = item["title"]
            if kind == "agendas" and not (packets.is_packet(title) and not AGENDA_WORD.search(title)):
                continue
            if CANCELLED_ITEM.search(title) or (item["date"] and item["date"] < since):
                continue
            found.append({"board": body, "date": item["date"], "url": item["url"], "title": title,
                          "special": bool(re.search(r"\bspecial\b", title, re.I)) or None})
    return found


def attach_packets(config: dict, collections: list[dict], store: dict, since: str) -> dict:
    """Link each packet the Archive Center lists apart from the agendas (packet_items()) on its board's meeting that
    day (packets.attach()), for the document archive to keep; nothing is downloaded here. Returns attach()'s
    counts."""
    town = config.get("town", {}).get("name", "")
    return packets.attach(store, [{**p, "board": board_name(store, p["board"])}
                                  for p in packet_items(collections, config, since)], town)


def posted_number(agenda: dict) -> int | None:
    """An Archive Center agenda's item number (its ADID), which the city numbers in the order it posts."""
    number = agenda.get("revision_of", agenda["id"])
    return int(number) if number.isdigit() else None


def save_agendas(config: dict, client, collections: list[dict], store: dict, storage, stamp: str,
                 errors: list[str], tries: revize.Tries | None = None) -> dict:
    """Save the agenda collections' agendas dated on or after [archive] agendas_since, each as the
    agenda of its board's recorded meeting that day (archive_meeting), unless another source posted that
    meeting's agenda (posted_elsewhere, which holds when that source was recorded first: a town's daily run
    reads its calendars and portals before its Archive Center). A meeting with no record (one the calendar
    didn't list, before its minutes are posted) gets one, as its minutes would give it. Minutes, packets and
    presentations filed with the agendas are left out, and so are items agenda_exclude matches (another
    board's agendas filed in the collection). A cancellation notice marks a meeting recorded from the
    Archive Center cancelled. A collection lists each board's newest items; the newest
    max_agendas_per_run (default 60) not yet saved are downloaded a run, and the rest wait for the next.
    The items are read in the order they were posted, so an agenda revised under a new number is the
    meeting's latest, and an older posting read afterwards isn't saved over it; one replaced under its own
    number is downloaded again in the days before the meeting (fetch_agenda's recheck)."""
    tries = tries if tries is not None else revize.Tries({}, stamp[:10])
    settings = config["archive"]
    since = str(settings["agendas_since"])
    exclude = re.compile(settings["agenda_exclude"], re.I) if settings.get("agenda_exclude") else None
    wanted, cancelled, undated = [], [], 0
    for collection in collections:
        if civicplus.collection_body(collection["name"])[1] != "agendas":
            continue
        body = board_name(store, body_for(collection["name"], config))
        if not re.search(r"[^\W\d_]", body):
            continue  # "Agendas", "2024 Agendas": no board's name
        for item in collection["items"]:
            if not item["date"]:
                undated += 1
            elif item["date"] >= since and wanted_item(item) and not (exclude and exclude.search(item["title"])):
                (cancelled if CANCELLED_ITEM.search(item["title"]) else wanted).append((item, body))

    marked = 0
    for item, body in cancelled:
        sub = subcommittee(item["title"], body)
        for meeting in store.values():
            if (meeting.get("source") == "archive" and meeting["date"] == item["date"] and meeting["status"] != "cancelled"
                    and slugify(meeting["body"]) == slugify(body) and subcommittee(meeting["title"], meeting["body"]) == sub):
                record_change(meeting, "status", meeting["status"], "cancelled", stamp)
                meeting["status"] = "cancelled"
                marked += 1

    def to_save(item: dict, body: str) -> bool:
        """Whether an item not saved yet would be: its meeting's agenda isn't another source's, or a later
        posting's, and the item isn't recorded under an earlier date."""
        if posted_elsewhere(store, body, item["date"], item["title"]) or f"archive-{item['id']}" in store:
            return False
        meeting = archive_meeting(store, body, item["date"], item["title"])
        numbers = [n for n in map(posted_number, meeting.get("agendas", [])) if n is not None] if meeting else []
        return not numbers or max(numbers) < int(item["id"])

    saved = {posted_number(a) for m in store.values() for a in m.get("agendas", [])}
    for item, _ in wanted:
        tries.seen(item["url"])
    # An agenda that failed every try waits a week after its last (revize.Tries), not taking a place in each batch.
    new = sorted((w for w in wanted if int(w[0]["id"]) not in saved and not tries.given_up(w[0]["url"]) and to_save(*w)),
                 key=lambda w: int(w[0]["id"]), reverse=True)
    batch = new[:settings.get("max_agendas_per_run", DEFAULT_MAX_AGENDAS_PER_RUN)]
    chosen = {w[0]["id"] for w in batch}
    left = Waiting()
    for item, _ in new[len(batch):]:
        left.add(item["date"])
    added, created = 0, 0
    for item, body in sorted((w for w in wanted if int(w[0]["id"]) in saved or w[0]["id"] in chosen),
                             key=lambda w: int(w[0]["id"])):
        if posted_elsewhere(store, body, item["date"], item["title"]):
            continue
        meeting = archive_meeting(store, body, item["date"], item["title"])
        details = {"agenda_id": item["id"], "agenda_url": item["url"]}
        if tries.given_up(item["url"]):
            continue
        try:
            if meeting is None:
                pending = new_meeting_from_archive({}, item, body, stamp)
                if pending["id"] in store:
                    continue  # recorded under this item's earlier date: the city redated it
                # Recorded once its agenda is saved, so a file that isn't one leaves no record behind.
                fetch_agenda(client, pending, details, storage, stamp)
                pending["slug"] = unique_slug(pending["slug"], store)
                store[pending["id"]] = pending
                created += 1
                added += 1
                tries.worked(item["url"])
                continue
            numbers = [n for n in map(posted_number, meeting.get("agendas", [])) if n is not None]
            if numbers and max(numbers) > int(item["id"]):
                continue  # an earlier posting than the meeting's latest agenda
            before = len(meeting.get("agendas", []))
            fetch_agenda(client, meeting, details, storage, stamp, recheck=True)
            added += len(meeting.get("agendas", [])) > before
            tries.worked(item["url"])
        except FetchError as e:
            errors.append(str(e))
            if getattr(e, "file_url", None) == item["url"]:
                tries.failed(item["url"], e)
    return {"agendas_added": added, **left.status("agendas"), "meetings_created_from_agendas": created,
            "meetings_cancelled_from_agendas": marked, "agenda_items_undated": undated}


# Meeting sources whose listings link each meeting's minutes, by the [meetings]
# table that configures them. Each table's `since` is where minutes start.
LINKED = {"agendacenter": "agenda_center", "civicclerk": "civicclerk", "legistar": "legistar", "primegov": "primegov",
          "filelist": "file_list"}


def run_linked(config: dict, client, data_dir: Path, now: datetime | None = None,
               tries: revize.Tries | None = None) -> dict:
    """Download the minutes that Agenda Center, CivicClerk, Legistar, PrimeGov and file list meetings link to,
    for meetings since each source's `since`, newest first, up to
    max_minutes_per_run (default 60) per source a run. Minutes republished under
    a new number replace the old ones, and the change is recorded. A link that failed every try (`tries`,
    revize.Tries) isn't in the batch, nor counted waiting, until a week after its last try."""
    tz = ZoneInfo(config["site"]["timezone"])
    now = now or datetime.now(tz)
    stamp = now.isoformat(timespec="seconds")
    tries = tries if tries is not None else failed_tries(data_dir, now.date().isoformat())
    tables = {source: config["meetings"][table] for source, table in LINKED.items() if table in config["meetings"]}
    store = load_store(data_dir)
    storage = open_documents(config, data_dir)

    def minutes_id(meeting):
        # Agenda Center minutes are named for the meeting's agenda number.
        return meeting.get("minutes_id") or f"agendacenter-{meeting['id'].removeprefix('agendacenter-')}"

    added, left, errors = 0, Waiting(), []
    for source, settings in tables.items():
        waiting = sorted((m for m in store.values() if m.get("source") == source and m.get("minutes_url")
                          and m["date"] >= settings["since"]
                          and minutes_id(m) not in {d["id"] for d in m.get("minutes", [])}),
                         key=lambda m: m["date"], reverse=True)
        for meeting in waiting:
            tries.seen(meeting["minutes_url"])
        # A link that fails on every try would take a place in each run's batch, and keep the count above 0.
        waiting = [m for m in waiting if not tries.given_up(m["minutes_url"])]
        # The first run can find months of minutes; the rest come on later runs.
        batch = waiting[:settings.get("max_minutes_per_run", 60)]
        for meeting in batch:
            item = {"id": minutes_id(meeting), "title": meeting.get("posted_title") or meeting["title"],
                    "url": meeting["minutes_url"]}
            try:
                doc = download_document(client, item, storage, stamp)
            except FetchError as e:
                errors.append(str(e))
                tries.failed(item["url"], e)
                continue
            tries.worked(item["url"])
            add_document(meeting, "minutes", "minutes", doc, stamp)
            added += 1
        for meeting in waiting[len(batch):]:
            left.add(meeting["date"])
    save_store(data_dir, store, config)
    return {"minutes_added": added, **left.status("minutes"), "errors": errors + tries.notes,
            **({"failed_files": tries.kept()} if tries.kept() else {})}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    config = load_config(args.town)
    meetings = config.get("meetings", {})
    linked = meetings.get("documents", True) and any(table in meetings for table in LINKED.values())
    status_path = meetings_dir(args.data) / STATUS_FILE
    if not linked and not configured(config, "archive"):
        # Nothing to collect, and nothing waiting: written all the same, so every run leaves its own status.
        write_status(args.data, [])
        return 0
    client = vendor_client(None, config["site"]["user_agent"], settings=config["meetings"], delay=3.0)
    summaries, failed = [], False
    # The files that failed to download, kept from run to run: both readers count on the same record.
    tries = failed_tries(args.data, datetime.now(ZoneInfo(config["site"]["timezone"])).date().isoformat())
    if "archive" in config:
        try:
            summaries.append(run(config, client, args.data, tries=tries))
        except FetchError as e:
            print(f"::error::Archive Center could not be fetched: {e}")
            failed = True
            # Its agendas still wait as the last run counted them; the linked sources are still read.
            try:
                last = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                last = {}
            last = last if isinstance(last, dict) else {}
            waiting = last.get("agendas_waiting") if isinstance(last.get("agendas_waiting"), int) else 0
            summaries.append({"agendas_waiting": waiting, "waiting_newest": last.get("agendas_newest") if waiting else None,
                              "incomplete": True, "errors": [f"Archive Center could not be fetched: {e}"],
                              "failed_files": tries.kept()})
    # A collection page that couldn't be read fails the run (read_collections), its minutes saved all the same.
    failed = failed or any(s.get("collections_failed") for s in summaries)
    if linked:
        summaries.append(run_linked(config, client, args.data, tries=tries))
    status = write_status(args.data, summaries)
    # The files given up on, against the town's own record of what it saves (documents_missing.downloads_failing()).
    try:
        downloads = documents_missing.downloads_failing(revize.given_up_files(status["failed_files"]),
                                                        list(load_store(args.data).values()), tries.today)
    except Exception as e:  # a record it can't judge never costs the run what it read
        print(f"::warning::Couldn't judge whether the files have stopped downloading: {e!r}")
        downloads = None
    if downloads:
        status["downloads_failing"] = downloads
        save_json(status_path, status)
    for summary in summaries:
        print(json.dumps({k: v for k, v in summary.items() if k != "failed_files"}, indent=2))
        for note in summary.get("ambiguous_minutes", []):
            print(f"::warning::Minutes that more than one meeting could go with: {note}")
        for error in summary["errors"]:
            print(f"::warning::{error}")
    if downloads:
        note_failed_source("meetings", "the minutes' files", kind=DOWNLOADS_FAILING)
        print(f"::error::The minutes' files: {documents_missing.describe_downloads(downloads)}")
        failed = True
    return 1 if failed else 0


def write_status(data_dir: Path, summaries: list[dict], now: datetime | None = None) -> dict:
    """meetings/minutes_status.json: what this run saved, and what it left for a later run, as
    "minutes_waiting" and "agendas_waiting" with "waiting_newest" (pipeline.waiting), so a new town's
    first fetches run again until the backlog is 0. Every run writes it, with updated_at, so a status
    older than a run says the run didn't get this far."""
    newest = [s["waiting_newest"] for s in summaries if s.get("waiting_newest")]
    status = {
        "updated_at": (now or datetime.now().astimezone()).isoformat(timespec="seconds"),
        "minutes_added": sum(s.get("minutes_added", 0) for s in summaries),
        "minutes_waiting": sum(s.get("minutes_waiting", 0) for s in summaries),
        "agendas_waiting": sum(s.get("agendas_waiting", 0) for s in summaries),
        "waiting_newest": max(newest) if newest else None,
        # The agendas' own, kept for a run whose Archive Center can't be fetched.
        "agendas_newest": max((s["waiting_newest"] for s in summaries if s.get("agendas_waiting") and s.get("waiting_newest")),
                              default=None),
        # False when a source couldn't be read at all: its count is the last run's, not this one's.
        "complete": not any(s.get("incomplete") for s in summaries),
        "ambiguous_minutes": [a for s in summaries for a in s.get("ambiguous_minutes", [])],
        "errors": [e for s in summaries for e in s["errors"]],
        # The files that failed to download, with their tries (revize.Tries): the run record reports those given up.
        "failed_files": {url: entry for s in summaries for url, entry in s.get("failed_files", {}).items()},
    }
    save_json(meetings_dir(data_dir) / STATUS_FILE, status)
    return status


if __name__ == "__main__":
    sys.exit(main())
