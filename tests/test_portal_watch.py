"""pipeline/portal_watch.py: which archive-only towns have a notice filed, amended or cancelled on the portal."""
import json
from datetime import date, datetime

import pytest

from pipeline import opengov, portal_watch
from pipeline.http import FetchError
from tests.fakes import FakeResponse

TODAY = date(2026, 12, 18)
TOWNS = {"format": "publick-archive-towns", "version": 1, "state": "ri", "towns": [
    {"geoid": "4400100000", "slug": "foster-ri", "name": "Foster"},
    {"geoid": "4400200000", "slug": "north-foster-ri", "name": "North Foster"},
    {"geoid": "4400300000", "slug": "glocester-ri", "name": "Glocester"},
]}


def feed(items) -> str:
    """An upcoming feed: (id, body, date, filed) items, filed as the portal writes it."""
    entries = "".join(
        f"<item><link>{opengov.BASE}/OpenMeetingsPublic/MeetingInformation?MeetingID={i}</link>"
        f"<title>{body} - 12/21/2026 06:00 PM</title><description>Town Hall &lt;br/&gt; Filed on: {filed}"
        f"</description><pubDate>{day} 18:00:00 -0500</pubDate></item>" for i, body, day, filed in items)
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Feed</title>{entries}</channel></rss>'


class Portal:
    def __init__(self, text: str):
        self.text, self.urls = text, []

    def get(self, url):
        self.urls.append(url)
        return FakeResponse(self.text.encode())


FIRST = [(1, "Foster Town Council", "Mon, 21 Dec 2026", "Dec 10 2026, 03:54PM"),
         (2, "North Foster Planning Board", "Tue, 22 Dec 2026", "Dec 11 2026, 09:00AM"),
         (3, "Glocester Zoning Board", "Wed, 23 Dec 2026", "Dec 12 2026, 10:00AM"),
         (4, "Fosterville Library Board", "Wed, 23 Dec 2026", "Dec 12 2026, 10:00AM"),
         (5, "Scituate Town Council", "Wed, 23 Dec 2026", "Dec 12 2026, 10:00AM")]


def test_a_first_run_records_the_feed_and_names_no_town():
    portal = Portal(feed(FIRST))
    found = portal_watch.watch("RI", TOWNS, None, portal, TODAY)
    assert found["changed"] == [] and found["portal"] is True and found["format"] == "publick-portal-watch"
    # One request, the statewide upcoming feed.
    assert portal.urls == [opengov.feed_url("upcoming", "")]
    # Each body is the town whose name it begins with as a word, the longest: "North Foster ..." isn't Foster's,
    # "Fosterville ..." is no town's, and a town that isn't listed isn't kept.
    assert found["snapshot"]["towns"] == {
        "4400100000": {"1": ["2026-12-21", "2026-12-10T15:54"]},
        "4400200000": {"2": ["2026-12-22", "2026-12-11T09:00"]},
        "4400300000": {"3": ["2026-12-23", "2026-12-12T10:00"]}}


def test_a_new_amended_moved_or_cancelled_notice_changes_its_town():
    last = portal_watch.watch("ri", TOWNS, None, Portal(feed(FIRST)), TODAY)
    same = portal_watch.watch("ri", TOWNS, last, Portal(feed(FIRST)), TODAY)
    assert same["changed"] == []
    # An amended agenda (filed again), and a new meeting.
    later = [(1, "Foster Town Council", "Mon, 21 Dec 2026", "Dec 17 2026, 08:00AM"), *FIRST[1:],
             (6, "Glocester Town Council", "Mon, 04 Jan 2027", "Dec 17 2026, 09:00AM")]
    assert portal_watch.watch("ri", TOWNS, same, Portal(feed(later)), TODAY)["changed"] == ["4400100000", "4400300000"]
    # Moved to another day.
    moved = [FIRST[0], (2, "North Foster Planning Board", "Wed, 30 Dec 2026", "Dec 11 2026, 09:00AM"), *FIRST[2:]]
    assert portal_watch.watch("ri", TOWNS, same, Portal(feed(moved)), TODAY)["changed"] == ["4400200000"]
    # Gone before its date: cancelled. Gone on or after it: held, nothing to read now.
    gone = [FIRST[0], FIRST[1], *FIRST[3:]]
    assert portal_watch.watch("ri", TOWNS, same, Portal(feed(gone)), TODAY)["changed"] == ["4400300000"]
    assert portal_watch.watch("ri", TOWNS, same, Portal(feed(gone)), date(2026, 12, 23))["changed"] == []
    # A town newly listed is only recorded; its snapshot alone, or the whole output, both serve as the last run.
    listed = {**TOWNS, "towns": [*TOWNS["towns"], {"geoid": "4400400000", "slug": "scituate-ri", "name": "Scituate"}]}
    found = portal_watch.watch("ri", listed, same["snapshot"], Portal(feed(FIRST)), TODAY)
    assert found["changed"] == [] and "4400400000" in found["snapshot"]["towns"]


def test_a_snapshot_that_cant_be_used_is_a_first_run():
    last = portal_watch.watch("ri", TOWNS, None, Portal(feed(FIRST)), TODAY)
    for snapshot in (None, [], {"format": "publick-portal-watch"}, {**last["snapshot"], "state": "ma"},
                     {"state": "ri", "towns": "x"}):
        assert portal_watch.watch("ri", TOWNS, snapshot, Portal(feed(FIRST[1:])), TODAY)["changed"] == []


def test_a_state_with_no_portal_asks_nothing():
    portal = Portal(feed(FIRST))
    assert portal_watch.watch("ct", {**TOWNS, "state": "ct"}, None, portal) == {
        "format": "publick-portal-watch", "version": 1, "state": "ct", "portal": False, "changed": []}
    assert portal.urls == []


def test_the_wrong_list_or_a_feed_that_isnt_one_is_an_error():
    with pytest.raises(ValueError):
        portal_watch.watch("ri", {**TOWNS, "format": "x"}, None, Portal(feed(FIRST)), TODAY)
    with pytest.raises(ValueError):
        portal_watch.watch("ri", {**TOWNS, "state": "ma"}, None, Portal(feed(FIRST)), TODAY)
    with pytest.raises(FetchError):
        portal_watch.watch("ri", TOWNS, None, Portal("<html>Maintenance</html>"), TODAY)


def test_the_command(tmp_path, monkeypatch):
    import pipeline.http

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 18, 12, tzinfo=tz)

    # The command reads today from the clock: hold it before the feed's meetings, or they read as held.
    monkeypatch.setattr(portal_watch, "datetime", Clock)
    monkeypatch.setattr(pipeline.http, "vendor_client", lambda *args, **kwargs: Portal(feed(FIRST)))
    (tmp_path / "towns.json").write_text(json.dumps(TOWNS))
    out = tmp_path / "watch.json"
    args = ["ri", "--towns", str(tmp_path / "towns.json"), "--snapshot", str(tmp_path / "missing.json"), "--out", str(out)]
    assert portal_watch.main(args) == 0
    first = json.loads(out.read_text())
    assert first["changed"] == [] and first["snapshot"]["towns"]["4400100000"]
    (tmp_path / "last.json").write_text(out.read_text())
    monkeypatch.setattr(pipeline.http, "vendor_client", lambda *args, **kwargs: Portal(feed(FIRST[1:])))
    assert portal_watch.main([*args[:4], str(tmp_path / "last.json"), *args[5:]]) == 0
    assert json.loads(out.read_text())["changed"] == ["4400100000"]
    # A feed that can't be read writes nothing.
    out.unlink()
    monkeypatch.setattr(pipeline.http, "vendor_client", lambda *args, **kwargs: Portal("<html/>"))
    assert portal_watch.main(args) == 1 and not out.exists()


def test_a_feed_that_reads_as_an_outage_is_an_error_not_news():
    last = portal_watch.watch("ri", TOWNS, None, Portal(feed(FIRST)), TODAY)
    # Empty, while meetings were still to come; or no item saying when it was filed (the wording changed).
    for text in (feed([]), feed(FIRST).replace("Filed on:", "Posted:")):
        with pytest.raises(FetchError):
            portal_watch.watch("ri", TOWNS, last, Portal(text), TODAY)
    # Empty after meetings all past, or with no last snapshot: nothing to compare, no error.
    assert portal_watch.watch("ri", TOWNS, last, Portal(feed([])), date(2027, 1, 1))["changed"] == []
    assert portal_watch.watch("ri", TOWNS, None, Portal(feed([])), TODAY)["changed"] == []
    # Most of many meetings still to come gone at once: a feed cut short.
    many = [(100 + i, "Foster Town Council", "Mon, 21 Dec 2026", "Dec 10 2026, 03:54PM") for i in range(30)]
    last = portal_watch.watch("ri", TOWNS, None, Portal(feed(many)), TODAY)
    with pytest.raises(FetchError, match="outage"):
        portal_watch.watch("ri", TOWNS, last, Portal(feed(many[:10])), TODAY)
    assert portal_watch.watch("ri", TOWNS, last, Portal(feed(many[:20])), TODAY)["changed"] == ["4400100000"]


def test_towns_of_one_name_both_have_its_bodies():
    namesakes = {**TOWNS, "towns": [{"geoid": "1", "name": "Foster"}, {"geoid": "2", "name": "foster"},
                                     {"geoid": "3", "name": "North Foster"}]}
    found = portal_watch.watch("ri", namesakes, None, Portal(feed(FIRST)), TODAY)["snapshot"]["towns"]
    assert found == {"1": {"1": ["2026-12-21", "2026-12-10T15:54"]}, "2": {"1": ["2026-12-21", "2026-12-10T15:54"]},
                     "3": {"2": ["2026-12-22", "2026-12-11T09:00"]}}
