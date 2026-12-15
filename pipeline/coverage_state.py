"""A state's coverage state, brought up to the night: the previous night's state, what the night's checks observed,
what each town's archive holds and whether its new sources' first documents checked out, and the switches, merged
into the new state and the night's events (pipeline/archive_coverage.py has the state's format and its public view).

merge() is the whole of it and does no I/O; the command around it reads its inputs from files and writes its
outputs to files, so the job that runs it decides where they live. An input it's given that can't be read stops it:
a switches file it can't read would switch every town back on.

- Each municipality of the state (pipeline/municipalities.py's rows) is a town of the state, keyed by its geoid,
  with its Census name, kind and population. A town no longer listed is dropped, and named in the problems; the
  command refuses a night that drops more than DROP_SHARE of the towns.
- An observation ({geoid, source, at, check, result, ...}: a check of one source, by the recheck or the archive) is
  added to its source's observations, at most one a day for each kind of check, the last OBSERVATION_DAYS kept. Its
  source is made if it's new, with the platform, vendor and reader the observation names; a "cause" (a reader that
  shipped) is kept on the source until it opens. One without a geoid or source, or for a geoid not of the state, is
  left out and named in the problems.
- A town's holdings (pipeline/archive_holdings.py's file) give each source's counts. A town with a holdings file
  that doesn't list a source holds none of it. Its last_grew is the night its total first passed the most it held.
- A source's status follows, in this order: switched off (a switch names it or its town); held (holdings, and a town
  with a site of its own, a verification that passed, or held already: a later check doesn't take it back);
  then its observations: refused (blocked once confirm() agrees, blocked_unconfirmed until then), nothing found
  (not_online once confirm_none() agrees, not_found until then), an error (unverified), or readable: opening with a
  reader, needs_config with one set by hand, no_reader with none.
- Each change that matters is an event: opened (a source switched back on included), closed (a held source its
  town's holdings haven't listed for ABSENT_NIGHTS nights), blocked, unblocked, stopped_growing, switched_off,
  gap_flagged, gap_closed. A reader's launch given as why a source opens (cause) is kept CAUSE_DAYS, while the source
  is opening.
- A night that opens or newly blocks more of the state's sources than unusual_limit() allows is held: those changes
  aren't applied, the sources keep their status with a pending {hold_id, transition}, and a "held" event says so,
  until a switches' release names the hold. Openings each reader's launch caused, and sources switched back on, are
  counted apart, each group against the same limit. A state's first night, with no previous state, is never held: it has
  nothing to compare with.
- Each source's recheck: weekly while a refusal isn't confirmed or a block stands; weekly while nothing is found and
  not yet confirmed, for NOT_FOUND_WEEKLY_DAYS; quarterly once nothing found is confirmed, or after that; monthly
  otherwise, counted from its last recheck (the archive's nightly observations aren't a recheck). Each falls on a day
  spread by the digest of its town and id, so no night carries a whole vendor; one not checked yet, or overdue, on its
  fixed day of the calendar's weeks (slot()), so it comes due rather than moving a night each night.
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
DROP_SHARE = 0.01
STOPPED_DAYS, STOPPED_MIN_DOCUMENTS = 60, 10
NOT_FOUND_WEEKLY_DAYS = 60
# A held source its town's holdings file doesn't list: held still for this many nights (a night's file can miss one),
# then closed.
ABSENT_NIGHTS = 3
# How long a reader's launch is taken as why a source opens.
CAUSE_DAYS = 30
CADENCE_DAYS = {"weekly": 7, "quarterly": 91, "monthly": 30}
RECHECKS = ("recheck", "site-check")
EVENTS = ("held", "opened", "closed", "blocked", "unblocked", "stopped_growing", "switched_off", "gap_flagged",
          "gap_closed")
SOURCE_FIELDS = ("scope", "kind", "place", "platform", "vendor", "listing_url", "reader_exists", "reader")


class InputError(ValueError):
    pass


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def unusual_limit(sources: int) -> int:
    """How many sources a night may open or newly block in a state before the night is held until released."""
    return max(UNUSUAL_MIN, int(sources * UNUSUAL_SHARE))


def spread(key: str, period: int) -> int:
    """A day in a period, the same night after night: the key's digest, not Python's salted hash()."""
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % max(period, 1)


def slot(key: str, period: int, after: date) -> date:
    """The key's day in each period of the calendar, the first after `after`: the same day night after night, so a
    source not checked yet, or overdue, comes due on it rather than a night that moves."""
    period = max(period, 1)
    offset = (spread(key, period) - (after.toordinal() + 1)) % period
    return after + timedelta(days=1 + offset)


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
            keep[key] = {k: v for k, v in o.items() if k not in ("source", "geoid")}
    source["observations"] = sorted(keep.values(), key=lambda o: str(o["at"]), reverse=True)


def status_of(source: dict, town: dict, today: date, before: str | None) -> str:
    """A source's status, from its switch, holdings, verification and observations."""
    if town.get("switch") == "off" or source.get("switch") == "off":
        return "switched_off"
    if (source.get("holdings") or {}).get("total") and (
            town.get("site_town") or (source.get("verified") or {}).get("passed") is True or before == "held"):
        return "held"
    observations = source.get("observations") or []
    latest = next((o for o in observations if o.get("result") != "error"), None)
    if latest is None:
        return "unverified" if observations or not source.get("reader_exists") else "opening"
    if latest["result"] == "refused":
        return "blocked" if ac.confirm(observations, today) else "blocked_unconfirmed"
    if latest["result"] == "none":
        return "not_online" if ac.confirm_none(observations, today) else "not_found"
    if source.get("reader_exists"):
        return "needs_config" if source.get("reader") == "by hand" else "opening"
    return "no_reader"


def recheck(key: str, status: str, observations: list[dict], today: date) -> dict:
    """When a source is checked next: {cadence, next_at, last_at}. key: its town and id."""
    rechecks = [o for o in observations if str(o.get("check", "")).startswith(RECHECKS)]
    last = _day(rechecks[0]["at"]) if rechecks else None
    nones = [_day(o["at"]) for o in rechecks if o.get("result") == "none"]
    if status in ("blocked", "blocked_unconfirmed"):
        cadence = "weekly"
    elif status == "not_found" and nones and (today - min(nones)).days <= NOT_FOUND_WEEKLY_DAYS:
        cadence = "weekly"
    elif status in ("not_found", "not_online"):
        cadence = "quarterly"
    else:
        cadence = "monthly"
    period = CADENCE_DAYS[cadence]
    if last is None:
        due = slot(key, min(period, 28), today)
    elif cadence == "weekly":
        due = last + timedelta(days=period + spread(key, 3))
    else:
        due = last + timedelta(days=period - period // 4 + spread(key, period // 2))
    if due <= today:
        due = slot(key, 7, today)
    return {"cadence": cadence, "next_at": due.isoformat(), "last_at": last.isoformat() if last else None}


def _grow(source: dict, holdings: dict | None, listed: bool, today: date) -> None:
    """A source's holdings from its town's file; last_grew, the night its total first passed the most it had held.
    Where the file doesn't list a source, what it held stands for ABSENT_NIGHTS nights (absent counts them), then
    it holds none."""
    if not listed:
        return
    before = source.get("holdings") or {}
    most = max(before.get("most", 0), before.get("total", 0))
    if holdings is None and before.get("total"):
        absent = before.get("absent", 0) + 1
        if absent < ABSENT_NIGHTS:
            source["holdings"] = {**before, "absent": absent}
            return
    holdings = holdings or {"total": 0, "by_kind": {"agenda": 0, "minutes": 0}, "scanned": 0}
    grew = before.get("last_grew")
    if holdings.get("total", 0) > most:
        grew = today.isoformat()
    source["holdings"] = {**holdings, "last_grew": grew, "most": max(most, holdings.get("total", 0))}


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


def _instant(value) -> datetime | None:
    """An observation's at as an aware time (a time with no zone taken as UTC), or None."""
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _url(value) -> str | None:
    value = value.strip() if isinstance(value, str) else ""
    return value if value.startswith(("https://", "http://")) and len(value) > len("https://") else None


def _website(old: dict, observed: dict[str, list[dict]], today: date) -> tuple[str | None, str | None]:
    """The town's website and when it was named: the latest town-scope observation's (by its at, no later than
    today) that's later than the one kept."""
    latest = datetime.combine(today + timedelta(days=1), datetime.min.time(), timezone.utc)
    best = (_url(old.get("website")), _instant(old.get("website_at")))
    for sid, new in observed.items():
        if not sid.startswith("town/"):
            continue
        for o in new:
            url, at = _url(o.get("website")), _instant(o.get("at"))
            if url and at and at < latest and (best[1] is None or at > best[1]):
                best = (url, at)
    return best[0], best[1].isoformat() if best[0] and best[1] else None


def _source_id_ok(sid: str) -> bool:
    parts = sid.split("/", 2)
    return len(parts) == 3 and parts[0] in ac.SCOPES and parts[1] in ac.KINDS and bool(parts[2])


def merge(previous: dict | None, state: str, municipalities: list[dict], observations: list[dict],
          holdings: dict[str, dict], verifications: dict[str, dict], switches: dict, sites: dict[str, dict],
          today: date, since: str | None = None, problems: list[str] | None = None) -> tuple[dict, list[dict]]:
    """The state's new coverage state and the night's events.

    previous: last night's state, or None; municipalities: the state's rows; observations: the night's, each with its
    "geoid" and "source"; holdings: {geoid: a town's holdings file}; verifications: {geoid: {source_id: verify()'s
    result}}; switches: {"off": {"<geoid>" or "<geoid>:<source>": why}, "release": [hold ids]}; sites: {geoid:
    {"site_town", "site", "archive", "since"}} for the towns with a site of their own, or an archive the MCP reads
    (its since, the archive's first meeting date, for the gap); since: the same, for a town whose site gives none; problems, given, gets what was left out and why."""
    problems = problems if problems is not None else []
    old_towns = (previous or {}).get("towns") or {}
    off = (switches or {}).get("off") or {}
    released = set((switches or {}).get("release") or [])
    geoids = {row["geoid"] for row in municipalities}
    by_town: dict[str, dict[str, list[dict]]] = {}
    for o in observations:
        geoid, sid = o.get("geoid"), o.get("source")
        if not geoid or not sid or not _source_id_ok(str(sid)):
            problems.append(f"an observation with no geoid or source, or a source id that isn't one: {geoid} {sid}")
        elif geoid not in geoids:
            problems.append(f"an observation of {geoid}, not a municipality of {state.upper()}")
        else:
            by_town.setdefault(geoid, {}).setdefault(sid, []).append(o)
    for geoid in sorted(set(old_towns) - geoids):
        problems.append(f"{geoid} ({old_towns[geoid].get('name')}) is no longer a municipality of {state.upper()}: "
                        f"dropped with {len(old_towns[geoid].get('sources') or {})} sources")
    for geoid in sorted(set(holdings) - geoids):
        problems.append(f"holdings for {geoid}, not a municipality of {state.upper()}")
    towns, events, proposed = {}, [], []
    for row in municipalities:
        geoid = row["geoid"]
        town, town_events = _town(row, old_towns.get(geoid) or {}, sites.get(geoid) or {}, by_town.get(geoid, {}),
                                  holdings.get(geoid), verifications.get(geoid) or {}, off, released, today, since,
                                  problems)
        towns[geoid] = town
        events += town_events
        proposed += [(geoid, sid, change, why) for sid, change, why in town.pop("_proposed")]
    if previous:
        _hold(towns, events, proposed, state, today, released, old_towns, since)
    return {"format": FORMAT, "version": ac.VERSION, "state": state.lower(), "generated_at": today.isoformat(),
            "towns": towns}, events


def _town(row: dict, old: dict, site: dict, observed: dict[str, list[dict]], holdings: dict | None,
          verifications: dict, off: dict, released: set, today: date, since: str | None,
          problems: list[str]) -> tuple[dict, list[dict]]:
    geoid = row["geoid"]
    town = {"geo_type": row.get("geo_type") or "cousub", "name": row["name"], "kind": row.get("kind") or "",
            "population": int(row.get("population") or 0), "population_vintage": row.get("population_vintage"),
            "site_town": site.get("site_town"), "site": site.get("site"), "archive": site.get("archive"),
            "archive_since": site.get("since"),
            # A town with no site: its name in the meetings server (pipeline/archive_only.py name_towns()), kept.
            "slug": None if site.get("site_town") else old.get("slug"),
            # Once a town has had a site of its own, it's never taken for an archive-only town.
            "had_site": bool(site.get("site_town") or old.get("site_town") or old.get("had_site")),
            "switch": "off" if geoid in off else None, "switch_ref": off.get(geoid),
            "sources": {sid: json.loads(json.dumps(s)) for sid, s in (old.get("sources") or {}).items()}}
    # The town's own homepage, as the latest town check that started from one names it (private: where an
    # archive-only town's config is found from); website_at keeps when, so a file read late doesn't replace it.
    town["website"], town["website_at"] = _website(old, observed, today)
    for sid, new in observed.items():
        scope, kind, place = sid.split("/", 2)
        source = town["sources"].setdefault(sid, {"scope": scope, "kind": kind, "place": place})
        for field in SOURCE_FIELDS:
            value = next((o[field] for o in new if o.get(field) is not None), None)
            if value is not None:
                source[field] = value
        if cause := next((o["cause"] for o in new if o.get("cause")), None):
            source["cause"], source["cause_at"] = cause, today.isoformat()
    listed = ((holdings or {}).get("sources") or {})
    for sid in listed:
        if not _source_id_ok(sid):
            problems.append(f"{geoid}: holdings for a source id that isn't one: {sid}")
            continue
        scope, kind, place = sid.split("/", 2)
        town["sources"].setdefault(sid, {"scope": scope, "kind": kind, "place": place})
    since = site.get("since") or since
    # A town with a site or an archive (or that had a site) whose file wasn't read tonight: each source's holdings age as an unlisted
    # source's do, so what it held stands ABSENT_NIGHTS nights, not for good.
    read = holdings is not None or bool(town["site_town"] or town["archive"] or old.get("site_town"))
    events, proposed = [], []
    if town["switch"] == "off" and old.get("switch") != "off" and not town["sources"]:
        events.append({"geoid": geoid, "name": town["name"], "source": None, "event": "switched_off"})
    for sid, source in town["sources"].items():
        add_observations(source, observed.get(sid, []), today)
        # A source already aging keeps aging, though its town's site has gone since.
        _grow(source, listed.get(sid), read or bool((source.get("holdings") or {}).get("absent")), today)
        if (v := verifications.get(sid)) is not None:
            source["verified"] = {**v, "at": v.get("at") or today.isoformat()}
        source["switch"] = "off" if f"{geoid}:{sid}" in off else None
        before = source.get("status")
        status = status_of(source, town, today, before)
        change = _transition(before, status)
        cause_at = _day(source.get("cause_at"))
        if status not in ("opening", "held") or (cause_at and (today - cause_at).days > CAUSE_DAYS):
            source.pop("cause", None), source.pop("cause_at", None)
        pending = source.pop("pending", None)
        if pending and pending.get("hold_id") not in released and change in ("opened", "blocked"):
            # Held on an earlier night and not released: it waits as it was.
            source["pending"] = {**pending, "transition": change}
            _derive(source, f"{geoid}:{sid}", today, since)
            continue
        why = "switch" if before == "switched_off" else source.get("cause")
        if change in ("opened", "blocked") and not pending:
            proposed.append((sid, change, why))
        old_source = (old.get("sources") or {}).get(sid) or {}
        source["status"] = status
        _derive(source, f"{geoid}:{sid}", today, since)
        events += _events(geoid, town, sid, source, change, old_source, today, why)
    town["_proposed"] = proposed
    return town, events


def _transition(before: str | None, after: str) -> str | None:
    if after == "switched_off":
        return "switched_off" if before != "switched_off" else None
    if after == "held" and before != "held":
        return "opened"
    if before == "held" and after != "held":
        return "closed"
    if after == "blocked" and before != "blocked":
        return "blocked"
    if before == "blocked" and after != "blocked":
        return "unblocked"
    return None


def _derive(source: dict, key: str, today: date, since: str | None) -> None:
    """A source's derived fields: its confirmed block, last check, recheck, public status, gap, stopped growing."""
    observations = source.get("observations") or []
    status = source["status"]
    block = ac.confirm(observations, today) if status == "blocked" else None
    latest_refusal = next((o for o in observations if o.get("result") == "refused"), None)
    source["reason"] = (block or latest_refusal or {}).get("code") if status.startswith("blocked") else None
    source["blocked_host"] = (block or latest_refusal or {}).get("host") if source["reason"] else None
    source["blocked_since"] = block["since"] if block else None
    source["confirmed_at"] = block["confirmed_at"] if block else None
    source["last_checked"] = ac.last_checked(observations, today)
    source["recheck"] = recheck(key, status, observations, today)
    source["public_status"] = ac.public_status(source, today)
    source["gap"] = ac.gap(source, since) if status == "held" else None
    source["stopped_growing_since"] = stopped_since(source, today) if status == "held" else None


def _events(geoid: str, town: dict, sid: str, source: dict, change: str | None, old_source: dict, today: date,
            why: str | None) -> list[dict]:
    base = {"geoid": geoid, "name": town["name"], "source": sid}
    out = []
    if change == "opened":
        source["opened_at"] = source.get("opened_at") or today.isoformat()
        source.pop("cause", None), source.pop("cause_at", None)
        out.append({**base, "event": "opened", **({"cause": why} if why else {})})
    elif change == "blocked":
        out.append({**base, "event": "blocked", "reason": source.get("reason"), "vendor": source.get("vendor")})
    elif change:
        out.append({**base, "event": change})
    if source.get("stopped_growing_since") and not old_source.get("stopped_growing_since"):
        out.append({**base, "event": "stopped_growing"})
    if source.get("gap") and not old_source.get("gap"):
        out.append({**base, "event": "gap_flagged", "gap_days": source["gap"]["days"]})
    if old_source.get("gap") and not source.get("gap") and source["status"] == "held":
        out.append({**base, "event": "gap_closed"})
    return out


def _hold(towns: dict, events: list[dict], proposed: list, state: str, today: date, released: set,
          old_towns: dict, since: str | None) -> None:
    """Hold an unusual night: more sources opened or newly blocked than unusual_limit(), counted apart for openings
    a reader's launch caused and for sources switched back on."""
    total = sum(len(t["sources"]) for t in towns.values())
    hold_id = f"{state.lower()}-{today.isoformat()}"
    if hold_id in released:
        return
    groups: dict[str, list] = {}
    for p in proposed:
        # Openings switched back on, and each reader's launch's, apart; a block is always the night's.
        group = "night" if p[2] == "blocked" or not p[3] else "switch" if p[3] == "switch" else f"launch {p[3]}"
        groups.setdefault(group, []).append(p)
    held = [p for group in groups.values() if len(group) > unusual_limit(total) for p in group]
    if not held:
        return
    keys = {(g, s) for g, s, _, _ in held}
    for geoid, sid, change, _ in held:
        source = towns[geoid]["sources"][sid]
        old = ((old_towns.get(geoid) or {}).get("sources") or {}).get(sid) or {}
        was = old.get("status")
        source["status"] = was if was and was != "switched_off" else (
            "opening" if change == "opened" else "blocked_unconfirmed")
        source["pending"] = {"hold_id": hold_id, "transition": change}
        if old.get("opened_at"):
            source["opened_at"] = old["opened_at"]
        else:
            source.pop("opened_at", None)
        _derive(source, f"{geoid}:{sid}", today, towns[geoid].get("archive_since") or since)
        source["gap"], source["stopped_growing_since"] = old.get("gap"), old.get("stopped_growing_since")
    events[:] = [e for e in events if (e["geoid"], e["source"]) not in keys
                 or e["event"] not in ("opened", "blocked", "gap_flagged", "stopped_growing", "gap_closed")]
    for geoid, sid, change, why in held:
        events.append({"geoid": geoid, "name": towns[geoid]["name"], "source": sid, "event": "held",
                       "hold_id": hold_id, "transition": change, **({"cause": why} if why else {})})


def _read_json(path: str | None, what: str) -> dict:
    """A named input's JSON, or {} where none is named; one named that can't be read stops the night."""
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise InputError(f"{what} ({path}) can't be read: {e}") from e


def write_outputs(out, state: dict, events: list[dict], holdings: dict[str, dict], today: date) -> list[tuple[str, str]]:
    """The night's files under out: state/<st>.json and events/<st>/<date>.jsonl (private); coverage/<st>.json,
    coverage/<st>.csv and coverage/<st>/<geoid>.json for each held town with boards (public). The public ones are cut
    from the validated public view; a town whose record or boards don't fit is left out of them and returned as
    (geoid, error)."""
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
    held = {t["geoid"] for t in public["towns"] if t["status"] in ("held", "held_scanned")}
    for geoid, h in holdings.items():
        if geoid in held and h.get("boards"):
            try:
                detail = ac.detail_view(geoid, h["boards"])
            except (ac.PublicSchemaError, AttributeError, TypeError, ValueError) as e:
                rejected.append((geoid, f"its boards: {e}"))
                continue
            (out / "coverage" / st / f"{geoid}.json").write_text(json.dumps(detail, separators=(",", ":")))
    return rejected


def check_previous(previous: dict | None, municipalities: list[dict], allow_drop: int = 0) -> None:
    """Raises InputError for a previous state of another format or version, or a night whose municipalities drop
    more than DROP_SHARE of the previous night's towns (or allow_drop of them): their history would be lost."""
    if not previous:
        return
    if previous.get("format") != FORMAT or previous.get("version") != ac.VERSION:
        raise InputError(f"the previous state isn't {FORMAT} version {ac.VERSION}")
    towns = previous.get("towns") or {}
    dropped = set(towns) - {r["geoid"] for r in municipalities}
    if len(dropped) > max(1, len(towns) * DROP_SHARE, allow_drop):
        raise InputError(f"{len(dropped)} of last night's towns aren't among the municipalities: not merged")


def main(argv: list[str] | None = None) -> int:
    """python -m pipeline.coverage_state STATE --municipalities FILE --out DIR [--previous FILE] [--observations
    FILE...] [--holdings FILE] [--verifications FILE] [--switches FILE] [--sites FILE] [--since DATE] [--today DATE]

    holdings, verifications and sites are JSON objects keyed by geoid (each town's holdings file, its sources'
    verify() results, its site and archive); observations are JSON-lines files, each line one check with its geoid
    and source. A file named that can't be read stops it, as does a night that drops more than DROP_SHARE of the
    previous night's towns."""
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
    p.add_argument("--allow-drop", type=int, default=0, metavar="N",
                   help="go ahead though up to N of last night's towns aren't municipalities any more")
    a = p.parse_args(argv)
    today = date.fromisoformat(a.today) if a.today else datetime.now(timezone.utc).date()
    try:
        with open(a.municipalities) as f:
            rows = [r for r in csv.DictReader(f) if r["state"].upper() == a.state.upper()]
        previous = _read_json(a.previous, "the previous state") or None
        observations = []
        for path in a.observations:
            with open(path) as f:
                observations += [json.loads(line) for line in f if line.strip()]
        inputs = {name: _read_json(getattr(a, name), name) for name in ("holdings", "verifications", "switches", "sites")}
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if not rows:
        p.error(f"no municipalities of {a.state.upper()} in {a.municipalities}")
    try:
        check_previous(previous, rows, a.allow_drop)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    problems: list[str] = []
    state, events = merge(previous, a.state, rows, observations, inputs["holdings"], inputs["verifications"],
                          inputs["switches"], inputs["sites"], today, a.since, problems)
    rejected = write_outputs(a.out, state, events, inputs["holdings"], today)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    for geoid, error in rejected:
        print(f"warning: {geoid} left out of the public file: {error}", file=sys.stderr)
    counts = {e: sum(1 for x in events if x["event"] == e) for e in EVENTS}
    print(f"{a.state.upper()}: {len(state['towns'])} towns, {sum(len(t['sources']) for t in state['towns'].values())} "
          f"sources; " + ", ".join(f"{n} {e}" for e, n in counts.items() if n), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
