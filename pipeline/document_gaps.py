"""Where a town's meetings are missing their agendas and minutes, for the network's report.

A board's documents can be posted where the town's sources don't read them (a
department's own page), its listing can be recorded under another board's name
than its documents' (the city calendar's "Beverly Retirement Board", the Agenda
Center's "Contributory Retirement Board"), or a reader can be weeks behind.
None of these fails a run, and each is plain in the data. This counts, from the
meetings as the site lists them (pipeline/listings.py), for the meetings held in
the last WINDOW_DAYS days (not today's, and not cancelled ones):

  no_documents  boards with at least MIN_MEETINGS meetings and no agenda or
                minutes for any of them
  no_minutes    boards with at least MIN_MEETINGS meetings held MINUTES_DAYS
                or more days ago, with agendas but no minutes for any of them
                (minutes come weeks after a meeting, once the board approves
                them)
  pairs         a meeting only a calendar lists (a city calendar, a district's
                feed or schedule), with no documents, left apart from the
                meeting it most likely is (pipeline/identity.py, rule 5), on the day another board
                whose name shares a word with its own (meeting_names.
                distinct_words) has a meeting with documents from another
                source: most likely one meeting listed under two names. A
                listing marked postponed or rescheduled isn't one: it was
                moved to another day
  beside        a listing whose board no other listing names, on the day and at
                the time of another board's meeting, that the meetings run left
                under its own name (fetch_meetings.seen_once_beside_another, from
                meetings/status.json): a meeting listed by its subject, or under a
                name no other source gives its board
  status_notes  a listing whose note (a CivicPlus event's description) has a
                status word its reader didn't read as the meeting's status
                (civicplus.status_note(), from meetings/status.json): a
                cancellation written in a way no rule reads yet, or the city's
                own words about something else
  cancel_notices  a meeting listed as scheduled, from the window's start on
                (upcoming ones too), whose latest agenda's summary says the
                meeting is cancelled (says_cancelled()): a notice posted as its
                agenda, or an agenda stamped cancelled, where its listing isn't
  waiting       each document reader's meetings still waiting for their
                documents, from its status file under data/meetings/ (a reader
                saves only so many documents a run, newest first)

Many towns' boards don't post minutes, or post them late, and a board can meet
the same day as another of a like name: these are leads to look at, not
errors. Each town's daily run keeps the counts in its run record
(pipeline/network.py, run.json, "documents"), with at most MAX_LISTED of each,
so the network's report (network.py documents) reads only the run records.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

from pipeline import identity, listings, summarize
from pipeline.absences import NOT_HELD
from pipeline.meeting_names import distinct_words
from pipeline.waiting import readers

WINDOW_DAYS = 90
MINUTES_DAYS = 45
MIN_MEETINGS = 2
MAX_LISTED = 20
# Sources that list a meeting's date and time, with no documents of their own; and a Drive reader's
# entries from a district's schedule (from_schedule).
CALENDARS = identity.CALENDARS


# A summary's sentence that says its meeting is cancelled: "Meeting cancelled for lack of a quorum", "The notice is
# marked cancelled.", "the regular session is canceled because the clerk is unavailable", "Design Advisory Board
# meeting canceled for October 13, 2026." The meeting, session, notice or agenda is named just before the word, with
# at most "is", "has been", "marked" between; and not another day's ("The agenda also says the November 16 regular
# meeting is cancelled").
CANCELLED_WORD = re.compile(r"\b(?:cancell?ed|canceled)\b", re.I)
CANCELLED_THING = re.compile(r"\b(?:meeting|session|notice|agenda)((?:\s+(?:is|was|has|have|been|marked|now|hereby))*)\s*$",
                             re.I)
ANOTHER_DAY = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d|\d", re.I)


def says_cancelled(summary: dict | None) -> bool:
    """Whether an agenda's summary (its headline and summary) says the meeting is cancelled."""
    text = " ".join(str((summary or {}).get(k) or "") for k in ("headline", "summary"))
    for sentence in re.split(r"(?<=[.;])\s+", text):
        for word in CANCELLED_WORD.finditer(sentence):
            before = sentence[:word.start()]
            if CANCELLED_THING.search(before) and not ANOTHER_DAY.search(before):
                return True
    return False


def cancel_notices(data_dir: Path, meetings: dict, since: str) -> list[dict]:
    """The meetings from since on listed as scheduled whose latest agenda's summary says they're cancelled."""
    found = []
    for m in meetings.values():
        if m["date"] < since or m.get("status", "scheduled") != "scheduled" or not m.get("agendas"):
            continue
        summary = summarize.cached(data_dir, m["agendas"][-1]["sha256"], "agenda", current=False)
        if says_cancelled(summary):
            found.append({"date": m["date"], "board": m["body"], "headline": summary.get("headline") or ""})
    return sorted(found, key=lambda f: (f["date"], f["board"]), reverse=True)


def has_agenda(meeting: dict) -> bool:
    return bool(meeting.get("agendas") or meeting.get("agenda_url") or meeting.get("documents_url"))


def has_minutes(meeting: dict) -> bool:
    return bool(meeting.get("minutes") or meeting.get("minutes_url"))


def run_status(data_dir: Path) -> dict:
    """The meetings run's status (meetings/status.json), or {} where there's none or it can't be read."""
    try:
        return json.loads((data_dir / "meetings" / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def waiting(data_dir: Path, since: str = "") -> tuple[dict[str, dict], dict[str, dict]]:
    """Each reader's meetings or documents waiting for a later run, by its status file's name, with their unit
    ("<unit>_waiting": meetings, documents, posts): those whose newest meeting ("waiting_newest",
    pipeline/waiting.py) is on or after since, the report's window, and those older, apart. A reader that
    doesn't give its newest is counted in the window. Older ones are a new town's first reading of its past
    meetings, which shrinks every run: counted with the window's, they'd hide a reader that's stuck."""
    window, older = {}, {}
    for name, reader in readers(data_dir).items():
        newest = reader["newest"]
        if newest and newest < since:
            older[name] = {"count": reader["count"], "unit": reader["unit"], "newest": newest}
        else:
            window[name] = {"count": reader["count"], "unit": reader["unit"]}
    return window, older


def gaps(data_dir: Path, town: str = "", today: date | None = None) -> dict:
    # The runner's day where the caller gives none, as network.document_coverage() does.
    today = today or date.today()  # noqa: DTZ011
    since = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    minutes_by = (today - timedelta(days=MINUTES_DAYS)).isoformat()
    meetings, _ = listings.read(data_dir, town=town)
    held = [m for m in meetings.values()
            if since <= m["date"] < today.isoformat() and m.get("status") != "cancelled"]
    by_board: dict[str, list[dict]] = {}
    for m in held:
        by_board.setdefault(m["body"], []).append(m)

    no_documents, no_minutes = [], []
    for board, group in sorted(by_board.items()):
        if len(group) >= MIN_MEETINGS and not any(has_agenda(m) or has_minutes(m) for m in group):
            no_documents.append({"board": board, "meetings": len(group)})
            continue
        old = [m for m in group if m["date"] <= minutes_by]
        if len(old) >= MIN_MEETINGS and any(has_agenda(m) for m in old) and not any(has_minutes(m) for m in group):
            no_minutes.append({"board": board, "meetings": len(old)})

    by_day: dict[str, list[dict]] = {}
    for m in held:
        by_day.setdefault(m["date"], []).append(m)
    pairs = []
    for day, group in sorted(by_day.items()):
        for m in group:
            # A listing moved to another day (postponed, or rescheduled: "RESCHEDULED to 10-14") isn't a
            # second listing of the meeting held that day.
            if ((m.get("source", "calendar") not in CALENDARS and not m.get("from_schedule")) or has_agenda(m) or has_minutes(m)
                    or m.get("status") in NOT_HELD):
                continue
            words = distinct_words(m["body"], town)
            other = next((o for o in group if o is not m and o["body"] != m["body"] and (has_agenda(o) or has_minutes(o))
                          and o.get("source") != m.get("source", "calendar")
                          and words & distinct_words(o["body"], town)), None)
            if other:
                pairs.append({"date": day, "board": m["body"], "other": other["body"]})

    beside = [{"date": b["date"], "board": b["board"], "other": " and ".join(b["beside"])}
              for b in run_status(data_dir).get("seen_once_beside_another", [])
              if isinstance(b, dict) and since <= b.get("date", "") < today.isoformat()]

    notes = sorted((dict(n, calendar=name) for name, c in (run_status(data_dir).get("calendars") or {}).items()
                    if isinstance(c, dict) for n in c.get("status_notes", []) if n.get("date", "") >= since),
                   key=lambda n: (n["date"], n["board"]), reverse=True)
    notices = cancel_notices(data_dir, meetings, since)

    no_documents.sort(key=lambda b: (-b["meetings"], b["board"]))
    no_minutes.sort(key=lambda b: (-b["meetings"], b["board"]))
    return {
        "since": since,
        "until": (today - timedelta(days=1)).isoformat(),
        "held": len(held),
        "boards": len(by_board),
        "counts": {"no_documents": len(no_documents), "no_minutes": len(no_minutes), "pairs": len(pairs),
                   "beside": len(beside), "status_notes": len(notes), "cancel_notices": len(notices)},
        "no_documents": no_documents[:MAX_LISTED],
        "no_minutes": no_minutes[:MAX_LISTED],
        "pairs": pairs[:MAX_LISTED],
        "beside": beside[:MAX_LISTED],
        "status_notes": [{k: n[k] for k in ("date", "board", "note")} for n in notes[:MAX_LISTED]],
        "cancel_notices": notices[:MAX_LISTED],
        **dict(zip(("waiting", "backlog"), waiting(data_dir, since), strict=True)),
    }
