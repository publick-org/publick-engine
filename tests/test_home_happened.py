"""The home page's "What happened" (pipeline/home_happened.py, site/templates/home_happened.html)."""
import re
from datetime import date

from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup, escape

from pipeline import build_site, i18n
from pipeline.home_happened import MAX_ROWS, lead_rank, what_happened

TODAY = date(2026, 12, 7)
MAIN = ["City Council", "School Committee", "Board of Education"]


def meeting(day: str, body: str, source: str | None = None, **more) -> dict:
    """A past meeting: source "minutes" or "recording" for one with a summary's line from it, None for neither."""
    return {"date": day, "body": body, "body_en": body, "title": body, "url": f"/meetings/{day}-{body.lower().replace(' ', '-')}/",
            "status": "scheduled", "listed": True, "preview": None, "public_hearing": False, "special": False,
            "preview_line": f"What the {body} did." if source else None, "preview_from": source, "preview_checked": None,
            "minutes_doc": {"file": "m.pdf"} if source == "minutes" else None, "recordings": [{"url": "v"}] if source == "recording" else [],
            "transcript_doc": {"sha256": "x"} if source == "recording" else None, **more}


def test_rows_by_meeting_date_the_last_two_weeks():
    """Every held meeting with a summary from its minutes or its recording, votes or not, newest meeting first, for
    the last two weeks, however many that is (Worcester, 2026-12-07)."""
    past = [meeting("2026-12-03", "License Commission", "recording"),
            meeting("2026-12-03", "School Committee"),
            meeting("2026-11-30", "Zoning Board of Appeals", "recording"),
            meeting("2026-11-30", "School Committee Operations and Governance"),
            meeting("2026-11-24", "City Council", "minutes"),
            meeting("2026-11-23", "Cancelled Board", "minutes", status="cancelled"),
            meeting("2026-11-02", "Planning Board", "minutes")]
    found = what_happened(past, TODAY, MAIN)
    assert [m["body"] for m in found["rows"]] == ["License Commission", "Zoning Board of Appeals", "City Council"]
    assert found["since"] == "2026-11-24"
    assert [m["body"] for m in found["named"]] == ["School Committee", "School Committee Operations and Governance"]
    assert found["more"] == 0
    # Many recorded boards in two weeks are shown, not cut to three; past MAX_ROWS, the rest are counted.
    many = [meeting(f"2026-12-0{d}", f"Board {d}", "recording") for d in range(6, 0, -1)]
    assert len(what_happened(many, TODAY, MAIN)["rows"]) == 6
    busy = [meeting(f"2026-12-0{d % 6 + 1}", f"Board {d}", "recording") for d in range(14)]
    busy.sort(key=lambda m: m["date"], reverse=True)
    found = what_happened(busy, TODAY, MAIN)
    assert len(found["rows"]) == MAX_ROWS and found["cut"] == 14 - MAX_ROWS
    assert found["since"] == found["rows"][-1]["date"]


def test_at_least_three_rows_however_far_back():
    """A quiet two weeks still has three rows, and the line counts from the oldest of them."""
    past = [meeting("2026-12-01", "City Council", "minutes"), meeting("2026-11-10", "Planning Board", "minutes"),
            meeting("2026-10-20", "Board of Health", "recording"), meeting("2026-10-01", "Library Board", "minutes")]
    found = what_happened(past, TODAY, MAIN)
    assert [m["date"] for m in found["rows"]] == ["2026-12-01", "2026-11-10", "2026-10-20"]
    assert found["since"] == "2026-10-20"
    # But not months back, for a town whose summaries stopped.
    stale = [meeting("2026-12-01", "City Council", "minutes"), meeting("2026-08-01", "Planning Board", "minutes"),
             meeting("2026-07-01", "Board of Health", "minutes")]
    assert [m["date"] for m in what_happened(stale, TODAY, MAIN)["rows"]] == ["2026-12-01"]


def test_also_met_names_three_by_the_lead_rule_and_counts_the_rest():
    """The line names at most three, the ones the home page leads with (the governing body, then the school board,
    then a meeting with an agenda summary or a hearing), and counts the rest; it leaves out a meeting whose minutes
    are posted or whose recording is found but not yet summarized, and one that didn't take place."""
    past = [meeting("2026-12-04", "Conservation Commission", "recording"),
            meeting("2026-12-03", "Planning Board", preview={"headline": "x"}),
            meeting("2026-12-02", "School Committee"),
            *[meeting(f"2026-11-{d}", f"Committee {d}") for d in range(25, 30)],
            meeting("2026-11-24", "City Council"),
            meeting("2026-11-23", "Board of Health", "minutes"),
            meeting("2026-11-23", "Library Board", minutes_doc={"file": "x.pdf"}),
            meeting("2026-11-23", "Recorded Board", recordings=[{"url": "v"}]),
            meeting("2026-11-23", "Gone Board", listed=False),
            meeting("2026-11-23", "Moved Board", status="rescheduled"),
            meeting("2026-11-23", "Doubtful Board", correction={"doubtful": True}),
            meeting("2026-11-23", "Postponed Board", status="postponed")]
    found = what_happened(past, TODAY, MAIN)
    assert [(m["body"], m["date"]) for m in found["named"]] == [
        ("City Council", "2026-11-24"), ("School Committee", "2026-12-02"), ("Planning Board", "2026-12-03")]
    assert found["more"] == 5


def test_the_lead_rule_is_the_week_lists():
    """The governing body first, then the school board, then a meeting with something to read, then the rest; the
    home page's week list leads with the same."""
    council, school = meeting("2026-12-01", "City Council"), meeting("2026-12-01", "School Committee")
    hearing, other = meeting("2026-12-01", "Licensing Board", public_hearing=True), meeting("2026-12-01", "Library Board")
    assert sorted([other, hearing, school, council], key=lambda m: lead_rank(m, MAIN)) == [council, school, hearing, other]
    week = [meeting(f"2026-12-0{d}", f"Board {d}", status="scheduled") for d in range(1, 8)] + [hearing, council]
    for m in week:
        m["status"] = "scheduled"
    chosen = build_site.home_meetings(week, MAIN)["full"]
    assert council in chosen and hearing in chosen and len(chosen) == build_site.HOME_FULL


def render(lang: str = "en", recordings: bool = True, documents: bool = True, **happened) -> str:
    env = Environment(loader=FileSystemLoader(str(build_site.SITE_DIR / "templates")), autoescape=True,
                      trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.i18n"])
    env.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True, pgettext=i18n.pgettext)
    env.policies["ext.i18n.trimmed"] = True
    env.filters.update(date=build_site.format_date, time=build_site.format_time)
    env.globals["list_text"] = lambda items: Markup(build_site.list_text([escape(i) for i in items]))
    config = {"meetings": {}, **({"recordings": {}} if recordings else {})}
    with i18n.use(lang):
        return env.get_template("home_happened.html").render(
            config=config, meeting_links={"documents": documents}, lang=lang,
            meetings={"happened": {"rows": [], "cut": 0, "since": "2026-11-24", "named": [], "more": 0, **happened}})


def test_each_row_says_where_it_is_from():
    """A recording's row: "From the recording" (in the accent, as a flag) and that the minutes aren't out; the
    minutes': "From the minutes". The line in full, and the note under the heading."""
    page = render(rows=[meeting("2026-12-03", "License Commission", "recording"), meeting("2026-11-24", "City Council", "minutes")])
    assert '<h2 id="happened">What happened</h2>' in page and '<a href="/meetings/past/">All past meetings</a>' in page
    assert '<p class="small">Recorded meetings show up the next day. Minutes follow a few weeks later.</p>' in page
    recording, minutes = re.findall(r'<li class="meeting-item">.*?</li>', page, re.S)
    assert '<span class="meeting-meta"><span class="flag">From the recording</span> · Minutes not out yet</span>' in recording
    assert '<span class="meeting-meta">From the minutes</span>' in minutes
    assert '<p class="meeting-preview meeting-preview-full">What the License Commission did.</p>' in recording
    assert "also-met" not in page
    # Minutes posted but not yet summarized: the recording's row says they're posted; a file that turned out not to
    # be minutes, neither; a town that doesn't collect minutes says nothing of them.
    posted = render(rows=[meeting("2026-12-03", "License Commission", "recording", minutes_doc={"file": "m.pdf"})])
    assert "· Minutes posted</span>" in posted
    not_minutes = render(rows=[meeting("2026-12-03", "License Commission", "recording", minutes_doc={"file": "m.pdf"},
                                       minutes_summary={"is_minutes": False})])
    assert '<span class="flag">From the recording</span></span>' in not_minutes
    no_documents = render(documents=False, rows=[meeting("2026-12-03", "License Commission", "recording")])
    assert '<span class="flag">From the recording</span></span>' in no_documents and "Minutes" not in no_documents
    assert '<p class="small">Recorded meetings show up the next day.</p>' in no_documents
    # Past MAX_ROWS, a link to the rest.
    cut = render(rows=[meeting("2026-12-03", "License Commission", "recording")], cut=4)
    assert '<a href="/meetings/past/">4 more meetings from the last two weeks</a>' in cut


def test_the_also_met_line():
    """One sentence: the meetings named, linked, with their dates, and the rest counted; in Spanish too. A town
    without recordings says only that the minutes aren't out."""
    named = [meeting("2026-11-24", "City Council"), meeting("2026-12-02", "School Committee & Co"), meeting("2026-12-03", "Planning Board")]
    page = render(named=named, more=12)
    line = re.search(r'<p class="also-met">(.*?)</p>', page, re.S).group(1)
    assert line == ('Also met since Nov 24, with no recording found and no minutes yet: '
                    '<a href="/meetings/2026-11-24-city-council/">City Council</a> (Nov 24), '
                    '<a href="/meetings/2026-12-02-school-committee-&amp;-co/">School Committee &amp; Co</a> (Dec 2), '
                    '<a href="/meetings/2026-12-03-planning-board/">Planning Board</a> (Dec 3), and 12 more.')
    spanish = re.search(r'<p class="also-met">(.*?)</p>', render("es", named=named[:1]), re.S).group(1)
    assert spanish == ('También se reunió desde el 24 nov, sin grabación ni actas todavía: '
                       '<a href="/meetings/2026-11-24-city-council/">City Council</a> del 24 nov.')
    assert "También se reunieron desde el 24 nov" in render("es", named=named[:2])
    assert "Lo que pasó" in render("es", named=named[:1])
    no_recordings = render(recordings=False, named=named[:2])
    assert "Also met since Nov 24, with no minutes yet:" in no_recordings and " and " in no_recordings
    assert "Minutes come out after a board approves them" in no_recordings
    # A calendar-only town (no minutes, no recordings) has no section.
    assert render(recordings=False, documents=False, named=named).strip() == ""
    assert render().strip() == ""
