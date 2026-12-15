"""Find the town's new meeting recordings, match each to its meeting, and transcribe them.

See pipeline/recordings.py for the [recordings] table and what's kept, and
pipeline/transcribe.py for how a recording is read and transcribed.

Each run:
0. Where a source's recordings are those the town's meeting listings link
   (youtube.from_meetings(), zoom.from_meetings()), reads the links its listings of the last few
   days give now, from each calendar that can read them alone
   (fetch_meetings.video_links(), a request each): a video linked the night
   of its meeting is matched in the next run, not after the next daily run
   has saved it. They're given to the meetings that have none, for this run
   only; meetings.json is the daily run's.
1. Lists each source's recordings of meetings on or after [recordings] since,
   and at most max_age_days old, and matches each new one, and each one not
   yet matched, to its meeting.
2. Transcribes the matched recordings, newest meeting first: each meeting
   once, and not one whose minutes have come. A recording is transcribed only
   if what it's likely to take fits what's left of the run's --hours (Whisper
   at transcribe.SPEED times real time, or PROMPTED_SPEED for a meeting
   with an agenda); the rest wait for the next run. The
   audio and the transcript go in the documents bucket, under recordings/ and
   transcripts/, and the recording's entry in recordings.json is saved after
   each one, so a run stopped partway keeps what it finished.

A recording that fails to be read or transcribed is tried again on the next
run, up to MAX_TRIES times. One whose platform has no audio for it yet (the
Internet Archive converting an upload, a YouTube video not public yet) waits
without counting a try. One its platform publishes again (a new "published"
time) gets its tries back.

A person sends one back with --again (its failed tries and error cleared, so
it's tried as if new: after a fix in the engine, or once its platform serves
it) or --redo (its transcript made again: one made mostly of gaps). Either is
given a recording's id as recordings.json keeps it, in place of editing that
file by hand. A recording redone keeps its transcript, marked `redo`, until a
new one is saved over it, so a redo that fails or waits loses nothing; a
YouTube recording's kept parts are reused, so only the parts with gaps are
asked again (pipeline/gemini.py). One sent back that the run won't transcribe
(its meeting's minutes have come, its meeting is older than the run reads,
another of its meeting's recordings is the one transcribed, or it isn't
matched to a meeting) is listed as not tried, and fails the command.

Usage:
    python -m pipeline.fetch_recordings [--town lowell] [--hours 4] [--find-only]
                                        [--again ID ...] [--redo ID ...]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline import coverage, listings, recording_meetings, recordings, transcribe, vocabulary, youtube
from pipeline.absences import NOT_HELD
from pipeline.build_site import main_boards
from pipeline.config import DATA_DIR, DEFAULT_TOWN, configured, load_config
from pipeline.documents import open_documents
from pipeline.fetch_meetings import VIDEO_DAYS, linked_recording, video_links
from pipeline.files import save_json
from pipeline.http import FetchError, vendor_client

MAX_TRIES = recordings.MAX_TRIES
# Reading the audio, counted against the run's hours as a share of the recording's length, erring slow:
# a four-hour meeting's took 7.6 minutes, and the Recordings runs of 2026-10-30 to 2026-11-02 took 1.3%
# to 7.5% of each recording's length.
DOWNLOAD_SHARE = 1 / 12
# How much faster than real time Gemini is counted on to transcribe a YouTube video, a part at a time.
YOUTUBE_SPEED = 10
# Counted for a recording whose platform doesn't give its length, until its audio is read.
UNKNOWN_SECONDS = 3 * 3600


def earliest(settings: dict, today: date) -> str:
    """The first meeting date whose recordings are read: [recordings] since, at most max_age_days back."""
    oldest = (today - timedelta(days=settings.get("max_age_days", recordings.MAX_AGE_DAYS))).isoformat()
    return max(oldest, str(settings.get("since", oldest)))


def find(config: dict, client, store: dict, meetings: dict, moved: dict, since: str, today: str,
         stamp: str) -> dict:
    """List each source's recordings into the store, and match the ones not yet matched."""
    counts = {"listed": 0, "new": 0, "matched": 0, "unmatched": [], "errors": []}
    for i, source in enumerate(config["recordings"]["sources"]):
        module = recordings.platform(source["platform"])
        try:
            # A platform that reads the town's own listings (YouTube's links) is given the meetings.
            found = module.find(client, source, since, config["site"]["timezone"],
                                **({"meetings": meetings} if getattr(module, "READS_MEETINGS", False) else {}),
                                **({"today": date.fromisoformat(today)} if getattr(module, "READS_TODAY", False) else {}))
        except FetchError as e:
            counts["errors"].append(f"{source['platform']} (source {i + 1}): {e}")
            continue
        kept = []
        for item in found:
            if not item.get("date") or not since <= item["date"] <= today:
                if item.get("undated"):
                    # A line of the town's page whose date doesn't read (a typo): reported, not guessed at.
                    counts["unmatched"].append(f"{item.get('title')} ({item['id']}): its date doesn't read")
                continue
            if item.get("board") == recordings.LISTED:
                town = config.get("town", {}).get("name", "")
                board = listed_board(item, meetings, moved, town)
                if not board and recording_meetings.TABLE in config and recordings.town_meeting_title(item.get("title", ""), town):
                    # The town's Town Meeting, which its calendars don't list: the daily run makes the meeting, and
                    # the recording is matched to it by its id, one a session (recording_meetings.made_id()).
                    board, item["makes_meeting"] = recordings.TOWN_MEETING, True
                    item["listing"] = recording_meetings.made_id(item)
                if not board:
                    # Another program, or a meeting not listed (yet): looked for again each run, not kept. Reported
                    # where its title names a kind of body, or two words of a board's name listed that day (a
                    # committee titled by a name it no longer has), so a person sees it; a channel's other programs
                    # aren't.
                    title = item.get("title", "")
                    if recordings.names_a_body(title) or (
                            recording_meetings.TABLE in config and recordings.mentions_town_meeting(title, town)):
                        counts["unmatched"].append(f"{item.get('title')} ({item['id']}): no board listed that day "
                                                   "is named in its title")
                    elif near := recordings.near_a_listed_board(title, item["date"], meetings, town):
                        counts["unmatched"].append(f"{item.get('title')} ({item['id']}): no board listed that day "
                                                   f"is named in its title; it has words of the {near}'s name")
                    continue
                item["board"] = board
            kept.append(item)
        # The source's recordings of each board's day, a meeting's parts counted as one.
        per_day = {}
        for item in kept:
            per_day.setdefault(board_day(item), set()).add("parts" if item.get("part") else item["id"])
        # A recording a source gives more than once in a run (a video several meetings' listings link) isn't
        # moved to its listing: which one comes last is the store's order, not the platform's choice.
        ids = Counter(item["id"] for item in kept)
        for item in kept:
            counts["listed"] += 1
            recording = store.get(item["id"])
            if recording is None:
                recording = store[item["id"]] = {"found_at": stamp}
                counts["new"] += 1
            before = recording.get("published")
            recording.update({k: v for k, v in item.items() if k != "media"}, source=i)
            if before and item.get("published") not in (None, before) and not recording.get("transcript"):
                # Published again (a stream's recording made public): the tries it failed were of what was there before.
                recording.pop("tries", None)
                recording.pop("error", None)
            if recording.get("seconds"):
                # Its platform has its audio now (a stream that has run and been published).
                recording.pop("not_ready_since", None)
            meeting = meetings.get((moved or {}).get(recording.get("meeting"), recording.get("meeting")))
            listed = meetings.get((moved or {}).get(item.get("listing"), item.get("listing"))) if item.get("listing") else None
            if (meeting is not None and listed is not None and listed is not meeting and ids[item["id"]] == 1
                    and listed.get("status") not in NOT_HELD):
                # Posted with another listing now (a share a council's event links too, after its committee's):
                # it goes there, its transcript with it.
                recordings.rematch(recording, listed["id"], stamp)
                meeting = listed
                counts["matched"] += 1
            left = False
            if recording.get("meeting") and not recordings.fits(recording, meeting):
                # Its title names another board or day than when it was matched: a live stream scheduled
                # under the last one's title, renamed once it ran. Matched again (recordings.rematched()).
                if recordings.rematched(recording, meeting, meetings, moved,
                                        alone=len(per_day[board_day(item)]) == 1) is not meeting:
                    recording.pop("meeting")
                    recording.pop("matched_at", None)
                    left = True
            if not recording.get("meeting") or recording["meeting"] not in meetings:
                alone = len(per_day[board_day(item)]) == 1
                meeting, why = recordings.match(recording, meetings, moved, alone=alone)
                if left:
                    recordings.rematch(recording, meeting, stamp)
                else:
                    recording["meeting"] = meeting
                    if meeting:
                        recording["matched_at"] = stamp
                if meeting:
                    counts["matched"] += 1
                else:
                    if recording.get("makes_meeting") and why == "no meeting listed":
                        why = "no meeting listed yet; the daily run lists it from this recording"
                    counts["unmatched"].append(f"{recording['board']} {recording['date']} ({recording['id']}): {why}")
    return counts


def refit(store: dict, meetings: dict, moved: dict | None, stamp: str) -> list[str]:
    """Match again each stored recording that no longer fits its meeting (recordings.fits()), however old:
    find() does it for those its sources list now, but one matched before it did (a live stream matched under
    the last meeting's title, renamed once it ran) and since older than the run reads would stay on another
    day's meeting, its transcript read as that meeting's. One matched again gets a new matched_at, so a
    meeting already transcribed from another keeps that one (recordings.chosen()), and its transcript is a
    new document of its new meeting (recordings.rematch()). It's matched against its day's meetings only
    (one that keeps its match through a dropped alias is looked at every run), and as its source's one
    recording of the board that day where the store has no other (its parts counted as one). Returns the
    ids moved."""
    moved = moved or {}
    by_date, per_day = {}, {}
    for m in meetings.values():
        by_date.setdefault(m["date"], {})[m["id"]] = m
    key = lambda r: (r.get("source"), " ".join((r.get("board") or "").lower().split()), r.get("date"))
    for r in store.values():
        per_day.setdefault(key(r), set()).add("parts" if r.get("part") else r.get("id"))
    out = []
    for recording in store.values():
        meeting = meetings.get(moved.get(recording.get("meeting"), recording.get("meeting")))
        if not meeting or recordings.fits(recording, meeting):
            continue
        day = {**by_date.get(recording["date"], {}), meeting["id"]: meeting}
        alone = len(per_day[key(recording)]) == 1
        again = recordings.rematched(recording, meeting, day, moved, alone=alone)
        if again is meeting:
            continue
        recordings.rematch(recording, again["id"] if again else None, stamp)
        out.append(recording["id"])
    return out


def reads_links(config: dict) -> bool:
    """Whether a source of the town's recordings takes the recordings its meeting listings link."""
    return any(getattr(recordings.platform(source["platform"]), "from_meetings", lambda source: False)(source)
               for source in config["recordings"]["sources"])


def fresh_links(config: dict, client, meetings: dict, moved: dict, today: date) -> tuple[int, list[str]]:
    """Give each meeting without a recording linked (a video or a Zoom share) the one its listing links now
    (fetch_meetings.video_links()), in memory. Returns how many were given one, and the errors. No request
    where every meeting of those days links one. A listing put together under another's record (moved) is left: a meeting has its own
    record's video (listings.combine()), so the daily run's link wouldn't reach it either."""
    since = (today - timedelta(days=VIDEO_DAYS)).isoformat()
    if not any(since <= m["date"] <= today.isoformat() and not linked_recording(m) and m.get("status") != "cancelled"
               for m in meetings.values()):
        return 0, []
    links, errors = video_links(config, client, today)
    given = 0
    for listing, fields in links.items():
        meeting = meetings.get(listing)
        if meeting is not None and listing not in (moved or {}) and not linked_recording(meeting):
            meeting.update(fields)
            given += 1
    return given, errors


def board_day(item: dict) -> tuple[str, str]:
    return " ".join(item["board"].lower().split()), item["date"]


def listed_board(item: dict, meetings: dict, moved: dict, town: str = "") -> str | None:
    """The board of a recording from a source whose boards are LISTED: its listing's, where the platform
    posts it with its meeting; else the one listed that day that its title names (town: the town's name)."""
    listing = item.get("listing")
    if listing and (moved or {}).get(listing, listing) in meetings:
        return meetings[(moved or {}).get(listing, listing)]["body"]
    return recordings.board_from_listings(item.get("title", ""), item["date"], meetings, town)


def to_transcribe(store: dict, meetings: dict, since: str, main=lambda meeting: False) -> list[dict]:
    """The recordings to transcribe: those each meeting's transcript is made from (recordings.chosen())
    not yet transcribed, for meetings on or after since whose minutes haven't come. The main boards'
    meetings (main(meeting), coverage.is_main()) first, so a run's hours go to them before a source that
    reads every board's (recordings.LISTED) fills them; newest meeting first."""
    out = []
    for meeting_id, group in recordings.by_meeting(store, meetings).items():
        meeting = meetings[meeting_id]
        if meeting["date"] < since or meeting.get("minutes"):
            continue
        out += [r for r in recordings.chosen(group) if needs_transcript(r)]
    return sorted(out, key=lambda r: (main(meetings[r["meeting"]]), meetings[r["meeting"]]["date"],
                                      -(r.get("part") or 0), r["id"]), reverse=True)


def next_recordings(store: dict, meetings: dict, recording: dict) -> list[dict]:
    """The recordings a meeting's transcript is made from now that one of them is out of tries
    (recordings.chosen()), those not yet transcribed."""
    group = recordings.by_meeting(store, meetings).get(recording.get("meeting"), [])
    return [r for r in recordings.chosen(group) if needs_transcript(r)]


def needs_transcript(recording: dict) -> bool:
    """Not yet transcribed, or sent back to be transcribed again (--redo) with tries left."""
    return not recording.get("transcript") or (bool(recording.get("redo")) and recordings.usable(recording))


def likely_seconds(recording: dict, audio: bool = False, prompted: bool = False) -> float:
    """How long the recording is likely to take to read and transcribe: by Whisper here, slower where it's given
    the meeting's agenda as hotwords (prompted: transcribe.PROMPTED_SPEED), or by Gemini (a fraction of that,
    YOUTUBE_SPEED). One whose transcript is read (Zoom's) is a few requests, unless audio: its audio
    transcribed, where it has no transcript to read (transcribe_one() decides, once it's looked)."""
    fixed = getattr(recordings.platform(recording["platform"]), "LIKELY_SECONDS", None)
    if fixed is not None and not audio:
        # A platform whose transcript is read, not made (Zoom's captions): a few requests.
        return fixed
    length = max((recording.get("seconds") or UNKNOWN_SECONDS) - (recording.get("video_start") or 0), 0)
    if recording.get("platform") in recordings.BACKUP:
        return length / YOUTUBE_SPEED
    return length / (transcribe.PROMPTED_SPEED if prompted else transcribe.SPEED) + length * DOWNLOAD_SHARE


def given_agenda(recording: dict, agenda: str, hours: float | None, audio: bool = False) -> str:
    """The meeting's agendas' text to give the recording's transcriber, or none: none that gives a street or a name
    (vocabulary.terms()), which would leave Whisper one read of each chunk, not two; and none for a recording
    Whisper would take longer than a whole run's hours to read twice (likely_seconds()'s prompted), which is read
    once, as it was before agendas were given, rather than wait for a run long enough."""
    if not agenda or not vocabulary.terms(agenda):
        return ""
    if hours is not None and likely_seconds(recording, audio=audio, prompted=True) > hours * 3600:
        return ""
    return agenda


class WouldNotFit(Exception):
    """A recording whose transcript turned out to be made from its audio, longer than the run has left."""


class NeverFits(FetchError):
    """A recording whose transcript is to be made from its audio, longer than a whole run's hours: a failed
    try, so once it's out of tries its meeting's next recording is transcribed (YouTube's, read faster)."""


def listed_start(config: dict, meeting: dict | None) -> datetime | None:
    """When the meeting's listing says it starts, in the town's time zone; None without a start time."""
    if not meeting or not meeting.get("date") or not meeting.get("start_time"):
        return None
    try:
        return datetime.fromisoformat(f"{meeting['date']}T{meeting['start_time']}").replace(
            tzinfo=ZoneInfo(config["site"]["timezone"]))
    except (ValueError, KeyError):
        return None


def transcribe_one(config: dict, client, recording: dict, storage, model, user_agent: str, stamp: str,
                   transcriber=transcribe.run, left: float | None = None, budget: float | None = None,
                   meter=None, agenda: str = "", starts: datetime | None = None) -> bool:
    """Read and transcribe one recording, keep its audio and transcript, and record the transcript. False,
    and nothing done, when its platform has no audio for it yet (still being processed). model is Whisper's,
    or a function that loads it, called only for a recording Whisper transcribes. A platform that reads its
    recordings' transcripts can give the audio instead, where it has no transcript to read
    (recordings.AudioOnly: a Zoom share with neither captions nor Zoom's transcript): it's transcribed as
    other platforms' are, and its audio isn't kept where the platform says so ("keep": False). WouldNotFit,
    and nothing done, where that would take longer than left seconds; NeverFits, a failed try, where longer
    than the run's whole budget of seconds. meter: the run's youtube.Meter, given to a platform whose requests
    are paid for (METERED). agenda: the text of the meeting's agendas (vocabulary.agenda_text()), given to a
    platform whose transcriber spells their names (AGENDA), and to Whisper as its hotwords (transcriber's
    agenda)."""
    source = config["recordings"]["sources"][recording["source"]]
    module = recordings.platform(source["platform"])
    name = recording["id"]
    media = None
    if hasattr(module, "transcript"):
        # A platform that makes its own (YouTube's, by Gemini), or reads it (Zoom's captions).
        try:
            metered = {"meter": meter} if meter is not None and getattr(module, "METERED", False) else {}
            given = {"agenda": agenda} if agenda and getattr(module, "AGENDA", False) else {}
            if starts is not None and getattr(module, "LISTED_START", False):
                # A stream's recording begins before the meeting does: what comes before isn't asked for.
                given["starts"] = starts
            made = module.transcript(client, source, recording, storage, today=date.fromisoformat(stamp[:10]),
                                     **metered, **given)
        except FetchError:
            recording.pop("audio_only", None)
            raise
        except recordings.AudioOnly as audio:
            # Looked for first, each try: a text track that comes later is read, not the audio.
            made, media = None, audio.media
            recording["audio_only"] = True
            if audio.seconds:
                recording["seconds"] = audio.seconds
            agenda = given_agenda(recording, agenda, None if budget is None else budget / 3600, audio=True)
            if budget is not None and likely_seconds(recording, audio=True, prompted=bool(agenda)) > budget:
                raise NeverFits(f"its audio would take longer to transcribe than a run's {budget / 3600:g} hours") from None
            if left is not None and likely_seconds(recording, audio=True, prompted=bool(agenda)) > left:
                raise WouldNotFit(recording["id"]) from None
    if hasattr(module, "transcript") and media is None:
        if not made:
            return False
        words = made[0].encode("utf-8")
        storage.put(recordings.TRANSCRIPT_FOLDER, f"{name}.txt", words)
        recording["transcript"] = {
            "file": f"{name}.txt", "sha256": hashlib.sha256(words).hexdigest(), "bytes": len(words),
            "words": transcribe.word_count(made[0]), "seconds": recording.get("seconds"), "transcribed_at": stamp,
            **made[1]}
        recording.pop("error", None)
        recording.pop("refused_at", None)
        recording.pop("not_ready_since", None)
        recording.pop("audio_only", None)
        recording.pop("redo", None)
        return True
    media = media or module.media(client, source, recording)
    if not media:
        return False
    model = model() if callable(model) else model
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        took = transcriber(model, media, folder, name, user_agent, **({"agenda": agenda} if agenda else {}))
        words = (folder / f"{name}.txt").read_bytes()
        audio = folder / f"{name}.ogg"
        if audio.exists() and media.get("keep", True):
            storage.put(recordings.AUDIO_FOLDER, audio.name, audio.read_bytes())
            recording["audio"] = {"file": audio.name, "bytes": audio.stat().st_size}
        storage.put(recordings.TRANSCRIPT_FOLDER, f"{name}.txt", words)
    recording["seconds"] = took["seconds"]
    recording["transcript"] = {
        "file": f"{name}.txt", "sha256": hashlib.sha256(words).hexdigest(), "bytes": len(words),
        "words": transcribe.word_count(words.decode("utf-8")), "seconds": took["seconds"], "model": transcribe.MODEL,
        "transcribed_at": stamp, "download_seconds": took["download_seconds"],
        "transcribe_seconds": took["transcribe_seconds"],
        # Given the agenda as hotwords: its chunks kept with them and without (transcribe.transcribe()).
        **({"hotword_chunks": took["hotword_chunks"]} if took.get("hotword_chunks") else {})}
    recording.pop("error", None)
    recording.pop("not_ready_since", None)
    recording.pop("redo", None)
    return True


# What --again and --redo clear from a recording: what its failed tries left.
FAILED = ("tries", "error", "refused_at", "not_ready_since")


def send_back(store: dict, again: list[str], redo: list[str], stamp: str) -> list[str]:
    """Clear the failed tries of the recordings named in `again` or `redo`, so the run tries them as if new, and
    mark those in `redo` to be transcribed again: each keeps its transcript until a new one is saved over it
    (needs_transcript(), transcribe_one()). Returns the ids the town has no recording for."""
    unknown = []
    for name in [*again, *redo]:
        if name not in store:
            unknown.append(name)
            continue
        for field in FAILED:
            store[name].pop(field, None)
        if name in redo and store[name].get("transcript"):
            store[name]["redo"] = stamp
    return unknown


def run(config: dict, client, data_dir: Path, now: datetime | None = None, hours: float | None = None,
        find_only: bool = False, load_model=transcribe.load_model, transcriber=transcribe.run,
        clock=time.monotonic, again: list[str] = (), redo: list[str] = ()) -> dict:
    now = now or datetime.now(ZoneInfo(config["site"]["timezone"]))
    stamp = now.isoformat(timespec="seconds")
    today = now.date().isoformat()
    settings = config["recordings"]
    since = earliest(settings, now.date())
    meetings, moved = listings.read(data_dir)
    linked, link_errors = fresh_links(config, client, meetings, moved, now.date()) if reads_links(config) else (0, [])
    store = recordings.load(data_dir)
    unknown = send_back(store, list(again), list(redo), stamp)
    counts = find(config, client, store, meetings, moved, since, today, stamp)
    counts["rematched"] = refit(store, meetings, moved, stamp)
    counts["errors"] = link_errors + counts["errors"]
    recordings.save(data_dir, store)

    boards = main_boards(config)
    todo = [] if find_only else to_transcribe(store, meetings, since, lambda m: coverage.is_main(m, boards))
    # Sent back by a person, but not to be transcribed (the module's docstring says why that can be).
    not_tried = [] if find_only else [n for n in [*again, *redo] if n not in unknown and n not in {r["id"] for r in todo}]
    started, done, waiting, not_ready, refused, errors = clock(), [], [], [], [], list(counts["errors"])
    storage, model = open_documents(config, data_dir), None
    # Gemini's requests, counted and logged (pipeline/youtube.py); the cost log is opened by the first.
    meter = youtube.Meter(config, data_dir, now)
    try:
        for recording in todo:
            meeting = meetings.get(moved.get(recording.get("meeting"), recording.get("meeting")))
            agenda = given_agenda(recording, vocabulary.agenda_text(data_dir, meeting), hours)
            if hours is not None and clock() - started + likely_seconds(recording, prompted=bool(agenda)) > hours * 3600:
                waiting.append(recording["id"])
                continue
            def whisper():
                """Whisper's model, loaded once, when the first recording that needs it comes."""
                nonlocal model
                model = model or load_model()
                return model

            try:
                if transcribe_one(config, client, recording, storage, whisper, config["site"]["user_agent"], stamp,
                                  transcriber, left=None if hours is None else hours * 3600 - (clock() - started),
                                  budget=None if hours is None else hours * 3600, meter=meter,
                                  agenda=agenda, starts=listed_start(config, meeting)):
                    done.append(recording["id"])
                elif recording.get("refused_at") == today:
                    refused.append(recording["id"])
                else:
                    not_ready.append(recording["id"])
                    if not recording.get("seconds"):
                        # Its platform has no audio for it yet (no length: a stream yet to run, or deleted before
                        # it did), not a transcriber unavailable for now: another recording of its meeting that
                        # its platform has is chosen before it (recordings.chosen()), until it has.
                        recording.setdefault("not_ready_since", stamp)
            except WouldNotFit:
                # Its audio to transcribe, longer than the run has left: the next run, counted at its length then.
                waiting.append(recording["id"])
            except (FetchError, transcribe.TranscribeError) as e:
                recording["tries"] = recording.get("tries", 0) + 1
                recording["error"] = str(e)
                errors.append(f"{recording['id']} ({recording['board']} {recording['date']}): {e}")
                if recording.get("refused_at") == today:
                    refused.append(recording["id"])
                if not recordings.usable(recording):
                    # Redone and out of tries: it keeps the transcript it had.
                    recording.pop("redo", None)
                    # Out of tries (a Zoom recording with no captions): the meeting's next recording, this run.
                    todo += [r for r in next_recordings(store, meetings, recording) if r not in todo]
            recordings.save(data_dir, store)
    finally:
        meter.close()

    status = {
        "updated_at": stamp,
        "since": since,
        # Meetings given the video their listing links now, before the daily run saves it (fresh_links()).
        "videos_linked": linked,
        "recordings_listed": counts["listed"],
        "recordings_new": counts["new"],
        "recordings_matched": counts["matched"],
        # Stored recordings matched again, older than the run reads, whose titles give another meeting (refit()).
        "rematched": counts["rematched"],
        # Recordings of a board's meeting that couldn't be matched to one: none listed that day, or more than one.
        "unmatched": counts["unmatched"],
        "transcribed": done,
        # The hours of meetings transcribed this run, by platform.
        "hours": hours_by_platform(store, done),
        "waiting": waiting,
        # Matched, but their platform has no audio for them yet (still processing the upload).
        "not_ready": not_ready,
        # YouTube videos public by the Data API that Gemini refused (HTTP 403) this run (youtube.transcript).
        "refused": refused,
        # Why Gemini was asked nothing more this run, if it wasn't: the network's requests for the day used up.
        "gemini_stopped": meter.stopped,
        "requests": getattr(client, "request_count", None),
        "errors": errors,
    }
    if again or redo:
        # Sent back by a person (--again, --redo), and those named that the town has no recording for.
        status["sent_back"] = [n for n in [*again, *redo] if n not in unknown and n not in not_tried]
        status["not_tried"] = not_tried
        status["unknown"] = unknown
    save_json(data_dir / "meetings" / recordings.STATUS_FILE, status)
    return status


def hours_by_platform(store: dict, done: list[str]) -> dict[str, float]:
    """The length of the recordings transcribed, in hours, by platform."""
    out = {}
    for name in done:
        recording = store[name]
        seconds = (recording.get("transcript") or {}).get("seconds") or recording.get("seconds") or 0
        out[recording["platform"]] = out.get(recording["platform"], 0) + seconds
    return {platform: round(seconds / 3600, 2) for platform, seconds in out.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN)
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    parser.add_argument("--hours", type=float, default=None,
                        help="the time the run may take; a recording that wouldn't fit waits for the next run")
    parser.add_argument("--find-only", action="store_true", help="find and match recordings, but transcribe none")
    parser.add_argument("--again", nargs="+", action="extend", default=[], metavar="ID",
                        help="recordings to try again as if new: their failed tries and error cleared")
    parser.add_argument("--redo", nargs="+", action="extend", default=[], metavar="ID",
                        help="recordings to transcribe again: their transcript cleared too")
    args = parser.parse_args()
    config = load_config(args.town)
    if not configured(config, "recordings"):
        return 0
    client = vendor_client(None, config["site"]["user_agent"], settings=config["recordings"], delay=2.0)
    status = run(config, client, args.data, hours=args.hours, find_only=args.find_only, again=args.again,
                 redo=args.redo)
    print(json.dumps(status, indent=2))
    for name, hours in status["hours"].items():
        print(f"Transcribed {hours:g} hours of meetings from {name}.")
    for line in status["unmatched"]:
        print(f"::notice::Recording not matched to a meeting: {line}")
    for error in status["errors"]:
        print(f"::warning::{error}")
    if status.get("unknown"):
        print(f"::error::No recording with these ids in {args.town}: {', '.join(status['unknown'])}")
    if status.get("not_tried"):
        print(f"::error::Sent back but not to be transcribed in {args.town} (its meeting's minutes came, it's older "
              f"than the run reads, another recording of its meeting is transcribed, or it isn't matched): "
              f"{', '.join(status['not_tried'])}")
    return 1 if status.get("unknown") or status.get("not_tried") else 0


if __name__ == "__main__":
    sys.exit(main())
