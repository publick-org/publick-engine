"""Meetings from a city's Granicus IQM2 portal (pipeline/iqm2.py, pipeline/fetch_iqm2_meetings.py): Providence's
calendar list, saved and cut down to eight rows (tests/fixtures/iqm2_providence_calendar.html), served a range of
dates at a time as the portal serves it."""

import copy
import re
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import fetch_iqm2_meetings, iqm2, meeting_sources
from pipeline.http import FetchError, RateLimited, refusal
from pipeline.meeting_store import load_store

HOST = "providenceri.iqm2.com"
NOW = datetime(2026, 10, 20, 7, 0, tzinfo=TZ)
PDF = (FIXTURES / "malden_minutes.pdf").read_bytes()
PAGE = (FIXTURES / "iqm2_providence_calendar.html").read_text()
ROWS = [m.group(0) for m in iqm2.ROW.finditer(PAGE)]
HEAD, TAIL = PAGE[:PAGE.index(ROWS[0])], "</div>\n</form></body></html>\n"


def listing(rows: list[str], start: date, end: date, count: int | None = None, groups: str = "All Meeting Groups") -> str:
    """The calendar's list of these rows, its summary saying it shows `count` of them (all, unless given) from start
    to end, as the portal writes it."""
    said = (f"Displaying {len(rows) if count is None else count} meetings from {start.month}/{start.day}/{start.year} "
            f"to {end.month}/{end.day}/{end.year} for {groups}")
    return re.sub(r"Displaying [^<]*", said, HEAD) + "".join(rows) + TAIL


def providence() -> dict:
    """[iqm2_meetings] as Providence's config would have it."""
    return {"host": HOST, "page_url": f"https://{HOST}/Citizens/Default.aspx", "source_name": "Providence City Clerk",
            "since": "2026-07-01", "exclude": ["Providence/Cranston Workforce Development Board"],
            "bodies": {"Providence School Board": "School Board",
                       "Historic District Commission": "Historic District Commission"}}


def row_date(row: str) -> date:
    """A row's day, from its title, as the portal files it, whether or not the reader can read the row; a row with
    no day in it is filed under NOW's."""
    found = re.search(r"[A-Z]+, ([A-Z]+ \d{1,2}, \d{4})", row)
    return datetime.strptime(found.group(1).title(), "%B %d, %Y").date() if found else NOW.date()


class FakeIQM2:
    """Serves the saved calendar, each request only the rows in its range of dates, and a PDF for each file, as
    the portal does; `rows` replaces the calendar's rows, `refuse`, `missing` and `html` name files (by their
    ID=) answered 403, 404 or with a web page, and `checked` makes every file a browser check."""

    def __init__(self, rows=None, refuse=(), missing=(), html=(), checked=False, page=None, failing_before=None,
                 timeout=(), server=(), rate_limited=()):
        self.rows = ROWS if rows is None else rows
        self.refuse, self.missing, self.html, self.checked = set(refuse), set(missing), set(html), checked
        # page: a function of (start, end) giving the page instead; failing_before: ranges starting before this day fail.
        self.page, self.failing_before, self.timeout = page, failing_before, set(timeout)
        self.server, self.rate_limited = set(server), set(rate_limited)
        self.urls, self.request_count = [], 0

    def calendars(self) -> list[tuple[str, str]]:
        found = []
        for url in self.urls:
            if "Calendar.aspx" in url:
                query = parse_qs(urlsplit(url).query)
                found.append((query["From"][0], query["To"][0]))
        return found

    def get(self, url: str, retries: int | None = None) -> FakeResponse:
        self.urls.append(url)
        self.request_count += 1
        assert urlsplit(url).hostname == HOST
        if "Calendar.aspx" in url:
            query = parse_qs(urlsplit(url).query)
            start, end = (datetime.strptime(query[k][0], "%m/%d/%Y").date() for k in ("From", "To"))
            assert query["View"] == ["List"]
            if self.failing_before and start < self.failing_before:
                raise FetchError(f"{url}: HTTP 500", 500)
            if self.page is not None:
                return FakeResponse(self.page(start, end).encode())
            return FakeResponse(listing([r for r in self.rows if start <= row_date(r) <= end], start, end).encode())
        if "FileOpen.aspx" in url:
            file_id = parse_qs(urlsplit(url).query)["ID"][0]
            if self.checked:
                raise refusal("browser_check", f"{url}: a browser check", 403)
            if file_id in self.refuse:
                raise FetchError(f"{url}: HTTP 403", 403)
            if file_id in self.timeout:
                raise FetchError(f"{url}: Read timed out.", None, "timeout")
            if file_id in self.server:
                raise FetchError(f"{url}: HTTP 503", 503)
            if file_id in self.rate_limited:
                raise RateLimited(f"{url}: asked for no requests for an hour", 503, "rate_limited")
            if file_id in self.missing:
                raise FetchError(f"{url}: HTTP 404", 404)
            if file_id in self.html:
                return FakeResponse(b"<html><body>Sorry</body></html>")
            return FakeResponse(PDF + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def town(config):
    town = copy.deepcopy(config)
    town["iqm2_meetings"] = providence()
    return town


def run(town, tmp_path, client=None, now=NOW):
    client = client or FakeIQM2()
    status = fetch_iqm2_meetings.run(town, client, tmp_path, now=now)
    return status, load_store(tmp_path), client


def ours(store: dict) -> dict:
    return {m["id"]: m for m in store.values() if m.get("source") == "iqm2"}


# ---- The calendar ---------------------------------------------------------------------------

def test_providences_calendar():
    rows = iqm2.parse_calendar(PAGE, HOST)
    assert [(r["id"], r["date"], r["start_time"], r["board"], r["type"], r["status"]) for r in rows] == [
        ("15698", "2026-10-01", "18:00", "City Council", "Regular Council Meeting", "scheduled"),
        ("16138", "2026-10-06", "16:45", "Historic District Commission", "Special Meeting", "scheduled"),
        ("16148", "2026-10-08", "16:30", "Board of Licenses", "Regular Meeting", "cancelled"),
        ("16171", "2026-10-14", "17:30", "Providence School Board", "Finance Committee", "scheduled"),
        ("16149", "2026-10-15", "16:30", "Board of Licenses", "Regular Meeting", "scheduled"),
        ("16189", "2026-10-21", "18:00", "Providence School Board", "Regular Meeting", "scheduled"),
        # Listed at midnight: no time.
        ("16190", "2026-10-26", None, "Special Committee for Commemorative Works", "Regular Meeting", "scheduled"),
        ("16196", "2026-11-02", "09:00", "Providence/Cranston Workforce Development Board", "Regular Meeting",
         "scheduled")]
    licenses = rows[4]
    # The agenda and the minutes, not their packets; the video's player; the place, a line each.
    assert licenses["agenda_url"] == f"https://{HOST}/Citizens/FileOpen.aspx?Type=14&ID=13177&Inline=True"
    assert licenses["minutes_url"] == f"https://{HOST}/Citizens/FileOpen.aspx?Type=15&ID=12409&Inline=True"
    assert licenses["video_url"] == f"https://{HOST}/Citizens/SplitView.aspx?Mode=Video&MeetingID=16149"
    assert licenses["location"].startswith("444 Westminster St., 1st Fl., Conf. Room, Joseph A. Doorley")
    # A row with no minutes yet, or no video, links none.
    assert rows[1]["minutes_url"] is None and rows[1]["video_url"] is None
    # A cancelled meeting's row links nothing.
    assert rows[2]["agenda_url"] is None


def test_a_title_with_quotes_in_it():
    # The portal leaves a quote in a title as it is: the location is read whole, and an attribute after
    # the title still ends it.
    row = ROWS[0].replace("City Council Chamber", 'Committee "B"')
    assert 'Committee "B"' in row
    assert iqm2.parse_row(row, HOST)["location"] == (
        'Committee "B" (3rd Floor), 3rd Floor City Hall, 25 Dorrance Street, Providence, RI 02903')
    detail = iqm2.DETAIL.search(row)
    after = row[:detail.end(3) + 1] + ' class="x"' + row[detail.end(3) + 1:]
    assert iqm2.parse_row(after, HOST)["location"] == iqm2.parse_row(row, HOST)["location"]


def test_a_page_that_isnt_the_whole_list():
    first, last = date(2026, 10, 1), date(2026, 12, 31)
    assert iqm2.listing_problem(PAGE, first, last, iqm2.row_count(PAGE)) is None
    assert iqm2.summary(PAGE) == (8, first, last, "All Meeting Groups")
    # The list with nothing in its range is still the list.
    empty = listing([], first, last)
    assert iqm2.parse_calendar(empty, HOST) == [] and iqm2.listing_problem(empty, first, last, 0) is None
    # Not the list: a maintenance page, the month view (it links the list view), another range, some groups only,
    # and a list cut short.
    assert "not the portal's calendar list" in iqm2.listing_problem(
        '<html><body>Down for maintenance <a id="ContentPlaceholder1_lnkListView">List</a></body></html>', first, last, 0)
    assert "not the range asked for" in iqm2.listing_problem(listing(ROWS, first, date(2026, 10, 31)), first, last, 8)
    assert "only" in iqm2.listing_problem(listing(ROWS, first, last, groups="City Council"), first, last, 8)
    assert "says 9 meetings and shows 8" in iqm2.listing_problem(listing(ROWS, first, last, count=9), first, last, 8)


def test_board_names():
    rows = {r["id"]: r for r in iqm2.parse_calendar(PAGE, HOST)}
    bodies, exclude = providence()["bodies"], providence()["exclude"]
    # A Type that names a committee is the board's committee; a mapped board's committee takes its site name.
    assert iqm2.portal_name(rows["16171"]) == "Providence School Board Finance Committee"
    assert iqm2.board_for(rows["16171"], bodies, exclude) == "School Board Finance Committee"
    assert iqm2.board_for(rows["16189"], bodies, exclude) == "School Board"
    # A Type that's a kind of meeting, even one naming a body, isn't a committee.
    assert iqm2.portal_name(rows["15698"]) == "City Council"
    # Any other body keeps the portal's name; an excluded one is left out.
    assert iqm2.board_for(rows["16149"], bodies, exclude) == "Board of Licenses"
    assert iqm2.board_for(rows["16196"], bodies, exclude) is None
    # A committee mapped by its own name wins over its board's.
    assert iqm2.board_for(rows["16171"], {**bodies, "Providence School Board Finance Committee": "Finance"}, []) == "Finance"


def test_ranges_and_addresses():
    assert iqm2.calendar_url(HOST, date(2026, 7, 1), date(2026, 9, 30)) == (
        f"https://{HOST}/Citizens/Calendar.aspx?From=7/1/2026&To=9/30/2026&View=List")
    # Newest first.
    assert fetch_iqm2_meetings.ranges(date(2026, 1, 1), date(2026, 4, 5), 31) == [
        (date(2026, 3, 6), date(2026, 4, 5)), (date(2026, 2, 3), date(2026, 3, 5)), (date(2026, 1, 3), date(2026, 2, 2)),
        (date(2026, 1, 1), date(2026, 1, 2))]
    assert fetch_iqm2_meetings.ranges(date(2026, 1, 1), date(2026, 1, 1), 92) == [(date(2026, 1, 1), date(2026, 1, 1))]


# ---- A run ------------------------------------------------------------------------------------

def test_a_first_run(town, tmp_path):
    status, store, client = run(town, tmp_path)
    # From since to 60 days ahead, 92 days a request, newest first.
    assert client.calendars() == [("9/19/2026", "12/19/2026"), ("7/1/2026", "9/18/2026")]
    meetings = ours(store)
    assert sorted(meetings) == ["iqm2-15698", "iqm2-16138", "iqm2-16148", "iqm2-16149", "iqm2-16171", "iqm2-16189",
                                "iqm2-16190"]
    assert status["excluded"] == ["Providence/Cranston Workforce Development Board"]
    finance = meetings["iqm2-16171"]
    assert (finance["body"], finance["date"], finance["start_time"]) == ("School Board Finance Committee", "2026-10-14", "17:30")
    assert finance["source_url"] == f"https://{HOST}/Citizens/Detail_Meeting.aspx?ID=16171"
    assert finance["source_name"] == "Providence City Clerk"
    assert meetings["iqm2-16148"]["status"] == "cancelled"
    assert meetings["iqm2-16138"]["special"] and meetings["iqm2-16138"]["title"] != meetings["iqm2-16149"]["title"]
    assert meetings["iqm2-16149"]["video_url"].endswith("MeetingID=16149")
    # Every agenda and minutes linked is saved: 6 agendas (not the cancelled meeting's) and 3 minutes.
    assert status["documents_added"] == 9
    assert [d["source_url"] for d in meetings["iqm2-16149"]["minutes"]] == [meetings["iqm2-16149"]["minutes_url"]]
    assert meetings["iqm2-16149"]["agendas"][0]["posted_on"] == fetch_iqm2_meetings.POSTED_ON
    assert not meetings["iqm2-16148"].get("agendas")
    # No packets asked for.
    assert not [u for u in client.urls if "Type=1&" in u or "Type=12&" in u]
    assert status["history_from"] == "2026-07-01"


def test_later_runs_read_the_recent_months(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2026-01-01"
    status, store, client = run(town, tmp_path)
    # The window, then the history back to since.
    assert client.calendars() == [("9/19/2026", "12/19/2026"), ("6/22/2026", "9/18/2026"), ("3/22/2026", "6/21/2026"),
                                  ("1/1/2026", "3/21/2026")]
    assert status["history_from"] == "2026-01-01"
    status, store, client = run(town, tmp_path)
    # 120 days back, to 60 ahead: two requests, and nothing saved twice.
    assert client.calendars() == [("9/19/2026", "12/19/2026"), ("6/22/2026", "9/18/2026")]
    assert status["documents_added"] == 0 and status["history_from"] == "2026-01-01"
    # since moved earlier: only the history not read before.
    town["iqm2_meetings"]["since"] = "2025-12-01"
    status, store, client = run(town, tmp_path)
    assert client.calendars()[2:] == [("12/1/2025", "12/31/2025")]
    assert status["history_from"] == "2025-12-01"


def test_documents_wait_past_the_runs_limit(town, tmp_path):
    town["iqm2_meetings"]["max_documents_per_run"] = 3
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 3
    # Newest meetings first.
    saved = sorted(m["date"] for m in ours(store).values() if m.get("agendas"))
    assert saved == ["2026-10-21", "2026-10-26"] and ours(store)["iqm2-16190"].get("minutes")
    assert status["documents_waiting"] > 0
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 3


def test_a_meeting_no_longer_listed(town, tmp_path):
    run(town, tmp_path)
    # The School Board's meeting of October 21 leaves the calendar: no longer listed. A past meeting gone stays.
    rows = [r for r in ROWS if "ID=16189" not in r and "ID=15698" not in r]
    status, store, _ = run(town, tmp_path, FakeIQM2(rows=rows))
    assert ours(store)["iqm2-16189"]["listed"] is False
    assert ours(store)["iqm2-15698"].get("listed", True) is True
    # Listed again.
    status, store, _ = run(town, tmp_path)
    assert ours(store)["iqm2-16189"]["listed"] is True


def test_a_document_posted_again_is_saved_as_the_newest(town, tmp_path):
    run(town, tmp_path)
    rows = [r.replace("Type=14&ID=13177", "Type=14&ID=13999") for r in ROWS]
    status, store, client = run(town, tmp_path, FakeIQM2(rows=rows))
    agendas = ours(store)["iqm2-16149"]["agendas"]
    assert status["documents_added"] == 1 and len(agendas) == 2 and "ID=13999" in agendas[-1]["source_url"]


def test_a_refusal_ends_the_runs_downloads(town, tmp_path):
    # The newest meeting's agenda (Workforce's is excluded; Commemorative Works' is newest) is refused.
    status, store, client = run(town, tmp_path, FakeIQM2(refuse={"13190"}))
    assert status["documents_added"] == 0 and "HTTP 403" in status["stopped"]
    assert sum("FileOpen" in u for u in client.urls) == 1
    # The links are kept, and the next run tries again.
    assert ours(store)["iqm2-16190"]["agenda_url"]
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 9


def test_a_missing_document_waits_a_week(town, tmp_path):
    status, store, client = run(town, tmp_path, FakeIQM2(missing={"13177"}, html={"12409"}))
    assert status["documents_added"] == 7
    assert set(status["failed_documents"]) == {ours(store)["iqm2-16149"]["agenda_url"],
                                               ours(store)["iqm2-16149"]["minutes_url"]}
    assert status["not_pdf"] == [ours(store)["iqm2-16149"]["minutes_url"]]
    status, store, client = run(town, tmp_path, now=datetime(2026, 10, 22, 7, 0, tzinfo=TZ))
    assert status["documents_added"] == 0
    status, store, client = run(town, tmp_path, now=datetime(2026, 10, 28, 7, 0, tzinfo=TZ))
    assert status["documents_added"] == 2


def test_minutes_left_out(town, tmp_path):
    town["iqm2_meetings"]["minutes"] = False
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 6 and not any(m.get("minutes") for m in ours(store).values())
    assert all(m["minutes_collected"] is False for m in ours(store).values())


def test_a_page_that_isnt_the_whole_list_stops_the_run(town, tmp_path):
    run(town, tmp_path)
    before = load_store(tmp_path)
    with pytest.raises(FetchError, match="not the portal's calendar"):
        run(town, tmp_path, FakeIQM2(page=lambda start, end: "<html><body>Down for maintenance</body></html>"))
    # The portal's own month instead of the range asked for: nothing is marked withdrawn.
    with pytest.raises(FetchError, match="not the range asked for"):
        run(town, tmp_path, FakeIQM2(page=lambda start, end: listing(ROWS[:2], date(2026, 10, 1), date(2026, 10, 31))))
    assert load_store(tmp_path) == before


def test_a_browser_check_stops_the_run_keeping_what_it_read(town, tmp_path):
    with pytest.raises(FetchError):
        run(town, tmp_path, FakeIQM2(checked=True))
    store = load_store(tmp_path)
    assert len(ours(store)) == 7 and not any(m.get("agendas") for m in ours(store).values())


# ---- The config -----------------------------------------------------------------------------

def test_the_source_is_registered():
    source = next(s for s in meeting_sources.SOURCES if s.source == "iqm2")
    assert (source.table, source.module, source.checker, source.school) == (
        "iqm2_meetings", "pipeline.fetch_iqm2_meetings", "pipeline.iqm2", False)


@pytest.mark.parametrize("change, message", [
    ({"host": "providenceri.gov"}, "host must be an IQM2 portal"),
    ({"since": "July 2026"}, "since must be a date"),
    ({"page_url": "providenceri.iqm2.com"}, "page_url must be a web address"),
    ({"bodies": {"City Council": ""}}, "bodies must map"),
    ({"exclude": "Workforce"}, "exclude must be a list"),
    ({"max_documents_per_run": 0}, "max_documents_per_run must be a whole number"),
    ({"days_ahead": True}, "days_ahead must be a whole number"),
    ({"minutes": "no"}, "minutes must be true or false"),
    ({"request_delay": 0}, "request_delay must be a number"),
])
def test_a_table_that_cant_work(town, change, message):
    town["iqm2_meetings"].update(change)
    with pytest.raises(SystemExit, match=re.escape(message)):
        iqm2.check(town)


def test_a_table_missing_its_keys(town):
    del town["iqm2_meetings"]["source_name"]
    with pytest.raises(SystemExit, match="needs source_name"):
        iqm2.check(town)
    iqm2.check({"slug": "x"})
    town["iqm2_meetings"] = providence()
    iqm2.check(town)


# ---- What a review of the reader found -------------------------------------------------------

@pytest.mark.parametrize("failure", ["timeout", "server", "rate_limited"])
def test_the_portals_failure_ends_the_runs_downloads_and_the_next_run_tries_again(town, tmp_path, failure):
    # The newest agenda: a timeout, a 503, or a rate limit asking for no requests for long. None of them is the
    # document's: nothing waits a week, the run's downloads end, and the next run tries again from it.
    status, store, client = run(town, tmp_path, FakeIQM2(**{failure: {"13190"}}))
    assert status["documents_added"] == 0 and status["stopped"] and status["failed_documents"] == {}
    assert sum("FileOpen" in u for u in client.urls) == 1
    # Every document not asked for waits for the next run, and says so.
    assert status["documents_waiting"] == 9
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 9


def test_failed_requests_count_toward_the_runs_limit(town, tmp_path):
    town["iqm2_meetings"]["max_documents_per_run"] = 2
    status, store, client = run(town, tmp_path, FakeIQM2(missing={"13190", "12428", "13188"}))
    assert status["documents_asked"] == 2 and status["documents_added"] == 0


def test_a_backlog_goes_on_after_the_window_has_moved(town, tmp_path):
    town["iqm2_meetings"]["max_documents_per_run"] = 3
    run(town, tmp_path)
    # Months later, every meeting is out of the window read: their documents are still saved, run after run.
    later = datetime(2027, 4, 1, 7, 0, tzinfo=TZ)
    added = [run(town, tmp_path, now=later)[0]["documents_added"] for _ in range(3)]
    assert added == [3, 3, 0]
    assert all(m.get("agendas") for m in ours(load_store(tmp_path)).values() if m.get("agenda_url"))


def test_a_cancellation_is_in_the_meetings_history(town, tmp_path):
    run(town, tmp_path)
    rows = [r.replace("Status:&#09;Scheduled", "Status:&#09;Cancelled") if "ID=16189" in r else r for r in ROWS]
    status, store, _ = run(town, tmp_path, FakeIQM2(rows=rows))
    meeting = ours(store)["iqm2-16189"]
    assert meeting["status"] == "cancelled" and meeting["posted_title"] == "Providence School Board - Regular Meeting (Cancelled)"
    assert any(change.get("field") == "status" for change in meeting.get("history", []))


def test_postponed_and_rescheduled(town):
    for status, ours_ in (("Postponed", "postponed"), ("Rescheduled", "rescheduled"), ("Canceled", "cancelled")):
        row = ROWS[1].replace("Status:&#09;Scheduled", f"Status:&#09;{status}")
        assert iqm2.parse_row(row, HOST)["status"] == ours_


def test_a_body_left_out_isnt_marked_withdrawn(town, tmp_path):
    run(town, tmp_path)
    town["iqm2_meetings"]["exclude"].append("Special Committee for Commemorative Works")
    status, store, _ = run(town, tmp_path)
    # Taken off the site, not marked withdrawn by the city.
    assert "iqm2-16190" not in ours(store) and "Special Committee for Commemorative Works" in status["excluded"]
    # Older ones too, out of the window read, and no document of theirs is asked for.
    town["iqm2_meetings"]["exclude"].append("Board of Licenses")
    status, store, client = run(town, tmp_path, now=datetime(2027, 4, 1, 7, 0, tzinfo=TZ))
    assert not [m for m in ours(store).values() if m["body"] == "Board of Licenses"]


def test_the_same_file_under_a_new_link_isnt_a_new_version(town, tmp_path):
    run(town, tmp_path)

    class SameFile(FakeIQM2):
        def get(self, url, retries=None):
            # The re-posted agenda is the same file as the one saved.
            return super().get(url.replace("ID=13999", "ID=13177"))

    rows = [r.replace("Type=14&ID=13177", "Type=14&ID=13999") for r in ROWS]
    status, store, client = run(town, tmp_path, SameFile(rows=rows))
    agendas = ours(store)["iqm2-16149"]["agendas"]
    assert status["documents_added"] == 0 and len(agendas) == 1 and "ID=13999" in agendas[0]["source_url"]
    # Not asked for again.
    status, store, client = run(town, tmp_path, SameFile(rows=rows))
    assert status["documents_asked"] == 0


def test_history_that_fails_is_read_on_from_where_it_stopped(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2026-01-01"
    status, store, client = run(town, tmp_path, FakeIQM2(failing_before=date(2026, 6, 1)))
    # The window and the history back to where it failed are read; the meetings are recorded.
    assert status["history_from"] == "2026-06-22" and len(ours(store)) == 7
    assert any("history before" in e for e in status["errors"])
    status, store, client = run(town, tmp_path)
    assert client.calendars()[2:] == [("3/22/2026", "6/21/2026"), ("1/1/2026", "3/21/2026")]
    assert status["history_from"] == "2026-01-01"


def test_a_failure_in_the_window_stops_the_run(town, tmp_path):
    with pytest.raises(FetchError, match="HTTP 500"):
        run(town, tmp_path, FakeIQM2(failing_before=date(2026, 12, 31)))


def test_committee_types():
    def name(kind):
        return iqm2.portal_name({"board": "Providence School Board", "type": kind})
    assert name("Finance Committee Meeting") == "Providence School Board Finance Committee"
    assert name("Policy Committee") == "Providence School Board Policy Committee"
    for kind in ("Regular Meeting", "Regular Council Meeting", "Special Meeting/Election", "Public Hearing",
                 "Emergency Meeting", "Regular", ""):
        assert name(kind) == "Providence School Board", kind
    for kind in ("Public Safety Committee", "Joint Finance Committee", "Special Committee on Education",
                 "Finance Sub-Committee Meeting", "Advisory Board"):
        assert name(kind) == f"Providence School Board {kind.removesuffix(' Meeting')}", kind
    # A kind of body alone, or the end of the board's own name, is the board's own meeting, not a body of its own.
    for board, kind in (("Planning Board", "Board Meeting"), ("City Council", "City Council Meeting"),
                        ("City Council", "Council Meeting"), ("Zoning Commission", "Commission Meeting"),
                        ("Finance Committee", "Special Committee Meeting"), ("Finance Committee", "Committee"),
                        ("Housing Authority", "Regular Authority Meeting")):
        assert iqm2.portal_name({"board": board, "type": kind}) == board, (board, kind)
    # Several words for the kind of meeting, and a board's name ending in a word, not in part of one.
    for board, kind in (("City Council", "Special Joint Council Meeting"), ("City Council", "Regular Annual Council Meeting"),
                        ("Planning Board", "Special Joint Board Meeting")):
        assert iqm2.portal_name({"board": board, "type": kind}) == board, (board, kind)
    assert iqm2.portal_name({"board": "Ward Committee", "type": "D Committee"}) == "Ward Committee D Committee"
    # A special or regular meeting of a committee is the committee's, its flag kept; a committee whose own name
    # starts so, or a joint one, keeps its name.
    for kind in ("Special Finance Committee Meeting", "Finance Committee Special Meeting", "Regular Finance Committee"):
        assert name(kind) == "Providence School Board Finance Committee", kind
    assert iqm2.special({"board": "Providence School Board", "type": "Finance Committee Special Meeting"})
    assert name("Special Joint Finance Committee Meeting") == "Providence School Board Joint Finance Committee"
    # A special meeting of a committee whose Type says so keeps its flag.
    assert iqm2.special({"board": "Finance Committee", "type": "Special Committee Meeting"})
    # A mapped board's committee, named with or without "Meeting", is one board.
    bodies = {"Providence School Board": "School Board"}
    for kind in ("Finance Committee", "Finance Committee Meeting"):
        assert iqm2.board_for({"board": "Providence School Board", "type": kind}, bodies, []) == "School Board Finance Committee"
    assert fetch_iqm2_meetings.posted_title({"board": "Providence School Board", "type": "Finance Committee",
                                             "status": "scheduled"}) == "Providence School Board Finance Committee"


def test_a_listing_pass_never_downloads_a_portal_file():
    # The document archive's listing pass answers these with a stub before asking (pipeline/http.py).
    from pipeline.http import DOCUMENT_ADDRESS
    assert DOCUMENT_ADDRESS.search(f"https://{HOST}/Citizens/FileOpen.aspx?Type=14&ID=13177&Inline=True")
    assert not DOCUMENT_ADDRESS.search(iqm2.calendar_url(HOST, date(2026, 10, 1), date(2026, 12, 31)))


def test_the_reader_is_one_vendors():
    # So a network can limit how many towns read IQM2 at once, and hold it as one service.
    assert fetch_iqm2_meetings.READER.vendor == "iqm2"


def test_a_row_that_cant_be_read(town, tmp_path):
    run(town, tmp_path)
    # A row with no Board line: the list is still whole, the row is the run's error, and its meeting stays as it was.
    rows = [re.sub(r"Board:&#09;[^&]*&#13;", "", r) if "ID=16189" in r else r for r in ROWS]
    status, store, _ = run(town, tmp_path, FakeIQM2(rows=rows))
    assert any("couldn't be read" in e and "ID=16189" in e for e in status["errors"])
    assert ours(store)["iqm2-16189"].get("listed", True) is True


def test_a_run_stops_at_its_time_keeping_what_it_read(town, tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(fetch_iqm2_meetings, "clock", lambda: now[0])

    class Slow(FakeIQM2):
        def get(self, url, retries=None):
            # Each request takes four minutes; documents are asked for once more at most.
            assert "FileOpen" not in url or retries == fetch_iqm2_meetings.DOCUMENT_RETRIES
            now[0] += 240
            return super().get(url)

    town["iqm2_meetings"]["max_run_minutes"] = 20
    status, store, client = run(town, tmp_path, Slow())
    # 2 calendar requests and 3 documents in 20 minutes; the rest wait.
    assert status["documents_asked"] == 3 and status["documents_waiting"] > 0


def test_the_status_is_saved_as_the_run_goes(town, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_iqm2_meetings, "SAVE_EVERY", 2)
    saved = []
    real = fetch_iqm2_meetings.save_json
    monkeypatch.setattr(fetch_iqm2_meetings, "save_json", lambda path, data: saved.append(data) or real(path, data))
    run(town, tmp_path, FakeIQM2(missing={"13190"}))
    # The document that failed is in the status saved before the run's end.
    assert saved and any(s["failed_documents"] for s in saved)


def test_history_a_few_requests_a_run(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2025-01-01"
    town["iqm2_meetings"]["max_history_requests"] = 2
    status, store, client = run(town, tmp_path)
    assert len(client.calendars()) == 4 and status["history_from"] == "2025-12-20"
    status, store, client = run(town, tmp_path)
    assert len(client.calendars()) == 4 and status["history_from"] == "2025-06-19"
    status, store, client = run(town, tmp_path)
    assert status["history_from"] == "2025-01-01" and len(client.calendars()) == 4


def test_a_failed_history_span_keeps_what_was_read(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2025-01-01"
    town["iqm2_meetings"]["max_history_requests"] = 2
    run(town, tmp_path)
    status, store, client = run(town, tmp_path, FakeIQM2(failing_before=date(2026, 1, 1)))
    # Nothing older could be read: history_from stays where it was, not later.
    assert status["history_from"] == "2025-12-20"


def test_a_listing_pass_fails_where_the_history_isnt_read(town, tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_iqm2_meetings, "listing", lambda: True)
    town["iqm2_meetings"]["since"] = "2025-01-01"
    status, store, client = run(town, tmp_path, FakeIQM2(failing_before=date(2025, 6, 1)))
    assert fetch_iqm2_meetings.unfinished_listing(town, status) == 1
    status, store, client = run(town, tmp_path / "whole")
    # A listing pass reads the whole history at once, and passes.
    assert status["history_from"] == "2025-01-01" and fetch_iqm2_meetings.unfinished_listing(town, status) == 0


def test_a_missing_document_waits_longer_each_time(town, tmp_path):
    days = [7, 14, 28, 56, 112, 112]
    assert [fetch_iqm2_meetings.retry_days(n) for n in range(1, 7)] == days
    client = FakeIQM2(missing={"13190"})
    status, store, _ = run(town, tmp_path, client)
    url = ours(store)["iqm2-16190"]["agenda_url"]
    assert status["failed_documents"][url]["tries"] == 1
    # Tried again a week on, then two weeks after that.
    day = NOW
    for wait in (7, 14):
        status, store, _ = run(town, tmp_path, client, now=day + timedelta(days=wait - 1))
        assert status["failed_documents"][url]["tries"] == (1 if wait == 7 else 2)
        day += timedelta(days=wait)
        status, store, _ = run(town, tmp_path, client, now=day)
        assert status["failed_documents"][url]["tries"] == (2 if wait == 7 else 3)
    # Found at last: no longer failed.
    status, store, _ = run(town, tmp_path, now=day + timedelta(days=28))
    assert url not in status["failed_documents"] and ours(store)["iqm2-16190"]["agendas"]


def test_missing_documents_dont_stop_the_others(town, tmp_path):
    # Missing documents with others saved between them: each waits, and the others are saved.
    status, store, client = run(town, tmp_path, FakeIQM2(missing={"13190", "13188"}, html={"13175"}))
    assert status["documents_added"] == 6 and status["stopped"] is None and len(status["failed_documents"]) == 3


def test_three_missing_in_a_row_end_the_runs_downloads(town, tmp_path):
    # A portal serving a page for every file (in maintenance): the third in a row ends the downloads, and isn't
    # marked, so it isn't kept waiting for the portal's fault.
    status, store, client = run(town, tmp_path, FakeIQM2(html={"13190", "12428", "13188", "13175"}))
    assert status["documents_added"] == 0 and "3 documents in a row" in status["stopped"]
    assert len(status["failed_documents"]) == 2 and status["documents_waiting"] > 0
    assert sum("FileOpen" in u for u in client.urls) == 3


def test_a_document_that_always_stalls_the_portal_waits_after_three_runs(town, tmp_path):
    # The newest agenda answers 503 every run (a merged PDF too big to serve): it ends three runs' downloads, then
    # waits, and the documents after it are saved.
    client = FakeIQM2(server={"13190"})
    added = [run(town, tmp_path, client, now=NOW + timedelta(days=n))[0]["documents_added"] for n in range(4)]
    assert added == [0, 0, 8, 0]
    status = run(town, tmp_path, client, now=NOW + timedelta(days=4))[0]
    url = ours(load_store(tmp_path))["iqm2-16190"]["agenda_url"]
    assert url in status["failed_documents"] and url not in status["stalled_documents"]
    # Twice in one day's runs is one run in a row.
    status = run(town, tmp_path / "again", FakeIQM2(server={"13190"}))[0]
    status = run(town, tmp_path / "again", FakeIQM2(server={"13190"}))[0]
    assert list(status["stalled_documents"].values())[0]["runs"] == 1


def test_a_rate_limit_or_refusal_never_marks_a_document(town, tmp_path):
    for n in range(4):
        status = run(town, tmp_path, FakeIQM2(rate_limited={"13190"}, refuse={"12428"}),
                     now=NOW + timedelta(days=n))[0]
        assert status["documents_added"] == 0 and status["failed_documents"] == {} and status["stalled_documents"] == {}


def test_unread_history_is_asked_for_again(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2026-01-01"
    # A row in the history (the Council's meeting of October 1 is history from February on) that can't be read.
    rows = [re.sub(r"Board:&#09;[^&]*&#13;", "", r) if "ID=15698" in r else r for r in ROWS]
    later = datetime(2027, 2, 15, 7, 0, tzinfo=TZ)
    status, store, client = run(town, tmp_path, FakeIQM2(rows=rows), now=later)
    assert any("can't be read" in e and "ID=15698" in e for e in status["errors"])
    assert status["history_from"] > "2026-10-01" and status["history_unread"]["runs"] == 1
    # Read once it can be: the history goes on past it.
    status, store, client = run(town, tmp_path, now=later)
    assert "iqm2-15698" in ours(store) and status["history_from"] == "2026-01-01"


def test_a_history_row_that_never_can_be_read_is_passed_after_three_runs(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2026-01-01"
    rows = [re.sub(r"Board:&#09;[^&]*&#13;", "", r) if "ID=15698" in r else r for r in ROWS]
    later = datetime(2027, 2, 15, 7, 0, tzinfo=TZ)
    stuck = [run(town, tmp_path, FakeIQM2(rows=rows), now=later)[0] for _ in range(3)]
    assert [s["history_unread"] and s["history_unread"]["runs"] for s in stuck] == [1, 2, None]
    # Passed on the third: the history goes on to since, the row kept in the status, the error still said.
    assert stuck[2]["history_from"] == "2026-01-01" and stuck[2]["history_passed"][0]["id"] == "15698"
    assert any("passed" in e for e in stuck[2]["errors"])
    assert run(town, tmp_path, FakeIQM2(rows=rows), now=later)[0]["history_passed"][0]["id"] == "15698"


def test_a_row_without_an_id_leaves_its_days_listings_as_they_were(town, tmp_path):
    run(town, tmp_path)
    # The School Board's meeting of October 21 and Commemorative Works' of October 26 are gone, and a row of
    # October 21 with no meeting page: it could be the School Board's, not the other.
    rows = [r for r in ROWS if "ID=16189" not in r and "ID=16190" not in r]
    rows.append(ROWS[5].replace("Detail_Meeting.aspx?ID=16189", "#"))
    status, store, _ = run(town, tmp_path, FakeIQM2(rows=rows))
    assert ours(store)["iqm2-16189"].get("listed", True) is True and ours(store)["iqm2-16190"]["listed"] is False
    assert any("a row of 2026-10-21 with no meeting page" in e for e in status["errors"])


def test_a_row_without_an_id_or_a_day_leaves_every_listing_as_it_was(town, tmp_path):
    run(town, tmp_path)
    rows = [r for r in ROWS if "ID=16189" not in r]
    rows.append(re.sub(r'title="[^"]*"', 'title=""', ROWS[5]).replace("Detail_Meeting.aspx?ID=16189", "#"))
    status, store, _ = run(town, tmp_path, FakeIQM2(rows=rows))
    assert ours(store)["iqm2-16189"].get("listed", True) is True
    assert any("with no date" in e for e in status["errors"])


def test_a_history_row_without_an_id_doesnt_stop_listings(town, tmp_path):
    town["iqm2_meetings"]["since"] = "2026-01-01"
    later = datetime(2027, 2, 15, 7, 0, tzinfo=TZ)
    run(town, tmp_path, now=later - timedelta(days=200))
    # A row of the Council's October 1 (history by then) with no meeting page, and an upcoming meeting withdrawn.
    rows = [ROWS[0].replace("Detail_Meeting.aspx?ID=15698", "#")] + [r for r in ROWS[1:] if "ID=16196" not in r]
    upcoming = ROWS[6].replace("OCTOBER 26, 2026", "MARCH 1, 2027").replace("ID=16190", "ID=17000")
    run(town, tmp_path, FakeIQM2(rows=ROWS + [upcoming]), now=later)
    status, store, _ = run(town, tmp_path, FakeIQM2(rows=rows), now=later)
    assert ours(store)["iqm2-17000"]["listed"] is False


def test_other_links_are_reported(town, tmp_path):
    rows = [r.replace(">Minutes Packet<", ">Supplemental Materials<") if "ID=16149" in r else r for r in ROWS]
    status, store, client = run(town, tmp_path, FakeIQM2(rows=rows))
    assert status["other_links"] == ["Supplemental Materials"]
    assert not [u for u in client.urls if "Type=12&" in u]


def test_a_listing_pass_passes_a_history_row_that_cant_be_read(town, tmp_path, monkeypatch):
    # A listing pass keeps no status between passes, so it passes the span at once and reaches since.
    monkeypatch.setattr(fetch_iqm2_meetings, "listing", lambda: True)
    town["iqm2_meetings"]["since"] = "2026-01-01"
    rows = [re.sub(r"Board:&#09;[^&]*&#13;", "", r) if "ID=15698" in r else r for r in ROWS]
    later = datetime(2027, 2, 15, 7, 0, tzinfo=TZ)
    status, store, client = run(town, tmp_path, FakeIQM2(rows=rows), now=later)
    assert status["history_from"] == "2026-01-01" and status["history_passed"][0]["id"] == "15698"
    assert fetch_iqm2_meetings.unfinished_listing(town, status) == 0


def test_a_document_that_failed_before_doesnt_count_toward_the_brake(town, tmp_path):
    # Two missing documents marked on the first run; due again a week on, they fail again without ending the
    # downloads, and the documents after them are saved.
    town["iqm2_meetings"]["max_documents_per_run"] = 2
    client = FakeIQM2(missing={"13190", "12428"})
    status, store, _ = run(town, tmp_path, client)
    assert len(status["failed_documents"]) == 2 and status["stopped"] is None
    # The third is missing too, but only the first failure since the last saved counts.
    town["iqm2_meetings"]["max_documents_per_run"] = 30
    client = FakeIQM2(missing={"13190", "12428", "13188"})
    status, store, _ = run(town, tmp_path, client, now=NOW + timedelta(days=7))
    assert status["stopped"] is None
    assert all(v["tries"] == 2 for url, v in status["failed_documents"].items() if "13188" not in url)


def test_a_meeting_of_a_body_named_after_meeting_of():
    assert iqm2.portal_name({"board": "City Council", "type": "Special Meeting of the City Council"}) == "City Council"
    assert iqm2.special({"board": "City Council", "type": "Special Meeting of the City Council"})
    assert iqm2.portal_name({"board": "Providence School Board", "type": "Regular Meeting of the Finance Committee"}) \
        == "Providence School Board Finance Committee"
    assert iqm2.portal_name({"board": "City Council", "type": "Special Meeting - Ordinance Committee"}) \
        == "City Council Ordinance Committee"


def test_documents_that_fail_again_end_the_downloads_after_a_bound(town, tmp_path, monkeypatch):
    # A portal's outage answering every file with a page: documents that failed before don't trip the first-failure
    # brake, but REPEATS_IN_A_ROW of them end the downloads, the last not pushed further into its wait.
    monkeypatch.setattr(fetch_iqm2_meetings, "REPEATS_IN_A_ROW", 2)
    town["iqm2_meetings"]["max_documents_per_run"] = 2
    run(town, tmp_path, FakeIQM2(missing={"13190", "12428"}))
    town["iqm2_meetings"]["max_documents_per_run"] = 30
    status, store, client = run(town, tmp_path, FakeIQM2(missing={"13190", "12428"}), now=NOW + timedelta(days=7))
    assert "failed before failed again" in status["stopped"]
    assert sorted(v["tries"] for v in status["failed_documents"].values()) == [1, 2]
