"""Collect a city's meetings, agendas and minutes from its CivicWeb portal.

Hartford posts its Court of Common Council's, its committees' and its boards' and commissions' meetings on a
CivicWeb portal (hartford.civicweb.net), Diligent Community under its older name (pipeline/civicweb.py). It's
read as a Diligent Community portal is (pipeline/fetch_diligent_meetings.py, which says how), from the town's
[civicweb_meetings] table, and its meetings are the city's own: source "civicweb", with ids "civicweb-<id>",
and their own run status (data/meetings/civicweb_status.json).

Meetings with no board are listed in the run's summary, not guessed at: add their name to
[civicweb_meetings.bodies].

Usage:
    python -m pipeline.fetch_civicweb_meetings [--town hartford]
"""

from __future__ import annotations

import sys
from datetime import datetime
from functools import partial
from pathlib import Path

from pipeline import civicweb, fetch_diligent_meetings, meeting_reader
from pipeline.meeting_reader import Reader

# Where each document says it's posted ("Agenda on CivicWeb (PDF)").
POSTED_ON = "CivicWeb"

READER = Reader(civicweb.TABLE, "diligent", "The city's CivicWeb portal", delay=2.0,
                unplaced=("new_unrecognized", "No listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    read = partial(fetch_diligent_meetings.read, source=civicweb.SOURCE, posted_on=POSTED_ON)
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
