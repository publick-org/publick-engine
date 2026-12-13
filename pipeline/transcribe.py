"""A meeting's recording as text: its audio saved, and transcribed by Whisper.

The audio is read from the recording's own address (an HLS stream or a video
file) by ffmpeg, and saved as Opus, one channel at 16 kHz (what Whisper reads)
and 24 kbps: about 45 MB for a four-hour meeting, where the station's own
audio stream is five times that.

The transcript is made by faster-whisper's small.en model, int8 on the CPU,
with its voice detection on (the minutes of silence before a meeting and
during a recess give nothing), a beam of 1, and each part of the meeting read
without the text before it (condition_on_previous_text off, which keeps one
misheard passage from repeating). On four CPUs it runs at about five times
real time: Lowell's City Council of 2026-09-22, 4 h 14 min, in 48 minutes. A
whole meeting read at once took 14 GB and was stopped for memory, so it's
read CHUNK_SECONDS at a time.

Where the meeting has an agenda, Whisper is given the streets and names it
gives as its hotwords (pipeline/vocabulary.py), at most HOTWORD_TOKENS of
them: "41 Heard Street" was written for 41 Hurd Street, "Pataka Boulevard"
for Pawtucket Boulevard. They're given to every 30-second window it reads.
(initial_prompt wouldn't do: with condition_on_previous_text off, it's given
only to a chunk's first window.) With hotwords, Whisper sometimes leaves
passages out: given a Concord Planning Board agenda's twelve terms, it wrote
687 of the 1,683 words of the meeting's first ten minutes. So each chunk is
read twice, without and with them, and its transcript is the one with them
unless it has fewer than KEEP of the other's words, or far more (MORE). That
takes over twice as long (PROMPTED_SPEED); a recording that would take
longer than a whole run that way is read once, without them
(fetch_recordings.py).

On 7 recorded meetings with an agenda and minutes (6.4 hours), the addresses
the agenda gives another way fell from 12 of 65 to 1 of 67, and the agenda
names the minutes also give that the transcript wrote right rose from 52% to
70%; 2 of the 15 chunks were the ones without hotwords, and the transcripts
kept 99% of the words. Given another meeting's agenda, Whisper wrote none of
its 99 terms in 2.75 hours; ten minutes of silence, noise and a tone gave no
words with hotwords or without.

The transcript is plain text, a paragraph a line, each starting with where it
is in the recording ("[1:02:03] ..."), for the summary to be written from and
checked against (pipeline/summarize.py) and, later, for a decision to link its
moment in the recording.

faster-whisper and its model are needed only by the step that transcribes
(requirements-recordings.txt); nothing else imports them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

MODEL = "small.en"
# The model's repository and the revision of it Whisper reads: pinned, so every run (and the container image, whose
# Dockerfile reads these two) has the same model, not whatever the repository holds that day.
MODEL_REPO = "Systran/faster-whisper-small.en"
MODEL_REVISION = "d1d751a5f8271d482d14ca55d9e2deeebbae577f"
COMPUTE_TYPE = "int8"
SAMPLE_RATE = 16000
CHUNK_SECONDS = 30 * 60
# How much faster than real time the step is counted on to transcribe, erring slow, for what a run
# can take on (pipeline/fetch_recordings.py): measured at 4.6 to 5.3 on four CPUs at first, and at 7.1
# to 14.3 on the Recordings runs of 2026-10-30 to 2026-11-02 (ten recordings of 32 minutes to 3.3 hours).
SPEED = 6.0
# The same for a recording given hotwords, whose every chunk is read twice (transcribe()): with them, at 76% to 84%
# of the speed without, measured on three meetings of 0.8 to 1.4 hours and a clip whose windows fell back to
# higher temperatures. Erring slow: 2.2, where the two reads took 2.2 to 2.6 times one.
PROMPTED_SPEED = 2.2
# The most of the agenda's terms Whisper is given, in its tokens: faster-whisper keeps at most 223 (half its
# 448), cutting the rest off mid-word.
HOTWORD_TOKENS = 200
# A chunk's transcript with hotwords is kept only if it has at least KEEP of the words of the one without them, and
# no more than MORE of them and EXTRA words: one that left passages out, or wrote words over and over (the
# agenda's, into music or crosstalk), isn't.
KEEP, MORE, EXTRA = 0.85, 1.3, 10
# A paragraph of the transcript ends at a pause this long, or once it runs this long.
PAUSE_SECONDS = 2.0
PARAGRAPH_SECONDS = 60.0
# How long ffmpeg may take to read a recording, at most: a four-hour meeting's audio took 7.6 minutes.
DOWNLOAD_TIMEOUT = 90 * 60


class TranscribeError(RuntimeError):
    pass


def audio_command(media: dict, out: Path, user_agent: str) -> list[str]:
    """The ffmpeg command that saves a recording's audio (media: its "url", and any "headers" the
    platform needs) as Opus at out."""
    # A header's value on one line: ffmpeg would take a line break as another header.
    headers = "".join(f"{k}: {' '.join(str(v).splitlines())}\r\n" for k, v in (media.get("headers") or {}).items())
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-user_agent", user_agent, *(["-headers", headers] if headers else []),
            "-i", media["url"], "-vn", "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(out)]


def save_audio(media: dict, out: Path, user_agent: str, timeout: float = DOWNLOAD_TIMEOUT) -> None:
    try:
        done = subprocess.run(audio_command(media, out, user_agent), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise TranscribeError(f"the audio took more than {timeout // 60:.0f} minutes to read") from e
    if done.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        said = done.stderr.strip()
        if media.get("keep", True) is False:
            # A signed address of a recording that isn't published (a Zoom stream): not in the error, which the
            # run's status and log show.
            said = said.replace(media["url"], "<the stream>").replace(media["url"].split("?")[0], "<the stream>")
        raise TranscribeError(f"ffmpeg couldn't read the audio: {said[-500:] or done.returncode}")


def duration(path: Path) -> float:
    """The audio's length in seconds, as ffprobe reads it."""
    done = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                          capture_output=True, text=True)
    try:
        return float(json.loads(done.stdout)["format"]["duration"])
    except (ValueError, KeyError) as e:
        raise TranscribeError(f"ffprobe couldn't read the audio's length: {done.stderr.strip()[-300:]}") from e


def samples(path: Path, start: float, seconds: float):
    """seconds of the audio from start, as Whisper reads it: one channel at SAMPLE_RATE, as float32."""
    import numpy as np
    done = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", str(start), "-t", str(seconds),
                           "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
                          capture_output=True)
    if done.returncode != 0:
        raise TranscribeError(f"ffmpeg couldn't read the audio at {start:.0f}s: {done.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(done.stdout, np.int16).astype(np.float32) / 32768.0


def whisper_threads(env=None) -> int:
    """The threads Whisper may use: WHISPER_THREADS if set, else 0 (faster-whisper's own default: 4, or
    OMP_NUM_THREADS). Set it where a job is given a share of a larger machine's cores. A value that isn't a count
    is a mistake in the job's setup, which stops the run (ValueError) rather than failing each recording."""
    value = (os.environ if env is None else env).get("WHISPER_THREADS", "").strip()
    if not value:
        return 0
    try:
        threads = int(value, 10)
    except ValueError:
        threads = -1
    if threads < 0 or not value.isascii():
        raise ValueError(f"WHISPER_THREADS is a number of threads, not {value!r}")
    return threads


def load_model(name: str = MODEL, threads: int | None = None):
    from faster_whisper import WhisperModel
    threads = whisper_threads() if threads is None else threads
    return WhisperModel(MODEL_REPO if name == MODEL else name, device="cpu", compute_type=COMPUTE_TYPE,
                        cpu_threads=threads, revision=MODEL_REVISION if name == MODEL else None)


def hotwords(model, agenda: str) -> str:
    """The agenda's streets and names (pipeline/vocabulary.py) as Whisper's hotwords, as many as fit in
    HOTWORD_TOKENS of its tokenizer's; empty without an agenda."""
    if not agenda:
        return ""
    from pipeline import vocabulary
    tokenizer = getattr(model, "hf_tokenizer", None)
    # As faster-whisper counts them, without the tokenizer's own start and end.
    count = ((lambda term: len(tokenizer.encode(" " + term, add_special_tokens=False).ids)) if tokenizer
             else (lambda term: len(term) // 3 + 1))
    return vocabulary.phrase(agenda, HOTWORD_TOKENS, count)


def segments(model, audio, start: float, hot: str = "") -> list[tuple[float, float, str]]:
    """One chunk's segments, (start, end, text), with their times in the whole recording. With hotwords, a window
    Whisper reads again at a higher temperature is sampled once, not five times (best_of): its five took a third
    longer on a chunk whose windows fell back, and such a reading is the one most likely to be left for the chunk
    without them."""
    found, _ = model.transcribe(audio, language="en", beam_size=1, vad_filter=True, condition_on_previous_text=False,
                                **({"hotwords": hot, "best_of": 1} if hot else {}))
    return [(start + s.start, start + s.end, s.text.strip()) for s in found if s.text.strip()]


def words(found: list[tuple[float, float, str]]) -> int:
    """The words in a chunk's segments."""
    return sum(len(text.split()) for _, _, text in found)


def transcribe(model, path: Path, length: float | None = None, chunk: float = CHUNK_SECONDS,
               read=None, hot: str = "", chunks: dict | None = None) -> list[tuple[float, float, str]]:
    """The audio's segments, (start, end, text), with their times in the whole recording, read chunk
    seconds at a time. Given hotwords (hot), each chunk is read without them and with them, and kept with them
    unless that has fewer than KEEP of the words without, or more than MORE of them and EXTRA; chunks, if given, counts the chunks kept each way ("hotwords",
    "without")."""
    length = duration(path) if length is None else length
    read = read or samples
    out = []
    start = 0.0
    while start < length:
        audio = read(path, start, chunk)
        if len(audio):
            plain = segments(model, audio, start)
            if hot:
                prompted = segments(model, audio, start, hot)
                kept = ("hotwords" if KEEP * words(plain) <= words(prompted) <= MORE * words(plain) + EXTRA
                        else "without")
                if chunks is not None:
                    chunks[kept] = chunks.get(kept, 0) + 1
                out += prompted if kept == "hotwords" else plain
            else:
                out += plain
        start += chunk
    return out


def stamp(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def paragraphs(segments: list[tuple[float, float, str]], pause: float = PAUSE_SECONDS,
               longest: float = PARAGRAPH_SECONDS) -> list[tuple[float, str]]:
    """The segments joined into paragraphs: a new one at a pause, or once one runs longest seconds."""
    out, start, end, words = [], None, None, []
    for s_start, s_end, text in segments:
        if words and (s_start - end >= pause or s_end - start > longest):
            out.append((start, " ".join(words)))
            words = []
        if not words:
            start = s_start
        words.append(text)
        end = s_end
    if words:
        out.append((start, " ".join(words)))
    return out


def text(segments: list[tuple[float, float, str]]) -> str:
    """The transcript as it's saved: a paragraph a line, each with its time in the recording."""
    return "".join(f"[{stamp(start)}] {words}\n" for start, words in paragraphs(segments))


TIME = re.compile(r"^\[[\d:]+\] ", re.M)


def untimed(transcript: str) -> str:
    """The transcript without each paragraph's time: what was said, as a summary's quotes copy it."""
    return TIME.sub("", transcript)


def word_count(transcript: str) -> int:
    """The words said, without each paragraph's time."""
    return len(untimed(transcript).split())


def run(model, media: dict, folder: Path, name: str, user_agent: str, clock=time.monotonic, agenda: str = "") -> dict:
    """Save a recording's audio under folder as <name>.ogg and transcribe it to <name>.txt, with the streets and
    names of the meeting's agendas (agenda, their text) as hotwords where it has any. Returns the audio's length,
    how long each part took, and, given hotwords, how many chunks were kept with them and without."""
    started = clock()
    audio = folder / f"{name}.ogg"
    save_audio(media, audio, user_agent)
    read_at = clock()
    length = duration(audio)
    hot, chunks = hotwords(model, agenda), {}
    said = text(transcribe(model, audio, length, hot=hot, chunks=chunks))
    if not said.strip():
        raise TranscribeError("Whisper heard nothing in the recording")
    (folder / f"{name}.txt").write_text(said, encoding="utf-8")
    return {"seconds": round(length), "download_seconds": round(read_at - started),
            "transcribe_seconds": round(clock() - read_at), **({"hotword_chunks": chunks} if hot else {})}
