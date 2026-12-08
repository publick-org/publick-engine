"""The For reporters page (pipeline/reporters.py): the week's agenda items its rules pick, the town's own threshold for
a large amount, and the page as built for the tests' town."""

from datetime import date

from pipeline import reporters

TODAY = date(2026, 12, 8)


def meeting(day: str, items: list[str], actions: list[str] | None = None, **extra) -> dict:
    preview = {"items": items, **({"item_actions": actions} if actions else {})}
    return {"date": day, "status": "scheduled", "agenda": {"file": "a.pdf", "source_url": "https://city.example/a.pdf"},
            "preview": preview, "preview_en": preview, "history": [], "url": f"/meetings/{day}-x/", **extra}


def past_amounts(n: int, start: int = 1_000, step: int = 1_000) -> list[dict]:
    """n meetings in the past year, each with one item of one amount: $1,000, $2,000, ..."""
    return [meeting(f"2026-{1 + i % 11:02d}-{1 + i % 27:02d}", [f"Accept ${start + step * i:,} grant"]) for i in range(n)]


def test_amounts_read_from_an_item():
    assert reporters.amounts("$925,000 for vehicles and $2,250,000 loan order") == [925_000, 2_250_000]
    assert reporters.amounts("Pay $292,223.95 in invoices") == [292_223.95]
    assert reporters.amounts("A $1.2 million bond, and $40 for fees") == [1_200_000, 40]
    assert reporters.amounts("Approve the minutes of March 3") == []
    assert reporters.amounts("A $1.2M bond and a $500K grant") == [1_200_000, 500_000]
    assert reporters.amounts("A $1.2-million bond") == [1_200_000]


def test_threshold_is_the_towns_own_largest_tenth():
    # A city: 200 amounts, $1,000 to $200,000: the largest tenth are the top 20, from $181,000.
    threshold, counted = reporters.amount_threshold(past_amounts(200), TODAY)
    assert counted == 200 and threshold == 181_000
    # A small town: the same rule, its own amounts ($100 to $3,000), its own threshold.
    threshold, counted = reporters.amount_threshold(past_amounts(30, start=100, step=100), TODAY)
    assert counted == 30 and threshold == 2_800


def test_too_few_amounts_give_no_threshold_and_no_amount_rule():
    threshold, counted = reporters.amount_threshold(past_amounts(reporters.MIN_AMOUNTS - 1), TODAY)
    assert threshold is None and counted == reporters.MIN_AMOUNTS - 1
    assert reporters.item_reasons("Accept a $5,000,000 grant", "vote", None) == []


def test_threshold_counts_only_the_past_year():
    old = [meeting("2025-11-01", ["Accept $9,000,000 grant"])] * 50
    upcoming = [meeting("2026-12-09", ["Accept $9,000,000 grant"])] * 50
    threshold, counted = reporters.amount_threshold(old + upcoming + past_amounts(20), TODAY)
    assert counted == 20 and threshold == 19_000


def test_item_rules():
    assert reporters.item_reasons("Pay $292,223.95 in invoices", "vote", 250_000) == ["amount"]
    assert reporters.item_reasons("Pay $673 in invoices", "vote", 250_000) == []
    assert reporters.item_reasons("Public hearing on Wheeler Street parking", "hearing", None) == ["hearing"]
    # Where the agenda doesn't say what happens to an item, its words do.
    assert reporters.item_reasons("Public hearing on a wine license", "unstated", None) == ["hearing"]
    assert reporters.item_reasons("Vote on special permit for Day Court", "vote", None) == ["zoning"]
    assert reporters.item_reasons("Variance for addition, 7 Beach Rd.", "hearing", None) == ["hearing", "zoning"]
    assert reporters.item_reasons("Smart growth zoning presentation", "information", None) == ["zoning"]
    assert reporters.item_reasons("Site plan review, 12 Elm St., continued from November 10", "hearing", None) == [
        "hearing", "zoning", "continued"]
    # A board's name isn't zoning business.
    assert reporters.item_reasons("Appointment to the Zoning Board of Appeals", "referred", None) == []
    assert reporters.item_reasons("Appointment to the Board of Zoning Appeals", "referred", None) == []
    assert reporters.item_reasons("Appointment to the Zoning Hearing Board", "vote", None) == []
    assert reporters.item_reasons("Appointment to the Planning and Zoning Committee", "vote", None) == []
    assert reporters.item_reasons("Referred to the Zoning & Planning Committee", "referred", None) == []
    assert reporters.item_reasons("Report of the Planning, Zoning and Building Committee", "information", None) == []
    # The words other states use for permits.
    assert reporters.item_reasons("Conditional use permit, 4 Oak St.", "hearing", None) == ["hearing", "zoning"]
    assert reporters.item_reasons("Special exception for a home office", "vote", None) == ["zoning"]
    assert reporters.item_reasons("Two-lot subdivision, Elm Road", "vote", None) == ["zoning"]
    # Nor is a budget's variance.
    assert reporters.item_reasons("Monthly revenue variances", "information", None) == []
    assert reporters.item_reasons("Budget variance report for October", "information", None) == []
    assert reporters.item_reasons("Variance report, school food services", "information", None) == []
    # An item put off to a later meeting isn't taken up at this one.
    assert reporters.item_reasons("Public hearing on flagpole zoning rules, moved to January 12, 2027", "continued", None) == []
    assert reporters.item_reasons("Public hearing on flagpole zoning, moved to a later meeting", "unstated", None) == []
    # As on the meeting's page (pipeline/hearings.py): an item that names a public hearing and isn't put off is one,
    # whatever its action.
    assert reporters.item_reasons("Public hearing and vote on FY27 tax classification", "vote", None) == ["hearing"]
    assert reporters.item_reasons("Public hearing on parking, continued from November 10", "hearing", None) == [
        "hearing", "continued"]


def test_week_picks_items_and_says_a_revised_agenda():
    council = meeting("2026-12-08", ["Approve minutes", "Public hearing on parking", "Variance, 7 Beach Rd."],
                      ["vote", "hearing", "hearing"],
                      history=[{"at": "2026-12-05T09:00:00-05:00", "field": "agenda", "old": "1", "new": "2"}])
    quiet = meeting("2026-12-09", ["Approve minutes"])
    later = meeting("2026-12-20", ["Public hearing on the budget"])
    cancelled = meeting("2026-12-10", ["Public hearing on a license"], status="cancelled")
    week = reporters.week({"all": [council, quiet, later, cancelled]}, TODAY, None)
    assert [p["meeting"] for p in week["picked"]] == [council]
    assert [(e["text"], e["reasons"]) for e in week["picked"][0]["entries"]] == [
        ("Public hearing on parking", ["hearing"]), ("Variance, 7 Beach Rd.", ["hearing", "zoning"])]
    assert week["picked"][0]["revised"] == "2026-12-05T09:00:00-05:00"
    assert (week["start"], week["end"], week["with_agenda"], week["summarized"]) == ("2026-12-08", "2026-12-14", 2, 2)


def test_week_leaves_out_meetings_not_taking_place_as_listed():
    items = ["Public hearing on a license"]
    gone = [meeting("2026-12-09", items, status=status) for status in ("cancelled", "postponed", "rescheduled")]
    removed = meeting("2026-12-10", items, listed=False)
    doubtful = meeting("2026-12-10", items, correction={"note": "", "doubtful": True})
    held = meeting("2026-12-11", items)
    week = reporters.week({"all": [*gone, removed, doubtful, held]}, TODAY, None)
    assert [p["meeting"] for p in week["picked"]] == [held]


def test_week_lists_a_revised_agenda_with_no_items_picked():
    m = meeting("2026-12-10", ["Other business"],
                history=[{"at": "2026-12-03T10:00:00-05:00", "field": "agenda", "old": "1", "new": "2"}])
    picked = reporters.week({"all": [m]}, TODAY, None)["picked"]
    assert picked == [{"meeting": m, "entries": [], "revised": "2026-12-03T10:00:00-05:00"}]


def test_hearings_agree_with_the_meeting_page():
    """The items picked as hearings are those the meeting's page counts (hearings.held_items()), with the agenda's
    actions known or not."""
    from pipeline import hearings
    items = ["Public hearing on parking", "Public hearing on flagpoles, moved to January 12, 2027",
             "Vote to set a public hearing for December 15", "Public hearing and vote on tax classification",
             "Approve minutes"]
    for actions in (["hearing", "continued", "vote", "vote", "vote"], None):
        m = meeting("2026-12-08", items, actions)
        picked = [e["text"] for e in reporters.picks(m, None) if "hearing" in e["reasons"]]
        assert picked == [items[i] for i in hearings.held_items(m["preview_en"])], actions


def test_picks_when_the_summaries_disagree_in_length():
    # Actions that don't match the items are read as unknown; a translation with other items gives the English.
    m = meeting("2026-12-08", ["Public hearing on parking", "Approve minutes"], ["hearing"])
    m["preview"] = {"items": ["Audiencia pública"], "translated": True}
    assert reporters.picks(m, None) == [{"text": "Public hearing on parking", "english": True, "reasons": ["hearing"]}]
    m["preview"] = None
    assert reporters.picks(m, None)[0]["text"] == "Public hearing on parking"


def test_a_week_with_agendas_read_and_not():
    # A summary with no items was read: nothing is picked from it, and it isn't waiting.
    read = meeting("2026-12-09", [])
    waiting = meeting("2026-12-10", [])
    waiting.update(preview=None, preview_en=None)
    week = reporters.week({"all": [read, waiting]}, TODAY, None)
    assert (week["with_agenda"], week["summarized"], week["picked"]) == (2, 1, [])


def test_page_only_for_a_town_that_summarizes():
    assert reporters.shown({"summaries": {"model": "a-model"}})
    assert not reporters.shown({}) and not reporters.shown({"summaries": {}})


def test_week_shows_the_translation_of_each_item_picked():
    m = meeting("2026-12-08", ["Approve minutes", "Public hearing on parking"])
    m["preview"] = {"items": ["Aprobar actas", "Audiencia pública sobre estacionamiento"], "translated": True}
    entries = reporters.week({"all": [m]}, TODAY, None)["picked"][0]["entries"]
    assert entries == [{"text": "Audiencia pública sobre estacionamiento", "english": False, "reasons": ["hearing"]}]
    # Waiting for its translation: the English, marked so.
    m["preview"] = {**m["preview_en"], "english": True}
    entries = reporters.week({"all": [m]}, TODAY, None)["picked"][0]["entries"]
    assert entries == [{"text": "Public hearing on parking", "english": True, "reasons": ["hearing"]}]


def test_a_week_without_agendas():
    m = meeting("2026-12-09", [])
    m.update(agenda=None, preview=None, preview_en=None)
    week = reporters.week({"all": [m]}, TODAY, None)
    assert week["picked"] == [] and week["with_agenda"] == 0


def test_page_built_and_linked(site_dir):
    """The page in each language, linked from the meetings page, with its sections; the week it covers is the
    build's."""
    page = (site_dir / "meetings" / "reporters" / "index.html").read_text(encoding="utf-8")
    assert "<h1>For reporters</h1>" in page
    assert 'id="this-week"' in page and 'id="rules"' in page and 'id="cite"' in page
    assert "https://creativecommons.org/licenses/by/4.0/" in page and 'href="/data/"' in page
    assert ('class="picked-items"' in page) or ("No agendas have been posted" in page) or (
        "None of this week's agenda items" in page) or ("summarized yet" in page)
    assert 'href="/meetings/reporters/"' in (site_dir / "meetings" / "index.html").read_text(encoding="utf-8")


def test_page_wording_is_in_spanish():
    """Every string of the page has its Spanish in site/strings/es.po (the Spanish pages are built in
    test_spanish_site.py)."""
    import re
    from pipeline import i18n
    from pipeline.build_site import SITE_DIR
    spanish = i18n.strings("es")
    template = (SITE_DIR / "templates" / reporters.TEMPLATE).read_text(encoding="utf-8")
    texts = re.findall(r'_\("([^"]+)"\)', template) + [
        re.sub(r"\{\{ (\w+) \}\}", r"%(\1)s", " ".join(t.split()))
        for t in re.findall(r"\{% trans[^%]*%\}(.*?)\{% endtrans %\}", template, re.S)]
    assert len(texts) > 20
    assert [t for t in texts if (None, t) not in spanish] == []
