"""A town's data folder kept in an object store, synced file by file (pipeline/town_data.py)."""

import hashlib
import io
import json
import tarfile
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from pipeline import config as config_module
from pipeline import data_format, town_data

AT = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)
CONFIG = {"slug": "nashua", "town": {"state_abbr": "NH"}, "storage": {"prefix": "nashua-nh"}, "town_data": {"mode": "both"}}
LOCK = "nashua-nh/locks/daily.json"


def error(code, headers=None):
    return ClientError({"Error": {"Code": code, "Message": code},
                        "ResponseMetadata": {"HTTPHeaders": headers or {}}}, "op")


class FakeS3:
    """An S3 bucket's objects, with conditional puts and deletes (If-None-Match: *, If-Match) as S3 answers them:
    If-Match on an object that isn't there is a 404. `before` runs a test's step once before an operation on a
    key ((operation, key) -> function), to put another run's request between a run's read and its write."""

    def __init__(self):
        self.objects = {}
        self.puts = []
        self.deletes = []
        self.gets = []
        self.before = {}
        self.broken = set()
        # A versioned bucket's earlier versions of each key, by VersionId (versioned=True).
        self.versioned = False
        self.versions = {}
        self.deleted = set()

    def etag(self, key):
        return f'"{hashlib.md5(self.objects[key]).hexdigest()}"'

    def step(self, operation, key):
        if (operation, key) in self.before:
            self.before.pop((operation, key))()
        if (operation, key) in self.broken:
            raise error("InternalError")

    def get_object(self, Bucket, Key, VersionId=None):
        self.step("get", Key)
        self.gets.append(Key)
        if VersionId is not None:
            if VersionId not in self.versions.get(Key, {}):
                raise error("NoSuchVersion")
            return {"Body": io.BytesIO(self.versions[Key][VersionId]), "ETag": '"v"'}
        if Key not in self.objects:
            # A versioned bucket answers a deleted object's read with its delete marker.
            raise error("NoSuchKey", {"x-amz-delete-marker": "true"} if Key in self.deleted else None)
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": self.etag(Key)}

    def put_object(self, Bucket, Key, Body, ContentType=None, IfNoneMatch=None, IfMatch=None):
        self.step("put", Key)
        if IfNoneMatch == "*" and Key in self.objects:
            raise error("PreconditionFailed")
        if IfMatch is not None:
            if Key not in self.objects:
                raise error("NoSuchKey")
            if self.etag(Key) != IfMatch:
                raise error("PreconditionFailed")
        self.objects[Key] = bytes(Body)
        self.puts.append(Key)
        if not self.versioned:
            return {"ETag": self.etag(Key)}
        version = f"v{len(self.puts)}"
        self.versions.setdefault(Key, {})[version] = bytes(Body)
        return {"ETag": self.etag(Key), "VersionId": version}

    def delete_object(self, Bucket, Key, IfMatch=None):
        self.step("delete", Key)
        if IfMatch is not None and Key in self.objects and self.etag(Key) != IfMatch:
            raise error("PreconditionFailed")
        if self.objects.pop(Key, None) is not None and self.versioned:
            self.deleted.add(Key)
        self.deletes.append(Key)

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + 2]
        more = start + 2 < len(keys)
        return {"Contents": [{"Key": k, "ETag": self.etag(k)} for k in page], "IsTruncated": more,
                **({"NextContinuationToken": str(start + 2)} if more else {})}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time is AT unless a test says otherwise, so no test depends on when it's run."""
    monkeypatch.setattr(town_data, "now", lambda: AT)


@pytest.fixture
def s3():
    return FakeS3()


@pytest.fixture
def store(s3):
    return town_data.Store(CONFIG, client=s3, bucket="town-data")


def folder(path, files):
    for name, content in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(content)
    return path


DAILY = {"run.json": '{"run": 1}', "meetings/meetings.json": "{}", "summaries/en/a.json": '{"a": 1}',
         "summaries/es/a.json": '{"a": "uno"}'}
RECORDINGS = {"meetings/recordings.json": '{"r": 1}', "meetings/recordings_status.json": '{"ok": true}'}
SETUP = {"README.md": "# Nashua's data", "static/wards.geojson": "{}", "311/requests.json": "[]"}
PRIVATE = {"summary-costs.json": '{"2026-12": {}}', "costs/runs/r.json": "{}"}


def saved(store, s3, data, writer="daily", run="d", files=None, store_only=False):
    """A run of the writer: lock, pull, the run's files, push."""
    town_data.lock(store, writer, run, at=AT)
    town_data.pull(store, data, writer, store_only=store_only, first=True)
    if files:
        folder(data, files)
    return town_data.push(store, data, writer, run, at=AT)


# ---- Which towns, and which files ----------------------------------------------------------------------

def test_without_a_bucket_or_a_mode_a_town_keeps_its_data_in_its_folder(monkeypatch):
    monkeypatch.delenv("TOWN_DATA_BUCKET", raising=False)
    assert town_data.mode(CONFIG) is None
    assert town_data.mode({"slug": "x"}, env={"TOWN_DATA_BUCKET": "b"}) is None
    assert town_data.mode({"town_data": {"mode": "git"}}, env={"TOWN_DATA_BUCKET": "b"}) is None
    assert town_data.mode(CONFIG, env={"TOWN_DATA_BUCKET": "b"}) == "both"
    with pytest.raises(town_data.TownDataError):
        town_data.mode({"town_data": {"mode": "s3"}}, env={"TOWN_DATA_BUCKET": "b"})


def test_a_town_kept_only_in_the_store_is_never_run_from_its_folder_without_the_bucket():
    with pytest.raises(town_data.TownDataError, match="TOWN_DATA_BUCKET isn't set"):
        town_data.mode({"town_data": {"mode": "store"}}, env={})


def test_a_dry_run_never_uses_the_store(monkeypatch):
    monkeypatch.setattr(town_data, "dry_run", lambda: True)
    assert town_data.mode(CONFIG, env={"TOWN_DATA_BUCKET": "b"}) is None
    assert town_data.mode({"town_data": {"mode": "store"}}, env={}) is None


def test_a_town_s_config_may_say_where_its_data_is_kept(tmp_path):
    config_module.check_town({"town_data": {"mode": "both"}}, "nashua.toml")
    with pytest.raises(SystemExit, match="isn't a table the engine reads"):
        config_module.check_town({"town_dat": {"mode": "both"}}, "nashua.toml")


def test_each_writer_owns_its_files_and_setup_and_cost_files_are_never_uploaded(tmp_path):
    data = folder(tmp_path / "data", {**DAILY, **RECORDINGS, **SETUP, **PRIVATE, "run.json.partial": "x",
                                      ".town-data/pulled.json": "{}"})
    (tmp_path / "elsewhere.json").write_text("{}")
    (data / "linked.json").symlink_to(tmp_path / "elsewhere.json")
    # Never a file through a link: it could be a cost record, or a file outside the folder.
    (data / "meetings" / "notes.json").symlink_to(data / "costs" / "runs" / "r.json")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "x.json").write_text("{}")
    (data / "linked").symlink_to(tmp_path / "elsewhere")
    assert sorted(town_data.local_files(data, "daily")) == sorted(DAILY)
    assert sorted(town_data.local_files(data, "recordings")) == sorted(RECORDINGS)
    assert sorted(town_data.local_files(data, "publish")) == []


def test_a_publish_is_saved_by_its_own_writer_and_never_by_the_daily_run(store, s3, tmp_path):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS})
    saved(store, s3, data)
    saved(store, s3, data, "recordings", "r")
    # A push run publishes the town: its record is its writer's alone.
    out = saved(store, s3, data, "publish", "p", files={"published.json": '{"p": 1}', "run.json": '{"run": 2}'})
    assert out["uploaded"] == 1 and out["files"] == 1 and "snapshot" not in out
    assert s3.objects["nashua-nh/data/run.json"] == b'{"run": 1}'
    # The daily run's push neither saves nor deletes it, with the file in its folder or not.
    (data / "published.json").unlink()
    town_data.pull(store, data, "daily", store_only=False)
    town_data.push(store, data, "daily", "d", at=AT)
    assert "nashua-nh/data/published.json" in s3.objects
    assert_listed(s3, "published.json", False)
    fresh = tmp_path / "fresh"
    town_data.pull(store, fresh, "daily", store_only=True)
    assert (fresh / "published.json").read_text() == '{"p": 1}' and (fresh / "run.json").read_text() == '{"run": 2}'


def test_a_file_an_older_engine_s_daily_run_saved_is_kept_by_the_publish_writer(store, s3, tmp_path, monkeypatch):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS, "published.json": '{"p": 1}'})
    monkeypatch.setattr(town_data, "PUBLISH_FILES", ())
    saved(store, s3, data)
    saved(store, s3, data, "recordings", "r")
    assert_listed(s3, "published.json", True)
    monkeypatch.setattr(town_data, "PUBLISH_FILES", ("published.json",))
    # The daily manifest keeps it until the publish writer's lists it; then drops it, without deleting the object.
    town_data.pull(store, data, "daily", store_only=False)
    town_data.push(store, data, "daily", "d", at=AT)
    assert_listed(s3, "published.json", True)
    saved(store, s3, data, "publish", "p")
    town_data.pull(store, data, "daily", store_only=False)
    town_data.push(store, data, "daily", "d", at=AT)
    assert_listed(s3, "published.json", False)
    assert s3.objects["nashua-nh/data/published.json"] == b'{"p": 1}'


def test_only_paths_that_stay_in_the_folder_are_the_store_s():
    for name in ("../escaped.txt", "a/../../b.json", "/etc/passwd", "a\\b.json", "", ".", "a//b"):
        assert not town_data.kept_here(name), name
    assert town_data.kept_here("summaries/en/a.json")


# ---- The lock -----------------------------------------------------------------------------------------

def test_one_run_of_a_writer_holds_the_lock(store):
    town_data.lock(store, "daily", "run-1", at=AT)
    town_data.lock(store, "daily", "run-1", at=AT)  # the same run, again
    with pytest.raises(town_data.Locked):
        town_data.lock(store, "daily", "run-2", at=AT + timedelta(hours=1))
    # The recordings run owns other files: it runs beside the daily run.
    town_data.lock(store, "recordings", "rec-1", at=AT)
    town_data.unlock(store, "daily", "run-2")  # not its lock: kept
    assert town_data.held_by(store, "daily")["run"] == "run-1"
    town_data.unlock(store, "daily", "run-1")
    town_data.lock(store, "daily", "run-2", at=AT)
    assert town_data.held_by(store, "daily")["run"] == "run-2"


def test_a_lock_lasts_as_long_as_its_run_asks_and_is_then_taken_over(store, capsys):
    town_data.lock(store, "daily", "run-1", hours=2, at=AT)
    with pytest.raises(town_data.Locked, match="until 2026-12-09T11:00:00"):
        town_data.lock(store, "daily", "run-2", at=AT + timedelta(hours=1, minutes=59))
    # The run taking it again renews it.
    town_data.lock(store, "daily", "run-1", hours=2, at=AT + timedelta(hours=1))
    with pytest.raises(town_data.Locked):
        town_data.lock(store, "daily", "run-2", at=AT + timedelta(hours=2, minutes=30))
    town_data.lock(store, "daily", "run-2", at=AT + timedelta(hours=3))
    assert town_data.held_by(store, "daily")["run"] == "run-2"
    assert "Took over nashua-nh's daily lock, held by run run-1" in capsys.readouterr().out
    # A lock that can't be read is past its time.
    store.client.objects[LOCK] = b"not json"
    town_data.lock(store, "daily", "run-3", at=AT)
    assert town_data.held_by(store, "daily")["run"] == "run-3"


def test_of_two_runs_taking_over_a_lock_at_once_one_does(store, s3):
    town_data.lock(store, "daily", "old", at=AT)
    later = AT + timedelta(hours=town_data.LOCK_HOURS + 1)
    # Run B takes it over after run A read the old lock, before A's write.
    s3.before[("put", LOCK)] = lambda: None  # A's first try, to create it, fails as the lock is there
    s3.before[("get", LOCK)] = lambda: s3.before.update(
        {("put", LOCK): lambda: town_data.lock(town_data.Store(CONFIG, client=s3, bucket="town-data"), "daily", "B",
                                               at=later)})
    with pytest.raises(town_data.Locked, match="held by run B"):
        town_data.lock(store, "daily", "A", at=later)
    assert town_data.held_by(store, "daily")["run"] == "B"


def test_a_lock_let_go_while_it_was_read_is_taken(store, s3):
    town_data.lock(store, "daily", "other", at=AT)
    s3.before[("get", LOCK)] = lambda: s3.objects.pop(LOCK)
    town_data.lock(store, "daily", "mine", at=AT)
    assert town_data.held_by(store, "daily")["run"] == "mine"


def test_a_lock_saved_though_its_answer_was_lost_is_the_run_s(store, s3):
    real = s3.put_object

    def saved_then_retried(**kwargs):
        real(**kwargs)
        raise error("PreconditionFailed")  # botocore's retry of a write that was saved
    s3.put_object = saved_then_retried
    with pytest.raises(town_data.Locked, match="changed each time"):
        town_data.lock(store, "daily", "mine", at=AT)  # every write "fails": never said to be held
    s3.put_object = real
    town_data.lock(store, "daily", "mine", at=AT)
    assert town_data.held_by(store, "daily")["run"] == "mine"


def test_a_run_lets_go_only_of_its_own_lock(store, s3):
    town_data.lock(store, "daily", "A", hours=1, at=AT)
    # B takes it over between A's read and its delete: B's is kept.
    s3.before[("delete", LOCK)] = lambda: town_data.lock(store, "daily", "B", at=AT + timedelta(hours=2))
    town_data.unlock(store, "daily", "A")
    assert town_data.held_by(store, "daily")["run"] == "B"


# ---- Push ---------------------------------------------------------------------------------------------

def test_a_push_uploads_what_changed_run_json_last_then_the_manifest_then_deletes(store, s3, tmp_path):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS, **SETUP, **PRIVATE})
    result = saved(store, s3, data)
    assert result["uploaded"] == 4 and result["deleted"] == 0
    data_puts = [k for k in s3.puts if "/data/" in k]
    assert data_puts[-1] == "nashua-nh/data/run.json"
    # A first push: an empty manifest before any file, and the manifest of what's saved after run.json.
    manifests = [i for i, k in enumerate(s3.puts) if k == "nashua-nh/manifests/daily.json"]
    assert manifests[0] < s3.puts.index("nashua-nh/data/meetings/meetings.json")
    assert manifests[-1] > s3.puts.index("nashua-nh/data/run.json")
    for name in [*SETUP, *PRIVATE, *RECORDINGS]:
        assert f"nashua-nh/data/{name}" not in s3.objects
    assert json.loads(s3.objects["nashua-nh/manifests/daily.json"])["town"] == "nashua-nh"
    # A second push uploads only what changed, and deletes what's gone once the manifest no longer lists it.
    s3.puts.clear()
    (data / "summaries/en/a.json").write_text('{"a": 2}')
    (data / "summaries/es/a.json").unlink()
    s3.before[("delete", "nashua-nh/data/summaries/es/a.json")] = lambda: (
        assert_listed(s3, "summaries/es/a.json", False))
    result = town_data.push(store, data, "daily", "d", at=AT)
    assert [k for k in s3.puts if "/data/" in k] == ["nashua-nh/data/summaries/en/a.json"]
    assert result["deleted"] == 1 and "nashua-nh/data/summaries/es/a.json" not in s3.objects


def assert_listed(s3, name, listed):
    assert (name in json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]) == listed


def test_only_the_run_holding_the_lock_saves(store, tmp_path):
    data = folder(tmp_path, DAILY)
    town_data.pull(store, data, "daily", store_only=False)
    with pytest.raises(town_data.TownDataError, match="doesn't hold"):
        town_data.push(store, data, "daily", "run-1", at=AT)
    town_data.lock(store, "daily", "run-1", at=AT)
    with pytest.raises(town_data.TownDataError, match="doesn't hold"):
        town_data.push(store, data, "daily", "run-2", at=AT)


def test_a_folder_not_pulled_whole_is_never_saved_over_the_store(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", {**DAILY, **RECORDINGS}))
    saved(store, s3, tmp_path / "a", "recordings", "r")
    # Pulled without a lock-holding run's pull: no mark.
    partial = folder(tmp_path / "partial", {"run.json": "{}"})
    town_data.lock(store, "daily", "d", at=AT + timedelta(hours=8))
    with pytest.raises(town_data.TownDataError, match="wasn't pulled whole"):
        town_data.push(store, partial, "daily", "d", at=AT)
    # A pull that failed partway leaves none.
    s3.broken.add(("get", "nashua-nh/data/summaries/en/a.json"))
    with pytest.raises(town_data.TownDataError, match="couldn't read"):
        town_data.pull(store, partial, "daily", store_only=True)
    with pytest.raises(town_data.TownDataError, match="wasn't pulled whole"):
        town_data.push(store, partial, "daily", "d", at=AT)
    assert "nashua-nh/data/summaries/es/a.json" in s3.objects
    # The recordings writer's folder without its transcripts is refused the same way.
    lone = folder(tmp_path / "lone", {"meetings/recordings_status.json": "{}"})
    town_data.lock(store, "recordings", "r2", at=AT + timedelta(hours=8))
    with pytest.raises(town_data.TownDataError, match="wasn't pulled whole"):
        town_data.push(store, lone, "recordings", "r2", at=AT)
    assert "nashua-nh/data/meetings/recordings.json" in s3.objects


def test_a_folder_pulled_before_another_run_saved_is_never_saved_over_it(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    stale = tmp_path / "stale"
    town_data.pull(store, stale, "daily", store_only=True)
    folder(tmp_path / "a", {"run.json": '{"run": 2}'})
    town_data.push(store, tmp_path / "a", "daily", "d", at=AT)
    town_data.unlock(store, "daily", "d")
    town_data.lock(store, "daily", "late", at=AT)
    with pytest.raises(town_data.TownDataError, match="changed since the folder was pulled"):
        town_data.push(store, stale, "daily", "late", at=AT)


def test_a_folder_without_the_writer_s_files_is_never_saved_over_the_store(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    empty = tmp_path / "empty"
    town_data.pull(store, empty, "daily", store_only=False)
    with pytest.raises(town_data.TownDataError, match="nothing is saved over them"):
        town_data.push(store, empty, "daily", "d", at=AT)


def test_files_that_couldn_t_be_uploaded_stay_as_the_manifest_had_them(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    folder(data, {"summaries/en/a.json": '{"a": 2}', "summaries/en/b.json": '{"b": 1}', "run.json": '{"run": 2}'})
    (data / "summaries/es/a.json").unlink()
    s3.broken.add(("put", "nashua-nh/data/summaries/en/a.json"))
    with pytest.raises(town_data.TownDataError, match="2 of nashua-nh's files weren't saved"):
        town_data.push(store, data, "daily", "d", at=AT)
    files = json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    assert files["summaries/en/a.json"]["sha256"] == hashlib.sha256(b'{"a": 1}').hexdigest()
    assert "summaries/en/b.json" in files and "summaries/es/a.json" in files
    assert s3.objects["nashua-nh/data/run.json"] == b'{"run": 1}'  # not the sign of a finished run
    assert "nashua-nh/data/summaries/es/a.json" in s3.objects  # nothing deleted
    # The next push saves the rest.
    s3.broken.clear()
    town_data.push(store, data, "daily", "d", at=AT)
    assert s3.objects["nashua-nh/data/summaries/en/a.json"] == b'{"a": 2}'
    assert s3.objects["nashua-nh/data/run.json"] == b'{"run": 2}'
    assert "nashua-nh/data/summaries/es/a.json" not in s3.objects


def test_a_file_the_store_lost_is_saved_again_or_taken_off_the_manifest(store, s3, tmp_path, capsys):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    s3.objects.pop("nashua-nh/data/summaries/en/a.json")
    # While both are kept, the folder has it: the next push saves it again.
    result = town_data.pull(store, data, "daily", store_only=False, compare=True)
    assert result["missing"] == ["summaries/en/a.json"]
    assert "which the store doesn't have" in capsys.readouterr().out
    town_data.push(store, data, "daily", "d", at=AT)
    assert s3.objects["nashua-nh/data/summaries/en/a.json"] == b'{"a": 1}'
    # Kept only in the store, a pull leaves it out, and the push takes it off the manifest: never stuck.
    s3.objects.pop("nashua-nh/data/summaries/en/a.json")
    fresh = tmp_path / "fresh"
    assert town_data.pull(store, fresh, "daily", store_only=True)["pulled"] == 3
    town_data.push(store, fresh, "daily", "d", at=AT)
    assert_listed(s3, "summaries/en/a.json", False)
    assert town_data.pull(store, tmp_path / "again", "daily", store_only=True)["pulled"] == 3


def test_a_file_moved_to_the_other_writer_is_never_lost(store, s3, tmp_path, monkeypatch):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS, "meetings/youtube.json": '{"y": 1}'})
    saved(store, s3, data)
    saved(store, s3, data, "recordings", "r")
    # A newer engine makes it the recordings writer's: the daily run's manifest keeps it until the other lists it.
    monkeypatch.setattr(town_data, "RECORDINGS_FILES", (*town_data.RECORDINGS_FILES, "meetings/youtube.json"))
    town_data.pull(store, data, "daily", store_only=False)
    town_data.push(store, data, "daily", "d", at=AT)
    assert_listed(s3, "meetings/youtube.json", True)
    assert "nashua-nh/data/meetings/youtube.json" in s3.objects
    fresh = tmp_path / "fresh"
    town_data.pull(store, fresh, "recordings", store_only=True)
    assert (fresh / "meetings/youtube.json").read_text() == '{"y": 1}'
    town_data.push(store, fresh, "recordings", "r", at=AT)
    town_data.pull(store, data, "daily", store_only=False)
    town_data.push(store, data, "daily", "d", at=AT)
    assert_listed(s3, "meetings/youtube.json", False)
    assert "nashua-nh/data/meetings/youtube.json" in s3.objects


def test_a_push_of_some_files_alone_uploads_them_and_the_manifest_without_listing_the_store(store, s3, tmp_path):
    s3.versioned = True
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS})
    saved(store, s3, data)
    before = json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    snapshots = [k for k in s3.objects if "/snapshots/" in k]
    # A step after the run changes run.json; another file changed too isn't saved, since it isn't named.
    folder(data, {"run.json": '{"run": 1, "alerts_send": {"status": "sent"}}', "summaries/en/a.json": '{"a": 2}'})
    s3.puts.clear()
    s3.list_objects_v2 = None  # never listed
    result = town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])
    assert result == {"uploaded": 1, "deleted": 0, "files": len(before)}
    assert s3.puts == ["nashua-nh/data/run.json", "nashua-nh/manifests/daily.json"]
    manifest = json.loads(s3.objects["nashua-nh/manifests/daily.json"])
    after = manifest["files"]
    assert after["run.json"]["sha256"] == hashlib.sha256((data / "run.json").read_bytes()).hexdigest()
    assert after["run.json"]["version"] == list(s3.versions["nashua-nh/data/run.json"])[-1]
    assert {n: e for n, e in after.items() if n != "run.json"} == {n: e for n, e in before.items() if n != "run.json"}
    assert manifest["formats"] == town_data.formats("daily") and manifest["run"] == "d"
    assert [k for k in s3.objects if "/snapshots/" in k] == snapshots and not s3.deletes
    assert town_data.record_listed(data)
    # No snapshot even once one is due.
    town_data.lock(store, "daily", "d", hours=24 * 7, at=AT + timedelta(days=8))
    town_data.push(store, data, "daily", "d", at=AT + timedelta(days=8), only=["run.json"])
    assert [k for k in s3.objects if "/snapshots/" in k] == snapshots
    # The folder's mark follows the manifest: another push --only, and a full push, go on from it.
    folder(data, {"run.json": '{"run": 1, "alerts_send": {"status": "nothing"}}'})
    town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])
    del s3.list_objects_v2
    s3.puts.clear()
    town_data.push(store, data, "daily", "d", at=AT)
    assert [k for k in s3.puts if "/data/" in k] == ["nashua-nh/data/summaries/en/a.json"]


def test_files_pushed_alone_are_uploaded_run_json_last(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    folder(data, {"run.json": '{"run": 2}', "summaries/en/a.json": '{"a": 2}'})
    s3.puts.clear()
    town_data.push(store, data, "daily", "d", at=AT, only=["run.json", "summaries/en/a.json", "run.json"])
    assert s3.puts == ["nashua-nh/data/summaries/en/a.json", "nashua-nh/data/run.json",
                       "nashua-nh/manifests/daily.json"]
    # One that couldn't be uploaded fails the push, before run.json, with the manifest as it was.
    folder(data, {"run.json": '{"run": 3}', "summaries/en/a.json": '{"a": 3}'})
    manifest = s3.objects["nashua-nh/manifests/daily.json"]
    s3.broken.add(("put", "nashua-nh/data/summaries/en/a.json"))
    with pytest.raises(town_data.TownDataError, match="couldn't"):
        town_data.push(store, data, "daily", "d", at=AT, only=["summaries/en/a.json", "run.json"])
    assert s3.objects["nashua-nh/data/run.json"] == b'{"run": 2}'
    assert s3.objects["nashua-nh/manifests/daily.json"] == manifest
    # The next push saves them.
    s3.broken.clear()
    town_data.push(store, data, "daily", "d", at=AT)
    assert s3.objects["nashua-nh/data/run.json"] == b'{"run": 3}'


def test_files_are_pushed_alone_only_after_a_push_that_saved_every_file(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    # A folder only pulled, never pushed from: its other files may not be the manifest's.
    town_data.lock(store, "daily", "d", at=AT)
    town_data.pull(store, data, "daily", store_only=False, first=True)
    with pytest.raises(town_data.TownDataError, match="push without --only"):
        town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])
    assert s3.puts == [LOCK]
    town_data.push(store, data, "daily", "d", at=AT)
    pulled = tmp_path / "b"
    town_data.pull(store, pulled, "daily", store_only=True)
    with pytest.raises(town_data.TownDataError, match="push without --only"):
        town_data.push(store, pulled, "daily", "d", at=AT, only=["run.json"])
    # A push that failed partway: the files it couldn't save aren't the manifest's.
    folder(data, {"summaries/en/a.json": '{"a": 2}', "run.json": '{"run": 2}'})
    s3.broken.add(("put", "nashua-nh/data/summaries/en/a.json"))
    with pytest.raises(town_data.TownDataError, match="weren't saved"):
        town_data.push(store, data, "daily", "d", at=AT)
    s3.broken.clear()
    with pytest.raises(town_data.TownDataError, match="push without --only"):
        town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])
    town_data.push(store, data, "daily", "d", at=AT)
    town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])


@pytest.mark.parametrize("stop", ["list", "lock"])
def test_a_full_push_stopped_before_its_end_is_never_followed_by_files_pushed_alone(store, s3, tmp_path, stop):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])
    # The run writes a new file and a new run.json; its full push stops before saving them, without failing a file.
    folder(data, {"summaries/en/new.json": '{"n": 1}', "run.json": '{"run": 2}'})
    if stop == "list":
        s3.list_objects_v2 = lambda **kw: (_ for _ in ()).throw(error("InternalError"))
        with pytest.raises(town_data.TownDataError, match="couldn't list"):
            town_data.push(store, data, "daily", "d", at=AT)
        del s3.list_objects_v2
    else:
        # Another run takes the lock over while the files upload: the check after them stops the push.
        s3.before[("put", "nashua-nh/data/summaries/en/new.json")] = lambda: town_data.lock(
            store, "daily", "other", at=AT + timedelta(hours=8))
        with pytest.raises(town_data.TownDataError, match="doesn't hold"):
            town_data.push(store, data, "daily", "d")
        town_data.unlock(store, "daily", "other")
        town_data.lock(store, "daily", "d", at=AT)
    with pytest.raises(town_data.TownDataError, match="push without --only"):
        town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])
    assert_listed(s3, "summaries/en/new.json", False)
    town_data.push(store, data, "daily", "d", at=AT)
    assert_listed(s3, "summaries/en/new.json", True)
    town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])


def test_files_are_never_pushed_alone_over_a_first_push_stopped_before_its_manifest(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    manifest, etag = store.manifest("daily")
    s3.objects["nashua-nh/manifests/daily.json"] = (json.dumps({**manifest, "first": True}) + "\n").encode()
    mark = town_data.read_mark(data)
    town_data.write_mark(data, {**mark["manifests"], "daily": s3.etag("nashua-nh/manifests/daily.json")},
                         mark["unfinished"], mark.get("recorded"), mark["pushed"])
    with pytest.raises(town_data.TownDataError, match="push without --only"):
        town_data.push(store, data, "daily", "d", at=AT, only=["run.json"])


def test_a_run_saves_a_file_alone_while_it_goes_on_from_a_folder_only_pulled(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    before = json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    # The next run pulls, changes files, and writes its batch file: that file alone is saved at once.
    data = tmp_path / "b"
    town_data.pull(store, data, "daily", store_only=True)
    folder(data, {"summary-batch.json": '{"id": "batch-1"}', "summaries/en/a.json": '{"a": 2}', "run.json": '{"run": 2}'})
    s3.puts.clear()
    s3.list_objects_v2 = None  # never listed
    result = town_data.push(store, data, "daily", "d", at=AT, only=["summary-batch.json"], mid_run=True)
    assert result == {"uploaded": 1, "deleted": 0, "files": len(before) + 1}
    assert s3.puts == ["nashua-nh/data/summary-batch.json", "nashua-nh/manifests/daily.json"]
    after = json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    # Every other entry is the store's, as pulled: the run's other changes wait for its own push.
    assert {n: e for n, e in after.items() if n != "summary-batch.json"} == before
    del s3.list_objects_v2
    # A run stopped here leaves the batch file for the next pull, with the rest as it was.
    stopped = tmp_path / "c"
    town_data.pull(store, stopped, "daily", store_only=True)
    assert (stopped / "summary-batch.json").read_text() == '{"id": "batch-1"}'
    assert (stopped / "summaries/en/a.json").read_text() == '{"a": 1}'
    # Its own push goes on from the mark the save left, and saves the rest, not the batch file again.
    s3.puts.clear()
    town_data.push(store, data, "daily", "d", at=AT)
    assert [k for k in s3.puts if "/data/" in k] == ["nashua-nh/data/summaries/en/a.json", "nashua-nh/data/run.json"]


def test_a_run_never_saves_its_run_record_alone_while_it_goes_on(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    data = tmp_path / "b"
    town_data.pull(store, data, "daily", store_only=True)
    folder(data, {"run.json": '{"run": 2}'})
    s3.puts.clear()
    with pytest.raises(town_data.TownDataError, match="saved only with or after"):
        town_data.push(store, data, "daily", "d", at=AT, only=["run.json"], mid_run=True)
    assert not s3.puts


def test_a_run_saves_nothing_alone_while_it_goes_on_before_the_writers_first_push(store, s3, tmp_path):
    data = folder(tmp_path / "a", {"summary-batch.json": "{}"})
    town_data.lock(store, "daily", "d", at=AT)
    town_data.pull(store, data, "daily", store_only=True, first=True)
    with pytest.raises(town_data.TownDataError, match="push without --only"):
        town_data.push(store, data, "daily", "d", at=AT, only=["summary-batch.json"], mid_run=True)
    assert s3.puts == [LOCK]


@pytest.mark.parametrize("lost", ["answer", "mark"])
def test_a_manifest_a_mid_run_save_wrote_without_its_mark_is_taken_by_the_runs_own_push(store, s3, tmp_path,
                                                                                         monkeypatch, lost):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    data = tmp_path / "b"
    town_data.pull(store, data, "daily", store_only=True)
    folder(data, {"summary-batch.json": '{"id": "batch-1"}', "summaries/en/a.json": '{"a": 2}'})
    save_manifest, write_mark = town_data.save_manifest, town_data.write_mark

    class Stopped(Exception):
        pass

    def answer_lost(*args):
        save_manifest(*args)  # saved in the store, but the run never learns its ETag
        raise town_data.TownDataError("town data: couldn't save nashua-nh/manifests/daily.json: read timeout")

    def killed_before_the_mark(data_dir, etags, *args):
        if etags.get("daily") != town_data.read_mark(data_dir)["manifests"]["daily"]:
            raise Stopped()
        write_mark(data_dir, etags, *args)
    if lost == "answer":
        monkeypatch.setattr(town_data, "save_manifest", answer_lost)
        with pytest.raises(town_data.TownDataError, match="read timeout"):
            town_data.push(store, data, "daily", "d", at=AT, only=["summary-batch.json"], mid_run=True)
    else:
        monkeypatch.setattr(town_data, "write_mark", killed_before_the_mark)
        with pytest.raises(Stopped):
            town_data.push(store, data, "daily", "d", at=AT, only=["summary-batch.json"], mid_run=True)
    monkeypatch.undo()
    assert_listed(s3, "summary-batch.json", True)
    # The run's own push takes the manifest for its own, and saves the rest.
    s3.puts.clear()
    town_data.push(store, data, "daily", "d", at=AT + timedelta(minutes=5))
    assert [k for k in s3.puts if "/data/" in k] == ["nashua-nh/data/summaries/en/a.json"]
    assert "saving" not in town_data.read_mark(data)


def test_a_manifest_another_run_saved_is_refused_even_after_a_mid_run_save_lost_its_answer(store, s3, tmp_path,
                                                                                            monkeypatch):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    data = tmp_path / "b"
    town_data.pull(store, data, "daily", store_only=True)
    folder(data, {"summary-batch.json": "{}"})
    monkeypatch.setattr(town_data, "save_manifest", lambda *a: (_ for _ in ()).throw(
        town_data.TownDataError("town data: couldn't save nashua-nh/manifests/daily.json: read timeout")))
    with pytest.raises(town_data.TownDataError, match="read timeout"):
        town_data.push(store, data, "daily", "d", at=AT, only=["summary-batch.json"], mid_run=True)
    monkeypatch.undo()
    # Another run (its lock taken over) saved the manifest since: never taken for this run's.
    other = tmp_path / "c"
    town_data.lock(store, "daily", "other", at=AT + timedelta(hours=8))
    town_data.pull(store, other, "daily", store_only=True)
    town_data.push(store, other, "daily", "other", at=AT + timedelta(hours=8))
    town_data.unlock(store, "daily", "other")
    town_data.lock(store, "daily", "d", at=AT)
    with pytest.raises(town_data.TownDataError, match="changed since the folder was pulled"):
        town_data.push(store, data, "daily", "d", at=AT)


def test_the_recordings_writer_pushes_its_files_alone(store, s3, tmp_path):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS})
    saved(store, s3, data)
    saved(store, s3, data, "recordings", "r")
    folder(data, {"meetings/recordings_status.json": '{"ok": false}'})
    s3.puts.clear()
    town_data.push(store, data, "recordings", "r", at=AT, only=["meetings/recordings_status.json"])
    assert s3.puts == ["nashua-nh/data/meetings/recordings_status.json", "nashua-nh/manifests/recordings.json"]
    with pytest.raises(town_data.TownDataError, match="isn't the recordings writer's"):
        town_data.push(store, data, "recordings", "r", at=AT, only=["run.json"])


def test_a_file_pushed_alone_must_be_the_writer_s_and_in_the_folder(store, s3, tmp_path):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS, **SETUP, **PRIVATE})
    saved(store, s3, data)
    s3.puts.clear()
    for name in ["meetings/recordings.json", "README.md", "summary-costs.json", "costs/runs/r.json", "../x.json",
                 "/etc/passwd", f"{town_data.MARK}"]:
        with pytest.raises(town_data.TownDataError, match="isn't the daily writer's"):
            town_data.push(store, data, "daily", "d", at=AT, only=[name])
    for name in ["summaries/en/b.json", "summaries"]:
        with pytest.raises(town_data.TownDataError, match="isn't in"):
            town_data.push(store, data, "daily", "d", at=AT, only=[name])
    # A link in the folder is never read through.
    (data / "summaries/en/link.json").symlink_to(data / "summary-costs.json")
    with pytest.raises(town_data.TownDataError, match="isn't in"):
        town_data.push(store, data, "daily", "d", at=AT, only=["summaries/en/link.json"])
    assert not s3.puts
    # And it's the lock's run, from the folder pulled, as any push.
    with pytest.raises(town_data.TownDataError, match="doesn't hold"):
        town_data.push(store, data, "daily", "other", at=AT, only=["run.json"])


# ---- Pull ---------------------------------------------------------------------------------------------

def test_a_pull_compares_the_folder_with_the_store_and_leaves_it_as_it_is_while_both_are_kept(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    saved(store, s3, folder(tmp_path / "a", RECORDINGS), "recordings", "r")
    # git's copy: one file changed, one the store doesn't have, one missing.
    git = folder(tmp_path / "git", {**DAILY, "meetings/meetings.json": '{"old": 1}', "words.txt": "x"})
    (git / "summaries/es/a.json").unlink()
    s3.gets.clear()
    result = town_data.pull(store, git, "daily", store_only=False, compare=True)
    assert result["pulled"] == 0 and not [k for k in s3.gets if "/data/" in k]
    assert result["changed"] == ["meetings/meetings.json"]
    assert result["only_here"] == ["words.txt"]
    assert result["only_in_store"] == ["meetings/recordings.json", "meetings/recordings_status.json",
                                       "summaries/es/a.json"]
    assert (git / "meetings/meetings.json").read_text() == '{"old": 1}'
    assert (git / ".town-data/.gitignore").read_text() == "*\n"


def test_a_pull_from_the_store_alone_downloads_only_what_the_folder_lacks(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    saved(store, s3, folder(tmp_path / "a", RECORDINGS), "recordings", "r")
    fresh = tmp_path / "fresh"
    assert town_data.pull(store, fresh, "daily", store_only=True)["pulled"] == 6
    assert sorted(town_data.local_files(fresh, "daily")) == sorted(DAILY)
    assert sorted(town_data.local_files(fresh, "recordings")) == sorted(RECORDINGS)
    (fresh / "run.json").write_text("changed here")
    assert town_data.pull(store, fresh, "daily", store_only=True)["pulled"] == 1
    assert (fresh / "run.json").read_text() == DAILY["run.json"]


def test_a_writer_kept_only_in_the_store_never_starts_from_empty(store, s3, tmp_path):
    with pytest.raises(town_data.TownDataError, match="isn't started from empty"):
        town_data.pull(store, tmp_path, "daily", store_only=True)
    assert town_data.pull(store, tmp_path, "daily", store_only=True, first=True)["empty"]
    # While both are written, an empty store is the first push's to fill.
    assert town_data.pull(store, tmp_path, "daily", store_only=False)["empty"]
    # The other writer's data isn't this writer's.
    saved(store, s3, folder(tmp_path / "a", RECORDINGS), "recordings", "r")
    with pytest.raises(town_data.TownDataError, match="no daily manifest"):
        town_data.pull(store, tmp_path / "b", "daily", store_only=True)


def test_first_starts_the_daily_writer_from_empty_only_when_the_store_has_none_of_its_data(store, s3, tmp_path):
    # A town kept in "store" from the start: nothing saved yet, so its first fetch starts from empty.
    assert town_data.pull(store, tmp_path / "new", "daily", store_only=True, first=True)["empty"]
    # Its recordings saved first: still the daily writer's first run.
    saved(store, s3, folder(tmp_path / "r", RECORDINGS), "recordings", "r")
    assert town_data.pull(store, tmp_path / "rec", "daily", store_only=True, first=True)["files"] == len(RECORDINGS)
    # Without --first, a store with none of its daily data says what's needed.
    with pytest.raises(town_data.TownDataError, match="--first for a town's first run"):
        town_data.pull(store, tmp_path / "plain", "daily", store_only=True)
    # A daily manifest lost with its files left: --first doesn't start it over, and without it the refusal says why,
    # not --first.
    s3.objects["nashua-nh/data/run.json"] = b"{}"
    with pytest.raises(town_data.TownDataError, match="the store has daily files"):
        town_data.pull(store, tmp_path / "lost", "daily", store_only=True, first=True)
    with pytest.raises(town_data.TownDataError, match="the store has daily files"):
        town_data.pull(store, tmp_path / "lost2", "daily", store_only=True)
    del s3.objects["nashua-nh/data/run.json"]
    # Nor once a snapshot was made, which only a daily push makes and nothing deletes.
    s3.objects["nashua-nh/snapshots/2026-10-01.tar.gz"] = b"tar"
    with pytest.raises(town_data.TownDataError, match="it has snapshots"):
        town_data.pull(store, tmp_path / "snap", "daily", store_only=True, first=True)
    del s3.objects["nashua-nh/snapshots/2026-10-01.tar.gz"]
    # Nor a daily manifest that was deleted.
    s3.deleted.add("nashua-nh/manifests/daily.json")
    with pytest.raises(town_data.TownDataError, match="its manifest was deleted"):
        town_data.pull(store, tmp_path / "deleted", "daily", store_only=True, first=True)


def test_a_town_s_first_recording_or_push_after_it_moved_starts_from_empty(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    # Neither writer has saved anything: their first run since the town moved.
    for writer in ("recordings", "publish"):
        assert town_data.pull(store, tmp_path / writer, writer, store_only=True)["files"] == len(DAILY)
    # A recordings file in the store with no manifest listing it: the manifest was lost, so it doesn't start empty.
    s3.objects["nashua-nh/data/meetings/recordings.json"] = b"{}"
    with pytest.raises(town_data.TownDataError, match="no recordings manifest"):
        town_data.pull(store, tmp_path / "c", "recordings", store_only=True)
    assert town_data.pull(store, tmp_path / "d", "publish", store_only=True)["files"] == len(DAILY)


def test_a_first_push_stopped_before_its_manifest_is_taken_up_by_the_next_run(store, s3, tmp_path):
    s3.versioned = True
    saved(store, s3, folder(tmp_path / "a", DAILY))
    # The first recordings push saves an empty manifest, then its files; stopped before the manifest of what's saved.
    data = tmp_path / "r"
    town_data.lock(store, "recordings", "r", at=AT)
    town_data.pull(store, data, "recordings", store_only=True)
    folder(data, RECORDINGS)
    put, manifests = s3.put_object, []

    def stopped(**kwargs):
        if kwargs["Key"] == "nashua-nh/manifests/recordings.json":
            manifests.append(kwargs["Key"])
            if len(manifests) == 2:
                raise KeyboardInterrupt  # The job, stopped.
        return put(**kwargs)
    s3.put_object = stopped
    with pytest.raises(KeyboardInterrupt):
        town_data.push(store, data, "recordings", "r", at=AT)
    s3.put_object = put
    assert json.loads(s3.objects["nashua-nh/manifests/recordings.json"])["files"] == {}
    # The next run, in a new folder, isn't refused and takes the files that push saved; its push lists them.
    again = tmp_path / "again"
    town_data.pull(store, again, "recordings", store_only=True)
    # Its mark says the recordings manifest is a first push's, unfinished: nothing saved by it yet counts.
    assert town_data.read_mark(again)["unfinished"] == ["recordings"]
    assert not town_data.has_saved(again, "recordings") and town_data.has_saved(again, "daily")
    assert {n: (again / n).read_text() for n in RECORDINGS} == RECORDINGS
    assert town_data.push(store, again, "recordings", "r", at=AT)["files"] == 2
    manifest = json.loads(s3.objects["nashua-nh/manifests/recordings.json"])
    assert sorted(manifest["files"]) == sorted(RECORDINGS) and "first" not in manifest
    # Its push finished it: the mark says so.
    assert town_data.has_saved(again, "recordings")
    # The daily writer's files are untouched by it.
    assert town_data.pull(store, tmp_path / "b", "daily", store_only=True)["files"] == len(DAILY) + len(RECORDINGS)


def test_a_manifest_deleted_with_its_files_is_refused(store, s3, tmp_path):
    s3.versioned = True
    saved(store, s3, folder(tmp_path / "a", DAILY))
    saved(store, s3, folder(tmp_path / "a", RECORDINGS), writer="recordings", run="r")
    # Its delete markers the current versions: not a writer that never saved.
    for key in ("manifests/recordings.json", "data/meetings/recordings.json", "data/meetings/recordings_status.json"):
        store.delete(f"nashua-nh/{key}")
    assert not any(town_data.owner(n) == "recordings" for n in store.stored())
    with pytest.raises(town_data.TownDataError, match="no recordings manifest"):
        town_data.pull(store, tmp_path / "gone", "recordings", store_only=True)


def test_a_file_another_writer_lists_doesn_t_stop_a_writer_s_first_run(store, s3, tmp_path):
    # An older engine's daily run saved the publish record: the daily manifest lists it, so the publish writer,
    # which owns it now, still has never saved.
    data = folder(tmp_path / "a", {**DAILY, "published.json": '{"p": 1}'})
    town_data.lock(store, "daily", "d", at=AT)
    town_data.pull(store, data, "daily", store_only=False, first=True)
    real = town_data.owner
    town_data.owner = lambda n: "daily" if n == "published.json" else real(n)
    try:
        town_data.push(store, data, "daily", "d", at=AT)
    finally:
        town_data.owner = real
    assert "published.json" in json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"]
    town_data.pull(store, tmp_path / "p", "publish", store_only=True)


def test_an_unreadable_store_fails_the_pull(store, s3, tmp_path):
    def broken(**kwargs):
        raise error("AccessDenied")
    s3.get_object = broken
    with pytest.raises(town_data.TownDataError, match="couldn't read"):
        town_data.pull(store, tmp_path, "daily", store_only=False)


def test_a_manifest_naming_a_path_outside_the_folder_is_left_out(store, s3, tmp_path, capsys):
    s3.objects["nashua-nh/manifests/daily.json"] = json.dumps({"files": {
        "../../escaped.txt": {"sha256": "x"}, "run.json": {"sha256": hashlib.sha256(b"{}").hexdigest()}}}).encode()
    s3.objects["nashua-nh/data/run.json"] = b"{}"
    town_data.pull(store, tmp_path / "town" / "data", "daily", store_only=True)
    assert not (tmp_path / "escaped.txt").exists()
    assert (tmp_path / "town" / "data" / "run.json").read_text() == "{}"
    assert "lists '../../escaped.txt', which isn't a file the store keeps" in capsys.readouterr().out


def test_a_manifest_another_town_wrote_is_refused(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    salem = town_data.Store({**CONFIG, "slug": "salem", "town": {"state_abbr": "MA"}}, client=s3, bucket="town-data")
    with pytest.raises(town_data.TownDataError, match="two towns have the same storage prefix"):
        town_data.pull(salem, tmp_path / "salem", "daily", store_only=True)
    s3.objects["nashua-nh/manifests/daily.json"] = b"not json"
    with pytest.raises(town_data.TownDataError, match="manifest can't be read"):
        town_data.pull(store, tmp_path / "b", "daily", store_only=True)


# ---- Snapshots ----------------------------------------------------------------------------------------

def test_a_snapshot_is_made_weekly_and_never_written_over(store, s3, tmp_path):
    data = folder(tmp_path, {**DAILY, **RECORDINGS, **SETUP, **PRIVATE})
    s3.objects["nashua-nh/snapshots/notes.tar.gz"] = b"not ours"
    assert saved(store, s3, data)["snapshot"] == "nashua-nh/snapshots/2026-12-09.tar.gz"
    with tarfile.open(fileobj=io.BytesIO(s3.objects["nashua-nh/snapshots/2026-12-09.tar.gz"])) as tar:
        assert sorted(tar.getnames()) == sorted(f"data/{n}" for n in {**DAILY, **RECORDINGS})
    town_data.lock(store, "daily", "d", at=AT + timedelta(days=6))
    assert town_data.push(store, data, "daily", "d", at=AT + timedelta(days=6))["snapshot"] is None
    town_data.lock(store, "daily", "d", at=AT + timedelta(days=7))
    assert town_data.push(store, data, "daily", "d", at=AT + timedelta(days=7))["snapshot"] == \
        "nashua-nh/snapshots/2026-12-16.tar.gz"
    # One made by another run the same day is left as it is.
    s3.objects["nashua-nh/snapshots/2026-12-23.tar.gz"] = b"other"
    s3.objects.pop("nashua-nh/snapshots/2026-12-16.tar.gz")
    s3.objects.pop("nashua-nh/snapshots/2026-12-09.tar.gz")
    assert town_data.snapshot(store, data, AT + timedelta(days=14)) is None
    assert s3.objects["nashua-nh/snapshots/2026-12-23.tar.gz"] == b"other"
    # The recordings writer makes none.
    assert "snapshot" not in saved(store, s3, data, "recordings", "r")


def test_a_push_without_the_snapshot_leaves_it_for_the_next(store, s3, tmp_path):
    data = folder(tmp_path, DAILY)
    town_data.lock(store, "daily", "d", at=AT)
    town_data.pull(store, data, "daily", store_only=True, first=True)
    out = town_data.push(store, data, "daily", "d", at=AT, make_snapshot=False)
    assert "snapshot" not in out and out["files"] == len(DAILY)
    assert not [k for k in s3.objects if "/snapshots/" in k]
    assert town_data.push(store, data, "daily", "d", at=AT)["snapshot"] == "nashua-nh/snapshots/2026-12-09.tar.gz"


# ---- The command line ---------------------------------------------------------------------------------

def test_the_command_line_does_nothing_for_a_town_without_the_store(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("TOWN_DATA_BUCKET", raising=False)
    monkeypatch.setattr(town_data, "load_config", lambda town: CONFIG)
    monkeypatch.setattr("sys.argv", ["town_data", "push", "--data", str(tmp_path), "--run", "1"])
    assert town_data.main() == 0
    assert "keeps its data in its folder alone" in capsys.readouterr().out
    monkeypatch.setattr(town_data, "load_config", lambda town: {**CONFIG, "town_data": {"mode": "store"}})
    assert town_data.main() == 1
    assert "TOWN_DATA_BUCKET isn't set" in capsys.readouterr().out


def test_the_command_line_compares_and_reports(monkeypatch, tmp_path, s3, capsys):
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    monkeypatch.setattr(town_data, "load_config", lambda town: CONFIG)
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    store = town_data.Store(CONFIG, client=s3, bucket="town-data")
    saved(store, s3, folder(tmp_path / "a", DAILY))
    git = folder(tmp_path / "git", {**DAILY, "run.json": '{"run": 0}'})
    report = tmp_path / "compare" / "nashua.json"
    monkeypatch.setattr("sys.argv", ["town_data", "pull", "--data", str(git), "--compare", str(report)])
    assert town_data.main() == 0
    assert json.loads(report.read_text())["changed"] == ["run.json"]
    assert "1 files differ between the folder and the store" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["town_data", "push", "--data", str(git), "--run", "other"])
    assert town_data.main() == 1
    monkeypatch.setattr("sys.argv", ["town_data", "lock", "--run", "other", "--hours", "5.5"])
    assert town_data.main() == 1  # run d holds it
    town_data.unlock(store, "daily", "d")
    assert town_data.main() == 0
    held = town_data.held_by(store, "daily")
    assert datetime.fromisoformat(held["until"]) - datetime.fromisoformat(held["taken_at"]) == timedelta(hours=5.5)


def test_the_command_line_pushes_files_alone(monkeypatch, tmp_path, s3, capsys):
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    monkeypatch.setattr(town_data, "load_config", lambda town: CONFIG)
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    store = town_data.Store(CONFIG, client=s3, bucket="town-data")
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    folder(data, {"run.json": '{"run": 2}'})
    s3.puts.clear()
    monkeypatch.setattr("sys.argv", ["town_data", "push", "--data", str(data), "--run", "d", "--only", "run.json"])
    assert town_data.main() == 0
    assert s3.puts == ["nashua-nh/data/run.json", "nashua-nh/manifests/daily.json"]
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["town_data", "push", "--data", str(data), "--run", "d", "--only", "nope.json"])
    assert town_data.main() == 1
    assert "::error::town data: data/nope.json isn't in" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["town_data", "pull", "--data", str(data), "--only", "run.json"])
    with pytest.raises(SystemExit):
        town_data.main()


def test_the_command_line_pushes_without_the_snapshot(monkeypatch, tmp_path, s3):
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    monkeypatch.setattr(town_data, "load_config", lambda town: CONFIG)
    monkeypatch.setattr(town_data, "make_client", lambda: s3)
    store = town_data.Store(CONFIG, client=s3, bucket="town-data")
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    for key in [k for k in s3.objects if "/snapshots/" in k]:
        s3.objects.pop(key)
    monkeypatch.setattr("sys.argv", ["town_data", "push", "--data", str(data), "--run", "d", town_data.NO_SNAPSHOT])
    assert town_data.main() == 0
    assert not [k for k in s3.objects if "/snapshots/" in k]
    monkeypatch.setattr("sys.argv", ["town_data", "push", "--data", str(data), "--run", "d"])
    assert town_data.main() == 0
    assert [k for k in s3.objects if "/snapshots/" in k]
    monkeypatch.setattr("sys.argv", ["town_data", "pull", "--data", str(data), town_data.NO_SNAPSHOT])
    with pytest.raises(SystemExit):
        town_data.main()


# ---- A run whose lock ran out, and a versioned bucket -------------------------------------------------------

def test_a_run_saves_nothing_on_a_lock_about_to_run_out(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    town_data.lock(store, "daily", "d", hours=1, at=AT)
    town_data.pull(store, data, "daily", store_only=False)
    with pytest.raises(town_data.TownDataError, match="runs out at"):
        town_data.push(store, data, "daily", "d", at=AT + timedelta(minutes=50))
    town_data.lock(store, "daily", "d", hours=1, at=AT + timedelta(minutes=50))  # renewed
    town_data.push(store, data, "daily", "d", at=AT + timedelta(minutes=50))


def test_a_run_whose_lock_was_taken_over_never_writes_over_the_next_run_s_manifest(store, s3, tmp_path):
    s3.versioned = True
    saved(store, s3, folder(tmp_path / "a", DAILY))
    town_data.unlock(store, "daily", "d")
    slow = folder(tmp_path / "slow", DAILY)
    town_data.lock(store, "daily", "A", hours=1, at=AT)
    town_data.pull(store, slow, "daily", store_only=True)
    folder(slow, {"summaries/en/a.json": '{"from": "A"}'})
    # A's lock runs out while it uploads; B takes over, pulls and saves before A writes its manifest.
    later = AT + timedelta(hours=2)

    def b_runs():
        b = tmp_path / "b"
        town_data.lock(store, "daily", "B", at=later)
        town_data.pull(store, b, "daily", store_only=True)
        folder(b, {"summaries/en/b.json": '{"from": "B"}'})
        town_data.push(store, b, "daily", "B", at=later)
    s3.before[("put", "nashua-nh/data/summaries/en/a.json")] = b_runs
    real_holds = town_data.holds
    town_data.holds = lambda *args, **kwargs: None  # A doesn't look again before its manifest
    try:
        with pytest.raises(town_data.TownDataError, match="saved by another run"):
            town_data.push(store, slow, "daily", "A", at=AT)
    finally:
        town_data.holds = real_holds
    manifest = json.loads(s3.objects["nashua-nh/manifests/daily.json"])
    assert manifest["run"] == "B" and "summaries/en/b.json" in manifest["files"]
    # A's late upload is the bucket's newest copy, but a pull gets the version B's manifest names.
    assert s3.objects["nashua-nh/data/summaries/en/a.json"] == b'{"from": "A"}'
    fresh = tmp_path / "fresh"
    town_data.pull(store, fresh, "daily", store_only=True)
    assert (fresh / "summaries/en/a.json").read_text() == DAILY["summaries/en/a.json"]
    assert (fresh / "summaries/en/b.json").read_text() == '{"from": "B"}'
    # The next run saves the manifest's file again, so the current object is it and no pull needs the old version.
    town_data.unlock(store, "daily", "B")
    saved(store, s3, fresh, run="C", store_only=True)
    assert s3.objects["nashua-nh/data/summaries/en/a.json"].decode() == DAILY["summaries/en/a.json"]


def test_a_download_that_isn_t_its_manifest_s_file_is_refused_or_warned_of(store, s3, tmp_path, capsys):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    s3.objects["nashua-nh/data/run.json"] = b'{"from": "a run stopped before its manifest"}'
    # Without versions, the store's newest copy, with a warning.
    town_data.pull(store, tmp_path / "b", "daily", store_only=True)
    assert "differs from its manifest" in capsys.readouterr().out
    # With them, the manifest's version must be its file.
    manifest = json.loads(s3.objects["nashua-nh/manifests/daily.json"])
    manifest["files"]["run.json"]["version"] = "v-bad"
    s3.objects["nashua-nh/manifests/daily.json"] = json.dumps(manifest).encode()
    s3.versions["nashua-nh/data/run.json"] = {"v-bad": b"other"}
    with pytest.raises(town_data.TownDataError, match="isn't the file its manifest lists"):
        town_data.pull(store, tmp_path / "c", "daily", store_only=True)


def test_a_file_a_run_deleted_isn_t_saved_back_from_an_old_copy_of_the_folder(store, s3, tmp_path):
    data = folder(tmp_path / "a", {**DAILY, **RECORDINGS})
    saved(store, s3, data)
    (data / "summaries/es/a.json").unlink()
    town_data.push(store, data, "daily", "d", at=AT)
    # git's old copy of the folder still has it: a pull from the store alone takes it away.
    old = folder(tmp_path / "old", {**DAILY, **RECORDINGS})
    result = town_data.pull(store, old, "daily", store_only=True)
    assert not (old / "summaries/es/a.json").exists() and result["removed"] == 1
    # The recordings writer has no manifest yet: its files in the folder are kept, for its first run.
    assert (old / "meetings/recordings.json").exists()
    town_data.push(store, old, "daily", "d", at=AT)
    assert "nashua-nh/data/summaries/es/a.json" not in s3.objects


def test_the_store_s_keys_are_given_together_or_not_at_all(monkeypatch):
    monkeypatch.setenv("TOWN_DATA_ACCESS_KEY_ID", "id")
    monkeypatch.delenv("TOWN_DATA_SECRET_ACCESS_KEY", raising=False)
    with pytest.raises(town_data.TownDataError, match="set together, or neither"):
        town_data.make_client()


@pytest.mark.parametrize("hours", ["0", "0.2", "1e9", "inf", "nan"])
def test_a_lock_lasts_longer_than_the_margin_a_push_needs(monkeypatch, hours):
    monkeypatch.setattr(town_data, "load_config", lambda town: CONFIG)
    monkeypatch.setattr("sys.argv", ["town_data", "lock", "--run", "r", "--hours", hours])
    with pytest.raises(SystemExit):
        town_data.main()


def test_a_version_that_expired_is_pulled_from_the_current_object_only_if_it_s_the_same_file(store, s3, tmp_path):
    s3.versioned = True
    saved(store, s3, folder(tmp_path / "a", DAILY))
    s3.versions["nashua-nh/data/summaries/en/a.json"].clear()  # Old versions expire.
    town_data.pull(store, tmp_path / "b", "daily", store_only=True)
    assert (tmp_path / "b/summaries/en/a.json").read_text() == DAILY["summaries/en/a.json"]
    s3.objects["nashua-nh/data/summaries/en/a.json"] = b"another file"
    with pytest.raises(town_data.TownDataError, match="the version its manifest names is gone"):
        town_data.pull(store, tmp_path / "c", "daily", store_only=True)


def test_a_file_whose_current_object_was_deleted_is_pulled_by_its_version(store, s3, tmp_path, capsys):
    s3.versioned = True
    saved(store, s3, folder(tmp_path / "a", DAILY))
    del s3.objects["nashua-nh/data/summaries/en/a.json"]  # A delete marker: the versions stay.
    result = town_data.pull(store, tmp_path / "b", "daily", store_only=True)
    assert (tmp_path / "b/summaries/en/a.json").read_text() == DAILY["summaries/en/a.json"]
    assert result["pulled"] == len(DAILY) and "doesn't have" in capsys.readouterr().out
    # Without a version to get, it's warned of and left out.
    s3.versions["nashua-nh/data/summaries/en/a.json"].clear()
    result = town_data.pull(store, tmp_path / "c", "daily", store_only=True)
    assert result["pulled"] == len(DAILY) - 1 and not (tmp_path / "c/summaries/en/a.json").exists()


def test_a_manifest_saved_though_its_answer_was_lost_is_the_run_s(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    folder(data, {"summaries/en/a.json": '{"a": 2}'})
    real_put, key = s3.put_object, "nashua-nh/manifests/daily.json"

    def put_then_lose_the_answer(**kwargs):
        real_put(**kwargs)
        if kwargs["Key"] == key:
            s3.put_object = real_put
            raise error("PreconditionFailed")  # The SDK's retry of a write whose answer was lost.
        return {"ETag": s3.etag(kwargs["Key"])}
    s3.put_object = put_then_lose_the_answer
    town_data.push(store, data, "daily", "d", at=AT)
    assert town_data.read_mark(data)["manifests"]["daily"] == s3.etag(key)
    town_data.push(store, data, "daily", "d", at=AT)  # The mark is the manifest's: the next push saves.


def test_a_file_whose_object_isn_t_known_to_be_the_manifest_s_is_saved_once_more(store, s3, tmp_path):
    data = folder(tmp_path / "a", DAILY)
    saved(store, s3, data)
    key = "nashua-nh/manifests/daily.json"
    manifest = json.loads(s3.objects[key])
    del manifest["files"]["summaries/en/a.json"]["etag"]  # Saved before entries had one.
    s3.objects[key] = json.dumps(manifest).encode()
    town_data.pull(store, data, "daily", store_only=False)
    assert town_data.push(store, data, "daily", "d", at=AT)["uploaded"] == 1
    # A store whose listing has no ETags, or quotes them otherwise, isn't saved to again.
    town_data.pull(store, data, "daily", store_only=False)
    real = s3.list_objects_v2
    s3.list_objects_v2 = lambda **kw: {**real(**kw), "Contents": [
        {"Key": o["Key"], **({"ETag": o["ETag"].strip('"')} if i % 2 else {})}
        for i, o in enumerate(real(**kw)["Contents"])]}
    assert town_data.push(store, data, "daily", "d", at=AT)["uploaded"] == 0


def test_a_push_checks_its_lock_again_by_the_clock(store, s3, tmp_path, monkeypatch):
    data = folder(tmp_path / "a", DAILY)
    town_data.lock(store, "daily", "d", hours=1)
    town_data.pull(store, data, "daily", store_only=False)
    real_put = s3.put_object

    def slow(**kwargs):
        monkeypatch.setattr(town_data, "now", lambda: AT + timedelta(minutes=50))
        return real_put(**kwargs)
    s3.put_object = slow  # The uploads take 50 minutes.
    with pytest.raises(town_data.TownDataError, match="runs out at"):
        town_data.push(store, data, "daily", "d")
    # Only the empty manifest a first push saves before its files.
    assert json.loads(s3.objects["nashua-nh/manifests/daily.json"])["files"] == {}


def test_a_link_in_the_folder_is_replaced_by_the_store_s_file(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    b = tmp_path / "b"
    (b / "summaries/en").mkdir(parents=True)
    (tmp_path / "elsewhere").write_text("kept")
    (b / "summaries/en/a.json").symlink_to(tmp_path / "elsewhere")
    town_data.pull(store, b, "daily", store_only=True)
    assert not (b / "summaries/en/a.json").is_symlink() and (tmp_path / "elsewhere").read_text() == "kept"


def test_a_download_is_never_written_through_a_link(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    b = tmp_path / "b"
    (b / "summaries/en").mkdir(parents=True)
    (b / "summaries/en/a.json.partial").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(town_data.TownDataError, match="through a link"):
        town_data.pull(store, b, "daily", store_only=True)
    assert not (tmp_path / "elsewhere").exists()


def test_a_snapshot_that_fails_is_warned_of_and_the_data_kept(store, s3, tmp_path, monkeypatch, capsys):
    def broken(*args):
        raise OSError("disk")
    monkeypatch.setattr(town_data, "snapshot", broken)
    assert saved(store, s3, folder(tmp_path / "a", DAILY))["snapshot"] is None
    assert "no snapshot" in capsys.readouterr().out and "nashua-nh/manifests/daily.json" in s3.objects


# ---- Get ----------------------------------------------------------------------------------------------

def test_get_downloads_only_the_files_named_as_their_manifests_list_them(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", {**DAILY, "words.txt": "meeting\n"}))
    saved(store, s3, folder(tmp_path / "a", RECORDINGS), "recordings", "r")
    reader = folder(tmp_path / "b", {"run.json": "an old copy"})
    out = town_data.get(store, reader, ["words.txt", "meetings/recordings_status.json", "digest/none.json"])
    assert out == {"got": ["words.txt", "meetings/recordings_status.json"], "unlisted": ["digest/none.json"],
                   "missing": []}
    assert (reader / "words.txt").read_text() == "meeting\n"
    assert (reader / "meetings/recordings_status.json").read_text() == '{"ok": true}'
    # Nothing else: no mark, no other file, and the folder's own files left as they were.
    assert sorted(p.relative_to(reader).as_posix() for p in reader.rglob("*") if p.is_file()) == [
        "meetings/recordings_status.json", "run.json", "words.txt"]
    assert (reader / "run.json").read_text() == "an old copy"
    # Never a file the store doesn't keep.
    with pytest.raises(town_data.TownDataError, match="isn't a file the store keeps"):
        town_data.get(store, reader, ["costs/runs/r.json"])
    with pytest.raises(town_data.TownDataError, match="isn't a file the store keeps"):
        town_data.get(store, reader, ["../other-town/data/run.json"])


def test_get_finds_a_file_on_another_writer_s_manifest_and_warns_of_one_the_store_lost(store, s3, tmp_path, capsys):
    # An older engine's daily run saved the recordings statuses: until the recordings writer lists them, they're on
    # the daily manifest, as pull finds them.
    data = folder(tmp_path / "a", {**DAILY, "meetings/recordings_status.json": '{"old": true}'})
    real = town_data.owner
    town_data.owner = lambda n: "daily" if n == "meetings/recordings_status.json" else real(n)
    try:
        saved(store, s3, data)
    finally:
        town_data.owner = real
    reader = tmp_path / "b"
    assert town_data.get(store, reader, ["meetings/recordings_status.json"])["got"] == [
        "meetings/recordings_status.json"]
    assert (reader / "meetings/recordings_status.json").read_text() == '{"old": true}'
    # Listed, but gone from the store: reported and warned of, never taken for a file no manifest lists.
    del s3.objects["nashua-nh/data/meetings/meetings.json"]
    out = town_data.get(store, reader, ["meetings/meetings.json"])
    assert out == {"got": [], "unlisted": [], "missing": ["meetings/meetings.json"]}
    assert "lists data/meetings/meetings.json, which the store doesn't have" in capsys.readouterr().out


def test_the_pull_s_mark_says_whether_the_daily_manifest_lists_the_run_record(store, s3, tmp_path):
    # None yet: no daily manifest.
    data = tmp_path / "a"
    town_data.pull(store, data, "daily", store_only=True, first=True)
    assert town_data.read_mark(data)["recorded"] is False and not town_data.record_listed(data)
    # A daily push with run.json: the next pull's mark says so.
    saved(store, s3, folder(tmp_path / "b", DAILY))
    town_data.pull(store, tmp_path / "c", "daily", store_only=True)
    assert town_data.record_listed(tmp_path / "c")
    # A recordings push keeps it, from the mark it pulled.
    town_data.lock(store, "recordings", "r", at=AT)
    town_data.pull(store, tmp_path / "c", "recordings", store_only=True)
    folder(tmp_path / "c", RECORDINGS)
    town_data.push(store, tmp_path / "c", "recordings", "r", at=AT)
    assert town_data.record_listed(tmp_path / "c")
    # A mark without the key (written before it was kept) says no.
    mark = town_data.read_mark(tmp_path / "c")
    town_data.write_mark(tmp_path / "c", mark["manifests"], mark["unfinished"])
    assert "recorded" not in town_data.read_mark(tmp_path / "c") and not town_data.record_listed(tmp_path / "c")


# ---- File formats (pipeline/data_format.py) ------------------------------------------------------------

def test_each_writer_s_manifest_keeps_the_formats_its_engine_saves(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    saved(store, s3, folder(tmp_path / "a", RECORDINGS), "recordings", "r")
    daily, _ = store.manifest("daily")
    recordings, _ = store.manifest("recordings")
    assert daily["formats"] == {k: data_format.CURRENT[k] for k in ("identities", "meetings", "run", "summary")}
    assert recordings["formats"] == {"recordings": data_format.CURRENT["recordings"]}


def test_an_engine_rolled_back_onto_data_a_newer_one_saved_is_refused_at_its_pull(store, s3, tmp_path, monkeypatch):
    """A newer engine saves the town's meetings one format up; the engine before it, rolled back, is refused at the
    pull, before it downloads anything, with the town, the file and both formats, and leaves no mark to push from."""
    known = data_format.CURRENT["meetings"]
    with monkeypatch.context() as newer:
        newer.setitem(data_format.CURRENT, "meetings", known + 1)
        saved(store, s3, folder(tmp_path / "a", DAILY))
    fresh = tmp_path / "fresh"
    with pytest.raises(town_data.TownDataError) as refused:
        town_data.pull(store, fresh, "daily", store_only=True)
    assert str(refused.value) == (
        f"town data: nashua-nh's data was saved by a newer engine than this one, which isn't run on it (daily "
        f"manifest: meetings/meetings.json is in format {known + 1}, newer than this engine's {known})")
    assert not fresh.exists() or not any(fresh.rglob("*"))
    assert town_data.read_mark(fresh) is None
    # Why, kept in the store for the daily alert, which reads every town's run record and this beside it.
    assert json.loads(s3.objects["nashua-nh/refused.json"]) == {
        "at": AT.isoformat(timespec="seconds"), "writer": "daily",
        "newer": [f"daily manifest: meetings/meetings.json is in format {known + 1}, newer than this engine's {known}"]}
    # A refusal that can't be kept is a warning: the town is refused all the same.
    s3.broken.add(("put", "nashua-nh/refused.json"))
    with pytest.raises(town_data.TownDataError, match="saved by a newer engine"):
        town_data.pull(store, fresh, "daily", store_only=True)
    # Every writer of the town is refused: the recordings run too, which may write only its own files, so it neither
    # keeps a refusal nor reads one.
    s3.broken.clear()
    s3.objects.pop("nashua-nh/refused.json", None)
    puts, gets = len(s3.puts), len(s3.gets)
    with pytest.raises(town_data.TownDataError):
        town_data.pull(store, fresh, "recordings", store_only=True)
    assert "nashua-nh/refused.json" not in s3.gets[gets:] and len(s3.puts) == puts
    assert "nashua-nh/refused.json" not in s3.objects


def test_a_newer_recordings_file_is_kept_as_refused_by_the_daily_pull(store, s3, tmp_path, monkeypatch):
    """The recordings run keeps no refusal, but the daily pull reads its manifest too: the same file refuses it, and
    it keeps the refusal for the daily alert."""
    known = data_format.CURRENT["recordings"]
    saved(store, s3, folder(tmp_path / "a", DAILY))
    with monkeypatch.context() as newer:
        newer.setitem(data_format.CURRENT, "recordings", known + 1)
        saved(store, s3, folder(tmp_path / "a", RECORDINGS), "recordings", "r")
    with pytest.raises(town_data.TownDataError):
        town_data.pull(store, tmp_path / "b", "recordings", store_only=True)
    assert "nashua-nh/refused.json" not in s3.objects
    with pytest.raises(town_data.TownDataError):
        town_data.pull(store, tmp_path / "b", "daily", store_only=True)
    assert json.loads(s3.objects["nashua-nh/refused.json"])["newer"] == [
        f"recordings manifest: meetings/recordings.json is in format {known + 1}, newer than this engine's {known}"]


def test_the_command_fails_a_refused_town_with_its_reason(store, s3, tmp_path, monkeypatch, capsys):
    with monkeypatch.context() as newer:
        newer.setitem(data_format.CURRENT, "summary", data_format.CURRENT["summary"] + 1)
        saved(store, s3, folder(tmp_path / "a", DAILY))
    monkeypatch.setattr(town_data, "Store", lambda config: store)
    monkeypatch.setattr(town_data, "load_config", lambda town: {**CONFIG, "town_data": {"mode": "store"}})
    monkeypatch.setenv("TOWN_DATA_BUCKET", "town-data")
    monkeypatch.setattr("sys.argv", ["town_data", "pull", "--writer", "daily", "--data", str(tmp_path / "b")])
    assert town_data.main() == 1
    assert "::error::town data: nashua-nh's data was saved by a newer engine" in capsys.readouterr().out


def test_a_manifest_from_before_formats_were_kept_is_pulled(store, s3, tmp_path):
    saved(store, s3, folder(tmp_path / "a", DAILY))
    manifest, _ = store.manifest("daily")
    manifest.pop("formats")
    s3.objects["nashua-nh/manifests/daily.json"] = json.dumps(manifest).encode()
    assert town_data.pull(store, tmp_path / "fresh", "daily", store_only=True)["pulled"] == len(DAILY)


def test_a_refusal_ends_at_its_writer_s_next_pull_that_isn_t_refused(store, s3, tmp_path, monkeypatch):
    newer = data_format.CURRENT["meetings"] + 1
    with monkeypatch.context() as on_newer:
        on_newer.setitem(data_format.CURRENT, "meetings", newer)
        saved(store, s3, folder(tmp_path / "a", DAILY))
    with pytest.raises(town_data.TownDataError):
        town_data.pull(store, tmp_path / "b", "daily", store_only=True)
    assert json.loads(s3.objects["nashua-nh/refused.json"])["writer"] == "daily"
    # Rolled forward: the recordings writer's pull isn't refused, and leaves the daily writer's refusal; the daily
    # writer's ends it.
    monkeypatch.setitem(data_format.CURRENT, "meetings", newer)
    town_data.pull(store, tmp_path / "c", "recordings", store_only=True, first=True)
    assert "nashua-nh/refused.json" in s3.objects
    town_data.pull(store, tmp_path / "d", "daily", store_only=True)
    assert "nashua-nh/refused.json" not in s3.objects
