"""Place a city council's roll call votes, from the open feed on its Drupal website, at the meetings recorded from its
notices.

The feed ([drupal_votes] feed_url) is read whole on each run, one request (boston.gov's: about 1,900 roll calls since
2010, 1.5 MB), and each roll call is placed at its meeting again from it (pipeline/drupal_votes.py place()), so a
roll call the city corrects, or an agenda revised, is placed as it now reads. The meetings are the board's
([drupal_votes] board) from the town's notices ([drupal_meetings], pipeline/fetch_drupal_meetings.py), held by
today and not cancelled. Each one's agenda is read from its notice, by its id, 50 to a request: the dockets it lists
are kept in the status file (agendas) with the notice's last change, and a notice is read again only once it has
changed: on most runs, none. A notice the site no longer lists is left out.

The roll calls placed are saved in data/meetings/drupal_votes.json, by meeting, for the meeting pages
(pipeline/build_site.py); the status says how many were placed and why the others weren't (not_listed, two_meetings,
out_of_order), not counting those entered before the board's first recorded notice (before).

The step runs after the notices reader, in the daily update. One town's feed is one request a run, and an agenda
is read once a meeting, so a network of such towns costs a request or two each.

Usage:
    python -m pipeline.fetch_drupal_votes [--town boston]
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from pipeline import drupal, drupal_votes, meeting_reader
from pipeline.fetch_drupal_meetings import by_ids
from pipeline.files import save_json
from pipeline.http import FetchError
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import meetings_dir

# A meeting whose notice says it wasn't held that day.
NOT_HELD = ("cancelled", "postponed", "rescheduled")


def board_meetings(store: dict, board: str, today: str) -> list[dict]:
    """The board's meetings recorded from the city's notices, held by today: not cancelled, postponed or
    rescheduled."""
    return [m for m in store.values() if m.get("source") == drupal.SOURCE and m.get("body") == board
            and m.get("notice_id") and m["date"] <= today and m.get("status", "scheduled") not in NOT_HELD]


def read_agendas(client, notices: dict, meetings: list[dict], agendas: dict, pattern: str, tz, errors: list) -> int:
    """Bring each meeting's agenda dockets up to date in `agendas` (by notice id: the notice's last change, and the
    dockets): those of notices changed since they were read, read again by their ids. A notice the site no longer
    lists (a past meeting's, unpublished), or that couldn't be read, keeps the dockets it was last read with, and
    isn't asked for again until the store has it changed. Returns how many were read."""
    changed = {m["notice_id"]: m.get("notice_changed") for m in meetings}
    stale = sorted(nid for nid, when in changed.items() if (agendas.get(nid) or {}).get("changed") != when)
    found, answered = by_ids(client, notices, stale, tz, errors)
    for notice in found:
        agendas[notice["nid"]] = {"changed": notice["changed"],
                                  "items": drupal_votes.agenda_items(drupal.agenda_text(notice), pattern)}
    for nid in answered - {n["nid"] for n in found}:
        agendas[nid] = {"changed": changed[nid], "items": (agendas.get(nid) or {}).get("items", [])}
    return len(found)


def get_feed(client, url: str) -> list:
    response = client.get(url, headers={"Accept": "application/json"})
    try:
        return json.loads(response.text)
    except ValueError:
        raise FetchError(f"{url}: not JSON") from None


def entry(rc: dict, settings: dict) -> dict:
    """A roll call as the meeting pages are given it."""
    return {"id": rc["id"], "docket": rc["docket"], "url": drupal_votes.node_url(settings, rc["id"]),
            "text": drupal_votes.shown_text(rc["text"]), "title": rc["title"], "votes": rc["votes"]}


def read(job: Run) -> dict:
    settings, notices = job.settings, job.config["drupal_meetings"]
    site = {"site_url": notices["site_url"]}
    today, errors = job.now.date().isoformat(), []
    meetings = board_meetings(job.store, settings["board"], today)
    ids = {m["notice_id"] for m in meetings}
    agendas = {k: v for k, v in (job.previous.get("agendas") or {}).items() if k in ids and isinstance(v, dict)}
    read_count = read_agendas(job.client, notices, meetings, agendas,
                              settings.get("agenda_item", drupal_votes.AGENDA_ITEM), job.now.tzinfo, errors)

    roll_calls = drupal_votes.parse_feed(get_feed(job.client, settings["feed_url"]), errors)
    listed = [{"id": m["id"], "notice_id": int(m["notice_id"]), "date": m["date"],
               "items": set(agendas[m["notice_id"]]["items"])} for m in meetings if m["notice_id"] in agendas]
    # An agenda that couldn't be read, never read before, would leave its meeting's roll calls unplaced, or placed at
    # an earlier meeting: the roll calls placed last time are kept until it's read.
    unread = sorted(m["notice_id"] for m in meetings if m["notice_id"] not in agendas)
    placed, counts = drupal_votes.place(roll_calls, listed, today,
                                        settings.get("batch_gap", drupal_votes.BATCH_GAP),
                                        settings.get("batch_days", drupal_votes.BATCH_DAYS))
    if not unread:
        save_json(meetings_dir(job.data_dir) / drupal_votes.VOTES_FILE, {
            "updated_at": job.stamp, "page_url": settings["page_url"],
            "meetings": {mid: [entry(rc, site) for rc in rcs] for mid, rcs in sorted(placed.items())},
        })
    return {
        "updated_at": job.stamp,
        "roll_calls": len(roll_calls),
        "with_tally": sum(1 for rc in roll_calls if rc["votes"]),
        **{k: counts[k] for k in ("placed", "not_listed", "two_meetings", "out_of_order", "before")},
        "meetings": len(meetings),
        "meetings_with_roll_calls": len(placed),
        "agendas_read": read_count,
        # Meetings whose agenda couldn't be read (their notices' ids): the roll calls placed are those of the last
        # run that read every one.
        "agendas_unread": unread,
        "requests": getattr(job.client, "request_count", None),
        "errors": errors,
        "agendas": agendas,
    }


READER = Reader("drupal_votes", "drupal", "The city website's roll call feed", delay=1.5, hidden=("agendas",))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
