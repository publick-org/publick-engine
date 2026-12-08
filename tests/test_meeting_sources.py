"""The one list of meeting sources (pipeline/meeting_sources.py), and the places that read it."""

import importlib
import re
from pathlib import Path

from pipeline import absences, build_site, config, listings, meeting_sources, update

PIPELINE = Path(meeting_sources.__file__).parent
DOCS = PIPELINE.parent / "docs" / "configuration.md"


def test_every_meeting_reader_is_in_the_list():
    """A reader module of its own (fetch_<source>_meetings.py) can't be left out of the list, and so out of
    the daily update."""
    modules = {f"pipeline.{p.stem}" for p in PIPELINE.glob("fetch_*_meetings.py")}
    assert modules == {s.module for s in meeting_sources.READERS}
    for source in meeting_sources.READERS:
        module = importlib.import_module(source.module)
        assert callable(module.run) and callable(module.main), source.module
        assert source.module == f"pipeline.fetch_{source.source}_meetings"


def test_each_sources_table_is_checked_and_documented():
    documented = DOCS.read_text()
    for source in meeting_sources.SOURCES:
        assert source.table in config.TABLES
        assert f"`[{source.table}]`" in documented, f"{source.table} isn't in docs/configuration.md's table of tables"
        if source.checker:
            assert callable(importlib.import_module(source.checker).check), source.checker


def test_the_update_runs_one_step_per_reader_in_order():
    steps = [s for s in update.SOURCES if s.table in meeting_sources.TABLES]
    assert [(s.name, s.module, s.table) for s in steps] == [(r.step, r.module, r.table) for r in meeting_sources.READERS]
    assert all(set(s.secrets) == set(update.STORAGE) for s in steps)


def test_the_orders_follow_the_list():
    documents = [s.source for s in meeting_sources.SOURCES if s.documents]
    assert list(absences.SCHOOL_SOURCES) == documents
    assert set(absences.NO_DOCUMENTS) == {"ical", "schedule", "recording"}
    # The board's own sources rank above the city's, and sources that only date a meeting below both.
    order = listings.LISTING_ORDER
    assert list(order[-len(documents):]) == documents
    assert order.index("ical") < order.index("agendacenter") < order.index(documents[0])
    assert listings.DOCUMENT_SOURCES == ("agendacenter", *documents, "archive")


def test_each_source_says_where_it_lists_a_meeting():
    """Each source's own wording, never the city calendar's (a Drive folder's listings once read "on the city
    calendar"), and translated."""
    from pipeline import i18n
    for source in meeting_sources.SOURCES:
        assert source.listing and source.listing != build_site.CALENDAR
        assert build_site.LISTINGS[source.source] == source.listing
        with i18n.use("es"):
            assert i18n._(source.listing) != source.listing, f"{source.listing!r} has no Spanish in site/strings/es.po"


def test_who_posts_the_meetings_in_the_order_they_rank():
    town = {"page_meetings": {"source_name": "Nashua School District", "page_url": "https://nashua.example/board"},
            "schedule_meetings": {"source_name": "Malden Public Schools", "url": "https://malden.example/dates"},
            "opengov_meetings": {"source_name": "Rhode Island Open Meetings", "page_url": "https://opengov.example"}}
    assert meeting_sources.posted_by(town) == [
        {"name": "Nashua School District", "url": "https://nashua.example/board"},
        {"name": "Rhode Island Open Meetings", "url": "https://opengov.example"},
        {"name": "Malden Public Schools", "url": "https://malden.example/dates"}]
    assert [s["name"] for s in meeting_sources.posted_by(town, leave_out=("opengov",))] == [
        "Nashua School District", "Malden Public Schools"]


def test_no_list_of_sources_is_kept_by_hand_outside_the_list():
    """The places that read the list don't keep lists of its sources' tables of their own. A module may
    name a source or two for what only that source does (Rhode Island's portal, a page's own pages)."""
    for module in (absences, build_site, config, listings, update):
        text = Path(module.__file__).read_text()
        named = set(re.findall(r'"(\w+_meetings)"', text)) & set(meeting_sources.TABLES)
        assert len(named) <= 2, f"{module.__name__} names {sorted(named)}: read them from pipeline/meeting_sources.py"


def test_each_source_of_minutes_gives_its_own_note():
    """The past meetings page's note on where the minutes come from is each source's own (minutes_sources): the
    city's readers first, then the other sources with documents; a source that only dates meetings has none."""
    config = {
        "meetings": {"base_url": "https://city.example/", "legistar": {"client": "examplecity", "since": "2026-01-01"},
                     "civicplus": {}},
        "archive": {"index": "Archive.aspx", "minutes_since": "2026-02-01"},
        "diligent_meetings": {"page_url": "https://schools.example/board", "since": "2026-03-01", "source_name": "Schools"},
        "ical_meetings": {"page_url": "https://schools.example/calendar", "source_name": "Schools"},
    }
    notes = meeting_sources.minutes_sources(config)
    assert [(n["url"], n["since"]) for n in notes] == [
        ("https://city.example/Archive.aspx", "2026-02-01"),
        ("https://examplecity.legistar.com/Calendar.aspx", "2026-01-01"),
        ("https://schools.example/board", "2026-03-01")]
    assert notes[2]["listing"] == "school district's meeting portal" and "%(listing)s" in notes[2]["note"]
    assert meeting_sources.minutes_sources({"meetings": {"civicplus": {}}}) == []


def test_every_reader_of_linked_minutes_has_a_note():
    """Each of the city's readers whose minutes are read (fetch_minutes.LINKED), and [archive], says on the past
    meetings page where its minutes come from: a new one needs its entry in CITY_SOURCES."""
    from pipeline.fetch_minutes import LINKED
    assert {s.key for s in meeting_sources.CITY_SOURCES} == {f"meetings.{t}" for t in LINKED.values()} | {"archive"}


def test_a_source_whose_minutes_are_elsewhere_has_no_note():
    """A school table whose board posts its minutes elsewhere (minutes = false) gives no note, as it carries none."""
    table = {"page_url": "https://schools.example/board", "since": "2026-03-01", "source_name": "Schools"}
    assert meeting_sources.minutes_sources({"diligent_meetings": table})
    assert not meeting_sources.minutes_sources({"diligent_meetings": {**table, "minutes": False}})


def test_the_drive_note_names_its_board():
    """The Google Drive source's note names the board its folders are for, or else who posts them."""
    table = {"page_url": "https://schools.example/", "since": "2026-01-01", "source_name": "Lewiston Public Schools"}
    [note] = meeting_sources.minutes_sources({"drive_meetings": {**table, "body": "School Committee"}})
    assert note["name"] == "School Committee" and "%(name)s website" in note["note"]
    assert meeting_sources.minutes_sources({"drive_meetings": table})[0]["name"] == "Lewiston Public Schools"
