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
APPOINTED = re.compile(r"(?i)\b(?:re)?appoint")


def boards(meetings: list[dict]) -> list[str]:
    """The town's boards, as the city writes their names, longest first, so "City Council Finance Committee" is found
    before "City Council"."""
    names = {m.get("body_en") or m["body"] for m in meetings}
    return sorted(names, key=lambda b: (-len(words(b)), b))


def named(text: str, own: str, town_boards: list[str]) -> str | None:
    """The board a decision's words send its item to, of the town's boards other than the one deciding (own), or None."""
    if not text or APPOINTED.search(text):
        return None
    for pattern in (RECOMMENDED, REFERRED):
        m = pattern.search(text)
        if not m:
            continue
        rest = words(m["rest"])
        found = next((b for b in town_boards if b != own and rest.startswith(words(b))), None)
        if not found and pattern is RECOMMENDED:
            found = next((b for b in town_boards if b != own and (" to the" + words(b) in rest or " to" + words(b) in rest)), None)
        if found:
            return found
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
