"""A town's council districts beside its wards, from a boundary file the town's
config names ([officials.districts]) -> data/districts.geojson.

A town's areas ([town] areas, pipeline/officials.py) are one kind: its wards,
voting precincts or districts. Some cities elect councilors by districts whose
lines follow neither (Boston's nine City Council districts, drawn in 2023,
split wards and precincts), alongside wards that the rest of the site uses. So
a town can have its districts too, from their own boundary file: the Officials
page lists each district's members, and the address box and the map name a
reader's district with their ward.

The config says where the file comes from and how to read it:

    [officials.districts]
    url = "https://services.arcgis.com/.../FeatureServer/0"   # an ArcGIS layer, or a GeoJSON file's address
    property = "DISTRICT"                                      # the feature property that names the district
    publisher = "City of Boston"                               # credited on the About page, with the year
    year = 2023                                                # the districts were drawn, and optionally
    page = "https://data.boston.gov/dataset/city-council-districts-2023-2032"   # their page (else url)

and each member whose seat a district elects says which ([[officials.bodies]]
members' district = "3"). An ArcGIS layer (a FeatureServer's or MapServer's
numbered layer) is asked for its features as GeoJSON in longitude and latitude,
a page at a time; any other address is read as a GeoJSON file.

The file is written as the ward files are: each feature's district name, as
text, in a property of its own ("district"), coordinates rounded to 6 places
(about 10 cm), sorted by district. Lines drawn once a decade rarely change, so
the source is asked again every CHECK_DAYS days; the file is written again only
when its districts change (districts_sha, which the address ranges record:
pipeline/fetch_addresses.py makes them again when it changes).

Anything that reads districts reads this file the same way: officials.py for
the page, fetch_addresses.py for the address box, and (with geo.PrecinctLookup)
anything that places a point, such as a 311 request, in its district.

Usage:
    python -m pipeline.fetch_districts [--town boston] [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.files import write_atomic
from pipeline.http import FetchError, vendor_client

FILE = "districts.geojson"
# How often the source is asked whether its districts changed.
CHECK_DAYS = 30
# An ArcGIS layer's address: a FeatureServer's or MapServer's numbered layer.
ARCGIS_LAYER = re.compile(r"https://[^?#]+/(?:FeatureServer|MapServer)/\d+/?")
KEYS = {"url", "property", "publisher", "year", "page"}
# Coordinates to about 10 cm, as the ward files are.
PLACES = 6
# A layer's features asked for a page at a time, this many a page; a layer that hasn't finished after MAX_PAGES
# pages (a layer that ignores resultOffset and repeats its first page) is an error, not a loop.
PAGE_SIZE = 1000
MAX_PAGES = 100


def settings(config: dict) -> dict | None:
    """The town's [officials.districts] table, or None for a town without districts beside its areas."""
    return (config.get("officials") or {}).get("districts")


def check(config: dict) -> None:
    """A town's [officials.districts] table, checked when its config is loaded."""
    table = settings(config)
    if table is None:
        return
    where = f"[officials.districts] in config/{config['slug']}.toml"
    if not isinstance(table, dict):
        raise SystemExit(f"{where} must be a table: url, property, publisher, year and page.")
    if unknown := set(table) - KEYS:
        raise SystemExit(f"{where}: unknown {', '.join(sorted(unknown))}; it takes {', '.join(sorted(KEYS))}.")
    missing = [key for key in ("url", "property", "publisher", "year") if not table.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the boundary file's address (an ArcGIS layer, or a "
                         "GeoJSON file), the feature property that names each district, who publishes it, and the "
                         "year the districts were drawn.")
    if not str(table["url"]).startswith("https://"):
        raise SystemExit(f"{where}: url must be an https:// address.")
    if not isinstance(table["property"], str):
        raise SystemExit(f'{where}: property must be the name of a feature property, like "DISTRICT".')
    if isinstance(table["year"], bool) or not (isinstance(table["year"], int) and 1900 < table["year"] < 2200):
        raise SystemExit(f"{where}: year must be the year the districts were drawn, like 2023.")
    if table.get("page") and not str(table["page"]).startswith("https://"):
        raise SystemExit(f"{where}: page must be an https:// address.")
    if config.get("town", {}).get("areas") == "districts":
        raise SystemExit(f'{where}: [town] areas = "districts" already makes the ward file the districts. '
                         "[officials.districts] is for districts beside wards or precincts; keep one.")


def path(data_dir: Path, config: dict) -> Path | None:
    """The town's district file, or None for a town without districts, or before it is first fetched (the
    page is then built without them, as with a section's data before its first fetch; officials.load warns)."""
    if settings(config) is None:
        return None
    found = data_dir / FILE
    return found if found.exists() else None


def names(data_dir: Path, config: dict) -> set[str]:
    """The town's districts' names, as members' district gives them; empty without a district file."""
    found = path(data_dir, config)
    if found is None:
        return set()
    return {f["properties"]["district"] for f in json.loads(found.read_text(encoding="utf-8"))["features"]}


def districts_sha(found: Path) -> str:
    """The districts' own hash: their names and shapes, not when they were last checked."""
    features = json.loads(found.read_text(encoding="utf-8"))["features"]
    return hashlib.sha256(json.dumps(features, separators=(",", ":")).encode()).hexdigest()[:16]


def query_url(url: str, prop: str, offset: int = 0) -> str:
    """An ArcGIS layer's features as GeoJSON, in longitude and latitude, PAGE_SIZE from offset on, in a
    stable order (by the property, then the layer's object id), so pages neither repeat nor skip a feature."""
    return url.rstrip("/") + "/query?" + urlencode({
        "where": "1=1", "outFields": prop, "returnGeometry": "true", "outSR": 4326, "f": "geojson",
        "orderByFields": prop, "resultOffset": offset, "resultRecordCount": PAGE_SIZE})


def download(client, url: str, prop: str) -> list[dict]:
    """The source's features: an ArcGIS layer's, a page at a time until it says there are no more, or a
    GeoJSON file's."""
    if not ARCGIS_LAYER.fullmatch(url):
        return features_of(client.get(url).json(), url)
    found: list[dict] = []
    last = None
    for _ in range(MAX_PAGES):
        page = client.get(query_url(url, prop, len(found))).json()
        if "error" in page:
            raise FetchError(f"{url}: the layer answered with an error: {page['error'].get('message', page['error'])}")
        more = features_of(page, url)
        if more and more == last:
            raise FetchError(f"{url}: the layer gave the same page again; it may not page its results")
        found += more
        last = more
        # ArcGIS says a page isn't the last with exceededTransferLimit (in GeoJSON, under properties).
        if not more or not (page.get("properties") or {}).get("exceededTransferLimit", page.get("exceededTransferLimit")):
            return found
    raise FetchError(f"{url}: the layer had more than {MAX_PAGES} pages of districts")


def features_of(data, url: str) -> list[dict]:
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection" or not isinstance(data.get("features"), list):
        raise ValueError(f"{url} isn't a GeoJSON FeatureCollection")
    crs = ((data.get("crs") or {}).get("properties") or {}).get("name", "")
    if crs and not re.search(r"CRS84$|EPSG::?4326$", crs):
        raise ValueError(f"{url} is in {crs}, not longitude and latitude: for an ArcGIS layer, give the layer's "
                         "address; for a file, its GeoJSON in WGS 84")
    return data["features"]


def _round(coordinates):
    if isinstance(coordinates[0], list):
        return [_round(c) for c in coordinates]
    return [round(coordinates[0], PLACES), round(coordinates[1], PLACES)]


def district_key(name: str) -> tuple:
    """District 2 before District 10; districts named with letters after numbers."""
    return (0, int(name), "") if name.isdigit() else (1, 0, name)


def name_of(value) -> str:
    """A district's name as text: 3 and 3.0 are "3"."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def collection(features: list[dict], prop: str, url: str) -> dict:
    """The town's district file: each polygon's district, by name, sorted, coordinates rounded."""
    out = []
    for f in features:
        props = f.get("properties") or {}
        geometry = f.get("geometry") or {}
        if prop not in props:
            raise ValueError(f"{url}'s features have no {prop!r}; they have {', '.join(sorted(props)) or 'none'}")
        name = name_of(props[prop]) if props[prop] is not None else ""
        if not name:
            raise ValueError(f"a feature of {url} has no {prop}")
        if geometry.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError(f"District {name} of {url} is a {geometry.get('type')}, not a polygon")
        coordinates = _round(geometry["coordinates"])
        rings = coordinates if geometry["type"] == "Polygon" else [ring for poly in coordinates for ring in poly]
        if not all(-180 <= x <= 180 and -90 <= y <= 90 for ring in rings for x, y in ring):
            raise ValueError(f"District {name} of {url} isn't in longitude and latitude")
        out.append({"type": "Feature", "properties": {"district": name},
                    "geometry": {"type": geometry["type"], "coordinates": coordinates}})
    if not out:
        raise ValueError(f"{url} has no districts")
    # By district, then by shape: a district in several features keeps one order whatever order the source gives.
    out.sort(key=lambda f: (district_key(f["properties"]["district"]), json.dumps(f["geometry"]["coordinates"])))
    return {"type": "FeatureCollection", "source": url, "property": prop, "features": out}


def run(config: dict, client, data_dir: Path, now: datetime | None = None, force: bool = False) -> dict:
    table = settings(config)
    if table is None:
        return {"skipped": "no [officials.districts]"}
    now = now or datetime.now(ZoneInfo(config["site"]["timezone"]))
    found = data_dir / FILE
    saved = json.loads(found.read_text(encoding="utf-8")) if found.exists() else None
    same_source = (saved is not None and saved.get("source") == table["url"]
                   and saved.get("property") == table["property"])
    if same_source and not force and now - datetime.fromisoformat(saved["checked_at"]) < timedelta(days=CHECK_DAYS):
        return {"skipped": f"checked {saved['checked_at'][:10]}"}
    data = collection(download(client, table["url"], table["property"]), table["property"], table["url"])
    # Districts the members' seats name, and the new file hasn't (the source renamed or renumbered them): the
    # file is kept as it was, rather than stop every build of the town until its config names them again.
    names = {f["properties"]["district"] for f in data["features"]}
    seats = {str(m["district"]) for body in config["officials"].get("bodies", [])
             for m in body.get("members", []) + (body.get("incoming") or {}).get("members", []) if "district" in m}
    if missing := sorted(seats - names, key=district_key):
        raise ValueError(f"{table['url']} has no district {', '.join(missing)}, which members' seats in "
                         f"config/{config['slug']}.toml name (it has {', '.join(sorted(names, key=district_key))}); "
                         f"{FILE} is kept as it was")
    changed = not same_source or saved["features"] != data["features"]
    data["checked_at"] = now.isoformat(timespec="seconds")
    data["updated_at"] = data["checked_at"] if changed else saved.get("updated_at", data["checked_at"])
    # One line a feature, so a change reads district by district in a diff.
    head = json.dumps({k: v for k, v in data.items() if k != "features"}, ensure_ascii=False, separators=(",", ":"))
    body = ",\n".join(json.dumps(f, separators=(",", ":")) for f in data["features"])
    write_atomic(found, head[:-1] + ',"features":[\n' + body + "\n]}\n")
    districts = sorted({f["properties"]["district"] for f in data["features"]}, key=district_key)
    return {"districts": districts, "changed": changed}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--force", action="store_true", help="ask the source again, even if it was asked recently")
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, "officials") or settings(config) is None:
        return 0
    client = vendor_client(None, config["site"]["user_agent"], delay=1.1, timeout=120.0)
    try:
        result = run(config, client, args.data, force=args.force)
    except (FetchError, KeyError, ValueError) as e:
        print(f"::warning::The council districts could not be fetched: {e}")
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
