"""What the document archive holds for every municipality in a state, and what it can't hold and why: the coverage
file's schema, and the public view cut from it.

The coverage state is kept per state (format `publick-coverage-internal`). Each municipality is keyed by its Census
code (`geoid`: the state's FIPS code and the county subdivision's, 7 digits, with `geo_type` "cousub"; a state whose
municipalities are Census places would use "place"), with its Census name, kind and population. Under it, each
*source* is one kind of document (agendas or minutes), for one group of boards (`town`, `school`, or a state's
portal), at one place (the vendor gate's name for where it's read: a vendor's, or the site's host):

    source_id = "<scope>/<kind>/<place>"        e.g. "school/minutes/boardbook", "town/agendas/www.example.gov"

A source carries what was observed of it (each check's result, kept OBSERVATION_DAYS), its status, and, once the
archive holds its documents, its holdings (first and last document, counts by kind, how many are scans, when it
last grew).

The public file (format `publick-coverage`, coverage/<st>.json) is cut from that by public_view(), which builds
each record from PUBLIC_SCHEMA: a field reaches the public file only when the schema names it, so a field added to
the state later stays out until it's added there. Then validate_public() walks the result against the same
schema (no other key, every value its type, every enum one of its values) and raises on any difference. A writer
uploads only what validate_public() passed. json_schema() gives the same schema as a JSON Schema document, for
anyone reading the file (coverage_public.schema.json beside this module, checked by the tests to match).

Two rules hold at the public boundary, whatever the state's own status says:

- A block is public only once two checks at least CONFIRM_DAYS apart agree on it: the same reason, at the same
  host, with no check between them that read the source (confirm()). Until then, and for a reason that is never
  public (REASONS), the source is "not_in_archive".
- "Not posted online" likewise: two checks CONFIRM_DAYS apart that each read the source's listing (or a homepage
  with none) and found nothing dated (confirm_none()).

A reason's code is all the public file says of it; its wording is the page's.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

INTERNAL_FORMAT, PUBLIC_FORMAT, DETAIL_FORMAT, VERSION = (
    "publick-coverage-internal", "publick-coverage", "publick-coverage-town", 1)

# Two checks agreeing on a block, or on nothing posted, at least this many days apart.
CONFIRM_DAYS = 7
# A source's observations kept, and read by confirm(), back this many days.
OBSERVATION_DAYS = 180
# A source whose first held document is more than this many days after the oldest it lists (from the archive's
# since on) is flagged (gap()).
GAP_DAYS = 90

SCOPES = ("town", "school", "state-portal")
KINDS = ("agendas", "minutes")
GEO_TYPES = ("cousub", "place")

# What the state knows of a source.
STATUSES = (
    "held",                 # switched on, with documents in the archive
    "opening",              # read, its first documents being checked
    "blocked",              # a refusal, confirmed
    "blocked_unconfirmed",  # a refusal, not yet confirmed
    "not_online",           # nothing posted, confirmed
    "not_found",            # nothing found, not yet confirmed
    "no_reader",            # documents found, on a platform the engine doesn't read
    "needs_config",         # a reader exists, its settings not generated
    "unverified",           # the site didn't answer, or the check failed
    "switched_off",         # turned off
)
PUBLIC_STATUSES = ("held", "held_scanned", "blocked", "not_online", "not_in_archive")

# What an observation found.
RESULTS = ("readable", "refused", "none", "error")


@dataclass(frozen=True)
class Reason:
    public: bool


# Why a source can't be held. Public ones are shown once confirmed; the rest stay in the state.
REASONS = {
    "browser_check": Reason(public=True),      # a browser check (pipeline/http.py BROWSER_CHECK)
    "network_block": Reason(public=True),      # a block page or refusal (pipeline/http.py NETWORK_BLOCK)
    "robots_disallow": Reason(public=True),    # robots.txt disallows the engine's own product token
    "sign_in_required": Reason(public=True),   # a sign-in page in place of the file (document_archive not_public())
    "rate_limited": Reason(public=True),       # the host asked the reader to wait, on two checks
    "unsupported_format": Reason(public=False),
    "link_dead": Reason(public=False),
    "site_unreachable": Reason(public=False),
}


# The public schema. A dict is an object with exactly those keys; a tuple of strings is an enum; Opt() may be null;
# List() is an array of one shape.
@dataclass(frozen=True)
class Opt:
    of: object


@dataclass(frozen=True)
class List:
    of: object


DATE = "date"   # an ISO date, YYYY-MM-DD

PUBLIC_SOURCE = {
    "id": str,                       # public_id(): stable, and says nothing of the place
    "scope": SCOPES,
    "kind": KINDS,
    "platform": Opt(str),            # a held, blocked or not-online source's only, as is last_checked
    "status": PUBLIC_STATUSES,
    "vendor": Opt(str),              # a blocked source's only
    "reason": Opt(tuple(code for code, r in REASONS.items() if r.public)),
    "blocked_since": Opt(DATE),
    "last_checked": Opt(DATE),
    "first_document": Opt(DATE),     # a held source's only, as are the four below
    "last_document": Opt(DATE),
    "documents": Opt({"agenda": int, "minutes": int}),
    "scanned": Opt(int),
    "last_grew": Opt(DATE),
}
PUBLIC_TOWN = {
    "geoid": str,
    "geo_type": GEO_TYPES,
    "name": str,
    "kind": str,                     # the Census name's kind: city, town, plantation, village, borough...
    "population": int,
    "status": PUBLIC_STATUSES,
    "site": Opt(str),
    "archive": Opt(str),
    "slug": Opt(str),                # a held town with no site's name in the meetings server (pipeline/archive_only.py)
    "sources": List(PUBLIC_SOURCE),
}
PUBLIC_SCHEMA = {
    "format": (PUBLIC_FORMAT,),
    "version": int,
    "state": str,
    "generated": DATE,
    "counts": {"municipalities": int, "population": int, "population_held": int,
               **{status: int for status in PUBLIC_STATUSES}},
    "towns": List(PUBLIC_TOWN),
}
# A town's boards, loaded when its card is opened: coverage/<st>/<geoid>.json.
DETAIL_SCHEMA = {
    "format": (DETAIL_FORMAT,),
    "version": int,
    "geoid": str,
    "boards": List({"name": str, "scope": SCOPES, "agendas": int, "minutes": int,
                    "first": Opt(DATE), "last": Opt(DATE)}),
}
SCHEMA_FILE = Path(__file__).with_name("coverage_public.schema.json")


class PublicSchemaError(ValueError):
    pass


def _day(value) -> date | None:
    if not value:
        return None
    return date.fromisoformat(str(value)[:10])


def _recent(observations: list[dict], today: date) -> list[dict]:
    """The observations of the last OBSERVATION_DAYS, newest first; an "error" (the site didn't answer) says
    nothing either way and is left out."""
    since = today - timedelta(days=OBSERVATION_DAYS)
    kept = [o for o in observations or [] if o.get("result") in RESULTS and o.get("result") != "error"
            and (_day(o.get("at")) or date.min) >= since and _day(o.get("at")) <= today]
    return sorted(kept, key=lambda o: str(o["at"]), reverse=True)


def _agreeing(observations: list[dict], today: date, result: str, key) -> dict | None:
    """The newest run of `result` observations since the last readable one, if its newest and another at least
    CONFIRM_DAYS older agree (key), with none between them that disagrees: {since, confirmed_at, last_checked,
    newest}."""
    recent = _recent(observations, today)
    if not recent or recent[0]["result"] != result:
        return None
    newest = recent[0]
    streak = []
    for o in recent:
        if o["result"] != result or key(o) != key(newest):
            break
        streak.append(o)
    oldest = streak[-1]
    first = _day(oldest["at"])
    if (_day(newest["at"]) - first).days < CONFIRM_DAYS:
        return None
    later = [o for o in reversed(streak) if (_day(o["at"]) - first).days >= CONFIRM_DAYS]
    return {"since": first.isoformat(), "confirmed_at": _day(later[0]["at"]).isoformat(),
            "last_checked": _day(newest["at"]).isoformat(), "newest": newest}


def confirm(observations: list[dict], today: date) -> dict | None:
    """A block confirmed by two checks at least CONFIRM_DAYS apart: the same code at the same host, with no
    readable check, or another refusal, since the older one. {code, host, since, confirmed_at, last_checked}, or
    None."""
    found = _agreeing(observations, today, "refused", lambda o: (o.get("code"), o.get("host")))
    if not found or found["newest"].get("code") not in REASONS:
        return None
    return {"code": found["newest"]["code"], "host": found["newest"].get("host"),
            **{k: found[k] for k in ("since", "confirmed_at", "last_checked")}}


def confirm_none(observations: list[dict], today: date) -> dict | None:
    """Nothing posted, confirmed: two checks at least CONFIRM_DAYS apart that each read the source's listing (or
    a homepage with none, listing_read) and found nothing dated. {since, confirmed_at, last_checked}, or None."""
    read = [o for o in observations or [] if o.get("result") != "none" or o.get("listing_read")]
    found = _agreeing(read, today, "none", lambda o: None)
    return found and {k: found[k] for k in ("since", "confirmed_at", "last_checked")}


def last_checked(observations: list[dict], today: date) -> str | None:
    recent = _recent(observations, today)
    return _day(recent[0]["at"]).isoformat() if recent else None


def mostly_scanned(holdings: dict | None) -> bool:
    """More than half the documents are scans (read by OCR or a language model)."""
    holdings = holdings or {}
    return 2 * (holdings.get("scanned") or 0) > (holdings.get("total") or 0) > 0


def public_status(source: dict, today: date) -> str:
    """A source's status as the public file gives it. A source whose block waits on a held night (pending) isn't
    shown blocked, whatever its checks say, until the hold is released."""
    status = source.get("status")
    if status == "held" and (source.get("holdings") or {}).get("total"):
        return "held_scanned" if mostly_scanned(source["holdings"]) else "held"
    if status in ("blocked", "blocked_unconfirmed") and (source.get("pending") or {}).get("transition") != "blocked":
        block = confirm(source.get("observations"), today)
        if block and REASONS[block["code"]].public:
            return "blocked"
    if status in ("not_online", "not_found") and confirm_none(source.get("observations"), today):
        return "not_online"
    return "not_in_archive"


def town_status(sources: list[dict], public: list[str]) -> str:
    """A town's colour, from its sources' public statuses (public, in the same order): held but scanned where it
    holds documents and more than half of all of them are scans; held where it holds any; blocked where a source
    is; not online where every source is; else not in the archive."""
    held = [s for s, p in zip(sources, public, strict=True) if p in ("held", "held_scanned")]
    if held:
        total = sum((s.get("holdings") or {}).get("total") or 0 for s in held)
        scanned = sum((s.get("holdings") or {}).get("scanned") or 0 for s in held)
        return "held_scanned" if 2 * scanned > total else "held"
    if "blocked" in public:
        return "blocked"
    if public and all(p == "not_online" for p in public):
        return "not_online"
    return "not_in_archive"


def gap(source: dict, since: str | None) -> dict | None:
    """Whether the archive holds a source's documents only from well after the oldest the source lists: its first
    held document more than GAP_DAYS after the oldest listed one, counted from the archive's since. {listed_from,
    held_from, days, before_since}, or None. listed_from is the history pass's oldest document, else the oldest
    link the archive's listing pass found (listed_from in the source)."""
    held_from = _day((source.get("holdings") or {}).get("first_document"))
    listed = _day((source.get("history") or {}).get("oldest_document") or source.get("listed_from"))
    if not held_from or not listed:
        return None
    start = max(listed, _day(since)) if since else listed
    days = (held_from - start).days
    if days <= GAP_DAYS:
        return None
    return {"listed_from": listed.isoformat(), "held_from": held_from.isoformat(), "days": days,
            "before_since": max(0, (start - listed).days)}


def public_id(source_id: str) -> str:
    """A source's id in the public file: stable from night to night, and naming no platform or host, which a
    source not held or blocked doesn't show."""
    return hashlib.sha256(source_id.encode()).hexdigest()[:12]


def _source_candidate(source_id: str, source: dict, today: date) -> dict:
    """A source's public values, before the schema picks them. Where it's held, blocked or not online, its
    platform and when it was last checked; else only its scope, kind and status."""
    status = public_status(source, today)
    out = {"id": public_id(source_id), "scope": source.get("scope"), "kind": source.get("kind"), "status": status}
    if status != "not_in_archive":
        out.update(platform=source.get("platform"), last_checked=last_checked(source.get("observations"), today))
    if status == "blocked":
        block = confirm(source.get("observations"), today)
        out.update(reason=block["code"], blocked_since=block["since"], vendor=source.get("vendor"))
    if status in ("held", "held_scanned"):
        holdings = source["holdings"]
        by_kind = holdings.get("by_kind") or {}
        out.update(first_document=_iso(holdings.get("first_document")), last_document=_iso(holdings.get("last_document")),
                   documents={"agenda": by_kind.get("agenda", 0), "minutes": by_kind.get("minutes", 0)},
                   scanned=holdings.get("scanned", 0), last_grew=_iso(holdings.get("last_grew")))
    return out


def _iso(value) -> str | None:
    day = _day(value)
    return day.isoformat() if day else None


def _pick(spec, value, path="$"):
    """value cut to spec: only the keys spec names are copied, at every level."""
    if isinstance(spec, Opt):
        return None if value is None else _pick(spec.of, value, path)
    if isinstance(spec, List):
        return [_pick(spec.of, v, f"{path}[{i}]") for i, v in enumerate(value or [])]
    if isinstance(spec, dict):
        value = value or {}
        return {k: _pick(s, value.get(k), f"{path}.{k}") for k, s in spec.items()}
    return value


def public_view(state: dict, today: date, rejected: list | None = None) -> dict:
    """The public coverage file of one state's coverage state, cut to PUBLIC_SCHEMA and validated. A town whose
    record doesn't fit the schema raises PublicSchemaError, or, given a list as rejected, is left out of the file
    (and its counts) and put there as (geoid, error), so one bad record doesn't hold back the state's others."""
    towns, counts = [], {"municipalities": 0, "population": 0, "population_held": 0,
                         **{s: 0 for s in PUBLIC_STATUSES}}
    for geoid, town in sorted((state.get("towns") or {}).items()):
        try:
            record = _public_town(geoid, town, today)
        except PublicSchemaError as e:
            if rejected is None:
                raise
            rejected.append((geoid, str(e)))
            continue
        towns.append(record)
        counts["municipalities"] += 1
        counts["population"] += record["population"]
        counts[record["status"]] += 1
        counts["population_held"] += record["population"] if record["status"] in ("held", "held_scanned") else 0
    doc = {"format": PUBLIC_FORMAT, "version": VERSION, "state": (state.get("state") or "").upper(),
           "generated": today.isoformat(), "counts": counts, "towns": towns}
    doc = _pick(PUBLIC_SCHEMA, doc)
    validate_public(doc)
    return doc


def _public_town(geoid: str, town: dict, today: date) -> dict:
    """One town's public record, cut to PUBLIC_TOWN and validated."""
    try:
        switched_off = town.get("switch") == "off"
        items = sorted((town.get("sources") or {}).items())
        sources = [_source_candidate(sid, {**s, "status": "switched_off"} if switched_off else s, today)
                   for sid, s in items]
        public = [s["status"] for s in sources]
        status = town_status([s for _, s in items], public)
        held = status in ("held", "held_scanned")
        record = _pick(PUBLIC_TOWN, {
            "geoid": geoid, "geo_type": town.get("geo_type") or "cousub", "name": town.get("name"),
            "kind": town.get("kind") or "", "population": town.get("population") or 0, "status": status,
            "site": town.get("site"), "archive": town.get("archive") if held else None,
            "slug": town.get("slug") if held and town.get("archive") and not town.get("site") else None,
            "sources": sources})
    except (AttributeError, TypeError, ValueError, KeyError) as e:
        raise PublicSchemaError(f"$.towns[{geoid}]: {type(e).__name__}: {e}") from e
    validate(PUBLIC_TOWN, record, f"$.towns[{geoid}]")
    return record


def detail_view(geoid: str, boards: list[dict]) -> dict:
    """A town's boards, as its card loads them, cut to DETAIL_SCHEMA and validated."""
    boards = [{**b, "first": _iso(b.get("first")), "last": _iso(b.get("last"))} for b in boards or []]
    doc = _pick(DETAIL_SCHEMA, {"format": DETAIL_FORMAT, "version": VERSION, "geoid": geoid,
                                "boards": sorted(boards, key=lambda b: (b.get("scope") or "", b.get("name") or ""))})
    validate(DETAIL_SCHEMA, doc)
    return doc


def _check(spec, value, path: str) -> None:
    if isinstance(spec, Opt):
        if value is not None:
            _check(spec.of, value, path)
        return
    if isinstance(spec, List):
        if not isinstance(value, list):
            raise PublicSchemaError(f"{path}: not a list")
        for i, v in enumerate(value):
            _check(spec.of, v, f"{path}[{i}]")
        return
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            raise PublicSchemaError(f"{path}: not an object")
        if extra := set(value) - set(spec):
            raise PublicSchemaError(f"{path}: fields not in the public schema: {sorted(extra)}")
        if missing := set(spec) - set(value):
            raise PublicSchemaError(f"{path}: missing {sorted(missing)}")
        for k, s in spec.items():
            _check(s, value[k], f"{path}.{k}")
        return
    if isinstance(spec, tuple):
        if value not in spec:
            raise PublicSchemaError(f"{path}: {value!r} isn't one of {spec}")
        return
    if spec == DATE:
        if not isinstance(value, str) or len(value) != 10 or _day(value).isoformat() != value:
            raise PublicSchemaError(f"{path}: {value!r} isn't a date")
        return
    if spec is int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise PublicSchemaError(f"{path}: {value!r} isn't an integer")
        return
    if not isinstance(value, spec):
        raise PublicSchemaError(f"{path}: {value!r} isn't a {spec.__name__}")


def validate(spec, doc, path: str = "$") -> None:
    try:
        _check(spec, doc, path)
    except PublicSchemaError:
        raise
    except (AttributeError, TypeError, ValueError) as e:
        raise PublicSchemaError(str(e)) from e


def validate_public(doc: dict) -> None:
    """Raises PublicSchemaError unless doc is exactly PUBLIC_SCHEMA's shape."""
    validate(PUBLIC_SCHEMA, doc)


CSV_FIELDS = ["state", "geoid", "name", "kind", "population", "town_status", "source", "scope", "document_kind",
              "platform", "status", "vendor", "reason", "blocked_since", "last_checked", "first_document",
              "last_document", "agendas", "minutes", "scanned", "last_grew"]


def public_csv(doc: dict) -> str:
    """The public file as a CSV, a row a source (a town with none, a row of its own): cut from the validated
    public file, never from the state."""
    validate_public(doc)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for town in doc["towns"]:
        base = {"state": doc["state"], "geoid": town["geoid"], "name": town["name"], "kind": town["kind"],
                "population": town["population"], "town_status": town["status"]}
        for s in town["sources"] or [{}]:
            documents = s.get("documents") or {}
            writer.writerow({**base, "source": s.get("id"), "scope": s.get("scope"), "document_kind": s.get("kind"),
                             "platform": s.get("platform"), "status": s.get("status"), "vendor": s.get("vendor"),
                             "reason": s.get("reason"), "blocked_since": s.get("blocked_since"),
                             "last_checked": s.get("last_checked"), "first_document": s.get("first_document"),
                             "last_document": s.get("last_document"), "agendas": documents.get("agenda"),
                             "minutes": documents.get("minutes"), "scanned": s.get("scanned"),
                             "last_grew": s.get("last_grew")})
    return out.getvalue()


def _json_schema(spec) -> dict:
    if isinstance(spec, Opt):
        inner = _json_schema(spec.of)
        return {"anyOf": [inner, {"type": "null"}]}
    if isinstance(spec, List):
        return {"type": "array", "items": _json_schema(spec.of)}
    if isinstance(spec, dict):
        return {"type": "object", "additionalProperties": False, "required": list(spec),
                "properties": {k: _json_schema(s) for k, s in spec.items()}}
    if isinstance(spec, tuple):
        return {"enum": list(spec)}
    if spec == DATE:
        return {"type": "string", "format": "date"}
    return {"type": {int: "integer", str: "string"}[spec]}


def json_schema() -> dict:
    """PUBLIC_SCHEMA as a JSON Schema document (coverage_public.schema.json)."""
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "publick-coverage",
            **_json_schema(PUBLIC_SCHEMA)}


if __name__ == "__main__":
    # python -m pipeline.archive_coverage schema: writes coverage_public.schema.json from PUBLIC_SCHEMA.
    import sys
    if sys.argv[1:] == ["schema"]:
        SCHEMA_FILE.write_text(json.dumps(json_schema(), indent=2) + "\n")
    else:
        sys.exit("usage: python -m pipeline.archive_coverage schema")
