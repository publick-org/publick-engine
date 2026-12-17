"""The workflows that only run in this repository, where one has to agree with another."""

import json
import re
import subprocess
import textwrap

import pytest

from conftest import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"


def text(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def block(source, key):
    """The lines under `key:` or `key: |` or `key: >-` in a workflow, without their indentation: enough of YAML
    for the values these tests read, so the tests need no YAML library."""
    lines = source.splitlines()
    start = next(i for i, line in enumerate(lines) if re.fullmatch(rf"\s*(- )?{re.escape(key)}:( [|>]-?)?", line))
    indent = len(lines[start]) - len(lines[start].lstrip())
    taken = []
    for line in lines[start + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        taken.append(line)
    return textwrap.dedent("\n".join(taken)).strip("\n")


LABEL = text("evaluate-label.yml")
EVALUATED = block(LABEL, "EVALUATED")
SDK_PIN = block(LABEL, "SDK_PIN")
SCRIPT = block(LABEL, "run")


EVALUATE = text("evaluate.yml")
# The pinned requirements: evaluated when a pull request is labeled for it, but held for a label only when the SDK's
# pin changes (SDK_PIN), not by the file's name.
UNLABELED = {"requirements.txt"}
# Named before it's in the repository: pipeline/moments.py, which checks a recording's decisions' times, which the
# recording set reports once it's there.
NOT_YET = {"pipeline/moments.py"}
REQUIREMENTS = "anthropic==1.11.0\nboto3==1.44.6\n"


# A folder evaluate.yml names with a glob, for every file in it: the documents made for the sets (evals/planted/).
FOLDERS = {"evals/planted/**": "evals/planted/"}


def evaluated_files() -> set[str]:
    """The files evaluate.yml's paths name: each file it names, and each file in a folder it names with a glob."""
    paths = {line[2:] for line in block(EVALUATE, "paths").splitlines()}
    named = paths - set(FOLDERS)
    in_folders = {p.relative_to(ROOT).as_posix() for glob in paths & set(FOLDERS)
                  for p in (ROOT / FOLDERS[glob]).rglob("*") if p.is_file()}
    return named | in_folders


def test_the_label_check_names_the_files_evaluate_runs_for():
    paths = {line[2:] for line in block(EVALUATE, "paths").splitlines()}
    assert len(paths) == 20 and all(re.fullmatch(r"[a-z_/.]+", p) or p in FOLDERS for p in paths), paths
    assert set(FOLDERS) <= paths
    files = {p.relative_to(ROOT).as_posix() for folder in ("pipeline", "evals") for p in (ROOT / folder).rglob("*") if p.is_file()}
    files |= {p.name for p in ROOT.glob("requirements*.txt")} | {".github/workflows/evaluate.yml"}
    named = evaluated_files()
    assert named <= files | NOT_YET, "evaluate.yml names a file that isn't there"
    assert all(any(f.startswith(folder) for f in named) for folder in FOLDERS.values()), "a folder named is empty"
    assert UNLABELED <= named
    assert {f for f in files | NOT_YET if re.search(EVALUATED, f)} == named - UNLABELED


def test_every_file_evaluate_runs_for_runs_a_set():
    """A file named in paths but in none of the step's patterns would start the workflow and run nothing. A document made
    for the sets runs the sets whose files name it (the step reads them), so each is named by one."""
    patterns = re.findall(r"grep -qxE? '([^']+)'", block(EVALUATE, "run"))
    files = evaluated_files()
    planted = {f for f in files if f.startswith("evals/planted/")}
    assert patterns and all(any(re.fullmatch(p, f) for p in patterns) for f in files - planted), files
    sets = [(ROOT / "evals" / f"{name}.json").read_text(encoding="utf-8") for name in ("minutes", "agendas", "recordings")]
    assert planted and all(any(f'"{f.removeprefix("evals/")}"' in text for text in sets) for f in planted), planted


def test_the_label_check_runs_again_when_a_label_is_added_or_taken_off():
    types = re.search(r"^    types: \[(.*)\]$", LABEL, re.MULTILINE).group(1).split(", ")
    assert {"opened", "reopened", "synchronize", "labeled", "unlabeled"} <= set(types)
    # What the script reads comes from the pull request the event is about.
    for name, value in (("BASE_SHA", "github.event.pull_request.base.sha"), ("HEAD_SHA", "github.event.pull_request.head.sha"),
                        ("LABELS", "join(github.event.pull_request.labels.*.name, ',')"),
                        ("FROM_FORK", "github.event.pull_request.head.repo.full_name != github.repository"),
                        ("ADDED", "github.event.action == 'labeled' && github.event.label.name || ''")):
        assert f"          {name}: ${{{{ {value} }}}}\n" in LABEL, name


def test_evaluate_runs_when_labeled_or_by_hand_not_on_each_push():
    """The sets run against the model when the label is added or the workflow is run by hand, not on a push: the label
    check holds a pushed pull request until they've run on its new head."""
    on = block(EVALUATE, "on")
    assert "workflow_dispatch:" in on and re.search(r"^  types: \[labeled\]$", on, re.MULTILINE), on
    condition = " ".join(block(EVALUATE, "if").split())
    assert condition == ("github.event_name == 'workflow_dispatch' || (github.event.pull_request.head.repo.full_name == "
                         "github.repository && github.event.label.name == 'evaluate')"), condition
    # The label check reads the Evaluate workflow's runs, and waits longer than one can take.
    assert "  actions: read\n" in LABEL
    assert int(re.search(r"timeout-minutes: (\d+)", LABEL).group(1)) > int(re.search(r"timeout-minutes: (\d+)", EVALUATE).group(1))


def test_the_release_leaves_out_both_evaluation_workflows():
    unreleased = block(text("release.yml"), "UNRELEASED")
    for name in ("evaluate.yml", "evaluate-label.yml", "ci.yml", "public-check.yml", "release.yml"):
        assert re.search(unreleased, f".github/workflows/{name}"), name
    assert not re.search(unreleased, ".github/workflows/town.yml")


def test_the_shared_setup_is_released_and_the_only_one():
    """Towns' runs set up through .github/actions/setup, so a change to it is released, and no workflow sets up Python
    or Node apart from it."""
    unreleased = block(text("release.yml"), "UNRELEASED")
    assert not re.search(unreleased, ".github/actions/setup/action.yml")
    assert not re.search(unreleased, "requirements-keys.txt")
    for path in WORKFLOWS.glob("*.yml"):
        assert not re.search(r"actions/setup-(python|node)@|pip install", path.read_text(encoding="utf-8")), path.name


# The sets' files in the scratch repository, each naming its document made for the set, as the real ones do.
PLANTED = {"evals/minutes.json": '{"file": "planted/minutes.pdf"}\n',
           "evals/recordings.json": '{"file": "planted/meeting.txt"}\n'}


# A stand-in for gh: each call prints the next line of runs.txt (the last again once they run out), as the label
# check's query prints the Evaluate workflow's newest run on the head ("status conclusion url"), or nothing.
FAKE_GH = """#!/bin/bash
here=$(dirname "$0")
echo "$1 $2" >> "$here/calls.txt"
n=$(wc -l < "$here/calls.txt")
total=$(wc -l < "$here/runs.txt")
if [ "$total" -gt 0 ]; then sed -n "$(( n < total ? n : total ))p" "$here/runs.txt"; fi
"""
PASSED = ("completed success https://example.org/runs/1",)


@pytest.fixture
def pull_request(tmp_path):
    """A scratch repository with a base commit, and a function running the check's script on a pull request made
    from files to change."""
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false",
                               "-c", "core.hooksPath=/dev/null", *args], cwd=tmp_path, check=True, capture_output=True,
                              text=True).stdout.strip()
    git("init", "-q")
    for name in ("pipeline/summarize.py", "pipeline/dates.py", "pipeline/translate.py", "pipeline/transcribe.py",
                 "pipeline/moments.py", "pipeline/evaluate_recordings.py", "evals/minutes.json", "evals/recordings.json",
                 "evals/planted/minutes.pdf", "evals/planted/meeting.txt", "evals/planted/notes.md",
                 ".github/workflows/evaluate.yml", "README.md", "requirements.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(REQUIREMENTS if name == "requirements.txt" else PLANTED.get(name, "1\n"))
    git("add", "."), git("commit", "-qm", "Base")
    base = git("rev-parse", "HEAD")

    def run(changed, labels="", from_fork="false", base_sha=None, script=SCRIPT, runs=PASSED, added=""):
        """changed: the files to change, each a name (written "2") or (name, its new text). runs: what each look at
        the Evaluate workflow's runs on the head finds, in turn ("" for none); added: the label the event added."""
        git("checkout", "-q", "--detach", base)
        for name, new in (c if isinstance(c, tuple) else (c, "2\n") for c in changed):
            (tmp_path / name).write_text(new)
        if changed:
            git("commit", "-qam", "Change")
        output = tmp_path.parent / "github_output"
        output.write_text("")
        bin_dir = tmp_path.parent / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        (bin_dir / "runs.txt").write_text("".join(f"{r}\n" for r in runs))
        (bin_dir / "calls.txt").write_text("")
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin:/usr/local/bin", "BASE_SHA": base_sha or base,
               "HEAD_SHA": git("rev-parse", "HEAD"), "LABELS": labels, "EVALUATED": EVALUATED, "SDK_PIN": SDK_PIN,
               "FROM_FORK": from_fork, "ADDED": added, "REPO": "example/engine", "POLL": "0",
               "GITHUB_OUTPUT": str(output)}
        # As Actions runs a step: bash, stopping at the first command that fails.
        result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
        result.output = output.read_text()
        result.calls = (bin_dir / "calls.txt").read_text().splitlines()
        return result
    return run


@pytest.mark.parametrize("changed, labels, passes", [
    ([], "", True),
    (["pipeline/dates.py", "README.md"], "", True),
    (["pipeline/summarize.py"], "", False),
    (["evals/minutes.json"], "public-ok", False),
    (["pipeline/summarize.py"], "evaluate", True),
    (["pipeline/summarize.py", "pipeline/dates.py"], "public-ok,no evaluate", True),
    (["pipeline/summarize.py"], "evaluated,no evaluate yet", False),
    # A dependency update can be evaluated, but is held for a label only when it moves the SDK.
    ([("requirements.txt", "anthropic==1.11.0\nboto3==1.44.7\n")], "", True),
    ([("requirements.txt", "anthropic==2.10.0\nboto3==1.44.6\n")], "", False),
    ([("requirements.txt", "anthropic[aiohttp]==1.11.0\nboto3==1.44.6\n")], "", False),
    ([("requirements.txt", "Anthropic==2.10.0\nboto3==1.44.6\n")], "", False),
    ([("requirements.txt", "anthropic==1.11.0\nanthropic-tools==1.0\nboto3==1.44.6\n")], "", True),
    ([("requirements.txt", "boto3==1.44.6\n")], "", False),
    ([("requirements.txt", "anthropic==2.10.0\nboto3==1.44.6\n")], "evaluate", True),
    ([("requirements.txt", "anthropic==2.10.0\nboto3==1.44.6\n")], "no evaluate", True),
    (["requirements.txt", "pipeline/summarize.py"], "", False),
    # The recording set and what it runs for, and the Evaluate workflow, which names the models.
    (["pipeline/transcribe.py"], "", False),
    (["evals/recordings.json"], "", False),
    # A document made for a set is the set's.
    (["evals/planted/minutes.pdf"], "", False),
    (["evals/planted/meeting.txt"], "evaluate", True),
    ([".github/workflows/evaluate.yml"], "", False),
    ([".github/workflows/evaluate.yml"], "no evaluate", True),
])
def test_the_label_check_asks_for_a_label_only_when_the_evaluated_files_change(pull_request, changed, labels, passes):
    result = pull_request(changed, labels)
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    if not passes:
        assert "::error::" in result.stdout and "'evaluate'" in result.stdout and "'no evaluate'" in result.stdout


def test_the_label_check_fails_when_it_can_t_tell_what_changed(pull_request):
    result = pull_request(["pipeline/summarize.py"], "", base_sha="0" * 40)
    assert result.returncode != 0 and "no label needed" not in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("runs, added, passes, says", [
    # The sets passed on the head commit.
    (PASSED, "", True, "the sets passed on this commit"),
    # Pushed after the sets ran: nothing on the new head, so the label has to be added again.
    (("",), "", False, "haven't run on this commit"),
    (("",) * 5, "no release", False, "haven't run on this commit"),
    # Labeled now, 'evaluate' or another label added with it: the run adding 'evaluate' started may not be listed yet,
    # and is waited for, past another label's run that's skipped once it starts.
    (("", "", "queued null https://example.org/runs/2", "in_progress null https://example.org/runs/2",
      "completed success https://example.org/runs/2"), "evaluate", True, "the sets passed on this commit"),
    (("queued null https://example.org/runs/5",) * 6 + ("", "", "", "", "completed success https://example.org/runs/6"),
     "patch", True, "the sets passed on this commit"),
    (("",) * 5, "evaluate", False, "haven't run on this commit"),
    # Waited for, and failed or was cancelled.
    (("in_progress null https://example.org/runs/3", "completed failure https://example.org/runs/3"), "", False,
     "didn't pass on this commit (failure)"),
    (("completed cancelled https://example.org/runs/4",), "evaluate", False, "didn't pass on this commit (cancelled)"),
])
def test_the_label_check_passes_evaluate_only_once_the_sets_passed_on_the_head(pull_request, runs, added, passes, says):
    result = pull_request(["pipeline/summarize.py"], "evaluate", runs=runs, added=added)
    assert (result.returncode == 0) is passes and says in result.stdout, result.stdout + result.stderr
    assert result.calls and all(re.search(r"repos/example/engine/actions/workflows/evaluate\.yml/runs\?head_sha=[0-9a-f]{40}&", c)
                                for c in result.calls), result.calls
    if not passes and "haven't run" in says:
        assert "add it again" in result.stdout and "re-run this check" in result.stdout
        # A push starts no run, so nothing is waited for; a label added may have started one, looked for five times.
        assert len(result.calls) == (5 if added else 1), result.calls


def test_the_label_check_reads_only_runs_that_ran_the_job():
    """The query keeps the newest run on the head that didn't skip its job, as another label's event leaves one."""
    query = re.search(r"query='(.*?)'", SCRIPT, re.DOTALL).group(1)
    def newest(*runs):
        listing = {"workflow_runs": [dict(zip(("status", "conclusion", "html_url", "created_at"), r, strict=True)) for r in runs]}
        return subprocess.run(["jq", "-r", query], input=json.dumps(listing), capture_output=True, text=True,
                              check=True).stdout.strip()
    assert newest() == ""
    assert newest(("completed", "skipped", "u1", "2026-01-01T00:00:02Z")) == ""
    assert newest(("completed", "success", "u1", "2026-01-01T00:00:01Z"),
                  ("completed", "skipped", "u2", "2026-01-01T00:00:02Z")) == "completed success u1"
    assert newest(("completed", "failure", "u1", "2026-01-01T00:00:01Z"),
                  ("in_progress", None, "u2", "2026-01-01T00:00:03Z"),
                  ("completed", "skipped", "u3", "2026-01-01T00:00:02Z")) == "in_progress null u2"


def test_evaluate_on_a_pull_request_from_a_fork_doesn_t_pass(pull_request):
    assert pull_request(["pipeline/summarize.py"], "evaluate", from_fork="true").returncode == 1
    assert pull_request(["pipeline/summarize.py"], "no evaluate", from_fork="true").returncode == 0
    assert pull_request(["pipeline/dates.py"], "", from_fork="true").returncode == 0


@pytest.mark.parametrize("changed, sets", [
    (["pipeline/summarize.py"], "minutes agendas recordings"),
    (["pipeline/translate.py"], "translations"),
    (["pipeline/dates.py"], ""),
    # A recording's transcript, its decisions' times, and the set itself: the recording set alone.
    (["pipeline/transcribe.py"], "recordings"),
    (["pipeline/moments.py", "evals/recordings.json"], "recordings"),
    (["pipeline/evaluate_recordings.py"], "recordings"),
    (["evals/minutes.json"], "minutes"),
    # A document made for a set runs the set whose file names it, once, and one no set names runs nothing.
    (["evals/planted/minutes.pdf"], "minutes"),
    (["evals/planted/meeting.txt"], "recordings"),
    (["evals/planted/minutes.pdf", "evals/minutes.json"], "minutes"),
    (["evals/planted/notes.md"], ""),
    # The SDK and the other pinned requirements, and the workflow that runs the sets, are under every set.
    (["requirements.txt"], "minutes agendas recordings translations digest"),
    ([("requirements.txt", "anthropic==2.10.0\nboto3==1.44.6\n")], "minutes agendas recordings translations digest"),
    (["requirements.txt", "pipeline/summarize.py"], "minutes agendas recordings translations digest"),
    ([".github/workflows/evaluate.yml"], "minutes agendas recordings translations digest"),
])
def test_evaluate_runs_every_set_when_the_requirements_change(pull_request, changed, sets):
    result = pull_request(changed, script=block(EVALUATE, "run"))
    assert result.returncode == 0, result.stdout + result.stderr
    key, _, value = result.output.strip("\n").partition("=")
    assert key == "sets" and value.split() == sets.split(), result.output


def test_the_label_check_names_the_sdk_s_pin_it_held(pull_request):
    result = pull_request([("requirements.txt", "anthropic==2.10.0\nboto3==1.44.6\n")], "")
    assert result.returncode == 1 and "requirements.txt (the anthropic SDK's pin)" in result.stdout, result.stdout
    result = pull_request(["pipeline/summarize.py", ("requirements.txt", "anthropic==2.10.0\nboto3==1.44.6\n")], "")
    assert result.returncode == 1 and "pipeline/summarize.py\nrequirements.txt (the anthropic SDK's pin)\n" in result.stdout


def test_evaluate_says_why_a_push_by_dependabot_doesn_t_run():
    """Dependabot's pushes get no repository secrets: the run says to add the label again, not to set the secret."""
    run = block(EVALUATE[EVALUATE.index("Run the sets against the model"):], "run")
    for actor, says in (("dependabot[bot]", "take the 'evaluate' label off and add it again"),
                        ("someone", "Set the repository secret ANTHROPIC_API_KEY")):
        result = subprocess.run(["bash", "-e", "-c", run], env={"PATH": "/usr/bin:/bin", "ANTHROPIC_API_KEY": "",
                                                                "ACTOR": actor, "SETS": "minutes"},
                                capture_output=True, text=True)
        assert result.returncode == 1 and says in result.stdout, result.stdout
