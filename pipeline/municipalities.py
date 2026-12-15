"""Every municipality in a state, from the Census Bureau's own file: the list the archive's coverage file is keyed by.

The Population Estimates Program's file for a state (pipeline/census.py) has a row for each county subdivision
(summary level 061) with its functional status. Kept:

- A, an active government; C, Connecticut's consolidated city-towns; F, a city whose county subdivision is
  "fictitious" because the incorporated place fills it.

Left out:

- S (Maine's unorganized territories), N (gores, grants, locations and purchases with no government), I (Vermont's
  and New Hampshire's inactive towns), and reservations, which are tribal governments, not towns.

A town in two counties has a row in each; it's kept once, keyed by its state's and county subdivision's FIPS codes
(`geoid`, 7 digits, which name it whatever county a part is in), with its parts' populations summed. Its Census
name is split into the name and the kind ("Rutland city" -> "Rutland", "city"; "Barnstable Town city" ->
"Barnstable Town", "city"). This works where a state's municipalities are its county subdivisions (New England's,
and others'); a state whose municipalities are incorporated places would be read from their rows instead.

    python -m pipeline.municipalities STATE [--estimates FILE] [--out FILE]

writes the state's municipalities as CSV (state, town, kind, geoid, geo_type, population, population_vintage,
population_2020): from a downloaded file, or the newest fetched from the Census Bureau.
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline import census, states

KEEP = {"A", "C", "F"}
TRIBAL = re.compile(r"\bReservation$")
KIND = re.compile(r"\s+(city|town|plantation|village|borough|township)$")
FIELDS = ["state", "town", "kind", "geoid", "geo_type", "population", "population_vintage", "population_2020"]


def municipalities(text: str, state: str) -> list[dict]:
    """The state's municipalities from its estimates file, sorted by name."""
    found: dict[str, dict] = {}
    for name, row, years in census.towns(text):
        if row.get("FUNCSTAT") not in KEEP or TRIBAL.search(name):
            continue
        geoid = row["STATE"] + row["COUSUB"]
        m = KIND.search(name)
        town, kind = (name[:m.start()], m.group(1)) if m else (name, "")
        vintage = max(years) if years else None
        entry = found.setdefault(geoid, {"state": state.upper(), "town": town, "kind": kind, "geoid": geoid,
                                         "geo_type": "cousub", "population": 0, "population_vintage": vintage,
                                         "population_2020": 0})
        entry["population"] += years.get(vintage, 0) if vintage else 0
        entry["population_2020"] += int(row.get("ESTIMATESBASE2020") or 0)
    return sorted(found.values(), key=lambda r: (r["town"], r["geoid"]))


def to_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state", help="the state's two-letter code (MA)")
    p.add_argument("--estimates", type=Path, help="a downloaded estimates file, in place of fetching one")
    p.add_argument("--fips", help="the state's FIPS code, for a state with no package here")
    p.add_argument("--out", type=Path, help="where to write the CSV (default: standard output)")
    a = p.parse_args(argv)
    code = a.state.upper()
    if a.estimates:
        text = census.decode(a.estimates.read_bytes())
    else:
        fips = a.fips or getattr(states.packaged().get(code), "fips", "")
        if not fips:
            p.error(f"{code} has no package here: give its FIPS code with --fips")
        text = census.fetch(fips, datetime.now(timezone.utc))
    if not census.is_estimates(text):
        p.error("not a Census estimates file")
    rows = municipalities(text, code)
    if not rows:
        p.error("no municipalities found in the file")
    body = to_csv(rows)
    if a.out:
        a.out.write_text(body)
    else:
        sys.stdout.write(body)
    print(f"{len(rows)} municipalities in {code}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
