"""Each body's members looked for on its own page (pipeline/check_officials.py), and the network's
issue of what to look at (pipeline/network.py officials). Offline: pages are made up here."""

import copy
import json
from datetime import datetime, timedelta

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import check_officials, network
from pipeline.http import BROWSER_CHECK_KIND, BROWSER_CHECKS_ENV, BrowserCheck, FetchError, NetworkBlock

NOW = datetime(2026, 11, 9, 7, 0, tzinfo=TZ)
COUNCIL = "https://city.example/council"
SCHOOL = "https://schools.example/committee"


def town(**school):
    return {"slug": "example", "site": {"user_agent": "test", "timezone": "America/New_York"},
            "officials": {"checked": "2026-11-01", "next_election": "2027-11-02", "bodies": [
                {"name": "Mayor", "url": COUNCIL, "members": [{"name": "Morgan Example", "seat": "Mayor"}]},
                {"name": "City Council", "url": COUNCIL, "members": [
                    {"name": "Jacqueline \"Nikki\" O'Toole", "seat": "Ward 1"},
                    {"name": "David P. “D.J.” Beauregard, Jr.", "seat": "Ward 2"},
                    {"name": "Bryce Kaw-uh", "seat": "Ward 3"},
                    {"name": "José Núñez", "seat": "At-large"}]},
                {"name": "School Committee", "url": SCHOOL, "members": [
                    {"name": "Riley Example", "seat": "At-large"}, {"name": "Casey Sample", "seat": "At-large"}],
                 **school},
                {"name": "Board of Assessors", "members": [{"name": "Not Checked", "seat": "Appointed"}]}]}}


class Pages:
    def __init__(self, pages: dict):
        self.pages = pages
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return FakeResponse(page.encode())


COUNCIL_PAGE = """<html><head><script>var names = ["Somebody Else"];</script></head><body>
<h1>City Council</h1><p>Mayor Morgan Example</p><ul><li>Nikki O&rsquo;Toole, Ward 1</li>
<li>D.J. Beauregard, Ward 2</li><li>Bryce Kaw-uh, Ward 3</li><li>Jose Nunez, At-large</li></ul></body></html>"""


def no_browser(url, user_agent):
    return None


@pytest.mark.parametrize("name, expected", [
    ("Jacqueline \"Nikki\" O'Toole", "o'toole"),
    ("David P. “D.J.” Beauregard, Jr.", "beauregard"),
    ("Laura Sanchez-Parkinson", "sanchez-parkinson"),
    ("Domenic J. Sarno", "sarno"),
    ("Edward Sapienza III", "sapienza"),
])
def test_a_member_is_looked_for_by_surname(name, expected):
    assert check_officials.surname(name) == expected


@pytest.mark.parametrize("name, page", [
    ("Lizsandra Paneto Gullon", "Board Member Lizandra Paneto"),
    ("Amanda Grady Sexton", "Councilor Amanda Sexton"),
    ("Crystal Marie De Jesus Lara", "Student Representative Crystal De Jesus"),
])
def test_a_page_may_give_one_of_two_surnames(name, page):
    assert check_officials.named(name, check_officials.plain(page))


def test_a_particle_is_part_of_the_surname_not_a_name_of_its_own():
    assert check_officials.surnames("Gregory Del Rosario") == ["rosario"]
    assert not check_officials.named("Gregory Del Rosario", check_officials.plain("Del Taco on Main Street"))


def test_a_pages_photos_name_members_in_their_alt_text():
    text = check_officials.page_text('<img src="a.png" alt="Chair Dorian Rave"><img alt=\'Board Member Vallejo\' src="b.png">')
    assert check_officials.named("Dorian Rave", text) and check_officials.named("Ana Vallejo", text)


def test_a_surname_counts_only_as_a_word_of_its_own():
    text = check_officials.page_text("<p>Councilor Boyerson and Mr. Dexter-Smith</p>")
    assert not check_officials.named("Dan Boyer", text) and not check_officials.named("Dana Dexter", text)
    assert check_officials.named("Dana Dexter-Smith", text)


def test_every_member_named_is_no_lead(tmp_path):
    client = Pages({COUNCIL: COUNCIL_PAGE, SCHOOL: "<p>Riley Example (chair) and Casey Sample</p>"})
    result = check_officials.run(town(), client, tmp_path, NOW, browser=no_browser)
    assert [b["name"] for b in result["bodies"]] == ["Mayor", "City Council", "School Committee"]
    assert check_officials.leads(result) == []
    # The council's page, shared with the mayor, is read once; a body without a url isn't checked.
    assert client.urls == [COUNCIL, SCHOOL]
    saved = json.loads((tmp_path / check_officials.RESULT_FILE).read_text())
    assert saved["checked_at"] == "2026-11-09T07:00:00-05:00" and saved["bodies"][1]["missing"] == []


def test_a_member_the_page_doesnt_name_a_page_that_names_none_and_one_that_cant_be_read(tmp_path):
    client = Pages({COUNCIL: COUNCIL_PAGE.replace("Bryce Kaw-uh", "Avery Newcomer"),
                    SCHOOL: "<p>Our school committee meets monthly.</p>"})
    result = check_officials.run(town(), client, tmp_path, NOW, browser=no_browser)
    assert check_officials.leads(result) == [
        {"name": "City Council", "url": COUNCIL, "missing": ["Bryce Kaw-uh"]},
        {"name": "School Committee", "url": SCHOOL, "none": True}]
    # The council's page can't be read: what its last read found stands, and it isn't a lead itself...
    client = Pages({COUNCIL: FetchError(f"{COUNCIL}: HTTP 403", 403), SCHOOL: "<p>Riley Example, Casey Sample</p>"})
    later = NOW + timedelta(days=1)
    result = check_officials.run(town(), client, tmp_path, later, force=True, browser=no_browser)
    assert check_officials.leads(result) == [{"name": "City Council", "url": COUNCIL, "missing": ["Bryce Kaw-uh"]}]
    council = result["bodies"][1]
    assert council["error"] == f"{COUNCIL}: HTTP 403" and council["failing_since"] == later.isoformat()
    assert council["read_at"] == NOW.isoformat()
    # ...until it has failed for a week running, tried again by each daily run.
    for day in range(2, 9):
        result = check_officials.run(town(), client, tmp_path, NOW + timedelta(days=day), browser=no_browser)
        assert "skipped" not in result
    assert check_officials.leads(result) == [
        {"name": "Mayor", "url": COUNCIL, "error": f"{COUNCIL}: HTTP 403", "since": later.isoformat()},
        {"name": "City Council", "url": COUNCIL, "error": f"{COUNCIL}: HTTP 403", "since": later.isoformat()}]
    # Read again: the lead is what the page says now.
    client.pages[COUNCIL] = COUNCIL_PAGE
    result = check_officials.run(town(), client, tmp_path, NOW + timedelta(days=9), browser=no_browser)
    assert check_officials.leads(result) == [] and not any("failing_since" in b for b in result["bodies"])


def test_a_page_that_cant_be_read_is_tried_again_the_next_day_not_the_next_week(tmp_path):
    client = Pages({COUNCIL: FetchError(f"{COUNCIL}: timed out"), SCHOOL: "<p>Riley Example, Casey Sample</p>"})
    config = town()
    first = check_officials.run(config, client, tmp_path, NOW, browser=no_browser)
    # Never read: nothing to lead by yet, and not a lead until a week has passed.
    assert check_officials.leads(first) == []
    assert "skipped" in check_officials.run(config, client, tmp_path, NOW + timedelta(hours=12), browser=no_browser)
    client.pages[COUNCIL] = COUNCIL_PAGE
    result = check_officials.run(config, client, tmp_path, NOW + timedelta(hours=20), browser=no_browser)
    assert "skipped" not in result and check_officials.leads(result) == []
    # Every page read: weekly again.
    assert "skipped" in check_officials.run(config, client, tmp_path, NOW + timedelta(days=2), browser=no_browser)


def test_a_check_saved_before_failures_were_dated_counts_from_that_check(tmp_path):
    (tmp_path / check_officials.RESULT_FILE).write_text(json.dumps({"checked_at": NOW.isoformat(), "bodies": [
        {"name": "Mayor", "url": COUNCIL, "members": ["Morgan Example"], "error": f"{COUNCIL}: timed out"}]}))
    assert check_officials.leads(json.loads((tmp_path / check_officials.RESULT_FILE).read_text())) == []
    client = Pages({COUNCIL: FetchError(f"{COUNCIL}: timed out"), SCHOOL: "<p>Riley Example, Casey Sample</p>"})
    result = check_officials.run(town(), client, tmp_path, NOW + timedelta(days=1), browser=no_browser)
    assert result["bodies"][0]["failing_since"] == NOW.isoformat()
    result = check_officials.run(town(), client, tmp_path, NOW + timedelta(days=7), browser=no_browser)
    # The council, not in the older check, counts from its own first failure.
    assert [(lead["name"], lead["since"]) for lead in check_officials.leads(result)] == [("Mayor", NOW.isoformat())]


def test_a_page_whose_names_come_from_its_scripts_is_read_in_a_browser(tmp_path):
    client = Pages({COUNCIL: COUNCIL_PAGE, SCHOOL: '<div id="app"></div><script src="members.js"></script>'})
    asked = []

    def browser(url, user_agent):
        asked.append(url)
        return check_officials.plain("School Committee: Riley Example, Casey Sample")

    result = check_officials.run(town(), client, tmp_path, NOW, browser=browser)
    assert asked == [SCHOOL] and check_officials.leads(result) == []
    assert [b["read"] for b in result["bodies"]] == ["page", "page", "browser"]


def test_the_browser_opens_collapsed_sections_and_reads_photos_alt_text(tmp_path):
    """As Apptegy's sites do: the members' section loads what's in it only once it's opened."""
    pytest.importorskip("playwright.sync_api")
    page = tmp_path / "members.html"
    page.write_text("""<!doctype html><html><body><main>
<button aria-expanded="false" onclick="this.setAttribute('aria-expanded', 'true');
  document.getElementById('list').textContent = 'Riley Example, Chair';">Members</button>
<div id="list"></div><img src="data:," alt="Board Member Casey Sample">
<a href="https://elsewhere.example/" aria-expanded="false">Another site</a></main></body></html>""")
    try:
        text = check_officials.rendered(page.as_uri(), "test")
    except FetchError as e:
        pytest.skip(f"no browser to run: {e}")
    assert check_officials.named("Riley Example", text) and check_officials.named("Casey Sample", text)


def test_incoming_members_are_looked_for_once_they_take_office(tmp_path):
    incoming = {"incoming": {"takes_office": "2026-11-09", "members": [
        {"name": "Riley Example", "seat": "At-large"}, {"name": "Harper Newcomer", "seat": "At-large"}]}}
    client = Pages({COUNCIL: COUNCIL_PAGE, SCHOOL: "<p>Riley Example, Casey Sample</p>"})
    result = check_officials.run(town(**incoming), client, tmp_path, NOW - timedelta(days=1), browser=no_browser)
    assert check_officials.leads(result) == []
    result = check_officials.run(town(**incoming), client, tmp_path, NOW, browser=no_browser)
    assert check_officials.leads(result) == [{"name": "School Committee", "url": SCHOOL, "missing": ["Harper Newcomer"]}]


def test_checked_weekly_and_again_once_the_list_or_a_page_changes(tmp_path):
    client = Pages({COUNCIL: COUNCIL_PAGE, SCHOOL: "<p>Riley Example</p>"})
    config = town()
    check_officials.run(config, client, tmp_path, NOW, browser=no_browser)
    assert "skipped" in check_officials.run(config, client, tmp_path, NOW + timedelta(days=6), browser=no_browser)
    assert "skipped" not in check_officials.run(config, client, tmp_path, NOW + timedelta(days=7), browser=no_browser)
    # A person records the change: the list is checked on the next run, and the lead goes.
    fixed = copy.deepcopy(config)
    fixed["officials"]["bodies"][2]["members"].pop()
    result = check_officials.run(fixed, client, tmp_path, NOW + timedelta(days=8), browser=no_browser)
    assert "skipped" not in result and check_officials.leads(result) == []
    moved = copy.deepcopy(fixed)
    moved["officials"]["bodies"][2]["url"] = "https://schools.example/members"
    client.pages["https://schools.example/members"] = "<p>Riley Example</p>"
    assert "skipped" not in check_officials.run(moved, client, tmp_path, NOW + timedelta(days=9), browser=no_browser)


def record(root, folder, officials=None, finished="2026-11-09T12:00:00+00:00"):
    data = root / "towns" / folder / "data"
    data.mkdir(parents=True)
    (data.parent / "config").mkdir()
    (data.parent / "config" / f"{folder.split('-')[0]}.toml").write_text("")
    run = {"town": folder.split("-")[0], "folder": folder, "finished_at": finished}
    if officials is not None:
        run["officials"] = officials
    (data / network.RUN_RECORD).write_text(json.dumps(run))


def test_the_network_lists_every_towns_leads_in_one_issue(tmp_path):
    record(tmp_path, "beverly-ma", {"checked_at": "2026-11-09T07:00:00-05:00", "leads": [
        {"name": "School Committee", "url": SCHOOL, "none": True}]})
    record(tmp_path, "manchester-nh", {"checked_at": "2026-11-08T07:00:00-05:00", "leads": [
        {"name": "Board of Mayor and Aldermen", "url": COUNCIL, "missing": ["Bryce Kaw-uh", "Dan Goonan"]},
        {"name": "Board of School Committee", "url": SCHOOL, "missing": [f"Member {i}" for i in range(1, 8)]}]})
    record(tmp_path, "central-falls-ri", {"checked_at": "2026-11-09T07:00:00-05:00", "leads": [
        {"name": "City Council", "url": "https://cf.example", "error": "https://cf.example: HTTP 403",
         "since": "2026-11-02T07:00:00-05:00"}]})
    record(tmp_path, "gloucester-ma", {"checked_at": "2026-11-09T07:00:00-05:00", "leads": []})
    record(tmp_path, "salem-ma")
    text = network.officials_text(tmp_path)
    assert text.startswith("3 of the network's towns have officials to look at")
    assert f"| manchester-nh | Board of Mayor and Aldermen | Bryce Kaw-uh, Dan Goonan | [page]({COUNCIL}) | 2026-11-08 |" in text
    assert "| Member 1, Member 2, Member 3, Member 4, Member 5, and 2 more |" in text
    assert f"| beverly-ma | School Committee | (names none of its members) | [page]({SCHOOL}) | 2026-11-09 |" in text
    assert "| central-falls-ri | City Council | (couldn't be read since 2026-11-02: https://cf.example: HTTP 403) |" in text
    assert "Not checked yet: 1 towns: salem-ma." in text
    # Nothing to look at: no text, and the workflow closes the issue.
    for name in ("beverly-ma", "manchester-nh", "central-falls-ri"):
        (tmp_path / "towns" / name / "data" / network.RUN_RECORD).unlink()
    assert network.officials_text(tmp_path) == ""


def test_a_towns_run_record_keeps_its_officials_leads(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert network.officials_leads(data) is None
    (data / check_officials.RESULT_FILE).write_text(json.dumps({"checked_at": "2026-11-09T07:00:00-05:00", "bodies": [
        {"name": "School Committee", "url": SCHOOL, "members": ["Riley Example"], "read": "page", "missing": []},
        {"name": "City Council", "url": COUNCIL, "members": ["A B", "C D"], "read": "page", "missing": ["C D"]}]}))
    assert network.officials_leads(data) == {"checked_at": "2026-11-09T07:00:00-05:00",
                                             "leads": [{"name": "City Council", "url": COUNCIL, "missing": ["C D"]}]}


CHALLENGE_PAGE = """<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>
<noscript>Enable JavaScript and cookies to continue</noscript>
<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script></body></html>"""


class BrowserAnswer:
    """What a Playwright Response gives screen(): the browser's answer to the page's address."""

    def __init__(self, status: int, text: str, headers: dict | None = None):
        self.status, self.headers, self._text = status, headers or {}, text

    def text(self):
        return self._text


def test_a_browser_check_in_the_browsers_answer_is_the_readers_browser_check(tmp_path, monkeypatch):
    noted = tmp_path / "browser-checks"
    monkeypatch.setenv(BROWSER_CHECKS_ENV, str(noted))
    with pytest.raises(BrowserCheck) as e:
        check_officials.screen(SCHOOL + "?page=1", BrowserAnswer(403, CHALLENGE_PAGE, {"cf-mitigated": "challenge"}))
    assert e.value.kind == BROWSER_CHECK_KIND and not isinstance(e.value, NetworkBlock) and e.value.status == 403
    assert str(e.value) == f"{SCHOOL}: answered with a browser check in a browser"
    # Not the step's refusal: the host answered the reader, and its other pages are still read.
    assert not noted.exists()


def test_a_normal_answer_in_the_browser_is_read():
    check_officials.screen(SCHOOL, BrowserAnswer(200, "<p>Just a moment, the members are below.</p>"))
    check_officials.screen(SCHOOL, None)


def test_a_browser_check_in_a_browser_is_held_for_a_week_and_the_last_read_kept(tmp_path):
    client = Pages({COUNCIL: COUNCIL_PAGE, SCHOOL: '<div id="app"></div>'})
    shown = check_officials.plain("School Committee: Riley Example, Casey Sample")
    first = check_officials.run(town(), client, tmp_path, NOW, browser=lambda url, user_agent: shown)
    opened = []

    def checked(url, user_agent):
        opened.append(url)
        check_officials.screen(url, BrowserAnswer(403, CHALLENGE_PAGE, {"cf-mitigated": "challenge"}))

    met = NOW + timedelta(days=7)
    result = check_officials.run(town(), client, tmp_path, met, browser=checked)
    school = result["bodies"][2]
    assert school["error_kind"] == BROWSER_CHECK_KIND and "browser check" in school["error"]
    assert school["held_until"] == (met + timedelta(days=check_officials.HOLD_DAYS)).isoformat()
    assert school["missing"] == [] and school["read_at"] == first["checked_at"]
    assert "error_kind" not in result["bodies"][0] and check_officials.leads(result) == []
    # Tried again the next day, as a page that can't be read is: the browser isn't opened, the page still refused.
    result = check_officials.run(town(), client, tmp_path, met + timedelta(days=1), browser=checked)
    assert opened == [SCHOOL] and result["bodies"][2]["error_kind"] == BROWSER_CHECK_KIND
    assert result["bodies"][2]["held_until"] == school["held_until"]
    assert result["bodies"][2]["failing_since"] == met.isoformat()
    # Once the hold ends, it's opened again.
    result = check_officials.run(town(), client, tmp_path, met + timedelta(days=7), browser=lambda url, ua: shown)
    assert "error" not in result["bodies"][2] and "held_until" not in result["bodies"][2]


@pytest.fixture
def site():
    """A local site: /challenge answers as Cloudflare's browser check does, /members with the members."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            challenge = self.path.startswith("/challenge")
            body = (CHALLENGE_PAGE if challenge else "<p>Riley Example, Casey Sample</p>").encode()
            self.send_response(403 if challenge else 200)
            if challenge:
                self.send_header("cf-mitigated", "challenge")
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_the_browser_stops_at_a_browser_check_and_reads_a_normal_page(site):
    pytest.importorskip("playwright.sync_api")
    try:
        text = check_officials.rendered(site + "/members", "test")
    except FetchError as e:
        pytest.skip(f"no browser to run: {e}")
    assert check_officials.named("Riley Example", text)
    with pytest.raises(BrowserCheck) as e:
        check_officials.rendered(site + "/challenge?x=1", "test")
    assert e.value.kind == BROWSER_CHECK_KIND and e.value.status == 403
    # The host and path, as the reader says one.
    assert str(e.value).startswith("http://127.0.0.1/challenge: answered with a browser check")


def test_a_list_of_officials_in_a_pdf_is_read_from_its_text(tmp_path):
    """A body whose url is a PDF (a city's list of its elected officials) is looked for in the PDF's text."""
    class PdfPages(Pages):
        def get(self, url):
            if url == SCHOOL:
                self.urls.append(url)
                return FakeResponse((FIXTURES / "malden_minutes.pdf").read_bytes())
            return super().get(url)

    config = town()
    config["officials"]["bodies"][2]["members"] = [{"name": "Jadeane Sica", "seat": "At-large"},
                                                   {"name": "Ari Taylor", "seat": "At-large"},
                                                   {"name": "Casey Sample", "seat": "At-large"}]
    result = check_officials.run(config, PdfPages({COUNCIL: COUNCIL_PAGE}), tmp_path, NOW, browser=no_browser)
    school = next(b for b in result["bodies"] if b["name"] == "School Committee")
    assert school["read"] == "pdf" and school["missing"] == ["Casey Sample"]


def test_a_pdf_with_no_text_is_the_bodys_error_not_a_page_naming_none(tmp_path):
    from pipeline import pdftext

    class ScanPages(Pages):
        def get(self, url):
            if url == SCHOOL:
                self.urls.append(url)
                # A header after a line break, as some servers send it; no text layer.
                return FakeResponse(b"\r\n" + (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes())
            return super().get(url)

    assert pdftext.plain_text((FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()) == ""
    opened = []
    result = check_officials.run(town(), ScanPages({COUNCIL: COUNCIL_PAGE}), tmp_path, NOW,
                                 browser=lambda url, agent: opened.append(url))
    school = next(b for b in result["bodies"] if b["name"] == "School Committee")
    assert school["error_kind"] == "pdf" and "no text" in school["error"] and SCHOOL not in opened
