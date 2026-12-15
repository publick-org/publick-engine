"""The same data built by the same engine gives the same site, byte for byte, whatever
Python's hash seed (PYTHONHASHSEED), which changes the order of a set of strings from
one process to the next. Built in subprocesses, each with its own seed, from a copy of
the fixture data with a school committee meeting listed on both the city calendar and
the district's Drive folders, whose page once named either as where its minutes were
awaited, by the order of a set.

And the same pages whatever day they're built, while no meeting passes in between: the
deploy uploads a page whose bytes changed, so a page that changed every day (the day's
date at the top of every page, the days a meeting's minutes have been awaited) was
uploaded again every day.

And, the same day, the same files whatever the time: no file says when it was built (the feeds' lastBuildDate, the
calendar's DTSTAMP and the export's built_at come from the data), so a build with nothing new has the live build's
digest, and publishing it writes nothing (pipeline/deploy.py)."""

import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from conftest import BUILT_AT, DATA_DIR, ROOT, make_fixture_data
from pipeline import build_site, meeting_calendar

SEEDS = ("0", "1", "2", "3")
BUILD = """
import sys
from datetime import datetime
from pathlib import Path
from pipeline import build_site
build_site.build("gloucester", Path(sys.argv[1]), data_dir=Path(sys.argv[2]), now=datetime.fromisoformat(sys.argv[3]))
"""


def with_school_meeting_in_two_places(data_dir: Path) -> None:
    """A past School Committee meeting on the city calendar (whose minutes would come from the Archive
    Center) and in the district's Drive folders, both collected from the same date, with no minutes yet."""
    path = data_dir / "meetings" / "meetings.json"
    store = json.loads(path.read_text(encoding="utf-8"))
    seen = "2026-09-01T07:00:00-04:00"
    common = {"body": "School Committee", "date": "2026-09-02", "end_time": None, "first_seen": seen, "last_seen": seen,
              "listed": True, "special": False, "status": "scheduled", "variant": ""}
    store["90001"] = {**common, "id": "90001", "slug": "2026-09-02-school-committee", "start_time": "19:00",
                      "title": "School Committee Meeting", "source_url": "https://www.gloucester-ma.gov/Calendar.aspx?EID=90001"}
    store["drive-sc-2026-09-02"] = {**common, "id": "drive-sc-2026-09-02", "slug": "2026-09-02-school-committee-2",
                                    "start_time": None, "title": "School Committee", "source": "drive",
                                    "source_name": "Gloucester Public Schools",
                                    "source_url": "https://schoolcommittee.gloucesterschools.com/"}
    path.write_text(json.dumps(store, indent=1), encoding="utf-8")


def build(seed: str, out: Path, data_dir: Path, built_at=BUILT_AT) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-c", BUILD, str(out), str(data_dir), built_at.isoformat()],
                          env=env, cwd=ROOT, capture_output=True, text=True, timeout=600)


def differences(a: Path, b: Path) -> list[str]:
    """Files in one tree and not the other, or in both and different."""
    found = []
    compared = filecmp.dircmp(a, b)
    found += [str(Path(compared.left, n).relative_to(a)) for n in compared.left_only + compared.right_only]
    found += [str(Path(compared.left, n).relative_to(a)) for n in compared.diff_files + compared.funny_files]
    for name, sub in compared.subdirs.items():
        found += [f"{name}/{d}" for d in differences(Path(sub.left), Path(sub.right))]
    return found


def test_the_same_site_whatever_the_hash_seed(tmp_path):
    data_dir = tmp_path / "data"
    shutil.copytree(DATA_DIR, data_dir)
    with_school_meeting_in_two_places(data_dir)
    outs = [tmp_path / f"site-{seed}" for seed in SEEDS]
    with ThreadPoolExecutor(len(SEEDS)) as pool:
        runs = list(pool.map(build, SEEDS, outs, [data_dir] * len(SEEDS)))
    for seed, run in zip(SEEDS, runs, strict=True):
        assert run.returncode == 0, f"PYTHONHASHSEED={seed}: {run.stderr[-2000:]}"
    for seed, out in zip(SEEDS[1:], outs[1:], strict=True):
        assert differences(outs[0], out) == [], f"PYTHONHASHSEED={SEEDS[0]} and {seed} built different files"
    # The meeting waits for its minutes on the district's website, where the committee posts them.
    page = (outs[0] / "meetings" / "2026-09-02-school-committee" / "index.html").read_text(encoding="utf-8")
    assert 'data-gap="not_posted">Minutes haven\'t been posted on the <a href="https://schoolcommittee.gloucesterschools.com/"' in page


def test_the_same_pages_the_next_day(tmp_path):
    """Built a day later from the same data, every page is the same, where nothing enters or leaves a listing on
    that day: the fixture has no meeting on 2026-10-02 or 10-03, and none at the edge of a window counted from the
    day (the home page's recent meetings, the meetings listed ahead). A fixture meeting added at such an edge
    changes its pages, and this test with them. The files that say when they were built (the feeds, the calendars, and the
    meetings export) aren't pages, and are left out."""
    data_dir = tmp_path / "data"
    shutil.copytree(DATA_DIR, data_dir)
    days = (BUILT_AT, BUILT_AT + timedelta(days=1))
    outs = [tmp_path / f"site-{day.date()}" for day in days]
    with ThreadPoolExecutor(2) as pool:
        runs = list(pool.map(build, ("0", "0"), outs, [data_dir] * 2, days))
    for day, run in zip(days, runs, strict=True):
        assert run.returncode == 0, f"{day}: {run.stderr[-2000:]}"
    pages = sorted(str(p.relative_to(outs[0])) for p in outs[0].rglob("*.html"))
    assert len(pages) > 100 and pages == sorted(str(p.relative_to(outs[1])) for p in outs[1].rglob("*.html"))
    assert [p for p in pages if (outs[0] / p).read_bytes() != (outs[1] / p).read_bytes()] == []


def files(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_a_build_with_nothing_new_is_the_same_byte_for_byte(tmp_path):
    make_fixture_data(tmp_path / "data")
    build_site.build("gloucester", tmp_path / "first", data_dir=tmp_path / "data", now=BUILT_AT)
    build_site.build("gloucester", tmp_path / "again", data_dir=tmp_path / "data",
                     now=BUILT_AT + timedelta(hours=7, minutes=13, seconds=29))
    first, again = files(tmp_path / "first"), files(tmp_path / "again")
    assert first.keys() == again.keys()
    assert [name for name in first if first[name] != again[name]] == []
    # The files that carried the clock are among them.
    assert {"feed.xml", "meetings/calendar.ics", "data/meetings.json", "digest/feed.xml"} <= first.keys()


def test_the_feeds_and_calendar_are_dated_from_the_data(site_dir):
    feed = (site_dir / "feed.xml").read_text()
    dates = re.findall(r"<pubDate>([^<]+)</pubDate>", feed)
    # The channel's date is its newest item's (the items are newest first).
    assert re.search(r"<lastBuildDate>([^<]+)</lastBuildDate>", feed).group(1) == dates[0]
    calendar = (site_dir / "meetings" / "calendar.ics").read_bytes().decode()
    stamps = re.findall(r"^DTSTAMP:(.+)\r$", calendar, re.M)
    assert stamps and all(re.fullmatch(r"\d{8}T\d{6}Z", s) for s in stamps)


def test_a_meeting_s_stamp_is_its_last_change():
    zone = ZoneInfo("America/New_York")
    meeting = {"first_seen": "2026-09-01T10:00:00-04:00",
               "history": [{"at": "2026-09-03T08:30:00-04:00", "field": "start_time"}],
               "agendas": [{"fetched_at": "2026-09-02T12:00:00+00:00"}]}
    assert meeting_calendar.last_change(meeting, zone) == "20260903T123000Z"
    assert meeting_calendar.last_change({"first_seen": "2026-09-01"}, zone) == "20260901T040000Z"
    assert meeting_calendar.last_change({"first_seen": "not a time"}, zone) is None
