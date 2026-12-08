"""Where a decision sends its item next, as the minutes say it (pipeline/next_step.py), on the home page's rows."""

from pipeline import build_site, next_step

BOARDS = next_step.boards([{"body": b} for b in ("City Council", "City Council Budget & Finance Committee", "Finance Committee",
                                                 "Planning Board", "Conservation Commission", "Board of Aldermen")])


def test_the_board_named_where_the_minutes_send_the_item():
    cases = {
        "Recommended that the City Council accept the $759,000 conservation restriction, 3-0.": "City Council",
        "Recommended City Council permit National Grid to install a pole on Washington Street, 3-0.": "City Council",
        "Recommended Petition 315-26 favorably to the City Council by unanimous vote.": "City Council",
        "Referred to the Finance Committee a $545,649 budget transfer.": "Finance Committee",
        "Accepted the report and referred it to the Board of Aldermen.": "Board of Aldermen",
        # The longest name that fits: the committee, not the council.
        "Referred to the City Council Budget & Finance Committee the grant.": "City Council Budget & Finance Committee",
    }
    for text, board in cases.items():
        assert next_step.named(text, "Planning Board", BOARDS) == board, text


def test_nothing_where_the_minutes_name_no_board_of_the_towns():
    for text in ("Recommended final passage of R-26-080, 4-0.",  # no board named
                 "Recommended approval of One Way signs on Fairmont St.",
                 "Recommended Tonia Knisley as a new appointee to the Conservation Commission.",  # an appointment
                 "Recommended reappointing Jane Doe to the Planning Board.",
                 "Recommended that the School Committee approve the budget.",  # not one of the town's boards here
                 "Approved the site plan, 5-0.", "", None):
        assert next_step.named(text, "City Council Budget & Finance Committee", BOARDS) is None, text
    # The board deciding isn't where its item goes next.
    assert next_step.named("Recommended that the Planning Board approve it.", "Planning Board", BOARDS) is None


def meeting(body, decisions, also_index=None, main=None):
    shown = [build_site.Decision(t) for t in decisions]
    for i in main or []:
        shown[i].main = True
    return {"body": body, "body_en": body, "minutes_en": {"decisions": decisions}, "minutes_summary": {"decisions": shown},
            "also_index": also_index}


def test_the_rows_decision_is_the_one_its_also_at_is_for():
    ms = [meeting("Planning Board", ["Approved a site plan, 5-0.", "Recommended that the City Council adopt the overlay, 5-0."]),
          meeting("Planning Board", ["Approved a site plan, 5-0.", "Recommended that the City Council adopt it."], also_index=0),
          meeting("Planning Board", ["Referred to the Conservation Commission.", "Recommended that the City Council adopt it."], main=[1]),
          meeting("City Council", ["Approved the budget."])]
    ms[3]["body"] = "Concejo Municipal"  # the board's name in this language
    next_step.attach(ms)
    assert ms[0]["next_board"] == "Concejo Municipal"
    # The row's "Also at" is for a decision that names no board: nothing is said of another.
    assert ms[1]["next_board"] is None
    # Main decisions first.
    assert ms[2]["next_board"] == "Concejo Municipal"
    assert ms[3]["next_board"] is None


def test_what_the_review_found_isnt_where_an_item_goes():
    for text in ("Recommended Karen Buck to the City Council for a Public Works Commission term ending 2029.",
                 "Recommended Ann Chiampa as a Cemetery Trustee alternate to the City Council.",
                 "Recommended Russell Longendorfer to the Board of Aldermen, 4-0.",
                 "Approved Bllu Catalano's application for membership and forwarded it to the City Council.",
                 "Voted not to recommend that the City Council approve the article.",
                 "Failed, 0-6, to recommend that the City Council decrease the budget.",
                 "Recommended submitting written reports to the City Council every two months.",
                 "Recommended adding $5,000 to the Planning Board budget line."):
        assert next_step.named(text, "Conservation Commission", BOARDS) is None, text
    # The deciding board's own name, not a shorter board inside it.
    own = "City Council Budget & Finance Committee"
    assert next_step.named("Referred it back to the City Council Budget & Finance Committee for a vote.", own, BOARDS) is None
    # The first board after "to", where its name ends the phrase.
    assert next_step.named("Recommended the overlay favorably to the City Council by unanimous vote.", "Planning Board",
                           BOARDS) == "City Council"
