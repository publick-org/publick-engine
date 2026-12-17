"""A meeting's packet, posted apart from its agenda: matched to its meeting, linked by each reader that sees one, and
kept by the document archive as a document of kind "packet", not summarized (pipeline/packets.py)."""

from __future__ import annotations

import json

import pytest
from test_agendacenter import scan_of
from test_document_archive import AGENDA, DRIVE_FILE, DRIVE_ID, NOW, PREFIX, meeting, store_of, town
from test_document_archive import bucket, use_buckets  # noqa: F401, F811 (fixtures)
from test_iqm2 import HOST, PAGE

from pipeline import (agendacenter, archive_listing, archive_query, civicclerk, civicplus, diligent, documents,
                      fetch_minutes, iqm2, linkpage, packets, primegov, revize, sharpschool, wordfile)
from pipeline import document_archive as archive
from pipeline.http import FetchError

PACKET = "https://city.example/packet.pdf"


def record(id: str, date: str, body: str = "Planning Board", **fields) -> dict:
    return {"id": id, "date": date, "body": body, "title": body, "first_seen": "2026-01-01T00:00:00", **fields}


# ---- Matching a packet listed apart to its meeting ---------------------------------------------------------------

def test_a_packet_goes_with_its_boards_meeting_that_day():
    store = store_of(record("a", "2026-10-14"), record("b", "2026-10-14", body="Select Board"),
                     record("c", "2026-10-15"))
    counts = packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET}])
    assert counts["attached"] == 1
    assert store["a"]["packet_url"] == PACKET
    assert "packet_url" not in store["b"] and "packet_url" not in store["c"]


def test_the_board_is_compared_as_the_town_names_boards():
    # The town's name in front, the plural, "the": one board (identity.board_key).
    store = store_of(record("a", "2026-10-14", body="Board of Assessors"))
    packets.attach(store, [{"board": "Gloucester Board of Assessor", "date": "2026-10-14", "url": PACKET}],
                   town="Gloucester")
    assert store["a"]["packet_url"] == PACKET


def test_a_packet_no_meeting_matches_is_skipped_and_counted_not_guessed():
    store = store_of(record("a", "2026-10-14"))
    counts = packets.attach(store, [
        {"board": "Planning Board", "date": "2026-10-13", "url": PACKET, "title": "October 13 Packet"},
        {"board": "Conservation Commission", "date": "2026-10-14", "url": PACKET + "2"},
        {"board": "Planning Board", "date": None, "url": PACKET + "3", "title": "Packet 11122026"}])
    assert counts["attached"] == 0 and counts["unmatched"] == 2 and counts["undated"] == 1
    assert counts["skipped"]["unmatched"][0] == "Planning Board 2026-10-13: October 13 Packet"
    assert "packet_url" not in store["a"]


def test_a_called_off_meeting_isnt_a_packets():
    store = store_of(record("a", "2026-10-14", status="cancelled"))
    assert packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET}])["unmatched"] == 1


def test_two_meetings_of_the_board_that_day_are_ambiguous():
    store = store_of(record("a", "2026-10-14", start_time="18:00"), record("b", "2026-10-14", start_time="19:30"))
    counts = packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET}])
    assert counts["ambiguous"] == 1 and counts["attached"] == 0
    assert not any(m.get("packet_url") for m in store.values())


def test_a_special_packet_goes_with_the_special_meeting():
    store = store_of(record("a", "2026-10-14", start_time="18:00"),
                     record("b", "2026-10-14", start_time="19:30", special=True))
    packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET, "special": True}])
    assert store["b"]["packet_url"] == PACKET and "packet_url" not in store["a"]


def test_one_meetings_listings_take_the_packet_on_the_first_recorded():
    # The calendar's listing and the Agenda Center's of one meeting (one time, or none): its page is the first's.
    store = store_of(record("cal", "2026-10-14", start_time="19:00", first_seen="2026-09-01T00:00:00"),
                     record("ac", "2026-10-14", first_seen="2026-08-01T00:00:00"))
    assert packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET}])["attached"] == 1
    assert store["ac"]["packet_url"] == PACKET and "packet_url" not in store["cal"]


def test_a_packet_known_or_the_agenda_or_beside_another_isnt_attached_again():
    store = store_of(record("a", "2026-10-14", packet_url=PACKET), record("b", "2026-10-15", agenda_url=PACKET + "a"),
                     record("c", "2026-10-16", packet_url="https://portal.example/own"))
    counts = packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET},
                                    {"board": "Planning Board", "date": "2026-10-15", "url": PACKET + "a"},
                                    {"board": "Planning Board", "date": "2026-10-16", "url": PACKET + "c"}])
    assert counts == {**counts, "attached": 0, "known": 1, "has_own": 1}
    assert "packet_url" not in store["b"] and store["c"]["packet_url"] == "https://portal.example/own"


def test_a_packet_posted_again_under_a_new_address_replaces_the_one_its_listing_gave():
    store = store_of(record("a", "2026-10-14"))
    packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET}])
    # Posted again: the new address replaces it; a second packet for the meeting in one listing doesn't.
    counts = packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET + "?v=2"},
                                    {"board": "Planning Board", "date": "2026-10-14", "url": PACKET + "?part=2"}])
    assert counts == {**counts, "attached": 1, "has_own": 1} and store["a"]["packet_url"] == PACKET + "?v=2"
    # Listed again with its second packet, it keeps the one it has.
    counts = packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET + "?v=2"},
                                    {"board": "Planning Board", "date": "2026-10-14", "url": PACKET + "?part=2"}])
    assert counts == {**counts, "known": 1, "has_own": 1} and store["a"]["packet_url"] == PACKET + "?v=2"
    # One the meeting's own listing gave isn't replaced.
    store["a"]["packet_url"] = "https://portal.example/own"
    assert packets.attach(store, [{"board": "Planning Board", "date": "2026-10-14", "url": PACKET}])["has_own"] == 1
    assert store["a"]["packet_url"] == "https://portal.example/own"


def test_a_packet_thats_the_agenda_isnt_wanted():
    assert packets.wanted_url({"packet_url": PACKET}) == PACKET
    assert packets.wanted_url({"packet_url": PACKET, "agenda_url": PACKET}) is None
    assert packets.wanted_url({"packet_url": PACKET, "agendas": [{"source_url": PACKET}]}) is None
    assert packets.with_packet({"agenda_url": PACKET}, PACKET) == {"agenda_url": PACKET}
    assert packets.with_packet({}, None) == {}


# ---- Readers that see a packet in the meeting's own listing ----------------------------------------------------

def test_civicclerk_links_the_agenda_packet():
    event = {"publishedFiles": [{"type": "Agenda", "fileId": 978}, {"type": "Agenda Packet", "fileId": 979},
                                {"type": "Minutes", "fileId": 1003}]}
    found = civicclerk.documents(event, "https://city.api.civicclerk.com/v1")
    assert found["agenda_url"].endswith("(fileId=978,plainText=false)")
    assert found["packet_url"].endswith("(fileId=979,plainText=false)")
    assert "packet_url" not in civicclerk.documents({"publishedFiles": [{"type": "Agenda", "fileId": 1}]}, "https://a")


def test_primegov_links_the_packet():
    meeting = {"documentList": [
        {"id": 1, "templateId": 11, "templateName": "Agenda", "compileOutputType": primegov.PDF},
        {"id": 2, "templateId": 12, "templateName": "Pre-Meeting Packet", "compileOutputType": primegov.PDF},
        {"id": 3, "templateId": 13, "templateName": "HTML Agenda", "compileOutputType": primegov.HTML}]}
    found = primegov.documents(meeting, "worcesterma")
    assert found["packet_url"] == primegov.document_url("worcesterma", 12)
    # A town whose agenda is its packet (its agenda pattern): the packet is the agenda, not kept again.
    assert "packet_url" not in primegov.documents(meeting, "worcesterma", agenda=r"packet")


def test_iqm2_links_the_agenda_packet_not_the_minutes_packet():
    rows = iqm2.parse_calendar(PAGE, HOST)
    licenses = rows[4]
    assert licenses["packet_url"] and "Type=1&" in licenses["packet_url"]
    assert licenses["packet_url"] not in (licenses["agenda_url"], licenses["minutes_url"])
    assert not any("packet" in name.lower() and "minutes" not in name.lower() for r in rows for name in r["other_links"])


def test_an_agenda_center_row_links_its_packet():
    row = ('<tr id="row1" class="catAgendaRow"><td><a id="10272026-4075" href="/AgendaCenter/ViewFile/Agenda/'
           '_10272026-4075?html=true">City Council</a></td><td class="downloads"><a class="pdf" href="/AgendaCenter/'
           'ViewFile/Agenda/_10272026-4075?packet=true">Packet</a></td></tr>')
    page = ('<h2 tabindex="0" role="button" aria-controls="category-panel-3">City Council</h2>' + row
            + row.replace("4075", "4076").replace('<td class="downloads">', '<td class="x">').replace("?packet=true", ""))
    rows = agendacenter.parse_listing(page, "https://city.example")
    assert rows[0]["packet_url"] == "https://city.example/AgendaCenter/ViewFile/Agenda/_10272026-4075?packet=true"
    assert rows[1]["packet_url"] is None
    assert agendacenter.to_event(rows[0])["packet_url"] == rows[0]["packet_url"]
    assert "packet_url" not in agendacenter.to_event(rows[1])


def test_a_revize_packet_beside_the_agenda_is_linked():
    agendas = [{"url": "https://r.example/agenda.pdf", "text": "Agenda", "packet": False, "revision": 0},
               {"url": "https://r.example/packet1.pdf", "text": "Packet (Part 1 of 2)", "packet": True, "revision": 0},
               {"url": "https://r.example/packet2.pdf", "text": "Packet (Part 2 of 2)", "packet": True, "revision": 0}]
    assert revize.packet(agendas, {"https://r.example/agenda.pdf"}) == "https://r.example/packet1.pdf"
    # A row whose only file is its packet: saved as the agenda, not kept again.
    assert revize.packet(agendas[1:2], {"https://r.example/packet1.pdf"}) is None


def test_a_link_page_links_a_packet_file():
    settings = {}
    fields = linkpage.meeting_fields([{"url": "https://d.example/agenda.pdf", "text": "Agenda"},
                                      {"url": "https://d.example/packet.pdf", "text": "Board Packet"},
                                      {"url": "https://drive.example/folders/x", "text": "Packet folder"}], settings)
    assert fields["packet_url"] == "https://d.example/packet.pdf"
    # Kept as a link too, as before.
    assert {"url": "https://d.example/packet.pdf", "text": "Board Packet"} in fields["links"]
    assert "packet_url" not in linkpage.meeting_fields([{"url": "https://drive.example/folders/x", "text": "Packet"}],
                                                       settings)
    # "Agenda Packet" reads as an agenda: below the meeting's agenda, it's the packet.
    fields = linkpage.meeting_fields([{"url": "https://d.example/agenda.pdf", "text": "Agenda"},
                                      {"url": "https://d.example/ap.pdf", "text": "Agenda Packet"}], settings)
    assert fields["agenda_url"] == "https://d.example/agenda.pdf" and fields["packet_url"] == "https://d.example/ap.pdf"


def test_diligent_links_the_package_beside_a_printed_agenda():
    settings = {"page_url": "https://p.example/Portal/", "source_name": "x", "since": "2026-01-01"}
    base = diligent.base_url(settings)
    picked = diligent.pick_documents([{"DocumentType": 1, "Id": 1}, {"DocumentType": 4, "Id": 4}], settings)
    assert picked["packet"]["url"] == f"{base}/document/4"
    # A package that is the agenda (the agenda isn't printable) isn't a packet too.
    picked = diligent.pick_documents([{"DocumentType": 4, "Id": 4}], settings)
    assert picked["agenda"]["url"] == f"{base}/document/4" and "packet" not in picked


# ---- Readers that see packets in a listing of their own ---------------------------------------------------------

def collection(name: str, *items) -> dict:
    return {"id": "1", "name": name, "items": [civicplus.archive_item(i, title, "https://city.example")
                                               | {"date": day} for i, title, day in items]}


def test_archive_center_packets_filed_apart_from_the_agendas():
    collections = [
        collection("Planning Board Agendas and Packets", ("10", "December 3, 2026 Agenda", "2026-12-03"),
                   ("11", "December 3, 2026 Packet", "2026-12-03"), ("12", "City Council Agenda/Info Packet",
                                                                     "2026-12-03"),
                   ("13", "CANCELLED December 17, 2026 Packet", "2026-12-17"), ("14", "June 2, 2025 Packet", "2025-06-02")),
        collection("Board of Health Agenda Packets", ("20", "BOH Meeting Packet December 15, 2026", "2026-12-15")),
        collection("Board of Health Minutes", ("30", "Minutes Packet", "2026-12-15")),
    ]
    config = {"archive": {}, "meetings": {}, "town": {"name": "Needham"}}
    found = fetch_minutes.packet_items(collections, config, "2026-01-01")
    assert [(p["board"], p["date"], p["url"].rsplit("=", 1)[-1]) for p in found] == [
        ("Planning Board", "2026-12-03", "11"), ("Board of Health", "2026-12-15", "20")]
    store = store_of(record("a", "2026-12-03"), record("b", "2026-12-15", body="Board of Health"))
    counts = fetch_minutes.attach_packets(config, collections, store, "2026-01-01")
    assert counts["attached"] == 2
    assert store["a"]["packet_url"].endswith("=11") and store["b"]["packet_url"].endswith("=20")


def test_a_districts_library_packet_by_its_name():
    assert sharpschool.parse_packet_name("SC Packet 7-13-26") == {"date": "2026-07-13", "special": False}
    assert sharpschool.parse_packet_name("0_SC Special Packet 6-10-25") == {"date": "2025-06-10", "special": True}
    # The agenda with its packet is the agenda; a name with no date isn't any meeting's.
    assert sharpschool.parse_packet_name("SC Agenda and Packet 7-13-26") is None
    assert sharpschool.parse_packet_name("SC Agenda Packet 11-17-26") == {"date": "2026-11-17", "special": False}
    assert sharpschool.parse_packet_name("Packet") is None
    items = [{"Name": "SC Packet 7-13-26", "DownloadLink": "https://d.example/f1", "IsFolder": False},
             {"Name": "SC Agenda 7-13-26", "DownloadLink": "https://d.example/f2", "IsFolder": False}]
    found = sharpschool.packet_files(items, {"body": "School Committee"})
    assert [(p["board"], p["date"], p["url"]) for p in found] == [("School Committee", "2026-07-13", "https://d.example/f1")]


# ---- The document archive keeps it ------------------------------------------------------------------------------

def test_the_archive_wants_a_past_meetings_packet_not_its_agenda_again():
    store = store_of(
        meeting("1", "2026-03-02", agenda_url="https://city.example/a1", packet_url="https://city.example/p1",
                agendas=[{"id": "x", "file": "x.pdf", "source_url": "https://city.example/a1"}]),
        # The packet saved as the agenda (an Agenda Center agenda that only lists its files).
        meeting("2", "2026-03-09", packet_url="https://city.example/p2",
                agendas=[{"id": "y", "file": "y.pdf", "source_url": "https://city.example/p2"}]),
        meeting("3", "2026-12-10", packet_url="https://city.example/p3"),
    )
    found = archive.wanted(store, "2026-01-01", "2026-12-10")
    assert [(w["meeting"]["id"], w["kind"], w["url"]) for w in found] == [("1", "packet", "https://city.example/p1")]


def test_a_packet_archived_as_its_meetings_agenda_isnt_downloaded_again():
    wanted = [{"key": "2|packet|https://city.example/p2", "kind": "packet", "url": "https://city.example/p2"}]
    by_url = {"2|agenda|https://city.example/a2": {"kind": "agenda", "source_url": "https://city.example/p2"}}
    assert archive.without_covers(wanted, by_url) == []
    assert archive.without_covers(wanted, {}) == wanted


def test_an_agenda_center_packet_waits_while_its_agenda_may_be_kept_as_it():
    agenda = "https://ac.example/AgendaCenter/ViewFile/Agenda/_10142026-55"
    found = [{"key": "1|packet", "kind": "packet", "url": agendacenter.packet_url(agenda), "meeting": {"id": "1"}},
             {"key": "1|agenda", "kind": "agenda", "url": agenda, "meeting": {"id": "1"}},
             {"key": "2|packet", "kind": "packet", "url": "https://city.example/p2", "meeting": {"id": "2"}}]
    assert [w["key"] for w in archive.after_agendas(found)] == ["1|agenda", "2|packet"]
    assert archive.after_agendas(found[:1]) == found[:1]


def test_the_listing_pass_lists_a_packet_not_the_agenda_again():
    listed = {"1": {"id": "1", "date": "2026-03-02", "body": "City Council", "packet_url": "https://city.example/p1"},
              "2": {"id": "2", "date": "2026-03-02", "body": "City Council", "agenda_url": "https://city.example/p2",
                    "packet_url": "https://city.example/p2"}}
    found = archive_listing.listed_links(listed)
    assert [(w["meeting"]["id"], w["kind"], w["url"]) for w in found] == [
        ("1", "packet", "https://city.example/p1"), ("2", "agenda", "https://city.example/p2")]


class Streamed:
    def __init__(self, content: bytes):
        self.content, self.headers, self.url = content, {}, None

    def iter_content(self, size):
        for i in range(0, len(self.content), size):
            yield self.content[i:i + size]


class StreamingClient:
    """The town's site, answering a request asked with stream as a packet is."""

    def __init__(self, files: dict):
        self.files, self.asked = files, []

    def get(self, url, stream=False):
        self.asked.append(url)
        if url not in self.files:
            raise FetchError(f"{url}: 404")
        return Streamed(self.files[url])


def test_a_packet_is_archived_with_its_text_as_kind_packet(bucket, tmp_path):  # noqa: F811
    packet = wordfile.text_pdf(["The staff report on the site plan for 12 Main Street, with the engineer's memo."] * 8,
                               "Packet")
    store = store_of(meeting("1", "2026-03-02", packet_url="https://city.example/p1"))
    config = town()
    storage = documents.open_documents(config, tmp_path)
    summary = archive.run(config, StreamingClient({"https://city.example/p1": packet}), store,
                          archive.ArchiveStore(storage), NOW, 200)
    entry = bucket.manifest("2026")["documents"]["1|packet|https://city.example/p1"]
    assert entry["kind"] == "packet" and entry["text"] and entry["source_url"] == "https://city.example/p1"
    assert summary["archived"] == 1 and summary["packets_archived"] == 1
    # Not counted as a source's agendas or minutes.
    assert archive.source_field(store["1"], "packet", "https://city.example/p1", config) == {}


AC_AGENDA = "https://ac.example/AgendaCenter/ViewFile/Agenda/_03022026-55"
PACKET_PDF = wordfile.text_pdf(["The staff report on the site plan for 12 Main Street, with the engineer's memo."] * 8,
                               "Packet")


def run_archive(files: dict, store: dict, tmp_path) -> tuple[dict, StreamingClient]:
    client, config = StreamingClient(files), town()
    storage = documents.open_documents(config, tmp_path)
    return archive.run(config, client, store, archive.ArchiveStore(storage), NOW, 200), client


def test_an_agenda_center_packet_is_archived_the_run_after_its_agenda(bucket, tmp_path):  # noqa: F811
    packet = agendacenter.packet_url(AC_AGENDA)
    store = store_of(meeting("1", "2026-03-02", agenda_url=AC_AGENDA, packet_url=packet))
    files = {AC_AGENDA: AGENDA, packet: PACKET_PDF}
    _, client = run_archive(files, store, tmp_path)
    assert packet not in client.asked and f"1|agenda|{AC_AGENDA}" in bucket.manifest("2026")["documents"]
    summary, client = run_archive(files, store, tmp_path)
    assert client.asked == [packet] and summary["packets_archived"] == 1


def test_an_agenda_center_packet_isnt_held_back_by_an_agenda_given_up(bucket, tmp_path):  # noqa: F811
    packet = agendacenter.packet_url(AC_AGENDA)
    failed = {f"1|agenda|{AC_AGENDA}": {"tries": archive.MAX_TRIES, "at": NOW.isoformat(), "meeting": "1",
                                         "kind": "agenda", "error": f"{AC_AGENDA}: 500"}}
    manifest = {**archive.new_manifest("gloucester", "2026"), "failed": failed}
    bucket.objects[f"{PREFIX}/archive/manifests/2026.json"] = {"body": json.dumps(manifest).encode()}
    store = store_of(meeting("1", "2026-03-02", agenda_url=AC_AGENDA, packet_url=packet))
    summary, client = run_archive({packet: PACKET_PDF}, store, tmp_path)
    assert client.asked == [packet] and summary["packets_archived"] == 1


def test_an_empty_or_too_long_packet_is_left_unsupported(monkeypatch):
    blank = wordfile.text_pdf([""], "Packet")
    with pytest.raises(archive.TooLarge, match="empty packet"):
        archive.fetch_packet(StreamingClient({"https://c.example/p": blank}), "https://c.example/p")
    # A one-page scan has no text layer, but isn't empty: it's read by OCR.
    scan = scan_of("Staff report on the site plan")
    assert archive.fetch_packet(StreamingClient({"https://c.example/p": scan}), "https://c.example/p") == scan
    monkeypatch.setattr(archive, "MAX_PACKET_BYTES", 100)
    with pytest.raises(archive.TooLarge, match="longer than"):
        archive.fetch_packet(StreamingClient({"https://c.example/p": AGENDA}), "https://c.example/p")
    # A large Drive file's confirmed download is held to the limit too.
    page = (b'<html><body><form id="download-form" action="https://drive.usercontent.google.com/download">'
            b'<input type="hidden" name="id" value="' + DRIVE_ID.encode() + b'">'
            b'<input type="hidden" name="confirm" value="t"></form></body></html>')
    confirmed = f"https://drive.usercontent.google.com/download?id={DRIVE_ID}&confirm=t"
    monkeypatch.setattr(archive, "MAX_PACKET_BYTES", len(AGENDA) - 1)
    assert len(page) < archive.MAX_PACKET_BYTES
    with pytest.raises(archive.TooLarge, match="longer than"):
        archive.fetch_packet(StreamingClient({DRIVE_FILE: page, confirmed: AGENDA}), DRIVE_FILE)


def test_a_search_can_ask_for_packets():
    assert "packet" in archive_query.SEARCH_KINDS
    assert "packet" in archive_query.LONG_KINDS
