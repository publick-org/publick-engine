"""A state's nightly search files, built and staged by its coverage job (pipeline/state_search_job.py)."""

import json
import shutil
from datetime import datetime, timedelta, timezone

from pipeline import state_query as sq
from pipeline import state_search_job as job
from pipeline import state_search_lambda as sl
from tests.test_state_search import TEXTS, A, B, C, D, entry, town


class FakeClient:
    def __init__(self, objects):
        self.objects = objects

    def download_file(self, bucket, key, path):
        with open(path, "wb") as f:
            f.write(self.objects[key])

    def upload_file(self, path, bucket, key):
        with open(path, "rb") as f:
            self.objects[key] = f.read()


class FakeStore:
    def __init__(self):
        self.objects, self.bucket = {}, "coverage"
        self.client = FakeClient(self.objects)

    def get(self, key):
        return self.objects.get(key)

    def put(self, key, body, content_type, cache_control=None):
        self.objects[key] = body

    def delete(self, keys):
        for k in keys:
            self.objects.pop(k, None)

    def keys(self, prefix):
        return sorted(k for k in self.objects if k.startswith(prefix))


class Towns:
    """Town files served as archives: archive address -> its current file."""

    def __init__(self, folder):
        self.folder, self.files, self.fetched, self.broken = folder, {}, [], set()

    def set(self, slug, entries):
        sub = self.folder / f"v{len(self.files)}-{slug}-{len(entries)}"
        sub.mkdir(parents=True, exist_ok=True)
        self.files[f"https://files.example/{slug}/archive/"] = town(sub, slug, entries, TEXTS)

    def about(self, archive):
        if archive in self.broken:
            return None, "HTTP 503"
        if archive not in self.files:
            return None, job.MISSING
        return {"digest": sq.sqlite3.connect(self.files[archive]).execute(
            "SELECT value FROM meta WHERE key = 'digest'").fetchone()[0]}, None

    def file(self, archive, path):
        if archive in self.broken:
            return "HTTP 503"
        if archive not in self.files:
            return job.MISSING
        self.fetched.append(archive.split("/")[3])
        shutil.copyfile(self.files[archive], path)
        return None

    def slugs(self, *names):
        return {n: f"https://files.example/{n}/archive/" for n in names}


NOW = datetime(2026, 12, 15, 4, 0, tzinfo=timezone.utc)


def run(store, towns, slugs, folder, when=NOW, problems=None):
    problems = [] if problems is None else problems
    work = folder / f"work-{when.isoformat()}-{len(store.objects)}"
    return job.night("ma", slugs, job.Staging(store, "ma"), work, when, problems, towns.about, towns.file)


def staged(store):
    return json.loads(store.objects["statesearch/ma/staged.json"])


def test_first_night_is_a_base_then_deltas_fetch_only_changed_towns(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)  # these tiny towns' deltas would otherwise call for a base
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A), entry("a2", B)])
    towns.set("beta-ma", [entry("b1", C)])
    slugs = towns.slugs("alpha-ma", "beta-ma")
    first = run(store, towns, slugs, tmp_path)
    assert (first["kind"], first["towns"], first["entries"]) == ("base", 2, 3)
    s = staged(store)
    assert s["delta"] is None and f"statesearch/ma/{s['base']}" in store.objects
    assert f"statesearch/ma/{job._manifest_name(s['base'])}" in store.objects
    # Night 2: alpha changes; only alpha is fetched.
    towns.fetched.clear()
    towns.set("alpha-ma", [entry("a1", A), entry("a3", D)])
    second = run(store, towns, slugs, tmp_path, NOW + timedelta(days=1))
    assert (second["kind"], second["entries"], second["gone"], towns.fetched) == ("delta", 1, 1, ["alpha-ma"])
    assert staged(store)["delta_towns"].keys() == {"alpha-ma"}
    # Night 3: nothing new: nothing fetched, the same delta (carried from the last).
    towns.fetched.clear()
    third = run(store, towns, slugs, tmp_path, NOW + timedelta(days=2))
    assert towns.fetched == []
    assert third["kind"] == "delta"
    assert staged(store)["delta"].startswith("ma-delta-")
    # Only what staged.json names is kept.
    names = {k.split("/")[-1] for k in store.objects}
    s = staged(store)
    assert names == {"staged.json", s["base"], job._manifest_name(s["base"]), s["delta"]}


def test_staged_files_load_and_search(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A), entry("a2", B)])
    towns.set("beta-ma", [entry("b1", C)])
    slugs = towns.slugs("alpha-ma", "beta-ma")
    run(store, towns, slugs, tmp_path)
    towns.set("beta-ma", [entry("b1", C), entry("b2", D, date="2026-12-14")])
    run(store, towns, slugs, tmp_path, NOW + timedelta(days=1))
    mount = tmp_path / "mount"
    mount.mkdir()
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(mount))
    monkeypatch.setenv("STATE_SEARCH_BUCKET", "coverage")
    import sys
    import types
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: FakeS3(store.objects)))
    sl.load({"Records": [{"s3": {"bucket": {"name": "coverage"}, "object": {"key": "statesearch/ma/staged.json"}}}]})
    monkeypatch.setattr(sl, "_files", None)
    answer = sl.search({"state": "ma", "query": "snow"})
    assert [(r["town"], r["key"]) for r in answer["results"]] == [("beta-ma", "b2")]


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.objects[Key])}

    def download_file(self, bucket, key, path):
        with open(path, "wb") as f:
            f.write(self.objects[key])


def test_a_town_no_longer_in_the_state_is_removed_and_an_unreachable_one_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    towns.set("beta-ma", [entry("b1", C)])
    towns.set("gamma-ma", [entry("g1", B)])
    run(store, towns, towns.slugs("alpha-ma", "beta-ma", "gamma-ma"), tmp_path)
    towns.broken.add("https://files.example/gamma-ma/archive/")
    problems = []
    night = run(store, towns, towns.slugs("alpha-ma", "gamma-ma"), tmp_path, NOW + timedelta(days=1), problems)
    assert (night["removed"], night["gone"]) == (1, 1)
    assert any(p.startswith("gamma-ma:") for p in problems)


def test_a_base_again_after_a_week_or_a_large_delta(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = towns.slugs("alpha-ma")
    run(store, towns, slugs, tmp_path)
    towns.set("alpha-ma", [entry("a1", A), entry("a2", B)])
    assert run(store, towns, slugs, tmp_path, NOW + timedelta(days=1))["kind"] == "delta"
    # The delta (1 change) is past 5% of the base (1 listing): a base the next night.
    towns.set("alpha-ma", [entry("a1", A), entry("a2", B), entry("a3", C)])
    again = run(store, towns, slugs, tmp_path, NOW + timedelta(days=2))
    assert (again["kind"], again["reason"]) == ("base", "the delta has passed 5% of the base")
    assert staged(store)["delta"] is None
    assert job._base_due(staged(store), NOW + timedelta(days=9)) == "the base is 7 days old"


def test_no_first_base_when_too_many_files_fail(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for n in ("alpha-ma", "beta-ma", "gamma-ma"):
        towns.set(n, [entry(n[0] + "1", A)])
    towns.broken |= {"https://files.example/beta-ma/archive/", "https://files.example/gamma-ma/archive/"}
    problems = []
    night = run(store, towns, towns.slugs("alpha-ma", "beta-ma", "gamma-ma"), tmp_path, problems=problems)
    assert night["kind"] is None and "statesearch/ma/staged.json" not in store.objects
    assert "fetched: no base" in problems[-1] and night["stalled"]


def test_towns_of():
    places = {"1": {"site_town": "alpha-ma", "archive": "https://f/alpha/archive/"},
              "2": {"site_town": "beta-ma", "archive": None},
              "3": {"site_town": "off-ma", "archive": "https://f/off/archive/"}}
    listed = {"towns": [{"geoid": "4", "slug": "delta-ma", "prefix": "archive-only/ma/4"}]}
    assert job.towns_of(places, listed, "https://f/", {"3": {}}) == {
        "alpha-ma": "https://f/alpha/archive/", "delta-ma": "https://f/archive-only/ma/4/archive/"}


def test_a_town_back_as_the_base_has_it_is_fetched_again(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = towns.slugs("alpha-ma")
    run(store, towns, slugs, tmp_path)
    base_file = towns.files[slugs["alpha-ma"]]
    towns.set("alpha-ma", [entry("a1", A), entry("a2", B)])
    assert run(store, towns, slugs, tmp_path, NOW + timedelta(days=1))["entries"] == 1
    # The town's file goes back to what the base has: the delta's rows for it must go, not be carried.
    towns.files[slugs["alpha-ma"]] = base_file
    towns.fetched.clear()
    night = run(store, towns, slugs, tmp_path, NOW + timedelta(days=2))
    assert towns.fetched == ["alpha-ma"] and (night["entries"], night["gone"]) == (0, 0)


def test_a_town_added_then_dropped_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    monkeypatch.setattr(job, "REMOVE_SHARE", 1)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    run(store, towns, towns.slugs("alpha-ma"), tmp_path)
    towns.set("beta-ma", [entry("b1", C)])
    run(store, towns, towns.slugs("alpha-ma", "beta-ma"), tmp_path, NOW + timedelta(days=1))
    assert "beta-ma" in staged(store)["delta_towns"]
    night = run(store, towns, towns.slugs("alpha-ma"), tmp_path, NOW + timedelta(days=2))
    assert night["removed"] == 1 and "beta-ma" not in staged(store)["delta_towns"]


def test_a_base_again_waits_for_every_town_it_holds(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for n in ("alpha-ma", "beta-ma"):
        towns.set(n, [entry(n[0] + "1", A)])
    slugs = towns.slugs("alpha-ma", "beta-ma")
    run(store, towns, slugs, tmp_path)
    towns.broken.add(slugs["beta-ma"])
    problems = []
    night = run(store, towns, slugs, tmp_path, NOW + timedelta(days=8), problems)
    assert night["kind"] == "delta" and any("a delta tonight" in p for p in problems)
    towns.broken.clear()
    assert run(store, towns, slugs, tmp_path, NOW + timedelta(days=9))["kind"] == "base"


def test_a_town_with_no_search_file_yet_is_not_a_failure(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = {**towns.slugs("alpha-ma"), **towns.slugs("new-1-ma", "new-2-ma", "new-3-ma")}
    problems = []
    night = run(store, towns, slugs, tmp_path, problems=problems)
    assert (night["kind"], night["towns"], problems) == ("base", 1, [])


def test_a_short_town_list_stages_nothing(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for n in ("alpha-ma", "beta-ma", "gamma-ma", "delta-ma", "epsilon-ma", "zeta-ma"):
        towns.set(n, [entry(n[0] + "1", A)])
    run(store, towns, towns.slugs("alpha-ma", "beta-ma", "gamma-ma", "delta-ma", "epsilon-ma", "zeta-ma"), tmp_path)
    before = dict(store.objects)
    problems = []
    night = run(store, towns, towns.slugs("alpha-ma"), tmp_path, NOW + timedelta(days=1), problems)
    assert night["kind"] is None and store.objects == before
    assert run(store, towns, {}, tmp_path, NOW + timedelta(days=1))["reason"] == "no towns"


def test_an_unchanged_base_is_restaged_not_uploaded_again(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = towns.slugs("alpha-ma")
    run(store, towns, slugs, tmp_path)
    name = staged(store)["base"]
    body = store.objects[f"statesearch/ma/{name}"]
    del store.objects["statesearch/ma/staged.json"]
    store.objects["statesearch/ma/staged.json"] = json.dumps({**json.loads(json.dumps({
        "format": "publick-statesearch-staged", "version": 1, "state": "MA", "base": name, "delta": None,
        "base_built_at": NOW.isoformat(), "base_entries": 1, "delta_changes": 0, "delta_towns": {}}))}).encode()
    again = run(store, towns, slugs, tmp_path, NOW + timedelta(days=8))
    assert again["file"] == name and store.objects[f"statesearch/ma/{name}"] is body
    assert staged(store)["base_built_at"] == (NOW + timedelta(days=8)).isoformat()


def test_a_missing_manifest_means_a_base_again(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = towns.slugs("alpha-ma")
    run(store, towns, slugs, tmp_path)
    del store.objects[f"statesearch/ma/{job._manifest_name(staged(store)['base'])}"]
    problems = []
    night = run(store, towns, slugs, tmp_path, NOW + timedelta(days=1), problems)
    assert night["kind"] == "base" and "manifest" in problems[0]


def test_a_lost_manifest_is_written_again(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = towns.slugs("alpha-ma")
    run(store, towns, slugs, tmp_path)
    key = f"statesearch/ma/{job._manifest_name(staged(store)['base'])}"
    del store.objects[key]
    run(store, towns, slugs, tmp_path, NOW + timedelta(days=1))
    assert key in store.objects
    assert run(store, towns, slugs, tmp_path, NOW + timedelta(days=2))["kind"] == "delta"


def test_a_held_town_gone_404_is_a_failure_and_no_empty_base(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for n in ("alpha-ma", "beta-ma"):
        towns.set(n, [entry(n[0] + "1", A)])
    slugs = towns.slugs("alpha-ma", "beta-ma")
    run(store, towns, slugs, tmp_path)
    del towns.files[slugs["beta-ma"]]
    night = run(store, towns, slugs, tmp_path, NOW + timedelta(days=8))
    assert night["kind"] == "delta"
    # Every archive a 404 on a first night: no base, not an empty one.
    empty = FakeStore()
    night = run(empty, Towns(tmp_path / "none"), slugs, tmp_path)
    assert night["kind"] is None and night["stalled"] and not empty.objects


def test_a_failing_download_is_that_towns_alone(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for n in ("alpha-ma", "beta-ma", "gamma-ma", "delta-ma", "epsilon-ma", "zeta-ma"):
        towns.set(n, [entry(n[0] + "1", A)])
    slugs = towns.slugs("alpha-ma", "beta-ma", "gamma-ma", "delta-ma", "epsilon-ma", "zeta-ma")
    real = towns.file

    def flaky(archive, path):
        if "beta" in archive:
            raise RuntimeError("a protocol error mid-stream")
        return real(archive, path)
    problems = []
    night = job.night("ma", slugs, job.Staging(store, "ma"), tmp_path / "w", NOW, problems, towns.about, flaky)
    assert night["kind"] == "base" and night["towns"] == 5


def test_a_large_removal_needs_allowing(tmp_path):
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    names = ("alpha-ma", "beta-ma", "gamma-ma", "delta-ma", "epsilon-ma", "zeta-ma")
    for n in names:
        towns.set(n, [entry(n[0] + "1", A)])
    run(store, towns, towns.slugs(*names), tmp_path)
    night = job.night("ma", towns.slugs("alpha-ma"), job.Staging(store, "ma"), tmp_path / "w2",
                      NOW + timedelta(days=1), [], towns.about, towns.file, allow_remove=5)
    assert night["kind"] == "delta" and night["removed"] == 5


def test_a_town_read_unchanged_is_not_fetched_again(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    towns.set("alpha-ma", [entry("a1", A)])
    slugs = towns.slugs("alpha-ma")
    run(store, towns, slugs, tmp_path)
    # A new file (another digest) with the same listings: read once, then not again.
    towns.set("alpha-ma", [entry("a1", A)])
    db = sq.sqlite3.connect(towns.files[slugs["alpha-ma"]])
    db.execute("UPDATE meta SET value = 'f' || value WHERE key = 'digest'")
    db.commit()
    db.close()
    towns.fetched.clear()
    run(store, towns, slugs, tmp_path, NOW + timedelta(days=1))
    run(store, towns, slugs, tmp_path, NOW + timedelta(days=2))
    assert towns.fetched == ["alpha-ma"]
