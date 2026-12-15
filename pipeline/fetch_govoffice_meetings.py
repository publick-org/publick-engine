"""Collect a town's agendas and minutes from its GovOffice website (Catalis's government websites).

The town's boards post their agendas and minutes as files on pages of the site, which its menu links: Alna's
"Planning Board minutes", Bridgewater's "Selectboard Agendas", Charlotte's "2026 PC Meeting Minutes" (see
pipeline/govoffice.py for how a page and its files read). [govoffice_meetings] needs only the site:

  [govoffice_meetings]
  site_url = "https://alna.maine.gov"
  source_name = "Town of Alna"
  since = "2026-01-01"
  # pages = { "https://alna.maine.gov/index.asp?SEC=..." = "Planning Board" }   a page the menu doesn't link, or
  #                                                                             names otherwise
  # skip_pages = ["https://alna.maine.gov/index.asp?SEC=..."]                    a page the menu links that isn't one

Reading. Each run reads the homepage's menu, and every page in it that names agendas or minutes, is under an entry
that does, or is named for a public body (a board's own page, whose files say what they are), so a page the clerk adds
(next year's) is read without a change to the config. On each page it reads the files, the document manager folders
it shows, and the pages it links that name agendas, minutes or only their years, or its own board and a year
("2026 Board of Selectmen Meetings"); on a page named for agendas or minutes, each item it lists; on a hub (a page that
names no board) or the site's calendar of meetings, the boards' own pages it links, and each meeting its listing shows,
its files the board's its title names. A page's own pages are read with it; a page is read once a run, its address in
one form. A year's page from before last year (or since's year, if later) is left to the archive's listing pass; a
page whose files are all from before last year is read weekly.

What each page holds (its files: address, label, board, the kind its page says) is kept in the status (snapshot), and
a run reads the pages this pass hasn't, up to max_pages_per_run (default 60), so a site with more pages than that is
read over several nights; what's kept of a page is its files dated from since on, and the rest by label alone. The
meetings are made only from a whole pass, every page read (one a run's limit cuts short is read on from where it
stopped the next night: cursors, in the status): never from part of a site, so what a night happens to read never
decides a meeting's board, files or day. A page two pages link is asked for once a night and read as each one's. A
page that fails is taken as it last was, or, new to the snapshot, read again on the next nights and after PAGE_TRIES
left out; a page that had files and is gone or empty is taken as it was for PAGE_TRIES nights; a pass with such a
page unlinks only a file it gives elsewhere. A menu with no pages of agendas or minutes is no pass. A page skipped
(skip_pages) is skipped wherever it's linked; pages and skip_pages are compared without their host (a site can
redirect to another address). A status entry not in the shape this reader writes is dropped.

Meetings. A file is taken only where its label and its name say nothing but what a meeting's agenda or minutes would
(govoffice.clean(): the date and time, its board's name or initials, the town's name, the words for a meeting, its
kind and standing, a hearing's or site visit's subject): anything else, and what it is or whose can't be told, so it's
left out (another board's initials, "RPC" on the Planning Commission's page, aren't its). Each such file dated since or later that is an agenda or minutes (govoffice.document(): its own words say which,
its page's kind only for a label that's a date alone and a file name that says nothing else, and a day with a year it
can read) is a document of its board's meeting that day. Its board is its page's (or the item's or folder's, where
they name one), and must be one of the boards the site's menu names (or a board's own page a hub links): a name a
page, folder or calendar title leaves that isn't one is no board, and its files are left out. A board written short
("DRB", "trails") is the board it shortens of those the menu names; a calendar title's board with a typo is the menu's
board it nearly matches (a letter off in a word of four letters or more, never a number, numeral or
abbreviation); boards with only pages of agendas and only pages of minutes, one name inside the other's, are
one; two of the menu's a typo apart are one. A file whose words name another of the site's boards and not its page's
("PB" on the Select Board's page, a word only another's name has: "Planning Agenda"), another body at all ("Budget
Committee Minutes", "ZBA Agenda" on the Select Board's page), or the town meeting ("ATM Minutes"), isn't taken for its
page's board; nor is a file two boards' pages list (a joint meeting's), or one dated last January or February first
read near the same day this year (which year's it is can't be told). A page of the town meeting's is no board's;
the Select Board's names (Select Board, Selectboard, Board of Selectmen) are one; nor is a file two pages give two kinds its own words don't settle.
A hearing, site visit, workshop or executive session, where its label's subject says so (not an aside: "Revised Agenda
(Public Hearing added)" is the regular meeting's), is a meeting of its own beside the board's regular meeting that
day, titled for what it is, where both have files of one kind; otherwise its files are the day's meeting's (a public
hearing and a hearing are one kind). Of a meeting's files of one kind, the approved or final is taken over a revised
one, over one that says neither, over a draft (govoffice.standing()); two that rank the same may be two meetings' (a
5:45 and a 6:30), and neither is taken; nor is either where one says it's a special meeting's and another doesn't. A
meeting is special where a file it keeps says "special meeting" (not a special permit). A meeting whose
agenda says it was cancelled (its label saying nothing else but the date and the board: not "Public Hearing
(Cancelled)", "Item 4 cancelled" or "Zoom cancelled"), and that has no minutes, is cancelled; a hearing's cancelled
agenda doesn't cancel the regular meeting it's part of. What the reader can't tell is
listed in the status (unrecognized) and warned of once, not guessed at.

After a whole pass, the store is brought to the site's meetings (reconcile()): a meeting is matched by its board (as
pipeline/identity.py compares boards, spaces and case aside), day and kind, made where the store has none, and linked
to the files the pass gives it. Each file is one meeting's, of one kind: a file the pass gives another meeting or kind
(relabelled to another day, moved to another kind or board) leaves the one it was in, whose saved copies of it are set
aside, and is saved again for the meeting it's given (an address can be reused for another file). Two meetings the
store takes for one board are one. After a pass with no failing page, an upcoming meeting (today or
later) has a file the site hasn't listed at all on PAGE_TRIES passes running unlinked (one page's error one night
isn't the file taken down, nor is a file still listed that the reader can't place: an agenda beside its packet), and one left with none is marked no longer listed; a past one keeps a file the site no
longer lists (a calendar lists only meetings ahead), and is marked no longer listed only once its files have all
moved to other meetings, or been replaced (a whole pass giving its board a new file of that kind within three days of
it: a misdated file the clerk replaced). Saved copies of a file a meeting no longer has are set aside (withdrawn_agendas,
withdrawn_minutes: kept, not shown), and come back with the file. This is for meetings from the
first year a nightly run reads; an older meeting is only given a file no meeting has, as its year's pages aren't read
nightly.
A meeting has no time or place: the files don't give them.

Saving. Each meeting's agenda and minutes are saved as the town posted them (a Word file as a PDF of its text), newest
meeting first, up to max_documents_per_run (default 60) files asked for a run, whether or not they're read; an
upcoming meeting's agenda is asked for again each run, and saved again when it changed; the same file at a new
address is that address's copy. A file that can't be read is
tried on the next two runs, then weekly, six times in all (failed, in the status). A refusal (HTTP 403, 429) stops
the run: no more pages or files are asked for.

The homepage not being a GovOffice site's (its marks gone: the town moved platforms) fails the run.

The sites are Catalis's, on a few shared servers: the reader names its vendor ("govoffice"), so a network's vendor
gate (pipeline/http.py VendorGate) limits how many towns read them at once. Requests to a site are spaced
request_delay (default 10) seconds apart, as the sites' robots.txt asks (Crawl-delay: 10, which pipeline/robots.py
reads too).

Usage:
    python -m pipeline.fetch_govoffice_meetings [--town alna]
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from pipeline import dates, finalsite, govoffice, identity, meeting_reader, wordfile
from pipeline.filelist import title_for
from pipeline.http import LISTING_ENV, FetchError
from pipeline.meeting_reader import Reader, Run, new_names
from pipeline.meeting_store import add_document, merge, save_document, sha256, slugify, unique_slug
from pipeline.waiting import Waiting

# A file that can't be read is tried on TRIES runs in a row, then once every RETRY_DAYS, GIVE_UP times in all.
TRIES = 3
RETRY_DAYS = 7
GIVE_UP = 6
# A page whose files, when last read, had none dated last year or later (an archive of years past, whatever it's
# called) is read every ARCHIVE_DAYS, not nightly.
ARCHIVE_DAYS = 7
KINDS = (("agenda", "agendas"), ("minutes", "minutes"))
# A page new to the snapshot that fails is read again the next night, PAGE_TRIES nights in all, then left out of
# the pass (which then unlinks only what it gives elsewhere).
PAGE_TRIES = 3
# The most of a page's files the status keeps by label, that the reader couldn't tell.
UNRECOGNIZED = 300
# The addresses kept of each page's files, to tell a file still listed from one taken down.
LISTED = 5000
# A refusal from the shared servers (HTTP 403, 429) stops the run's downloads.
REFUSED = (403, 429)
# What tells a board's two meetings of a day apart, in a file's words: a hearing, a site visit, a workshop.
# A meeting of a kind of its own beside a board's regular meeting that day. (A special meeting is a flag, not a kind:
# a board's day with one is one meeting.)
VARIANT = re.compile(r"\b(?:public hearings?|hearings?|site visits?|workshops?|executive sessions?)\b", re.I)


def compact(board: str) -> str:
    return govoffice.compact(board)


def first_year(since: str, today: date) -> str:
    """The first year whose pages a nightly run reads: last year's, or since's if later; the archive's listing pass
    (LISTING_ENV) reads back to since."""
    return since[:4] if os.environ.get(LISTING_ENV) else str(max(int(since[:4]), today.year - 1))


def same_words(a: str, b: str) -> bool:
    """Whether two names are one board's in other words: the same words in another order ("Board of Health", "Health
    Board"), a word cut short ("Conservation Comm.", "Rec Committee"), "Zoning" before a Board of Appeals."""
    def words(name: str) -> list[str]:
        return sorted(w for w in re.findall(r"[a-z]+", name.lower().replace("'s", ""))
                      if w not in ("of", "the", "and", "s"))
    x, y = words(a), words(b)
    if "appeals" in x and "appeals" in y:
        x, y = [w for w in x if w != "zoning"], [w for w in y if w != "zoning"]
    if len(x) != len(y) or not x:
        return False
    rest = list(y)
    for w in x:
        match = next((v for v in rest if v == w or (min(len(v), len(w)) >= 3 and (v.startswith(w) or w.startswith(v)))),
                     None)
        if match is None:
            return False
        rest.remove(match)
    return True


def one_board(pages: list[dict]) -> dict[str, str]:
    """Boards one of which has only pages of agendas and the other only of minutes, one's name inside the other's
    (Bridgewater's "Cemetery Commissioner" agendas and "Cemetery Commission" minutes; "Assessors" and "Board of
    Lister's Assessors"): each name to the one they're shown as, the longer."""
    kinds: dict[str, set] = {}
    for page in pages:
        if page.get("board") and not page.get("given") and page["kind"]:
            kinds.setdefault(page["board"], set()).add(page["kind"])
    only = {b: next(iter(k)) for b, k in kinds.items() if len(k) == 1}

    def same(a: str, b: str) -> bool:
        # One name inside the other, the rest naming no other body: "Commission"/"Commissioner", "Assessors"/"Board
        # of Lister's Assessors"; not "Planning Commission"/"Regional Planning Commission".
        short, long = sorted((govoffice.select_name(compact(a)), govoffice.select_name(compact(b))), key=len)
        if short == long or same_words(a, b):
            return True
        if short not in long:
            return False
        rest = long.replace(short, "", 1)
        return rest in ("er", "ers", "s") or rest.startswith("boardof")

    found = {}
    for a, kind in only.items():
        if kind != "agenda":
            continue
        matches = [b for b, other in only.items() if other == "minutes" and same(a, b)]
        back = [c for c, other in only.items() if matches and other == "agenda" and same(c, matches[0])]
        if len(matches) == 1 and back == [a]:
            longer = max(a, matches[0], key=len)
            found[a], found[matches[0]] = longer, longer
    return found


def read_pages(job: Run, since: str, previous: dict | None = None) -> tuple[list[dict], list[str], int, dict]:
    """A night's reading of the site, adding to the snapshot of what each of its pages holds, kept in the status
    across nights: the files, once complete (every page read in this pass, over as many nights as the pages take), in
    the menu's order, each {"url", "label", "board", "kind", "year", "page_kinds"}; else None. Also the errors, the
    pages read, and what the status keeps: snapshot (each page of the menu: when it was read, its own and its own
    pages' files, its newest file's day), done (the pages read in this pass), archive (each page found to be an
    archive of past years, and when it was last read).

    Each night reads the pages this pass hasn't, in the menu's order, each with its own pages, until
    max_pages_per_run; a page the limit cuts short is read on from where it stopped the next night (the status's
    cursors: its pages left, those read, and its files so far), and is taken as read only once all of it is. A page
    that fails is read again the next night, or, where the snapshot has it from before, taken as it was. A
    refusal (HTTP 403, 429) stops the night."""
    client, settings, previous = job.client, job.settings, previous or {}
    town = (job.config.get("town") or {}).get("name") or ""
    today = job.now.date()
    home = client.get(settings["site_url"])
    if not govoffice.is_govoffice(home.text):
        raise FetchError(f"{settings['site_url']}: not a GovOffice site (its marks are gone)")
    years_from = f"{first_year(since, today)}-01-01"
    site = getattr(home, "url", None) or settings["site_url"]
    menu = govoffice.menu(home.text, site)
    # Addresses the config gives, compared without their host: a site's address can redirect to another
    # (www.charlottevt.org to charlottevt.org), and the site's own host is the one asked.
    skip_keys = {place(govoffice.address(u, site)) for u in settings.get("skip_pages", [])}
    given = {place(govoffice.address(u, site)): (on_site(govoffice.address(u, site), site), b)
             for u, b in settings.get("pages", {}).items()}
    # A page of the town meeting's (its warrants and minutes, under the Select Board's entry) is no board's.
    pages = [p for p in govoffice.document_pages(menu, years_from) if place(p["url"]) not in skip_keys
             and not TOWN_MEETING.search(p["name"])]
    pages = [{**p, "board": given[place(p["url"])][1], "given": True} if place(p["url"]) in given else p for p in pages]
    pages += [{"url": url, "name": board, "board": board, "kind": govoffice.page_kind(board), "given": True}
              for key, (url, board) in given.items() if key not in {place(p["url"]) for p in pages}]
    same = one_board(pages)
    pages = [{**p, "board": same.get(p["board"], p["board"])} for p in pages]
    tops_urls = [p["url"] for p in pages]
    if not tops_urls:
        # A menu with no pages of agendas or minutes (a maintenance page with the site's marks) is no pass at all:
        # what's kept from before is kept as it was.
        kept = {k: previous[k] for k in ("archive", "snapshot", "failing", "done", "cursors", "suspects",
                                         "sub_failing", "partial_so_far") if k in previous}
        return None, ["The site's menu lists no pages of agendas or minutes: nothing is read, and no meeting "
                      "changed"], 0, {**kept, "refused": False, "complete": False, "partial": False, "boards": [],
                                      "initials": [], "unrecognized_files": [],
                                      "listed_files": [], "rejected_files": {}}
    listing = bool(os.environ.get(LISTING_ENV))
    # The status as kept, each part as this reader writes it: what isn't (an older or damaged status) is dropped.
    archive = {u: d for u, d in mapping(previous.get("archive")).items() if u in tops_urls and is_day(d)}
    snapshot = {u: {**s, "files": [f for f in s["files"] if is_file(f)],
                    "unrecognized": [x for x in s.get("unrecognized") or [] if isinstance(x, str)]
                    if isinstance(s.get("unrecognized"), list) else [],
                    "listed": [x for x in s.get("listed") or [] if isinstance(x, str)]
                    if isinstance(s.get("listed"), list) else [],
                    "moved": [x for x in s.get("moved") or [] if isinstance(x, str)]
                    if isinstance(s.get("moved"), list) else [],
                    "mismatch": [x for x in s.get("mismatch") or [] if isinstance(x, str)]
                    if isinstance(s.get("mismatch"), list) else []}
                for u, s in mapping(previous.get("snapshot")).items()
                if u in tops_urls and isinstance(s, dict) and isinstance(s.get("files"), list)}
    # Pages that failed, or came back empty or gone where they had files, and on how many nights: after PAGE_TRIES,
    # the pass goes on without them (a page new to the snapshot) or takes them as they are.
    failing = {u: n for u, n in mapping(previous.get("failing")).items() if u in tops_urls and isinstance(n, int)}
    # The pages this pass has read: each with what it holds in the snapshot, or left out after failing.
    done = [u for u in previous.get("done") or [] if u in tops_urls and (
        u in snapshot or failing.get(u, 0) >= PAGE_TRIES)] if isinstance(previous.get("done"), list) else []
    partial = (bool(previous.get("partial_so_far")) or any(u not in snapshot for u in done)) and bool(done)
    # The pages this pass takes as they were (failing, or gone or empty where they had files): what they list gives no
    # file a meeting it hasn't.
    stale = {u for u in previous.get("stale_so_far") or [] if u in done} \
        if isinstance(previous.get("stale_so_far"), list) else set()
    # Pages under a menu page that failed, and on how many nights.
    sub_failing = {u: n for u, n in mapping(previous.get("sub_failing")).items() if isinstance(n, int)}
    # Pages a night's limit cut short: where to read on from.
    cursors = {u: c for u, c in mapping(previous.get("cursors")).items() if u in tops_urls and is_cursor(c)}
    # Files dated last January or February first read near the same day this year (govoffice.new_year_slip()): never
    # taken, as the reader can't tell which year's they are.
    suspects = {u for u in previous.get("suspects") or [] if isinstance(u, str)} \
        if isinstance(previous.get("suspects"), list) else set()
    # (Only a file new to the snapshot: one read before, when its day was far from this year's, stays as it was.)
    seen_before = {f["url"] for s in snapshot.values() for f in s["files"]} | \
        {u for s in snapshot.values() for u in s.get("listed", [])}

    def due(url: str) -> bool:
        return listing or url not in archive or (today - date.fromisoformat(archive[url])).days >= ARCHIVE_DAYS

    limit, read, errors = settings.get("max_pages_per_run", 60), 0, []
    # What each page asked for tonight gave: its text, or the error's status (None for one that failed). A page two
    # pages link is asked for once, and read as each one's.
    fetched: dict[str, tuple[str | None, int | None]] = {}
    refused, stopped = False, False
    boards_initials = {i for p in pages if p["board"] for i in govoffice.initials(p["board"])}
    # The initials the menu itself writes ("CCC" for Charlotte's Conservation Commission).
    boards_initials |= {w for e in menu for w in re.findall(r"\b[A-Z]{2,5}\b", e["name"])}

    for top in pages:
        if top["url"] in done:
            continue
        resume = cursors.get(top["url"])
        if not resume and not due(top["url"]) and top["url"] in snapshot:
            done.append(top["url"])
            continue
        if refused or read >= limit:
            stopped = True
            break
        files: dict[str, dict] = dict(resume["files"]) if resume else {}
        stack = list(resume["stack"]) if resume else [top]
        failed, gone, cut = bool(resume and resume.get("failed")), False, False
        top_asked = set(resume["asked"]) if resume else set()

        def add(found: list[dict], page: dict, text: str, files: dict[str, dict]) -> None:
            if not page["board"]:
                # A hub's listing of meetings: each file is its meeting's board's, as the meeting's title names it.
                found = [{**f, "board": title_board(f["title"]), "item": f["title"]}
                         for f in govoffice.meeting_items(text, page["url"])]
                found = [f for f in found if f["board"]]
            elif page.get("item"):
                # An item of a calendar or listing of meetings: its files are that meeting's, or the minutes before.
                found = [{**f, "item": page["name"]} for f in found]
            year = page_year(page)
            for f in found:
                board = f.get("board", page["board"])
                if f["url"] in files:
                    files[f["url"]]["page_kinds"] = sorted({*files[f["url"]]["page_kinds"], page["kind"] or ""})
                elif board:
                    files[f["url"]] = {"url": f["url"], "label": f["label"][:200], "board": board, "kind": page["kind"],
                                       "year": year, "page_kinds": [page["kind"] or ""],
                                       # A board's own page a hub links: its board is one the site names.
                                       **({"board_page": True} if page.get("from_hub") else {}),
                                       **({"file": f["file"][:200]} if f.get("file") else {}),
                                       **({"item": f["item"][:200]} if f.get("item") else {}),
                                       # The kind of meeting its page's or folder's name says ("Executive Session
                                       # Minutes", "Workshop Agendas", "Special Meeting Agendas").
                                       **({"page_variant": pv} if (pv := page_variant(page)) else {})}

        while stack:
            if read >= limit:
                cut = True
                break
            page = stack.pop(0)
            if page["url"] in top_asked or place(page["url"]) in skip_keys:
                continue
            top_asked.add(page["url"])
            if page["url"] not in fetched:
                try:
                    fetched[page["url"]] = (client.get(page["url"]).text, None)
                except FetchError as e:
                    errors.append(str(e))
                    fetched[page["url"]] = (None, getattr(e, "status", None))
                else:
                    read += 1
            text, status = fetched[page["url"]]
            is_top = page is top or page["url"] == top["url"]
            if text is None:
                # A refusal: of the reader, where it's a top page's or the server's own rate limit (429); one item's
                # 403 is that item's failure, not the site refusing the reader.
                if status == 429 or (status in REFUSED and is_top and failing.get(top["url"], 0) < PAGE_TRIES):
                    # (A menu page refused on PAGE_TRIES nights is a page of its own the reader can't see, a
                    # members-only page: it fails, as one erring does, and the site goes on without it.)
                    if status != 429:
                        failing[top["url"]] = failing.get(top["url"], 0) + 1
                    refused = True
                    break
                if status not in (404, 410):
                    sub_failing[page["url"]] = sub_failing.get(page["url"], 0) + 1
                    # A page under it that keeps failing (a broken link) is left out after PAGE_TRIES nights, as one
                    # gone is: it doesn't hold its page back for good.
                    if is_top or sub_failing[page["url"]] < PAGE_TRIES:
                        failed = True
                    else:
                        partial = True  # (left out: what it holds isn't known, so the pass unlinks nothing)
                elif is_top:
                    gone = True
                continue
            if not page.get("folder"):
                sub_failing.pop(page["url"], None)
            more = []
            if page.get("folder"):
                try:
                    found, folders = govoffice.folder(json.loads(text), page["url"])
                except (ValueError, AttributeError, TypeError, KeyError):
                    errors.append(f"{page['url']}: not a folder's listing")
                    sub_failing[page["url"]] = sub_failing.get(page["url"], 0) + 1
                    if sub_failing[page["url"]] < PAGE_TRIES:
                        failed = True
                    else:
                        partial = True
                    continue
                sub_failing.pop(page["url"], None)
                add(found, page, text, files)
                more = [folder_entry(page, f) for f in folders if govoffice.follows(f["name"], years_from)]
            else:
                add(govoffice.attachments(text, page["url"]), page, text, files)
                more = [{**page, "url": url, "folder": True, "names": [page["board"]] if page["board"] else []}
                        for url in govoffice.docman_folders(text, page["url"])]
                if not page.get("item"):
                    # The menu's own pages are read as such, not as this page's items.
                    more += [i for i in item_pages(text, page, years_from) if i["url"] not in tops_urls]
            stack = more + stack
        if refused:
            stopped = True
            break
        cursors.pop(top["url"], None)
        if cut:
            # Read on from here the next night.
            cursors[top["url"]] = {"stack": stack, "asked": sorted(top_asked), "files": files, "failed": failed}
            stopped = True
            break
        dated, other, newest = [], [], ""
        for f in files.values():
            doc = govoffice.document(f["label"], f["url"], f["kind"], today, f["year"], boards_initials, f.get("file"),
                                     f["board"])
            if doc and f["url"] not in seen_before and govoffice.new_year_slip(
                    date.fromisoformat(doc["date"]), today, doc["kind"]):
                suspects.add(f["url"])
            if doc:
                newest = max(newest, doc["date"])
            (dated if doc and doc["date"] >= since else other if not doc else []).append({**f, "date": doc and doc["date"]})
        if not failed and (gone or not dated) and (snapshot.get(top["url"]) or {}).get("files"):
            # A page that had files, gone or empty tonight (a site's maintenance page, an error shown as a page):
            # taken as it was for PAGE_TRIES nights, then as it is.
            failing[top["url"]] = failing.get(top["url"], 0) + 1
            if failing[top["url"]] < PAGE_TRIES:
                errors.append(f"{top['url']}: no files where it had some; taken as it was")
                partial = True
                stale.add(top["url"])
                done.append(top["url"])
                continue
        if failed:
            # Taken as it last was, or, a page new to the snapshot, read again the next night, and after PAGE_TRIES
            # nights left out of the pass. Either way the pass unlinks only what it gives elsewhere (partial): what
            # the page holds now isn't known.
            partial = True
            if top["url"] in snapshot:
                stale.add(top["url"])
                done.append(top["url"])
            else:
                failing[top["url"]] = failing.get(top["url"], 0) + 1
                if failing[top["url"]] >= PAGE_TRIES:
                    done.append(top["url"])
                else:
                    stopped = True
            continue
        failing.pop(top["url"], None)
        # What's kept of the page: the files the reader can date from since on, each with the kind its page says;
        # the rest by label alone, for the run's summary (at most UNRECOGNIZED a page).
        snapshot[top["url"]] = {"read": today.isoformat(), "newest": newest,
                                "files": [{k: v for k, v in f.items() if k != "date"} for f in dated],
                                # Every file it lists, placed or not: one still listed isn't taken down.
                                "listed": sorted(files)[:LISTED],
                                # Those whose label and name give different days ("September 8" for
                                # "9_-_September_9_2025_Meeting_Minutes").
                                "mismatch": sorted(u for u, f in files.items() if mismatch(f))[:LISTED],
                                # Those whose label says the meeting moved or was called off ("- POSTPONED").
                                "moved": sorted(u for u, f in files.items() if govoffice.moved_off(f["label"])
                                                and not any(d["url"] == u for d in dated))[:LISTED],
                                "unrecognized": [f"{f['board']}: {f['label'] or govoffice.file_name(f['url'])}"
                                                 for f in other][:UNRECOGNIZED]}
        # An archive of past years: dated files, all older than last year. A page with none yet (next year's, in
        # January) is read nightly.
        if newest and newest < years_from:
            archive[top["url"]] = today.isoformat()
        else:
            archive.pop(top["url"], None)
        done.append(top["url"])

    complete = not stopped and all(u in done for u in tops_urls)
    kept = {"archive": dict(sorted(archive.items())), "snapshot": snapshot, "failing": failing,
            "done": [] if complete else done, "cursors": cursors, "sub_failing": dict(sorted(sub_failing.items())[:LISTED]), "suspects": sorted(suspects), "refused": refused, "complete": complete,
            "partial": partial if complete else False,
            "boards": sorted({p["board"] for p in pages if p["board"]}), "initials": sorted(boards_initials)}
    if not complete:
        kept["partial_so_far"] = partial
        kept["stale_so_far"] = sorted(stale)
        left = len([u for u in tops_urls if u not in done])
        why = "a page failed" if any(u in failing for u in tops_urls) else f"max_pages_per_run is {limit}"
        errors.append(f"{left} of the site's {len(tops_urls)} pages are left for the next run ({why}): the meetings "
                      "are made once every page has been read")
    if refused:
        errors.append("The site refused the reader: no more of it was asked for this run")
    files = None
    kept["listed_files"] = sorted({u for url in tops_urls for u in (snapshot.get(url) or {}).get("listed", [])}) \
        if complete else []
    kept["unrecognized_files"] = sorted({u for url in tops_urls for u in (snapshot.get(url) or {}).get("unrecognized", [])})
    if complete:
        def day_of(f: dict) -> str | None:
            doc = govoffice.document(f["label"], f["url"], f["kind"], today, f["year"], boards_initials, f.get("file"),
                                     f["board"])
            return doc and doc["date"]

        merged: dict[str, dict] = {}
        read_on: dict[str, str] = {}
        fresh: set[str] = set()
        for url in tops_urls:
            when = str((snapshot.get(url) or {}).get("read") or "")
            for f in (snapshot.get(url) or {}).get("files", []):
                if url not in stale:
                    fresh.add(f["url"])
                if f["url"] not in merged:
                    merged[f["url"]], read_on[f["url"]] = dict(f), when
                    continue
                kinds = sorted({*merged[f["url"]]["page_kinds"], *f["page_kinds"]})
                if not one_page_board(merged[f["url"]]["board"], f["board"], town) or day_of(merged[f["url"]]) != day_of(f):
                    # (Or one board's two pages give it two days: whose day it is can't be told.)
                    # Two boards' pages list it (a joint meeting's, or moved between them while the pass was read):
                    # whose it is can't be told.
                    merged[f["url"]]["conflict"] = True
                if when > read_on[f["url"]]:
                    merged[f["url"]], read_on[f["url"]] = {**f, "conflict": merged[f["url"]].get("conflict")}, when
                merged[f["url"]]["page_kinds"] = kinds
        # The same file uploaded again under its name and "(1)" on two boards' pages, of one day: as listed by both.
        def base(url: str, file: str | None = None) -> str:
            return re.sub(r"[^a-z0-9]", "", re.sub(r"\(\d+\)", "", govoffice.file_name(file or url)).lower())
        by_name: dict[str, list[dict]] = {}
        for f in merged.values():
            by_name.setdefault(base(f["url"], f.get("file")), []).append(f)
        for same in by_name.values():
            if any(not one_page_board(same[0]["board"], f["board"], town) and day_of(f) == day_of(same[0])
                   for f in same[1:]):
                for f in same:
                    f["conflict"] = True
        # A file listed elsewhere under the same dated name ("9_-_September_9_2025_Meeting_Minutes") whose label
        # there gives another day ("September 8"): which day's it is can't be told.
        undated = {base(u) for url in tops_urls for u in (snapshot.get(url) or {}).get("mismatch", [])}
        ambiguous = [f for f in merged.values() if re.search(r"\d", base(f["url"], f.get("file")))
                     and base(f["url"], f.get("file")) in undated]
        kept["unrecognized_files"] += [f"{f['board']}: {f['label']} (listed by two boards' pages)"
                                       for f in merged.values() if f.get("conflict")]
        kept["unrecognized_files"] += [f"{f['board']}: {f['label']} (last year's January or February, or this year's?)"
                                       for f in merged.values() if f["url"] in suspects]
        files = [{**f, "stale": f["url"] not in fresh} for f in merged.values()
                 if not f.get("conflict") and f["url"] not in suspects and f not in ambiguous]
        # Files listed that the pass can't date ("- POSTPONED", no day), and those two boards' pages list.
        kept["rejected_files"] = {u: "date" for u in kept["listed_files"] if u not in merged}
        kept["rejected_files"].update({u: "moved" for url in tops_urls for u in (snapshot.get(url) or {}).get(
            "moved", []) if u not in merged})
        kept["rejected_files"].update({f["url"]: "joint" for f in merged.values() if f.get("conflict")})
        kept["rejected_files"].update({f["url"]: "ambiguous" for f in ambiguous})
        # A file whose label now gives another day than its name: whose meeting it is can't be told, past ones too.
        kept["rejected_files"].update({u: "ambiguous" for url in tops_urls
                                       for u in (snapshot.get(url) or {}).get("mismatch", [])})
    return files, errors, read, kept


def mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def is_day(value) -> bool:
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def is_file(f) -> bool:
    """A file as read_pages keeps it."""
    return isinstance(f, dict) and all(isinstance(f.get(k), str) for k in ("url", "label", "board")) and \
        "kind" in f and "year" in f and all(isinstance(f.get(k, ""), str) for k in ("item", "page_variant")) and \
        f.get("kind") in (None, "agenda", "minutes") and (f.get("year") is None or type(f.get("year")) is int) and \
        isinstance(f.get("page_kinds"), list) and all(isinstance(k, str) for k in f["page_kinds"]) and \
        isinstance(f.get("file", ""), str)


def is_page(page) -> bool:
    """A page to read as read_pages keeps it, in a cursor."""
    return isinstance(page, dict) and isinstance(page.get("url"), str) and isinstance(page.get("name"), str) and \
        "board" in page and (page["board"] is None or isinstance(page["board"], str)) and \
        "kind" in page and page["kind"] in (None, "agenda", "minutes") and isinstance(page.get("names", []), list) and \
        all(isinstance(n, str) for n in page.get("names", []))


def is_cursor(c) -> bool:
    return isinstance(c, dict) and isinstance(c.get("stack"), list) and isinstance(c.get("asked"), list) and \
        all(isinstance(u, str) for u in c["asked"]) and \
        isinstance(c.get("files"), dict) and all(is_page(p) for p in c["stack"]) and \
        all(is_file(f) for f in c["files"].values())


def on_site(url: str, site: str) -> str:
    """An address the config gives, on the site's own host (where the site redirects its address to another)."""
    return urlsplit(url)._replace(netloc=urlsplit(site).netloc, scheme=urlsplit(site).scheme).geturl()


def place(url: str) -> str:
    """An address without its scheme and host, as the config's pages and skip_pages are compared."""
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}".lower()


def page_year(page: dict) -> int | None:
    """The year a page's or folder's name, or a folder above it, gives ("2026 PC Meeting Minutes"), or None: the year
    of a file it lists dated by its day alone."""
    for name in [page.get("name") or "", *page.get("names", [])]:
        years = govoffice.years_of(name)
        if len(set(years)) == 1:
            return years[0]
    return None


def title_board(title: str) -> str | None:
    """The board a listed meeting's title names ("Board of Selectmen Regular Meeting (12-01-26)" -> "Board of
    Selectmen"), or None for a title naming none."""
    board = govoffice.board_name(re.sub(r"\([^)]*\)", " ", title))
    board = re.sub(r"\s*[-–]\s*(?:cancell?ed|postponed|rescheduled).*$", "", board, flags=re.I).strip()
    return board if board and not govoffice.is_generic(board) and (
        govoffice.BOARD.search(board) or govoffice.ABBREVIATION.fullmatch(board)) else None


def item_pages(text: str, page: dict, years_from: str) -> list[dict]:
    """The pages a page's content links that are its to read: items and pages named for agendas, minutes or only
    their years; on a page named for agendas or minutes, every item it lists (a calendar's meetings, Charlotte's
    "Meeting Calendar & Agendas"); and on a hub, the boards' own pages it links."""
    found = []
    for item in govoffice.links(text, page["url"]):
        name = item["name"]
        if TOWN_MEETING.search(name):
            continue  # the town meeting's, under a board's page: not the board's
        if not page["board"] and not page.get("from_hub") and govoffice.BOARD.search(name) and not \
                govoffice.NOT_DOCUMENTS.search(name) and not govoffice.follows(name, years_from, page["board"]):
            # A hub's link to a board's own page (Bethel's "Board of Selectmen"): read as the board's.
            board = govoffice.board_name(name)
            if not govoffice.is_generic(board):
                # A board's own page says nothing of its files' kind, whatever the hub's name says.
                found.append({"url": item["url"], "name": name, "board": board, "kind": None, "from_hub": True})
            continue
        years = govoffice.years_of(name)
        listed_item = ("DE=" in item["url"].upper() and govoffice.DOCUMENTS.search(page["name"])
                       and not govoffice.NOT_DOCUMENTS.search(name) and not (years and max(years) < int(years_from[:4])))
        if not (govoffice.follows(name, years_from, page["board"]) or listed_item):
            continue
        board = govoffice.board_name(name)
        # An item takes its own board's name only where it names a body ("Selectboard Regular Meeting" on a calendar
        # of every board's; not "Ordinance changes 2026"), and never over a board the config gives.
        own = not govoffice.is_generic(board) and (govoffice.BOARD.search(name) or govoffice.DOCUMENTS.search(name)
                                                          or govoffice.ABBREVIATION.fullmatch(board))
        found.append({"url": item["url"], "name": name, "item": True, "from_hub": page.get("from_hub", False),
                      "board": board if (own and not page.get("given")) or not page["board"] else page["board"],
                      # An item read only because its page lists it says nothing of its files' kind.
                      "kind": govoffice.page_kind(name) or (page["kind"] if not listed_item or govoffice.follows(
                          name, years_from, page["board"]) else None)})
    return found


def folder_entry(page: dict, found: dict) -> dict:
    """A document manager folder inside a page's or folder's: its board is the first of its own name's, its parent
    folders', and its page's that names a board, an abbreviation ("DRB") only where none spells one out."""
    names = [found["name"], *page.get("names", [])]
    boards = [] if page.get("given") else [b for b in (govoffice.board_name(n) for n in names)
                                           if not govoffice.is_generic(b)]
    spelled = [b for b in boards if not govoffice.ABBREVIATION.fullmatch(b)]
    board = page["board"] if page.get("given") else (spelled or boards or [page["board"]])[0] or None
    own = govoffice.board_name(found["name"])
    if not page.get("given") and govoffice.ABBREVIATION.fullmatch(own) and page["board"] and \
            not govoffice.initials_of(own, page["board"], nested=True):
        # A folder named with another board's initials ("ZBA Agendas" on the Planning Board's page): that board's.
        board = own
    return {"url": found["url"], "name": found["name"], "folder": True, "given": page.get("given"),
            "from_hub": page.get("from_hub", False),
            "names": names, "board": board, "kind": govoffice.page_kind(found["name"]) or page["kind"]}


def meetings_of(files: list[dict], since: str, near, known: tuple[str, ...] = (),
                initials: set[str] | frozenset[str] = frozenset(), town: str = "",
                rejected: dict | None = None) -> tuple[dict, list[str]]:
    """The meetings the whole site's files are documents of, by (board, date, variant): {"board", "date",
    "special", "variant", "cancelled", "agenda", "minutes"}, each document {"url", "label", "cancelled"}; and the files
    that aren't one (no date, neither kind, two kinds, or another board's), by label.

    A file's board is its page's, a board written short taken as the board it shortens among the site's (`known`:
    every board the menu names), and a calendar title's board as the site's board it nearly matches. A file whose
    words say it's a hearing, site visit, workshop or executive session is a meeting of its own where the board has
    another that day, else the day's meeting. A meeting is cancelled where its agenda says so and
    it has no minutes. A file's label and name must say nothing but what an agenda or minutes would
    (govoffice.clean()). `rejected` is given why each file left out is: "another" (another body's, or two kinds the
    pages give), "date" (no day, kind or date that can be told), "unclean" (other words), "tie" (one of two)."""
    found, unrecognized, names = {}, [], {}
    rejected = {} if rejected is None else rejected
    others_days: set[tuple[str, str]] = set()
    menu_boards = set(known) | {f["board"] for f in files if f.get("board_page")}
    spelled = spelled_out({f["board"] for f in files} | menu_boards)
    nearly = near_boards({f["board"] for f in files}, menu_boards)
    files = [{**f, "board": spelled.get(f["board"]) or nearly.get(f["board"]) or f["board"]} for f in files]
    # A board as the menu spells it, where a page or folder spells it another way ("Selectboard", "PC").
    def as_menu(board: str) -> str:
        matches = [b for b in menu_boards if one_page_board(b, board, town)]
        return matches[0] if len(matches) == 1 else board
    files = [{**f, "board": as_menu(f["board"])} for f in files]
    # Two of the site's boards a typo apart ("Wildlifer" in one menu entry): one, as more of its files name it.
    count: dict[str, int] = {}
    for f in files:
        count[f["board"]] = count.get(f["board"], 0) + 1
    twins = {}
    for board in sorted(count, key=lambda b: (-count[b], b)):
        twins.setdefault(board, next((t for t in twins.values() if t != board and typo(board, t)), board))
    files = [{**f, "board": twins.get(f["board"], f["board"])} for f in files]
    boards = sorted({f["board"] for f in files} | menu_boards)
    known_boards = {compact(b) for b in menu_boards}
    for f in files:
        doc = govoffice.document(f["label"], f["url"], f["kind"], near, f.get("year"), initials, f.get("file"), f["board"])
        words = f"{f['label']} {govoffice.file_name(f['url'])}"
        # A file that pages give two kinds, its own words not saying which, is neither.
        conflicted = doc and {"agenda", "minutes"} <= set(f.get("page_kinds") or ()) and govoffice.document(
            f["label"], f["url"], None, near, f.get("year"), initials, f.get("file"), f["board"]) is None
        # Its board is one the menu names (not a name a page, folder or calendar title happens to leave), and its
        # label names no other body ("Budget Committee Minutes" on the Select Board's page isn't the Select Board's).
        named = title_board(f["label"])
        unknown = bool(menu_boards) and compact(f["board"]) not in known_boards
        another = conflicted or unknown or govoffice.names_another(words, f["board"], boards, f["label"], town, initials) or (
            named and govoffice.BOARD.search(named) and not same_board(named, f["board"])
            and not govoffice.names_board(f["label"], f["board"])) or (
            TOWN_MEETING.search(words) and not TOWN_MEETING.search(f["board"]))
        unclean = not (govoffice.clean(f["label"], f["board"], initials, town) and govoffice.clean(
            govoffice.file_name(f.get("file") or f["url"]), f["board"], initials, town))
        if doc and f.get("item") and not fits_item(doc, f["item"]):
            doc = None
        if another and not conflicted:
            # Another board's file, a transcript or notice too, with a day it gives: that day's date-only files on
            # this page can't be told the page's board's.
            day = doc["date"] if doc else (lambda d: d and d.isoformat())(
                dates.find_date(words.replace("_", " "), near=near) or govoffice.short_date(words))
            if day:
                others_days.add((names.setdefault(compact(f["board"]), f["board"]), day))
        if doc is None or another or unclean:
            rejected[f["url"]] = "kinds" if conflicted else "another" if another else "date" if doc is None else "unclean"
            unrecognized.append(f"{f['board']}: {f['label'] or govoffice.file_name(f['url'])}")
            continue
        if doc["date"] < since:
            continue
        board = names.setdefault(compact(f["board"]), f["board"])
        # Its kind of meeting from its label; from its file's name only where the label is a date alone.
        variant = VARIANT.search(subject(f["label"].replace("_", " "))) or (
            VARIANT.search(subject(govoffice.file_name(f.get("file") or f["url"])))
            if govoffice.only_a_date(f["label"], initials) else None)
        variant = variant_of(variant.group(0)) if variant else ""
        if not variant and f.get("page_variant") and f["page_variant"] != "special":
            variant = f["page_variant"]
        if f.get("page_variant") == "special":
            doc = {**doc, "special": True}
        meeting = found.setdefault((board, doc["date"], variant),
                                   {"board": board, "date": doc["date"], "special": False, "variant": variant})
        meeting.setdefault("candidates", {}).setdefault(doc["kind"], []).append(
            {"url": f["url"], "label": f["label"], "cancelled": doc["cancelled"], "stale": bool(f.get("stale")),
             "standing": govoffice.standing(f["label"], f["url"]), "said_special": doc["special"]})
    # A file labelled with its date alone, on a page with another board's file of that day (Searsport's "Select Board
    # Minutes & Transcripts" with the Planning Board's): whose it is can't be told.
    for key in [k for k in found]:
        board, day, _ = key
        if (board, day) not in others_days:
            continue
        for kind, ranked in found[key].get("candidates", {}).items():
            for c in [c for c in ranked if govoffice.only_a_date(c["label"], initials)]:
                ranked.remove(c)
                rejected[c["url"]] = "another"
                unrecognized.append(f"{board}: {c['label']} (beside another board's file that day)")
        found[key]["candidates"] = {k: v for k, v in found[key].get("candidates", {}).items() if v}
    # Of a meeting's files of one kind, the one that outranks the others (approved over revised over plain over
    # draft). Two that rank the same, neither saying it's the other's version, may be two meetings' (a 5:45 and a
    # 6:30 on one day): which is this meeting's can't be told, so neither is taken.
    for meeting in found.values():
        for kind, ranked in meeting.pop("candidates", {}).items():
            best = max(c["standing"] for c in ranked)
            top = [c for c in ranked if c["standing"] == best]
            if len({c["said_special"] for c in ranked}) > 1:
                # A special meeting's file and another's that day: two meetings, which file is which's can't be told.
                top = ranked
            if len(top) == 1:
                meeting[kind] = {k: v for k, v in top[0].items() if k != "standing"}
            else:
                # (A cancelled agenda beside one that isn't: the meeting may be back on. The cancelled one is let go.)
                live = kind == "agenda" and any(not c["cancelled"] for c in top)
                rejected.update({c["url"]: "ambiguous" if live and c["cancelled"] else "tie" for c in top})
                unrecognized += [f"{meeting['board']}: {c['label']} ({govoffice.file_name(c['url'])}, one of {len(top)} "
                                 "files of a kind that day)" for c in top]
    # A meeting is special where a file it keeps says so (not one left out, nor a hearing for being one); where its
    # agenda says so and its minutes don't, or the other way, they may be two meetings' (a special meeting before the
    # regular one): neither is taken.
    for meeting in found.values():
        said = {(meeting.get(k) or {}).get("said_special") for k, _ in KINDS if k in meeting}
        if len(said) > 1:
            unrecognized += [f"{meeting['board']}: {meeting[k]['label']} (a special meeting's file beside another's "
                             "that day)" for k, _ in KINDS if k in meeting]
            rejected.update({meeting[k]["url"]: "ambiguous" for k, _ in KINDS if k in meeting})
            for kind, _ in KINDS:
                meeting.pop(kind, None)
        meeting["special"] = any((meeting.get(k) or {}).get("said_special") for k, _ in KINDS)
    # A hearing's or workshop's file is that day's meeting of its own only where the board has a regular meeting that
    # day with a file of the same kind; otherwise it's the regular meeting's.
    for key in [k for k in found if k[2]]:
        variant, regular = found[key], found.get((key[0], key[1], ""))
        if regular is None:
            # The day's only one: a meeting of its own all the same, titled for what it is (its cancellation is the
            # hearing's, not the board's meeting's).
            continue
        if key[2] != "executive session" and not {k for k, _ in KINDS if k in variant} & {
                k for k, _ in KINDS if k in regular}:
            # Files of kinds the regular meeting hasn't: that meeting's (a hearing held at it). (An executive
            # session's minutes are never its meeting's.)
            # (A hearing's cancellation isn't the meeting's.)
            regular.update({k: {**variant[k], "cancelled": False, "folded": True} for k, _ in KINDS if k in variant})
            regular["special"] = regular["special"] or variant["special"]
            del found[key]
    for key in [k for k, m in found.items() if not any(kind in m for kind, _ in KINDS)]:
        del found[key]
    for meeting in found.values():
        for kind, _ in KINDS:
            if kind in meeting:
                meeting[kind] = {k: v for k, v in meeting[kind].items() if k != "said_special"}
        meeting["cancelled"] = bool((meeting.get("agenda") or {}).get("cancelled")) and "minutes" not in meeting
    return found, sorted(set(unrecognized))


def variant_of(words: str) -> str:
    """A kind of meeting, one name for each: a public hearing is a hearing; an emergency meeting a special one."""
    words = re.sub(r"s$", "", " ".join(words.lower().split()))
    return {"public hearing": "hearing", "emergency meeting": "special meeting"}.get(words, words)


def page_variant(page: dict) -> str:
    """The kind of meeting a page's or its folders' names say it holds: a variant ("executive session"), "special",
    or ""."""
    for name in [page.get("name") or "", *page.get("names", [])]:
        name = name.replace("_", " ") if isinstance(name, str) else ""
        if re.search(r"(?i)\b(?:and|incl\w*)\b|[&,+(]", name):
            continue  # one of what it holds ("Agendas, Minutes and Hearings", "Regular & Special Meeting Agendas")
        found = re.search(r"(?i)\b(public hearings?|hearings?|site visits?|workshops?|executive sessions?|"
                          r"special(?:\s+meetings?)?)\s+(?:agendas?|minutes|meetings?|notices?)\b", name)
        if found:
            return "special" if found.group(1).lower().startswith("special") else variant_of(found.group(1))
    return ""


def mismatch(f: dict) -> bool:
    """Whether a file's label and its name give different days."""
    name = govoffice.file_name(f.get("file") or f["url"])
    label_day = dates.find_date(" ".join(f["label"].replace("_", " ").split()), near=date(2000, 1, 1))
    name_day = dates.find_date(name, near=date(2000, 1, 1)) or govoffice.run_together(name) or govoffice.short_date(name)
    return bool(label_day and name_day and (label_day.month, label_day.day) != (name_day.month, name_day.day))


def fits_item(doc: dict, item: str) -> bool:
    """Whether a file listed under a calendar's or listing's meeting fits it: an agenda of its day, minutes of its day
    or of a meeting up to 60 days before (approved there). Not minutes of a meeting a year before, nor another day's
    agenda (a file listed as backup)."""
    day = date.fromisoformat(doc["date"])
    found = dates.find_date(item, near=day)
    if not found:
        return True
    ahead = (found - day).days
    return ahead == 0 if doc["kind"] == "agenda" else 0 <= ahead <= 60


def subject(label: str) -> str:
    """What a label says a file is, without its asides: "Revised Agenda (Public Hearing added)" is a revised agenda,
    "Agenda with Public Hearing" an agenda: not a hearing's."""
    label = re.sub(r"\([^)]*\)|\[[^]]*\]", " ", label)
    # A part saying what's added or with it ("- Public Hearing added", "& Public Hearing", "w/ hearing") is an aside.
    parts = [p for p in re.split(r"\s[-–|:;,]\s|[;,]", label)
             if not re.search(r"(?i)\b(?:added|adding|including|includes|incl)\b", p)]
    return re.split(r"(?i)\b(?:with|w/|and)\b|[&+]", " ".join(parts))[0]


# The town's legislative body, whose minutes a board's page may hold: not that board's.
TOWN_MEETING = re.compile(r"\btown\s*(?:meeting|mtg)\b|\b[AS]TM\b", re.I)


def one_page_board(one: str, other: str, town: str = "") -> bool:
    """Whether two pages' boards are one: one name (govoffice.one_name()), one inside the other as one_board() allows
    ("Assessors", "Board of Lister's Assessors"), or one the other's initials ("PC" a folder names, "Planning
    Commission" its page)."""
    short, long = sorted((compact(one), compact(other)), key=len)
    return govoffice.one_name(one, other) or (short in long and long.replace(short, "", 1).startswith("boardof")) or any(
        govoffice.ABBREVIATION.fullmatch(a) and govoffice.initials_of(a, b, town) for a, b in ((one, other), (other, one)))


def same_board(one: str, other: str) -> bool:
    """Whether two names are one board's: as govoffice.one_name() has it ("Selectmen", "Board of Selectmen"; not
    "Regional Planning Commission" for "Planning Commission"), or a typo apart."""
    def words(name: str) -> set[str]:
        return {re.sub(r"s$", "", w) for w in re.findall(r"[a-z]+", name.lower().replace("'", "").replace("’", ""))}
    # Or a name of words all the board's ("Listers" for the "Board of Lister's Assessors").
    return govoffice.one_name(one, other) or typo(one, other) or words(one) <= words(other)


def typo(one: str, other: str) -> bool:
    """Whether two boards' names differ by a typo: the same words but one, a word of four letters or more in both,
    a letter more, less or other ("Wildlifer"). Not a number, a numeral or an abbreviation ("District 1" and
    "District 2", "District I" and "District II", "BOH" and "BOS")."""
    from difflib import SequenceMatcher

    def words(name: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", name.lower().replace("&", " and "))
    a, b = words(one), words(other)
    if len(a) != len(b):
        return False
    differ = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    if len(differ) != 1:
        return False
    x, y = differ[0]
    return min(len(x), len(y)) >= 6 and not (x + y).isdigit() and sum(
        max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in SequenceMatcher(None, x, y).get_opcodes() if op != "equal") <= 1


def near_boards(boards: set[str], menu_boards: set[str]) -> dict[str, str]:
    """Each board a calendar's title names that isn't one of the menu's, to the menu's board it nearly matches (a
    typo: "Wildlifer"), where one does and only one."""
    found = {}
    for board in boards - menu_boards:
        close = [b for b in menu_boards if typo(board, b)]
        if len(close) == 1:
            found[board] = close[0]
    return found


# What a name written short leaves out ("trails" for "Trails Committee").
BODY_WORDS = {"committee", "commission", "board", "council", "authority", "commissioners"}


def spelled_out(boards: set[str]) -> dict[str, str]:
    """Each board written short to the one board of the site it shortens: initials ("DRB" -> "Development Review
    Board", "SB" -> "Selectboard") or a name's start ("trails" -> "Trails Committee"). One that could be two, or none,
    stays as it is."""
    found = {}
    for short in boards:
        matches = [b for b in boards if b != short and (
            short.upper() == short and short in govoffice.initials(b)
            or " " not in short.strip() and compact(b).startswith(compact(short))
            and compact(b)[len(compact(short)):] in BODY_WORDS)]
        if len(matches) == 1:
            found[short] = matches[0]
    return found


def meeting_key(body: str, day: str, variant: str, town: str) -> tuple[str, str, str]:
    """A meeting as the store and the site's files are matched: its board (identity.board_key, the town's name aside,
    then spaces and case aside: "Selectboard" is "Select Board"), its day, and its kind (variant)."""
    return govoffice.select_name(compact(identity.board_key(body, town))), day, variant or ""


def reconcile(store: dict, found: dict, settings: dict, stamp: str, today: str, window: str, town: str,
              unlink: bool = True, missing: dict | None = None, still_listed: set | None = None,
              rejected: dict | None = None, known: tuple[str, ...] = ()) -> tuple[int, set, dict]:
    """Bring the store's meetings of this source to the whole site's (found). The meetings created, the ids linked,
    and the files missing (each upcoming meeting's file the site no longer lists, and on how many passes running).

    Each found meeting is linked to its files, and made where the store has none of its board, day and kind (two the
    store takes for one board are one: a kind they give different files is neither's). A pass gives each file to one
    meeting and kind: wherever else it's linked, it's unlinked, and the copies saved there are set aside; it's saved
    again for the meeting it's given (an address may hold another file now), unless that meeting set aside a copy
    of it itself, which comes back. With `unlink` (a pass that read every page), a meeting within the window
    (`window`: the first day of the first year a nightly run reads) is brought to the site's: an upcoming one (today
    or later) has a file the site hasn't listed at all on PAGE_TRIES passes running (`still_listed`: every file the
    pass saw, placed or not) unlinked, and if it's left with
    no file and the pass gives it none, it's marked no longer listed; a past one keeps a file the site no longer lists
    (a calendar lists only meetings ahead), and is marked no longer listed only once its files have all moved to other
    meetings or been replaced (a new file of its board and kind within three days of it). Saved copies of a file a meeting no longer has are set aside (withdrawn_agendas, withdrawn_minutes:
    kept, not shown). A meeting before the window is only given a file no meeting before the window links: the pages
    that list those aren't read nightly."""
    missing = dict(missing or {})
    ours = [m for m in store.values() if m.get("source") == govoffice.SOURCE]
    stored = {}
    for meeting in ours:
        stored.setdefault(meeting_key(meeting.get("body") or "", meeting.get("date") or "", meeting.get("variant"), town),
                          meeting)
    # The meetings with a file before this pass: one left with none by it is no longer listed (not one left so before).
    had_files = {m["id"] for m in ours if any(m.get(f"{k}_url") for k, _ in KINDS)}
    linked_before = {m["id"]: {m[f"{k}_url"] for k, _ in KINDS if m.get(f"{k}_url")} for m in ours}
    links: dict[str, list] = {}
    for meeting in ours:
        for kind, _ in KINDS:
            if meeting.get(f"{kind}_url"):
                links.setdefault(meeting[f"{kind}_url"], []).append((meeting, kind))
    # Found meetings the store takes for one ("Gloucester Planning Board" and "Planning Board").
    items: dict[tuple, dict] = {}
    for item in found.values():
        key = meeting_key(item["board"], item["date"], item.get("variant"), town)
        if key not in items:
            items[key] = dict(item)
            continue
        same = items[key]
        for kind, _ in KINDS:
            if not item.get(kind):
                continue
            if kind not in same:
                same[kind] = item[kind]
            elif same[kind] and same[kind]["url"] != item[kind]["url"]:
                same[kind] = None
        same["special"] = same["special"] or item["special"]
        same["cancelled"] = bool((same.get("agenda") or {}).get("cancelled")) and not same.get("minutes")
    given_urls = {item[kind]["url"] for item in items.values() for kind, _ in KINDS if item.get(kind)}
    if unlink:
        # Each upcoming meeting's file the site no longer lists, on how many passes running: unlinked after
        # PAGE_TRIES (a page that errs one night isn't the file taken down). (A past meeting keeps a file the site no
        # longer lists: pages of agendas list only those ahead.)
        upcoming = {m[f"{k}_url"] for m in ours for k, _ in KINDS
                    if m.get(f"{k}_url") and window <= (m.get("date") or "") and m["date"] >= today}
        missing = {u: missing.get(u, 0) + 1 for u in upcoming - given_urls - (still_listed or set())}
    gone = {u for u, n in missing.items() if n >= PAGE_TRIES} if unlink else set()
    fields_of = dict(KINDS)
    created, listed, given = 0, set(), {}
    before = {m["id"] for m in ours}
    claimed = {stored[k]["id"] for k in items if k in stored}
    for key, item in items.items():
        meeting, inside = stored.get(key), item["date"] >= window
        if meeting is None:
            # A board the site now names another way ("Board of Selectmen" renamed "Select Board", a typo's twin): the
            # stored meeting of that day, where one only is the same board.
            same = [m for m in ours if m["id"] in before and m["id"] not in claimed and m.get("date") == item["date"]
                    and (m.get("variant") or "") == item.get("variant", "") and (
                        govoffice.one_name(m.get("body") or "", item["board"]) or typo(m.get("body") or "", item["board"]))]
            if not same:
                # A board renamed in the menu ("Planning Board" to "Planning & Zoning Board"): the stored meeting of
                # that day whose files are all this one's.
                files_now = {item[k]["url"] for k, _ in KINDS if item.get(k)}
                # (Only where the stored meeting's board is gone from the menu: a file moved from one board's page to
                # another's is the other board's meeting, not the first board renamed.)
                same = [m for m in ours if m["id"] in before and m["id"] not in claimed and m.get("date") == item["date"]
                        and (m.get("variant") or "") == item.get("variant", "") and linked_before.get(m["id"])
                        and linked_before[m["id"]] <= files_now and known and not any(
                            govoffice.one_name(m.get("body") or "", k) for k in known)]
            meeting = same[0] if len(same) == 1 else None
            if meeting is not None:
                claimed.add(meeting["id"])
                if meeting.get("body") != item["board"]:
                    merge(meeting, {"body": item["board"]}, stamp, track=True)
        if not inside:
            # A file another meeting before the window has isn't taken from it (its pages aren't read nightly); one a
            # meeting within it has is: those pages were read, and the site now dates it here.
            item = {**item, **{kind: None for kind, _ in KINDS if item.get(kind) and any(
                (m is not meeting or k != kind) and (m.get("date") or "") < window
                for m, k in links.get(item[kind]["url"], []))}}
        # A hearing's file taken as the day's meeting's doesn't take the place of a file of that kind the meeting has
        # (its own agenda, taken down after it): the hearing's stays the hearing's.
        item = {**item, **{kind: None for kind, _ in KINDS if item.get(kind) and item[kind].get("folded") and
                           meeting is not None and meeting.get(f"{kind}_url") not in (None, item[kind]["url"])}}
        # A file listed only by pages taken as they were isn't given a meeting it hasn't.
        item = {**item, **{kind: None for kind, _ in KINDS if item.get(kind) and item[kind].get("stale") and (
            meeting is None or meeting.get(f"{kind}_url") != item[kind]["url"])}}
        if meeting is None and not any(item.get(kind) for kind, _ in KINDS):
            continue
        if meeting is None:
            meeting = stored[key] = new_meeting(store, item, settings, stamp)
            ours.append(meeting)
            created += 1
        variant = meeting.get("variant") or ""
        fields = {"title": f"{meeting['body']} {variant.title()}" if variant and variant != "special meeting"
                  else title_for(meeting["body"], item["special"] or variant == "special meeting"), "listed": True}
        if inside:
            fields["status"] = "cancelled" if item["cancelled"] else "scheduled"
        for kind, _ in KINDS:
            chosen = item.get(kind)
            if chosen:
                if inside or not meeting.get(f"{kind}_url"):
                    fields[f"{kind}_url"], fields[f"{kind}_label"] = chosen["url"], chosen["label"]
                    given[chosen["url"]] = (meeting, kind)
            elif meeting.get(f"{kind}_url") in gone:
                fields[f"{kind}_url"] = fields[f"{kind}_label"] = None
        merge(meeting, fields, stamp, track=True)
        meeting["last_seen"] = stamp
        listed.add(meeting["id"])
    # Each file given: unlinked wherever else it's linked, and the copies saved there set aside. A copy isn't moved to
    # another meeting: the same address may hold another file now (a name reused), so it's saved again for its
    # meeting. A copy the meeting itself set aside comes back, where the meeting's latest isn't that file.
    for url, (meeting, kind) in given.items():
        for old, old_kind in links.get(url, []):
            if (old is not meeting or old_kind != kind) and old.get(f"{old_kind}_url") == url:
                merge(old, {f"{old_kind}_url": None, f"{old_kind}_label": None}, stamp, track=True)
        field = fields_of[kind]
        for old in ours:
            for _, old_field in KINDS:
                if old is meeting and old_field == field:
                    continue
                docs = old.get(old_field) or []
                if any(d.get("source_url") == url for d in docs):
                    old[old_field] = [d for d in docs if d.get("source_url") != url]
                    old.setdefault(f"withdrawn_{old_field}", []).extend(d for d in docs if d.get("source_url") == url)
        docs = meeting.get(field) or []
        if docs and docs[-1].get("source_url") != url and any(d.get("source_url") == url for d in docs):
            # An earlier copy of its own (a draft taken back after the approved minutes came down): its latest again.
            meeting[field] = [d for d in docs if d.get("source_url") != url]
            for doc in [d for d in docs if d.get("source_url") == url]:
                add_document(meeting, field, kind, doc, stamp)
        aside = meeting.get(f"withdrawn_{field}") or []
        if (meeting.get(field) or [{}])[-1].get("source_url") != url and any(d.get("source_url") == url for d in aside):
            meeting[f"withdrawn_{field}"] = [d for d in aside if d.get("source_url") != url]
            for doc in [d for d in aside if d.get("source_url") == url]:
                add_document(meeting, field, kind, doc, stamp)
    # A past meeting's file the site no longer lists, where this whole pass gives the same board a new file of that
    # kind within three days of it: a misdated file the clerk replaced ("December 2" for December 1's minutes). It's
    # unlinked and its copies set aside; a meeting left with no file is no longer listed.
    if unlink:
        fresh_given = [(given[u][0], given[u][1]) for u in given if u not in links]
        for meeting in [m for m in ours if (m.get("date") or "") < today and window <= (m.get("date") or "")]:
            for kind, field in KINDS:
                url = meeting.get(f"{kind}_url")
                if not url or url in given or url in (still_listed or set()):
                    continue
                if not any(k == kind and m is not meeting and govoffice.one_name(m.get("body") or "", meeting.get(
                        "body") or "") and abs((date.fromisoformat(m["date"]) - date.fromisoformat(meeting["date"])).days)
                           <= 3 for m, k in fresh_given):
                    continue
                merge(meeting, {f"{kind}_url": None, f"{kind}_label": None}, stamp, track=True)
                if meeting.get(field):
                    meeting.setdefault(f"withdrawn_{field}", []).extend(meeting[field])
                    meeting[field] = []
                if not any(meeting.get(f"{k}_url") for k, _ in KINDS):
                    merge(meeting, {"listed": False}, stamp, track=True)
    # A hearing's or workshop's meeting whose files are now all the board's regular meeting's that day (its minutes
    # came, and it was held at that meeting): one meeting, not a hearing taken off the listing. Its record goes.
    for meeting in [m for m in ours if m.get("variant") and linked_before.get(m["id"])]:
        if any(meeting.get(f"{k}_url") for k, _ in KINDS):
            continue
        holders = {given[u][0]["id"] for u in linked_before[meeting["id"]] if u in given}
        regular = [m for m in ours if m["id"] in holders and not m.get("variant") and m.get("date") == meeting.get(
            "date") and govoffice.one_name(m.get("body") or "", meeting.get("body") or "")]
        if len(holders) == 1 and regular and all(u in given for u in linked_before[meeting["id"]]):
            store.pop(meeting["id"], None)
            ours.remove(meeting)
            had_files.discard(meeting["id"])
    # A file linked before that the pass now takes for neither meeting's: another body's or kind's (a joint meeting's
    # file now on both boards' pages, one relabelled to name another body), or, for a meeting ahead, one whose label
    # no longer tells its day or says something else ("- POSTPONED", "cancelled due to weather"). Unlinked, its copies
    # set aside; a meeting left with no file, by another body's or kind's file or one saying it moved or was called
    # off, is no longer listed. (One of two of a kind that day stays: still a file
    # of the meeting's, the other perhaps a packet.)
    still_held = set()
    for meeting in ours:
        dropped = False
        for kind, field in KINDS:
            url = meeting.get(f"{kind}_url")
            reason = (rejected or {}).get(url)
            # (A past meeting loses a file only for what its pages say of it, two boards' or two kinds: not for a board
            # added to the menu, whose name a past label may share.)
            if not url or url in given or not (reason in ("joint", "kinds", "ambiguous") or (
                    reason in ("another", "date", "unclean", "moved") and (meeting.get("date") or "") >= today)):
                continue
            cleared = {f"{kind}_url": None, f"{kind}_label": None}
            if kind == "agenda" and meeting.get("status") == "cancelled":
                cleared["status"] = "scheduled"  # its cancellation was that agenda's
            merge(meeting, cleared, stamp, track=True)
            if meeting.get(field):
                meeting.setdefault(f"withdrawn_{field}", []).extend(meeting[field])
                meeting[field] = []
            # (A file now undated, or saying more, leaves the meeting listed: it may still be held.)
            # (Only a label saying the meeting moved or was called off says it's off the listing; a file whose board or
            # kind can't be told says nothing of whether the meeting was held.)
            dropped = dropped or reason == "moved"
            if reason != "moved":
                still_held.add(meeting["id"])
        if dropped and not any(meeting.get(f"{k}_url") for k, _ in KINDS):
            merge(meeting, {"listed": False}, stamp, track=True)
    if not unlink:
        return created, listed, missing
    for meeting in ours:
        if (meeting.get("date") or "") < window:
            continue
        if meeting["id"] not in listed:
            fields = {f"{k}_{part}": None for k, _ in KINDS for part in ("url", "label") if meeting.get(f"{k}_url") in gone}
            merge(meeting, fields, stamp, track=True)
            if not any(meeting.get(f"{k}_url") for k, _ in KINDS) and meeting["id"] in had_files \
                    and meeting["id"] not in still_held:
                merge(meeting, {"listed": False}, stamp, track=True)
        # Saved copies of a file the meeting no longer has: set aside, not shown as the meeting's.
        for kind, field in KINDS:
            docs = meeting.get(field) or []
            if docs and not meeting.get(f"{kind}_url"):
                meeting.setdefault(f"withdrawn_{field}", []).extend(docs)
                meeting[field] = []
    return created, listed, {u: n for u, n in missing.items() if u not in gone}


def new_meeting(store: dict, item: dict, settings: dict, stamp: str) -> dict:
    base = f"{govoffice.SOURCE}-{slugify(item['board'])}-{item['date']}" + (f"-{slugify(item['variant'])}"
                                                                           if item.get("variant") else "")
    key, n = base, 2
    while key in store:
        key, n = f"{base}-{n}", n + 1
    meeting = {
        "id": key,
        "source": govoffice.SOURCE,
        "source_url": settings["site_url"],
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{item['date']}-{slugify(item['board'])}", store),
        "date": item["date"],
        "body": item["board"],
        "start_time": None,
        "end_time": None,
        "location": "",
        "status": "scheduled",
        **({"variant": item["variant"]} if item.get("variant") else {}),
    }
    store[key] = meeting
    return meeting


def save(job: Run, meeting: dict, kind: str, field: str, url: str, twins: set | None = None) -> bool:
    """Save a meeting's file of a kind if it's new or changed (a Word file as a PDF of its text): whether it was."""
    content = job.client.get(url).content
    converted = None
    if not content.startswith(b"%PDF"):
        content, converted = wordfile.as_pdf(content, url)
    docs = meeting.get(field) or []
    latest = docs[-1] if docs else None
    if wordfile.unchanged(latest, content, converted, job.storage, field):
        # The same file posted again at another address: the copy is that address's now, so it isn't asked for again.
        latest["source_url"] = url
        return False
    sha = sha256(content)
    doc = save_document(job.storage, field, f"{slugify(meeting['id'])}-{kind}-{sha[:8]}", content, job.stamp, sha,
                        source_url=url, posted_by=meeting.get("source_name") or job.settings["source_name"],
                        posted_on=finalsite.posted_on(url, meeting.get("source_name") or job.settings["source_name"]), **({"converted_from": converted} if converted else {}))
    add_document(meeting, field, kind, doc, job.stamp)
    # The meeting's agenda and minutes the same file (minutes posted twice, as "(1)", on its page of agendas too):
    # which it is can't be told, so neither is shown.
    for other_kind, other_field in KINDS:
        others = meeting.get(other_field) or []
        if other_field != field and others and others[-1].get("sha256") == sha:
            if twins is not None:
                twins |= {url, others[-1].get("source_url")} - {None}
            for k, f in ((kind, field), (other_kind, other_field)):
                meeting.setdefault(f"withdrawn_{f}", []).extend(meeting.get(f) or [])
                meeting[f] = []
                merge(meeting, {f"{k}_url": None, f"{k}_label": None}, job.stamp, track=True)
    return True



def read(job: Run) -> dict:
    now, stamp, store = job.now, job.stamp, job.store
    settings, previous = job.settings, job.previous
    today = now.date().isoformat()
    since = str(settings["since"])
    town = job.config.get("town", {}).get("name") or ""

    files, errors, pages_read, kept = read_pages(job, since, previous)
    known, initials = tuple(kept.pop("boards")), set(kept.pop("initials"))
    unread = kept.pop("unrecognized_files")
    still_listed = set(kept.pop("listed_files"))
    rejected = kept.pop("rejected_files", {})
    # Files saved for one meeting as its agenda and its minutes with the same bytes: neither, from then on.
    twins = {u for u in previous.get("twins") or [] if isinstance(u, str)} \
        if isinstance(previous.get("twins"), list) else set()
    rejected = {**rejected, **{u: "kinds" for u in twins if u in still_listed}}
    partial = kept.pop("partial")
    created, unrecognized = 0, [u for u in previous.get("unrecognized") or [] if isinstance(u, str)] \
        if isinstance(previous.get("unrecognized"), list) else []
    missing = {u: n for u, n in mapping(previous.get("missing")).items() if isinstance(n, int)}
    if files is not None:
        # The whole site has been read: its meetings are made from all of it, and the store brought to them.
        found, unrecognized = meetings_of([f for f in files if f["url"] not in twins], since, now.date(), known,
                                          initials, town, rejected)
        unrecognized = sorted({*unrecognized, *unread})
        window = max(since, f"{first_year(since, now.date())}-01-01")
        created, _, missing = reconcile(store, found, settings, stamp, today, window, town, unlink=not partial,
                                        missing=missing, still_listed=still_listed, rejected=rejected, known=known)
    failed = {u: v for u, v in mapping(previous.get("failed")).items()
              if isinstance(v, dict) and isinstance(v.get("n"), int) and is_day(v.get("last"))}
    limit, asked, added, waiting = settings.get("max_documents_per_run", 60), 0, 0, Waiting()
    refused, linked = kept.pop("refused"), set()
    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"]), reverse=True):
        if meeting.get("source") != govoffice.SOURCE or meeting["date"] < since:
            continue
        for kind, field in KINDS:
            url = meeting.get(f"{kind}_url")
            linked.add(url)
            docs = meeting.get(field) or []
            if not url or (docs and docs[-1].get("source_url") == url and not (
                    kind == "agenda" and meeting["date"] >= today)):
                continue
            tried = failed.get(url)
            if refused or (tried and (tried["n"] >= GIVE_UP or tried["n"] >= TRIES and (
                    now.date() - date.fromisoformat(tried["last"])).days < RETRY_DAYS)):
                continue
            if asked >= limit:
                waiting.add(meeting["date"])
                continue
            asked += 1
            try:
                added += save(job, meeting, kind, field, url, twins)
                failed.pop(url, None)
            except (FetchError, ValueError) as e:
                if getattr(e, "status", None) in REFUSED:
                    # The shared servers refused the reader: no more of its files are asked for this run.
                    errors.append(f"{url}: {e}; no more files asked for this run")
                    refused = True
                    continue
                # A file of a kind that isn't read (an old Word .doc) is the same file asked again: not asked again.
                n = GIVE_UP if isinstance(e, wordfile.Unreadable) else (tried or {}).get("n", 0) + 1
                if n <= TRIES or isinstance(e, wordfile.Unreadable):
                    errors.append(f"{url}: {e}")
                failed[url] = {"n": n, "last": today}

    return {
        "updated_at": stamp,
        "pages_read": pages_read,
        "files_found": len(files) if files is not None else None,
        "meetings_listed": len([m for m in store.values() if m.get("source") == govoffice.SOURCE and m.get("listed")]),
        "meetings_created": created,
        "complete": kept.pop("complete"),
        "documents_asked": asked,
        "documents_added": added,
        **waiting.status("documents"),
        "requests": getattr(job.client, "request_count", None),
        # Files with no date, neither an agenda nor minutes, or another board's: warned of once each.
        **new_names("unrecognized", unrecognized, previous),
        # Kept for the files still linked; one failed GIVE_UP times isn't asked for again.
        "failed": dict(sorted((u, v) for u, v in failed.items() if u in linked)),
        "twins": sorted(twins),
        # Upcoming meetings' files the site gives no meeting, on how many whole passes running.
        "missing": dict(sorted(missing.items())),
        **kept,
        "errors": errors,
    }


READER = Reader("govoffice_meetings", "govoffice", "The town's GovOffice website", delay=10.0, timeout=60,
                hidden=("unrecognized", "failed", "archive", "snapshot", "done", "cursors", "failing", "missing", "suspects", "twins", "sub_failing"),
                unplaced=("new_unrecognized", "A file on the town's GovOffice site with no date, neither an agenda nor "
                          "minutes, or naming another board: {name!r}"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
