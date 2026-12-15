"""A state's coverage state, brought up to the night: the previous night's state, what the night's checks observed,
what each town's archive holds and whether its new sources' first documents checked out, and the switches, merged
into the new state and the night's events (pipeline/archive_coverage.py has the state's format and its public view).

merge() is the whole of it and does no I/O; the command around it reads its inputs from files and writes its
outputs to files, so the job that runs it decides where they live.

- Each municipality of the state (pipeline/municipalities.py's rows) is a town of the state, keyed by its geoid,
  with its Census name, kind and population; a town no longer listed is dropped.
- An observation ({source, at, check, result, ...}: a check of one source, by the recheck or the archive) is added
  to its source's observations, at most one a day for each kind of check, the last OBSERVATION_DAYS kept. Its
  source is made if it's new, with the platform, vendor and reader the observation names.
- A town's holdings (pipeline/archive_holdings.py's file) give each held source's counts; its source's last_grew
  is the night its total rose.
- A source's status follows, in this order: switched off (a switch names it or its town); held (holdings, and
  either a town with a site of its own or a verification that passed, pipeline/archive_verify.py); opening (a reader
  exists and its documents are being checked); then its observations: refused (blocked once confirm() agrees,
  blocked_unconfirmed until then), nothing found (not_online once confirm_none() agrees, not_found until then), an
  error (unverified), or readable with no reader (no_reader) or a reader set by hand (needs_config).
- Each change that matters is an event: opened, blocked, unblocked, stopped_growing, switched_off, gap_flagged,
  gap_closed.
- A night that opens or newly blocks more of the state's sources than unusual_limit() allows is held: those
  changes aren't applied, the sources keep their status with a pending {hold_id, transition}, and a "held" event
  says so. A switches' release naming the hold applies them. Openings caused by a reader that shipped are counted
  apart (their observations say so: cause).
- Each source's recheck: weekly while a refusal isn't confirmed or a block stands, a second check a week after a
  first that found nothing, quarterly while nothing is found, monthly otherwise, each on a day spread by its id's
  digest, so no night carries a whole state.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pipeline import archive_coverage as ac

FORMAT = ac.INTERNAL_FORMAT
UNUSUAL_MIN, UNUSUAL_SHARE = 10, 0.05
STOPPED_DAYS, STOPPED_MIN_DOCUMENTS = 60, 10
CADENCE_DAYS = {"weekly": 7, "second": 7, "quarterly": 91, "monthly": 30}
EVENTS = ("held", "opened", "blocked", "unblocked", "stopped_growing", "switched_off", "gap_flagged", "gap_closed")
SOURCE_FIELDS = ("scope", "kind", "place", "platform", "vendor", "listing_url", "reader_exists", "reader")


def _day(value) -> date | None:
    return date.fromisoformat(str(value)[:10]) if value else None


def unusual_limit(sources: int) -> int:
    """How many sources a night may open or newly block in a state before it's held for a person."""
    return max(UNUSUAL_MIN, int(sources * UNUSUAL_SHARE))


def spread(source_id: str, period: int) -> int:
    """A source's day in a period, the same night after night: its id's digest, not Python's salted hash()."""
    return int(hashlib.sha256(source_id.encode()).hexdigest()[:8], 16) % period


def add_observations(source: dict, new: list[dict], today: date) -> None:
    """A source's observations with the night's added: one a day for each kind of check (the latest), the last
    OBSERVATION_DAYS kept, newest first."""
    keep = {}
    for o in [*source.get("observations", []), *new]:
        day = _day(o.get("at"))
        if not day or day > today or (today - day).days > ac.OBSERVATION_DAYS:
            continue
        key = (day, o.get("check"))
        if key not in keep or str(o.get("at")) >= str(keep[key].get("at")):
            keep[key] = {k: v for k, v in o.items() if k != "source"}
    source["observations"] = sorted(keep.values(), key=lambda o: str(o["at"]), reverse=True)


def status_of(source: dict, town: dict, today: date) -> str:
    """A source's status, from its switch, holdings, verification and observations."""
    if town.get("switch") == "off" or source.get("switch") == "off":
        return "switched_off"
    holdings = source.get("holdings") or {}
    verified = (source.get("verified") or {}).get("passed")
    if holdings.get("total") and (town.get("site_town") or verified):
        return "held"
    observations = source.get("observations") or []
    latest = next((o for o in observations if o.get("result") != "error"), None)
    if latest is None:
        return "unverified" if observations else ("opening" if source.get("reader_exists") else "unverified")
    if latest["result"] == "refused":
        return "blocked" if ac.confirm(observations, today) else "blocked_unconfirmed"
    if latest["result"] == "none":
        return "not_online" if ac.confirm_none(observations, today) else "not_found"
    if source.get("reader_exists"):
        return "needs_config" if source.get("reader") == "by hand" else "opening"
    return "no_reader"


def recheck(source_id: str, status: str, observations: list[dict], today: date) -> dict:
    """When a source is checked next: {cadence, next_at, last_at}."""
    last = _day(observations[0]["at"]) if observations else None
    if status in ("blocked", "blocked_unconfirmed"):
        cadence = "weekly"
    elif status == "not_found" and len([o for o in observations if o.get("result") == "none"]) < 2:
        cadence = "second"
    elif status in ("not_found", "not_online"):
        cadence = "quarterly"
    else:
        cadence = "monthly"
    period = CADENCE_DAYS[cadence]
    base = last or today
    if cadence in ("weekly", "second"):
        due = base + timedelta(days=period + spread(source_id, 3))
    else:
        due = base + timedelta(days=period - period // 4 + spread(source_id, period // 2))
    return {"cadence": cadence, "next_at": max(due, today + timedelta(days=1)).isoformat(),
            "last_at": last.isoformat() if last else None}


def _grow(source: dict, holdings: dict | None, today: date) -> None:
    """A source's holdings from its town's file, with the night it last grew."""
    before = source.get("holdings") or {}
    if holdings is None:
        return
    grew = before.get("last_grew")
    if holdings.get("total", 0) > before.get("total", 0):
        grew = today.isoformat()
    source["holdings"] = {**holdings, "last_grew": grew}


def stopped_since(source: dict, today: date) -> str | None:
    """When a held source stopped growing: its last growth longer ago than twice its usual gap between documents
    (STOPPED_DAYS until it holds STOPPED_MIN_DOCUMENTS), or None."""
    h = source.get("holdings") or {}
    grew, first, last, total = _day(h.get("last_grew")), _day(h.get("first_document")), _day(h.get("last_document")), \
        h.get("total") or 0
    if not grew:
        return None
    usual = STOPPED_DAYS
    if total >= STOPPED_MIN_DOCUMENTS and first and last:
        usual = max(STOPPED_DAYS // 2, 2 * (last - first).days // (total - 1))
    return grew.isoformat() if (today - grew).days > usual else None


def merge(previous: dict | None, state: str, municipalities: list[dict], observations: list[dict],
          holdings: dict[str, dict], verifications: dict[str, dict], switches: dict, sites: dict[str, dict],
          today: date, since: str | None = None) -> tuple[dict, list[dict]]:
    """The state's new coverage state and the night's events.

    previous: last night's state, or None; municipalities: the state's rows; observations: the night's, each with its
    "geoid" and "source"; holdings: {geoid: a town's holdings file}; verifications: {geoid: {source_id: verify()'s
    result}}; switches: {"off": {"<geoid>" or "<geoid>:<source>": why}, "release": [hold ids]}; sites: {geoid:
    {"site_town", "site", "archive"}} for the towns with a site of their own, or an archive the MCP reads; since:
    the archive's first meeting date, for the gap."""
    old_towns = (previous or {}).get("towns") or {}
    off = (switches or {}).get("off") or {}
    released = set((switches or {}).get("release") or [])
    by_source: dict[tuple[str, str], list[dict]] = {}
    for o in observations:
        by_source.setdefault((str(o.get("geoid")), str(o.get("source"))), []).append(o)
    towns, events, proposed = {}, [], []
    for row in municipalities:
        geoid = row["geoid"]
        old = old_towns.get(geoid) or {}
        site = sites.get(geoid) or {}
        town = {"geo_type": row.get("geo_type") or "cousub", "name": row["name"], "kind": row.get("kind") or "",
                "population": int(row.get("population") or 0), "population_vintage": row.get("population_vintage"),
                "site_town": site.get("site_town"), "site": site.get("site"), "archive": site.get("archive"),
                "switch": "off" if geoid in off else None, "switch_ref": off.get(geoid),
                "sources": {sid: dict(s) for sid, s in (old.get("sources") or {}).items()}}
        for (g, sid), new in by_source.items():
            if g == geoid:
                source = town["sources"].setdefault(sid, {})
                for field in SOURCE_FIELDS:
                    value = next((o[field] for o in new if o.get(field) is not None), None)
                    if value is not None:
                        source[field] = value
        town_holdings = (holdings.get(geoid) or {}).get("sources") or {}
        for sid, h in town_holdings.items():
            town["sources"].setdefault(sid, {"scope": sid.split("/")[0], "kind": sid.split("/")[1],
                                             "place": sid.split("/", 2)[2]})
        for sid, source in town["sources"].items():
            add_observations(source, by_source.get((geoid, sid), []), today)
            _grow(source, town_holdings.get(sid), today)
            if (v := (verifications.get(geoid) or {}).get(sid)) is not None:
                source["verified"] = {**v, "at": v.get("at") or today.isoformat()}
            source["switch"] = "off" if f"{geoid}:{sid}" in off else None
            before = source.get("status")
            status = status_of(source, town, today)
            change = _transition(before, status)
            pending = source.pop("pending", None)
            if pending and pending.get("hold_id") not in released and change in ("opened", "blocked"):
                # Held on an earlier night and not released: it waits as it was.
                source["pending"] = pending
                _derive(source, sid, today, since)
                continue
            cause = next((o.get("cause") for o in by_source.get((geoid, sid), []) if o.get("cause")), None)
            if change in ("opened", "blocked") and not pending:
                proposed.append((geoid, sid, change, cause))
            source["status"] = status
            _derive(source, sid, today, since)
            events += _events(geoid, town, sid, source, before, status, change, old, today)
        towns[geoid] = town
    _hold(towns, events, proposed, state, today, released, previous)
    return {"format": FORMAT, "version": ac.VERSION, "state": state.lower(), "generated_at": today.isoformat(),
            "towns": towns}, events


def _transition(before: str | None, after: str) -> str | None:
    if after == "held" and before != "held":
        return "opened"
    if after == "blocked" and before != "blocked":
        return "blocked"
    if before == "blocked" and after != "blocked":
        return "unblocked"
    if after == "switched_off" and before != "switched_off":
        return "switched_off"
    return None


def _derive(source: dict, sid: str, today: date, since: str | None) -> None:
    """A source's derived fields: its confirmed block, last check, recheck, public status, gap, stopped growing."""
    observations = source.get("observations") or []
    block = ac.confirm(observations, today) if source["status"] == "blocked" else None
    latest_refusal = next((o for o in observations if o.get("result") == "refused"), None)
    source["reason"] = (block or latest_refusal or {}).get("code") if source["status"].startswith("blocked") else None
    source["blocked_host"] = (block or latest_refusal or {}).get("host") if source["reason"] else None
    source["blocked_since"] = block["since"] if block else None
    source["confirmed_at"] = block["confirmed_at"] if block else None
    source["last_checked"] = ac.last_checked(observations, today)
    source["recheck"] = recheck(sid, source["status"], observations, today)
    source["public_status"] = ac.public_status(source, today)
    source["gap"] = ac.gap(source, since) if source["status"] == "held" else None
    source["stopped_growing_since"] = stopped_since(source, today) if source["status"] == "held" else None


def _events(geoid: str, town: dict, sid: str, source: dict, before: str | None, after: str, change: str | None,
            old: dict, today: date) -> list[dict]:
    base = {"geoid": geoid, "name": town["name"], "source": sid}
    out = []
    if change:
        out.append({**base, "event": change, **({"reason": source.get("reason"), "vendor": source.get("vendor")}
                                                if change == "blocked" else {})})
        if change == "opened":
            source["opened_at"] = today.isoformat()
    old_source = (old.get("sources") or {}).get(sid) or {}
    if source.get("stopped_growing_since") and not old_source.get("stopped_growing_since"):
        out.append({**base, "event": "stopped_growing"})
    if source.get("gap") and not old_source.get("gap"):
        out.append({**base, "event": "gap_flagged", "gap_days": source["gap"]["days"]})
    if old_source.get("gap") and not source.get("gap"):
        out.append({**base, "event": "gap_closed"})
    return out


def _hold(towns: dict, events: list[dict], proposed: list, state: str, today: date, released: set,
          previous: dict | None) -> None:
    """Hold an unusual night: more sources opened or newly blocked (reader launches apart) than unusual_limit()."""
    total = sum(len(t["sources"]) for t in towns.values())
    counted = [p for p in proposed if not p[3]]
    hold_id = f"{state.lower()}-{today.isoformat()}"
    if len(counted) <= unusual_limit(total) or hold_id in released:
        return
    old_towns = (previous or {}).get("towns") or {}
    held = {(g, s) for g, s, _, cause in counted}
    for geoid, sid, change, _ in counted:
        source = towns[geoid]["sources"][sid]
        old = ((old_towns.get(geoid) or {}).get("sources") or {}).get(sid) or {}
        source["pending"] = {"hold_id": hold_id, "transition": change}
        source["status"] = old.get("status") or ("opening" if change == "opened" else "blocked_unconfirmed")
        source["public_status"] = ac.public_status(source, today)
        source.pop("opened_at", None) if not old.get("opened_at") else None
    events[:] = [e for e in events if (e["geoid"], e["source"]) not in held or e["event"] not in ("opened", "blocked")]
    for geoid, sid, change, _ in counted:
        events.append({"geoid": geoid, "name": towns[geoid]["name"], "source": sid, "event": "held",
                       "hold_id": hold_id, "transition": change})


def _read_json(path) -> dict:
    return json.loads(Path(path).read_text()) if path and Path(path).exists() else {}


def write_outputs(out, state: dict, events: list[dict], holdings: dict[str, dict], today: date) -> list[tuple[str, str]]:
    """The night's files under out: state/<st>.json and events/<st>/<date>.jsonl (private); coverage/<st>.json,
    coverage/<st>.csv and coverage/<st>/<geoid>.json for each town with boards (public). The public ones are cut from
    the validated public view; a town whose record doesn't fit is left out of them and returned as (geoid, error)."""
    out, st = Path(out), state["state"]
    (out / "state").mkdir(parents=True, exist_ok=True)
    (out / "state" / f"{st}.json").write_text(json.dumps(state, indent=1, sort_keys=True))
    (out / "events" / st).mkdir(parents=True, exist_ok=True)
    (out / "events" / st / f"{today.isoformat()}.jsonl").write_text(
        "".join(json.dumps(e, sort_keys=True) + "\n" for e in events))
    rejected: list = []
    public = ac.public_view(state, today, rejected)
    (out / "coverage" / st).mkdir(parents=True, exist_ok=True)
    (out / "coverage" / f"{st}.json").write_text(json.dumps(public, separators=(",", ":")))
    (out / "coverage" / f"{st}.csv").write_text(ac.public_csv(public))
    public_towns = {t["geoid"] for t in public["towns"]}
    for geoid, h in holdings.items():
        if geoid in public_towns and h.get("boards"):
            detail = ac.detail_view(geoid, h["boards"])
            (out / "coverage" / st / f"{geoid}.json").write_text(json.dumps(detail, separators=(",", ":")))
    return rejected


def main(argv: list[str] | None = None) -> int:
    """python -m pipeline.coverage_state STATE --municipalities FILE --out DIR [--previous FILE] [--observations
    FILE...] [--holdings FILE] [--verifications FILE] [--switches FILE] [--sites FILE] [--since DATE] [--today DATE]

    holdings, verifications and sites are JSON objects keyed by geoid (each town's holdings file, its sources'
    verify() results, its site and archive); observations are JSON-lines files, each line one check with its geoid
    and source."""
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("state")
    p.add_argument("--municipalities", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--previous")
    p.add_argument("--observations", nargs="*", default=[])
    for name in ("holdings", "verifications", "switches", "sites"):
        p.add_argument(f"--{name}")
    p.add_argument("--since")
    p.add_argument("--today")
    a = p.parse_args(argv)
    today = date.fromisoformat(a.today) if a.today else datetime.now(timezone.utc).date()
    with open(a.municipalities) as f:
        rows = [r for r in csv.DictReader(f) if r["state"].upper() == a.state.upper()]
    if not rows:
        p.error(f"no municipalities of {a.state.upper()} in {a.municipalities}")
    observations = []
    for path in a.observations:
        with open(path) as f:
            observations += [json.loads(line) for line in f if line.strip()]
    holdings = _read_json(a.holdings)
    state, events = merge(_read_json(a.previous) or None, a.state, rows, observations, holdings,
                          _read_json(a.verifications), _read_json(a.switches), _read_json(a.sites), today, a.since)
    rejected = write_outputs(a.out, state, events, holdings, today)
    for geoid, error in rejected:
        print(f"warning: {geoid} left out of the public file: {error}", file=sys.stderr)
    counts = {e: sum(1 for x in events if x["event"] == e) for e in EVENTS}
    print(f"{a.state.upper()}: {len(state['towns'])} towns, {sum(len(t['sources']) for t in state['towns'].values())} "
          f"sources; " + ", ".join(f"{n} {e}" for e, n in counts.items() if n), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
