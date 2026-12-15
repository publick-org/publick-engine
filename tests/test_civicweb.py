"""A city's meetings from its CivicWeb portal, Diligent Community under its older name: Hartford's list of
meetings and the City Council's documents of November 9, 2026 (tests/fixtures/civicweb_hartford.json,
civicweb_documents.json), saved and trimmed. Read as a school district's Diligent Community portal is
(tests/test_diligent.py), as the city's own meetings, beside a district's portal."""

import copy
import json
from datetime import datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeCivicWeb, FakeDiligent

from pipeline import civicweb, diligent, fetch_civicweb_meetings, fetch_diligent_meetings, meeting_sources
from pipeline.http import FetchError
from pipeline.meeting_store import load_store

NOW = datetime(2026, 11, 20, 7, 0, tzinfo=TZ)
BASE = FakeCivicWeb.BASE


def hartford() -> dict:
    """[civicweb_meetings] as Hartford's config would have it."""
    return {"page_url": f"{BASE}/Portal/", "source_name": "City of Hartford", "since": "2025-12-01",
            "bodies": {"City Council": "Court of Common Council",
                       "Civilian Police Review Board": "Civilian Police Review Board",
                       "Labor, Education, Workforce & Youth Development Committee":
                           "Labor, Education, Workforce and Youth Development Committee",
                       "Health & Human Services Committee": "Health and Human Services Committee",
                       "Redevelopment Agency": "Redevelopment Agency"}}


@pytest.fixture
def city(config):
    town = copy.deepcopy(config)
    town["civicweb_meetings"] = hartford()
    return town


def run(town, tmp_path, client=None, now=NOW):
    client = client or FakeCivicWeb()
    status = fetch_civicweb_meetings.run(town, client, tmp_path, now=now)
    return status, load_store(tmp_path), client


# ---- The list of meetings -------------------------------------------------------------------

def test_listing_hartford():
    found, unrecognized = diligent.parse_listing(json.loads((FIXTURES / "civicweb_hartford.json").read_text()),
                                                 hartford())
    by_id = {m["id"]: m for m in found}
    council = by_id[18595]
    assert council["body"] == "Court of Common Council" and council["date"] == "2026-11-09"
    assert council["start_time"] == "19:00" and council["status"] == "scheduled" and council["published"]
    upcoming = by_id[18639]
    assert upcoming["body"] == "Court of Common Council" and not upcoming["published"]
    assert by_id[18598]["body"] == "Civilian Police Review Board"
    assert unrecognized == []


@pytest.mark.parametrize("meeting_id, body", [
    # "Cancelation Labor, Education, ...": the word first, nothing setting it apart.
    (18341, "Labor, Education, Workforce and Youth Development Committee"),
    (17019, "Redevelopment Agency"),
    # "*CANCELLED* Health & Human Services Committee", as parse_name() reads it.
    (18555, "Health and Human Services Committee"),
])
def test_a_meeting_renamed_cancelled(meeting_id, body):
    found, _ = diligent.parse_listing(json.loads((FIXTURES / "civicweb_hartford.json").read_text()), hartford())
    meeting = next(m for m in found if m["id"] == meeting_id)
    assert meeting["status"] == "cancelled" and meeting["body"] == body


@pytest.mark.parametrize("name, cancelled", [
    ("Cancelation Labor, Education, Workforce & Youth Development Committee", True),
    ("Cancellation Finance Committee", True),
    ("Cancel Hartford's Redevelopment Agency", True),
    ("CANCELED-Zoning Board of Appeals", True),
    ("Cancer Awareness Commission", False),
    ("Licensing Board - License Cancellation", False),
])
def test_cancel_lead(name, cancelled):
    assert bool(diligent.CANCEL_LEAD.match(name)) is cancelled


# ---- A meeting's documents ------------------------------------------------------------------

def test_documents_as_the_list_itself():
    listing = json.loads((FIXTURES / "civicweb_documents.json").read_text())
    assert diligent.document_list(listing) == listing
    assert diligent.document_list({"Documents": listing}) == listing
    assert diligent.document_list({}) == [] and diligent.document_list({"Documents": None}) == []
    with pytest.raises(ValueError):
        diligent.document_list({"Documents": "none"})
    with pytest.raises(ValueError):
        diligent.document_list("none")


def test_minutes_as_a_word_document_printed_to_pdf():
    listing = json.loads((FIXTURES / "civicweb_documents.json").read_text())
    picked = diligent.pick_documents(listing, hartford())
    assert picked["agenda"]["url"] == f"{BASE}/document/169203/?printPdf=true"
    assert picked["minutes"]["url"] == f"{BASE}/document/170091/?printPdf=true"
    assert picked["minutes"]["last_modified"] is None


def test_minutes_pdf_before_the_word_document():
    docs = [{"DocumentType": 1, "Id": 1}, {"DocumentType": 9, "Id": 9}, {"DocumentType": 10, "Id": 10}]
    assert diligent.pick_documents(docs, hartford())["minutes"]["url"] == f"{BASE}/document/10"
    # Minutes that are HTML only aren't printed.
    assert "minutes" not in diligent.pick_documents([{"DocumentType": 9, "Format": "html", "Id": 9}], hartford())


# ---- A run ----------------------------------------------------------------------------------

def test_run_records_the_citys_meetings(city, tmp_path):
    status, store, client = run(city, tmp_path)
    council = store["civicweb-18595"]
    assert council["source"] == "civicweb" and council["body"] == "Court of Common Council"
    assert council["source_url"] == f"{BASE}/Portal/MeetingInformation.aspx?Id=18595"
    assert council["agendas"][0]["source_url"] == f"{BASE}/document/1859501/?printPdf=true"
    assert council["minutes"][0]["source_url"] == f"{BASE}/document/1859509/?printPdf=true"
    assert council["agendas"][0]["file"].split("/")[-1].startswith("civicweb-1859501-")
    # Cancelled meetings' documents aren't read; an unpublished meeting has none yet.
    assert store["civicweb-18341"]["status"] == "cancelled" and "agendas" not in store["civicweb-18341"]
    assert "agendas" not in store["civicweb-18639"]
    assert not any("/meetings/18341/" in url or "/meetings/18639/" in url for url in client.urls)
    assert status["errors"] == [] and status["unrecognized"] == []
    assert (tmp_path / "meetings" / "civicweb_status.json").exists()
    assert not (tmp_path / "meetings" / "diligent_status.json").exists()


def documents_got(client, meeting_id: int) -> list[str]:
    """The documents of a meeting a client downloaded (GET), as their addresses."""
    return [url for url in client.urls if url.startswith(f"{BASE}/document/{meeting_id}")]


def test_unmarked_documents_read_again_when_their_last_modified_changes(city, tmp_path):
    run(city, tmp_path)
    # Unchanged: each recent or upcoming meeting's documents are asked for their Last-Modified, none downloaded.
    status, store, client = run(city, tmp_path)
    assert f"{BASE}/document/1859509/?printPdf=true" in client.heads
    assert documents_got(client, 18595) == [] and documents_got(client, 18615) == []
    assert status["documents_unchanged"] >= 3 and status["documents_added"] == status["documents_changed"] == 0
    # The council's minutes edited after the meeting, under the same address: downloaded and saved again.
    def edited():
        return FakeCivicWeb(marks={1859509: "Tue, 08 Dec 2026 20:29:28"},
                            content={1859509: (FIXTURES / "malden_minutes.pdf").read_bytes()})
    status, store, client = run(city, tmp_path, edited())
    assert documents_got(client, 18595) == [f"{BASE}/document/1859509/?printPdf=true"]
    assert len(store["civicweb-18595"]["minutes"]) == 2 and status["documents_changed"] == 1
    assert store["civicweb-18595"]["minutes"][-1]["last_modified"] == "Tue, 08 Dec 2026 20:29:28"
    _, store, client = run(city, tmp_path, edited())
    assert documents_got(client, 18595) == [] and len(store["civicweb-18595"]["minutes"]) == 2


def test_older_meetings_not_asked_again(city, tmp_path):
    run(city, tmp_path)
    _, _, client = run(city, tmp_path, now=NOW.replace(month=12, day=31))
    # The Civilian Police Review Board of October 28, past recheck_days (60) by December 31: nothing asked.
    assert not any("/document/18598" in url for url in client.heads + client.urls)


def test_unmarked_documents_without_a_last_modified(city, tmp_path):
    """An address that gives no Last-Modified: downloaded again only while its meeting is upcoming."""
    run(city, tmp_path)
    none = {1861501: None, 1859501: None, 1859509: None}
    revised = FakeCivicWeb(marks=none, content={1861501: (FIXTURES / "malden_minutes.pdf").read_bytes()})
    _, store, client = run(city, tmp_path, revised)
    assert documents_got(client, 18615) == [f"{BASE}/document/1861501/?printPdf=true"]
    assert len(store["civicweb-18615"]["agendas"]) == 2
    assert documents_got(client, 18595) == []


def test_unmarked_documents_printed_again_with_the_same_words(city, tmp_path):
    """A print of the same document as other bytes (its own print date, say) isn't a new version, and isn't
    downloaded again while its Last-Modified stays."""
    run(city, tmp_path)
    def reprinted():
        return FakeCivicWeb(marks={1861501: "Mon, 14 Dec 2026 09:00:00"},
                            content={1861501: FakeDiligent().pdf + b"\n% printed again\n"})
    status, store, client = run(city, tmp_path, reprinted())
    assert documents_got(client, 18615) == [f"{BASE}/document/1861501/?printPdf=true"]
    assert len(store["civicweb-18615"]["agendas"]) == 1 and status["documents_changed"] == 0
    _, _, client = run(city, tmp_path, reprinted())
    assert documents_got(client, 18615) == []


def test_minutes_pdf_posted_after_the_printed_draft(city, tmp_path):
    """The minutes' Word document (type 9), then their PDF (type 10) at another address, as Hartford's Planning &
    Zoning Commission posted its of November 24, 2026. The same words are one version; other words, a new one."""
    printed = [{"DocumentType": 1, "Id": 1859801, "Type": 1}, {"DocumentType": 9, "Id": 1859809, "Type": 2}]
    run(city, tmp_path, FakeCivicWeb(documents={18598: printed}))
    both = [*printed, {"DocumentType": 10, "Id": 1859810, "Type": 2}]
    later = NOW.replace(day=27)
    status, store, client = run(city, tmp_path, FakeCivicWeb(documents={18598: both}), now=later)
    assert documents_got(client, 18598) == [f"{BASE}/document/1859810"]
    assert len(store["civicweb-18598"]["minutes"]) == 1 and status["documents_unchanged"] >= 1
    # Not downloaded again while its Last-Modified stays.
    _, _, client = run(city, tmp_path, FakeCivicWeb(documents={18598: both}), now=later)
    assert documents_got(client, 18598) == []
    adopted = FakeCivicWeb(documents={18598: both}, marks={1859810: "Tue, 08 Dec 2026 20:29:28"},
                           content={1859810: (FIXTURES / "malden_minutes.pdf").read_bytes()})
    _, store, _ = run(city, tmp_path, adopted, now=later)
    assert len(store["civicweb-18598"]["minutes"]) == 2
    assert store["civicweb-18598"]["minutes"][-1]["source_url"] == f"{BASE}/document/1859810"


def test_a_pdf_without_a_last_modified_at_another_address(city, tmp_path):
    """The PDF of a printed draft, at an address that gives no Last-Modified: read once, not every run."""
    printed = [{"DocumentType": 1, "Id": 1859801, "Type": 1}, {"DocumentType": 9, "Id": 1859809, "Type": 2}]
    run(city, tmp_path, FakeCivicWeb(documents={18598: printed}))
    both = [*printed, {"DocumentType": 10, "Id": 1859810, "Type": 2}]
    later = NOW.replace(day=27)
    _, store, client = run(city, tmp_path, FakeCivicWeb(documents={18598: both}, marks={1859810: None}), now=later)
    assert documents_got(client, 18598) == [f"{BASE}/document/1859810"]
    _, store, client = run(city, tmp_path, FakeCivicWeb(documents={18598: both}, marks={1859810: None}), now=later)
    assert documents_got(client, 18598) == [] and len(store["civicweb-18598"]["minutes"]) == 1


def test_a_failed_save_is_tried_again(city, tmp_path, monkeypatch):
    """A changed document whose save fails isn't taken as checked: the next run downloads and saves it."""
    run(city, tmp_path)
    def edited():
        return FakeCivicWeb(marks={1859509: "Tue, 08 Dec 2026 20:29:28"},
                            content={1859509: (FIXTURES / "malden_minutes.pdf").read_bytes()})
    real = fetch_civicweb_meetings.fetch_diligent_meetings.save_document

    def failing(*args, **kwargs):
        raise FetchError("the documents bucket refused the upload")
    monkeypatch.setattr(fetch_civicweb_meetings.fetch_diligent_meetings, "save_document", failing)
    status, store, _ = run(city, tmp_path, edited())
    assert status["errors"] and len(store["civicweb-18595"]["minutes"]) == 1
    monkeypatch.setattr(fetch_civicweb_meetings.fetch_diligent_meetings, "save_document", real)
    _, store, client = run(city, tmp_path, edited())
    assert documents_got(client, 18595) == [f"{BASE}/document/1859509/?printPdf=true"]
    assert len(store["civicweb-18595"]["minutes"]) == 2


def test_a_browser_check_on_a_head_isnt_followed_by_a_get(city, tmp_path):
    """A host that refuses the client on a HEAD isn't asked for the document straight after: the refusal is the
    meeting's error, as a GET's would be."""
    from pipeline.http import BrowserCheck

    run(city, tmp_path)

    class Checked(FakeCivicWeb):
        def head(self, url):
            self.heads.append(url)
            raise BrowserCheck(f"{url}: a browser check", 403)
    status, _, client = run(city, tmp_path, Checked())
    assert client.heads and documents_got(client, 18595) == [] and documents_got(client, 18615) == []


def test_a_listing_pass_asks_no_head(city, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_diligent_meetings, "listing", lambda: True)
    run(city, tmp_path)
    _, _, client = run(city, tmp_path)
    assert client.heads == []


def test_a_host_that_refuses_head(city, tmp_path):
    """HEAD refused (a 405): the documents are read as ones with no mark, not left unread."""
    class NoHead(FakeCivicWeb):
        def head(self, url):
            raise FetchError(f"{url}: 405 Method Not Allowed", 405)
    status, store, _ = run(city, tmp_path, NoHead())
    assert store["civicweb-18595"]["agendas"] and store["civicweb-18595"]["minutes"] and status["errors"] == []


def test_beside_a_school_districts_portal(city, tmp_path):
    from test_diligent import NOW as DISTRICT_NOW
    from test_diligent import burlington
    city["diligent_meetings"] = burlington()
    fetch_civicweb_meetings.run(city, FakeCivicWeb(), tmp_path, now=NOW)
    fetch_diligent_meetings.run(city, FakeDiligent(), tmp_path, now=DISTRICT_NOW)
    # A second run of the city's reader leaves the district's meetings alone, and the other way round.
    fetch_civicweb_meetings.run(city, FakeCivicWeb(), tmp_path, now=NOW)
    store = load_store(tmp_path)
    assert store["civicweb-18595"]["agendas"] and store["diligent-1218"]["agendas"]
    assert store["diligent-1218"]["source"] == "diligent" and store["diligent-1218"]["body"] == "School Board"
    assert (tmp_path / "meetings" / "civicweb_status.json").exists()
    assert (tmp_path / "meetings" / "diligent_status.json").exists()


# ---- The config and the source ---------------------------------------------------------------

@pytest.mark.parametrize("settings, message", [
    ({"source_name": "X", "since": "2026-01-01", "body": "B"}, r"\[civicweb_meetings\] .* needs page_url"),
    ({**hartford(), "page_url": "hartford.civicweb.net"}, "example.civicweb.net"),
    ({**hartford(), "bodies": {}}, "needs bodies, body, or both"),
])
def test_config_check(settings, message):
    with pytest.raises(SystemExit, match=message):
        civicweb.check({"slug": "hartford", "civicweb_meetings": settings})


def test_config_check_passes():
    civicweb.check({"slug": "hartford", "civicweb_meetings": hartford()})
    civicweb.check({"slug": "hartford"})


def test_the_citys_own_source(city):
    source = meeting_sources.BY_SOURCE["civicweb"]
    assert source.table == "civicweb_meetings" and not source.school and source.module == "pipeline.fetch_civicweb_meetings"
    assert "civicweb" in meeting_sources.CITY
    town = {k: v for k, v in city.items() if k not in {s.table for s in meeting_sources.SOURCES} - {"civicweb_meetings"}}
    assert meeting_sources.city_website(town) == f"{BASE}/Portal/"
    assert {"name": "City of Hartford", "url": f"{BASE}/Portal/"} in meeting_sources.posted_by(city)


# ---- The site -------------------------------------------------------------------------------

def test_site_shows_the_citys_meetings(config, data_dir, tmp_path, monkeypatch):
    import shutil

    from pipeline import build_site
    data = tmp_path / "data"
    shutil.copytree(data_dir, data)
    town = copy.deepcopy(config)  # the session's config, shared with other tests
    town["civicweb_meetings"] = hartford()
    # The Civilian Police Review Board's meeting with its agenda alone: its minutes not posted yet.
    agenda_only = [d for d in FakeCivicWeb().documents_for(18598) if d["DocumentType"] in (1, 4)]
    fetch_civicweb_meetings.run(town, FakeCivicWeb(documents={18598: agenda_only}), data, now=NOW)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data, now=NOW)
    shown = {m["id"]: m for m in build_site.load_meetings(data, NOW.date())["all"]}

    council = (out / "meetings" / shown["civicweb-18595"]["slug"] / "index.html").read_text()
    assert "Minutes on CivicWeb (PDF)" in council and "Agenda on CivicWeb (PDF)" in council
    about = council[council.index('<h2 id="about">'):]
    assert f'href="{BASE}/Portal/MeetingInformation.aspx?Id=18595"' in about and "City meeting portal" in about
    board = (out / "meetings" / shown["civicweb-18598"]["slug"] / "index.html").read_text()
    says = "Minutes haven't been posted on the <a"
    assert says in board
    after = board.split(says)[1][:300]
    assert f'href="{BASE}/Portal/MeetingInformation.aspx?Id=18598"' in after and "city's meeting portal" in after
    page = (out / "meetings" / "boards" / "civilian-police-review-board" / "index.html").read_text()
    assert f'Earlier meetings are on the <a href="{BASE}/Portal/"' in page
    about_page = (out / "about" / "index.html").read_text()
    assert ("<strong>Meetings, agendas, and minutes:</strong> City of Hartford, from its "
            f'<a href="{BASE}/Portal/"') in about_page and ">CivicWeb meeting portal<" in about_page


def test_a_listing_step_stopped_partway_goes_on_from_what_it_read(city, tmp_path, monkeypatch):
    """The archive's listing pass (pipeline/archive_listing.py): a CivicWeb step stopped for time saves the meetings
    it had read, and the next night's run, from that store, asks only for the ones it hadn't."""
    from pipeline import archive_listing, meeting_store
    from pipeline.http import LISTING_ENV
    monkeypatch.setenv(LISTING_ENV, "2025-12-01")
    monkeypatch.setattr(meeting_store, "_OPEN", {})
    later = NOW.replace(year=2027, month=2, day=15)
    recent = "2026-12-17"   # recheck_days (60) back from later: a meeting before it read once isn't read again

    def asked(client):
        return [u for u in client.urls if u.endswith("/meetingDocuments")]

    whole = FakeCivicWeb()
    fetch_civicweb_meetings.run(city, whole, tmp_path / "whole", now=later)

    class StoppedAfterTwo(FakeCivicWeb):
        def get(self, url):
            if url.endswith("/meetingDocuments") and len(asked(self)) == 2:
                raise archive_listing.Stopped
            return super().get(url)

    first = StoppedAfterTwo()
    with pytest.raises(archive_listing.Stopped):
        fetch_civicweb_meetings.run(city, first, tmp_path / "night", now=later)
    assert not (tmp_path / "night" / "meetings" / "meetings.json").exists()   # the run itself saves nothing
    monkeypatch.setattr("pipeline.config.load_config", lambda town: city)
    assert archive_listing.save_read(["--town", "hartford"]) == archive_listing.STOPPED
    kept = load_store(tmp_path / "night")
    done = {m["id"] for m in kept.values() if "documents_checked" in m}
    assert len(done) == 2
    second = FakeCivicWeb()
    fetch_civicweb_meetings.run(city, second, tmp_path / "night", now=later)
    skipped = {f"{BASE}/Services/MeetingsService.svc/meetings/{m.split('-', 1)[1]}/meetingDocuments"
               for m in done if kept[m]["date"] < recent}
    assert skipped and set(asked(second)) == set(asked(whole)) - skipped
    # What the two nights read is what one whole night would have.
    links = archive_listing.listed_links
    assert {w["key"] for w in links(load_store(tmp_path / "night"))} == {w["key"] for w in
                                                                         links(load_store(tmp_path / "whole"))}
