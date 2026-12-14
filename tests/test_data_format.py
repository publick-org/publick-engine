import ast
import json

import pytest

from pipeline import data_format, identity, meeting_store, network, recordings, summarize
from pipeline.data_format import FormatError

MEETINGS = {"planning-board-2026-10-19": {"id": "planning-board-2026-10-19", "title": "Planning Board"}}
LEDGER = {"town": "Bangor", "boards": {}, "meetings": {"m1": {"board": "Planning Board", "listings": ["l1"]}}}
RECORD = {"headline": "A headline", "summary": "Some text.", "kind": "agenda", "prompt_version": 5}


def file_of(kind, data_dir):
    return {"meetings": data_dir / "meetings" / "meetings.json", "recordings": recordings.path(data_dir),
            "identities": data_dir / "meetings" / identity.LEDGER, "run": data_dir / network.RUN_RECORD,
            "summary": summarize.summaries_dir(data_dir) / "abc.json"}[kind]


def save_through_engine(kind, data_dir, data):
    """Save a kind's data as the engine does, through the module that owns its file."""
    if kind == "meetings":
        data_format.save("meetings", file_of(kind, data_dir), data)  # save_store() also places listings
    elif kind == "recordings":
        recordings.save(data_dir, data)
    elif kind == "identities":
        identity.save(data_dir, data)
    elif kind == "run":
        data_format.save("run", file_of(kind, data_dir), data)
    else:
        summarize.Records(data_dir).save("abc", data)


def load_through_engine(kind, data_dir):
    if kind == "meetings":
        return meeting_store.load_store(data_dir)
    if kind == "recordings":
        return recordings.load(data_dir)
    if kind == "identities":
        return identity.load(data_dir)
    if kind == "run":
        return network.folder_record(data_dir)
    return summarize.Records(data_dir).get("abc")


DATA = {"meetings": MEETINGS, "recordings": {"youtube-1": {"id": "youtube-1", "seconds": 3600}},
        "identities": LEDGER, "run": {"town": "bangor", "ok": True, "steps": []}, "summary": RECORD}


def test_every_kind_has_a_format_and_a_file_layout():
    assert set(data_format.CURRENT) == set(DATA) == set(data_format.UPGRADES) == set(data_format.FILES)
    for kind, data in DATA.items():
        assert json.loads(data_format.dumps(kind, data)) == data_format.stamped(kind, data)


@pytest.mark.parametrize("kind", ["identities", "run", "summary"])
def test_a_record_is_saved_with_its_format_and_read_without_it(tmp_path, kind):
    save_through_engine(kind, tmp_path, dict(DATA[kind]))
    saved = json.loads(file_of(kind, tmp_path).read_text())
    assert saved == {"format": 1, **DATA[kind]}
    assert load_through_engine(kind, tmp_path) == DATA[kind]


@pytest.mark.parametrize("kind", ["meetings", "recordings"])
def test_a_map_of_entries_carries_no_format_key_at_format_1(tmp_path, kind):
    # An engine from before formats reads every value of the map as an entry, so a key there would break it.
    save_through_engine(kind, tmp_path, dict(DATA[kind]))
    assert json.loads(file_of(kind, tmp_path).read_text()) == DATA[kind]
    assert load_through_engine(kind, tmp_path) == DATA[kind]


def test_files_are_laid_out_as_before(tmp_path):
    """Apart from the "format" key, each kind's file is the text the engine wrote before."""
    before = {
        "meetings": json.dumps(MEETINGS, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        "identities": json.dumps(LEDGER, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
        "run": json.dumps(DATA["run"], indent=2) + "\n",
        "summary": json.dumps(RECORD, indent=2, ensure_ascii=False) + "\n",
        "recordings": json.dumps(DATA["recordings"], indent=2, ensure_ascii=False) + "\n",
    }
    for kind, text in before.items():
        assert data_format.dumps(kind, json.loads(text)).replace('  "format": 1,\n', "").replace(
            ' "format": 1,\n', "") == text


def test_a_file_with_no_format_is_format_1():
    assert data_format.format_of("run", {"town": "bangor"}) == 1
    assert data_format.format_of("meetings", {}) == 1
    # A meeting whose id is "format" is an entry, not a format number.
    assert data_format.format_of("meetings", {"format": {"id": "format"}}) == 1
    # A number under the key is a format, never a meeting; one below 1 isn't one.
    assert data_format.format_of("meetings", {"format": 2}) == 2
    with pytest.raises(FormatError):
        data_format.format_of("meetings", {"format": 0})


@pytest.mark.parametrize("kind", sorted(data_format.CURRENT))
def test_an_engine_rolled_back_onto_newer_data_refuses_it(tmp_path, monkeypatch, kind):
    """A newer engine (one format up) saves a town's file; the engine before it, rolled back onto the town,
    refuses to read it, naming the file and both formats, rather than read a layout it doesn't know."""
    known = data_format.CURRENT[kind]
    with monkeypatch.context() as newer:
        newer.setitem(data_format.CURRENT, kind, known + 1)
        save_through_engine(kind, tmp_path, dict(DATA[kind]))
    assert data_format.CURRENT[kind] == known
    with pytest.raises(FormatError) as refused:
        load_through_engine(kind, tmp_path)
    message = str(refused.value)
    path = file_of(kind, tmp_path)
    assert str(path) in message and f"format {known + 1}" in message and f"format {known}" in message
    assert (refused.value.found, refused.value.known) == (known + 1, known)
    # Nothing was written over it.
    assert json.loads(path.read_text())["format"] == known + 1


def test_a_newer_record_is_refused_not_taken_for_a_missing_one(tmp_path):
    # Not a ValueError, which some readers take for a file that can't be read, and so for one to make again.
    assert not issubclass(FormatError, ValueError)


def test_an_older_format_is_upgraded_as_it_is_read(tmp_path, monkeypatch):
    path = tmp_path / "run.json"
    path.write_text(json.dumps({"town": "bangor", "ok": True}))  # format 1: no key
    monkeypatch.setitem(data_format.CURRENT, "run", 3)
    monkeypatch.setitem(data_format.UPGRADES, "run", {1: lambda d: {**d, "two": True},
                                                      2: lambda d: {**d, "three": d["two"]}})
    assert data_format.load("run", path) == {"town": "bangor", "ok": True, "two": True, "three": True}
    data_format.save("run", path, data_format.load("run", path))
    assert json.loads(path.read_text())["format"] == 3


def test_a_format_that_is_not_a_number_is_refused(tmp_path):
    path = tmp_path / "run.json"
    path.write_text(json.dumps({"format": "2", "town": "bangor"}))
    with pytest.raises(FormatError, match="not a format number"):
        data_format.load("run", path)




def _marks(node, tainted) -> bool:
    """Whether an expression is, or is made from, a town's run record's path (RUN_RECORD, "run.json") or a value a
    function made from one."""
    for n in ast.walk(node):
        if (isinstance(n, ast.Name) and (n.id in tainted or n.id == "RUN_RECORD")
                or isinstance(n, ast.Attribute) and n.attr == "RUN_RECORD"
                or isinstance(n, ast.Constant) and n.value == "run.json"):
            return True
    return False


def _pairs(target, value):
    if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) \
            and len(target.elts) == len(value.elts):
        for t, v in zip(target.elts, value.elts, strict=True):
            yield from _pairs(t, v)
    else:
        yield target, value


def direct_run_record_reads(source: str) -> list[int]:
    """The lines of a module that parse a run record themselves: json.loads(), json.load(), read_json(), .read_text()
    or .read_bytes() given its path, or a name a function set from it (its path, or a body read from the bucket)."""
    found = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        tainted: set[str] = set()
        assigns = [a for a in ast.walk(fn) if isinstance(a, (ast.Assign, ast.AnnAssign, ast.NamedExpr))
                   and a.value is not None]
        if not any(_marks(a.value, ()) for a in assigns) and not _marks(fn, ()):
            continue
        while True:  # a name set from a name set from the path
            before = len(tainted)
            for a in assigns:
                for t in (a.targets if isinstance(a, ast.Assign) else [a.target]):
                    tainted.update(tt.id for tt, v in _pairs(t, a.value)
                                   if isinstance(tt, ast.Name) and _marks(v, tainted))
            if len(tainted) == before:
                break
        for c in ast.walk(fn):
            if not isinstance(c, ast.Call):
                continue
            f, args = c.func, list(c.args)
            if isinstance(f, ast.Attribute) and f.attr in ("read_text", "read_bytes"):
                args.append(f.value)
            elif not (isinstance(f, ast.Attribute) and f.attr in ("loads", "load")
                      and isinstance(f.value, ast.Name) and f.value.id == "json"
                      or isinstance(f, ast.Name) and f.id == "read_json"):
                continue
            if any(_marks(x, tainted) for x in args):
                found.append(c.lineno)
    return sorted(set(found))


def test_the_run_record_is_read_only_through_this_module():
    """Every reader of a town's run record goes through pipeline/data_format.py, so a newer format is refused and an
    older one upgraded wherever it's read: no module of the engine parses run.json itself."""
    from pathlib import Path
    root = Path(data_format.__file__).parent.parent
    direct = {f"{path.relative_to(root)}:{line}" for folder in ("pipeline", "site_checks")
              for path in sorted((root / folder).rglob("*.py")) if path.name != "data_format.py"
              for line in direct_run_record_reads(path.read_text(encoding="utf-8"))}
    assert direct == set()


def test_the_check_for_direct_reads_finds_them():
    assert direct_run_record_reads('''
def a(data):
    return json.loads((data / RUN_RECORD).read_text())
def b(store, name):
    body = store.get(store.key("data", RUN_RECORD))
    return json.loads(body)
def c(data):
    record, published = (data / RUN_RECORD, data / "published.json")
    return json.loads(record.read_text()), json.loads(published.read_text())
def d(data_dir):
    return read_json(Path(data_dir) / "run.json").get("platforms")
def e(data):
    return data_format.load("run", data / RUN_RECORD), json.loads((data / "published.json").read_text())
''') == [3, 6, 9, 11]
