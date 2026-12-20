"""Structural checks on the built HTML: every page is well-formed for assistive
technology and every internal link resolves."""

import asyncio
import copy
import csv
import html
import json
import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse

import pytest

from pipeline import build_site, factcheck, i18n, structured
from pipeline import search_index as site_search


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.attrs = []
        self.links = []
        self.ids = set()
        self.html_lang = None
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append(tag)
        self.attrs.append((tag, attrs))
        if tag == "html":
            self.html_lang = attrs.get("lang")
        if tag == "title":
            self._in_title = True
        if "id" in attrs:
            self.ids.add(attrs["id"])
        for key in ("href", "src"):
            if attrs.get(key):
                self.links.append(attrs[key])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def parse(path):
    p = PageParser()
    p.feed(path.read_text(encoding="utf-8"))
    return p


def test_expected_pages_exist(site_dir, config):
    assert (site_dir / "index.html").exists()
    assert (site_dir / "404.html").exists()
    for section in config["sections"]:
        assert (site_dir / section["slug"] / "index.html").exists(), section["slug"]
    assert (site_dir / "about" / "accessibility" / "index.html").exists()


def test_support_files(site_dir, config):
    assert (site_dir / "CNAME").read_text().strip() == config["site"]["domain"]
    assert (site_dir / ".nojekyll").exists()
    sitemap = (site_dir / "sitemap.xml").read_text()
    assert f"https://{config['site']['domain']}/311/" in sitemap
    assert "404" not in sitemap
    assert "sitemap.xml" in (site_dir / "robots.txt").read_text()
    # The icon at the root, where crawlers ask for it, and one sized for search results.
    assert (site_dir / "favicon.ico").read_bytes() == (site_dir / "static" / "favicon.ico").read_bytes()
    assert (site_dir / "favicon.ico").read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert '<link rel="icon" href="/static/favicon-96.png" type="image/png" sizes="96x96">' in (site_dir / "index.html").read_text()
    assert (site_dir / "static" / "favicon-96.png").exists()


def test_footer_names_the_network(page_files, config):
    network = config["site"]["network"]
    for page in page_files:
        html = page.read_text()
        assert f"Part of {network}, free to" in html, page


def test_support_link_only_when_the_network_sets_one(tmp_path, page_files, data_dir, config):
    """With [site] support_url, the footer of every page and the About page link it, in each language; without it,
    no page does."""
    from conftest import BUILT_AT
    assert config["site"].get("support_url") is None
    assert not any("Support Publick" in page.read_text() for page in page_files)
    url = "https://example.org/support"
    town = copy.deepcopy(config)
    town["site"]["support_url"] = url
    town["site"]["languages"] = ["en", "es"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", tmp_path / "site", data_dir=data_dir, now=BUILT_AT)
    site = tmp_path / "site"
    # An outside link, so it opens in a new tab and says so, as the footer's others do.
    a = f'<a href="{url}" class="external" target="_blank" rel="noopener">'
    link = f'<li>{a}Support Publick<span class="visually-hidden"> (opens in new tab)</span></a></li>'
    for page in site.rglob("*.html"):
        text = page.read_text()
        if 'class="footer-links"' in text and not page.is_relative_to(site / "es"):
            assert link in text, page
    for page in (site / "es").rglob("*.html"):
        text = page.read_text()
        if 'class="footer-links"' in text:
            assert f'<li>{a}Apoye a Publick<span class="visually-hidden">' in text, page
    about = (site / "about" / "index.html").read_text()
    assert f'<p>{a}Support Publick<span class="visually-hidden"> (opens in new tab)</span></a>.</p>' in about[:about.index('class="footer-links"')]
    spanish = (site / "es" / "about" / "index.html").read_text()
    assert f'<p>{a}Apoye a Publick<span class="visually-hidden">' in spanish
    # An empty value, or only spaces, is no link.
    town["site"]["support_url"] = "  "
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", tmp_path / "blank", data_dir=data_dir, now=BUILT_AT)
    assert not any("Support Publick" in p.read_text() or "Apoye a" in p.read_text()
                   for p in (tmp_path / "blank").rglob("*.html"))


def test_network_about_link_only_with_a_network_url(tmp_path, page_files, data_dir, config):
    """With [site] network_url, every page's footer links the network's About page, named for the network in each
    language; without it, no page does."""
    from conftest import BUILT_AT
    assert config["site"].get("network_url") is None
    assert not any(">About Publick<" in page.read_text() for page in page_files)
    town = copy.deepcopy(config)
    town["site"]["network_url"] = "https://publick.org/"
    town["site"]["languages"] = ["en", "es"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", tmp_path / "site", data_dir=data_dir, now=BUILT_AT)
    site = tmp_path / "site"
    footers = [(page, page.read_text()) for page in site.rglob("*.html")]
    footers = [(page, text[text.index('class="footer-links"'):]) for page, text in footers if 'class="footer-links"' in text]
    assert footers
    for page, footer in footers:
        if page.is_relative_to(site / "es"):
            assert '<a href="https://publick.org/about/" hreflang="en"' in footer, page
            assert ">Acerca de Publick<" in footer, page
        else:
            assert '<a href="https://publick.org/about/"' in footer and ">About Publick<" in footer, page


def test_share_image(site_dir, config):
    image = f"https://{config['site']['domain']}/static/share/{config['slug']}.png"
    assert f'<meta property="og:image" content="{image}?v=' in (site_dir / "311" / "index.html").read_text()
    assert (site_dir / "static" / "share" / f"{config['slug']}.png").exists()


def test_every_page_has_accessible_structure(page_files):
    titles = set()
    for path in page_files:
        p = parse(path)
        name = path.name if path.name != "index.html" else str(path.parent.name or "/")
        assert p.html_lang == "en", name
        assert p.title.strip(), f"{name}: missing <title>"
        assert p.title not in titles, f"{name}: duplicate <title> {p.title!r}"
        titles.add(p.title)
        assert p.tags.count("h1") == 1, f"{name}: needs exactly one <h1>"
        assert p.tags.count("main") == 1, f"{name}: needs one <main>"
        assert "header" in p.tags and "footer" in p.tags and "nav" in p.tags, name
        # Skip link is the first focusable element and targets <main>.
        first_link = next(a for t, a in p.attrs if t == "a")
        assert first_link.get("href") == "#main", f"{name}: skip link must come first"
        assert "main" in p.ids
        # Every <img> needs an alt attribute (empty is fine for decoration).
        for tag, attrs in p.attrs:
            if tag == "img":
                assert "alt" in attrs, f"{name}: <img> without alt"


def test_internal_links_resolve(site_dir, page_files):
    for path in page_files:
        p = parse(path)
        for link in p.links:
            url = urlparse(link)
            if url.scheme or url.netloc or link.startswith("mailto:"):
                continue
            if link.startswith("#"):
                assert link[1:] in p.ids, f"{path}: broken anchor {link}"
                continue
            target = site_dir / url.path.lstrip("/")
            if url.path.endswith("/"):
                target = target / "index.html"
            assert target.exists(), f"{path.relative_to(site_dir)}: broken link {link}"
            if url.fragment:
                assert url.fragment in parse(target).ids, f"{path}: broken anchor {link}"


@pytest.mark.parametrize("rel", ["about/index.html", "about/accessibility/index.html"])
def test_contact_route_present(site_dir, rel):
    html = (site_dir / rel).read_text()
    assert "/issues" in html
    assert 'href="mailto:gloucester-ma@publick.org"' in html


def test_report_buttons_open_an_email(site_dir):
    page = (site_dir / "meetings" / "past" / "index.html").read_text()
    assert 'class="report-link" href="mailto:gloucester-ma@publick.org?subject=Correction' in page


def test_meeting_pages(site_dir):
    page = (site_dir / "meetings" / "2026-09-28-licensing-board" / "index.html").read_text()
    assert "Cancelled" in page
    assert "Marked cancelled on the city calendar." in page
    hrc = (site_dir / "meetings" / "2026-09-28-human-rights-commission" / "index.html").read_text()
    assert "/meetings/agendas/20124.pdf" in hrc
    assert "scanned image" in hrc
    assert (site_dir / "meetings" / "agendas" / "20124.pdf").exists()
    arts = (site_dir / "meetings" / "2026-09-29-committee-for-the-arts" / "index.html").read_text()
    assert "Removed from the city calendar." in arts
    # A committee's page is named for the board it's listed under ("Ordinances & Administration Meeting"
    # on the calendar) and the day.
    committee = (site_dir / "meetings" / "2026-10-05-city-council-ordinances-and-administration-committee" / "index.html").read_text()
    assert "<h1>City Council Ordinances &amp; Administration Committee – Oct 5, 2026</h1>" in committee
    # A meeting to come says where and when at the top, then what's on the agenda, then how to take part.
    assert committee.index('<dl class="facts">') < committee.index('<h2 id="agenda">') < committee.index('<h2 id="take-part">')


def test_home_lists_this_weeks_meetings(site_dir):
    home = (site_dir / "index.html").read_text()
    assert "Coming up" in home and "What happened" in home
    for label in ("Open 311 requests", "Time to acknowledge a 311 request", "Average single-family tax bill", "Unemployment rate"):
        assert label in home
    assert "↓ 0.5 pts from July 2025" in home and "↑ 3.0% from last year" in home
    assert "/meetings/2026-10-05-city-council-ordinances-and-administration-committee/" in home


def test_outbound_and_pdf_links_open_in_new_tab_with_warning(page_files, config):
    """Visitors keep their place on the site; screen readers hear that a new tab opens."""
    import re
    own = {config["site"]["domain"], "www." + config["site"]["domain"]}
    checked = 0
    for path in page_files:
        html = path.read_text()
        for attrs, text in re.findall(r"<a\b([^>]*)>(.*?)</a>", html, re.S):
            href = re.search(r'href="([^"]*)"', attrs).group(1)
            url = urlparse(href)
            outbound = url.scheme in ("http", "https") and url.hostname not in own
            if outbound or url.path.endswith(".pdf"):
                checked += 1
                assert 'target="_blank"' in attrs and 'rel="noopener"' in attrs, f"{path}: {href}"
                assert "(opens in new tab)" in text, f"{path}: {href} missing new-tab warning"
            else:
                assert "target=" not in attrs, f"{path}: internal link {href} should open in place"
    assert checked > 0


def test_ai_preview_is_labeled_and_linked(site_dir):
    page = (site_dir / "meetings" / "2026-09-28-human-rights-commission" / "index.html").read_text()
    assert "Summary written by AI" in page
    assert "Read the full agenda" in page
    assert "https://www.gloucester-ma.gov/Archive.aspx?ADID=20124" in page
    assert "<script" not in page.split("transcript-body")[1][:2000]
    # The fixture agenda is a scan, so its full text is a labeled AI transcription.
    assert "Transcribed by AI from the city's scanned PDF." in page


@pytest.mark.parametrize("record, shown, hidden", [
    ({"transcript": "# Minutes\n\nApproved.", "transcript_source": "pdf"},
     "From the city's PDF, word for word.", "Transcribed by AI"),
    ({"transcript": "# Minutes\n\nApproved.", "transcript_source": "ai"},
     "Transcribed by AI from the city's scanned PDF.", "word for word"),
    # Saved before the source was recorded: those were all transcribed by AI.
    ({"transcript": "# Minutes\n\nApproved."}, "Transcribed by AI from the city's scanned PDF.", "word for word"),
    # A scan, waiting for its transcription.
    ({"plain_text": "", "needs_transcript": True}, "The minutes are a scanned document. A readable version of the full text will be added here",
     "Read the full minutes"),
    # A PDF with text a screen reader can read: it's the full text.
    ({"plain_text": "Approved.", "needs_transcript": False}, "The full text is in the city's PDF, linked below.",
     "Read the full minutes"),
])
def test_full_text_says_where_it_came_from(record, shown, hidden):
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(str(build_site.SITE_DIR / "templates")), autoescape=True,
                      extensions=["jinja2.ext.i18n"])
    env.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True, pgettext=i18n.pgettext)
    env.policies["ext.i18n.trimmed"] = True
    env.filters.update(markdown=build_site.full_text_markdown, date=build_site.format_date, time=build_site.format_time,
                       timestamp=build_site.format_timestamp, filesize=build_site.format_bytes)
    html = env.from_string('{% from "macros.html" import full_text %}{{ full_text("minutes", r) }}').render(r=record)
    assert shown in html and hidden not in html


def test_scorecard_page(site_dir):
    page = (site_dir / "311" / "index.html").read_text()
    assert "Requests, past 12 months" in page
    assert "Ward 1" in page
    assert "CC BY-NC-SA 3.0" in page
    assert (site_dir / "311" / "methodology" / "index.html").exists()


def test_meeting_known_from_minutes(site_dir, data_dir):
    store = json.loads((data_dir / "meetings" / "meetings.json").read_text())
    archived = next(m for m in store.values() if m.get("source") == "archive")
    page = (site_dir / "meetings" / archived["slug"] / "index.html").read_text()
    assert "What was decided" in page
    assert 'class="decision-rows"' in page
    assert "Archive Center" in page
    assert f"/meetings/minutes/{archived['minutes'][0]['file']}" in page


def test_311_ward_and_category_pages_and_csv(site_dir):
    assert (site_dir / "311" / "ward" / "1" / "index.html").exists()
    categories = list((site_dir / "311" / "category").iterdir())
    assert categories
    header = (site_dir / "311" / "data" / "by-category.csv").read_text().splitlines()[0]
    assert header.startswith("category,requests,closed,still_open")


def test_311_monthly_charts_have_tables(site_dir):
    """The Accessibility page says every chart has a table with the same numbers."""
    for page in (site_dir / "311" / "ward" / "1" / "index.html", next((site_dir / "311" / "category").iterdir()) / "index.html"):
        html = page.read_text()
        chart = html.index('<div class="columns" role="img"')
        table = html[chart:html.index('<h2', chart)]
        assert "See as a table" in table and "<th scope=\"col\">Month</th>" in table
        first_row = re.search(r'<tr><th scope="row">([^<]+)</th><td class="num">([\d,]+)</td></tr>', table)
        assert first_row, page


def test_city_report_button_on_311_and_street_pages(site_dir, config):
    # The build marks it as off-site (class "external", a new tab, hidden text saying so).
    button = re.compile(r'<a class="[^"]*\bbutton\b[^"]*" href="' + re.escape(config["seeclickfix"]["report_url"])
                        + r'"[^>]*>Report a problem to the city<')
    ward = next((site_dir / "311" / "ward").iterdir())
    category = next((site_dir / "311" / "category").iterdir())
    for page in (site_dir / "311", site_dir / "streets", ward, category):
        assert len(button.findall((page / "index.html").read_text())) == 1, page


def test_meeting_list_preview_is_about_the_business(site_dir):
    home = (site_dir / "index.html").read_text()
    assert "operations director and a draft plan for recruiting a student member" in home
    assert "will meet on" not in home


def test_preview_line_fallbacks():
    from pipeline.build_site import line_and_source

    def preview_line(meeting):
        return line_and_source(meeting)[0]

    assert preview_line({"preview": {"items": ["Budget transfer", "Grant acceptance."]}}) == "Budget transfer; Grant acceptance."
    assert preview_line({"minutes_summary": {"decisions": ["Approved X, 5-0.", "Denied Y"]}, "preview": {"headline": "H"}}) == "Approved X, 5-0."
    long = "Recommended the City Council approve payment of prior year invoices and obligations from the School CFO's memo dated August 31, 2026, in the amount of $51,317.23"
    clipped = preview_line({"minutes_summary": {"decisions": [long]}})
    assert len(clipped) <= 141 and clipped.endswith("…")
    assert preview_line({"minutes_summary": {"is_minutes": False, "decisions": []}, "preview": {"headline": "H"}}) == "H"
    assert preview_line({}) is None


def test_repeat_locations_page_and_maps(site_dir):
    import csv
    page = (site_dir / "311" / "repeat-locations" / "index.html").read_text()
    assert "<h1>Repeat locations</h1>" in page
    assert "/static/js/map.js?v=" in page
    main = (site_dir / "311" / "index.html").read_text()
    data = json.loads(main.split('id="map-data-recent">')[1].split("</script>")[0])
    assert data and all({"lat", "lng", "title", "url"} <= p.keys() for p in data)
    # The map is an extra: the same requests are listed as text, including any without a map location.
    assert main.count('href="https://seeclickfix.com/issues/') >= len(data)
    rows = list(csv.reader((site_dir / "311" / "data" / "recent-open.csv").open()))
    assert rows[0] == ["id", "submitted", "category", "location", "ward", "url"] and len(rows) >= len(data) + 1
    assert (site_dir / "311" / "data" / "repeat-locations.csv").exists()
    assert (site_dir / "static" / "vendor" / "leaflet" / "leaflet.js").exists()


def test_schools_page(site_dir):
    page = (site_dir / "schools" / "index.html").read_text()
    assert "Graduation rate" in page and "84.7%" in page and "State 89.3%" in page
    assert 'href="https://gloucesterschoolsreport.com"' in page
    # A tab on the other pages of its group in the menu.
    assert 'href="/schools/"' in (site_dir / "budget" / "index.html").read_text()


def test_site_search_page(site_dir):
    """The search page: its box, its script, searches to try from the town's own data, and WebAssembly allowed for
    Pagefind on it alone. The meetings page's and the home page's forms lead to it."""
    page = (site_dir / "search" / "index.html").read_text()
    assert 'id="search-q" name="q"' in page and "/static/js/search.js?v=" in page
    assert "'wasm-unsafe-eval'" in page and "'wasm-unsafe-eval'" not in (site_dir / "index.html").read_text()
    tries = re.findall(r'<ul class="search-try"[^>]*>(.*?)</ul>', page, re.S)[0]
    assert ">tax rate</a>" in tries and ">City Council</a>" in tries
    for path in ("index.html", "meetings/index.html"):
        assert 'action="/search/"' in (site_dir / path).read_text(), path
    # The meetings' own search moved to it; the Worker sends its address on, with its ?q=.
    assert json.loads((site_dir / build_site.REDIRECTS_FILE).read_text())["/meetings/search/"] == "/search/"


def test_search_index(site_dir):
    """Pagefind's index of the site, within its size limit, with only the files the search page uses; pages give it
    their main content and kind, and each decision is a result of its own, at its own address."""
    assert site_search.check(site_dir) == []
    assert not (site_dir / "pagefind" / "pagefind-ui.js").exists()
    results = site_search.results(site_dir, "en")
    kinds = {r["filters"]["kind"][0] for r in results}
    assert kinds == {"decision", "meeting", "page"}
    decisions = [r for r in results if r["filters"]["kind"] == ["decision"]]
    assert len({r["url"] for r in decisions}) == len(decisions)
    assert all(re.match(r"/meetings/[^/]+/#minutes:~:text=", r["url"]) and r["meta"]["date"] for r in decisions)
    urls = {r["url"] for r in results}
    assert "/" not in urls and "/search/" not in urls and not any(u.startswith("/digest/") for u in urls)
    [budget] = [r for r in results if r["url"] == "/budget/"]
    assert budget["meta"]["crumb"] == "Data › Budget & taxes"
    # A meeting is found by its own text, not its decisions, which are results of their own.
    meeting = next(r for r in results if r["filters"]["kind"] == ["meeting"])
    assert not any(d["content"] in meeting["content"] for d in decisions if d["url"].startswith(meeting["url"]))
    # Each meeting is upcoming or past as of the build (2026-10-02), as the meetings page has it, for the search to
    # list upcoming meetings first.
    meetings = {r["url"]: r["filters"]["when"] for r in results if r["filters"]["kind"] == ["meeting"]}
    assert set(map(tuple, meetings.values())) == {("upcoming",), ("past",)}
    assert meetings["/meetings/2026-10-01-board-of-assessors/"] == ["past"]
    # And each meeting's page has its sort key, without which a sorted search leaves it out (decision records
    # can't be made without one).
    for url in meetings:
        page = (site_dir / url.strip("/") / "index.html").read_text()
        assert re.search(r'data-pagefind-sort="date">\d{4}-\d\d-\d\dT\d\d:\d\d /meetings/', page), url


def test_search_index_reads_each_reply_without_waiting(tmp_path, monkeypatch):
    """Each record added to the index is a reply from Pagefind's indexer, read as soon as it comes: Pagefind's package
    waits 0.1 s before reading each one, which at a big town's thousands of decisions was most of its build."""
    waits = []
    sleep = asyncio.sleep

    async def counted(delay, *args, **kwargs):
        waits.append(delay)
        return await sleep(delay, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", counted)
    (tmp_path / "index.html").write_text('<html lang="en"><body><main><p>The meetings.</p></main></body></html>')
    meeting = {"date": "2026-10-07", "start_time": "18:00", "url": "/meetings/2026-10-07-city-council/"}
    taken = set()
    records = [site_search.decision_record(text, site_search.decision_url(meeting["url"], text, taken), "City Council",
                                           "October 7, 2026", "en", site_search.sort_key(meeting, n))
               for n, text in enumerate(f"Approved item {n} of the agenda, 9-0." for n in range(200))]
    site_search.write(tmp_path, records)
    assert sum(r["filters"].get("kind") == ["decision"] for r in site_search.results(tmp_path, "en")) == 200
    assert len(waits) < 10


def test_search_sort_keys():
    """Meetings and decisions sort by date and time; a meeting's decisions, newest first, in the minutes' order."""
    m = {"date": "2026-10-07", "start_time": "18:00", "url": "/meetings/2026-10-07-city-council/"}
    keys = [site_search.sort_key(m, n) for n in range(3)]
    assert keys == sorted(keys, reverse=True) and all(k.startswith(site_search.sort_key(m)) for k in keys)
    earlier = dict(m, start_time=None)
    later = dict(m, date="2026-10-08", start_time="09:00", url="/meetings/2026-10-08-a/")
    assert site_search.sort_key(earlier) < site_search.sort_key(m) < site_search.sort_key(later, 5)
    # A time with one digit for the hour still sorts before a later one the same day.
    assert site_search.sort_key(dict(m, start_time="9:00")) < site_search.sort_key(m)


def test_decision_urls_are_each_their_own():
    taken = set()
    first = site_search.decision_url("/m/", "Approved the budget for the schools, 7-0.", taken)
    second = site_search.decision_url("/m/", "Approved the budget for the schools, 5-2.", taken)
    assert first == "/m/#minutes:~:text=Approved%20the%20budget%20for%20the%20schools%2C"
    assert second != first and second.startswith(first.replace("%2C", ""))
    assert site_search.decision_url("/m/", "Approved the budget for the schools, 7-0.", taken) not in (first, second)


def test_budget_page(site_dir):
    page = (site_dir / "budget" / "index.html").read_text()
    assert "$140.6M" in page and "Fiscal year 2025" in page
    # The fiscal year of the spending it leads with, as searches for a budget name it.
    assert "<title>Gloucester, MA FY 2025 city budget: revenue and spending</title>" in page
    assert "State median $4,297" in page
    assert 'href="/budget/"' in (site_dir / "index.html").read_text()
    spending = (site_dir / "budget" / "data" / "spending.csv").read_text().splitlines()
    assert spending[0].startswith("fiscal_year,total,") and spending[-1].startswith("2025,140559783,")
    reserves = (site_dir / "budget" / "data" / "reserves.csv").read_text().splitlines()
    assert reserves[-1] == "2026,4112161,"


def test_housing_page(site_dir):
    page = (site_dir / "housing" / "index.html").read_text()
    assert "8.04%" in page and "$601K" in page and "±$17,698" in page
    assert "2020–2024" in page and "partly estimated" in page
    permits = (site_dir / "housing" / "data" / "permits.csv").read_text().splitlines()
    assert permits[0].startswith("year,homes,") and permits[-1].startswith("2025,77,")


def test_model_markdown_keeps_only_safe_links():
    html = build_site.render_markdown(
        "[a](javascript:alert(1)) [b](https://example.org) ![c](https://tracker.example/p.png) <script>x</script>")
    assert "javascript:" not in html and "<img" not in html and "<script" not in html
    assert '<a href="https://example.org" rel="nofollow ugc">b</a>' in html and "c" in html


def test_a_documents_full_text_shows_its_links_as_text():
    """A document's full text (the pages' markdown filter, full_text_markdown()) can link anyone's words anywhere: each
    link is its words and address, as text."""
    text = ("Join at [https://zoom.us/j/123](https://zoom.us/j/123). [Official results](https://recall.example/sign?a=1&b=2)"
            " [x](javascript:alert(1))")
    html = build_site.render_markdown(text, links=False)
    assert "<a " not in html and "javascript:" not in html
    assert "Join at https://zoom.us/j/123." in html
    assert "Official results (https://recall.example/sign?a=1&amp;b=2)" in html
    full = build_site.full_text_markdown(text)
    assert "<a " not in full and "Official results (https://recall" in full


def test_capitalize_first_escapes_plain_text_but_not_safe_html():
    from markupsafe import Markup
    assert build_site.capitalize_first("agenda items & <b>permits</b>") == "Agenda items &amp; &lt;b&gt;permits&lt;/b&gt;"
    assert build_site.capitalize_first(Markup('<a href="mailto:x@y.org">write</a>')) == '<a href="mailto:x@y.org">write</a>'
    assert build_site.capitalize_first(Markup("write to <a>us</a>")) == "Write to <a>us</a>"


def test_pages_set_a_content_security_policy(page_files):
    for path in page_files:
        html = path.read_text()
        assert "Content-Security-Policy" in html and "script-src 'self'" in html, path


def test_glossary_matches_terms_and_boards():
    from pipeline.build_site import glossary_for
    entries = [{"term": "PERAC", "definition": "d"}, {"term": "executive session", "definition": "d"},
               {"term": "M.G.L.", "definition": "d"}, {"term": "COA", "definition": "d", "bodies": ["Historic District Commission"]}]
    meeting = {"body": "Council on Aging Board",
               "preview": {"summary": "Enter Executive Session under M.G.L. Ch. 30A.", "items": ["Review of COA budget"], "transcript": ""}}
    assert [e["term"] for e in glossary_for(meeting, entries)] == ["executive session", "M.G.L."]
    meeting = {"body": "Historic District Commission", "preview": {"summary": "A COA for 38 Pleasant St; perac is not an acronym here."}}
    assert [e["term"] for e in glossary_for(meeting, entries)] == ["COA"]
    assert glossary_for({"body": "X"}, entries) == []


def test_decisions_page_and_csv(site_dir):
    import csv
    page = (site_dir / "meetings" / "past" / "index.html").read_text()
    assert "<h1>Past meetings</h1>" in page and 'href="/meetings/decisions/">Decisions</a> lists' in page
    decisions = (site_dir / "meetings" / "decisions" / "index.html").read_text()
    assert "<h1>Decisions</h1>" in decisions
    rows = list(csv.reader((site_dir / "meetings" / "data" / "decisions.csv").open()))
    assert rows[0] == ["meeting_date", "board", "kind", "decision", "meeting_url", "minutes_url", "source", "recording_url",
                       "document_sha256"]
    assert {r[2] for r in rows[1:]} <= {"decided", "recommended", "procedural"}
    # Each decision names the document it was read from, by the sha256 the open data export gives it.
    export = json.loads((site_dir / "data" / "meetings.json").read_text())
    shas = {d["sha256"] for m in export["meetings"] for k in ("minutes", "recording") if (d := m.get(k)) and d.get("sha256")}
    assert rows[1:] and all(r[8] in shas for r in rows[1:] if r[6] == "minutes")
    # The download is on the Decisions page, not the Past meetings page.
    assert 'href="/meetings/data/decisions.csv" download' in decisions and "decisions.csv" not in page
    # The home page's "What happened" links every past meeting, those without decisions too.
    home = (site_dir / "index.html").read_text()
    assert 'href="/meetings/past/">All past meetings' in home


def test_saved_pdfs_pages(site_dir):
    """Each PDF saved in the town's bucket, to its meeting's page (for the network's Worker); the tests keep PDFs in
    the site, which serves them itself, so the list is empty."""
    from pipeline.build_site import DOCUMENT_PAGES_FILE, document_pages
    assert json.loads((site_dir / DOCUMENT_PAGES_FILE).read_text(encoding="utf-8")) == {}
    site, page, other = "https://t-ma.publick.org", "https://t-ma.publick.org/meetings/a/", "https://t-ma.publick.org/meetings/b/"
    pdf = lambda name: {"saved_copy_url": f"https://files.publick.org/t-ma/minutes/{name}.pdf"}
    rows = [{"url": page, "agenda": {"saved_copy_url": f"{site}/meetings/agendas/x.pdf"}, "minutes": pdf("m")},
            {"url": other, "agenda": pdf("m"), "minutes": None},
            {"url": other, "agenda": {"saved_copy_url": None}, "minutes": pdf("n")}]
    # The site's own copies aren't listed, and a PDF saved for two meetings goes to the first.
    assert document_pages(rows, site) == {"https://files.publick.org/t-ma/minutes/m.pdf": page,
                                          "https://files.publick.org/t-ma/minutes/n.pdf": other}


def test_open_data_export(site_dir, data_dir):
    """/data/meetings.json: every meeting the site lists, in its documented format, with what the
    meeting pages show of each summary and decision, and no costs."""
    from pipeline.build_site import EXPORT_VERSION
    export = json.loads((site_dir / "data" / "meetings.json").read_text(encoding="utf-8"))
    assert export["format"] == "publick-meetings" and export["version"] == EXPORT_VERSION
    assert export["documentation"] == "https://gloucester-ma.publick.org/data/"
    assert export["town"] == {"name": "Gloucester", "state": "Massachusetts", "state_abbr": "MA",
                              "site": "https://gloucester-ma.publick.org/"}
    assert export["license"]["url"] == "https://creativecommons.org/licenses/by/4.0/"
    rows = export["meetings"]
    assert [r["date"] for r in rows] == sorted(r["date"] for r in rows)
    pages = {p.parent.name for p in (site_dir / "meetings").glob("20*/index.html")}
    assert {urlparse(r["url"]).path.strip("/").split("/")[-1] for r in rows} <= pages
    assert len({r["id"] for r in rows}) == len(rows)
    assert {r["status"] for r in rows} <= {"scheduled", "cancelled", "postponed", "rescheduled"}
    assert "cost" not in json.dumps(export)
    docs = [(r, kind, r[kind]) for r in rows for kind in ("agenda", "minutes") if r[kind]]
    assert any(d["summary"] for _, _, d in docs)
    # The city's link to each document, as its listing gives it or else the saved document's own.
    assert all(r["agenda_url"] == r["agenda"]["url"] for r in rows if r["agenda"])
    assert all(r["minutes_url"] == r["minutes"]["url"] for r in rows if r["minutes"])
    for r, kind, d in docs:
        assert d["url"].startswith("http")
        # The saved copy is in the site (the tests keep PDFs local), at the address the page links.
        copy = urlparse(d["saved_copy_url"])
        assert copy.netloc == "gloucester-ma.publick.org" and (site_dir / copy.path.lstrip("/")).exists()
        assert copy.path in (site_dir / urlparse(r["url"]).path.lstrip("/") / "index.html").read_text()
        if d["summary"]:
            assert d["summary"]["ai_generated"] and d["summary"]["model"]
            assert d["summary"]["checked"] in ("pdf", "partial", "ai", "none")
            assert ("items" in d["summary"]) == (kind == "agenda") and ("decisions" in d["summary"]) == (kind == "minutes")
    # The decisions are those decisions.csv has, with the same kinds.
    rows_csv = list(csv.reader((site_dir / "meetings" / "data" / "decisions.csv").open()))[1:]
    exported = {(r["date"], x["kind"], x["text"]) for r, kind, d in docs if kind == "minutes" and d["summary"]
                for x in d["summary"]["decisions"]}
    assert {(c[0], c[2], c[3]) for c in rows_csv} <= exported
    assert {k for _, k, _ in exported} <= {"decided", "recommended", "procedural"}
    # The fixture has no recordings; each meeting's changes are its history's, the city's cancellation among them.
    assert all(r["recording"] is None for r in rows)
    assert any(c["field"] == "status" and c["new"] == "cancelled" for r in rows for c in r["changes"])
    assert all(set(c) == {"at", "field", "old", "new"} for r in rows for c in r["changes"])


def test_change_feed(site_dir):
    """/data/changes.json, beside the export: its changes are the export's own, newest first, each naming a meeting in
    it, and the Data page links and describes it."""
    export = json.loads((site_dir / "data" / "meetings.json").read_text(encoding="utf-8"))
    feed = json.loads((site_dir / "data" / "changes.json").read_text(encoding="utf-8"))
    assert feed["format"] == "publick-changes" and feed["updated"] == export["built_at"]
    assert feed["town"] == export["town"] and feed["changes"]
    # As times, not text: the window can cross a change of UTC offset.
    at = [datetime.fromisoformat(c["at"]) for c in feed["changes"]]
    assert at == sorted(at, reverse=True)
    rows, seen = {r["id"]: r for r in export["meetings"]}, set()
    for c in feed["changes"]:
        row = rows[c["meeting"]]
        assert c["meeting_url"] == row["url"] and c["date"] == row["date"]
        assert datetime.fromisoformat(c["at"]) > datetime.fromisoformat(feed["complete_after"])
        # The newest version of each document is the one the export gives.
        if c["kind"] == "document" and c["document_kind"] != "recording" and (c["meeting"], c["document_kind"]) not in seen:
            seen.add((c["meeting"], c["document_kind"]))
            assert c["document"] == row[c["document_kind"]]["sha256"]
    page = (site_dir / "data" / "index.html").read_text(encoding="utf-8")
    assert 'href="/data/changes.json"' in page and 'id="changes"' in page


def test_change_feed_is_the_same_on_a_later_build(site_dir, data_dir, tmp_path):
    """A build with nothing new writes the same /data/changes.json, byte for byte: the feed is read from the meetings'
    own record and dated by the newest data, not by the clock, so a rebuild days later leaves it as it was."""
    from conftest import BUILT_AT
    later = BUILT_AT + timedelta(days=3)
    build_site.build("gloucester", tmp_path / "site", data_dir=data_dir, now=later)
    assert (tmp_path / "site" / "data" / "changes.json").read_bytes() == (site_dir / "data" / "changes.json").read_bytes()


def test_export_says_a_meeting_moved_to_another_day():
    """A meeting moved to another day keeps its page's address, with the day it was first listed for; the export gives
    the move among its changes, oldest first, and leaves out changes whose values say nothing read alone."""
    from pipeline.build_site import export_changes
    history = [{"at": "2026-11-30T21:27:25-05:00", "field": "location_name", "old": "", "new": "RBSC"},
               {"at": "2026-11-30T21:27:25-05:00", "field": "date", "old": "2026-12-02", "new": "2026-12-09",
                "listing": "calendar"},
               {"at": "2026-10-04T05:10:00-04:00", "field": "title", "old": "COA", "new": "Council on Aging"},
               {"at": "2026-10-04T05:10:00-04:00", "field": "agenda", "old": None, "new": "20328"},
               {"at": "2026-10-04T05:10:00-04:00", "field": "listed", "old": True, "new": False}]
    assert export_changes({"history": history}) == [
        {"at": "2026-11-30T21:27:25-05:00", "field": "location_name", "old": "", "new": "RBSC"},
        {"at": "2026-11-30T21:27:25-05:00", "field": "date", "old": "2026-12-02", "new": "2026-12-09"}]
    assert export_changes({}) == []
    # In the order they were seen, across a change of UTC offset: 1:30 EST is after 1:45 EDT.
    fall_back = [{"at": "2026-11-01T01:30:00-05:00", "field": "start_time", "old": "18:00", "new": "19:00"},
                 {"at": "2026-11-01T01:45:00-04:00", "field": "start_time", "old": "17:00", "new": "18:00"}]
    assert [c["new"] for c in export_changes({"history": fall_back})] == ["18:00", "19:00"]


def test_data_page(site_dir):
    """The Data page describes the export and links it, and the About page links the Data page."""
    page = html.unescape((site_dir / "data" / "index.html").read_text())
    assert "<h1>Data</h1>" in page
    assert 'href="/data/meetings.json"' in page and 'href="/meetings/data/decisions.csv"' in page
    assert "Summary by Publick, AI-generated from the city" in page
    assert "can be wrong" in page
    count = len(json.loads((site_dir / "data" / "meetings.json").read_text())["meetings"])
    assert f"({count} meetings)" in page
    assert 'href="/data/"' in (site_dir / "about" / "index.html").read_text()


def test_decisions_are_sorted_for_residents():
    from pipeline.build_site import decision_kind, emphasize_money
    assert decision_kind("The City Council voted 9-0 to approve the new trash fee schedule.") == "decided"
    assert decision_kind("The Budget & Finance Committee voted 3-0 to recommend approving the new trash fee schedule.") == "recommended"
    assert decision_kind("Recommended, 3-0, that the City Council accept a $16,800 grant.") == "recommended"
    assert decision_kind("Approved the site plan as recommended by staff.") == "decided"
    assert decision_kind("Approved the minutes for July 9, 2026 as presented.") == "procedural"
    assert decision_kind("Continued PH2026-011 to the July 28, 2026 City Council meeting.") == "procedural"
    assert decision_kind("The City Council voted 9-0 to refer CC#2026-020 to the O&A Committee.") == "procedural"
    assert decision_kind("Closed the public hearing for NOI 028-3150 10 Dennison Street.") == "procedural"
    assert str(emphasize_money("Paid $3,100, $51,317.23 & $1.2 million <x>")) == (
        "Paid <strong>$3,100</strong>, <strong>$51,317.23</strong> &amp; <strong>$1.2 million</strong> &lt;x&gt;")


def test_summaries_in_lists_say_they_are_ai(site_dir):
    """A list's summaries aren't labeled one by one: the page's "About this page" says once that they're written by AI,
    and links how they're checked, and the footer doesn't say it again. A summary not checked would be marked in its row. The feed, whose items are read one at a time,
    says so in each."""
    home = (site_dir / "index.html").read_text()
    rows = re.findall(r'<li class="meeting-item">.*?</li>', home, re.S)
    assert rows and any("meeting-preview" in r for r in rows)
    # The fixture's documents are scans, checked against their transcription, so no row has a label.
    assert not any("AI summary" in r for r in rows)
    assert any("Agenda posted" in r for r in rows) and any("From the minutes" in r for r in rows)
    footer = home[home.index('<footer class="site-footer">'):]
    about = home[home.index('<h2 id="about-page">'):home.index('<footer class="site-footer">')]
    assert about.count("Meeting summaries are written by AI") == 1 and 'href="/about/#ai"' in about
    assert "written by AI" not in footer
    feed = (site_dir / "feed.xml").read_text()
    for item in re.findall(r"<description>(.*?)</description>", feed)[1:]:
        assert item in ("Agenda posted.", "Minutes posted.") or re.search(
            r"\(AI summary of the (agenda|minutes)\.\) (Checked against the city's PDF|"
            r"Partly checked against the city's PDF|Checked against a transcription of the scan|Not checked)\.$", html.unescape(item))


def test_public_hearings_say_their_summary_is_ai(tmp_path):
    """The public hearings box: the date, then the summary on its own line, without a label (the footer has it)."""
    import shutil
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    for path in (data / "summaries").glob("*.json"):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda":
            rec["items"] = [*rec.get("items", []), "Public hearing on the Harbor Plan"]
            path.write_text(json.dumps(rec))
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    home = (tmp_path / "site" / "index.html").read_text()
    box = home[home.index('class="notice"'):]
    box = box[:box.index("</div>")]
    hearing = re.search(r"<li>.*?</li>", box, re.S).group(0)
    assert re.search(r'<time[^>]*>[^<]+</time>[^<]*</span><span class="item-detail">[^<]+</span></li>$', hearing)
    assert "AI summary" not in hearing


def test_public_hearings_leave_out_a_cancelled_meeting(tmp_path):
    """A hearing the city has cancelled isn't offered as one residents can speak at: its page has no
    "How to take part" (Burlington, 2026-10-13). Each link opens the meeting's page at the top, not
    partway down at that section."""
    import shutil
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    for path in (data / "summaries").glob("*.json"):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda":
            rec["items"] = [*rec.get("items", []), "Public hearing on the Harbor Plan"]
            path.write_text(json.dumps(rec))

    def hearings():
        build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
        home = (tmp_path / "site" / "index.html").read_text()
        box = home[home.index('class="notice"'):]
        box = box[:box.index("</div>")]
        assert "#take-part" not in box
        return re.findall(r'<li><a href="([^"#]+)"', box)

    before = hearings()
    assert before
    store_path = data / "meetings" / "meetings.json"
    store = json.loads(store_path.read_text())
    cancelled = next(m for m in store.values() if before[0].rstrip("/").endswith(m["slug"]))
    cancelled["status"] = "cancelled"
    store_path.write_text(json.dumps(store))
    after = hearings()
    assert before[0] not in after
    for url in after:
        assert 'id="take-part"' in (tmp_path / "site" / url.lstrip("/") / "index.html").read_text()


def test_about_page_says_how_to_reuse(site_dir, config):
    """The data license: CC BY 4.0, the credit line to copy, what keeps its own terms, and the full
    terms in the network repository; every page's footer links to it."""
    about = (site_dir / "about" / "index.html").read_text()
    reuse = about[about.index('id="reuse"'):about.index('id="privacy"')]
    assert "https://creativecommons.org/licenses/by/4.0/" in reuse and "(CC BY 4.0)" in reuse
    # The test town's network has no website yet, so the credit line names it alone.
    assert "Summary by Publick, AI-generated from the city's agenda." in reuse
    assert "CC BY-NC-SA 3.0" in reuse and "public records" in reuse
    assert f'href="{config["site"]["repo_url"]}/blob/main/LICENSE"' in reuse
    home = (site_dir / "index.html").read_text()
    assert 'href="/about/#reuse">reuse with credit</a>' in home[home.index("site-footer"):]


def test_311_pages_say_when_seeclickfix_was_last_read(site_dir, data_dir):
    fetched = json.loads((data_dir / "311" / "scorecard.json").read_text())["fetched_at"]
    for page in ("311/index.html", "311/repeat-locations/index.html"):
        assert f'Updated <time datetime="{fetched}">' in (site_dir / page).read_text(), page


def test_feed_is_valid_rss(site_dir):
    import xml.dom.minidom
    feed = xml.dom.minidom.parse(str(site_dir / "feed.xml"))
    assert feed.getElementsByTagName("channel")
    home = (site_dir / "index.html").read_text()
    assert 'type="application/rss+xml"' in home and 'href="/feed.xml"' in home


def test_recommendations_lead_with_the_action():
    from pipeline.build_site import decision_text, tidy_recommendation
    assert tidy_recommendation("Voted 3 in favor, 0 opposed to recommend that the City Council permit National Grid "
                               "(PP#2026-004) to install one pole.") == "Permit National Grid (PP#2026-004) to install one pole. (3–0)"
    assert tidy_recommendation("The Budget & Finance Committee voted 3-0 to recommend approving the new trash fee "
                               "schedule.") == "Approve the new trash fee schedule. (3–0)"
    # A vote against, or wording that isn't standard, is shown exactly as written.
    against = "Voted by roll call 0 in favor, 3 opposed, not to recommend that the City Council amend Chapter 9."
    assert tidy_recommendation(against) == against
    odd = "The committee voted 2-0 (1 absent) to recommend appointing Rosalie Nicastro."
    assert tidy_recommendation(odd) == odd
    # A recommendation to the town's own governing body, by its name.
    assert tidy_recommendation("Voted 3-0 to recommend that the Board of Aldermen approve the sidewalk plan.",
                               "Board of Aldermen") == "Approve the sidewalk plan. (3–0)"
    assert tidy_recommendation("Recommended to the Select Board to accept the gift, 2-0.", "Select Board") == (
        "Accept the gift. (2–0)")
    assert str(decision_text("Appointed Joseph A. Orlando, TTE 2/14/2029.")) == "Appointed Joseph A. Orlando, term ends 2/14/2029."


def test_report_links_name_the_page(site_dir, config):
    from urllib.parse import unquote
    from pipeline.build_site import report_link
    site = dict(config["site"], contact_email="")
    github = report_link(site, "https://example.org", "/meetings/x/", "Board, June 1")
    assert github.startswith(config["site"]["repo_url"] + "/issues/new?") and "example.org%2Fmeetings%2Fx%2F" in github
    email = report_link(dict(site, contact_email="fix@example.org"), "https://example.org", "/x/", "Page")
    assert email.startswith("mailto:fix@example.org?subject=Correction%3A%20Page") and "https://example.org/x/" in unquote(email)
    # Once on each page, under "About this page", and not in the footer.
    for path in (next((site_dir / "meetings").glob("*/index.html")), site_dir / "index.html", site_dir / "about" / "index.html"):
        page = path.read_text()
        assert page.count("Report an error on this page") == 1, path
        assert page.index('id="about') < page.index("Report an error on this page") < page.index("<footer"), path
        assert "Report a problem" not in page, path


# ---- Officials ----------------------------------------------------------------

def test_officials_page(site_dir, config):
    page = (site_dir / "officials" / "index.html").read_text()
    for body in config["officials"]["bodies"]:
        assert f'<h2 id="{body["name"].lower().replace(" ", "-")}">{body["name"]}</h2>' in page
        for m in body["members"]:
            assert m["name"] in page
    # Every ward in the ward file is listed, and a ward seat links to its ward.
    for ward in range(1, 6):
        assert f'<li id="ward-{ward}" data-ward="{ward}">' in page
    assert '<a href="#ward-3">Ward 3</a>' in page and "Council President" in page
    assert '<a href="#city-council-casey-example">Casey Example</a>' in page
    # A district of wards is listed under each of its wards, and links them.
    assert page.count('School Committee (District A): <a href="#school-committee-jamie-example">Jamie Example</a>') == 2
    ward_2 = page.split('<li id="ward-2"')[1].split('<li id="ward-3"')[0]
    assert ward_2.index("Indy Example") < ward_2.index("Jamie Example")
    assert 'District A<span class="cell-note"> (Wards <a href="#ward-1">1</a> and <a href="#ward-2">2</a>)</span>' in page
    # The mayor is on two bodies: a row on each, with different anchors.
    assert 'id="mayor-morgan-example"' in page and 'id="school-committee-morgan-example"' in page
    # The title names the bodies, as searches do ("city council members"); the description, the mayor and each body's size.
    assert "<title>Gloucester, MA Mayor, City Council, and School Committee members</title>" in page
    assert ('<meta name="description" content="Mayor Morgan Example, 7 City Council members, and 4 School Committee '
            'members. Elected officials in Gloucester, by office and by ward') in page
    # The heading names them too, as the title does, under the page's own name.
    assert '<p class="eyebrow">Who represents you</p>' in page
    assert "<h1>Mayor, City Council, and School Committee members</h1>" in page
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert "January 2028" in page and 'href="tel:978555-0100"' in page
    # The location note says it never leaves the browser.
    assert "It isn't sent to Publick or anyone else, and it isn't saved." in page
    assert '<a href="/meetings/boards/city-council/">City Council meetings</a>' in page
    wards_url = re.search(r'data-wards="(/officials/wards\.json\?v=\w+)"', page).group(1)
    shapes = json.loads((site_dir / wards_url.split("?")[0].lstrip("/")).read_text())
    assert [w["ward"] for w in shapes] == ["1", "2", "3", "4", "5"]
    assert all(w["polygons"] and w["outline"] for w in shapes)
    # The ward file names two precincts in each ward: each polygon's precinct, for the map to name.
    assert all(len(w["precincts"]) == len(w["polygons"]) and set(w["precincts"]) == {"1", "2"} for w in shapes)
    strings = json.loads(html.unescape(re.search(r"id=\"ward-map\"[^>]*data-strings='([^']*)'", page).group(1)))
    assert strings["found_precinct"] == "You're in Ward {ward}, Precinct {precinct}."
    address = json.loads(html.unescape(re.search(r"id=\"address\"[^>]*data-strings='([^']*)'", page).group(1)))
    assert address["area_precinct"] == "Ward {ward}, Precinct {precinct}" and address["precinct"] == "Precinct {ward}"
    about = (site_dir / "about" / "index.html").read_text()
    assert "<strong>Elected officials:</strong> listed by hand" in about
    assert 'If you use "Find my ward," your location is checked on your device.' in about


def test_a_council_member_who_is_mayor_is_named_as_the_mayor(tmp_path, data_dir, config):
    """A town with no elected mayor of its own whose council has a member in the role of Mayor (a council that chooses
    one of its members as mayor) names the mayor in the Officials page's title, heading, and description, in both
    languages."""
    import copy
    from conftest import BUILT_AT
    town = copy.deepcopy(config)
    bodies = town["officials"]["bodies"]
    town["officials"]["bodies"] = [b for b in bodies if b["name"] != "Mayor"]
    council = next(b for b in town["officials"]["bodies"] if b["name"] == "City Council")
    council["members"][0] = {**council["members"][0], "role": "Mayor"}
    mayor = council["members"][0]["name"]
    town["site"]["languages"] = ["en", "es"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", tmp_path / "site", data_dir=data_dir, now=BUILT_AT)
    page = (tmp_path / "site" / "officials" / "index.html").read_text()
    assert "<title>Gloucester, MA Mayor, City Council, and School Committee members</title>" in page
    assert "<h1>Mayor, City Council, and School Committee members</h1>" in page
    assert f'<meta name="description" content="Mayor {mayor}, 7 City Council members, and 4 School Committee' in page
    spanish = (tmp_path / "site" / "es" / "officials" / "index.html").read_text()
    assert re.search(rf'<meta name="description" content="[^"]* {mayor}, ', spanish)


def test_a_board_names_the_town_as_a_whole_word():
    """A board whose name says the town's, as a whole word, isn't given the town again in its description or its
    meetings' names for search engines."""
    assert build_site.names_town("Gloucester Retirement Board", "Gloucester")
    assert build_site.names_town("Cape Ann and gloucester Health Alliance", "Gloucester")
    assert not build_site.names_town("Londonderry Joint Committee", "Derry")
    assert not build_site.names_town("Planning Board", "Gloucester")


def test_officials_precincts_are_named_where_the_file_has_them(config):
    """A ward file names voting precincts within its wards when a precinct isn't its ward. A file of
    wards alone, or of precincts that are the town's areas, has none to name with a ward."""
    from pipeline.officials import has_precincts

    def feature(ward, precinct=None):
        return {"properties": {"ward": ward, **({"precinct": precinct} if precinct is not None else {})}}
    assert has_precincts([feature("1", "1"), feature("1", "2")], config)
    assert has_precincts([feature("A", "1")], config)
    # New Hampshire's wards; Methuen's precincts, each its own area, its number given as both.
    assert not has_precincts([feature("1"), feature("2")], config)
    assert not has_precincts([feature("1", "1"), feature("2", "2")], config)
    assert not has_precincts([feature("1", "1"), feature("1", "2")], {**config, "town": {**config["town"], "areas": "precincts"}})


def test_officials_outline_leaves_out_shared_edges():
    from pipeline.officials import outline
    left = [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]
    right = [[[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]]]
    (line,) = outline([left, right])
    edges = {frozenset((tuple(a), tuple(b))) for a, b in zip(line, line[1:], strict=False)}
    assert frozenset(((1, 0), (1, 1))) not in edges and len(edges) == 6 and line[0] == line[-1]


@pytest.mark.parametrize("change, error", [
    ({"checked": "soon"}, "checked"),
    ({"members": [{"name": "A", "seat": "Ward 9", "ward": 9}]}, "isn't in the ward file"),
    ({"members": [{"name": "A", "seat": "At-large", "term_ends": "January 2028"}]}, "must be a month"),
    ({"members": [{"name": "A"}]}, "needs a name and a seat"),
    # A council district's seat needs the districts' boundary file (tests/test_districts.py).
    ({"members": [{"name": "A", "seat": "District 2", "district": 2}]}, r"has no \[officials.districts\]"),
    ({"members": [{"name": "A", "seat": "District C", "wards": [1, 9]}]}, "isn't in the ward file"),
    ({"members": [{"name": "A", "seat": "Ward 1", "ward": 1, "wards": [1]}]}, "both ward and wards"),
])
def test_officials_config_is_checked(config, data_dir, change, error):
    import copy
    from pipeline import officials
    bad = copy.deepcopy(config)
    if "checked" in change:
        bad["officials"]["checked"] = change["checked"]
    else:
        bad["officials"]["bodies"][1]["members"] = change["members"]
    with pytest.raises(SystemExit, match=error):
        officials.load(bad, data_dir)


def test_officials_section_needs_its_table(config, data_dir):
    import copy
    from pipeline import officials
    assert officials.load(config, data_dir)["wards"][0]["members"][0]["name"] == "Avery Example"
    town = copy.deepcopy(config)
    del town["officials"]
    with pytest.raises(SystemExit, match=r"needs an \[officials\] table"):
        officials.load(town, data_dir)


def test_street_lookup_example_is_one_of_the_towns_own_streets(site_dir):
    """Not every town has a Pleasant Street: the example is the street with the most on it."""
    index = json.loads(next((site_dir / "streets").glob("streets.json")).read_text())
    from pipeline.build_site import example_street
    example = example_street(index)
    assert example in {s["name"] for s in index["streets"].values()}
    assert f'such as "{example}"' in (site_dir / "streets" / "index.html").read_text()
    assert "Pleasant Street" not in (site_dir / "streets" / "index.html").read_text()


def test_example_street_picks_the_busiest_and_needs_streets():
    from pipeline.build_site import example_street
    index = {"streets": {"A": {"name": "Elm Street", "meetings_total": 1, "requests_total": 1},
                         "B": {"name": "Water Street", "meetings_total": 5, "permits_total": 2}}}
    assert example_street(index) == "Water Street"
    assert example_street({"streets": {}}) is None


def test_home_shows_the_main_boards_and_what_can_be_read_now():
    """Up to six meetings in full: the main boards' first, then those with something to read now
    (an agenda summary, a public hearing), then the soonest of the rest, in date order. The rest
    one line each, a tap away, a cancelled one last; one left over isn't hidden."""
    from pipeline.build_site import home_meetings, main_boards

    def week(*rows):
        return [{"body_en": body, "preview": {"summary": "s"} if kind == "summary" else None,
                 "public_hearing": kind == "hearing", "status": "cancelled" if kind == "cancelled" else "scheduled"}
                for body, kind in rows]

    main = main_boards({"meetings": {}})
    busy = week(("Waterways Board", ""), ("Conservation Commission", "summary"), ("City Council", ""),
                ("Harbor Plan Committee", ""), ("School Committee", ""), ("Planning Board", "hearing"),
                ("Council on Aging", "summary"), ("Board of Health", "summary"), ("Licensing Board", "cancelled"),
                ("Trust Fund Commissioners", ""))
    home = home_meetings(busy, main)
    assert [m["body_en"] for m in home["full"]] == ["Conservation Commission", "City Council", "School Committee",
                                                    "Planning Board", "Council on Aging", "Board of Health"]
    assert [m["body_en"] for m in home["more"]] == ["Waterways Board", "Harbor Plan Committee", "Trust Fund Commissioners",
                                                    "Licensing Board"]
    assert home["hidden"] and home["count"] == 10
    # A quiet week: the soonest meetings fill the six places, so the page never looks empty.
    quiet = home_meetings(week(("Public Utilities Commission", "summary"), ("Planning & Zoning Commission", ""),
                               ("Economic Development Commission", ""), ("Veterans Memorial Committee", ""),
                               ("Ordinance Committee", ""), ("Personnel Appeals Board", "cancelled"),
                               ("Inland Wetlands Commission", ""), ("Conservation Commission", "")), ["Town Council"])
    assert len(quiet["full"]) == 6 and "Personnel Appeals Board" not in [m["body_en"] for m in quiet["full"]]
    assert [m["body_en"] for m in quiet["more"]] == ["Conservation Commission", "Personnel Appeals Board"]
    # One left over is shown, not hidden behind a tap.
    seven = home_meetings(week(*[(f"Board {i}", "") for i in range(7)]), main)
    assert len(seven["more"]) == 1 and not seven["hidden"]
    # A town's own governing body and main boards.
    assert main_boards({"meetings": {"governing_body": "Town Council", "main_boards": ["Board of Finance"]}}) == [
        "Town Council", "School Committee", "Board of Education", "Board of Finance"]


def test_home_page_layout(site_dir):
    import re
    home = (site_dir / "index.html").read_text()
    week = home[home.index('id="coming-up"'):home.index('id="happened"') if 'id="happened"' in home else home.index('id="find"')]
    count = re.search(r"(\d+) public meetings? this week", week)
    assert count
    shown = week.count('class="meeting-item"')
    assert shown == int(count.group(1))
    # Each meeting says its day, since the list isn't grouped by day.
    assert week.count('class="meeting-day"') == shown
    if "more-meetings" in week:
        assert week.count('class="meeting-item"', week.index("more-meetings")) >= 2
        assert re.search(r"Show \d+ more meetings? this week", week)
    # What happened, then the numbers, then the ways to keep up; the menu has the site's pages, so no row of them here.
    assert home.index('id="coming-up"') < home.index('id="happened"') < home.index('id="find"') < home.index('id="numbers"') < home.index('id="keep-up"')
    assert 'id="explore"' not in home
    assert 'class="meeting-item single"' not in home


def structured_data(path) -> list[dict]:
    """A page's JSON-LD items."""
    return [json.loads(s) for s in re.findall(r'<script type="application/ld\+json">(.*?)</script>', path.read_text())]


def test_meeting_descriptions_lead_with_the_summary(site_dir):
    """A search result shows the description on its own: for a past meeting, what it decided; for one to come,
    when and where, then what's on its agenda. The page says the summary is by AI; the description leaves that out,
    for the words that matter. At most 155 characters."""
    meetings = site_dir / "meetings"
    page = (meetings / "2026-07-14-city-council" / "index.html").read_text()
    assert '<meta name="description" content="Approved the site plan for 12 Main St.">' in page
    upcoming = (meetings / "2026-10-07-city-council-planning-and-development-committee" / "index.html").read_text()
    assert ('<meta name="description" content="Wed, Oct 7, 6:00 PM, City Council Committee Room. ADA compliance with the '
            'city&#39;s operations director and a draft plan for recruiting a student member.">') in upcoming
    descriptions = {p: html.unescape(re.search(r'<meta name="description" content="([^"]*)"', p.read_text()).group(1))
                    for p in meetings.glob("20*/index.html")}
    assert not [d for d in descriptions.values() if "AI summary" in d]
    # A meeting with no summary says what the page has.
    plain = [d for d in descriptions.values() if re.search(r"^(?:.+ on \w+day, |\w{3}, \w{3} \d+.*How to attend)", d)]
    assert plain and len(plain) < len(descriptions)
    for p, description in descriptions.items():
        assert len(description) <= 155, p


def test_board_descriptions_say_the_next_meeting_and_what_the_page_has(site_dir):
    """A board's search result says when it meets next and what's on the agenda, or else what the page has, from
    when; at most 155 characters, and never the town's name twice."""
    boards = site_dir / "meetings" / "boards"
    def description(slug):
        page = (boards / slug / "index.html").read_text()
        return html.unescape(re.search(r'<meta name="description" content="([^"]*)"', page).group(1))
    assert description("conservation-commission") == (
        "Next meeting: Wed, Oct 7, 5:30 PM, City Council Committee Room. ADA compliance with the city's operations "
        "director and a draft plan for recruiting a…")
    # With no agenda summary yet, the next meeting and then what the page has.
    assert description("school-committee") == (
        "Next meeting: Wed, Oct 14. Meetings of the Gloucester School Committee since August 2026, with agendas and minutes.")
    # With no meeting to come, what the page has.
    assert description("city-council") == "Meetings of the Gloucester City Council since July 2026, with agendas and minutes."
    assert description("gloucester-retirement-board") == (
        "Meetings of the Gloucester Retirement Board since September 2026, with agendas and minutes.")
    for page in boards.glob("*/index.html"):
        assert len(description(page.parent.name)) <= 155, page


def test_meetings_are_events_for_search_engines(site_dir):
    events = {}
    for path in (site_dir / "meetings").glob("20*/index.html"):
        for item in structured_data(path):
            if item["@type"] == "Event":
                events[path.parent.name] = item
            else:
                # Every meeting page says where it is in the site.
                assert item["@type"] == "BreadcrumbList"
                trail = item["itemListElement"]
                assert [t["item"] for t in trail][0] == "https://gloucester-ma.publick.org/meetings/"
                assert trail[-1]["item"] == f"https://gloucester-ma.publick.org/meetings/{path.parent.name}/"
    assert events
    event = events["2026-09-28-historical-commission"]
    # Named for search results: the board, the town, and the day.
    assert event["name"] == "Historical Commission, Gloucester – Sep 28, 2026"
    assert event["startDate"] == "2026-09-28T18:30:00-04:00"
    assert event["eventStatus"] == "https://schema.org/EventScheduled"
    assert event["eventAttendanceMode"] == "https://schema.org/MixedEventAttendanceMode"
    assert event["location"][0]["address"]["addressLocality"] == "Gloucester"
    assert event["location"][1]["@type"] == "VirtualLocation"
    assert event["description"] and "AI summary" not in event["description"]
    # A meeting is an event only when the page says where it is.
    for slug, item in events.items():
        assert item["location"], slug


def test_event_says_only_what_the_listing_does():
    town = {"name": "Gloucester", "state": "Massachusetts", "state_abbr": "MA"}
    m = {"title": "Planning Board Meeting", "body": "Planning Board", "date": "2026-12-03", "start_time": "19:00",
         "end_time": None, "status": "cancelled", "listed": True, "location_name": "", "address": "", "location": "",
         "remote_url": "https://zoom.us/j/1", "correction": None}
    event = structured.event(m, "https://x/", "Planning Board, Gloucester – Dec 3, 2026", "A &amp; B\n", town, "America/New_York")
    assert event["name"] == "Planning Board, Gloucester – Dec 3, 2026"
    assert event["startDate"] == "2026-12-03T19:00:00-05:00"
    assert event["eventStatus"] == "https://schema.org/EventCancelled"
    assert event["eventAttendanceMode"] == "https://schema.org/OnlineEventAttendanceMode"
    assert event["description"] == "A & B"
    assert "endDate" not in event
    assert structured.event({**m, "remote_url": None}, "https://x/", "", "", town, "America/New_York") is None
    assert structured.event({**m, "listed": False}, "https://x/", "", "", town, "America/New_York") is None
    assert structured.event({**m, "correction": {"doubtful": True}}, "https://x/", "", "", town, "America/New_York") is None


@pytest.mark.parametrize("fields, in_person, online_only", [
    ({"address": "Hybrid Meeting, Room 24 (Ground Level of City Hall) and Zoom"}, True, False),
    ({"location": "Zoom/Contois Auditorium"}, True, False),
    ({"address": "127 Eastern Ave., or via remote participation"}, True, False),
    ({"address": "Remote via Zoom"}, False, True),
    ({"location": "Remote Only"}, False, True),
    ({"address": "Zoom, Gloucester, MA 02452"}, False, True),
    ({"address": "Zoom-Meeting ID: 842 6601 8826  Passcode: 497458"}, False, True),
    ({"location": "Remote Only (Zoom): https://us06web.zoom.us/j/83694566706"}, False, True),
    ({"location": "Virtual Teams Meeting"}, False, True),
    ({"location_name": "via Zoom", "address": "Zoom, Gloucester, MA 02452"}, False, True),
    # In person, but not where.
    ({"location": "Hybrid meeting: in person (no address listed) and by Zoom"}, False, False),
    ({}, False, False),
])
def test_place_kind(fields, in_person, online_only):
    """A listing or agenda can give how a meeting is held online as its place (#170)."""
    m = {"location_name": "", "address": "", "location": "", **fields}
    build_site.place_kind(m, "Gloucester")
    assert (m["in_person"], m["online_only"]) == (in_person, online_only)


def test_an_online_meeting_isnt_attended_in_person(tmp_path):
    """A meeting whose listing gives "Remote via Zoom" as its place says it's held online, not "Attend in
    person at Remote via Zoom", and isn't an event at a place for search engines."""
    import shutil
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    store_path = data / "meetings" / "meetings.json"
    store = json.loads(store_path.read_text())
    m = next(m for m in store.values() if m["date"] >= BUILT_AT.date().isoformat() and m.get("status") == "scheduled")
    m.update(location_name="", address="Remote via Zoom", location="", remote_url=None)
    store_path.write_text(json.dumps(store))
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    path = next(p for p in (tmp_path / "site" / "meetings").glob(f"{m['date']}-*/index.html") if "Remote via Zoom" in p.read_text())
    page = path.read_text()
    assert "It's held online only: Remote via Zoom." in page and "Attend in person" not in page
    assert not [e for e in structured_data(path) if e.get("@type") == "Event"]


def test_structured_data_cannot_end_its_script():
    html = structured.script({"@type": "Thing", "name": "</script><b>&"}, None)
    assert html.count("<script") == 1 and "</script><b>" not in html
    assert json.loads(re.search(r">(.*)</script>", html).group(1))["name"] == "</script><b>&"
    assert structured.script(None) == ""


def test_home_and_downloads_for_search_engines(site_dir):
    home = (site_dir / "index.html").read_text()
    # Titles in search results start with the words people search, the town and state first, and leave out
    # the site's name, which search results show from the WebSite data below.
    # It names the governing body, as searches for its agendas do.
    assert "<title>Gloucester, MA: City Council agendas, meetings, and data</title>" in home
    # A meeting's names the minutes or agenda it has, and the day, on social cards too; its own name, in
    # breadcrumbs and its heading, doesn't name the town.
    meetings = site_dir / "meetings"
    minutes = (meetings / "2026-07-14-city-council" / "index.html").read_text()
    assert "<title>Gloucester, MA City Council minutes – Jul 14, 2026</title>" in minutes
    assert '<meta property="og:title" content="Gloucester, MA City Council minutes – Jul 14, 2026">' in minutes
    agenda = (meetings / "2026-09-28-historical-commission" / "index.html").read_text()
    assert "<title>Gloucester, MA Historical Commission agenda – Sep 28, 2026</title>" in agenda
    neither = (meetings / "2026-09-23-school-committee" / "index.html").read_text()
    assert "<title>Gloucester, MA School Committee meeting – Sep 23, 2026</title>" in neither
    # So does every other section's, and its social card; its heading keeps the short name.
    board = (meetings / "boards" / "school-committee" / "index.html").read_text()
    assert "<title>Gloucester, MA School Committee agendas and minutes</title>" in board
    assert '<meta property="og:title" content="Gloucester, MA School Committee agendas and minutes">' in board
    # A board whose name says the town's still has the town and state first: many towns share a name.
    assert "<title>Gloucester, MA Gloucester Retirement Board agendas and minutes</title>" in (
        meetings / "boards" / "gloucester-retirement-board" / "index.html").read_text()
    decided = (meetings / "past" / "index.html").read_text()
    assert "<title>Gloucester, MA past meetings, votes, and decisions</title>" in decided
    assert "<title>Gloucester, MA votes and decisions from meeting minutes</title>" in (
        meetings / "decisions" / "index.html").read_text()
    assert "<title>Gloucester, MA 311 requests and response times</title>" in (site_dir / "311" / "index.html").read_text()
    assert "<title>Search Gloucester Publick</title>" in (site_dir / "search" / "index.html").read_text()
    # A page that isn't one people search for by topic keeps the site's name after its own.
    assert "<title>About – Gloucester Publick</title>" in (site_dir / "about" / "index.html").read_text()
    [site] = structured_data(site_dir / "index.html")
    assert site["@type"] == "WebSite" and site["name"] == "Gloucester Publick"
    assert site["url"] == "https://gloucester-ma.publick.org/"
    # The dataset is described on the Decisions page, which links its download; the Past meetings page has none.
    assert structured_data(site_dir / "meetings" / "past" / "index.html") == []
    [decisions] = structured_data(site_dir / "meetings" / "decisions" / "index.html")
    assert decisions["@type"] == "Dataset"
    assert decisions["distribution"][0]["contentUrl"] == "https://gloucester-ma.publick.org/meetings/data/decisions.csv"
    assert decisions["license"] == "https://creativecommons.org/licenses/by/4.0/"
    [requests] = structured_data(site_dir / "311" / "index.html")
    assert requests["license"] == "https://creativecommons.org/licenses/by-nc-sa/3.0/"
    [data] = structured_data(site_dir / "data" / "index.html")
    assert [d["encodingFormat"] for d in data["distribution"]] == ["application/json", "text/csv"]
    # Every file a dataset names is in the site.
    for item in (decisions, requests, data):
        for d in item["distribution"]:
            assert (site_dir / urlparse(d["contentUrl"]).path.lstrip("/")).exists(), d["contentUrl"]


def test_sitemap_dates_say_when_each_page_changed(site_dir):
    """Not the build's date for every page, which search engines would learn to ignore."""
    sitemap = (site_dir / "sitemap.xml").read_text()
    dates = dict(re.findall(r"<loc>https://gloucester-ma.publick.org([^<]*)</loc>(?:<lastmod>([^<]*)</lastmod>)?", sitemap))
    built = "2026-10-02"
    assert dates["/"] == dates["/meetings/"] == dates["/311/"] == built
    # A meeting's page: when its listing, documents or summaries last changed (the fixture's were fetched on September 26).
    assert dates["/meetings/2026-07-14-city-council/"] == "2026-09-26"
    # A board's page and the lists of past meetings: their newest meeting's.
    assert dates["/meetings/boards/city-council/"] == "2026-09-26"
    assert dates["/meetings/past/"] == max(d for u, d in dates.items() if u.startswith("/meetings/20"))
    # A page that can't say when it changed has no date.
    assert dates["/about/accessibility/"] == "" and dates["/311/methodology/"] == ""
    assert all(d <= built for d in dates.values())


def test_meeting_lastmod():
    m = {"first_seen": "2026-09-01T05:00:00-04:00", "agendas": [{"fetched_at": "2026-09-03T05:00:00-04:00"}], "minutes": [],
         "history": [{"at": "2026-09-05T05:00:00-04:00"}], "preview": {"generated_at": "2026-09-04T06:00:00-04:00"},
         "minutes_summary": None, "correction": None, "date": "2026-09-10"}
    assert build_site.meeting_lastmod(m, date(2026, 9, 8)) == "2026-09-05"
    # Once its day comes, the page speaks of the meeting as past.
    assert build_site.meeting_lastmod(m, date(2026, 9, 12)) == "2026-09-10"
    # A translation that comes later changes that language's page.
    assert build_site.meeting_lastmod({**m, "preview": {"generated_at": "2026-09-04", "translated_at": "2026-09-11T01:00:00"}},
                                      date(2026, 9, 12)) == "2026-09-11"


def test_officials_list_is_due_a_check_after_each_election(config):
    import copy
    from datetime import date
    from pipeline import freshness, officials
    town = copy.deepcopy(config)
    assert officials.review(town, date(2026, 10, 1)) is None
    # The fixture's terms end in January 2028, after an election in November 2027: due once they begin.
    town["officials"]["next_election"] = "2027-11-02"
    due = officials.review(town, date(2028, 1, 7))
    assert due["due"] == date(2028, 1, 1) and due["terms"] == date(2028, 1, 1) and not due["behind"]
    assert officials.review(town, date(2028, 1, 8))["behind"]
    row = freshness.officials_row(officials.review(town, date(2026, 10, 1)))
    assert not row["stale"] and row["next"] == "a check once new terms begin in January 2028"
    assert row["updated_at"] == "2026-09-15"
    row = freshness.officials_row(officials.review(town, date(2028, 2, 1)))
    assert row["stale"] and row["behind"] == "not checked since new terms began in January 2028" and not row["next"]
    # Checked since: up to date, and the config's next_election has passed (a warning is raised).
    town["officials"]["checked"] = "2028-01-04"
    due = officials.review(town, date(2028, 2, 1))
    assert not due["behind"] and due["passed"]
    # Terms that begin the month of the election (or none given): due on the election's day.
    town["officials"]["checked"] = "2026-09-15"
    town["officials"]["next_election"] = "2028-01-04"
    due = officials.review(town, date(2028, 1, 11))
    assert due["due"] == date(2028, 1, 4) and due["terms"] is None and due["behind"]
    assert freshness.officials_row(due)["behind"] == "not checked since the election of January 4, 2028"
    # Results not recorded two days after the election are flagged for a person (the status row), though
    # the Officials page says nothing until new terms begin.
    town["officials"]["next_election"] = "2027-11-02"
    assert not freshness.officials_row(officials.review(town, date(2027, 11, 3)))["stale"]
    due = officials.review(town, date(2027, 11, 4))
    assert due["unrecorded"] and not due["behind"]
    row = freshness.officials_row(due)
    assert row["stale"] and row["behind"] == "not checked since the election of November 2, 2027" and not row["next"]
    town["officials"]["checked"] = "2027-11-04"
    assert not officials.review(town, date(2027, 11, 20))["unrecorded"]
    town["officials"]["checked"] = "2026-09-15"
    town["officials"]["next_election"] = "soon"
    with pytest.raises(SystemExit, match="next_election"):
        officials.review(town, date(2028, 1, 11))


def test_an_appointed_boards_later_terms_dont_put_off_the_check_after_an_election():
    """Central Falls's council was elected on 2026-11-03 and its config gives its members no term ends; the
    appointed School Board's end in 2028 and 2029. The list is due a check after the election, not in 2028.
    A term that ends within a few months of the election is one it fills, and still sets the day."""
    from datetime import date
    from pipeline import officials
    town = {"slug": "central-falls", "officials": {"next_election": "2026-11-03", "checked": "2026-11-01", "bodies": [
        {"name": "City Council", "members": [{"name": "Avery Example", "seat": "At-large"}]},
        {"name": "School Board", "members": [{"name": "Blair Example", "seat": "Appointed", "term_ends": "2028-12"},
                                             {"name": "Casey Example", "seat": "Appointed", "term_ends": "2029-12"}]}]}}
    due = officials.review(town, date(2026, 11, 10))
    assert due["due"] == date(2026, 11, 3) and due["terms"] is None and due["behind"] and due["unrecorded"]
    town["officials"]["bodies"][0]["members"][0]["term_ends"] = "2027-01"
    due = officials.review(town, date(2026, 11, 10))
    assert due["due"] == date(2027, 1, 1) and due["terms"] == date(2027, 1, 1) and not due["behind"]
    # The last month that counts: six after the election's.
    town["officials"]["bodies"][0]["members"][0]["term_ends"] = "2027-05"
    assert officials.review(town, date(2026, 11, 10))["terms"] == date(2027, 5, 1)
    town["officials"]["bodies"][0]["members"][0]["term_ends"] = "2027-06"
    assert officials.review(town, date(2026, 11, 10))["terms"] is None


def test_officials_page_says_a_list_may_be_out_of_date(config, data_dir, tmp_path, monkeypatch):
    import copy
    from datetime import datetime
    from pipeline import officials
    from conftest import TZ
    town = copy.deepcopy(config)
    town["officials"]["next_election"] = "2027-11-02"
    assert officials.load(town, data_dir, today=date(2027, 12, 1))["out_of_date"] is None
    assert officials.load(town, data_dir, today=date(2028, 1, 8))["out_of_date"]["terms"] == date(2028, 1, 1)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data_dir, now=datetime(2028, 1, 8, 7, 0, tzinfo=TZ))
    page = (out / "officials" / "index.html").read_text()
    assert "That was before new terms began in January 2028, so some members may have changed." in page
    about = (out / "about" / "index.html").read_text()
    assert re.search(r'<th scope="row">Elected officials</th>.*?not checked since new terms began in January 2028', about, re.S)


def test_officials_incoming_members_take_office_on_their_day(config, data_dir, tmp_path, monkeypatch):
    """Members elected are recorded with the day they take office: until then the page lists the sitting
    members and names those elected; from that day it lists the incoming ones, with no change to the config."""
    import copy
    from datetime import datetime
    from pipeline import freshness, officials
    from conftest import TZ
    town = copy.deepcopy(config)
    town["officials"].update(next_election="2027-11-02", checked="2027-11-10")
    school = town["officials"]["bodies"][2]
    school["incoming"] = {"takes_office": "2028-01-03", "members": [
        {"name": "Harper Example", "seat": "At-large", "term_ends": "2030-01"},
        {"name": "Jamie Example", "seat": "District A", "wards": [1, 2], "term_ends": "2032-01"},
        {"name": "Riley Example", "seat": "Ward 2", "ward": 2, "term_ends": "2032-01"},
        {"name": "Morgan Example", "seat": "Mayor", "term_ends": "2030-01"},
    ]}
    before = officials.load(town, data_dir, today=date(2028, 1, 2))
    body = before["bodies"][2]
    assert [m["name"] for m in body["members"]] == ["Harper Example", "Jamie Example", "Indy Example", "Morgan Example"]
    # Harper's term continues, so only the three elected are named.
    assert [m["name"] for m in body["incoming"]["members"]] == ["Jamie Example", "Riley Example", "Morgan Example"]
    assert body["incoming"]["takes_office"] == "2028-01-03" and before["out_of_date"] is None
    after = officials.load(town, data_dir, today=date(2028, 1, 3))
    body = after["bodies"][2]
    assert [m["name"] for m in body["members"]] == ["Harper Example", "Jamie Example", "Riley Example", "Morgan Example"]
    assert body["incoming"] is None and body["members"][3].get("role") is None
    ward_2 = next(w for w in after["wards"] if w["ward"] == "2")
    assert "Riley Example" in [m["name"] for m in ward_2["members"]] and "Indy Example" not in [m["name"] for m in ward_2["members"]]
    # Due a check once they have taken office, for the officers chosen then; behind a week after.
    due = officials.review(town, date(2028, 1, 9))
    assert due["seated"] == date(2028, 1, 3) and due["due"] == date(2028, 1, 3) and not due["behind"] and not due["passed"]
    assert freshness.officials_row(officials.review(town, date(2027, 12, 1)))["next"] == \
        "a check once new members take office on January 3, 2028"
    row = freshness.officials_row(officials.review(town, date(2028, 1, 10)))
    assert row["stale"] and row["behind"] == "not checked since new members took office on January 3, 2028"
    checked = copy.deepcopy(town)
    checked["officials"]["checked"] = "2028-01-05"
    assert officials.review(checked, date(2028, 1, 10))["passed"]

    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=data_dir, now=datetime(2027, 12, 1, 7, 0, tzinfo=TZ))
    page = (out / "officials" / "index.html").read_text()
    assert ("Elected, and taking office on January 3, 2028: Jamie Example (District A), Riley Example (Ward 2), "
            "Morgan Example (Mayor). Until then, the members below serve.") in page
    assert 'id="school-committee-indy-example"' in page and 'id="school-committee-riley-example"' not in page
    build_site.build("gloucester", out, data_dir=data_dir, now=datetime(2028, 1, 10, 7, 0, tzinfo=TZ))
    page = (out / "officials" / "index.html").read_text()
    assert 'id="school-committee-riley-example"' in page and 'id="school-committee-indy-example"' not in page
    assert "Elected, and taking office" not in page
    assert "That was before new members took office on January 3, 2028, so some members or officers may have changed." in page

    # incoming lists the whole body: a member whose term continues can't be left out by mistake.
    bad = copy.deepcopy(town)
    del bad["officials"]["bodies"][2]["incoming"]["members"][0]
    with pytest.raises(SystemExit, match="Harper Example's term on the School Committee ends in 2030-01"):
        officials.load(bad, data_dir, today=date(2027, 12, 1))
    for change, error in [({"takes_office": "January"}, "takes_office"), ({"sworn": "2028-01-03"}, "unknown sworn"),
                          ({"members": []}, "needs takes_office and members")]:
        bad = copy.deepcopy(town)
        bad["officials"]["bodies"][2]["incoming"].update(change)
        with pytest.raises(SystemExit, match=error):
            officials.load(bad, data_dir, today=date(2027, 12, 1))
    bad = copy.deepcopy(town)
    bad["officials"]["bodies"][2]["incoming"]["members"][2]["ward"] = 9
    with pytest.raises(SystemExit, match="isn't in the ward file"):
        officials.load(bad, data_dir, today=date(2027, 12, 1))


def test_recently_decided_marks_committee_recommendations():
    """The home page's "Recently decided" lists meetings whose minutes record only a committee's
    recommendations too, marked so, since they aren't final until the governing body votes."""
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(build_site.SITE_DIR / "templates"), autoescape=True,
                      trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.i18n"])
    env.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True,
                                  pgettext=i18n.pgettext, npgettext=i18n.npgettext)
    env.filters.update(date=build_site.format_date, time=build_site.format_time)
    env.globals["today"] = "2026-10-14"
    item = env.from_string('{% from "macros.html" import meeting_item %}{{ meeting_item(m, show_date=true, posted=true) }}')

    def meeting(decided, recommended):
        return {"date": "2026-10-07", "start_time": None, "url": "/meetings/x/", "body": "Planning & Development Committee",
                "title": "Planning & Development Committee", "preview_line": "Recommended two permits.",
                "minutes_doc": {"file": "x.pdf"}, "minutes_posted": "2026-10-13", "agenda": None, "status": "scheduled",
                "remote_url": None, "special": False, "listed": True,
                "decisions": {"decided": decided, "recommended": recommended, "procedural": []}}
    assert "Committee recommendation" in item.render(m=meeting([], ["Recommended a permit."]))
    assert "Committee recommendation" not in item.render(m=meeting(["Approved a permit."], ["Recommended a permit."]))


def menu_and_tabs(page: str) -> tuple[list, list]:
    """The menu's and the tabs' links on a built page: (href, label, aria-current or None)."""
    found = []
    for name in ("site-nav", "tabs"):
        nav = re.search(rf'<nav class="{name}".*?</nav>', page, re.S)
        found.append(re.findall(r'<a href="([^"]+)"(?: aria-current="([^"]+)")?>([^<]+)</a>', nav.group(0)) if nav else [])
    return tuple([(href, label, current or None) for href, current, label in links] for links in found)


def test_the_menu_and_its_tabs(site_dir):
    """The menu is Home, three groups, each going to its first page, and Search; each group's pages are tabs on
    each of them, and a page under one marks its group but has no tabs (it has a breadcrumb)."""
    read = lambda url: (site_dir / url.lstrip("/") / "index.html").read_text()
    menu, tabs = menu_and_tabs(read("/"))
    assert menu == [("/", "Home", "page"), ("/meetings/", "City Hall", None), ("/streets/", "Neighborhood", None),
                    ("/budget/", "Data", None)]
    assert tabs == []
    # Search, last: a magnifier, and its name, which a phone leaves to screen readers.
    assert re.search(r'<li><a href="/search/" class="nav-search"><svg [^>]*aria-hidden="true"[^>]*>.*?</svg><span>Search</span></a></li>\s*</ul>',
                     read("/"), re.S)
    assert '<a href="/search/" aria-current="page" class="nav-search">' in read("/search/")
    menu, tabs = menu_and_tabs(read("/meetings/past/"))
    assert ("/meetings/", "City Hall", "true") in menu
    assert tabs == [("/meetings/", "Meetings", None), ("/meetings/past/", "Past meetings", "page"),
                    ("/meetings/decisions/", "Decisions", None), ("/meetings/boards/", "Boards", None),
                    ("/officials/", "Officials", None)]
    assert [t[0] for t in menu_and_tabs(read("/officials/"))[1]] == [t[0] for t in tabs]
    assert ("/meetings/decisions/", "Decisions", "page") in menu_and_tabs(read("/meetings/decisions/"))[1]
    menu, tabs = menu_and_tabs(read("/311/"))
    assert ("/streets/", "Neighborhood", "true") in menu
    assert tabs == [("/streets/", "Look up a street", None), ("/311/", "311 requests", "page")]
    menu, tabs = menu_and_tabs(read("/housing/"))
    assert ("/budget/", "Data", "true") in menu and ("/housing/", "Housing", "page") in tabs
    # The downloads are the last tab under Data, and mark it on their own page.
    assert tabs[-1] == ("/data/", "Downloads", None)
    assert ("/budget/", "Data", "true") in menu_and_tabs(read("/data/"))[0]
    # A meeting's page, a board's, and a 311 category's mark their group, with a breadcrumb rather than tabs.
    for url, group in (("/meetings/2026-09-28-human-rights-commission/", "City Hall"),
                       ("/meetings/boards/city-council/", "City Hall"), ("/311/methodology/", "Neighborhood")):
        menu, tabs = menu_and_tabs(read(url))
        assert [m[1] for m in menu if m[2]] == [group] and tabs == [], url
        assert 'class="breadcrumb"' in read(url), url
    # About is in the footer, not the menu.
    assert 'href="/about/">About</a>' in read("/").split("<footer")[1]


def test_the_menu_has_only_the_towns_pages():
    """A group with none of its pages isn't in the menu, and a group goes to the first page it has."""
    sections = [{"slug": "meetings"}, {"slug": "housing"}]
    nav = build_site.site_nav("/housing/", sections, "")
    assert nav["menu"] == [("/", "Home", None), ("/meetings/", "City Hall", None), ("/housing/", "Data", "page"),
                           ("/search/", "Search", None)]
    assert nav["tabs"] == [("/housing/", "Housing", "page"), ("/data/", "Downloads", None)]
    assert build_site.site_nav("/meetings/", sections, "")["tabs"] == [
        ("/meetings/", "Meetings", "page"), ("/meetings/past/", "Past meetings", None), ("/meetings/boards/", "Boards", None)]
    # A town that collects agendas and minutes has the Decisions page, after Past meetings.
    assert [t[0] for t in build_site.site_nav("/meetings/", sections, "", documents=True)["tabs"]] == [
        "/meetings/", "/meetings/past/", "/meetings/decisions/", "/meetings/boards/"]
    nav = build_site.site_nav("/311/", [{"slug": "311"}], "")
    assert nav["menu"][1] == ("/311/", "Neighborhood", "page")
    # A town's site says Town Hall.
    with i18n.use("en", "town"):
        assert [m[1] for m in build_site.site_nav("/", sections + [{"slug": "budget"}], "")["menu"]] == [
            "Home", "Town Hall", "Data", "Search"]


def test_decisions_fold_earlier_months(site_dir):
    """Past meetings shows its latest two months in full; each earlier one is folded under its name, with how many
    meetings it has, and keeps its anchor."""
    page = (site_dir / "meetings" / "past" / "index.html").read_text()
    months = re.findall(r'<h2 id="m-(\d{4}-\d{2})">', page)
    folded = re.findall(r'<details class="expand month-fold" id="m-(\d{4}-\d{2})">\s*<summary><span class="month-name">'
                        r'[^<]+</span> <span class="item-detail">(\d+) meetings?</span></summary>', page)
    assert len(months) <= 2 and months == sorted(months, reverse=True)
    if folded:
        assert len(months) == 2 and 'id="earlier"' in page and folded[0][0] < months[-1]
        assert all(int(n) > 0 for _, n in folded)


def test_past_cutoff_keeps_twelve_months():
    assert build_site.past_cutoff(date(2026, 11, 30)) == "2025-12-01"
    assert build_site.past_cutoff(date(2027, 1, 1)) == "2026-02-01"
    assert build_site.past_cutoff(date(2026, 12, 31)) == "2026-01-01"


def test_earlier_years_have_their_own_pages(tmp_path):
    """The past meetings page keeps the last twelve months; each earlier year's meetings are on a page of their own,
    in the sitemap. Each month moved keeps its old anchor on the main page, as a link to it."""
    from datetime import datetime

    from conftest import DATA_DIR, SITE_DIR, TZ
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=DATA_DIR, now=datetime(2027, 8, 15, 7, 0, tzinfo=TZ))
    main = (out / "meetings" / "past" / "index.html").read_text()
    year = (out / "meetings" / "past" / "2026" / "index.html").read_text()
    on_main = re.findall(r'<(?:h2|details class="expand month-fold") id="m-(\d{4}-\d{2})"', main)
    on_year = re.findall(r'<details class="expand month-fold" id="m-(\d{4}-\d{2})"', year)
    assert on_main and all(m >= "2026-09" for m in on_main)
    assert on_year and all(m < "2026-09" for m in on_year) and on_year == sorted(on_year, reverse=True)
    for month in on_year:
        assert f'<a id="m-{month}" href="/meetings/past/2026/#m-{month}">' in main
    assert "<h1>Past meetings in 2026</h1>" in year and '<a href="/meetings/past/">Latest months</a>' in year
    assert 'id="m-' not in year.split('id="earlier-years"')[1]
    assert '<li><a href="/meetings/past/">Past meetings</a></li>' in year.split('class="breadcrumb"')[1]
    assert "/meetings/past/2026/</loc>" in (out / "sitemap.xml").read_text()
    assert '<h2 id="earlier-years">Other years</h2>' in year and '<h2 id="earlier-years">Earlier years</h2>' in main
    assert "main-decisions" not in year and "topic-filter" not in year
    # The Decisions page keeps the same months, and each earlier year's decisions are on a page of their own.
    decisions = (out / "meetings" / "decisions" / "index.html").read_text()
    decisions_year = (out / "meetings" / "decisions" / "2026" / "index.html").read_text()
    on_main = re.findall(r'<(?:h2|details class="expand month-fold") id="m-(\d{4}-\d{2})"', decisions)
    on_year = re.findall(r'<details class="expand month-fold" id="m-(\d{4}-\d{2})"', decisions_year)
    assert all(m >= "2026-09" for m in on_main)
    assert on_year and all(m < "2026-09" for m in on_year) and on_year == sorted(on_year, reverse=True)
    assert "<h1>Decisions in 2026</h1>" in decisions_year and '<a href="/meetings/decisions/">Latest months</a>' in decisions_year
    assert '<li><a href="/meetings/decisions/">Decisions</a></li>' in decisions_year.split('class="breadcrumb"')[1]
    assert '<a href="/meetings/decisions/2026/">2026</a>' in decisions
    assert "/meetings/decisions/2026/</loc>" in (out / "sitemap.xml").read_text()
    # Only the main page says how far back its newest decisions are.
    assert 'class="lag-note"' not in decisions_year
    assert "Latest:" not in year and "Latest:" not in decisions_year
    # Built at the fixture's own date, nothing has moved.
    assert not (SITE_DIR / "meetings" / "past" / "2026").exists()
    assert 'id="earlier-years"' not in (SITE_DIR / "meetings" / "past" / "index.html").read_text()
    assert not (SITE_DIR / "meetings" / "decisions" / "2026").exists()


def test_a_year_pages_lastmod_follows_what_moves_onto_it():
    """A year's page changes when its newest month moves onto it and when the list of years grows, not only when
    a meeting on it does."""
    assert build_site.moved_off("2026-08-14") == "2027-08-01"
    assert build_site.past_cutoff(date(2027, 8, 15)) == "2026-09-01"
    # A month is on its year's page from the day it moves off: the cutoff passes it then.
    assert build_site.past_cutoff(date(2027, 8, 1)) > "2026-08-31" >= build_site.past_cutoff(date(2027, 7, 31))


def test_a_town_with_no_meetings_this_year_keeps_its_notes(tmp_path):
    """A town whose meetings are all more than twelve months old: its main page says so, links each year's page,
    and keeps the notes; the Decisions page does too, with the download its dataset describes."""
    from datetime import datetime

    from conftest import DATA_DIR, TZ
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=DATA_DIR, now=datetime(2028, 3, 1, 7, 0, tzinfo=TZ))
    main = (out / "meetings" / "past" / "index.html").read_text()
    assert "No meetings have been recorded in the last twelve months." in main and "No past meetings have been" not in main
    assert '<a href="/meetings/past/2026/">2026</a>' in main
    assert '<h2 id="about">About these decisions</h2>' in main and 'class="topic-filter"' not in main
    decisions = (out / "meetings" / "decisions" / "index.html").read_text()
    assert "No decisions have been recorded in the last twelve months." in decisions
    assert '<a href="/meetings/decisions/2026/">2026</a>' in decisions and 'class="lag-note"' not in decisions
    assert 'href="/meetings/data/decisions.csv" download' in decisions and '<h2 id="about">About these decisions</h2>' in decisions
    assert "/meetings/data/decisions.csv" in decisions.split('type="application/ld+json"')[1]
    assert 'class="topic-filter"' not in decisions
    sitemap = (out / "sitemap.xml").read_text()
    lastmod = re.search(r"/meetings/past/2026/</loc>\s*<lastmod>([\d-]+)", sitemap)
    # Its newest month moved off the main page later than any of its meetings changed.
    newest = re.search(r'id="m-(\d{4}-\d{2})"', (out / "meetings" / "past" / "2026" / "index.html").read_text())[1]
    assert lastmod and lastmod[1] == build_site.moved_off(newest + "-01")


def test_the_source_note_names_each_source_of_minutes(site_dir):
    """The past meetings page says where the minutes come from, each source in its own words."""
    page = (site_dir / "meetings" / "past" / "index.html").read_text()
    notes = re.findall(r'<p class="source-note">(From minutes posted .*?)</p>', page, re.S)
    assert len(notes) == 1 and notes[0].startswith("From minutes posted on the <a href=")


def test_a_long_agenda_shows_its_first_items(tmp_path):
    """An agenda's items past ten are a tap away: the first eight, then "Show N more items"; ten or fewer are all
    shown. After a meeting whose decisions are shown, all of them are a tap away."""
    import shutil
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    long = None
    for path in sorted((data / "summaries").glob("*.json")):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda" and rec.get("items"):
            rec["items"] = [f"Item number {n}" for n in range(1, 13)]
            path.write_text(json.dumps(rec))
            long = True
    assert long
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    pages = [p.read_text() for p in (tmp_path / "site" / "meetings").glob("20*/index.html") if "Item number 12" in p.read_text()]
    undecided = [p for p in pages if 'class="decision-rows"' not in p]
    decided = [p for p in pages if 'class="decision-rows"' in p]
    assert undecided and decided
    shown, rest = undecided[0].split('<details class="expand more-items">')
    assert "Item number 8<" in shown and "Item number 9<" not in shown
    assert "<summary>Show 4 more items</summary>" in rest and "Item number 9<" in rest and "Item number 12<" in rest
    shown, rest = decided[0].split('<details class="expand more-items">')
    assert "Item number 1<" not in shown
    assert "<summary>Show the agenda's 12 items</summary>" in rest and "Item number 1<" in rest and "Item number 12<" in rest


def test_agenda_items_are_grouped_by_what_happens_to_them():
    """Where most of an agenda's items say what happens to them at the meeting, the page groups them: votes, public
    hearings, items sent to committee, items for information, then the rest, each in the agenda's order."""
    preview = {"items": ["Snow and ice", "Chief of Police", "Deacon Farm Lane", "Donations", "Parade", "Updates",
                         "Shopping carts"],
               "item_actions": ["vote", "referred", "hearing", "referred", "information", "unstated", "continued"]}
    assert build_site.agenda_groups(preview) == [
        ("vote", ["Snow and ice"]), ("hearing", ["Deacon Farm Lane"]), ("continued", ["Shopping carts"]),
        ("referred", ["Chief of Police", "Donations"]), ("information", ["Parade"]), ("unstated", ["Updates"])]
    # Not where fewer than half say, or all are in one group, or the actions don't match the items, or there are none.
    assert build_site.agenda_groups({**preview, "item_actions": ["vote", "referred", "unstated", "unstated", "unstated",
                                                                 "unstated", "unstated"]}) is None
    assert build_site.agenda_groups({**preview, "item_actions": ["vote"] * 7}) is None
    assert build_site.agenda_groups({**preview, "item_actions": ["vote", "referred"]}) is None
    assert build_site.agenda_groups({"items": preview["items"]}) is None and build_site.agenda_groups(None) is None


def test_a_hearing_continued_to_a_later_meeting_isnt_one_held_at_this_meeting():
    """Gloucester's City Council of 2026-11-24 continued both of its hearings ("Cont. to 12/8/2026"): its agenda has no
    public hearing held that night, for "How to take part" and the digest, though its summary and its text name them."""
    gloucester = {"summary": "Public hearings on shopping cart rules and Deacon Farm Lane, moved to later meetings.",
                  "plain_text": "PUBLIC HEARINGS\n1) Shopping cart regulations (Cont. to 12/8/2026)",
                  "items": ["Public hearing on shopping cart regulations, moved to December 8, 2026",
                            "Public hearing on Deacon Farm Lane, moved to January 12, 2026", "Snow and ice amortization"],
                  "item_actions": ["continued", "continued", "vote"]}
    assert not build_site.has_public_hearing(gloucester)
    # A hearing held: given "hearing", or an item that says it's one, not moved, with another action or none.
    assert build_site.has_public_hearing({**gloucester, "item_actions": ["hearing", "continued", "vote"]})
    assert not build_site.has_public_hearing({**gloucester, "item_actions": ["vote", "continued", "vote"]})
    # One whose action the check doubted is read by its phrase: moved, it isn't held; not, it is.
    assert not build_site.has_public_hearing({**gloucester, "item_actions": ["unstated", "continued", "vote"]})
    assert build_site.has_public_hearing({**gloucester, "item_actions": ["unstated", "continued", "vote"],
                                          "items": ["Public hearing on shopping cart regulations"] + gloucester["items"][1:]})
    # The summary isn't read where the items say: it names the moved hearings too.
    assert not build_site.has_public_hearing({**gloucester, "summary": "Continued public hearings on shopping carts."})
    # With items held back by the check, whose actions aren't known: any public hearing named, as before, unless an item
    # shown is put off (the agenda's own text names it).
    assert not build_site.has_public_hearing({**gloucester, "not_shown": 1})
    held_back = {**gloucester, "items": ["Snow and ice amortization"], "item_actions": ["vote"], "not_shown": 1}
    assert build_site.has_public_hearing(held_back)
    assert not build_site.has_public_hearing({**held_back, "not_shown": 0})
    assert build_site.has_public_hearing({**gloucester, "items": gloucester["items"][2:] + ["Rezoning 5 Main Street"],
                                          "item_actions": ["vote", "hearing"]})
    # Without the items' actions (an older summary, or none stated), any public hearing it names, as before.
    assert build_site.has_public_hearing({**gloucester, "item_actions": []})
    assert build_site.has_public_hearing({**gloucester, "item_actions": ["unstated"] * 3})
    assert build_site.has_public_hearing({"summary": "", "plain_text": "PUBLIC HEARING", "items": []})
    assert not build_site.has_public_hearing(None) and not build_site.has_public_hearing({"items": ["Budget"]})


def test_a_grouped_agenda_on_its_page(tmp_path):
    """The meeting page shows a grouped agenda under a heading for each group, and says the items sent to committee
    or a department aren't finally decided at the meeting, and those continued aren't taken up at it; a group of more than ten shows its first eight, the rest a tap away."""
    import shutil
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    grouped = 0
    for path in sorted((data / "summaries").glob("*.json")):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda" and rec.get("items"):
            rec["items"] = (["Snow and ice amortization schedule", "Public hearing on shopping cart rules"]
                            + [f"Referred item {n}" for n in range(1, 13)])
            rec["item_actions"] = ["vote", "continued"] + ["referred"] * 12
            rec["item_action_words"] = ["FCV", "Cont. to 1/12/2026"] + ["refer B&F"] * 12
            rec["fact_check"] = {"version": factcheck.VERSION, "source": "pdf", "result": "ok", "problems": []}
            path.write_text(json.dumps(rec))
            grouped += 1
    assert grouped
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    pages = [p.read_text() for p in (tmp_path / "site" / "meetings").glob("20*/index.html")
             if "Referred item 12" in p.read_text() and 'class="decision-rows"' not in p.read_text()]
    assert pages
    page = pages[0]
    assert '<h3 id="agenda-items">Up for a vote</h3>' in page and "<h3>Sent to committee or department</h3>" in page
    assert page.index("Snow and ice amortization schedule") < page.index("<h3>Sent to committee or department</h3>")
    # Not finally decided: a first reading sent on is voted that night.
    assert "They aren't finally decided at this meeting." in page and "Agenda items</h3>" not in page
    # An item put off to a later meeting is under its own heading, not with the public hearings.
    assert "<h3>Continued to a later meeting</h3>" in page and "They aren't taken up at this one." in page
    assert page.index("<h3>Continued to a later meeting</h3>") < page.index("Public hearing on shopping cart rules")
    assert page.index("Public hearing on shopping cart rules") < page.index("<h3>Sent to committee or department</h3>")
    assert "<h3>Public hearings</h3>" not in page
    referred = page[page.index("<h3>Sent to committee or department</h3>"):]
    shown, rest = referred.split('<details class="expand more-items">', 1)
    assert "Referred item 8<" in shown and "Referred item 9<" not in shown
    assert "<summary>Show 4 more items</summary>" in rest and "Referred item 12<" in rest


def test_dates_this_year_leave_out_the_year():
    with i18n.use("en"):
        assert build_site.format_date("2026-10-19", "weekday_month_day") == "Monday, October 19"


def test_day_headings_say_the_year_only_for_another_year(site_dir):
    page = (site_dir / "meetings" / "index.html").read_text()
    headings = re.findall(r'<h3 class="day-heading" id="day-(\d{4})-[^"]+"><time[^>]*>([^<]+)</time>', page)
    assert headings
    for year, said in headings:
        assert (year in said) == (year != "2026"), said


def test_the_footer(site_dir, config):
    """The footer says what the site is in one paragraph and links the city's own website; the date is in the strip
    at the top, written there by today.js in the town's time zone, not into the page."""
    home = (site_dir / "index.html").read_text()
    footer = home[home.index("<footer"):]
    assert "An independent site, not affiliated with the City of Gloucester." in footer
    assert f'href="{config["town"]["official_site"]}"' in footer and ">City website<" in footer
    assert "Updated <time" not in footer
    assert '<span class="topline-date" data-timezone="America/New_York"></span>' in home[:home.index("<main")]
    assert '/static/js/today.' in home


def test_fonts_are_linked_by_content_version(site_dir):
    """The stylesheet's fonts and the pages' preloads carry ?v=<content hash>, as the scripts do, so they're
    cached for a year by a URL that changes with the file (worker/sites.js cacheControl)."""
    css = (site_dir / "static" / "css" / "site.css").read_text()
    fonts = re.findall(r"url\(/static/fonts/([^)?]+)\?v=([0-9a-f]{10})\)", css)
    assert fonts and not re.search(r"url\(/static/fonts/[^)?]+\)", css)
    for name, version in fonts:
        assert build_site.content_version(site_dir / "static" / "fonts" / name) == version
    home = (site_dir / "index.html").read_text()
    assert re.search(r'<link rel="preload" href="/static/fonts/public-sans-400\.woff2\?v=[0-9a-f]{10}" as="font"', home)
    assert '/static/fonts/public-sans-400.woff2"' not in home


def test_about_page_for_a_calendar_without_an_archive_center(tmp_path, monkeypatch):
    """A CivicPlus town whose meetings come from its calendar alone ([meetings] without [archive]) builds, and its
    About page names the calendar as the meetings' source, not an Archive Center it doesn't read."""
    from conftest import BUILT_AT
    from pipeline.config import load_config
    town = load_config("gloucester")
    town["sections"] = [s for s in town["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("archive", "drive_meetings", "seeclickfix", "permits", "finance", "schools", "housing", "labor",
                  "freshness", "storage", "officials"):
        town.pop(table, None)
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    build_site.build("gloucester", tmp_path / "site", data_dir=tmp_path / "data", now=BUILT_AT)
    about = (tmp_path / "site" / "about" / "index.html").read_text()
    assert "<strong>Meetings:</strong> the city's" in about
    assert "Archive Center" not in about


def test_about_page_and_signup_for_a_digest_the_site_keeps(tmp_path, monkeypatch):
    """With [digest] kept_by = "site" (the forms' Lambda, which keeps the addresses in its own database and sends
    with Amazon SES), the About page and the signup form say the site keeps the address and the provider only sends,
    with nothing about an IP address passed on or a site that keeps none of it."""
    from conftest import BUILT_AT
    from pipeline.config import load_config
    town = load_config("gloucester")
    town["sections"] = [s for s in town["sections"] if s["slug"] in ("meetings", "digest", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "storage",
                  "officials"):
        town.pop(table, None)
    town["digest"] = {"signup": True, "provider": "Amazon SES", "privacy_url": "https://aws.amazon.com/privacy/",
                      "kept_by": "site"}
    monkeypatch.setattr(build_site, "load_config", lambda slug: town)
    build_site.build("gloucester", tmp_path / "site", data_dir=tmp_path / "data", now=BUILT_AT)
    about = " ".join((tmp_path / "site" / "about" / "index.html").read_text().split())
    assert ("your email address and the town and language you chose are kept in this site's own database until you "
            "unsubscribe") in about
    assert "with a record of each issue sent to it for 30 days. A signup you don't confirm is deleted after 7 days" in about
    assert "The emails are sent by Amazon SES" in about and "don't record whether you open them" in about
    assert 'href="https://aws.amazon.com/privacy/"' in about
    assert "keeps none of it" not in about and "the IP address you signed up from" not in about
    form = (tmp_path / "site" / "digest" / "index.html").read_text()
    assert "This site keeps your address until you unsubscribe." in form and "Amazon SES" not in form


def test_a_public_hearing_is_said_once_on_the_home_page(tmp_path):
    """The hearings box has each hearing's short date and summary line; the hearing's row under "Coming up" has a
    "Public hearing" flag in place of that line, so no meeting's text is on the home page twice (Worcester's and
    Gloucester's, 2026-12-07)."""
    import shutil
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    for path in (data / "summaries").glob("*.json"):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda":
            rec["items"] = [*rec.get("items", []), "Public hearing on the Harbor Plan"]
            path.write_text(json.dumps(rec))
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    home = (tmp_path / "site" / "index.html").read_text()
    box = home[home.index('class="notice"'):]
    box = box[:box.index("</div>")]
    assert re.search(r"<h3>Public hearings?: you can speak</h3>", box)
    hearings = re.findall(r'<li><a href="([^"]+)">.*?</li>', box, re.S)
    assert hearings
    times = re.findall(r'<span class="item-detail">(<time[^>]*>[^<]*</time>[^<]*)</span>', box)
    assert len(times) == len(hearings)
    for when in times:
        assert re.fullmatch(r'<time datetime="[\d-]+">[A-Z][a-z]{2}, [A-Z][a-z]{2} \d{1,2}</time>( · \d{1,2}:\d\d [AP]M)?', when)
    # (The fixture's meetings share their summaries, so each hearing's row is found by its link.)
    week = home[home.index('id="coming-up"'):home.index('id="find"')]
    rows = re.findall(r'<li class="meeting-item">.*?</li>', week, re.S)
    flagged = [r for r in rows if '<span class="flag">Public hearing</span>' in r]
    assert flagged
    lines = dict(re.findall(r'<li><a href="([^"]+)">.*?</time>[^<]*</span><span class="item-detail">([^<]+)</span>', box, re.S))
    assert lines
    for row in flagged:
        url = re.search(r'href="([^"]+)"', row).group(1)
        assert url in hearings
        assert 'class="meeting-preview"' not in row
        # The box's line for this hearing isn't in its row: the row's summary line is the only place it could be.
        assert url not in lines or lines[url] not in row
    for row in rows:
        if re.search(r'href="([^"]+)"', row).group(1) not in hearings:
            assert "Public hearing</span>" not in row


def test_the_street_lookup_and_the_search_are_one_section(site_dir):
    """"Find what affects you", after the week's news: the street lookup, saying that it emails where its alerts are on,
    then the site's search under "Or search the whole site", without its note. "Other ways to follow" has links, not a
    second signup."""
    home = (site_dir / "index.html").read_text()
    section = home[home.index('<h2 id="find">Find what affects you</h2>'):home.index('id="numbers"')]
    assert section.index('id="home-street"') < section.index('id="home-search"')
    assert ("See every agenda your street has been on, and get an email when it comes up again."
            in section)
    assert '<label id="home-search-label" for="home-search">Or search the whole site</label>' in section
    assert 'id="home-search-note"' not in section and 'aria-describedby="home-search-note"' not in section
    assert home.count('class="line-form site-search"') == 1 and home.count('id="home-street"') == 1
    follow = home[home.index('<h2 id="keep-up">Other ways to follow</h2>'):home.index("<footer")]
    assert "<form" not in follow and 'class="link-row"' in follow


@pytest.mark.parametrize("lang, alerts, documents, sources, line", [
    ("en", True, True, "agenda items and 311 requests",
     "See every agenda your street has been on, and get an email when it comes up again."),
    # The alerts' follow form is on the English pages only.
    ("es", True, True, "puntos de la agenda y solicitudes al 311", "Vea cada agenda en la que ha aparecido su calle."),
    ("en", False, True, "agenda items", "See every agenda your street has been on."),
    # Without agendas, the lookup says what it has.
    ("en", False, False, "building permits and 311 requests", "See the building permits and 311 requests on your street."),
    ("es", False, False, "solicitudes al 311", "Vea lo que hay en su calle: solicitudes al 311."),
])
def test_the_street_lookup_says_what_it_does_for_the_town(lang, alerts, documents, sources, line):
    """The street lookup's line promises an email only where its alerts work for the town and the page's language,
    and agendas only where they're searched."""
    html_text = render_home_find(lang, street_sources=sources, alerts={"provider": "x"} if alerts else None,
                                 meeting_links={"documents": documents})
    assert f'<p class="small" id="home-street-note">{html.escape(line, quote=False)}</p>' in html_text
    assert ("email" in html_text or "correo" in html_text) == (alerts and lang == "en" and documents)


@pytest.mark.parametrize("lang, heading, label", [("en", "Find what affects you", "Search Gloucester Publick"),
                                                  ("es", "Encuentre lo que le afecta", "Buscar en Gloucester Publick")])
def test_a_town_without_a_street_lookup_has_the_search_alone(lang, heading, label):
    """A town with no street lookup (no street_sources) has the site's search alone under the same heading, with its
    own label and the note on what it searches."""
    html_text = render_home_find(lang, street_sources="", alerts=None, meeting_links={"documents": True})
    assert f'<h2 id="find">{heading}</h2>' in html_text
    assert 'id="home-street"' not in html_text
    assert f'<label id="home-search-label" for="home-search">{label}</label>' in html_text
    assert 'id="home-search-note"' in html_text
    # Nor anything for a town without meetings or a street lookup.
    assert render_home_find(lang, street_sources="", alerts=None, meeting_links={"documents": False},
                            config={}).strip() == ""


def render_home_find(lang: str, config: dict | None = None, **context) -> str:
    """The home page's "Find what affects you" (site/templates/home_find.html) on its own."""
    from jinja2 import Environment, FileSystemLoader

    from pipeline import i18n
    env = Environment(loader=FileSystemLoader(str(build_site.SITE_DIR / "templates")), autoescape=True,
                      trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.i18n"])
    env.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True, pgettext=i18n.pgettext)
    env.policies["ext.i18n.trimmed"] = True
    with i18n.use(lang):
        return env.get_template("home_find.html").render(
            config={"meetings": {}} if config is None else config, site={"name": "Gloucester Publick"}, lang=lang,
            **context)


def test_llms_txt(site_dir, config):
    """/llms.txt names the site and links only what the build wrote, on the town's own address."""
    text = (site_dir / "llms.txt").read_text()
    base = f"https://{config['site']['domain']}"
    assert text.startswith(f"# {config['site']['name']}\n\n> {config['site']['tagline']}\n")
    links = re.findall(r"\]\((https://[^)]+)\)", text)
    assert f"{base}/data/meetings.json" in links and f"{base}/meetings/" in links
    for url in links:
        assert url.startswith(base + "/"), url
        path = url[len(base):]
        assert (site_dir / build_site.llms_path(path)).exists(), path
    assert "\n## Data\n" in text


@pytest.mark.parametrize("change, absent", [
    (lambda c: c.pop("summaries", None), ("summar", "decision", "decisions.csv")),
    (lambda c: c["meetings"].__setitem__("documents", False), ("summar", "agenda", "minutes", "feed.xml")),
    (lambda c: c.pop("meetings"), ("Public meetings", "summar", "meetings.json", "calendar.ics")),
])
def test_llms_txt_says_only_what_the_town_has(tmp_path, config, change, absent):
    """A town without summaries, with only a meeting calendar, or without meetings isn't described as having them,
    even where its files are there."""
    town = copy.deepcopy(config)
    change(town)
    for path in ("index.html", "meetings/index.html", "about/index.html", "data/index.html", "data/meetings.json",
                 "meetings/data/decisions.csv", "meetings/calendar.ics", "feed.xml"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("")
    if "meetings" not in town:
        for path in ("data/meetings.json", "meetings/data/decisions.csv", "meetings/calendar.ics", "feed.xml"):
            (tmp_path / path).unlink()
    build_site.write_llms_txt(tmp_path, town, ["en"])
    text = (tmp_path / "llms.txt").read_text()
    body = text.split("\n", 4)[4]  # past the name and the tagline, which are the town's own words
    for word in absent:
        assert word not in body, word


def test_export_links_a_document_the_city_posts_where_no_copy_is_saved():
    """A meeting's agenda_url and minutes_url in the export: the listing's link, or the saved document's, so minutes on
    a portal that won't let a copy be downloaded are in the file though its minutes are null."""
    from pipeline.build_site import export_links
    portal = "https://portal.example/Portal/DocView.aspx?id=369129&repo=r-1"
    assert export_links({"minutes_url": portal, "agenda": None, "minutes_doc": None}) == {
        "agenda_url": None, "minutes_url": portal}
    assert export_links({"agenda": {"source_url": "https://town.example/a.pdf"}, "minutes_doc": None}) == {
        "agenda_url": "https://town.example/a.pdf", "minutes_url": None}
    assert export_links({"agenda_url": "https://town.example/listed.pdf", "agenda": {"source_url": "https://town.example/a.pdf"},
                         "minutes_doc": None})["agenda_url"] == "https://town.example/listed.pdf"
