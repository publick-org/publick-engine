"""Maine's average single-family tax bill, calculated by Publick.

Maine doesn't publish an average bill, so Publick calculates one, as for New
Hampshire: the average assessed value (land plus buildings) of the town's
single-family homes, from the Maine GeoLibrary's parcel assessment table
(Maine Parcels Organized Towns ADB, on the state's ArcGIS server), times the
town's tax rate for the newest tax year in Maine Revenue Services' Municipal
Valuation Return Statistical Summary (figures/tax.json, from the yearly
extract). Exemptions, such as the homestead exemption, aren't taken off, so
it's the bill before them. The figure is labeled with the MVR's tax year: the
year whose April 1 assessment the rate was set on.

The parcel table is what towns choose to send the GeoLibrary, when they choose
to: it has no assessment year, only about 170 towns have values in it, and some
of those are years old. So the figure is calculated only while the town's
parcels add up to about the MVR's taxable land and buildings for that year
(VALUE_CHECK); otherwise the figure already saved is kept, with a warning. Each
tax year's figure is saved as it's calculated, so the history grows a year at
a time.

Towns code their parcels' land use differently ("101" is a single-family home
in Lewiston, "1010" in many towns, often with codes of their own for waterfront
homes), so the single-family codes are the town's own, in [finance]
single_family_use, read off the town's rows of the table (its LAND_USE and
LAND_USE_D fields). A town whose parcels are all coded "0", with only a
description, can't have its homes picked out this way. Writes
data/finance/tax_bill.json. Run by python -m pipeline.fetch_finance.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from pipeline.files import save_json
from pipeline.http import FetchError, PoliteClient, vendor_client
from pipeline.i18n import N_, _
from pipeline.rhythms import Part, Rhythm, latest_year, on
from pipeline.states.me import figures

PARCELS = ("https://services1.arcgis.com/RbMX0mRVOFNTdLzd/arcgis/rest/services/"
           "Maine_Parcels_Organized_Towns/FeatureServer/9/query")
PARCELS_PAGE = "https://www.arcgis.com/home/item.html?id=346131b710a645ffb624f448a9cba6d4"
# A parcel's assessed value: the table has land and buildings in separate fields.
VALUE = "LAND_VAL + BLDG_VAL"
# The town's parcels, all of them, over the MVR's taxable land and buildings for the tax year. Parcels
# include property exempt from tax, which the valuation leaves out, so the ratio is a little over 1
# (Lewiston's is 1.10 for 2024). Parcels sent before a revaluation, or only some of a town's, put it far outside.
VALUE_CHECK = (0.9, 1.3)


# MRS publishes a tax year's summary in the November or December after the next
# (2024's is dated November 19, 2025); it reaches the engine's figures when it's
# extracted (extract.py).
RHYTHM = Rhythm(N_("Tax bill (calculated)"), "finance/tax_bill.json", "Fetch tax bill", "yearly", (
    Part(latest_year("years", "tax_year"), on(12, years_after=1), lambda y: _("Tax year {year}").format(year=y)),
))


def client(config: dict) -> PoliteClient:
    return vendor_client("arcgis", config["site"]["user_agent"], delay=1.0, timeout=60)


def quoted(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def parcel_stats(client, geocode: str, uses: tuple[str, ...] | None = None) -> dict:
    """Count, total, and average assessed value of the town's parcels (with uses, only those with a value).

    The service takes a statistic on an expression, so the average is of each parcel's land plus buildings."""
    where = f"GEOCODE = {quoted(geocode)}"
    if uses:
        where += f" AND LAND_USE IN ({', '.join(quoted(u) for u in uses)}) AND {VALUE} > 0"
    stats = [{"statisticType": t, "onStatisticField": f, "outStatisticFieldName": t}
             for t, f in (("count", "OBJECTID"), ("sum", VALUE), ("avg", VALUE))]
    data = client.get(PARCELS + "?" + urlencode({"where": where, "outStatistics": json.dumps(stats), "f": "json"})).json()
    if "error" in data:
        raise FetchError(f"parcel table: {data['error'].get('message')}")
    found = data["features"][0]["attributes"] if data.get("features") else {}
    if not found.get("count") or not found.get("sum"):
        return {"count": found.get("count") or 0, "total": None, "average": None}
    return {"count": found["count"], "total": found["sum"], "average": found["avg"]}


def town_values(client, geocode: str) -> dict:
    """Every parcel of the town: how many, the sum of their land values and of their building values, and how
    many have each (a count on a field counts the parcels where it isn't empty, NULL). Summed apart, so a parcel
    with one of them empty (a vacant lot's building value) still counts its other: LAND_VAL + BLDG_VAL is empty
    for it. A statistic the answer leaves out is None, not 0, so it isn't taken for an empty field."""
    fields = (("count", "OBJECTID", "count"), ("sum", "LAND_VAL", "land"), ("sum", "BLDG_VAL", "buildings"),
              ("count", "LAND_VAL", "land_values"), ("count", "BLDG_VAL", "building_values"))
    stats = [{"statisticType": t, "onStatisticField": f, "outStatisticFieldName": n} for t, f, n in fields]
    where = f"GEOCODE = {quoted(geocode)}"
    data = client.get(PARCELS + "?" + urlencode({"where": where, "outStatistics": json.dumps(stats), "f": "json"})).json()
    if "error" in data:
        raise FetchError(f"parcel table: {data['error'].get('message')}")
    found = data["features"][0]["attributes"] if data.get("features") else {}
    return {n: (int(found[n]) if t == "count" else found[n]) if found.get(n) is not None else None
            for t, _, n in fields}


def parcels(n: int) -> str:
    return f"{n:,} parcel" + ("" if n == 1 else "s")


def missing_values(values: dict, at_least: float = 0.0) -> str:
    """The town's parcels whose land or building value is empty (NULL) or 0 in the table, for an error or
    warning: "" when none is (or the answer didn't count them). With at_least, only a field empty on at least that
    share of the parcels: fewer couldn't explain the gap it's given for.
    {"count": 7805, "building_values": 0, "buildings": None, ...} -> "all 7,805 parcels have no building value
    (BLDG_VAL is empty)"."""
    count, said = values["count"] or 0, []
    for total, filled, what, field in (("land", "land_values", "land", "LAND_VAL"),
                                       ("buildings", "building_values", "building", "BLDG_VAL")):
        if values[filled] is None or not count:
            continue
        empty, zero = count - values[filled], bool(values[filled]) and not values[total]
        if empty and empty / count >= at_least:
            some = ("its only parcel has" if count == 1 else f"all {parcels(count)} have" if empty == count else
                    f"{empty:,} of {parcels(count)} {'has' if empty == 1 else 'have'}")
            said.append(f"{some} no {what} value ({field} is empty)")
        if zero:
            # A sum of 0 over the parcels that have the value: every one of them is 0.
            some = ("its only parcel has" if count == 1 else f"all {parcels(count)} have" if not empty else
                    f"the other {values[filled]:,} {'has' if values[filled] == 1 else 'have'}")
            said.append(f"{some} a {what} value of 0 ({field})")
    return "; ".join(said)


def mills(rate: float) -> float:
    """MRS's rate as dollars per $1,000 of assessed value: 0.03177 -> 31.77."""
    return round(rate * 1000, 3)


def method(tax_year: int, parcels: int, uses: tuple[str, ...]) -> str:
    codes = ", ".join(f'"{u}"' for u in uses)
    return (f"The average assessed value, land and buildings, of {parcels:,} single-family homes (land use "
            f"{codes}) in the Maine GeoLibrary's parcel table, times the {tax_year} tax rate from Maine "
            "Revenue Services. It's the bill before exemptions, such as the homestead exemption.")


def run(config: dict, client, data_dir: Path, now: datetime | None = None, force: bool = False) -> dict:
    now = now or datetime.now(ZoneInfo(config["site"]["timezone"]))
    fin = config["finance"]
    name = figures.municipality(config)
    geocode = str(fin["megis_geocode"])
    uses = fin["single_family_use"]
    # One code may be written without a list: "1010", not ["1010"].
    uses = (str(uses),) if isinstance(uses, (str, int)) else tuple(str(u) for u in uses)
    tax_year, mvr = figures.rows("tax", name)[-1]
    path = data_dir / "finance" / "tax_bill.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() and not force else {}
    years = {y["tax_year"]: y for y in saved.get("years", [])}

    values = town_values(client, geocode)
    if not values["count"]:
        raise FetchError(f"no parcels for GEOCODE {geocode} in the parcel table")
    # A tax bill needs both: a town whose table has land values but no building values (or the reverse, or all 0)
    # is said so, rather than given the value check's reason (another year's values), and keeps a saved bill.
    whole = bool(values["land"]) and bool(values["buildings"])
    ratio = ((values["land"] or 0) + (values["buildings"] or 0)) / mvr["land_buildings"]
    result = {"tax_year": tax_year, "value_ratio": round(ratio, 3)}
    if whole and VALUE_CHECK[0] <= ratio <= VALUE_CHECK[1]:
        homes = parcel_stats(client, geocode, uses)
        if not homes["count"]:
            raise FetchError(f"no parcels with land use {', '.join(uses)} for GEOCODE {geocode}; set [finance] "
                             "single_family_use to the town's single-family codes")
        rate = mills(mvr["rate"])
        years[tax_year] = {
            "tax_year": tax_year, "period": f"Tax year {tax_year}",
            "average_bill": round(homes["average"] * rate / 1000), "average_value": round(homes["average"]),
            "parcels": homes["count"], "rate": rate, "certified_ratio": mvr.get("ratio"),
            "calculated": method(tax_year, homes["count"], uses),
        }
        result["average_bill"] = years[tax_year]["average_bill"]
    elif not whole:
        missing = missing_values(values) or "its land or building values add up to 0"
        print(f"::warning::{name}'s parcels in the parcel table (GEOCODE {geocode}) can't make a tax bill: {missing}. "
              + ("Kept the saved tax bill." if years else "No tax bill saved."))
        result["kept"] = sorted(years)
        if not years:
            raise FetchError(f"no assessed values for GEOCODE {geocode} in the parcel table: {missing}")
    else:
        # The parcel table's values aren't the MVR's newest year's (an old submission, most often). Where the sum
        # is short, parcels with empty values may be why too, if there are enough of them to make up the gap
        # (at about the average parcel's value); they can't make it too high.
        missing = missing_values(values, at_least=1 - ratio / VALUE_CHECK[0]) if ratio < VALUE_CHECK[0] else ""
        print(f"::warning::{name}'s parcels add up to {ratio:.2f} times its {tax_year} taxable land and buildings "
              f"in the MVR, outside {VALUE_CHECK[0]}–{VALUE_CHECK[1]}: the town's values in the parcel table may be "
              f"from another year{f', or {missing}' if missing else ''}. "
              + ("Kept the saved tax bill." if years else "No tax bill saved."))
        result["kept"] = sorted(years)
        if not years:
            raise FetchError(f"{name}'s parcel values don't match its {tax_year} MVR valuation"
                             + (f" ({missing})" if missing else "") + "; no tax bill yet")
    data = {
        "updated_at": now.isoformat(timespec="seconds"),
        "figures_extracted_at": figures.extracted_at("tax"),
        "source": "Calculated by Publick from Maine Revenue Services' Municipal Valuation Return Statistical Summary "
                  "and the Maine GeoLibrary's parcel table",
        "source_url": figures.load("tax")["source_url"],
        "parcels_url": PARCELS_PAGE,
        "years": [years[y] for y in sorted(years)],
    }
    save_json(path, data)
    return result
