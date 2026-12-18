"""search_decisions across towns through the state's search files: the decisions the nightly job puts in them
(pipeline/state_search.py, state_search_job.py), searched by the state search function (state_search_lambda.py,
state_query.decisions()) as the meetings server asks it (meetings_query.py, archive_query.StateSearch), and the
towns read one at a time where it can't answer."""

import csv
import io
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline import archive_query as aq
from pipeline import meetings_query as mq
from pipeline import state_query as sq
from pipeline import state_search as ss
from pipeline import state_search_job as job
from pipeline import state_search_lambda as sl
from tests.test_state_search import TEXTS, A, entry, saved, town
from tests.test_state_search_job import FakeStore, Towns

HEAD = list(mq.DECISION_COLUMNS)


def csv_of(slug, rows):
    """A town's decisions.csv: rows of (date, board, kind, decision)."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(HEAD)
    for n, (day, board, kind, text) in enumerate(rows):
        w.writerow([day, board, kind, text, f"https://{slug}.publick.org/m/{day}/", f"https://t.example/{slug}/{n}.pdf",
                    "minutes", "", f"{n:064x}"])
    return out.getvalue().encode()


# Each night's decisions, by town. Tonight: alpha's changed, gamma's new, delta-ma has none yet (a site new since).
BASE = {
    "alpha-ma": [("2026-11-02", "Select Board", "decided", "Approved the short-term rental bylaw, 5-0."),
                 ("2026-11-02", "Select Board", "procedural", "Approved the minutes."),
                 ("2026-10-01", "Planning Board", "recommended", "Recommended the data center moratorium.")],
    "beta-ma": [("2026-12-01", "City Council", "decided", "Accepted the PFAS settlement."),
                ("2026-09-15", "City Council", "decided", "Adopted the town's budget; café licenses renewed."),
                ("2026-08-01", "Zoning Board of Appeals", "decided", "Denied the data centers' variance.")],
}
TONIGHT = {
    "alpha-ma": BASE["alpha-ma"] + [("2026-12-08", "Select Board", "decided", "Awarded the snow removal contract.")],
    "beta-ma": BASE["beta-ma"],
    "gamma-ma": [("2026-12-03", "Town Meeting", "decided", "Adopted a data center ban, article 12."),
                 ("2026-12-03", "Town Meeting", "decided", "Rentals: short-term rental registration adopted.")],
}
SITES = ("alpha-ma", "beta-ma", "delta-ma", "gamma-ma")


class Reader(mq.SiteReader):
    """The towns' sites, serving tonight's decisions.csv; delta-ma's too, which the state's files don't have yet."""

    def __init__(self, towns=SITES, files=None, **kw):
        super().__init__(**kw)
        self.slugs, self.reads, self.archive_files = list(towns), [], {}
        self.files = files if files is not None else {s: csv_of(s, r) for s, r in TONIGHT.items()}
        self.files.setdefault("delta-ma", csv_of("delta-ma", [("2026-12-09", "Select Board", "decided",
                                                               "Approved a short-term rental cap.")]))

    def towns(self):
        return [mq.Town(s, f"https://{s}.publick.org/") for s in self.slugs]

    def read(self, town, path):
        if path == mq.ARCHIVE_DECISIONS_PATH:
            # Each site's archive-decisions.csv, which these have none of (archive_files gives some).
            if town.slug not in self.archive_files:
                raise FileNotFoundError(town.slug)
            return self.archive_files[town.slug]
        assert path == mq.DECISIONS_PATH
        self.reads.append(town.slug)
        if town.slug not in self.files:
            raise FileNotFoundError(town.slug)
        return self.files[town.slug]


class Function:
    """A Lambda client that runs the state search function here."""

    def __init__(self, answer=None):
        self.events, self.answer = [], answer

    def invoke(self, FunctionName, InvocationType, Payload):  # noqa: N803 - boto3's names
        event = json.loads(Payload)
        self.events.append(event)
        out = self.answer(event) if self.answer else sl.search(event)
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(out).encode())}


def before_decisions(path):
    """A state file as a release before decisions wrote it: without their tables."""
    db = ss.sqlite3.connect(path)
    db.executescript("DROP TABLE decisions; DROP TABLE decision_towns;")
    db.close()


def publish(folder, base=BASE, tonight=TONIGHT, with_decisions=True, drop=True):
    """MA's base (from base's decisions) and delta (tonight's), published in a mounted folder; with_decisions False,
    as a release before decisions wrote them."""
    folder.mkdir(parents=True, exist_ok=True)
    files = {s: town(folder, s, [entry(f"{s[0]}1", A)], TEXTS) for s in base}
    decisions = saved(folder / "csv", {s: csv_of(s, r) for s, r in base.items()}) if with_decisions else None
    about, manifest = ss.build_base(folder / "b.sqlite", "ma", files, [], decisions=decisions)
    if not with_decisions and drop:
        before_decisions(folder / "b.sqlite")
    names = [f"ma-base-{about['digest']}.sqlite"]
    (folder / "b.sqlite").rename(folder / names[0])
    if tonight is not None:
        decisions = saved(folder / "csv", {s: csv_of(s, r) for s, r in tonight.items()}) if with_decisions else None
        d = ss.build_delta(folder / "d.sqlite", "ma", manifest, files, [], decisions=decisions)
        if not with_decisions and drop:
            before_decisions(folder / "d.sqlite")
        names.append(f"ma-delta-{d['digest']}.sqlite")
        (folder / "d.sqlite").rename(folder / names[1])
    sl.publish(folder, "ma", names[0], names[1] if len(names) > 1 else None, 1000.0)
    return folder


@pytest.fixture
def mount(tmp_path, monkeypatch):
    folder = publish(tmp_path / "mount")
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(folder))
    monkeypatch.setattr(sl, "_files", None)
    return folder


def meetings(reader=None, client=None, function="state-search"):
    search = aq.StateSearch(function, client=client or Function()) if function or client else None
    return mq.Meetings(reader or Reader(), today=date(2026, 12, 9), state_search=search)


QUERIES = [("rental", {}), ("short-term rental", {}), ("data center", {}), ("data center OR pfas", {}),
           ("approved", {"kind": "decided"}), ("approved", {"kind": "procedural"}), ("town", {}), ("s", {}),
           ("cafe", {}), ("café", {}), ("board", {}), ("select", {"date_from": "2026-11-02", "date_to": "2026-12-01"}),
           ("adopted", {"date_from": "2026-12-01"}), ("zoning appeals", {}), ("article 12", {}), ("5-0", {})]


@pytest.mark.parametrize("text,kw", QUERIES)
def test_the_state_files_find_what_reading_every_town_finds(mount, text, kw):
    client = Function()
    got = meetings(client=client).search_decisions(text, state="ma", limit=100, **kw)
    want = meetings(function=None).search_decisions(text, state="ma", limit=100, **kw)
    assert client.events and client.events[0]["decisions"] == text
    assert got["decisions"] == want["decisions"]
    assert (got["count"], got["towns_searched"], got["by_town"], got["towns_matched"]) == \
           (want["count"], want["towns_searched"], want["by_town"], want["towns_matched"])
    assert got["state_file"]["states"] == ["MA"] and "state_file" not in want


def test_the_towns_the_files_hold_no_decisions_for_are_read_from_their_sites(mount):
    reader = Reader()
    got = meetings(reader).search_decisions("short-term rental", state="ma")
    # delta-ma, a site new since the night's files, is read from its site; the others aren't.
    assert reader.reads == ["delta-ma"]
    assert [(d["town"], d["date"]) for d in got["decisions"]] == [
        ("delta-ma", "2026-12-09"), ("gamma-ma", "2026-12-03"), ("alpha-ma", "2026-11-02")]
    assert got["towns_searched"] == 4 and got["count"] == 3


def test_a_page_is_the_newest_across_the_file_and_the_towns_read(mount):
    got = meetings().search_decisions("adopted OR approved OR awarded", state="ma", limit=2)
    assert [(d["town"], d["date"]) for d in got["decisions"]] == [("delta-ma", "2026-12-09"),
                                                                  ("alpha-ma", "2026-12-08")]
    assert got["count"] == 7
    assert got["by_town"][0] == {"town": "alpha-ma", "count": 3, "newest": "2026-12-08", "oldest": "2026-11-02"}


def test_only_the_towns_listed_are_asked_for_and_given(mount):
    reader = Reader(towns=("alpha-ma", "gamma-ma"))
    client = Function()
    got = meetings(reader, client).search_decisions("adopted OR approved", state="ma")
    assert client.events[0]["towns"] == ["alpha-ma", "gamma-ma"]
    assert {d["town"] for d in got["decisions"]} == {"alpha-ma", "gamma-ma"} and reader.reads == []


@pytest.mark.parametrize("drop", [True, False], ids=["a release before decisions", "built without them"])
def test_files_from_before_decisions_read_every_town_from_its_site(tmp_path, monkeypatch, drop):
    folder = publish(tmp_path / "old", with_decisions=False, drop=drop)
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(folder))
    monkeypatch.setattr(sl, "_files", None)
    assert sl.search({"state": "ma", "decisions": "rental"})["reason"] == "no decisions"
    reader = Reader()
    got = meetings(reader).search_decisions("rental", state="ma")
    assert sorted(reader.reads) == list(SITES) and got["count"] == 3
    assert "state_file" not in got and got["town_by_town"]["states"] == ["MA"]
    assert "no decisions" in got["town_by_town"]["why"]
    # Too many towns to read one at a time: an error that says why, until the night's files have them.
    with pytest.raises(mq.QueryError, match=r"couldn't be used just now \(MA: it answered with an error \(no "
                                            r"decisions\)\), and reading 4 towns' decisions one at a time is more "
                                            r"than 2 at once"):
        meetings(Reader(max_towns=2)).search_decisions("rental", state="ma")


def test_towns_not_in_the_file_past_the_limit_are_named_not_read(mount):
    reader = Reader(towns=SITES + ("epsilon-ma", "zeta-ma"), max_towns=2)
    got = meetings(reader).search_decisions("rental", state="ma")
    # delta-ma, epsilon-ma and zeta-ma aren't in the night's files: more than 2 to read, so named.
    assert reader.reads == [] and got["count"] == 2 and got["towns_searched"] == 3
    assert got["not_in_state_file"]["towns"] == ["delta-ma", "epsilon-ma", "zeta-ma"]
    assert got["state_file"]["states"] == ["MA"]


def test_reading_towns_one_at_a_time_after_the_function_stops_in_time(mount, monkeypatch):
    import threading
    release = threading.Event()

    class Slow(Reader):
        def decisions(self, towns):
            if any(t.slug in ("delta-ma", "bristol-ct") for t in towns):
                release.wait(10)
            return super().decisions(towns)

    monkeypatch.setattr(mq, "DECISIONS_TOTAL_SECONDS", 0)
    try:
        # The function's answer stands; the town not read in time is named.
        got = meetings(Slow()).search_decisions("rental", state="ma")
        assert [d["town"] for d in got["decisions"]] == ["gamma-ma", "alpha-ma"]
        assert got["not_searched"] == {"towns": ["delta-ma"],
                                       "why": "their decisions couldn't be read just now, or in time"}
        assert got["towns_searched"] == 3
        # Read a few at a time: those read before the time ran out are kept.
        monkeypatch.setattr(mq, "READ_AT_ONCE", 1)
        reader = Slow(towns=("alpha-ma", "bristol-ct"), files={"alpha-ma": csv_of("alpha-ma", BASE["alpha-ma"])})
        got = mq.Meetings(reader, state_search=aq.StateSearch(None))._read_within(reader.towns(), 0)
        assert ([t.slug for t, _ in got[0]][:1], got[1], got[2]) == (["alpha-ma"], [], ["bristol-ct"])
        # Nothing read in time and no state answered: an error that says so.
        with pytest.raises(mq.QueryError, match="Reading 1 towns' decisions one at a time took too long"):
            meetings(Slow(towns=("bristol-ct",), files={})).search_decisions("rental")
    finally:
        release.set()


def test_one_state_that_cant_be_used_and_anothers_new_towns_past_the_limit(mount):
    """MA answers but holds no decisions for three of its towns (more than can be read); CT's can't be used: CT's town
    is read, and MA's three named."""
    reader = Reader(towns=SITES + ("epsilon-ma", "zeta-ma", "bristol-ct"), max_towns=2,
                    files={**{s: csv_of(s, r) for s, r in TONIGHT.items()},
                           "bristol-ct": csv_of("bristol-ct", [("2026-12-10", "Council", "decided",
                                                                "Adopted a short-term rental bylaw.")])})
    got = meetings(reader).search_decisions("rental")
    assert reader.reads == ["bristol-ct"]
    assert [d["town"] for d in got["decisions"]] == ["bristol-ct", "gamma-ma", "alpha-ma"]
    assert got["not_in_state_file"]["towns"] == ["delta-ma", "epsilon-ma", "zeta-ma"]


def test_a_base_without_decisions_and_a_delta_with_them_still_answer(tmp_path, monkeypatch):
    """A night that couldn't build a base again builds a delta of the old base: its decisions answer for every town."""
    folder = tmp_path / "mixed"
    folder.mkdir()
    files = {s: town(folder, s, [entry(f"{s[0]}1", A)], TEXTS) for s in BASE}
    about, manifest = ss.build_base(folder / "b.sqlite", "ma", files, [])
    before_decisions(folder / "b.sqlite")
    d = ss.build_delta(folder / "d.sqlite", "ma", manifest, files, [],
                       decisions=saved(folder / "csv", {s: csv_of(s, r) for s, r in TONIGHT.items()}))
    (folder / "b.sqlite").rename(folder / f"ma-base-{about['digest']}.sqlite")
    (folder / "d.sqlite").rename(folder / f"ma-delta-{d['digest']}.sqlite")
    sl.publish(folder, "ma", f"ma-base-{about['digest']}.sqlite", f"ma-delta-{d['digest']}.sqlite", 1000.0)
    monkeypatch.setenv("STATE_SEARCH_FOLDER", str(folder))
    monkeypatch.setattr(sl, "_files", None)
    got = meetings().search_decisions("rental", state="ma")
    want = meetings(function=None).search_decisions("rental", state="ma")
    assert got["decisions"] == want["decisions"] and got["state_file"]["states"] == ["MA"]


def test_a_release_before_decisions_or_an_error_reads_the_towns_from_their_sites(mount):
    # A release before decisions reads the event as a search of no words: no "decisions" in its answer.
    old = Function(lambda event: {"total": 0, "results": [], "alternatives": True})
    reader = Reader()
    got = meetings(reader, old).search_decisions("rental", state="ma")
    assert got["count"] == 3 and sorted(reader.reads) == list(SITES)
    assert "its release doesn't search decisions" in got["town_by_town"]["why"]
    for answer in ({"error": "x", "reason": "unavailable"}, {"decisions": True, "results": []}):
        got = meetings(client=Function(lambda event, a=answer: a)).search_decisions("rental", state="ma")
        assert got["count"] == 3 and "state_file" not in got
    # Not set up: every town from its site, as before, with nothing said about the state's files.
    got = meetings(function=None).search_decisions("rental", state="ma")
    assert got["count"] == 3 and "town_by_town" not in got


def test_every_state_is_asked_at_once_and_one_town_reads_its_own_site(mount):
    reader = Reader(towns=("alpha-ma", "beta-ma", "delta-ma", "gamma-ma", "bristol-ct"),
                    files={**{s: csv_of(s, r) for s, r in TONIGHT.items()},
                           "bristol-ct": csv_of("bristol-ct", [("2026-12-10", "Council", "decided",
                                                                "Joined the PFAS settlement.")])})
    client = Function()
    got = meetings(reader, client).search_decisions("pfas")
    assert sorted(e["state"] for e in client.events) == ["ct", "ma"]
    # CT has no files: its towns are read from their sites.
    assert [d["town"] for d in got["decisions"]] == ["bristol-ct", "beta-ma"]
    assert got["state_file"]["states"] == ["MA"] and got["town_by_town"]["states"] == ["CT"]
    assert "bristol-ct" in reader.reads
    client, reader.reads = Function(), []
    one = meetings(reader, client).search_decisions("pfas", town="beta-ma")
    assert client.events == [] and reader.reads == ["beta-ma"]
    assert "by_town" not in one and [d["town"] for d in one["decisions"]] == ["beta-ma"]


def test_the_functions_decisions_requests(mount):
    answer = sl.search({"state": "MA", "decisions": "data center OR moratorium", "towns": ["alpha-ma", "gamma-ma",
                                                                                          "nowhere-ma"]})
    assert answer["decisions"] is True and answer["missing"] == ["nowhere-ma"]
    assert [(r["town"], r["meeting_date"]) for r in answer["results"]] == [("gamma-ma", "2026-12-03"),
                                                                           ("alpha-ma", "2026-10-01")]
    assert answer["results"][0]["document_sha256"] == f"{0:064x}"
    assert sl.search({"state": "ma", "decisions": "rental", "towns": []})["total"] == 0
    for bad in ({"decisions": "  "}, {"decisions": 5}, {"decisions": "x", "kind": "Decided"},
                {"decisions": "x", "start": "12/01/2026"}, {"decisions": "x", "limit": 101},
                {"decisions": " OR ".join(f"w{n}" for n in range(9))}, {"decisions": "x", "seconds": 99},
                {"decisions": "x", "towns": "alpha-ma"}):
        assert sl.search({"state": "ma", **bad})["reason"] == "request", bad
    assert sl.search({"state": "ct", "decisions": "x"})["reason"] == "unavailable"


def test_a_search_past_its_time(mount, monkeypatch):
    monkeypatch.setattr(sq, "PROGRESS_STEPS", 1)
    assert sl.search({"state": "ma", "decisions": "approved", "seconds": 1e-9})["reason"] == "too long"


# --- the nightly job ---

class Sites:
    def __init__(self, files):
        self.files, self.broken, self.fetched = files, set(), []

    def fetch(self, site, path):
        slug = site.removeprefix("https://").split(".")[0]
        self.fetched.append(slug)
        if slug in self.broken:
            return "HTTP 503"
        if self.files.get(slug) is None:
            return job.MISSING
        path.write_bytes(self.files[slug])
        return None


NOW = datetime(2026, 12, 15, 4, 0, tzinfo=timezone.utc)


def night(store, towns, sites, folder, when, problems=None, with_sites=True):
    slugs = towns.slugs(*BASE)
    return job.night("ma", slugs, job.Staging(store, "ma"), folder / f"w-{when.isoformat()}", when,
                     [] if problems is None else problems, towns.about, towns.file,
                     sites={s: f"https://{s}.publick.org" for s in sites.files} if with_sites else None,
                     fetch_decisions_=sites.fetch)


def held(store, folder):
    """Each town's count of decisions in the staged base and delta."""
    staged = json.loads(store.objects["statesearch/ma/staged.json"])
    out = {}
    for name in (staged["base"], staged["delta"]):
        if name:
            path = folder / name
            with open(path, "wb") as f:
                f.write(store.objects[f"statesearch/ma/{name}"])
            out[name.split("-")[1]] = ss.sqlite3.connect(path).execute(
                "SELECT w.slug, count(x.id) FROM decision_towns w LEFT JOIN decisions x ON x.town_id = w.id "
                "GROUP BY 1 ORDER BY 1").fetchall()
    return out


def test_the_night_puts_each_sites_decisions_in_the_states_files(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for s in BASE:
        towns.set(s, [entry(f"{s[0]}1", A)])
    sites = Sites({s: csv_of(s, r) for s, r in BASE.items()})
    first = night(store, towns, sites, tmp_path, NOW)
    assert (first["kind"], first["decisions"], first["decisions_failed"]) == ("base", 2, 0)
    assert held(store, tmp_path) == {"base": [("alpha-ma", 3), ("beta-ma", 3)]}
    # Night 2: alpha's decisions changed, gamma's site is new, beta's can't be fetched (kept from the base).
    sites.files.update({"alpha-ma": csv_of("alpha-ma", TONIGHT["alpha-ma"]),
                        "gamma-ma": csv_of("gamma-ma", TONIGHT["gamma-ma"])})
    sites.broken.add("beta-ma")
    problems = []
    second = night(store, towns, sites, tmp_path, NOW + timedelta(days=1), problems)
    assert (second["kind"], second["decisions"], second["decisions_failed"]) == ("delta", 2, 1)
    assert held(store, tmp_path)["delta"] == [("alpha-ma", 4), ("gamma-ma", 2)]
    assert "beta-ma: its decisions can't be fetched: HTTP 503: kept as they were" in problems
    # Night 3: alpha's site down: its decisions carried from the last delta.
    sites.broken = {"alpha-ma"}
    night(store, towns, sites, tmp_path, NOW + timedelta(days=2))
    assert held(store, tmp_path)["delta"] == [("alpha-ma", 4), ("gamma-ma", 2)]
    # A week on, a base is due, but alpha's decisions (which the base holds) can't be fetched: a delta again.
    problems = []
    later = night(store, towns, sites, tmp_path, NOW + timedelta(days=8), problems)
    assert later["kind"] == "delta" and "1 towns' decisions can't be fetched: a delta tonight" in problems[-1]
    sites.broken = set()
    assert night(store, towns, sites, tmp_path, NOW + timedelta(days=8, hours=1))["kind"] == "base"
    assert held(store, tmp_path) == {"base": [("alpha-ma", 4), ("beta-ma", 3), ("gamma-ma", 2)]}
    # A file that can't be read counts as one that can't be fetched; past BASE_MAX_DAYS, a base all the same.
    sites.files["beta-ma"] = b"\xff\xfe not UTF-8"
    problems = []
    assert night(store, towns, sites, tmp_path, NOW + timedelta(days=16), problems)["kind"] == "delta"
    assert any(p.startswith("beta-ma: its decisions can't be fetched: its decisions.csv can't be read") for p in problems)
    again = night(store, towns, sites, tmp_path, NOW + timedelta(days=23))
    assert again["kind"] == "base" and again["decisions_failed"] == 1
    assert held(store, tmp_path) == {"base": [("alpha-ma", 4), ("gamma-ma", 2)]}


def test_a_base_from_before_decisions_is_built_again(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "BASE_SHARE", 10)
    store, towns = FakeStore(), Towns(tmp_path / "towns")
    for s in BASE:
        towns.set(s, [entry(f"{s[0]}1", A)])
    sites = Sites({s: csv_of(s, r) for s, r in BASE.items()})
    assert night(store, towns, sites, tmp_path, NOW, with_sites=False)["kind"] == "base"
    again = night(store, towns, sites, tmp_path, NOW + timedelta(hours=20))
    assert (again["kind"], again["reason"]) == ("base", "the base has no decisions")
    assert night(store, towns, sites, tmp_path, NOW + timedelta(days=1))["kind"] == "delta"


def test_sites_of():
    places = {"1": {"site_town": "alpha-ma", "site": "https://alpha-ma.publick.org", "archive": None},
              "2": {"site_town": "beta-ma", "site": None, "archive": "https://f/beta/archive/"},
              "3": {"site_town": "off-ma", "site": "https://off-ma.publick.org"},
              "4": {"site_town": None, "site": None, "archive": "https://f/x/archive/"}}
    assert job.sites_of(places, {"3": {}}) == {"alpha-ma": "https://alpha-ma.publick.org"}


def test_fetch_decisions_saves_a_sites_file_with_a_cap(tmp_path, monkeypatch):
    class Response:
        def __init__(self, status, body=b""):
            self.status_code, self.body = status, body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, n):
            for i in range(0, len(self.body), n):
                yield self.body[i:i + n]

    answers = {}
    site = "https://alpha-ma.publick.org/meetings/data/"

    class Session:
        def get(self, url, timeout, stream):
            assert url in (site + "decisions.csv", site + "archive-decisions.csv") and stream
            return answers.get(url[len(site):], Response(404))

    monkeypatch.setattr(job, "_session", lambda: Session())
    path = tmp_path / "alpha-ma.csv"
    answers["decisions.csv"] = Response(200, b"a,b\n")
    assert job.fetch_decisions("https://alpha-ma.publick.org/", path) is None and path.read_bytes() == b"a,b\n"
    path.unlink()
    answers["decisions.csv"] = Response(404)
    assert job.fetch_decisions("https://alpha-ma.publick.org", path) == job.MISSING
    answers["decisions.csv"] = Response(500)
    assert job.fetch_decisions("https://alpha-ma.publick.org", path) == "HTTP 500"
    # The archive's decisions: after the site's, without their header; alone where the site has none.
    answers["decisions.csv"] = Response(200, b"a,b\r\n1,2\r\n")
    answers["archive-decisions.csv"] = Response(200, b"a,b\r\n3,4\r\n")
    assert job.fetch_decisions("https://alpha-ma.publick.org", path) is None
    assert path.read_bytes() == b"a,b\r\n1,2\r\n3,4\n"
    path.unlink()
    answers["decisions.csv"] = Response(404)
    assert job.fetch_decisions("https://alpha-ma.publick.org", path) is None
    assert path.read_bytes() == b"a,b\r\n3,4\r\n"
    path.unlink()
    # The archive's that can't be fetched is the town's decisions that can't be.
    answers["decisions.csv"] = Response(200, b"a,b\n")
    answers["archive-decisions.csv"] = Response(503)
    assert job.fetch_decisions("https://alpha-ma.publick.org", path) == "HTTP 503"
    del answers["archive-decisions.csv"]
    monkeypatch.setattr(job, "MAX_DECISIONS_BYTES", 3)
    assert job.fetch_decisions("https://alpha-ma.publick.org", path) == "longer than 3 bytes"
    assert list(tmp_path.iterdir()) == []


def test_server_searches_a_states_decisions_through_the_function(mount, monkeypatch):
    pytest.importorskip("mcp")
    import asyncio

    from mcp import Client

    from pipeline import meetings_mcp

    client = Function()
    monkeypatch.setattr(aq.StateSearch, "from_env", classmethod(lambda cls: aq.StateSearch("state-search",
                                                                                         client=client)))

    async def run():
        async with Client(meetings_mcp.build_server(Reader(), mq.Scope())) as mcp:
            got = await mcp.call_tool("search_decisions", {"text": "data center", "state": "ma"})
            return got.structured_content

    got = asyncio.run(run())
    assert [d["town"] for d in got["decisions"]] == ["gamma-ma", "alpha-ma", "beta-ma"]
    assert client.events[0]["decisions"] == "data center"
