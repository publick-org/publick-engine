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
offsets are strings of seconds ("1200s"), as the API takes them. The picture
isn't needed: only the sound is sent (CONTENT_LAYERS), and each part is asked
of the half-price Flex tier first (SERVICE_TIER). The model thinks as little as it can (THINKING): its thoughts
add nothing to a transcript, and at the model's default level it has
answered a part full of speech with nothing.

A part the API can't answer for now (HTTP 429 short of the day's limit, or
5xx: "high demand") is asked again after a wait (RETRY_WAITS). When the day's
requests are used up (HTTP 429, "per day"), or the API is still busy after
the last wait, Unavailable: the parts already answered are kept by the caller
(done, keep), and the rest are asked for on a later run.

A part answered with nothing at all (a part with no speech is answered
"[no speech]") was paid for, and the same request, at temperature 0, tends
to be answered the same: it's asked again once (EMPTY_TRIES), then FALLBACK
is asked for it once. A part the fallback answers with nothing too, or
refuses, fails the try (Empty), as any error does: the parts already answered
are kept, and the part is asked for again on a later try. So a try pays for
at most three answers of nothing, all for one part (EMPTY_TRIES and the
fallback's one).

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

Gemini has written a whole meeting that wasn't the recording's: three tries at Biddeford's School Committee
of 2026-10-28 gave three meetings, with three roll calls, none of them its minutes'. So once every part is
answered, the five minutes of the transcript with the most words (CHECK_SECONDS) are asked for again, and the
transcript is kept only if at least CHECK_AGREE of the answer's runs of three words are in it, within a part's
length of the piece (consistent()); where they aren't, the next busiest five minutes are asked for, and the
transcript is kept if either agrees (CHECK_PIECES). Asked again, the same recordings' transcripts agreed at 0.36
or more in 163 checks over 34 meetings (27 hours; the least, a meeting of poor microphones and crosstalk), and the
Biddeford transcripts at 0.05 or less. A transcript that fails is a failed try (Inconsistent), and its kept parts
are dropped, so the next try asks for the whole video afresh. A transcript too short to tell by (CHECK_WORDS), an
answer too short (CHECK_TRIGRAMS), or a piece Gemini refuses or can't answer doesn't hold the transcript back;
an answer of no speech, for five minutes the transcript has words in, is taken as disagreeing. The check reads at
most two pieces, so one invented part of a meeting otherwise right can pass, and so can a transcript of another
meeting of the same board, which shares its opening's words: another meeting's busiest piece agreed at up to 0.61.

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
# Seconds to wait for an answer: Flex aims to answer within 15 minutes (SERVICE_TIER).
TIMEOUT = 960
# Seconds to wait before asking for a part again.
RETRY_WAITS = (30, 120, 300)
# Only the recording's sound is sent: the picture adds nothing to a transcript, and its frames, even at FPS, were a
# fifth of each part's input tokens. Asked of 3 meetings' parts, transcripts from the sound alone agreed with those
# from the whole video as those did with each other.
CONTENT_LAYERS = ["audio"]
# Each part is asked first of Gemini's Flex tier, at half the standard price, answered in minutes rather than
# seconds. Flex sheds requests when Google is busy (HTTP 503 or 429): a part shed FLEX_TRIES times is asked of the
# standard tier for its remaining tries, at once, so a busy day costs more rather than leaving transcripts
# waiting. A shed isn't paid for, and isn't counted against the day's requests (gate()); one past TIMEOUT counts as
# a shed. A 429 is a shed only where it says Google is busy (SHED): another (a limit on requests a minute) is waited
# out as before.
SERVICE_TIER = "flex"
FLEX_TRIES = 2
SHED = re.compile(r"high demand|overloaded|capacity|flex", re.I)
RETRY_STATUS = {429, 500, 502, 503, 504}
# The most times a request answered with nothing (HTTP 2xx, no text), which is paid for, is sent: once, and once
# again. Then Empty.
EMPTY_TRIES = 2
NO_SPEECH = "[no speech]"
# Asked for a part the model's filters refuse: its filters refused none of the parts gemini-3.8-flash did, where
# tried (South Kingstown's 2026-10-26, 0:40:00-1:00:00).
FALLBACK = "gemini-3.6-flash"
# The piece asked for again to check the transcript is Gemini's (consistent()): its length; the fewest runs of three
# words its answer must have to tell by; and the least share of them the transcript must have.
CHECK_SECONDS = 5 * 60
CHECK_TRIGRAMS = 100
CHECK_AGREE = 0.25
# The fewest words the transcript's busiest piece must have for it to be asked for again: fewer can't tell.
CHECK_WORDS = 150
# The most pieces asked for again: a second only where the first doesn't agree.
CHECK_PIECES = 2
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
# A line's time as stamp() writes it, for the words of a transcript without its times (trigrams()).
LINE_TIME = re.compile(r"^\[[\d:]+\] ", re.M)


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
             "processing": {"type": "static", "start_offset": f"{start}s", "end_offset": f"{end}s", "fps": FPS,
                            "content_layers": CONTENT_LAYERS}},
            {"type": "text", "text": prompt},
        ],
        "generation_config": {"max_output_tokens": MAX_OUTPUT_TOKENS, "temperature": 0, "thinking_level": THINKING},
        "service_tier": SERVICE_TIER,
    }


def output_text(response: dict) -> str:
    """The text of a completed interaction's output."""
    if response.get("status") not in (None, "completed"):
        raise TranscribeError(f"Gemini didn't finish the transcript ({response.get('status')})")
    texts = [c.get("text", "") for step in response.get("steps") or [] if step.get("type") == "model_output"
             for c in step.get("content") or [] if c.get("type") == "text"]
    return "\n".join(texts)


def seconds_of(m: re.Match) -> int:
    """A LINE's time in seconds: [h:mm:ss], or [m:ss] with the minutes past 59."""
    if m.group(3):
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return int(m.group(1)) * 60 + int(m.group(2))


def paragraphs(text: str, start: int, end: int) -> list[tuple[float, str]]:
    """The part's paragraphs, each with its time in the whole recording. A time the model gave from the start of
    the part, not of the recording, is moved to the recording's; a line without a time joins the paragraph
    before it, and a time inside a line starts a paragraph."""
    found = []
    for line in INLINE.sub(r"\n\1", text).splitlines():
        m = LINE.match(line)
        if m:
            found.append([seconds_of(m), m.group(4).strip()])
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


class Inconsistent(TranscribeError):
    """Asked again for a piece of the video, Gemini wrote little of what its transcript has there: one of the two
    isn't the recording's (consistent())."""


class Blocked(FetchError):
    """Gemini's filters refused this part of the video (HTTP 400, "blocked"): asking again won't help."""


class Empty(TranscribeError):
    """Gemini answered this part with nothing, EMPTY_TRIES times (or as many as ask() was given), each one paid for."""


def ask(post, body: dict, key: str, sleep=time.sleep, gate=None, paid=None,
        empty_tries: int = EMPTY_TRIES) -> tuple[dict, str]:
    """One part's interaction and its text, asked again after a wait while the API is busy, or once it's answered
    with nothing (up to empty_tries answers with nothing, each paid for, then Empty).
    gate() is called before each request is sent, and raises Unavailable to send none; paid(model, interaction)
    after each one answered (HTTP 2xx), which is paid for, even with nothing in it, its "service_tier" the tier that
    answered it. A request of the Flex tier shed FLEX_TRIES times (SERVICE_TIER) is asked of the standard tier at
    once, for the tries left."""
    shed, was_shed, empties = 0, False, 0
    waits = iter((*RETRY_WAITS, None))
    while True:
        wait = next(waits)
        # A request Flex shed wasn't paid for: asking again isn't another of the day's requests.
        if gate and not was_shed:
            gate()
        was_shed = False
        flex = body.get("service_tier") == "flex"
        try:
            response = post(API, json=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                            timeout=TIMEOUT)
        except Exception as e:  # requests' errors
            error = FetchError(f"Gemini: {e}")
            if flex and "timed out" in str(e).lower():
                shed += 1
        else:
            if response.status_code < 400:
                data = response.json()
                if paid:
                    tier = data.get("service_tier") or body.get("service_tier", "standard")
                    paid(body["model"], {**data, "service_tier": tier})
                text = output_text(data)
                if text.strip():
                    return data, text
                error = Empty("Gemini answered a part with nothing")
                empties += 1
                if empties >= empty_tries:
                    raise error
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
                if flex and (response.status_code == 503 or (response.status_code == 429 and SHED.search(response.text))):
                    shed += 1
                    was_shed = True
        if flex and shed >= FLEX_TRIES and wait is not None:
            # Shed again: the standard tier, now, for the tries left.
            body = {**body, "service_tier": "standard"}
            continue
        if wait is None:
            if isinstance(error, FetchError) and error.status in RETRY_STATUS:
                raise Unavailable(error.args[0], error.status)
            raise error
        sleep(wait)


def piece(post, video_id: str, start: int, end: int, title: str, date: str, key: str, model: str, sleep,
          usage: dict, gate=None, paid=None, vocabulary: str = "") -> list[str]:
    """A part's paragraphs, "[h:mm:ss] ..." a line, adding its tokens to usage. A part the model's filters refuse,
    or it answers with nothing (Empty), is asked of FALLBACK, once where it was answered with nothing. One both
    refuse is asked for in halves, down to MIN_PIECE, and a piece still refused is a GAP at its start; one either
    answers with nothing raises Empty."""
    data = empty = None
    try:
        data, text = ask(post, request(video_id, start, end, title, date, model, vocabulary), key, sleep, gate, paid)
    except Blocked:
        pass
    except Empty as e:
        empty = e
    if data is None and model != FALLBACK:
        try:
            data, text = ask(post, request(video_id, start, end, title, date, FALLBACK, vocabulary), key, sleep,
                             gate, paid, empty_tries=1 if empty else EMPTY_TRIES)
            usage["fallback_requests"] = usage.get("fallback_requests", 0) + 1
        except Blocked:
            pass
    if data is None and empty:
        # Answered with nothing, then refused by the fallback: not asked for in halves, each paid for again.
        raise empty
    if data is None:
        if end - start <= MIN_PIECE:
            return [f"[{stamp(start)}] {GAP}"]
        middle = start + (end - start) // 2
        return (piece(post, video_id, start, middle, title, date, key, model, sleep, usage, gate, paid, vocabulary)
                + piece(post, video_id, middle, end, title, date, key, model, sleep, usage, gate, paid, vocabulary))
    counted(usage, data)
    return [f"[{stamp(t)}] {words}" for t, words in paragraphs(text, start, end)]


def counted(usage: dict, data: dict) -> None:
    """Add an answered request's tokens to usage (output_tokens counts the model's thoughts, as they're billed)."""
    used = data.get("usage") or {}
    usage["requests"] += 1
    usage["input_tokens"] += used.get("total_input_tokens", 0)
    usage["output_tokens"] += used.get("total_output_tokens", 0) + used.get("total_thought_tokens", 0)


def trigrams(text: str) -> set[tuple[str, ...]]:
    """The text's runs of three words, in lowercase, without punctuation or times."""
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)*", LINE_TIME.sub("", text).replace("’", "'").lower())
    return {tuple(words[i:i + 3]) for i in range(len(words) - 2)}


def timed(lines: list[str]) -> list[tuple[int, str]]:
    """The transcript's paragraphs with their times in seconds, without a GAP."""
    return [(seconds_of(m), m.group(4)) for line in lines if (m := LINE.match(line)) and not m.group(4).endswith(GAP)]


def busiest(lines: list[str], start: int, seconds: int, span: int = CHECK_SECONDS) -> list[tuple[int, int]]:
    """The span seconds of the video from start, aligned to it, whose paragraphs have the most words, by their
    times, most first: those with CHECK_WORDS, none overlapping. A last one shorter than MIN_LAST_PART, which the
    API has no frame for, is moved back."""
    words: dict[int, int] = {}
    for at, said in timed(lines):
        if start <= at < seconds:
            window = start + (at - start) // span * span
            words[window] = words.get(window, 0) + len(said.split())
    out = []
    for at in sorted((w for w in words if words[w] >= CHECK_WORDS), key=lambda w: (-words[w], w)):
        end = min(at + span, seconds)
        out.append((max(start, end - max(span, MIN_LAST_PART)) if end - at < MIN_LAST_PART else at, end))
    return out


def agreement(post, video_id: str, lines: list[str], piece: tuple[int, int], title: str, date: str, key: str,
              model: str, sleep, usage: dict, clip: int, gate=None, paid=None) -> float | None:
    """The share of the runs of three words (trigrams()) in Gemini's answer for a piece of the video, asked again,
    that the transcript has within a part's length (clip) of it: the opening's pledge and roll call, said at every
    meeting of a board, can't vouch for a piece an hour on. An answer of no speech where the transcript has words
    is 0. None where it can't tell: an answer with fewer than CHECK_TRIGRAMS runs, or none at all (Gemini's filters
    refuse the piece, it answers nothing, or with an error asking again won't mend). Unavailable and NotPublic are
    raised, as for a part: the transcript waits for a later run, its parts kept."""
    try:
        data, text = ask(post, request(video_id, *piece, title, date, model), key, sleep, gate, paid)
    except (Unavailable, NotPublic):
        raise
    except (FetchError, TranscribeError):
        return None
    counted(usage, data)
    said = paragraphs(text, *piece)
    if not said:
        return 0.0
    again = trigrams(" ".join(words for _, words in said))
    if len(again) < CHECK_TRIGRAMS:
        return None
    near = " ".join(words for at, words in timed(lines) if piece[0] - clip <= at < piece[1] + clip)
    return len(again & trigrams(near)) / len(again)


def consistent(post, video_id: str, lines: list[str], start: int, seconds: int, title: str, date: str, key: str,
               model: str, sleep, usage: dict, clip: int = CLIP_SECONDS, gate=None, paid=None) -> float | None:
    """Whether Gemini, asked again for the transcript's busiest pieces (busiest()), writes them alike: the
    agreement() of the first piece that reaches CHECK_AGREE, of up to CHECK_PIECES asked; the least of them where
    none does; None where none could tell, with no request where the transcript has no piece with CHECK_WORDS. A
    second piece is asked for only where the first doesn't agree, so one answer that isn't the recording's doesn't
    throw a transcript away."""
    found = []
    for piece in busiest(lines, start, seconds)[:CHECK_PIECES]:
        agree = agreement(post, video_id, lines, piece, title, date, key, model, sleep, usage, clip, gate, paid)
        if agree is not None and agree >= CHECK_AGREE:
            return agree
        if agree is not None:
            found.append(agree)
    return min(found) if found else None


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
    the prompt (VOCABULARY), or empty. Once every part is answered, the transcript is checked against a piece of it
    asked for again (consistent()): one that fails raises Inconsistent, its kept parts dropped (keep() given none)."""
    if not done or done.get("model") != model or done.get("clip") != clip:
        done = {"model": model, "clip": clip, "parts": {}}
    done.pop("usage", None)
    usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0}
    for at, end in parts(start, seconds, clip):
        # A part kept with a gap is asked for again: the filters, or FALLBACK, may let it through now.
        if str(at) in done["parts"] and not any(line.endswith(GAP) for line in done["parts"][str(at)]):
            continue
        done["parts"][str(at)] = piece(post, video_id, at, end, title, date, key, model, sleep, usage, gate, paid,
                                       vocabulary)
        keep(done)
    lines = [line for at in sorted(done["parts"], key=int) for line in done["parts"][at]]
    if not lines:
        raise TranscribeError("Gemini heard nothing in the recording")
    if all(line.endswith(GAP) for line in lines):
        raise TranscribeError("Gemini declined every part of the recording")
    agree = consistent(post, video_id, lines, start, seconds, title, date, key, model, sleep, usage, clip, gate, paid)
    if agree is not None and agree < CHECK_AGREE:
        keep({"model": model, "clip": clip, "parts": {}})
        raise Inconsistent(f"asked again for a piece of the video, Gemini wrote little of its transcript there "
                           f"({agree:.0%} of its runs of three words): the transcript isn't kept")
    return "".join(line + "\n" for line in lines), usage
