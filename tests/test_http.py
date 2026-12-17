"""The polite HTTP client's retries (pipeline/http.py), without the network."""

import json
import os
import socket
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from pipeline import http
from pipeline.http import FetchError, PoliteClient, retry_after

NOW = datetime(2026, 10, 21, 7, 27, 0, tzinfo=timezone.utc)


def client(responses, monkeypatch):
    """A client whose server answers with each (status, headers) in turn, and the sleeps it took."""
    slept = []
    monkeypatch.setattr(http.time, "sleep", slept.append)
    c = PoliteClient("test", delay=0)
    answers = iter(responses)
    c.session = SimpleNamespace(get=lambda url, timeout: SimpleNamespace(
        status_code=(a := next(answers))[0], headers=a[1] if len(a) > 1 else {}, text=""))
    return c, slept


def test_retry_after_in_seconds_or_as_a_date():
    assert retry_after("120") == 120
    assert retry_after("3600") == http.MAX_RETRY_AFTER
    assert retry_after("Wed, 21 Oct 2026 07:28:00 GMT", NOW) == 60
    assert retry_after("Wed, 21 Oct 2026 07:00:00 GMT", NOW) == 0  # already past
    assert retry_after("") is None and retry_after("soon") is None


def test_a_server_error_is_tried_again_and_a_missing_page_isnt(monkeypatch):
    c, slept = client([(503,), (200,)], monkeypatch)
    assert c.get("https://example.org").status_code == 200 and slept == [10] and c.request_count == 2
    c, slept = client([(404,), (200,)], monkeypatch)
    with pytest.raises(FetchError) as e:
        c.get("https://example.org")
    assert e.value.status == 404 and slept == []


def test_a_short_links_location_is_read_with_a_head_request(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = PoliteClient("test", delay=0)
    asked = []
    target = "https://files-backend.assets.thrillshare.com/documents/asset/uploaded_file/4049/Sbsd/x/Minutes.pdf"
    c.session = SimpleNamespace(head=lambda url, timeout, allow_redirects: asked.append((url, allow_redirects)) or
                                SimpleNamespace(status_code=301, headers={"Location": target}))
    assert c.location("https://aptg.co/Lj5CdR") == target
    assert asked == [("https://aptg.co/Lj5CdR", False)]
    # A relative Location is read against the link; a link that doesn't redirect has none.
    c.session.head = lambda url, timeout, allow_redirects: SimpleNamespace(status_code=302, headers={"Location": "/f"})
    assert c.location("https://aptg.co/abc") == "https://aptg.co/f"
    c.session.head = lambda url, timeout, allow_redirects: SimpleNamespace(status_code=200, headers={})
    assert c.location("https://aptg.co/abc") is None


def test_a_host_that_refuses_head_is_asked_with_a_get_not_followed(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = PoliteClient("test", delay=0)
    gets = []
    c.session = SimpleNamespace(
        head=lambda url, timeout, allow_redirects: SimpleNamespace(status_code=405, headers={}, text=""),
        get=lambda url, timeout, allow_redirects: gets.append(allow_redirects) or SimpleNamespace(
            status_code=301, headers={"Location": "https://example.org/a.pdf"}))
    assert c.location("https://aptg.co/abc") == "https://example.org/a.pdf" and gets == [False]


def test_a_json_post_is_retried_as_a_get_is(monkeypatch):
    slept, sent = [], []
    monkeypatch.setattr(http.time, "sleep", slept.append)
    c = PoliteClient("test", delay=0)
    answers = iter([500, 200])
    c.session = SimpleNamespace(post=lambda url, json, timeout: sent.append(json) or SimpleNamespace(
        status_code=next(answers), headers={}, text=""))
    assert c.post_json("https://example.org/svc", {"parentId": "1"}).status_code == 200
    assert sent == [{"parentId": "1"}] * 2 and slept == [10] and c.request_count == 2


def test_the_longer_of_retry_after_and_the_backoff_is_waited(monkeypatch):
    c, slept = client([(429, {"Retry-After": "45"}), (429, {"Retry-After": "5"}), (200,)], monkeypatch)
    c.get("https://example.org")
    assert slept == [45, 30]


def test_it_gives_up_after_its_retries(monkeypatch):
    c, slept = client([(503,)] * 4, monkeypatch)
    with pytest.raises(FetchError) as e:
        c.get("https://example.org")
    assert e.value.status == 503 and slept == [10, 30, 90]


# APIv2's listing, as fetch_311 paces it: its own interval, and a cool-down once refused.
LISTING = http.Lane("/api/v2/issues", interval=8.0, cooldown=6 * 3600)
LIST_URL = "https://seeclickfix.com/api/v2/issues?request_types=1&per_page=1&page=1"
ONE_URL = "https://seeclickfix.com/api/v2/issues/123"


class Server:
    """Answers each request with (status, headers) from answer(url), and keeps the URLs asked."""

    def __init__(self, answer):
        self.answer, self.urls, self.headers = answer, [], {}

    def get(self, url, timeout):
        self.urls.append(url)
        status, headers = self.answer(url)
        return SimpleNamespace(status_code=status, headers=headers, text="")


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves only when the code sleeps."""
    now = [1000.0]
    monkeypatch.setattr(http.time, "time", lambda: now[0])
    monkeypatch.setattr(http.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(http.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


def town(rate_dir, answer, limiter=True):
    """One town's fetch: its own process and client, sharing the machine's rate files."""
    c = PoliteClient("test", delay=3.2, lanes=(LISTING,), limiter=http.HostLimiter(rate_dir) if limiter else None)
    c.session = Server(answer)
    return c


def ok(url):
    return 200, {}


def test_a_refused_listing_is_left_alone_by_every_process_until_its_cool_down_ends(tmp_path, clock):
    """A 403 on the listing is a refusal: the other towns' processes don't ask it again until the
    cool-down ends, and their lookups go on meanwhile."""
    blocked = lambda url: (403, {}) if "/issues?" in url else (200, {})
    town_a, town_b = town(tmp_path, blocked), town(tmp_path, blocked)
    with pytest.raises(http.Refused) as e:
        town_a.get(LIST_URL)
    # Said without the query, which may carry a key.
    assert e.value.status == 403 and str(e.value) == "seeclickfix.com/api/v2/issues: HTTP 403"
    with pytest.raises(http.Refused):
        town_b.get(LIST_URL)
    assert town_b.session.urls == []
    assert town_b.get(ONE_URL).status_code == 200
    clock[0] += LISTING.cooldown - 60
    with pytest.raises(http.Refused):
        town_b.get(LIST_URL)
    # The cool-down over, the listing is asked again.
    clock[0] += 61
    town_b.session = Server(ok)
    assert town_b.get(LIST_URL).status_code == 200 and len(town_b.session.urls) == 1


def test_a_403_on_one_request_is_not_a_refused_listing(tmp_path, clock):
    """A lookup's 403 is that request made private: an error of its own, and the listing goes on."""
    c = town(tmp_path, lambda url: (403, {}) if "/issues/" in url else (200, {}))
    with pytest.raises(FetchError) as e:
        c.get(ONE_URL)
    assert e.value.status == 403 and not isinstance(e.value, http.Refused)
    assert town(tmp_path, ok).get(LIST_URL).status_code == 200


def test_the_listing_honours_retry_after_and_is_refused_only_once_the_retries_are_spent(tmp_path, clock):
    answers = iter([(429, {"Retry-After": "120"}), (200, {})])
    c = town(tmp_path, lambda url: next(answers))
    start = clock[0]
    assert c.get(LIST_URL).status_code == 200 and clock[0] - start >= 120
    assert town(tmp_path, ok).get(LIST_URL).status_code == 200  # not refused
    c = town(tmp_path, lambda url: (429, {"Retry-After": "60"}))
    with pytest.raises(http.Refused) as e:
        c.get(LIST_URL)
    assert e.value.status == 429 and len(c.session.urls) == 4
    other = town(tmp_path, ok)
    with pytest.raises(http.Refused):
        other.get(LIST_URL)
    # A server error after every retry is an error, not a refusal.
    c = town(tmp_path / "other", lambda url: (503, {}))
    with pytest.raises(FetchError) as e:
        c.get(LIST_URL)
    assert e.value.status == 503 and not isinstance(e.value, http.Refused)
    assert town(tmp_path / "other", ok).get(LIST_URL).status_code == 200


def test_the_listing_keeps_its_own_longer_interval_across_processes(tmp_path, clock):
    """Listing requests from any process are LISTING.interval apart; a lookup waits only the
    host's delay, after either."""
    a, b = town(tmp_path, ok), town(tmp_path, ok)
    a.get(LIST_URL)
    start = clock[0]
    b.get(ONE_URL)
    assert clock[0] - start == pytest.approx(3.2)
    b.get(LIST_URL)
    assert clock[0] - start == pytest.approx(8.0)
    a.get(ONE_URL)
    assert clock[0] - start == pytest.approx(11.2)


def test_without_a_limiter_the_client_keeps_the_lane_itself(clock):
    c = town(None, lambda url: (403, {}) if "/issues?" in url else (200, {}), limiter=False)
    c.get(ONE_URL)
    with pytest.raises(http.Refused):
        c.get(LIST_URL)
    start = clock[0]
    c.session.answer = ok
    with pytest.raises(http.Refused):
        c.get(LIST_URL)
    assert len([u for u in c.session.urls if "/issues?" in u]) == 1
    clock[0] += LISTING.cooldown
    c.get(LIST_URL)
    c.get(LIST_URL)
    assert clock[0] - start == pytest.approx(LISTING.cooldown + LISTING.interval)


def challenge(status, monkeypatch, headers=None, text="<title>Just a moment...</title>"):
    """A client whose server answers every request with a browser check."""
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = PoliteClient("test", delay=0)
    c.session = SimpleNamespace(get=lambda url, timeout: SimpleNamespace(
        status_code=status, headers=headers or {}, text=text))
    return c


@pytest.mark.parametrize("status,headers", [(503, {}), (403, {}), (429, {}), (403, {"cf-mitigated": "challenge"})])
def test_a_browser_check_is_asked_for_once_and_raised(status, headers, monkeypatch, tmp_path):
    noted = tmp_path / "checks"
    monkeypatch.setenv(http.BROWSER_CHECKS_ENV, str(noted))
    c = challenge(status, monkeypatch, headers, text="" if headers else "<title>Just a moment...</title>")
    with pytest.raises(http.BrowserCheck, match="answered with a browser check") as e:
        c.get("https://example.org/meetings?key=secret")
    assert c.request_count == 1 and e.value.status == status and isinstance(e.value, FetchError)
    # Noted for the step that ran it, without the query.
    assert noted.read_text() == "https://example.org/meetings\n" and "secret" not in str(e.value)


def test_a_check_is_raised_where_its_note_cant_be_written(monkeypatch, tmp_path):
    monkeypatch.setenv(http.BROWSER_CHECKS_ENV, str(tmp_path / "missing" / "checks"))
    with pytest.raises(http.BrowserCheck):
        challenge(503, monkeypatch).get("https://example.org")


def test_an_ordinary_503_is_still_tried_again(monkeypatch):
    monkeypatch.delenv(http.BROWSER_CHECKS_ENV, raising=False)
    c = challenge(503, monkeypatch, text="Service Unavailable")
    with pytest.raises(FetchError) as e:
        c.get("https://example.org")
    assert not isinstance(e.value, http.BrowserCheck) and c.request_count == c.retries + 1


def test_a_page_notes_its_sites_platform_and_a_browser_check_doesnt(monkeypatch, tmp_path):
    """For the daily alert's causes: the last platform a host's pages showed, kept for when it stops answering."""
    noted = tmp_path / "platforms"
    monkeypatch.setenv(http.PLATFORMS_ENV, str(noted))
    c = PoliteClient("test", delay=0)
    pages = iter([
        SimpleNamespace(status_code=200, headers={"content-type": "text/html; charset=utf-8"},
                        text='<script src="https://resources.finalsite.net/x.js"></script>'),
        SimpleNamespace(status_code=200, headers={"content-type": "application/pdf"},
                        text="resources.finalsite.net"),
        SimpleNamespace(status_code=403, headers={"cf-mitigated": "challenge"}, text="Just a moment..."),
    ])
    c.session = SimpleNamespace(get=lambda url, timeout: next(pages))
    c.get("https://www.district.org/board")
    c.get("https://files.district.org/a.pdf")
    with pytest.raises(http.BrowserCheck):
        c.get("https://www.other.org/board")
    assert noted.read_text() == "www.district.org\tFinalsite\n"


def test_a_get_with_a_query_and_headers_keeps_them_out_of_its_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    noted = tmp_path / "errors"
    monkeypatch.setenv(http.FETCH_ERRORS_ENV, str(noted))
    asked = []
    answers = iter([(200, "{}"), (403, '{"error": "quota"}')])

    def get(url, timeout, **kwargs):
        asked.append((url, kwargs))
        status, text = next(answers)
        return SimpleNamespace(status_code=status, headers={}, text=text, content=text.encode())
    c = PoliteClient("test", delay=0)
    c.session = SimpleNamespace(get=get)
    c.get("https://api.example/v1/items", params={"id": "a"}, headers={"x-api-key": "secret"})
    assert asked == [("https://api.example/v1/items", {"params": {"id": "a"}, "headers": {"x-api-key": "secret"}})]
    with pytest.raises(FetchError) as raised:
        c.get("https://api.example/v1/items", params={"id": "b"}, headers={"x-api-key": "secret"})
    # The error keeps the server's answer, and no part of the query or the key.
    assert raised.value.status == 403 and raised.value.body == '{"error": "quota"}'
    assert "secret" not in str(raised.value) and "id=" not in str(raised.value)
    assert "secret" not in noted.read_text() and "id=" not in noted.read_text()


def test_a_post_to_an_api_is_sent_once_and_its_error_answered(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: pytest.fail("waited"))
    sent = []
    answers = iter([SimpleNamespace(status_code=503, headers={}, text='{"error": "busy"}'),
                    SimpleNamespace(status_code=200, headers={}, text="{}")])
    c = PoliteClient("test", delay=0)
    c.session = SimpleNamespace(post=lambda url, json, timeout, **kw: sent.append((json, timeout, kw)) or next(answers))
    # An error is the caller's to read, and isn't asked again by the client.
    assert c.post("https://api.example/v1/ask", json={"q": 1}, headers={"x-api-key": "k"}, timeout=600).status_code == 503
    assert sent == [({"q": 1}, 600, {"headers": {"x-api-key": "k"}})]
    assert c.post("https://api.example/v1/ask", json={"q": 2}).status_code == 200 and c.request_count == 2


def test_a_post_that_gets_no_answer_is_an_error(monkeypatch):
    import requests
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    c = PoliteClient("test", delay=0)

    def post(url, json, timeout, **kw):
        raise requests.ConnectionError("dropped")
    c.session = SimpleNamespace(post=post)
    with pytest.raises(FetchError, match="dropped") as raised:
        c.post("https://api.example/v1/ask", json={})
    assert raised.value.kind == "connection" and c.request_count == 1


def test_an_api_that_reads_its_errors_is_never_taken_for_a_refusal(monkeypatch, tmp_path):
    """A POST's answer is the API's own, whatever words are in it: a 503 saying "Just a moment..." is the caller's to
    read, not a browser check noted or held, and a host held for another step's browser check is still asked."""
    noted = tmp_path / "checks"
    monkeypatch.setenv(http.BROWSER_CHECKS_ENV, str(noted))
    # A hold that ends a week from now, whenever the test runs.
    until = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(timespec="seconds")
    monkeypatch.setenv(http.BROWSER_CHECK_HOLD_ENV, json.dumps(
        {"api.example": {"since": "2026-12-01", "until": until}}))
    c = PoliteClient("test", delay=0)
    c.session = SimpleNamespace(post=lambda url, json, timeout, **kw: SimpleNamespace(
        status_code=503, headers={}, text="Just a moment... the model is busy"))
    assert c.post("https://api.example/v1/ask", json={}).status_code == 503
    assert not noted.exists()
    with pytest.raises(http.BrowserCheck):
        c.get("https://api.example/page")


def gate_runner(answers=None):
    """A stand-in for the gate's command: each call (command line), and per vendor an exit status (0 by default) or
    an exception to raise."""
    calls = []

    def run(cmd, timeout=None):
        calls.append(cmd)
        answer = (answers or {}).get(cmd[-2], 0) if cmd[-3] == "acquire" else 0
        if isinstance(answer, BaseException):
            raise answer
        return SimpleNamespace(returncode=answer)
    return run, calls


def gated(monkeypatch, answers=None):
    run, calls = gate_runner(answers)
    gate = http.VendorGate(["gate"], runner=run)
    monkeypatch.setattr(http, "_GATE", [gate])
    return gate, calls


def test_no_gate_without_its_setting_or_outside_a_step_or_in_a_dry_run(monkeypatch):
    monkeypatch.delenv(http.DRY_RUN_ENV, raising=False)
    for command, step, dry in ((None, "Fetch meetings", None), ("gate", None, None), ("gate", "Fetch meetings", "1")):
        monkeypatch.setattr(http, "_GATE", [])
        for name, value in ((http.VENDOR_GATE_ENV, command), (http.STEP_ENV, step), (http.DRY_RUN_ENV, dry)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        assert http.vendor_gate() is None
    c, _ = client([(200,)], monkeypatch)
    assert c.get("https://example.org").status_code == 200


def test_a_steps_gate_is_made_once_with_a_holder_of_its_own(monkeypatch):
    monkeypatch.setattr(http, "_GATE", [])
    monkeypatch.setenv(http.VENDOR_GATE_ENV, "gate --table slots")
    monkeypatch.setenv(http.STEP_ENV, "Fetch meetings")
    monkeypatch.delenv(http.DRY_RUN_ENV, raising=False)
    gate = http.vendor_gate()
    assert gate.command == ["gate", "--table", "slots"] and http.vendor_gate() is gate
    # The host and process id, which repeat across containers, and a part no other process has.
    assert gate.holder.startswith(f"{socket.gethostname()}:{os.getpid()}:")
    assert gate.holder != http.VendorGate(["gate"]).holder


def test_a_process_takes_a_vendors_turn_once_and_lets_it_go_at_its_end(monkeypatch):
    gate, calls = gated(monkeypatch)
    c, _ = client([(200,), (200,), (200,)], monkeypatch)
    for url in ("https://www.salem.gov/a", "https://WWW.Salem.gov/b", "https://other.example.org/"):
        assert c.get(url).status_code == 200
    me = gate.holder
    assert calls == [["gate", "acquire", "www.salem.gov", me], ["gate", "acquire", "other.example.org", me]]
    gate.release_all()
    assert calls[2:] == [["gate", "release", "other.example.org", me], ["gate", "release", "www.salem.gov", me]]
    assert gate.held == set()


def test_a_client_of_one_service_takes_that_services_turn(monkeypatch):
    gate, calls = gated(monkeypatch)
    c, _ = client([(200,), (200,)], monkeypatch)
    c.vendor = "Google Drive"
    for url in ("https://docs.google.com/a", "https://drive.google.com/b"):
        c.get(url)
    assert calls == [["gate", "acquire", "google-drive", gate.holder]]


@pytest.mark.parametrize("answer,said,kind", [
    (75, "no turn free at this vendor within the wait", http.VENDOR_BUSY_KIND),
    # The gate failing isn't the vendor busy: a worker puts off a busy vendor's step for later, not a broken gate's.
    (1, "the vendor gate failed (exit status 1)", http.GATE_ERROR_KIND),
    (subprocess.TimeoutExpired("gate", 1200), "the vendor gate didn't answer within", http.GATE_ERROR_KIND),
    (FileNotFoundError(2, "No such file or directory"), "the vendor gate couldn't be run (No such file or directory)",
     http.GATE_ERROR_KIND),
])
def test_a_busy_vendor_is_not_asked_and_not_waited_for_again(monkeypatch, tmp_path, answer, said, kind):
    gate, calls = gated(monkeypatch, {"www.salem.gov": answer})
    errors = tmp_path / "errors"
    monkeypatch.setenv(http.FETCH_ERRORS_ENV, str(errors))
    c, _ = client([], monkeypatch)  # no answer to give: a request sent would fail the test
    for _ in range(2):
        with pytest.raises(FetchError) as e:
            c.get("https://www.salem.gov/agendas?key=secret")
        assert e.value.kind == kind and said in str(e.value)
    assert c.request_count == 0 and len(calls) == 1  # asked the gate once
    assert errors.read_text().splitlines()[0] == f"{kind}\t\thttps://www.salem.gov/agendas"
    gate.release_all()
    assert [cmd[1] for cmd in calls] == ["acquire"]  # nothing held, nothing to let go


def refusals_noted(tmp_path, monkeypatch):
    """The step's files of refusals and of failed requests, as pipeline/update.py gives them."""
    noted, failed = tmp_path / "refusals", tmp_path / "failed"
    monkeypatch.setenv(http.BROWSER_CHECKS_ENV, str(noted))
    monkeypatch.setenv(http.FETCH_ERRORS_ENV, str(failed))
    return (lambda: noted.read_text().splitlines() if noted.exists() else []), (
        lambda: failed.read_text().splitlines() if failed.exists() else [])


def test_a_retry_after_within_the_cap_is_waited_and_asked_again_as_before(monkeypatch):
    c, slept = client([(429, {"Retry-After": str(http.MAX_RETRY_AFTER)}), (503, {"Retry-After": "60"}), (200,)],
                      monkeypatch)
    assert c.get("https://example.org/a").status_code == 200
    assert slept == [http.MAX_RETRY_AFTER, 60] and c.request_count == 3 and not http.PAST_CAP


@pytest.mark.parametrize("status, retry", [(429, "3600"), (503, "Wed, 21 Oct 2026 09:00:00 GMT")])
def test_a_retry_after_past_the_cap_stops_asking_the_host_for_the_rest_of_the_run(status, retry, tmp_path, clock,
                                                                                  monkeypatch):
    clock[0] = NOW.timestamp()
    refusals, failures = refusals_noted(tmp_path, monkeypatch)
    server = Server(lambda url: (status, {"Retry-After": retry}) if urlsplit(url).hostname == "slow.example.org"
                    else (200, {}))
    c = PoliteClient("test", delay=0)
    c.session = server
    with pytest.raises(http.RateLimited) as e:
        c.get("https://slow.example.org/meetings?key=secret")
    # Asked once, not again early, and no wait taken for it.
    assert server.urls == ["https://slow.example.org/meetings?key=secret"] and clock[0] == NOW.timestamp()
    assert e.value.status == status and e.value.kind == http.RATE_LIMITED_KIND and "secret" not in str(e.value)
    assert not isinstance(e.value, http.BrowserCheck)
    # Nor asked by a later request, or by another client in the process, however long after.
    clock[0] += 3 * 3600
    other = PoliteClient("test", delay=0)
    other.session = server
    for each in (c, other):
        with pytest.raises(http.RateLimited) as e:
            each.get("https://slow.example.org/agenda.pdf")
        assert e.value.status == status
    assert len(server.urls) == 1
    # Every other host is still asked.
    assert c.get("https://www.example.org/meetings").status_code == 200
    assert server.urls[-1] == "https://www.example.org/meetings"
    # Reported as the step's other refusals are: the one met, and the first request not sent (once a host).
    assert refusals() == ["rate_limited https://slow.example.org/meetings",
                          "held rate_limited https://slow.example.org/agenda.pdf"]
    assert failures()[0] == f"rate_limited\t{status}\thttps://slow.example.org/meetings"
    assert [http.parse_note(n)[0] for n in refusals()] == [http.RATE_LIMITED_KIND] * 2


def test_only_a_429_or_503_asking_past_the_cap_holds_the_host(monkeypatch):
    """A server error that gives a long Retry-After is waited at most the cap and asked again, as before."""
    c, slept = client([(500, {"Retry-After": "3600"}), (200,)], monkeypatch)
    assert c.get("https://example.org/a").status_code == 200
    assert slept == [http.MAX_RETRY_AFTER] and not http.PAST_CAP


def test_a_hold_past_the_cap_reaches_the_machines_other_processes_until_the_time_asked(tmp_path, clock):
    first = town(tmp_path, lambda url: (429, {"Retry-After": "7200"}))
    with pytest.raises(http.RateLimited):
        first.get(ONE_URL)
    # Another town's process on the machine (PAST_CAP is the process's own) doesn't ask either.
    http.PAST_CAP.clear()
    second = town(tmp_path, ok)
    with pytest.raises(http.RateLimited) as e:
        second.get(LIST_URL)
    assert second.session.urls == [] and e.value.status == 429
    # Nor does a process with no limiter share it: its own process keeps it, and other hosts are asked.
    http.PAST_CAP.clear()
    assert town(tmp_path, ok, limiter=False).get(ONE_URL).status_code == 200
    # Once the time asked for has passed, a new process asks again.
    http.PAST_CAP.clear()
    clock[0] += 7200 + 1
    third = town(tmp_path, ok)
    assert third.get(ONE_URL).status_code == 200 and len(third.session.urls) == 1
    # A Retry-After far off is kept for the machine no longer than MAX_PAST_CAP.
    http.HostLimiter(tmp_path).hold_past_cap("far.example.org", 365 * 86400)
    assert http.HostLimiter(tmp_path).held_past_cap("far.example.org") == (clock[0] + http.MAX_PAST_CAP, None)


def test_a_process_queued_for_the_host_before_the_hold_sends_nothing_either(tmp_path, clock):
    """The hold is read again under the host's lock, as its turn is taken: one that was waiting for it when another
    process was asked to keep away doesn't send its request."""
    c = town(tmp_path, ok)
    limiter = c.limiter
    real = limiter.wait

    def wait(host, *args):
        # Another process is told to keep away while this one waits its turn.
        limiter.hold_past_cap(host, 3600, 503)
        return real(host, *args)
    c.limiter = SimpleNamespace(wait=wait, held_past_cap=lambda host: None, robots=limiter.robots)
    with pytest.raises(http.RateLimited) as e:
        c.get(ONE_URL)
    assert c.session.urls == [] and e.value.status == 503


class Table:
    """A stand-in for the network's daily-runs table: its items by key, the calls made, and a failure to raise."""

    def __init__(self, fail=None):
        self.items, self.calls, self.fail = {}, [], fail

    def get_item(self, Key, ConsistentRead=False):
        self.calls.append(("get", Key["key"]))
        if self.fail:
            raise self.fail
        return {"Item": self.items[Key["key"]]} if Key["key"] in self.items else {}

    def put_item(self, Item):
        self.calls.append(("put", Item["key"]))
        if self.fail:
            raise self.fail
        self.items[Item["key"]] = dict(Item)


def machine(directory, table, answer, lanes=(LISTING,)):
    """One town's fetch on a machine of its own (its own rate files), sharing the network's table."""
    c = PoliteClient("test", delay=0, lanes=lanes, limiter=http.HostLimiter(directory, shared=http.SharedHolds(table)))
    c.session = Server(answer)
    return c


def test_a_hold_past_the_cap_reaches_the_networks_other_machines_through_the_table(tmp_path, clock):
    table = Table()
    first = machine(tmp_path / "a", table, lambda url: (429, {"Retry-After": "7200"}))
    with pytest.raises(http.RateLimited):
        first.get(ONE_URL)
    item = table.items["vendor:hold:seeclickfix.com"]
    assert item["past_cap"] == clock[0] + 7200 and item["past_cap_status"] == 429
    assert item["expires"] == clock[0] + 7200 + http.SHARED_HOLD_KEEP
    # A town's job on another machine, with rate files of its own, sends nothing to the host.
    http.PAST_CAP.clear()
    second = machine(tmp_path / "b", table, ok)
    with pytest.raises(http.RateLimited) as e:
        second.get(LIST_URL)
    assert second.session.urls == [] and e.value.status == 429
    # Once the time asked for has passed, a new process on a third machine asks again.
    http.PAST_CAP.clear()
    clock[0] += 7200 + 1
    third = machine(tmp_path / "c", table, ok)
    assert third.get(ONE_URL).status_code == 200


def test_a_long_retry_after_is_waited_on_other_machines_and_a_short_one_isnt_written(tmp_path, clock):
    table = Table()
    answers = iter([(503, {"Retry-After": "200"}), (200, {})])
    first = machine(tmp_path / "a", table, lambda url: next(answers))
    assert first.get(ONE_URL).status_code == 200
    assert table.items["vendor:hold:seeclickfix.com"]["until"] == 1000 + 200
    # Another machine's first request to the host waits for the end of the hold, which its own files didn't know.
    clock[0] = 1050.0
    second = machine(tmp_path / "b", table, ok)
    assert second.get(ONE_URL).status_code == 200 and clock[0] == 1200.0
    # A Retry-After shorter than SHARED_HOLD_MIN is the machine's alone: nothing is written for it.
    other = Table()
    answers = iter([(429, {"Retry-After": "30"}), (200, {})])
    assert machine(tmp_path / "c", other, lambda url: next(answers)).get(ONE_URL).status_code == 200
    assert not [c for c in other.calls if c[0] == "put"]


def test_a_lanes_refusal_reaches_the_other_machines(tmp_path, clock):
    table = Table()
    first = machine(tmp_path / "a", table, lambda url: (403, {}) if "/issues?" in url else (200, {}))
    with pytest.raises(http.Refused):
        first.get(LIST_URL)
    second = machine(tmp_path / "b", table, ok)
    with pytest.raises(http.Refused):
        second.get(LIST_URL)
    assert second.session.urls == []
    # The rest of the host is asked as usual.
    assert second.get(ONE_URL).status_code == 200
    item = table.items["vendor:hold:seeclickfix.com"]
    assert item["refused"] == {"/api/v2/issues": 1000 + LISTING.cooldown}


def test_a_host_is_read_from_the_table_once_in_a_while_not_for_every_request(tmp_path, clock):
    table = Table()
    c = machine(tmp_path / "a", table, ok)
    for _ in range(5):
        c.get(ONE_URL)
    assert table.calls == [("get", "vendor:hold:seeclickfix.com")]
    clock[0] += http.SHARED_READ_EVERY
    c.get(ONE_URL)
    assert len(table.calls) == 2


def test_a_table_that_fails_leaves_the_machines_holds_as_before_said_once(tmp_path, clock, capsys):
    table = Table(fail=RuntimeError("AccessDeniedException for arn:aws:iam::123456789012:role/x"))
    c = machine(tmp_path / "a", table, lambda url: (429, {"Retry-After": "7200"}) if "/issues/" in url else (200, {}))
    assert c.get(LIST_URL).status_code == 200
    with pytest.raises(http.RateLimited):
        c.get(ONE_URL)
    # Tried once, then left: the machine's own files keep the hold.
    assert len(table.calls) == 1
    http.PAST_CAP.clear()
    assert http.HostLimiter(tmp_path / "a", shared=None).held_past_cap("seeclickfix.com")[1] == 429
    err = capsys.readouterr().err
    assert err.count("shared holds") == 1 and "123456789012" not in err


def test_a_table_that_throttles_is_tried_again_at_the_next_read(tmp_path, clock, capsys):
    throttled = Exception("Rate of requests exceeds the allowed throughput")
    throttled.response = {"Error": {"Code": "ProvisionedThroughputExceededException"}}
    table = Table(fail=throttled)
    c = machine(tmp_path / "a", table, ok)
    for _ in range(3):
        assert c.get(ONE_URL).status_code == 200
    # Read once, not for each request; nothing said, and the table still used.
    assert table.calls == [("get", "vendor:hold:seeclickfix.com")] and c.limiter.shared.table is table
    table.fail = None
    table.items["vendor:hold:seeclickfix.com"] = {"key": "vendor:hold:seeclickfix.com", "past_cap": clock[0] + 9000,
                                                  "past_cap_status": 503}
    clock[0] += http.SHARED_READ_EVERY
    with pytest.raises(http.RateLimited) as e:
        c.get(ONE_URL)
    assert e.value.status == 503 and capsys.readouterr().err == ""


def test_no_table_without_the_environment_naming_one(monkeypatch):
    monkeypatch.delenv(http.SHARED_HOLDS_ENV, raising=False)
    monkeypatch.setattr(http, "_SHARED", [])
    assert http.shared_holds() is None and http.HostLimiter().shared is None
    # Nor in a dry run, whose steps save nothing.
    monkeypatch.setattr(http, "_SHARED", [])
    monkeypatch.setenv(http.SHARED_HOLDS_ENV, "daily-runs")
    monkeypatch.setenv(http.DRY_RUN_ENV, "1")
    assert http.shared_holds() is None


def test_the_host_held_is_the_one_that_answered_after_a_redirect(clock):
    c = PoliteClient("test", delay=0)
    c.session = SimpleNamespace(get=lambda url, timeout: SimpleNamespace(
        status_code=429, headers={"Retry-After": "3600"}, text="", url="https://files.vendor.com/f.pdf"))
    with pytest.raises(http.RateLimited):
        c.get("https://www.town.gov/doc")
    assert set(http.PAST_CAP) == {"files.vendor.com"}


def test_a_lane_asking_past_the_cap_is_refused_and_the_rest_of_the_host_asked(tmp_path, clock):
    c = town(tmp_path, lambda url: (429, {"Retry-After": "3600"}) if "/issues?" in url else (200, {}))
    with pytest.raises(http.Refused) as e:
        c.get(LIST_URL)
    assert e.value.status == 429 and len(c.session.urls) == 1 and not http.PAST_CAP
    assert c.get(ONE_URL).status_code == 200


def test_an_api_that_reads_its_own_errors_is_not_held(clock):
    http.PAST_CAP["api.example.org"] = (clock[0] + 3600, 429)
    c = PoliteClient("test", delay=0)
    c.session = SimpleNamespace(post=lambda url, json, timeout: SimpleNamespace(status_code=200, headers={}, text=""))
    assert c.post("https://api.example.org/v1", {"q": 1}).status_code == 200


def test_a_retry_after_of_other_digits_is_none():
    assert http.asked_wait("\u00b2") is None and retry_after("\u00b2") is None


def test_an_answer_whose_body_cant_be_read_is_kept_without_it():
    assert http.answer_text(SimpleNamespace(text="x" * 400)) == "x" * 300
    assert http.answer_text(SimpleNamespace()) is None and http.answer_text(SimpleNamespace(text=b"bytes")) is None

    class Broken:
        def __init__(self, error):
            self.error = error

        @property
        def text(self):
            raise self.error

    assert http.answer_text(Broken(http.requests.ConnectionError("reset"))) is None
    assert http.answer_text(Broken(RuntimeError("The content for this response was already consumed"))) is None
    # Anything else is a fault of the caller's, and raised.
    with pytest.raises(ZeroDivisionError):
        http.answer_text(Broken(ZeroDivisionError("a bug")))


def test_a_platform_that_cant_be_noted_is_warned_of_once_and_stops_no_fetch(tmp_path, monkeypatch, capsys):
    from pipeline import platforms
    notes = tmp_path / "platforms.txt"
    monkeypatch.setenv(http.PLATFORMS_ENV, str(notes))
    monkeypatch.setattr(http, "_platform_warned", False)
    page = SimpleNamespace(headers={"content-type": "text/html"}, text="<html></html>")
    monkeypatch.setattr(platforms, "of_page", lambda text: "civicplus")
    http.note_platform("city.example", page)
    assert notes.read_text() == "city.example\tcivicplus\n"

    def broken(text):
        raise ValueError("a pattern that fails")
    monkeypatch.setattr(platforms, "of_page", broken)
    http.note_platform("city.example", page)
    http.note_platform("town.example", page)
    out = capsys.readouterr().out
    assert out.count("::warning::") == 1 and "city.example: the platform its pages show isn't noted (ValueError" in out
    assert notes.read_text() == "city.example\tcivicplus\n"
    # A page that isn't HTML, or no file to note in: nothing read.
    http.note_platform("city.example", SimpleNamespace(headers={"content-type": "application/pdf"}, text=""))
    monkeypatch.delenv(http.PLATFORMS_ENV)
    http.note_platform("city.example", page)
    assert capsys.readouterr().out == ""


def test_release_lets_go_of_one_turn_and_forgets_a_busy_one(monkeypatch):
    gate, calls = gated(monkeypatch, {"boardbook": http.VENDOR_BUSY_EXIT})
    gate.enter("granicus")
    with pytest.raises(http.FetchError):
        gate.enter("boardbook")
    gate.release("granicus")
    gate.release("boardbook")
    assert gate.held == set() and gate.busy == {}
    assert calls[-1] == ["gate", "release", "granicus", gate.holder]
    # Asked again, rather than refused from memory.
    with pytest.raises(http.FetchError):
        gate.enter("boardbook")
    assert calls[-1][:3] == ["gate", "acquire", "boardbook"]
