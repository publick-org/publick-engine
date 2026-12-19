"""The meetings MCP server (pipeline/meetings_mcp.py) on AWS Lambda, behind a function URL.

The sites' CloudFront distribution sends /mcp and /mcp/* on every site to this function, and the address
sets the server's scope:

  https://publick.org/mcp                every town
  https://publick.org/mcp/<state>        one state's towns: https://publick.org/mcp/ma
  https://<town>.publick.org/mcp         one town: https://gloucester-ma.publick.org/mcp

A state or town is served only when the network's town list (the sitemap index, as SiteReader reads it)
has it, so a made-up host or state is a 404, and a new town is served from its first build. Nothing
here lists towns or states.

Each request is one Streamable HTTP request to the server, stateless, answered with JSON: no session is
kept between requests, so any instance can answer any request. One SiteReader is shared by every scope
an instance serves, so its cache of the sites' files is too.

CloudFront asks the function URL by its own hostname, so the site's comes in x-publick-host (put there
by the sites' forms viewer function, which also turns away anything but POST); and it adds the origin's
secret header, which this checks against ORIGIN_SECRET, so the function answers only through
CloudFront. Environment:

  NETWORK         the network's address (https://publick.org)
  ORIGIN_SECRET   the secret CloudFront's origin adds in x-publick-origin-secret

Each request is logged as one JSON line: its scope, status, JSON-RPC method, tool or prompt name and time, and the
name of the app that sent it: the product its User-Agent names on every request, and on an initialize the
name it gives itself in clientInfo, each cut to the name alone (APP_NAME). A tool's or prompt's arguments,
and so the question, are never logged. Nor is the address a request came from: the line's caller is a key for it
(_caller), the same for one address (or one IPv6 /64) all day and different the next, which can count callers and
tell one caller's requests from another's; without the origin's secret it can't be turned back into the address.

An answer that asks the client to try again later (the town list unreadable, the deadline passed) is a 429 or a
200, never a 5xx: the distribution answers a 5xx from the function with the sites' error page, which would lose
the JSON-RPC answer and its Retry-After (retry_answer).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import time
import traceback
from collections import OrderedDict
from typing import Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from pipeline.meetings_mcp import build_server
from pipeline.meetings_query import NETWORK, STATE_CODE, TOWN_SLUG, QueryError, Reader, Scope, SiteReader

HOST_HEADER = "x-publick-host"
SECRET_HEADER = "x-publick-origin-secret"
# The address and port the request came to CloudFront from, as CloudFront sends it (a viewer location header, which
# the distribution's origin request policy forwards). Unlike X-Forwarded-For, the caller can't write it.
VIEWER_HEADER = "cloudfront-viewer-address"
MCP_PATH = "/mcp"
# A question is a few hundred bytes, and the longest a tool or prompt takes (a staff memo's matter, 2,000 characters,
# every character escaped) about 24 KB; an initialize may carry the client's icons as data: addresses. The work a
# request can ask for is bounded by its arguments' limits; a body past this is turned away before it's parsed.
MAX_BODY = 256 * 1024
# The servers kept built, one a scope, least recently used first out. A miss only builds the server again.
MAX_SERVERS = 64
# The longest one request may take, short of the distribution's wait for the function and the function's own
# timeout, so a request a slow site holds up is answered (asked to try again: retry_answer) and logged rather than
# cut off.
DEADLINE_SECONDS = 45.0
# How long a client asked to try again later is told to wait, in seconds.
RETRY_SECONDS = 60
# The JSON-RPC error code of an answer asking the client to try again later: one of the codes JSON-RPC leaves to
# the server (-32000 to -32099), its last digits the HTTP status it goes with.
RETRY_CODE = -32029
# Each read of a site's file waits at most this long, so a slow site costs a search one read, not its deadline.
READ_TIMEOUT_SECONDS = 10.0

# The host is the network's own (no DNS rebinding to guard against on a public address, and the function URL
# is reached only through CloudFront), so the SDK's localhost guard is off.
TRANSPORT = TransportSecuritySettings(enable_dns_rebinding_protection=False)

# The SDK's lines on each request's session starting and ending, a request at a time, are left out of the log.
logging.getLogger("mcp").setLevel(logging.WARNING)


class _PromptErrorsWithoutArguments(logging.Filter):
    """The SDK's dispatcher logs a prompts/get that fails (an argument the prompt doesn't take, a prompt it doesn't
    have) with its exception, whose text quotes what the client sent. It's logged with the type of the innermost
    exception (the one that failed, under the SDK's own) alone."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args == ("prompts/get",) and record.exc_info:
            # The SDK wraps the error in a ValueError of its own: the innermost cause's type says what failed.
            error = record.exc_info[1]
            while error is not None and error.__cause__ is not None:
                error = error.__cause__
            kind = type(error).__name__ if error is not None else "an error"
            record.msg, record.args, record.exc_info, record.exc_text = "handler for 'prompts/get' raised %s", \
                (kind,), None, None
        return True


logging.getLogger("mcp.shared.jsonrpc_dispatcher").addFilter(_PromptErrorsWithoutArguments())


class NotServed(Exception):
    """An address with no server: a 404."""


class Handler:
    """Answers function URL events. One per instance, kept between invocations."""

    def __init__(self, reader: Reader | None = None, network: str | None = None, secret: str | None = None):
        self.network = (network or os.environ.get("NETWORK") or NETWORK).rstrip("/")
        self.reader = reader or SiteReader(self.network, timeout=READ_TIMEOUT_SECONDS)
        self.secret = secret if secret is not None else os.environ.get("ORIGIN_SECRET", "")
        self.servers: OrderedDict[Scope, MCPServer] = OrderedDict()
        self.runner: asyncio.Runner | None = None

    # Where a request goes.

    def scope(self, host: str, path: str) -> Scope:
        """The scope an address serves, from the network's town list; NotServed for any other address."""
        host = host.strip().lower().rstrip(".")
        path = path.rstrip("/").lower()
        network_host = self.reader.network_host
        if host == network_host:
            if path == MCP_PATH:
                return Scope()
            state = path.removeprefix(MCP_PATH + "/") if path.startswith(MCP_PATH + "/") else ""
            if STATE_CODE.fullmatch(state) and any(t.state == state for t in self._sites()):
                return Scope(state=state)
        elif host.endswith("." + network_host) and path == MCP_PATH:
            slug = host[: -len(network_host) - 1]
            if TOWN_SLUG.fullmatch(slug):
                try:
                    # A town with a site: an archive-only town has no server of its own.
                    listed = any(t.slug == slug for t in self._sites())
                except QueryError:
                    # A town's server reads only its own files: with the list unreadable it still answers, and a
                    # host with no site answers that its data can't be read.
                    listed = True
                if listed:
                    return Scope(town=slug)
        raise NotServed()

    def _sites(self) -> list:
        """The towns with a site of their own (the sitemap's), which is all an address's scope needs: not the
        archive-only towns, whose coverage files a request shouldn't wait on before its deadline starts."""
        sites = getattr(self.reader, "sites", None)
        return [t for t in (sites() if sites else self.reader.towns()) if t.site]

    def server(self, scope: Scope) -> MCPServer:
        server = self.servers.get(scope)
        if server is None:
            server = build_server(self.reader, scope, self.network)
            self.servers[scope] = server
        self.servers.move_to_end(scope)
        while len(self.servers) > MAX_SERVERS:
            self.servers.popitem(last=False)
        return server

    # The function URL's event, and its answer.

    def __call__(self, event: dict, context: Any = None) -> dict:
        started = time.monotonic()
        http = (event.get("requestContext") or {}).get("http") or {}
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        log: dict[str, Any] = {"method": http.get("method")}
        deadline = DEADLINE_SECONDS
        if context is not None and hasattr(context, "get_remaining_time_in_millis"):
            deadline = max(1.0, min(deadline, context.get_remaining_time_in_millis() / 1000 - 5))
        try:
            body = event.get("body") or ""
            try:
                body = base64.b64decode(body, validate=True) if event.get("isBase64Encoded") else body.encode("utf-8")
            except ValueError:
                answer = _plain(400, "The request's body isn't base64.")
            else:
                answer = self.answer(http.get("method") or "GET", event.get("rawPath") or "/",
                                     event.get("rawQueryString") or "", headers, body, http.get("sourceIp"), log,
                                     deadline)
        except Exception:
            # Logged with FAILED, which the alarm counts; the client gets a 500 with no detail.
            print("FAILED " + traceback.format_exc().replace("\n", " | "), flush=True)
            answer = _plain(500, "The server failed; try again shortly.")
        answer["statusCode"] = int(answer["statusCode"])
        log.update(status=answer["statusCode"], ms=round((time.monotonic() - started) * 1000))
        print(json.dumps(log), flush=True)
        return answer

    def answer(self, method: str, path: str, query: str, headers: dict[str, str], body: bytes,
               client: str | None, log: dict, deadline: float = DEADLINE_SECONDS) -> dict:
        if not self.secret or not hmac.compare_digest(headers.get(SECRET_HEADER, "").encode(), self.secret.encode()):
            return _plain(403, "Forbidden")
        if method.upper() != "POST":
            # Stateless, with JSON answers: no stream to GET and no session to DELETE. The spec's answer is a 405
            # (the SDK would hold a GET open as an event stream until the function timed out).
            answer = _plain(405, "Method not allowed")
            answer["headers"]["allow"] = "POST"
            return answer
        if len(body) > MAX_BODY:
            return _plain(413, "The request is too large.")
        log.update(_rpc(body))
        caller = _caller(headers.get(VIEWER_HEADER, ""), self.secret, _today())
        if caller:
            log["caller"] = caller
        agent = _agent(headers.get("user-agent", ""))
        if agent:
            log["agent"] = agent
        host = headers.get(HOST_HEADER, "")
        try:
            scope = self.scope(host, path)
        except NotServed:
            network_host = self.reader.network_host
            return _plain(404, f"No MCP server here. https://{network_host}/mcp answers about every town, "
                               f"https://{network_host}/mcp/<state> about one state's, and "
                               f"https://<town>.{network_host}/mcp about one town's.")
        except QueryError:
            # The town list couldn't be read (the sitemap index down, or not XML).
            log["retry_after"] = RETRY_SECONDS
            return retry_answer(body, "The list of towns couldn't be read.", RETRY_SECONDS)
        log["scope"] = scope.town or scope.state or "all"
        server = self.server(scope)
        # Headers as they arrived, but for the secret, with the site's host as Host. Answers are JSON only: a
        # client that also takes an event stream would be held on one (a 2026-07-28 subscriptions/listen) until
        # the deadline, and is told it can't have one instead.
        asgi_headers = [(k.encode("latin-1", "replace"), v.encode("latin-1", "replace")) for k, v in headers.items()
                        if k not in (SECRET_HEADER, HOST_HEADER, "host", "accept")]
        asgi_headers += [(b"host", host.encode("latin-1", "replace")), (b"accept", b"application/json")]
        if self.runner is None:
            self.runner = asyncio.Runner()
        try:
            status, response_headers, response_body = self.runner.run(
                _bounded(deadline, _serve(server, method, query, asgi_headers, body, host, client)))
        except TimeoutError:
            log.update(timeout=True, retry_after=RETRY_SECONDS)
            return retry_answer(body, "The answer took too long: a site was slow to read, or the question "
                                "asked for a lot. Narrow it if it can be.", RETRY_SECONDS)
        out_headers: dict[str, str] = {}
        for name, value in response_headers:
            out_headers[name.decode("latin-1").lower()] = value.decode("latin-1")
        out_headers["cache-control"] = "no-store"
        try:
            text, encoded = response_body.decode("utf-8"), False
        except UnicodeDecodeError:
            text, encoded = base64.b64encode(response_body).decode("ascii"), True
        return {"statusCode": status, "headers": out_headers, "body": text, "isBase64Encoded": encoded}


async def _bounded(seconds: float, coro):
    with anyio.fail_after(seconds):
        return await coro


async def _serve(server: MCPServer, method: str, query: str, headers: list[tuple[bytes, bytes]], body: bytes,
                 host: str, client: str | None) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    """One request through the server's Streamable HTTP app, stateless, with JSON answers."""
    app = server.streamable_http_app(streamable_http_path=MCP_PATH, json_response=True, stateless_http=True,
                                     transport_security=TRANSPORT, max_request_body_size=MAX_BODY)
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method.upper(),
        "scheme": "https", "path": MCP_PATH, "raw_path": MCP_PATH.encode(), "root_path": "",
        "query_string": query.encode("latin-1"), "headers": headers,
        "server": (host, 443), "client": (client or "", 0),
    }
    sent = False
    done = anyio.Event()
    status, response_headers, chunks = 500, [], []

    async def receive() -> dict:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        # The client is there until the answer is whole.
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        nonlocal status, response_headers
        if message["type"] == "http.response.start":
            status, response_headers = message["status"], list(message.get("headers") or [])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body") or b"")
            if not message.get("more_body"):
                done.set()

    # A session manager runs once, so each request has an app, and a manager, of its own.
    async with server.session_manager.run():
        await app(scope, receive, send)
    done.set()
    return status, response_headers, b"".join(chunks)


# An app's name as the log keeps it: up to three words of letters, digits, dots, dashes and underscores, each
# starting with a letter, so a version ("0.12.3"), a URL, or a machine's name in brackets is left behind.
APP_NAME = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,39}(?: [A-Za-z][A-Za-z0-9._-]{0,19}){0,2}")
# A crawler-style User-Agent names its product in "compatible; Name/1.0;" inside the brackets after a browser's "Mozilla/5.0".
COMPATIBLE = re.compile(r"[(;] ?compatible; ?([^;)]+)")


def _name(value: Any) -> str | None:
    """An app's name a client sent, for the log, or None: nothing past the name itself, and nothing at all from a
    value with an @ in it, which may hold an email address."""
    if not isinstance(value, str) or "@" in value:
        return None
    match = APP_NAME.match(value.strip())
    return match.group(0) if match else None


def _agent(user_agent: str) -> str | None:
    """The product a User-Agent names: its first product's name, or a crawler's after "compatible;"."""
    match = COMPATIBLE.search(user_agent) if user_agent.startswith("Mozilla/") else None
    token = (match.group(1) if match else user_agent).strip().split(" ", 1)[0].split("/", 1)[0]
    return _name(token)


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _caller(viewer_address: str, secret: str, day: str) -> str | None:
    """A key for the address in CloudFront-Viewer-Address ("198.51.100.7:51234", "2001:db8::1:51234"), or None
    without one: an HMAC of the day and the address under the origin's secret, cut to 16 hex digits. An IPv6
    address counts as its /64, the block one household or machine is usually given, so moving within it is one
    caller. The day is in the key, so a key can't follow a caller from one day to the next, and the secret, so
    no one without it can find a key's address by hashing every IPv4 address."""
    host, _, port = viewer_address.strip().rpartition(":")
    if not port.isdigit():
        return None
    host = host.strip("[]")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        address = address.ipv4_mapped or ipaddress.ip_network(f"{address}/64", strict=False).network_address
    digest = hmac.new(secret.encode(), f"{day}|{address}".encode(), hashlib.sha256).hexdigest()
    return digest[:16]


def _rpc(body: bytes) -> dict:
    """The JSON-RPC method; for a tool call or a prompt, its name, never its arguments; and for an initialize,
    the name the client gives itself in clientInfo (not its version or anything else it sends)."""
    message = _message(body)
    if message is None:
        return {}
    out = {}
    if isinstance(message.get("method"), str):
        out["rpc"] = message["method"][:64]
    params = message.get("params")
    if out.get("rpc") == "tools/call" and isinstance(params, dict) and isinstance(params.get("name"), str):
        out["tool"] = params["name"][:64]
    if out.get("rpc") == "prompts/get" and isinstance(params, dict) and isinstance(params.get("name"), str):
        # A prompt's name as a name: anything else a client sends there is left out.
        out["prompt"] = params["name"] if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", params["name"]) else "(other)"
    if out.get("rpc") == "initialize" and isinstance(params, dict) and isinstance(params.get("clientInfo"), dict):
        client = _name(params["clientInfo"].get("name"))
        if client:
            out["client"] = client
    return out


def retry_answer(body: bytes, text: str, seconds: int) -> dict:
    """An answer asking the client to try again in `seconds`, with `text` saying why, in a Retry-After header and
    in a form its model reads: for a tool call, the tool's error result (a 200), which a client hands to its model
    as it would any tool's error; for any other request, a 429 with a JSON-RPC error carrying the request's id and
    the wait in its data. A notification, or a body that isn't one JSON-RPC request, gets a plain-text 429."""
    message = _message(body)
    said = f"{text} Try again in {seconds} seconds."
    request_id = message.get("id") if message else None
    if message is None or "id" not in message or not _valid_id(request_id):
        answer = _plain(429, said)
    else:
        if message.get("method") == "tools/call":
            status, reply = 200, {"result": {"content": [{"type": "text", "text": said}], "isError": True}}
        else:
            status, reply = 429, {"error": {"code": RETRY_CODE, "message": said, "data": {"retryAfter": seconds}}}
        answer = {"statusCode": status, "body": json.dumps({"jsonrpc": "2.0", "id": request_id, **reply}),
                  "headers": {"content-type": "application/json", "cache-control": "no-store"},
                  "isBase64Encoded": False}
    answer["headers"]["retry-after"] = str(seconds)
    return answer


def _message(body: bytes) -> dict | None:
    """The JSON-RPC message a body holds, or None for one that isn't a single JSON object."""
    try:
        message = json.loads(body) if body else None
    except (ValueError, UnicodeDecodeError):
        return None
    return message if isinstance(message, dict) else None


def _valid_id(value: Any) -> bool:
    """A JSON-RPC request id: a string or an integer (not a bool, which JSON-RPC doesn't allow)."""
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def _plain(status: int, text: str) -> dict:
    headers = {"content-type": "text/plain; charset=utf-8", "cache-control": "no-store"}
    return {"statusCode": status, "headers": headers, "body": text, "isBase64Encoded": False}


_handler: Handler | None = None


def handler(event: dict, context: Any = None) -> dict:
    """The function's entry point (pipeline.meetings_lambda.handler)."""
    global _handler
    if _handler is None:
        _handler = Handler()
    return _handler(event, context)
