"""A town's search file read by the meetings MCP server (pipeline/document_search.py, archive_query.Archive.search)."""

import gzip
import json
import os
import sqlite3
import tempfile
from pathlib import Path

import pytest

from pipeline import archive_query as aq
from pipeline import document_search as ds
from pipeline import fulltext_index as fi
from pipeline import meetings_query as mq
from tests.test_archive_query import FILES, HELD_SHA, ArchiveReader

TX, ARCH = "e" * 64, "f" * 64


def search_file(entries, texts, built_at="2026-12-09T03:00:00-05:00") -> tuple[bytes, dict]:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "f.sqlite"
        digest = fi.digest(entries)
        fi.build(path, "gloucester-ma", entries, texts, built_at, digest)
        body = gzip.compress(path.read_bytes())
        size = path.stat().st_size
    return body, {"format": fi.FORMAT, "version": fi.VERSION, "digest": digest, "built_at": built_at,
                  "bytes": len(body), "database_bytes": size}


ENTRIES = [
    {"key": "1|minutes|held", "sha256": HELD_SHA, "text": "x", "meeting": "1", "kind": "minutes",
     "date": "2026-12-08", "board": "Planning Board", "title": "Planning Board", "held": "minutes/1-abc.pdf",
     "text_from": "layout", "source_url": "https://town.example/minutes/1.pdf"},
    {"key": "1|transcript|youtube-a", "sha256": TX, "text": "x", "meeting": "1", "kind": "transcript",
     "date": "2026-12-08", "board": "Planning Board", "title": "Planning Board", "held": "transcripts/youtube-a.txt",
     "text_from": "machine transcript", "source_url": "https://www.youtube.com/watch?v=a"},
    {"key": "m-2026-03-02|minutes|x", "sha256": ARCH, "text": "x", "meeting": "m-2026-03-02", "kind": "minutes",
     "date": "2026-03-02", "board": "Conservation Commission", "title": "Conservation Commission",
     "pdf": f"pdf/{ARCH}.pdf", "text_from": "ocr", "ocr_pages": [60, 75], "source_url": "https://town.example/c.pdf"},
]
TEXTS = {HELD_SHA: "The board voted 5-0 to recommend the short-term rentals ordinance.",
         TX: "[0:41:10] Councilor Beck: the rental ordinance goes to the council next.",
         ARCH: "Wetlands hearing. Rentals of the boathouse discussed. Order of conditions issued."}


class SearchReader(ArchiveReader):
    """ArchiveReader, with the town's search file beside its archive."""

    def __init__(self, body=None, about=None, **kwargs):
        super().__init__(**kwargs)
        if body is None:
            body, about = search_file(ENTRIES, TEXTS)
        self.binary = {FILES + "archive/" + ds.FILE: body}
        if about is not None:
            self.urls[FILES + "archive/" + ds.ABOUT] = json.dumps(about)
        self.downloads = []

    def stream(self, url):
        self.downloads.append(url)
        if url not in self.binary:
            raise FileNotFoundError(url)
        if isinstance(self.binary[url], Exception):
            raise self.binary[url]
        body = self.binary[url]
        yield body[:100]
        yield body[100:]


def make(reader, tmp_path, max_bytes=10_000_000):
    meetings = mq.Meetings(reader, mq.Scope())
    return aq.Archive(meetings, search_files=ds.SearchFiles(reader, tmp_path / "cache", max_bytes))


def test_match_query_takes_longer_words_as_starts_and_quoted_phrases_as_they_stand():
    assert ds.match_query("Short-term rental") == '"short"* AND "term"* AND "rental"*'
    assert ds.match_query("voted 5-0") == '"voted"* AND "5 0"'
    assert ds.match_query("' _") == '"_"'
    assert ds.match_query('NEAR(a b) or col:x ^y') == '"near"* AND "a" AND "b" AND "or" AND "col"* AND "x" AND "y"'
    assert ds.match_query("3.5% of $1,000,000") == '"3 5" AND "of" AND "1 000 000"'
    assert ds.match_query('"order of conditions" wetlands') == '"order of conditions" AND "wetlands"*'
    assert ds.match_query('" "') is None and ds.match_query(None) is None


def test_a_word_of_one_or_two_letters_is_matched_whole():
    assert ds.match_query("a th the") == '"a" AND "th" AND "the"*'
    assert ds.match_query("10 percent") == '"10" AND "percent"*'


def test_excerpts_mark_the_words_found_where_most_of_them_are():
    pattern = ds._pattern(ds.match_query('"public hearing" rental a 5-0'))
    text = "Agenda. The PUBLIC  hearing on rentals: voted 5-0, a motion."
    assert ds._excerpt(text, pattern) == "Agenda. The «PUBLIC hearing» on «rentals»: voted «5-0», «a» motion."
    # A common word near the start doesn't take the excerpt from where the vote is.
    vote = ds._pattern(ds.match_query("of 5-0"))
    text = "MINUTES OF THE BOARD " + "word " * 300 + "the motion of Smith passed 5-0 today " + "word " * 300
    excerpt = ds._excerpt(text, vote, width=40)
    assert "«of» Smith passed «5-0»" in excerpt and excerpt.startswith("…") and excerpt.endswith("…")
    # Cut back to whole words, and only whole matches marked.
    assert ds._excerpt("Bias was a rental here", ds._pattern(ds.match_query("a rental")), width=10) == \
        "…was «a» «rental» here"
    assert ds._excerpt("x" * 300 + " rental " + "y" * 300, pattern, width=10) is None  # not every term is there
    assert ds._excerpt("an area", ds._pattern('"a"')) is None  # a short word whole, not the start of "an"


def test_a_text_where_a_term_isnt_found_as_written_is_excerpted_by_the_index():
    query = ds.match_query("rentals board")
    texts = {1: "The board heard the rental ordinance.", 2: "No match here at all."}
    got = ds._excerpts(query, texts, deadline=float("inf"))
    assert "«rental»" in got[1] and "«board»" in got[1]
    assert got[2] == "No match here at all."  # the index doesn't match it either: its start
    late = ds._excerpts(query, {1: texts[1]}, deadline=0)
    assert late[1] == "The board heard the rental ordinance."  # past the deadline: its start, unmarked


def test_a_word_found_only_by_its_stem_is_excerpted_by_the_index(tmp_path):
    # "rentals" is searched as "rental"*: the transcript's "rental" is found, though not as written.
    got = make(SearchReader(), tmp_path).search("gloucester-ma", text="rentals")
    tx = next(d for d in got["documents"] if d["document"] == TX)
    assert "«rental»" in tx["snippet"]


def test_the_time_limit_is_cleared_and_other_errors_are_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "PROGRESS_STEPS", 1)
    body, _ = search_file(ENTRIES, TEXTS)
    path = tmp_path / "f.sqlite"
    path.write_bytes(gzip.decompress(body))
    db = sqlite3.connect(path)
    rows, total = ds.search(db, ds.match_query("rental"), None, None, None, [], "newest", 20, lambda w, b, t: True,
                            seconds=10)
    assert total == 3 and db.execute("SELECT 1").fetchone() == (1,)
    with pytest.raises(sqlite3.OperationalError):
        ds.search(db, '"rental" AND nocolumn:x', None, None, None, [], "newest", 20, lambda w, b, t: True)
    with pytest.raises(ds.SearchTooLong):
        ds.search(db, ds.match_query("rental"), None, None, None, [], "newest", 20, lambda w, b, t: True, seconds=-1)
    assert db.execute("SELECT count(*) FROM texts").fetchone() == (3,)  # the handler is gone after it


def test_a_search_past_its_time_is_stopped_and_the_town_searched_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "SEARCH_SECONDS", -1)
    monkeypatch.setattr(ds, "PROGRESS_STEPS", 1)
    got = make(SearchReader(), tmp_path).search("gloucester-ma", text="rental")
    assert not got["full_text"]["searched"] and "took longer than -1 seconds" in got["full_text"]["why"]


def test_match_query_takes_or_in_capitals_between_alternatives():
    assert ds.match_query('"data center" OR moratorium') == '("data center") OR ("moratorium"*)'
    assert ds.match_query("data center OR data centers") == '("data"* AND "center"*) OR ("data"* AND "centers"*)'
    assert ds.match_query('zoning OR') == '"zoning"*' and ds.match_query("OR") is None
    assert ds.match_query('"this OR that" OR b') == '("this or that") OR ("b")'  # OR inside quotes is a word
    assert ds.match_query("a OR a") == '"a"'
    many = " OR ".join(f"w{n}x" for n in range(12))
    # Only the first eight: never the rest joined to the last as words it must all have.
    assert [p.strip() for p in ds.alternatives(many)] == [f"w{n}x" for n in range(ds.MAX_ALTERNATIVES)]
    with pytest.raises(ValueError, match="at most 8 alternatives"):
        ds.match_query(many)
    assert ds.refused(" OR ".join("abc" for _ in range(9))) and not ds.refused("a OR b")
    assert ds.refused("x" * (ds.MAX_TEXT_CHARS + 1)) and not ds.refused("x" * ds.MAX_TEXT_CHARS)
    assert [p.strip() for p in ds.alternatives('a "b OR c" OR d')] == ['a "b OR c"', "d"]
    assert [p.strip() for p in ds.alternatives('a OR "b c')] == ["a", '"b c']  # an unclosed quote: the rest is in it


def test_search_words_are_capped_by_characters_and_by_words():
    sixteen = " ".join(f"w{n}x" for n in range(ds.MAX_WORDS))
    assert not ds.refused(sixteen) and ds.match_query(sixteen).count(" AND ") == ds.MAX_WORDS - 1
    assert "at most 16 words" in ds.refused(sixteen + " more")
    # The alternatives' words together, not each alternative's; OR between them isn't a word.
    eight = " OR ".join(f"w{n}x w{n}y" for n in range(ds.MAX_ALTERNATIVES))
    assert not ds.refused(eight) and "alternatives' (OR) together; this has 18" in ds.refused(eight + " w8x w8y")
    # A phrase's words, and a figure's parts, count as the words they are.
    assert "this has 17" in ds.refused('"' + sixteen + ' more"')
    assert ds.refused("1-2-3-4-5-6-7-8-9-10-11-12-13-14-15-16-17")
    # Where OR isn't read as alternatives, it's a word.
    words = " OR ".join(f"w{n}x" for n in range(9))
    assert "at most 8 alternatives" in ds.refused(words)
    assert "board takes at most 16 words; this has 17" in ds.refused(words, "board", False)
    assert ds.refused("x" * 201, "query").startswith("query takes at most 200 characters; this has 201")
    with pytest.raises(ValueError, match="at most 16 words"):
        ds.match_query(sixteen + " more")
    assert ds.refused(None) is None and ds.match_query(None) is None


def test_splitting_on_or_takes_linear_time():
    """A stray quote after many ORs: a lookahead for quotes at each OR made this take seconds."""
    import time
    began = time.monotonic()
    ds._alternatives("OR " * 20000 + '"')
    ds._alternatives("a OR " * 20000 + '"')
    assert time.monotonic() - began < 1.0
    assert ds.match_query("zoning OR OR moratorium") == '("zoning"*) OR ("moratorium"*)'
    assert ds.match_query("OR zoning OR") == '"zoning"*'


def test_an_excerpt_of_an_or_search_needs_one_alternative_found_as_written():
    q = ds.match_query('"data center" OR moratorium')
    assert ds._excerpt("A moratorium on uses.", ds._pattern(q), needed=ds._needed(q)) == "A «moratorium» on uses."
    q = ds.match_query("council zoning OR council moratorium")
    assert ds._excerpt("The council adopted a moratorium.", ds._pattern(q), needed=ds._needed(q)) == \
        "The «council» adopted a «moratorium»."
    assert ds._excerpt("The zoning moratorium.", ds._pattern(q), needed=ds._needed(q)) is None


def test_a_word_search_reads_the_search_file_with_snippets_newest_first(tmp_path):
    got = make(SearchReader(), tmp_path).search("gloucester-ma", text="rental", sort="newest")
    assert got["full_text"]["searched"] and got["full_text"]["as_of"] == "2026-12-09T03:00:00-05:00"
    assert [d["document"] for d in got["documents"]] == [HELD_SHA, TX, ARCH] and got["count"] == 3
    assert "held_by_site" not in got["documents"][1]  # a transcript is the recording's, not a file the site holds
    held = next(d for d in got["documents"] if d["document"] == HELD_SHA)
    assert held["source"] == "site" and held["held_by_site"] and held["text_read_by"] == "text extraction"
    assert held["archive_copy"] == FILES + "minutes/1-abc.pdf" and "«rentals»" in held["snippet"]
    assert held["meeting_page"].endswith("/2026-12-08-planning-board/")
    tx = next(d for d in got["documents"] if d["document"] == TX)
    assert tx["source"] == "recording" and tx["text_read_by"] == "machine transcript"
    assert tx["archive_copy"] == FILES + "transcripts/youtube-a.txt"
    arch = next(d for d in got["documents"] if d["document"] == ARCH)
    assert arch["source"] == "archive" and arch["ocr_pages"] == {"read": 60, "of": 75} and "held_by_site" not in arch
    assert arch["archive_copy"] == FILES + f"archive/pdf/{ARCH}.pdf"


def test_kind_dates_board_phrase_and_best_match(tmp_path):
    archive = make(SearchReader(), tmp_path)
    assert [d["document"] for d in archive.search("gloucester-ma", text="rental", kind="transcript")["documents"]] == [TX]
    assert [d["document"] for d in archive.search("gloucester-ma", text="rental",
                                                  date_to="2026-06-30")["documents"]] == [ARCH]
    assert [d["document"] for d in archive.search("gloucester-ma", text="rental",
                                                  board="conservation")["documents"]] == [ARCH]
    assert [d["document"] for d in archive.search("gloucester-ma", text='"order of conditions"')["documents"]] == [ARCH]
    best = archive.search("gloucester-ma", text="rentals ordinance", sort="best match")
    assert best["full_text"]["sort"] == "best match" and len(best["documents"]) == 2
    with pytest.raises(mq.QueryError, match="newest or best match"):
        archive.search("gloucester-ma", text="rental", sort="oldest")


def test_the_file_is_fetched_once_and_kept(tmp_path):
    reader = SearchReader()
    archive = make(reader, tmp_path)
    archive.search("gloucester-ma", text="rental")
    archive.search("gloucester-ma", text="wetlands")
    assert len(reader.downloads) == 1 and len(list((tmp_path / "cache").glob("*.sqlite"))) == 1


def test_files_are_let_go_least_recently_used_beyond_the_bytes_kept(tmp_path):
    reader = SearchReader()
    other = "https://files.example.org/other-ma/archive/"
    reader.urls[other + ds.ABOUT] = reader.urls[FILES + "archive/" + ds.ABOUT]
    reader.binary[other + ds.FILE] = reader.binary[FILES + "archive/" + ds.FILE]
    size = json.loads(reader.urls[FILES + "archive/" + ds.ABOUT])["database_bytes"]
    files = ds.SearchFiles(reader, tmp_path / "cache", max_bytes=size + size // 2)
    first = files.open(FILES + "archive/")
    first[0].close()
    second = files.open(other)
    second[0].close()
    kept = list((tmp_path / "cache").glob("*.sqlite"))
    assert len(kept) == 1 and reader.downloads == [FILES + "archive/" + ds.FILE, other + ds.FILE]
    # The town let go is fetched again when asked for.
    files.open(FILES + "archive/")[0].close()
    assert len(reader.downloads) == 3


@pytest.mark.parametrize("change", ["no file", "other version", "damaged", "missing database"])
def test_a_town_without_a_file_this_reads_is_searched_as_before(tmp_path, change):
    reader = SearchReader()
    if change == "no file":
        del reader.urls[FILES + "archive/" + ds.ABOUT]
    elif change == "other version":
        reader.urls[FILES + "archive/" + ds.ABOUT] = json.dumps({"format": fi.FORMAT, "version": 2, "digest": "0" * 64})
    elif change == "damaged":
        reader.binary[FILES + "archive/" + ds.FILE] = b"\x1f\x8b not really"
    else:
        del reader.binary[FILES + "archive/" + ds.FILE]
    got = make(reader, tmp_path).search("gloucester-ma", text="wetlands conditions")
    assert not got["full_text"]["searched"] and "one by one" in got["full_text"]["why"]
    assert [d["document"] for d in got["documents"]] == ["a" * 64]  # the archive's text, read as before


def test_a_file_that_cant_be_read_just_now_is_searched_as_before(tmp_path):
    reader = SearchReader()
    reader.binary[FILES + "archive/" + ds.FILE] = mq.ReadError("Couldn't read it: it answered 503.")
    got = make(reader, tmp_path).search("gloucester-ma", text="wetlands")
    assert not got["full_text"]["searched"] and "couldn't be read" in got["full_text"]["why"]


def test_without_fts5_a_town_is_searched_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "FTS5", False)
    got = make(SearchReader(), tmp_path).search("gloucester-ma", text="wetlands")
    assert not got["full_text"]["searched"]


def test_documents_saved_since_the_file_was_built_are_counted(tmp_path):
    reader = SearchReader()
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    data["meetings"][0]["minutes"]["saved_at"] = "2026-12-10T05:00:00-05:00"
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    got = make(reader, tmp_path).search("gloucester-ma", text="rental")
    assert got["not_yet_searchable"]["documents"] == 1


def test_this_sqlite_has_fts5_with_the_files_tokenizer():
    assert ds.fts5_ready()


def test_the_server_keeps_its_titles_and_points_summaries_to_full_text(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    import asyncio

    from mcp import Client

    from pipeline import meetings_mcp

    monkeypatch.setattr(ds, "CACHE_FOLDER", tmp_path / "cache")
    reader = SearchReader()

    async def run():
        async with Client(meetings_mcp.build_server(reader, mq.Scope(town="gloucester-ma"))) as client:
            assert "before quoting a figure, a date, a name or a vote" in client.instructions
            assert "nothing from other sources" in client.instructions and "machine transcript" in client.instructions
            tools = {t.name: t for t in (await client.list_tools()).tools}
            # The titles a directory listing shows stay as they were.
            assert tools["search_documents"].annotations.title == "Search a town's document archive"
            assert tools["get_document_text"].annotations.title == "One archived document's text"
            assert all(t.annotations.read_only_hint and t.annotations.title for t in tools.values())
            assert "sort" in tools["search_documents"].input_schema["properties"]
            found = await client.call_tool("search_documents", {"text": "rental", "sort": "best match"})
            assert found.structured_content["full_text"]["searched"]
            listed = await client.call_tool("search_meetings", {"text": "rentals"})
            minutes = listed.structured_content["meetings"][0]["minutes"]
            assert minutes["document"] == HELD_SHA
            whole = await client.call_tool("get_meeting", {"meeting": "1"})
            assert whole.structured_content["meeting"]["minutes"]["document"] == HELD_SHA
            assert "get_document_text" in whole.structured_content["meeting"]["minutes"]["summary"]["note"]

    asyncio.run(run())


def test_a_file_of_another_digest_than_fulltext_json_names_is_kept_as_its_own(tmp_path):
    # fulltext.json and the file are written minutes apart, and a cache can serve one of them longer.
    reader = SearchReader()
    about = json.loads(reader.urls[FILES + "archive/" + ds.ABOUT])
    reader.urls[FILES + "archive/" + ds.ABOUT] = json.dumps({**about, "digest": "1" * 64})
    archive = make(reader, tmp_path)
    got = archive.search("gloucester-ma", text="wetlands")
    assert got["full_text"]["searched"] and [d["document"] for d in got["documents"]] == [ARCH]
    assert archive.search("gloucester-ma", text="rental")["full_text"]["searched"] and len(reader.downloads) == 1
    assert [p.name.split("-", 1)[1] for p in (tmp_path / "cache").glob("*.sqlite")] == [about["digest"] + ".sqlite"]


def test_a_search_with_no_words_the_file_reads_is_searched_as_before(tmp_path):
    reader = SearchReader()
    got = make(reader, tmp_path).search("gloucester-ma", text="' ''")
    assert "full_text" not in got and reader.downloads == []


def test_a_file_larger_than_the_folder_keeps_is_searched_as_before(tmp_path):
    reader = SearchReader()
    about = json.loads(reader.urls[FILES + "archive/" + ds.ABOUT])
    reader.urls[FILES + "archive/" + ds.ABOUT] = json.dumps({**about, "database_bytes": 10_000_001})
    archive = make(reader, tmp_path)
    got = archive.search("gloucester-ma", text="wetlands")["full_text"]
    assert not got["searched"] and "larger than this server keeps" in got["why"] and reader.downloads == []


def test_room_is_made_before_a_file_is_written(tmp_path):
    reader = SearchReader()
    files = ds.SearchFiles(reader, tmp_path / "cache", max_bytes=10_000_000)
    (tmp_path / "cache").mkdir()
    old = tmp_path / "cache" / ("0" * 16 + "-" + "0" * 64 + ".sqlite")
    old.write_bytes(b"x" * 9_990_000)
    stale = tmp_path / "cache" / "a.sqlite.1.2.part"
    stale.write_bytes(b"x")
    os.utime(stale, (0, 0))
    files.open(FILES + "archive/")[0].close()
    assert not old.exists() and not stale.exists()


def test_the_board_is_narrowed_before_matches_are_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "MAX_MATCHES", 1)
    got = make(SearchReader(), tmp_path).search("gloucester-ma", text="rental", board="conservation")
    assert [d["document"] for d in got["documents"]] == [ARCH] and got["count"] == 1


def test_count_is_of_every_match_and_a_page_of_them_is_given(tmp_path):
    got = make(SearchReader(), tmp_path).search("gloucester-ma", text="rental", limit=1, sort="newest")
    assert got["count"] == 3 and [d["document"] for d in got["documents"]] == [HELD_SHA]


def test_a_search_by_words_is_best_match_first_unless_asked_for_newest(tmp_path):
    archive = make(SearchReader(), tmp_path)
    assert archive.search("gloucester-ma", text="rental")["full_text"]["sort"] == "best match"
    assert archive.search("gloucester-ma", text="rental", sort="newest")["full_text"]["sort"] == "newest"
    # Each alternative alone: ordinance in two documents, wetlands in the third; both in none.
    assert archive.search("gloucester-ma", text="ordinance wetlands")["count"] == 0
    assert archive.search("gloucester-ma", text="ordinance OR wetlands")["count"] == 3
    with pytest.raises(aq.QueryError, match="at most 8"):
        archive.search("gloucester-ma", text=" OR ".join(f"w{n}x" for n in range(9)))


def test_site_reader_streams_a_large_file_a_piece_at_a_time():
    class Response:
        def __init__(self, status, pieces):
            self.status_code, self.pieces = status, pieces

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, size):
            yield from self.pieces

    class Session:
        def __init__(self, response):
            self.response, self.headers = response, {}

        def get(self, url, timeout, stream):
            assert stream
            return self.response

    reader = mq.SiteReader(session=Session(Response(200, [b"ab", b"cd"])))
    assert list(reader.stream("https://files.example.org/x.gz")) == [b"ab", b"cd"]
    with pytest.raises(FileNotFoundError):
        list(mq.SiteReader(session=Session(Response(404, []))).stream("https://files.example.org/x.gz"))
    with pytest.raises(mq.ReadError):
        list(mq.SiteReader(session=Session(Response(503, []))).stream("https://files.example.org/x.gz"))
    with pytest.raises(mq.ReadError):
        list(reader.stream("http://files.example.org/x.gz"))
