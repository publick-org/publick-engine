"""A town built again from the same data, at another time the same day, is the same byte for byte: no file carries
the build's clock (the feeds' lastBuildDate, the calendar's DTSTAMP, the export's built_at), so a build with nothing
new has the digest of the live build, and publishing it writes nothing (pipeline/deploy.py)."""

import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from conftest import BUILT_AT, make_fixture_data
from pipeline import build_site, meeting_calendar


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
