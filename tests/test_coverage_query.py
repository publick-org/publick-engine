"""pipeline/coverage_query.py and the archive_coverage tool in pipeline/meetings_mcp.py, over made-up public coverage
files."""

import asyncio
import json

import pytest

from pipeline import archive_coverage as ac
from pipeline import coverage_query as cq
from pipeline import meetings_query as mq
from tests.test_meetings_query import FakeReader

HOST = "https://files.publick.org/coverage/"


def source(status, kind="minutes", scope="town", **more):
    s = {"id": "0123456789ab", "scope": scope, "kind": kind, "platform": None, "status": status, "vendor": None,
         "reason": None, "blocked_since": None, "last_checked": None, "first_document": None, "last_document": None,
         "documents": None, "scanned": None, "last_grew": None}
    return {**s, **more}


def town(geoid, name, status, population=1000, site=None, archive=None, slug=None, sources=()):
    return {"geoid": geoid, "geo_type": "cousub", "name": name, "kind": "city" if site else "town",
            "population": population, "status": status, "site": site, "archive": archive, "slug": slug,
            "sources": list(sources)}


HELD = source("held", platform="civicplus", last_checked="2026-12-14", first_document="2025-01-06",
              last_document="2026-12-08", documents={"agenda": 40, "minutes": 35}, scanned=2, last_grew="2026-12-09")
BLOCKED = source("blocked", kind="agendas", scope="school", platform="boardbook", vendor="BoardBook",
                 reason="browser_check", blocked_since="2026-11-02", last_checked="2026-12-14")


def state_file(*towns, state="MA"):
    counts = {"municipalities": len(towns), "population": sum(t["population"] for t in towns),
              "population_held": sum(t["population"] for t in towns if t["status"] in ("held", "held_scanned")),
              **{s: sum(1 for t in towns if t["status"] == s) for s in ac.PUBLIC_STATUSES}}
    doc = {"format": "publick-coverage", "version": 1, "state": state, "generated": "2026-12-15", "counts": counts,
           "towns": list(towns)}
    ac.validate_public(doc)
    return doc


MA = state_file(
    town("2500926150", "Gloucester", "held", 30000, site="https://gloucester-ma.publick.org",
         archive="https://files.example.org/gloucester-ma/archive/", sources=[HELD, BLOCKED]),
    town("2500959105", "Salem", "blocked", 44000, site="https://salem-ma.publick.org", sources=[BLOCKED]),
    town("2500901260", "Amesbury", "held", 17000, archive="https://files.example.org/archive-only/ma/2500901260/archive/",
         slug="amesbury-ma", sources=[HELD]),
    town("2500907000", "Boxford", "not_online", 8000, sources=[source("not_online", platform=None,
                                                                       last_checked="2026-12-10")]),
    town("2500946050", "Manchester-by-the-Sea", "not_in_archive", 5000, sources=[source("not_in_archive")]),
)
DETAIL = {"format": "publick-coverage-town", "version": 1, "geoid": "2500926150",
          "boards": [{"name": "Planning Board", "scope": "town", "agendas": 20, "minutes": 18, "first": "2025-01-06",
                      "last": "2026-12-08"}]}


class CoverageReader(FakeReader):
    def __init__(self, urls=None, archive_only=(), **kwargs):
        super().__init__(**kwargs)
        self.urls = urls if urls is not None else {HOST + "ma.json": json.dumps(MA),
                                                   HOST + "ma/2500926150.json": json.dumps(DETAIL)}
        self.archive_only_towns = list(archive_only)
        self.fetched = []

    def towns(self):
        return sorted(super().towns() + self.archive_only_towns, key=lambda t: t.slug)

    def fetch(self, url):
        self.fetched.append(url)
        body = self.urls.get(url)
        if body is None:
            raise FileNotFoundError(url)
        if isinstance(body, Exception):
            raise body
        return body.encode()


def make(reader=None, scope=mq.Scope()):
    return cq.Coverage(mq.Meetings(reader or CoverageReader(), scope))


def test_a_state_lists_every_municipality_with_its_status_and_the_name_these_tools_give():
    got = make().answer(state="ma")
    assert got["state"] == "MA" and got["as_of"] == "2026-12-15"
    assert got["counts"] == MA["counts"] and got["total"] == 5 and got["next_offset"] is None
    # Gloucester and Amesbury held: 47,000 of 104,000 residents.
    assert got["residents_held_share"] == 0.452
    assert [t["name"] for t in got["towns"]] == ["Amesbury", "Boxford", "Gloucester", "Manchester-by-the-Sea",
                                                 "Salem"]
    names = {t["name"]: t["town"] for t in got["towns"]}
    # A town with a site is named by it; an archive-only town isn't one these tools list (the setting is off).
    assert names == {"Amesbury": None, "Boxford": None, "Gloucester": "gloucester-ma",
                     "Manchester-by-the-Sea": None, "Salem": "salem-ma"}
    assert set(got["statuses"]) == set(ac.PUBLIC_STATUSES)
    assert "sources" not in got["towns"][0]


def test_a_state_a_page_at_a_time_and_by_status():
    coverage = make()
    page = coverage.answer(state="ma", offset=1, limit=2)
    assert [t["name"] for t in page["towns"]] == ["Boxford", "Gloucester"] and page["next_offset"] == 3
    held = coverage.answer(state="ma", status="held")
    assert [t["name"] for t in held["towns"]] == ["Amesbury", "Gloucester"] and held["total"] == 2
    with pytest.raises(mq.QueryError, match="status is one of"):
        coverage.answer(state="ma", status="no_reader")


def test_a_town_gives_its_sources_why_one_is_blocked_and_its_boards():
    got = make().answer(town="gloucester-ma")
    (t,) = got["towns"]
    assert t["town"] == "gloucester-ma" and t["status"] == "held"
    held, blocked = t["sources"]
    assert held["documents"] == {"agenda": 40, "minutes": 35} and held["last_document"] == "2026-12-08"
    assert "reason" not in held and "why" not in held
    assert blocked["reason"] == "browser_check" and blocked["blocked_since"] == "2026-11-02"
    assert blocked["why"] == cq.REASONS["browser_check"] and blocked["vendor"] == "BoardBook"
    assert t["boards"] == DETAIL["boards"]


def test_a_town_by_its_name_and_state():
    reader = CoverageReader()
    got = make(reader).answer(town="boxford", state="MA")
    (t,) = got["towns"]
    assert t["name"] == "Boxford" and t["town"] is None and t["status"] == "not_online"
    # A town not held has no detail file to read.
    assert "boards" not in t and HOST + "ma/2500907000.json" not in reader.fetched
    with pytest.raises(mq.QueryError, match="No municipality 'Springfield'"):
        make().answer(town="Springfield", state="ma")
    with pytest.raises(mq.QueryError, match="Give a state"):
        make().answer(town="Boxford")
    with pytest.raises(mq.QueryError, match="isn't in CT"):
        make().answer(town="gloucester-ma", state="ct")


def test_a_held_town_without_a_detail_file_has_no_boards():
    reader = CoverageReader(urls={HOST + "ma.json": json.dumps(MA)})
    (t,) = make(reader).answer(town="gloucester-ma")["towns"]
    assert t["boards"] is None


def test_an_archive_only_town_is_named_only_where_these_tools_list_it():
    off = make().answer(town="amesbury-ma")["towns"][0]
    assert off["name"] == "Amesbury" and off["town"] is None
    reader = CoverageReader(archive_only=[mq.Town("amesbury-ma", "", MA["towns"][2]["archive"])])
    on = make(reader).answer(town="amesbury-ma")["towns"][0]
    assert on["town"] == "amesbury-ma"


def test_a_state_with_no_file_yet_says_so_plainly():
    reader = CoverageReader(urls={})
    with pytest.raises(mq.QueryError, match="hasn't published its coverage of NH yet"):
        make(reader).answer(state="nh")


def test_a_file_that_cant_be_read_or_isnt_the_public_format():
    with pytest.raises(mq.QueryError, match="couldn't be read just now"):
        make(CoverageReader(urls={HOST + "ma.json": mq.ReadError("down")})).answer(state="ma")
    with pytest.raises(mq.QueryError, match="isn't JSON"):
        make(CoverageReader(urls={HOST + "ma.json": "<html>"})).answer(state="ma")
    # A status that isn't public (an internal one) makes the file one this doesn't read: nothing of it is given.
    internal = json.loads(json.dumps(MA))
    internal["towns"][4]["sources"][0]["status"] = "no_reader"
    with pytest.raises(mq.QueryError, match="format this server doesn't read"):
        make(CoverageReader(urls={HOST + "ma.json": json.dumps(internal)})).answer(state="ma")
    other = {**MA, "format": "publick-coverage-internal"}
    with pytest.raises(mq.QueryError, match="format this server doesn't read"):
        make(CoverageReader(urls={HOST + "ma.json": json.dumps(other)})).answer(state="ma")


def test_only_the_public_schemas_fields_are_given():
    extra = json.loads(json.dumps(MA))
    extra["observations"] = [{"result": "refused"}]
    extra["towns"][4]["no_reader"] = True
    extra["towns"][4]["sources"][0].update(observations=[{"result": "refused", "code": "unconfirmed"}],
                                           history={"oldest_document": "2020-01-01"})
    detail = {**DETAIL, "unconfirmed": ["x"], "boards": [{**DETAIL["boards"][0], "observed": "no_reader"}]}
    reader = CoverageReader(urls={HOST + "ma.json": json.dumps(extra), HOST + "ma/2500926150.json": json.dumps(detail)})
    coverage = make(reader)
    answers = json.dumps([coverage.answer(state="ma"), coverage.answer(town="gloucester-ma"),
                          coverage.answer(town="Manchester-by-the-Sea", state="ma")])
    for internal in ("observations", "no_reader", "unconfirmed", "history", "observed", "refused"):
        assert internal not in answers


def test_the_scope_holds():
    town_server = make(scope=mq.Scope(town="gloucester-ma"))
    assert town_server.answer()["towns"][0]["town"] == "gloucester-ma"
    for ask in ({"town": "salem-ma"}, {"town": "Salem", "state": "ma"}):
        with pytest.raises(mq.QueryError, match="answers only about the town gloucester-ma"):
            town_server.answer(**ask)
    with pytest.raises(mq.QueryError, match="gloucester-ma isn't in CT"):
        town_server.answer(state="ct")
    # A town's server reads only its own files, not the network's town list.
    reader = CoverageReader()
    make(reader, mq.Scope(town="gloucester-ma")).answer()
    assert ("network", "/sitemap.xml") not in reader.reads
    with pytest.raises(mq.QueryError, match="answers only about the towns in MA"):
        make(scope=mq.Scope(state="ma")).answer(state="ct")
    # A state's server answers about its state, given or not.
    ct = make(CoverageReader(urls={HOST + "ct.json": json.dumps(state_file(
        town("0900108420", "Bristol", "held", 60000, site="https://bristol-ct.publick.org", sources=[HELD]),
        state="CT"))}), scope=mq.Scope(state="ct"))
    assert ct.answer(state="ct")["towns"][0]["town"] == "bristol-ct"
    assert ct.answer(town="Bristol")["towns"][0]["town"] == "bristol-ct"


def test_populations_by_the_names_these_tools_give():
    assert make().populations("ma") == {"gloucester-ma": 30000, "salem-ma": 44000}
    assert make(CoverageReader(urls={})).populations("ma") == {}


def test_server_has_the_coverage_tool():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(CoverageReader(), mq.Scope())) as client:
            assert "archive_coverage" in client.instructions
            tools = {t.name: t for t in (await client.list_tools()).tools}
            tool = tools["archive_coverage"]
            assert tool.annotations.read_only_hint and tool.annotations.title == "What the archive holds"
            got = await client.call_tool("archive_coverage", {"town": "Salem", "state": "ma"})
            assert got.structured_content["towns"][0]["status"] == "blocked"
            missing = await client.call_tool("archive_coverage", {"state": "nh"})
            assert missing.is_error and "hasn't published" in missing.content[0].text
        async with Client(build_server(CoverageReader(), mq.Scope(town="gloucester-ma"))) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert "every municipality" not in tools["archive_coverage"].description
            got = await client.call_tool("archive_coverage", {})
            assert got.structured_content["towns"][0]["town"] == "gloucester-ma"

    asyncio.run(run())


def test_a_name_many_share_gives_the_first_and_says_how_many_more(monkeypatch):
    monkeypatch.setattr(cq, "MAX_MATCHES", 2)
    many = state_file(*[town(f"42{n:08d}", "Washington", "held", sources=[HELD]) for n in range(3)], state="PA")
    reader = CoverageReader(urls={HOST + "pa.json": json.dumps(many)})
    got = make(reader).answer(town="Washington", state="pa")
    assert len(got["towns"]) == 2 and got["more"]["towns"] == 1
    # Only the towns given have their detail files read.
    assert sum(1 for u in reader.fetched if u.startswith(HOST + "pa/")) == 2


def test_a_states_file_is_parsed_once_while_the_reader_keeps_it(monkeypatch):
    body = json.dumps(MA).encode()

    class Keeping(CoverageReader):
        def fetch(self, url):
            self.fetched.append(url)
            return body

    coverage = make(Keeping())
    checks = []
    original = cq.ac.validate_public
    monkeypatch.setattr(cq.ac, "validate_public", lambda doc: checks.append(1) or original(doc))
    coverage.answer(state="ma")
    coverage.answer(state="ma", status="held")
    assert len(checks) == 1


def test_a_detail_file_of_another_version_isnt_read():
    reader = CoverageReader(urls={HOST + "ma.json": json.dumps(MA),
                                  HOST + "ma/2500926150.json": json.dumps({**DETAIL, "version": 2})})
    assert make(reader).answer(town="gloucester-ma")["towns"][0]["boards"] is None
