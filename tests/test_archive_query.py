"""pipeline/archive_query.py and its tools in pipeline/meetings_mcp.py, over made-up files of a town's archive."""

import asyncio
import json
from datetime import date

import pytest

from pipeline import archive_query as aq
from pipeline import meetings_query as mq
from tests.test_meetings_query import FakeReader, export, meeting

FILES = "https://files.example.org/gloucester-ma/"
OCR_SHA, TEXT_SHA, HELD_SHA, SCAN_SHA = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


def entry(sha, day, board, kind, **more):
    return {"sha256": sha, "date": day, "board": board, "title": f"{board} Meeting", "kind": kind,
            "meeting": f"m-{day}", "source_url": f"https://town.example/{kind}/{day}.pdf",
            "archived_at": "2026-12-10T02:00:00-05:00", **more}


def archived(sha, how, **more):
    return {"pdf": f"pdf/{sha}.pdf", "text": f"text/{sha}.txt", "text_from": how, **more}


class ArchiveReader(FakeReader):
    """FakeReader, with the town's saved copies in a bucket and its archive beside them."""

    def __init__(self, manifests=None, **kwargs):
        super().__init__(**kwargs)
        saved = meeting("1", "2026-12-08", "Planning Board", "Discussed short-term rentals.")
        saved["minutes"]["saved_copy_url"] = FILES + "minutes/1-abc.pdf"
        saved["minutes"]["sha256"] = HELD_SHA
        self.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(export("Gloucester", "Massachusetts", "ma", [
            saved, {**meeting("m-2026-03-02", "2026-03-02", "Conservation Commission"),
                    "url": "https://gloucester-ma.publick.org/meetings/2026-03-02-conservation-commission/"},
            meeting("old", "2025-06-01", "City Council")]))
        documents = {
            "m-2026-03-02|minutes|x": entry(OCR_SHA, "2026-03-02", "Conservation Commission", "minutes",
                                            **archived(OCR_SHA, "ocr", ocr_pages=[60, 75])),
            "m-2026-02-03|agenda|y": entry(TEXT_SHA, "2026-02-03", "Board of Health", "agenda",
                                           **archived(TEXT_SHA, "layout")),
            "m-2026-12-08|minutes|z": entry(HELD_SHA, "2026-12-08", "Planning Board", "minutes",
                                            held="minutes/1-abc.pdf"),
            "m-2026-01-05|agenda|w": entry(SCAN_SHA, "2026-01-05", "Planning Board", "agenda",
                                           pdf=f"pdf/{SCAN_SHA}.pdf", text=None, text_from=None),
        }
        self.urls = {
            FILES + "archive/manifests/2026.json": json.dumps(manifests if manifests is not None else {
                "format": "publick-archive", "version": 1, "town": "gloucester", "year": "2026",
                "documents": documents, "failed": {}}),
            FILES + f"archive/text/{OCR_SHA}.txt": "Wetlands hearing. 12 Main St. order of conditions issued.",
            FILES + f"archive/text/{TEXT_SHA}.txt": "Septic variance for 4 Ocean Ave. Beach water testing.",
        }
        self.fetched = []

    def fetch(self, url):
        self.fetched.append(url)
        body = self.urls.get(url)
        if body is None:
            raise FileNotFoundError(url)
        return body.encode()


TODAY = date(2026, 12, 14)


def make(reader=None, scope=mq.Scope(), today=TODAY):
    return aq.Archive(mq.Meetings(reader or ArchiveReader(), scope, today=today))


INDEX = FILES + "archive/manifests/index.json"


def manifest_urls(*years):
    """The manifests asked for, with the index, asked first."""
    return {INDEX} | {FILES + f"archive/manifests/{y}.json" for y in years}


def index(*years, **more):
    return json.dumps({"format": "publick-archive-index", "version": 1, "years": list(years), **more})


def test_the_years_read_are_the_archive_index_s():
    # The index lists 2024 (the town's archive since) and 2026: with this year and next (one an older engine wrote
    # without the index), nothing else is asked for, the export's years either.
    reader = ArchiveReader()
    old = "e" * 64
    reader.urls[INDEX] = index("2026", "2024")
    reader.urls[FILES + "archive/manifests/2024.json"] = json.dumps({
        "format": "publick-archive", "version": 1, "town": "gloucester", "year": "2024", "failed": {},
        "documents": {"m-2024-05-06|minutes|v": entry(old, "2024-05-06", "City Council", "minutes",
                                                      **archived(old, "layout"))}})
    archive = make(reader)
    got = archive.search("gloucester-ma")
    assert set(reader.fetched) == manifest_urls(2024, 2026, 2027)
    assert [d["date"] for d in got["documents"]][-1] == "2024-05-06"
    # The dates asked for narrow the index's years.
    reader.fetched.clear()
    make(reader).search("gloucester-ma", date_to="2025-12-31")
    assert set(reader.fetched) == manifest_urls(2024)
    # An index listing no year: this year and next only.
    reader = ArchiveReader()
    reader.urls[INDEX] = index()
    make(reader).search("gloucester-ma")
    assert set(reader.fetched) == manifest_urls(2026, 2027)


@pytest.mark.parametrize("body", ["not json", "[]", index("2026", format="other"), index("2026", version=9),
                                  json.dumps({"format": "publick-archive-index", "version": 1, "years": "2026"}),
                                  index("2026", "26"), index("2026\n")])
def test_an_index_this_server_doesnt_read_falls_back_to_the_years_guessed(body):
    reader = ArchiveReader()
    reader.urls[INDEX] = body
    make(reader).search("gloucester-ma")
    assert set(reader.fetched) == manifest_urls(2025, 2026, 2027)


def test_the_archive_is_found_from_the_saved_copies_and_years_from_its_first_through_next():
    archive = make()
    got = archive.search("gloucester-ma")
    assert got["archive"] == FILES + "archive/"
    # With no index (an archive not run since it was added): from the network's first year through next year: 2025
    # and 2027 have no manifest, which is no error.
    assert set(archive.reader.fetched) == manifest_urls(2025, 2026, 2027)
    assert [d["date"] for d in got["documents"]] == ["2026-12-08", "2026-03-02", "2026-02-03", "2026-01-05"]


def test_a_year_before_the_towns_export_is_read_and_opened():
    # An export from 2026 on, and minutes from 2025 listed only in the 2025 manifest.
    reader = ArchiveReader()
    meetings = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    meetings["meetings"] = [m for m in meetings["meetings"] if m["date"] >= "2026"]
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(meetings)
    old = "e" * 64
    reader.urls[FILES + "archive/manifests/2025.json"] = json.dumps({
        "format": "publick-archive", "version": 1, "town": "gloucester", "year": "2025", "failed": {},
        "documents": {"m-2025-05-06|minutes|v": entry(old, "2025-05-06", "City Council", "minutes",
                                                      **archived(old, "layout"))}})
    reader.urls[FILES + f"archive/text/{old}.txt"] = "Council approved the harbor dredging contract."
    archive = make(reader)
    got = archive.search("gloucester-ma", date_from="2025-01-01", date_to="2025-12-31")
    assert [d["document"] for d in got["documents"]] == [old]
    assert set(reader.fetched) == manifest_urls(2025)
    text = archive.text("gloucester-ma", old)
    assert text["date"] == "2025-05-06" and "harbor dredging" in text["text"]


def test_the_years_read_follow_the_town_today_and_the_dates_asked():
    archive = make(today=date(2028, 3, 1))
    archive.search("gloucester-ma")
    assert set(archive.reader.fetched) == manifest_urls(2025, 2026, 2027, 2028, 2029)
    archive = make()
    archive.search("gloucester-ma", date_from="2026-02-01")
    assert set(archive.reader.fetched) == manifest_urls(2026, 2027)
    archive = make()
    archive.search("gloucester-ma", date_to="2025-12-31")
    assert set(archive.reader.fetched) == manifest_urls(2025)
    # A year of the export's before the archive's first is still read.
    reader = ArchiveReader()
    meetings = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    meetings["meetings"].append(meeting("older", "2024-04-01", "City Council"))
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(meetings)
    archive = make(reader)
    archive.search("gloucester-ma")
    assert set(archive.reader.fetched) == manifest_urls(2024, 2025, 2026, 2027)


def test_search_by_words_reads_the_texts_and_gives_a_snippet():
    got = make().search("gloucester-ma", text="wetlands conditions")
    assert [d["document"] for d in got["documents"]] == [OCR_SHA]
    doc = got["documents"][0]
    assert doc["text_read_by"] == "OCR" and doc["ocr_pages"] == {"read": 60, "of": 75}
    assert doc["record"] == "https://town.example/minutes/2026-03-02.pdf"
    assert doc["archive_copy"] == FILES + f"archive/pdf/{OCR_SHA}.pdf"
    assert doc["meeting_page"].endswith("/2026-03-02-conservation-commission/")
    assert "Wetlands hearing" in doc["snippet"]
    # The held file and the unread scan have no text here, and the answer says so.
    assert got["without_archive_text"]["documents"] == 2


def test_search_by_board_kind_and_dates():
    archive = make()
    assert [d["date"] for d in archive.search("gloucester-ma", board="planning")["documents"]] == [
        "2026-12-08", "2026-01-05"]
    assert [d["kind"] for d in archive.search("gloucester-ma", kind="agenda")["documents"]] == ["agenda", "agenda"]
    got = archive.search("gloucester-ma", date_from="2026-02-01", date_to="2026-03-31")
    assert [d["date"] for d in got["documents"]] == ["2026-03-02", "2026-02-03"]
    with pytest.raises(mq.QueryError, match="agenda, minutes, packet or transcript"):
        archive.search("gloucester-ma", kind="notice")
    with pytest.raises(mq.QueryError, match="after date_to"):
        archive.search("gloucester-ma", date_from="2026-03-31", date_to="2026-02-01")


def test_a_search_reads_at_most_its_share_of_texts(monkeypatch):
    monkeypatch.setattr(aq, "MAX_TEXTS_PER_SEARCH", 1)
    got = make().search("gloucester-ma", text="beach")
    # Only the newest readable document was read, and the rest are counted.
    assert got["count"] == 0 and got["not_searched"]["documents"] == 1


def test_document_text_is_labeled_as_the_towns_and_says_ocr():
    archive = make()
    got = archive.text("gloucester-ma", OCR_SHA)
    assert got["text"].startswith("Wetlands hearing") and got["text_read_by"] == "OCR"
    assert "OCR" in got["note"] and "not a summary" in got["note"] and "60 of the PDF's 75" in got["note"]
    plain = archive.text("gloucester-ma", TEXT_SHA.upper())
    assert plain["text_read_by"] == "text extraction" and "OCR" not in plain["note"]
    assert "not a summary" in plain["note"]


def test_document_text_comes_a_part_at_a_time():
    reader = ArchiveReader()
    reader.urls[FILES + f"archive/text/{TEXT_SHA}.txt"] = "x" * 2500
    got = make(reader).text("gloucester-ma", TEXT_SHA, max_chars=1000)
    assert (len(got["text"]), got["chars"], got["next_offset"]) == (1000, 2500, 1000)
    last = make(reader).text("gloucester-ma", TEXT_SHA, offset=2000, max_chars=1000)
    assert (len(last["text"]), last["next_offset"]) == (500, None)


def test_a_held_file_points_to_the_sites_copy_and_its_meeting():
    got = make().text("gloucester-ma", HELD_SHA)
    assert got["text"] is None and got["held_by_site"]
    assert got["archive_copy"] == FILES + "minutes/1-abc.pdf"
    assert got["same_as"] == [{"meeting": "1", "meeting_page": "https://x.publick.org/meetings/2026-12-08-planning-board/",
                               "kind": "minutes"}]


def test_a_scan_without_text_and_unknown_documents():
    archive = make()
    assert archive.text("gloucester-ma", SCAN_SHA)["text"] is None
    with pytest.raises(mq.QueryError, match="No document"):
        archive.text("gloucester-ma", "e" * 64)
    with pytest.raises(mq.QueryError, match="sha256"):
        archive.text("gloucester-ma", "not-a-hash")


def test_a_town_without_a_bucket_or_an_archive():
    reader = ArchiveReader()
    # Saved copies on the site itself: no archive beside them.
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    data["meetings"][0]["minutes"]["saved_copy_url"] = "https://gloucester-ma.publick.org/meetings/minutes/1.pdf"
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    with pytest.raises(mq.QueryError, match="no document archive"):
        make(reader).search("gloucester-ma")
    # A bucket, but no archive run yet.
    empty = ArchiveReader()
    empty.urls = {}
    got = make(empty).search("gloucester-ma")
    assert got["count"] == 0 and got["note"] == "gloucester-ma's archive has no documents yet."
    got = make(empty).search("gloucester-ma", date_from="2026-01-01")
    assert got["count"] == 0 and got["note"] == "gloucester-ma's archive has no documents for those dates yet."


def test_an_archive_that_ran_with_nothing_to_keep_says_so():
    empty = {"format": "publick-archive", "version": 1, "town": "gloucester", "year": "2026", "documents": {},
             "failed": {}}
    note = ("gloucester-ma's archive has run and holds no documents: the town's listings link none beyond those "
            "its site already holds, and none of those is listed with its text yet.")
    got = make(ArchiveReader(manifests=empty)).search("gloucester-ma", text="wetlands")
    assert got["count"] == 0 and got["note"] == note
    got = make(ArchiveReader(manifests=empty)).search("gloucester-ma", date_from="2026-01-01")
    assert got["note"] == "gloucester-ma's archive has run and holds no documents for those dates."
    # A link that failed is something the archive hasn't kept yet, not nothing to keep.
    failing = {**empty, "failed": {"m|agenda|https://town.example/a": {"tries": 1}}}
    got = make(ArchiveReader(manifests=failing)).search("gloucester-ma")
    assert got["note"] == "gloucester-ma's archive has no documents yet."


def test_a_manifest_in_another_format_is_refused():
    with pytest.raises(mq.QueryError, match="format"):
        make(ArchiveReader(manifests={"format": "something-else", "version": 1})).search("gloucester-ma")


def test_the_scope_holds_for_the_archive():
    with pytest.raises(mq.QueryError, match="only about"):
        make(scope=mq.Scope(state="ct")).search("gloucester-ma")


def test_site_reader_fetches_https_only_and_keeps_a_missing_file_missing():
    class Session:
        headers = {}
        calls = []

        def get(self, url, timeout):
            self.calls.append(url)
            return type("Response", (), {"status_code": 404, "content": b""})()

    reader = mq.SiteReader(session=Session())
    for _ in range(2):
        with pytest.raises(FileNotFoundError):
            reader.fetch(FILES + "archive/manifests/2024.json")
    assert len(Session.calls) == 1
    with pytest.raises(mq.ReadError, match="https"):
        reader.fetch("http://files.example.org/x")


def test_server_has_the_archive_tools():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(ArchiveReader(), mq.Scope(town="gloucester-ma"))) as client:
            assert "OCR" in client.instructions and "not a summary" in client.instructions
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert {"search_documents", "get_document_text"} <= set(tools)
            assert tools["get_document_text"].annotations.read_only_hint
            found = await client.call_tool("search_documents", {"text": "septic"})
            assert [d["document"] for d in found.structured_content["documents"]] == [TEXT_SHA]
            text = await client.call_tool("get_document_text", {"document": OCR_SHA})
            assert "OCR" in text.structured_content["note"]

    asyncio.run(run())


def test_a_text_that_cant_be_read_leaves_the_search_standing():
    reader = ArchiveReader()
    reader.urls[FILES + f"archive/text/{OCR_SHA}.txt"] = mq.ReadError("timed out")
    original = reader.fetch

    def fetch(url):
        body = reader.urls.get(url)
        if isinstance(body, Exception):
            raise body
        return original(url)

    reader.fetch = fetch
    got = make(reader).search("gloucester-ma", text="septic")
    assert [d["document"] for d in got["documents"]] == [TEXT_SHA]
    assert got["not_searched"]["documents"] == 1 and "couldn't be read" in got["not_searched"]["why"]


@pytest.mark.parametrize("converted, said", [
    ("docx", "posted it as a Word file: the archive's copy is a PDF Publick made of its text, and the town's own file"),
    ("doc", "posted it as a Word file"),
    ("eml", "posted it as an email: the archive's copy is a PDF Publick made of its text, and the town's own email"),
    ("html", "posted it as a web page: the archive's copy is a PDF Publick made of its text, and the town's own page"),
    ("laserfiche-text", "shows it in its document viewer: the archive's copy is a PDF Publick made of the viewer's"),
    ("pptx", "posted it as a file that isn't a PDF")])
def test_a_converted_file_is_marked_as_what_the_town_posted(converted, said):
    reader = ArchiveReader()
    manifest = json.loads(reader.urls[FILES + "archive/manifests/2026.json"])
    manifest["documents"]["m-2026-02-03|agenda|y"]["converted_from"] = converted
    reader.urls[FILES + "archive/manifests/2026.json"] = json.dumps(manifest)
    got = make(reader).text("gloucester-ma", TEXT_SHA)
    assert got["converted_from"] == converted and said in got["note"]
    assert ("Word file" in got["note"]) == (converted in ("docx", "doc"))


def test_a_search_refuses_more_words_than_it_takes_before_reading_anything():
    reader = ArchiveReader()
    archive = make(reader)
    sixteen = " ".join(f"w{n}x" for n in range(16))
    assert archive.search("gloucester-ma", text=sixteen)["count"] == 0
    fetched, reads = len(reader.fetched), len(reader.reads)
    for ask, said in [(dict(text=sixteen + " more"), "text takes at most 16 words"),
                      (dict(board="planning " * 17), "board takes at most 16 words"),
                      (dict(text="a " * 101, state="ma", town=None), "at most 200 characters")]:
        ask = {"town": "gloucester-ma", **ask}
        with pytest.raises(mq.QueryError, match=said):
            archive.search(**ask)
    assert (len(reader.fetched), len(reader.reads)) == (fetched, reads)


def test_a_listing_with_text_is_given_before_a_held_one():
    reader = ArchiveReader()
    manifest = json.loads(reader.urls[FILES + "archive/manifests/2026.json"])
    manifest["documents"]["a-first|minutes|q"] = entry(TEXT_SHA, "2026-04-01", "Board of Health", "minutes",
                                                       held="minutes/1-abc.pdf")
    reader.urls[FILES + "archive/manifests/2026.json"] = json.dumps(manifest)
    got = make(reader).text("gloucester-ma", TEXT_SHA)
    assert got["text"].startswith("Septic") and len(got["listed_for"]) == 2


def test_a_bucket_without_a_prefix():
    reader = ArchiveReader()
    data = json.loads(reader.files[("gloucester-ma", mq.MEETINGS_PATH)])
    data["meetings"][0]["minutes"]["saved_copy_url"] = "https://files.example.org/minutes/1-abc.pdf"
    reader.files[("gloucester-ma", mq.MEETINGS_PATH)] = json.dumps(data)
    assert make(reader).search("gloucester-ma")["archive"] == "https://files.example.org/archive/"


def test_site_reader_asks_again_for_a_towns_file_that_was_missing():
    class Session:
        headers = {}
        calls = []

        def get(self, url, timeout):
            self.calls.append(url)
            return type("Response", (), {"status_code": 404, "content": b""})()

    reader = mq.SiteReader(session=Session())
    town = mq.Town("salem-ma", "https://salem-ma.publick.org/")
    for _ in range(2):
        with pytest.raises(FileNotFoundError):
            reader.read(town, mq.MEETINGS_PATH)
    assert len(Session.calls) == 2


def with_held_text(reader: ArchiveReader, how: str = "text layer") -> ArchiveReader:
    """The held minutes listed again under their held key, with their text, as the archive lists them."""
    manifest = json.loads(reader.urls[FILES + "archive/manifests/2026.json"])
    manifest["documents"]["1|minutes|held"] = entry(HELD_SHA, "2026-12-08", "Planning Board", "minutes",
                                                    meeting="m-2026-12-08", held="minutes/1-abc.pdf",
                                                    text=f"text/{HELD_SHA}.txt", text_from=how)
    reader.urls[FILES + "archive/manifests/2026.json"] = json.dumps(manifest)
    reader.urls[FILES + f"archive/text/{HELD_SHA}.txt"] = "Short-term rentals: the board voted 5-0 to recommend."
    return reader


def test_a_held_documents_text_is_searched_and_listed_once():
    got = make(with_held_text(ArchiveReader())).search("gloucester-ma", text="short-term rentals")
    assert [d["document"] for d in got["documents"]] == [HELD_SHA]
    doc = got["documents"][0]
    assert doc["held_by_site"] and doc["text_read_by"] == "text extraction" and "voted 5-0" in doc["snippet"]
    assert doc["archive_copy"] == FILES + "minutes/1-abc.pdf"
    listed = make(with_held_text(ArchiveReader())).search("gloucester-ma", board="planning board", kind="minutes")
    assert [d["document"] for d in listed["documents"]].count(HELD_SHA) == 1


def test_a_held_documents_text_is_given_whole():
    got = make(with_held_text(ArchiveReader())).text("gloucester-ma", HELD_SHA)
    assert got["text"].startswith("Short-term rentals") and got["held_by_site"]
    assert got["note"] == aq.TEXT_NOTE and "same_as" not in got


def test_a_language_models_reading_of_a_scan_is_labeled_as_one():
    reader = with_held_text(ArchiveReader(), how="language model")
    got = make(reader).text("gloucester-ma", HELD_SHA)
    assert got["text_read_by"] == "a language model's reading of a scan" and got["note"] == aq.MODEL_NOTE


def test_a_transcript_is_searched_and_labeled_as_a_machine_transcript():
    reader = ArchiveReader()
    manifest = json.loads(reader.urls[FILES + "archive/manifests/2026.json"])
    tx = "e" * 64
    manifest["documents"]["m-2026-12-08|transcript|youtube-abc"] = entry(
        tx, "2026-12-08", "Planning Board", "transcript", meeting="m-2026-12-08", held="transcripts/youtube-abc.txt",
        text=f"text/{tx}.txt", text_from="machine transcript", source_url="https://www.youtube.com/watch?v=abc")
    reader.urls[FILES + "archive/manifests/2026.json"] = json.dumps(manifest)
    reader.urls[FILES + f"archive/text/{tx}.txt"] = "[1:02:03] Motion to approve the harbor plan carries."
    archive = make(reader)
    got = archive.search("gloucester-ma", text="harbor plan", kind="transcript")
    assert [d["document"] for d in got["documents"]] == [tx]
    assert got["documents"][0]["text_read_by"] == "machine transcript"
    assert got["documents"][0]["archive_copy"] == FILES + "transcripts/youtube-abc.txt"
    whole = archive.text("gloucester-ma", tx)
    assert whole["note"] == aq.TRANSCRIPT_NOTE and whole["record"] == "https://www.youtube.com/watch?v=abc"
    with pytest.raises(mq.QueryError, match="agenda, minutes, packet or transcript"):
        archive.search("gloucester-ma", kind="notice")
    # A search for any kind leaves transcripts to a search for them.
    assert tx not in [d["document"] for d in archive.search("gloucester-ma", text="harbor plan")["documents"]]
    tx_text = archive.text("gloucester-ma", tx)
    assert tx_text["text"].startswith("[1:02:03]")


def test_a_withheld_documents_text_isnt_given():
    reader = ArchiveReader()
    manifest = json.loads(reader.urls[FILES + "archive/manifests/2026.json"])
    manifest["documents"]["m-2026-02-03|agenda|y"].update(text=None, withheld=True)
    manifest["documents"]["m-2026-12-08|transcript|youtube-a"] = entry(
        "e" * 64, "2026-12-08", "Planning Board", "transcript", held="transcripts/youtube-a.txt", text=None,
        withheld=True)
    reader.urls[FILES + "archive/manifests/2026.json"] = json.dumps(manifest)
    archive = make(reader)
    got = archive.text("gloucester-ma", TEXT_SHA)
    assert got["text"] is None and got["note"] == aq.WITHHELD_NOTE and got["text_withheld"]
    # A transcript's copy is its text: none is pointed to.
    assert archive.text("gloucester-ma", "e" * 64)["archive_copy"] is None
