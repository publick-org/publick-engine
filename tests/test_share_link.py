"""The link that shares a page (macros.html share_link, site/static/js/share.js): on every meeting page and the
Past meetings page, hidden without the script; in a browser, "Copy link" copies the page's address, a phone's
"Share" opens its share menu, and a share that went through is counted (count.js) without where it went.

The built site is served at its real hostname, as in test_count.py: the clipboard needs a secure page, and the
counter counts nothing on localhost."""

import mimetypes
import re
from urllib.parse import parse_qs, urlsplit

import pytest

SITE = "https://gloucester-ma.publick.org"
COUNTER = "https://publick.goatcounter.com/count"
MEETING = "/meetings/2026-07-09-city-council-budget-and-finance-committee/"
NO_DOCUMENTS = "/meetings/2026-10-14-school-committee/"


def share_links(html: str) -> list[str]:
    return re.findall(r"<(?:span|p) class=\"share[^\"]*\" data-share [^>]*>", html)


def test_every_meeting_page_has_one_share_link_to_its_own_address(site_dir):
    pages = sorted(site_dir.glob("meetings/2026-*/index.html"))
    assert pages
    for page in pages:
        html = page.read_text(encoding="utf-8")
        [link] = share_links(html)
        canonical = re.search(r'<link rel="canonical" href="([^"]+)"', html).group(1)
        assert f'data-url="{canonical}"' in link and " hidden" in link, page
        assert html.count("/static/js/share.js") == 1, page


def test_share_link_follows_the_documents_or_stands_alone(site_dir):
    """After a meeting's documents, on their line with a dot; with none, on a line of its own, and no dot."""
    html = (site_dir / MEETING.strip("/") / "index.html").read_text(encoding="utf-8")
    line = re.search(r'<p class="doc-links">(.*?)</p>', html, re.S).group(1)
    assert "Minutes (PDF)" in line and 'data-share' in line and '<span class="sep" aria-hidden="true"> · </span><button' in line
    html = (site_dir / NO_DOCUMENTS.strip("/") / "index.html").read_text(encoding="utf-8")
    [link] = share_links(html)
    assert link.startswith('<p class="share doc-links"') and "· </span><button" not in html


def test_past_meetings_page_has_a_share_link(site_dir):
    html = (site_dir / "meetings" / "past" / "index.html").read_text(encoding="utf-8")
    [link] = share_links(html)
    assert 'data-title="Past meetings"' in link and f'data-url="{SITE}/meetings/past/"' in link


playwright_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def open_page(browser, site_dir):
    """A page of the built site in a new browser context, and the counter's beacons."""
    contexts, beacons = [], []

    def serve(route):
        file = site_dir / urlsplit(route.request.url).path.lstrip("/")
        if file.is_dir():
            file = file / "index.html"
        route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "text/html")

    def count(route):
        beacons.append({k: v[0] for k, v in parse_qs(urlsplit(route.request.url).query, keep_blank_values=True).items()})
        route.fulfill(status=204)

    def opened(path, phone=False, javascript=True):
        options = {"has_touch": True, "is_mobile": True, "viewport": {"width": 390, "height": 844}} if phone else {}
        context = browser.new_context(java_script_enabled=javascript, **options)
        contexts.append(context)
        context.route(SITE + "/**", serve)
        context.route(COUNTER + "*", count)
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=SITE)
        if phone:
            # Headless Chromium has no share menu: a stand-in that records what it was given.
            context.add_init_script("window.shared = []; navigator.share = function (d) { window.shared.push(d); return Promise.resolve(); };")
        page = context.new_page()
        page.goto(SITE + path)
        page.wait_for_load_state("networkidle")
        return page

    yield opened, beacons
    for context in contexts:
        context.close()


def shares(beacons):
    return [b for b in beacons if b.get("e") == "true" and b["p"].endswith("/share")]


def test_copy_link_copies_the_address_and_says_so(open_page):
    opened, beacons = open_page
    page = opened(MEETING)
    button = page.locator(".share-button")
    assert button.is_visible() and button.inner_text() == "Copy link"
    button.click()
    assert page.evaluate("navigator.clipboard.readText()") == SITE + MEETING
    assert button.inner_text() == "Link copied"
    assert page.text_content("[data-share] [role=status]") == "Link copied"
    playwright_api.expect(button).to_have_text("Copy link", timeout=5000)
    assert page.text_content("[data-share] [role=status]") == ""
    [share] = shares(beacons)
    assert share["p"] == "gloucester-ma/share" and share["t"] == MEETING


def test_phone_opens_its_share_menu_with_the_pages_name_and_address(open_page):
    opened, beacons = open_page
    page = opened(MEETING, phone=True)
    button = page.locator(".share-button")
    assert button.inner_text() == "Share"
    button.click()
    page.wait_for_timeout(100)
    assert page.evaluate("window.shared.length") == 1 and page.evaluate("window.shared[0]") == {
        "title": "City Council Budget & Finance Committee – Jul 9, 2026", "url": SITE + MEETING}
    assert len(shares(beacons)) == 1


def test_closing_the_share_menu_is_not_counted(open_page):
    opened, beacons = open_page
    page = opened(MEETING, phone=True)
    page.evaluate("() => { navigator.share = function () { return Promise.reject(new DOMException('closed', 'AbortError')); }; }")
    page.click(".share-button")
    page.wait_for_timeout(200)
    assert shares(beacons) == [] and page.locator(".share-label").inner_text() == "Share"


def test_without_the_script_nothing_shows(open_page):
    opened, _ = open_page
    page = opened(MEETING, javascript=False)
    assert not page.locator(".share").is_visible()
    assert page.locator(".doc-links").inner_text().strip().startswith("Minutes (PDF)")
    assert "·" not in page.locator(".doc-links").inner_text()


def test_tap_target_is_full_size_without_a_taller_line(open_page):
    """The link is a finger's height to tap (about 44 pixels), and the line of documents is no taller for it."""
    opened, _ = open_page
    page = opened(MEETING, phone=True)
    box = page.locator(".share-button").bounding_box()
    for dy in (-21, 21):
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + dy
        assert page.evaluate(f"!!document.elementFromPoint({x}, {y}).closest('.share-button')")
    line = page.locator(".doc-links").bounding_box()["height"]
    page.evaluate("() => { document.querySelector('.share').hidden = true; }")
    assert page.locator(".doc-links").bounding_box()["height"] == line
