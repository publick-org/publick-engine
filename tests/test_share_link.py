"""The link that shares a page (macros.html share_link, site/static/js/share.js): on every meeting page and the
Past meetings page, hidden without the script; in a browser, "Copy link" copies the page's address, a phone's
"Share" opens its share menu, and a share that went through is counted (count.js) without where it went.

The built site is served at its real hostname, as in test_count.py: the clipboard needs a secure page, and the
counter counts nothing on localhost."""

import mimetypes
import re
from urllib.parse import parse_qs, urlsplit

import pytest

from pipeline import i18n

SITE = "https://gloucester-ma.publick.org"
COUNTER = "https://publick.goatcounter.com/count"
MEETING = "/meetings/2026-07-09-city-council-budget-and-finance-committee/"
NO_DOCUMENTS = "/meetings/2026-10-14-school-committee/"


def meeting_pages(site_dir):
    return sorted(p for p in site_dir.glob("meetings/*/index.html") if re.match(r"\d{4}-\d\d-\d\d-", p.parent.name))


def og_title(html: str) -> str:
    return re.search(r'<meta property="og:title" content="([^"]*)"', html).group(1)


def share_links(html: str) -> list[str]:
    return re.findall(r"<(?:span|p) class=\"share[^\"]*\" data-share [^>]*>", html)


def test_every_meeting_page_has_one_share_link_to_its_own_address(site_dir):
    """Shared with the page's canonical address and the name its preview card has, which names the town."""
    pages = meeting_pages(site_dir)
    assert pages
    for page in pages:
        html = page.read_text(encoding="utf-8")
        [link] = share_links(html)
        canonical = re.search(r'<link rel="canonical" href="([^"]+)"', html).group(1)
        assert f'data-url="{canonical}"' in link and f'data-title="{og_title(html)}"' in link, page
        assert "Gloucester" in og_title(html), page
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
    assert f'data-title="{og_title(html)}"' in link and f'data-url="{SITE}/meetings/past/"' in link
    assert html.count("/static/js/share.js") == 1


def test_spanish_wording():
    """"Share" the verb has its own context, apart from the housing table's "Share" (a percentage)."""
    es = i18n.strings("es")
    assert es[("verb", "Share")] == "Compartir" and es[(None, "Share")] == "Porcentaje"
    assert es[(None, "Copy link")] and es[(None, "Link copied")] and es[(None, "Couldn't copy the link")]


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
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


def shares(page, beacons, expected):
    """The share events counted, once the expected number has come (or a second has passed)."""
    for _ in range(20):
        found = [b for b in beacons if b.get("e") == "true" and b["p"].endswith("/share")]
        if len(found) >= expected:
            break
        page.wait_for_timeout(50)
    return found


def test_copy_link_copies_the_address_and_says_so(open_page):
    from playwright.sync_api import expect

    opened, beacons = open_page
    page = opened(MEETING)
    button = page.locator(".share-button")
    expect(button).to_be_visible()
    expect(button).to_have_text("Copy link")
    button.click()
    expect(button).to_have_text("Link copied")
    assert page.evaluate("navigator.clipboard.readText()") == SITE + MEETING
    assert page.text_content("[data-share] [role=status]") == "Link copied"
    expect(button).to_have_text("Copy link", timeout=5000)
    assert page.text_content("[data-share] [role=status]") == ""
    # Counted once a page, without the page or where it went.
    button.click()
    expect(button).to_have_text("Link copied")
    page.wait_for_timeout(200)
    [share] = shares(page, beacons, 1)
    assert share["p"] == "gloucester-ma/share" and share["t"] == ""


def test_a_copy_that_fails_says_so(open_page):
    from playwright.sync_api import expect

    opened, beacons = open_page
    page = opened(MEETING)
    page.evaluate("() => { navigator.clipboard.writeText = function () { return Promise.reject(new DOMException('no', 'NotAllowedError')); }; }")
    button = page.locator(".share-button")
    button.click()
    expect(button).to_have_text("Couldn't copy the link")
    assert page.text_content("[data-share] [role=status]") == "Couldn't copy the link"
    expect(button).to_have_text("Copy link", timeout=5000)
    assert shares(page, beacons, 0) == []


def test_phone_opens_its_share_menu_with_the_pages_name_and_address(open_page):
    opened, beacons = open_page
    page = opened(MEETING, phone=True)
    button = page.locator(".share-button")
    assert button.inner_text() == "Share"
    button.click()
    assert len(shares(page, beacons, 1)) == 1
    title = page.get_attribute('meta[property="og:title"]', "content")
    assert title.startswith("Gloucester, MA ")
    assert page.evaluate("window.shared") == [{"title": title, "url": SITE + MEETING}]


@pytest.mark.parametrize("error, label", [("AbortError", "Share"), ("InvalidStateError", "Share"), ("NotAllowedError", "Copy link")])
def test_a_share_menu_that_closes_or_fails(open_page, error, label):
    """Closing the menu, or tapping while it's open, changes nothing and isn't counted; a menu the browser refuses
    makes the link a Copy link for the next tap."""
    opened, beacons = open_page
    page = opened(MEETING, phone=True)
    page.evaluate("(name) => { navigator.share = function () { return Promise.reject(new DOMException('', name)); }; }", error)
    page.click(".share-button")
    page.wait_for_timeout(200)
    assert page.locator(".share-label").inner_text() == label
    assert shares(page, beacons, 0) == []


def test_without_the_script_nothing_shows_and_nothing_moves(open_page):
    """Hidden, keeping its place, so the page doesn't move when the script shows it."""
    opened, _ = open_page
    for path in (MEETING, NO_DOCUMENTS, "/meetings/past/"):
        page = opened(path, javascript=False)
        assert not page.locator(".share").is_visible()
        assert not page.locator(".share-button").is_visible()
        below = page.locator("main h2").first.bounding_box()["y"]
        page = opened(path)
        assert page.locator(".share-button").is_visible()
        assert page.locator("main h2").first.bounding_box()["y"] == below, path
    assert opened(MEETING, javascript=False).locator(".doc-links").inner_text().strip().startswith("Minutes (PDF)")


def hits(page, x, y, selector):
    return page.evaluate(f"!!(document.elementFromPoint({x}, {y}) || document.body).closest({selector!r})")


def test_tap_target_on_a_line_of_its_own(open_page):
    """Alone on its line, a finger's height to tap (about 44 pixels)."""
    opened, _ = open_page
    for path in (NO_DOCUMENTS, "/meetings/past/"):
        page = opened(path, phone=True)
        box = page.locator(".share-button").bounding_box()
        for dy in (-21, 21):
            assert hits(page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + dy, ".share-button"), path


def test_tap_target_in_a_line_of_links_never_takes_anothers(open_page):
    """In the line of a meeting's documents, the link reaches past its text into the gap between lines, and no
    further: a tap on a link of the line above still opens that link. The line is no taller for it."""
    opened, _ = open_page
    page = opened(MEETING, phone=True)
    line = page.locator(".doc-links").bounding_box()["height"]
    page.evaluate("() => { document.querySelector('.share').style.visibility = 'hidden'; }")
    assert page.locator(".doc-links").bounding_box()["height"] == line
    page.evaluate("() => { document.querySelector('.share').style.visibility = ''; }")
    # Recordings and a transcript, so the line wraps and the share link is under other links.
    page.evaluate("""() => {
        const line = document.querySelector('.doc-links');
        line.insertAdjacentHTML('afterbegin', '<a href="#r1">Recording 1</a> <span class="runtime">(2 hr 14 min)</span>'
            + '<span class="sep"> · </span><a href="#r2">Recording 2</a> <span class="runtime">(48 min)</span><span class="sep"> · </span>');
        line.querySelector('.share').insertAdjacentHTML('beforebegin', '<span class="sep"> · </span><a href="#t">Machine transcript</a>');
    }""")
    box = page.locator(".share-button").bounding_box()
    centre = box["x"] + box["width"] / 2
    assert hits(page, centre, box["y"] - 2, ".share-button") and hits(page, centre, box["y"] + box["height"] + 2, ".share-button")
    above = [a for a in page.locator(".doc-links a").all() if a.bounding_box()["y"] + a.bounding_box()["height"] <= box["y"] + 1]
    assert above, "the line didn't wrap"
    for a in above:
        b = a.bounding_box()
        for x in range(int(b["x"]) + 1, int(b["x"] + b["width"]), 4):
            assert hits(page, x, b["y"] + b["height"] - 1, f'a[href="{a.get_attribute("href")}"]'), a.inner_text()
