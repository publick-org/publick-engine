"""A state's index of its towns' change files (pipeline/changes_index.py), and the coverage job that writes it."""

import json
from datetime import datetime, timezone

from pipeline import changes_index
from pipeline import coverage_job as job

NOW = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)


def site_feed(*times):
    return {"format": "publick-changes", "version": 1, "updated": "2026-12-19T22:00:00-05:00",
            "complete_after": "2026-11-19T22:00:00-05:00", "changes": [{"at": t, "kind": "listed"} for t in times]}


def archive_feed(*times):
    return {"format": "publick-archive-changes", "version": 1, "town": "x", "updated": "2026-12-19T23:00:00-05:00",
            "complete_after": "2026-11-19T23:00:00-05:00", "changes": [{"at": t, "kind": "minutes"} for t in times]}


def reader(files):
    asked = []

    def get(url):
        asked.append(url)
        return files.get(url, (None, "HTTP 404"))
    return get, asked


def test_each_town_has_its_feeds_and_its_newest_change():
    get, asked = reader({
        "https://g.org/data/changes.json": (site_feed("2026-12-19T20:00:00-05:00", "2026-12-18T09:00:00-05:00"),
                                            None),
        "https://files.example/g/archive/changes.json": (archive_feed("2026-12-19T23:30:00-05:00"), None),
        "https://files.example/ao/b/archive/changes.json": (archive_feed(), None)})
    problems = []
    index = changes_index.build("MA", {"gloucester-ma": "https://g.org/"},
                                {"gloucester-ma": "https://files.example/g/archive/",
                                 "becket-ma": "https://files.example/ao/b/archive/"}, get, NOW, problems)
    assert problems == [] and len(asked) == 3
    assert index["format"] == "publick-changes-index" and index["state"] == "ma"
    assert index["built_at"] == "2026-12-20T06:00:00+00:00"
    becket, gloucester = index["towns"]
    assert becket == {"town": "becket-ma", "latest": None, "feeds": [
        {"kind": "archive", "url": "https://files.example/ao/b/archive/changes.json",
         "updated": "2026-12-19T23:00:00-05:00", "complete_after": "2026-11-19T23:00:00-05:00", "latest": None,
         "changes": 0}]}
    # The town's newest is the newest of its feeds', whichever was written last.
    assert gloucester["latest"] == "2026-12-19T23:30:00-05:00"
    assert [(f["kind"], f["latest"], f["changes"]) for f in gloucester["feeds"]] == [
        ("archive", "2026-12-19T23:30:00-05:00", 1), ("site", "2026-12-19T20:00:00-05:00", 2)]


def test_the_newest_is_compared_as_a_time_not_as_text():
    # 23:00 in New York is 04:00 the next day in UTC, after 02:00, though it sorts first as text.
    get, _ = reader({"https://g.org/data/changes.json": (site_feed("2026-12-20T02:00:00+00:00",
                                                                  "2026-12-19T23:00:00-05:00"), None)})
    index = changes_index.build("ma", {"g": "https://g.org"}, {}, get, NOW, [])
    assert index["towns"][0]["latest"] == "2026-12-19T23:00:00-05:00"


def test_a_feed_not_there_is_listed_quietly_and_a_bad_one_is_named():
    get, _ = reader({
        "https://files.example/g/archive/changes.json": ({"format": "publick-changes", "changes": []}, None),
        "https://r.org/data/changes.json": (None, "ReadTimeout"),
        "https://r.org/archive/changes.json": (archive_feed("2026-12-19T10:00:00-05:00", "not a time",
                                                            "2026-12-19T11:00:00"), None)})
    problems = []
    index = changes_index.build("ma", {"g": "https://g.org", "r": "https://r.org"},
                                {"g": "https://files.example/g/archive/", "r": "https://r.org/archive/"},
                                get, NOW, problems)
    g, r = index["towns"]
    assert g["latest"] is None
    assert [f.get("unread") for f in g["feeds"]] == ["not a publick-archive-changes file", "HTTP 404"]
    # A time without an offset is passed over, not guessed at.
    assert r["latest"] == "2026-12-19T10:00:00-05:00"
    assert [f.get("unread") for f in r["feeds"]] == [None, "ReadTimeout"]
    assert problems == [
        "g: its archive changes (https://files.example/g/archive/changes.json) left out of the index: "
        "not a publick-archive-changes file",
        "r: its site changes (https://r.org/data/changes.json) left out of the index: ReadTimeout"]


def test_a_feed_with_changes_but_no_time_it_can_read_is_named():
    get, _ = reader({"https://g.org/data/changes.json": (site_feed("2026-12-19T20:00:00", "soon"), None)})
    problems = []
    index = changes_index.build("ma", {"g": "https://g.org"}, {}, get, NOW, problems)
    assert index["towns"][0]["latest"] is None
    assert index["towns"][0]["feeds"][0]["unread"] == "no change has a time with an offset"
    assert problems == ["g: its site changes (https://g.org/data/changes.json) left out of the index: "
                        "no change has a time with an offset"]


def test_a_feed_that_fails_keeps_what_the_night_before_read_of_it():
    before = {"format": "publick-changes-index", "version": 1, "state": "ma", "built_at": "2026-12-19T06:00:00+00:00",
              "towns": [{"town": "g", "latest": "2026-12-18T20:00:00-05:00", "feeds": [
                  {"kind": "site", "url": "https://g.org/data/changes.json", "updated": "2026-12-18T22:00:00-05:00",
                   "complete_after": "2026-11-18T22:00:00-05:00", "latest": "2026-12-18T20:00:00-05:00",
                   "changes": 4},
                  {"kind": "archive", "url": "https://files.example/g/archive/changes.json",
                   "updated": "2026-12-18T23:00:00-05:00", "complete_after": "2026-11-18T23:00:00-05:00",
                   "latest": None, "changes": 0}]}]}
    get, _ = reader({"https://g.org/data/changes.json": (None, "ReadTimeout")})
    problems = []
    index = changes_index.build("ma", {"g": "https://g.org"}, {"g": "https://files.example/g/archive/"}, get, NOW,
                                problems, before)
    g = index["towns"][0]
    assert g["latest"] == "2026-12-18T20:00:00-05:00"
    site = next(f for f in g["feeds"] if f["kind"] == "site")
    assert site["unread"] == "ReadTimeout" and site["latest"] == "2026-12-18T20:00:00-05:00" and site["changes"] == 4
    # A feed that's gone (404) isn't carried forward: the town no longer writes it.
    archive = next(f for f in g["feeds"] if f["kind"] == "archive")
    assert archive["unread"] == "HTTP 404" and "latest" not in archive
    assert len(problems) == 1 and problems[0].endswith("ReadTimeout")


def test_the_coverage_job_reads_the_night_befores_index_from_the_files_host(tmp_path):
    from tests.test_coverage_job import FakeS3
    previous = {"format": "publick-changes-index", "version": 1, "state": "ma", "towns": [
        {"town": "g", "latest": "2026-12-18T20:00:00-05:00", "feeds": [
            {"kind": "site", "url": "https://g.org/data/changes.json", "updated": "2026-12-18T22:00:00-05:00",
             "complete_after": None, "latest": "2026-12-18T20:00:00-05:00", "changes": 1}]}]}
    get, asked = reader({"https://files.example/coverage/changes/ma.json": (previous, None),
                         "https://g.org/data/changes.json": (None, "HTTP 502")})
    problems = []
    summary = job.write_changes_index("MA", {"g": "https://g.org"}, {}, get, job.Store(FakeS3(), "documents"),
                                      tmp_path, NOW, problems, "https://files.example/")
    assert asked[0] == "https://files.example/coverage/changes/ma.json"
    assert summary == {"towns": 1, "feeds": 0, "feeds_missing": 0, "feeds_failed": 1}
    assert len(problems) == 1 and "HTTP 502" in problems[0]
    # Not written yet is quiet; any other failure to read it is named.
    for answer, named in (((None, "HTTP 404"), 0), ((None, "ReadTimeout"), 1)):
        get, _ = reader({"https://files.example/coverage/changes/ma.json": answer})
        problems = []
        job.write_changes_index("MA", {}, {}, get, None, tmp_path, NOW, problems, "https://files.example")
        assert len(problems) == named


def test_the_coverage_job_saves_the_index_after_the_night(tmp_path):
    from tests.test_coverage_job import FakeS3
    client = FakeS3()
    get, _ = reader({"https://g.org/data/changes.json": (site_feed("2026-12-19T20:00:00-05:00"), None)})
    problems = []
    summary = job.write_changes_index("MA", {"g": "https://g.org"}, {"g": "https://files.example/g/archive/"}, get,
                                      job.Store(client, "documents"), tmp_path, NOW, problems)
    assert summary == {"towns": 1, "feeds": 1, "feeds_missing": 1, "feeds_failed": 0} and problems == []
    assert client.put == [("documents", "coverage/changes/ma.json", "application/json", job.PUBLIC_CACHE)]
    saved = json.loads(client.objects[("documents", "coverage/changes/ma.json")])
    assert saved["towns"][0]["latest"] == "2026-12-19T20:00:00-05:00"
    # A dry run writes it under its folder instead.
    job.write_changes_index("MA", {"g": "https://g.org"}, {}, get, None, tmp_path, NOW, [])
    assert json.loads((tmp_path / "coverage" / "changes" / "ma.json").read_text())["state"] == "ma"


def test_an_index_that_cant_be_saved_is_a_warning(tmp_path):
    from tests.test_coverage_job import FakeS3
    client = FakeS3()

    def failing(**kw):
        raise OSError("503")
    client.put_object = failing
    problems = []
    get, _ = reader({})
    summary = job.write_changes_index("MA", {"g": "https://g.org"}, {}, get, job.Store(client, "documents"),
                                      tmp_path, NOW, problems)
    assert summary == {"error": "OSError"} and problems == ["changes index: OSError: 503"]
