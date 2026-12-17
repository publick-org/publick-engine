import contextlib
import functools
import html
import http.server
import os
import re
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Saved PDFs stay in the test's data folder, never the town's real bucket.
os.environ["DOCUMENTS_LOCAL"] = "1"
# Fake servers answer a fixed list of requests: no robots.txt is asked for (pipeline/http.py ROBOTS_ENV).
# tests/test_robots.py turns it back on.
os.environ["PUBLICK_ROBOTS"] = "off"
# The tests' town: Gloucester's config, ward file, and share image, run against saved source data.
os.environ["PUBLICK_TOWN_DIR"] = str(Path(__file__).parent / "fixtures" / "town")
os.environ.pop("TOWN", None)
# Nor any network's shared settings (pipeline/config.py): the fixture town is in no network.
os.environ.pop("PUBLICK_NETWORK_DIR", None)
# Nor the private store, where a network keeps its costs (pipeline/cost_log.py), nor its budget: a test that
# needs them sets them, with a stand-in bucket.
for _key in ("PRIVATE_ENDPOINT", "PRIVATE_BUCKET", "PRIVATE_ACCESS_KEY_ID", "PRIVATE_SECRET_ACCESS_KEY",
             "SUMMARY_BUDGET", "SUMMARY_BUDGET_MONTH", "PUBLICK_SUMMARY_ALLOWANCE_SHARE", "PUBLICK_SUMMARY_BACKLOG_SHARE",
             "PUBLICK_SUMMARY_ALLOWANCE", "PUBLICK_SUMMARY_BACKLOG_ALLOWANCE",
             # Nor a network's table of the hosts' holds (pipeline/http.py SHARED_HOLDS_ENV).
             "DAILY_TABLE"):
    os.environ.pop(_key, None)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

import shutil  # noqa: E402

from fakes import (FIXTURES, FakeAnthropic, FakeBudgetDLS, FakeCensus, FakeCityClient, FakeDESE, FakeDrive,  # noqa: E402
                   FakeHousing, FakePermits, FakeSeeClickFix, shi_pdf_text)
from pipeline import (build_site, compute_311, fetch_311, fetch_addresses, fetch_budget, fetch_drive_meetings,  # noqa: E402
                      fetch_housing, fetch_meetings, fetch_minutes, fetch_permits, fetch_schools, summarize)
from pipeline.config import DATA_DIR as REAL_DATA_DIR  # noqa: E402
from pipeline.states.ma import housing as ma_housing  # noqa: E402
from pipeline.config import load_config  # noqa: E402

TZ = ZoneInfo("America/New_York")
FETCHED_AT = datetime(2026, 9, 26, 12, 0, tzinfo=TZ)
BUILT_AT = datetime(2026, 10, 2, 7, 0, tzinfo=TZ)


def calculated_notes(page: str) -> list[str]:
    """The text of each "Calculated by Publick" note on a built page, without its markup."""
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", note))).strip()
            for note in re.findall(r'<div class="credit calculated">(.*?)</div>', page, re.S)]


def make_fixture_data(data_dir: Path) -> None:
    """Run every pipeline step offline against saved source data.

    The meetings pipeline runs twice; the second run simulates the city
    cancelling one meeting and deleting another, so change history is
    exercised. Agenda previews come from a stand-in model client.
    """
    config = load_config("gloucester")
    fetch_meetings.run(config, FakeCityClient(), data_dir, now=FETCHED_AT)
    feed = (FIXTURES / "civicplus_calendar.xml").read_text()
    feed = feed.replace("6:00 PM Licensing Board Special Meeting", "CANCELLED - 6:00 PM Licensing Board Special Meeting")
    start = feed.index("<item", feed.index("Committee for the Arts") - 400)
    feed = feed[:start] + feed[feed.index("</item>", start) + len("</item>"):]
    fetch_meetings.run(config, FakeCityClient(feed=feed.encode()), data_dir, now=FETCHED_AT.replace(day=27))
    fetch_minutes.run(config, FakeCityClient(), data_dir, now=FETCHED_AT)
    fetch_drive_meetings.run(config, FakeDrive(), data_dir, now=FETCHED_AT)
    summarize.run(config, FakeAnthropic(), data_dir, limit=50, now=FETCHED_AT)

    shutil.copytree(REAL_DATA_DIR / "static", data_dir / "static")
    # The address box's ranges, from the saved extract; its downloads kept with the test's data.
    downloads, fetch_addresses.DOWNLOADS = fetch_addresses.DOWNLOADS, data_dir.parent / "addrfeat"
    try:
        fetch_addresses.run(config, FakeCensus(), data_dir, now=FETCHED_AT)
    finally:
        fetch_addresses.DOWNLOADS = downloads
    fetch_311.save_json(data_dir / "finance" / "tax_bill.json", {
        "source_url": "https://dls-gw.dor.state.ma.us/reports/rdPage.aspx", "years": [
            {"fiscal_year": 2025, "average_bill": 9224}, {"fiscal_year": 2026, "average_bill": 9502}]})
    fetch_311.save_json(data_dir / "labor" / "unemployment.json", {
        "source_url": "https://data.bls.gov/timeseries/LAUCT252615000000003", "months": [
            {"year": 2025, "month": 7, "rate": 5.3}, {"year": 2026, "month": 7, "rate": 4.8, "preliminary": True}]})
    fetch_schools.run(config, FakeDESE(), data_dir, now=FETCHED_AT)
    fetch_budget.run(config, FakeBudgetDLS(), data_dir, now=FETCHED_AT)
    real_pdf_text, ma_housing.pdf_text = ma_housing.pdf_text, shi_pdf_text
    try:
        fetch_housing.run(config, FakeHousing(), data_dir, now=FETCHED_AT)
    finally:
        ma_housing.pdf_text = real_pdf_text
    fetch_permits.run(config, FakePermits(), data_dir, now=FETCHED_AT)
    fetch_311.run(config, FakeSeeClickFix(), data_dir, now=FETCHED_AT, detail_limit=80)
    fetch_311.save_json(data_dir / "311" / "scorecard.json", compute_311.compute(config, data_dir, now=FETCHED_AT))


def _build_fixture_site() -> Path:
    """The fixture town's data and site. Built as conftest is imported, before pytest captures output, so what the
    steps print (fetch_311's summary, the build's progress) goes to build.log beside them, not into pytest's report:
    under pytest-xdist, each worker's would be printed whenever it exits, after the summary."""
    base = Path(tempfile.mkdtemp(prefix="publick-test-"))
    with open(base / "build.log", "w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        make_fixture_data(base / "data")
        build_site.build("gloucester", base / "site", data_dir=base / "data", now=BUILT_AT)
    return base


FIXTURE_BASE = _build_fixture_site()
SITE_DIR = FIXTURE_BASE / "site"
DATA_DIR = FIXTURE_BASE / "data"
# Every built page, as a URL path, but a moved page, which sends the browser on (the page it points to is
# checked).
PAGE_PATHS = sorted(
    build_site.url_for(p.relative_to(SITE_DIR)) for p in SITE_DIR.rglob("*.html")
    if p.name != "404.html" and 'http-equiv="refresh"' not in p.read_text(encoding="utf-8")
)


@pytest.fixture(scope="session")
def site_dir():
    return SITE_DIR


@pytest.fixture(scope="session")
def data_dir():
    return DATA_DIR


@pytest.fixture(scope="session")
def config():
    return load_config("gloucester")


@pytest.fixture(scope="session")
def page_files(site_dir):
    return sorted(site_dir.rglob("*.html"))


class _Handler(http.server.SimpleHTTPRequestHandler):
    """Static server that mimics GitHub Pages: /foo -> /foo/index.html, 404.html for misses."""

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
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


@contextlib.contextmanager
def serve(site_dir):
    """A built site on a local port, for the browser checks."""
    handler = functools.partial(_Handler, directory=str(site_dir))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


@pytest.fixture(scope="session")
def server_url(site_dir):
    with serve(site_dir) as url:
        yield url


@pytest.fixture(scope="module")
def browser():
    """Chromium, for a module's browser tests. They skip where Playwright or its browser isn't installed, except in
    CI (which sets CI), where the workflow installs both and a test that can't run is a failure."""
    if os.environ.get("CI"):
        import playwright.sync_api as playwright_api
    else:
        playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except playwright_api.Error as e:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"no browser to launch: {str(e).splitlines()[0]}")
        yield b
        b.close()


@pytest.fixture(autouse=True)
def pdfs_read_anew():
    """Each test reads its PDFs anew: what a run keeps of the PDFs it sends (pipeline/summarize.py's text_and_images()
    and SENT_SIZES) isn't carried from one test into the next, which may change how they're read."""
    yield
    from pipeline import summarize
    summarize.text_and_images.cache_clear()
    summarize.SENT_SIZES.clear()


@pytest.fixture(autouse=True)
def hosts_asked_anew():
    """Each test is a process of its own as far as Retry-After goes: a host that asked one test's client to keep away
    for longer than is waited (pipeline/http.py PAST_CAP) is asked as usual by the next."""
    from pipeline import http
    http.PAST_CAP.clear()
    http.PAST_CAP_NOTED.clear()
    yield
    http.PAST_CAP.clear()
    http.PAST_CAP_NOTED.clear()
