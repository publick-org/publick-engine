"""Zoom cloud recordings, read from their captions (pipeline/zoom.py), from saved pages and answers."""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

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
                  (f"{HOST}/rec/play/vtt?type=cc&fid=REDACTED", lambda: (FIXTURES / "zoom_captions.vtt").read_bytes())]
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


def test_check_needs_the_page():
    zoom.check(SOURCE, "source 1")
    with pytest.raises(SystemExit, match="needs page"):
        zoom.check({**SOURCE, "page": ""}, "source 1")
    recordings.check({"recordings": {"sources": [SOURCE]}})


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
    # Its host can add captions after it's posted: it waits, without a failed try, a few days.
    assert zoom.transcript(client, SOURCE, recording, today=date(2026, 12, 3 + zoom.CAPTION_WAIT_DAYS)) is None
    with pytest.raises(FetchError, match="no caption track"):
        zoom.transcript(client, SOURCE, recording, today=date(2026, 12, 4 + zoom.CAPTION_WAIT_DAYS))
    assert not any("vtt" in u for u in client.urls)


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
        status = fetch_recordings.run(config(), FakeZoom("zoom_play_info_no_captions.json"), tmp_path, now=now)
        assert any("no caption track" in e for e in status["errors"])
    client = FakeZoom("zoom_play_info_no_captions.json")
    status = fetch_recordings.run(config(), client, tmp_path, now=now)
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
    with pytest.raises(FetchError, match="no caption track"):
        zoom.transcript(client, SOURCE, {"url": SELECT_BOARD})


def test_an_answer_that_isnt_a_json_object_is_a_failed_try():
    with pytest.raises(FetchError, match="not a JSON object"):
        zoom.transcript(FakeZoom(share_info=["not an object"]), SOURCE, {"url": SELECT_BOARD})


def test_speakers_named_at_the_start_of_cues():
    vtt = ("WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\nJane Doe: First.\n\n"
           "2\n00:00:03.000 --> 00:00:05.000\nJohn Roe: Second.\n\n"
           "3\n00:00:05.000 --> 00:00:07.000\nRoll call vote: Laura?\n")
    assert zoom.transcript_text(vtt) == ("[0:00:01] Jane Doe: First.\n[0:00:03] John Roe: Second.\n"
                                         "[0:00:05] Roll call vote: Laura?\n")
