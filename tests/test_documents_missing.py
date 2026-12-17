"""A source that still lists meetings but whose documents have stopped coming, judged by its own history
(pipeline/documents_missing.py), for every reader and every city calendar."""

from datetime import date, datetime, timedelta

import pytest
from conftest import TZ

from pipeline import documents_missing, fetch_meetings, http, meeting_reader
from pipeline.documents_missing import quiet_stretch
from pipeline.fetch_meetings import Calendar
from pipeline.meeting_reader import Reader
from pipeline.meeting_store import load_store

TODAY = "2026-12-13"


def meeting(day: str, documented: bool = True, lag: int = 0, source: str = "example", **fields) -> dict:
    """A past meeting recorded the week before its day, with an agenda saved `lag` days after its day (or the day
    before it, lag 0), or none."""
    seen = (date.fromisoformat(day) - timedelta(days=7)).isoformat()
    m = {"id": f"{source}-{day}-{len(fields)}", "source": source, "date": day, "first_seen": f"{seen}T08:00:00-05:00",
         "start_time": "18:00", "body": "Planning Board", "status": "scheduled", "title": "Planning Board", **fields}
    if documented:
        saved = date.fromisoformat(day) + timedelta(days=lag if lag else -1)
        m["agendas"] = [{"id": "a", "sha256": "0" * 64, "fetched_at": f"{saved.isoformat()}T08:00:00-05:00"}]
    return m


def weekly(start: str, count: int, **kw) -> list[dict]:
    first = date.fromisoformat(start)
    return [meeting((first + timedelta(weeks=i)).isoformat(), **kw) for i in range(count)]


def test_a_source_that_posts_for_every_meeting_is_reported_after_a_few_without():
    history = weekly("2026-06-01", 20)
    quiet = weekly("2026-10-26", 7, documented=False)
    # 20 of 21 (the history counted as if one more had none): 0.048^3 > 1e-4, ^4 isn't.
    assert quiet_stretch(history + quiet[:3], TODAY) is None
    found = quiet_stretch(history + quiet[:4], TODAY)
    assert found and found["meetings"] == 4 and found["since"] == "2026-10-26" and found["rate"] == 0.95
    # One document since, and it's quiet again.
    assert quiet_stretch(history + quiet[:4] + [meeting("2026-12-10")], TODAY) is None


def test_a_new_source_or_one_with_little_history_is_never_reported():
    assert quiet_stretch(weekly("2026-10-01", 5) + weekly("2026-11-05", 5, documented=False), TODAY) is None
    assert quiet_stretch(weekly("2026-11-01", 6, documented=False), TODAY) is None
    assert quiet_stretch([], TODAY) is None


def test_a_source_that_only_dates_meetings_is_never_reported():
    assert quiet_stretch(weekly("2026-01-05", 49, documented=False), TODAY) is None


def test_minutes_posted_weeks_late_arent_taken_for_a_broken_reader():
    # A source of minutes only, saved four weeks after each meeting: its last month has none, as it always has.
    history = weekly("2026-03-02", 30, lag=28)
    recent = weekly("2026-10-05", 10, documented=False)
    assert quiet_stretch(history + recent[-4:], TODAY) is None
    # Ten weeks with none is past its own lag.
    assert quiet_stretch(history + recent, TODAY)


def test_called_off_unlisted_and_upcoming_meetings_dont_count():
    history = weekly("2026-06-01", 20)
    quiet = weekly("2026-11-02", 3, documented=False)
    others = [meeting("2026-11-20", False, status="cancelled"),
              meeting("2026-11-21", False, title="CANCELLED: Planning Board"),
              meeting("2026-11-22", False, listed=False), meeting("2026-12-20", False)]
    assert quiet_stretch(history + quiet + others, TODAY) is None
    assert quiet_stretch(history + quiet + others + [meeting("2026-12-07", False)], TODAY)["meetings"] == 4


def test_postponed_meetings_and_records_without_a_day_dont_count():
    history = weekly("2026-06-01", 20)
    quiet = weekly("2026-11-02", 3, documented=False)
    odd = [meeting("2026-11-25", False, status="postponed"), meeting("2026-11-26", False, status="rescheduled"),
           {**meeting("2026-11-27", False), "date": "someday"}, {**meeting("2026-11-28", False), "date": None}]
    assert quiet_stretch(history + quiet + odd, TODAY) is None


def test_each_board_is_judged_by_its_own_rate():
    # A council that always posts, in recess; committees that seldom post keep meeting.
    council = weekly("2026-03-02", 20)
    committee = weekly("2026-03-04", 20, documented=False, body="Trails Committee")[:15] + weekly(
        "2026-07-15", 5, body="Trails Committee")
    late = weekly("2026-11-04", 5, documented=False, body="Trails Committee")
    assert quiet_stretch(council + committee + late, TODAY) is None
    # The council's own meetings with none are another matter.
    assert quiet_stretch(council + committee + weekly("2026-11-02", 5, documented=False), TODAY)
    # A new board is judged near the source's rate: a few meetings with none is too few, many aren't.
    assert quiet_stretch(council + weekly("2026-11-25", 2, documented=False, body="New Task Force"), TODAY) is None
    assert quiet_stretch(council + weekly("2026-10-07", 10, documented=False, body="New Task Force"), TODAY)


def test_documents_in_another_listing_count():
    history = weekly("2026-06-01", 20)
    quiet = weekly("2026-10-26", 6, documented=False)
    portal = {documents_missing.board_day(m) for m in quiet}
    assert quiet_stretch(history + quiet, TODAY)
    assert quiet_stretch(history + quiet, TODAY, portal) is None


def test_meetings_listed_before_the_source_saved_documents_dont_lower_its_rate():
    # A listing that reaches back a year before its first saved document: those meetings never had one read.
    backfill = weekly("2026-01-05", 30, documented=False)
    history = weekly("2026-08-03", 12)
    quiet = weekly("2026-10-26", 6, documented=False)
    assert quiet_stretch(backfill + history + quiet, TODAY)["rate"] == 0.92


def test_a_link_the_listing_gives_is_a_document():
    history = [{**meeting(m["date"], False), "minutes_url": "https://city.example/m.pdf"}
               for m in weekly("2026-06-01", 20)]
    assert quiet_stretch(history + weekly("2026-10-26", 6, documented=False), TODAY)


# ---- Every reader: judged from the store once its run is done --------------------------------------------

CONFIG = {"slug": "town", "town": {"name": "Town"}, "site": {"user_agent": "publick-test", "timezone": "America/New_York"},
          "example_meetings": {"source_name": "Example Schools"}}
NOW = datetime(2026, 12, 13, 9, tzinfo=TZ)
READER = Reader("example_meetings", "example", "The example portal")


def reads(store_meetings):
    def read(job):
        for m in store_meetings:
            job.store[m["id"]] = m
        return {"errors": []}
    return read


def test_a_reader_whose_documents_stop_fails_with_its_own_kind(tmp_path, monkeypatch, capsys):
    quiet = weekly("2026-06-01", 20) + weekly("2026-10-26", 6, documented=False)
    # Another source's meetings in the town's store are its own business.
    others = weekly("2026-06-01", 20, source="other")
    status = meeting_reader.run(READER, reads(quiet + others), CONFIG, None, tmp_path, NOW)
    assert status["documents_missing"]["meetings"] == 6
    assert len(load_store(tmp_path)) == 46
    noted = tmp_path / "failed"
    monkeypatch.setenv(http.FAILED_SOURCES_ENV, str(noted))
    monkeypatch.setattr(meeting_reader, "load_config", lambda town: CONFIG)
    monkeypatch.setattr("sys.argv", ["fetch", "--data", str(tmp_path)])
    assert meeting_reader.main(READER, lambda config, client, data_dir: status, None) == 1
    assert noted.read_text() == "example_meetings\tExample Schools\tdocuments_missing\t\n"
    assert "::error::The example portal: no document for its last 6 past meetings (since 2026-10-26)" in (
        capsys.readouterr().out)


def test_a_record_it_cant_judge_never_costs_the_run(tmp_path, monkeypatch, capsys):
    def broken(*a):
        raise ValueError("odd record")
    monkeypatch.setattr(documents_missing, "quiet_stretch", broken)
    status = meeting_reader.run(READER, reads(weekly("2026-06-01", 3)), CONFIG, None, tmp_path, NOW)
    assert "documents_missing" not in status and len(load_store(tmp_path)) == 3
    assert "Couldn't judge" in capsys.readouterr().out
    c = Calendar("CivicClerk", lambda *a: [], lambda m: True)
    assert fetch_meetings.quiet_calendars([c], {"x": meeting("2026-12-01")}, TODAY) == {}


def test_a_reader_that_judges_its_own_listing_isnt_judged_again(tmp_path):
    quiet = weekly("2026-06-01", 20) + weekly("2026-10-26", 6, documented=False)
    own = Reader("example_meetings", "example", "The example portal", judges_documents=True)
    assert "documents_missing" not in meeting_reader.run(own, reads(quiet), CONFIG, None, tmp_path, NOW)
    assert "documents_missing" in meeting_reader.run(READER, reads(quiet), CONFIG, None, tmp_path, NOW)


@pytest.mark.parametrize("table", ["schedule_meetings", "ical_meetings"])
def test_a_reader_of_dates_only_isnt_judged(tmp_path, table):
    source = table.removesuffix("_meetings")
    quiet = weekly("2026-06-01", 20, source=source) + weekly("2026-10-26", 6, documented=False, source=source)
    assert meeting_reader.quiet(Reader(table, None, "x"), {m["id"]: m for m in quiet}, TODAY) is None


# ---- Every city calendar: judged after the run, by the meetings it owns ------------------------------------

def test_each_city_calendar_is_judged_by_its_own_meetings(tmp_path, monkeypatch):
    noted = tmp_path / "failed"
    monkeypatch.setenv(http.FAILED_SOURCES_ENV, str(noted))
    quiet = weekly("2026-06-01", 20, source="civicclerk") + weekly("2026-10-26", 6, documented=False, source="civicclerk")
    fine = weekly("2026-06-01", 26, source="legistar", body="City Council")
    dated = weekly("2026-06-01", 26, documented=False, source="schedule")
    store = {m["id"]: m for m in quiet + fine + dated}

    def calendar(name, source, table):
        c = Calendar(name, lambda *a: [], lambda m: m.get("source") == source)
        c.table = table
        return c
    read = [calendar("CivicClerk", "civicclerk", "meetings.civicclerk"),
            calendar("Legistar", "legistar", "meetings.legistar"),
            calendar("Published schedule", "schedule", "schedule_meetings")]
    found = fetch_meetings.quiet_calendars(read, store, TODAY)
    assert list(found) == ["CivicClerk"] and found["CivicClerk"]["meetings"] == 6
    assert noted.read_text() == "meetings.civicclerk\tCivicClerk\tdocuments_missing\t\n"
    assert documents_missing.describe(found["CivicClerk"]).startswith("no document for its last 6 past meetings")


# ---- A reader whose files stop downloading: judged from its failed_files (pipeline/revize.py Tries) ----------

def given_up(day: str, n: int, start: int = 0, **entry) -> dict:
    """n files given up, first failing on day and the day after by turns: as revize.Tries keeps them in
    failed_files, the last failure a page where the file should be."""
    def first(i: int) -> str:
        return (date.fromisoformat(day) + timedelta(days=i % 2)).isoformat()
    return {f"https://files.example/{start + i}.pdf": {"tries": 3, "last": day, "gone": False, "seen": day,
                                                         "kind": "reader_error", "status": None, "first": first(i),
                                                         "file": True, **entry} for i in range(n)}


def saving(count: int, last: str = "2026-11-30") -> list[dict]:
    """A source's weekly meetings, each with an agenda saved, the last on day last."""
    first = date.fromisoformat(last) - timedelta(weeks=count - 1)
    return [{**m, "agendas": [{**m["agendas"][0], "source_url": f"https://files.example/saved-{i}.pdf"}]}
            for i, m in enumerate(weekly((first + timedelta(days=1)).isoformat(), count))]


def test_files_given_up_since_the_last_save_are_reported_by_the_sources_own_history():
    history = saving(9)
    # 9 saved in the history, none failed: a file fails with chance 1/11, and three in a row 0.00075 > 1e-4.
    assert documents_missing.downloads_failing(given_up("2026-12-05", 3), history, TODAY) is None
    found = documents_missing.downloads_failing(given_up("2026-12-05", 4), history, TODAY)
    assert found == {"files": 4, "since": "2026-12-05", "saved_last": "2026-11-30", "rate": 0.09, "chance": 6.8e-05}
    assert documents_missing.describe_downloads(found).startswith(
        "4 files given up after failing on every try since 2026-12-05, none saved since 2026-11-30")
    # Files that first failed all on one day are one posting's broken links.
    assert documents_missing.downloads_failing(given_up("2026-12-05", 6, first="2026-12-05"), history, TODAY) is None
    # A file saved after them: the host works.
    assert documents_missing.downloads_failing(given_up("2026-12-05", 6), saving(9, last="2026-12-08"), TODAY) is None


def test_a_source_that_often_fails_needs_more_files_given_up():
    history = saving(9)
    # Three older files given up beside nine saved: 4/14 a file, so five in a row aren't enough, and eight are.
    old = given_up("2026-10-01", 3, start=100)
    assert documents_missing.downloads_failing({**old, **given_up("2026-12-05", 5)}, history, TODAY) is None
    assert documents_missing.downloads_failing({**old, **given_up("2026-12-05", 8)}, history, TODAY)["files"] == 8
    # Saves from before the history's DOWNLOADS_HISTORY_DAYS aren't counted: the same rate from a longer one.
    assert documents_missing.downloads_failing({**old, **given_up("2026-12-05", 8)}, saving(20), TODAY)["rate"] == 0.29


def test_whats_saved_kept_before_first_failures_or_not_yet_given_up_isnt_a_stretch():
    history = saving(9)
    failed = given_up("2026-12-05", 5)
    # A saved document at the same address (a Google Doc read again) isn't missing.
    saved = [{**history[-1], "agendas": [{**history[-1]["agendas"][0], "source_url": u}]} for u in list(failed)[:2]]
    assert documents_missing.downloads_failing(failed, history + saved, TODAY) is None
    # An entry kept before first days were is history, never the stretch.
    assert documents_missing.downloads_failing(given_up("2026-12-05", 5, first=None), history, TODAY) is None
    # Files not yet failed on every try, pages, a file of a kind that isn't read, and files whose host last didn't
    # answer, timed out, failed or refused aren't given up for this: a site down stops its run, and a refusal is
    # its own cause.
    from pipeline import revize
    assert revize.given_up_files({**given_up("2026-12-05", 2, tries=2), **given_up("2026-12-05", 2, start=10, file=False),
                                  **given_up("2026-12-05", 2, start=20, gone=True),
                                  **given_up("2026-12-05", 1, start=30, kind="timeout"),
                                  **given_up("2026-12-05", 1, start=40, kind="connection"),
                                  **given_up("2026-12-05", 1, start=50, kind="http", status=503),
                                  **given_up("2026-12-05", 1, start=60, kind="browser_check", status=403)}) == {}
    assert len(revize.given_up_files({**given_up("2026-12-05", 2, gone=True, kind="http", status=404),
                                      **given_up("2026-12-05", 1, start=10, kind="http", status=401)})) == 3


def test_a_source_that_never_saved_a_file_needs_many_given_up():
    # No history at all: a file fails with chance 1/2, so 14 in a row.
    assert documents_missing.downloads_failing(given_up("2026-12-05", 13), [], TODAY) is None
    assert documents_missing.downloads_failing(given_up("2026-12-05", 14), [], TODAY)["saved_last"] is None


def test_a_reader_whose_files_stop_downloading_fails_with_its_own_kind(tmp_path, monkeypatch, capsys):
    def read(job):
        for m in saving(9):
            job.store[m["id"]] = m
        return {"errors": ["https://files.example/0.pdf: not a PDF"], "failed_files": given_up("2026-12-05", 4)}
    status = meeting_reader.run(READER, read, CONFIG, None, tmp_path, NOW)
    assert status["downloads_failing"]["files"] == 4 and "documents_missing" not in status
    noted = tmp_path / "failed"
    monkeypatch.setenv(http.FAILED_SOURCES_ENV, str(noted))
    monkeypatch.setattr(meeting_reader, "load_config", lambda town: CONFIG)
    monkeypatch.setattr("sys.argv", ["fetch", "--data", str(tmp_path)])
    assert meeting_reader.main(READER, lambda config, client, data_dir: status, None) == 1
    assert noted.read_text() == "example_meetings\tExample Schools\tdownloads_failing\t\n"
    assert "::error::The example portal: 4 files given up" in capsys.readouterr().out
    # A reader without failed_files isn't judged; one it can't judge never costs the run.
    assert "downloads_failing" not in meeting_reader.run(READER, reads(saving(9)), CONFIG, None, tmp_path, NOW)
    monkeypatch.setattr(documents_missing, "downloads_failing", lambda *a: 1 / 0)
    assert "downloads_failing" not in meeting_reader.run(READER, read, CONFIG, None, tmp_path, NOW)


def test_a_readers_errors_are_dated_from_the_first_run_of_those_in_a_row(tmp_path):
    def run(errors, day):
        when = datetime.fromisoformat(f"{day}T09:00:00").replace(tzinfo=TZ)
        return meeting_reader.run(READER, lambda job: {"errors": errors}, CONFIG, None, tmp_path, when)
    assert run(["a"], "2026-12-01")["errors_since"] == "2026-12-01"
    assert run(["b"], "2026-12-02")["errors_since"] == "2026-12-01"
    assert "errors_since" not in run([], "2026-12-03")
    assert run(["c"], "2026-12-04")["errors_since"] == "2026-12-04"
