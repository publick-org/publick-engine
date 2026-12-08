"""A meeting's line in a list's row, in two lines on a phone (pipeline/row_line.py), and the short headline that gives
it, held to the document by the fact check (pipeline/factcheck.py)."""

import json
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from pipeline import build_site, digest, evaluate_short_headlines, factcheck, i18n, row_line, summarize, translate
from pipeline.row_line import ROW_CHARS

HEADLINE = ("Recommended accepting a $759,000 conservation restriction and a $425,000 state grant for Magnolia "
            "Reserve property.")
SHORT = "Recommended $759,000 conservation restriction for Magnolia Reserve"[:ROW_CHARS]


def meeting(source: str = "minutes", short: str | None = None, headline: str = HEADLINE, decided: list | None = None,
            **summary) -> dict:
    record = {"headline": headline, **({"short_headline": short} if short is not None else {}), **summary}
    field = {"minutes": "minutes_summary", "recording": "recording_summary", "agenda": "preview"}[source]
    return {"preview_line": headline, "preview_from": source, field: record,
            "decisions": {"decided": decided or [], "recommended": [], "procedural": []},
            "decisions_from": source if source != "agenda" else None}


def decision(text: str, outcome: str = "approved", title: str | None = None, main: bool | None = True):
    return build_site.Decision(text, outcome=outcome, title=title, main=main)


def test_the_short_headline_where_it_fits():
    short = "Recommended $759,000 for Magnolia Reserve conservation"
    assert row_line.line(meeting(short=short)) == (short, False, "short")
    assert row_line.line(meeting("agenda", short="Public hearing on the Housing Compass Plan"))[0] == \
        "Public hearing on the Housing Compass Plan"


def test_a_headline_that_fits_is_the_line_without_a_short_one():
    assert row_line.line(meeting(headline="Approved the FY27 budget.")) == ("Approved the FY27 budget.", False, "headline")


def test_a_headline_over_the_length_falls_back_to_the_decision_it_leads_with():
    """Over ROW_CHARS (a short headline the model didn't keep to it, or a summary's from before short headlines), the
    decision the headline leads with, as its outcome and title, where it fits."""
    long = "Recommended accepting a $759,000 conservation restriction for the Magnolia Reserve property"
    assert len(long) > ROW_CHARS
    decided = [decision("Approved the minutes", "approved", "Minutes", main=False),
               decision("Approved $759,000 ...", "approved", "$759,000 Magnolia Reserve conservation restriction")]
    assert row_line.line(meeting(short=long, decided=decided)) == (
        "Approved $759,000 Magnolia Reserve conservation restriction", False, "decision")
    assert row_line.line(meeting(decided=decided))[2] == "decision"
    # A committee's recommendation.
    m = meeting(short=long, headline="Recommended a three-year schedule to pay off the $5.1 million snow and ice "
                                     "deficit, and two grants.")
    m["decisions"]["recommended"] = [decision("x", "recommended", "$100 Elks donation", main=False),
                                     decision("x", "recommended", "FY2026 snow and ice deficit schedule")]
    assert row_line.line(m)[0] == "Recommended FY2026 snow and ice deficit schedule"
    # A title starting with a word, lowercased after the verb (digest.lowercase_start()).
    decided = [decision("Tabled the parcel sale", "tabled", "Parcel sale on Main Street")]
    assert row_line.line(meeting(headline="Tabled the sale of a parcel on Main Street to a developer for housing, and "
                                          "set a hearing.", decided=decided))[0] == "Tabled parcel sale on Main Street"


def test_a_decision_the_headline_isnt_about_isnt_its_line():
    """Worcester's Zoning Board of Appeals, 2026-11-30 (from its recording): its headline leads with Reservoir Point,
    and its first decision approved is another; with no decision the headline is about, the headline stays, whole,
    rather than a line about something else."""
    headline = "Reservoir Point, 249 homes at 195 Mill Street, approved with parking and other relief."
    decided = [decision("Approved the appeal ...", "approved", "Appeal of the 9 Longworth Road determination"),
               decision("Approved Reservoir Point ...", "approved", "Reservoir Point at 195 Mill Street")]
    assert row_line.line(meeting("recording", headline=headline, decided=decided))[0] == \
        "Approved Reservoir Point at 195 Mill Street"
    assert row_line.line(meeting("recording", headline=headline, decided=decided[:1])) == (headline, False, "headline")
    # One word in common isn't enough; nor is a decision marked routine.
    headline = "Approved the school budget of $98 million after a long public hearing on class sizes and staffing."
    assert row_line.line(meeting(headline=headline, decided=[decision("x", "approved", "Budget transfer to DPW")]))[2] \
        == "headline"
    routine = [decision("x", "approved", "School budget of $98 million", main=False)]
    assert row_line.line(meeting(headline=headline, decided=routine))[2] == "headline"
    assert row_line.line(meeting(headline=headline, decided=routine[:0] + [
        decision("x", "approved", "School budget of $98 million")]))[0] == "Approved school budget of $98 million"


def test_a_short_headline_over_the_length_is_shortened_without_a_decision_title():
    long = "Recommended accepting a $759,000 conservation restriction for the Magnolia Reserve property"
    text, english, kind = row_line.line(meeting(short=long))
    assert (text, kind) == ("Recommended accepting a $759,000 conservation restriction…", "short")
    assert len(text) <= ROW_CHARS and long.startswith(text[:-1])
    # A decision title that doesn't fit either, or one with an outcome that has no verb, isn't used.
    decided = [decision("x", "approved", "A title of many words that runs far past what a phone's row has room for")]
    assert row_line.line(meeting(short=long, decided=decided))[2] == "short"
    assert row_line.line(meeting(short=long, decided=[decision("x", "other", "Pier")]))[2] == "short"
    # Nor the decisions of another document than the line's (minutes' decisions, a recording's line).
    m = meeting("recording", short=long, decided=[decision("x", "approved", "Pier")])
    m["decisions_from"] = "minutes"
    assert row_line.line(m)[2] == "short"


def test_a_summary_made_before_short_headlines_keeps_its_headline():
    assert row_line.line(meeting("agenda")) == (HEADLINE, False, "headline")
    assert row_line.line(meeting(short="")) == (HEADLINE, False, "headline")
    assert row_line.line({"preview_line": None, "preview_from": None}) == (None, False, None)


def test_in_spanish():
    """A translated short headline is the line; the English one of a summary not translated yet is marked as English;
    a decision's title isn't made a line (its verb would be English)."""
    with i18n.use("es"):
        assert row_line.line(meeting(short="Recomendó $759,000 para la Reserva Magnolia")) == (
            "Recomendó $759,000 para la Reserva Magnolia", False, "short")
        assert row_line.line(meeting(short="Recommended $759,000 for Magnolia", english=True))[:2] == (
            "Recommended $759,000 for Magnolia", True)
        long = "x" * (ROW_CHARS + 1)
        assert row_line.line(meeting(short=long, decided=[decision("x", "approved", "Pier")]))[2] == "short"


def test_shortened():
    assert row_line.shortened("Approved the budget") == "Approved the budget"
    text = row_line.shortened("Approved " + "the budget, " * 10)
    assert len(text) <= ROW_CHARS and text.endswith(" the…")


def test_the_limit_is_asked_of_every_kind():
    """Each kind's prompt asks for a short headline of at most ROW_CHARS characters, and its schema requires one; each
    prompt's example keeps to it."""
    for kind, spec in summarize.KINDS.items():
        assert "short_headline" in spec["schema"]["required"], kind
        assert f"at most {ROW_CHARS} characters" in spec["prompt"], kind
        example = re.search(r'short_headline:.*?\(for example "([^"]+)"\)', spec["prompt"]).group(1)
        assert len(example) <= ROW_CHARS, example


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
    assert f"2 within {ROW_CHARS} characters" in evaluate_short_headlines.total_line(t)


def test_a_correction_reaches_the_short_headline():
    """A correction's words ([[meetings.corrections]] replaces) are replaced in the short headline too, so the row
    isn't left with what the headline was corrected from."""
    record = {"headline": "Recommended $795,000 for the Magnolia Reserve.", "short_headline": "Recommended $795,000 for "
              "Magnolia Reserve", "summary": ""}
    out, found = build_site.replace_words(record, "$795,000", "$759,000", "#corrections")
    assert found == 2
    assert out["short_headline"] == "Recommended $759,000 for Magnolia Reserve"
