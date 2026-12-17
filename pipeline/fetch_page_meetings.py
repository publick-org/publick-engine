"""Collect a board's meetings, agendas and minutes from a page that links each meeting's documents.

Some school districts post their board's agendas and minutes as files linked
from one page, with no post or calendar entry a meeting (see
pipeline/linkpage.py): Methuen Public Schools in a table with a row a meeting,
Waltham Public Schools as a list of links by month. Meetings are recorded
alongside the town's under data/meetings/, as the district's own: the board
is [page_meetings] body, or the one [page_meetings.bodies] maps a meeting's
name to ("Policy Subcommittee" -> "School Committee Policy Subcommittee").

Each run reads the page once, and each of [page_meetings.pages], a page of one
board's meetings (Nashua's Board of Education has one for each committee). Agendas and minutes are saved as PDFs (a Drive
file as Google gives it for download, a Google Doc as exported), newest
meetings first, until a run has downloaded max_documents_per_run files not
saved before (default 60), saved or not: one that failed, or that was the file
saved already at a new address, counts as one saved does; a saved Google Doc
read again to see whether it changed doesn't (a meeting's agenda and minutes
are read together, so a run can go one over). The first run of a long year
reads the rest on later runs. A file that fails is tried on the next runs,
three in all, then once a week (pipeline/revize.py Tries, kept in
meetings/page_status.json as failed_files); three downloads in a row with no
answer (the host down) leave the rest for the next run. A Google Doc is edited in
place, so it is exported again while it can still change, as for a Finalsite
board (pipeline/fetch_finalsite_meetings.py); a Drive file's address names
one file, which isn't read again. An agenda or minutes posted as a web page,
its address matching [page_meetings] page_documents (Cambridge Public Schools'
view_agenda.php), is saved as a PDF of its text (pipeline/htmlfile.py), read
again while it can change, as a Google Doc is. A YouTube link is the meeting's
recording; other links (postings, folders, videos on Drive) are kept as links,
never downloaded. A cancelled meeting's agenda is linked, not saved. An upcoming
meeting that leaves its page is marked as no longer listed, unless the page is short
(pipeline/listing_guard.py: it lists no meetings, or far fewer than on the last run, would take off most of
those ahead, or its other_pages or folders failed): a page that fails, or answers short, keeps its meetings as
they were. A meeting of a page no longer in the config is judged as the main page's.

[page_meetings] other_pages are read with the page, as one list (a district
that posts its agendas on one page and its minutes on another).

A page of [page_meetings.pages] may be a table instead of a board's name, with
settings of its own (linkpage.PAGE_SETTINGS) over the table's: its board, the name of
whoever posts it (source_name), one_meeting_a_day, exclude_pattern,
name_ignore_pattern, and other_pages read with it. A town whose
[page_meetings] is one department's pages can read another body's this way: Manchester's are the Planning and
Community Development department's, and each of the school district's
document folders is a page with its own board and source_name. An Apptegy
folder of years ("2025", "2026", or school years, "2026-2027") is read through
its years from since on, so a page needn't change each January or July; in
each year, its folders named "Agendas" or "Minutes" are read too (Sutton
Public Schools' School Committee folder: a school year's "Agendas" and
"Minutes" folders, beside its subcommittees' and packets', which aren't). A short link
(an Apptegy aptg.co link) is followed to the file it redirects to, with a HEAD
request, once (apptegy.ShortLinks): where each leads is kept in
meetings/page_status.json (short_links) and asked again only of a link not
resolved before.

A city's own boards can post their minutes on its department pages (boston.gov's
Zoning Board of Appeal and Licensing Board pages): [page_meetings] school = false
makes the table the city's (meeting_sources.MeetingSource.is_school), each board
a page of [page_meetings.pages], and `sections` reads only the parts of a page
under the headings it names (linkpage.sections). Their meetings are recorded as
any page's are, and join the meeting another of the town's sources lists for
the same board and day (pipeline/identity.py).

A board that links its minutes only from the next meeting's agenda
([page_meetings] minutes_in_agenda, Biddeford School Committee's) has them read
from there (pipeline/agenda_minutes.py); what each agenda linked is kept in
meetings/page_status.json (agenda_minutes), so a past agenda isn't read again.

Entries with a document but no date or no board are listed in the run's
summary, not guessed at; so is an entry that names another body than the
board ("Curriculum Subcommittee", "Negotiation Team") under a name
[page_meetings.bodies] doesn't map, rather than filed under the board.

Usage:
    python -m pipeline.fetch_page_meetings [--town methuen]
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

from pipeline import agenda_minutes, apptegy, linkpage, listing_guard, meeting_reader, revize
from pipeline.fetch_finalsite_meetings import DOWN_AFTER, update_documents
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import merge, slugify, unique_slug
from pipeline.filelist import title_for
from pipeline.http import FetchError
from pipeline.waiting import Waiting



def page_settings(settings: dict, value) -> tuple[str, dict]:
    """A page of [page_meetings.pages]: its board, and the settings it's read with (the table's, with its own
    over them). Its other_pages are its own, never the table's."""
    if isinstance(value, str):
        return value, {**settings, "other_pages": []}
    return value["board"], {**settings, "other_pages": [],
                            **{key: value[key] for key in linkpage.PAGE_SETTINGS if key in value}}


def new_meeting(store: dict, found: dict, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": f"{linkpage.SOURCE}-{found['key']}",
        "source": linkpage.SOURCE,
        "source_url": found["page_url"],
        "source_name": found.get("source_name") or settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{found['date']}-{slugify(found['body'])}", store),
        "date": found["date"],
        "body": found["body"],
        # The time the page gives, so a meeting's first record doesn't show it as a change.
        "start_time": found.get("start_time"),
        "end_time": None,
        "location": "",
    }
    store[meeting["id"]] = meeting
    return meeting


def read(job: Run) -> dict:
    client, now, stamp, store = job.client, job.now, job.stamp, job.store
    storage, previous = job.storage, job.previous
    today = now.date().isoformat()
    settings = job.settings
    since = str(settings["since"])
    recent = (now.date() - timedelta(days=settings.get("recheck_days", 60))).isoformat()

    errors, found, unrecognized = [], [], []
    short_links = apptegy.ShortLinks(client, previous.get("short_links", {}), errors)

    def pages_of(page: str, url: str) -> tuple[list[tuple[str, str]], bool]:
        # An Apptegy folder of years: its years from since on, each a page read with it, and in each year
        # its folders named for one kind of document ("Agendas", "Minutes": Sutton's school years). And whether
        # every one of them could be read.
        read, whole = [], True
        for year_url in apptegy.year_folders(page, url, since):
            try:
                year_page = client.get(year_url).text
            except FetchError as e:
                errors.append(str(e))
                whole = False
                continue
            read.append((year_page, year_url))
            for kind_url in apptegy.kind_folders(year_page, year_url):
                try:
                    read.append((client.get(kind_url).text, kind_url))
                except FetchError as e:
                    errors.append(str(e))
                    whole = False
        return read, whole

    pages = [(settings["page_url"], None, settings),
             *((url, *page_settings(settings, value)) for url, value in settings.get("pages", {}).items())]
    listings = listing_guard.Listings(previous, (url for url, _, _ in pages))
    for url, board, read_with in pages:
        more, whole = [], True
        for other in read_with.get("other_pages", []):
            try:
                other_page = client.get(other).text
            except FetchError as e:
                errors.append(str(e))
                whole = False
                continue
            folders, read_all = pages_of(other_page, other)
            more += [(other_page, other), *folders]
            whole = whole and read_all
        try:
            page = client.get(url).text
        except FetchError as e:
            if board is None:
                raise
            errors.append(str(e))
            continue
        folders, read_all = pages_of(page, url)
        more, whole = folders + more, whole and read_all
        on_page, not_read = linkpage.meetings(page, url, read_with, board, more, short_links.resolve)
        if not on_page:
            # A page lists at least the current year's meetings: none means its layout changed.
            if board is None:
                raise FetchError(f"{url}: no meetings found")
            errors.append(f"{url}: no meetings found")
        # A page read only in part (its other pages or folders failed) takes its meetings off only once that has
        # held for listing_guard.SHORT_RUNS days, and fails the step until then.
        listings.read(url, len(on_page), whole)
        found += [{**m, "page_url": url, "source_name": read_with["source_name"]} for m in on_page]
        unrecognized += not_read

    # A board that links its minutes only from the next meeting's agenda (pipeline/agenda_minutes.py).
    in_agendas = settings.get("minutes_in_agenda", False)
    minutes_in_agendas = previous.get("agenda_minutes", {}) if in_agendas else {}
    if in_agendas:
        agenda_minutes.link(client, found, since, today, minutes_in_agendas, errors)

    created, listed = 0, set()
    for item in found:
        if item["date"] < since:
            continue
        meeting = store.get(f"{linkpage.SOURCE}-{item['key']}")
        if meeting is None:
            meeting = new_meeting(store, item, settings, stamp)
            created += 1
        fields = {k: v for k, v in item.items() if k not in ("key", "name", "start_time", "page_url", "source_name")}
        fields["source_url"] = item["page_url"]
        if item["start_time"]:
            fields["start_time"] = item["start_time"]
        merge(meeting, {**fields, "title": title_for(item["body"], item["special"]), "posted_title": item["name"],
                        "listed": True}, stamp, track=True)
        meeting["last_seen"] = stamp
        listed.add(meeting["id"])

    # An upcoming meeting no longer on its page was most likely called off or moved: taken off only where its page
    # was read in full and isn't short (pipeline/listing_guard.py). One of a page no longer in the config is the
    # main page's.
    listings.unlist((m for m in store.values() if m.get("source") == linkpage.SOURCE), listed, today, stamp,
                    lambda m: m.get("source_url") if m.get("source_url") in listings.keys else settings["page_url"])

    counts = {"added": 0, "changed": 0, "checked": 0, "downloads": 0, "down": 0, "down_retries": 0}
    limit, waiting = settings.get("max_documents_per_run", 60), Waiting()
    tries = revize.Tries(previous.get("failed_files"), today)
    errors += tries.notes
    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"]), reverse=True):
        if meeting.get("source") != linkpage.SOURCE or meeting["date"] < since:
            continue
        # Rechecks of saved Docs don't count: they are bounded by recheck_days, and would hold up the backlog.
        if counts["downloads"] - counts["checked"] >= limit or counts["down"] >= DOWN_AFTER:
            waiting.add(meeting["date"], sum(1 for kind, field in (("agenda", "agendas"), ("minutes", "minutes"))
                                             if meeting.get(f"{kind}_url") and not meeting.get(field)
                                             and not (kind == "agenda" and meeting["status"] == "cancelled")
                                             and not tries.given_up(meeting[f"{kind}_url"])))
            continue
        # Saved as posted by whoever posts its page ("the Manchester School District website").
        update_documents(client, meeting, storage, {**settings, "source_name": meeting.get("source_name") or settings["source_name"]},
                         today, recent, stamp, counts, errors, tries)

    status = {
        "updated_at": stamp,
        "meetings_listed": len(found),
        "meetings_created": created,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        "documents_rechecked": counts["checked"],
        "downloads": counts["downloads"],
        **waiting.status("documents"),
        "requests": getattr(client, "request_count", None),
        # Entries with a document but no date, or no board, or another body's name: add the board to
        # [page_meetings.bodies] if it's one.
        **new_names("unrecognized", unrecognized, previous),
        "errors": errors,
        # Each file that failed, with its tries (revize.Tries): one given up isn't asked for again until a week on.
        "failed_files": tries.kept(),
        # What each page listed, and those that listed none or under half as many as before.
        **listings.status(),
        # Where each short link on the pages leads, so it isn't asked again.
        "short_links": dict(sorted(short_links.used.items())),
        # The minutes each agenda links ([page_meetings] minutes_in_agenda), so a packet isn't read again.
        **({"agenda_minutes": dict(sorted(minutes_in_agendas.items()))} if in_agendas else {}),
    }
    return status


READER = Reader("page_meetings", None, "The board's documents page",
                unplaced=("new_unrecognized", "No date or no listed board for {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
