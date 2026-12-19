"""A town's board names, one per board, and the names that may name one board (pipeline/board_names.py)."""

import json

import pytest

from pipeline import board_names

# Boards from one city's archive (Gloucester), some named two ways.
GLOUCESTER = [
    "Cemeteries Advisory Committee", "City-Owned Cemeteries Advisory Committee",
    "Contributory Retirement Board", "Gloucester Contributory Retirement System Board",
    "Gloucester Retirement Board", "Council on Aging Annual", "Council on Aging Board",
    "EDIC", "EDIC Board", "Licensing Board", "Licensing Commission",
    "SFL Board of Trustees", "Sawyer Free Library Board", "Sawyer Free Library Board of Trustees",
    # Boards that must stay apart.
    "Historic District Commission", "Historical Commission", "Planning Board", "Planning Board Subcommittee",
    "Waterways Board", "Waterways Board Public Facilities Committee", "Board of Health",
    "Board of Health Subcommittee", "Cape Ann Public Health Excellence Advisory Board", "Conservation Commission",
    "Zoning Board of Appeals",
]


def pairs(names, **kw):
    return {(p["board"], p["other"]): p["reason"] for p in board_names.possible_duplicates(names, "Gloucester", **kw)}


def test_names_that_may_name_one_board_are_listed_with_why():
    assert pairs(GLOUCESTER) == {
        ("Cemeteries Advisory Committee", "City-Owned Cemeteries Advisory Committee"): "describing words",
        ("Contributory Retirement Board", "Gloucester Contributory Retirement System Board"): "describing words",
        ("Contributory Retirement Board", "Gloucester Retirement Board"): "describing words",
        ("Council on Aging Annual", "Council on Aging Board"): "describing words",
        ("EDIC", "EDIC Board"): "no kind",
        ("Gloucester Contributory Retirement System Board", "Gloucester Retirement Board"): "describing words",
        ("Licensing Board", "Licensing Commission"): "another kind",
        ("SFL Board of Trustees", "Sawyer Free Library Board"): "abbreviation",
        ("SFL Board of Trustees", "Sawyer Free Library Board of Trustees"): "abbreviation",
        ("Sawyer Free Library Board", "Sawyer Free Library Board of Trustees"): "same words",
    }


@pytest.mark.parametrize("a, b", [
    ("Historic District Commission", "Historical Commission"),
    ("Planning Board", "Planning Board Subcommittee"),
    ("Waterways Board", "Waterways Board Public Facilities Committee"),
    ("Board of Health", "Board of Health Subcommittee"),
    ("Board of Health", "Cape Ann Public Health Excellence Advisory Board"),
    ("Conservation Commission", "Zoning Board of Appeals"),
])
def test_different_boards_are_not_listed(a, b):
    assert board_names.why_alike(a, b, "Gloucester") is None


def test_one_name_written_two_ways_is_one_board_by_its_most_used_spelling():
    names = ["Open Space & Recreation Committee", "Open Space and Recreation Committee",
             "Open Space and Recreation Committee", "WATERWAYS BOARD", "Waterways Board", "Board of Assessor",
             "Board of Assessors", "Board of Assessors"]
    shown = board_names.normalize(names, "Gloucester")
    assert shown == {"Open Space & Recreation Committee": "Open Space and Recreation Committee",
                     "Open Space and Recreation Committee": "Open Space and Recreation Committee",
                     "WATERWAYS BOARD": "WATERWAYS BOARD", "Waterways Board": "WATERWAYS BOARD",
                     "Board of Assessor": "Board of Assessors", "Board of Assessors": "Board of Assessors"}
    # Written two ways isn't a possible duplicate: it's one board.
    assert pairs(names) == {}


def test_a_towns_alias_names_the_board():
    aliases = {"Sawyer Free Library Board": "Sawyer Free Library Board of Trustees"}
    shown = board_names.normalize(["Sawyer Free Library Board", "Sawyer Free Library Board"], "Gloucester", aliases)
    assert shown == {"Sawyer Free Library Board": "Sawyer Free Library Board of Trustees"}
    assert ("Sawyer Free Library Board", "Sawyer Free Library Board of Trustees") not in pairs(
        ["Sawyer Free Library Board", "Sawyer Free Library Board of Trustees"], aliases=aliases)


def test_boards_the_town_names_separate_are_not_listed():
    names = ["Licensing Board", "Licensing Commission", "EDIC", "EDIC Board"]
    assert pairs(names, separate=[["licensing commission", "LICENSING BOARD"]]) == {("EDIC", "EDIC Board"): "no kind"}


def test_the_command_reads_a_holdings_file(tmp_path, capsys):
    path = tmp_path / "holdings.json"
    path.write_text(json.dumps({"boards": [{"name": n} for n in ("EDIC", "EDIC Board", "Planning Board")]}))
    assert board_names.main([str(path), "--town", "Gloucester"]) == 0
    assert capsys.readouterr().out == "EDIC / EDIC Board: no kind\n"


def test_boards_the_town_names_separate_by_an_alias_are_not_listed():
    aliases = {"LC": "Licensing Commission"}
    names = ["Licensing Board", "Licensing Commission"]
    assert pairs(names, aliases=aliases) == {("Licensing Board", "Licensing Commission"): "another kind"}
    assert pairs(names, aliases=aliases, separate=[["LC", "Licensing Board"]]) == {}


@pytest.mark.parametrize("separate", [["Licensing Board", "Licensing Commission"], [["Licensing Board"]],
                                      [["Licensing Board", 3]]])
def test_a_separate_boards_entry_written_wrong_is_an_error(separate):
    with pytest.raises(ValueError, match="separate_boards"):
        board_names.possible_duplicates(["Licensing Board", "Licensing Commission"], separate=separate)
