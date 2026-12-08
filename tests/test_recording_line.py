"""The line on a board's pages when no recording of its recent meetings was found that can be read
(pipeline/recording_line.py, site/templates/recording_line.html)."""
import copy
import json
import shutil
from datetime import date

import pytest

import conftest
from pipeline import build_site, recording_line, recordings

TODAY = date(2026, 12, 8)


def meeting(id, day, body, **extra):
    return {"id": id, "slug": id, "source": "agendacenter", "date": day, "body": body, "title": body,
            "status": "scheduled", "listed": True, "history": [], "agendas": [], "minutes": [], **extra}


def recording(id, meeting_id, day, found, platform="telvue", **extra):
    return {"id": id, "platform": platform, "board": "", "date": day, "meeting": meeting_id,
            "found_at": f"{found}T05:00:00-05:00", "source": 0, "url": f"https://video.example.org/{id}",
            "title": "Meeting", "seconds": 3600, **extra}


def transcript():
    return {"file": "t.txt", "sha256": "a" * 64, "bytes": 10, "seconds": 3600,
            "transcribed_at": "2026-12-01T06:00:00-05:00"}


def config(**settings):
    return {"town": {"name": "Rockport"}, "recordings": {"sources": [{"platform": "telvue", "boards": "listed"}],
                                                        **settings}}


def unrecorded(meetings, store, today=TODAY, ran=TODAY, **settings):
    return set(recording_line.unrecorded(config(**settings), {m["id"]: m for m in meetings}, store, {}, today, ran))


# Recordings found the next day, of a board that isn't the one looked at: the town's lag is one day.
NEXT_DAY = {f"o{i}": recording(f"o{i}", None, "2026-11-01", "2026-11-02") for i in range(3)}


def test_lag_is_the_towns_own():
    # Nine found the next day, one two weeks later: the lag is the next day's, the slow one past LAG_SHARE.
    store = {str(i): recording(str(i), None, "2026-11-01", "2026-11-02") for i in range(9)}
    store["slow"] = recording("slow", None, "2026-11-01", "2026-11-15")
    assert recording_line.lag_days(store, 14) == 1
    # Mostly two weeks: two weeks, never more than recordings are looked for.
    store = {str(i): recording(str(i), None, "2026-10-01", "2026-10-20") for i in range(3)}
    assert recording_line.lag_days(store, 30) == 19
    assert recording_line.lag_days(store, 14) == 14
    # None found yet: as far back as they're looked for. One found before its meeting (a stream): a day.
    assert recording_line.lag_days({}, 60) == 60
    assert recording_line.lag_days({"s": recording("s", None, "2026-11-02", "2026-11-01")}, 14) == 1
    # A malformed date is left out, not a failed build.
    assert recording_line.lag_days({"x": {**recording("x", None, "2026-11-02", "2026-11-03"), "found_at": "?"}}, 14) == 14


def test_a_board_with_no_recording_of_its_recent_meetings():
    meetings = [meeting(f"sb-{d}", f"2026-11-{d:02}", "Select Board") for d in (3, 10, 17, 24)]
    meetings += [meeting("sc-1", "2026-11-18", "School Committee")]
    store = {"r": recording("r", "sc-1", "2026-11-18", "2026-11-19", transcript=transcript())}
    assert unrecorded(meetings, store) == {"select-board"}


def test_boards_are_the_pages_own():
    # "&" and "and", as the board's page groups them.
    meetings = [meeting("pz-1", "2026-11-03", "Planning & Zoning Commission"),
                meeting("pz-2", "2026-11-17", "Planning and Zoning Commission")]
    assert unrecorded(meetings, dict(NEXT_DAY)) == {"planning-and-zoning-commission"}
    store = {**NEXT_DAY, "r": recording("r", "pz-1", "2026-11-03", "2026-11-04", transcript=transcript())}
    assert unrecorded(meetings, store) == set()


def test_one_recording_in_the_window_turns_it_off():
    meetings = [meeting(f"sb-{d}", f"2026-11-{d:02}", "Select Board") for d in (3, 10, 17, 24)]
    # Found, and still to be transcribed from its audio: it will give a summary.
    store = {"r": recording("r", "sb-3", "2026-11-03", "2026-11-04")}
    assert unrecorded(meetings, store) == set()
    # One that used its tries gives none; nor a stream its platform never had audio for.
    store["r"]["tries"] = recordings.MAX_TRIES
    assert unrecorded(meetings, store) == {"select-board"}
    store["r"] = recording("r", "sb-3", "2026-11-03", "2026-11-04", not_ready_since="2026-11-03T18:00:00-05:00")
    del store["r"]["seconds"]
    assert unrecorded(meetings, store) == {"select-board"}


def test_only_the_last_meetings_count():
    meetings = [meeting(f"sb-{d}", f"2026-11-{d:02}", "Select Board") for d in range(1, 9)]
    store = {"r": recording("r", "sb-1", "2026-11-01", "2026-11-02")}
    # The board's recording is its eighth meeting back: past the last six, so the line is on.
    assert unrecorded(meetings, store) == {"select-board"}
    assert unrecorded(meetings, store, recent_meetings=8) == set()


def test_a_zoom_recording_counts_once_its_captions_are_read():
    meetings = [meeting("sb-1", "2026-11-17", "Select Board")]
    store = {"z": recording("z", "sb-1", "2026-11-17", "2026-11-18", platform="zoom")}
    assert unrecorded(meetings, store) == {"select-board"}
    store["z"]["transcript"] = transcript()
    assert unrecorded(meetings, store) == set()


def test_a_meeting_too_recent_for_its_recording_never_counts():
    # Recordings here are found the next day; the board's only meeting was yesterday.
    assert unrecorded([meeting("sb-1", "2026-12-07", "Select Board")], dict(NEXT_DAY)) == set()
    # Two days after: old enough.
    assert unrecorded([meeting("sb-1", "2026-12-06", "Select Board")], dict(NEXT_DAY)) == {"select-board"}
    # Found two days after: three days ago is the latest that counts.
    store = {"r": recording("r", None, "2026-11-01", "2026-11-03")}
    assert unrecorded([meeting("sb-1", "2026-12-06", "Select Board")], store) == set()
    assert unrecorded([meeting("sb-1", "2026-12-05", "Select Board")], store) == {"select-board"}
    # A recording of a meeting newer than those counted turns it off too.
    meetings = [meeting("sb-1", "2026-12-01", "Select Board"), meeting("sb-2", "2026-12-07", "Select Board")]
    store["new"] = recording("new", "sb-2", "2026-12-07", "2026-12-08")
    assert unrecorded(meetings, store) == set()


def test_only_meetings_recordings_were_looked_for():
    meetings = [meeting("sb-1", "2026-11-17", "Select Board")]
    # The recordings step has never run, or nothing says from when recordings were looked for.
    assert unrecorded(meetings, dict(NEXT_DAY), ran=None) == set()
    assert unrecorded(meetings, {}) == set()
    assert unrecorded(meetings, {}, since="2026-11-01") == {"select-board"}
    # A step that stopped running: only meetings before its last run count.
    assert unrecorded(meetings, dict(NEXT_DAY), ran=date(2026, 11, 18)) == set()
    assert unrecorded(meetings, dict(NEXT_DAY), ran=date(2026, 11, 19)) == {"select-board"}
    # Before since, or before the first run's reach (max_age_days before the first recording found).
    assert unrecorded([meeting("sb-1", "2026-10-20", "Select Board")], dict(NEXT_DAY), since="2026-11-01") == set()
    assert unrecorded([meeting("sb-1", "2026-10-10", "Select Board")], dict(NEXT_DAY)) == set()


def test_not_held_or_no_recordings_read():
    assert unrecorded([meeting("sb-1", "2026-11-17", "Select Board", status="cancelled")], dict(NEXT_DAY)) == set()
    assert unrecorded([meeting("sb-1", "2026-11-17", "Select Board", listed=False)], dict(NEXT_DAY)) == set()
    # A town that reads no recordings: no board gets the line.
    assert recording_line.unrecorded({}, {"sb-1": meeting("sb-1", "2026-11-17", "Select Board")}, {}, {}, TODAY,
                                     TODAY) == {}


def test_a_meeting_page_shows_it_for_its_boards_recent_meetings_only(tmp_path):
    (tmp_path / "meetings").mkdir()
    meetings = [meeting(f"sb-{d}", f"2026-{d}", "Select Board") for d in
                ("09-01", "11-03", "11-10", "11-17", "11-24", "12-01", "12-02", "12-03", "12-07")]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({m["id"]: m for m in meetings}))
    recordings.save(tmp_path, {**NEXT_DAY, "r": recording("r", "sb-09-01", "2026-09-01", "2026-09-02",
                                                          transcript=transcript())})
    (tmp_path / "meetings" / recordings.STATUS_FILE).write_text(json.dumps({"updated_at": "2026-12-08T04:00:00-05:00"}))
    shows = recording_line.checker(config(since="2026-08-01"), tmp_path, TODAY)
    assert shows("select-board")
    by_id = {m["id"]: m for m in meetings}
    # The last six that count are Nov 10 to Dec 3; yesterday's doesn't show it, nor the old one with its recording.
    assert [d for d in ("11-03", "11-10", "12-03", "12-07") if shows("select-board", by_id[f"sb-{d}"])] == ["11-10", "12-03"]
    assert not shows("select-board", by_id["sb-09-01"])
    assert not shows("select-board", {**by_id["sb-11-17"], "status": "cancelled"})
    assert not shows("school-committee")


@pytest.fixture(scope="module")
def built(tmp_path_factory, data_dir, config):
    """The test town reading recordings, its City Council with none found and a link to where it posts its video,
    and its Conservation Commission with one."""
    base = tmp_path_factory.mktemp("recording-line")
    data = base / "data"
    shutil.copytree(data_dir, data)
    store = json.loads((data / "meetings" / "meetings.json").read_text())
    conservation = max((m for m in store.values() if m["body"] == "Conservation Commission"
                        and m["date"] < conftest.BUILT_AT.date().isoformat()), key=lambda m: m["date"])
    recordings.save(data, {"telvue-1": recording("telvue-1", conservation["id"], conservation["date"],
                                                 conservation["date"])})
    (data / "meetings" / recordings.STATUS_FILE).write_text(json.dumps({"updated_at": conftest.BUILT_AT.isoformat()}))
    town = copy.deepcopy(config)
    town["site"]["languages"] = ["en", "es"]
    town["recordings"] = {"sources": [{"platform": "telvue", "boards": "listed"}], "since": "2026-06-01"}
    town.setdefault("participation", {})["City Council"] = {
        **town.get("participation", {}).get("City Council", {}), "video_url": "https://video.example.org/council"}
    out = base / "site"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", out, data_dir=data, now=conftest.BUILT_AT)
    return out, store


def page(out, path):
    return (out / path / "index.html").read_text()


def test_the_pages_say_it(built):
    out, store = built
    council = max((m for m in store.values() if m["body"] == "City Council"
                   and m["date"] < conftest.BUILT_AT.date().isoformat()), key=lambda m: m["date"])
    html = page(out, f"meetings/{council['slug']}")
    line = html[html.index('class="source-note recording-line"'):]
    line = line[:line.index("</p>")]
    assert "hasn&#39;t found a recording of this board&#39;s recent meetings" in line or \
        "hasn't found a recording of this board's recent meetings" in line
    assert 'href="https://video.example.org/council"' in line
    # Under "About this page", never between the date and the decisions.
    assert html.index('<h2 id="about">') < html.index("recording-line")
    board = page(out, "meetings/boards/city-council")
    assert "recording-line" in board
    assert board.index('<h2 id="past">') < board.index("recording-line")
    # In Spanish.
    assert "no ha encontrado una grabación" in page(out, f"es/meetings/{council['slug']}")
    assert "dónde publica la junta sus videos" in page(out, "es/meetings/boards/city-council")


def test_no_line_for_a_board_with_a_recent_recording_or_a_meeting_to_come(built):
    out, store = built
    assert "recording-line" not in page(out, "meetings/boards/conservation-commission")
    for m in store.values():
        if m["body"] == "Conservation Commission" or m["date"] >= conftest.BUILT_AT.date().isoformat():
            path = out / "meetings" / m["slug"] / "index.html"
            if path.exists():
                assert "recording-line" not in path.read_text(), m["slug"]


def test_recent_meetings_is_checked():
    with pytest.raises(SystemExit, match="recent_meetings"):
        recordings.check(config(recent_meetings=0))
    from pipeline.config import check_layer
    check_layer({"recordings": {"recent_meetings": 6}}, "defaults/network.toml")
    with pytest.raises(SystemExit):
        check_layer({"recordings": {"since": "2026-01-01"}}, "defaults/network.toml")
