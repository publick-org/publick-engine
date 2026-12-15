"""The Census Bureau's population estimates for a state's cities and towns.

The Population Estimates Program publishes, each year, one CSV a state of every county subdivision's
estimate for each year since 2020 (a "vintage": the 2025 file has POPESTIMATE2020 to POPESTIMATE2025).
A state's extract command saves the rows for its towns into its figures (pipeline/states/<code>/extract.py),
from a file named on its command line or one fetched here; each state matches the Census names
("Rutland city", "Hale's location") to its own sources' names itself.
"""

from __future__ import annotations

import csv
import io
import sys
from collections.abc import Iterator
from datetime import datetime

from pipeline.http import FetchError, PoliteClient, vendor_client
from pipeline.states import USER_AGENT

PAGE = "https://www.census.gov/data/tables/time-series/demo/popest/2020s-total-cities-and-towns.html"
# A state's file, by vintage and the state's FIPS code (State.fips), written without a leading zero: Connecticut's,
# "09", is sub-est2025_9.csv (file_url()).
URL = "https://www2.census.gov/programs-surveys/popest/datasets/2020-{year}/cities/totals/sub-est{year}_{fips}.csv"
SOURCE = "U.S. Census Bureau, Population Estimates Program (city and town totals)"
# The vintages asked for, newest first, from last year's back: a year's file comes out the next spring, so
# this year's is never out yet.
VINTAGES = 3
# How each file starts, and the summary level of a town's row (a county subdivision's).
HEADER = "SUMLEV,"
TOWN = "061"
ESTIMATE = "POPESTIMATE"


def is_estimates(content: bytes | str) -> bool:
    """Whether a file is one of these: a downloaded file named on an extract command's line."""
    return content.startswith(HEADER.encode() if isinstance(content, bytes) else HEADER)


def decode(content: bytes) -> str:
    """A file's text: the Census writes its names in Latin-1 ("Doña Ana")."""
    return content.decode("latin-1")


def client() -> PoliteClient:
    return vendor_client("census", USER_AGENT, timeout=60.0)


def file_url(year: int, fips: str) -> str:
    """A state's file of a vintage: the Census names it by the FIPS code as a number ("09" -> "9")."""
    return URL.format(year=year, fips=int(fips))


def fetch(fips: str, now: datetime, http: PoliteClient | None = None) -> str:
    """The newest file for a state (census.gov allows scripts), of last year's vintage or the two before. One
    not out yet (404) is passed over; another error is raised."""
    http = http or client()
    for year in range(now.year - 1, now.year - 1 - VINTAGES, -1):
        try:
            response = http.get(file_url(year, fips))
        except FetchError as e:
            if e.status == 404:
                continue
            raise
        if is_estimates(response.content):
            print(f"Census estimates, vintage {year}", file=sys.stderr)
            return decode(response.content)
    raise SystemExit(f"No Census city and town estimates found for the last {VINTAGES} years.")


def towns(text: str) -> Iterator[tuple[str, dict, dict[int, int]]]:
    """Each town's row of a file: its Census name ("Manchester city"), the row, and {year: estimate}."""
    for row in csv.DictReader(io.StringIO(text)):
        if row["SUMLEV"] == TOWN:
            yield row["NAME"], row, estimates(row)


def estimates(row: dict) -> dict[int, int]:
    """{year: estimate} from a row's POPESTIMATE<year> columns, leaving out a blank one."""
    return {int(key[len(ESTIMATE):]): int(value) for key, value in row.items()
            if key.startswith(ESTIMATE) and key[len(ESTIMATE):].isdigit() and value}
