"""What a town's archive holds, a source and a board at a time (pipeline/archive_holdings.py), and the archive run
writing it (pipeline/document_archive.py)."""

import copy
import json

from test_document_archive import AGENDA, NOW, PREFIX, bucket, meeting, run, store_of, town, use_buckets  # noqa: F401

from pipeline import archive_holdings as holdings
from pipeline import document_archive as archive
from pipeline import documents

TODAY = "2026-12-10"


def place(meeting, url):
    return "host"


def record(meeting_id, kind, date, **extra):
    return {"meeting": meeting_id, "kind": kind, "date": date, "board": "City Council", "text": "text/x.txt",
            "text_from": "layout", "sha256": f"{meeting_id}-{kind}", "archived_at": f"{date}T03:00:00-05:00", **extra}


def manifests(*entries):
    """{year: manifest} of (key, record) pairs, or records keyed as links are."""
    out = {}
    for i, e in enumerate(entries):
        key, r = e if isinstance(e, tuple) else (f"{e['meeting']}|{e['kind']}|https://x.example/{i}", e)
        out.setdefault(r["date"][:4], {"documents": {}})["documents"][key] = r
    return out


def summarize(found, meetings=None, config=None, place_of=place):
    return holdings.summarize(found, meetings or {}, config or town(), place_of, archive.is_held_key, TODAY)


def test_sources_and_boards():
    config = copy.deepcopy(town())
    found = summarize(manifests(
        record("1", "agenda", "2025-03-03"),
        record("1", "minutes", "2025-03-03", text_from="ocr"),
        record("2", "minutes", "2026-06-01", text_from="language model"),
        record("2", "transcript", "2026-06-01"),
        record("3", "minutes", "2026-02-01", text_from="text layer", short_text=True),
        record("4", "minutes", "2026-02-02", text=None, text_from=None, withheld=True),
        record("5", "minutes", "2026-02-03", text=None, text_from=None),
    ), store_of(meeting("1", "2025-03-03"), meeting("2", "2026-06-01")), config)
    assert found["format"] == holdings.FORMAT and found["town"] == config["slug"] and found["as_of"] == TODAY
    assert found["sources"] == {
        "town/agendas/host": {"first_document": "2025-03-03", "last_document": "2025-03-03",
                              "by_kind": {"agenda": 1, "minutes": 0}, "scanned": 0, "total": 1},
        # OCR, a language model's reading and a short text layer are scans; a withheld text or one not read isn't.
        "town/minutes/host": {"first_document": "2025-03-03", "last_document": "2026-06-01",
                              "by_kind": {"agenda": 0, "minutes": 5}, "scanned": 3, "total": 5},
    }
    assert found["boards"] == [{"name": "City Council", "scope": "town", "agendas": 1, "minutes": 5,
                                "first": "2025-03-03", "last": "2026-06-01"}]


def test_a_link_that_gave_a_held_file_is_counted_once():
    found = summarize(manifests(
        ("1|agenda|held", record("1", "agenda", "2026-03-02", sha256="s", held="agendas/1.pdf")),
        # The minutes link gave the same file: listed, held, no text of its own.
        ("1|minutes|https://city.example/m1", record("1", "minutes", "2026-03-02", sha256="s",
                                                      held="agendas/1.pdf", held_reason="own_other_kind",
                                                      text=None, text_from=None)),
    ))
    assert found["sources"] == {"town/agendas/host": {"first_document": "2026-03-02", "last_document": "2026-03-02",
                                                      "by_kind": {"agenda": 1, "minutes": 0}, "scanned": 0, "total": 1}}


def test_one_file_listed_for_two_meetings_is_counted_once():
    found = summarize(manifests(record("1", "minutes", "2026-03-02", sha256="same"),
                                record("2", "minutes", "2026-03-09", sha256="same")))
    assert found["sources"]["town/minutes/host"]["total"] == 1


def test_upcoming_meetings_arent_counted():
    found = summarize(manifests(record("1", "agenda", "2026-12-14"), record("2", "agenda", TODAY)))
    assert found["sources"]["town/agendas/host"]["last_document"] == TODAY
    assert found["sources"]["town/agendas/host"]["total"] == 1


def test_scope_from_the_meetings_source():
    config = copy.deepcopy(town())
    config["opengov_meetings"] = {"town": "Example"}
    config["boardbook_meetings"] = {"url": "https://meetings.boardbook.org/Public/Organization/1"}
    found = summarize(manifests(
        record("s", "minutes", "2026-01-05", board="School Committee"),
        record("p", "agenda", "2026-01-06", board="Zoning Board"),
        record("c", "agenda", "2026-01-07"),
    ), store_of(meeting("s", "2026-01-05", source="boardbook"), meeting("p", "2026-01-06", source="opengov"),
                meeting("c", "2026-01-07", source="agenda_center")), config, lambda m, u: m.get("source") or "x")
    assert sorted(found["sources"]) == ["school/minutes/boardbook", "state-portal/agendas/opengov",
                                        "town/agendas/agenda_center"]
    assert [(b["scope"], b["name"]) for b in found["boards"]] == [
        ("school", "School Committee"), ("state-portal", "Zoning Board"), ("town", "City Council")]


def test_a_city_table_of_a_school_capable_source_is_the_towns():
    config = copy.deepcopy(town())
    config["drive_meetings"] = {"school": False, "folder": "x"}
    assert holdings.scope_of({"source": "drive"}, config) == "town"
    config["drive_meetings"] = {"folder": "x"}
    assert holdings.scope_of({"source": "drive"}, config) == "school"


def test_a_records_own_source_wins_over_its_meeting_now():
    # The meeting it was listed for has gone from the town's data (a listing pass's, or merged since).
    found = summarize(manifests(record("gone", "minutes", "2026-01-05", source="school/minutes/boardbook")))
    assert list(found["sources"]) == ["school/minutes/boardbook"]
    assert found["boards"][0]["scope"] == "school"


def test_a_records_own_source_of_another_kind_or_shape_is_not_taken():
    found = summarize(manifests(record("1", "agenda", "2026-01-05", source="school/minutes/boardbook"),
                                record("2", "agenda", "2026-01-06", source="nonsense"),
                                record("3", "agenda", "2026-01-07", source="district/agendas/x")))
    assert list(found["sources"]) == ["town/agendas/host"]


def test_no_place_is_named_unknown():
    assert holdings.source_id({}, "minutes", None, town(), lambda m, u: "") == "town/minutes/unknown"
    assert holdings.source_id({}, "transcript", None, town(), place) is None


def test_no_manifests():
    found = summarize({})
    assert found["sources"] == {} and found["boards"] == []


def test_the_archive_records_each_documents_source(tmp_path, bucket):  # noqa: F811
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    summary, _ = run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    assert summary["archived"] == 1
    assert bucket.manifest("2026")["documents"]["1|agenda|https://city.example/a1"]["source"] == \
        "town/agendas/city.example"


def test_write_holdings_beside_the_manifests(tmp_path, bucket):  # noqa: F811
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    store_ = archive.ArchiveStore(documents.open_documents(town(), tmp_path))
    assert archive.write_holdings(store_, town(), {}, NOW) == {"sources": 1, "documents": 1}
    written = json.loads(bucket.objects[f"{PREFIX}/archive/holdings.json"]["body"])
    assert written["sources"]["town/agendas/city.example"]["by_kind"] == {"agenda": 1, "minutes": 0}
    assert written["sources"]["town/agendas/city.example"]["first_document"] == "2026-03-02"


def test_a_holdings_file_that_cant_be_saved_is_a_warning(tmp_path, bucket, monkeypatch):  # noqa: F811
    store_ = archive.ArchiveStore(documents.open_documents(town(), tmp_path))

    def fail(holdings):
        raise RuntimeError("bucket down")

    monkeypatch.setattr(store_, "write_holdings", fail)
    assert archive.write_holdings(store_, town(), {}, NOW) == {
        "error": "The holdings file could not be built or saved: RuntimeError: bucket down"}


def test_a_link_that_gave_a_file_no_held_entry_lists_is_counted():
    # The file is another meeting's, before since: the data holds it, but no held entry lists it.
    found = summarize(manifests(("2|minutes|https://city.example/m2", record(
        "2", "minutes", "2026-03-02", sha256="old", held="minutes/1.pdf", held_reason="other_meeting"))))
    assert found["sources"]["town/minutes/host"]["total"] == 1


def test_the_config_now_decides_a_known_meetings_source():
    config = copy.deepcopy(town())
    config["drive_meetings"] = {"folder": "x"}
    entry = record("s", "minutes", "2026-01-05", source="school/minutes/host")
    meetings = store_of(meeting("s", "2026-01-05", source="drive"))
    assert list(summarize(manifests(entry), meetings, config)["sources"]) == ["school/minutes/host"]
    config["drive_meetings"]["school"] = False   # the table is the city's after all
    assert list(summarize(manifests(entry), meetings, config)["sources"]) == ["town/minutes/host"]


def test_one_file_for_two_boards_counts_for_each_board():
    found = summarize(manifests(record("1", "minutes", "2026-03-02", sha256="joint", board="Select Board"),
                                record("2", "minutes", "2026-03-02", sha256="joint", board="Finance Committee")))
    assert found["sources"]["town/minutes/host"]["total"] == 1
    assert [(b["name"], b["minutes"]) for b in found["boards"]] == [("Finance Committee", 1), ("Select Board", 1)]


def test_a_meeting_whose_source_cant_be_read_is_the_towns():
    assert holdings.scope_of({"source": ["boardbook"]}, town()) == "town"
    # The archive goes on, the record counted by its meeting.
    assert archive.source_field({"source": ["x"]}, "minutes", None, town()) == {}
