"""A state's search files merged from its towns' (pipeline/state_search.py): the base, its manifest, and the delta."""

import sqlite3

import pytest

from pipeline import fulltext_index as fi
from pipeline import state_search as ss

A, B, C, D = "a" * 64, "b" * 64, "c" * 64, "d" * 64


def entry(key, sha, date="2026-12-01", board="Planning Board", kind="minutes"):
    return {"key": key, "sha256": sha, "text": "x", "meeting": key, "kind": kind, "date": date, "board": board,
            "title": board, "pdf": f"pdf/{sha}.pdf", "text_from": "layout", "source_url": f"https://t.example/{key}"}


def town(folder, slug, entries, texts):
    path = folder / f"{slug}.sqlite"
    fi.build(path, slug, entries, texts, "2026-12-14T03:00:00-05:00", fi.digest(entries))
    return path


TEXTS = {A: "The planning board heard the solar bylaw.", B: "The school committee voted the budget.",
         C: "A public hearing on the budget was continued.", D: "Snow removal contract awarded."}


def rows(path, sql):
    db = sqlite3.connect(path)
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


@pytest.fixture
def two_towns(tmp_path):
    files = {"alpha-ma": town(tmp_path, "alpha-ma", [entry("a1", A), entry("a2", B)], TEXTS),
             "beta-ma": town(tmp_path, "beta-ma", [entry("b1", C), entry("b2", B, board="School Committee")], TEXTS)}
    return tmp_path, files


def test_base_merges_towns_and_shares_texts(two_towns):
    folder, files = two_towns
    problems = []
    about, manifest = ss.build_base(folder / "base.sqlite", "ma", files, problems, built_at="2026-12-15T08:00:00+00:00")
    assert problems == []
    assert (about["kind"], about["state"], about["towns"], about["entries"], about["documents"]) == ("base", "MA", 2, 4, 3)
    assert set(manifest["towns"]) == {"alpha-ma", "beta-ma"}
    assert set(manifest["towns"]["alpha-ma"]) == {"a1", "a2"}
    assert manifest["digest"] == about["digest"]
    found = rows(folder / "base.sqlite", "SELECT w.slug, e.key FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid "
                                         "JOIN towns w ON w.id = e.town_id WHERE fulltext MATCH 'budget' ORDER BY 1, 2")
    assert found == [("alpha-ma", "a2"), ("beta-ma", "b1"), ("beta-ma", "b2")]
    assert rows(folder / "base.sqlite", "SELECT count(*) FROM gone") == [(0,)]
    assert ss.read_manifest(ss.manifest_bytes(manifest)) == manifest


def test_digest_depends_on_towns_only(two_towns):
    folder, files = two_towns
    one, _ = ss.build_base(folder / "1.sqlite", "ma", files, [])
    two, _ = ss.build_base(folder / "2.sqlite", "ma", dict(reversed(list(files.items()))), [])
    assert one["digest"] == two["digest"]
    three, _ = ss.build_base(folder / "3.sqlite", "ma", {"alpha-ma": files["alpha-ma"]}, [])
    assert three["digest"] != one["digest"]


def test_delta_holds_changes_and_gone(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    # alpha: a1 unchanged, a2 re-dated (changed), a3 new. beta: b1 removed, b2 unchanged. gamma: new town.
    (folder / "night").mkdir()
    files["alpha-ma"] = town(folder / "night", "alpha-ma",
                             [entry("a1", A), entry("a2", B, date="2026-12-02"), entry("a3", D)], TEXTS)
    files["beta-ma"] = town(folder / "night", "beta-ma", [entry("b2", B, board="School Committee")], TEXTS)
    files["gamma-ma"] = town(folder / "night", "gamma-ma", [entry("g1", C)], TEXTS)
    about = ss.build_delta(folder / "delta.sqlite", "ma", manifest, files, [])
    assert (about["kind"], about["base"], about["gone"]) == ("delta", manifest["digest"], 2)
    got = rows(folder / "delta.sqlite", "SELECT w.slug, e.key, e.date FROM entries e JOIN towns w ON w.id = e.town_id "
                                        "ORDER BY 1, 2")
    assert got == [("alpha-ma", "a2", "2026-12-02"), ("alpha-ma", "a3", "2026-12-01"), ("gamma-ma", "g1", "2026-12-01")]
    assert rows(folder / "delta.sqlite", "SELECT town, key FROM gone ORDER BY 1, 2") == [("alpha-ma", "a2"),
                                                                                         ("beta-ma", "b1")]
    assert rows(folder / "delta.sqlite", "SELECT rowid FROM fulltext WHERE fulltext MATCH 'snow'") != []


def test_delta_of_unchanged_towns_is_empty(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    about = ss.build_delta(folder / "delta.sqlite", "ma", manifest, files, [])
    assert (about["entries"], about["gone"], about["documents"]) == (0, 0, 0)


def test_town_dropped_is_gone_but_unreadable_town_is_kept(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    bad = folder / "broken.sqlite"
    bad.write_bytes(b"not a database")
    problems = []
    about = ss.build_delta(folder / "dropped.sqlite", "ma", manifest, {"alpha-ma": files["alpha-ma"]}, problems)
    assert (about["gone"], problems) == (2, [])
    about = ss.build_delta(folder / "kept.sqlite", "ma", manifest, {"alpha-ma": files["alpha-ma"], "beta-ma": bad},
                           problems)
    assert about["gone"] == 0
    assert problems and problems[0].startswith("beta-ma:")


def test_town_file_of_another_format_is_left_out(two_towns):
    folder, files = two_towns
    db = sqlite3.connect(files["beta-ma"])
    db.execute("UPDATE meta SET value = '9' WHERE key = 'version'")
    db.commit()
    db.close()
    problems = []
    about, manifest = ss.build_base(folder / "base.sqlite", "ma", files, problems)
    assert about["towns"] == 1 and list(manifest["towns"]) == ["alpha-ma"]
    assert "format publick-fulltext 9" in problems[0]


def test_delta_refuses_a_foreign_manifest(two_towns):
    folder, files = two_towns
    with pytest.raises(ValueError):
        ss.build_delta(folder / "d.sqlite", "ma", {"format": "x"}, files, [])


def test_cli_writes_base_manifest_and_delta(two_towns, capsys):
    folder, files = two_towns
    pairs = [f"{s}={p}" for s, p in files.items()]
    assert ss.main(["base", str(folder / "ma-base.sqlite"), "ma", *pairs]) == 0
    assert (folder / "ma-base.manifest.json.gz").exists()
    assert ss.main(["delta", str(folder / "ma-delta.sqlite"), "ma", "--manifest",
                    str(folder / "ma-base.manifest.json.gz"), *pairs]) == 0
    assert '"kind": "delta"' in capsys.readouterr().out.splitlines()[-1]
