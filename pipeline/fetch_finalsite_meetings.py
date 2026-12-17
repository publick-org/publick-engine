"""Collect a school board's meetings, agendas and minutes from its Finalsite page.

Many school districts post their board's meetings on their own Finalsite
website rather than with the town's (see pipeline/finalsite.py). In
Wallingford, Connecticut that is the Board of Education and its committees:
one post a meeting, with the agenda and minutes as Google Docs. Meetings are
recorded alongside the town's under data/meetings/, as their own meetings:
the boards are named in [finalsite_meetings.bodies], and none of them is a
board the town's calendar collects.

Each run reads the board's page once. A new post's body is read once; a
post is read again while its meeting is recent (recheck_days, default 60)
and it has no minutes yet, for the minutes and recording added after the
meeting. Posts for meetings before `since` are never read.

Agendas and minutes are saved as PDFs, Google Docs as exported by Google.
A Doc is edited in place (draft minutes become approved minutes at the same
address), so a saved Doc is exported again while it can still change: an
agenda until its meeting, minutes while the meeting is recent. A changed Doc
is saved as a new version and the change recorded in the meeting's history;
an unchanged one isn't saved again. Backup folders, presentations, and other
documents (Wallingford's "Motions") are kept as links, never downloaded. A
cancelled meeting's agenda is linked, not saved. A file the latest saved
already has, found at a new address, keeps the new address, so it isn't
downloaded again. A file that fails is tried on the next runs, three in all,
then once a week (pipeline/revize.py Tries, kept in the status's failed_files);
three downloads in a row with no answer (the host down) leave the rest of the
run's files for the next run.

Titles that name no listed board, or no date, are listed in the run's
summary, not guessed at.

A district that posts each meeting only when its agenda is ready may publish
the year's dates on a page of their own (Wallingford's "Board of Education
Schedule 2026": "10/19/26 Operations Comm.", "10/26/26 BOE Meeting").
schedule_url names it, and [finalsite_meetings.schedule_names] the boards by
the names it uses; its upcoming meetings are listed to schedule_days_ahead
(default 60) days out. When the district posts one, the post takes over its
record, which keeps its page address. A scheduled meeting that leaves the
schedule before it happens, with no post, is marked as no longer listed.

Usage:
    python -m pipeline.fetch_finalsite_meetings [--town wallingford]
"""

from __future__ import annotations

import hashlib
import html
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from pipeline import dates, finalsite, htmlfile, linkpage, meeting_reader, revize, wordfile
from pipeline.meeting_reader import Reader, Run
from pipeline.meeting_store import (add_document, merge, save_document, slugify,
                                    unique_slug)
from pipeline.filelist import title_for
from pipeline.http import FetchError


def new_meeting(store: dict, post: dict, info: dict, settings: dict, stamp: str, meeting_id: str | None = None,
                source_url: str | None = None) -> dict:
    meeting = {
        "id": meeting_id or f"{finalsite.SOURCE}-{post['post_id']}",
        "source": finalsite.SOURCE,
        "source_url": source_url or settings["page_url"],
        "source_name": settings["source_name"],
        "post_id": post["post_id"],
        "first_seen": stamp,
        "slug": unique_slug(f"{info['date']}-{slugify(info['body'])}", store),
        "date": info["date"],
        "body": info["body"],
        "start_time": None,
        "end_time": None,
        "location": "",
    }
    store[meeting["id"]] = meeting
    return meeting


# The weekday after a date in the schedule: '1/19/27 (Tues.)'.
SCHEDULE_WEEKDAY = re.compile(r"^\s*\([A-Za-z.]+\)")
SCHEDULE_MONTH = re.compile(r"\b(?:JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER)\b")


def parse_schedule(page: str) -> list[tuple[str, str]]:
    """(name, date) pairs from a schedule page: each date and the words after it, up to the
    next date or month heading ('10/19/26 Operations Comm.' -> ('Operations Comm.', '2026-10-19'))."""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S | re.I)
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())
    found = []
    days = dates.find_dates(text, short_dashed_years=False)
    for i, d in enumerate(days):
        end = days[i + 1].start if i + 1 < len(days) else min(len(text), d.end + 80)
        name = SCHEDULE_MONTH.split(SCHEDULE_WEEKDAY.sub("", text[d.end:end]))[0].strip(" -")
        found.append((name, d.day.isoformat()))
    return found


def update_schedule(store: dict, page: str, settings: dict, today: str, stamp: str) -> int:
    """Record the schedule's upcoming meetings, to schedule_days_ahead out, that no post lists
    yet. (A past date with no post isn't taken for a meeting that was held.) Returns how many are new."""
    ahead = (date.fromisoformat(today) + timedelta(days=settings.get("schedule_days_ahead", 60))).isoformat()
    scheduled = {(body, day) for name, day in parse_schedule(page)
                 if (body := finalsite.find_board(name, [], settings["schedule_names"]))
                 and max(settings["since"], today) <= day <= ahead}
    recorded = {(m["body"], m["date"]) for m in store.values() if m.get("source") == finalsite.SOURCE}
    added = 0
    for body, day in sorted(scheduled - recorded):
        meeting = new_meeting(store, {"post_id": None}, {"date": day, "body": body}, settings, stamp,
                              meeting_id=f"schedule-{slugify(body)}-{day}", source_url=settings["schedule_url"])
        meeting.update(title=title_for(body, False), status="scheduled", special=False, listed=True, last_seen=stamp)
        added += 1
    # An upcoming meeting known only from the schedule that has left it was probably moved or cancelled.
    for m in store.values():
        if (m["id"].startswith("schedule-") and m.get("source") == finalsite.SOURCE and m.get("listed", True)
                and m["date"] >= today and (m["body"], m["date"]) not in scheduled):
            merge(m, {"listed": False}, stamp, track=True)
    return added


def adopt_scheduled(store: dict, post: dict, info: dict) -> dict | None:
    """A meeting first recorded from the schedule, now posted: it becomes the post's record,
    keeping its page address."""
    scheduled = store.pop(f"schedule-{slugify(info['body'])}-{info['date']}", None)
    if scheduled:
        scheduled.update(id=f"{finalsite.SOURCE}-{post['post_id']}", post_id=post["post_id"])
        store[scheduled["id"]] = scheduled
    return scheduled


def download(client, url: str, settings: dict) -> tuple[bytes, str, str, dict]:
    """A document's PDF, its SHA-256, its id, and where it came from. Nothing is saved: the caller saves it if
    it's new. A document posted as a web page ([page_meetings] page_documents) is a PDF of the page's text."""
    if linkpage.is_page_document(url, settings):
        page = client.get(url).text
        if not htmlfile.paragraphs(page):
            raise FetchError(f"{url}: a page with no text")
        content = htmlfile.to_pdf(page)
        sha = hashlib.sha256(content).hexdigest()
        return content, sha, f"{hashlib.sha256(url.encode()).hexdigest()[:16]}-{sha[:8]}", {
            "source_url": url, "posted_by": settings["source_name"],
            "posted_on": finalsite.posted_on(url, settings["source_name"]),
            "converted_from": "html"}
    response = client.get(finalsite.download_url(url))
    content = response.content
    if not content.startswith(b"%PDF"):
        # A Doc that isn't shared publicly answers with a sign-in page.
        raise FetchError(f"{url}: not a PDF")
    sha = hashlib.sha256(content).hexdigest()
    key = finalsite.file_key(url) or hashlib.sha256(url.encode()).hexdigest()[:16]
    return content, sha, f"{key}-{sha[:8]}", {
        "source_url": url,
        "posted_by": settings["source_name"],
        "posted_on": finalsite.posted_on(url, settings["source_name"]),
        "original_filename": finalsite.original_filename(response.headers.get("content-disposition", "")),
    }


# Downloads failing one after another for want of an answer (host_down) before a run leaves the rest of its files
# for the next: the host is down, and each file not asked for keeps its tries.
DOWN_AFTER = revize.FAILURES_IN_A_ROW


def host_down(error: FetchError) -> bool:
    """Whether a failed download says the file's host is down (no answer, a timeout, a server error), not that the
    file itself can't be had (a 404, a sign-in page where a Doc isn't shared)."""
    return error.kind in ("timeout", "connection") or (error.status or 0) >= 500


def update_documents(client, meeting: dict, storage, settings: dict, today: str, recent: str, stamp: str,
                     counts: dict, errors: list, tries: revize.Tries) -> None:
    """Save a meeting's agenda and minutes if they are new or have changed, adding to `counts` ("downloads" counts
    each file asked for, saved or not; "down" the downloads that failed in a row for want of an answer). A file that
    is the latest saved, fetched from a new address, keeps that address, so it isn't downloaded again. A file that
    fails is tried on the next runs, up to revize.TRIES in all, then once a week (`tries`, revize.Tries). Once
    DOWN_AFTER downloads in a row have had no answer, nothing more is asked for this run."""
    for kind, field in (("agenda", "agendas"), ("minutes", "minutes")):
        if counts["down"] >= DOWN_AFTER:
            return
        url = meeting.get(f"{kind}_url")
        docs = meeting.get(field, [])
        if not url or (kind == "agenda" and meeting["status"] == "cancelled" and not docs):
            continue
        latest = docs[-1] if docs else None
        same = bool(latest) and latest["source_url"] == url
        if same:
            # The same document: only a Google Doc or a web page can change, while its meeting is upcoming
            # (an agenda) or recent (minutes).
            editable = finalsite.is_google_doc(url) or linkpage.is_page_document(url, settings)
            if not editable or meeting["date"] < (today if kind == "agenda" else recent):
                continue
        tries.seen(url)
        if tries.given_up(url):
            continue
        if same:
            counts["checked"] += 1
        counts["downloads"] += 1
        try:
            content, sha, doc_id, fields = download(client, url, settings)
        except FetchError as e:
            errors.append(str(e))
            if tries.retrying(url):
                # The weekly retry of a file given up says nothing new of its host; retries failing so one after
                # another pause the run's other retries (revize.Tries.paused), not its new files.
                counts["down_retries"] = counts["down_retries"] + 1 if host_down(e) else 0
                tries.paused = tries.paused or counts["down_retries"] >= DOWN_AFTER
            else:
                counts["down"] = counts["down"] + 1 if host_down(e) else 0
                if counts["down"] >= DOWN_AFTER:
                    errors.append(f"{DOWN_AFTER} downloads in a row had no answer: the rest wait for the next run")
            tries.failed(url, e)
            continue
        counts["down"] = counts["down_retries"] = 0
        tries.worked(url)
        # The same bytes, or a page's same text (pipeline/wordfile.py), at this address or a new one.
        if wordfile.unchanged(latest, content, fields.get("converted_from"), storage, field):
            latest["source_url"] = url
            continue
        doc = save_document(storage, field, doc_id, content, stamp, sha, **fields)
        add_document(meeting, field, kind, doc, stamp)
        counts["changed" if same else "added"] += 1


def read(job: Run) -> dict:
    client, now, stamp, store = job.client, job.now, job.stamp, job.store
    storage = job.storage
    today = now.date().isoformat()
    settings = job.settings
    since, bodies = settings["since"], settings["bodies"]
    recent = (now.date() - timedelta(days=settings.get("recheck_days", 60))).isoformat()

    page = client.get(settings["page_url"]).text
    posts = finalsite.parse_board(page)
    if not posts:
        # The page always lists the current year's meetings: none means its layout changed.
        raise FetchError(f"{settings['page_url']}: no posts found")

    created, unrecognized, listed, to_read = 0, [], set(), []
    for post in posts:
        info = finalsite.parse_title(post["title"], bodies)
        if info is None:
            unrecognized.append(post["title"])
            continue
        if info["date"] < since:
            continue
        meeting = store.get(f"{finalsite.SOURCE}-{post['post_id']}")
        new = meeting is None
        if new:
            meeting = adopt_scheduled(store, post, info)
            if meeting is None:
                meeting = new_meeting(store, post, info, settings, stamp)
                created += 1
            meeting["source_url"] = settings["page_url"]
        merge(meeting, {"date": info["date"], "body": info["body"], "title": title_for(info["body"], info["special"]),
                        "posted_title": post["title"], "status": info["status"], "special": info["special"],
                        "listed": True}, stamp, track=True)
        meeting["last_seen"] = stamp
        listed.add(meeting["id"])
        if new or (meeting["date"] >= recent and meeting["status"] == "scheduled" and not meeting.get("minutes_url")):
            to_read.append((post, meeting))

    # Newest first: the first run of a long year reads the rest on later runs.
    to_read.sort(key=lambda pm: pm[1]["date"], reverse=True)
    batch = to_read[:settings.get("max_posts_per_run", 40)]
    errors, counts = [], {"added": 0, "changed": 0, "checked": 0, "downloads": 0, "down": 0, "down_retries": 0}
    tries = revize.Tries(job.previous.get("failed_files"), today)
    errors += tries.notes
    for post, meeting in batch:
        try:
            fragment = client.get(finalsite.post_url(settings["page_url"], post["element"], post["post_id"])).text
        except FetchError as e:
            errors.append(str(e))
            continue
        merge(meeting, finalsite.meeting_fields(finalsite.parse_post(fragment, settings["page_url"])), stamp, track=True)
        meeting["checked_at"] = stamp

    scheduled = (update_schedule(store, client.get(settings["schedule_url"]).text, settings, today, stamp)
                 if settings.get("schedule_url") else 0)

    for meeting in sorted(store.values(), key=lambda m: (m["date"], m["id"])):
        if meeting.get("source") != finalsite.SOURCE or meeting["date"] < since or meeting["id"].startswith("schedule-"):
            continue
        # An upcoming meeting whose post is gone was most likely called off or moved.
        if meeting["id"] not in listed and meeting["date"] >= today and meeting.get("listed", True):
            merge(meeting, {"listed": False}, stamp, track=True)
        update_documents(client, meeting, storage, settings, today, recent, stamp, counts, errors, tries)

    reported = job.previous.get("unrecognized_titles", [])
    status = {
        "updated_at": stamp,
        "posts_listed": len(posts),
        "posts_read": len(batch),
        "posts_waiting": len(to_read) - len(batch),
        # The newest meeting date of the posts left for a later run (pipeline/waiting.py).
        "waiting_newest": to_read[len(batch)][1]["date"] if len(to_read) > len(batch) else None,
        "meetings_created": created,
        "scheduled_meetings_added": scheduled,
        "documents_added": counts["added"],
        "documents_changed": counts["changed"],
        "documents_rechecked": counts["checked"],
        "downloads": counts["downloads"],
        "requests": getattr(client, "request_count", None),
        # Titles without a date or a listed board: add the board to [finalsite_meetings.bodies] if it's one.
        "unrecognized_titles": sorted(unrecognized),
        "new_unrecognized_titles": sorted(set(unrecognized) - set(reported)),
        "more_pages": finalsite.more_pages(page),
        "errors": errors,
        # Each file that failed, with its tries (revize.Tries): one given up isn't asked for again until a week on.
        "failed_files": tries.kept(),
    }
    return status


READER = Reader("finalsite_meetings", "finalsite", "The board's Finalsite page",
                unplaced=("new_unrecognized_titles", "No listed board or no date in the post title {name!r}"),
                warnings=lambda status: ["The board's page lists its posts on more than one page; only the first is read."]
                if status["more_pages"] else [])


def run(config: dict, client, data_dir: Path, now: datetime | None = None) -> dict:
    return meeting_reader.run(READER, read, config, client, data_dir, now)


def main() -> int:
    return meeting_reader.main(READER, run, __doc__)


if __name__ == "__main__":
    sys.exit(main())
