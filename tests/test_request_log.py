"""Every request a run makes, a line each, when PUBLICK_REQUEST_LOG names a file (pipeline/request_log.py)."""

import contextlib
import hashlib
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import requests
from requests.adapters import HTTPAdapter

from pipeline import request_log
from pipeline.http import PoliteClient

ENGINE = Path(__file__).parent.parent


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status: int, body: bytes = b"", headers: dict | None = None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/page"):
            self.answer(200, b"<p>Agendas</p>", {"Content-Type": "text/html; charset=utf-8"})
        elif self.path == "/moved":
            self.answer(302, b"", {"Location": "/page"})
        elif self.path == "/elsewhere":
            self.answer(301, b"", {"Location": "http://localhost:1/page"})
        elif self.path == "/check":
            self.answer(403, b"<title>Just a moment...</title>", {"Content-Type": "text/html"})
        else:
            self.answer(404)


@contextlib.contextmanager
def serve():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


@pytest.fixture
def log(monkeypatch, tmp_path):
    """The hook installed for the test alone, logging to a file; the lines it wrote."""
    monkeypatch.setattr(HTTPAdapter, "send", HTTPAdapter.send)
    monkeypatch.setenv("TOWN", "gloucester")
    monkeypatch.setenv(request_log.STEP_ENV, "Fetch meetings")
    path = tmp_path / "requests.jsonl"
    request_log.install(str(path))
    return lambda: [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # Not through a proxy the environment names: the server is local.
    return s


def test_a_request_is_logged_with_its_answer(log):
    with serve() as url:
        session().get(f"{url}/page?key=secret#top")
    [line] = log()
    assert line["town"] == "gloucester" and line["step"] == "Fetch meetings"
    assert (line["method"], line["host"], line["path"], line["status"]) == ("GET", "127.0.0.1", "/page", 200)
    assert line["type"] == "text/html" and line["bytes"] == 14
    assert line["sha256"] == hashlib.sha256(b"<p>Agendas</p>").hexdigest()[:16]
    assert "secret" not in json.dumps(line) and "error" not in line and "browser_check" not in line


def test_a_paths_parameters_are_left_out(log):
    with serve() as url:
        session().get(f"{url}/page;jsessionid=ABC123")
    assert log()[0]["path"] == "/page" and "ABC123" not in json.dumps(log())


def test_a_relative_log_is_one_file_wherever_a_step_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(HTTPAdapter, "send", HTTPAdapter.send)
    monkeypatch.chdir(tmp_path)
    request_log.install("requests.jsonl")
    (tmp_path / "town").mkdir()
    monkeypatch.chdir(tmp_path / "town")
    with serve() as url:
        session().get(f"{url}/page")
    assert (tmp_path / "requests.jsonl").exists() and not (tmp_path / "town" / "requests.jsonl").exists()


def test_each_hop_of_a_redirect_is_its_own_line(log):
    with serve() as url:
        response = session().get(f"{url}/moved")
    assert response.text == "<p>Agendas</p>"
    moved, page = log()
    assert (moved["path"], moved["status"], moved["location"]) == ("/moved", 302, "127.0.0.1")
    assert "bytes" not in moved
    assert (page["path"], page["status"]) == ("/page", 200)


def test_a_redirect_names_the_host_it_leads_to(log):
    with serve() as url:
        session().get(f"{url}/elsewhere", allow_redirects=False)
    assert log()[0]["location"] == "localhost"


def test_a_browser_check_is_marked(log):
    with serve() as url:
        session().get(f"{url}/check")
    [line] = log()
    assert line["status"] == 403 and line["browser_check"] is True


def test_no_answer_is_logged_with_the_errors_name_and_still_raised(log):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(requests.ConnectionError):
        session().get(f"http://127.0.0.1:{port}/page", timeout=5)
    [line] = log()
    assert line["status"] is None and line["error"] == "ConnectionError" and line["host"] == "127.0.0.1"


def test_a_stream_is_left_unread(log):
    with serve() as url:
        response = session().get(f"{url}/page", stream=True)
        [line] = log()
        assert line["status"] == 200 and "bytes" not in line
        assert response.content == b"<p>Agendas</p>"


def test_the_shared_client_is_logged_too(log):
    client = PoliteClient("publick-test", delay=0)
    client.session.trust_env = False
    with serve() as url:
        client.get(f"{url}/page")
    assert [(line["path"], line["status"]) for line in log()] == [("/page", 200)]


def test_installing_twice_logs_once(log, tmp_path):
    request_log.install(str(tmp_path / "other.jsonl"))
    with serve() as url:
        session().get(f"{url}/page")
    assert len(log()) == 1 and not (tmp_path / "other.jsonl").exists()


def test_a_log_that_cant_be_written_doesnt_stop_the_request(monkeypatch, tmp_path):
    monkeypatch.setattr(HTTPAdapter, "send", HTTPAdapter.send)
    request_log.install(str(tmp_path / "missing" / "requests.jsonl"))
    with serve() as url:
        assert session().get(f"{url}/page").status_code == 200


def test_a_steps_process_logs_from_its_start_when_asked(tmp_path):
    """pipeline/__init__.py installs the hook, so a step's module needn't."""
    path = tmp_path / "requests.jsonl"
    script = "import sys, requests, pipeline; s = requests.Session(); s.trust_env = False; s.get(sys.argv[1])"
    with serve() as url:
        env = {**os.environ, request_log.LOG_ENV: str(path), "TOWN": "lowell", request_log.STEP_ENV: "Fetch minutes"}
        subprocess.run([sys.executable, "-c", script, f"{url}/page"], env=env, cwd=ENGINE, check=True)
        env.pop(request_log.LOG_ENV)
        subprocess.run([sys.executable, "-c", script, f"{url}/page"], env=env, cwd=ENGINE, check=True)
    [line] = [json.loads(line) for line in path.read_text().splitlines()]
    assert (line["town"], line["step"], line["path"]) == ("lowell", "Fetch minutes", "/page")
