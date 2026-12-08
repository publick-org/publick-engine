"""An agenda item continued from an earlier meeting, its date linked to that meeting's page (pipeline/continued.py)."""

import json
import shutil

from markupsafe import Markup

from pipeline import build_site, continued


def meeting(body, day, slug=None):
    slug = slug or f"{day}-{body.lower().replace(' ', '-')}"
    return {"body": body, "body_en": body, "date": day, "url": f"/meetings/{slug}/"}


COUNCIL = [meeting("City Council", d) for d in ("2026-08-25", "2026-09-08", "2026-09-22", "2026-10-13", "2026-10-27")]
OTHERS = [meeting("Planning Board", "2026-10-07"),
          # Two of one board's meetings on one day: which one an item came from isn't known.
          meeting("Licensing Board", "2026-10-05"), meeting("Licensing Board", "2026-10-05", "2026-10-05-licensing-board-2")]
INDEX = continued.pages(COUNCIL + OTHERS)
OCT_27 = COUNCIL[-1]


def link(text, m=OCT_27):
    return str(continued.link_dates(text, m, INDEX))


def test_each_continued_from_date_links_the_same_boards_meeting_that_day():
    """Gloucester's City Council of October 27, 2026: its four items continued from earlier council meetings."""
    items = {
        "PH2026-018: zoning amendment (continued from 9/8/2026, to be withdrawn)": "2026-09-08",
        "Deacon Farm Lane (Cont. from 10/13/2026)": "2026-10-13",
        "PH2026-027 Wheeler Street tow-away zone (cont. from 9/22/26)": "2026-09-22",
        "PH2025-052 flagpoles (continued from the August 25, 2026 meeting)": "2026-08-25",
    }
    for text, day in items.items():
        html = link(text)
        assert html.count("<a ") == 1, text
        assert f'href="/meetings/{day}-city-council/"' in html, text
    assert link("Deacon Farm Lane (Cont. from 10/13/2026)").endswith('(Cont. from <a href="/meetings/2026-10-13-city-council/">10/13/2026</a>)')
    assert '<a href="/meetings/2026-08-25-city-council/">August 25, 2026</a>' in link("continued from August 25, 2026")


def test_a_date_without_the_boards_meeting_stays_plain_text():
    for text in ("Item (continued from 10/7/2026)",  # the Planning Board met that day, not the council
                 "Item (continued from 9/15/2026)",  # no meeting that day
                 "Item (continued from 10/27/2026)",  # this meeting
                 "Item (continued from 11/10/2026)",  # after it
                 "Item (continued from 13/45/2026)",  # not a date
                 "Item tabled from 9/8/2026",  # another board's referral, not read
                 "Item continued to 9/8/2026"):
        assert "<a " not in link(text), text
    # Two of the board's meetings that day.
    lic = meeting("Licensing Board", "2026-10-26")
    assert "<a " not in link("License renewal (continued from 10/5/2026)", lic)
    planning = meeting("Planning Board", "2026-10-21")
    assert 'href="/meetings/2026-10-07-planning-board/"' in link("Site plan (continued from October 7)", planning)


def test_a_date_without_its_year_is_the_last_one_before_the_meeting():
    january = meeting("City Council", "2027-01-12")
    assert 'href="/meetings/2026-10-13-city-council/"' in link("Item (cont. from 10/13)", january)
    assert 'href="/meetings/2026-09-22-city-council/"' in link("Item (cont. from Sept. 22)", OCT_27)


def test_a_date_without_its_year_is_never_the_meetings_own_day_a_year_back():
    """"Continued from 10/27" on the October 27 agenda, or "from 11/10" (a slip for "to"), isn't last year's meeting."""
    last_year = continued.pages(COUNCIL + [meeting("City Council", "2025-10-27"), meeting("City Council", "2025-11-10")])
    for text in ("Item (continued from 10/27)", "Item (continued from 11/10)"):
        assert "<a " not in str(continued.link_dates(text, OCT_27, last_year)), text
    # February 29 in a year without one isn't a date there, and the year before is more than half a year back.
    leap = continued.pages([meeting("City Council", "2028-02-29")])
    assert "<a " not in str(continued.link_dates("Item (cont. from 2/29)", meeting("City Council", "2029-01-09"), leap))
    # A two-digit year in the century before the meeting's, where that's the one before it.
    old = continued.pages([meeting("City Council", "1999-09-08")])
    assert "<a " in str(continued.link_dates("Item (cont. from 9/8/99)", meeting("City Council", "2000-01-11"), old))


def test_the_spanish_translation_of_the_words():
    html = link("Wheeler Street (continuada desde el 22 de septiembre de 2026).")
    assert '(continuada desde el <a href="/meetings/2026-09-22-city-council/">22 de septiembre de 2026</a>).' in html
    assert "<a " not in link("Wheeler Street (continuada desde el 23 de septiembre de 2026)")
    for text in ("continuada desde la reunión del 8 de septiembre de 2026", "continuado de la reunión del 8 de septiembre",
                 "continuación del 8 de septiembre de 2026", "continuación del tema del 8 de septiembre de 2026"):
        assert 'href="/meetings/2026-09-08-city-council/"' in link(text), text
    planning = meeting("Planning Board", "2026-10-21")
    assert 'href="/meetings/2026-10-07-planning-board/"' in link("continuación del 7 de octubre de 2026", planning)
    first = continued.pages([meeting("Planning Board", "2026-10-01")])
    assert "<a " in str(continued.link_dates("continuación del 1.º de octubre de 2026", planning, first))


def test_the_text_is_escaped_and_html_left_as_it_is():
    html = link("Fees & <rates> (continued from 9/8/2026)")
    assert html.startswith("Fees &amp; &lt;rates&gt; (continued from <a ")
    marked = Markup("<b>continued from 9/8/2026</b>")
    assert continued.link_dates(marked, OCT_27, INDEX) is marked


def test_the_date_is_linked_on_the_meeting_page(tmp_path):
    """On a built meeting page, an agenda item continued from the board's earlier meeting links its date; one whose
    date has no meeting of the board stays plain."""
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    meetings = json.loads((data / "meetings" / "meetings.json").read_text())
    m = next(m for m in (meetings.values() if isinstance(meetings, dict) else meetings)
             if m["slug"] == "2026-10-08-city-council-budget-and-finance-committee")
    path = data / "summaries" / f"{m['agendas'][-1]['sha256']}.json"
    rec = json.loads(path.read_text())
    rec["items"] = ["Police grant of $24,476 (continued from 9/17/2026)", "Retirement COLA (cont. from October 1, 2026)"]
    rec.pop("item_actions", None)
    path.write_text(json.dumps(rec))
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    page = (tmp_path / "site" / "meetings" / m["slug"] / "index.html").read_text()
    assert ('Police grant of $24,476 (continued from '
            '<a href="/meetings/2026-09-17-city-council-budget-and-finance-committee/">9/17/2026</a>)') in page
    assert "Retirement COLA (cont. from October 1, 2026)" in page
