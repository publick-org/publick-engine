"""A state's search files merged from its towns' (pipeline/state_search.py): the base, its manifest, and the delta."""

import hashlib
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
    assert set(manifest["towns"]["alpha-ma"]["prints"]) == {"a1", "a2"}
    assert manifest["towns"]["alpha-ma"]["digest"] == ss.town_about(files["alpha-ma"])["digest"]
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


def test_only_a_removed_town_is_gone(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    problems = []
    missing = ss.build_delta(folder / "missing.sqlite", "ma", manifest, {"alpha-ma": files["alpha-ma"]}, problems)
    assert (missing["gone"], problems) == (0, [])
    removed = ss.build_delta(folder / "removed.sqlite", "ma", manifest, {"alpha-ma": files["alpha-ma"]}, problems,
                             removed={"beta-ma"})
    assert removed["gone"] == 2
    assert removed["digest"] != missing["digest"]


def test_unreadable_town_keeps_its_listings(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    bad = folder / "broken.sqlite"
    bad.write_bytes(b"not a database")
    problems = []
    about = ss.build_delta(folder / "kept.sqlite", "ma", manifest, {"alpha-ma": files["alpha-ma"], "beta-ma": bad},
                           problems)
    assert about["gone"] == 0
    assert problems and problems[0].startswith("beta-ma:")


def test_damaged_town_file_is_rolled_back_and_named(two_towns):
    folder, files = two_towns
    damaged = folder / "damaged.sqlite"
    damaged.write_bytes(files["beta-ma"].read_bytes())
    db = sqlite3.connect(damaged)
    db.execute("DROP TABLE entries")
    db.execute("CREATE TABLE entries (other TEXT)")
    db.commit()
    db.close()
    problems = []
    about, manifest = ss.build_base(folder / "base.sqlite", "ma", {**files, "beta-ma": damaged}, problems)
    assert (about["towns"], about["entries"], list(manifest["towns"])) == (1, 2, ["alpha-ma"])
    assert problems[0].startswith("beta-ma:")
    assert rows(folder / "base.sqlite", "SELECT slug FROM towns") == [("alpha-ma",)]


def test_files_are_finished_with_the_journal_off(two_towns, monkeypatch):
    # With the journal on, VACUUM and the full-text index's optimize keep a copy of what they replace in memory.
    folder, files = two_towns
    seen, finish = [], ss._finish

    def traced(db, about):
        ran = []
        db.set_trace_callback(ran.append)
        about = finish(db, about)
        db.set_trace_callback(None)
        seen.append((about["kind"], ran[0], "VACUUM" in ran, db.execute("PRAGMA journal_mode").fetchone()[0]))
        return about

    monkeypatch.setattr(ss, "_finish", traced)
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [], decisions={"alpha-ma": None})
    ss.build_delta(folder / "delta.sqlite", "ma", manifest, files, [], decisions={"alpha-ma": None})
    assert seen == [(kind, "PRAGMA journal_mode = OFF", True, "off") for kind in ("base", "delta")]
    assert rows(folder / "base.sqlite", "PRAGMA integrity_check") == [("ok",)]


def test_previous_delta_carries_towns_not_given(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    (folder / "n1").mkdir()
    alpha1 = town(folder / "n1", "alpha-ma", [entry("a1", A), entry("a9", D)], TEXTS)
    night1 = ss.build_delta(folder / "d1.sqlite", "ma", manifest, {"alpha-ma": alpha1}, [])
    assert (night1["entries"], night1["gone"]) == (1, 1)
    # Night 2: alpha not given (unchanged since night 1, or not readable): kept from night 1.
    night2 = ss.build_delta(folder / "d2.sqlite", "ma", manifest, {}, [], previous=folder / "d1.sqlite")
    assert (night2["entries"], night2["gone"]) == (1, 1)
    assert rows(folder / "d2.sqlite", "SELECT key FROM entries") == [("a9",)]
    # A delta of another base isn't carried from.
    problems = []
    other, _ = ss.build_base(folder / "other.sqlite", "ma", {"alpha-ma": files["alpha-ma"]}, [])
    ss.build_delta(folder / "d3.sqlite", "ma", {**manifest, "digest": other["digest"]}, {}, problems,
                   previous=folder / "d1.sqlite")
    assert "isn't one of this base" in problems[0]


def test_base_less_gone_plus_delta_is_tonight(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    (folder / "night").mkdir()
    tonight = {"alpha-ma": town(folder / "night", "alpha-ma", [entry("a1", C), entry("a3", D)], TEXTS),
               "beta-ma": town(folder / "night", "beta-ma",
                               [entry("b1", C), entry("b2", B, board="School Committee"), entry("b3", A)], TEXTS),
               "gamma-ma": town(folder / "night", "gamma-ma", [entry("g1", B)], TEXTS)}
    ss.build_delta(folder / "delta.sqlite", "ma", manifest, tonight, [])
    fresh, _ = ss.build_base(folder / "fresh.sqlite", "ma", tonight, [])
    listing = ("SELECT w.slug, e.key, t.sha256, t.text, e.date, e.board FROM entries e JOIN towns w ON w.id = e.town_id "
               "JOIN texts t ON t.id = e.text_id")
    gone = set(rows(folder / "delta.sqlite", "SELECT town, key FROM gone"))
    merged = {r for r in rows(folder / "base.sqlite", listing) if r[:2] not in gone}
    merged |= set(rows(folder / "delta.sqlite", listing))
    assert merged == set(rows(folder / "fresh.sqlite", listing))


def test_same_sha_read_two_ways_keeps_both_texts(tmp_path):
    a = dict(entry("a1", A), text_from="layout")
    b = dict(entry("b1", A), text_from="ocr")
    files = {"alpha-ma": town(tmp_path, "alpha-ma", [a], {A: "words as laid out"}),
             "beta-ma": town(tmp_path, "beta-ma", [b], {A: "wurds as scanned"})}
    ss.build_base(tmp_path / "base.sqlite", "ma", files, [])
    found = rows(tmp_path / "base.sqlite", "SELECT w.slug FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid "
                                          "JOIN towns w ON w.id = e.town_id WHERE fulltext MATCH 'wurds'")
    assert found == [("beta-ma",)]


def test_a_key_listed_twice_is_one_fingerprint(tmp_path):
    rows_ = [("k", A, "r", 1), ("k", B, "r", 2)]
    assert ss._fingerprints(rows_) == ss._fingerprints(list(reversed(rows_)))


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


HEAD = "meeting_date,board,kind,decision,meeting_url,minutes_url,source,recording_url,document_sha256\n"


def csv_of(*rows):
    """A decisions.csv: rows of (date, board, kind, decision)."""
    return (HEAD + "".join(f"{d},{b},{k},\"{t}\",https://x.example/m/{d}/,https://t.example/{d}.pdf,minutes,,{A}\n"
                           for d, b, k, t in rows)).encode()


def saved(folder, bodies):
    """decisions.csv bodies saved as the night's job saves them: slug: its file, or None for a site with none."""
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for n, (slug, body) in enumerate(bodies.items()):
        if body is not None:
            out[slug] = folder / f"{slug}-{n}-{len(list(folder.iterdir()))}.csv"
            out[slug].write_bytes(body)
        else:
            out[slug] = None
    return out


def decided(path, slug=None):
    sql = ("SELECT w.slug, x.meeting_date, x.decision, x.words FROM decisions x "
           "JOIN decision_towns w ON w.id = x.town_id ORDER BY x.id")
    return [r for r in rows(path, sql) if slug is None or r[0] == slug]


def test_base_holds_each_towns_decisions_and_its_digest(two_towns):
    folder, files = two_towns
    problems = []
    body = csv_of(("2026-12-01", "Select Board", "decided", "Approved the Solar Bylaw"))
    about, manifest = ss.build_base(folder / "base.sqlite", "ma", files, problems,
                                    decisions=saved(folder / "csv", {"alpha-ma": body, "beta-ma": None,
                                                                     "gamma-ma": b"\xff\xfe"}))
    assert decided(folder / "base.sqlite") == [("alpha-ma", "2026-12-01", "Approved the Solar Bylaw",
                                                "approved the solar bylaw select board")]
    # A site with no decisions.csv is held, with none; one that can't be read is named and left out.
    assert manifest["decisions"] == {"alpha-ma": hashlib.sha256(body).hexdigest(), "beta-ma": ss.NO_DECISIONS}
    assert about["decisions"] == 1 and problems == ["gamma-ma: its decisions.csv can't be read (UnicodeDecodeError)"]
    # The decisions are in the base's digest, so a base whose decisions change has another name.
    other, _ = ss.build_base(folder / "other.sqlite", "ma", files, [],
                             decisions=saved(folder / "csv", {"alpha-ma": None, "beta-ma": None}))
    plain, plain_manifest = ss.build_base(folder / "plain.sqlite", "ma", files, [])
    assert len({about["digest"], other["digest"], plain["digest"]}) == 3
    assert "decisions" not in plain_manifest and plain["decisions"] is None and decided(folder / "plain.sqlite") == []


def test_delta_holds_the_decisions_that_changed_and_carries_those_not_read(two_towns):
    folder, files = two_towns
    a1 = csv_of(("2026-12-01", "Select Board", "decided", "Approved the solar bylaw"))
    b1 = csv_of(("2026-11-01", "Planning Board", "decided", "Denied the subdivision"))
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [],
                                decisions=saved(folder / "csv", {"alpha-ma": a1, "beta-ma": b1}))
    # Night 1: alpha's decisions changed, beta's didn't, gamma's are new.
    a2 = csv_of(("2026-12-01", "Select Board", "decided", "Approved the solar bylaw"),
                ("2026-12-08", "Select Board", "decided", "Awarded the snow contract"))
    g1 = csv_of(("2026-12-02", "Council", "decided", "Adopted the budget"))
    d1 = ss.build_delta(folder / "d1.sqlite", "ma", manifest, files, [],
                        decisions=saved(folder / "csv", {"alpha-ma": a2, "beta-ma": b1, "gamma-ma": g1}))
    assert [(s, t) for s, _, t, _ in decided(folder / "d1.sqlite")] == [
        ("alpha-ma", "Approved the solar bylaw"), ("alpha-ma", "Awarded the snow contract"),
        ("gamma-ma", "Adopted the budget")]
    assert d1["decisions"] == 3
    # Night 2: alpha's can't be fetched (not given): kept from night 1; gamma's, read again, the same.
    d2 = ss.build_delta(folder / "d2.sqlite", "ma", manifest, files, [], previous=folder / "d1.sqlite",
                        decisions=saved(folder / "csv", {"beta-ma": b1, "gamma-ma": g1}))
    assert sorted(decided(folder / "d2.sqlite")) == sorted(decided(folder / "d1.sqlite"))
    assert d2["digest"] == d1["digest"]
    # Back to the base's: not in the delta.
    d3 = ss.build_delta(folder / "d3.sqlite", "ma", manifest, files, [], previous=folder / "d2.sqlite",
                        decisions=saved(folder / "csv", {"alpha-ma": a1, "beta-ma": b1, "gamma-ma": g1}))
    assert {s for s, *_ in decided(folder / "d3.sqlite")} == {"gamma-ma"} and d3["digest"] != d2["digest"]
    # A removed town's aren't carried.
    ss.build_delta(folder / "d4.sqlite", "ma", manifest, files, [], previous=folder / "d1.sqlite",
                   removed={"alpha-ma"}, decisions=saved(folder / "csv", {}))
    assert {s for s, *_ in decided(folder / "d4.sqlite")} == {"gamma-ma"}


def test_a_delta_of_a_base_without_decisions_holds_every_towns(two_towns):
    folder, files = two_towns
    _, manifest = ss.build_base(folder / "base.sqlite", "ma", files, [])
    a1 = csv_of(("2026-12-01", "Select Board", "decided", "Approved the solar bylaw"))
    ss.build_delta(folder / "d.sqlite", "ma", manifest, files, [],
                   decisions=saved(folder / "csv", {"alpha-ma": a1, "beta-ma": None}))
    assert rows(folder / "d.sqlite", "SELECT slug, digest FROM decision_towns ORDER BY 1") == [
        ("alpha-ma", hashlib.sha256(a1).hexdigest()), ("beta-ma", ss.NO_DECISIONS)]
