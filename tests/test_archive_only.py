"""pipeline/archive_only.py: the archive-only towns' list from a coverage state, their slugs, and a config from the
helper's reading of a website."""

import json
import tomllib
from datetime import date
from types import SimpleNamespace

import pytest

from pipeline import archive_listing, archive_only, coverage_state, meeting_sources
from pipeline import config as config_mod
from pipeline import new_town
from tests.test_new_town_helper import BASE, TODAY, FakeClient, Page, city_pages, saved
from tests.test_new_town_helper import network as helper_network  # noqa: F401 (a fixture)


@pytest.fixture
def network(helper_network):  # noqa: F811
    """The helper's network, with defaults/ layers as a network repository has them."""
    (helper_network / "defaults").mkdir()
    (helper_network / "defaults" / "network.toml").write_text(
        '[site]\ntimezone = "America/New_York"\n\n[storage]\nregion = "us-east-2"\nbucket = "documents"\n'
        'public_url = "https://files.example.org"\n\n[document_archive]\nsince = "2025-01-01"\n')
    return helper_network


def row(name, geoid, kind="town", population=1000, state="VT"):
    return {"state": state, "name": name, "kind": kind, "geoid": geoid, "geo_type": "cousub",
            "population": str(population), "population_vintage": "2025", "population_2020": str(population)}


ROWS = [row("Rutland", "5061225", "city", 15000), row("Rutland", "5061250", "town", 4000),
        row("Barre", "5003175", "city", 8500), row("St. Johnsbury", "5062650", "town", 7300),
        row("Montpelier", "5046000", "city", 8000), row("Averill", "5002500", "town", 20)]


def source(status, **extra):
    return {"scope": "town", "kind": "minutes", "place": "x", "status": status, **extra}


def state(towns):
    return {"format": "publick-coverage-internal", "version": 1, "state": "vt", "towns": towns}


def test_slugs_are_the_name_and_state_with_the_kind_for_a_namesake():
    slugs = archive_only.slugs(ROWS)
    assert slugs["5003175"] == "barre-vt"
    assert slugs["5062650"] == "st-johnsbury-vt"
    # Two municipalities of one name: each name carries its kind.
    assert slugs["5061225"] == "rutland-city-vt" and slugs["5061250"] == "rutland-town-vt"
    # A slug a site's folder has is never given; and where a name and kind repeat, none takes the plain name.
    taken = archive_only.slugs(ROWS, {"barre-vt"})
    assert taken["5003175"] == "barre-5003175-vt"
    twice = archive_only.slugs([row("Fairview", "9900101", "township", state="ZZ"),
                                row("Fairview", "9900102", "township", state="ZZ"),
                                row("Fairview", "9900103", "borough", state="ZZ")])
    assert twice == {"9900101": "fairview-township-9900101-zz", "9900102": "fairview-township-9900102-zz",
                     "9900103": "fairview-borough-zz"}
    # Two rows that would have one slug each carry their geoid.
    clash = archive_only.slugs([row("Fairview", "9900201", "city", state="ZZ"),
                                row("Fairview", "9900202", "town", state="ZZ"),
                                row("Fairview City", "9900203", "town", state="ZZ")])
    assert len(set(clash.values())) == 3 and clash["9900202"] == "fairview-town-zz"
    # Words as the helper writes a site's folder.
    assert archive_only.slugs([row("O'Brien", "5099999")]) == {"5099999": "o-brien-vt"}


def test_towns_lists_archive_only_towns_with_a_source_opening_or_held_largest_first():
    coverage = state({
        # A town with a site of its own isn't archive-only.
        "5046000": {"site_town": "montpelier-vt", "sources": {"town/minutes/x": source("held")}},
        "5061250": {"sources": {"town/agendas/agendacenter": source("opening", reader="agenda_center",
                                                                     listing_url="https://rutlandtown.gov/AgendaCenter"),
                                "town/minutes/www.rutlandtown.gov": source("no_reader")}},
        "5061225": {"website": "https://www.rutlandcity.org", "sources": {"town/minutes/civicclerk": source("held"),
                                                                         "town/agendas/civicclerk": source("held", switch="off")}},
        # Nothing opening or held; a source switched off; a town switched off.
        "5002500": {"sources": {"town/minutes/x": source("blocked")}},
        "5003175": {"sources": {"town/minutes/x": source("opening", switch="off")}},
        "5062650": {"switch": "off", "sources": {"town/minutes/x": source("held")}},
    })
    listing = archive_only.towns(coverage, ROWS, "2025-01-01", today=date(2026, 12, 15))
    assert listing["format"] == archive_only.FORMAT and listing["state"] == "vt"
    assert listing["generated_at"] == "2026-12-15"
    assert [t["geoid"] for t in listing["towns"]] == ["5061225", "5061250"]
    city, town = listing["towns"]
    assert city["slug"] == "rutland-city-vt" and city["website"] == "https://www.rutlandcity.org"
    assert city["prefix"] == "archive-only/vt/5061225" and city["since"] == "2025-01-01"
    assert city["namesake"] is True and city["off"] == ["town/agendas/civicclerk"]
    # Only the sources that put it on the list, with what their observations named.
    assert town["sources"] == [{"id": "town/agendas/agendacenter", "status": "opening", "reader": "agenda_center",
                                "listing_url": "https://rutlandtown.gov/AgendaCenter"}]
    # One town's entry, read back.
    assert archive_only.entry(json.loads(json.dumps(listing)), "5061250")["slug"] == "rutland-town-vt"
    with pytest.raises(KeyError):
        archive_only.entry(listing, "5002500")


def test_towns_takes_a_towns_own_since_and_leaves_out_another_states():
    coverage = state({"5061225": {"archive_since": "2024-07-01", "sources": {"town/minutes/x": source("held")}}})
    rows = [*ROWS, row("Rutland", "2558650", "town", state="MA")]
    listing = archive_only.towns(coverage, rows, "2025-01-01")
    assert [(t["geoid"], t["since"]) for t in listing["towns"]] == [("5061225", "2024-07-01")]


def test_towns_from_the_state_merge_writes_and_a_site_slug_taken():
    """The list from a state as pipeline/coverage_state.py merges it from a night's observations."""
    seen = {"geoid": "5002500", "source": "town/agendas/www.averill.gov", "at": "2026-12-14T03:00:00+00:00",
            "check": "site-check", "result": "readable", "listing_url": "https://www.averill.gov/meetings",
            "reader_exists": True, "reader": "agenda_center"}
    sites = {"5003175": {"site_town": "barre-vt", "site": "https://barre-vt.publick.org", "archive": None}}
    merged, _ = coverage_state.merge(None, "vt", ROWS, [seen], {}, {}, {}, sites, date(2026, 12, 14))
    listing = archive_only.towns(merged, ROWS, "2025-01-01")
    (town,) = listing["towns"]
    assert town["geoid"] == "5002500" and town["sources"][0]["status"] == "opening"
    # With no website in the state, the source's own listing page on its own host gives it.
    assert archive_only.website(town) == "https://www.averill.gov"


def test_website_is_the_towns_or_its_own_sources_site():
    assert archive_only.website({"website": "www.x.gov"}) == "https://www.x.gov"
    assert archive_only.website({"sources": [{"id": "town/agendas/agendacenter",
                                              "listing_url": "https://www.y.gov/AgendaCenter"}]}) == "https://www.y.gov"
    # A vendor's portal isn't the town's website, and a school's or a state portal's source never gives it.
    with pytest.raises(archive_only.NoConfig):
        archive_only.website({"sources": [{"id": "town/minutes/civicclerk",
                                           "listing_url": "https://y.portal.civicclerk.com/"}]})
    with pytest.raises(archive_only.NoConfig):
        archive_only.website({"sources": [{"id": "school/agendas/www.sau.org",
                                           "listing_url": "https://www.sau.org/AgendaCenter"}]})


def beverly_entry():
    return {"geoid": "2505595", "slug": "beverly-ma", "name": "Beverly", "kind": "city", "state": "MA",
            "population": 42000, "website": BASE, "prefix": "archive-only/ma/2505595", "since": "2025-01-01",
            "sources": [{"id": "town/agendas/www.beverlyma.gov", "status": "opening", "reader": "agenda_center"},
                        {"id": "town/minutes/www.beverlyma.gov", "status": "opening", "reader": "civicplus_calendar"}]}


def test_a_config_from_the_helpers_reading_loads_with_its_readers_and_nothing_for_a_person(tmp_path, network,  # noqa: F811
                                                                                        monkeypatch):
    town = beverly_entry()
    found = archive_only.detect(town, FakeClient(city_pages()), network, today=TODAY)
    text = archive_only.config_text(town, found)
    assert new_town.FILL_IN not in text
    config = tomllib.loads(text)
    assert config["meetings"]["agenda_center"] == {"base_url": BASE, "since": "2025-01-01"}
    assert config["meetings"]["civicplus"]["calendars"] == ["Boards and Commissions Meetings"]
    # The bucket and the archive's since are the network's layer's, left out where the same.
    assert config["storage"] == {"prefix": "archive-only/ma/2505595"}
    assert "since" not in config["document_archive"]
    # Read again daily: the listing pass is what finds a town with no site's new documents.
    assert config["document_archive"]["relist_days"] == archive_listing.ARCHIVE_ONLY_RELIST_DAYS == 1
    assert config["town"]["state_abbr"] == "MA" and config["site"]["user_agent"]
    # No site's tables: no sections, no summaries, no domain.
    assert not {"sections", "summaries", "digest", "freshness"} & set(config)
    # It loads as a town's config does, over the network's layers, and its readers' tables pass their checks.
    folder = tmp_path / "archive-town" / "config"
    folder.mkdir(parents=True)
    (folder / "beverly-ma.toml").write_text(text)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", folder)
    monkeypatch.setattr(config_mod, "NETWORK_DIR", network)
    loaded = config_mod.load_config("beverly-ma")
    meeting_sources.check(loaded)
    assert loaded["slug"] == "beverly-ma" and loaded["storage"]["bucket"] == "documents"
    assert loaded["document_archive"]["since"] == "2025-01-01"
    # The listing pass has the readers to run.
    assert [s.name for s in archive_listing.sources(loaded)]


def test_a_since_other_than_the_networks_is_written(network):  # noqa: F811
    town = {**beverly_entry(), "since": "2024-07-01"}
    found = archive_only.detect(town, FakeClient(city_pages()), network, today=TODAY)
    assert tomllib.loads(archive_only.config_text(town, found))["document_archive"] == {
        "since": "2024-07-01", "relist_days": archive_listing.ARCHIVE_ONLY_RELIST_DAYS}


@pytest.mark.parametrize("reader", ["agenda_center", "archive", "civicplus_calendar"])
def test_a_source_that_names_one_of_a_civicplus_sites_readers_keeps_them_all(network, reader):  # noqa: F811
    """The Agenda Center, the Archive Center and the calendar are on one host, and a source is named for its host: it
    names one of them, and the documents may be in another."""
    town = {**beverly_entry(), "sources": [{"id": "town/agendas/www.beverlyma.gov", "status": "opening",
                                            "reader": reader}]}
    pages = [*city_pages(), (r"/Archive\.aspx$", saved("civicplus_archive_index.html"))]
    found = archive_only.detect(town, FakeClient(pages), network, today=TODAY)
    config = tomllib.loads(archive_only.config_text(town, found))
    assert config["meetings"]["agenda_center"]["since"] == "2025-01-01"
    assert config["meetings"]["civicplus"]["calendars"]
    # The Archive Center is read beside the Agenda Center, for what that one lacks.
    assert config["archive"]["index"] == "Archive.aspx" and config["archive"]["minutes_since"] == "2025-01-01"
    # A town's site reads the Agenda Center alone.
    c = new_town.Config({})
    new_town.config_meetings(c, found, "City Council", TODAY, short=False)
    assert "archive" not in tomllib.loads("\n".join(c.lines))


def test_a_portal_no_source_names_is_dropped_beside_a_civicplus_site():
    found = SimpleNamespace(site={"agenda_center": {}, "archive": {}, "civicclerk": {}})
    dropped = archive_only._keep_readers(found, {"sources": [{"reader": "agenda_center"}]})
    assert sorted(found.site) == ["agenda_center", "archive"]
    assert dropped == ["civicclerk: no listed source names it"]


def test_only_the_readers_its_sources_name_are_kept(network):  # noqa: F811
    town = {**beverly_entry(), "sources": [{"id": "town/agendas/civicclerk", "status": "opening",
                                            "reader": "civicclerk"}]}
    with pytest.raises(archive_only.NoConfig, match="agenda_center: no listed source names it"):
        archive_only.detect(town, FakeClient(city_pages()), network, today=TODAY)
    # Sources that name no reader keep what the helper found.
    town = {**beverly_entry(), "sources": [{"id": "town/agendas/www.beverlyma.gov", "status": "opening"}]}
    found = archive_only.detect(town, FakeClient(city_pages()), network, today=TODAY)
    assert "agenda_center" in tomllib.loads(archive_only.config_text(town, found))["meetings"]


def test_a_namesake_drops_a_portal_guessed_from_its_name(network):  # noqa: F811
    home = '<html><body><a href="/minutes">Minutes</a></body></html>'
    url = "https://www.rutlandtown.com"
    pages = [(r"^https://www\.rutlandtown\.com/?$", Page(home, url + "/")),
             (r"api\.civicclerk\.com/v1/Events\?\$filter", saved("civicclerk_events_1.json")),
             (r"api\.civicclerk\.com", saved("civicclerk_events_2.json"))]
    town = {"geoid": "5061250", "slug": "rutland-town-vt", "name": "Rutland", "kind": "town", "state": "VT",
            "namesake": True, "website": url, "prefix": "archive-only/vt/5061250", "since": "2025-01-01",
            "sources": [{"id": "town/minutes/civicclerk", "status": "opening"}]}
    # rutlandvt's portal answers, but it's as much Rutland city's: the town's homepage doesn't link it.
    with pytest.raises(archive_only.NoConfig, match="another municipality"):
        archive_only.detect(town, FakeClient(pages), network, today=TODAY)
    # A town of its own name keeps it.
    found = archive_only.detect({**town, "namesake": False}, FakeClient(pages), network, today=TODAY)
    assert "civicclerk" in tomllib.loads(archive_only.config_text(town, found))["meetings"]


def test_a_state_the_helper_doesnt_know_gives_no_config(network):  # noqa: F811
    town = {**beverly_entry(), "state": "ZZ"}
    with pytest.raises(archive_only.NoConfig, match="ZZ"):
        archive_only.detect(town, FakeClient(city_pages()), network, today=TODAY)


def test_no_config_where_the_helper_stops_or_finds_no_reader(network):  # noqa: F811
    town = beverly_entry()
    checked = [(r"^https://www\.beverlyma\.gov/?$", new_town.BrowserCheck(BASE))]
    with pytest.raises(archive_only.NoConfig, match="browser check"):
        archive_only.detect(town, FakeClient(checked), network, today=TODAY)
    bare = [(r"^https://www\.beverlyma\.gov/?$", Page("<html><body>Welcome</body></html>", BASE + "/"))]
    with pytest.raises(archive_only.NoConfig):
        archive_only.detect(town, FakeClient(bare), network, today=TODAY)
    with pytest.raises(archive_only.NoConfig, match="homepage"):
        archive_only.detect(town, FakeClient([]), network, today=TODAY)


def rhode_island_entry(name="Warren", **extra):
    return {"geoid": "4473760", "slug": f"{name.lower()}-ri", "name": name, "kind": "town", "state": "RI",
            "population": 10000, "prefix": f"archive-only/ri/{name.lower()}", "since": "2025-01-01",
            "sources": [{"id": "state-portal/minutes/opengov.sos.ri.gov", "status": "opening", "reader": "opengov"}],
            **extra}


def portal_feeds(name):
    from tests.test_new_town_helper import opengov_pages
    return opengov_pages(name)[1:]


def test_a_rhode_island_town_with_no_website_is_read_from_the_portal(tmp_path, network, monkeypatch):  # noqa: F811
    town = rhode_island_entry()
    found = archive_only.detect(town, FakeClient(portal_feeds("Warren")), network, today=date(2026, 12, 15))
    text = archive_only.config_text(town, found)
    config = tomllib.loads(text)
    assert config["opengov_meetings"]["prefix"] == "Warren" and config["opengov_meetings"]["every_body"] is True
    assert "base_url" not in config["meetings"] and "archive" not in config
    assert config["town"]["official_site"] == "https://opengov.sos.ri.gov/OpenMeetingsPublic/OpenMeetingDashboard?subtopmenuId=201"
    assert new_town.FILL_IN not in text
    assert any("state's portal alone" in note for _, note in found.notes)
    # It loads, and the listing pass has the portal's reader to run.
    folder = tmp_path / "archive-town" / "config"
    folder.mkdir(parents=True)
    (folder / "warren-ri.toml").write_text(text)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", folder)
    monkeypatch.setattr(config_mod, "NETWORK_DIR", network)
    loaded = config_mod.load_config("warren-ri")
    meeting_sources.check(loaded)
    assert "Fetch Open Meetings portal meetings" in [s.name for s in archive_listing.sources(loaded)]


def test_a_rhode_island_towns_website_isnt_read_where_the_portal_lists_it(network):  # noqa: F811
    # Its website would give a config of its own (an Agenda Center): the portal's is taken, and the website isn't asked.
    town = rhode_island_entry(website=BASE, sources=[{"id": "town/minutes/civicclerk", "reader": "civicclerk"}])
    client = FakeClient(city_pages() + portal_feeds("Warren"))
    found = archive_only.detect(town, client, network, today=date(2026, 12, 15))
    config = tomllib.loads(archive_only.config_text(town, found))
    assert config["opengov_meetings"]["prefix"] == "Warren" and "archive" not in config
    assert "base_url" not in config["meetings"] and not any(k in config for k in ("civicclerk_meetings", "agenda_center"))
    assert not any(url.startswith(BASE) for url in client.urls)
    # The town's own website is still the one it's known by.
    assert config["town"]["official_site"] == BASE
    assert any("state's portal alone" in note for _, note in found.notes)


def test_a_rhode_island_town_the_portal_lists_nothing_of_is_read_from_its_website(network):  # noqa: F811
    from fakes import FakeOpenGov
    empty = [(r"feedType=\d&", Page(FakeOpenGov.feed([])))]
    town = rhode_island_entry(website=BASE, sources=[])
    found = archive_only.detect(town, FakeClient(empty + city_pages()), network, today=date(2026, 12, 15))
    assert any(note.startswith(archive_only.PORTAL_LISTS_NONE) for _, note in found.notes)
    assert "opengov" not in found.site and not any("portal alone" in note for _, note in found.notes)
    # With no website either, there's no config, and the website's reason is said.
    with pytest.raises(archive_only.NoConfig, match="no website"):
        archive_only.detect(rhode_island_entry(), FakeClient(empty), network, today=date(2026, 12, 15))


def test_the_portal_isnt_tried_in_another_state(network):  # noqa: F811
    vt = {**rhode_island_entry(), "state": "VT"}
    with pytest.raises(archive_only.NoConfig, match="no website"):
        archive_only.detect(vt, FakeClient(portal_feeds("Warren")), network, today=date(2026, 12, 15))


def test_a_portal_that_doesnt_answer_gives_no_config(network):  # noqa: F811
    # Not the town's website in its place: the town waits for the portal.
    from pipeline.http import FetchError
    down = [(r"opengov\.sos\.ri\.gov", FetchError("opengov.sos.ri.gov: HTTP 503", 503))]
    with pytest.raises(archive_only.NoConfig, match="portal couldn't be read.*HTTP 503"):
        archive_only.detect(rhode_island_entry(website=BASE), FakeClient(down + city_pages()), network,
                            today=date(2026, 12, 15))


def test_the_command_writes_the_list(tmp_path):
    coverage = state({"5061225": {"sources": {"town/minutes/x": source("held")}}})
    (tmp_path / "vt.json").write_text(json.dumps(coverage))
    with open(tmp_path / "m.csv", "w") as f:
        f.write("state,name,kind,geoid,geo_type,population,population_vintage,population_2020\n")
        f.writelines(",".join(r[k] for k in ("state", "name", "kind", "geoid", "geo_type", "population",
                                              "population_vintage", "population_2020")) + "\n" for r in ROWS)
    assert archive_only.main(["towns", "vt", "--state", str(tmp_path / "vt.json"), "--municipalities",
                              str(tmp_path / "m.csv"), "--since", "2025-01-01", "--out", str(tmp_path / "out.json")]) == 0
    listing = json.loads((tmp_path / "out.json").read_text())
    assert [t["slug"] for t in listing["towns"]] == ["rutland-city-vt"]
    # One town's config: a geoid not listed is an error (1); a town the helper gives nothing for is 3.
    assert archive_only.main(["config", "--towns", str(tmp_path / "out.json"), "--geoid", "5002500"]) == 1
    assert archive_only.main(["config", "--towns", str(tmp_path / "out.json"), "--geoid", "5061225"]) == 3


def test_a_state_portal_reader_named_by_the_sources_is_kept_and_the_others_dropped():
    from types import SimpleNamespace
    found = SimpleNamespace(site={"agenda_center": [{"x": 1}], "opengov": {"prefix": "Barrington"}, "home": ""})
    town = {"sources": [{"id": "state-portal/minutes/opengov", "reader": "opengov"}]}
    dropped = archive_only._keep_readers(found, town)
    assert set(found.site) == {"opengov", "home"}
    assert dropped == ["agenda_center: no listed source names it"]
