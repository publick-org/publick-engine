"""Which county subdivisions each Census place lies in: the table the coverage job (pipeline/coverage_job.py) places
a town by when its [housing] census_geo is a place's code (16000US) rather than its municipality's (06000US).

The Census Bureau's city and town estimates for a state (pipeline/census.py, the file pipeline/municipalities.py
reads) have a row for each part of an incorporated place within a county subdivision (summary level 071): the
Bureau's place-to-county-subdivision relationship, with the rest of a subdivision that no place covers given as
"Balance of ..." (place code 99990). Kept here, one row for each place and subdivision it has a part in:

- state, the state's two-letter code; place, the place's state and place FIPS codes (7 digits, as in 16000US);
  name, its Census name ("Bristol city");
- geoid, the subdivision's state and county subdivision FIPS codes, as pipeline/municipalities.py keys it (the
  parts of one in two counties are taken together);
- fills, 1 where the place is the whole of the subdivision (every part of the subdivision, in every county, is this
  place's: no other place and no balance), else 0;
- vintage, the estimates file's year.

Bristol city, Connecticut (0908420) fills Bristol town (0908490); Groton city (0934180) is one part of Groton town
(0934250), with Groton Long Point borough and the balance. A Massachusetts or Maine city's place code is its
subdivision's.

PLACES, place_subdivisions.csv beside this file, holds the states with a package here (pipeline/states), from the
estimates of vintage 2025. To write it again, or to add a state, fetching the newest files:

    python -m pipeline.place_subdivisions [ST ...] [--fips ST=CODE ...] [--estimates FILE ...] [--out FILE]

The states named (by default every state with a package here; --fips gives the code of one with none) replace
their rows in FILE (default PLACES), and the other states' rows are kept. --estimates reads downloaded files in
place of fetching, each a state's (its state named by --fips, or a packaged state's code).
"""

from __future__ import annotations

import argparse
import collections
import csv
import functools
import io
import sys
from datetime import datetime, timezone
from pathlib import Path

from pipeline import census, states
from pipeline.municipalities import vintage

PLACES = Path(__file__).with_name("place_subdivisions.csv")
PART = "071"
BALANCE = "99990"
FIELDS = ["state", "place", "name", "geoid", "fills", "vintage"]


def parts(text: str, state: str) -> list[dict]:
    """A state's rows of the table, from its estimates file, sorted by place and subdivision."""
    year = vintage(text)
    by_subdivision: dict[str, set[str]] = collections.defaultdict(set)
    names, found = {}, set()
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("SUMLEV") != PART:
            continue
        geoid = row["STATE"] + row["COUSUB"]
        by_subdivision[geoid].add(row["PLACE"])
        if row["PLACE"] != BALANCE:
            place = row["STATE"] + row["PLACE"]
            names.setdefault(place, row["NAME"])
            found.add((place, geoid))
    return [{"state": state.upper(), "place": place, "name": names[place], "geoid": geoid,
             "fills": int(by_subdivision[geoid] == {place[2:]}), "vintage": year or ""}
            for place, geoid in sorted(found)]


def to_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


@functools.cache
def load(path: Path = PLACES) -> dict[str, list[dict]]:
    """{place: its rows, each {state, place, name, geoid, fills (a bool), vintage}}; {} where there's no file."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    out: dict[str, list[dict]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        out.setdefault(row["place"], []).append({**row, "fills": row["fills"] == "1"})
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("states", nargs="*", help="two-letter codes (default: every state with a package here)")
    p.add_argument("--fips", action="append", default=[], metavar="ST=CODE",
                   help="a state's FIPS code, for a state with no package here (PA=42)")
    p.add_argument("--estimates", action="append", default=[], type=Path, metavar="FILE",
                   help="a downloaded estimates file, in place of fetching one; its state is the one whose FIPS "
                        "code it has")
    p.add_argument("--out", type=Path, default=PLACES)
    a = p.parse_args(argv)
    fips = {code: s.fips for code, s in states.packaged().items() if s.fips}
    for item in a.fips:
        code, _, number = item.partition("=")
        if not number.isdigit():
            p.error(f"--fips {item}: give ST=CODE")
        fips[code.upper()] = number.zfill(2)
    texts: dict[str, str] = {}
    by_fips = {number: code for code, number in fips.items()}
    for path in a.estimates:
        text = census.decode(path.read_bytes())
        if not census.is_estimates(text):
            p.error(f"{path}: not a Census estimates file")
        first = next(csv.DictReader(io.StringIO(text)), {})
        code = by_fips.get(first.get("STATE", ""))
        if not code:
            p.error(f"{path}: its state's FIPS code {first.get('STATE')!r} is none named: give it with --fips")
        texts[code] = text
    wanted = [s.upper() for s in a.states] or sorted(texts) or sorted(states.packaged())
    for code in wanted:
        if code in texts:
            continue
        if code not in fips:
            p.error(f"{code} has no package here: give its FIPS code with --fips {code}=CODE")
        texts[code] = census.fetch(fips[code], datetime.now(timezone.utc))
    kept = [r for rows in load.__wrapped__(a.out).values() for r in rows if r["state"] not in wanted]
    new = [r for code in wanted for r in parts(texts[code], code)]
    for code in wanted:
        if not any(r["state"] == code for r in new):
            print(f"warning: no place parts in {code}'s file", file=sys.stderr)
    rows = sorted(({**r, "fills": int(r["fills"])} for r in kept + new), key=lambda r: (r["place"], r["geoid"]))
    a.out.write_text(to_csv(rows))
    print(f"{len(new)} place parts in {', '.join(wanted)}; {len(rows)} in {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
