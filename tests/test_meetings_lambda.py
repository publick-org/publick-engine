"""pipeline/meetings_lambda.py: function URL events through the MCP server, over made-up towns' files."""

import base64
import json
import logging

import pytest

from pipeline import meetings_lambda as ml
from pipeline import meetings_query as mq
from tests.test_meetings_query import FakeReader

SECRET = "s3cret"
ACCEPT = "application/json, text/event-stream"


@pytest.fixture
def handler():
    return ml.Handler(reader=FakeReader(), network="https://publick.org", secret=SECRET)


def event(host="publick.org", path="/mcp", body=None, method="POST", secret=SECRET, b64=False, headers=None):
    raw = json.dumps(body).encode() if body is not None else b""
    sent = {"content-type": "application/json", "accept": ACCEPT, "host": "abc.lambda-url.us-east-2.on.aws",
            ml.HOST_HEADER: host, **(headers or {})}
    if secret is not None:
        sent[ml.SECRET_HEADER] = secret
    return {"version": "2.0", "rawPath": path, "rawQueryString": "", "headers": sent,
            "requestContext": {"http": {"method": method, "sourceIp": "192.0.2.1"}},
            "body": base64.b64encode(raw).decode() if b64 else raw.decode(), "isBase64Encoded": b64}


def rpc(method, params=None, id=1):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}


INITIALIZE = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "test", "version": "1"}})


def answer(handler, *args, **kwargs):
    out = handler(event(*args, **kwargs))
    assert out["headers"]["cache-control"] == "no-store"
    return out


def call(handler, tool, arguments, host="publick.org", path="/mcp"):
    out = answer(handler, host, path, rpc("tools/call", {"name": tool, "arguments": arguments}))
    assert out["statusCode"] == 200, out
    return json.loads(out["body"])["result"]


def test_initialize_and_list_tools(handler, capsys):
    out = answer(handler, body=INITIALIZE)
    assert out["statusCode"] == 200
    assert out["headers"]["content-type"].startswith("application/json")
    result = json.loads(out["body"])["result"]
    assert result["serverInfo"]["name"] == "publick-meetings"
    assert "every town" in result["instructions"]

    out = answer(handler, body=rpc("tools/list"))
    tools = json.loads(out["body"])["result"]["tools"]
    assert {"list_towns", "search_decisions", "get_meeting"} <= {t["name"] for t in tools}
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[-1] == {"method": "POST", "rpc": "tools/list", "scope": "all", "status": 200, "ms": lines[-1]["ms"]}


def test_the_address_sets_the_scope(handler):
    towns = call(handler, "list_towns", {}, host="publick.org", path="/mcp/ma")["structuredContent"]
    assert [t["town"] for t in towns["towns"]] == ["gloucester-ma", "salem-ma"]

    one = call(handler, "list_towns", {}, host="gloucester-ma.publick.org", path="/mcp/")["structuredContent"]
    assert [t["town"] for t in one["towns"]] == ["gloucester-ma"]

    every = call(handler, "list_towns", {}, path="/mcp")["structuredContent"]
    assert every["total"] == 3

    # A town's server answers only about that town.
    other = call(handler, "upcoming_meetings", {"town": "salem-ma"}, host="gloucester-ma.publick.org")
    assert other["isError"] and "only about the town gloucester-ma" in other["content"][0]["text"]


def test_a_tool_call_logs_its_name_but_never_its_arguments(handler, capsys):
    call(handler, "search_decisions", {"text": "PFAS settlement"}, path="/mcp/ma")
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["rpc"] == "tools/call" and line["tool"] == "search_decisions" and line["scope"] == "ma"
    assert "PFAS" not in json.dumps(line)


def test_a_prompt_logs_its_name_but_never_its_arguments(handler, capsys):
    out = answer(handler, body=rpc("prompts/list"))
    assert [p["name"] for p in json.loads(out["body"])["result"]["prompts"]] == ["staff_memo", "board_prep", "follow_matter"]
    out = answer(handler, body=rpc("prompts/get", {"name": "staff_memo",
                                                   "arguments": {"town": "gloucester-ma", "matter": "Data center ban"}}))
    assert "Data center ban" in json.loads(out["body"])["result"]["messages"][0]["content"]["text"]
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["rpc"] == "prompts/get" and line["prompt"] == "staff_memo"
    assert "Data center" not in json.dumps(line) and "gloucester" not in json.dumps(line)
    out = answer(handler, body=rpc("prompts/get", {"name": "board_prep", "arguments": {
        "town": "gloucester-ma", "board": "Conservation Commission", "meeting": "2026-12-16"}}))
    assert "Board: Conservation Commission" in json.loads(out["body"])["result"]["messages"][0]["content"]["text"]
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["rpc"] == "prompts/get" and line["prompt"] == "board_prep"
    assert "Conservation" not in json.dumps(line) and "2026-12-16" not in json.dumps(line)


def test_a_failed_prompt_logs_neither_what_was_sent_nor_its_traceback(handler, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    sent = [{"name": "staff_memo", "arguments": {"town": "gloucester-ma", "matter": "Data center ban", "x": "SECRETQ4"}},
            {"name": "what did salem vote on SECRETQ4", "arguments": {}}]
    lines = []
    for params in sent:
        out = answer(handler, body=rpc("prompts/get", params))
        assert "error" in json.loads(out["body"])
        printed = capsys.readouterr()
        lines.append(json.loads(printed.out.splitlines()[-1]))
        assert "SECRETQ4" not in printed.out + printed.err and "Traceback" not in printed.out + printed.err
    assert "SECRETQ4" not in caplog.text and "Data center" not in caplog.text and "Traceback" not in caplog.text
    # The innermost error's type: the argument the prompt doesn't take, the prompt it doesn't have.
    assert "handler for 'prompts/get' raised ValidationError" in caplog.text
    assert "handler for 'prompts/get' raised ValueError" in caplog.text
    assert [line["prompt"] for line in lines] == ["staff_memo", "(other)"]


def test_the_log_names_the_app_but_nothing_else_it_sent(handler, capsys):
    initialize = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "claude-ai\u0007", "version": "0.1.0", "title": "x"}})
    answer(handler, body=initialize, headers={"user-agent": "Claude-User/1.0 (+https://example.com/bot)"})
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["rpc"] == "initialize" and line["client"] == "claude-ai" and line["agent"] == "Claude-User"
    assert "0.1.0" not in json.dumps(line) and "example.com" not in json.dumps(line)

    answer(handler, body=rpc("tools/call", {"name": "list_towns", "arguments": {}}),
           headers={"user-agent": "python-httpx/0.28.1"})
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["agent"] == "python-httpx" and "client" not in line

    long_name = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "n" * 500, "version": "1"}})
    answer(handler, body=long_name, headers={"user-agent": "  "})
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["client"] == "n" * 40 and "agent" not in line

    answer(handler, body=rpc("initialize", {"clientInfo": {"name": 7}}))
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert "client" not in line


@pytest.mark.parametrize("sent,logged", [
    ("Claude Desktop 0.12.3 (jane-macbook)", "Claude Desktop"),
    ("Visual Studio Code", "Visual Studio Code"),
    ("jane.doe@gmail.com", None),
    ("MyBot(+mailto:jane@x.org)", None),
    ("https://example.com/me", "https"),
    ("1.0", None),
    ("", None),
])
def test_only_an_apps_name_is_kept(sent, logged):
    assert ml._name(sent) == logged


@pytest.mark.parametrize("sent,logged", [
    ("Claude-User/1.0 (+https://example.com/bot)", "Claude-User"),
    ("Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-User/1.0; +Claude-User@anthropic.com)",
     "Claude-User"),
    ("Mozilla/5.0 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)", "ChatGPT-User"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15", "Mozilla"),
    ("python-httpx/0.28.1", "python-httpx"),
    ("jane.doe@gmail.com", None),
    ("", None),
])
def test_the_agent_is_the_product_a_user_agent_names(sent, logged):
    assert ml._agent(sent) == logged


@pytest.mark.parametrize("host,path", [
    ("publick.org", "/mcp/ny"),             # a state with no towns
    ("publick.org", "/mcp/mass"),           # not a state's code
    ("publick.org", "/mcpx"),
    ("publick.org", "/mcp/ma/x"),
    ("nowhere-ma.publick.org", "/mcp"),     # no such town
    ("gloucester-ma.publick.org", "/mcp/ma"),
    ("www.publick.org", "/mcp"),
    ("publick.org.example.com", "/mcp"),
    ("", "/mcp"),
])
def test_other_addresses_are_not_served(handler, host, path):
    out = answer(handler, host, path, INITIALIZE)
    assert out["statusCode"] == 404


def test_only_requests_with_the_origin_secret_are_answered(handler):
    assert answer(handler, body=INITIALIZE, secret=None)["statusCode"] == 403
    assert answer(handler, body=INITIALIZE, secret="wrong")["statusCode"] == 403
    unset = ml.Handler(reader=FakeReader(), network="https://publick.org", secret="")
    assert unset(event(body=INITIALIZE, secret=""))["statusCode"] == 403


def test_a_base64_body_and_a_get(handler):
    assert answer(handler, body=INITIALIZE, b64=True)["statusCode"] == 200
    # Stateless, with JSON answers: there's no stream to GET, nor session to DELETE.
    for method in ("GET", "DELETE", "OPTIONS"):
        out = answer(handler, method=method)
        assert out["statusCode"] == 405 and out["headers"]["allow"] == "POST"


def test_too_large_a_body_is_refused(handler, monkeypatch):
    assert answer(handler, body=rpc("tools/list", {"pad": "x" * ml.MAX_BODY}))["statusCode"] == 413
    monkeypatch.setattr(ml, "MAX_BODY", 100)
    assert answer(handler, body=rpc("tools/list", {"pad": "x" * 200}))["statusCode"] == 413


def test_the_largest_requests_the_tools_take_fit_the_body_limit(handler):
    """Every argument at the longest the tools take, each character escaped as JSON escapes it at most (a character
    outside the BMP is a surrogate pair, 12 bytes), and an initialize with the client's icons as data: addresses, are
    well inside MAX_BODY."""
    from pipeline import document_search, meetings_mcp

    wide = "\U0001F600"
    initialize = rpc("initialize", {
        "protocolVersion": "2025-06-18",
        "capabilities": {"roots": {"listChanged": True}, "sampling": {}, "elicitation": {},
                         "experimental": {f"x{n}": {"enabled": True} for n in range(50)}},
        "clientInfo": {"name": "a client" + wide * 100, "version": "1.0.0", "title": wide * 200,
                       "icons": [{"src": "data:image/png;base64," + "A" * 40_000, "mimeType": "image/png",
                                  "sizes": [f"{n}x{n}"]} for n in (64, 128)]}})
    memo = rpc("prompts/get", {"name": "staff_memo", "arguments": {
        "town": "gloucester-ma", "matter": wide * meetings_mcp.MAX_MATTER_CHARS}})
    search = rpc("tools/call", {"name": "search_documents", "_meta": {"progressToken": "x" * 100}, "arguments": {
        "town": "gloucester-ma", "text": wide * document_search.MAX_TEXT_CHARS,
        "board": wide * document_search.MAX_TEXT_CHARS, "kind": "minutes", "date_from": "2025-01-01",
        "date_to": "2026-12-31", "limit": 100, "sort": "best match", "state": "ma"}})
    for body in (initialize, memo, search):
        size = len(json.dumps(body).encode())
        assert size < ml.MAX_BODY / 2, (body["method"], size)
        assert answer(handler, body=body)["statusCode"] == 200


def test_search_words_past_the_limit_are_refused_with_the_reason(handler):
    many = " ".join(f"w{n}x" for n in range(17))
    for tool, arguments, said in [
            ("search_meetings", {"town": "gloucester-ma", "text": many}, "text takes at most 16 words"),
            ("search_meetings", {"town": "gloucester-ma", "board": many}, "board takes at most 16 words"),
            ("search_meetings", {"town": "gloucester-ma", "text": "the " * 1000}, "at most 200 characters"),
            ("search_decisions", {"text": many}, "at most 16 words"),
            ("search_documents", {"town": "gloucester-ma", "text": many}, "at most 16 words"),
            ("search_documents", {"state": "ma", "text": "a " * 101}, "at most 200 characters")]:
        result = call(handler, tool, arguments)
        assert result["isError"] and said in result["content"][0]["text"], (tool, result)


def test_the_town_list_unreadable_asks_to_try_again(handler, monkeypatch, capsys):
    def down():
        raise mq.ReadError("down")
    monkeypatch.setattr(handler.reader, "towns", down)
    # Not a 5xx, which the distribution would turn into its error page: a JSON-RPC error the client can read.
    out = answer(handler, "publick.org", "/mcp/ma", INITIALIZE)
    assert out["statusCode"] == 429 and out["headers"]["retry-after"] == "60"
    error = json.loads(out["body"])
    assert error["id"] == 1 and error["error"]["code"] == ml.RETRY_CODE
    assert error["error"]["data"] == {"retryAfter": 60} and "Try again in 60 seconds" in error["error"]["message"]
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["retry_after"] == 60
    # A tool call's is the tool's error, which a client gives its model.
    out = answer(handler, "publick.org", "/mcp/ma", rpc("tools/call", {"name": "list_towns", "arguments": {}}, id="a"))
    assert out["statusCode"] == 200 and out["headers"]["retry-after"] == "60"
    result = json.loads(out["body"])
    assert result["id"] == "a" and result["result"]["isError"]
    assert "Try again in 60 seconds" in result["result"]["content"][0]["text"]
    # The whole network's server needs no list to start, and a town's reads only its own files.
    assert answer(handler, body=INITIALIZE)["statusCode"] == 200
    assert answer(handler, "gloucester-ma.publick.org", "/mcp", INITIALIZE)["statusCode"] == 200


def test_a_listen_stream_is_refused_not_held_open(handler):
    # A 2026-07-28 client asking for its notifications stream, which the SDK would hold open as an event stream.
    out = answer(handler, body=rpc("subscriptions/listen"),
                 headers={"mcp-protocol-version": "2026-07-28", "mcp-method": "subscriptions/listen"})
    assert out["statusCode"] in (400, 404, 405, 406)


def test_a_slow_answer_is_cut_off_at_the_deadline(handler, monkeypatch, capsys):
    import time as clock

    def slow(*args, **kwargs):
        clock.sleep(3)
        return {}
    monkeypatch.setattr(mq.Meetings, "list_towns", slow)

    class Context:
        def get_remaining_time_in_millis(self):
            return 6500  # 1.5 seconds left once the margin is taken

    started = clock.monotonic()
    out = handler(event(body=rpc("tools/call", {"name": "list_towns", "arguments": {}})), Context())
    assert clock.monotonic() - started < 2.5
    assert out["statusCode"] == 200 and out["headers"]["retry-after"] == "60"
    result = json.loads(out["body"])["result"]
    assert result["isError"] and "took too long" in result["content"][0]["text"]
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["timeout"] is True and line["retry_after"] == 60 and line["status"] == 200


@pytest.mark.parametrize("body, status, shape", [
    (rpc("initialize", id=7), 429, "error"),
    (rpc("tools/call", {"name": "get_meeting"}, id=0), 200, "result"),
    ({"jsonrpc": "2.0", "method": "notifications/initialized"}, 429, "plain"),  # no id: nothing to answer
    (rpc("tools/call", id=True), 429, "plain"),  # not a JSON-RPC id
    (rpc("tools/call", id=None), 429, "plain"),
    ([rpc("initialize")], 429, "plain"),  # a batch
    ("not json", 429, "plain"),
])
def test_retry_answer_shapes(body, status, shape):
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    out = ml.retry_answer(raw, "Busy.", 30)
    assert out["statusCode"] == status and out["headers"]["retry-after"] == "30"
    if shape == "plain":
        assert out["headers"]["content-type"].startswith("text/plain") and out["body"] == "Busy. Try again in 30 seconds."
    else:
        sent = json.loads(out["body"])
        assert sent["jsonrpc"] == "2.0" and sent["id"] == body["id"] and shape in sent


def test_odd_headers_and_bodies(handler):
    assert answer(handler, body=INITIALIZE, headers={"x-custom": "é€"})["statusCode"] == 200
    bad = event(body=INITIALIZE)
    bad.update(isBase64Encoded=True, body="not base64!")
    assert handler(bad)["statusCode"] == 400


def test_a_crash_is_a_500_logged_as_failed(handler, monkeypatch, capsys):
    def boom(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(handler, "server", boom)
    out = answer(handler, body=INITIALIZE)
    assert out["statusCode"] == 500 and "boom" not in out["body"]
    assert any(line.startswith("FAILED ") for line in capsys.readouterr().out.splitlines())


def test_servers_are_kept_per_scope_up_to_the_limit(handler, monkeypatch):
    monkeypatch.setattr(ml, "MAX_SERVERS", 2)
    for path in ("/mcp", "/mcp/ma", "/mcp/ct", "/mcp/ma"):
        assert answer(handler, "publick.org", path, rpc("tools/list"))["statusCode"] == 200
    assert list(handler.servers) == [mq.Scope(state="ct"), mq.Scope(state="ma")]


def test_the_log_keys_the_caller_without_its_address(handler, capsys, monkeypatch):
    monkeypatch.setattr(ml, "_today", lambda: "2026-12-19")
    list_towns = rpc("tools/call", {"name": "list_towns", "arguments": {}})

    def logged(address):
        answer(handler, body=list_towns, headers={ml.VIEWER_HEADER: address} if address is not None else {})
        return json.loads(capsys.readouterr().out.splitlines()[-1])

    first = logged("198.51.100.7:51234")
    assert len(first["caller"]) == 16 and "198.51.100" not in json.dumps(first)
    assert logged("198.51.100.7:40000")["caller"] == first["caller"]       # another port, the same caller
    assert logged("198.51.100.8:51234")["caller"] != first["caller"]
    assert logged("::ffff:198.51.100.7:51234")["caller"] == first["caller"]
    six = logged("2001:db8:1:2:aaaa::1:443")["caller"]
    assert logged("[2001:db8:1:2:bbbb::9]:443")["caller"] == six        # the same /64
    assert logged("2001:db8:1:3::1:443")["caller"] != six
    for missing in (None, "", "unknown", "198.51.100.7", "2001:db8::1:abcd", "198.51.100.7:"):
        assert "caller" not in logged(missing)

    monkeypatch.setattr(ml, "_today", lambda: "2026-12-20")
    assert logged("198.51.100.7:51234")["caller"] != first["caller"]   # a new key each day


def test_the_caller_key_needs_the_secret():
    assert ml._caller("198.51.100.7:1", "a", "2026-12-19") != ml._caller("198.51.100.7:1", "b", "2026-12-19")
