"""Which meeting each listing is, kept from run to run (pipeline/identity.py): the rules that place a
listing, the meeting's address, and what happens when a listing changes after it's placed."""

import copy
import itertools
import json

import pytest

from pipeline import identity, listings

DAY = "2026-10-06"


def record(id, body="Planning Board", date=DAY, time=None, source="calendar", title=None, seen="2026-10-01T07:00:00", **fields):
    return {"id": id, "slug": f"{date}-own-{id}", "date": date, "body": body, "start_time": time, "first_seen": seen,
            "title": title or f"{body} Meeting", "status": "scheduled", "source": source, **fields}


def store_of(*records):
    return {m["id"]: copy.deepcopy(m) for m in records}


def grouping(ledger: dict) -> dict:
    """Each meeting's address, to its listings."""
    return {mid: sorted(e["listings"]) for mid, e in ledger["meetings"].items() if e["listings"]}


def arrive(*batches, town=""):
    """Records recorded run by run, each run keeping its identities, as the daily runs do (identity.update)."""
    store, ledger = {}, {"meetings": {}}
    for batch in batches:
        store.update(store_of(*batch))
        ledger = identity.assign(store, ledger, town)
    return store, ledger


CALENDAR = record("101", time="19:00", seen="2026-10-01T07:00:00")
AGENDA = record("agendacenter-5", source="agendacenter", title="Planning Board Agenda", seen="2026-10-02T07:00:00")
DISTRICT = record("page-2026-10-06-meeting", source="page", title="Meeting", seen="2026-10-03T07:00:00")


# ---- The address ---------------------------------------------------------------

def test_the_address_is_the_board_and_day_whichever_source_lists_it_first():
    for first in (CALENDAR, AGENDA, DISTRICT):
        others = [r for r in (CALENDAR, AGENDA, DISTRICT) if r is not first]
        _, ledger = arrive([first], others)
        assert grouping(ledger) == {"2026-10-06-planning-board": ["101", "agendacenter-5", "page-2026-10-06-meeting"]}


def test_the_same_meetings_whatever_order_the_listings_arrive_in():
    """Every order of three runs, each recording one listing, gives the meeting recorded all at once."""
    _, at_once = arrive([CALENDAR, AGENDA, DISTRICT])
    for order in itertools.permutations([CALENDAR, AGENDA, DISTRICT]):
        _, ledger = arrive(*[[r] for r in order])
        assert grouping(ledger) == grouping(at_once)


def test_the_same_identities_from_run_to_run():
    store, ledger = arrive([CALENDAR, AGENDA, DISTRICT])
    again = identity.assign(store, json.loads(json.dumps(ledger)))
    assert again == ledger
    # And whatever order the store lists its records in.
    assert identity.assign(dict(reversed(list(store.items()))), ledger) == ledger


def test_a_listing_recorded_later_joins_the_meeting_and_its_address_stays():
    store, ledger = arrive([CALENDAR])
    assert grouping(ledger) == {"2026-10-06-planning-board": ["101"]}
    store, ledger = arrive([CALENDAR], [AGENDA])
    assert grouping(ledger) == {"2026-10-06-planning-board": ["101", "agendacenter-5"]}


def test_a_board_meeting_twice_in_a_day_is_told_apart_by_its_time_or_a_number():
    _, ledger = arrive([record("1", time="17:00"), record("2", time="19:00"),
                        record("agendacenter-3", source="agendacenter", title="Planning Board Site Walk")])
    assert grouping(ledger) == {"2026-10-06-planning-board": ["1"], "2026-10-06-planning-board-1900": ["2"],
                                "2026-10-06-planning-board-2": ["agendacenter-3"]}


def test_a_second_meeting_found_later_leaves_the_first_its_address():
    _, ledger = arrive([record("2", time="19:00")], [record("1", time="17:00", seen="2026-10-02T07:00:00")])
    assert grouping(ledger) == {"2026-10-06-planning-board": ["2"], "2026-10-06-planning-board-1700": ["1"]}


def test_a_time_change_keeps_the_meeting_and_its_address():
    store, ledger = arrive([record("1", time="17:00"), record("2", time="19:00")])
    before = grouping(ledger)
    # The evening meeting moves to 5:30, the afternoon one to 7:00: neither takes the other's address.
    store["1"]["start_time"], store["2"]["start_time"] = "19:00", "17:30"
    assert grouping(identity.assign(store, ledger)) == before


def test_a_cancelled_meeting_keeps_its_listings_and_address():
    """A cancellation is a listing's status, or a notice posted as a new listing: neither makes another meeting."""
    store, ledger = arrive([CALENDAR, AGENDA])
    store["101"]["status"] = "cancelled"
    notice = record("agendacenter-6", source="agendacenter", title="Planning Board Agenda - CANCELLED", status="cancelled",
                    seen="2026-10-05T07:00:00")
    store.update(store_of(notice))
    assert grouping(identity.assign(store, ledger)) == {"2026-10-06-planning-board": ["101", "agendacenter-5", "agendacenter-6"]}


def test_a_rescheduled_meeting_keeps_its_address():
    store, ledger = arrive([CALENDAR, AGENDA])
    for m in store.values():
        m["date"] = "2026-10-08"
    after = identity.assign(store, ledger)
    assert grouping(after) == {"2026-10-06-planning-board": ["101", "agendacenter-5"]}
    assert after["meetings"]["2026-10-06-planning-board"]["date"] == "2026-10-08"


def test_a_listing_moved_to_another_day_leaves_the_meeting():
    """The calendar moves the meeting to Thursday, where the Agenda Center has posted its agenda;
    the Agenda Center's listing for Tuesday stays where it was."""
    thursday = record("agendacenter-9", date="2026-10-08", source="agendacenter", title="Planning Board Agenda")
    store, ledger = arrive([CALENDAR, AGENDA, thursday])
    store["101"]["date"] = "2026-10-08"
    after = identity.assign(store, ledger)
    assert grouping(after) == {"2026-10-06-planning-board": ["agendacenter-5"],
                               "2026-10-08-planning-board": ["101", "agendacenter-9"]}


NOV_9 = "2026-11-09"
COTW = "Salem City Council Committee of the Whole"


def test_a_meeting_whose_listings_move_to_a_board_meeting_that_day_joins_it():
    """Salem's Agenda Center row "Salem City Council Committee of the Whole" was filed under City Council, a
    meeting of its own beside the calendar's 6 PM listing of the committee. Filed under the committee, it
    joins that meeting, which was identified first, and its own page leads there."""
    calendar = record("3064", COTW, date=NOV_9, time="18:00", title=f"{COTW} Monday November 9, 2026")
    row = record("agendacenter-8477", "City Council", date=NOV_9, source="agendacenter", title="City Council Meeting",
                 posted_title=COTW)
    store, ledger = arrive([calendar, row], town="Salem")
    assert grouping(ledger) == {"2026-11-09-city-council": ["agendacenter-8477"],
                                "2026-11-09-salem-city-council-committee-of-the-whole": ["3064"]}
    store["agendacenter-8477"]["body"] = COTW
    after = identity.assign(store, ledger, "Salem")
    assert grouping(after) == {"2026-11-09-salem-city-council-committee-of-the-whole": ["3064", "agendacenter-8477"]}
    assert after["meetings"]["2026-11-09-salem-city-council-committee-of-the-whole"]["addresses"] == ["2026-11-09-city-council"]
    assert identity.assign(store, after, "Salem") == after


def test_a_moved_meeting_with_a_time_takes_the_boards_meeting_without_one():
    """The other way round: the listing that moves gives a time, and the meeting there has none."""
    row = record("agendacenter-1176", "City Council Workshop", date=NOV_9, source="agendacenter",
                 title="City Council Workshop Meeting", posted_title="City Council Workshop Agenda, 6pm")
    calendar = record("2121", "City Council", date=NOV_9, time="18:00", title="City Council Workshop", seen="2026-10-02T07:00:00")
    store, ledger = arrive([row], [calendar])
    assert grouping(ledger) == {"2026-11-09-city-council": ["2121"], "2026-11-09-city-council-workshop": ["agendacenter-1176"]}
    store["2121"]["body"] = "City Council Workshop"
    after = identity.assign(store, ledger)
    assert grouping(after) == {"2026-11-09-city-council-workshop": ["2121", "agendacenter-1176"]}
    assert after["meetings"]["2026-11-09-city-council-workshop"]["addresses"] == ["2026-11-09-city-council"]


def test_a_meeting_moved_only_to_another_day_keeps_its_address_beside_the_boards_meeting_there():
    """Two of a board's agendas, neither with a time: the one moved to the other's day stays its own meeting."""
    tuesday = record("agendacenter-5", source="agendacenter", title="Planning Board Agenda")
    thursday = record("agendacenter-9", date="2026-10-08", source="agendacenter", title="Planning Board Agenda")
    store, ledger = arrive([tuesday, thursday])
    store["agendacenter-5"]["date"] = "2026-10-08"
    assert grouping(identity.assign(store, ledger)) == {"2026-10-06-planning-board": ["agendacenter-5"],
                                                        "2026-10-08-planning-board": ["agendacenter-9"]}


def test_minutes_redated_to_the_boards_meeting_on_another_day_join_it():
    """An Archive Center's minutes first titled for the 16th, a meeting of their own, are retitled for the 10th
    (fetch_minutes): they join the calendar's meeting that day, which keeps its address, and their own leads
    there, from run to run."""
    calendar = record("12353", "City Council", date="2026-11-10", time="18:30", seen="2026-11-01T07:00:00")
    minutes = record("archive-20307", "City Council", date="2026-11-16", source="archive", title="City Council",
                     seen="2026-11-26T04:18:04")
    store, ledger = arrive([calendar], [minutes])
    assert grouping(ledger) == {"2026-11-10-city-council": ["12353"], "2026-11-16-city-council": ["archive-20307"]}
    store["archive-20307"]["date"] = "2026-11-10"
    after = identity.assign(store, ledger)
    assert grouping(after) == {"2026-11-10-city-council": ["12353", "archive-20307"]}
    assert after["meetings"]["2026-11-10-city-council"]["addresses"] == ["2026-11-16-city-council"]
    assert identity.assign(store, after) == after
    # Put together, the meeting is at the calendar's address, and the minutes' old one leads there.
    meetings, moved = listings.combined(store, ledger=after)
    assert meetings["12353"]["slug"] == "2026-11-10-city-council"
    assert meetings["12353"]["addresses"] == ["2026-11-16-city-council"] and moved == {"archive-20307": "12353"}


def test_redated_minutes_recorded_first_still_take_the_days_meeting_address():
    """The day's meeting keeps its address even where the misdated minutes were recorded before its listing."""
    minutes = record("archive-20307", "City Council", date="2026-11-16", source="archive", title="City Council",
                     seen="2026-10-20T07:00:00")
    calendar = record("12353", "City Council", date="2026-11-10", time="18:30", seen="2026-11-01T07:00:00")
    store, ledger = arrive([minutes], [calendar])
    store["archive-20307"]["date"] = "2026-11-10"
    after = identity.assign(store, ledger)
    assert grouping(after) == {"2026-11-10-city-council": ["12353", "archive-20307"]}
    assert after["meetings"]["2026-11-10-city-council"]["addresses"] == ["2026-11-16-city-council"]


def test_a_meeting_kept_for_two_boards_names_moved_to_another_day_stays_apart():
    """A meeting without a time kept for two names of a board (rule 5) is kept under each: moved to a day each
    board has a meeting, it stays apart rather than be joined twice."""
    store = store_of(record("c1", time="19:00", date="2026-10-08", seen="2026-09-01T07:00:00"),
                     record("c2", "Planning Commission", time="18:00", date="2026-10-08", seen="2026-09-01T07:00:01"),
                     record("agendacenter-1", source="agendacenter", title="Planning Board Agenda", date="2026-10-08"),
                     record("drive-1", "Planning Commission", source="drive", title="Planning Commission Agenda",
                            date="2026-10-08"))
    ledger = {"meetings": {
        "2026-10-08-planning-board": {"date": "2026-10-08", "board": "planning board", "listings": ["c1"]},
        "2026-10-08-planning-commission": {"date": "2026-10-08", "board": "planning commission", "listings": ["c2"]},
        "2026-10-06-planning-board": {"date": "2026-10-06", "board": "planning board",
                                      "also_boards": ["planning commission"], "listings": ["agendacenter-1", "drive-1"]}}}
    assert grouping(identity.assign(store, ledger)) == {"2026-10-06-planning-board": ["agendacenter-1", "drive-1"],
                                                        "2026-10-08-planning-board": ["c1"],
                                                        "2026-10-08-planning-commission": ["c2"]}


def test_a_meeting_with_a_time_moved_to_another_day_stays_beside_the_boards_meeting_there():
    """A meeting the calendar moves to a day the board has a meeting already is another meeting: it gives a time."""
    store, ledger = arrive([record("1", time="17:00"), record("2", time="19:00", date="2026-10-08")])
    store["2"]["date"] = DAY
    assert grouping(identity.assign(store, ledger)) == {"2026-10-06-planning-board": ["1"],
                                                        "2026-10-08-planning-board": ["2"]}


def test_a_meeting_moved_to_another_board_leaves_the_boards_it_was_also_kept_for():
    """A meeting kept for two names of a board (rule 5) whose listings all move to a third board is that board's
    only: it isn't joined with a meeting of either earlier name that day."""
    ledger = {"meetings": {"2026-10-06-planning-board": {
        "date": DAY, "board": "planning board", "also_boards": ["planning commission"], "listings": ["1"]}}}
    store = store_of(record("1", "Zoning Board", title="Zoning Board Meeting"),
                     record("2", "Planning Commission", source="agendacenter", title="Planning Commission Agenda"))
    after = identity.assign(store, ledger)
    assert grouping(after) == {"2026-10-06-planning-board": ["1"], "2026-10-06-planning-commission": ["2"]}
    assert after["meetings"]["2026-10-06-planning-board"]["board"] == "zoning board"
    assert "also_boards" not in after["meetings"]["2026-10-06-planning-board"]


# Beverly's school district, 2026-10-09: its Curriculum subcommittee's calendar event for 2026-12-02 was edited into
# the Finance and Facilities subcommittee's, and a new event posted for the Curriculum subcommittee.
SC_CURRICULUM = "School Committee Curriculum, Instruction and Student Life Subcommittee"
SC_FINANCE = "School Committee Finance and Facilities Subcommittee"
DEC_2 = "2026-12-02"
SC_CURRICULUM_ADDRESS = "2026-12-02-school-committee-curriculum-instruction-and-student-life-subcommittee"
SC_FINANCE_ADDRESS = "2026-12-02-school-committee-finance-and-facilities-subcommittee"


def school_event(id, body, seen, **fields):
    return record(id, body, date=DEC_2, time="18:00", source="ical", seen=seen, title=f"{body} Meeting", **fields)


def answers(ledger: dict) -> dict:
    """Each address the ledger gives, a page's or a moved page's, to the listings of the meeting it shows or leads to."""
    out = {}
    for mid, e in ledger["meetings"].items():
        for address in [mid, *e.get("addresses", [])]:
            out[address] = sorted(e["listings"])
    return out


def test_an_address_goes_back_to_the_board_it_names_when_its_listing_is_made_another_boards():
    edited = school_event("ical-54210361", SC_CURRICULUM, "2026-10-04T05:07:25")
    store, ledger = arrive([edited], town="Beverly")
    assert grouping(ledger) == {SC_CURRICULUM_ADDRESS: ["ical-54210361"]}
    # The district makes the event the Finance subcommittee's, and posts the Curriculum subcommittee's anew.
    store["ical-54210361"].update(body=SC_FINANCE, title=f"{SC_FINANCE} Meeting")
    store["ical-58741407"] = school_event("ical-58741407", SC_CURRICULUM, "2026-10-09T08:52:37")
    after = identity.assign(store, ledger, "Beverly")
    assert grouping(after) == {SC_CURRICULUM_ADDRESS: ["ical-58741407"], SC_FINANCE_ADDRESS: ["ical-54210361"]}
    # The address the Curriculum meeting was given first, this run, with its start time, leads to its page.
    assert after["meetings"][SC_CURRICULUM_ADDRESS]["addresses"] == [SC_CURRICULUM_ADDRESS + "-1800"]
    assert identity.assign(store, after, "Beverly") == after


def test_an_address_already_kept_for_another_board_goes_back_on_the_next_run():
    """Beverly's ledger as it is: the edited event's meeting kept at the Curriculum address, under the Finance board,
    and the Curriculum subcommittee's new event at -2. The listing's history says its title named the Curriculum
    subcommittee."""
    finance = school_event("ical-54210361", SC_FINANCE, "2026-10-04T05:07:25", history=[
        {"at": "2026-10-09T08:52:37", "field": "title", "old": f"{SC_CURRICULUM} Meeting", "new": f"{SC_FINANCE} Meeting"}])
    curriculum = school_event("ical-58741407", SC_CURRICULUM, "2026-10-09T08:52:37")
    ledger = {"meetings": {
        SC_CURRICULUM_ADDRESS: {"date": DEC_2, "board": identity.board_key(SC_FINANCE), "addresses": [], "listings": [finance["id"]]},
        SC_CURRICULUM_ADDRESS + "-2": {"date": DEC_2, "board": identity.board_key(SC_CURRICULUM), "addresses": [],
                                    "listings": [curriculum["id"]]}}}
    store = store_of(finance, curriculum)
    before = answers(ledger)
    after = identity.assign(store, ledger, "Beverly")
    assert grouping(after) == {SC_CURRICULUM_ADDRESS: [curriculum["id"]], SC_FINANCE_ADDRESS: [finance["id"]]}
    assert after["meetings"][SC_CURRICULUM_ADDRESS]["addresses"] == [SC_CURRICULUM_ADDRESS + "-2"]
    # Every old address still answers, now with the board it names.
    assert set(before) <= set(answers(after))
    assert answers(after)[SC_CURRICULUM_ADDRESS + "-2"] == [curriculum["id"]]
    assert identity.assign(store, after, "Beverly") == after


@pytest.mark.parametrize("curriculum_days", [0, 2])
def test_where_the_board_it_names_has_no_meeting_that_day_or_several_the_old_address_leads_to_the_moved_meeting(
        curriculum_days):
    finance = school_event("ical-54210361", SC_FINANCE, "2026-10-04T05:07:25", history=[
        {"at": "2026-10-09T08:52:37", "field": "title", "old": f"{SC_CURRICULUM} Meeting", "new": f"{SC_FINANCE} Meeting"}])
    # The Curriculum subcommittee still has listings (another day's), so it's another board, not one renamed.
    others = [record("ical-1", SC_CURRICULUM, date="2026-12-09", time="18:00", source="ical")]
    others += [school_event(f"ical-{n}", SC_CURRICULUM, "2026-10-09T08:52:37", start_time=t)
               for n, t in zip(range(2, 2 + curriculum_days), ("17:00", "19:00"), strict=False)]
    ledger = {"meetings": {SC_CURRICULUM_ADDRESS: {"date": DEC_2, "board": identity.board_key(SC_FINANCE),
                                                "listings": [finance["id"]]}}}
    store = store_of(finance, *others)
    after = identity.assign(store, ledger, "Beverly")
    assert after["meetings"][SC_FINANCE_ADDRESS]["listings"] == [finance["id"]]
    assert after["meetings"][SC_FINANCE_ADDRESS]["addresses"] == [SC_CURRICULUM_ADDRESS]
    assert answers(after)[SC_CURRICULUM_ADDRESS] == [finance["id"]]
    assert identity.assign(store, after, "Beverly") == after


@pytest.mark.parametrize("board, old, new, body", [
    ("School Committee", "School Committee-Reorganizational Meeting", "School Committee-Organizational Meeting",
     "School Committee-Organizational"),
    ("Economic Development Committee", "Economic Development Committee Meeting",
     "DECEMBER Economic Development Committee Meeting", "DECEMBER Economic Development Committee"),
    ("Rules & Ordinance Committee", "Rules & Ordinance Committee Meeting", "Rules & Ordinance Committee Meeting (Revised)",
     "Rules & Ordinance Committee"),
])
def test_a_board_retitled_keeps_its_address(board, old, new, body):
    """A listing retitled with words beyond its board's name (Bangor's, South Burlington's, Malden's) is the same
    board's: its meeting keeps its address, even where its source's board name took the new words, and the board has
    other meetings under its plain name."""
    retitled = record("1", body, title=new, history=[{"at": "2026-10-02T07:00", "field": "title", "old": old, "new": new}])
    plain = record("2", board, date="2026-10-20")
    address = f"{DAY}-{identity.slugify(board)}"
    ledger = {"meetings": {address: {"date": DAY, "board": identity.board_key(body), "listings": ["1"]}}}
    after = identity.assign(store_of(retitled, plain), ledger)
    assert after["meetings"][address]["listings"] == ["1"]


def test_a_board_renamed_from_a_day_on_keeps_its_addresses():
    """A board whose source names it anew from a day on has listings under its old name only before: its meetings from
    that day keep their addresses."""
    past = record("p", "Finance Committee", date="2026-09-01")
    renamed = record("f", "Budget Committee", title="Budget Committee Meeting", history=[
        {"at": "2026-10-02T07:00", "field": "title", "old": "Finance Committee Meeting", "new": "Budget Committee Meeting"}])
    ledger = {"meetings": {f"{DAY}-finance-committee": {"date": DAY, "board": "budget committee", "listings": ["f"]},
                           "2026-09-01-finance-committee": {"date": "2026-09-01", "board": "finance committee",
                                                            "listings": ["p"]}}}
    store = store_of(past, renamed)
    assert grouping(identity.assign(store, ledger)) == {f"{DAY}-finance-committee": ["f"],
                                                         "2026-09-01-finance-committee": ["p"]}


def test_a_meeting_joined_to_by_a_moved_listing_keeps_its_own_address():
    """A listing made another board's that joins that board's meeting (join_moved) leaves that meeting at its own
    address; the address the listing had leads there."""
    selectmen = record("s", "Board of Selectmen", source="agendacenter", seen="2026-10-01T07:00:00")
    store, ledger = arrive([selectmen])
    store["c"] = record("c", "Finance Committee", time="19:00", seen="2026-10-02T07:00:00")
    store["s2"] = record("s2", "Board of Selectmen", date="2026-10-20", seen="2026-10-02T07:00:00")
    ledger = identity.assign(store, ledger)
    store["s"].update(body="Finance Committee", title="Finance Committee Agenda")
    after = identity.assign(store, ledger)
    page = next(k for k, e in after["meetings"].items() if "c" in e["listings"])
    assert page == f"{DAY}-finance-committee" and sorted(after["meetings"][page]["listings"]) == ["c", "s"]
    assert f"{DAY}-board-of-selectmen" in after["meetings"][page]["addresses"]
    assert identity.assign(store, after) == after


def test_two_meetings_whose_listings_swap_boards_swap_addresses():
    a = record("a", "Planning Board", time="18:00", seen="2026-10-01T07:00:00")
    b = record("b", "Zoning Board", time="19:00", seen="2026-10-01T07:00:00")
    store, ledger = arrive([a, b])
    for i, board in (("a", "Zoning Board"), ("b", "Planning Board")):
        old = store[i]["title"]
        store[i].update(body=board, title=f"{board} Meeting",
                        history=[{"at": "2026-10-02T07:00", "field": "title", "old": old, "new": f"{board} Meeting"}])
    store["a2"] = record("a2", "Planning Board", date="2026-11-03")
    store["b2"] = record("b2", "Zoning Board", date="2026-11-03")
    after = identity.assign(store, ledger)
    assert after["meetings"][f"{DAY}-planning-board"]["listings"] == ["b"]
    assert after["meetings"][f"{DAY}-zoning-board"]["listings"] == ["a"]
    assert identity.assign(store, after) == after


def test_a_board_renamed_everywhere_keeps_its_addresses():
    """A board whose listings all take a new name (the town's board mapping changed) has no listings under its old
    name: its meetings keep their addresses."""
    ledger = {"meetings": {f"{DAY}-finance-committee": {"date": DAY, "board": "city council finance committee",
                                                         "listings": ["1"]}}}
    store = store_of(record("1", "City Council Finance Committee", history=[
        {"at": "2026-10-02T07:00", "field": "title", "old": "Finance Committee Meeting",
         "new": "City Council Finance Committee Meeting"}]))
    assert grouping(identity.assign(store, ledger)) == {f"{DAY}-finance-committee": ["1"]}


def test_a_moved_meeting_stays_apart_from_another_meeting_of_the_board():
    """A meeting that moves keeps its address where the board's meeting there is another: another time."""
    store, ledger = arrive([record("1", time="17:00"), record("2", "Conservation Commission", time="19:00")])
    store["2"]["body"] = "Planning Board"
    assert grouping(identity.assign(store, ledger)) == {"2026-10-06-planning-board": ["1"],
                                                        "2026-10-06-conservation-commission": ["2"]}


def test_a_listing_given_a_new_id_goes_back_to_its_meeting():
    """A district's Drive meeting taken over by the city calendar (fetch_meetings.adopt_drive_meeting)
    keeps its record and own address under the calendar's id, and so its meeting."""
    drive = record("drive-sc-1", "School Committee", source="drive", title="School Committee")
    store = store_of(drive)
    ledger = identity.assign(store, None)
    taken_over = store.pop("drive-sc-1")
    store["205"] = {**taken_over, "id": "205", "source": "calendar", "start_time": "18:00"}
    assert grouping(identity.assign(store, ledger)) == {drive["slug"]: ["205"]}


def test_published_meetings_keep_their_addresses():
    """Without kept identities, as when a town's meetings were published before they were kept, each meeting
    keeps the address of its first recorded listing, and its other listings' addresses send readers to it."""
    store = store_of(CALENDAR, AGENDA)
    ledger = identity.assign(store, None)
    assert ledger["meetings"] == {CALENDAR["slug"]: {"date": DAY, "board": "planning board", "listings": ["101", "agendacenter-5"],
                                                     "addresses": [AGENDA["slug"]]}}
    combined, _ = listings.combined(store)
    assert combined["101"]["slug"] == CALENDAR["slug"] and combined["101"]["addresses"] == [AGENDA["slug"]]


def test_a_first_run_identifies_the_published_meetings_before_its_new_listings(tmp_path):
    (tmp_path / "meetings").mkdir()
    published = store_of(AGENDA)
    store = {**published, **store_of(CALENDAR)}
    identity.update(tmp_path, store, "", previous=published)
    assert grouping(identity.load(tmp_path)) == {AGENDA["slug"]: ["101", "agendacenter-5"]}


def test_a_new_towns_meetings_have_their_own_addresses_from_the_start(tmp_path):
    """With no meetings published before its first run, a town's meetings are at their board-and-day
    addresses, not their first listings' own (which no page ever had), and none says it moved."""
    (tmp_path / "meetings").mkdir()
    store = store_of(AGENDA, CALENDAR)
    identity.update(tmp_path, store, "", previous={})
    assert identity.load(tmp_path)["meetings"] == {
        "2026-10-06-planning-board": {"date": DAY, "board": "planning board", "listings": ["101", "agendacenter-5"]}}


def test_a_board_is_shown_under_its_name_as_first_recorded():
    """The calendar's 'Waltham Historical Commission' is the Agenda Center's 'Historical Commission', recorded
    first: one board, with one name, whichever listing a meeting has; every name the board's listings have
    given is kept, for each of its meetings (a board page published under any of them stays reachable)."""
    first = record("agendacenter-1", "Historical Commission", date="2026-09-01", source="agendacenter", seen="2026-09-01T07:00:00")
    later = record("2", "Waltham Historical Commission", time="19:00")
    found = identity.meetings(store_of(first, later), {}, "Waltham")
    assert [(m["id"], m["body"], m["body_names"]) for m in found] == [
        ("2026-09-01-historical-commission", "Historical Commission", ["Historical Commission", "Waltham Historical Commission"]),
        ("2026-10-06-historical-commission", "Historical Commission", ["Historical Commission", "Waltham Historical Commission"])]


def test_a_board_name_no_listing_has_any_more_is_kept():
    """A name the ledger has for a board stays in its meetings' names after the listings are renamed, and a
    new name is added; none is dropped."""
    ledger = identity.assign(store_of(record("1", "Waltham Historical Commission")), None, "Waltham")
    assert ledger["boards"] == {"historical commission": ["Waltham Historical Commission"]}
    store = store_of(record("1", "Historical Commission"))
    assert identity.assign(store, ledger, "Waltham")["boards"] == {
        "historical commission": ["Historical Commission", "Waltham Historical Commission"]}
    assert [m["body_names"] for m in identity.meetings(store, ledger, "Waltham")] == [
        ["Historical Commission", "Waltham Historical Commission"]]


def test_an_address_is_never_given_to_another_meeting():
    """A meeting already published at 2026-10-06-planning-board-2 (a listing's own address) keeps it; a
    new meeting of the board that day takes the next free number."""
    store = store_of(record("1", time="17:00"))
    store["1"]["slug"] = "2026-10-06-planning-board-2"
    ledger = identity.assign(store, None)
    store.update(store_of(record("2", time="19:00", seen="2026-10-02T07:00:00"),
                          record("agendacenter-3", source="agendacenter", title="Planning Board Workshop", seen="2026-10-02T07:00:00")))
    assert grouping(identity.assign(store, ledger)) == {
        "2026-10-06-planning-board-2": ["1"], "2026-10-06-planning-board": ["2"], "2026-10-06-planning-board-3": ["agendacenter-3"]}


# ---- The rules -----------------------------------------------------------------

def meetings_of(*records, town=""):
    return sorted((sorted(r["id"] for r in m["records"]), m["unplaced"]) for m in identity.meetings(store_of(*records), {}, town))


def test_an_untimed_listing_joins_the_meeting_with_a_listing_of_its_kind():
    """Two meetings at different times, one a hearing: the Agenda Center's hearing agenda is the hearing's."""
    assert meetings_of(record("1", time="18:00", title="Planning Board Public Hearing"), record("2", time="19:00"),
                       record("agendacenter-5", source="agendacenter", title="Planning Board Public Hearing Agenda")) == [
        (["1", "agendacenter-5"], False), (["2"], False)]


def test_an_untimed_listing_joins_the_only_meeting_listed_elsewhere():
    """Waltham's calendar lists "Waltham School Committee Special Meeting", the district's page the
    meeting of that day by its date alone: one meeting, without an exclude_pattern or an alias."""
    calendar = record("1", "School Committee", time="18:00", title="Waltham School Committee Special Meeting", special=True)
    page = record("page-1", "School Committee", source="page", title="School Committee Meeting")
    assert meetings_of(calendar, page, town="Waltham") == [(["1", "page-1"], False)]
    m = next(iter(listings.combined(store_of(calendar, page), ledger={}, town="Waltham")[0].values()))
    assert m["same_as"] == "only_meeting"


@pytest.mark.parametrize("title", ["Council on Aging Grant Committee Meeting Agenda", "Council on Aging Site Walk",
                                   "Council on Aging Workshop Agenda", "Council on Aging Executive Session"])
def test_a_listing_of_another_kind_isnt_the_only_meeting_listed_elsewhere(title):
    """Rule 3 joins a listing to the board's only meeting when they differ only in saying it's special or a
    hearing: a committee's meeting, a site walk, a workshop or an executive session is a meeting of its own."""
    calendar = record("1", "Council on Aging", time="10:00")
    agenda = record("agendacenter-2", "Council on Aging", source="agendacenter", title=title)
    assert meetings_of(calendar, agenda) == [(["1"], False), (["agendacenter-2"], False)]


def test_a_meeting_that_could_now_be_either_of_two_says_so_whatever_the_order():
    """An untimed listing identified on its own becomes unplaced when two meetings it could be are found,
    as it is when all three are recorded at once."""
    untimed = record("agendacenter-5", source="agendacenter", title="Planning Board Agenda")
    timed = [record("1", time="17:00", seen="2026-10-02T07:00:00"), record("2", time="19:00", seen="2026-10-02T07:00:00")]
    for batches in ([[untimed], timed], [[untimed, *timed]], [timed, [untimed]]):
        _, ledger = arrive(*batches)
        unplaced = {mid: e.get("unplaced", False) for mid, e in ledger["meetings"].items()}
        assert [unplaced[mid] for mid, e in ledger["meetings"].items() if e["listings"] == ["agendacenter-5"]] == [True]
        assert sum(unplaced.values()) == 1


def test_one_sources_listings_of_different_kinds_are_different_meetings():
    """Lowell's Agenda Center posts the School Committee's meeting and a special meeting for one day."""
    assert meetings_of(record("agendacenter-1", "School Committee", source="agendacenter", title="School Committee Meeting"),
                       record("agendacenter-2", "School Committee", source="agendacenter", special=True,
                              title="Special Meeting/Executive Session Meeting Agenda")) == [
        (["agendacenter-1"], False), (["agendacenter-2"], False)]


def test_an_untimed_listing_that_could_be_either_of_two_meetings_is_shown_on_its_own():
    reposted = [record(f"agendacenter-{n}", source="agendacenter", title="Planning Board Agenda") for n in (5, 6)]
    assert meetings_of(record("1", time="17:00"), record("2", time="19:00"), *reposted) == [
        (["1"], False), (["2"], False), (["agendacenter-5", "agendacenter-6"], True)]
    # A third timed meeting found later doesn't place it.
    store, ledger = arrive([record("1", time="17:00"), record("2", time="19:00"), *reposted])
    store.update(store_of(record("3", time="20:00", seen="2026-10-05T07:00:00")))
    after = identity.assign(store, ledger)
    assert after["meetings"]["2026-10-06-planning-board-2"] == {
        "date": DAY, "board": "planning board", "listings": ["agendacenter-5", "agendacenter-6"], "unplaced": True}


def test_an_unplaced_listing_says_so():
    m = next(m for m in listings.combined(store_of(record("1", time="17:00"), record("2", time="19:00"), AGENDA), ledger={})[0].values()
             if m["id"] == "agendacenter-5")
    assert m["unplaced"] is True


def test_a_joint_meeting_posted_under_each_board_is_one_meeting():
    """Methuen's joint meeting of the City Council and the School Committee, posted in both boards' Agenda
    Center categories and on the district's page, without the town's aliases for it."""
    council = record("agendacenter-1007", "City Council", source="agendacenter", title="School Committee and City Council Joint Meeting (PDF)")
    school = record("agendacenter-1008", "School Committee", source="agendacenter", title="City Council and School Committee Joint Meeting (PDF)")
    page = record("page-joint", "School Committee", source="page", title="Joint Meeting - City Council")
    others = [record("2", "City Council", date="2026-10-01", time="19:00"), record("3", "School Committee", date="2026-10-02", time="19:00")]
    found = identity.meetings(store_of(council, school, page, *others), {})
    joint = next(m for m in found if m["records"][0]["date"] == DAY)
    assert sorted(r["id"] for r in joint["records"]) == ["agendacenter-1007", "agendacenter-1008", "page-joint"]
    assert joint["body"] == "Joint City Council and School Committee"
    assert joint["id"] == "2026-10-06-joint-city-council-and-school-committee"


def test_a_joint_meeting_naming_boards_by_their_letters():
    """Manchester's joint budget meeting: CivicClerk names both boards in full, the school district's
    calendar by their letters."""
    city = record("civicclerk-1999", "Board of Mayor and Aldermen", source="civicclerk", time="18:00",
                  title="Joint Meeting of the Board of Mayor and Aldermen & Board of School Committee")
    school = record("ical-1", "Board of School Committee", source="ical", time="18:00",
                    posted_title="Joint BMA and BOSC Meeting - Budget Discussion")
    others = [record("2", "Board of Mayor and Aldermen", date="2026-10-01", time="18:00"),
              record("3", "Board of School Committee", date="2026-10-02", time="18:00")]
    found = identity.meetings(store_of(city, school, *others), {})
    joint = next(m for m in found if m["records"][0]["date"] == DAY)
    assert sorted(r["id"] for r in joint["records"]) == ["civicclerk-1999", "ical-1"]


def test_a_board_the_town_names_as_joint_is_that_board():
    """Beverly's alias names the council's joint committee meeting; its title's other names aren't boards to add."""
    found = identity.meetings(store_of(
        record("1", "City Council Joint Committee", time="18:00", title="Joint Meeting Legal Affairs/Public Services/Committee of the Whole Meeting"),
        record("agendacenter-2", "City Council Joint Committee", source="agendacenter",
               title="Joint Meeting Legal Affairs/Public Services/Committee of the Whole Meeting Agenda (PDF)"),
        record("3", "City Council", date="2026-10-01", time="19:00")), {})
    assert sorted(len(m["records"]) for m in found) == [1, 2]


@pytest.mark.parametrize("name, same", [
    ("Waltham Historical Commission", "Historical Commission"),
    ("Board of Survey & Planning", "Board of Survey and Planning"),
    ("City Council Finance Sub Committee", "City Council Finance Subcommittee"),
    ("City Council Finance Sub-Committee", "City Council Finance Subcommittee"),
    ("Board of Assessor", "Board of Assessors"),
    ("Trustees of the Trust Funds", "Trustees of Trust Funds"),
])
def test_board_names_compared_in_one_form(name, same):
    assert identity.board_key(name, "Waltham") == identity.board_key(same, "Waltham")


@pytest.mark.parametrize("name, other", [
    ("City Council", "City Council Finance Committee"),
    ("Licensing Commission", "License Commission"),     # a town's alias says these are one
])
def test_different_boards_stay_apart(name, other):
    assert identity.board_key(name, "Waltham") != identity.board_key(other, "Waltham")


def test_a_drive_files_variant_beyond_the_boards_name_is_a_kind():
    """Gloucester's Drive file 'School Committee Agenda' gave the variant 'School Committee': the
    board's own name, so the district's schedule and the calendar list the same meeting."""
    drive = record("drive-1", "School Committee", source="drive", title="School Committee: School Committee", variant="School Committee")
    schedule = record("schedule-1", "School Committee", source="drive", title="School Committee", variant="")
    workshop = record("drive-2", "School Committee", source="drive", title="School Committee: Governance Workshop", variant="Governance Workshop")
    assert meetings_of(drive, schedule, workshop) == [(["drive-1", "schedule-1"], False), (["drive-2"], False)]


# ---- An agenda's time ----------------------------------------------------------

NOV_2 = "2026-11-02"
# Derry's Conservation Commission on November 2: the calendar's 7 PM meeting, and the Agenda Center's
# notice of a site walk and agenda for the meeting, neither giving a time; their agendas say 3 PM and 7 PM.
DERRY_CALENDAR = record("659", "Conservation Commission", date=NOV_2, time="19:00", title="Conservation Commission")
SITE_WALK = record("agendacenter-376", "Conservation Commission", date=NOV_2, source="agendacenter",
                   title="Conservation Commission Meeting", posted_title="Conservation Commission Site Walk")
DERRY_AGENDA = record("agendacenter-383", "Conservation Commission", date=NOV_2, source="agendacenter",
                      title="Conservation Commission Meeting", posted_title="Conservation Committee Meeting")
DERRY_TIMES = {"agendacenter-376": "15:00", "agendacenter-383": "19:00"}


def test_an_untimed_listing_joins_the_meeting_at_its_agendas_time():
    store = store_of(DERRY_CALENDAR, SITE_WALK, DERRY_AGENDA)
    found = identity.meetings(store, {}, times=DERRY_TIMES)
    assert sorted(sorted(r["id"] for r in m["records"]) for m in found) == [["659", "agendacenter-383"], ["agendacenter-376"]]
    # Without the agendas' times, the agenda's "Committee" makes it a meeting of its own, as before.
    assert len(identity.meetings(store, {})) == 3
    # The same meetings whatever order the listings arrive in.
    for order in itertools.permutations([DERRY_CALENDAR, SITE_WALK, DERRY_AGENDA]):
        store, ledger = {}, {"meetings": {}}
        for batch in ([order[0]], order[1:]):
            store.update(store_of(*batch))
            ledger = identity.assign(store, ledger, times=DERRY_TIMES)
        assert sorted(grouping(ledger).values()) == [["659", "agendacenter-383"], ["agendacenter-376"]]


def test_a_meeting_already_recorded_joins_the_meeting_at_its_agendas_time_and_its_address_leads_there():
    """The agendas' summaries are made after their listings are placed: the meeting recorded apart becomes
    one with the calendar's, at the address recorded first, and its own address leads to it."""
    store = store_of(DERRY_CALENDAR, SITE_WALK, DERRY_AGENDA)
    ledger = identity.assign(store, {"meetings": {}})
    assert grouping(ledger) == {"2026-11-02-conservation-commission": ["659"], "2026-11-02-conservation-commission-2": ["agendacenter-376"],
                                "2026-11-02-conservation-commission-3": ["agendacenter-383"]}
    after = identity.assign(store, ledger, times=DERRY_TIMES)
    assert grouping(after) == {"2026-11-02-conservation-commission": ["659", "agendacenter-383"],
                               "2026-11-02-conservation-commission-2": ["agendacenter-376"]}
    assert after["meetings"]["2026-11-02-conservation-commission"]["addresses"] == ["2026-11-02-conservation-commission-3"]
    # Kept from run to run, and never given to another meeting.
    assert identity.assign(store, json.loads(json.dumps(after)), times=DERRY_TIMES) == after
    assert identity.assign(store, after) == after
    combined, _ = listings.combined(store, ledger=after, times=DERRY_TIMES)
    m = combined["659"]
    assert (m["slug"], m["addresses"], m["same_as"]) == ("2026-11-02-conservation-commission", ["2026-11-02-conservation-commission-3"], "agenda_time")
    assert combined["agendacenter-376"]["slug"] == "2026-11-02-conservation-commission-2"


def test_a_meeting_unplaced_is_placed_by_its_agendas_time():
    untimed = record("agendacenter-5", source="agendacenter", title="Planning Board Agenda")
    store = store_of(record("1", time="17:00"), record("2", time="19:00"), untimed)
    ledger = identity.assign(store, {"meetings": {}})
    assert ledger["meetings"]["2026-10-06-planning-board-2"]["unplaced"] is True
    after = identity.assign(store, ledger, times={"agendacenter-5": "19:00"})
    assert after["meetings"]["2026-10-06-planning-board-1900"] == {
        "date": DAY, "board": "planning board", "listings": ["2", "agendacenter-5"], "addresses": ["2026-10-06-planning-board-2"]}
    assert "2026-10-06-planning-board-2" not in after["meetings"]


def test_a_site_walk_and_a_meeting_at_their_agendas_times_stay_two_meetings():
    """Two untimed listings that are two meetings, their agendas at 3 PM and 7 PM, with or without the
    calendar's: Derry's October 19 site walk and the meeting the calendar lists."""
    walk = record("agendacenter-378", "Conservation Commission", source="agendacenter", posted_title="Conservation Commission Site Walk")
    regular = record("agendacenter-375", "Conservation Commission", source="agendacenter", posted_title="Conservation Commission Regular Meeting")
    calendar = record("661", "Conservation Commission", time="19:00", title="Conservation Commission")
    times = {"agendacenter-378": "15:00", "agendacenter-375": "19:00"}
    for records, expected in (([walk, regular], [["agendacenter-375"], ["agendacenter-378"]]),
                              ([calendar, walk, regular], [["661", "agendacenter-375"], ["agendacenter-378"]])):
        for given in ({}, times):
            found = identity.meetings(store_of(*records), {}, times=given)
            assert sorted(sorted(r["id"] for r in m["records"]) for m in found) == expected


def test_an_agendas_time_no_meeting_has_places_the_listing_as_one_without_a_time():
    """A calendar and an agenda can give one meeting's time half an hour apart: the agenda's 6 PM doesn't
    make the calendar's 6:30 meeting two."""
    calendar = record("1", time="18:30")
    store = store_of(calendar, AGENDA)
    assert meetings_of(calendar, AGENDA) == [(["1", "agendacenter-5"], False)]
    found = identity.meetings(store, {}, times={"agendacenter-5": "18:00"})
    assert [sorted(r["id"] for r in m["records"]) for m in found] == [["1", "agendacenter-5"]]
    ledger = identity.assign(store, {"meetings": {}})
    assert identity.assign(store, ledger, times={"agendacenter-5": "18:00"}) == ledger


def test_agenda_times_are_read_from_the_agendas_summaries(tmp_path):
    (tmp_path / "summaries").mkdir()
    for sha, summary in (("a" * 64, {"kind": "agenda", "start_time": "19:00"}), ("b" * 64, {"kind": "agenda", "start_time": ""}),
                         ("c" * 64, {"kind": "agenda", "start_time": "7 PM"}), ("d" * 64, {"kind": "minutes"})):
        (tmp_path / "summaries" / f"{sha}.json").write_text(json.dumps(summary))
    store = store_of(record("agendacenter-1", source="agendacenter", agendas=[{"sha256": "d" * 64}, {"sha256": "a" * 64}]),
                     record("agendacenter-2", source="agendacenter", agendas=[{"sha256": "b" * 64}]),
                     record("agendacenter-3", source="agendacenter", agendas=[{"sha256": "c" * 64}]),
                     record("agendacenter-4", source="agendacenter", agendas=[{"sha256": "e" * 64}]),
                     record("agendacenter-5", source="agendacenter"),
                     record("6", time="18:00", agendas=[{"sha256": "a" * 64}]))
    assert identity.agenda_times(store, tmp_path) == {"agendacenter-1": "19:00"}


def test_a_run_places_listings_by_their_agendas_times(tmp_path):
    """identity.update reads the agendas' times from the town's summaries."""
    (tmp_path / "meetings").mkdir()
    (tmp_path / "summaries").mkdir()
    store = store_of(DERRY_CALENDAR, SITE_WALK, DERRY_AGENDA)
    identity.update(tmp_path, store, "", previous={})
    assert len(identity.load(tmp_path)["meetings"]) == 3
    for m, sha in ((SITE_WALK, "5" * 64), (DERRY_AGENDA, "7" * 64)):
        (tmp_path / "summaries" / f"{sha}.json").write_text(json.dumps({"kind": "agenda", "start_time": DERRY_TIMES[m["id"]]}))
        store[m["id"]]["agendas"] = [{"sha256": sha}]
    identity.update(tmp_path, store, "")
    assert grouping(identity.load(tmp_path)) == {"2026-11-02-conservation-commission": ["659", "agendacenter-383"],
                                                 "2026-11-02-conservation-commission-2": ["agendacenter-376"]}


# ---- Rule 5: a board named two ways ----------------------------------------------

AGENDA_DOC = [{"id": "a1", "sha256": "0" * 64}]
# Gloucester, 2026-11-09: the district's schedule kept the subcommittee's name, and the city calendar
# renamed it, posting its agenda.
SCHEDULED = record("schedule-school-committee-building-and-finance-subcommittee-2026-11-09",
                   body="School Committee Building & Finance Subcommittee", date="2026-11-09", source="drive",
                   from_schedule=True, seen="2026-09-27T16:52:30")
RENAMED = record("13023", body="Gloucester Schools Building & Finance Subcommittee", date="2026-11-09", time="17:00",
                 agendas=AGENDA_DOC, seen="2026-11-05T04:39:38")


def test_a_meeting_only_a_schedule_lists_joins_its_board_named_another_way():
    _, ledger = arrive([SCHEDULED], [RENAMED], town="Gloucester")
    assert grouping(ledger) == {"2026-11-09-school-committee-building-and-finance-subcommittee": [RENAMED["id"], SCHEDULED["id"]]}
    entry = ledger["meetings"]["2026-11-09-school-committee-building-and-finance-subcommittee"]
    assert entry["board"] == "school committee building and finance subcommittee"
    assert entry["also_boards"] == ["school building and finance subcommittee"]
    # Kept so from run to run, and a later listing of either name is placed with it.
    store = store_of(SCHEDULED, RENAMED)
    assert identity.assign(store, ledger, "Gloucester") == ledger
    # Shown under the board it's kept under, not as a joint meeting of its two names.
    shown = identity.meetings(store, ledger, "Gloucester")
    assert [(m["body"], m["body_names"]) for m in shown] == [("School Committee Building & Finance Subcommittee", [
        "Gloucester Schools Building & Finance Subcommittee", "School Committee Building & Finance Subcommittee"])]
    repost = record("13030", body="Gloucester Schools Building & Finance Subcommittee", date="2026-11-09", time="17:00",
                    seen="2026-11-06T04:00:00")
    store["13030"] = repost
    after = identity.assign(store, ledger, "Gloucester")
    assert grouping(after) == {"2026-11-09-school-committee-building-and-finance-subcommittee": sorted([RENAMED["id"], "13030", SCHEDULED["id"]])}


def test_a_meeting_kept_for_a_name_its_listings_no_longer_give_is_shown_under_their_name():
    """Beverly, 2026-11-19: a meeting kept under the calendar's name for its board (rule 5), whose calendar listing
    took the Agenda Center's name, is shown under that name, at the address it was kept at."""
    ledger = {"meetings": {"2026-11-30-financial-forecast-committee": {
        "date": "2026-11-30", "board": "financial forecast committee", "also_boards": ["financial forecasting committee"],
        "addresses": ["2026-11-30-financial-forecasting-committee"], "listings": ["3972", "agendacenter-2996"]}}}
    store = store_of(
        record("3972", "Financial Forecasting Committee", date="2026-11-30", time="18:30", title="Financial Forecast Committee Meeting"),
        record("agendacenter-2996", "Financial Forecasting Committee", date="2026-11-30", source="agendacenter",
               title="Financial Forecasting Committee Meeting", seen="2026-10-02T07:00:00"))
    shown = identity.meetings(store, ledger, "Beverly")
    assert [(m["id"], m["body"], m["body_names"]) for m in shown] == [
        ("2026-11-30-financial-forecast-committee", "Financial Forecasting Committee", ["Financial Forecasting Committee"])]


def test_a_meeting_kept_for_three_names_of_a_board_and_renamed_is_still_one_boards():
    """A meeting kept for three names of a board (rule 5), whose listing of the name it's kept for takes another of
    them: shown under its first listing's name, not as a joint meeting of the two names left."""
    calendar = record("3972", "Financial Forecast Committee", time="18:30")
    agenda = record("agendacenter-2996", "Financial Forecasting Committee", source="agendacenter", seen="2026-10-02T07:00:00",
                    agendas=AGENDA_DOC)
    ical = record("ical-1", "Finance Forecasting Committee", source="ical", time="18:30", seen="2026-10-03T07:00:00")
    store, ledger = arrive([calendar], [agenda], [ical], town="Beverly")
    entry = ledger["meetings"]["2026-10-06-financial-forecast-committee"]
    assert entry["board"] == "financial forecast committee" and len(entry["also_boards"]) == 2
    store["3972"]["body"] = "Financial Forecasting Committee"
    shown = identity.meetings(store, ledger, "Beverly")
    assert [(m["id"], m["body"]) for m in shown] == [("2026-10-06-financial-forecast-committee", "Financial Forecasting Committee")]


def test_two_meetings_already_identified_apart_become_one_and_the_seconds_address_leads_there():
    # Identified apart before rule 5: the meeting identified first keeps its address.
    before = {"meetings": {
        "2026-11-09-school-committee-building-and-finance-subcommittee": {
            "date": "2026-11-09", "board": "school committee building and finance subcommittee", "listings": [SCHEDULED["id"]]},
        "2026-11-09-gloucester-schools-building-and-finance-subcommittee": {
            "date": "2026-11-09", "board": "school building and finance subcommittee", "listings": [RENAMED["id"]]}}}
    ledger = identity.assign(store_of(SCHEDULED, RENAMED), before, "Gloucester")
    assert list(ledger["meetings"]) == ["2026-11-09-school-committee-building-and-finance-subcommittee"]
    assert ledger["meetings"]["2026-11-09-school-committee-building-and-finance-subcommittee"]["addresses"] == [
        "2026-11-09-gloucester-schools-building-and-finance-subcommittee"]


def test_a_calendar_listing_joins_the_agenda_of_its_board_named_another_way():
    """Beverly, 2026-11-30: the calendar's "Financial Forecast Committee" at 6:30 PM, the Agenda Center's
    "Financial Forecasting Committee" with the agenda."""
    calendar = record("3972", body="Financial Forecast Committee", date="2026-11-30", time="18:30")
    agenda = record("agendacenter-2996", body="Financial Forecasting Committee", date="2026-11-30", source="agendacenter",
                    agendas=AGENDA_DOC, seen="2026-10-02T07:00:00")
    _, ledger = arrive([calendar], [agenda], town="Beverly")
    assert grouping(ledger) == {"2026-11-30-financial-forecast-committee": ["3972", "agendacenter-2996"]}


@pytest.mark.parametrize("why, scheduled, other", [
    # A board's subcommittee isn't the board.
    ("another kind of body", record("s", body="Planning Board", source="drive", from_schedule=True),
     record("c", body="Planning Board Subcommittee", source="calendar", agendas=AGENDA_DOC)),
    # Words that tell the boards apart.
    ("other words", record("s", body="School Committee Building & Finance Subcommittee", source="drive", from_schedule=True),
     record("c", body="School Committee Policy Subcommittee", agendas=AGENDA_DOC)),
    # The same source's two listings are two meetings.
    ("the same source", record("s", body="Financial Forecast Committee"),
     record("c", body="Financial Forecasting Committee", agendas=AGENDA_DOC)),
    # Times that disagree.
    ("another time", record("s", body="Financial Forecast Committee", time="18:30"),
     record("c", body="Financial Forecasting Committee", source="agendacenter", time="10:00", agendas=AGENDA_DOC)),
    # Neither has documents: nothing says which board's meeting it is.
    ("no documents", record("s", body="Financial Forecast Committee"),
     record("c", body="Financial Forecasting Committee", source="ical")),
    # The listing has documents of its own: it's a meeting with its own record of what was posted.
    ("documents of its own", record("s", body="Financial Forecast Committee", agendas=AGENDA_DOC),
     record("c", body="Financial Forecasting Committee", source="agendacenter", agendas=AGENDA_DOC)),
])
def test_a_board_named_another_way_isnt_joined_when(why, scheduled, other):
    assert len(meetings_of(scheduled, other)) == 2, why


def test_a_board_named_another_way_that_could_be_either_of_two_meetings_is_left_apart():
    scheduled = record("s", body="Financial Forecast Committee", source="drive", from_schedule=True)
    morning = record("c1", body="Financial Forecasting Committee", source="agendacenter", time="09:00", agendas=AGENDA_DOC)
    evening = record("c2", body="Financial Forecasting Committee", source="agendacenter", time="18:30", agendas=AGENDA_DOC,
                     seen="2026-10-02T07:00:00")
    assert len(meetings_of(scheduled, morning, evening)) == 3


# ---- Rule 6: two boards' meetings with one agenda --------------------------------

# Gloucester, 2026-12-09: the district posted the subcommittee's agenda to its Drive, under its schedule's name, and
# the city calendar the same meeting's agenda (another file) as the "Gloucester Public Schools B&F Subcommittee".
# Both agendas' summaries list the same items, and both say 5 PM.
BF_ITEMS = ["Chief Financial Officer's report", "Substitute rates, follow-up", "Bus patrol, follow-up",
            "FY27 budget update", "FY28 budget calendar, follow-up", "Budget transfers"]
DRIVE_AGENDA = [{"id": "d1", "sha256": "4" * 64}]
CITY_AGENDA = [{"id": "20344", "sha256": "5" * 64}]
DISTRICT_BF = record("schedule-school-committee-building-and-finance-subcommittee-2026-12-09",
                     body="School Committee Building & Finance Subcommittee", date="2026-12-09", source="drive",
                     from_schedule=True, agendas=DRIVE_AGENDA, seen="2026-10-03T05:08:06")
CITY_BF = record("13098", body="Gloucester Public Schools B&F Subcommittee", date="2026-12-09", time="17:00",
                 agendas=CITY_AGENDA, seen="2026-12-05T04:15:35")
BF_TIMES = {DISTRICT_BF["id"]: "17:00"}


def items_of(by_id: dict):
    """A listing's agenda items, as identity.AgendaItems gives them, from lists of items by listing id."""
    return lambda i: identity.agenda_items(by_id.get(i))


def test_two_boards_meetings_with_one_agenda_are_one_meeting():
    store = store_of(DISTRICT_BF, CITY_BF)
    items = items_of({DISTRICT_BF["id"]: BF_ITEMS, CITY_BF["id"]: BF_ITEMS[:5] + ["Budget transfers (FY27)"] + BF_ITEMS[5:]})
    ledger = identity.assign(store, {"meetings": {}}, "Gloucester", BF_TIMES, items)
    home = "2026-12-09-school-committee-building-and-finance-subcommittee"
    assert grouping(ledger) == {home: sorted([DISTRICT_BF["id"], CITY_BF["id"]])}
    assert ledger["meetings"][home]["also_boards"] == ["public school b and f subcommittee"]
    # Kept so from run to run, with no agendas read again.
    assert identity.assign(store, ledger, "Gloucester", BF_TIMES) == ledger


def test_meetings_identified_apart_are_joined_once_both_agendas_are_summarized():
    """As Gloucester's were: the district's meeting identified first, from its schedule, keeps its address; the
    city's leads there."""
    store = store_of(DISTRICT_BF, CITY_BF)
    before = identity.assign(store, {"meetings": {}}, "Gloucester", BF_TIMES)
    assert len(grouping(before)) == 2
    city = "2026-12-09-gloucester-public-schools-bandf-subcommittee"
    assert city in before["meetings"]
    after = identity.assign(store, before, "Gloucester", BF_TIMES,
                            items_of({DISTRICT_BF["id"]: BF_ITEMS, CITY_BF["id"]: BF_ITEMS}))
    home = "2026-12-09-school-committee-building-and-finance-subcommittee"
    assert grouping(after) == {home: sorted([DISTRICT_BF["id"], CITY_BF["id"]])}
    assert after["meetings"][home]["addresses"] == [city]


def test_the_items_are_read_from_the_agendas_summaries_only_for_meetings_that_could_be_one(tmp_path):
    (tmp_path / "summaries").mkdir()
    for sha in ("4" * 64, "5" * 64, "6" * 64):
        (tmp_path / "summaries" / f"{sha}.json").write_text(json.dumps({"kind": "agenda", "items": BF_ITEMS}))
    other = record("13099", body="Library Board of Trustees", date="2026-12-09", time="17:00",
                   agendas=[{"id": "x", "sha256": "6" * 64}], seen="2026-12-05T04:15:35")
    store = store_of(DISTRICT_BF, CITY_BF, other)
    items = identity.AgendaItems(store, tmp_path)
    ledger = identity.assign(store, {"meetings": {}}, "Gloucester", BF_TIMES, items)
    assert sorted(map(sorted, grouping(ledger).values())) == sorted([["13099"], sorted([DISTRICT_BF["id"], CITY_BF["id"]])])
    # A board of another kind (a board, not a subcommittee) isn't compared, so its agenda isn't read.
    assert "13099" not in items.read


@pytest.mark.parametrize("why, change", [
    ("agendas that differ", {"items": ["Superintendent's report", "School calendar", "Field trips", "Budget transfers"]}),
    ("too few items to tell", {"items": BF_ITEMS[:2], "district_items": BF_ITEMS[:2]}),
    ("another time", {"start_time": "18:30"}),
    ("another kind of body", {"body": "Gloucester Public Schools B&F Committee"}),
    ("the same source", {"source": "drive"}),
    ("no agenda summarized", {"items": None}),
])
def test_two_boards_meetings_arent_joined_by_their_agendas_when(why, change):
    city = {**CITY_BF, **{k: v for k, v in change.items() if k in ("start_time", "body", "source")}}
    city_items = change.get("items", BF_ITEMS)
    items = items_of({DISTRICT_BF["id"]: change.get("district_items", BF_ITEMS), city["id"]: city_items})
    ledger = identity.assign(store_of(DISTRICT_BF, city), {"meetings": {}}, "Gloucester", BF_TIMES, items)
    assert len(grouping(ledger)) == 2, why


def test_two_meetings_with_only_the_items_any_meeting_has_stay_apart():
    """Two subcommittees at one time whose short agendas are the items any meeting has aren't one meeting."""
    generic = ["Public comment", "Superintendent's report", "Other business", "Correspondence"]
    policy = record("p", body="School Committee Policy Subcommittee", date="2026-12-09", time="18:00", source="drive",
                    agendas=DRIVE_AGENDA)
    personnel = record("q", body="School Committee Personnel Subcommittee", date="2026-12-09", time="18:00",
                       agendas=CITY_AGENDA, seen="2026-12-05T04:15:35")
    ledger = identity.assign(store_of(policy, personnel), {"meetings": {}}, "Gloucester", None,
                             items_of({"p": generic, "q": generic}))
    assert len(grouping(ledger)) == 2


def test_a_third_listing_with_the_agenda_found_later_stays_apart():
    """A meeting two boards' listings were joined into by their agenda takes no third board's listing found later, as
    the three found at once would each have been left apart (could be either)."""
    third = record("13100", body="Gloucester Public Schools Finance Subcommittee", date="2026-12-09", time="17:00",
                   source="agendacenter", agendas=[{"id": "y", "sha256": "7" * 64}], seen="2026-12-06T04:15:35")
    items = items_of({DISTRICT_BF["id"]: BF_ITEMS, CITY_BF["id"]: BF_ITEMS, "13100": BF_ITEMS})
    store = store_of(DISTRICT_BF, CITY_BF)
    ledger = identity.assign(store, {"meetings": {}}, "Gloucester", BF_TIMES, items)
    store["13100"] = copy.deepcopy(third)
    after = identity.assign(store, ledger, "Gloucester", BF_TIMES, items)
    assert sorted(map(sorted, grouping(after).values())) == sorted([["13100"], sorted([DISTRICT_BF["id"], CITY_BF["id"]])])


def test_a_meeting_whose_agenda_could_be_either_of_two_is_left_apart():
    """The same agenda posted for two other boards' meetings at its time: which it is isn't told by its agenda."""
    second = record("13100", body="Gloucester Public Schools Finance Subcommittee", date="2026-12-09", time="17:00",
                    source="agendacenter", agendas=[{"id": "y", "sha256": "7" * 64}], seen="2026-12-06T04:15:35")
    items = items_of({DISTRICT_BF["id"]: BF_ITEMS, CITY_BF["id"]: BF_ITEMS, "13100": BF_ITEMS})
    ledger = identity.assign(store_of(DISTRICT_BF, CITY_BF, second), {"meetings": {}}, "Gloucester", BF_TIMES, items)
    assert len(grouping(ledger)) == 3


def test_a_run_joins_meetings_by_their_agendas_summaries(tmp_path):
    """identity.update reads the agendas' items, as listings.read does, from the town's summaries."""
    (tmp_path / "meetings").mkdir()
    (tmp_path / "summaries").mkdir()
    for sha in ("4" * 64, "5" * 64):
        (tmp_path / "summaries" / f"{sha}.json").write_text(
            json.dumps({"kind": "agenda", "items": BF_ITEMS, "start_time": "17:00"}))
    store = store_of(DISTRICT_BF, CITY_BF)
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    identity.update(tmp_path, store, "Gloucester", previous={})
    assert grouping(identity.load(tmp_path)) == {
        "2026-12-09-school-committee-building-and-finance-subcommittee": sorted([DISTRICT_BF["id"], CITY_BF["id"]])}
    meetings, moved = listings.read(tmp_path, town="Gloucester")
    assert list(meetings) == [DISTRICT_BF["id"]] and moved == {CITY_BF["id"]: DISTRICT_BF["id"]}


# ---- Meetings a person has found to be one ([[meetings.joins]]) -----------------

# Malden, 2026-10-27: the calendar's "Finance Committee" is the City Council Finance Committee, whose agenda the
# Agenda Center posts under its full name. Each source's listing is a meeting of its own until a person joins them.
FINANCE = record("6436", body="Finance Committee", date="2026-10-27", time="18:00")
COUNCIL_FINANCE = record("agendacenter-4497", body="City Council Finance Committee", date="2026-10-27",
                         source="agendacenter", title="City Council Finance Committee Agenda", seen="2026-10-02T07:00:00")
JOIN = [{"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-city-council-finance-committee"}]


def test_a_join_makes_two_kept_meetings_one_and_the_joined_address_leads_to_it():
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    assert grouping(ledger) == {"2026-10-27-finance-committee": ["6436"],
                                "2026-10-27-city-council-finance-committee": ["agendacenter-4497"]}
    assert identity.join(ledger, JOIN) == []
    assert grouping(ledger) == {"2026-10-27-finance-committee": ["6436", "agendacenter-4497"]}
    kept = ledger["meetings"]["2026-10-27-finance-committee"]
    assert kept["addresses"] == ["2026-10-27-city-council-finance-committee"]
    assert kept["board"] == "finance committee" and kept["also_boards"] == ["city council finance committee"]
    # Kept so from run to run, and joined only once.
    again = identity.assign(store, json.loads(json.dumps(ledger)))
    assert again == ledger
    assert identity.join(again, JOIN) == [] and again == ledger
    # The build shows one meeting, at the kept address.
    meetings = identity.meetings(store, ledger)
    assert [(m["id"], m["addresses"]) for m in meetings] == [
        ("2026-10-27-finance-committee", ["2026-10-27-city-council-finance-committee"])]


def test_a_listing_found_later_under_the_joined_board_goes_to_the_meeting():
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    identity.join(ledger, JOIN)
    revised = record("agendacenter-4510", body="City Council Finance Committee", date="2026-10-27",
                     source="agendacenter", title="City Council Finance Committee Amended Agenda",
                     seen="2026-10-05T07:00:00")
    store.update(store_of(revised))
    ledger = identity.assign(store, ledger)
    assert grouping(ledger) == {"2026-10-27-finance-committee": ["6436", "agendacenter-4497", "agendacenter-4510"]}


def test_a_join_naming_an_address_no_meeting_has_or_another_day_is_reported_and_changes_nothing():
    _, ledger = arrive([FINANCE, COUNCIL_FINANCE, record("7001", body="Finance Committee", date="2026-10-28")])
    before = json.loads(json.dumps(ledger))
    problems = identity.join(ledger, [{"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-nothing"},
                                      {"meeting": "2026-10-28-finance-committee",
                                       "join": "2026-10-27-city-council-finance-committee"},
                                      {"meeting": "2026-10-27-finance-committee"},
                                      {"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-finance-committee"}])
    assert problems == [
        "[[meetings.joins]] 2026-10-27-nothing into 2026-10-27-finance-committee: no meeting has the address "
        "2026-10-27-nothing, so it isn't joined.",
        "[[meetings.joins]] 2026-10-27-city-council-finance-committee into 2026-10-28-finance-committee: they're on "
        "different days (2026-10-28, 2026-10-27), so it isn't joined.",
        "[[meetings.joins]] None into 2026-10-27-finance-committee: give two addresses, `meeting` and `join`, so it "
        "isn't joined.",
        "[[meetings.joins]] 2026-10-27-finance-committee into 2026-10-27-finance-committee: give two addresses, "
        "`meeting` and `join`, so it isn't joined."]
    assert ledger == before
    # Only finding them changes nothing either.
    assert identity.join(ledger, JOIN, apply=False) == [] and ledger == before


def test_a_joined_meeting_put_off_to_another_day_moves_as_one():
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    identity.join(ledger, JOIN)
    for i in ("6436", "agendacenter-4497"):
        store[i] = {**store[i], "date": "2026-10-29"}
    ledger = identity.assign(store, ledger)
    assert [sorted(e["listings"]) for e in ledger["meetings"].values() if e["listings"]] == [["6436", "agendacenter-4497"]]
    assert len(identity.meetings(store, ledger)) == 1


@pytest.mark.parametrize("first, second", [("6436", "agendacenter-4497"), ("agendacenter-4497", "6436")])
def test_a_joined_meeting_its_sources_move_on_different_runs_is_joined_again(first, second):
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    identity.join(ledger, JOIN)
    # One source moves it first: its listing leaves the meeting, as any listing that moves.
    store[first] = {**store[first], "date": "2026-10-29"}
    ledger = identity.assign(store, ledger)
    assert identity.join(ledger, JOIN) == [] and len(grouping(ledger)) == 2
    assert not any(m["joined"] for m in identity.meetings(store, ledger))
    # The other follows on a later run: one meeting again, at its address, whether or not the entry is kept.
    store[second] = {**store[second], "date": "2026-10-29"}
    for joins in (JOIN, []):
        again = identity.assign(store, json.loads(json.dumps(ledger)))
        assert identity.join(again, joins) == []
        assert grouping(again) == {"2026-10-27-finance-committee": sorted(["6436", "agendacenter-4497"])}
        assert [m["joined"] for m in identity.meetings(store, again)] == [True]


def test_a_joined_meeting_the_rules_join_on_its_new_day_keeps_the_listings_a_person_joined():
    """The calendar moves it first; the Agenda Center's agenda, filed under the City Council, follows, and its
    agenda's time joins the two halves by rule 1 before the person's join is looked at."""
    fin = record("6436", body="Finance Committee", date="2026-10-27", time="18:00")
    council = record("6440", body="City Council", date="2026-10-27", time="19:00")
    filed = record("agendacenter-4497", body="City Council", date="2026-10-27", source="agendacenter",
                   title="City Council Finance Committee Agenda", seen="2026-10-02T07:00:00", agendas=[{"sha256": "x"}])
    times = {"agendacenter-4497": "18:00"}
    store = store_of(fin, council, filed)
    ledger = identity.assign(store, {"meetings": {}}, times=times)
    joins = [{"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-city-council-2"}]
    assert identity.join(ledger, joins) == []
    for moved in ("6436", "agendacenter-4497", None, None):
        if moved:
            store[moved]["date"] = "2026-10-29"
        ledger = identity.assign(store, json.loads(json.dumps(ledger)), times=times)
        assert identity.join(ledger, joins) == []
    assert grouping(ledger) == {"2026-10-27-city-council": ["6440"],
                                "2026-10-29-finance-committee": ["6436", "agendacenter-4497"]}
    assert [m["joined"] for m in identity.meetings(store, ledger, times=times) if len(m["records"]) > 1] == [True]


def test_a_joined_meeting_joined_again_takes_back_only_its_own_listings():
    """Moved first, the City Council-filed agenda is placed on its new day with another committee's agenda filed
    under the council; when the calendar follows, only it comes back."""
    fin = record("6436", body="Finance Committee", date="2026-10-27", time="18:00", seen="2026-10-02T07:00:00")
    filed = record("agendacenter-4497", body="City Council", date="2026-10-27", source="agendacenter",
                   title="City Council Finance Committee Agenda", seen="2026-10-03T07:00:00")
    council = record("6450", body="City Council", date="2026-10-29", time="19:00", seen="2026-10-02T07:00:00")
    ordinance = record("agendacenter-4600", body="City Council", date="2026-10-29", source="agendacenter",
                       title="City Council Ordinance Committee Agenda", seen="2026-10-03T07:00:00")
    store, ledger = arrive([fin, filed, council, ordinance])
    joins = [{"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-city-council"}]
    assert identity.join(ledger, joins) == []
    for moved in ("agendacenter-4497", "6436"):
        store[moved]["date"] = "2026-10-29"
        ledger = identity.assign(store, json.loads(json.dumps(ledger)))
        identity.join(ledger, joins)
    groups = grouping(ledger)
    assert groups["2026-10-27-finance-committee"] == ["6436", "agendacenter-4497"]
    assert "agendacenter-4600" in next(v for k, v in groups.items() if k != "2026-10-27-finance-committee"
                                       and "agendacenter-4600" in v)


def test_a_joined_meeting_s_other_listings_moved_with_it_are_joined_again_too():
    """A third source's listing of the meeting, placed with it after the join, moves to the new day with the
    calendar's before the Agenda Center follows: the meeting is one again, all three listings."""
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    identity.join(ledger, JOIN)
    video = record("yt-1", body="Finance Committee", date="2026-10-27", time="18:00", source="youtube",
                   seen="2026-10-05T07:00:00")
    store.update(store_of(video))
    for moved in (None, "6436", "yt-1", "agendacenter-4497", None):
        if moved:
            store[moved]["date"] = "2026-10-29"
        ledger = identity.assign(store, json.loads(json.dumps(ledger)))
        identity.join(ledger, JOIN)
        ledger = identity.assign(store, ledger)
    assert grouping(ledger) == {"2026-10-27-finance-committee": ["6436", "agendacenter-4497", "yt-1"]}


def test_an_address_may_be_given_as_its_page_in_any_language():
    for given in ("2026-10-27-finance-committee", "/meetings/2026-10-27-finance-committee/",
                  "/es/meetings/2026-10-27-finance-committee/", "https://nashua.publick.org/meetings/2026-10-27-finance-committee/",
                  "nashua.publick.org/meetings/2026-10-27-finance-committee/",
                  "/meetings/2026-10-27-finance-committee/index.html", "/meetings/2026-10-27-finance-committee/?from=feed"):
        assert identity.address(given) == "2026-10-27-finance-committee", given


def test_a_town_s_meetings_saved_with_a_join_are_kept_as_the_next_run_keeps_them(tmp_path):
    from pipeline import meeting_store
    # The kept meeting is the one recorded later: its listings are placed in the order they were recorded.
    store = store_of(record("6436", body="Finance Committee", date="2026-10-27", time="18:00", seen="2026-10-05T07:00:00"),
                     {**COUNCIL_FINANCE, "first_seen": "2026-10-01T07:00:00"})
    config = {"meetings": {"joins": JOIN}}
    meeting_store.save_store(tmp_path, store, config)
    first = identity.load(tmp_path)
    meeting_store.save_store(tmp_path, store, config)
    assert identity.load(tmp_path) == first


def test_a_join_never_makes_the_meeting_another_board_s_that_day():
    """An Agenda Center files a committee's agenda under its governing board: joined to the committee's meeting,
    that board isn't one the meeting is kept for, so the board's own agenda that day goes to its own meeting."""
    council = record("6440", body="City Council", date="2026-10-27", time="19:00")
    filed = record("agendacenter-4497", body="City Council", date="2026-10-27", source="agendacenter",
                   title="City Council Finance Committee Agenda", seen="2026-10-02T07:00:00")
    store, ledger = arrive([FINANCE, council, filed])
    assert identity.join(ledger, [{"meeting": "/meetings/2026-10-27-finance-committee/",
                                   "join": "2026-10-27-city-council-2"}]) == []
    kept = ledger["meetings"]["2026-10-27-finance-committee"]
    assert sorted(kept["listings"]) == ["6436", "agendacenter-4497"] and "also_boards" not in kept
    agenda = record("agendacenter-4500", body="City Council", date="2026-10-27", source="agendacenter",
                    title="City Council Agenda", seen="2026-10-05T07:00:00")
    store.update(store_of(agenda))
    ledger = identity.assign(store, ledger)
    assert grouping(ledger)["2026-10-27-city-council"] == ["6440", "agendacenter-4500"]
    assert not any(e.get("unplaced") for e in ledger["meetings"].values())


def test_joins_written_wrong_are_reported_not_a_crash():
    _, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    before = json.loads(json.dumps(ledger))
    assert identity.join(ledger, {"meeting": "a", "join": "b"}) == [
        "[[meetings.joins]] is a list of tables, each with `meeting` and `join`, so none is joined."]
    assert identity.join(ledger, ["2026-10-27-finance-committee", {"meeting": 1, "join": "x"}]) == [
        "[[meetings.joins]] '2026-10-27-finance-committee': each is a table with `meeting` and `join`, so it isn't "
        "joined.",
        "[[meetings.joins]] x into 1: give two addresses, `meeting` and `join`, so it isn't joined."]
    assert ledger == before


def test_a_meeting_of_one_board_listed_at_two_times_and_joined_says_so():
    calendar = record("101", time="18:00")
    agenda = record("agendacenter-5", time="18:30", source="agendacenter", title="Planning Board Agenda",
                    seen="2026-10-02T07:00:00")
    store, ledger = arrive([calendar, agenda])
    assert len(grouping(ledger)) == 2
    keep, gone = sorted(ledger["meetings"])
    assert identity.join(ledger, [{"meeting": keep, "join": gone}]) == []
    m = next(iter(listings.combined(store, ledger=ledger)[0].values()))
    assert m["same_as"] == "joined"


COUNCIL = record("page-2026-10-27-finance", body="Council Finance", date="2026-10-27", source="page",
                 title="Council Finance", seen="2026-10-03T07:00:00")
CHAIN = [{"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-city-council-finance-committee"},
         {"meeting": "2026-10-27-city-council-finance-committee", "join": "2026-10-27-council-finance"}]


@pytest.mark.parametrize("joins", [CHAIN, CHAIN[::-1]], ids=["in order", "reversed"])
def test_joins_that_chain_make_one_meeting_in_either_order_and_say_nothing_once_applied(joins):
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE, COUNCIL])
    assert len(grouping(ledger)) == 3
    assert identity.join(ledger, joins) == []
    assert [sorted(e["listings"]) for e in ledger["meetings"].values() if e["listings"]] == [
        ["6436", "agendacenter-4497", "page-2026-10-27-finance"]]
    again = identity.assign(store, json.loads(json.dumps(ledger)))
    assert identity.join(again, joins) == [] and identity.join(again, joins, apply=False) == []
    assert again == ledger


def test_a_joined_meeting_s_page_says_a_person_joined_it():
    store, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    identity.join(ledger, JOIN)
    combined, moved = listings.combined(store, ledger=ledger)
    m = combined["6436"]
    assert (m["slug"], m["addresses"], m["same_as"]) == (
        "2026-10-27-finance-committee", ["2026-10-27-city-council-finance-committee"], "joined")
    assert moved == {"agendacenter-4497": "6436"}


def test_the_build_reports_joins_that_dont_apply(tmp_path, monkeypatch):
    from pipeline import build_site
    _, ledger = arrive([FINANCE, COUNCIL_FINANCE])
    identity.save(tmp_path, ledger)
    monkeypatch.setattr(build_site, "build", lambda town, out, data, missing, share_cards, problems, preview=None: ["/"])
    monkeypatch.setattr(build_site, "load_config", lambda town: {
        "meetings": {"joins": JOIN + [{"meeting": "2026-10-27-finance-committee", "join": "2026-10-27-nothing"}]}})
    report = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["build_site", "--data", str(tmp_path), "--out", str(tmp_path / "site"),
                                     "--report", str(report)])
    build_site.main()
    assert json.loads(report.read_text()) == {"corrections": [
        "[[meetings.joins]] 2026-10-27-nothing into 2026-10-27-finance-committee: no meeting has the address "
        "2026-10-27-nothing, so it isn't joined."]}
    # The kept identities are only read.
    assert identity.load(tmp_path) == ledger


def test_a_town_s_joins_are_applied_when_its_meetings_are_saved(tmp_path, capsys):
    from pipeline import meeting_store
    store = store_of(FINANCE, COUNCIL_FINANCE)
    meeting_store.save_store(tmp_path, store, {})
    assert len(identity.load(tmp_path)["meetings"]) == 2
    meeting_store.save_store(tmp_path, store, {"meetings": {"joins": JOIN + [{"meeting": "x", "join": "y"}]}})
    assert grouping(identity.load(tmp_path)) == {"2026-10-27-finance-committee": ["6436", "agendacenter-4497"]}
    assert "::warning::[[meetings.joins]] y into x: no meeting has the address x, y" in capsys.readouterr().out


# ---- A joint meeting posted under one board, its other board unnamed ------------------------

def fall_river_december_8():
    """Fall River's December 8: its City Council page lists a "Joint Meeting" row and a "Regular Meeting" row, under
    the council alone and with no time; its calendar lists the joint meeting with the School Committee at 5:30 (twice)
    and the council's own at 5:55. The School Committee is known from another day."""
    kw = {"date": "2026-12-08"}
    return [
        record("revize-704", "City Council", source="revize", title="Joint Meeting", seen="2026-12-01T07:00:00", **kw),
        record("revize-706", "City Council", source="revize", title="Regular Meeting", seen="2026-12-01T07:00:01", **kw),
        record("cal-2422", "City Council", time="17:30", source="revize_calendar", seen="2026-12-01T07:00:02",
               title="Joint Meeting of the City Council and School Committee @ 5:30 p.m.", **kw),
        record("cal-2437", "City Council", time="17:30", source="revize_calendar", seen="2026-12-01T07:00:03",
               title="Joint Meeting of the City Council and School Committee @ 5:30 p.m.", **kw),
        record("cal-2443", "City Council", time="17:55", source="revize_calendar", seen="2026-12-01T07:00:04",
               title="City Council Meetings @ 5:55 P.M.", **kw),
        record("sc-1", "School Committee", time="18:00", source="page", seen="2026-11-01T07:00:00", date="2026-11-01"),
    ]


JOINT = ["cal-2422", "cal-2437", "revize-704"]
REGULAR = ["cal-2443", "revize-706"]


def groups(ledger):
    return sorted(sorted(g) for g in grouping(ledger).values())


def test_a_listing_saying_only_joint_meeting_is_the_joint_meeting_whatever_the_order():
    records = fall_river_december_8()
    for batches in ([records], [records[:2] + records[-1:], records[2:5]], [records[2:], records[:2]]):
        _, ledger = arrive(*batches)
        assert groups(ledger) == [JOINT, REGULAR, ["sc-1"]], batches


def test_the_joint_meeting_identified_first_keeps_its_address_and_the_others_leads_to_it():
    records = fall_river_december_8()
    _, before = arrive(records[:2] + records[-1:])
    address = next(mid for mid, e in before["meetings"].items() if e["listings"] == ["revize-704"])
    _, after = arrive(records[:2] + records[-1:], records[2:5])
    held = [mid for mid, e in after["meetings"].items() if sorted(e["listings"]) == JOINT][0]
    others = after["meetings"][held].get("addresses", []) + [held]
    assert address in others


def test_a_board_listing_found_after_the_join_is_placed_as_if_found_with_it():
    records = fall_river_december_8()
    agenda = record("agendacenter-9", "City Council", source="agendacenter", title="City Council Agenda",
                    date="2026-12-08", seen="2026-12-02T07:00:00")
    _, together = arrive([*records, agenda])
    _, later = arrive(records, [agenda])
    assert groups(together) == groups(later)


def test_both_boards_rows_of_a_joint_meeting_join_it_whatever_the_order():
    records = fall_river_december_8()
    school = record("district-5", "School Committee", source="page", title="Joint Meeting", date="2026-12-08",
                    seen="2026-12-01T08:00:00")
    for batches in ([[*records, school]], [records, [school]], [[school, *records[2:]], records[:2]]):
        _, ledger = arrive(*batches)
        assert sorted(JOINT + ["district-5"]) in groups(ledger), batches
    # Both boards' rows placed apart before any joint meeting was listed: when it is, the first row joins it, and the
    # second, which could now be either of two meetings, is shown on its own and says so (rule 4), never joined wrong.
    _, ledger = arrive([school, *records[:2], records[-1]], records[2:5])
    assert groups(ledger) == [["cal-2422", "cal-2437", "district-5"], REGULAR, ["revize-704"], ["sc-1"]]
    assert next(e for e in ledger["meetings"].values() if e["listings"] == ["revize-704"])["unplaced"]


@pytest.mark.parametrize("title", ["Joint Committee on Ordinances", "Joint Meeting with Somerset Board of Selectmen"])
def test_a_title_saying_more_than_joint_meeting_stays_its_boards(title):
    records = fall_river_december_8()
    records[0] = {**records[0], "title": title}
    _, ledger = arrive(records)
    assert ["revize-704"] in groups(ledger)


def test_two_joint_meetings_of_the_board_that_day_leave_it_apart():
    records = fall_river_december_8()
    extra = [record("pb-1", "Planning Board", time="19:00", source="page", date="2026-11-02"),
             record("cal-9", "City Council", time="19:00", source="revize_calendar", date="2026-12-08",
                    title="Joint Meeting of the City Council and Planning Board")]
    _, ledger = arrive([*records, *extra])
    assert ["revize-704"] in groups(ledger)


def test_a_time_both_give_must_agree():
    records = fall_river_december_8()
    records[0] = {**records[0], "start_time": "19:00"}
    _, ledger = arrive(records)
    entry = next(e for e in ledger["meetings"].values() if e["listings"] == ["revize-704"])
    # Its own board's meeting at 7, not the School Committee's joint meeting at 5:30.
    assert entry["board"] == "city council"


@pytest.mark.parametrize("repost", ["Joint Meeting - Revised", "Joint Meeting Cancelled", "Joint Meeting (Remote)"])
def test_a_repost_of_the_joint_meeting_goes_with_it_whatever_the_order(repost):
    records = fall_river_december_8()
    again = record("revize-705", "City Council", source="revize", title=repost, date="2026-12-08",
                   seen="2026-12-01T07:30:00")
    for batches in ([[*records, again]], [[*records[:2], again, records[-1]], records[2:5]]):
        _, ledger = arrive(*batches)
        assert sorted(JOINT + ["revize-705"]) in groups(ledger), batches


def test_the_run_logs_each_listing_moved_to_a_joint_meeting_once(tmp_path, capsys):
    """The daily run's identity pass names each listing the rule makes a joint meeting's, on the run it first
    happens, so it can be checked across towns; the next run, already kept so, says nothing."""
    records = fall_river_december_8()
    (tmp_path / "meetings").mkdir()
    identity.update(tmp_path, store_of(*records[:2], records[-1]), "Fall River")
    assert "Identity:" not in capsys.readouterr().out
    identity.update(tmp_path, store_of(*records), "Fall River")
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("Identity:")]
    assert lines == ["Identity: Fall River 2026-12-08: revize-704, a joint meeting posted under city council, is the "
                     "joint meeting of city council + school committee at 2026-12-08-city-council"]
    identity.update(tmp_path, store_of(*records), "Fall River")
    assert "Identity:" not in capsys.readouterr().out
