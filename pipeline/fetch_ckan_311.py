"""Collect a town's 311 requests from its CKAN open data portal ([ckan_311]).

A CKAN resource says nothing of when a row last changed, and its search has no
comparisons (pipeline/ckan.py), so each run reads in three parts:

  1. New requests: the rows created since the last run's newest (less
     OVERLAP, for rows the city loads late), oldest first, from the offset
     where they start (found a row at a time, back from the end). On a
     new town, or when [ckan_311] since moves earlier, that's every request
     since the first day kept, read over runs of [ckan_311] max_pages_per_run
     pages each, the cursor (the newest creation time read, never after
     now) going on from where the last stopped. The last page is the one
     shorter than the limit the portal used, which can be its own rows_max.
  2. Open requests: every row whose status isn't one that closes a request, by
     id. A request created earlier than the cursor and never seen is added
     here too.
  3. Closed since: each request saved as open that neither part found, looked
     up by id, a few kilobytes of ids at a time. One the resource no longer has
     is counted (not_found), and after GONE_AFTER runs is marked removed: no
     longer looked up, or shown, unless it comes back.

Parts 2 and 3 run once part 1 is caught up, so a new town's first runs spend
their pages on its history. A request is kept from the first day kept: the
later of since and the monthly chart's first month (about two years back), as
older requests closed over 30 days ago would be dropped from the saved requests
anyway (pipeline/fetch_socrata_311.py prune, which this reader runs too).

Rows are paged by offset, the only way the API pages. A row the city's load
adds or removes while a run reads moves the rows after it by one, so one can
be read twice or, rarely, missed: the next run's overlap reads part 1's again,
and part 2 finds any missed request still open.

Writes data/311/requests.json, data/311/sync.json (the cursor) and
data/311/status.json, as pipeline/fetch_socrata_311.py does for Socrata, and
keeps requests.json in the town's bucket the same way (pipeline/bucket_data.py).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import bucket_data, ckan
from pipeline.compute_311 import chart_start
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.fetch_311 import iso, load_state, load_store, refuse_empty, save, save_json, store_dir
from pipeline.fetch_socrata_311 import prune
from pipeline.http import FetchError, HostLimiter, vendor_client

# Rows a page. CKAN serves up to 32,000 by default; a smaller page keeps each request quick, and a stop cheap.
PAGE_SIZE = 5000
# Requests a run makes, unless [ckan_311] max_pages_per_run says otherwise: a daily run makes about 15 for a
# city of Boston's size, and a new town's first runs read its history at PAGE_SIZE rows a request. A portal's
# robots.txt can ask for seconds between them (data.boston.gov's, 10).
MAX_PAGES = 80
# How far before the cursor part 1 starts reading again, for rows the city's load adds late.
OVERLAP = timedelta(days=3)
# Requests looked up by id in one search: as many as fit in this many characters of ids, as each is in the address.
LOOKUP_CHARS = 4000
# Lookups that find nothing before a request is taken as gone from the resource: no longer looked up, or
# counted as open. A request that comes back is read again as any other.
GONE_AFTER = 3
# Requests between saves while a long read goes on, so a stopped run keeps most of what it read.
CHECKPOINT_PAGES = 20


def first_day(settings: dict, now: datetime) -> str:
    """The first day whose requests are kept: since, or the monthly chart's first month if later."""
    return max(f"{settings['since']}-01", chart_start(now).date().isoformat())


def local(value: str) -> str:
    """A time as the resource sorts it: its own text, to the second ("2026-12-13T10:22:59")."""
    return value.replace(" ", "T")[:19]


def zoned(value: str | None, tz: ZoneInfo) -> str | None:
    """A time a previous run saved, with the town's offset if it was saved without one; None if it doesn't read."""
    try:
        aware = bool(value) and datetime.fromisoformat(value).tzinfo is not None
    except (TypeError, ValueError):
        return None
    return value if not value or aware else ckan.when(value, tz)


def batches(ids: list[str], chars: int = LOOKUP_CHARS):
    """The ids in batches whose text in a filter fits in chars."""
    batch, size = [], 0
    for rid in ids:
        if batch and size + len(rid) + 4 > chars:
            yield batch
            batch, size = [], 0
        batch.append(rid)
        size += len(rid) + 4
    if batch:
        yield batch


def merge(store: dict, rows: list[dict], portal: ckan.Portal, start: str, tz: ZoneInfo, stamp: str) -> tuple[int, int]:
    """Save rows created since start, and changes to requests already saved, as requests. Returns (new, changed): changed, a saved request whose
    status or close date moved."""
    closed = set(portal.settings.get("closed_statuses", ckan.CLOSED_STATUSES))
    new = changed = 0
    for row in rows:
        # An older request already saved (kept while open) is still updated.
        if local(str(row.get(portal.columns["created"]) or "")) < start and str(row[portal.columns["id"]]) not in store:
            continue
        item = ckan.parse_row(row, portal.columns, closed, tz)
        record = store.get(item["id"])
        if record is None:
            store[item["id"]] = {**item, "first_seen": stamp, "last_seen": stamp}
            new += 1
            continue
        for key in ("removed", "missing_lookups"):
            record.pop(key, None)
        if (record.get("status_detail"), record.get("updated_at")) != (item["status_detail"], item["updated_at"]):
            changed += 1
        record.update(item, last_seen=stamp)
    return new, changed


def run(config: dict, client, data_dir: Path, now: datetime | None = None, max_pages: int | None = None) -> dict:
    settings = config["ckan_311"]
    tz = ZoneInfo(config["site"]["timezone"])
    now = now or datetime.now(tz)
    stamp = iso(now)
    started = time.monotonic()
    portal = ckan.Portal(settings, client)
    cap = max_pages if max_pages is not None else settings.get("max_pages_per_run", MAX_PAGES)
    start = first_day(settings, now)
    # The bucket's copy, if the town keeps one there, is the latest: what the last run saved.
    bucket_data.pull(config, data_dir, refresh=True)
    store = load_store(data_dir)
    status_path = store_dir(data_dir) / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    refuse_empty(store, data_dir)
    state = load_state(data_dir) or {"cursor": None, "first_day": start}
    if start < state.get("first_day", start):
        # since moved earlier, to before the first day read: the months between are read with the rest.
        state = {**state, "cursor": None}
    state = {k: v for k, v in state.items() if k != "since"}
    state["first_day"] = min(start, state.get("first_day", start)) if state.get("cursor") else start
    # A row created after now (a mistyped date) never moves the cursor past today.
    latest = local(now.astimezone(tz).replace(tzinfo=None).isoformat())

    counts = {"new": 0, "changed": 0, "read": 0, "looked_up": 0, "not_found": 0, "open_read": 0}
    errors = []
    seen: set[str] = set()
    unsaved = [0]

    def take(rows: list[dict]) -> None:
        n, c = merge(store, rows, portal, start, tz, stamp)
        counts["new"] += n
        counts["changed"] += c
        counts["read"] += len(rows)
        seen.update(str(r[portal.columns["id"]]) for r in rows)
        unsaved[0] += 1
        if unsaved[0] >= CHECKPOINT_PAGES:
            save(config, data_dir, store, state)
            unsaved[0] = 0

    caught_up = open_read = looked_up = False
    try:
        # 1. New requests, oldest first, from the cursor less the overlap.
        cursor = state.get("cursor")
        begin = max(start, local((datetime.fromisoformat(cursor) - OVERLAP).isoformat())) if cursor else start
        offset = portal.start_of(begin, PAGE_SIZE)
        while portal.requests < cap:
            rows, last = portal.rows(offset, PAGE_SIZE, portal.by_created())
            take(rows)
            offset += len(rows)
            # The newest creation time read, of rows that have one (they sort last) and not after now.
            times = [t for r in rows if (t := local(str(r.get(portal.columns["created"]) or ""))) and t <= latest]
            if times:
                state = {**state, "cursor": max(max(times), state.get("cursor") or "")}
            if last:
                caught_up = True
                break
        # 2. Every open request, by id.
        if caught_up and portal.requests < cap:
            closing = set(settings.get("closed_statuses", ckan.CLOSED_STATUSES))
            still_open = [s for s in portal.statuses() if s not in closing]
            open_read, offset = not still_open, 0
            while still_open and portal.requests < cap:
                rows, last = portal.rows(offset, PAGE_SIZE, f"{portal.columns['id']} asc",
                                         {portal.columns["status"]: still_open})
                take(rows)
                counts["open_read"] += len(rows)
                offset += len(rows)
                if last:
                    open_read = True
                    break
        # 3. Requests saved as open that weren't read: closed since, or gone. Only once every open row is read,
        # or a request not read would be looked up for nothing.
        if open_read:
            missing = [rid for rid, r in store.items() if r["status"] == "open" and not r.get("removed") and rid not in seen]
            looked_up = True
            for batch in batches(missing):
                if portal.requests >= cap:
                    looked_up = False
                    break
                rows, _ = portal.rows(0, len(batch), f"{portal.columns['id']} asc", {portal.columns["id"]: batch})
                take(rows)
                counts["looked_up"] += len(batch)
                found = {str(r[portal.columns["id"]]) for r in rows}
                for rid in batch:
                    if rid not in found:
                        counts["not_found"] += 1
                        record = store[rid]
                        record["missing_lookups"] = record.get("missing_lookups", 0) + 1
                        if record["missing_lookups"] >= GONE_AFTER:
                            # Left out of the pages, as a request removed from SeeClickFix is.
                            record["removed"] = True
    except FetchError as e:
        # What was read is saved below, with the cursor at its last row; the step fails.
        errors.append(str(e))
    pruned = prune(store, now)
    save(config, data_dir, store, state)

    whole = caught_up and open_read and looked_up and not errors
    summary = {
        # When the requests were last read without an error (the 311 pages' "updated" time, and the freshness
        # check's): a run that fails keeps the last one's, and says when it ran in checked_at.
        "updated_at": status.get("updated_at") if errors else stamp,
        "checked_at": stamp,
        # The newest creation time read: where the next run's new requests start, less the overlap.
        "cursor": state.get("cursor"),
        # When the newest request the town keeps was created, once every part is read: what says the
        # portal itself is still being updated. The cursor is the resource's own local time, as the city writes it
        # (local()); this is that time with the town's offset, as a request's created_at is.
        "portal_updated_at": ckan.when(state["cursor"], tz) if whole and state.get("cursor")
        else zoned(status.get("portal_updated_at"), tz),
        "caught_up": whole,
        "requests_total": len(store),
        "rows_read": counts["read"],
        "open_read": counts["open_read"],
        "new": counts["new"],
        "changed": counts["changed"],
        "looked_up": counts["looked_up"],
        "not_found": counts["not_found"],
        "pruned": pruned,
        "pages": portal.requests,
        "requests_made": getattr(client, "request_count", None),
        "seconds": round(time.monotonic() - started, 1),
        "errors": errors,
    }
    save_json(status_path, summary)
    if errors:
        raise FetchError(errors[-1])
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--max-pages", type=int, help="max requests to the portal this run")
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, "ckan_311"):
        return 0
    # Known by the portal's host: each city runs its own CKAN, so one town never waits on another's.
    client = vendor_client(None, config["site"]["user_agent"], settings=config["ckan_311"], delay=1.1,
                           limiter=HostLimiter())
    try:
        summary = run(config, client, args.data, max_pages=args.max_pages)
    except FetchError as e:
        print(f"::error::311 requests: {e}")
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
