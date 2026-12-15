"""Meetings' recordings on YouTube, transcribed by Gemini: the backup (pipeline/recordings.py).

A meeting is transcribed from the town's or its station's own platform where
it's there; YouTube is read for a meeting it doesn't have. YouTube doesn't let
a server download its videos, nor read its pages (it answers with a check for
robots), so:

- New videos are listed by the YouTube Data API (playlistItems.list, 50 a
  page, a quota unit each, the newest first): the next page is read only
  while the last one held no video published before the run's earliest
  meeting date, up to LIST_PAGES. The playlist's, or for a channel its
  uploads, the playlist "UU" + the channel id after "UC". Each comes with
  its title, which names the board and the meeting's date. Without
  YOUTUBE_API_KEY they're found in the channel's or playlist's RSS feed
  (/feeds/videos.xml?channel_id= or ?playlist_id=), its latest 15, which
  YouTube has also answered with 404 and 500 for every channel for hours.
- Each video's length, whether it's still a live stream (or one yet to
  start), and whether it's public and processed, come from the YouTube Data
  API (videos.list, at
  youtube.googleapis.com), with a Google API key of its own
  (YOUTUBE_API_KEY): Gemini's keys are bound to a service account, and such
  a key can't be allowed the YouTube Data API. The key is sent in a header,
  never in an address a log could show.
- The transcript is Gemini's, from the video's public link
  (pipeline/gemini.py): this platform makes its own, rather than giving
  ffmpeg and Whisper an address to read. Gemini is given the streets and
  names of the meeting's agendas, to spell them as the agenda does
  (pipeline/vocabulary.py; fetch_recordings.transcribe_one() gives the
  agendas' text to a platform with AGENDA). It's asked for a part at a time,
  and the parts answered are kept in the documents bucket
  (transcripts/<id>.parts.json) until the last is: a try stopped by an
  error, or by Gemini being unavailable, goes on from there. Gemini
  unavailable (the day's requests used up, or busy through every retry)
  isn't a failed try; the video waits for the next run.
- Gemini reads only public videos. A live stream's recording is often
  unlisted, or still processing, for hours after the stream ends (South
  Burlington's City Council stream of 2026-11-02 was published about 14
  hours after it ended, and Gemini refused it with HTTP 403 until then):
  until the Data API says it's public and processed, it has no length, and
  waits. One Gemini still can't open (HTTP 403) waits too, without a failed
  try, until PUBLIC_WAIT_DAYS after the meeting; after that, a 403 is a
  failed try, so a key that has lost its permission still shows as errors.
  The day Gemini last refused it is kept (refused_at) until it's
  transcribed: the network's daily alert names Gemini when it refuses
  several towns' public videos and transcribes none (pipeline/network.py).
  A video published again (a new "published" time) gets its tries back
  (pipeline/fetch_recordings.py).

Without either key, videos are found and matched, and wait to be transcribed.

Each request to Gemini is paid for once answered, and every town's runs send
theirs with one key, whose requests a day are limited (Meter):

- Each answered request is a line in the town's cost log, kind "recording",
  with the recording's id, the model, and its tokens (pipeline/cost_log.py),
  at the prices [recordings] gemini_prices gives the model, dollars per
  million tokens of input (the video's frames and sound, and the prompt) and
  of output (the transcript, and the model's thoughts); a model with no
  price there is logged with its tokens, at no cost. It counts in the
  month's recording_cost. A town of a network without the private store
  logs none of them: its data folder is committed to the network's
  repository, and the costs never go there (Meter.open()).
- [recordings] gemini_daily_requests, if set, is how many requests the
  network's runs may send Gemini in a day (its day, from midnight Pacific
  time), counted across every town at once (cost_log.DailyRequests). A
  request it has no room for isn't sent: the video waits for a later run, as
  when Gemini's own limit is reached. Without it, only Gemini's limit for the
  key applies. A network sets both in its defaults/network.toml, for every
  town (pipeline/config.py).

  [recordings]
  gemini_daily_requests = <requests a day>
  gemini_prices = { "gemini-3.8-flash" = { input_price = <dollars>, output_price = <dollars> } }

A source with neither channel nor playlist takes the videos the town's own
meeting listings link (a meeting's video_id, from PrimeGov's videoUrl,
CivicClerk's externalMediaUrl, a Finalsite or link page's YouTube link, or a
ClerkBase docket's, pipeline/clerkbase.py):
each is matched to the meeting that links it, so its boards are only named,
with no pattern, and nothing is read from a title. Where the link starts
partway through the video (&t=), so does the transcript. This needs no
channel or pattern per town: where a town's listings link its videos, it's
the way to read them.

  [[recordings.sources]]
  platform = "youtube"
  boards = ["City Council"]   # the videos these boards' meetings link, or "listed" for every board's

  [[recordings.sources]]
  platform = "youtube"
  channel = "UC..."        # or playlist = "PL..."
  boards = { "City Council" = '^City Council Meeting' }   # or "listed": every board the town lists

A channel whose titles give no date ("Augusta City Council Meeting" for every
meeting) is dated another way, set on its source (undated_titles); a title
that gives a date is still dated by it:

- "stream_start": the day, in the town's time zone, its live stream started
  (videos.list's liveStreamingDetails.actualStartTime), which needs
  YOUTUBE_API_KEY (without it, the source is an error). A video that wasn't streamed, or a stream that never
  started (one scheduled, then abandoned for another), isn't read. Where the
  meeting is streamed, this is its day: the recording is often published
  the next morning.
- "published": the day, in the town's time zone, it was published, for a
  channel that uploads each meeting the day it's held. A video unlisted
  and published later moves to that day, and from its meeting.

A source of undated titles needs each board's pattern, not "listed": a date
in the title is what keeps a channel's other videos out.

  [[recordings.sources]]
  platform = "youtube"
  channel = "UC..."
  boards = { "City Council" = '^Augusta City Council Meeting' }
  undated_titles = "stream_start"   # or "published"
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from pipeline import cost_log, gemini, recordings, transcribe, vocabulary
from pipeline.config import network_dir
from pipeline.http import FetchError

PLATFORM = "youtube"
FEED = "https://www.youtube.com/feeds/videos.xml"
VIDEOS = "https://youtube.googleapis.com/youtube/v3/videos"
PLAYLIST_ITEMS = "https://youtube.googleapis.com/youtube/v3/playlistItems"
# Pages of 50 a source's listing may read: a busy channel's uploads of the last few weeks. Most runs need one.
LIST_PAGES = 2
KEY_ENV = "YOUTUBE_API_KEY"
NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
# fetch_recordings.find() gives find() the town's meetings, for a source that reads their links.
READS_MEETINGS = True
# fetch_recordings.transcribe_one() gives transcript() the run's Meter.
METERED = True
# Its transcript() is given the text of the meeting's agendas (agenda), for Gemini to spell their names.
AGENDA = True
# The service counted in cost_log.DailyRequests.
SERVICE = "gemini"
# Days after the meeting a video Gemini can't open yet (HTTP 403, not public to it) waits without a failed try.
PUBLIC_WAIT_DAYS = 2
# How a source's titles with no date are dated (undated_titles; module docstring).
UNDATED_TITLES = ("stream_start", "published")
DURATION = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def api_key() -> str | None:
    return os.environ.get(KEY_ENV) or None


def from_meetings(source: dict) -> bool:
    """Whether the source's videos are those the town's meeting listings link (no channel or playlist)."""
    return not (source.get("channel") or source.get("playlist"))


def boards_by_name(source: dict) -> bool:
    """Whether the source's boards are only named (recordings.check()): its videos come with their meetings."""
    return from_meetings(source)


def check(source: dict, where: str) -> None:
    channel, playlist = source.get("channel") or "", source.get("playlist") or ""
    if from_meetings(source):
        return
    if bool(channel) == bool(playlist) or not re.fullmatch(r"(UC|PL|UU|OL)[\w-]{10,}", channel or playlist):
        raise SystemExit(f"{where} (youtube): needs channel (its id, UC...) or playlist (PL...), not both.")
    if source.get("undated_titles", UNDATED_TITLES[0]) not in UNDATED_TITLES:
        raise SystemExit(f"{where} (youtube): undated_titles is one of {', '.join(UNDATED_TITLES)}.")
    if source.get("undated_titles") and source["boards"] == recordings.LISTED:
        # Every upload of the channel would be read, each matched by a board's name alone.
        raise SystemExit(f"{where} (youtube): undated_titles needs each board's pattern, not boards = \"listed\".")


def feed_url(source: dict) -> str:
    return f"{FEED}?channel_id={source['channel']}" if source.get("channel") else f"{FEED}?playlist_id={source['playlist']}"


def playlist_id(source: dict) -> str:
    """The source's playlist, or its channel's uploads (UC... -> UU...)."""
    return source.get("playlist") or "UU" + source["channel"][2:]


def video(video_id: str, title: str, published: str, source: dict) -> dict | None:
    """A video of one of the source's boards, with the meeting's date from its title; None for any other. A
    source whose titles may give no date (undated_titles) has those with date None, for find() to date."""
    title = " ".join(title.split())
    board = recordings.board_for_title(title, source["boards"])
    day = recordings.title_date(title)
    if not video_id or not board or not (day or source.get("undated_titles")):
        return None
    return {"id": f"youtube-{video_id}", "platform": PLATFORM, "board": board, "date": day, "title": title,
            "url": gemini.video_url(video_id), "part": recordings.title_part(title), "video_id": video_id,
            "published": published}


def parse(feed: bytes, source: dict) -> list[dict]:
    """The feed's videos of the source's boards. A feed that isn't XML, or declares entities, is a FetchError, so
    the run notes it for the source and goes on."""
    try:
        entries = ET.fromstring(feed).findall("atom:entry", NS)
    except (ET.ParseError, DefusedXmlException) as e:
        raise FetchError(f"YouTube's feed for {source.get('channel') or source.get('playlist') or 'the source'} isn't a feed ({e})") from None
    found = (video(e.findtext("yt:videoId", "", NS), e.findtext("atom:title", "", NS),
                   e.findtext("atom:published", "", NS), source)
             for e in entries)
    return [f for f in found if f]


# Tries again after an error a request to the Data API is given (PoliteClient retries).
API_RETRIES = 1


def api(get, url: str, params: dict, key: str):
    """A Data API answer, the key in a header (never in the address): get is the run's client's
    (PoliteClient.get), spaced as every request is, and retried once (every request counts against the key's
    day's quota, and the recordings step's time). An error says what the API said."""
    try:
        response = get(url, params=params, headers={"x-goog-api-key": key}, timeout=60, retries=API_RETRIES)
    except FetchError as e:
        said = f": {e.body}" if getattr(e, "body", None) else ""
        raise FetchError(f"YouTube Data API: HTTP {e.status}{said}" if e.status else f"YouTube Data API: {e}",
                         e.status, e.kind) from e
    except requests.RequestException as e:
        raise FetchError(f"YouTube Data API: {e}") from e
    if response.status_code >= 400:
        raise FetchError(f"YouTube Data API: HTTP {response.status_code}: {response.text[:300]}", response.status_code)
    return response


def listed(source: dict, key: str, get, since: str = "") -> list[dict]:
    """The videos of the source's boards in its playlist's newest pages, from the Data API: the next page only
    while every video on the last was published on or after since (a meeting's date), up to LIST_PAGES."""
    out, page = [], None
    for _ in range(LIST_PAGES):
        params = {"part": "snippet,contentDetails", "playlistId": playlist_id(source), "maxResults": 50}
        if page:
            params["pageToken"] = page
        data = api(get, PLAYLIST_ITEMS, params, key).json()
        reached = False
        for item in data.get("items") or []:
            snippet, content = item.get("snippet") or {}, item.get("contentDetails") or {}
            published = content.get("videoPublishedAt") or snippet.get("publishedAt", "")
            reached = reached or bool(published and since and published[:10] < since)
            found = video(content.get("videoId") or (snippet.get("resourceId") or {}).get("videoId", ""),
                          snippet.get("title", ""), published, source)
            if found:
                out.append(found)
        page = data.get("nextPageToken")
        # A video published before since was of an older meeting: what's after it is older still.
        if not page or reached:
            break
    return out


def seconds(duration: str) -> int | None:
    """An ISO 8601 duration ("PT3H12M5S") in seconds."""
    m = DURATION.match(duration or "")
    if not m or not any(m.groups()):
        return None
    d, h, mnt, s = (int(g or 0) for g in m.groups())
    return ((d * 24 + h) * 60 + mnt) * 60 + s


def details(ids: list[str], key: str, get, started: bool = False) -> dict[str, dict]:
    """Each video's length in seconds, from the Data API; None while Gemini can't read it yet: live or yet to
    start, not public (a stream's recording is often unlisted for hours after it ends, and Gemini reads only
    public videos), or still being processed. With started, a live stream's also has the time it started
    (started, UTC), in the same request."""
    out = {}
    part = "contentDetails,snippet,status" + (",liveStreamingDetails" if started else "")
    for i in range(0, len(ids), 50):
        response = api(get, VIDEOS, {"part": part, "id": ",".join(ids[i:i + 50])}, key)
        for item in response.json().get("items") or []:
            live = (item.get("snippet") or {}).get("liveBroadcastContent", "none") != "none"
            status = item.get("status") or {}
            ready = (not live and status.get("privacyStatus", "public") == "public"
                     and status.get("uploadStatus", "processed") == "processed")
            out[item["id"]] = {"seconds": seconds((item.get("contentDetails") or {}).get("duration")) if ready else None}
            stream = item.get("liveStreamingDetails") or {}
            if started and stream.get("actualStartTime"):
                out[item["id"]]["started"] = stream["actualStartTime"]
                if stream.get("actualEndTime"):
                    out[item["id"]]["ended"] = stream["actualEndTime"]
    return out


def local_day(stamp: str, timezone: str) -> str | None:
    """The day, in the town's time zone, of a time the API or feed gives ("2026-12-10T23:25:38Z")."""
    try:
        when = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return (when.astimezone(ZoneInfo(timezone)) if when.tzinfo else when).date().isoformat()


def linked(source: dict, meetings: dict, since: str) -> list[dict]:
    """The videos the source's boards' meetings on or after since link (every board's, for LISTED), each
    with its meeting (listing)."""
    out = []
    for meeting in meetings.values():
        video_id = meeting.get("video_id")
        if not video_id or meeting.get("date", "") < since or meeting.get("status") == "cancelled":
            continue
        names = [meeting.get("body", ""), *meeting.get("body_names", [])]
        board = (meeting.get("body") if source["boards"] == recordings.LISTED
                 else next((b for b in source["boards"] if any(recordings.same_board(n, b) for n in names)), None))
        if not board:
            continue
        start = meeting.get("video_start") or 0
        out.append({"id": f"youtube-{video_id}" + (f"-{start}" if start else ""), "platform": PLATFORM,
                    "board": board, "date": meeting["date"], "title": meeting.get("title") or board,
                    "url": gemini.video_url(video_id) + (f"&t={start}s" if start else ""), "part": None,
                    "video_id": video_id, "listing": meeting["id"], **({"video_start": start} if start else {})})
    return out


def find(client, source: dict, since: str, timezone: str, get=None, meetings: dict | None = None) -> list[dict]:
    key = api_key()
    if from_meetings(source):
        found = linked(source, meetings or {}, since)
    else:
        found = listed(source, key, get or client.get, since) if key else parse(client.get(feed_url(source)).content, source)
    # A title with no date (undated_titles): dated by the day it was published, or its stream started.
    for f in found:
        if not f["date"] and source.get("undated_titles") == "published":
            f["date"] = local_day(f.get("published", ""), timezone)
    found = [f for f in found if not f["date"] or f["date"] >= since]
    streams = any(not f["date"] for f in found) and source.get("undated_titles") == "stream_start"
    if streams and not key:
        raise FetchError(f"undated_titles = \"stream_start\" needs {KEY_ENV}, to ask the Data API when each stream started")
    if found and key:
        info = details([f["video_id"] for f in found], key, get or client.get, started=streams)
        for f in found:
            got = info.get(f["video_id"]) or {}
            f["seconds"] = got.get("seconds")
            if not f["date"]:
                f["date"] = local_day(got.get("started", ""), timezone)
    return [f for f in found if f["date"] and f["date"] >= since]


def media(client, source: dict, recording: dict) -> dict | None:
    """Nothing for ffmpeg to read: YouTube's videos are transcribed by Gemini (transcript())."""
    return None


class Meter:
    """A run's requests to Gemini (the module docstring): each counted against [recordings] gemini_daily_requests
    before it's sent (gate()), and each answered written to the town's cost log (paid()). The log is opened
    before the first request, so a store that can't be read stops the run before anything is paid for; close()
    at the end of the run. now: the run's time, in the town's time zone (the log's month). Once the day's
    requests are used up, or can't be counted, the run asks Gemini nothing more (stopped says why, for the
    run's status)."""

    def __init__(self, config: dict, data_dir: Path, now: datetime, warn=print, store=None, sleep=None):
        settings = config.get("recordings") or {}
        self.config, self.data_dir, self.now, self.warn = config, data_dir, now, warn
        self.limit = settings.get("gemini_daily_requests")
        self.prices = settings.get("gemini_prices") or {}
        self.store, self.sleep, self.log, self.unpriced = store, sleep, None, set()
        self.stopped: str | None = None
        self.local_said = self.unlogged = False

    def open(self):
        """The town's cost log, opened the first time; None for a town of a network without the private store,
        whose costs are never written to its data folder: that folder is committed to the network's repository,
        and the ledger, data/summary-costs.json, would be with it. Its requests are counted, not logged."""
        if self.log is None and not self.unlogged:
            from pipeline import summarize

            self.store = self.store or cost_log.open_store(self.config, self.data_dir)
            if not self.store.private and network_dir(self.data_dir.parent):
                self.unlogged = True
                self.warn("::warning::Gemini's requests aren't written to the cost log: the town is part of a "
                          "network and the private store's keys aren't set")
                return None
            settings = summarize.summary_settings(self.config) if "summaries" in self.config else {}
            self.log = summarize.open_log(self.data_dir, settings, self.now, self.config, self.store)
        return self.log

    def gate(self) -> None:
        """Before each request: Unavailable, and nothing sent, when the network's requests for the day are used
        up, or can't be counted, or the cost log can't be opened."""
        if self.stopped:
            raise gemini.Unavailable(self.stopped)
        try:
            self.open()
            if self.limit is None:
                return
            if not self.store.private and network_dir(self.data_dir.parent) and not self.local_said:
                # Said once: a town of a network without the private store counts its own requests alone.
                self.local_said = True
                self.warn("::warning::[recordings] gemini_daily_requests is counted for this town alone: "
                          "the private store's keys aren't set")
            day = datetime.now(ZoneInfo(gemini.QUOTA_ZONE)).date().isoformat()
            counter = cost_log.DailyRequests(self.store, SERVICE, day, **({"sleep": self.sleep} if self.sleep else {}))
            if counter.take(int(self.limit)):
                return
            self.stopped = "Gemini: the network's requests for today are used up ([recordings] gemini_daily_requests)"
        except (cost_log.StoreError, OSError, ValueError) as e:
            # OSError, ValueError: a local count or ledger that can't be read or written.
            self.stopped = f"Gemini: not asked, since the day's requests or the cost log couldn't be read ({e})"
        self.warn(f"::warning::{self.stopped}")
        raise gemini.Unavailable(self.stopped)

    def paid(self, model: str, interaction: dict, recording: str) -> None:
        """An answered request, in the town's cost log."""
        used = interaction.get("usage") or {}
        usage = {"input_tokens": used.get("total_input_tokens", 0),
                 "output_tokens": used.get("total_output_tokens", 0) + used.get("total_thought_tokens", 0)}
        price = self.prices.get(model)
        if price is None and model not in self.unpriced:
            self.unpriced.add(model)
            self.warn(f"::warning::[recordings] gemini_prices has no price for {model}: "
                      "its requests are logged with their tokens only")
        cost = ((usage["input_tokens"] * price.get("input_price", 0) + usage["output_tokens"] * price.get("output_price", 0))
                / 1e6) if price else 0.0
        rid = interaction.get("id")
        key = f"gemini:{rid}" if isinstance(rid, str) and rid else cost_log.request_key(None)
        try:
            log = self.open()
            if log is not None:
                log.add("recording", key, cost, doc=recording, model=model, usage=usage)
        except (cost_log.StoreError, OSError, ValueError) as e:
            # The transcript goes on; the next request isn't sent (gate()).
            self.stopped = f"Gemini: a request couldn't be written to the cost log ({type(e).__name__})"

    def close(self) -> None:
        if self.log is not None:
            self.log.close()


# fetch_recordings gives transcript() when the meeting's listing says it starts (starts).
LISTED_START = True
# A stream's recording is asked for from the listing's start time less LEAD_MARGIN seconds (a meeting can begin a few
# minutes early, or the listing's time be a little off), where that's at least LEAD_MIN seconds in: before it, the
# stream shows the room before the meeting (Brockton's City Council of 2026-12-14 began 53 minutes in, its stream
# started at 6:08 for a 7:00 meeting), which costs as much to transcribe as the meeting.
LEAD_MARGIN = 10 * 60
LEAD_MIN = 5 * 60


# A listed start outside these hours is likely an AM/PM slip (build_site.LIKELY_TIMES): nothing is skipped for it.
LIKELY_STARTS = ("06:00", "23:00")
# The most a stream's recording may differ in length from its start to its end for its start to be trusted: one
# trimmed in YouTube Studio, or a stream that broke and started again, keeps the broadcast's start, and the meeting
# would be later in the recording than the clock says.
STREAM_SLACK = 120


def lead(recording: dict, starts: datetime | None, get, key: str | None) -> int | None:
    """Seconds into the recording that the meeting's listed start comes, less LEAD_MARGIN: 0 where the recording
    isn't a whole stream's (no start and end, or a length that isn't end less start), the listing has no likely
    start time, the recording already starts where the meeting does (video_start), or that's under LEAD_MIN or past
    the recording's last part. The stream's start and end come from the Data API (one request). None when that
    request fails: not known yet, and asked again on a later try."""
    if starts is None or recording.get("video_start") or not recording.get("seconds"):
        return 0
    if not LIKELY_STARTS[0] <= starts.strftime("%H:%M") <= LIKELY_STARTS[1]:
        return 0
    if not key:
        return None
    try:
        info = details([recording["video_id"]], key, get, started=True).get(recording["video_id"], {})
        began, ended = (datetime.fromisoformat(info[k]) if info.get(k) else None for k in ("started", "ended"))
    except (FetchError, ValueError):
        return None
    if began is None or ended is None:
        return 0
    if abs((ended - began).total_seconds() - int(recording["seconds"])) > STREAM_SLACK:
        return 0
    seconds = int((starts - began).total_seconds()) - LEAD_MARGIN
    return seconds if LEAD_MIN <= seconds < int(recording["seconds"]) - gemini.CLIP_SECONDS else 0


# Speech this many seconds into a part asked for from a lead means the meeting may have begun before the lead.
LEAD_SPEECH = 60


def speaks_at(text: str, start: int) -> bool:
    """Whether the transcript's first paragraph comes within LEAD_SPEECH seconds of start."""
    for line in text.splitlines():
        m = gemini.LINE.match(line)
        if m:
            return gemini.seconds_of(m) - start < LEAD_SPEECH
    return False


def transcript(client, source: dict, recording: dict, storage=None, post=None,
               today: date | None = None, meter: Meter | None = None, agenda: str = "",
               starts: datetime | None = None) -> tuple[str, dict] | None:
    """The video's transcript and how it was made (the model; not the tokens it took, since the recording's
    record is public), or None while it can't be made yet: no key, still live, its
    length not known, Gemini unavailable for now (the day's requests used up, or busy), or the video not
    public to Gemini yet, up to PUBLIC_WAIT_DAYS after the meeting. The parts answered
    so far are kept in storage (transcripts/<id>.parts.json), so a try cut short goes on from where it
    stopped. meter: the run's (Meter), which counts and logs each request to Gemini; None for neither. Gemini is
    asked through the run's client (client.post), as every request of the run is, unless post is given. agenda: the
    text of the meeting's agendas, whose streets and names Gemini is given to spell (pipeline/vocabulary.py). starts:
    when the meeting's listing says it starts; a stream's recording is asked for from shortly before then (lead()),
    kept in the recording's record (lead_skipped, seconds) so each try starts in the same place."""
    key = gemini.api_key()
    if not key or not recording.get("seconds"):
        return None
    # Worked out once for the listed start it was worked out from (lead_for): a recording matched again to a meeting
    # that starts at another time has it worked out again.
    listed = starts.isoformat() if starts is not None else None
    if listed and recording.get("lead_for") != listed:
        skipped = lead(recording, starts, client.get if client is not None else None, api_key())
        recording.pop("lead_skipped", None)
        recording.pop("lead_for", None)
        if skipped is not None:
            recording["lead_skipped"], recording["lead_for"] = skipped, listed
    elif not listed:
        recording.pop("lead_skipped", None)
        recording.pop("lead_for", None)
    model = source.get("model", gemini.MODEL)
    parts = f"{recording['id']}.parts.json"
    done = None
    if storage is not None:
        try:
            done = json.loads(storage.get(recordings.TRANSCRIPT_FOLDER, parts))
        except (OSError, FetchError, ValueError):
            pass

    def keep(done: dict) -> None:
        if storage is not None:
            storage.put(recordings.TRANSCRIPT_FOLDER, parts, json.dumps(done).encode("utf-8"))

    gate = meter.gate if meter else None
    paid = (lambda model, data: meter.paid(model, data, recording["id"])) if meter else None
    hint = vocabulary.phrase(agenda, gemini.VOCABULARY_CHARS) if agenda else ""
    skipped = int(recording.get("lead_skipped") or 0)
    try:
        text, _ = gemini.transcribe(post or client.post, recording["video_id"], int(recording["seconds"]), recording["title"],
                                    recording["date"], key, model, done=done, keep=keep,
                                    start=int(recording.get("video_start") or skipped), gate=gate, paid=paid,
                                    vocabulary=hint)
        # Speech from the first moments of a recording asked for from its lead: the meeting began before its listing's
        # time less LEAD_MARGIN, and some of it may be before the lead. The part before is asked for too, and again
        # while it too starts with speech, back to the recording's start.
        while skipped and not recording.get("video_start") and speaks_at(text, skipped):
            back = max(0, skipped - gemini.CLIP_SECONDS)
            try:
                before, _ = gemini.transcribe(post or client.post, recording["video_id"], skipped, recording["title"],
                                              recording["date"], key, model, start=back, gate=gate, paid=paid,
                                              vocabulary=hint)
            except transcribe.TranscribeError:
                # Nothing heard before the lead (or a transcript of it that isn't kept): the lead stands.
                break
            text, skipped = before + text, back
            recording["lead_skipped"] = skipped
    except gemini.Unavailable:
        return None
    except gemini.NotPublic:
        # Public, by the Data API, but not to Gemini yet: it waits, a while, without a failed try. The day is
        # kept (refused_at), for the network's alert: many refused at once, and none answered, is the key.
        today = today or date.today()  # noqa: DTZ011 (fetch_recordings gives the town's day)
        recording["refused_at"] = today.isoformat()
        if today - date.fromisoformat(recording["date"]) <= timedelta(days=PUBLIC_WAIT_DAYS):
            return None
        raise
    return text, {"model": model}
