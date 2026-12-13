"""The line under an upcoming meeting's date that says a resident can speak there (site/templates/speak_line.html,
pipeline/hearings.py)."""
import copy
import json
import re
import shutil

import pytest

from pipeline import build_site, factcheck, hearings, translate

# Gloucester's City Council of 2026-12-08, as its agenda summary gives it: two hearings held that night, one continued.
COUNCIL = {
    "headline": "Public hearings on Wheeler Street parking and Community Preservation Committee terms.",
    "summary": "The council holds public hearings on parking on Wheeler Street and on Community Preservation Committee "
               "terms, and votes on a $132,000 HarborWalk grant.",
    "items": ["Public hearing on Wheeler Street parking", "Public hearing on Community Preservation Committee terms",
              "Public hearing on shopping cart regulations, moved to January 12, 2027",
              "HarborWalk wayfinding grant of $132,000", "Snow and ice deficit spending authorization"],
    "item_actions": ["hearing", "hearing", "continued", "vote", "vote"],
    # How its agenda says to comment, as the fact check keeps it (factcheck.comment_shown()).
    "comment": {"deadline_words": "Written comments to clerk@gloucester-ma.gov by noon on December 8",
                "deadline_date": "2026-12-08", "deadline_time": "12:00", "send_to": "clerk@gloucester-ma.gov",
                "remote_words": "Members of the public may speak during public comment by Zoom"},
}
NO_COMMENT = {key: "" for key in COUNCIL["comment"]}
SPANISH_ITEMS = ["Audiencia pública sobre el estacionamiento en Wheeler Street",
                 "Audiencia pública sobre los mandatos del Comité de Preservación Comunitaria",
                 "Audiencia pública sobre las normas de carritos de compras, aplazada al 12 de enero de 2027",
                 "Subvención de $132,000 para la señalización del HarborWalk",
                 "Autorización de gasto deficitario para nieve y hielo"]
ONLY_CONTINUED = {**COUNCIL, "summary": "Public hearings, both moved to later meetings.",
                  "items": [COUNCIL["items"][2], "Public hearing on Deacon Farm Lane, moved to January 12, 2027", "Minutes"],
                  "item_actions": ["continued", "continued", "vote"],
                  "comment": {**NO_COMMENT, "send_to": "planning@gloucester-ma.gov"}}
MANY = {**COUNCIL, "items": [f"Public hearing on zoning amendment {n} for the Rocky Neck Cultural District and its "
                             "surrounding marine industrial parcels" for n in range(1, 6)] + ["Minutes"],
        "item_actions": ["hearing"] * 5 + ["vote"],
        # A deadline past when the site is built (conftest.BUILT_AT, October 2).
        "comment": {**NO_COMMENT, "deadline_words": "by noon on October 1", "deadline_date": "2026-10-01",
                    "deadline_time": "12:00", "send_to": "zba@gloucester-ma.gov"}}
# Hearings whose names are cut short with "…" at the end of the line's sentence: the second of two, translated into
# Spanish; and one alone, which the Spanish page names in English.
CUT_LONG = ("Public hearing on a zoning amendment for the Rocky Neck Cultural District and its surrounding marine "
            "industrial parcels")
CUT_TWO = {**COUNCIL, "items": [COUNCIL["items"][0], CUT_LONG, "Minutes"], "item_actions": ["hearing", "hearing", "vote"],
           "comment": {**NO_COMMENT, "deadline_words": "by noon on October 19", "deadline_date": "2026-10-19",
                       "deadline_time": "12:00", "send_to": "conservation@gloucester-ma.gov"}}
CUT_TWO_SPANISH = ["Audiencia pública sobre el estacionamiento en Wheeler Street",
                   "Audiencia pública sobre una enmienda de zonificación para el Distrito Cultural de Rocky Neck y sus "
                   "parcelas industriales marítimas", "Actas"]
CUT_ONE = {**COUNCIL, "items": [CUT_LONG, "Minutes"], "item_actions": ["hearing", "vote"], "comment": NO_COMMENT}


def test_held_items_follow_has_public_hearing():
    """The hearings named are those has_public_hearing() counts: held that night, not continued to another meeting."""
    assert hearings.held_items(COUNCIL) == [0, 1]
    assert hearings.held_items(ONLY_CONTINUED) == [] and not build_site.has_public_hearing(ONLY_CONTINUED)
    # An item given "hearing" that doesn't say "public hearing" is one; one that says it but is moved isn't.
    assert hearings.held_items({"items": ["Special permit, 12 Main Street", "Public hearing on X, moved to May 1"],
                                "item_actions": ["hearing", "unstated"]}) == [0]
    # Without the items' actions: the items that name a public hearing and don't say they're moved.
    assert hearings.held_items({**COUNCIL, "item_actions": []}) == [0, 1]
    for preview in (COUNCIL, ONLY_CONTINUED, MANY, {**COUNCIL, "item_actions": ["unstated"] * 5}):
        if hearings.held_items(preview):
            assert build_site.has_public_hearing(preview)


def test_moved_to_a_meeting_or_a_date_puts_a_hearing_off():
    """"Moved to" puts an item off only with a meeting or a date after it: money is moved to a fund too."""
    for item in ("Public hearing on shopping cart regulations, moved to December 8, 2026",
                 "Public hearing on Deacon Farm Lane, moved to the Dec. 15 meeting", "Public hearing on X, moved to 12/15",
                 "Public hearing on X, moved to 2026-12-15", "Public hearing on X, moved to Monday's meeting",
                 "Public hearing on X, moved to the next meeting", "Public hearing on X, moved to a later date",
                 "Public hearing on X, continued to the next meeting", "Public hearing on X, postponed until January"):
        assert hearings.put_off(item, "unstated"), item
    fund = "Public hearing on $250,000 in free cash moved to the stabilization fund"
    assert not hearings.put_off(fund, "unstated")
    assert hearings.held_items({"items": [fund], "item_actions": ["unstated"]}) == [0]
    assert hearings.names({"items": [fund], "item_actions": ["hearing"]}, {"items": [fund]}) == [
        "$250,000 in free cash moved to the stabilization fund"]
    assert build_site.has_public_hearing({"items": [fund, "Minutes"], "item_actions": ["unstated", "vote"]})


def test_short_names():
    assert hearings.short_name("Public hearing on Wheeler Street parking") == "Wheeler Street parking"
    assert hearings.short_name("Continued public hearing: 5 Main Street.") == "5 Main Street"
    assert hearings.short_name("Audiencia pública sobre el estacionamiento en Wheeler Street") == "el estacionamiento en Wheeler Street"
    assert hearings.short_name("Special permit for 12 Main Street") == "Special permit for 12 Main Street"
    assert hearings.short_name("Public hearing") == "Public hearing"
    long = hearings.short_name(MANY["items"][0])
    assert len(long) <= hearings.NAME_CHARS + 1 and long.endswith("…") and not long.endswith(" …")
    # Named from the page's own language, picked by the English; none where the two don't list the same items.
    assert hearings.names(COUNCIL, {**COUNCIL, "items": SPANISH_ITEMS}) == [
        "el estacionamiento en Wheeler Street", "los mandatos del Comité de Preservación Comunitaria"]
    assert hearings.names(COUNCIL, {**COUNCIL, "items": SPANISH_ITEMS[:2]}) == []
    assert hearings.short_name("Continuación de la audiencia pública sobre 5 Main Street") == "5 Main Street"
    # An item that only sets a hearing for another night isn't named as one held at this meeting.
    sets = {"items": ["Vote to set a public hearing for December 15 on 38 Stanley Street", COUNCIL["items"][0]],
            "item_actions": ["vote", "hearing"]}
    assert hearings.names(sets, sets) == ["Wheeler Street parking"]


WRITTEN = "Email written comments to the City Clerk by noon the Monday before the meeting."
WRITTEN_ES = "Envíe sus comentarios por escrito a la Secretaría Municipal antes del mediodía del lunes anterior."
ZBA_WRITTEN = "Mail written comments to the ZBA, 3 Pond Road, a week before the hearing."
HDC_WRITTEN = "Email written comments to the HDC by 4 p.m. the Friday before the meeting."
CONCOM_WRITTEN = "Written comments go to the Conservation Agent."


@pytest.fixture(scope="module")
def built(tmp_path_factory, data_dir, config):
    """The test town with meetings added whose agendas hold hearings: Gloucester's City Council of 2026-12-08, one to come
    whose hearings are all continued, one to come with many, and a held one with the council's agenda; in English and
    Spanish."""
    from conftest import BUILT_AT
    base = tmp_path_factory.mktemp("speak")
    data = base / "data"
    shutil.copytree(data_dir, data)
    template = json.loads(next((data / "summaries").glob("55449c061253*.json")).read_text())
    store_path = data / "meetings" / "meetings.json"
    store = json.loads(store_path.read_text())
    model = next(m for m in store.values() if m["slug"] == "2026-10-05-city-council-ordinances-and-administration-committee")
    added = {}
    for n, (date, body, preview) in enumerate((("2026-12-08", "City Council", COUNCIL),
                                               ("2026-10-14", "Planning Board", ONLY_CONTINUED),
                                               ("2026-10-15", "Zoning Board of Appeals", MANY),
                                               ("2026-09-22", "City Council", COUNCIL),
                                               ("2026-10-20", "Conservation Commission", CUT_TWO),
                                               ("2026-10-21", "Historic District Commission", CUT_ONE))):
        sha = f"{n + 1:064x}"
        summary = {**template, **preview, "source_sha256": sha,
                   "item_action_words": [""] * len(preview["items"]),
                   "fact_check": {**template["fact_check"], "source": "pdf",
                                  "comment_version": factcheck.COMMENT_VERSION}}
        (data / "summaries" / f"{sha}.json").write_text(json.dumps(summary))
        slug = f"{date}-{build_site.slugify(body)}"
        meeting = copy.deepcopy(model)
        meeting.update({"id": f"9{n}", "date": date, "body": body, "slug": slug, "title": f"{body} Meeting",
                        "source_url": f"https://www.gloucester-ma.gov/Calendar.aspx?EID=9{n}"})
        meeting["agendas"] = [{**model["agendas"][0], "sha256": sha}]
        store[meeting["id"]] = meeting
        added[(date, body)] = slug
    store_path.write_text(json.dumps(store))
    town = copy.deepcopy(config)
    town["site"]["languages"] = ["en", "es"]
    # Standing written-comment instructions: the council's (its 2026-12-08 agenda gives its own); the ZBA's, with no
    # comment of its own (its agenda's deadline is past); the Historic District Commission's, with a comment (its agenda
    # says nothing of comment); the Conservation Commission's, with no source. The Planning Board has none.
    town["participation"]["City Council"]["written"] = WRITTEN
    town["participation"]["Zoning Board of Appeals"] = {"written": ZBA_WRITTEN, "source_title": "ZBA page",
                                                        "source_url": "https://gloucester-ma.gov/zba"}
    town["participation"]["Historic District Commission"] = {
        "comment": "The Commission hears from residents at its hearings.", "written": HDC_WRITTEN,
        "source_title": "HDC page", "source_url": "https://gloucester-ma.gov/hdc"}
    town["participation"]["Conservation Commission"] = {"written": CONCOM_WRITTEN}
    town.setdefault("strings", {}).setdefault("es", {})[WRITTEN] = WRITTEN_ES
    # The Spanish agendas, by the agenda's sha: the council's, and the Conservation Commission's.
    spanish = {f"{1:064x}": SPANISH_ITEMS, f"{5:064x}": CUT_TWO_SPANISH}
    real_shown = translate.shown

    def shown(data_dir, lang, sha256, record, kind, terms=()):
        if sha256 in spanish and kind == "agenda":
            return {"headline": "Audiencias públicas.", "summary": "El concejo celebra audiencias públicas.",
                    "items": spanish[sha256], "generated_at": "2026-12-01T12:00:00-05:00"}
        return real_shown(data_dir, lang, sha256, record, kind, terms)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(build_site, "load_config", lambda slug: town)
        mp.setattr(translate, "shown", shown)
        build_site.build("gloucester", base / "site", data_dir=data, now=BUILT_AT)

    def page(date, body, lang="en"):
        root = base / "site" / ("es" if lang == "es" else "")
        return (root / "meetings" / added[(date, body)] / "index.html").read_text()
    page.board = lambda slug, lang="en": (base / "site" / ("es" if lang == "es" else "") / "meetings" / "boards" / slug
                                          / "index.html").read_text()
    return page


def line(page: str) -> str | None:
    found = re.search(r'<p class="speak-line">(.*?)</p>', page, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", found.group(1))).strip() if found else None


def test_an_upcoming_meeting_with_hearings_says_so_under_its_date(built):
    page = built("2026-12-08", "City Council")
    assert line(page) == ("You can speak at this meeting. Public hearings on Wheeler Street parking and Community "
                          "Preservation Committee terms. Written comments by noon Dec 8 to clerk@gloucester-ma.gov. "
                          "How to take part")
    # Under the date and the meeting's links, before the agenda; it links down to "How to take part".
    assert page.index('class="lede"') < page.index('class="doc-links"') < page.index('class="speak-line"') < page.index('id="agenda"')
    assert '<a href="#take-part">' in page[page.index('class="speak-line"'):] and 'id="take-part"' in page
    # "How to take part" no longer repeats it in a box; its list stays.
    take_part = page[page.index('id="take-part"'):]
    assert "This agenda includes a public hearing" not in page and "<ul>" in take_part
    assert "shopping cart" not in line(page)


def test_only_continued_hearings_and_held_meetings_show_no_line(built):
    assert line(built("2026-10-14", "Planning Board")) is None
    assert line(built("2026-09-22", "City Council")) is None
    assert line(built("2026-09-22", "City Council", "es")) is None


def test_many_hearings_stay_one_short_line(built):
    text = line(built("2026-10-15", "Zoning Board of Appeals"))
    assert text.startswith("You can speak at this meeting. Public hearings on zoning amendment 1 ")
    assert text.endswith("… and 4 more. How to take part") and "…." not in text
    assert len(text) < 140


def test_a_cut_name_ends_its_sentence_with_one_mark(built):
    """A name cut with "…" at the sentence's end isn't followed by its full stop, whether the name is in the page's
    language (a plain span) or in English on the Spanish page (a span with lang="en")."""
    def speak(page):
        start = page.index('class="speak-line"')
        return page[start:page.index("</p>", start)]

    english = built("2026-10-20", "Conservation Commission")
    assert line(english).startswith("You can speak at this meeting. Public hearings on Wheeler Street parking and a "
                                    "zoning amendment for the Rocky Neck")
    # The deadline's sentence after it keeps its own full stop.
    assert line(english).endswith("… Written comments by noon Oct 19 to conservation@gloucester-ma.gov. How to take part")
    assert "…." not in line(english)
    assert "…</span>." not in speak(english) and "…</span>" in speak(english)

    spanish = built("2026-10-20", "Conservation Commission", "es")
    assert line(spanish).startswith("Puede hablar en esta reunión. Audiencias públicas sobre el estacionamiento en "
                                    "Wheeler Street y una enmienda de zonificación")
    assert line(spanish).endswith("… Comentarios por escrito hasta el mediodía del 19 oct, a conservation@gloucester-ma.gov. "
                                  "Cómo participar")
    assert "…." not in line(spanish)
    assert 'lang="en"' not in speak(spanish)

    one = built("2026-10-21", "Historic District Commission")
    assert line(one).startswith("You can speak at this meeting. A public hearing on a zoning amendment")
    assert line(one).endswith("… How to take part") and "…." not in line(one)
    named_in_english = built("2026-10-21", "Historic District Commission", "es")
    assert '<span lang="en">' in speak(named_in_english) and "…</span>." not in speak(named_in_english)
    assert line(named_in_english).startswith("Puede hablar en esta reunión. Una audiencia pública sobre a zoning amendment")
    assert line(named_in_english).endswith("… Cómo participar") and "…." not in line(named_in_english)


def test_spanish_page_shows_the_line_in_spanish(built):
    page = built("2026-12-08", "City Council", "es")
    assert line(page) == ("Puede hablar en esta reunión. Audiencias públicas sobre el estacionamiento en Wheeler Street "
                          "y los mandatos del Comité de Preservación Comunitaria. Comentarios por escrito hasta el mediodía "
                          "del 8 dic, a clerk@gloucester-ma.gov. Cómo participar")
    assert 'lang="en"' not in page[page.index('class="speak-line"'):page.index("</p>", page.index('class="speak-line"'))]


def take_part(page: str) -> list[str]:
    found = page[page.index('id="take-part"'):]
    found = found[:found.index("</ul>")]
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", li)).strip() for li in re.findall(r"<li>(.*?)</li>", found, re.S)]


def test_how_to_comment_from_the_agenda(built):
    page = built("2026-12-08", "City Council")
    # In the line, the address to write to; and in "How to take part", the same, and that remote comment is taken.
    speak = page[page.index('class="speak-line"'):page.index("</p>", page.index('class="speak-line"'))]
    assert '<a href="mailto:clerk@gloucester-ma.gov">clerk@gloucester-ma.gov</a>' in speak
    items = take_part(page)
    assert "Written comments by noon Dec 8 to clerk@gloucester-ma.gov. From the posted agenda." in items
    assert "The posted agenda says public comment can be given remotely." in items
    # An address alone, on a meeting with no hearing to speak at: in "How to take part" only.
    page = built("2026-10-14", "Planning Board")
    assert line(page) is None and "Written comments to planning@gloucester-ma.gov. From the posted agenda." in take_part(page)
    # A deadline already past says nothing, nor where to send what was due by it.
    page = built("2026-10-15", "Zoning Board of Appeals")
    assert "Written comments" not in page and "zba@gloucester-ma.gov" not in page
    # Nor the board's standing instructions, which would be past too.
    assert ZBA_WRITTEN not in page
    # A held meeting's page keeps nothing between its date and its decisions.
    assert "Written comments" not in built("2026-09-22", "City Council")


def test_a_boards_written_comment_instructions_on_its_page(built):
    """[participation."<board>"] written: always on the board's page, after comment, its source said once."""
    council = take_part(built.board("city-council"))
    comment = next(n for n, item in enumerate(council) if item.startswith("The Council hears from residents"))
    assert council[comment + 1] == WRITTEN
    assert "Source: City Council FAQ" in council[comment]
    # With no comment of its own, it gives the source; with no source either, it's shown alone.
    assert any(item.startswith(f"{ZBA_WRITTEN} Source: ZBA page") for item in take_part(built.board("zoning-board-of-appeals")))
    assert CONCOM_WRITTEN in take_part(built.board("conservation-commission"))
    # A board without it is as it was.
    planning = built.board("planning-board")
    assert not any(text in planning for text in (WRITTEN, ZBA_WRITTEN, HDC_WRITTEN, CONCOM_WRITTEN))
    # Translated as comment is: the town's own Spanish.
    spanish = built.board("city-council", "es")
    assert WRITTEN_ES in take_part(spanish) and WRITTEN not in spanish


def test_a_boards_written_comment_instructions_on_a_meeting_page(built):
    """On an upcoming meeting's page, only where its agenda gives no written-comment line: not said twice."""
    council = take_part(built("2026-12-08", "City Council"))
    assert "Written comments by noon Dec 8 to clerk@gloucester-ma.gov. From the posted agenda." in council
    assert WRITTEN not in council
    # The Historic District Commission's agenda says nothing of comment: its instructions follow its comment, whose
    # source isn't said again.
    hdc = take_part(built("2026-10-21", "Historic District Commission"))
    comment = next(n for n, item in enumerate(hdc) if item.startswith("The Commission hears from residents"))
    assert "Source: HDC page" in hdc[comment] and hdc[comment + 1] == HDC_WRITTEN
    # The Conservation Commission's agenda gives its own line.
    assert CONCOM_WRITTEN not in take_part(built("2026-10-20", "Conservation Commission"))
