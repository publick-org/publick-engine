"""A meeting's newest change under an upcoming meeting's date and on its row in a list, and its full history under
"About this page" (site/templates/latest_change.html, pipeline/changes.py)."""
import copy
import json
import re
import shutil
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from pipeline import build_site, changes

REVISED = {"at": "2026-12-05T09:00:00-05:00", "field": "agenda", "old": "a" * 64, "new": "b" * 64}
CANCELLED = {"at": "2026-12-06T09:00:00-05:00", "field": "status", "old": "scheduled", "new": "cancelled"}
NOW = datetime(2026, 12, 7, 7, 0, tzinfo=ZoneInfo("America/New_York"))


def test_latest_is_the_newest_change_said_in_a_few_words():
    assert changes.latest([REVISED]) == {**REVISED, "day": "2026-12-05"}
    moved = {"at": "2026-12-06T08:00:00-05:00", "field": "date", "old": "2026-12-08", "new": "2026-12-10"}
    assert changes.latest([REVISED, moved])["field"] == "date"
    # In the order recorded or not, the newest wins.
    assert changes.latest([moved, REVISED])["field"] == "date"
    # The newest a cancellation, which the page's flag says: nothing, not the older revised agenda.
    assert changes.latest([REVISED, CANCELLED]) is None
    assert changes.latest([{**REVISED, "field": "title"}]) is None
    assert changes.latest([{**moved, "new": None}]) is None
    assert changes.latest([]) is None and changes.latest(None) is None
    # Changes one fetch found share their time: the one recorded last is the newest.
    postponed = {**CANCELLED, "at": moved["at"], "new": "postponed"}
    assert changes.latest([moved, postponed]) is None
    # Of changes found together, a status is said first, then a move, before the revised agenda a move brings.
    assert changes.latest([postponed, moved]) is None
    assert changes.latest([moved, {**REVISED, "at": moved["at"]}])["field"] == "date"
    assert changes.latest([{**REVISED, "at": moved["at"]}, moved])["field"] == "date"
    # A place changed to none isn't said.
    assert changes.latest([{**REVISED, "field": "address", "new": None}]) is None


@pytest.fixture(scope="module")
def built(tmp_path_factory, data_dir, config):
    """The test town a week before Gloucester's City Council of 2026-12-08, whose agenda was revised Dec 5, with a
    meeting to come that has no changes, one whose agenda was revised and then cancelled, and a held one whose
    agenda was revised; in English and Spanish."""
    base = tmp_path_factory.mktemp("changes")
    data = base / "data"
    shutil.copytree(data_dir, data)
    store_path = data / "meetings" / "meetings.json"
    store = json.loads(store_path.read_text())
    model = next(m for m in store.values() if m["slug"] == "2026-10-05-city-council-ordinances-and-administration-committee")
    added = {}
    for n, (date, body, history) in enumerate((("2026-12-08", "City Council", [REVISED]),
                                               ("2026-12-09", "Planning Board", []),
                                               ("2026-12-10", "Board of Health", [REVISED, CANCELLED]),
                                               ("2026-12-02", "Conservation Commission", [REVISED]))):
        meeting = copy.deepcopy(model)
        meeting.update({"id": f"8{n}", "date": date, "body": body, "slug": f"{date}-{build_site.slugify(body)}",
                        "title": f"{body} Meeting", "history": history,
                        "status": "cancelled" if CANCELLED in history else "scheduled",
                        "source_url": f"https://www.gloucester-ma.gov/Calendar.aspx?EID=8{n}"})
        store[meeting["id"]] = meeting
        added[(date, body)] = meeting["slug"]
    store_path.write_text(json.dumps(store))
    town = copy.deepcopy(config)
    town["site"]["languages"] = ["en", "es"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        build_site.build("gloucester", base / "site", data_dir=data, now=NOW)

    def page(date=None, body=None, lang="en"):
        root = base / "site" / ("es" if lang == "es" else "")
        return (root / "meetings" / added[(date, body)] / "index.html" if date else root / "index.html").read_text()
    return page


def change_line(page: str) -> str | None:
    found = re.search(r'<p class="change-line">(.*?)</p>', page, re.S)
    return found.group(1).strip() if found else None


def test_the_newest_change_is_under_the_date(built):
    page = built("2026-12-08", "City Council")
    assert change_line(page) == "Agenda revised Dec 5"
    # Directly under the date line, above the Join button and the speak line.
    assert page.index('class="lede"') < page.index('class="change-line"') < page.index('class="actions"')
    assert page.index('class="change-line"') < page.index('class="doc-links"')


def test_the_history_is_under_about_this_page(built):
    page = built("2026-12-08", "City Council")
    assert "Changes since posting" not in page and '<h2 id="changes">' not in page
    about = page[page.index('<h2 id="about">'):]
    assert "Changes since it was posted:" in about and "A revised agenda was posted." in about
    # A meeting with no change shows nothing new.
    plain = built("2026-12-09", "Planning Board")
    assert change_line(plain) is None and "Changes since it was posted:" not in plain


def test_a_cancellation_or_a_held_meeting_shows_no_line(built):
    cancelled = built("2026-12-10", "Board of Health")
    assert change_line(cancelled) is None and "Cancelled" in cancelled
    about = cancelled[cancelled.index('<h2 id="about">'):]
    assert about.index("Marked cancelled on the city calendar.") < about.index("A revised agenda was posted.")
    held = built("2026-12-02", "Conservation Commission")
    assert change_line(held) is None and "A revised agenda was posted." in held


def test_the_homepage_row_says_the_agenda_was_revised(built):
    home = built()
    row = home[home.index('href="/meetings/2026-12-08-city-council/"'):]
    row = row[:row.index("</li>")]
    assert '<span class="change-note">Agenda revised Dec 5</span>' in row and "Agenda posted" not in row
    other = home[home.index('href="/meetings/2026-12-09-planning-board/"'):]
    assert "Agenda posted" in other[:other.index("</li>")]


def test_spanish(built):
    page = built("2026-12-08", "City Council", "es")
    assert change_line(page) == "Agenda revisada el 5 dic"
    assert "Cambios desde que se publicó:" in page
