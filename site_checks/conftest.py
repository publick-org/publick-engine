"""Checks for one town's built site, run by the town workflow before it deploys.

PUBLICK_SITE_DIR is the built site (_site). The town's config comes from
PUBLICK_TOWN_DIR or the current directory, as for every other command.

    python -m pytest <engine>/site_checks
"""

import contextlib
import faulthandler
import functools
import http.server
import os
import signal
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import build_site  # noqa: E402
from pipeline.config import DEFAULT_TOWN, TOWN_DIR, load_config  # noqa: E402
from site_checks.pages import redirects, sample  # noqa: E402

SITE_DIR = Path(os.environ.get("PUBLICK_SITE_DIR") or TOWN_DIR / "_site").resolve()
if not (SITE_DIR / "index.html").exists():
    raise pytest.UsageError(f"No built site at {SITE_DIR}. Build it first, or set PUBLICK_SITE_DIR.")
PAGE_PATHS = sorted(build_site.url_for(p.relative_to(SITE_DIR)) for p in SITE_DIR.rglob("*.html") if p.name != "404.html")


def _page_file(path: str) -> Path:
    return SITE_DIR / (path.lstrip("/") + ("index.html" if path.endswith("/") else ""))


def _page_size(path: str) -> int:
    return _page_file(path).stat().st_size


# The site's languages: English at the root, any other under /<language>/.
LANGUAGES = build_site.languages(load_config(DEFAULT_TOWN))
PREFIXES = {lang: "" if lang == "en" else f"/{lang}" for lang in LANGUAGES}

# The pages the browser checks run on: all of them, or a sample (site_checks/pages.py).
HAND_WRITTEN = {prefix + build_site.url_for(p.relative_to(build_site.PAGES_DIR))
                for p in build_site.PAGES_DIR.rglob("*.html") for prefix in PREFIXES.values()}
# A page that sends the reader on at once (a moved meeting's) is left out (site_checks/pages.py).
_STAYING = [p for p in PAGE_PATHS if not redirects(_page_file(p).read_text(encoding="utf-8"))]
BROWSER_PATHS = (sample(_STAYING, _page_size, HAND_WRITTEN) if os.environ.get("PUBLICK_CHECK_PAGES") == "sample"
                 else _STAYING)


@pytest.fixture(scope="session")
def site_dir():
    return SITE_DIR


@pytest.fixture(scope="session")
def config():
    return load_config(DEFAULT_TOWN)


@pytest.fixture(scope="session")
def page_files():
    return sorted(SITE_DIR.rglob("*.html"))


class _Handler(http.server.SimpleHTTPRequestHandler):
    """Static server that mimics GitHub Pages: /foo -> /foo/index.html, 404.html for misses."""

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        # A missing page in another language gets that language's 404 page, as from the Worker.
        lang = self.path.lstrip("/").split("/", 1)[0]
        page = Path(self.directory) / lang / "404.html"
        if not (lang and lang in LANGUAGES and page.exists()):
            page = Path(self.directory) / "404.html"
        if code == 404 and page.exists():
            body = page.read_bytes()
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            super().send_error(code, message, explain)


@pytest.fixture(scope="session")
def server_url():
    handler = functools.partial(_Handler, directory=str(SITE_DIR))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


# The longest a browser check may take, in seconds (PUBLICK_CHECK_SECONDS; 0 for no limit), and the longest a
# browser may take to start or close. A browser that crashed or stalled (short of memory) would otherwise hold its
# worker until the step's own timeout, and that would stop every check with nothing said about which page. One past
# it is stopped with its worker, saying where it waited: pytest-xdist counts the check failed and starts a fresh
# worker, with a browser of its own, for the rest (a Playwright call stopped partway leaves the old one's connection
# unusable). Run without workers, the run stops there. Checks that don't use a browser have no limit of their own:
# their time grows with a town's size.
def _check_seconds() -> int:
    try:
        return max(0, int(os.environ.get("PUBLICK_CHECK_SECONDS") or 120))
    except ValueError:
        return 120


CHECK_SECONDS = _check_seconds()
_config = None


def pytest_configure(config):
    global _config
    _config = config


@contextlib.contextmanager
def time_limit(what: str):
    """Stop this process (a pytest-xdist worker) if what's inside takes more than CHECK_SECONDS."""
    if not CHECK_SECONDS or not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(signum, frame):
        # Out of pytest's capture, which os._exit would throw away.
        capture = _config.pluginmanager.getplugin("capturemanager") if _config else None
        if capture:
            capture.suspend_global_capture(in_=True)
        print(f"\n{what} took more than {CHECK_SECONDS} seconds: stopped. Where it waited:", file=sys.stderr, flush=True)
        faulthandler.dump_traceback(all_threads=False)
        os._exit(1)

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(CHECK_SECONDS)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    if "browser" not in item.fixturenames:
        return (yield)
    with time_limit(item.nodeid):
        return (yield)
