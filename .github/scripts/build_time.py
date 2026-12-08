"""How long a site takes to build, with a pull request's engine and with its base's, on the same runner.

    python .github/scripts/build_time.py compare BASE_ENGINE HEAD_ENGINE

builds the fixture town (tests/fixtures/build_time/) with each engine in turn, alternating, ROUNDS times after one
build each to warm up, and fails when the head's median is more than TOLERANCE times the base's. Both builds run on
the same runner in the same job, alternating, so a slow runner or a noisy neighbour slows both: the check compares
the two, not a number of seconds. Where the base's engine can't build the fixture (a change to the config or the data
it reads, or to build()'s arguments), nothing is measured and the check fails, unless it's run with --unmeasured-ok
(the pull request labeled `build-time-ok`): then it passes with a warning.
A build that takes longer than BUILD_TIMEOUT fails it, and so does one that fails with the head's engine. Where the two
engines build page counts more than PAGES_APART apart, the fixture may no longer exercise what it did: a warning says so.

    python .github/scripts/build_time.py fixture NETWORK TOWN SINCE TEXT_CHARS OUT

makes the fixture from a network checkout (publick.org): its defaults/ and towns/TOWN/, with the meetings from SINCE
on, the summaries they name, and each summary's document text cut to TEXT_CHARS characters, as a gzipped tar.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2]
FIXTURE = ENGINE / "tests" / "fixtures" / "build_time" / "town.tar.gz"
# The clock the fixture is built at: the day its data was copied.
NOW = "2026-12-08T07:00:00-05:00"
ROUNDS = 3
# A pull request that makes the build this many times slower fails: doubling it does, a runner's noise doesn't.
TOLERANCE = 1.5
# Seconds one build may take: a build that hangs fails the check rather than holding the job.
BUILD_TIMEOUT = 600
PAGES_APART = 0.1

# Run in a process of its own, with the engine's folder first on its path: the seconds build() takes.
BUILD = """
import sys, time
from datetime import datetime
from pathlib import Path
from pipeline import build_site
town_dir = Path(sys.argv[1])
start = time.perf_counter()
build_site.build(sys.argv[2], Path(sys.argv[3]), town_dir / "data", now=datetime.fromisoformat(sys.argv[4]),
                 town_static=town_dir / "site" / "static", share_cards=False)
print(time.perf_counter() - start)
"""


def unpack(into: Path, fixture: Path = FIXTURE) -> tuple[Path, str]:
    """The fixture's network folder, unpacked into a folder: its one town's folder (towns/<town>-<state>/ in it), and
    the town's name (its config/<town>.toml)."""
    with tarfile.open(fixture) as tar:
        tar.extractall(into, filter="data")
    (config,) = (into / "towns").glob("*/config/*.toml")
    return config.parent.parent, config.stem


def pages(site: Path) -> int:
    return sum(1 for _ in site.rglob("index.html"))


def build_seconds(engine: Path, town_dir: Path, town: str, out: Path) -> float:
    """The seconds one build of the town takes with an engine. Raises CalledProcessError if it fails, and
    TimeoutExpired past BUILD_TIMEOUT."""
    env = {**os.environ, "PYTHONPATH": str(engine), "PUBLICK_TOWN_DIR": str(town_dir), "DOCUMENTS_LOCAL": "1"}
    # The town's folder is in the fixture's network (towns/<town>-<state>/), whose defaults it takes.
    env.pop("PUBLICK_NETWORK_DIR", None)
    shutil.rmtree(out, ignore_errors=True)
    done = subprocess.run([sys.executable, "-c", BUILD, str(town_dir), town, str(out), NOW], env=env, cwd=engine,
                          capture_output=True, text=True, check=True, timeout=BUILD_TIMEOUT)
    return float(done.stdout.strip().splitlines()[-1])


def verdict(base: list[float], head: list[float], tolerance: float = TOLERANCE) -> tuple[bool, str]:
    """Whether the head's builds are within tolerance of the base's (by their medians), and a line saying so."""
    b, h = statistics.median(base), statistics.median(head)
    ratio = h / b
    line = (f"Build of the fixture town: {h:.1f} s with this change, {b:.1f} s without (x{ratio:.2f}; "
            f"fails past x{tolerance}). Each the median of {len(head)}: "
            f"{', '.join(f'{s:.1f}' for s in head)} s and {', '.join(f'{s:.1f}' for s in base)} s.")
    return ratio <= tolerance, line


def compare(base_engine: Path, head_engine: Path, rounds: int = ROUNDS, tolerance: float = TOLERANCE,
            unmeasured_ok: bool = False) -> int:
    with tempfile.TemporaryDirectory(prefix="build-time-") as tmp:
        tmp = Path(tmp)
        town_dir, town = unpack(tmp / "network")
        times = {"base": [], "head": []}
        engines = {"base": base_engine, "head": head_engine}
        for i in range(rounds + 1):
            for which in ("base", "head") if i % 2 == 0 else ("head", "base"):
                try:
                    seconds = build_seconds(engines[which], town_dir, town, tmp / f"site-{which}")
                except subprocess.TimeoutExpired:
                    say(f"::error::A build of the fixture town with the {which}'s engine took over {BUILD_TIMEOUT} s.")
                    return 1
                except subprocess.CalledProcessError as error:
                    if which == "base":
                        print(error.stderr, file=sys.stderr)
                        why = (error.stderr.strip().splitlines() or ["no error output"])[-1]
                        if unmeasured_ok:
                            say(f"::warning::The base's engine can't build the fixture town ({why}): this change's build "
                                "time isn't measured, as the label build-time-ok allows.")
                            return 0
                        say(f"::error::The base's engine can't build the fixture town ({why}), so this change's build "
                            "time can't be measured. Where the change is why (the config, the data, or build()'s "
                            "arguments), a reviewer who has checked its build time by hand labels it build-time-ok.")
                        return 1
                    print(error.stderr, file=sys.stderr)
                    say("::error::The fixture town doesn't build with this change's engine.")
                    return 1
                # The first build of each warms up (Python's compiled files, the disk's cache): not counted.
                if i:
                    times[which].append(seconds)
        counts = {which: pages(tmp / f"site-{which}") for which in engines}
        if abs(counts["head"] - counts["base"]) > PAGES_APART * counts["base"]:
            say(f"::warning::The fixture town builds {counts['head']} pages with this change and {counts['base']} without: "
                "if the engine reads something the fixture doesn't have, remake it (tests/fixtures/build_time/README.md).")
        ok, line = verdict(times["base"], times["head"], tolerance)
        say(line if ok else f"::error::{line} This change makes the site build much slower: profile "
            "build_site.build() on a large town.")
        return 0 if ok else 1


def say(text: str) -> None:
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def fixture(network: Path, town: str, since: str, chars: int, out: Path) -> None:
    source = network / "towns" / town
    store = json.loads((source / "data" / "meetings" / "meetings.json").read_text(encoding="utf-8"))
    kept = {key: m for key, m in store.items() if m["date"] >= since}
    # A summary is kept where a kept meeting, or the recordings, name its document's sha256.
    named = json.dumps(kept) + (source / "data" / "meetings" / "recordings.json").read_text(encoding="utf-8")

    def add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
        info = tarfile.TarInfo(name)
        info.size, info.mtime, info.mode = len(data), 0, 0o644
        tar.addfile(info, io.BytesIO(data))

    with tarfile.open(out, "w:gz") as tar:
        for path in sorted((network / "defaults").rglob("*")):
            if path.is_file():
                add(tar, str(path.relative_to(network)), path.read_bytes())
        for path in sorted(source.rglob("*")):
            name = str(path.relative_to(network))
            parts = path.relative_to(source).parts
            if not path.is_file():
                continue
            if parts[:3] == ("data", "meetings", "meetings.json"):
                add(tar, name, (json.dumps(kept, indent=1, ensure_ascii=False) + "\n").encode())
            elif parts[:2] == ("data", "summaries"):
                if path.stem not in named:
                    continue
                record = json.loads(path.read_text(encoding="utf-8"))
                for field in ("plain_text", "transcript"):
                    if isinstance(record.get(field), str):
                        record[field] = record[field][:chars]
                add(tar, name, json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode())
            else:
                add(tar, name, path.read_bytes())
    print(f"{out}: {len(kept)} of {len(store)} meetings")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    c = commands.add_parser("compare", help="time the fixture's build with two engines")
    c.add_argument("base", type=Path)
    c.add_argument("head", type=Path)
    c.add_argument("--rounds", type=int, default=ROUNDS)
    c.add_argument("--unmeasured-ok", action="store_true", help="pass where the base's engine can't build the fixture")
    f = commands.add_parser("fixture", help="make the fixture from a network checkout")
    f.add_argument("network", type=Path)
    f.add_argument("town")
    f.add_argument("since")
    f.add_argument("chars", type=int)
    f.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.command == "compare":
        return compare(args.base.resolve(), args.head.resolve(), args.rounds, unmeasured_ok=args.unmeasured_ok)
    fixture(args.network, args.town, args.since, args.chars, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
