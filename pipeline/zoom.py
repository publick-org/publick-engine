"""Meetings' recordings shared from Zoom's cloud, read from their captions (pipeline/recordings.py).

Some towns record their boards' meetings in Zoom and post each recording's
share link on a page of their website: Rockport, Massachusetts' "Recorded
Zoom Meetings" (rockportma.gov/598), a line a meeting, newest first:

  October 20, 2026 - Select Board - https://rockportma-gov.zoom.us/rec/share/...

The line's date and words name the meeting; a line whose date doesn't read
(a typo such as "20206") isn't matched, and is reported (fetch_recordings).
A town that protects a link prints its passcode beside it ("Passcode:
sWKA!.H1", or the label pasted into the link's address and the passcode
after the link): it's kept with the recording. Zoom asks for it on its own
page, which isn't submitted from here: a share that asks for one is an
error naming it, so the run's log says which.

No video or audio is read. Where the host recorded the meeting's captions,
the recording's player shows them, and they're the transcript: the share's
page gives the recording's id; Zoom's share-info answer gives its player's
page (/rec/play/...), which gives the file's id; the file's play/info answer
gives its length and its caption track (ccUrl), a WebVTT file read as it's
shown. Its cues become the engine's transcript, a paragraph a line starting
with its time ("[0:01:05] ..."), a new one at a change of speaker (a WebVTT
voice), a pause, or once one runs long (pipeline/transcribe.py). The
addresses Zoom answers with are signed and expire within hours: they're read
in the same run, one recording at a time, and none is kept.

A recording with no caption track (its host didn't save captions) is a
failed try, "no caption track", tried again on the next run, up to
recordings.MAX_TRIES, since captions can be added after the recording is
posted; a broken link or a refused share is a failed try the same way.

  [[recordings.sources]]
  platform = "zoom"
  page = "https://www.rockportma.gov/598/Recorded-Zoom-Meetings"
  boards = "listed"     # or { "Select Board" = '\\bSelect Board\\b' }
"""

from __future__ import annotations

import hashlib
import html
import re
from urllib.parse import quote, urljoin, urlsplit

from pipeline import recordings, transcribe
from pipeline.http import FetchError

PLATFORM = "zoom"
# Reading a recording's captions is a few requests, not a transcription: counted against the run's hours as this.
LIKELY_SECONDS = 60
# A share or player link to a recording in Zoom's cloud (a town's own Zoom address, rockportma-gov.zoom.us, or
# Zoom's, us02web.zoom.us; zoomgov.com for a government account).
LINK = re.compile(r"""href\s*=\s*["'](https://(?:[\w-]+\.)?zoom(?:gov)?\.(?:us|com)/rec/(?:share|play)/[^"'\s<>]+)["']""",
                  re.I)
HOST = re.compile(r"(?:[\w-]+\.)?zoom(?:gov)?\.(?:us|com)", re.I)
ANCHOR = re.compile(r"<a\b[^>]*>.*?</a>", re.I | re.S)
# Where a line of the page ends: a paragraph, a list item, a table row, a heading, a line break.
BLOCK_END = re.compile(r"</(?:p|li|tr|h[1-6]|div|blockquote)>|<br\s*/?>", re.I)
PASSCODE = re.compile(r"\bpass(?:code|word)\s*:\s*(\S+)", re.I)
# A link's address can carry what was pasted after it: a no-break space, its "Passcode:" label.
PASTED = re.compile(r"(?:%C2%A0|%20| ).*$", re.I)
MEETING_ID = re.compile(r"""\bmeetingId\s*:\s*['"]([^'"]+)['"]""")
FILE_ID = re.compile(r"""\bfileId\s*:\s*['"]([^'"]*)['"]""")
NWS = "/nws/recording/1.0/play"


def check(source: dict, where: str) -> None:
    page = source.get("page") or ""
    if not re.match(r"https?://[^/\s]+/", page):
        raise SystemExit(f"{where} (zoom): needs page, the address of the town's page linking its Zoom recordings.")


def text_of(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).replace(" ", " ").split())


def tidy(title: str) -> str:
    """A line's words without the separators left where its link was."""
    return re.sub(r"^[\s\-–—:|,]+|[\s\-–—:|,]+$", "", title)


def recording_id(link: str) -> str:
    """The recording's id, from its link's path (the same link posted again is the same recording)."""
    return f"zoom-{hashlib.sha256(urlsplit(link).path.encode()).hexdigest()[:16]}"


def rows(page: str) -> list[dict]:
    """Each line of the page that links a Zoom recording: its words (the title), the link, and the
    passcode printed with it, if any. A line linking several (a meeting in parts) gives each, its own
    link's words added where they aren't an address ("Part 2")."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    out = []
    for block in BLOCK_END.split(page):
        anchors = [a for a in ANCHOR.findall(block) if LINK.search(a)]
        if not anchors:
            continue
        first = block.find(anchors[0])
        words = text_of(ANCHOR.sub(" ", block[:first]))
        after = text_of(ANCHOR.sub(" ", block[first:]))
        printed = PASSCODE.search(words + " " + after)
        words = tidy(PASSCODE.sub(" ", words))
        for anchor in anchors:
            raw = html.unescape(LINK.search(anchor).group(1))
            link = PASTED.sub("", raw)
            passcode = printed.group(1) if printed else None
            if not passcode and re.search(r"pass(?:code|word)", raw, re.I):
                # The label pasted into the address: the passcode is what follows the link.
                rest = text_of(ANCHOR.sub(" ", block[block.find(anchor) + len(anchor):])).split()
                passcode = rest[0] if rest else None
            own = text_of(anchor)
            title = words if len(anchors) == 1 or not own or "zoom.us" in own else f"{words} {own}"
            out.append({"title": title, "link": link, **({"passcode": passcode} if passcode else {})})
    return out


def parse(page: str, source: dict) -> list[dict]:
    """The page's recordings of the source's boards. A line naming a board but whose date doesn't read
    is given with no date, and undated, for the run to report."""
    out, seen = [], set()
    for row in rows(page):
        board = recordings.board_for_title(row["title"], source["boards"])
        if not board or row["link"] in seen:
            continue
        seen.add(row["link"])
        day = recordings.title_date(row["title"])
        out.append({"id": recording_id(row["link"]), "platform": PLATFORM, "board": board, "date": day,
                    "title": row["title"], "url": row["link"], "part": recordings.title_part(row["title"]),
                    **({"passcode": row["passcode"]} if row.get("passcode") else {}),
                    **({} if day else {"undated": True})})
    return out


def find(client, source: dict, since: str, timezone: str) -> list[dict]:
    found = parse(client.get(source["page"]).text, source)
    return [f for f in found if not f["date"] or f["date"] >= since]


def media(client, source: dict, recording: dict) -> dict | None:
    """Nothing for ffmpeg to read: a Zoom recording is read from its captions (transcript())."""
    return None


# ---- Its captions ---------------------------------------------------------------------------------------

def answer(response, what: str) -> dict:
    """The result of one of Zoom's JSON answers; FetchError, with Zoom's own words, where it refused."""
    try:
        data = response.json()
    except ValueError as e:
        raise FetchError(f"Zoom {what}: not JSON") from e
    if not data.get("status") or not isinstance(data.get("result"), dict):
        raise FetchError(f"Zoom {what}: refused ({data.get('errorCode')}: {data.get('errorMessage')})")
    return data["result"]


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
        redirect = share.get("redirectUrl") or ""
        if not redirect.startswith("/rec/play/") or share.get("canPlayFromShare") is False:
            printed = f"; the town prints the passcode {recording['passcode']!r}" if recording.get("passcode") else ""
            raise FetchError(f"Zoom: the share doesn't play without a passcode or a sign-in "
                             f"({share.get('componentName') or 'no player'}){printed}")
        page = client.get(urljoin(origin, redirect)).text
    found = FILE_ID.search(page)
    if not found or not found.group(1):
        raise FetchError("Zoom: the player's page names no recording file")
    info = answer(client.get(f"{origin}{NWS}/info/{quote(found.group(1), safe='')}?originDomain={host}"), "play/info")
    seconds = info.get("duration") if isinstance(info.get("duration"), int) else None
    cc = info.get("ccUrl") or ""
    if not cc.startswith("/"):
        raise FetchError("Zoom: no caption track")
    return client.get(urljoin(origin, cc)).text, seconds


CUE_TIME = re.compile(r"^\s*((?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d+)?)\s*-->\s*((?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d+)?)")
VOICE = re.compile(r"<v(?:\.[\w.-]+)?\s+([^>]+)>", re.I)


def clock(value: str) -> float:
    seconds = 0.0
    for part in value.replace(",", ".").split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def cues(vtt: str) -> list[tuple[float, float, str | None, str]]:
    """A WebVTT file's cues: start and end in seconds, the speaker where a voice tag names one, and the
    text without its markup."""
    out = []
    for block in re.split(r"\r?\n\s*\r?\n", vtt.replace("﻿", "")):
        lines = block.strip().splitlines()
        at = next((i for i, line in enumerate(lines) if CUE_TIME.match(line)), None)
        if at is None:
            continue  # the header, a NOTE, a STYLE or REGION block
        start, end = (clock(t) for t in CUE_TIME.match(lines[at]).groups())
        body = " ".join(lines[at + 1:])
        voice = VOICE.search(body)
        words = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", body)).split())
        if words:
            out.append((start, end, voice.group(1).strip() if voice else None, words))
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


def transcript(client, source: dict, recording: dict, storage=None, today=None) -> tuple[str, dict] | None:
    """The recording's transcript, from its captions, and how it was made. FetchError where it has none,
    or its link or share can't be read: a failed try (fetch_recordings)."""
    vtt, seconds = caption_track(client, recording)
    if seconds:
        recording["seconds"] = seconds
    text = transcript_text(vtt)
    if not text:
        raise FetchError("Zoom: the caption track is empty")
    return text, {"model": "Zoom captions"}
