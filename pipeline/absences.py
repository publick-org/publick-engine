"""Why something a page could show isn't there, so the page can say so.

A reader can't tell "the city hasn't posted it" from "this site missed it", and
a gap with no reason reads as a broken site even when the data is right. Every
gap has one of a few reasons, and the build already knows which:

- not posted yet, and for how long (minutes after a meeting);
- the source doesn't include it (a listing that links no agenda);
- this site doesn't collect it (a board whose minutes no source reads, a
  meeting before a collection's start date, a summary before [summaries] since);
- held back by a check (pipeline/factcheck.py, shown on the meeting page);
- this site's copy is behind (the calendar couldn't be read; pipeline/freshness.py);
- it doesn't apply to the town.

This module works out the reason for a meeting's missing minutes, agenda and
summary, whether the meetings calendar is behind, which of a section's sources
are behind, and which sections a town doesn't have and why. Each reason is a small
dict the templates turn into one sentence, written and translated once, so
every town gets the same wording with nothing in its config.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from pipeline import browser_checks, identity, meeting_sources
from pipeline.fetch_minutes import LINKED

# Statuses of a meeting that wasn't held as listed: it has no minutes to wait for.
NOT_HELD = ("cancelled", "postponed", "rescheduled")
# Sources that never carry a meeting's documents: a school district's calendar
# feed, and a page of the year's dates ([schedule_meetings]).
NO_DOCUMENTS = meeting_sources.DATES_ONLY
# Sources of a board's documents other than the city's own listings (a school district's website or
# portal, the state's Open Meetings portal), each with a [<source>_meetings] table.
SCHOOL_SOURCES = meeting_sources.DOCUMENTS
# Which of a meeting's sources of minutes its page names, when more than one collects them for its date:
# the board's own website or portal (a school district's, whose [<source>_meetings] table lists only its
# own boards' meetings) before the city's systems, and the city's posting of the meeting itself (Agenda
# Center, CivicClerk, a file list) before its Archive Center.
MINUTES_ORDER = (*SCHOOL_SOURCES, *LINKED, "archive")
# How many days the meetings calendar may go unread before it's called behind,
# when the town's [freshness] table doesn't say.
CALENDAR_MAX_DAYS = 2


def sources(m: dict) -> list[str]:
    """Every source a meeting is listed in, once each: its own, then those of the listings shown with
    it, in their order."""
    return list(dict.fromkeys([m.get("source", "calendar"), *(x.get("source", "calendar") for x in m.get("listings", []))]))


def listings_in(m: dict, source: str) -> list[dict]:
    """A meeting's listings in a source, in pipeline/listings.py's order; the meeting itself, for one shown from
    a single listing."""
    return [x for x in m.get("listings", []) if x.get("source", "calendar") == source] or [m]


def listing_in(m: dict, source: str) -> dict:
    """A meeting's listing in a source, which has its own address and name: the first that isn't a fallback
    listing's (pipeline/listings.py), else the first."""
    found = listings_in(m, source)
    return next((x for x in found if not x.get("fallback")), found[0])


def fallback_in(m: dict, source: str) -> bool:
    """Whether a meeting is in a source only from fallback listings (a city events page beside its Legistar): one
    the board's own listing in the same source also lists isn't."""
    return all(x.get("fallback") for x in listings_in(m, source))


def minutes_source(config: dict, m: dict) -> tuple[str, str] | None:
    """Where this site collects a meeting's minutes from, as (source, since date), or None if
    no source it's listed in carries its minutes. A city calendar's meeting gets its minutes from
    the Archive Center ([archive]), or from the Agenda Center's posting of the same meeting, which
    the build shows with it; a Manchester calendar board's are read from nowhere.

    A meeting listed in more than one source (a school committee's meeting on the district's
    website and the city calendar) has its minutes from the first, in MINUTES_ORDER, of those
    that collect minutes from its date on; if none do yet, from the one that starts soonest
    before it (the earliest since date, so the page gives the date minutes begin). A fallback listing
    (pipeline/listings.py) comes after every other source: its minutes are the meeting's only where no
    other listing has them."""
    meetings = config.get("meetings", {})
    if not meetings.get("documents", True):
        return None
    found = []
    for source in sources(m):
        if source in NO_DOCUMENTS:
            continue
        if source in LINKED and LINKED[source] in meetings:
            found.append((source, str(meetings[LINKED[source]]["since"])))
        elif source in SCHOOL_SOURCES and meeting_sources.table_of(source) in config:
            # A source whose board posts its minutes elsewhere (minutes = false) carries none, nor a listing that
            # says so of its own (a Granicus view's minutes = false: minutes_collected).
            if (config[meeting_sources.table_of(source)].get("minutes", True)
                    and listing_in(m, source).get("minutes_collected", True)):
                found.append((source, str(config[meeting_sources.table_of(source)]["since"])))
        elif source in ("archive", "calendar") and "archive" in config:
            found.append(("archive", str(config["archive"]["minutes_since"])))
        elif source == "calendar" and "agenda_center" in meetings:
            found.append(("agendacenter", str(meetings["agenda_center"]["since"])))
    if not found:
        return None

    def order(source: str) -> int:
        return len(MINUTES_ORDER) if fallback_in(m, source) else MINUTES_ORDER.index(source)

    covering = [f for f in found if f[1] <= m["date"]]
    if covering:
        return min(covering, key=lambda f: order(f[0]))
    return min(found, key=lambda f: (f[1], order(f[0])))


def minutes_gap(config: dict, m: dict, today: date) -> dict | None:
    """Why a meeting that has taken place has no minutes here, or None when there's nothing to
    say: it has minutes, it's upcoming, or it wasn't held (cancelled, or no longer listed, which
    its page already says). One of:
    {"reason": "not_collected"}: no source this site reads carries this board's minutes; for a meeting
    from a school district's website or portal, with its source, address and name, where they may be;
    {"reason": "before", "since": date}: before the date this site collects minutes from;
    {"reason": "linked", "url": ...}: the city links the minutes, and no copy is saved yet ("copies": False
    where its source saves none: [<source>_meetings] download = false);
    {"reason": "not_posted", "source": ..., "url": ..., "name": ...}: not posted yet (not how long since
    the meeting, which would change its page every day); for a school district's website, its address and
    name, from the listing there (a meeting combined with the city calendar's has the calendar's own)."""
    if m.get("minutes") or m["date"] >= today.isoformat():
        return None
    if m.get("status", "scheduled") in NOT_HELD or not m.get("listed", True):
        return None
    found = minutes_source(config, m)
    if found is None:
        gap = {"reason": "not_collected"}
        school = next((s for s in SCHOOL_SOURCES if s in sources(m)), None)
        if school:
            where = listing_in(m, school)
            # A listing whose board posts its minutes elsewhere (minutes_collected false) isn't where they may be.
            if where.get("minutes_collected", True):
                gap.update(source=school, url=where.get("source_url"), name=where.get("source_name"))
        return gap
    source, since = found
    if m["date"] < since:
        return {"reason": "before", "since": since}
    if m.get("minutes_url"):
        # A source that saves no copies (a Laserfiche portal that answers a download with a browser check) says so.
        kept = config.get(meeting_sources.table_of(source), {}).get("download", True) if source in SCHOOL_SOURCES else True
        return {"reason": "linked", "url": m["minutes_url"], **({} if kept else {"copies": False})}
    gap = {"reason": "not_posted", "source": source}
    if source in SCHOOL_SOURCES:
        where = listing_in(m, source)
        gap.update(url=where.get("source_url"), name=where.get("source_name"))
    return gap


def agenda_gap(m: dict, today: date) -> dict | None:
    """Why a past meeting has no agenda here when nothing else on its page explains it: it
    wasn't held as listed ({"reason": "not_held"}), or its listing links none ({"reason":
    "none_linked"}). None for a meeting with an agenda or a link to one, or an upcoming one."""
    if m.get("agendas") or m.get("agenda_url") or m.get("documents_url") or m["date"] >= today.isoformat():
        return None
    return {"reason": "not_held" if m.get("status", "scheduled") in NOT_HELD else "none_linked"}


def summary_gap(config: dict, m: dict) -> dict | None:
    """Why a meeting's documents won't get a summary: the town has no [summaries]
    ({"reason": "off"}), or the meeting is before [summaries] since ({"reason": "before",
    "since": date}). None when a summary will come (or already has)."""
    settings = config.get("summaries") or {}
    if not settings.get("model"):
        return {"reason": "off"}
    since = settings.get("since")
    if since and m["date"] < str(since):
        return {"reason": "before", "since": str(since)}
    return None


def annotate(meetings: dict, config: dict, today: date) -> None:
    """Set each meeting's minutes_gap, agenda_gap and summary_gap for its page."""
    for m in meetings["all"]:
        m["minutes_gap"] = minutes_gap(config, m, today)
        m["agenda_gap"] = agenda_gap(m, today)
        m["summary_gap"] = summary_gap(config, m)


def calendar_behind(config: dict, status: dict | None, now: datetime, checks: dict | None = None) -> dict | None:
    """When the meetings calendar hasn't been read successfully within its allowed age (its
    [freshness] row for meetings/status.json, or CALENDAR_MAX_DAYS): {"since": the last good read,
    or None if never}. A page then says meetings may be missing instead of listing none. A calendar whose site
    refuses automated readers (a screening refusal in checks, the town's data/checks.json) is left out while
    another is still read: the freshness row says why it's behind, and which boards (pipeline/browser_checks.py),
    and the section's pages show that row instead (section_behind())."""
    if "meetings" not in config:
        return None
    max_days = next((s["max_days"] for s in config.get("freshness", {}).get("sources", [])
                     if s.get("file") == "meetings/status.json"), CALENDAR_MAX_DAYS)
    stamp = (status or {}).get("updated_at")
    refused = browser_checks.refused_calendars(status, checks or {})
    read = {name: c for name, c in ((status or {}).get("calendars") or {}).items()
            if name not in refused and isinstance(c, dict) and c.get("updated_at")}
    if refused and read:
        stamp = min(c["updated_at"] for c in read.values())
    updated = datetime.fromisoformat(stamp) if stamp else None
    # A calendar that failed and has never been read (its status has no entry for it): the status's
    # updated_at counts it from the run that tried, so on a town's first runs a site whose calendar never
    # answers would read as checked, and the page would say no meetings are listed.
    never_read = [name for name in (status or {}).get("failed_calendars", [])
                  if name not in (status or {}).get("calendars", {}) and name not in refused]
    if never_read:
        return {"since": None}
    if updated and now - updated <= timedelta(days=max_days):
        return None
    return {"since": updated.date().isoformat() if updated else None}


# The data files each section's pages show, by the start of their path under data/
# (pipeline/freshness.py names each source's file).
SECTION_FILES = {"meetings": ("meetings/", "summaries"), "311": ("311/",), "budget": ("finance/",),
                 "schools": ("schools/",), "housing": ("housing/", "permits/")}
# Said by the calendar's own note instead (calendar_behind), where meetings are listed.
CALENDAR_FILE = "meetings/status.json"


# The status file of each meeting source with a reader of its own, and the `source` its meetings carry.
SOURCE_FILES = {f"meetings/{s.status_file}": s.source for s in meeting_sources.READERS}


def section_behind(data_status: list[dict], section: str | None, meetings: list[dict] | None = None,
                   town: str = "") -> list[dict]:
    """The freshness rows (pipeline/freshness.check) of a section's sources that are behind, for
    its pages to say so; none for a page outside a section. The meetings calendar's row is left to the
    calendar's own note, unless a site's refusal of automated readers is why it's behind: then the row says
    which listing, and the boards whose documents are behind (pipeline/browser_checks.py). meetings, for a
    page of some meetings only (a meeting's, a board's): a source with a reader of its own (SOURCE_FILES) is
    named only where one of them is listed by it, and a listing a site refuses (a row with the refused
    listings' boards, browser_checks.annotate) only where one of them is of those boards (its English name, or
    the name of any of its listings, compared as identity.board_key compares them in the town), so a school
    district's site being behind isn't said on the Town Council's pages."""
    prefixes = SECTION_FILES.get(section or "", ())
    rows = [r for r in data_status if r.get("stale")
            and (r.get("file") != CALENDAR_FILE or any(r.get(f) for f in browser_checks.FIELDS))
            and str(r.get("file", "")).startswith(prefixes)] if prefixes else []
    if meetings is None:
        return rows
    listed = {listing.get("source", "calendar") for m in meetings
              for listing in (m.get("listings") or [{"source": m.get("source", "calendar")}])}
    bodies = {identity.board_key(name, town) for m in meetings
              for name in [m.get("body_en") or m.get("body") or "", *(m.get("body_names") or [])] if name}
    return [r for r in rows if SOURCE_FILES.get(r.get("file")) in (None, *listed)
            and (not r.get("boards") or bodies & {identity.board_key(b, town) for b in r["boards"]})]


# The sections every town can have, in the order the About page lists what a town lacks.
SECTIONS = ("meetings", "311", "budget", "schools", "housing", "officials")
# A section whose page is a state's own (pipeline/states SECTIONS), and the source it shows.
STATE_SECTIONS = {"budget": "budget", "schools": "schools"}


def not_covered(config: dict, state) -> list[dict]:
    """The sections this town's site doesn't have, and why, for the About page: {"section": slug,
    "reason": ..., "note": the town's own sentence ([absences] <slug> in its config) or None}.
    The reason is "no_311" (311 comes only from SeeClickFix or a city's open data portal), "state" (the
    engine has no source of this kind for the town's state yet), or "not_added" (the town's config
    doesn't list it)."""
    notes = config.get("absences", {})
    unknown = set(notes) - set(SECTIONS)
    if unknown:
        raise SystemExit(f"[absences] in config/{config.get('slug', 'the town')}.toml names {', '.join(sorted(unknown))}; "
                         f"it takes a sentence for any of {', '.join(SECTIONS)}.")
    listed = {s["slug"] for s in config.get("sections", [])}
    gaps = []
    for slug in SECTIONS:
        if slug in listed:
            continue
        if slug == "311":
            reason = "no_311"
        elif slug in STATE_SECTIONS and not state.sources.get(STATE_SECTIONS[slug]):
            reason = "state"
        else:
            reason = "not_added"
        gaps.append({"section": slug, "reason": reason, "note": notes.get(slug)})
    return gaps
