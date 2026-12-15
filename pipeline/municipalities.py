"""Every municipality in a state, from the Census Bureau's own file: the list the archive's coverage file is keyed by.

The Population Estimates Program's file for a state (pipeline/census.py) has a row for each county subdivision
(summary level 061) with its functional status. Kept:

- A, an active government; C, a government consolidated with another (Connecticut's city-towns); F, a city whose
  county subdivision is "fictitious" because the incorporated place fills it.

Left out, and counted by status on standard error:

- every other status: S (statistical areas, such as Maine's unorganized territories), N (gores, grants, locations
  and purchases with no government), I (inactive towns), B and G (partly consolidated or subordinate governments);
- reservations, by the name the Census gives them ("... Reservation"): in Maine they carry status F, so the name is
  the only mark of a tribal government in this file.

A town in two counties has a row in each; it's kept once, keyed by its state's and county subdivision's FIPS codes
(`geoid`, 7 digits, which name it whatever county a part is in), with its parts' populations summed. Its Census
name is split into the name and the kind, the name's last word where it's in lower case ("Rutland city" ->
"Rutland", "city"; "Barnstable Town city" -> "Barnstable Town", "city"; "Canton charter township" -> "Canton",
"charter township"); a kind not in KINDS is kept, with a warning. Names repeat within a state (Rutland city and
Rutland town): the geoid, or the name with its kind, tells them apart.

What this lists is the state's county subdivisions with a government. That's every municipality in New England,
New Jersey and Pennsylvania, where they're the units of local government. In a state where villages or cities
are governments inside its towns or townships (New York, Michigan, Ohio, Wisconsin and others), those places
aren't listed here; nor is a state whose county subdivisions are only statistical, which gives none and is refused.

    python -m pipeline.municipalities STATE [--estimates FILE | --fips CODE] [--out FILE]

writes the state's municipalities as CSV (state, name, kind, geoid, geo_type, population, population_vintage,
population_2020): from a downloaded file, or the newest fetched from the Census Bureau.
"""

from __future__ import annotations

import argparse
import collections
import csv
import io
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline import census, states

KEEP = {"A", "C", "F"}
TRIBAL = re.compile(r"\bReservation$")
# The kinds known: another lower-case last word is still taken as the kind, with a warning.
KINDS = {"city", "town", "plantation", "village", "borough", "township", "charter township", "gore", "grant",
         "location", "purchase"}
FIELDS = ["state", "name", "kind", "geoid", "geo_type", "population", "population_vintage", "population_2020"]


def split_name(census_name: str) -> tuple[str, str]:
    """A Census name's municipality and kind: its last word, where it's in lower case ("charter township" as one)."""
    words = census_name.split(" ")
    if len(words) > 2 and words[-2:] == ["charter", "township"]:
        return " ".join(words[:-2]), "charter township"
    if len(words) > 1 and words[-1].islower() and words[-1].isalpha():
        return " ".join(words[:-1]), words[-1]
    return census_name, ""


def vintage(text: str) -> int | None:
    """The file's newest estimate year, from its header."""
    header = next(csv.reader(io.StringIO(text)), [])
    years = [int(h[len(census.ESTIMATE):]) for h in header
             if h.startswith(census.ESTIMATE) and h[len(census.ESTIMATE):].isdigit()]
    return max(years) if years else None


def municipalities(text: str, state: str, left_out: collections.Counter | None = None) -> list[dict]:
    """The state's municipalities from its estimates file, sorted by name; left_out, given, counts the rows left
    out by why ("status S", "reservation")."""
    year = vintage(text)
    found: dict[str, dict] = {}
    for census_name, row, years in census.towns(text):
        status = row.get("FUNCSTAT")
        if status not in KEEP or TRIBAL.search(census_name):
            if left_out is not None:
                left_out["reservation" if status in KEEP else f"status {status}"] += 1
            continue
        geoid = row["STATE"] + row["COUSUB"]
        name, kind = split_name(census_name)
        entry = found.setdefault(geoid, {"state": state.upper(), "name": name, "kind": kind, "geoid": geoid,
                                         "geo_type": "cousub", "population": 0, "population_vintage": year,
                                         "population_2020": 0})
        entry["population"] += years.get(year, 0) if year else 0
        entry["population_2020"] += int(row.get("ESTIMATESBASE2020") or 0)
    return sorted(found.values(), key=lambda r: (r["name"], r["geoid"]))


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
    left_out: collections.Counter = collections.Counter()
    rows = municipalities(text, code, left_out)
    if not rows:
        p.error("no municipalities found in the file")
    for kind in sorted({r["kind"] for r in rows} - KINDS):
        print(f"warning: a kind not known: {kind!r} "
              f"({', '.join(r['name'] for r in rows if r['kind'] == kind)[:200]})", file=sys.stderr)
    body = to_csv(rows)
    if a.out:
        a.out.write_text(body)
    else:
        sys.stdout.write(body)
    print(f"{len(rows)} municipalities in {code}; left out: "
          + (", ".join(f"{n} {why}" for why, n in sorted(left_out.items())) or "none"), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
