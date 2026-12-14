"""An agenda's consent agenda in one line on its meeting page (pipeline/consent.py, site/templates/agenda_list.html)."""

import json
import shutil

from pipeline import build_site, consent, factcheck


def preview(words, actions=None):
    items = [f"Item {n}" for n in range(1, len(words) + 1)]
    return {"items": items, "item_actions": actions or ["vote"] * len(items), "item_action_words": words}


def test_rows_fold_the_items_listed_under_the_consent_heading_where_they_sit():
    p = preview(["FCV", "Consent Agenda", "*CONSENT AGENDA", "Motion to approve", "Consent Agenda"])
    rows = consent.rows(p, "vote", p["items"])
    assert rows == [{"item": "Item 1"}, {"consent": ["Item 2", "Item 3", "Item 5"]}, {"item": "Item 4"}]


def test_rows_leave_an_agenda_without_a_consent_heading_as_it_is():
    p = preview(["FCV", "Refer B&F", "Motion to approve"])
    assert consent.rows(p, "vote", p["items"]) == [{"item": i} for i in p["items"]]
    # One consent item isn't folded, nor items taken off the consent agenda.
    one = preview(["Consent Agenda", "FCV"])
    assert consent.rows(one, "vote", one["items"]) == [{"item": i} for i in one["items"]]
    off = preview(["Items Removed from Consent Agenda", "Items removed from consent agenda", "FCV"])
    assert consent.rows(off, "vote", off["items"]) == [{"item": i} for i in off["items"]]


def test_rows_fold_the_items_the_summary_lists_in_the_consent_section():
    """Where the agenda summary gives each item's section, the consent agenda is folded by it, whatever its items'
    action words: a consent agenda whose items each carry a note ("be approved"), under subheadings."""
    p = {**preview(["PRESENTATION", "be approved", "be approved", "Nominations:", "be approved"]),
         "item_sections": ["regular", "consent", "consent", "regular", "consent"]}
    assert consent.rows(p, "vote", p["items"]) == [{"item": "Item 1"}, {"consent": ["Item 2", "Item 3", "Item 5"]},
                                                   {"item": "Item 4"}]
    # The section, not the words: an item whose words are a consent heading but whose section isn't consent isn't
    # folded, and one consent item alone isn't either.
    p = {**preview(["Consent Agenda", "Consent Agenda", "FCV"]), "item_sections": ["regular", "consent", "none"]}
    assert consent.rows(p, "vote", p["items"]) == [{"item": i} for i in p["items"]]
    # Only votes: a consent agenda's referrals stay in their own group, and its votes fold around them.
    p = {**preview(["refer B&F", "", "", ""], ["referred", "vote", "vote", "vote"]),
         "item_sections": ["consent", "consent", "consent", "regular"]}
    voted = ["Item 2", "Item 3", "Item 4"]
    assert consent.rows(p, "vote", voted) == [{"consent": ["Item 2", "Item 3"]}, {"item": "Item 4"}]
    # Sections that don't line up with the items shown fall back to the action words.
    p = {**preview(["Consent Agenda", "Consent Agenda", "FCV"]), "item_sections": ["consent"]}
    assert consent.rows(p, "vote", p["items"]) == [{"consent": ["Item 1", "Item 2"]}, {"item": "Item 3"}]
    # Sections with no action words beside them (a translation's preview) still fold.
    p = {"items": ["A", "B"], "item_actions": ["vote", "vote"], "item_sections": ["consent", "consent"]}
    assert consent.rows(p, "vote", ["A", "B"]) == [{"consent": ["A", "B"]}]


def test_a_consent_heading_by_its_shape():
    for words in ("Consent Agenda", "*CONSENT AGENDA *Denotes all items on Consent Agenda", "Consent Items:",
                  "APPROVAL OF CONSENT ITEMS", "Approval of the Consent Agenda", "The Consent Agenda:", "Consent",
                  "Consent Calendar", "Consent Agenda: (Motion Needed)", "D. Consent Agenda", "8. CONSENT AGENDA",
                  "VII. Consent Calendar", "Items on the Consent Agenda", "* Denotes Consent Agenda item"):
        assert consent.on_consent(words), words
    for words in ("Non-Consent Agenda", "NON-CONSENT ITEMS", "Non Consent Agenda", "D. New Business", "by unanimous consent", "Consent Items Held for Discussion", "Items Separated from Consent Agenda",
                  "Items Removed from Consent Agenda", "", None, "FCV"):
        assert not consent.on_consent(words), words


def test_rows_fold_only_the_vote_group_and_only_items_that_line_up():
    p = preview(["Consent Agenda", "Consent Agenda", "Consent Agenda"], ["information", "information", "vote"])
    info = [i for i, a in zip(p["items"], p["item_actions"], strict=True) if a == "information"]
    assert consent.rows(p, "information", info) == [{"item": i} for i in info]
    # An item held back by the fact check: the action words no longer line up with the items shown.
    held = {**preview(["Consent Agenda", "Consent Agenda", "Consent Agenda"]), "items": ["Item 1", "Item 3"],
            "item_actions": ["vote", "vote"]}
    assert consent.rows(held, "vote", held["items"]) == [{"item": "Item 1"}, {"item": "Item 3"}]
    # An action the check doubted is unstated, so its words aren't taken for its section.
    doubted = preview(["Consent Agenda", "Consent Agenda", "FCV"], ["vote", "unstated", "vote"])
    entries = ["Item 1", "Item 3"]
    assert consent.rows(doubted, "vote", entries) == [{"item": "Item 1"}, {"item": "Item 3"}]
    assert consent.rows(None, "vote", ["A"]) == [{"item": "A"}]


def test_the_consent_agenda_in_one_line_on_the_page(tmp_path):
    """The items the agenda lists on its consent agenda are one row in "Up for a vote", where they sit, that opens to
    them; the other items are as they were."""
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    changed = 0
    for path in sorted((data / "summaries").glob("*.json")):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda" and rec.get("items"):
            rec["items"] = (["Confirm the police chief"] + [f"Routine grant {n}" for n in range(1, 13)]
                            + ["Special permit for Day Court", "Referred item"])
            rec["item_actions"] = ["vote"] * 14 + ["referred"]
            rec["item_action_words"] = ["FCV"] + ["CONSENT AGENDA"] * 12 + ["FCV", "refer B&F"]
            rec["fact_check"] = {"version": factcheck.VERSION, "source": "pdf", "result": "ok", "problems": []}
            path.write_text(json.dumps(rec))
            changed += 1
    assert changed
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    pages = [p.read_text() for p in (tmp_path / "site" / "meetings").glob("20*/index.html")
             if "Routine grant 12" in p.read_text() and 'class="decision-rows"' not in p.read_text()]
    assert pages
    page = pages[0]
    vote = page[page.index('<h3 id="agenda-items">Up for a vote</h3>'):page.index("<h3>Sent to committee or department</h3>")]
    assert vote.count('<li class="consent-items"><details>') == 1
    summary = vote[vote.index("<summary>"):vote.index("</summary>")]
    assert "Consent agenda" in summary and "12 items, voted on together" in summary
    assert vote.index("Confirm the police chief") < vote.index("consent-items") < vote.index("Routine grant 1<")
    assert vote.index("Routine grant 12<") < vote.index("Special permit for Day Court")
    # Three rows: no "Show more", though the group has fourteen items.
    assert "more-items" not in vote
    # No link inside the control that opens the row (a nested interactive control); the opened row says what one is.
    assert "<a " not in summary and "in one motion" in vote


def test_the_opened_row_gives_the_towns_own_definition(tmp_path, monkeypatch):
    """Where the town's glossary has the term, the opened row gives its definition, in the town's wording."""
    from conftest import BUILT_AT, DATA_DIR
    from pipeline.config import load_config

    def with_term(town):
        config = load_config(town)
        config["glossary"] = [{"term": "consent agenda", "definition": "Items the council takes in one vote, unless "
                               "a councilor or a resident asks to take one up on its own."}]
        return config
    monkeypatch.setattr(build_site, "load_config", with_term)
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    for path in sorted((data / "summaries").glob("*.json")):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda" and rec.get("items"):
            rec["items"] = (["Confirm the police chief"] + [f"Routine grant {n}" for n in range(1, 13)]
                            + ["Special permit for Day Court", "Referred item"])
            rec["item_actions"] = ["vote"] * 14 + ["referred"]
            # The agenda's own heading, as its text has it: the page's glossary has the terms the meeting uses.
            rec["summary"] = "The council takes twelve routine grants on its consent agenda."
            rec["item_action_words"] = ["FCV"] + ["CONSENT AGENDA"] * 12 + ["FCV", "refer B&F"]
            rec["fact_check"] = {"version": factcheck.VERSION, "source": "pdf", "result": "ok", "problems": []}
            path.write_text(json.dumps(rec))
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    pages = [p.read_text() for p in (tmp_path / "site" / "meetings").glob("20*/index.html")
             if 'class="consent-items"' in p.read_text()]
    assert pages
    row = pages[0][pages[0].index('class="consent-items"'):]
    row = row[:row.index("</details>")]
    opened = row[row.index("</summary>"):row.index("<ul")]
    assert "a councilor or a resident asks" in opened and "Any member can ask" not in opened
    assert "<a " not in row[:row.index("</summary>")]


def test_the_consent_agenda_folded_by_its_items_sections_on_the_page(tmp_path):
    """An agenda whose consent items each carry a note of their own ("be approved"), folded by the section the summary
    gives each, which the fact check found in the agenda."""
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    changed = 0
    for path in sorted((data / "summaries").glob("*.json")):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda" and rec.get("items"):
            rec["items"] = (["Confirm the police chief"] + [f"Routine grant {n}" for n in range(1, 13)]
                            + ["Special permit for Day Court", "Referred item"])
            rec["item_actions"] = ["vote"] * 14 + ["referred"]
            rec["item_action_words"] = ["Nominations:"] + ["be approved"] * 13 + ["refer B&F"]
            rec["item_sections"] = ["regular"] + ["consent"] * 12 + ["regular", "consent"]
            rec["item_section_words"] = ["REGULAR BUSINESS"] + ["CONSENT AGENDA"] * 12 + ["REGULAR BUSINESS", "CONSENT AGENDA"]
            rec["fact_check"] = {"version": factcheck.VERSION, "source": "pdf", "result": "ok", "problems": [],
                                 "item_action_version": factcheck.ITEM_ACTION_VERSION,
                                 "item_section_version": factcheck.ITEM_SECTION_VERSION}
            path.write_text(json.dumps(rec))
            changed += 1
    assert changed
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    pages = [p.read_text() for p in (tmp_path / "site" / "meetings").glob("20*/index.html")
             if "Routine grant 12" in p.read_text() and 'class="decision-rows"' not in p.read_text()]
    assert pages
    vote = pages[0][pages[0].index('<h3 id="agenda-items">Up for a vote</h3>'):]
    vote = vote[:vote.index("</ul>", vote.index("Special permit for Day Court"))]
    assert vote.count('<li class="consent-items"><details>') == 1 and "12 items, voted on together" in vote
    assert vote.index("Confirm the police chief") < vote.index("consent-items") < vote.index("Special permit for Day Court")
