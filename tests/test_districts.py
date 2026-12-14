"""Council districts beside the wards ([officials.districts]): their boundary file
(pipeline/fetch_districts.py), the Officials page's districts (pipeline/officials.py),
and the address box's ranges placed by district (pipeline/fetch_addresses.py)."""

import copy
import json
import shutil
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import BUILT_AT, FETCHED_AT
from fakes import FIXTURES, FakeCensus, FakeJSONResponse

from pipeline import fetch_addresses as fa
from pipeline import fetch_districts as fd
from pipeline import officials
from pipeline.config import load_config
from pipeline.geo import PrecinctLookup
from pipeline.http import FetchError

# Boston's 2023 City Council districts, as its ArcGIS layer gives them as GeoJSON: each district's
# outline with fewer points, saved from the layer once.
BOSTON_LAYER = "https://services.arcgis.com/sFnw0xNflSi8J0uh/arcgis/rest/services/CityCouncilDistricts_2023_5_25/FeatureServer/0"
BOSTON = json.loads((FIXTURES / "arcgis_boston_council_districts.geojson").read_text())
# The test town's districts: two halves of Gloucester, split across Main St.
SPLIT = -70.662
TEST_LAYER = "https://example.org/arcgis/rest/services/Districts/FeatureServer/0"
TEST_FILE = "https://example.org/districts.geojson"


def square(x0, x1, y0, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


HALVES = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"NAME": "A"}, "geometry": square(-70.80, SPLIT, 42.55, 42.70)},
    {"type": "Feature", "properties": {"NAME": "B"}, "geometry": square(SPLIT, -70.60, 42.55, 42.70)},
]}


class FakeArcGIS:
    """Serves a layer's features as GeoJSON, page features at a time, saying when there are more; any
    other address, the collection as a file."""

    def __init__(self, collection, page=None):
        self.collection = collection
        self.page = page
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        if "/query?" not in url or "features" not in self.collection:
            return FakeJSONResponse(self.collection)
        query = parse_qs(urlsplit(url).query)
        assert query["f"] == ["geojson"] and query["outSR"] == ["4326"] and query["where"] == ["1=1"]
        offset = int(query["resultOffset"][0])
        features = self.collection["features"]
        size = self.page or len(features)
        page = {**self.collection, "features": features[offset:offset + size]}
        if offset + size < len(features):
            page["properties"] = {"exceededTransferLimit": True}
        return FakeJSONResponse(page)


def districts_config(config, url=TEST_LAYER, prop="NAME"):
    config = copy.deepcopy(config)
    config["officials"]["districts"] = {"url": url, "property": prop, "publisher": "City of Example", "year": 2023,
                                        "page": "https://example.org/districts"}
    fd.check(config)
    return config


@pytest.fixture
def town(tmp_path, monkeypatch, data_dir):
    """The test town with council districts, its ward file, and the county downloads kept apart."""
    monkeypatch.setattr(fa, "DOWNLOADS", tmp_path / "downloads")
    shutil.copytree(data_dir / "static", tmp_path / "data" / "static")
    return districts_config(load_config("gloucester")), tmp_path / "data"


def test_reads_bostons_layer(tmp_path):
    """Boston's layer, read as the town's file: each district's number as text, alone, in order, and a
    point in each place found in its district."""
    config = districts_config(load_config("gloucester"), BOSTON_LAYER, "DISTRICT")
    client = FakeArcGIS(BOSTON)
    result = fd.run(config, client, tmp_path, now=FETCHED_AT)
    assert result == {"districts": [str(n) for n in range(1, 10)], "changed": True}
    assert len(client.urls) == 1 and client.urls[0].startswith(BOSTON_LAYER + "/query?")
    saved = json.loads((tmp_path / fd.FILE).read_text())
    assert saved["source"] == BOSTON_LAYER and saved["checked_at"] == saved["updated_at"] == FETCHED_AT.isoformat()
    assert [f["properties"] for f in saved["features"]] == [{"district": str(n)} for n in range(1, 10)]
    lookup = PrecinctLookup(tmp_path / fd.FILE)
    for (lat, lon), district in [((42.3603, -71.0580), "1"), ((42.3305, -71.0365), "2"), ((42.2676, -71.0925), "5"),
                                 ((42.3105, -71.1146), "6"), ((42.3025, -71.0862), "7"), ((42.3467, -71.0972), "8"),
                                 ((42.3530, -71.1320), "9")]:
        assert lookup.find(lat, lon)["district"] == district
    assert fd.names(tmp_path, config) == {str(n) for n in range(1, 10)}


def test_reads_a_layer_a_page_at_a_time(tmp_path):
    config = districts_config(load_config("gloucester"), BOSTON_LAYER, "DISTRICT")
    client = FakeArcGIS(BOSTON, page=4)
    assert fd.run(config, client, tmp_path, now=FETCHED_AT)["districts"] == [str(n) for n in range(1, 10)]
    assert [parse_qs(urlsplit(u).query)["resultOffset"] for u in client.urls] == [["0"], ["4"], ["8"]]


def test_reads_a_geojson_file(tmp_path):
    config = districts_config(load_config("gloucester"), TEST_FILE)
    client = FakeArcGIS(HALVES)
    assert fd.run(config, client, tmp_path, now=FETCHED_AT)["districts"] == ["A", "B"]
    assert client.urls == [TEST_FILE]


def test_asked_again_monthly_and_written_when_the_districts_change(tmp_path):
    config = districts_config(load_config("gloucester"))
    fd.run(config, FakeArcGIS(HALVES), tmp_path, now=FETCHED_AT)
    sha = fd.districts_sha(tmp_path / fd.FILE)
    client = FakeArcGIS(HALVES)
    assert "skipped" in fd.run(config, client, tmp_path, now=FETCHED_AT + timedelta(days=10)) and not client.urls
    # Asked again: the same districts keep their hash, and when they were last changed.
    assert fd.run(config, FakeArcGIS(HALVES), tmp_path, now=FETCHED_AT + timedelta(days=31))["changed"] is False
    saved = json.loads((tmp_path / fd.FILE).read_text())
    assert saved["updated_at"] == FETCHED_AT.isoformat() and saved["checked_at"] != saved["updated_at"]
    assert fd.districts_sha(tmp_path / fd.FILE) == sha
    moved = copy.deepcopy(HALVES)
    moved["features"][0]["geometry"] = square(-70.80, SPLIT + 0.001, 42.55, 42.70)
    assert fd.run(config, FakeArcGIS(moved), tmp_path, now=FETCHED_AT + timedelta(days=62))["changed"] is True
    assert fd.districts_sha(tmp_path / fd.FILE) != sha
    # Another source is read at once.
    other = districts_config(load_config("gloucester"), TEST_FILE)
    assert "districts" in fd.run(other, FakeArcGIS(HALVES), tmp_path, now=FETCHED_AT + timedelta(days=63))


@pytest.mark.parametrize("collection, error", [
    ({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"DIST": 1},
                                                 "geometry": square(0, 1, 0, 1)}]}, "have no 'NAME'; they have DIST"),
    ({"type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": "EPSG:2249"}}, "features": []},
     "is in EPSG:2249"),
    ({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"NAME": "A"},
                                                 "geometry": square(700000, 710000, 2900000, 2910000)}]},
     "isn't in longitude and latitude"),
    ({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"NAME": "A"},
                                                 "geometry": {"type": "Point", "coordinates": [0, 0]}}]}, "not a polygon"),
    ({"type": "FeatureCollection", "features": []}, "has no districts"),
    ({"error": {"code": 400, "message": "Invalid query"}}, "isn't a GeoJSON FeatureCollection"),
])
def test_a_file_it_cant_read_writes_nothing(tmp_path, collection, error):
    config = districts_config(load_config("gloucester"), TEST_FILE)
    with pytest.raises(ValueError, match=error):
        fd.run(config, FakeArcGIS(collection), tmp_path, now=FETCHED_AT)
    assert not (tmp_path / fd.FILE).exists()


def test_a_layers_error_is_a_fetch_error(tmp_path):
    config = districts_config(load_config("gloucester"))
    with pytest.raises(FetchError, match="Invalid query"):
        fd.run(config, FakeArcGIS({"error": {"code": 400, "message": "Invalid query"}}), tmp_path, now=FETCHED_AT)


@pytest.mark.parametrize("table, error", [
    ({"url": TEST_LAYER, "property": "NAME", "publisher": "City of Example"}, "needs year"),
    ({"url": TEST_LAYER, "publisher": "City of Example", "year": 2023}, "needs property"),
    ({"url": "http://example.org/d.geojson", "property": "NAME", "publisher": "X", "year": 2023}, "https://"),
    ({"url": TEST_LAYER, "property": "NAME", "publisher": "X", "year": "2023"}, "year must be"),
    ({"url": TEST_LAYER, "property": "NAME", "publisher": "X", "year": True}, "year must be"),
    ({"url": TEST_LAYER, "property": "NAME", "publisher": "X", "year": 2023, "file": "x"}, "unknown file"),
])
def test_config_is_checked(config, table, error):
    config = copy.deepcopy(config)
    config["officials"]["districts"] = table
    with pytest.raises(SystemExit, match=error):
        fd.check(config)


def test_districts_beside_districts_as_areas_are_one_too_many(config):
    config = copy.deepcopy(config)
    config["officials"]["districts"] = {"url": TEST_LAYER, "property": "NAME", "publisher": "X", "year": 2023}
    config.setdefault("town", {})["areas"] = "districts"
    with pytest.raises(SystemExit, match="keep one"):
        fd.check(config)


def council_by_district(config):
    """The test town's council with two district seats in place of its ward seats."""
    council = next(b for b in config["officials"]["bodies"] if b["name"] == "City Council")
    council["members"] = [
        {"name": "Avery Example", "seat": "District A", "district": "A", "term_ends": "2028-01"},
        {"name": "Blake Example", "seat": "District B", "district": "B", "term_ends": "2028-01"},
        {"name": "Finley Example", "seat": "At-large", "term_ends": "2028-01"},
    ]
    return config


def test_officials_by_district(town):
    config, data_dir = town
    fd.run(config, FakeArcGIS(HALVES), data_dir, now=FETCHED_AT)
    config = council_by_district(config)
    assert not officials.at_large(config)
    page = officials.load(config, data_dir, today=BUILT_AT.date())
    assert [d["district"] for d in page["districts"]] == ["A", "B"]
    a = page["districts"][0]
    assert a["id"] == "district-a" and [(m["body"], m["name"]) for m in a["members"]] == [("City Council", "Avery Example")]
    # A district's seat is neither citywide nor under a ward; the wards keep their other members.
    assert "Avery Example" not in {m["name"] for m in page["citywide"]}
    assert "Finley Example" in {m["name"] for m in page["citywide"]}
    assert "Avery Example" not in {m["name"] for w in page["wards"] for m in w["members"]}
    council = next(b for b in page["bodies"] if b["name"] == "City Council")
    avery = next(m for m in council["members"] if m["name"] == "Avery Example")
    assert avery["district"] == "A" and avery["district_id"] == "district-a" and avery["wards"] == []
    # Before the district file is first fetched, the seats are listed with their body alone.
    (data_dir / fd.FILE).unlink()
    page = officials.load(config, data_dir, today=BUILT_AT.date())
    assert page["districts"] == [] and "Avery Example" not in {m["name"] for m in page["citywide"]}


@pytest.mark.parametrize("member, error", [
    ({"name": "Avery Example", "seat": "District C", "district": "C"}, "isn't in the district file"),
    ({"name": "Avery Example", "seat": "District A", "district": "A", "ward": 1}, "has a district and a ward"),
])
def test_a_district_seat_is_checked(town, member, error):
    config, data_dir = town
    fd.run(config, FakeArcGIS(HALVES), data_dir, now=FETCHED_AT)
    config["officials"]["bodies"][1]["members"][0] = member
    with pytest.raises(SystemExit, match=error):
        officials.load(config, data_dir, today=BUILT_AT.date())


def test_a_district_seat_needs_the_districts(config, data_dir):
    config = council_by_district(copy.deepcopy(config))
    with pytest.raises(SystemExit, match=r"has no \[officials.districts\]"):
        officials.load(config, data_dir, today=BUILT_AT.date())


def test_side_split_where_it_crosses_into_another_district(tmp_path):
    """A district line within a ward splits a side as a ward line does: numbers near it get both
    districts; the ward and precinct are the same either side."""
    lon0, lat0 = -70.70, 42.60
    dx = 400 / (111_320 * 0.7373)
    wards = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"ward": "1", "precinct": "1"}, "geometry": square(lon0 - 0.01, lon0 + 0.01, lat0, lat0 + 0.01)}]}
    districts = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"district": "3"}, "geometry": square(lon0 - 0.01, lon0 + dx / 2, lat0, lat0 + 0.01)},
        {"type": "Feature", "properties": {"district": "4"}, "geometry": square(lon0 + dx / 2, lon0 + 0.01, lat0, lat0 + 0.01)}]}
    (tmp_path / "wards.geojson").write_text(json.dumps(wards))
    (tmp_path / "districts.geojson").write_text(json.dumps(districts))
    ward_at, _ = fa.ward_finder(tmp_path / "wards.geojson", True, tmp_path / "districts.geojson")
    line = [(lon0, lat0), (lon0 + dx, lat0)]
    runs = fa.place_side(fa.Side(line, 1), ward_at, 1, 99, 1)
    joined = fa.join([(1, low, high, *fa.placed(places, True, True)) for low, high, places in runs])
    assert [r[3:] for r in joined] == [["1", "1", "3"], ["1", "1", ["3", "4"]], ["1", "1", "4"]]
    # Without precincts, the precinct is null; outside every district, the range has none.
    assert fa.join([(1, 1, 9, frozenset({"1"}), None, frozenset({"3"}))]) == [[1, 9, 1, "1", None, "3"]]
    assert fa.placed(frozenset({("1", None)}), False, True) == (frozenset({"1"}), None, None)
    assert fa.join([(1, 1, 9, frozenset({"1"}), None, None)]) == [[1, 9, 1, "1"]]
    assert fa.districts_of([[1, 9, 1, "1", None, "3"], [11, 19, 1, "1", None, ["3", "4"]], [21, 29, 1, "1"]]) == ["3", "4"]
    assert fa.place_of([[1, 9, 1, "1", None, "3"]]) == (["1"], [])


def test_address_ranges_by_district(town):
    config, data_dir = town
    fd.run(config, FakeArcGIS(HALVES), data_dir, now=FETCHED_AT)
    config = council_by_district(config)
    assert fa.run(config, FakeCensus(), data_dir, now=FETCHED_AT)["year"] == 2026
    saved = json.loads((data_dir / fa.FILE).read_text())
    assert saved["districts_sha"] == fd.districts_sha(data_dir / fd.FILE)
    main = saved["streets"]["Main St"]
    assert {json.dumps(r[5]) for r in main} == {'"A"', '"B"', '["A", "B"]'}
    # Each range is still in its ward and precinct, as without districts.
    assert fa.find(saved, "401 Main St")["wards"] == ["1"] and fa.find(saved, "401 Main St")["precincts"] == ["2"]
    assert fa.find(saved, "401 Main St")["districts"] == ["B"]
    assert fa.find(saved, "12 Main St")["districts"] == ["A"]
    assert fa.find(saved, "Main St")["districts"] == ["A", "B"]
    assert fa.load(data_dir, config) is not None
    # New districts: the box waits for the ranges to be made again.
    moved = copy.deepcopy(HALVES)
    moved["features"][0]["geometry"] = square(-70.80, SPLIT + 0.001, 42.55, 42.70)
    fd.run(config, FakeArcGIS(moved), data_dir, now=FETCHED_AT + timedelta(days=31))
    assert fa.load(data_dir, config) is None
    assert fa.run(config, FakeCensus(), data_dir, now=FETCHED_AT + timedelta(days=31))["year"] == 2026
    assert fa.load(data_dir, config) is not None
    assert "skipped" in fa.run(config, FakeCensus(), data_dir, now=FETCHED_AT + timedelta(days=32))


def test_page_names_the_district(town, tmp_path, monkeypatch):
    from pipeline import build_site
    config, data_dir = town
    built = tmp_path / "built-data"
    from conftest import DATA_DIR
    shutil.copytree(DATA_DIR, built)
    fd.run(config, FakeArcGIS(HALVES), built, now=FETCHED_AT)
    config = council_by_district(config)
    fa.run(config, FakeCensus(), built, now=FETCHED_AT)
    monkeypatch.setattr(build_site, "load_config", lambda slug: config)
    out = tmp_path / "site"
    build_site.build("gloucester", out, data_dir=built, now=BUILT_AT)
    page = (out / "officials" / "index.html").read_text()
    assert '<h2 id="districts">Council districts</h2>' in page
    card = page.split('<li id="district-a" data-district="A">', 1)[1].split("</li>\n  \n", 1)[0]
    assert "<h3>Council District A</h3>" in card and 'City Council: <a href="#city-council-avery-example">Avery Example</a>' in card
    # A district seat's Seat links its district.
    assert '<a href="#district-a">District A</a>' in page
    assert 'data-districts="/officials/districts.json?v=' in page
    shapes = json.loads((out / "officials" / "districts.json").read_text())
    assert [d["district"] for d in shapes] == ["A", "B"] and shapes[0]["outline"]
    strings = json.loads(page.split("data-strings='", 1)[1].split("'", 1)[0].replace("&#39;", "'"))
    assert strings["district"] == "Council District {district}" and "in_district" in strings
    addresses = json.loads((out / "officials" / "addresses.json").read_text())
    assert any(len(r) == 6 for r in addresses["streets"]["Main St"])
    about = (out / "about" / "index.html").read_text()
    assert '<strong>Council district maps:</strong> <a href="https://example.org/districts"' in about
    assert "City of Example<span" in about and "</a>, 2023 boundaries." in about


class RepeatingLayer(FakeArcGIS):
    """A layer that ignores resultOffset: every page is its first, said not to be the last."""

    def get(self, url):
        self.urls.append(url)
        return FakeJSONResponse({**self.collection, "features": self.collection["features"][:2],
                                 "properties": {"exceededTransferLimit": True}})


def test_a_layer_that_repeats_its_first_page_is_an_error(tmp_path):
    config = districts_config(load_config("gloucester"), BOSTON_LAYER, "DISTRICT")
    client = RepeatingLayer(BOSTON)
    with pytest.raises(FetchError, match="same page again"):
        fd.run(config, client, tmp_path, now=FETCHED_AT)
    assert len(client.urls) == 2 and not (tmp_path / fd.FILE).exists()


def test_districts_the_seats_name_must_stay(tmp_path):
    """A source that renames its districts keeps the saved file, rather than stop the town's builds."""
    config = council_by_district(districts_config(load_config("gloucester")))
    fd.run(config, FakeArcGIS(HALVES), tmp_path, now=FETCHED_AT)
    renamed = copy.deepcopy(HALVES)
    renamed["features"][0]["properties"]["NAME"] = "District A"
    with pytest.raises(ValueError, match="has no district A, which members' seats"):
        fd.run(config, FakeArcGIS(renamed), tmp_path, now=FETCHED_AT + timedelta(days=31), force=True)
    assert fd.names(tmp_path, config) == {"A", "B"}


def test_a_new_property_is_read_at_once(tmp_path):
    config = districts_config(load_config("gloucester"))
    fd.run(config, FakeArcGIS(HALVES), tmp_path, now=FETCHED_AT)
    relabeled = {**HALVES, "features": [{**f, "properties": {"LABEL": f["properties"]["NAME"]}} for f in HALVES["features"]]}
    config["officials"]["districts"]["property"] = "LABEL"
    assert fd.run(config, FakeArcGIS(relabeled), tmp_path, now=FETCHED_AT + timedelta(days=1))["districts"] == ["A", "B"]
