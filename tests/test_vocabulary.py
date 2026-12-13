"""A meeting's agenda as its recording's transcriber's vocabulary (pipeline/vocabulary.py)."""

import json

from pipeline import vocabulary

# Lowell's Planning Board, 2026-11-02: the streets its recording's transcript misheard ("41 Heard Street",
# "585 Pataka Boulevard"), as its agenda gives them.
AGENDA = """PLANNING BOARD AGENDA
1. 375 Merrimack Street - Site Plan Review. Applicant: Thyrin Development.
2. 585 Pawtucket Boulevard - Special Permit. Representative: Attorney Thyrin.
3. 41 HURD ST - Variance, continued from October 20. Abutter letter from Pech.
4. Minutes of October 20, 2026.
5. 41 Hurd Street - Site Plan Review, continued."""


def test_an_agendas_streets_come_first_then_its_names_most_given_first():
    # "41 HURD ST" and "41 Hurd Street" are one street, given as it's said.
    assert vocabulary.terms(AGENDA) == ["Merrimack Street", "Pawtucket Boulevard", "Hurd Street", "Thyrin", "Pech"]


def test_a_vocabulary_stops_at_its_limit_a_whole_term_at_a_time():
    assert vocabulary.phrase(AGENDA, 1000) == "Merrimack Street, Pawtucket Boulevard, Hurd Street, Thyrin, Pech"
    # The streets in up to half of it, then the names, then more streets if there's room.
    assert vocabulary.phrase(AGENDA, 40) == "Merrimack Street, Thyrin, Pech"
    assert vocabulary.phrase(AGENDA, 60) == "Merrimack Street, Pawtucket Boulevard, Thyrin, Pech"
    # Measured as the transcriber counts: one "token" a word here.
    assert vocabulary.phrase(AGENDA, 4, count=lambda term: len(term.split())) == "Merrimack Street, Thyrin, Pech"
    assert vocabulary.phrase("Minutes of the meeting.", 1000) == ""


def test_an_agenda_of_many_addresses_still_gives_its_names():
    agenda = "\n".join(f"{n} Elm Street, {n} Oak Avenue, {n} Pine Road, {n} {s} Lane" for n, s in
                       zip(range(1, 60), ["Birch", "Cedar", "Maple", "Aspen", "Willow", "Spruce"] * 10, strict=False))
    agenda += "\nPresented by Councilor Haxhiaj and Councilor Toomey."
    assert vocabulary.phrase(agenda, 120).endswith("Haxhiaj, Toomey")


def test_what_isnt_a_street_or_a_name_isnt_given():
    agenda = """Regular Meeting, 6:30 PM Meeting Place: City Hall.
    Join by Zoom: Passcode 1234, or by phone from Chicago, Houston or Tacoma. Webinar ID 987.
    1. 41 Hurd Street - presented by ErinSpencer. Thisinformationconfirmsthattheimpactuponthelevy.
    2. Item continued from November 20. ish ean Avenue.
    Respectfully submitted, Councilor Sanchez-Parkinson and MR. CARUSO."""
    terms = vocabulary.terms(agenda)
    assert terms[0] == "Hurd Street"
    assert "Sanchez-Parkinson" in terms and "Caruso" in terms
    for junk in ("Pm Meeting Place", "Meeting Place", "Zoom", "Passcode", "Chicago", "Houston", "Tacoma", "Webinar",
                 "ErinSpencer", "November", "Respectfully", "Ean Avenue", "ish ean Avenue"):
        assert junk not in terms


def test_a_garbled_text_layer_gives_no_terms():
    garbled = " ".join(["Councit Presivent Juuie nolsniona wligldl chairfnz departmen councilo"] * 10)
    assert vocabulary.terms(garbled + " 41 Hurd Street, Councilor Rourke.") == []


def test_a_long_run_of_numbers_doesnt_hold_the_vocabulary_up():
    import time
    started = time.monotonic()
    vocabulary.terms("Parcels: " + "1 - " * 50000)
    assert time.monotonic() - started < 15


def test_only_an_agendas_first_pages_are_read(monkeypatch):
    monkeypatch.setattr(vocabulary, "MAX_CHARS", AGENDA.index("3."))
    assert "Hurd Street" not in vocabulary.terms(AGENDA)


def test_the_agenda_text_is_each_saved_agendas_own_text(tmp_path):
    (tmp_path / "summaries").mkdir()
    (tmp_path / "summaries" / "a1.json").write_text(json.dumps({"plain_text": "41 Hurd Street"}))
    (tmp_path / "summaries" / "a2.json").write_text(json.dumps({"plain_text": "585 Pawtucket Boulevard"}))
    meeting = {"agendas": [{"sha256": "a1"}, {"sha256": "a2"}, {"sha256": "not-saved"}]}
    assert vocabulary.agenda_text(tmp_path, meeting) == "41 Hurd Street\n585 Pawtucket Boulevard"
    assert vocabulary.agenda_text(tmp_path, None) == "" and vocabulary.agenda_text(None, meeting) == ""
    assert vocabulary.agenda_text(tmp_path, {"agendas": []}) == ""


def test_an_agenda_record_that_cant_be_read_is_left_out(tmp_path, monkeypatch):
    (tmp_path / "summaries").mkdir()
    (tmp_path / "summaries" / "a1.json").write_text("not json")
    (tmp_path / "summaries" / "a2.json").write_text(json.dumps(["a list, not a record"]))
    (tmp_path / "summaries" / "a3.json").write_text(json.dumps({"plain_text": 41}))
    (tmp_path / "summaries" / "a4.json").write_text(json.dumps({"plain_text": "41 Hurd Street" + "x" * 300}))
    monkeypatch.setattr(vocabulary, "MAX_CHARS", 20)
    meeting = {"agendas": [{"sha256": s} for s in ("a1", "a2", "a3", "a4")]}
    # Each agenda cut as it's read.
    assert vocabulary.agenda_text(tmp_path, meeting) == "41 Hurd Streetxxxxxx"
    # An agenda listed without its hash.
    assert vocabulary.agenda_text(tmp_path, {"agendas": [{"id": "a"}]}) == ""
