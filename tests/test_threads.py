"""One item across a town's meetings (pipeline/threads.py): a decision's "Also at" line and each item number's page."""

import json
import re
import shutil

from pipeline import build_site, threads


def meeting(body, day, decisions=(), items=(), **kw):
    slug = f"{day}-{body.lower().replace(' ', '-').replace('&', 'and')}"
    decided = [build_site.Decision(t) for t in decisions]
    return {"body": body, "body_en": body, "date": day, "slug": slug, "url": f"/meetings/{slug}/", "status": "scheduled",
            "minutes_en": {"decisions": list(decisions)}, "minutes_summary": {"decisions": decided},
            "preview_en": {"items": list(items)}, "preview": {"items": list(items)}, **kw}


def council(n):
    """Council meetings whose agendas give PH numbers, enough for the shape to be the town's."""
    return [meeting("City Council", f"2026-0{m}-1{m}", items=[f"PH2026-0{m}{k}: hearing" for k in range(3)]) for m in range(1, n + 1)]


def test_a_shape_is_the_towns_when_its_documents_use_it_often():
    ms = council(3)
    assert "PH-Y-N" in threads.shapes(ms)
    # Two meetings aren't enough, nor three with one number between them.
    assert "PH-Y-N" not in threads.shapes(ms[:2])
    same = [meeting("City Council", f"2026-0{m}-11", items=["PH2026-011 again"]) for m in range(1, 7)]
    assert "PH-Y-N" not in threads.shapes(same)
    # A shape is its prefix, however the number is separated and its year written.
    assert threads.numbers_in("Approved PH 26-15 and PH-2026-016", 2026, {"PH-Y-N"}) == {"PH26-15": "PH 26-15",
                                                                                         "PH26-16": "PH-2026-016"}
    # A prefix of parts is kept whole.
    assert [n for _s, n, _w in threads.candidates("PZ-FINAL-2026-7 and XX-SD-26-03", 2026)] == ["PZ-FINAL26-7", "XX-SD26-3"]
    # Each number written one way: "PH2026-015" and "PH 2026-15" are one.
    assert {n for _s, n, _w in threads.candidates("PH2026-015 and PH 2026-15", 2026)} == {"PH26-15"}
    # A year far from the meeting's, and a sequence that could be a date ("10/26"), aren't numbers.
    assert threads.candidates("R-19-028", 2026) == []
    assert threads.candidates("on 10/26 and 165/26", 2026) == [("N/Y", "165/26", "165/26")]
    # The town's own pattern's numbers are written one way too, as a shape's.
    pattern = threads.re.compile(r"ZBA-\d{4}-\d+")
    assert set(threads.numbers_in("ZBA-2026-033 and ZBA2026-33", 2026, {"ZBA-Y-N"}, pattern)) == {"ZBA26-33"}


def test_a_lots_number_zero_isnt_an_address():
    assert threads.addresses_at("Lots at 0 Pond Street and 12 Pond Street", "Essex") == {"12 POND ST"}


def test_a_number_links_any_board_and_an_address_only_the_same_boards():
    ms = council(3) + [
        meeting("City Council", "2026-10-13", ["Continued PH2026-015 (Deacon Farm Lane) to October 27."]),
        meeting("Planning & Development", "2026-10-21", ["Recommended the Council approve PH2026-015, 3-0."]),
        meeting("City Council", "2026-10-27", ["Approved PH2026-015, the Deacon Farm Lane public way, 9-0."]),
        meeting("Zoning Board", "2026-07-09", ["Approved a fence at 24 Kondelin Rd., 5-0."]),
        meeting("Zoning Board", "2026-08-13", ["Approved a variance for 24 Kondelin Road, 5-0."]),
        meeting("Licensing Board", "2026-08-11", ["Approved a one-day license at 24 Kondelin Road."]),
        # More than ADDRESS_DAYS later.
        meeting("Zoning Board", "2027-06-10", ["Approved a sign at 24 Kondelin Road."]),
    ]
    pages = threads.attach(ms, "Gloucester")
    by_date = {m["date"]: m for m in ms}
    also = by_date["2026-10-27"]["minutes_summary"]["decisions"][0].also
    assert [o["date"] for o in also["meetings"]] == ["2026-10-13", "2026-10-21"] and also["more"] == 0
    assert [o["body"] for o in also["meetings"]] == ["City Council", "Planning & Development"]
    zba = by_date["2026-07-09"]["minutes_summary"]["decisions"][0].also
    assert [o["date"] for o in zba["meetings"]] == ["2026-08-13"] and zba["thread"] is None
    assert not hasattr(by_date["2026-08-11"]["minutes_summary"]["decisions"][0], "also")
    assert not hasattr(by_date["2027-06-10"]["minutes_summary"]["decisions"][0], "also")
    # The home page's row: the meeting's first decision with a line.
    assert by_date["2026-10-27"]["also_at"] is also
    # The number's page: every meeting with it, oldest first, the number as the oldest writes it.
    page = next(p for p in pages if p["slug"] == "ph26-15")
    assert page["number"] == "PH2026-015" and page["url"] == "/meetings/items/ph26-15/"
    assert [r["meeting"]["date"] for r in page["rows"]] == ["2026-10-13", "2026-10-21", "2026-10-27"]
    assert page["rows"][2]["lines"] == [{"kind": "decision", "text": "Approved PH2026-015, the Deacon Farm Lane public way, 9-0.",
                                         "english": False}]


def test_items_whose_other_identifier_differs_are_not_linked():
    ms = council(3) + [
        # One number at two addresses: a typo in one of them.
        meeting("Zoning Board", "2026-09-14", ["Approved ZBA-2026-33 for 40 Eastview Street, 5-0."]),
        meeting("Zoning Board", "2026-09-28", ["Continued ZBA-2026-33, a variance for 37 West Albert Street."]),
        # Two numbers at one address: two applications.
        meeting("Conservation Commission", "2026-09-02", ["Continued PH2026-041 105 Wingaersheek Road."]),
        meeting("Conservation Commission", "2026-10-07", ["Approved PH2026-042 105 Wingaersheek Road."]),
    ]
    threads.attach(ms, "Lowell", item_number=r"ZBA-\d{4}-\d+")
    for m in ms[3:]:
        assert not hasattr(m["minutes_summary"]["decisions"][0], "also"), m["date"]


def test_where_a_board_meets_isnt_an_item():
    ms = [meeting("Licensing Board", f"2026-0{n}-14", [f"Approved a banner at City Hall, 9 Dale Avenue ({n})."],
                  address="9 Dale Ave, Gloucester, MA 01930") for n in range(1, 4)]
    threads.attach(ms, "Gloucester")
    assert not hasattr(ms[0]["minutes_summary"]["decisions"][0], "also")
    # A site visit's place is the item, however often: and one meeting's place isn't where the boards meet.
    ms = [meeting("Board of Public Works", f"2026-0{n}-14", ["Approved removing the tree at 120 Ashland Avenue."],
                  location="In front of 120 Ashland Ave") for n in range(1, 4)]
    threads.attach(ms, "Springfield")
    assert hasattr(ms[0]["minutes_summary"]["decisions"][0], "also")


def test_a_meeting_page_names_two_meetings_or_the_nearest_and_how_many_more():
    days = ["2026-07-15", "2026-08-05", "2026-08-19", "2026-09-02", "2026-10-07"]
    ms = [meeting("Conservation Commission", d, [f"Continued NOI 028-3125 490R Washington Street to the next meeting ({d})."])
          for d in days]
    threads.attach(ms, "Gloucester")
    also = ms[0]["minutes_summary"]["decisions"][0].also
    assert [o["date"] for o in also["meetings"]] == ["2026-08-05"] and also["more"] == 3
    # A meeting in another year is said with its year.
    ms = [meeting("Zoning Board", "2026-12-10", ["Continued 5 Elm Street."]), meeting("Zoning Board", "2027-01-14", ["Approved 5 Elm Street."])]
    threads.attach(ms, "Gloucester")
    assert ms[1]["minutes_summary"]["decisions"][0].also["meetings"][0]["year"] is True
    # At most MOST_LINES decisions of a meeting get a line, its main ones first.
    texts = [f"Approved {n} Main Street, 5-0." for n in range(1, 6)]
    ms = [meeting("Zoning Board", "2026-07-09", texts), meeting("Zoning Board", "2026-08-13", texts)]
    ms[0]["minutes_summary"]["decisions"][4].main = True
    threads.attach(ms, "Gloucester")
    lined = [i for i, d in enumerate(ms[0]["minutes_summary"]["decisions"]) if hasattr(d, "also")]
    assert len(lined) == threads.MOST_LINES and 4 in lined
    # A meeting that wasn't held isn't another meeting that took up an item.
    ms = [meeting("Zoning Board", "2026-07-09", texts[:1]), meeting("Zoning Board", "2026-08-13", texts[:1], status="cancelled")]
    threads.attach(ms, "Gloucester")
    assert not hasattr(ms[0]["minutes_summary"]["decisions"][0], "also")


def test_the_line_on_the_meeting_page_and_the_numbers_page(tmp_path):
    """Built from the fixture town: a decision whose item number other meetings' agendas give has the line under it,
    linking one of them, and the number has its page."""
    from conftest import BUILT_AT, DATA_DIR
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    agendas = minutes = 0
    for path in sorted((data / "summaries").glob("*.json")):
        rec = json.loads(path.read_text())
        if rec.get("kind") == "agenda" and rec.get("items"):
            rec["items"] = [f"PH2026-0{agendas % 9}{n}: hearing" for n in range(3)] + ["PH2026-099: Deacon Farm Lane"]
            agendas += 1
        elif rec.get("kind") == "minutes" and rec.get("decisions"):
            rec["decisions"] = ["Approved PH2026-099, the Deacon Farm Lane public way, 9-0."] + rec["decisions"][1:]
            minutes += 1
        else:
            continue
        for key in ("fact_check", "decision_evidence", "item_actions", "decision_labels"):
            rec.pop(key, None)
        path.write_text(json.dumps(rec))
    assert agendas >= 3 and minutes
    build_site.build("gloucester", tmp_path / "site", data_dir=data, now=BUILT_AT)
    site = tmp_path / "site"
    pages = [p.read_text() for p in (site / "meetings").glob("20*/index.html") if 'class="also-at"' in p.read_text()]
    assert pages
    line = re.search(r'<span class="also-at" data-pagefind-ignore>(.*?)</span>\s*</li>', pages[0], re.S).group(1)
    assert "Also at" in line and re.search(r'<a href="/meetings/20[^"]+/">', line)
    item = (site / "meetings" / "items" / "ph26-99" / "index.html").read_text()
    assert "PH2026-099" in item and item.count('class="meeting-item"') >= 3
    # Dates that give the year get the wider column (site.css), only where the meetings span years.
    years = set(re.findall(r'<span class="meeting-when"><time datetime="(\d{4})', item))
    assert years and ("meeting-list-years" in item) == (len(years) > 1)


def test_how_many_more_links_the_numbers_page_only_where_it_has_them_all():
    ms = council(3) + [meeting("City Council", d, [f"Continued PH2026-015 at 9 Elm Street ({d})."])
                       for d in ("2026-09-08", "2026-09-22", "2026-10-13", "2026-10-27")]
    pages = threads.attach(ms, "Gloucester")
    also = ms[-1]["minutes_summary"]["decisions"][0].also
    assert also["more"] == 2 and also["thread"] == "/meetings/items/ph26-15/"
    assert next(p for p in pages if p["slug"] == "ph26-15")["years"] is False
    # One more meeting at the address, without the number: the page wouldn't have it, so the count isn't linked.
    ms.append(meeting("City Council", "2026-10-20", ["Discussed 9 Elm Street."]))
    threads.attach(ms, "Gloucester")
    assert ms[-2]["minutes_summary"]["decisions"][0].also["thread"] is None
    # A town whose pages don't have the numbers' pages links none.
    assert threads.attach(ms, "Gloucester", pages_built=False) == []
    assert ms[-2]["minutes_summary"]["decisions"][0].also["thread"] is None


def test_an_items_page_widens_its_date_column_only_where_the_dates_give_the_year():
    """item_thread.html, with a stand-in for base.html: meetings across years show "Dec 15, 2026" and get the wider
    column (site.css's meeting-list-years); those in one year show "Dec 15" in the usual one."""
    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
    from pipeline import build_site
    env = Environment(loader=ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}"}),
                                           FileSystemLoader(build_site.SITE_DIR / "templates")]),
                      autoescape=True, extensions=["jinja2.ext.i18n"])
    env.install_null_translations(newstyle=True)
    env.filters["date"] = build_site.format_date
    town = {"name": "Quincy", "state_abbr": "MA"}

    def page(*dates):
        rows = [{"meeting": {"date": d, "url": f"/meetings/{d}/", "body": "Zoning Board of Appeals"}, "lines": []}
                for d in dates]
        return env.get_template("item_thread.html").render(
            thread={"number": "ZBA26-51", "rows": rows, "years": len({d[:4] for d in dates}) > 1}, town=town)

    across = page("2026-12-15", "2027-01-12")
    assert "meeting-list-years" in across and "Jan 12, 2027" in across
    within = page("2026-11-10", "2026-12-15")
    assert "meeting-list-years" not in within and ">Dec 15<" in within
