"""A town's data/README.md, written from its config and data folder (pipeline/data_readme.py)."""

import json
import shutil
from pathlib import Path

import pytest

from pipeline import data_readme, states
from pipeline.config import load_config

FIXTURE_DATA = Path(__file__).parent / "fixtures" / "town" / "data"


def data_folder(tmp_path: Path, *files: str) -> Path:
    """A data folder with the fixture's ward file and the files named, each an empty JSON object."""
    data = tmp_path / "data"
    shutil.copytree(FIXTURE_DATA, data)
    for name in files:
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text("{}", encoding="utf-8")
    return data


def paths(config: dict, data: Path) -> list[str]:
    return [path for path, _, _ in data_readme.rows(config, data)]


def test_a_row_for_each_kind_of_file_there(tmp_path):
    config = load_config("gloucester")
    data = data_folder(tmp_path, "meetings/meetings.json", "meetings/status.json", "finance/budget.json",
                       "labor/unemployment.json", "run.json")
    listed = paths(config, data)
    assert listed == ["`meetings/meetings.json`", "`meetings/status.json`", "Agendas and minutes", "`finance/budget.json`",
                      "`labor/unemployment.json`", "`static/gloucester-precincts-2022.geojson`", "`run.json`"]
    # Files the folder doesn't have get no row.
    assert not any("311" in p or "schools" in p or "housing" in p for p in listed)


def test_sources_come_from_the_config(tmp_path):
    config = load_config("gloucester")
    data = data_folder(tmp_path, "meetings/meetings.json", "311/status.json", "housing/housing.json")
    sources = {path: source for path, _, source in data_readme.rows(config, data)}
    # The meetings' sources, as the site links them: the city's calendar and Archive Center, then the school board's.
    assert sources["`meetings/meetings.json`"].startswith(
        "The city's [calendar](https://www.gloucester-ma.gov/calendar.aspx) and "
        "[Archive Center](https://www.gloucester-ma.gov/Archive.aspx); ")
    assert "SeeClickFix" in sources["`311/requests.json`, `311/scorecard.json`"]
    assert config["housing"]["census_geo"] in sources["`housing/housing.json`"]
    # The ward file's credit from [seeclickfix], as the 311 and About pages give it.
    assert sources["`static/gloucester-precincts-2022.geojson`"].startswith("[MassGIS (2022)]")
    # Documents kept in the bucket say where.
    contents = {path: c for path, c, _ in data_readme.rows(config, data)}
    assert "`files.publick.org/gloucester-ma/`" in contents["Agendas and minutes"]
    assert "`files.publick.org/gloucester-ma/data/311/`" in contents["`311/requests.json`, `311/scorecard.json`"]


def test_without_storage_documents_are_in_the_folder(tmp_path):
    config = load_config("gloucester")
    config.pop("storage")
    data = data_folder(tmp_path, "meetings/meetings.json")
    contents = {path: c for path, c, _ in data_readme.rows(config, data)}
    assert contents["Agendas and minutes"].endswith("in `meetings/`")


def test_place_word_from_the_census(tmp_path):
    config = load_config("gloucester")
    config["town"].pop("kind", None)
    data = data_folder(tmp_path, "labor/unemployment.json")
    (data / "place.json").write_text(json.dumps({"kind": "town"}), encoding="utf-8")
    contents = {path: c for path, c, _ in data_readme.rows(config, data)}
    assert contents["`labor/unemployment.json`"] == "Monthly unemployment rate for the town, with the statewide rate"


def test_every_state_package_has_its_sources():
    """A state added under pipeline/states/ needs its rows here, or its towns' figures go uncredited."""
    assert set(data_readme.STATE_SOURCES) == set(states.PACKAGES)


def test_written_once_unless_forced(tmp_path):
    config = load_config("gloucester")
    data = data_folder(tmp_path, "meetings/meetings.json")
    path = data_readme.write(config, data)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Data\n") and "| `meetings/meetings.json` |" in text
    # Every row is a row of the table: three cells, whatever its text holds.
    table = [line for line in text.splitlines() if line.startswith("| ")]
    assert all(line.count(" | ") == 2 for line in table[2:])
    path.write_text("Written by hand.\n", encoding="utf-8")
    assert data_readme.write(config, data) is None
    assert path.read_text(encoding="utf-8") == "Written by hand.\n"
    assert data_readme.write(config, data, force=True) == path
    assert path.read_text(encoding="utf-8") == text


def test_capitalized():
    assert data_readme.capitalized("[the City of Bristol (2022)](https://example.org)") == \
        "[The City of Bristol (2022)](https://example.org)"
    assert data_readme.capitalized("the Internet Archive") == "The Internet Archive"


STORE_INTRO = ("Collected by the site's daily run, and kept in the network's town data bucket rather than in git: only "
               "this file\nand `static/` are in the repository. Records are never deleted; changes over time are kept "
               "in each record.")
GIT_INTRO = ("Collected by the site's daily run. Records are never deleted; changes over time are kept in each record "
             "and in\ngit history.")


def test_the_first_paragraph_says_where_the_records_are_kept(tmp_path):
    config = load_config("gloucester")
    data = data_folder(tmp_path, "meetings/meetings.json")
    assert data_readme.text(config, data).startswith(f"# Data\n\n{GIT_INTRO}\n\n| Path |")
    for mode, expected in (("store", STORE_INTRO), ("both", GIT_INTRO), ("git", GIT_INTRO)):
        config["town_data"] = {"mode": mode}
        assert data_readme.intro(config) == expected
    # A section that isn't a table is no store town's (the run's own reading of it fails the town).
    config["town_data"] = "store"
    assert data_readme.intro(config) == GIT_INTRO


def test_a_store_town_is_written_only_from_a_pulled_folder(tmp_path):
    from pipeline import town_data
    config = load_config("gloucester")
    config["town_data"] = {"mode": "store"}
    data = data_folder(tmp_path)
    with pytest.raises(SystemExit, match="no finished pull"):
        data_readme.write(config, data)
    assert not (data / data_readme.FILE).exists()
    (data / "meetings").mkdir()
    (data / "meetings/meetings.json").write_text("{}", encoding="utf-8")
    town_data.write_mark(data, {"daily": "etag"})
    written = data_readme.write(config, data)
    text = written.read_text(encoding="utf-8")
    assert text.startswith(f"# Data\n\n{STORE_INTRO}\n")
    assert "`meetings/meetings.json`" in text


def test_intro_rewrites_only_the_first_paragraph(tmp_path):
    config = load_config("gloucester")
    data = data_folder(tmp_path, "meetings/meetings.json")
    path = data_readme.write(config, data)
    path.write_text(path.read_text(encoding="utf-8") + "\nWritten by hand.\n", encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    assert data_readme.rewrite_intro(config, data) is None
    config["town_data"] = {"mode": "store"}
    assert data_readme.rewrite_intro(config, data) == path
    after = path.read_text(encoding="utf-8")
    assert after == before.replace(GIT_INTRO, STORE_INTRO)
    assert data_readme.rewrite_intro(config, data) is None


def test_intro_rewrites_an_older_hand_written_paragraph(tmp_path):
    config = load_config("gloucester")
    config["town_data"] = {"mode": "store"}
    data = data_folder(tmp_path)
    rest = "| Path | Contents | Source and license |\n|---|---|---|\n| a | b | c |\n\nA note.\n"
    (data / data_readme.FILE).write_text(
        "# Data\n\nCollected daily by the network's workflow.\nRecords are never deleted; changes over time are kept in\n"
        f"each record and in git history.\n  \n{rest}", encoding="utf-8")
    data_readme.rewrite_intro(config, data)
    assert (data / data_readme.FILE).read_text(encoding="utf-8") == f"# Data\n\n{STORE_INTRO}\n\n{rest}"


def test_intro_leaves_a_readme_whose_first_block_isnt_a_paragraph(tmp_path):
    config = load_config("gloucester")
    config["town_data"] = {"mode": "store"}
    data = data_folder(tmp_path)
    path = data / data_readme.FILE
    for text in ("# Data\n\n| Path | Contents |\n|---|---|\n| a | b |\n\nA note.\n", "# Data\n", "Data\n\nA paragraph.\n",
                 "# Data\nA line.\n\nA paragraph.\n", "# Data\n\n<!-- A comment. -->\n"):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(SystemExit, match="left as it is"):
            data_readme.rewrite_intro(config, data)
        assert path.read_text(encoding="utf-8") == text
    path.unlink()
    with pytest.raises(SystemExit, match="isn't there"):
        data_readme.rewrite_intro(config, data)


def test_force_refuses_a_store_town_without_a_pull(tmp_path):
    config = load_config("gloucester")
    data = data_folder(tmp_path, "meetings/meetings.json")
    path = data_readme.write(config, data)
    before = path.read_text(encoding="utf-8")
    config["town_data"] = {"mode": "store"}
    with pytest.raises(SystemExit, match="no finished pull"):
        data_readme.write(config, data, force=True)
    assert path.read_text(encoding="utf-8") == before
