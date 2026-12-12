"""Zoom cloud recordings, read from their captions (pipeline/zoom.py), from saved pages and answers."""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

from types import SimpleNamespace

import pytest
from fakes import FIXTURES, FakeResponse

from pipeline import fetch_recordings, recordings, zoom
from pipeline.http import FetchError

PAGE = "https://www.rockportma.gov/598/Recorded-Zoom-Meetings"
SOURCE = {"platform": "zoom", "page": PAGE,
          "boards": {"Select Board": r"\bSelect Board\b", "Planning Board": r"\bPlanning Board\b",
                     "Conservation Commission": r"\bConservation Commission\b"}}
SELECT_BOARD = ("https://rockportma-gov.zoom.us/rec/share/quEfNdgG6hufNse73QYdvbhf6QaWXu8-4Q3R2JZBeSn-NStdsm8zqyiCHg73S29J"
                ".u8akUGyJnF-a9p3k")
HOST = "https://rockportma-gov.zoom.us"
# The source with audio off: a share with neither text track is a failed try, as before audio was read.
TEXT_ONLY = {**SOURCE, "audio": False}


class FakeZoom:
    """Serves the saved listing, and one recording's share page, share-info, player page, play/info and
    captions, in the order its player asks for them."""

    def __init__(self, play_info: str = "zoom_play_info.json", share_info: dict | None = None):
        self.play_info = json.loads((FIXTURES / play_info).read_text())
        self.share_info = share_info or json.loads((FIXTURES / "zoom_share_info.json").read_text())
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        routes = [(PAGE, lambda: (FIXTURES / "zoom_listing.html").read_bytes()),
                  (f"{HOST}/rec/share/", lambda: (FIXTURES / "zoom_share.html").read_bytes()),
                  (f"{HOST}/nws/recording/1.0/play/share-info/SHARE-MEETING-ID.REDACTED?originDomain=rockportma-gov.zoom.us",
                   lambda: json.dumps(self.share_info).encode()),
                  (f"{HOST}/rec/play/PLAY-ID.REDACTED", lambda: (FIXTURES / "zoom_play.html").read_bytes()),
                  (f"{HOST}/nws/recording/1.0/play/info/PLAY-FILE-ID.REDACTED?originDomain=rockportma-gov.zoom.us",
                   lambda: json.dumps(self.play_info).encode()),
                  (f"{HOST}/rec/play/vtt?type=cc&fid=REDACTED", lambda: (FIXTURES / "zoom_captions.vtt").read_bytes()),
                  (f"{HOST}/rec/play/vtt?type=transcript&fid=REDACTED",
                   lambda: b"WEBVTT\n\n1\n00:00:07.000 --> 00:00:09.000\nKen Good: Okay, it's 5:30.\n")]
        for start, body in routes:
            if url.startswith(start):
                response = FakeResponse(body())
                response.json = lambda text=response.text: json.loads(text)
                return response
        raise AssertionError(f"unexpected URL {url}")


def test_reads_each_line_of_the_towns_page():
    found = zoom.parse((FIXTURES / "zoom_listing.html").read_text(), SOURCE)
    assert [(f["board"], f["date"], f["title"]) for f in found] == [
        ("Planning Board", "2026-12-03", "December 3, 2026 - Planning Board Meeting"),
        ("Conservation Commission", None, "November 4, 20206 - Conservation Commission Meeting"),
        ("Select Board", "2026-10-20", "October 20, 2026 - Select Board"),
        ("Planning Board", "2020-09-03", "September 3, 2020 - Planning Board Meeting")]
    # The Historical Commission, a board the source doesn't name, isn't read.
    assert found[2]["url"] == SELECT_BOARD
    assert found[2]["id"] == zoom.recording_id(SELECT_BOARD) and found[2]["id"].startswith("zoom-")
    assert "passcode_printed" not in found[2] and not found[2].get("undated")


def test_a_line_whose_date_doesnt_read_is_undated():
    found = zoom.parse((FIXTURES / "zoom_listing.html").read_text(), SOURCE)
    typo = next(f for f in found if f["board"] == "Conservation Commission")
    assert typo["date"] is None and typo["undated"]


def test_the_passcode_printed_after_the_link():
    """Rockport's 2020 lines have the "Passcode:" label pasted into the link's address, and the passcode
    after the link: the link is read without the label, and the passcode kept."""
    found = zoom.parse((FIXTURES / "zoom_listing.html").read_text(), SOURCE)
    old = next(f for f in found if f["date"] == "2020-09-03")
    assert old["passcode_printed"] and "sWKA" not in json.dumps(old)
    assert old["url"] == ("https://rockportma-gov.zoom.us/rec/share/8SWXoShm86Low0KEYuIcwnvrSRCroqB5qfz-vGrRsO_sKG1rLjIf"
                          "gZpsVYc7Y6iD.UEacQhoWcGtRIFcE")


def test_a_passcode_written_beside_the_link():
    page = ('<p>November 2, 2026 - Select Board - <a href="https://us02web.zoom.us/rec/share/abc.def">'
            'https://us02web.zoom.us/rec/share/abc.def</a> Passcode: 7h&amp;Kq2</p>'
            '<p>November 9, 2026 - Select Board, Part 1 - <a href="https://us02web.zoom.us/rec/play/ghi">Watch</a></p>')
    found = zoom.parse(page, SOURCE)
    assert [(f["title"], f.get("passcode_printed"), f["part"]) for f in found] == [
        ("November 2, 2026 - Select Board", True, None), ("November 9, 2026 - Select Board, Part 1", None, 1)]


def test_listed_boards_are_found_from_the_towns_meetings():
    found = zoom.parse((FIXTURES / "zoom_listing.html").read_text(), {**SOURCE, "boards": recordings.LISTED})
    select = next(f for f in found if f["date"] == "2026-10-20")
    assert select["board"] == recordings.LISTED
    meetings = {"sb": {"id": "sb", "date": "2026-10-20", "body": "Select Board"},
                "pb": {"id": "pb", "date": "2026-10-20", "body": "Planning Board"}}
    assert recordings.board_from_listings(select["title"], select["date"], meetings, "Rockport") == "Select Board"


def test_check_a_page_source_and_one_reading_the_listings_links():
    zoom.check(SOURCE, "source 1")
    with pytest.raises(SystemExit, match="page .or pages. is the address"):
        zoom.check({**SOURCE, "page": None, "pages": ["rockportma.gov/598"]}, "source 1")
    # An empty page, or a key misspelt, is a page source missing its page, not one reading the listings.
    with pytest.raises(SystemExit, match="page .or pages. is the address"):
        zoom.check({**SOURCE, "page": ""}, "source 1")
    with pytest.raises(SystemExit, match="unknown key url"):
        zoom.check({"platform": "zoom", "boards": "listed", "url": PAGE}, "source 1")
    recordings.check({"recordings": {"sources": [SOURCE]}})
    # Without a page, the shares the town's listings link: its boards only named, or every board's.
    listed = {"platform": "zoom", "boards": "listed"}
    assert zoom.from_meetings(listed) and zoom.boards_by_name(listed) and not zoom.from_meetings(SOURCE)
    recordings.check({"recordings": {"sources": [listed, {**listed, "boards": ["Legislative Council"]}]}})
    with pytest.raises(SystemExit, match="boards must list the boards"):
        recordings.check({"recordings": {"sources": [{**listed, "boards": {"Select Board": "Select"}}]}})


def test_the_transcript_is_the_recordings_captions():
    client = FakeZoom()
    recording = {"id": zoom.recording_id(SELECT_BOARD), "url": SELECT_BOARD, "title": "Select Board"}
    text, how = zoom.transcript(client, SOURCE, recording)
    assert how == {"model": "Zoom captions"}
    assert recording["seconds"] == 2431
    lines = text.splitlines()
    assert lines[0].startswith("[0:00:05] Backgrounds, go to background Hi everybody, it's October 20th, 2026.")
    assert "And I call a meeting of the Select Board to order." in lines[0]
    assert lines[-1].endswith("So moved. Aye. Good night, John. Thank you.")
    assert all(line.startswith("[0:") for line in lines)
    # Each step the player takes, one request each; no video or audio is asked for.
    assert [u.split("?")[0].replace(HOST, "") for u in client.urls] == [
        SELECT_BOARD.replace(HOST, ""), "/nws/recording/1.0/play/share-info/SHARE-MEETING-ID.REDACTED",
        "/rec/play/PLAY-ID.REDACTED", "/nws/recording/1.0/play/info/PLAY-FILE-ID.REDACTED", "/rec/play/vtt"]
    assert not any("ssrweb" in u or ".mp4" in u for u in client.urls)
    assert zoom.media(client, SOURCE, recording) is None


def test_a_recording_with_no_caption_track_is_a_failed_try():
    client = FakeZoom(play_info="zoom_play_info_no_captions.json")
    recording = {"url": SELECT_BOARD, "date": "2026-12-03"}
    # On its meeting's day it waits, without a failed try; from the next day, each run is a failed try.
    assert zoom.CAPTION_WAIT_DAYS == 1
    assert zoom.transcript(client, TEXT_ONLY, recording, today=date(2026, 12, 3)) is None
    with pytest.raises(FetchError, match="no caption track"):
        zoom.transcript(client, TEXT_ONLY, recording, today=date(2026, 12, 4))
    assert not any("vtt" in u for u in client.urls)


def test_without_captions_zooms_transcript_of_the_audio():
    """A host that saved no captions still has Zoom's transcript of the recording's audio (transcriptUrl), read
    the same way; it's named as that, not as captions. No audio is asked for."""
    client = FakeZoom(play_info="zoom_play_info_transcript.json")
    text, how = zoom.transcript(client, SOURCE, {"url": SELECT_BOARD, "date": "2026-12-03"}, today=date(2026, 12, 8))
    assert how == {"model": "Zoom transcript"}
    assert text == "[0:00:07] Ken Good: Okay, it's 5:30.\n"
    assert client.urls[-1].startswith(f"{HOST}/rec/play/vtt?type=transcript")
    assert not any(".mp4" in u or "ssrweb" in u for u in client.urls)


def test_a_share_that_asks_for_a_passcode_names_the_printed_one():
    client = FakeZoom(share_info={"status": True, "result": {"canPlayFromShare": False, "componentName": "need-password"}})
    with pytest.raises(FetchError, match=r"passcode or a sign-in \(need-password\); the town's page prints a passcode"):
        zoom.transcript(client, SOURCE, {"url": SELECT_BOARD, "passcode_printed": True})


def test_a_refused_share_gives_zooms_words():
    client = FakeZoom(share_info={"status": False, "errorCode": 3301, "errorMessage": "This recording does not exist."})
    with pytest.raises(FetchError, match="refused .3301: This recording does not exist."):
        zoom.transcript(client, SOURCE, {"url": SELECT_BOARD})


def test_a_broken_link_or_another_host_is_a_failed_try():
    class Removed(FakeZoom):
        def get(self, url):
            return FakeResponse(b"<html><body>This recording does not exist.</body></html>")
    with pytest.raises(FetchError, match="names no recording"):
        zoom.transcript(Removed(), SOURCE, {"url": SELECT_BOARD})
    with pytest.raises(FetchError, match="isn't a Zoom address"):
        zoom.transcript(FakeZoom(), SOURCE, {"url": "https://example.org/rec/share/abc"})


VTT = """WEBVTT

NOTE made by hand

1
00:00:01.000 --> 00:00:04.000
<v Jane Doe>I call the meeting <i>to order</i>.</v>

2
00:00:04.000 --> 00:00:06.500
<v Jane Doe>Roll call.

3
00:00:06.500 --> 00:00:08.000
<v John Roe>Here &amp; ready.

4
00:00:20.000 --> 00:00:22.000
<v John Roe>After a pause.

00:01:00.000 --> 00:01:30.000
No speaker named.

01:02:03.000 --> 01:02:05.000
An hour in.
"""


def test_captions_become_paragraphs_with_their_time():
    assert zoom.transcript_text(VTT) == (
        "[0:00:01] Jane Doe: I call the meeting to order. Roll call.\n"
        "[0:00:06] John Roe: Here & ready.\n"
        "[0:00:20] John Roe: After a pause.\n"
        "[0:01:00] No speaker named.\n"
        "[1:02:03] An hour in.\n")


def test_a_long_run_of_captions_is_cut_into_paragraphs():
    vtt = "WEBVTT\n\n" + "\n\n".join(f"00:{i // 60:02d}:{i % 60:02d}.000 --> 00:{(i + 5) // 60:02d}:{(i + 5) % 60:02d}.000\n"
                                      f"words {i}" for i in range(0, 150, 5))
    lines = zoom.transcript_text(vtt).splitlines()
    assert [line.split("]")[0] + "]" for line in lines] == ["[0:00:00]", "[0:01:00]", "[0:02:00]"]


def test_empty_captions_are_a_failed_try():
    class Empty(FakeZoom):
        def get(self, url):
            response = super().get(url)
            if "vtt" in url:
                return FakeResponse(b"WEBVTT\n\n")
            return response
    with pytest.raises(FetchError, match="caption track is empty"):
        zoom.transcript(Empty(), SOURCE, {"url": SELECT_BOARD})


# ---- In the recordings run ---------------------------------------------------------------------------

class Storage:
    def __init__(self):
        self.files = {}

    def put(self, folder, name, data):
        self.files[f"{folder}/{name}"] = data


def config():
    return {"town": {"name": "Rockport"}, "site": {"timezone": "America/New_York", "user_agent": "test"},
            "recordings": {"since": "2026-10-01", "max_age_days": 60, "sources": [SOURCE]}}


def text_only():
    settings = config()
    settings["recordings"]["sources"] = [TEXT_ONLY]
    return settings


def test_the_run_transcribes_from_captions_and_reports_the_undated_line(tmp_path, monkeypatch):
    meetings_dir = tmp_path / "meetings"
    meetings_dir.mkdir()
    sb = {"id": "sb-1020", "date": "2026-10-20", "body": "Select Board", "status": "held"}
    monkeypatch.setattr(fetch_recordings.listings, "read", lambda data_dir: ({"sb-1020": sb}, {}))
    storage = Storage()
    monkeypatch.setattr(fetch_recordings, "open_documents", lambda config, data_dir: storage)
    client = FakeZoom()
    status = fetch_recordings.run(config(), client, tmp_path,
                                  now=datetime(2026, 12, 8, 9, tzinfo=ZoneInfo("America/New_York")), hours=1,
                                  load_model=lambda: pytest.fail("Whisper isn't needed"))
    name = zoom.recording_id(SELECT_BOARD)
    assert status["transcribed"] == [name]
    assert status["hours"] == {"zoom": 0.68}
    assert any("its date doesn't read" in line and "20206" in line for line in status["unmatched"])
    saved = recordings.load(tmp_path)[name]
    assert saved["meeting"] == "sb-1020" and saved["transcript"]["model"] == "Zoom captions"
    assert saved["transcript"]["seconds"] == 2431
    assert storage.files[f"transcripts/{name}.txt"].startswith(b"[0:00:05] ")
    assert not any(k.startswith("recordings/") for k in storage.files)


def test_a_recording_without_captions_stops_after_its_tries(tmp_path, monkeypatch):
    (tmp_path / "meetings").mkdir()
    sb = {"id": "sb-1020", "date": "2026-10-20", "body": "Select Board", "status": "held"}
    monkeypatch.setattr(fetch_recordings.listings, "read", lambda data_dir: ({"sb-1020": sb}, {}))
    monkeypatch.setattr(fetch_recordings, "open_documents", lambda config, data_dir: Storage())
    now = datetime(2026, 12, 8, 9, tzinfo=ZoneInfo("America/New_York"))
    # Past CAPTION_WAIT_DAYS after the meeting (2026-10-20), each run is a failed try.
    for _ in range(recordings.MAX_TRIES):
        status = fetch_recordings.run(text_only(), FakeZoom("zoom_play_info_no_captions.json"), tmp_path, now=now)
        assert any("no caption track" in e for e in status["errors"])
    client = FakeZoom("zoom_play_info_no_captions.json")
    status = fetch_recordings.run(text_only(), client, tmp_path, now=now)
    assert status["errors"] == [] and client.urls == [PAGE]
    assert recordings.load(tmp_path)[zoom.recording_id(SELECT_BOARD)]["error"] == "Zoom: no caption track"


def test_reading_captions_is_counted_as_a_minute():
    assert fetch_recordings.likely_seconds({"platform": "zoom", "seconds": 4 * 3600}) == zoom.LIKELY_SECONDS


# ---- What the review of other pages' layouts found -----------------------------------------------------

def test_two_meetings_on_one_line_of_the_page_are_each_their_own():
    page = ('<p>October 1, 2026 - Select Board - <a href="https://us02web.zoom.us/rec/share/a1">link</a>'
            ' October 2, 2026 - Planning Board - <a href="https://us02web.zoom.us/rec/share/b2">link</a>'
            ' Part 2 <a href="https://us02web.zoom.us/rec/share/b3">link</a></p>')
    found = zoom.parse(page, SOURCE)
    assert [(f["board"], f["date"], f["part"]) for f in found] == [
        ("Select Board", "2026-10-01", None), ("Planning Board", "2026-10-02", None), ("Planning Board", "2026-10-02", 2)]


def test_a_link_written_out_as_its_address_isnt_its_title():
    page = ('<p>October 1, 2026 - Select Board <a href="http://us02web.zoom.us/rec/share/a1">https://us02web.zoom.'
            '<wbr>us/rec/share/a1</a>, Part 2 <a href="https://x.zoomgov.com/rec/play/a2">x.zoomgov.com/rec/play/a2</a></p>'
            '<p>October 2, 2026 - Select Board <a href="https://us02web.zoom.us/rec/share/c3?startTime=1">c</a>'
            ' <a href="https://us02web.zoom.us/rec/share/c3?startTime=2">c</a></p>')
    found = zoom.parse(page, SOURCE)
    assert [(f["title"], f["url"]) for f in found] == [
        ("October 1, 2026 - Select Board", "https://us02web.zoom.us/rec/share/a1"),
        ("October 1, 2026 - Select Board Part 2", "https://x.zoomgov.com/rec/play/a2"),
        # The same recording, linked twice, is read once.
        ("October 2, 2026 - Select Board", "https://us02web.zoom.us/rec/share/c3?startTime=1")]


def test_a_date_without_its_year_is_read_near_the_runs_day():
    page = '<h3>2026</h3><p>October 1 - Select Board <a href="https://us02web.zoom.us/rec/share/a1">a</a></p>'
    assert zoom.parse(page, SOURCE, near=date(2026, 12, 8))[0]["date"] == "2026-10-01"
    # A year mistyped isn't read past, near or not.
    typo = '<p>November 4, 20206 - Select Board <a href="https://us02web.zoom.us/rec/share/a1">a</a></p>'
    assert zoom.parse(typo, SOURCE, near=date(2026, 12, 8))[0]["date"] is None


def test_with_every_board_listed_a_line_naming_no_body_isnt_read():
    page = ('<p>Instructions for joining - how-to video <a href="https://us02web.zoom.us/rec/share/h1">h</a></p>'
            '<p><a href="https://us02web.zoom.us/rec/share/h2">https://us02web.zoom.us/rec/share/h2</a></p>'
            '<p>October 1, 2026 - Select Board <a href="https://us02web.zoom.us/rec/share/a1">a</a></p>')
    assert [f["title"] for f in zoom.parse(page, {**SOURCE, "boards": recordings.LISTED})] == [
        "October 1, 2026 - Select Board"]


def test_a_passcode_label_with_nothing_after_it():
    page = '<p>October 1, 2026 - Select Board <a href="https://us02web.zoom.us/rec/share/a1%C2%A0Passcode:">a</a></p>'
    found = zoom.parse(page, SOURCE)
    assert found[0]["url"] == "https://us02web.zoom.us/rec/share/a1" and "passcode_printed" not in found[0]


def test_an_undated_line_is_reported_only_among_the_meetings_read():
    found = zoom.find(FakeZoom(), SOURCE, "2026-10-09", "America/New_York", today=date(2026, 12, 8))
    assert [f["date"] for f in found] == ["2026-12-03", None, "2026-10-20"]
    # Once the lines around it are older than the run reads, it's no longer given.
    later = zoom.find(FakeZoom(), SOURCE, "2026-10-21", "America/New_York", today=date(2026, 12, 8))
    assert [f["date"] for f in later] == ["2026-12-03"]


def test_check_takes_several_pages():
    zoom.check({"platform": "zoom", "pages": ["https://town.gov", "https://town.gov/2025"], "boards": {}}, "s")
    with pytest.raises(SystemExit):
        zoom.check({"platform": "zoom", "pages": [""], "boards": {}}, "s")


class Latin1Captions(FakeZoom):
    """Answers the captions as requests would decode text/vtt sent without a charset: as Latin-1."""

    def get(self, url):
        response = super().get(url)
        if "vtt" in url:
            response.text = response.content.decode("latin-1")
        return response


def test_captions_are_read_as_utf8():
    text, _ = zoom.transcript(Latin1Captions(), SOURCE, {"url": SELECT_BOARD})
    assert "Don, I\u2026 good night" in text and "\u00e2" not in text


def test_absolute_addresses_zoom_answers_with():
    info = json.loads((FIXTURES / "zoom_play_info.json").read_text())
    info["result"]["ccUrl"] = HOST + info["result"]["ccUrl"]
    share = json.loads((FIXTURES / "zoom_share_info.json").read_text())
    share["result"]["redirectUrl"] = HOST + share["result"]["redirectUrl"]
    client = FakeZoom(share_info=share)
    client.play_info = info
    assert zoom.transcript(client, SOURCE, {"url": SELECT_BOARD})
    # Another host's address isn't followed.
    info["result"]["ccUrl"] = "https://example.org/rec/play/vtt"
    # Nor is the audio transcribed for it: a text track it can't read is an error.
    with pytest.raises(FetchError, match="text track's address isn't on its own Zoom host"):
        zoom.transcript(client, TEXT_ONLY, {"url": SELECT_BOARD})


def test_an_answer_that_isnt_a_json_object_is_a_failed_try():
    with pytest.raises(FetchError, match="not a JSON object"):
        zoom.transcript(FakeZoom(share_info=["not an object"]), SOURCE, {"url": SELECT_BOARD})


def test_speakers_named_at_the_start_of_cues():
    vtt = ("WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\nJane Doe: First.\n\n"
           "2\n00:00:03.000 --> 00:00:05.000\nJohn Roe: Second.\n\n"
           "3\n00:00:05.000 --> 00:00:07.000\nRoll call vote: Laura?\n")
    assert zoom.transcript_text(vtt) == ("[0:00:01] Jane Doe: First.\n[0:00:03] John Roe: Second.\n"
                                         "[0:00:05] Roll call vote: Laura?\n")


# ---- Other shapes of page: a table's rows, a CivicPlus Agenda Center's media cells ----------------------

HAMDEN = {"platform": "zoom", "page": "https://www.hamden.org/boe-meeting-agendas-minutes", "boards": recordings.LISTED}
HAMDEN_BOARDS = ["Board of Education", "Board of Education Curriculum Committee", "Board of Education Finance Committee",
                 "Board of Education Operations Committee", "Board of Education Personnel Committee",
                 "Board of Education Policy Committee", "Finance Commission", "Legislative Council"]


def every_board_listed(boards, day):
    return {b: {"id": b, "date": day, "body": b} for b in boards}


def test_a_link_in_its_own_line_of_a_tables_cell_has_its_rows_words():
    """Hamden's rows: "11/30/26 | Personnel Committee Meeting | Agenda | Minutes<br>Recording". The link's own
    line ("Recording") names no meeting; its row's date and board do."""
    found = zoom.parse((FIXTURES / "zoom_hamden_table.html").read_text(), HAMDEN, near=date(2026, 12, 8))
    assert [(f["date"], f["title"]) for f in found] == [
        ("2026-11-30", "11/30/26 | Personnel Committee Meeting"), ("2026-11-18", "11/18/26 | Curriculum Committee Meeting"),
        ("2026-11-17", "11/17/26 | Policy Committee Meeting"), ("2026-11-10", "11/10/26 | Board of Education Meeting"),
        ("2026-11-10", "11/10/26 | Finance Committee Meeting")]
    assert all(f["board"] == recordings.LISTED and f["part"] is None for f in found)
    # Each is of the board the town lists that day, its committees listed under the Board of Education's name.
    boards = [recordings.board_from_listings(f["title"], f["date"], every_board_listed(HAMDEN_BOARDS, f["date"]),
                                             "Hamden") for f in found]
    assert boards == ["Board of Education Personnel Committee", "Board of Education Curriculum Committee",
                      "Board of Education Policy Committee", "Board of Education", "Board of Education Finance Committee"]


def test_a_rows_parts_and_a_table_laying_out_the_page():
    page = ('<table><tr><td>11/10/26</td><td>Board of Education Meeting</td><td>'
            '<a href="https://hamden.zoom.us/rec/share/p1">Recording Part 1</a><br>'
            '<a href="https://hamden.zoom.us/rec/share/p2">Recording Part 2</a></td></tr></table>'
            # A table of one cell, its lines in it, is no row of a meeting's: each line is its own.
            '<table><tr><td><p>October 1, 2026 - Select Board <a href="https://us02web.zoom.us/rec/share/a1">a</a></p>'
            '<p><a href="https://us02web.zoom.us/rec/share/a2">How to join</a></p></td></tr></table>')
    found = zoom.parse(page, {**HAMDEN, "boards": {"Board of Education": "Board of Education", "Select Board": "Select Board"}},
                       near=date(2026, 12, 8))
    assert [(f["title"], f["part"]) for f in found] == [
        # The first link's line has the row's words before it; the second's is its row's.
        ("11/10/26 Board of Education Meeting Recording Part 1", 1),
        ("11/10/26 | Board of Education Meeting Recording Part 2", 2), ("October 1, 2026 - Select Board", None)]


# Lines of Rockport's page (rockportma.gov/598) naming no kind of body, and the boards Rockport lists.
ROCKPORT_BOARDS = ["Ad Hoc Water Committee", "Affordable Housing Trust", "DPW Commissioners", "Finance Committee",
                   "Government and By-Law Committee", "Planning Board", "Select Board"]
ROCKPORT_LINES = {
    "November 12, 2026 - Rockport Affordable Housing Trust": "Affordable Housing Trust",
    "October 22, 2026 - Rockport Affordable Housing Trust Meeting": "Affordable Housing Trust",
    "September 10, 2026 - Affordable Housing Trust Fund Meeting": "Affordable Housing Trust",
    "December 8, 2026 - DPW Commissioners Meeting": "DPW Commissioners",
    "March 3, 2026 - DPW Commissioners Workshop Meeting": "DPW Commissioners",
    "August 18, 2026 - Ad Hoc Water Meeting": "Ad Hoc Water Committee",
    "June 2, 2026 - Town Government And By-Law Meeting": "Government and By-Law Committee",
    # Still not: a misspelled kind of body, a group the town doesn't list, a line of a date alone.
    "May 13, 2026 - Finance Comittee Meeting": None,
    "April 7, 2026 - Green Community Task Force Meeting": None,
    "December 6, 2022": None,
}


def test_with_every_board_listed_a_dated_line_is_matched_by_the_towns_board_names():
    page = "".join(f'<p>{line} - <a href="https://rockportma-gov.zoom.us/rec/share/r{i}">link</a></p>'
                   for i, line in enumerate(ROCKPORT_LINES))
    page += '<p>Long Beach Listening Session <a href="https://rockportma-gov.zoom.us/rec/share/u1">link</a></p>'
    found = zoom.parse(page, {**SOURCE, "boards": recordings.LISTED}, near=date(2026, 12, 8))
    # Every dated line is given, whatever it names; an undated one naming no kind of body isn't.
    assert [f["title"] for f in found] == list(ROCKPORT_LINES)
    boards = {f["title"]: recordings.board_from_listings(f["title"], f["date"],
                                                         every_board_listed(ROCKPORT_BOARDS, f["date"]), "Rockport")
              for f in found}
    assert boards == ROCKPORT_LINES


def test_a_line_naming_no_listed_board_isnt_kept_nor_reported(tmp_path, monkeypatch):
    (tmp_path / "meetings").mkdir()
    page = ('<p>December 1, 2026 - DPW Commissioners Meeting <a href="https://rockportma-gov.zoom.us/rec/share/d1">a</a></p>'
            '<p>December 2, 2026 - Green Community Task Force Meeting <a href="https://rockportma-gov.zoom.us/rec/share/g1">'
            'a</a></p>')

    class Page:
        def get(self, url):
            return FakeResponse(page.encode())

    dpw = {"id": "dpw-1201", "date": "2026-12-01", "body": "DPW Commissioners", "status": "held"}
    source = {"platform": "zoom", "page": PAGE, "boards": recordings.LISTED}
    store = {}
    counts = fetch_recordings.find({**config(), "recordings": {"sources": [source]}}, Page(), store, {"dpw-1201": dpw},
                                   {}, "2026-11-01", "2026-12-08", "stamp")
    assert [(r["board"], r["meeting"]) for r in store.values()] == [("DPW Commissioners", "dpw-1201")]
    assert counts["unmatched"] == []


BANGOR = "https://www.bangormaine.gov"
AGENDA_CENTER = {"platform": "zoom", "agenda_center": BANGOR, "boards": recordings.LISTED}


def test_an_agenda_centers_media_cells():
    """Bangor's: a row's Zoom recording is its meeting's, by its date and category; a YouTube video, or no
    media, isn't read."""
    found = zoom.parse_agenda_center((FIXTURES / "agendacenter_media.html").read_text(), AGENDA_CENTER, BANGOR)
    assert [(f["date"], f["title"], f["listing"]) for f in found] == [
        ("2026-11-17", "Advisory Committee on Racial Equity, Inclusion and Human Rights Regular Meeting Agenda (PDF)",
         "agendacenter-980"),
        ("2026-11-10", "Board of Assessment Review Regular Meeting Agenda (PDF)", "agendacenter-972")]
    assert found[0]["url"] == ("https://us02web.zoom.us/rec/share/ve5E3nsspaKFw-AxSSzd3pa1L7Mf3sIlwWuZy-Hqgfk8y43WhVLwt"
                               "NXZuqB7kDgv.UDSiXXAVGH2xLWsb?from=hub")
    assert all(f["board"] == recordings.LISTED and f["platform"] == "zoom" and f["part"] is None for f in found)
    # With boards named, each is its category's board's, by the board's pattern.
    named = zoom.parse_agenda_center((FIXTURES / "agendacenter_media.html").read_text(),
                                     {**AGENDA_CENTER, "boards": {"Board of Assessment Review": "Assessment Review"}}, BANGOR)
    assert [(f["board"], f["date"]) for f in named] == [("Board of Assessment Review", "2026-11-10")]


def test_an_agenda_center_recording_is_matched_to_the_listing_its_posted_with():
    found = zoom.parse_agenda_center((FIXTURES / "agendacenter_media.html").read_text(), AGENDA_CENTER, BANGOR)
    meetings = {"agendacenter-972": {"id": "agendacenter-972", "date": "2026-11-10", "body": "Board of Assessment Review"}}
    assert fetch_recordings.listed_board(found[1], meetings, {}) == "Board of Assessment Review"
    assert recordings.match({**found[1], "board": "Board of Assessment Review"}, meetings) == ("agendacenter-972", "matched")


def test_an_agenda_center_title_names_its_categorys_board_and_a_rows_parts():
    page = ('<h2 tabindex="0" role="button" class="active" aria-controls="category-panel-37">City Council</h2>'
            '<tr id="row1" class="catAgendaRow"><td><a id="11092026-2001" href="/AgendaCenter/ViewFile/Agenda/_11092026-2001">'
            'Finance Committee Agenda</a></td><td class="media">'
            '<a href="https://us02web.zoom.us/rec/share/f1">Part 1</a> <a href="https://us02web.zoom.us/rec/share/f2">Part 2'
            '</a> <a href="https://www.youtube.com/watch?v=x">YouTube</a></td></tr>')
    found = zoom.parse_agenda_center(page, AGENDA_CENTER, BANGOR)
    assert [(f["title"], f["part"]) for f in found] == [("City Council - Finance Committee Agenda", 1),
                                                        ("City Council - Finance Committee Agenda", 2)]
    meetings = every_board_listed(["City Council", "City Council Finance Committee"], "2026-11-09")
    assert recordings.board_from_listings(found[0]["title"], "2026-11-09", meetings, "Bangor") == "City Council Finance Committee"
    assert zoom.agenda_center_title({"category": "Health, Board of", "title": "Agenda"}) == "Board of Health - Agenda"


def test_an_agenda_center_is_read_with_one_search_a_month():
    class Search:
        urls = []

        def get(self, url):
            self.urls.append(url)
            return FakeResponse((FIXTURES / "agendacenter_media.html").read_bytes())

    client = Search()
    found = zoom.find(client, {**AGENDA_CENTER, "agenda_center": f"{BANGOR}/AgendaCenter/"}, "2026-11-15",
                      "America/New_York", today=date(2026, 12, 8))
    assert client.urls == [f"{BANGOR}/AgendaCenter/Search/?term=&CIDs=all&startDate=11/15/2026&endDate=11/30/2026"
                           "&dateRange=&dateSelector=",
                           f"{BANGOR}/AgendaCenter/Search/?term=&CIDs=all&startDate=12/01/2026&endDate=12/08/2026"
                           "&dateRange=&dateSelector="]
    # Both months' searches list the same rows here: each recording is found once.
    assert [f["date"] for f in found] == ["2026-11-17"]


def test_an_agenda_center_in_one_month_is_one_search():
    class Search:
        urls = []

        def get(self, url):
            self.urls.append(url)
            return FakeResponse((FIXTURES / "agendacenter_media.html").read_bytes())

    client = Search()
    zoom.find(client, {**AGENDA_CENTER, "agenda_center": f"{BANGOR}/AgendaCenter/"}, "2026-12-01",
              "America/New_York", today=date(2026, 12, 8))
    assert client.urls == [f"{BANGOR}/AgendaCenter/Search/?term=&CIDs=all&startDate=12/01/2026&endDate=12/08/2026"
                           "&dateRange=&dateSelector="]


def test_check_an_agenda_center_source():
    zoom.check(AGENDA_CENTER, "s")
    recordings.check({"recordings": {"sources": [AGENDA_CENTER]}})
    for wrong in ({**AGENDA_CENTER, "agenda_center": "bangormaine.gov"}, {**AGENDA_CENTER, "page": PAGE},
                  {**AGENDA_CENTER, "agenda_center": f"{BANGOR}/AgendaCenter/Search"}):
        with pytest.raises(SystemExit, match="agenda_center"):
            zoom.check(wrong, "s")


# ---- Zoom's newer player --------------------------------------------------------------------------------

UNIFIED_SHARE = "https://zoom.us/rec/share/U7FY4s-P5nhls9uTq3akCd2eUC2tjaRZ80T-oGcFti5JbGbD6lvZ9AMgyuWZGoE.ZJ_LcEPGO6TNZ6AB"


class FakeUnified:
    """Serves a share page in Zoom's newer player, and its answers: the recording's, its features', and its
    caption track."""

    def __init__(self, play_info="zoom_unified_play_info.json", features="zoom_unified_features.json"):
        self.play_info, self.features = play_info, features
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        routes = [("https://zoom.us/rec/share/", "zoom_unified_share.html"),
                  ("https://zoom.us/nws/recording/2.0/share/UNIFIED-RECORDING-ID/feature-config?pageType=web", self.features),
                  ("https://zoom.us/nws/recording/2.0/share/UNIFIED-RECORDING-ID?pageType=web", self.play_info),
                  ("https://zoom.us/nws/recording/2.0/share/UNIFIED-FILE-ID/play/vtt?type=cc&action=play&pageType=web",
                   "zoom_unified_captions.vtt")]
        for start, name in routes:
            if url == start or (start.endswith("/") and url.startswith(start)):
                response = FakeResponse((FIXTURES / name).read_bytes())
                response.json = lambda text=response.text: json.loads(text)
                return response
        raise AssertionError(f"unexpected URL {url}")


def test_the_newer_players_captions():
    client = FakeUnified()
    recording = {"url": UNIFIED_SHARE, "date": "2026-11-03"}
    text, how = zoom.transcript(client, SOURCE, recording)
    assert how == {"model": "Zoom captions"} and recording["seconds"] == 6312
    assert text.startswith("[0:00:05] Okay, welcome. Today is the November 3rd, 2026 meeting of the South Burlington "
                           "Development Review Board.")
    # The share's page, the recording's answer, its features', the caption track; no video or audio.
    assert [u.replace("https://zoom.us", "").split("?")[0] for u in client.urls] == [
        UNIFIED_SHARE.replace("https://zoom.us", ""), "/nws/recording/2.0/share/UNIFIED-RECORDING-ID",
        "/nws/recording/2.0/share/UNIFIED-RECORDING-ID/feature-config", "/nws/recording/2.0/share/UNIFIED-FILE-ID/play/vtt"]
    assert not any("ssrweb" in u or ".mp4" in u for u in client.urls)


def test_the_newer_player_refusing_a_share_gives_its_words():
    with pytest.raises(FetchError, match="doesn't play: You don't have permission to view this video"):
        zoom.transcript(FakeUnified(play_info="zoom_unified_restricted.json"), SOURCE, {"url": UNIFIED_SHARE})
    with pytest.raises(FetchError, match=r"passcode or a sign-in \(verifyPasscode\); the town's page prints a passcode"):
        zoom.transcript(FakeUnified(play_info="zoom_unified_passcode.json"), SOURCE,
                        {"url": UNIFIED_SHARE, "passcode_printed": True})


def test_the_newer_player_with_no_caption_track(tmp_path):
    features = json.loads((FIXTURES / "zoom_unified_features.json").read_text())
    del features["result"]["captions"]
    (tmp_path / "features.json").write_text(json.dumps(features))
    client = FakeUnified(features=str(tmp_path / "features.json"))
    recording = {"url": UNIFIED_SHARE, "date": "2026-11-03"}
    assert zoom.transcript(client, SOURCE, recording, today=date(2026, 11, 3)) is None
    with pytest.raises(FetchError, match="no caption track"):
        zoom.transcript(client, SOURCE, recording, today=date(2026, 12, 8))
    assert not any("vtt" in u for u in client.urls)


def test_a_row_left_without_its_end_and_a_row_of_two_cells():
    page = ('<table><tr><td>11/30/26</td><td>Select Board Meeting</td><td><a href="x">Minutes</a><br>'
            '<a href="https://us02web.zoom.us/rec/share/s1">Recording</a></td>'
            '<tr><td>11/18/26</td><td>Planning Board Meeting</td><td><a href="x">Minutes</a><br>'
            '<a href="https://us02web.zoom.us/rec/share/p1">Recording</a></td></table>'
            '<table><tr><td>11/10/26 Select Board</td><td><a href="x">Agenda</a><br>'
            '<a href="https://us02web.zoom.us/rec/share/s2">Recording</a></td></tr></table>')
    found = zoom.parse(page, SOURCE, near=date(2026, 12, 8))
    assert [(f["date"], f["title"]) for f in found] == [
        ("2026-11-30", "11/30/26 | Select Board Meeting"), ("2026-11-18", "11/18/26 | Planning Board Meeting"),
        ("2026-11-10", "11/10/26 Select Board")]


def test_the_newer_players_answers_are_on_the_host_its_page_names():
    class TownAddress(FakeUnified):
        def get(self, url):
            if url.startswith("https://hamden.zoom.us/rec/share/"):
                self.urls.append(url)
                return super().get(UNIFIED_SHARE)
            return super().get(url)

    client = TownAddress()
    zoom.transcript(client, SOURCE, {"url": "https://hamden.zoom.us/rec/share/abc", "date": "2026-11-03"})
    assert all(u.startswith("https://zoom.us/nws/") for u in client.urls[2:])


def test_an_answer_giving_neither_the_recording_nor_a_page(tmp_path):
    (tmp_path / "empty.json").write_text('{"status": true, "result": {}}')
    with pytest.raises(FetchError, match="neither the recording nor the page"):
        zoom.transcript(FakeUnified(play_info=str(tmp_path / "empty.json")), SOURCE, {"url": UNIFIED_SHARE})


def test_an_agenda_center_categorys_alias():
    row = {"category": "BOH", "title": "Agenda"}
    assert zoom.agenda_center_title(row, {"BOH": "Board of Health"}) == "Board of Health - Agenda"


class FakeYouTube:
    """A backup platform with the same meeting's recording, whose transcript it makes."""
    READS_TRANSCRIPT = False

    def __init__(self):
        self.made = []

    def find(self, client, source, since, timezone):
        return [{"id": "youtube-sb1020", "platform": "youtube", "board": "Select Board", "date": "2026-10-20",
                 "title": "Select Board October 20, 2026", "url": "https://www.youtube.com/watch?v=sb1020",
                 "seconds": 2431}]

    def media(self, client, source, recording):
        return None

    def transcript(self, client, source, recording, storage=None, today=None):
        self.made.append(recording["id"])
        return "[0:00:05] Made from the video.\n", {"model": "gemini-x"}


def test_a_meetings_youtube_recording_is_transcribed_once_its_zoom_one_has_no_captions(tmp_path, monkeypatch):
    """The Zoom recording, chosen first, has no caption track: it waits on the meeting's day, fails each run
    from the next, and in the run it's out of tries the YouTube recording is transcribed."""
    (tmp_path / "meetings").mkdir()
    sb = {"id": "sb-1020", "date": "2026-10-20", "body": "Select Board", "status": "held"}
    monkeypatch.setattr(fetch_recordings.listings, "read", lambda data_dir: ({"sb-1020": sb}, {}))
    monkeypatch.setattr(fetch_recordings, "open_documents", lambda config, data_dir: Storage())
    youtube = FakeYouTube()
    monkeypatch.setattr(recordings, "platform", lambda name: youtube if name == "youtube" else zoom)
    settings = {**config(), "recordings": {"since": "2026-10-01", "max_age_days": 60,
                                           "sources": [TEXT_ONLY, {"platform": "youtube", "boards": "listed"}]}}

    def run(day, hour):
        return fetch_recordings.run(settings, FakeZoom("zoom_play_info_no_captions.json"), tmp_path,
                                    now=datetime(2026, 10, day, hour, tzinfo=ZoneInfo("America/New_York")),
                                    load_model=lambda: pytest.fail("Whisper isn't needed"))

    name = zoom.recording_id(SELECT_BOARD)
    first = run(20, 23)
    assert first["not_ready"] == [name] and first["transcribed"] == [] and youtube.made == []
    for _ in range(recordings.MAX_TRIES - 1):
        status = run(21, 6)
        assert any("no caption track" in e for e in status["errors"]) and youtube.made == []
    last = run(21, 12)
    assert last["transcribed"] == ["youtube-sb1020"]
    saved = recordings.load(tmp_path)
    assert saved["youtube-sb1020"]["transcript"]["model"] == "gemini-x" and saved[name]["tries"] == recordings.MAX_TRIES


# ---- Shares the town's meeting listings link (a CivicClerk portal's) ------------------------------------

TOKEN = "DDE35HlHVcohhmJQYAAAIAAAAPT45gD_eP69"
LINKED = f"{SELECT_BOARD}?pwd={TOKEN}"


def listing(id_, body, day, **extra):
    return {"id": id_, "date": day, "body": body, "title": f"{body} Regular Meeting", "status": "scheduled",
            "source": "civicclerk", **extra}


def test_a_share_link_is_only_a_recordings_address():
    assert zoom.share_link(f" {LINKED} ") == LINKED
    assert zoom.share_link("http://hamden.zoom.us/rec/play/abc") == "https://hamden.zoom.us/rec/play/abc"
    # Through a mail filter's wrapper, the address it wraps (pipeline/wrapped_links.py).
    assert zoom.share_link("https://linkprotect.cudasvc.com/url?a=https%3a%2f%2fhamden.zoom.us%2frec%2fshare%2fx"
                           "%3fpwd%3dT&c=E,1,abc,,&typo=1") == "https://hamden.zoom.us/rec/share/x?pwd=T"
    # A live meeting's link (wrapped or not), a YouTube video, nothing: not a recording.
    for text in ("https://hamden.zoom.us/j/81223955364?pwd=x", "https://www.youtube.com/watch?v=T0wJJCwzNfc",
                 "https://linkprotect.cudasvc.com/url?a=https%3a%2f%2fhamden.zoom.us%2fj%2f8122", "", None):
        assert zoom.share_link(text) is None


def test_a_wrapped_link_on_a_page_and_in_an_agenda_centers_media_cell():
    wrapped = ("https://nam12.safelinks.protection.outlook.com/?url=https%3A%2F%2Frockportma-gov.zoom.us%2Frec%2Fshare"
               "%2Fabc.def&data=05%7C01&reserved=0")
    page = f'<p>October 20, 2026 - Select Board - <a href="{wrapped.replace("&", "&amp;")}">Recording</a></p>'
    found = zoom.parse(page, SOURCE, near=date(2026, 12, 8))
    assert [(f["board"], f["date"], f["url"]) for f in found] == [
        ("Select Board", "2026-10-20", "https://rockportma-gov.zoom.us/rec/share/abc.def")]


def test_the_shares_the_listings_link_each_with_its_meeting():
    meetings = {m["id"]: m for m in [
        # The council and the committees it met as that night link one recording: it's the council's.
        listing("civicclerk-8541", "Legislative Council Human Services Committee", "2026-09-14", zoom_url=LINKED),
        listing("civicclerk-8536", "Legislative Council", "2026-09-14", zoom_url=LINKED),
        listing("civicclerk-8540", "Legislative Council Finance Committee", "2026-09-14", zoom_url=LINKED),
        listing("civicclerk-7547", "Energy Use & Climate Change Commission", "2026-09-14",
                zoom_url="https://hamden.zoom.us/rec/share/energy"),
        # Cancelled, before since, or linking nothing: not read.
        listing("civicclerk-1", "Board of Ethics", "2026-10-13", zoom_url="https://hamden.zoom.us/rec/share/e",
                status="cancelled"),
        listing("civicclerk-2", "Tree Commission", "2026-08-30", zoom_url="https://hamden.zoom.us/rec/share/t"),
        listing("civicclerk-3", "Fire Commission", "2026-09-20"),
    ]}
    found = zoom.find(None, {"platform": "zoom", "boards": "listed"}, "2026-09-01", "America/New_York",
                      meetings=meetings)
    assert {f["listing"]: (f["board"], f["url"]) for f in found} == {
        "civicclerk-8536": ("Legislative Council", LINKED),
        "civicclerk-7547": ("Energy Use & Climate Change Commission", "https://hamden.zoom.us/rec/share/energy")}
    council = next(f for f in found if f["listing"] == "civicclerk-8536")
    assert council["id"] == zoom.recording_id(SELECT_BOARD) and council["date"] == "2026-09-14"
    # Named boards: only theirs, the committee's where the council isn't named.
    named = zoom.find(None, {"platform": "zoom", "boards": ["Legislative Council Finance Committee"]}, "2026-09-01",
                      "America/New_York", meetings=meetings)
    assert [(f["listing"], f["board"]) for f in named] == [("civicclerk-8540", "Legislative Council Finance Committee")]


def test_parent_first_else_as_listed():
    a, b = {"body": "Arts Commission"}, {"body": "Library Board"}
    assert zoom.parent_first([a, b]) == [a, b]
    council, committee = {"body": "Legislative Council"}, {"body": "Legislative Council Audit Committee"}
    assert zoom.parent_first([committee, council]) == [council, committee]


def test_a_links_own_passcode_is_sent_as_the_link_sends_it():
    client = FakeZoom()
    recording = {"id": zoom.recording_id(LINKED), "url": LINKED, "title": "Legislative Council"}
    text, _ = zoom.transcript(client, {"platform": "zoom", "boards": "listed"}, recording)
    assert text.startswith("[0:00:05] ")
    share_info, player = client.urls[1], client.urls[2]
    assert share_info.endswith(f"?originDomain=rockportma-gov.zoom.us&pwd={TOKEN}")
    assert player == f"{HOST}/rec/play/PLAY-ID.REDACTED?pwd={TOKEN}"
    # Only to the share's and the player's requests, as the link sends it.
    assert not any("pwd" in u for u in client.urls[3:])
    # A link without one sends none.
    client = FakeZoom()
    zoom.transcript(client, SOURCE, {"url": SELECT_BOARD})
    assert not any("pwd" in u for u in client.urls)
    assert zoom.link_passcode(f"{SELECT_BOARD}?startTime=1&pwd=") is None


def test_the_run_reads_the_share_a_meetings_listing_links(tmp_path, monkeypatch):
    (tmp_path / "meetings").mkdir()
    meetings = {m["id"]: m for m in [
        listing("civicclerk-8536", "Legislative Council", "2026-11-30", zoom_url=LINKED),
        listing("civicclerk-8540", "Legislative Council Finance Committee", "2026-11-30", zoom_url=LINKED)]}
    monkeypatch.setattr(fetch_recordings.listings, "read", lambda data_dir: (meetings, {}))
    storage = Storage()
    monkeypatch.setattr(fetch_recordings, "open_documents", lambda config, data_dir: storage)
    settings = {**config(), "town": {"name": "Hamden"}}
    settings["recordings"] = {"since": "2026-11-01", "sources": [{"platform": "zoom", "boards": "listed"}]}
    status = fetch_recordings.run(settings, FakeZoom(), tmp_path,
                                  now=datetime(2026, 12, 8, 9, tzinfo=ZoneInfo("America/New_York")), hours=1,
                                  load_model=lambda: pytest.fail("Whisper isn't needed"))
    name = zoom.recording_id(LINKED)
    assert status["transcribed"] == [name] and status["errors"] == []
    saved = recordings.load(tmp_path)[name]
    assert saved["meeting"] == "civicclerk-8536" and saved["transcript"]["model"] == "Zoom captions"


def test_a_share_on_another_days_meeting_and_no_parent():
    meetings = {m["id"]: m for m in [
        listing("civicclerk-9", "Library Board", "2026-11-10", zoom_url=LINKED),
        listing("civicclerk-5", "Arts Commission", "2026-11-10", zoom_url=LINKED),
        # Pasted onto the next month's meeting by mistake.
        listing("civicclerk-1", "Tree Commission", "2026-12-15", zoom_url=LINKED)]}
    found = zoom.find(None, {"platform": "zoom", "boards": "listed"}, "2026-09-01", "America/New_York",
                      meetings=meetings)
    # The day most link it; no board's name holds the other's: the first by listing id, whatever the order.
    assert [(f["listing"], f["date"]) for f in found] == [("civicclerk-5", "2026-11-10")]
    again = zoom.find(None, {"platform": "zoom", "boards": "listed"}, "2026-09-01", "America/New_York",
                      meetings=dict(reversed(list(meetings.items()))))
    assert again[0]["listing"] == "civicclerk-5"


def test_the_links_token_as_written_and_only_to_its_own_host():
    assert zoom.link_passcode(f"{SELECT_BOARD}?startTime=1&pwd=a%2Bb+c") == "a%2Bb+c"

    class OtherHost(FakeZoom):
        def get(self, url):
            if url.startswith("https://other.zoom.us/"):
                self.urls.append(url)
                return FakeResponse((FIXTURES / "zoom_play.html").read_bytes())
            return super().get(url)

    client = OtherHost(share_info={"status": True, "result": {"redirectUrl": "https://other.zoom.us/rec/play/PLAY-ID.REDACTED"}})
    zoom.transcript(client, SOURCE, {"url": LINKED})
    # The player on another Zoom host is asked for as share-info gave it, without the token.
    assert client.urls[2] == "https://other.zoom.us/rec/play/PLAY-ID.REDACTED"


def test_a_recording_goes_with_the_listing_its_posted_with_now(tmp_path, monkeypatch):
    """Linked first from the committee's event, then from the council's too: it goes to the council's
    meeting, its transcript with it."""
    (tmp_path / "meetings").mkdir()
    committee = listing("civicclerk-8540", "Legislative Council Finance Committee", "2026-11-30", zoom_url=LINKED)
    meetings = {committee["id"]: committee}
    monkeypatch.setattr(fetch_recordings.listings, "read", lambda data_dir: (meetings, {}))
    monkeypatch.setattr(fetch_recordings, "open_documents", lambda config, data_dir: Storage())
    settings = {**config(), "town": {"name": "Hamden"}}
    settings["recordings"] = {"since": "2026-11-01", "sources": [{"platform": "zoom", "boards": "listed"}]}
    now = datetime(2026, 12, 8, 9, tzinfo=ZoneInfo("America/New_York"))
    fetch_recordings.run(settings, FakeZoom(), tmp_path, now=now, hours=1, load_model=lambda: None)
    name = zoom.recording_id(LINKED)
    assert recordings.load(tmp_path)[name]["meeting"] == "civicclerk-8540"
    meetings["civicclerk-8536"] = listing("civicclerk-8536", "Legislative Council", "2026-11-30", zoom_url=LINKED)
    fetch_recordings.run(settings, FakeZoom(), tmp_path, now=now, hours=1, load_model=lambda: None)
    saved = recordings.load(tmp_path)[name]
    assert saved["meeting"] == "civicclerk-8536" and saved["listing"] == "civicclerk-8536"
    assert saved["rematched_to"] == "civicclerk-8536"


def test_a_link_that_cant_be_read_is_skipped():
    page = (f'<p>October 20, 2026 - Select Board - <a href="{SELECT_BOARD}">Recording</a> '
            '<a href="http://[bad">Agenda</a></p>')
    assert [f["url"] for f in zoom.parse(page, SOURCE, near=date(2026, 12, 8))] == [SELECT_BOARD]
    assert zoom.share_link("http://[bad") is None


def test_committees_named_alone_the_board_thats_not_one_first():
    finance, council = {"id": "a", "body": "Finance Committee"}, {"id": "b", "body": "Town Council"}
    assert zoom.parent_first([finance, council])[0] is council


# ---- The order: captions, Zoom's transcript, then the audio ----------------------------------------------

class Session:
    """A client's session holding the cookies Zoom set on the player's pages."""

    def prepare_request(self, request):
        from types import SimpleNamespace
        assert request.url.startswith("https://ssrweb.zoom.us/")
        return SimpleNamespace(headers={"Cookie": "_zm_ssid=abc"})


def test_first_the_captions():
    text, how = zoom.transcript(FakeZoom(), SOURCE, {"url": SELECT_BOARD, "date": "2026-10-20"}, today=date(2026, 12, 8))
    assert how == {"model": "Zoom captions"} and text.startswith("[0:00:05] ")


def test_without_captions_zooms_transcript_before_the_audio():
    client = FakeZoom(play_info="zoom_play_info_transcript.json")
    _, how = zoom.transcript(client, SOURCE, {"url": SELECT_BOARD, "date": "2026-10-20"}, today=date(2026, 12, 8))
    assert how == {"model": "Zoom transcript"}
    assert not any("ssrweb" in u for u in client.urls)


def test_with_neither_text_track_the_audio_the_player_streams():
    client = FakeZoom(play_info="zoom_play_info_no_captions.json")
    client.session = Session()
    # On its meeting's day, it waits for a text track.
    assert zoom.transcript(client, SOURCE, {"url": SELECT_BOARD, "date": "2026-12-03"}, today=date(2026, 12, 3)) is None
    with pytest.raises(recordings.AudioOnly) as raised:
        zoom.transcript(client, SOURCE, {"url": SELECT_BOARD, "date": "2026-12-03"}, today=date(2026, 12, 4))
    assert raised.value.media == {"url": "https://ssrweb.zoom.us/REDACTED.mp4?REDACTED", "keep": False,
                                  "headers": {"Referer": HOST + "/", "Cookie": "_zm_ssid=abc"}}
    assert raised.value.seconds == 2863
    # The stream isn't asked for here: ffmpeg reads it, in the transcription step.
    assert not any("ssrweb" in u for u in client.urls)
    # A town that turns it off: a failed try, as before.
    with pytest.raises(FetchError, match="no caption track"):
        zoom.transcript(client, TEXT_ONLY, {"url": SELECT_BOARD, "date": "2026-12-03"}, today=date(2026, 12, 4))
    zoom.check(TEXT_ONLY, "source 1")
    with pytest.raises(SystemExit, match="audio is true or false"):
        zoom.check({**SOURCE, "audio": "no"}, "source 1")


def test_a_stream_on_another_host_isnt_read():
    client = FakeZoom(play_info="zoom_play_info_no_captions.json")
    client.play_info["result"]["viewMp4Url"] = "https://example.org/x.mp4"
    with pytest.raises(FetchError, match="no caption track"):
        zoom.transcript(client, SOURCE, {"url": SELECT_BOARD, "date": "2026-12-03"}, today=date(2026, 12, 4))


def audio_run(tmp_path, monkeypatch, play_info, transcribed, hours=None, elapsed=0.0):
    """A run over the Select Board's share, Whisper replaced by one that records what it's given."""
    (tmp_path / "meetings").mkdir(exist_ok=True)
    sb = {"id": "sb-1020", "date": "2026-10-20", "body": "Select Board", "status": "held"}
    monkeypatch.setattr(fetch_recordings.listings, "read", lambda data_dir: ({"sb-1020": sb}, {}))
    storage = Storage()
    monkeypatch.setattr(fetch_recordings, "open_documents", lambda config, data_dir: storage)

    def whisper(model, media, folder, name, user_agent):
        transcribed.append(media)
        (folder / f"{name}.txt").write_text("[0:00:01] Call to order.\n")
        (folder / f"{name}.ogg").write_bytes(b"audio")
        return {"seconds": 2863, "download_seconds": 1, "transcribe_seconds": 1}

    client = FakeZoom(play_info)
    client.session = Session()
    ticks = iter([0.0])
    status = fetch_recordings.run(config(), client, tmp_path, now=datetime(2026, 12, 8, 9, tzinfo=ZoneInfo("America/New_York")),
                                  hours=hours, load_model=lambda: "model", transcriber=whisper,
                                  clock=lambda: next(ticks, elapsed))
    return status, storage


def test_the_audio_is_transcribed_and_not_kept(tmp_path, monkeypatch):
    transcribed = []
    status, storage = audio_run(tmp_path, monkeypatch, "zoom_play_info_no_captions.json", transcribed)
    name = zoom.recording_id(SELECT_BOARD)
    assert status["transcribed"] == [name] and status["errors"] == []
    assert [m["url"] for m in transcribed] == ["https://ssrweb.zoom.us/REDACTED.mp4?REDACTED"]
    saved = recordings.load(tmp_path)[name]
    assert saved["transcript"]["model"] == fetch_recordings.transcribe.MODEL and saved["audio_only"]
    assert "audio" not in saved and not any(k.startswith("recordings/") for k in storage.files)
    assert storage.files[f"transcripts/{name}.txt"] == b"[0:00:01] Call to order.\n"


def test_a_text_track_that_comes_after_its_queued_for_audio_is_read_instead(tmp_path, monkeypatch):
    transcribed = []
    # Longer than what's left of the run (50 of its 60 minutes gone), though not than a run: it waits.
    status, _ = audio_run(tmp_path, monkeypatch, "zoom_play_info_no_captions.json", transcribed, hours=1, elapsed=3000)
    name = zoom.recording_id(SELECT_BOARD)
    assert status["waiting"] == [name] and transcribed == [] and status["errors"] == []
    saved = recordings.load(tmp_path)[name]
    assert saved["audio_only"] and "tries" not in saved
    # The run's own check counts it at a few requests, so the next run looks for a text track first.
    assert fetch_recordings.likely_seconds(saved) == zoom.LIKELY_SECONDS
    # By the next run Zoom has made its transcript: that's read, and the audio never is.
    status, _ = audio_run(tmp_path, monkeypatch, "zoom_play_info_transcript.json", transcribed, hours=1)
    assert status["transcribed"] == [name] and transcribed == []
    saved = recordings.load(tmp_path)[name]
    assert saved["transcript"]["model"] == "Zoom transcript" and "audio_only" not in saved


def test_audio_longer_than_a_whole_run_is_a_failed_try(tmp_path, monkeypatch):
    """It would never fit: each run is a failed try, so once it's out of tries the meeting's next recording is
    transcribed, rather than waiting for good."""
    transcribed = []
    status, _ = audio_run(tmp_path, monkeypatch, "zoom_play_info_no_captions.json", transcribed, hours=0.05)
    name = zoom.recording_id(SELECT_BOARD)
    assert status["waiting"] == [] and transcribed == []
    assert any("longer to transcribe than a run's 0.05 hours" in e for e in status["errors"])
    assert recordings.load(tmp_path)[name]["tries"] == 1


def test_the_streams_address_isnt_in_an_error(tmp_path, monkeypatch):
    from pipeline import transcribe
    url = "https://ssrweb.zoom.us/replay/x.mp4?Signature=secret"
    failed = SimpleNamespace(returncode=1, stderr=f"{url}: Server returned 403 Forbidden (access denied)")
    monkeypatch.setattr(transcribe.subprocess, "run", lambda *a, **k: failed)
    with pytest.raises(transcribe.TranscribeError) as raised:
        transcribe.save_audio({"url": url, "headers": {}, "keep": False}, tmp_path / "a.ogg", "test")
    assert "secret" not in str(raised.value) and "ssrweb" not in str(raised.value)
    assert "<the stream>: Server returned 403" in str(raised.value)
    # A header's value is kept on its line.
    command = transcribe.audio_command({"url": url, "headers": {"Cookie": "a=1\r\nX-Evil: 1"}}, tmp_path / "a.ogg", "t")
    assert command[command.index("-headers") + 1] == "Cookie: a=1 X-Evil: 1\r\n"


def test_a_share_queued_for_audio_counts_as_one_to_be_read():
    from pipeline import recording_line
    queued = {"id": "zoom-1", "platform": "zoom", "audio_only": True}
    assert recording_line.readable(queued) and not recording_line.readable({"id": "zoom-1", "platform": "zoom"})
