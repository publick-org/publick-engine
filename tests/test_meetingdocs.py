"""A board's meetings, agendas and minutes from a city's listing of its events' documents, as
Somerville posts its School Committee's. Run offline against two saved pages, trimmed to a few
meetings (tests/fixtures/meetingdocs_page*.html)."""

import copy
import io
import json
import re
import sys
import zipfile
from datetime import datetime

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse, convert_with_another_fpdf2
from test_wordfile import docx, p

from pipeline import (absences, alerts, build_site, documents_missing, fetch_meetingdocs_meetings, http, meeting_reader,
                      meetingdocs, update)
from pipeline.config import load_config

PAGE = "https://www.somervillema.gov/meetingdocs?title_1=School+Committee"
SETTINGS = {
    "page_url": PAGE, "source_name": "City of Somerville", "since": "2026-07-01", "not_agenda_pattern": r"\bcall\b",
    "bodies": {"Regular Meeting": "School Committee",
               "Rules Management": "School Committee Rules Management Subcommittee",
               "Educational Programs": "School Committee Educational Programs and Instruction Subcommittee",
               "School Building Facilities and Maintenance Subcommittee":
                   "School Committee School Building Facilities and Maintenance Subcommittee"},
}
# After the October 19 meetings, before December's.
NOW = datetime(2026, 10, 27, 7, 0, tzinfo=TZ)


def pages() -> list[str]:
    return [(FIXTURES / f"meetingdocs_page{n}.html").read_text() for n in (0, 1)]


COUNCIL_PAGE = "https://www.somervillema.gov/meetingdocs?title_1=City+Council"
COUNCIL = {"page_url": COUNCIL_PAGE, "body": "City Council",
           "bodies": {"Finance Committee": "Finance Committee"}}


def council_pages() -> list[str]:
    """The City Council's listing: the School Committee's pages as another department's, each event its own (its
    page's path names the council), but for one shown in both listings (a joint meeting)."""
    joint = "/events/2026/10/19/school-committee-regular-meeting"
    return [page.replace("school-committee", "city-council").replace("School Committee", "City Council")
            .replace(joint.replace("school-committee", "city-council"), joint)
            .replace("City Council Rules Management", "City Council Finance Committee")
            for page in pages()]


class FakeCity:
    """Serves the listing's two pages, and each document: a Word file for a .docx, else a PDF."""

    def __init__(self, listing: list[str] | None = None, council: list[str] | None = None):
        self.listing = pages() if listing is None else listing
        # The City Council's listing (title_1=City+Council), for a town that reads two departments.
        self.council = council_pages() if council is None else council
        self.pdf = (FIXTURES / "legistar_minutes.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if url.startswith(COUNCIL_PAGE):
            return FakeResponse(self.council[1 if url.endswith("&page=1") else 0].encode())
        if url.startswith("https://www.somervillema.gov/meetingdocs?"):
            return FakeResponse(self.listing[1 if url.endswith("&page=1") else 0].encode())
        if url.endswith(".docx"):
            return FakeResponse(docx(p("Somerville School Committee. Agenda. Regular meeting, August 31, 2026.")))
        if "s3.amazonaws.com" in url:
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


def somerville(config: dict) -> dict:
    town = copy.deepcopy(config)
    for table in ("archive", "drive_meetings", "summaries", "participation", "glossary"):
        town.pop(table, None)
    town["town"].update(name="Somerville")
    town["meetings"] = {"governing_body": "City Council", "boards": ["City Council"],
                        "legistar": {"client": "somervillema", "since": "2026-01-01"}}
    town["meetingdocs_meetings"] = copy.deepcopy(SETTINGS)
    return town


@pytest.fixture
def config():
    return somerville(load_config("gloucester"))


def load(data_dir):
    return json.loads((data_dir / "meetings" / "meetings.json").read_text())


def events() -> list[dict]:
    return [e for page in pages() for e in meetingdocs.parse_listing(page, PAGE)]


def found() -> dict:
    return {m["id"]: m for m in meetingdocs.to_meetings(events(), SETTINGS)[0]}


# ---- Reading the listing -----------------------------------------------------

def test_listing_url():
    assert (meetingdocs.listing_url(SETTINGS, "2026-07-01")
            == f"{PAGE}&field_event_date_value%5Bmin%5D=2026-07-01")
    assert meetingdocs.listing_url(SETTINGS, "2026-07-01", 2).endswith("&page=2")


@pytest.mark.parametrize("cell, expected", [
    ('<time datetime="2026-10-19T23:00:00Z">Mon, 10/19/2026 - 7:00pm</time>', ("2026-10-19", "19:00")),
    ('<time datetime="2026-10-19T19:00:00Z">Mon, 10/19/2026 - 7:00pm</time>', ("2026-10-19", "19:00")),
    ("Wed, 06/10/2026 - 3:00pm", ("2026-06-10", "15:00")),
    ("Tue, 12/01/2026 - 12:15am", ("2026-12-01", "00:15")),
    ("Mon, 10/19/2026", ("2026-10-19", None)),
    ("no date", None),
])
def test_the_time_is_the_pages_text_not_its_machine_time(cell, expected):
    """An event's repeated rows give different machine times (23:00Z and 19:00Z for one 7:00 PM meeting)."""
    assert meetingdocs.when(cell) == expected


def test_each_event_once_with_its_documents_once():
    listed = events()
    assert [e["id"] for e in listed].count("2026-10-19-school-committee-regular-meeting") == 1
    regular = next(e for e in listed if e["id"] == "2026-10-19-school-committee-regular-meeting")
    assert regular["title"] == "School Committee Regular Meeting"
    assert regular["url"] == "https://www.somervillema.gov/events/2026/10/19/school-committee-regular-meeting"
    assert regular["date"] == "2026-10-19" and regular["start_time"] == "19:00"
    assert len(regular["documents"]) == len({d["url"] for d in regular["documents"]}) == 8
    agenda = next(d for d in regular["documents"] if d["file"] == "Regular SC Agenda 10-19-26_1.pdf")
    assert agenda["type"] == "Agenda" and agenda["posted"] == "2026-10-14T11:53"
    assert agenda["label"].startswith("Agenda for Regular School Committee meeting")


def test_the_agenda_is_the_newest_and_never_the_weeks_call():
    regular = found()["2026-10-19-school-committee-regular-meeting"]
    assert regular["agenda"]["file"] == "Amended Regular SC Agenda 10-19-26_1.pdf"
    assert regular["agenda"]["type"] == "Revised Agenda" and regular["agenda"]["posted"] == "2026-10-19T11:52"
    # A subcommittee whose only "agenda" is the week's call has none here.
    assert "agenda" not in found()["2026-10-19-school-committee-rules-management-subcommittee-meeting"]
    # Without not_agenda_pattern, the week's "Call/ Agenda" would be the subcommittee's agenda.
    plain = {k: v for k, v in SETTINGS.items() if k != "not_agenda_pattern"}
    rules = {m["id"]: m for m in meetingdocs.to_meetings(events(), plain)[0]}[
        "2026-10-19-school-committee-rules-management-subcommittee-meeting"]
    assert rules["agenda"]["file"].startswith("Call for the Week")


def test_minutes_a_word_agenda_and_the_recording():
    meeting = found()["2026-08-31-school-committee-regular-meeting"]
    assert meeting["agenda"]["file"] == "SC Agenda-for-083126.docx"
    assert meeting["minutes"]["file"].startswith("August 31,2026 Regular SC Minutes")
    assert meeting["video"] == {"video_id": "cfMSuzjnEfM"}


def test_boards_status_and_titles_with_none():
    meetings, unrecognized = meetingdocs.to_meetings(events(), SETTINGS)
    by_id = {m["id"]: m for m in meetings}
    assert by_id["2026-10-19-school-committee-rules-management-subcommittee-meeting"]["body"] == \
        "School Committee Rules Management Subcommittee"
    cancelled = by_id["2026-09-22-school-committee-educational-programs-and-instructional-subcommittee-cancelled"]
    assert cancelled["status"] == "cancelled"
    assert unrecognized == ["School Committee Student Assignment Advisory Committee"]
    assert not any("Student Assignment" in m["title"] for m in meetings)


@pytest.mark.parametrize("change, message", [
    ({"page_url": ""}, "needs page_url"),
    ({"since": "July"}, "since must be a date"),
    ({"bodies": {}}, "needs bodies, body, or both"),
    ({"not_agenda_pattern": "("}, "isn't a regular expression"),
])
def test_check(change, message):
    town = {"slug": "somerville", "meetingdocs_meetings": {**SETTINGS, **change}}
    with pytest.raises(SystemExit, match=message):
        meetingdocs.check(town)


def test_each_listing_has_its_own_boards_and_shares_the_rest():
    settings = {**SETTINGS, "listings": [COUNCIL, {**COUNCIL, "page_url": COUNCIL_PAGE + "x", "not_agenda_pattern": "y"}]}
    first, council, other = meetingdocs.listings(settings)
    assert first["page_url"] == PAGE and first["bodies"] == SETTINGS["bodies"]
    # One department's boards never name another's events: bodies, body and exclude_pattern aren't shared.
    assert council["bodies"] == {"Finance Committee": "Finance Committee"} and council["body"] == "City Council"
    assert council["source_name"] == "City of Somerville" and council["since"] == "2026-07-01"
    assert council["not_agenda_pattern"] == r"\bcall\b" and other["not_agenda_pattern"] == "y"
    assert "listings" not in council
    assert meetingdocs.listings(SETTINGS) == [SETTINGS]
    # fallback is a listing's own: the table's isn't its other listings'.
    first, council = meetingdocs.listings({**SETTINGS, "fallback": True, "listings": [COUNCIL]})
    assert first["fallback"] is True and "fallback" not in council


@pytest.mark.parametrize("listings, message", [
    ([{"body": "City Council"}], "listing 1 of its listings needs page_url"),
    ([{"page_url": COUNCIL_PAGE}], "listing 1 of its listings needs bodies, body, or both"),
    ([{**COUNCIL, "exclude_pattern": "("}], "isn't a regular expression"),
    ({"page_url": COUNCIL_PAGE}, "must be \\[\\[meetingdocs_meetings.listings\\]\\] tables"),
])
def test_check_each_listing(listings, message):
    with pytest.raises(SystemExit, match=message):
        meetingdocs.check({"slug": "somerville", "meetingdocs_meetings": {**SETTINGS, "listings": listings}})


def test_check_a_table_of_listings_alone():
    # The table's own page_url is its first listing, and what the About page and who-posts-what link: a table of
    # [[listings]] alone would leave them nothing to link (meeting_sources.posted_by).
    alone = {k: v for k, v in SETTINGS.items() if k not in ("page_url", "bodies")}
    with pytest.raises(SystemExit, match="needs page_url"):
        meetingdocs.check({"slug": "somerville", "meetingdocs_meetings": {**alone, "listings": [COUNCIL]}})
    meetingdocs.check({"slug": "somerville", "meetingdocs_meetings": {**SETTINGS, "listings": [COUNCIL]}})


@pytest.mark.parametrize("key", ["since", "source_name", "days_ahead", "max_documents_per_run"])
def test_check_a_listing_that_sets_what_only_the_table_can(key):
    # Read from the table for every listing (fetch_meetingdocs_meetings.read): a listing's own would do nothing.
    with pytest.raises(SystemExit, match=f"listing 1 of its listings: {key} can't be set for one listing"):
        meetingdocs.check({"slug": "somerville", "meetingdocs_meetings": {**SETTINGS, "listings": [{**COUNCIL, key: 1}]}})


def test_check_fallback_is_true_or_false():
    with pytest.raises(SystemExit, match="fallback must be true or false"):
        meetingdocs.check({"slug": "somerville", "meetingdocs_meetings": {**SETTINGS, "listings": [{**COUNCIL, "fallback": "yes"}]}})
    meetingdocs.check({"slug": "somerville", "meetingdocs_meetings": {**SETTINGS, "listings": [{**COUNCIL, "fallback": True}]}})


@pytest.mark.parametrize("title, board", [
    ("City Council Regular Meeting", "City Council"),
    ("Public Hearing: Setting Tax Levy Percentages for FY2027", "City Council"),
    ("City Council Caucus Meeting", "City Council"),
    ("Finance Committee Meeting", "Finance Committee"),
    # A body bodies doesn't name is reported, not filed as the default's.
    ("Committee of the Whole", None),
    ("City Council Special Committee on Charter Review", None),
    ("Historic Preservation Commission Hearing", None),
    ("School Committee Joint School Building Facilities and Maintenance Subcommittee", None),
    ("Zoning Board of Appeals", None),
    ("Housing Authority Meeting", None),
    ("Climate Task Force", None),
    ("Library Trustees", None),
    ("City Council Joint Meeting with the Planning Board", None),
    # A hearing about another body is the default's: the body is its subject.
    ("City Council hearing on Conservation Commission appointments", "City Council"),
    ("Public Hearing Regarding the Use and Implementation of Body Worn Cameras by the Somerville Police Department",
     "City Council"),
    ("Public Hearing: Capital Investment Plan", "City Council"),
    ("Public Hearing about the Zoning Board's fees", "City Council"),
    # The default's own words aren't another body's: "Council" under the City Council.
    ("Council on Aging", "City Council"),
])
def test_a_default_body_takes_no_title_named_for_another_body(title, board):
    event = {"id": "x", "title": title, "date": "2026-10-19", "documents": []}
    found, unrecognized = meetingdocs.to_meetings([event], COUNCIL)
    assert [m["body"] for m in found] == ([board] if board else [])
    assert unrecognized == ([] if board else [title])


# ---- Collecting ---------------------------------------------------------------

def test_run_records_meetings_and_saves_their_documents(config, tmp_path):
    client = FakeCity()
    status = fetch_meetingdocs_meetings.run(config, client, tmp_path, now=NOW)
    assert status["errors"] == [] and status["unrecognized"] == ["School Committee Student Assignment Advisory Committee"]
    store = load(tmp_path)
    regular = store["meetingdocs-2026-10-19-school-committee-regular-meeting"]
    assert regular["source"] == "meetingdocs" and regular["source_name"] == "City of Somerville"
    assert regular["body"] == "School Committee" and regular["start_time"] == "19:00"
    assert regular["posted_title"] == "School Committee Regular Meeting"
    assert regular["agendas"][0]["original_filename"] == "Amended Regular SC Agenda 10-19-26_1.pdf"
    assert regular["agendas"][0]["id"].startswith("meetingdocs-202610191152-")
    august = store["meetingdocs-2026-08-31-school-committee-regular-meeting"]
    assert august["agendas"][0]["converted_from"] == "docx" and august["agendas"][0]["has_text"] is True
    assert august["minutes"][0]["has_text"] is True and august["video_id"] == "cfMSuzjnEfM"
    assert (tmp_path / "meetings" / "minutes" / f"{august['minutes'][0]['id']}.pdf").exists()
    # A cancelled meeting's documents aren't saved.
    cancelled = store["meetingdocs-2026-09-22-school-committee-educational-programs-and-instructional-subcommittee-cancelled"]
    assert cancelled["status"] == "cancelled" and "agendas" not in cancelled
    # Both pages were read: the first has a next page and reaches back no further than `since`.
    assert sum("meetingdocs?" in u for u in client.urls) == 2
    assert status["documents_added"] == 3  # the two agendas and the August minutes


def test_a_word_file_that_cant_be_read_is_reported_and_the_rest_are_saved(config, tmp_path):
    """One .docx whose XML is broken is that file's error: the run goes on to the meetings' other documents."""

    class BrokenWord(FakeCity):
        def get(self, url):
            if url.endswith(".docx"):
                broken = io.BytesIO()
                with zipfile.ZipFile(broken, "w") as z:
                    z.writestr("word/document.xml", "<w:document")
                return FakeResponse(broken.getvalue())
            return super().get(url)

    status = fetch_meetingdocs_meetings.run(config, BrokenWord(), tmp_path, now=NOW)
    assert len(status["errors"]) == 1
    assert status["errors"][0].endswith(".docx: a Word (.docx) file that can't be read "
                                        "(unclosed token: line 1, column 0)")
    august = load(tmp_path)["meetingdocs-2026-08-31-school-committee-regular-meeting"]
    assert "agendas" not in august and august["minutes"][0]["has_text"] is True
    assert status["documents_added"] == 2  # the October agenda and the August minutes


def test_a_run_reads_every_listing_each_with_its_own_boards(config, tmp_path):
    config["meetingdocs_meetings"]["listings"] = [COUNCIL]
    client = FakeCity()
    status = fetch_meetingdocs_meetings.run(config, client, tmp_path, now=NOW)
    store = load(tmp_path)
    # The School Committee's listing as before.
    assert store["meetingdocs-2026-10-19-school-committee-rules-management-subcommittee-meeting"]["body"] == \
        "School Committee Rules Management Subcommittee"
    # The council's events are its boards', never the School Committee's: its titles' "Regular Meeting" is
    # the council's own body here, not the School Committee bodies' match.
    council = {k: m for k, m in store.items() if "city-council" in k}
    assert council and {m["body"] for m in council.values()} == {"City Council", "Finance Committee"}
    assert store["meetingdocs-2026-10-19-city-council-rules-management-subcommittee-meeting"]["body"] == "Finance Committee"
    # An event in both listings is kept once, as the first listing names it.
    assert "meetingdocs-2026-10-19-city-council-regular-meeting" not in store
    assert store["meetingdocs-2026-10-19-school-committee-regular-meeting"]["body"] == "School Committee"
    # Both of each listing's pages were read.
    assert sum("meetingdocs?" in u for u in client.urls) == 4
    assert sum(u.startswith(COUNCIL_PAGE) for u in client.urls) == 2
    # Titles no listing names: the council's own subcommittees aren't filed as the council's (its bodies name only
    # the Finance Committee), nor is the advisory committee either listing posts.
    assert sorted(status["unrecognized"]) == [
        "City Council Educational Programs and Instructional Subcommittee-CANCELLED",
        "City Council School Building Facilities and Maintenance Subcommittee",
        "City Council Student Assignment Advisory Committee",
        "School Committee Student Assignment Advisory Committee"]
    assert status["meetings_listed"] == len([m for m in store.values() if m["source"] == "meetingdocs"])


@pytest.mark.parametrize("school", [
    {"exclude_pattern": "Regular Meeting"},  # the first listing leaves it out
    {"bodies": {k: v for k, v in SETTINGS["bodies"].items() if k != "Regular Meeting"}},  # or can't name it
])
def test_an_event_the_first_listing_doesnt_name_is_the_next_ones(config, tmp_path, school):
    config["meetingdocs_meetings"].update(school)
    config["meetingdocs_meetings"]["listings"] = [{**COUNCIL, "fallback": True}]
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    store = load(tmp_path)
    # The joint meeting both listings show is the council's, as its listing names it, and marked a fallback's.
    joint = store["meetingdocs-2026-10-19-school-committee-regular-meeting"]
    assert joint["body"] == "City Council" and joint["fallback"] is True
    # The School Committee's own listing isn't a fallback.
    assert "fallback" not in store["meetingdocs-2026-10-19-school-committee-rules-management-subcommittee-meeting"]


def test_a_listing_made_a_fallback_marks_all_its_meetings_read_or_not(config, tmp_path):
    config["meetingdocs_meetings"]["listings"] = [COUNCIL]
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    council = {k for k, m in load(tmp_path).items() if m.get("listing_url") == COUNCIL_PAGE}
    assert council and not any(m.get("fallback") for m in load(tmp_path).values())
    # Made a fallback on a run whose council listing shows none of them (past max_pages, or no longer listed).
    config["meetingdocs_meetings"]["listings"] = [{**COUNCIL, "fallback": True}]
    fetch_meetingdocs_meetings.run(config, FakeCity(council=["", ""]), tmp_path, now=NOW)
    store = load(tmp_path)
    assert {k for k, m in store.items() if m.get("fallback")} == council
    # And no longer one.
    config["meetingdocs_meetings"]["listings"] = [COUNCIL]
    fetch_meetingdocs_meetings.run(config, FakeCity(council=["", ""]), tmp_path, now=NOW)
    assert not any(m.get("fallback") for m in load(tmp_path).values())
    # A meeting recorded before records named their listing is the first listing's: never the council's fallback.
    store = load(tmp_path)
    old = next(k for k, m in store.items() if m["source"] == "meetingdocs" and k not in council)
    store[old].pop("listing_url")
    fetch_meetingdocs_meetings.mark_fallbacks(store, {**SETTINGS, "listings": [{**COUNCIL, "fallback": True}]})
    assert "fallback" not in store[old]


def test_a_title_is_reported_only_if_no_listing_names_it(config, tmp_path):
    # Two listings of the same events: the first can't name its regular meetings, the second names them, but
    # not the advisory committee, which neither names.
    config["meetingdocs_meetings"]["bodies"] = {k: v for k, v in SETTINGS["bodies"].items() if k != "Regular Meeting"}
    config["meetingdocs_meetings"]["listings"] = [{"page_url": COUNCIL_PAGE, "bodies": {"Regular Meeting": "City Council"}}]
    status = fetch_meetingdocs_meetings.run(config, FakeCity(council=pages()), tmp_path, now=NOW)
    assert status["unrecognized"] == ["School Committee Student Assignment Advisory Committee"]
    assert load(tmp_path)["meetingdocs-2026-10-19-school-committee-regular-meeting"]["body"] == "City Council"


@pytest.mark.parametrize("title, reported", [("Council on Aging", True), ("Committee of the Whole Meeting", False)])
def test_the_body_words_are_less_the_default_bodys_own(title, reported):
    # Under the School Committee, "Council" is another body's word, and "Committee" its own.
    event = {"id": "x", "title": title, "date": "2026-10-19", "documents": []}
    found, unrecognized = meetingdocs.to_meetings([event], {**SETTINGS, "bodies": {}, "body": "School Committee"})
    assert unrecognized == ([title] if reported else [])
    assert [m["body"] for m in found] == ([] if reported else ["School Committee"])


def test_a_second_run_downloads_nothing_new(config, tmp_path):
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    again = FakeCity()
    status = fetch_meetingdocs_meetings.run(config, again, tmp_path, now=NOW)
    assert status["documents_added"] == status["documents_changed"] == 0
    assert not any("s3.amazonaws.com" in u for u in again.urls)


def test_a_newer_agenda_is_saved_as_a_new_version(config, tmp_path):
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    newer = [page.replace("Amended Regular SC Agenda 10-19-26_1.pdf", "Amended Regular SC Agenda 10-19-26_2.pdf")
             .replace("Mon, 10/19/2026 - 11:52am", "Mon, 10/19/2026 - 4:30pm") for page in pages()]
    status = fetch_meetingdocs_meetings.run(config, FakeCity(newer), tmp_path, now=NOW)
    assert status["documents_changed"] == 1
    regular = load(tmp_path)["meetingdocs-2026-10-19-school-committee-regular-meeting"]
    assert [a["original_filename"] for a in regular["agendas"]][-1] == "Amended Regular SC Agenda 10-19-26_2.pdf"
    assert regular["history"][-1]["field"] == "agenda"


def test_a_word_agenda_posted_again_with_the_same_text_isnt_a_new_version(config, tmp_path, monkeypatch):
    """Converted again by a new fpdf2, which writes the same text as other bytes: the same agenda."""
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    convert_with_another_fpdf2(monkeypatch)
    reposted = [page.replace("Thu, 08/27/2026 - 1:23pm", "Fri, 08/28/2026 - 11:00am") for page in pages()]
    client = FakeCity(reposted)
    status = fetch_meetingdocs_meetings.run(config, client, tmp_path, now=NOW)
    assert any(u.endswith(".docx") for u in client.urls)
    assert status["documents_added"] == status["documents_changed"] == 0
    august = load(tmp_path)["meetingdocs-2026-08-31-school-committee-regular-meeting"]
    assert len(august["agendas"]) == 1 and "agenda" not in [h["field"] for h in august.get("history", [])]
    # Remembered as posted again, so it isn't downloaded again.
    assert august["agendas"][0]["posted"] == "2026-08-28T11:00"
    again = FakeCity(reposted)
    fetch_meetingdocs_meetings.run(config, again, tmp_path, now=NOW)
    assert not any(u.endswith(".docx") for u in again.urls)


def test_an_upcoming_meeting_that_leaves_the_listing(config, tmp_path):
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    first, second = pages()
    gone = first.replace("/events/2026/12/01/school-committee-school-building-facilities-and-maintenance-subcommittee",
                         "/elsewhere")
    fetch_meetingdocs_meetings.run(config, FakeCity([gone, second]), tmp_path, now=NOW)
    meeting = load(tmp_path)["meetingdocs-2026-12-01-school-committee-school-building-facilities-and-maintenance-subcommittee"]
    assert meeting["listed"] is False


def test_a_listing_that_answers_empty_takes_no_meeting_off(config, tmp_path):
    """An empty listing (maintenance, a changed query) isn't every meeting called off: they stay listed, and the step
    fails until the listing names meetings again."""
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    status = fetch_meetingdocs_meetings.run(config, FakeCity(["<html><body></body></html>"]), tmp_path, now=NOW)
    meeting = load(tmp_path)["meetingdocs-2026-12-01-school-committee-school-building-facilities-and-maintenance-subcommittee"]
    assert meeting["listed"] is True
    assert status["short_listings"][config["meetingdocs_meetings"]["page_url"]]["listed"] == 0


def test_minutes_are_awaited_on_the_city_calendar(config, tmp_path):
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    meeting = load(tmp_path)["meetingdocs-2026-10-19-school-committee-regular-meeting"]
    gap = absences.minutes_gap(config, meeting, NOW.date())
    assert gap["reason"] == "not_posted" and gap["source"] == "meetingdocs"
    assert gap["url"] == "https://www.somervillema.gov/events/2026/10/19/school-committee-regular-meeting"


# ---- Site ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def somerville_site(tmp_path_factory):
    town = somerville(load_config("gloucester"))
    town["meetingdocs_meetings"]["listings"] = [{**COUNCIL, "fallback": True}]
    town["sections"] = [s for s in town["sections"] if s["slug"] in ("meetings", "about")]
    for table in ("seeclickfix", "permits", "finance", "schools", "housing", "labor", "freshness", "storage"):
        town.pop(table, None)
    data_dir = tmp_path_factory.mktemp("somerville-data")
    fetch_meetingdocs_meetings.run(town, FakeCity(), data_dir, now=NOW)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        out = tmp_path_factory.mktemp("somerville") / "site"
        build_site.build("somerville", out, data_dir=data_dir, now=NOW)
    return out


def test_a_board_known_only_from_a_fallback_listing_isnt_called_a_school_districts(somerville_site):
    council = (somerville_site / "meetings" / "boards" / "city-council" / "index.html").read_text()
    assert "Meetings recorded here start in" in council and "Earlier meetings are on the" not in council
    school = (somerville_site / "meetings" / "boards" / "school-committee" / "index.html").read_text()
    assert "Earlier meetings are on the" in school


def test_site_says_where_the_meetings_come_from(somerville_site):
    about = (somerville_site / "about" / "index.html").read_text()
    assert "School Committee meetings, agendas, and minutes:" in about and "events calendar" in about
    # Each listing the town reads, with its own address.
    # The council's is read for what the city's other listings don't have (fallback).
    assert "City Council meetings, agendas, and minutes the city&#39;s other listings don&#39;t have:" in about or \
        "City Council meetings, agendas, and minutes the city's other listings don't have:" in about
    assert "title_1=City+Council" in about and "title_1=School+Committee" in about
    page = (somerville_site / "meetings" / "2026-10-19-school-committee" / "index.html").read_text()
    assert "City events calendar<" in page
    assert "Minutes haven&#39;t been posted on the" in page or "Minutes haven't been posted on the" in page
    august = (somerville_site / "meetings" / "2026-08-31-school-committee" / "index.html").read_text()
    assert "cfMSuzjnEfM" in august


# ---- The list layout (since November 2026) ----------------------------------------------------

def listed() -> dict:
    """The meetings of a page in the list layout (tests/fixtures/meetingdocs_list_page.html), by id."""
    page = (FIXTURES / "meetingdocs_list_page.html").read_text()
    return {m["id"]: m for m in meetingdocs.to_meetings(meetingdocs.parse_listing(page, PAGE), SETTINGS)[0]}


def test_the_list_layout_gives_each_documents_label_type_and_posting():
    page = (FIXTURES / "meetingdocs_list_page.html").read_text()
    regular = next(e for e in meetingdocs.parse_listing(page, PAGE)
                   if e["id"] == "2026-12-07-school-committee-regular-meeting")
    amended = regular["documents"][0]
    assert amended["label"] == "Amended Agenda- Regular School Committee Meeting 12-7-2026"
    assert amended["type"] == "Agenda" and amended["posted"] == "2026-12-04T11:08"
    assert amended["file"] == "Amended Regular SC Agenda 12-7-26.pdf"
    assert amended["url"].startswith("https://s3.amazonaws.com/somervillema-live/")


def test_the_list_layout_picks_the_newest_agenda_never_the_call_and_the_minutes_and_recording():
    meetings = listed()
    assert meetings["2026-12-07-school-committee-regular-meeting"]["agenda"]["label"].startswith("Amended Agenda-")
    # Minutes posted two months after the meeting, under the clerk's own label.
    october = meetings["2026-10-05-school-committee-regular-meeting"]
    assert october["minutes"]["label"] == "Meeting Minutes" and october["minutes"]["posted"] == "2026-12-03T11:11"
    assert october["agenda"]["label"].startswith("School Committee Agenda for the week of October")
    assert meetings["2026-11-02-school-committee-regular-meeting"]["video"] == {"video_id": "sHAl2zXdP30"}
    # The week's "Call and Agenda" is no meeting's agenda.
    assert "agenda" not in meetings.get("2026-12-09-school-committee-executive-session", {})


@pytest.mark.parametrize("label, url, kind", [
    ("Meeting Minutes", "https://x.example/m.pdf", "Minutes"),
    ("Minutes- Special Meeting of the Whole 8-10-26", "https://x.example/m.pdf", "Minutes"),
    ("Regular Meeting Video Recording", "https://x.example/v", "Video Recording"),
    ("Long Range Planning", "https://www.youtube.com/watch?v=sHAl2zXdP30", "Video Recording"),
    ("Agenda", "https://x.example/a.pdf", "Agenda"),
    ("Meeting Notice", "https://x.example/n.pdf", "Meeting Notice"),
    ("Superintendent Remarks", "https://x.example/r.pdf", ""),
    ("Agendas and Packet", "https://x.example/a.pdf", "Agenda"),
    ("Agenda - Approval of Minutes", "https://x.example/a.pdf", "Agenda"),
    ("Meeting Recordings", "https://x.example/v", "Video Recording"),
])
def test_a_documents_type_from_its_label(label, url, kind):
    assert meetingdocs.document_type(label, url) == kind


def test_links_in_a_layout_this_reader_doesnt_know_are_reported():
    # Neither fixture's layout leaves a cell's links unread.
    for page in [*pages(), (FIXTURES / "meetingdocs_list_page.html").read_text()]:
        assert not any(e.get("unread_documents") for e in meetingdocs.parse_listing(page, PAGE))
    row = ('<tbody><tr><td class="views-field-field-event-date">Mon, 12/07/2026 - 7:00pm</td>'
           '<td class="views-field views-field-title"><a href="/events/2026/12/07/x">School Committee Regular Meeting</a></td>'
           '<td class="views-field views-field-field-event-documents"><div class="new-layout">'
           '<a href="https://x.example/a.pdf">Agenda</a></div></td></tr></tbody>')
    assert meetingdocs.parse_listing(row, PAGE)[0]["unread_documents"] is True


def test_a_run_lists_the_events_it_couldnt_read(config, tmp_path):
    row = ('<tbody><tr><td class="views-field-field-event-date">Mon, 10/19/2026 - 7:00pm</td>'
           '<td class="views-field views-field-title"><a href="/events/2026/10/19/x">School Committee Regular Meeting</a></td>'
           '<td class="views-field views-field-field-event-documents"><div class="new-layout">'
           '<a href="https://x.example/a.pdf">Agenda</a></div></td></tr></tbody>')
    status = fetch_meetingdocs_meetings.run(config, FakeCity([row]), tmp_path, now=NOW)
    assert status["unread_documents"] == ["2026-10-19-x"]


def test_a_link_whose_href_isnt_first_is_read():
    cell = ('<ul class="event-document-list"><li><a class="doc" target="_blank" href="https://x.example/a.pdf">'
            'Agenda</a><div class="doc-posted-time">Mon, 12/07/2026 - 3:54pm</div></li></ul>')
    assert meetingdocs.documents(cell, PAGE)[0]["url"] == "https://x.example/a.pdf"


# ---- A stretch with no documents, judged by the town's own history ------------------------------

def event(day, docs=()):
    return {"date": day, "title": "School Committee Regular Meeting", "documents": list(docs)}


def test_no_documents_across_more_events_than_the_history_makes_likely():
    regular = [{"date": "2026-06-01", "agendas": [{}]}] * 9 + [{"date": "2026-06-02"}]
    # Nine in ten meetings had a document: two events with none could be chance, three can't (0.1^3 < 1%).
    assert documents_missing.documents_missing([event("2026-11-02"), event("2026-11-16")], regular, "2026-12-08") is None
    found = documents_missing.documents_missing([event(d) for d in ("2026-11-02", "2026-11-16", "2026-12-07")],
                                                regular, "2026-12-08")
    assert found == {"events": 3, "needed": 3, "rate": 0.9}
    # A board that posts for one meeting in four needs a long quiet stretch (0.75^17 < 1%).
    sparse = [{"date": "2026-06-01", "minutes": [{}]}] + [{"date": "2026-06-02"}] * 3
    assert documents_missing.documents_missing([event(f"2026-11-{d:02d}") for d in range(1, 17)], sparse,
                                               "2026-12-08") is None
    assert documents_missing.documents_missing([event(f"2026-11-{d:02d}") for d in range(1, 18)], sparse,
                                               "2026-12-08")["needed"] == 17


def test_a_document_anywhere_or_no_history_says_nothing():
    regular = [{"date": "2026-06-01", "agendas": [{}]}] * 4
    events = [event(d) for d in ("2026-11-02", "2026-11-16", "2026-12-07")]
    assert documents_missing.documents_missing(events + [event("2026-12-21", [{"type": "Agenda"}])], regular,
                                               "2026-12-08") is None
    assert documents_missing.documents_missing(events, [], "2026-12-08") is None
    # Upcoming events don't count: their documents aren't due.
    assert documents_missing.documents_missing([event("2026-12-14")] * 5, regular, "2026-12-08") is None


def test_a_run_with_documents_missing_fails_with_its_own_kind(config, tmp_path, monkeypatch, capsys):
    # The fixture's history has a document for half its meetings, and lists three past events: at 30%, three are
    # enough to tell (at 1%, seven would be).
    monkeypatch.setattr(documents_missing, "MISSING_CHANCE", 0.3)
    fetch_meetingdocs_meetings.run(config, FakeCity(), tmp_path, now=NOW)
    blank = [re.sub(r'<td[^>]*event-documents.*?</td>', '<td class="views-field-field-event-documents"></td>',
                    page, flags=re.S) for page in pages()]
    status = fetch_meetingdocs_meetings.run(config, FakeCity(blank), tmp_path, now=NOW)
    assert status["documents_missing"]["events"] >= status["documents_missing"]["needed"]
    # The history ends at the last run that read documents.
    assert status["documents_seen_at"] == NOW.isoformat(timespec="seconds")
    noted = tmp_path / "failed"
    monkeypatch.setenv(http.FAILED_SOURCES_ENV, str(noted))
    monkeypatch.setattr(meeting_reader, "load_config", lambda town: config)
    monkeypatch.setattr(meeting_reader, "vendor_client", lambda *a, **k: FakeCity(blank))
    monkeypatch.setattr(sys, "argv", ["x", "--data", str(tmp_path)])
    assert fetch_meetingdocs_meetings.main() == 1
    assert noted.read_text().split("\t")[2] == "documents_missing"
    assert update.error_kind(False, [], [], sources=[{"table": "meetingdocs_meetings", "kind": "documents_missing"}]) == (
        "documents_missing", None)
    assert alerts.kind_text("documents_missing").startswith("lists meetings but none of their documents")
