"""Searching a state's base and delta (pipeline/state_query.py), and the state search functions
(pipeline/state_search_lambda.py)."""

import io
import json
import sys
import types

import pytest

from pipeline import state_query as sq
from pipeline import state_search as ss
from pipeline import state_search_lambda as sl
from tests.test_state_search import TEXTS, A, B, C, D, entry, town

E = "e" * 64
TEXTS = {**TEXTS, E: "Budget budget budget: the finance committee's budget review, budget lines one by one."}


def files_at(folder, night):
    """Town files for a night: {slug: path}."""
    sub = folder / night
    sub.mkdir(exist_ok=True)
    if night == "base":
        return {"alpha-ma": town(sub, "alpha-ma", [entry("a1", A), entry("a2", B, date="2026-11-02")], TEXTS),
                "beta-ma": town(sub, "beta-ma", [entry("b1", C, date="2026-10-05"),
                                                 entry("b2", B, board="School Committee", date="2026-11-20")], TEXTS)}
    # The next nights: a2 re-dated, a3 new (most about budget), b1 gone, gamma new.
    return {"alpha-ma": town(sub, "alpha-ma", [entry("a1", A), entry("a2", B, date="2026-12-10"),
                                               entry("a3", E, date="2026-12-12")], TEXTS),
            "beta-ma": town(sub, "beta-ma", [entry("b2", B, board="School Committee", date="2026-11-20")], TEXTS),
            "gamma-ma": town(sub, "gamma-ma", [entry("g1", D, date="2026-12-11")], TEXTS)}


def name(about):
    return f"{about['state'].lower()}-{about['kind']}-{about['digest']}.sqlite"


@pytest.fixture
def state(tmp_path):
    """A mounted folder with MA's base and delta published, and the full rebuild of tonight's towns for checking."""
    mount = tmp_path / "mount"
    mount.mkdir()
    base, manifest = ss.build_base(tmp_path / "b.sqlite", "ma", files_at(tmp_path, "base"), [])
    (tmp_path / "b.sqlite").rename(mount / name(base))
    tonight = files_at(tmp_path, "tonight")
    delta = ss.build_delta(tmp_path / "d.sqlite", "ma", manifest, tonight, [])
    (tmp_path / "d.sqlite").rename(mount / name(delta))
    sl.publish(mount, "ma", name(base), name(delta), 1000.0)
    full, _ = ss.build_base(tmp_path / "full.sqlite", "ma", tonight, [])
    return mount, tmp_path / "full.sqlite", base, delta


def run(mount, text, **kw):
    """The listings and their count."""
    return search3(mount, text, **kw)[:2]


def search3(mount, text, **kw):
    """The listings, their count and the towns."""
    files = sq.StateFiles(mount)
    db, stats = files.get("ma")
    from pipeline.meetings_query import _has_all
    return sq.search(db, stats, text, kw.get("towns"), kw.get("kind"), kw.get("start"), kw.get("end"),
                     kw.get("board", []), kw.get("sort", "newest"), kw.get("limit", 20), _has_all,
                     town_limit=kw.get("town_limit", sq.BY_TOWN_LIMIT))


def keys(found):
    return [(r["town"], r["key"]) for r in found]


def test_newest_merges_base_and_delta_without_gone(state):
    mount, *_ = state
    found, total = run(mount, "budget")
    # a2 shows once, with its new date, from the delta; b1 (gone) doesn't show.
    assert keys(found) == [("alpha-ma", "a3"), ("alpha-ma", "a2"), ("beta-ma", "b2")]
    assert [r["date"] for r in found] == ["2026-12-12", "2026-12-10", "2026-11-20"]
    assert total == 3
    assert "«budget»" in found[0]["excerpt"].lower() or "«Budget»" in found[0]["excerpt"]


def test_matches_what_one_file_of_tonight_finds(state):
    mount, full, *_ = state
    for text in ("budget", "the", "snow", '"public hearing"', "school budget", "snow OR budget", "school OR hearing"):
        found, total = run(mount, text)
        db = sq.sqlite3.connect(full)
        want = db.execute("SELECT count(*) FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid "
                          "WHERE fulltext MATCH ?", (sq.guarded_query(text),)).fetchone()[0]
        db.close()
        assert total == want, text


def test_best_match_ranks_delta_rows_as_one_file_would(state):
    mount, full, *_ = state
    found, _ = run(mount, "budget", sort="best match")
    db = sq.sqlite3.connect(full)
    want = [r[0] for r in db.execute(
        "SELECT w.slug || '/' || e.key FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid "
        "JOIN towns w ON w.id = e.town_id WHERE fulltext MATCH ? ORDER BY bm25(fulltext)", ('"budget"*',))]
    db.close()
    assert [f"{t}/{k}" for t, k in keys(found)] == want
    # The text that says budget most comes first, though it's only in the delta.
    assert keys(found)[0] == ("alpha-ma", "a3")


def test_best_match_of_an_or_search_ranks_delta_rows_as_one_file_would(state):
    mount, full, *_ = state
    text = "snow OR budget"
    found, _ = run(mount, text, sort="best match")
    db = sq.sqlite3.connect(full)
    want = [r[0] for r in db.execute(
        "SELECT w.slug || '/' || e.key FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid "
        "JOIN towns w ON w.id = e.town_id WHERE fulltext MATCH ? ORDER BY bm25(fulltext)", (sq.guarded_query(text),))]
    db.close()
    assert [f"{t}/{k}" for t, k in keys(found)] == want


def test_by_town_counts_every_match_of_each_town_with_its_dates_and_best_match(state):
    mount, full, *_ = state
    _, _, (towns, matched) = search3(mount, "budget", limit=1)
    assert matched == 2
    # alpha: a2 (re-dated, from the delta) and a3 (new); beta: b2 only, b1 being gone.
    assert [(t["town"], t["count"], t["newest"], t["oldest"]) for t in towns] == [
        ("alpha-ma", 2, "2026-12-12", "2026-12-10"), ("beta-ma", 1, "2026-11-20", "2026-11-20")]
    # Each town's best is the one a single file of tonight ranks first for it.
    db = sq.sqlite3.connect(full)
    for t in towns:
        want = db.execute(
            "SELECT e.key FROM fulltext JOIN entries e ON e.text_id = fulltext.rowid JOIN towns w ON w.id = e.town_id "
            "WHERE fulltext MATCH ? AND w.slug = ? ORDER BY bm25(fulltext) LIMIT 1", ('"budget"*', t["town"])).fetchone()
        assert t["best"]["key"] == want[0] and "town" not in t["best"] and "excerpt" not in t["best"]
    db.close()
    assert [t["town"] for t in search3(mount, "budget", towns=["beta-ma"])[2][0]] == ["beta-ma"]
    # The first town_limit towns, and all of them counted.
    few, matched = search3(mount, "budget", town_limit=1)[2]
    assert [t["town"] for t in few] == ["alpha-ma"] and matched == 2


@pytest.mark.parametrize("left", [0, 1])
def test_by_town_comes_after_the_excerpts_and_is_left_out_where_time_runs_out(state, monkeypatch, left):
    """The page and its excerpts are made first; by_town has what time is left, and is interrupted when it runs out
    (left 1: a check that there's time, then the clock past the deadline at the first progress step)."""
    mount, *_ = state
    clock = {"after": None}
    real = sq.document_search._excerpts

    def excerpts(query, texts, deadline):
        got = real(query, texts, deadline)
        clock["after"] = left
        return got

    def now():
        if clock["after"] is None:
            return 0.0
        if clock["after"] > 0:
            clock["after"] -= 1
            return 0.0
        return 1e9

    monkeypatch.setattr(sq.document_search, "_excerpts", excerpts)
    monkeypatch.setattr(sq.time, "monotonic", now)
    monkeypatch.setattr(sq, "PROGRESS_STEPS", 1)
    found, total, towns = search3(mount, "budget")
    assert total == 3 and len(found) == 3 and towns is None
    assert all("«budget»" in r["excerpt"] for r in found)


def test_rescore_matches_bm25_for_a_phrase():
    db = sq.sqlite3.connect(":memory:")
    db.execute(f"CREATE VIRTUAL TABLE fulltext USING fts5(text, tokenize='{sq.TOKENIZER}')")
    rows = {1: "The budget hearings were held.", 2: "Public hearing on the school budget", 3: "nothing here at all",
            4: "council council council moratorium", 5: "the council discussed a zoning moratorium"}
    db.executemany("INSERT INTO fulltext (rowid, text) VALUES (?, ?)", rows.items())
    db.execute("ATTACH ':memory:' AS d")
    for phrase in ('"public hearing"', '"budget"*', '"public hearing" AND "budget"*',
                   # A row with an alternative's words but not all of them: those count nothing in bm25().
                   sq.guarded_query("council zoning OR moratorium"), sq.guarded_query("budget OR council moratorium"),
                   sq.guarded_query("council OR council moratorium")):
        want = dict(db.execute("SELECT rowid, bm25(fulltext) FROM fulltext WHERE fulltext MATCH ?", (phrase,)))
        got = sq.rescore(db, phrase, {r: rows[r] for r in want}, {})
        assert got == pytest.approx(want, rel=1e-9, abs=1e-12), phrase


def test_filters(state):
    mount, *_ = state
    assert keys(run(mount, "budget", towns=["beta-ma"])[0]) == [("beta-ma", "b2")]
    assert keys(run(mount, "budget", start="2026-12-11")[0]) == [("alpha-ma", "a3")]
    assert keys(run(mount, "budget", board=["school"])[0]) == [("beta-ma", "b2")]
    assert run(mount, "budget", kind="agenda") == ([], 0)
    assert search3(mount, "budget", kind="agenda")[2] == ([], 0)


def test_short_words_are_whole_words():
    assert sq.guarded_query("a th budget") == '"a" AND "th" AND "budget"*'


def test_too_long(state, monkeypatch):
    mount, *_ = state
    monkeypatch.setattr(sq, "PROGRESS_STEPS", 1)
    files = sq.StateFiles(mount)
    db, stats = files.get("ma")
    with pytest.raises(sq.SearchTooLong):
        sq.search(db, stats, "the", None, None, None, None, [], "newest", 20, lambda *a: True, seconds=-1)


def test_a_new_pointer_reopens(state, tmp_path):
    mount, full, base, delta = state
    files = sq.StateFiles(mount)
    first, _ = files.get("ma")
    assert files.get("ma")[0] is first
    # The full rebuild published as a new base with no delta: the old files are kept for the grace.
    tonight = {p.stem: p for p in (tmp_path / "tonight").glob("*.sqlite")}
    about, _ = ss.build_base(tmp_path / "again.sqlite", "ma", tonight, [])
    (tmp_path / "again.sqlite").rename(mount / name(about))
    pointer = sl.publish(mount, "ma", name(about), None, 2000.0)
    assert set(pointer["retired"]) == {name(base), name(delta)}
    db, stats = files.get("ma")
    assert db is not first
    found, total, _ = sq.search(db, stats, "budget", None, None, None, None, [], "newest", 20, lambda *a: True)
    assert total == 3 and keys(found)[0] == ("alpha-ma", "a3")
    # An hour on, the next publish deletes them.
    sl.publish(mount, "ma", name(about), None, 2000.0 + sl.GRACE_SECONDS)
    assert not (mount / name(base)).exists() and not (mount / name(delta)).exists()
    assert (mount / name(about)).exists()


def test_search_handler(state, monkeypatch):
    mount, *_ = state
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(mount))
    monkeypatch.setattr(sl, "_files", None)
    answer = sl.search({"state": "MA", "query": "budget", "limit": 2})
    assert answer["total"] == 3 and [r["key"] for r in answer["results"]] == ["a3", "a2"]
    assert [(t["town"], t["count"]) for t in answer["by_town"]] == [("alpha-ma", 2), ("beta-ma", 1)]
    assert answer["towns_matched"] == 2 and answer["alternatives"] is True
    one = sl.search({"state": "MA", "query": "budget", "limit": 2, "town_limit": 1})
    assert [t["town"] for t in one["by_town"]] == ["alpha-ma"] and one["towns_matched"] == 2
    assert sl.search({"state": "MA", "query": "x" * 1001})["reason"] == "request"
    # The words the meetings server takes, and no more: in the query, its alternatives' together, and in the board.
    eight = " OR ".join(f"budget w{n}" for n in range(8))
    assert sl.search({"state": "MA", "query": eight})["alternatives"] is True
    refused = sl.search({"state": "MA", "query": eight + " more"})
    assert refused["reason"] == "request" and "query takes at most 16 words" in refused["error"]
    refused = sl.search({"state": "MA", "query": "budget", "board": "planning " * 17})
    assert refused["reason"] == "request" and "board takes at most 16 words" in refused["error"]
    for town_limit in (0, sl.MAX_TOWNS + 1, True, "5"):
        assert sl.search({"state": "MA", "query": "budget", "town_limit": town_limit})["reason"] == "request"
    assert sl.search({"state": "MA", "query": "x", "limit": 500})["reason"] == "request"
    assert sl.search({"state": "Massachusetts"})["reason"] == "request"
    assert sl.search({"state": "ct", "query": "budget"})["reason"] == "unavailable"
    # How long it may run: the caller's limit, within the function's own.
    assert sl.search({"state": "MA", "query": "budget", "seconds": 5})["total"] == answer["total"]
    for seconds in (0, -1, 16, True, "5"):
        assert sl.search({"state": "MA", "query": "budget", "seconds": seconds})["reason"] == "request"


def test_pointer_checks(tmp_path):
    (tmp_path / "ma.json").write_text(json.dumps({"format": sq.POINTER_FORMAT, "version": 1, "base": "../x"}))
    with pytest.raises(sq.StateFileError):
        sq.read_pointer(tmp_path, "ma")
    (tmp_path / "ma.json").write_text("{")
    with pytest.raises(sq.StateFileError):
        sq.read_pointer(tmp_path, "ma")


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def download_file(self, bucket, key, path):
        with open(path, "wb") as f:
            f.write(self.objects[key])


def test_load_copies_checks_and_publishes(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    base, manifest = ss.build_base(staging / "b.sqlite", "ma", files_at(tmp_path, "base"), [])
    delta = ss.build_delta(staging / "d.sqlite", "ma", manifest, files_at(tmp_path, "tonight"), [])
    objects = {f"statesearch/ma/{name(base)}": (staging / "b.sqlite").read_bytes(),
               f"statesearch/ma/{name(delta)}": (staging / "d.sqlite").read_bytes(),
               "statesearch/ma/staged.json": json.dumps({"format": sl.STAGED_FORMAT, "version": 1, "state": "MA",
                                                         "base": name(base), "delta": name(delta)}).encode()}
    mount = tmp_path / "mount"
    mount.mkdir()
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(mount))
    monkeypatch.setenv("STATE_SEARCH_BUCKET", "staging-bucket")
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: FakeS3(objects)))
    event = {"Records": [{"s3": {"bucket": {"name": "staging-bucket"},
                                 "object": {"key": "statesearch/ma/staged.json"}}}]}
    out = sl.load(event)
    assert out["loaded"][0]["copied"] == [name(base), name(delta)]
    assert sq.read_pointer(mount, "ma")["delta"] == name(delta)
    # Again: nothing copied, the same pointer.
    assert sl.load(event)["loaded"][0]["copied"] == []
    # A file that isn't what its name says is refused, and the pointer stays.
    objects["statesearch/ma/staged.json"] = json.dumps({"format": sl.STAGED_FORMAT, "version": 1, "state": "MA",
                                                        "base": name(base), "delta": "ma-delta-" + "0" * 64 + ".sqlite"}
                                                       ).encode()
    objects["statesearch/ma/ma-delta-" + "0" * 64 + ".sqlite"] = (staging / "d.sqlite").read_bytes()
    with pytest.raises(ValueError):
        sl.load(event)
    assert sq.read_pointer(mount, "ma")["delta"] == name(delta)
    # Another bucket's, or another key's, event is passed over.
    other = {"Records": [{"s3": {"bucket": {"name": "x"}, "object": {"key": "statesearch/ma/staged.json"}}}]}
    assert sl.load(other) == {"loaded": []}


def test_a_name_that_comes_back_is_never_deleted(tmp_path):
    base = "ma-base-" + "1" * 64 + ".sqlite"
    d1, d2 = "ma-delta-" + "2" * 64 + ".sqlite", "ma-delta-" + "3" * 64 + ".sqlite"
    for n in (base, d1, d2):
        (tmp_path / n).write_bytes(b"x")
    sl.publish(tmp_path, "ma", base, d1, 0.0)
    sl.publish(tmp_path, "ma", base, d2, 86400.0)
    pointer = sl.publish(tmp_path, "ma", base, d1, 2 * 86400.0)
    assert pointer["delta"] == d1 and (tmp_path / d1).exists()
    assert d1 not in pointer["retired"] and d2 in pointer["retired"]


def test_an_unreadable_pointer_lets_nothing_go(tmp_path):
    old = "ma-base-" + "1" * 64 + ".sqlite"
    new = "ma-base-" + "2" * 64 + ".sqlite"
    for n in (old, new):
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "ma.json").write_text("{torn")
    sl.publish(tmp_path, "ma", new, None, 10 * sl.GRACE_SECONDS + 1e9)
    assert (tmp_path / old).exists()


def test_base_sizes_are_fts5s_own(state):
    mount, *_ = state
    db, stats = sq.StateFiles(mount).get("ma")
    rows, avg = sq.base_sizes(db, stats)
    sizes = [sq._varints(s)[0] for (s,) in db.execute("SELECT sz FROM main.fulltext_docsize")]
    assert (rows, avg) == (len(sizes), sum(sizes) / len(sizes))


def test_an_empty_town_filter_finds_nothing(state, monkeypatch):
    mount, *_ = state
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(mount))
    monkeypatch.setattr(sl, "_files", None)
    assert sl.search({"state": "ma", "query": "budget", "towns": []}) == {"total": 0, "results": [],
                                                                               "alternatives": True}


def test_a_failed_connection_is_opened_again(state, monkeypatch):
    mount, *_ = state
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(mount))
    monkeypatch.setattr(sl, "_files", None)
    assert sl.search({"state": "ma", "query": "budget"})["total"] == 3
    sl._files.get("ma")[0].close()
    assert sl.search({"state": "ma", "query": "budget"})["reason"] == "unavailable"
    assert sl.search({"state": "ma", "query": "budget"})["total"] == 3


def test_by_town_gives_a_best_match_for_a_town_found_only_in_the_delta_past_its_candidates(state, monkeypatch):
    mount, *_ = state
    monkeypatch.setattr(sq, "DELTA_CANDIDATES", 0)
    towns, matched = search3(mount, "budget")[2]
    # alpha-ma's matches are both in the delta (a2 re-dated, a3 new), and none was a candidate.
    alpha = next(t for t in towns if t["town"] == "alpha-ma")
    assert matched == 2 and alpha["best"]["key"] in {"a2", "a3"}
