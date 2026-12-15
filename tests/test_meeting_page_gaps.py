"""A meeting page says why something is missing, and links only where there's an address: a saved agenda whose summary
was given up on (summarize.MAX_TRIES) says it's posted rather than leave its section empty, and a meeting listed in more
than one place names a listing that has no address of its own without a link to "None". Both found by the site
checks (site_checks/test_town_site.py), whose empty-section and internal-link checks are run here on the built pages
(the links check as tests/test_site.py has it, the empty-section one as SECTION below)."""
import copy
import json
import re
import shutil
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import test_site as checks

from pipeline import build_site, summarize

NOW = datetime(2026, 12, 8, 7, 0, tzinfo=ZoneInfo("America/New_York"))
GAVE_UP = "c" * 64
# A meeting page's Agenda or minutes section, as site_checks/test_town_site.py finds it.
SECTION = re.compile(r'<h2 id="(minutes|agenda)">.*?</h2>(.*?)(?=<h2|</main>)', re.S)


@pytest.fixture(scope="module")
def built(tmp_path_factory, data_dir, config):
    """The test town with a held City Council meeting whose agenda's summary stopped early MAX_TRIES times, and an
    upcoming committee meeting known from both the city calendar and the Archive Center, whose listing there has
    no address (as an archive record has none); in English and Spanish."""
    base = tmp_path_factory.mktemp("gaps")
    data = base / "data"
    shutil.copytree(data_dir, data)
    store_path = data / "meetings" / "meetings.json"
    store = json.loads(store_path.read_text())
    town = copy.deepcopy(config)
    # Any calendar meeting with a saved agenda small enough to summarize, as the model for the ones added.
    model = next(m for m in store.values() if m.get("agendas") and not m.get("source") and m.get("source_url")
                 and (m["agendas"][-1].get("bytes") or 0) <= summarize.MAX_BYTES)
    town["site"]["languages"] = ["en", "es"]

    held = copy.deepcopy(model)
    agenda = {**held["agendas"][-1], "sha256": GAVE_UP, "id": "9001", "file": "9001.pdf"}
    held.update({"id": "9001", "date": "2026-12-03", "body": "City Council", "slug": "2026-12-03-city-council",
                 "title": "City Council Meeting", "agendas": [agenda], "history": [],
                 "source_url": model["source_url"] + "-9001"})
    store[held["id"]] = held
    shutil.copy(data / "meetings" / "agendas" / model["agendas"][-1]["file"], data / "meetings" / "agendas" / "9001.pdf")
    (data / summarize.STOPPED_EARLY).write_text(json.dumps({GAVE_UP: {"summary": {
        "model": town["summaries"]["model"], "version": summarize.KINDS["agenda"]["version"],
        "max_tokens": summarize.KINDS["agenda"]["max_tokens"], "tries": summarize.MAX_TRIES}}}))

    calendar = copy.deepcopy(model)
    calendar.update({"id": "9002", "date": "2026-12-10", "body": "Ad-Hoc Search Committee", "history": [],
                     "slug": "2026-12-10-ad-hoc-search-committee", "title": "Ad-Hoc Search Committee",
                     "start_time": "18:00", "source_url": model["source_url"] + "-9002"})
    archive = {k: v for k, v in calendar.items() if k not in ("source_url", "address", "location_name")}
    archive.update({"id": "archive-9003", "source": "archive", "start_time": None, "history": [],
                    "slug": "2026-12-10-ad-hoc-search-committee-2"})
    store[calendar["id"]], store[archive["id"]] = calendar, archive
    store_path.write_text(json.dumps(store))

    # The town summarizes agendas, so the held meeting's agenda waits for none only because its summary was given up on.
    assert town["summaries"]["model"]
    out = base / "site"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", out, data_dir=data, now=NOW)
    return out


def page(out, path):
    return (out / path / "index.html").read_text()


def test_an_agenda_given_up_on_says_it_is_posted(built):
    html = page(built, "meetings/2026-12-03-city-council")
    section = html[html.index('<h2 id="agenda">'):]
    section = section[:section.index("<h2", 5)]
    assert "The agenda is posted and linked below." in section
    assert "will be added" not in section
    # No meeting page has an empty Agenda or minutes section (site_checks' test_meeting_pages_say_why_something_is_missing).
    for path in built.glob("**/meetings/*/index.html"):
        for name, body in SECTION.findall(path.read_text()):
            assert re.sub(r"<[^>]+>|\s", "", body), f"{path.relative_to(built)}: empty {name} section"


def test_a_listing_without_an_address_is_named_without_a_link(built):
    pages = [p for p in built.glob("**/meetings/2026-12-10-ad-hoc-search-committee*/index.html")
             if 'http-equiv="refresh"' not in p.read_text()]
    assert pages
    for p in pages:
        html = p.read_text()
        assert 'href="None"' not in html, p
    english = next(p.read_text() for p in pages if "/es/" not in str(p))
    # The two listings, one meeting: one with a time, the other without.
    assert "the same board on the same day, and only one listing gives a time" in english
    # The Archive Center's, named for where it is, without a link; the calendar's, linked.
    assert "<li>Ad-Hoc Search Committee, on the city&#39;s Archive Center</li>" in english or \
        "<li>Ad-Hoc Search Committee, on the city's Archive Center</li>" in english
    assert re.search(r'<li><a href="[^"]+-9002"[^>]*>Ad-Hoc Search Committee<.*?</a>, on the city calendar</li>', english)
    checks.test_internal_links_resolve(built, sorted(built.rglob("*.html")))
