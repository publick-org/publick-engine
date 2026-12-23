"""Tests for collecting minutes from the Archive Center, offline."""

import json
import re
import sys

import pytest

from conftest import FETCHED_AT, FIXTURES
from fakes import FakeAnthropic, FakeCityClient, FakeResponse
from pipeline.http import FetchError
from pipeline import civicplus, fetch_meetings, fetch_minutes, summarize
from pipeline.config import load_config

BASE = "https://www.gloucester-ma.gov"


@pytest.mark.parametrize("title, expected", [
    ("May 21, 2026", "2026-05-21"),
    ("September 17, 2026 REVISED", "2026-09-17"),
    ("June15, 2026 REVISED", "2026-06-15"),
    ("MARCH 19, 2024 -NOTICE OF RECOUNT", "2024-03-19"),
    ("Affordable Housing Trust Minutes 3-9-2026", "2026-03-09"),
    ("11-17-25", "2025-11-17"),
    ("Minutes_2015.03.26", "2015-03-26"),
    ("June 4, FY26 Budget Departmental Review meeting #4", None),
    ("Plastic Bag Guide", None),
])
def test_parse_title_date(title, expected):
    assert civicplus.parse_title_date(title) == expected


@pytest.mark.parametrize("name, expected", [
    ("Planning Board - Minutes", ("Planning Board", "minutes")),
    ("City Council Agendas and Packets", ("City Council", "agendas")),
    ("Budget and Finance Standing Committee Minutes", ("Budget and Finance Standing Committee", "minutes")),
    ("Zoning Board of Appeals Meeting Results", ("Zoning Board of Appeals", "results")),
    ("Contributory Retirement System: Minutes", ("Contributory Retirement System", "minutes")),
    ("Finance Committee - Minutes 2026", ("Finance Committee", "minutes")),
    ("City Council Meeting Minutes 2026", ("City Council Meeting", "minutes")),
    ("Planning Board Minutes 2026 - 2030", ("Planning Board", "minutes")),
    ("Planning Board Agendas 2026", ("Planning Board", "agendas")),
    ("Board of Health Minutes 2025-2026", ("Board of Health", "minutes")),
])
def test_collection_body(name, expected):
    assert civicplus.collection_body(name) == expected


def test_parse_archive_index():
    collections = civicplus.parse_archive_index((FIXTURES / "civicplus_archive_index.html").read_text(), BASE)
    assert len(collections) == 7
    minutes = next(c for c in collections if c["name"] == "Planning Board - Minutes")
    assert minutes["items"][0]["url"].startswith(f"{BASE}/Archive.aspx?ADID=")
    assert all(i["date"] for i in minutes["items"])


@pytest.fixture
def config():
    return load_config("gloucester")


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def test_collects_minutes_since_start_date_only(config, tmp_path):
    client = FakeCityClient()
    summary = fetch_minutes.run(config, client, tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    minutes = [d for m in store.values() for d in m.get("minutes", [])]
    assert summary["minutes_added"] == len(minutes) > 0
    since = config["archive"]["minutes_since"]
    assert all(m["date"] >= since for m in store.values())
    # Agenda collections are not collected here.
    assert all(m.get("minutes") for m in store.values())
    # Budget & Finance minutes land under the calendar's name for that committee.
    assert any(m["body"] == "City Council Budget & Finance Committee" for m in store.values())
    again = FakeCityClient()
    assert fetch_minutes.run(config, again, tmp_path, now=FETCHED_AT)["minutes_added"] == 0
    assert [u for u in again.urls if "ADID=" in u] == [], "saved minutes are not downloaded again"


def test_the_archive_centers_site_can_be_its_own_tables(config, tmp_path):
    # A town whose other reader is a portal has no [meetings] base_url: [archive] gives the Archive Center's site.
    config = {**config, "meetings": {k: v for k, v in config["meetings"].items() if k != "base_url"},
              "archive": {**config["archive"], "base_url": config["meetings"]["base_url"]}}
    assert fetch_minutes.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)["minutes_added"] > 0


def test_minutes_attach_to_recorded_meeting(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    page = (FIXTURES / "civicplus_archive_index.html").read_text()
    # Pretend the Human Rights Commission posted minutes for its Sept 28 meeting.
    page = page.replace(">March 16, 2026 MINUTES", ">September 28, 2026 MINUTES", 1)

    class Client(FakeCityClient):
        def get(self, url):
            if url.endswith("/Archive.aspx"):
                self.urls.append(url)
                return FakeResponse(page.encode())
            return super().get(url)

    fetch_minutes.run(config, Client(), tmp_path, now=FETCHED_AT.replace(day=29))
    hrc = load(tmp_path)["12928"]
    assert hrc["minutes"] and hrc["minutes"][0]["title"].startswith("September 28, 2026")
    assert not any(m.get("source") == "archive" and m["date"] == "2026-09-28" for m in load(tmp_path).values())


def test_minutes_go_with_the_meeting_that_took_place():
    """Of a board's meetings on the minutes' day, one called off or taken off its listing is passed over, wherever it
    is in the store; two that could both be its are reported, and the first taken."""
    def meeting(meeting_id, **fields):
        return {"id": meeting_id, "date": "2026-09-28", "body": "Planning Board", "title": "Planning Board",
                "status": "scheduled", "listed": True, **fields}

    store = {"cancelled": meeting("cancelled", status="cancelled"), "postponed": meeting("postponed", status="postponed"),
             "removed": meeting("removed", listed=False), "doubtful": meeting("doubtful", correction={"doubtful": True}),
             "held": meeting("held")}
    ambiguous = []
    assert fetch_minutes.find_meeting(store, "Planning Board", "2026-09-28", "September 28, 2026", ambiguous)["id"] == "held"
    assert ambiguous == []
    # None held: the first is still its meeting, as before, and reported.
    del store["held"]
    assert fetch_minutes.find_meeting(store, "Planning Board", "2026-09-28", "September 28, 2026", ambiguous)["id"] == "cancelled"
    assert len(ambiguous) == 1
    ambiguous = []
    store["second"], store["third"] = meeting("second"), meeting("third")
    assert fetch_minutes.find_meeting(store, "Planning Board", "2026-09-28", "September 28, 2026", ambiguous)["id"] == "second"
    assert len(ambiguous) == 1 and "second" in ambiguous[0] and "third" in ambiguous[0]
    # A listing says "rescheduled" of the meeting on its new day too: that one isn't passed over for a cancelled one.
    moved = {"cancelled": meeting("cancelled", status="cancelled"), "moved": meeting("moved", status="rescheduled")}
    ambiguous = []
    assert fetch_minutes.find_meeting(moved, "Planning Board", "2026-09-28", "September 28, 2026", ambiguous)["id"] == "moved"
    assert ambiguous == []
    # A subcommittee's minutes still go with its subcommittee's meeting first.
    store["sub"] = meeting("sub", title="Planning Board Subcommittee", status="cancelled")
    assert fetch_minutes.find_meeting(store, "Planning Board", "2026-09-28", "Subcommittee September 28", [])["id"] == "sub"


def test_minutes_summary_records_decisions(config, tmp_path):
    fetch_minutes.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    client = FakeAnthropic()
    summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    documents = sum(len(m.get("minutes", [])) and 1 for m in load(tmp_path).values())
    asked = [set(c["output_config"]["format"]["schema"]["properties"]) for c in client.calls]
    # A summary of each, then (they're scans, with no text of their own) a transcription of each.
    summaries = [a for a in asked if "decisions" in a]
    assert len(summaries) == documents and asked[:documents] == summaries
    assert asked[documents:] == [{"transcript"}] * documents
    saved = [json.loads(p.read_text()) for p in (tmp_path / "summaries").glob("*.json")]
    assert all(s["kind"] == "minutes" and s["decisions"] for s in saved)


def test_spending_limit_stops_run(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    config["summaries"]["max_cost_per_run"] = 0.0
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] == 0
    assert "spending limit" in result["errors"][0]


def test_run_limits_default_when_left_out(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    for key in ("max_per_run", "max_cost_per_run"):
        config["summaries"].pop(key)
    assert summarize.summary_settings(config)["max_cost_per_run"] == summarize.DEFAULT_MAX_COST_PER_RUN
    result = summarize.run(config, FakeAnthropic(), tmp_path, limit=50, now=FETCHED_AT)
    assert result["summarized"] > 0 and not result["errors"]


def test_missing_prices_send_nothing(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    del config["summaries"]["input_price"]
    client = FakeAnthropic()
    result = summarize.run(config, client, tmp_path, limit=50, now=FETCHED_AT)
    assert not client.calls and result["summarized"] == 0 and result["remaining"] > 0
    assert "input_price" in result["errors"][0]


@pytest.mark.parametrize("name, expected", [
    ("Memorial Park Trustees Agenda", ("Memorial Park Trustees", "agendas")),
    ("LEPC Meeting Agenda", ("LEPC Meeting", "agendas")),
    ("Town Meeting Agendas", ("Town Meeting", "agendas")),
    ("Large House Review Study Committee Agendas & Packets", ("Large House Review Study Committee", "agendas")),
    ("Select Board Agenda Packets", ("Select Board", "packets")),
    ("Zoning Board of Appeals Agenda Packet", ("Zoning Board of Appeals", "packets")),
])
def test_collection_body_agendas_and_packets(name, expected):
    assert civicplus.collection_body(name) == expected


def archive_client(page: str, event_page: str | None = None):
    class Client(FakeCityClient):
        def get(self, url):
            if url.endswith("/Archive.aspx"):
                self.urls.append(url)
                return FakeResponse(page.encode())
            return super().get(url)
    return Client(event_page=event_page)


ARCHIVE_PAGE = (FIXTURES / "civicplus_archive_index.html").read_text()


def retitle(page: str, adid: str, title: str) -> str:
    """The archive index with item adid titled title."""
    page, n = re.subn(rf'(value="1_\d_0_{adid}">)[^<]*', rf"\g<1>{title} ", page)
    assert n == 1
    return page


def test_minutes_the_city_retitles_for_another_day_follow_the_title(config, tmp_path):
    """Minutes first titled for the 16th, a meeting of their own, are retitled for the 8th: their meeting is dated
    the 8th, without saying it moved, and isn't downloaded again; the next run changes nothing."""
    first = retitle(ARCHIVE_PAGE, "20127", "September 16, 2026")
    fetch_minutes.run(config, archive_client(first), tmp_path, now=FETCHED_AT)
    before = load(tmp_path)["archive-20127"]
    assert before["date"] == "2026-09-16" and [d["id"] for d in before["minutes"]] == ["20127"]

    client = archive_client(ARCHIVE_PAGE)
    summary = fetch_minutes.run(config, client, tmp_path, now=FETCHED_AT)
    after = load(tmp_path)["archive-20127"]
    assert summary["meetings_redated"] == 1 and summary["minutes_added"] == 0
    assert [u for u in client.urls if "ADID=" in u] == [], "the minutes aren't downloaded again"
    assert after["date"] == "2026-09-08" and after["minutes"] == before["minutes"]
    assert after["titled_dates"] == [{"at": FETCHED_AT.isoformat(timespec="seconds"), "date": "2026-09-16"}]
    assert after.get("history", []) == before.get("history", [])
    assert fetch_minutes.run(config, archive_client(ARCHIVE_PAGE), tmp_path, now=FETCHED_AT)["meetings_redated"] == 0
    assert load(tmp_path)["archive-20127"] == after


def test_minutes_retitled_as_the_days_real_minutes_are_posted_go_to_their_own_meetings(config, tmp_path):
    """The 16th's own minutes, listed first, are posted as the misdated ones are retitled for the 8th: each goes to
    its own day, whatever order the index lists them in."""
    fetch_minutes.run(config, archive_client(retitle(ARCHIVE_PAGE, "20127", "September 16, 2026")), tmp_path,
                      now=FETCHED_AT)
    page = ARCHIVE_PAGE.replace('<option value="1_1_0_20127">',
                                '<option value="1_1_0_20200">September 16, 2026 </option><option value="1_1_0_20127">', 1)
    summary = fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    assert summary["meetings_redated"] == 1 and summary["minutes_added"] == 1
    assert store["archive-20127"]["date"] == "2026-09-08"
    assert [d["id"] for d in store["archive-20127"]["minutes"]] == ["20127"]
    assert store["archive-20200"]["date"] == "2026-09-16"


def test_a_meeting_with_more_than_its_minutes_keeps_its_date(config, tmp_path):
    """A calendar's meeting, or one with an agenda of its own, is dated by its listing, not its minutes' title."""
    first = retitle(ARCHIVE_PAGE, "20127", "September 16, 2026")
    fetch_minutes.run(config, archive_client(first), tmp_path, now=FETCHED_AT)
    path = tmp_path / "meetings" / "meetings.json"
    store = load(tmp_path)
    store["archive-20127"]["agendas"] = [{"id": "20126", "sha256": "x"}]
    path.write_text(json.dumps(store))
    assert fetch_minutes.run(config, archive_client(ARCHIVE_PAGE), tmp_path, now=FETCHED_AT)["meetings_redated"] == 0
    assert load(tmp_path)["archive-20127"]["date"] == "2026-09-16"


def test_archive_agendas_are_saved_with_agendas_since(config, tmp_path):
    config["archive"]["agendas_since"] = "2026-07-01"
    # A second agenda for September 17 (the fixture's revision, 20109, is the newer number), and a
    # cancellation notice in place of August 6's.
    page = retitle(retitle(ARCHIVE_PAGE, "20022", "September 17, 2026"), "19985", "CANCELED: Planning Board August 6, 2026")
    summary = fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    board = {m["date"]: m for m in store.values() if m["body"] == "Planning Board"}
    assert sorted(board) == ["2026-07-16", "2026-09-03", "2026-09-17"]
    assert [a["id"] for a in board["2026-09-17"]["agendas"]] == ["20022", "20109"]
    assert all(m["source"] == "archive" and not m.get("minutes") for m in board.values())
    assert summary["agendas_added"] == 4 and summary["meetings_created_from_agendas"] == 3
    # Saved agendas aren't saved again.
    assert fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)["agendas_added"] == 0
    assert len(load(tmp_path)) == len(store)


def test_archive_agenda_attaches_to_the_calendar_meeting(config, tmp_path):
    no_agenda = re.sub(r'<a [^>]*lnkDownloadAgenda.*?</a>', "", (FIXTURES / "civicplus_event.html").read_text(), flags=re.S)
    fetch_meetings.run(config, FakeCityClient(event_page=no_agenda), tmp_path, now=FETCHED_AT)
    config["archive"]["agendas_since"] = "2026-09-20"
    page = retitle(ARCHIVE_PAGE, "20109", "October 1, 2026")
    fetch_minutes.run(config, archive_client(page, no_agenda), tmp_path, now=FETCHED_AT)
    meeting = next(m for m in load(tmp_path).values() if m["body"] == "Planning Board" and m["date"] == "2026-10-01")
    assert meeting.get("source", "calendar") == "calendar"
    assert [a["id"] for a in meeting["agendas"]] == ["20109"]


def test_archive_agenda_leaves_another_sources_agenda(config, tmp_path):
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    meeting = next(m for m in store.values() if m["body"] == "Planning Board" and m["date"] == "2026-10-01")
    for agenda in meeting["agendas"]:
        agenda["source_url"] = "https://gloucesterma.api.civicclerk.com/v1/Meetings/GetMeetingFileStream(fileId=7)"
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    config["archive"]["agendas_since"] = "2026-09-20"
    page = retitle(ARCHIVE_PAGE, "20109", "October 1, 2026")
    summary = fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    after = load(tmp_path)[meeting["id"]]
    assert after["agendas"] == meeting["agendas"] and summary["agendas_added"] == 0


def test_subcommittee_agenda_gets_its_own_meeting(config, tmp_path):
    config["archive"]["agendas_since"] = "2026-05-21"
    fetch_minutes.run(config, archive_client(ARCHIVE_PAGE), tmp_path, now=FETCHED_AT)
    may21 = [m for m in load(tmp_path).values() if m["body"] == "Planning Board" and m["date"] == "2026-05-21"]
    assert sorted((m["title"], [a["id"] for a in m["agendas"]]) for m in may21) == [
        ("Planning Board", ["19693"]), ("Planning Board Subcommittee Meeting", ["19694"])]


def test_archive_agenda_leaves_a_linked_agenda_from_another_source(config, tmp_path):
    """A CivicClerk listing that links the board's agenda, without a saved copy, beside the calendar's listing."""
    no_agenda = re.sub(r'<a [^>]*lnkDownloadAgenda.*?</a>', "", (FIXTURES / "civicplus_event.html").read_text(), flags=re.S)
    fetch_meetings.run(config, FakeCityClient(event_page=no_agenda), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    store["civicclerk-7"] = {**next(m for m in store.values() if m["body"] == "Planning Board" and m["date"] == "2026-10-01"),
                             "id": "civicclerk-7", "source": "civicclerk", "slug": "2026-10-01-planning-board-2",
                             "agenda_url": "https://gloucesterma.api.civicclerk.com/v1/Meetings/GetMeetingFileStream(fileId=7)"}
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    config["archive"]["agendas_since"] = "2026-09-20"
    summary = fetch_minutes.run(config, archive_client(retitle(ARCHIVE_PAGE, "20109", "October 1, 2026"), no_agenda),
                                tmp_path, now=FETCHED_AT)
    assert summary["agendas_added"] == 0
    assert not any(m.get("agendas") for m in load(tmp_path).values() if m["date"] == "2026-10-01")


def rename_agendas(page: str, name: str) -> str:
    """The archive index with the Planning Board's agenda collection named name."""
    assert "Planning Board - Agendas:" in page
    return page.replace("Planning Board - Agendas:", f"{name}:", 1)


def test_a_subcommittee_boards_meetings_are_kept_across_runs(config, tmp_path):
    """A board whose own name says Subcommittee: its meetings are recorded once, and minutes saved with them stay."""
    config["archive"]["agendas_since"] = "2026-07-01"
    page = rename_agendas(ARCHIVE_PAGE, "Capital Subcommittee - Agendas")
    first = fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    capital = {k: m for k, m in store.items() if m["body"] == "Capital Subcommittee"}
    assert first["meetings_created_from_agendas"] == len(capital) == 5
    assert all(m["title"] == "Capital Subcommittee" for m in capital.values())
    key = next(k for k, m in capital.items() if m["date"] == "2026-09-03")
    store[key]["minutes"] = [{"id": "1"}]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    client = archive_client(page)
    again = fetch_minutes.run(config, client, tmp_path, now=FETCHED_AT)
    after = load(tmp_path)
    assert again["agendas_added"] == again["meetings_created_from_agendas"] == 0
    assert after[key]["minutes"] == [{"id": "1"}] and after[key]["slug"] == store[key]["slug"]
    assert len(after) == len(store)


def test_a_cancellation_notice_cancels_the_archive_meeting(config, tmp_path):
    config["archive"]["agendas_since"] = "2026-07-01"
    fetch_minutes.run(config, archive_client(ARCHIVE_PAGE), tmp_path, now=FETCHED_AT)
    # The city posts a notice that the September 3 meeting is cancelled.
    page = retitle(ARCHIVE_PAGE, "20022", "September 3, 2026 - CANCELLED")
    summary = fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    meeting = next(m for m in load(tmp_path).values() if m["body"] == "Planning Board" and m["date"] == "2026-09-03")
    assert meeting["status"] == "cancelled" and summary["meetings_cancelled_from_agendas"] == 1
    assert meeting["history"][-1]["field"] == "status"


def test_items_that_arent_the_boards_agenda_are_left_out(config, tmp_path):
    config["archive"]["agendas_since"] = "2026-07-01"
    config["archive"]["agenda_exclude"] = r"^SBC\b"
    page = retitle(retitle(retitle(ARCHIVE_PAGE, "20022", "Planning Board Minutes September 3, 2026"),
                           "19985", "SBC Agenda September 3, 2026"), "19906", "Presentation to the Board July 16, 2026")
    fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    board = {m["date"]: [a["id"] for a in m["agendas"]] for m in load(tmp_path).values() if m["body"] == "Planning Board"}
    assert board == {"2026-09-03": ["20038"], "2026-09-17": ["20109"]}


def test_a_collection_with_no_boards_name_is_left_out(config, tmp_path):
    config["archive"]["agendas_since"] = "2026-07-01"
    summary = fetch_minutes.run(config, archive_client(rename_agendas(ARCHIVE_PAGE, "2026 Agendas")), tmp_path,
                                now=FETCHED_AT)
    assert summary["agendas_added"] == 0 and not any(m.get("agendas") for m in load(tmp_path).values())


def test_agendas_are_saved_a_few_a_run_newest_first(config, tmp_path):
    config["archive"].update(agendas_since="2026-01-01", max_agendas_per_run=3)
    page = retitle(ARCHIVE_PAGE, "20022", "September 17, 2026")
    first = fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)
    assert first["agendas_added"] == 3 and first["agendas_waiting"] > 0
    saved = sorted(a["id"] for m in load(tmp_path).values() for a in m.get("agendas", []))
    assert saved == ["20022", "20038", "20109"]
    for _ in range(5):
        if not fetch_minutes.run(config, archive_client(page), tmp_path, now=FETCHED_AT)["agendas_waiting"]:
            break
    else:
        pytest.fail("agendas still waiting after five runs")
    sept17 = next(m for m in load(tmp_path).values() if m["body"] == "Planning Board" and m["date"] == "2026-09-17")
    assert [a["id"] for a in sept17["agendas"]] == ["20022", "20109"]


def test_items_that_wont_be_saved_dont_hold_up_the_rest(config, tmp_path):
    """A meeting whose agenda another source posts: its Archive Center copies don't take the run's places."""
    fetch_meetings.run(config, FakeCityClient(), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    for date in ("2026-09-17", "2026-09-03"):
        store[f"civicclerk-{date}"] = {"id": f"civicclerk-{date}", "source": "civicclerk", "date": date,
                                       "body": "Planning Board", "title": "Planning Board", "slug": f"cc-{date}",
                                       "status": "scheduled", "agenda_url": "https://example.civicclerk.com/file"}
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    config["archive"].update(agendas_since="2026-07-01", max_agendas_per_run=2)
    summary = fetch_minutes.run(config, archive_client(ARCHIVE_PAGE), tmp_path, now=FETCHED_AT)
    assert summary["agendas_added"] == 2 and summary["agendas_waiting"] == 1


@pytest.mark.parametrize("title, cancelled, saved", [
    ("CANCELED: Planning Board Agenda", True, False),
    ("Planning Board Agenda - CANCELLED", True, False),
    ("Agenda - Cancellation of Taxes", False, True),
    ("Agenda (rescheduled from the cancelled meeting)", False, True),
    ("Design Review Board Agenda & Packet", False, True),
    ("Agenda - approve minutes", False, True),
    ("Planning Board Minutes", False, False),
    ("Planning Board packet", False, False),
])
def test_agenda_collection_items(title, cancelled, saved):
    assert bool(fetch_minutes.CANCELLED_ITEM.search(title)) == cancelled
    assert (fetch_minutes.wanted_item({"title": title}) and not cancelled) == saved


def test_meeting_in_a_collections_name_is_the_boards_when_only_that_is_known():
    store = {"1": {"body": "Planning Board"}, "2": {"body": "Town Meeting"}}
    assert fetch_minutes.board_name(store, "Planning Board Meeting") == "Planning Board"
    assert fetch_minutes.board_name(store, "Town Meeting") == "Town Meeting"
    assert fetch_minutes.board_name({}, "Planning Board Meeting") == "Planning Board Meeting"


def test_minutes_in_a_collection_named_for_the_boards_meetings_go_with_the_boards_meeting(config, tmp_path):
    """An Agenda Center's meeting of the Planning Board, and that day's minutes in the Archive Center's "Planning Board
    Meeting Minutes": one meeting, which has them."""
    url = "https://www.gloucester-ma.gov/AgendaCenter/ViewFile/Agenda/_09032026-1"
    held = {"id": "agendacenter-_09032026-1", "source": "agendacenter", "date": "2026-09-03", "body": "Planning Board",
            "title": "Planning Board", "status": "scheduled", "slug": "2026-09-03-planning-board", "agenda_url": url,
            "agendas": [], "minutes": [], "listed": True}
    (tmp_path / "meetings").mkdir()
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps({held["id"]: held}))
    assert "Planning Board - Minutes:" in ARCHIVE_PAGE
    page = ARCHIVE_PAGE.replace("Planning Board - Minutes:", "Planning Board Meeting Minutes:", 1)
    item = re.search(r'Planning Board Meeting Minutes:.*?value="1_\d_0_(\d+)"', page, re.S).group(1)
    fetch_minutes.run(config, archive_client(retitle(page, item, "September 3, 2026")), tmp_path, now=FETCHED_AT)
    store = load(tmp_path)
    assert [d["id"] for d in store[held["id"]]["minutes"]] == [item]
    assert not any(m["body"] == "Planning Board Meeting" for m in store.values())


def run_main(monkeypatch, config, data_dir):
    monkeypatch.setattr(fetch_minutes, "load_config", lambda town: config)
    monkeypatch.setattr(sys, "argv", ["fetch_minutes", "--data", str(data_dir)])
    return fetch_minutes.main()


def test_a_failed_archive_keeps_its_agendas_waiting_and_still_reads_the_linked_sources(config, tmp_path, monkeypatch):
    status = tmp_path / "meetings" / fetch_minutes.STATUS_FILE
    status.parent.mkdir(parents=True)
    status.write_text(json.dumps({"agendas_waiting": 4, "minutes_waiting": 9, "waiting_newest": "2026-10-01",
                                  "agendas_newest": "2026-08-01"}))
    config = {**config, "meetings": {**config["meetings"], "agenda_center": {"since": "2026-01-01"}}}

    def fail(*args, **kwargs):
        raise FetchError("https://example.org/Archive.aspx: 503")
    monkeypatch.setattr(fetch_minutes, "run", fail)
    monkeypatch.setattr(fetch_minutes, "run_linked", lambda *a, **k: {"minutes_added": 2, "minutes_waiting": 0,
                                                                       "waiting_newest": None, "errors": []})
    assert run_main(monkeypatch, config, tmp_path) == 1
    saved = json.loads(status.read_text())
    # The agendas' own newest date, not the minutes' that are no longer waiting.
    assert saved["agendas_waiting"] == 4 and saved["minutes_waiting"] == 0 and saved["waiting_newest"] == "2026-08-01"
    assert "503" in saved["errors"][0] and saved["complete"] is False

    # A status file that can't be read counts nothing, and the run still goes on.
    status.write_text("not json")
    assert run_main(monkeypatch, config, tmp_path) == 1
    assert json.loads(status.read_text())["agendas_waiting"] == 0


def test_a_town_with_nothing_to_collect_has_no_minutes_waiting(config, tmp_path, monkeypatch):
    status = tmp_path / "meetings" / fetch_minutes.STATUS_FILE
    status.parent.mkdir(parents=True)
    status.write_text(json.dumps({"minutes_waiting": 9}))
    config = {k: v for k, v in config.items() if k != "archive"}
    config["meetings"] = {k: v for k, v in config["meetings"].items() if k not in fetch_minutes.LINKED.values()}
    assert run_main(monkeypatch, config, tmp_path) == 0
    saved = json.loads(status.read_text())
    assert saved["minutes_waiting"] == 0 and saved["agendas_waiting"] == 0 and saved["updated_at"]


def test_a_meeting_known_from_its_agenda_has_a_page(config, tmp_path, monkeypatch):
    """A meeting recorded from an Archive Center agenda, with no minutes yet, builds its page."""
    from pipeline import build_site, bucket_data
    from conftest import BUILT_AT
    data = tmp_path / "data"
    fetch_meetings.run(config, FakeCityClient(), data, now=FETCHED_AT)
    config["archive"]["agendas_since"] = "2026-07-01"
    fetch_minutes.run(config, archive_client(ARCHIVE_PAGE), data, now=FETCHED_AT)
    meeting = next(m for m in load(data).values() if m.get("source") == "archive" and m.get("agendas") and not m.get("minutes"))
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    monkeypatch.setattr(bucket_data.requests, "get", lambda url, timeout, headers: type("R", (), {"status_code": 404})())
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    page = (out / "meetings" / meeting["slug"] / "index.html").read_text()
    assert "known from its" in page and f'Archive.aspx?ADID={meeting["agendas"][-1]["id"]}' in page


# ---- Collections read in full ----------------------------------------------

COLLECTION_PAGE = (FIXTURES / "civicplus_archive_collection.html").read_text()


def test_the_main_page_lists_a_collections_newest_items_and_its_own_page_them_all():
    collections = civicplus.parse_archive_index(ARCHIVE_PAGE, BASE)
    assert {len(c["items"]) for c in collections} == {civicplus.index_items(collections)} == {15}
    assert civicplus.collection_url(BASE, "36") == f"{BASE}/Archive.aspx?AMID=36"


def test_parse_archive_collection():
    items = civicplus.parse_archive_collection(COLLECTION_PAGE, BASE)
    assert items[0] == {"id": "20356", "title": "November 24, 2026", "date": "2026-11-24",
                        "url": f"{BASE}/Archive.aspx?ADID=20356"}
    assert len(items) == len({i["id"] for i in items}) == 53
    assert all(i["date"] for i in items)
    # The special meeting the main page's 15 leave out (posted before the earliest it lists), and 2025's minutes.
    assert any(i["id"] == "19843" and i["date"] == "2026-06-16" for i in items)
    assert sum(i["date"].startswith("2025") for i in items) > 20
    # A link to an item elsewhere on the page (a sidebar's) isn't the collection's.
    sidebar = '<div class="sidebar"><a href="Archive.aspx?ADID=99999"><span>May 1, 2025</span></a></div>'
    assert len(civicplus.parse_archive_collection(sidebar + COLLECTION_PAGE, BASE)) == 53


def test_a_collection_is_truncated_when_its_list_is_full_and_reaches_back_no_further_than_since():
    council = next(c for c in civicplus.parse_archive_index(ARCHIVE_PAGE, BASE) if c["id"] == "36")
    # Its earliest posted item listed is March 24, 2026's minutes.
    assert civicplus.collection_truncated(council, "2025-01-01", 15)
    assert civicplus.collection_truncated(council, "2026-03-24", 15)
    assert not civicplus.collection_truncated(council, "2026-06-28", 15)
    # Fewer items than the page lists of any collection: the collection has no more.
    assert not civicplus.collection_truncated({**council, "items": council["items"][:14]}, "2025-01-01", 15)
    assert not civicplus.collection_truncated({**council, "items": []}, "2025-01-01", 0)
    # An earliest item with no date.
    earliest = min(council["items"], key=lambda i: int(i["id"]))
    undated = [{**i, "date": None} if i is earliest else i for i in council["items"]]
    assert civicplus.collection_truncated({**council, "items": undated}, "2026-06-28", 15)


class CollectionClient(FakeCityClient):
    """The Archive Center with City Council Minutes' own page; another collection's page isn't found."""

    def get(self, url):
        if "Archive.aspx?AMID=36" in url:
            self.urls.append(url)
            return FakeResponse(COLLECTION_PAGE.encode())
        if "Archive.aspx?AMID=" in url:
            self.urls.append(url)
            raise FetchError(f"{url}: 404")
        return super().get(url)


def test_a_daily_run_reads_no_collection_in_full(config, tmp_path):
    config["archive"]["minutes_since"] = "2025-01-01"
    client = CollectionClient()
    summary = fetch_minutes.run(config, client, tmp_path, now=FETCHED_AT)
    assert not [u for u in client.urls if "AMID=" in u]
    assert "collections_read" not in summary
    council = [m for m in load(tmp_path).values() if m["body"] == "City Council"]
    assert min(m["date"] for m in council) == "2026-03-24"


def test_collections_the_main_page_cuts_short_are_read_in_full(config, tmp_path):
    """With the window opened back to 2025, as the archive's listing pass opens it, the City Council's minutes from
    2025 on are found on its collection's own page; the four collections whose lists reach no further back than
    since are each asked for once, and one that isn't found keeps the main page's items."""
    config["archive"].update(minutes_since="2025-01-01", max_collections_per_run=100)
    client = CollectionClient()
    summary = fetch_minutes.run(config, client, tmp_path, now=FETCHED_AT)
    asked = sorted(u.rsplit("=", 1)[1] for u in client.urls if "AMID=" in u)
    # Budget and Finance (38), City Council (36), Conservation (48) and Planning Board (58) minutes; not the
    # Affordable Housing Trust's (60), whose list reaches 2024, nor the Planning Board's agendas (57).
    assert asked == ["36", "38", "48", "58"]
    assert summary["collections_read"] == 1 and summary["collections_failed"] == 3
    assert summary["collections_not_read"] == 0
    assert sum("404" in e for e in summary["errors"]) == 3
    council = {m["date"] for m in load(tmp_path).values() if m["body"] == "City Council"}
    assert sum(d.startswith("2025") for d in council) > 20
    assert "2026-06-16" in council
    assert min(council) >= "2025-01-01"
    # The Budget and Finance minutes the main page lists are still saved.
    assert any(m["body"] == "City Council Budget & Finance Committee" and m["date"] >= "2025-02-05"
               for m in load(tmp_path).values())


def test_a_browser_check_on_a_collection_page_stops_the_run(config, tmp_path):
    from pipeline.http import BrowserCheck

    class Client(FakeCityClient):
        def get(self, url):
            if "AMID=" in url:
                raise BrowserCheck(f"{url}: a browser check")
            return super().get(url)

    config["archive"].update(minutes_since="2025-01-01", max_collections_per_run=1)
    with pytest.raises(BrowserCheck):
        fetch_minutes.run(config, Client(), tmp_path, now=FETCHED_AT)


def test_the_archive_listing_pass_reads_every_collection_in_full(config):
    from pipeline import archive_listing
    opened = archive_listing.open_window(config, "2025-01-01")
    assert opened["archive"]["minutes_since"] == "2025-01-01"
    assert opened["archive"]["max_collections_per_run"] == archive_listing.CAP


def test_a_collection_page_that_cant_be_read_fails_the_run(config, tmp_path, monkeypatch):
    """So the archive's listing pass tries its minutes step again later rather than counting it done; the minutes
    it could read are saved all the same."""
    config["archive"].update(minutes_since="2025-01-01", max_collections_per_run=100)
    monkeypatch.setattr(fetch_minutes, "vendor_client", lambda *a, **k: CollectionClient())
    assert run_main(monkeypatch, config, tmp_path) == 1
    assert any(m["body"] == "City Council" and m["date"] < "2026-01-01" for m in load(tmp_path).values())


def test_a_collection_page_in_a_layout_it_doesnt_read_is_a_failure(config, tmp_path):
    class Client(CollectionClient):
        def get(self, url):
            if "AMID=" in url:
                self.urls.append(url)
                return FakeResponse(b"<html><body>A new layout</body></html>")
            return super().get(url)

    config["archive"].update(minutes_since="2025-01-01", max_collections_per_run=100)
    summary = fetch_minutes.run(config, Client(), tmp_path, now=FETCHED_AT)
    assert summary["collections_read"] == 0 and summary["collections_failed"] == 4
    assert all("layout" in e for e in summary["errors"] if "AMID=" in e)
