"""Which county subdivisions each Census place lies in (pipeline/place_subdivisions.py), from the Census Bureau's
city and town estimates."""

from pipeline import place_subdivisions as ps

HEADER = ("SUMLEV,STATE,COUNTY,PLACE,COUSUB,CONCIT,PRIMGEO_FLAG,FUNCSTAT,NAME,STNAME,ESTIMATESBASE2020,"
          "POPESTIMATE2020,POPESTIMATE2025\n")
CT = HEADER + """\
162,09,000,08420,00000,00000,0,A,Bristol city,Connecticut,60867,60867,62341
061,09,140,00000,08490,00000,0,C,Bristol town,Connecticut,60867,60867,62341
071,09,140,08420,08490,00000,1,A,Bristol city,Connecticut,60867,60867,62341
061,09,180,00000,34250,00000,0,A,Groton town,Connecticut,38397,38397,39138
071,09,180,34180,34250,00000,1,A,Groton city,Connecticut,9390,9390,9500
071,09,180,34460,34250,00000,1,A,Groton Long Point borough,Connecticut,520,520,530
071,09,180,99990,34250,00000,1,S,Balance of Groton town,Connecticut,28487,28487,29108
071,09,190,73000,73070,00000,1,A,Stamford city,Connecticut,135434,135434,139535
071,09,170,73000,73070,00000,1,A,Stamford city,Connecticut,0,0,0
071,09,170,55555,55570,00000,1,A,Twin city,Connecticut,100,100,100
071,09,170,55555,55580,00000,1,A,Twin city,Connecticut,100,100,100
"""


def test_each_place_with_the_subdivisions_it_has_a_part_in():
    rows = {(r["place"], r["geoid"]): r for r in ps.parts(CT, "ct")}
    assert sorted(rows) == [("0908420", "0908490"), ("0934180", "0934250"), ("0934460", "0934250"),
                            ("0955555", "0955570"), ("0955555", "0955580"), ("0973000", "0973070")]
    assert rows["0908420", "0908490"] == {"state": "CT", "place": "0908420", "name": "Bristol city",
                                          "geoid": "0908490", "fills": 1, "vintage": 2025}
    assert rows["0934180", "0934250"]["fills"] == 0          # Groton town has another place and a balance
    assert rows["0973000", "0973070"]["fills"] == 1          # its parts in two counties are one subdivision
    assert rows["0955555", "0955570"]["fills"] == 1          # a place in two subdivisions, each filled


def test_written_and_read_back_and_other_states_kept(tmp_path):
    estimates, out = tmp_path / "sub-est2025_9.csv", tmp_path / "places.csv"
    estimates.write_bytes(CT.encode("latin-1"))
    out.write_text("state,place,name,geoid,fills,vintage\nMA,2507000,Boston city,2507000,1,2025\n"
                   "CT,0900001,Gone city,0900002,1,2024\n")
    assert ps.main(["CT", "--estimates", str(estimates), "--out", str(out)]) == 0
    table = ps.load.__wrapped__(out)
    assert table["2507000"][0]["fills"] is True              # another state's rows kept
    assert "0900001" not in table                            # the state's old rows replaced
    assert [r["geoid"] for r in table["0955555"]] == ["0955570", "0955580"]
    assert table["0934180"][0]["fills"] is False
    assert ps.load.__wrapped__(tmp_path / "none.csv") == {}


def test_the_committed_table_covers_the_known_cities():
    table = ps.load()
    assert {s for rows in table.values() for s in [rows[0]["state"]]} == {"CT", "MA", "ME", "NH", "RI", "VT"}
    for place, geoid in (("0908420", "0908490"), ("0937000", "0937070"), ("0973000", "0973070"),
                         ("2507000", "2507000")):
        assert [(r["geoid"], r["fills"]) for r in table[place]] == [(geoid, True)]
    assert [(r["geoid"], r["fills"]) for r in table["0934180"]] == [("0934250", False)]
