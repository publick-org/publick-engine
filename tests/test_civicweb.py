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


def test_unmarked_documents_read_again_only_while_upcoming(city, tmp_path):
    run(city, tmp_path)
    revised = FakeCivicWeb(content={1861501: (FIXTURES / "malden_minutes.pdf").read_bytes()})
    _, store, client = run(city, tmp_path, revised)
    # The upcoming council meeting's agenda is downloaded again, and saved again as it changed.
    assert f"{BASE}/document/1861501/?printPdf=true" in client.urls
    assert len(store["civicweb-18615"]["agendas"]) == 2
    # A past meeting's, unmarked and unchanged in address, isn't.
    assert not any(url.startswith(f"{BASE}/document/18595") for url in client.urls)
    assert len(store["civicweb-18595"]["agendas"]) == 1
    # Downloaded again and the same: not saved again.
    _, store, client = run(city, tmp_path, revised)
    assert f"{BASE}/document/1861501/?printPdf=true" in client.urls
    assert len(store["civicweb-18615"]["agendas"]) == 2


def test_unmarked_documents_printed_again_with_the_same_words(city, tmp_path):
    """A print of the same document as other bytes (its own print date, say) isn't a new version."""
    run(city, tmp_path)
    reprinted = FakeCivicWeb(content={1861501: FakeDiligent().pdf + b"\n% printed again\n"})
    status, store, client = run(city, tmp_path, reprinted)
    assert f"{BASE}/document/1861501/?printPdf=true" in client.urls
    assert len(store["civicweb-18615"]["agendas"]) == 1 and status["documents_changed"] == 0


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
