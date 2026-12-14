"""Read 311 requests from a city's CKAN open data portal ([ckan_311]).

A CKAN portal serves a resource's rows through its DataStore API,
https://<domain>/api/3/action/datastore_search, which takes the resource's id
and limit, offset, sort, fields, filters (each column to a value or a list of
values, matched exactly) and distinct. It has no comparisons: a range of dates
is found by sorting and stepping through offsets, not asked for.
datastore_search_sql, which has them, is often turned off or behind a browser
check, and isn't used. Nothing in a row says when the portal last changed it,
so the reader can't ask what changed since a time, as it does of Socrata
(pipeline/socrata.py): pipeline/fetch_ckan_311.py reads what's new, the
requests open now, and looks up by id the ones saved as open that no longer
are.

Boston's resource (254adca6-64ab-4c5c-9fc0-a6da622be185 on data.boston.gov,
"311 Service Requests - NEW SYSTEM") has, for each request, its case id, when
it was opened, its topic and service name, its status (Submit, In progress,
Closed, ...), when it was closed, how it came in, its address and map point,
and the city's ward, precinct, council district and neighborhood for it. Its
column names are the defaults of [ckan_311.fields]; another city's resource
names its own.

Only what the 311 pages use is kept: no address, map point, photos,
department or closure comments.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from pipeline.http import FetchError
from pipeline.socrata import when

# Each field of a request, and the resource column it's read from unless [ckan_311.fields] names another.
# A field set to "" isn't read: a resource without wards sets ward = "".
FIELDS = {
    "id": "case_id",
    "created": "open_date",
    "status": "case_status",
    # When a closed request was closed.
    "closed": "close_date",
    "category": "case_topic",
    "type": "",
    "origin": "report_source",
    "ward": "ward",
    # Kept with each request as the city records them; not read unless named.
    "precinct": "",
    "district": "",
    "neighborhood": "",
}
# Fields every resource must have.
REQUIRED = ("id", "created", "status", "closed", "category")
# Fields kept as the city records them, as text.
AREA_FIELDS = ("ward", "precinct", "district", "neighborhood")
# The statuses that close a request, unless [ckan_311] closed_statuses names others.
CLOSED_STATUSES = ("Closed",)
# A column name: CKAN takes any, but a sort or fields list is split on commas and spaces.
COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A resource's id.
RESOURCE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def fields(settings: dict) -> dict:
    """The resource's column for each field, with the town's names over the defaults; a field
    the resource doesn't have is left out."""
    return {k: v for k, v in {**FIELDS, **settings.get("fields", {})}.items() if v}


class Portal:
    """A resource on a CKAN portal, read with datastore_search."""

    def __init__(self, settings: dict, client):
        self.settings = settings
        self.client = client
        self.columns = fields(settings)
        self.requests = 0

    def url(self, params: dict) -> str:
        return f"https://{self.settings['domain']}/api/3/action/datastore_search?{urlencode(params)}"

    def search(self, **params) -> dict:
        """One datastore_search: its result (records, and total unless include_total is false)."""
        self.requests += 1
        query = {"resource_id": self.settings["resource"]}
        for key, value in params.items():
            query[key] = json.dumps(value, separators=(",", ":")) if key == "filters" else value
        body = self.client.get(self.url(query)).json()
        if not isinstance(body, dict) or not body.get("success"):
            error = body.get("error") if isinstance(body, dict) else None
            raise FetchError(f"{self.settings['domain']}: datastore_search failed: {error or 'no result'}")
        return body["result"]

    def rows(self, offset: int, limit: int, sort: str, filters: dict | None = None) -> tuple[list[dict], bool]:
        """A page of rows, with only the columns the reader keeps, and whether it's the last: shorter than the
        limit the portal used, which can be less than the one asked for (its rows_max)."""
        params = {"offset": offset, "limit": limit, "sort": sort, "fields": ",".join(dict.fromkeys(self.columns.values())),
                  "include_total": "false"}
        if filters:
            params["filters"] = filters
        result = self.search(**params)
        records = result["records"]
        used = min(limit, int(result.get("limit") or limit))
        return records, len(records) < used or not records

    def by_created(self) -> str:
        """The order rows are read in by when they were created: ties by id, so every page is the same each time."""
        return f"{self.columns['created']} asc, {self.columns['id']} asc"

    def created_at(self, offset: int) -> str | None:
        """When the row at an offset in by_created() order was created, or None past the end."""
        column = self.columns["created"]
        row = self.search(offset=offset, limit=1, sort=self.by_created(), fields=column, include_total="false")["records"]
        return str(row[0].get(column) or "") if row else None

    def start_of(self, start: str, slack: int) -> int:
        """An offset at or before the first row created at or after start (the portal's local time, as text),
        in by_created() order, at most slack rows before it, as datastore_search has no comparisons. Found a
        row at a time: back from the end in steps that double, as the rows wanted are mostly the newest
        (a daily run's take one), then by halving what's left. A row that's gone (the resource shrank as
        it was read) is past the end."""
        total = self.search(limit=0)["total"]
        high, step = total, slack
        low = max(total - step, 0)
        while low > 0 and (self.created_at(low) or start) >= start:
            high, step = low, step * 2
            low = max(total - step, 0)
        # Every row before low was created before start (or low is 0); every row from high on, at or after it.
        while high - low > slack:
            middle = (low + high) // 2
            if (self.created_at(middle) or start) >= start:
                high = middle
            else:
                low = middle
        return low

    def statuses(self) -> list[str]:
        """Every status a row has."""
        column = self.columns["status"]
        # Sorted by the column itself: a DISTINCT with CKAN's default sort (_id) can be refused.
        return [r[column] for r in self.search(distinct="true", fields=column, sort=f"{column} asc", limit=1000,
                                               include_total="false")["records"] if r.get(column)]


def text(value) -> str | None:
    """A column as text: a number as the city wrote it (ward 5, not 5.0)."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip() or None


def parse_row(row: dict, columns: dict, closed: set[str], tz: ZoneInfo) -> dict:
    """A resource row as a 311 request. A request is closed when its status is one of closed, and then
    its close date is when it was closed. An open request has no date of its last change."""
    status = (row.get(columns["status"]) or "").strip()
    is_closed = status in closed
    record = {
        "id": str(row[columns["id"]]),
        "category": text(row.get(columns["category"])) or "Uncategorized",
        "status": "closed" if is_closed else "open",
        "status_detail": status,
        "created_at": when(row.get(columns["created"]), tz),
        "updated_at": when(row.get(columns["closed"]), tz) if is_closed else None,
    }
    for field in ("type", "origin", *AREA_FIELDS):
        if field in columns:
            # As the city records it; a request with no ward isn't placed in a ward.
            record[field] = text(row.get(columns[field]))
    return record


def check(config: dict) -> None:
    """A town's [ckan_311] table, checked when its config is loaded."""
    settings = config.get("ckan_311")
    if settings is None:
        return
    where = f"[ckan_311] in config/{config['slug']}.toml"
    if other := [t for t in ("seeclickfix", "socrata_311") if t in config]:
        raise SystemExit(f"{where}: the town also has [{other[0]}]. Its 311 requests come from one source; keep one table.")
    missing = [key for key in ("domain", "dataset", "resource", "since", "publisher") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the portal's domain, the dataset's name, the id of the "
                         "resource that holds the requests, the first month to collect, and who publishes it.")
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", str(settings["domain"])):
        raise SystemExit(f'{where}: domain must be the portal\'s host name, like "data.boston.gov".')
    if not re.fullmatch(r"[a-z0-9_-]+", str(settings["dataset"])):
        raise SystemExit(f'{where}: dataset must be the dataset\'s name in its address, like "311-service-requests".')
    if not RESOURCE.fullmatch(str(settings["resource"])):
        raise SystemExit(f'{where}: resource must be the resource\'s id, like "254adca6-64ab-4c5c-9fc0-a6da622be185".')
    if not re.fullmatch(r"\d{4}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a month, like "2025-08".')
    unknown = set(settings.get("fields", {})) - set(FIELDS)
    if unknown:
        raise SystemExit(f"{where}: fields names {', '.join(sorted(unknown))}; it takes {', '.join(FIELDS)}.")
    columns = fields(settings)
    if missing := [f for f in REQUIRED if f not in columns]:
        raise SystemExit(f"{where}: fields can't leave out {', '.join(missing)}.")
    if bad := [c for c in columns.values() if not COLUMN.fullmatch(str(c))]:
        raise SystemExit(f"{where}: fields names columns the reader can't ask for: {', '.join(map(str, bad))}. "
                         "Use the resource's column names, like open_date.")
    if "ward" in columns:
        if config.get("town", {}).get("areas", "wards") != "wards":
            raise SystemExit(f"{where}: the resource's ward column is read as wards, and [town] areas says "
                             f"{config['town']['areas']}. Set fields.ward = \"\" to leave areas out.")
        if not (settings.get("wards_file") or config.get("officials", {}).get("wards_file")):
            raise SystemExit(f"{where} needs wards_file, or [officials] wards_file: the ward file in data/static/ whose "
                             "features give each ward's population_2020, for requests per 1,000 residents. A resource "
                             'without wards sets fields.ward = "".')
    if bool(settings.get("license")) != bool(settings.get("license_url")):
        raise SystemExit(f"{where}: license and license_url go together: the license's name and its address.")
    statuses = settings.get("closed_statuses", list(CLOSED_STATUSES))
    if not isinstance(statuses, list) or not statuses or not all(isinstance(s, str) and s for s in statuses):
        raise SystemExit(f'{where}: closed_statuses must be a list of the statuses that close a request, like ["Closed"].')
    pages = settings.get("max_pages_per_run")
    if pages is not None and (not isinstance(pages, int) or isinstance(pages, bool) or pages < 1):
        raise SystemExit(f"{where}: max_pages_per_run must be a whole number of pages, at least 1.")
