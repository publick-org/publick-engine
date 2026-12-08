"""The build time check (.github/scripts/build_time.py): its fixture town builds with this engine, and a change that
doubles the build fails."""

import importlib.util
import tempfile
from pathlib import Path

from conftest import ROOT

spec = importlib.util.spec_from_file_location("build_time", ROOT / ".github" / "scripts" / "build_time.py")
build_time = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_time)


def test_a_build_twice_as_long_fails_and_a_runners_noise_doesnt():
    base = [8.0, 8.4, 7.9]
    assert build_time.verdict(base, [16.1, 16.5, 15.8])[0] is False
    assert build_time.verdict(base, [8.9, 9.6, 8.2])[0] is True
    ok, line = build_time.verdict(base, [8.0, 8.0, 8.0])
    assert ok and "8.0 s with this change, 8.0 s without (x1.00" in line


def test_the_fixture_town_builds_with_this_engine():
    with tempfile.TemporaryDirectory() as tmp:
        town_dir, town = build_time.unpack(Path(tmp) / "network")
        assert town == "nashua" and (Path(tmp) / "network" / "defaults" / "network.toml").exists()
        seconds = build_time.build_seconds(ROOT, town_dir, town, Path(tmp) / "site")
        assert seconds > 0
        site = Path(tmp) / "site"
        assert (site / "meetings" / "index.html").exists() and (site / "es" / "meetings" / "index.html").exists()
        # Its meetings, boards, budget, schools, housing, officials and streets, in both languages, and its digest.
        for section in ("meetings/boards", "budget", "schools", "housing", "officials", "streets"):
            assert (site / section / "index.html").exists() and (site / "es" / section / "index.html").exists(), section
        assert (site / "digest" / "index.html").exists()
        assert build_time.pages(site) > 550
