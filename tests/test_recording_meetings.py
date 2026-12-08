"""Town Meeting's sessions the town's calendars don't list, made from their recordings (pipeline/recording_meetings.py)."""

import copy
import json
from datetime import datetime

import pytest
from conftest import TZ
from test_fetch_recordings import FakePlatform, meeting, use

from pipeline import fetch_meetings, fetch_recordings, listings, meeting_store, recording_meetings, recordings
from pipeline.config import load_config

NOW = datetime(2026, 11, 20, 6, 0, tzinfo=TZ)


def video(id_, title, date, seconds=6400):
    return {"id": f"youtube-{id_}", "platform": "youtube", "board": recordings.LISTED, "date": date, "title": title,
            "url": f"https://www.youtube.com/watch?v={id_}", "seconds": seconds}


# 1623 Studios' playlist of Essex's meetings, around its Fall Town Meeting of 2026-11-16 (a live stream and the
# edited recording), with another town's Town Meeting and an event about one.
VIDEOS = [
    video("edited", "Essex Fall Town Meeting | November 16, 2026", "2026-11-16"),
    video("live", "🚨LIVE🚨 - Essex Fall Town Meeting (Monday, Nov 16, 2026)", "2026-11-16", seconds=7300),
    video("rockport", "Rockport Fall Town Meeting | November 14, 2026", "2026-11-14"),
    video("forum", "Essex Town Meeting Public Forum | November 10, 2026", "2026-11-10"),
    video("selectmen", "Essex Board of Selectmen Meeting | November 9, 2026", "2026-11-09"),
]


@pytest.fixture
def data_dir(tmp_path):
    store = {m["id"]: m for m in [meeting("ac-1", "Board of Selectmen", "2026-11-09")]}
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    return tmp_path


@pytest.fixture
def config():
    config = copy.deepcopy(load_config("gloucester"))
    config["town"]["name"] = "Essex"
    config["meetings"] = {}
    config["recordings"] = {"sources": [{"platform": "youtube", "playlist": "PL1", "boards": "listed"}]}
    config[recording_meetings.TABLE] = {"source_name": "1623 Studios"}
    return config


def test_a_town_meeting_the_calendars_dont_list_is_made_from_its_recordings(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform(VIDEOS))
    recording_meetings.check(config)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    kept = recordings.load(data_dir)
    # Only Essex's own Town Meeting is kept as Town Meeting's; another town's and the forum aren't kept at all.
    assert {k: (v["board"], v.get("makes_meeting", False), v["meeting"]) for k, v in kept.items()} == {
        "youtube-edited": ("Town Meeting", True, None), "youtube-live": ("Town Meeting", True, None),
        "youtube-selectmen": ("Board of Selectmen", False, "ac-1")}
    assert any("the daily run lists it from this recording" in line for line in status["unmatched"])

    # The daily run lists the meeting from them: one, for both recordings.
    fetch_meetings.run(config, None, data_dir, now=NOW)
    store = meeting_store.load_store(data_dir)
    made = store["recording-town-meeting-2026-11-16"]
    assert made["body"] == "Town Meeting" and made["source"] == "recording" and made["date"] == "2026-11-16"
    assert made["start_time"] is None and made["source_name"] == "1623 Studios"
    assert made["posted_title"] == "Essex Fall Town Meeting | November 16, 2026" and made["title"] == "Town Meeting"
    assert sum(m.get("source") == "recording" for m in store.values()) == 1
    meetings, _ = listings.read(data_dir)
    assert meetings["recording-town-meeting-2026-11-16"]["slug"] == "2026-11-16-town-meeting"
    # The meetings' status counts the calendars only: a recording comes days after its meeting.
    assert json.loads((data_dir / "meetings" / "status.json").read_text())["calendars"] == {}

    # The next recordings run matches both to it, and transcribes the meeting once.
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    kept = recordings.load(data_dir)
    assert kept["youtube-edited"]["meeting"] == kept["youtube-live"]["meeting"] == "recording-town-meeting-2026-11-16"
    # An event about Essex's Town Meeting is named in the status, for a person to see; Rockport's isn't.
    assert status["unmatched"] == ["Essex Town Meeting Public Forum | November 10, 2026 (youtube-forum): no board "
                                   "listed that day is named in its title"]
    meetings, _ = listings.read(data_dir)
    todo = fetch_recordings.to_transcribe(kept, meetings, "2026-11-01")
    assert len([r for r in todo if r["board"] == "Town Meeting"]) == 1


def test_without_the_table_no_meeting_is_made(config, data_dir, monkeypatch):
    del config[recording_meetings.TABLE]
    use(monkeypatch, FakePlatform(VIDEOS))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert set(recordings.load(data_dir)) == {"youtube-selectmen"}
    fetch_meetings.run(config, None, data_dir, now=NOW)
    assert not any(m.get("source") == "recording" for m in meeting_store.load_store(data_dir).values())


def test_a_town_meeting_the_calendars_list_is_matched_not_made(config, data_dir, monkeypatch):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-2"] = meeting("ac-2", "Town Meeting", "2026-11-16", title="Special Town Meeting")
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    use(monkeypatch, FakePlatform(VIDEOS[:2]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    kept = recordings.load(data_dir)
    assert {k: (v["meeting"], v.get("makes_meeting", False)) for k, v in kept.items()} == {
        "youtube-edited": ("ac-2", False), "youtube-live": ("ac-2", False)}
    assert recording_meetings.meetings(data_dir, config[recording_meetings.TABLE]) == []


def test_a_special_session_is_named_so(data_dir):
    recordings.save(data_dir, {"youtube-x": {
        **video("x", "Essex Special Town Meeting | November 16, 2026", "2026-11-16"), "board": "Town Meeting",
        "makes_meeting": True, "found_at": "2026-11-17T06:00:00-05:00"}})
    [made] = recording_meetings.meetings(data_dir, {"source_name": "1623 Studios"})
    assert made["special"] is True and made["title"] == "Special Town Meeting"


def test_the_table_needs_who_posts_the_recordings_and_a_listed_source(config):
    config[recording_meetings.TABLE] = {}
    with pytest.raises(SystemExit, match="needs source_name"):
        recording_meetings.check(config)
    config[recording_meetings.TABLE]["source_name"] = "1623 Studios"
    config["recordings"]["sources"][0]["boards"] = {"Board of Selectmen": "Selectmen"}
    with pytest.raises(SystemExit, match="whose boards are 'listed'"):
        recording_meetings.check(config)


def test_an_annual_and_a_special_town_meeting_the_same_night_are_two_meetings(config, data_dir, monkeypatch):
    """A Special Town Meeting held within the Annual's night: a meeting each, each recording matched to its own."""
    use(monkeypatch, FakePlatform([video("annual", "Essex Annual Town Meeting | November 16, 2026", "2026-11-16"),
                                   video("special", "Essex Special Town Meeting | November 16, 2026", "2026-11-16")]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    fetch_meetings.run(config, None, data_dir, now=NOW)
    store = meeting_store.load_store(data_dir)
    assert store["recording-town-meeting-2026-11-16"]["title"] == "Town Meeting"
    assert store["recording-town-meeting-2026-11-16-special"]["title"] == "Special Town Meeting"
    meetings, _ = listings.read(data_dir)
    assert {"recording-town-meeting-2026-11-16", "recording-town-meeting-2026-11-16-special"} <= set(meetings)
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    kept = recordings.load(data_dir)
    assert kept["youtube-annual"]["meeting"] == "recording-town-meeting-2026-11-16"
    assert kept["youtube-special"]["meeting"] == "recording-town-meeting-2026-11-16-special"
    todo = fetch_recordings.to_transcribe(kept, listings.read(data_dir)[0], "2026-11-01")
    assert {r["id"] for r in todo} == {"youtube-annual", "youtube-special"}


def test_a_town_meeting_title_not_read_is_in_the_status(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([video("forum", "Essex Town Meeting Public Forum | November 10, 2026", "2026-11-10")]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert status["unmatched"] == ["Essex Town Meeting Public Forum | November 10, 2026 (youtube-forum): no board "
                                   "listed that day is named in its title"]
