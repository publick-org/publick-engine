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

A board that gives each meeting a page of its own under its page of agendas
and minutes ([page_meetings] child_pages, a SharpSchool site's: Quincy Public
Schools' /school_committee/agendas_and_minutes, a page a school year and under
it a page a meeting) has its meetings read from those pages
(pipeline/sharpschool.py): each page under it whose title dates it from since
on is a meeting, its time, agenda, minutes and recording read from the page's
own content (child_entries()). A year's page whose meetings the page doesn't
link is read for them. A meeting's page is read once, and again each run while
its meeting is upcoming or within recheck_days and has no minutes, at most
max_child_pages_per_run (default 20) a run, newest first; what each said is
kept in meetings/page_status.json (child_pages), so a page not read again
still lists its meeting. The board's page itself is read for its own content
only, not its menus.

An entry dated more than FUTURE_DAYS ahead that links a recording or minutes
can't be what its date says (a district's "October 1, 2027" for a meeting of
2026): it is reported, not recorded.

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
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import agenda_minutes, apptegy, dates, linkpage, listing_guard, meeting_reader, revize, sharpschool
from pipeline.fetch_finalsite_meetings import DOWN_AFTER, update_documents
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import merge, slugify, unique_slug
from pipeline.filelist import title_for
from pipeline.http import FetchError
from pipeline.waiting import Waiting



# How far ahead an entry with a recording or minutes is taken for misdated, not recorded.
FUTURE_DAYS = 90


def kept_child_pages(kept) -> dict:
    """The meetings' pages a run kept (child_entries()), each checked: one that can't be read is dropped, so its page
    is read again."""
    def readable(entry) -> bool:
        return (isinstance(entry, dict) and isinstance(entry.get("links"), list) and isinstance(entry.get("raw"), str)
                and isinstance(entry.get("name"), str) and isinstance(entry.get("date"), (str, type(None))))

    found = {}
    for url, value in (kept or {}).items() if isinstance(kept, dict) else ():
        entries = value.get("entries") if isinstance(value, dict) else None
        if (isinstance(entries, list) and entries and all(readable(e) for e in entries)
                and isinstance(value.get("read"), str)):
            found[url] = {"entries": [{k: e.get(k) for k in ("date", "name", "time", "links", "raw")} for e in entries],
                          "read": value["read"]}
    return found


def child_entries(client, page: str, url: str, settings: dict, kept: dict, today: str, errors: list[str],
                  tries: revize.Tries) -> tuple[list[dict], dict, bool]:
    """The meetings of a board's page whose meetings each have a page under it ([page_meetings] child_pages): an
    entry a meeting on a meeting's page (sharpschool.meeting_entries()), those read before (kept: {page: {"entries",
    "read"}}) where they needn't be read again; what to keep for the next run, the pages still linked; and whether
    every one could be read. A page is read when it's new, or its meeting is upcoming or within recheck_days and has no minutes,
    newest first, at most max_child_pages_per_run a run. A meeting's page that fails has its tries counted with the
    files' (revize.Tries, as a page): given up after three runs, it's asked for again a week on, and doesn't hold the
    board's page as read only in part meanwhile."""
    since = str(settings["since"])
    recent = (date.fromisoformat(today) - timedelta(days=settings.get("recheck_days", 60))).isoformat()
    limit = settings.get("max_child_pages_per_run", 20)
    linked = sharpschool.child_pages(page, url)
    pages: dict[str, tuple[str, str]] = {}
    years: list[str] = []
    whole = True

    def take(found: list[dict]) -> None:
        for link in found:
            day = sharpschool.meeting_date(link["text"])
            if day:
                if day.day.isoformat() >= since:
                    pages.setdefault(link["url"], (day.day.isoformat(), link["text"]))
            elif (year := dates.folder_year(link["text"])) and year >= int(since[:4]):
                years.append(link["url"])

    take(linked)
    for year_url in list(years):
        # A year's page whose meetings the board's page doesn't link (a menu that shows one level): read for them.
        if any(sharpschool.under(link["url"], year_url) for link in linked):
            continue
        try:
            take(sharpschool.child_pages(client.get(year_url).text, year_url))
        except FetchError as e:
            errors.append(str(e))
            whole = False
    out: dict[str, dict] = {}
    read = 0
    for child, (day, label) in sorted(pages.items(), key=lambda p: (p[1][0], p[0]), reverse=True):
        before = kept.get(child)
        tries.seen(child)
        due = before is None or ((before["entries"][0]["date"] or day) >= recent and not any(
            linkpage.kind_of(link["text"], settings) == "minutes" for link in before["entries"][0]["links"]))
        if due and tries.given_up(child):
            due = False
        elif due and read < limit:
            read += 1
            try:
                child_page = client.get(child).text
                if not sharpschool.content(child_page):
                    errors.append(f"{child}: a meeting's page with no content where SharpSchool's pages have it "
                                  "(ptl_page); its template may have changed")
                out[child] = {"entries": sharpschool.meeting_entries(child_page, child, label), "read": today}
                tries.worked(child)
                continue
            except FetchError as e:
                errors.append(str(e))
                tries.failed(child, e, file=False)
                whole = False
        elif due and before is None:
            whole = False
        if before is not None:
            out[child] = before
    return [entry for c in out.values() for entry in c["entries"]], out, whole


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
    child_kept, children = kept_child_pages(previous.get("child_pages")), {}
    tries = revize.Tries(previous.get("failed_files"), today)
    errors += tries.notes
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
            # Its meetings' pages, as the last run knew them, kept for the next.
            children.update({c: v for c, v in child_kept.items() if sharpschool.under(c, url)})
            continue
        folders, read_all = pages_of(page, url)
        more, whole = folders + more, whole and read_all
        given = []
        if read_with.get("child_pages"):
            # Its meetings' own pages; the page itself for its content only, not its menus of the site's pages.
            given, kept_here, read_all = child_entries(client, page, url, read_with, child_kept, today, errors, tries)
            children.update(kept_here)
            whole = whole and read_all
            page = sharpschool.content(page) or page
        on_page, not_read = linkpage.meetings(page, url, read_with, board, more, short_links.resolve, given)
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
    ahead = (now.date() + timedelta(days=FUTURE_DAYS)).isoformat()
    for item in found:
        if item["date"] < since:
            continue
        if item["date"] > ahead and (item.get("video_id") or item.get("minutes_url")):
            unrecognized.append(f"{item['name'] or item['body']} ({item['date']}): dated more than {FUTURE_DAYS} days "
                                "ahead, with a recording or minutes")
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
        # What each meeting's own page said ([page_meetings] child_pages), so a page isn't read again each run.
        **({"child_pages": dict(sorted(children.items()))} if children else {}),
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
