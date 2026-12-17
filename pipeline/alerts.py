"""What broke across the network: the daily alert's towns grouped by cause, not by symptom.

pipeline/network.py's behind lists each town that needs attention with what its last run says went wrong:
one line per town. When one platform's sites all start answering with a browser check, that's a line for
every town it hosts, each reading "School Committee (district website) behind", mixed in with a city budget
that's due. This module reads the same run records (towns/*/data/run.json) and the towns' configs, and
groups their problems by cause: the platform or reader of the source, and the kind of error.

A cause's key is "<subject>|<kind>". The subject is the source's platform, when it's known: a `platform`
key on the source's config table, which wins; the reader's own (meeting_sources.MeetingSource.platform,
meeting_sources.CITY_READERS); or the platform its hosts were last seen on, kept in the run record
(platforms, pipeline/platforms.py), for a reader of any site whose site now shows nothing of it (a browser
check); else its reader (the update step, or the config table). The kind is what went wrong: a browser check, an HTTP status, a
timeout, a reader error, nothing new, a figure due, and so on (KINDS). The update step's error_kind
(pipeline/update.py) gives it for a fetch; a record from before that field is read from its error's words.

A failed fetch names its source by the addresses it was refused at (the step's browser_check, network_block
and fetch_errors): the config table holding a URL on that host is the source, whichever step met it. So a
School Committee's page refused to both its documents' reader and its schedule's counts once for the town.
A source that's behind because its step failed this run isn't counted again as "nothing new".

Each cause has a severity (SEVERITY): a source failing for PLATFORM_TOWNS or more towns of one subject at
once comes first, then a town's meetings source, a single document source, checks that need a person's eye,
and figures due.

Since when: each town's run record keeps the problems its runs found and when each was first found
(problems_since, updated by each fetching run: since_map()). A problem not in the town's last record is
taken to have started at its last good update (failures and sources behind) or at its last run. A cause is
new when every town's problem started within NEW_HOURS, worse when some did and others are older, and
ongoing otherwise; a failure ongoing for ESCALATE_DAYS or more, its line says so. A figure due or a check
waiting for a person (CALM) is slow by nature: never escalated or worse, and its line is never bold. Nothing here grows with the
network but the run records themselves: one pass over them, no requests, and the text is capped
(MAX_CAUSES lines, NAMED_TOWNS towns a line) with the rest counted.

A vendor that refuses the reader for every town on its platform is a known block, kept in the network's own file
(read_blocks()): its causes, and the towns they alone hold up, are listed apart ("Blocked by a vendor, waiting",
blocked_text()), so "What broke" and the table are what's newly or still broken, and reach none when nothing is.

Standard library only, as pipeline/network.py: the network's alert job runs without the engine's packages.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from pipeline import meeting_sources

# Hours within which a problem first found counts as new.
NEW_HOURS = 24
# Days ongoing after which a cause's line says it's still broken.
ESCALATE_DAYS = 3
# Towns with one subject's sources failing the same way before it's a platform's failure (severity 1).
PLATFORM_TOWNS = 3
# Cause lines in the issue, and towns named on each; the rest are counted.
MAX_CAUSES = 10
NAMED_TOWNS = 3

# Severity, most urgent first.
PLATFORM, MEETINGS, DOCUMENT, REVIEW, FIGURE = 1, 2, 3, 4, 5
# Severities that are slow by nature (a figure due, a check waiting for a person): never escalated, and never
# called worse, so a bold line is always something failing.
CALM = (REVIEW, FIGURE)
SEVERITY = {PLATFORM: "a reader failing for several towns at once", MEETINGS: "a town's meetings source",
            DOCUMENT: "a single source", REVIEW: "needs a person's eye", FIGURE: "figures due"}

# The kinds of error, and how a line words each.
KINDS = {
    "browser_check": "answered with a browser check",
    "network_block": "refused by a bot manager or network block",
    "http": "HTTP error",
    "timeout": "timed out",
    "connection": "couldn't connect",
    "vendor_busy": "not asked: other towns had every turn at its vendor (pipeline/http.py VENDOR_GATE_ENV)",
    "gate_error": "not asked: the vendor gate failed (pipeline/http.py VENDOR_GATE_ENV)",
    "reader_error": "failed without an HTTP error (a reader or parse error)",
    "documents_missing": "lists meetings but none of their documents (has the page changed?)",
    "downloads_failing": "its files stopped downloading (a sign-in page, or files moved or gone?)",
    "no_new_items": "nothing new within its allowed age",
    "summaries_waiting": "new documents waiting for a summary",
    "checks_failing": "figure checks keep failing",
    "figure_due": "figure due",
    "officials_due": "officials list due a check",
    "site_failed": "site not built, checked or published",
    "no_meetings": "no meetings ever fetched",
    "correction": "no longer shown, to check again",
    "agenda_actions": "taken away or given oddly, to check",
    "filed_by_title": "a jump in those filed by their title, to check",
    "library_names": "names not read, pages without a library, boards failing, or folders not read, to check",
    "count_error": "couldn't be counted",
    "read_failures": "a jump in documents that couldn't be read, to check",
    "reader_errors": "errors on every run for a week or more, to check",
    "rejected_links": "a jump in links left out of a calendar feed, to check",
    "past_waiting": "past agendas waiting to be read, and not going down",
    "statewide": "statewide checks failing",
    "refused": "refused",
    "no_run": "no run yet",
    "not_launched": "not published yet: its data hasn't passed the launch check",
    "first_fetches_stopped": "first fetches stopped",
    "first_fetches_stuck": "first fetches stuck: no run ended in a day",
    "first_fetches_not_started": "first fetches not started",
    "first_fetches_unread": "first fetches' state couldn't be read",
    "unread_record": "run record couldn't be read from the town data bucket",
    "governing_body_unmatched": "matches no board in the town's listings, so no meeting leads its home page",
    "alerts_send": "not sent to the town's readers: the last send failed, or none was tried lately",
    "newer_format": "saved by a newer engine than this one, which refuses to run on it",
}
# How a line of the alert's table begins for a data file in a format newer than the engine's (network.newer_formats()).
NEWER_FORMAT_PREFIX = "data format: "
# Kinds that are a source failing: they can be a platform's failure.
FAILURES = {"browser_check", "network_block", "documents_missing", "downloads_failing", "http", "timeout", "connection",
            "reader_error", "no_new_items", "vendor_busy", "gate_error"}
# Kinds that, for PLATFORM_TOWNS towns of one platform or reader at once, are that reader failing (severity 1).
PLATFORM_KINDS = {"browser_check", "network_block", "documents_missing", "downloads_failing", "http", "timeout", "connection",
                  "reader_error"}
# Kinds that keep a town from a good update, so they're taken to have started at its last one when its
# record doesn't say (since_map()); the rest (checks to make) at the run that found them.
NOT_GOOD = FAILURES | {"summaries_waiting", "figure_due", "officials_due", "site_failed", "no_good_update"}
# How a line names what a check to make is about.
REVIEWED = {"correction": "Corrections", "agenda_actions": "Agenda item actions", "filed_by_title": "Listings",
            "count_error": "Watched counts", "library_names": "Document libraries", "read_failures": "Documents read",
            "reader_errors": "Readers' errors", "rejected_links": "Calendar feeds' links"}
# How a line names what a calendar's waiting past agendas are about.
PAST_AGENDAS = "Past agendas"
# Days a reader's runs have had errors, one after another (its status's errors_since, kept in the run record's
# documents, pipeline/document_gaps.py), before the alert asks a person to look: past a week, a file or page that
# fails on every run, not one that failed once and is tried again (pipeline/revize.py RETRY_GIVEN_UP_DAYS).
ERROR_DAYS = 7
# Days a calendar's past agendas waiting to be read (meetings/status.json past_waiting) may stay above zero without
# going below the fewest it had in that time before the alert names it (calendar_findings()): a run asks for up to its
# limit, newest first, so a backlog that's read goes down run after run, and a new town's first one shrinks each day.
PAST_WAITING_DAYS = 3
# The kinds of problem that list a town in the daily alert on their own, whatever its last update
# (listed_alone(), pipeline/network.py behind()): each says something's wrong while the town's update is still good.
LISTED_ALONE = ("documents_missing", "downloads_failing", "reader_errors", "rejected_links", "past_waiting")
# The kinds of refusal a step's result lists the addresses of, each under its own name (pipeline/browser_checks.py).
REFUSALS = ("browser_check", "network_block")
# The steps that put the site up.
SITE_STEPS = ("Build site", "Check site", "Publish site", "Check live site")
# The update steps that read a town's own meetings listings, and the freshness file they keep.
MEETINGS_STEP = "Fetch meetings"
MEETINGS_FILE = "meetings/status.json"


def kind_of(step: dict) -> tuple[str, int | None]:
    """A failed update step's kind of error and HTTP status: its error_kind and error_status
    (pipeline/update.py), or for an older record, what its error's words say."""
    if step.get("error_kind"):
        return step["error_kind"], step.get("error_status")
    error = step.get("error") or ""
    if step.get("browser_check") or error.startswith("answered with a browser check"):
        return "browser_check", None
    if step.get("network_block") or error.startswith("refused by a bot manager"):
        return "network_block", None
    if error.startswith("stopped after"):
        return "timeout", None
    return "reader_error", None


def kind_text(kind: str, status: int | None = None) -> str:
    text = KINDS.get(kind, kind.replace("_", " "))
    if kind == "http" and status:
        return f"HTTP {status}"
    return f"{text} (HTTP {status})" if status else text


def source_tables(config: dict) -> dict[str, dict]:
    """The town's meeting source tables by name: [meetings] tables ("meetings.civicclerk") and each
    [<source>_meetings]."""
    meetings = config.get("meetings") if isinstance(config.get("meetings"), dict) else {}
    tables = {f"meetings.{k}": v for k, v in meetings.items()
              if isinstance(v, dict) and k in meeting_sources.CITY_READERS}
    tables.update({t: config[t] for t in meeting_sources.TABLES if isinstance(config.get(t), dict)})
    return tables


def urls_in(value) -> list[str]:
    if isinstance(value, str):
        return [value] if value.startswith(("http://", "https://")) else []
    if isinstance(value, dict):
        return [u for v in value.values() for u in urls_in(v)]
    if isinstance(value, list):
        return [u for v in value for u in urls_in(v)]
    return []


def hosts(config: dict) -> dict[str, list[str]]:
    """Each host the town's meeting sources read, and the tables whose URLs are on it."""
    found: dict[str, list[str]] = {}
    for name, table in source_tables(config).items():
        for url in urls_in(table):
            host = urlsplit(url).netloc.lower()
            if host and name not in found.setdefault(host, []):
                found[host].append(name)
    return found


def platform(config: dict, table: str, seen: dict | None = None) -> str | None:
    """A source table's platform: its config's platform key, which wins; else its reader's; else the one its
    hosts were last seen on (seen: the run record's platforms, pipeline/platforms.py)."""
    settings = source_tables(config).get(table) or {}
    if isinstance(settings.get("platform"), str) and settings["platform"].strip():
        return settings["platform"].strip()
    if table.startswith("meetings."):
        own = meeting_sources.CITY_READERS.get(table.split(".", 1)[1])
    else:
        source = meeting_sources.BY_SOURCE.get(meeting_sources.source_of_table(table))
        own = source.platform if source else None
    if own:
        return own
    found = {seen[h] for h in {urlsplit(u).netloc.lower() for u in urls_in(settings)} if h in (seen or {})}
    return found.pop() if len(found) == 1 else None


def reader(table: str, config: dict | None = None) -> str:
    """How a line names a source table's reader when its platform isn't known: by where it lists meetings, for the
    town's table (a city's own [page_meetings], school = false, is the "city's website", not a school district's)."""
    if table.startswith("meetings."):
        return f"[{table}] reader"
    source = meeting_sources.BY_SOURCE.get(meeting_sources.source_of_table(table))
    return f"{source.listing_in((config or {}).get(table))} ([{table}] reader)" if source else f"[{table}]"


def reader_key(table: str, config: dict | None = None) -> str:
    """The key a table's reader is grouped by across towns: a city's own table's apart from a school district's,
    since the line names them differently."""
    source = meeting_sources.BY_SOURCE.get(meeting_sources.source_of_table(table))
    city = source is not None and source.school and not source.is_school((config or {}).get(table))
    return f"reader:{table}" + (":city" if city else "")


def subject(config: dict, tables: list[str], step: str, seen: dict | None = None) -> tuple[str, str]:
    """(key, words) for what failed: the platform its tables share, else the one table's reader, else the step."""
    names = {platform(config, t, seen) for t in tables}
    if len(names) == 1 and None not in names:
        name = names.pop()
        return f"platform:{name.lower()}", name
    if len(tables) == 1:
        return reader_key(tables[0], config), reader(tables[0], config)
    return f"step:{step}", step


def noted_sources(config: dict, step: dict) -> list[dict]:
    """The sources a failed step noted it couldn't read (its failed_sources, pipeline/update.py), each with its own
    kind of error and HTTP status, those whose table the town's config has: a [<source>_meetings] table, or a
    [meetings] reader's. A note without a kind (none should be) takes the step's."""
    meetings = config.get("meetings") if isinstance(config.get("meetings"), dict) else {}
    found: dict[str, dict] = {}
    for noted in step.get("failed_sources") or []:
        table = noted.get("table") if isinstance(noted, dict) else None
        if not isinstance(table, str) or table in found:
            continue
        reader = table.split(".", 1)[1] if table.startswith("meetings.") else None
        if table in config if reader is None else reader in meetings and reader in meeting_sources.CITY_READERS:
            kind, status = (noted["kind"], noted.get("status")) if noted.get("kind") else kind_of(step)
            found[table] = {"table": table, "name": noted.get("name") or table, "kind": kind, "status": status}
    return list(found.values())


def unnoted_causes(config: dict, step: dict, noted: list[dict]) -> list[tuple[list[str], str, int | None]]:
    """For a step that noted the sources it couldn't read, what else failed it, its notes can't account for:
    (tables, kind, HTTP status) for each. A request that failed outside a source (a meeting's own page) doesn't
    fail the step, so it isn't a cause here.
    - The step stopped at its time limit: the source being read then noted nothing. The calendars are read one
      after another, so it's none that noted a failure: the tables the step's fallback names, less those
      (step_tables()), else the step itself. A request's own timeout, noted by its source, is not this.
    - Browser checks (and network blocks, each kind on its own) met on hosts no failed source noted one for. One
      on a host no table's URL is on (a reader whose config names no address) is accounted for by any source that
      noted one of its kind."""
    error = step.get("error") or ""
    done = {n["table"] for n in noted}
    found = []
    if "stopped after" in error:
        fallback = step_tables(config, {**step, **{k: [] for k in REFUSALS}, "fetch_errors": []})
        found.append(([t for t in fallback if t not in done], "timeout", None))
    by_host = hosts(config)
    for kind in REFUSALS:
        checked = {n["table"] for n in noted if n["kind"] == kind}
        rest: list[str] = []
        unmapped = False
        for url in step.get(kind) or []:
            tables = by_host.get(urlsplit(url).netloc.lower(), [])
            if tables and not set(tables) & checked:
                rest.extend(t for t in tables if t not in rest)
            elif not tables and not checked:
                unmapped = True
        if rest or unmapped:
            others = {k: [] for k in REFUSALS if k != kind}
            tables = rest or [t for t in step_tables(config, {**step, **others, "fetch_errors": []}) if t not in done]
            status = step.get("error_status") if step.get("error_kind") == kind else None
            found.append((tables, kind, status))
    return found


def step_tables(config: dict, step: dict) -> list[str]:
    """The source tables a failed step's refused addresses are on; else the reader's own table; else, for the
    city's meetings, its one [meetings] reader."""
    urls = [u for k in REFUSALS for u in step.get(k) or []] + [e.get("url", "") for e in step.get("fetch_errors") or []]
    by_host = hosts(config)
    tables: list[str] = []
    for url in urls:
        for table in by_host.get(urlsplit(url).netloc.lower(), []):
            if table not in tables:
                tables.append(table)
    own = [s.table for s in meeting_sources.READERS if s.step == step["name"] and s.table in config]
    if step["name"] == MEETINGS_STEP:
        # The city's listings, and the sources read with them (a calendar feed, a schedule).
        own = [t for t in source_tables(config) if t.startswith("meetings.")
               or meeting_sources.BY_SOURCE.get(meeting_sources.source_of_table(t), meeting_sources.SOURCES[0]).module is None]
    # A host more than one table reads (a district's page and its schedule): the tables this step reads.
    if tables:
        return [t for t in tables if t in own] or tables
    if step["name"] == MEETINGS_STEP:
        city = [t for t in own if t.startswith("meetings.")]
        return city if len(city) == 1 else []
    return own


def row_tables(config: dict, row: dict) -> list[str]:
    """The source table a freshness row is for: meetings/<source>_status.json is [<source>_meetings]'s, and
    meetings/status.json the city's listings'."""
    file = row.get("file") or ""
    if file == MEETINGS_FILE:
        city = [t for t in source_tables(config) if t.startswith("meetings.")]
        return city if len(city) == 1 else []
    source = meeting_sources.source_of_status_file(file.removeprefix("meetings/")) if file.startswith("meetings/") else None
    if source:
        table = meeting_sources.table_of(source)
        return [table] if table in config else []
    return []


def problem(key: str, words: str, kind: str, severity: int, detail: str, status: int | None = None,
            subject_words: str | None = None) -> dict:
    return {"key": key, "subject": subject_words or words, "kind": kind, "status": status, "severity": severity,
            "detail": detail, "failure": kind in PLATFORM_KINDS and key.startswith(("platform:", "reader:")),
            "not_good": kind in NOT_GOOD}


def town_problems(record: dict, config: dict, watched: list[str] | None = None) -> list[dict]:
    """What a town's run record says went wrong, one problem a cause (a cause found twice, once): each with its
    cause's key, subject, kind, severity, and the town's own detail. watched: the network's words for the
    record's watched counts (network.watched_problems()), each a problem to check."""
    found: dict[str, dict] = {}
    seen = record.get("platforms") if isinstance(record.get("platforms"), dict) else {}

    def add(p: dict) -> None:
        found.setdefault(p["key"], p)

    failed_steps = [s for s in (record.get("update") or {}).get("steps") or [] if not s.get("ok", True)]
    failed_tables: set[str] = set()
    failed_names = {s["name"] for s in failed_steps}
    for step in failed_steps:
        kind, status = kind_of(step)
        # The sources the step noted it couldn't read are a cause each, by their own kind of error: one source
        # failing beside another is still its own platform's or reader's.
        noted = noted_sources(config, step)
        for source in noted:
            failed_tables.add(source["table"])
            key, words = subject(config, [source["table"]], step["name"], seen)
            meetings = step["name"] == MEETINGS_STEP or source["table"].startswith("meetings.")
            add(problem(f"{key}|{source['kind']}", words, source["kind"], MEETINGS if meetings else DOCUMENT,
                        f"{step['name']}: {source['name']}: {kind_text(source['kind'], source['status'])}",
                        source["status"]))
        # The step's own kind and status (kind_of() above), read before the loop rebinds them.
        for tables, kind, status in (unnoted_causes(config, step, noted) if noted  # noqa: B020
                                     else [(step_tables(config, step), kind, status)]):
            failed_tables.update(tables)
            key, words = subject(config, tables, step["name"], seen)
            meetings = step["name"] == MEETINGS_STEP or any(t.startswith("meetings.") for t in tables)
            add(problem(f"{key}|{kind}", words, kind, MEETINGS if meetings else DOCUMENT,
                        f"{step['name']}: {step.get('error') or 'failed'}", status))
    for step in record.get("steps") or []:
        if not step.get("ok", True) and step["name"] in SITE_STEPS:
            add(problem(f"step:{step['name']}|site_failed", step["name"], "site_failed", MEETINGS, step["name"]))
        elif not step.get("ok", True) and step["name"] == "Fetch new data" and not failed_steps:
            add(problem("step:Fetch new data|reader_error", "Fetch new data", "reader_error", MEETINGS, step["name"]))
    refused_hosts = {urlsplit(u).netloc.lower() for s in failed_steps for k in REFUSALS for u in s.get(k) or []
                     if isinstance(u, str)}
    for row in record.get("sources") or []:
        if not row.get("stale"):
            continue
        label = row.get("label") or row.get("file") or "a source"
        tables = row_tables(config, row)
        file = row.get("file") or ""
        refusal = next((k for k in REFUSALS if isinstance(row.get(k), dict)), None)
        if refusal and not tables and file != MEETINGS_FILE:
            # A row pipeline/browser_checks.py added for a refused host no source's own row stands for ("What this
            # site reads from <host>", its file a step's folder, "meetings/", or none): the refusal, by the tables
            # on its hosts, not a figure due or nothing new.
            refused = refusal_problem(config, row, refusal, label, failed_tables, refused_hosts, seen)
            if refused:
                add(refused)
            continue
        if file == "summaries":
            add(problem("summaries|summaries_waiting", "Meeting summaries", "summaries_waiting", MEETINGS,
                        f"{label} behind"))
        elif file == "config":
            add(problem("officials|officials_due", label, "officials_due", REVIEW, f"{label} behind"))
        elif tables or file.startswith("meetings/"):
            if failed_tables.intersection(tables) or (file == MEETINGS_FILE and MEETINGS_STEP in failed_names):
                continue  # behind because its step failed: that's its cause
            key, words = subject(config, tables, label, seen)
            add(problem(f"{key}|no_new_items", words, "no_new_items",
                        MEETINGS if file == MEETINGS_FILE else DOCUMENT, f"{label} behind"))
        elif "cadence" in row or row.get("max_days") is None:
            # A figure: grouped by its file (finance/budget.json), whatever each town's label for it.
            add(problem(f"figure:{file}|figure_due", label, "figure_due", FIGURE,
                        f"{label}: {row.get('behind') or 'behind'}"))
        else:
            add(problem(f"file:{file}|no_new_items", label, "no_new_items", DOCUMENT, f"{label} behind"))
    documents = record.get("documents") if isinstance(record.get("documents"), dict) else {}
    for name, finding in reader_findings(documents.get("downloads"), "failing"):
        # The step that judged it failed with this kind too, noting its source: that's the same cause, added above.
        file = f"meetings/{name}.json"
        tables = row_tables(config, {"file": file})
        key, words = subject(config, tables, name, seen) if tables else (f"file:{file}", name)
        add(problem(f"{key}|downloads_failing", words, "downloads_failing", MEETINGS if file == MEETINGS_FILE else DOCUMENT,
                    f"{name}: {finding.get('files')} files given up since {finding.get('since')}"))
    errors = reader_errors(documents.get("reader_errors"), (record.get("finished_at") or "")[:10])
    if errors:
        add(problem("reader_errors|reader_errors", REVIEWED["reader_errors"], "reader_errors", REVIEW, "; ".join(errors)))
    findings: dict[str, list[str]] = {}
    for kind, detail in calendar_findings(record):
        findings.setdefault(kind, []).append(detail)
    if findings.get("rejected_links"):
        add(problem("rejected_links|rejected_links", REVIEWED["rejected_links"], "rejected_links", REVIEW,
                    "; ".join(findings["rejected_links"])))
    if findings.get("past_waiting"):
        # Agendas the site doesn't have, and each a day nearer leaving the window they're read in: a source falling
        # behind, not a check to make.
        add(problem("past_waiting|past_waiting", PAST_AGENDAS, "past_waiting", DOCUMENT, "; ".join(findings["past_waiting"])))
    for label in record.get("failing") or []:
        add(problem(f"figure:{label}|checks_failing", label, "checks_failing", DOCUMENT, f"{label}: checks failing"))
    corrections = record.get("corrections") or []
    if corrections:
        add(problem("corrections|correction", REVIEWED["correction"], "correction", REVIEW,
                    f"{len(corrections)} not shown: {corrections[0]}"))
    governing = governing_text(record.get("governing_body"))
    if governing:
        add(problem("governing_body|governing_body_unmatched", "Governing body", "governing_body_unmatched", REVIEW,
                    governing))
    for text in watched or []:
        kind = ("agenda_actions" if text.startswith("agenda item actions") else
                "count_error" if text.startswith("couldn't count") else
                "library_names" if text.startswith("document libraries") else
                "read_failures" if text.startswith("documents read") else "filed_by_title")
        add(problem(f"{kind}|{kind}", REVIEWED[kind], kind, REVIEW, text))
    return list(found.values())


def refusal_problem(config: dict, row: dict, refusal: str, label: str, failed_tables: set[str],
                    refused_hosts: set[str], seen: dict) -> dict | None:
    """The problem of a freshness row added for a refused host (pipeline/browser_checks.py annotate()), or None when a
    failed step already accounts for it: its hosts are a failed source's, or a failed step was refused there. Else
    it's grouped as a failure would be: by the platform of the tables on its hosts, or that the hosts were last seen
    on, else by the hosts themselves."""
    on = sorted({h.lower() for h in (row[refusal].get("hosts") or []) if isinstance(h, str) and h})
    by_host = hosts(config)
    tables = list(dict.fromkeys(t for h in on for t in by_host.get(h, [])))
    if failed_tables.intersection(tables) or refused_hosts.intersection(on):
        return None
    if tables:
        key, words = subject(config, tables, label, seen)
    else:
        names = {seen[h] for h in on if h in (seen or {})}
        key, words = ((f"platform:{next(iter(names)).lower()}", next(iter(names))) if len(names) == 1
                      else (f"host:{','.join(on) or '?'}", label))
    meetings = any(t.startswith("meetings.") for t in tables)
    return problem(f"{key}|{refusal}", words, refusal, MEETINGS if meetings else DOCUMENT, f"{label} behind")


def reader_findings(readers, field: str) -> list[tuple[str, dict]]:
    """(status file's name, its finding) for each reader in the run record's documents (pipeline/document_gaps.py
    readers_health()) whose field holds one; none from a record without them."""
    if not isinstance(readers, dict):
        return []
    return [(name, r[field]) for name, r in sorted(readers.items()) if isinstance(r, dict) and isinstance(r.get(field), dict)]


def reader_errors(readers, day: str) -> list[str]:
    """What the alert says of the readers whose runs have had errors on every run for ERROR_DAYS or more by day (the
    record's), from the run record's documents' reader_errors: none from a record without them, or without a day."""
    try:
        today = datetime.fromisoformat(day).date()
    except ValueError:
        return []
    found = []
    for name, r in sorted(readers.items()) if isinstance(readers, dict) else ():
        since = r.get("since") if isinstance(r, dict) else None
        try:
            days = (today - datetime.fromisoformat(since).date()).days if isinstance(since, str) else -1
        except ValueError:
            continue
        if days >= ERROR_DAYS:
            found.append(f"{name}: {r.get('errors')} errors in its last run, and errors on every run since {since}")
    return found


def calendar_findings(record: dict) -> list[tuple[str, str]]:
    """(kind, the town's detail) for each of its calendars whose counts in the run record (calendar_feeds,
    pipeline/network.py calendar_feeds()) say to look: links left out for a reason (rejected_links) that jumped above
    the count before (a baseline kept below the count while the jump lasts), and past agendas waiting (past_waiting)
    that haven't gone below the fewest they were for PAST_WAITING_DAYS by the record's run. None from a record
    without them."""
    feeds = record.get("calendar_feeds")
    if not isinstance(feeds, dict):
        return []
    at = parse(record.get("finished_at"))
    found = []
    for name, feed in sorted(feeds.items()):
        if not isinstance(feed, dict):
            continue
        rejected = feed.get("rejected") if isinstance(feed.get("rejected"), dict) else {}
        jumps = [f"{why} {r['baseline']} to {r['count']}" for why, r in sorted(rejected.items())
                 if isinstance(r, dict) and isinstance(r.get("count"), int) and isinstance(r.get("baseline"), int)
                 and r["count"] > r["baseline"]]
        if jumps:
            found.append(("rejected_links", f"{name}: links left out, by reason: {', '.join(jumps)}, of "
                                            f"{feed.get('listed', 0)} listings"))
        waiting, low, since = feed.get("past_waiting"), feed.get("past_low"), parse(feed.get("past_low_since"))
        if (isinstance(waiting, int) and waiting > 0 and isinstance(low, int) and at and since
                and at - since >= timedelta(days=PAST_WAITING_DAYS)):
            found.append(("past_waiting", f"{name}: {waiting} past agendas waiting to be read, none fewer than {low} "
                                          f"since {since.date()}"))
    return found


def listed_alone(record: dict) -> list[str]:
    """What in a town's run record lists it in the daily alert even when its update is good (pipeline/network.py
    behind()), as the alert's table words it, by kind (LISTED_ALONE): a source whose documents went missing, or
    whose files stopped downloading (an update step that failed with that kind, of its own or a source it noted, or
    a reader's finding in the record's documents); readers whose runs have had errors on every run for ERROR_DAYS
    (reader_errors()); and its calendars' findings (calendar_findings())."""
    found: list[str] = []
    kinds: set[str] = set()
    for step in (record.get("update") or {}).get("steps") or []:
        if step.get("ok", True):
            continue
        noted = [n for n in step.get("failed_sources") or [] if isinstance(n, dict) and n.get("kind") in LISTED_ALONE]
        for n in noted:
            kinds.add(n["kind"])
            found.append(f"{step['name']}: {n.get('name') or n.get('table')}: {kind_text(n['kind'])}")
        if not noted and step.get("error_kind") in LISTED_ALONE:
            kinds.add(step["error_kind"])
            found.append(f"{step['name']}: {kind_text(step['error_kind'])}")
    documents = record.get("documents") if isinstance(record.get("documents"), dict) else {}
    if "downloads_failing" not in kinds:
        # A reader's finding with no failed step naming it, from its status: the same cause.
        found += [f"{name}: {finding.get('files')} files given up since {finding.get('since')}"
                  for name, finding in reader_findings(documents.get("downloads"), "failing")]
    found += [f"reader errors: {e}" for e in reader_errors(documents.get("reader_errors"), (record.get("finished_at") or "")[:10])]
    found += [detail for _, detail in calendar_findings(record)]
    return [f.replace("|", "\\|") for f in found]


def governing_text(result: dict | None) -> str | None:
    """What the alert says of a town whose governing body matches no board its meetings are listed under (its run
    record's "governing_body", pipeline/governing_check.py), with the boards closest to one; None when it matches
    or wasn't checked."""
    if not isinstance(result, dict) or result.get("matched", True):
        return None
    where = "[meetings] governing_body" if result.get("configured") else "the default; [meetings] governing_body unset"
    near = ", ".join(f"{c['board']} ({c['meetings']})" for c in result.get("closest") or [])
    return (f"{result.get('governing_body', 'The governing body')} ({where}) matches no board listed since "
            f"{result.get('since', 'lately')}"
            + (f"; closest: {near}" if near else ""))


def since_map(problems: list[dict], previous: dict | None, at: str, last_good: str | None) -> dict[str, str]:
    """When each of a town's problems was first found, for its run record: kept from the last record's
    (previous: its problems_since), else this run (at). A record from before problems_since (previous None) can't
    say: one that keeps the town from a good update (NOT_GOOD) is taken to have started at its last one, and
    anything else at this run. A problem that's gone is dropped, so one that comes back is new again."""
    good, now = parse(last_good), parse(at)
    fallback = last_good if previous is None and good and now and good < now else at
    return {p["key"]: (previous or {}).get(p["key"]) or (fallback if p.get("not_good") else at) for p in problems}


def parse(stamp: str | None) -> datetime | None:
    """A timestamp, or None for one missing or unreadable (a record's, which shouldn't stop the alert)."""
    try:
        when = datetime.fromisoformat(stamp) if isinstance(stamp, str) and stamp else None
    except ValueError:
        return None
    return when if when is None or when.tzinfo else when.replace(tzinfo=timezone.utc)


def causes(towns: list[dict], at: datetime | None = None) -> list[dict]:
    """The causes behind the towns' problems, most urgent first. towns: {"folder", "problems": town_problems(),
    "since": since_map(), "dated": the keys whose since is known, when not all are (a record from before
    problems_since dates a check to make by the run that found it: "or before", and never new), "listed_after":
    when a problem that keeps the town from a good update first put it in the alert (its last good update and the
    alert's hours), so a failure is new on the day it's first listed, not the day it began}. Each cause: its key, subject,
    kind, severity, every town, since (its earliest town's), days open, and whether it's new, worse, or ongoing
    (new_towns: the towns it reached within NEW_HOURS), and whether it's escalated."""
    at = at or datetime.now(timezone.utc)
    recent = at - timedelta(hours=NEW_HOURS)
    grouped: dict[str, dict] = {}
    for town in towns:
        for p in town["problems"]:
            started = parse((town.get("since") or {}).get(p["key"])) or at
            listed = max(started, parse(town.get("listed_after")) or started) if p.get("not_good") else started
            cause = grouped.setdefault(p["key"], {"key": p["key"], "subjects": Counter(), "kind": p["kind"],
                                                  "statuses": Counter(), "severity": p["severity"],
                                                  "failure": p["failure"], "towns": {}})
            cause["subjects"][p["subject"]] += 1
            if p.get("status"):
                cause["statuses"][p["status"]] += 1
            cause["severity"] = min(cause["severity"], p["severity"])
            cause["towns"][town["folder"]] = {"since": started, "listed": listed, "detail": p["detail"],
                                              "known": town.get("dated") is None or p["key"] in town["dated"]}
    result = []
    for cause in grouped.values():
        towns_since = cause["towns"]
        severity = cause["severity"]
        if cause["failure"] and len(towns_since) >= PLATFORM_TOWNS:  # a platform's or reader's requests failing
            severity = PLATFORM
        since = min(t["since"] for t in towns_since.values())
        new_towns = sorted(name for name, t in towns_since.items() if t["listed"] >= recent and t["known"])
        new = len(new_towns) == len(towns_since)
        worse = bool(new_towns) and not new and severity not in CALM
        days = max((at - since).days, 0)
        status = cause["statuses"].most_common(1)[0][0] if cause["statuses"] else None
        names = sorted(towns_since, key=lambda n: (towns_since[n]["since"], n))
        result.append({
            "key": cause["key"], "subject": cause["subjects"].most_common(1)[0][0], "kind": cause["kind"],
            "kind_text": kind_text(cause["kind"], status), "status": status,
            "severity": severity, "severity_text": SEVERITY[severity],
            "towns": names, "town_count": len(names), "new_towns": new_towns,
            "since": since.isoformat(timespec="seconds"), "days_open": days,
            "since_known": all(t["known"] for t in towns_since.values()),
            "new": new, "worse": worse, "ongoing": not new_towns,
            "escalated": not new_towns and days >= ESCALATE_DAYS and severity not in CALM,
            "details": {n: towns_since[n]["detail"] for n in names},
        })
    result.sort(key=lambda c: (c["severity"], -c["town_count"], c["since"], c["key"]))
    return result


def network_cause(key: str, subject_words: str, kind: str, detail: str, since: str | None,
                  at: datetime) -> dict:
    """A cause the network has once, not per town (a state's statewide sources, Gemini's key)."""
    started = parse(since) or at
    new = since is not None and started >= at - timedelta(hours=NEW_HOURS)
    days = max((at - started).days, 0)
    return {"key": key, "subject": subject_words, "kind": kind, "kind_text": kind_text(kind), "status": None,
            "severity": PLATFORM, "severity_text": SEVERITY[PLATFORM], "towns": [], "town_count": 0, "new_towns": [],
            "since": started.isoformat(timespec="seconds"), "days_open": days, "since_known": since is not None,
            "new": new, "worse": False,
            "ongoing": not new, "escalated": not new and days >= ESCALATE_DAYS, "details": {"": detail}}


def named(towns: list[str], limit: int = NAMED_TOWNS) -> str:
    shown = ", ".join(towns[:limit])
    return shown + (f" and {len(towns) - limit} more" if len(towns) > limit else "")


def day(stamp: str) -> str:
    when = datetime.fromisoformat(stamp)
    return f"{when:%b} {when.day}"


def state_of(cause: dict) -> str:
    if cause["new"]:
        return "**new**"
    if cause["worse"]:
        return f"**worse**: {len(cause['new_towns'])} more today ({named(cause['new_towns'])})"
    if cause["escalated"]:
        return f"**still broken after {cause['days_open']} days**"
    if not cause["days_open"]:
        return "ongoing"
    return f"ongoing, {cause['days_open']} day{'s' if cause['days_open'] != 1 else ''}"


MARKS = "<!-- causes "


def marks(found: list[dict]) -> str:
    """A hidden mark of every cause, those past the section's lines too, and its town count, read back by
    new_causes_text() from the issue's last text."""
    counts = {c["key"].replace("--", "- -"): c["town_count"] for c in found}
    return f"{MARKS}{json.dumps(counts, separators=(',', ':'))} -->"


def line(cause: dict) -> str:
    who = (f"{cause['town_count']} town{'s' if cause['town_count'] != 1 else ''} ({named(cause['towns'])})"
           if cause["towns"] else cause["details"].get("", ""))
    since = f"since {day(cause['since'])}" if cause.get("since_known", True) else f"since {day(cause['since'])} or before"
    if cause["severity"] in CALM:
        # Slow by nature, so never bold: due, or waiting for a person, not "still broken".
        return (f"{cause['subject']}: {cause['kind_text']}; {who}, {'due' if cause['severity'] == FIGURE else 'waiting'} "
                f"{since}." + (" New." if cause["new"] else ""))
    return (f"**{cause['subject']}**: {cause['kind_text']}, {since}; {who}. "
            f"{state_of(cause)}.")


def what_broke_text(found: list[dict], limit: int = MAX_CAUSES) -> str:
    """The issue's first section: one line a cause, most urgent first, at most limit of them, the rest counted."""
    if not found:
        return ""
    lines = ["## What broke", "", "Grouped by cause, most urgent first: a reader failing for several towns at "
             "once, a town's meetings source, a single source, checks that need a person's eye, figures due.", ""]
    lines += [f"{i}. {line(c)}" for i, c in enumerate(found[:limit], 1)]
    rest = found[limit:]
    if rest:
        towns = {t for c in rest for t in c["towns"]}
        lines += ["", f"And {len(rest)} more cause{'s' if len(rest) != 1 else ''}, in {len(towns)} "
                      f"town{'s' if len(towns) != 1 else ''}: `python -m pipeline.network alerts --json` lists every one."]
    lines += ["", marks(found)]
    return "\n".join(lines) + "\n"


def listed_causes(previous: str) -> dict[str, int]:
    """The causes an earlier text of the issue listed, and each one's town count, from its marks."""
    start = previous.rfind(MARKS)
    if start < 0:
        return {}
    text = previous[start + len(MARKS):].split(" -->", 1)[0]
    try:
        listed = json.loads(text)
    except ValueError:
        return {}
    return {k: v for k, v in listed.items() if isinstance(v, int)} if isinstance(listed, dict) else {}


def new_causes_text(found: list[dict], previous: str, limit: int = MAX_CAUSES) -> str:
    """A comment for the issue naming each cause the earlier text didn't list, or that reaches more towns
    than it did: an edit sends no email, a comment does. Nothing when there are none."""
    listed = listed_causes(previous)
    key = {c["key"]: c["key"].replace("--", "- -") for c in found}
    news = [c for c in found if key[c["key"]] not in listed or c["town_count"] > listed[key[c["key"]]]]
    if not news:
        return ""
    lines = ["Newly needing attention:", ""]
    for c in news[:limit]:
        change = ("new" if key[c["key"]] not in listed else
                  f"worse: {c['town_count']} towns, up from {listed[key[c['key']]]}")
        who = f"{c['town_count']} town{'s' if c['town_count'] != 1 else ''} ({named(c['towns'])})" if c["towns"] else \
            c["details"].get("", "")
        lines.append(f"- **{c['subject']}**: {c['kind_text']}, {change}; {who}")
    if len(news) > limit:
        lines.append(f"- and {len(news) - limit} more")
    return "\n".join(lines) + "\n"


# Known vendor blocks: a vendor that refuses Publick's reader for every town on its platform (a bot manager put in
# front of all its sites) isn't broken at any one town, and nothing in a town's config fixes it. The network's
# repository keeps them in one file (pipeline/network.py VENDOR_BLOCKS), an entry a vendor however many towns are on
# it:
#
#   [[block]]
#   platform = "Legistar"             # as the alert names it: a cause's platform (platform:legistar|...)
#   kinds = ["network_block"]         # optional: the kinds of failure it covers (default: BLOCK_KINDS)
#   since = 2026-12-06                # when the vendor began refusing
#   reason = "Legistar's sites refuse automated readers."
#   asked = 2026-12-18                # optional: when access was asked for
#
# A cause of one of those kinds on that platform is "blocked by a vendor, waiting": split_blocked() takes it out of
# "What broke", and a town that has no other cause out of the table (waiting_towns()), into a short section of its
# own, a line a vendor with its count of towns (blocked_text()). A town blocked there that has another cause too
# stays in the table for it. A host the alert can't put on a platform isn't covered: its town stays listed, for a
# `platform` key on its source's table, or the block to be fixed.
BLOCK_KINDS = REFUSALS
BLOCK_FIELDS = {"platform", "kinds", "since", "reason", "asked"}


def block_date(value) -> str | None:
    """An entry's date as YYYY-MM-DD: a TOML date or an ISO date string; None for anything else."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip()[:10]).date().isoformat()
        except ValueError:
            return None
    return None


def read_blocks(text: str) -> tuple[list[dict], list[str]]:
    """The known vendor blocks in the network's file (TOML, [[block]] entries), and what's wrong with any entry left
    out: an entry that can't say what it covers is skipped, never guessed at, so its towns stay in the alert."""
    import tomllib
    try:
        entries = tomllib.loads(text).get("block", [])
    except tomllib.TOMLDecodeError as e:
        return [], [f"not read: {e}"]
    if not isinstance(entries, list):
        return [], ["block must be a list of [[block]] tables"]
    blocks, problems = [], []
    for n, entry in enumerate(entries, 1):
        where = f"block {n}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: not a table")
            continue
        platform_name = entry.get("platform")
        kinds = entry.get("kinds", list(BLOCK_KINDS))
        since, asked = block_date(entry.get("since")), block_date(entry.get("asked")) if "asked" in entry else None
        reason = entry.get("reason")
        wrong = [f"unknown key {k!r}" for k in sorted(set(entry) - BLOCK_FIELDS)]
        if not isinstance(platform_name, str) or not platform_name.strip():
            wrong.append("platform must name a platform, such as \"Legistar\"")
        if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) and k in FAILURES for k in kinds):
            wrong.append(f"kinds must be a list of {', '.join(sorted(FAILURES))}")
        if since is None:
            wrong.append("since must be a date, such as 2026-12-06")
        if "asked" in entry and asked is None:
            wrong.append("asked must be a date, such as 2026-12-18")
        if not isinstance(reason, str) or not reason.strip():
            wrong.append("reason must say why, in a sentence")
        if wrong:
            problems.append(f"{where}: {'; '.join(wrong)}")
            continue
        blocks.append({"platform": platform_name.strip(), "kinds": sorted(set(kinds)), "since": since,
                       "reason": reason.strip(), "asked": asked})
    return blocks, problems


def blocked_by(cause: dict, blocks: list[dict]) -> dict | None:
    """The known vendor block a cause is (its platform's, of a kind the block covers), or None."""
    subject_key, _, kind = cause["key"].partition("|")
    if not subject_key.startswith("platform:"):
        return None
    name = subject_key.removeprefix("platform:")
    return next((b for b in blocks if b["platform"].lower() == name and kind in b["kinds"]), None)


def split_blocked(found: list[dict], blocks: list[dict]) -> tuple[list[dict], list[dict]]:
    """The causes that are newly or still broken, and those a known vendor block accounts for, each of those with its
    block (vendor_block)."""
    still, blocked = [], []
    for cause in found:
        block = blocked_by(cause, blocks) if cause["towns"] else None
        if block:
            blocked.append({**cause, "vendor_block": block})
        else:
            still.append(cause)
    return still, blocked


def waiting_towns(still: list[dict], blocked: list[dict]) -> set[str]:
    """The towns held up by known vendor blocks alone: in a blocked cause, and in no other."""
    other = {t for c in still for t in c["towns"]}
    return {t for c in blocked for t in c["towns"]} - other


BLOCKED_HEADING = "## Blocked by a vendor, waiting"


def blocked_text(blocked: list[dict], limit: int = MAX_CAUSES) -> str:
    """The alert's section for the known vendor blocks: a line a vendor, most towns first, with its kinds of refusal,
    since when, its towns (NAMED_TOWNS named, the rest counted), its reason, and when access was asked for; at most
    limit lines, the rest counted. Nothing when there are none."""
    if not blocked:
        return ""
    vendors: dict[str, dict] = {}
    for cause in blocked:
        block = cause["vendor_block"]
        vendor = vendors.setdefault(block["platform"].lower(), {"name": block["platform"], "kinds": [], "towns": set(),
                                                                "blocks": []})
        if cause["kind_text"] not in vendor["kinds"]:
            vendor["kinds"].append(cause["kind_text"])
        vendor["towns"].update(cause["towns"])
        if block not in vendor["blocks"]:
            vendor["blocks"].append(block)
    ordered = sorted(vendors.values(), key=lambda v: (-len(v["towns"]), v["name"].lower()))
    towns = {t for v in ordered for t in v["towns"]}
    lines = ["", BLOCKED_HEADING, "",
             f"{len(towns)} town{'s' if len(towns) != 1 else ''} with a source on a vendor that refuses Publick's reader "
             f"for every town on it: not broken here, and not fixed by a town's config. A town listed here alone isn't "
             f"in the table above; one with another problem too is, for that.", ""]
    for vendor in ordered[:limit]:
        since = min(b["since"] for b in vendor["blocks"])
        asked = [b["asked"] for b in vendor["blocks"] if b.get("asked")]
        names = sorted(vendor["towns"])
        lines.append(f"- **{vendor['name']}**: {'; '.join(vendor['kinds'])}, since {day(since)}; {len(names)} "
                     f"town{'s' if len(names) != 1 else ''} ({named(names)}). "
                     + " ".join(dict.fromkeys(b["reason"] for b in vendor["blocks"]))
                     + (f" Access asked for {day(max(asked))}." if asked else ""))
    rest = ordered[limit:]
    if rest:
        lines += ["", f"And {len(rest)} more vendor{'s' if len(rest) != 1 else ''}, in "
                      f"{len({t for v in rest for t in v['towns']})} towns: `python -m pipeline.network alerts --json` "
                      f"lists every one."]
    return "\n".join(lines) + "\n"
