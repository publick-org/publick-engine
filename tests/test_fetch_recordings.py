"""Meetings' recordings found, matched to their meetings, and transcribed (pipeline/fetch_recordings.py)."""

import copy
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import civicclerk, drupal, fetch_meetings, fetch_recordings, listings, recordings, transcribe, youtube
from pipeline.config import load_config

NOW = datetime(2026, 10, 29, 6, 0, tzinfo=TZ)


def meeting(id_, body, date, **extra):
    return {"id": id_, "slug": id_, "source": "agendacenter", "date": date, "body": body, "title": body,
            "status": "scheduled", "listed": True, "history": [], "agendas": [], "minutes": [], **extra}


@pytest.fixture
def data_dir(tmp_path):
    store = {m["id"]: m for m in [
        meeting("ac-1", "City Council", "2026-10-27"),
        meeting("ac-2", "City Council", "2026-10-20", minutes=[{"id": "m", "sha256": "abc", "file": "m.pdf"}]),
        meeting("ac-3", "School Committee", "2026-10-26"),
        meeting("ac-4", "Planning Board", "2026-10-21"),
        meeting("ac-5", "Planning Board", "2026-10-21", title="Planning Board Special Meeting", special=True),
        meeting("ac-6", "City Council", "2026-09-01"),
        meeting("ac-7", "Licensing Board", "2026-10-22", status="cancelled"),
    ]}
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    return tmp_path


class FakePlatform:
    """A platform listing the recordings given, each with its audio at a made-up address."""

    def __init__(self, found):
        self.found = found
        self.asked = []

    def find(self, client, source, since, timezone):
        self.asked.append(since)
        return copy.deepcopy(self.found)

    def media(self, client, source, recording):
        return {"url": f"https://video.example/{recording['id']}.m3u8"}


def found(id_, board, date, seconds=3600):
    return {"id": f"fake-{id_}", "platform": "fake", "board": board, "date": date, "title": f"{board} {date}",
            "url": f"https://video.example/{id_}", "seconds": seconds}


def fake_transcriber(calls):
    def run(model, media, folder, name, user_agent):
        calls.append(name)
        (folder / f"{name}.txt").write_text(f"[0:00:05] Transcript of {name}.\n")
        (folder / f"{name}.ogg").write_bytes(b"OggS" + name.encode())
        return {"seconds": 3600, "download_seconds": 30, "transcribe_seconds": 700}
    return run


@pytest.fixture
def config(monkeypatch):
    config = copy.deepcopy(load_config("gloucester"))
    config["recordings"] = {"sources": [{"platform": "fake", "boards": {"City Council": "1"}}]}
    return config


def use(monkeypatch, platform):
    monkeypatch.setattr(recordings, "platform", lambda name: platform)


def test_title_dates():
    assert recordings.title_date("City Council Meeting 10/27/2026") == "2026-10-27"
    assert recordings.title_date("City Council 10-27-26") == "2026-10-27"
    assert recordings.title_date("2026-10-27 City Council") == "2026-10-27"
    # A year first with spaces (Sutton's cable channel).
    assert recordings.title_date("HC 2026 10 26") == "2026-10-26"
    assert recordings.title_date("COA  2026 10 20") == "2026-10-20"
    assert recordings.title_date("City Council - October 27, 2026") == "2026-10-27"
    assert recordings.title_date("School Committee Sept. 8th 2026") == "2026-09-08"
    assert recordings.title_date("Planning Board 21 October 2026") == "2026-10-21"
    assert recordings.title_date("South Burlington City Council -10/19/2026") == "2026-10-19"
    assert recordings.title_date("Planning Commission-10/15/2026") == "2026-10-15"
    assert recordings.title_date("Item 4-10/15/2026") is None
    assert recordings.title_date("Ward 3 Meeting") is None
    # A date that isn't one is passed over for the next.
    assert recordings.title_date("Item 13/40/2026 then 10/27/2026") == "2026-10-27"


def test_board_for_title_takes_the_longest_match():
    boards = {"School Committee": r"^School Committee\b", "School Committee Finance Subcommittee": r"School Committee Finance"}
    assert recordings.board_for_title("School Committee 10/27/2026", boards) == "School Committee"
    assert recordings.board_for_title("School Committee Finance Subcommittee 10/27", boards) == "School Committee Finance Subcommittee"
    assert recordings.board_for_title("Planning Board", boards) is None


def test_a_title_giving_only_its_date_is_the_board_a_pattern_names():
    """A channel that titles its council's meetings with the date alone ("December 4, 2026") names the board
    by a pattern, and each is matched to the council's one meeting that day; a title naming another body isn't
    the council's."""
    boards = {"City Council": r"^(special )?(city )?(council )?(meeting )?(january|february|march|april|may|june|"
                              r"july|august|september|october|november|december) \d{1,2},? \d{4}( (city )?council "
                              r"meeting)?( part \d+)?$"}
    for title in ("December 4, 2026", "November 09, 2026 Council Meeting", "April 13, 2026 Part 1",
                  "Special City Council May 28, 2026"):
        assert recordings.board_for_title(title, boards) == "City Council", title
    for title in ("June 9, 2026 Central Falls School Board Meeting", "City Council Ethics Training January 12, 2026"):
        assert recordings.board_for_title(title, boards) is None, title
    meetings = {"cc": meeting("cc", "City Council", "2026-12-04")}
    recording = {"board": "City Council", "date": recordings.title_date("December 4, 2026"), "title": "December 4, 2026"}
    assert recordings.match(recording, meetings) == ("cc", "matched")


def test_match_is_the_boards_one_meeting_that_day(data_dir):
    meetings, _ = listings.read(data_dir)
    assert recordings.match({"board": "City Council", "date": "2026-10-27"}, meetings) == ("ac-1", "matched")
    assert recordings.match({"board": "city  council", "date": "2026-10-27"}, meetings)[0] == "ac-1"
    assert recordings.match({"board": "City Council", "date": "2026-10-28"}, meetings) == (None, "no meeting listed")
    assert recordings.match({"board": "Planning Board", "date": "2026-10-21"}, meetings) == (None, "2 meetings that day")
    # A cancelled meeting has no recording.
    assert recordings.match({"board": "Licensing Board", "date": "2026-10-22"}, meetings)[0] is None


def sitting_meetings():
    # Methuen's City Council of 2026-11-02: a public hearing just before the regular meeting.
    return {m["id"]: m for m in [
        meeting("hearing", "City Council", "2026-11-02", start_time="18:45", end_time="19:00"),
        meeting("regular", "City Council", "2026-11-02", start_time="19:00", end_time="21:00"),
    ]}


def test_one_recording_of_a_sitting_is_matched_to_its_main_meeting():
    meetings = sitting_meetings()
    recording = {"board": "City Council", "date": "2026-11-02"}
    assert recordings.match(recording, meetings, alone=True) == ("regular", "matched")
    # Not when the source has more than one recording of the board that day: one may be each meeting's.
    assert recordings.match(recording, meetings) == (None, "2 meetings that day")


def kind_meetings():
    # Bristol's Board of Education of 2026-12-02: a special meeting and a regular one, a video of each.
    return {m["id"]: m for m in [
        meeting("regular", "Board of Education", "2026-12-02", title="Board of Education Meeting"),
        meeting("special", "Board of Education", "2026-12-02", title="Board of Education Special Meeting",
                special=True),
    ]}


@pytest.mark.parametrize("title, expected", [
    ("12/02/2026 - Special Board of Education Meeting", "special"),
    ("12/02/2026 - Regular Board of Education Meeting", "regular"),
    ("Board of Education Reg. Mtg 12/2/26", "regular"),
    # Its kind not given: either could be its meeting.
    ("Board of Education 12/02/2026", None),
    # "Special" not as the meeting's kind.
    ("Board of Education Special Presentation 12/2/26", None),
    ("Board of Education - Special Education Report 12/2/26", None),
    # Both kinds: one video of both meetings.
    ("Regular & Special Board of Education Meeting 12/2/26", None),
])
def test_a_boards_meetings_one_day_are_told_apart_by_the_kind_a_title_gives(title, expected):
    recording = {"board": "Board of Education", "date": "2026-12-02", "title": title}
    assert recordings.match(recording, kind_meetings())[0] == expected


def test_a_meeting_said_special_only_in_its_title_is_special():
    meetings = kind_meetings()
    del meetings["special"]["special"]
    recording = {"board": "Board of Education", "date": "2026-12-02", "title": "Special Board of Education Meeting"}
    assert recordings.match(recording, meetings)[0] == "special"


def test_special_in_a_boards_own_name_gives_no_kind():
    meetings = {m["id"]: m for m in [
        meeting("a", "Special Education Advisory Council", "2026-12-02"),
        meeting("b", "Special Education Advisory Council", "2026-12-02", title="Special Education Advisory Council Workshop"),
    ]}
    recording = {"board": "Special Education Advisory Council", "date": "2026-12-02",
                 "title": "Special Education Advisory Council 12/2/26"}
    assert recordings.by_kind(recording, list(meetings.values())) is None
    assert recordings.match(recording, meetings) == (None, "2 meetings that day")
    # The board's one video that day, naming no workshop, is the other meeting's (by_title()).
    assert recordings.match(recording, meetings, alone=True) == ("a", "matched")


def test_one_recording_of_a_sitting_is_its_main_meetings_whatever_kind_it_says():
    meetings = {m["id"]: m for m in [
        meeting("special", "City Council", "2026-11-02", start_time="18:45", end_time="19:00", special=True),
        meeting("regular", "City Council", "2026-11-02", start_time="19:00", end_time="21:00"),
    ]}
    recording = {"board": "City Council", "date": "2026-11-02", "title": "Special City Council Meeting 11/2/26"}
    assert recordings.match(recording, meetings, alone=True)[0] == "regular"
    assert recordings.match(recording, meetings)[0] == "special"


def caucus_meetings():
    # Somerville's City Council of 2026-12-10: a caucus before the meeting, both regular, listed by start time.
    return {m["id"]: m for m in [
        meeting("legistar-4116", "City Council", "2026-12-10", title="City Council Caucus", start_time="18:30"),
        meeting("meetingdocs-2026-12-10-city-council-meeting", "City Council", "2026-12-10",
                title="City Council Meeting", start_time="19:00"),
    ]}


@pytest.mark.parametrize("title, expected", [
    # The caucus is named.
    ("City Council Caucus - December 10, 2026", "legistar-4116"),
    # The board's one video that day: the caucus names what it doesn't.
    ("Regular City Council Meeting - December 10, 2026", "meetingdocs-2026-12-10-city-council-meeting"),
    ("Somerville City Council 12/10/26", "meetingdocs-2026-12-10-city-council-meeting"),
])
def test_a_boards_meetings_of_one_kind_are_told_apart_by_what_their_titles_name(title, expected):
    recording = {"board": "City Council", "date": "2026-12-10", "title": title}
    assert recordings.match(recording, caucus_meetings(), alone=True) == (expected, "matched")


def test_a_title_naming_nothing_of_either_is_the_plain_meetings_only_if_its_sources_one_video_that_day():
    # Two videos titled alike may be one of each meeting; one naming the caucus is its own either way.
    recording = {"board": "City Council", "date": "2026-12-10", "title": "City Council 12/10/26"}
    assert recordings.match(recording, caucus_meetings()) == (None, "2 meetings that day")
    recording["title"] = "City Council Caucus 12/10/26"
    assert recordings.match(recording, caucus_meetings())[0] == "legistar-4116"


@pytest.mark.parametrize("other, main, title", [
    # Something another meeting's title says too, worded otherwise: not the plain meeting's.
    ("City Council Budget Workshop", "City Council Meeting", "City Council Budget Hearing 12/10/26"),
    ("City Council Executive Session", "City Council Meeting", "City Council Exec Session 12/10/26"),
    ("City Council Caucus", "City Council Meeting", "City Council Caucuses 12/10/26"),
    ("City Council Public Hearing - 12 Main St", "City Council Meeting", "City Council Hearing - 12 Main Street"),
    # A video of both meetings.
    ("City Council Public Hearing", "City Council Caucus", "City Council Caucus and Public Hearing 12/10/26"),
])
def test_a_title_saying_something_of_another_meeting_is_left_unmatched(other, main, title):
    meetings = caucus_meetings()
    meetings["legistar-4116"]["title"] = other
    meetings["meetingdocs-2026-12-10-city-council-meeting"]["title"] = main
    recording = {"board": "City Council", "date": "2026-12-10", "title": title}
    assert recordings.match(recording, meetings, alone=True) == (None, "2 meetings that day")


def test_a_title_naming_a_meeting_whose_wording_differs_only_by_a_plural_is_its():
    meetings = caucus_meetings()
    meetings["meetingdocs-2026-12-10-city-council-meeting"]["title"] = "City Council Public Hearing"
    recording = {"board": "City Council", "date": "2026-12-10", "title": "City Council Public Hearings 12/10/26"}
    assert recordings.match(recording, meetings)[0] == "meetingdocs-2026-12-10-city-council-meeting"
    # Where both name something, one that names neither is left unmatched, alone or not.
    recording["title"] = "Regular City Council Meeting 12/10/26"
    assert recordings.match(recording, meetings, alone=True) == (None, "2 meetings that day")
    # A recording with no title says nothing of either.
    assert recordings.match({"board": "City Council", "date": "2026-12-10"}, caucus_meetings(), alone=True) == (
        None, "2 meetings that day")


def test_a_title_is_matched_only_among_the_meetings_of_the_kind_it_gives():
    meetings = {**caucus_meetings(), "special": meeting("special", "City Council", "2026-12-10",
                                                        title="City Council Special Meeting", special=True)}
    recording = {"board": "City Council", "date": "2026-12-10", "title": "Regular City Council Meeting 12/10/26"}
    assert recordings.match(recording, meetings, alone=True)[0] == "meetingdocs-2026-12-10-city-council-meeting"
    recording["title"] = "Special City Council Meeting 12/10/26"
    assert recordings.match(recording, meetings)[0] == "special"
    # Where the title gives no kind, the special meeting and the regular one name the same.
    recording["title"] = "City Council Meeting 12/10/26"
    assert recordings.match(recording, meetings, alone=True) == (None, "3 meetings that day")


def removed_meetings(off_at="2026-12-04T09:05:00-05:00"):
    # A School Committee listed for 18:45 and for 19:00, the first taken off the town's calendar at off_at.
    taken = meeting("ical-5974", "School Committee", "2026-12-07", title="School Committee Meeting",
                    start_time="18:45", listed=False)
    if off_at:
        taken["history"] = [{"at": off_at, "field": "listed", "old": True, "new": False}]
    return {m["id"]: m for m in [
        meeting("ical-938", "School Committee", "2026-12-07", title="School Committee Meeting", start_time="19:00"),
        taken]}


def test_a_meeting_taken_off_the_towns_listing_before_its_day_isnt_the_one_where_another_is_listed():
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Meeting - December 7, 2026"}
    assert recordings.match(recording, removed_meetings(), alone=True) == ("ical-938", "matched")
    # Not where the source has another recording of the board that day: it may be the other's.
    assert recordings.match(recording, removed_meetings()) == (None, "2 meetings that day")


@pytest.mark.parametrize("off_at", [
    "2026-12-07T19:30:00-05:00",   # on its day: a reader dropping it as it leaves a feed
    "2026-12-09T09:05:00-05:00",   # after it
    None,                          # no date for it
])
def test_a_meeting_taken_off_on_its_day_or_after_is_still_one_it_may_be(off_at):
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Meeting - December 7, 2026"}
    assert recordings.match(recording, removed_meetings(off_at), alone=True) == (None, "2 meetings that day")


def test_a_title_naming_the_meeting_taken_off_is_its_own():
    """The listing breaks a tie only once nothing else does: a title giving the kind, or the time, of the meeting
    taken off is that meeting's."""
    meetings = removed_meetings()
    meetings["ical-5974"].update(title="School Committee Special Meeting", special=True)
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "Special School Committee Meeting 12/7/26"}
    assert recordings.match(recording, meetings, alone=True) == ("ical-5974", "matched")
    # Every meeting that day taken off (a calendar that drops meetings once they're past): none is left out.
    meetings = removed_meetings()
    meetings["ical-938"].update(listed=False, history=meetings["ical-5974"]["history"])
    recording["title"] = "School Committee Meeting - December 7, 2026"
    assert recordings.match(recording, meetings, alone=True) == (None, "2 meetings that day")


def caucus_taken_off(off_at=None):
    # The 18:45 listing taken off is a caucus by its page's address alone; the 19:00 one is the regular meeting.
    meetings = removed_meetings(off_at)
    meetings["ical-5974"]["source_url"] = "https://www.somerville.k12.ma.us/event/school-committee-caucus-for-2027/"
    meetings["ical-938"]["source_url"] = "https://www.somerville.k12.ma.us/event/regular-school-committee-meeting-8/"
    return meetings


@pytest.mark.parametrize("off_at", [None, "2026-12-07T19:30:00-05:00", "2026-12-09T09:05:00-05:00"])
def test_a_listing_taken_off_that_names_another_kind_of_meeting_isnt_the_recordings(off_at):
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Meeting - December 7, 2026"}
    assert recordings.match(recording, caucus_taken_off(off_at), alone=True) == ("ical-938", "matched")
    # Not where the source has another recording of the board that day: it may be the caucus's.
    assert recordings.match(recording, caucus_taken_off(off_at)) == (None, "2 meetings that day")


def test_a_title_naming_what_the_listing_taken_off_names_is_its_own_or_a_tie():
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Caucus 12/7/26"}
    assert recordings.match(recording, caucus_taken_off(), alone=True) == (None, "2 meetings that day")
    recording["title"] = "School Committee Caucuses - December 7, 2026"
    assert recordings.match(recording, caucus_taken_off(), alone=True) == (None, "2 meetings that day")


@pytest.mark.parametrize("listed_url, taken_url", [
    # The meeting still listed says the same: nothing tells them apart.
    ("https://example.org/event/school-committee-caucus/", "https://example.org/event/school-committee-caucus-2/"),
    # An address that doesn't name the board says nothing.
    ("https://example.org/Calendar.aspx?ID=1", "https://example.org/Calendar.aspx?ID=2"),
    ("https://example.org/event/regular-meeting/", "https://example.org/event/caucus-for-2027/"),
    # Words before the board's name (a town's, a district's) aren't read.
    ("https://example.org/event/school-committee/", "https://example.org/event/westbrook-school-committee/"),
    # Words for the page, or how the meeting is held, not which meeting it is.
    ("https://example.org/event/school-committee/", "https://example.org/event/school-committee-agenda-details/"),
    ("https://example.org/event/school-committee/", "https://example.org/event/school-committee-meeting-zoom.pdf"),
    # The meeting still listed names something the recording's title doesn't: the title names neither more.
    ("https://example.org/event/school-committee-budget-hearing/", "https://example.org/event/school-committee-caucus/"),
    # No address.
    (None, None),
])
def test_a_listing_taken_off_that_names_nothing_else_stays_a_tie(listed_url, taken_url):
    meetings = removed_meetings(None)
    meetings["ical-938"]["source_url"] = listed_url
    meetings["ical-5974"]["source_url"] = taken_url
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Meeting - December 7, 2026"}
    assert recordings.match(recording, meetings, alone=True) == (None, "2 meetings that day")


def test_a_recording_with_no_title_stays_a_tie():
    recording = {"board": "School Committee", "date": "2026-12-07", "title": " "}
    assert recordings.match(recording, caucus_taken_off(), alone=True) == (None, "2 meetings that day")


def test_only_a_listing_taken_off_is_left_out_for_naming_another_kind():
    # Both still listed, the caucus by its address alone: still a tie, as a listed meeting may be held.
    meetings = caucus_taken_off()
    meetings["ical-5974"]["listed"] = True
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Meeting - December 7, 2026"}
    assert recordings.match(recording, meetings, alone=True) == (None, "2 meetings that day")
    # Both taken off: none still listed to go to.
    meetings = caucus_taken_off()
    meetings["ical-938"]["listed"] = False
    assert recordings.match(recording, meetings, alone=True) == (None, "2 meetings that day")


def test_a_listing_taken_off_named_by_its_title_is_left_out_too():
    meetings = removed_meetings(None)
    meetings["ical-5974"]["title"] = "School Committee Budget Workshop"
    recording = {"board": "School Committee", "date": "2026-12-07", "title": "School Committee Meeting - December 7, 2026"}
    assert recordings.match(recording, meetings, alone=True) == ("ical-938", "matched")
    recording["title"] = "School Committee Budget Workshop - December 7, 2026"
    assert recordings.match(recording, meetings, alone=True) == ("ical-5974", "matched")


def test_a_short_name_of_the_board_is_read_only_as_a_word():
    meetings = kind_meetings()
    for m in meetings.values():
        m["body_names"] = ["SC"]
    recording = {"board": "Board of Education", "date": "2026-12-02", "title": "Board of Education - Special Screening 12/2"}
    assert recordings.match(recording, meetings) == (None, "2 meetings that day")


def test_a_meeting_whose_reader_never_says_special_is_special_by_its_title():
    meetings = kind_meetings()
    meetings["special"]["special"] = False
    recording = {"board": "Board of Education", "date": "2026-12-02", "title": "Regular Board of Education Meeting"}
    assert recordings.match(recording, meetings)[0] == "regular"


def test_a_stale_match_to_a_sitting_goes_to_its_main_meeting():
    meetings = {**sitting_meetings(), "old": meeting("old", "City Council", "2026-10-19")}
    store = {"r": {"id": "r", "source": 0, "board": "City Council", "date": "2026-11-02", "meeting": "old"}}
    assert fetch_recordings.refit(store, meetings, None, NOW.isoformat(timespec="seconds")) == ["r"]
    assert store["r"]["meeting"] == "regular"


def test_two_special_meetings_one_day_are_left_unmatched():
    meetings = kind_meetings()
    meetings["regular"]["special"] = True
    recording = {"board": "Board of Education", "date": "2026-12-02", "title": "Special Board of Education Meeting"}
    assert recordings.match(recording, meetings) == (None, "2 meetings that day")


def test_a_stale_match_to_another_days_meeting_is_matched_again_however_old():
    """A recording matched to the last meeting (a stream scheduled under its title), renamed once it ran and
    now older than the find step reads, is matched to the meeting its title gives now; one whose day no
    meeting is listed for, to none; one matched through its listing, or to its own day's meeting, stays."""
    meetings = {m["id"]: m for m in [
        meeting("nov-9", "Town Council", "2026-11-09"),
        meeting("nov-23", "Town Council", "2026-11-23"),
    ]}
    old = "2026-11-23T22:22:48-05:00"
    store = {
        "renamed": {"id": "renamed", "board": "Town Council", "date": "2026-11-23", "meeting": "nov-9",
                    "matched_at": old},
        "unlisted": {"id": "unlisted", "board": "Town Council", "date": "2026-11-24", "meeting": "nov-9",
                     "matched_at": old},
        "linked": {"id": "linked", "board": "Town Council", "date": "2026-11-24", "meeting": "nov-9",
                   "listing": "nov-9", "matched_at": old},
        "own": {"id": "own", "board": "Town Council", "date": "2026-11-09", "meeting": "nov-9", "matched_at": old},
        "alias": {"id": "alias", "board": "City Council", "date": "2026-11-09", "meeting": "nov-9", "matched_at": old},
    }
    stamp = NOW.isoformat(timespec="seconds")
    assert fetch_recordings.refit(store, meetings, {}, stamp) == ["renamed", "unlisted"]
    assert store["renamed"]["meeting"] == "nov-23" and store["renamed"]["matched_at"] == stamp
    assert store["unlisted"]["meeting"] is None and "matched_at" not in store["unlisted"]
    assert all(store[i]["meeting"] == "nov-9" and store[i]["matched_at"] == old for i in ("linked", "own", "alias"))
    grouped = recordings.by_meeting(store, meetings)
    assert [r["id"] for r in grouped["nov-23"]] == ["renamed"]


def test_a_transcript_matched_again_leaves_its_old_meeting_and_is_a_new_document_of_its_own(data_dir):
    """The meeting a transcribed recording sat on wrongly loses its transcript, and the summary made from it;
    the meeting it goes to has it as a new document (another hash), summarized for that meeting, not given
    the summary made with the other's title, date, and members."""
    transcript = {"file": "fake-1.txt", "sha256": "a" * 64, "bytes": 10, "words": 2, "seconds": 3600,
                  "transcribed_at": NOW.isoformat(timespec="seconds")}
    recordings.save(data_dir, {"fake-1": {**found("1", "City Council", "2026-10-27"), "meeting": "ac-3",
                                          "matched_at": "2026-10-26T22:00:00-04:00", "transcript": transcript}})
    meetings, _ = listings.read(data_dir)
    assert meetings["ac-3"]["transcripts"][0]["sha256"] == "a" * 64 and not meetings["ac-1"].get("transcripts")
    store = recordings.load(data_dir)
    assert fetch_recordings.refit(store, meetings, {}, NOW.isoformat(timespec="seconds")) == ["fake-1"]
    assert store["fake-1"]["rematched_to"] == "ac-1"
    recordings.save(data_dir, store)
    meetings, _ = listings.read(data_dir)
    assert not meetings["ac-3"].get("transcripts") and not meetings["ac-3"].get("recordings")
    doc = meetings["ac-1"]["transcripts"][0]
    assert doc["file"] == "fake-1.txt" and doc["sha256"] not in ("a" * 64, None)
    # Matched again to none: it leaves, and comes back as a new document only where it's matched again.
    store["fake-1"]["date"] = "2026-10-28"
    fetch_recordings.refit(store, meetings, {}, NOW.isoformat(timespec="seconds"))
    assert store["fake-1"]["meeting"] is None and "rematched_to" not in store["fake-1"]


def test_a_run_matches_again_a_stale_match_older_than_it_reads(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([]))
    recordings.save(data_dir, {"fake-1": {**found("1", "City Council", "2026-10-27"), "meeting": "ac-3",
                                          "found_at": "2026-10-26T20:00:00-04:00"}})
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert recordings.load(data_dir)["fake-1"]["meeting"] == "ac-1"
    assert status["rematched"] == ["fake-1"]


@pytest.mark.parametrize("times", [
    [("18:00", None), ("19:00", None)],            # start times alone: as often recorded apart
    [("18:45", "19:00"), ("19:30", "21:00")],      # a gap between them
    [("18:45", "19:30"), ("19:00", "21:00")],      # listed as overlapping
    [("10:00", "11:00"), ("19:00", "21:00")],      # morning and evening
])
def test_meetings_not_one_sitting_are_left_unmatched(times):
    meetings = {f"m{i}": meeting(f"m{i}", "City Council", "2026-11-02", start_time=start, end_time=end)
                for i, (start, end) in enumerate(times)}
    assert recordings.match({"board": "City Council", "date": "2026-11-02"}, meetings, alone=True) == (
        None, "2 meetings that day")


def test_a_run_matches_each_sources_one_recording_of_a_sitting(config, tmp_path, monkeypatch):
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(sitting_meetings()))
    one = found("one", "City Council", "2026-11-02")
    # Another source with a recording of each meeting: neither is matched.
    each = [found("a", "City Council", "2026-11-02"), found("b", "City Council", "2026-11-02")]
    # A sitting recorded in parts is still one recording.
    parts = [{**found(f"p{n}", "City Council", "2026-11-02"), "part": n} for n in (1, 2)]
    platforms = [FakePlatform([one]), FakePlatform(each), FakePlatform(parts)]
    config["recordings"]["sources"] = [{"platform": f"fake{i}", "boards": {"City Council": "1"}} for i in range(3)]
    monkeypatch.setattr(recordings, "platform", lambda name: platforms[int(name[-1])])
    status = fetch_recordings.run(config, None, tmp_path, now=datetime(2026, 11, 3, 6, 0, tzinfo=TZ), find_only=True)
    store = recordings.load(tmp_path)
    assert {k: r["meeting"] for k, r in store.items()} == {
        "fake-one": "regular", "fake-a": None, "fake-b": None, "fake-p1": "regular", "fake-p2": "regular"}
    assert len(status["unmatched"]) == 2


def test_a_run_transcribes_new_meetings_newest_first(config, data_dir, monkeypatch):
    platform = FakePlatform([
        found("1", "City Council", "2026-10-27"),
        found("2", "City Council", "2026-10-20"),      # its minutes came first
        found("3", "School Committee", "2026-10-26"),
        found("4", "Planning Board", "2026-10-21"),    # two meetings that day
        found("5", "City Council", "2026-09-01"),      # older than max_age_days
        found("6", "City Council", "2026-10-30"),      # not yet
        found("7", "City Council", "2026-10-27"),      # a second recording of a meeting
    ])
    use(monkeypatch, platform)
    calls = []
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls))
    assert platform.asked == ["2026-10-15"]
    assert calls == ["fake-1", "fake-3"]
    assert status["transcribed"] == ["fake-1", "fake-3"]
    assert status["recordings_listed"] == 5
    assert status["unmatched"] == ["Planning Board 2026-10-21 (fake-4): 2 meetings that day"]
    store = recordings.load(data_dir)
    assert set(store) == {"fake-1", "fake-2", "fake-3", "fake-4", "fake-7"}
    t = store["fake-1"]["transcript"]
    assert t["file"] == "fake-1.txt" and t["words"] == 3 and t["model"] == transcribe.MODEL
    assert (data_dir / "meetings" / "transcripts" / "fake-1.txt").read_text().startswith("[0:00:05]")
    assert (data_dir / "meetings" / "recordings" / "fake-1.ogg").exists()
    assert "transcript" not in store["fake-7"]

    # Each meeting then has its recordings and its transcript, as its documents are listed.
    meetings, _ = listings.read(data_dir)
    council = meetings["ac-1"]
    assert [r["id"] for r in council["recordings"]] == ["fake-1", "fake-7"]
    assert council["transcripts"][0]["sha256"] == t["sha256"]
    assert "transcripts" not in meetings["ac-2"]

    # A second run finds nothing new to do.
    calls.clear()
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls))
    assert calls == [] and status["recordings_new"] == 0


def test_what_doesnt_fit_the_runs_hours_waits(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27", seconds=4 * 3600),
                                   found("3", "School Committee", "2026-10-26", seconds=3600)]))
    calls = []
    status = fetch_recordings.run(config, None, data_dir, now=NOW, hours=0.5, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls), clock=lambda: 0.0)
    assert calls == ["fake-3"]
    assert status["waiting"] == ["fake-1"]


def test_a_failed_recording_is_tried_again_then_left(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))

    def failing(model, media, folder, name, user_agent):
        raise transcribe.TranscribeError("ffmpeg couldn't read the audio")

    for _ in range(3):
        status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=failing)
    recording = recordings.load(data_dir)["fake-1"]
    assert recording["tries"] == fetch_recordings.MAX_TRIES
    assert status["errors"] == []


def test_a_recording_sent_back_again_is_tried_as_if_new(config, data_dir, monkeypatch):
    # Lowell's recording of 2026-10-28: out of tries until an engine fix, then sent back by a person.
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))

    def failing(model, media, folder, name, user_agent):
        raise transcribe.TranscribeError("a one-second part")

    for _ in range(3):
        fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=failing)
    assert recordings.load(data_dir)["fake-1"]["tries"] == fetch_recordings.MAX_TRIES
    calls = []
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls), again=["fake-1"])
    assert calls == ["fake-1"] and status["sent_back"] == ["fake-1"] and status["unknown"] == []
    recording = recordings.load(data_dir)["fake-1"]
    assert "tries" not in recording and "error" not in recording and recording["transcript"]["words"] == 3


def test_a_recording_sent_back_to_redo_is_transcribed_again(config, data_dir, monkeypatch):
    # South Kingstown's of 2026-10-26: a transcript made mostly of gaps, made again.
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    calls = []
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                         transcriber=fake_transcriber(calls))
    first = recordings.load(data_dir)["fake-1"]["transcript"]
    # --again alone leaves a transcript as it is, and says so.
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls), again=["fake-1"])
    assert calls == ["fake-1"] and status["transcribed"] == [] and status["not_tried"] == ["fake-1"]
    status = fetch_recordings.run(config, None, data_dir, now=NOW.replace(hour=7), load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls), redo=["fake-1"])
    assert calls == ["fake-1", "fake-1"] and status["transcribed"] == ["fake-1"] and status["sent_back"] == ["fake-1"]
    recording = recordings.load(data_dir)["fake-1"]
    assert "redo" not in recording and recording["transcript"]["transcribed_at"] > first["transcribed_at"]


def test_a_redo_that_fails_keeps_the_transcript_it_had(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=fake_transcriber([]))
    first = recordings.load(data_dir)["fake-1"]["transcript"]

    def failing(model, media, folder, name, user_agent):
        raise transcribe.TranscribeError("the station is processing it")

    # Waiting on a find-only run, then failing until out of tries: the transcript stays, and so does its meeting's.
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True, redo=["fake-1"])
    assert recordings.load(data_dir)["fake-1"]["transcript"] == first
    for _ in range(3):
        fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=failing)
    recording = recordings.load(data_dir)["fake-1"]
    assert recording["transcript"] == first and "redo" not in recording
    assert recording["tries"] == fetch_recordings.MAX_TRIES
    meetings, _ = listings.read(data_dir)
    assert meetings["ac-1"]["transcripts"][0]["sha256"] == first["sha256"]


def test_a_recording_sent_back_that_wont_be_transcribed_is_reported(config, data_dir, monkeypatch):
    # The meeting of 2026-10-20 has its minutes, so its recording isn't transcribed, sent back or not.
    use(monkeypatch, FakePlatform([found("2", "City Council", "2026-10-20")]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber([]), again=["fake-2"])
    assert status["not_tried"] == ["fake-2"] and status["sent_back"] == []


def test_a_recording_sent_back_that_the_town_doesnt_have_is_reported(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True, again=["fake-9"])
    assert status["unknown"] == ["fake-9"] and status["sent_back"] == []
    assert "fake-9" not in recordings.load(data_dir)


def test_the_command_line_fails_for_a_recording_the_town_doesnt_have(config, data_dir, monkeypatch, capsys):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    monkeypatch.setattr(fetch_recordings, "load_config", lambda town: config)
    monkeypatch.setattr(fetch_recordings, "vendor_client", lambda *a, **k: None)
    monkeypatch.setattr("sys.argv", ["fetch_recordings", "--data", str(data_dir), "--find-only",
                                     "--again", "fake-1", "--again", "fake-9"])
    assert fetch_recordings.main() == 1
    out = capsys.readouterr().out
    assert '"sent_back": [\n    "fake-1"\n  ]' in out and "::error::No recording with these ids in gloucester: fake-9" in out


def test_a_recording_published_again_gets_its_tries_back(config, data_dir, monkeypatch):
    # South Burlington's stream of 2026-11-02: refused twice while unlisted, then published the next afternoon.
    platform = FakePlatform([{**found("1", "City Council", "2026-10-27"), "published": "2026-10-23T15:53:36Z"}])
    use(monkeypatch, platform)

    def failing(model, media, folder, name, user_agent):
        raise transcribe.TranscribeError("not readable yet")

    for _ in range(3):
        fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=failing)
    assert recordings.load(data_dir)["fake-1"]["tries"] == fetch_recordings.MAX_TRIES
    # Listed again with the same time: still left.
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert recordings.load(data_dir)["fake-1"]["tries"] == fetch_recordings.MAX_TRIES
    platform.found[0]["published"] = "2026-10-28T16:29:30Z"
    calls = []
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls))
    assert status["transcribed"] == ["fake-1"] and calls == ["fake-1"]
    recording = recordings.load(data_dir)["fake-1"]
    assert "tries" not in recording and "error" not in recording


def test_a_transcribed_recording_published_again_keeps_its_transcript(config, data_dir, monkeypatch):
    platform = FakePlatform([{**found("1", "City Council", "2026-10-27"), "published": "2026-10-28T01:00:00Z"}])
    use(monkeypatch, platform)
    calls = []
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=fake_transcriber(calls))
    platform.found[0]["published"] = "2026-10-28T09:00:00Z"
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=fake_transcriber(calls))
    assert calls == ["fake-1"] and recordings.load(data_dir)["fake-1"]["transcript"]


class FakeGemini(FakePlatform):
    """A platform that makes its own transcripts, as YouTube's by Gemini: refused (HTTP 403) while refusing."""

    def __init__(self, found):
        super().__init__(found)
        self.refusing = True

    def transcript(self, client, source, recording, storage=None, today=None):
        if self.refusing:
            recording["refused_at"] = today.isoformat()
            return None
        return "[0:00:05] Call to order.\n", {"model": "a-model"}


def test_videos_gemini_refuses_are_listed_and_the_day_kept_until_transcribed(config, data_dir, monkeypatch):
    platform = FakeGemini([found("1", "City Council", "2026-10-27")])
    use(monkeypatch, platform)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"))
    assert status["refused"] == ["fake-1"] and status["not_ready"] == [] and status["errors"] == []
    assert recordings.load(data_dir)["fake-1"]["refused_at"] == "2026-10-29"
    platform.refusing = False
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"))
    assert status["refused"] == [] and status["transcribed"] == ["fake-1"]
    assert "refused_at" not in recordings.load(data_dir)["fake-1"]


def test_find_only_transcribes_nothing(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True,
                                  load_model=lambda: pytest.fail("no model is loaded"))
    assert status["transcribed"] == [] and recordings.load(data_dir)["fake-1"]["meeting"] == "ac-1"


def test_config_checks(config):
    config["recordings"] = {"sources": [{"platform": "vimeo", "boards": {"City Council": "1"}}]}
    with pytest.raises(SystemExit, match="platform must be one of"):
        recordings.check(config)
    config["recordings"] = {"sources": [{"platform": "telvue", "boards": {}}]}
    with pytest.raises(SystemExit, match="boards must map"):
        recordings.check(config)


def test_transcript_paragraphs():
    segments = [(0.0, 4.0, "Good evening."), (4.2, 8.0, "Call the roll."), (12.0, 15.0, "Councilor Nuon."),
                (15.1, 30.0, "Present."), (80.5, 82.0, "Thank you.")]
    assert transcribe.text(segments) == ("[0:00:00] Good evening. Call the roll.\n"
                                         "[0:00:12] Councilor Nuon. Present.\n"
                                         "[0:01:20] Thank you.\n")
    assert transcribe.stamp(3723.9) == "1:02:03"


def test_transcribe_reads_a_chunk_at_a_time():
    seen = []

    class Model:
        def transcribe(self, audio, **options):
            assert options["vad_filter"] and not options["condition_on_previous_text"]
            return [SimpleNamespace(start=1.0, end=2.0, text=f" part {len(seen)} ")], None

    def read(path, start, seconds):
        seen.append(start)
        return [0.0] * 10

    out = transcribe.transcribe(Model(), "audio.ogg", length=4000, chunk=1800, read=read)
    assert seen == [0.0, 1800.0, 3600.0]
    assert out == [(1.0, 2.0, "part 1"), (1801.0, 1802.0, "part 2"), (3601.0, 3602.0, "part 3")]


def test_audio_command_sends_the_platforms_headers(tmp_path):
    cmd = transcribe.audio_command({"url": "https://x/a.m3u8", "headers": {"Referer": "https://x/"}},
                                   tmp_path / "a.ogg", "town.publick.org")
    assert cmd[cmd.index("-headers") + 1] == "Referer: https://x/\r\n"
    assert cmd[cmd.index("-i") + 1] == "https://x/a.m3u8"
    assert "libopus" in cmd


def test_a_meeting_in_parts_is_transcribed_from_every_part(config, data_dir, monkeypatch):
    parts = [{**found(f"p{n}", "City Council", "2026-10-27"), "part": n, "title": f"City Council 10-27-26 Part {n}"}
             for n in (2, 1)]
    platform = FakePlatform(parts)
    use(monkeypatch, platform)
    calls = []
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=fake_transcriber(calls))
    assert calls == ["fake-p1", "fake-p2"]
    meetings, _ = listings.read(data_dir)
    doc = meetings["ac-1"]["transcripts"][0]
    assert [p["file"] for p in doc["parts"]] == ["fake-p1.txt", "fake-p2.txt"]
    first = doc["sha256"]

    # A third part found later makes the transcript a new document, once it's transcribed too.
    platform.found.append({**found("p3", "City Council", "2026-10-27"), "part": 3})
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    meetings, _ = listings.read(data_dir)
    assert "transcripts" not in meetings["ac-1"]
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=fake_transcriber(calls))
    meetings, _ = listings.read(data_dir)
    doc = meetings["ac-1"]["transcripts"][0]
    assert len(doc["parts"]) == 3 and doc["sha256"] != first


def test_title_parts():
    assert recordings.title_part("City Council 4-13-26 Part 1") == 1
    assert recordings.title_part("Economic & Community Development Committee 10-19-26 Part 3") == 3
    assert recordings.title_part("School Committee part two") == 2
    assert recordings.title_part("Department Partners Meeting") is None


def test_hls_stream_takes_audio_only_else_the_smallest():
    master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=2250000,CODECS="avc1.4d401f,mp4a.40.2"
index-savc_2250k-v1-a1.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=300000,CODECS="avc1.4d401f,mp4a.40.2"
index-savc_300k-v1-a1.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=128000,CODECS="mp4a.40.2"
index-saac_128k_0-a1.m3u8
"""
    base = "https://cdn.example/media/1/master.m3u8"
    assert recordings.hls_stream(master, base) == "https://cdn.example/media/1/index-saac_128k_0-a1.m3u8"
    video_only = master.rsplit("#EXT-X-STREAM-INF:BANDWIDTH=128000", 1)[0]
    assert recordings.hls_stream(video_only, base) == "https://cdn.example/media/1/index-savc_300k-v1-a1.m3u8"
    assert recordings.hls_stream("#EXTM3U\n#EXTINF:6,\nseg-1.ts\n", base) == base


def test_a_board_pattern_must_be_a_regular_expression(config):
    config["recordings"] = {"sources": [{"platform": "internet_archive", "collection": "x", "boards": {"City Council": "("}}]}
    with pytest.raises(SystemExit, match="isn't a regular expression"):
        recordings.check(config)


class FakeTranscribingPlatform(FakePlatform):
    """A platform that makes its own transcripts (as YouTube's, by Gemini), or none yet."""

    def __init__(self, found, ready=True):
        super().__init__(found)
        self.ready = ready

    def media(self, client, source, recording):
        return None

    def transcript(self, client, source, recording, storage=None, today=None):
        return ("[0:00:05] Made elsewhere.\n", {"model": "gemini-x", "usage": {"requests": 1}}) if self.ready else None


def test_a_platform_that_transcribes_its_own_needs_no_whisper(config, data_dir, monkeypatch):
    use(monkeypatch, FakeTranscribingPlatform([{**found("1", "City Council", "2026-10-27"), "platform": "youtube"}]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("no Whisper"),
                                  transcriber=lambda *a: pytest.fail("no ffmpeg"))
    assert status["transcribed"] == ["fake-1"]
    t = recordings.load(data_dir)["fake-1"]["transcript"]
    # Token counts a platform gives aren't saved: the recordings file is public.
    assert t["model"] == "gemini-x" and t["words"] == 2 and "usage" not in t
    assert (data_dir / "meetings" / "transcripts" / "fake-1.txt").read_text() == "[0:00:05] Made elsewhere.\n"


def test_without_its_key_a_youtube_video_waits(config, data_dir, monkeypatch):
    use(monkeypatch, FakeTranscribingPlatform([{**found("1", "City Council", "2026-10-27"), "platform": "youtube"}],
                                              ready=False))
    for _ in range(3):
        status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("no Whisper"))
    assert status["not_ready"] == ["fake-1"]
    assert "tries" not in recordings.load(data_dir)["fake-1"]


def test_youtube_videos_linked_from_the_meetings_are_matched_through_their_listing(config, data_dir, monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-1"]["video_id"] = "council1027"
    # Two Planning Board meetings that day: a title couldn't tell them apart, the link does.
    store["ac-5"].update(video_id="pbspecial", video_start=95)
    store["ac-3"]["video_id"] = "school1026"
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    config["recordings"] = {"sources": [{"platform": "youtube", "boards": ["City Council", "Planning Board"]}]}
    recordings.check(config)
    monkeypatch.setattr(recordings, "platform", lambda name: youtube)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    kept = recordings.load(data_dir)
    assert status["unmatched"] == [] and status["errors"] == []
    assert {k: (v["meeting"], v["board"]) for k, v in kept.items()} == {
        "youtube-council1027": ("ac-1", "City Council"), "youtube-pbspecial-95": ("ac-5", "Planning Board")}
    assert kept["youtube-pbspecial-95"]["url"] == "https://www.youtube.com/watch?v=pbspecial&t=95s"


# ---- boards = "listed": each recording's board found from the meetings listed that day ----------------

def listed_meetings(*rows):
    return {m["id"]: m for m in (meeting(*row[:3], **(row[3] if len(row) > 3 else {})) for row in rows)}


@pytest.mark.parametrize("title,board", [
    ("City Council Regular Meeting - October 27, 2026", "City Council"),
    ("Beverly City Council: 10-27-2026", "City Council"),
    ("City Council Public Hearings & City Council Regular Meeting - October 27, 2026", "City Council"),
    ("School Committee: Reg. School Committee Meeting 10/27/2026", "School Committee"),
    # The fullest name the title gives.
    ("School Committee: Curriculum & Student Life/COTW Mtg 10/27/2026", "School Committee of the Whole"),
    ("ZBA 10/27/2026", "Zoning Board of Appeals"),
    # Another body's: a kind of body the board's name hasn't.
    ("City Council Finance Committee 10/27/2026", None),
    ("Joint Meeting of the City Council and School Committee 10/27/2026", None),
    # Another body's: its kind of body named by a word the board's name hasn't (Somerville's of 2026-12-07).
    ("School Building Committee Meeting - October 27, 2026", None),
    ("City Charter Council 10/27/2026", None),
    # The board's own, its kind after the town's name, a kind of meeting, a date, or the title's start.
    ("Special School Committee Meeting 10/27/2026", "School Committee"),
    ("Beverly School Committee 10/27/2026", "School Committee"),
    ("10/27/2026 School Committee", "School Committee"),
    ("Council, City: 10/27/2026", "City Council"),
    # No board listed that day, or no body at all.
    ("Conservation Commission 10/27/2026", None),
    ("Coffee with the Mayor 10/27/2026", None),
])
def test_a_listed_board_is_found_by_its_name_in_the_title(title, board):
    meetings = listed_meetings(("a", "City Council", "2026-10-27"), ("b", "School Committee", "2026-10-27"),
                               ("c", "School Committee of the Whole", "2026-10-27"),
                               ("d", "Zoning Board of Appeals", "2026-10-27"),
                               ("e", "Conservation Commission", "2026-10-27", {"status": "cancelled"}),
                               ("f", "Conservation Commission", "2026-10-28"))
    assert recordings.board_from_listings(title, "2026-10-27", meetings, "Beverly") == board


@pytest.mark.parametrize("title, board, town", [
    ("SK Board of Health 10/27/2026", "Board of Health", "South Kingstown"),        # the town's initials
    ("Veteran's Council 10/27/2026", "Veterans Council", "Beverly"),                # a possessive's "s"
    ("Inland Wetlands & Watercourses Commission", "Inland Wetlands Commission", "Hamden"),  # a word joined on
    ("Traffic and Parking Commission 10/27/2026", "Traffic Commission", "Beverly"),
    ("Health Department: Board of Health 10/27/2026", "Board of Health", "Beverly"),  # its kind first
])
def test_a_boards_kind_is_its_own_after_the_towns_initials_a_possessive_a_joined_word_or_before_its_name(
        title, board, town):
    meetings = listed_meetings(("a", board, "2026-10-27"))
    assert recordings.board_from_listings(title, "2026-10-27", meetings, town) == board


def test_a_board_whose_name_comes_in_another_order_is_its_own():
    meetings = listed_meetings(("a", "Committee on Finance", "2026-10-27"))
    assert recordings.board_from_listings("Finance Committee 10/27/2026", "2026-10-27", meetings, "Beverly") == (
        "Committee on Finance")


def test_a_listed_board_named_with_the_town_and_another_places_board():
    meetings = listed_meetings(("a", "Derry School Board", "2026-10-27"), ("b", "Planning Commission", "2026-10-27"))
    # The board's name has the town's; its recording's title doesn't.
    assert recordings.board_from_listings("School board meeting and Public Hearing: 10/27/2026", "2026-10-27",
                                          meetings, "Derry") == "Derry School Board"
    assert recordings.board_from_listings("Derry Planning Commission - 10/27/2026", "2026-10-27", meetings,
                                          "Derry") == "Planning Commission"
    # A regional station's recording of another town's board that met the same day.
    for title in ("South Derry Planning Commission - 10/27/2026", "Avon Planning Commission Meeting - 10/27/26",
                  "Chittenden County Regional Planning Commission - 10/27/2026"):
        assert recordings.board_from_listings(title, "2026-10-27", meetings, "Derry") is None, title
    # Dates and the kind of meeting before the board's name are no other place.
    assert recordings.board_from_listings("Tuesday, October 27th 2026 Regular Planning Commission", "2026-10-27",
                                          meetings, "Derry") == "Planning Commission"
    assert recordings.board_from_listings("October 27, 2026, 7pm: Derry Planning Commission Meeting", "2026-10-27",
                                          meetings, "Derry") == "Planning Commission"


def test_a_town_of_two_words_before_its_board():
    meetings = listed_meetings(("a", "Town Council", "2026-10-22"), ("b", "Development Review Board", "2026-10-22"))
    for title in ("October 22, 2026 SK Town Council", "South Kingstown Town Council 10/22/2026",
                  "Town of South Kingstown | Town Council 10/22/2026"):
        assert recordings.board_from_listings(title, "2026-10-22", meetings, "South Kingstown") == "Town Council", title
    # Part of its name is another town's.
    assert recordings.board_from_listings("Kingstown Development Review Board - 10/22/2026", "2026-10-22", meetings,
                                          "South Kingstown") is None


def test_a_town_name_with_the_or_of_before_its_board():
    meetings = listed_meetings(("a", "Select Board", "2026-10-22"), ("b", "Planning Board", "2026-10-22"))
    for title in ("Manchester-by-the-Sea Select Board 10/22/2026", "Manchester by the Sea Select Board Meeting",
                  "MBTS Select Board 10/22/2026", "October 22, 2026 Select Board"):
        assert recordings.board_from_listings(title, "2026-10-22", meetings, "Manchester-by-the-Sea") == \
            "Select Board", title
    # Part of its name, or another town's, is not its own.
    for title in ("Manchester Select Board 10/22/2026", "Gloucester Select Board 10/22/2026"):
        assert recordings.board_from_listings(title, "2026-10-22", meetings, "Manchester-by-the-Sea") is None, title
    # "Isle of Y", "Town of X", "X-on-Y" (Isle of Palms, South Carolina; Hastings-on-Hudson, New York).
    for town, title in (("Isle of Palms", "Isle of Palms Select Board 10/22/2026"),
                        ("Isle of Palms", "Town of Isle of Palms | Select Board 10/22/2026"),
                        ("Essex", "Town of Essex Select Board 10/22/2026"),
                        ("Hastings-on-Hudson", "Hastings-on-Hudson Select Board 10/22/2026")):
        assert recordings.board_from_listings(title, "2026-10-22", meetings, town) == "Select Board", title
    assert recordings.board_from_listings("Sullivan's Island Select Board 10/22/2026", "2026-10-22", meetings,
                                          "Isle of Palms") is None


def test_a_committee_listed_under_its_boards_name_is_titled_by_its_own():
    meetings = listed_meetings(
        ("a", "Board of Public Education", "2026-10-27"),
        ("b", "Board of Public Education Finance, Personnel and Operations Committee", "2026-10-26"),
        ("c", "City Council Finance Committee", "2026-10-26"), ("d", "City Council", "2026-10-20"))
    assert recordings.board_from_listings("October 26, 2026 Finance, Personnel, and Operations Committee Meeting",
                                          "2026-10-26", meetings, "Portland") == \
        "Board of Public Education Finance, Personnel and Operations Committee"
    assert recordings.board_from_listings("October 27, 2026 Board of Public Education Business Meeting",
                                          "2026-10-27", meetings, "Portland") == "Board of Public Education"
    # Two committees by the same short name the same day: neither.
    meetings["e"] = meeting("e", "Board of Public Education Finance Committee", "2026-10-26")
    assert recordings.board_from_listings("Finance Committee Meeting 10/26/2026", "2026-10-26", meetings,
                                          "Portland") is None


def test_a_listed_board_by_another_of_its_names():
    meetings = listed_meetings(("a", "Board of Mayor and Aldermen", "2026-10-27", {"body_names": ["BMA"]}))
    assert recordings.board_from_listings("BMA Meeting 10/27/2026", "2026-10-27", meetings) == \
        "Board of Mayor and Aldermen"


def test_a_joint_body_listed_as_one():
    meetings = listed_meetings(("a", "Joint Planning Commission and Development Review Board", "2026-10-27"),
                               ("b", "Planning Commission", "2026-10-27"))
    assert recordings.board_from_listings("Winooski Planning Commission and Development Review Board - 10/27/2026",
                                          "2026-10-27", meetings, "Winooski") == \
        "Joint Planning Commission and Development Review Board"


def test_two_boards_named_equally_are_left_unmatched():
    meetings = listed_meetings(("a", "Planning Board", "2026-10-27"), ("b", "Planning Commission", "2026-10-27"))
    assert recordings.board_from_listings("Planning Board and Commission 10/27/2026", "2026-10-27", meetings) is None


def gloucester_committees(day):
    return listed_meetings(("a", "City Council", day), ("b", "City Council Budget & Finance Committee", day),
                           ("c", "City Council Ordinances & Administration Committee", day),
                           ("d", "City Council Planning & Development Committee", day), ("e", "Planning Board", day),
                           ("f", "Historical Commission", day))


@pytest.mark.parametrize("title,board", [
    # 1623 Studios' titles of the City Council's committees: no "Committee", and a plural.
    ("Gloucester Budget & Finance Meeting | March 19, 2026", "City Council Budget & Finance Committee"),
    ("Gloucester Special Budget & Finance Meeting | March 19, 2026", "City Council Budget & Finance Committee"),
    ("Gloucester Planning & Development Meeting | March 19, 2026", "City Council Planning & Development Committee"),
    ("Gloucester Ordinances and Administrations Meeting | March 19, 2026",
     "City Council Ordinances & Administration Committee"),
    ("Gloucester Ordinance & Administration Meeting | March 19, 2026",
     "City Council Ordinances & Administration Committee"),
    # The boards named in full, as before.
    ("Gloucester Planning Board Meeting | March 19, 2026", "Planning Board"),
    ("Gloucester City Council Meeting | March 19, 2026", "City Council"),
    # A title that says more than a board's name without its kind names no board: not "Planning" for the
    # Planning & Development Committee, nor a lecture for the Historical Commission.
    ("Gloucester Planning Meeting | March 19, 2026", "Planning Board"),
    ("Gloucester Historical Society Lecture | March 19, 2026", None),
    ("Gloucester Budget Meeting | March 19, 2026", None),
    # A title naming a kind of body is matched by full names only.
    ("Gloucester Board of Finance Meeting | March 19, 2026", None),
])
def test_a_committee_titled_without_its_kind(title, board):
    assert recordings.board_from_listings(title, "2026-03-19", gloucester_committees("2026-03-19"), "Gloucester") == board


def test_a_planning_board_title_never_matches_a_planning_committee():
    meetings = listed_meetings(("a", "City Council Planning & Development Committee", "2026-03-19"))
    for title in ("Gloucester Planning Board Meeting | March 19, 2026", "Gloucester Planning Meeting | March 19, 2026",
                  "Gloucester Development Meeting | March 19, 2026"):
        assert recordings.board_from_listings(title, "2026-03-19", meetings, "Gloucester") is None, title


def test_two_boards_named_equally_without_their_kind_are_left_unmatched():
    meetings = listed_meetings(("a", "Finance Committee", "2026-10-27"), ("b", "Finance Commission", "2026-10-27"))
    assert recordings.board_from_listings("Finance Meeting 10/27/2026", "2026-10-27", meetings) is None
    del meetings["b"]
    assert recordings.board_from_listings("Finance Meeting 10/27/2026", "2026-10-27", meetings) == "Finance Committee"


def test_a_name_left_without_its_kind_keeps_a_word_of_its_own():
    """A board whose name, without its kind, is only words any title has ("Town Board", "Special Committee")
    doesn't take every title that names no board."""
    meetings = listed_meetings(("a", "Town Board", "2026-11-16"), ("b", "City Council Special Committee", "2026-11-16"))
    for title in ("Essex Fall Town Meeting", "Essex Special Meeting", "Essex Public Hearing"):
        assert recordings.board_from_listings(title, "2026-11-16", meetings, "Essex") is None, title


def test_a_board_word_the_towns_name_has_in_the_plural_stays_the_boards():
    meetings = listed_meetings(("a", "Lake Advisory Committee", "2026-11-16"), ("b", "Advisory Committee", "2026-11-16"))
    assert recordings.board_from_listings("Advisory Committee Meeting", "2026-11-16", meetings, "Twin Lakes") == \
        "Advisory Committee"


def test_town_meeting_by_its_session():
    meetings = listed_meetings(("a", "Town Meeting", "2026-11-16"), ("b", "Select Board", "2026-11-16"))
    for title in ("Manchester-By-The-Sea Special Fall Town Meeting | November 16, 2026",
                  "Manchester-by-the-Sea Annual Spring Town Meeting 11/16/2026", "November 16, 2026 Special Town Meeting"):
        assert recordings.board_from_listings(title, "2026-11-16", meetings, "Manchester-by-the-Sea") == \
            "Town Meeting", title
    assert recordings.board_from_listings("Rockport Fall Town Meeting | November 16, 2026", "2026-11-16", meetings,
                                          "Manchester-by-the-Sea") is None


@pytest.mark.parametrize("title,named", [
    ("Essex Fall Town Meeting | November 16, 2026", True),
    ("🚨LIVE🚨 - Essex Fall Town Meeting (Monday, Nov 16, 2026)", True),
    ("Town of Essex Annual Spring Town Meeting 5/4/2026", True),
    ("Essex Special Town Meeting", True),
    # A sitting of a session held over several nights, or posted in parts.
    ("Essex Annual Town Meeting Night 2 | May 5, 2026", True),
    ("Essex Annual Town Meeting - Session 2", True),
    ("Essex Fall Town Meeting Part 1 | November 16, 2026", True),
    ("Essex Adjourned Annual Town Meeting", True),
    ("Essex Fall Town Meeting Live Stream", True),
    ("Essex Special Town Meeting Public Hearing", False),
    # Another town's, on a station that carries several; an event about it; another kind of body.
    ("Rockport Fall Town Meeting | September 14, 2026", False),
    ("Essex Town Meeting Public Forum | April 7, 2026", False),
    ("Essex Town Meeting Warrant Committee | April 7, 2026", False),
    ("Essex Board of Selectmen Meeting | November 2, 2026", False),
])
def test_a_title_naming_the_towns_town_meeting(title, named):
    assert recordings.town_meeting_title(title, "Essex") is named


def test_a_source_reading_listed_boards_matches_each_recording_by_title(config, data_dir, monkeypatch):
    def item(id_, title, date):
        return {**found(id_, recordings.LISTED, date), "title": title}
    config["recordings"] = {"sources": [{"platform": "internet_archive", "collection": "x", "boards": "listed"}]}
    recordings.check(config)
    use(monkeypatch, FakePlatform([
        item("1", "City Council Meeting - October 27, 2026", "2026-10-27"),
        item("2", "School Committee 10/26/2026", "2026-10-26"),
        item("3", "Planning Board 10/21/2026", "2026-10-21"),         # two that day: kept, not matched
        item("4", "Historic Commission 10/27/2026", "2026-10-27"),    # not listed: named in the status only
        item("5", "Coffee with the Mayor 10/27/2026", "2026-10-27"),  # not a meeting: nothing
    ]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    kept = recordings.load(data_dir)
    assert {k: (v["board"], v["meeting"]) for k, v in kept.items()} == {
        "fake-1": ("City Council", "ac-1"), "fake-2": ("School Committee", "ac-3"), "fake-3": ("Planning Board", None)}
    assert sorted(status["unmatched"]) == [
        "Historic Commission 10/27/2026 (fake-4): no board listed that day is named in its title",
        "Planning Board 2026-10-21 (fake-3): 2 meetings that day"]


def test_a_title_with_words_of_a_board_listed_that_day_is_reported_though_it_names_no_body(config, data_dir,
                                                                                            monkeypatch):
    """A committee titled by a name it no longer has ("Labor, Workforce & Economic Development", listed as the
    "Committee on Labor and Economic Development") names no kind of body, but has two words of the name of a board
    listed that day: reported, for a person to see, not matched. A channel's other programs aren't reported."""
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["dr-1"] = meeting("dr-1", "City Council Committee on Labor and Economic Development", "2026-10-15")
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    config["recordings"] = {"sources": [{"platform": "internet_archive", "collection": "x", "boards": "listed"}]}
    use(monkeypatch, FakePlatform([
        {**found("1", recordings.LISTED, "2026-10-15"), "title": "Labor, Workforce & Economic Development on October 15, 2026"},
        {**found("2", recordings.LISTED, "2026-10-15"), "title": "Economic Outlook with the Mayor 10/15/2026"},
        {**found("3", recordings.LISTED, "2026-10-15"), "title": "Labor Day Parade 10/15/2026"},
    ]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert recordings.load(data_dir) == {}
    assert status["unmatched"] == [
        "Labor, Workforce & Economic Development on October 15, 2026 (fake-1): no board listed that day is named in "
        "its title; it has words of the City Council Committee on Labor and Economic Development's name"]


def test_near_a_listed_board_needs_two_words_of_its_own_name():
    meetings = listed_meetings(("a", "School Committee", "2026-10-15"), ("b", "Brockton High School Building Committee",
                                                                          "2026-10-16"),
                               ("c", "Budget Review Committee", "2026-10-15"),
                               ("d", "Budget Review Committee", "2026-10-17", {"status": "cancelled"}))
    near = recordings.near_a_listed_board
    # One word, or the town's name, or a kind of body, isn't enough.
    assert near("Brockton High School Football vs New Bedford 10-15-26", "2026-10-15", meetings, "Brockton") is None
    # Two words, but a program that says more than the board's name.
    assert near("Brockton High School Football vs New Bedford 10-16-26", "2026-10-16", meetings, "Brockton") is None
    # Numbers and single letters ("Mayor's") aren't a name's words.
    other = listed_meetings(("r", "Route 15 Corridor Committee", "2026-10-15"),
                            ("m", "Mayor's Commission on the Arts", "2026-10-15"))
    assert near("Corridor Cleanup 10/15/2026", "2026-10-15", other) is None
    assert near("Children's Art Festival 10/15/2026", "2026-10-15", other) is None
    assert near("GOV Budget Review June 11 2026", "2026-10-15", meetings) == "Budget Review Committee"
    # Not on another day, nor a cancelled meeting's.
    assert near("GOV Budget Review June 11 2026", "2026-10-16", meetings) is None
    assert near("GOV Budget Review June 11 2026", "2026-10-17", meetings) is None


def test_boards_must_be_patterns_or_listed(config):
    config["recordings"] = {"sources": [{"platform": "internet_archive", "collection": "x", "boards": "all"}]}
    with pytest.raises(SystemExit, match="or be 'listed'"):
        recordings.check(config)


def test_the_main_boards_meetings_are_transcribed_first(config, data_dir, monkeypatch):
    calls = []
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27"), found("2", "Licensing Board", "2026-10-28"),
                                   found("3", "School Committee", "2026-10-26")]))
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-8"] = meeting("ac-8", "Licensing Board", "2026-10-28")
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=fake_transcriber(calls))
    # The council's and the school committee's, newest first, before the newer Licensing Board's.
    assert calls == ["fake-1", "fake-3", "fake-2"]


def test_youtube_videos_linked_from_every_boards_meetings(config, data_dir, monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-1"]["video_id"] = "council1027"
    store["ac-3"]["video_id"] = "school1026"
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    config["recordings"] = {"sources": [{"platform": "youtube", "boards": "listed"}]}
    recordings.check(config)
    monkeypatch.setattr(recordings, "platform", lambda name: youtube)
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert {k: (v["meeting"], v["board"]) for k, v in recordings.load(data_dir).items()} == {
        "youtube-council1027": ("ac-1", "City Council"), "youtube-school1026": ("ac-3", "School Committee")}


@pytest.mark.parametrize("title,board", [
    # Springfield's channel titles the City Council's committees under the council's name, and the city lists
    # them by their own.
    ("Springfield City Council | Public Safety Committee 11/17/26", "Public Safety Committee"),
    ("Springfield City Council┃ Public Safety 11/17/26", "Public Safety Committee"),
    ("Springfield City Council | Audit Subcommittee 11/17/26", "Audit Subcommittee"),
    # A joint meeting's title names two bodies: neither alone.
    ("Springfield City Council and Public Safety Committee 11/17/26", None),
    ("Springfield City Council & Public Safety Committee 11/17/26", None),
    ("Springfield City Council with the Audit Subcommittee 11/17/26", None),
    # A date written with slashes right after the council's name.
    ("Springfield City Council 11/17/26 Public Safety Committee", "Public Safety Committee"),
    # Another place's council comes first: not the town's.
    ("Chicopee City Council | Public Safety Committee 11/17/26", None),
    # What follows the council's name must name a board listed that day.
    ("Springfield City Council | Ordinance Committee 11/17/26", None),
])
def test_a_committee_titled_under_its_council(title, board):
    meetings = listed_meetings(("a", "City Council", "2026-11-16"), ("b", "Public Safety Committee", "2026-11-17"),
                               ("c", "Audit Subcommittee", "2026-11-17"), ("d", "Ordinance Committee", "2026-11-18"))
    assert recordings.board_from_listings(title, "2026-11-17", meetings, "Springfield") == board


def test_a_council_meeting_title_naming_a_committee_is_the_councils():
    """What follows another body's name is read only when the whole title names no board listed that day,
    and not when it starts with the kind of meeting: the title is then that body's own meeting."""
    meetings = listed_meetings(("a", "City Council", "2026-11-16"), ("b", "Finance Committee", "2026-11-16"))
    assert recordings.board_from_listings("Springfield City Council 11/16/2026 Public Speak Out & Regular Meeting",
                                          "2026-11-16", meetings, "Springfield") == "City Council"
    for title in ("City Council Meeting: Finance Committee Report 11/16/26",
                  "City Council 11-16-26 Special Meeting - Finance Committee Budget",
                  "City Council November 16, 2026 Regular Meeting - Finance Committee Report",
                  "City Council - Monday Special Meeting: Finance Committee Report 11-16-26",
                  # The council meets that day: a title naming it and a committee is its meeting's.
                  "City Council | Finance Committee Report and Votes 11/16/26"):
        assert recordings.board_from_listings(title, "2026-11-16", meetings, "Springfield") is None, title
    # A committee whose title names it bare, on a day the council meets too, is taken for the council's: as before.
    assert recordings.board_from_listings("Springfield City Council | Finance 11/16/26", "2026-11-16", meetings,
                                          "Springfield") == "City Council"


def test_only_a_councils_committees_are_read_past_its_name():
    """Not another body's name ("School Committee | Finance Subcommittee" isn't the council's Finance
    Subcommittee), nor a joint meeting's."""
    meetings = listed_meetings(("a", "Finance Subcommittee", "2026-11-17"), ("b", "School Committee", "2026-11-10"),
                               ("c", "Planning Board", "2026-11-10"), ("d", "Conservation Commission", "2026-11-17"),
                               ("e", "City Council", "2026-11-10"))
    for title in ("Springfield School Committee | Finance Subcommittee 11/17/26",
                  "Planning Board | Conservation Commission Joint Site Walk 11/17/26",
                  "City Council | Conservation Commission Joint Site Walk 11/17/26"):
        assert recordings.board_from_listings(title, "2026-11-17", meetings, "Springfield") is None, title


def test_a_stream_renamed_once_it_ran_is_matched_again(config, data_dir, monkeypatch):
    """A live stream scheduled under the last meeting's title, and renamed for its own once it ran, goes to
    the meeting its title now gives, with its transcript; one matched through its listing stays."""
    stale = {**found("1", "School Committee", "2026-10-26"), "title": "School Committee 10/26/2026"}
    use(monkeypatch, FakePlatform([stale]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    store = recordings.load(data_dir)
    assert store["fake-1"]["meeting"] == "ac-3"
    store["fake-1"]["transcript"] = {"file": "fake-1.txt", "sha256": "x", "bytes": 10, "words": 2, "seconds": 3600,
                                     "transcribed_at": NOW.isoformat(timespec="seconds")}
    recordings.save(data_dir, store)
    use(monkeypatch, FakePlatform([{**stale, "board": "City Council", "date": "2026-10-27",
                                    "title": "City Council 10/27/2026"}]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    recording = recordings.load(data_dir)["fake-1"]
    assert recording["meeting"] == "ac-1" and recording["transcript"]["sha256"] == "x"
    assert status["recordings_matched"] == 1
    # Its transcript is a new document of the meeting it went to, summarized for it.
    assert recording["rematched_to"] == "ac-1"
    assert recordings.transcript_doc([recording])["sha256"] != "x"
    # Its transcript file is the same file, by which a reader finds it in the town's archive.
    assert recordings.transcript_doc([recording])["transcript_sha256"] == "x"


def test_a_recording_matched_through_its_listing_stays_matched(config, data_dir, monkeypatch):
    linked = {**found("1", "City Council", "2026-10-27"), "listing": "ac-3"}
    use(monkeypatch, FakePlatform([linked]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert recordings.load(data_dir)["fake-1"]["meeting"] == "ac-3"


def test_a_meeting_waiting_on_one_recording_is_transcribed_from_another_ready(config, data_dir, monkeypatch):
    """A stream scheduled and never used (deleted before it ran) waits for ever; the meeting's upload, found
    after it, is transcribed instead."""
    stream = {**found("1", "City Council", "2026-10-27", seconds=None), "platform": "youtube"}
    upload = {**found("2", "City Council", "2026-10-27"), "platform": "youtube"}

    class Platform(FakeTranscribingPlatform):
        def transcript(self, client, source, recording, storage=None, today=None):
            return None if recording["id"] == "fake-1" else ("[0:00:05] Said.\n", {"model": "gemini-x"})

    use(monkeypatch, Platform([stream]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("no Whisper"))
    assert status["not_ready"] == ["fake-1"]
    assert recordings.load(data_dir)["fake-1"]["not_ready_since"] == NOW.isoformat(timespec="seconds")
    use(monkeypatch, Platform([stream, upload]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("no Whisper"))
    assert status["transcribed"] == ["fake-2"] and status["not_ready"] == []
    store = recordings.load(data_dir)
    assert "not_ready_since" not in store["fake-2"]
    # Once transcribed from the upload, the meeting keeps it, whatever comes of the stream.
    assert recordings.chosen([store["fake-1"], store["fake-2"]]) == [store["fake-2"]]


def test_a_recording_waiting_on_its_transcriber_keeps_its_place(config, data_dir, monkeypatch):
    """One whose platform has its audio (a length), but whose transcriber is unavailable for now (Gemini's
    day used up), isn't marked: a clip found later isn't chosen over it. Once a marked stream has a length,
    its mark goes."""
    use(monkeypatch, FakeTranscribingPlatform([{**found("1", "City Council", "2026-10-27"), "platform": "youtube"}],
                                              ready=False))
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("no Whisper"))
    assert "not_ready_since" not in recordings.load(data_dir)["fake-1"]
    stream = {**found("2", "School Committee", "2026-10-26", seconds=None), "platform": "youtube"}
    use(monkeypatch, FakeTranscribingPlatform([stream], ready=False))
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("no Whisper"))
    assert "not_ready_since" in recordings.load(data_dir)["fake-2"]
    use(monkeypatch, FakeTranscribingPlatform([{**stream, "seconds": 3600}], ready=False))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert "not_ready_since" not in recordings.load(data_dir)["fake-2"]


def test_a_match_whose_board_no_longer_reads_is_kept(config, data_dir, monkeypatch):
    """A recording matched to a meeting through a name its listing has since dropped (body_names), on the
    same day, keeps its match: it's matched again only where its title gives another day, or another meeting."""
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    use(monkeypatch, FakePlatform([found("1", "Town Council", "2026-10-27")]))
    fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert recordings.load(data_dir)["fake-1"]["meeting"] == "ac-1"


def test_a_meeting_keeps_its_transcript_when_another_is_matched_to_it():
    own = {"id": "youtube-2", "platform": "youtube", "found_at": "2026-10-28T06:00", "matched_at": "2026-10-28T06:00",
           "source": 1, "transcript": {"sha256": "b"}}
    moved = {"id": "youtube-1", "platform": "youtube", "found_at": "2026-10-20T06:00", "matched_at": "2026-10-29T06:00",
             "source": 1, "transcript": {"sha256": "a"}}
    assert recordings.chosen([moved, own]) == [own]


def test_parts_of_a_source_with_a_part_never_ready_come_after_a_whole_recording():
    part1 = {"id": "youtube-1", "platform": "youtube", "found_at": "2026-10-27T06:00", "source": 1, "part": 1,
             "not_ready_since": "2026-10-27T06:00"}
    part2 = {"id": "youtube-2", "platform": "youtube", "found_at": "2026-10-27T06:00", "source": 1, "part": 2}
    whole = {"id": "youtube-3", "platform": "youtube", "found_at": "2026-10-28T06:00", "source": 2}
    assert recordings.chosen([part1, part2, whole]) == [whole]


# ---- A video its listing links now, read by the recordings run ----------------------------------------------

NASHUA_API = "https://nashuanh.api.civicclerk.com/v1"
# The night of Nashua's Planning Board of 2026-12-03: its listings of the three days before, and that day's.
LINKED_NOW = datetime(2026, 12, 4, 0, 23, tzinfo=TZ)
LINKED_URL = civicclerk.events_url(NASHUA_API, datetime(2026, 12, 1).date(), datetime(2026, 12, 5).date(), linked=True)


class FakeCivicClerk:
    """Serves Nashua's events of 2026-12-01 to 12-04 that link their recording (as the API filtered them), or
    fails as told."""

    def __init__(self, error=None):
        self.urls, self.error = [], error

    def get(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        assert url == LINKED_URL
        data = json.loads((FIXTURES / "civicclerk_linked_events.json").read_text(encoding="utf-8"))
        return SimpleNamespace(json=lambda: data)


def civicclerk_listing(id_, body, date, **extra):
    return {**meeting(f"civicclerk-{id_}", body, date), "source": "civicclerk", **extra}


@pytest.fixture
def nashua(config, tmp_path, monkeypatch):
    """A town whose CivicClerk portal links each meeting's video, and whose recordings are those videos. Its
    meetings as the daily run saved them, before the portal linked the videos of the 1st to the 3rd."""
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for table in ("ical_meetings", "schedule_meetings"):
        config.pop(table, None)
    config["meetings"] = {"civicclerk": {"api_url": NASHUA_API, "portal_url": "https://nashuanh.portal.civicclerk.com",
                                         "since": "2026-01-01"}}
    config["recordings"] = {"sources": [{"platform": "youtube", "boards": "listed"}]}
    recordings.check(config)
    monkeypatch.setattr(recordings, "platform", lambda name: youtube)
    store = {m["id"]: m for m in [
        civicclerk_listing("7506", "Committee on Infrastructure", "2026-12-01", start_time="19:00"),
        civicclerk_listing("4630", "Finance Committee", "2026-12-02", start_time="19:00"),
        civicclerk_listing("7511", "Planning Board", "2026-12-03", start_time="19:00"),
        # Linked already: kept as saved.
        civicclerk_listing("7512", "Homeless Services Gap Analysis Committee", "2026-12-03", video_id="saved"),
        # Not linked (yet).
        civicclerk_listing("7500", "Board of Assessors", "2026-12-03", start_time="09:00"),
    ]}
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    return tmp_path


def test_civicclerk_events_that_link_a_recording_are_asked_for_by_the_api():
    assert LINKED_URL == (f"{NASHUA_API}/Events?$filter=startDateTime%20ge%202026-12-01%20and%20startDateTime%20lt"
                          "%202026-12-05%20and%20externalMediaUrl%20ne%20null%20and%20externalMediaUrl%20ne%20%27%27"
                          "&$orderby=startDateTime%20desc")
    assert civicclerk.events_url(NASHUA_API, datetime(2026, 12, 1).date()) == (
        f"{NASHUA_API}/Events?$filter=startDateTime%20ge%202026-12-01&$orderby=startDateTime")


def test_a_video_its_listing_links_now_is_matched_before_the_daily_run_saves_it(config, nashua):
    saved = (nashua / "meetings" / "meetings.json").read_text()
    client = FakeCivicClerk()
    status = fetch_recordings.run(config, client, nashua, now=LINKED_NOW, find_only=True)
    # One request: the portal's linked events of the last three days.
    assert client.urls == [LINKED_URL]
    assert status["videos_linked"] == 3 and status["errors"] == []
    kept = recordings.load(nashua)
    assert {k: v["meeting"] for k, v in kept.items()} == {
        "youtube-T0wJJCwzNfc": "civicclerk-7506", "youtube-mxJ8t41aNDk": "civicclerk-4630",
        "youtube-8h6NzPhVbEU": "civicclerk-7511", "youtube-saved": "civicclerk-7512"}
    # Read for the run, not saved: the daily run records them with the rest of each listing.
    assert (nashua / "meetings" / "meetings.json").read_text() == saved


def test_a_portal_that_fails_leaves_the_links_as_saved(config, nashua):
    from pipeline.http import FetchError
    client = FakeCivicClerk(error=FetchError("HTTP 503", 503))
    status = fetch_recordings.run(config, client, nashua, now=LINKED_NOW, find_only=True)
    assert status["videos_linked"] == 0 and status["errors"] == ["CivicClerk video links: HTTP 503"]
    assert set(recordings.load(nashua)) == {"youtube-saved"}


def test_links_are_read_only_for_a_town_whose_recordings_are_its_linked_videos(config, nashua, monkeypatch):
    # Its videos listed from the station's channel instead: the portal isn't asked.
    config["recordings"]["sources"] = [{"platform": "youtube", "channel": "UC" + "x" * 22, "boards": "listed"}]
    assert not fetch_recordings.reads_links(config)
    monkeypatch.setattr(fetch_recordings, "video_links", lambda *a: pytest.fail("the portal isn't asked"))
    feed = b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    client = SimpleNamespace(get=lambda url: FakeResponse(feed))
    status = fetch_recordings.run(config, client, nashua, now=LINKED_NOW, find_only=True)
    assert status["videos_linked"] == 0


def test_a_calendar_that_cant_read_links_alone_makes_no_request(config):
    # Gloucester's calendars (a CivicPlus feed and Agenda Center) read links only with the rest of each listing.
    links, errors = fetch_meetings.video_links(config, SimpleNamespace(get=lambda url: pytest.fail(url)),
                                               LINKED_NOW.date())
    assert links == {} and errors == []


def test_no_request_where_every_recent_meeting_has_its_video(config, nashua):
    store = json.loads((nashua / "meetings" / "meetings.json").read_text())
    for m in store.values():
        m["video_id"] = m.get("video_id") or f"v{m['id']}"
    (nashua / "meetings" / "meetings.json").write_text(json.dumps(store))
    client = FakeCivicClerk()
    status = fetch_recordings.run(config, client, nashua, now=LINKED_NOW, find_only=True)
    assert client.urls == [] and status["videos_linked"] == 0


def test_a_listing_put_together_under_another_record_is_left(config, nashua):
    # The Planning Board's CivicClerk listing put together under an Agenda Center listing of the same meeting,
    # whose record the meeting is: the daily run's link to it wouldn't reach the meeting either.
    store = json.loads((nashua / "meetings" / "meetings.json").read_text())
    store["ac-1"] = meeting("ac-1", "Planning Board", "2026-12-03", first_seen="2026-11-01T00:00:00-05:00")
    store["civicclerk-7511"]["first_seen"] = "2026-11-02T00:00:00-05:00"
    (nashua / "meetings" / "meetings.json").write_text(json.dumps(store))
    meetings, moved = listings.read(nashua)
    assert moved.get("civicclerk-7511") == "ac-1"
    status = fetch_recordings.run(config, FakeCivicClerk(), nashua, now=LINKED_NOW, find_only=True)
    assert status["videos_linked"] == 2 and "youtube-8h6NzPhVbEU" not in recordings.load(nashua)


def test_a_zoom_share_its_listing_links_now_is_given_to_its_meeting(config, nashua):
    """A portal linking its meetings' Zoom recordings (Hamden's): the recordings run reads them as it reads
    videos, for a Zoom source taking the shares the listings link."""
    share = "https://hamden.zoom.us/rec/share/abc.def?pwd=TOKEN"
    data = {"value": [{"id": 7500, "eventName": "Board of Assessors", "startDateTime": "2026-12-03T14:00:00Z",
                       "categoryName": "Board of Assessors", "publishedFiles": [], "externalMediaUrl": share}]}
    client = SimpleNamespace(get=lambda url: SimpleNamespace(json=lambda: data))
    config["recordings"] = {"sources": [{"platform": "zoom", "boards": "listed"}]}
    assert fetch_recordings.reads_links(config)
    links, errors = fetch_meetings.video_links(config, client, LINKED_NOW.date())
    assert links == {"civicclerk-7500": {"zoom_url": share}} and errors == []
    meetings = json.loads((nashua / "meetings" / "meetings.json").read_text())
    given, errors = fetch_recordings.fresh_links(config, client, meetings, {}, LINKED_NOW.date())
    assert given == 1 and meetings["civicclerk-7500"]["zoom_url"] == share


def test_a_video_several_listings_link_stays_where_it_was_matched(config, nashua):
    """youtube.linked() gives a video once per meeting linking it: it isn't moved from one to the other each run."""
    store = json.loads((nashua / "meetings" / "meetings.json").read_text())
    store["civicclerk-7511"]["video_id"] = store["civicclerk-7500"]["video_id"] = "shared"
    store["civicclerk-7500"]["date"] = "2026-12-03"
    (nashua / "meetings" / "meetings.json").write_text(json.dumps(store))
    first = None
    for _ in range(3):
        fetch_recordings.run(config, FakeCivicClerk(), nashua, now=LINKED_NOW, find_only=True)
        saved = recordings.load(nashua)["youtube-shared"]
        first = first or (saved["meeting"], saved["matched_at"])
        assert (saved["meeting"], saved["matched_at"]) == first and "rematched_to" not in saved


class FakeGeminiAgenda(FakeGemini):
    """A platform whose transcriber is given the meeting's agenda (AGENDA), as YouTube's Gemini is."""
    AGENDA = True

    def __init__(self, found):
        super().__init__(found)
        self.refusing = False
        self.agendas = []

    def transcript(self, client, source, recording, storage=None, today=None, agenda=""):
        self.agendas.append(agenda)
        return super().transcript(client, source, recording, storage, today)


def test_a_transcriber_that_spells_the_agenda_is_given_its_meetings_agenda(config, data_dir, monkeypatch):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-1"]["agendas"] = [{"id": "a", "sha256": "a1", "file": "a.pdf"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    (data_dir / "summaries").mkdir()
    (data_dir / "summaries" / "a1.json").write_text(json.dumps({"plain_text": "1. 41 Hurd Street - Variance."}))
    platform = FakeGeminiAgenda([found("1", "City Council", "2026-10-27"), found("3", "School Committee", "2026-10-26")])
    use(monkeypatch, platform)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"))
    assert sorted(status["transcribed"]) == ["fake-1", "fake-3"]
    # The School Committee's meeting has no agenda saved: its transcriber is given none.
    assert sorted(platform.agendas) == ["", "1. 41 Hurd Street - Variance."]


def test_a_transcriber_that_doesnt_spell_the_agenda_isnt_given_it(config, data_dir, monkeypatch):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-1"]["agendas"] = [{"id": "a", "sha256": "a1", "file": "a.pdf"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    (data_dir / "summaries").mkdir()
    (data_dir / "summaries" / "a1.json").write_text(json.dumps({"plain_text": "1. 41 Hurd Street - Variance."}))
    platform = FakeGemini([found("1", "City Council", "2026-10-27")])
    platform.refusing = False
    use(monkeypatch, platform)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"))
    assert status["transcribed"] == ["fake-1"] and status["errors"] == []


def test_a_recording_of_a_meeting_merged_into_another_is_given_that_ones_agenda(config, data_dir, monkeypatch):
    platform = FakeGeminiAgenda([found("1", "City Council", "2026-10-27")])
    use(monkeypatch, platform)
    read = listings.read

    def merged(data_dir, *args, **kwargs):
        meetings, moved = read(data_dir, *args, **kwargs)
        meetings["ac-9"] = {**meetings.pop("ac-1"), "id": "ac-9", "agendas": [{"id": "a", "sha256": "a1", "file": "a.pdf"}]}
        return meetings, {**moved, "ac-1": "ac-9"}

    monkeypatch.setattr(listings, "read", merged)
    (data_dir / "summaries").mkdir()
    (data_dir / "summaries" / "a1.json").write_text(json.dumps({"plain_text": "1. 41 Hurd Street - Variance."}))
    store = recordings.load(data_dir) or {}
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"), find_only=True)
    store = recordings.load(data_dir)
    store["fake-1"]["meeting"] = "ac-1"
    recordings.save(data_dir, store)
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"))
    assert platform.agendas == ["1. 41 Hurd Street - Variance."]


def test_an_agenda_record_that_isnt_one_doesnt_stop_the_run(config, data_dir, monkeypatch):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-1"]["agendas"] = [{"id": "a", "sha256": "a1", "file": "a.pdf"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    (data_dir / "summaries").mkdir()
    (data_dir / "summaries" / "a1.json").write_text(json.dumps({"kind": "agenda", "plain_text": 41}))
    platform = FakeGeminiAgenda([found("1", "City Council", "2026-10-27")])
    use(monkeypatch, platform)
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: pytest.fail("Gemini, not Whisper"))
    assert status["transcribed"] == ["fake-1"] and platform.agendas == [""]


def test_whisper_is_given_its_meetings_agenda_and_planned_slower_for_it(config, data_dir, monkeypatch):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["ac-1"]["agendas"] = [{"id": "a", "sha256": "a1", "file": "a.pdf"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    (data_dir / "summaries").mkdir()
    (data_dir / "summaries" / "a1.json").write_text(json.dumps({"plain_text": "1. 41 Hurd Street - Variance."}))
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27"), found("3", "School Committee", "2026-10-26")]))
    agendas = {}

    def transcriber(model, media, folder, name, user_agent, agenda=""):
        agendas[name] = agenda
        (folder / f"{name}.txt").write_text("[0:00:05] Call to order.\n")
        return {"seconds": 3600, "download_seconds": 30, "transcribe_seconds": 1400,
                **({"hotword_chunks": {"hotwords": 2}} if agenda else {})}

    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=transcriber)
    assert agendas == {"fake-1": "1. 41 Hurd Street - Variance.", "fake-3": ""}
    saved = recordings.load(data_dir)
    assert saved["fake-1"]["transcript"]["hotword_chunks"] == {"hotwords": 2}
    assert "hotword_chunks" not in saved["fake-3"]["transcript"]
    hour = {"platform": "fake", "seconds": 3600}
    read = 3600 * fetch_recordings.DOWNLOAD_SHARE
    assert fetch_recordings.likely_seconds(hour) == 3600 / transcribe.SPEED + read
    assert fetch_recordings.likely_seconds(hour, prompted=True) == 3600 / transcribe.PROMPTED_SPEED + read


def agenda_for(data_dir, meeting_id, text):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store[meeting_id]["agendas"] = [{"id": "a", "sha256": "a1", "file": "a.pdf"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    (data_dir / "summaries").mkdir(exist_ok=True)
    (data_dir / "summaries" / "a1.json").write_text(json.dumps({"plain_text": text}))


def recording_transcriber(agendas):
    def transcriber(model, media, folder, name, user_agent, agenda=""):
        agendas[name] = agenda
        (folder / f"{name}.txt").write_text("[0:00:05] Call to order.\n")
        return {"seconds": 3600, "download_seconds": 30, "transcribe_seconds": 1400}
    return transcriber


def test_an_agenda_with_no_street_or_name_isnt_given(config, data_dir, monkeypatch):
    agenda_for(data_dir, "ac-1", "The meeting will be held in the chamber.")
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    agendas = {}
    fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model", transcriber=recording_transcriber(agendas))
    assert agendas == {"fake-1": ""}


def test_a_recording_too_long_to_read_twice_in_a_run_is_read_once_without_the_agenda(config, data_dir, monkeypatch):
    agenda_for(data_dir, "ac-1", "1. 41 Hurd Street - Variance.")
    # 4.2 hours: read twice it would take longer than a 2-hour run; once, it fits.
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27", seconds=15120)]))
    agendas = {}
    status = fetch_recordings.run(config, None, data_dir, now=NOW, hours=2, load_model=lambda: "model",
                                  transcriber=recording_transcriber(agendas), clock=lambda: 0.0)
    assert status["transcribed"] == ["fake-1"] and agendas == {"fake-1": ""}
    # An hour, with the run's whole two hours left: read twice.
    agendas.clear()
    hour = {"platform": "fake", "seconds": 3600}
    assert fetch_recordings.given_agenda(hour, "41 Hurd Street", 2) == "41 Hurd Street"
    assert fetch_recordings.given_agenda(hour, "41 Hurd Street", None) == "41 Hurd Street"
    assert fetch_recordings.given_agenda(hour, "41 Hurd Street", 0.5) == ""


def test_a_joint_meetings_recording_goes_to_the_joint_meeting_listed():
    """A title naming two bodies is a board's only where the board's listing that day is the joint meeting,
    its posted title naming the other body too; not a meeting of the board's own, nor where both meet."""
    title = "South Portland City Council and BoE - Inauguration - December 7 2026"
    meetings = listed_meetings(("a", "Board of Education", "2026-12-07"), ("b", "City Council", "2026-12-01"))
    assert recordings.board_from_listings(title, "2026-12-07", meetings, "South Portland") is None
    meetings["a"]["posted_title"] = "City Council & School Board Inauguration"
    assert recordings.board_from_listings(title, "2026-12-07", meetings, "South Portland") == "Board of Education"
    meetings.update(listed_meetings(("c", "City Council", "2026-12-07")))
    meetings["c"]["posted_title"] = "Joint Inauguration with the Board of Education"
    assert recordings.board_from_listings(title, "2026-12-07", meetings, "South Portland") is None


def test_a_title_naming_two_bodies_without_joining_them_isnt_a_joint_meeting():
    """A council meeting's title naming its committee's report isn't the committee's, though the committee
    posts under the council's name; a board's own meeting that names the council's chambers isn't joint."""
    meetings = listed_meetings(("a", "City Council", "2026-11-16"), ("b", "Finance Committee", "2026-11-16"))
    meetings["b"]["posted_title"] = "City Council Finance Committee"
    for title in ("City Council Meeting: Finance Committee Report 11/16/26",
                  "City Council | Finance Committee Report and Votes 11/16/26"):
        assert recordings.board_from_listings(title, "2026-11-16", meetings, "Springfield") is None, title
    meetings = listed_meetings(("a", "Board of Education", "2026-12-07"), ("b", "City Council", "2026-12-01"))
    meetings["a"]["posted_title"] = "Board of Education Meeting - City Council Chambers"
    title = "South Portland City Council and BoE - Inauguration - December 7 2026"
    assert recordings.board_from_listings(title, "2026-12-07", meetings, "South Portland") is None
    assert recordings.joined("City Council & School Board Inauguration", ["city", "council"])
    assert recordings.joined("Joint Meeting of the City Council and School Committee", ["school", "committee"])


@pytest.mark.parametrize("title, committee", [
    ("11.24.2026 City Council - Public Works & Transportation", "City Council Committee on Public Works and Transportation"),
    ("10.06.2026 City Council - Ordinances and Legislation", "City Council Committee on Ordinances and Legislation"),
    ("12.10.2026 City Council -Ad Hoc Committee on School Transportation",
     "City Council Ad Hoc Committee on School Transportation"),
    ("11.18.2026 City Council—Finance", "City Council Committee on Finance"),
    ("11.18.2026 City Council: Finance", "City Council Committee on Finance")])
@pytest.mark.parametrize("council_meets", [False, True])
def test_a_council_committee_titled_after_the_councils_name_and_a_mark(title, committee, council_meets):
    """Fall River Government TV titles a council committee's meeting "City Council - Ordinances and Legislation", the
    city listing it as the "City Council Committee on Ordinances and Legislation": its recording is the committee's,
    whether or not the council meets that day too."""
    day = "2026-11-18"
    listed = [("a", committee, day), ("z", "City Council", "2026-01-01")] + ([("c", "City Council", day)] if council_meets else [])
    assert recordings.board_from_listings(title, day, listed_meetings(*listed), "Fall River") == committee


@pytest.mark.parametrize("title, other", [
    # Another body, not listed under the council's name: a joint meeting's or the council's, not the other's.
    ("11.18.2026 City Council - School Committee", "School Committee"),
    ("11.18.2026 City Council - Planning Board", "Planning Board"),
    # A kind of sitting after the mark: the council's own meeting.
    ("11.18.2026 City Council: Budget Hearing", "City Council Budget Committee"),
    ("11.18.2026 City Council - Public Safety Workshop", "City Council Public Safety Committee"),
    ("11.18.2026 City Council - Regular Meeting", "City Council Committee on Finance"),
    # Not a council: a "Council on Aging".
    ("11.18.2026 Council on Aging - Transportation", "Council on Aging Transportation Committee")])
def test_what_follows_the_councils_name_and_a_mark_is_a_committees_only_if_it_names_one_alone(title, other):
    day = "2026-11-18"
    meetings = listed_meetings(("a", other, day), ("c", "City Council", day), ("d", "Council on Aging", day))
    assert recordings.board_from_listings(title, day, meetings, "Fall River") != other


def test_committee_on_is_left_out_only_where_the_name_says_on():
    assert recordings.name_score("Committee on Ordinances and Legislation",
                                 recordings.words("Ordinances and Legislation"), bare=True) == 2
    # "Board of Health" isn't read as "Health".
    assert recordings.name_score("Board of Health", recordings.words("Health Meeting"), bare=True) is None


# ---- Boston's council committees: joint hearings, a subject after a colon, two hearings one day -----------------

GO = "City Council Committee on Government Operations"
ARTS = "City Council Committee on Arts, Culture, Entertainment, Tourism, and Special Events"
PSCJ = "City Council Committee on Public Safety and Criminal Justice"
PHHR = "City Council Committee on Public Health, Homelessness, and Recovery"
PDT = "City Council Committee on Planning, Development, and Transportation"
AUDIT = "City Council Committee on Post Audit"
WAYS = "City Council Committee on Ways and Means"


def council_committees(day, *rows):
    """Boston's committees as its notices list them (drupal_meetings: a joint hearing's board is drupal.joint_name()),
    the City Council itself listed on another day, so that a committee's name less the council's is its own."""
    return listed_meetings(("council", "City Council", "2026-01-07"),
                           *[(id_, body, extra.get("date", day), {k: v for k, v in extra.items() if k != "date"})
                             for id_, body, extra in rows])


@pytest.mark.parametrize("title, day, joint", [
    ("Government Operations and Arts, Culture, Entertainment, Tourism, and Special Events on Dec. 8, 2026",
     "2026-12-08", [ARTS, GO]),
    ("Public Safety & Criminal Justice, and Government Operations Joint Hearing on November 10, 2026",
     "2026-11-10", [GO, PSCJ]),
    ("Post-Audit and Planning, Development, & Transportation Joint Hearing on March 16, 2026", "2026-03-16", [PDT, AUDIT]),
    ("Public Safety & Criminal Justice and Public Health, Homelessness, & Recovery on November 18, 2025",
     "2025-11-18", [PHHR, PSCJ]),
])
def test_a_joint_hearings_title_naming_each_committee_is_the_joint_hearings(title, day, joint):
    name = drupal.joint_name(joint)
    # Each committee also meets alone that day, or another day.
    meetings = council_committees(day, ("j", name, {}), ("a", joint[0], {}), ("b", joint[1], {}),
                                  ("c", GO, {"date": "2026-01-05"}), ("d", PSCJ, {"date": "2026-01-05"}))
    assert recordings.board_from_listings(title, day, meetings, "Boston") == name
    assert recordings.match({"board": name, "date": day, "title": title}, meetings) == ("j", "matched")


@pytest.mark.parametrize("title", [
    "Joint Hearing: Public Safety & Criminal Justice and Government Operations on November 10, 2026",
    "Joint Hearing - Public Safety & Criminal Justice and Government Operations on November 10, 2026",
])
def test_a_joint_hearings_title_may_start_with_joint(title):
    name = drupal.joint_name([GO, PSCJ])
    meetings = council_committees("2026-11-10", ("j", name, {}), ("c", GO, {"date": "2026-01-05"}),
                                  ("d", PSCJ, {"date": "2026-01-05"}))
    assert recordings.board_from_listings(title, "2026-11-10", meetings, "Boston") == name


def test_a_joint_hearing_is_named_only_by_all_its_committees_and_nothing_else():
    day = "2026-11-10"
    name = drupal.joint_name([GO, PSCJ])
    meetings = council_committees(day, ("j", name, {}), ("p", PHHR, {"date": "2026-01-05"}))
    for title in (
            # One committee alone: not the joint hearing (nor the committee, not listed that day).
            "Government Operations on November 10, 2026",
            # Something else besides.
            "Public Safety & Criminal Justice, Government Operations and Public Health on November 10, 2026",
            "Public Safety & Criminal Justice and Government Operations Budget Review on November 10, 2026",
            # Another kind of body.
            "Public Safety & Criminal Justice and Government Operations with the School Committee on November 10, 2026"):
        assert recordings.board_from_listings(title, day, meetings, "Boston") is None, title
    # Not on another day.
    assert recordings.board_from_listings("Public Safety & Criminal Justice and Government Operations on November 11, 2026",
                                          "2026-11-11", meetings, "Boston") is None


def test_a_joint_boards_members_are_the_listed_bodies_its_name_is_made_of():
    bodies = [recordings.words(b) for b in ("City Council", GO, PSCJ, drupal.joint_name([GO, PSCJ]))]
    assert recordings.members(drupal.joint_name([GO, PSCJ]), bodies) == [recordings.words(GO), recordings.words(PSCJ)]
    # A committee listed under its board's name isn't a joint board, though its board and a body of its name are listed.
    school = [recordings.words(b) for b in ("Board of Education", "Finance Committee", "Board of Education Finance Committee")]
    assert recordings.members("Board of Education Finance Committee", school) is None
    # A name with words of its own besides its members isn't a joint board's.
    assert recordings.members("City Council Committee on Government Operations Working Group", bodies) is None
    assert recordings.members(GO, bodies) is None


@pytest.mark.parametrize("title", [
    "Ways & Means FY27 Budget: BPS Academics and Outreach on April 17, 2026",
    "Ways & Means Hearing FY27 Budget: BPS Academics and Outreach on April 17, 2026",
    "Ways and Means FY27 Budget: BPS Academics and Outreach on April 17, 2026",
    "Ways & Means: BPS Academics and Outreach on April 17, 2026",
])
def test_a_committees_name_before_a_colon_and_its_subject_after(title):
    day = "2026-04-17"
    meetings = council_committees(day, ("w", WAYS, {"posted_title": (
        "City Council Committee on Ways and Means Hearing on Dockets #0733-0740, FY27 Budget: BPS Academics and Outreach")}))
    assert recordings.board_from_listings(title, day, meetings, "Boston") == WAYS
    assert recordings.match({"board": WAYS, "date": day, "title": title}, meetings) == ("w", "matched")


def test_post_audits_subject_after_a_colon():
    day = "2026-11-12"
    meetings = council_committees(day, ("p", AUDIT, {"posted_title": (
        "City Council Committee on Post Audit: Government Accountability, Transparency, and Accessibility Hearing on "
        "Docket #1716")}))
    title = "Post-Audit: Government Accountability, Transparency and Accessibility on November 12, 2026"
    assert recordings.board_from_listings(title, day, meetings, "Boston") == AUDIT
    # Only where the listing says something the title says besides the board's name.
    meetings["p"]["posted_title"] = "City Council Committee on Post Audit Hearing on Docket #1716"
    assert recordings.board_from_listings(title, day, meetings, "Boston") is None


@pytest.mark.parametrize("title, board", [
    ("School Spotlight: Hamilton Elementary Holiday Concert 11/10/26", "School Committee"),
    ("School Lunch Menu: November 11/10/26", "School Committee"),
    ("Planning for Climate Resilience: Community Forum 11/10/26", "Planning Board"),
    ("Conservation Corner: Spring Planting Tips 11/10/26", "Conservation Commission"),
    ("Finance 101: Understanding Your Tax Bill 11/10/26", "Finance Committee"),
])
def test_a_program_titled_with_a_boards_short_name_and_a_colon_isnt_its_meeting(title, board):
    """A board named bare before a colon is the title's only where its listing that day says something the title
    says: a channel's other programs, titled so, aren't its meetings."""
    meetings = listed_meetings(("a", board, "2026-11-10", {"title": f"{board} Meeting"}))
    assert recordings.board_from_listings(title, "2026-11-10", meetings, "Gloucester") is None, title


@pytest.mark.parametrize("title", [
    # A joint meeting after the colon.
    "Ways & Means: Joint Hearing with Government Operations on April 17, 2026",
    # Another kind of body, or another body joined, before it.
    "Ways & Means Subcommittee: BPS on April 17, 2026",
    "Ways & Means and Government Operations FY27: BPS on April 17, 2026",
    # The name not first.
    "FY27 Ways & Means: BPS on April 17, 2026",
    # A colon only in a clock time.
    "Ways & Means FY27 Budget BPS on April 17, 2026 at 10:00am",
])
def test_whats_before_a_colon_is_a_committees_name_only_where_nothing_else_names_a_body(title):
    day = "2026-04-17"
    meetings = council_committees(day, ("w", WAYS, {}), ("s", "School Committee", {"date": "2026-01-05"}))
    assert recordings.board_from_listings(title, day, meetings, "Boston") is None, title


def ways_and_means_hearings(*rows):
    """Two hearings of Boston's Committee on Ways and Means one day, as its notices give them."""
    prefix = "City Council Committee on Ways and Means Hearing on Dockets #0733-0740, FY27 Budget: "
    return {m["id"]: m for m in (meeting(id_, WAYS, day, start_time=start, title=WAYS, posted_title=prefix + subject)
                                 for id_, day, start, subject in rows)}


@pytest.mark.parametrize("title, expected", [
    ("Ways & Means FY27 Budget: BPHC on May 21, 2026 at 10:00am", "morning"),
    ("Ways and Means FY27 Budget: BPHC on May 21, 2026 at 3:00pm", "afternoon"),
    ("Ways and Means FY27 Budget: BPHC on May 21, 2026 at 3 p.m.", "afternoon"),
    # No time, or one no hearing starts at, and the same subject: either's.
    ("Ways & Means FY27 Budget: BPHC on May 21, 2026", None),
    ("Ways & Means FY27 Budget: BPHC on May 21, 2026 at 2:00pm", None),
])
def test_two_hearings_one_day_are_told_apart_by_the_time_a_title_gives(title, expected):
    meetings = ways_and_means_hearings(("morning", "2026-05-21", "10:00", "Boston Public Health Commission"),
                                       ("afternoon", "2026-05-21", "15:00", "Boston Public Health Commission"))
    assert recordings.match({"board": WAYS, "date": "2026-05-21", "title": title}, meetings)[0] == expected


@pytest.mark.parametrize("title, expected", [
    # The video says 3:00pm, the notice 14:00: the hearing whose subject is the title's.
    ("Ways & Means FY27 Budget: Elections on May 14, 2026 at 3:00pm", "elections"),
    ("Ways & Means Hearing FY27 Budget: Age Strong, VETS, Returning Citizens on May 14, 2026", "age-strong"),
    # Words both hearings' titles say: either's.
    ("Ways & Means FY27 Budget on May 14, 2026", None),
    # A word neither says.
    ("Ways & Means FY27 Budget: Elections and Libraries on May 14, 2026", None),
])
def test_two_hearings_one_day_are_told_apart_by_the_subject_only_one_says(title, expected):
    meetings = ways_and_means_hearings(
        ("age-strong", "2026-05-14", "10:00", "Age Strong, VETS, Office of Human Services (Office of Returning Citizens)"),
        ("elections", "2026-05-14", "14:00", "Election Department"))
    assert recordings.match({"board": WAYS, "date": "2026-05-14", "title": title}, meetings)[0] == expected


@pytest.mark.parametrize("title", [
    # A span, or a time the meeting doesn't start at.
    "Ways & Means on May 27, 2026 10am-2pm",
    "Ways & Means on May 27, 2026 10 to 2pm",
    "Ways & Means on May 27, 2026, after 2:00pm",
])
def test_a_time_that_isnt_a_start_tells_no_hearing_apart(title):
    meetings = ways_and_means_hearings(("morning", "2026-05-27", "10:00", "Docket #1030"),
                                       ("afternoon", "2026-05-27", "14:00", "Docket #1031"))
    assert recordings.match({"board": WAYS, "date": "2026-05-27", "title": title}, meetings)[0] is None


def test_a_time_or_subject_is_read_only_among_meetings_of_the_kind_the_title_gives():
    meetings = {m["id"]: m for m in [
        meeting("s1", "City Council", "2026-11-10", special=True, start_time="18:00", title="City Council Special Meeting"),
        meeting("s2", "City Council", "2026-11-10", special=True, start_time="18:30", title="City Council Special Meeting"),
        meeting("r", "City Council", "2026-11-10", start_time="19:00", title="City Council Budget Workshop")]}
    for title in ("Special City Council Meeting 7:00 PM 11/10/26", "Special City Council Meeting - Budget 11/10/26"):
        assert recordings.match({"board": "City Council", "date": "2026-11-10", "title": title}, meetings)[0] is None, title
    assert recordings.match({"board": "City Council", "date": "2026-11-10",
                             "title": "Special City Council Meeting 6:30 PM 11/10/26"}, meetings)[0] == "s2"


def test_clock_times():
    assert recordings.clock_times("Ways & Means on May 27, 2026 at 2:00pm") == {"14:00"}
    assert recordings.clock_times("Committee 12/10/26 *4pm*") == {"16:00"}
    assert recordings.clock_times("Meeting @ 5:30PM") == {"17:30"}
    assert recordings.clock_times("at 12:15 p.m. and 12 am") == {"12:15", "00:00"}
    assert recordings.clock_times("Session 10:00") == set()
    assert recordings.clock_times("Room 3 Main Street") == set()


def test_a_recording_of_a_hearing_noticed_again_goes_to_the_meeting_its_listings_make():
    """Boston's Committee on Education of 2026-11-09: a notice cancelled (#1333) and the same hearing noticed again
    (#0277), both at 14:00. The two listings are one meeting, under the first listing's id, scheduled: the page a
    reader sees, where the recording goes."""
    store = {m["id"]: m for m in [
        meeting("drupal-16632916", "City Council Committee on Education", "2026-11-09", source="drupal", status="cancelled",
                start_time="14:00", posted_title="City Council Committee on Education Hearing on Docket #1333",
                first_seen="2026-11-01T08:00:00-05:00"),
        meeting("drupal-16637341", "City Council Committee on Education", "2026-11-09", source="drupal",
                start_time="14:00", posted_title="City Council Committee on Education Hearing on Docket #0277",
                first_seen="2026-11-03T08:00:00-05:00")]}
    meetings, moved = listings.combined(store, town="Boston")
    assert moved == {"drupal-16637341": "drupal-16632916"}
    assert meetings["drupal-16632916"]["status"] == "scheduled"
    recording = {"board": "City Council Committee on Education", "date": "2026-11-09",
                 "title": "Education on November 9, 2026"}
    assert recordings.match(recording, meetings, moved, alone=True) == ("drupal-16632916", "matched")


# ---- next_due ----------------------------------------------------------------------------------------

DUE_NOW = datetime(2026, 10, 29, 6, 0, tzinfo=TZ)


def due(config, meetings, store=None, since="2026-10-15", now=DUE_NOW):
    return fetch_recordings.next_due(config, store or {}, {m["id"]: m for m in meetings}, since, now)


def stored(id_, board, date, meeting_id=None, found_at="2026-10-28T06:00:00-04:00", **extra):
    return {f"fake-{id_}": {**found(id_, board, date), "found_at": found_at, "meeting": meeting_id, **extra}}


def test_a_run_is_due_for_a_named_boards_meeting_until_two_days_after_it(config):
    assert due(config, [meeting("a", "City Council", "2026-10-28")]) == DUE_NOW.isoformat()
    # Older than FRESH_DAYS: left to the runner's daily run.
    assert due(config, [meeting("a", "City Council", "2026-10-26")]) is None


def test_a_meeting_not_yet_held_makes_the_run_due_at_its_start(config):
    tonight = meeting("a", "City Council", "2026-10-29", start_time="19:00")
    assert due(config, [tonight]) == "2026-10-29T19:00:00-04:00"
    assert due(config, [meeting("a", "City Council", "2026-11-02")]) == "2026-11-02T00:00:00-05:00"
    # A time that doesn't read is its day's start.
    assert due(config, [meeting("a", "City Council", "2026-10-30", start_time="7 PM")]) == "2026-10-30T00:00:00-04:00"


def test_a_meeting_with_minutes_transcribed_or_cancelled_isnt_due(config):
    minutes = [{"id": "m", "sha256": "abc", "file": "m.pdf"}]
    assert due(config, [meeting("a", "City Council", "2026-10-28", minutes=minutes)]) is None
    done = stored("1", "City Council", "2026-10-28", "a", transcript={"file": "fake-1.txt"})
    assert due(config, [meeting("a", "City Council", "2026-10-28")], done) is None
    assert due(config, [meeting("a", "City Council", "2026-10-28", status="cancelled")]) is None
    # Older than the run reads.
    assert due(config, [meeting("a", "City Council", "2026-10-28")], since="2026-10-29") is None


def test_a_recording_still_to_transcribe_makes_the_run_due_whatever_its_meetings_age(config):
    waiting = stored("1", "School Committee", "2026-10-20", "a")
    assert due(config, [meeting("a", "School Committee", "2026-10-20")], waiting) == DUE_NOW.isoformat()
    # Out of tries: nothing more to do with it.
    spent = stored("1", "School Committee", "2026-10-20", "a", tries=recordings.MAX_TRIES)
    assert due(config, [meeting("a", "School Committee", "2026-10-20")], spent) is None


def test_a_meeting_whose_listing_links_a_video_makes_the_run_due(config, monkeypatch):
    platform = FakePlatform([])
    platform.from_meetings = lambda source: True
    use(monkeypatch, platform)
    linked = meeting("a", "Planning Board", "2026-10-28", video_id="abc")
    assert due(config, [linked]) == DUE_NOW.isoformat()
    # Not where no source reads the listings' links.
    use(monkeypatch, FakePlatform([]))
    assert due(config, [linked]) is None


def test_a_board_no_source_names_is_due_once_its_recordings_have_been_of_it(config):
    planning = meeting("a", "Planning Board", "2026-10-28")
    assert due(config, [planning]) is None
    before = stored("1", "Planning Board", "2026-10-01", found_at="2026-10-02T06:00:00-04:00")
    assert due(config, [planning], before) == DUE_NOW.isoformat()


def test_a_source_of_every_listed_board_is_due_for_any_board_until_its_recordings_tell(config):
    config["recordings"]["sources"] = [{"platform": "fake", "boards": recordings.LISTED}]
    planning = meeting("a", "Planning Board", "2026-10-28")
    # Nothing found before the run's window yet: every board's meeting is due.
    recent = stored("1", "City Council", "2026-10-27", found_at="2026-10-28T06:00:00-04:00")
    assert due(config, [planning], recent) == DUE_NOW.isoformat()
    # Recordings found before it, none of this board's: left to the daily run.
    older = stored("1", "City Council", "2026-10-01", found_at="2026-10-02T06:00:00-04:00")
    assert due(config, [planning], older) is None
    # The board's meeting a recording was matched to names it.
    older["fake-1"].update(board="Planning Bd", meeting="b")
    assert due(config, [planning, meeting("b", "Planning Board", "2026-10-01")], older) == DUE_NOW.isoformat()


def test_a_run_writes_when_the_next_is_due(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27")]))
    calls = []
    status = fetch_recordings.run(config, None, data_dir, now=NOW, load_model=lambda: "model",
                                  transcriber=fake_transcriber(calls))
    assert calls == ["fake-1"]
    # The council's meeting transcribed; the School Committee's of 10-26 isn't a board the source names.
    assert status["next_due"] is None
    status = fetch_recordings.run(config, None, data_dir, now=NOW, find_only=True)
    assert status["next_due"] is None


def test_a_run_that_leaves_a_recording_waiting_is_due_again_at_once(config, data_dir, monkeypatch):
    use(monkeypatch, FakePlatform([found("1", "City Council", "2026-10-27", seconds=4 * 3600)]))
    status = fetch_recordings.run(config, None, data_dir, now=NOW, hours=0.5, load_model=lambda: "model",
                                  transcriber=fake_transcriber([]), clock=lambda: 0.0)
    assert status["waiting"] == ["fake-1"] and status["next_due"] == NOW.isoformat()


def test_a_recording_its_platform_has_had_no_audio_for_in_days_is_left_to_the_daily_run(config):
    meetings = [meeting("a", "School Committee", "2026-10-20")]
    lately = stored("1", "School Committee", "2026-10-20", "a", not_ready_since="2026-10-28T06:00:00-04:00")
    assert due(config, meetings, lately) == DUE_NOW.isoformat()
    long_ago = stored("1", "School Committee", "2026-10-20", "a", not_ready_since="2026-10-21T06:00:00-04:00")
    assert due(config, meetings, long_ago) is None


def test_a_linked_video_makes_the_run_due_only_while_its_meeting_is_recent(config, monkeypatch):
    platform = FakePlatform([])
    platform.from_meetings = lambda source: True
    use(monkeypatch, platform)
    assert due(config, [meeting("a", "Planning Board", "2026-10-28", video_id="abc")]) == DUE_NOW.isoformat()
    assert due(config, [meeting("a", "Planning Board", "2026-10-20", video_id="abc")]) is None


def test_a_listed_source_names_a_board_or_two_by_a_pattern_too(config):
    """One channel, one source: a title a pattern names is that board's ("Tri-Board Meeting - 12.02.2026", which names
    no board as the listings do); any other is found from the listings."""
    source = {"platform": "youtube", "channel": "UCc2KxyCL9bnAOxCV-QJFnuQ", "boards": recordings.LISTED,
              "patterns": {"Tri-Board Meeting of the Finance Committee, School Committee & Select Board": r"\bTri-Board\b"}}
    assert recordings.source_board("Tri-Board Meeting - 12.02.2026", source) == (
        "Tri-Board Meeting of the Finance Committee, School Committee & Select Board")
    assert recordings.source_board("Select Board - 12.7.2026", source) == recordings.LISTED
    assert recordings.source_board("Select Board - 12.7.2026", {**source, "patterns": {}}) == recordings.LISTED
    video = youtube.video("abc", "Tri-Board Meeting - 12.02.2026", "2026-12-03T10:00:00+00:00", source)
    assert (video["board"], video["date"]) == (
        "Tri-Board Meeting of the Finance Committee, School Committee & Select Board", "2026-12-02")
    config["recordings"] = {"sources": [source]}
    recordings.check(config)
    for bad, said in (({"boards": {"Select Board": "^Select"}}, "patterns go with boards"),
                      ({"patterns": {"Tri-Board": "("}}, "isn't a regular expression"),
                      ({"patterns": ["Tri-Board"]}, "patterns must map")):
        config["recordings"] = {"sources": [{**source, **bad}]}
        with pytest.raises(SystemExit, match=said):
            recordings.check(config)
    config["recordings"] = {"sources": [{"platform": "youtube", "boards": recordings.LISTED, "patterns": {"A": "a"}}]}
    with pytest.raises(SystemExit, match="come with their meetings"):
        recordings.check(config)


def test_a_board_a_listed_source_names_by_a_pattern_is_likely_recorded(config):
    config["recordings"]["sources"] = [{"platform": "fake", "boards": recordings.LISTED,
                                        "patterns": {"Tri-Board Meeting": r"\bTri-Board\b"}}]
    joint = meeting("a", "Tri-Board Meeting", "2026-10-28")
    older = stored("1", "City Council", "2026-10-01", found_at="2026-10-02T06:00:00-04:00")
    assert due(config, [joint], older) == DUE_NOW.isoformat()
    assert due(config, [meeting("b", "Planning Board", "2026-10-28")], older) is None
