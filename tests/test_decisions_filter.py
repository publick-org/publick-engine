"""The Decisions page's topic filter (site/static/js/decisions.js), in a browser, on a page shaped as the template
makes it: two open months, "Earlier months", and a folded one."""

import pytest

from pipeline import build_site

PAGE = """<!doctype html><html><body>
<div class="topic-filter" role="group" hidden>
  <button type="button" data-topic="" aria-pressed="true">All topics</button>
  <button type="button" data-topic="housing" aria-pressed="false">Housing</button>
  <button type="button" data-topic="schools" aria-pressed="false">Schools</button>
  <button type="button" data-topic="parks" aria-pressed="false">Parks</button>
</div>
<p class="small topic-note" hidden>Decisions without a topic are shown only under All topics.</p>
<p class="small topic-none" hidden>No decisions on this topic in these months.</p>
<section class="decision-month" id="nov"><h2>November</h2><ul class="decision-rows decision-feed">
  <li data-topic="housing">A</li><li data-topic="schools">B</li></ul></section>
<section class="decision-month" id="oct"><h2>October</h2><ul class="decision-rows decision-feed">
  <li data-topic="schools">C</li><li>D, no topic</li></ul></section>
<h2 id="earlier">Earlier months</h2>
<section class="decision-month" id="sep"><details class="expand month-fold"><summary>September</summary>
  <ul class="decision-rows decision-feed"><li data-topic="housing">E</li></ul></details></section>
<script>%s</script>
</body></html>"""


@pytest.fixture(scope="module")
def page():
    playwright_api = pytest.importorskip("playwright.sync_api")
    script = (build_site.SITE_DIR / "static" / "js" / "decisions.js").read_text(encoding="utf-8")
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(PAGE % script)
        yield page
        browser.close()


def state(page):
    return page.evaluate("""() => ({
        rows: [...document.querySelectorAll('.decision-feed > li')].filter(li => !li.hidden).map(li => li.textContent),
        months: [...document.querySelectorAll('.decision-month')].filter(s => !s.hidden).map(s => s.id),
        earlier: !document.getElementById('earlier').hidden,
        folded_open: document.querySelector('details.month-fold').open,
        note: !document.querySelector('.topic-note').hidden,
        none: !document.querySelector('.topic-none').hidden,
        pressed: [...document.querySelectorAll('.topic-filter button')].filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.textContent),
    })""")


def test_the_filter_shows_one_topics_decisions_and_their_months(page):
    assert page.is_visible(".topic-filter")
    page.click("text=Schools")
    s = state(page)
    assert s["rows"] == ["B", "C"] and s["months"] == ["nov", "oct"] and not s["earlier"]
    assert s["note"] and not s["none"] and s["pressed"] == ["Schools"]
    # A topic in a folded month opens it, under its heading.
    page.click("text=Housing")
    s = state(page)
    assert s["rows"] == ["A", "E"] and s["months"] == ["nov", "sep"] and s["earlier"] and s["folded_open"]
    # A topic with none says so.
    page.click("text=Parks")
    s = state(page)
    assert s["rows"] == [] and s["months"] == [] and s["none"]
    # All topics shows every decision again, those without a topic too.
    page.click("text=All topics")
    s = state(page)
    assert s["rows"] == ["A", "B", "C", "D, no topic", "E"] and s["months"] == ["nov", "oct", "sep"]
    assert s["earlier"] and not s["note"] and not s["none"] and s["pressed"] == ["All topics"]
