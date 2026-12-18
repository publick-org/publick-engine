"""Summaries checked against their documents' own text, without AI (pipeline/factcheck.py)."""

import json
from pathlib import Path

from pipeline import factcheck, i18n, summarize

FIXTURES = Path(__file__).parent / "fixtures"

MINUTES = """CITY OF EXAMPLE CONSERVATION COMMISSION
Meeting Minutes, June 4, 2026
Present: Chair Houseman, Members Squibb, Bertoni, Delrosario, Laplante.
1. Minutes of May 21, 2026: motion to approve; unanimously voted.
2. 11 & 13 Bay View Avenue: Motion to amend the Enforcement Order, to have a Notice of Intent filed by July 323
14, 2026, for seasonal dune fencing. Motion carries (4-1), Laplante opposed.
3. DEP File #5-1458, 90 Boyles Street: Certificate of Compliance issued.
4. Grants: Preschool Partnership Grant of $423,733 accepted. Civics Grant of $40,000 accepted.
5. Payment of membership dues of $50.00 approved. Papers 317, 318, 319, 320 referred.
6. Override of approximately $14,000,0 00 discussed. Continued to August, 3 2026.
"""


def check(text, doc=MINUTES):
    record = {"kind": "minutes", "headline": "", "summary": text, "decisions": []}
    return factcheck.check(record, "minutes", [doc])


def problems(text, doc=MINUTES):
    return [(p["kind"], p["what"]) for p in check(text, doc)["problems"]]


def test_what_the_document_says_passes():
    for text in (
        "Approved the May 21, 2026 minutes, 5-0.",                       # unanimous: no one against
        "Required a Notice of Intent by July 14, 2026 for dune fencing, 4-1.",  # numbered lines in the date
        "Issued a Certificate of Compliance for DEP File #5-1458 at 90 Boyles Street.",
        "Accepted two grants totaling $463,733.",                       # a total the model added up
        "Approved $50 in dues and referred Papers 317-320.",            # cents dropped; a range
        "Discussed an override of about $14 million.",                   # rounded, and a broken-up number
        "Continued the matter to August 3, 2026.",                      # a typo in the document's date
        "Chair Houseman and Laplante spoke.",
    ):
        assert check(text)["result"] == "ok", (text, problems(text))


def test_what_the_document_doesnt_say_fails():
    assert problems("Approved the May 21, 2025 minutes.") == [("date", "May 21, 2025")]
    assert problems("Required a Notice of Intent by July 15, 2026.") == [("date", "July 15, 2026")]
    assert problems("Accepted a grant of $432,733.") == [("number", "432,733")]
    assert problems("Approved $500 in dues.") == [("number", "500")]
    assert problems("Issued a certificate for DEP File #8-1458.") == [("number", "8-1458")]
    assert problems("Chair Houseman and Kowalczyk spoke.") == [("name", "Kowalczyk")]
    assert check("Chair Kowalczyk spoke.")["result"] == "failed"


def test_a_vote_count_the_document_doesnt_give_is_noted_not_failed():
    result = check("Approved the fencing, 3-2.")
    assert result["problems"] == [{"field": "summary", "kind": "tally", "what": "3-2"}]
    assert result["result"] == "ok"
    assert problems("Approved the fencing, 4-1.") == []
    # In words, as many minutes write it.
    assert problems("Adjourned, 3-0.", "The committee voted 3 in favor, 0 opposed, to adjourn.") == []
    assert problems("Adjourned, 3-1.", "The committee voted 3 in favor, 0 opposed, to adjourn.") == [("tally", "3-1")]


def test_an_amount_written_out_where_the_document_gives_a_scale():
    # Beverly's Golf and Tennis Commission: the scan says "NTE $8K", the summary "$8,000".
    doc = "Motion to approve repairs NTE $8K and painting NTE $3.1K. Bond of $1.2 million. Room 45."
    assert problems("Approved repairs of up to $8,000 and painting of up to $3,100.", doc) == []
    assert problems("Noted a bond of $1,200,000.", doc) == []
    assert problems("Noted a bond of $1.2 million.", doc) == []
    # Only the amount itself: not one near it, and not a number the document gives without a scale.
    assert problems("Approved repairs of up to $8,001.", doc) == [("number", "8,001")]
    assert problems("Approved repairs of up to $9,000.", doc) == [("number", "9,000")]
    assert problems("Approved $45 for paint.", doc) == [("number", "45")]


def test_numbers_however_written():
    assert [factcheck.value(n) for n in ("55,000.00", "55,000", "014", "5,8", "7:00", "7:30")] == \
        ["55000", "55000", "14", "5.8", "7", "7:30"]


def test_where_the_evidence_is_weaker_nothing_fails():
    # Pages without text (scanned pages): what's missing may be on them.
    partial = factcheck.check({"summary": "Accepted a grant of $999,999.", "decisions": []}, "minutes", [MINUTES, ""])
    assert partial["source"] == "partial" and partial["result"] == "weak"
    # A scan, checked against the model's own transcription.
    scan = {"summary": "Accepted a grant of $999,999.", "decisions": [], "transcript": MINUTES,
            "transcript_source": "ai"}
    assert factcheck.check(scan, "minutes", None)["source"] == "ai"
    assert factcheck.check(scan, "minutes", None)["result"] == "weak"
    # A scan not transcribed yet can't be checked, and is checked again once it is.
    waiting = factcheck.check({"summary": "x", "decisions": []}, "minutes", None)
    assert waiting["result"] == "unchecked"
    assert factcheck.current({"fact_check": waiting})
    assert not factcheck.current({"fact_check": waiting, "transcript": "t", "transcript_source": "ai"})


def test_each_entry_is_checked_on_its_own():
    record = {"headline": "Two grants.", "summary": "", "decisions": ["Accepted $40,000.", "Accepted $41,000."]}
    result = factcheck.check(record, "minutes", [MINUTES])
    assert result["problems"] == [{"field": "decisions", "entry": 2, "kind": "number", "what": "41,000"}]


def test_whats_shown_leaves_out_what_failed_and_unconfirmed_vote_counts():
    record = {"kind": "minutes", "headline": "Approved two grants.",
              "summary": "The committee accepted a $40,000 grant. It also accepted a $41,000 grant.",
              "decisions": ["Accepted the Civics Grant of $40,000, 3-2.", "Accepted a grant of $41,000, 5-0."]}
    record["fact_check"] = factcheck.check(record, "minutes", [MINUTES])
    assert record["fact_check"]["result"] == "failed"
    shown = factcheck.shown(record, record, "minutes")
    # The decision with an amount the minutes don't have is left out, and counted; so is the sentence.
    assert shown["decisions"] == ["Accepted the Civics Grant of $40,000."] and shown["not_shown"] == 1
    assert shown["summary"] == "The committee accepted a $40,000 grant."
    assert shown["headline"] == "Approved two grants."
    # The record itself is unchanged.
    assert len(record["decisions"]) == 2
    # A translation loses the same entries; its summary, whose sentences can't be matched, goes whole.
    spanish = {**record, "headline": "Aprobó dos subvenciones.", "summary": "Aceptó $40,000. Aceptó $41,000.",
               "decisions": ["Aceptó la subvención de $40,000 con votación 3-2.", "Aceptó $41,000, 5-0."]}
    shown = factcheck.shown(spanish, record, "minutes")
    assert shown["decisions"] == ["Aceptó la subvención de $40,000."] and shown["summary"] == ""


def test_a_weaker_check_hides_nothing_but_unconfirmed_vote_counts():
    record = {"summary": "", "decisions": ["Accepted a grant of $999,999, 3-2."], "transcript": MINUTES,
              "transcript_source": "ai"}
    record["fact_check"] = factcheck.check(record, "minutes", None)
    assert record["fact_check"]["result"] == "weak"
    assert factcheck.shown(record, record, "minutes")["decisions"] == ["Accepted a grant of $999,999."]


def test_vote_counts_come_out_cleanly():
    for text, tally, expected in (
        ("Elected Gomes as Chair, 5-0-1 (Gomes abstaining).", "5-0-1", "Elected Gomes as Chair (Gomes abstaining)."),
        ("Approved NOI 028-3140 with conditions, approved 5-0.", "5-0", "Approved NOI 028-3140 with conditions."),
        ("Granted the petition, 11-0 (165-26).", "11-0", "Granted the petition (165-26)."),
        ("The committee voted 2-0-1 to recommend the plan.", "2-0-1", "The committee voted to recommend the plan."),
        ("Adjourned to Executive Session by a 7-2 vote.", "7-2", "Adjourned to Executive Session."),
        ("Motion carried (4-0).", "4-0", "Motion carried."),
        ("Se aprobó el plan con votación 5-0.", "5-0", "Se aprobó el plan."),
    ):
        assert factcheck.without_tally(text, tally) == expected


# ---- Decisions anchored to the minutes ------------------------------------------------

COUNCIL = """CITY OF EXAMPLE CITY COUNCIL
Minutes of April 7, 2026
200-26 Order: Executive Session on budgetary constraints litigation.
A motion was made by Councillor Sica, seconded by Councillor Lucas, that the Order be tabled.
The motion failed by a vote of 3-8.
201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.
A motion was made by Councillor Colon Hayes, seconded by Councillor Sica, that the Order be
approved. The motion carried by a unanimous vote.
Page 5City of Example
April 7, 2026City Council Meeting Minutes - Final
202-26 Petition: Pool Tables: Loyal Order of Moose, 562 Broadway, 2 tables (Renewal)
The Petition was referred to the License Committee.
203-26 Order: That $8,000 be appropriated for the Senior Center roof. A motion was made by
Councillor Lucas that the Order be approved. The motion did not carry, 4 yeas, 7 nays.
204-26 Ordinance: Self-storage facilities in the Industrial zoning districts. A motion was made
by Councillor Sica that the Ordinance be referred to the Rules & Ordinance Committee. The motion
carried by a unanimous vote.
""" + "Other business of the council was discussed at length. " * 40 + """
205-26 Order: That $2,500 be appropriated for the Linden Street playground. A motion was made by
Councillor Lucas, seconded by Councillor Sica, that the Order be approved. The motion carried, 9-2.
"""


def decisions(*entries, doc=COUNCIL):
    record = {"kind": "minutes", "headline": "", "summary": "",
              "decisions": [text for text, _, _ in entries],
              "decision_evidence": [{"outcome": outcome, "quote": quote} for _, outcome, quote in entries]}
    return factcheck.check(record, "minutes", [doc])


def anchor_problems(*entries):
    return [(p["entry"], p["kind"]) for p in decisions(*entries)["problems"] if p["kind"] in ("quote", "away", "outcome", "unsaid")]


RIGHT = [
    ("Failed a motion to table Order 200-26 on an executive session, 3-8.", "denied",
     "that the Order be tabled. The motion failed by a vote of 3-8."),
    ("Approved transferring $175,000 to Public Works Salaries (Order 201-26), unanimously.", "approved",
     "201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries."),
    # A quote across a page header the PDF's text puts in the middle.
    ("Referred the Loyal Order of Moose pool table renewal (202-26) to the License Committee.", "referred",
     "The motion carried by a unanimous vote. 202-26 Petition: Pool Tables: Loyal Order of Moose, 562 Broadway, "
     "2 tables (Renewal) The Petition was referred to the License Committee."),
    ("Did not approve $8,000 for the Senior Center roof (203-26), 4-7.", "denied",
     "The motion did not carry, 4 yeas, 7 nays."),
    ("Referred the self-storage ordinance (204-26) to the Rules & Ordinance Committee.", "referred",
     "that the Ordinance be referred to the Rules & Ordinance Committee"),
    ("Approved $2,500 for the Linden Street playground (205-26), 9-2.", "approved",
     "seconded by Councillor Sica, that the Order be approved. The motion carried, 9-2."),
]


def test_decisions_anchored_to_the_minutes_pass():
    result = decisions(*RIGHT)
    assert result["result"] == "ok", result["problems"]
    # A quote cut with "...", and one whose words the PDF broke up, with odd spacing and case.
    assert anchor_problems(("Failed to table Order 200-26, 3-8.", "denied",
                            "A motion was made by Councillor Sica ... The motion failed by a vote of 3-8.")) == []
    assert anchor_problems(("Approved $175,000 for Public Works Salaries.", "approved",
                            "the sum of $175,000  be  TRANSFERRED to Public  Works Salaries")) == []


def test_a_quote_not_in_the_minutes_fails():
    assert anchor_problems(("Approved $175,000 for Public Works Salaries.", "approved",
                            "The Council voted to transfer $175,000 to Public Works Salaries.")) == [(1, "quote")]
    assert anchor_problems(("Approved $175,000 for Public Works Salaries.", "approved", "")) == [(1, "quote")]


def test_a_number_or_name_from_another_motion_is_listed():
    # $2,500 is in the minutes, but for another order, far from this one's quote.
    entry = ("Approved $2,500 for Public Works Salaries (Order 201-26).", "approved",
             "201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.")
    assert anchor_problems(entry) == [(1, "away")]
    # Listed, not held back, until it's measured how often a right decision is listed.
    assert decisions(entry)["result"] == "ok"


def test_an_outcome_turned_round_fails():
    # A dropped "not": the minutes say the motion failed.
    assert anchor_problems(("Approved $8,000 for the Senior Center roof (203-26), 4-7.", "approved",
                            "The motion did not carry, 4 yeas, 7 nays.")) == [(1, "outcome")]
    assert anchor_problems(("Tabled Order 200-26.", "tabled",
                            "that the Order be tabled. The motion failed by a vote of 3-8.")) == [(1, "outcome")]
    # The outcome and the decision's words disagree.
    assert anchor_problems(("Approved tabling Order 200-26.", "denied",
                            "that the Order be tabled. The motion failed by a vote of 3-8.")) == [(1, "outcome")]
    assert anchor_problems(("Denied the transfer of $175,000.", "approved",
                            "201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.")) \
        == [(1, "outcome")]
    # Referred, where the quote doesn't say so: noted, shown without its outcome. (Its passage approves the order; a
    # committee approves what it sends on as well, so that isn't held against referred.)
    assert anchor_problems(("Referred $175,000 for Public Works Salaries to committee.", "referred",
                            "201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.")) \
        == [(1, "unsaid")]
    assert anchor_problems(("Approved it.", "passed", "The motion carried by a unanimous vote.")) == [(1, "outcome")]


def test_a_not_in_what_was_decided_isnt_a_no():
    # Gloucester's Zoning Board of Appeals: an approval that there is "not" an increase.
    doc = ("Ms. Norton moves to determine that there is not an increase in the non-conformity in the application "
           "of Robert Rogers to rebuild a shed at 16 Ryan Rd. Mr. Nimon seconds All in favor, 5-0. "
           "Mr. Wilson moves to determine that there is not an increase in a non-conformity at 23 Cliff Rd. "
           "Mr. Cannavo seconds In Favor: 2 In Opposition: 3")
    entries = [("Determined there is not an increase in nonconformity for the shed at 16 Ryan Rd, 5-0.", "approved",
                "moves to determine that there is not an increase in the non-conformity in the application of Robert "
                "Rogers to rebuild a shed at 16 Ryan Rd. Mr. Nimon seconds All in favor, 5-0"),
               ("Failed a motion that there is not an increase in nonconformity at 23 Cliff Rd, 2-3.", "denied",
                "Mr. Wilson moves to determine that there is not an increase in a non-conformity at 23 Cliff Rd. "
                "Mr. Cannavo seconds In Favor: 2 In Opposition: 3")]
    assert [(p["entry"], p["kind"]) for p in decisions(*entries, doc=doc)["problems"]] == []
    # Called approved, the second fails: two for and three against.
    wrong = [(entries[1][0].replace("Failed a motion", "Determined"), "approved", entries[1][2])]
    assert [(p["entry"], p["kind"]) for p in decisions(*wrong, doc=doc)["problems"]] == [(1, "outcome")]


def test_a_veto_overridden_isnt_a_no():
    # Waltham's City Council, 2026-08-03: two orders the Mayor vetoed, passed over the veto.
    doc = ("3. The Ordinances and Rules Committee recommended the Order # 36946 RCI 1, 2, 3 be \napproved notwithstanding "
           "the disapproval of the Mayor. Councillor Harris moved that \nthe action of the Committee be the action of the "
           "Council. Roll call required.\nIn favor: Councillors Bradley-MacArthur, Dunn, Durkee, Hanley, Harris, Katz, "
           "King, \nLaFauci, McLaughlin, Tzioumis, Vidal and President Logan.\nOpposed: LeBlanc.\nRecused: None.\n"
           "Absent: Brasco, LaCava.\nApproved: 12-1-0-2.\n")
    quote = ("The Ordinances and Rules Committee recommended the Order # 36946 RCI 1, 2, 3 be approved notwithstanding the "
             "disapproval of the Mayor...Approved: 12-1-0-2.")
    for decision in ("Approved Order #36946 RCI 1, 2, 3 notwithstanding the Mayor's disapproval, 12-1-0-2.",
                     "Approved Order #36946 RCI 1, 2, 3 notwithstanding the disapproval of the Mayor, 12-1-0-2.",
                     "Approved Order #36946 RCI 1, 2, 3 over the Mayor's disapproval, 12-1-0-2.",
                     "Overrode the Mayor's disapproval of Order #36946 RCI 1, 2, 3, 12-1-0-2.",
                     "Approved Order #36946 RCI 1, 2, 3 despite the Mayor's objection, 12-1-0-2.",
                     "Approved Order #36946 RCI 1, 2, 3; the Mayor's disapproval was overridden, 12-1-0-2."):
        assert [p["kind"] for p in decisions((decision, "approved", quote), doc=doc)["problems"]] == [], decision
        assert factcheck.labeled(decision, "approved") == "approved", decision
    # A headline that says so is the decision's yes, not a no.
    record = {"kind": "minutes", "headline": "Approved Order #36946 RCI 1, 2, 3 notwithstanding the Mayor's disapproval",
              "summary": "Overrode the Mayor's disapproval of Order #36946 RCI 1, 2, 3.",
              "decisions": ["Approved Order #36946 RCI 1, 2, 3 notwithstanding the Mayor's disapproval, 12-1-0-2."],
              "decision_evidence": [{"outcome": "approved", "quote": quote}]}
    assert factcheck.check(record, "minutes", [doc])["problems"] == []
    # A veto that stood, or an override that failed, is still a no; and so is a disapproval that wasn't overridden.
    for decision in ("Disapproved Order #36946 RCI 1, 2, 3, 12-1-0-2.",
                     "Failed to override the Mayor's disapproval of Order #36946 RCI 1, 2, 3, 12-1-0-2.",
                     "Did not approve Order #36946 RCI 1, 2, 3 notwithstanding the Mayor's disapproval, 12-1-0-2.",
                     "Sustained the Mayor's disapproval of Order #36946 RCI 1, 2, 3, 12-1-0-2.",
                     "Denied Order #36946 RCI 1, 2, 3 notwithstanding the committee's recommendation, 12-1-0-2."):
        assert "outcome" in [p["kind"] for p in decisions((decision, "approved", quote), doc=doc)["problems"]], decision
    # An override the decision doesn't say carried keeps the disapproval's no, in a decision, a label and a headline.
    short = ("A motion to override the disapproval of the Mayor was made. Roll call: 7 in favor, 6 opposed. Two-thirds "
             "being required, the order remains disapproved.\n")
    for decision in ("Voted 7-6 to override the Mayor's disapproval of Order 36946, short of the two-thirds required.",
                     "An attempt to override the Mayor's disapproval of Order 36946 fell short.",
                     "Lacked the two-thirds needed to override the Mayor's disapproval of Order 36946.",
                     "Did not have the votes to override the Mayor's disapproval of Order 36946.",
                     "Failed to override the Mayor's disapproval of Order 36946."):
        assert "outcome" in [p["kind"] for p in decisions(
            (decision, "approved", "A motion to override the disapproval of the Mayor was made"), doc=short)["problems"]], decision
        assert factcheck.says_no(decision) and factcheck.labeled(decision, "approved") is None, decision
    lacks = {"kind": "minutes", "headline": "Council lacks votes to override Mayor's disapproval of Waltham Street sidewalks",
             "summary": "", "decisions": ["Approved the Waltham Street sidewalk order."],
             "decision_evidence": [{"outcome": "approved", "quote": "A motion to override the disapproval of the Mayor was made"}]}
    assert "outcome" in [p["kind"] for p in factcheck.check(lacks, "minutes", [short])["problems"] if p["field"] == "headline"]
    # Nor is a disapproval the decision made "over" something an override.
    for decision in ("Voted over two sessions to disapprove the site plan for 5 Main Street.",
                     "Debated over whether to disapprove the site plan for 5 Main Street."):
        assert factcheck.says_no(decision) and factcheck.labeled(decision, "approved") is None, decision
    failed = doc.replace("Approved: 12-1-0-2.", "The motion to override failed, 7-6, two-thirds being required.")
    assert "outcome" in [p["kind"] for p in decisions(
        ("Approved Order #36946 RCI 1, 2, 3 notwithstanding the Mayor's disapproval.", "approved",
         "be approved notwithstanding the disapproval of the Mayor. ... The motion to override failed, 7-6"),
        doc=failed)["problems"]]


def test_a_two_thirds_vote_can_fail_with_more_for():
    doc = "A motion to override the tax cap. The motion failed on a roll call vote, 9-5, needing 10 votes."
    record = {"kind": "minutes", "headline": "", "summary": "", "decisions": ["Rejected a motion to override the tax cap, 9-5."],
              "decision_evidence": [{"outcome": "denied", "quote": "The motion failed on a roll call vote, 9-5"}]}
    assert factcheck.check(record, "minutes", [doc])["result"] == "ok"


def test_counts_that_arent_votes():
    assert factcheck.votes_for_against("The motion to approve 3-4 bedroom units carried") is None
    assert factcheck.votes_for_against("ages 5-12. The motion carried 5-0.") == (5, 0)
    assert factcheck.votes_for_against("On a roll call vote of 2 yea (Kantor, Sapienza) to 11 nay") == (2, 11)
    assert factcheck.votes_for_against("In Favor: 2 In Opposition: 3") == (2, 3)
    assert factcheck.votes_for_against("Yea: 10 - Anderson, Barbieri Nay: 1 - Colon") == (10, 1)
    assert factcheck.votes_for_against("Paper 200-26 was referred") is None


def test_counts_written_with_names_or_in_words_and_figures():
    # Nashua's roll calls: each count after its names.
    assert factcheck.votes_for_against("Yea: Alderman Thibeault, Alderman O’Brien, Alderwoman Kelly 7 Nay: 0") == (7, 0)
    assert factcheck.votes_for_against("Yea: Alderman Thibeault, Alderwoman Kelly 6 Nay: Alderman Johnson 1 MOTION CARRIED") == (6, 1)
    # Salem's boards: in words, with the figure after.
    assert factcheck.votes_for_against("The vote is four (4) in favor (Nina Vyedin, Christa McGaha, Stephen Larrick, "
                                       "and Peter Habib) and one (1) opposed (Ellen Simpson). The motion passes.") == (4, 1)
    assert factcheck.votes_for_against("The vote is none (0) in favor and five (5) opposed (Christa McGaha). "
                                       "The motion does not pass.") == (0, 5)
    # A dollar amount or an address in a roll call isn't its count.
    assert factcheck.votes_for_against("Yea: Alderman Gregg $1,500 Nay: 0") is None


def test_a_count_the_chair_says_in_a_recording():
    # Medford's City Council, as its recording's transcript has it.
    assert factcheck.document_votes("Seven in the affirmative, none in the negative. The motion passes.") == {(7, 0)}
    assert factcheck.document_votes("Six affirmative, one of the negative, the motion passes.") == {(6, 1)}
    assert factcheck.document_votes("7, the affirmative none, the negative, the motion passes.") == {(7, 0)}
    # A misheard word isn't a count.
    assert factcheck.document_votes("Assembly affirmative, none of the negative of the motion passes.") == set()
    doc = ("[0:41:12] On the motion of Councillor Seng to approve the comment letter, seconded by Councillor Scarpelli. "
           "Six affirmative, one of the negative, the motion passes. [0:41:30] Next item.")
    record = {"kind": "recording", "headline": "", "summary": "",
              "decisions": ["Approved sending a comment letter to the MWRA, 6-1.", "Approved the letter, 7-0."],
              "decision_evidence": [{"outcome": "approved", "quote": "On the motion of Councillor Seng to approve the comment "
                                     "letter, seconded by Councillor Scarpelli. Six affirmative, one of the negative, the motion passes."}] * 2}
    tallies = [(p["entry"], p["what"]) for p in factcheck.check(record, "recording", [doc])["problems"] if p["kind"] == "tally"]
    assert tallies == [(2, "7-0")]


def test_a_motion_held_to_the_next_meeting_is_continued():
    # Salem's City Council: an appointment held under its rules.
    doc = ("#404 Appointment of Alphonse Wright to the Food Policy Council The Mayor's Appointment of Alphonse Wright "
           "of 23 1/2 Broad Street to the Food Policy Council with a term to expire on November 16, 2028, was held "
           "until the next meeting, under the rules. #405 Appointment of Catrina Meyer")
    entry = ("Held the mayor's appointment of Alphonse Wright to the Food Policy Council until the next meeting.", "continued",
             "The Mayor's Appointment of Alphonse Wright of 23 1/2 Broad Street to the Food Policy Council with a term "
             "to expire on November 16, 2028, was held until the next meeting, under the rules.")
    assert [(p["entry"], p["kind"]) for p in decisions(entry, doc=doc)["problems"]] == []
    # Held, without saying until when, isn't continued.
    held = doc.replace("until the next meeting, under the rules", "under the rules")
    quote = entry[2].replace("until the next meeting, under the rules", "under the rules")
    assert [p["kind"] for p in decisions(("Held the appointment.", "continued", quote), doc=held)["problems"]] == ["unsaid"]


def test_a_policy_marked_hold_is_continued():
    # Methuen's School Committee policy subcommittee, 2026-09-18: each policy's code and how it ended, "HOLD" for one
    # kept for a later meeting, as "PASSED" for one adopted.
    doc = ("9. Review and Approval of Recommendations for Section J\n- JL: HOLD\n- JLA: Removed\n- JLCA: PASSED\n"
           "- JLCD: Hold for review by our nurses\n- JQ:PASSED\n- JRD: HOLD\n- Hold for legal council as in DCF etc\n"
           "6. Initial Review of Proposed E-Bike Policy\n- MASC: recommends legal consultation\n- HOLD\n"
           "7. Initial Review of Proposed Artificial Intelligence Policy\n- must define terms better\n- HOLD for now\n"
           "8. Public hearing\n- The committee will hold a hearing on the household hazardous waste policy.\n"
           "- JLB: Hold Harmless agreement PASSED\n- JLC: Hold\n")
    for decision, quote in (("Held policy JL for further review.", "JL: HOLD"),
                            ("Held policy JLCD for review by nurses.", "JLCD: Hold for review by our nurses"),
                            ("Held policy JRD for legal counsel review.", "JRD: HOLD"),
                            ("Held the proposed E-Bike Policy for further review.", "HOLD"),
                            ("Held the proposed Artificial Intelligence Policy for further review.", "HOLD for now"),
                            ("Continued policy JL to a later meeting.", "JL: HOLD")):
        assert [p["kind"] for p in decisions((decision, "continued", quote), doc=doc)["problems"]] == [], quote
        if decision.startswith("Held"):
            assert [p["kind"] for p in decisions((decision, "tabled", quote), doc=doc)["problems"]] == [], quote
    # A hold in a sentence isn't the mark; nor "Hold" that isn't in capitals, or a mark and the next one.
    for decision, quote in (("Held the hazardous waste policy for review.", "The committee will hold a hearing"),
                            ("Held the household hazardous waste policy for review.", "household hazardous waste policy"),
                            ("Held policy JLC for review.", "JLC: Hold")):
        assert "unsaid" in [p["kind"] for p in decisions((decision, "continued", quote), doc=doc)["problems"]], quote
    # Where the quote says another outcome, the decision is held back.
    for decision, quote in (("Held the Hold Harmless agreement for review.", "JLB: Hold Harmless agreement PASSED"),
                            ("Held policy JLA for review.", "JL: HOLD\n- JLA: Removed")):
        assert "outcome" in [p["kind"] for p in decisions((decision, "continued", quote), doc=doc)["problems"]], quote
    # Nor does the mark make a decision continued whose words don't say it was held or put off, or held for review.
    for decision in ("Reviewed policy JL.", "Held a hearing on policy JL.", "Held a hearing for policy JL.",
                     "Held a vote for policy JL and passed it."):
        assert "unsaid" in [p["kind"] for p in decisions((decision, "continued", "JL: HOLD"), doc=doc)["problems"]], decision
    # And one whose words start with a yes is held back.
    for decision in ("Approved policy JL.",):
        assert "outcome" in [p["kind"] for p in decisions((decision, "continued", "JL: HOLD"), doc=doc)["problems"]], decision
    # A policy's mark is that policy's: not another's, and a mark without a code isn't one that names a code.
    for decision, quote in (("Held policy JLCA for further review.", "JL: HOLD"),
                            ("Held policy JLCA for further review.", "HOLD")):
        assert "unsaid" in [p["kind"] for p in decisions((decision, "continued", quote), doc=doc)["problems"]], quote
    # Other lines that start with HOLD aren't the mark.
    other = doc + "HOLD PUBLIC HEARING ON ZONING AMENDMENT\nHOLD-HARMLESS AGREEMENT with the YMCA: approved 5-0\n"
    assert "unsaid" in [p["kind"] for p in decisions(("Held a public hearing for the zoning amendment.", "continued",
                                                      "HOLD PUBLIC HEARING ON ZONING AMENDMENT"), doc=other)["problems"]]
    assert "outcome" in [p["kind"] for p in decisions(("Held the YMCA agreement pending review.", "continued",
                                                       "HOLD-HARMLESS AGREEMENT with the YMCA: approved 5-0"), doc=other)["problems"]]
    # The subcommittee's other marks (2026's minutes).
    for quote in ("JL: HOLD", "JLCD: Hold for review by our nurses", "HOLD", "HOLD for now", "J-1.2: HOLD.", "IKB- HOLD",
                  "JIHA: HOLD", "JFABC: HOLD contingent on title", "JI: HOLD for questions about rights listed",
                  "IHCA:HOLD for “enrichment” language", "JJF and JJF-R: Hold for Business Office review"[11:],
                  "- HOLD for district advisement", "IJNDD- hold for review"):
        assert factcheck.HOLD_MARK.fullmatch(quote), quote
    for quote in ("hold a hearing", "household", "HOLD HARMLESS", "Hold Harmless Grant", "Motion to HOLD the item",
                  "TO HAVE AND TO HOLD", "THRESH HOLDS FOR", "Hold Item #10c CC Under Privilege", "hold", "Hold",
                  "JL: HOLD. JLA: PASSED", "on hold pending review", "Robert Millar/Annie Schneider:Hold- Belonging",
                  "JL: HOLD lifted, PASSED 5-0", "hold for two weeks then vote", "Hold for attic stock of carpet",
                  "HOLD-HARMLESS AGREEMENT", "HOLD PUBLIC HEARING ON ZONING AMENDMENT"):
        assert not factcheck.HOLD_MARK.fullmatch(quote), quote


def test_an_item_held_under_privilege_is_continued():
    # Worcester's City Council, 2026-11-24: a councilor's hold puts an item over to the next regular meeting.
    doc = ("Mayor Petty moved for a roll call vote to adopt item #10c CC. Order adopted on a roll call vote of \n"
           "11 Yeas and 0 Nays.\nHeld Under Privilege as Amended – King\n"
           "November 24, 2026 Journal of the City Council Page 16 of 39\n"
           "10c. FROM THE COMMITTEE ON MUNICIPAL AND LEGISLATIVE OPERATIONS - That the Rules of City Council be amended.\n"
           "Mayor Petty read the item.\nHeld Under Privilege – Rosen\n")
    for decision, quote in (("Held under privilege, as amended, the change to Rule 4's meeting time.",
                             "Held Under Privilege as Amended – King"),
                            ("Held the Rule 39 change under privilege.", "Held Under Privilege – Rosen")):
        assert anchor_problems_in(doc, (decision, "continued", quote)) == [], quote
        assert anchor_problems_in(doc, (decision, "tabled", quote)) == [], quote
    # A decision's words may abbreviate a street ("St.") before saying so.
    for decision in ("Held the signage request at Salisbury St. and Monadnock Rd. under privilege.",
                     "Held the request on Dr. Martin Luther King Jr. Blvd. under privilege."):
        assert anchor_problems_in(doc, (decision, "continued", "Held Under Privilege – Rosen")) == [], decision
    # A motion to hold, which can fail, isn't a hold: "Motion failed on a roll call vote of 3 Yeas and 8 Nays".
    moved = ("Councilor King then moved to Hold Item #10c CC Under Privilege.\nMayor Petty moved for a roll call vote "
             "on Councilor King's motion to Hold Item #10c CC Under Privilege. Motion failed on a roll call vote of "
             "3 Yeas and 8 Nays.\nMayor Petty moved for a roll call vote to adopt item #10c CC. Order adopted on a roll "
             "call vote of 11 Yeas and 0 Nays.\n")
    # The roll call on it is a motion of its own, past the hold's passage: read there all the same (went_on()), it's held back.
    assert "outcome" in [p["kind"] for p in decisions(("Councilor King moved to hold item 10c under privilege.", "continued",
                                                       "Councilor King then moved to Hold Item #10c CC Under Privilege."),
                                                      doc=moved)["problems"]]
    # Nor is the heading of the items held at the last meeting, taken up at this one.
    heading = "21. HELD UNDER PRIVILEGE\n21a. PETITION of Donald J. O'Neil on behalf of 416 Belmont St.\n"
    assert "unsaid" in [p["kind"] for p in decisions(("Held the 416 Belmont St. petition under privilege.", "continued",
                                                       "21. HELD UNDER PRIVILEGE\n21a."), doc=heading)["problems"]]
    # Nor a hold noted in brackets, its date cut off, or with its date abbreviated or in figures.
    for note in ("(Held Under Privilege - Petty", "Held Under Privilege - King Oct. 6, 2026",
                 "Held Under Privilege - King 10/6/2026"):
        assert "unsaid" in [p["kind"] for p in decisions(("Held the request under privilege.", "continued", note),
                                                          doc=COUNCIL + note + "\n")["problems"]], note
    # A quote that runs on into the page's header is still the hold.
    assert anchor_problems_in(doc, ("Held the Rule 4 change under privilege.", "continued",
                                    "Held Under Privilege as Amended – King\nNovember 24, 2026 Journal of the City Council")) == []
    # The heading quoted on one line, and an earlier hold quoted without its bracket or date, aren't this meeting's.
    held_before = (COUNCIL + "21. HELD UNDER PRIVILEGE\n21a. PETITION of Donald J. O'Neil on behalf of 416 Belmont St. "
                   "(Held Under Privilege - Bilotta November 10, 2026)\nReferred to Planning Board on a roll call vote "
                   "of 10 Yeas and 0 Nays\n8b. Tax classification regulations (Original submitted \nto City Council on "
                   "November 10, 2026 and Held Under Privilege - Petty\nNovember 17, 2026)\nPlaced on file.\n")
    for quote in ("21. HELD UNDER PRIVILEGE 21a. PETITION of Donald J. O'Neil", "Held Under Privilege - Bilotta",
                  "November 10, 2026 and Held Under Privilege - Petty"):
        assert "unsaid" in [p["kind"] for p in decisions(("Held the item under privilege.", "continued", quote),
                                                          doc=held_before)["problems"]], quote
    # Nor another item's hold that the quote runs on into, nor an earlier hold whose date runs onto the next line.
    assert "outcome" in [p["kind"] for p in decisions(("Held the Rule 39 change under privilege.", "continued",
                                                       "Order adopted on a roll call vote of \n11 Yeas and 0 Nays.\n"
                                                       "Held Under Privilege as Amended – King"), doc=doc)["problems"]]
    wrapped = COUNCIL + ("(Original submitted to City Council on November 10, 2026,\nHeld Under Privilege - Petty November\n"
                         "17, 2026)\nOrder adopted on a roll call vote of 11 Yeas and 0 Nays\n")
    assert "unsaid" in [p["kind"] for p in decisions(("Held the tax rate hearing under privilege.", "continued",
                                                       "Held Under Privilege - Petty November"), doc=wrapped)["problems"]]
    for line in ("Held Under Privilege - Petty And", "Held Under Privilege - Petty and", "Held Under Privilege - petty"):
        assert not factcheck.HELD_LINE.fullmatch(line), line
    for line in ("Held Under Privilege – Mero-Carlson", "Held Under Privilege – Martinez", "Held Under Privilege - Mayor Petty",
                 "Held Under Privilege - Novak", "Held Under Privilege - Augustine"):
        assert factcheck.HELD_LINE.fullmatch(line), line
    for line in ("Held Under Privilege - Petty Nov.", "Held Under Privilege - Petty Sept", "Held Under Privilege - May"):
        assert not factcheck.HELD_LINE.fullmatch(line), line
    # A hold noted with its date is an earlier meeting's, not this one's.
    earlier = ("Request City Manager conduct an equity audit of all city departments every five (5) years. "
               "(Held Under Privilege - Mero-Carlson \nDecember 10, 2024 and Tabled - Nguyen January 7, 2025)\n")
    assert [p["kind"] for p in decisions(("Held the equity audit request under privilege.", "continued",
                                          "(Held Under Privilege - Mero-Carlson \nDecember 10, 2024"), doc=earlier)["problems"]
            if p["kind"] == "unsaid"] == ["unsaid"]


def test_an_item_sent_on_to_the_full_board_is_referred():
    # Wallingford's Board of Education committees.
    doc = ("5.1. Proposed Addition of Second Read (New): Bylaw 9222 - Removal of Board Officers. The committee "
           "discussed it. This Bylaw will move forward to the full board for consent at their next Board of "
           "Education Meeting.")
    entry = ("Moved proposed new Bylaw 9222, Removal of Board Officers, forward for consent at the next meeting.", "referred",
             "Proposed Addition of Second Read (New): Bylaw 9222 - Removal of Board Officers ... This Bylaw will move "
             "forward to the full board for consent at their next Board of Education Meeting.")
    assert [(p["entry"], p["kind"]) for p in decisions(entry, doc=doc)["problems"]] == []


def test_a_not_in_a_condition_isnt_a_no():
    # Nashua's Business and Industrial Development Authority: a three-part motion, approved.
    doc = ("Rhum Bar: A three-part Motion was made by Dawn: 1. Motion to Accept a one-time payment IF it satisfies 100% "
           "of the owed principal; 2. If not, a counteroffer is to be made to the borrower; 3. if that is not accepted "
           "by the borrower, proceed with the scheduled payment plan. Motion was seconded by Christine; all in favor; approved.")
    entry = ("Approved a three-part motion for the Rhum Bar loan: accept a one-time payment if it satisfies 100% of the "
             "owed principal; if not, make a counteroffer; if that is not accepted, proceed with the payment plan.",
             "approved", "Rhum Bar: A three-part Motion was made by Dawn: ... Motion was seconded by Christine; all in favor; approved.")
    assert [(p["entry"], p["kind"]) for p in decisions(entry, doc=doc)["problems"]] == []
    # Outside a condition, a "not" still says no.
    assert factcheck.says_no("The board did not approve the payment plan.")
    assert not factcheck.says_no("If the payment is not accepted, the plan proceeds.")


def test_a_figure_of_the_order_a_vote_adopted_is_near_its_quote():
    # Salem's City Council: the order's total after the vote that adopted it.
    doc = ("The following order from the Mayor was adopted by a Roll Call Vote of 10-0-1. ORDERED Per MGL Chapter 44 "
           "Section 64 which allows for a municipality to pay for prior fiscal year invoices. "
           + "Department Vendor Amount IT Department AT&T FirstNet $ 317.71 " * 6 + "TOTAL: $9117.71")
    entry = ("Approved paying $9,117.71 in prior-year invoices, 10-0-1.", "approved",
             "The following order from the Mayor was adopted by a Roll Call Vote of 10-0-1.")
    assert [(p["entry"], p["kind"]) for p in decisions(entry, doc=doc)["problems"]] == []


def test_an_ordinal_run_into_the_next_word_is_a_date():
    assert (3, 17, None) in factcheck.document_dates("A motion to approve the March 17thmeeting minutes was made")


def test_older_summaries_without_evidence_are_checked_as_before():
    record = {"kind": "minutes", "headline": "", "summary": "", "decisions": [text for text, _, _ in RIGHT]}
    assert factcheck.check(record, "minutes", [COUNCIL])["result"] == "ok"


def test_what_fails_its_anchor_isnt_shown():
    record = {"kind": "minutes", "headline": "", "summary": "",
              "decisions": ["Approved $8,000 for the Senior Center roof, 4-7.", RIGHT[1][0]],
              "decision_evidence": [{"outcome": "approved", "quote": "The motion did not carry, 4 yeas, 7 nays."},
                                    {"outcome": "approved", "quote": RIGHT[1][2]}]}
    record["fact_check"] = factcheck.check(record, "minutes", [COUNCIL])
    shown = factcheck.shown(record, record, "minutes")
    assert shown["decisions"] == [RIGHT[1][0]] and shown["not_shown"] == 1


def test_what_the_real_model_wrote_on_the_test_set():
    """Cases from the first run of the minutes prompt against the real model (2026-10-03), each a right
    decision the check held back until it was fixed."""
    # Malden: the model quotes a roll call as the page shows it; the PDF's text has the count after the names.
    doc = ("A motion was made by Councillor Sica, seconded by Councillor Colon Hayes, that the Order be tabled. "
           "The motion failed by the following vote:\nYea: Colon Hayes, Sica and Winslow3 - \n"
           "Nay: Condon, Crowe, Linehan, McDonald, O'Malley, Simonelli, Taylor and Luong8 - ")
    quote = ("A motion was made by Councillor Sica, seconded by Councillor Colon Hayes, that the Order be tabled. "
             "The motion failed by the following vote:\nYea: 3 - Colon Hayes, Sica and Winslow\n"
             "Nay: 8 - Condon, Crowe, Linehan, McDonald, O'Malley, Simonelli, Taylor and Luong")
    assert decisions(("A motion to table the Order failed, 3-8.", "denied", quote), doc=doc)["result"] == "ok"
    # But not the quote's first words with something else after them.
    made_up = quote.split("The motion")[0] + "The motion carried unanimously by the following vote: Yea: 11"
    assert decisions(("Tabled the Order.", "tabled", made_up), doc=doc)["result"] == "failed"
    # Gloucester: "if they fail" is about the plants, not the motion.
    doc = ("Co-Chair Jackson moved to approve RCOC 028-2772 498 Washington Street; with a continuing condition that "
           "plants must be replaced if they fail within the next year. Member Cook seconded and was approved.")
    assert decisions(("Approved RCOC 028-2772 498 Washington Street.", "approved", doc), doc=doc)["result"] == "ok"
    # Deferred, and re-committed.
    doc = "3. Mr. Falcetano's request. Decision deferred to the August 13 meeting. It was re-committed back to the Housing Committee."
    assert decisions(("Deferred the request to the August 13 meeting.", "continued",
                      "Decision deferred to the August 13 meeting."), doc=doc)["result"] == "ok"
    assert decisions(("Re-committed the request to the Housing Committee.", "referred",
                      "It was re-committed back to the Housing Committee."), doc=doc)["result"] == "ok"
    # Beverly: a committee holding an item.
    doc = "Order #088-Transfer of $241,250 for union negotiations. Recommend the Council to hold (3-0). Hold."
    assert decisions(("Held Order #088 in the Finance and Property Committee, 3-0.", "tabled",
                      "Order #088-Transfer of $241,250 for union negotiations. Recommend the Council to hold (3-0)."),
                     doc=doc)["result"] == "ok"
    # Lawrence: "Withdrew" isn't anyone's name.
    doc = "There was no discussion on this Motion and it PASSED by a Unanimous Voice Vote DOC #348/19 MOTION TO WITHDRAW PASSED"
    assert decisions(("Withdrew DOC #348/19.", "withdrawn", "DOC #348/19 MOTION TO WITHDRAW PASSED"), doc=doc)["result"] == "ok"
    # The model's own words say how it ended: "Rejected a motion", a motion that "failed" seven words on.
    doc = "Aldermen Kantor and Sapienza voted yea. The motion failed. June 4th Doug motions, Leora seconds. Motion fails."
    assert decisions(("Rejected a motion to pass the school budget, 2-11.", "denied",
                      "Aldermen Kantor and Sapienza voted yea. The motion failed."),
                     ("Motion to approve the June 4, 2026 minutes failed.", "denied",
                      "June 4th Doug motions, Leora seconds. Motion fails."), doc=doc)["result"] == "ok"


def test_an_other_outcome_that_reads_as_passing_where_the_motion_failed_fails():
    # Said failed in the decision's own words, "other" is only a label: shown as it is.
    assert anchor_problems(("Motion to table Order 200-26 failed, 3-8.", "other",
                            "that the Order be tabled. The motion failed by a vote of 3-8.")) == []
    # Read as passing, where the minutes say it failed.
    assert anchor_problems(("Tabled Order 200-26 on an executive session.", "other",
                            "that the Order be tabled. The motion failed by a vote of 3-8.")) == [(1, "outcome")]
    # "Other" where the motion carried isn't checked: it has no words of its own.
    assert anchor_problems(("Took up Order 201-26 on $175,000 for Public Works Salaries.", "other",
                            "201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.")) == []


def headline_problems(headline, *entries):
    record = {"kind": "minutes", "headline": headline, "summary": "",
              "decisions": [text for text, _, _ in entries],
              "decision_evidence": [{"outcome": outcome, "quote": quote} for _, outcome, quote in entries]}
    return [p["what"] for p in factcheck.check(record, "minutes", [COUNCIL])["problems"]
            if p["field"] == "headline" and p["kind"] == "outcome"]


def test_a_headline_that_turns_its_decision_round_fails():
    roof, transfer = RIGHT[3], RIGHT[1]
    assert headline_problems("Approved $8,000 for the Senior Center roof", roof, transfer) \
        == ["Approved $8,000 for the Senior Center roof: says yes, but the decision was denied"]
    assert headline_problems("Rejected the $175,000 Public Works Salaries transfer", roof, transfer) \
        == ["Rejected the $175,000 Public Works Salaries transfer: says no, but the decision was approved"]
    # Right either way, and each clause of a headline about two decisions on its own.
    assert headline_problems("Turned down $8,000 for the Senior Center roof", roof, transfer) == []
    assert headline_problems("Rejected $8,000 for the Senior Center roof and approved $175,000 for Public Works "
                             "Salaries", roof, transfer) == []
    assert headline_problems("Approved $8,000 for the Senior Center roof; approved the $175,000 transfer for Public "
                             "Works Salaries", roof, transfer) \
        == ["Approved $8,000 for the Senior Center roof: says yes, but the decision was denied"]
    # Not about any one decision, or saying neither: not checked.
    assert headline_problems("Approved the consent agenda", roof, transfer) == []
    assert headline_problems("Council met on the Senior Center roof", roof, transfer) == []


def test_a_headline_turned_round_isnt_shown():
    record = {"kind": "minutes", "headline": "Approved $8,000 for the Senior Center roof", "summary": "",
              "decisions": [RIGHT[3][0]], "decision_evidence": [{"outcome": RIGHT[3][1], "quote": RIGHT[3][2]}]}
    record["fact_check"] = factcheck.check(record, "minutes", [COUNCIL])
    assert record["fact_check"]["result"] == "failed"
    shown = factcheck.shown(record, record, "minutes")
    assert shown["headline"] == "" and shown["decisions"] == [RIGHT[3][0]]


# ---- How the motion ended, read after the quote -------------------------------------

REVERSED = """CITY COUNCIL MINUTES October 6, 2026
Item 4. Motion by Councilor Jones, seconded by Councilor Smith, to approve the Elm Street site plan as presented.
Discussion followed. The motion failed 2-3.
Item 5. Motion to accept the minutes of September 29. The motion carried unanimously.
""" + "Attendance: Jones, Smith, Brown, Lee, Ortiz.\n" * 3
ELM = "Motion by Councilor Jones, seconded by Councilor Smith, to approve the Elm Street site plan as presented."


def test_a_vote_reversed_after_its_quote_is_caught():
    """A decision that says approved, 5-0, on Councilor Smith's motion, where the minutes, right after
    the quoted motion, say it failed 2-3 on Councilor Jones's: once passed as right in every part."""
    record = {"headline": "Council approves Elm Street plan", "summary": "The council approved the Elm Street site plan.",
              "decisions": ["Approved the Elm Street site plan, 5-0, on a motion by Councilor Smith."],
              "decision_evidence": [{"quote": ELM, "outcome": "approved"}]}
    record["fact_check"] = factcheck.check(record, "minutes", [REVERSED])
    assert record["fact_check"]["result"] == "failed"
    found = {(p["field"], p["kind"]) for p in record["fact_check"]["problems"]}
    assert found == {("decisions", "outcome"), ("decisions", "tally"), ("decisions", "mover"), ("headline", "outcome"),
                     ("summary", "outcome")}
    shown = factcheck.shown(record, record, "minutes")
    assert shown["decisions"] == [] and shown["not_shown"] == 1
    assert shown["headline"] == "" and shown["summary"] == ""


def outcome_problems(decision, outcome, quote, doc):
    return [p["what"] for p in decisions((decision, outcome, quote), doc=doc)["problems"] if p["kind"] == "outcome"]


def test_how_the_motion_ended_is_read_after_the_quote():
    assert outcome_problems("Approved the Elm Street site plan.", "approved", ELM, REVERSED) \
        == ["approved, but the minutes say the motion didn't carry: motion failed 2-3."]
    # Tabled, referred, and the others that say what happened: the same.
    doc = REVERSED.replace("to approve the Elm Street", "to table the Elm Street")
    assert outcome_problems("Tabled the Elm Street site plan.", "tabled", ELM.replace("approve", "table"), doc)
    # A motion that died for lack of a second, or one the minutes say was denied.
    for ended in ("The motion died for lack of a second.", "No second. Request denied.", "Action: Failed",
                  "Vote: 2-3."):
        doc = REVERSED.replace("Discussion followed. The motion failed 2-3.", ended)
        assert outcome_problems("Approved the Elm Street site plan.", "approved", ELM, doc), ended
    # Carried, it's right; and so is a denial where it failed.
    carried = REVERSED.replace("The motion failed 2-3.", "The motion carried 3-2.")
    assert outcome_problems("Approved the Elm Street site plan, 3-2.", "approved", ELM, carried) == []
    assert outcome_problems("Rejected the Elm Street site plan, 2-3.", "denied", ELM, REVERSED) == []


def test_only_this_motion_s_result_is_read():
    # The next item's result isn't this one's: the passage stops at the next item's heading ...
    doc = ("6. Motion to accept the Oak Street report.\nIt was discussed at length.\n"
           "7. Motion by Councilor Lee to approve the Pine Street plan. The motion failed 1-4.\n")
    assert outcome_problems("Accepted the Oak Street report.", "approved", "Motion to accept the Oak Street report.", doc) == []
    # ... or at the next motion (an amendment that failed isn't the main motion) ...
    doc = ("Motion by Councilor Lee to approve the Pine Street plan. Councilor Ortiz moved to amend it; "
           "the amendment failed 1-4. The main motion carried 4-1.")
    assert outcome_problems("Approved the Pine Street plan, 4-1.", "approved",
                            "Motion by Councilor Lee to approve the Pine Street plan.", doc) == []
    # ... and the first result is the motion's: a reconsideration that failed after it doesn't count.
    doc = "Motion to approve the Pine Street plan. Motion carried 4-1. Reconsideration failed 1-4."
    assert outcome_problems("Approved the Pine Street plan, 4-1.", "approved", "Motion to approve the Pine Street plan.", doc) == []
    # Nashua restates the motion as its result: "MOTION TO DENY CARRIED" isn't another motion.
    doc = "MOTION by Mr. Minkarah to deny the use variance. SECONDED by Mr. Boucher. MOTION TO DENY CARRIED 4-1."
    assert outcome_problems("Denied the use variance, 4-1.", "denied", "MOTION by Mr. Minkarah to deny the use variance.",
                            doc) == []
    # Lowell's "no second needed" is no failure; nor is a line number inside a count (Beverly's "carries (4-\n42 0)").
    doc = "Request of Ward 3 to refer the matter to the City Manager, no second needed, referred to City Manager."
    assert outcome_problems("Referred the matter to the City Manager.", "referred", "Request of Ward 3 to refer the matter",
                            doc) == []
    doc = "Motion to accept the minutes. Bartley seconds. Motion carries (4-\n42 0)."
    assert outcome_problems("Accepted the minutes.", "approved", "Motion to accept the minutes.", doc) == []


def test_an_approved_decision_whose_minutes_dont_say_how_it_ended_is_listed_not_held_back():
    doc = "Councilor Carson moved staff recommendation on the sale of 45 Allen Street. Seconded by Councilor Faloon.\n"
    result = decisions(("Moved staff recommendation on the sale of 45 Allen Street.", "approved",
                        "Councilor Carson moved staff recommendation on the sale of 45 Allen Street."), doc=doc)
    assert [p["kind"] for p in result["problems"]] == ["unanchored"] and result["result"] == "ok"
    # Said in words the check reads, it isn't listed.
    result = decisions(("Approved the minutes.", "approved", "Motion to approve the minutes. All members present voted in favor."),
                       doc="Motion to approve the minutes. All members present voted in favor.")
    assert result["problems"] == []


def tally_problems(decision, quote, doc):
    return [p["what"] for p in decisions((decision, "approved", quote), doc=doc)["problems"] if p["kind"] == "tally"]


def test_a_vote_count_is_looked_for_near_its_quote():
    # 5-0 isn't in Item 4's passage, nor is "unanimously": Item 5's.
    assert tally_problems("Approved the Elm Street site plan, 5-0.", ELM, REVERSED) == ["5-0"]
    assert tally_problems("Accepted the September 29 minutes, 5-0.", "Motion to accept the minutes of September 29.",
                          REVERSED) == []
    # A count with its abstentions, or without them; not another abstention.
    doc = "Motion to approve the plan. The motion passed 5-0-1."
    assert tally_problems("Approved the plan, 5-0-1.", "Motion to approve the plan.", doc) == []
    assert tally_problems("Approved the plan, 5-0.", "Motion to approve the plan.", doc) == []
    assert tally_problems("Approved the plan, 5-0-2.", "Motion to approve the plan.", doc) == ["5-0-2"]
    # An address or a paper's number isn't a vote count.
    doc = "Motion to approve the waivers for 3-13 Putnam Street. MOTION CARRIED 6-0."
    assert tally_problems("Approved waivers for 3-13 Putnam Street, 6-0.", "Motion to approve the waivers", doc) == []
    # Left out of the text, as a count the minutes don't give: not failed.
    record = {"kind": "minutes", "headline": "", "summary": "", "decisions": ["Approved the Elm Street site plan, 5-0."],
              "decision_evidence": [{"quote": ELM.replace("Councilor Smith", "Councilor Lee"), "outcome": "approved"}]}
    doc = REVERSED.replace("Councilor Smith", "Councilor Lee").replace("The motion failed 2-3.", "Motion carried.")
    record["fact_check"] = factcheck.check(record, "minutes", [doc])
    assert record["fact_check"]["result"] == "ok"
    assert factcheck.shown(record, record, "minutes")["decisions"] == ["Approved the Elm Street site plan."]


def mover_problems(decision, quote, doc):
    return [p["what"] for p in decisions((decision, "approved", quote), doc=doc)["problems"] if p["kind"] == "mover"]


def test_who_moved_and_seconded_is_who_the_minutes_say():
    doc = REVERSED.replace("The motion failed 2-3.", "The motion carried 3-2.")
    assert mover_problems("Approved the Elm Street site plan on a motion by Councilor Smith.", ELM, doc) \
        == ["moved by Councilor Smith, but the minutes say Councilor Jones"]
    assert mover_problems("Approved the Elm Street site plan (motion by Councilor Jones, seconded by Councilor Brown).",
                          ELM, doc) == ["seconded by Councilor Brown, but the minutes say Councilor Smith"]
    assert mover_problems("Approved the Elm Street site plan (motion by Councilor Jones, seconded by Councilor Smith).",
                          ELM, doc) == []
    # Before the quote, in capitals, or after the name ("Bob made a motion, Maggie seconded").
    doc = "MOTION BY ALDERMAN O’BRIEN TO RECOMMEND FINAL PASSAGE. MOTION CARRIED."
    assert mover_problems("Recommended final passage on a motion by Alderman O'Brien.", "TO RECOMMEND FINAL PASSAGE", doc) == []
    assert mover_problems("Recommended final passage on a motion by Alderman Wood.", "TO RECOMMEND FINAL PASSAGE", doc)
    doc = "Approved GLO.1420 as historically significant. Bob made a motion, Maggie seconded, all in favor."
    assert mover_problems("Approved GLO.1420; motion by Bob, seconded by Maggie.", "Approved GLO.1420 as historically significant.",
                          doc) == []
    # Initials can't be compared: Burlington's "AS moves to approve".
    doc = "AS moves to approve the nomination. MB seconds. All in favor."
    assert mover_problems("Approved the nomination on a motion by Alison Smith.", "AS moves to approve the nomination.", doc) == []


def summary_problems(summary, *entries, doc=COUNCIL):
    record = {"kind": "minutes", "headline": "", "summary": summary,
              "decisions": [text for text, _, _ in entries],
              "decision_evidence": [{"outcome": outcome, "quote": quote} for _, outcome, quote in entries]}
    return [p["what"] for p in factcheck.check(record, "minutes", [doc])["problems"] if p["field"] == "summary"]


def test_a_summary_sentence_that_turns_its_decision_round_fails():
    roof, transfer = RIGHT[3], RIGHT[1]
    assert summary_problems("The council approved $8,000 for the Senior Center roof. It also moved $175,000 to Public "
                            "Works Salaries.", roof, transfer) \
        == ["The council approved $8,000 for the Senior Center roof: says yes, but the decision was denied"]
    assert summary_problems("The council rejected $8,000 for the Senior Center roof and approved $175,000 for Public "
                            "Works Salaries.", roof, transfer) == []
    # A motion named for what it would have done isn't a yes; a decision whose own words say "not" can't be
    # held to a clause either way.
    assert summary_problems("Members voted down a motion to adopt $8,000 for the Senior Center roof.", roof) == []
    no_objection = ("Voted that the Council does not object to the $175,000 transfer to Public Works Salaries.", "approved",
                    transfer[2])
    assert summary_problems("The council voted not to object to the $175,000 Public Works Salaries transfer.", no_objection) == []
    # The sentence that fails isn't shown; the rest of the summary is.
    record = {"kind": "minutes", "headline": "", "summary": "The council approved $8,000 for the Senior Center roof, 4-7. "
              "It also moved $175,000 to Public Works Salaries.", "decisions": [roof[0]],
              "decision_evidence": [{"outcome": roof[1], "quote": roof[2]}]}
    record["fact_check"] = factcheck.check(record, "minutes", [COUNCIL])
    assert factcheck.shown(record, record, "minutes")["summary"] == "It also moved $175,000 to Public Works Salaries."


def test_what_s_only_noted_is_shown_where_another_decision_failed():
    away = ("Approved $2,500 for Public Works Salaries (Order 201-26).", "approved",
            "201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.")
    record = {"kind": "minutes", "headline": "", "summary": "", "decisions": [away[0]],
              "decision_evidence": [{"outcome": away[1], "quote": away[2]}]}
    record["fact_check"] = factcheck.check(record, "minutes", [COUNCIL])
    assert [p["kind"] for p in record["fact_check"]["problems"]] == ["away"] and record["fact_check"]["result"] == "ok"
    assert factcheck.shown(record, record, "minutes")["decisions"] == [away[0]]
    # With a decision the minutes contradict, the summary fails: that decision isn't shown, and the one only
    # noted still is, as it was.
    record["decisions"].append("Approved $8,000 for the Senior Center roof, 4-7.")
    record["decision_evidence"].append({"outcome": "approved", "quote": "The motion did not carry, 4 yeas, 7 nays."})
    record["fact_check"] = factcheck.check(record, "minutes", [COUNCIL])
    assert record["fact_check"]["result"] == "failed"
    shown = factcheck.shown(record, record, "minutes")
    assert shown["decisions"] == [away[0]] and shown["not_shown"] == 1
    assert shown["decision_outcomes"] == ["approved"]


def test_one_failed_decision_hides_only_itself():
    # Gloucester's City Council, 2026-10-27, from its recording: the grant's quote reorders the motion's words
    # (decision 4, "quote"); the appointment and the consent agenda don't say how their motions ended near the
    # quote (1 and 2, "unanchored"), and the tax factor's "7 opposed" is "seven" in the transcript (7, "away").
    # The transcript bears out all four votes; only the grant's isn't shown.
    fixture = json.loads((FIXTURES / "factcheck_gloucester_council.json").read_text(encoding="utf-8"))
    record = fixture["record"]
    fc = record["fact_check"]
    assert fc["result"] == "failed"
    assert sorted((p["entry"], p["kind"]) for p in fc["problems"]) == [
        (1, "unanchored"), (2, "unanchored"), (4, "quote"), (7, "away"), (8, "tally")]
    shown = factcheck.shown(record, record, "recording")
    decisions = record["decisions"]
    assert shown["decisions"] == [*decisions[:3], *decisions[4:7], "Approved a residential tax factor of 0.9973, a 1.03 "
                                  "shift to commercial and industrial property, for fiscal 2027.", decisions[8]]
    assert shown["not_shown"] == 1
    # The decisions shown are as they'd be if the summary had passed (the same vote count taken out).
    passed = {**record, "decisions": [d for i, d in enumerate(record["decisions"]) if i != 3],
              "fact_check": {**fc, "result": "ok", "problems": [
                  {**p, "entry": p["entry"] - (p["entry"] > 4)} for p in fc["problems"] if p["entry"] != 4]}}
    for field in ("decision_titles", "decision_main", "decision_topics"):
        passed[field] = [v for i, v in enumerate(record[field]) if i != 3]
    passed["decision_evidence"] = [e for i, e in enumerate(record["decision_evidence"]) if i != 3]
    as_passed = factcheck.shown(passed, passed, "recording")
    for field in ("decisions", "decision_outcomes", "decision_titles", "decision_main", "decision_topics"):
        assert shown[field] == as_passed[field], field
    # The headline and the summary have no problems of their own, and are shown whole.
    assert shown["headline"] == record["headline"] and shown["summary"] == record["summary"]
    # The Spanish page loses the same decision.
    spanish = factcheck.shown({**record, **fixture["es"]}, record, "recording")
    es = fixture["es"]["decisions"]
    assert len(spanish["decisions"]) == 8 and spanish["not_shown"] == 1
    assert spanish["decisions"][:6] == [*es[:3], *es[4:7]]


def test_a_vote_count_left_out_of_a_decision_is_left_out_of_its_translation():
    # Gloucester's tax factor (decision 8): "8 to 0 with 1 opposed" in English, "8 a 0, con 1 en contra" in Spanish.
    fixture = json.loads((FIXTURES / "factcheck_gloucester_council.json").read_text(encoding="utf-8"))
    record, es = fixture["record"], fixture["es"]["decisions"]
    spanish = factcheck.shown({**record, **fixture["es"]}, record, "recording", lang="es")
    assert spanish["decisions"][6] == ("Se aprobó un factor residencial de 0.9973, con un cambio de 1.03 hacia la propiedad "
                                       "comercial e industrial, para el año fiscal 2027.")
    # The decisions with no problem of their own keep their counts.
    assert spanish["decisions"] == [*es[:3], *es[4:7], spanish["decisions"][6], es[8]]
    # The language is the one being built, by default.
    with i18n.use("es"):
        assert factcheck.shown({**record, **fixture["es"]}, record, "recording") == spanish


def test_a_vote_count_is_found_as_a_translation_writes_it():
    found = lambda text, tally, lang="es": factcheck.written_count(text, tally, lang)  # noqa: E731
    assert found("Se aprobó el plan, 8 a 0, con 1 en contra.", "8 to 0 with 1 opposed") == "8 a 0, con 1 en contra"
    assert found("Se aprobó el plan, 8-0 con un voto en contra.", "8 to 0, one opposed") == "8-0 con un voto en contra"
    assert found("Se aprobó el plan por 5 a 0.", "5-0") == "5 a 0"
    assert found("Se aprobó el plan (4–1).", "4-1") == "4–1"
    assert found("Se aprobó el plan, 5-0-1.", "5-0-1") == "5-0-1"
    # Not other numbers, nor the same ones in another count.
    assert found("Se aprobó, 8 a 0, con 2 en contra.", "8 to 0 with 1 opposed") is None
    assert found("Un plan de 5 a 10 años, 5-1.", "5-1") == "5-1"
    assert found("Un plan de 5 a 10 años.", "5-1") is None
    assert found("Informe 2025-03, aprobado 5 a 0.", "5-0") == "5 a 0" and found("Aprobado por 15-1.", "5-1") is None
    assert found("Redujo de 4 a 1 los carriles, aprobado 4–1.", "4-1") == "4–1"
    assert found("Aprobado por 8 votos a 0.", "8-0") == "8 votos a 0"
    assert found("Aprobado 8 a 0 y uno se opuso.", "8 to 0, 1 against") == "8 a 0 y uno se opuso"
    assert found("Se aprobó, 8 a 0-1, con 1 en contra.", "8 to 0 with 1 opposed") is None
    # A language with no words for a count of its own: its count in figures only.
    assert found("Approuvé, 5–0.", "5-0", "fr") == "5–0" and found("Approuvé, 8 à 0, 1 contre.", "8 to 0, 1 against", "fr") is None
    # Each language a site can be built in has its words for a count.
    assert set(i18n.LANGUAGES) <= set(factcheck.COUNT_WORDS)
    for lang in i18n.LANGUAGES:
        assert len(factcheck.COUNT_WORDS[lang]["numbers"]) == len(factcheck.COUNT_WORDS["en"]["numbers"]), lang
    # And its summary's text is shown without the count, as the English is.
    record = {"kind": "minutes", "headline": "Plan", "summary": "", "decisions": ["Approved the plan, 8 to 0, one opposed."],
              "fact_check": {"result": "ok", "source": "pdf", "problems": [
                  {"field": "decisions", "entry": 1, "kind": "tally", "what": "8 to 0, one opposed"}]}}
    translation = {**record, "headline": "El plan", "decisions": ["Se aprobó el plan, 8 a 0, con uno en contra."]}
    assert factcheck.shown(record, record, "minutes")["decisions"] == ["Approved the plan."]
    assert factcheck.shown(translation, record, "minutes", lang="es")["decisions"] == ["Se aprobó el plan."]


def test_a_vote_count_is_left_out_whole():
    # Not the end of an item's number, nor the start of a longer count.
    assert factcheck.without_tally("Items 15-1 and 15-2 approved 5-1.", "5-1") == "Items 15-1 and 15-2 approved."
    assert factcheck.without_tally("Approved by a vote of 5-10, 5-1.", "5-1") == "Approved by a vote of 5-10."
    # Before a colon too.
    assert factcheck.without_tally("Se aprobó, 8 a 0, con 1 en contra: el plan.", "8 a 0, con 1 en contra") == "Se aprobó: el plan."


def test_names_however_the_document_writes_them():
    doc = "Motion by ALDERMAN O’BRIEN, seconded by Councillor Colon Hayes. Present: McCallum, Sanchez Parkinson."
    for text in ("Alderman O'Brien and Councillor Colon Hayes spoke.", "McCallum and Sanchez-Parkinson spoke."):
        assert problems(text, doc) == [], text
    # A name that's an ordinary word, after a title, is looked for too.
    assert problems("Councilor Hall spoke.", doc) == [("name", "Hall")]
    assert problems("McCallister spoke.", doc) == [("name", "McCallister")]


# A Legistar report's text, as its PDF has it: each label after its line's value ("RESULT: ACCEPTED" on the page).
LEGISTAR = """1. Approval of the Minutes of the Public Health and Public Safety Committee
Meeting of July 1, 2026.
Committee
Minutes
(ID # 26-1212)
ACCEPTEDRESULT:
Ward Four City Councilor Clingan and Ward One City
Councilor McLaughlin
AYE:
City Councilor At Large StrezoABSENT:
2. Director of Emergency Management conveying the 2025-2026 Cummings
School Winter Warming Center After Action Report and Improvement Plan.
Officer's
Communication
(ID # 26-1339)
Chair McLaughlin noted the center was open for 112 nights and asked for a later update.
KEPT IN COMMITTEERESULT:
3. Pedestrian and Transit Advisory Committee submitting comments re: bus network redesign.
Public
Communication
(ID # 26-1210)
PLACED ON FILE AND SENT FOR DISCUSSIONRESULT:
Traffic and Parking CommitteeFOLLOWUP:
"""


def test_a_legistar_report_is_read_in_the_pages_order():
    def legistar(*entries):
        found = decisions(*entries, doc=LEGISTAR)
        return [(p["entry"], p["kind"]) for p in found["problems"] if p["kind"] in ("quote", "outcome", "unsaid")]
    assert legistar(("Accepted the minutes of the July 1, 2026 meeting.", "approved",
                     "Approval of the Minutes of the Public Health and Public Safety Committee Meeting of July 1, "
                     "2026. ... RESULT: ACCEPTED")) == []
    # Kept in committee, given continued; and the item and its result joined without "...".
    assert legistar(("Kept in committee the Warming Center's after action report.", "continued",
                     "Director of Emergency Management conveying the 2025-2026 Cummings School Winter Warming Center "
                     "After Action Report and Improvement Plan. RESULT: KEPT IN COMMITTEE")) == []
    assert legistar(("Placed on file and sent for discussion to the Traffic and Parking Committee the bus network "
                     "comments.", "referred",
                     "Pedestrian and Transit Advisory Committee submitting comments re: bus network redesign. ... "
                     "RESULT: PLACED ON FILE AND SENT FOR DISCUSSION FOLLOWUP: Traffic and Parking Committee")) == []
    # A result the minutes don't give is still not found.
    assert legistar(("Approved the Warming Center's after action report.", "approved",
                     "Director of Emergency Management conveying the 2025-2026 Cummings School Winter Warming Center "
                     "After Action Report and Improvement Plan. RESULT: APPROVED")) == [(1, "quote")]
    # The page's text keeps its length, so a quote's page is where it was.
    assert factcheck.LABEL_AFTER.sub(r"\2:\1", LEGISTAR).__len__() == len(LEGISTAR)


def test_sentences_joined_without_an_ellipsis_are_found_in_order():
    # Each sentence must be in the minutes, in order: one from elsewhere, or out of order, isn't found.
    entry = ("Placed on file the bus network comments.", "other",
             "Pedestrian and Transit Advisory Committee submitting comments re: bus network redesign. "
             "Chair McLaughlin noted the center was open for 112 nights and asked for a later update.")
    assert [(p["entry"], p["kind"]) for p in decisions(entry, doc=LEGISTAR)["problems"] if p["kind"] == "quote"] \
        == [(1, "quote")]


def test_a_pdfs_ligatures_and_accents_are_read_as_written():
    doc = ("6. Motion to waive the ﬁrst reading by Erika Reinfeld second by Aaron Olapade- 6/1\n"
           "7. Citation commending Ramón Bueno for his commitment to climate action. Approved.\n")
    assert anchor_problems_in(doc, ("Waived the first reading, 6-1.", "approved",
                                    "Motion to waive the first reading by Erika Reinfeld second by Aaron Olapade- 6/1"),
                              ("Approved a citation commending Ramón Bueno.", "approved",
                               "Citation commending Ramón Bueno for his commitment to climate action. Approved.")) == []
    assert check("Officers waived the first reading.", doc="The Ofﬁcers waived the ﬁrst reading of the policy, "
                 "as the board's bylaws allow for any policy.")["result"] == "ok"


def anchor_problems_in(doc, *entries):
    return [(p["entry"], p["kind"]) for p in decisions(*entries, doc=doc)["problems"]
            if p["kind"] in ("quote", "away", "outcome", "unsaid")]


def test_outcomes_in_the_minutes_own_words():
    for decision, outcome, quote in (
        ("Continued the OPEB review to November 5, 2026.", "continued",
         "Memorandum from the City Auditor on the OPEB Valuation Reports (cont. to November 5, 2026)"),
        ("Continued the matter to the next meeting.", "continued",
         "In City Council, C. Liang requested matter be put over to next meeting. No objections."),
        ("Put policy JJA on hold for curriculum language review.", "continued", 'JJA: Hold for "curriculum language"'),
        ("Continued the hearing to October 26, 2026.", "continued",
         "a motion that was approved by a voice vote to recess the hearing until a date certain of Monday, October 26, 2026."),
        ("Continued policy C2 to the next meeting.", "continued", "We will come back to this next time, only a first read."),
        ("Referred Resolution R-26-049 to the Personnel/Administrative Affairs Committee.", "referred",
         "Given its first reading, assigned to the PERSONNEL/ADMINISTRATIVE AFFAIRS COMMITTEE, by President Wilshire"),
        ("Sent the cafeteria reports to the full Board.", "referred",
         "The consensus of the Operations Committee was to send the Cafeteria Reports (4.2) to the full Board for approval."),
        ("Rejected the bid for the Bridge St. Bridge Rehab project.", "denied",
         "To formally reject the received bid for the Bridge St. Bridge Rehab project and rebid the project."),
    ):
        assert anchor_problems_in(quote + "\n", (decision, outcome, quote)) == [], (decision, quote)


def test_a_page_of_glyph_numbers_has_no_text_to_check():
    glyphs = "/i255\n/1/2/3/4/i255/5/i255/6/i255\n/7/8/9/10/i255/12/13/i255/14/12/15/16/17/17/i255/18/i255/20/21/22\n" * 3
    record = {"kind": "minutes", "headline": "Approved park namings at Saint Louis Park.", "summary": "", "decisions": []}
    assert factcheck.check(record, "minutes", [glyphs, glyphs])["result"] == "unchecked"
    assert factcheck.check(record, "minutes", [glyphs, MINUTES])["source"] == "partial"


def test_a_count_with_no_one_against_beside_someone_opposed_is_left_out():
    # Gloucester's City Council, 2026-10-27, as its recording's chair said it: "Ayes have it 8 to 0, 1 opposed."
    doc = ("to recommend that the City Council adopt a residential tax classification factor of 0.9973 that equates to a "
           "commercial industrial CIP shift of 1.03 for fiscal year 2027, and I so move. ... Ayes have it 8 to 0, 1 opposed.")
    text = "Approved a residential tax factor of 0.9973, a 1.03 shift to commercial and industrial property, for fiscal 2027, 8 to 0 with 1 opposed."
    record = {"kind": "recording", "headline": "", "summary": "", "decisions": [text],
              "decision_evidence": [{"outcome": "approved", "quote": doc}]}
    fc = factcheck.check(record, "recording", [doc])
    assert ("tally", "8 to 0 with 1 opposed") in [(p["kind"], p["what"]) for p in fc["problems"]]
    assert fc["result"] == "ok"          # noted, not failed
    record["fact_check"] = fc
    assert factcheck.shown(record, record, "recording")["decisions"] == [
        "Approved a residential tax factor of 0.9973, a 1.03 shift to commercial and industrial property, for fiscal 2027."]
    for consistent in ("Approved the plan, 8 to 0.", "Approved the plan, 8-1, with 1 opposed.", "Approved the plan 5-0; one no-show."):
        assert not factcheck.CONTRADICTED.search(consistent), consistent
    for contradicted in ("Approved the plan, 5-0, one opposed.", "Approved the plan 7 to 0 and 2 against."):
        assert factcheck.CONTRADICTED.search(contradicted), contradicted


STREETS = frozenset({"STANDLEY ST", "OLD STANDLEY ST", "ENON ST", "BLAINE ST", "MAPLE AVE", "MAPLE ST", "BROWN ST",
                     "BROWNE ST"})


def test_a_recordings_misheard_street_is_shown_as_the_town_spells_it():
    # Beverly's Planning Board, 2026-10-27: the transcript has "38 Stanley Street"; the street is Standley Street.
    doc = "I move to set the public hearing for the OSRD site plan review at 38 Stanley Street for November 17th. 7 to nothing."
    record = {"kind": "recording", "headline": "", "summary": "",
              "decisions": ["Set a November 17 public hearing on the 38 Stanley Street site plan review."],
              "decision_titles": ["Public hearing date for 38 Stanley Street"],
              "decision_evidence": [{"outcome": "other", "quote": doc}]}
    fc = factcheck.check(record, "recording", [doc], streets=STREETS)
    assert [(p["field"], p["kind"], p["what"], p["fix"]) for p in fc["problems"] if p["kind"] == "spelling"] == [
        ("decisions", "spelling", "38 Stanley Street", "38 Standley Street"),
        ("decision_titles", "spelling", "38 Stanley Street", "38 Standley Street")]
    assert fc["result"] == "ok"
    record["fact_check"] = fc
    shown = factcheck.shown(record, record, "recording")
    assert shown["decisions"] == ["Set a November 17 public hearing on the 38 Standley Street site plan review."]
    assert shown["decision_titles"] == ["Public hearing date for 38 Standley Street"]
    # In a translation too: a street's name isn't translated.
    spanish = {**record, "decisions": ["Fijó una audiencia pública el 17 de noviembre sobre 38 Stanley Street."],
               "decision_titles": ["Audiencia para 38 Stanley Street"]}
    assert factcheck.shown(spanish, record, "recording")["decisions"] == [
        "Fijó una audiencia pública el 17 de noviembre sobre 38 Standley Street."]
    # Where the translation writes the address its own way, the name beside its house number is respelled.
    spanish = {**record, "headline": "Audiencia pública", "decisions": ["Fijó una audiencia sobre la calle Stanley 38, junto a Stanley Park."],
               "decision_titles": ["Audiencia para Stanley Street 38"]}
    shown = factcheck.shown(spanish, record, "recording", lang="es")
    assert shown["decisions"] == ["Fijó una audiencia sobre la calle Standley 38, junto a Stanley Park."]
    assert shown["decision_titles"] == ["Audiencia para Standley Street 38"]
    # Not a name beside another number, or with none beside it.
    for text in ("Stanley Street, desde el número 1 hasta el 38.", "Stanley Park recibió 38 votos.", "El 38% de Stanley Park.",
                 "Los vecinos de Stanley, 38 a favor.", "Stanley 38 votos.", "Stanley y 38 Main Street."):
        assert factcheck.respelled(text, "38 Stanley Street", "38 Standley Street") == text, text


def test_only_a_clear_misspelling_is_respelled():
    fixes = lambda text: [(p["what"], p["fix"]) for p in factcheck.misheard_streets(text, STREETS)]
    assert fixes("Approved a garage at 6 Blane St.") == [("6 Blane St", "6 Blaine St")]
    assert fixes("A plan for 37 Enon Street.") == []            # one of the town's
    # Blane is a street of the town's too, with another type: "Blane Street" may be new, not misheard.
    assert factcheck.misheard_streets("A garage at 6 Blane Street.", STREETS | {"BLANE RD"}) == []
    assert fixes("A plan for 9 Browns Street.") == []           # one letter from two streets
    assert fixes("A plan for 9 Mapel Avenue.") == []            # two letters from Maple
    assert fixes("A plan for 12 Elmm Street.") == []            # too short to match
    # Only a recording's: minutes and agendas are the city's own words.
    record = {"kind": "minutes", "headline": "", "summary": "", "decisions": ["Approved a garage at 6 Blane Street."]}
    assert not [p for p in factcheck.check(record, "minutes", ["6 Blane Street garage approved."], streets=STREETS)["problems"]
                if p["kind"] == "spelling"]


# Lawrence's City Council, 2026-11-04, and Lowell's Planning Board, 2026-11-02, as their agendas give them.
AGENDA = """393/26 Order – Bond Authorization – Frost Elementary School Roof Replacement – $7,861,647.00
434/26 Payment of Prior Year Invoice [$30,316.80] Brody, Hardoon, Perkins & Kesten
Site Plan Review – 41 Hurd Street, 01852
Permit approval to operate a car wash at 585 Pawtucket Boulevard. The subject property is in the
165/26  Loading Zone – 67 Jackson Street [AF Café]
o. 342 (aka 344, 346, & 348) Lake Avenue (CC-EO-2026-002)
Location: 78 Oak Brook Drive.
900/902/920/940 So. Colony Road
2. 6 Woburn Street (PB-2026-024)
Donations-$18,815.70
"""


def agenda_problems(text: str, noted: bool = True) -> list[tuple]:
    return [(p["kind"], p["what"], p.get("agenda")) for p in factcheck.against_agenda(text, factcheck.Agenda(AGENDA), noted)]


def test_a_recordings_amount_said_without_dollars_is_found_with_its_currency():
    # A speaker gives an amount the meeting shows is money without "dollars", and the summary gives it with its
    # currency: "$50" is the transcript's "50", in the summary and beside its decision's quote, as "$225,000" is its
    # "225,000".
    doc = ("[0:01:00] The lowest bid was Granite State Roofing, at 225,000 in total.\n"
           "[0:05:10] The Town Administrator recommends setting the sticker at 50 a year.\n"
           "[0:06:20] Motion to set the transfer station sticker fee at 50 a year. All in favor? Aye. The motion carries "
           "five to zero.")
    record = {"headline": "Transfer station sticker set at $50 a year.",
              "summary": "The lowest roof bid was Granite State Roofing's, at $225,000 in total.",
              "decisions": ["Set the transfer station sticker fee at $50 a year, 5-0."],
              "decision_evidence": [{"outcome": "approved", "quote": "Motion to set the transfer station sticker fee at 50 "
                                     "a year. All in favor? Aye. The motion carries five to zero."}],
              "discussion": []}
    fc = factcheck.check(record, "recording", [doc])
    assert fc["result"] == "ok" and fc["problems"] == [], fc["problems"]
    # A number the transcript doesn't have is still held back, with "$" or without.
    wrong = {**record, "decisions": ["Set the transfer station sticker fee at $60 a year, 5-0."]}
    assert ("decisions", "number", "60") in [(p["field"], p["kind"], p["what"])
                                            for p in factcheck.check(wrong, "recording", [doc])["problems"]]
    # A number the transcript gives as a measure or a count, or with no word of money near it, isn't money: "$3" for
    # "3 percent", "$20" for a "20-year" warranty, "$12" for a road's 12 potholes.
    said = (doc + "\n[0:07:00] The hauling contract went up 3 percent. The roof bid has a 20-year warranty."
            "\n[0:08:00] The highway crew filled 12 potholes on Elm Street this month.")
    for text, what in (("The hauling contract rose $3.", "3"), ("The roof has a $20 warranty.", "20"),
                       ("The crew spent $12 on Elm Street.", "12")):
        problems = factcheck.check({**record, "summary": text}, "recording", [said])["problems"]
        assert ("summary", "number", what) in [(p["field"], p["kind"], p["what"]) for p in problems], text
    for text, money in (("Granite State's bid, at 225,000 in total", {"225000"}), ("the fee at 50 a year", {"50"}),
                        ("the bid has a 20-year warranty", set()), ("the contract went up 3 percent", set()),
                        ("the fee is for 340 households", set()), ("the crew filled 12 potholes", set()),
                        ("a $7 fee and 9 dollars more", {"7", "9"})):
        assert factcheck.spoken_money(text) == money, text
    # Minutes write money with "$": a summary's "$50" isn't their "50" of something else.
    minutes = {**record, "decision_evidence": [{"outcome": "approved", "quote": "Motion to set the transfer station "
                                                "sticker fee at 50 a year. The motion carries 5-0."}]}
    pages = ["Motion to set the transfer station sticker fee at 50 a year. The motion carries 5-0. The lowest roof bid "
             "was Granite State Roofing, at 225,000 in total."]
    assert ("headline", "number", "50") in [(p["field"], p["kind"], p["what"])
                                           for p in factcheck.check(minutes, "minutes", pages)["problems"]]


def test_a_recordings_amounts_are_held_to_the_agenda():
    # The chair said $7,881,647 before the clerk read the order: the summary has what the transcript has.
    assert agenda_problems("Approved $7,881,647 in borrowing for the Frost Elementary School roof replacement.") == [
        ("agenda", "$7,881,647", "$7,861,647")]
    assert agenda_problems("Approved $7,861,647 in borrowing for the Frost roof.") == []
    assert agenda_problems("Approved paying a prior year invoice of $40,316.80.") == [("agenda", "$40,316.80", "$30,316.80")]
    # The same dollars with other cents, and two figures next to each other swapped.
    assert agenda_problems("Accepted an $18,815.17 donation.") == [("agenda", "$18,815.17", "$18,815.70")]
    # The cents left off, or given where the agenda leaves them off ("$7,861,647.00" is $7,861,647), are the same amount.
    assert agenda_problems("Accepted an $18,815 donation.") == []
    assert agenda_problems("Approved $7,861,647.25 for the roof.") == []
    assert agenda_problems("Approved $ 7,881,647 for the roof.") == [("agenda", "$ 7,881,647", "$7,861,647")]
    assert agenda_problems("Approved $7,816,647 for the roof.") == [("agenda", "$7,816,647", "$7,861,647")]
    # Rounded, or said to be about: only the figure the agenda has nothing near is listed.
    assert agenda_problems("Approved about $7.9 million for the roof.") == []
    # A figure the agenda has nothing like (set at the meeting: a fine, an amendment) is only listed, and only for a
    # decision; a round one a figure off another of the agenda's is likely another item's.
    assert agenda_problems("Fined the licensee $500.") == [("off_agenda", "$500", None)]
    assert agenda_problems("Fined the licensee $500.", noted=False) == []
    assert agenda_problems("Approved $20,000 for the study.") == [("off_agenda", "$20,000", None)]


def test_a_recordings_addresses_are_held_to_the_agenda():
    assert agenda_problems("Approved the site plan for 41 Third Street with conditions.") == [
        ("agenda", "41 Third Street", "41 Hurd Street")]
    # The transcript's words, in lowercase.
    assert agenda_problems("Continued the car wash review at 585 protected Boulevard.") == [
        ("agenda", "585 protected Boulevard", "585 Pawtucket Boulevard")]
    # The same street, a house number one figure off.
    assert agenda_problems("Sent a loading zone at 66 Jackson Street to the city engineer.") == [
        ("agenda", "66 Jackson Street", "67 Jackson Street")]
    # However the agenda writes it: another type's abbreviation, other house numbers between, the street's name in two
    # words, a direction abbreviated, a house number among others.
    assert agenda_problems("Approved the site plan for 41 Hurd St.") == []
    assert agenda_problems("Amended the enforcement order for 342 Lake Avenue.") == []
    assert agenda_problems("A certificate of compliance for 78 Oakbrook Drive.") == []
    assert agenda_problems("Applications at 920 South Colony Road.") == []
    assert agenda_problems("Applications at 920 Colony Road.") == []
    # Not on the agenda at all: listed, not failed. Nor is another street at the same number with a name unlike it.
    assert agenda_problems("Approved the definitive site plan for 10 Woburn Street.") == [("off_agenda", "10 Woburn Street", None)]
    assert agenda_problems("A garage at 41 Elm Street.") == [("off_agenda", "41 Elm Street", None)]
    # Not an address: a count, a word between, an amount.
    assert agenda_problems("Approved 4 on Elm Street.") == []
    assert agenda_problems("Voted 3 times on Main Street parking.") == []


def test_a_recording_summary_with_an_amount_or_address_off_the_agenda_isnt_shown():
    doc = ("[0:10:00] Order for $7,881,647 for the Frost School roof. All in favor? The ayes have it. "
           "[0:20:00] Site plan for 41 Third Street, 205 units. All in favor? Motion passes. "
           "[0:30:00] Fine of $500 for the Gold Lounge. All in favor? Motion passes.")
    record = {"kind": "recording", "headline": "Site plan approved for 41 Third Street.",
              "summary": "The Frost roof was approved. The 41 Third Street plan has 205 units.",
              "decisions": ["Approved $7,881,647 for the Frost School roof.", "Approved the site plan for 41 Third Street.",
                            "Approved a $500 fine for the Gold Lounge."],
              "decision_titles": ["$7,881,647 for the Frost roof", "Site plan for 41 Third Street", "Gold Lounge fine"],
              "decision_evidence": [{"outcome": "approved", "quote": "Order for $7,881,647 for the Frost School roof. All in "
                                     "favor? The ayes have it."},
                                    {"outcome": "approved", "quote": "Site plan for 41 Third Street. All in favor? Motion passes."},
                                    {"outcome": "approved", "quote": "Fine of $500 for the Gold Lounge. All in favor? Motion passes."}],
              "discussion": []}
    # Without an agenda, as before.
    assert factcheck.check(record, "recording", [doc])["result"] == "ok"
    fc = factcheck.check(record, "recording", [doc], agenda=AGENDA)
    assert fc["result"] == "failed" and fc["recording_version"] == factcheck.RECORDING_VERSION
    assert sorted((p["field"], p.get("entry"), p["kind"]) for p in fc["problems"]) == [
        ("decision_titles", 1, "agenda"), ("decision_titles", 2, "agenda"), ("decisions", 1, "agenda"),
        ("decisions", 2, "agenda"), ("decisions", 3, "off_agenda"), ("headline", None, "agenda"), ("summary", None, "agenda")]
    record["fact_check"] = fc
    shown = factcheck.shown(record, record, "recording")
    assert shown["decisions"] == ["Approved a $500 fine for the Gold Lounge."] and shown["not_shown"] == 2
    assert shown["headline"] == "" and shown["summary"] == "The Frost roof was approved."
    # A minutes' summary isn't held to an agenda: the minutes are the city's own record.
    minutes = {**record, "kind": "minutes"}
    assert not [p for p in factcheck.check(minutes, "minutes", [doc], agenda=AGENDA)["problems"] if "agenda" in p["kind"]]


def test_an_address_respelled_for_the_town_is_held_to_the_agenda_as_shown():
    record = {"kind": "recording", "headline": "", "summary": "", "decisions": ["Approved a garage at 6 Blane St."],
              "decision_evidence": [{"outcome": "approved", "quote": "a garage at 6 Blane St. Motion passes."}]}
    fc = factcheck.check(record, "recording", ["a garage at 6 Blane St. Motion passes."], streets=STREETS,
                         agenda="Garage, 6 Blaine Street")
    assert [(p["kind"], p["what"]) for p in fc["problems"]] == [("spelling", "6 Blane St")] and fc["result"] == "ok"


def test_a_recordings_check_is_current_with_its_version_and_agendas():
    checked = {"kind": "recording", "fact_check": {"version": factcheck.VERSION, "recording_version": factcheck.RECORDING_VERSION,
                                                   "agendas": ["a" * 64], "result": "ok", "problems": []}}
    assert factcheck.current(checked) and factcheck.current(checked, ["a" * 64])
    # The meeting's agenda changed, or one came.
    assert not factcheck.current(checked, ["b" * 64]) and not factcheck.current(checked, ["a" * 64, "b" * 64])
    # Checked before the recording's own checks changed.
    older = {**checked, "fact_check": {**checked["fact_check"], "recording_version": None}}
    assert not factcheck.current(older)
    # Every other summary only with VERSION.
    assert factcheck.current({"kind": "minutes", "fact_check": {"version": factcheck.VERSION}})


def test_the_report_gives_the_agendas_own_beside_what_differs(tmp_path):
    (tmp_path / "summaries").mkdir()
    fc = {"version": factcheck.VERSION, "source": "recording", "result": "failed", "problems": [
        {"field": "decisions", "entry": 3, "kind": "agenda", "what": "41 Third Street", "agenda": "41 Hurd Street"}]}
    (tmp_path / "summaries" / f"{'a' * 64}.json").write_text(json.dumps({"kind": "recording", "fact_check": fc}))
    assert "  decisions 3: agenda '41 Third Street' (the agenda: '41 Hurd Street')" in factcheck.report(tmp_path)


# Malden's City Council, 2026-10-27: the chair recounts the Rules and Ordinance Committee's vote on an amendment,
# then the council votes to enroll the paper.
MALDEN = ("[1:10:00] As a member of the Ordinance Committee I'll recount what happened. Councilor O'Malley moved to amend "
          "the paper to sustain the 15% inclusionary standard. That also failed for lack of a second, at which point it was "
          "seconded. We did vote it and it failed at that point. [1:20:00] A motion by Councilor Winslow to enroll. We will "
          "call the roll. Councilor Crowe. Yes. That paper has been enrolled. " + "Members discussed the order. " * 60 +
          "[1:40:00] Next is the snow and ice order. All in favor? Aye. Opposed? Motion carries. " +
          "Members discussed the budget. " * 60 + "[2:10:00] Motion to approve the minutes. All in favor? Motion carries.")


def recording(decisions: list[tuple[str, str, str]]) -> dict:
    return {"kind": "recording", "headline": "", "summary": "", "discussion": [], "decisions": [d for d, _, _ in decisions],
            "decision_evidence": [{"outcome": o, "quote": q} for _, o, q in decisions]}


def test_a_committees_vote_recounted_isnt_shown_as_the_boards():
    record = recording([
        ("Failed: an amendment to keep the 15% inclusionary standard.", "denied",
         "Councilor O'Malley moved to amend the paper to sustain the 15% inclusionary standard. ... We did vote it and it "
         "failed at that point."),
        ("Enrolled the inclusionary zoning paper.", "approved",
         "A motion by Councilor Winslow to enroll. We will call the roll. ... That paper has been enrolled.")])
    fc = factcheck.check(record, "recording", [MALDEN])
    assert [(p["entry"], p["kind"]) for p in fc["problems"] if p["kind"] == "committee"] == [(1, "committee")]
    record["fact_check"] = fc
    assert factcheck.shown(record, record, "recording")["decisions"] == ["Enrolled the inclusionary zoning paper."]
    # The board's own vote, announced: not recounted, though the committee is named before it.
    taken = recording([("Approved the amendment.", "approved", "That also failed for lack of a second, at which point it "
                        "was seconded. We did vote it and it failed at that point. [1:20:00] A motion by Councilor "
                        "Winslow to enroll. We will call the roll.")])
    assert not [p for p in factcheck.check(taken, "recording", [MALDEN])["problems"] if p["kind"] == "committee"]
    # A vote recounted with no committee: another check's to judge.
    plain = MALDEN.replace("As a member of the Ordinance Committee I'll", "I'll")
    assert not [p for p in factcheck.check(record, "recording", [plain])["problems"] if p["kind"] == "committee"]
    # The board's own name isn't another committee: a School Committee recounting its own vote is another check's.
    school = MALDEN.replace("the Ordinance Committee", "the School Committee")
    assert not [p for p in factcheck.check(record, "recording", [school], body="School Committee")["problems"]
                if p["kind"] == "committee"]
    assert [p for p in factcheck.check(record, "recording", [MALDEN], body="School Committee")["problems"]
            if p["kind"] == "committee"]
    # Only a recording's: minutes record what was voted where.
    assert not [p for p in factcheck.check({**record, "kind": "minutes"}, "minutes", [MALDEN])["problems"]
                if p["kind"] == "committee"]


def test_a_vote_the_recording_announces_that_no_decision_is_about_is_listed():
    record = recording([("Enrolled the inclusionary zoning paper.", "approved",
                         "A motion by Councilor Winslow to enroll. We will call the roll. ... That paper has been enrolled.")])
    fc = factcheck.check(record, "recording", [MALDEN])
    left = [p for p in fc["problems"] if p["kind"] == "unlisted"]
    # The snow and ice order's vote; not the minutes', a procedural motion's; not the enrollment's, which is listed.
    assert [p["field"] for p in left] == ["transcript"]
    assert left[0]["what"].endswith("Next is the snow and ice order. All in favor? Aye. Opposed? Motion carries")
    # Listed, not held against the summary, and shown nowhere.
    assert fc["result"] == "ok"
    record["fact_check"] = fc
    assert factcheck.shown(record, record, "recording")["decisions"] == record["decisions"]
    assert "transcript: unlisted" in "\n".join(evaluate_factcheck_lines(fc))
    # Votes taken one after another are each read; a vote said twice is one.
    consent = ("Item one, a license renewal. All in favor? Motion carries. Motion carries. " + "Discussion. " * 15 +
               "Item two, another license. All in favor? Motion carries.")
    assert len(factcheck.unlisted(consent, factcheck.Located(consent), [])) == 2
    # A summary with no decisions: every vote announced is listed.
    none = recording([])
    assert len([p for p in factcheck.check(none, "recording", [MALDEN])["problems"] if p["kind"] == "unlisted"]) == 2


def evaluate_factcheck_lines(fc: dict) -> list[str]:
    from pipeline import evaluate_factcheck
    return [evaluate_factcheck.problem(p) for p in fc["problems"]]


# Lowell's City Council, 2026-10-27: the recording's summary was written before the minutes, which were summarized after.
LOWELL_RECORDING = {
    "kind": "recording", "headline": "Approved $1.5 million for 14 firefighter recruits.",
    "summary": "The meeting approved $1.5 million to hire 14 firefighter recruits. A letter opposing a shelter at the ICC "
               "building was approved.",
    "discussion": ["Fire overtime and hiring: Members asked whether 14 recruits would lower overtime.",
                   "ICC building future: Members and residents discussed rumors that the building would become a shelter. "
                   "A letter opposing that use was approved."],
    "decisions": [], "fact_check": {"version": factcheck.VERSION, "source": "recording", "result": "ok", "problems": []}}
LOWELL_MINUTES = {
    "kind": "minutes", "decisions": [
        "Approved $1.5 million to hire 14 firefighter recruits, 11-0.",
        "Referred to the City Manager a request for a letter opposing the ICC being used as any type of shelter.",
        "Revoked the liquor license for Hurricane Betty's at 350 Southbridge Street, 3-0."],
    "decision_evidence": [{"outcome": "approved"}, {"outcome": "referred"}, {"outcome": "approved"}],
    "fact_check": {"version": factcheck.VERSION, "source": "pdf", "result": "ok", "problems": []}}


def test_a_recordings_summary_beside_the_minutes_leaves_out_what_they_contradict():
    found = factcheck.against_minutes(LOWELL_RECORDING, LOWELL_MINUTES)
    assert [(p["field"], p.get("entry"), p["kind"]) for p in found] == [("summary", None, "minutes"), ("discussion", 2, "minutes")]
    assert found[1]["minutes"].startswith("Referred to the City Manager")
    checked = factcheck.beside_minutes(LOWELL_RECORDING, LOWELL_MINUTES)
    shown = factcheck.shown(LOWELL_RECORDING, checked, "recording")
    assert shown["summary"] == "The meeting approved $1.5 million to hire 14 firefighter recruits."
    assert shown["discussion"] == [LOWELL_RECORDING["discussion"][0]]
    # The record itself is left as it was.
    assert LOWELL_RECORDING["fact_check"]["problems"] == []
    # A translation: the discussion entry by its place; the summary, whose sentences can't be matched, not at all.
    spanish = {**LOWELL_RECORDING, "headline": "Aprobó $1.5 millones.", "summary": "Se aprobó una carta.",
               "discussion": ["Horas extra: ...", "Futuro del edificio ICC: ... Se aprobó una carta."]}
    assert factcheck.shown(spanish, checked, "recording")["discussion"] == ["Horas extra: ..."]


def test_only_a_clear_contradiction_of_the_minutes_is_left_out():
    def found(text: str, minutes: dict = LOWELL_MINUTES) -> list:
        return factcheck.against_minutes({"summary": text}, minutes)
    # The minutes agree, or the clause is about no decision of theirs.
    assert found("The council approved $1.5 million for 14 firefighter recruits.") == []
    assert found("A letter opposing a shelter at the ICC building was referred to the manager.") == []
    assert found("Members approved a new playground on Elm Street.") == []
    # A no about a request named for what it would have done isn't about the decision: Worcester's License Commission.
    assert found("A request to hold Hurricane Betty's revocation during an appeal was turned down.") == []
    # A no about a decision approved.
    assert len(found("The council turned down Hurricane Betty's liquor license revocation.")) == 1
    # A decision the minutes' own check doesn't show isn't held against.
    hidden = {**LOWELL_MINUTES, "fact_check": {**LOWELL_MINUTES["fact_check"], "result": "failed", "problems": [
        {"field": "decisions", "entry": 2, "kind": "quote", "what": "x"}]}}
    assert found("A letter opposing a shelter at the ICC building was approved.", hidden) == []
    # Without minutes, or minutes with no decisions: as it is.
    assert factcheck.beside_minutes(LOWELL_RECORDING, None) is LOWELL_RECORDING
    assert factcheck.beside_minutes(LOWELL_RECORDING, {"decisions": []}) is LOWELL_RECORDING


# Gloucester's City Council, 2026-11-24, as its agenda gives each item's action in a column beside it.
GLOUCESTER_AGENDA = """CONSENT AGENDA ACTION
MAYOR'S REPORT
1. Mayoral Appointment Chief of Police Scott A. Carola TTE 11/29/2029 (refer O&A)
2. Memorandum from the Cape Ann Veterans Services District Director requesting acceptance of donations in the
amount of $4,545. (refer B&F)
COMMUNICATIONS/INVITATIONS
1. Approved Special Event Permit (#EVNT-26-62) re: Annual Holiday Parade (Info only)
STANDING COMMITTEE REPORTS ACTION
B&F 11/19/2026
1. Memorandum from the City Auditor regarding adoption of the 3-year Snow & Ice Amortization Schedule. (FCV)
SCHEDULED PUBLIC HEARINGS
1. PH2026-015: Petition to the City Council to accept and lay out a public way re: Deacon Farm Lane. Cont. to 12/8/2026
"""


def agenda_record(actions, words, items=None):
    items = items or ["Chief of Police Scott A. Carola, appointed by the mayor", "Accept $4,545 in donations",
                      "Annual Holiday Parade permit", "3-year snow and ice amortization schedule",
                      "Public hearing on Deacon Farm Lane as a public way"]
    return {"kind": "agenda", "headline": "Deacon Farm Lane.", "summary": "", "items": items,
            "item_actions": actions, "item_action_words": words}


def test_an_items_action_stands_where_the_agendas_words_for_it_do():
    """Each item's action is held to the agenda's own words for it: they must be in the agenda, and an item sent
    on or a hearing must be said to be one. One that isn't keeps its place, shown without its action."""
    record = agenda_record(["referred", "referred", "information", "vote", "continued"],
                           ["(refer O&A)", "refer B&F", "Info only", "FCV", "Cont. to 12/8/2026"])
    record["fact_check"] = factcheck.check(record, "agenda", [GLOUCESTER_AGENDA])
    assert record["fact_check"]["result"] == "ok" and record["fact_check"]["problems"] == []
    assert factcheck.shown(record, record, "agenda")["item_actions"] == record["item_actions"]
    # Words the agenda doesn't have; words that don't say the item is sent on; no words at all; a section's heading,
    # which doesn't say the item is put off.
    record = agenda_record(["referred", "referred", "information", "vote", "continued"],
                           ["refer P&D", "B&F 11/19/2026", "", "FCV", "SCHEDULED PUBLIC HEARINGS"])
    record["fact_check"] = factcheck.check(record, "agenda", [GLOUCESTER_AGENDA])
    assert record["fact_check"]["result"] == "ok"
    assert [(p["entry"], p["kind"]) for p in record["fact_check"]["problems"]] == [
        (1, "action"), (2, "action"), (3, "action"), (5, "action")]
    shown = factcheck.shown(record, record, "agenda")
    assert shown["items"] == record["items"] and shown["item_actions"] == ["unstated", "unstated", "unstated", "vote", "unstated"]


def test_a_hearing_put_off_to_a_later_meeting_is_continued():
    """A hearing the agenda continues to another meeting (Gloucester's City Council, 2026-11-24) isn't held at this
    one: given as a hearing, the check takes its action away. One continued from an earlier meeting to this one is a
    hearing, and a date in the words is read against the meeting's, whatever the town's wording."""
    words = {
        "Cont. to 12/8/2026": ("continued", True),
        "Cont. to 1/12/2026": ("continued", True),  # the year written wrong: another meeting all the same
        "Continued public hearing to December 8, 2026": ("continued", True),
        "Cont'd to 12/8": ("continued", True),
        "Continued to the date certain of December 16, 2026": ("continued", True),
        "tabled to the next meeting": ("continued", True),
        "Postponed": ("continued", False),  # can mean from another meeting to this one
        "Cont. from 10/13/2026": ("hearing", True),
        "Continued to November 24, 2026": ("hearing", True),  # to this meeting
        "Continuation of Public Hearing": ("hearing", True),
        "Cont. from 11/24/2026": ("hearing", False),  # from this meeting: heard another time
        # A motion the board votes on at this meeting (Lewiston's City Council, 2026-11-17).
        "be continued to the ______________ (November 24 or December 1)": ("continued", False),
        "That the hearing be continued to December 1, 2026": ("hearing", True),
    }
    names = [f"Item {chr(ord('A') + i)}" for i in range(len(words))]
    agenda = GLOUCESTER_AGENDA + "".join(f"{name}. {w}\n" for name, w in zip(names, words, strict=True))
    record = agenda_record([a for a, _ in words.values()], list(words), items=names)
    record["fact_check"] = factcheck.check(record, "agenda", [agenda], meeting_date="2026-11-24")
    taken = {p["entry"] - 1 for p in record["fact_check"]["problems"] if p["field"] == "item_actions"}
    assert {w for i, w in enumerate(words) if i in taken} == {w for w, (_, stands) in words.items() if not stands}
    # Each the other way round: a hearing put off isn't one, and a continued item heard tonight isn't continued.
    turned = {"hearing": "continued", "continued": "hearing"}
    other = agenda_record([turned[a] for a, _ in words.values()], list(words), items=record["items"])
    other["fact_check"] = factcheck.check(other, "agenda", [agenda], meeting_date="2026-11-24")
    taken = {p["entry"] - 1 for p in other["fact_check"]["problems"] if p["field"] == "item_actions"}
    for i, (w, (_, stands)) in enumerate(words.items()):
        if stands and w not in ("Cont. from 10/13/2026", "Continuation of Public Hearing",
                                "That the hearing be continued to December 1, 2026"):
            assert i in taken, w
    # Saved with the item action check's version, and checked again when it changes.
    assert record["fact_check"]["item_action_version"] == factcheck.ITEM_ACTION_VERSION
    assert factcheck.current(record) and not factcheck.current(
        {**record, "fact_check": {**record["fact_check"], "item_action_version": 0}})


def unmapped_pdf(*runs: tuple[str, str]) -> bytes:
    """A one-page PDF whose runs of text are each in font F1 (a Type0 font, Identity-H, with no /ToUnicode), written as
    the glyph numbers of the standard glyph order, or in F2 (Helvetica), as they are: (font, text)."""
    def shown(font, text):
        if font == "F1":
            return "<" + "".join(f"{ord(c) - factcheck.UNMAPPED_OFFSET:04X}" for c in text) + "> Tj"
        return "(" + text + ") Tj"
    ops = "BT " + " ".join(f"/{font} 12 Tf 72 {700 - 20 * i} Td {shown(font, text)}"
                           for i, (font, text) in enumerate(runs)) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R /F2 7 0 R >> >> >>",
        f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream",
        "<< /Type /Font /Subtype /Type0 /BaseFont /ABCDEF+Tahoma /Encoding /Identity-H /DescendantFonts [6 0 R] >>",
        "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /ABCDEF+Tahoma "
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 500 >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_text_in_a_font_with_no_map_to_characters_is_read_in_the_standard_glyph_order():
    """Bangor's City Council action forms print their labels in a font with no map to characters, and the values filled
    in beside them in one with: the labels are read back, the values left as they are."""
    pdf = unmapped_pdf(("F1", "CITY COUNCIL ACTION"), ("F1", "Introduced for:"), ("F2", "Consent"))
    text = factcheck.pages(pdf)[0]
    assert "CITY COUNCIL ACTION" in text and "Introduced for:" in text and "Consent" in text
    assert factcheck.unshifted("&,7<\x03&281&,/") == "CITY COUNCIL"
    # A space pypdf puts between pieces stays a space.
    assert factcheck.unshifted("&,7< &281&,/") == "CITY COUNCIL"
    # Not text in that order: a glyph number past "~" (an accent, or a font in another order), or what would read as
    # mostly not letters (Calibri's low glyph numbers are punctuation and digits).
    assert factcheck.unshifted("\u0100abc") == "\u0100abc"
    assert factcheck.unshifted("\x04\x05\x06\x07\x14\x15") == "\x04\x05\x06\x07\x14\x15"
    pdf = unmapped_pdf(("F1", "!\"#$ 1234"), ("F2", "Agenda"))
    assert "Agenda" in factcheck.pages(pdf)[0] and "!\"#$" not in factcheck.pages(pdf)[0]
    # pypdf itself reads such a font as glyph numbers: if a later version reads it as characters, this is no longer needed
    # (and would read its text wrong).
    import io

    from pypdf import PdfReader
    assert "&,7<" in PdfReader(io.BytesIO(unmapped_pdf(("F1", "CITY")))).pages[0].extract_text()


def test_a_forms_label_and_its_value_are_found_on_one_page():
    """An item's action words from a form ("Introduced for: Consent", Bangor's City Council, 2026-11-23) are found where
    the form's text has its label in one place and its value in another, on the same page; not where they're on
    different pages, or with no label."""
    form = "CITY COUNCIL ACTION\nIntroduced for:\nCommittee Action\n11/23/2026 27-005\nRecommend for passage\nConsent\n"
    agenda = "CONSENT AGENDA\nORDER Authorizing the Execution of a Municipal Quitclaim Deed\n"
    record = agenda_record(["vote", "vote"], ["Introduced for: Consent", "Recommend for passage"],
                           items=["Hammond Street deed", "Aircraft deicer"])
    record["fact_check"] = factcheck.check(record, "agenda", [agenda, form], meeting_date="2026-11-23")
    assert [p for p in record["fact_check"]["problems"] if p["field"] == "item_actions"] == []
    # The label on one page and the value on another.
    record["fact_check"] = factcheck.check(record, "agenda", [agenda + "Consent\n", "Introduced for:\nOrder\n" * 3],
                                           meeting_date="2026-11-23")
    assert [p["entry"] for p in record["fact_check"]["problems"] if p["field"] == "item_actions"] == [1, 2]
    # No label; a label too short to mean anything; a time; a value that isn't a line of its own.
    pages = [form]
    assert factcheck.in_agenda("Introduced for: Consent", "", pages)
    assert not factcheck.in_agenda(": Consent", "", pages)
    assert not factcheck.in_agenda("Item: Consent", "", ["Item 4\nConsent\n"])
    assert not factcheck.in_agenda("Meeting at 7:00", "", ["Meeting at\n00\n"])
    assert not factcheck.in_agenda("Introduced for: Consent", "", ["Introduced for:\nCONSENT AGENDA\n"])
    assert not factcheck.in_agenda("Introduced for: vote", "", ["Introduced for:\nThe devoted staff\n"])


def test_a_vote_to_put_off_a_public_hearing_is_the_hearing():
    """Lewiston's City Council, 2026-11-17: "That the public hearing for First Passage on said ordinance be continued to the
    ______ (November 24 or December 1) City Council meeting" is the hearing, taken up that night. Given for a vote of an
    item that's a public hearing, the check takes the action away; given for a hearing, it stands; given for a vote on an
    item that isn't a hearing, it stands."""
    words = "be continued to the ______ (November 24 or December 1)"
    agenda = GLOUCESTER_AGENDA + "8. Continuation of Public Hearing on lot rent. That the public hearing " + words + "\n"
    for action, item, taken in (("vote", "Public hearing on mobile home lot rent increases", True),
                                ("hearing", "Public hearing on mobile home lot rent increases", False),
                                ("vote", "Lot rent ordinance amendment", False)):
        record = agenda_record([action], [words], items=[item])
        record["fact_check"] = factcheck.check(record, "agenda", [agenda], meeting_date="2026-11-17")
        assert bool([p for p in record["fact_check"]["problems"] if p["field"] == "item_actions"]) == taken, (action, item)


def test_an_items_action_goes_with_its_item():
    """An item held back takes its action with it; with no text to look in, or no check, no item has one."""
    record = agenda_record(["referred", "vote"], ["refer O&A", "FCV"],
                           items=["Chief of Police appointment, 14 Main Street", "Snow and ice amortization schedule"])
    record["fact_check"] = factcheck.check(record, "agenda", [GLOUCESTER_AGENDA])
    shown = factcheck.shown(record, record, "agenda")
    assert shown["items"] == ["Snow and ice amortization schedule"] and shown["item_actions"] == ["vote"]
    unread = {**record, "fact_check": factcheck.check(record, "agenda", None)}
    assert unread["fact_check"]["source"] == "none" and "item_actions" not in factcheck.shown(unread, unread, "agenda")
    unchecked = {k: v for k, v in record.items() if k != "fact_check"}
    assert "item_actions" not in factcheck.shown(unchecked, unchecked, "agenda")
    # A translation's items, with the English's actions.
    spanish = {**record, "items": ["Nombramiento del jefe de policía, 14 Main Street", "Calendario de amortización"]}
    assert factcheck.shown(spanish, record, "agenda")["item_actions"] == ["vote"]


def test_an_items_action_isnt_taken_from_words_that_say_another():
    """Words for a vote or information that say the item is sent on or heard, words too short to mean anything, a
    committee named, or a board with hearing in its name, don't stand for an action."""
    agenda = GLOUCESTER_AGENDA + ("STANDING COMMITTEE REPORTS\nReferendum question\nplace the communication on file\n"
                                  "appointment as a member of the Juvenile Hearing Board, FOR CONFIRMATION\n")
    cases = [("vote", "refer O&A"), ("information", "(refer B&F)"), ("vote", "Cont. to 12/8/2026"), ("vote", "a"),
             ("information", "the"), ("referred", "STANDING COMMITTEE REPORTS"), ("referred", "Referendum question"),
             ("hearing", "Juvenile Hearing Board"), ("vote", "place the communication on file"), ("vote", "Info only")]
    record = agenda_record([a for a, _ in cases], [w for _, w in cases], items=[f"Item {n}" for n in range(len(cases))])
    problems = factcheck.check(record, "agenda", [agenda])["problems"]
    assert [p["entry"] for p in problems if p["kind"] == "action"] == list(range(1, len(cases) + 1))


def test_a_text_fonts_characters_in_the_private_use_area_are_read_as_the_letters_they_show():
    # Somerville's committee agendas (December 2026) put every character 0xF000 above its own, in the Private Use Area.
    shown = "Confirming Ashley Tienken to the Affordable Housing Trust, as the Mayor requests for the coming term."
    piece = "".join(chr(ord(c) + 0xF000) for c in shown)
    assert factcheck.symbol_letters(piece, {"/BaseFont": "/CIDFont+F1"}) == shown
    # A symbol font's own characters there are its symbols, never letters or figures: Symbol's "≥" (U+F0B3) and "½"
    # (U+F0BD), out of printable ASCII, and any piece in a font named a symbol font.
    for symbols in ("\uf0b3", "\uf0bd", "\uf0b3 10,000"):
        assert factcheck.symbol_letters(symbols, None) == symbols
    assert factcheck.symbol_letters(piece, {"/BaseFont": "/ABCDEF+Wingdings-Regular"}) == piece
    # A Word bullet alone (U+F0B7) is left as it is, and so is a piece that wouldn't read as mostly letters.
    assert factcheck.symbol_letters("\uf0b7", None) == "\uf0b7"
    figures = "".join(chr(ord(c) + 0xF000) for c in "12 34 56 78")
    assert factcheck.symbol_letters(figures, None) == figures


def test_the_pages_a_reading_changed_are_counted_for_each_pdf():
    """How many of a PDF's pages had text read in the standard glyph order, or from the Private Use Area, is kept on the
    Pdf, so its record can say how far the reading reaches; a PDF read as it is has none."""
    from pipeline import pdftext
    pdf = pdftext.Pdf(unmapped_pdf(("F1", "CITY COUNCIL ACTION"), ("F2", "Consent")))
    assert "CITY COUNCIL ACTION" in factcheck.pages(pdf)[0]
    assert pdf.decoded == {factcheck.UNMAPPED_FONT: 1}
    plain = pdftext.Pdf(unmapped_pdf(("F2", "Consent agenda")))
    assert factcheck.pages(plain) and plain.decoded == {}

    class Page:
        def extract_text(self, visitor_text):
            visitor_text("".join(chr(ord(c) + 0xF000) for c in "Council"), None, None, {"/BaseFont": "/F1"}, 10)

    found = set()
    assert factcheck.page_text(Page(), found) == "Council" and found == {factcheck.PRIVATE_USE}


def test_a_text_fonts_private_use_characters_are_checked_from_the_page():
    # page_text() reads each piece of a page's text with its font, as pypdf's visitor gives them.
    shown = "Confirming Ashley Tienken to the Affordable Housing Trust, as the Mayor requests for the coming term."

    class Page:
        def extract_text(self, visitor_text):
            visitor_text("".join(chr(ord(c) + 0xF000) for c in shown), None, None, {"/BaseFont": "/CIDFont+F1"}, 10)
            visitor_text("\n\uf0b7 \uf0b3 10,000", None, None, {"/BaseFont": "/Symbol"}, 10)

    text = factcheck.page_text(Page())
    assert text == shown + "\n\uf0b7 \uf0b3 10,000"
    record = {"kind": "agenda", "headline": "Confirming Ashley Tienken to the Affordable Housing Trust.", "summary": "",
              "items": []}
    assert factcheck.check(record, "agenda", [text])["result"] == "ok"


def test_an_amount_with_a_space_after_each_thousands_comma_is_found():
    # Bangor's council minutes (October 2026): "Amount of$12, 931, 640".
    doc = ("26-301 ORDER Authorizing the City Manager to Execute a Contract for the Airport Checkpoint in the\n"
           "Amount of$12, 931, 640\nAction: Passed\n")
    assert problems("Approved a $12,931,640 airport checkpoint contract.", doc=doc) == []
    assert problems("Approved a $12,931,000 airport checkpoint contract.", doc=doc) == [("number", "12,931,000")]
    assert problems("Spent $28,949.06 in all.", doc="The committee's total expenditures were $28, 949.06 for the year.") == []
    # A list's numbers aren't one amount, nor are two across a line's end.
    listed = "The board took up items 3, 456 and 6 of the agenda tonight, and heard from March 3, 100 residents."
    assert ("number", "3456") in problems("Took up item 3456.", doc=listed)
    assert ("number", "3100") in problems("Heard from 3100 residents.", doc=listed)
    assert ("number", "12,931,640") in problems("Approved $12,931,640.", doc="The amount voted tonight was $12,\n931, 640 in all.")


def test_an_amounts_cents_with_a_space_after_the_point_are_found():
    # Bangor's council minutes (December 2026): "Amount of$ 5, 534, 795 from the FAA, $ 145, 652.50 from\nMDOT, and$ 575,
    # 578. 50 Local Match".
    doc = ("26- 271 RESOLVE Accepting and Appropriating an Airport Improvement Grant LEONARD\nUnder the Bipartisan "
           "Infrastructure Law Program in the\nAmount of$ 5, 534, 795 from the FAA, $ 145, 652.50 from\nMDOT, and$ 575, "
           "578. 50 Local Match for the Rehabilitation\nof Taxiway A and Taxiway Mat Bangor International Airport\n"
           "Action:   First Reading\n")
    assert problems("Gave first reading to a grant of $5,534,795 from the FAA, $145,652.50 from MDOT, and $575,578.50 "
                    "local match.", doc=doc) == []
    # Read as the amounts written without the spaces are.
    unspaced = doc.replace("$ 5, 534, 795", "$5,534,795").replace("$ 145, 652.50", "$145,652.50").replace("$ 575, 578. 50", "$575,578.50")
    for decision in ("A $575,578.05 local match.", "A $575,578 local match.", "A $575,579 local match."):
        assert problems(decision, doc=doc) == problems(decision, doc=unspaced), decision
    assert ("number", "575,578.05") in problems("A $575,578.05 local match.", doc=doc)
    assert problems("Total of $1,234,567.89.", doc="The total was 1, 234, 567.89 in all.") == []
    # Bangor's council minutes (April 2026), with a space only after the point: "$ 6,032. 50", "$ 2, 050. 64".
    assert problems("Accepted $6,032.50 and $2,050.64.", doc="to Accept$ 6,032. 50 and$ 2, 050. 64 in grants") == []
    # Cents are two figures, and only an amount with a spaced comma takes them: a sentence's end and the next one's
    # number aren't joined, nor a list's numbers.
    for doc, joined in (("A local match of $ 575, 578. 500 residents.", "575578.5"),
                        ("The fee is $575. 50 residents came.", "575.5"),
                        ("The fee is $ 575. 50 residents came.", "575.5"),
                        ("The fee is $6,032.\n50 residents came.", "6032.5"),
                        ("The fee is $6,032. 500 residents came.", "6032.5"),
                        ("The fee is $6,032. 50 residents came.", "6032.5"),
                        ("Votes: 1, 200, 300. 45 residents attended.", "1200300.45"),
                        ("It cost $5, 10 items in all, 5, 6 and 7.", "5.1"),
                        ("It cost $5, 10 items in all, 5, 6 and 7.", "510"),
                        ("It cost $5, 10 items in all, 5, 6 and 7.", "56"),
                        # Nor across a line's end.
                        ("A match of $ 575, 578.\n50 residents came.", "575578.5")):
        numbers_, amounts_, _, _, money_, _ = factcheck.facts(doc)
        assert float(joined) not in {float(factcheck.value(n)) for n in numbers_ | money_} | set(amounts_), (doc, joined)


def test_a_name_broken_at_a_lines_end_with_a_hyphen_is_found():
    # Manchester's Committee on Community Improvement agenda (December 2026).
    doc = ("Amending Resolution and Budget Authorization providing for the acceptance\n"
           "and expenditure of funds in the amount of $330,000 for CIP C410020427 Go-\nNorth.\n")
    assert problems("Funding of $330,000 for GoNorth.", doc=doc) == []
    assert problems("Funding of $330,000 for GoNorth.", doc=doc.replace("Go-\n", "Go\u00ad\n")) == []
    # The text as written and with its words whole are apart: nothing is found across where they meet.
    assert "wardsmith" not in factcheck.facts("Smith\nJones-\nWard")[2]


def test_the_towns_own_name_is_no_name_to_hold_to_the_document():
    # Londonderry's Budget Committee agenda (December 2026) says only "the Town's".
    doc = ("Budget Committee Agenda\n4. New Committee Business\na. Department Budget Discussions\n"
           "Budget documents and related information are available on the Town's Budget webpage.\n")
    words = factcheck.town_words({"town": {"name": "Londonderry"}})
    record = {"kind": "agenda", "headline": "Department budget discussions for the Town of Londonderry.", "summary": "",
              "items": []}
    assert factcheck.check(record, "agenda", [doc])["result"] == "failed"
    assert factcheck.check(record, "agenda", [doc], words)["result"] == "ok"
    assert factcheck.town_words({"town": {"name": "South Burlington"}}) == {"south", "burlington"}
    assert factcheck.town_words({}) == frozenset()


def test_a_recording_decision_put_off_to_a_date_before_the_meeting_isnt_shown():
    # The chair's slip, said and corrected (Gloucester's City Council, 2026-12-08): the transcript has both years.
    doc = ("[0:45:20] Public hearing regarding flagpoles. And this will be continued to January 12th, 2007. "
           "Next up Madam Clerk. 2027. [0:46:05] So we'll open and continue to January 12th, 2027. All in favor? Aye. "
           "[0:46:47] I'll open and continue this public hearing to January 26, 2027. All in favor? Aye.")
    record = {"kind": "recording", "headline": "Two hearings continued.", "summary": "Two hearings were continued.",
              "decisions": ["Continued the flagpole zoning hearing to January 12th, 2007.",
                            "Continued the multifamily hearing to January 26, 2027."],
              "discussion": []}
    fc = factcheck.check(record, "recording", [doc], meeting_date="2026-12-08")
    assert fc["result"] == "failed"
    assert [(p["field"], p.get("entry"), p["kind"], p["what"]) for p in fc["problems"]] == [
        ("decisions", 1, "date", "January 12th, 2007")]
    record["fact_check"] = fc
    assert factcheck.shown(record, record, "recording")["decisions"] == ["Continued the multifamily hearing to January 26, 2027."]
    # Without the meeting's date, as before: the date is in the transcript.
    assert factcheck.check(record, "recording", [doc])["result"] == "ok"


def test_table_to_and_postpone_to_a_later_meeting_put_an_item_off():
    """A plain "table", "postpone" or "defer" puts an item off where "to" or "until" names a later meeting or a date; not
    a table to sit at, nor a motion to table that the board is asked to vote on."""
    for words in ("Table to the next meeting", "Postpone to 12/8/2026", "postpone the hearing until January 12, 2027",
                  "Defer to a later date", "Table to December 8", "Reschedule to the meeting of December 8"):
        assert factcheck.puts_off(words, "2026-11-24"), words
    for words in ("Purchase of a picnic table to replace the old one", "Table to be set up in the lobby",
                  "Postpone to November 24, 2026",  # to this meeting
                  "Motion to table to the next meeting"):  # a motion the board votes on tonight
        assert not factcheck.puts_off(words, "2026-11-24"), words
    assert factcheck.proposes_put_off("Motion to table to the next meeting", "2026-11-24")
    # A recording's summary that tables an item to a date already past.
    assert [p["what"] for p in factcheck.put_off_before("Voted to table it until March 3, 2025.", "2026-12-08")] == [
        "March 3, 2025"]


def test_put_off_before_reads_only_dates_with_their_year_put_off_to():
    for text in ("Tabled until March 3, 2025.", "Continued to the meeting of Monday, March 3, 2025.",
                 "Postponed to 3/3/2025."):
        assert [p["kind"] for p in factcheck.put_off_before(text, "2026-12-08")] == ["date"], text
    # A later date, a date without its year, the meeting's own date, or a date not put off to, is not one.
    for text in ("Continued to January 12, 2027.", "Continued to December 1.", "Continued to December 8, 2026.",
                 "Continued from November 24, 2025.", "Approved the March 3, 2025 minutes.",
                 "Continued the hearing to January 27, 2027, and the March 25, 2026 minutes were approved.",
                 "Continued the fencing amendment to Article 7, Section 7.4.23(A)."):
        assert factcheck.put_off_before(text, "2026-12-08") == [], text
    # Only a recording's summary is held to it: minutes say what the clerk wrote.
    record = {"headline": "", "summary": "", "decisions": ["Continued the hearing to January 12, 2007."]}
    page = "PUBLIC HEARINGS: The hearing was opened and continued to January 12, 2007."
    assert factcheck.check(record, "minutes", [page], meeting_date="2026-12-08")["result"] == "ok"


def test_a_put_off_date_is_checked_beside_the_agenda_and_only_where_the_item_is_put_off():
    # Held to the agenda as well: a date problem has no town spelling to apply before the agenda's check.
    record = {"kind": "recording", "headline": "One hearing continued.", "summary": "The 12 Main Street hearing was continued.",
              "decisions": ["Continued the Main Street hearing to January 12th, 2007."],
              "short_headline": "Continued to January 12, 2007", "discussion": []}
    doc = "Public hearing, 12 Main Street. We will continue to January 12th, 2007. I mean January 12, 2027."
    fc = factcheck.check(record, "recording", [doc], agenda="1. Public hearing, 12 Main Street, $500",
                         meeting_date="2026-12-08")
    assert sorted((p["field"], p["kind"]) for p in fc["problems"]) == [("decisions", "date"), ("short_headline", "date")]
    assert fc["result"] == "failed"
    # A postponement told in passing, or an earlier meeting's, isn't this meeting's.
    for text in ("The hearing, continued to November 10, 2026 at the last meeting, was closed.",
                 "Previously tabled until October 1, 2026, the item was approved.",
                 "Continued to November 10, 2026 at the previous meeting, the hearing was closed."):
        assert factcheck.put_off_before(text, "2026-12-08") == [], text
    for text in ("Voted to continue the hearing to January 12, 2007.", "Approved the plan; tabled the fee until May 1, 2026."):
        assert [p["kind"] for p in factcheck.put_off_before(text, "2026-12-08")] == ["date"], text


def test_a_recordings_check_is_given_its_meetings_date(tmp_path):
    record = {"kind": "recording", "headline": "", "summary": "",
              "decisions": ["Continued the hearing to January 12th, 2007."], "discussion": []}
    fc = summarize.recording_check(record, "We continue to January 12th, 2007.", frozenset(), set(), frozenset(), "",
                                   "City Council", "2026-12-08")
    assert [p["kind"] for p in fc["problems"]] == ["date"]
    saved = {"kind": "recording", "fact_check": {**fc, "recording_version": 2}}
    assert not factcheck.current(saved)


SIGNS = """CITY OF EXAMPLE SIGN DESIGN REVIEW COMMITTEE
Minutes of June 11, 2026
3. 44 Broadway, Wing Stop: wall sign. The Committee voted to deny the sign with conditions as presented.
Vote: 0 Yea 3 Nay
4. 12 Main Street, Corner Bakery: projecting sign. The Committee voted to approve the sign as presented.
Vote: 3 Yea 0 Nay
"""
WING_STOP = "The Committee voted to deny the sign with conditions as presented"
BAKERY = "The Committee voted to approve the sign as presented"


def test_a_decision_that_says_its_own_motion_failed_fails():
    # Denied, where the decision's own sentence tells a reader the motion to deny failed: the sign approved.
    for text in ("Motion to deny the Wing Stop sign at 44 Broadway with conditions failed 0-3.",
                 "The motion to deny the Wing Stop sign at 44 Broadway was defeated, 0-3.",
                 "Defeated a motion to deny the Wing Stop sign at 44 Broadway, 0-3.",
                 "Motion to deny the Wing Stop sign at 44 Broadway did not pass, 0-3.",
                 # A yes beside it says the same; how it failed isn't a yes; an abbreviation isn't a sentence's end.
                 "Motion to deny the Wing Stop sign at 44 Broadway failed 0-3, so the sign was approved.",
                 "Motion to deny the Wing Stop sign at 44 Broadway failed to receive approval, 0-3.",
                 "Motion to formally deny the sign of Mr. Smith's Wing Stop at 44 Broadway failed due to a tie vote."):
        found = [(p["entry"], p["kind"], p["what"]) for p in decisions((text, "denied", WING_STOP), doc=SIGNS)["problems"]
                 if p["kind"] == "outcome"]
        assert [(e, k) for e, k, _ in found] == [(1, "outcome")], text
        assert found[0][2].startswith("denied, but the decision says: "), found
    # Approved, where the decision says the motion to approve failed.
    assert [(p["entry"], p["kind"]) for p in decisions(
        ("Motion to approve the Corner Bakery sign at 12 Main Street failed for lack of a second.", "approved", BAKERY),
        doc=SIGNS)["problems"] if p["kind"] == "outcome"] == [(1, "outcome")]


def test_a_decision_with_a_failed_motion_that_agrees_with_its_outcome_passes():
    for text, outcome in (
        ("Denied the Wing Stop sign at 44 Broadway with conditions, 0-3.", "denied"),
        ("Motion to deny the Wing Stop sign at 44 Broadway carried, 3-0.", "denied"),
        # A motion about the motion to deny: reconsider, table, amend.
        ("Motion to reconsider the motion to deny the Wing Stop sign at 44 Broadway failed, 0-3.", "denied"),
        ("Motion to table the motion to deny the Wing Stop sign at 44 Broadway failed, 0-3.", "denied"),
        ("Motion to amend the motion to deny the Wing Stop sign at 44 Broadway failed, 0-3.", "denied"),
        # Several motions: how the decision ended is in another.
        ("A motion to deny the Wing Stop sign at 44 Broadway failed; the Committee then denied it with conditions, 0-3.",
         "denied"),
        ("A motion to deny the Wing Stop sign at 44 Broadway failed. The Committee then voted to deny it with "
         "conditions, 0-3.", "denied"),
        # A failed motion to approve is a denial; to deny, not an approval of its own.
        ("Motion to approve the Wing Stop sign at 44 Broadway failed, 0-3.", "denied"),
        ("Failed a motion to table the Wing Stop sign at 44 Broadway, 0-3.", "denied"),
        # "failed" about what the motion is about, not how it ended.
        ("Motion to deny the Wing Stop sign at 44 Broadway that failed inspection carried, 3-0.", "denied"),
        ("Motion to deny the Wing Stop sign at 44 Broadway because the sign failed inspection, carried 3-0.", "denied"),
        ("Voted 3-0 on a motion to deny the Wing Stop sign at 44 Broadway because it failed inspection.", "denied"),
        # Not a motion to do what the outcome says: to pass over an article, to deny reconsideration.
        ("Motion to pass over the article failed 30-100.", "approved"),
        ("A vote to deny reconsideration of the Wing Stop sign failed.", "denied"),
    ):
        assert factcheck.against_itself(text, outcome) is None, text
    assert factcheck.against_itself("Motion to deny the Wing Stop sign failed, 0-3.", "other") is None


MANCHESTER_AGENDA = """PRESENTATION
2. Presentation from the Assessor's Office regarding Manchester's 2026 Revaluation.
CONSENT AGENDA
Approve Under Supervision of the Department of Highways, subject to funding
4. 50/50 Sidewalk Petition: 1170 Page Street (residential)
REPORTS OF COMMITTEES
COMMITTEE ON COMMUNITY IMPROVEMENT
10. Recommending that the Amending Resolution for CIP C300040726 Seabrook Station be approved.
LADIES AND GENTLEMEN, HAVING READ THE CONSENT AGENDA, A MOTION WOULD BE IN ORDER THAT THE CONSENT AGENDA BE APPROVED.
REGULAR BUSINESS
23. Nominations: Water Commission
Items Removed from the Consent Agenda
24. Sidewalk petition at 12 Elm Street
"""


def section_record(sections, words):
    items = ["2026 revaluation presentation", "Sidewalk petition at 1170 Page Street", "Seabrook Station transfer",
             "Water Commission nomination", "Sidewalk petition at 12 Elm Street"][:len(sections)]
    return {"kind": "agenda", "headline": "Revaluation.", "summary": "", "items": items,
            "item_actions": ["information", "vote", "vote", "vote", "vote"][:len(sections)],
            "item_action_words": ["PRESENTATION", "Approve Under Supervision", "be approved", "Nominations:",
                                  "Items Removed from the Consent Agenda"][:len(sections)],
            "item_sections": sections, "item_section_words": words}


def test_an_items_consent_section_stands_where_its_heading_is_the_agendas():
    """A consent section is held to the heading the summary gives for it: in the agenda, and a consent agenda's, under
    a subheading of it too (Manchester's Board of Mayor and Aldermen, 2026-12-15). Other sections aren't checked."""
    record = section_record(["regular", "consent", "consent", "regular", "regular"],
                            ["PRESENTATION", "CONSENT AGENDA", "CONSENT AGENDA", "REGULAR BUSINESS",
                             "Items Removed from the Consent Agenda"])
    record["fact_check"] = factcheck.check(record, "agenda", [MANCHESTER_AGENDA])
    assert [p for p in record["fact_check"]["problems"] if p["field"] == "item_sections"] == []
    assert factcheck.shown(record, record, "agenda")["item_sections"] == record["item_sections"]
    # The heading as the agenda numbers it in its outline stands too.
    numbered = section_record(["consent", "consent"], ["8. CONSENT AGENDA", "CONSENT AGENDA"])
    numbered["fact_check"] = factcheck.check(numbered, "agenda", ["8. CONSENT AGENDA\n1. Sidewalk petition\n"])
    assert [p for p in numbered["fact_check"]["problems"] if p["field"] == "item_sections"] == []
    # A heading not in the agenda, a subheading that doesn't name the consent agenda, the heading of items taken off
    # it, and none at all: each item is shown, its section "none". Noted, never failed.
    record = section_record(["consent", "consent", "consent", "consent", "consent"],
                            ["Consent Calendar", "COMMITTEE ON COMMUNITY IMPROVEMENT", "CONSENT AGENDA", "",
                             "Items Removed from the Consent Agenda"])
    record["fact_check"] = factcheck.check(record, "agenda", [MANCHESTER_AGENDA])
    assert record["fact_check"]["result"] == "ok"
    assert [(p["entry"], p["kind"]) for p in record["fact_check"]["problems"] if p["field"] == "item_sections"] == [
        (1, "section"), (2, "section"), (4, "section"), (5, "section")]
    shown = factcheck.shown(record, record, "agenda")
    assert shown["items"] == record["items"] and shown["item_sections"] == ["none", "none", "consent", "none", "none"]
    # Checked again when the section check's version changes; none shown for an agenda with no text to look in.
    assert record["fact_check"]["item_section_version"] == factcheck.ITEM_SECTION_VERSION
    assert factcheck.current(record)
    assert not factcheck.current({**record, "fact_check": {**record["fact_check"], "item_section_version": 0}})
    # An agenda summarized before items had sections isn't checked again for them.
    older = {k: v for k, v in record.items() if k not in ("item_sections", "item_section_words")}
    older["fact_check"] = {k: v for k, v in record["fact_check"].items() if k != "item_section_version"}
    assert factcheck.current(older)
    unread = {**record, "fact_check": {**record["fact_check"], "source": "none"}}
    assert "item_sections" not in factcheck.shown(unread, unread, "agenda")
    assert "item_sections" not in factcheck.shown({k: v for k, v in record.items() if k != "fact_check"}, None, "agenda")


PAWTUCKET_AGENDA = """CITY COUNCIL MEETING
*CONSENT AGENDA (*Denotes all items on the Consent Agenda)
*CORRESPONDENCE:
*1. A resident's request for a pedestrian signal light at Newport Avenue.
*2. Piccadilly LLC Tax Stabilization Agreement Request for 30 Beecher Street - TO BE REFERRED TO THE FINANCE COMMITTEE
*3. Notice from the Office of Water Resources.
PETITIONS:
4. Petition for relocation of poles at Daggett Ave.
5. Traffic issues on Roosevelt Avenue
"""


def test_a_consent_items_action_stands_by_its_consent_agendas_heading():
    """A consent item the summary gives no action words of its own is checked by its consent agenda's heading, as the
    summary gives it for its section: whether the agenda heads its consent agenda or stars each item with a legend
    (Pawtucket's City Council, 2026-11-10), its vote or information stands, as it would with the heading as its words.
    The heading doesn't say an item is referred, so a referral given no words is still taken away; nor does a heading
    that isn't a consent agenda's, one the agenda doesn't have, or an item not on the consent agenda lend it any."""
    starred = "*CONSENT AGENDA (*Denotes all items on the Consent Agenda)"
    record = {"kind": "agenda", "headline": "Pedestrian signal.", "summary": "",
              "items": ["Pedestrian signal light request", "Piccadilly tax stabilization", "Water Resources notice",
                        "Daggett Ave. poles", "Roosevelt Avenue traffic"],
              "item_actions": ["information", "referred", "vote", "vote", "information"],
              "item_action_words": ["", "", " ", "", ""],
              "item_sections": ["consent", "consent", "consent", "none", "none"],
              "item_section_words": [starred, starred, starred, "", ""]}
    record["fact_check"] = factcheck.check(record, "agenda", [PAWTUCKET_AGENDA])
    taken = [p["entry"] for p in record["fact_check"]["problems"] if p["field"] == "item_actions"]
    assert taken == [2, 4, 5]
    assert record["fact_check"]["item_action_version"] == factcheck.ITEM_ACTION_VERSION
    assert factcheck.shown(record, record, "agenda")["item_actions"] == [
        "information", "unstated", "vote", "unstated", "unstated"]
    # Nor does it bear out a vote or information whose own phrase says the item is referred or heard.
    phrased = {**record, "item_actions": ["vote", "information", "vote", "vote", "information"],
               "items": ["Piccadilly tax stabilization, referred to the Finance Committee", "Notice of a public hearing",
                         *record["items"][2:]]}
    assert [p["entry"] for p in factcheck.item_action_problems(phrased, factcheck.letters_only(PAWTUCKET_AGENDA))][:2] == [1, 2]
    # The words it gives are checked as they are, never put back with the heading.
    assert factcheck.action_words(record, 1) == starred
    given = {**record, "item_action_words": ["Approve", "", "", "", ""]}
    assert factcheck.action_words(given, 0) == "Approve"
    assert 1 in [p["entry"] for p in factcheck.item_action_problems(given, factcheck.letters_only(PAWTUCKET_AGENDA))]
    # A heading the agenda doesn't have, one of items taken off the consent agenda, and one the summary gives for an
    # item it doesn't list on the consent agenda: none bears out the item's action.
    for sections, heading in ((["consent"], "CONSENT CALENDAR"), (["consent"], "Items Removed from Consent Agenda"),
                              (["regular"], starred)):
        other = {**record, "items": record["items"][:1], "item_actions": ["vote"], "item_action_words": [""],
                 "item_sections": sections, "item_section_words": [heading]}
        assert factcheck.item_action_problems(other, factcheck.letters_only(PAWTUCKET_AGENDA + "Items Removed from "
                                                                            "Consent Agenda\n")) != []
    # A heading with a number in the agenda's outline ("6. Consent Agenda") is one too.
    headed = {**record, "items": ["Sign at 85 South State Street"], "item_actions": ["vote"], "item_action_words": [""],
              "item_sections": ["consent"], "item_section_words": ["6. Consent Agenda"]}
    assert factcheck.item_action_problems(headed, factcheck.letters_only("6. Consent Agenda\nA. 85 South State St.\n")) == []


def test_an_item_held_back_takes_its_section_with_it():
    record = section_record(["regular", "consent", "consent"], ["PRESENTATION", "CONSENT AGENDA", "CONSENT AGENDA"])
    record["fact_check"] = {"version": factcheck.VERSION, "source": "pdf", "result": "failed",
                            "item_action_version": factcheck.ITEM_ACTION_VERSION,
                            "item_section_version": factcheck.ITEM_SECTION_VERSION,
                            "problems": [{"field": "items", "entry": 2, "kind": "amount", "what": "$1"}]}
    shown = factcheck.shown(record, record, "agenda")
    assert shown["items"] == [record["items"][0], record["items"][2]]
    assert shown["item_sections"] == ["regular", "consent"] and shown["item_actions"] == ["information", "vote"]


MOTIONS = """CITY OF EXAMPLE CITY COUNCIL
Minutes of April 7, 2026
200-26 Order: Executive Session on budgetary constraints litigation.
A motion was made by Councillor Sica, seconded by Councillor Lucas, that the Order be tabled.
The motion failed by a vote of 3-8.
201-26 Order: That the sum of $175,000 be transferred to Public Works Salaries.
A motion was made by Councillor Colon Hayes, seconded by Councillor Sica, that the Order be
approved. The motion carried by a unanimous vote.
202-26 Order: That the sum of $8,000 be appropriated for the Senior Center roof.
A motion was made by Councillor Lucas to send the Order to the Finance Committee. The motion did not carry, 4 yeas, 7 nays.
203-26 Order: Sidewalk repairs on Elm Street.
A motion was made by Councillor Sica to refer the Order to the Public Works Committee. 2 yeas, 9 nays.
204-26 Order: Lighting on Main Street.
A motion was made by Councillor Lucas, seconded by Councillor Sica, to move the Order forward to the full Council.
The motion carried by a unanimous vote.
"""


def test_an_outcome_its_words_dont_say_is_shown_without_it_and_a_contradiction_is_held_back():
    record = {"kind": "minutes", "headline": "", "summary": "",
              "decisions": ["Referred the Main Street lighting order to the full Council.",
                            "Tabled Order 200-26.",
                            "Sent the $8,000 Senior Center roof order to the Finance Committee.",
                            "Referred the Elm Street sidewalk order to the Public Works Committee.",
                            "Moved the Main Street lighting order forward to the full Council, unanimously.",
                            "Approved $175,000 for Public Works Salaries, unanimously."],
              "decision_evidence": [
                  # The quote doesn't say referred (its passage does): noted, and shown without its outcome.
                  {"outcome": "referred", "quote": "204-26 Order: Lighting on Main Street."},
                  # Tabled, where the motion to table failed.
                  {"outcome": "tabled", "quote": "that the Order be tabled. The motion failed by a vote of 3-8."},
                  # Referred, in its words, where the motion didn't carry.
                  {"outcome": "referred", "quote": "A motion was made by Councillor Lucas to send the Order to the Finance Committee."},
                  # Referred, with fewer votes for than against.
                  {"outcome": "referred", "quote": "to refer the Order to the Public Works Committee. 2 yeas, 9 nays."},
                  {"outcome": "referred", "quote": "to move the Order forward to the full Council."},
                  {"outcome": "approved", "quote": "that the Order be\napproved. The motion carried by a unanimous vote."}]}
    fc = factcheck.check(record, "minutes", [MOTIONS])
    assert [(p["entry"], p["kind"]) for p in fc["problems"]] == [(1, "unsaid"), (2, "outcome"), (3, "outcome"), (4, "outcome")]
    assert fc["result"] == "failed"
    record["fact_check"] = fc
    shown = factcheck.shown(record, record, "minutes")
    assert shown["decisions"] == [record["decisions"][0], *record["decisions"][4:]] and shown["not_shown"] == 3
    assert shown["decision_outcomes"] == [None, "referred", "approved"]
    # Only an unsaid outcome: the summary passes, and nothing is held back.
    alone = {**record, "decisions": record["decisions"][:1], "decision_evidence": record["decision_evidence"][:1]}
    alone["fact_check"] = fc = factcheck.check(alone, "minutes", [MOTIONS])
    assert fc["result"] == "ok" and [p["kind"] for p in fc["problems"]] == ["unsaid"]
    shown = factcheck.shown(alone, alone, "minutes")
    assert shown["decisions"] == alone["decisions"] and shown["decision_outcomes"] == [None] and "not_shown" not in shown


def test_more_of_an_outcomes_own_words():
    for outcome, text, quote in (
        # Sent on to a body by name, with words between.
        ("referred", "Referred the TLSS item.", "Motion to send this to TLSS. All in favor."),
        ("referred", "Referred the policy to City Council.", "The Committee agreed to advance this to City Council for consideration."),
        ("referred", "Forwarded the bid waiver to the Board of Finance.",
         "to authorize the Department of Public Works to forward a request for a bid waiver to the Board of Finance"),
        ("referred", "Sent the ordinance to the City Council.",
         "The Committee agreed to submit the ordinance, with the edit on non-public meetings, to the City Council."),
        ("referred", "Moved the pre-K pilot to the full board, 3-0.",
         "I'd be looking for a motion to move that topic along to the full board as well."),
        ("referred", "Sent the stipend to Council as a whole.", "to send this to Council as a whole."),
        # A committee keeping an item, words between.
        ("continued", "Kept the pay-to-play ordinance amendment in committee.", "RESULT: KEPT IN COMMITTEE"),
        ("tabled", "Kept the noise ordinance resolution in committee.", "Motion by Councilor Callahan to keep the paper in committee"),
        ("continued", "Kept the draft ordinance in committee, 4-0.", "Smith motioned that this remains in committee."),
        # Put off to a later meeting.
        ("continued", "Moved the hearing for 90 Gridley Street to next month.", "This hearing was moved to next month."),
        ("continued", "Moved Application #2577 to the October 26, 2026 meeting.",
         "Motion to move Application #2577 to the October 26, 2026, regular meeting of the Commission."),
        ("continued", "Continued the Treble Rd item.", "Leave on agenda for another month."),
        ("continued", "Continued the tree tour policy to October.", "This item will remain on the agenda for October."),
        ("continued", "Continued the review to the next agenda.", "This will be added to the next agenda."),
        # Taken off.
        ("withdrawn", "Policy JIH was removed from the policy list.", "Policy JIH was removed."),
        ("withdrawn", "Policy BBBA was pulled from the agenda.", "Mr. Thiele noted that Policy BBBA is being pulled."),
        ("withdrawn", "Withdrew the motion on the TIF.", "Councilor Cote rescinded his motion."),
    ):
        assert factcheck.in_its_words(outcome, text, quote), quote
    for outcome, text, quote in (
        # Not a body: "to" a time or a place, or a move that isn't on to anyone.
        ("referred", "Referred the sidewalk repair.", "the motion would be to add it to the sidewalk repair list"),
        ("referred", "Referred the matter.", "Motion to send letters out to residents."),
        ("continued", "Continued the item.", "Motion to move approval of the item. All in favor."),
        ("tabled", "Kept the item.", "Kept the item in the budget; the committee approved it."),
        ("withdrawn", "Withdrew the item.", "Motion to approve the item. All in favor."),
    ):
        assert not factcheck.in_its_words(outcome, text, quote), quote


def test_an_outcome_another_outcomes_words_contradict_is_held_back():
    # The quote, or the decision, says it was approved, or says another outcome, where it lacks its own words.
    for decision, outcome, quote in (
            ("Tabled the $175,000 transfer to Public Works Salaries.", "tabled",
             "that the Order be\napproved. The motion carried by a unanimous vote."),
            ("Withdrew the Main Street lighting order.", "withdrawn", "to move the Order forward to the full Council."),
            ("Approved $175,000 for Public Works Salaries, unanimously.", "referred",
             "that the Order be\napproved. The motion carried by a unanimous vote.")):
        kinds = [p["kind"] for p in decisions((decision, outcome, quote), doc=MOTIONS)["problems"]]
        assert "outcome" in kinds and "unsaid" not in kinds, decision
    # Not a noun that reads as a yes ("the appointment"), nor an akin outcome's words (held: tabled or continued).
    assert factcheck.says_otherwise("continued", "Held the appointment.",
                                    "The Mayor's Appointment of Alphonse Wright was held under the rules.") is None
    assert factcheck.says_otherwise("referred", "Recommended the order to the full council.", "Recommend: refer") is None
    assert factcheck.says_otherwise("continued", "Held policy JLA.", "Policy JLA: Removed") == ": Removed"
    # A motion carrying is the hold's, or the referral's: "Motion Passes", "moved to approve ... and forward this item
    # to the full Board".
    assert factcheck.says_otherwise("continued", "Continued the ordinance to November 19.",
                                    "Motion to put this item on the agenda for November 19 Final Resolution: Motion Passes") is None
    assert factcheck.says_otherwise("recommended", "Recommended revisions to Fiscal 924.",
                                    "it was moved to approve the proposed revisions, and forward this item to the full Board") is None
    # Withdrawn's words: not an item pulled from consent to be voted on, nor a motion to rescind another vote.
    for quote in ("Item 5 was pulled from the consent agenda. Motion to approve carried 5-0.",
                  "Motion to rescind the vote of October 3 carried 6-1.", "to approve the removal of two trees"):
        assert not factcheck.SAYS["withdrawn"].search(quote), quote


def test_a_recording_isnt_held_to_a_minutes_outcome_shown_without_it():
    minutes = {"kind": "minutes", "headline": "", "summary": "",
               "decisions": ["Referred the Main Street lighting order to committee."],
               "decision_evidence": [{"outcome": "referred", "quote": "204-26 Order: Lighting on Main Street."}]}
    minutes["fact_check"] = factcheck.check(minutes, "minutes", [MOTIONS])
    assert [p["kind"] for p in minutes["fact_check"]["problems"]] == ["unsaid"]
    recording = {"kind": "recording", "summary": "The council approved the Main Street lighting order.", "discussion": []}
    assert factcheck.against_minutes(recording, minutes) == []
    # Given its outcome, as before, the recording is held to it.
    minutes["fact_check"] = {**minutes["fact_check"], "problems": []}
    assert factcheck.against_minutes(recording, minutes)


def test_a_recording_quote_may_slip_by_a_word_or_two():
    heard = ("All right. Hearing no clear consensus, I think it makes sense for us to table this. The Board, via voice "
             "vote, voted 8-0 to table the noise ordinance amendment. Councilor Sica made the motion to table the noise amendment. Okay, so the motion was um do you support moving "
             "the item to the next agenda, with the changes the solicitor asked for, and with the report the "
             "department of public works will give the board on the cost of the work? Yes. Okay, so the motion passes. "
             "Motion carried 8-1.")
    recording, pdf = factcheck.Located(heard, factcheck.SLIPS), factcheck.Located(heard)
    # A word repeated, or heard another way.
    for quote in ("The Board, via voice voice, voted 8-0 to table the noise ordinance amendment.",
                  "Councillor Sica made the motion to table the noise amendment."):
        assert recording.find(quote) and not pdf.find(quote), quote
    # A first word the transcript doesn't have.
    quote = "Um, hearing no clear consensus, I think it makes sense for us to table this."
    assert recording.find(quote) and not pdf.find(quote)
    # A part after "..." found where its words go on, not only where its first words are first heard.
    quote = "via voice vote, voted 8-0 to table the noise ordinance amendment. ... Okay, so the motion passes."
    assert recording.find(quote) and not pdf.find(quote)
    # Never a figure, or a word that says how a vote went, in the quote or in the transcript in its place.
    for quote in ("The Board, via voice vote, voted 8-1 to table the noise ordinance amendment.",
                  "The Board, via voice vote, voted unanimously to table the noise ordinance amendment.",
                  "Okay, so the motion was um do you support moving the item? Yes. Okay, so the motion failed.",
                  "Okay, so the motion passes. Motion carried 8-0.",
                  "Okay, so the motion passes. Motion failed 8-1."):
        assert not recording.find(quote), quote
    # Nor more than one word in each six of the quote's, or two in all.
    for quote in ("Hearing no clear consensus, I think it really makes good sense for them to table this.",
                  "The Board, via voice voice, voted 8-0 to table the noise ordnance amendmint."):
        assert not recording.find(quote), quote


def test_a_result_past_the_passage_holds_back_an_outcome_its_words_dont_say():
    doc = ("5. Senior Center roof\nCouncilor Lucas moved to send the roof order to the Finance Committee.\n"
           "Councilor Sica moved for a roll call vote on the motion to send it. The motion was withdrawn.\n"
           "6. Elm Street\nCouncilor Sica moved to take up the Elm Street item next month.\n"
           "Councilor Lucas moved for a roll call vote. Motion carried 9-0.\n7. Main Street\n"
           "The motion to postpone the Main Street item failed 2-7.\n"
           "TABLED IN COMMITTEE - None\n")
    # Withdrawn, past the passage, where the decision says referred: held back.
    assert [p["kind"] for p in decisions(("Referred the roof order to Finance.", "referred",
                                          "Councilor Lucas moved to send the roof order"), doc=doc)["problems"]] == ["outcome"]
    # Carried, or nothing past it before the next item's heading (whose motion failed): shown without its outcome.
    assert [p["kind"] for p in decisions(("Continued the Elm Street item.", "continued",
                                          "Councilor Sica moved to take up the Elm Street item"), doc=doc)["problems"]] == ["unsaid"]
    # Nor a section's heading.
    heading = "Councilor Lucas recommended the plan to the board.\nTABLED IN COMMITTEE - None\n"
    assert [p["kind"] for p in decisions(("Referred the plan to the board.", "referred", "Councilor Lucas recommended the plan"),
                                         doc=heading)["problems"]] == ["unsaid"]


def test_an_approval_or_a_no_holds_back_an_outcome_its_words_dont_say():
    doc = COUNCIL + ("202-26 Order: Linden Street playground.\nA motion was made by Councillor Sica that the Order be "
                     "approved. The motion carried, 9-2.\n203-26 Petition: Special permit, 9 Oak St.\nA motion was made by "
                     "Councillor Lucas that the permit be denied. The motion carried, 11-0.\n")
    for decision, outcome, quote in (
            ("Withdrew the Linden Street playground order.", "withdrawn", "that the Order be approved. The motion carried, 9-2."),
            ("Continued the 9 Oak St special permit to May.", "continued", "that the permit be denied. The motion carried, 11-0.")):
        kinds = [p["kind"] for p in decisions((decision, outcome, quote), doc=doc)["problems"]]
        assert "outcome" in kinds and "unsaid" not in kinds, decision


def test_a_slip_never_changes_a_result_a_figure_or_an_outcome():
    heard = ("Thank you all. So on the request at the corner lot, the variance is hereby denied. Policy BBBA on field "
             "trips will now be kept on the agenda. Denied the variance for twelve Elm Street by the board tonight. "
             "Councilor Cote then restated his motion on the TIF application. The board voted to decline the gift of "
             "the bench from the garden club. The board set a budget of fifteen thousand dollars for the fence.")
    located = factcheck.Located(heard, factcheck.SLIPS)
    for quote in ("So on the request at the corner lot, the variance is hereby granted",
                  "Policy BBBA on field trips will now be removed",
                  "Granted the variance for twelve Elm Street by the board tonight.",
                  "Councilor Cote then rescinded his motion on the TIF application.",
                  "The board voted to accept the gift of the bench from the garden club.",
                  "The board set a budget of fifty thousand dollars for the fence."):
        assert not located.find(quote), quote


def test_a_later_part_isnt_another_items_result():
    heard = ("Motion to approve the fence at 12 Elm Street. Second. All in favor? Okay, so the motion fails. "
             + "Next item. Discussion of the parking lot lights and the cost of the work. " * 30
             + "Motion to approve the lights. Second. Okay, so the motion passes.")
    located = factcheck.Located(heard, factcheck.SLIPS)
    assert not located.find("Motion to approve the fence at 12 Elm Street. ... Okay, so the motion passes.")


def test_a_recording_quote_is_found_or_not_in_bounded_time():
    import time
    vote = "So moved. Second. Thank you. All in favor? Aye. Any opposed? Okay. Thank you. The motion carries. "
    heard = "".join(f"Item {n}. " + vote for n in range(60))
    quote = "So moved. Second. Thank you. All in favor? Aye. Any opposed? Okay. Thank you kindly. The motion carries."
    started = time.monotonic()
    factcheck.Located(heard, factcheck.SLIPS).find(quote)
    factcheck.Located(heard, factcheck.SLIPS).find("Thank you. ... Thank you. ... Thank you. ... Thank you. ... Thank you. ... carries")
    assert time.monotonic() - started < 5


def test_the_wider_words_arent_any_move_or_capital():
    for outcome, words in (("continued", "The board then moved to the next item on the agenda."),
                           ("continued", "We'll move on to the next item."),
                           ("referred", "Motion to return to Open Session."),
                           ("withdrawn", "voted to remove the dead trees on Elm Street, 5-0"),
                           ("withdrawn", "The contractor pulled the building permit.")):
        assert not factcheck.SAYS[outcome].search(words), words


def test_a_committee_approving_what_it_sends_on_isnt_another_outcome():
    for outcome, quote in (("recommended", "it was moved to approve the proposed revisions, and forward this item to the full Board"),
                           ("referred", "Motion made by Councilor Bergman, seconded by Councilor Grant, to approve the motion as presented.")):
        assert factcheck.says_otherwise(outcome, "Sent the revisions on.", quote) is None, quote
    assert factcheck.says_otherwise("continued", "Held the order.", "seconded by Councilor Grant. Hold for review.") is None


def test_a_slip_is_only_a_word_that_says_nothing_or_one_heard_another_way():
    heard = ("The board said the plan was disapproved tonight by all. The committee voted on the appeal and it was "
             "upheld. Then the board voted to overturn the decision of the inspector. The board dismissed the "
             "appeal of the owner. The council voted to decrease the sewer rate for the year. "
             "Thank you, Councilor. Hearing no clear consensus on the fence, we'll move on. Then the budget. "
             "Councilor Sykes is going to move that order 682627 be postponed indefinitely.")
    located = factcheck.Located(heard, factcheck.SLIPS)
    # Never a part of the transcript's word, a word left out that says something, or one heard as its opposite.
    for quote in ("The board said the plan was then approved tonight by all.",
                  "The committee voted on the appeal and it was overturned",
                  "Then the board voted to uphold the decision of the inspector.",
                  "The board sustained the appeal of the owner.",
                  "The council voted to increase the sewer rate for the year."):
        assert not located.find(quote), quote
    # A word that says nothing, at the start; a first word heard another way.
    for quote in ("So hearing no clear consensus on the fence, we'll move on.",
                  "Councillor Sykes is going to move that order 682627 be postponed indefinitely."):
        assert located.find(quote), quote
    assert factcheck.near_spelling("councillor", "councilor") and not factcheck.near_spelling("increase", "decrease")


def test_a_recording_quote_isnt_kept_from_a_match_by_others_that_go_nowhere():
    doc = "Thank you so much, and " * 2000 + "the fence at Elm Street is approved."
    quote = "Thank you so much ... thank you so much ... thank you so much ... the fence at Elm Street is approved."
    assert factcheck.Located(doc).find(quote)
    # A recording's quote may not be found here (each place it may start has its share of tries), but it's quick.
    import time
    started = time.monotonic()
    factcheck.Located(doc, factcheck.SLIPS).find(quote)
    assert time.monotonic() - started < 10


def test_a_later_part_may_follow_its_own_motions_vote():
    heard = ("Motion to approve the fence at 12 Elm Street. Second. Okay, so the motion was um "
             + "discussed at length by the board and the neighbors and the building inspector. " * 3
             + "All in favor? Aye. Okay, so the motion passes.")
    assert factcheck.Located(heard, factcheck.SLIPS).find("Motion to approve the fence at 12 Elm Street. ... Okay, so the motion passes.")


def test_a_warrant_article_or_an_items_title_isnt_another_outcome():
    assert factcheck.says_otherwise("withdrawn", "Withdrew Article 12 on the Elm Street easement.",
                                    "Article 12: To see if the Town will vote to authorize the Select Board to acquire "
                                    "an easement on Elm Street") is None
    assert factcheck.says_otherwise("referred", "Referred the inspection order.",
                                    "Order: Inspection of failed septic systems on Lake Road.") is None
    assert factcheck.says_otherwise("tabled", "Tabled the plan.", "Councilor Lee would not support it yet") is None
    assert factcheck.says_otherwise("continued", "Continued the permit.", "Special Permit: Granted, 5-0") == "Granted"


def test_a_word_heard_another_way_is_a_name():
    heard = ("the zoning board then voted to set a maximum of three units per lot. The hearing was continued to "
             "Thursday, the board said, at seven. It was continued to the July meeting of the planning board. Then the "
             "mayor vetoed the ordinance on parking in the downtown. The board voted to table the noise ordinance amendment.")
    located = factcheck.Located(heard, factcheck.SLIPS)
    for quote in ("the zoning board then voted to set a minimum of three units per lot",
                  "the hearing was continued to Tuesday the board said",
                  "continued to the June meeting of the planning board",
                  "then the mayor voted the ordinance on parking in the downtown",
                  "The board voted to table the noise ordnance amendment."):
        assert not located.find(quote), quote


def test_a_quote_that_says_the_item_was_denied_or_confirmed_holds_back_an_unsaid_outcome():
    for outcome, quote in (("tabled", "The board denied the variance for 12 Elm Street, 3-2."),
                           ("tabled", "The council rejected the request for a curb cut on Main Street."),
                           ("continued", "The Council confirmed the appointment of Jane Doe to the Library Board."),
                           ("withdrawn", "The council enacted the fence ordinance as amended.")):
        assert factcheck.says_otherwise(outcome, "Put the item aside.", quote), quote


def test_a_motion_to_approve_that_carried_isnt_tabled_continued_or_withdrawn():
    doc = ("4. Budget transfer\nMotion to approve the budget transfer of $12,000 to the highway account. Motion carried 5-0.\n"
           "5. Zoning amendment\nMotion to approve the zoning amendment. Motion failed 2-3.\n")
    for outcome in ("tabled", "continued", "withdrawn"):
        kinds = [p["kind"] for p in decisions(("Put off the budget transfer.", outcome,
                                               "Motion to approve the budget transfer of $12,000 to the highway account."),
                                              doc=doc)["problems"]]
        assert "outcome" in kinds and "unsaid" not in kinds, outcome
    # Referred isn't held to it: a committee's motion to approve often sends the item on.
    assert [p["kind"] for p in decisions(("Sent on the budget transfer.", "referred",
                                          "Motion to approve the budget transfer of $12,000 to the highway account."),
                                         doc=doc)["problems"]] == ["unsaid"]


def test_withdrawn_and_referred_words_arent_a_pull_for_discussion_a_removal_or_a_state_agency():
    for quote in ("Item 7 was pulled for separate discussion. Motion to approve Item 7. Motion carried 5-0",
                  "that the dead trees on Elm Street be removed"):
        assert not factcheck.SAYS["withdrawn"].search(quote), quote
    for quote in ("Policy JIH was removed.", "The item was removed from the agenda.", "Item 5 was pulled by the applicant."):
        assert factcheck.SAYS["withdrawn"].search(quote), quote
    assert not factcheck.SAYS["referred"].search(
        "to submit the grant application to the state Department of Environmental Protection")


def test_a_short_quote_has_no_first_word_to_slip():
    # Five words: no slip to spend (one in each SLIP_WORDS).
    located = factcheck.Located("All right. Hearing no consensus here. Then the board moved on to the next item.", factcheck.SLIPS)
    assert not located.find("Um, hearing no consensus here.")
    assert located.find("Um, then the board moved on to the next item.")


# Boston's Retirement Board's agenda of 2026-12-22 was the city's memo of the board's 2026 meeting dates.
SCHEDULE_MEMO = """TO: CITY CLERK
FROM: EXECUTIVE OFFICER
RE: MEETING DATES & STANDARD AGENDA FOR CY26
Please know that Boston Retirement Board meetings shall take place in the Board Room, Room 816, and commence at 9:00 a.m.:
Wednesday, January 21, 2026
Wednesday, December 16, 2026
The standard administrative session agenda is as follows:
Convene Meeting (Introduction of Members & Guests)
Outstanding/Ongoing Investment Issues
"""


def test_text_about_what_the_model_was_given_is_found_by_its_words():
    about = [
        "No agenda for this meeting appears in the document provided.",
        "The document is a memo listing 2026 meeting dates and a standard agenda.",
        "This PDF lists the board's meeting dates.",
        "The vote count isn't in the document.",
        "It is unclear from the text who seconded the motion.",
        "The document appears to be a cover letter.",
        "Based on the provided text, the board meets monthly.",
        "Based on the provided agenda, the board meets monthly.",
        "Items are listed in the text given.",
        "Dates are listed, but the transcript doesn't say who voted.",
    ]
    for text in about:
        assert factcheck.about_input(text), text
    meeting = [
        "The city posted its 2026 meeting schedule here, not an agenda.",
        "Reviewed the documents provided by the developer for 12 Elm Street.",
        "Adopted the document retention policy.",
        "The text of the zoning amendment was read into the record.",
        "Approved the transcript of the March 4 hearing.",
        "Votes on the CY27 operating budget, an audit services RFP, and a real estate search.",
        "Public hearing on the Housing Production Plan; the plan is posted as a PDF on the city's website.",
        "No agenda items were taken up after the vote.",
        "Text amendments to the sign bylaw.",
        "No agenda was provided to members 48 hours in advance, as the Open Meeting Law requires.",
        "No agenda was included with the posting; the city posted its meeting schedule.",
        "The document outlines 300 new units on Elm Street.",
        "The commission reviewed the deed; the document shows a 20-foot easement.",
        "Members said the materials provided were incomplete.",
        "The selectboard reviewed the text provided and voted to adopt it.",
        "The PDF of the budget is posted on the town website.",
        "He asked that his letter be entered in the transcript.",
        "Errors were found in the transcript.",
        "The transcript is available on the town's website.",
    ]
    for text in meeting:
        assert factcheck.about_input(text) is None, text


def test_a_summary_about_its_input_isnt_shown_checked_or_not():
    """The Boston headline was shown though its summary's check failed: the check hides only an entry with a problem
    of its own, and "No agenda ... in the document provided" has no number or name to fail. It's found by its words
    now, in a summary checked before it was looked for, and in one never checked."""
    record = {"kind": "agenda", "headline": "No agenda for this meeting appears in the document provided.",
              "short_headline": "No agenda in the document provided",
              "summary": "The document is a memo listing 2026 meeting dates and a standard agenda. Meetings start at 9:00 a.m.",
              "items": ["Investment issues", "Items from the text provided"]}
    for fc in (None, {"version": factcheck.VERSION, "source": "pdf", "result": "failed",
                      "problems": [{"field": "summary", "kind": "date", "what": "December 22, 2026"}]},
               {"version": factcheck.VERSION, "source": "ai", "result": "ok", "problems": []}):
        saved = {**record, **({"fact_check": fc} if fc else {})}
        shown = factcheck.shown(saved, saved, "agenda")
        assert shown["headline"] == "" and shown["short_headline"] == ""
        assert shown["summary"] == "Meetings start at 9:00 a.m."
        assert shown["items"] == ["Investment issues"] and shown["not_shown"] == 1
    # A translation leaves out the same headline and item, and its summary whole, whose sentences can't be matched.
    spanish = {"headline": "No aparece ninguna agenda en el documento.", "short_headline": "Sin agenda",
               "summary": "El documento es un memorando.", "items": ["Inversiones", "Puntos del texto"]}
    shown = factcheck.shown(spanish, record, "agenda", "es")
    assert shown["headline"] == "" and shown["summary"] == "" and shown["items"] == ["Inversiones"]
    # A summary that writes about the meeting is shown as it was.
    fine = {"kind": "agenda", "headline": "The city posted its 2026 meeting schedule here, not an agenda.",
            "summary": "", "items": []}
    assert factcheck.shown(fine, fine, "agenda") is fine


def test_the_check_records_a_summary_about_its_input():
    record = {"kind": "agenda", "headline": "No agenda for this meeting appears in the document provided.",
              "summary": "The document is a memo listing 2026 meeting dates and a standard agenda.", "items": []}
    fc = factcheck.check(record, "agenda", [SCHEDULE_MEMO])
    # Recorded, and hidden by its kind, but not held against the summary's facts, which the memo has.
    assert fc["result"] == "ok"
    assert {(p["field"], p["kind"]) for p in fc["problems"]} == {("headline", "input"), ("summary", "input")}
    # Found once, though shown() looks again.
    shown = factcheck.shown({**record, "fact_check": fc}, {**record, "fact_check": fc}, "agenda")
    assert shown["headline"] == shown["summary"] == ""
    assert factcheck.check({**record, "headline": "The city posted its 2026 meeting schedule here, not an agenda.",
                            "summary": "Meetings are on Wednesdays at 9:00 a.m."}, "agenda", [SCHEDULE_MEMO])["problems"] == []
    # A summary field that isn't text is passed over, not a crash.
    assert factcheck.input_problems({"headline": 5, "summary": 5, "items": [None, 5]}, "agenda") == []


def test_a_quote_doesnt_skip_a_not_before_its_next_word():
    """What a quote may skip of the document's own text (a page header, a line number) isn't a "not", "never" or "n't"
    just before its next word: "did pass" isn't found in "did not pass". A roll call's aside between two of a quote's
    names ("not present", "Opposed? No.") is skipped as before."""
    for doc, quote in (("The motion did not pass 3-4.", "The motion did pass"),
                       ("The town cannot approve the transfer.", "The town can approve the transfer"),
                       ("The motion didn't carry.", "The motion did carry"),
                       ("The motion didnt carry.", "The motion did carry"),
                       ("The board never approved the plan.", "The board approved the plan"),
                       ("The town can't approve the transfer.", "The town can approve the transfer"),
                       ("The motion did not\n12\npass 3-4.", "The motion did pass"),
                       # A quote long enough that its last words may be found in another order (IN_ORDER).
                       ("On a motion by Councilor Smith, seconded by Councilor Jones, the Council did not pass the order.",
                        "On a motion by Councilor Smith, seconded by Councilor Jones, the Council did pass the order")):
        for slips in (0, factcheck.SLIPS):
            assert factcheck.Located(doc, slips).find(quote) == [], (doc, slips)
    for doc, quote in (("Councilor Ruiz, yes. Councilor Diaz, not present. Councilor Lee, yes.",
                        "Councilor Ruiz, yes. Councilor Lee, yes."),
                       ("All in favor? Aye. Opposed? No. The ayes have it.", "All in favor? Aye. The ayes have it."),
                       ("Motion by Councilor Smith to hire the agent\nand approve the plan.",
                        "Motion by Councilor Smith to hire and approve the plan"),
                       ("Motion by Councilor Smith, seconded\n12\nCITY OF SALEM\nby Councilor Jones to approve.",
                        "Motion by Councilor Smith, seconded by Councilor Jones to approve.")):
        for slips in (0, factcheck.SLIPS):
            assert factcheck.Located(doc, slips).find(quote), (doc, slips)


def test_a_quote_with_a_dotted_capital_i_is_found_where_it_is():
    """"İ" lowercased is two characters: the document's text keeps one for it, so a quote is found where it is, in the
    document's own characters, and a name with it is matched with or without its dot."""
    doc = "Motion by Councilor İnal to approve the İstanbul sister city agreement. Motion carried 5-0. Next item."
    located = factcheck.Located(doc)
    assert len(located.text) == len(located.at)
    for quote, found in (("approve the İstanbul sister city agreement", "approve the İstanbul sister city agreement"),
                         ("Motion carried 5-0", "Motion carried 5-0"), ("Councilor Inal to approve", "Councilor İnal to approve"),
                         ("COUNCILOR İNAL", "Councilor İnal")):
        assert [doc[s:e] for s, e in located.find(quote)] == [found], quote
    assert factcheck.fold("İnal ﬁnal") == "inalfinal"
    # In a recording, where a word heard another way is read against the transcript's word.
    heard = factcheck.Located("Councilor İnalle moved to approve the plan. All in favor. Motion carries.", factcheck.SLIPS)
    assert heard.find("Councilor Inalle moved to approve the plan")


def test_a_committee_report_accepted_isnt_the_item_approved():
    """Salem's City Council (2026-10-22): a committee recommends an item remain in committee, and the council votes
    "to accept the report and adopt the recommendation". The item was kept, not approved: the decision is shown
    without its outcome, not held back. A yes to the item itself still is."""
    doc = ("#518-COMMITTEE ON PUBLIC HEALTH, SAFETY AND THE ENVIRONMENT\nCOMMITTEE REPORT- CAMPING ORDINANCE\n\n"
           "Councillor Hapworth offered the follow report of the Committee on Public Health, Safety and the Environment "
           "to whom was referred the matter of discussing amendments relative to the Camping Ordinance.\n\n"
           "Has considered said matter and would recommend the matter remain in committee.\n\n"
           "It was voted to accept the report and adopt the recommendation.\n\nDiscussion:\n")
    located = factcheck.Located(doc)
    quote = "It was voted to accept the report and adopt the recommendation."
    for outcome in ("tabled", "continued"):
        found = factcheck.anchored("Kept the camping ordinance amendments in committee", {"quote": quote, "outcome": outcome},
                                   located, frozenset(), set())
        assert [p["kind"] for p in found] == ["unsaid"], outcome
    assert factcheck.approval_carried("tabled", "Motion to accept the committee's report", [(True, "Motion carried 5-0")]) is None
    assert factcheck.approval_carried("tabled", "Motion to approve the budget transfer", [(True, "Motion carried 5-0")])
    assert factcheck.says_otherwise("tabled", "Tabled the license", "voted to accept the report and approve the license")
    assert factcheck.says_otherwise("tabled", "Tabled the plan", "voted to approve the plan with the recommendations")
