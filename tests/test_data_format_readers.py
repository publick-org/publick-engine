"""No code in pipeline/ parses a town data file that has a format number (pipeline/data_format.py's FILES) itself.

A kind's format can be raised only once every reader of its file reads it through data_format (load(), parse(),
or the kind's own module, which does), so an older layout is upgraded and a newer one refused. This test fails on
a json.load() or json.loads() whose argument comes from a path to one of those files: one built in the call
(data / "meetings" / "meetings.json", data / RUN_RECORD, recordings.path(data)), or a name the function gave such a
path, or a file found in one (for path in (data / "summaries").glob("*.json")). A read it finds that isn't of a
versioned file is listed in ALLOWED, with why."""

from __future__ import annotations

import ast
from pathlib import Path

from pipeline import data_format

PIPELINE = Path(__file__).resolve().parent.parent / "pipeline"

# The files under a town's data/meetings/ that have a format number, and the folder of summary records (FILES).
MEETINGS_FILES = {"meetings.json", "recordings.json", "identities.json"}
FOLDERS = {"summaries"}
TOP_FILES = {"run.json"}
# Functions that give a versioned file's path or folder.
PATH_CALLS = {"summaries_dir", "summarize.summaries_dir", "recordings.path"}

# (module's path under pipeline/, function) -> why the json.load() found there isn't a read of a versioned file.
ALLOWED = {
    ("translate.py", "made_in"): "summaries/<language>/*.json: translations, which have no format number",
    ("build_site.py", "main"): "the built site's open data export (<out>/data/meetings.json), not the town's data",
}


def test_every_kind_is_looked_for():
    """Each kind's file is one the scan looks for, so a kind added to data_format is added here too."""
    for kind, path in data_format.FILES.items():
        parts = path.split("/")
        assert (parts[0] == "meetings" and parts[-1] in MEETINGS_FILES) or parts[0] in FOLDERS or path in TOP_FILES, kind


def constants(tree: ast.Module) -> dict[str, str]:
    """A module's top-level names given a string (RUN_RECORD = "run.json")."""
    return {t.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
            for t in node.targets if isinstance(t, ast.Name)}


def module_constants() -> dict[str, dict[str, str]]:
    return {p.stem: constants(ast.parse(p.read_text(encoding="utf-8"))) for p in PIPELINE.glob("*.py")}


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


class Scan:
    def __init__(self, own: dict[str, str], others: dict[str, dict[str, str]]):
        self.own, self.others = own, others

    def text(self, node: ast.AST) -> str | None:
        """A path part's string: "run.json", RUN_RECORD, recordings.FILE."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return self.own.get(node.id)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return self.others.get(node.value.id, {}).get(node.attr)
        return None

    def in_meetings(self, node: ast.AST) -> bool:
        """Whether a path is a folder named meetings: data / "meetings", meetings_dir(data)."""
        if isinstance(node, ast.Call):
            return dotted(node.func).split(".")[-1] == "meetings_dir"
        return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and self.text(node.right) == "meetings"

    def versioned(self, node: ast.AST) -> bool:
        """Whether an expression is a path to a versioned file or the summaries folder."""
        if isinstance(node, ast.Call) and dotted(node.func) in PATH_CALLS:
            return True
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)):
            return False
        name = self.text(node.right)
        return name in FOLDERS or name in TOP_FILES or (name in MEETINGS_FILES and self.in_meetings(node.left))

    def tainted(self, node: ast.AST, names: set[str]) -> bool:
        """Whether an expression holds a versioned path, or a name given one."""
        return any(self.versioned(n) or (isinstance(n, ast.Name) and n.id in names) for n in ast.walk(node))


def targets(node: ast.AST) -> list[str]:
    return [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]


def own_nodes(func: ast.AST) -> list[ast.AST]:
    """A function's own nodes, without the functions defined in it (each is looked at on its own)."""
    nodes, todo = [], list(ast.iter_child_nodes(func))
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes.append(n)
        todo.extend(ast.iter_child_nodes(n))
    return nodes


def direct_reads(path: Path, others: dict[str, dict[str, str]], root: Path = PIPELINE) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    scan = Scan(constants(tree), others)
    module = str(path.relative_to(root))
    found = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) or (module, func.name) in ALLOWED:
            continue
        nodes = own_nodes(func)
        # The names given a versioned path, or anything made from one, until no more are found.
        names: set[str] = set()
        while True:
            more = set(names)
            for n in nodes:
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Tuple) and \
                        all(isinstance(t, ast.Tuple) and len(t.elts) == len(n.value.elts) for t in n.targets):
                    for t in n.targets:
                        for target, value in zip(t.elts, n.value.elts, strict=True):
                            if scan.tainted(value, names):
                                more.update(targets(target))
                elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None \
                        and scan.tainted(n.value, names):
                    more.update(targets(n.target) if not isinstance(n, ast.Assign)
                                else [x for t in n.targets for x in targets(t)])
                elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)) and scan.tainted(n.iter, names):
                    more.update(targets(n.target))
                elif isinstance(n, ast.withitem) and n.optional_vars is not None and scan.tainted(n.context_expr, names):
                    more.update(targets(n.optional_vars))
            if more == names:
                break
            names = more
        for n in nodes:
            if isinstance(n, ast.Call) and dotted(n.func) in ("json.load", "json.loads") and \
                    any(scan.tainted(a, names) for a in n.args):
                found.append(f"pipeline/{module}:{n.lineno} in {func.name}()")
    return found


def test_no_direct_reads_of_versioned_files():
    others = module_constants()
    found = [f for p in sorted(PIPELINE.rglob("*.py")) if p.name != "data_format.py" for f in direct_reads(p, others)]
    assert not found, ("These parse a town data file that has a format number themselves; read it with "
                       "pipeline/data_format.py's load() or parse(), or the kind's own module:\n" + "\n".join(found))


def test_allowed_are_still_there():
    """Each allowed function is still there, so the list keeps no entry that would hide a new one of its name."""
    for module, name in ALLOWED:
        tree = ast.parse((PIPELINE / module).read_text(encoding="utf-8"))
        assert any(isinstance(n, ast.FunctionDef) and n.name == name for n in ast.walk(tree)), (module, name)


def test_finds_a_direct_read(tmp_path):
    """The scan finds the shapes a direct read takes, and leaves other files' reads."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import json\n"
        "RUN_RECORD = 'run.json'\n"
        "def a(data):\n"
        "    return json.loads((data / 'meetings' / 'meetings.json').read_text())\n"
        "def b(data):\n"
        "    return [json.loads(p.read_text()) for p in (data / 'summaries').glob('*.json')]\n"
        "def c(data):\n"
        "    path = data / RUN_RECORD\n"
        "    return json.loads(path.read_text()) if path.exists() else {}\n"
        "def d(data):\n"
        "    folder = summarize.summaries_dir(data)\n"
        "    for file in sorted(folder.glob('*.json')):\n"
        "        yield json.loads(file.read_text())\n"
        "def e(data):\n"
        "    return json.loads((meetings_dir(data) / recordings.FILE).read_text())\n"
        "def f(data):\n"
        "    with open(data / 'meetings' / 'identities.json') as file:\n"
        "        return json.load(file)\n"
        "def fine(data, out, config):\n"
        "    status, record = data / 'meetings' / 'status.json', data / RUN_RECORD\n"
        "    export = out / 'data' / 'meetings.json'\n"
        "    return json.loads(status.read_text()), json.loads(export.read_text()), config.get('summaries')\n",
        encoding="utf-8")
    found = direct_reads(sample, {"recordings": {"FILE": "recordings.json"}}, tmp_path)
    assert [f.split()[-1] for f in found] == ["a()", "b()", "c()", "d()", "e()", "f()"]


def test_counts_leave_out_a_newer_engines_files(tmp_path):
    """A count for the run record leaves out a file a newer engine wrote, rather than stop the town's run; a
    reader that takes an unreadable file for none takes a newer one for none too."""
    import json

    from pipeline import document_archive, network, platforms
    data = tmp_path / "data"
    (data / "summaries").mkdir(parents=True)
    (data / "meetings").mkdir()
    (data / "summaries" / "a.json").write_text(json.dumps({"format": 1, "headline": "x"}))
    (data / "summaries" / "b.json").write_text(json.dumps({"format": 2, "headline": "y"}))
    (data / "meetings" / "meetings.json").write_text(json.dumps({"format": 2, "m": {"agendas": []}}))
    (data / "meetings" / "recordings.json").write_text(json.dumps({"format": 2}))
    assert network.fact_checks(data)["summaries"] == 1
    assert network.fetched_reads(data)["read"] == 0
    assert network.gemini_counts(data) is None
    assert platforms.stored(data) == {}
    assert document_archive.summary_record(data, "b") is None
    assert document_archive.summary_record(data, "a") == {"headline": "x"}
    assert document_archive.town_recordings(data) == {}
