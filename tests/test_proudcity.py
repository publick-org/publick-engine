"""A city's meetings from its ProudCity website (pipeline/proudcity.py, pipeline/fetch_proudcity_meetings.py),
and the WordPress REST plumbing it reads them through (pipeline/wordpress.py). Run offline against Holyoke's
REST listing and meeting pages, saved in November 2026 and trimmed to each page's main content
(tests/fixtures/proudcity/)."""

import copy
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse, convert_with_another_fpdf2
from test_wordfile import docx, p

from pipeline import build_site, fetch_proudcity_meetings, listing_guard, pdftext, proudcity, revize, wordfile, wordpress
from pipeline.config import load_config
from pipeline.http import FetchError, Refused

SAVED = FIXTURES / "proudcity"
SITE = "https://www.holyoke.org"
NOW = datetime(2026, 11, 13, 7, 0, tzinfo=TZ)
SETTINGS = {
    "site_url": SITE, "source_name": "City of Holyoke", "since": "2026-06-01",
    "exclude_pattern": "Executive Session|Walkthrough|Retreat|Site Council",
    "bodies": {"City Council": "City Council", "Finance Committee": "City Council Finance Committee",
               "Ordinance Committee": "City Council Ordinance Committee", "School Committee": "School Committee",
               "Policy and Governance": "School Committee Policy and Governance Subcommittee",
               "Parent and Community Engagement": "School Committee Parent and Community Engagement Subcommittee",
               "Planning Board": "Planning Board", "Public Works Commission": "Public Works Commission",
               "License Board": "License Board", "Local Cultural Council": "Cultural Council"},
}

# The saved pages' posts as the REST API lists them: id, page, title as WordPress renders it, and when changed.
POSTS = {
    "council-2026-09-15": ("49960", "holyoke-city-council-meeting-september-15-2026",
                           "Holyoke City Council Meeting September 15, 2026", "2026-10-14T09:12:00"),
    "school-committee-2026-10-13": ("50696", "school-committee-meeting-october-13-2026",
                                    "School Committee Meeting, October 13, 2026", "2026-10-07T15:20:11"),
    "school-committee-2026-09-14": ("50412", "school-committee-meeting-september-14-2026",
                                    "School Committee Meeting, September 14, 2026", "2026-09-09T10:01:40"),
    "policy-governance-2026-06-25": ("49299", "school-committee-policy-and-governance-subcommittee-meeting-june-25-2026",
                                     "School Committee Policy and Governance Subcommittee Meeting, June 25, 2026",
                                     "2026-06-24T12:00:00"),
    "engagement-2026-10-05": ("50593", "school-committee-parent-and-community-engagement-committee-october-5-2025",
                              "School Committee Parent and Community Engagement Committee, October 5, 2025",
                              "2026-09-30T11:00:00"),
    "finance-2026-11-10": ("49999", "finance-committee-meeting-november-10-2026",
                           "Finance Committee Meeting November 10, 2026", "2026-11-06T16:25:59"),
    "cultural-council-cancelled": ("51022", "holyoke-local-cultural-council-meeting-november-10-2026",
                                   "CANCELLED Holyoke Local Cultural Council Meeting November 10, 2026",
                                   "2026-11-10T12:00:13"),
    "ordinance-cancelled": ("49424", "ordinance-committee-meeting-september-29-2026",
                            "Ordinance Committee Meeting September 29, 2026 &#8211; Cancelled due to technical issues",
                            "2026-09-29T17:02:00"),
    "planning-2026-11-10": ("51010", "planning-board-meeting-november-10-2026",
                            "Planning Board Meeting November 10, 2026", "2026-11-10T10:21:59"),
    "public-works-2026-11-16": ("51242", "public-works-commission-meeting-november-16-2026",
                                "Public Works Commission Meeting November 16, 2026", "2026-11-12T16:08:30"),
    "post-election-tabulation": ("51221", "post-election-tabulation", "Post Election Tabulation", "2026-11-10T08:29:06"),
    "license-board-2026-09-02": ("50299", "holyoke-license-board-meeting-september-2-2026",
                                 "Holyoke License Board Meeting September 2, 2026", "2026-11-03T13:38:09"),
}
# A post whose date and time weren't filled in: its page, read at 14:43 UTC on November 28, 2026, shows that
# moment for them. Not one of every_post().
UNDATED = ("50829", "board-of-health-monthly-meeting-10-22-26", "Board of Health Monthly Meeting 10-22-26",
           "2026-10-20T16:30:44")


def page(name: str) -> str:
    return (SAVED / f"{name}.html").read_text()


def page_url(name: str) -> str:
    return f"{SITE}/meetings/{POSTS[name][1]}/"


def listed(name: str, modified: str | None = None, title: str | None = None) -> dict:
    """A post as the listing gives it, published when it was last changed (as the saved posts were, near enough)."""
    post_id, _, saved_title, changed = POSTS[name]
    return {"id": int(post_id), "link": page_url(name), "title": {"rendered": title or saved_title},
            "date": changed, "modified": modified or changed}


class FakeSite:
    """A ProudCity site: its REST listing of the posts given (each a listed() item, the most recently changed
    first, `per_page` to a page), its meeting pages (`pages`, by post id, defaulting to the saved ones),
    its attached files (a Word file for .docx, else a PDF), and Google Docs exported as PDFs."""

    def __init__(self, posts: list[dict], pages: dict | None = None, per_page: int = 100, gone: tuple = (),
                 served: dict | None = None):
        self.posts = sorted(posts, key=lambda p: p["modified"], reverse=True)
        self.pages = {POSTS[name][0]: page(name) for name in POSTS} | {UNDATED[0]: page("board-of-health-undated")} \
            | (pages or {})
        # The headers a meeting page is served with (a Date).
        self.served = served
        self.per_page, self.gone = per_page, set(gone)
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.urls, self.request_count = [], 0

    def listing(self, query: dict) -> FakeResponse:
        if "include" in query:
            ids = set(query["include"][0].split(","))
            found = [{"id": p["id"]} for p in self.posts if str(p["id"]) in ids and str(p["id"]) not in self.gone]
            return FakeResponse(json.dumps(found).encode(), {"X-WP-Total": str(len(found)), "X-WP-TotalPages": "1"})
        after = query.get("modified_after", [""])[0]
        posts = [p for p in self.posts if p["modified"] > after]
        n = int(query.get("page", ["1"])[0])
        pages = max(1, -(-len(posts) // self.per_page))
        assert n <= pages, "asked past the last page"
        chunk = posts[(n - 1) * self.per_page:n * self.per_page]
        fields = query.get("_fields", [""])[0].split(",")
        chunk = [{k: v for k, v in item.items() if k in fields} for item in chunk]
        return FakeResponse(json.dumps(chunk).encode(), {"X-WP-Total": str(len(posts)), "X-WP-TotalPages": str(pages)})

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        parts = urlsplit(url)
        if parts.path == "/wp-json/wp/v2/meetings":
            return self.listing(parse_qs(parts.query))
        if url.startswith(f"{SITE}/meetings/"):
            post = next((str(p["id"]) for p in self.posts if p["link"] == url), None)
            if post is None or post in self.gone:
                raise FetchError(f"{url}: HTTP 404", 404)
            return FakeResponse(self.pages[post].encode(), self.served)
        if url.endswith(".docx"):
            return FakeResponse(docx(p("Board of Public Works Agenda") + p("Monday, November 16, 2026")))
        if url.endswith(".doc"):
            return FakeResponse(OLD_DOC)
        if "storage.googleapis.com/proudcity/" in url or "docs.google.com/document/" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


# An old binary Word file (.doc), which isn't read.
OLD_DOC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504)


def every_post() -> list[dict]:
    return [listed(name) for name in POSTS]


@pytest.fixture
def config():
    town = copy.deepcopy(load_config("gloucester"))
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["town"].update(name="Holyoke")
    town["proudcity_meetings"] = copy.deepcopy(SETTINGS)
    return town


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def status_of(data_dir):
    return json.loads((data_dir / "meetings" / "proudcity_status.json").read_text())


def meeting(data_dir, name: str) -> dict:
    return load(data_dir)[f"proudcity-{POSTS[name][0]}"]


# ---- The WordPress REST API ---------------------------------------------------------------

def test_api_url():
    assert (wordpress.api_url("https://www.holyoke.org/", "/wp/v2/meetings", {"per_page": 100, "page": None})
            == "https://www.holyoke.org/wp-json/wp/v2/meetings?per_page=100")
    assert wordpress.api_url(SITE, "tribe/events/v1/events") == f"{SITE}/wp-json/tribe/events/v1/events"


def test_total_pages_from_either_header_or_the_body():
    assert wordpress.total_pages({"X-WP-TotalPages": "33"}) == 33
    assert wordpress.total_pages({"x-wp-totalpages": "1"}) == 1
    # The Events Calendar's own header, and the count in its body.
    assert wordpress.total_pages({"X-TEC-TotalPages": "51"}) == 51
    assert wordpress.total_pages({}, {"events": [], "total": 151, "total_pages": 51}) == 51
    assert wordpress.total_pages({}, []) is None


class Pages:
    """A listing of `count` items, `size` to a page, with The Events Calendar's shape (`key`) or a core route's."""

    def __init__(self, count: int, size: int, key: str | None = None, header: str = "X-WP-TotalPages"):
        self.count, self.size, self.key, self.header, self.urls = count, size, key, header, []

    def get(self, url):
        self.urls.append(url)
        n = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])
        pages = -(-self.count // self.size)
        assert n <= pages, "asked past the last page"
        items = [{"id": i} for i in range((n - 1) * self.size, min(n * self.size, self.count))]
        body = {self.key: items, "total": self.count, "total_pages": pages} if self.key else items
        return FakeResponse(json.dumps(body).encode(), {self.header: str(pages)})


def test_read_all_reads_each_page_once_and_none_past_the_last():
    client = Pages(250, 100)
    assert [i["id"] for i in wordpress.read_all(client, SITE, "wp/v2/meetings", {"orderby": "modified"})] == list(range(250))
    assert len(client.urls) == 3 and "&page=" not in client.urls[0] and client.urls[2].endswith("page=3")
    assert "per_page=100" in client.urls[0]


def test_read_all_reads_the_events_calendars_listing():
    """The Events Calendar's route: its items under "events", its page count in X-TEC-TotalPages."""
    client = Pages(7, 3, key="events", header="X-TEC-TotalPages")
    found = wordpress.read_all(client, SITE, "tribe/events/v1/events", {"per_page": 3, "start_date": "2026-11-01"},
                               key="events")
    assert len(found) == 7 and len(client.urls) == 3
    # Without fields, no _fields: that route answers _fields=events.id with no events.
    assert not any("_fields" in u for u in client.urls)


def test_read_all_asks_for_only_the_fields_named():
    client = Pages(5, 100)
    wordpress.read_all(client, SITE, "wp/v2/meetings", fields=("id", "link"))
    assert "_fields=id%2Clink" in client.urls[0]


def test_a_listing_longer_than_allowed_is_an_error_not_a_part():
    client = Pages(5000, 100)
    with pytest.raises(FetchError, match="50 pages, more than the 10"):
        wordpress.read_all(client, SITE, "wp/v2/meetings", max_pages=10)
    assert len(client.urls) == 1


def test_a_page_where_json_should_be_is_an_error():
    class Off:
        def get(self, url):
            return FakeResponse(b"<html>Forbidden</html>", {})
    with pytest.raises(FetchError, match="not JSON"):
        wordpress.read_all(Off(), SITE, "wp/v2/meetings")


def test_changed_since_the_last_run_less_two_days():
    assert wordpress.changed_since("2026-11-13T07:00:00-05:00") == "2026-11-11T07:00:00"
    assert wordpress.changed_since("2026-11-13T07:00:00") == "2026-11-11T07:00:00"
    assert wordpress.changed_since(None) is None


def test_rendered_titles_are_plain_text():
    assert wordpress.rendered({"rendered": "Holyoke Gas &#038; Electric Commission Meeting &#8211; November 10, 2026"}) \
        == "Holyoke Gas & Electric Commission Meeting – November 10, 2026"
    assert wordpress.rendered("\u200bH\u200bolyoke \u200bLicense \u200bB\u200board") == "Holyoke License Board"


# ---- The listing --------------------------------------------------------------------------

def test_parse_listing_of_the_saved_rest_page():
    posts = proudcity.parse_listing(json.loads((SAVED / "listing.json").read_text()))
    assert len(posts) == 51
    by_id = {p["id"]: p for p in posts}
    assert by_id["51242"] == {"id": "51242", "title": "Public Works Commission Meeting November 16, 2026",
                              "link": f"{SITE}/meetings/public-works-commission-meeting-november-16-2026/",
                              "posted": "", "modified": "2026-11-12T16:08:30", "title_date": "2026-11-16"}
    assert by_id["51042"]["title"] == "Holyoke Gas & Electric Commission Meeting – November 10, 2026"
    # Typed in an editor with zero-width spaces between its letters.
    assert by_id["47957"]["title"] == "Holyoke License Board Meeting March 17, 2026"
    assert by_id["51221"]["title_date"] is None


@pytest.mark.parametrize("title_date, posted, before", [
    ("2026-05-20", "2026-05-15", True),     # dated before since, posted that year
    ("2026-06-01", "2026-05-25", False),    # on since
    ("2025-10-05", "2026-09-30", False),    # a year behind the year it was posted: maybe mistyped, so read
    ("2025-12-15", "2025-12-10", True),
    (None, "2026-01-02", False),            # no date in the title: read
])
def test_a_post_before_since_by_its_title(title_date, posted, before):
    assert proudcity.before({"title_date": title_date, "posted": posted}, "2026-06-01") is before


def test_a_titles_name_without_its_date_or_status():
    assert proudcity.name_of("CANCELLED Holyoke Local Cultural Council Meeting November 10, 2026") == \
        "Holyoke Local Cultural Council Meeting"
    assert proudcity.name_of("Holyoke Water Works Commission Meeting January 27,2026") == \
        "Holyoke Water Works Commission Meeting"


def test_the_address_is_the_headers_line_only():
    header = page("planning-2026-11-10").replace('<h6 class="margin-top-smaller">,</h6>', "")
    found = proudcity.parse_meeting(header + '<h3>Other</h3>\n<h6>Somewhere else</h6>', page_url("planning-2026-11-10"))
    assert found["location"] == "Remote by Zoom"


def test_the_listing_asks_for_what_changed_most_recent_first():
    params = proudcity.listing_params("2026-11-11T07:00:00")
    assert params == {"orderby": "modified", "order": "desc", "modified_after": "2026-11-11T07:00:00"}


# ---- A meeting's page ---------------------------------------------------------------------

def test_a_council_meeting_page():
    found = proudcity.parse_meeting(page("council-2026-09-15"), page_url("council-2026-09-15"))
    assert found["title"] == "Holyoke City Council Meeting September 15, 2026"
    assert (found["date"], found["start_time"]) == ("2026-09-15", "18:30")
    assert found["location"] == "City Hall Holyoke, 536 Dwight St, Holyoke 01040"
    assert found["agenda_file"] is None
    assert found["agenda_text"][0] == "Published September 11, 2026, 1:05 p.m."
    assert "AGENDA FOR THE CITY COUNCIL\nTuesday, September 15, 2026\n6:30 PM" in found["agenda_text"]
    assert found["minutes_file"]["file"] == "item-3-september-15-2026-city-council-meeting-minutes-c2437926.pdf"
    assert found["minutes_file"]["url"].startswith("https://storage.googleapis.com/proudcity/holyokema/2026/04/")
    # The English video embedded in the Video tab; the Spanish one linked in the agenda isn't the recording.
    assert found["video"] == {"video_id": "H1kAe-TpdR4"}
    assert found["links"] == [{"url": "https://drive.google.com/drive/folders/1WYe4AV3aWuu_xSxFM9d72zy76nExpEBP"
                                      "?usp=drive_link", "text": "Link to meeting materials"}]
    assert found["linked_minutes"] == []


def test_the_date_is_the_headers_not_the_titles():
    found = proudcity.parse_meeting(page("engagement-2026-10-05"), page_url("engagement-2026-10-05"))
    assert found["title"].endswith("October 5, 2025") and found["date"] == "2026-10-05"
    assert found["location"] == "Remote by Zoom"


def test_minutes_linked_from_a_later_packet():
    found = proudcity.parse_meeting(page("school-committee-2026-10-13"), page_url("school-committee-2026-10-13"))
    assert [(m["date"], m["label"]) for m in found["linked_minutes"]] == [
        ("2026-09-14", "9.14.26 School Committee Meeting Minutes"),
        ("2026-09-28", "9.28.26 School Committee Meeting Minutes"),
        ("2026-06-25", "6.25.26 Policy and Governance Meeting Minutes")]
    assert all(m["url"].startswith("https://docs.google.com/document/d/") for m in found["linked_minutes"])
    # A dated file that isn't minutes ("10.13.26 Warrant Report") is a packet link only.
    assert any(link["text"] == "10.13.26 Warrant Report" for link in found["links"])
    assert len(found["links"]) == 11


@pytest.mark.parametrize("name, file", [
    ("planning-2026-11-10", "stamped-11-10-26-agenda-b51bc933.pdf"),
    ("public-works-2026-11-16", "11.16.2026-pwc-agenda-6b017dc3.docx"),
    ("license-board-2026-09-02", "sept-1-amended-agenda-20f97873.pdf"),
])
def test_an_agendas_attached_file(name, file):
    found = proudcity.parse_meeting(page(name), page_url(name))
    assert found["agenda_file"]["file"] == file
    # The agenda's text is what's before the file's box, not the box's name and size.
    assert not any(file.rsplit(".", 1)[0] in t or t in ("PDF", "Download") for t in found["agenda_text"])


def test_a_page_with_only_a_notice():
    found = proudcity.parse_meeting(page("post-election-tabulation"), page_url("post-election-tabulation"))
    assert found["date"] == "2026-11-12" and found["agenda_text"][0] == "NOTICE OF POST-ELECTION TABULATION"
    assert found["minutes_file"] is None and found["video"] is None and found["links"] == []


# ---- Boards -------------------------------------------------------------------------------

@pytest.mark.parametrize("title, expected", [
    ("Holyoke City Council Meeting September 15, 2026", ("City Council", "scheduled", False)),
    ("Finance Committee Meeting November 10, 2026", ("City Council Finance Committee", "scheduled", False)),
    ("School Committee Policy and Governance Subcommittee Meeting, June 25, 2026",
     ("School Committee Policy and Governance Subcommittee", "scheduled", False)),
    ("CANCELLED Holyoke Local Cultural Council Meeting November 10, 2026", ("Cultural Council", "cancelled", False)),
    ("Ordinance Committee Meeting September 29, 2026 – Cancelled due to technical issues",
     ("City Council Ordinance Committee", "cancelled", False)),
    ("Cancelled-School Committee Parent and Community Engagement Committee, September 3, 2026",
     ("School Committee Parent and Community Engagement Subcommittee", "cancelled", False)),
    ("Special City Council Meeting October 1, 2026", ("City Council", "scheduled", True)),
])
def test_board_status_and_special_from_the_title(title, expected):
    info = proudcity.meeting_info(title, SETTINGS)
    assert (info["body"], info["status"], info["special"]) == expected


def test_titles_left_out_or_with_no_board():
    assert proudcity.meeting_info("School Committee Executive Session Meeting, September 4, 2026", SETTINGS) is None
    assert proudcity.meeting_info("Post Election Tabulation", SETTINGS) is None
    assert proudcity.board_for("Post Election Tabulation", SETTINGS) is None
    assert proudcity.board_for("Post Election Tabulation", {**SETTINGS, "body": "City Clerk"}) == "City Clerk"


def test_the_board_a_linked_minutes_label_names():
    assert proudcity.linked_board("6.25.26 Policy and Governance Meeting Minutes", SETTINGS) == \
        "School Committee Policy and Governance Subcommittee"
    assert proudcity.linked_board("9.14.26 School Committee Meeting Minutes", SETTINGS) == "School Committee"
    assert proudcity.linked_board("Minutes of 9.14.26", SETTINGS) is None


@pytest.mark.parametrize("change, message", [
    ({"site_url": ""}, "needs site_url"),
    ({"site_url": "https://www.holyoke.org/meetings/"}, "site_url must be the website's address"),
    ({"since": "July"}, "since must be a date"),
    ({"bodies": {}}, "needs bodies, body, or both"),
    ({"bodies": {"Council": ""}}, "bodies must map"),
    ({"exclude_pattern": "("}, "isn't a regular expression"),
    ({"max_pages_per_run": 0}, "max_pages_per_run must be a whole number"),
    ({"minutes": "yes"}, "minutes must be true or false"),
])
def test_check(change, message):
    with pytest.raises(SystemExit, match=message):
        proudcity.check({"slug": "holyoke", "proudcity_meetings": {**SETTINGS, **change}})
    proudcity.check({"slug": "holyoke", "proudcity_meetings": SETTINGS})


# ---- An agenda typed into the page ---------------------------------------------------------

def test_the_same_paragraphs_make_the_same_pdf(monkeypatch):
    """A fixed creation date in the file, not the time it was made, so an agenda read again unchanged on a
    later run isn't saved again."""
    one = wordfile.text_pdf(["AGENDA", "1. Call to order"], "test")
    assert "Call to order" in pdftext.plain_text(one)
    assert b"/CreationDate (D:19700101000000Z)" in one
    # Another process, as the next run is, with a hash seed other than this one's.
    seed = "2" if os.environ.get("PYTHONHASHSEED") == "1" else "1"
    later_run = subprocess.run(
        [sys.executable, "-c", "import sys; from pipeline import wordfile; "
         "sys.stdout.buffer.write(wordfile.text_pdf(['AGENDA', '1. Call to order'], 'test'))"],
        cwd=Path(__file__).parent.parent, env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True,
        check=True)
    assert later_run.stdout == one

    # A run more than a year later: the clock fpdf2 reads, moved on. Any datetime still counts as one of its
    # datetimes, so fpdf2's own type checks pass.
    class Clock(type):
        def __instancecheck__(cls, value):
            return isinstance(value, datetime)

    class YearLater(datetime, metaclass=Clock):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=400)

    for name, module in list(sys.modules.items()):
        if name.split(".")[0] == "fpdf" and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", YearLater)
    from fpdf import FPDF
    assert FPDF().creation_date.year > datetime.now().year
    assert wordfile.text_pdf(["AGENDA", "1. Call to order"], "test") == one


# ---- Collecting ---------------------------------------------------------------------------

def test_first_run_records_meetings_and_saves_their_documents(config, tmp_path):
    client = FakeSite(every_post())
    status = fetch_proudcity_meetings.run(config, client, tmp_path, now=NOW)
    assert status["errors"] == []
    # The first run lists what changed from a year before `since` on.
    assert "modified_after=2025-05-31T00%3A00%3A00" in client.urls[0]
    assert "_fields=id%2Clink%2Ctitle%2Cdate%2Cmodified" in client.urls[0]
    council = meeting(tmp_path, "council-2026-09-15")
    assert council["source"] == "proudcity" and council["source_name"] == "City of Holyoke"
    assert (council["body"], council["date"], council["start_time"]) == ("City Council", "2026-09-15", "18:30")
    assert council["location"] == "City Hall Holyoke, 536 Dwight St, Holyoke 01040"
    assert council["documents_url"] == page_url("council-2026-09-15") and council["video_id"] == "H1kAe-TpdR4"
    # The agenda typed into the page, saved as a PDF of its text; the minutes, the attached PDF.
    agenda = council["agendas"][0]
    assert agenda["converted_from"] == "html" and agenda["source_url"] == page_url("council-2026-09-15")
    saved = (tmp_path / "meetings" / "agendas" / agenda["file"]).read_bytes()
    assert "AGENDA FOR THE CITY COUNCIL" in pdftext.plain_text(saved)
    assert council["minutes"][0]["original_filename"].startswith("item-3-september-15-2026-city-council-meeting-minutes")
    # An attached PDF agenda, and a Word one saved as a PDF of its text.
    assert meeting(tmp_path, "planning-2026-11-10")["agendas"][0]["original_filename"] == "stamped-11-10-26-agenda-b51bc933.pdf"
    works = meeting(tmp_path, "public-works-2026-11-16")["agendas"][0]
    assert works["converted_from"] == "docx" and works["has_text"] is True
    # The wrong year in a title doesn't move the meeting.
    assert meeting(tmp_path, "engagement-2026-10-05")["date"] == "2026-10-05"
    # A cancelled meeting is recorded, its agenda not saved.
    cancelled = meeting(tmp_path, "cultural-council-cancelled")
    assert cancelled["status"] == "cancelled" and "agendas" not in cancelled
    assert meeting(tmp_path, "ordinance-cancelled")["status"] == "cancelled"
    # A title with no board is reported, and its page isn't read.
    assert status["unrecognized"] == ["Post Election Tabulation"]
    assert page_url("post-election-tabulation") not in client.urls
    assert status["listed_at"] == NOW.isoformat(timespec="seconds") and status["to_read"] == {}


def test_minutes_linked_from_later_packets_go_to_their_meetings(config, tmp_path):
    client = FakeSite(every_post())
    status = fetch_proudcity_meetings.run(config, client, tmp_path, now=NOW)
    september = meeting(tmp_path, "school-committee-2026-09-14")
    assert september["minutes"][0]["source_url"].startswith("https://docs.google.com/document/d/1_OWokQeN")
    assert september["minutes"][0]["linked_from"] == page_url("school-committee-2026-10-13")
    assert september["minutes"][0]["posted_on"] == "Google Docs"
    assert any(u.endswith("/export?format=pdf") for u in client.urls)
    # A subcommittee's minutes in the School Committee's packet: its label names the subcommittee.
    policy = meeting(tmp_path, "policy-governance-2026-06-25")
    assert policy["minutes"][0]["source_url"].startswith("https://docs.google.com/document/d/1LzHcdnOuPN")
    # Minutes of meetings not recorded are reported, not made into meetings: 9.28 wasn't posted here,
    # and 6.22, 7.13, 6.3 and 8.4 are before the meetings read.
    unmatched = {(m["date"], m["body"]) for m in status["linked_minutes_unmatched"]}
    assert ("2026-09-28", "School Committee") in unmatched
    assert not any(m["date"] == "2026-09-28" for m in load(tmp_path).values())


def test_a_meetings_own_minutes_are_kept_over_linked_ones(config, tmp_path):
    own = page("school-committee-2026-09-14").replace(
        '<div id="tab-agenda-packet"',
        '<div id="tab-minutes" class="tab-pane fade "><a href="https://storage.googleapis.com/proudcity/holyokema/'
        '2026/10/sc-9-14-26-minutes-0a1b2c3d.pdf" class="btn" download="x">Download</a></div>\n<div id="tab-agenda-packet"')
    fetch_proudcity_meetings.run(config, FakeSite(every_post(), {"50412": own}), tmp_path, now=NOW)
    minutes = meeting(tmp_path, "school-committee-2026-09-14")["minutes"]
    assert [m["original_filename"] for m in minutes] == ["sc-9-14-26-minutes-0a1b2c3d.pdf"]


def test_a_later_run_reads_only_what_changed(config, tmp_path):
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    later = NOW.replace(day=14)
    again = FakeSite(every_post())
    status = fetch_proudcity_meetings.run(config, again, tmp_path, now=later)
    # Changed since the last run, less two days: the post changed on the 12th is listed again, but it's
    # unchanged since it was read, so no page is read and nothing downloaded.
    assert "modified_after=2026-11-11T07%3A00%3A00" in again.urls[0]
    assert status["posts_listed"] == 1 and status["pages_read"] == 0
    assert status["documents_added"] == status["documents_changed"] == 0
    assert not any("/meetings/" in u and "wp-json" not in u for u in again.urls)


def test_a_changed_post_is_read_again_and_an_unchanged_agenda_not_saved(config, tmp_path):
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    posts = [p for p in every_post() if p["id"] != 49960] + [listed("council-2026-09-15", "2026-11-13T09:00:00")]
    status = fetch_proudcity_meetings.run(config, FakeSite(posts), tmp_path, now=NOW.replace(day=14))
    assert status["pages_read"] == 1 and status["documents_added"] == status["documents_changed"] == 0
    assert len(meeting(tmp_path, "council-2026-09-15")["agendas"]) == 1


def test_a_changed_agenda_is_saved_as_a_new_version(config, tmp_path):
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    edited = page("finance-2026-11-10").replace("Published November 6, 2026", "Amended November 9, 2026")
    posts = [p for p in every_post() if p["id"] != 49999] + [listed("finance-2026-11-10", "2026-11-13T09:00:00")]
    status = fetch_proudcity_meetings.run(config, FakeSite(posts, {"49999": edited}), tmp_path, now=NOW.replace(day=14))
    assert status["documents_changed"] == 1
    finance = meeting(tmp_path, "finance-2026-11-10")
    assert len(finance["agendas"]) == 2 and finance["history"][-1]["field"] == "agenda"


def test_an_agenda_converted_again_with_the_same_text_isnt_a_new_version(config, tmp_path, monkeypatch):
    """A new fpdf2 writes the same text as other bytes: an agenda typed into the page, or a Word file at a new
    address, with the same text is the same agenda; one whose text changed is a new version."""
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    convert_with_another_fpdf2(monkeypatch)
    moved = page("public-works-2026-11-16").replace("-6b017dc3.docx", "-0c1d2e3f.docx")
    edited = page("finance-2026-11-10").replace("Published November 6, 2026", "Amended November 9, 2026")
    names = ("council-2026-09-15", "public-works-2026-11-16", "finance-2026-11-10")
    posts = [p for p in every_post() if p["id"] not in (49960, 51242, 49999)] + [
        listed(name, "2026-11-13T09:00:00") for name in names]
    site = FakeSite(posts, {"51242": moved, "49999": edited})
    status = fetch_proudcity_meetings.run(config, site, tmp_path, now=NOW.replace(day=14))
    assert status["pages_read"] == 3 and any(u.endswith("-0c1d2e3f.docx") for u in site.urls)
    assert status["documents_added"] == 0 and status["documents_changed"] == 1
    assert len(meeting(tmp_path, "council-2026-09-15")["agendas"]) == 1
    works = meeting(tmp_path, "public-works-2026-11-16")["agendas"]
    assert len(works) == 1 and works[0]["source_url"].endswith("-0c1d2e3f.docx")
    assert len(meeting(tmp_path, "finance-2026-11-10")["agendas"]) == 2


def test_minutes_added_to_a_post_are_saved(config, tmp_path):
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    with_minutes = page("finance-2026-11-10").replace(
        '<div id="tab-agenda-packet"',
        '<div id="tab-minutes" class="tab-pane fade "><a href="https://storage.googleapis.com/proudcity/holyokema/'
        '2026/12/finance-11-10-26-minutes-9f8e7d6c.pdf" class="btn" download="x">Download</a></div>\n'
        '<div id="tab-agenda-packet"')
    posts = [p for p in every_post() if p["id"] != 49999] + [listed("finance-2026-11-10", "2026-12-20T09:00:00")]
    status = fetch_proudcity_meetings.run(config, FakeSite(posts, {"49999": with_minutes}), tmp_path,
                                          now=NOW.replace(month=12, day=21))
    assert status["documents_added"] == 1
    assert meeting(tmp_path, "finance-2026-11-10")["minutes"][0]["original_filename"] == \
        "finance-11-10-26-minutes-9f8e7d6c.pdf"


def test_an_agenda_typed_in_weeks_ahead_waits_for_the_post_to_be_filled_in(config, tmp_path):
    """A post made weeks ahead holds the meeting's notice; the agenda typed into it is saved once the
    meeting is a week away, when the clerk's edit has the page read again. An attached file is saved."""
    early = NOW.replace(year=2026, month=8, day=1)
    council = [listed("council-2026-09-15", "2026-07-24T10:00:00"), listed("planning-2026-11-10", "2026-07-24T10:00:00")]
    fetch_proudcity_meetings.run(config, FakeSite(council), tmp_path, now=early)
    assert "agendas" not in meeting(tmp_path, "council-2026-09-15")
    assert meeting(tmp_path, "planning-2026-11-10")["agendas"][0]["original_filename"].endswith(".pdf")
    filled = [listed("council-2026-09-15", "2026-09-11T13:05:00"), council[1]]
    fetch_proudcity_meetings.run(config, FakeSite(filled), tmp_path, now=early.replace(month=9, day=11, hour=14))
    assert meeting(tmp_path, "council-2026-09-15")["agendas"][0]["converted_from"] == "html"


def test_a_board_named_later_has_its_posts_read(config, tmp_path):
    """A post with no board isn't read, and is read once bodies names its board, though the city never edits it."""
    bodies = dict(SETTINGS["bodies"])
    del bodies["License Board"]
    config["proudcity_meetings"]["bodies"] = bodies
    status = fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    assert status["unrecognized"] == ["Holyoke License Board Meeting", "Post Election Tabulation"]
    assert f"proudcity-{POSTS['license-board-2026-09-02'][0]}" not in load(tmp_path)
    config["proudcity_meetings"]["bodies"] = SETTINGS["bodies"]
    client = FakeSite(every_post())
    status = fetch_proudcity_meetings.run(config, client, tmp_path, now=NOW.replace(day=14))
    assert status["unrecognized"] == ["Post Election Tabulation"] and status["new_unrecognized"] == []
    assert meeting(tmp_path, "license-board-2026-09-02")["body"] == "License Board"
    assert page_url("license-board-2026-09-02") in client.urls


def test_linked_minutes_of_what_exclude_pattern_leaves_out_are_not_taken(config, tmp_path):
    packet = page("school-committee-2026-10-13").replace("9.14.26 School Committee Meeting Minutes",
                                                          "9.14.26 School Committee Executive Session Minutes")
    fetch_proudcity_meetings.run(config, FakeSite(every_post(), {"50696": packet}), tmp_path, now=NOW)
    assert "minutes" not in meeting(tmp_path, "school-committee-2026-09-14")


def test_a_linked_minutes_download_that_fails_is_tried_again(config, tmp_path):
    class Failing(FakeSite):
        def __init__(self, *args, fail=True, **kwargs):
            super().__init__(*args, **kwargs)
            self.fail = fail

        def get(self, url):
            if self.fail and "1_OWokQeN" in url:
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)
    status = fetch_proudcity_meetings.run(config, Failing(every_post()), tmp_path, now=NOW)
    assert any("HTTP 503" in e for e in status["errors"])
    assert "minutes" not in meeting(tmp_path, "school-committee-2026-09-14")
    assert any(link.get("tries") == 1 for link in status_of(tmp_path)["linked_minutes"].values())
    # The next run, with no page read again, tries it once more.
    fetch_proudcity_meetings.run(config, Failing(every_post(), fail=False), tmp_path, now=NOW.replace(day=14))
    assert meeting(tmp_path, "school-committee-2026-09-14")["minutes"][0]["source_url"].startswith(
        "https://docs.google.com/document/d/1_OWokQeN")


PLANNING_PDF = "https://storage.googleapis.com/proudcity/holyokema/2026/11/stamped-11-10-26-agenda-b51bc933.pdf"
PLANNING_DOC = "https://storage.googleapis.com/proudcity/holyokema/2026/11/11-10-26-agenda-final-8f1f7fbf.doc"
PLANNING_MINUTES = "https://storage.googleapis.com/proudcity/holyokema/2026/11/11-10-26-minutes-4c5d6e7f.pdf"
UNREAD = "a file of a kind that isn't read (not a PDF or a Word .docx file)"


def doc_agenda(typed: bool = True) -> str:
    """The Planning Board's page with its agenda attached as an old Word .doc, and minutes; without the agenda's
    typed text unless `typed`."""
    found = page("planning-2026-11-10").replace(PLANNING_PDF, PLANNING_DOC).replace(
        '<div id="tab-agenda-packet"',
        f'<div id="tab-minutes" class="tab-pane fade "><a href="{PLANNING_MINUTES}" class="btn" download="x">Download'
        '</a></div>\n<div id="tab-agenda-packet"')
    if not typed:
        typed_at = found.index('<div class="col-md-9" style="padding-top:10px;">')
        found = found[:typed_at] + '<div class="col-md-9"></div>\n' + found[found.index('<div class="col-md-3', typed_at):]
    return found


def test_an_agenda_file_that_isnt_read_is_reported_and_the_page_read_on(config, tmp_path):
    """An old Word .doc agenda isn't read: it's reported once, the agenda typed into the page is saved in its
    place, the minutes are saved, and the page isn't read again until the post changes."""
    client = FakeSite(every_post(), {"51010": doc_agenda()})
    status = fetch_proudcity_meetings.run(config, client, tmp_path, now=NOW)
    assert status["errors"] == [f"{PLANNING_DOC}: {UNREAD}"]
    assert status["to_read"] == {}
    planning = meeting(tmp_path, "planning-2026-11-10")
    assert [a["converted_from"] for a in planning["agendas"]] == ["html"]
    saved = (tmp_path / "meetings" / "agendas" / planning["agendas"][0]["file"]).read_bytes()
    assert "HOLYOKE PLANNING BOARD" in pdftext.plain_text(saved)
    assert planning["minutes"][0]["source_url"] == PLANNING_MINUTES
    # The next run lists the post again (the listing overlaps the last), unchanged: not read, nothing reported.
    again = FakeSite(every_post(), {"51010": doc_agenda()})
    status = fetch_proudcity_meetings.run(config, again, tmp_path, now=NOW.replace(day=14))
    assert status["errors"] == [] and status["pages_read"] == 0
    assert page_url("planning-2026-11-10") not in again.urls and PLANNING_DOC not in again.urls
    # Changed, it's read again: the agenda's file still isn't read, and its text is the same.
    posts = [p for p in every_post() if p["id"] != 51010] + [listed("planning-2026-11-10", "2026-11-14T09:00:00")]
    status = fetch_proudcity_meetings.run(config, FakeSite(posts, {"51010": doc_agenda()}), tmp_path,
                                          now=NOW.replace(day=15))
    assert status["pages_read"] == 1 and status["errors"] == [f"{PLANNING_DOC}: {UNREAD}"]
    assert status["documents_added"] == status["documents_changed"] == 0 and status["to_read"] == {}


def test_an_agenda_file_that_isnt_read_with_no_text_on_the_page(config, tmp_path):
    status = fetch_proudcity_meetings.run(config, FakeSite(every_post(), {"51010": doc_agenda(typed=False)}),
                                          tmp_path, now=NOW)
    assert status["errors"] == [f"{PLANNING_DOC}: {UNREAD}"] and status["to_read"] == {}
    planning = meeting(tmp_path, "planning-2026-11-10")
    assert "agendas" not in planning and planning["minutes"][0]["source_url"] == PLANNING_MINUTES


def test_a_saved_agenda_file_isnt_replaced_by_the_text_when_its_new_file_isnt_read(config, tmp_path):
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    posts = [p for p in every_post() if p["id"] != 51010] + [listed("planning-2026-11-10", "2026-11-13T09:00:00")]
    status = fetch_proudcity_meetings.run(config, FakeSite(posts, {"51010": doc_agenda()}), tmp_path,
                                          now=NOW.replace(day=14))
    assert status["errors"] == [f"{PLANNING_DOC}: {UNREAD}"]
    agendas = meeting(tmp_path, "planning-2026-11-10")["agendas"]
    assert [a["source_url"] for a in agendas] == [PLANNING_PDF]


def test_linked_minutes_that_arent_read_are_not_tried_again(config, tmp_path):
    class OldWord(FakeSite):
        def get(self, url):
            if "1_OWokQeN" in url:
                self.urls.append(url)
                return FakeResponse(OLD_DOC)
            return super().get(url)
    status = fetch_proudcity_meetings.run(config, OldWord(every_post()), tmp_path, now=NOW)
    assert [e for e in status["errors"] if "1_OWokQeN" in e] and "minutes" not in meeting(tmp_path, "school-committee-2026-09-14")
    assert not any("1_OWokQeN" in url for url in status["linked_minutes"])
    again = OldWord(every_post())
    status = fetch_proudcity_meetings.run(config, again, tmp_path, now=NOW.replace(day=14))
    assert status["errors"] == [] and not any("1_OWokQeN" in u for u in again.urls)


def test_minutes_that_arent_read_are_reported_and_not_tried_again(config, tmp_path):
    minutes = PLANNING_MINUTES.replace(".pdf", ".doc")
    planning = doc_agenda().replace(PLANNING_DOC, PLANNING_PDF).replace(PLANNING_MINUTES, minutes)
    status = fetch_proudcity_meetings.run(config, FakeSite(every_post(), {"51010": planning}), tmp_path, now=NOW)
    assert status["errors"] == [f"{minutes}: {UNREAD}"] and status["to_read"] == {}
    found = meeting(tmp_path, "planning-2026-11-10")
    assert found["agendas"][0]["source_url"] == PLANNING_PDF and "minutes" not in found


def test_a_file_that_fails_to_download_has_its_page_read_again_a_few_times(config, tmp_path):
    """A download that failed may work next time: the rest of the page is read, and the page read again on the
    next runs, unlike a file of a kind that isn't read. A file that goes on failing is left until the post changes."""
    class Failing(FakeSite):
        def get(self, url):
            if url == PLANNING_PDF:
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 503", 503)
            return super().get(url)
    planning = doc_agenda().replace(PLANNING_DOC, PLANNING_PDF)
    status = fetch_proudcity_meetings.run(config, Failing(every_post(), {"51010": planning}), tmp_path, now=NOW)
    assert status["errors"] == [f"{PLANNING_PDF}: HTTP 503"] and list(status["to_read"]) == ["51010"]
    assert status["to_read"]["51010"]["tries"] == 1
    found = meeting(tmp_path, "planning-2026-11-10")
    # The minutes are saved; the agenda's text isn't taken for a file that may download next time.
    assert found["minutes"][0]["source_url"] == PLANNING_MINUTES and "agendas" not in found
    for hour, left in ((8, ["51010"]), (9, [])):
        client = Failing(every_post(), {"51010": planning})
        status = fetch_proudcity_meetings.run(config, client, tmp_path, now=NOW.replace(hour=hour))
        assert status["pages_read"] == 1 and list(status["to_read"]) == left
        assert PLANNING_MINUTES not in client.urls   # saved already
    # Kept with its tries, for the run record; a server error isn't one the record calls a file given up on.
    assert status["failed_files"][PLANNING_PDF]["tries"] == fetch_proudcity_meetings.FILE_TRIES
    # Given up on, on the last try: the agenda's text is taken in its place.
    assert [a["converted_from"] for a in meeting(tmp_path, "planning-2026-11-10")["agendas"]] == ["html"]
    # Left until the post changes: then read again.
    client = Failing(every_post(), {"51010": planning})
    status = fetch_proudcity_meetings.run(config, client, tmp_path, now=NOW.replace(hour=10))
    assert status["pages_read"] == 0 and PLANNING_PDF not in client.urls
    posts = [p for p in every_post() if p["id"] != 51010] + [listed("planning-2026-11-10", "2026-11-13T09:00:00")]
    status = fetch_proudcity_meetings.run(config, FakeSite(posts, {"51010": planning}), tmp_path, now=NOW.replace(day=14))
    assert status["errors"] == [] and status["to_read"] == {}
    assert meeting(tmp_path, "planning-2026-11-10")["agendas"][-1]["source_url"] == PLANNING_PDF


def test_an_attached_file_thats_gone_is_given_up_at_once(config, tmp_path):
    class Gone(FakeSite):
        def get(self, url):
            if url == PLANNING_PDF:
                raise FetchError(f"{url}: HTTP 404", 404)
            return super().get(url)
    planning = doc_agenda().replace(PLANNING_DOC, PLANNING_PDF)
    status = fetch_proudcity_meetings.run(config, Gone(every_post(), {"51010": planning}), tmp_path, now=NOW)
    assert status["errors"] == [f"{PLANNING_PDF}: HTTP 404"] and status["to_read"] == {}
    found = meeting(tmp_path, "planning-2026-11-10")
    assert [a["converted_from"] for a in found["agendas"]] == ["html"] and found["minutes"]
    # Kept as a file that failed on every try, for the run record (pipeline/document_gaps.py readers_health).
    assert list(revize.given_up_files(status["failed_files"])) == [PLANNING_PDF]


def test_a_refused_file_leaves_the_page_to_read_again(config, tmp_path):
    class Refusing(FakeSite):
        def get(self, url):
            if url == PLANNING_PDF:
                raise Refused(f"{url}: HTTP 403", 403)
            return super().get(url)
    planning = doc_agenda().replace(PLANNING_DOC, PLANNING_PDF)
    status = fetch_proudcity_meetings.run(config, Refusing(every_post(), {"51010": planning}), tmp_path, now=NOW)
    assert status["errors"] == [f"{PLANNING_PDF}: HTTP 403"] and list(status["to_read"]) == ["51010"]
    # Stopped at the refusal: the minutes on the same host aren't asked for.
    assert "minutes" not in meeting(tmp_path, "planning-2026-11-10")


def test_the_document_cap_leaves_the_rest_for_the_next_run(config, tmp_path):
    config["proudcity_meetings"]["max_documents_per_run"] = 2
    status = fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    assert status["documents_added"] + status["documents_changed"] <= 3
    assert status["meetings_waiting"] == len(status["to_read"]) > 0
    # Newest first: the meeting of November 16 was read; what's left is older.
    assert "public-works" not in json.dumps(status["to_read"])
    assert status["waiting_newest"] <= "2026-11-16"
    following = fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW.replace(hour=8))
    assert following["pages_read"] > 0 and len(following["to_read"]) < len(status["to_read"])


def test_the_page_cap(config, tmp_path):
    config["proudcity_meetings"]["max_pages_per_run"] = 1
    status = fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    assert status["pages_read"] == 1 and len(status["to_read"]) == len(POSTS) - 2   # one read, one with no board


def test_an_upcoming_meeting_whose_post_is_gone(config, tmp_path):
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    gone = FakeSite(every_post(), gone=("51242",))
    fetch_proudcity_meetings.run(config, gone, tmp_path, now=NOW.replace(hour=9))
    assert meeting(tmp_path, "public-works-2026-11-16")["listed"] is False
    assert meeting(tmp_path, "finance-2026-11-10").get("listed") is True
    assert any("include=" in u for u in gone.urls)


def test_upcoming_posts_the_site_answers_none_of_stay_listed(config):
    """Asked for its upcoming posts by id, a site that answers with none of them (maintenance, a changed API) hasn't
    deleted them all: they stay listed, and the step fails, until it's answered so on SHORT_RUNS runs in a row. One
    of them gone is taken off."""
    posts = [{"id": n, "modified": "2026-11-01T00:00:00"} for n in range(1, 6)]
    def store():
        return {fetch_proudcity_meetings.meeting_id(str(p["id"])): {
            "id": fetch_proudcity_meetings.meeting_id(str(p["id"])), "source": proudcity.SOURCE, "post_id": str(p["id"]),
            "date": "2026-11-20", "listed": True} for p in posts}
    none = FakeSite(posts, gone=tuple(str(p["id"]) for p in posts))
    held, status = store(), {}
    for day in range(listing_guard.SHORT_RUNS):
        assert all(m["listed"] for m in held.values())
        listings = listing_guard.Listings(status, [SITE])
        fetch_proudcity_meetings.mark_gone(none, held, config["proudcity_meetings"], f"2026-11-1{3 + day}",
                                           NOW.isoformat(), listings)
        status = listings.status()
        if status["short_listings"]:
            assert status["short_listings"] == {SITE: {"taking_off": 5, "upcoming": 5, "runs": 1, "on": "2026-11-13"}}
    assert not any(m["listed"] for m in held.values()) and status["short_listings_accepted"]
    one_gone, listings = store(), listing_guard.Listings({}, [SITE])
    fetch_proudcity_meetings.mark_gone(FakeSite(posts, gone=("3",)), one_gone, config["proudcity_meetings"],
                                       "2026-11-13", NOW.isoformat(), listings)
    assert [m["post_id"] for m in one_gone.values() if not m["listed"]] == ["3"]


def test_a_queued_page_that_is_gone_is_dropped(config, tmp_path):
    config["proudcity_meetings"]["max_pages_per_run"] = 1
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    queued = status_of(tmp_path)["to_read"]
    victim = next(iter(queued))
    config["proudcity_meetings"]["max_pages_per_run"] = 100
    status = fetch_proudcity_meetings.run(config, FakeSite(every_post(), gone=(victim,)), tmp_path, now=NOW.replace(hour=9))
    assert victim not in status["to_read"] and any("HTTP 404" in e for e in status["errors"])


def test_meetings_before_since_are_not_recorded(config, tmp_path):
    config["proudcity_meetings"]["since"] = "2026-10-01"
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    dates = {m["date"] for m in load(tmp_path).values()}
    assert min(dates) >= "2026-10-01" and "2026-10-05" in dates   # the title's 2025 is the wrong year


def test_minutes_false_saves_no_minutes(config, tmp_path):
    config["proudcity_meetings"]["minutes"] = False
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path, now=NOW)
    assert not any(m.get("minutes") for m in load(tmp_path).values())


def test_a_site_whose_api_is_off_fails_the_run(config, tmp_path):
    class Off(FakeSite):
        def listing(self, query):
            return FakeResponse(b"<html>Not here</html>", {})
    with pytest.raises(FetchError, match="REST API"):
        fetch_proudcity_meetings.run(config, Off(every_post()), tmp_path, now=NOW)


# ---- A post whose date wasn't filled in --------------------------------------------------

# When the saved page of UNDATED was served, and the run then.
UNDATED_SERVED = {"Date": "Sat, 28 Nov 2026 14:43:40 GMT"}
UNDATED_NOW = datetime(2026, 11, 28, 9, 40, tzinfo=TZ)


def undated(post_id: str = UNDATED[0], slug: str = UNDATED[1], title: str = UNDATED[2],
            modified: str = UNDATED[3]) -> dict:
    return {"id": int(post_id), "link": f"{SITE}/meetings/{slug}/", "title": {"rendered": title},
            "date": modified, "modified": modified}


def test_a_header_showing_the_pages_clock():
    found = proudcity.parse_meeting(page("board-of-health-undated"), f"{SITE}/meetings/{UNDATED[1]}/")
    assert (found["date"], found["start_time"]) == ("2026-11-28", "14:43")
    served = fetch_proudcity_meetings.served_at(FakeResponse(b"", UNDATED_SERVED), UNDATED_NOW)
    assert proudcity.shows_clock(found["date"], found["start_time"], served)
    # A cache's copy, made when its Age says; with no Date, the run's time.
    cached = fetch_proudcity_meetings.served_at(FakeResponse(b"", {"Date": "Sat, 28 Nov 2026 15:43:40 GMT",
                                                                    "Age": "3600"}), UNDATED_NOW)
    assert cached == served
    assert fetch_proudcity_meetings.served_at(FakeResponse(b""), UNDATED_NOW) == UNDATED_NOW
    # Read hours later, or on another day, it's a date and time.
    assert not proudcity.shows_clock("2026-11-28", "14:43", served + timedelta(hours=3))
    # A meeting at 6:30 pm whose page was read at 18:33 UTC that day.
    assert not proudcity.shows_clock("2026-11-17", "18:30", datetime.fromisoformat("2026-11-17T13:33:37-05:00"))
    assert not proudcity.shows_clock("2026-11-28", None, served)


def test_meetings_recorded_under_their_pages_clock():
    """As Holyoke's were: dated and timed a minute or two after the run that read them began, in UTC."""
    assert proudcity.recorded_from_clock({"date": "2026-11-17", "start_time": "18:35",
                                          "checked_at": "2026-11-17T13:33:37-05:00"})
    assert proudcity.recorded_from_clock({"date": "2026-11-24", "start_time": "09:20",
                                          "checked_at": "2026-11-24T04:17:22-05:00"})
    # The City Council's 6:30 pm meeting, read that day at 13:33 local time.
    assert not proudcity.recorded_from_clock({"date": "2026-11-17", "start_time": "18:30",
                                              "checked_at": "2026-11-17T13:33:37-05:00"})
    assert not proudcity.recorded_from_clock({"date": "2026-11-17", "start_time": None,
                                              "checked_at": "2026-11-17T13:33:37-05:00"})
    # A 7 pm meeting read that day: its title's date is its date.
    assert not proudcity.recorded_from_clock({"date": "2026-11-17", "start_time": "19:00",
                                              "checked_at": "2026-11-17T13:33:37-05:00",
                                              "posted_title": "Holyoke City Council Meeting November 17, 2026",
                                              "post_modified": "2026-11-16T13:14:10"})


@pytest.mark.parametrize("title, posted, day", [
    ("Board of Health Monthly Meeting 10-22-26", "2026-10-20", "2026-10-22"),
    ("Board of Health Meeting October 22, 2025", "2026-10-20", "2026-10-22"),   # a mistyped year
    ("School Committee Meeting, December 15, 2025", "2026-01-02", "2025-12-15"),
    ("Planning Board Minutes June 3, 2025", "2026-01-15", "2025-06-03"),     # posted long after
    ("School Committee Organizational Meeting, January 6, 2026", "2025-12-30", "2026-01-06"),
    ("Board of Health Meeting October 22, 2025", "", "2025-10-22"),
    ("Holyoke Housing Authority Regular Meeting", "2026-10-02", None),
])
def test_the_date_in_a_title(title, posted, day):
    assert proudcity.title_day(title, posted) == day


@pytest.fixture
def health(config):
    config["proudcity_meetings"]["bodies"].update({"Board of Health": "Board of Health",
                                                   "Housing Authority": "Housing Authority"})
    return config


def test_a_post_with_no_date_filled_in_is_dated_by_its_title(health, tmp_path):
    site = FakeSite([undated()], served=UNDATED_SERVED)
    status = fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW)
    assert status["errors"] == []
    found = load(tmp_path)["proudcity-50829"]
    assert (found["date"], found["start_time"], found["slug"]) == ("2026-10-22", None, "2026-10-22-board-of-health")
    assert found["agendas"][0]["original_filename"] == "10-22-26-agenda.docx-1-c293f0a2.pdf"


def test_a_meeting_starting_as_its_page_is_read_keeps_its_date(config, tmp_path):
    """The Planning Board's 5:30 pm meeting on November 10, its page read at 17:30 UTC that day: the header's date and
    time are the moment the page is read, so they're taken for the clock. Its title's date is the same; its
    time, which can't be told from the clock's, isn't recorded."""
    site = FakeSite([listed("planning-2026-11-10")], served={"Date": "Tue, 10 Nov 2026 17:30:30 GMT"})
    fetch_proudcity_meetings.run(config, site, tmp_path, now=datetime(2026, 11, 10, 12, 29, tzinfo=TZ))
    found = meeting(tmp_path, "planning-2026-11-10")
    assert (found["date"], found["start_time"]) == ("2026-11-10", None)


def test_a_post_with_no_date_anywhere_is_reported_not_recorded(health, tmp_path):
    empty = page("board-of-health-undated").replace(UNDATED[2], "Holyoke Housing Authority Regular Meeting")
    empty = empty[:empty.index('<ul class="nav nav-tabs"')] + "</main>\n</body>\n</html>\n"
    post = undated("50630", "holyoke-housing-authority-regular-meeting", "Holyoke Housing Authority Regular Meeting",
                   "2026-10-02T15:45:15")
    status = fetch_proudcity_meetings.run(health, FakeSite([post], {"50630": empty}, served=UNDATED_SERVED),
                                          tmp_path, now=UNDATED_NOW)
    assert load(tmp_path) == {}
    assert status["errors"] == [f"{post['link']}: no meeting date in the page's header, or in its title where the "
                                "header shows the time the page was made"]


def test_meetings_recorded_under_their_pages_clock_are_read_again(health, tmp_path):
    """Recorded before the reader knew a page's clock, as Holyoke's were: each is read again though its post
    hasn't changed. One dated by its title is corrected, without a change in its history, and keeps its page's
    address; one with no date and no documents is forgotten."""
    empty_post = undated("50630", "holyoke-housing-authority-regular-meeting",
                         "Holyoke Housing Authority Regular Meeting", "2026-10-02T15:45:15")
    empty = page("board-of-health-undated").replace(UNDATED[2], empty_post["title"]["rendered"])
    empty = empty[:empty.index('<ul class="nav nav-tabs"')] + "</main>\n</body>\n</html>\n"
    site = FakeSite(every_post() + [undated(), empty_post], {"50630": empty}, served=UNDATED_SERVED)
    fetch_proudcity_meetings.run(health, site, tmp_path, now=NOW)
    store = load(tmp_path)
    checked = "2026-11-17T13:33:37-05:00"
    store["proudcity-50829"].update(date="2026-11-17", start_time="18:35", slug="2026-11-17-board-of-health",
                                    checked_at=checked)
    store["proudcity-50630"] = {**store["proudcity-50829"], "id": "proudcity-50630", "post_id": "50630",
                                "source_url": empty_post["link"], "documents_url": empty_post["link"],
                                "posted_title": empty_post["title"]["rendered"], "body": "Housing Authority",
                                "slug": "2026-11-17-housing-authority", "post_modified": "2026-10-02T15:45:15"}
    del store["proudcity-50630"]["agendas"]
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    status_file = tmp_path / "meetings" / "proudcity_status.json"
    # As written before the reader knew a page's clock.
    status_file.write_text(json.dumps({k: v for k, v in status_of(tmp_path).items() if k != "clock_checked"}))
    council = store[f"proudcity-{POSTS['council-2026-09-15'][0]}"]

    status = fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW)
    # Neither listed as changed (nor any other post since it was read): only these two pages are read.
    assert status["pages_read"] == 2 and status["to_read"] == {}
    store = load(tmp_path)
    found = store["proudcity-50829"]
    assert (found["date"], found["start_time"], found["slug"]) == ("2026-10-22", None, "2026-11-17-board-of-health")
    assert not any(h["field"] in ("date", "start_time") for h in found.get("history", []))
    assert len(found["agendas"]) == 1 and found["checked_at"] == UNDATED_NOW.isoformat(timespec="seconds")
    assert "clock_pending" not in found
    assert "proudcity-50630" not in store
    assert status["errors"] == [f"{empty_post['link']}: recorded on 2026-11-17, the day its page was read, but its "
                                "page now has no meeting date: removed"]
    assert store[council["id"]] == council
    # Read again once: the next run reads nothing.
    status = fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW + timedelta(days=1))
    assert status["pages_read"] == 0 and status["clock_checked"] is True


def clocked_store(data_dir: Path, site: FakeSite, health: dict, **meeting) -> None:
    """The Board of Health's meeting as recorded under its page's clock, by a run before the reader knew it."""
    fetch_proudcity_meetings.run(health, site, data_dir, now=NOW)
    store = load(data_dir)
    store["proudcity-50829"].update(date="2026-11-17", start_time="18:35", checked_at="2026-11-17T13:33:37-05:00",
                                    **meeting)
    (data_dir / "meetings" / "meetings.json").write_text(json.dumps(store))
    status_file = data_dir / "meetings" / "proudcity_status.json"
    status_file.write_text(json.dumps({k: v for k, v in status_of(data_dir).items() if k != "clock_checked"}))


def test_a_meeting_recorded_under_its_pages_clock_with_no_date_found_and_an_agenda(health, tmp_path):
    site = FakeSite([undated()], served=UNDATED_SERVED)
    clocked_store(tmp_path, site, health)
    site.pages[UNDATED[0]] = page("board-of-health-undated").replace(UNDATED[2], "Board of Health Monthly Meeting")
    status = fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW)
    # Kept for its agenda, without the time, and reported once.
    found = load(tmp_path)["proudcity-50829"]
    assert (found["date"], found["start_time"]) == ("2026-11-17", None) and found["agendas"]
    assert status["errors"] == [f"{SITE}/meetings/{UNDATED[1]}/: recorded on 2026-11-17, the day its page was read, "
                                "but its page now has no meeting date: kept, for what was saved or found for it"]
    status = fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW + timedelta(days=1))
    assert status["pages_read"] == 0 and status["errors"] == []


def test_a_meeting_recorded_under_its_pages_clock_whose_post_is_gone(health, tmp_path):
    site = FakeSite([undated()], served=UNDATED_SERVED)
    clocked_store(tmp_path, site, health)
    site.gone.add(UNDATED[0])
    status = fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW)
    found = load(tmp_path)["proudcity-50829"]
    assert (found["date"], found["start_time"]) == ("2026-11-17", None) and "clock_pending" not in found
    assert any(e.endswith("but its page is gone: kept, for what was saved or found for it") for e in status["errors"])


def test_a_meeting_recorded_under_its_pages_clock_is_corrected_though_its_post_changes_first(health, tmp_path):
    """Marked, it's corrected when its page is read, by a later run or for a changed post."""
    site = FakeSite([undated()], served=UNDATED_SERVED)
    clocked_store(tmp_path, site, health)
    health["proudcity_meetings"]["max_pages_per_run"] = 1
    other = FakeSite([listed("finance-2026-11-10", "2026-11-27T09:00:00")], served=UNDATED_SERVED)
    other.posts.append(undated(modified="2026-11-27T10:00:00"))
    fetch_proudcity_meetings.run(health, other, tmp_path, now=UNDATED_NOW)
    assert load(tmp_path)["proudcity-50829"].get("clock_pending") is True
    status = fetch_proudcity_meetings.run(health, other, tmp_path, now=UNDATED_NOW + timedelta(days=1))
    found = load(tmp_path)["proudcity-50829"]
    assert (found["date"], found["start_time"]) == ("2026-10-22", None) and "history" not in found
    assert status["to_read"] == {}


def test_a_meeting_recorded_under_its_pages_clock_whose_page_now_has_its_date(health, tmp_path):
    """The city filled in the post's date and time since: they're the meeting's, not a change in its history."""
    filled = page("board-of-health-undated").replace('Nov <span class="date-big">28</span>',
                                                     'Oct <span class="date-big">22</span>').replace("2:43 pm", "6:00 pm")
    site = FakeSite([undated()], served=UNDATED_SERVED)
    clocked_store(tmp_path, site, health)
    site.pages[UNDATED[0]] = filled
    fetch_proudcity_meetings.run(health, site, tmp_path, now=UNDATED_NOW)
    found = load(tmp_path)["proudcity-50829"]
    assert (found["date"], found["start_time"]) == ("2026-10-22", "18:00")
    assert "history" not in found


# ---- Site ---------------------------------------------------------------------------------

def test_site_says_where_the_meetings_come_from(config, tmp_path, monkeypatch):
    config["sections"] = [s for s in config["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "storage"):
        config.pop(table, None)
    fetch_proudcity_meetings.run(config, FakeSite(every_post()), tmp_path / "data", now=NOW)
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    out = tmp_path / "site"
    build_site.build("holyoke", out, data_dir=tmp_path / "data", now=NOW)
    page_html = (out / "meetings" / "2026-09-15-city-council" / "index.html").read_text()
    assert "website" in page_html and "H1kAe-TpdR4" in page_html
    # The agenda typed into the page links its saved copy, a PDF.
    assert "/agendas/proudcity-49960-" in page_html

