"""Whether a town's governing body is a board its meetings are listed under (pipeline/governing_check.py), the daily
alert's cause for one that isn't, and the new-town helper's choice of it (pipeline/new_town.py)."""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from pipeline import alerts, governing_check, meeting_names, network, new_town

TODAY = date(2026, 12, 7)
AT = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


def meeting(id, day, body):
    return {"id": id, "slug": id, "source": "agendacenter", "date": day, "body": body, "title": body,
            "status": "scheduled", "listed": True, "history": [], "agendas": [], "minutes": []}


def town_data(folder, meetings):
    data = folder / "data"
    (data / "meetings").mkdir(parents=True)
    (data / "meetings" / "meetings.json").write_text(json.dumps({m["id"]: m for m in meetings}))
    return data


SELECTMEN = [meeting(f"bos-{n}", (TODAY - timedelta(days=7 * n)).isoformat(), "Board of Selectmen") for n in range(6)]
OTHERS = [meeting("pb", "2026-11-20", "Planning Board"), meeting("coa", "2026-11-21", "Council on Aging"),
          meeting("tm", "2026-10-20", "Town Meeting"), meeting("old", "2026-05-01", "Select Board")]


def test_a_governing_body_named_differently_from_the_listings_is_unmatched_with_candidates(tmp_path):
    data = town_data(tmp_path, SELECTMEN + OTHERS)
    config = {"town": {"name": "Essex"}, "site": {"timezone": "America/New_York"},
              "meetings": {"governing_body": "Select Board"}}
    result = governing_check.town_check(config, data, TODAY)
    # "Select Board" was listed, but not in the last 90 days.
    assert result["matched"] is False and result["configured"] and result["since"] == "2026-09-08"
    assert [c["board"] for c in result["closest"]] == ["Board of Selectmen", "Town Meeting", "Planning Board"]
    assert result["closest"][0]["meetings"] == 6
    text = alerts.governing_text(result)
    assert text.startswith("Select Board ([meetings] governing_body) matches no board listed since 2026-09-08")
    assert "closest: Board of Selectmen (6), Town Meeting (1)" in text


def test_the_default_governing_body_is_checked_and_a_match_is_by_words(tmp_path):
    data = town_data(tmp_path, [meeting("c", "2026-12-01", "Town  Council"), *OTHERS])
    unset = governing_check.check({"meetings": {}}, json.loads((data / "meetings" / "meetings.json").read_text()).values(),
                                  TODAY)
    assert unset["governing_body"] == "City Council" and not unset["configured"] and not unset["matched"]
    assert unset["closest"][0]["board"] == "Town  Council"
    assert "the default; [meetings] governing_body unset" in alerts.governing_text(unset)
    ok = governing_check.check({"meetings": {"governing_body": "Town Council"}},
                               [meeting("c", "2026-12-01", "Town council")], TODAY)
    assert ok["matched"] and ok["closest"] == [] and alerts.governing_text(ok) is None
    # No meetings in the window: nothing to match, nothing said.
    assert governing_check.check({}, [meeting("c", "2025-01-01", "Board of Selectmen")], TODAY) is None
    # A meeting without a date is left out, not a reason the check fails.
    assert governing_check.check({}, [{**meeting("c", None, "City Council")}], TODAY) is None


def test_a_town_meeting_is_looked_for_over_a_year():
    once = [meeting("tm", "2026-05-02", "Town Meeting"), meeting("sb", "2026-12-01", "Select Board")]
    assert governing_check.check({"meetings": {"governing_body": "Town Meeting"}}, once, TODAY)["matched"]
    assert not governing_check.check({"meetings": {"governing_body": "Select Board"}},
                                     [meeting("sb", "2026-05-02", "Select Board"), once[1] | {"body": "Planning Board"}],
                                     TODAY)["matched"]
    assert alerts.governing_text(None) is None


def test_the_alert_lists_an_unmatched_governing_body_as_a_cause_of_its_own(tmp_path):
    result = governing_check.check({"meetings": {"governing_body": "Select Board"}}, SELECTMEN + OTHERS, TODAY)
    for name, record in (("essex-ma", {"governing_body": result}), ("salem-ma", {"governing_body": {"matched": True}})):
        folder = tmp_path / "towns" / name
        (folder / "config").mkdir(parents=True)
        (folder / "config" / f"{name.split('-')[0]}.toml").write_text("")
        (folder / "data").mkdir()
        (folder / "data" / network.RUN_RECORD).write_text(json.dumps({
            "finished_at": (AT - timedelta(hours=5)).isoformat(), "fetched": True, "deployed": True, "stale": False,
            "last_good_at": (AT - timedelta(hours=5)).isoformat(), "steps": [], **record}))
    rows = network.behind(tmp_path, 30, AT)
    # A good update otherwise: listed for its governing body alone.
    assert [r["folder"] for r in rows] == ["essex-ma"]
    assert rows[0]["problems"][0].startswith("governing body: Select Board ([meetings] governing_body) matches no board")
    found = network.alert_causes(tmp_path, rows, AT)
    assert [c["key"] for c in found] == ["governing_body|governing_body_unmatched"]
    cause = found[0]
    assert cause["kind"] == "governing_body_unmatched" and cause["severity"] == alerts.REVIEW
    assert not cause["worse"] and not cause["escalated"]
    assert "Board of Selectmen (6)" in cause["details"]["essex-ma"]
    assert "Governing body: matches no board in the town's listings" in alerts.what_broke_text(found)


GOVERNING_NAMES = [
    ("City Council", "city council"), ("Special Meeting of the Bangor City Council Workshop", "city council"),
    ("Town of South Kingstown Town Council", "town council"), ("Annual Town Meeting", "town meeting"),
    ("Board of Selectmen Meeting", "board of selectmen"), ("City Council Finance Committee", None),
    ("Council on Aging", None), ("Library Board of Trustees", None), ("Legislative Council", "legislative council"),
    ("City Council Special Meeting", "city council"), ("Selectmen's Meeting", "selectmen"),
    ("Select Board Executive Session", "select board"), ("Town Meeting", "town meeting"),
]


def test_the_general_terms_for_a_governing_body():
    for name, core in GOVERNING_NAMES:
        town = "Bangor" if "Bangor" in name else "South Kingstown" if "Kingstown" in name else ""
        assert (governing_check.core(name, town) if governing_check.tier(name, town) is not None else None) == core, name


def test_one_board_clearly_the_governing_body_or_none():
    clear = governing_check.clear_governing_body
    # Spellings of one body are one; its plainest spelling is the answer, however many workshops are listed.
    assert clear(Counter({"City Council": 33, "City Council Workshop": 66, "City Council Finance Committee": 31,
                          "Council on Aging": 3})) == "City Council"
    # A select board leads where there's also a town meeting; a town meeting alone is the governing body.
    assert clear(Counter({"Select Board": 30, "Town Meeting": 2, "Planning Board": 9})) == "Select Board"
    assert clear(Counter({"Annual Town Meeting": 1, "Planning Board": 9})) == "Annual Town Meeting"
    # Two bodies, or none: not clear.
    assert clear(Counter({"Select Board": 30, "Town Council": 2})) is None
    assert clear(Counter({"Planning Board": 9, "Council on Aging": 3})) is None
    # A name as often another board's gives way to a select board.
    assert clear(Counter({"Board of Selectmen": 30, "Board of Trustees": 4})) == "Board of Selectmen"


def helper_town(categories, ask=None):
    town = new_town.NewTown("Essex", "MA", "https://www.essexma.org", today=TODAY, ask=ask)
    town.site["agenda_center"] = [{"category": c, "date": "2026-11-01", "minutes_url": None}
                                  for c, n in categories.items() for _ in range(n)]
    return town


def test_the_helper_takes_the_governing_body_from_the_listings_when_its_clear():
    town = helper_town({"Board of Selectmen": 4, "Planning Board": 3, "Town Meeting": 1},
                       ask=lambda _: (_ for _ in ()).throw(AssertionError("asked")))
    new_town.choose_governing_body(town)
    assert new_town.governing_body(town) == "Board of Selectmen"


def test_the_helper_asks_when_its_not_clear_and_keeps_the_default_without_an_answer():
    asked = []
    town = helper_town({"Select Board": 4, "Board of Selectmen": 2, "Planning Board": 3},
                       ask=lambda q: asked.append(q) or "2")
    new_town.choose_governing_body(town)
    assert "1. Select Board (4 listed)" in asked[0] and "2. Board of Selectmen (2 listed)" in asked[0]
    assert new_town.governing_body(town) == "Board of Selectmen"
    unanswered = helper_town({"Select Board": 4, "Board of Selectmen": 2}, ask=lambda q: "")
    new_town.choose_governing_body(unanswered)
    assert new_town.governing_body(unanswered) is None and new_town.default_governing_body(unanswered) == "City Council"
    # Not at a terminal: nobody to ask, so the report says so.
    quiet = helper_town({"Select Board": 4, "Board of Selectmen": 2})
    new_town.choose_governing_body(quiet)
    assert new_town.governing_body(quiet) is None
    assert any("No one board in the listings is clearly the governing body, so [meetings] governing_body is the "
               "default, City Council" in text for _, text in quiet.notes)


def test_one_list_of_governing_bodies_names():
    """meeting_names.GOVERNING_BODIES is the one list: recording_share and the helper's calendars read its first tier
    (GOVERNING), the check its terms, and every name is in the tier it's listed in."""
    assert meeting_names.GOVERNING == meeting_names.GOVERNING_BODIES[0]
    assert governing_check.GOVERNING_TERMS is meeting_names.GOVERNING_TERMS
    for t, names in enumerate(meeting_names.GOVERNING_BODIES):
        assert all(governing_check.tier(n) == t for n in names), names
    # The order recording_share.governing_body() tries them in, as before the list was one.
    assert meeting_names.GOVERNING[:7] == ("City Council", "Town Council", "Board of Mayor and Aldermen",
                                           "Board of Aldermen", "Select Board", "Board of Selectmen", "Selectboard")
