"""Meetings' recordings shared from Zoom's cloud, read from their captions (pipeline/recordings.py).

Some towns record their boards' meetings in Zoom and post each recording's
share link on a page of their website: Rockport, Massachusetts' "Recorded
Zoom Meetings" (rockportma.gov/598), a line a meeting, newest first:

  October 20, 2026 - Select Board - https://rockportma-gov.zoom.us/rec/share/...

Each link's line is the text since the link before it; its date and words
name the meeting, matched by board and date as other platforms' are. A link
whose line has no date and no kind of body ("Part 2", or nothing) is a part
of the meeting before it on the same line. A date without its year is read
in the year that puts it nearest the run's day. A line naming a meeting whose
date doesn't read (a typo such as "20206") is reported while the lines around
it are of meetings the run reads (fetch_recordings), not every run after.

A town that protects a link prints its passcode with it ("Passcode:
sWKA!.H1", or the label pasted into the link's address and the passcode
after the link). Zoom asks for it on its own page, which isn't submitted from
here: such a share is an error saying the town's page prints a passcode for
it, so the run's log says which. The passcode itself isn't kept.

No video or audio is read. Where the host recorded the meeting's captions,
the recording's player shows them, and they're the transcript: the share's
page gives the recording's id; Zoom's share-info answer gives its player's
page (/rec/play/...), which gives the file's id; the file's play/info answer
gives its length and its caption track (ccUrl), a WebVTT file read as it's
shown. Its cues become the engine's transcript, a paragraph a line starting
with its time ("[0:01:05] ..."), a new one at a change of speaker (a WebVTT
voice, or a cue starting with a name and a colon, "Jane Doe: ..."), a pause,
or once one runs long (pipeline/transcribe.py). The addresses Zoom answers
with are signed and expire within hours: they're read in the same run, one
recording at a time, and none is kept.

A recording with no caption track (its host didn't save captions) waits,
without a failed try, CAPTION_WAIT_DAYS after its meeting, since captions
can be added after the recording is posted; after that it's a failed try,
"no caption track", stopped after recordings.MAX_TRIES. A broken link or a
refused share is a failed try the same way.

  [[recordings.sources]]
  platform = "zoom"
  page = "https://www.rockportma.gov/598/Recorded-Zoom-Meetings"   # or pages = [...]
  boards = "listed"     # or { "Select Board" = '\\bSelect Board\\b' }
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import date, timedelta
from urllib.parse import quote, urljoin, urlsplit

from pipeline import dates, recordings, transcribe
from pipeline.http import FetchError

PLATFORM = "zoom"
# Reading a recording's captions is a few requests, not a transcription: counted against the run's hours as this.
LIKELY_SECONDS = 60
# Days after its meeting a recording with no caption track waits for one, without a failed try.
CAPTION_WAIT_DAYS = 3
# fetch_recordings.find() gives find() the run's day, for dates written without their year.
READS_TODAY = True
# A share or player link to a recording in Zoom's cloud (a town's own Zoom address, rockportma-gov.zoom.us, or
# Zoom's, us02web.zoom.us; zoomgov.com for a government account).
LINK = re.compile(r"""href\s*=\s*["'](https?://(?:[\w-]+\.)?zoom(?:gov)?\.(?:us|com)/rec/(?:share|play)/[^"'\s<>]+)["']""",
                  re.I)
HOST = re.compile(r"(?:[\w-]+\.)?zoom(?:gov)?\.(?:us|com)", re.I)
ANCHOR = re.compile(r"<a\b[^>]*>.*?</a>", re.I | re.S)
# Where a line of the page ends: a paragraph, a list item, a table row, a heading, a line break.
BLOCK_END = re.compile(r"</(?:p|li|tr|h[1-6]|div|blockquote)>|<br\s*/?>", re.I)
PASSCODE = re.compile(r"\bpass(?:code|word)\s*:\s*(\S+)", re.I)
# A link's address can carry what was pasted after it: a no-break space, its "Passcode:" label.
PASTED = re.compile(r"(?:%C2%A0|%20|\u00a0).*$", re.I)
ADDRESS = re.compile(r"^(?:https?:|[\w-]+\.zoom)", re.I)
MEETING_ID = re.compile(r"""\bmeetingId\s*:\s*['"]([^'"]+)['"]""")
FILE_ID = re.compile(r"""\bfileId\s*:\s*['"]([^'"]*)['"]""")
NWS = "/nws/recording/1.0/play"


def pages(source: dict) -> list[str]:
    return [source["page"]] if source.get("page") else list(source.get("pages") or [])


def check(source: dict, where: str) -> None:
    found = pages(source)
    if not found or not all(isinstance(p, str) and re.match(r"https?://[^/\s]+", p) for p in found):
        raise SystemExit(f"{where} (zoom): needs page (or pages), the address of the town's page linking its Zoom "
                         "recordings.")


def text_of(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).replace("\u00a0", " ").split())


def tidy(title: str) -> str:
    """A line's words without the separators left where its link was."""
    return re.sub(r"^[\s\-–—:|,]+|[\s\-–—:|,]+$", "", title)


def recording_id(link: str) -> str:
    """The recording's id, from its link's path (the same link posted again is the same recording)."""
    return f"zoom-{hashlib.sha256(urlsplit(link).path.encode()).hexdigest()[:16]}"


def date_of(words: str, near: date | None) -> date | None:
    """The line's date: written with its year, or, in a line with no year at all, without it (in the year
    nearest near). A year mistyped ("20206") isn't read past."""
    return dates.find_date(words) or (dates.find_date(words, near=near) if near and not re.search(r"\d{4}", words)
                                      else None)


def names_a_meeting(words: str, near: date | None) -> bool:
    return bool(date_of(words, near)) or recordings.names_a_body(words)


def rows(page: str, near: date | None = None) -> list[dict]:
    """Each Zoom recording the page links: its line's words (the title), the link, and whether a passcode
    is printed with it. A link's line is the text since the link before it on the same line of the page; one
    whose text names no meeting (no date, no kind of body: "Part 2", or nothing) is a part of the meeting
    before it, its own words added."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    out = []
    for block in BLOCK_END.split(page):
        pieces = ANCHOR.split(block)
        anchors = ANCHOR.findall(block)
        meeting = None
        for i, anchor in enumerate(anchors):
            found = LINK.search(anchor)
            before = text_of(ANCHOR.sub(" ", pieces[i]))
            if not found:
                continue
            raw = html.unescape(found.group(1))
            link = "https://" + PASTED.sub("", raw).split("://", 1)[1]
            after = text_of(pieces[i + 1])
            # The link's own words count only where they say which part it is ("Part 2"), not "Watch".
            own = text_of(anchor)
            own = own if recordings.title_part(own) and not ADDRESS.match(own.replace(" ", "")) else ""
            printed = bool(PASSCODE.search(before + " " + after)) or (
                bool(re.search(r"pass(?:code|word)", raw, re.I)) and bool(after))
            words = tidy(PASSCODE.sub(" ", before))
            if meeting is not None and not names_a_meeting(words, near):
                title = tidy(f"{meeting} {words} {own}")
            else:
                meeting = words
                title = tidy(f"{words} {own}") if own and own.lower() not in words.lower() else words
            out.append({"title": title, "link": link, **({"passcode": True} if printed else {})})
    return out


def parse(page: str, source: dict, near: date | None = None) -> list[dict]:
    """The page's recordings of the source's boards, in the page's order. A line naming a board but whose
    date doesn't read is given with no date, and undated, for the run to report."""
    out, seen = [], set()
    for row in rows(page, near):
        board = recordings.board_for_title(row["title"], source["boards"])
        if board == recordings.LISTED and not recordings.names_a_body(row["title"]):
            board = None  # with every board listed, a line naming no body isn't a meeting's (a how-to video)
        name = recording_id(row["link"])
        if not board or name in seen:
            continue
        seen.add(name)
        day = date_of(row["title"], near)
        out.append({"id": name, "platform": PLATFORM, "board": board, "date": day.isoformat() if day else None,
                    "title": row["title"], "url": row["link"], "part": recordings.title_part(row["title"]),
                    **({"passcode_printed": True} if row.get("passcode") else {}),
                    **({} if day else {"undated": True})})
    return out


def find(client, source: dict, since: str, timezone: str, today: date | None = None) -> list[dict]:
    """The pages' recordings of meetings on or after since. A line whose date doesn't read is given only
    where the dated lines either side of it on the page are of meetings on or after since: on a page listed
    newest first, it's reported while it's among the meetings the run reads, not on every run after."""
    today = today or date.today()
    out = []
    for page in pages(source):
        found = parse(client.get(page).text, source, near=today)
        dated = [f["date"] for f in found]
        for i, item in enumerate(found):
            if item["date"]:
                if item["date"] >= since:
                    out.append(item)
                continue
            above = next((d for d in reversed(dated[:i]) if d), None)
            below = next((d for d in dated[i + 1:] if d), None)
            if above and above >= since and (below is None or below >= since):
                out.append(item)
    return out


def media(client, source: dict, recording: dict) -> dict | None:
    """Nothing for ffmpeg to read: a Zoom recording is read from its captions (transcript())."""
    return None


# ---- Its captions ---------------------------------------------------------------------------------------

class NoCaptions(FetchError):
    """The recording's player has no caption track."""


def answer(response, what: str) -> dict:
    """The result of one of Zoom's JSON answers; FetchError, with Zoom's own words, where it refused."""
    try:
        data = response.json()
    except ValueError as e:
        raise FetchError(f"Zoom {what}: not JSON") from e
    if not isinstance(data, dict):
        raise FetchError(f"Zoom {what}: not a JSON object")
    if not data.get("status") or not isinstance(data.get("result"), dict):
        raise FetchError(f"Zoom {what}: refused ({data.get('errorCode')}: {data.get('errorMessage')})")
    return data["result"]


def same_host(origin: str, value: str, path: str) -> str | None:
    """value (an address Zoom answered with, its own or relative) on a Zoom host, under path; else None."""
    url = urljoin(origin + "/", value or "")
    parts = urlsplit(url)
    if not value or parts.scheme != "https" or not HOST.fullmatch(parts.hostname or "") or not parts.path.startswith(path):
        return None
    return url


def caption_track(client, recording: dict) -> tuple[str, int | None]:
    """The recording's caption track (WebVTT) and its length in seconds, by the steps its player takes."""
    link = recording["url"]
    host = urlsplit(link).hostname or ""
    if not HOST.fullmatch(host):
        raise FetchError(f"Zoom: {host} isn't a Zoom address")
    origin = f"https://{host}"
    page = client.get(link).text
    if "/rec/share/" in urlsplit(link).path:
        found = MEETING_ID.search(page)
        if not found:
            raise FetchError("Zoom: the share's page names no recording (the link is broken or the recording removed)")
        share = answer(client.get(f"{origin}{NWS}/share-info/{quote(found.group(1), safe='')}?originDomain={host}"),
                       "share-info")
        player = same_host(origin, share.get("redirectUrl"), "/rec/play/")
        if not player or share.get("canPlayFromShare") is False:
            printed = "; the town's page prints a passcode for it" if recording.get("passcode_printed") else ""
            raise FetchError(f"Zoom: the share doesn't play without a passcode or a sign-in "
                             f"({share.get('componentName') or 'no player'}){printed}")
        page = client.get(player).text
    found = FILE_ID.search(page)
    if not found or not found.group(1):
        raise FetchError("Zoom: the player's page names no recording file")
    info = answer(client.get(f"{origin}{NWS}/info/{quote(found.group(1), safe='')}?originDomain={host}"), "play/info")
    seconds = info.get("duration") if isinstance(info.get("duration"), int) else None
    cc = same_host(origin, info.get("ccUrl"), "/rec/play/")
    if not cc:
        raise NoCaptions("Zoom: no caption track")
    # WebVTT is UTF-8, whatever charset the answer gives or leaves out.
    return client.get(cc).content.decode("utf-8", "replace"), seconds


CUE_TIME = re.compile(r"^\s*((?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d+)?)\s*-->\s*((?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d+)?)")
VOICE = re.compile(r"<v(?:\.[\w.-]+)?\s+([^>]+)>", re.I)
# A cue that starts with its speaker's name, as Zoom writes a transcript's ("Jane Doe: ..."): one to four
# capitalized words, so a sentence with a colon ("Roll call vote: Laura?") isn't one.
NAMED = re.compile(r"^((?:[A-Z][\w.'’-]*)(?: [A-Z][\w.'’-]*){0,3}):\s+(\S.*)$")


def clock(value: str) -> float:
    seconds = 0.0
    for part in value.replace(",", ".").split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def cues(vtt: str) -> list[tuple[float, float, str | None, str]]:
    """A WebVTT file's cues: start and end in seconds, the speaker where a voice tag or a leading name
    gives one, and the text without its markup."""
    out = []
    for block in re.split(r"\r?\n\s*\r?\n", vtt.replace("﻿", "")):
        lines = block.strip().splitlines()
        at = next((i for i, line in enumerate(lines) if CUE_TIME.match(line)), None)
        if at is None:
            continue  # the header, a NOTE, a STYLE or REGION block
        start, end = (clock(t) for t in CUE_TIME.match(lines[at]).groups())
        body = " ".join(lines[at + 1:])
        voice = VOICE.search(body)
        words = " ".join(html.unescape(re.sub(r"<[^>]*>", "", body)).split())
        speaker = voice.group(1).strip() if voice else None
        named = NAMED.match(words)
        if named and not speaker:
            speaker, words = named.group(1), named.group(2)
        if words:
            out.append((start, end, speaker, words))
    return out


def transcript_text(vtt: str, pause: float = transcribe.PAUSE_SECONDS,
                    longest: float = transcribe.PARAGRAPH_SECONDS) -> str:
    """The captions as the engine's transcript: a paragraph a line, with its time in the recording
    ("[0:01:05] ..."), a new one where the speaker changes, at a pause, or once one runs longest seconds;
    a named speaker starts the paragraph ("Jane Doe: ...")."""
    lines, start, end, speaker, words = [], 0.0, 0.0, None, []

    def close():
        if words:
            lines.append(f"[{transcribe.stamp(start)}] " + (f"{speaker}: " if speaker else "") + " ".join(words) + "\n")

    for c_start, c_end, c_speaker, text in cues(vtt):
        if words and (c_speaker != speaker or c_start - end >= pause or c_end - start > longest):
            close()
            words = []
        if not words:
            start, speaker = c_start, c_speaker
        words.append(text)
        end = c_end
    close()
    return "".join(lines)


def transcript(client, source: dict, recording: dict, storage=None, today: date | None = None) -> tuple[str, dict] | None:
    """The recording's transcript, from its captions, and how it was made; None while it has no caption
    track, up to CAPTION_WAIT_DAYS after its meeting. FetchError where it has none after that, or its link
    or share can't be read: a failed try (fetch_recordings)."""
    try:
        vtt, seconds = caption_track(client, recording)
    except NoCaptions:
        today = today or date.today()
        meeting = recording.get("date")
        if meeting and today - date.fromisoformat(meeting) <= timedelta(days=CAPTION_WAIT_DAYS):
            return None
        raise
    if seconds:
        recording["seconds"] = seconds
    text = transcript_text(vtt)
    if not text:
        raise FetchError("Zoom: the caption track is empty")
    return text, {"model": "Zoom captions"}
