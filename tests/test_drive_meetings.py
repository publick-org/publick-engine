"""School Committee agendas and minutes from the school district's Google Drive."""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeDrive, FakeResponse

from pipeline import fetch_drive_meetings, meeting_sources
from pipeline.config import load_config
from pipeline.fetch_drive_meetings import find_date, list_folder, parse_name, start_time
from pipeline.files import save_json
from pipeline.http import FetchError

NOW = datetime(2026, 9, 27, 7, 0, tzinfo=ZoneInfo("America/New_York"))
SHORT = load_config("gloucester")["drive_meetings"]["abbreviations"]


@pytest.mark.parametrize("name, date, variant, revised, special", [
    ("SC Agenda 9_9_26.pdf", "2026-09-09", "", False, False),
    ("SC Agenda 8_12_26", "2026-08-12", "", False, False),
    ("SC Agenda 10_08_25.pdf", "2025-10-08", "", False, False),
    ("SC Agenda REVISED Agenda 6_10_26.pdf", "2026-06-10", "", True, False),
    ("Special SC Agenda 7_20_26", "2026-07-20", "", False, True),
    ("SC Agenda Online 3_9_26.pdf", "2026-03-09", "", False, False),
    ("SC Governance Workshop Agenda 4_8_26.pdf", "2026-04-08", "Governance Workshop", False, False),
    ("B&F Subcommittee Agenda 9_16_26.pdf", "2026-09-16", "", False, False),
    ("B & F Minutes 11_12_25 .pdf", "2025-11-12", "", False, False),
    ("Program Agenda  10_16_25.pdf", "2025-10-16", "", False, False),
    ("Revised Personnel Agenda (Food Service Workers) 3_23_26.pdf", "2026-03-23", "Food Service Workers", True, False),
    ("Amended SC Minutes 6_24_20.pdf", "2020-06-24", "", True, False),
])
def test_file_names(name, date, variant, revised, special):
    info = parse_name(name, SHORT)
    assert (info["date"], info["variant"], info["revised"], info["special"]) == (date, variant, revised, special)
    assert not info["left_out"]


def test_a_file_naming_its_board_again_joins_the_boards_scheduled_meeting(tmp_path):
    """Gloucester's "School Committee: School Committee" agenda of 2026-09-23 made a second meeting beside the
    one from the district's schedule: a variant that only names the board again isn't one."""
    config = load_config("gloucester")
    settings = config["drive_meetings"]
    del settings["schedule_url"]
    save_json(tmp_path / "meetings" / "meetings.json", {"schedule-school-committee-2026-09-23": {
        "id": "schedule-school-committee-2026-09-23", "source": "drive", "date": "2026-09-23", "body": "School Committee",
        "title": "School Committee", "variant": "", "slug": "2026-09-23-school-committee",
        "first_seen": "2026-09-01T08:00:00-04:00"}})
    drive = MadeUpDrive({
        settings["agendas_folder"]: [("sca", "School Committee Agendas", True)],
        settings["minutes_folder"]: [],
        "sca": [("again", "School Committee Agenda 9_23_26.pdf"), ("ws", "SC Governance Workshop Agenda 9_23_26.pdf")],
    })
    fetch_drive_meetings.run(config, drive, tmp_path, now=NOW)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    assert [a["id"] for a in store["schedule-school-committee-2026-09-23"]["agendas"]] == ["again"]
    # A variant that says which meeting it is is still a meeting of its own.
    assert sorted(m["title"] for m in store.values()) == ["School Committee", "School Committee: Governance Workshop"]
    assert fetch_drive_meetings.own_variant("Gloucester School Committee", "School Committee", "Gloucester") == ""
    assert fetch_drive_meetings.own_variant("Governance Workshop", "School Committee", "Gloucester") == "Governance Workshop"


def test_names_without_a_date_or_left_out():
    assert parse_name("B & F Agenda 6_17_2.pdf", SHORT) is None
    assert parse_name("SC Agenda 13_40_26.pdf", SHORT) is None
    assert parse_name("ES SC Minutes 10_28_20.pdf", SHORT)["left_out"]
    assert parse_name("Joint CC & SC Minutes 9_15_20.pdf", SHORT)["left_out"]


def test_real_folder_page():
    entries = list_folder(FakeDrive().get("https://drive.google.com/embeddedfolderview?id=1uDibz6g_fSFrl7MwqyU_bt__Sb2C_iPB").text)
    assert [e["name"] for e in entries] == [
        "Ad Hoc Communications Subcommittee Minutes", "Building & Finance Subcommittee Minutes",
        "Personnel Subcommittee Minutes", "Program Subcommittee Minutes", "School Committee Minutes"]
    assert all(e["folder"] for e in entries)


def test_a_page_that_isnt_a_folders_raises():
    """A sign-in or consent page answered 200, or a page Google has changed, isn't an empty folder."""
    with pytest.raises(FetchError, match="not a Drive folder's page"):
        list_folder("<html><body>Sign in to continue to Google Drive</body></html>", "https://drive.google.com/x")
    assert list_folder(FakeDrive.EMPTY_FOLDER.decode()) == []


def test_a_configured_folder_that_lists_nothing_after_listing_some_fails_the_step(tmp_path, capsys):
    """A folder the config names that lists nothing, where it listed entries on the last run (unshared, emptied, or
    its markup changed), fails the step every run until it lists entries again, rather than leaving its boards unread
    with no error; the other folders are read as ever."""
    config = load_config("gloucester")
    settings = config["drive_meetings"]
    del settings["schedule_url"]
    folders = {settings["agendas_folder"]: [("sca", "School Committee Agendas", True)],
               settings["minutes_folder"]: [("scm", "School Committee Minutes", True)],
               "sca": [("orig", "SC Agenda 10_14_26.pdf")], "scm": [("m", "SC Minutes 9_9_26.pdf")]}
    status = fetch_drive_meetings.run(config, MadeUpDrive(folders), tmp_path, now=NOW)
    assert status["folders_listed"] == {settings["agendas_folder"]: 1, settings["minutes_folder"]: 1}
    assert status["folders_unread"] == {} and fetch_drive_meetings.checks(config, status) == 0
    folders["sca"].append(("new", "SC Agenda 10_20_26.pdf"))
    emptied = {**folders, settings["minutes_folder"]: []}
    for _ in range(2):
        status = fetch_drive_meetings.run(config, MadeUpDrive(emptied), tmp_path, now=NOW)
        assert list(status["folders_unread"]) == [settings["minutes_folder"]]
        assert status["folders_listed"][settings["minutes_folder"]] == 1
        assert fetch_drive_meetings.checks(config, status) == 1
        assert "lists nothing, where it listed 1 entries" in capsys.readouterr().out
    # The agendas' folder is read all the same.
    assert status["documents_added"] == 0 and any(
        d["original_filename"] == "SC Agenda 10_20_26.pdf" for m in json.loads(
            (tmp_path / "meetings" / "meetings.json").read_text()).values() for d in m.get("agendas", []))
    # A folder whose page isn't a folder's (a sign-in page answered 200) is reported the same way.
    class SignIn(MadeUpDrive):
        def get(self, url):
            if url.endswith(settings["minutes_folder"]):
                return FakeResponse(b"<html><body>Sign in</body></html>")
            return super().get(url)
    status = fetch_drive_meetings.run(config, SignIn(folders), tmp_path, now=NOW)
    assert "not a Drive folder's page" in status["folders_unread"][settings["minutes_folder"]]
    assert fetch_drive_meetings.checks(config, status) == 1
    # A folder inside one the config names (one a town may keep private) is warned of, and the rest is read.
    class SubfolderSignIn(MadeUpDrive):
        def get(self, url):
            if url.endswith("=scm"):
                return FakeResponse(b"<html><body>Sign in</body></html>")
            return super().get(url)
    status = fetch_drive_meetings.run(config, SubfolderSignIn(folders), tmp_path / "subfolder", now=NOW)
    assert status["folders_unread"] == {} and fetch_drive_meetings.checks(config, status) == 0
    assert "not a Drive folder's page" in status["errors"][0] and status["documents_added"] == 2
    # A folder that has never listed anything is only empty.
    status = fetch_drive_meetings.run(config, MadeUpDrive(emptied), tmp_path / "fresh", now=NOW)
    assert status["folders_listed"][settings["minutes_folder"]] == 0 and status["folders_unread"] == {}


def test_collects_documents_from_the_saved_folders(tmp_path):
    config = load_config("gloucester")
    status = fetch_drive_meetings.run(config, FakeDrive(), tmp_path, now=NOW)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    got = sorted((m["date"], m["body"], len(m.get("agendas", [])), len(m.get("minutes", []))) for m in store.values())
    assert got == [
        ("2026-08-12", "School Committee", 1, 1),
        ("2026-08-26", "School Committee", 1, 1),
        ("2026-09-09", "School Committee", 1, 1),
        ("2026-09-16", "School Committee Building & Finance Subcommittee", 1, 0),
        # From the district's schedule, up to 45 days ahead; documents attach when posted.
        ("2026-09-23", "School Committee", 0, 0),
        ("2026-10-07", "School Committee Building & Finance Subcommittee", 0, 0),
        ("2026-10-14", "School Committee", 0, 0),
        ("2026-10-28", "School Committee", 0, 0),
        ("2026-11-04", "School Committee", 0, 0),
        ("2026-11-09", "School Committee Building & Finance Subcommittee", 0, 0),
    ]
    assert status["scheduled_meetings_added"] == 8
    assert status["unreadable_names"] == ["B & F Agenda 6_17_2.pdf"]
    meeting = next(m for m in store.values() if m["date"] == "2026-09-09")
    assert meeting["id"] == "schedule-school-committee-2026-09-09" and meeting["source"] == "drive"
    minutes = meeting["minutes"][0]
    assert minutes["original_filename"] == "SC Minutes 9_9_26.pdf"
    assert minutes["source_url"] == f"https://drive.google.com/file/d/{minutes['id']}/view"
    assert (tmp_path / "meetings" / "minutes" / minutes["file"]).exists()

    # A second run adds nothing and doesn't warn again about the same file name.
    again = fetch_drive_meetings.run(config, FakeDrive(), tmp_path, now=NOW)
    assert again["documents_added"] == 0 and again["new_unreadable_names"] == []


def entry(file_id: str, name: str, folder: bool = False) -> str:
    kind = "drive/folders" if folder else "file/d"
    return (f'<div class="flip-entry" id="entry-{file_id}" tabindex="0" role="link"><div class="flip-entry-info">'
            f'<a href="https://drive.google.com/{kind}/{file_id}" target="_blank"><div class="flip-entry-title">{name}</div>'
            f'</a></div><div class="flip-entry-last-modified"><div>Sep 15</div></div></div>')


class MadeUpDrive(FakeDrive):
    """Folders written by the test, in the markup Drive serves."""
    def __init__(self, folders: dict):
        super().__init__()
        self.folders = folders

    def get(self, url):
        if "embeddedfolderview?id=" in url:
            self.urls.append(url)
            entries = self.folders.get(url.rsplit("=", 1)[1], [])
            return FakeResponse(f'<div class="flip-entries">{"".join(entry(*e) for e in entries)}</div>'.encode())
        return super().get(url)


def test_versions_variants_and_calendar_meetings(tmp_path):
    config = load_config("gloucester")
    settings = config["drive_meetings"]
    del settings["schedule_url"]
    save_json(tmp_path / "meetings" / "meetings.json", {"12999": {
        "id": "12999", "date": "2026-10-14", "body": "School Committee", "title": "School Committee Meeting",
        "slug": "2026-10-14-school-committee", "first_seen": "2026-10-01T08:00:00-04:00"}})
    drive = MadeUpDrive({
        settings["agendas_folder"]: [("sca", "School Committee Agendas", True), ("pa", "Personnel Subcommittee Agendas", True),
                                     ("xa", "Superintendent Search Agendas", True)],
        settings["minutes_folder"]: [("scm", "School Committee Minutes", True)],
        "sca": [("rev", "SC Agenda REVISED 10_14_26.pdf"), ("orig", "SC Agenda 10_14_26.pdf"),
                ("ws", "SC Governance Workshop Agenda 10_14_26.pdf"), ("old", "SC Agenda 6_10_26.pdf"),
                ("y", "2026-2027 School Year", True), ("y0", "2024-2025 School Year", True),
                ("y1", "2023-2024 School Year", True)],
        "y": [("in-year", "Special SC Agenda 10_20_26.pdf")],
        # The newest school year before since's is read for files from since on; it holds none, so no older one is.
        "y0": [("too-old", "SC Agenda 10_9_24.pdf"), ("odd", "SC Agenda 6_17_2.pdf")],
        "y1": [("older", "SC Agenda 10_9_26.pdf")],
        "pa": [("food", "Personnel Agenda (Food Service Workers) 10_5_26.pdf"),
               ("bus", "Personnel Agenda (Transportation Workers) 10_5_26.pdf")],
        "xa": [("other", "Search Agenda 10_1_26.pdf")],
        "scm": [("es", "ES SC Minutes 10_14_26.pdf")],
    })
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())

    # Attached to the meeting on the city calendar, original first and the revision last.
    calendar = store["12999"]
    assert [a["id"] for a in calendar["agendas"]] == ["orig", "rev"]
    assert calendar["history"][0]["field"] == "agenda"
    titles = sorted(m["title"] for m in store.values() if m["id"] != "12999")
    assert titles == ["School Committee", "School Committee Personnel Subcommittee: Food Service Workers",
                      "School Committee Personnel Subcommittee: Transportation Workers", "School Committee: Governance Workshop"]
    special = next(m for m in store.values() if m["date"] == "2026-10-20")
    assert special["special"] and special["title"] == "School Committee"
    assert status["left_out"] == ["ES SC Minutes 10_14_26.pdf"]
    # Files before `since`, in older school-year folders, and in folders not listed in the config are skipped, and an
    # older year's folder isn't reported.
    assert not any(u.endswith(("=old", "=too-old", "=other", "=y1")) for u in drive.urls)
    assert any(u.endswith("=y0") for u in drive.urls) and "SC Agenda 6_17_2.pdf" not in status["unreadable_names"]
    assert status["documents_added"] == 6


def test_site_shows_school_committee_documents(site_dir):
    pages = {p.parent.name: p.read_text() for p in (site_dir / "meetings").glob("2026-09-09-school-committee*/index.html")}
    page = pages["2026-09-09-school-committee"]
    assert "Minutes on the School Committee&#39;s Google Drive (PDF)" in page
    assert "Agenda on the School Committee&#39;s Google Drive (PDF)" in page
    assert "Gloucester Public Schools posted the agenda as a scanned image." in page
    assert "Gloucester Public Schools website<" in page and "isn't on the City of Gloucester calendar" in page
    credit = page[page.index('<p class="credit-line"'):]
    credit = credit[:credit.index("</p>")]
    assert "</a> posted by Gloucester Public Schools" in credit and "the city's" not in credit
    assert "Not listed on the city calendar" not in page
    about = (site_dir / "about" / "index.html").read_text()
    assert "School Committee agendas and minutes:" in about
    board = (site_dir / "meetings" / "boards" / "school-committee" / "index.html").read_text()
    assert "Gloucester Public Schools website" in board


def test_calendar_takes_over_a_meeting_first_recorded_from_drive(tmp_path):
    from fakes import FIXTURES, FakeCityClient

    from pipeline import civicplus, fetch_meetings
    config = load_config("gloucester")
    feed = (FIXTURES / "civicplus_calendar.xml").read_text().replace("6:00 PM Human Rights Commission", "6:00 PM School Committee")
    event = next(e for e in civicplus.parse_calendar_feed(feed.encode(), config["meetings"]["base_url"])
                 if e["body"] == "School Committee")
    settings = config["drive_meetings"]
    del settings["schedule_url"]
    drive = MadeUpDrive({settings["agendas_folder"]: [("sca", "School Committee Agendas", True)],
                         "sca": [("early", f"SC Agenda {int(event['date'][5:7])}_{int(event['date'][8:])}_26.pdf")]})
    fetch_drive_meetings.run(config, drive, tmp_path, now=NOW)
    first = next(iter(json.loads((tmp_path / "meetings" / "meetings.json").read_text()).values()))
    assert first["source"] == "drive"

    fetch_meetings.run(config, FakeCityClient(feed=feed.encode()), tmp_path, now=NOW)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    same_day = [m for m in store.values() if m["date"] == event["date"] and m["body"] == "School Committee"]
    assert len(same_day) == 1
    meeting = same_day[0]
    assert meeting["id"] == event["id"] and meeting["slug"] == first["slug"]
    assert "source" not in meeting and meeting["agendas"][0]["id"] == "early"
    assert meeting["start_time"] == "18:00"
    assert not any(h["field"] in ("title", "start_time") for h in meeting.get("history", []))


def test_schedule_page():
    from fakes import FIXTURES

    from pipeline.fetch_drive_meetings import parse_schedule
    dates = parse_schedule((FIXTURES / "drive" / "schedule.html").read_text())
    school = [d for name, d in dates if name == "School Committee"]
    finance = [d for name, d in dates if name == "Building and Finance Subcommittee"]
    # "September 9t h and 2 3rd , 202 6" as the page writes it.
    assert school[:4] == ["2026-09-09", "2026-09-23", "2026-10-14", "2026-10-28"]
    assert school[-1] == "2027-06-23" and len(school) == 19
    # "February 3rd, 4 th, 10th, 2027".
    assert ["2027-02-03", "2027-02-04", "2027-02-10"] == [d for d in finance if d.startswith("2027-02")]
    assert len(finance) == 12


def test_schedule_changes(tmp_path):
    from pipeline.fetch_drive_meetings import update_schedule
    settings = load_config("gloucester")["drive_meetings"]
    page = "<p>School Committee - October 14th and 28th, 2026</p><p>Gloucester Public Schools | 2 Blackburn Drive</p>"
    store = {}
    today = NOW.date()
    assert update_schedule(store, page, settings, today, "t1") == 2
    assert update_schedule(store, page, settings, today, "t2") == 0
    # Each only dates its meeting until its documents come (pipeline/identity.py, rule 5).
    assert all(m["from_schedule"] for m in store.values())
    # October 28 moves to October 29: the old date is marked as no longer listed, not deleted.
    moved = page.replace("28th", "29th")
    assert update_schedule(store, moved, settings, today, "t3") == 1
    old = store["schedule-school-committee-2026-10-28"]
    assert old["listed"] is False and old["history"][-1] == {"at": "t3", "field": "listed", "old": True, "new": False}
    assert store["schedule-school-committee-2026-10-29"]["listed"] is True
    # Back on the schedule: listed again.
    update_schedule(store, page, settings, today, "t4")
    assert old["listed"] is True
    # Dates past schedule_days_ahead aren't added yet.
    assert update_schedule({}, "<p>School Committee - March 10th, 2027 |</p>", settings, today, "t5") == 0


def test_site_lists_upcoming_school_committee_meetings(site_dir):
    upcoming = (site_dir / "meetings" / "index.html").read_text()
    assert "/meetings/2026-10-14-school-committee/" in upcoming
    page = (site_dir / "meetings" / "2026-10-14-school-committee" / "index.html").read_text()
    assert "No agenda posted yet." in page
    assert "Gloucester Public Schools website<" in page[page.index('<h2 id="about">'):]


# Lewiston's School Committee: a folder a school year, and in it a folder a meeting.
LEWISTON = {
    "source_name": "Lewiston Public Schools",
    "posted_on": "the School Committee's Google Drive",
    "page_url": "https://www.lewistonpublicschools.org/en-US/school-committee-bc9f3846",
    "meetings_folder": "0ByV5LOTYl0ObfnowOTlLRDZpankyc1hZcnF0TUV4U3hnTEljNGdvNDE3Z2p0b0VSS2lfekE",
    "resource_key": "0-kGE8IAFzu2Zp_mSIJG0OQg",
    "body": "School Committee",
    "since": "2026-08-01",
}
NOW_OCTOBER = datetime(2026, 10, 6, 7, 0, tzinfo=ZoneInfo("America/New_York"))


@pytest.mark.parametrize("name, day", [
    ("04 10-5-26", "2026-10-05"),
    ("01 8-24-2026", "2026-08-24"),
    ("01 September 8, 2025", "2025-09-08"),
    ("02 September 22, 2025 (Dingley Bldg)", "2025-09-22"),
    ("21 CANCELED MEETING 3/23/26", "2026-03-23"),
    ("03b 7-29-26 Minutes SD.pdf", "2026-07-29"),
    # With dots, as other readers' dates are (pipeline/dates.py).
    ("06 LHS School Committee Minutes 9.21.26.pdf", "2026-09-21"),
    ("10a BDA.pdf", None),
])
def test_dates_in_folder_and_file_names(name, day):
    assert find_date(name) == day


def test_time_from_the_agenda():
    assert start_time("1. Call meeting to order on or about 5:30 pm until approximately 8:30.") == "17:30"
    assert start_time("The meeting was called to order at 6 p.m. by the chair.") == "18:00"
    assert start_time("in order to approve 3 items") is None


def test_a_folder_for_each_meeting(tmp_path):
    config = load_config("gloucester")
    config["drive_meetings"] = LEWISTON
    drive = FakeDrive()
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    assert any("resourcekey=0-kGE8IAFzu2Zp_mSIJG0OQg" in url for url in drive.urls)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    school = {m["date"]: m for m in store.values() if m["body"] == "School Committee"}
    # A meeting folder each from August 24 on; August 3 and 17 are known from their minutes alone.
    assert sorted(school) == ["2026-08-03", "2026-08-17", "2026-08-24", "2026-09-14", "2026-09-21", "2026-10-05"]
    assert "agendas" not in school["2026-08-03"]
    # Each meeting's agenda, never a personnel item's cover; the amended agenda where that's all there is.
    assert [d["original_filename"] for d in school["2026-08-24"]["agendas"]] == ["00 8-24-26 Agenda.pdf"]
    assert [d["original_filename"] for d in school["2026-10-05"]["agendas"]] == ["00 10-5-26 Amended Agenda.pdf"]
    # Minutes by their own date, from a later meeting's packet; earlier ones (before since) left out.
    assert [d["original_filename"] for d in school["2026-08-24"]["minutes"]] == ["03b 8-24-26 Minutes.pdf"]
    assert [d["original_filename"] for d in school["2026-09-21"]["minutes"]] == ["03a 9-21-26 Minutes.pdf"]
    assert "minutes" not in school["2026-10-05"]
    assert all(m["source"] == "drive" and m["status"] == "scheduled" for m in school.values())
    assert status["errors"] == [] and status["unreadable_names"] == []
    # Minutes of meetings before since (in the 9-14 packet) are not meetings of their own.
    assert not any(m["date"] < "2026-08-01" for m in school.values())
    again = fetch_drive_meetings.run(config, FakeDrive(), tmp_path, now=NOW_OCTOBER)
    assert again["documents_added"] == 0 and again["meetings_created"] == 0


def test_cancelled_meetings_notices_and_copies(tmp_path):
    """A CANCELED folder cancels the day's meeting; a NOTICE folder isn't a meeting; the same minutes
    in two packets are attached once, and not again on the next run."""
    def entry(fid, name, folder=False):
        kind = "drive/folders" if folder else "file/d"
        return (f'<div class="flip-entry" id="entry-{fid}"><div class="flip-entry-info">'
                f'<a href="https://drive.google.com/{kind}/{fid}"><div class="flip-entry-title">{name}</div></a></div></div>')
    pages = {
        "root": [entry("year", "2025-2026 School Committee", True), entry("old", "2014-15 School Committee Meetings", True)],
        "year": [entry("m1", "20 March 23, 2026", True), entry("m2", "21 CANCELED MEETING 3/23/26", True),
                 entry("m3", "30 May 4, 2026 NOTICE", True), entry("m4", "31 May 11, 2026", True),
                 entry("m5", "32 May 18, 2026", True)],
        "m1": [entry("a1", "00 3-23-26 Agenda.pdf")],
        "m2": [entry("n1", "00 3-23-26 CANCELED MEETING NOTICE.pdf")],
        "m3": [entry("n2", "00 5-4-26 Notice Retreat.pdf")],
        "m4": [entry("a4", "00 5-11-26 Agenda.pdf"), entry("x4", "03a 3-23-26 Minutes.pdf"),
               entry("e4", "03c 5-11-26 ES Minutes.pdf")],
        "m5": [entry("a5", "00 5-18-26 Agenda.pdf"), entry("y5", "03a 5-11-26 Minutes.pdf"),
               entry("z5", "03b 3-23-26 Minutes.pdf")],
    }

    class Folders(FakeDrive):
        def get(self, url):
            if "embeddedfolderview?id=" in url:
                fid = url.split("id=", 1)[1].split("&", 1)[0]
                return FakeResponse(('<html><body><div class="flip-entries">' + "".join(pages.get(fid, []))
                                     + "</div></body></html>").encode())
            return super().get(url)

    config = load_config("gloucester")
    config["drive_meetings"] = {**LEWISTON, "meetings_folder": "root", "resource_key": None, "since": "2026-03-01"}
    status = fetch_drive_meetings.run(config, Folders(), tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    school = {m["date"]: m for m in store.values() if m["body"] == "School Committee"}
    assert sorted(school) == ["2026-03-23", "2026-05-11", "2026-05-18"]
    assert school["2026-03-23"]["status"] == "cancelled"
    assert [d["original_filename"] for d in school["2026-03-23"]["minutes"]] == ["03b 3-23-26 Minutes.pdf"]
    assert [d["original_filename"] for d in school["2026-05-11"]["minutes"]] == ["03a 5-11-26 Minutes.pdf"]
    assert status["left_out"] == ["03c 5-11-26 ES Minutes.pdf", "30 May 4, 2026 NOTICE"]
    again = fetch_drive_meetings.run(config, Folders(), tmp_path, now=NOW_OCTOBER)
    assert again["documents_added"] == 0


def test_a_folder_for_each_board(tmp_path):
    """A board's own folders, its agendas and minutes loose or in folders by kind and year: each file's kind
    from its name, dated by its name. Of the folders their names date before since, the newest are read, and
    older ones only while those before held a file from since on, up to OLDER_READ dates of them."""
    drive = MadeUpDrive({
        "finance": [("fmin", "Meeting Minutes", True), ("fpast", "Past Agendas", True),
                    ("f3", "Finance Committee Agenda_10.30.26.pdf")],
        "fmin": [("f1", "Finance Committee Minutes_9.4.26.pdf")],
        "fpast": [("f2", "Finance Committee Agenda_9.4.26.pdf"), ("old", "2025", True), ("sy", "2025-26", True),
                  ("met", "Meeting 9.8.25", True), ("y24", "2024", True), ("y23", "2023", True)],
        # A file put in an earlier year's folder is read, and so is the folder before it ...
        "old": [("f0", "Finance Committee Agenda 9.9.26.pdf")],
        "met": [("f8", "Finance Committee Agenda 9.10.26.pdf")],
        # ... but no more than OLDER_READ dates of them: the folders older than those aren't opened.
        "y24": [("f7", "Finance Committee Agenda 9.9.24.pdf")],
        "y23": [("f6", "Finance Committee Agenda 9.9.26.pdf")],
        "sy": [("f4", "Finance Committee Agenda incl Approval of Minutes 8.7.26.pdf"), ("deep", "October", True)],
        "deep": [("dd", "Too Deep", True)],
        "policy": [("ppast", "Past Agendas", True), ("p2", "Policy Committee Meeting - December 8, 2026.pdf")],
        "ppast": [("p1", "09.08.26 Policy COMMITTEE MEETING AGENDA.pdf"), ("p0", "SB Policy Committee AGENDA August 2026.pdf"),
                  ("p9", "Policy Committee Slides 10.5.26.pdf")],
        "grounds": [("g3", "Buildings & Grounds Agenda 9.3.26.pdf")],
        "gmin": [("g1", "Buildings__Grounds_Committee_meeting_minutes_09-03-2026.docx.pdf"),
                 ("g2", "Buildings & Grounds Executive Session Minutes 10-1-2026.pdf")],
    })
    config = load_config("gloucester")
    config["drive_meetings"] = {
        "source_name": "South Portland School Department", "posted_on": "the committees' Google Drive folders",
        "since": "2026-08-01",
        # Finance's folder twice: its files are attached once.
        "body_folders": {"Finance Committee": "finance", "Policy Committee": ["policy", "finance"],
                         "Buildings & Grounds Committee": ["grounds", "gmin"]}}
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    docs = sorted((m["body"], m["date"], kind, d["original_filename"]) for m in store.values()
                  for kind in ("agendas", "minutes") for d in m.get(kind, []))
    assert docs == [
        ("Buildings & Grounds Committee", "2026-09-03", "agendas", "Buildings & Grounds Agenda 9.3.26.pdf"),
        ("Buildings & Grounds Committee", "2026-09-03", "minutes", "Buildings__Grounds_Committee_meeting_minutes_09-03-2026.docx.pdf"),
        ("Finance Committee", "2026-08-07", "agendas", "Finance Committee Agenda incl Approval of Minutes 8.7.26.pdf"),
        ("Finance Committee", "2026-09-04", "agendas", "Finance Committee Agenda_9.4.26.pdf"),
        ("Finance Committee", "2026-09-04", "minutes", "Finance Committee Minutes_9.4.26.pdf"),
        ("Finance Committee", "2026-09-09", "agendas", "Finance Committee Agenda 9.9.26.pdf"),
        ("Finance Committee", "2026-09-10", "agendas", "Finance Committee Agenda 9.10.26.pdf"),
        ("Finance Committee", "2026-10-30", "agendas", "Finance Committee Agenda_10.30.26.pdf"),
        ("Policy Committee", "2026-09-08", "agendas", "09.08.26 Policy COMMITTEE MEETING AGENDA.pdf")]
    assert all(m["source_url"].startswith("https://drive.google.com/drive/folders/") for m in store.values())
    opened = [url.rsplit("=", 1)[1] for url in drive.urls if "embeddedfolderview" in url]
    assert "met" in opened and "y24" not in opened and "y23" not in opened
    # A file that says neither agenda nor minutes is left out and listed, as is an executive session's and a
    # folder too deep to read; one with no day in its name is listed as unreadable.
    assert status["left_out"] == ["Buildings & Grounds Executive Session Minutes 10-1-2026.pdf",
                                  "Policy Committee Meeting - December 8, 2026.pdf", "Policy Committee Slides 10.5.26.pdf",
                                  "Too Deep (a folder too deep to read)"]
    assert status["unreadable_names"] == ["SB Policy Committee AGENDA August 2026.pdf"]
    again = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    assert again["documents_added"] == 0 and again["meetings_created"] == 0


def test_an_agendas_and_a_minutes_folder_of_years(tmp_path):
    """Londonderry School District's School Board (SAU 12), as listed 2026-12-14: an agendas folder and a minutes
    folder, each a folder per calendar year ("2026 Agendas"), each year's files named date first. Read with
    body_folders, the board's two folders: the years from since on are opened, and the year before."""
    drive = MadeUpDrive({
        "agendas": [("a24", "2024 Agendas", True), ("a25", "2025 Agendas", True), ("a26", "2026 Agendas", True),
                    ("a27", "2027 Agendas", True)],
        "minutes": [("m25", "2025 Minutes", True), ("m26", "2026 Minutes", True)],
        "a25": [("x1", "12-16-2025 School Board Agenda.pdf")],
        "m25": [("x2", "12-16-2025 Minutes.pdf")],
        "a26": [("a1", "10-06-2026 School Board Agenda.pdf"), ("a2", "9-15-2026 School Board Agenda.pdf"),
                ("a3", "2-17-2026 Non-Public Meeting.pdf"), ("a4", "12-3-2026 School Board Agenda.pdf")],
        "a24": [("x0", "12-17-2024 School Board Agenda.pdf")],
        # A year's folder can hold a file of another year, misnamed or misfiled: its own date is read.
        "m26": [("m1", "10-06-2026 Minutes.pdf"), ("m2", "9-15-2026 Minutes.pdf"), ("m3", "2-17-2025 Minutes.pdf")],
    })
    config = load_config("gloucester")
    config["drive_meetings"] = {
        "source_name": "Londonderry School District", "posted_on": "the district's Google Drive folders",
        "since": "2026-07-01", "body_folders": {"School Board": ["agendas", "minutes"]}}
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=datetime(2026, 12, 14, 7, 0, tzinfo=ZoneInfo("America/New_York")))
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    docs = sorted((m["body"], m["date"], kind, d["original_filename"]) for m in store.values()
                  for kind in ("agendas", "minutes") for d in m.get(kind, []))
    assert docs == [
        ("School Board", "2026-09-15", "agendas", "9-15-2026 School Board Agenda.pdf"),
        ("School Board", "2026-09-15", "minutes", "9-15-2026 Minutes.pdf"),
        ("School Board", "2026-10-06", "agendas", "10-06-2026 School Board Agenda.pdf"),
        ("School Board", "2026-10-06", "minutes", "10-06-2026 Minutes.pdf"),
        ("School Board", "2026-12-03", "agendas", "12-3-2026 School Board Agenda.pdf")]
    # Of the years before since's, only the latest is opened, to see it holds nothing from since on.
    opened = [url.rsplit("=", 1)[1] for url in drive.urls if "embeddedfolderview" in url]
    assert sorted(opened) == ["a25", "a26", "a27", "agendas", "m25", "m26", "minutes"]
    assert status["left_out"] == ["2-17-2026 Non-Public Meeting.pdf"]


def test_a_board_folder_holding_only_an_earlier_years_folder(tmp_path):
    """A board's folder whose only folder is named for the year before since's, holding a file from since on:
    its file is read, by its own date. Without page_url, the About page links the board's folder."""
    drive = MadeUpDrive({
        "board": [("y25", "2025", True)],
        "y25": [("new", "Finance Committee Agenda 1-12-2026.pdf"), ("gone", "Finance Committee Agenda 12-8-2025.pdf")],
    })
    config = load_config("gloucester")
    config["drive_meetings"] = {
        "source_name": "Example School Department", "posted_on": "the committee's Google Drive folder",
        "since": "2026-01-01", "body_folders": {"Finance Committee": "board"}}
    meeting_sources.check(config)
    fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    assert [(m["date"], [d["original_filename"] for d in m["agendas"]]) for m in store.values()] == [
        ("2026-01-12", ["Finance Committee Agenda 1-12-2026.pdf"])]
    assert store[next(iter(store))]["source_url"] == "https://drive.google.com/drive/folders/board"
    posted = meeting_sources.posted_by(config)
    assert {"name": "Example School Department", "url": "https://drive.google.com/drive/folders/board"} in posted
    assert any(s["url"] == "https://drive.google.com/drive/folders/board" for s in meeting_sources.minutes_sources(config))


def test_site_built_for_a_table_read_by_board_without_page_url(data_dir, tmp_path, monkeypatch):
    """A [drive_meetings] table with body_folders and no page_url builds: the About page links the first board's
    folder (MeetingSource.page()) as the boards' Google Drive, not as a website it isn't."""
    import shutil

    from conftest import BUILT_AT

    from pipeline import build_site
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    town = load_config("gloucester")
    town["drive_meetings"] = {
        "source_name": "Example School Department", "posted_on": "the committees' Google Drive folders",
        "since": "2026-01-01", "body_folders": {"Finance Committee": "board", "Policy Committee": ["policy"]}}
    meeting_sources.check(town)
    drive = MadeUpDrive({"board": [("new", "Finance Committee Agenda 9-14-2026.pdf")]})
    fetch_drive_meetings.run(town, drive, data, now=BUILT_AT)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=BUILT_AT)
    about = (out / "about" / "index.html").read_text()
    assert ("<strong>Finance Committee, Policy Committee agendas and minutes:</strong> Example School Department, "
            'from its public folders on <a href="https://drive.google.com/drive/folders/board" class="external"') in about
    assert "School Committee website" not in about


def test_page_url_is_needed_unless_read_by_board():
    """Only a table read by board (body_folders) or a folder a meeting (meetings_folder) may leave out page_url; the
    others stop as the config is loaded."""
    config = load_config("gloucester")
    del config["drive_meetings"]["page_url"]
    with pytest.raises(SystemExit, match="needs page_url"):
        meeting_sources.check(config)
    config["drive_meetings"] = {"source_name": "Example", "since": "2026-01-01", "body_folders": {"Board": ["a", "b"]}}
    meeting_sources.check(config)
    # A table read by board that names no board's folder would be read as the committees' folders, partway through
    # the run: it stops as the config is loaded, page_url or not.
    for empty in ({}, {"Board": []}, {"Board": [""]}, "abc"):
        config["drive_meetings"]["body_folders"] = empty
        for page in ({}, {"page_url": "https://example.org/"}):
            with pytest.raises(SystemExit, match="body_folders names each board's folder"):
                meeting_sources.check({**config, "drive_meetings": {**config["drive_meetings"], **page}})
    config["drive_meetings"]["body_folders"] = {"Board": ["a", "b"]}
    assert "https://drive.google.com/drive/folders/a" in [s["url"] for s in meeting_sources.posted_by(config)]


def test_old_folders_of_one_date_are_read_together_and_only_their_new_files_taken(tmp_path):
    """"2025 Agendas" and "2025 Minutes" name the same year: both are read, whichever Drive lists first. From
    folders named before since only the files from since on are taken; their older, undated or left-out files
    aren't reported, and nothing older than OLDER_READ dates of folders is opened."""
    drive = MadeUpDrive({
        "board": [("a25", "2025 Agendas", True), ("m25", "2025 Minutes", True), ("y24", "2024", True),
                  ("y23", "2023", True), ("y22", "2022", True)],
        "a25": [("old", "Agenda 12-8-2025.pdf"), ("undated", "B & F Agenda 6_17_2.pdf"), ("slides", "Slides.pdf")],
        "m25": [("new", "Minutes 1-12-2026.pdf"), ("deep", "October", True)],
        "y24": [("y24f", "Minutes 2-2-2026.pdf")],
        "y23": [("y23f", "Minutes 2-9-2026.pdf")],
    })
    config = load_config("gloucester")
    config["drive_meetings"] = {"source_name": "Example", "posted_on": "the board's folder", "since": "2026-01-01",
                                "body_folders": {"Board": "board"}}
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    assert sorted(d["original_filename"] for m in store.values() for d in m.get("minutes", [])) == [
        "Minutes 1-12-2026.pdf", "Minutes 2-2-2026.pdf"]
    assert status["left_out"] == [] and status["unreadable_names"] == []
    opened = [url.rsplit("=", 1)[1] for url in drive.urls if "embeddedfolderview" in url]
    assert "y23" not in opened and "y22" not in opened


def test_a_folder_for_each_meeting_needs_neither_page_url_nor_posted_on(tmp_path):
    """A city's own board read from a folder a meeting (school = false, as Boston's Conservation Commission): without
    page_url the meetings' folder is linked as who posts them, and without posted_on its documents say they were
    posted on the board's Google Drive. Nothing stops partway through the run."""
    config = load_config("gloucester")
    table = {k: v for k, v in LEWISTON.items() if k not in ("page_url", "posted_on")}
    config["drive_meetings"] = {**table, "school": False}
    meeting_sources.check(config)
    folder = f"https://drive.google.com/drive/folders/{LEWISTON['meetings_folder']}?resourcekey={LEWISTON['resource_key']}"
    assert folder in [s["url"] for s in meeting_sources.posted_by(config)]
    status = fetch_drive_meetings.run(config, FakeDrive(), tmp_path, now=NOW_OCTOBER)
    assert status["errors"] == []
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    docs = [d for m in store.values() for kind in ("agendas", "minutes") for d in m.get(kind, [])]
    assert docs and {d["posted_on"] for d in docs} == {"the School Committee's Google Drive"}
    # Each meeting links the meetings' folder.
    assert {m["source_url"] for m in store.values()} == {folder}
    # A table that names it keeps its own.
    assert fetch_drive_meetings.posted_on(LEWISTON) == "the School Committee's Google Drive"
    assert fetch_drive_meetings.posted_on({"source_name": "Example", "body_folders": {}}) == "Google Drive"
    # Only a folder a meeting names one board for every document.
    assert fetch_drive_meetings.posted_on({"body": "School Committee", "body_folders": {"A": "a"}}) == "Google Drive"


@pytest.mark.parametrize("table, message", [
    ({"since": "2026-01-01", "body_folders": {"Board": "a"}}, "needs source_name"),
    ({"source_name": "Example", "body_folders": {"Board": "a"}}, "needs since"),
    # An unquoted date in TOML is a date, not the text every reader compares.
    ({"source_name": "Example", "since": date(2026, 1, 1), "body_folders": {"Board": "a"}}, "a quoted date"),
    ({"source_name": "Example", "since": "2026-01-01", "meetings_folder": "root"}, "meetings_folder needs body"),
    ({"source_name": "Example", "since": "2026-01-01", "page_url": "https://example.org/", "agendas_folder": "a",
      "minutes_folder": "m"}, "it has no bodies"),
    ({"source_name": "Example", "since": "2026-01-01", "page_url": "https://example.org/", "minutes_folder": "m",
      "bodies": {"A": "A"}}, "it has no agendas_folder"),
    ({"source_name": "Example", "since": "2026-01-01", "page_url": "https://example.org/"},
     "needs meetings_folder .with body., body_folders, or agendas_folder"),
])
def test_a_drive_table_missing_what_its_layout_reads_stops_as_the_config_is_loaded(table, message):
    config = load_config("gloucester")
    config["drive_meetings"] = table
    with pytest.raises(SystemExit, match=message):
        meeting_sources.check(config)


def test_the_towns_drive_tables_still_load():
    """Gloucester's (committees' folders), Lewiston's (a folder a meeting) and a table read by board."""
    meeting_sources.check(load_config("gloucester"))
    config = load_config("gloucester")
    for table in (LEWISTON, {"source_name": "Example", "since": "2026-01-01", "body_folders": {"Board": ["a", "b"]}}):
        config["drive_meetings"] = table
        meeting_sources.check(config)


@pytest.mark.parametrize("rule, month, day", [
    ("second Tuesday", (2026, 8), "2026-08-11"),
    ("Second tuesday", (2026, 9), "2026-09-08"),
    ("first Monday", (2026, 6), "2026-06-01"),
    ("fourth Thursday", (2026, 10), "2026-10-22"),
    ("last Thursday", (2026, 10), "2026-10-29"),
    ("last Monday", (2026, 2), "2026-02-23"),
    ("every Tuesday", (2026, 8), None),
    ("fifth Tuesday", (2026, 8), None),
    (None, (2026, 8), None),
])
def test_a_boards_regular_day_of_the_month(rule, month, day):
    assert fetch_drive_meetings.regular_day(rule, *month) == day


def test_a_file_named_by_its_month_alone_is_dated_by_its_boards_regular_day(tmp_path):
    """South Portland's Policy Committee, as listed 2026-12-15: "SB Policy Committee MINUTES August 2026.pdf". With
    meets, each is dated by its board's regular day that month, listed as so dated, and an agenda and minutes of
    one month join one meeting, as does one of a month whose dated files name another day (a meeting moved off its
    regular day); a month before since is left out, in a folder named before since too. Without
    meets, or for another board, it stays unreadable."""
    drive = MadeUpDrive({
        "policy": [("y25", "2025", True), ("pa", "SB Policy Committee AGENDA August 2026.pdf"),
                   ("pm", "SB Policy Committee MINUTES August 2026.pdf"), ("pj", "_SB Policy Committee AGENDA june 2026.pdf"),
                   ("pd", "Policy Committee Agenda 12-8-2026.pdf"), ("pold", "SB Policy Committee MINUTES May 2026.pdf"),
                   ("po", "Policy Committee Agenda 10-5-2026.pdf"), ("pom", "SB Policy Committee MINUTES October 2026.pdf")],
        "y25": [("pf", "SB Policy Committee MINUTES February 2026.pdf"), ("pn", "SB Policy Committee MINUTES November 2025.pdf")],
        "finance": [("fa", "Finance Committee AGENDA August 2026.pdf")],
        "workshop": [("pw", "SB Policy Committee Workshop AGENDA September 2026.pdf")],
    })
    config = load_config("gloucester")
    config["drive_meetings"] = {
        "source_name": "Example School Department", "posted_on": "the committees' Google Drive folders",
        "since": "2026-06-01", "body_folders": {"Policy Committee": ["policy", "workshop"], "Finance Committee": "finance"},
        "meets": {"Policy Committee": "second Tuesday"}}
    meeting_sources.check(config)
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=datetime(2026, 12, 15, 7, 0, tzinfo=ZoneInfo("America/New_York")))
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    docs = sorted((m["body"], m["date"], kind, d["original_filename"]) for m in store.values()
                  for kind in ("agendas", "minutes") for d in m.get(kind, []))
    assert docs == [
        ("Policy Committee", "2026-06-09", "agendas", "_SB Policy Committee AGENDA june 2026.pdf"),
        ("Policy Committee", "2026-08-11", "agendas", "SB Policy Committee AGENDA August 2026.pdf"),
        ("Policy Committee", "2026-08-11", "minutes", "SB Policy Committee MINUTES August 2026.pdf"),
        ("Policy Committee", "2026-10-05", "agendas", "Policy Committee Agenda 10-5-2026.pdf"),
        ("Policy Committee", "2026-10-05", "minutes", "SB Policy Committee MINUTES October 2026.pdf"),
        ("Policy Committee", "2026-12-08", "agendas", "Policy Committee Agenda 12-8-2026.pdf")]
    assert len({m["id"] for m in store.values() if m["date"] == "2026-08-11"}) == 1
    assert status["dated_by_schedule"] == ["SB Policy Committee AGENDA August 2026.pdf",
                                           "SB Policy Committee MINUTES August 2026.pdf",
                                           "SB Policy Committee MINUTES October 2026.pdf",
                                           "_SB Policy Committee AGENDA june 2026.pdf"]
    # A workshop's month alone doesn't date it.
    assert status["unreadable_names"] == ["Finance Committee AGENDA August 2026.pdf",
                                          "SB Policy Committee Workshop AGENDA September 2026.pdf"]
    # A second run lists none as newly dated.
    again = fetch_drive_meetings.run(config, MadeUpDrive(drive.folders), tmp_path,
                                     now=datetime(2026, 12, 15, 7, 0, tzinfo=ZoneInfo("America/New_York")))
    assert again["documents_added"] == 0 and again["dated_by_schedule"] == []

    del config["drive_meetings"]["meets"]
    status = fetch_drive_meetings.run(config, MadeUpDrive(drive.folders), tmp_path / "plain",
                                      now=datetime(2026, 12, 15, 7, 0, tzinfo=ZoneInfo("America/New_York")))
    assert status["dated_by_schedule"] == []
    assert "SB Policy Committee MINUTES August 2026.pdf" in status["unreadable_names"]


@pytest.mark.parametrize("table, message", [
    ({"body_folders": {"Board": "a"}, "meets": {"Board": "every Tuesday"}}, "meets gives a board"),
    ({"body_folders": {"Board": "a"}, "meets": {"Other": "second Tuesday"}}, "meets gives a board"),
    ({"body_folders": {"Board": "a"}, "meets": "second Tuesday"}, "meets gives a board"),
    ({"meetings_folder": "root", "body": "Board", "meets": {"Board": "second Tuesday"}}, "meets is read only"),
])
def test_meets_is_checked_as_the_config_is_loaded(table, message):
    config = load_config("gloucester")
    config["drive_meetings"] = {"source_name": "Example", "since": "2026-01-01", **table}
    with pytest.raises(SystemExit, match=message):
        meeting_sources.check(config)


def test_a_committee_folders_earlier_school_year_holding_a_new_file(tmp_path):
    """A committee's folder whose school-year folder named before since's holds a file from since on (filed in
    last year's folder): it's read, by its own date, and older years only while the newer held one."""
    config = load_config("gloucester")
    settings = config["drive_meetings"]
    del settings["schedule_url"]
    drive = MadeUpDrive({
        settings["agendas_folder"]: [("sca", "School Committee Agendas", True)],
        "sca": [("y0", "2025-2026 School Year", True), ("y1", "2024-2025 School Year", True),
                ("y2", "2023-2024 School Year", True), ("y3", "2022-2023 School Year", True)],
        "y0": [("a", "SC Agenda 9_9_26.pdf"), ("b", "SC Agenda 6_10_26.pdf")],
        "y1": [("c", "SC Agenda 9_23_26.pdf")],
        "y2": [("d", "SC Agenda 10_7_26.pdf")],
        "y3": [("e", "SC Agenda 10_21_26.pdf")],
    })
    # since is 2026-06-28: "2025-2026" is read as before; "2024-2025" is the newest year before it.
    fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    names = sorted(d["original_filename"] for m in store.values() for d in m.get("agendas", []))
    assert names == ["SC Agenda 10_7_26.pdf", "SC Agenda 9_23_26.pdf", "SC Agenda 9_9_26.pdf"]
    opened = [url.rsplit("=", 1)[1] for url in drive.urls if "embeddedfolderview" in url]
    assert "y3" not in opened


def test_a_meetings_folder_year_named_before_since_holding_new_meetings(tmp_path):
    """A folder-a-meeting layout whose meetings from since on are in a year's folder named before since's year:
    they're read, only those from since on, and its folders before since or without a date aren't reported; older
    years only while the newer held one, at most OLDER_READ of them."""
    config = load_config("gloucester")
    config["drive_meetings"] = {"source_name": "Example", "since": "2026-01-01", "meetings_folder": "root",
                                "body": "Conservation Commission"}
    drive = MadeUpDrive({
        "root": [("y25", "2025", True), ("y24", "2024", True), ("y23", "2023", True)],
        "y25": [("m1", "01 January 7, 2026", True), ("m0", "40 December 10, 2025", True), ("x", "Misc", True)],
        "m1": [("a1", "Agenda January 7, 2026.pdf")],
        "m0": [("a0", "Agenda December 10, 2025.pdf")],
        "y24": [("m2", "03 January 21, 2026", True)],
        "m2": [("a2", "Agenda January 21, 2026.pdf")],
        "y23": [("m3", "04 February 4, 2026", True)],
    })
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    assert sorted(m["date"] for m in store.values()) == ["2026-01-07", "2026-01-21"]
    assert sorted(d["original_filename"] for m in store.values() for d in m.get("agendas", [])) == [
        "Agenda January 21, 2026.pdf", "Agenda January 7, 2026.pdf"]
    opened = [url.rsplit("=", 1)[1] for url in drive.urls if "embeddedfolderview" in url]
    assert "y23" not in opened and "m0" not in opened
    assert status["unreadable_names"] == [] and status["left_out"] == []


def test_an_older_meetings_year_is_read_only_while_the_newer_held_a_meeting(tmp_path):
    """"2025" holds no meeting from since on, so "2024" isn't opened, though it holds one; an old year's folder
    that can't be listed holds nothing and doesn't stop the run."""
    config = load_config("gloucester")
    config["drive_meetings"] = {"source_name": "Example", "since": "2026-01-01", "meetings_folder": "root",
                                "body": "Conservation Commission"}
    drive = MadeUpDrive({
        "root": [("y26", "2026", True), ("y25", "2025", True), ("y24", "2024", True)],
        "y26": [("m1", "01 January 7, 2026", True)],
        "y25": [("m0", "40 December 10, 2025", True)],
        "y24": [("m2", "03 January 21, 2026", True)],
    })
    fetch_drive_meetings.run(config, drive, tmp_path, now=NOW_OCTOBER)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    assert [m["date"] for m in store.values()] == ["2026-01-07"]
    opened = [url.rsplit("=", 1)[1] for url in drive.urls if "embeddedfolderview" in url]
    assert "y25" in opened and "y24" not in opened

    class Unshared(MadeUpDrive):
        def get(self, url):
            if url.endswith("=y25"):
                raise FetchError("y25: HTTP 404")
            return super().get(url)
    status = fetch_drive_meetings.run(config, Unshared(drive.folders), tmp_path / "unshared", now=NOW_OCTOBER)
    assert status["errors"] == [] and status["documents_added"] == 0


def test_documents_go_with_the_meeting_that_took_place(tmp_path):
    """Of a board's meetings on a file's day, the one still on its listing and not called off takes its agenda and
    minutes, wherever it is in the store."""
    config = load_config("gloucester")
    settings = config["drive_meetings"]
    del settings["schedule_url"]

    def meeting(meeting_id, **fields):
        return {"id": meeting_id, "date": "2026-09-23", "body": "School Committee", "title": "School Committee",
                "variant": "", "slug": f"2026-09-23-{meeting_id}", "first_seen": "2026-09-01T08:00:00-04:00",
                "status": "scheduled", "listed": True, **fields}

    save_json(tmp_path / "meetings" / "meetings.json", {
        "cancelled": meeting("cancelled", status="cancelled"), "removed": meeting("removed", listed=False),
        "doubtful": meeting("doubtful", correction={"doubtful": True}), "held": meeting("held")})
    drive = MadeUpDrive({
        settings["agendas_folder"]: [("sca", "School Committee Agendas", True)],
        settings["minutes_folder"]: [("scm", "School Committee Minutes", True)],
        "sca": [("agenda", "SC Agenda 9_23_26.pdf")],
        "scm": [("minutes", "SC Minutes 9_23_26.pdf")],
    })
    status = fetch_drive_meetings.run(config, drive, tmp_path, now=NOW)
    store = json.loads((tmp_path / "meetings" / "meetings.json").read_text())
    assert [d["id"] for d in store["held"]["minutes"]] == ["minutes"]
    assert [d["id"] for d in store["held"]["agendas"]] == ["agenda"]
    assert not any(store[m].get(f) for m in ("cancelled", "removed", "doubtful") for f in ("agendas", "minutes"))
    assert status["ambiguous_documents"] == []


def test_a_file_two_held_meetings_could_go_with_is_reported():
    store = {m: {"id": m, "date": "2026-09-23", "body": "School Committee", "variant": "", "status": "scheduled"}
             for m in ("first", "second")}
    ambiguous = []
    found = fetch_drive_meetings.document_meeting(store, "School Committee", "2026-09-23", "", "SC Minutes 9_23_26.pdf",
                                                  ambiguous)
    assert found["id"] == "first"
    assert len(ambiguous) == 1 and "first" in ambiguous[0] and "second" in ambiguous[0]
    # One meeting that day is simply its.
    del store["second"]
    assert fetch_drive_meetings.document_meeting(store, "School Committee", "2026-09-23", "", "x", ambiguous)["id"] == "first"
    assert len(ambiguous) == 1
    # A listing says "rescheduled" of the meeting on its new day too: that one isn't passed over for a cancelled one.
    moved = {"cancelled": {**store["first"], "id": "cancelled", "status": "cancelled"},
             "moved": {**store["first"], "id": "moved", "status": "rescheduled"}}
    assert fetch_drive_meetings.document_meeting(moved, "School Committee", "2026-09-23", "", "x", ambiguous)["id"] == "moved"
    assert len(ambiguous) == 1
