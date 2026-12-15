"""Tests for the Census Bureau's city and town estimates (pipeline/census.py), shared by the state packages."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline import census
from pipeline.http import FetchError
from pipeline.states import me, nh, ri, vt

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


class FakeHTTP:
    """census.gov as the fetch sees it: a file for each vintage published, 404 for the rest."""

    def __init__(self, files: dict[str, bytes], status: int = 404):
        self.files, self.status, self.asked = files, status, []

    def get(self, url):
        self.asked.append(url)
        if url in self.files:
            return SimpleNamespace(content=self.files[url])
        raise FetchError(f"{url}: HTTP {self.status}", self.status)


def test_a_one_figure_fips_code_is_named_without_its_zero():
    assert census.file_url(2025, "09").endswith("/2020-2025/cities/totals/sub-est2025_9.csv")
    assert census.file_url(2025, "33") == census.URL.format(year=2025, fips="33")


def test_each_states_file_is_named_by_its_fips_code():
    assert [s.STATE.fips for s in (me, nh, ri, vt)] == ["23", "33", "44", "50"]
    assert census.URL.format(year=2025, fips="33").endswith("/2020-2025/cities/totals/sub-est2025_33.csv")


def test_the_newest_vintage_published_is_fetched():
    content = (FIXTURES / "nh" / "sub-est2025_33.csv").read_bytes()
    # Last year's vintage first: this year's comes out next spring.
    http = FakeHTTP({census.URL.format(year=2025, fips="33"): content})
    assert census.fetch("33", NOW, http) == content.decode("latin-1")
    assert http.asked == [census.URL.format(year=2025, fips="33")]
    http = FakeHTTP({census.URL.format(year=2024, fips="33"): content})
    assert census.fetch("33", NOW, http) == content.decode("latin-1")
    assert http.asked == [census.URL.format(year=2025, fips="33"), census.URL.format(year=2024, fips="33")]


def test_none_in_three_years_stops_the_command():
    http = FakeHTTP({})
    with pytest.raises(SystemExit, match="last 3 years"):
        census.fetch("33", NOW, http)
    assert len(http.asked) == 3


def test_an_error_other_than_not_found_is_raised():
    with pytest.raises(FetchError):
        census.fetch("33", NOW, FakeHTTP({}, status=503))


def test_a_page_that_isnt_the_file_is_passed_over():
    http = FakeHTTP({census.URL.format(year=2025, fips="33"): b"<html>Not here</html>",
                     census.URL.format(year=2024, fips="33"): b"SUMLEV,NAME\n"})
    assert census.fetch("33", NOW, http) == "SUMLEV,NAME\n"


def test_towns_and_their_estimates():
    text = ("SUMLEV,STATE,NAME,ESTIMATESBASE2020,POPESTIMATE2020,POPESTIMATE2021\n"
            "040,33,New Hampshire,1377529,1378587,1387505\n"
            "061,33,Bedford town,23390,23446,23790\n"
            "061,33,Hale's location,133,133,\n")
    assert list(census.towns(text)) == [
        ("Bedford town", {"SUMLEV": "061", "STATE": "33", "NAME": "Bedford town", "ESTIMATESBASE2020": "23390",
                          "POPESTIMATE2020": "23446", "POPESTIMATE2021": "23790"}, {2020: 23446, 2021: 23790}),
        ("Hale's location", {"SUMLEV": "061", "STATE": "33", "NAME": "Hale's location", "ESTIMATESBASE2020": "133",
                             "POPESTIMATE2020": "133", "POPESTIMATE2021": ""}, {2020: 133}),
    ]


def test_a_downloaded_file_is_known_by_its_start():
    assert census.is_estimates(b"SUMLEV,STATE") and census.is_estimates("SUMLEV,STATE")
    assert not census.is_estimates(b"%PDF-1.7") and not census.is_estimates("Town,Rate")
