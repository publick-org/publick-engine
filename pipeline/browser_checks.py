"""Sources that answer with a browser check, kept as their own kind of failure.

A site that puts a browser check in front of its pages (Cloudflare's "Just a
moment...", pipeline/http.py is_browser_check) has decided not to let
automated readers in. Publick never works around one. That isn't a broken
reader or a moved page, and it doesn't fix itself on the next run, so it's
recorded as what it is:

- data/checks.json, the step's entry: "browser_check", {"since": the first run
  that met it, "checked_at": the last run that asked and met it, "hosts": the
  hosts, "checked": when a run last asked each, "runs": how many runs in a row
  each refused, "urls": a few of the addresses}. It's cleared when the step
  succeeds, when every check came from a host that also answered normally (a
  site that screens only some pages), when the town no longer has the step's
  source, or when the update no longer has the step.
- The step's result in the update report, kept in the run record (data/run.json):
  "browser_check", the addresses; "browser_check_held", those not asked because
  their host was held back; and error_kind "browser_check", which the daily
  alert groups by (pipeline/alerts.py).
- The freshness row of the step's source (pipeline/freshness.py): "browser_check",
  the same fields, and a "behind" that says the site no longer lets automated
  readers in, and where the school board's documents come from instead, if
  anywhere. A page's "out of date" note and the Data status table say it.

A host that refused two runs in a row (RUNS_TO_HOLD: Cloudflare also challenges
now and then on sites that don't screen) isn't asked again for about a week
(RECHECK, spread by town and host), and only then do the pages say so: every step
of the town's run is given the hosts held (pipeline/update.py,
http.BROWSER_CHECK_HOLD_ENV), and a request to one raises BrowserCheck without
being sent. A week after a run last asked it, the next run asks once more, so a
check that's lifted is noticed within a week, and a source that stays behind
one costs the site one request a week. Nothing here is per town or per
platform: if 200 districts on one platform start screening, each town's step
records it on its next two runs, and from then on each asks its own host about
once a week, the towns' rechecks spread over three days.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

from pipeline import meeting_sources
from pipeline.i18n import _, plain_date

FIELD = "browser_check"
# The runs a host must refuse before it's held back and said to be screening: Cloudflare also challenges a
# reader now and then (by rate or a bot score) on sites that don't screen, and one such run mustn't stop a
# town's meetings for a week. The first refusal is recorded and reported as a browser check; the next run asks
# as usual, and only a second refusal starts the weekly hold.
RUNS_TO_HOLD = 2
# How long a host that answered with a browser check isn't asked again: a week, less half a day, so the daily
# run a week later asks it whatever minute it starts at.
RECHECK = timedelta(days=7) - timedelta(hours=12)
# Each town's hosts are rechecked up to this many hours either side of it (by a hash of the town and host), so
# the towns whose sites started screening on one day don't all ask again on one day.
SPREAD_HOURS = 24
# The addresses kept with a step's entry; its hosts are all kept.
URLS_KEPT = 5


def hosts(urls: list[str]) -> list[str]:
    return sorted({urlsplit(u).hostname or "" for u in urls} - {""})


def record(entry: dict, step: dict, at: str, held: dict | None = None) -> None:
    """Update a step's checks.json entry from its result (pipeline/update.py run_step): the browser checks it met
    ("browser_check", the addresses), those held back without a request ("browser_check_held", held being the
    hold the run gave its steps, hold()), and the hosts that answered it normally ("answered"). A host is recorded
    only when it refused the step outright: one that answered some of its requests (a portal that screens
    downloads but not its search) lets readers in, and the reader deals with the rest. A step that succeeded, or
    whose every check came from such a host, clears its entry; one that failed otherwise leaves it as it was,
    since its reader may have stopped before reaching the site."""
    held = held or {}
    met_or_held = step.get(FIELD) or []
    answered = set(step.get("answered") or [])
    held_urls = set(step.get("browser_check_held") or [])
    refused = set(hosts([u for u in met_or_held if u not in held_urls])) - answered
    held_hosts = set(hosts(list(held_urls)))
    if not refused and not held_hosts:
        if step.get("ok") or met_or_held:
            entry.pop(FIELD, None)
        return
    previous = entry.get(FIELD) or {}
    checked = {h: c for h, c in (previous.get("checked") or {}).items() if h in refused | held_hosts}
    runs = {h: n for h, n in (previous.get("runs") or {}).items() if h in checked}
    since = [previous["since"]] if previous.get("since") else []
    for host in held_hosts:
        # Held: not asked this run. A host first held for this step (another step met the check) takes the hold's
        # dates; the week runs from when a run last asked it.
        if host not in checked and host in held:
            checked[host] = held[host].get("checked_at") or at
            since.append(held[host].get("since") or at)
            runs[host] = max(runs.get(host, 0), RUNS_TO_HOLD)
    for host in refused:
        checked[host] = at
        runs[host] = runs.get(host, 0) + 1
    entry[FIELD] = {
        "since": min(since or [at]),
        "checked_at": max(checked.values()),
        "hosts": sorted(checked),
        "checked": dict(sorted(checked.items())),
        # The runs that asked each host and were refused, in a row (RUNS_TO_HOLD).
        "runs": dict(sorted(runs.items())),
        "urls": sorted(set(met_or_held))[:URLS_KEPT],
    }


def spread(town: str, host: str) -> timedelta:
    """How far this town's recheck of a host is moved, the same every week: up to SPREAD_HOURS either side."""
    digest = int(hashlib.sha256(f"{town}/{host}".encode()).hexdigest()[:8], 16)
    return timedelta(hours=digest % (2 * SPREAD_HOURS + 1) - SPREAD_HOURS)


def hold(checks: dict, now: datetime, town: str = "") -> dict:
    """The hosts not to ask in this run: {host: {"since", "checked_at", "until"}}, each about a week (RECHECK, moved
    by spread()) after a run last asked it. An entry that can't be read is left out, never stopping the run."""
    held: dict[str, dict] = {}
    for entry in checks.values():
        found = entry.get(FIELD) if isinstance(entry, dict) else None
        if not isinstance(found, dict):
            continue
        checked = found.get("checked") or {h: found.get("checked_at") for h in found.get("hosts", [])}
        runs = found.get("runs") or {}
        for host, at in checked.items():
            if not isinstance(runs.get(host), int) or runs[host] < RUNS_TO_HOLD:
                continue  # Refused once: asked again on the next run, as usual.
            try:
                asked = datetime.fromisoformat(at)
                if asked.tzinfo is None:
                    asked = asked.replace(tzinfo=now.tzinfo)
                until = asked + RECHECK + spread(town, host)
                if until <= now:
                    continue
            except (TypeError, ValueError):
                continue
            current = held.get(host)
            if current and current["until"] >= until.isoformat(timespec="seconds"):
                continue
            since = min(s for s in (found.get("since") or at, current and current["since"]) if s)
            held[host] = {"since": since, "checked_at": at, "until": until.isoformat(timespec="seconds")}
    return held


def prune(checks: dict, steps: set[str]) -> None:
    """Drop the browser check of a step the update no longer has (renamed or removed): nothing asks for it."""
    for name, entry in checks.items():
        if name not in steps and isinstance(entry, dict):
            entry.pop(FIELD, None)


# The data file each step's source keeps (the status file a [freshness] row names), or the start of its path,
# for a step that shares its file with another source.
STEP_FILES = {
    **{s.step: f"meetings/{s.source}_status.json" for s in meeting_sources.READERS},
    "Fetch meetings": "meetings/",
    "Fetch minutes": "meetings/",
    "Fetch 311 requests": "311/",
    "Fetch 311 requests from an open data portal": "311/",
}


def school_source(step: str) -> meeting_sources.MeetingSource | None:
    return next((s for s in meeting_sources.READERS if s.step == step and s.school), None)


def instead(config: dict, step: str, blocked: set[str]) -> str | None:
    """Where a school board's documents come from when the step's source stops them: the listing of another
    source of the town's that carries documents and isn't stopped, or None."""
    for source in meeting_sources.READERS:
        if (source.step != step and source.school and source.documents and source.table in config
                and source.step not in blocked):
            return source.listing
    return None


def since_date(config: dict, found: dict) -> str:
    """The day a check was first met, in the town's own time zone."""
    when = datetime.fromisoformat(found["since"])
    zone = (config.get("site") or {}).get("timezone")
    if zone and when.tzinfo is not None:
        when = when.astimezone(ZoneInfo(zone))
    return plain_date(when.date())


def reason(config: dict, step: str, found: dict, blocked: set[str]) -> str:
    """What the freshness row says: that the site no longer lets automated readers in, since when, and what that
    means for what's shown."""
    host = ", ".join(found.get("hosts", [])) or "?"
    since = since_date(config, found)
    school = school_source(step)
    if school:
        other = instead(config, step, blocked)
        if other:
            # Translators: why a source is behind. {source} is where the documents were read, such as "school
            # district's website", {host} a website, such as "www.example.org", {date} a date, and {listing} where
            # the documents come from instead, such as "school district's meeting portal".
            return _("the {source} ({host}) has not let automated readers in since {date}; school board documents "
                     "come from the {listing} instead").format(source=_(school.listing), host=host, date=since,
                                                                listing=_(other))
        # Translators: why a source is behind. {source} is where the documents were read, such as "school
        # district's website", {host} a website, such as "www.example.org", and {date} a date.
        return _("the {source} ({host}) has not let automated readers in since {date}, so new school board "
                 "documents aren't shown here").format(source=_(school.listing), host=host, date=since)
    # Translators: why a source is behind. {host} is a website, such as "www.example.org", and {date} a date.
    return _("the website ({host}) has not let automated readers in since {date}, so what it posts "
             "isn't updated here").format(host=host, date=since)


def label(step: str, found: dict) -> str:
    """A row's label for a step whose source has no [freshness] row of its own."""
    for source in meeting_sources.READERS:
        if source.step == step:
            # Translators: a data source on the Data status table. {listing} is where meetings are listed, such as
            # "school district's website".
            return _("Meetings on the {listing}").format(listing=_(source.listing))
    # Translators: a data source on the Data status table. {host} is a website, such as "www.example.org".
    return _("What this site reads from {host}").format(host=", ".join(found.get("hosts", [])) or "?")


def screening(found: dict) -> bool:
    """Whether a step's browser check is a site's screening, not a one-off: a host refused it on RUNS_TO_HOLD runs."""
    runs = found.get("runs") or {}
    return found.get("since") is not None and any(isinstance(n, int) and n >= RUNS_TO_HOLD for n in runs.values())


def annotate(rows: list[dict], config: dict, checks: dict, files: dict | None = None) -> list[dict]:
    """The freshness rows with each source a browser check stops marked (screening(): not after a single run's
    challenge): its own row (by the step's data file, STEP_FILES or `files`, a rhythm's) made behind, with the
    reason, or a row added for it (one for the steps that share a file and hosts, such as the city's meetings and
    minutes)."""
    files = {**STEP_FILES, **(files or {})}
    stopped = {name: entry[FIELD] for name, entry in checks.items()
               if isinstance(entry, dict) and isinstance(entry.get(FIELD), dict) and screening(entry[FIELD])}
    blocked = set(stopped)
    rows = list(rows)
    added = {}
    for step, found in sorted(stopped.items()):
        file = files.get(step)
        mark = {"stale": True, "behind": reason(config, step, found, blocked), FIELD: found}
        own = next((i for i, r in enumerate(rows) if file and not file.endswith("/") and r.get("file") == file), None)
        if own is not None:
            rows[own] = {**rows[own], **mark}
            continue
        key = (file or "", tuple(found.get("hosts", [])), mark["behind"])
        if key in added:
            continue
        added[key] = True
        # Nothing was updated: the row has no "last updated".
        rows.append({"label": label(step, found), "file": file or "", "updated_at": None, "max_days": None, **mark})
    return rows
