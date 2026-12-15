"""Where a town's 311 requests come from, and what that source records.

A town's 311 requests come from one of three sources, each turned on by its
config table: SeeClickFix ([seeclickfix], pipeline/fetch_311.py), or a city's
open data portal, Socrata ([socrata_311], pipeline/fetch_socrata_311.py) or
CKAN ([ckan_311], pipeline/fetch_ckan_311.py). Each saves the same records in
data/311/requests.json, and pipeline/compute_311.py works out the same
scorecard from any. What differs is what the source records, and so what the
311 pages can show (describe()):

  acknowledged  when city staff acknowledged a request (SeeClickFix only)
  locations     an address and a map point: the maps, the repeat locations, the street lookup
  links         a public page for each request, which the lists link
  areas         a ward (or precinct, or district) for each request: from the map point and
                the ward file on SeeClickFix, from the row on a portal that records it
  status_dates  when an open request's status last changed, for the open requests with no
                update in over a year (not on CKAN, whose rows date only a request's close)
"""

from __future__ import annotations

from pipeline import ckan, socrata

TABLES = ("seeclickfix", "socrata_311", "ckan_311")
# The open data portals' tables: their requests carry the city's own ward, and are credited to the portal.
PORTALS = {"socrata_311": socrata, "ckan_311": ckan}


def table(config: dict) -> str | None:
    """The config table of the town's 311 source, or None for a town without 311."""
    return next((t for t in TABLES if t in config), None)


def settings(config: dict) -> dict:
    return config.get(table(config) or "", {})


def has_areas(config: dict) -> bool:
    """Whether requests are placed in wards, precincts or districts."""
    if "seeclickfix" in config:
        # A town with no wards or precincts has no precincts_file.
        return bool(config["seeclickfix"].get("precincts_file"))
    source = table(config)
    if source in PORTALS:
        return "ward" in PORTALS[source].fields(config[source])
    return False


def population_file(config: dict) -> str | None:
    """The file in data/static/ whose features give each area's population_2020, for requests per
    1,000 residents: SeeClickFix's ward file, or for a portal's wards, its table's wards_file or the
    Officials page's."""
    if "seeclickfix" in config:
        return config["seeclickfix"].get("precincts_file")
    if has_areas(config):
        return settings(config).get("wards_file") or config.get("officials", {}).get("wards_file")
    return None


def describe(config: dict) -> dict | None:
    """What the 311 pages need to know about the source, or None for a town without 311."""
    source = table(config)
    if source == "seeclickfix":
        return {"table": source, "settings": config[source], "name": "SeeClickFix", "url": "https://seeclickfix.com",
                "acknowledged": True, "locations": True, "links": True, "areas": has_areas(config), "status_dates": True}
    if source in PORTALS:
        s = config[source]
        url = f"https://{s['domain']}/d/{s['dataset']}" if source == "socrata_311" else f"https://{s['domain']}/dataset/{s['dataset']}"
        return {"table": source, "settings": s, "name": s["publisher"], "url": url,
                "portal": s["domain"], "license": s.get("license"), "license_url": s.get("license_url"),
                "acknowledged": False, "locations": False, "links": False, "areas": has_areas(config),
                "status_dates": source == "socrata_311"}
    return None
