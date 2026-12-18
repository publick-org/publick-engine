"""Public bodies' meetings from Rhode Island's Open Meetings portal: South Kingstown School
Committee's completed meetings' feed and two meeting pages (tests/fixtures/opengov_*), saved
and trimmed; and their videos from a clerk's ClerkBase dockets (a docket of Pawtucket's City
Council, tests/fixtures/clerkbase_docket.htm, trimmed)."""

import copy
import json
from datetime import datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeOpenGov, FakeOpenGovTown

from pipeline import absences, clerkbase, fetch_opengov_meetings, opengov, youtube
from pipeline.meeting_store import load_store
from pipeline.http import FetchError

NOW = datetime(2026, 10, 15, 7, 0, tzinfo=TZ)


def south_kingstown() -> dict:
    """[opengov_meetings] as South Kingstown's config would have it."""
    return {"page_url": "https://opengov.sos.ri.gov/OpenMeetingsPublic/OpenMeetingDashboard?subtopmenuId=201",
            "source_name": "Rhode Island Open Meetings portal", "since": "2026-01-01",
            "bodies": {"South Kingstown School Committee": "School Committee"}}


@pytest.fixture
def town(config):
    town = copy.deepcopy(config)
    town["opengov_meetings"] = south_kingstown()
    return town


def run(town, tmp_path, client=None, now=NOW):
    client = client or FakeOpenGov()
    status = fetch_opengov_meetings.run(town, client, tmp_path, now=now)
    return status, load_store(tmp_path), client


# ---- The feed and the meeting's page --------------------------------------------------------

def test_feed():
    found = {m["id"]: m for m in opengov.parse_feed((FIXTURES / "opengov_completed.xml").read_text())}
    assert found[1093108] == {"id": 1093108, "date": "2026-09-08", "start_time": "17:00",
                              "location": "South Kingstown High School Cafeteria, 215 Columbia Street, Wakefield, RI, 02879"}
    assert found[764250]["date"] == "2006-06-13"
    assert opengov.parse_feed(FakeOpenGov.feed([])) == []
    with pytest.raises(ValueError):
        opengov.parse_feed("<html>Maintenance</html>")


def test_meeting_page_with_minutes():
    page = opengov.parse_meeting((FIXTURES / "opengov_meeting_minutes.html").read_text())
    assert page["body"] == "South Kingstown School Committee"
    assert not page["annual_calendar"] and not page["announcement"] and not page["cancelled"]
    assert [a["path"] for a in page["agendas"]] == ["\\Notices\\3959\\2026\\565478.pdf"]
    minutes = page["minutes"][0]
    assert minutes["path"] == "\\Minutes\\3959\\2026\\567158.pdf" and minutes["filed"] == "2026-09-22T18:47"
    # Who filed it isn't kept.
    assert minutes["label"] == "SC Approved - 9.22.2026, Minutes filed on Sep 22 2026, 06:47PM"


def test_meeting_page_with_an_amended_agenda():
    page = opengov.parse_meeting((FIXTURES / "opengov_meeting_amended.html").read_text())
    assert [a["number"] for a in page["agendas"]] == ["568407", "568418"]
    assert page["minutes"] == []


def test_file_url():
    assert opengov.file_url("\\Notices\\3959\\2026\\568418.pdf") == \
        "https://opengov.sos.ri.gov/Common/DownloadMeetingFiles?FilePath=%5CNotices%5C3959%5C2026%5C568418.pdf"


# ---- A run ----------------------------------------------------------------------------------

def test_run_records_meetings_and_saves_documents(town, tmp_path):
    status, store, client = run(town, tmp_path)
    # The 2006 meeting is before since; the annual calendar isn't a meeting.
    assert set(store) == {"opengov-1093108", "opengov-1094476", "opengov-1094488"}
    assert status["not_meetings"] == {"1082970": "annual calendar"}
    m = store["opengov-1093108"]
    assert m["source"] == "opengov" and m["body"] == "School Committee" and m["title"] == "School Committee Meeting"
    assert m["date"] == "2026-09-08" and m["start_time"] == "17:00" and m["status"] == "scheduled"
    assert m["source_url"] == "https://opengov.sos.ri.gov/OpenMeetingsPublic/MeetingInformation?MeetingID=1093108"
    assert m["location"].startswith("South Kingstown High School Cafeteria")
    assert not m.get("history")
    agenda, minutes = m["agendas"][-1], m["minutes"][-1]
    assert agenda["posted_on"] == "the Open Meetings portal" and agenda["portal_path"].endswith("565478.pdf")
    assert minutes["filed_at"] == "2026-09-22T18:47"
    assert (tmp_path / "meetings" / "minutes" / minutes["file"]).read_bytes().startswith(b"%PDF")
    # Both agendas, the amended one last, with the change in the meeting's history.
    amended = store["opengov-1094476"]
    assert [a["portal_path"][-10:] for a in amended["agendas"]] == ["568407.pdf", "568418.pdf"]
    assert amended["history"][-1]["field"] == "agenda"
    assert status["documents_added"] == 6 and status["errors"] == []


def test_a_second_run_reads_only_what_can_change(town, tmp_path):
    run(town, tmp_path)
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 0
    assert not any("DownloadMeetingFiles" in url for url in client.urls)
    # Meetings with minutes, and the annual calendar, aren't read again; recent ones without minutes are.
    assert not any("MeetingID=1093108" in url or "MeetingID=1082970" in url for url in client.urls)
    assert any("MeetingID=1094476" in url for url in client.urls)


def test_minutes_filed_later(town, tmp_path):
    run(town, tmp_path)
    amended = (FIXTURES / "opengov_meeting_amended.html").read_text()
    with_minutes = amended.replace(
        "No minutes on file for this meeting.",
        "<a onclick=\"DownloadMeetingFiles('\\\\Minutes\\\\3959\\\\2026\\\\569001.pdf')\">"
        "Minutes filed on Oct 27 2026, 07:10PM by the clerk</a>")
    status, store, _ = run(town, tmp_path, FakeOpenGov(pages={1094476: with_minutes}))
    assert status["documents_added"] == 1
    assert store["opengov-1094476"]["minutes"][-1]["portal_path"].endswith("569001.pdf")


def test_upcoming_and_cancelled_meetings(town, tmp_path):
    page = (FIXTURES / "opengov_meeting_minutes.html").read_text().replace("565478", "569100").replace("567158", "569101")
    cancelled_page = page.replace('id="HdnCancelMeetingFlag" name="meetingDetailChange.CancelMeetingFlag" type="hidden" value="0"',
                                  'id="HdnCancelMeetingFlag" name="meetingDetailChange.CancelMeetingFlag" type="hidden" value="1"')
    client = FakeOpenGov(upcoming=[(1095000, "2026-10-27T17:00"), (1095001, "2026-11-10T17:00")],
                         pages={1095000: page, 1095001: cancelled_page})
    _, store, _ = run(town, tmp_path, client)
    assert store["opengov-1095000"]["date"] == "2026-10-27" and store["opengov-1095000"]["agendas"]
    cancelled = store["opengov-1095001"]
    assert cancelled["status"] == "cancelled" and "agendas" not in cancelled
    # The next run, the upcoming meeting is in no feed: no longer listed. The cancelled one stays cancelled.
    _, store, _ = run(town, tmp_path, FakeOpenGov(upcoming=[(1095001, "2026-11-10T17:00")],
                                                  pages={1095001: cancelled_page}))
    assert store["opengov-1095000"]["listed"] is False
    assert store["opengov-1095001"]["status"] == "cancelled"


def test_the_cancelled_feed(town, tmp_path):
    _, store, _ = run(town, tmp_path, FakeOpenGov(cancelled=[(1093108, "2026-09-08T17:00")]))
    assert store["opengov-1093108"]["status"] == "cancelled" and "minutes" not in store["opengov-1093108"]


def test_documents_limited_per_run(town, tmp_path):
    town["opengov_meetings"]["max_documents_per_run"] = 2
    status, store, _ = run(town, tmp_path)
    assert status["documents_added"] == 2 and status["meetings_waiting"] >= 1
    # The newest meeting left for a later run: everything waiting is that day or older.
    left = [m for m in store.values() if not m.get("page_checked") and m["status"] != "cancelled"]
    assert status["waiting_newest"] == max(m["date"] for m in left)
    for _ in range(3):
        status, store, _ = run(town, tmp_path)
    assert sum(len(m.get("agendas", [])) + len(m.get("minutes", [])) for m in store.values()) == 6
    # Every page read: one due only a check for changes isn't waiting for its documents.
    assert status["meetings_waiting"] == 0 and status["waiting_newest"] is None


def test_a_file_that_isnt_a_pdf(town, tmp_path):
    status, store, _ = run(town, tmp_path, FakeOpenGov(content={"567158": b"<html>Error</html>"}))
    assert any("not a PDF" in e for e in status["errors"])
    assert "page_checked" not in store["opengov-1093108"]


def test_a_feed_that_isnt_a_feed(town, tmp_path):
    client = FakeOpenGov()
    client.feeds[3] = "<html>Maintenance</html>"
    with pytest.raises(FetchError):
        run(town, tmp_path, client)


def test_minutes_not_posted_names_the_portal(town):
    m = {"date": "2026-10-13", "body": "School Committee", "status": "scheduled", "listed": True, "source": "opengov",
         "source_url": opengov.meeting_url(1094476), "source_name": "Rhode Island Open Meetings portal", "minutes": []}
    gap = absences.minutes_gap(town, m, NOW.date())
    assert gap["reason"] == "not_posted" and gap["source"] == "opengov" and gap["url"] == m["source_url"]


# ---- Videos from ClerkBase dockets ----------------------------------------------------------

FOLDER = "https://clerkshq.com/Content/Pawtucket-ri/council"
DOCKET = (FIXTURES / "clerkbase_docket.htm").read_text(encoding="utf-8")


def test_docket_url():
    assert clerkbase.docket_url(FOLDER, "2026-10-21") == f"{FOLDER}/2026/oct21_26dk.htm"
    assert clerkbase.docket_url(FOLDER + "/", "2026-02-05") == f"{FOLDER}/2026/feb05_26dk.htm"


def test_docket_video():
    # Its whole-meeting link plays January 7's meeting, left from that docket; its items play its own.
    assert "SCkRAP6hz1c" in DOCKET
    assert clerkbase.video(DOCKET) == "y_CuxXXyn2E"
    # Before the video is indexed, the docket links none.
    assert clerkbase.video(DOCKET.replace("youtube.com", "example.com")) is None
    # Two videos linked as often: neither is known to be the meeting's.
    assert clerkbase.video('<a href="https://youtu.be/aaaaaaaaaaa">1</a><a href="https://www.youtube.com/watch?v=bbbbbbbbbbb">2</a>') is None


def with_dockets(town, dockets):
    town["opengov_meetings"]["dockets"] = {"School Committee": FOLDER}
    return FakeOpenGov(dockets=dockets)


def test_a_docket_gives_its_meeting_a_video(town, tmp_path):
    client = with_dockets(town, {f"{FOLDER}/2026/sep08_26dk.htm": DOCKET})
    status, store, _ = run(town, tmp_path, client)
    assert store["opengov-1093108"]["video_id"] == "y_CuxXXyn2E"
    assert status["videos_linked"] == 1 and status["errors"] == []
    # October 13's two meetings, at 5 and 6 p.m., share a docket: neither is given its video, nor is it read.
    assert not any("video_id" in store[i] for i in ("opengov-1094476", "opengov-1094488"))
    assert not any("oct13" in url for url in client.urls)
    # A YouTube source without a channel takes it, matched to the meeting that links it.
    found = youtube.linked({"platform": "youtube", "boards": ["School Committee"]}, store, "2026-09-01")
    assert [(f["video_id"], f["listing"], f["date"]) for f in found] == [("y_CuxXXyn2E", "opengov-1093108", "2026-09-08")]
    # A meeting with its video isn't read again.
    _, _, client = run(town, tmp_path, with_dockets(town, {}))
    assert not any("clerkshq.com" in url for url in client.urls)


def test_a_docket_is_read_until_it_links_a_video(town, tmp_path):
    url = f"{FOLDER}/2026/sep08_26dk.htm"
    _, store, client = run(town, tmp_path, with_dockets(town, {}))
    assert url in client.urls and "video_id" not in store["opengov-1093108"]
    _, store, _ = run(town, tmp_path, with_dockets(town, {url: DOCKET.replace("youtube.com", "example.com")}))
    assert "video_id" not in store["opengov-1093108"]
    _, store, _ = run(town, tmp_path, with_dockets(town, {url: DOCKET}))
    assert store["opengov-1093108"]["video_id"] == "y_CuxXXyn2E"


def test_dockets_not_read(town, tmp_path):
    # Upcoming and cancelled meetings, and meetings older than recheck_days, aren't read.
    client = FakeOpenGov(upcoming=[(1095000, "2026-10-27T17:00")], cancelled=[(1093108, "2026-09-08T17:00")],
                         pages={1095000: (FIXTURES / "opengov_meeting_amended.html").read_text()})
    town["opengov_meetings"]["dockets"] = {"School Committee": FOLDER}
    _, _, client = run(town, tmp_path, client)
    assert not any("clerkshq.com" in url for url in client.urls)
    town["opengov_meetings"]["recheck_days"] = 30
    _, _, client = run(town, tmp_path, with_dockets(town, {}))
    assert not any("clerkshq.com" in url for url in client.urls)


def test_a_docket_that_cant_be_read(town, tmp_path):
    status, store, _ = run(town, tmp_path, with_dockets(town, {f"{FOLDER}/2026/sep08_26dk.htm": 403}))
    assert any("sep08_26dk.htm: HTTP 403" in e for e in status["errors"])
    assert "video_id" not in store["opengov-1093108"] and store["opengov-1093108"]["minutes"]


# ---- The config -----------------------------------------------------------------------------

@pytest.mark.parametrize("settings, message", [
    ({**south_kingstown(), "bodies": {}}, "needs bodies"),
    ({**south_kingstown(), "since": "2026"}, "since must be a date"),
    ({**south_kingstown(), "page_url": "opengov.sos.ri.gov"}, "page_url must be"),
    ({**south_kingstown(), "bodies": {"South Kingstown School Committee": ""}}, "bodies must map"),
    ({**south_kingstown(), "recheck_days": -1}, "recheck_days must be"),
    ({**south_kingstown(), "dockets": {"School Committee": "https://clerkshq.com/Pawtucket-ri"}}, "dockets must map"),
    ({**south_kingstown(), "dockets": ["School Committee"]}, "dockets must map"),
])
def test_config_check(settings, message):
    with pytest.raises(SystemExit, match=message):
        opengov.check({"slug": "south-kingstown", "opengov_meetings": settings})


def test_config_with_dockets():
    opengov.check({"slug": "pawtucket", "opengov_meetings": {**south_kingstown(), "dockets": {"School Committee": FOLDER}}})


# ---- The site -------------------------------------------------------------------------------

def test_site_shows_the_portals_meetings(config, data_dir, tmp_path, monkeypatch):
    import shutil

    from conftest import BUILT_AT

    from pipeline import build_site
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    town = copy.deepcopy(config)  # the session's config, shared with other tests
    town["opengov_meetings"] = south_kingstown()
    fetch_opengov_meetings.run(town, FakeOpenGov(), data, now=BUILT_AT)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    shown = {m["id"]: m for m in build_site.load_meetings(data, BUILT_AT.date())["all"]}

    page = (out / "meetings" / shown["opengov-1093108"]["slug"] / "index.html").read_text()
    assert "Minutes on the Open Meetings portal (PDF)" in page and "Agenda on the Open Meetings portal (PDF)" in page
    assert "State's Open Meetings portal<" in page
    about = (out / "about" / "index.html").read_text()
    assert "<strong>School Committee meetings, agendas, and minutes:</strong> the Rhode Island Secretary of State" in about
    board = (out / "meetings" / "boards" / "school-committee" / "index.html").read_text()
    assert "Earlier meetings are on the" in board and "Open Meetings portal" in board
    assert json.loads((data / "meetings" / "opengov_status.json").read_text())["errors"] == []


def test_site_with_every_meeting_from_the_portal(config, data_dir, tmp_path, monkeypatch):
    """A town with no meeting reader of the city's own and no [archive] (Pawtucket, Central
    Falls): the About and Meetings pages name the portal as the source of every meeting."""
    import shutil

    from conftest import BUILT_AT

    from pipeline import build_site
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    town = copy.deepcopy(config)
    town.pop("archive", None)
    town["meetings"] = {k: v for k, v in town["meetings"].items() if k not in build_site.CITY_MEETING_READERS}
    town["opengov_meetings"] = south_kingstown() | {"bodies": {"South Kingstown Town Council": "Town Council",
                                                               "South Kingstown School Committee": "School Committee"}}
    links = build_site.meeting_links(town)
    assert links["opengov_only"] and "Rhode Island Open Meetings portal" not in [s["name"] for s in links["schools"]]
    assert not build_site.meeting_links(config)["opengov_only"]
    fetch_opengov_meetings.run(town, FakeOpenGov(), data, now=BUILT_AT)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)

    about = (out / "about" / "index.html").read_text()
    assert "<strong>Meetings, agendas, and minutes:</strong> the Rhode Island Secretary of State" in about
    assert "Archive Center" not in about and "Town Council, School Committee meetings" not in about
    meetings = (out / "meetings" / "index.html").read_text()
    assert "From the Rhode Island Secretary of State" in meetings
    assert "School board meetings from the <a href=\"https://opengov" not in meetings


# ---- A town read by prefix ------------------------------------------------------------------

DECEMBER = datetime(2026, 12, 13, 7, 0, tzinfo=TZ)


def central_falls() -> dict:
    """[opengov_meetings] as Central Falls's config would have it, read by its prefix."""
    return {"page_url": "https://opengov.sos.ri.gov/OpenMeetingsPublic/OpenMeetingDashboard?subtopmenuId=201",
            "source_name": "Rhode Island Open Meetings portal", "since": "2026-01-01", "prefix": "Central Falls",
            "bodies": {"Central Falls City Council": "City Council", "Central Falls School Board": "School Board"}}


@pytest.fixture
def city(config):
    town = copy.deepcopy(config)
    town["opengov_meetings"] = central_falls()
    return town


# 2026's meetings in the completed fixture, and the upcoming one: the School Board's, two of bodies not in the
# config, and the City Council's.
OTHERS = {1096550: "Central Falls Zoning Board of Review", 1096326: "Central Falls Housing Authority"}
BODIES = {1096219: "Central Falls School Board", **OTHERS}
DATES = {1096550: "2026-12-07", 1096326: "2026-12-02"}


def feeds(client) -> list[str]:
    return [url for url in client.urls if "/RSSFeed/" in url]


def pages(client) -> set[int]:
    return {int(url.rsplit("=", 1)[1]) for url in client.urls if "MeetingID=" in url}


def test_upcoming_items_name_their_body():
    [item] = opengov.parse_feed((FIXTURES / "opengov_town_upcoming.xml").read_text())
    assert item["name"] == "Central Falls City Council" and item["date"] == "2026-12-14"
    assert all("name" not in i for i in opengov.parse_feed((FIXTURES / "opengov_town_completed.xml").read_text()))
    titled = FakeOpenGov.feed([]).replace("<channel><title>Feed</title>", "<channel><title>Feed</title>" + (
        "<item><link>https://opengov.sos.ri.gov/OpenMeetingsPublic/MeetingInformation?MeetingID=1</link>"
        "<title>Pawtucket School Committee - Ad Hoc Subcommittee - 12/14/2026 06:00 PM</title>"
        "<pubDate>Mon, 14 Dec 2026 18:00:00 -0500</pubDate></item>"))
    assert opengov.parse_feed(titled)[0]["name"] == "Pawtucket School Committee - Ad Hoc Subcommittee"


def test_a_feed_item_gives_when_its_notice_was_filed_only_when_asked():
    upcoming = (FIXTURES / "opengov_town_upcoming.xml").read_text()
    [item] = opengov.parse_feed(upcoming, filed=True)
    assert item["filed"] == "2026-12-10T15:54"
    assert "filed" not in opengov.parse_feed(upcoming)[0]
    assert {i.get("filed") for i in opengov.parse_feed(FakeOpenGov.feed([(1, "2026-12-14T18:00")]), filed=True)} == {None}


def test_windows_split_at_new_year():
    from datetime import date
    assert opengov.windows("completed", date(2026, 12, 13)) == [(date(2026, 11, 22), date(2026, 12, 13))]
    assert opengov.windows("cancelled", date(2026, 12, 13)) == [(date(2026, 11, 22), date(2026, 12, 31)),
                                                                 (date(2027, 1, 1), date(2027, 2, 11))]
    assert opengov.windows("completed", date(2027, 1, 5)) == [(date(2026, 12, 15), date(2026, 12, 31)),
                                                               (date(2027, 1, 1), date(2027, 1, 5))]
    assert opengov.feed_url("completed", "Central Falls", (date(2026, 11, 22), date(2026, 12, 13))) == (
        "https://opengov.sos.ri.gov/RSSFeed/Rss?feedType=3&entityID=0&filter1=&filter2=&Keywords="
        "&FromDate=11/22/2026&ToDate=12/13/2026&RefineSearch=&PublicBodies=Central%20Falls")


def test_first_run_reads_the_whole_history_once(city, tmp_path):
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # Three feeds for the town, however many bodies: the completed and cancelled ones whole, this once, a
    # quarter's months and days a request.
    from urllib.parse import parse_qs, urlsplit
    asked = [parse_qs(urlsplit(url).query, keep_blank_values=True) for url in feeds(client)]
    assert [(q["feedType"][0], q["FromDate"][0][:5], q["ToDate"][0][:5]) for q in asked] == [
        ("3", "01/01", "03/31"), ("3", "04/01", "06/30"), ("3", "07/01", "09/30"), ("3", "10/01", "12/31"), ("1", "", ""),
        ("4", "01/01", "03/31"), ("4", "04/01", "06/30"), ("4", "07/01", "09/30"), ("4", "10/01", "12/31")]
    assert status["history"] == {"Central Falls": {"since": "2026-01-01", "read": "2026-12-13", "reconciled": "2026-12-13",
                                                   "bodies": ["Central Falls City Council", "Central Falls School Board"]}}
    # 2026's meetings of the town's bodies; 2025's and 2008's are before since.
    assert set(store) == {"opengov-1096219", "opengov-1096662", "opengov-1096568", "opengov-1097138"}
    assert store["opengov-1096219"]["body"] == "School Board" and store["opengov-1096662"]["body"] == "City Council"
    assert store["opengov-1096219"]["portal_body"] == "Central Falls School Board"
    # Each completed meeting's page read once, to learn its body (and its documents, for the town's own); the
    # upcoming one's feed named its body, and its page is read for its agenda.
    assert sorted(pages(client)) == [1096219, 1096326, 1096550, 1096568, 1096662, 1097138]
    assert client.request_count == len(feeds(client)) + 6 + status["documents_added"]
    assert status["other_bodies"] == {str(k): {"body": v, "date": DATES[k]} for k, v in OTHERS.items()}
    assert status["unread"] == {} and status["moved"] == [] and status["errors"] == []
    assert store["opengov-1096219"]["agendas"] and store["opengov-1096219"]["minutes"]


def test_later_runs_read_a_window_of_weeks(city, tmp_path):
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # Completed for the last three weeks; cancelled to two months ahead, in two windows across New Year.
    from urllib.parse import parse_qs, urlsplit
    asked = [parse_qs(urlsplit(url).query, keep_blank_values=True) for url in feeds(client)]
    assert [(q["feedType"][0], q["FromDate"][0], q["ToDate"][0]) for q in asked] == [
        ("3", "11/22/2026", "12/13/2026"), ("1", "", ""), ("4", "11/22/2026", "12/31/2026"), ("4", "01/01/2027", "02/11/2027")]
    # The other bodies' meetings, and those with minutes, aren't read again; the upcoming one is.
    assert pages(client) == {1097138}
    assert len(store) == 4 and status["other_bodies"] == {str(k): {"body": v, "date": DATES[k]} for k, v in OTHERS.items()}
    assert status["meetings_listed"] == 4 and status["errors"] == []


def test_a_window_drops_other_years(city, tmp_path):
    _, first, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # A year on (its last run the day before), the portal's window of November 22 to December 13 serves 2026's
    # meetings again: another year's.
    a_year_on = datetime(2027, 12, 13, 7, 0, tzinfo=TZ)
    path = tmp_path / "meetings" / "opengov_status.json"
    saved = json.loads(path.read_text())
    saved["history"]["Central Falls"]["read"] = "2027-12-12"
    path.write_text(json.dumps(saved))
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=a_year_on)
    assert all(store[k]["last_seen"] == first[k]["last_seen"] for k in first if k != "opengov-1097138")
    assert pages(client) == set() and status["other_bodies"] == {str(k): {"body": v, "date": DATES[k]} for k, v in OTHERS.items()}


def test_pages_read_to_place_meetings_are_limited(city, tmp_path):
    city["opengov_meetings"]["max_pages_per_run"] = 2
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # The newest two (December 7 and 4) placed; the other three wait.
    assert sorted(status["unread"]) == ["1096219", "1096326", "1096568"]
    # The upcoming meeting's feed named its body: its page is read for its agenda all the same.
    assert status["meetings_waiting"] == 3 and status["waiting_newest"] == "2026-12-03"
    assert "opengov-1096219" not in store and "opengov-1096662" in store
    # They're read on later runs, though no feed lists them again.
    later = datetime(2027, 2, 1, 7, 0, tzinfo=TZ)
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=later)
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=later)
    assert status["unread"] == {} and status["meetings_waiting"] == 0
    assert store["opengov-1096219"]["body"] == "School Board" and "opengov-1096326" not in store


def test_pages_read_for_documents_are_limited_where_set(city, tmp_path):
    status, _, client = run(dict(city), tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    first = pages(client)
    assert status["meetings_waiting"] == 0
    # None besides those read to place meetings: a meeting its feed named (the upcoming one) waits for its page.
    city["opengov_meetings"]["max_page_reads_per_run"] = 0
    tmp = tmp_path / "none"
    tmp.mkdir()
    status, store, client = run(city, tmp, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    unread = [m for m in store.values() if not m.get("page_checked") and m["status"] != "cancelled"]
    assert unread and status["meetings_waiting"] == len(unread) and len(pages(client)) < len(first)


def test_a_cancelled_meeting(city, tmp_path):
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, cancelled=[1096662, 1096326]), now=DECEMBER)
    assert store["opengov-1096662"]["status"] == "cancelled" and "agendas" not in store["opengov-1096662"]
    assert "1096326" in status["other_bodies"]


def test_meetings_past_the_window_are_still_read_for_minutes(city, tmp_path):
    no_minutes = (FIXTURES / "opengov_meeting_amended.html").read_text().replace(
        "South Kingstown School Committee", "Central Falls City Council")
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages={1096662: no_minutes}), now=DECEMBER)
    # Six weeks on, December 4 is out of the window, still without minutes.
    later = datetime(2027, 1, 15, 7, 0, tzinfo=TZ)
    _, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages={1096662: no_minutes}), now=later)
    assert 1096662 in pages(client) and store["opengov-1096662"]["listed"] is True
    # By default, read by prefix, every three days: not the next two.
    for day in (16, 17):
        _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2027, 1, day, 7, 0, tzinfo=TZ))
        assert 1096662 not in pages(client)
    # Read every recheck_every_days, once it's more than a week past.
    city["opengov_meetings"]["recheck_every_days"] = 7
    _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2027, 1, 18, 7, 0, tzinfo=TZ))
    assert 1096662 not in pages(client)
    _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2027, 1, 22, 8, 0, tzinfo=TZ))
    assert 1096662 in pages(client)
    # A town read body by body looks each run, as before.
    assert fetch_opengov_meetings.RECHECK_EVERY_DAYS == 3


def test_a_town_read_body_by_body_moves_to_its_prefix(city, tmp_path):
    """Read body by body, the City Council's feed lists its Finance Committee's meetings as its own (the portal
    matches a name's beginning); read by prefix, each recorded meeting's page is read once, and the committee's
    is moved to its board, or dropped where the town has none."""
    bodies = {**BODIES, 1096568: "Central Falls City Council Finance Committee"}
    by_body = copy.deepcopy(city)
    del by_body["opengov_meetings"]["prefix"]
    _, store, _ = run(by_body, tmp_path, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    assert store["opengov-1096568"]["body"] == "City Council"
    before = set(store)

    with_committee = copy.deepcopy(city)
    with_committee["opengov_meetings"]["bodies"]["Central Falls City Council Finance Committee"] = "Finance Committee"
    status, store, client = run(with_committee, tmp_path, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    assert status["moved"] == [{"id": "opengov-1096568", "from": "City Council", "to": "Finance Committee"}]
    assert store["opengov-1096568"]["body"] == "Finance Committee"
    assert store["opengov-1096568"]["history"][-1]["field"] in ("body", "title")
    assert set(store) == before and all(m["portal_body"] for m in store.values())

    tmp = tmp_path / "dropped"
    run(by_body, tmp, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    status, store, _ = run(city, tmp, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    assert status["moved"] == [{"id": "opengov-1096568", "from": "City Council", "to": None,
                                "portal_body": "Central Falls City Council Finance Committee"}]
    assert set(store) == before - {"opengov-1096568"}
    # Checked once: the next run reads no recorded meeting's page to place it.
    status, _, client = run(city, tmp, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    assert status["moved"] == [] and pages(client) == {1097138}


def test_a_new_since_reads_the_history_again(city, tmp_path):
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    city["opengov_meetings"]["since"] = "2025-01-01"
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert len(feeds(client)) == 9 and status["history"]["Central Falls"]["since"] == "2025-01-01"
    assert "opengov-1082127" in store


@pytest.mark.parametrize("settings, message", [
    ({**central_falls(), "prefix": ""}, "prefix must be"),
    ({**central_falls(), "prefix": ["Central Falls", 3]}, "prefix must be"),
    ({**central_falls(), "prefix": "Pawtucket"}, "begin with no prefix"),
    ({**central_falls(), "max_pages_per_run": 0}, "max_pages_per_run must be"),
])
def test_prefix_config_check(settings, message):
    with pytest.raises(SystemExit, match=message):
        opengov.check({"slug": "central-falls", "opengov_meetings": settings})


def test_prefix_config():
    opengov.check({"slug": "central-falls", "opengov_meetings": central_falls()})
    opengov.check({"slug": "x", "opengov_meetings": {**central_falls(), "prefix": ["Central Falls City", "Central Falls School"]}})


def test_a_gap_in_runs_is_read_across(city, tmp_path):
    from urllib.parse import parse_qs, urlsplit
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2026, 11, 20, 7, 0, tzinfo=TZ))
    # Three weeks without a run that saved: the window starts three weeks before the last one.
    _, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    completed = parse_qs(urlsplit(feeds(client)[0]).query)
    assert (completed["FromDate"][0], completed["ToDate"][0]) == ("10/30/2026", "12/13/2026")
    assert "opengov-1096662" in store and "opengov-1096219" in store


def read_yesterday(tmp_path, day: str) -> None:
    """The town's status as if its prefix's last run, and reconciling, were on `day`."""
    path = tmp_path / "meetings" / "opengov_status.json"
    saved = json.loads(path.read_text())
    saved["history"]["Central Falls"] |= {"read": day, "reconciled": day}
    path.write_text(json.dumps(saved))


JANUARY = datetime(2027, 1, 15, 7, 0, tzinfo=TZ)


def test_a_body_added_has_its_meetings_read(city, tmp_path):
    from urllib.parse import parse_qs, urlsplit
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # A month on: December 2's meeting is past the prefix's window.
    read_yesterday(tmp_path, "2027-01-14")
    city["opengov_meetings"]["bodies"]["Central Falls Housing Authority"] = "Housing Authority"
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=JANUARY)
    # Its own history is read whole, by its name, not its prefix's; its meeting remembered as another body's is
    # now the town's.
    asked = [parse_qs(urlsplit(url).query, keep_blank_values=True) for url in feeds(client)]
    assert [(q["feedType"][0], q["PublicBodies"][0], q["FromDate"][0]) for q in asked][:2] == [
        ("3", "Central Falls Housing Authority", ""), ("4", "Central Falls Housing Authority", "")]
    # The prefix's own window (across New Year, two requests a feed), not its whole history.
    assert all(q["PublicBodies"][0] == "Central Falls" and (q["FromDate"][0] or q["feedType"][0] == "1")
               for q in asked[2:]) and len(asked) == 2 + 5
    assert store["opengov-1096326"]["body"] == "Housing Authority" and "1096326" not in status["other_bodies"]
    assert status["history"]["Central Falls"]["reconciled"] == "2027-01-14"
    # Read once: the next run reads the prefix's window alone.
    _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=JANUARY)
    assert all("Housing" not in url for url in feeds(client))


def test_a_body_added_respelled_isnt_read_again(city, tmp_path):
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    city["opengov_meetings"]["bodies"] = {"central falls city  council": "City Council",
                                          "Central Falls School Board": "School Board"}
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert len(feeds(client)) == 4 and store["opengov-1096662"]["body"] == "City Council"


def test_a_body_the_portal_spells_otherwise_reads_its_prefix_whole(city, tmp_path):
    # The portal's feed matches its own spelling, two spaces and all; its page's name, read, has one.
    bodies = {**BODIES, 1096326: "Central Falls Housing  Authority"}
    run(city, tmp_path, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    read_yesterday(tmp_path, "2027-01-14")
    city["opengov_meetings"]["bodies"]["Central Falls Housing Authority"] = "Housing Authority"
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=bodies), now=JANUARY)
    # Its feeds by name list none of its meetings remembered: the prefix's history is read whole.
    assert len(feeds(client)) == 2 + 9
    assert store["opengov-1096326"]["body"] == "Housing Authority"


def test_a_page_that_cant_be_read_is_tried_again_weekly(city, tmp_path):
    client = lambda: FakeOpenGovTown(bodies=BODIES, pages={1096550: "<html>Error</html>"})  # noqa: E731
    for n in (1, 2, 3):
        status, _, c = run(city, tmp_path, client(), now=DECEMBER)
        assert status["tries"]["1096550"]["n"] == n and any("no public body" in e for e in status["errors"])
    # Not asked each run after three tries, nor lost: a week on, it's read again, and placed once it can be.
    status, _, c = run(city, tmp_path, client(), now=datetime(2026, 12, 19, 7, 0, tzinfo=TZ))
    assert 1096550 not in pages(c) and "1096550" in status["unread"] and status["meetings_waiting"] == 0
    # Its weekly try, still failing, is counted, not said as an error each week.
    status, _, c = run(city, tmp_path, client(), now=datetime(2026, 12, 20, 7, 0, tzinfo=TZ))
    assert 1096550 in pages(c) and status["errors"] == [] and status["pages_failing"] == 1
    status, _, c = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2026, 12, 27, 7, 0, tzinfo=TZ))
    assert 1096550 in pages(c) and status["other_bodies"]["1096550"]["body"] == OTHERS[1096550]
    assert status["tries"] == {}

def test_names_are_compared_as_the_portal_writes_them(city, tmp_path):
    # The config has the name with the portal's two spaces; its page has one, its upcoming item an entity.
    city["opengov_meetings"]["bodies"]["Central Falls Parks &  Recreation Board"] = "Parks and Recreation"
    bodies = {**BODIES, 1096662: "Central Falls Parks & Recreation Board"}
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    assert store["opengov-1096662"]["body"] == "Parks and Recreation"
    assert store["opengov-1096662"]["portal_body"] == "Central Falls Parks &  Recreation Board"
    assert opengov.normalize("Parks &amp;amp; Rec  Board".replace("&amp;amp;", "&amp;")) == "Parks & Rec Board"
    # A body not in the config is named, for the network's report.
    assert status["other_body_names"] == sorted(OTHERS.values()) and "new_other_body_names" not in status


@pytest.mark.parametrize("name, same", [
    ("Central Falls Budget & Finance Subcommittee", "Central Falls Budget and Finance Subcommittee"),
    ("Central Falls Budget &amp; Finance  Subcommittee", "central falls budget AND finance subcommittee"),
    ("Central Falls School District- Board of Trustees", "Central Falls School District - Board of Trustees"),
    ("Central Falls School District -Board of Trustees", "Central Falls School District - Board of Trustees"),
])
def test_one_body_spelled_two_ways(name, same):
    assert opengov.key(name) == opengov.key(same)
    bodies = opengov.Bodies({"prefix": "Central Falls", "bodies": {same: "Board"}})
    assert bodies[name] == "Board" and bodies.portal_name(name) == same


def test_a_hyphenated_word_is_another_name():
    assert opengov.key("Central Falls Sub-Committee") != opengov.key("Central Falls Sub - Committee")
    assert opengov.spelled("Central Falls Sub-Committee") == "Central Falls Sub-Committee"


def test_a_body_spelled_two_ways_is_named_once(city, tmp_path):
    bodies = {**BODIES, 1096550: "Central Falls Planning & Zoning Board",
              1096326: "Central Falls Planning and Zoning  Board"}
    status, _, _ = run(city, tmp_path, FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    assert status["other_body_names"] == ["Central Falls Planning & Zoning Board"]
    city["opengov_meetings"] = every_body()
    status, store, _ = run(city, tmp_path / "every", FakeOpenGovTown(bodies=bodies), now=DECEMBER)
    # Read every body, both are one board.
    assert store["opengov-1096550"]["body"] == store["opengov-1096326"]["body"] == "Planning and Zoning Board"


def test_a_monthly_window_reaches_back_for_meetings_filed_late(city, tmp_path):
    from urllib.parse import parse_qs, urlsplit
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2026, 11, 10, 7, 0, tzinfo=TZ))
    status, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    completed = parse_qs(urlsplit(feeds(client)[0]).query)
    assert completed["FromDate"][0] == "07/13/2026" and status["history"]["Central Falls"]["reconciled"] == "2026-12-13"
    # The next day's is three weeks again.
    _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2026, 12, 14, 7, 0, tzinfo=TZ))
    assert parse_qs(urlsplit(feeds(client)[0]).query)["FromDate"][0] == "11/22/2026"


def test_page_rechecks_are_limited(city, tmp_path):
    no_minutes = (FIXTURES / "opengov_meeting_amended.html").read_text().replace(
        "South Kingstown School Committee", "Central Falls City Council")
    unread_pages = {i: no_minutes for i in (1096662, 1096568, 1097138)}
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages=unread_pages), now=DECEMBER)
    city["opengov_meetings"]["max_rechecks_per_run"] = 2
    city["opengov_meetings"]["recheck_every_days"] = 1
    _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages=unread_pages),
                       now=datetime(2026, 12, 13, 8, 0, tzinfo=TZ))
    # The upcoming meeting first, then the one looked at longest ago.
    assert len(pages(client)) == 2 and 1097138 in pages(client)
    first = pages(client) - {1097138}
    _, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages=unread_pages),
                       now=datetime(2026, 12, 13, 9, 0, tzinfo=TZ))
    # The next run, the other of the two, in turn.
    assert pages(client) - {1097138} == {1096662, 1096568} - first


def test_a_recorded_meeting_whose_page_cant_be_read_is_tried_again_weekly(city, tmp_path):
    by_body = copy.deepcopy(city)
    del by_body["opengov_meetings"]["prefix"]
    run(by_body, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    broken = lambda: FakeOpenGovTown(bodies=BODIES, pages={1096662: "<html>Error</html>"})  # noqa: E731
    for _ in range(3):
        _, store, c = run(city, tmp_path, broken(), now=DECEMBER)
        assert 1096662 in pages(c)
    assert "portal_body" not in store["opengov-1096662"] and store["opengov-1096662"]["body"] == "City Council"
    _, _, c = run(city, tmp_path, broken(), now=DECEMBER)
    assert 1096662 not in pages(c)
    _, store, c = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=datetime(2026, 12, 20, 7, 0, tzinfo=TZ))
    assert store["opengov-1096662"]["portal_body"] == "Central Falls City Council"


def test_a_status_from_before_dates_were_kept(city, tmp_path):
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    path = tmp_path / "meetings" / "opengov_status.json"
    saved = json.loads(path.read_text())
    saved["other_bodies"] = {k: v["body"] for k, v in saved["other_bodies"].items()}
    saved["tries"] = {"1096550": 2}
    path.write_text(json.dumps(saved))
    status, _, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert status["errors"] == [] and not {1096550, 1096326} & pages(client)


def test_a_recorded_meeting_whose_page_names_a_body_outside_the_prefix_is_kept(city, tmp_path):
    by_body = copy.deepcopy(city)
    del by_body["opengov_meetings"]["prefix"]
    run(by_body, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    misread = (FIXTURES / "opengov_meeting_minutes.html").read_text().replace(
        "South Kingstown School Committee", "Meeting Information")
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages={1096662: misread}), now=DECEMBER)
    assert store["opengov-1096662"]["body"] == "City Council" and "portal_body" not in store["opengov-1096662"]
    assert status["moved"] == [] and any("under none of the town's prefixes" in e for e in status["errors"])
    # Tried again on three runs, then kept as recorded, read for its documents again, and listed for a person.
    for _ in range(2):
        status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, pages={1096662: misread}),
                               now=datetime(2026, 12, 21 + _ * 7, 7, 0, tzinfo=TZ))
    assert store["opengov-1096662"]["portal_body"] == "Central Falls City Council"
    assert status["moved"][0]["kept"] and status["moved"][0]["to"] == "City Council"


# ---- Every body under the prefix (every_body) -------------------------------------------------

def every_body() -> dict:
    """[opengov_meetings] as the new-town helper writes it: every body under the town's prefix, none mapped."""
    settings = {k: v for k, v in central_falls().items() if k != "bodies"}
    return {**settings, "every_body": True}


def test_every_body_under_the_prefix_is_read_without_a_mapping(city, tmp_path):
    city["opengov_meetings"] = every_body()
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # The bodies left out when a town maps its own are read too, each shown without the town's name.
    boards = {m["portal_body"]: m["body"] for m in store.values()}
    assert boards == {"Central Falls City Council": "City Council", "Central Falls School Board": "School Board",
                      "Central Falls Zoning Board of Review": "Zoning Board of Review",
                      "Central Falls Housing Authority": "Housing Authority"}
    assert status["other_bodies"] == {} and not status["other_body_names"] and status["errors"] == []
    assert status["history"]["Central Falls"]["bodies"] == ["*every body*"]


def test_a_body_given_its_own_board_keeps_it(city, tmp_path):
    city["opengov_meetings"] = {**every_body(), "bodies": {"Central Falls School Board": "School Committee"}}
    _, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert store["opengov-1096219"]["body"] == "School Committee"
    assert store["opengov-1096550"]["body"] == "Zoning Board of Review"


def test_turning_every_body_on_reads_the_history_again(city, tmp_path):
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    city["opengov_meetings"] = {**city["opengov_meetings"], "every_body": True}
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert len(feeds(client)) == 9 and {"opengov-1096550", "opengov-1096326"} <= set(store)


@pytest.mark.parametrize("name, board", [
    ("Bristol Town Council", "Town Council"),
    ("Newport School Committee - Finance Advisory", "School Committee - Finance Advisory"),
    ("Bristol Warren Regional School District School Committee",
     "Bristol Warren Regional School District School Committee"),
    ("Newport County Convention Bureau", "Newport County Convention Bureau"),
    ("Warren", "Warren"),
    ("Bristol  Harbor Commission", "Harbor Commission"),
])
def test_board_names(name, board):
    assert opengov.board_name(name, ["Bristol", "Newport", "Warren"]) == board


def test_a_prefix_is_a_whole_word():
    bodies = opengov.Bodies({"prefix": "Newport", "every_body": True})
    assert "Newport City Council" in bodies and "Newport-Area Task Force" in bodies
    assert "Newportville Library Board" not in bodies and "Middletown Town Council" not in bodies


@pytest.mark.parametrize("settings, message", [
    ({**every_body(), "every_body": "yes"}, "every_body must be true or false"),
    ({k: v for k, v in every_body().items() if k != "prefix"}, "needs prefix"),
    ({**every_body(), "since": ""}, "needs since"),
])
def test_every_body_config_check(settings, message):
    with pytest.raises(SystemExit, match=message):
        opengov.check({"slug": "central-falls", "opengov_meetings": settings})


def test_every_body_config():
    opengov.check({"slug": "central-falls", "opengov_meetings": every_body()})


def test_a_towns_own_joint_committee_is_shown_without_its_name():
    assert opengov.board_name("Bristol Joint Finance Committee", ["Bristol"]) == "Joint Finance Committee"


# ---- Bodies left out on purpose ([opengov_meetings.ignore]) ------------------------------------

ZONING = "Central Falls Zoning Board of Review"


def test_an_ignored_body_isnt_read(city, tmp_path):
    city["opengov_meetings"] = {**every_body(), "ignore": {ZONING: "Hears appeals in closed session"}}
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert "opengov-1096550" not in store and "opengov-1096326" in store
    # Remembered, not read again, and not named for the network's report.
    assert status["other_bodies"] == {"1096550": {"body": ZONING, "date": "2026-12-07"}}
    assert status["other_body_names"] == [] and status["history"]["Central Falls"]["ignore"] == [ZONING]


def test_an_ignored_body_isnt_named_where_bodies_are_mapped(city, tmp_path):
    city["opengov_meetings"]["ignore"] = {"Central Falls Zoning Board  of Review": "Hears appeals"}
    status, store, _ = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    assert status["other_body_names"] == ["Central Falls Housing Authority"]


def test_a_body_no_longer_ignored_has_its_history_read(city, tmp_path):
    city["opengov_meetings"] = {**every_body(), "ignore": {ZONING: "Hears appeals in closed session"}}
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    read_yesterday(tmp_path, "2027-01-14")
    del city["opengov_meetings"]["ignore"]
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=JANUARY)
    assert [url.rsplit("=", 1)[1] for url in feeds(client)][:2] == ["Central%20Falls%20Zoning%20Board%20of%20Review"] * 2
    assert len(feeds(client)) == 2 + 5
    assert store["opengov-1096550"]["body"] == "Zoning Board of Review" and status["other_bodies"] == {}
    assert "ignore" not in status["history"]["Central Falls"]


def test_a_recorded_meeting_of_a_body_ignored_since_is_kept_and_read_no_more(city, tmp_path):
    city["opengov_meetings"] = every_body()
    run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    city["opengov_meetings"]["ignore"] = {"Central Falls City Council": "Read from the city's own site"}
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES), now=DECEMBER)
    # The upcoming meeting is kept as it was, still listed, and its page isn't read.
    assert store["opengov-1097138"]["listed"] is True and 1097138 not in pages(client)
    assert {"opengov-1096662", "opengov-1097138"} <= set(store)
    # What its feeds say still counts: called off, it's cancelled.
    status, store, client = run(city, tmp_path, FakeOpenGovTown(bodies=BODIES, cancelled=[1096662]), now=DECEMBER)
    assert store["opengov-1096662"]["status"] == "cancelled" and not pages(client)


@pytest.mark.parametrize("settings, message", [
    ({**central_falls(), "ignore": ["Central Falls Zoning Board of Review"]}, "ignore must map"),
    ({**central_falls(), "ignore": {ZONING: ""}}, "ignore must map"),
    ({**{k: v for k, v in central_falls().items() if k != "prefix"}, "ignore": {ZONING: "x"}}, "needs prefix"),
    ({**central_falls(), "ignore": {"central falls city council": "x"}}, "in both bodies and ignore"),
    ({**central_falls(), "ignore": {"Pawtucket City Council": "x"}}, "begin with no prefix"),
])
def test_ignore_config_check(settings, message):
    with pytest.raises(SystemExit, match=message):
        opengov.check({"slug": "central-falls", "opengov_meetings": settings})


def test_ignore_config():
    opengov.check({"slug": "central-falls", "opengov_meetings": {**every_body(), "ignore": {ZONING: "x"}}})
