"""A line for every HTTP request a run makes, when PUBLICK_REQUEST_LOG names a file.

Which hosts a town's sources reach, and what each answered: a source that refuses, times out, or answers
with a browser check shows here by host, where a step's error names only the first. pipeline/__init__.py
puts the hook on requests' transport adapter as each step's process starts, so it sees every request made
with requests, PoliteClient's and the readers' own alike, and each hop of a redirect. A browser's requests
(Playwright) and boto3's aren't seen. Processes run side by side append to the same file, a line each.
Requests behave as before, but for two things nothing in the engine reads: a response's elapsed time
includes reading its body, and response hooks run with the body already read.

This module loads with the standard library alone (pipeline.network imports it), and requests only when
the hook is installed.

Each line is a JSON object:
  time, town, step   when, and the town and step (TOWN, PUBLICK_STEP) the process was started for
  method, host, path the request, without its query, fragment or ;parameters, which may carry a key
                     or a session
  status             the answer's status, or null when none came
  error              the exception's name when no answer came, or its body couldn't be read
  ms                 how long it took, the body included when it was read
  bytes, sha256      the body's size and the first 16 hex digits of its SHA-256, when it was read
                     whole (not a stream, nor a redirect's)
  type               the answer's media type, without its parameters
  location           the host a redirect leads to
  browser_check      true when the answer is a browser check (pipeline/http.py)
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

LOG_ENV = "PUBLICK_REQUEST_LOG"
# The step a process was started for, set by pipeline.update and pipeline.network for each.
STEP_ENV = "PUBLICK_STEP"
# The longest path kept, in characters.
MAX_PATH = 300


def entry(request, started: float, response=None, error: BaseException | None = None) -> dict:
    parts = urlsplit(request.url)
    line = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "town": os.environ.get("TOWN"),
            "step": os.environ.get(STEP_ENV), "method": request.method, "host": parts.hostname,
            "path": parts.path.split(";")[0][:MAX_PATH], "status": response.status_code if response is not None else None,
            "ms": round((time.monotonic() - started) * 1000)}
    if error is not None:
        line["error"] = type(error).__name__
    if response is None:
        return line
    from pipeline.http import is_browser_check
    media = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if media:
        line["type"] = media
    if response.is_redirect and response.headers.get("Location"):
        line["location"] = urlsplit(urljoin(request.url, response.headers["Location"])).hostname
    content = response.__dict__.get("_content")
    if isinstance(content, bytes):
        line["bytes"] = len(content)
        line["sha256"] = hashlib.sha256(content).hexdigest()[:16]
    # A stream's body isn't read here, so only Cloudflare's header can say.
    if (is_browser_check(response) if isinstance(content, bytes)
            else response.headers.get("cf-mitigated") == "challenge"):
        line["browser_check"] = True
    return line


def record(path: str, line: dict) -> None:
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, separators=(",", ":")) + "\n")
    except OSError:
        pass  # The log is for looking at afterwards; the request goes on without it.


def install(path: str) -> None:
    """Log every request requests sends, from now on in this process, to the file at path. Once only, and
    not at all where requests isn't installed (a job that makes no requests with it)."""
    try:
        from requests.adapters import HTTPAdapter
    except ImportError:
        return
    # Each step may run in its own folder (pipeline.network runs them in the town's): one file for all.
    path = os.path.abspath(path)
    original = HTTPAdapter.send
    if getattr(original, "logs_requests", False):
        return

    def send(self, request, *args, **kwargs):
        stream = kwargs.get("stream", args[0] if args else False)
        started = time.monotonic()
        try:
            response = original(self, request, *args, **kwargs)
        except Exception as e:
            record(path, entry(request, started, error=e))
            raise
        if not stream and not response.is_redirect:
            # Read here rather than by the session just after, so its size and hash can be logged; a body
            # that fails to be read fails the request just as it would have there.
            try:
                response.content
            except Exception as e:
                record(path, entry(request, started, response, error=e))
                raise
        record(path, entry(request, started, response))
        return response

    send.logs_requests = True
    HTTPAdapter.send = send
