"""A city council's roll call votes from the feed on its Drupal website, placed at its meetings (pipeline/drupal_votes.py,
pipeline/fetch_drupal_votes.py). Run offline against 48 of boston.gov's roll calls as its feed
(/rest/rollcall/experiment/json) served them on 2026-12-14 (tests/fixtures/drupal/roll_calls.json): the City Council's
roll calls of 2026-12-02 and 2026-12-09, as the clerk entered them, one late-filed matter entered earlier, and three
from 2010. The meeting of 2026-12-09 is the notice in tests/fixtures/drupal/notices.json; the agenda of 2026-12-02 is
its dockets, as its notice listed them that day."""

import json

import pytest
from fakes import FIXTURES, FakeResponse
from test_drupal import NOW, SETTINGS, SITE, FakeSite, notices

from pipeline import build_site, drupal, drupal_votes, fetch_drupal_meetings, fetch_drupal_votes
from pipeline.config import load_config

FEED = json.loads((FIXTURES / "drupal" / "roll_calls.json").read_text())
FEED_URL = f"{SITE}/rest/rollcall/experiment/json"
VOTES = {"feed_url": FEED_URL, "page_url": f"{SITE}/departments/city-council/city-council-roll-call-votes",
         "board": "City Council"}
COUNCIL = ["Liz Breadon", "Gabriela Coletta Zapata", "Miniard Culpepper", "Sharon Durkan", "John FitzGerald",
           "Ed Flynn", "Ruthzee Louijeune", "Julia Mejia", "Erin Murphy", "Enrique Pepén", "Henry Santana",
           "Benjamin Weber", "Brian Worrell"]
# The dockets the agenda of 2026-12-02 (notice 16552996) listed.
DEC_2 = [*range(2206, 2247), 100, 1675, 1773, 162, 1099, 1775, 1776, 1785, 1786, 2025, 2086, 176, 1335, 1243, 408,
         1953, *range(2247, 2294)]
DEC_9 = drupal_votes.agenda_items(drupal.agenda_text(notices()["16553006"]))


def roll_calls(errors=None):
    return drupal_votes.parse_feed(FEED, [] if errors is None else errors)


def by_id(rid: int) -> dict:
    return next(rc for rc in roll_calls() if rc["id"] == rid)


def meetings(**change):
    found = [{"id": "drupal-16552996", "notice_id": 16552996, "date": "2026-12-02", "items": set(DEC_2)},
             {"id": "drupal-16553006", "notice_id": 16553006, "date": "2026-12-09", "items": set(DEC_9)}]
    for m in found:
        m.update(change.get(m["date"], {}))
    return found


# ---- The feed -----------------------------------------------------------------------------

def test_a_roll_call_is_read_with_its_tally_and_names():
    rc = by_id(16691006)
    assert rc["docket"] == "2208" and rc["title"] == "Approving a grant for Enhanced 911 services."
    (vote,) = rc["votes"]
    assert vote["outcome"] == "On motion of Councilor Santana, the order was passed" and vote["result"] == "passed"
    (yeas,) = vote["groups"]
    assert (yeas["label"], yeas["count"], len(yeas["names"])) == ("Yea", 13, 13)
    # Entities read: "Pep&eacute;n".
    assert "Pepén" in yeas["names"] and vote["quote"].startswith("yeas 13 (Breadon, Coletta Zapata,")


def test_each_vote_a_record_gives_is_read_in_order():
    first, second = by_id(16689466)["votes"]
    assert first["outcome"] == "The motion did not prevail" and first["result"] == "failed"
    assert [(g["label"], g["count"]) for g in first["groups"]] == [("Yea", 5), ("Nay", 6), ("Present", 1),
                                                                   ("Absent", 1)]
    assert second["outcome"] == "the order was passed" and second["result"] == "passed"
    assert [(g["label"], g["count"]) for g in second["groups"]] == [("Yea", 7), ("Nay", 5), ("Absent", 1)]


@pytest.mark.parametrize("text, groups, outcome", [
    ("the appointment was confirmed; yeas 12, not present 1 (Pepén).", [("Yea", 12, []), ("Not present", 1, ["Pepén"])],
     "the appointment was confirmed"),
    ("The report was accepted; the order was read once and passed; yeas 13. Assigned for further action.",
     [("Yea", 13, [])], "the order was read once and passed"),
    ("Councilors polled: yeas 3 (Flynn, Mejia, Murphy) nays 1 (Breadon).",
     [("Yea", 3, ["Flynn", "Mejia", "Murphy"]), ("Nay", 1, ["Breadon"])], "Councilors polled"),
])
def test_a_tally_with_counts_alone_or_no_commas_is_read(text, groups, outcome):
    (vote,) = drupal_votes.tallies(text)
    assert [(g["label"], g["count"], g["names"]) for g in vote["groups"]] == groups and vote["outcome"] == outcome
    assert vote["result"] == (None if outcome == "Councilors polled" else "passed")


def test_a_record_with_no_tally_has_no_votes_and_one_without_ids_is_reported():
    assert by_id(16083606)["votes"] == []
    errors = []
    assert drupal_votes.parse_feed([*FEED[:1], {"Docket Number": "0001"}], errors)[0]["id"] == int(FEED[0]["COB ID"])
    assert len(errors) == 1 and "COB ID" in errors[0]


def test_an_agendas_dockets_are_its_paragraphs_numbers():
    assert DEC_9[:4] == [2296, 2297, 2298, 2299]
    # "1099&nbsp;&nbsp; &nbsp;The Committee on ..." and "0294 Order for a hearing ...".
    assert 1099 in DEC_9 and 294 in DEC_9
    # A docket named inside a paragraph ("Message disapproving Docket #0162") isn't one the agenda lists.
    assert 162 not in DEC_9


# ---- Placing them -------------------------------------------------------------------------

def test_each_roll_call_is_placed_at_the_latest_meeting_whose_agenda_lists_it():
    placed, counts = drupal_votes.place(roll_calls(), meetings(), "2026-12-14")
    dec_2 = [rc["docket"] for rc in placed["drupal-16552996"]]
    dec_9 = [rc["docket"] for rc in placed["drupal-16553006"]]
    assert len(dec_2) == 14 and dec_2[0] == "2209" and "0162" in dec_2
    # 1099 is on both agendas: reported out of committee on 2026-12-09, and voted then.
    assert len(dec_9) == 25 and dec_9[:2] == ["1230", "1099"] and "1099" not in dec_2
    # Dockets the clerk called from the legislative calendar on 2026-12-09, listed only when filed on 2026-12-02,
    # entered after that meeting's roll calls: the agenda can't say when they were taken, so they're left out.
    assert counts["out_of_order"] == 5 and not {"2208", "2213", "2214", "2223", "2225"} & {*dec_2, *dec_9}
    # A late-filed matter no agenda lists; and 2010's roll calls, entered before either notice.
    assert counts["not_listed"] == 1 and counts["before"] == 3 and counts["placed"] == 39


def test_a_meeting_not_held_yet_or_posted_after_the_roll_call_isnt_its_meeting():
    entered = [rc for rc in roll_calls() if rc["id"] < 16690876]   # by 2026-12-08: not 2026-12-09's
    placed, _ = drupal_votes.place(entered, meetings(), "2026-12-08")
    assert "drupal-16553006" not in placed and len(placed["drupal-16552996"]) == 14
    # 2010's roll calls aren't placed at a 2026 meeting that lists the same numbers.
    later = meetings(**{"2026-12-02": {"items": {655, 738, 739}}})
    placed, counts = drupal_votes.place(roll_calls(), later, "2026-12-14")
    assert "drupal-16552996" not in placed and counts["before"] == 3


def test_a_roll_call_far_from_the_rest_of_its_entry_isnt_placed():
    # A meeting three weeks on whose agenda lists 2210 again: its roll call, entered with 2026-12-09's, is still
    # that meeting's, which the agenda can't say for sure, so it's left out; the rest are placed.
    later = {"id": "drupal-16553011", "notice_id": 16553011, "date": "2026-12-30", "items": {2210}}
    placed, counts = drupal_votes.place(roll_calls(), [*meetings(), later], "2026-12-31")
    assert counts["out_of_order"] == 6 and "drupal-16553011" not in placed
    assert len(placed["drupal-16553006"]) == 24


# ---- Shown on the meeting page ------------------------------------------------------------

def test_only_checked_votes_are_shown():
    placed, _ = drupal_votes.place(roll_calls(), meetings(), "2026-12-14")
    shown, held = drupal_votes.shown(placed["drupal-16553006"], COUNCIL)
    # 2323's names Durkan both among its twelve yeas (with thirteen names) and as present: held back.
    assert held == 1 and "2323" not in [rc["docket"] for rc in shown] and len(shown) == 24
    v = next(rc for rc in shown if rc["docket"] == "2310")["votes"][0]
    assert v["checked"] and v["not_recorded"] == [] and "Enrique Pepén" in v["groups"][0]["members"]
    # A member who's left the list isn't one of the members: every vote that names them is held back.
    assert drupal_votes.shown(placed["drupal-16553006"], COUNCIL[1:])[0] == []


# ---- A run --------------------------------------------------------------------------------

class FeedSite(FakeSite):
    """boston.gov as saved: its notices, and its roll call feed."""

    def get(self, url, params=None, headers=None):
        if url == FEED_URL:
            self.urls.append((url, params))
            self.request_count += 1
            return FakeResponse(json.dumps(FEED).encode())
        return super().get(url, params, headers)


@pytest.fixture
def config():
    town = load_config("gloucester")
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["drupal_meetings"] = json.loads(json.dumps(SETTINGS))
    town["drupal_votes"] = dict(VOTES)
    return town


def test_a_run_places_the_roll_calls_at_the_councils_recorded_meetings(tmp_path, config):
    fetch_drupal_meetings.run(config, FeedSite(), tmp_path, now=NOW)
    site = FeedSite()
    status = fetch_drupal_votes.run(config, site, tmp_path, now=NOW)
    # The meeting of 2026-12-09 is the only council meeting recorded: its notice is read for its agenda once.
    assert status["meetings"] == 1 and status["agendas_read"] == 1 and status["meetings_with_roll_calls"] == 1
    assert status["roll_calls"] == 48 and status["placed"] == 25 and status["errors"] == []
    saved = json.loads((tmp_path / "meetings" / drupal_votes.VOTES_FILE).read_text())
    (first, *_), = saved["meetings"].values()
    assert first["url"] == f"{SITE}/node/16690876" and first["docket"] == "1230"
    assert first["text"].startswith("Councilor Durkan, on behalf of the Committee") and "yeas" not in first["text"]
    # The next run reads no notice again: none has changed.
    again = FeedSite()
    assert fetch_drupal_votes.run(config, again, tmp_path, now=NOW)["agendas_read"] == 0
    assert [u for u, _ in again.urls] == [FEED_URL]


def test_the_meeting_page_is_given_the_checked_roll_calls(tmp_path, config):
    fetch_drupal_meetings.run(config, FeedSite(), tmp_path, now=NOW)
    fetch_drupal_votes.run(config, FeedSite(), tmp_path, now=NOW)
    meetings_ = build_site.load_meetings(tmp_path, NOW.date(), vote_members=lambda body: COUNCIL)["all"]
    m = next(m for m in meetings_ if m["notice_id"] == "16553006")
    assert len(m["city_roll_calls"]) == 24 and m["city_roll_calls_held"] == 1
    assert m["city_roll_calls_page"] == VOTES["page_url"]
    # Not for a town that doesn't show roll calls.
    m = next(m for m in build_site.load_meetings(tmp_path, NOW.date())["all"] if m["notice_id"] == "16553006")
    assert m["city_roll_calls"] == []


@pytest.mark.parametrize("change, message", [
    ({"feed_url": None}, "needs feed_url"),
    ({"page_url": "boston.gov"}, "page_url must be a web address"),
    ({"agenda_item": r"^\d{4}"}, "must have one group"),
    ({"agenda_item": "("}, "isn't a regular expression"),
    ({"batch_gap": 0}, "batch_gap must be a whole number"),
])
def test_the_config_check_stops_a_table_that_cant_work(change, message):
    settings = {k: v for k, v in {**VOTES, **change}.items() if v is not None}
    with pytest.raises(SystemExit, match=message):
        drupal_votes.check({"slug": "boston", "drupal_meetings": SETTINGS, "drupal_votes": settings})
    with pytest.raises(SystemExit, match="needs it too"):
        drupal_votes.check({"slug": "boston", "drupal_votes": VOTES})
    drupal_votes.check({"slug": "boston", "drupal_meetings": SETTINGS, "drupal_votes": VOTES})
