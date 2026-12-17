"""search_documents by state (pipeline/archive_query.py search_state()): through the state search function, with a
made-up Lambda client, and town by town where the function can't answer."""

import asyncio
import io
import json
import threading
import time

import pytest

from pipeline import archive_query as aq
from pipeline import document_search as ds
from pipeline import meetings_query as mq
from pipeline import state_search_lambda
from tests.test_document_search import SearchReader

SHA = "1" * 64


def row(town, date, sha=SHA, kind="minutes", meeting=None, **more):
    return {"town": town, "sha256": sha, "key": f"{meeting or date}|{kind}|x", "meeting": meeting or f"m-{date}",
            "kind": kind, "date": date, "board": "Planning Board", "title": "Planning Board Meeting",
            "record": f"https://town.example/{town}/{date}.pdf", "copy": f"archive/pdf/{sha}.pdf", "text_from": "ocr",
            "source": "archive", "ocr_pages": [3, 4], "converted_from": None, "excerpt": "the «rental» bylaw", **more}


class FakeLambda:
    """A Lambda client whose state search function answers as given: a dict, an exception, FunctionError, or slowly."""

    def __init__(self, answer=None, error=None, function_error=False, delay=0.0):
        self.answer = answer if answer is not None else {"total": 0, "results": []}
        self.error, self.function_error, self.delay = error, function_error, delay
        self.events = []

    def invoke(self, FunctionName, InvocationType, Payload):  # noqa: N803 - boto3's names
        assert FunctionName == "state-search" and InvocationType == "RequestResponse"
        self.events.append(json.loads(Payload))
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        body = self.answer if isinstance(self.answer, bytes) else json.dumps(self.answer).encode()
        return {"StatusCode": 200, "Payload": io.BytesIO(body),
                **({"FunctionError": "Unhandled"} if self.function_error else {})}


class Populations:
    def __init__(self, people=None):
        self.people = people or {}

    def populations(self, state):
        return self.people


class StateReader(SearchReader):
    """SearchReader (gloucester-ma with its search file, salem-ma with no files), with more towns listed in MA."""

    def __init__(self, more=(), **kwargs):
        super().__init__(**kwargs)
        self.more = list(more)

    def towns(self):
        return sorted(super().towns() + [mq.Town(s, f"https://{s}.publick.org/") for s in self.more],
                      key=lambda t: t.slug)


def make(client=None, function="state-search", reader=None, scope=mq.Scope(), people=None, tmp_path=None,
         seconds=aq.STATE_SEARCH_SECONDS):
    reader = reader or StateReader()
    meetings = mq.Meetings(reader, scope)
    files = ds.SearchFiles(reader, tmp_path / "cache") if tmp_path else None
    return aq.Archive(meetings, search_files=files, coverage=Populations(people),
                      state_search=aq.StateSearch(function, client=client, seconds=seconds))


def test_a_state_is_searched_at_once_through_the_function():
    client = FakeLambda({"total": 2, "results": [row("salem-ma", "2026-12-01"), row("gloucester-ma", "2026-11-03")]})
    got = make(client).search(None, "rental", board="planning", kind="Minutes", date_from="2026-01-01",
                              date_to="2026-12-31", limit=5, sort="best match", state="MA")
    (event,) = client.events
    assert event == {"state": "ma", "query": "rental", "towns": ["gloucester-ma", "salem-ma"], "kind": "minutes",
                     "start": "2026-01-01", "end": "2026-12-31", "board": "planning", "sort": "best match",
                     "limit": 5, "seconds": aq.STATE_FUNCTION_SECONDS, "town_limit": aq.BY_TOWN_LIMIT}
    assert got["state"] == "MA" and got["towns"] == 2 and got["count"] == 2
    assert got["full_text"]["searched"] is True and got["full_text"]["sort"] == "best match"
    assert "partial" not in got
    # The function's order is the answer's.
    assert [d["town"] for d in got["documents"]] == ["salem-ma", "gloucester-ma"]
    d = got["documents"][0]
    assert d == {"town": "salem-ma", "document": SHA, "date": "2026-12-01", "board": "Planning Board",
                 "title": "Planning Board Meeting", "kind": "minutes", "meeting": "m-2026-12-01",
                 "record": "https://town.example/salem-ma/2026-12-01.pdf", "text_read_by": "OCR",
                 "source": "archive", "ocr_pages": {"read": 3, "of": 4}, "snippet": "the «rental» bylaw"}


def test_a_state_search_gives_each_town_with_a_match_where_the_function_does(monkeypatch):
    best = {k: v for k, v in row("salem-ma", "2026-03-01").items() if k not in ("town", "excerpt")}
    towns = [{"town": "salem-ma", "count": 7, "newest": "2026-12-01", "oldest": "2025-02-01", "best": best},
             {"town": "amesbury-ma", "count": 3, "newest": "2026-11-01", "oldest": "2026-01-01", "best": best},
             {"town": "gloucester-ma", "count": 1, "newest": "2026-11-03", "oldest": "2026-11-03", "best": {}}]
    client = FakeLambda({"total": 11, "results": [row("salem-ma", "2026-12-01")], "by_town": towns})
    got = make(client).search(None, "rental", state="ma")
    # Words, and no sort: best match first.
    assert client.events[0]["sort"] == "best match" and got["full_text"]["sort"] == "best match"
    # Only the towns these tools list, and only with a best match this reads.
    assert got["towns_matched"] == 1 and [t["town"] for t in got["by_town"]] == ["salem-ma"]
    salem = got["by_town"][0]
    assert (salem["count"], salem["newest"], salem["oldest"]) == (7, "2026-12-01", "2025-02-01")
    assert salem["best"]["document"] == SHA and salem["best"]["date"] == "2026-03-01"
    assert "town" not in salem["best"] and "snippet" not in salem["best"]
    assert "by_town gives each town" in got["note"]
    monkeypatch.setattr(aq, "BY_TOWN_LIMIT", 0)
    got = make(FakeLambda({"total": 11, "results": [], "by_town": towns})).search(None, "rental", state="ma")
    assert got["towns_matched"] == 1 and got["by_town"] == []


def test_a_function_from_an_earlier_release_gives_no_towns():
    client = FakeLambda({"total": 1, "results": [row("salem-ma", "2026-12-01")]})
    got = make(client).search(None, "rental", state="ma")
    assert "by_town" not in got and "towns_matched" not in got and "by_town" not in got["note"]
    assert client.events[0]["town_limit"] == aq.BY_TOWN_LIMIT


def test_the_function_counts_the_towns_past_those_it_gives():
    best = {k: v for k, v in row("salem-ma", "2026-03-01").items() if k not in ("town", "excerpt")}
    towns = [{"town": "salem-ma", "count": 7, "newest": "2026-12-01", "oldest": "2025-02-01", "best": best}]
    got = make(FakeLambda({"total": 11, "results": [], "by_town": towns, "towns_matched": 120})).search(
        None, "rental", state="ma")
    assert got["towns_matched"] == 120 and len(got["by_town"]) == 1


def test_a_count_at_the_cap_says_so():
    client = FakeLambda({"total": ds.MAX_MATCHES, "results": [row("salem-ma", "2026-12-01")]})
    got = make(client).search(None, "the", state="ma")
    assert got["count"] == ds.MAX_MATCHES and got["full_text"]["count_capped_at"] == ds.MAX_MATCHES


def test_only_the_towns_these_tools_list_are_given(monkeypatch):
    # An archive-only town is in the state's files; with the setting off these tools don't list it.
    client = FakeLambda({"total": 2, "results": [row("amesbury-ma", "2026-12-02"), row("salem-ma", "2026-12-01")]})
    got = make(client).search(None, "rental", state="ma")
    assert [d["town"] for d in got["documents"]] == ["salem-ma"]
    assert client.events[0]["towns"] == ["gloucester-ma", "salem-ma"]


def test_a_state_with_more_towns_than_one_search_names_goes_town_by_town(monkeypatch, tmp_path):
    monkeypatch.setattr(state_search_lambda, "MAX_TOWNS", 1)
    client = FakeLambda({"total": 2, "results": [row("amesbury-ma", "2026-12-02"), row("salem-ma", "2026-12-01")]})
    got = make(client, tmp_path=tmp_path).search(None, "rentals", state="ma")
    # Never asked for every town in its files, whose page and count would hold towns these tools don't list.
    assert client.events == []
    assert "more towns than one search names (2)" in got["full_text"]["why"]
    assert {d["town"] for d in got["documents"]} == {"gloucester-ma"}


def test_a_search_by_state_needs_words_and_a_state_these_tools_cover():
    client = FakeLambda()
    with pytest.raises(mq.QueryError, match="needs words"):
        make(client).search(None, "  ", state="ma")
    with pytest.raises(mq.QueryError, match="No towns in NH"):
        make(client).search(None, "rental", state="nh")
    with pytest.raises(mq.QueryError, match="two-letter code"):
        make(client).search(None, "rental", state="Massachusetts")
    with pytest.raises(mq.QueryError, match="answers only about the towns in CT"):
        make(client, scope=mq.Scope(state="ct")).search(None, "rental", state="ma")
    with pytest.raises(mq.QueryError, match="or a state"):
        make(client).search(None, "rental")
    assert client.events == []


def test_a_town_and_its_state_search_the_town(tmp_path):
    client = FakeLambda()
    archive = make(client, tmp_path=tmp_path)
    got = archive.search("gloucester-ma", "rentals", state="ma")
    assert got["town"] == "gloucester-ma" and got["full_text"]["searched"] is True and client.events == []
    with pytest.raises(mq.QueryError, match="gloucester-ma isn't in CT"):
        archive.search("gloucester-ma", "rentals", state="ct")
    # A town's server searches its own town for its state.
    town_server = make(client, scope=mq.Scope(town="gloucester-ma"), tmp_path=tmp_path)
    assert town_server.search(None, "rentals", state="ma")["town"] == "gloucester-ma" and client.events == []


@pytest.mark.parametrize("client, function, why", [
    (FakeLambda({"error": "the state's search took longer than 15 seconds", "reason": "too long"}), "state-search",
     "it answered with an error (too long)"),
    (FakeLambda({"errorMessage": "boom"}, function_error=True), "state-search", "it failed"),
    (FakeLambda(error=ConnectionError("down")), "state-search", "it couldn't be reached (ConnectionError)"),
    (FakeLambda(b"<html>"), "state-search", "its answer wasn't JSON"),
    (FakeLambda({"results": "x"}), "state-search", "its answer wasn't one this reads"),
    (FakeLambda(), None, "it isn't set up for this server"),
])
def test_where_the_function_cant_answer_the_state_is_searched_town_by_town(tmp_path, client, function, why):
    got = make(client, function=function, tmp_path=tmp_path).search(None, "rentals", state="ma", sort="best match")
    assert got["full_text"]["searched"] is False and got["full_text"]["sort"] == "newest"
    assert why in got["full_text"]["why"]
    # Gloucester is searched by its own search file; Salem has no files to read, and isn't counted searched.
    assert got["partial"]["towns_searched"] == ["gloucester-ma"] and got["partial"]["towns_not_searched"] == 1
    assert "Only part of MA was searched" in got["partial"]["why"]
    assert got["documents"] and {d["town"] for d in got["documents"]} == {"gloucester-ma"}
    # The same fields as through the function.
    assert not any("meeting_page" in d or "archive_copy" in d for d in got["documents"])


def test_an_or_search_leaves_a_function_from_an_earlier_release(tmp_path):
    """One that reads OR as a word answers wrongly, not with an error: the state is searched town by town."""
    old = FakeLambda({"total": 0, "results": []})
    got = make(old, tmp_path=tmp_path).search(None, "rentals OR wetlands", state="ma")
    assert got["full_text"]["searched"] is False and "reads OR as a word" in got["full_text"]["why"]
    assert got["partial"]["towns_searched"] == ["gloucester-ma"]
    new = FakeLambda({"total": 0, "results": [], "alternatives": True})
    assert make(new, tmp_path=tmp_path).search(None, "rentals OR wetlands", state="ma")["full_text"]["searched"]
    # Without OR, the earlier release's answer is read as before.
    assert make(old, tmp_path=tmp_path).search(None, "rentals", state="ma")["full_text"]["searched"]


def test_a_function_that_doesnt_answer_in_time_is_left(tmp_path):
    client = FakeLambda(delay=0.5)
    started = time.monotonic()
    got = make(client, tmp_path=tmp_path, seconds=0.1).search(None, "rentals", state="ma")
    assert time.monotonic() - started < 0.45
    assert "didn't answer within 0.1 seconds" in got["full_text"]["why"]
    assert got["partial"]["towns_searched"] == ["gloucester-ma"]


def by_town(archive, monkeypatch, answers, delays=None):
    """The archive's town-level search made up: each town's answer, or an exception, after its delay."""
    delays = delays or {}
    asked = []
    lock = threading.Lock()
    monkeypatch.setattr(archive, "export", lambda place: {"meetings": []})
    monkeypatch.setattr(archive, "base", lambda place, export: f"https://files.example.org/{place.slug}/archive/")

    def full_text(place, export, base, text, board, kind, start, end, sort, limit):
        with lock:
            asked.append(place.slug)
        assert sort == "newest"
        time.sleep(delays.get(place.slug, 0))
        found = answers.get(place.slug)
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(archive, "full_text", full_text)
    return asked


def town_answer(*documents):
    return {"count": len(documents), "documents": [{"document": SHA, "kind": k, "date": d, "meeting": m}
                                                    for d, m, k in documents]}


def test_town_by_town_is_bounded_and_takes_the_largest_towns_first(monkeypatch):
    towns = [f"town{n:02d}-ma" for n in range(12)]
    reader = StateReader(more=towns)
    people = {s: 1000 * n for n, s in enumerate(towns)}
    archive = make(FakeLambda(error=RuntimeError("x")), reader=reader, people=people)
    asked = by_town(archive, monkeypatch, {s: town_answer(("2026-12-01", "m", "minutes")) for s in towns})
    got = archive.search(None, "rentals", state="ma")
    largest = sorted(towns, key=lambda s: -people[s])[:aq.STATE_FALLBACK_TOWNS]
    assert sorted(asked) == sorted(largest) and len(asked) == aq.STATE_FALLBACK_TOWNS
    assert got["partial"]["towns_searched"] == sorted(largest)
    # Gloucester and Salem are listed too, with no population known: after the others.
    assert got["partial"]["towns_not_searched"] == len(towns) + 2 - aq.STATE_FALLBACK_TOWNS
    assert got["count"] == aq.STATE_FALLBACK_TOWNS


def test_town_by_town_ranks_newest_first_and_pages_as_a_town_does(monkeypatch):
    archive = make(FakeLambda(error=RuntimeError("x")), reader=StateReader(more=["lynn-ma"]))
    by_town(archive, monkeypatch, {
        "gloucester-ma": town_answer(("2026-12-08", "g1", "minutes"), ("2026-03-02", "g2", "agenda")),
        "salem-ma": town_answer(("2026-12-08", "s1", "agenda"), ("2026-12-08", "s1", "minutes")),
        "lynn-ma": mq.ReadError("down"),
    })
    got = archive.search(None, "rentals", state="ma", limit=3)
    assert [(d["town"], d["meeting"], d["kind"]) for d in got["documents"]] == [
        ("salem-ma", "s1", "agenda"), ("salem-ma", "s1", "minutes"), ("gloucester-ma", "g1", "minutes")]
    assert got["count"] == 4
    # A town that can't be read isn't counted searched.
    assert got["partial"]["towns_searched"] == ["gloucester-ma", "salem-ma"]


def test_town_by_town_stops_at_its_time(monkeypatch):
    monkeypatch.setattr(aq, "STATE_FALLBACK_SECONDS", 0.2)
    archive = make(FakeLambda(error=RuntimeError("x")), reader=StateReader())
    by_town(archive, monkeypatch, {"gloucester-ma": town_answer(("2026-12-08", "g1", "minutes")),
                                   "salem-ma": town_answer(("2026-12-09", "s1", "minutes"))},
            delays={"salem-ma": 3.0})
    started = time.monotonic()
    got = archive.search(None, "rentals", state="ma")
    # At least a second for the towns, whatever is left.
    assert time.monotonic() - started < 2.0
    assert got["partial"]["towns_searched"] == ["gloucester-ma"]
    assert [d["town"] for d in got["documents"]] == ["gloucester-ma"]


def test_the_whole_search_ends_inside_the_servers_deadline(monkeypatch):
    # The function's wait spends most of the time: the towns get what's left of STATE_TOTAL_SECONDS.
    monkeypatch.setattr(aq, "STATE_TOTAL_SECONDS", 1.5)
    archive = make(FakeLambda(delay=3.0), seconds=1.0, reader=StateReader())
    archive.coverage = type("Slow", (), {"populations": lambda self, st: time.sleep(5)})()
    by_town(archive, monkeypatch, {"gloucester-ma": town_answer(("2026-12-08", "g1", "minutes")),
                                   "salem-ma": town_answer(("2026-12-09", "s1", "minutes"))},
            delays={"salem-ma": 5.0})
    started = time.monotonic()
    got = archive.search(None, "rentals", state="ma")
    # The wait (1 s), then a second at least for the towns (the populations waited for a quarter of it).
    assert time.monotonic() - started < 2.6
    assert got["partial"]["towns_searched"] == ["gloucester-ma"]


def test_where_no_town_could_be_searched_it_says_so(monkeypatch):
    archive = make(FakeLambda(error=RuntimeError("x")), reader=StateReader())
    by_town(archive, monkeypatch, {"gloucester-ma": mq.ReadError("down"), "salem-ma": None})
    with pytest.raises(mq.QueryError, match="None of MA's towns could be searched just now"):
        archive.search(None, "rentals", state="ma")


def test_town_by_town_counts_to_the_cap(monkeypatch):
    archive = make(FakeLambda(error=RuntimeError("x")), reader=StateReader())
    by_town(archive, monkeypatch, {s: {"count": ds.MAX_MATCHES, "documents": []}
                                   for s in ("gloucester-ma", "salem-ma")})
    got = archive.search(None, "rentals", state="ma")
    assert got["count"] == ds.MAX_MATCHES and got["full_text"]["count_capped_at"] == ds.MAX_MATCHES


def test_the_functions_name_comes_from_the_setting(monkeypatch):
    monkeypatch.setenv(aq.STATE_SEARCH_ENV, " state-search ")
    assert aq.StateSearch.from_env().function == "state-search"
    monkeypatch.setenv(aq.STATE_SEARCH_ENV, "")
    assert aq.StateSearch.from_env().function is None


def test_server_searches_a_state(monkeypatch):
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline import meetings_mcp

    client = FakeLambda({"total": 1, "results": [row("salem-ma", "2026-12-01")]})

    async def run():
        async with Client(meetings_mcp.build_server(StateReader(), mq.Scope())) as mcp:
            tools = {t.name: t for t in (await mcp.list_tools()).tools}
            assert "state" in tools["search_documents"].input_schema["properties"]
            assert "every Publick town" in tools["search_documents"].description
            got = await mcp.call_tool("search_documents", {"text": "rental", "state": "ma"})
            assert got.structured_content["documents"][0]["town"] == "salem-ma"

    monkeypatch.setattr(aq.StateSearch, "from_env", classmethod(lambda cls: aq.StateSearch("state-search",
                                                                                         client=client)))
    asyncio.run(run())
    assert client.events[0]["towns"] == ["gloucester-ma", "salem-ma"]
