"""A town's agendas and minutes from its GovOffice website (pipeline/govoffice.py, pipeline/fetch_govoffice_meetings.py),
from six towns' sites as they were on 2026-12-15 (tests/fixtures/govoffice/<town>/: each homepage with its menu,
scripts and styles cut; each other page its <main> alone, which is all the reader reads of it): Alna's (Maine:
section pages listing items, "2026 Agendas" and "Selectboard Meeting minutes"), Searsport's (Maine: a year's page of
every board's files), Bridgewater's (Vermont: each board's page under "Meeting Agendas" and "Meeting Minutes"),
Charlotte's (Vermont: each year's minutes in the site's document manager, and a calendar of meetings), Bethel's
(Connecticut: a hub of boards' pages, each linking its year pages, listings of meetings with their files; only the
Board of Selectmen's are saved) and Barre's (Massachusetts: boards' own pages and a calendar, with no dated files).
index.json maps each address read to its saved page."""

import copy
import json
from datetime import date, datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import archive_listing, fetch_govoffice_meetings, govoffice, new_town
from pipeline.http import FetchError
from pipeline.meeting_store import load_store

NOW = datetime(2026, 12, 15, 7, 0, tzinfo=TZ)
SAVED = FIXTURES / "govoffice"
SITES = {"alna": "https://alna.maine.gov", "searsport": "https://searsport.maine.gov",
         "bridgewater": "https://www.bridgewater.vt.gov", "charlotte": "https://www.charlottevt.org",
         "bethel": "https://www.bethel-ct.gov", "barre": "http://www.townofbarre.com"}
# The towns whose every page read is saved.
WHOLE = ("alna", "searsport", "bridgewater", "charlotte")


# Where a site's address leads, as it did when saved.
REDIRECTS = {"https://www.charlottevt.org": "https://charlottevt.org/", "https://www.bethel-ct.gov": "https://bethel-ct.gov/",
             "http://www.townofbarre.com": "https://www.townofbarre.com/"}


class FakeGovOffice:
    """A town's saved pages by address; a file it links (/uploads/) is a PDF; any other address is a 404."""

    def __init__(self, town: str, pages: dict | None = None):
        self.town = town
        # Addresses as the reader writes them (govoffice.address()).
        self.index = {govoffice.address(u, u): f for u, f in json.loads((SAVED / town / "index.json").read_text()).items()}
        self.pages = pages or {}
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls, self.request_count = [], 0

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if url in self.pages:
            response = FakeResponse(self.pages[url].encode())
        elif url in self.index:
            response = FakeResponse((SAVED / self.town / self.index[url]).read_bytes())
        elif "/uploads/" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        else:
            raise FetchError(f"{url}: HTTP 404", 404)
        response.url, response.status_code = REDIRECTS.get(url, url), 200
        return response


def home(town: str) -> str:
    index = json.loads((SAVED / town / "index.json").read_text())
    return (SAVED / town / index[SITES[town]]).read_text()


def settings(town: str, **more) -> dict:
    return {"site_url": SITES[town], "source_name": f"Town of {town.title()}", "since": "2025-01-01", **more}


def run(config, town: str, tmp_path, client=None, **more):
    config = copy.deepcopy(config)
    config["govoffice_meetings"] = settings(town, **more)
    # The town's own name, as its config gives it (its initial leads some boards' initials: Charlotte's "CCC").
    config["town"] = {**config.get("town", {}), "name": town.capitalize()}
    client = client or FakeGovOffice(town)
    status = fetch_govoffice_meetings.run(config, client, tmp_path, now=NOW)
    return status, load_store(tmp_path), client


# ---- The site's pages ----------------------------------------------------------------------------

@pytest.mark.parametrize("town", SITES)
def test_each_site_is_known_by_its_marks(town):
    assert govoffice.is_govoffice(home(town))
    assert not govoffice.is_govoffice("<html><body>Powered by CivicPlus</body></html>")


def test_a_pages_kind_and_board_come_from_its_menu():
    pages = {p["name"]: (p["board"], p["kind"]) for p in
             govoffice.document_pages(govoffice.menu(home("alna"), SITES["alna"]), "2025-01-01")}
    assert pages["Planning Board minutes"] == ("Planning Board", "minutes")
    assert pages["Selectboard meeting agendas & ZOOM links"] == ("Selectboard", "agenda")
    # Named for what it holds alone: the board is the entry's above it.
    assert pages["Past meeting minutes/videos"] == ("Select Board", "minutes")


def test_a_board_named_under_its_kind():
    # Bridgewater's "Meeting Agendas" and "Meeting Minutes" list each board's page by the board's name alone.
    pages = govoffice.document_pages(govoffice.menu(home("bridgewater"), SITES["bridgewater"]), "2025-01-01")
    found = {(p["board"], p["kind"]) for p in pages}
    assert {("Selectboard", "agenda"), ("Selectboard", "minutes"), ("Planning Commission", "agenda"),
            ("Planning Commission", "minutes"), ("Board of Civil Authority", "agenda")} <= found


def test_a_years_archive_before_since_isnt_read():
    pages = govoffice.document_pages(govoffice.menu(home("charlotte"), REDIRECTS[SITES["charlotte"]]), "2025-01-01")
    names = {p["name"] for p in pages}
    assert "PC 2025 Meeting Minutes" in names and "2026 PC Meeting Minutes" in names
    assert not names & {"PC 2024 Meeting Minutes", "PC 2019 Meeting Minutes"}
    # An abbreviation is shown as the entry above names it, where one does.
    assert {p["board"] for p in pages if p["name"] == "2026 PC Meeting Minutes"} == {"Planning Commission"}


@pytest.mark.parametrize("name, board", [
    ("Planning Board minutes", "Planning Board"), ("Board of Civil Authority", "Board of Civil Authority"),
    ("Selectboard meeting agendas & ZOOM links", "Selectboard"), ("Minutes of the Planning Board", "Planning Board"),
    ("Appeals Board Agendas and Current Applications", "Appeals Board"), ("2026 Agendas", ""),
    ("Budget Advisory Meeting Video's", "Budget Advisory"), ("Board of Lister's/Assessors", "Board of Lister's Assessors"),
])
def test_board_names(name, board):
    assert govoffice.board_name(name) == board


@pytest.mark.parametrize("name, follows", [
    ("2026 Agendas", True), ("Selectboard Meeting minutes", True), ("2024 Agendas", False),
    ("Crooker 2026 Blasting Permit", False), ("Selectboard Video Links to Meetings", False),
])
def test_which_items_are_read(name, follows):
    assert govoffice.follows(name, "2025-01-01") is follows


@pytest.mark.parametrize("label, url, kind, found", [
    ("October 22, 2026", "https://x.gov/vertical/sites/%7BA%7D/uploads/SB_Minutes_10-22-2026.pdf", "minutes",
     {"date": "2026-10-22", "kind": "minutes", "special": False}),
    ("July 14, 2026 Special Meeting Minutes.pdf", "https://x.gov/uploads/a.pdf", None,
     {"date": "2026-07-14", "kind": "minutes", "special": True}),
    ("8/17/2026 Agenda", "https://x.gov/uploads/a.pdf", "minutes", {"date": "2026-08-17", "kind": "agenda", "special": False}),
    ("Apr_01_25 Min.pdf", "https://x.gov/uploads/Apr_01_25_Min.pdf", None, {"date": "2025-04-01", "kind": "minutes", "special": False}),
    ("02 03 2026 SB Meeting Transcript", "https://x.gov/uploads/t.pdf", None, None),
    ("CCC Meeting Minutes - April 2025", "https://x.gov/uploads/m.pdf", "minutes", None),
    ("Town Plan", "https://x.gov/uploads/plan.pdf", "minutes", None),
])
def test_what_a_file_is(label, url, kind, found):
    result = govoffice.document(label, url, kind, date(2026, 12, 15))
    assert (result and {k: v for k, v in result.items() if k != "cancelled"}) == found


def test_a_document_manager_folder():
    listing = {"folderId": 3963, "folderName": "PC 2026 Meeting Minutes", "dmfolders": [{"folderId": 4000, "folderName": "Drafts"}],
               "dmfiles": [{"fileId": 8662, "fileName": "PC April 16, 2026 minutes.pdf", "FileTitle": None}]}
    url = "https://charlottevt.org/admin/dm/Public/GetFolderById/?folderid=3963&sec={0A20}"
    files, folders = govoffice.folder(listing, url)
    assert files == [{"url": "https://charlottevt.org/uploads/dm/8662/PC_April_16_2026_minutes.pdf",
                      "label": "PC April 16, 2026 minutes.pdf",
                      "file": "PC April 16, 2026 minutes.pdf"}]
    assert folders == [{"url": "https://charlottevt.org/admin/dm/Public/GetFolderById/?folderid=4000&sec={0A20}",
                        "name": "Drafts"}]


# ---- A run -----------------------------------------------------------------------------------------

def test_a_run_reads_every_boards_pages_and_saves_their_documents(config, tmp_path):
    status, store, client = run(config, "alna", tmp_path)
    boards = {govoffice.compact(m["body"]) for m in store.values()}
    assert {"selectboard", "planningboard", "appealsboard"} <= boards
    # An item that isn't a page of agendas or minutes ("Crooker 2026 Blasting Permit") isn't read, nor a board.
    assert not any("Crooker" in b for b in boards)
    assert all(m["date"] >= "2025-01-01" and m["source"] == "govoffice" for m in store.values())
    # The Select Board's agendas and minutes are one board's, however each page writes it.
    assert not any("select" in b and b != "selectboard" for b in boards)
    # At most max_documents_per_run (60) a run, a meeting's two finishing the last.
    assert 60 <= status["documents_added"] <= 61 and status["errors"] == []
    newest = max(store.values(), key=lambda m: m["date"])
    assert newest["agendas"] or newest["minutes"]


@pytest.mark.parametrize("town", ["searsport", "bridgewater", "charlotte"])
def test_each_town_reads_meetings_with_dated_documents(config, tmp_path, town):
    status, store, _ = run(config, town, tmp_path, max_pages_per_run=200)
    assert status["meetings_listed"] >= 10 and status["errors"] == []
    assert any(m.get("minutes_url") for m in store.values())


def test_a_boards_agendas_and_minutes_pages_give_one_meeting_a_day(config, tmp_path):
    _, store, _ = run(config, "bridgewater", tmp_path, max_documents_per_run=1000)
    both = [m for m in store.values() if m["body"] == "Selectboard" and m.get("agenda_url") and m.get("minutes_url")]
    assert both and all(m["agendas"] and m["minutes"] for m in both)


def test_a_second_run_downloads_nothing_again(config, tmp_path):
    run(config, "bridgewater", tmp_path, max_documents_per_run=1000)
    status, store, client = run(config, "bridgewater", tmp_path, max_documents_per_run=1000)
    # Only an upcoming meeting's agenda is asked for again, for a change; nothing is saved again.
    upcoming = {m["agenda_url"] for m in store.values() if m["date"] >= "2026-12-15" and m.get("agenda_url")}
    assert status["documents_added"] == 0 and {u for u in client.urls if "/uploads/" in u} == upcoming


def test_a_site_no_longer_on_govoffice_fails_the_run(config, tmp_path):
    client = FakeGovOffice("alna", pages={SITES["alna"]: "<html><body>A new website</body></html>"})
    with pytest.raises(FetchError, match="not a GovOffice site"):
        run(config, "alna", tmp_path, client)


def test_a_page_given_and_a_page_skipped(config, tmp_path):
    pages = govoffice.document_pages(govoffice.menu(home("alna"), SITES["alna"]), "2025-01-01")
    planning = next(p["url"] for p in pages if p["name"] == "Planning Board minutes")
    _, store, client = run(config, "alna", tmp_path, skip_pages=[planning])
    assert planning not in client.urls
    _, store, _ = run(config, "alna", tmp_path / "given", pages={planning: "Planning Commission"})
    assert "Planning Commission" in {m["body"] for m in store.values()}


@pytest.mark.parametrize("table, message", [
    ({"source_name": "x", "since": "2025-01-01"}, "needs site_url"),
    ({**settings("alna"), "since": "2025"}, "since must be a date"),
    ({**settings("alna"), "pages": {"index.asp": "Board"}}, "pages maps"),
    ({**settings("alna"), "max_pages_per_run": 0}, "max_pages_per_run must be"),
])
def test_config_check(table, message):
    with pytest.raises(SystemExit, match=message):
        govoffice.check({"slug": "alna", "govoffice_meetings": table})


def test_the_archive_listing_reads_back_to_its_since():
    opened = archive_listing.open_window({"govoffice_meetings": settings("alna", since="2026-01-01")}, "2025-01-01")
    table = opened["govoffice_meetings"]
    assert table["since"] == "2025-01-01"
    assert table["max_documents_per_run"] == table["max_pages_per_run"] == archive_listing.CAP


# ---- The new-town helper ----------------------------------------------------------------------------

def test_the_helper_finds_a_govoffice_site_and_writes_its_table(tmp_path):
    town = new_town.NewTown("Alna", "ME", SITES["alna"], today=date(2026, 12, 15))
    new_town.find_platform(town, FakeGovOffice("alna"))
    found = town.site["govoffice"]
    assert "GovOffice" in town.site["platforms"] and found["site_url"] == SITES["alna"] and found["dated"] > 0
    assert new_town.town_readers(town) == {"govoffice"}
    town.codes["kind"] = "town"
    c = new_town.Config({})
    new_town.config_govoffice(c, town, date(2026, 1, 1))
    text = "\n".join(c.lines)
    import tomllib
    assert tomllib.loads(text)["govoffice_meetings"] == {"site_url": SITES["alna"], "source_name": "Town of Alna",
                                                         "since": "2026-01-01"}
    assert new_town.FILL_IN not in text


# ---- Dates, boards and records, case by case ---------------------------------------------------------

def records(config, town, tmp_path, **more):
    return run(config, town, tmp_path, **{"max_documents_per_run": 0, "max_pages_per_run": 200, **more})


@pytest.mark.parametrize("label, url, kind, day", [
    # A label without its year: the year a run-together date in the file's name gives.
    ("September 25", "https://x.gov/uploads/Selectboard_Agenda_09252025.pdf", "agenda", "2025-09-25"),
    # A label's day takes its year from the file's name.
    ("October 7", "https://x.gov/uploads/Select_Board_Agenda_10-07-2026.pdf", "agenda", "2026-10-07"),
    # A file's name with its year first.
    ("DRB January 14 Meeting Agenda", "https://x.gov/uploads/DRB_agenda_20260114_draft.pdf", None, "2026-01-14"),
    # A meeting of two days, by its first; not a year of 27.
    ("1 - January 26, 27 2026 SELECTBOARD MEETING MINUTES", "https://x.gov/uploads/m.pdf", None, "2026-01-26"),
    ("FEB 03 2026.pdf", "https://x.gov/uploads/FEB_03_2026.pdf", "minutes", "2026-02-03"),
])
def test_dates_as_towns_write_them(label, url, kind, day):
    assert govoffice.document(label, url, kind, date(2026, 12, 15))["date"] == day


@pytest.mark.parametrize("label", ["02 03 2026 SB Meeting Transcript", "Findings of Fact August 17, 2026",
                                   "Whitney photos July 8, 2026", "Site visit notice June 3, 2026"])
def test_what_is_filed_with_minutes_isnt_minutes(label):
    # Nor is anything whose label is more than a date, on a page of minutes, and a day with no year isn't guessed.
    assert govoffice.document("Email from J. Smith", "https://x.gov/uploads/e.pdf", "minutes", date(2026, 12, 15)) is None
    assert govoffice.document("CCC Meeting Minutes December 16", "https://x.gov/uploads/m.pdf", "minutes",
                              date(2026, 12, 15)) is None
    assert govoffice.document(label, "https://x.gov/uploads/f.pdf", "minutes", date(2026, 12, 15)) is None


@pytest.mark.parametrize("labels, chosen", [
    (["Minutes Nov 17 2026 - draft", "Minutes Nov 17 2026 approved"], 1),
    (["Agenda Nov 17 2026", "Amended Agenda Nov 17 2026"], 1),
    (["Agenda Nov 17 2026 final", "Revised Agenda Nov 17 2026"], 0),
])
def test_the_approved_or_revised_file_is_taken(labels, chosen):
    files = [{"url": f"https://x.gov/uploads/{i}.pdf", "label": label, "board": "Selectboard", "kind": None}
             for i, label in enumerate(labels)]
    [meeting] = fetch_govoffice_meetings.meetings_of(files, "2025-01-01", date(2026, 12, 15))[0].values()
    kind = "minutes" if "Minutes" in labels[0] else "agenda"
    assert meeting[kind]["url"] == files[chosen]["url"]


def test_no_meeting_is_dated_ahead_of_its_kind(config, tmp_path):
    for town in WHOLE:
        _, store, _ = records(config, town, tmp_path / town)
        assert all(m["date"] <= "2026-12-15" or not m.get("minutes_url") for m in store.values())
        assert all(m["date"] <= "2027-03-15" for m in store.values())


def test_alnas_agendas_take_their_year_from_the_file(config, tmp_path):
    _, store, _ = records(config, "alna", tmp_path)
    found = [m for m in store.values() if m["date"] == "2025-09-25"]
    assert [(govoffice.compact(m["body"]), m["agenda_url"].rsplit("/", 1)[-1]) for m in found] == [
        ("selectboard", "Selectboard_Agenda_09252025.pdf")]
    assert not any(m["date"] == "2026-09-25" and "2025" in (m.get("agenda_url") or "") for m in store.values())


def test_each_file_is_one_meetings_and_each_page_read_once(config, tmp_path):
    for town in WHOLE:
        _, store, client = records(config, town, tmp_path / town)
        links = [u for m in store.values() for u in (m.get("agenda_url"), m.get("minutes_url")) if u]
        assert len(links) == len(set(links)), town
        assert len(client.urls) == len(set(client.urls)), town


def test_a_hub_page_names_no_board_of_its_own(config, tmp_path):
    # Charlotte's "Meeting Minutes", under "Town Government", shows the boards' folders: they name the boards.
    _, store, _ = records(config, "charlotte", tmp_path)
    boards = {m["body"] for m in store.values()}
    assert {"Selectboard", "Development Review Board", "Planning Commission"} <= boards
    assert not boards & {"Town Government", "DRB", "PC"}


def test_transcripts_and_another_boards_files_are_left_out(config, tmp_path):
    status, store, _ = records(config, "searsport", tmp_path)
    feb = next(m for m in store.values() if m["date"] == "2026-02-03" and m["body"] == "Select Board")
    assert feb["minutes_url"].endswith("FEB_03_2026.pdf")
    assert not any("Transcript" in (m.get("minutes_url") or "") for m in store.values())
    # The Planning Board's transcript on the Select Board's page makes no Select Board meeting.
    assert not any(m["date"] == "2026-03-09" and m["body"] == "Select Board" for m in store.values())
    assert any("Transcript" in name for name in status["unrecognized"])


def test_a_board_named_another_way_later_is_the_same_meeting(config, tmp_path):
    _, before, _ = records(config, "bridgewater", tmp_path)
    pages = govoffice.document_pages(govoffice.menu(home("bridgewater"), SITES["bridgewater"]), "2025-01-01")
    renamed = {p["url"]: "Select Board" for p in pages if p["board"] == "Selectboard"}
    status, after, _ = records(config, "bridgewater", tmp_path, pages=renamed)
    assert set(after) == set(before) and status["meetings_created"] == 0


def test_a_page_that_fails_marks_no_meeting_unlisted(config, tmp_path):
    records(config, "alna", tmp_path)
    pages = govoffice.document_pages(govoffice.menu(home("alna"), SITES["alna"]), "2025-01-01")
    agendas = next(p["url"] for p in pages if p["kind"] == "agenda" and p["board"] == "Selectboard")

    class Failing(FakeGovOffice):
        def get(self, url):
            if url == agendas:
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)

    status, store, _ = run(config, "alna", tmp_path, Failing("alna"), max_documents_per_run=0)
    assert any("503" in e for e in status["errors"])
    assert all(m.get("listed", True) for m in store.values() if m["date"] >= "2026-12-15")


def test_a_file_that_cant_be_read_is_tried_on_three_runs_then_weekly(config, tmp_path):
    class Broken(FakeGovOffice):
        def get(self, url):
            if "/uploads/" in url:
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 404", 404)
            return super().get(url)

    for n in range(4):
        status, _, client = run(config, "bridgewater", tmp_path, Broken("bridgewater"), max_documents_per_run=5)
        asked = [u for u in client.urls if "/uploads/" in u]
        assert len(asked) == 5 and status["documents_asked"] == 5
    assert all(v["n"] <= 3 for v in status["failed"].values())
    # The first five, failed three times, wait a week; later runs ask the next five.
    assert len(status["failed"]) > 5


def test_a_listing_pass_reads_every_years_page(config, tmp_path, monkeypatch):
    from pipeline.http import LISTING_ENV
    assert fetch_govoffice_meetings.first_year("2023-01-01", date(2026, 12, 15)) == "2025"
    monkeypatch.setenv(LISTING_ENV, "1")
    assert fetch_govoffice_meetings.first_year("2023-01-01", date(2026, 12, 15)) == "2023"


def test_the_gate_knows_every_towns_site_as_govoffice():
    from pipeline import document_archive
    assert fetch_govoffice_meetings.READER.vendor == "govoffice"
    for site in SITES.values():
        assert document_archive.vendor_of({"source": "govoffice"}, f"{site}/vertical/sites/x/uploads/a.pdf") == "govoffice"



def test_a_hub_of_boards_pages_and_their_years(config, tmp_path):
    # Bethel's "Agendas & Minutes" links each board's page; the Board of Selectmen's links "2026 Board of Selectmen
    # Meetings", a listing of meetings with their files.
    _, store, client = records(config, "bethel", tmp_path)
    bos = sorted(m["date"] for m in store.values() if m["body"] == "Board of Selectmen")
    assert len(bos) >= 30 and bos[0] >= "2025-01-01"
    assert "https://bethel-ct.gov/2024-bos" not in client.urls
    december = next(m for m in store.values() if m["body"] == "Board of Selectmen" and m["date"] == "2026-12-01")
    assert december["agenda_url"].endswith("2026-12-01_Agenda(1).pdf") and december["minutes_url"]


def test_a_listed_meetings_board_is_its_titles():
    from pipeline.fetch_govoffice_meetings import title_board
    assert title_board("Board of Selectmen Regular Meeting (12-01-26)") == "Board of Selectmen"
    assert title_board("Fire Commission Special Meeting (12-10-26) - CANCELED") == "Fire Commission"
    assert title_board("Planning Board Public Hearing") == "Planning Board"
    assert title_board("2027 Meeting Schedule") is None


def test_a_site_with_no_dated_files_reads_none(config, tmp_path):
    # Barre's boards' pages and calendar list no dated agenda or minutes.
    status, store, _ = records(config, "barre", tmp_path)
    assert store == {} and status["pages_read"] >= 5


def test_short_board_names_are_the_sites_boards():
    from pipeline.fetch_govoffice_meetings import spelled_out
    boards = {"DRB", "Development Review Board", "SB", "Selectboard", "trails", "Trails Committee", "PC"}
    assert spelled_out(boards) == {"DRB": "Development Review Board", "SB": "Selectboard", "trails": "Trails Committee"}


def view(store: dict) -> set:
    """The meetings as the site shows them: day, board as compared, kind, and their files."""
    return {(m["date"], govoffice.compact(m["body"]), m.get("variant", ""), m.get("agenda_url"), m.get("minutes_url"))
            for m in store.values() if m.get("agenda_url") or m.get("minutes_url")}


@pytest.mark.parametrize("town, cap", [("charlotte", 60), ("charlotte", 13), ("charlotte", 4), ("alna", 3),
                                       ("alna", 2), ("searsport", 5), ("searsport", 1), ("bridgewater", 7)])
def test_capped_nights_make_what_one_whole_read_makes(config, tmp_path, town, cap):
    # A site read over several nights makes its meetings once every page is read, the same as one read of it all,
    # even where a page has more of its own pages than a night reads; nights after don't change them.
    _, whole, _ = records(config, town, tmp_path / "whole")
    nights = []
    for _ in range(80):
        status, store, _ = run(config, town, tmp_path, max_documents_per_run=0, max_pages_per_run=cap)
        nights.append((status["complete"], view(store)))
    made = [v for complete, v in nights if complete]
    assert made and all(v == view(whole) for v in made)
    # Before the first complete pass, no meeting is made from part of the site.
    first = next(i for i, (complete, _) in enumerate(nights) if complete)
    assert all(v == set() for _, v in nights[:first])


def test_a_capped_run_marks_no_meeting_unlisted(config, tmp_path):
    records(config, "alna", tmp_path)
    _, store, _ = run(config, "alna", tmp_path, max_documents_per_run=0, max_pages_per_run=2)
    assert all(m.get("listed", True) for m in store.values() if m["date"] >= "2026-12-15")


def test_a_page_of_past_years_is_read_weekly_by_what_it_holds(config, tmp_path):
    # Alna's "Past meeting minutes/videos" holds this year's minutes: read every night, whatever its name. A page
    # whose files are all older is read weekly.
    status, _, _ = records(config, "charlotte", tmp_path)
    archive = status["archive"]
    _, _, client = records(config, "charlotte", tmp_path)
    assert archive and not set(archive) & set(client.urls)
    status, _, _ = records(config, "alna", tmp_path / "alna")
    pages = govoffice.document_pages(govoffice.menu(home("alna"), SITES["alna"]), "2025-01-01")
    past = next(p["url"] for p in pages if p["name"] == "Past meeting minutes/videos")
    assert past not in status["archive"]


# ---- Files and pages that aren't what they seem -----------------------------------------------------------

def test_files_named_year_first_keep_their_year(config, tmp_path):
    # Charlotte's DRB agendas: "DRB January 14 Meeting Agenda", DRB_agenda_20260114_draft.pdf.
    _, store, _ = records(config, "charlotte", tmp_path)
    assert max(m["date"] for m in store.values()) <= "2027-03-15"
    assert not any(m["date"] >= "2027" for m in store.values())


def test_what_a_page_holds_besides_agendas_isnt_an_agenda(config, tmp_path):
    # Alna's "Ordinance changes 2026-2027", listed on the Planning Board's agendas page: comments and redlines.
    _, store, _ = records(config, "alna", tmp_path)
    links = [m.get("agenda_url") or "" for m in store.values()] + [m.get("minutes_url") or "" for m in store.values()]
    assert not any(word in link for link in links for word in ("Comments", "com_SSPRO", "BO_Review"))
    # Charlotte's DRB "Minutes & Packets": emails, memos and exhibits aren't minutes, nor bids an agenda.
    _, store, _ = records(config, "charlotte", tmp_path / "charlotte")
    assert not any(m["body"] == "Charlotte Recreation Commission" for m in store.values())
    assert not any((m.get("minutes_url") or "").lower().endswith((".jpeg", ".jpg")) for m in store.values())


def test_a_file_whose_name_says_its_something_else_isnt_its_pages_kind(config, tmp_path):
    # Alna's Planning Board, July 7: on its page of agendas, Public_Hearing_07-07-26.pdf labelled only with the date
    # (a hearing's notice as likely as an agenda) isn't taken for the agenda; the board's minutes that day are its
    # meeting's, not a special meeting's.
    status, store, _ = records(config, "alna", tmp_path)
    july = {m["title"]: (bool(m.get("agenda_url")), bool(m.get("minutes_url")))
            for m in store.values() if m["date"] == "2026-07-07" and m["body"] == "Planning Board"}
    assert july == {"Planning Board Meeting": (False, True)}


def test_assessors_agendas_and_listers_minutes_are_one_board(config, tmp_path):
    _, store, _ = records(config, "bridgewater", tmp_path)
    assert len([m for m in store.values() if m["date"] == "2025-03-17"]) == 1
    assert "Assessors" not in {m["body"] for m in store.values()}


def test_a_page_that_fails_isnt_taken_for_an_archive(config, tmp_path):
    pages = govoffice.document_pages(govoffice.menu(home("alna"), SITES["alna"]), "2025-01-01")
    agendas = next(p["url"] for p in pages if p["kind"] == "agenda" and govoffice.compact(p["board"]) == "selectboard")

    class Failing(FakeGovOffice):
        def get(self, url):
            if url == agendas:
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)

    status, _, _ = run(config, "alna", tmp_path, Failing("alna"), max_documents_per_run=0, max_pages_per_run=200)
    assert agendas not in status["archive"]
    _, _, client = records(config, "alna", tmp_path)
    assert agendas in client.urls


def test_an_item_that_fails_marks_no_meeting_unlisted(config, tmp_path):
    records(config, "alna", tmp_path)

    class Failing(FakeGovOffice):
        def get(self, url):
            if "DE=" in url:
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)

    _, store, _ = run(config, "alna", tmp_path, Failing("alna"), max_documents_per_run=0, max_pages_per_run=200)
    assert all(m.get("listed", True) for m in store.values() if m["date"] >= "2026-12-15")


def test_a_refusal_stops_the_pages_too(config, tmp_path):
    class Refusing(FakeGovOffice):
        def get(self, url):
            if len(self.urls) > 3:
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 429", 429)
            return super().get(url)

    status, _, client = run(config, "alna", tmp_path, Refusing("alna"), max_documents_per_run=0, max_pages_per_run=200)
    assert len(client.urls) == 5 and any("refused" in e for e in status["errors"])


def test_a_pages_address_is_one_whatever_its_braces_or_case():
    one = govoffice.address("/index.asp?SEC={0a20a261-a7ba-4df9-856d-925ea1d4bb66}", "https://charlottevt.org/")
    assert one == govoffice.address("//charlottevt.org/index.asp?SEC=0A20A261-A7BA-4DF9-856D-925EA1D4BB66", "https://x/")
    assert govoffice.address("https://bethel-ct.gov/\\meetings", "https://bethel-ct.gov/") == "https://bethel-ct.gov/meetings"
    # A document manager listing's address stays as the page's script writes it.
    folder = "https://charlottevt.org/admin/dm/Public/GetFolderById/?folderid=836&sec={E8FD}"
    assert govoffice.address(folder, folder) == folder


def test_each_page_is_read_once_in_any_form(config, tmp_path):
    for town in WHOLE:
        _, _, client = records(config, town, tmp_path / town)
        forms = [govoffice.address(u, u) for u in client.urls]
        assert len(forms) == len(set(forms)), town



@pytest.mark.parametrize("label, url, kind", [
    # The label's day and the file name's differ: which is the meeting's can't be told.
    ("DRB January 12 Meeting Agenda", "https://x.gov/uploads/DRB_agenda_20250212.pdf", None),
    ("October 8", "https://x.gov/uploads/Select_Board_Agenda_10-07-2026.pdf", "agenda"),
    ("June 16, 2025", "https://x.gov/uploads/Agenda_Mtg_-_June_16th_2026.docx", "agenda"),
    # A letter named for its date and its board's initials isn't a date alone.
    ("SFB to DRB re DRB 26-102-SDA SPA 11.18.2026.pdf", "https://x.gov/uploads/SFB_to_DRB.pdf", "minutes"),
])
def test_files_whose_day_or_kind_cant_be_told(label, url, kind):
    assert govoffice.document(label, url, kind, date(2026, 12, 15)) is None


def test_a_cancelled_meeting(config, tmp_path):
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/c.pdf", "label": "Cemetery Agenda for July 22, 2026-cancelled",
              "board": "Cemetery Commission", "kind": "agenda", "page_kinds": {"agenda"}}]
    [meeting] = meetings_of(files, "2025-01-01", date(2026, 12, 15))[0].values()
    assert meeting["cancelled"]


def test_a_file_two_pages_give_two_kinds_is_neither():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/June_8_2026_PB1.pdf", "label": "June 8, 2026", "board": "Planning Board",
              "kind": "agenda", "page_kinds": {"agenda", "minutes"}}]
    found, unrecognized = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    assert found == {} and unrecognized


def identity_key(body: str) -> str:
    from pipeline import identity
    return identity.board_key(body, "Charlotte")


def test_a_file_relabelled_to_another_day_moves_its_meeting(config, tmp_path):
    records(config, "alna", tmp_path)
    pages = govoffice.document_pages(govoffice.menu(home("alna"), SITES["alna"]), "2025-01-01")
    client = FakeGovOffice("alna")
    # Every page of the run, with one file's label changed to the next day.
    old, new = "October 22, 2026", "October 23, 2026"
    relabelled = {}
    for url, name in client.index.items():
        text = (SAVED / "alna" / name).read_text()
        if f">{old}<" in text:
            relabelled[url] = text.replace(f">{old}<", f">{new}<")
    assert relabelled and pages
    _, store, _ = run(config, "alna", tmp_path, FakeGovOffice("alna", pages=relabelled), max_documents_per_run=0,
                      max_pages_per_run=200)
    links = [m.get("minutes_url") for m in store.values() if m["date"] in ("2026-10-22", "2026-10-23")]
    assert len([u for u in links if u]) == len({u for u in links if u})


def test_a_refusal_stops_the_downloads_too(config, tmp_path):
    class Refusing(FakeGovOffice):
        def get(self, url):
            if len(self.urls) > 3 and "/uploads/" not in url:
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 429", 429)
            return super().get(url)

    _, _, client = run(config, "alna", tmp_path, Refusing("alna"), max_pages_per_run=200)
    assert not any("/uploads/" in u for u in client.urls)


# ---- A site that changes between passes ---------------------------------------------------------------------

SITE = "https://town.example.gov"


def site_pages(pages: dict[str, list[tuple[str, str]]]) -> dict[str, str]:
    """A small GovOffice site: a homepage whose menu links each page (its name), each page listing its files
    ((label, file name))."""
    menu = "".join(f'<li><a href="/p{i}">{name}</a></li>' for i, name in enumerate(pages))
    found = {SITE: f'<html><nav><ul>{menu}</ul></nav><footer>Government Websites by Catalis</footer></html>'}
    for i, (name, files) in enumerate(pages.items()):
        found[f"{SITE}/p{i}"] = "<html><main><h1>%s</h1>%s</main></html>" % (name, "".join(
            f'<div class="attachment"><a class="link" href="/uploads/{file}">{label}</a></div>' for label, file in files))
    return found


class FakeSite(FakeGovOffice):
    def __init__(self, pages):
        self.pages, self.index, self.urls, self.request_count = site_pages(pages), {}, [], 0
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()


def night(config, tmp_path, pages):
    config = copy.deepcopy(config)
    config["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01",
                                    "max_documents_per_run": 0}
    fetch_govoffice_meetings.run(config, FakeSite(pages), tmp_path, now=NOW)
    return {(m["date"], m.get("agenda_url") and m["agenda_url"].rsplit("/", 1)[-1],
             m.get("minutes_url") and m["minutes_url"].rsplit("/", 1)[-1], m["status"])
            for m in load_store(tmp_path).values() if m.get("agenda_url") or m.get("minutes_url")}


def test_a_file_relabelled_to_another_day_leaves_its_old_meeting(config, tmp_path):
    before = {"Select Board Agendas": [("December 1, 2026 Agenda", "A.pdf"), ("December 8, 2026 Agenda", "B.pdf")],
              "Select Board Minutes": [("December 1, 2026", "X.pdf")]}
    assert night(config, tmp_path, before) == {("2026-12-01", "A.pdf", "X.pdf", "scheduled"),
                                               ("2026-12-08", "B.pdf", None, "scheduled")}
    after = {**before, "Select Board Minutes": [("December 8, 2026", "X.pdf")]}
    assert night(config, tmp_path, after) == {("2026-12-01", "A.pdf", None, "scheduled"),
                                              ("2026-12-08", "B.pdf", "X.pdf", "scheduled")}


def test_a_file_moved_to_another_kind_is_unlinked_from_its_old_one(config, tmp_path):
    before = {"Select Board Agendas": [("December 1, 2026", "D.pdf")], "Select Board Minutes": []}
    assert night(config, tmp_path, before) == {("2026-12-01", "D.pdf", None, "scheduled")}
    after = {"Select Board Agendas": [("December 1, 2026 Agenda", "A.pdf")],
             "Select Board Minutes": [("December 1, 2026", "D.pdf")]}
    assert night(config, tmp_path, after) == {("2026-12-01", "A.pdf", "D.pdf", "scheduled")}


def test_a_file_moved_to_another_board_goes_with_it(config, tmp_path):
    before = {"Select Board Minutes": [], "Planning Board Minutes": [("December 1, 2026", "X.pdf")]}
    night(config, tmp_path, before)
    after = {"Select Board Minutes": [("December 1, 2026", "X.pdf")], "Planning Board Minutes": []}
    # (While the Planning Board's page, empty, is taken as it was, two boards' pages list the file: neither's.)
    for _ in range(3):
        night(config, tmp_path, after)
    linked = {m["body"]: m.get("minutes_url") for m in load_store(tmp_path).values()}
    assert linked["Select Board"].endswith("X.pdf") and not linked["Planning Board"]


def test_a_cancellation_is_cleared_when_the_meeting_is_held(config, tmp_path):
    cancelled = {"Select Board Agendas": [("December 1, 2026 Agenda - CANCELLED", "C.pdf")], "Select Board Minutes": []}
    assert night(config, tmp_path, cancelled) == {("2026-12-01", "C.pdf", None, "cancelled")}
    held = {"Select Board Agendas": [("December 1, 2026 Agenda - CANCELLED", "C.pdf"),
                                     ("December 1, 2026 Revised Agenda", "R.pdf")],
            "Select Board Minutes": [("December 1, 2026", "M.pdf")]}
    assert night(config, tmp_path, held) == {("2026-12-01", "R.pdf", "M.pdf", "scheduled")}


def test_a_special_meetings_cancellation_doesnt_cancel_the_regular_one(config, tmp_path):
    pages = {"Select Board Agendas": [("December 1, 2026 Agenda", "A.pdf"),
                                      ("December 1, 2026 Workshop Agenda - CANCELLED", "W.pdf")]}
    assert ("2026-12-01", "A.pdf", None, "scheduled") in night(config, tmp_path, pages)


def test_a_town_meetings_minutes_on_a_boards_page_arent_the_boards():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/Town_Meeting_February_28_2026_minutes.pdf", "label": "Town Meeting minutes",
              "board": "Selectboard", "kind": "minutes", "page_kinds": ["minutes"]}]
    found, unrecognized = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    assert found == {} and unrecognized


def test_a_calendar_titles_typo_is_the_menus_board():
    from pipeline.fetch_govoffice_meetings import near_boards
    menu = {"Charlotte Park and Wildlife Refuge Oversight Committee", "Selectboard"}
    assert near_boards({"Charlotte Park & Wildlifer Refuge Oversight Committee"}, menu) == {
        "Charlotte Park & Wildlifer Refuge Oversight Committee": "Charlotte Park and Wildlife Refuge Oversight Committee"}


def test_at_new_year_the_year_before_lasts_meetings_keep_their_files(config, tmp_path):
    # A nightly run reads last year's pages and this year's: 2025's pages aren't read in 2027, and their meetings
    # keep their files.
    _, before, _ = records(config, "charlotte", tmp_path)
    linked = {m["id"]: (m.get("agenda_url"), m.get("minutes_url")) for m in before.values() if m["date"] < "2026"}
    config = copy.deepcopy(config)
    config["govoffice_meetings"] = settings("charlotte", max_documents_per_run=0, max_pages_per_run=200)
    config["town"] = {**config.get("town", {}), "name": "Charlotte"}
    fetch_govoffice_meetings.run(config, FakeGovOffice("charlotte"), tmp_path, now=datetime(2027, 1, 5, 7, tzinfo=TZ))
    after = load_store(tmp_path)
    assert linked and all((after[i].get("agenda_url"), after[i].get("minutes_url")) == v for i, v in linked.items())


def test_a_relabelled_files_copy_is_saved_for_its_new_meeting(config, tmp_path):
    def nights(pages):
        c = copy.deepcopy(config)
        c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01"}
        fetch_govoffice_meetings.run(c, FakeSite(pages), tmp_path, now=NOW)
        return load_store(tmp_path)

    nights({"Select Board Minutes": [("December 1, 2026", "X.pdf")]})
    store = nights({"Select Board Minutes": [("December 8, 2026", "X.pdf")]})
    holding = [m["date"] for m in store.values() if any(d["source_url"].endswith("X.pdf") for d in m.get("minutes", []))]
    assert holding == ["2026-12-08"]
    gone = next(m for m in store.values() if m["date"] == "2026-12-01")
    assert gone["listed"] is False and not gone.get("minutes_url")


@pytest.mark.parametrize("agendas, minutes, merged", [
    ("Cemetery Commissioner", "Cemetery Commission", True),
    ("Assessors", "Board of Lister's Assessors", True),
    ("Planning Commission", "Regional Planning Commission", False),
    ("Budget Committee", "School Budget Committee", False),
])
def test_agenda_and_minutes_boards_are_one_only_where_nothing_else_differs(agendas, minutes, merged):
    from pipeline.fetch_govoffice_meetings import one_board
    pages = [{"board": agendas, "kind": "agenda"}, {"board": minutes, "kind": "minutes"}]
    assert bool(one_board(pages)) is merged


def test_a_name_inside_two_others_merges_with_neither():
    from pipeline.fetch_govoffice_meetings import one_board
    pages = [{"board": "Trustees", "kind": "agenda"}, {"board": "Library Trustees", "kind": "minutes"},
             {"board": "Cemetery Trustees", "kind": "minutes"}]
    assert one_board(pages) == {}


def test_a_special_meeting_and_another_that_day_leave_their_files_of_a_kind_out():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Select Board", "kind": kind,
              "page_kinds": [kind]} for n, label, kind in [
        ("s", "Dec 1, 2026 Special Meeting Agenda", "agenda"), ("a", "Dec 1, 2026 Amended Agenda", "agenda"),
        ("m", "Dec 1, 2026 Special Meeting Minutes", "minutes")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    by_variant = {m["variant"]: (m.get("agenda", {}).get("url", "")[-5:], m.get("minutes", {}).get("url", "")[-5:])
                  for m in found.values()}
    # The special meeting's agenda and the amended agenda may be two meetings': neither is taken.
    assert by_variant == {"": ("", "m.pdf")} and next(iter(found.values()))["special"]


def test_two_files_of_a_kind_that_rank_the_same_on_a_day_are_neither():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": "2026-03-18 Agenda", "board": "Board of Selectmen",
              "kind": "agenda", "page_kinds": ["agenda"]} for n in ("Agenda_1", "Agenda_2")]
    found, unrecognized = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    assert found == {} and len(unrecognized) == 2


def test_a_new_page_that_keeps_failing_is_left_out_after_three_nights(config, tmp_path):
    class Failing(FakeSite):
        def get(self, url):
            if url.endswith("/p1"):
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)

    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")], "Planning Board Minutes": []}
    c = copy.deepcopy(config)
    c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01", "max_documents_per_run": 0}
    made = []
    for _ in range(4):
        status = fetch_govoffice_meetings.run(c, Failing(pages), tmp_path, now=NOW)
        made.append(bool(load_store(tmp_path)))
    assert made == [False, False, True, True] and status["complete"]


def nights_with_copies(config, tmp_path, pages, now=NOW, site=FakeSite):
    c = copy.deepcopy(config)
    c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01"}
    client = site(pages)
    fetch_govoffice_meetings.run(c, client, tmp_path, now=now)
    return load_store(tmp_path), client


def holding(store, name, field="minutes"):
    return sorted(m["date"] for m in store.values() if any(d["source_url"].endswith(name) for d in m.get(field, [])))


def linking(store, name):
    return sorted((m["date"], kind) for m in store.values() for kind in ("agenda", "minutes")
                  if (m.get(f"{kind}_url") or "").endswith(name))


def test_a_file_moved_while_another_page_fails_is_one_meetings(config, tmp_path):
    # A pass with a failing page unlinks no meeting the site no longer lists, but a file it gives another meeting
    # leaves the one it was in, and its saved copy goes with it.
    class Failing(FakeSite):
        def get(self, url):
            if url.endswith("/p1"):
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)

    before = {"Select Board Minutes": [("December 1, 2026", "X.pdf")], "Planning Board Minutes": [("Dec 2, 2026", "P.pdf")]}
    nights_with_copies(config, tmp_path, before)
    after = {**before, "Select Board Minutes": [("December 8, 2026", "X.pdf")]}
    store, client = nights_with_copies(config, tmp_path, after, site=Failing)
    # Its copy is set aside where it was, and saved again for the meeting it's given (an address may be reused).
    assert linking(store, "X.pdf") == [("2026-12-08", "minutes")] and holding(store, "X.pdf") == ["2026-12-08"]
    old = next(m for m in store.values() if m["date"] == "2026-12-01")
    assert [d["source_url"][-5:] for d in old["withdrawn_minutes"]] == ["X.pdf"]
    assert linking(store, "P.pdf") == [("2026-12-02", "minutes")]


def test_a_file_moved_to_another_kind_takes_its_saved_copy(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 1, 2026", "D.pdf")],
                                          "Select Board Minutes": []})
    store, client = nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 1, 2026 Agenda", "A.pdf")],
                                                          "Select Board Minutes": [("December 1, 2026", "D.pdf")]})
    # Saved as an agenda, in the agendas' folder: set aside there, and saved again as minutes.
    assert linking(store, "D.pdf") == [("2026-12-01", "minutes")]
    assert holding(store, "D.pdf") == ["2026-12-01"] and holding(store, "D.pdf", "agendas") == []
    meeting = next(iter(store.values()))
    assert [d["source_url"][-5:] for d in meeting["withdrawn_agendas"]] == ["D.pdf"]
    assert (tmp_path / "meetings" / "minutes" / meeting["minutes"][-1]["file"]).exists()


def test_a_file_relabelled_before_the_window_isnt_linked_twice(config, tmp_path):
    # In 2027 a nightly run reads 2026 and 2027: a 2025 file now labelled another day stays with the meeting that
    # has it, and no meeting is made without a file.
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2025", "X.pdf")]})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 8, 2025", "X.pdf")]},
                                  now=datetime(2027, 1, 5, 7, tzinfo=TZ))
    assert linking(store, "X.pdf") == [("2025-12-01", "minutes")] and len(store) == 1


def test_an_upcoming_meetings_file_taken_down_sets_its_saved_copy_aside(config, tmp_path):
    before = [("December 22, 2026 Agenda", "A.pdf"), ("December 29, 2026 Agenda", "B.pdf")]
    nights_with_copies(config, tmp_path, {"Select Board Agendas": before})
    # Gone from the site on three passes running (not a page's error one night).
    for n in range(3):
        store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": before[:1]})
        meeting = next(m for m in store.values() if m["date"] == "2026-12-29")
        assert bool(meeting.get("agenda_url")) is (n < 2)
    assert not meeting.get("agendas") and [d["source_url"][-5:] for d in meeting["withdrawn_agendas"]] == ["B.pdf"]
    assert meeting["listed"] is False and not meeting.get("agenda_url")


def test_a_past_meetings_file_no_longer_listed_stays(config, tmp_path):
    # A calendar lists only meetings ahead: a past meeting's agenda it showed stays the meeting's.
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 1, 2026 Agenda", "A.pdf"),
                                                                   ("December 22, 2026 Agenda", "B.pdf")]})
    store, client = nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "B.pdf")]})
    meeting = next(m for m in store.values() if m["date"] == "2026-12-01")
    assert meeting["agenda_url"].endswith("A.pdf") and meeting["agendas"] and meeting["listed"] is True


def test_a_page_that_comes_back_empty_is_taken_as_it_was(config, tmp_path):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}
    nights_with_copies(config, tmp_path, pages)
    # Taken as it was for two nights; then its files are missing, and unlinked on the third pass without them.
    for _ in range(4):
        store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": []})
        assert linking(store, "A.pdf") == [("2026-12-22", "agenda")]
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": []})
    assert linking(store, "A.pdf") == []


def test_a_menu_with_no_pages_changes_nothing(config, tmp_path):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}
    nights_with_copies(config, tmp_path, pages)
    store, _ = nights_with_copies(config, tmp_path, {})
    assert linking(store, "A.pdf") == [("2026-12-22", "agenda")] and all(m["listed"] for m in store.values())


def test_a_file_set_aside_and_given_again_isnt_downloaded_again(config, tmp_path):
    before = [("December 22, 2026 Agenda", "A.pdf"), ("December 29, 2026 Agenda", "B.pdf")]
    nights_with_copies(config, tmp_path, {"Select Board Agendas": before})
    for _ in range(3):
        nights_with_copies(config, tmp_path, {"Select Board Agendas": before[:1]})
    store, client = nights_with_copies(config, tmp_path, {"Select Board Agendas": before})
    meeting = next(m for m in store.values() if m["date"] == "2026-12-29")
    assert meeting["agenda_url"].endswith("B.pdf") and [d["source_url"][-5:] for d in meeting["agendas"]] == ["B.pdf"]
    assert not meeting.get("withdrawn_agendas")


def test_every_copy_of_a_moved_file_is_set_aside(config, tmp_path):
    class Changed(FakeSite):
        def get(self, url):
            response = super().get(url)
            if url.endswith("A.pdf"):
                response = FakeResponse(response.content + b"% v2\n")
                response.url, response.status_code = url, 200
            return response

    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]})
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}, site=Changed)
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 29, 2026 Agenda", "A.pdf")]})
    assert holding(store, "A.pdf", "agendas") == ["2026-12-29"]
    # (Its bytes differ from the old meeting's copy: a file corrected and relabelled, or an address reused, can't be
    # told apart, so the old copy stays set aside, not shown on a meeting the site may never have held.)
    old = next(m for m in store.values() if m["date"] == "2026-12-22")
    assert not old.get("agendas") and len(old["withdrawn_agendas"]) == 2


def test_two_boards_the_store_takes_for_one_are_one_meeting(config, tmp_path):
    c = copy.deepcopy(config)
    c["town"] = {**c.get("town", {}), "name": "Gloucester"}
    c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01", "max_documents_per_run": 0}
    pages = {"Gloucester Planning Board Agendas": [("December 1, 2026 Agenda", "A.pdf")],
             "Planning Board Minutes": [("December 1, 2026", "M.pdf")]}
    for _ in range(2):
        fetch_govoffice_meetings.run(c, FakeSite(pages), tmp_path, now=NOW)
        store = load_store(tmp_path)
        assert linking(store, "A.pdf") == [("2026-12-01", "agenda")] and linking(store, "M.pdf") == [("2026-12-01", "minutes")]


@pytest.mark.parametrize("label, url, kind, found", [
    ("Payroll Warrant December 8, 2026", "W.pdf", "minutes", None),
    ("January 5", "J.pdf", "agenda", None),
    ("December 1, 2026 Revised Agenda (Public Hearing added)", "R.pdf", "agenda", ("2026-12-01", "agenda")),
])
def test_what_isnt_a_meeting_of_the_day_it_seems(label, url, kind, found):
    doc = govoffice.document(label, f"https://x.gov/uploads/{url}", kind, date(2026, 12, 28), 2026)
    assert (doc and (doc["date"], doc["kind"])) == found


def test_a_revised_agenda_naming_a_hearing_is_the_meetings():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Select Board", "kind": "agenda",
              "page_kinds": ["agenda"]} for n, label in [
        ("A", "December 1, 2026 Agenda"), ("R", "December 1, 2026 Revised Agenda (Public Hearing added)")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    # (The revised agenda's label says more than an agenda's would, "Public Hearing added": it's left out, and the
    # first agenda is the meeting's.)
    assert [(m["variant"], m["agenda"]["url"][-5:]) for m in found.values()] == [("", "A.pdf")]


@pytest.mark.parametrize("name, board", [("FY 2026 Select Board Minutes", "Select Board"),
                                         ("Fiscal Year 2026 Selectboard Minutes", "Selectboard"),
                                         ("FY2026 Select Board Minutes", "Select Board")])
def test_a_fiscal_years_page_names_its_board(name, board):
    assert govoffice.board_name(name) == board


def test_board_of_initials_are_known():
    assert {"BOS", "BS"} <= govoffice.initials("Board of Selectmen")
    assert govoffice.names_another("BOS Minutes 12-08-26", "Planning Board", ["Board of Selectmen", "Planning Board"])


def test_a_document_managers_file_is_dated_by_its_own_name():
    doc = govoffice.document("Planning Board Agenda", "https://x.gov/uploads/dm/1/PB_Agenda_122026.pdf", "agenda",
                             date(2026, 12, 15), file="PB Agenda 1-2-2026.pdf")
    assert doc["date"] == "2026-01-02"


def test_an_item_two_pages_link_is_read_as_each_ones(config, tmp_path):
    # A "2026" item both a board's agendas page and its minutes page link: its files are both pages', however the
    # nights fall, so a file its words don't settle is neither.
    item = "<html><main><h1>2026</h1>" + \
        '<div class="attachment"><a class="link" href="/uploads/D.pdf">December 1, 2026</a></div></main></html>'
    menu = ('<li><a href="/p0">Select Board Agendas</a></li><li><a href="/p1">Select Board Minutes</a></li>')

    class Shared(FakeSite):
        def __init__(self, pages):
            super().__init__(pages)
            self.pages = {SITE: f"<html><nav><ul>{menu}</ul></nav><footer>Government Websites by Catalis</footer></html>",
                          **{f"{SITE}/p{i}": '<html><main><h1>x</h1><ul><li><a href="/item2026">2026</a></li></ul></main></html>'
                             for i in range(2)}, f"{SITE}/item2026": item}

    seen = set()
    for cap in (200, 2, 1):
        c = copy.deepcopy(config)
        c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01",
                                   "max_documents_per_run": 0, "max_pages_per_run": cap}
        path = tmp_path / str(cap)
        for _ in range(6):
            fetch_govoffice_meetings.run(c, Shared({}), path, now=NOW)
        seen.add(tuple(linking(load_store(path), "D.pdf")))
    assert seen == {()}


@pytest.mark.parametrize("name, years", [("2025-26 Minutes", [2025, 2026]), ("FY 2025/2026", [2025, 2026]),
                                         ("Minutes 2026", [2026]), ("2025-12-01 Minutes", [2025])])
def test_a_fiscal_years_page_is_both_its_years(name, years):
    assert sorted(set(govoffice.years_of(name))) == years


def test_a_fiscal_years_page_is_read_in_its_second_year(config, tmp_path):
    pages = {"Select Board Minutes": [], "2025-26 Minutes": [("January 6, 2026", "J.pdf")]}
    c = copy.deepcopy(config)
    c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01", "max_documents_per_run": 0}
    client = FakeSite(pages)
    fetch_govoffice_meetings.run(c, client, tmp_path, now=datetime(2027, 1, 5, 7, tzinfo=TZ))
    assert f"{SITE}/p1" in client.urls

def test_a_hearings_minutes_are_the_hearings():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Planning Board", "kind": kind,
              "page_kinds": [kind]} for n, label, kind in [
        ("A", "December 1, 2026 Agenda", "agenda"), ("H", "December 1, 2026 Public Hearing Agenda", "agenda"),
        ("M", "December 1, 2026 Hearing Minutes", "minutes")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    by_variant = {m["variant"]: (m.get("agenda", {}).get("url", "")[-5:], m.get("minutes", {}).get("url", "")[-5:])
                  for m in found.values()}
    assert by_variant == {"": ("A.pdf", ""), "hearing": ("H.pdf", "M.pdf")}


def test_an_items_error_one_night_unlinks_nothing(config, tmp_path):
    item = '<html><main><h1>2026</h1><div class="attachment"><a class="link" href="/uploads/A.pdf">December 22, 2026 Agenda</a></div></main></html>'

    class Site(FakeSite):
        broken = False

        def __init__(self, pages):
            super().__init__(pages)
            self.pages[f"{SITE}/p0"] = self.pages[f"{SITE}/p0"].replace(
                "</main>", '<ul><li><a href="/item2026">2026</a></li></ul></main>')
            if not self.broken:
                self.pages[f"{SITE}/item2026"] = item

    class Broken(Site):
        broken = True

    pages = {"Select Board Agendas": [("December 1, 2026 Agenda", "C.pdf")]}
    nights_with_copies(config, tmp_path, pages, site=Site)
    store, _ = nights_with_copies(config, tmp_path, pages, site=Broken)
    meeting = next(m for m in store.values() if m["date"] == "2026-12-22")
    assert meeting["agenda_url"].endswith("A.pdf") and meeting["agendas"] and meeting["listed"] is True


def test_a_status_whose_page_is_done_without_its_files_reads_it_again(config, tmp_path):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")], "Planning Board Agendas": []}
    nights_with_copies(config, tmp_path, pages)
    status_path = tmp_path / "meetings" / "govoffice_status.json"
    status = json.loads(status_path.read_text())
    status.update(done=[f"{SITE}/p0"], partial_so_far=False, complete=False)
    status["snapshot"][f"{SITE}/p0"] = {"files": None}
    status_path.write_text(json.dumps(status))
    store, _ = nights_with_copies(config, tmp_path, pages)
    assert linking(store, "A.pdf") == [("2026-12-22", "agenda")]


@pytest.mark.parametrize("damage", [
    {"cursors": {f"{SITE}/p0": {"stack": [{"url": f"{SITE}/p0"}], "asked": [], "files": {}}}},
    {"snapshot": {f"{SITE}/p0": {"files": [{"url": "u", "label": "l", "board": "b"}]}}},
    {"snapshot": {f"{SITE}/p0": {"files": [{"url": "u", "label": "December 1", "board": "b", "kind": "agenda",
                                            "year": "2026", "page_kinds": ["agenda"]}]}}},
    {"archive": {f"{SITE}/p0": "soon"}, "failed": {"x": {"n": 5}}, "unrecognized": 3, "missing": [1]},
])
def test_a_damaged_status_is_read_past(config, tmp_path, damage):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}
    nights_with_copies(config, tmp_path, pages)
    status_path = tmp_path / "meetings" / "govoffice_status.json"
    status = json.loads(status_path.read_text())
    status.update(damage)
    status_path.write_text(json.dumps(status))
    store, _ = nights_with_copies(config, tmp_path, pages)
    assert linking(store, "A.pdf") == [("2026-12-22", "agenda")]


def test_two_stored_meetings_of_one_key_never_share_a_file(config, tmp_path):
    c = copy.deepcopy(config)
    c["govoffice_meetings"] = {"site_url": SITE, "source_name": "Town", "since": "2025-01-01", "max_documents_per_run": 0}
    pages = {"Gloucester Planning Board Agendas": [("December 1, 2026 Agenda", "A.pdf")],
             "Planning Board Minutes": [("December 1, 2026", "M.pdf")]}
    c["town"] = {**c.get("town", {}), "name": ""}
    fetch_govoffice_meetings.run(c, FakeSite(pages), tmp_path, now=NOW)
    c["town"]["name"] = "Gloucester"
    fetch_govoffice_meetings.run(c, FakeSite(pages), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert len(linking(store, "M.pdf")) == 1 and len(linking(store, "A.pdf")) == 1


def test_a_moved_files_copies_leave_wherever_they_are(config, tmp_path):
    a, b = ("December 22, 2026 Agenda", "A.pdf"), ("December 22, 2026 Agenda", "B.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [a]})
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [b]})
    store, client = nights_with_copies(config, tmp_path, {"Select Board Agendas": [b, ("December 29, 2026 Agenda", "A.pdf")]})
    # (An upcoming meeting's agenda is asked for again each run all the same, to see whether it changed.)
    assert holding(store, "A.pdf", "agendas") == ["2026-12-29"]


def test_the_same_file_at_a_new_address_isnt_asked_for_again(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "M.pdf")]})
    asked = []
    for _ in range(3):
        _, client = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "M2.pdf")]})
        asked.append(sum("/uploads/" in u for u in client.urls))
    assert asked[1:] == [0, 0]


@pytest.mark.parametrize("label, url, year, found", [
    ("Agenda", "Agenda_012026.pdf", None, None),
    ("Agenda", "Agenda_120125.pdf", None, "2025-12-01"),
    ("January 5, 2026 Agenda", "a.pdf", 2027, None),
    ("December 30, 2026 Minutes", "m.pdf", 2027, "2026-12-30"),
])
def test_dates_that_cant_be_told(label, url, year, found):
    doc = govoffice.document(label, f"https://x.gov/uploads/{url}", "agenda", date(2027, 1, 3), year)
    assert (doc and doc["date"]) == found


def test_a_boards_page_a_hub_links_says_nothing_of_kind():
    from pipeline.fetch_govoffice_meetings import item_pages
    page = {"url": "https://x.gov/minutes", "name": "Meeting Minutes", "board": None, "kind": "minutes"}
    text = '<html><main><a href="/index.asp?SEC=AB">Board of Selectmen</a></main></html>'
    assert [(i["board"], i["kind"]) for i in item_pages(text, page, "2025-01-01")] == [("Board of Selectmen", None)]


@pytest.mark.parametrize("name, board", [
    ("December 1, 2026 Agenda", ""), ("January 2026 Minutes", ""), ("Select Board Minutes - January 2026", "Select Board"),
    ("Planning Board Minutes Jan-Jun 2026", "Planning Board"), ("Planning Board Information", "Planning Board"),
    ("Select Board Meeting - Town Hall", "Select Board"), ("Select Board Meeting 6:30 PM", "Select Board"),
    ("April 14, 2025 Selectboard Meeting", "Selectboard"), ("Zoning Board of Appeals", "Zoning Board of Appeals"),
    ("Commission on Aging", "Commission on Aging"), ("Fall River Commission", "Fall River Commission"),
    ("Marshfield Mayday Committee", "Marshfield Mayday Committee"),
])
def test_a_boards_name_without_when_or_what_follows(name, board):
    assert govoffice.board_name(name) == board


@pytest.mark.parametrize("label, cancelled", [
    ("December 1, 2026 Agenda - CANCELLED", True), ("CANCELLED December 1, 2026 Agenda", True),
    ("December 1, 2026 Agenda - Public Hearing Cancelled", False), ("December 1, 2026 Agenda (Item 4 cancelled)", False),
    ("December 1, 2026 Agenda - Executive Session Cancelled", False),
])
def test_only_a_meetings_own_cancellation_cancels_it(label, cancelled):
    assert govoffice.document(label, "https://x.gov/uploads/a.pdf", "agenda", date(2026, 11, 20))["cancelled"] is cancelled


def test_a_hearings_lone_agenda_isnt_a_special_meeting():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/H.pdf", "label": "December 1, 2026 Public Hearing Agenda",
              "board": "Planning Board", "kind": "agenda", "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 11, 20))
    # The day's only meeting is the hearing, titled so: not a special meeting.
    assert [(m["variant"], m["special"]) for m in found.values()] == [("hearing", False)]


def test_an_address_reused_for_another_meetings_file_is_saved_again(config, tmp_path):
    class Reused(FakeSite):
        version = b"v1"

        def get(self, url):
            response = super().get(url)
            if url.endswith("Minutes.pdf"):
                response = FakeResponse(self.pdf + b"\n% " + self.version + b"\n")
                response.url, response.status_code = url, 200
            return response

    class Second(Reused):
        version = b"v2"

    nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "Minutes.pdf")]}, site=Reused)
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 8, 2026", "Minutes.pdf")]},
                                  site=Second)
    new = next(m for m in store.values() if m["date"] == "2026-12-08")
    saved = (tmp_path / "meetings" / "minutes" / new["minutes"][-1]["file"]).read_bytes()
    assert saved.rstrip().endswith(b"v2")


def test_a_file_relabelled_to_before_the_window_leaves_its_meeting(config, tmp_path):
    later = datetime(2027, 1, 5, 7, tzinfo=TZ)
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "X.pdf")]}, now=later)
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2025", "X.pdf")]}, now=later)
    assert linking(store, "X.pdf") == [("2025-12-01", "minutes")]
    assert next(m for m in store.values() if m["date"] == "2026-12-01")["listed"] is False


def test_numbered_boards_arent_typos():
    from pipeline.fetch_govoffice_meetings import near_boards
    menu = {"Fire District 1 Prudential Committee", "Board of Selectmen"}
    assert near_boards({"Fire District 2 Prudential Committee", "Board of Selectwomen"}, menu) == {}


def test_a_malformed_link_is_passed_over(config, tmp_path):
    class Odd(FakeSite):
        def __init__(self, pages):
            super().__init__(pages)
            self.pages[f"{SITE}/p0"] = self.pages[f"{SITE}/p0"].replace(
                "</main>", '<a href="http://[object Object]/x">2026</a><a href="//[::1">2026 Minutes</a></main>')

    store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]},
                                  site=Odd)
    assert linking(store, "A.pdf") == [("2026-12-22", "agenda")]


@pytest.mark.parametrize("damage", [
    {"cursors": {f"{SITE}/p0": {"stack": [], "asked": [{}], "files": {}}}},
    {"snapshot": {f"{SITE}/p0": {"files": [], "unrecognized": 3, "read": "2026-12-15", "newest": "2020-01-01"}},
     "archive": {f"{SITE}/p0": "2026-12-15"}},
])
def test_more_damaged_statuses_are_read_past(config, tmp_path, damage):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}
    nights_with_copies(config, tmp_path, pages)
    status_path = tmp_path / "meetings" / "govoffice_status.json"
    status = json.loads(status_path.read_text())
    status.update(damage)
    status_path.write_text(json.dumps(status))
    nights_with_copies(config, tmp_path, pages)


def test_a_menu_with_no_pages_keeps_what_was_read(config, tmp_path):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}
    nights_with_copies(config, tmp_path, pages)
    status_path = tmp_path / "meetings" / "govoffice_status.json"
    before = json.loads(status_path.read_text())["snapshot"]
    nights_with_copies(config, tmp_path, {})
    assert json.loads(status_path.read_text())["snapshot"] == before


@pytest.mark.parametrize("second", [("December 22, 2026 Agenda Packet", "P.pdf")])
def test_a_file_still_listed_but_not_placed_keeps_its_meeting(config, tmp_path, second):
    # An agenda and its packet (two of a kind that day), or a relabel the reader can't date: still on the site, so
    # not taken down, however many passes.
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]})
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf"), second] if second[1] != "A.pdf"
             else [second]}
    for _ in range(4):
        store, _ = nights_with_copies(config, tmp_path, pages)
    meeting = next(m for m in store.values() if m["date"] == "2026-12-22")
    assert meeting["agenda_url"].endswith("A.pdf") and meeting["listed"] is True and meeting["agendas"]


def test_a_regular_meeting_with_a_hearings_file_isnt_special():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Planning Board", "kind": kind,
              "page_kinds": [kind]} for n, label, kind in [
        ("A", "December 1, 2026 Agenda", "agenda"), ("H", "December 1, 2026 Public Hearing Minutes", "minutes")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15))
    assert [(m["variant"], m["special"]) for m in found.values()] == [("", False)]


@pytest.mark.parametrize("label, special", [
    ("December 1, 2026 ZBA Agenda - Special Permit 12 Main St", False),
    ("Agenda 12/1/2026 Special Exception 5 Elm St", False), ("December 1, 2026 Special Meeting Agenda", True),
    ("Agenda 12/1/26 Special Permit Meeting", False), ("Emergency Management Committee Meeting Agenda 12/1/26", False),
])
def test_only_a_special_meeting_is_special(label, special):
    assert govoffice.document(label, "https://x.gov/uploads/a.pdf", "agenda", date(2026, 11, 20))["special"] is special


@pytest.mark.parametrize("label, cancelled", [
    ("December 8, 2026 Agenda - Hearing on Elm St variance cancelled", False),
    ("Zoom cancelled, in person only", False), ("Meeting is not cancelled", False),
    ("December 1, 2026 Workshop Agenda - CANCELLED", True), ("December 1, 2026 Agenda (CANCELLED)", True),
    ("CANCELLED-Agenda 12/1/26", True),
])
def test_a_cancellation_is_the_files_own_meetings(label, cancelled):
    assert govoffice.cancels(label, "") is cancelled


@pytest.mark.parametrize("label, url, day", [
    ("Minutes Nov 24-25, 2026", "a.pdf", "2026-11-24"),
    ("Budget Minutes", "Budget_Minutes_Nov_24-25_2026.pdf", "2026-11-24"),
])
def test_a_two_days_meeting_written_with_a_dash(label, url, day):
    assert govoffice.document(label, f"https://x.gov/uploads/{url}", "minutes", date(2026, 12, 15))["date"] == day


def test_abbreviations_and_numerals_arent_typos():
    from pipeline.fetch_govoffice_meetings import typo
    assert typo("Charlotte Park & Wildlifer Refuge Oversight Committee",
                "Charlotte Park and Wildlife Refuge Oversight Committee")
    assert not any(typo(a, b) for a, b in [("BOH", "BOS"), ("Fire District II Committee", "Fire District I Committee"),
                                           ("Ward A Committee", "Ward B Committee")])


def test_a_time_isnt_a_boards_initials():
    assert not govoffice.names_another("December 1, 2026 Agenda 6:30 PM SB_agenda", "Select Board",
                                       ["Select Board", "Parks Management"])


def test_an_upload_written_two_ways_is_one_address():
    assert govoffice.address("/vertical/Sites/{AB-cd}/uploads/x.pdf", "https://a.gov/") == \
        govoffice.address("/vertical/sites/%7bAB-cd%7d/uploads/x.pdf", "https://a.gov/")


def test_another_bodys_files_on_a_boards_page_arent_its():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Select Board", "kind": "minutes",
              "page_kinds": ["minutes"]} for n, label in [
        ("b", "Budget Committee Minutes 12/2/26"), ("h", "Minutes of the Board of Health 12/10/26"),
        ("s", "Select Board Minutes 12/1/26"), ("t", "Minutes 12/8/26")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board",))
    assert sorted(m["date"] for m in found.values()) == ["2026-12-01", "2026-12-08"]


def test_a_board_is_one_the_menu_names():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/a.pdf", "label": "December 1, 2026", "board": "Unapproved",
              "kind": "minutes", "page_kinds": ["minutes"]},
             {"url": "https://x.gov/uploads/b.pdf", "label": "Agenda 12/1/26", "board": "Board of Health - Septic",
              "kind": None, "page_kinds": [""]}]
    found, unrecognized = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board",))
    assert found == {} and len(unrecognized) == 2


@pytest.mark.parametrize("name, parents, board", [
    ("Unapproved Minutes", ["Select Board"], "Select Board"), ("Minutes and Audio", ["Select Board"], "Select Board"),
    ("Budget Workshop Agendas", ["Select Board"], None), ("Parks and Recreation Minutes", [], None),
    ("Conservation Minutes", ["Appointed Boards & Committees"], None), ("ZBA Agendas", ["Planning Board"], "ZBA"),
    ("Health Minutes", ["Select Board"], None), ("Elected Boards", [], None),
])
def test_a_menu_entrys_board_names_a_body(name, parents, board):
    assert govoffice.board_of({"name": name, "parents": parents}) == board


def test_a_menu_naming_one_board_twice_a_typo_apart_makes_one_meeting():
    from pipeline.fetch_govoffice_meetings import meetings_of
    boards = ("Park and Wildlife Refuge Committee", "Park & Wildlifer Refuge Committee")
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": "Agenda December 16, 2026", "board": b,
              "kind": "agenda", "page_kinds": ["agenda"]} for n, b in zip("ab", boards, strict=True)]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), boards)
    assert len(found) <= 1


@pytest.mark.parametrize("label, url, kind, near, year", [
    ("January 4", "a.pdf", "agenda", date(2027, 1, 10), 2026),
    ("January 4", "m.pdf", "minutes", date(2027, 1, 25), 2026),
    ("Agenda Item Request - due 12/22/26", "a.pdf", "agenda", date(2026, 12, 15), None),
    ("Agenda Submission Deadline 12/22/26", "a.pdf", "agenda", date(2026, 12, 15), None),
    ("December 1, 2026", "Warrant_12-1-26.pdf", "agenda", date(2026, 12, 15), None),
    ("December 1, 2026", "Memo.pdf", "agenda", date(2026, 12, 15), None),
    ("Minutes", "Scan_20261210.pdf", "minutes", date(2026, 12, 15), None),
    ("Agenda", "Agenda_posted_12-10-26_for_12-22-26.pdf", "agenda", date(2026, 12, 15), None),
    ("Minutes", "Minutes_Nov_3_10_2026.pdf", "minutes", date(2026, 12, 15), None),
])
def test_files_that_arent_a_meetings_of_that_day(label, url, kind, near, year):
    assert govoffice.document(label, f"https://x.gov/uploads/{url}", kind, near, year) is None


@pytest.mark.parametrize("label, url, board", [
    ("May 22, 2025", "Minutes05222025.pdf", "Selectboard"), ("July 17, 2025", "Selectboard_07172025.pdf", "Selectboard"),
    ("February 19, 2026", "Select_Board_02-19-2026.pdf", "Selectboard"),
])
def test_a_file_named_for_its_board_and_day_is_its_pages_kind(label, url, board):
    assert govoffice.document(label, f"https://x.gov/uploads/{url}", "minutes", date(2026, 12, 15), board=board)


def test_a_cancellation_beside_another_meeting_isnt_told():
    assert not govoffice.cancels("Agenda 12/22/26 - Regular Meeting CANCELLED, Special Meeting at 6 PM", "")


def test_a_hearing_added_to_an_agenda_is_the_meetings():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Select Board", "kind": "agenda",
              "page_kinds": ["agenda"]} for n, label in [
        ("A", "December 1, 2026 Agenda"), ("R", "Revised Agenda December 1, 2026 - Public Hearing added")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 11, 20))
    # (The revised agenda's label says more than an agenda's would, "Public Hearing added": it's left out, and the
    # first agenda is the meeting's.)
    assert [(m["variant"], m["agenda"]["url"][-5:]) for m in found.values()] == [("", "A.pdf")]


def test_a_draft_taken_back_isnt_saved_again(config, tmp_path):
    class Versions(FakeSite):
        def get(self, url):
            response = super().get(url)
            if "/uploads/" in url:
                response = FakeResponse(self.pdf + f"\n% {url.rsplit('/', 1)[-1]}\n".encode())
                response.url, response.status_code = url, 200
            return response

    d, a = ("December 1, 2026 Draft Minutes", "D.pdf"), ("December 1, 2026 Approved Minutes", "AP.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [d]}, site=Versions)
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [d, a]}, site=Versions)
    store, client = nights_with_copies(config, tmp_path, {"Select Board Minutes": [d]}, site=Versions)
    meeting = next(iter(store.values()))
    assert meeting["minutes"][-1]["source_url"].endswith("D.pdf") and not any(u.endswith("D.pdf") for u in client.urls)


@pytest.mark.parametrize("label", [
    "ZBA Agenda December 3, 2026", "Conservation Agenda December 9, 2026", "Planning Agenda December 11, 2026",
    "ATM Minutes June 13, 2026", "Annual Town Mtg Minutes March 7, 2026", "Regional Planning Commission Agenda 12/2/26",
])
def test_another_bodys_file_by_any_name_isnt_the_pages(label):
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/f.pdf", "label": label, "board": "Select Board", "kind": "agenda",
              "page_kinds": ["agenda"]}]
    menu = ("Select Board", "Planning Board", "Conservation Commission", "Planning Commission")
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), menu)
    assert found == {}


@pytest.mark.parametrize("label, board", [
    ("CCC Meeting Minutes for August 26, 2025", "Conservation Commission"),
    ("CPWR Agenda and Meeting Notice June 17, 2025", "Charlotte Park and Wildlife Refuge Oversight Committee"),
    ("Listers Agenda March 17, 2025", "Board of Lister's Assessors"),
    ("Combined Selectboard Agenda and Packet for August 11, 2025", "Selectboard"),
])
def test_a_boards_own_names_are_its(label, board):
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/f.pdf", "label": label, "board": board, "kind": "agenda",
              "page_kinds": ["agenda"]}]
    # (Charlotte's menu writes "CCC" itself: the site's initials.)
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), (board, "Select Board"), frozenset({"CCC"}),
                           town="Charlotte")
    assert len(found) == 1


@pytest.mark.parametrize("label, cancelled", [
    ("Agenda December 22, 2026 - Public Hearing (CANCELLED)", False), ("Agenda January 5, 2027 - Interviews (cancelled)", False),
    ("Agenda December 29, 2026 - Site Walk - Cancelled", False), ("Select Board Agenda December 22, 2026 - CANCELLED", True),
])
def test_a_cancelled_part_isnt_the_meeting(label, cancelled):
    assert govoffice.cancels(label, "", "Select Board") is cancelled


def test_a_hearings_cancellation_isnt_the_regular_meetings():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Planning Board", "kind": kind,
              "page_kinds": [kind]} for n, label, kind in [
        ("H", "Public Hearing Agenda December 1, 2026 - CANCELLED", "agenda"), ("M", "December 1, 2026 Minutes", "minutes")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Planning Board",))
    assert [m["cancelled"] for m in found.values()] == [False]


def test_last_januarys_file_read_near_this_january_is_never_taken(config, tmp_path):
    pages = {"Select Board Agendas": [("January 7, 2026 Agenda", "A.pdf")]}
    store, _ = nights_with_copies(config, tmp_path, pages, now=datetime(2027, 1, 4, 7, tzinfo=TZ))
    assert linking(store, "A.pdf") == []
    store, _ = nights_with_copies(config, tmp_path, pages, now=datetime(2027, 4, 4, 7, tzinfo=TZ))
    assert linking(store, "A.pdf") == []


def test_the_select_boards_names_are_one_board():
    from pipeline.fetch_govoffice_meetings import one_board
    pages = [{"board": "Select Board", "kind": "agenda"}, {"board": "Board of Selectmen", "kind": "minutes"}]
    assert one_board(pages)


@pytest.mark.parametrize("label, url, special", [
    ("Special Select Board Meeting Agenda December 1, 2026", "a.pdf", True),
    ("Agenda", "2026-02-10_agenda_sp_mtg.pdf", True), ("December 1, 2026 Special Permit Meeting Agenda", "a.pdf", False),
])
def test_a_special_meeting_named_with_its_board(label, url, special):
    doc = govoffice.document(label, f"https://x.gov/uploads/{url}", "agenda", date(2026, 11, 20), board="Select Board")
    assert doc["special"] is special


def test_a_label_and_file_naming_different_kinds_are_neither():
    assert govoffice.document("December 1, 2026 Minutes", "https://x.gov/uploads/SB_Agenda_12-01-26.pdf", "minutes",
                              date(2026, 12, 15)) is None


def test_a_posting_day_isnt_the_meetings():
    assert govoffice.document("Selectboard Agenda", "https://x.gov/uploads/SB_Agenda_posted_11-24-26.pdf", "agenda",
                              date(2026, 12, 15)) is None


def test_a_file_two_boards_pages_list_is_neither(config, tmp_path):
    joint = ("Joint Select Board and Planning Board Minutes December 1, 2026", "J.pdf")
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [joint], "Planning Board Minutes": [joint]})
    assert linking(store, "J.pdf") == []


def test_a_sites_own_link_takes_its_scheme():
    assert govoffice.address("http://x.gov/index.asp?SEC=1", "https://x.gov/") == "https://x.gov/index.asp?SEC=1"


def test_a_file_a_later_pass_takes_for_neither_leaves_its_meeting(config, tmp_path):
    # A joint meeting's minutes on one board's page first, then on both: neither's, and unlinked.
    joint = ("Joint Meeting Minutes December 1, 2026", "J.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [joint], "Planning Board Minutes": []})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [joint], "Planning Board Minutes": [joint]})
    assert linking(store, "J.pdf") == []


def test_an_upcoming_agenda_relabelled_postponed_leaves_its_meeting(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]})
    # (Its page, with no dated file now, is taken as it was for two nights.)
    for _ in range(3):
        store, _ = nights_with_copies(config, tmp_path,
                                      {"Select Board Agendas": [("December 22, 2026 Agenda - POSTPONED", "A.pdf")]})
    meeting = next(m for m in store.values() if m["date"] == "2026-12-22")
    assert not meeting.get("agenda_url") and meeting["listed"] is False


def test_a_board_renamed_keeps_its_meetings(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Board of Selectmen Minutes": [("December 1, 2026", "M1.pdf")]})
    store, client = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "M1.pdf")]})
    assert len(store) == 1 and next(iter(store.values()))["listed"] is True
    assert not any(u.endswith("M1.pdf") for u in client.urls)


@pytest.mark.parametrize("label", ["ConCom Minutes December 2, 2026", "Broadband Minutes December 2, 2026",
                                   "Dec 1 2026 Agenda - Special Meeting to follow", "Warrant Committee Minutes 12/2/26",
                                   "December 10, 2026 Agenda (Special Meeting at 5pm, Regular at 6)"])
def test_a_label_saying_more_than_an_agendas_is_left_out(label):
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/f.pdf", "label": label, "board": "Select Board", "kind": "agenda",
              "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board", "Conservation Commission"), town="Alna")
    assert found == {}


@pytest.mark.parametrize("label, url", [("ZBA_Agenda_12-10-26.pdf", "ZBA_Agenda_12-10-26.pdf"),
                                        ("December 10, 2026", "ZBA_Agenda_12-10-26.pdf")])
def test_initials_in_a_file_name_name_another_body(label, url):
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{url}", "label": label, "board": "Planning Board", "kind": "agenda",
              "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board", "Planning Board"))
    assert found == {}


def test_an_abbreviation_two_boards_share_is_neither():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/f.pdf", "label": "December 1, 2026 Agenda", "board": "CC", "kind": "agenda",
              "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Conservation Commission", "Cemetery Commission"))
    assert found == {}


def test_this_januarys_agenda_read_in_december_is_never_taken(config, tmp_path):
    pages = {"Select Board Agendas": [("January 7, 2026 Agenda", "A.pdf")]}
    store, _ = nights_with_copies(config, tmp_path, pages, now=datetime(2026, 12, 20, 7, tzinfo=TZ))
    assert linking(store, "A.pdf") == []


def test_a_hearings_cancelled_agenda_alone_is_the_hearings():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/H.pdf", "label": "Public Hearing Agenda December 22, 2026 - CANCELLED",
              "board": "Planning Board", "kind": "agenda", "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Planning Board",))
    assert [(m["variant"], m["cancelled"]) for m in found.values()] == [("hearing", True)]


def test_a_special_agenda_and_plain_minutes_that_day_are_neither():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}.pdf", "label": label, "board": "Select Board", "kind": kind,
              "page_kinds": [kind]} for n, label, kind in [
        ("S", "Special Meeting Agenda December 1, 2026", "agenda"), ("M", "December 1, 2026 Minutes", "minutes")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board",))
    assert found == {}


def test_two_meetings_minutes_together_arent_one_days():
    assert govoffice.document("Minutes December 1 & 8, 2026", "https://x.gov/uploads/m.pdf", "minutes",
                              date(2026, 12, 15)) is None


def test_a_page_taken_as_it_was_gives_no_file_a_new_meeting(config, tmp_path):
    joint = ("December 1, 2026 Minutes", "J.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [joint], "Planning Board Minutes": [joint]})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [], "Planning Board Minutes": []})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 8, 2026 Minutes", "K.pdf")],
                                                     "Planning Board Minutes": []})
    assert linking(store, "J.pdf") == []


def test_an_upcoming_agenda_relabelled_past_telling_leaves_its_meeting_listed(config, tmp_path):
    # Its label now gives two days: unlinked (which day's it is can't be told), the meeting still listed (it may
    # still be held).
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf"),
                                                                   ("December 29, 2026 Agenda", "B.pdf")]})
    for _ in range(3):
        store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": [
            ("December 22, 2026 Agenda - revised 12/18/2026", "A.pdf"), ("December 29, 2026 Agenda", "B.pdf")]})
    meeting = next(m for m in store.values() if m["date"] == "2026-12-22")
    assert not meeting.get("agenda_url") and meeting["listed"] is True


@pytest.mark.parametrize("label", ["RPC Minutes December 1, 2026", "CCRPC Minutes December 1, 2026",
                                   "HPC Agenda December 1, 2026"])
def test_initials_ending_in_a_boards_arent_its(label):
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/f.pdf", "label": label, "board": "Planning Commission", "kind": "minutes",
              "page_kinds": ["minutes"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Planning Commission", "Select Board"),
                           town="Charlotte")
    assert found == {}


def test_two_boards_meetings_that_day_stay_two(config, tmp_path):
    pages = {"ZBA Agendas": [("December 1, 2026 Agenda", "ZBA_A.pdf")],
             "Board of Assessors Agendas": [("December 1, 2026 Agenda", "BOA_A.pdf")]}
    store, _ = nights_with_copies(config, tmp_path, pages)
    assert len(linking(store, "BOA_A.pdf")) <= 1 and not any(
        m["body"] == "ZBA" and (m.get("agenda_url") or "").endswith("BOA_A.pdf") for m in store.values())


def test_a_board_added_to_the_menu_leaves_past_meetings_their_files(config, tmp_path):
    minutes = ("January 6, 2026 Budget Meeting Minutes", "M.pdf")
    nights_with_copies(config, tmp_path, {"Selectboard Minutes": [minutes]}, now=datetime(2026, 3, 1, 7, tzinfo=TZ))
    store, _ = nights_with_copies(config, tmp_path, {"Selectboard Minutes": [minutes], "Budget Committee Minutes": []},
                                  now=datetime(2026, 3, 1, 7, tzinfo=TZ))
    meeting = next(iter(store.values()))
    assert meeting["minutes_url"].endswith("M.pdf") and meeting["listed"] is True


@pytest.mark.parametrize("name, follows", [("2026 Meeting Packets", False), ("2026 Warrants", False), ("2026", True),
                                           ("2026 Meetings", True), ("2026 Minutes", True)])
def test_a_years_page_of_something_else_isnt_followed(name, follows):
    assert govoffice.follows(name, "2025-01-01", "Select Board") is follows


@pytest.mark.parametrize("label, kind, near, year", [
    ("March 2, 2026 Agenda", "agenda", date(2027, 2, 25), 2027),
    ("March 2", "minutes", date(2027, 3, 10), 2026),
    ("Tuesday, December 2, 2026 Agenda", "agenda", date(2026, 11, 20), None),
])
def test_a_day_that_cant_be_told(label, kind, near, year):
    assert govoffice.document(label, "https://x.gov/uploads/a.pdf", kind, near, year) is None


def test_minutes_of_last_year_on_this_years_page_are_its():
    doc = govoffice.document("PB 2025 02 03.pdf", "https://x.gov/uploads/PB_2025_02_03.pdf", "minutes",
                             date(2026, 12, 15), 2026, {"PB"}, None, "Planning Board")
    assert doc["date"] == "2025-02-03"


@pytest.mark.parametrize("url, special", [("SM_Minutes_12-01-26.pdf", False), ("BOS_SM_agenda_12-01-26.pdf", True)])
def test_sm_is_special_after_the_boards_initials(url, special):
    doc = govoffice.document("December 1, 2026", f"https://x.gov/uploads/{url}", "minutes", date(2026, 12, 15),
                             board="Board of Selectmen")
    assert doc is None or doc["special"] is special


def test_a_site_visit_with_its_subject_is_its_own_meeting():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/Knotweed_Site_Visits_Minutes_4_29_25.pdf",
              "label": "April 29, 2025 Knotweed_Site_Visits", "board": "Planning Board",
              "kind": "minutes", "page_kinds": ["minutes"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Planning Board",))
    assert [m["variant"] for m in found.values()] == ["site visit"]


def test_one_file_name_on_two_boards_pages_is_neither(config, tmp_path):
    pages = {"Select Board Agendas": [("July 17, 2025", "Agenda_07172025_(1).pdf")],
             "Planning Board Agendas": [("July 17, 2025", "Agenda_07172025.pdf")]}
    store, _ = nights_with_copies(config, tmp_path, pages, now=datetime(2025, 7, 10, 7, tzinfo=TZ))
    assert store == {} or not any(m.get("agenda_url") for m in store.values())


def test_generic_names_on_two_boards_pages_leave_past_meetings_their_files(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 1, 2026 Agenda", "Agenda.pdf")],
                                          "Planning Board Agendas": []})
    store, _ = nights_with_copies(config, tmp_path, {
        "Select Board Agendas": [("December 1, 2026 Agenda", "Agenda.pdf")],
        "Planning Board Agendas": [("December 8, 2026 Agenda", "Agenda(1).pdf")]})
    assert linking(store, "/Agenda.pdf") == [("2026-12-01", "agenda")]


def test_a_file_whose_twin_gives_another_day_is_neither(config, tmp_path):
    pages = {"Select Board Minutes": [("September 9, 2025 Meeting Minutes", "9_-_September_9_2025_Meeting_Minutes.pdf"),
                                      ("September 8, 2025", "9_-_September_9_2025_Meeting_Minutes(1).pdf")]}
    store, _ = nights_with_copies(config, tmp_path, pages, now=datetime(2025, 11, 1, 7, tzinfo=TZ))
    assert not any(m.get("minutes_url") for m in store.values())


@pytest.mark.parametrize("item, label, kind, taken", [
    ("Selectboard January 12 Meeting", "1_22_2025 DRAFT SELECTBOARD MINUTES", "minutes", False),
    ("Selectboard January 12 Meeting", "December 22, 2025 Selectboard Minutes", "minutes", True),
    ("Planning Board Meeting December 8, 2026", "December 1, 2026 Agenda", "agenda", False),
    ("Planning Board Meeting December 8, 2026", "December 8, 2026 Agenda", "agenda", True),
])
def test_a_calendar_items_files_fit_its_day(item, label, kind, taken):
    from pipeline.fetch_govoffice_meetings import fits_item
    doc = govoffice.document(label, "https://x.gov/uploads/f.pdf", kind, date(2026, 12, 15))
    assert doc and fits_item(doc, item) is taken


def test_a_folder_named_for_another_boards_initials_is_that_boards():
    from pipeline.fetch_govoffice_meetings import folder_entry
    page = {"url": "https://x.gov/pb", "board": "Planning Board", "kind": "agenda", "names": ["Planning Board"]}
    assert folder_entry(page, {"url": "https://x.gov/f", "name": "ZBA Agendas"})["board"] == "ZBA"
    assert folder_entry(page, {"url": "https://x.gov/f", "name": "PB Agendas"})["board"] == "Planning Board"


def test_the_towns_initial_before_a_boards_is_its_only_as_the_menu_writes_it():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/f.pdf", "label": "RPC Agenda December 10, 2026", "board": "Planning Commission",
              "kind": "agenda", "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 1), ("Planning Commission",), town="Rutland")
    assert found == {}


def test_a_hearing_held_at_the_meeting_is_one_meeting(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Planning Board Agendas": [("Public Hearing Agenda December 1, 2026", "H.pdf")],
                                          "Planning Board Minutes": []}, now=datetime(2026, 11, 25, 7, tzinfo=TZ))
    store, _ = nights_with_copies(config, tmp_path, {
        "Planning Board Agendas": [("Public Hearing Agenda December 1, 2026", "H.pdf")],
        "Planning Board Minutes": [("December 1, 2026", "M.pdf")]})
    assert [(m.get("variant"), m.get("listed")) for m in store.values()] == [(None, True)]


def test_a_joint_file_on_both_boards_pages_leaves_its_meeting_listed(config, tmp_path):
    m = ("December 1, 2026 Minutes", "Minutes_12-01-26.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [m], "Planning Board Minutes": []})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [m], "Planning Board Minutes": [m]})
    meeting = next(iter(store.values()))
    assert not meeting.get("minutes_url") and meeting["listed"] is True


@pytest.mark.parametrize("page, variant", [("Board of Selectmen Executive Session Minutes", "executive session"),
                                           ("Select Board Workshop Minutes", "workshop")])
def test_a_pages_name_says_its_kind_of_meeting(config, tmp_path, page, variant):
    store, _ = nights_with_copies(config, tmp_path, {page: [("October 6, 2026", "10-06-26.pdf")]})
    assert [m.get("variant") for m in store.values()] == [variant]


def test_a_board_renamed_on_the_menu_keeps_its_meetings(config, tmp_path):
    files = [("December 1, 2026 Minutes", "PB_12-01-26.pdf"), ("November 3, 2026 Minutes", "PB_11-03-26.pdf")]
    nights_with_copies(config, tmp_path, {"Planning Board Minutes": files})
    store, client = nights_with_copies(config, tmp_path, {"Planning & Zoning Board Minutes": files})
    assert len(store) == 2 and all(m["listed"] for m in store.values())


def test_an_agendas_slipped_year_any_month_is_never_taken(config, tmp_path):
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": [("March 2, 2026 Agenda", "SB_Agenda.pdf")]},
                                  now=datetime(2027, 2, 25, 7, tzinfo=TZ))
    assert linking(store, "SB_Agenda.pdf") == []


def test_no_meeting_is_no_meetings_agenda():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/a.pdf", "label": "December 22, 2026 Agenda - No Meeting",
              "board": "Select Board", "kind": "agenda", "page_kinds": ["agenda"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board",))
    assert found == {}


def test_a_date_alone_beside_another_boards_file_that_day_is_neither():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}", "label": label, "board": "Select Board", "kind": "minutes",
              "page_kinds": ["minutes"]} for n, label in [
        ("Aug_10_2026.pdf", "August 10, 2026"), ("Planning_Board_Minutes_8_10_26.pdf", "Planning Board Minutes 8/10/26")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board", "Planning Board"))
    assert found == {}


@pytest.mark.parametrize("name", ["Bills 2026", "Memos 2026", "Votes 2026", "Audit 2026"])
def test_a_year_item_named_for_something_else_isnt_followed(name):
    assert not govoffice.follows(name, "2025-01-01", "Select Board")


def test_a_label_starting_updated_keeps_its_kind():
    assert govoffice.document("Updated Minutes December 1, 2026", "https://x.gov/uploads/SB_Agenda_12-01-26.pdf",
                              "minutes", date(2026, 12, 15)) is None


def test_an_agenda_and_minutes_with_the_same_bytes_are_neither(config, tmp_path):
    pages = {"Select Board Agendas": [("December 1, 2026 Agenda", "A.pdf")],
             "Select Board Minutes": [("December 1, 2026 Minutes", "A(1).pdf")]}

    class Same(FakeSite):
        def get(self, url):
            response = super().get(url)
            if "/uploads/" in url:
                response = FakeResponse(self.pdf)
                response.url, response.status_code = url, 200
            return response

    for _ in range(2):
        store, _ = nights_with_copies(config, tmp_path, pages, site=Same)
    meeting = next(iter(store.values()))
    assert not meeting.get("agenda_url") and not meeting.get("minutes_url")


@pytest.mark.parametrize("name, variant", [
    ("Zoning Board of Appeals Agendas, Minutes and Hearings", ""), ("Select Board Workshops & Agendas", ""),
    ("Select Board Regular & Special Meeting Agendas", ""), ("Planning Board Minutes (incl. Site Visits)", ""),
    ("Special Education Advisory Council Minutes", ""), ("Select Board Workshop Agendas", "workshop"),
])
def test_a_pages_kind_of_meeting_only_as_its_subject(name, variant):
    from pipeline.fetch_govoffice_meetings import page_variant
    assert page_variant({"name": name}) == variant


@pytest.mark.parametrize("label, moved", [
    ("December 22, 2026 Agenda (rescheduled from December 15)", False), ("Agenda - meeting moved to the Fire Station", False),
    ("Agenda (Public Hearing postponed)", False), ("December 22, 2026 Agenda - POSTPONED", True),
    ("Agenda - Rescheduled to 1/5/27", True),
])
def test_only_a_meeting_moved_off_its_day_is_moved(label, moved):
    assert govoffice.moved_off(label) is moved


def test_a_town_meetings_item_on_a_boards_page_isnt_the_boards():
    from pipeline.fetch_govoffice_meetings import item_pages
    page = {"url": "https://x.gov/index.asp?SEC=1", "name": "Select Board Minutes", "board": "Select Board",
            "kind": "minutes"}
    text = '<html><main><a href="/index.asp?SEC=1&DE=2">Annual Town Meeting 2026</a></main></html>'
    assert item_pages(text, page, "2025-01-01") == []


def test_a_november_day_on_a_years_page_isnt_dated_by_it():
    assert govoffice.document("December 16", "https://x.gov/uploads/Minutes.pdf", "minutes", date(2026, 12, 20),
                              2026) is None


def test_another_boards_transcript_that_day_keeps_a_date_alone_out():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": f"https://x.gov/uploads/{n}", "label": label, "board": "Select Board", "kind": "minutes",
              "page_kinds": ["minutes"]} for n, label in [
        ("Mar_9_2026.pdf", "March 9, 2026"), ("03_09_2026_PB_Meeting_Transcript.pdf", "03 09 2026 PB Meeting Transcript")]]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board", "Planning Board"))
    assert found == {}


def test_a_past_file_relabelled_to_another_day_leaves_its_meeting(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "SB_Minutes_12-01-26.pdf"),
                                                                   ("December 3, 2026", "SB_Minutes_12-03-26.pdf")]})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [
        ("December 8, 2026", "SB_Minutes_12-01-26.pdf"), ("December 3, 2026", "SB_Minutes_12-03-26.pdf")]})
    assert linking(store, "SB_Minutes_12-01-26.pdf") == []


@pytest.mark.parametrize("damage", [
    {"cursors": {f"{SITE}/p0": {"stack": [], "asked": [], "files": {"u": {"url": "u", "label": "l", "board": "b",
                                                                          "page_kinds": []}}}}},
    {"snapshot": {f"{SITE}/p0": {"files": [{"url": "u", "label": "l", "board": "b", "kind": None, "year": None,
                                            "page_kinds": [], "item": ["x"]}]}}},
])
def test_a_status_missing_a_files_parts_is_read_past(config, tmp_path, damage):
    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")]}
    nights_with_copies(config, tmp_path, pages)
    status_path = tmp_path / "meetings" / "govoffice_status.json"
    status = json.loads(status_path.read_text())
    status.update(damage)
    status_path.write_text(json.dumps(status))
    nights_with_copies(config, tmp_path, pages)


def test_a_boards_page_under_both_lists_has_neither_kind():
    home = ('<html><nav><ul><li><a href="/agendas">Meeting Agendas</a><ul><li><a href="/pb">Planning Board</a></li></ul>'
            '</li><li><a href="/minutes">Meeting Minutes</a><ul><li><a href="/pb">Planning Board</a></li></ul></li></ul>'
            '</nav></html>')
    pages = govoffice.document_pages(govoffice.menu(home, "https://x.gov/"), "2025-01-01")
    assert [p["kind"] for p in pages if p["url"].endswith("/pb")] == [None]


@pytest.mark.parametrize("label", ["Minutes - approved December 1, 2026", "Minutes (Adopted 12/1/26)",
                                   "Agenda (filed 12-3-26)"])
def test_the_day_its_approved_or_filed_isnt_its_meetings(label):
    assert govoffice.document(label, "https://x.gov/uploads/SB_Minutes.pdf", None, date(2026, 12, 15)) is None


def test_an_items_postponement_doesnt_move_the_meeting():
    assert not govoffice.moved_off("December 17, 2026 Agenda - Smith site plan hearing postponed to 1/7/27")


def test_a_file_moved_to_another_boards_page_doesnt_rename_its_meeting(config, tmp_path):
    x = ("December 1, 2026 Minutes", "X.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [x], "Planning Board Minutes": []})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [], "Planning Board Minutes": [x]})
    assert {m["body"] for m in store.values()} >= {"Select Board"}


@pytest.mark.parametrize("label, url", [("Selectboard Minutes", "Scan2026-12-10_1015.pdf"),
                                        ("Agenda", "Agenda_rev_12-10-26.pdf")])
def test_a_scan_or_revision_day_isnt_its_meetings(label, url):
    assert govoffice.document(label, f"https://x.gov/uploads/{url}", None, date(2026, 12, 15)) is None


def test_an_executive_sessions_minutes_are_never_the_meetings():
    from pipeline.fetch_govoffice_meetings import meetings_of
    files = [{"url": "https://x.gov/uploads/A.pdf", "label": "December 1, 2026 Agenda", "board": "Select Board",
              "kind": "agenda", "page_kinds": ["agenda"]},
             {"url": "https://x.gov/uploads/E.pdf", "label": "December 1, 2026 Executive Session Minutes",
              "board": "Select Board", "kind": "minutes", "page_kinds": ["minutes"]}]
    found, _ = meetings_of(files, "2025-01-01", date(2026, 12, 15), ("Select Board",))
    assert sorted(m["variant"] for m in found.values()) == ["", "executive session"]


def test_a_meeting_back_on_isnt_left_cancelled(config, tmp_path):
    c = ("December 17, 2026 Agenda - CANCELLED", "C.pdf")
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [c]})
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": [c, ("December 17, 2026 Agenda", "A.pdf")]})
    meeting = next(iter(store.values()))
    assert meeting["status"] != "cancelled" and not (meeting.get("agenda_url") or "").endswith("C.pdf")


def test_a_misdated_file_replaced_leaves_no_phantom(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 2, 2026 Minutes", "SB_Minutes.pdf"),
                                                                   ("November 3, 2026 Minutes", "SB_Minutes_Nov.pdf")]})
    fixed = {"Select Board Minutes": [("December 1, 2026 Minutes", "SB_Minutes_corrected.pdf"),
                                      ("November 3, 2026 Minutes", "SB_Minutes_Nov.pdf")]}
    for _ in range(3):
        store, _ = nights_with_copies(config, tmp_path, fixed)
    phantom = next(m for m in store.values() if m["date"] == "2026-12-02")
    assert not phantom.get("minutes_url") and phantom["listed"] is False


@pytest.mark.parametrize("agendas, minutes", [("Board of Health", "Health Board"), ("Board of Appeals", "Zoning Board of Appeals"),
                                              ("Conservation Commission", "Conservation Comm."),
                                              ("Recreation Committee", "Rec Committee")])
def test_a_board_named_two_ways_on_its_two_pages_is_one(agendas, minutes):
    from pipeline.fetch_govoffice_meetings import one_board
    assert one_board([{"board": agendas, "kind": "agenda"}, {"board": minutes, "kind": "minutes"}])


@pytest.mark.parametrize("label, url, near", [
    ("Agenda", "Agenda_12_1_2026_and_12_8_2026.pdf", date(2026, 12, 15)),
    ("Minutes 11/3 and 11/17/2026", "m.pdf", date(2026, 12, 15)),
    ("Agenda Mon 12/1/2026", "a.pdf", date(2026, 11, 20)),
])
def test_more_days_that_cant_be_told(label, url, near):
    assert govoffice.document(label, f"https://x.gov/uploads/{url}", None, near) is None


def test_a_broken_item_doesnt_hold_its_page_back_for_good(config, tmp_path):
    class Broken(FakeSite):
        def __init__(self, pages):
            super().__init__(pages)
            self.pages[f"{SITE}/p0"] = self.pages[f"{SITE}/p0"].replace(
                "</main>", '<ul><li><a href="/item2026">2026</a></li></ul></main>')

        def get(self, url):
            if url.endswith("/item2026"):
                raise FetchError(f"{url}: HTTP 403", 403)
            return super().get(url)

    for n in range(4):
        files = [("December 22, 2026 Agenda", "A.pdf")] + ([("December 29, 2026 Agenda", "B.pdf")] if n else [])
        store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": files}, site=Broken)
    assert linking(store, "B.pdf") == [("2026-12-29", "agenda")]


def test_an_unreadable_file_isnt_asked_for_again(config, tmp_path):
    class Doc(FakeSite):
        def get(self, url):
            if url.endswith(".doc"):
                self.urls.append(url)
                return FakeResponse(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 old word file")
            return super().get(url)

    pages = {"Select Board Minutes": [("December 1, 2026 Minutes", "M.doc")]}
    asked = []
    for _ in range(3):
        _, client = nights_with_copies(config, tmp_path, pages, site=Doc)
        asked.append(sum(u.endswith(".doc") for u in client.urls))
    assert asked[1:] == [0, 0]


def test_a_past_agenda_a_page_of_upcoming_ones_drops_stays(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 8, 2026 Agenda", "A.pdf"),
                                                                   ("December 22, 2026 Agenda", "B.pdf")]})
    for _ in range(4):
        store, _ = nights_with_copies(config, tmp_path, {"Select Board Agendas": [("December 22, 2026 Agenda", "B.pdf")]})
    held = next(m for m in store.values() if m["date"] == "2026-12-08")
    assert held["agenda_url"].endswith("A.pdf") and held["listed"] is True and held["agendas"]


def test_a_top_page_refused_every_night_doesnt_stop_the_site(config, tmp_path):
    class Members(FakeSite):
        def get(self, url):
            if url.endswith("/p1"):
                raise FetchError(f"{url}: HTTP 403", 403)
            return super().get(url)

    pages = {"Select Board Agendas": [("December 22, 2026 Agenda", "A.pdf")], "Members Only Minutes": []}
    for _ in range(5):
        store, _ = nights_with_copies(config, tmp_path, pages, site=Members)
    assert linking(store, "A.pdf") == [("2026-12-22", "agenda")]


def test_one_boards_two_pages_giving_two_days_are_neither(config, tmp_path):
    store, _ = nights_with_copies(config, tmp_path, {"Select Board Minutes": [("December 1, 2026", "X.pdf")],
                                                     "2026 Select Board Minutes": [("December 8, 2026", "X.pdf")]})
    assert linking(store, "X.pdf") == []


def test_a_hearings_agenda_doesnt_take_the_meetings_own(config, tmp_path):
    nights_with_copies(config, tmp_path, {"Planning Board Agendas": [("December 1, 2026 Agenda", "R.pdf"),
                                                                     ("December 1, 2026 Public Hearing Agenda", "H.pdf")],
                                          "Planning Board Minutes": []}, now=datetime(2026, 11, 25, 7, tzinfo=TZ))
    store, _ = nights_with_copies(config, tmp_path, {
        "Planning Board Agendas": [("December 1, 2026 Public Hearing Agenda", "H.pdf")],
        "Planning Board Minutes": [("December 1, 2026 Minutes", "M.pdf")]})
    regular = next(m for m in store.values() if not m.get("variant"))
    assert regular["agenda_url"].endswith("R.pdf") and any(m.get("variant") == "hearing" for m in store.values())


@pytest.mark.parametrize("label", ["Agenda 12-22 & 12-29-2026", "Agenda 12.22 & 12.29.26", "Minutes 11-3 & 11-17-2026"])
def test_two_days_with_dashes_or_dots_cant_be_told(label):
    assert govoffice.document(label, "https://x.gov/uploads/a.pdf", None, date(2026, 12, 15)) is None
