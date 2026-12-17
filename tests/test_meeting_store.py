"""The meetings store's shared helpers (pipeline/meeting_store.py)."""

import copy
import hashlib
import json

import pytest

from pipeline import listings, meeting_store, wordfile
from pipeline.documents import LocalDocuments
from pipeline.files import save_json
from pipeline.meeting_store import add_document, load_store, merge, save_document, unique_slug

STAMP = "2026-12-08T09:00:00-05:00"
PDF = wordfile.text_pdf(["Call to order", "Minutes of the last meeting", "Adjournment"], "test")


def test_a_document_is_saved_to_the_towns_storage_with_its_record(tmp_path):
    storage = LocalDocuments(tmp_path)
    doc = save_document(storage, "agendas", "src-1-abcd1234", PDF, STAMP, source_url="https://city.example/a.pdf",
                        title="Agenda")
    assert (tmp_path / "meetings" / "agendas" / "src-1-abcd1234.pdf").read_bytes() == PDF
    assert doc == {"id": "src-1-abcd1234", "source_url": "https://city.example/a.pdf", "title": "Agenda",
                   "file": "src-1-abcd1234.pdf", "sha256": hashlib.sha256(PDF).hexdigest(), "bytes": len(PDF),
                   "has_text": True, "fetched_at": STAMP}
    # A hash the caller already has is kept as given.
    assert save_document(storage, "minutes", "m", PDF, STAMP, "given")["sha256"] == "given"


def test_a_document_after_another_is_a_change_in_the_meetings_history():
    meeting = {"id": "src-1"}
    assert add_document(meeting, "agendas", "agenda", {"id": "a1"}, STAMP) is None
    assert "history" not in meeting
    assert add_document(meeting, "agendas", "agenda", {"id": "a2"}, STAMP) == {"id": "a1"}
    assert meeting["agendas"] == [{"id": "a1"}, {"id": "a2"}]
    assert meeting["history"] == [{"at": STAMP, "field": "agenda", "old": "a1", "new": "a2"}]
    # Untracked (a file taking the place of an agenda typed into a page): the latest, with no change recorded.
    assert add_document(meeting, "agendas", "agenda", {"id": "a3"}, STAMP, track=False) == {"id": "a2"}
    assert meeting["agendas"][-1] == {"id": "a3"} and len(meeting["history"]) == 1


def test_merge_records_tracked_fields_only_once_known():
    meeting = {"title": "Planning Board", "room": "1"}
    merge(meeting, {"title": "Planning Board Workshop", "room": "2", "date": "2026-12-09"}, STAMP, track=True)
    assert meeting["history"] == [{"at": STAMP, "field": "title", "old": "Planning Board",
                                   "new": "Planning Board Workshop"}]
    assert meeting["room"] == "2" and meeting["date"] == "2026-12-09"


def test_a_slug_once_taken_gets_a_number():
    store = {"a": {"slug": "2026-12-09-planning-board"}, "b": {"slug": "2026-12-09-planning-board-2"}}
    assert unique_slug("2026-12-09-planning-board", store) == "2026-12-09-planning-board-3"


def test_the_store_reads_back_what_was_saved(tmp_path):
    assert load_store(tmp_path) == {}
    save_json(tmp_path / "meetings" / "meetings.json", {"x": {"title": "Café"}})
    assert load_store(tmp_path) == {"x": {"title": "Café"}}
    assert "Café" in (tmp_path / "meetings" / "meetings.json").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "meetings" / "meetings.json").read_text(encoding="utf-8"))


def listing(id_: str, body: str, day: str = "2026-12-10", **fields) -> dict:
    return {"id": id_, "source": "calendar", "slug": f"{day}-{id_}", "date": day, "body": body, "title": body,
            "start_time": "18:00", "first_seen": STAMP, **fields}


def test_a_regional_body_the_town_leaves_out_is_kept_marked_and_read_by_no_step(tmp_path):
    """[meetings] exclude_bodies: a listing of one (its board naming it, or its title or name as posted starting with
    it) is kept and marked, so its source doesn't take it for new, and listings.read() leaves it out; one the town no
    longer names is unmarked, and read again."""
    store = {"a": listing("a", "Select Board"),
             "b": listing("b", "Greater Lawrence Technical School District School Committee"),
             "c": listing("c", "Regional Meetings", posted_title="MassHire Merrimack Valley Workforce Board"),
             # The town's own board, its title only mentioning a regional body: kept.
             "d": listing("d", "Select Board", "2026-12-17", title="Select Board - Greater Lawrence Technical School budget")}
    config = {"town": {"name": "Andover"},
              "meetings": {"exclude_bodies": ["Greater Lawrence Technical School", "MassHire"]}}
    meeting_store.check(config)
    meeting_store.save_store(tmp_path, store, config)
    saved = load_store(tmp_path)
    assert [k for k, m in sorted(saved.items()) if m.get("excluded")] == ["b", "c"]
    meetings, _ = listings.read(tmp_path)
    assert [m["body"] for m in meetings.values()] == ["Select Board", "Select Board"]
    meeting_store.save_store(tmp_path, saved, {"town": {"name": "Andover"}})
    assert not any(m.get("excluded") for m in load_store(tmp_path).values())
    assert len(listings.read(tmp_path)[0]) == 4


def test_exclude_bodies_is_a_list_of_names(config):
    for bad in ("MassHire", [""], [3], ["--"]):
        town = copy.deepcopy(config)
        town["meetings"]["exclude_bodies"] = bad
        with pytest.raises(SystemExit, match="exclude_bodies"):
            meeting_store.check(town)
