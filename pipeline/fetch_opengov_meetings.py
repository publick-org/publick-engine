"""Collect public bodies' meetings, agendas and minutes from Rhode Island's Open Meetings portal.

Any Rhode Island public body files its notices, agendas and minutes with the
Secretary of State (see pipeline/opengov.py); South Kingstown's School
Committee is read this way. Meetings are recorded alongside the town's under
data/meetings/: [opengov_meetings] bodies maps each public body, named exactly
as the portal has it, to the site's board. A town read by prefix can set
every_body = true instead: every body under its prefix is read, each shown as
its name less the town's ("Bristol Town Council" is the Town Council; a body
shared with other places, a regional school district's, keeps its whole name:
opengov.board_name()), and bodies, if given, names only those shown otherwise.
That's the table the new-town helper writes for a Rhode Island town
(pipeline/new_town.py find_opengov), so nothing is left for a person to map.
[opengov_meetings.ignore] maps a body under the prefix that the town leaves
out on purpose to why. Names are compared as opengov.key() writes them
(spacing, entities, "&" or "and", case aside). A body under the prefix that's
neither read nor ignored is named in the status (other_body_names), and the
network's report lists them for every town at once (pipeline/network.py
bodies_left_out).

Each run reads each body's upcoming, completed and cancelled feeds once; a
town with `prefix` reads them once a prefix instead, the completed and
cancelled ones for a window of weeks (whole on its first run), and learns each
new meeting's body from its upcoming item or, once, its page (town_feeds,
place). A meeting from `since` on is recorded from its feed item (date, time,
location), and its page is read when it's new, upcoming, or recent
(recheck_days, default 90: minutes are filed once approved, often weeks
later) without minutes; more than a week past, every recheck_every_days
(default 1). Every agenda filed for it (an amended agenda after
the first) and its minutes are saved as the portal serves them, oldest filed
first, so the latest is the meeting's; a file once saved isn't downloaded
again. At most max_documents_per_run (default 60) are saved a run, newest
meetings first; a cancelled meeting's aren't saved. A page that's an annual calendar or a public announcement
isn't a meeting: it's left out, and listed in the run's summary. An upcoming
meeting that leaves the feeds is marked as no longer listed.

A board whose clerk posts its dockets on ClerkBase ([opengov_meetings.dockets]
maps it to their folder) has each meeting's video read from its docket
(pipeline/clerkbase.py): the docket of a meeting held, recent and not
cancelled, with no video yet, is read each run until it links one, about a
week after the meeting. The video is kept as the meeting's video_id, which its
page links and a YouTube [[recordings.sources]] without a channel transcribes
(pipeline/youtube.py). Where the board met twice that day, at different
times, the docket's video isn't given to either.

Usage:
    python -m pipeline.fetch_opengov_meetings [--town south-kingstown]
"""

from __future__ import annotations

import hashlib
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import clerkbase, meeting_reader, opengov
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import (add_document, merge, save_document, slugify,
                                    unique_slug)
from pipeline.filelist import title_for
from pipeline.http import FetchError
from pipeline.waiting import Waiting

POSTED_ON = "the Open Meetings portal"


def new_meeting(store: dict, item: dict, body: str, settings: dict, stamp: str) -> dict:
    meeting = {
        "id": f"{opengov.SOURCE}-{item['id']}",
        "source": opengov.SOURCE,
        "source_url": opengov.meeting_url(item["id"]),
        "source_name": settings["source_name"],
        "first_seen": stamp,
        "slug": unique_slug(f"{item['date']}-{slugify(body)}", store),
        "date": item["date"],
        "body": body,
        # As first listed, so the first run's merge records no change.
        "start_time": item["start_time"],
        "end_time": None,
        "location": item["location"],
        "status": item["status"],
    }
    store[meeting["id"]] = meeting
    return meeting


def wants_page(meeting: dict, today: str, recent: str) -> bool:
    """Whether to read a meeting's page this run: never read, upcoming (an agenda can be amended),
    or recent and still without minutes."""
    if "page_checked" not in meeting:
        return True
    if meeting["status"] == "cancelled":
        return False
    return meeting["date"] >= today or (meeting["date"] >= recent and not meeting.get("minutes"))


def save_documents(client, meeting: dict, page: dict, storage, settings: dict, stamp: str, counts: dict,
                   room: int) -> bool:
    """Save the agendas and minutes on a meeting's page not saved yet, oldest filed first, until
    the run has saved `room`. Returns whether every one listed is saved."""
    for field, kind in (("agendas", "agenda"), ("minutes", "minutes")):
        docs = meeting.get(field, [])
        saved = {d.get("portal_path") for d in docs}
        for listed in page[field]:
            if listed["path"] in saved:
                continue
            if counts["added"] >= room:
                return False
            url = opengov.file_url(listed["path"])
            response = client.get(url)
            content = response.content
            if not content.startswith(b"%PDF"):
                raise FetchError(f"{url}: not a PDF")
            sha = hashlib.sha256(content).hexdigest()
            doc_id = f"{opengov.SOURCE}-{listed['number'] or sha[:12]}-{sha[:8]}"
            doc = save_document(storage, field, doc_id, content, stamp, sha, title=listed["label"], source_url=url,
                                portal_path=listed["path"], posted_by=settings["source_name"], posted_on=POSTED_ON,
                                original_filename=listed["path"].rsplit("\\", 1)[-1],
                                filed_at=listed["filed"] or None)
            add_document(meeting, field, kind, doc, stamp)
            counts["added"] += 1
    return True


def link_videos(client, store: dict, settings: dict, today: str, recent: str, errors: list) -> int:
    """Give each held, recent, not cancelled meeting of a board with ClerkBase dockets the video its
    docket links (video_id), while it has none. Returns how many meetings were given one."""
    days = {}
    for meeting in store.values():
        if (meeting.get("source") == opengov.SOURCE and meeting.get("body") in settings["dockets"]
                and meeting["status"] != "cancelled" and recent <= meeting["date"] < today):
            days.setdefault((meeting["body"], meeting["date"]), []).append(meeting)
    linked = 0
    for (board, day), meetings in sorted(days.items(), key=lambda kv: kv[0][1], reverse=True):
        # A docket is the day's: with two meetings at different times, which one it is isn't known.
        if all(m.get("video_id") for m in meetings) or len({m.get("start_time") for m in meetings}) > 1:
            continue
        url = clerkbase.docket_url(settings["dockets"][board], day)
        try:
            page = client.get(url).text
        except FetchError as e:
            # No docket by that name: one the clerk named otherwise, or hasn't posted.
            if e.status != 404:
                errors.append(str(e))
            continue
        video_id = clerkbase.video(page)
        for meeting in meetings if video_id else ():
            meeting["video_id"] = video_id
            linked += 1
    return linked


def body_feeds(client, settings: dict, since: str, not_meetings: dict) -> dict:
    """Each body's upcoming, completed and cancelled feeds, read by its name: the meetings from `since` on, each
    with its board."""
    found = {}
    for portal_body, board in settings["bodies"].items():
        for feed in ("completed", "upcoming", "cancelled"):
            for item in read_feed(client, opengov.feed_url(feed, portal_body)):
                if item["date"] < since or item["id"] in not_meetings:
                    continue
                known = found.get(item["id"])
                found[item["id"]] = {**(known or item), "board": board, "portal_body": portal_body,
                                     "status": "cancelled" if feed == "cancelled" else (known or {}).get("status", "scheduled")}
    return found


def read_feed(client, url: str) -> list[dict]:
    try:
        return opengov.parse_feed(client.get(url).text)
    except ValueError as e:
        raise FetchError(f"{url}: {e}") from None


# The most a run's window reaches back to the last run: past it (a year's gap), the history is read whole again.
LONGEST_GAP_DAYS = 300
# A page that can't be read, or names no body, is tried on TRIES runs in a row, then once every RETRY_DAYS: a portal
# down for a few runs, or a page the parser can't read until it's mended, isn't asked each run, nor lost.
TRIES = 3
RETRY_DAYS = 7
RECHECK_EVERY_DAYS = 3


def added_bodies(settings: dict, last: dict) -> list[str]:
    """The bodies a town has started reading since its prefix's last read (last: its history), by the names its
    config gives them: one added to `bodies`, or, for a town reading every body, one taken out of `ignore`.
    Compared as opengov.key() writes names, so a name respelled isn't a body added."""
    if settings.get("every_body") is True:
        ignored = {opengov.key(b) for b in settings.get("ignore") or {}}
        return sorted(b for b in last.get("ignore", []) if opengov.key(b) not in ignored)
    read = {opengov.key(b) for b in last["bodies"]}
    return sorted(b for b in settings.get("bodies") or {} if opengov.key(b) not in read)


def body_history(client, names: list[str], prefix: str, since: str, other: dict, not_meetings: dict,
                 found: dict) -> bool:
    """Read the whole completed and cancelled feeds of each of the bodies just added under a prefix, by its name,
    into found: one body's history, not every body's under the prefix. Their names are asked as the config gives
    them and as the portal wrote them on meetings remembered as theirs (other); the portal's filter matches a
    name's beginning, so a body's own committees' meetings come too, and are placed as any meeting is. Returns
    False, read nothing more, where a meeting remembered as an added body's isn't in its feeds (a name the portal
    spells another way than any asked): its prefix's history is read whole instead."""
    for name in names:
        if not opengov.under(name, prefix):
            continue
        wanted = opengov.key(name)
        remembered = {i for i, v in other.items() if opengov.key(v["body"]) == wanted}
        asked, seen = set(), set()
        for spelling in [name, *sorted({v["body"] for i, v in other.items() if i in remembered})]:
            if spelling in asked:
                continue
            asked.add(spelling)
            for feed in ("completed", "cancelled"):
                for item in read_feed(client, opengov.feed_url(feed, spelling)):
                    seen.add(item["id"])
                    if item["date"] < since or item["id"] in not_meetings:
                        continue
                    known = found.get(item["id"], {})
                    found[item["id"]] = {**item, **known, "name": known.get("name") or item.get("name"),
                                         "status": "cancelled" if feed == "cancelled" else known.get("status", "scheduled")}
        if remembered - seen:
            return False
    return True


def town_feeds(client, settings: dict, since: str, today, history: dict, not_meetings: dict,
               other: dict | None = None) -> dict:
    """The meetings from `since` on of every body whose name begins with one of the town's prefixes, from three
    feeds a prefix: upcoming; completed, for opengov.WINDOW_DAYS before the last run (a run that fails saves no
    status, so a gap in runs is read across), or every RECONCILE_EVERY_DAYS for opengov.RECONCILE_DAYS (a
    meeting filed weeks after its day); cancelled, from then to opengov.CANCELLED_AHEAD_DAYS ahead. A prefix not
    read before (history: each prefix's `since`, `bodies`, `ignore`, the day it was last read and last
    reconciled) has its whole completed and cancelled feeds read once, a quarter at a time (opengov.quarters), as
    does one whose `since` moved earlier, or whose town set every_body, or not read for LONGEST_GAP_DAYS. A body
    the town has just started reading (added_bodies) has its own whole history read, by its name (body_history),
    not its prefix's. A window's meetings of other years are dropped. Each meeting has its status, and its body's
    name if a feed gave it. other: the meetings remembered as other bodies' (place()), by id."""
    found = {}
    other = other or {}
    # A town that reads every body under its prefixes is marked so: setting every_body reads the history again.
    bodies = sorted(settings.get("bodies") or {}) + (["*every body*"] if settings.get("every_body") is True else [])
    ignore = sorted(settings.get("ignore") or {})
    for prefix in opengov.prefixes(settings):
        last = history.get(prefix)
        read = date.fromisoformat(last["read"]) if isinstance(last, dict) else None
        whole = (read is None or since < last["since"] or ("*every body*" in bodies and "*every body*" not in last["bodies"])
                 or (today - read).days > LONGEST_GAP_DAYS)
        if not whole:
            whole = not body_history(client, added_bodies(settings, last), prefix, since, other, not_meetings, found)
        reconciled = today if whole else date.fromisoformat(last.get("reconciled") or last["read"])
        reconcile = not whole and (today - reconciled).days >= opengov.RECONCILE_EVERY_DAYS
        back = opengov.RECONCILE_DAYS if reconcile else opengov.WINDOW_DAYS
        for feed in ("completed", "upcoming", "cancelled"):
            if feed == "upcoming":
                spans, years = [None], False
            elif whole:
                spans, years = opengov.quarters(today), False
            else:
                spans, years = opengov.windows(feed, today, read, back), True
            for span in spans:
                first, end = (d.isoformat() for d in span) if years else ("", "9999")
                for item in read_feed(client, opengov.feed_url(feed, prefix, span)):
                    if item["date"] < since or not first <= item["date"] <= end or item["id"] in not_meetings:
                        continue
                    known = found.get(item["id"], {})
                    found[item["id"]] = {**item, **known, "name": known.get("name") or item.get("name"),
                                         "status": "cancelled" if feed == "cancelled" else known.get("status", "scheduled")}
        history[prefix] = {"since": since, "bodies": bodies, **({"ignore": ignore} if ignore else {}),
                           "read": today.isoformat(), "reconciled": (today if reconcile else reconciled).isoformat()}
    for prefix in set(history) - set(opengov.prefixes(settings)):
        del history[prefix]
    return found


def others_remembered(previous: dict, since: str) -> dict:
    """The meetings the last run remembered as other bodies' (other_bodies), by id, from `since` on."""
    # (A status from before other_bodies kept dates gave the body alone.)
    other = {int(k): v if isinstance(v, dict) else {"body": v, "date": since}
             for k, v in previous.get("other_bodies", {}).items()}
    # A meeting the branch's first format gave up on ("(page not read)") is tried again.
    return {k: v for k, v in other.items() if v["date"] >= since and v["body"] != "(page not read)"}


def place(client, store: dict, items: dict, settings: dict, previous: dict, limit: int, errors: list,
          waiting: Waiting, today: date) -> dict:
    """Which body each meeting a town's prefixes listed is: its record's (pipeline/meeting_store.py) if it has
    one, the name its upcoming item gives, or else its page's, read once. Names are compared as opengov.normalize()
    writes them. A meeting of a body not in [opengov_meetings] bodies is remembered by its id, with its body and
    date, from `since` on (other_bodies), and not read again unless the town adds its body; one not yet read, past
    the run's `limit` of pages, waits for a later run (unread). A recorded meeting not yet checked against its page
    (one recorded by a town read body by body, whose feed lists every body its name begins) is read too: one of
    another body is moved to that body's board, or dropped if it has none (moved). A page that can't be read, or
    names no body, is tried on TRIES runs, then every RETRY_DAYS. Returns: found, the meetings of the town's bodies, each
    with its board and portal_body; pages, those read, by id; other, unread, moved; failing, the ids whose page
    couldn't be read this run; tries, those still to try again; waited, those counted as waiting."""
    since = str(settings["since"])
    bodies = opengov.Bodies(settings)
    other = others_remembered(previous, since)
    unread = {int(k): v for k, v in previous.get("unread", {}).items() if v["date"] >= since}
    tries = {int(k): v for k, v in previous.get("tries", {}).items() if isinstance(v, dict)}
    found, pages, moved, failing, waited, held = {}, {}, [], set(), set(), set()
    for meeting_id, item in items.items():
        # A body remembered as another's stays so, unless the town has since added it.
        if f"{opengov.SOURCE}-{meeting_id}" in store or (meeting_id in other and other[meeting_id]["body"] not in bodies):
            continue
        unread.pop(meeting_id, None)
        remembered = other.pop(meeting_id, None)
        name = item.get("name") or (remembered or {}).get("body")
        if name in bodies:
            found[meeting_id] = {**item, "board": bodies[name], "portal_body": bodies.portal_name(name)}
        elif name:
            other[meeting_id] = {"body": name, "date": item["date"]}
        else:
            unread[meeting_id] = {k: item[k] for k in ("date", "start_time", "location", "status")}
    unchecked = {int(m["id"].split("-", 1)[1]): m for m in store.values()
                 if m.get("source") == opengov.SOURCE and m["date"] >= since and not m.get("portal_body")}
    due = sorted([(item["date"], i) for i, item in unread.items()] + [(m["date"], i) for i, m in unchecked.items()],
                 reverse=True)
    asked = 0
    for day, meeting_id in due:
        tried = tries.get(meeting_id)
        if tried and tried["n"] >= TRIES and (today - date.fromisoformat(tried["last"])).days < RETRY_DAYS:
            held.add(meeting_id)
            continue
        # Every page asked counts, read or not.
        if asked >= limit:
            waiting.add(day)
            waited.add(meeting_id)
            held.add(meeting_id)
            continue
        asked += 1
        try:
            page = opengov.parse_meeting(client.get(opengov.meeting_url(meeting_id)).text)
            failed = None if page["body"] else f"{opengov.meeting_url(meeting_id)}: no public body named"
        except FetchError as e:
            failed = str(e)
        meeting = unchecked.get(meeting_id)
        if failed:
            n = (tried or {}).get("n", 0) + 1
            # Said as an error on its first TRIES runs; its weekly tries after are counted (pages_failing), not
            # said again each week.
            if n <= TRIES:
                errors.append(failed)
            failing.add(meeting_id)
            tries[meeting_id] = {"n": n, "last": today.isoformat()}
            continue
        tries.pop(meeting_id, None)
        pages[meeting_id] = page
        body = page["body"]
        if meeting is None:
            item = unread.pop(meeting_id)
            if body in bodies:
                found[meeting_id] = {**item, "id": meeting_id, "board": bodies[body], "portal_body": bodies.portal_name(body)}
            else:
                other[meeting_id] = {"body": body, "date": day}
        elif body in bodies:
            meeting["portal_body"] = bodies.portal_name(body)
            if bodies[body] != meeting["body"]:
                moved.append({"id": meeting["id"], "from": meeting["body"], "to": bodies[body]})
        elif any(opengov.under(body, p) for p in opengov.prefixes(settings)):
            moved.append({"id": meeting["id"], "from": meeting["body"], "to": None, "portal_body": body})
            other[meeting_id] = {"body": body, "date": day}
            del store[meeting["id"]]
        else:
            # A body under none of the town's prefixes can't be what its feed listed: most likely the page misread
            # (its "Public Body Name" cell changed), not the meeting another body's. Never dropped: tried again on
            # TRIES runs, then kept as recorded, its board's own name taken for its body, read for its documents as
            # any meeting is, and listed under moved (to its own board) for a person to look at.
            n = (tried or {}).get("n", 0) + 1
            if n < TRIES:
                errors.append(f"{opengov.meeting_url(meeting_id)}: names {body!r}, under none of the town's "
                              "prefixes; kept as recorded, tried again")
                tries[meeting_id] = {"n": n, "last": today.isoformat()}
                failing.add(meeting_id)
                del pages[meeting_id]
            else:
                tries.pop(meeting_id, None)
                meeting["portal_body"] = next((k for k, v in (settings.get("bodies") or {}).items()
                                               if v == meeting["body"]), "")
                moved.append({"id": meeting["id"], "from": meeting["body"], "to": meeting["body"],
                              "portal_body": body, "kept": "its page names a body under none of the town's prefixes"})
                errors.append(f"{opengov.meeting_url(meeting_id)}: names {body!r}, under none of the town's prefixes; "
                              f"kept as the {meeting['body']}'s")
    return {"found": found, "pages": pages, "other": other, "unread": unread, "moved": moved, "failing": failing,
            "tries": {i: n for i, n in tries.items() if i in unread or i in unchecked}, "waited": waited,
            # Not read this run, to place them: nor are they for their documents, until they're placed.
            "held": held}


def read(job: Run) -> dict:
    client, now, stamp, store = job.client, job.now, job.stamp, job.store
    storage, previous = job.storage, job.previous
    today = now.date().isoformat()
    settings = job.settings
    since = str(settings["since"])
    recent = (now.date() - timedelta(days=settings.get("recheck_days", 90))).isoformat()
    # Pages found not to be meetings (an annual calendar, an announcement): not read again.
    not_meetings = {int(k): v for k, v in previous.get("not_meetings", {}).items()}
    town_wide = bool(opengov.prefixes(settings))
    # A meeting more than a week past is looked at again every recheck_every_days: by default each run for a town
    # read body by body, as before, and every RECHECK_EVERY_DAYS for one read by prefix, whose many bodies' meetings
    # waiting for minutes would otherwise make its run the longest at the portal's one turn.
    every = settings.get("recheck_every_days", RECHECK_EVERY_DAYS if town_wide else 1)

    errors, pages, failing, waited, waiting = [], {}, set(), set(), Waiting()
    # A town read by prefix reads at most max_pages_per_run pages a run, newest first, to place meetings, and at most
    # max_rechecks_per_run of meetings already read, looking for changes (an amended agenda, minutes): every upcoming
    # one first, then those looked at longest ago, so a city's many meetings waiting for minutes are each looked at
    # in turn. A meeting new to the record is read for its documents within max_documents_per_run, as any town's.
    page_limit = settings.get("max_pages_per_run", 100)
    recheck_limit = settings.get("max_rechecks_per_run", 150)
    bodies = opengov.Bodies(settings)
    if town_wide:
        history = dict(previous.get("history", {}))
        items = town_feeds(client, settings, since, now.date(), history, not_meetings, others_remembered(previous, since))
        placed = place(client, store, items, settings, previous, page_limit, errors, waiting, now.date())
        found, pages, failing, moved = placed["found"], placed["pages"], placed["failing"], placed["moved"]
        waited, failing = placed["waited"], failing | placed["held"]
        for change in moved:
            if change["to"]:
                merge(store[change["id"]], {"body": change["to"], "title": title_for(change["to"], False)}, stamp,
                      track=True)
        for meeting_id, item in items.items():
            meeting = store.get(f"{opengov.SOURCE}-{meeting_id}")
            if meeting is not None:
                found[meeting_id] = {**item, "board": bodies.board(meeting.get("portal_body") or "") or meeting["body"]}
    else:
        found = body_feeds(client, settings, since, not_meetings)

    created, listed = 0, set()
    for item in found.values():
        meeting = store.get(f"{opengov.SOURCE}-{item['id']}")
        if meeting is None:
            meeting = new_meeting(store, item, item["board"], settings, stamp)
            created += 1
            if town_wide:
                meeting["portal_body"] = item["portal_body"]
        # A meeting its page marks cancelled stays so, whichever feed lists it.
        status = "cancelled" if meeting.get("cancelled_on_page") else item["status"]
        merge(meeting, {"date": item["date"], "start_time": item["start_time"], "location": item["location"],
                        "body": item["board"], "title": title_for(item["board"], False), "status": status,
                        "listed": True}, stamp, track=True)
        meeting["last_seen"] = stamp
        listed.add(meeting["id"])

    counts, checked = {"added": 0}, len(pages)
    limit = settings.get("max_documents_per_run", 60)
    # The pages read below, for documents or a look for changes (none by default: max_documents_per_run and
    # max_rechecks_per_run bound them, but a meeting with nothing to save yet costs its page all the same).
    page_reads = settings.get("max_page_reads_per_run")
    week = (now.date() - timedelta(days=7)).isoformat()
    # By day: a run a minute earlier than the last doesn't put the look off a day.
    due = (now.date() - timedelta(days=every - 1)).isoformat() if every > 1 else None

    def due_page(meeting: dict) -> bool:
        """Whether the meeting's page is due a read this run (its documents, or a look for changes)."""
        meeting_id = int(meeting["id"].split("-", 1)[1])
        if meeting_id in failing:
            return False
        if meeting_id in pages:
            return True
        if not wants_page(meeting, today, recent):
            return False
        # A meeting more than a week past, waiting for its minutes, is looked at every recheck_every_days.
        return not (due and meeting.get("page_checked") and meeting["date"] < week and meeting["page_checked"][:10] >= due)

    ours = [m for m in store.values() if m.get("source") == opengov.SOURCE and m["date"] >= since]
    for meeting in ours:
        # An upcoming meeting no longer in any feed was most likely withdrawn or moved. A town read by prefix
        # reads its past meetings' feeds for a window of weeks: a meeting before it is listed no longer, but
        # may still be due a look for its minutes.
        if meeting["id"] not in listed and meeting["date"] >= today and meeting.get("listed", True):
            merge(meeting, {"listed": False}, stamp, track=True)
    # A meeting recorded before its body was put in [opengov_meetings.ignore] keeps what its feeds say (its time,
    # place, a cancellation, no longer listed), and its page isn't read again.
    reading = [m for m in ours if (m["id"] in listed or (town_wide and m["date"] < today and m.get("listed") is not False))
               and not (town_wide and bodies.ignores(m.get("portal_body") or "")) and due_page(m)]
    rechecks, looked_now = None, {}
    if town_wide:
        # When each was last looked at, read or not (a page whose documents keep failing keeps its page_checked).
        looked = previous.get("looked", {})
        looks = sorted((m for m in reading if m.get("page_checked") and int(m["id"].split("-", 1)[1]) not in pages),
                       key=lambda m: (m["date"] < today, max(looked.get(m["id"], ""), m["page_checked"])))
        rechecks = {m["id"] for m in looks[:recheck_limit]}
    for meeting in sorted(reading, key=lambda m: (m["date"], m["id"]), reverse=True):
        meeting_id = int(meeting["id"].split("-", 1)[1])
        if rechecks is not None and meeting.get("page_checked") and meeting_id not in pages and meeting["id"] not in rechecks:
            continue
        page = pages.get(meeting_id)
        if counts["added"] >= limit or (page is None and page_reads is not None and checked >= page_reads + len(pages)):
            # A page already read, due only a check for changes, isn't waiting for its documents; nor is one counted
            # waiting to be placed.
            if not meeting.get("page_checked") and meeting_id not in waited:
                waiting.add(meeting["date"])
            continue
        if rechecks is not None:
            looked_now[meeting["id"]] = stamp
        if page is None:
            try:
                page = opengov.parse_meeting(client.get(opengov.meeting_url(meeting_id)).text)
            except FetchError as e:
                errors.append(str(e))
                continue
            checked += 1
        if page["annual_calendar"] or page["announcement"]:
            # Not a meeting: the year's calendar of regular meetings, or an announcement.
            not_meetings[meeting_id] = "annual calendar" if page["annual_calendar"] else "public announcement"
            del store[meeting["id"]]
            continue
        if page["cancelled"]:
            meeting["cancelled_on_page"] = True
            merge(meeting, {"status": "cancelled"}, stamp, track=True)
        if meeting["status"] == "cancelled":
            # As for the other sources, a cancelled meeting's notice isn't saved.
            meeting["page_checked"] = stamp
            continue
        try:
            complete = save_documents(client, meeting, page, storage, settings, stamp, counts, limit)
        except FetchError as e:
            errors.append(str(e))
            continue
        if complete:
            meeting["page_checked"] = stamp
        else:
            waiting.add(meeting["date"])

    videos = link_videos(client, store, settings, today, recent, errors) if settings.get("dockets") else 0

    status = {
        "updated_at": stamp,
        "meetings_listed": len(found),
        "meetings_created": created,
        "pages_read": checked,
        "documents_added": counts["added"],
        **waiting.status("meetings"),
        "videos_linked": videos,
        "requests": getattr(client, "request_count", None),
        "not_meetings": {str(k): v for k, v in sorted(not_meetings.items())},
        "errors": errors,
    }
    if town_wide:
        other = placed["other"]
        # Each body left out, once however the portal spells it, less those the town leaves out on purpose
        # ([opengov_meetings.ignore]): the network's report lists them (pipeline/network.py bodies_left_out), as
        # bodies a town may want to add, in place of a warning in each town's run.
        names = {}
        for name in sorted(v["body"] for v in other.values() if not v["body"].startswith("(")):
            if not bodies.ignores(name):
                names.setdefault(opengov.key(name), name)
        status |= {"moved": moved, "history": history, "other_body_names": sorted(names.values()),
                   "other_bodies": {str(k): v for k, v in sorted(other.items())},
                   "unread": {str(k): v for k, v in sorted(placed["unread"].items())},
                   "tries": {str(k): v for k, v in sorted(placed["tries"].items())},
                   "pages_failing": len(placed["tries"]),
                   # Kept for the meetings still read for changes.
                   "looked": {k: v for k, v in sorted({**previous.get("looked", {}), **looked_now}.items())
                              if k in store and store[k].get("page_checked")}}
    return status


# Its own vendor name: the vendor gate (pipeline/http.py VendorGate) and the archive's held-back vendors know the
# portal's reader by it, not by a host every vendor-less reader may share. Its ClerkBase dockets are read under it too.
# In the archive's listing pass (its turn: TURN_STEP_SECONDS): its whole history's feeds on a first pass (later
# passes go on from the history and unread meetings kept with the pass's store: carried_with_store, so only a
# window and the upcoming feed), then at most these pages, 5 seconds apart: to place meetings, and for their
# documents or a look for changes. The pass lists a document without asking for it (http.DOCUMENT_ADDRESS), so
# documents cost no request there.
TURN_CAPS = {"max_pages_per_run": 15, "max_page_reads_per_run": 20, "max_documents_per_run": 40,
             "max_rechecks_per_run": 5}
READER = Reader("opengov_meetings", "opengov", "Rhode Island's Open Meetings portal", delay=5.0, timeout=90,
                turn_caps=TURN_CAPS, carried=("not_meetings", "other_bodies", "tries"),
                carried_with_store=("history", "unread", "looked"),
                hidden=("not_meetings", "other_bodies", "unread", "history", "tries", "other_body_names", "looked"))


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
