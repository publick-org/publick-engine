"""The About page (site/pages/about/index.html): what the site is, what it has, who makes it, and how to reach
them. Its sources, data status, checks, reuse terms and full privacy notes are on /about/details/."""
import re

from pipeline import build_site, i18n


def main_of(html: str) -> str:
    return re.search(r"<main.*?</main>", html, re.S).group(0)


def test_about_page_says_what_the_site_has(site_dir):
    about = main_of((site_dir / "about" / "index.html").read_text())
    assert '<p class="lede">An independent site about city government in Gloucester. The city doesn\'t run it.</p>' in about
    # What the site has, from the sections the town lists, with its governing body.
    assert ("<p>Here you'll find agendas and minutes for the City Council and other boards, 311 requests, building permits, "
            "budget and tax figures, school results, housing data, and who represents you.</p>") in about
    assert "No one reads the summaries before they're posted." in about
    assert 'href="/about/details/#checks">how it was checked</a>' in about
    assert '<a href="/feed.xml">RSS feed</a>' in about and 'from the <a href="/streets/">street lookup</a>' in about
    assert 'Email me at <a href="mailto:gloucester-ma@publick.org">' in about
    # The link to the privacy details is its own sentence, after a space.
    assert ' <a href="/about/details/#privacy">Privacy details</a>.' in about
    # The fixture town names no maker: no "Who makes it".
    assert 'id="who"' not in about
    # What moved to the details page.
    for moved in ('id="sources"', 'id="data-status"', 'id="ai"', 'id="reuse"', "Publick Occurrences"):
        assert moved not in about


def test_details_page_has_the_sources_and_checks(site_dir):
    details = (site_dir / "about" / "details" / "index.html").read_text()
    assert "<title>Sources and methods – Gloucester Publick</title>" in details
    assert '<nav aria-label="Breadcrumb" class="breadcrumb"><ol><li><a href="/about/">About</a></li></ol></nav>' in details
    for anchor in ("sources", "data-status", "ai", "checks", "reuse", "privacy"):
        assert f'id="{anchor}"' in details, anchor
    assert "I count page visits to see which pages people use." in details
    assert "We " not in main_of(details)


def test_who_makes_it_names_the_maker_and_counts_the_networks_towns(tmp_path, monkeypatch):
    from conftest import BUILT_AT
    from pipeline.config import load_config
    network = tmp_path / "network"
    for town in ("alpha-ma", "beta-nh", "gamma-vt"):
        (network / "towns" / town / "config").mkdir(parents=True)
        (network / "towns" / town / "config" / f"{town[:-3]}.toml").write_text("")
    town = load_config("gloucester")
    town["site"] = {**town["site"], "maker": "Ada Lovelace", "network_url": "https://example.org", "languages": ["en", "es"]}
    town["sections"] = [s for s in town["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("drive_meetings", "seeclickfix", "permits", "finance", "schools", "housing", "labor",
                  "freshness", "storage", "officials", "alerts"):
        town.pop(table, None)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    monkeypatch.setattr(build_site, "NETWORK_DIR", network)
    build_site.build("gloucester", tmp_path / "site", data_dir=tmp_path / "data", now=BUILT_AT)
    about = main_of((tmp_path / "site" / "about" / "index.html").read_text())
    assert ('<h2 id="who">Who makes it</h2>\n<p>I\'m Ada Lovelace. I make <a href="https://example.org"'
            in about)
    assert ("Publick</a>, which runs this site and ones like it for 3 towns and cities. "
            "I'm not a reporter. Everything here comes from public records.</p>") in re.sub(r"<span[^>]*>[^<]*</span>", "", about)
    assert "<p>Here you'll find agendas and minutes for the City Council and other boards.</p>" in about
    spanish = main_of((tmp_path / "site" / "es" / "about" / "index.html").read_text())
    assert "Soy Ada Lovelace. Hago" in spanish and "para 3 pueblos y ciudades." in spanish


def test_network_towns_outside_a_network(monkeypatch):
    monkeypatch.setattr(build_site, "NETWORK_DIR", None)
    assert build_site.network_towns() is None


def test_in_words():
    with i18n.use("en"):
        assert build_site.in_words([]) == ""
        assert build_site.in_words(["a"]) == "a"
        assert build_site.in_words(["a", "b"]) == "a and b"
        assert build_site.in_words(["a", "b", "c"]) == "a, b, and c"
    with i18n.use("es"):
        assert build_site.in_words(["a", "b"]) == "a y b"
        assert build_site.in_words(["a", "b", "c"]) == "a, b y c"
