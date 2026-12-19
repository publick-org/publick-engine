"""Where a town's recent meetings are missing their agendas and minutes (pipeline/document_gaps.py), and
the network's report of them (network.documents_text())."""

import json
from datetime import date, datetime, timezone

import pytest

from pipeline import document_gaps, network

TODAY = date(2026, 11, 2)
AGENDA = [{"id": "a", "sha256": "a" * 64, "file": "a.pdf"}]
MINUTES = [{"id": "m", "sha256": "m" * 64, "file": "m.pdf"}]


def meeting(id, day, body, source="agendacenter", **extra):
    return {"id": id, "slug": id, "source": source, "date": day, "body": body, "title": body, "status": "scheduled",
            "listed": True, "history": [], "agendas": [], "minutes": [], "first_seen": "2026-08-01T07:00:00-04:00",
            **extra}


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "meetings").mkdir()
    meetings = [
        # A board with agendas and minutes: no gap.
        meeting("pb-1", "2026-08-20", "Planning Board", agendas=AGENDA, minutes=MINUTES),
        meeting("pb-2", "2026-09-17", "Planning Board", agendas=AGENDA),
        # A board with neither, three times.
        meeting("water-1", "2026-08-27", "Board of Water Commissioners", source="calendar", start_time="15:30"),
        meeting("water-2", "2026-09-24", "Board of Water Commissioners", source="calendar", start_time="15:30"),
        meeting("water-3", "2026-10-29", "Board of Water Commissioners", source="calendar", start_time="15:30"),
        # Agendas, but no minutes for meetings 45 days old or more.
        meeting("lic-1", "2026-08-12", "Licensing Board", agendas=AGENDA),
        meeting("lic-2", "2026-09-09", "Licensing Board", agendas=AGENDA),
        meeting("lic-3", "2026-10-14", "Licensing Board", agendas=AGENDA),
        # Its minutes may still come: one meeting 45 days old, not two.
        meeting("cons-1", "2026-09-10", "Conservation Commission", agendas=AGENDA),
        meeting("cons-2", "2026-10-08", "Conservation Commission", agendas=AGENDA),
        # The calendar's name and the Agenda Center's for one meeting.
        meeting("3943", "2026-10-16", "Beverly Retirement Board", source="calendar", start_time="09:00"),
        meeting("agendacenter-2955", "2026-10-16", "Contributory Retirement Board", agendas=AGENDA),
        # Two boards that share only a kind of body, the same day: not a pair.
        meeting("6309", "2026-10-13", "Malden Housing Authority", source="calendar", start_time="08:30"),
        meeting("agendacenter-4470", "2026-10-13", "City Council Committee of the Whole", agendas=AGENDA),
        # Cancelled, today's, and older than the window: not counted.
        meeting("x-1", "2026-10-20", "Cemetery Commission", status="cancelled"),
        meeting("x-2", "2026-11-02", "Cemetery Commission"),
        meeting("x-3", "2026-07-01", "Cemetery Commission"),
    ]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({m["id"]: m for m in meetings}))
    (tmp_path / "meetings" / "opengov_status.json").write_text(json.dumps({"meetings_waiting": 290, "errors": []}))
    (tmp_path / "meetings" / "page_status.json").write_text(json.dumps({"documents_waiting": 0}))
    # The meetings run's listings named once, at another board's meeting: one in the window, one ahead of it.
    (tmp_path / "meetings" / "status.json").write_text(json.dumps({"seen_once_beside_another": [
        {"id": "13060", "date": "2026-11-18", "start_time": "18:00", "board": "Ad Hoc Panel", "beside": ["Planning Board"]},
        {"id": "13012", "date": "2026-10-29", "start_time": "19:00", "board": "Fisheries Commission",
         "beside": ["Zoning Board of Appeals"]}],
        # A calendar's notes with a status word no stamp reads: one ahead, one older than the window.
        "calendars": {"city calendar": {"updated_at": "2026-11-02T07:00:00-05:00", "listed": 30, "status_notes": [
            {"id": "687", "date": "2026-11-19", "board": "Board of Health", "note": "meeting canceled"},
            {"id": "512", "date": "2026-07-01", "board": "Board of Health", "note": "meeting canceled"}],
            "status_notes_count": 2}}}))
    # Agendas whose summaries say their meeting is cancelled: one listed as scheduled, ahead; one listed cancelled
    # already; and one that tells of another day's meeting.
    for sha, summary in (("c" * 64, "The agenda is marked cancelled. The zoning change defines a data center."),
                         ("d" * 64, "Meeting cancelled; no agenda items will be taken up."),
                         ("e" * 64, "Review of bylaws. The agenda also says the November 16 regular meeting is cancelled.")):
        (tmp_path / "summaries").mkdir(exist_ok=True)
        (tmp_path / "summaries" / f"{sha}.json").write_text(json.dumps(
            {"kind": "agenda", "headline": "Public hearings on a zoning change.", "summary": summary}))
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    for m in (meeting("13080", "2026-11-17", "Planning Board", source="calendar",
                      agendas=[{"id": "c", "sha256": "c" * 64, "file": "c.pdf"}]),
              meeting("13081", "2026-10-21", "Historical Commission", source="calendar", status="cancelled",
                      agendas=[{"id": "d", "sha256": "d" * 64, "file": "d.pdf"}]),
              meeting("13082", "2026-11-03", "Commission on Disability", source="calendar",
                      agendas=[{"id": "e", "sha256": "e" * 64, "file": "e.pdf"}])):
        store[m["id"]] = m
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    # A recording waiting to be transcribed isn't a document waiting.
    (tmp_path / "meetings" / "recordings_status.json").write_text(json.dumps({"waiting": ["telvue-1"]}))
    return tmp_path


def test_each_kind_of_gap_is_found(data_dir):
    gaps = document_gaps.gaps(data_dir, "Beverly", TODAY)
    assert (gaps["since"], gaps["until"]) == ("2026-08-04", "2026-11-01")
    # The retirement board's one meeting is too few to call a gap: it's the pair below.
    assert gaps["no_documents"] == [{"board": "Board of Water Commissioners", "meetings": 3}]
    assert gaps["no_minutes"] == [{"board": "Licensing Board", "meetings": 2}]
    assert gaps["pairs"] == [{"date": "2026-10-16", "board": "Beverly Retirement Board",
                              "other": "Contributory Retirement Board"}]
    assert gaps["waiting"] == {"opengov_status": {"count": 290, "unit": "meetings"}} and gaps["backlog"] == {}
    assert gaps["beside"] == [{"date": "2026-10-29", "board": "Fisheries Commission", "other": "Zoning Board of Appeals"}]
    assert gaps["status_notes"] == [{"date": "2026-11-19", "board": "Board of Health", "note": "meeting canceled"}]
    assert gaps["cancel_notices"] == [{"date": "2026-11-17", "board": "Planning Board",
                                       "headline": "Public hearings on a zoning change."}]
    # The calendar's and the Agenda Center's names for the retirement board may name one board.
    assert gaps["board_names"] == [{"board": "Beverly Retirement Board", "other": "Contributory Retirement Board",
                                    "reason": "describing words"}]
    assert gaps["counts"] == {"no_documents": 1, "no_minutes": 1, "pairs": 1, "beside": 1, "status_notes": 2,
                              "cancel_notices": 1, "failed_downloads": 0, "board_names": 1}


@pytest.mark.parametrize("summary, cancelled", [
    ("Meeting cancelled for lack of a quorum, so no business will be taken up.", True),
    ("Regular meeting cancelled; no agenda items will be taken up.", True),
    ("Approval of tax-increment exemption agreements. The notice is marked cancelled.", True),
    ("No business is scheduled; the regular session is canceled because the clerk is unavailable.", True),
    ("Design Advisory Board meeting canceled for October 13, 2026.", True),
    ("Review of bylaws. The agenda also says the November 16 regular meeting is cancelled.", False),
    ("Contract amendments, a stairway contract cancellation, and Veterans Pool construction.", False),
    ("The agenda lists the cancelled hearing on Main St.", False),
    ("The Quebec Commons extension request has been postponed by the applicant.", False),
    # The meeting's own day or time before the word.
    ("The December 17 Planning Board meeting has been cancelled.", True),
    ("The 5:00 PM meeting is cancelled.", True),
    ("Notice of cancellation for the December 17 meeting.", True),
    # A meeting the sentence tells of.
    ("Approval of minutes of the meeting cancelled in October.", False),
    ("The board will discuss rescheduling the meeting cancelled by the storm.", False),
])
def test_says_cancelled(summary, cancelled):
    assert document_gaps.says_cancelled({"headline": "", "summary": summary}, "2026-12-17") is cancelled


def test_a_headline_without_a_full_stop_is_a_sentence_of_its_own():
    summary = {"headline": "Public hearings on 2 and 8R Wolf Hill Way", "summary": "The agenda is marked cancelled."}
    assert document_gaps.says_cancelled(summary, "2026-12-17")


def test_a_readers_backlog_older_than_the_window_is_counted_apart_by_its_unit(data_dir):
    """Pawtucket's opengov and Manchester's page reader, set up with since = 2026-01-01, reading their first
    months: what they leave is all older than the window, and shrinks every run."""
    meetings = data_dir / "meetings"
    (meetings / "opengov_status.json").write_text(json.dumps({"meetings_waiting": 198, "waiting_newest": "2026-06-30"}))
    (meetings / "page_status.json").write_text(json.dumps({"documents_waiting": 94, "waiting_newest": "2026-10-20"}))
    gaps = document_gaps.gaps(data_dir, "Beverly", TODAY)
    assert gaps["waiting"] == {"page_status": {"count": 94, "unit": "documents"}}
    assert gaps["backlog"] == {"opengov_status": {"count": 198, "unit": "meetings", "newest": "2026-06-30"}}


def test_each_readers_failed_downloads_and_errors_are_counted(data_dir):
    day = {"last": "2026-10-30", "seen": "2026-10-30", "gone": False, "first": "2026-10-28", "kind": "reader_error"}
    failing = {"files": 4, "since": "2026-10-28", "saved_last": "2026-10-20", "rate": 0.09, "chance": 6.8e-05}
    (data_dir / "meetings" / "page_status.json").write_text(json.dumps({
        "updated_at": "2026-11-02T07:00:00-05:00",
        "errors": ["https://x.gov/b.pdf: not a PDF"], "errors_since": "2026-10-25", "downloads_failing": failing,
        "failed_files": {"https://x.gov/b.pdf": {**day, "tries": 3}, "https://x.gov/c.pdf": {**day, "tries": 3},
                         # Not yet given up; a page; and a file a saved document has.
                         "https://x.gov/d.pdf": {**day, "tries": 1}, "https://x.gov/p.php": {**day, "tries": 3, "file": False},
                         "https://x.gov/a.pdf": {**day, "tries": 3}}}))
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    store["pb-1"]["agendas"] = [{**AGENDA[0], "source_url": "https://x.gov/a.pdf"}]
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    gaps = document_gaps.gaps(data_dir, today=TODAY)
    assert gaps["downloads"] == {"page_status": {"given_up": 2, "failing": failing}}
    assert gaps["counts"]["failed_downloads"] == 2
    assert gaps["reader_errors"] == {"page_status": {"errors": 1, "since": "2026-10-25"}}
    # A reader whose status wasn't saved this week (its table taken out of the config) isn't counted.
    (data_dir / "meetings" / "revize_status.json").write_text(json.dumps({
        "updated_at": "2026-10-20T07:00:00-05:00", "errors": ["x"], "errors_since": "2026-10-01",
        "failed_files": {"https://x.gov/e.pdf": {**day, "tries": 3}}}))
    later = document_gaps.gaps(data_dir, today=TODAY)
    assert list(later["downloads"]) == list(later["reader_errors"]) == ["page_status"]
    # The meetings status's updated_at is its calendar read longest ago: its run's own time (run_at) counts, so a
    # calendar failing for a week doesn't hide the run's errors.
    (data_dir / "meetings" / "status.json").write_text(json.dumps({
        "updated_at": "2026-10-20T07:00:00-05:00", "run_at": "2026-11-02T07:00:00-05:00", "errors": ["x", "y"],
        "errors_since": "2026-10-20", "calendars": {}}))
    assert document_gaps.gaps(data_dir, today=TODAY)["reader_errors"]["status"] == {"errors": 2, "since": "2026-10-20"}


def test_one_meeting_listed_twice_is_no_gap_once_it_is_listed_once(data_dir):
    path = data_dir / "meetings" / "meetings.json"
    store = json.loads(path.read_text())
    store["3943"]["body"] = "Contributory Retirement Board"
    path.write_text(json.dumps(store))
    assert document_gaps.gaps(data_dir, "Beverly", TODAY)["pairs"] == []


def test_a_listing_moved_to_another_day_is_no_pair(data_dir):
    # Beverly's calendar listed the subcommittee on 10-13, "RESCHEDULED to 10-14", the day the commission met.
    path = data_dir / "meetings" / "meetings.json"
    store = json.loads(path.read_text())
    store["3934"] = meeting("3934", "2026-10-13", "Beverly Regional Airport Commission Subcommittee on Mission",
                            source="calendar", start_time="18:00", status="rescheduled")
    store["agendacenter-2946"] = meeting("agendacenter-2946", "2026-10-13", "Airport Commission", agendas=AGENDA)
    path.write_text(json.dumps(store))
    assert [p["board"] for p in document_gaps.gaps(data_dir, "Beverly", TODAY)["pairs"]] == ["Beverly Retirement Board"]
    store["3934"]["status"] = "scheduled"
    path.write_text(json.dumps(store))
    assert len(document_gaps.gaps(data_dir, "Beverly", TODAY)["pairs"]) == 2


def test_a_meeting_only_a_districts_schedule_lists_is_a_pair(data_dir):
    """A Drive reader's entry from the district's schedule only dates its meeting, as a calendar's does: one
    that rule 5 (pipeline/identity.py) can't tell is the same meeting is listed for a person."""
    path = data_dir / "meetings" / "meetings.json"
    store = json.loads(path.read_text())
    store["schedule-b-and-f-2026-10-21"] = meeting("schedule-b-and-f-2026-10-21", "2026-10-21",
                                                   "School Committee Building & Finance Subcommittee",
                                                   source="drive", from_schedule=True)
    store["agendacenter-3000"] = meeting("agendacenter-3000", "2026-10-21", "School Building Committee", agendas=AGENDA)
    path.write_text(json.dumps(store))
    pairs = document_gaps.gaps(data_dir, "Beverly", TODAY)["pairs"]
    assert {"date": "2026-10-21", "board": "School Committee Building & Finance Subcommittee",
            "other": "School Building Committee"} in pairs


def run_record(root, name, gaps, finished="2026-11-02T12:00:00+00:00"):
    (root / "towns" / name / "config").mkdir(parents=True)
    (root / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text("")
    (root / "towns" / name / "data").mkdir()
    (root / "towns" / name / "data" / "run.json").write_text(json.dumps({"finished_at": finished, "documents": gaps}))


def test_the_network_report_adds_up_the_run_records(tmp_path, data_dir):
    gaps = document_gaps.gaps(data_dir, "Beverly", TODAY)
    for i in range(network.COVERAGE_TOWNS + 2):
        run_record(tmp_path / "net", f"town{i:02d}-ma", gaps)
    run_record(tmp_path / "net", "stale-ma", gaps, finished="2026-10-20T12:00:00+00:00")
    clean = {**gaps, "counts": {"no_documents": 0, "no_minutes": 0, "pairs": 0, "beside": 0, "status_notes": 0,
                                "cancel_notices": 0, "board_names": 0}, "no_documents": [], "no_minutes": [], "pairs": [],
                 "beside": [], "board_names": [],
             "status_notes": [], "cancel_notices": [], "waiting": {}}
    run_record(tmp_path / "net", "clean-ma", clean)
    text = network.documents_text(tmp_path / "net", at=datetime(2026, 11, 2, 13, tzinfo=timezone.utc))
    towns = network.COVERAGE_TOWNS + 3
    assert f"in {towns} towns: **{gaps['held'] * towns}**" in text
    assert f"| Boards with no agenda or minutes | {towns - 1} | {towns - 1} |" in text
    assert f"| Meetings likely listed twice | {towns - 1} | {towns - 1} |" in text
    assert f"| Boards named once, at another board's meeting | {towns - 1} | {towns - 1} |" in text
    assert f"| Waiting for their documents, in this window | {290 * (towns - 1)} meetings | {towns - 1} |" in text
    assert (f"Meetings listed as scheduled, from 2026-08-04 on, that may be cancelled: **{towns - 1}** whose agenda's "
            f"summary says so, in {towns - 1} towns, and **{2 * (towns - 1)}** calendar notes") in text
    assert "| town00-ma | 2026-11-17 Planning Board | 2026-11-19 Board of Health: meeting canceled |" in text
    assert ("| town00-ma | Board of Water Commissioners (3) | 2026-10-16 Beverly Retirement Board / Contributory "
            "Retirement Board | 2026-10-29 Fisheries Commission / Zoning Board of Appeals | Licensing Board (2) | "
            "Beverly Retirement Board / Contributory Retirement Board | 290 meetings (opengov) |") in text
    assert f"| Board names that may name one board | {towns - 1} | {towns - 1} |" in text
    # The report's length doesn't grow with the network, and a town with nothing to look at isn't listed.
    assert text.count("| town") == network.COVERAGE_TOWNS * 2  # the documents' table, and the status checks'
    assert text.count("And 2 more towns.") == 2
    assert "clean-ma" not in text
    assert "Not counted (no run record with a count from the last 48 hours): 1 towns: stale-ma." in text
    assert "Still reading meetings older than the window" not in text


def test_the_report_labels_units_counts_a_backlog_apart_and_reads_older_records(tmp_path, data_dir):
    gaps = document_gaps.gaps(data_dir, "Beverly", TODAY)
    run_record(tmp_path / "net", "pawtucket-ri", {**gaps, "waiting": {},
               "backlog": {"opengov_status": {"count": 198, "unit": "meetings", "newest": "2026-06-30"}}})
    run_record(tmp_path / "net", "manchester-nh", {**gaps, "waiting": {"page_status": {"count": 94, "unit": "documents"}}})
    # A run record from before units were kept: its count read as meetings.
    run_record(tmp_path / "net", "lowell-ma", {**gaps, "waiting": {"opengov_status": 12}})
    text = network.documents_text(tmp_path / "net", at=datetime(2026, 11, 2, 13, tzinfo=timezone.utc))
    assert "| Waiting for their documents, in this window | 94 documents, 12 meetings | 2 |" in text
    assert "| 94 documents (page) |" in text and "| 12 meetings (opengov) |" in text
    assert "Still reading meetings older than the window, as a new town's first runs do: pawtucket-ri, 198 meetings (opengov)." in text


def test_the_network_report_lists_the_bodies_towns_leave_out(tmp_path, data_dir):
    gaps = document_gaps.gaps(data_dir, "Beverly", TODAY)
    net = tmp_path / "net"
    many = [f"Pawtucket Board {i}" for i in range(7)]
    for name, left in (("pawtucket-ri", many), ("central-falls-ri", ["Central Falls Housing Authority"]),
                       ("beverly-ma", None)):
        run_record(net, name, gaps)
        data = net / "towns" / name / "data"
        (data / "meetings").mkdir()
        if left is not None:
            (data / "meetings" / "opengov_status.json").write_text(json.dumps({"other_body_names": left}))
        record = json.loads((data / "run.json").read_text())
        record["bodies_left_out"] = network.bodies_left_out(data)
        (data / "run.json").write_text(json.dumps(record))
    assert network.bodies_left_out(net / "towns" / "beverly-ma" / "data") is None
    text = network.documents_text(net, at=datetime(2026, 11, 2, 13, tzinfo=timezone.utc))
    # One list for the network, the towns with the most first, a few names of each.
    assert "finds and leaves out, as its config neither reads nor ignores them: **8**, in 2 towns." in text
    assert ("| pawtucket-ri | `[opengov_meetings]` | Pawtucket Board 0; Pawtucket Board 1; Pawtucket Board 2; "
            "Pawtucket Board 3; Pawtucket Board 4; and 2 more |") in text
    assert "| central-falls-ri | `[opengov_meetings]` | Central Falls Housing Authority |" in text
    assert text.index("| pawtucket-ri | `[opengov") < text.index("| central-falls-ri | `[opengov")
    assert "beverly-ma | `[" not in text


def test_a_town_leaving_out_no_body_isnt_listed(tmp_path):
    data = tmp_path / "data"
    (data / "meetings").mkdir(parents=True)
    (data / "meetings" / "opengov_status.json").write_text(json.dumps({"other_body_names": []}))
    assert network.bodies_left_out(data) is None
    (data / "meetings" / "opengov_status.json").write_text("{")
    assert network.bodies_left_out(data) is None
