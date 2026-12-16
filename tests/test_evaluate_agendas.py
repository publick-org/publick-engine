"""The agenda set's runner (pipeline/evaluate_agendas.py), without the model: a summary is judged against the actions
read by hand, as the site would show it."""

import json
import re

from pipeline import evaluate_agendas, summarize

AGENDA = """CONSENT AGENDA ACTION
1. Mayoral Appointment Chief of Police Scott A. Carola TTE 11/29/2029 (refer O&A)
2. Memorandum from the DPW Financial Manager requesting approval to pay FY2026 invoices with FY2027 funds for Republic
Services in the amount of $292,223.95. (refer B&F)
STANDING COMMITTEE REPORTS
1. Memorandum from the Mayor regarding Route 127 road safety audit. (FCV)
SCHEDULED PUBLIC HEARINGS
1. PH2026-015: Petition to the City Council to accept and lay out a public way re: Deacon Farm Lane.
"""

DOCUMENT = {"name": "gloucester", "items": [
    {"match": "Carola", "action": ["referred"]},
    {"match": "Republic Services", "action": ["referred"]},
    {"match": "Route 127", "action": ["vote"]},
    {"match": "Deacon Farm", "action": ["hearing"]},
    {"match": "[Ss]hopping cart", "action": ["hearing"]},
]}


def result(*actions):
    items = ["Scott A. Carola appointed Chief of Police", "Pay $292,223.95 in Republic Services invoices",
             "Route 127 road safety audit", "Public hearing on Deacon Farm Lane as a public way"]
    words = {"referred": "refer O&A", "vote": "FCV", "hearing": "SCHEDULED PUBLIC HEARINGS", "information": "Info only",
             "unstated": ""}
    return {"headline": "Deacon Farm Lane.", "summary": "", "start_time": "", "location": "",
            "items": [{"item": i, "action": a, "action_words": w or words[a]} for i, (a, w) in zip(items, actions, strict=True)]}


def test_right_wrong_and_missing_as_the_page_would_show_them():
    judged = evaluate_agendas.judge(DOCUMENT, result(("referred", ""), ("referred", "refer B&F"), ("vote", ""),
                                                     ("hearing", "")), 0.01, None, [AGENDA])
    assert [r["status"] for r in judged["expected"]] == ["right", "right", "right", "right", "missing"]
    assert judged["given"] == 4 and judged["taken_away"] == 0
    assert judged["groups"] == [["vote", 1], ["hearing", 1], ["referred", 2]]
    text, failed = evaluate_agendas.report([judged])
    assert not failed and "4 right, 0 wrong (0 caught, 0 shown), 1 missing" in text
    # A wrong action whose words are in the agenda is shown, and fails the run; one whose words aren't is caught.
    judged = evaluate_agendas.judge(DOCUMENT, result(("vote", "FCV"), ("referred", "refer P&D"), ("vote", ""),
                                                     ("hearing", "")), 0.01, None, [AGENDA])
    rows = judged["expected"]
    assert rows[0]["status"] == "wrong" and not rows[0]["caught"] and rows[0]["on_page"] == "vote"
    assert rows[1]["status"] == "right" and rows[1]["taken_away"]
    text, failed = evaluate_agendas.report([judged])
    assert failed and "— **shown**" in text and "right, but taken away" in text
    judged = evaluate_agendas.judge(DOCUMENT, result(("hearing", "refer X"), ("referred", "refer B&F"), ("vote", ""),
                                                     ("hearing", "")), 0.01, None, [AGENDA])
    assert judged["expected"][0]["caught"] and not evaluate_agendas.report([judged])[1]


def test_an_earlier_meetings_outcome_must_say_that_meetings_date():
    """An item written down with says (an earlier meeting's outcome the agenda reprints) is unlabeled, and fails the run,
    where its phrase doesn't find it; labeled where it does."""
    document = {"name": "worcester", "items": [
        {"match": "Route 127", "action": ["vote", "information"], "says": "(?i)nov(?:ember|\\.)? 24"}]}
    for phrase, labeled in (("Route 127 road safety audit, denied", False),
                            ("Route 127 road safety audit (November 24, 2026, denied)", True)):
        given = result(("referred", ""), ("referred", "refer B&F"), ("vote", ""), ("hearing", ""))
        given["items"][2]["item"] = phrase
        judged = evaluate_agendas.judge(document, given, 0.01, None, [AGENDA])
        assert judged["expected"][0]["labeled"] is labeled
        text, failed = evaluate_agendas.report([judged])
        assert failed is not labeled and f"labeled with their date: {int(labeled)} of 1" in text
        assert ("**unlabeled**" in text) is not labeled
    # Left out of the summary, it isn't labeled either.
    judged = evaluate_agendas.judge({**document, "items": [{**document["items"][0], "match": "Bocce"}]}, given, 0.01, None,
                                    [AGENDA])
    assert judged["expected"][0]["status"] == "missing" and judged["expected"][0]["labeled"] is False
    assert evaluate_agendas.report([judged])[1]


def test_without_text_no_action_is_shown():
    judged = evaluate_agendas.judge(DOCUMENT, result(("vote", "FCV"), ("referred", "refer B&F"), ("vote", ""),
                                                     ("hearing", "")), 0.01, None, None)
    assert judged["source"] == "none" and judged["groups"] is None
    assert judged["expected"][0]["caught"] and not evaluate_agendas.report([judged])[1]


def test_the_set_names_actions_the_prompt_gives():
    documents = json.loads(evaluate_agendas.SET.read_text(encoding="utf-8"))["documents"]
    assert documents and all(d["url"].startswith("https://files.publick.org/") and len(d["sha256"]) == 64 for d in documents)
    for d in documents:
        for item in d["items"]:
            assert item["action"] and set(item["action"]) <= set(summarize.ITEM_ACTIONS), item
            if "says" in item:
                re.compile(item["says"])


COMMENT_AGENDA = AGENDA + ("PUBLIC COMMENT INFORMATION: To submit written public comment on an agenda item, email "
                           "planningboard@portlandmaine.gov. Submissions must be received by 12:00 pm the day before the "
                           "Planning Board meeting.\n")


def with_comment(**parts):
    return {**result(("referred", ""), ("referred", "refer B&F"), ("vote", ""), ("hearing", "")),
            "comment": {**{key: "" for key in summarize.COMMENT_PROPERTIES}, **parts}}


def test_how_to_comment_right_missed_and_wrong():
    document = {**DOCUMENT, "date": "2026-12-08",
                "comment": {"deadline": "2026-12-07 12:00", "send_to": "planningboard@portlandmaine.gov", "remote": False}}
    deadline = {"deadline_words": "Submissions must be received by 12:00 pm the day before the Planning Board meeting",
                "deadline_date": "2026-12-07", "deadline_time": "12:00"}
    judged = evaluate_agendas.judge(document, with_comment(**deadline, send_to="planningboard@portlandmaine.gov"), 0.01,
                                    None, [COMMENT_AGENDA])
    assert [r["status"] for r in judged["comment"]] == ["right", "right", "right"]
    text, failed = evaluate_agendas.report([judged])
    assert not failed and "How to comment, written down by hand: 3 right, 0 missed, 0 wrong and shown." in text
    # A wrong date the check drops is missed, not shown; an address the agenda doesn't give is dropped too.
    judged = evaluate_agendas.judge(document, with_comment(**{**deadline, "deadline_date": "2026-12-08"},
                                                           send_to="clerk@portlandmaine.gov"), 0.01, None, [COMMENT_AGENDA])
    assert [(r["status"], r["taken_away"]) for r in judged["comment"][:2]] == [("missed", True), ("missed", True)]
    assert not evaluate_agendas.report([judged])[1]
    # Something shown where the agenda gives nothing fails the run.
    judged = evaluate_agendas.judge({**document, "comment": {"deadline": None, "send_to": None}},
                                    with_comment(**deadline), 0.01, None, [COMMENT_AGENDA])
    assert [r["status"] for r in judged["comment"]] == ["wrong", "right"]
    assert evaluate_agendas.report([judged])[1]


def test_the_sets_comments_are_written_as_the_runner_reads_them():
    documents = json.loads(evaluate_agendas.SET.read_text(encoding="utf-8"))["documents"]
    written = [d["comment"] for d in documents if "comment" in d]
    assert any(c.get("deadline") for c in written) and any(c.get("send_to") and not c.get("deadline") for c in written)
    assert any(c.get("deadline", "") is None and c.get("send_to", "") is None for c in written)
    for c in written:
        assert set(c) <= {"deadline", "send_to", "remote"}, c
        assert c.get("deadline") is None or len(c["deadline"]) in (10, 16), c


CONSENT_AGENDA = """CONSENT AGENDA
1. Teacher hires (be approved)
2. Title III grant (be approved)
REGULAR BUSINESS
3. Latin curriculum (Decision)
4. Budget workshop dates (refer to Finance)
"""


def test_an_items_consent_section_graded_as_the_page_would_show_it():
    """An item written down with consent is right where the check keeps its section as consent or not as written down,
    missed where it doesn't keep a consent item's, and wrong where it keeps another's: that fails the run where the page
    folds it into the consent agenda's line. Fewer than RIGHT_AT_LEAST right fails it too."""
    document = {"name": "consent", "items": [{"match": "Teacher", "action": ["vote"], "consent": True},
                                             {"match": "Title III", "action": ["vote"], "consent": True},
                                             {"match": "Latin", "action": ["vote"], "consent": False}]}

    def given(*sections):
        words = {"consent": "CONSENT AGENDA", "regular": "REGULAR BUSINESS", "none": ""}
        items = ["Teacher hires", "Title III grant", "Latin curriculum", "Budget workshop dates"]
        actions = [("vote", "be approved"), ("vote", "be approved"), ("vote", "Decision"), ("referred", "refer to Finance")]
        return {"headline": "h.", "summary": "", "start_time": "", "location": "",
                "items": [{"item": i, "action": a, "action_words": aw, "section": s,
                           "section_words": w if w is not None else words[s]}
                          for i, (a, aw), (s, w) in zip(items, actions, sections, strict=True)]}
    judged = evaluate_agendas.judge(document, given(("consent", None), ("consent", None), ("regular", None),
                                                    ("regular", None)), 0.01, None, [CONSENT_AGENDA])
    assert [r["consent"]["status"] for r in judged["expected"]] == ["right", "right", "right"]
    assert judged["folded"] == [2]
    text, failed = evaluate_agendas.report([judged])
    assert not failed and "3 right, 0 missed, 0 wrong (0 folded on the page)" in text
    # A heading the agenda doesn't have is taken away by the check: missed, not wrong. A regular item kept as consent
    # and folded fails the run.
    judged = evaluate_agendas.judge(document, given(("consent", "Consent Calendar"), ("consent", None),
                                                    ("consent", "CONSENT AGENDA"), ("regular", None)),
                                    0.01, None, [CONSENT_AGENDA])
    assert [r["consent"]["status"] for r in judged["expected"]] == ["missed", "right", "wrong"]
    text, failed = evaluate_agendas.report([judged])
    assert failed and "consent wrong **folded**" in text
    # No sections at all: every consent item missed, too few right.
    judged = evaluate_agendas.judge(document, given(("none", None), ("none", None), ("none", None), ("none", None)),
                                    0.01, None, [CONSENT_AGENDA])
    assert [r["consent"]["status"] for r in judged["expected"]] == ["missed", "missed", "right"]
    assert evaluate_agendas.report([judged])[1]


SCHEDULE = {"name": "boston-retirement", "items": [],
            "not_agenda": {"says": "(?i)schedule|meeting dates|not an agenda"}}
MEMO = "RE: MEETING DATES & STANDARD AGENDA FOR CY26\nWednesday, December 16, 2026\nConvene Meeting\n"


def test_a_summary_about_what_the_model_was_given_fails_the_run():
    """A headline that writes about the document provided fails the run though the page leaves it out; a file that
    isn't an agenda is reported by whether the headline shown says what it is."""
    bad = {"headline": "No agenda for this meeting appears in the document provided.", "short_headline": "",
           "summary": "The document is a memo listing meeting dates.", "start_time": "", "location": "", "items": []}
    judged = evaluate_agendas.judge(SCHEDULE, bad, 0.01, None, [MEMO])
    assert [p["field"] for p in judged["about_input"]] == ["headline", "summary"]
    assert judged["not_agenda"] == {"headline": "", "says": False}
    text, failed = evaluate_agendas.report([judged])
    assert failed and "**about its input**" in text and "**does not say**" in text
    good = {**bad, "headline": "The city posted its 2026 meeting schedule here, not an agenda.",
            "summary": "Meetings start at 9:00 a.m."}
    judged = evaluate_agendas.judge(SCHEDULE, good, 0.01, None, [MEMO])
    assert judged["about_input"] == [] and judged["not_agenda"]["says"]
    text, failed = evaluate_agendas.report([judged])
    assert not failed and "files that aren't agendas whose headline says so: 1 of 1" in text


def test_the_sets_not_agenda_patterns_compile():
    documents = json.loads(evaluate_agendas.SET.read_text(encoding="utf-8"))["documents"]
    marked = [d for d in documents if "not_agenda" in d]
    assert marked
    for d in marked:
        re.compile(d["not_agenda"]["says"])
