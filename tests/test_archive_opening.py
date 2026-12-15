"""An archive-only town's sources' first documents checked at the end of its run (pipeline/archive_opening.py), and the
holdings file counting only those that passed (pipeline/document_archive.py)."""

import json

from test_archive_holdings import manifests, place, record
from test_document_archive import AGENDA, NOW, PREFIX, bucket, meeting, run, store_of, town, use_buckets  # noqa: F401

from pipeline import archive_holdings, archive_opening
from pipeline import document_archive as archive
from pipeline import documents

ROWS = [{"state": "VT", "name": "Rutland", "kind": "city", "geoid": "5061225"},
        {"state": "VT", "name": "Rutland", "kind": "town", "geoid": "5061250"},
        {"state": "VT", "name": "Barre", "kind": "city", "geoid": "5003175"},
        {"state": "NH", "name": "Keene", "kind": "city", "geoid": "3339300"}]
TOWN = {"geoid": "5003175", "name": "Barre", "kind": "city", "state": "VT", "off": []}


def minutes(day, own=True):
    town = "CITY OF BARRE" if own else "CITY OF KEENE"
    return f"{town}\nCity Council\nMinutes of the meeting of {day}\nPresent: the mayor. Motion carried. Adjourned."


def source_records(n, own=True, source="town/minutes/www.barrecity.org", start=1):
    recs, texts = [], {}
    for i in range(start, start + n):
        day = f"2026-03-{i:02d}"
        r = record(f"m{i}", "minutes", day, text=f"text/{day}.txt", source=source)
        recs.append(r)
        texts[f"text/{day}.txt"] = minutes(day, own)
    return recs, texts


def by_source(*records):
    return archive_opening.documents_by_source(manifests(*records), {}, {}, place, "2026-12-10")


def check(found, texts, previous=None, town=TOWN):
    reads = []

    def read(path):
        reads.append(path)
        return texts.get(path, "")

    return archive_opening.check(town, found, previous, ROWS, read, "2026-12-10T03:00:00-05:00"), reads


def test_a_source_whose_first_documents_are_the_towns_passes():
    recs, texts = source_records(6)
    verified, reads = check(by_source(*recs), texts)
    assert verified["format"] == archive_opening.FORMAT and verified["geoid"] == "5003175" and verified["state"] == "vt"
    result = verified["sources"]["town/minutes/www.barrecity.org"]
    assert result["passed"] is True and result["checked"] == 5 and result["at"] == "2026-12-10T03:00:00-05:00"
    # Oldest first, and no more texts read than the check needs.
    assert reads == [f"text/2026-03-0{i}.txt" for i in range(1, 6)]
    assert archive_opening.passed(verified) == {"town/minutes/www.barrecity.org"}


def test_another_towns_documents_fail_and_too_few_wait():
    recs, texts = source_records(5, own=False)
    verified, _ = check(by_source(*recs), texts)
    assert verified["sources"]["town/minutes/www.barrecity.org"]["passed"] is False
    few, texts = source_records(3)
    verified, _ = check(by_source(*few), texts)
    assert verified["sources"]["town/minutes/www.barrecity.org"]["passed"] is None
    assert archive_opening.passed(verified) == set()


def test_a_failure_stands_while_its_first_documents_do_and_one_waiting_while_no_more_come():
    recs, texts = source_records(5, own=False)
    first, _ = check(by_source(*recs), texts)
    assert first["sources"]["town/minutes/www.barrecity.org"]["documents"] == [r["sha256"] for r in recs]
    again, reads = check(by_source(*recs), texts, first)
    assert again["sources"] == first["sources"] and reads == []
    # An earlier document listed since: its first documents changed, so it's checked again.
    earlier = record("m0", "minutes", "2026-02-27", text="text/early.txt", source="town/minutes/www.barrecity.org")
    found, reads = check(by_source(earlier, *recs), {**texts, "text/early.txt": minutes("2026-02-27")}, first)
    assert reads and found["sources"]["town/minutes/www.barrecity.org"]["at"]
    # One waiting for more documents is checked again once more come, and not before.
    few, texts = source_records(3)
    waiting, _ = check(by_source(*few), texts)
    assert check(by_source(*few), texts, waiting)[1] == []
    five, texts = source_records(5)
    assert check(by_source(*five), texts, waiting)[0]["sources"]["town/minutes/www.barrecity.org"]["passed"] is True


def test_a_text_that_cant_be_read_stops_the_check():
    recs, _ = source_records(5)

    def unreadable(path):
        raise OSError("the bucket answered 503")

    import pytest
    with pytest.raises(OSError):
        archive_opening.check(TOWN, by_source(*recs), None, ROWS, unreadable, "2026-12-10T03:00:00-05:00")


def test_the_last_check_must_be_the_towns_own(tmp_path):
    import pytest
    path = tmp_path / "verify.json"
    assert archive_opening.read_previous(path, TOWN) is None
    path.write_text(json.dumps({"format": archive_opening.FORMAT, "version": 1, "geoid": "9999999", "state": "vt",
                                "sources": {}}))
    with pytest.raises(ValueError, match="9999999"):
        archive_opening.read_previous(path, TOWN)
    path.write_text("{not json")
    with pytest.raises(ValueError):
        archive_opening.read_previous(path, TOWN)
    path.write_text(json.dumps({"format": archive_opening.FORMAT, "version": 1, "geoid": "5003175", "state": "vt",
                                "sources": {}}))
    assert archive_opening.read_previous(path, TOWN)["geoid"] == "5003175"


def test_a_file_listed_for_two_meetings_is_checked_against_its_first():
    early = record("z-meeting", "minutes", "2026-03-01", sha256="same", source="town/minutes/www.barrecity.org")
    late = record("a-meeting", "minutes", "2026-03-20", sha256="same", source="town/minutes/www.barrecity.org")
    found = by_source(late, early)
    assert [r["date"] for r in found["town/minutes/www.barrecity.org"]] == ["2026-03-01"]


def test_a_passed_source_isnt_checked_again_and_a_switched_off_one_not_at_all():
    recs, texts = source_records(5)
    other, more = source_records(5, own=False, source="town/minutes/agendacenter", start=10)
    found = by_source(*recs, *other)
    previous = {"sources": {"town/minutes/www.barrecity.org": {"passed": True, "checked": 5, "failed": [],
                                                                "at": "2026-12-01T03:00:00-05:00"}}}
    verified, reads = check(found, {**texts, **more}, previous,
                            {**TOWN, "off": ["town/minutes/agendacenter"]})
    assert verified["sources"] == previous["sources"] and reads == []


def test_a_namesake_must_name_its_kind():
    rutland = {"geoid": "5061250", "name": "Rutland", "kind": "town", "state": "VT", "off": []}
    recs, texts = source_records(5)
    texts = {k: v.replace("CITY OF BARRE", "CITY OF RUTLAND") for k, v in texts.items()}
    verified, _ = check(by_source(*recs), texts, town=rutland)
    assert verified["sources"]["town/minutes/www.barrecity.org"]["passed"] is False


def test_documents_by_source_counts_a_file_once_and_leaves_out_later_and_other_kinds():
    recs, _ = source_records(2)
    again = dict(recs[0], meeting="m9")
    later = record("m8", "minutes", "2027-01-05", source="town/minutes/www.barrecity.org")
    transcript = record("m7", "transcript", "2026-03-03")
    found = by_source(*recs, again, later, transcript)
    assert [r["date"] for r in found["town/minutes/www.barrecity.org"]] == ["2026-03-01", "2026-03-02"]


def test_holdings_count_only_the_sources_given():
    recs, _ = source_records(2)
    other, _ = source_records(1, source="town/minutes/agendacenter", start=5)
    found = archive_holdings.summarize(manifests(*recs, *other), {}, {}, place, archive.is_held_key, "2026-12-10",
                                       only={"town/minutes/agendacenter"})
    assert list(found["sources"]) == ["town/minutes/agendacenter"]
    assert sum(b["minutes"] for b in found["boards"]) == 1


def test_the_run_checks_and_writes_holdings_of_the_sources_that_passed(tmp_path, bucket):  # noqa: F811
    store = store_of(meeting("1", "2026-03-02", agenda_url="https://city.example/a1"))
    run(town(), {"https://city.example/a1": AGENDA}, store, tmp_path)
    store_ = archive.ArchiveStore(documents.open_documents(town(), tmp_path))
    municipalities = tmp_path / "m.csv"
    municipalities.write_text("state,name,kind,geoid\nMA,Gloucester,city,2526150\n")
    verify = tmp_path / "verify.json"
    entry = {"geoid": "2526150", "name": "Gloucester", "kind": "city", "state": "MA", "off": []}
    only, line = archive.open_sources(store_, town(), store, NOW, entry, verify, [municipalities])
    # One document is too few to pass: the source waits, and the holdings count nothing yet.
    assert only == set() and line == {"passed": 0, "failed": 0, "waiting": 1}
    assert json.loads(verify.read_text())["geoid"] == "2526150"
    written = json.loads(verify.read_text())
    assert written["sources"]["town/agendas/city.example"]["passed"] is None
    assert archive.write_holdings(store_, town(), {}, NOW, only) == {"sources": 0, "documents": 0}
    assert json.loads(bucket.objects[f"{PREFIX}/archive/holdings.json"]["body"])["sources"] == {}
    # The check that can't be made gives no sources to count (the run then writes no holdings file), and says why.
    only, line = archive.open_sources(store_, town(), store, NOW, entry, verify, [tmp_path / "missing.csv"])
    assert only is None and "could not be checked" in line["error"]


def test_the_coverage_job_reads_the_file_as_written():
    from pipeline import coverage_job
    recs, texts = source_records(5)
    verified, _ = check(by_source(*recs), texts)

    class Bucket:
        def keys(self, prefix):
            return [f"{prefix}5003175.json"]

        def get(self, key):
            return json.dumps(verified).encode()

    problems = []
    found = coverage_job.read_verifications(Bucket(), "vt", None, {"5003175"}, problems)
    assert problems == [] and found["5003175"]["town/minutes/www.barrecity.org"]["passed"] is True
