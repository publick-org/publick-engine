"""The meetings MCP server's list_changes (pipeline/changes_query.py), over made-up feeds."""

import asyncio
import json
import time

import pytest

from pipeline import meetings_query as mq
from pipeline.archive_query import Archive
from pipeline.changes_query import Changes, parse_since

FILES = "https://files.example.org"
DOCS = "https://docs.example.org"


def site_feed(*changes, complete_after="2026-11-18T00:00:00-05:00"):
    return json.dumps({"format": "publick-changes", "version": 1, "updated": "2026-12-18T06:00:00-05:00",
                       "complete_after": complete_after, "changes": list(changes)})


def archive_feed(*changes, complete_after="2026-11-18T00:00:00+00:00"):
    return json.dumps({"format": "publick-archive-changes", "version": 1, "updated": "2026-12-18T09:00:00+00:00",
                       "complete_after": complete_after, "changes": list(changes)})


def change(at, kind="listed", meeting="m1", **more):
    return {"at": at, "kind": kind, "meeting": meeting, **more}


def export(slug):
    return json.dumps({"format": mq.EXPORT_FORMAT, "version": 1, "built_at": "2026-12-18T06:00:00-05:00",
                       "meetings": [{"id": "m1", "date": "2026-12-16",
                                     "agenda": {"saved_copy_url": f"{DOCS}/{slug}/2026/agenda.pdf"}}]})


class Reader:
    """The server's Reader, with every file made up here: (slug, path) for a site's, a URL for the others."""
    network_host = "publick.org"
    scheme = "https"
    archive_only = False

    def __init__(self, towns=("gloucester-ma", "salem-ma", "bristol-ct"), files=None, archive_only_towns=()):
        self.files = FILES
        self._towns = [mq.Town(s, f"https://{s}.publick.org/") for s in towns]
        self._towns += [mq.Town(s, "", f"{DOCS}/{s}/archive/") for s in archive_only_towns]
        self.bodies = dict(files or {})
        self.reads = []

    def towns(self):
        return list(self._towns)

    def _body(self, key):
        self.reads.append(key)
        body = self.bodies.get(key)
        if body is None:
            raise FileNotFoundError(str(key))
        if isinstance(body, Exception):
            raise body
        if callable(body):
            return body()
        return body.encode()

    def read(self, town, path):
        if not town.site:
            raise FileNotFoundError(town.slug)
        return self._body((town.slug, path))

    def fetch(self, url):
        return self._body(url)

    def decisions(self, towns):
        return [], []


def make(reader, scope=mq.Scope(), **kwargs):
    meetings = mq.Meetings(reader, scope)
    return Changes(meetings, Archive(meetings), **kwargs)


def gloucester(**more):
    return {("gloucester-ma", "/data/meetings.json"): export("gloucester-ma"),
            ("gloucester-ma", "/data/changes.json"): site_feed(
                change("2026-12-17T19:30:00-05:00", "document", document_kind="minutes", document="a" * 64),
                change("2026-12-16T10:00:00-05:00", "listed", meeting="m2"),
                change("2026-12-01T09:00:00-05:00", "listed", meeting="m0")),
            f"{DOCS}/gloucester-ma/archive/changes.json": archive_feed(
                change("2026-12-18T01:00:00+00:00", "minutes", meeting=None, document="b" * 64),
                change("2026-12-17T00:00:00+00:00", "agenda", meeting=None, document="c" * 64)),
            **more}


def test_since_is_a_date_from_its_start_in_utc_or_a_time_with_its_offset():
    assert parse_since("2026-12-16").isoformat() == "2026-12-16T00:00:00+00:00"
    assert parse_since("2026-12-16T14:00:00-05:00").utcoffset().total_seconds() == -5 * 3600
    assert parse_since("2026-12-16T19:00:00Z").isoformat() == "2026-12-16T19:00:00+00:00"
    for bad, said in [(None, "since:"), ("", "since:"), ("yesterday", "isn't a date"),
                      ("2026-12-16T14:00:00", "no offset")]:
        with pytest.raises(mq.QueryError, match=said):
            parse_since(bad)


def test_a_towns_changes_from_both_feeds_oldest_first_compared_across_offsets():
    got = make(Reader(files=gloucester())).answer("gloucester-ma", since="2026-12-16")
    # 2026-12-17T00:00Z (archive) comes before 2026-12-17T19:30-05:00 (site), and after 12-16 10:00-05:00.
    assert [(c["source"], c["kind"]) for c in got["changes"]] == [
        ("site", "listed"), ("archive", "agenda"), ("site", "document"), ("archive", "minutes")]
    assert all(c["town"] == "gloucester-ma" for c in got["changes"])
    assert got["since"] == "2026-12-16T00:00:00+00:00" and got["more"] is False and got["next_since"] is None
    assert [(f["source"], f["url"]) for f in got["feeds"]] == [
        ("site", "https://gloucester-ma.publick.org/data/changes.json"),
        ("archive", f"{DOCS}/gloucester-ma/archive/changes.json")]
    assert not any(f.get("incomplete") for f in got["feeds"])
    assert not any("incomplete" in n for n in got["notes"])


def test_a_page_ends_after_a_group_of_changes_at_one_moment_and_next_since_goes_on():
    same = "2026-12-17T12:00:00-05:00"
    files = {("gloucester-ma", "/data/meetings.json"): export("gloucester-ma"),
             ("gloucester-ma", "/data/changes.json"): site_feed(
                 change("2026-12-18T08:00:00-05:00", meeting="m9"),
                 change(same, meeting="m3"), change(same, meeting="m4"), change(same, meeting="m5"),
                 change("2026-12-17T08:00:00-05:00", meeting="m1"))}
    changes = make(Reader(files=files))
    got = changes.answer("gloucester-ma", since="2026-12-17", limit=2)
    # Cut at 2, the page would end inside the group at noon: it takes the group whole.
    assert [c["meeting"] for c in got["changes"]] == ["m1", "m3", "m4", "m5"]
    assert got["more"] is True and got["next_since"] == "2026-12-17T12:00:00-05:00" and got["total"] == 5
    after = changes.answer("gloucester-ma", since=got["next_since"], limit=2)
    assert [c["meeting"] for c in after["changes"]] == ["m9"] and after["more"] is False


def test_a_since_before_a_feeds_complete_after_is_marked_incomplete():
    got = make(Reader(files=gloucester())).answer("gloucester-ma", since="2026-11-01")
    assert all(f["incomplete"] for f in got["feeds"])
    assert any("search_meetings or search_documents with date_from" in n for n in got["notes"])


def test_a_missing_or_bad_feed_is_noted_and_the_other_still_read():
    files = gloucester()
    del files[f"{DOCS}/gloucester-ma/archive/changes.json"]
    files[("gloucester-ma", "/data/changes.json")] = json.dumps({"format": "something-else", "version": 1})
    got = make(Reader(files=files)).answer("gloucester-ma", since="2026-12-16")
    assert got["changes"] == []
    site, archive = got["feeds"]
    assert "format this server doesn't read" in site["note"] and "not published yet" in archive["note"]
    files[("gloucester-ma", "/data/changes.json")] = mq.ReadError("it answered 503")
    files[f"{DOCS}/gloucester-ma/archive/changes.json"] = archive_feed(
        change("2026-12-17T00:00:00+00:00", "agenda"), {"at": "2026-12-17T00:00:00"}, "not a change")
    got = make(Reader(files=files)).answer("gloucester-ma", since="2026-12-16")
    assert "couldn't be read just now" in got["feeds"][0]["note"]
    assert [c["kind"] for c in got["changes"]] == ["agenda"] and got["feeds"][1]["unreadable"] == 2


def test_an_archive_only_towns_archive_feed_alone_and_a_town_with_no_archive():
    files = {f"{DOCS}/rockport-ma/archive/changes.json": archive_feed(change("2026-12-17T00:00:00+00:00", "minutes"))}
    got = make(Reader(files=files, archive_only_towns=["rockport-ma"])).answer("rockport-ma", since="2026-12-16")
    assert [f["source"] for f in got["feeds"]] == ["archive"] and len(got["changes"]) == 1
    files = gloucester()
    files[("gloucester-ma", "/data/meetings.json")] = json.dumps(
        {"format": mq.EXPORT_FORMAT, "version": 1, "meetings": []})
    got = make(Reader(files=files)).answer("gloucester-ma", since="2026-12-16")
    assert "its archive can't be found" in got["feeds"][1]["note"] and len(got["changes"]) == 2


def test_the_scope_holds():
    reader = Reader(files=gloucester())
    one = make(reader, mq.Scope(town="gloucester-ma"))
    assert one.answer(None, since="2026-12-16")["town"] == "gloucester-ma"
    with pytest.raises(mq.QueryError, match="only about"):
        one.answer("salem-ma", since="2026-12-16")
    with pytest.raises(mq.QueryError, match="isn't in CT"):
        one.answer(None, state="ct", since="2026-12-16")
    with pytest.raises(mq.QueryError, match="only about"):
        make(reader, mq.Scope(state="ma")).answer(None, state="ct", since="2026-12-16")
    with pytest.raises(mq.QueryError, match="Name a town"):
        make(reader).answer(None, since="2026-12-16")
    # since is checked before anything is read.
    reader.reads.clear()
    with pytest.raises(mq.QueryError, match="since"):
        make(reader).answer("gloucester-ma", since="soon")
    assert reader.reads == []


def index(*towns, state="ma"):
    return json.dumps({"format": "publick-changes-index", "version": 1, "state": state,
                       "built_at": "2026-12-18T09:30:00+00:00", "towns": list(towns)})


def indexed(slug, latest, archive=True, unread=None):
    feeds = [{"kind": "site", "url": f"https://{slug}.publick.org/data/changes.json", "latest": latest}]
    if archive:
        feeds.append({"kind": "archive", "url": f"{DOCS}/{slug}/archive/changes.json", "latest": latest})
    if unread:
        feeds[0] = {"kind": "site", "url": feeds[0]["url"], "unread": unread}
    return {"town": slug, "latest": latest, "feeds": feeds}


def test_a_states_changes_read_only_the_towns_the_index_says_changed():
    files = gloucester(**{
        f"{FILES}/coverage/changes/ma.json": index(
            indexed("gloucester-ma", "2026-12-18T01:00:00+00:00"),
            indexed("salem-ma", "2026-12-10T00:00:00+00:00"),
            indexed("bristol-ct", "2026-12-18T00:00:00+00:00"),  # another state's: not this one's
            indexed("lynn-ma", "2026-12-18T00:00:00+00:00"),  # not a covered town
        )})
    reader = Reader(files=files)
    got = make(reader).answer(None, state="ma", since="2026-12-16")
    assert {c["town"] for c in got["changes"]} == {"gloucester-ma"} and len(got["changes"]) == 4
    assert got["state"] == "ma" and got["towns_read"] == 1 and got["towns_unchanged"] == 1
    assert got["index_built_at"] == "2026-12-18T09:30:00+00:00" and "towns_not_read" not in got
    # The archive's feed is read from the index's address, without the town's export.
    assert ("gloucester-ma", "/data/meetings.json") not in reader.reads
    assert not any(isinstance(r, tuple) and r[0] == "salem-ma" for r in reader.reads)
    assert {f["town"] for f in got["feeds"]} == {"gloucester-ma"}
    assert any("index_built_at" in n for n in got["notes"])


def test_a_state_reads_at_most_its_share_of_towns_newest_first_and_names_the_rest():
    towns = [f"t{i}-ma" for i in range(5)]
    files = {f"{FILES}/coverage/changes/ma.json": index(
        *[indexed(t, f"2026-12-1{i}T00:00:00+00:00", archive=False) for i, t in enumerate(towns)])}
    for i, t in enumerate(towns):
        files[(t, "/data/changes.json")] = site_feed(change(f"2026-12-1{i}T00:00:00+00:00"))
    got = make(Reader(towns=towns, files=files), max_towns=2).answer(None, state="ma", since="2026-12-11")
    assert [c["town"] for c in got["changes"]] == ["t3-ma", "t4-ma"]
    assert got["towns_not_read"] == [{"town": "t2-ma", "latest": "2026-12-12T00:00:00+00:00"}]
    assert "towns_not_read" in got["notes"][0]
    # Every read town's changes are on the page, but t2-ma's aren't: there's more, by town.
    assert got["more"] is True
    # The index gives no archive feed for them: each says its archive's wasn't read.
    assert [f["note"] for f in got["feeds"] if f["source"] == "archive"] == [
        "not in the state's changes index: not read here. Ask for the town by name for its archive's changes."] * 2


def test_a_state_notes_an_archive_feed_it_cant_read_and_keeps_its_own_fields():
    entry = indexed("gloucester-ma", "2026-12-18T01:00:00+00:00")
    entry["feeds"][1]["url"] = "http://elsewhere.example.org/changes.json"
    files = gloucester(**{f"{FILES}/coverage/changes/ma.json": index(entry)})
    files["gloucester-ma", "/data/changes.json"] = site_feed(
        change("2026-12-17T19:30:00-05:00", town=5, source=None, _at="soon"))
    reader = Reader(files=files)
    got = make(reader).answer(None, state="ma", since="2026-12-16")
    assert [(c["town"], c["source"]) for c in got["changes"]] == [("gloucester-ma", "site")]
    assert "_at" not in got["changes"][0]
    archive = [f for f in got["feeds"] if f["source"] == "archive"]
    assert archive[0]["note"].startswith("listed in the state's changes index at an address this server doesn't read")
    assert "http://elsewhere.example.org/changes.json" not in reader.reads


def test_a_state_stops_reading_when_its_time_is_up():
    def slow():
        time.sleep(0.5)
        return site_feed(change("2026-12-17T00:00:00+00:00")).encode()

    files = {f"{FILES}/coverage/changes/ma.json": index(indexed("salem-ma", "2026-12-17T00:00:00+00:00",
                                                                archive=False)),
             ("salem-ma", "/data/changes.json"): slow}
    got = make(Reader(towns=["salem-ma"], files=files), read_seconds=0.05).answer(None, state="ma", since="2026-12-16")
    assert got["changes"] == [] and got["towns_read"] == 0
    assert got["towns_not_read"] == [{"town": "salem-ma", "latest": "2026-12-17T00:00:00+00:00"}]


def test_a_town_the_index_couldnt_read_is_read_and_one_without_a_feed_isnt():
    files = gloucester(**{f"{FILES}/coverage/changes/ma.json": index(
        {**indexed("gloucester-ma", None, archive=False, unread="ReadTimeout"), "latest": None},
        {**indexed("salem-ma", None, archive=False, unread="HTTP 404"), "latest": None})})
    reader = Reader(files=files)
    got = make(reader).answer(None, state="ma", since="2026-12-16")
    assert got["towns_read"] == 1 and got["towns_unchanged"] == 1
    assert {c["town"] for c in got["changes"]} == {"gloucester-ma"}


def test_a_states_index_missing_or_in_another_format():
    with pytest.raises(mq.QueryError, match="hasn't published MA's changes index"):
        make(Reader()).answer(None, state="ma", since="2026-12-16")
    files = {f"{FILES}/coverage/changes/ma.json": index(state="ct")}
    with pytest.raises(mq.ReadError, match="format this server doesn't read"):
        make(Reader(files=files)).answer(None, state="ma", since="2026-12-16")


def test_the_server_has_list_changes():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(Reader(files=gloucester()), mq.Scope(state="ma"))) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            tool = tools["list_changes"]
            assert tool.annotations.read_only_hint and tool.input_schema["required"] == ["since"]
            got = await client.call_tool("list_changes", {"town": "gloucester-ma", "since": "2026-12-16"})
            assert len(got.structured_content["changes"]) == 4
            refused = await client.call_tool("list_changes", {"town": "gloucester-ma", "since": "later"})
            assert refused.is_error and "since" in refused.content[0].text

    asyncio.run(run())
