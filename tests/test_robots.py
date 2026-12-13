"""Each host's robots.txt, read by the client for its Crawl-delay alone (pipeline/robots.py, pipeline/http.py),
without the network."""

from types import SimpleNamespace

import pytest
import requests

from pipeline import http, robots
from pipeline.http import PoliteClient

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


def server(files, monkeypatch):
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


def test_crawl_delay_is_read_from_the_star_group():
    assert robots.parse(CIVICPLUS).crawl_delay == 10
    assert robots.parse(FINALSITE).crawl_delay == 5
    assert robots.parse(SEECLICKFIX).crawl_delay == 15
    assert robots.parse("User-agent: *\nDisallow: /\n").crawl_delay is None


def test_a_group_for_publick_comes_before_the_star_group():
    text = "User-agent: *\nCrawl-delay: 30\n\nUser-agent: Publick\nDisallow: /private/\nCrawl-delay: 2\n"
    assert robots.parse(text).crawl_delay == 2
    # Another crawler's group isn't ours.
    assert robots.parse("User-agent: Baiduspider\nCrawl-delay: 9\n").crawl_delay is None


def test_only_publicks_own_product_token_names_its_group():
    star = "User-agent: *\nCrawl-delay: 7\n\n"
    # An empty line, or a fragment of the name, isn't Publick's group.
    for other in ("User-agent:\nCrawl-delay: 1\n", "User-agent: p\nCrawl-delay: 1\n", "User-agent: lick\nCrawl-delay: 1\n"):
        assert robots.parse(star + other).crawl_delay == 7
    assert robots.parse(star + "User-agent: Publick/1.0\nCrawl-delay: 1\n").crawl_delay == 1


def test_a_sitemap_line_doesnt_end_a_group():
    rules = robots.parse("User-agent: *\nSitemap: https://x.gov/s.xml\nUser-agent: other\nCrawl-delay: 4\n")
    assert rules.crawl_delay == 4


def test_a_page_robots_txt_disallows_is_read_all_the_same(monkeypatch):
    c, asked, _ = server({"www.example.gov": (200, CIVICPLUS), "district.example.org": (200, FINALSITE)}, monkeypatch)
    assert c.get("https://www.example.gov/admin/users?key=secret").status_code == 200
    assert c.get("https://district.example.org/fs/elements/1").status_code == 200
    everything = robots.parse("User-agent: publick\nDisallow: /\n")
    assert everything.crawl_delay is None
    c2, _, _ = server({"www.example.gov": (200, "User-agent: publick\nDisallow: /\n")}, monkeypatch)
    assert c2.get("https://www.example.gov/AgendaCenter").status_code == 200
    # The file is read once a host.
    c.get("https://www.example.gov/AgendaCenter")
    assert asked.count("https://www.example.gov/robots.txt") == 1
    assert "https://www.example.gov/admin/users?key=secret" in asked


def test_crawl_delay_is_waited_when_longer_than_the_clients(monkeypatch):
    c, _, slept = server({"www.example.gov": (200, CIVICPLUS)}, monkeypatch)
    c.delay = 3
    c.get("https://www.example.gov/a")
    c.get("https://www.example.gov/b")
    assert slept and max(slept) > 9


def test_a_missing_or_refused_file_gives_no_crawl_delay(monkeypatch):
    c, _, _ = server({"a.example.org": (404, ""), "b.example.org": (403, "Just a moment...")}, monkeypatch)
    assert c.get("https://a.example.org/x").status_code == 200
    assert c.get("https://b.example.org/x").status_code == 200
    assert c._robots["https://a.example.org"][1].crawl_delay is None


@pytest.mark.parametrize("answer", [(503, ""), requests.ConnectionError("down"), requests.ConnectTimeout("slow"),
                                    requests.ReadTimeout("slow")])
def test_an_unreadable_file_blocks_nothing_and_isnt_retried(monkeypatch, answer):
    c, asked, slept = server({"www.example.gov": answer}, monkeypatch)
    assert c.get("https://www.example.gov/meetings").status_code == 200
    assert c.get("https://www.example.gov/agenda.pdf").status_code == 200
    assert asked.count("https://www.example.gov/robots.txt") == 1 and slept == []
    rules = c._robots["https://www.example.gov"][1]
    assert rules.unreachable and "couldn't be read" in rules.unreachable and rules.crawl_delay is None


def test_a_429_has_its_wait_kept_for_the_machine_and_blocks_nothing(monkeypatch, tmp_path):
    c, asked, _ = server({"www.example.gov": (429, "", {"Retry-After": "120"})}, monkeypatch)
    c.limiter = http.HostLimiter(tmp_path)
    held = []
    monkeypatch.setattr(c.limiter, "hold", lambda host, seconds: held.append((host, seconds)))
    assert c.get("https://www.example.gov/meetings").status_code == 200
    assert held == [("www.example.gov", 120)]
    assert asked.count("https://www.example.gov/robots.txt") == 1
    # Without a limiter to keep it, the client waits it itself.
    c, _, slept = server({"www.example.gov": (429, "", {"Retry-After": "120"})}, monkeypatch)
    assert c.get("https://www.example.gov/meetings").status_code == 200
    assert 120 in slept


def test_too_many_redirects_gives_no_crawl_delay(monkeypatch):
    c, _, _ = server({"www.example.gov": requests.TooManyRedirects("loop")}, monkeypatch)
    assert c.get("https://www.example.gov/meetings").status_code == 200
    assert not c._robots["https://www.example.gov"][1].unreachable


def test_a_byte_order_mark_and_a_long_file(monkeypatch):
    assert robots.parse("﻿User-agent: *\nCrawl-delay: 3").crawl_delay == 3
    assert robots.parse(robots.decode(b"\xef\xbb\xbfUser-agent: *\nCrawl-delay: 3")).crawl_delay == 3
    # Past MAX_BYTES of the answer, not read.
    big = b"User-agent: *\n" + b"#" * (2 * robots.MAX_BYTES) + b"\nCrawl-delay: 9\n"
    c, _, _ = server({"www.example.gov": (200, big)}, monkeypatch)
    assert c.get("https://www.example.gov/a").status_code == 200
    assert c._robots["https://www.example.gov"][1].crawl_delay is None


def test_a_documented_api_doesnt_have_its_robots_txt_read(monkeypatch):
    c, asked, slept = server({"seeclickfix.com": (200, SEECLICKFIX)}, monkeypatch)
    assert c.get("https://seeclickfix.com/open311/v2/77/requests.json").status_code == 200
    # Not even read: no Crawl-delay applies.
    assert asked == ["https://seeclickfix.com/open311/v2/77/requests.json"] and slept == []


def test_exceptions_match_a_host_and_path():
    assert robots.exception_for("seeclickfix.com", "/open311/v2/77/requests.json")
    assert robots.exception_for("API.BLS.GOV", "/publicAPI/v2/timeseries/data/")
    assert robots.exception_for("seeclickfix.com", "/issues/1") is None
    assert robots.exception_for("notseeclickfix.com", "/open311/") is None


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
    assert limiter.robots("https://www.example.gov")[1].crawl_delay == 10
    # Another scheme or port is another file.
    assert robots.key("http://www.example.gov/a") != robots.key("https://www.example.gov/a")
    assert robots.key("https://www.example.gov:8443/a") == "https://www.example.gov:8443"


def test_an_unreadable_answer_kept_too_long_is_read_again(monkeypatch):
    c, asked, _ = server({"www.example.gov": (503, "")}, monkeypatch)
    c.get("https://www.example.gov/a")
    read, rules = c._robots["https://www.example.gov"]
    c._robots["https://www.example.gov"] = (read - robots.KEEP_UNREACHABLE - 1, rules)
    c.get("https://www.example.gov/a")
    assert asked.count("https://www.example.gov/robots.txt") == 2


def test_a_kept_file_from_before_has_its_crawl_delay_read(monkeypatch, tmp_path):
    """A file kept on the machine in the old shape, with its rules, still gives its Crawl-delay and blocks nothing."""
    limiter = http.HostLimiter(tmp_path)
    path = limiter._robots_file("https://www.example.gov")
    path.parent.mkdir(parents=True)
    path.write_text('{"read": %f, "rules": {"rules": [[false, "/"]], "crawl_delay": 6.0, "unreachable": null, '
                    '"failure": null, "status": null, "own": true}}' % http.time.time())
    c, asked, _ = server({}, monkeypatch)
    c.limiter = limiter
    assert c.get("https://www.example.gov/a").status_code == 200
    assert asked == ["https://www.example.gov/a"] and c._robots["https://www.example.gov"][1].crawl_delay == 6.0


def respond(request, status, body=b"", headers=None):
    r = requests.Response()
    r.status_code, r.url, r.request, r._content, r._content_consumed = status, request.url, request, body, True
    r.headers.update(headers or {})
    r.raw = SimpleNamespace(release_conn=lambda: None, close=lambda: None)
    return r


def test_a_redirect_to_another_hosts_disallowed_path_is_followed_with_its_crawl_delay(monkeypatch):
    """Through a real session: a link that redirects to another host's disallowed path is followed there, and that
    host's Crawl-delay is waited."""
    slept = []
    monkeypatch.setattr(http.time, "sleep", slept.append)
    sent = []

    def send(self, request, **kwargs):
        sent.append(request.url)
        if request.url.endswith("/robots.txt"):
            text = b"User-agent: *\nDisallow: /private/\nCrawl-delay: 4\n" if "files." in request.url else b""
            return respond(request, 200, text)
        if request.url == "https://www.city.gov/doc":
            return respond(request, 301, headers={"Location": "https://files.vendor.com/private/doc.pdf"})
        return respond(request, 200, b"pdf")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    c = PoliteClient("test", delay=0)
    assert c.get("https://www.city.gov/doc").content == b"pdf"
    assert "https://files.vendor.com/robots.txt" in sent and sent[-1] == "https://files.vendor.com/private/doc.pdf"
    assert c._robots["https://files.vendor.com"][1].crawl_delay == 4 and slept and max(slept) > 3


def test_a_body_that_breaks_off_blocks_nothing_and_every_answer_is_closed(monkeypatch):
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
    assert c.get("https://cut.example.gov/a").status_code == 200
    assert c.get("https://down.example.gov/a").status_code == 200
    assert closed == ["https://cut.example.gov/robots.txt", "https://down.example.gov/robots.txt"]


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
    assert c.get("https://www.example.gov/a").status_code == 200
    # Still the good copy's Crawl-delay, not "couldn't be read".
    assert c._robots[key][1].crawl_delay == 10
    assert not limiter.robots(key)[1].unreachable


def test_a_bad_kept_file_is_read_again(tmp_path):
    limiter = http.HostLimiter(tmp_path)
    path = limiter._robots_file("https://www.example.gov")
    path.parent.mkdir(parents=True)
    path.write_text('{"read": 1e12, "rules": []}')
    assert limiter.robots("https://www.example.gov") is None


def test_a_request_after_this_ones_isnt_spaced_as_its_later_hop(monkeypatch):
    c, _, _ = server({"www.example.gov": (200, "")}, monkeypatch)
    c.get("https://www.example.gov/a")
    assert c._sending is None


def test_a_robots_txt_asking_past_the_cap_stops_the_request_and_the_host(monkeypatch):
    c, asked, slept = server({"www.example.gov": (503, "", {"Retry-After": "86400"}),
                              "www.other.gov": (200, "")}, monkeypatch)
    with pytest.raises(http.RateLimited) as e:
        c.get("https://www.example.gov/meetings")
    assert e.value.status == 503 and asked == ["https://www.example.gov/robots.txt"] and slept == []
    with pytest.raises(http.RateLimited):
        c.get("https://www.example.gov/agenda.pdf")
    assert asked == ["https://www.example.gov/robots.txt"]
    assert c.get("https://www.other.gov/meetings").status_code == 200
