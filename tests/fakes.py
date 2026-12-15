"""Offline stand-ins for network access, serving saved fixtures."""

import io
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def rewritten(pdf: bytes) -> bytes:
    """The same PDF written again by pypdf: the same pages and text, other bytes."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    writer.add_metadata({"/Producer": "another version"})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def convert_with_another_fpdf2(monkeypatch) -> None:
    """From now on, a Word file or a web page's text is converted as another version of fpdf2 might: the same
    text as before (pipeline/wordfile.py's text_pdf), written as other bytes."""
    from pipeline import wordfile

    text_pdf = wordfile.text_pdf
    monkeypatch.setattr(wordfile, "text_pdf", lambda *args, **kwargs: rewritten(text_pdf(*args, **kwargs)))


class FakeResponse:
    def __init__(self, content: bytes, headers: dict | None = None):
        self.content = content
        self.text = content.decode("utf-8", errors="replace")
        self.headers = headers or {}


class FakeCityClient:
    """Serves the saved calendar feed, one event page for every event, and one agenda PDF."""

    def __init__(self, feed: bytes | None = None, event_page: str | None = None):
        self.feed = feed or (FIXTURES / "civicplus_calendar.xml").read_bytes()
        self.event_page = event_page or (FIXTURES / "civicplus_event.html").read_text()
        self.agenda = (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    def get(self, url: str) -> FakeResponse:
        self.urls.append(url)
        self.request_count += 1
        if "RSSFeed.aspx" in url:
            return FakeResponse(self.feed)
        if "Calendar.aspx?EID=" in url:
            return FakeResponse(self.event_page.encode())
        if url.endswith("/Archive.aspx"):
            return FakeResponse((FIXTURES / "civicplus_archive_index.html").read_bytes())
        if "Archive.aspx?ADID=" in url:
            adid = url.rsplit("=", 1)[1]
            # Each archive document gets distinct bytes (a trailing PDF comment), as real ones would.
            content = self.agenda if adid == "20124" else self.agenda + f"\n% document {adid}\n".encode()
            return FakeResponse(content, {"content-disposition": "inline;filename=September 28 2026.pdf"})
        raise AssertionError(f"unexpected URL {url}")


class FakeJSONResponse(FakeResponse):
    def __init__(self, data):
        import json
        super().__init__(json.dumps(data).encode())
        self._data = data

    def json(self):
        return self._data


def saved_issues() -> list[dict]:
    """The saved Open311 pages' requests as APIv2 lists them: an open one acknowledged when its id is
    odd, at its last update; a closed one archived, closed at its last update."""
    import json
    issue = json.loads((FIXTURES / "scf_issue_acknowledged.json").read_text())
    items = {}
    for name in ("open311_open_page.json", "open311_window_page.json"):
        for item in json.loads((FIXTURES / name).read_text()):
            items.setdefault(item["service_request_id"], item)
    issues = []
    for item in items.values():
        data = dict(issue, id=item["service_request_id"], created_at=item["requested_datetime"],
                    updated_at=item["updated_datetime"], lat=item["lat"], lng=item["long"], address=item["address"],
                    request_type={"id": item["service_code"], "title": item["service_name"], "organization": "Gloucester, MA"})
        if item["status"] == "closed":
            data.update(status="Archived", closed_at=item["updated_datetime"])
        elif item["service_request_id"] % 2:
            data.update(status="Acknowledged", acknowledged_at=item["updated_datetime"])
        else:
            data.update(status="Open", acknowledged_at=None)
        issues.append(data)
    return issues


def real_issues() -> list[dict]:
    """A page of real APIv2 requests (Gloucester, October 2026), without what their reporters wrote."""
    import json
    return json.loads((FIXTURES / "scf_v2_issues.json").read_text())["issues"]


class FakeSeeClickFix:
    """Serves a set of APIv2 requests as SeeClickFix lists them: on the organization's Open311 list
    (by submission time and open or closed), and on APIv2 (by request type, submission and update
    time, and status, no page past the 25th), newest first, 100 to a page; and one at a time.
    issues defaults to saved_issues(); a test changes them between runs as the city would."""

    def __init__(self, issues=None, missing_ids=(), services=(), refused_ids=(), refuse_all=False,
                 unlisted_ids=(), failing=None, refuse_listing=None):
        self.services = list(services)
        self.issues = issues if issues is not None else saved_issues()
        self.missing_ids = {str(i) for i in missing_ids}
        # A request made private (403 for that one), or SeeClickFix refusing every lookup.
        self.refused_ids, self.refuse_all = {str(i) for i in refused_ids}, refuse_all
        # Requests on Open311 that APIv2's listings leave out.
        self.unlisted_ids = {str(i) for i in unlisted_ids}
        # "open311" or "v2": that listing answers 503.
        self.failing = failing
        # APIv2's listing refused, as PoliteClient reports it (pipeline/http.py, Lane): True for every
        # listing request, or a function of the URL saying which.
        self.refuse_listing = refuse_listing
        self.urls = []
        self.request_count = 0

    @staticmethod
    def open311(issue: dict) -> dict:
        return {"service_request_id": issue["id"], "service_code": issue["request_type"]["id"],
                "service_name": issue["request_type"]["title"], "requested_datetime": issue["created_at"],
                "updated_datetime": issue["updated_at"], "status": "open" if issue["status"] in ("Open", "Acknowledged") else "closed",
                "lat": issue["lat"], "long": issue["lng"], "address": issue["address"], "description": "", "media_url": None}

    def get(self, url):
        from datetime import datetime
        from urllib.parse import parse_qs, urlsplit

        from pipeline.http import FetchError, Refused
        self.urls.append(url)
        self.request_count += 1
        path = urlsplit(url).path
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}

        def within(ts, start, end):
            t = datetime.fromisoformat(ts)
            return (not start or t >= datetime.fromisoformat(start)) and (not end or t < datetime.fromisoformat(end))

        newest = sorted(self.issues, key=lambda i: datetime.fromisoformat(i["created_at"]), reverse=True)
        if path.endswith("/services.json"):
            return FakeJSONResponse(self.services)
        if path.endswith("/requests.json"):
            if self.failing == "open311":
                raise FetchError(f"{url}: HTTP 503", 503)
            items = [self.open311(i) for i in newest if within(i["created_at"], q.get("start_date"), q.get("end_date"))
                     and q.get("status", self.open311(i)["status"]) == self.open311(i)["status"]]
            page, size = int(q["page"]), int(q["page_size"])
            return FakeJSONResponse(items[(page - 1) * size: page * size])
        if path.endswith("/issues"):
            if self.failing == "v2":
                raise FetchError(f"{url}: HTTP 503", 503)
            if self.refuse_listing is True or (callable(self.refuse_listing) and self.refuse_listing(url)):
                raise Refused("seeclickfix.com/api/v2/issues: HTTP 403", 403)
            page, size = int(q["page"]), int(q["per_page"])
            if size < 2:
                # SeeClickFix answers per_page=1 with its 403 page.
                raise Refused("seeclickfix.com/api/v2/issues: HTTP 403", 403)
            if page > 25:
                raise FetchError(f"{url}: HTTP 400", 400)
            codes, statuses = set(q["request_types"].split(",")), set(q["status"].split(","))
            items = [i for i in newest if str(i["request_type"]["id"]) in codes and i["status"].lower() in statuses
                     and str(i["id"]) not in self.unlisted_ids
                     and within(i["created_at"], q.get("after"), q.get("before"))
                     and within(i["updated_at"], q.get("updated_at_after"), q.get("updated_at_before"))]
            return FakeJSONResponse({"issues": items[(page - 1) * size: page * size], "errors": {},
                                     "metadata": {"pagination": {"entries": len(items), "page": page, "per_page": size}}})
        if "/issues/" in path:
            issue_id = path.rsplit("/", 1)[1]
            if issue_id in self.missing_ids:
                raise FetchError(f"{url}: HTTP 404", 404)
            if self.refuse_all or issue_id in self.refused_ids:
                raise FetchError(f"{url}: HTTP 403", 403)
            issue = next((i for i in self.issues if str(i["id"]) == issue_id), None)
            if issue is None:
                raise FetchError(f"{url}: HTTP 404", 404)
            return FakeJSONResponse(issue)
        raise AssertionError(f"unexpected URL {url}")


class FakeAnthropic:
    """Stands in for anthropic.Anthropic: returns a fixed structured result. Each response has an id of
    its own, as the API's do (the cost log's key)."""

    # A transcription of the fixture agenda (a scan, with no text of its own).
    TRANSCRIPT = {
        "transcript": "# Human Rights Commission\n\n1. Call to order.\n2. Review and approval of July 27, 2026 minutes\n3. Meeting Joe Lucido, Assistant Director of Operations on City ADA compliance\n4. Review HRC Student Member Recruitment Search Draft Description\n5. Community updates.\n6. Next Meeting: October 26",
    }
    PREVIEW = {
        "headline": "ADA compliance with the city's operations director and a draft plan for recruiting a student member.",
        "summary": "The commission will meet with the city's Assistant Director of Operations about ADA compliance and review a draft description for recruiting a student member.",
        # As the model returns them: each with what the agenda says happens to it (summarize.ITEM_LABELS).
        "items": [{"item": "ADA compliance with Joe Lucido", "action": "unstated", "action_words": "",
                   "section": "none", "section_words": ""},
                  {"item": "Student member recruitment description", "action": "unstated", "action_words": "",
                   "section": "none", "section_words": ""},
                  {"item": "Community updates", "action": "unstated", "action_words": "",
                   "section": "none", "section_words": ""}],
        "start_time": "",
        "location": "",
    }
    MINUTES = {
        "headline": "Approved a site plan for 12 Main St.",
        "summary": "The board approved a site plan for 12 Main St.",
        "is_minutes": True,
        "decisions": [{"decision": "Approved the site plan for 12 Main St, 5-0", "outcome": "approved",
                       "quote": "Motion to approve the site plan for 12 Main St. Motion carried 5-0."}],
    }
    # A summary of a meeting's recording, from tests/test_recording_summaries.py's transcript.
    RECORDING = {
        "headline": "Approved $1.5 million for the Fire Department, 10-0.",
        "summary": "The council approved a supplemental appropriation for the Fire Department.",
        "decisions": [{"decision": "Approved a $1.5 million supplemental appropriation for the Fire Department, 10-0",
                       "outcome": "approved",
                       "quote": "the supplemental appropriation of $1.5 million for the fire department. The motion passes 10 to 0",
                       "time": "0:42:10"}],
        "discussion": ["Residents asked the council to keep the Flock camera pause in place."],
    }

    def __init__(self, stop_reason: str = "end_turn", preview: dict | None = None, translation_drops_numbers: bool = False,
                 review_problems: list[dict] | None = None, batch_polls: int | None = 1,
                 batch_results: dict | None = None, input_tokens: int = 1500,
                 translation_stop_reason: str | None = None):
        """batch_polls: how many times a batch is looked at before it has ended (None: never, until
        cancelled). batch_results: a request's result type by its place in the batch ("errored",
        "canceled"), where it isn't "succeeded"; a cancelled batch's requests are all "canceled".
        input_tokens: each summary's and transcription's prompt, in tokens. translation_stop_reason: how
        translations and drafts stop, if not as stop_reason says (reviews and summaries stop as it says)."""
        import uuid
        from types import SimpleNamespace
        self.calls = []
        message_id = lambda: f"msg_{uuid.uuid4().hex[:24]}"
        # Each batch's requests' params, in the order sent.
        self.batches_sent = []
        # Each batch's requests' custom_ids, in the same order.
        self.batch_ids = []
        self.cancelled = []
        outer = self

        def respond(kwargs, record=True):
            import json
            if record:
                outer.calls.append(kwargs)
            properties = kwargs["output_config"]["format"]["schema"]["properties"]
            if set(properties) == {"transcript"}:
                payload = FakeAnthropic.TRANSCRIPT
            elif "discussion" in properties:
                payload = FakeAnthropic.RECORDING
            elif "decisions" in properties:
                payload = FakeAnthropic.MINUTES
            else:
                payload = preview or FakeAnthropic.PREVIEW
            return SimpleNamespace(
                id=message_id(),
                stop_reason=stop_reason,
                content=[SimpleNamespace(type="text", text=json.dumps(payload))],
                usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=400),
            )

        class Stream:
            def __init__(self, kwargs):
                self.kwargs = kwargs

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                return respond(self.kwargs)

        def translate(kwargs, record=True):
            """A "translation" of the English summary in the request: each text marked ES, numbers kept
            (or dropped, for a translation that fails its check)."""
            import json
            import re
            if record:
                outer.calls.append(kwargs)
            text = kwargs["messages"][0]["content"]

            def es(t):
                t = "ES " + re.sub(r"\b[Aa]pproved\b", "aprobó", t)
                return re.sub(r"\d", "", t) if translation_drops_numbers else t
            properties = kwargs["output_config"]["format"]["schema"]["properties"]
            if "problems" in properties:
                # The review of a translation's meaning: what the test says it finds, or nothing.
                return SimpleNamespace(
                    id=message_id(),
                    stop_reason=stop_reason,
                    content=[SimpleNamespace(type="text", text=json.dumps(
                        {"problems": [{"is_error": True, **p} for p in review_problems or []]}))],
                    usage=SimpleNamespace(input_tokens=500, output_tokens=50),
                )
            if "translations" in properties:
                # A town's own text and names, drafted: a list of texts, a list back.
                payload = {"translations": [es(x) for x in json.loads(text[text.index("\n[") + 1:])]}
            else:
                # The summary to translate; a second try has the first translation after it.
                english, _ = json.JSONDecoder().raw_decode(text, text.index("\n{") + 1)
                payload = {k: [es(x) for x in v] if isinstance(v, list) else es(v) for k, v in english.items()}
            return SimpleNamespace(
                id=message_id(),
                stop_reason=translation_stop_reason or stop_reason,
                content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))],
                usage=SimpleNamespace(input_tokens=600, output_tokens=300),
            )

        class Batches:
            def __init__(self):
                self.looked = {}

            def create(self, requests):
                outer.batches_sent.append([r["params"] for r in requests])
                outer.batch_ids.append([r["custom_id"] for r in requests])
                return SimpleNamespace(id=f"batch-{len(outer.batches_sent)}")

            def retrieve(self, batch_id):
                self.looked[batch_id] = self.looked.get(batch_id, 0) + 1
                ended = batch_id in outer.cancelled or (batch_polls is not None and self.looked[batch_id] >= batch_polls)
                return SimpleNamespace(id=batch_id, processing_status="ended" if ended else "in_progress")

            def cancel(self, batch_id):
                outer.cancelled.append(batch_id)

            def results(self, batch_id):
                n = int(batch_id.removeprefix("batch-")) - 1
                requests, ids = outer.batches_sent[n], outer.batch_ids[n]
                out = []
                for i, params in enumerate(requests):
                    kind = "canceled" if batch_id in outer.cancelled else (batch_results or {}).get(i, "succeeded")
                    # A translation or its review has a system prompt; a summary's request is the document.
                    answer = translate if "system" in params and not isinstance(params["system"], str) else respond
                    result = (SimpleNamespace(type="succeeded", message=answer(params, record=False))
                              if kind == "succeeded" else
                              SimpleNamespace(type=kind, error=SimpleNamespace(error=SimpleNamespace(message="overloaded"))))
                    out.append(SimpleNamespace(custom_id=ids[i], result=result))
                # In any order, as the API gives them.
                return reversed(out)

        class Messages:
            def __init__(self):
                self.batches = Batches()

            def stream(self, **kwargs):
                return Stream(kwargs)

            def create(self, **kwargs):
                return translate(kwargs)

        self.messages = Messages()


class FakeDESE:
    """Serves saved DESE open data responses, one per measure."""

    def __init__(self):
        self.urls = []

    def get(self, url):
        import json
        from urllib.parse import unquote_plus
        from pipeline.states.ma.schools import MEASURES
        self.urls.append(url)
        query = unquote_plus(url)
        name = next(n for n, m in MEASURES.items() if m["dataset"] in url and m["where"] in query)
        return FakeJSONResponse(json.loads((FIXTURES / f"dese_{name}.json").read_text()))


class FakeBudgetDLS:
    """Serves saved DLS budget workbooks. Schedule A has FY2024 and FY2025; later
    years come back as zeros, earlier ones as an empty table (as the site does)."""

    def __init__(self):
        self.urls = []

    def get(self, url):
        from urllib.parse import parse_qs, urlparse
        self.urls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        folder = FIXTURES / "dls_budget"
        report = q["rdReport"]
        if report == "ScheduleA.GeneralFund":
            year = int(q["islYear"])
            name = f"schedule_a_{year}.xlsx" if year in (2024, 2025) else "schedule_a_2026.xlsx"
        elif report == "DLS_Bond_Ratings":
            name = "bonds_moodys.xlsx" if q["islCompany"] == "Moodys" else "bonds_sp.xlsx"
        else:
            name = {"RevenueBySource.RBS.RevbySource2": "revenue.xlsx", "Prop2.5.ExcessLevyCapandOverride_10_pres": "levy.xlsx",
                    "FreeCash2": "free_cash.xlsx", "Dashboard.TrendAnalysisReports.StabFund": "stabilization.xlsx",
                    "351GenFunperCapita": "per_capita.xlsx"}[report]
        return FakeResponse((folder / name).read_bytes())


class FakeHousing:
    """Serves trimmed Census permit files, a saved Census Reporter response, a
    stand-in PDF, and DLS parcel counts. Patch pipeline.states.ma.housing.pdf_text with
    shi_pdf_text so the stand-in PDF reads as the saved inventory text."""

    def __init__(self):
        self.urls = []

    def get(self, url):
        import json
        self.urls.append(url)
        folder = FIXTURES / "housing"
        if "census.gov/econ/bps" in url:
            name = url.rsplit("/", 1)[1]
            path = folder / f"bps_{name}"
            text = path.read_bytes() if path.exists() else (folder / "bps_ne2025a.txt").read_bytes().split(b"\n \n")[0]
            return FakeResponse(text)
        if "censusreporter" in url:
            return FakeJSONResponse(json.loads((folder / "census_reporter.json").read_text()))
        if "mass.gov" in url:
            return FakeResponse(b"%PDF-1.7 stand-in")
        if "Parcel_counts" in url:
            return FakeResponse((folder / "dls_parcels.xlsx").read_bytes())
        raise AssertionError(url)


class FakeCensus:
    """Serves TIGERweb's county for any point, and a small saved extract of the Census Bureau's address
    ranges (ADDRFEAT: a few Gloucester streets, and one of Rockport's) as Essex County's file for the
    years given; any other year's file isn't published (404)."""

    def __init__(self, years=(2026,), county="25009"):
        self.years = set(years)
        self.county = county
        self.urls = []

    def get(self, url):
        from pipeline.http import FetchError
        self.urls.append(url)
        if "tigerweb.geo.census.gov" in url:
            return FakeJSONResponse({"features": [{"attributes": {"GEOID": self.county}}]})
        if "/ADDRFEAT/" in url:
            year = int(url.split("/TIGER", 1)[1][:4])
            if year in self.years and f"_{self.county}_" in url:
                return FakeResponse((FIXTURES / "addrfeat_gloucester.zip").read_bytes())
            raise FetchError(f"{url}: HTTP 404", 404)
        raise AssertionError(url)


def shi_pdf_text(pdf: bytes) -> str:
    return (FIXTURES / "housing" / "shi_text.txt").read_text()


class FakePermits:
    """The city's public Drive folder listing and its permit CSV."""
    def __init__(self):
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        if "embeddedfolderview" in url:
            return FakeResponse((FIXTURES / "permits" / "drive_folder.html").read_bytes())
        if "id=NEWFILE" in url:
            return FakeResponse((FIXTURES / "permits" / "inspsrvcs.csv").read_bytes())
        raise AssertionError(f"unexpected URL {url}")


class FakeDrive:
    """The school district's public Drive folders, saved as served. A folder
    with no saved page is empty; every file downloads as a distinct PDF."""
    EMPTY_FOLDER = b'<html><body><div class="flip-entries"></div></body></html>'

    def __init__(self):
        self.urls = []
        self.pdf = (FIXTURES / "civicplus_agenda_scanned.pdf").read_bytes()

    def get(self, url):
        import re
        self.urls.append(url)
        if "embeddedfolderview?id=" in url:
            # An older shared folder's address also carries its resource key.
            page = FIXTURES / "drive" / f"{re.search(r'[?&]id=([\w-]+)', url).group(1)}.html"
            return FakeResponse(page.read_bytes() if page.exists() else self.EMPTY_FOLDER)
        if url.endswith("/meeting-schedule"):
            return FakeResponse((FIXTURES / "drive" / "schedule.html").read_bytes())
        if "uc?export=download&id=" in url:
            return FakeResponse(self.pdf + f"\n% drive file {url.rsplit('=', 1)[1]}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


class FakeManchester:
    """Manchester's two meeting calendars, saved as served: the CivicClerk API
    (two pages of meetings from August 2026) and the city's DotNetNuke calendar
    (September and October 2026; other months are empty), with one saved event
    page served for every event."""
    EMPTY_MONTH = b"<div>No events</div>"

    def __init__(self, civicclerk_pages: list[dict] | None = None):
        import json
        self.pages = civicclerk_pages or [json.loads((FIXTURES / f"civicclerk_events_{n}.json").read_text()) for n in (1, 2)]
        self.urls = []
        self.request_count = 0

    def get(self, url):
        self.urls.append(url)
        self.request_count += 1
        if "api.civicclerk.com" in url:
            return FakeJSONResponse(self.pages[1] if "skiptoken" in url else self.pages[0])
        if "/mctl/EventMonth/selecteddate/" in url:
            month = url.rsplit("/", 1)[1]  # 09-01-2026
            page = FIXTURES / f"dnn_calendar_{month[6:]}-{month[:2]}.html"
            return FakeResponse(page.read_bytes() if page.exists() else self.EMPTY_MONTH)
        if "/mctl/EventDetails" in url:
            return FakeResponse((FIXTURES / "dnn_event.html").read_bytes())
        raise AssertionError(f"unexpected URL {url}")


class FakeFinalsite:
    """A school district's Finalsite board page and the posts on it (Wallingford's Board of
    Education, saved as served), and the Google Docs they link. A post with no saved body
    links only its agenda. Every Doc exports as a distinct PDF; `edits` gives a Doc other
    content, as editing it in place would, and `posts` replaces a post's body."""
    PAGE_URL = "https://www.wallingford.k12.ct.us/board-of-education/board-of-education-meetings"
    SCHEDULE_URL = PAGE_URL + "/board-of-education-schedule-2024"

    def __init__(self, page: str | None = None, posts: dict | None = None, edits: dict | None = None):
        self.page = page or (FIXTURES / "finalsite_board.html").read_text(encoding="utf-8")
        self.posts = posts or {}
        self.edits = edits or {}
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    @staticmethod
    def agenda_only(post_id: str) -> str:
        return (f'<div class="fsElement fsPostElement fsPost  fsSingleItem" id="fsEl_23192"><div class="fsElementContent">'
                f'<article class="fsStyleAutoclear fsBoard-30 " data-post-id="{post_id}"><div class="fsTitle ">A meeting</div>'
                f'<div class="fsBody"><p><a href="https://docs.google.com/document/d/agenda-of-post-{post_id}-0000000/edit'
                f'?usp=sharing" target="_blank">Agenda</a></p></div></article></div></div>')

    def get(self, url):
        import re
        self.urls.append(url)
        self.request_count += 1
        if url == self.PAGE_URL:
            return FakeResponse(self.page.encode())
        if url == self.SCHEDULE_URL:
            return FakeResponse((FIXTURES / "finalsite_schedule.html").read_bytes())
        if url.startswith("https://www.wallingford.k12.ct.us/fs/elements/23192?"):
            post_id = re.search(r"post_id=(\d+)", url).group(1)
            saved = FIXTURES / f"finalsite_post_{post_id}.html"
            body = self.posts.get(post_id) or (saved.read_text(encoding="utf-8") if saved.exists() else self.agenda_only(post_id))
            return FakeResponse(body.encode())
        doc = re.fullmatch(r"https://docs\.google\.com/document/d/([\w-]+)/export\?format=pdf", url)
        if doc:
            content = self.pdf + f"\n% doc {doc.group(1)} {self.edits.get(doc.group(1), '')}\n".encode()
            return FakeResponse(content, {"content-disposition": "attachment; filename=\"AGENDA.pdf\"; "
                                                                 "filename*=UTF-8''AGENDA%20SEPTEMBER%2030%2C%202026%20.pdf"})
        raise AssertionError(f"unexpected URL {url}")


class FakeLinkPage:
    """A school district's page that links each meeting's documents (Methuen Public Schools'
    table, Waltham Public Schools' list, or Nashua's dated lines and the Policy committee's page,
    saved and trimmed: tests/fixtures/linkpage_*.html),
    and the Google Drive files it links, each downloading as a distinct PDF. `page` replaces
    the saved page of the board itself, and `replaced` any page by its address; `missing` lists
    Drive files that answer with a sign-in page instead."""
    METHUEN = "https://www.methuen.k12.ma.us/school-community/meetings-documents"
    WINOOSKI = "https://www.wsdvt.org/school-board/board-agenda/"
    WINOOSKI_MINUTES = "https://www.wsdvt.org/school-board/board-minutes/"
    SOUTH_BURLINGTON = "https://www.sbschools.net/page/school-board"
    # Where Apptegy's short links on South Burlington's page lead (HEAD, answered 301), recorded 2026-11-01.
    THRILLSHARE = "https://files-backend.assets.thrillshare.com/documents/asset/uploaded_file/4049/Sbsd/"
    SHORT_LINKS = {
        "https://aptg.co/LJKxnt": THRILLSHARE + "f3369d70-b9fb-4019-9765-981afab3d279/November-4-Regular-Meeting-Agenda---"
                                                "South-Burlington-School-Board.pdf?disposition=inline",
        "https://aptg.co/7ddYQz": THRILLSHARE + "f2ad036d-bf08-4a15-9a42-5cb5125aec66/10-21-26-School-Board-Meeting-"
                                                "Minutes---Unapproved.pdf?disposition=inline",
        "https://aptg.co/8qb4bT": THRILLSHARE + "8abd7250-8f46-4faf-9abe-4cb46f5520cf/October-7-School-Board-Meeting-"
                                                "Minutes---APPROVED.pdf?disposition=inline",
    }
    WALTHAM = "https://www.walthampublicschools.org/minutes-and-documentation"
    NASHUA = "https://www.nashua.edu/our-district/board-of-education/boe-meeting-agendas-and-minutes"
    NASHUA_POLICY = NASHUA + "/policy"

    def __init__(self, page: str | None = None, missing: tuple = (), replaced: dict | None = None):
        self.pages = {self.METHUEN: FIXTURES / "linkpage_methuen.html", self.WALTHAM: FIXTURES / "linkpage_waltham.html",
                      self.NASHUA: FIXTURES / "linkpage_nashua.html",
                      self.NASHUA_POLICY: FIXTURES / "linkpage_nashua_policy.html",
                      self.WINOOSKI: FIXTURES / "linkpage_winooski_agendas.html",
                      self.WINOOSKI_MINUTES: FIXTURES / "linkpage_winooski_minutes.html",
                      self.SOUTH_BURLINGTON: FIXTURES / "linkpage_south_burlington.html"}
        self.page = page
        self.replaced = replaced or {}
        self.missing = missing
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls = []
        self.heads = []
        self.request_count = 0

    def location(self, url):
        """A short link's target, as PoliteClient.location gives it."""
        self.heads.append(url)
        self.request_count += 1
        if url not in self.SHORT_LINKS:
            raise AssertionError(f"unexpected short link {url}")
        return self.SHORT_LINKS[url]

    def get(self, url):
        import re
        from urllib.parse import urlparse
        self.urls.append(url)
        self.request_count += 1
        if url in self.replaced:
            return FakeResponse(self.replaced[url].encode())
        if url in self.pages:
            replaced = self.page is not None and url in (self.METHUEN, self.NASHUA)
            return FakeResponse(self.page.encode() if replaced else self.pages[url].read_bytes())
        drive = re.fullmatch(r"https://drive\.google\.com/uc\?export=download&id=([\w-]+)", url)
        if drive:
            if drive.group(1) in self.missing:
                return FakeResponse(b"<html>Sign in</html>")
            return FakeResponse(self.pdf + f"\n% file {drive.group(1)}\n".encode(),
                                {"content-disposition": f'attachment; filename="{drive.group(1)}.pdf"'})
        doc = re.fullmatch(r"https://docs\.google\.com/document/d/([\w-]+)/export\?format=pdf", url)
        if doc or urlparse(url).path.lower().endswith(".pdf"):
            return FakeResponse(self.pdf + f"\n% file {doc.group(1) if doc else url}\n".encode())
        raise AssertionError(f"unexpected URL {url}")


class FakeDiligent:
    """A Diligent Community portal (Burlington School District's, saved and trimmed:
    tests/fixtures/diligent_burlington.json), serving its list of meetings, each meeting's
    documents (tests/fixtures/diligent_documents.json, with each document's id made the
    meeting's own), and each document as a distinct PDF. `entries` replaces the list,
    `documents` a meeting's documents by its id, and `content` a document's bytes by its id."""
    BASE = "https://bsdvt.community.highbond.com"

    def __init__(self, entries: list | None = None, documents: dict | None = None, content: dict | None = None):
        import json
        self.entries = entries if entries is not None else json.loads((FIXTURES / "diligent_burlington.json").read_text())
        self.template = json.loads((FIXTURES / "diligent_documents.json").read_text())
        self.documents = documents or {}
        self.content = content or {}
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    def documents_for(self, meeting_id: int) -> dict:
        if meeting_id in self.documents:
            return {"Documents": self.documents[meeting_id]}
        return {"Documents": [{**d, "Id": meeting_id * 100 + d["DocumentType"], "MeetingId": meeting_id}
                              for d in self.template["Documents"]]}

    def get(self, url):
        import json
        import re
        self.urls.append(url)
        self.request_count += 1
        if url.startswith(f"{self.BASE}/Services/MeetingsService.svc/meetings?"):
            return FakeResponse(json.dumps(self.entries).encode())
        found = re.fullmatch(rf"{re.escape(self.BASE)}/Services/MeetingsService\.svc/meetings/(\d+)/meetingDocuments", url)
        if found:
            return FakeResponse(json.dumps(self.documents_for(int(found.group(1)))).encode())
        found = re.fullmatch(rf"{re.escape(self.BASE)}/document/(\d+)(/\?printPdf=true)?", url)
        if found:
            doc_id = int(found.group(1))
            content = self.content.get(doc_id, self.pdf + f"\n% document {doc_id}\n".encode())
            return FakeResponse(content, {"content-disposition": f'inline; filename="Document {doc_id}.pdf"'})
        raise AssertionError(f"unexpected URL {url}")


class FakeCivicWeb(FakeDiligent):
    """Hartford's CivicWeb portal, an older Diligent Community: its list of meetings
    (tests/fixtures/civicweb_hartford.json, trimmed) and the City Council's documents of
    November 9, 2026 (civicweb_documents.json, their HTML left out), which it gives as the
    list itself, with no Format or LastModified: the agenda (type 1), the agenda package (4),
    and the minutes as a Word document shown as HTML (9). Each meeting is given them with ids
    of its own; `documents` replaces a meeting's by its id. A HEAD of a document answers with
    the Last-Modified `marks` gives by its id, else one date for all."""
    BASE = "https://hartford.civicweb.net"

    def __init__(self, entries: list | None = None, documents: dict | None = None, content: dict | None = None,
                 marks: dict | None = None):
        import json
        super().__init__(entries if entries is not None else json.loads((FIXTURES / "civicweb_hartford.json").read_text()),
                         documents, content)
        self.template = json.loads((FIXTURES / "civicweb_documents.json").read_text())
        # The Last-Modified a document's address answers a HEAD with, by its id (None: no header).
        self.marks = marks or {}
        self.heads = []

    def head(self, url):
        import re
        self.heads.append(url)
        self.request_count += 1
        found = re.fullmatch(rf"{re.escape(self.BASE)}/document/(\d+)/?(\?printPdf=true)?", url)
        if not found:
            raise AssertionError(f"unexpected HEAD {url}")
        mark = self.marks.get(int(found.group(1)), "Sun, 08 Nov 2026 18:17:25")
        return FakeResponse(b"", {"Last-Modified": mark} if mark else {})

    def documents_for(self, meeting_id: int) -> list:
        if meeting_id in self.documents:
            return self.documents[meeting_id]
        return [{**d, "Id": meeting_id * 100 + d["DocumentType"], "MeetingId": meeting_id} for d in self.template]


class FakeOpenGov:
    """Rhode Island's Open Meetings portal for South Kingstown's School Committee: its completed
    meetings' feed (tests/fixtures/opengov_completed.xml: four meetings of 2026 and one of
    2006), and meeting pages (opengov_meeting_minutes.html, with an agenda and minutes, and
    opengov_meeting_amended.html, with an agenda and its amended version), trimmed. Meeting
    1094488 is served the first page with its own file numbers, and 1082970 the first page
    marked "Annual Calendar". `upcoming` and `cancelled` are feed items ((id, "2026-10-27
    17:00") pairs) for those feeds, `pages` replaces a meeting's page by its id, and `content`
    a file's bytes by its number. `dockets` are ClerkBase dockets by address (a docket of
    Pawtucket's City Council, tests/fixtures/clerkbase_docket.htm, trimmed), each a page, or an
    HTTP status to answer with; ClerkBase answers any other with 404."""
    BASE = "https://opengov.sos.ri.gov"

    def __init__(self, upcoming=(), cancelled=(), pages: dict | None = None, content: dict | None = None,
                 dockets: dict | None = None):
        import re
        self.dockets = dockets or {}
        minutes = (FIXTURES / "opengov_meeting_minutes.html").read_text()
        self.pages = {
            1093108: minutes,
            1094476: (FIXTURES / "opengov_meeting_amended.html").read_text(),
            1094488: minutes.replace("565478", "568425").replace("567158", "568999"),
            1082970: re.sub(r'(id="trMeetingAnnualCalendar">.*?<td>\s*)No', r"\1Yes", minutes, flags=re.S),
            **(pages or {}),
        }
        self.feeds = {3: (FIXTURES / "opengov_completed.xml").read_text(), 1: self.feed(upcoming), 4: self.feed(cancelled)}
        self.content = content or {}
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    @staticmethod
    def feed(items) -> str:
        from datetime import datetime
        from email.utils import format_datetime
        from zoneinfo import ZoneInfo
        entries = "".join(
            f"<item><link>https://opengov.sos.ri.gov/OpenMeetingsPublic/MeetingInformation?MeetingID={i}</link>"
            f"<title> - {when}</title><description>215 Columbia Street, Wakefield, RI, 02879 &lt;br/&gt; Filed on: x"
            f"</description><pubDate>{format_datetime(datetime.fromisoformat(when).replace(tzinfo=ZoneInfo('America/New_York')))}"
            "</pubDate></item>" for i, when in items)
        return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Feed</title>{entries}</channel></rss>'

    def get(self, url):
        import re
        from urllib.parse import unquote
        self.urls.append(url)
        self.request_count += 1
        found = re.match(rf"{re.escape(self.BASE)}/RSSFeed/Rss\?feedType=(\d+)&.*PublicBodies=(.+)$", url)
        if found:
            if unquote(found.group(2)) != "South Kingstown School Committee":
                return FakeResponse(self.feed([]).encode())
            return FakeResponse(self.feeds[int(found.group(1))].encode())
        found = re.fullmatch(rf"{re.escape(self.BASE)}/OpenMeetingsPublic/MeetingInformation\?MeetingID=(\d+)", url)
        if found:
            return FakeResponse(self.pages[int(found.group(1))].encode())
        if url.startswith("https://clerkshq.com/"):
            from pipeline.http import FetchError
            docket = self.dockets.get(url, 404)
            if isinstance(docket, int):
                raise FetchError(f"{url}: HTTP {docket}", docket)
            return FakeResponse(docket.encode())
        found = re.fullmatch(rf"{re.escape(self.BASE)}/Common/DownloadMeetingFiles\?FilePath=(.+)", url)
        if found:
            number = re.search(r"(\d+)\.pdf$", unquote(found.group(1))).group(1)
            return FakeResponse(self.content.get(number, self.pdf + f"\n% file {number}\n".encode()))
        raise AssertionError(f"unexpected URL {url}")


class FakeOpenGovTown(FakeOpenGov):
    """The Open Meetings portal as a city's feeds have it (tests/fixtures/opengov_town_completed.xml: Central
    Falls's completed meetings of November 22 to December 13, of 2026, 2025 and 2008, trimmed; and
    opengov_town_upcoming.xml, its upcoming City Council meeting), its feeds answering as the portal does:
    PublicBodies= matches the bodies whose names begin with it, FromDate/ToDate their month and day in any year,
    and only an upcoming item names its body. `bodies` gives each meeting's body (the name its page has; a meeting
    not given is the City Council's), each page the first fixture's with its body and file numbers its own;
    `cancelled` are meeting ids the cancelled feed lists, from the completed ones."""

    def __init__(self, bodies: dict | None = None, cancelled=(), pages: dict | None = None, **kwargs):
        import re
        super().__init__(**kwargs)
        self.bodies = {i: "Central Falls City Council" for i in self.ids("completed") + self.ids("upcoming")}
        self.bodies.update(bodies or {})
        self.cancelled_ids = set(cancelled)
        minutes = (FIXTURES / "opengov_meeting_minutes.html").read_text()
        for i, body in self.bodies.items():
            self.pages[i] = re.sub(r"\b56(5478|7158)\b", lambda m: f"{i}{1 if m.group(1) == '5478' else 2}",
                                   minutes.replace("South Kingstown School Committee", body))
        self.pages.update(pages or {})

    @staticmethod
    def items(name: str) -> list[str]:
        import re
        return re.findall(r"<item>.*?</item>", (FIXTURES / f"opengov_town_{name}.xml").read_text())

    def ids(self, name: str) -> list[int]:
        import re
        return [int(re.search(r"MeetingID=(\d+)", i).group(1)) for i in self.items(name)]

    def get(self, url):
        import re
        from urllib.parse import parse_qs, urlsplit
        found = re.match(rf"{re.escape(self.BASE)}/RSSFeed/Rss\?", url)
        if not found:
            return super().get(url)
        self.urls.append(url)
        self.request_count += 1
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}
        feed = int(query["feedType"])
        items = self.items("upcoming" if feed == 1 else "completed")
        kept = []
        for item in items:
            i = int(re.search(r"MeetingID=(\d+)", item).group(1))
            if not self.bodies[i].startswith(query["PublicBodies"]):
                continue
            if feed == 3 and i in self.cancelled_ids or feed == 4 and i not in self.cancelled_ids:
                continue
            if query["FromDate"]:
                month_day = re.search(r"<title>.*?(\d\d/\d\d)/\d{4}", item).group(1)
                if not query["FromDate"][:5] <= month_day <= query["ToDate"][:5]:
                    continue
            kept.append(item)
        return FakeResponse(('<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Feed</title>'
                             + "".join(kept) + "</channel></rss>").encode())


class FakePrivateBucket:
    """The private store (pipeline/cost_log.py) through boto3's S3 client calls, as a dict of key -> body.
    Lists a page of PAGE keys at a time, as S3 does 1,000. failing: how many puts fail before they work
    again (None: every one)."""

    PAGE = 3

    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.puts = []
        self.deletes = []
        # Keys whose delete fails.
        self.failing_deletes = set()
        self.failing = 0
        # Called once, just before the next put is applied (a write by another run in between).
        self.before_put = None

    class Conflict(Exception):
        """A conditional write whose condition no longer held, as botocore's ClientError gives it."""

        def __init__(self, status):
            super().__init__(status)
            codes = {404: "NoSuchKey", 409: "ConditionalRequestConflict", 412: "PreconditionFailed", 429: "TooManyRequests"}
            self.response = {"ResponseMetadata": {"HTTPStatusCode": status}, "Error": {"Code": codes[status]}}

    @staticmethod
    def etag(body) -> str:
        import hashlib
        return '"' + hashlib.md5(body).hexdigest() + '"'

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey(Key)
        body = self.objects[Key]
        return {"Body": type("Body", (), {"read": lambda self: body})(), "ETag": self.etag(body)}

    def put_object(self, Bucket, Key, Body, ContentType=None, IfMatch=None, IfNoneMatch=None):
        if self.failing is None or self.failing > 0:
            if self.failing:
                self.failing -= 1
            raise ConnectionError("the bucket can't be reached")
        # Another run's write, landing between this one's read and its write.
        if self.before_put:
            before, self.before_put = self.before_put, None
            before()
        if IfNoneMatch == "*" and Key in self.objects:
            raise self.Conflict(412)
        if IfMatch is not None and Key not in self.objects:
            raise self.Conflict(404)
        if IfMatch is not None and self.etag(self.objects[Key]) != IfMatch:
            raise self.Conflict(412)
        self.objects[Key] = Body
        self.puts.append(Key)
        return {"ETag": self.etag(Body)}

    def delete_object(self, Bucket, Key):
        if Key in self.failing_deletes:
            raise ConnectionError("the bucket can't be reached")
        self.objects.pop(Key, None)
        self.deletes.append(Key)

    def list_objects_v2(self, Bucket, Prefix, Delimiter=None, ContinuationToken=None):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        if Delimiter:
            folders = sorted({Prefix + k[len(Prefix):].split(Delimiter)[0] + Delimiter
                              for k in keys if Delimiter in k[len(Prefix):]})
            keys = [k for k in keys if Delimiter not in k[len(Prefix):]]
            return {"Contents": [{"Key": k} for k in keys], "CommonPrefixes": [{"Prefix": f} for f in folders],
                    "IsTruncated": False}
        start = int(ContinuationToken or 0)
        page = keys[start:start + self.PAGE]
        more = start + self.PAGE < len(keys)
        return {"Contents": [{"Key": k} for k in page], "IsTruncated": more,
                **({"NextContinuationToken": str(start + self.PAGE)} if more else {})}

    def lines(self, prefix: str) -> list[dict]:
        """Every line of the objects under prefix, in the order of their keys."""
        import json
        return [json.loads(line) for k in sorted(self.objects) if k.startswith(prefix) and k.endswith(".jsonl")
                for line in self.objects[k].decode().splitlines()]


class JSONResponse:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def socrata_rows() -> list[dict]:
    """Real rows of Somerville's 311 dataset (4pyi-uqq6), as the reader selects them: service
    requests from June 2025 to October 2026, with some calls for information and feedback."""
    import json
    return json.loads((FIXTURES / "socrata_311_rows.json").read_text())


class FakeSocrata:
    """A Socrata portal serving rows (socrata_rows() by default) to SoQL queries: the $where the
    reader writes (comparisons, AND, OR, in (...)), $order and $limit. A number-like value
    compares as a number, as the dataset's numeric id does. A test changes rows between runs, or
    while a run reads (on_page, called before each page), as the city's daily load would."""

    def __init__(self, rows=None, on_page=None, failing=False):
        self.rows = rows if rows is not None else socrata_rows()
        self.on_page = on_page
        self.failing = failing
        self.urls = []
        self.request_count = 0

    @staticmethod
    def value(v):
        return int(v) if isinstance(v, str) and v.isdigit() else v

    def matches(self, row: dict, where: str) -> bool:
        import re

        class Column:
            def __init__(self, v):
                self.v = FakeSocrata.value(v)

            def compare(self, other, op):
                other = FakeSocrata.value(other)
                return self.v is not None and op(self.v, other)

            def __eq__(self, o): return self.compare(o, lambda a, b: a == b)
            def __gt__(self, o): return self.compare(o, lambda a, b: a > b)
            def __ge__(self, o): return self.compare(o, lambda a, b: a >= b)
            def __lt__(self, o): return self.compare(o, lambda a, b: a < b)
            def __hash__(self): return hash(self.v)

        def code(part: str) -> str:
            """SoQL outside its string literals, as Python: each column a Column."""
            part = re.sub(r"(?<![<>!=])=(?!=)", "==", part).replace(" AND ", " and ").replace(" OR ", " or ")
            return re.sub(r":?\b[a-z_][a-z0-9_]*\b",
                          lambda m: m.group(0) if m.group(0) in ("in", "and", "or") else f"col({m.group(0)!r})", part)

        parts = re.split(r"('(?:[^']|'')*')", where)
        expr = "".join(part if part.startswith("'") else code(part) for part in parts)
        # A list of one is a tuple of one.
        expr = re.sub(r"\bin \(([^)]*)\)", r"in (\1,)", expr)
        return eval(expr, {"col": lambda name: Column(row.get(name))})

    def get(self, url):
        from urllib.parse import parse_qs, urlsplit
        self.urls.append(url)
        self.request_count += 1
        if self.on_page:
            self.on_page(self)
        if self.failing:
            from pipeline.http import FetchError
            raise FetchError("data.example.gov: HTTP 503", 503)
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        rows = [r for r in self.rows if self.matches(r, query["$where"])]
        keys = [k.strip() for k in query["$order"].split(",")]
        rows.sort(key=lambda r: tuple(self.value(r.get(k)) for k in keys))
        return JSONResponse(rows[:int(query["$limit"])])


def ckan_rows() -> list[dict]:
    """Real rows of Boston's 311 resource on data.boston.gov (254adca6-64ab-4c5c-9fc0-a6da622be185), with the
    columns the reader can keep: the newest on December 13, 2026, some from September, the oldest still open
    (August 2025), and some closed from August 2025."""
    import json
    return json.loads((FIXTURES / "ckan_311_rows.json").read_text())


class FakeCKAN:
    """A CKAN portal's datastore_search over rows (ckan_rows() by default): limit, offset, sort (columns, each
    asc or desc), fields, filters (a column to a value or a list of values) and distinct, as CKAN takes them. A
    test changes rows between runs, or while a run reads (on_page, called before each request), as the city's
    daily load would. rows_max caps a page, as a portal's ckan.datastore.search.rows_max does (32,000 by
    default), and the result says the limit used. A distinct search sorted by _id (the default) is refused,
    as PostgreSQL refuses it."""

    def __init__(self, rows=None, on_page=None, failing=False, resource="254adca6-64ab-4c5c-9fc0-a6da622be185",
                 rows_max=32000):
        self.rows = rows if rows is not None else ckan_rows()
        self.rows_max = rows_max
        self.on_page = on_page
        self.failing = failing
        self.resource = resource
        self.urls = []
        self.request_count = 0

    def get(self, url):
        import json
        from urllib.parse import parse_qs, urlsplit
        self.urls.append(url)
        self.request_count += 1
        if self.on_page:
            self.on_page(self)
        if self.failing:
            from pipeline.http import FetchError
            raise FetchError("data.example.gov: HTTP 503", 503)
        parts = urlsplit(url)
        assert parts.path == "/api/3/action/datastore_search", url
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if query.get("resource_id") != self.resource:
            return JSONResponse({"success": False, "error": {"__type": "Not Found Error", "message": "Not found: Resource"}})
        if query.get("distinct") == "true" and not query.get("sort"):
            return JSONResponse({"success": False, "error": {"__type": "Validation Error",
                                                             "message": "for SELECT DISTINCT, ORDER BY expressions must appear in select list"}})
        rows = list(self.rows)
        for column, wanted in json.loads(query.get("filters", "{}")).items():
            wanted = wanted if isinstance(wanted, list) else [wanted]
            rows = [r for r in rows if r.get(column) in wanted]
        for key in reversed([k.strip() for k in query.get("sort", "").split(",") if k.strip()]):
            column, _, order = key.partition(" ")
            # Nulls last, as PostgreSQL sorts them ascending.
            rows.sort(key=lambda r: (r.get(column) is None, 0 if r.get(column) is None else r.get(column)),
                      reverse=order.strip() == "desc")
        columns = query["fields"].split(",") if "fields" in query else None
        if columns:
            rows = [{c: r.get(c) for c in columns} for r in rows]
        if query.get("distinct") == "true":
            rows = list({json.dumps(r, sort_keys=True): r for r in rows}.values())
        total = len(rows)
        offset, limit = int(query.get("offset", 0)), min(int(query.get("limit", 100)), self.rows_max)
        result = {"records": rows[offset:offset + limit], "limit": limit}
        if query.get("include_total") != "false":
            result["total"] = total
        return JSONResponse({"success": True, "result": result})


def boardbook_package(title: str, agenda_pages: int = 2, attachments: tuple = ("Draft minutes", "Presentation"),
                      bookmarks: bool = True) -> bytes:
    """An agenda package laid out as BoardBook Premier makes them: the agenda's pages, then each
    attachment's, bookmarked under a root "Agenda" by item ("1. CALL TO ORDER") and, under its item,
    by attachment. Each page has its text, so the agenda's can be told from the attachments'."""
    import io

    from fpdf import FPDF
    from pypdf import PdfReader, PdfWriter

    pdf = FPDF(format="letter")
    pdf.set_font("helvetica", size=11)
    for n in range(agenda_pages):
        pdf.add_page()
        pdf.multi_cell(0, 6, f"{title}\nAgenda page {n + 1}\n{n + 1}. ITEM {n + 1}")
    for name in attachments:
        pdf.add_page()
        pdf.multi_cell(0, 6, f"Attachment: {name}")
    reader = PdfReader(io.BytesIO(bytes(pdf.output())))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    if bookmarks:
        root = writer.add_outline_item(title="Agenda", page_number=0)
        for n in range(agenda_pages):
            item = writer.add_outline_item(title=f"{n + 1}. ITEM {n + 1}", page_number=n, parent=root)
            if n < len(attachments):
                writer.add_outline_item(title=attachments[n], page_number=agenda_pages + n, parent=item)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class FakeBoardBook:
    """BoardBook Premier for Bristol Public Schools: its organization's page (tests/fixtures/
    boardbook_bristol.html, eight meetings), each meeting's agenda page (boardbook_agenda.html,
    with the meeting's own number), its agenda package (boardbook_package()), the minutes viewer
    (boardbook_minutes_viewer.html) and the minutes' PDF. `agenda_pages` replaces an agenda page
    by meeting number, `packages` a package, and `minutes` a minutes PDF."""
    BASE = "https://meetings.boardbook.org"
    PAGE = f"{BASE}/Public/Organization/2447"

    def __init__(self, page: str | None = None, agenda_pages: dict | None = None, packages: dict | None = None,
                 minutes: dict | None = None):
        self.page = page if page is not None else (FIXTURES / "boardbook_bristol.html").read_text()
        self.agenda_page = (FIXTURES / "boardbook_agenda.html").read_text()
        self.viewer = (FIXTURES / "boardbook_minutes_viewer.html").read_text()
        self.agenda_pages = agenda_pages or {}
        self.packages = packages or {}
        self.minutes = minutes or {}
        self.pdf = (FIXTURES / "finalsite_doc.pdf").read_bytes()
        self.urls = []
        self.request_count = 0

    def get(self, url):
        import re
        self.urls.append(url)
        self.request_count += 1
        if url == self.PAGE:
            return FakeResponse(self.page.encode())
        found = re.fullmatch(rf"{re.escape(self.BASE)}/Public/(Agenda|DownloadAgenda|Minutes)/bristol\?meeting=(\d+)", url)
        if found:
            kind, number = found.group(1), int(found.group(2))
            if kind == "Agenda":
                page = self.agenda_pages.get(number, self.agenda_page.replace("772970", str(number)))
                return FakeResponse(page.encode())
            if kind == "DownloadAgenda":
                content = self.packages.get(number) or boardbook_package(f"Meeting {number}")
                return FakeResponse(content, {"content-disposition": f'attachment; filename="Meeting {number}.pdf"'})
            return FakeResponse(self.viewer.replace("723306", str(number)).encode())
        found = re.fullmatch(rf"{re.escape(self.BASE)}/Public/DownloadSnapshot\?SnapshotUri=Org2447%2FMeeting(\d+)%2F"
                             r"Minutes%2FUnit%2FPublic\.pdf", url)
        if found:
            number = int(found.group(1))
            return FakeResponse(self.minutes.get(number, self.pdf + f"\n% minutes {number}\n".encode()))
        raise AssertionError(f"unexpected URL {url}")
