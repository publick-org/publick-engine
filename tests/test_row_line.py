"""A meeting's line in a list's row, in two lines on a phone (pipeline/row_line.py), and the short headline that gives
it, held to the document by the fact check (pipeline/factcheck.py)."""

import html
import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from jinja2 import Environment, FileSystemLoader

from conftest import BUILT_AT
from pipeline.config import load_config
from pipeline import build_site, digest, evaluate_short_headlines, factcheck, i18n, row_line, summarize, translate
EN, ES = row_line.limit("en"), row_line.limit("es")

HEADLINE = ("Recommended accepting a $759,000 conservation restriction and a $425,000 state grant for Magnolia "
            "Reserve property.")
LONG = "Recommended accepting a $759,000 conservation restriction for the Magnolia Reserve property"


def meeting(source: str = "minutes", short: str | None = None, headline: str = HEADLINE, decided: list | None = None,
            **summary) -> dict:
    """A meeting whose list line is from its summary of source, with a short headline (short), or none where None, as a
    summary made before short headlines has."""
    record = {"headline": headline, **({"short_headline": short} if short is not None else {}), **summary}
    field = {"minutes": "minutes_summary", "recording": "recording_summary", "agenda": "preview"}[source]
    return {"preview_line": headline, "preview_from": source, field: record,
            "decisions": {"decided": decided or [], "recommended": [], "procedural": []},
            "decisions_from": source if source != "agenda" else None}


def decision(text: str, outcome: str = "approved", title: str | None = None, main: bool | None = True):
    return build_site.Decision(text, outcome=outcome, title=title, main=main)


def test_every_language_has_a_measured_limit():
    """A row's limit is measured for each language's narrowest row (row_line.ROW_CHARS): a new language needs one."""
    assert set(row_line.ROW_CHARS) == set(i18n.LANGUAGES)


def test_the_short_headline_where_it_fits():
    short = "Recommended $759,000 for Magnolia Reserve conservation"
    assert len(short) <= EN
    assert row_line.line(meeting(short=short)) == (short, False, "short")
    assert row_line.line(meeting("agenda", short="Public hearing on the Housing Compass Plan"))[0] == \
        "Public hearing on the Housing Compass Plan"


def test_a_summary_made_before_short_headlines_keeps_its_headline_whole():
    """Its row shows the headline as before short headlines, whatever its length (in full under "What happened")."""
    assert row_line.line(meeting("agenda")) == (HEADLINE, False, "whole")
    decided = [decision("x", "approved", "$759,000 Magnolia Reserve conservation restriction")]
    assert row_line.line(meeting(decided=decided)) == (HEADLINE, False, "whole")


def test_a_headline_that_fits_comes_before_a_decision_line():
    """Where the short headline is over the limit, or held back by the check, a headline within it is the line."""
    decided = [decision("Approved the FY27 budget, 5-0.", "approved", "FY27 budget of $98 million")]
    m = meeting(short="", headline="Approved the FY27 budget of $98 million.", decided=decided)
    assert row_line.line(m) == ("Approved the FY27 budget of $98 million.", False, "headline")
    assert row_line.line({"preview_line": None, "preview_from": None}) == (None, False, None)


def test_a_short_headline_over_the_length_falls_back_to_the_decision_it_leads_with():
    """Over the limit (the model didn't keep to it), the decision the headline leads with, as its outcome and title,
    where it fits."""
    assert len(LONG) > EN
    decided = [decision("Approved the minutes", "approved", "Minutes", main=False),
               decision("Approved $759,000 ...", "approved", "$759,000 Magnolia Reserve conservation")]
    assert row_line.line(meeting(short=LONG, decided=decided)) == (
        "Approved $759,000 Magnolia Reserve conservation", False, "decision")
    # The same where the check held the short headline back (shown() leaves it empty).
    assert row_line.line(meeting(short="", decided=decided))[2] == "decision"
    # A committee's recommendation.
    m = meeting(short=LONG, headline="Recommended a three-year schedule to pay off the $5.1 million snow and ice "
                                     "deficit, and two grants.")
    m["decisions"]["recommended"] = [decision("x", "recommended", "$100 Elks donation", main=False),
                                     decision("x", "recommended", "FY2026 snow and ice deficit schedule")]
    assert row_line.line(m)[0] == "Recommended FY2026 snow and ice deficit schedule"
    # A title starting with a word, lowercased after the verb (digest.lowercase_start()).
    decided = [decision("Tabled the parcel sale", "tabled", "Parcel sale on Main Street")]
    assert row_line.line(meeting(short=LONG, headline="Tabled the sale of a parcel on Main Street to a developer for "
                                 "housing, and set a hearing.", decided=decided))[0] == "Tabled parcel sale on Main Street"


def test_a_decision_the_headline_isnt_about_isnt_its_line():
    """Worcester's Zoning Board of Appeals, 2026-11-30 (from its recording): its headline leads with Reservoir Point,
    and its first decision approved is another; with no decision the headline is about, the short headline is
    shortened rather than a line about something else."""
    headline = "Reservoir Point, 249 homes at 195 Mill Street, approved with parking and other relief."
    decided = [decision("Approved the appeal ...", "approved", "Appeal of the 9 Longworth Road determination"),
               decision("Approved Reservoir Point ...", "approved", "Reservoir Point at 195 Mill Street")]
    assert row_line.line(meeting("recording", short=headline, headline=headline, decided=decided))[0] == \
        "Approved Reservoir Point at 195 Mill Street"
    assert row_line.line(meeting("recording", short=headline, headline=headline, decided=decided[:1]))[2] == "short"
    # One word in common isn't enough; nor is a decision marked routine.
    headline = "Approved the school budget of $98 million after a long public hearing on class sizes and staffing."
    one = [decision("x", "approved", "Budget transfer to DPW")]
    assert row_line.line(meeting(short=headline, headline=headline, decided=one))[2] == "short"
    routine = [decision("x", "approved", "School budget of $98 million", main=False)]
    assert row_line.line(meeting(short=headline, headline=headline, decided=routine))[2] == "short"
    main = [decision("x", "approved", "School budget of $98 million")]
    assert row_line.line(meeting(short=headline, headline=headline, decided=main))[0] == \
        "Approved school budget of $98 million"


def test_a_short_headline_over_the_length_is_shortened_without_a_decision_title():
    text, english, kind = row_line.line(meeting(short=LONG))
    assert (text, kind) == ("Recommended accepting a $759,000 conservation…", "short")
    assert len(text) <= EN and LONG.startswith(text[:-1])
    # A decision title that doesn't fit either, or one with an outcome that has no verb, isn't used.
    decided = [decision("x", "approved", "Magnolia Reserve conservation restriction of $759,000 and a state grant")]
    assert row_line.line(meeting(short=LONG, decided=decided))[2] == "short"
    assert row_line.line(meeting(short=LONG, decided=[decision("x", "other", "Magnolia Reserve, $759,000")]))[2] == "short"
    # Nor the decisions of another document than the line's (minutes' decisions, a recording's line).
    m = meeting("recording", short=LONG, decided=[decision("x", "approved", "Magnolia Reserve, $759,000")])
    m["decisions_from"] = "minutes"
    assert row_line.line(m)[2] == "short"
    # A short headline the check held back, with no decision to fall back to: the headline, shortened.
    assert row_line.line(meeting(short=""))[0] == row_line.shortened(HEADLINE, EN)


def test_in_spanish():
    """Spanish rows hold fewer characters (row_line.ROW_CHARS): a translated short headline within them is the line;
    over them, the decision it leads with, in Spanish, or else the short headline shortened; the English one of a
    summary not translated yet is marked as English, and has no decision line (its decisions aren't in Spanish)."""
    with i18n.use("es"):
        short = "Recomendó $759,000 para la Reserva Magnolia"
        assert row_line.line(meeting(short=short)) == (short, False, "short")
        assert row_line.line(meeting(short="Recommended $759,000 for Magnolia", english=True))[:2] == (
            "Recommended $759,000 for Magnolia", True)
        long = "Recomendó aceptar una restricción de conservación de $759,000 para la Reserva Magnolia"
        headline = ("Recomendó aceptar una restricción de conservación de $759,000 para Magnolia Reserve y una "
                    "subvención estatal de $425,000.")
        decided = [decision("x", "recommended", "Restricción de $759,000, Magnolia Reserve")]
        assert row_line.line(meeting(short=long, headline=headline, decided=decided)) == (
            "Recomendó restricción de $759,000, Magnolia Reserve", False, "decision")
        # Spanish words of no substance ("para", "calle") don't match a decision: only names and numbers do.
        other = "Aprobó $50,000 para la reparación del puente de la calle Pleasant, tras una larga audiencia pública."
        filler = [decision("x", "approved", "Contrato para la limpieza de la calle Main")]
        assert row_line.line(meeting(short=other, headline=other, decided=filler))[2] == "short"
        text, _english, kind = row_line.line(meeting(short=long, headline=headline))
        assert kind == "short" and len(text) <= ES
        assert row_line.line(meeting(short=long, headline=headline, decided=decided, english=True))[2] == "short"


def test_shortened():
    assert row_line.shortened("Approved the budget", EN) == "Approved the budget"
    text = row_line.shortened("Approved " + "the budget, " * 10, EN)
    assert len(text) <= EN and text.endswith("…")


def test_the_limit_is_asked_of_every_kind_and_of_the_translation():
    """Each kind's prompt asks for a short headline within the English limit, and its schema requires one; each
    prompt's example keeps to it. A translation of a summary with one asks for the language's limit."""
    for kind, spec in summarize.KINDS.items():
        assert "short_headline" in spec["schema"]["required"], kind
        assert f"at most {EN} characters" in spec["prompt"], kind
        example = re.search(r'short_headline:.*?\(for example "([^"]+)"\)', spec["prompt"]).group(1)
        assert len(example) <= EN, example
    config = {"town": {"name": "Gloucester"}}
    meeting_ = {"title": "City Council", "date": "2026-12-08", "body": "City Council"}
    record = {"headline": "h", "summary": "s", "decisions": ["d"], "short_headline": "Short"}
    params = translate.translation_params(config, "es", "minutes", record, meeting_, names={})
    assert f"at most {ES} characters" in params["messages"][0]["content"]
    older = {k: v for k, v in record.items() if k != "short_headline"}
    assert "characters" not in translate.translation_params(config, "es", "minutes", older, meeting_,
                                                            names={})["messages"][0]["content"]


MINUTES = """BUDGET & FINANCE STANDING COMMITTEE
1. Snow & Ice Amortization Schedule. The Committee voted, 3 in favor, 0 opposed, to recommend that the City
Council approve the FY2026 Snow and Ice Deficit Amortization Schedule.
2. The Committee voted, 3 in favor, 0 opposed, to recommend that the City Council accept the Conservation
Restriction for the Magnolia Reserve Property: raise and appropriate the sum of $759,000.
3. A motion to approve the sale of 12 Pier Road failed, 1 in favor, 2 opposed.
"""


def checked(short: str, kind: str = "minutes") -> dict:
    record = {"kind": kind, "headline": "Recommended the snow and ice schedule.", "short_headline": short,
              "summary": "", "decisions": ["Recommended the snow and ice schedule, 3-0.", "Sale of 12 Pier Road failed."],
              "decision_evidence": [{"outcome": "recommended", "quote": "recommend that the City Council approve the "
                                     "FY2026 Snow and Ice Deficit Amortization Schedule"},
                                    {"outcome": "denied", "quote": "A motion to approve the sale of 12 Pier Road failed"}]}
    record["fact_check"] = factcheck.check(record, kind, [MINUTES])
    return record


def test_the_fact_check_holds_the_short_headline_to_the_document():
    """A short headline with a number the document doesn't have isn't shown, wherever the summary was checked, and it
    never fails the summary: the row has another line."""
    record = checked("Recommended $795,000 for Magnolia Reserve")
    assert [p["kind"] for p in record["fact_check"]["problems"] if p["field"] == "short_headline"] == ["number"]
    assert record["fact_check"]["result"] == "ok"
    assert factcheck.shown(record, record, "minutes", "en")["short_headline"] == ""
    ok = checked("Recommended $759,000 for Magnolia Reserve")
    assert [p for p in ok["fact_check"]["problems"] if p["field"] == "short_headline"] == []
    assert factcheck.shown(ok, ok, "minutes", "en")["short_headline"] == "Recommended $759,000 for Magnolia Reserve"


def test_a_short_headline_that_says_yes_where_the_motion_failed_isnt_shown():
    record = checked("Approved sale of 12 Pier Road")
    assert ("short_headline", "outcome") in [(p["field"], p["kind"]) for p in record["fact_check"]["problems"]]
    assert record["fact_check"]["result"] == "ok"
    assert factcheck.shown(record, record, "minutes", "en")["short_headline"] == ""


def test_the_short_headline_is_translated_where_a_summary_has_one():
    record = {"headline": "h", "summary": "s", "decisions": ["d"], "short_headline": "Short"}
    assert "short_headline" in translate.fields("minutes", record)
    assert translate.english(record, "minutes")["short_headline"] == "Short"
    # A summary made before short headlines is translated as it was: its translation stays made from it.
    older = {k: v for k, v in record.items() if k != "short_headline"}
    assert "short_headline" not in translate.fields("minutes", older)
    assert translate.source_hash(older, "minutes") == translate.source_hash({**older, "short_headline": ""}, "minutes")


def test_the_digest_doesnt_repeat_a_decision_as_its_line():
    """A row line made from a decision isn't the digest's line for "What was decided" (the decision is a row there):
    the headline is; a short headline that reports a decision is."""
    assert digest.decided_line({"row_line": "Approved pier repairs", "row_from": "decision",
                                "preview_line": "Approved pier repairs, and more."}) == "Approved pier repairs, and more."
    assert digest.decided_line({"row_line": "Approved pier repairs", "row_from": "short",
                                "preview_line": "Approved pier repairs, and more."}) == "Approved pier repairs"


def test_rows_show_the_row_line():
    """The home page's rows and the meetings lists' show the row's line, and the meeting page keeps the headline."""
    e = Environment(loader=FileSystemLoader(str(build_site.ENGINE_DIR / "site" / "templates")), extensions=["jinja2.ext.i18n"])
    e.install_null_translations(newstyle=True)
    m = {"date": "2026-12-01", "start_time": None, "url": "/m/", "body": "Budget & Finance", "title": "Budget & Finance",
         "preview_line": HEADLINE, "row_line": "Recommended $759,000 for Magnolia Reserve", "preview_checked": "pdf",
         "minutes_doc": None, "remote_url": None, "special": False, "status": "scheduled", "agenda": None,
         "minutes_gap": None}
    e.globals.update(meeting_flags=lambda m: "", today="2026-12-08")
    html = e.from_string('{% from "macros.html" import meeting_item %}{{ meeting_item(m) }}').render(m=m)
    assert "Recommended $759,000 for Magnolia Reserve" in html and "state grant" not in html


def test_the_sets_main_matters_find_a_headline_that_leads_with_them():
    """Each main matter written down by hand in the evaluation sets is a pattern that compiles, with a reason."""
    sets = Path(__file__).parent.parent / "evals"
    found = 0
    for name, key in (("minutes.json", "documents"), ("recordings.json", "meetings"), ("agendas.json", "documents")):
        for doc in json.loads((sets / name).read_text(encoding="utf-8"))[key]:
            if "short_headline" in doc:
                re.compile(doc["short_headline"]["match"])
                assert doc["short_headline"]["why"]
                found += 1
    assert found >= 5
    graded = evaluate_short_headlines.grade(checked("Recommended $759,000 for Magnolia Reserve"),
                                            {"short_headline": {"match": "magnolia", "why": "w"}})
    assert graded == {"text": "Recommended $759,000 for Magnolia Reserve", "length": 41, "fits": True, "held_back": [],
                      "leads": True}
    dropped = evaluate_short_headlines.grade(checked("Recommended snow and ice schedule"),
                                             {"short_headline": {"match": "magnolia", "why": "w"}})
    assert dropped["leads"] is False
    assert "drops the main matter" in evaluate_short_headlines.document_line(dropped)
    over = evaluate_short_headlines.grade({"short_headline": "x " * 40})
    assert over["fits"] is False and over["leads"] is None
    t = evaluate_short_headlines.totals([{"short_headline": g} for g in (graded, dropped, over)])
    assert (t["graded"], t["fit"], t["main_written"], t["main_led"]) == (3, 2, 2, 1)
    assert f"2 within {EN} characters" in evaluate_short_headlines.total_line(t)


def test_a_correction_reaches_the_short_headline():
    """A correction's words ([[meetings.corrections]] replaces) are replaced in the short headline too, so the row
    isn't left with what the headline was corrected from."""
    record = {"headline": "Recommended $795,000 for the Magnolia Reserve.", "short_headline": "Recommended $795,000 for "
              "Magnolia Reserve", "summary": ""}
    out, found = build_site.replace_words(record, "$795,000", "$759,000", "#corrections")
    assert found == 2
    assert out["short_headline"] == "Recommended $759,000 for Magnolia Reserve"


@pytest.fixture(scope="module")
def with_short_headlines(data_dir):
    """The fixture town with a short headline in every summary over the limit (its headline twice), as a model that
    didn't keep to it would give, so every row's line is made by the fallbacks; built in Spanish too, with each summary
    translated (a stand-in for translate.shown(): the fixture has no saved translations) the same way."""
    base = Path(tempfile.mkdtemp(prefix="publick-rows-"))
    shutil.copytree(data_dir, base / "data")
    for path in sorted((base / "data" / "summaries").glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("headline"):
            record["short_headline"] = f"{record['headline']} {record['headline']}"
            path.write_text(json.dumps(record), encoding="utf-8")

    def translated(data_dir, lang, sha256, record, kind, terms=()):
        spanish = lambda t: f"En español, {t}" if t else t  # noqa: E731
        return {f: [spanish(t) for t in v] if isinstance(v := record.get(f), list) else spanish(v)
                for f in translate.fields(kind, record)}

    config = load_config("gloucester")
    config["site"]["languages"] = ["en", "es"]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: config)
        mp.setattr(translate, "shown", translated)
        build_site.build("gloucester", base / "site", data_dir=base / "data", now=BUILT_AT)
    return base / "site"


ROW = re.compile(r'<p class="(meeting-preview[^"]*)">(.*?)</p>', re.S)


@pytest.mark.parametrize("lang, pages", [("en", ("index.html", "meetings/index.html")),
                                         ("es", ("es/index.html", "es/meetings/index.html"))])
def test_no_built_row_runs_past_its_limit(with_short_headlines, lang, pages):
    """Every row's line on the built home page and meetings page is within its language's limit, with the clamp kept
    (.meeting-preview) as a net for anything missed; none is shown in full, since every summary has a short
    headline."""
    rows = [(cls, html.unescape(re.sub(r"<[^>]+>", "", text)).strip())
            for page in pages for cls, text in ROW.findall((with_short_headlines / page).read_text(encoding="utf-8"))]
    assert len(rows) >= 5
    if lang == "es":
        # Translated rows, not only English ones marked as English, are checked.
        page = (with_short_headlines / pages[0]).read_text(encoding="utf-8")
        assert [text for _cls, text in ROW.findall(page) if text.startswith("En español")]
    over = [text for cls, text in rows if len(text) > row_line.limit(lang)]
    assert not over, over
    assert all(cls == "meeting-preview" for cls, _text in rows), rows


def test_a_translation_from_before_its_short_headline_has_its_row_made_from_its_headline(monkeypatch, tmp_path):
    """A translation still shown from before its English had a short headline has none: its row is made from its own
    headline (within the limit, or shortened), never the English short headline, nor its headline whole."""
    record = {"headline": "Approved the budget.", "short_headline": "Approved the budget", "summary": "s",
              "decisions": ["d"]}
    monkeypatch.setattr(translate, "shown", lambda *a, **k: {"headline": "Aprobó el presupuesto.", "summary": "r",
                                                             "decisions": ["d"]})
    with i18n.use("es"):
        shown = build_site.in_language(tmp_path, record, "minutes", {"sha256": "x"})
        assert shown["short_headline"] == "" and shown["headline"] == "Aprobó el presupuesto."
        m = {"preview_line": shown["headline"], "preview_from": "minutes", "minutes_summary": shown, "decisions": {},
             "decisions_from": "minutes"}
        assert row_line.line(m) == ("Aprobó el presupuesto.", False, "headline")
