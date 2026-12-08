"""A meeting recorded with another of the same day: its listing links the recording matched to that one, as a
council's committees link the council's recording of the night they met as it (recordings.recorded_with(),
site/templates/recorded_with.html)."""

import copy
import json
import shutil
from datetime import date

import pytest

import conftest
from pipeline import build_site, coverage, recording_line, recording_share, recordings

SHARE = "https://hamden.zoom.us/rec/share/abc.def?pwd=TOKEN"


def meeting(id, day, body, **extra):
    return {"id": id, "slug": id, "source": "civicclerk", "date": day, "body": body, "title": body,
            "status": "scheduled", "listed": True, "history": [], "agendas": [], "minutes": [], **extra}


def share(meeting_id, day, **extra):
    return {"id": "zoom-1", "platform": "zoom", "board": "Legislative Council", "date": day, "meeting": meeting_id,
            "listing": meeting_id, "url": SHARE, "found_at": f"{day}T23:00:00-05:00", "source": 0, **extra}


MEETINGS = [
    meeting("council", "2026-12-01", "Legislative Council", zoom_url=SHARE),
    meeting("finance", "2026-12-01", "Legislative Council Finance Committee", zoom_url=SHARE),
    # The same share on another day's meeting (a mistake): not that day's recording.
    meeting("audit", "2026-12-02", "Legislative Council Audit Committee", zoom_url=SHARE),
    # Its own video, matched to it.
    meeting("arts", "2026-12-01", "Arts Commission", video_id="vid"),
    meeting("tree", "2026-12-01", "Tree Commission", video_id="vid"),
]


def by_id(meetings):
    return {m["id"]: copy.deepcopy(m) for m in meetings}


def test_a_meeting_linking_the_recording_matched_to_another_that_day():
    store = {"zoom-1": share("council", "2026-12-01"),
             "youtube-vid": {"id": "youtube-vid", "platform": "youtube", "video_id": "vid", "meeting": "arts"},
             # A recording of its own: not recorded with another.
             "youtube-own": {"id": "youtube-own", "platform": "youtube", "video_id": "own", "meeting": "tree"}}
    assert recordings.recorded_with(by_id(MEETINGS), store) == {"finance": "council"}
    del store["youtube-own"]
    assert recordings.recorded_with(by_id(MEETINGS), store) == {"finance": "council", "tree": "arts"}
    # A video from another time in it is another recording.
    # Not held: not recorded with another.
    for status in ("cancelled", "postponed", "rescheduled"):
        meetings = by_id(MEETINGS)
        meetings["finance"]["status"] = status
        assert "finance" not in recordings.recorded_with(meetings, store)
    assert recordings.recorded_with(by_id([*MEETINGS[3:4], meeting("tree", "2026-12-01", "Tree Commission",
                                                                   video_id="vid", video_start=600)]), store) == {}


def test_its_board_isnt_unrecorded_and_its_counted_as_found(tmp_path):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "summaries").mkdir()
    meetings = by_id(MEETINGS[:2])
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(meetings))
    sha = "a" * 64
    recordings.save(tmp_path, {"zoom-1": share("council", "2026-12-01", transcript={
        "file": "t.txt", "sha256": sha, "bytes": 10, "seconds": 3600, "transcribed_at": "2026-12-02T05:00:00-05:00"})})
    (tmp_path / "summaries" / f"{sha}.json").write_text(json.dumps({"kind": "recording",
                                                                    "generated_at": "2026-12-02T07:00:00-05:00"}))
    (tmp_path / "meetings" / recordings.STATUS_FILE).write_text(json.dumps({"updated_at": "2026-12-08T04:00:00-05:00"}))
    config = {"town": {"name": "Hamden"}, "site": {"timezone": "America/New_York"},
              "meetings": {"governing_body": "Legislative Council", "main_boards": ["Legislative Council Finance Committee"]},
              "recordings": {"since": "2026-11-01", "sources": [{"platform": "zoom", "boards": "listed"}]}}
    # No line on the committee's board, nor on its meeting's page.
    shows = recording_line.checker(config, tmp_path, date(2026, 12, 8))
    assert not shows("legislative-council-finance-committee")
    # Found, among all meetings and the main boards'.
    result = recording_share.share(config, tmp_path, today=date(2026, 12, 8))
    assert (result["all"]["found"], result["all"]["held"]) == (2, 2)
    # Summarized, by the council's summary, not missed.
    counted = coverage.coverage(config, tmp_path, today=date(2026, 12, 8))
    assert counted["steps"]["summarized"] == 2 and counted["misses"] == []


@pytest.fixture(scope="module")
def built(tmp_path_factory, data_dir, config):
    """The test town, two of its meetings of one day linking one Zoom share, matched to the first."""
    base = tmp_path_factory.mktemp("recorded-with")
    data = base / "data"
    shutil.copytree(data_dir, data)
    store = json.loads((data / "meetings" / "meetings.json").read_text())
    past = sorted((m for m in store.values() if m["date"] < conftest.BUILT_AT.date().isoformat()
                   and m.get("status") != "cancelled"), key=lambda m: m["date"])
    council = next(m for m in reversed(past) if m["body"] == "City Council")
    other = next(m for m in reversed(past) if m["body"] != "City Council")
    other["date"] = council["date"]
    for m in (council, other):
        m["zoom_url"] = SHARE
    (data / "meetings" / "meetings.json").write_text(json.dumps(store))
    recordings.save(data, {"zoom-1": {**share(council["id"], council["date"]), "board": "City Council"}})
    (data / "meetings" / recordings.STATUS_FILE).write_text(json.dumps({"updated_at": conftest.BUILT_AT.isoformat()}))
    town = copy.deepcopy(config)
    town["site"]["languages"] = ["en", "es"]
    town["recordings"] = {"sources": [{"platform": "zoom", "boards": "listed"}], "since": "2026-06-01"}
    out = base / "site"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", out, data_dir=data, now=conftest.BUILT_AT)
    return out, council, other


def test_its_page_links_the_meeting_it_was_recorded_with(built):
    out, council, other = built
    html = (out / "meetings" / other["slug"] / "index.html").read_text()
    line = html[html.index('class="source-note recorded-with"'):]
    line = line[:line.index("</p>")]
    assert f'href="/meetings/{council["slug"]}/"' in line
    assert "Recorded with" in line and "the City Council meeting of" in line
    # Under "About this page", never between the date and the decisions; and not "no recording found".
    assert html.index('<h2 id="about">') < html.index("recorded-with")
    assert "recording-line" not in html
    # Not on the meeting the recording is matched to.
    assert "recorded-with" not in (out / "meetings" / council["slug"] / "index.html").read_text()
    spanish = (out / "es" / "meetings" / other["slug"] / "index.html").read_text()
    assert "Grabada junto con" in spanish and f'href="/es/meetings/{council["slug"]}/"' in spanish
