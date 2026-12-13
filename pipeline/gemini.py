"""A public YouTube video of a meeting transcribed by Google's Gemini API (pipeline/youtube.py).

YouTube refuses to let a server download its videos, so a meeting posted only
there can't be read and transcribed by Whisper (pipeline/transcribe.py). The
Gemini API takes a public YouTube link and fetches the video itself. It's
asked for a transcript only, word for word; the summary is written from the
transcript as any recording's is (pipeline/summarize.py).

A meeting runs for hours, and its transcript is longer than one response can
be, so the video is asked for CLIP_SECONDS at a time (the request's
start_offset and end_offset, in seconds), each part's paragraphs with their
time in the video, and a last part shorter than MIN_LAST_PART is asked for
with the one before it, since the API refuses a part with no frame in it. The
offsets are strings of seconds ("1200s"), as the API takes them. The picture isn't needed: it's sampled as rarely as the API
allows (FPS). The model thinks as little as it can (THINKING): its thoughts
add nothing to a transcript, and at the model's default level it has
answered a part full of speech with nothing.

A part the API can't answer for now (HTTP 429 short of the day's limit, or
5xx: "high demand") is asked again after a wait (RETRY_WAITS), as is a part
answered with nothing at all: a part with no speech is answered
"[no speech]". When the day's requests are used up (HTTP 429, "per day"),
or the API is still busy after the last wait, Unavailable: the parts already
answered are kept by the caller (done, keep), and the rest are asked for on
a later run.

A video Gemini can't open (HTTP 403, "The caller does not have permission")
isn't public yet: NotPublic, not asked again now. The caller waits a while
for it to be (pipeline/youtube.py).

Gemini's filters sometimes refuse a part of a public meeting outright (HTTP
400, "Input blocked"), every time it's asked: gemini-3.8-flash refused most
of South Kingstown's Town Council meeting of 2026-10-26, a debate on its
contract with Veolia, which runs its wastewater plant. FALLBACK, another
model, is asked for a part the model refuses; one it refuses too is asked
for in halves, down to MIN_PIECE: what can be transcribed is, and a piece
still refused is a gap in the transcript (GAP, at its time), so one passage
doesn't keep a whole meeting from being transcribed.

Every request is paid for once answered, whatever it holds. The caller can
be told of each one sent and each answered (transcribe()'s gate and paid):
pipeline/youtube.py counts each against the network's requests for the day
before it's sent (QUOTA_ZONE's day, as the API counts them) and writes each
answered one to the town's cost log.

Where the meeting has an agenda, the streets and names it gives (pipeline/vocabulary.py) are added to the
prompt (VOCABULARY), at most VOCABULARY_CHARS of them, to be spelled so where they're said, and written only
where they are; the fallback model and the halves of a refused part are given them too. A part kept from a try
before the agenda was saved isn't asked for again with it.

The request is the Interactions API's (POST /v1beta/interactions, the key in
x-goog-api-key), with the video as {"type": "video", "uri": <its link>} and
store false, so Google keeps no copy of the conversation. The API key is
GEMINI_API_KEY.
"""

from __future__ import annotations

import os
import re
import time

from pipeline.http import FetchError
from pipeline.transcribe import TranscribeError, stamp

API = "https://generativelanguage.googleapis.com/v1beta/interactions"
KEY_ENV = "GEMINI_API_KEY"
MODEL = "gemini-3.8-flash"
# The API counts a key's requests a day from midnight Pacific time.
QUOTA_ZONE = "America/Los_Angeles"
CLIP_SECONDS = 20 * 60
# A video's last part shorter than this is asked for with the part before it. The API refuses a part with no frame
# in it (HTTP 400, "Request contains an invalid argument"): Lowell's Conservation Commission of 2026-10-28, 40:01
# long, was asked for 0:40:00 to 0:40:01 and refused every time. A minute is several frames (FPS).
MIN_LAST_PART = 60
# Frames a second of the picture: as few as can be asked for, since only what's said is wanted.
FPS = 0.1
# The lowest level gemini-3.8-flash offers ("minimal" isn't, for it).
THINKING = "low"
# Twenty minutes of a meeting is about 3,000 words, 4,000 tokens: well under this, which counts thoughts too.
MAX_OUTPUT_TOKENS = 16000
TIMEOUT = 600
# Seconds to wait before asking for a part again.
RETRY_WAITS = (30, 120, 300)
RETRY_STATUS = {429, 500, 502, 503, 504}
NO_SPEECH = "[no speech]"
# Asked for a part the model's filters refuse: its filters refused none of the parts gemini-3.8-flash did, where
# tried (South Kingstown's 2026-10-26, 0:40:00-1:00:00).
FALLBACK = "gemini-3.6-flash"
# The shortest piece a part Gemini's filters refuse is split into; a piece that short still refused is a GAP.
MIN_PIECE = 5 * 60
GAP = "[Not transcribed: Gemini declined this part of the recording.]"

PROMPT = """This is part of the recording of a public meeting of a city government: {title}, {date}. This part runs from {start} to {end} of the recording.

Transcribe everything said in this part, word for word, in the language spoken. Do not summarize, correct, or leave anything out, and do not describe the picture. Write [inaudible] for words that can't be made out.

Write one paragraph a line, starting a new one when the speaker or the subject changes, or at least once a minute. Start each paragraph with the time in the whole recording when it begins, in brackets, as [h:mm:ss] (for example [0:21:05]).

If nothing is said in this part, write only [no speech]."""
# Added to PROMPT for a meeting whose agenda gives streets or names (pipeline/vocabulary.py).
VOCABULARY = ("\n\nThe meeting's agenda names these streets, people and places. Where one of them is said, spell it as "
              "written here. Don't write any of them unless it is said: {vocabulary}")
# The agenda's terms, at most, in characters: about 300 tokens a request.
VOCABULARY_CHARS = 1200

# [h:mm:ss], or [m:ss] with the minutes past 59 ([84:10]) as the model sometimes writes them.
LINE = re.compile(r"^\s*\[(\d{1,3}):(\d{2})(?::(\d{2}))?\]\s*(.*)$")
# A time inside a line: gemini-3.8-flash has written a whole part as one line, its paragraphs' times inline.
INLINE = re.compile(r"[ \t]*(\[\d{1,3}:\d{2}(?::\d{2})?\])")


def api_key() -> str | None:
    return os.environ.get(KEY_ENV) or None


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def request(video_id: str, start: int, end: int, title: str, date: str, model: str = MODEL,
            vocabulary: str = "") -> dict:
    """The request for one part of the video's transcript, with the agenda's terms (VOCABULARY) where given."""
    prompt = PROMPT.format(title=title, date=date, start=stamp(start), end=stamp(end))
    if vocabulary:
        prompt += VOCABULARY.format(vocabulary=vocabulary)
    return {
        "model": model,
        "store": False,
        "input": [
            {"type": "video", "uri": video_url(video_id),
             "processing": {"type": "static", "start_offset": f"{start}s", "end_offset": f"{end}s", "fps": FPS}},
            {"type": "text", "text": prompt},
        ],
        "generation_config": {"max_output_tokens": MAX_OUTPUT_TOKENS, "temperature": 0, "thinking_level": THINKING},
    }


def output_text(response: dict) -> str:
    """The text of a completed interaction's output."""
    if response.get("status") not in (None, "completed"):
        raise TranscribeError(f"Gemini didn't finish the transcript ({response.get('status')})")
    texts = [c.get("text", "") for step in response.get("steps") or [] if step.get("type") == "model_output"
             for c in step.get("content") or [] if c.get("type") == "text"]
    return "\n".join(texts)


def paragraphs(text: str, start: int, end: int) -> list[tuple[float, str]]:
    """The part's paragraphs, each with its time in the whole recording. A time the model gave from the start of
    the part, not of the recording, is moved to the recording's; a line without a time joins the paragraph
    before it, and a time inside a line starts a paragraph."""
    found = []
    for line in INLINE.sub(r"\n\1", text).splitlines():
        m = LINE.match(line)
        if m:
            h, mnt, s = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m.group(3) else (0, int(m.group(1)), int(m.group(2)))
            found.append([h * 3600 + mnt * 60 + s, m.group(4).strip()])
        elif line.strip() == NO_SPEECH:
            continue
        elif line.strip() and found:
            found[-1][1] += " " + line.strip()
        elif line.strip():
            found.append([start, line.strip()])
    if found and start and all(t < end - start + 60 for t, _ in found) and not any(t >= start for t, _ in found):
        found = [[t + start, words] for t, words in found]
    return [(float(t), words) for t, words in found if words and words not in ("[inaudible]", NO_SPEECH)]


class Unavailable(FetchError):
    """The API can't answer for now: the key's requests for the day are used up, or it stayed busy."""


class NotPublic(FetchError):
    """Gemini can't open the video (HTTP 403, "permission"): it isn't public yet, as a live stream's
    recording often isn't for hours after the stream ends. Asking again later may help; asking again now
    won't."""


class Blocked(FetchError):
    """Gemini's filters refused this part of the video (HTTP 400, "blocked"): asking again won't help."""


def ask(post, body: dict, key: str, sleep=time.sleep, gate=None, paid=None) -> tuple[dict, str]:
    """One part's interaction and its text, asked again after a wait while the API is busy or answers nothing.
    gate() is called before each request is sent, and raises Unavailable to send none; paid(model, interaction)
    after each one answered (HTTP 2xx), which is paid for, even with nothing in it."""
    for wait in (*RETRY_WAITS, None):
        if gate:
            gate()
        try:
            response = post(API, json=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                            timeout=TIMEOUT)
        except Exception as e:  # requests' errors
            error = FetchError(f"Gemini: {e}")
        else:
            if response.status_code < 400:
                data = response.json()
                if paid:
                    paid(body["model"], data)
                text = output_text(data)
                if text.strip():
                    return data, text
                error = TranscribeError("Gemini answered a part with nothing")
            else:
                error = FetchError(f"Gemini: HTTP {response.status_code}: {response.text[:300]}", response.status_code)
                # The day's requests are used up: asking again before tomorrow won't help.
                if response.status_code == 429 and "per day" in response.text:
                    raise Unavailable(error.args[0], response.status_code)
                if response.status_code == 403:
                    raise NotPublic(error.args[0], response.status_code)
                if response.status_code == 400 and "blocked" in response.text.lower():
                    raise Blocked(error.args[0], response.status_code)
                if response.status_code not in RETRY_STATUS:
                    raise error
        if wait is None:
            if isinstance(error, FetchError) and error.status in RETRY_STATUS:
                raise Unavailable(error.args[0], error.status)
            raise error
        sleep(wait)


def piece(post, video_id: str, start: int, end: int, title: str, date: str, key: str, model: str, sleep,
          usage: dict, gate=None, paid=None, vocabulary: str = "") -> list[str]:
    """A part's paragraphs, "[h:mm:ss] ..." a line, adding its tokens to usage. A part the model's filters refuse
    is asked of FALLBACK; one both refuse is asked for in halves, down to MIN_PIECE, and a piece still refused
    is a GAP at its start."""
    try:
        data, text = ask(post, request(video_id, start, end, title, date, model, vocabulary), key, sleep, gate, paid)
    except Blocked:
        data = None
        if model != FALLBACK:
            try:
                data, text = ask(post, request(video_id, start, end, title, date, FALLBACK, vocabulary), key, sleep,
                                 gate, paid)
                usage["fallback_requests"] = usage.get("fallback_requests", 0) + 1
            except Blocked:
                pass
    if data is None:
        if end - start <= MIN_PIECE:
            return [f"[{stamp(start)}] {GAP}"]
        middle = start + (end - start) // 2
        return (piece(post, video_id, start, middle, title, date, key, model, sleep, usage, gate, paid, vocabulary)
                + piece(post, video_id, middle, end, title, date, key, model, sleep, usage, gate, paid, vocabulary))
    used = data.get("usage") or {}
    usage["requests"] += 1
    usage["input_tokens"] += used.get("total_input_tokens", 0)
    usage["output_tokens"] += used.get("total_output_tokens", 0) + used.get("total_thought_tokens", 0)
    return [f"[{stamp(t)}] {words}" for t, words in paragraphs(text, start, end)]


def parts(start: int, seconds: int, clip: int = CLIP_SECONDS) -> list[tuple[int, int]]:
    """The video's parts, from start to its end, clip seconds each, a last one shorter than MIN_LAST_PART
    joined to the one before: (0, 1200), (1200, 2401) for a video of 40:01."""
    out = [(at, min(at + clip, seconds)) for at in range(start, seconds, clip)]
    if len(out) > 1 and out[-1][1] - out[-1][0] < MIN_LAST_PART:
        out[-2:] = [(out[-2][0], seconds)]
    return out


def transcribe(post, video_id: str, seconds: int, title: str, date: str, key: str, model: str = MODEL,
               clip: int = CLIP_SECONDS, sleep=time.sleep, done: dict | None = None,
               keep=lambda done: None, start: int = 0, gate=None, paid=None, vocabulary: str = "") -> tuple[str, dict]:
    """The video's transcript, as transcribe.text() writes one ("[h:mm:ss] ..." a paragraph a line), and the
    tokens this call's requests took (output_tokens counts the model's thoughts too, as they're billed).
    post(url, json, headers, timeout) is the run's client's (pipeline/http.py PoliteClient.post, which answers an
    HTTP error rather than raising it, and sends each request once), or a stand-in.

    done holds the parts already answered, from an earlier try ({"model", "clip", "parts": {start: lines}}):
    they aren't asked for again, except one with a GAP. keep(done) is called after each part, to save them;
    done holds no token counts, since it's kept in the documents bucket (one from before that has them
    loses them). start is where in the video the meeting starts (a link's &t=): the parts are from there,
    their times still the video's. gate and paid: ask()'s, for each request. vocabulary: the agenda's terms, for
    the prompt (VOCABULARY), or empty."""
    if not done or done.get("model") != model or done.get("clip") != clip:
        done = {"model": model, "clip": clip, "parts": {}}
    done.pop("usage", None)
    usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}
    for start, end in parts(start, seconds, clip):
        # A part kept with a gap is asked for again: the filters, or FALLBACK, may let it through now.
        if str(start) in done["parts"] and not any(line.endswith(GAP) for line in done["parts"][str(start)]):
            continue
        done["parts"][str(start)] = piece(post, video_id, start, end, title, date, key, model, sleep, usage, gate,
                                          paid, vocabulary)
        keep(done)
    lines = [line for start in sorted(done["parts"], key=int) for line in done["parts"][start]]
    if not lines:
        raise TranscribeError("Gemini heard nothing in the recording")
    if all(line.endswith(GAP) for line in lines):
        raise TranscribeError("Gemini declined every part of the recording")
    return "".join(line + "\n" for line in lines), usage
