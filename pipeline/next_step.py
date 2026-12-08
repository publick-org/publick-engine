"""Where a decision sends its item next, as the minutes say it: "Recommended that the City Council accept…" goes next to
the City Council, "Referred to the Finance Committee…" to the Finance Committee. The home page's row shows it under
the meeting's line, plain: "→ Next: City Council" (site/templates/also_at.html).

Only a board of the town's own is named (its meetings' boards, matched as the site matches names: meeting_names
.words()), and only where the decision's own words put it right after "recommended (that) (the)", "referred
(it) to (the)", or, in a recommendation, after "to (the)" ("Recommended … favorably to the City Council"). Nothing is
guessed: a recommendation that names no board ("Recommended final passage of R-26-080") says nothing. An
appointment to a board ("Recommended Jane Doe as an appointee to the Conservation Commission") isn't where an item
goes, and isn't read.
"""

from __future__ import annotations

import re

from pipeline.meeting_names import words

RECOMMENDED = re.compile(r"(?i)\brecommend(?:ed|s|ing)?\s+(?:that\s+)?(?:the\s+)?(?P<rest>.*)")
REFERRED = re.compile(r"(?i)\b(?:referred|forwarded)\s+(?:it\s+|them\s+)?(?:back\s+)?to\s+(?:the\s+)?(?P<rest>.*)")
# A person put forward for a seat, which isn't where an item goes: "Recommended Jane Doe to the Select Board",
# "as a Cemetery Trustee alternate", "a term ending…", "membership".
APPOINTED = re.compile(r"(?i)\b(?:re)?appoint|\bnominat|\bmembership\b|\bterms?\s+(?:ending|expiring)\b"
                       r"|\bas\s+an?\s+(?:\w+\s+){0,3}(?:member|alternate|trustee|appointee|representative)\b")
PERSON = re.compile(r"\b[Rr]ecommend(?:ed|s|ing)?\s+(?:[A-Z][a-z'’.-]+\s+){1,3}(?:to|as|for)\s")
# A recommendation voted down or not made: "Voted not to recommend", "Failed, 0-6, to recommend".
NOT_MADE = re.compile(r"(?i)\b(?:not|failed|declined|refused)\b[^.]{0,20}\brecommend|^\W*failed\b")
# What can follow a board's name where it's where the item goes, in words() (without punctuation): the end, a vote
# count, or the next words of the sentence ("for a vote", "that it adopt", "by unanimous vote").
AFTER = re.compile(r"^(?:$|(?:for|that|by|on|with|and|as|at|in|to|\d+)\b)")


def boards(meetings: list[dict]) -> list[str]:
    """The town's boards, as the city writes their names, longest first, so "City Council Finance Committee" is found
    before "City Council"."""
    names = {m.get("body_en") or m["body"] for m in meetings}
    return sorted(names, key=lambda b: (-len(words(b)), b))


def _at_start(rest: str, town_boards: list[str]) -> str | None:
    """The board whose name the words begin with, the longest that fits."""
    return next((b for b in town_boards if rest.startswith(words(b))), None)


def _after_to(rest: str, town_boards: list[str]) -> str | None:
    """The board named first after "to (the)" in the words, where its name ends the phrase (AFTER): "favorably to the
    City Council by unanimous vote", not "to the Planning Board budget line"."""
    found = []
    for b in town_boards:
        name = words(b)
        for lead in (" to the" + name, " to" + name):
            at = rest.find(lead)
            while at >= 0:
                if AFTER.match(rest[at + len(lead):].strip()):
                    found.append((at, -len(name), b))
                    break
                at = rest.find(lead, at + 1)
    return min(found)[2] if found else None


def named(text: str, own: str, town_boards: list[str]) -> str | None:
    """The board a decision's words send its item to, of the town's boards other than the one deciding (own), or None."""
    if not text or APPOINTED.search(text) or PERSON.search(text) or NOT_MADE.search(text):
        return None
    for pattern in (RECOMMENDED, REFERRED):
        m = pattern.search(text)
        if not m:
            continue
        rest = words(m["rest"])
        found = _at_start(rest, town_boards)
        if not found and pattern is RECOMMENDED:
            found = _after_to(rest, town_boards)
        if found:
            # The board deciding isn't where its item goes, and a shorter name inside its own isn't either.
            return None if found == own else found
    return None


def attach(meetings: list[dict]) -> None:
    """Give each meeting its home page row's "→ Next" (m["next_board"]): the board, by its name in this language, that
    the row's decision sends its item to. The row's decision is the one whose "Also at" the row shows
    (threads.attach()'s m["also_index"]), or where it shows none, the meeting's first decision that names a board, its
    main ones first. None where the minutes don't say."""
    town_boards = boards(meetings)
    shown_name = {m.get("body_en") or m["body"]: m["body"] for m in meetings}
    for m in meetings:
        m["next_board"] = None
        english = (m.get("minutes_en") or {})
        texts = english.get("decisions") or [] if english.get("is_minutes") is not False else []
        shown = (m.get("minutes_summary") or {}).get("decisions") or []
        if not texts or len(shown) != len(texts):
            continue
        own = m.get("body_en") or m["body"]
        if m.get("also_index") is not None:
            order = [m["also_index"]]
        else:
            order = sorted(range(len(texts)), key=lambda i: getattr(shown[i], "main", None) is not True)
        for i in order:
            found = named(str(texts[i]), own, town_boards)
            if found:
                m["next_board"] = shown_name.get(found, found)
                break
