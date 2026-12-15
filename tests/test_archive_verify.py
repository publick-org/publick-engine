"""Whether a source's first documents are the town's agendas or minutes of their meetings (pipeline/archive_verify.py)."""

from pipeline import archive_verify as av

MINUTES = """TOWN OF GREENFIELD
Planning Board
MINUTES
Meeting of March 3, 2026, 7:00 PM, Town Hall
Present: ..."""
AGENDA = """City of Rutland, Vermont
Board of Aldermen
AGENDA
Monday, January 5, 2026 at 7:00 p.m."""


def check(text, **kw):
    args = {"name": "Greenfield", "kind": "town", "state": "NH", "document_kind": "minutes",
            "meeting_date": "2026-03-03"}
    return av.check(text, **{**args, **kw})


def test_the_towns_minutes_pass():
    assert check(MINUTES) == []


def test_another_kind_or_date_or_town_fails():
    assert check("Planning Board, Meeting of March 3, 2026. Present: A, B. Motion to approve.",
                 document_kind="agenda") == ["doesn't read as agenda"]
    assert check(MINUTES, meeting_date="2026-03-10") == ["no date of its meeting"]
    assert check(MINUTES, meeting_date="2026-03-04") == []        # a day out: an agenda's date line
    assert check(MINUTES, name="Lebanon") == ["names another town: GREENFIELD"]
    # A committee's minutes that name no town at all are the town's as far as the text says.
    assert check("Finance Committee, March 3, 2026. Present: A, B. Voted to approve.") == []
    assert check("") == ["no text"] and check(None) == ["no text"]


def test_the_town_named_with_another_state_is_another_town():
    text = MINUTES.replace("TOWN OF GREENFIELD", "Greenfield, Massachusetts")
    assert check(text) == ["names the town with another state"]
    assert check(text.replace("Massachusetts", "New Hampshire")) == []
    assert check(text, state="MA") == []


def test_a_namesake_needs_its_kind():
    def rutland(text, kind):
        return av.check(text, name="Rutland", kind=kind, state="VT", document_kind="agenda", meeting_date="2026-01-05",
                        namesake=True)
    assert rutland(AGENDA, "city") == []
    assert rutland(AGENDA, "town") == ["doesn't name the town: another municipality of the state has the name"]
    assert rutland(AGENDA.replace("City of Rutland", "Rutland Town"), "town") == []
    # Without a namesake, the name alone is enough.
    assert av.check(AGENDA, name="Rutland", kind="town", state="VT", document_kind="agenda",
                    meeting_date="2026-01-05") == []


def test_name_forms():
    assert set(av.name_forms("St. Albans")) == {"St. Albans", "Saint Albans"}
    assert set(av.name_forms("Barnstable Town")) == {"Barnstable Town", "Barnstable"}
    assert check(MINUTES.replace("GREENFIELD", "SAINT ALBANS"), name="St. Albans") == []


def test_only_the_start_of_the_text_is_read():
    late = "x " * av.HEAD_CHARS + MINUTES
    assert "no date of its meeting" in check(late)


def test_a_heading_naming_another_town():
    assert check(MINUTES.replace("TOWN OF GREENFIELD", "Town of Lyndeborough")) == [
        "names another town: Lyndeborough"]
    # One naming the town among others (a regional board) is the town's.
    assert check(MINUTES.replace("TOWN OF GREENFIELD", "Town of Greenfield and Town of Lyndeborough")) == []
    # Another town named further on is only mentioned.
    assert check(MINUTES + "\n" + "x " * av.HEADING_CHARS + "Shared with the Town of Danvers IT Department.") == []
    # "Town of X Planning Board": the board isn't part of the name.
    assert check(MINUTES.replace("TOWN OF GREENFIELD", "Town of Greenfield Planning Board")) == []


def doc(i, text=MINUTES, date="2026-03-03"):
    return {"id": f"d{i}", "text": text, "kind": "minutes", "date": date}


def test_verify_needs_every_one_of_the_first_documents():
    kw = {"name": "Greenfield", "kind": "town", "state": "NH"}
    assert av.verify([doc(i) for i in range(av.VERIFY_COUNT)], **kw) == {
        "passed": True, "checked": av.VERIFY_COUNT, "failed": []}
    assert av.verify([doc(i) for i in range(av.VERIFY_COUNT - 1)], **kw)["passed"] is None
    # One that isn't an agenda or minutes of its meeting (a quorum notice) is let pass among the first ones.
    one = [doc(0), doc(1, date="2025-01-01")] + [doc(i) for i in range(2, av.VERIFY_COUNT)]
    found = av.verify(one, **kw)
    assert found["passed"] is True and found["failed"] == [{"id": "d1", "problems": ["no date of its meeting"]}]
    assert av.verify(one[:2], **kw)["passed"] is None
    two = [doc(0, date="2025-01-01"), doc(1, date="2025-01-01")]
    assert av.verify(two, **kw)["passed"] is False
    # One that's another town's fails the source at once.
    other = doc(0, text=MINUTES.replace("GREENFIELD", "LYNDEBOROUGH"))
    assert av.verify([other] + [doc(i) for i in range(1, av.VERIFY_COUNT)], **kw)["passed"] is False
    # Only the first VERIFY_COUNT are read.
    assert av.verify([doc(i) for i in range(av.VERIFY_COUNT)] + [doc(9, text="")], **kw)["passed"] is True


def test_namesakes_from_the_municipalities():
    rows = [{"state": "VT", "name": "Rutland"}, {"state": "VT", "name": "Rutland"}, {"state": "VT", "name": "Barre"},
            {"state": "MA", "name": "Barre"}]
    assert av.namesakes(rows) == {("VT", "rutland")}
