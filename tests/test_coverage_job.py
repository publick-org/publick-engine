"""A state's nightly coverage job (pipeline/coverage_job.py): its inputs gathered from the network's configs, the
towns' archives and the coverage bucket; its outputs saved."""

import gzip
import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from pipeline import coverage_job as job
from pipeline import coverage_state

TODAY = date(2026, 12, 20)
FIXTURE = Path(__file__).parent / "fixtures" / "town" / "config" / "gloucester.toml"
ROWS = [{"state": "MA", "name": "Gloucester", "kind": "city", "geoid": "2526150", "geo_type": "cousub",
         "population": "30000"},
        {"state": "MA", "name": "Rockport", "kind": "town", "geoid": "2557880", "geo_type": "cousub",
         "population": "7000"}]
SID = "town/minutes/civicclerk"


class FakeS3:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.put = []

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise self.exceptions.NoSuchKey(Key)

        class Body:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body
        return {"Body": Body(self.objects[(Bucket, Key)])}

    def put_object(self, Bucket, Key, Body, ContentType, **extra):
        self.objects[(Bucket, Key)] = Body
        self.put.append((Bucket, Key, ContentType, extra.get("CacheControl")))

    def list_objects_v2(self, Bucket, Prefix, StartAfter=None, ContinuationToken=None):
        keys = sorted(k for b, k in self.objects if b == Bucket and k.startswith(Prefix)
                      and (StartAfter is None or k > StartAfter))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}


@pytest.fixture
def network(tmp_path):
    town = tmp_path / "towns" / "gloucester-ma" / "config"
    town.mkdir(parents=True)
    shutil.copy(FIXTURE, town / "gloucester.toml")
    return tmp_path


def holdings(total=10):
    return {"format": "publick-archive-holdings", "version": 1, "sources": {SID: {
        "first_document": "2025-01-07", "last_document": "2026-12-01", "by_kind": {"agenda": 4, "minutes": 6},
        "scanned": 1, "total": total}},
        "boards": [{"name": "City Council", "scope": "town", "agendas": 4, "minutes": 6, "first": "2025-01-07",
                    "last": "2026-12-01"}]}


def test_geoid_by_census_code_else_by_a_unique_name():
    def config(geo=None, name="Gloucester"):
        return {"town": {"name": name, "state_abbr": "MA"}, "housing": {"census_geo": geo} if geo else {}}
    assert job.geoid_of(config("06000US2500926150"), ROWS) == "2526150"     # a county subdivision's code
    assert job.geoid_of(config("16000US2526150"), ROWS) == "2526150"        # a place's, the same code
    assert job.geoid_of(config("16000US2599999"), ROWS) == "2526150"        # another code: by its name
    assert job.geoid_of(config(name="Salem"), ROWS) is None
    two = ROWS + [{"state": "MA", "name": "Gloucester", "kind": "town", "geoid": "2526151"}]
    assert job.geoid_of(config("16000US2599999"), two) is None              # two of the name: not placed
    assert job.geoid_of(config(name="Barnstable"), [{"state": "MA", "name": "Barnstable Town", "geoid": "2503690"}]) \
        == "2503690"


def test_sites_from_the_configs(network):
    problems = []
    found = job.sites(network, "MA", ROWS, problems)
    assert found == {"2526150": {"site_town": "gloucester-ma", "site": "https://gloucester-ma.publick.org",
                                 "archive": "https://files.publick.org/gloucester-ma/archive/"}}
    assert problems == []
    assert job.sites(network, "NH", ROWS, problems) == {}


def test_a_town_that_cant_be_placed_is_named(network):
    problems = []
    assert job.sites(network, "MA", ROWS[1:], problems) == {}
    assert problems == ["gloucester-ma: no municipality of MA matches its census_geo or name"]


def test_holdings_read_from_each_archive():
    places = {"2526150": {"archive": "https://files.example/g/archive/"},
              "2557880": {"archive": "https://files.example/r/archive/"}, "2599999": {"archive": None}}
    asked = []

    def get(url):
        asked.append(url)
        return holdings() if "/g/" in url else None
    assert job.fetch_holdings(places, get) == {"2526150": holdings()}
    assert sorted(asked) == ["https://files.example/g/archive/holdings.json", "https://files.example/r/archive/holdings.json"]


def bucket(**objects):
    return FakeS3({("coverage", k): v for k, v in objects.items()})


def run(client, tmp_path, documents=True, today=TODAY, places=None, held=None):
    problems = []
    places = places if places is not None else {"2526150": {"site_town": "gloucester-ma", "site": "https://g.org",
                                                            "archive": "https://files.example/g/archive/"}}
    summary = job.run("MA", ROWS, places, held if held is not None else {"2526150": holdings()},
                      job.Store(client, "coverage"), job.Store(client, "documents") if documents else None,
                      tmp_path / f"out-{today}", today, "2025-01-01", problems)
    return summary, problems


def test_a_night(tmp_path):
    obs = json.dumps({"geoid": "2557880", "source": "town/agendas/www.rockportma.gov", "at": "2026-12-20T03:00:00Z",
                      "check": "recheck", "result": "refused", "code": "browser_check", "host": "www.rockportma.gov"})
    client = bucket(**{"switches.json": b'{"release": [], "off": {}}',
                       "observations/ma/2026-12-20/recheck-1.jsonl.gz": gzip.compress(obs.encode() + b"\n")})
    summary, problems = run(client, tmp_path)
    assert summary["towns"] == 2 and summary["sources"] == 2 and summary["observations"] == 1
    assert summary["events"]["opened"] == 1 and problems == []
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["observations_through"] == "observations/ma/2026-12-20/recheck-1.jsonl.gz"
    assert state["towns"]["2557880"]["sources"]["town/agendas/www.rockportma.gov"]["status"] == "blocked_unconfirmed"
    assert ("coverage", "events/ma/2026-12-20.jsonl") in client.objects
    public = {k: v for (b, k), v in client.objects.items() if b == "documents"}
    assert set(public) == {"coverage/ma.json", "coverage/ma.csv", "coverage/ma/2526150.json"}
    assert json.loads(public["coverage/ma.json"])["counts"]["held"] == 1
    assert {(k, t, c) for b, k, t, c in client.put if b == "documents"} == {
        ("coverage/ma.json", "application/json", "public, max-age=3600"),
        ("coverage/ma.csv", "text/csv", "public, max-age=3600"),
        ("coverage/ma/2526150.json", "application/json", "public, max-age=3600")}
    # Nothing private reaches the documents bucket.
    assert not any("observations" in v.decode() or "reader" in v.decode() for v in public.values())


def test_the_next_night_reads_only_new_observations(tmp_path):
    client = bucket(**{"switches.json": b"{}", "observations/ma/2026-12-20/a.jsonl": b""})
    run(client, tmp_path)
    client.objects[("coverage", "observations/ma/2026-12-21/b.jsonl")] = json.dumps(
        {"geoid": "2557880", "source": "town/agendas/x", "at": "2026-12-21T03:00:00Z", "check": "recheck",
         "result": "none", "listing_read": True}).encode()
    summary, _ = run(client, tmp_path, today=date(2026, 12, 21))
    assert summary["observations"] == 1
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["observations_through"] == "observations/ma/2026-12-21/b.jsonl"


def test_verifications_are_read(tmp_path):
    obs = json.dumps({"geoid": "2557880", "source": SID, "at": "2026-12-20T03:00:00Z", "check": "archive",
                      "result": "readable", "reader_exists": True, "reader": "civicclerk"})
    client = bucket(**{"switches.json": b"{}", "observations/ma/2026-12-20/a.jsonl": obs.encode(),
                       "verify/ma/2557880.json": json.dumps({SID: {"passed": True, "checked": 5}}).encode()})
    summary, _ = run(client, tmp_path, places={}, held={"2557880": holdings()})
    assert summary["events"]["opened"] == 1


def test_no_switches_no_night(tmp_path):
    client = bucket()
    with pytest.raises(coverage_state.InputError, match="switches"):
        run(client, tmp_path)
    assert not any(b == "documents" for b, *_ in client.put)


def test_a_dry_run_writes_to_neither_bucket(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    run(client, tmp_path, documents=False)
    assert client.put == []
    assert (tmp_path / f"out-{TODAY}" / "coverage" / "ma.json").exists()
