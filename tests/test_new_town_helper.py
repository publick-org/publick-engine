"""The helper for adding a town (pipeline/new_town.py), from saved pages: what it finds, the
config it writes (which loads and builds with no data), and where it stops."""

import json
import re
import shutil
import tomllib
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
import requests
from conftest import BUILT_AT

from pipeline import build_site, civiclive, civicplus, contrast, digest, fetch_meetings, http, laserfiche, new_town, revize
from pipeline import config as config_mod
from pipeline.http import FetchError
from pipeline.states.ma import lookups

FIXTURES = Path(__file__).parent / "fixtures"
SAVED = FIXTURES / "new_town"
TODAY = date(2026, 10, 13)
BASE = "https://www.beverlyma.gov"


class Page:
    def __init__(self, body, url: str = "", status: int = 200, headers: dict | None = None):
        self.content = body if isinstance(body, bytes) else body.encode()
        self.text = self.content.decode("utf-8", errors="replace")
        self.url, self.status_code, self.headers = url, status, headers or {}

    def json(self):
        return json.loads(self.text)


class FakeClient:
    """Serves saved pages by address; any other address is a page the site doesn't have."""

    def __init__(self, pages: list):
        self.pages, self.urls, self.resets = pages, [], 0

    def get(self, url):
        self.urls.append(url)
        for pattern, page in self.pages:
            if re.search(pattern, url):
                if isinstance(page, Exception):
                    raise page
                return page(url) if callable(page) else page
        raise FetchError(f"{url}: HTTP 404", 404)


def saved(name: str, url: str = "") -> Page:
    return Page((SAVED / name).read_bytes() if (SAVED / name).exists() else (FIXTURES / name).read_bytes(), url)


def calendar_page() -> str:
    """A calendar page whose boxes name the calendars in the saved month's list view."""
    listed = {e["calendar_id"]: e["calendar"] for e in
              civicplus.parse_list((FIXTURES / "civicplus_list_2026-10.html").read_text(), BASE)}
    return "<ul>" + "".join(f'<li><label for="chkCalendarID_{cid}">\n<input type="checkbox" id="chkCalendarID_{cid}" '
                            f'name="chkCalendarID" value="{cid}">\n{name}\n</label></li>' for cid, name in listed.items()) + "</ul>"


def city_pages(home: str | None = None) -> list:
    """Beverly's homepage and stylesheet, Malden's Agenda Center listing, a month of a city
    calendar, a scanned minutes file, and the state and federal sources' answers for Beverly."""
    return [
        (r"^https://www\.beverlyma\.gov/?$", Page(home or (SAVED / "home_civicplus.html").read_text(), BASE + "/")),
        (r"/AgendaCenter/Search/", saved("agendacenter_search.html")),
        (r"/Calendar\.aspx$", Page(calendar_page())),
        (r"Calendar\.aspx\?CID=0&view=list", saved("civicplus_list_2026-10.html")),
        (r"/AgendaCenter/ViewFile/Minutes/", saved("civicplus_agenda_scanned.pdf")),
        (r"beverlyma\.gov/[-0-9]+\.css$", saved("theme.css")),
        (r"seeclickfix\.com/api/v2/places", saved("seeclickfix_places_beverly.json")),
        (r"la\.area$", saved("la.area")),
        (r"censusreporter\.org/1\.0/geo/latest/16000US2505595", saved("censusreporter_beverly.json")),
        (r"tigerweb\.geo\.census\.gov/.*/4/query", saved("tigerweb_beverly.json")),
        (r"educationtocareer\.data\.mass\.gov", saved("dese_beverly.json")),
        (r"WardsPrecincts2022/MapServer/0/query", saved("massgis_beverly.json")),
    ]


@pytest.fixture
def network(tmp_path):
    """A network repository with one live town (the engine's Gloucester) and a DLS report."""
    root = tmp_path / "network"
    shutil.copytree(FIXTURES / "town" / "config", root / "towns" / "gloucester-ma" / "config")
    (root / "states" / "ma" / "dls").mkdir(parents=True)
    for report in SAVED.glob("AverageSingleTaxBill.*.json"):
        shutil.copy(report, root / "states" / "ma" / "dls" / report.name)
    return root


def beverly(tmp_path, network, pages=None):
    town = new_town.NewTown("Beverly", "MA", BASE, today=TODAY)
    out = tmp_path / "beverly-ma"
    code = new_town.run(town, FakeClient(pages or city_pages()), network, out, checks=False)
    return town, out, code


def test_helper_writes_a_town_from_saved_pages(tmp_path, network):
    town, out, code = beverly(tmp_path, network)
    assert code == 0 and not town.stopped
    text = (out / "config" / "beverly.toml").read_text()
    config = tomllib.loads(text)
    # Step 1: the Agenda Center, the calendar whose events are meetings, and the scans.
    meetings = config["meetings"]
    # A new Agenda Center town saves its past meetings' agendas (past_agendas), which the engine leaves off.
    assert meetings["agenda_center"] == {"base_url": BASE, "since": "2026-01-01", "past_agendas": True}
    assert "# The agendas of past meetings with no minutes" in text
    # Step 6's check fetch asks for a few at most.
    short = tomllib.loads(new_town.config_text(town, short=True).text())["meetings"]["agenda_center"]
    assert short["past_agendas"] is True and short["max_past_agendas_per_run"] == 5
    assert meetings["civicplus"]["calendars"] == ["Boards and Commissions Meetings"]
    assert meetings["archive_name"] == "city's Agenda Center"
    assert any(a.what == "Transcription" for a in town.answers)
    # Step 2: the codes, each from its source.
    assert config["finance"] == {"dls_municipality": "Beverly", "dls_code": "30"}
    assert config["schools"] == {"district_code": "00300000", "district_name": "Beverly Public Schools",
                                 "portal": "https://educationtocareer.data.mass.gov"}
    assert config["labor"]["local_series"] == "LAUCT250559500000003"
    assert config["housing"]["bps_place"] == "05595" and config["housing"]["census_geo"] == "16000US2505595"
    # Step 3: the ward file, named in [officials].
    assert config["officials"]["wards_file"] == "beverly-precincts-2022.geojson"
    assert (out / "data" / "static" / "beverly-precincts-2022.geojson").exists()
    # Step 5: what is the town's own, the network's settings from the town started from, and colors.
    assert config["site"]["domain"] == "beverly-ma.publick.org"
    assert config["site"]["contact_email"] == "beverly-ma@publick.org"
    assert config["analytics"]["prefix"] == config["storage"]["prefix"] == "beverly-ma"
    assert config["summaries"]["since"] == "2026-07-01"
    assert config["site"]["colors"] == {"primary": "#005287", "primary_dark": "#041e41", "primary_soft": "#e6eef3",
                                        "accent": "#803e3e"}
    assert [s["label"] for s in config["freshness"]["sources"]] == ["Meetings (Agenda Center)"]
    # A section summary copied from the town started from names this town, not that one.
    schools = next(s for s in config["sections"] if s["slug"] == "schools")
    assert "Beverly Schools Report" in schools["summary"] and "Gloucester" not in schools["summary"]
    assert re.search(r"# To fill in: check that the summaries copied from Gloucester's config\s+# +\(schools, budget, housing\), Gloucester changed to Beverly", text)


def test_helper_leaves_officials_to_a_person_and_turns_the_digest_on(tmp_path, network):
    town, out, _ = beverly(tmp_path, network)
    text = (out / "config" / "beverly.toml").read_text()
    config = tomllib.loads(text)
    # Officials: a skeleton only, never filled in, and no Officials page until it is.
    assert "bodies" not in config["officials"] and "next_election" not in config["officials"]
    assert "officials" not in [s["slug"] for s in config["sections"]]
    assert re.search(r"# To fill in: next_election", text)
    # A town joins the digest at launch, with the signup of the town the config started from (no layers here).
    assert config["digest"] == {"signup": True, "provider": "Buttondown", "privacy_url": "https://buttondown.com/legal/privacy"}
    # Everything left is marked, and listed in the report, with the committees the council posts.
    left = new_town.left_to_fill_in(text)
    assert len(left) == len(town.todo) > 5
    report = new_town.report(town, town.todo)
    assert "## Left for a person" in report
    assert any('"Finance Committee Agenda"' in todo for _, todo in town.todo)
    assert all(text in report for _, text in town.todo)


def test_helper_config_loads_and_builds_with_no_data(tmp_path, network, monkeypatch):
    _, out, _ = beverly(tmp_path, network)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", out / "config")
    config = config_mod.load_config("beverly")
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    site = tmp_path / "site"
    build_site.build("beverly", site, data_dir=out / "data", now=BUILT_AT, share_cards=False)
    assert (site / "meetings" / "index.html").exists() and not (site / "officials").exists()


def test_helper_finds_a_civicclerk_portal(tmp_path, network):
    home = '<html><body><a href="https://manchesternh.portal.civicclerk.com/">Agendas</a></body></html>'
    pages = [(r"^https://www\.manchesternh\.gov/?$", Page(home, "https://www.manchesternh.gov/")),
             (r"api\.civicclerk\.com/v1/Events\?\$filter", saved("civicclerk_events_1.json")),
             (r"api\.civicclerk\.com", saved("civicclerk_events_2.json"))]
    town = new_town.NewTown("Manchester", "NH", "https://www.manchesternh.gov", today=TODAY)
    out = tmp_path / "manchester-nh"
    assert new_town.run(town, FakeClient(pages), network, out, checks=False) == 0
    config = tomllib.loads((out / "config" / "manchester.toml").read_text())
    assert config["meetings"]["civicclerk"]["api_url"] == "https://manchesternh.api.civicclerk.com/v1"
    assert config["meetings"]["governing_body"] == "Board of Mayor and Aldermen"
    assert "Board of Mayor and Aldermen" in config["meetings"]["boards"]
    # New Hampshire's own codes, from the state's files saved in the engine.
    assert config["finance"] == {"dra_municipality": "Manchester"}
    assert config["schools"] == {"doe_district": "Manchester", "district_name": "Manchester School District"}
    text = (out / "config" / "manchester.toml").read_text()
    assert "To fill in: budget_documents_url" in text


def test_helper_finds_a_legistar_system(tmp_path, network):
    home = '<html><body><a href="https://somervillema.legistar.com/Calendar.aspx">City Council</a></body></html>'
    pages = [(r"^https://www\.somervillema\.gov/?$", Page(home, "https://www.somervillema.gov/")),
             (r"webapi\.legistar\.com/v1/somervillema/events\?", saved("legistar_events.json")),
             (r"legistar1\.com/.*_M_", saved("legistar_minutes.pdf"))]
    town = new_town.NewTown("Somerville", "MA", "https://www.somervillema.gov", today=TODAY)
    out = tmp_path / "somerville-ma"
    client = FakeClient(pages)
    assert new_town.run(town, client, network, out, checks=False) == 0
    config = tomllib.loads((out / "config" / "somerville.toml").read_text())
    meetings = config["meetings"]
    assert meetings["legistar"]["client"] == "somervillema"
    assert meetings["calendar_url"] == "https://somervillema.legistar.com/Calendar.aspx" and "base_url" not in meetings
    assert {"City Council", "Finance Committee", "Land Use Committee"} <= set(meetings["boards"])
    assert config["freshness"]["sources"][0]["label"] == "Meetings (Legistar)"
    # The council's minutes were sampled: Legistar's, with text.
    assert any("_M_City_Council_" in u for u in client.urls)


def test_helper_without_a_legistar_api_says_so(tmp_path, network):
    home = '<html><body><a href="https://cityx.legistar.com/Calendar.aspx">Agendas</a></body></html>'
    pages = [(r"^https://www\.cityx\.gov/?$", Page(home, "https://www.cityx.gov/"))]
    town = new_town.NewTown("Cityx", "MA", "https://www.cityx.gov", today=TODAY)
    assert new_town.run(town, FakeClient(pages), network, tmp_path / "cityx-ma", checks=False) == 2
    assert "Legistar, without its public API" in town.stopped


def test_helper_finds_a_primegov_portal(tmp_path, network):
    home = '<html><body><a href="https://worcesterma.primegov.com/public/portal">Meetings</a></body></html>'
    pages = [(r"^https://www\.worcesterma\.gov/?$", Page(home, "https://www.worcesterma.gov/")),
             (r"ListArchivedMeetings\?year=2026", saved("primegov_archived_2026.json")),
             (r"ListArchivedMeetings\?year=2025", Page("[]")),
             (r"ListUpcomingMeetings", saved("primegov_upcoming.json")),
             (r"CompiledDocument", saved("legistar_minutes.pdf"))]
    town = new_town.NewTown("Worcester", "MA", "https://www.worcesterma.gov", today=TODAY)
    out = tmp_path / "worcester-ma"
    client = FakeClient(pages)
    assert new_town.run(town, client, network, out, checks=False) == 0
    text = (out / "config" / "worcester.toml").read_text()
    config = tomllib.loads(text)
    meetings = config["meetings"]
    assert meetings["primegov"]["client"] == "worcesterma"
    assert meetings["calendar_url"] == "https://worcesterma.primegov.com/public/portal" and "base_url" not in meetings
    assert {"City Council", "Zoning Board of Appeals"} <= set(meetings["boards"])
    assert config["freshness"]["sources"][0]["label"] == "Meetings (PrimeGov)"
    assert "To fill in: include_pattern" in text
    # The council's minutes were sampled.
    assert any("CompiledDocument" in u for u in client.urls)


def proudcity_pages(home_links: str = "") -> list:
    """A ProudCity homepage (its core plugin's stylesheet), and its REST listing of meeting posts: Holyoke's saved page."""
    home = ('<html><head><link rel="stylesheet" href="https://www.holyoke.org/wp-content/plugins/wp-proud-core/'
            f'css/proud.css"></head><body>{home_links}</body></html>')
    listing = Page((FIXTURES / "proudcity" / "listing.json").read_bytes(), headers={"X-WP-TotalPages": "1"})
    return [(r"^https://www\.holyoke\.org/?$", Page(home, "https://www.holyoke.org/")),
            (r"/wp-json/wp/v2/meetings\?", listing)]


def test_helper_finds_a_proudcity_site(tmp_path, network, monkeypatch):
    """A city on ProudCity alone: its meeting posts are read, so the helper doesn't stop, and the config it
    writes loads and builds."""
    town = new_town.NewTown("Holyoke", "MA", "https://www.holyoke.org", today=TODAY)
    out = tmp_path / "holyoke-ma"
    client = FakeClient(proudcity_pages())
    assert new_town.run(town, client, network, out, checks=False) == 0 and not town.stopped
    listing = next(u for u in client.urls if "/wp-json/" in u)
    assert "after=2025-10-13T00%3A00%3A00" in listing and "_fields=title" in listing
    text = (out / "config" / "holyoke.toml").read_text()
    config = tomllib.loads(text)
    table = config["proudcity_meetings"]
    assert table["site_url"] == "https://www.holyoke.org" and table["since"] == "2026-01-01"
    # The names the titles begin with, the town's name and the date taken off, most posts first.
    assert list(table["bodies"].items())[:2] == [("License Board", "License Board"),
                                                 ("Tourism Advisory Committee", "Tourism Advisory Committee")]
    assert "To fill in: exclude_pattern" in text
    assert config["meetings"]["archive_url"] == "https://www.holyoke.org/meetings/"
    # No CivicPlus site: no base_url, whose CivicPlus pages (list.aspx, Calendar.aspx) a ProudCity site hasn't.
    assert "base_url" not in config["meetings"] and "boards" not in config["meetings"]
    assert {"label": "Meetings (ProudCity)", "file": "meetings/proudcity_status.json", "max_days": 2} in \
        config["freshness"]["sources"]
    monkeypatch.setattr(config_mod, "CONFIG_DIR", out / "config")
    loaded = config_mod.load_config("holyoke")
    # The saved pages give no state codes for Holyoke: the sections that need them are left out.
    loaded["sections"] = [s for s in loaded["sections"] if s["slug"] in ("meetings", "about")]
    monkeypatch.setattr(build_site, "load_config", lambda slug: loaded)
    site = tmp_path / "site"
    build_site.build("holyoke", site, data_dir=out / "data", now=BUILT_AT, share_cards=False)
    assert "https://www.holyoke.org/meetings/" in (site / "meetings" / "index.html").read_text()


def test_helper_says_when_proudcity_and_a_portal_both_list_meetings(tmp_path, network):
    pages = proudcity_pages('<a href="https://holyokema.portal.civicclerk.com/">Agendas</a>') + [
        (r"api\.civicclerk\.com/v1/Events\?\$filter", saved("civicclerk_events_1.json")),
        (r"api\.civicclerk\.com", saved("civicclerk_events_2.json"))]
    town = new_town.NewTown("Holyoke", "MA", "https://www.holyoke.org", today=TODAY)
    assert new_town.run(town, FakeClient(pages), network, tmp_path / "holyoke-ma", checks=False) == 0
    config = tomllib.loads((tmp_path / "holyoke-ma" / "config" / "holyoke.toml").read_text())
    assert "civicclerk" in config["meetings"] and "proudcity_meetings" in config
    # The portal's boards are still written, as for a town on the portal alone.
    assert config["meetings"]["boards"] and "base_url" not in config["meetings"]
    assert any("both list meetings" in todo for _, todo in town.todo)


def wordpress_pages() -> list:
    """A WordPress homepage, its REST API's index (The Events Calendar's namespace, and a document library's
    route), and the calendar's categories: Brockton's saved list, one page here."""
    home = '<html><head><link rel="https://api.w.org/" href="https://brockton.gov/wp-json/"></head><body></body></html>'
    index = {"namespaces": ["oembed/1.0", "tribe/events/v1", "wp/v2"],
             "routes": {"/tribe/events/v1/events": {}, "/wp/v2/public-documents": {}}}
    categories = json.loads((FIXTURES / "wordpress" / "event_categories.json").read_text())
    listing = {"categories": categories, "total": len(categories), "total_pages": 1}
    return [(r"^https://brockton\.gov/?$", Page(home, "https://brockton.gov/")),
            (r"/wp-json/$", Page(json.dumps(index))),
            (r"/wp-json/tribe/events/v1/categories\?", Page(json.dumps(listing), headers={"X-TEC-TotalPages": "1"}))]


def test_helper_finds_the_events_calendar_on_a_wordpress_site(tmp_path, network, monkeypatch):
    town = new_town.NewTown("Brockton", "MA", "https://brockton.gov", today=TODAY)
    out = tmp_path / "brockton-ma"
    client = FakeClient(wordpress_pages())
    assert new_town.run(town, client, network, out, checks=False) == 0 and not town.stopped
    assert "WordPress with The Events Calendar" in town.site["platforms"]
    text = (out / "config" / "brockton.toml").read_text()
    config = tomllib.loads(text)
    table = config["wordpress_meetings"]
    assert table["site_url"] == "https://brockton.gov" and table["source_name"] == "City of Brockton"
    # The categories naming a kind of body are taken, most events first; the others are left for a person.
    assert list(table["categories"].items())[:2] == [("School Committee", "School Committee"), ("City Council", "City Council")]
    assert "Local" not in table["categories"] and '# "Local" = "Local"   # 1098 events' in text
    assert "To fill in: exclude_categories" in text and "To fill in: [wordpress_meetings.documents]" in text
    assert config["meetings"]["archive_url"] == "https://brockton.gov/events/" and "base_url" not in config["meetings"]
    assert {"label": "Meetings (city website)", "file": "meetings/wordpress_status.json", "max_days": 2} in \
        config["freshness"]["sources"]
    monkeypatch.setattr(config_mod, "CONFIG_DIR", out / "config")
    loaded = config_mod.load_config("brockton")
    loaded["sections"] = [s for s in loaded["sections"] if s["slug"] in ("meetings", "about")]
    monkeypatch.setattr(build_site, "load_config", lambda slug: loaded)
    build_site.build("brockton", tmp_path / "site", data_dir=out / "data", now=BUILT_AT, share_cards=False)
    assert "https://brockton.gov/events/" in (tmp_path / "site" / "meetings" / "index.html").read_text()


def test_a_wordpress_site_without_the_events_calendar_is_not_taken_for_one(tmp_path, network):
    pages = wordpress_pages()
    pages[1] = (r"/wp-json/$", Page(json.dumps({"namespaces": ["wp/v2"], "routes": {}})))
    town = new_town.NewTown("Brockton", "MA", "https://brockton.gov", today=TODAY)
    client = FakeClient(pages)
    assert new_town.run(town, client, network, tmp_path / "brockton-ma", checks=False) == 2
    assert "wordpress" not in town.site and not any("categories" in u for u in client.urls)


def test_a_calendar_of_community_events_alone_is_not_the_citys_meetings(tmp_path, network):
    """A WordPress site whose calendar has no category naming a body: its meetings are elsewhere (BoardDocs here),
    and the helper stops there, as for a site without the calendar."""
    pages = wordpress_pages()
    home = ('<html><head><link rel="https://api.w.org/" href="https://brockton.gov/wp-json/"></head><body>'
            '<a href="https://go.boarddocs.com/ma/brockton/Board.nsf">Agendas</a></body></html>')
    listing = {"categories": [{"id": 1, "name": "Local", "count": 900}, {"id": 2, "name": "Community Event", "count": 30}],
               "total": 2, "total_pages": 1}
    pages[0] = (r"^https://brockton\.gov/?$", Page(home, "https://brockton.gov/"))
    pages[2] = (r"/wp-json/tribe/events/v1/categories\?", Page(json.dumps(listing), headers={"X-TEC-TotalPages": "1"}))
    town = new_town.NewTown("Brockton", "MA", "https://brockton.gov", today=TODAY)
    assert new_town.run(town, FakeClient(pages), network, tmp_path / "brockton-ma", checks=False) == 2
    assert "wordpress" not in town.site and "BoardDocs" in town.stopped
    assert any("none of its 2 categories names a kind of body" in note for _, note in town.notes)


def test_helper_stops_at_a_browser_check(tmp_path, network):
    pages = [(r"beverlyma\.gov", new_town.BrowserCheck(BASE + "/"))]
    town, out, code = beverly(tmp_path, network, pages)
    assert code == 2 and "browser check" in town.stopped and "never work around" in town.stopped
    assert not out.exists()
    assert "**Stopped:**" in new_town.report(town, [])


def test_a_browser_check_is_seen_whatever_the_status():
    challenge = requests.Response()
    challenge.status_code, challenge._content, challenge.url = 403, b"<title>Just a moment...</title>", BASE
    with pytest.raises(new_town.BrowserCheck):
        new_town.Client._check(challenge)
    challenge.status_code, challenge.headers["cf-mitigated"] = 200, "challenge"
    with pytest.raises(new_town.BrowserCheck):
        new_town.Client._check(challenge)
    page = requests.Response()
    page.status_code, page._content = 404, b"<title>Page not found</title>"
    new_town.Client._check(page)


def test_helper_stops_at_a_platform_the_engine_does_not_read(tmp_path, network):
    home = '<html><head><meta name="Generator" content="Drupal 10"></head><body>Govstack</body></html>'
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    assert code == 2 and "Govstack" in town.stopped and "Drupal" in town.stopped and "reader" in town.stopped
    assert not out.exists()


def test_helper_names_a_civiclive_site(tmp_path, network):
    # Lynn's homepage, cut down: CivicLive serves the site's files from its own hosts.
    home = ('<html><head><title>Home &amp; City of Lynn</title><link href="https://cdnsm1-hosted2.civiclive.com/bundle/css/'
            'vendor.css" rel="stylesheet"></head><body><img src="https://cityoflynn.hosted2.civiclive.com/'
            'UserFiles/Servers/Server_109726/Image/logo.svg"></body></html>')
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    # The engine reads it ([civiclive_meetings]), but its homepage links no page of boards: set up by hand.
    assert code == 2 and "a CivicLive website whose page of boards the helper didn't find" in town.stopped and "by hand" in town.stopped
    # The report shows the homepage answered, and what it was.
    assert [(a.what, a.answer) for a in town.answers if a.what == "Homepage"] == [
        ("Homepage", f'HTTP 200, {len(home)} characters, titled "Home & City of Lynn"')]


def test_helper_names_a_granicus_video_site(tmp_path, network):
    # A homepage that links its boards' Granicus views and videos (as Stamford's Board of Representatives' site does).
    home = ('<html><head><title>City</title></head><body><a href="https://cityofstamford.granicus.com/player/clip/'
            '16467?view_id=14&amp;redirect=true">Video</a></body></html>')
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    assert code == 2 and "a Granicus video site's views ([granicus_meetings]" in town.stopped and "by hand" in town.stopped
    # Legistar's own pages, on its own host, aren't taken for one.
    assert not re.search(new_town.BY_HAND["a Granicus video site's views ([granicus_meetings], as Stamford's)"],
                         '<a href="https://boston.legistar.com/Calendar.aspx">Calendar</a>')


def test_helper_names_an_iqm2_portal(tmp_path, network):
    # A homepage that links the City Clerk's IQM2 portal (as Providence's City Council's site does).
    home = ('<html><head><title>City</title></head><body><a href="https://providenceri.iqm2.com/Citizens/Default.aspx">'
            'Agendas and minutes</a></body></html>')
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    assert code == 2 and "a Granicus IQM2 portal ([iqm2_meetings]" in town.stopped and "by hand" in town.stopped


def test_helper_stops_when_the_homepage_does_not_answer(tmp_path, network):
    timeout = FetchError(f"{BASE}: HTTPSConnectionPool(host='www.beverlyma.gov', port=443): Read timed out.")
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", timeout)])
    assert code == 2 and town.stopped.startswith("The city's homepage didn't answer") and "Read timed out" in town.stopped
    assert "Agenda Center" not in town.stopped and not town.answers and not out.exists()
    # An error status is an answer, and says so.
    error = FetchError(f"{BASE}/: HTTP 500", 500)
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", error)])
    assert code == 2 and town.stopped.startswith("The city's homepage answered with an error") and "HTTP 500" in town.stopped


def test_helper_writes_a_civiclive_sites_table_itself(tmp_path, network):
    # A CivicLive homepage linking its page of boards ("Municipal Meetings", as Lynn's), and a "Boards & Commissions"
    # page after it, not read once the first lists boards.
    index = f"{BASE}/community/municipal_meetings_page"
    home = ('<html><head><title>City of Beverly</title><link href="https://cdnsm1-hosted2.civiclive.com/bundle/css/'
            'vendor.css" rel="stylesheet"></head><body><a href="/city_government/boards">Boards &amp; Commissions</a>'
            '<a href="/community/municipal_meetings_page">Municipal Meetings</a></body></html>')
    listing = "".join(f'<a href="{index}/{slug}">{label}</a>' for slug, label in (
        ("planning_board", "Planning Board"), ("city_council", "City Council"), ("emergency", "Emergency Management")))
    library = (FIXTURES / "civiclive_zoning_board_of_appeals.html").read_text()
    pages = [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/")),
             (r"/municipal_meetings_page$", Page(listing, index)),
             (r"/municipal_meetings_page/(?:planning_board|city_council)$", Page(library)),
             (r"/municipal_meetings_page/emergency$", Page("<p>Call the department.</p>")),
             *city_pages()[1:]]
    town, out, client = new_town.NewTown("Beverly", "MA", BASE, today=TODAY), tmp_path / "beverly-ma", FakeClient(pages)
    assert new_town.run(town, client, network, out, checks=False) == 0 and not town.stopped
    config = tomllib.loads((out / "config" / "beverly.toml").read_text())
    assert config["civiclive_meetings"] == {"index_url": index, "source_name": "City of Beverly", "since": "2026-01-01",
                                            "exclude": ["Emergency Management"]}
    # [meetings] says where the meetings are, with nothing of a CivicPlus calendar's.
    meetings = config["meetings"]
    assert meetings["calendar_url"] == meetings["archive_url"] == index and meetings["archive_name"] == "city's website"
    assert not {"base_url", "request_delay", "max_event_pages", "civicplus", "agenda_center"} & set(meetings)
    assert [s["file"] for s in config["freshness"]["sources"]] == ["meetings/civiclive_status.json"]
    assert f"{BASE}/city_government/boards" not in client.urls


def test_helper_does_not_take_a_link_to_a_civiclive_site_for_the_citys():
    # A link to another body's site on CivicLive (a school district) isn't the city's own files.
    page = '<a href="https://lynnschools.civiclive.com/">Schools</a>'
    assert not re.search(civiclive.MARK, page, re.I)


def test_helper_stops_at_a_diligent_portal_to_set_up_by_hand(tmp_path, network):
    # The engine reads Diligent Community ([diligent_meetings]); the helper doesn't set it up.
    home = '<html><body><a href="https://example.community.highbond.com/Portal/">Meetings</a></body></html>'
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    assert code == 2 and "[diligent_meetings]" in town.stopped and "needs a reader" not in town.stopped
    assert not out.exists()


def test_helper_leaves_out_what_the_layers_give(tmp_path, network, monkeypatch):
    """With the network's shared settings (pipeline/config.py), the config keeps only the town's own,
    and loads and builds merged over them."""
    (network / "defaults" / "states").mkdir(parents=True)
    (network / "defaults" / "network.toml").write_text(
        '[site]\nnetwork = "Publick"\nnetwork_url = "https://publick.org"\ntimezone = "America/New_York"\n'
        'languages = ["en", "es"]\nname_suffix = "Publick"\n[analytics]\ngoatcounter = "publick"\npublic_stats = ""\n'
        '[storage]\nendpoint = "https://6bbfee5a3892553c7993dbfa4b4e8453.r2.cloudflarestorage.com"\nbucket = "publick-documents"\n'
        'public_url = "https://files.publick.org"\n[summaries]\nmodel = "claude-sonnet-5"\ninput_price = 2.0\n'
        'output_price = 10.0\nmax_cost_per_run = 5.0\nmax_per_run = 40\n[freshness]\nsummary_grace_days = 2\n'
        '[terms]\nADA = "Americans with Disabilities Act."\n'
        '[digest]\nsignup = true\nprovider = "Buttondown"\nprivacy_url = "https://buttondown.com/legal/privacy"\n'
        '[town_data]\nmode = "store"\n[runs]\ndaily = "aws"\nrecordings = "aws"\narchive = "aws"\n')
    (network / "defaults" / "states" / "ma.toml").write_text(
        '[town]\nstate = "Massachusetts"\n[housing]\nbps_region = "Northeast Region"\nbps_prefix = "ne"\n'
        'bps_state = "25"\nstate_geo = "04000US25"\n'
        'shi_url = "https://www.mass.gov/doc/subsidized-housing-inventory-2/download"\n'
        '[labor]\nstate_series = "LAUST250000000000003"\n[schools]\nportal = "https://educationtocareer.data.mass.gov"\n'
        '[terms]\n"M.G.L." = "Massachusetts General Laws."\n')
    town, out, code = beverly(tmp_path, network)
    assert code == 0
    text = (out / "config" / "beverly.toml").read_text()
    own = tomllib.loads(text)
    assert own["town"] == {"name": "Beverly", "state_abbr": "MA", "official_site": BASE}
    assert set(own["site"]) == {"name", "name_prefix", "domain", "tagline", "masthead", "repo_url", "contact_email",
                                "user_agent", "colors"}
    # The network's settings, not those of the town the config started from (Gloucester's max_per_run is 50).
    assert own["summaries"] == {"since": "2026-07-01"}
    assert own["analytics"] == own["storage"] == {"prefix": "beverly-ma"}
    assert own["housing"] == {"bps_place": "05595", "census_geo": "16000US2505595", "shi_name": "Beverly"}
    assert own["labor"] == {"local_series": "LAUCT250559500000003"} and "portal" not in own["schools"]
    # The digest at launch: an empty table, the network's signup.
    assert own["digest"] == {}
    assert "Prices per million tokens" not in text and "summary_grace_days" not in text
    assert any("needs only its term, for their definition: M.G.L., ADA" in todo for _, todo in town.todo)
    config = config_mod.read_config(out / "config" / "beverly.toml", network)
    assert config["summaries"]["model"] == "claude-sonnet-5" and config["town"]["state"] == "Massachusetts"
    assert config["housing"]["shi_url"].startswith("https://www.mass.gov") and config["site"]["timezone"]
    assert digest.signup(config) is not None
    # Where it runs and keeps its data: the network's, for every town, never typed into its config. Its recordings
    # and archive runners come only with the [recordings] and [document_archive] a person adds.
    assert "runs" not in own and "town_data" not in own
    assert config["runs"] == {"daily": "aws"} and config["town_data"] == {"mode": "store"}
    site = tmp_path / "site"
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    build_site.build("beverly", site, data_dir=out / "data", now=BUILT_AT, share_cards=False)
    assert (site / "meetings" / "index.html").exists()
    # The checks run in a copy outside the network's towns/, which finds the layers by name.
    commands = []
    new_town.run_checks(town, out, full=False, runner=lambda command, cwd, env, **kw: commands.append(env) or type(
        "Done", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    assert all(env[config_mod.NETWORK_ENV] == str(network.resolve()) for env in commands)


def test_checks_run_in_a_copy_and_leave_data_empty(tmp_path, network):
    town, out, _ = beverly(tmp_path, network)
    commands = []

    def runner(command, cwd, env, **kwargs):
        commands.append((command, Path(cwd), env))
        if "pipeline.fetch_meetings" in command:
            (Path(cwd) / "data" / "meetings").mkdir(parents=True)
            (Path(cwd) / "data" / "meetings" / "meetings.json").write_text(json.dumps({"a": {"body": "City Council"}}))
            assert "2026-09-15" in (Path(cwd) / "config" / "beverly.toml").read_text()  # four weeks, not since
        return type("Done", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    new_town.run_checks(town, out, full=False, runner=runner)
    assert [c["name"] for c in town.checks] == ["Build with no data", "Fetch meetings (four weeks)", "Build with meetings",
                                               "Site checks", "Agendas", "Meetings shown as one", "Share image"]
    assert all(c["ok"] for c in town.checks) and town.site["boards"] == Counter({"City Council": 1})
    site_checks = next(c for c in commands if "pytest" in c[0])
    assert "not test_nothing_left_to_fill_in" in site_checks[0] and site_checks[2]["DOCUMENTS_LOCAL"] == "1"
    assert ["pipeline.launch_check" in c[0] for c in commands].index(True) == 4
    assert all(c[1] != out for c in commands[:6]) and commands[6][2]["PUBLICK_TOWN_DIR"] == str(out.resolve())
    assert sorted(p.name for p in (out / "data").rglob("*") if p.is_file()) == ["beverly-precincts-2022.geojson"]
    assert "2026-01-01" in (out / "config" / "beverly.toml").read_text()


# ---- Each lookup ---------------------------------------------------------------------------

def test_ward_file_is_laid_out_as_every_massachusetts_towns():
    text, wards = lookups.ward_file("Beverly", json.loads((SAVED / "massgis_beverly.json").read_text()))
    data = json.loads(text)
    assert wards and data["name"] == "Beverly wards and precincts (2022)"
    assert data["source"] == ("MassGIS, Wards and Precincts (2022), https://arcgisserver.digital.mass.gov/arcgisserver/"
                              "rest/services/AGOL/WardsPrecincts2022/FeatureServer/0")
    assert data["features"][0]["properties"] == {"ward": "1", "precinct": "1", "district": "1-1", "population_2020": 3454}
    assert text == json.dumps(data, separators=(",", ":"))  # compact, as the network's files are
    coordinates = data["features"][0]["geometry"]["coordinates"][0]
    assert all(len(str(x).split(".")[1]) <= 6 for point in coordinates for x in point)


def test_a_town_without_wards_has_voting_precincts():
    saved_file = json.loads((SAVED / "massgis_beverly.json").read_text())
    for f in saved_file["features"]:
        f["properties"]["WARD"] = None
    text, wards = lookups.ward_file("Methuen", saved_file)
    data = json.loads(text)
    assert not wards and data["name"] == "Methuen voting precincts (2022)"
    assert all(f["properties"]["ward"] == f["properties"]["precinct"] for f in data["features"])
    assert lookups.ward_file("Nowhere", {"features": []}) is None


def test_district_is_the_towns_own():
    rows = json.loads((SAVED / "dese_lowell.json").read_text())
    assert lookups.district("Lowell", "160", rows)["district_code"] == "01600000"
    assert lookups.district("Lowell", "999", rows) is None
    assert "Sea%27%27s" in lookups.districts_url("Manchester-by-the-Sea's")


def test_dls_name_and_code(tmp_path):
    shutil.copy(next(SAVED.glob("AverageSingleTaxBill.*.json")), tmp_path)
    assert lookups.dls_town("lowell", tmp_path)["dls_code"] == "160"
    assert lookups.dls_town("Nowhere", tmp_path) is None


def test_bls_area_is_a_city_or_a_town():
    text = (SAVED / "la.area").read_text()
    assert new_town.bls_area("Beverly", "MA", text) == ("CT2505595000000", "Beverly city, MA")
    assert new_town.bls_area("Andover", "MA", text)[0].startswith("CS25")
    assert new_town.bls_area("Lowell", "ME", text)[1] == "Lowell town, ME"
    assert new_town.bls_area("Nowhere", "MA", text) is None
    # A Connecticut city that is its town too: BLS names it "city/town".
    stamford = "area_type_code\tarea_code\tarea_text\nG\tCT0973000000000\tStamford city/town, CT\t0\tT\t1066\n"
    assert new_town.bls_area("Stamford", "CT", stamford) == ("CT0973000000000", "Stamford city/town, CT")


def test_calendar_names_from_the_calendar_page():
    names = new_town.calendar_names((SAVED / "calendar_picker.html").read_text())
    assert names["23"] == "City Meetings" and "Veterans Services" in names.values() and len(names) == 6


# Each town's most used colors in its website's stylesheets, as counted on 2026-10-13, and the
# colors its config was given by hand.
STYLESHEETS = {
    "Lowell": ({"#0098f7": 54, "#0f3c5b": 54, "#215367": 36, "#437d6a": 31, "#26fbb6": 14, "#ff0000": 13, "#1c818d": 13},
               {"primary": "#215367", "primary_dark": "#0f3c5b", "primary_soft": "#e9eef0", "accent": "#437d6a"}),
    "Waltham": ({"#0098f7": 54, "#0d204a": 41, "#7d0818": 23, "#0d41b5": 16, "#1c2d53": 14, "#ff0000": 13, "#cfe0e3": 13},
                {"primary": "#0d41b5", "primary_dark": "#0d204a", "primary_soft": "#e7ecf8", "accent": "#7d0818"}),
    "Beverly": ({"#041e41": 196, "#0098f7": 54, "#005287": 36, "#264036": 35, "#450909": 26, "#803e3e": 20, "#8d7349": 14},
                {"primary": "#005287", "primary_dark": "#041e41", "accent": "#803e3e"}),
}


@pytest.mark.parametrize("town", STYLESHEETS)
def test_colors_from_the_stylesheet(town):
    counts, chosen = STYLESHEETS[town]
    picked, how = new_town.pick_colors(Counter(counts))
    assert {k: picked[k] for k in chosen} == chosen
    assert all(new_town.on_white(v) >= 4.5 for k, v in picked.items() if k != "primary_soft")
    # Every pair the pages use passes, as python -m pipeline.contrast checks them.
    assert contrast.check(town, contrast.palette({"site": {"colors": picked}}, contrast.stylesheet_colors()),
                          contrast.load_pairs()) == []


@pytest.mark.parametrize("town", STYLESHEETS)
def test_picked_colors_pass_the_contrast_check(town, tmp_path):
    """The colors written to a new town's config pass python -m pipeline.contrast, by construction."""
    picked, _ = new_town.pick_colors(Counter(STYLESHEETS[town][0]))
    config = tmp_path / "config" / "newtown.toml"
    config.parent.mkdir()
    config.write_text("[site.colors]\n" + "".join(f'{k} = "{v}"\n' for k, v in picked.items()))
    assert contrast.main([str(tmp_path)]) == 0


def test_a_pair_added_to_the_list_changes_the_colors_picked(tmp_path):
    """A pairing a change adds to site/color-pairs.toml is one the picker meets too: Methuen's orange accent,
    darkened to pass on white (4.5 to 1), falls short on the footer's gray, and is darkened further once accent
    text on --soft is a pair."""
    counts = Counter({"#362b80": 99, "#dc780d": 13})
    before, _ = new_town.pick_colors(counts)
    after, how = new_town.pick_colors(counts, with_pair(tmp_path, "--accent", "--soft"))
    soft = contrast.stylesheet_colors()["--soft"]
    assert contrast.ratio(before["accent"], soft) < 4.5 <= contrast.ratio(after["accent"], soft)
    assert after["accent"] != before["accent"] and after["primary"] == before["primary"]
    assert any(h.startswith("accent darkened from #dc780d (--accent on") for h in how)


def with_pair(tmp_path, text: str, on: str, kind: str = "text") -> list:
    """The pair list with one pair added, as a change to site/color-pairs.toml would add it."""
    pairs = tmp_path / "color-pairs.toml"
    pairs.write_text(contrast.PAIRS_FILE.read_text(encoding="utf-8")
                     + f'\n[[pair]]\ntext = "{text}"\non = "{on}"\nkind = "{kind}"\nwhere = [".toc"]\n')
    return contrast.load_pairs(pairs)


@pytest.mark.parametrize("text, on", [("--accent", "--primary-soft"), ("--accent-text", "--primary-soft"),
                                      ("--primary-dark", "--primary-soft")])
def test_a_pair_between_two_town_colors_is_met_with_the_towns_own(tmp_path, text, on):
    """A pair between two of the town's colors, or a shade made from one, is checked once both are picked,
    against the town's own, not a default the town won't use: none is darkened to black for it."""
    pairs = with_pair(tmp_path, text, on)
    picked, how = new_town.pick_colors(Counter({"#197cb7": 96, "#25347a": 13, "#96c13d": 19}), pairs)
    assert "#000000" not in picked.values() and not any("choose by hand" in h for h in how)
    assert contrast.check("t", contrast.palette({"site": {"colors": picked}}, contrast.stylesheet_colors()), pairs) == []


def test_a_pair_no_shade_passes_is_left_for_a_person(tmp_path):
    """Dark text on primary can't be met by darkening primary: the color is kept, and the note says so rather
    than that it passes."""
    pairs = with_pair(tmp_path, "--ink", "--primary")
    picked, how = new_town.pick_colors(Counter({"#362b80": 99, "#dc780d": 13}), pairs)
    assert picked["primary"] == "#362b80"
    assert any(h.startswith("--ink on --primary is still 1.") and h.endswith("choose by hand") for h in how)
    assert not any(h.startswith("primary darkened") for h in how)


def test_a_dark_muted_brand_color_is_a_candidate():
    """Sutton's dark green (#274322, its homepage's link band) spreads 0.13 between its channels: as colorful,
    for its lightness, as a bright color spreading far more. A dark gray isn't."""
    counts = {"#ffffff": 187, "#0098f7": 54, "#cccccc": 51, "#000000": 44, "#274322": 40, "#333333": 38, "#222222": 27,
              "#3e6abd": 14, "#ff0000": 13, "#383838": 11, "#facb74": 10, "#12639d": 8, "#426c3c": 6}
    picked, how = new_town.pick_colors(Counter(counts))
    assert picked["primary"] == "#274322"
    assert all(not new_town._colorful(c) for c in ("#333333", "#222222", "#383838", "#3a445d", "#0a0a0f",
                                                    # A site's blue-black text.
                                                    "#1f2937", "#111827", "#0f172a", "#1e293b", "#1a1a2e"))
    # Dark brand colors that spread far are colorful however dark (Malden's navy, Beverly's).
    assert new_town._colorful("#091937") and new_town._colorful("#041e41")


def test_primary_passes_on_every_background_its_links_are_on():
    """Medford's blue is 4.6 to 1 on white, but 4.2 on the footer's gray and 4.0 on its own tint:
    darkened as far as it must be for all three."""
    picked, how = new_town.pick_colors(Counter({"#197cb7": 96, "#25347a": 13, "#96c13d": 19}))
    assert picked["primary"] == "#1773aa" and picked["primary_dark"] == "#25347a"
    soft = contrast.stylesheet_colors()["--soft"]
    assert 4.5 <= min(contrast.ratio(picked["primary"], bg) for bg in ("#ffffff", soft, picked["primary_soft"])) < 4.6
    assert any(h.startswith("primary darkened from #197cb7 (--primary on --primary-soft was 4.0") for h in how)


def test_a_color_too_light_is_darkened_until_it_passes():
    # Methuen's orange (3.1 to 1), darkened only as far as it must be (its config has #a95c0a, 5.0 to 1).
    picked, how = new_town.pick_colors(Counter({"#362b80": 99, "#dc780d": 13}))
    assert picked["primary"] == "#362b80" and picked["primary_soft"] == "#ebeaf2"
    assert picked["accent"] == "#b2610b" and 4.5 <= new_town.on_white(picked["accent"]) < 4.6
    assert new_town.on_white(picked["primary_dark"]) >= 15
    assert any(h.startswith("accent darkened from #dc780d (--accent on --bg was 3.1") for h in how)
    assert new_town.pick_colors(Counter({"#0098f7": 54, "#333333": 40})) is None


def test_a_platform_the_engine_reads_but_the_helper_does_not_set_up(tmp_path, network):
    home = '<html><body><div id="dnn_ctr3737_ModuleContent">DotNetNuke</div></body></html>'
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    assert code == 2 and "[meetings.dnn]" in town.stopped and "by hand" in town.stopped and "reader" not in town.stopped


def test_a_revize_site_is_named_with_its_webspace_and_left_to_a_person(tmp_path, network):
    home = ('<html><head><base href="https://www.beverlyma.gov/" /></head><body><script>RZ.webspace = "beverly";\n'
            "RZ.protocolRelativeRevizeBaseUrl='//cms2.revize.com'</script></body></html>")
    town, out, code = beverly(tmp_path, network, [(r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/"))])
    assert code == 2 and "[revize_meetings]" in town.stopped and "by hand" in town.stopped
    assert any(a.what == "Website" and "beverly, on cms2.revize.com" in a.answer for a in town.answers)


def test_a_census_place_without_figures_is_left_to_a_person():
    # BLS lists Methuen under place 40675, which Census Reporter has no figures for (its own is "Methuen Town").
    town = new_town.NewTown("Methuen", "MA", "https://www.methuen.gov", today=TODAY)
    housing = {"bps_state": "25", "bps_place": "40675", "census_geo": "16000US2540675"}
    client = FakeClient([(r"censusreporter", saved("censusreporter_methuen.json")), (r"tigerweb", saved("tigerweb_beverly.json"))])
    new_town.check_census(town, client, housing)
    assert housing["census_geo_unknown"]
    town.codes["housing"] = housing
    config = new_town.Config()
    new_town.config_codes(config, town)
    text = config.text()
    assert "census_geo = " not in text.replace("# census_geo = ", "") and new_town.left_to_fill_in(text)
    assert tomllib.loads(text)["housing"]["bps_place"] == "40675"


# Waltham's calendars from three months back to two ahead, as read on 2026-10-13: each one's number of
# events and the titles of those that are meetings.
WALTHAM_CALENDARS = {
    "Health Department": (2, ["Waltham Bio-Safety Meeting", "Waltham Board of Health Meeting"]),
    "Zoning Board of Appeals": (6, ["Public Meeting"] * 4 + ["Public Meeting for ZBA"] * 2),
    "Main Calendar": (83, ["Neighborhood Meeting to discuss Warren/Main/Gore/Barbara traffic intersection",
                           "Public Meeting to discuss Forest Street Improvement Plans"] + ["Waltham School Committee Meeting"] * 5),
    "Housing Department": (3, ["Affordable Housing - Lottery Informational Meeting"]),
    "Recycling Department": (9, []),
}


def waltham() -> new_town.NewTown:
    town = new_town.NewTown("Waltham", "MA", "https://www.city.waltham.ma.us", today=TODAY)
    town.site.update(base_url="https://www.city.waltham.ma.us", platforms=["CivicPlus"], calendars=[
        {"id": str(i), "name": name, "events": events, "meetings": len(titles), "titles": titles}
        for i, (name, (events, titles)) in enumerate(WALTHAM_CALENDARS.items())])
    town.site["agenda_center"] = [
        {"category": "City Council", "title": "City Council Meeting", "date": "2026-09-28", "minutes_url": None},
        {"category": "Board of Health", "title": "Board of Health Agenda", "date": "2026-09-10", "minutes_url": None},
        {"category": "Board of Health", "title": "Waltham Bio-Safety Meeting Agenda", "date": "2026-09-10", "minutes_url": None},
        {"category": "Conservation Commission", "title": "Board of Trustees of the Conservation Trust Fund - Annual Meeting (2026)",
         "date": "2026-06-04", "minutes_url": None},
        {"category": "Economic & Community Development", "title": "Economic & Community Development Committee",
         "date": "2026-09-02", "minutes_url": None},
        {"category": "City Council Finance Sub Committee", "title": "Finance Subcommittee Agenda", "date": "2026-09-01",
         "minutes_url": None},
    ]
    new_town.choose_calendars(town)
    return town


def test_a_boards_calendar_is_read_from_the_months_behind_and_a_mixed_one_for_its_boards():
    chosen = {cal["name"]: cal["mixed"] for cal in waltham().site["calendars"] if cal["chosen"]}
    # The Board of Health's and the ZBA's had no events in the months ahead; the Main Calendar has the
    # School Committee's meetings among community events; the Housing Department's one meeting is a lottery's.
    assert chosen == {"Health Department": False, "Zoning Board of Appeals": False, "Main Calendar": True}


def test_a_mixed_calendar_keeps_only_titles_naming_a_board(tmp_path):
    config = new_town.Config()
    town = waltham()
    new_town.config_meetings(config, town, "City Council", date(2026, 1, 1), short=False)
    text = config.text()
    meetings = tomllib.loads(text)["meetings"]
    # The engine's words for a public body, not a pattern copied into the config.
    assert meetings["civicplus"]["boards_only"] is True and "include_pattern" not in meetings["civicplus"]
    assert fetch_meetings.matches(meetings["civicplus"], "Waltham School Committee Meeting")
    assert not fetch_meetings.matches(meetings["civicplus"],
                                      "Neighborhood Meeting to discuss Warren/Main/Gore/Barbara traffic intersection")
    todo = " ".join(t for _, t in config.todo)
    # The boards' own meetings the pattern would drop are named, for a person to bring back; the mixed
    # calendar's neighborhood meetings aren't, since leaving them out is the point.
    assert '"Waltham Bio-Safety Meeting"' in todo and '"Public Meeting"' in todo and "Neighborhood" not in todo
    assert '"Waltham School Committee Meeting"' in todo


def test_titles_kept_only_for_a_word_a_community_event_has_are_named_first():
    assert new_town.loose_only("Green Team Cleanup") and new_town.loose_only("School District Vacation")
    assert not new_town.loose_only("Affordable Housing Trust Board") and not new_town.loose_only("Planning Board")
    config, town = new_town.Config(), waltham()
    main = next(cal for cal in town.site["calendars"] if cal["name"] == "Main Calendar")
    main["titles"] = main["titles"] + ["Green Team Cleanup"]
    new_town.config_meetings(config, town, "City Council", date(2026, 1, 1), short=False)
    kept = next(t for _, t in config.todo if t.startswith("boards_only keeps"))
    assert kept.index('"Green Team Cleanup"') < kept.index('"Waltham School Committee Meeting"')


def test_committees_posted_under_another_category():
    town = waltham()
    boards = [civicplus.parse_title(t)["body"] for cal in town.site["calendars"] if cal["chosen"] for t in cal["titles"]]
    found = new_town.posted_under(town.site["agenda_center"], boards, "Waltham")
    # The Biosafety Committee's agendas name no committee: its own calendar entry names the board. A
    # category's own name with "Committee" after it is the category's.
    assert found == {"Board of Health": ["Waltham Bio-Safety Meeting Agenda"],
                     "Conservation Commission": ["Board of Trustees of the Conservation Trust Fund - Annual Meeting (2026)"]}
    # The council's own committees, and a joint meeting posted under each board's category.
    rows = [{"category": "City Council", "title": "Finance and Property Committee Meeting Agenda (PDF)"},
            {"category": "City Council", "title": "Public Services/Committee of the Whole Meeting Agenda (PDF)"},
            {"category": "School Committee", "title": "City Council and School Committee Joint Meeting"}]
    assert new_town.posted_under(rows) == {"City Council": ["Finance and Property Committee Meeting Agenda"],
                                           "School Committee": ["City Council and School Committee Joint Meeting"]}


def test_a_calendar_board_of_one_word_names_none():
    rows = [{"category": "Community Preservation", "title": "Community Preservation Public Input Hearing and Regular Meeting Agenda"}]
    assert new_town.posted_under(rows, ["Public", "Waltham Bio-Safety"], "Waltham") == {}


def test_a_catch_all_portal_category_gives_the_boards_its_meetings_name():
    """Springfield's portal files most meetings under "General": the boards are those the names name."""
    def event(name, category):
        return {"eventName": name, "categoryName": category}
    town = new_town.NewTown("Springfield", "MA", "https://www.springfield-ma.gov", today=TODAY)
    town.site["civicclerk"] = {"events": [
        event("Board of Assessors Meeting 4/7/2026", "General"), event("Board of Assessors 4/14/2026", "General"),
        event("Planning Board", "General"), event("Planning Board - Meeting Postponed", "General"),
        event("October 7, 2025", "General"), event("Finance Committee", "City Council")]}
    assert new_town.categories(town) == {"City Council": 1, "Board of Assessors": 2, "Planning Board": 2}


class FakePortalClient(FakeClient):
    """Also answers a Laserfiche portal's search, with Rockport's saved first pages of minutes and agendas."""

    def __init__(self, pages: list):
        super().__init__(pages)
        self.searched = []

    def post_json(self, url, body):
        assert url == "https://portal.laserfiche.com/Portal/SearchService.aspx/GetSearchListing"
        self.searched.append(body["searchSyn"])
        saved_page = {'{LF:Name="*Minutes*"}': "laserfiche_minutes_1.json",
                      '{LF:Name="*Agenda*"}': "laserfiche_agendas_1.json"}[body["searchSyn"]]
        return Page((FIXTURES / saved_page).read_bytes(), url)


def laserfiche_pages() -> list:
    """Beverly's pages, its homepage linking an Agendas page that links a Laserfiche repository, as Rockport's does,
    and the portal's browser check for a file."""
    # Linked by a button with no text of its own, as Rockport's homepage links its Agendas & Minutes page, which
    # redirects to /129/Agendas.
    home = (SAVED / "home_civicplus.html").read_text().replace(
        "</body>", '<a href="/129/Agendas-Minutes" class="fancyButton"><img src="/ImageRepository/a.png" alt=""></a></body>')
    # Rockport's page also links the agendas' copies on its own site (relative links, so on this test's site).
    agendas = ('<a href="https://portal.laserfiche.com/Portal/Browse.aspx?id=170445&amp;repo=r-013b6fdc">'
               'Meeting Minutes</a>' + (FIXTURES / "rockport_agendas_page.html").read_text())
    check = Page((FIXTURES / "laserfiche_browser_check.html").read_bytes(), status=403,
                 headers={"cf-mitigated": "challenge"})
    return [(r"/129/Agendas-Minutes$", Page(agendas, BASE + "/129/Agendas")),
            (r"portal\.laserfiche\.com/Portal/ElectronicFile\.aspx\?docid=372328&repo=r-013b6fdc$", check)] + city_pages(home)


def test_helper_finds_a_laserfiche_repository_the_agendas_page_links(tmp_path, network, monkeypatch):
    town = new_town.NewTown("Beverly", "MA", BASE, today=TODAY)
    out = tmp_path / "beverly-ma"
    client = FakePortalClient(laserfiche_pages())
    assert new_town.run(town, client, network, out, checks=False) == 0 and not town.stopped
    assert client.searched == ['{LF:Name="*Minutes*"}', '{LF:Name="*Agenda*"}']
    # One file asked for, to see whether the portal gives it: a browser check, so the table says not to ask.
    assert [u for u in client.urls if "ElectronicFile" in u] == [
        "https://portal.laserfiche.com/Portal/ElectronicFile.aspx?docid=372328&repo=r-013b6fdc"]
    text = (out / "config" / "beverly.toml").read_text()
    table = tomllib.loads(text)["laserfiche_meetings"]
    assert {k: table[k] for k in ("portal_url", "repository", "page_url", "download", "copies_from")} == {
        "portal_url": "https://portal.laserfiche.com/Portal/", "repository": "r-013b6fdc",
        "page_url": f"{BASE}/129/Agendas", "download": False, "copies_from": [f"{BASE}/129/Agendas"]}
    assert any(a.what == "Laserfiche repository" and "also posted on this page" in a.answer for a in town.answers)
    # The boards the newest entries name, the most first.
    assert list(table["bodies"])[:2] == ["Select Board", "Planning Board"]
    # The town's own name is taken off: "Meeting Minutes Rockport Affordable Housing Trust" is the Trust's.
    names = [e["name"] for f in ("laserfiche_minutes_1.json", "laserfiche_agendas_1.json")
             for e in laserfiche.entries(json.loads((FIXTURES / f).read_text()))[0]]
    beverly, rockport = (dict(new_town.laserfiche_bodies(names, town)) for town in ("Beverly", "Rockport"))
    assert "Rockport Affordable Housing Trust" in beverly and "Rockport Affordable Housing Trust" not in rockport
    assert rockport["Affordable Housing Trust"] == beverly["Affordable Housing Trust"] + beverly["Rockport Affordable Housing Trust"]
    assert "To fill in: each name the entries give" in text
    assert {"label": "Agendas and minutes (Laserfiche)", "file": "meetings/laserfiche_status.json", "max_days": 2} in \
        tomllib.loads(text)["freshness"]["sources"]
    monkeypatch.setattr(config_mod, "CONFIG_DIR", out / "config")
    assert config_mod.load_config("beverly")["laserfiche_meetings"]["download"] is False


def test_helper_says_when_it_cant_tell_whether_the_portal_gives_files(tmp_path, network):
    """A sign-in page or an error for the file asked for isn't a browser check: download is left for a person."""
    pages = [(p, Page("<html>Sign in</html>", status=200) if "ElectronicFile" in p else page) for p, page in laserfiche_pages()]
    town = new_town.NewTown("Beverly", "MA", BASE, today=TODAY)
    assert new_town.run(town, FakePortalClient(pages), network, tmp_path / "beverly-ma", checks=False) == 0
    text = (tmp_path / "beverly-ma" / "config" / "beverly.toml").read_text()
    assert "download" not in tomllib.loads(text)["laserfiche_meetings"]
    assert "To fill in: whether the portal gives a file for download" in text


def test_helper_reads_an_archive_centers_agendas(tmp_path, network):
    """A CivicPlus city with an Archive Center and no Agenda Center: minutes, and agendas when it has
    agenda collections."""
    pages = [p for p in city_pages() if "AgendaCenter" not in p[0]]
    pages.append((r"/Archive\.aspx$", saved("civicplus_archive_index.html")))
    town, out, code = beverly(tmp_path, network, pages)
    archive = tomllib.loads((out / "config" / "beverly.toml").read_text())["archive"]
    assert archive["index"] == "Archive.aspx" and archive["agendas_since"] == archive["minutes_since"]
    # Its checks fetch the Archive Center's agendas before checking that meetings have them.
    commands = []
    new_town.run_checks(town, out, full=False, runner=lambda command, cwd, env, **kw: commands.append(command) or type(
        "Done", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    names = [c["name"] for c in town.checks]
    assert names.index("Fetch Archive Center agendas and minutes") < names.index("Agendas")


def test_helper_asks_for_each_boards_written_comment_instructions(tmp_path, network):
    # [participation."<board>"] written (the board's standing address and deadline) is named for a person to fill
    # in, apart from comment.
    town, out, _ = beverly(tmp_path, network)
    left = [text for _, text in town.todo if text.startswith("how residents can take part")]
    assert len(left) == 1
    assert "optionally written, the board's standing instructions for written comment" in left[0]
    assert "kept out of comment" in left[0]


def test_helper_notes_minutes_it_cannot_read_as_a_pdf(monkeypatch):
    # A file that starts as a PDF but pypdf can't open is noted, with the error's kind, and the check goes on.
    town = new_town.NewTown("Beverly", "MA", BASE, today=TODAY, governing="City Council")
    files = [{"date": "2026-10-01", "board": "City Council", "url": "https://example.org/broken.pdf"},
             {"date": "2026-09-01", "board": "City Council", "url": "https://example.org/page"}]
    monkeypatch.setattr(new_town, "minutes_files", lambda town: files)
    bodies = {"https://example.org/broken.pdf": b"%PDF-1.4 not really a PDF", "https://example.org/page": b"<html>"}
    monkeypatch.setattr(new_town, "try_get", lambda client, url: type("R", (), {"content": bodies[url]})())
    new_town.check_minutes(town, client=None)
    read = town.site["minutes"]["read"]
    assert [(m["pdf"], m.get("pages")) for m in read] == [(True, None), (False, None)]
    [(step, note)] = town.notes
    assert step == 1 and "https://example.org/broken.pdf" in note
    assert re.search(r"\(\w+\)\.$", note)
    # The report says it's unreadable, without a page count it doesn't have.
    found = {a.what: a.answer for a in town.answers}
    assert found["Minutes, City Council 2026-10-01"] == "unreadable"


def test_read_pdf_gives_pages_text_and_the_error(monkeypatch):
    pages, text, error = new_town.read_pdf(b"%PDF-1.4 not really a PDF")
    assert pages is None and text is None and isinstance(error, Exception)

    # A PDF that opens but whose text can't be extracted: its pages counted, and the error kept for the note.
    class Page:
        def extract_text(self):
            raise KeyError("/Font")

    monkeypatch.setattr(new_town, "PdfReader", lambda stream: type("R", (), {"pages": [Page(), Page()]})())
    pages, text, error = new_town.read_pdf(b"%PDF-1.4")
    assert pages == 2 and text is None and isinstance(error, KeyError)


def test_a_copied_summary_names_the_new_town_but_not_other_places_named_like_the_model():
    def own(model, text):
        return new_town.own_section({"slug": "schools", "summary": text}, model, "Augusta")["summary"]
    assert own("Bangor", "Bangor's graduation rate") == "Augusta's graduation rate"
    assert own("Portland", "Portland and South Portland") == "Augusta and South Portland"
    assert own("Dover", "Dover and Dover-Foxcroft") == "Augusta and Dover-Foxcroft"
    assert own("Worcester", "Worcester County") == "Worcester County"
    assert own("Bath", "Bathurst") == "Bathurst"
    assert new_town.own_section({"slug": "x", "title": "Bangor"}, "Bangor", r"A\1") == {"slug": "x", "title": r"A\1"}


def revize_pages(calendar: list) -> list:
    """A Revize city's homepage, its Agendas & Minutes list (two boards' pages, one in its menu, and a page that isn't
    a board's), its City Council's page (linked from the homepage), and its calendar's events."""
    def board(heading):
        return Page(f'<html><body><h1 id="page-title">{heading}</h1><div id="post"><!--Agenda Minutes List Starts-->'
                    '<a name="agendas_minutes_rz12"></a></div></body></html>')
    home = (f'<html><head><base href="{BASE}/" /></head><body><script>RZ.webspace = "beverly";\n'
            "RZ.protocolRelativeRevizeBaseUrl='//cms2.revize.com'</script>"
            '<nav><a href="government/council/agendas_minutes.php">City Council Agendas &amp; Minutes</a>'
            '<a href="government/agendas___minutes/index.php">Agendas and Minutes</a></nav></body></html>')
    listing = (f'<html><head><base href="{BASE}/" /></head><body><aside id="flyout-wrap"><a href="government/'
               'agendas___minutes/zba.php">Zoning Board of Appeals (ZBA)</a></aside><div id="post"><a href="government/'
               'agendas___minutes/planning_board.php">Planning Board</a><a href="government/agendas___minutes/about.php">'
               'About</a></div></body></html>')
    return [
        (r"^https://www\.beverlyma\.gov/?$", Page(home, BASE + "/")),
        (r"council/agendas_minutes\.php$", board("City Council Agendas &amp; Minutes")),
        (r"agendas___minutes/index\.php$", Page(listing)),
        (r"planning_board\.php$", board("Agendas and Minutes")),
        (r"zba\.php$", board("Zoning Board of Appeals")),
        (r"about\.php$", Page("<html><body><div id='post'>About</div></body></html>")),
        (r"calendar_data_handler\.php\?webspace=beverly&relative_revize_url=//cms2\.revize\.com", Page(json.dumps(calendar))),
    ]


def test_a_revize_sites_boards_pages_and_calendars_are_found(tmp_path, network):
    def event(day, title, calendar):
        return {"id": day + title, "title": title, "start": f"{day}T18:00:00", "primary_calendar_name": calendar}
    calendar = ([event(f"2026-{m:02d}-10", "Planning Board Meeting", "Official Meetings") for m in range(3, 11)]
                + [event(f"2026-{m:02d}-12", "Special City Council Meeting - AMENDED", "Official Meetings") for m in (4, 9)]
                + [event(f"2026-{m:02d}-01", "Summer Concert", "City Events") for m in range(1, 12)]
                + [event("2024-01-01", "Old Board Meeting", "Old Calendar")])
    town, out, code = beverly(tmp_path, network, revize_pages(calendar))
    assert code == 0 and not town.stopped
    config = tomllib.loads((out / "config" / "beverly.toml").read_text())
    pages = config["revize_meetings"]
    # The homepage's own board's page, then the list's: named as the list or the page names each, without initials.
    assert pages["boards"] == {"City Council": "government/council/agendas_minutes.php",
                               "Planning Board": "government/agendas___minutes/planning_board.php",
                               "Zoning Board of Appeals": "government/agendas___minutes/zba.php"}
    # The list is read on each run, for a board's page the city adds later.
    assert pages["index"] == ["government/agendas___minutes/index.php"]
    revize.check({**config, "slug": "beverly"})
    events = config["revize_calendar_meetings"]
    assert (events["webspace"], events["server"], events["calendars"]) == ("beverly", "cms2.revize.com", ["Official Meetings"])
    # The bodies its meetings' titles name, by how many events: each its own until a person maps it.
    assert events["bodies"] == {"Planning Board": "Planning Board", "City Council": "City Council"}
    assert "base_url" not in config["meetings"] and "max_event_pages" not in config["meetings"]
    assert [s["file"] for s in config["freshness"]["sources"]] == [
        "meetings/revize_calendar_status.json", "meetings/revize_status.json"]


def test_the_helpers_states_are_the_packages():
    # Each state with a package in pipeline/states/, with its name and FIPS code from there.
    from pipeline import states
    assert set(new_town.STATES) == set(states.PACKAGES)
    assert {code: (s.name, s.fips) for code, s in new_town.STATES.items()} == {
        "CT": ("Connecticut", "09"), "MA": ("Massachusetts", "25"), "ME": ("Maine", "23"),
        "NH": ("New Hampshire", "33"), "RI": ("Rhode Island", "44"), "VT": ("Vermont", "50")}


# ---- The school district's website ---------------------------------------------------------

SCHOOLS = "https://www.methuen.k12.ma.us/"
SCHOOLS_LINK = (f'<a href="https://www.facebook.com/beverlyschools">Beverly Public Schools</a>'
                f'<a href="https://library.beverlyma.gov/">Beverly Public Schools reading list</a>'
                f'<a href="{SCHOOLS}">Beverly Public Schools</a>')


def school_pages(answer) -> list:
    """Beverly's pages, with a homepage that links a school district's website, which answers as given."""
    home = (SAVED / "home_civicplus.html").read_text().replace("</body>", SCHOOLS_LINK + "</body>")
    return [(r"methuen\.k12\.ma\.us", answer), *city_pages(home)]


def finalsite_check() -> Page:
    """Methuen Public Schools' Finalsite site's answer (December 2026): Cloudflare's challenge, with nothing of the
    site's own, its per-request tokens replaced."""
    return Page((SAVED / "school_finalsite_check.html").read_bytes(), SCHOOLS, 403, {"cf-mitigated": "challenge"})


@pytest.fixture
def finalsite_dns(monkeypatch):
    """Methuen's host points to Finalsite's, as DNS answers for www.methuen.k12.ma.us."""
    monkeypatch.setattr(new_town, "host_names", lambda host: ["clients.finalsitecdn.com", host, "methuenk12maus.finalsite.com"])


@pytest.fixture
def no_dns(monkeypatch):
    def lookup(host):
        raise AssertionError("DNS asked when the page could say")
    monkeypatch.setattr(new_town, "host_names", lookup)


def test_school_site_is_the_homepages_link_to_another_site():
    # Not a social page, nor the town's own subdomain, nor a file: the district's site.
    assert new_town.school_site_link(SCHOOLS_LINK, BASE + "/") == SCHOOLS
    assert new_town.school_site_link('<a href="https://cdn.example.net/b.pdf">Public Schools Budget</a>', BASE) is None
    # New England's names for a district towns share.
    for label in ("SAU 16", "RSU #21", "Champlain Valley Supervisory District", "School Administrative Unit 39"):
        assert new_town.school_site_link(f'<a href="https://d.example.org/">{label}</a>', BASE) == "https://d.example.org/"
    # A link labelled "Schools" alone (Methuen's menu) is taken when nothing names the district; "Charter Schools" isn't.
    assert new_town.school_site_link('<a href="https://bps.example.org/">Schools</a>', BASE) == "https://bps.example.org/"
    assert new_town.school_site_link('<a href="https://doe.example.org/">Charter Schools</a>', BASE) is None
    assert new_town.school_site_link('<a href="https://bps.example.org/">Schools</a><a href="https://d.example.org/">'
                                     'Beverly Public Schools</a>', BASE) == "https://d.example.org/"
    assert new_town.school_site_link('<a href="/schools">Public Schools</a>', BASE) is None


def test_finalsite_behind_a_browser_check_with_no_school_board_listed_is_a_gap(tmp_path, network, finalsite_dns):
    town, out, code = beverly(tmp_path, network, school_pages(finalsite_check()))
    assert code == 0 and not town.stopped
    assert town.site["school_site"] == {"url": SCHOOLS, "refused": "check", "finalsite": True}
    found = next(a for a in town.answers if a.what == "School district's website")
    assert found.answer == "Finalsite, behind a browser check: nothing on it reads"
    assert found.source.startswith(SCHOOLS) and "confirm" in found.source
    # Beverly's saved Agenda Center lists no school board: the gap is said, in the report and the config.
    assert new_town.school_board(town) is None
    assert any("Finalsite) is behind a browser check" in text and "don't post the school board" in text
               for _, text in town.notes)
    left = [text for _, text in town.todo if "School Committee's meetings" in text]
    assert left and f"The district's Finalsite site ({SCHOOLS}) answers with a browser check" in left[0]
    assert "listings don't post the school board" in left[0]
    assert "behind a browser check" in new_town.report(town, town.todo)


def test_finalsite_behind_a_check_points_to_the_towns_own_posting(finalsite_dns):
    town = new_town.NewTown("Methuen", "MA", BASE, today=TODAY)
    town.site.update(home=SCHOOLS_LINK, base_url=BASE,
                     agenda_center=[{"category": "School Committee", "date": "2026-10-01", "minutes_url": None}])
    new_town.find_school_site(town, FakeClient([(r"methuen\.k12", finalsite_check())]))
    assert any("own listings post the School Committee, which the config reads" in text for _, text in town.notes)


@pytest.mark.parametrize("raised, refused", [
    (new_town.BrowserCheck(SCHOOLS), "check"),
    # The engine's client: a host held back since an earlier check, and a firewall's refusal.
    (http.BrowserCheck(f"{SCHOOLS}: answered with a browser check since 2026-12-01", 403, "browser_check"), "check"),
    (http.NetworkBlock(f"{SCHOOLS}: refused by a firewall", 403, "network_block"), "block"),
])
def test_each_kind_of_refusal_is_said(finalsite_dns, raised, refused):
    town = new_town.NewTown("Methuen", "MA", BASE, today=TODAY, school_url=SCHOOLS)
    new_town.find_school_site(town, FakeClient([(r"methuen\.k12", raised)]))
    assert town.site["school_site"] == {"url": SCHOOLS, "refused": refused, "finalsite": True}
    assert town.notes and "never work around it" in town.notes[0][1]
    assert new_town.school_site_gap(town)


def test_a_site_that_cant_be_read_is_not_called_a_check(no_dns):
    town = new_town.NewTown("Methuen", "MA", BASE, today=TODAY, school_url=SCHOOLS)
    new_town.find_school_site(town, FakeClient([]))
    assert town.site["school_site"]["refused"] is None and not town.notes
    assert "could not be read" in town.answers[0].answer and new_town.school_site_gap(town) == ""


def test_a_finalsite_site_that_reads_is_said_to(tmp_path, network, no_dns):
    page = Page((FIXTURES / "finalsite_board.html").read_bytes(), SCHOOLS)
    town, out, _ = beverly(tmp_path, network, school_pages(page))
    # Known from the page's own marks: no DNS asked.
    assert town.site["school_site"] == {"url": SCHOOLS, "refused": None, "finalsite": True}
    assert next(a for a in town.answers if a.what == "School district's website").answer == "Finalsite, read"
    assert not any("browser check" in text for _, text in town.notes)
    assert new_town.school_site_gap(town) == ""


def test_a_school_site_on_another_platform_is_not_called_finalsite(tmp_path, network, no_dns):
    page = Page((FIXTURES / "linkpage_waltham.html").read_bytes(), SCHOOLS.replace("methuen", "waltham"))
    town, _, _ = beverly(tmp_path, network, school_pages(page))
    assert town.site["school_site"]["finalsite"] is False and town.site["school_site"]["refused"] is None
    assert next(a for a in town.answers if a.what == "School district's website").answer == "its platform not named, read"


def test_no_link_to_the_district_is_said():
    town = new_town.NewTown("Beverly", "MA", BASE, today=TODAY)
    town.site.update(home="<a href='/x'>Home</a>", base_url=BASE)
    new_town.find_school_site(town, FakeClient([]))
    assert "school_site" not in town.site and "--school-site" in town.answers[0].answer


# ---- Rhode Island's Open Meetings portal ----------------------------------------------------

OPENGOV_TODAY = date(2026, 12, 15)


def opengov_pages(town: str, completed: str | None = None) -> list:
    """A town's bare homepage, and the Open Meetings portal's feeds for its name: its upcoming meetings'
    (tests/fixtures/opengov_upcoming_<town>.xml, as the portal gave them on 2026-12-15), and its completed
    meetings' (the town's completed fixture where given, else none)."""
    from fakes import FakeOpenGov
    upcoming = (FIXTURES / f"opengov_upcoming_{town.lower()}.xml").read_text()
    done = (FIXTURES / completed).read_text() if completed else FakeOpenGov.feed([])
    return [(rf"^https://www\.{town.lower()}ri\.gov/?$", Page("<html><title>Town of " + town + "</title></html>",
                                                              f"https://www.{town.lower()}ri.gov/")),
            (rf"feedType=1&.*PublicBodies={town}$", Page(upcoming)),
            (rf"feedType=3&.*PublicBodies={town}$", Page(done))]


def rhode_island_town(name: str, pages: list) -> new_town.NewTown:
    town = new_town.NewTown(name, "RI", f"https://www.{name.lower()}ri.gov", today=OPENGOV_TODAY)
    new_town.find_platform(town, FakeClient(pages))
    return town


@pytest.mark.parametrize("name, boards", [
    ("Bristol", {"Bristol Town Council": "Town Council", "Bristol Zoning Board of Review": "Zoning Board of Review",
                 "Bristol Warren Regional School District School Committee":
                     "Bristol Warren Regional School District School Committee"}),
    ("Newport", {"Newport City Council": "City Council", "Newport School Committee - Finance Advisory":
                 "School Committee - Finance Advisory", "Newport Bicycle & Pedestrian Advisory Commission":
                 "Bicycle and Pedestrian Advisory Commission"}),
    ("Warren", {"Warren Zoning Board": "Zoning Board", "Warren Recreation Board": "Recreation Board"}),
])
def test_a_rhode_island_towns_bodies_are_found_on_the_open_meetings_portal(name, boards):
    # A town with no platform of its own on its site: the portal alone is its meetings' source, and step 1 goes on.
    town = rhode_island_town(name, opengov_pages(name))
    found = town.site["opengov"]
    assert found["prefix"] == name and found["meetings"] >= 3
    assert boards.items() <= found["bodies"].items()
    assert any(a.what == "Open Meetings portal" for a in town.answers)


def test_the_portals_table_needs_no_person():
    town = rhode_island_town("Bristol", opengov_pages("Bristol", "opengov_town_completed.xml"))
    town.codes["kind"] = "town"
    c = new_town.Config({})
    new_town.config_opengov(c, town, date(2026, 1, 1))
    text = "\n".join(c.lines)
    table = tomllib.loads(text)["opengov_meetings"]
    assert table == {"page_url": "https://opengov.sos.ri.gov/OpenMeetingsPublic/OpenMeetingDashboard?subtopmenuId=201",
                     "source_name": "Rhode Island Open Meetings portal", "since": "2026-01-01", "prefix": "Bristol",
                     "every_body": True}
    assert new_town.FILL_IN not in text
    from pipeline import opengov
    opengov.check({"slug": "bristol", "opengov_meetings": table})
    assert new_town.town_readers(town) == {"opengov"}


def test_an_archive_center_beside_the_portal_alone_names_its_own_site():
    # The portal is the town's only meeting reader, so [meetings] names no CivicPlus site: [archive] names it.
    town = rhode_island_town("Bristol", opengov_pages("Bristol", "opengov_town_completed.xml"))
    town.codes["kind"] = "town"
    town.site["archive"] = [{"name": "Town Council Minutes", "id": 1}]
    c = new_town.Config({})
    new_town.config_meetings(c, town, "Town Council", date(2026, 1, 1), short=False)
    config = tomllib.loads("\n".join(c.lines))
    assert "base_url" not in config["meetings"]
    assert config["archive"]["base_url"] == town.site["base_url"] == "https://www.bristolri.gov"


def test_a_town_outside_rhode_island_isnt_asked_of_the_portal():
    pages = opengov_pages("Warren")
    town = new_town.NewTown("Warren", "VT", "https://www.warrenri.gov", today=OPENGOV_TODAY)
    client = FakeClient(pages)
    with pytest.raises(new_town.Stop):
        new_town.find_platform(town, client)
    assert not any("opengov" in u for u in client.urls)


def test_a_portal_that_cant_be_read_is_noted():
    pages = opengov_pages("Warren")[:1] + [(r"opengov", FetchError("HTTP 503", 503))]
    with pytest.raises(new_town.Stop):
        rhode_island_town("Warren", pages)


def test_a_browser_check_at_the_portal_is_noted_not_the_towns():
    pages = opengov_pages("Warren")[:1] + [(r"opengov", new_town.BrowserCheck("https://opengov.sos.ri.gov/RSSFeed/Rss"))]
    town = new_town.NewTown("Warren", "RI", "https://www.warrenri.gov", today=OPENGOV_TODAY)
    with pytest.raises(new_town.Stop):
        new_town.find_platform(town, FakeClient(pages))
    assert any("browser check" in text for _, text in town.notes)


def test_a_platform_to_set_up_by_hand_beside_the_portal_is_noted():
    pages = opengov_pages("Warren")
    pages[0] = (pages[0][0], Page('<html><div id="dnn_ctr123">DotNetNuke</div></html>', "https://www.warrenri.gov/"))
    town = rhode_island_town("Warren", pages)
    assert "opengov" in town.site and any("DotNetNuke" in text for _, text in town.notes)
