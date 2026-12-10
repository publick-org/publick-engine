"""Each host's robots.txt, obeyed by the client (pipeline/robots.py, pipeline/http.py), without the network."""

from types import SimpleNamespace

import pytest

from pipeline import http, robots
from pipeline.http import PoliteClient, RobotsDisallowed

# The shapes of real files: a CivicPlus city site's, a Finalsite district's, SeeClickFix's, and one that names
# another crawler first.
CIVICPLUS = """User-agent: *
Crawl-delay: 10
Disallow: /admin/
Disallow: /Search?
Allow: /Search?searchPhrase=
"""
FINALSITE = """User-agent: *
Crawl-delay: 5
Disallow: /fs/
Allow: /fs/resource-manager/view/
Disallow: /calendar2$
"""
SEECLICKFIX = """User-agent: Baiduspider
Disallow: /

User-agent: *
Crawl-delay: 15
Disallow: /*.json$
"""


@pytest.fixture(autouse=True)
def robots_on(monkeypatch):
    monkeypatch.setenv(http.ROBOTS_ENV, "on")


def server(files, monkeypatch, pages=None):
    """A client whose server answers robots.txt from `files` ({host: (status, text)}, or an exception to raise),
    and any other page 200; the addresses asked and the sleeps taken."""
    asked, slept = [], []
    monkeypatch.setattr(http.time, "sleep", slept.append)
    c = PoliteClient("test", delay=0)

    def get(url, timeout, **kwargs):
        asked.append(url)
        host = url.split("/")[2]
        if url.endswith("/robots.txt"):
            answer = files[host]
            if isinstance(answer, Exception):
                raise answer
            return SimpleNamespace(status_code=answer[0], text=answer[1], headers={})
        return SimpleNamespace(status_code=200, text="ok", headers={}, content=b"ok")
    c.session = SimpleNamespace(get=get)
    return c, asked, slept


def test_rules_longest_match_wins_and_allow_wins_a_tie():
    rules = robots.parse(CIVICPLUS)
    assert rules.allows("/AgendaCenter") and not rules.allows("/admin/x")
    assert not rules.allows("/Search?q=1") and rules.allows("/Search?searchPhrase=council")
    assert rules.crawl_delay == 10
    tie = robots.parse("User-agent: *\nDisallow: /a\nAllow: /a\n")
    assert tie.allows("/a")


def test_wildcards_and_end_anchor():
    rules = robots.parse(SEECLICKFIX)
    assert not rules.allows("/open311/v2/77/requests.json") and rules.allows("/open311/v2/77/requests.json?page=2")
    assert rules.allows("/api/v2/issues") and rules.crawl_delay == 15
    finalsite = robots.parse(FINALSITE)
    assert not finalsite.allows("/calendar2") and finalsite.allows("/calendar2/~board")
    assert finalsite.allows("/fs/resource-manager/view/abc") and not finalsite.allows("/fs/elements/1")


def test_a_group_for_publick_comes_before_the_star_group():
    text = "User-agent: *\nDisallow: /\n\nUser-agent: Publick\nDisallow: /private/\nCrawl-delay: 2\n"
    rules = robots.parse(text)
    assert rules.allows("/meetings") and not rules.allows("/private/x") and rules.crawl_delay == 2
    # Another crawler's group isn't ours.
    assert robots.parse("User-agent: Baiduspider\nDisallow: /\n").allows("/anything")


def test_percent_escapes_compare_equal():
    rules = robots.parse("User-agent: *\nDisallow: /~joe/\n")
    assert not rules.allows("/%7Ejoe/index.html")


def test_a_disallowed_page_isnt_asked_and_says_why(monkeypatch):
    c, asked, _ = server({"www.example.gov": (200, CIVICPLUS)}, monkeypatch)
    with pytest.raises(RobotsDisallowed) as e:
        c.get("https://www.example.gov/admin/users?key=secret")
    assert e.value.kind == http.ROBOTS_KIND and "disallows /admin/" in str(e.value) and "secret" not in str(e.value)
    assert asked == ["https://www.example.gov/robots.txt"]
    # The file is read once a host.
    c.get("https://www.example.gov/AgendaCenter")
    assert asked == ["https://www.example.gov/robots.txt", "https://www.example.gov/AgendaCenter"]


def test_crawl_delay_is_waited_when_longer_than_the_clients(monkeypatch):
    c, _, slept = server({"www.example.gov": (200, CIVICPLUS)}, monkeypatch)
    c.delay = 3
    c.get("https://www.example.gov/a")
    c.get("https://www.example.gov/b")
    assert slept and max(slept) > 9


def test_a_missing_or_refused_file_allows_everything(monkeypatch):
    c, asked, _ = server({"a.example.org": (404, ""), "b.example.org": (403, "Just a moment...")}, monkeypatch)
    assert c.get("https://a.example.org/x").status_code == 200
    assert c.get("https://b.example.org/x").status_code == 200


def test_an_unreadable_file_disallows_everything_after_retries(monkeypatch):
    c, asked, slept = server({"www.example.gov": (503, "")}, monkeypatch)
    with pytest.raises(RobotsDisallowed) as e:
        c.get("https://www.example.gov/meetings")
    assert "couldn't be read (HTTP 503)" in str(e.value)
    assert asked.count("https://www.example.gov/robots.txt") == c.retries + 1 and 10 in slept
    import requests
    c, _, _ = server({"www.example.gov": requests.ConnectionError("down")}, monkeypatch)
    with pytest.raises(RobotsDisallowed):
        c.get("https://www.example.gov/meetings")


def test_a_documented_api_isnt_held_to_robots_txt(monkeypatch):
    c, asked, slept = server({"seeclickfix.com": (200, SEECLICKFIX)}, monkeypatch)
    assert c.get("https://seeclickfix.com/open311/v2/77/requests.json").status_code == 200
    # Not even read: neither its rules nor its Crawl-delay apply.
    assert asked == ["https://seeclickfix.com/open311/v2/77/requests.json"] and slept == []


def test_a_linked_source_keeps_the_crawl_delay(monkeypatch):
    c, asked, slept = server({"portland.community.highbond.com": (200, "User-agent: *\nDisallow: /\nCrawl-delay: 4\n")},
                             monkeypatch)
    url = "https://portland.community.highbond.com/Services/MeetingsService.svc/meetings"
    c.get(url)
    c.get(url)
    assert asked[0].endswith("/robots.txt") and max(slept) > 3
    with pytest.raises(RobotsDisallowed):
        c.get("https://portland.community.highbond.com/Portal/Other")


def test_exceptions_match_by_platform_not_town():
    assert robots.exception_for("worcesterma.primegov.com", "/api/v2/PublicPortal/ListUpcomingMeetings").kind == "linked"
    assert robots.exception_for("www.anydistrict.k12.ma.us", "/portal/svc/ContentItemSvc.asmx/GetItemList")
    assert robots.exception_for("example.org", "/meetings") is None
    assert robots.exception_for("notprimegov.com", "/api/v2/PublicPortal/") is None


def test_an_api_post_that_reads_its_own_errors_skips_robots(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = PoliteClient("test", delay=0)
    asked = []
    c.session = SimpleNamespace(post=lambda url, json, timeout: asked.append(url) or SimpleNamespace(
        status_code=200, headers={}, text=""))
    c.post("https://api.example.com/v1/generate", {"a": 1})
    assert asked == ["https://api.example.com/v1/generate"]


def test_off_reads_no_robots_txt(monkeypatch):
    monkeypatch.setenv(http.ROBOTS_ENV, "off")
    c, asked, _ = server({}, monkeypatch)
    c.get("https://www.example.gov/admin/")
    assert asked == ["https://www.example.gov/admin/"]


def test_a_very_long_crawl_delay_is_capped(monkeypatch):
    c, _, _ = server({"slow.example.org": (200, "User-agent: *\nCrawl-delay: 3600\n")}, monkeypatch)
    c.get("https://slow.example.org/a")
    assert c._robots["slow.example.org"].crawl_delay == robots.MAX_CRAWL_DELAY
