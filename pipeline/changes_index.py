"""A state's index of its towns' change files, so a reader can find which towns changed since a time without reading
every town's files.

Each town writes its own change files: its site's /data/changes.json (pipeline/change_feed.py, format
"publick-changes") and its archive's changes.json (pipeline/archive_changes.py, format "publick-archive-changes").
The state's nightly coverage job (pipeline/coverage_job.py) reads them and writes this index, one file per state,
to the documents bucket at coverage/changes/<st>.json:

  {"format": FORMAT, "version": VERSION, "state": "ma", "built_at": ...,
   "towns": [{"town": slug, "latest": time or null,
              "feeds": [{"kind": "site" | "archive", "url": ..., "updated", "complete_after", "latest",
                         "changes": n} or {"kind", "url", "unread": why}]}]}

"latest" is the newest change's time in a feed, and a town's is the newest of its feeds'. The index holds no
changes itself, only where to read them, so its size grows with the state's towns and not with what they post. It is
as old as built_at: a town that changed since shows in its own files before it shows here. A reader that wants
every change after a time reads the files of the towns whose latest is later, then each town it must be sure of
directly.

A feed that can't be read is listed with why ("unread"), and named in the job's warnings, except one that isn't
there (HTTP 404), which is a town whose engine doesn't write it yet. One that was read the night before keeps what
was read of it then, with "unread" beside it, so a night when a town's host doesn't answer doesn't drop its latest. A
feed with changes but no time with an offset among them can't be placed, and is named, not listed as quiet.

The format is FORMAT, version VERSION: a field added keeps the version; one renamed, removed, or changed in meaning
moves it up.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

FORMAT, VERSION = "publick-changes-index", 1
# Where it goes in the documents bucket, under the coverage job's public prefix: coverage/changes/<st>.json.
FOLDER = "changes"
SITE_FEED, ARCHIVE_FEED = "data/changes.json", "changes.json"
# Each feed kind's own format.
FORMATS = {"site": "publick-changes", "archive": "publick-archive-changes"}
WORKERS = 16
MISSING = "HTTP 404"


def key(state: str) -> str:
    return f"{FOLDER}/{state.lower()}.json"


def feed_url(kind: str, base: str) -> str:
    """A town's feed address, from its site's address (kind site) or its archive's (kind archive, ending /)."""
    return f"{base.rstrip('/')}/{SITE_FEED}" if kind == "site" else f"{base.rstrip('/')}/{ARCHIVE_FEED}"


def _when(value) -> datetime | None:
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else None


def summary(kind: str, body) -> tuple[dict | None, str | None]:
    """What the index keeps of one feed: its updated, complete_after, newest change's time and count; or None and
    why it isn't a feed of its kind."""
    if not isinstance(body, dict) or body.get("format") != FORMATS[kind]:
        return None, f"not a {FORMATS[kind]} file"
    if not isinstance(body.get("version"), int) or not isinstance(body.get("changes"), list):
        return None, "no version or no changes"
    times = [at for c in body["changes"] if isinstance(c, dict) and (at := _when(c.get("at"))) is not None]
    if body["changes"] and not times:
        return None, "no change has a time with an offset"
    newest = max(times, default=None)
    return {"updated": body.get("updated"), "complete_after": body.get("complete_after"),
            "latest": newest.isoformat(timespec="seconds") if newest else None,
            "changes": len(body["changes"])}, None


def build(state: str, sites: dict[str, str], archives: dict[str, str],
          get: Callable[[str], tuple[dict | None, str | None]], built_at: datetime, problems: list[str],
          previous: dict | None = None) -> dict:
    """The state's index, from its towns' sites (slug: site address) and archives (slug: archive address), each
    feed read with get (url -> (JSON or None, why not)). Each feed that can't be read, other than one not there, is
    named in problems, and keeps what previous (the index of the night before) had read of it."""
    before = {(t.get("town"), f.get("url")): f for t in ((previous or {}).get("towns") or []) if isinstance(t, dict)
              for f in (t.get("feeds") or []) if isinstance(f, dict) and "unread" not in f}
    wanted = sorted([(slug, "site", feed_url("site", url)) for slug, url in sites.items() if url]
                    + [(slug, "archive", feed_url("archive", url)) for slug, url in archives.items() if url])
    with ThreadPoolExecutor(WORKERS) as pool:
        read = list(pool.map(lambda w: get(w[2]), wanted))
    towns: dict[str, dict] = {}
    for (slug, kind, url), (body, error) in zip(wanted, read, strict=True):
        found, why = (None, error) if error else summary(kind, body)
        if why and why != MISSING:
            problems.append(f"{slug}: its {kind} changes ({url}) left out of the index: {why}")
        if found:
            feed = {"kind": kind, "url": url, **found}
        elif why != MISSING and (slug, url) in before:
            kept = before[(slug, url)]
            feed = {"kind": kind, "url": url, **{k: kept.get(k) for k in ("updated", "complete_after", "latest",
                                                                          "changes")}, "unread": why}
        else:
            feed = {"kind": kind, "url": url, "unread": why}
        towns.setdefault(slug, {"town": slug, "feeds": []})["feeds"].append(feed)
    for town in towns.values():
        times = [at for f in town["feeds"] if (at := _when(f.get("latest"))) is not None]
        town["latest"] = max(times).isoformat(timespec="seconds") if times else None
    return {"format": FORMAT, "version": VERSION, "state": state.lower(),
            "built_at": built_at.isoformat(timespec="seconds"),
            "towns": [{"town": t["town"], "latest": t["latest"], "feeds": t["feeds"]}
                      for t in sorted(towns.values(), key=lambda t: t["town"])]}
