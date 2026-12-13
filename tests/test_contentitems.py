"""The content service behind SharpSchool's and CivicLive's document libraries, read from a page of Lynn's CivicLive
website trimmed to its library's script, and saved answers of the service (tests/fixtures/civiclive_*)."""

import json

import pytest

from fakes import FIXTURES

from pipeline import contentitems

COUNCIL = "https://www.lynnma.gov/cms/one.aspx?pageId=135503"


def folders(name: str) -> dict:
    return json.loads((FIXTURES / f"civiclive_{name}.json").read_text())


def test_the_library_from_a_civiclive_page():
    folder, settings = contentitems.library((FIXTURES / "civiclive_city_council.html").read_text())
    assert folder == "138526" and json.loads(settings)["RawUrl"] == "/cms/one.aspx?pageId=135503"
    assert contentitems.library("<html>No library here</html>") is None


def test_the_service_is_on_the_pages_site():
    # The Council's page, as the board's link redirects to it.
    assert contentitems.service_url(COUNCIL) == "https://www.lynnma.gov/portal/svc/ContentItemSvc.asmx/GetItemList"
    assert contentitems.request_body("308464", '{"a":1}') == {"parentId": "308464", "Params": '{"a":1}'}


def test_a_folders_items_and_which_are_folders():
    top = contentitems.items(folders("city_council")["top"])
    assert len(top) == 32 and all(contentitems.is_folder(i) for i in top)
    for answer in ({"d": None}, {"d": {"DataObject": "x"}}, None, {"d": {"DataObject": [1]}}):
        with pytest.raises(ValueError):
            contentitems.items(answer)
    assert contentitems.items({"d": {"DataObject": []}}) == []
    files = contentitems.items(folders("city_council")["2026 Meetings/Minutes"])
    assert not any(contentitems.is_folder(i) for i in files)


def test_folders_of_years_and_their_years():
    top = contentitems.items(folders("city_council")["top"])
    names = [f["Name"] for f in contentitems.year_folders(top, "2026-01-01")]
    # Every folder whose name has a year from `since` on: which of them hold meetings is the reader's to say.
    assert names == ["2026 Meetings", "City Council Meeting Schedule 2026"]
    assert contentitems.folder_years({"Name": "2025-2026"}) == [2025, 2026]


def test_when_a_file_was_filed_and_changed_in_the_towns_time():
    item = next(i for i in contentitems.items(folders("city_council")["2026 Meetings/Minutes"])
                if i["Name"] == "City Council Minutes 4142026")
    assert contentitems.created(item, "America/New_York") == "2026-04-30T13:12"
    assert contentitems.changed(item, "America/New_York") >= contentitems.created(item, "America/New_York")
    assert contentitems.changed({"ModifiedDate": None}, "America/New_York") == ""
