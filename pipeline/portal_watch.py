"""Which archive-only towns have a meeting notice filed, amended or cancelled since the last look, from the state's
open-meetings portal.

A town with no site of its own has its archive read on its own schedule (pipeline/document_archive.py
--archive-only). Its meetings' notices, where the state keeps a portal for them, are filed there first: Rhode
Island's Open Meetings portal (pipeline/opengov.py) lists every public body's upcoming meetings in one statewide
feed. One read of it tells which towns have something new, so those can be read again now (--relist-now) rather
than at their next turn.

    python -m pipeline.portal_watch ri --towns towns.json --snapshot last.json --out watch.json

--towns is the state's archive-only towns (pipeline/archive_only.py's publick-archive-towns list); --snapshot is the
last run's output (or its "snapshot" alone), and may be missing: a first run, or a snapshot that can't be read or is
another state's, only records what the feed lists now. The output:

    {"format": "publick-portal-watch", "version": 1, "state": "ri", "portal": true,
     "changed": ["4400500000", ...], "snapshot": {"state": "ri", "towns": {"<geoid>": {"<id>": [date, filed]}}}}

A town's upcoming meetings are the feed's items whose body's name begins with the town's name (opengov.under(); the
longest name that matches, so a body is one town's). A town changed when one of them is new, was filed again (its
"Filed on" stamp moved: an amended agenda), moved to another date, or left the feed before its date (cancelled: the
portal's cancelled feed is large and names no body, so it isn't read). A town not in the last snapshot (newly
listed) is only recorded. The snapshot holds only listed towns' upcoming meetings, so it's no bigger than the feed.

A state with no portal read here gives {"portal": false, "changed": []} without a request. A feed that can't be read
exits with an error and writes nothing, so the next run compares with the last good snapshot; so does one that
reads as an outage rather than news (check(): empty, missing most of the meetings still to come, or with no item
saying when it was filed), so a portal down for maintenance doesn't send every town to be read again.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import archive_only, opengov
from pipeline.http import FetchError

FORMAT, VERSION = "publick-portal-watch", 1
# The states whose portal is read here, and the time zone their meeting dates are in.
PORTALS = {"ri": ZoneInfo("America/New_York")}
# A feed missing more than this share of the meetings still to come that the last snapshot held, of at least
# TRUNCATED_FROM, is taken for a feed cut short, not for that many cancellations.
TRUNCATED, TRUNCATED_FROM = 0.5, 20


def towns_of(name: str, keys: dict[str, list[str]]) -> list[str]:
    """The geoids of the towns whose name the body's name begins with as a word (opengov.under()), the longest such
    name's: two towns of one name (namesakes) both have it. keys: each name, as opengov.key() writes it, to its
    towns."""
    name = opengov.key(name)
    found = [k for k in keys if name.startswith(k) and (len(name) == len(k) or not name[len(k)].isalnum())]
    return keys[max(found, key=len)] if found else []


def upcoming(items: list[dict], towns: list[tuple[str, str]]) -> dict[str, dict[str, list]]:
    """Each listed town's upcoming meetings in the feed: {geoid: {id: [date, filed]}}; every town has an entry."""
    keys: dict[str, list[str]] = {}
    for geoid, name in towns:
        keys.setdefault(opengov.key(name), []).append(geoid)
    found: dict[str, dict[str, list]] = {geoid: {} for geoid, _ in towns}
    for item in items:
        for geoid in towns_of(item.get("name") or "", keys):
            found[geoid][str(item["id"])] = [item["date"], item.get("filed")]
    return found


def previous(snapshot, state: str) -> dict[str, dict[str, list]] | None:
    """The last run's towns, from its output or its snapshot alone; None where there's none of this state's."""
    if isinstance(snapshot, dict) and snapshot.get("format") == FORMAT:
        snapshot = snapshot.get("snapshot")
    if not isinstance(snapshot, dict) or snapshot.get("state") != state or not isinstance(snapshot.get("towns"), dict):
        return None
    return {geoid: meetings for geoid, meetings in snapshot["towns"].items() if isinstance(meetings, dict)}


def check(items: list[dict], before: dict[str, dict[str, list]] | None, today: date) -> None:
    """A feed that reads as an outage or a change of wording, not as news: it's an error, so no town is read again
    for it and the last good snapshot stays. One with no items where the last held meetings still to come, one
    missing most of them (TRUNCATED, of at least TRUNCATED_FROM), or one whose items no longer give when their
    notice was filed."""
    if items and not any(item.get("filed") for item in items):
        raise ValueError("no item says when its notice was filed: the feed's wording changed")
    ahead = {mid for meetings in (before or {}).values() for mid, was in meetings.items()
             if isinstance(was, list) and was and str(was[0]) > today.isoformat()}
    gone = ahead - {str(item["id"]) for item in items}
    if ahead and (not items or (len(ahead) >= TRUNCATED_FROM and len(gone) > len(ahead) * TRUNCATED)):
        raise ValueError(f"{len(gone)} of the {len(ahead)} meetings still to come are gone: an outage, not news")


def changed(before: dict[str, list], now: dict[str, list], today: date) -> bool:
    """Whether a town's upcoming meetings changed: one new, filed again, moved, or gone before its date."""
    for mid, (day, filed) in now.items():
        if list(before.get(mid) or []) != [day, filed]:
            return True
    return any(mid not in now and isinstance(was, list) and was and str(was[0]) > today.isoformat()
               for mid, was in before.items())


def watch(state: str, listing: dict, snapshot, client, today: date | None = None) -> dict:
    """The output for a state: the towns that changed since `snapshot`, and the new snapshot."""
    st = state.lower()
    if st not in PORTALS:
        return {"format": FORMAT, "version": VERSION, "state": st, "portal": False, "changed": []}
    if listing.get("format") != archive_only.FORMAT or listing.get("version") != archive_only.VERSION:
        raise ValueError(f"not a {archive_only.FORMAT} file of version {archive_only.VERSION}")
    if str(listing.get("state") or "").lower() != st:
        raise ValueError(f"the towns are {listing.get('state')!r}'s, not {st}'s")
    today = today or datetime.now(PORTALS[st]).date()
    towns = [(t["geoid"], t["name"]) for t in listing.get("towns") or [] if t.get("geoid") and t.get("name")]
    url = opengov.feed_url("upcoming", "")
    try:
        items = opengov.parse_feed(client.get(url).text, filed=True)
    except ValueError as e:
        raise FetchError(f"{url}: {e}") from None
    now = upcoming(items, towns)
    before = previous(snapshot, st)
    try:
        check(items, before, today)
    except ValueError as e:
        raise FetchError(f"{url}: {e}") from None
    found = sorted(geoid for geoid, meetings in now.items()
                   if before is not None and geoid in before and changed(before[geoid], meetings, today))
    return {"format": FORMAT, "version": VERSION, "state": st, "portal": True, "changed": found,
            "snapshot": {"state": st, "read_on": today.isoformat(), "towns": now}}


def read_snapshot(path: Path):
    """The file's JSON, or None where it's missing or can't be read: a first run."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state", metavar="STATE")
    p.add_argument("--towns", required=True, type=Path, help="the state's archive-only towns (publick-archive-towns)")
    p.add_argument("--snapshot", required=True, type=Path, help="the last run's output; may be missing")
    p.add_argument("--out", required=True, type=Path)
    a = p.parse_args(argv)
    from pipeline.http import vendor_client
    from pipeline.states import USER_AGENT
    try:
        listing = json.loads(a.towns.read_text())
        found = watch(a.state, listing, read_snapshot(a.snapshot),
                      vendor_client("opengov", USER_AGENT, delay=5.0, timeout=90))
    except (OSError, ValueError, FetchError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    a.out.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n")
    print(f"{found['state']}: {len(found['changed'])} town(s) changed" if found["portal"]
          else f"{found['state']}: no portal")
    return 0


if __name__ == "__main__":
    sys.exit(main())
