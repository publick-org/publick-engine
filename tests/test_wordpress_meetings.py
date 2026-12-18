"""A city's meetings from its WordPress calendar (The Events Calendar, pipeline/tribe.py) and their agendas and
minutes from its document library (pipeline/wpdocs.py), read by pipeline/fetch_wordpress_meetings.py. Run offline
against Brockton's REST API as it answered in November 2026, trimmed to a few events and documents
(tests/fixtures/wordpress/): the events' notices, images and tags, and the long documents' text past its first
pages, are left out, and the residents named in a License Commission's minutes are replaced."""

import copy
import json
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse, convert_with_another_fpdf2
from test_wordfile import docx, p

from pipeline import fetch_wordpress_meetings as fetch
from pipeline import htmlfile, meeting_reader, meeting_sources, pdftext, proudcity, revize, tribe, wpdocs
from pipeline.config import load_config
from pipeline.http import BrowserCheck, FetchError

SAVED = FIXTURES / "wordpress"
SITE = "https://brockton.gov"
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=TZ)
SETTINGS = {
    "site_url": SITE, "source_name": "City of Brockton", "since": "2026-07-01",
    "categories": {"City Council": "City Council", "Finance Committee": "City Council Finance Committee",
                   "Planning": "Planning Board", "Conservation Commission": "Conservation Commission",
                   "School Committee": "School Committee", "Library": "Library Board of Trustees",
                   "License Commission": "License Commission", "Brockton Housing Authority": "Brockton Housing Authority",
                   "Council on Aging": "Council on Aging", "Board of Health": "Board of Health",
                   "Public Safety": "City Council Public Safety Committee", "Women's Issues": "Women's Commission",
                   "Redevelopment Authority": "Brockton Redevelopment Authority"},
    "exclude_categories": ["Community Event", "Police"],
    "exclude_pattern": "School Council|Plymouth Norfolk",
    "bodies": {"School Policy Subcommittee": "School Committee Policy Subcommittee",
               "BHS School Building Committee": "BHS School Building Committee"},
    "documents": {"agenda_category": "Meeting Agendas", "minutes_category": "Meeting Minutes"},
}


def saved(name: str):
    return json.loads((SAVED / f"{name}.json").read_text())


def fields(items: list[dict], query: dict) -> list[dict]:
    wanted = query.get("_fields", [""])[0]
    return [{k: v for k, v in i.items() if k in wanted.split(",")} for i in items] if wanted else items


class FakeSite:
    """Brockton's site: The Events Calendar's listing of the saved events (at most 50 a page, `per_page` to test
    paging), the document library (its categories, its documents changed after a time or by id, the most recently
    changed first, and their files' addresses), and the files themselves. `refuse` answers addresses containing one
    of its strings with an HTTP 403."""

    def __init__(self, events=None, documents=None, per_page: int = 50, refuse: tuple = ()):
        self.events = saved("events") if events is None else events
        self.documents = saved("documents") if documents is None else documents
        self.per_page, self.refuse = per_page, refuse
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.urls, self.request_count = [], 0

    def page_of(self, items: list, query: dict, size: int, tec: bool) -> FakeResponse:
        n = int(query.get("page", ["1"])[0])
        pages = -(-len(items) // size)
        if n > max(pages, 1):
            raise FetchError("past the last page", 404 if tec else 400)
        chunk = items[(n - 1) * size:n * size]
        if tec:
            return FakeResponse(json.dumps({"events": chunk, "total": len(items), "total_pages": pages}).encode(),
                                {"X-TEC-Total": str(len(items)), "X-TEC-TotalPages": str(pages)})
        return FakeResponse(json.dumps(fields(chunk, query)).encode(), {"X-WP-TotalPages": str(pages)})

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if any(r in url for r in self.refuse):
            raise FetchError(f"{url}: HTTP 403", 403)
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.path == "/wp-json/tribe/events/v1/events":
            start, end = query["start_date"][0], query["end_date"][0]
            found = [e for e in self.events if start <= e["start_date"] <= end]
            return self.page_of(found, query, min(int(query["per_page"][0]), 50, self.per_page), tec=True)
        if parts.path == "/wp-json/wp/v2/document-categories":
            return self.page_of(saved("document_categories"), query, 100, tec=False)
        if parts.path == "/wp-json/wp/v2/public-documents":
            docs = sorted(self.documents, key=lambda d: d["modified"], reverse=True)
            if "include" in query:
                docs = [d for d in docs if str(d["id"]) in query["include"][0].split(",")]
            else:
                terms = {int(t) for t in query["document-categories"][0].split(",")}
                docs = [d for d in docs if d["modified"] > query["modified_after"][0]
                        and terms & set(d["document-categories"])]
            return self.page_of(docs, query, 100, tec=False)
        if parts.path == "/wp-json/wp/v2/media":
            ids = query["include"][0].split(",")
            return self.page_of([m for m in saved("media") if str(m["id"]) in ids], query, 100, tec=False)
        if parts.path.startswith("/wp-content/uploads/"):
            if url.endswith(".docx"):
                return FakeResponse(docx(p("Library Board of Trustees") + p("Minutes of July 14, 2026")))
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def config():
    town = copy.deepcopy(load_config("gloucester"))
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["town"].update(name="Brockton")
    town["wordpress_meetings"] = copy.deepcopy(SETTINGS)
    return town


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def status_of(data_dir):
    return json.loads((data_dir / "meetings" / "wordpress_status.json").read_text())


def event(event_id: int) -> dict:
    return tribe.parse_event(next(e for e in saved("events") if e["id"] == event_id))


def document(post_id: int) -> dict:
    return wpdocs.parse_document(next(d for d in saved("documents") if d["id"] == post_id), {15: "agenda", 17: "minutes"})


# ---- The Events Calendar ------------------------------------------------------------------

def test_an_event_as_the_listing_gives_it():
    found = event(89073)
    assert found == {"id": "89073", "url": "https://brockton.gov/event/planning-board-meeting-92/",
                     "title": "Planning Board Meeting", "date": "2026-09-01", "start_time": "18:00", "end_time": "19:00",
                     "location_name": "Online", "address": "", "remote_url": "https://us02web.zoom.us/j/89542653181",
                     "categories": ["Planning"], "modified": found["modified"]}
    # A place with an address; a link that isn't a Zoom meeting's isn't kept.
    library = event(89174)
    assert library["location_name"] == "Brockton Main Library" and library["address"].startswith("304 Main St")
    other_link = dict(next(e for e in saved("events") if e["id"] == 89159), website="https://www.uwgpc.org/frc")
    assert tribe.parse_event(other_link)["remote_url"] is None
    # A recurring event's occurrence, with no place (an empty list).
    forum = event(10008352)
    assert forum["id"] == "10008352" and forum["location_name"] == "" and forum["categories"] == ["Local"]


def test_an_all_day_event_has_no_time():
    item = dict(next(e for e in saved("events") if e["id"] == 89159), all_day=True,
                start_date="2026-09-14 00:00:00", end_date="2026-09-14 23:59:59")
    assert tribe.parse_event(item)["start_time"] is None and tribe.parse_event(item)["end_time"] is None


@pytest.mark.parametrize("event_id, body, status, special", [
    (89159, "City Council", "scheduled", False),
    (89073, "Planning Board", "scheduled", False),                        # its category's board
    (89087, "School Committee Policy Subcommittee", "scheduled", False),  # bodies, in a board's category
    (89174, "Library Board of Trustees", "cancelled", False),             # "Library Meeting – Canceled"
    (90361, "Brockton Redevelopment Authority", "rescheduled", False),   # "– Rescheduled": moved away, by default
    (90538, "Brockton Housing Authority", "scheduled", True),             # "Special BHA Meeting"
    (90512, "City Council", "scheduled", True),                           # "City Council Special Meeting"
    (88622, "License Commission", "scheduled", True),
])
def test_a_meetings_board_and_status(event_id, body, status, special):
    info = tribe.meeting_info(event(event_id), SETTINGS)
    assert (info["body"], info["status"], info["special"]) == (body, status, special)


@pytest.mark.parametrize("title, status", [
    ("Brockton Redevelopment Authority Meeting – Rescheduled", "scheduled"),   # the event moved: held at its date
    ("Brockton Redevelopment Authority Meeting – Rescheduled to November 20", "rescheduled"),
    ("Brockton Redevelopment Authority Meeting – Rescheduled 11/20/2026", "rescheduled"),
    ("Brockton Redevelopment Authority Meeting – Canceled", "cancelled"),
])
def test_a_city_that_moves_its_events_holds_a_rescheduled_one(title, status):
    settings = {**SETTINGS, "rescheduled": "held"}
    assert tribe.meeting_info({**event(90361), "title": title}, settings)["status"] == status
    # By default, a meeting rescheduled is moved away, whatever the title says.
    if "Rescheduled" in title:
        assert tribe.meeting_info({**event(90361), "title": title}, SETTINGS)["status"] == "rescheduled"


def test_the_first_listed_category_in_the_configs_order_gives_the_board():
    both = {**event(89159), "categories": ["Public Safety", "City Council"]}
    assert tribe.meeting_info(both, SETTINGS)["body"] == "City Council"
    assert tribe.meeting_info({**both, "categories": ["City Council", "Public Safety"]}, SETTINGS)["body"] == "City Council"


@pytest.mark.parametrize("event_id", [
    10008352,   # "Local": a category not listed
    89183,      # no category
    89467,      # "Public Hearing", "Police", "Public Safety": Police is in exclude_categories
    89392,      # Board of Health's category, but exclude_pattern leaves it out ("Plymouth Norfolk 5 Meeting")
])
def test_events_that_arent_a_listed_boards_meeting(event_id):
    assert tribe.meeting_info(event(event_id), SETTINGS) is None


def test_a_community_event_filed_under_a_boards_category_too_isnt_its_meeting():
    found = next(e for e in saved("events") if [c["name"] for c in e["categories"]][:2] == ["Community Event", "Planning"])
    assert tribe.meeting_info(tribe.parse_event(found), SETTINGS) is None


def test_names_filed_by_category_alone():
    assert tribe.says_board("Finance Committee Meeting", "Finance Committee")
    assert not tribe.says_board("COA Meeting", "Council on Aging")
    assert tribe.meeting_info(event(88888), SETTINGS)["by_category"]
    assert not tribe.meeting_info(event(89087), SETTINGS)["by_category"]


# ---- The document library ----------------------------------------------------------------

def test_the_agenda_and_minutes_categories_by_name():
    assert wpdocs.kinds(saved("document_categories"), SETTINGS["documents"]) == {15: "agenda", 17: "minutes"}
    with pytest.raises(ValueError, match="'Agendas' \\(agenda_category\\)"):
        wpdocs.kinds(saved("document_categories"), {"agenda_category": "Agendas", "minutes_category": "Meeting Minutes"})


def test_a_document_as_the_listing_gives_it():
    found = document(90607)
    assert {k: v for k, v in found.items() if k != "html"} == {
        "id": "90607", "link": "https://brockton.gov/public-documents/2026-11-17-school-committee-meeting-meeting-agenda/",
        "title": "2026-11-17 – School Committee Meeting – Meeting Agenda", "modified": "2026-11-13T17:45:28",
        "kind": "agenda", "event_id": "90605", "date": "2026-11-17", "media_id": "90609"}
    # Posted as text: no file.
    assert document(90656)["media_id"] is None and "Regular Meeting Agenda" in document(90656)["html"]
    # No event linked: the ACF fields empty, or not filled in at all (null).
    assert document(89821)["event_id"] is None and document(89821)["date"] == "2026-09-16"
    assert document(90111)["event_id"] is None and document(90111)["media_id"] is None
    assert document(89545)["kind"] == "minutes"


def test_a_documents_date_is_its_titles_not_a_stale_snapshots():
    """The event was moved from 2026-09-17 to 2026-10-15 after the document was saved; the snapshot kept the old date."""
    found = document(90028)
    assert found["event_id"] == "90026" and found["date"] == "2026-10-15"


@pytest.mark.parametrize("value, expected", [
    ([90659], "90659"), (90659, "90659"), ("90659", "90659"), ("", None), (None, None), ([], None),
    ({"id": 7}, "7"), (False, None), ("abc", None),
])
def test_one_id_of_an_acf_relationship(value, expected):
    assert wpdocs.one_id(value) == expected


def test_a_documents_board_from_its_title():
    assert wpdocs.board_of("2026-09-16 – Women’s Commission Meeting – Meeting Minutes", SETTINGS) == "Women's Commission"
    assert wpdocs.board_of("2026-08-04 – Special License Commission Meeting – Meeting Minutes", SETTINGS) == "License Commission"
    assert wpdocs.board_of("2026-09-03 – School Policy Subcommittee Meeting – Meeting Agenda", SETTINGS) == \
        "School Committee Policy Subcommittee"
    assert wpdocs.board_of("2025‐03‐10 – Election Results", SETTINGS) is None


def test_a_document_posted_as_text_is_saved_as_a_pdf_of_its_text():
    html = document(90656)["html"]
    pdf = htmlfile.to_pdf(html)
    text = pdftext.plain_text(pdf)
    assert "BROCKTON WOMEN'S COMMISSION" in text and "Event Planning Subcommittee Charter Vote" in text
    assert htmlfile.to_pdf(html) == pdf
    # A table's cells, one to a line.
    assert "Conservation Commission" in htmlfile.paragraphs(document(90585)["html"])


def test_proudcity_reads_its_agenda_text_through_the_shared_module():
    assert proudcity.htmlfile is htmlfile


# ---- A run --------------------------------------------------------------------------------

def run(config, tmp_path, site=None, now=NOW):
    site = site or FakeSite()
    status = fetch.run(config, site, tmp_path, now=now)
    return status, load(tmp_path), site


def test_the_first_run_records_each_boards_meetings_and_their_documents(config, tmp_path):
    status, store, site = run(config, tmp_path, FakeSite(per_page=10))
    council = store["wordpress-89159"]
    assert {k: council[k] for k in ("source", "date", "start_time", "body", "title", "location_name", "address",
                                    "documents_url", "status", "source_name")} == {
        "source": "wordpress", "date": "2026-09-14", "start_time": "19:00", "body": "City Council",
        "title": "City Council Meeting", "location_name": "Brockton City Hall", "address": "",
        "documents_url": "https://brockton.gov/event/city-council-meeting-170/", "status": "scheduled",
        "source_name": "City of Brockton"}
    assert store["wordpress-89174"]["status"] == "cancelled"
    assert store["wordpress-89073"]["remote_url"] == "https://us02web.zoom.us/j/89542653181"
    assert not any(k in store for k in ("wordpress-10008352", "wordpress-89183", "wordpress-89467", "wordpress-89392"))
    assert status["meetings_created"] == status["meetings_listed"] == len(store)
    # The calendar's events from `since` to 90 days ahead, 92 days at a time, 10 a page here: each stretch read to
    # the count its first page gives (the first has 13 events, the others fewer than 10).
    events = [u for u in site.urls if "/tribe/events/v1/events" in u]
    assert [(parse_qs(urlsplit(u).query)["start_date"][0][:10], parse_qs(urlsplit(u).query)["end_date"][0][:10],
             parse_qs(urlsplit(u).query).get("page", ["1"])[0]) for u in events] == [
        ("2026-07-01", "2026-09-30", "1"), ("2026-07-01", "2026-09-30", "2"),
        ("2026-10-01", "2026-12-31", "1"), ("2027-01-01", "2027-02-15", "1")]
    # The events exclude_categories leaves out aren't counted under their other categories.
    assert status["unlisted_categories"] == {"Local": 1}
    assert status["filed_by_category"]["COA Meeting"] == "Council on Aging"

    # Documents joined by the event they link: the file where there is one, else the text as a PDF.
    agenda = store["wordpress-90605"]["agendas"][0]
    assert agenda["source_url"] == "https://brockton.gov/wp-content/uploads/2026/11/School_Agenda_111726.pdf"
    assert agenda["original_filename"] == "School_Agenda_111726.pdf" and "converted_from" not in agenda
    assert agenda["post_id"] == "90607" and agenda["joined"] == "event"
    text = store["wordpress-90654"]["agendas"][0]
    assert text["converted_from"] == "html" and text["source_url"].endswith("/2026-11-18-womens-commission-meeting-meeting-agenda/")
    assert text["has_text"]
    # A post filed as text that has a file too: the file.
    assert store["wordpress-90583"]["agendas"][0]["source_url"].endswith("/Conservation_Agenda_111826.pdf")
    # The event moved after the document was saved: joined by the event, not the snapshot's date.
    assert store["wordpress-90026"]["agendas"][0]["post_id"] == "90028"
    assert store["wordpress-89159"]["minutes"][0]["converted_from"] == "html"
    assert store["wordpress-88283"]["minutes"][0]["source_url"].endswith("/Library_Minutes_071426.pdf")

    # No event linked: joined by the title's date and board when one meeting is that board's that day.
    assert store["wordpress-88622"]["minutes"][0]["post_id"] == "89545"
    assert store["wordpress-88622"]["minutes"][0]["joined"] == "title"
    # Two posts of one agenda, one linking the event: that one's kept, the other stands aside.
    assert [d["post_id"] for d in store["wordpress-90109"]["agendas"]] == ["90113"]
    # Not joined: an event exclude_pattern leaves out, and minutes of a meeting the calendar doesn't have.
    assert status["unmatched"] == {
        "90661": {"title": "2026-11-19 – Plymouth Norfolk 5 Meeting – Meeting Agenda",
                  "link": "https://brockton.gov/public-documents/2026-11-19-plymouth-norfolk-5-meeting-meeting-agenda/",
                  "kind": "agenda", "date": "2026-11-19", "event_id": "90659", "why": "no meeting", "listed_on": "2026-11-17"},
        "89821": {"title": "2026-09-16 – Women’s Commission Meeting – Meeting Minutes",
                  "link": "https://brockton.gov/public-documents/2026-09-16-womens-commission-meeting-meeting-minutes/",
                  "kind": "minutes", "date": "2026-09-16", "event_id": None, "why": "no meeting", "listed_on": "2026-11-17"}}
    assert status["documents_listed"] == 11 and status["documents_without_event"] == 3
    assert status["documents_added"] == 8 and status["errors"] == [] and status["to_read"] == {}
    # The documents listed from 90 days before `since`; the files' addresses in one request.
    listing = next(u for u in site.urls if "/wp/v2/public-documents?" in u)
    assert "modified_after=2026-04-02T00%3A00%3A00" in listing and "document-categories=15%2C17" in listing
    assert sum("/wp/v2/media" in u for u in site.urls) == 1
    # Four pages of events, the categories, the documents, their files' addresses, and three files.
    assert status["requests"] == site.request_count == 4 + 1 + 1 + 1 + 3 and status["documents_error"] is None


def test_the_next_run_reads_only_what_changed(config, tmp_path):
    run(config, tmp_path)
    status, store, site = run(config, tmp_path, now=NOW.replace(day=18))
    # The events from recheck_days (60) ago; the documents changed since the last listing, less two days.
    events = next(u for u in site.urls if "/tribe/events/v1/events" in u)
    assert "start_date=2026-09-19" in events
    listing = next(u for u in site.urls if "/wp/v2/public-documents?" in u)
    assert "modified_after=2026-11-15T12%3A00%3A00" in listing
    # Those listed again are saved already: nothing downloaded.
    assert status["documents_added"] == status["documents_changed"] == 0
    assert not any("/wp-content/" in u or "/wp/v2/media" in u for u in site.urls)
    assert status["meetings_created"] == 0


def test_a_document_changed_is_saved_as_a_new_version_only_when_its_content_did(config, tmp_path):
    run(config, tmp_path)
    docs = saved("documents")
    changed = next(d for d in docs if d["id"] == 90656)
    changed["modified"] = "2026-11-17T15:00:00"
    changed["content"]["rendered"] += "<p>10. Adjournment (amended)</p>"
    same = next(d for d in docs if d["id"] == 90622)
    same["modified"] = "2026-11-17T15:00:00"   # edited, its text not
    status, store, _ = run(config, tmp_path, FakeSite(documents=docs), now=NOW.replace(hour=18))
    women = store["wordpress-90654"]
    assert len(women["agendas"]) == 2 and women["history"][-1]["field"] == "agenda"
    assert women["agendas"][-1]["post_modified"] == "2026-11-17T15:00:00"
    council = store["wordpress-89159"]
    assert len(council["minutes"]) == 1 and council["minutes"][0]["post_modified"] == "2026-11-17T15:00:00"
    assert status["documents_changed"] == 1 and status["documents_added"] == 0


def test_a_document_converted_again_with_the_same_text_isnt_a_new_version(config, tmp_path, monkeypatch):
    """A new fpdf2 writes a post's text as other bytes: the same text is the same document."""
    run(config, tmp_path)
    convert_with_another_fpdf2(monkeypatch)
    docs = saved("documents")
    changed = next(d for d in docs if d["id"] == 90656)
    changed["modified"] = "2026-11-17T15:00:00"
    changed["content"]["rendered"] += "<p>10. Adjournment (amended)</p>"
    same = next(d for d in docs if d["id"] == 90622)
    same["modified"] = "2026-11-17T15:00:00"
    status, store, _ = run(config, tmp_path, FakeSite(documents=docs), now=NOW.replace(hour=18))
    council = store["wordpress-89159"]
    assert len(council["minutes"]) == 1 and council["minutes"][0]["post_modified"] == "2026-11-17T15:00:00"
    assert "minutes" not in [h["field"] for h in council.get("history", [])]
    assert len(store["wordpress-90654"]["agendas"]) == 2
    assert status["documents_changed"] == 1 and status["documents_added"] == 0


def test_documents_past_the_runs_limit_wait_for_the_next(config, tmp_path):
    config["wordpress_meetings"]["max_documents_per_run"] = 3
    status, store, _ = run(config, tmp_path)
    assert status["documents_added"] == 3 and len(status["to_read"]) == 6 and status["documents_waiting"] == 6
    # The newest meetings first.
    assert {m["date"] for m in store.values() if m.get("agendas")} >= {"2026-11-18"}
    status, store, site = run(config, tmp_path, now=NOW.replace(hour=18))
    # Read again by id, though not changed since.
    assert any("include=" in u and "/public-documents" in u for u in site.urls)
    assert status["documents_added"] == 3 and len(status["to_read"]) == 2
    status, store, _ = run(config, tmp_path, now=NOW.replace(hour=20))
    assert status["to_read"] == {} and status["documents_waiting"] == 0
    # The two posts of one agenda: the one linking the event, alone.
    assert [d["post_id"] for d in store["wordpress-90109"]["agendas"]] == ["90113"]


def test_a_document_is_joined_once_its_meeting_is_recorded(config, tmp_path):
    run(config, tmp_path)
    status, _, site = run(config, tmp_path, now=NOW.replace(day=24))
    assert "90661" in status["unmatched"] and not any("/public-documents?include=" in u for u in site.urls)
    # Plymouth Norfolk 5's meetings taken in: its agenda, no longer in the listing of what changed, is read again
    # by id and joined.
    settings = config["wordpress_meetings"]
    settings["exclude_pattern"] = "School Council"
    settings["bodies"]["Plymouth Norfolk 5"] = "Plymouth Norfolk 5 Board"
    status, store, site = run(config, tmp_path, now=NOW.replace(day=25))
    assert store["wordpress-90659"]["body"] == "Plymouth Norfolk 5 Board"
    assert store["wordpress-90659"]["agendas"][0]["post_id"] == "90661"
    assert "90661" not in status["unmatched"] and "89821" in status["unmatched"]
    # Only it: the minutes of a Women's Commission meeting the calendar doesn't have wait without being asked for.
    assert any(u.endswith("&include=90661&_fields=id%2Clink%2Ctitle%2Cmodified%2Cdocument-categories%2Cacf%2Ccontent")
               for u in site.urls)


def test_documents_that_link_no_event_are_counted(config, tmp_path):
    """A change in the site's fields leaves every document without its event: counted, and joined by title where
    a title names one meeting."""
    docs = saved("documents")
    for d in docs:
        d["acf"] = {"file-public-document": "", "event-public-document": ""}
    status, store, _ = run(config, tmp_path, FakeSite(documents=docs))
    assert status["documents_without_event"] == status["documents_listed"] == 11
    assert store["wordpress-89159"]["minutes"][0]["joined"] == "title"


def test_an_upcoming_meeting_the_calendar_drops_is_no_longer_listed(config, tmp_path):
    run(config, tmp_path)
    events = [e for e in saved("events") if e["id"] != 90654]
    _, store, _ = run(config, tmp_path, FakeSite(events=events), now=NOW.replace(hour=18))
    assert store["wordpress-90654"]["listed"] is False
    assert store["wordpress-90605"]["listed"] is True


def test_a_calendar_that_answers_empty_takes_no_meeting_off(config, tmp_path):
    """An empty listing (maintenance, a changed query) isn't every meeting called off: they stay listed, and the step
    fails until the calendar lists meetings again."""
    run(config, tmp_path)
    status, store, _ = run(config, tmp_path, FakeSite(events=[]), now=NOW.replace(hour=18))
    assert store["wordpress-90654"]["listed"] is True and store["wordpress-90605"]["listed"] is True
    assert status["short_listings"][SITE]["listed"] == 0
    _, store, _ = run(config, tmp_path, FakeSite(events=[e for e in saved("events") if e["id"] != 90654]),
                      now=NOW.replace(hour=19))
    assert store["wordpress-90654"]["listed"] is False and store["wordpress-90605"]["listed"] is True


def test_a_calendar_that_answers_without_the_meetings_ahead_takes_none_off(config, tmp_path):
    """A listing that still has past events but none ahead (a changed query) would take every upcoming meeting off:
    they stay listed, and the step fails."""
    _, store, _ = run(config, tmp_path)
    ahead = [i for i, m in store.items() if m["date"] >= NOW.date().isoformat()]
    past = [e for e in saved("events") if e["start_date"][:10] < NOW.date().isoformat()]
    status, store, _ = run(config, tmp_path, FakeSite(events=past), now=NOW.replace(hour=18))
    assert len(ahead) > 2 and all(store[i]["listed"] for i in ahead)
    assert status["short_listings"][SITE]["taking_off"] == len(ahead)


def test_minutes_false_leaves_minutes_out(config, tmp_path):
    config["wordpress_meetings"]["minutes"] = False
    _, store, _ = run(config, tmp_path)
    assert not any(m.get("minutes") for m in store.values()) and store["wordpress-90605"]["agendas"]


def test_without_a_documents_table_only_the_calendar_is_read(config, tmp_path):
    del config["wordpress_meetings"]["documents"]
    status, store, site = run(config, tmp_path)
    assert all("/tribe/events/v1/events" in u for u in site.urls) and status["documents_listed"] == 0
    assert store["wordpress-89159"]["body"] == "City Council"


def test_a_failed_download_is_tried_on_the_next_runs(config, tmp_path):
    class Failing(FakeSite):
        def get(self, url):
            if url.endswith("School_Agenda_111726.pdf"):
                raise FetchError(f"{url}: HTTP 500", 500)
            return super().get(url)
    status, _, _ = run(config, tmp_path, Failing())
    assert status["to_read"] == {"90607": {"tries": 1}} and "School_Agenda_111726.pdf: HTTP 500" in status["errors"][0]
    status, store, _ = run(config, tmp_path, now=NOW.replace(hour=18))
    assert status["to_read"] == {} and store["wordpress-90605"]["agendas"]


@pytest.mark.parametrize("refused", ["/wp-json/wp/v2/public-documents", "School_Agenda_111726.pdf",
                                     "/wp-json/tribe/events/v1/events"])
def test_a_refusal_stops_the_run(config, tmp_path, refused):
    with pytest.raises(FetchError, match="HTTP 403"):
        fetch.run(config, FakeSite(refuse=(refused,)), tmp_path, now=NOW)


def test_a_refused_file_stops_the_run_but_keeps_the_meetings_listed(config, tmp_path):
    with pytest.raises(FetchError, match="HTTP 403"):
        fetch.run(config, FakeSite(refuse=("School_Agenda_111726.pdf",)), tmp_path, now=NOW)
    assert load(tmp_path)["wordpress-89159"]["body"] == "City Council"
    assert not (tmp_path / "meetings" / "wordpress_status.json").exists()


def test_a_failing_documents_tries_are_kept_when_it_is_listed_again(config, tmp_path):
    class Failing(FakeSite):
        def get(self, url):
            if url.endswith("School_Agenda_111726.pdf"):
                raise FetchError(f"{url}: HTTP 404", 404)
            return super().get(url)
    docs = saved("documents")
    status, _, _ = run(config, tmp_path, Failing(documents=docs))
    assert status["to_read"] == {"90607": {"tries": 1}}
    # Edited the next day: listed again, and its count goes on, so it's given up after the third run.
    next(d for d in docs if d["id"] == 90607)["modified"] = "2026-11-18T09:00:00"
    status, _, _ = run(config, tmp_path, Failing(documents=docs), now=NOW.replace(day=18))
    assert status["to_read"] == {"90607": {"tries": 2}}
    status, _, _ = run(config, tmp_path, Failing(documents=docs), now=NOW.replace(day=19))
    assert status["to_read"] == {}
    # Given up on, the file is kept as one that failed on every try, for the run record.
    (url,) = status["failed_files"]
    assert url.endswith("School_Agenda_111726.pdf") and list(revize.given_up_files(status["failed_files"])) == [url]


def test_main_reports_and_stops(config, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(meeting_reader, "load_config", lambda town: config)
    monkeypatch.setattr(fetch, "run", lambda *a, **k: {
        "documents_listed": 10, "documents_without_event": 9, "new_unlisted_categories": ["Local"],
        "errors": ["one", "HTTP 500"], "documents_error": "HTTP 500", "to_read": {}, "unmatched": {}})
    monkeypatch.setattr("sys.argv", ["fetch", "--town", "brockton", "--data", str(tmp_path)])
    assert fetch.main() == 0
    out = capsys.readouterr().out
    assert "::warning::9 of the 10 documents listed link no event" in out
    assert "::warning::An event category not in [wordpress_meetings.categories]: 'Local'" in out
    warnings = [line for line in out.splitlines() if line.startswith("::warning::")]
    assert any(w.startswith("::warning::The document library wasn't read this run") for w in warnings)
    assert sum("HTTP 500" in w for w in warnings) == 1

    def blocked(*a, **k):
        raise BrowserCheck(f"{SITE}/wp-json/: answered with a browser check", 403)
    monkeypatch.setattr(fetch, "run", blocked)
    assert fetch.main() == 1
    assert "::error::" in (out := capsys.readouterr().out) and "doesn't work around" in out


def test_stretches_of_the_calendar():
    assert fetch.stretches("2026-07-01", "2026-07-01") == [("2026-07-01", "2026-07-01")]
    assert fetch.stretches("2026-07-01", "2026-12-31", days=92) == [("2026-07-01", "2026-09-30"),
                                                                     ("2026-10-01", "2026-12-31")]
    assert len(fetch.stretches("2020-01-01", "2027-02-15")) == 29


def test_a_first_run_from_long_ago_reads_a_stretch_at_a_time(config, tmp_path, monkeypatch):
    """The page limit is a stretch's: a calendar of more events from `since` on than one listing may read
    (three pages of 10 here, against a limit of 2) is read whole, and an event over two stretches is one."""
    monkeypatch.setattr(fetch, "EVENT_PAGES", 2)
    events = saved("events")
    over = dict(next(e for e in events if e["id"] == 89159), id=1, end_date="2026-10-02 20:00:00")
    over["start_date"] = "2026-09-30 19:00:00"
    status, store, _ = run(config, tmp_path, FakeSite(events=events + [over], per_page=10))
    assert status["events_listed"] == 28 and "wordpress-1" in store
    # A stretch over the limit is still an error, not a part of the calendar.
    monkeypatch.setattr(fetch, "EVENT_PAGES", 1)
    with pytest.raises(FetchError, match="more than the 1 read"):
        fetch.run(config, FakeSite(per_page=10), tmp_path / "again", now=NOW)


def test_an_event_made_all_day_loses_its_time(config, tmp_path):
    run(config, tmp_path)
    events = saved("events")
    school = next(e for e in events if e["id"] == 90605)
    assert load(tmp_path)["wordpress-90605"]["start_time"] == "19:00"
    school.update(all_day=True, start_date="2026-11-17 00:00:00", end_date="2026-11-17 23:59:59")
    _, store, _ = run(config, tmp_path, FakeSite(events=events), now=NOW.replace(day=18))
    assert store["wordpress-90605"]["start_time"] is None and store["wordpress-90605"]["end_time"] is None
    assert {"field": "start_time", "old": "19:00", "new": None} in [
        {k: h[k] for k in ("field", "old", "new")} for h in store["wordpress-90605"]["history"]]


def test_a_document_two_meetings_could_be_is_not_asked_for_again(config, tmp_path):
    """Two of a board's meetings that day: a document its title dates there is joined to neither, and isn't read
    again on each run while that's so."""
    store = {"a": {"id": "a", "source": "wordpress", "body": "School Committee", "date": "2026-10-20"},
             "b": {"id": "b", "source": "wordpress", "body": "School Committee", "date": "2026-10-20"}}
    entry = {"title": "2026-10-20 – School Committee Meeting – Meeting Agenda", "date": "2026-10-20", "event_id": None}
    assert not fetch.resolvable(entry, store, fetch.by_day(store), SETTINGS)
    del store["b"]
    assert fetch.resolvable(entry, store, fetch.by_day(store), SETTINGS)


def test_a_documents_half_that_fails_says_so(config, tmp_path):
    class Down(FakeSite):
        def get(self, url):
            if "/wp/v2/public-documents" in url:
                raise FetchError(f"{url}: HTTP 500", 500)
            return super().get(url)
    status, store, _ = run(config, tmp_path, Down())
    assert "HTTP 500" in status["documents_error"] and status["documents_listed"] == 0
    assert status["documents_listed_at"] is None and store["wordpress-89159"]["body"] == "City Council"


def test_a_browser_check_stops_the_run():
    with pytest.raises(BrowserCheck):
        fetch.stop_if_refused(BrowserCheck("x", 503))
    fetch.stop_if_refused(FetchError("x", 500))


def test_the_city_website_is_its_calendar():
    config = {"wordpress_meetings": {"site_url": SITE, "source_name": "City of Brockton"}}
    assert meeting_sources.city_website(config) == f"{SITE}/events/"
    assert "wordpress" in meeting_sources.CITY


@pytest.mark.parametrize("change, message", [
    ({"categories": {}}, "needs categories"),
    ({"since": "July"}, "since must be a date"),
    ({"site_url": "https://brockton.gov/events/"}, "site_url must be"),
    ({"categories": {"Planning": ""}}, "categories must map"),
    ({"exclude_categories": "Local"}, "exclude_categories must be a list"),
    ({"exclude_pattern": "("}, "isn't a regular expression"),
    ({"days_ahead": 0}, "days_ahead must be a whole number"),
    ({"documents": {"agenda_category": "Meeting Agendas"}}, "needs minutes_category"),
    ({"documents": "Meeting Agendas"}, "must be a table"),
    ({"rescheduled": "yes"}, 'rescheduled must be "moved"'),
])
def test_the_config_is_checked(change, message):
    settings = {**copy.deepcopy(SETTINGS), **change}
    with pytest.raises(SystemExit, match=message):
        tribe.check({"slug": "brockton", "wordpress_meetings": settings})
    tribe.check({"slug": "brockton", "wordpress_meetings": copy.deepcopy(SETTINGS)})


def test_a_document_whose_file_isnt_listed_isnt_a_failed_download(config, tmp_path):
    class Unlisted(FakeSite):
        def get(self, url):
            response = super().get(url)
            if urlsplit(url).path == "/wp-json/wp/v2/media":
                media = [m for m in json.loads(response.content) if m["id"] != 90609]
                return FakeResponse(json.dumps(media).encode(), response.headers)
            return response
    docs = saved("documents")
    for day in (17, 18, 19):
        next(d for d in docs if d["id"] == 90607)["modified"] = f"2026-11-{day}T09:00:00"
        status, _, _ = run(config, tmp_path, Unlisted(documents=docs), now=NOW.replace(day=day))
    # Given up on: kept against its page, as a page's failure, so it doesn't say the site's files stopped downloading.
    assert status["to_read"] == {}
    (url,) = status["failed_files"]
    assert status["failed_files"][url]["file"] is False and revize.given_up_files(status["failed_files"]) == {}
