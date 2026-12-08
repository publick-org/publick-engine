"""Meetings' recordings shared from Zoom's cloud, read from their captions (pipeline/recordings.py).

Some towns record their boards' meetings in Zoom and post each recording's
share link on a page of their website: Rockport, Massachusetts' "Recorded
Zoom Meetings" (rockportma.gov/598), a line a meeting, newest first:

  October 20, 2026 - Select Board - https://rockportma-gov.zoom.us/rec/share/...

Each link's line is the text since the link before it; its date and words
name the meeting, matched by board and date as other platforms' are. A link
whose line has no date and no kind of body ("Part 2", or nothing) is a part
of the meeting before it on the same line. In a table, a link's line is often
its cell's alone ("Minutes<br>Recording"), and the meeting's date and board
are in the row's other cells: Hamden's Board of Education's page,

  11/30/26 | Personnel Committee Meeting | Agenda | Minutes<br>Recording |

so a link whose line names no meeting, the first on its line, is read with
the words of its row. With boards = "listed", a dated line is read whether or
not it names a kind of body ("DPW Commissioners Meeting"), and kept where it
names a board the town lists that day. A date without its year is read
in the year that puts it nearest the run's day. A line naming a meeting whose
date doesn't read (a typo such as "20206") is reported while the lines around
it are of meetings the run reads (fetch_recordings), not every run after.

A town that protects a link prints its passcode with it ("Passcode:
sWKA!.H1", or the label pasted into the link's address and the passcode
after the link). Zoom asks for it on its own page, which isn't submitted from
here: such a share is an error saying the town's page prints a passcode for
it, so the run's log says which. The passcode itself isn't kept.

A CivicPlus site's Agenda Center can link each meeting's recording in its
row's media cell (Bangor's, Winooski's, South Burlington's): the row's date,
its category (the board) and its agenda's title name the meeting, read as the
engine reads the Agenda Center's agendas (pipeline/agendacenter.py), with one
request a run, the search for every board's meetings since the run's first
day. The recording is posted with the Agenda Center's listing of its meeting
(agendacenter-<number>), so where the town's meetings are read from the
Agenda Center too it's matched to that listing.

No video or audio is read. Where the host recorded the meeting's captions,
the recording's player shows them, and they're the transcript: the share's
page gives the recording's id; Zoom's share-info answer gives its player's
page (/rec/play/...), which gives the file's id; the file's play/info answer
gives its length and its caption track (ccUrl), a WebVTT file read as it's
shown. Zoom's newer player (its page, a share's or a player's, names no
recording but the addresses of its answers, /nws/recording/2.0/...) is read
the same way: the recording's answer (playInfoApi) says whether it plays and
gives its length, or the page shown instead ("You don't have permission to
view this video", a passcode's), which is the error; the answer of its
features (featureConfigApi) names its caption track (closedCaptionApi). Its
cues become the engine's transcript, a paragraph a line starting
with its time ("[0:01:05] ..."), a new one at a change of speaker (a WebVTT
voice, or a cue starting with a name and a colon, "Jane Doe: ..."), a pause,
or once one runs long (pipeline/transcribe.py). The addresses Zoom answers
with are signed and expire within hours: they're read in the same run, one
recording at a time, and none is kept.

A recording with no caption track (its host didn't save captions) waits,
without a failed try, on its meeting's day (CAPTION_WAIT_DAYS, a day): Zoom
makes the recording that evening, and its captions come with it or not at
all. From the next day it's a failed try, "no caption track", each run, and
once it's had recordings.MAX_TRIES the run transcribes the meeting's next
recording (another platform's, YouTube's) in the same run
(fetch_recordings.run()). A broken link or a refused share is a failed try
the same way. Zoom's answers give no sign that captions won't come: their
hasTranscript and showCcDropDown are false whether or not a track is there.

  [[recordings.sources]]
  platform = "zoom"
  page = "https://www.rockportma.gov/598/Recorded-Zoom-Meetings"   # or pages = [...]
  boards = "listed"     # or { "Select Board" = '\\bSelect Board\\b' }

  [[recordings.sources]]
  platform = "zoom"
  agenda_center = "https://www.bangormaine.gov"   # the CivicPlus site, instead of page
  boards = "listed"
  aliases = { "BOH" = "Board of Health" }          # optional: a category's board, as [meetings.aliases]

Shapes of page known and not read: an Apptegy site's (its pages' content is
in JSON embedded in the page, and its Zoom shares ask for a sign-in), and
BoardBook's (pipeline/boardbook.py), whose meetings' recordings are deleted.
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import date, timedelta
from urllib.parse import quote, urljoin, urlsplit

from pipeline import agendacenter, dates, recordings, transcribe
from pipeline.http import FetchError

PLATFORM = "zoom"
# Reading a recording's captions is a few requests, not a transcription: counted against the run's hours as this.
LIKELY_SECONDS = 60
# Its transcript is read, from the captions, not made: of a meeting's recordings, it's the one transcribed
# (recordings.chosen()).
READS_TRANSCRIPT = True
# Days after its meeting a recording with no caption track waits for one, without a failed try: a day, its
# meeting's own.
CAPTION_WAIT_DAYS = 1
# fetch_recordings.find() gives find() the run's day, for dates written without their year.
READS_TODAY = True
# A share or player link to a recording in Zoom's cloud (a town's own Zoom address, rockportma-gov.zoom.us, or
# Zoom's, us02web.zoom.us; zoomgov.com for a government account).
RECORDING = r"""https?://(?:[\w-]+\.)?zoom(?:gov)?\.(?:us|com)/rec/(?:share|play)/[^"'\s<>]+"""
LINK = re.compile(rf"""href\s*=\s*["']({RECORDING})["']""", re.I)
HOST = re.compile(r"(?:[\w-]+\.)?zoom(?:gov)?\.(?:us|com)", re.I)
ANCHOR = re.compile(r"<a\b[^>]*>.*?</a>", re.I | re.S)
# Where a line of the page ends: a paragraph, a list item, a table row, a heading, a line break.
BLOCK_END = re.compile(r"</(?:p|li|tr|h[1-6]|div|blockquote)>|<br\s*/?>", re.I)
# A table's row, to its end or, where the page leaves that out, to the next row or the table's end.
TABLE_ROW = re.compile(r"(<tr\b.*?(?:</tr>|(?=<tr\b|</table>)))", re.I | re.S)
CELL_START = re.compile(r"<t[dh]\b", re.I)
CELL_END = re.compile(r"</t[dh]>|(?=<t[dh]\b)", re.I)
PASSCODE = re.compile(r"\bpass(?:code|word)\s*:\s*(\S+)", re.I)
# A link's address can carry what was pasted after it: a no-break space, its "Passcode:" label.
PASTED = re.compile(r"(?:%C2%A0|%20|\u00a0).*$", re.I)
ADDRESS = re.compile(r"^(?:https?:|[\w-]+\.zoom)", re.I)
MEETING_ID = re.compile(r"""\bmeetingId\s*:\s*['"]([^'"]+)['"]""")
FILE_ID = re.compile(r"""\bfileId\s*:\s*['"]([^'"]*)['"]""")
NWS = "/nws/recording/1.0/play"
# Zoom's newer player, whose page names no recording but the addresses of its answers.
UNIFIED = "/nws/recording/2.0/"
PLAY_INFO_API = re.compile(r"""\bplayInfoApi\s*:\s*["']([^"']+)["']""")
API_DOMAIN = re.compile(r"""\bapiDomain\s*:\s*["']([^"']+)["']""")
FEATURE_CONFIG_API = re.compile(r"""\bfeatureConfigApi\s*:\s*["']([^"']+)["']""")


def pages(source: dict) -> list[str]:
    return [source["page"]] if source.get("page") else list(source.get("pages") or [])


def agenda_center(source: dict) -> str | None:
    """The CivicPlus site whose Agenda Center the source reads ("https://www.bangormaine.gov"), or None."""
    base = source.get("agenda_center")
    return re.sub(r"/AgendaCenter/?$", "", base.rstrip("/"), flags=re.I) if isinstance(base, str) and base else None


def check(source: dict, where: str) -> None:
    found = pages(source)
    if "agenda_center" in source:
        if found or not re.match(r"https?://[^/\s]+$", agenda_center(source) or ""):
            raise SystemExit(f"{where} (zoom): agenda_center is the address of the CivicPlus site whose Agenda Center "
                             "links the recordings (\"https://www.example.gov\"), without page or pages.")
        return
    if not found or not all(isinstance(p, str) and re.match(r"https?://[^/\s]+", p) for p in found):
        raise SystemExit(f"{where} (zoom): needs page (or pages), the address of the town's page linking its Zoom "
                         "recordings, or agenda_center, the CivicPlus site whose Agenda Center links them.")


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


def link_of(raw: str) -> str:
    """A recording's link as the page gives it, without what was pasted into it, over https."""
    return "https://" + PASTED.sub("", html.unescape(raw)).split("://", 1)[1]


def lines(page: str):
    """The page's lines, each with the words of the table row it's in (None outside a table): a link in a
    table's cell is in a line of its own ("Minutes<br>Recording"), while its meeting's date and board are
    in the row's other cells."""
    for i, piece in enumerate(TABLE_ROW.split(page)):
        # A table that lays out a page, its lines in one cell, has no row of a meeting's; a row's cells of
        # links alone count, though their words aren't the meeting's.
        several = i % 2 and len(CELL_START.findall(piece)) > 1
        words = [text_of(c) for c in CELL_END.split(ANCHOR.sub(" ", piece))] if several else []
        row = " | ".join(w for w in words if w) or None
        for block in BLOCK_END.split(piece):
            yield block, row


def rows(page: str, near: date | None = None) -> list[dict]:
    """Each Zoom recording the page links: its line's words (the title), the link, and whether a passcode
    is printed with it. A link's line is the text since the link before it on the same line of the page; one
    whose text names no meeting (no date, no kind of body: "Part 2", or nothing) is a part of the meeting
    before it, its own words added. The first such link of a line in a table's row has the row's words
    instead, where they name a meeting: Hamden's "11/30/26 | Personnel Committee Meeting | Agenda |
    Minutes<br>Recording"."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    out = []
    for block, row in lines(page):
        pieces = ANCHOR.split(block)
        anchors = ANCHOR.findall(block)
        meeting = None
        for i, anchor in enumerate(anchors):
            found = LINK.search(anchor)
            before = text_of(ANCHOR.sub(" ", pieces[i]))
            if not found:
                continue
            raw = html.unescape(found.group(1))
            link = link_of(found.group(1))
            after = text_of(pieces[i + 1])
            # The link's own words count only where they say which part it is ("Part 2"), not "Watch".
            own = text_of(anchor)
            own = own if recordings.title_part(own) and not ADDRESS.match(own.replace(" ", "")) else ""
            printed = bool(PASSCODE.search(before + " " + after)) or (
                bool(re.search(r"pass(?:code|word)", raw, re.I)) and bool(after))
            words = tidy(PASSCODE.sub(" ", before))
            if meeting is None and row and not names_a_meeting(words, near) and names_a_meeting(row, near):
                words = tidy(PASSCODE.sub(" ", f"{row} {words}"))
            if meeting is not None and not names_a_meeting(words, near):
                title = tidy(f"{meeting} {words} {own}")
            else:
                meeting = words
                title = tidy(f"{words} {own}") if own and own.lower() not in words.lower() else words
            out.append({"title": title, "link": link, **({"passcode": True} if printed else {})})
    return out


def parse(page: str, source: dict, near: date | None = None) -> list[dict]:
    """The page's recordings of the source's boards, in the page's order. A line naming a board but whose
    date doesn't read is given with no date, and undated, for the run to report. With every board listed,
    a dated line is given whether or not it names a kind of body ("DPW Commissioners Meeting", "Affordable
    Housing Trust"): the run keeps it only where it names a board the town lists that day
    (recordings.board_from_listings()), so a line naming none (a how-to video) isn't kept, nor reported;
    an undated one is given only where it names a kind of body."""
    out, seen = [], set()
    for row in rows(page, near):
        board = recordings.board_for_title(row["title"], source["boards"])
        day = date_of(row["title"], near)
        if board == recordings.LISTED and not day and not recordings.names_a_body(row["title"]):
            board = None
        name = recording_id(row["link"])
        if not board or name in seen:
            continue
        seen.add(name)
        out.append({"id": name, "platform": PLATFORM, "board": board, "date": day.isoformat() if day else None,
                    "title": row["title"], "url": row["link"], "part": recordings.title_part(row["title"]),
                    **({"passcode_printed": True} if row.get("passcode") else {}),
                    **({} if day else {"undated": True})})
    return out


def agenda_center_title(row: dict, aliases: dict | None = None) -> str:
    """An Agenda Center row's title, with its category's board before it where the title doesn't name it
    ("City Council - Finance Committee Agenda"), so the title names the meeting as the town lists it. aliases:
    the source's names for categories, as [meetings.aliases] gives the Agenda Center's (agendacenter.board_of())."""
    board = agendacenter.board_of(row, aliases or {})
    return row["title"] if set(recordings.words(board)) <= set(recordings.words(row["title"])) else f"{board} - {row['title']}"


def parse_agenda_center(page: str, source: dict, base_url: str) -> list[dict]:
    """The Zoom recordings an Agenda Center page's rows link in their media cells, each of the row's meeting:
    its date the row's, its board the category's (and the title's, agenda_center_title()). Each is posted
    with the Agenda Center's listing of its meeting ("listing", agendacenter-<number>), which a town whose
    meetings are read from the Agenda Center ([meetings.agenda_center]) lists, so it's matched to that one.
    Several in one row are the meeting's parts, in the row's order."""
    out, seen = [], set()
    for row in agendacenter.parse_listing(page, base_url):
        title = agenda_center_title(row, source.get("aliases") or {})
        board = recordings.board_for_title(title, source["boards"])
        links = [link for link in dict.fromkeys(link_of(m.strip()) for m in row["media"]
                                                if re.fullmatch(RECORDING, m.strip(), re.I))
                 if recording_id(link) not in seen]
        for i, link in enumerate(links if board else []):
            seen.add(recording_id(link))
            out.append({"id": recording_id(link), "platform": PLATFORM, "board": board, "date": row["date"],
                        "title": title, "url": link, "part": i + 1 if len(links) > 1 else None,
                        "listing": f"agendacenter-{row['number']}"})
    return out


def find(client, source: dict, since: str, timezone: str, today: date | None = None) -> list[dict]:
    """The pages' recordings of meetings on or after since. A line whose date doesn't read is given only
    where the dated lines either side of it on the page are of meetings on or after since: on a page listed
    newest first, it's reported while it's among the meetings the run reads, not on every run after. An
    Agenda Center is read with one request, its search for every board's meetings from since to today."""
    today = today or date.today()
    if base := agenda_center(source):
        page = client.get(agendacenter.search_url(base, date.fromisoformat(since), today)).text
        return [item for item in parse_agenda_center(page, source, base) if item["date"] >= since]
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
    if PLAY_INFO_API.search(page):
        return unified_caption_track(client, origin, page, recording)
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


def unescaped(value: str) -> str:
    """An address as a script on the page writes it ("\\/nws/recording/...")."""
    return value.replace("\\/", "/")


def unified_caption_track(client, origin: str, page: str, recording: dict) -> tuple[str, int | None]:
    """The caption track and length of a recording in Zoom's newer player, whose page (a share's or a
    player's) gives the addresses of its two answers: the recording's (playInfoApi), whether it plays and its
    length, or the page shown instead (a passcode's, "You don't have permission to view this video"); and
    its features' (featureConfigApi), whose captions name the caption track (closedCaptionApi)."""
    # Its answers are on the host the page names (apiDomain: zoom.us, for a share on a town's own Zoom address).
    api = API_DOMAIN.search(page)
    domain = unescaped(api.group(1)).rstrip("/") if api else origin
    parts = urlsplit(domain)
    if parts.scheme == "https" and HOST.fullmatch(parts.hostname or "") and parts.path in ("", "/"):
        origin = f"https://{parts.hostname}"
    play_api = same_host(origin, unescaped(PLAY_INFO_API.search(page).group(1)), UNIFIED)
    found = FEATURE_CONFIG_API.search(page)
    features_api = same_host(origin, unescaped(found.group(1)), UNIFIED) if found else None
    if not play_api or not features_api:
        raise FetchError("Zoom: the player's page gives no address on its host for the recording's answers")
    info = answer(client.get(play_api), "play info")
    media = info.get("mediaInfo") if isinstance(info.get("mediaInfo"), dict) else None
    if not media:
        shown = info.get("middlePageInfo") if isinstance(info.get("middlePageInfo"), dict) else None
        if not shown:
            raise FetchError("Zoom: the recording's answer gives neither the recording nor the page shown instead")
        kind = shown.get("pageType") or "no player"
        if kind == "verifyPasscode" or not shown.get("title"):
            printed = "; the town's page prints a passcode for it" if recording.get("passcode_printed") else ""
            raise FetchError(f"Zoom: the share doesn't play without a passcode or a sign-in ({kind}){printed}")
        raise FetchError(f"Zoom: the share doesn't play: {shown['title']}")
    seconds = media.get("mediaDuration") if isinstance(media.get("mediaDuration"), int) else None
    features = answer(client.get(features_api), "feature-config")
    captions = features.get("captions") if isinstance(features.get("captions"), dict) else {}
    cc = same_host(origin, captions.get("closedCaptionApi"), UNIFIED)
    if not cc:
        raise NoCaptions("Zoom: no caption track")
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
    track on its meeting's day (CAPTION_WAIT_DAYS). FetchError where it has none after that, or its link
    or share can't be read: a failed try (fetch_recordings)."""
    try:
        vtt, seconds = caption_track(client, recording)
    except NoCaptions:
        today = today or date.today()
        meeting = recording.get("date")
        if meeting and today - date.fromisoformat(meeting) < timedelta(days=CAPTION_WAIT_DAYS):
            return None
        raise
    if seconds:
        recording["seconds"] = seconds
    text = transcript_text(vtt)
    if not text:
        raise FetchError("Zoom: the caption track is empty")
    return text, {"model": "Zoom captions"}
