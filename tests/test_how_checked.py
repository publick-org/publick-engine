"""How each summary was checked against its document (factcheck.how_checked), and where that's said: in its
credit on its meeting's page, in the digest, the feed, and the open data export; a list of meetings warns of a
summary not checked."""

import json
import re
import xml.etree.ElementTree as ET

import pytest
from jinja2 import Environment, FileSystemLoader

from pipeline import build_site, factcheck, i18n


def fc(source, result="ok"):
    return {"version": factcheck.VERSION, "source": source, "result": result, "problems": []}


AGENDA = {"kind": "agenda", "prompt_version": 5, "headline": "H", "summary": "S", "items": ["Item"]}
MINUTES = {"kind": "minutes", "prompt_version": 4, "headline": "H", "summary": "S", "decisions": ["Approved X."],
           "decision_evidence": [{"outcome": "approved", "quote": "Approved X"}]}
# Minutes summarized before the prompt asked for each decision's quote and outcome.
MINUTES_V2 = {"kind": "minutes", "prompt_version": 2, "headline": "H", "summary": "S", "decisions": ["Approved X."]}

STATES = [
    # The city's own PDF text, in full: checked, whatever the check found (what failed isn't shown).
    ({**AGENDA, "fact_check": fc("pdf")}, "agenda", "pdf"),
    ({**AGENDA, "fact_check": fc("pdf", "failed")}, "agenda", "pdf"),
    ({**MINUTES, "fact_check": fc("pdf")}, "minutes", "pdf"),
    # Scanned pages in a typed document: only the pages with text.
    ({**MINUTES, "fact_check": fc("partial", "weak")}, "minutes", "partial"),
    # A scan, checked against the model's transcription: "weak" hides nothing, and it says so.
    ({**AGENDA, "fact_check": fc("ai")}, "agenda", "ai"),
    ({**MINUTES, "fact_check": fc("ai", "weak")}, "minutes", "ai"),
    # Nothing to check against, no check saved, or minutes with no quote or outcome to anchor.
    ({**AGENDA, "fact_check": fc("none", "unchecked")}, "agenda", "none"),
    (AGENDA, "agenda", "none"),
    ({**MINUTES_V2, "fact_check": fc("pdf")}, "minutes", "none"),
    ({**MINUTES_V2, "fact_check": fc("ai")}, "minutes", "none"),
    ({**MINUTES_V2, "decisions": [], "fact_check": fc("pdf")}, "minutes", "none"),
]


@pytest.mark.parametrize("record, kind, how", STATES)
def test_how_checked(record, kind, how):
    assert factcheck.how_checked(record, kind) == how
    # Its kind, when not given, is the record's.
    assert factcheck.how_checked(record) == how


def test_how_checked_minutes_from_version_3():
    """Minutes from the prompt version with quotes on are checked as their source says, even with no
    decision to quote (split_decisions() then saves no decision_evidence)."""
    record = {"kind": "minutes", "prompt_version": factcheck.ANCHORED_SINCE, "headline": "H", "summary": "S",
              "decisions": [], "fact_check": fc("pdf")}
    assert factcheck.how_checked(record, "minutes") == "pdf"
    assert factcheck.how_checked(None, "minutes") is None
    assert factcheck.how_checked({}, "agenda") is None
    # A document filed as minutes that isn't any: no summary is shown, so nothing is said of its check.
    assert factcheck.how_checked({**MINUTES, "is_minutes": False}, "minutes") is None


def env() -> Environment:
    e = Environment(loader=FileSystemLoader(str(build_site.SITE_DIR / "templates")), autoescape=True,
                    trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.i18n"])
    e.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True, pgettext=i18n.pgettext, npgettext=i18n.npgettext)
    e.policies["ext.i18n.trimmed"] = True
    e.filters.update(date=build_site.format_date, time=build_site.format_time, timestamp=build_site.format_timestamp)
    e.globals["how_checked"] = factcheck.how_checked
    return e


def text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html)).strip()


LINES = {
    "pdf": "Checked against the city's PDF.",
    "partial": "Partly checked against the city's PDF.",
    "ai": "Checked against a transcription of the scan.",
    "none": "Not checked.",
}


@pytest.mark.parametrize("record, kind, how", STATES)
def test_credit_on_the_meeting_page(record, kind, how):
    """The summary's credit says how it was checked, in words, and links how summaries are checked; a summary not
    checked says so first."""
    html = env().from_string('{% from "macros.html" import ai_credit %}{{ ai_credit(kind, "https://city.example/a.pdf", '
                             '"/report", record=r) }}').render(r=record, kind=kind)
    credit = re.search(r'<div class="credit" data-checked="(\w+)">\s*<p>(.*?)</p>', html, re.S)
    assert credit and credit.group(1) == how
    said = text(credit.group(2))
    assert LINES[how] in said and said.count("Summary written by AI") == 1
    assert said.startswith("Not checked.") == (how == "none")
    assert '<a href="/about/#checks">How summaries are checked</a>' in credit.group(2)
    assert 'href="/report"' in html
    # The credit names AI once; the About page says the rest.
    assert said.count("AI") == 1 and "Check the original" not in said
    if how == "none" and record.get("prompt_version") == 2 and record.get("fact_check"):
        assert "older than the check that matches each decision to the minutes' own words" in said
    elif how == "none":
        assert "hasn't been compared with the city's document" in said


def test_no_check_said_without_a_summary():
    html = env().from_string('{% from "macros.html" import ai_credit %}{{ ai_credit("agenda", "/a.pdf", "/report") }}').render()
    assert "data-checked" not in html and "Checked" not in html and "Not checked" not in html


@pytest.mark.parametrize("how, label", [
    ("pdf", None),
    ("partial", None),
    ("ai", None),
    ("none", "Summary not checked"),
    (None, None),
])
def test_label_in_lists(how, label):
    """A meeting's line in a list (the home page, a board's page) has no label of its own, the footer saying once
    that summaries are AI's, except a warning when it wasn't checked; the meeting's page says how it was."""
    e = env()
    e.globals["today"] = "2026-10-14"
    m = {"date": "2026-10-07", "start_time": None, "url": "/meetings/x/", "body": "Planning Board", "title": "Planning Board",
         "preview_line": "Approved a permit.", "preview_checked": how, "minutes_doc": None, "agenda": {"file": "a.pdf"},
         "status": "scheduled", "remote_url": None, "special": False, "listed": True}
    html = e.from_string('{% from "macros.html" import meeting_item %}{{ meeting_item(m) }}').render(m=m)
    meta = text(re.search(r'<span class="meeting-meta">(.*?)</span>', html, re.S).group(1))
    assert "AI" not in meta
    assert (meta.split(" · ")[0] == label) if label else ("not checked" not in meta)


@pytest.mark.parametrize("how", ["pdf", "partial", "ai", "none"])
def test_in_spanish(how):
    """Each state has its Spanish, on the meeting page and in the digest's lists."""
    record = next(r for r, kind, h in STATES if h == how and kind == "minutes")
    e = env()
    with i18n.use("es"):
        credit = e.from_string('{% from "macros.html" import ai_credit %}{{ ai_credit("minutes", "/a.pdf", "/report", record=r) }}').render(r=record)
        label = e.from_string('{% from "macros.html" import unchecked_note %}{{ unchecked_note(how) }}').render(how=how)
        short = build_site.checked_short(how)
    assert {"pdf": "Verificado con el PDF de la ciudad.", "partial": "Verificado en parte con el PDF de la ciudad.",
            "ai": "Verificado con una transcripción del escaneo.", "none": "Sin verificar."}[how] in text(credit)
    assert "Cómo se verifican los resúmenes" in credit
    words = {"pdf": "verificado con el PDF de la ciudad", "partial": "verificado en parte con el PDF de la ciudad",
             "ai": "verificado con una transcripción del escaneo", "none": "sin verificar"}[how]
    assert label == ("Resumen sin verificar" if how == "none" else "")
    assert short == words[0].upper() + words[1:]


def test_preview_source():
    """The summary a meeting's list line comes from, whose check is said beside it."""
    minutes, agenda = {"headline": "M"}, {"headline": "A"}
    assert build_site.preview_source({"minutes_summary": minutes, "preview": agenda}) == (minutes, "minutes")
    assert build_site.preview_source({"minutes_summary": {"is_minutes": False, "headline": "X"}, "preview": agenda}) == (agenda, "agenda")
    assert build_site.preview_source({"minutes_summary": {"headline": "", "decisions": []}, "preview": agenda}) == (agenda, "agenda")
    assert build_site.preview_source({"preview": {"items": ["X"]}}) == ({"items": ["X"]}, "agenda")
    assert build_site.preview_source({}) == (None, None)


def test_built_site(site_dir):
    """In the fixture town's build: each summary's credit says how it was checked, as the export does, and
    the feed and the digest say so too."""
    export = json.loads((site_dir / "data" / "meetings.json").read_text())
    states = {}
    for row in export["meetings"]:
        page = None
        for kind in ("agenda", "minutes"):
            summary = (row[kind] or {}).get("summary")
            if not summary:
                continue
            assert summary["checked"] in factcheck.HOW_CHECKED
            states[summary["checked"]] = states.get(summary["checked"], 0) + 1
            page = page or (site_dir / row["url"].split("/", 3)[3] / "index.html").read_text()
            assert re.search(rf'data-checked="[^"]*\b{summary["checked"]}\b', page)
        if page:
            # The page's summaries are credited in one sentence, under "About this page", which says how they were checked.
            assert page.count('<p class="credit-line" data-checked="') == 1
    assert states
    feed = ET.parse(site_dir / "feed.xml").getroot()
    said = [d.text for d in feed.iter("description") if d.text and "(AI summary of the" in d.text]
    assert said and all(re.search(r"\(AI summary of the [^)]*\) (Checked against the city's PDF|Partly checked against the city's PDF|"
                                  r"Checked against a transcription of the scan|Checked against the recording's transcript|"
                                  r"Not checked)\.$", d) for d in said)
    issues = sorted((site_dir / "digest").glob("20*/index.html"))
    # The digest says how a meeting's decisions were checked only where they weren't in full.
    for page in (p.read_text() for p in issues):
        assert set(re.findall(r'class="small checked" data-checked="(\w+)"', page)) <= {"partial", "none"}


def credit(*sources, english_url=None) -> str:
    """The one sentence under a meeting's "About this page" crediting its summaries (about_meeting.html), as text."""
    html = env().from_string('{% from "about_meeting.html" import summary_credit %}{{ summary_credit(s, e) }}').render(
        s=list(sources), e=english_url)
    return text(html)


MIN = {"doc": "minutes", "url": "/m.pdf", "how": "pdf"}
AGE = {"doc": "agenda", "url": "/a.pdf", "how": "ai"}
REC = {"doc": "recording", "url": "/r", "how": "recording"}


def test_one_sentence_for_every_source():
    """Whatever sources a meeting's summaries had, they're credited in one sentence that names each, says how far
    they were checked against them, and links how summaries are checked."""
    assert credit(MIN, {**AGE, "how": "pdf"}) == ("Summary written by AI from the city's minutes and agenda, and checked against them. "
                                "How summaries are checked")
    assert credit(AGE).startswith("Summary written by AI from the city's agenda, and checked against it.")
    assert credit(MIN, REC).startswith("Summary written by AI from the city's minutes and a machine transcript of the "
                                       "meeting's recording, which can mishear words and names, and checked against them.")
    assert credit({**MIN, "how": "partial"}, AGE).startswith(
        "Summary written by AI from the city's minutes and agenda, and partly checked against them.")
    # Checked against some of them: which.
    assert credit(MIN, {**AGE, "how": "none"}).startswith(
        "Summary written by AI from the city's minutes and agenda, and checked against the minutes only.")
    # Against none: it says so first.
    assert credit({**AGE, "how": "none"}, {**MIN, "how": None}).startswith(
        "Not checked. Summary written by AI from the city's agenda and minutes.")
    # A school district's documents are its own, not the city's.
    assert credit({**MIN, "by": "Beverly Public Schools"}).startswith(
        "Summary written by AI from the minutes posted by Beverly Public Schools, and checked against it.")
    assert "Translated automatically from the English summary." in credit(MIN, english_url="/meetings/x/")
    # A scan checked against its transcription says so; minutes older than the anchored check say why they aren't.
    assert "A scanned document is checked against a transcription of the scan." in credit(MIN, AGE)
    assert "transcription" not in credit(MIN)
    older = credit({**MIN, "how": "none", "older": True}, AGE)
    assert "checked against the agenda only." in older and "older than the check" in older
    # Any number of sources is named.
    four = credit(MIN, {**MIN, "by": "A Schools"}, {**MIN, "by": "B Schools"}, REC)
    assert "A Schools" in four and "B Schools" in four and "recording" in four
    html = env().from_string('{% from "about_meeting.html" import summary_credit %}{{ summary_credit(s) }}').render(s=[MIN, AGE])
    assert '<a href="/m.pdf">minutes</a> and <a href="/a.pdf">agenda</a>' in html and 'data-checked="pdf ai"' in html


def held(**fields) -> str:
    """A past meeting as the Past meetings page and a board's page list it (held.html)."""
    e = env()
    e.globals.update(main_and_routine=build_site.main_and_routine, today="2026-10-14")
    m = {"date": "2026-10-07", "start_time": None, "url": "/meetings/x/", "body": "Planning Board", "title": "Planning Board",
         "preview_line": "Site plan for 12 Main St.", "preview_from": "agenda", "preview_checked": "pdf", "minutes_doc": None,
         "agenda": {"file": "a.pdf"}, "status": "scheduled", "special": False, "listed": True, "recordings": [],
         "decisions": {"decided": [], "recommended": [], "procedural": []}, "decisions_from": None,
         "minutes_gap": None, **fields}
    show_body, decisions = m.pop("show_body", True), m.pop("show_decisions", True)
    return e.from_string('{% from "held.html" import held_meeting %}{{ held_meeting(m, show_body, decisions) }}').render(
        m=m, show_body=show_body, decisions=decisions, gloss=None, meeting_links={"governing_body": "City Council"})


def detail(html: str) -> str:
    return text(re.search(r'<p class="item-detail">(.*?)</p>', html, re.S).group(1))


def test_a_past_meetings_line_says_what_its_from():
    """A line from the agenda says so, with minutes posted but not summarized too, so it isn't read as what
    happened; where the minutes are waited for, it says they haven't come."""
    assert detail(held()) == "Wednesday, October 7, 2026 · From the agenda"
    minutes = detail(held(minutes_doc={"source_url": "https://city.example/m.pdf"}))
    assert minutes == "Wednesday, October 7, 2026 · Minutes posted · From the agenda"
    waiting = detail(held(minutes_gap={"reason": "not_posted"}))
    assert waiting.endswith("From the agenda · Minutes not posted yet")
    # With no summary at all, what was posted.
    assert detail(held(preview_line=None, preview_from=None)) == "Wednesday, October 7, 2026 · Agenda posted"


def test_a_boards_past_meeting_keeps_its_title_and_folds_to_a_line():
    """On a board's page the meeting is its day, with its listing's title where it says more and whether it was
    special; an older one, folded, is its line alone, without its decisions."""
    html = held(show_body=False, title="Planning Board Public Hearing", special=True)
    assert "<h3><a href=\"/meetings/x/\">Wednesday, October 7, 2026</a></h3>" in html
    assert detail(html) == "Planning Board Public Hearing · Special meeting · From the agenda"
    decided = {"decided": [{"text": "Approved the site plan.", "main": False}], "recommended": [], "procedural": []}
    folded = held(show_body=False, show_decisions=False, decisions=decided, decisions_from="minutes",
                  preview_from="minutes", minutes_doc={"source_url": "/m.pdf"}, minutes_summary={})
    assert 'class="decision-rows"' not in folded and "Site plan for 12 Main St." in folded
