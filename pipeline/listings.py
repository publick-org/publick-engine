"""One meeting listed in more than one place, shown as one.

A city can list a meeting on its calendar and post its agenda in its Agenda
Center; a clerk can post the same agenda twice under different titles, or a
revised agenda as a new posting; a school district's schedule can list a
meeting the city calendar lists too. Each listing stays its own record in
data/meetings/meetings.json, as its source gives it, so each source keeps
updating its own record, and nothing is lost if a rule changes. Which records
are one meeting, and the meeting's page address, are decided by
pipeline/identity.py, once, and kept in data/meetings/identities.json; the
records of each meeting are put together when they are read (combined()).

The meeting's time and place come from the listing that gives them, its
documents from every listing, newest last, and its history from every
listing, each change saying where it was made. Its page is at its own address
(identity.py), whichever listing was recorded first; every other address its
listings had says it moved (see build_site).

    python -m pipeline.listings [--data data]   lists the meetings put together, and why
"""

from __future__ import annotations

import argparse
import copy
import re
from datetime import date
from pathlib import Path

from pipeline import data_format, dates, identity, meeting_sources, meeting_store, recordings, remote_links

# Listings that give a meeting's time and place, before ones that give only its documents.
DOCUMENT_SOURCES = ("agendacenter", *meeting_sources.DOCUMENTS, "archive")
# Where a meeting's listings disagree on a link (its agenda, documents or minutes), the one listed last here
# is linked: listings that only date a meeting (a city calendar, a district's calendar feed, a page of
# the year's dates) first, then the city's document systems, then the board's own website or portal (a
# school district's, which posts its own board's agendas). The meeting page lists its listings in this
# order too. Within a source, its listings are in the order it posted them (number()).
LISTING_ORDER = ("calendar", *meeting_sources.DATES_ONLY, "agendacenter", "civicclerk", "legistar", "primegov", "filelist", "archive",
                 *meeting_sources.DOCUMENTS)
STATUS_ORDER = ("cancelled", "postponed", "rescheduled")
# Where a fallback listing ranks (a listing that posts boards another of the town's sources lists, such as a city
# events page beside its Legistar: [meetingdocs_meetings] fallback): below every source of documents, above those
# that only date a meeting.
FALLBACK_RANK = LISTING_ORDER.index("agendacenter") - 0.5


# Why records are one meeting, as the meeting page and `python -m pipeline.listings` say it.
REASONS = {
    "same_time": "same board, day and start time",
    "one_time": "same board and day; one listing gives the time, the others none",
    "no_time": "same board and day; no listing gives a time",
    "only_meeting": "same board and day; the only meeting the listings could be, one calling it special or a hearing",
    "agenda_time": "same board, day and start time, named differently; a listing without a time has it from its agenda",
    "joined": "joined by a person ([[meetings.joins]])",
}


def reason(records: list[dict], kinds_differ: bool = False, times: dict[str, str] | None = None,
           kinds_apart: bool = False) -> str:
    """Why records are one meeting (REASONS). kinds_differ and kinds_apart are identity.meetings'; times,
    the start times listings' agendas give (identity.agenda_times)."""
    timed = [m for m in records if m.get("start_time")]
    if len(timed) == len(records):
        return "same_time"
    # Listings that would be different meetings by their titles (identity.py, rule 3) are one by the
    # time their agendas give (rule 1).
    starts = {m.get("start_time") or (times or {}).get(m["id"]) for m in records}
    if kinds_apart and len(starts) == 1 and None not in starts:
        return "agenda_time"
    return "only_meeting" if kinds_differ else "one_time" if timed else "no_time"


def place_first(records: list[dict]) -> list[dict]:
    """Listings that give a time and place first, then the primary's order."""
    return sorted(records, key=lambda m: (m.get("source") in DOCUMENT_SOURCES, not m.get("start_time")))


def number(m: dict) -> tuple:
    """A record's id in number order: agendacenter-999 before agendacenter-1000."""
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", m["id"]))


def posted(m: dict) -> tuple:
    """A listing's place in LISTING_ORDER, by its source (a fallback listing's at FALLBACK_RANK), then in the
    order its source posted it."""
    source = m.get("source", "calendar")
    if m.get("fallback"):
        return FALLBACK_RANK, number(m)
    return (LISTING_ORDER.index(source) if source in LISTING_ORDER else len(LISTING_ORDER)), number(m)


def when(doc: dict) -> str:
    """When a document was posted, as its listing says, else when it was first saved: for which of two listings'
    documents is newer (combine())."""
    return str(doc.get("posted") or doc.get("fetched_at") or "")


def combine(records: list[dict], why: str, listing_of=lambda m: m.get("source", "calendar")) -> dict:
    """One meeting from its records (primary first). listing_of names where a record is listed,
    for its history's sentences ("Removed from the city calendar")."""
    primary = records[0]
    out = copy.deepcopy(primary)
    placed = place_first(records)
    # Postings in the order the city made them: a source numbers its listings as they
    # are posted (an Agenda Center's revised agenda keeps its number). The newest of
    # each source gives that source's word on the meeting: a cancellation notice, then
    # a new agenda, is a meeting back on. Sources in LISTING_ORDER, so a link they
    # disagree on is the board's own website's, then the city's document system's.
    newest = sorted(records, key=posted)
    for field in ("start_time", "end_time"):
        out[field] = next((m[field] for m in placed if m.get("start_time") and m.get(field)), None)
    for field in ("location_name", "address", "location"):
        value = next((m[field] for m in placed if m.get(field)), None)
        if value:
            out[field] = value
    # The first listing's link that's an address (remote_links): one mistyped doesn't hide another listing's.
    out["remote_url"] = next((url for m in placed if (url := remote_links.cleaned(m.get("remote_url")))), None)
    for field in ("documents_url", "agenda_url", "minutes_url", "notice_url"):
        out[field] = next((m[field] for m in newest[::-1] if m.get(field)), None)
    # The recording a listing links (a board's page's hearing video), where the first listing links none: with its
    # start, from the same listing.
    if not out.get("video_id"):
        video = next((m for m in newest[::-1] if m.get("video_id")), None)
        if video:
            out["video_id"] = video["video_id"]
            if video.get("video_start"):
                out["video_start"] = video["video_start"]
    rank = {m["id"]: i for i, m in enumerate(newest)}
    for field in ("agendas", "minutes"):
        docs, seen = [], set()
        # A fallback listing's agenda or minutes are the meeting's only where they're newer than every other
        # listing's of the kind (when()): beside another listing's (its Legistar agenda), its own file of
        # the same would be a second agenda to show and summarize, but a revision posted since is the agenda.
        others = max((when(d) for m in records if not m.get("fallback") for d in m.get(field, [])), default=None)
        for m in newest:
            for d in m.get(field, []):
                if m.get("fallback") and others is not None and when(d) <= others:
                    continue
                if d["sha256"] not in seen:
                    seen.add(d["sha256"])
                    # An agenda typed into a calendar page (from_page) comes before any file of it, whichever
                    # listing has each: the file is the meeting's agenda (fetch_meetings.save_page_agenda).
                    docs.append((not d.get("from_page"), d.get("fetched_at", ""), rank[m["id"]], len(docs), d))
        out[field] = [d for *_, d in sorted(docs, key=lambda t: t[:4])]
    # A fallback listing's change to a document the meeting doesn't show ("Agenda revised") isn't the meeting's.
    shown = {d.get("id") for field in ("agendas", "minutes") for d in out[field]}
    out["history"] = sorted(({**h, "listing": listing_of(m)} for m in records for h in m.get("history", [])
                             if not (m.get("fallback") and h.get("field") in ("agenda", "minutes")
                                     and h.get("new") not in shown)),
                            key=lambda h: h["at"])
    # A cancellation on any listing stands: a city that cancels a meeting in one place
    # often leaves it as it was in another.
    latest = {m.get("source", "calendar"): m for m in newest if m.get("listed", True)}
    statuses = {m.get("status", "scheduled") for m in latest.values()}
    out["status"] = next((s for s in STATUS_ORDER if s in statuses), "scheduled")
    out["listed"] = bool(latest)
    out["special"] = any(m.get("special") for m in records)
    out["first_seen"] = min((m["first_seen"] for m in records if m.get("first_seen")), default=None)
    out["last_seen"] = max((m["last_seen"] for m in records if m.get("last_seen")), default=None)
    # Where the time and place come from, for "Not listed on the city calendar".
    out["source"] = placed[0].get("source", "calendar")
    out["source_url"] = placed[0].get("source_url")
    out["listings"] = [{"id": m["id"], "source": m.get("source", "calendar"), "source_url": m.get("source_url"),
                        "title": m.get("posted_title") or m.get("title"), "status": m.get("status", "scheduled"),
                        "source_name": m.get("source_name"), "listed": m.get("listed", True), "slug": m["slug"],
                        **({"fallback": True} if m.get("fallback") else {}),
                        # A listing whose board posts its minutes elsewhere (pipeline/absences.py).
                        **({"minutes_collected": False} if m.get("minutes_collected") is False else {})}
                       for m in newest]
    # Known only from fallback listings, or from another too (whose source then names it).
    if all(m.get("fallback") for m in records):
        out["fallback"] = True
    else:
        out.pop("fallback", None)
    out["same_as"] = why
    return out


def combined(store: dict, listing_of=lambda m: m.get("source", "calendar"), ledger: dict | None = None,
             town: str = "", times: dict[str, str] | None = None, items=None) -> tuple[dict, dict]:
    """The store with each meeting as one record (under its first recorded listing's id), at its page
    address (slug) with its other addresses (addresses), and the other records' ids, each to that id.
    ledger is the kept identities (identity.load); without any, every meeting keeps the address of
    its first recorded listing, as before identities were kept. times: the start times listings'
    agendas give (identity.agenda_times); items, their agendas' items (identity.AgendaItems). A listing of a body the
    town leaves out ([meetings] exclude_bodies, marked by meeting_store.save_store()) isn't among them."""
    out, moved = {}, {}
    store = meeting_store.included(store)
    for meeting in identity.meetings(store, ledger, town, times, items):
        records = meeting["records"]
        if len(records) > 1:
            why = "joined" if meeting.get("joined") else reason(records, meeting["kinds_differ"], times, meeting["kinds_apart"])
            m = combine(records, why, listing_of)
            for r in records[1:]:
                moved[r["id"]] = records[0]["id"]
        else:
            m = dict(records[0])
            if "remote_url" in m:
                m["remote_url"] = remote_links.cleaned(m["remote_url"])
        m.update(slug=meeting["id"], addresses=meeting["addresses"], unplaced=meeting["unplaced"], body=meeting["body"],
                 body_names=meeting["body_names"])
        if m.get("minutes"):
            m["minutes"] = its_minutes(m)
        out[records[0]["id"]] = m
    return out, moved


# Days between a meeting and the date its minutes' own name gives beyond which they're another meeting's.
MINUTES_DAYS_APART = 60


def its_minutes(meeting: dict) -> list[dict]:
    """The meeting's minutes, less any that aren't its own:

    - a file it also has as an agenda. A city can post the agenda again where the minutes go (Lowell's
      Agenda Center did for its Board of Parks, 2026-10-28): that file is the agenda, and the minutes
      aren't posted yet. Left out here, it isn't summarized a second time as minutes, counted as minutes
      posted, or shown as them;
    - minutes whose own name (their file's name, or their title) dates them more than MINUTES_DAYS_APART
      from the meeting: a link to another meeting's, as Waltham's schools page gave its Budget Workshop of
      2026-10-28 ("10-9-24 Minutes - Reg. meeting.pdf"). A name a year off on the same day is the meeting's,
      its year mistyped ("Regular Planning Board Meeting January 13 2025" for 2026's). A meeting known only
      from its minutes (one with no agenda, such as an Archive Center's) keeps them: they're what it is.

    The real minutes, a different file, come in as any minutes do."""
    agendas = {d["sha256"] for d in meeting.get("agendas", [])}
    held = date.fromisoformat(meeting["date"])
    return [d for d in meeting.get("minutes", [])
            if d["sha256"] not in agendas and not (agendas and dated_elsewhere(d, held))]


def dated_elsewhere(doc: dict, held: date) -> bool:
    """Whether a document's own name dates it to another meeting than the one held that day."""
    named = dates.find_date(doc.get("original_filename") or doc.get("title"))
    if named is None or abs((named - held).days) <= MINUTES_DAYS_APART:
        return False
    return not ((named.month, named.day) == (held.month, held.day) and abs(named.year - held.year) == 1)


def read(data_dir: Path, listing_of=lambda m: m.get("source", "calendar"), town: str = "",
         records=None) -> tuple[dict, dict]:
    """combined() of the town's meetings as saved, with their kept identities, and their recordings and
    transcripts (pipeline/recordings.py). records: a summary run's summarize.Records, for the start times
    agendas give (identity.agenda_times())."""
    store = data_format.load("meetings", data_dir / "meetings" / "meetings.json", {})
    meetings, moved = combined(store, listing_of, identity.load(data_dir), town,
                               identity.agenda_times(store, data_dir, records),
                               identity.AgendaItems(identity.with_ids(store), data_dir, records))
    recordings.attach(meetings, data_dir, moved)
    return meetings, moved


def main() -> int:
    from pipeline.config import DATA_DIR
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    store = meeting_store.included(data_format.load("meetings", args.data / "meetings" / "meetings.json", {}))
    times = identity.agenda_times(store, args.data)
    items = identity.AgendaItems(identity.with_ids(store), args.data)
    for meeting in sorted(identity.meetings(store, identity.load(args.data), times=times, items=items), key=lambda m: (m["records"][0]["date"], m["id"])):
        records = meeting["records"]
        if len(records) < 2 and not meeting["unplaced"]:
            continue
        why = "unplaced: could be more than one of the board's meetings that day" if meeting["unplaced"] else \
            REASONS["joined" if meeting["joined"] else reason(records, meeting["kinds_differ"], times, meeting["kinds_apart"])]
        print(f"/meetings/{meeting['id']}/ {meeting['body']}: {why}")
        for m in records:
            print(f"    {m['id']:<28} {m.get('source', 'calendar'):<13} {m.get('start_time') or '--:--'}  "
                  f"{m.get('posted_title') or m.get('title', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
