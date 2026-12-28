"""pipeline/document_passages.py, and find in get_document_text (pipeline/archive_query.py), over made-up texts."""

import asyncio
import time

import pytest

from pipeline import document_passages as dp
from pipeline import document_search
from pipeline import meetings_query as mq
from tests.test_archive_query import FILES, SCAN_SHA, TEXT_SHA, ArchiveReader, make

FILLER = "The board heard a report and took no action on it. "


def padded(*pieces, between=100):
    """The pieces with a long stretch of other text before, between and after them."""
    gap = FILLER * between
    return gap + gap.join(pieces) + gap


def verbatim(text, got):
    at = 0
    for p in got["passages"]:
        assert p["text"] and text[p["offset"]:p["offset"] + len(p["text"])] == p["text"]
        assert p["offset"] >= at
        at = p["offset"] + len(p["text"])


def test_passages_are_the_text_as_it_stands_around_the_words():
    text = padded("MOTION to adopt the Short-Term\nRental ordinance. ", "Motion carried 5-0. ")
    got = dp.passages(text, '"short term rental" 5-0 zebra', 15000)
    verbatim(text, got)
    assert [p["words"] for p in got["passages"]] == [['"short term rental"'], ['"5 0"']]
    assert got["not_found"] == ["zebra"]
    assert "Short-Term\nRental" in got["passages"][0]["text"]
    assert all(len(p["text"]) <= 2 * dp.AROUND + 40 for p in got["passages"])
    # Cut at whole words.
    assert all(text[p["offset"] - 1].isspace() for p in got["passages"])


def test_words_match_as_the_search_matches_them():
    text = padded("A café licence for rental units was discussed. ")
    got = dp.passages(text, "cafe rentals", 15000)
    assert got["not_found"] == [] and len(got["passages"]) == 1


def test_words_match_without_fts5(monkeypatch):
    monkeypatch.setattr(document_search, "FTS5", False)
    text = padded("Short-term rental ordinance. ")
    got = dp.passages(text, '"short term" rent zebra', 15000)
    verbatim(text, got)
    assert got["passages"][0]["words"] == ['"short term"', "rent"] and got["not_found"] == ["zebra"]


def test_what_doesnt_fit_is_the_passages_with_the_fewest_words_and_is_said():
    text = padded(*["The harbor was mentioned. "] * 10, "The harbor dredging contract was awarded. ",
                  *["The harbor was mentioned. "] * 10)
    got = dp.passages(text, "harbor dredging", 4000)
    verbatim(text, got)
    assert any("dredging contract" in p["text"] for p in got["passages"])
    assert sum(len(p["text"]) for p in got["passages"]) <= 4000
    assert got["left_out_count"] == len(got["left_out"]) == 21 - len(got["passages"])
    given = {p["offset"] for p in got["passages"]}
    assert not given & set(got["left_out"])


def test_the_offsets_of_what_is_left_out_are_capped():
    text = padded(*["The harbor was mentioned. "] * 80)
    got = dp.passages(text, "harbor", 1000)
    assert len(got["passages"]) == 1
    assert got["left_out_count"] == 79 and len(got["left_out"]) == dp.MAX_LEFT_OUT


def test_a_word_all_through_the_text_is_given_as_one_stretch_up_to_the_most():
    text = "harbor " * 5000
    got = dp.passages(text, "harbor", 10000)
    verbatim(text, got)
    assert len(got["passages"]) == 1 and 5000 < len(got["passages"][0]["text"]) <= 10000
    assert dp.passages("harbor", "harbor", 1000)["passages"] == [{"offset": 0, "text": "harbor", "words": ["harbor"]}]


def test_overlapping_terms_and_marks_in_the_text():
    text = padded("x\x02y\x03 the data center\x00 hearing. ") + "data center " * 900
    for find in ('"data center" center dat', "center OR data", "a"):
        for most in (1000, 5000, 100_000):
            verbatim(text, dp.passages(text, find, most))


def test_a_passage_keeps_its_surroundings_where_a_long_run_is_cut():
    run = ("harbor " + "word " * 99) * 5
    before = "The committee chair moved, and after debate the board voted against dredging. "
    text = "intro. " * 500 + run + before + "tail " * 800
    [passage] = [p for p in dp.passages(text, "harbor dredging", 3000)["passages"] if "dredging" in p["text"]]
    assert before.strip() in passage["text"]
    after = "Dredging was debated by all. harbor The motion carried 5-0. "
    text = "intro. " * 500 + run + after + "tail " * 800
    [passage] = [p for p in dp.passages(text, "harbor dredging", 3000)["passages"] if "Dredging" in p["text"]]
    assert after.strip() in passage["text"]


@pytest.mark.parametrize("most", [1000, 2000, 4000, 15000])
def test_no_more_than_max_chars_is_given(most):
    text = "x " * 3000 + ("harbor " + "y " * 890) * 30 + "x " * 3000
    got = dp.passages(text, "harbor", most)
    verbatim(text, got)
    assert 0 < sum(len(p["text"]) for p in got["passages"]) <= most
    # Every place is in a passage given or among those left out.
    given = sum(p["text"].count("harbor") for p in got["passages"])
    assert given < 30 and got["left_out_count"] > 0


def test_looking_starts_at_the_offset():
    text = padded("The harbor plan. ", "The harbor vote. ")
    second = text.index("harbor vote")
    got = dp.passages(text, "harbor", 15000, offset=second - 10)
    assert [p["offset"] for p in got["passages"]] == [second - 10]
    assert dp.passages(text, "harbor", 15000, offset=len(text) + 5)["not_found"] == ["harbor"]


def test_a_long_transcript_is_quick():
    text = ("um so the motion is to approve the plan and all in favor say aye " * 25000)[:1_500_000]
    began = time.monotonic()
    got = dp.passages(text, "motion approve plan favor aye the so um is to and all in say", 15000)
    assert time.monotonic() - began < 10
    verbatim(text, got)


def reader_with(text):
    reader = ArchiveReader()
    reader.urls[FILES + f"archive/text/{TEXT_SHA}.txt"] = text
    return reader


def test_find_gives_passages_in_place_of_the_text():
    text = padded("The septic variance was granted, 4-1. ")
    archive = make(reader_with(text))
    got = archive.text("gloucester-ma", TEXT_SHA, find="septic zebra")
    assert "text" not in got and "next_offset" not in got and "left_out" not in got
    assert got["find"] == "septic zebra" and got["chars"] == len(text) and got["not_found"] == ["zebra"]
    [passage] = got["passages"]
    assert "granted, 4-1" in passage["text"] and got["record"]
    assert "read it whole" in got["note"]
    # The passage's offset reads on from there.
    on = archive.text("gloucester-ma", TEXT_SHA, offset=passage["offset"], max_chars=1000)
    assert on["text"] == text[passage["offset"]:passage["offset"] + 1000]


def test_a_blank_find_is_the_text_and_nothing_else_changes():
    archive = make(reader_with("x" * 40000))
    plain = archive.text("gloucester-ma", TEXT_SHA)
    assert len(plain["text"]) == 30000 and plain["next_offset"] == 30000 and "passages" not in plain
    assert archive.text("gloucester-ma", TEXT_SHA, find=" ") == plain
    assert archive.text("gloucester-ma", TEXT_SHA, find="") == plain


def test_find_with_nothing_found_or_nothing_to_find():
    archive = make(reader_with(padded("The septic variance. ")))
    got = archive.text("gloucester-ma", TEXT_SHA, find="zebra")
    assert got["passages"] == [] and got["not_found"] == ["zebra"] and "None of the words" in got["note"]
    # A scan with no text says so, as it does without find.
    assert archive.text("gloucester-ma", SCAN_SHA, find="zebra") == archive.text("gloucester-ma", SCAN_SHA)
    for bad in ("?!", "x" * 201, " ".join(map(str, range(17)))):
        with pytest.raises(mq.QueryError):
            archive.text("gloucester-ma", TEXT_SHA, find=bad)


def test_find_through_the_server():
    pytest.importorskip("mcp")
    from mcp import Client

    from pipeline.meetings_mcp import build_server

    async def run():
        async with Client(build_server(reader_with(padded(*["The septic variance. "] * 30)))) as client:
            tool = {t.name: t for t in (await client.list_tools()).tools}["get_document_text"]
            assert "find" in tool.input_schema["properties"] and "in find: only the passages" in tool.description
            got = await client.call_tool("get_document_text", {"document": TEXT_SHA, "town": "gloucester-ma",
                                                               "find": "septic"})
            out = got.structured_content
            assert out["left_out"]["count"] and sum(len(p["text"]) for p in out["passages"]) <= 15000

    asyncio.run(run())
