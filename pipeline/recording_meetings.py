"""Town Meeting's sessions the town's calendars don't list, made from their recordings.

A town whose calendars list its boards' meetings but not its Town Meeting
(Essex's) can have each session's page made from the session's recording,
with a table of its own (off unless the town has one):

  [recording_meetings]
  source_name = "1623 Studios"    # who posts the recordings, named on each such meeting's page

The recordings are found by the town's [[recordings.sources]] whose boards
are "listed" (pipeline/recordings.py): one whose title names the town's Town
Meeting and nothing else but its date and its session ("Essex Fall Town
Meeting | November 16, 2026", "LIVE - Essex Fall Town Meeting (Monday, Nov 16,
2026)", "Essex Annual Town Meeting Night 2"), where no meeting listed that day
is named, is kept as Town Meeting's ("makes_meeting" in
data/meetings/recordings.json). Another town's ("Rockport Fall Town Meeting",
on a station that carries several towns'), an event about it ("Town Meeting
Public Forum") and a public hearing aren't; one with "Town Meeting" in its
title that isn't kept is listed in the recordings step's status (unmatched).

The daily run (pipeline/fetch_meetings.py) lists a meeting of Town Meeting on
each such recording's day, with no time or place: one a day, and a Special
Town Meeting held the same day as the Annual its own (made_id()). Each
recording is matched to the meeting it made, by its id ("listing"). A
session's live stream and its edited recording are one meeting, transcribed
once, from the one found first (recordings.chosen()), usually the live stream.
Where the town's calendars list the session too, under the name Town Meeting
(as civicplus.town_meeting() names a session), the two listings are one
meeting (pipeline/identity.py).
"""

from __future__ import annotations

from pathlib import Path

from pipeline import recordings

TABLE = "recording_meetings"
# The `source` of a meeting made from its recording.
SOURCE = "recording"


def special(recording: dict) -> bool:
    return "special" in recordings.words(recording.get("title"))


def made_id(recording: dict) -> str:
    """The id of the meeting a recording kept as Town Meeting's makes: one a day, and a Special Town Meeting held
    the same day as the Annual one is a meeting of its own."""
    return f"{SOURCE}-town-meeting-{recording['date']}" + ("-special" if special(recording) else "")


def meetings(data_dir: Path, settings: dict) -> list[dict]:
    """The meetings made from the town's recordings kept as Town Meeting's, one a session (made_id()), as records
    for pipeline.fetch_meetings, each named as the first recording found for it names it. settings: the
    town's [recording_meetings]."""
    found = {}
    store = recordings.load(data_dir)
    for r in sorted(store.values(), key=lambda r: (r.get("found_at", ""), r.get("id", ""))):
        if not r.get("makes_meeting") or not r.get("date"):
            continue
        key = made_id(r)
        found.setdefault(key, {
            "id": key, "source": SOURCE, "source_url": r.get("url"), "source_name": settings["source_name"],
            "date": r["date"], "start_time": None,
            "end_time": None, "body": recordings.TOWN_MEETING,
            # As a calendar names a session: "Special Town Meeting" (civicplus.town_meeting).
            "title": f"Special {recordings.TOWN_MEETING}" if special(r) else recordings.TOWN_MEETING,
            "posted_title": r.get("title"), "status": "scheduled", "special": special(r),
        })
    return list(found.values())


def check(config: dict) -> None:
    """A [recording_meetings] table, checked when the town's config is loaded: it needs who posts the
    recordings, and a source of recordings whose boards are "listed" to find them in."""
    settings = config.get(TABLE)
    if settings is None:
        return
    where = f"[{TABLE}] in config/{config.get('slug', '')}.toml"
    if not settings.get("source_name"):
        raise SystemExit(f"{where} needs source_name: who posts the recordings.")
    if not any(s.get("boards") == recordings.LISTED for s in config.get("recordings", {}).get("sources", [])):
        raise SystemExit(f"{where}: Town Meeting's sessions are made from recordings found by a "
                         f"[[recordings.sources]] whose boards are {recordings.LISTED!r}, and the town has none.")
