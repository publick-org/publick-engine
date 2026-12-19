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

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(k for b, k in self.objects if b == Bucket and k.startswith(Prefix))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}

    def delete_objects(self, Bucket, Delete, **_):
        for item in Delete["Objects"]:
            self.objects.pop((Bucket, item["Key"]), None)


@pytest.fixture
def network(tmp_path):
    town = tmp_path / "towns" / "gloucester-ma" / "config"
    town.mkdir(parents=True)
    (town / "gloucester.toml").write_text(FIXTURE.read_text() + '\n[document_archive]\nsince = "2025-03-01"\n')
    return tmp_path


def holdings(total=10):
    return {"format": "publick-archive-holdings", "version": 1, "sources": {SID: {
        "first_document": "2025-01-07", "last_document": "2026-12-01", "by_kind": {"agenda": 4, "minutes": 6},
        "scanned": 1, "total": total}},
        "boards": [{"name": "City Council", "scope": "town", "agendas": 4, "minutes": 6, "first": "2025-01-07",
                    "last": "2026-12-01"}]}


PLACES = {"2526150": [{"place": "2526150", "name": "Gloucester city", "geoid": "2526150", "fills": True}]}


def test_geoid_by_census_code_else_by_a_unique_name():
    def config(geo=None, name="Gloucester"):
        return {"town": {"name": name, "state_abbr": "MA"}, "housing": {"census_geo": geo} if geo else {}}
    problems = []
    assert job.geoid_of(config("06000US2500926150"), ROWS, problems) == "2526150"   # a county subdivision's code
    assert job.geoid_of(config("16000US2526150"), ROWS, problems, PLACES) == "2526150"  # a place that fills it
    assert problems == []
    assert job.geoid_of(config(), ROWS, problems) == "2526150"                     # no code: by its name, warned
    assert problems == ["Gloucester: no census_geo; placed by its name at 2526150"]
    assert job.geoid_of(config(name="Salem"), ROWS) is None
    two = ROWS + [{"state": "MA", "name": "Gloucester", "kind": "town", "geoid": "2526151"}]
    assert job.geoid_of(config(), two) is None                                     # two of the name: not placed
    assert job.geoid_of(config(name="Barnstable"), [{"state": "MA", "name": "Barnstable Town", "geoid": "2503690"}]) \
        == "2503690"


@pytest.mark.parametrize("geo, why", [
    ("16000US2599999", "a place not in the place-to-subdivision table"),       # not in the table: never by name
    ("06000US2500999999", "is no municipality of MA's"),
    ("06000US0900108490", "is no municipality of MA's"),                         # another state's
    ("1400000US25009", "neither a county subdivision's code"),
    ("16000US25261", "neither a county subdivision's code"),
])
def test_a_code_that_places_no_municipality_is_refused_not_guessed(geo, why):
    problems = []
    config = {"town": {"name": "Gloucester", "state_abbr": "MA"}, "housing": {"census_geo": geo}}
    assert job.geoid_of(config, ROWS, problems, PLACES) is None
    assert len(problems) == 1 and why in problems[0] and problems[0].startswith(f"Gloucester: its census_geo {geo} ")


CT_ROWS = [{"state": "CT", "name": "Bristol", "kind": "town", "geoid": "0908490"},
           {"state": "CT", "name": "Groton", "kind": "town", "geoid": "0934250"}]


def ct(name, geo):
    return {"town": {"name": name, "state_abbr": "CT"}, "housing": {"census_geo": geo}}


def test_a_ct_city_is_placed_at_the_town_it_fills():
    # The committed table: Bristol city's place code (0908420) isn't its town's (0908490).
    problems = []
    assert job.geoid_of(ct("Bristol", "16000US0908420"), CT_ROWS, problems) == "0908490"
    assert problems == []


def test_a_place_that_is_part_of_a_subdivision_isnt_credited_to_it():
    # Groton city is a place inside Groton town: placing it by name would count the city's documents as the town's.
    problems = []
    assert job.geoid_of(ct("Groton", "16000US0934180"), CT_ROWS, problems) is None
    assert problems == ["Groton: its census_geo 16000US0934180 is Groton city, only part of the county subdivision "
                        "0934250: not placed there, so its documents aren't counted as the subdivision's"]


def test_a_place_in_several_subdivisions_is_named_not_guessed():
    places = {"4200001": [{"place": "4200001", "name": "Twin city", "geoid": g, "fills": False}
                          for g in ("4200300", "4200200")]}
    rows = [{"state": "PA", "name": n, "kind": "township", "geoid": g} for n, g in (("A", "4200200"), ("B", "4200300"))]
    problems = []
    config = {"town": {"name": "Twin", "state_abbr": "PA"}, "housing": {"census_geo": "16000US4200001"}}
    assert job.geoid_of(config, rows, problems, places) is None
    assert problems == ["Twin: its census_geo 16000US4200001 is Twin city, a place in 2 county subdivisions "
                        "(4200200, 4200300): give the 06000US code of its own"]


def test_sites_from_the_configs(network):
    problems = []
    found = job.sites(network, "MA", ROWS, problems)
    assert found == {"2526150": {"site_town": "gloucester-ma", "site": "https://gloucester-ma.publick.org",
                                 "archive": "https://files.publick.org/gloucester-ma/archive/", "since": "2025-03-01"}}
    assert problems == []
    assert job.sites(network, "NH", ROWS, problems) == {}


def test_a_town_that_cant_be_placed_is_named(network):
    problems = []
    assert job.sites(network, "MA", ROWS[1:], problems) == {}
    assert problems == ["Gloucester: its census_geo 16000US2526150 is Gloucester city, whose county subdivision "
                        "2526150 is no municipality of MA's",
                        "gloucester-ma: no municipality of MA matches its census_geo or name"]


def test_holdings_read_from_each_archive():
    places = {"2526150": {"archive": "https://files.example/g/archive/"},
              "2557880": {"archive": "https://files.example/r/archive/"}, "2599999": {"archive": None}}
    asked, problems = [], []

    def get(url):
        asked.append(url)
        return (holdings(), None) if "/g/" in url else (None, "HTTP 404")
    assert job.fetch_holdings(places, get, problems) == ({"2526150": holdings()}, {"2557880"})
    assert sorted(asked) == ["https://files.example/g/archive/holdings.json", "https://files.example/r/archive/holdings.json"]
    assert problems == ["2557880: its holdings (https://files.example/r/archive/holdings.json) left out: HTTP 404"]


@pytest.mark.parametrize("change", [
    lambda h: h.update(format="x"),
    lambda h: h["sources"][SID].update(total="10"),
    lambda h: h["sources"][SID].update(total=True),
    lambda h: h["sources"][SID].update(first_document="2026-02-30"),
    lambda h: h["sources"][SID]["by_kind"].update(agenda=-1),
    lambda h: h.update(sources=[]),
    lambda h: h.update(boards={}),
    lambda h: h["sources"][SID].update(by_kind=[1]),
])
def test_a_holdings_file_of_another_shape_is_left_out(change):
    h = holdings()
    change(h)
    problems = []
    assert job.fetch_holdings({"2526150": {"archive": "https://a/"}}, lambda url: (h, None), problems) == ({}, {"2526150"})
    assert len(problems) == 1


def bucket(**objects):
    return FakeS3({("coverage", k): v for k, v in objects.items()})


def run(client, tmp_path, documents=True, today=TODAY, places=None, held=None, allow_drop=0):
    problems = []
    places = places if places is not None else {"2526150": {"site_town": "gloucester-ma", "site": "https://g.org",
                                                            "archive": "https://files.example/g/archive/"}}
    held = held if held is not None else {"2526150": holdings()}
    by_url = {p["archive"] + "holdings.json": held.get(g) for g, p in places.items() if p.get("archive")}

    def get(url):
        return (by_url[url], None) if by_url.get(url) else (None, "HTTP 404")
    summary = job.run("MA", ROWS, places, get, job.Store(client, "coverage"),
                      job.Store(client, "documents") if documents else None, tmp_path / f"out-{today}", today,
                      "2025-01-01", problems, allow_drop)
    return summary, problems


def test_a_night(tmp_path):
    obs = json.dumps({"geoid": "2557880", "source": "town/agendas/agendas.example.org", "at": "2026-12-20T03:00:00Z",
                      "check": "recheck", "result": "refused", "code": "browser_check", "host": "agendas.example.org"})
    client = bucket(**{"switches.json": b'{"release": [], "off": {}}',
                       "observations/ma/2026-12-20/recheck-1.jsonl.gz": gzip.compress(obs.encode() + b"\n")})
    summary, problems = run(client, tmp_path)
    assert summary["towns"] == 2 and summary["sources"] == 2 and summary["observations"] == 1
    assert summary["events"]["opened"] == 1 and problems == []
    assert summary["holdings_failed"] == 0 and summary["public_left_out"] == 0
    # The state's towns with an archive, for its search files.
    assert summary["search_towns"] == {"gloucester-ma": "https://files.example/g/archive/"}
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["observations_read"] == ["observations/ma/2026-12-20/recheck-1.jsonl.gz"]
    assert state["towns"]["2557880"]["sources"]["town/agendas/agendas.example.org"]["status"] == "blocked_unconfirmed"
    assert ("coverage", "events/ma/2026-12-20.jsonl") in client.objects
    public = {k: v for (b, k), v in client.objects.items() if b == "documents"}
    assert set(public) == {"coverage/ma.json", "coverage/ma.csv", "coverage/ma/2526150.json"}
    assert json.loads(public["coverage/ma.json"])["counts"]["held"] == 1
    # The detail files first, the state's public file last; then the private state, last of all.
    assert [(b, k, t, c) for b, k, t, c in client.put] == [
        ("coverage", "events/ma/2026-12-20.jsonl", "application/x-ndjson", None),
        ("documents", "coverage/ma/2526150.json", "application/json", "public, max-age=3600"),
        ("documents", "coverage/ma.csv", "text/csv; charset=utf-8", "public, max-age=3600"),
        ("documents", "coverage/ma.json", "application/json", "public, max-age=3600"),
        ("coverage", "archive-towns/ma.json", "application/json", None),
        ("coverage", "state/ma.json", "application/json", None)]
    # Nothing private reaches the documents bucket.
    assert not any("observations" in v.decode() or "reader" in v.decode() for v in public.values())


def observation(day, source="town/agendas/x"):
    return json.dumps({"geoid": "2557880", "source": source, "at": f"{day}T03:00:00Z", "check": "recheck",
                       "result": "none", "listing_read": True}).encode()


def test_the_next_night_reads_each_file_once_whatever_its_name(tmp_path):
    client = bucket(**{"switches.json": b"{}", "observations/ma/2026-12-20/recheck-b.jsonl": observation("2026-12-20")})
    assert run(client, tmp_path)[0]["observations"] == 1
    # Written after the night ran: one that sorts before the last read, and a late one for an earlier day.
    client.objects[("coverage", "observations/ma/2026-12-20/archive-a.jsonl")] = observation("2026-12-20", "town/agendas/y")
    client.objects[("coverage", "observations/ma/2026-12-19/late.jsonl")] = observation("2026-12-19", "town/agendas/z")
    summary, _ = run(client, tmp_path, today=date(2026, 12, 21))
    assert summary["observations"] == 2
    del client.objects[("coverage", "observations/ma/2026-12-19/late.jsonl")]
    summary, _ = run(client, tmp_path, today=date(2026, 12, 22))
    assert summary["observations"] == 0
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["observations_read"] == ["observations/ma/2026-12-20/archive-a.jsonl",
                                          "observations/ma/2026-12-20/recheck-b.jsonl"]


def test_a_bad_file_or_line_is_passed_over(tmp_path):
    client = bucket(**{"switches.json": b"{}",
                       "observations/ma/2026-12-20/a.jsonl": b"{trunc\n" + observation("2026-12-20") + b"\n[1]\n",
                       "observations/ma/2026-12-20/b.jsonl.gz": b"not gzip"})
    summary, problems = run(client, tmp_path)
    assert summary["observations"] == 1
    assert [p.split(" ")[0] for p in problems] == ["observations/ma/2026-12-20/a.jsonl:1",
                                                   "observations/ma/2026-12-20/a.jsonl:3",
                                                   "observations/ma/2026-12-20/b.jsonl.gz"]


def test_unreadable_holdings_stop_the_night_past_a_share(tmp_path):
    places = {g: {"site_town": g, "archive": f"https://files.example/{g}/archive/"} for g in ("2526150", "2557880")}
    client = bucket(**{"switches.json": b"{}"})
    with pytest.raises(coverage_state.InputError, match="2 of 2 towns' holdings"):
        run(client, tmp_path, places=places, held={})
    assert ("coverage", "state/ma.json") not in client.objects
    summary, problems = run(client, tmp_path, places=places, held={"2526150": holdings()})
    assert summary["holdings_failed"] == 1 and any("2557880: its holdings" in p for p in problems)


def test_a_night_runs_once(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    first, _ = run(client, tmp_path)
    state = client.objects[("coverage", "state/ma.json")]
    summary, problems = run(client, tmp_path)       # a retry after the state was written: nothing done
    # But the search files: the run before may have stopped while building them, after the state was saved.
    assert summary == {"done_already": True, "search_towns": first["search_towns"],
                       "search_sites": first["search_sites"]} and "today already" in problems[0]
    # The towns with a site, whose decisions the state's files hold.
    assert first["search_sites"] == {"gloucester-ma": "https://g.org"}
    assert first["search_towns"] == {"gloucester-ma": "https://files.example/g/archive/"}
    assert client.objects[("coverage", "state/ma.json")] == state


def test_a_retried_night_still_builds_the_state_search(tmp_path, monkeypatch):
    import boto3

    from pipeline import state_search_job
    client = bucket(**{"switches.json": b"{}"})
    places = {"2526150": {"site_town": "gloucester-ma", "site": "https://g.org",
                          "archive": "https://files.example/g/archive/"}}
    monkeypatch.setattr(boto3, "client", lambda *a, **k: client)
    monkeypatch.setattr(job, "sites", lambda *a, **k: places)
    monkeypatch.setattr(job, "network_archive", lambda network: ("https://files.example", "2025-01-01"))
    monkeypatch.setattr(job, "http_json", lambda url: (holdings(), None))
    built = []

    def night(state, towns, staging, work, now, problems, allow_remove=0, sites=None):
        built.append((towns, sites))
        return {"kind": "delta"}
    monkeypatch.setattr(state_search_job, "night", night)
    rows = tmp_path / "municipalities.csv"
    rows.write_text("state,name,kind,geoid,geo_type,population\n"
                    + "".join(f"{r['state']},{r['name']},{r['kind']},{r['geoid']},{r['geo_type']},{r['population']}\n"
                              for r in ROWS))
    argv = ["MA", "--municipalities", str(rows), "--network", str(tmp_path), "--bucket", "coverage",
            "--documents-bucket", "documents", "--today", TODAY.isoformat(), "--state-search"]
    assert job.main(argv) == 0
    assert job.main(argv) == 0                      # the retry: the state isn't merged again, the search is built
    assert built == [({"gloucester-ma": "https://files.example/g/archive/"}, {"gloucester-ma": "https://g.org"})] * 2
    # And the state's index of its towns' change files, each night.
    assert ("documents", "coverage/changes/ma.json") in client.objects


def test_a_night_that_stops_part_way_runs_again_from_the_same_state(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    put = client.put_object

    def failing(Bucket, Key, **kw):
        if Bucket == "documents":
            raise OSError("503")
        put(Bucket=Bucket, Key=Key, **kw)
    client.put_object = failing
    with pytest.raises(OSError):
        run(client, tmp_path)
    assert ("coverage", "state/ma.json") not in client.objects
    client.put_object = put
    summary, _ = run(client, tmp_path)
    assert summary == run(bucket(**{"switches.json": b"{}"}), tmp_path / "clean")[0]
    assert ("coverage", "state/ma.json") in client.objects


def test_dropped_towns_or_another_version_stop_the_night(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    run(client, tmp_path)
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    state["towns"]["2599999"] = state["towns"]["2557880"]
    state["towns"]["2599998"] = state["towns"]["2557880"]
    client.objects[("coverage", "state/ma.json")] = json.dumps(state).encode()
    with pytest.raises(coverage_state.InputError, match="2 of last night's towns"):
        run(client, tmp_path, today=date(2026, 12, 21))
    run(client, tmp_path, today=date(2026, 12, 21), allow_drop=2)
    client.objects[("coverage", "state/ma.json")] = json.dumps({"format": "x", "version": 99}).encode()
    with pytest.raises(coverage_state.InputError, match="isn't"):
        run(client, tmp_path, today=date(2026, 12, 22))


def test_a_switched_off_town_has_no_detail_file_and_old_ones_go(tmp_path):
    client = bucket(**{"switches.json": json.dumps({"off": {"2526150": "asked"}}).encode()})
    client.objects[("documents", "coverage/ma/2557880.json")] = b"{}"
    asked = []
    places = {"2526150": {"site_town": "gloucester-ma", "archive": "https://files.example/g/archive/"}}
    job.run("MA", ROWS, places, lambda url: asked.append(url) or (holdings(), None), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, None, [])
    assert asked == []
    assert not any(b == "documents" and k.startswith("coverage/ma/") for b, k in client.objects)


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
    assert (tmp_path / f"out-{TODAY}" / "archive-towns" / "ma.json").exists()


def test_a_town_whose_holdings_arent_read_keeps_its_card_a_few_nights(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    run(client, tmp_path)
    assert ("documents", "coverage/ma/2526150.json") in client.objects
    places = {"2526150": {"site_town": "gloucester-ma", "archive": "https://files.example/g/archive/"},
              "2557880": {"site_town": "rockport-ma", "archive": "https://files.example/r/archive/"}}
    statuses = []
    for day in range(21, 25):
        run(client, tmp_path, today=date(2026, 12, day), places=places, held={"2557880": holdings()})
        public = json.loads(client.objects[("documents", "coverage/ma.json")])
        statuses.append({t["geoid"]: t["status"] for t in public["towns"]}["2526150"])
        if statuses[-1] == "held":
            assert ("documents", "coverage/ma/2526150.json") in client.objects
    assert statuses[0] == "held" and statuses[-1] != "held"


def test_a_town_whose_site_is_gone_isnt_held_for_good(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    run(client, tmp_path)
    for day in range(21, 25):
        run(client, tmp_path, today=date(2026, 12, day), places={}, held={})
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["towns"]["2526150"]["sources"][SID]["holdings"]["total"] == 0


def test_two_configs_at_one_municipality(network):
    other = network / "towns" / "gloucester-copy" / "config"
    other.mkdir(parents=True)
    shutil.copy(network / "towns" / "gloucester-ma" / "config" / "gloucester.toml", other / "gloucester.toml")
    problems = []
    assert list(job.sites(network, "MA", ROWS, problems)) == ["2526150"]
    assert problems == ["gloucester-ma: placed at 2526150, as gloucester-copy is: left out"]


def test_a_delete_that_fails_says_so():
    class Refusing(FakeS3):
        def delete_objects(self, Bucket, Delete, **_):
            return {"Errors": [{"Key": Delete["Objects"][0]["Key"], "Code": "AccessDenied"}]}
    with pytest.raises(OSError, match="AccessDenied"):
        job.Store(Refusing(), "documents").delete(["coverage/ma/1.json"])


def opening_state(client, status="opening"):
    """A previous state (yesterday) in which Rockport, with no site, has an archive-only source opening."""
    state = {"format": coverage_state.FORMAT, "version": coverage_state.ac.VERSION, "state": "ma",
             "generated_at": "2026-12-19", "towns": {
                 "2526150": {"name": "Gloucester", "site_town": "gloucester-ma", "sources": {}},
                 "2557880": {"name": "Rockport", "site_town": None, "sources": {SID: {
                     "scope": "town", "kind": "minutes", "place": "civicclerk", "status": status,
                     "reader_exists": True}}}}}
    client.objects[("coverage", "state/ma.json")] = json.dumps(state).encode()


def test_a_source_with_no_answer_yet_leaves_the_town_s_others(tmp_path):
    waiting = "town/agendas/www.example.gov"
    client = bucket(**{"switches.json": b"{}",
                       "verify/ma/2557880.json": json.dumps({
                           "format": "publick-archive-verify", "version": 1, "geoid": "2557880", "state": "MA",
                           "at": "2026-12-20T04:00:00Z", "sources": {
                               SID: {"passed": True, "checked": 5},
                               waiting: {"passed": None, "checked": 1}}}).encode()})
    opening_state(client)
    problems = []
    job.run("MA", ROWS, {}, lambda url: (holdings(), None), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", problems, 0, "https://files.example")
    assert problems == []
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["towns"]["2557880"]["sources"][SID]["status"] == "held"


def test_a_verify_result_with_no_passed_is_left_out(tmp_path):
    client = bucket(**{"switches.json": b"{}",
                       "verify/ma/2557880.json": json.dumps({SID: {"checked": 5}}).encode()})
    opening_state(client)
    problems = []
    job.read_verifications(job.Store(client, "coverage"), "ma", None, {"2557880"}, problems)
    assert problems and "left out" in problems[0]


def test_an_archive_only_source_held_once_verified(tmp_path):
    client = bucket(**{"switches.json": b"{}",
                       "verify/ma/2557880.json": json.dumps({
                           "format": "publick-archive-verify", "version": 1, "geoid": "2557880", "state": "MA",
                           "at": "2026-12-20T04:00:00Z", "sources": {SID: {"passed": True, "checked": 5}}}).encode(),
                       "verify/ma/2526150.json": b"{bad"})       # no source opening there: not read
    opening_state(client)
    asked = []
    places = {"2526150": {"site_town": "gloucester-ma", "site": "https://g.org",
                          "archive": "https://files.example/g/archive/"}}

    def get(url):
        asked.append(url)
        return holdings(), None
    problems = []
    summary = job.run("MA", ROWS, places, get, job.Store(client, "coverage"), job.Store(client, "documents"),
                      tmp_path / "out", TODAY, "2025-01-01", problems, 0, "https://files.example")
    assert "https://files.example/archive-only/ma/2557880/archive/holdings.json" in asked
    assert summary["archive_only"] == 1 and summary["verifications"] == 1 and problems == []
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    rockport = state["towns"]["2557880"]
    assert rockport["sources"][SID]["status"] == "held"
    assert rockport["archive"] == "https://files.example/archive-only/ma/2557880/archive/"
    # Its name in the meetings server, in the state and, held, in the public file; and the archive's list of it.
    assert rockport["slug"] == "rockport-ma" and state["towns"]["2526150"]["slug"] is None
    public = json.loads(client.objects[("documents", "coverage/ma.json")])
    assert {t["geoid"]: t["slug"] for t in public["towns"]} == {"2526150": None, "2557880": "rockport-ma"}
    towns = json.loads(client.objects[("coverage", "archive-towns/ma.json")])
    assert [(t["geoid"], t["slug"], t["prefix"]) for t in towns["towns"]] == [
        ("2557880", "rockport-ma", "archive-only/ma/2557880")]
    assert summary["archive_towns"] == 1


def test_an_archive_only_source_not_verified_stays_opening(tmp_path):
    client = bucket(**{"switches.json": b"{}", "verify/ma/2557880.json": b"[1]"})
    opening_state(client)
    problems = []
    summary = job.run("MA", ROWS, {}, lambda url: (None, "HTTP 404"), job.Store(client, "coverage"),
                      job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", problems, 0,
                      "https://files.example")
    assert summary["verifications"] == 0 and summary["holdings_failed"] == 1      # not past the share: one town
    assert any("verify/ma/2557880.json left out" in p for p in problems)
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["towns"]["2557880"]["sources"][SID]["status"] == "opening"
    # Opening, it's on the archive's list (private), but its name isn't in the public file.
    assert json.loads(client.objects[("coverage", "archive-towns/ma.json")])["towns"][0]["slug"] == "rockport-ma"
    public = json.loads(client.objects[("documents", "coverage/ma.json")])
    assert all(t["slug"] is None for t in public["towns"])


def test_an_archive_only_towns_slug_is_kept_as_first_given(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    opening_state(client)
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    state["towns"]["2557880"]["slug"] = "rockport-town-ma"
    client.objects[("coverage", "state/ma.json")] = json.dumps(state).encode()
    job.run("MA", ROWS, {}, lambda url: (None, "HTTP 404"), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", [], 0, "https://files.example")
    after = json.loads(client.objects[("coverage", "state/ma.json")])
    assert after["towns"]["2557880"]["slug"] == "rockport-town-ma"
    assert json.loads(client.objects[("coverage", "archive-towns/ma.json")])["towns"][0]["slug"] == "rockport-town-ma"


def test_a_switched_off_archive_only_town_isnt_read(tmp_path):
    client = bucket(**{"switches.json": json.dumps({"off": {"2557880": "asked"}}).encode()})
    opening_state(client, "held")
    asked = []
    job.run("MA", ROWS, {}, lambda url: asked.append(url) or (None, "HTTP 404"), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", [], 0, "https://files.example")
    assert asked == []


def test_the_network_archive(tmp_path):
    (tmp_path / "defaults").mkdir()
    (tmp_path / "defaults" / "network.toml").write_text(
        '[storage]\npublic_url = "https://files.example"\n[document_archive]\nsince = "2025-01-01"\n')
    assert job.network_archive(tmp_path) == ("https://files.example", "2025-01-01")
    assert job.network_archive(tmp_path / "none") == (None, None)


def test_archive_only_towns_need_the_networks_public_url(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    opening_state(client, "held")
    with pytest.raises(coverage_state.InputError, match="public_url"):
        job.run("MA", ROWS, {}, lambda url: (None, "HTTP 404"), job.Store(client, "coverage"),
                job.Store(client, "documents"), tmp_path / "out", TODAY, None, [], 0, None)


def test_held_archive_only_towns_unread_past_a_share_stop_the_night(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    opening_state(client, "held")
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    state["towns"]["2526150"] = {**state["towns"]["2557880"], "name": "Gloucester"}
    client.objects[("coverage", "state/ma.json")] = json.dumps(state).encode()
    with pytest.raises(coverage_state.InputError, match="2 of 2 held archive-only"):
        job.run("MA", ROWS, {}, lambda url: (None, "HTTP 403"), job.Store(client, "coverage"),
                job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", [], 0, "https://files.example")


def test_an_opening_only_towns_404_is_counted_not_named(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    opening_state(client)
    problems = []
    summary = job.run("MA", ROWS, {}, lambda url: (None, "HTTP 404"), job.Store(client, "coverage"),
                      job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", problems, 0,
                      "https://files.example")
    assert summary["archive_only_unread"] == 1 and problems == []


@pytest.mark.parametrize("result", [{"passed": "no"}, {"passed": 1}, {"checked": 5}])
def test_a_verification_without_a_true_or_false_is_left_out(tmp_path, result):
    client = bucket(**{"switches.json": b"{}", "verify/ma/2557880.json": json.dumps({SID: result}).encode()})
    opening_state(client)
    problems = []
    job.run("MA", ROWS, {}, lambda url: (holdings(), None), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", problems, 0, "https://files.example")
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["towns"]["2557880"]["sources"][SID]["status"] == "opening"
    assert any("verify/ma/2557880.json left out" in p for p in problems)


def test_a_verification_takes_its_files_time_and_version(tmp_path):
    def verify(version):
        return json.dumps({"format": "publick-archive-verify", "version": version, "at": "2026-12-19T04:00:00Z",
                           "sources": {SID: {"passed": False, "checked": 5}}}).encode()
    client = bucket(**{"switches.json": b"{}", "verify/ma/2557880.json": verify(1)})
    opening_state(client)
    job.run("MA", ROWS, {}, lambda url: (holdings(), None), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", [], 0, "https://files.example")
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    assert state["towns"]["2557880"]["sources"][SID]["verified"]["at"] == "2026-12-19T04:00:00Z"
    client = bucket(**{"switches.json": b"{}", "verify/ma/2557880.json": verify(2)})
    opening_state(client)
    problems = []
    job.run("MA", ROWS, {}, lambda url: (holdings(), None), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", problems, 0, "https://files.example")
    assert any("version 2" in p for p in problems)


def test_a_town_that_had_a_site_isnt_taken_for_archive_only(tmp_path):
    previous = {"towns": {"2557880": {"site_town": None, "had_site": True,
                                      "sources": {SID: {"status": "held"}}}}}
    assert job.archive_only_places(previous, "MA", {}, "https://files.example", None, {}) == {}


def test_a_towns_slug_is_kept_from_its_first_night_listed(tmp_path):
    seen = json.dumps({"geoid": "2557880", "source": SID, "at": f"{TODAY}T03:00:00Z", "check": "recheck",
                       "result": "readable", "reader_exists": True, "reader": "civicclerk"}).encode()
    client = bucket(**{"switches.json": b"{}", f"observations/ma/{TODAY}/recheck.jsonl": seen})
    job.run("MA", ROWS, {}, lambda url: (None, "HTTP 404"), job.Store(client, "coverage"),
            job.Store(client, "documents"), tmp_path / "out", TODAY, "2025-01-01", [], 0, "https://files.example")
    state = json.loads(client.objects[("coverage", "state/ma.json")])
    listed = json.loads(client.objects[("coverage", "archive-towns/ma.json")])["towns"]
    assert state["towns"]["2557880"]["slug"] == listed[0]["slug"] == "rockport-ma"


def test_a_kept_slug_a_site_takes_since_is_given_again():
    from pipeline import archive_only
    state = {"state": "ma", "towns": {"2557880": {"slug": "rockport-ma", "sources": {SID: {"status": "held"}}},
                                      "2526150": {"site_town": "gloucester-ma", "sources": {}}}}
    archive_only.name_towns(state, ROWS, {"gloucester-ma"})
    assert state["towns"]["2557880"]["slug"] == "rockport-ma"
    problems = []
    archive_only.name_towns(state, ROWS, {"gloucester-ma", "rockport-ma"}, problems)
    assert state["towns"]["2557880"]["slug"] == "rockport-2557880-ma"
    assert problems == ["2557880: its slug rockport-ma is a site's or another town's now: rockport-2557880-ma"]
    assert "slug" not in state["towns"]["2526150"]


def test_a_town_whose_only_opening_source_is_switched_off_isnt_archive_only():
    previous = {"towns": {"2557880": {"sources": {SID: {"status": "opening"}}}}}
    assert job.archive_only_places(previous, "MA", {}, "https://files.example", None, {f"2557880:{SID}": "x"}) == {}
    assert job.archive_only_places(previous, "MA", {}, "https://files.example", None, {})


def test_archive_only_towns_need_the_networks_since(tmp_path):
    client = bucket(**{"switches.json": b"{}"})
    opening_state(client)
    with pytest.raises(coverage_state.InputError, match="since"):
        job.run("MA", ROWS, {}, lambda url: (None, "HTTP 404"), job.Store(client, "coverage"),
                job.Store(client, "documents"), tmp_path / "out", TODAY, None, [], 0, "https://files.example")
    assert ("coverage", "state/ma.json") in client.objects   # yesterday's, not overwritten


def test_left_out_counts_only_the_configs_not_placed(network):
    problems, left_out = [], []
    config = network / "towns" / "gloucester-ma" / "config" / "gloucester.toml"
    config.write_text(config.read_text().replace('census_geo = "16000US2526150"', 'census_geo = "16000US2599999"'))
    found = job.sites(network, "MA", ROWS, problems, left_out)
    assert found == {} and left_out == ["gloucester-ma"]           # a code that places nothing: left out, not guessed
    assert any("not in the place-to-subdivision table" in p for p in problems)
    config.write_text(config.read_text().replace('census_geo = "16000US2599999"', ""))
    problems, left_out = [], []
    found = job.sites(network, "MA", ROWS, problems, left_out)
    assert list(found) == ["2526150"] and left_out == []          # no code: placed by its name, with a warning
    assert any("placed by its name" in p for p in problems)
    problems, left_out = [], []
    assert job.sites(network, "MA", ROWS[1:], problems, left_out) == {} and left_out == ["gloucester-ma"]


def test_an_unreadable_config_and_a_second_at_one_place_count_as_left_out(network):
    copy = network / "towns" / "gloucester-copy" / "config"
    copy.mkdir(parents=True)
    shutil.copy(network / "towns" / "gloucester-ma" / "config" / "gloucester.toml", copy / "gloucester.toml")
    broken = network / "towns" / "broken-ma" / "config"
    broken.mkdir(parents=True)
    (broken / "broken.toml").write_text("[town\n")
    problems, left_out = [], []
    assert list(job.sites(network, "MA", ROWS, problems, left_out)) == ["2526150"]
    assert sorted(left_out) == ["broken-ma", "gloucester-ma"]
