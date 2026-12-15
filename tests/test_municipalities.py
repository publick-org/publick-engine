"""Every municipality in a state, from the Census Bureau's estimates file (pipeline/municipalities.py)."""

import csv
import io
from pathlib import Path

import pytest

from pipeline import census, municipalities

FIXTURES = Path(__file__).parent / "fixtures"
HEADER = ("SUMLEV,STATE,COUNTY,PLACE,COUSUB,CONCIT,PRIMGEO_FLAG,FUNCSTAT,NAME,STNAME,ESTIMATESBASE2020,"
          "POPESTIMATE2020,POPESTIMATE2021,POPESTIMATE2022,POPESTIMATE2023,POPESTIMATE2024,POPESTIMATE2025")


def fixture(state, fips):
    return census.decode((FIXTURES / state / f"sub-est2025_{fips}.csv").read_bytes())


def test_rhode_islands_39():
    rows = municipalities.municipalities(fixture("ri", "44"), "ri")
    assert len(rows) == 39
    assert {r["state"] for r in rows} == {"RI"} and {r["geo_type"] for r in rows} == {"cousub"}
    assert all(len(r["geoid"]) == 7 and r["geoid"].startswith("44") for r in rows)
    assert len({r["geoid"] for r in rows}) == 39
    providence = next(r for r in rows if r["town"] == "Providence")
    assert providence["kind"] == "city" and providence["population"] > 150_000
    assert providence["population_vintage"] == 2025


def test_maines_unorganized_territory_and_reservation_left_out():
    rows = municipalities.municipalities(fixture("me", "23"), "ME")
    names = {r["town"] for r in rows}
    assert "Connor" not in names                       # FUNCSTAT S
    assert not any("Reservation" in n for n in names)  # a tribal government
    assert {"Auburn", "Lewiston", "Cyr", "St. Agatha"} <= names
    assert next(r for r in rows if r["town"] == "Cyr")["kind"] == "plantation"
    assert next(r for r in rows if r["town"] == "Auburn")["kind"] == "city"   # FUNCSTAT F


def test_a_town_in_two_counties_is_kept_once_with_its_parts_summed():
    text = "\n".join([HEADER,
                      "061,25,001,00000,07000,00000,1,A,Barnstable Town city,Massachusetts,100,100,100,100,100,100,90",
                      "061,25,003,00000,07000,00000,0,A,Barnstable Town city,Massachusetts,10,10,10,10,10,10,9",
                      "061,25,003,00000,99999,00000,0,N,Some gore,Massachusetts,0,0,0,0,0,0,0",
                      "061,25,003,00000,99998,00000,0,I,Gone town,Massachusetts,5,5,5,5,5,5,5",
                      "162,25,000,07000,00000,00000,0,A,Barnstable Town city,Massachusetts,1,1,1,1,1,1,1"])
    rows = municipalities.municipalities(text, "MA")
    assert rows == [{"state": "MA", "town": "Barnstable Town", "kind": "city", "geoid": "2507000",
                     "geo_type": "cousub", "population": 99, "population_vintage": 2025, "population_2020": 110}]


def test_main_writes_a_csv(tmp_path, capsys):
    out = tmp_path / "municipalities.csv"
    assert municipalities.main(["ri", "--estimates", str(FIXTURES / "ri" / "sub-est2025_44.csv"),
                                "--out", str(out)]) == 0
    rows = list(csv.DictReader(io.StringIO(out.read_text())))
    assert list(rows[0]) == municipalities.FIELDS and len(rows) == 39
    assert "39 municipalities in RI" in capsys.readouterr().err


def test_main_refuses_another_file(tmp_path):
    other = tmp_path / "x.csv"
    other.write_text("a,b\n1,2\n")
    with pytest.raises(SystemExit):
        municipalities.main(["ri", "--estimates", str(other)])
