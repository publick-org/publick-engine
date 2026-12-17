"""Whether a listing may take meetings off (pipeline/listing_guard.py): a listing that answers empty, far short of
what it listed before, or without most of the meetings ahead keeps its meetings and fails the step."""

from datetime import date, timedelta

import pytest

from pipeline import listing_guard
from pipeline.listing_guard import SHORT_RUNS, SMALL, Listings

PAGE = "https://example.org/meetings"
OTHER = "https://example.org/other"
DAY = date(2026, 10, 1)


def upcoming(n: int, key: str = PAGE) -> list[dict]:
    return [{"id": f"{key}-{i}", "date": "2026-10-20", "listed": True, "key": key} for i in range(n)]


def run(status: dict, count: int | None, meetings: list[dict], listed: set, day: date = DAY,
        keys=(PAGE,)) -> tuple[int, dict]:
    """A run that reads PAGE (count, or a lookup by id where None) and takes its meetings off: how many it took
    off, and its status."""
    guard = Listings(status, keys)
    if count is None:
        guard.asked(PAGE)
    else:
        guard.read(PAGE, count)
    taken = guard.unlist(meetings, listed, day.isoformat(), "stamp", lambda m: m["key"])
    return taken, guard.status()


def first(n: int = 10) -> dict:
    """The status of a run that listed n meetings."""
    return run({}, n, [], set())[1]


def test_a_listing_with_meetings_takes_off_those_it_no_longer_lists():
    meetings = upcoming(4)
    taken, status = run(first(), 11, meetings, {meetings[0]["id"], meetings[1]["id"]})
    assert taken == 2 and [m["listed"] for m in meetings] == [True, True, False, False]
    assert meetings[3]["history"][-1]["field"] == "listed"
    assert status == {"listings": {PAGE: 11}, "short_listings": {}}


def test_a_listing_of_none_takes_none_off():
    """On the first run as on any, on any day: nothing listed says nothing of what's left out."""
    status, meetings = {}, upcoming(1)
    for day in range(SHORT_RUNS + 1):
        taken, status = run(status, 0, meetings, set(), DAY + timedelta(days=day))
        assert taken == 0 and meetings[0]["listed"]
        assert status["short_listings"][PAGE]["never"] and listing_guard.checks("t", "n", status) == 1
    # With nothing at stake, it fails nothing.
    assert run({}, 0, [], set()) == (0, {"listings": {PAGE: 0}, "short_listings": {}})


@pytest.mark.parametrize("before, now", [(10, 0), (10, 4), (SMALL + 1, 1), (1, 0)])
def test_a_short_listing_keeps_its_meetings_and_is_reported(before, now, capsys):
    meetings = upcoming(1)
    taken, status = run(first(before), now, meetings, set())
    assert taken == 0 and meetings[0]["listed"]
    # Judged against what it listed when last taken as it was.
    assert status["listings"] == {PAGE: before}
    assert status["short_listings"] == {PAGE: {"listed": now, "before": before, "taking_off": 1, "upcoming": 1,
                                               "runs": 1, "on": DAY.isoformat(),
                                               **({"never": True} if now == 0 and before > SMALL else {})}}
    assert listing_guard.checks("page_meetings", "The district", status) == 1
    assert f"listing {now} meetings where it listed {before}" in capsys.readouterr().out


def test_a_shorter_listing_that_would_take_nothing_off_fails_nothing(capsys):
    """A page of this year's meetings in January: nothing at stake, nothing fails; its count is the one to judge by
    once it's held SHORT_RUNS days."""
    status, meetings = first(24), upcoming(1)
    taken, status = run(status, 1, meetings, {f"{PAGE}-0"})
    assert status["listings"] == {PAGE: 24} and status["short_listings"][PAGE]["taking_off"] == 0
    assert listing_guard.checks("page_meetings", "The district", status) == 0
    assert "none of its upcoming meetings would be taken off" in capsys.readouterr().out
    taken, status = run(status, 1, meetings, {f"{PAGE}-0"}, DAY + timedelta(days=1))
    assert status == {"listings": {PAGE: 1}, "short_listings": {}}


def test_a_baseline_isnt_lowered_by_one_short_answer():
    """A page that lists 3 of its 40 meetings, with the one ahead among them, then 3 without it: still short."""
    status, meetings = first(40), upcoming(1)
    _, status = run(status, 3, meetings, {f"{PAGE}-0"})
    taken, status = run(status, 3, meetings, set(), DAY + timedelta(days=1))
    assert taken == 1  # two days in a row: taken as it is
    status, meetings = first(40), upcoming(1)
    _, status = run(status, 3, meetings, {f"{PAGE}-0"})
    _, status = run(status, 40, meetings, {f"{PAGE}-0"}, DAY + timedelta(days=1))
    taken, status = run(status, 3, meetings, set(), DAY + timedelta(days=2))
    assert taken == 0 and status["short_listings"][PAGE]["runs"] == 1


def test_short_runs_count_in_a_row_of_the_runs_that_read_it():
    """A day with no run, or a run that can't read the listing, neither counts nor starts the count again."""
    status, meetings = first(10), upcoming(1)
    _, status = run(status, 4, meetings, set())
    guard = Listings(status, [PAGE])
    guard.unlist(meetings, set(), (DAY + timedelta(days=1)).isoformat(), "stamp", lambda m: m["key"])
    status = guard.status()
    assert status["short_listings"][PAGE]["unread"] and listing_guard.checks("t", "n", status) == 0
    taken, status = run(status, 4, meetings, set(), DAY + timedelta(days=5))
    assert taken == 1


def test_a_listing_read_only_in_part_takes_nothing_off_until_it_has_held():
    status, meetings = first(10), upcoming(1)
    for day in range(SHORT_RUNS):
        guard = Listings(status, [PAGE])
        guard.read(PAGE, 10, whole=False)
        taken = guard.unlist(meetings, set(), (DAY + timedelta(days=day)).isoformat(), "stamp", lambda m: m["key"])
        status = guard.status()
        if day < SHORT_RUNS - 1:
            assert taken == 0 and status["short_listings"][PAGE]["read_in_part"]
    assert taken == 1 and status["listings"] == {PAGE: 10}


@pytest.mark.parametrize("before, now", [(10, 5), (SMALL, 1)])
def test_half_or_more_or_a_small_listing_one_short_takes_its_meetings_off(before, now):
    meetings = upcoming(1)
    assert run(first(before), now, meetings, set())[0] == 1


def short_days(before: int, now: int, days: int, ahead: int = 1):
    """`days` daily runs of a listing that lists `now` where it listed `before`: what the last took off, its status,
    and the meetings."""
    status, meetings = first(before), upcoming(ahead)
    for day in range(days):
        taken, status = run(status, now, meetings, set(), DAY + timedelta(days=day))
    return taken, status, meetings


def test_a_listing_short_on_days_in_a_row_is_taken_as_it_is(capsys):
    taken, status, meetings = short_days(10, 4, SHORT_RUNS)
    assert taken == 1 and not meetings[0]["listed"]
    assert status["listings"] == {PAGE: 4} and status["short_listings"] == {}
    assert status["short_listings_accepted"][PAGE]["runs"] == SHORT_RUNS
    assert listing_guard.checks("page_meetings", "The district", status) == 0
    assert "taken as it is" in capsys.readouterr().out


def test_a_run_again_the_same_day_doesnt_count_toward_taking_it_as_it_is():
    status, meetings = first(10), upcoming(1)
    for _ in range(SHORT_RUNS + 1):
        taken, status = run(status, 4, meetings, set())
    assert taken == 0 and meetings[0]["listed"] and status["short_listings"][PAGE]["runs"] == 1


def test_a_listing_of_none_is_never_taken_as_it_is_where_it_listed_more_than_a_few():
    taken, status, meetings = short_days(10, 0, SHORT_RUNS + 2)
    assert taken == 0 and meetings[0]["listed"] and status["short_listings"][PAGE]["runs"] == SHORT_RUNS + 2
    assert status["listings"] == {PAGE: 10}


def test_a_small_listing_of_none_is_taken_as_it_is_after_its_days():
    taken, status, meetings = short_days(SMALL, 0, SHORT_RUNS)
    assert taken == 1 and status["listings"] == {PAGE: 0}


def test_a_listing_back_to_what_it_listed_starts_its_count_again():
    status, meetings = first(10), upcoming(1)
    _, status = run(status, 3, meetings, set())
    _, status = run(status, 10, meetings, {meetings[0]["id"]}, DAY + timedelta(days=1))
    assert status["short_listings"] == {}
    taken, status = run(status, 3, meetings, set(), DAY + timedelta(days=2))
    assert taken == 0 and status["short_listings"][PAGE]["runs"] == 1


def test_a_listing_not_read_keeps_its_count_and_its_days():
    _, status = run(first(10), 0, upcoming(1), set())
    guard = Listings(status, [PAGE, OTHER])
    guard.read(OTHER, 5)
    meetings = upcoming(1) + upcoming(1, OTHER)
    assert guard.unlist(meetings, set(), DAY.isoformat(), "stamp", lambda m: m["key"]) == 1
    assert [m["listed"] for m in meetings] == [True, False]
    kept = guard.status()
    assert kept["listings"] == {PAGE: 10, OTHER: 5}
    assert kept["short_listings"] == {PAGE: {**status["short_listings"][PAGE], "unread": True}}


def test_a_listing_the_config_no_longer_names_is_dropped():
    """Its short days would otherwise fail the step for good."""
    _, status = run(first(10), 0, upcoming(1), set())
    guard = Listings(status, [OTHER])
    guard.read(OTHER, 5)
    guard.unlist([], set(), DAY.isoformat(), "stamp", lambda m: m["key"])
    assert guard.status() == {"listings": {OTHER: 5}, "short_listings": {}}


def test_a_listing_that_would_take_off_most_meetings_ahead_is_short(capsys):
    """A listing that still lists past meetings but none ahead (a changed query) isn't every meeting called off."""
    status, meetings = first(20), upcoming(SMALL + 2)
    kept = {meetings[0]["id"]}
    taken, status = run(status, 20, meetings, kept)
    assert taken == 0 and all(m["listed"] for m in meetings)
    assert status["short_listings"][PAGE] == {"taking_off": SMALL + 1, "upcoming": SMALL + 2, "runs": 1,
                                              "on": DAY.isoformat()}
    assert listing_guard.checks("page_meetings", "The district", status) == 1
    assert "would take off 3 of its 4 upcoming meetings" in capsys.readouterr().out
    taken, status = run(status, 20, meetings, kept, DAY + timedelta(days=1))
    assert taken == SMALL + 1 and status["short_listings"] == {} and status["short_listings_accepted"]


@pytest.mark.parametrize("ahead, going", [(SMALL, SMALL), (4, 2)])
def test_a_few_meetings_ahead_or_half_of_them_called_off_are_taken_off(ahead, going):
    meetings = upcoming(ahead)
    taken, status = run(first(20), 20, meetings, {m["id"] for m in meetings[going:]})
    assert taken == going and status["short_listings"] == {}


def test_past_meetings_and_those_already_off_are_left_alone():
    meetings = [{"id": "past", "date": "2026-09-01", "listed": True, "key": PAGE},
                {"id": "off", "date": "2026-10-20", "listed": False, "key": PAGE}]
    assert run(first(), 10, meetings, set())[0] == 0 and not meetings[1].get("history")


def test_posts_asked_for_by_id_are_judged_by_what_they_would_take_off():
    assert run({}, None, upcoming(1), set())[0] == 1
    taken, status = run({}, None, upcoming(SMALL + 3), set())
    assert taken == 0 and status["short_listings"][PAGE]["taking_off"] == SMALL + 3
    assert status["listings"] == {}


def test_a_status_written_otherwise_reads_as_none():
    guard = Listings({"listings": ["x"], "short_listings": {PAGE: "x", "b": {"runs": True}}}, [PAGE, "b"])
    assert guard.before == {} and guard.short_before == {}
