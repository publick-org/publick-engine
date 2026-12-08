"""Sources that answer with a browser check, kept as their own kind of failure.

A site that puts a browser check in front of its pages (Cloudflare's "Just a
moment...", pipeline/http.py is_browser_check) has decided not to let
automated readers in. Publick never works around one. That isn't a broken
reader or a moved page, and it doesn't fix itself on the next run, so it's
recorded as what it is:

- data/checks.json, the step's entry: "browser_check", {"since": the first run
  that met it, "checked_at": the last run that asked and met it, "hosts": the
  hosts, "urls": a few of the addresses}. It's cleared when the step next
  succeeds without meeting one (the site let the reader in again), or when the
  town no longer has the step's source.
- The run record (data/run.json, pipeline/network.py): "browser_checks", one
  entry per step, with the step's name and the same fields.
- The freshness row of the step's source (pipeline/freshness.py): "browser_check",
  the same fields, and a "behind" that says the site no longer lets automated
  readers in, and where the school board's documents come from instead, if
  anywhere. A page's "out of date" note and the Data status table say it.

A host that answered with one isn't asked again for RECHECK_DAYS: every step
of the town's run is given the hosts held (pipeline/update.py,
http.BROWSER_CHECK_HOLD_ENV), and a request to one raises BrowserCheck without
being sent. A week after a run last asked it, the next run asks once more, so a
check that's lifted is noticed within a week, and a source that stays behind
one costs the site one request a week. Nothing here is per town or per
platform: if 200 districts on one platform start screening, each town's step
records it on its first run, and from then on each asks its own host once a week.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import urlsplit

from pipeline import meeting_sources
from pipeline.i18n import _, plain_date

FIELD = "browser_check"
# How long a host that answered with a browser check isn't asked again.
RECHECK_DAYS = 7
# The addresses kept with a step's entry; its hosts are all kept.
URLS_KEPT = 5


def hosts(urls: list[str]) -> list[str]:
    return sorted({urlsplit(u).hostname or "" for u in urls} - {""})


def record(entry: dict, step: dict, at: str) -> None:
    """Update a step's checks.json entry from its result (pipeline/update.py run_step): its browser checks met
    ("browser_check", the addresses) and those held back without a request ("browser_check_held"). A step that
    succeeded with none clears it; one that failed otherwise leaves it as it was, since its reader may have
    stopped before reaching the site."""
    met_or_held = step.get(FIELD) or []
    if not met_or_held:
        if step.get("ok"):
            entry.pop(FIELD, None)
        return
    held = set(step.get("browser_check_held") or [])
    asked = [u for u in met_or_held if u not in held]
    previous = entry.get(FIELD) or {}
    entry[FIELD] = {
        "since": previous.get("since") or at,
        # A run whose every request was held back didn't ask: the week runs from the last that did.
        "checked_at": at if asked or not previous.get("checked_at") else previous["checked_at"],
        "hosts": sorted(set(previous.get("hosts", [])) | set(hosts(met_or_held))) if not asked
        else hosts(met_or_held),
        "urls": sorted(set(met_or_held))[:URLS_KEPT],
    }


def hold(checks: dict, now: datetime) -> dict:
    """The hosts not to ask in this run: {host: {"since", "until"}}, each RECHECK_DAYS after a run last asked it."""
    held: dict[str, dict] = {}
    for entry in checks.values():
        found = entry.get(FIELD) if isinstance(entry, dict) else None
        if not found or not found.get("checked_at"):
            continue
        until = datetime.fromisoformat(found["checked_at"]) + timedelta(days=RECHECK_DAYS)
        if until.tzinfo is None and now.tzinfo is not None:
            until = until.replace(tzinfo=now.tzinfo)
        if until <= now:
            continue
        for host in found.get("hosts", []):
            current = held.get(host)
            if not current or until.isoformat(timespec="seconds") > current["until"]:
                held[host] = {"since": min(found["since"], current["since"]) if current else found["since"],
                              "until": until.isoformat(timespec="seconds")}
    return held


def listed(checks: dict) -> list[dict]:
    """The steps a browser check stops, for the run record: {"step", "since", "checked_at", "hosts", "urls"}."""
    return [{"step": name, **entry[FIELD]} for name, entry in sorted(checks.items())
            if isinstance(entry, dict) and entry.get(FIELD)]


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


def reason(config: dict, step: str, found: dict, blocked: set[str]) -> str:
    """What the freshness row says: that the site no longer lets automated readers in, since when, and what that
    means for what's shown."""
    host = ", ".join(found.get("hosts", [])) or "?"
    since = plain_date(datetime.fromisoformat(found["since"]).date())
    school = school_source(step)
    if school:
        other = instead(config, step, blocked)
        if other:
            # Translators: why a source is behind. {host} is a website, such as
            # "www.example.org", {date} a date, and {listing} where the documents come from instead, such as
            # "school district's meeting portal".
            return _("the school district's website ({host}) has not let automated readers in since {date}; school "
                     "board documents come from the {listing} instead").format(host=host, date=since, listing=_(other))
        # Translators: why a source is behind. {host} is a website, such as "www.example.org", and {date} a date.
        return _("the school district's website ({host}) has not let automated readers in since {date}, so new "
                 "school board documents aren't shown here").format(host=host, date=since)
    # Translators: why a source is behind. {host} is a website, such as "www.example.org", and {date} a date.
    return _("the website ({host}) has not let automated readers in since {date}, so what it posts "
             "isn't updated here").format(host=host, date=since)


def label(step: str) -> str:
    """A row's label for a step whose source has no [freshness] row of its own."""
    for source in meeting_sources.READERS:
        if source.step == step:
            # Translators: a data source on the Data status table. {listing} is where meetings are listed, such as
            # "school district's website".
            return _("Meetings on the {listing}").format(listing=_(source.listing))
    return step


def annotate(rows: list[dict], config: dict, checks: dict, files: dict | None = None) -> list[dict]:
    """The freshness rows with each source a browser check stops marked: its own row (by the step's data file,
    STEP_FILES or `files`, a rhythm's) made behind, with the reason, or a row added for it."""
    files = {**STEP_FILES, **(files or {})}
    stopped = {name: entry[FIELD] for name, entry in checks.items() if isinstance(entry, dict) and entry.get(FIELD)}
    blocked = set(stopped)
    rows = list(rows)
    for step, found in sorted(stopped.items()):
        file = files.get(step)
        mark = {"stale": True, "behind": reason(config, step, found, blocked), FIELD: found}
        own = next((i for i, r in enumerate(rows) if file and not file.endswith("/") and r.get("file") == file), None)
        if own is not None:
            rows[own] = {**rows[own], **mark}
        else:
            rows.append({"label": label(step), "file": file or "", "updated_at": found.get("checked_at"),
                         "max_days": None, **mark})
    return rows
