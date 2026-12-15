"""The coverage file's public view (pipeline/archive_coverage.py): only the schema's fields reach it, a block or
"not posted online" only once two checks a week apart agree, and the town's colour from its sources."""

import copy
import json
import random
from datetime import date, timedelta

import pytest

from pipeline import archive_coverage as ac

TODAY = date(2026, 12, 20)


def day(n):
    """n days before TODAY."""
    return (TODAY - timedelta(days=n)).isoformat()


def refused(n, code="browser_check", host="example.civicclerk.com"):
    return {"at": day(n), "check": "recheck", "result": "refused", "code": code, "host": host}


def readable(n, host="example.civicclerk.com"):
    return {"at": day(n), "check": "recheck", "result": "readable", "host": host, "docs_found": 12}


def none(n, listing_read=True):
    return {"at": day(n), "check": "recheck", "result": "none", "listing_read": listing_read}


def source(status, **extra):
    return {"scope": "town", "kind": "minutes", "place": "civicclerk:example", "platform": "CivicClerk",
            "vendor": "civicclerk", "listing_url": "https://example.portal.civicclerk.com/", "status": status,
            "reader_exists": True, "reader": "civicclerk", "observations": [], **extra}


def holdings(total, scanned=0, first="2025-01-07", last="2026-12-01"):
    return {"first_document": first, "last_document": last, "by_kind": {"agenda": total // 2, "minutes": total - total // 2},
            "scanned": scanned, "total": total, "last_grew": "2026-12-18T03:12:00-05:00"}


def state(towns):
    return {"format": ac.INTERNAL_FORMAT, "version": 1, "state": "ma", "towns": towns}


def town(sources, population=1000, **extra):
    return {"geo_type": "cousub", "name": "Example", "kind": "town", "population": population,
            "website": "https://example.gov", "sources": sources, **extra}


# Every field the state may carry, internal ones included.
FULL_SOURCE = source(
    "held", holdings=holdings(40, 5), observations=[readable(3)], reason=None, blocked_host=None,
    blocked_since=None, last_checked=day(3), confirmed_at=None,
    recheck={"cadence": "monthly", "next_at": day(-20), "last_at": day(3)},
    verified={"at": day(30), "passed": True, "failed": []},
    history={"oldest_document": "2019-01-01", "docs_per_year": 80}, listed_from="2019-01-01",
    gap={"listed_from": "2019-01-01", "held_from": "2025-01-07", "days": 400, "before_since": 2000},
    opened_at=day(30), stopped_growing_since=None, pending={"id": "ma-2026-12-01", "transition": "opened"},
    note={"text": "internal", "at": day(10)})
FULL_TOWN = town({"town/minutes/civicclerk:example": FULL_SOURCE}, site="https://example.publick.org",
                 archive="https://documents.example/example/archive/", website_source="state list",
                 website_confirmed=True, site_town="example-ma", switch=None, switch_ref=None,
                 population_vintage=2025)


def key_paths(value, path=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield f"{path}.{k}"
            yield from key_paths(v, f"{path}.{k}")
    elif isinstance(value, list):
        for v in value:
            yield from key_paths(v, f"{path}[]")


def schema_paths(spec, path=""):
    if isinstance(spec, (ac.Opt, ac.List)):
        yield from schema_paths(spec.of, path + ("[]" if isinstance(spec, ac.List) else ""))
    elif isinstance(spec, dict):
        for k, s in spec.items():
            yield f"{path}.{k}"
            yield from schema_paths(s, f"{path}.{k}")


ID_MAPS = ("towns", "sources")   # keyed by id: each value a record, planted inside, not beside


def plant(value, rng, sentinels, parent=None):
    """value with an extra key at every level, each holding a sentinel of its own."""
    if isinstance(value, dict) and parent in ID_MAPS:
        return {k: plant(v, rng, sentinels) for k, v in value.items()}
    if isinstance(value, dict):
        out = {k: plant(v, rng, sentinels, k) for k, v in value.items()}
        for _ in range(3):
            name = f"extra_{rng.randrange(10**9)}"
            sentinels.append(f"SENTINEL-{name}")
            out[name] = sentinels[-1]
        name = f"nested_{rng.randrange(10**9)}"
        sentinels.append(f"SENTINEL-{name}")
        out[name] = {"inner": sentinels[-1], "list": [sentinels[-1]]}
        return out
    if isinstance(value, list):
        return [plant(v, rng, sentinels) for v in value]
    return value


@pytest.mark.parametrize("seed", range(20))
def test_no_field_off_the_schema_reaches_the_public_files(seed):
    rng = random.Random(seed)
    sentinels = []
    internal = plant(state({"2507000": copy.deepcopy(FULL_TOWN),
                            "2508000": town({"town/agendas/www.other.gov": source(
                                "blocked", observations=[refused(1), refused(9)], platform="Own website",
                                vendor=None)})}), rng, sentinels)
    doc = ac.public_view(internal, TODAY)
    allowed = set(schema_paths(ac.PUBLIC_SCHEMA))
    assert set(key_paths(doc)) <= allowed
    text = json.dumps(doc) + ac.public_csv(doc)
    detail = ac.detail_view("2507000", plant([{"name": "City Council", "scope": "town", "agendas": 3, "minutes": 2,
                                                "first": "2025-01-07", "last": "2026-12-01"}], rng, sentinels))
    text += json.dumps(detail)
    assert not [s for s in sentinels if s in text]


def test_a_field_not_on_the_schema_is_refused():
    doc = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN)}), TODAY)
    doc["towns"][0]["sources"][0]["reader"] = "civicclerk"
    with pytest.raises(ac.PublicSchemaError, match="reader"):
        ac.validate_public(doc)
    doc = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN)}), TODAY)
    doc["towns"][0]["sources"][0]["status"] = "no_reader"
    with pytest.raises(ac.PublicSchemaError, match="no_reader"):
        ac.validate_public(doc)


INTERNAL_ONLY_KEYS = {"reader", "reader_exists", "observations", "recheck", "verified", "gap", "note",
                      "pending", "history", "listed_from", "switch", "website_source", "site_town"}
INTERNAL_ONLY_VALUES = {"no_reader", "needs_config", "opening", "blocked_unconfirmed", "not_found", "unverified",
                        "switched_off", "unsupported_format", "link_dead", "site_unreachable"}


@pytest.mark.parametrize("status", ac.STATUSES)
def test_every_internal_status_maps_to_a_public_one(status):
    observations = [refused(1), refused(9)] if "blocked" in status else [none(1), none(9)] if status == "not_online" else []
    doc = ac.public_view(state({"2507000": town({"town/minutes/x": source(
        status, holdings=holdings(10), observations=observations)})}), TODAY)
    src = doc["towns"][0]["sources"][0]
    assert src["status"] in ac.PUBLIC_STATUSES
    enum_values = {v for t in doc["towns"] for v in [t["status"], t["kind"], t["geo_type"]]}
    enum_values |= {s[k] for t in doc["towns"] for s in t["sources"] for k in ("status", "reason", "vendor", "kind", "scope")}
    assert not enum_values & INTERNAL_ONLY_VALUES
    assert not {p.rsplit(".", 1)[-1] for p in key_paths(doc)} & INTERNAL_ONLY_KEYS


@pytest.mark.parametrize("status", ["opening", "no_reader", "needs_config", "not_found", "unverified", "switched_off",
                                    "blocked_unconfirmed"])
def test_statuses_that_say_nothing_publicly(status):
    doc = ac.public_view(state({"2507000": town({"town/minutes/x": source(status, holdings=holdings(10))})}), TODAY)
    src = doc["towns"][0]["sources"][0]
    assert src["status"] == "not_in_archive"
    assert src["vendor"] is src["reason"] is src["documents"] is src["first_document"] is None
    # Nothing that names a platform: a platform never held anywhere would say the engine doesn't read it.
    assert src["platform"] is src["last_checked"] is None
    assert "civicclerk" not in json.dumps(doc).lower() and "civicclerk" not in ac.public_csv(doc).lower()


def test_an_unconfirmed_status_with_confirming_checks_of_another_kind_stays_quiet():
    doc = ac.public_view(state({"2507000": town({"town/minutes/x": source(
        "unverified", observations=[refused(1), refused(9)])})}), TODAY)
    assert doc["towns"][0]["sources"][0]["status"] == "not_in_archive"


def test_a_held_source_names_no_vendor():
    src = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN)}), TODAY)["towns"][0]["sources"][0]
    assert (src["status"], src["vendor"], src["platform"]) == ("held", None, "CivicClerk")


def test_the_public_id_is_stable_and_names_no_place():
    a = ac.public_id("town/minutes/civicclerk:example")
    assert a == ac.public_id("town/minutes/civicclerk:example") != ac.public_id("town/agendas/civicclerk:example")
    assert "civicclerk" not in a and len(a) == 12


# The two-checks rule.

def blocked_source(observations, code_status="blocked"):
    return ac.public_view(state({"2507000": town({"town/minutes/x": source(code_status, observations=observations)})}),
                          TODAY)["towns"][0]


def test_one_refusal_is_not_public():
    t = blocked_source([refused(1)])
    assert t["status"] == "not_in_archive" and t["sources"][0]["reason"] is None


def test_two_refusals_six_days_apart_are_not_public():
    assert blocked_source([refused(1), refused(7)])["sources"][0]["status"] == "not_in_archive"


def test_two_refusals_a_week_apart_are_public():
    t = blocked_source([refused(1), refused(8), refused(30, code="network_block")])
    src = t["sources"][0]
    assert (t["status"], src["status"], src["reason"], src["vendor"]) == ("blocked", "blocked", "browser_check", "civicclerk")
    assert src["blocked_since"] == day(8) and src["last_checked"] == day(1)


def test_an_unconfirmed_status_confirmed_by_its_observations_is_public():
    assert blocked_source([refused(1), refused(8)], "blocked_unconfirmed")["status"] == "blocked"


def test_two_refusals_that_disagree_are_not_public():
    assert blocked_source([refused(1), refused(9, code="network_block")])["status"] == "not_in_archive"
    assert blocked_source([refused(1), refused(9, host="other.example")])["status"] == "not_in_archive"


def test_a_readable_check_between_two_refusals_resets_them():
    assert blocked_source([refused(1), readable(5), refused(9)])["status"] == "not_in_archive"


def test_a_readable_check_after_a_confirmed_block_ends_it():
    assert blocked_source([readable(0), refused(1), refused(9)])["status"] == "not_in_archive"


def test_a_check_that_errored_says_nothing_either_way():
    error = {"at": day(4), "check": "recheck", "result": "error", "host": "example.civicclerk.com"}
    assert blocked_source([refused(1), error, refused(9)])["status"] == "blocked"


def test_observations_older_than_the_window_are_not_read():
    n = ac.OBSERVATION_DAYS
    assert blocked_source([refused(n - 3), refused(n + 5)])["status"] == "not_in_archive"


def test_a_reason_never_public_stays_out():
    t = blocked_source([refused(1, code="link_dead"), refused(9, code="link_dead")])
    assert t["status"] == "not_in_archive" and t["sources"][0]["reason"] is None


def test_confirm_gives_since_and_confirmed_at():
    block = ac.confirm([refused(1), refused(4), refused(12), refused(20)], TODAY)
    assert block == {"code": "browser_check", "host": "example.civicclerk.com", "since": day(20),
                     "confirmed_at": day(12), "last_checked": day(1)}


# Not posted online.

def test_not_online_needs_two_checks_that_read_the_listing():
    def status(observations):
        return blocked_source(observations, "not_online")["status"]
    assert status([none(1), none(9)]) == "not_online"
    assert status([none(1)]) == "not_in_archive"
    assert status([none(1), none(9, listing_read=False)]) == "not_in_archive"
    assert status([none(1), readable(5), none(9)]) == "not_in_archive"
    # Not yet marked not online by the state, but its two checks agree.
    assert blocked_source([none(1), none(9)], "not_found")["status"] == "not_online"


def test_a_town_is_not_online_only_when_every_source_is():
    def doc(sources):
        return ac.public_view(state({"2507000": town(sources)}), TODAY)["towns"][0]["status"]
    confirmed = source("not_online", observations=[none(1), none(9)])
    assert doc({"town/agendas/x": confirmed, "town/minutes/x": confirmed}) == "not_online"
    assert doc({"town/agendas/x": confirmed, "town/minutes/x": source("not_found")}) == "not_in_archive"
    assert doc({"town/agendas/x": confirmed,
                "town/minutes/x": source("blocked", observations=[refused(1), refused(9)])}) == "blocked"
    assert doc({}) == "not_in_archive"


# Held, and held but scanned.

def test_held_but_scanned_when_more_than_half_the_towns_documents_are_scans():
    def colour(*sources):
        return ac.public_view(state({"2507000": town({f"town/minutes/{i}": s for i, s in enumerate(sources)})}),
                              TODAY)["towns"][0]
    t = colour(source("held", holdings=holdings(10, scanned=6)))
    assert (t["status"], t["sources"][0]["status"]) == ("held_scanned", "held_scanned")
    assert colour(source("held", holdings=holdings(10, scanned=5)))["status"] == "held"
    # One source mostly scans, the town's documents as a whole not.
    t = colour(source("held", holdings=holdings(10, scanned=9)), source("held", holdings=holdings(40, scanned=0)))
    assert t["status"] == "held"
    assert [s["status"] for s in t["sources"]] == ["held_scanned", "held"]
    # A held source beats a blocked one.
    assert colour(source("held", holdings=holdings(10)), source("blocked", observations=[refused(1), refused(9)]))["status"] == "held"


def test_held_with_nothing_held_yet_is_not_in_the_archive():
    t = ac.public_view(state({"2507000": town({"town/minutes/x": source("held", holdings=holdings(0))})}), TODAY)
    assert t["towns"][0]["status"] == "not_in_archive" and t["towns"][0]["archive"] is None


def test_held_sources_carry_their_holdings():
    src = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN)}), TODAY)["towns"][0]["sources"][0]
    assert src["documents"] == {"agenda": 20, "minutes": 20}
    assert (src["first_document"], src["last_document"], src["scanned"], src["last_grew"]) == (
        "2025-01-07", "2026-12-01", 5, "2026-12-18")


def test_a_switched_off_town_shows_nothing_held():
    t = ac.public_view(state({"2507000": {**copy.deepcopy(FULL_TOWN), "switch": "off"}}), TODAY)["towns"][0]
    assert t["status"] == "not_in_archive" and t["archive"] is None
    assert t["sources"][0]["documents"] is None


def test_counts_and_residents_covered():
    doc = ac.public_view(state({
        "2507000": copy.deepcopy(FULL_TOWN),
        "2508000": town({"town/minutes/x": source("no_reader")}, population=3000),
        "2509000": town({"town/minutes/x": source("blocked", observations=[refused(1), refused(9)])}, population=500),
    }), TODAY)
    assert doc["counts"] == {"municipalities": 3, "population": 4500, "population_held": 1000, "held": 1,
                             "held_scanned": 0, "blocked": 1, "not_online": 0, "not_in_archive": 1}
    assert doc["state"] == "MA" and doc["generated"] == TODAY.isoformat()


# The gap between what a source lists and what the archive holds.

def test_gap():
    held = {"holdings": holdings(10, first="2026-06-02")}
    assert ac.gap({**held, "listed_from": "2025-01-06"}, "2025-01-01") == {
        "listed_from": "2025-01-06", "held_from": "2026-06-02", "days": 512, "before_since": 0}
    # Listed from long before since: counted from since, the rest said apart.
    assert ac.gap({**held, "history": {"oldest_document": "2019-03-01"}}, "2025-01-01")["before_since"] == 2133
    assert ac.gap({**held, "listed_from": "2026-04-01"}, "2025-01-01") is None
    assert ac.gap({"holdings": holdings(10, first="2025-01-08"), "listed_from": "2019-01-01"}, "2025-01-01") is None
    assert ac.gap({**held}, "2025-01-01") is None


# The CSV, the detail file and the schema file.

def test_csv_has_a_row_a_source():
    doc = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN), "2508000": town({})}), TODAY)
    rows = ac.public_csv(doc).splitlines()
    assert rows[0].split(",") == ac.CSV_FIELDS
    assert len(rows) == 3
    sid = ac.public_id("town/minutes/civicclerk:example")
    assert rows[1].startswith(f"MA,2507000,Example,town,1000,held,{sid},town,minutes,CivicClerk,held,,")


def test_detail_view():
    doc = ac.detail_view("2507000", [{"name": "School Committee", "scope": "school", "agendas": 1, "minutes": 0,
                                      "first": None, "last": None, "reader": "x"}])
    assert doc["boards"] == [{"name": "School Committee", "scope": "school", "agendas": 1, "minutes": 0,
                              "first": None, "last": None}]


def test_the_schema_file_matches_the_schema():
    assert json.loads(ac.SCHEMA_FILE.read_text()) == ac.json_schema(), \
        "run: python -m pipeline.archive_coverage schema"


def test_the_json_schema_is_closed_at_every_level():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(ac.json_schema())


@pytest.mark.parametrize("bad, match", [
    ({"population": True}, "integer"),
    ({"population": "1000"}, "integer"),
    ({"status": "held "}, "isn't one of"),
    ({"geo_type": "county"}, "isn't one of"),
])
def test_validate_checks_types_and_enums(bad, match):
    doc = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN)}), TODAY)
    doc["towns"][0].update(bad)
    with pytest.raises(ac.PublicSchemaError, match=match):
        ac.validate_public(doc)


def test_validate_checks_dates():
    doc = ac.public_view(state({"2507000": copy.deepcopy(FULL_TOWN)}), TODAY)
    doc["towns"][0]["sources"][0]["last_grew"] = "2026-12-18T03:12:00"
    with pytest.raises(ac.PublicSchemaError, match="date"):
        ac.validate_public(doc)


def test_dates_are_normalised_or_refused():
    t = copy.deepcopy(FULL_TOWN)
    t["sources"]["town/minutes/civicclerk:example"]["holdings"]["first_document"] = "2025-01-07T10:00:00"
    assert ac.public_view(state({"2507000": t}), TODAY)["towns"][0]["sources"][0]["first_document"] == "2025-01-07"
    assert ac.detail_view("1", [{"name": "B", "scope": "town", "agendas": 0, "minutes": 0, "first": "",
                                 "last": "2026-01-02T00:00:00"}])["boards"][0]["last"] == "2026-01-02"
    t["sources"]["town/minutes/civicclerk:example"]["holdings"]["first_document"] = "January"
    with pytest.raises(ac.PublicSchemaError):
        ac.public_view(state({"2507000": t}), TODAY)


def test_one_bad_town_is_left_out_not_the_state():
    bad = town({"town/minutes/x": source("held", holdings=holdings(10))}, population=12.5)
    good = copy.deepcopy(FULL_TOWN)
    with pytest.raises(ac.PublicSchemaError, match="2508000"):
        ac.public_view(state({"2507000": good, "2508000": bad}), TODAY)
    rejected = []
    doc = ac.public_view(state({"2507000": good, "2508000": bad, "2509000": {"sources": "x"}}), TODAY, rejected)
    assert [t["geoid"] for t in doc["towns"]] == ["2507000"]
    assert doc["counts"]["municipalities"] == 1
    assert [g for g, _ in rejected] == ["2508000", "2509000"]


def test_any_census_kind():
    doc = ac.public_view(state({"2507000": town({}, kind="borough")}), TODAY)
    assert doc["towns"][0]["kind"] == "borough"


def test_a_block_waiting_on_a_held_night_isnt_public():
    src = source("blocked_unconfirmed", observations=[refused(1), refused(9)],
                 pending={"hold_id": "ma-2026-12-20", "transition": "blocked"})
    assert ac.public_status(src, TODAY) == "not_in_archive"
    src.pop("pending")
    assert ac.public_status(src, TODAY) == "blocked"


def test_a_block_held_for_another_change_is_still_public():
    src = source("blocked", observations=[refused(1), refused(9)],
                 pending={"hold_id": "ma-2026-12-20", "transition": "opened"})
    assert ac.public_status(src, TODAY) == "blocked"


def test_a_slug_is_public_only_for_a_held_town_with_an_archive_and_no_site():
    archive = "https://documents.example/archive-only/ma/2507000/archive/"

    def slug_of(status, **extra):
        doc = ac.public_view(state({"2507000": town({"town/minutes/civicclerk": source(status, holdings=holdings(10))},
                                                     slug="example-ma", **extra)}), TODAY)
        return doc["towns"][0]["slug"]

    assert slug_of("held", archive=archive) == "example-ma"
    # An opening town's name never shows, nor one with a site, nor one with no archive.
    assert slug_of("opening", archive=archive) is None
    assert slug_of("held", archive=archive, site="https://example-ma.publick.org") is None
    assert slug_of("held") is None
