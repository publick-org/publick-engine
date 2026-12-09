"""pipeline/meetings_query.py and pipeline/meetings_mcp.py, over a reader that serves made-up towns' files."""

import asyncio
import json
from datetime import date

import pytest

from pipeline import meetings_query as mq


def export(name, state, abbr, meetings):
    slug = f"{name.lower()}-{abbr}"
    return {"format": "publick-meetings", "version": 1, "documentation": f"https://{slug}.publick.org/data/",
            "town": {"name": name, "state": state, "state_abbr": abbr.upper(), "site": f"https://{slug}.publick.org/"},
            "built_at": "2026-12-09T07:00:00-05:00", "license": {"name": "CC BY 4.0"}, "meetings": meetings}


def meeting(id, day, board, headline=None, decisions=(), status="scheduled"):
    minutes = None
    if headline:
        minutes = {"url": f"https://town.example/minutes/{id}.pdf", "saved_copy_url": f"https://files.example/{id}.pdf",
                   "summary": {"headline": headline, "summary": headline,
                               "decisions": [{"kind": k, "text": t} for k, t in decisions], "ai_generated": True}}
    return {"id": id, "url": f"https://x.publick.org/meetings/{day}-{board.lower().replace(' ', '-')}/",
            "board": board, "title": board, "date": day, "start_time": "19:00", "status": status, "special": False,
            "location": {"name": "City Hall", "address": None, "description": None}, "remote_url": None,
            "correction": None, "agenda": None, "minutes": minutes}


CSV_HEAD = "meeting_date,board,kind,decision,meeting_url,minutes_url,source,recording_url\n"


class FakeReader:
    def __init__(self):
        self.reads = []
        self.files = {
            ("gloucester-ma", mq.MEETINGS_PATH): json.dumps(export("Gloucester", "Massachusetts", "ma", [
                meeting("1", "2026-12-08", "Planning Board", "Discussed short-term rentals.",
                        [("decided", "Approved the short-term rental ordinance, 5-2.")]),
                meeting("2", "2026-12-10", "City Council"),
                meeting("3", "2026-12-12", "Licensing Board", status="cancelled"),
                meeting("4", "2027-02-01", "City Council"),
            ])),
            ("gloucester-ma", mq.DECISIONS_PATH): CSV_HEAD
                + "2026-12-08,Planning Board,decided,\"Approved the short-term rental ordinance, 5-2.\",https://g/m/1/,https://town/1.pdf,minutes,\n",
            ("salem-ma", mq.DECISIONS_PATH): CSV_HEAD
                + "2026-11-02,City Council,decided,Accepted the PFAS settlement.,https://s/m/1/,https://town/s.pdf,minutes,\n",
            ("bristol-ct", mq.DECISIONS_PATH): CSV_HEAD
                + "2026-10-02,City Council,decided,Joined the PFAS settlement.,https://b/m/1/,,agenda,\n",
        }

    def towns(self):
        return [mq.Town(s, f"https://{s}.publick.org/") for s in ("bristol-ct", "gloucester-ma", "salem-ma")]

    def read(self, town, path):
        self.reads.append((town.slug, path))
        try:
            return self.files[(town.slug, path)].encode()
        except KeyError:
            raise FileNotFoundError(path) from None


def make(scope=mq.Scope()):
    return mq.Meetings(FakeReader(), scope, today=date(2026, 12, 9))


def test_upcoming_is_from_today_and_keeps_cancelled_marked():
    got = make().upcoming("gloucester-ma", days=7)
    assert [(m["id"], m["status"]) for m in got["meetings"]] == [("2", "scheduled"), ("3", "cancelled")]
    assert got["town"]["name"] == "Gloucester"


def test_search_meetings_by_words_board_and_dates():
    m = make()
    assert [x["id"] for x in m.search_meetings("gloucester-ma", text="short-term rental")["meetings"]] == ["1"]
    assert [x["id"] for x in m.search_meetings("gloucester-ma", board="council")["meetings"]] == ["4", "2"]
    assert [x["id"] for x in m.search_meetings("gloucester-ma", date_from="2027-01-01")["meetings"]] == ["4"]
    with pytest.raises(mq.QueryError):
        m.search_meetings("gloucester-ma", date_from="December")


def test_get_meeting_by_id_or_address_labels_the_summary():
    m = make()
    got = m.get_meeting("gloucester-ma", "1")["meeting"]
    assert got["minutes"]["summary"]["note"] == mq.SUMMARY_NOTE
    assert m.get_meeting("gloucester-ma", got["url"])["meeting"]["id"] == "1"
    with pytest.raises(mq.QueryError):
        m.get_meeting("gloucester-ma", "nope")


def test_search_decisions_across_a_state_reads_only_its_towns():
    m = make()
    got = m.search_decisions("pfas", state="ma")
    assert [d["town"] for d in got["decisions"]] == ["salem-ma"]
    assert all(slug.endswith("-ma") for slug, _ in m.reader.reads)
    assert [d["town"] for d in m.search_decisions("PFAS settlement")["decisions"]] == ["salem-ma", "bristol-ct"]
    with pytest.raises(mq.QueryError):
        m.search_decisions("  ")


def test_search_decisions_refuses_too_many_towns(monkeypatch):
    monkeypatch.setattr(mq, "MAX_TOWNS_PER_SEARCH", 2)
    with pytest.raises(mq.QueryError, match="name a state or a town"):
        make().search_decisions("pfas")


def test_a_town_scope_answers_only_about_that_town():
    m = make(mq.Scope(town="gloucester-ma"))
    assert [t.slug for t in m.towns()] == ["gloucester-ma"]
    assert m.upcoming(None)["town"]["name"] == "Gloucester"
    assert [d["town"] for d in m.search_decisions("rental")["decisions"]] == ["gloucester-ma"]
    assert m.towns("ma")
    for ask in (lambda: m.upcoming("salem-ma"), lambda: m.towns("ct"), lambda: m.search_decisions("x", town="salem-ma")):
        with pytest.raises(mq.QueryError, match="only about"):
            ask()


def test_a_state_scope_answers_only_about_its_towns():
    m = make(mq.Scope(state="ma"))
    assert [t.slug for t in m.towns()] == ["gloucester-ma", "salem-ma"]
    assert [d["town"] for d in m.search_decisions("pfas")["decisions"]] == ["salem-ma"]
    with pytest.raises(mq.QueryError, match="only about"):
        m.towns("ct")


def test_unknown_town_and_unpublished_data():
    m = make()
    with pytest.raises(mq.QueryError, match="No town"):
        m.upcoming("nowhere-ma")
    with pytest.raises(mq.QueryError, match="doesn't publish"):
        m.upcoming("salem-ma")


def test_today_is_the_towns_own_date():
    m = mq.Meetings(FakeReader())
    assert m.today({"built_at": "2026-12-09T07:00:00-05:00"}) is not None
    assert m.today({}) is not None


@pytest.mark.parametrize("host,path,scope", [
    ("publick.org", "/mcp", mq.Scope()),
    ("publick.org", "/mcp/", mq.Scope()),
    ("publick.org", "/mcp/MA", mq.Scope(state="ma")),
    ("publick.org", "/mcp/gloucester-ma", mq.Scope(town="gloucester-ma")),
    ("gloucester-ma.publick.org", "/mcp", mq.Scope(town="gloucester-ma")),
    ("south-kingstown-ri.publick.org:443", "/mcp", mq.Scope(town="south-kingstown-ri")),
])
def test_scope_for_request(host, path, scope):
    assert mq.scope_for_request(host, path) == scope


@pytest.mark.parametrize("host,path", [
    ("publick.org", "/mcp/ma/extra"),
    ("example.com", "/mcp"),
    ("gloucester-ma.publick.org", "/mcp/ma"),
    ("files.publick.org", "/mcp"),
])
def test_scope_for_request_refuses(host, path):
    with pytest.raises(mq.QueryError):
        mq.scope_for_request(host, path)


def test_town_from_sitemap_addresses():
    assert mq.town_from_site("https://bristol-ct.publick.org/sitemap.xml", "publick.org").slug == "bristol-ct"
    assert mq.town_from_site("https://publick.org/sitemap-home.xml", "publick.org") is None
    assert mq.town_from_site("https://evil.org/x", "publick.org") is None


def test_site_reader_lists_towns_from_the_sitemap_index_and_caches():
    class Response:
        def __init__(self, body, status=200):
            self.content, self.status_code = body, status

        def raise_for_status(self):
            pass

    class Session:
        headers = {}
        calls = []

        def get(self, url, timeout):
            self.calls.append(url)
            return Response(b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
              <sitemap><loc>https://publick.org/sitemap-home.xml</loc></sitemap>
              <sitemap><loc>https://salem-ma.publick.org/sitemap.xml</loc></sitemap>
              <sitemap><loc>https://bristol-ct.publick.org/sitemap.xml</loc></sitemap></sitemapindex>""")

    session = Session()
    reader = mq.SiteReader(session=session)
    assert [t.slug for t in reader.towns()] == ["bristol-ct", "salem-ma"]
    reader.towns()
    assert session.calls == ["https://publick.org/sitemap.xml"]


def test_server_tools_are_read_only_and_scoped():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(FakeReader(), mq.Scope(state="ma"))) as client:
            tools = (await client.list_tools()).tools
            assert {t.name for t in tools} == {"list_towns", "upcoming_meetings", "search_meetings",
                                               "get_meeting", "search_decisions"}
            assert all(t.title and t.annotations.read_only_hint for t in tools)
            assert all(len(t.name) <= 64 for t in tools)
            listed = await client.call_tool("list_towns", {})
            assert [t["town"] for t in listed.structured_content["towns"]] == ["gloucester-ma", "salem-ma"]
            found = await client.call_tool("search_decisions", {"text": "pfas"})
            assert [d["town"] for d in found.structured_content["decisions"]] == ["salem-ma"]
            refused = await client.call_tool("upcoming_meetings", {"town": "bristol-ct"})
            assert refused.is_error and "only about" in refused.content[0].text

    asyncio.run(run())
