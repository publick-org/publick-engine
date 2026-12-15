"""Whether a source's first documents are the town's agendas or minutes of their meetings (pipeline/archive_verify.py)."""

import pytest

from pipeline import archive_verify as av

MINUTES = """TOWN OF GREENFIELD
Planning Board
MINUTES
Meeting of March 3, 2026, 7:00 PM, Town Hall
Present: ..."""
AGENDA = """City of Rutland, Vermont
Board of Aldermen
AGENDA
Monday, January 5, 2026 at 7:00 p.m.
1. Call to order"""


# Some municipalities, as pipeline/municipalities.py gives them (state, name).
ROWS = [("NH", n) for n in ("Greenfield", "Lyndeborough", "Hampton", "Hampton Falls", "Lebanon", "Salem", "Windsor",
                            "Boothbay", "Boothbay Harbor", "Windsor Locks", "Essex", "Essex Junction", "St. Johnsbury",
                            "Mount Desert", "Fort Fairfield", "Manchester-by-the-Sea", "Isle La Motte",
                            "Barnstable Town", "Rutland", "Montpelier", "Danvers", "Hyde Park", "Hyde")]
ROWS += [("MA", "Greenfield"), ("MA", "Peabody"), ("CT", "West Hartford"), ("VT", "Manchester"), ("VT", "Rutland"),
         ("VT", "Rutland"), ("IL", "Highland Park"), ("IL", "Highland")]
NH = av.known_names([{"state": st, "name": n} for st, n in ROWS])


def check(text, **kw):
    args = {"name": "Greenfield", "kind": "town", "state": "NH", "document_kind": "minutes",
            "meeting_date": "2026-03-03", "known": NH}
    return av.check(text, **{**args, **kw})


def heading(first_line, name="Greenfield", state="NH"):
    return check(MINUTES.replace("TOWN OF GREENFIELD", first_line), name=name, state=state)


def test_the_towns_minutes_pass():
    assert check(MINUTES) == []


def test_kind_and_date():
    assert check("Planning Board, Meeting of March 3, 2026. Present: A, B. Motion to approve.",
                 document_kind="agenda") == ["doesn't read as agenda"]
    assert check(MINUTES, meeting_date="2026-03-10") == []          # minutes listed a week late
    assert check(MINUTES, meeting_date="2026-07-10") == ["no date of its meeting"]
    assert check(MINUTES, meeting_date="2026-03-01") == ["no date of its meeting"]
    agenda = MINUTES.replace("MINUTES", "AGENDA")
    assert check(agenda, document_kind="agenda", meeting_date="2026-03-04") == []
    assert check(agenda, document_kind="agenda", meeting_date="2026-03-10") == ["no date of its meeting"]
    # A date written without its year.
    assert check("Housing Committee\nDate: Tuesday, January 6\nPresent: A, B", meeting_date="2026-01-06") == []
    assert check("Public Works\nMarch 3, 2026\nPresent — Nick Ellis") == []
    assert check("MEETING NOTICE\nConservation Commission\nMarch 3, 2026", document_kind="agenda") == []
    assert check("") == ["no text"] and check(None) == ["no text"]
    assert check(MINUTES, document_kind="transcript") == ["not an agenda or minutes: transcript"]


def test_a_towns_documents_that_dont_name_it_pass():
    assert check("Finance Committee, March 3, 2026. Present: A, B. Voted to approve.") == []


@pytest.mark.parametrize("first_line", [
    "Town of Lyndeborough", "TOWN OF LYNDEBOROUGH", "Lyndeborough Town Hall", "LYNDEBOROUGH TOWN",
    "Village of Lyndeborough", "City of Lyndeborough Planning Board",
])
def test_a_heading_naming_another_town(first_line):
    assert heading(first_line)[0].startswith("names another town: ")


@pytest.mark.parametrize("first_line, name", [
    ("Town of Hampton Falls", "Hampton"), ("Town of Boothbay Harbor", "Boothbay"), ("Town of Windsor Locks", "Windsor"),
    ("Town of Essex Junction", "Essex"),
])
def test_a_name_that_only_starts_like_the_towns_is_anothers(first_line, name):
    assert heading(first_line, name=name)[0].startswith("names another town: ")


@pytest.mark.parametrize("first_line, name", [
    ("Town of St Johnsbury", "St. Johnsbury"), ("Town of Saint Johnsbury", "St. Johnsbury"),
    ("Town of Mt. Desert", "Mount Desert"), ("Town of Fort Fairfield", "Ft. Fairfield"),
    ("Town of Manchester by the Sea", "Manchester-by-the-Sea"), ("TOWN OF MANCHESTER-BY-THE-SEA", "Manchester-by-the-Sea"),
    ("Town of Isle la Motte", "Isle La Motte"), ("Town of Greenfield's Planning Board", "Greenfield"),
    ("Town of Greenfield Planning Board", "Greenfield"), ("TOWN OF GREENFIELD SELECTBOARD", "Greenfield"),
    ("Greenfield Town Hall", "Greenfield"), ("Town of Barnstable", "Barnstable Town"),
    ("T O W N   O F", "Greenfield"),
    # What follows the name isn't part of it, unless it's a longer municipality's.
    ("Greenfield on Wednesday", "Greenfield"), ("Town of Greenfield NH -", "Greenfield"),
    ("Greenfield \u2022 268B Mammoth Road \u2022 Greenfield", "Greenfield"), ("GREENFIELD RECEIVED FOR RECORD", "Greenfield"),
    # Words that aren't a municipality's name are passed over.
    ("Regular City Council Meeting", "Greenfield"), ("Town of Wakefield", "Greenfield"), ("HISTORICAL COMMISSION", "Greenfield"),
])
def test_the_towns_own_name_written_another_way(first_line, name):
    assert heading(first_line, name=name) == []


def test_a_heading_naming_the_town_anywhere_is_its():
    # A joint board's heading names its other towns too.
    assert heading("Town of Greenfield and Town of Lyndeborough") == []
    assert heading("Town of Lyndeborough & Town of Greenfield") == []
    assert heading("City of Lebanon, Greenfield") == []
    # A heading naming only another, at a line's start, is the other's.
    assert heading("Lebanon, NH 03766")[0].startswith("names another town: Lebanon")
    # Mentions in an item, or further on, aren't the heading's.
    assert check("Planning Board\nAGENDA\nMarch 3, 2026\nPublic hearing on appeal by the City of Lebanon",
                 document_kind="agenda") == []
    assert check(MINUTES + "\n" + "x\n" * av.HEADING_LINES + "Town of Danvers IT Department") == []
    assert check("Planning Board\nMinutes, March 3, 2026\nA joint meeting with the town of Lyndeborough") == []


def test_the_town_named_with_another_state():
    assert heading("Greenfield, Massachusetts") == ["names the town with another state: MA"]
    for written in ("Greenfield, MA", "Greenfield, Mass.", "Greenfield, M.A.", "Greenfield, MA 01301", "Greenfield MA",
                    "TOWN OF GREENFIELD\nMASSACHUSETTS"):
        assert heading(written) == ["names the town with another state: MA"], written
    # A state's code is read only in capitals: "Greenfield me" isn't Maine.
    assert heading("Greenfield in the Monadnock region") == []
    assert heading("Greenfield, New Hampshire") == []
    assert heading("Greenfield, N.H. 03047") == []
    # An applicant's address, or a county, isn't the heading's town.
    assert check("Salem Planning Board\nMarch 3, 2026\nApplicant: ABC LLC of Salem, Massachusetts\nPresent: A",
                 name="Salem") == []
    assert check("Montpelier, Washington County\nMarch 3, 2026\nPresent: A", name="Montpelier", state="VT") == []


def test_a_namesake_needs_its_kind():
    def rutland(text, kind):
        return av.check(text, name="Rutland", kind=kind, state="VT", document_kind="agenda", meeting_date="2026-01-05",
                        namesake=True, known=NH)
    assert rutland(AGENDA, "city") == []
    assert rutland(AGENDA, "town")[0].startswith("its heading doesn't say which rutland")
    assert rutland(AGENDA.replace("City of Rutland, Vermont", "Rutland Town Select Board"), "town") == []
    assert rutland(AGENDA.replace("City of Rutland, Vermont", "Town of Rutland"), "town") == []
    # The city's agenda mentioning the town in an item is still the city's.
    assert rutland(AGENDA + "\n5. Agreement with the Town of Rutland on sewer", "town")[0].startswith("its heading")
    # Not knowing which is an ordinary failure, not another town's.
    assert not av.is_identity(rutland(AGENDA, "town")[0])
    # Without a namesake, the name alone is enough.
    assert av.check(AGENDA, name="Rutland", kind="town", state="VT", document_kind="agenda",
                    meeting_date="2026-01-05") == []


def test_normalize():
    assert av.normalize("St. Albans") == av.normalize("Saint Albans") == "saint albans"
    assert av.normalize("Mt. Desert") == "mount desert"
    assert av.normalize("Manchester-by-the-Sea") == "manchester by the sea"
    assert av.normalize("Greenfield’s") == "greenfield"
    assert av.own_forms("Barnstable Town") == {"barnstable town", "barnstable"}


def doc(i, text=MINUTES, date="2026-03-03", kind="minutes"):
    return {"id": f"d{i}", "text": text, "kind": kind, "date": date}


KW = {"name": "Greenfield", "kind": "town", "state": "NH", "known": NH}


def test_verify_passes_four_of_five():
    assert av.verify([doc(i) for i in range(av.VERIFY_COUNT)], **KW) == {
        "passed": True, "checked": av.VERIFY_COUNT, "failed": []}
    assert av.verify([doc(i) for i in range(av.VERIFY_COUNT - 1)], **KW)["passed"] is None
    # One that isn't its meeting's (a quorum notice) is let pass among the first ones.
    one = [doc(0), doc(1, date="2025-01-01")] + [doc(i) for i in range(2, av.VERIFY_COUNT)]
    found = av.verify(one, **KW)
    assert found["passed"] is True and found["failed"] == [{"id": "d1", "problems": ["no date of its meeting"]}]
    assert av.verify([doc(0, date="2025-01-01"), doc(1, date="2025-01-01")], **KW)["passed"] is False


def test_verify_fails_on_two_of_another_towns():
    other = doc(0, text=MINUTES.replace("GREENFIELD", "LYNDEBOROUGH"))
    # One (a letterhead, a joint board's notice) is let pass among the first; two fail the source.
    assert av.verify([other] + [doc(i) for i in range(1, av.VERIFY_COUNT)], **KW)["passed"] is True
    assert av.verify([other, dict(other, id="d1")], **KW)["passed"] is False


def test_verify_passes_over_unread_scans_and_transcripts():
    docs = [doc(0, text=""), doc(1, text=None), doc(2, kind="transcript")] + [doc(i) for i in range(3, 3 + av.VERIFY_COUNT)]
    found = av.verify(docs, **KW)
    assert found == {"passed": True, "checked": av.VERIFY_COUNT, "failed": []}


def test_namesakes_from_the_municipalities():
    rows = [{"state": "VT", "name": "Rutland"}, {"state": "VT", "name": "Rutland"}, {"state": "VT", "name": "Barre"},
            {"state": "MA", "name": "Barre"}, {"state": "VT", "name": "St. Albans"}, {"state": "VT", "name": "Saint Albans"}]
    assert av.namesakes(rows) == {("VT", "rutland"), ("VT", "saint albans")}


def test_without_the_known_names_only_the_towns_own_name_and_state_are_read():
    assert av.check(MINUTES.replace("GREENFIELD", "LYNDEBOROUGH"), name="Greenfield", kind="town", state="NH",
                    document_kind="minutes", meeting_date="2026-03-03") == []
    assert av.check(MINUTES.replace("TOWN OF GREENFIELD", "Greenfield, MA"), name="Greenfield", kind="town",
                    state="NH", document_kind="minutes", meeting_date="2026-03-03") == [
        "names the town with another state: MA"]


def test_known_names():
    rows = [{"state": "NH", "name": "Salem"}, {"state": "MA", "name": "Salem"}, {"state": "NH", "name": "St. Albans"}]
    assert av.known_names(rows) == {"salem": {"NH", "MA"}, "saint albans": {"NH"}}


def test_the_town_named_with_another_state_after_town_of():
    assert heading("Town of Essex, CT", name="Essex") == ["names the town with another state: CT"]
    assert heading("Town of Essex CT", name="Essex") == ["names the town with another state: CT"]


def test_another_states_town_is_another_town():
    assert heading("TOWN OF WEST HARTFORD")[0] == "names another town: WEST HARTFORD (CT)"
    assert heading("Town of Manchester, Vermont", name="Manchester-by-the-Sea")[0].startswith("names another town")


def test_a_name_is_matched_whole_not_cut_at_a_board_word():
    assert heading("Town of Hyde Park", name="Hyde Park") == []
    assert heading("Town of Hyde Park", name="Hyde")[0] == "names another town: Hyde Park"
    assert heading("City of Highland Park", name="Highland Park", state="IL") == []
