"""Corrections of a meeting's summaries ([[meetings.corrections]] with replaces, remove_decision, or add_decision):
shown on its page with the reason and the evidence, carried to every list of its decisions, and taken down, with a
warning the network's daily alert lists, once the summary no longer has what they correct or is one they weren't
checked against. What a correction fixes isn't kept off the site by the fact check."""

import json
from pathlib import Path

import pytest

from pipeline import build_site, factcheck, i18n, network
from pipeline.build_site import Decision

URL = "/meetings/2026-11-04-city-council/"


def meeting(**fields):
    return {"id": "m1", "date": "2026-11-04", "body": "City Council", "body_en": "City Council", "url": URL,
            "status": "scheduled", "listings": [], **fields}


def recording(**fields):
    return {"kind": "recording", "generated_at": "2026-11-05T13:01:48-05:00",
            "headline": "Approved bonds for the Frost and Wetherbee school roofs.",
            "summary": "Members approved a $7,881,647 bond for the Frost roof.",
            "decisions": ["Approved $7,881,647 bond for the Frost Elementary School roof replacement.",
                          "Failed: an amendment to keep the 15% affordable housing requirement.",
                          "Approved $40,316.80 payment of a prior year invoice, 7-0."],
            "decision_titles": ["$7,881,647 bond for Frost Elementary School roof", "15% affordable housing amendment",
                                "Prior year invoice"],
            "discussion": ["Frost roof: Members asked about the $7,881,647 bond."], **fields}


def shown(record: dict) -> dict:
    """A summary as load_meetings() has it by then: its decisions as Decisions, each with its title."""
    return {**record, "decisions": [Decision(d, 3, "quote", "approved", title, True, "schools")
                                    for d, title in zip(record["decisions"], record["decision_titles"], strict=True)]}


def corrected(corrections, m=None, raw=None, english=None, in_language=None):
    """Apply corrections to a meeting summarized from its recording only; returns the meeting, the English
    summary, and the problems."""
    m = m or meeting()
    raw = raw or recording()
    english = english or {"preview": None, "minutes_summary": None, "recording_summary": raw}
    m.update(preview=None, minutes_summary=None, recording_summary=shown(in_language or raw))
    with i18n.use("en"):
        problems = build_site.correct_summaries(m, corrections, {"recording": raw}, english)
    return m, english, problems


def correction(**fields):
    return {"board": "City Council", "date": "2026-11-04", "checked": "2026-11-09", "note": "The agenda says otherwise.",
            "evidence": "https://example.org/agenda.pdf", **fields}


def test_words_replaced_everywhere_in_the_summary_are_marked_and_said():
    m, english, problems = corrected([correction(replaces="$7,881,647", **{"with": "$7,861,647"})])
    assert problems == []
    rs = m["recording_summary"]
    assert rs["decisions"][0] == "Approved $7,861,647 bond for the Frost Elementary School roof replacement."
    # The decision keeps its page, quote, outcome, and labels, its title corrected too, and links to the correction.
    d = rs["decisions"][0]
    assert (d.page, d.outcome, d.main, d.topic, d.title) == (3, "approved", True, "schools",
                                                             "$7,861,647 bond for Frost Elementary School roof")
    assert d.corrected == URL + "#corrections" and rs["decisions"][1].corrected is None
    assert "$7,861,647" in rs["summary"] and "$7,861,647" in rs["discussion"][0]
    assert english["recording_summary"]["decisions"][0].startswith("Approved $7,861,647")
    assert m["summary_corrections"] == [{"note": "The agenda says otherwise.", "evidence": "https://example.org/agenda.pdf",
                                         "checked": "2026-11-09", "replaced": "$7,881,647", "replaced_with": "$7,861,647"}]


def test_words_are_replaced_in_a_translation_that_has_them():
    spanish = recording(decisions=["Se aprobó un bono de $7,881,647 para el techo de la Frost Elementary School.",
                                   "Fracasó una enmienda.", "Se aprobó el pago de $40,316.80, 7-0."])
    m, _, problems = corrected([correction(replaces="$7,881,647", **{"with": "$7,861,647"})], in_language=spanish)
    assert problems == [] and m["recording_summary"]["decisions"][0].startswith("Se aprobó un bono de $7,861,647")


def test_a_decision_taken_off_and_one_added():
    m, english, problems = corrected([
        correction(remove_decision="affordable housing requirement"),
        correction(add_decision="Approved a $10,149,973 bond for an airport administration building.",
                   add_decision_shown="Se aprobó un bono de $10,149,973 para el aeropuerto."),
    ])
    assert problems == []
    en = english["recording_summary"]
    assert len(en["decisions"]) == 3 and "affordable" not in " ".join(en["decisions"])
    # The lists beside the decisions follow them.
    assert en["decision_titles"] == ["$7,881,647 bond for Frost Elementary School roof", "Prior year invoice", None]
    added = m["recording_summary"]["decisions"][-1]
    # Shown in the page's language, its outcome read from its English.
    assert added == "Se aprobó un bono de $10,149,973 para el aeropuerto." and added.outcome == "approved"
    assert added.corrected == URL + "#corrections" and added.page is None
    assert [c.get("removed") or c.get("added") for c in m["summary_corrections"]] == [
        "Failed: an amendment to keep the 15% affordable housing requirement.",
        "Se aprobó un bono de $10,149,973 para el aeropuerto."]


def test_the_decisions_lists_are_corrected(config, data_dir):
    """The meeting's decisions, as the decisions page, decisions.csv, and the digest read them."""
    with i18n.use("en"):
        all_meetings = build_site.load_meetings(data_dir, build_site.date(2026, 10, 1), config["summaries"]["model"])["all"]
    m = next(m for m in all_meetings if m["decisions"]["decided"])
    first = str(m["decisions"]["decided"][0])
    fixes = [{"meeting": m["id"], "replaces": first, "with": "Approved a corrected decision.", "note": "n",
              "checked": "2030-01-01"},
             {"meeting": m["id"], "add_decision": "Approved an added decision.", "note": "n", "checked": "2030-01-01"}]
    with i18n.use("en"):
        loaded = build_site.load_meetings(data_dir, build_site.date(2026, 10, 1), config["summaries"]["model"], [], fixes)
    m = next(x for x in loaded["all"] if x["id"] == m["id"])
    decided = m["decisions"]["decided"]
    assert first not in decided
    marked = {str(d) for d in decided if d.corrected}
    assert marked == {"Approved a corrected decision.", "Approved an added decision."}
    assert loaded["correction_problems"] == []


@pytest.mark.parametrize("fix, problem", [
    ({"replaces": "$9,999", "with": "$1"}, "\"$9,999\" isn't in its summaries any more"),
    ({"remove_decision": "Approved"}, "2 of its decisions have \"Approved\""),
    ({"remove_decision": "a vote never taken"}, "0 of its decisions have"),
    ({"add_decision": "Approved $40,316.80 payment of a prior year invoice, 7-0."}, "already has"),
])
def test_a_correction_that_no_longer_fits_is_not_shown(fix, problem):
    m, english, problems = corrected([correction(**fix)])
    assert len(problems) == 1 and problem in problems[0] and m["summary_corrections"] == []
    assert english["recording_summary"] == recording()


def test_a_decision_taken_off_or_added_comes_down_when_the_summary_is_made_again():
    m, english, problems = corrected([correction(remove_decision="affordable housing", checked="2026-11-04")])
    assert "recording summary was made again after the correction was checked on 2026-11-04" in problems[0]
    assert len(english["recording_summary"]["decisions"]) == 3 and m["summary_corrections"] == []
    # Made the day it was checked is the summary it was checked against.
    _, _, problems = corrected([correction(remove_decision="affordable housing", checked="2026-11-05")])
    assert problems == []


def test_words_replaced_are_corrected_in_a_summary_made_again_from_the_same_document():
    """A summary made again from the same transcript hears the same words, so its correction still holds; one of a
    document fetched since the correction was checked wasn't checked, and comes down."""
    fix = correction(replaces="$7,881,647", checked="2026-11-04", **{"with": "$7,861,647"})
    m, _, problems = corrected([fix], m=meeting(transcript_doc={"fetched_at": "2026-11-04T20:00:00-05:00"}))
    assert problems == [] and m["recording_summary"]["decisions"][0].startswith("Approved $7,861,647")
    for doc in ({"fetched_at": "2026-11-05T09:00:00-05:00"}, None):
        m, _, problems = corrected([fix], m=meeting(transcript_doc=doc))
        assert "recording summary was made again after the correction was checked" in problems[0]
        assert m["summary_corrections"] == []


def agenda_failed(record: dict) -> dict:
    """The record with the fact check's problems for $7,881,647 against an agenda that has $7,861,647, and for the
    second decision's vote recounted from a committee."""
    agenda = {"kind": "agenda", "what": "$7,881,647", "agenda": "$7,861,647"}
    return {**record, "fact_check": {"version": 11, "source": "recording", "result": "failed", "problems": [
        {"field": "summary", **agenda}, {"field": "decisions", "entry": 1, **agenda},
        {"field": "decision_titles", "entry": 1, **agenda}, {"field": "discussion", "entry": 1, **agenda},
        {"field": "decisions", "entry": 2, "kind": "committee", "what": "We did"}]}}


def test_only_problems_with_the_words_corrected_are_cleared():
    """A problem about what a sentence says (an outcome the minutes contradict, a quote not found) isn't fixed by
    correcting a name in it, nor is a name problem whose words stay in the entry."""
    record = recording(decisions=["Approved Councilor Smith's order to repave Smith Street."],
                       decision_titles=["Smith Street"])
    record["fact_check"] = {"version": 11, "source": "pdf", "result": "failed", "problems": [
        {"field": "summary", "kind": "outcome", "what": "Members approved a $7,881,647 bond: says yes, but no"},
        {"field": "decisions", "entry": 1, "kind": "quote", "what": "Smith Street"},
        {"field": "decisions", "entry": 1, "kind": "name", "what": "Smith"}]}
    fixes = [correction(replaces="Smith Street", **{"with": "Smyth Street"}),
             correction(replaces="$7,881,647", **{"with": "$7,861,647"})]
    assert build_site.cleared_by_corrections(record, fixes) is record
    # Once no "Smith" is left in it, the name problem is fixed.
    fixes.append(correction(replaces="Councilor Smith", **{"with": "Councilor Smyth"}))
    assert [p["kind"] for p in build_site.cleared_by_corrections(record, fixes)["fact_check"]["problems"]] == [
        "outcome", "quote"]


def test_a_correction_whose_words_the_fact_check_keeps_off_for_another_reason_says_so():
    record = agenda_failed(recording())
    fix = correction(replaces="housing requirement", **{"with": "housing rule"})
    with i18n.use("en"):
        hidden = factcheck.shown(record, record, "recording")
    _, _, problems = corrected([fix], raw=record, english={"preview": None, "minutes_summary": None,
                                                           "recording_summary": hidden}, in_language=hidden)
    assert "is only in what the fact check keeps off the site for another reason" in problems[0]


def test_a_correction_clears_the_fact_check_problems_it_fixes():
    record = agenda_failed(recording())
    fix = correction(replaces="$7,881,647", **{"with": "$7,861,647"})
    cleared = build_site.cleared_by_corrections(record, [fix])
    # Only the committee's vote is left; the record is otherwise as it was.
    assert cleared["fact_check"]["problems"] == [record["fact_check"]["problems"][-1]]
    assert {k: v for k, v in cleared.items() if k != "fact_check"} == {k: v for k, v in record.items() if k != "fact_check"}
    assert cleared["fact_check"]["result"] == "failed" and record["fact_check"]["problems"][0]["field"] == "summary"
    # Words a correction doesn't touch, or another meeting's correction, clear nothing.
    for others in ([], [correction(replaces="Frost", **{"with": "Frost Elementary"})], [correction(add_decision="x")]):
        assert build_site.cleared_by_corrections(record, others) is record
    # A problem's words among those replaced, and not among the words that replace them, are fixed too.
    narrow = {**record, "fact_check": {**record["fact_check"], "problems": [
        {"field": "decisions", "entry": 1, "kind": "number", "what": "881"},
        {"field": "decisions", "entry": 1, "kind": "number", "what": "647"}]}}
    assert [p["what"] for p in build_site.cleared_by_corrections(narrow, [fix])["fact_check"]["problems"]] == ["647"]


def test_a_decision_the_fact_check_hid_for_the_words_corrected_is_shown_corrected():
    record = agenda_failed(recording())
    fixes = [correction(replaces="$7,881,647", **{"with": "$7,861,647"})]
    with i18n.use("en"):
        before = factcheck.shown(record, record, "recording")
        assert len(before["decisions"]) == 1 and "$7,881,647" not in before["summary"]
        cleared = build_site.cleared_by_corrections(record, fixes)
        after = factcheck.shown(cleared, cleared, "recording")
    # The committee's vote is still kept off; the decision for the Frost roof is back, with its title.
    assert after["decisions"] == [record["decisions"][0], record["decisions"][2]]
    assert after["decision_titles"][0] == record["decision_titles"][0]
    m, english, problems = corrected(fixes, raw=cleared, english={"preview": None, "minutes_summary": None,
                                                                  "recording_summary": after}, in_language=after)
    assert problems == []
    assert english["recording_summary"]["decisions"][0] == ("Approved $7,861,647 bond for the Frost Elementary "
                                                            "School roof replacement.")
    assert m["recording_summary"]["decisions"][0].title == "$7,861,647 bond for Frost Elementary School roof"
    assert "$7,861,647" in english["recording_summary"]["summary"]


def test_a_meeting_with_no_decisions_has_none_to_correct():
    m = meeting(status="cancelled")
    _, _, problems = corrected([correction(add_decision="Approved a bond.")], m=m)
    assert "has no decisions" in problems[0]


@pytest.mark.parametrize("fields, message", [
    ({"replaces": "$1"}, "`with`"),
    ({"replaces": "$1", "with": "$2", "add_decision": "Approved."}, "not replaces and add_decision"),
    ({"add_decision": "Approved.", "doubtful": True}, "not add_decision and doubtful"),
    ({"add_decision": "Approved.", "note": ""}, "`note`"),
])
def test_an_entry_that_doesnt_say_what_it_corrects_stops_the_build(fields, message):
    with pytest.raises(SystemExit, match=message):
        build_site.summary_corrections([meeting()], [correction(**fields)])


def test_corrections_of_listings_and_of_summaries_are_kept_apart():
    m = {**meeting(), "listed": True, "history": [], "start_time": "18:00", "listed_time": None}
    fixes, problems = build_site.summary_corrections([m], [correction(add_decision="Approved."),
                                                           correction(doubtful=True)])
    assert list(fixes) == ["m1"] and len(fixes["m1"]) == 1 and problems == []
    assert build_site.apply_corrections([m], [correction(add_decision="Approved.")]) == [] and "correction" not in m
    _, problems = build_site.summary_corrections([], [correction(add_decision="Approved.")])
    assert "0 meetings match it" in problems[0]


def test_the_daily_alert_lists_a_towns_corrections_not_shown(tmp_path):
    from datetime import datetime, timezone
    for name in ("gloucester-ma", "salem-ma"):
        (tmp_path / "towns" / name / "config").mkdir(parents=True)
        (tmp_path / "towns" / name / "config" / f"{name.split('-')[0]}.toml").write_text("")
        record = {"finished_at": "2026-10-02T09:00:00+00:00", "deployed": True, "stale": False, "fetched": True,
                  "steps": [], "corrections": [f"Correction {n} | x" for n in range(5)] if name == "salem-ma" else []}
        path = tmp_path / "towns" / name / "data" / network.RUN_RECORD
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(record))
    rows = network.behind(tmp_path, 30, datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc))
    assert [r["folder"] for r in rows] == ["salem-ma"]
    # A few, then how many more; a | doesn't end the table's cell.
    assert rows[0]["problems"] == ["not shown: Correction 0 \\| x", "not shown: Correction 1 \\| x",
                                   "not shown: Correction 2 \\| x", "and 2 more corrections not shown"]


def test_the_build_reports_its_corrections_not_shown(tmp_path, monkeypatch):
    def build(town, out, data, missing, share_cards, problems, preview=None):
        problems.append("Correction for City Council 2026-11-04: 0 meetings match it, so it isn't shown.")
        return ["/"]
    monkeypatch.setattr(build_site, "build", build)
    report = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["build_site", "--town", "gloucester", "--report", str(report)])
    build_site.main()
    assert json.loads(report.read_text()) == {"corrections": [
        "Correction for City Council 2026-11-04: 0 meetings match it, so it isn't shown."]}


def test_a_run_records_its_corrections_not_shown(tmp_path, monkeypatch):
    (tmp_path / "towns" / "salem-ma" / "config").mkdir(parents=True)
    (tmp_path / "towns" / "salem-ma" / "config" / "salem.toml").write_text("")

    def step(name, cmd, env, cwd, timeout):
        if name == "Build site":
            Path(cmd[cmd.index("--report") + 1]).write_text(json.dumps({"corrections": ["not shown"]}))
        return {"name": name, "ok": True, "error": None, "seconds": 0.0}
    monkeypatch.setattr(network, "step", step)
    result = network.run_town(tmp_path, "salem-ma", fetch=False, deploy=False, reports=None)
    assert result["corrections"] == ["not shown"]
    assert not (tmp_path / "towns" / "salem-ma" / ".build-report.json").exists()


def test_a_translation_in_its_own_words_is_shown_corrected_in_english():
    spanish = recording(decisions=["Se aprobó un bono para el techo de la Frost Elementary School.",
                                   "Fracasó una enmienda.", "Se aprobó el pago de una factura, 7-0."],
                        decision_titles=["Bono para el techo de la Frost", "Enmienda", "Factura"])
    m, _, problems = corrected([correction(replaces="$7,881,647", **{"with": "$7,861,647"})], in_language=spanish)
    rs = m["recording_summary"]
    assert problems == [] and rs["english"] is True
    first = rs["decisions"][0]
    assert first == "Approved $7,861,647 bond for the Frost Elementary School roof replacement."
    assert first.corrected and first.page == 3 and first.title == "$7,861,647 bond for Frost Elementary School roof"
    assert rs["decisions"][1] == "Failed: an amendment to keep the 15% affordable housing requirement."
    assert not rs["decisions"][1].corrected


def test_load_meetings_shows_a_decision_the_fact_check_hid_corrected(config, data_dir, monkeypatch):
    """Through the build: a minutes decision hidden for an amount the minutes don't have is left out; with a
    correction to the right amount, it's shown corrected, and English and the decisions lists agree."""
    model = config["summaries"]["model"]
    with i18n.use("en"):
        all_meetings = build_site.load_meetings(data_dir, build_site.date(2026, 10, 1), model)["all"]
    m = next(m for m in all_meetings if m["decisions_from"] == "minutes" and m["decisions"]["decided"])
    sha = m["minutes_doc"]["sha256"]
    original = build_site.summarize.cached

    def cached(data_dir, sha256, kind="agenda", current=True, records=None):
        record = original(data_dir, sha256, kind, current, records)
        if sha256 != sha or not record:
            return record
        decisions = list(record["decisions"])
        decisions[0] = decisions[0].rstrip(".") + ", for $9,999,999."
        fc = record.get("fact_check") or {"version": 11, "source": "pdf", "problems": []}
        return {**record, "decisions": decisions, "generated_at": "2026-01-01T00:00:00-05:00",
                "fact_check": {**fc, "result": "failed", "problems": [
                    {"field": "decisions", "entry": 1, "kind": "number", "what": "$9,999,999"}]}}

    monkeypatch.setattr(build_site.summarize, "cached", cached)
    fix = {"meeting": m["id"], "replaces": "$9,999,999", "with": "$1", "note": "n", "checked": "2026-01-02"}
    with i18n.use("en"):
        hidden = next(x for x in build_site.load_meetings(data_dir, build_site.date(2026, 10, 1), model)["all"]
                      if x["id"] == m["id"])
        loaded = build_site.load_meetings(data_dir, build_site.date(2026, 10, 1), model, [], [fix])
    assert not any("$9,999,999" in str(d) for ds in hidden["decisions"].values() for d in ds)
    shown = next(x for x in loaded["all"] if x["id"] == m["id"])
    fixed = [d for ds in shown["decisions"].values() for d in ds if d.corrected]
    assert len(fixed) == 1 and str(fixed[0]).endswith(", for $1.") and loaded["correction_problems"] == []
    assert sum(map(len, shown["decisions"].values())) == sum(map(len, hidden["decisions"].values())) + 1


def test_a_correction_taken_down_for_one_summary_brings_back_nothing_in_another():
    """Checked against the recording; a revised agenda fetched since has the same words. The correction comes down
    (the agenda's summary wasn't checked), so the recording's decision the fact check hid stays hidden."""
    fix = correction(replaces="$7,881,647", **{"with": "$7,861,647"})
    recording_record = agenda_failed(recording(generated_at="2026-11-05T13:01:48-05:00"))
    agenda_record = {"kind": "agenda", "generated_at": "2026-11-12T05:00:00-05:00",
                     "summary": "A $7,881,647 bond for the Frost roof."}
    docs = {"agenda": {"fetched_at": "2026-11-11T09:00:00-05:00"}, "minutes": None,
            "recording": {"fetched_at": "2026-11-05T12:00:00-05:00"}}
    raws = {"agenda": agenda_record, "minutes": None, "recording": recording_record}
    assert build_site.clearing_corrections([fix], raws, docs) == []
    # Without the revised agenda's words, it clears what it fixes.
    assert build_site.clearing_corrections([fix], {**raws, "agenda": {**agenda_record, "summary": "A bond."}}, docs) == [fix]
    m = meeting(agenda=docs["agenda"], transcript_doc=docs["recording"])
    with i18n.use("en"):
        shown_recording = factcheck.shown(recording_record, recording_record, "recording")
    m.update(preview=agenda_record, minutes_summary=None, recording_summary=shown(shown_recording))
    english = {"preview": agenda_record, "minutes_summary": None, "recording_summary": shown_recording}
    with i18n.use("en"):
        problems = build_site.correct_summaries(m, [fix], raws, english)
    assert "agenda summary was made again" in problems[0] and m["summary_corrections"] == []
    assert not any("$7,881,647" in d for d in shown_recording["decisions"])
