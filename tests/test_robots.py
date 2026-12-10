"""Each host's robots.txt, obeyed by the client (pipeline/robots.py, pipeline/http.py), without the network."""

from types import SimpleNamespace

import pytest
import requests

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


def robots_answer(status, text, headers=None):
    body = text.encode() if isinstance(text, str) else text
    return SimpleNamespace(status_code=status, headers=headers or {},
                           iter_content=lambda size: (body[i:i + size] for i in range(0, len(body), size)))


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
            return robots_answer(*answer)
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


def test_an_unreadable_file_disallows_everything_after_retries_as_the_hosts_own_error(monkeypatch):
    c, asked, slept = server({"www.example.gov": (503, "")}, monkeypatch)
    with pytest.raises(http.FetchError) as e:
        c.get("https://www.example.gov/meetings")
    # A host that's down fails as it would have, not as a robots refusal, so an outage is still one in the alerts.
    assert "couldn't be read (HTTP 503)" in str(e.value) and e.value.kind == "http" and e.value.status == 503
    assert not isinstance(e.value, RobotsDisallowed)
    assert asked.count("https://www.example.gov/robots.txt") == c.retries + 1 and 10 in slept
    c, _, _ = server({"www.example.gov": requests.ConnectionError("down")}, monkeypatch)
    with pytest.raises(http.FetchError) as e:
        c.get("https://www.example.gov/meetings")
    assert e.value.kind == "connection"
    c, _, _ = server({"www.example.gov": requests.Timeout("slow")}, monkeypatch)
    with pytest.raises(http.FetchError) as e:
        c.get("https://www.example.gov/meetings")
    assert e.value.kind == "timeout"


def test_a_429_is_waited_and_retried_not_taken_as_allowing(monkeypatch):
    c, asked, slept = server({"www.example.gov": (429, "", {"Retry-After": "120"})}, monkeypatch)
    with pytest.raises(http.FetchError) as e:
        c.get("https://www.example.gov/meetings")
    assert e.value.status == 429 and 120 in slept
    assert asked.count("https://www.example.gov/robots.txt") == c.retries + 1


def test_too_many_redirects_allows_everything(monkeypatch):
    c, _, _ = server({"www.example.gov": requests.TooManyRedirects("loop")}, monkeypatch)
    assert c.get("https://www.example.gov/meetings").status_code == 200


def test_a_byte_order_mark_and_a_long_file(monkeypatch):
    assert not robots.parse("\ufeffUser-agent: *\nDisallow: /").allows("/x")
    assert not robots.parse(robots.decode(b"\xef\xbb\xbfUser-agent: *\nDisallow: /")).allows("/x")
    big = b"User-agent: *\nDisallow: /a\n" + b"#" * (2 * robots.MAX_BYTES) + b"\nDisallow: /b\n"
    c, _, _ = server({"www.example.gov": (200, big)}, monkeypatch)
    with pytest.raises(RobotsDisallowed):
        c.get("https://www.example.gov/a")
    # Past MAX_BYTES, not read.
    assert c.get("https://www.example.gov/b").status_code == 200


def test_only_publicks_own_product_token_names_its_group():
    star = "User-agent: *\nDisallow: /private\n\n"
    # An empty line, or a fragment of the name, isn't Publick's group.
    for other in ("User-agent:\nAllow: /\n", "User-agent: p\nAllow: /\n", "User-agent: lick\nAllow: /\n"):
        assert not robots.parse(star + other).allows("/private")
    own = robots.parse(star + "User-agent: Publick/1.0\nDisallow: /mine\n")
    assert own.own and own.allows("/private") and not own.allows("/mine")


def test_a_sitemap_line_doesnt_end_a_group():
    rules = robots.parse("User-agent: *\nSitemap: https://x.gov/s.xml\nUser-agent: other\nDisallow: /x\n")
    assert not rules.allows("/x")


def test_escaped_wildcards_are_characters_and_length_is_decoded():
    assert not robots.matches("/a%2Ab", "/aXXb") and robots.matches("/a%2Ab", "/a*b")
    assert robots.matches("/a%24", "/a$b")
    # "/~x" and "/%7Ex" are the same length: allow wins the tie.
    assert robots.parse("User-agent: *\nDisallow: /%7Ex\nAllow: /~x\n").allows("/~x")


def test_a_documented_api_isnt_held_to_robots_txt(monkeypatch):
    c, asked, slept = server({"seeclickfix.com": (200, SEECLICKFIX)}, monkeypatch)
    assert c.get("https://seeclickfix.com/open311/v2/77/requests.json").status_code == 200
    # Not even read: neither its rules nor its Crawl-delay apply.
    assert asked == ["https://seeclickfix.com/open311/v2/77/requests.json"] and slept == []


def test_a_linked_source_never_overrides_a_group_that_names_publick(monkeypatch):
    c, _, _ = server({"portland.community.highbond.com": (200, "User-agent: publick\nDisallow: /\n")}, monkeypatch)
    with pytest.raises(RobotsDisallowed):
        c.get("https://portland.community.highbond.com/Services/MeetingsService.svc/meetings")


def test_a_platforms_path_on_any_host_matches_in_any_case():
    assert robots.exception_for("www.city.gov", "/portals/0/agenda.pdf")
    assert robots.exception_for("www.city.gov", "/Portals/0/agenda.pdf")
    assert robots.exception_for("www.city.gov", "/portalsx") is None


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
    assert c._robots["https://slow.example.org"][1].crawl_delay == robots.MAX_CRAWL_DELAY


def test_a_file_read_is_kept_for_the_machines_other_processes(monkeypatch, tmp_path):
    limiter = http.HostLimiter(tmp_path)
    reads = []
    for _ in range(2):
        c, asked, _ = server({"www.example.gov": (200, CIVICPLUS)}, monkeypatch)
        c.limiter = limiter
        c.get("https://www.example.gov/a")
        reads += [u for u in asked if u.endswith("/robots.txt")]
    assert reads == ["https://www.example.gov/robots.txt"]
    # Another scheme or port is another file.
    assert robots.key("http://www.example.gov/a") != robots.key("https://www.example.gov/a")
    assert robots.key("https://www.example.gov:8443/a") == "https://www.example.gov:8443"


def test_a_file_kept_too_long_is_read_again(monkeypatch, tmp_path):
    c, asked, _ = server({"www.example.gov": (503, "")}, monkeypatch)
    c.retries = 0
    with pytest.raises(http.FetchError):
        c.get("https://www.example.gov/a")
    read, rules = c._robots["https://www.example.gov"]
    c._robots["https://www.example.gov"] = (read - robots.KEEP_UNREACHABLE - 1, rules)
    with pytest.raises(http.FetchError):
        c.get("https://www.example.gov/a")
    assert asked.count("https://www.example.gov/robots.txt") == 2


def respond(request, status, body=b"", headers=None):
    r = requests.Response()
    r.status_code, r.url, r.request, r._content, r._content_consumed = status, request.url, request, body, True
    r.headers.update(headers or {})
    r.raw = SimpleNamespace(release_conn=lambda: None, close=lambda: None)
    return r


def test_each_hop_of_a_redirect_is_checked_against_its_own_hosts_robots_txt(monkeypatch):
    """Through a real session: a link that redirects to another host's disallowed path isn't followed there."""
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    sent = []

    def send(self, request, **kwargs):
        sent.append(request.url)
        if request.url.endswith("/robots.txt"):
            text = b"User-agent: *\nDisallow: /private/\n" if "files." in request.url else b""
            return respond(request, 200, text)
        if request.url == "https://www.city.gov/doc":
            return respond(request, 301, headers={"Location": "https://files.vendor.com/private/doc.pdf"})
        return respond(request, 200, b"pdf")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    c = PoliteClient("test", delay=0)
    with pytest.raises(RobotsDisallowed):
        c.get("https://www.city.gov/doc")
    assert "https://files.vendor.com/robots.txt" in sent
    assert "https://files.vendor.com/private/doc.pdf" not in sent


def test_a_body_that_breaks_off_is_an_unanswered_read_and_every_answer_is_closed(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = PoliteClient("test", delay=0)
    closed = []

    def broken(size):
        raise requests.exceptions.ChunkedEncodingError("cut off")
        yield b""

    def get(url, timeout, **kwargs):
        if url.endswith("/robots.txt"):
            status = 503 if "down." in url else 200
            return SimpleNamespace(status_code=status, headers={}, iter_content=broken,
                                   close=lambda: closed.append(url))
        return SimpleNamespace(status_code=200, text="ok", headers={}, content=b"ok")
    c.session = SimpleNamespace(get=get)
    with pytest.raises(http.FetchError) as e:
        c.get("https://cut.example.gov/a")
    assert e.value.kind == "connection" and not isinstance(e.value, RobotsDisallowed)
    with pytest.raises(http.FetchError):
        c.get("https://down.example.gov/a")
    assert closed.count("https://cut.example.gov/robots.txt") == c.retries + 1
    assert closed.count("https://down.example.gov/robots.txt") == c.retries + 1


def test_a_failed_read_again_keeps_the_good_copy_and_doesnt_overwrite_the_machines(monkeypatch, tmp_path):
    limiter = http.HostLimiter(tmp_path)
    c, _, _ = server({"www.example.gov": (200, CIVICPLUS)}, monkeypatch)
    c.limiter = limiter
    c.get("https://www.example.gov/a")
    key = "https://www.example.gov"
    read, rules = limiter.robots(key)
    limiter.keep_robots(key, read - robots.KEEP - 1, rules)
    c, _, _ = server({"www.example.gov": (503, "")}, monkeypatch)
    c.limiter = limiter
    with pytest.raises(RobotsDisallowed):
        c.get("https://www.example.gov/admin/")  # Still the good copy's rules, not "couldn't be read".
    assert c.get("https://www.example.gov/a").status_code == 200
    assert not limiter.robots(key)[1].unreachable


def test_a_bad_kept_file_is_read_again(monkeypatch, tmp_path):
    limiter = http.HostLimiter(tmp_path)
    path = limiter._robots_file("https://www.example.gov")
    path.parent.mkdir(parents=True)
    path.write_text('{"read": 1e12, "rules": []}')
    assert limiter.robots("https://www.example.gov") is None


def test_a_request_after_this_ones_isnt_checked_as_its_later_hop(monkeypatch):
    c, _, _ = server({"www.example.gov": (200, "")}, monkeypatch)
    c.get("https://www.example.gov/a")
    assert c._sending is None
