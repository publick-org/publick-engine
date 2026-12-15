"""Meetings from a city's Granicus video site's views (pipeline/granicus.py, pipeline/fetch_granicus_meetings.py):
Stamford's Board of Representatives (view 14), Board of Education (view 3) and Board of Finance (view 4), and
Boston's view 1, with its upcoming events (tests/fixtures/granicus_*.html), saved and cut down to a few rows."""

import copy
import json
from datetime import datetime
from urllib.parse import quote

import pytest
from conftest import TZ
from fakes import FIXTURES, FakeResponse

from pipeline import absences, fetch_granicus_meetings, granicus, htmlfile, meeting_sources, pdftext
from pipeline.granicus import host_of
from pipeline.http import FetchError, refusal
from pipeline.meeting_store import load_store

NOW = datetime(2026, 12, 13, 7, 0, tzinfo=TZ)
HOST = "cityofstamford.granicus.com"
# The city's website, which refuses, and Google Docs' viewer, which is never asked: compared by host.
CITY = "www.stamfordct.gov"
GOOGLE = "docs.google.com"
PDF = (FIXTURES / "malden_minutes.pdf").read_bytes()


def stamford() -> dict:
    """[granicus_meetings] as Stamford's config would have it."""
    return {"host": HOST, "page_url": f"https://{HOST}/ViewPublisher.php?view_id=14", "source_name": "City of Stamford",
            "since": "2026-05-01",
            "views": [{"view_id": 14, "body": "Board of Representatives",
                       "bodies": {"BOR Legislative & Rules Committee": "Board of Representatives Legislative and Rules Committee",
                                  "BOR Fiscal Committee": "Board of Representatives Fiscal Committee"}},
                      {"view_id": 3, "body": "Board of Education", "minutes": False},
                      {"view_id": 4, "body": "Board of Finance"}]}


class Redirect(FakeResponse):
    def __init__(self, location: str):
        super().__init__(b"", {"Location": location})
        self.status_code = 302


class FakeGranicus:
    """Serves the saved views; each viewer link redirects as Stamford's do: the Board of Representatives' documents
    to its own site through Google Docs' viewer, the others' to Granicus's DocumentViewer through it too, but those
    `blocked` names, which go to the city's website, refusing. Never serves Google Docs' viewer itself."""

    def __init__(self, views=None, blocked=(), failing_views=(), checked_views=(), pdf=PDF):
        self.views = views or {v: (FIXTURES / f"granicus_stamford_view_{v}.html").read_text() for v in (14, 3, 4)}
        self.blocked, self.failing_views, self.checked_views = set(blocked), set(failing_views), set(checked_views)
        self.pdf = pdf
        self.urls, self.request_count = [], 0

    def target(self, url: str) -> str:
        view = int(url.split("view_id=")[1].split("&")[0])
        clip = url.rsplit("clip_id=", 1)[-1] if "clip_id=" in url else url.rsplit("event_id=", 1)[-1]
        kind = "minutes" if "MinutesViewer" in url else "agendas"
        if clip in self.blocked:
            return f"https://www.stamfordct.gov/home/showpublisheddocument/{clip}/639301989263630000"
        if view == 14:
            pdf = f"https://www.boardofreps.org/Data/Sites/43/userfiles/{kind}/2026/{clip}.pdf"
            # As Stamford's give them: an agenda's address encoded, minutes' not.
            return ("https://docs.google.com/gview?url=" + (quote(pdf, safe="") if kind == "agendas" else pdf)
                    + "&embedded=true")
        return ("https://docs.google.com/gview?url=" + quote(f"https://{HOST}/DocumentViewer.php?file=cityofstamford_"
                                                             f"{kind}{clip}.pdf&view=1", safe="") + "&embedded=true")

    def get(self, url: str, follow: bool = True) -> FakeResponse:
        self.urls.append(url)
        self.request_count += 1
        assert host_of(url) != GOOGLE, "Google Docs' viewer is never asked"
        if ("AgendaViewer" in url or "MinutesViewer" in url) and "ViewPublisher" not in url:
            # A viewer link redirects; it's asked without following it.
            assert not follow
            return Redirect(self.target(url))
        if "ViewPublisher.php" in url:
            view = int(url.rsplit("=", 1)[1])
            if view in self.checked_views:
                raise refusal("browser_check", f"{url}: a browser check", 403)
            if view in self.failing_views:
                raise FetchError(f"{url}: HTTP 500", 500)
            return FakeResponse(self.views[view].encode())
        if host_of(url) == CITY:
            raise FetchError(f"{url}: HTTP 403", 403)
        if url.endswith(".pdf") or "DocumentViewer.php" in url:
            # Each document its own bytes, as real ones are.
            return FakeResponse(self.pdf + f"\n% {url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def town(config):
    town = copy.deepcopy(config)
    town["granicus_meetings"] = stamford()
    return town


def run(town, tmp_path, client=None, now=NOW):
    client = client or FakeGranicus()
    status = fetch_granicus_meetings.run(town, client, tmp_path, now=now)
    return status, load_store(tmp_path), client


def by_board(store: dict) -> dict:
    found = {}
    for m in store.values():
        found.setdefault((m["body"], m["date"]), []).append(m)
    return found


# ---- The listing --------------------------------------------------------------------------

def test_a_stamford_view():
    url = granicus.view_url(HOST, 14)
    rows = granicus.parse_listing((FIXTURES / "granicus_stamford_view_14.html").read_text(), url)
    assert [(r["kind"], r["id"], r["date"], r["name"]) for r in rows] == [
        ("clip", "16467", "2026-12-07", "BOR Regular Board Meeting"),
        ("clip", "16453", "2026-12-01", "BOR Legislative & Rules Committee Meeting"),
        ("clip", "16440", "2026-11-23", "BOR Fiscal Committee Meeting"),
        ("clip", "6128", "2017-05-25", "BOR Parks & Recreation Committee Meeting")]
    first = rows[0]
    # Links as the page gives them, without a scheme ("//cityofstamford..."), made whole; a clip has no time.
    assert first["agenda_url"] == f"https://{HOST}/AgendaViewer.php?view_id=14&clip_id=16467"
    assert first["minutes_url"] == f"https://{HOST}/MinutesViewer.php?view_id=14&clip_id=16467"
    assert first["video_url"] == f"https://{HOST}/MediaPlayer.php?view_id=14&clip_id=16467"
    assert first["start_time"] is None
    # The Board of Education's clips link agendas only.
    boe = granicus.parse_listing((FIXTURES / "granicus_stamford_view_3.html").read_text(), granicus.view_url(HOST, 3))
    assert all(r["agenda_url"] for r in boe[:-1]) and not any(r["minutes_url"] for r in boe)


def test_another_template_with_upcoming_events():
    # Boston's page: a screen reader's words before each cell's text, dates with times, and events by event_id.
    rows = granicus.parse_listing((FIXTURES / "granicus_boston_view_1.html").read_text(),
                                  "https://boston.granicus.com/ViewPublisher.php?view_id=1")
    assert [(r["kind"], r["id"], r["date"], r["start_time"], r["name"]) for r in rows] == [
        ("event", "1127", "2026-12-15", "09:30", "Zoning Board of Appeal on 2026-12-15 9:30 AM"),
        ("event", "1177", "2026-12-16", "10:00", "Public Facilities on 2026-12-16 10:00 AM"),
        ("event", "1154", "2026-12-16", "17:30", "Boston School Committee on 2026-12-16 5:30 PM"),
        ("clip", "10834", "2026-12-10", None, "BPDA Board of Directors on 2026-12-10 3:30 PM"),
        ("clip", "10832", "2026-12-09", None, "Disability Commission Advisory Board on 2026-12-09 5:30 PM")]
    assert rows[0]["agenda_url"] == "https://boston.granicus.com/AgendaViewer.php?view_id=1&event_id=1127"
    assert rows[0]["video_url"] is None


def test_rows_that_are_not_meetings():
    assert granicus.parse_listing('<tr><td class="listItem" colspan="4">Currently there are no upcoming events.</td></tr>',
                                  "https://x.granicus.com/ViewPublisher.php?view_id=1") == []
    # A row with no clip or event, or no date.
    row = ('<tr><td headers="Name">Meeting</td><td headers="Date x">soon</td>'
           '<td><a href="//x.granicus.com/AgendaViewer.php?view_id=1&clip_id=5">Agenda</a></td></tr>')
    assert granicus.parse_listing(row, "https://x.granicus.com/") == []
    assert granicus.parse_listing(row.replace("clip_id=5", "x=5").replace("soon", "Dec 1, 2026"), "https://x/") == []


def test_the_name_without_its_sitting():
    cases = {"12102026 BOF Regular Monthly Meeting - Pre-Executive Session": "BOF Regular Monthly Meeting",
             "10062026 BOF Regular Monthly Meeting - (Post-Executive Session)": "BOF Regular Monthly Meeting",
             "05182026 BOF Special Meeting - Part 2": "BOF Special Meeting",
             "SHMC-SSMC Scheduled Meeting (Part 2)": "SHMC-SSMC Scheduled Meeting",
             "Zoning Board Regular Meeting - Part 1": "Zoning Board Regular Meeting",
             "BOR Regular Meeting Pt. 2": "BOR Regular Meeting",
             "WPCA Special Board Meeting pt.1": "WPCA Special Board Meeting",
             "WPCA Regular Board Meeting 11.16.26": "WPCA Regular Board Meeting",
             "Zoning Board of Appeal on 2026-12-15 9:30 AM": "Zoning Board of Appeal",
             # A status or a revision isn't part of the meeting's name.
             "CANCELLED - BOR Regular Board Meeting": "BOR Regular Board Meeting",
             "BOR Regular Board Meeting - REVISED": "BOR Regular Board Meeting",
             # An executive session that is the meeting isn't a sitting of another.
             "BOE Executive Session": "BOE Executive Session",
             "BOE Special Meeting - (Replaced the Regular Meeting for Nov)": "BOE Special Meeting - (Replaced the Regular Meeting for Nov)"}
    for name, base in cases.items():
        assert granicus.base_name(name) == base, name


# ---- A run ---------------------------------------------------------------------------------

def test_a_run(town, tmp_path):
    status, store, client = run(town, tmp_path)
    meetings = by_board(store)
    # From since on: the 2017 and 2010 rows aren't recorded.
    assert all(m["date"] >= "2026-05-01" for m in store.values())
    assert status["views_read"] == [3, 4, 14] and not status["views_failed"] and not status["errors"]
    # A committee by the view's bodies; the full board by its body.
    assert set(meetings) >= {("Board of Representatives", "2026-12-07"),
                             ("Board of Representatives Legislative and Rules Committee", "2026-12-01"),
                             ("Board of Representatives Fiscal Committee", "2026-11-23")}
    # The Board of Finance's meeting of Dec 10, recorded before and after its executive session: one meeting.
    [bof] = meetings[("Board of Finance", "2026-12-10")]
    assert bof["clip_ids"] == ["16478", "16483"] and bof["video_url"].endswith("clip_id=16478")
    assert bof["posted_title"] == "12102026 BOF Regular Monthly Meeting - Pre-Executive Session"
    assert bof["title"] == "Board of Finance Meeting" and bof["source_url"] == granicus.view_url(HOST, 4)
    [special] = meetings[("Board of Finance", "2026-05-18")]
    assert special["clip_ids"] == ["15976", "15977"] and special["special"] and special["title"] == "Board of Finance Special Meeting"
    # Two meetings of the Board of Education on one day are two meetings.
    assert sorted(m["posted_title"] for m in meetings[("Board of Education", "2026-10-27")]) == [
        "BOE Regular Meeting", "BOE Special Meeting - Grievance Hearing 1026"]
    # The board's agenda and minutes, saved from its own site: the viewer's address read back, never asked.
    [bor] = meetings[("Board of Representatives", "2026-12-07")]
    assert bor["agendas"][0]["source_url"] == "https://www.boardofreps.org/Data/Sites/43/userfiles/agendas/2026/16467.pdf"
    assert bor["minutes"][0]["source_url"] == "https://www.boardofreps.org/Data/Sites/43/userfiles/minutes/2026/16467.pdf"
    assert bor["agendas"][0]["viewer_url"] == f"https://{HOST}/AgendaViewer.php?view_id=14&clip_id=16467"
    assert bor["agendas"][0]["posted_by"] == "City of Stamford"
    assert not any(host_of(u) == GOOGLE for u in client.urls)
    # The Board of Education's agendas from Granicus's own files; its minutes are posted elsewhere.
    [boe] = [m for m in meetings[("Board of Education", "2026-12-01")] if m["posted_title"] == "BOE Regular Meeting"]
    assert "DocumentViewer.php" in boe["agendas"][0]["source_url"] and boe["minutes_collected"] is False
    # Video-only meetings are listed, with nothing to save.
    assert "agendas" not in bof and "agenda_url" not in bof
    assert status["documents_added"] == sum(len(m.get("agendas", [])) + len(m.get("minutes", [])) for m in store.values())
    # Each document is saved once: a second run asks for the views alone.
    status, store, client = run(town, tmp_path)
    assert status["documents_added"] == 0 and status["meetings_created"] == 0
    assert all("ViewPublisher.php" in u for u in client.urls)


def test_where_the_minutes_are(town, tmp_path):
    _, store, _ = run(town, tmp_path)
    today = NOW.date()
    boe = next(m for m in store.values() if m["body"] == "Board of Education" and m["date"] == "2026-12-01")
    # Not collected, and not sent to the view for them.
    assert absences.minutes_gap(town, boe, today) == {"reason": "not_collected"}
    bof = next(m for m in store.values() if m["body"] == "Board of Finance" and m["date"] == "2026-12-10")
    gap = absences.minutes_gap(town, bof, today)
    assert gap["reason"] == "not_posted" and gap["source"] == "granicus"


def test_a_host_that_refuses(town, tmp_path):
    # The Board of Education's agenda of Dec 1 is on the city's website, which refuses.
    client = FakeGranicus(blocked={"16463", "16465"})
    status, store, client = run(town, tmp_path, client)
    assert list(status["failed_hosts"]) == ["www.stamfordct.gov"]
    # Asked once, then not again this run; the run goes on, and the meeting keeps its link.
    assert sum(host_of(u) == CITY for u in client.urls) == 1
    boe = [m for m in store.values() if m["body"] == "Board of Education" and m["date"] == "2026-12-01"]
    assert all("agendas" not in m and m["agenda_url"].startswith(f"https://{HOST}/AgendaViewer.php") for m in boe)
    assert any(m.get("agendas") for m in store.values() if m["body"] == "Board of Representatives")
    assert any(e.startswith(f"{CITY}: ") for e in status["errors"])


def test_a_document_that_fails_waits_a_week(town, tmp_path):
    class Missing(FakeGranicus):
        def get(self, url, follow=True):
            if url.endswith("/16467.pdf"):
                self.urls.append(url)
                raise FetchError(f"{url}: HTTP 404", 404)
            return super().get(url, follow)

    status, _, _ = run(town, tmp_path, Missing())
    viewer = f"https://{HOST}/AgendaViewer.php?view_id=14&clip_id=16467"
    assert status["failed_documents"][viewer]["tried"] == "2026-12-13"
    _, _, client = run(town, tmp_path, Missing(), now=NOW.replace(day=15))
    assert viewer not in client.urls
    status, store, client = run(town, tmp_path, FakeGranicus(), now=NOW.replace(day=21))
    assert viewer in client.urls and viewer not in status["failed_documents"]


def test_a_page_that_is_not_a_pdf(town, tmp_path):
    status, store, _ = run(town, tmp_path, FakeGranicus(pdf=b"<html>Agenda</html>"))
    assert status["documents_added"] == 0 and status["not_pdf"]
    assert all(not m.get("agendas") and not m.get("minutes") for m in store.values())


ATTACHMENTS = "https://granicus_production_attachments.s3.amazonaws.com/cityofstamford"
PATH_STYLE = "https://s3.amazonaws.com/granicus_production_attachments/cityofstamford"
# Bristol's City Council agenda of Dec 8, 2026, as Granicus publishes it: a web page in its attachments store.
AGENDA_PAGE = (FIXTURES / "granicus_bristol_agenda.html").read_bytes()


class HtmlAgendas(FakeGranicus):
    """The Board of Education's agendas (view 3) published by Granicus as web pages, as Bristol's are; the other
    views' documents PDFs, as before."""

    def __init__(self, page=AGENDA_PAGE, **kwargs):
        super().__init__(**kwargs)
        self.page = page

    def target(self, url):
        if "view_id=3" in url and "AgendaViewer" in url:
            return f"{ATTACHMENTS}/{url.rsplit('=', 1)[-1]}.html"
        return super().target(url)

    def get(self, url, follow=True):
        # The bucket's own host fails every certificate check (an underscore): its files are asked for by path.
        assert not url.startswith(ATTACHMENTS), "asked by the bucket's host"
        if url.startswith(PATH_STYLE):
            self.urls.append(url)
            return FakeResponse(self.page, {"Content-Type": "text/html"})
        return super().get(url, follow)


def test_an_agenda_published_as_a_web_page(town, tmp_path):
    _, before, _ = run(town, tmp_path / "before")
    status, store, _ = run(town, tmp_path / "after", HtmlAgendas())
    agendas = [d for m in store.values() if m["body"] == "Board of Education" for d in m.get("agendas", [])]
    assert agendas and status["not_pdf"] == []
    for doc in agendas:
        # Saved as a PDF of its text, linking the page it came from and the viewer link that led there.
        assert doc["converted_from"] == "html" and doc["file"].endswith(".pdf")
        assert doc["source_url"].startswith(f"{ATTACHMENTS}/") and doc["viewer_url"].startswith(f"https://{HOST}/AgendaViewer.php")
        pdf = (tmp_path / "after" / "meetings" / "agendas" / doc["file"]).read_bytes()
        assert pdf == htmlfile.page_pdf(AGENDA_PAGE) and doc["has_text"]
        text = pdftext.plain_text(pdf)
        # Its body's text, without its <head>'s title ("Agenda").
        assert text.lstrip().startswith("City of Bristol") and "1. Call to Order" in text and "Winter Parking Ban" in text
    # Every other document is saved as it was, a PDF.
    def others(s):
        return sorted((d["id"], d["sha256"], d["source_url"]) for m in s.values() for f in ("agendas", "minutes")
                      for d in m.get(f, []) if not (m["body"] == "Board of Education" and f == "agendas"))
    assert others(store) == others(before) and others(store)
    assert not any("converted_from" in d for m in store.values() for d in m.get("minutes", []))
    assert len(agendas) == sum(len(m.get("agendas", [])) for m in before.values() if m["body"] == "Board of Education")


def test_a_web_page_kept_as_not_a_pdf_by_an_older_reader_is_asked_again(town, tmp_path):
    # A reader before web pages were read kept each as "not a PDF" to wait a week, without what it read (reads), or a
    # reader that read less than this one with it: asked again the next run, and saved.
    status, store, _ = run(town, tmp_path, HtmlAgendas())
    viewers = sorted(m["agenda_url"] for m in store.values() if m["body"] == "Board of Education" and m.get("agendas"))
    assert viewers
    for m in store.values():
        if m["body"] == "Board of Education":
            m.pop("agendas", None)
    (tmp_path / "meetings" / "meetings.json").write_text(json.dumps(store))
    status_file = tmp_path / "meetings" / "granicus_status.json"
    old = {v: {"tried": "2026-12-13", "error": "not a PDF", **({"reads": ["pdf"]} if i % 2 else {})}
           for i, v in enumerate(viewers)}
    status_file.write_text(json.dumps({**json.loads(status_file.read_text()), "failed_documents": old}))
    status, store, client = run(town, tmp_path, HtmlAgendas(), now=NOW.replace(day=14))
    assert all(v in client.urls for v in viewers) and not status["failed_documents"] and status["documents_held"] == 0
    assert all(m.get("agendas") for m in store.values() if m.get("agenda_url") in viewers)


def test_a_page_that_is_still_not_a_pdf_waits_a_week(town, tmp_path):
    # Kept with the address it led to and what this reader reads, it isn't asked again until a week on, and the run
    # lists it as held.
    status, _, _ = run(town, tmp_path, FakeGranicus(pdf=b"<html>Agenda</html>"))
    failed = status["failed_documents"]
    # Failed this run, not held back.
    assert status["documents_held"] == 0
    assert failed and all(f["error"] == "not a PDF" and f["target"] and f["reads"] == list(fetch_granicus_meetings.READS)
                          for f in failed.values())
    status, _, client = run(town, tmp_path, FakeGranicus(pdf=b"<html>Agenda</html>"), now=NOW.replace(day=14))
    assert not any(v in client.urls for v in failed) and status["documents_held"] == len(failed)


def test_a_web_page_that_is_not_the_document(town, tmp_path):
    # A page with no text in Granicus's store, and an HTML answer anywhere else, aren't documents: kept as links.
    status, store, _ = run(town, tmp_path / "empty", HtmlAgendas(page=b"<html><head><title>Agenda</title><style>p {}</style></head><body> </body></html>"))
    assert status["not_pdf"] and not any(m.get("agendas") for m in store.values() if m["body"] == "Board of Education")
    status, store, _ = run(town, tmp_path / "elsewhere", FakeGranicus(pdf=AGENDA_PAGE))
    assert status["documents_added"] == 0 and len(status["not_pdf"]) > 1


def test_html_document():
    assert granicus.html_document(f"{ATTACHMENTS}/764fd627b72f8738b1adebece6aa74920.html")
    assert granicus.html_document(f"{PATH_STYLE}/764fd627b72f8738b1adebece6aa74920.htm")
    assert not granicus.html_document("https://s3.amazonaws.com/another_bucket/x.html")
    assert not granicus.html_document(f"{ATTACHMENTS}/764fd627.pdf")
    assert not granicus.html_document(f"https://{HOST}/AgendaViewer.php?view_id=1&clip_id=194")
    assert not granicus.html_document("https://www.stamfordct.gov/agenda.html")
    assert not granicus.html_document(None)


def test_a_redirect_from_an_address_asked_by_path(town, tmp_path):
    class Moved(HtmlAgendas):
        def get(self, url, follow=True):
            # S3 answers the address asked for, by path: its Location is written for that one.
            if url.startswith(PATH_STYLE) and not url.endswith("-moved.html"):
                self.urls.append(url)
                return Redirect(f"/granicus_production_attachments/cityofstamford/{url.rsplit('/', 1)[-1][:-5]}-moved.html")
            return super().get(url, follow)

    status, store, client = run(town, tmp_path, Moved())
    agendas = [d for m in store.values() if m["body"] == "Board of Education" for d in m.get("agendas", [])]
    assert agendas and all(d["converted_from"] == "html" for d in agendas)
    assert all(d["source_url"].startswith("https://s3.amazonaws.com/granicus_production_attachments/cityofstamford/")
               and d["source_url"].endswith("-moved.html") for d in agendas)
    assert not any("/granicus_production_attachments/granicus_production_attachments/" in u for u in client.urls)


# What a Granicus site answers for a viewer link with no document behind it.
EMPTY_TEMPLATE = (b'<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">\n<html>\n<body>\n<table height=50% '
                  b'width=100% border=0>\n<tr height=100%>\n  <td width=100% height=100% align=center valign=middle>\n'
                  b'    <font face="arial"><strong>No Template provided.</strong></font>\n  </td>\n</tr>\n</table>\n'
                  b'</body>\n</html>\n')


def test_a_link_to_the_empty_template_is_no_agenda(town, tmp_path):
    class Empty(FakeGranicus):
        def target(self, url):
            if "view_id=3" in url and "AgendaViewer" in url:
                return f"https://{HOST}/panes/EmptyTemplate.php?template_id="
            return super().target(url)

        def get(self, url, follow=True):
            if "EmptyTemplate.php" in url:
                self.urls.append(url)
                return FakeResponse(EMPTY_TEMPLATE, {"Content-Type": "text/html; charset=utf-8"})
            return super().get(url, follow)

    status, store, _ = run(town, tmp_path, Empty())
    boe = [m for m in store.values() if m["body"] == "Board of Education"]
    assert boe and not any(m.get("agendas") or m.get("agenda_url") for m in boe)
    assert status["no_document"] and not status["not_pdf"] and not status["failed_documents"]
    assert all(v.startswith(f"https://{HOST}/AgendaViewer.php?view_id=3") for v in status["no_document"])
    # The other boards' documents are saved as before.
    assert any(m.get("agendas") for m in store.values() if m["body"] == "Board of Representatives")
    # Asked again next run; the meeting still keeps no link to it.
    status, store, client = run(town, tmp_path, Empty(), now=NOW.replace(day=14))
    assert status["no_document"] and any("EmptyTemplate.php" in u for u in client.urls)
    assert not any(m.get("agenda_url") for m in store.values() if m["body"] == "Board of Education")


def test_empty_template():
    assert granicus.empty_template("https://bristolct.granicus.com/panes/EmptyTemplate.php?template_id=")
    assert not granicus.empty_template("https://bristolct.granicus.com/AgendaViewer.php?view_id=1&clip_id=1")
    assert not granicus.empty_template("https://example.com/panes/EmptyTemplate.php")
    assert not granicus.empty_template(None)


def test_asked_as():
    key = "bristolct/764fd627b72f8738b1adebece6aa74920.html"
    assert (granicus.asked_as(f"https://granicus_production_attachments.s3.amazonaws.com/{key}?x=1")
            == f"https://s3.amazonaws.com/granicus_production_attachments/{key}?x=1")
    assert (granicus.asked_as("https://a_b.s3.us-east-1.amazonaws.com/f.pdf")
            == "https://s3.us-east-1.amazonaws.com/a_b/f.pdf")
    # A bucket's name keeps its case.
    assert granicus.asked_as("https://A_b.s3.amazonaws.com/f.pdf") == "https://s3.amazonaws.com/A_b/f.pdf"
    # A bucket whose name is a host name's, S3's website endpoints, an address with a port (even one that isn't a
    # number), and any other host, as they are.
    for url in ("https://mybucket.s3.amazonaws.com/f.pdf", f"https://{HOST}/AgendaViewer.php?view_id=1&clip_id=2",
                "https://www.boardofreps.org/Data/f.pdf", "https://s3.amazonaws.com/a_b/f.pdf",
                "http://a_b.s3-website-us-east-1.amazonaws.com/x", "https://a_b.s3-accelerate.amazonaws.com/x",
                "https://a_b.s3.amazonaws.com:abc/x.html", "https://a_b.s3.amazonaws.com:443/x.html"):
        assert granicus.asked_as(url) == url


def test_page_pdf_reads_the_charset():
    page = "<p>Caf\u00e9 Item 1</p>".encode("windows-1252")
    assert "Café Item 1" in pdftext.plain_text(htmlfile.page_pdf(page, "text/html; charset=windows-1252"))
    assert htmlfile.page_pdf(b"<html><style>p {}</style></html>") is None
    assert htmlfile.page_pdf(b"<p>x</p>", "text/html; charset=no-such") is not None
    # Named by the page itself, where its server names none.
    meta = b'<html><head><meta charset="windows-1252"></head><body><p>Caf\xe9 Item 1</p></body></html>'
    assert "Café Item 1" in pdftext.plain_text(htmlfile.page_pdf(meta, "text/html"))
    # A page whose only text is its title (an error page), or a Word file's comments, isn't text.
    assert htmlfile.page_pdf(b"<html><head><title>404 Not Found</title></head><body></body></html>") is None
    # A head whose end tag is left out ends at <body>.
    assert htmlfile.page_pdf(b"<html><head ><title>404 Not Found</title><body></body></html>") is None
    assert "Item" in pdftext.plain_text(htmlfile.page_pdf(b"<head><title>T</title></head ><body><p>Item</p></body>"))
    text = pdftext.plain_text(htmlfile.page_pdf(b"<html><head><title>Agenda</title></head><body><!--[if gte mso 9]>"
                                                b"<xml><w:View>Normal</w:View></xml><![endif]--><p>Item 1</p></body></html>"))
    assert "Item 1" in text and "Normal" not in text and "Agenda" not in text


def test_documents_wait_for_the_next_run(town, tmp_path):
    town["granicus_meetings"]["max_documents_per_run"] = 2
    status, store, _ = run(town, tmp_path)
    assert status["documents_added"] == 2 and status["documents_waiting"] > 0
    # Newest meeting first.
    saved = sorted(m["date"] for m in store.values() if m.get("agendas") or m.get("minutes"))
    assert saved[-1] == "2026-12-07"


def test_a_view_that_fails(town, tmp_path):
    run(town, tmp_path)
    status, store, _ = run(town, tmp_path, FakeGranicus(failing_views={4}))
    assert status["views_failed"] == [4] and status["errors"][0].startswith("view 4:")
    # Its meetings are kept as they were.
    assert any(m["body"] == "Board of Finance" and m.get("listed", True) for m in store.values())
    with pytest.raises(FetchError, match="No view could be read"):
        run(town, tmp_path, FakeGranicus(failing_views={3, 4, 14}))
    with pytest.raises(FetchError, match="browser check"):
        run(town, tmp_path, FakeGranicus(checked_views={3}))


def test_unrecognized_and_excluded_names(town, tmp_path):
    del town["granicus_meetings"]["views"][2]["body"]
    town["granicus_meetings"]["exclude_pattern"] = r"Grievance"
    status, store, _ = run(town, tmp_path)
    # The Board of Finance's view names no board the town has: its names are reported, not guessed.
    assert "BOF Regular Monthly Meeting" in status["unrecognized"]
    assert not any(m["body"] == "Board of Finance" for m in store.values())
    assert not any("Grievance" in m["posted_title"] for m in store.values())


def test_an_upcoming_event_becomes_its_recording(config, tmp_path):
    town = copy.deepcopy(config)
    town["granicus_meetings"] = {"host": "boston.granicus.com", "page_url": "https://boston.granicus.com/ViewPublisher.php?view_id=1",
                                 "source_name": "City of Boston", "since": "2026-12-01",
                                 "views": [{"view_id": 1, "bodies": {"Zoning Board of Appeal": "Zoning Board of Appeal",
                                                                     "BPDA Board of Directors": "BPDA Board of Directors"}}]}
    page = (FIXTURES / "granicus_boston_view_1.html").read_text()

    class Boston(FakeGranicus):
        def target(self, url):
            return "https://www.boston.gov/sites/default/files/agenda.pdf"

    status, store, _ = run(town, tmp_path, Boston(views={1: page}))
    # Only the boards the town names; the others are reported.
    assert sorted(m["body"] for m in store.values()) == ["BPDA Board of Directors", "Zoning Board of Appeal"]
    assert "Public Facilities" in status["unrecognized"]
    [zba] = [m for m in store.values() if m["body"] == "Zoning Board of Appeal"]
    assert zba["start_time"] == "09:30" and zba["listed"] and "clip_ids" not in zba
    # Recorded: its event's row is gone, and its clip's is there, by the same name; it stays the one meeting.
    recorded = page.replace("event_id=1127", "clip_id=10900")
    _, store, _ = run(town, tmp_path, Boston(views={1: recorded}), now=NOW.replace(day=16))
    [after] = [m for m in store.values() if m["body"] == "Zoning Board of Appeal"]
    assert after["id"] == zba["id"] and after["clip_ids"] == ["10900"] and after["start_time"] == "09:30"
    # An upcoming event whose row is gone is no longer listed.
    gone = page.replace("Zoning Board of Appeal on 2026-12-15", "Removed")
    _, store, _ = run(town, tmp_path / "other", Boston(views={1: page}))
    _, store, _ = run(town, tmp_path / "other", Boston(views={1: gone}))
    [zba] = [m for m in store.values() if m["body"] == "Zoning Board of Appeal"]
    assert zba["listed"] is False


def test_a_cancelled_meeting_saves_nothing(town, tmp_path):
    views = FakeGranicus().views
    views[14] = views[14].replace("BOR Regular Board Meeting", "CANCELLED - BOR Regular Board Meeting")
    status, store, client = run(town, tmp_path, FakeGranicus(views=views))
    [bor] = [m for m in store.values() if m["body"] == "Board of Representatives"]
    assert bor["status"] == "cancelled" and not bor.get("agendas")
    assert not any("clip_id=16467" in u for u in client.urls)


# ---- The town's config ---------------------------------------------------------------------

def test_the_table_is_checked(town):
    granicus.check(town)
    for change, message in ((lambda t: t.pop("views"), "needs views"),
                            (lambda t: t.update(host="example.com"), "host must be"),
                            (lambda t: t.update(since="May 1"), "since must be"),
                            (lambda t: t["views"].append({"view_id": 14}), "its own view_id"),
                            (lambda t: t["views"][0].update(bodies={"BOR": ""}), "bodies must map"),
                            (lambda t: t["views"][1].update(minutes="no"), "minutes must be"),
                            (lambda t: t.update(exclude_pattern="("), "exclude_pattern"),
                            (lambda t: t.update(max_documents_per_run=0), "max_documents_per_run")):
        broken = copy.deepcopy(town)
        change(broken["granicus_meetings"])
        with pytest.raises(SystemExit, match=message):
            granicus.check(broken)


def test_it_is_a_city_source(town):
    assert meeting_sources.BY_SOURCE["granicus"].school is False
    assert meeting_sources.city_website(town) == town["granicus_meetings"]["page_url"]
    assert json.dumps(meeting_sources.posted_by(town))


# ---- What a review of the reader found -------------------------------------------------------

def test_a_board_whose_minutes_are_elsewhere_keeps_it_combined(town, tmp_path):
    from pipeline import listings
    # A town whose city calendar carries no minutes of its own (no Archive Center).
    town.pop("archive", None)
    _, store, _ = run(town, tmp_path)
    boe = next(m for m in store.values() if m["body"] == "Board of Education" and m["posted_title"] == "BOE Regular Meeting"
               and m["date"] == "2026-12-01")
    calendar = {"id": "calendar-1", "source": "calendar", "slug": "x", "date": boe["date"], "body": boe["body"],
                "status": "scheduled", "start_time": "19:00", "first_seen": boe["first_seen"]}
    together = listings.combine([calendar, boe], "same board, same day")
    # Listed with the city calendar's, it's still a board whose minutes this site doesn't collect.
    assert absences.minutes_gap(town, together, NOW.date()) == {"reason": "not_collected"}
    # A view whose minutes are collected after all: its meetings say so again.
    town["granicus_meetings"]["views"][1]["minutes"] = True
    _, store, _ = run(town, tmp_path)
    assert all(m["minutes_collected"] for m in store.values())


def test_google_docs_viewer_is_never_asked(town, tmp_path):
    class Opaque(FakeGranicus):
        def target(self, url):
            # A viewer link whose document's address can't be read back (a Drive file's).
            return "https://docs.google.com./gview?srcid=abc&embedded=true"

    status, store, client = run(town, tmp_path, Opaque())
    assert status["documents_added"] == 0 and status["failed_documents"]
    assert not any(host_of(u) == GOOGLE for u in client.urls) and not status["failed_hosts"]

    class Later(FakeGranicus):
        # The document's own address redirects there in turn: that hop isn't asked either.
        def get(self, url, follow=True):
            if url.endswith("/16467.pdf"):
                self.urls.append(url)
                assert not follow
                return Redirect("https://docs.google.com/gview?srcid=abc")
            return super().get(url, follow)

    status, store, client = run(town, tmp_path / "later", Later())
    assert not any(host_of(u) == GOOGLE for u in client.urls)
    assert f"https://{HOST}/AgendaViewer.php?view_id=14&clip_id=16467" in status["failed_documents"]
    assert status["documents_added"] > 0 and not status["failed_hosts"]

    # A viewer link the view's page itself writes inside Google's viewer is read back before it's asked.
    views = FakeGranicus().views
    views[14] = views[14].replace('href="//cityofstamford.granicus.com/AgendaViewer.php?view_id=14&clip_id=16467"',
                                  'href="https://docs.google.com/gview?url=https%3A%2F%2Fcityofstamford.granicus.com%2FAgendaViewer.php'
                                  '%3Fview_id%3D14%26clip_id%3D16467"')
    status, store, client = run(town, tmp_path / "page", FakeGranicus(views=views))
    assert not any(host_of(u) == GOOGLE for u in client.urls)
    assert f"https://{HOST}/AgendaViewer.php?view_id=14&clip_id=16467" in client.urls


def test_a_redirect_loop_fails_its_document_not_its_host(town, tmp_path):
    class Loop(FakeGranicus):
        def get(self, url, follow=True):
            if url.endswith("/16467.pdf"):
                self.urls.append(url)
                return Redirect(url)
            return super().get(url, follow)

    status, store, _ = run(town, tmp_path, Loop())
    assert not status["failed_hosts"] and f"https://{HOST}/AgendaViewer.php?view_id=14&clip_id=16467" in status["failed_documents"]
    assert any(d["source_url"].startswith("https://www.boardofreps.org/") for m in store.values() for d in m.get("minutes", []))


def test_a_clip_in_two_views_is_one_meeting(town, tmp_path):
    views = FakeGranicus().views
    views[99] = views[4]
    town["granicus_meetings"]["views"].append({"view_id": 99, "body": "Board of Finance Committee"})
    for _ in range(3):
        _, store, _ = run(town, tmp_path, FakeGranicus(views=views))
        dec10 = [m for m in store.values() if m["date"] == "2026-12-10"]
        assert len(dec10) == 1 and dec10[0]["body"] == "Board of Finance" and dec10[0]["clip_ids"] == ["16478", "16483"]


def test_an_event_named_with_its_time_and_its_clip_without(config, tmp_path):
    town = copy.deepcopy(config)
    town["granicus_meetings"] = {"host": "boston.granicus.com", "page_url": "https://boston.granicus.com/ViewPublisher.php?view_id=1",
                                 "source_name": "City of Boston", "since": "2026-12-01",
                                 "views": [{"view_id": 1, "body": "City Council"}]}

    def row(kind, number, name, when):
        return (f'<tr><td headers="Name">{name}</td><td headers="Date">{when}</td><td>'
                f'<a href="//boston.granicus.com/AgendaViewer.php?view_id=1&{kind}_id={number}">Agenda</a></td></tr>')

    run(town, tmp_path, FakeGranicus(views={1: row("event", 1, "City Council on 2026-12-16 1:00 PM", "Dec 16, 2026 - 01:00 PM")}))
    _, store, _ = run(town, tmp_path, FakeGranicus(views={1: row("clip", 9, "City Council on 2026-12-16", "Dec 16, 2026")}),
                      now=NOW.replace(day=17))
    [m] = store.values()
    assert m["start_time"] == "13:00" and m["clip_ids"] == ["9"]


def test_a_view_whose_minutes_are_elsewhere_saves_none(town, tmp_path):
    views = FakeGranicus().views
    views[3] = views[3].replace("AgendaViewer.php?view_id=3&clip_id=16463", "MinutesViewer.php?view_id=3&clip_id=16463")
    _, store, _ = run(town, tmp_path, FakeGranicus(views=views))
    assert not any(m.get("minutes") for m in store.values() if m["body"] == "Board of Education")


def test_a_renamed_row_stays_its_meeting(town, tmp_path):
    _, store, _ = run(town, tmp_path)
    [bor] = [m for m in store.values() if m["body"] == "Board of Representatives"]
    views = FakeGranicus().views
    views[14] = views[14].replace("BOR Regular Board Meeting", "CANCELLED - BOR Regular Board Meeting")
    _, store, _ = run(town, tmp_path, FakeGranicus(views=views))
    [after] = [m for m in store.values() if m["body"] == "Board of Representatives"]
    assert after["id"] == bor["id"] and after["status"] == "cancelled" and after["listed"]
    # Rows filed under another board by a change to the config are the same meetings, under the new board.
    ids = {m["id"] for m in store.values()}
    town["granicus_meetings"]["views"][2]["body"] = "Finance Board"
    _, store, _ = run(town, tmp_path)
    assert {m["id"] for m in store.values()} == ids
    assert {m["body"] for m in store.values() if m["view_id"] == 4} == {"Finance Board"}


def test_two_sessions_of_a_day_by_their_times(config, tmp_path):
    town = copy.deepcopy(config)
    town["granicus_meetings"] = {"host": "boston.granicus.com", "page_url": "https://boston.granicus.com/ViewPublisher.php?view_id=1",
                                 "source_name": "City of Boston", "since": "2026-12-01",
                                 "views": [{"view_id": 1, "body": "City Council"}]}

    def row(event, name, when):
        return (f'<tr class="listingRow"><td class="listItem" headers="Name">{name}</td>'
                f'<td class="listItem" headers="Date">{when}</td><td class="listItem" headers="AgendaLink">'
                f'<a href="//boston.granicus.com/AgendaViewer.php?view_id=1&event_id={event}">Agenda</a></td></tr>')

    page = ("<table>" + row(1, "City Council on 2026-12-16 10:00 AM", "Dec 16, 2026 - 10:00 AM")
            + row(2, "City Council on 2026-12-16 5:30 PM", "Dec 16, 2026 - 05:30 PM") + "</table>")
    _, store, _ = run(town, tmp_path, FakeGranicus(views={1: page}))
    assert sorted(m["start_time"] for m in store.values()) == ["10:00", "17:30"]


def test_a_page_that_lists_nothing_unlists_nothing(config, tmp_path):
    town = copy.deepcopy(config)
    town["granicus_meetings"] = {"host": "boston.granicus.com", "page_url": "https://boston.granicus.com/ViewPublisher.php?view_id=1",
                                 "source_name": "City of Boston", "since": "2026-12-01",
                                 "views": [{"view_id": 1, "body": "City Council"}, {"view_id": 2, "body": "Board"}]}
    page = (FIXTURES / "granicus_boston_view_1.html").read_text()
    other = (FIXTURES / "granicus_stamford_view_14.html").read_text()
    run(town, tmp_path, FakeGranicus(views={1: page, 2: other}))
    status, store, _ = run(town, tmp_path, FakeGranicus(views={1: "<html>Down for maintenance</html>", 2: other}))
    assert status["views_failed"] == [1] and "no recordings or events" in status["errors"][0]
    assert all(m["listed"] for m in store.values())


def test_a_browser_check_on_the_granicus_site_stops_the_run(town, tmp_path):
    class Checked(FakeGranicus):
        def get(self, url, follow=True):
            if "AgendaViewer" in url:
                raise refusal("browser_check", f"{url}: a browser check", 403)
            return super().get(url, follow)

    with pytest.raises(FetchError, match="browser check"):
        run(town, tmp_path, Checked())
    # What it read is kept, with the run's status.
    assert load_store(tmp_path) and (tmp_path / "meetings" / "granicus_status.json").exists()


def test_more_of_the_table_is_checked(town):
    for change, message in ((lambda t: t["views"][0].update(bodies={" ": "Board"}), "bodies must map"),
                            (lambda t: t["views"][0].update(view_id=True), "its own view_id"),
                            (lambda t: t.update(days_ahead=True), "days_ahead"),
                            (lambda t: t.update(request_delay="slow"), "request_delay")):
        broken = copy.deepcopy(town)
        change(broken["granicus_meetings"])
        with pytest.raises(SystemExit, match=message):
            granicus.check(broken)
