"""A meeting's agenda as a vocabulary for its recording's transcriber: the streets and names it gives.

A recording's transcript mishears the proper nouns a meeting is about more than any other words: "41 Heard
Street" for 41 Hurd Street, "Pataka Boulevard" for Pawtucket Boulevard, a councilor's name spelled three ways.
The meeting's agenda, posted before it, has most of them spelled right. So each transcriber is given them:
Whisper as its hotwords (pipeline/transcribe.py), Gemini in its prompt (pipeline/gemini.py).

The words come from each meeting's own agendas, as the recording's summary is checked against them
(summarize.meeting_agendas(): each agenda's own text layer, not a model's reading of a scan), so there's no list
to keep for a town. First the streets its addresses name, in the agenda's order ("Hurd Street", as
factcheck.ADDRESS reads an address, each once, its type in full, as it's said); then the names the agenda gives
(translate.names(): capitalized words that aren't ordinary English words, and any after a title), most often
named first, since a name given many times is the more likely to be said. A name that's part of a street already
given isn't given again, nor what's no one's name (NOT_TERMS: how to join the meeting remotely, the months), nor
anything from a text layer too garbled to spell from (english()). The list stops at a limit the transcriber sets
(phrase()), a whole term at a time, the streets in up to half of it, so an agenda of many addresses still gives
its names.

Only the first MAX_CHARS of the agendas are read: an agenda posted with its packet can run to hundreds of
pages, and its first pages hold what the meeting takes up.

On 7 meetings Whisper transcribed that have an agenda and minutes (6.4 hours), the agenda names the minutes
also give that the transcript wrote right rose from 52% to 70% with them as hotwords, and the addresses the
agenda gives another way fell from 12 of 65 to 1 of 67. On 9 meetings Gemini transcribed from YouTube (8.8
hours), with them in its prompt, the names rose from 58% to 65%, and the addresses fell from 2 of 56 to 1 of
54. Given another meeting's agenda instead, neither wrote any of its terms (99 and 36) that wasn't said.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from pathlib import Path

from pipeline import factcheck, translate
from pipeline.streets import FULL_NAMES, street_key

# The agendas' text read for their words, at most: the first pages, where the items are. Each agenda is cut to it as
# it's read, before they're joined.
MAX_CHARS = 200_000
# A line is read for addresses this much at a time: factcheck.ADDRESS takes time growing with the square of a run of
# numbers with no street after them ("1 - 2 - 3 ..."), as a packet's list of parcels can be.
LINE_CHARS = 1000
# A name this short is more likely an abbreviation than a name ("Rd", "PC"); one this long, words run together
# ("Thisinformationconfirms"), as some PDFs' text layers have them.
MIN_NAME, MAX_NAME = 3, 20
# Below this share of an agenda's lowercase words of four letters or more being English words (translate.is_word()),
# its text layer is too garbled to spell from ("Councit", "Presivent"), and it gives no terms. The 245 agendas of
# 2026-09 to 2026-12 with at least 50 such words were at 0.70 and above, but for three such layers (0.42 to 0.62).
LEAST_ENGLISH = 0.65
# Capitalized words agendas give that are no one's name and no place the meeting is about: how to join it remotely
# (with the cities of Zoom's dial-in numbers), the carriers it's shown on, a letter's closing, and the calendar's.
NOT_TERMS = frozenset("""zoom passcode webinar youtube facebook livestream verizon comcast xfinity microsoft teams
    google website respectfully sincerely upcoming nonpublic memo esq corp inc llc chicago houston tacoma york san jose
    washington germantown january february march april may june july august september october november december
    monday tuesday wednesday thursday friday saturday sunday""".split())
# A word that's a name, its parts joined by hyphens or apostrophes ("Sanchez-Parkinson", "O'Brien").
CAPITALIZED = re.compile(r"[A-Za-z][\w'’]*(?:-[A-Za-z][\w'’]*)*")
# An address just after a time is the meeting's ("6:30 PM Meeting Place"), not one it's about.
AFTER_TIME = re.compile(r"\d:\d\d\s*$")
TIME_WORDS = {"am", "pm", "a.m.", "p.m."}


def street(match: re.Match) -> tuple[str, str] | None:
    """The street an address names (factcheck.ADDRESS's match): its key (streets.street_key()), and its name as
    said, the agenda's words for it with a word in capitals written as a name and its type in full: "HEYWOOD ST"
    is "Heywood Street". None for what isn't a street's name: a word that doesn't start with a capital ("ish ean
    Avenue"), or a time's ("6:30 PM Meeting Place")."""
    words = match.group(2).split()
    if not words or any(not w[0].isupper() for w in words) or words[0].lower() in TIME_WORDS:
        return None
    words = [w.capitalize() if w.isupper() else w for w in words]
    kind = match.group(3).rstrip(".")
    key = street_key(" ".join([*words, kind])) or " ".join([*words, kind]).upper()
    return key, " ".join([*words, FULL_NAMES.get(key.split()[-1], kind)])


def english(text: str) -> bool:
    """Whether the agenda's text layer reads as English (LEAST_ENGLISH), or has too few words to tell."""
    found = re.findall(r"\b[a-z]{4,}\b", text)
    return len(found) < 50 or sum(translate.is_word(w) for w in found) >= LEAST_ENGLISH * len(found)


def is_name(word: str, names: set[str]) -> bool:
    """Whether a word translate.names() found is a name to give: not too short or too long, not one of NOT_TERMS,
    and not two words run together ("ErinSpencer"; "McCallum" and "DeLuca" are names)."""
    if not MIN_NAME <= len(word) <= MAX_NAME or word.lower() in NOT_TERMS or word not in names:
        return False
    return not re.search(r"[a-z]{3}[A-Z]", word)


def parts(text: str) -> tuple[list[str], list[str]]:
    """The agenda's streets, in its order, and its names, most often given first, each once; none for an agenda
    whose text layer is garbled (english())."""
    text = unicodedata.normalize("NFKC", text[:MAX_CHARS])
    if not english(text):
        return [], []
    streets, seen = [], set()
    for line in text.splitlines():
        for at in range(0, len(line), LINE_CHARS):
            piece = line[at:at + LINE_CHARS]
            for m in factcheck.ADDRESS.finditer(piece):
                found = street(m)
                if found and found[0] not in seen and not AFTER_TIME.search(piece[:m.start()]):
                    seen.add(found[0])
                    streets.append(found[1])
    in_streets = {w.lower() for s in streets for w in s.split()}
    found = translate.names(text)
    counts = Counter(w for w in CAPITALIZED.findall(text) if is_name(w, found))
    names = []
    for name, _ in counts.most_common():
        # A name in capitals, which translate.names() gives only after a title ("MR. CARUSO"), as a name.
        written = name.title() if name.isupper() else name
        if written.lower() not in in_streets and written not in names:
            names.append(written)
    return streets, names


def terms(text: str) -> list[str]:
    """The agenda's streets, then its names (parts())."""
    streets, names = parts(text)
    return streets + names


def phrase(text: str, limit: int, count=len) -> str:
    """The agenda's terms (parts()) as a list, "Hurd Street, Pawtucket Boulevard, Rourke", as many whole terms as
    fit in limit, as count measures a term with the comma after it (its characters, or a transcriber's tokens):
    its streets in up to half of it, then its names, then more of its streets if there's room, so an agenda of
    many addresses still gives its names. Empty where the agenda gives none."""
    streets, names = parts(text)
    taken, used = set(), 0

    def take(terms: list[str], room: int) -> None:
        nonlocal used
        for term in terms:
            size = count(term + ",")
            if term in taken:
                continue
            if used + size > room:
                break
            taken.add(term)
            used += size

    take(streets, limit // 2)
    take(names, limit)
    take(streets, limit)
    return ", ".join(t for t in streets + names if t in taken)


def agenda_text(data_dir: Path | None, meeting: dict | None) -> str:
    """The text of the meeting's agendas that have a saved record, as its recording's summary is checked against
    (summarize.meeting_agendas(): each record's plain_text, its PDF's own text layer), each cut to MAX_CHARS; empty
    for a meeting with none, or no meeting. A record that can't be read, or isn't one, is left out: the recording
    is transcribed without it, as it was before agendas were given."""
    if not data_dir or not meeting:
        return ""
    from pipeline import summarize
    texts = []
    try:
        records = summarize.Records(data_dir)
        for sha in summarize.meeting_agendas(data_dir, meeting, records):
            try:
                record = records.get(sha)
            except (OSError, ValueError):
                continue
            text = record.get("plain_text") if isinstance(record, dict) else None
            if isinstance(text, str) and text:
                texts.append(text[:MAX_CHARS])
    except (KeyError, TypeError, AttributeError, OSError, ValueError):
        # A meeting's agendas listed unlike any other (no sha256): its recording is transcribed without them.
        pass
    return "\n".join(texts)
