"""Each decision of a recording's summary at its moment in the recording.

A recording's transcript starts each paragraph with its time in the recording ("[1:12:30] ...",
pipeline/transcribe.py and pipeline/gemini.py). A recording's summary gives, beside each decision's quote, the
time of the paragraph where its vote is taken: the motion or the count (pipeline/summarize.py's "recording"
kind). checked() keeps that time only where the transcript has a paragraph at it, and the decision's quote, where
the transcript has it, starts or ends within about a minute of it: a time the transcript doesn't have, or one away
from the decision's own words, isn't kept, and the decision is shown without one.

A meeting recorded in parts (pipeline/recordings.py) has a transcript of each part, one after the other, each
after a line "Part 2: <its title>" (summarize.document()), and each part's times from its own start: a time is
kept with the part it was found in.

moment() is what a meeting page shows beside a decision: its time ("1:12:30", "0:07:15") and
a link to its recording at that time, on a platform whose links can start at a time (OFFSETS); none on another.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pipeline import factcheck

# A paragraph of a transcript, with its time, and the line before each part of a meeting recorded in parts.
LINE = re.compile(r"^\[(\d+):(\d{2}):(\d{2})\] ?(.*)$")
PART = re.compile(r"^Part (\d+): ")
# A time as the summary gives it: as the transcript writes it ("1:12:30", "0:05:10"), with or without its
# brackets, or without the hours ("12:30").
GIVEN = re.compile(r"^\[?(?:(\d+):)?(\d{1,2}):(\d{2})\]?$")
# How long after a decision's time its quote may start or end (when()) for the time to be kept: about a minute, as a
# reader following the link would hear it; and how long before it, for a motion that starts in the paragraph before.
NEAR, BEFORE = 60, 15
# How fast words are said, for how long a paragraph lasts where the next one's time doesn't say (when()): about 150
# words a minute.
CHARS_PER_SECOND = 15
# A change to what checked() keeps (these numbers included) raises factcheck.RECORDING_VERSION, so the recordings'
# summaries are checked again.


def seconds(time) -> int | None:
    """A time as the summary gives it, in seconds; None for anything else."""
    m = GIVEN.match(time.strip()) if isinstance(time, str) else None
    if not m:
        return None
    h, mnt, s = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    return h * 3600 + mnt * 60 + s if mnt < 60 and s < 60 else None


def paragraphs(transcript: str) -> tuple[str, list[tuple[int, int, int, int]]]:
    """A transcript's text without its times, as factcheck.Located reads it, and each of its paragraphs: its part
    (1 for a meeting in one), its time, and where its words start and end in that text."""
    text, found, part = [], [], 1
    at = 0
    for line in transcript.splitlines():
        head = PART.match(line)
        if head:
            part = int(head.group(1))
            continue
        m = LINE.match(line)
        if not m:
            continue
        words = unicodedata.normalize("NFKC", m.group(4))
        found.append((part, int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)), at, at + len(words)))
        text.append(words)
        at += len(words) + 1
    return "\n".join(text), found


def checked(record: dict, transcript: str) -> list | None:
    """For each decision of a recording's summary, [its time in seconds, its part] where the transcript has a
    paragraph at the time the summary gives it (decision_evidence's "time"), and the decision's quote starts (the
    motion) or ends (how it ended) from BEFORE seconds before that time to NEAR seconds after it (when()); None for
    each other one. None for a summary that gives no times (one made before they were asked for)."""
    evidence = record.get("decision_evidence") or []
    decisions = record.get("decisions") or []
    if not decisions or len(evidence) < len(decisions) or not any("time" in (e or {}) for e in evidence):
        return None
    text, found = paragraphs(transcript)
    located = factcheck.Located(text)
    starts = [start for _, _, start, _ in found]
    out = []
    for e in evidence[:len(decisions)]:
        at = seconds((e or {}).get("time"))
        quote = ((e or {}).get("quote") or "").strip()
        spans = located.find(quote) if at is not None and quote else []
        said = [when(found, starts, pos) for start, end in spans for pos in (start, end - 1)]
        parts = [part for part, time, _, _ in found if time == at]
        out.append(next(([at, part] for part in parts
                         if any(p == part and at - BEFORE <= t <= at + NEAR for p, t in said)), None))
    return out


def when(found: list[tuple[int, int, int, int]], starts: list[int], pos: int) -> tuple[int, float]:
    """The part a place in the transcript's text is in, and about when it was said: its paragraph's time, and as far
    on towards the next paragraph's as it is through its paragraph's words, at most as long as its words take to
    say at CHARS_PER_SECOND. A paragraph can run for minutes (one of a transcript made a part at a time ends
    where its part does: Gloucester's City Council of 2026-10-27 has one from 0:32:26 to 0:40:00), so its time
    alone says little of when a vote late in it was taken."""
    i = max(bisect.bisect_right(starts, pos) - 1, 0)
    part, time, start, end = found[i]
    following = found[i + 1][1] if i + 1 < len(found) and found[i + 1][0] == part else None
    length = max(end - start, 1)
    # Until the next paragraph, or as long as its words take to say where that's less: a pause or a recess
    # can come between them.
    lasts = length / CHARS_PER_SECOND
    if following is not None and following > time:
        lasts = min(lasts, following - time)
    return part, time + min(max(pos - start, 0), length) / length * lasts


def clock(at: int) -> str:
    """A time in a recording as a meeting page shows it, with its hours as the transcript writes them ("1:12:30",
    "0:07:15"): "at 7:15" would read as a time of day."""
    return f"{at // 3600}:{at // 60 % 60:02d}:{at % 60:02d}"


def youtube(url: str, at: int) -> str:
    """A YouTube video's address at a time (t=, in place of the one a listing's link starts at): its transcript's
    times are the video's own (pipeline/youtube.py)."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "t"] + [("t", f"{at}s")]
    return urlunsplit(parts._replace(query=urlencode(query)))


# Each platform whose recordings' addresses can start at a time (pipeline/recordings.py PLATFORMS), with how. The
# others' pages document no such address, and their decisions show their time without a link.
OFFSETS = {"youtube": youtube}


def moment(doc: dict | None, time) -> dict | None:
    """A decision's moment as its meeting page shows it, from its transcript's record (doc: the meeting's
    transcript_doc, pipeline/recordings.py) and its time as checked() kept it: its time ("at"), in a meeting recorded
    in parts the part's number as its recording's title gives it ("part", else None), and its recording's address at
    that time, or None on a platform with no such address ("url")."""
    if not doc or not isinstance(time, list) or len(time) != 2:
        return None
    at, part = time
    parts = doc.get("parts")
    if not isinstance(at, int) or not isinstance(part, int) or part < 1 or (parts and part > len(parts)):
        return None
    url = parts[part - 1].get("url") if parts else doc.get("source_url")
    offset = OFFSETS.get(doc.get("platform"))
    label = (parts[part - 1].get("part") or part) if parts else None
    return {"at": clock(at), "part": label, "url": offset(url, at) if offset and url else None}
