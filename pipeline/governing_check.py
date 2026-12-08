"""Whether a town's governing body is a board its meetings are listed under, and which board name is one.

The home page's lists lead with the main boards' meetings (home_happened.lead_rank()), the governing body's
first: [meetings] governing_body, "City Council" when it isn't set. It's matched to the meetings' board names
word for word (meeting_names.words()), so a town whose listings call it something else ("Board of Selectmen"
for "Select Board", "Town Council" where the default is assumed) has no lead meeting, and nothing fails.

check() looks at the town's meetings listed in the last WINDOW_DAYS days (and those to come): the governing
body matches when one of them is under its name. When none is, it names the CLOSEST boards most like a
governing body: first those whose names are one of the general terms for one (GOVERNING_TERMS: a council, a
select board, a board of aldermen, a town meeting...), then those most like the name by its spelling. A town
with no meetings in the window isn't checked: there's nothing to match.

Each fetching run keeps the result in the town's run record (network.py, run.json, "governing_body"), and the
daily alert lists a town whose governing body matches none, as a cause of its own (alerts.py,
"governing_body_unmatched"). So it's one pass over the town's own meetings, in its own run.

clear_governing_body() is the same rule the other way, for a new town (pipeline/new_town.py): the one board
name in its listings that is a governing body, by those terms alone, or None when there's none or more than one.

    python -m pipeline.governing_check --root NETWORK [--towns a,b] [--today 2026-12-07]
"""

from __future__ import annotations

import argparse
import difflib
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pipeline.meeting_names import KIND_SUFFIX, SPECIAL_MEETING_OF, words

# The engine's governing body where [meetings] governing_body isn't set (build_site.main_boards()).
DEFAULT = "City Council"
# Days of meetings looked at, back from today; and the boards named when none matches.
WINDOW_DAYS = 90
CLOSEST = 3

# Names a governing body goes by, in general terms, as meeting_names.words() writes them, after a town's name
# and "City of" are taken off the front and the kind of meeting off the end. The executive or legislative
# board first; a town meeting only where there's none of those, as a town's select board leads where it has
# both.
GOVERNING_TERMS = (frozenset({
    "council", "city council", "town council", "common council", "legislative council", "borough council",
    "board of aldermen", "board of mayor and aldermen", "mayor and board of aldermen", "board of alderpersons",
    "select board", "selectboard", "board of selectmen", "selectmen", "board of selectpersons",
    "board of commissioners", "city commission", "town commission", "board of supervisors", "village board",
    "board of trustees", "village board of trustees", "board of burgesses", "board of directors of the city",
}), frozenset({"town meeting", "representative town meeting", "annual town meeting", "special town meeting"}))
# The words taken off a name's front before it's compared ("Special Meeting of the", "City of").
FRONT = ("the ", "special ", "regular ", "annual ", "city of ", "town of ", "village of ", "the ")
# What's left of a town meeting's name once its kind of meeting is taken off: it keeps "meeting".
TOWN_MEETING = ("town", "representative town", "annual town", "special town")


def core(name: str, town: str = "") -> str:
    """A board name as GOVERNING_TERMS write it: 'Special Meeting of the Bangor City Council Workshop' ->
    'city council'. A name that is only a kind of meeting ("Town Meeting") keeps it."""
    out = words(SPECIAL_MEETING_OF.sub("", name.strip())).strip()
    for front in (*FRONT, words(town).strip() + " " if town else None):
        if front and out.startswith(front) and out != front.strip():
            out = out[len(front):]
    cut = words(KIND_SUFFIX.sub("", out)).strip()
    return cut if cut and cut not in TOWN_MEETING else out


def tier(name: str, town: str = "") -> int | None:
    """0 for a name that is a governing body's executive or legislature (a council, a select board), 1 for a
    town meeting, None for any other board."""
    c = core(name, town)
    return next((i for i, terms in enumerate(GOVERNING_TERMS) if c in terms), None)


def clear_governing_body(names: Counter, town: str = "") -> str | None:
    """The one governing body among a town's board names (names: how many meetings or documents each has),
    by GOVERNING_TERMS: a name of the first tier, or a town meeting where there's none. Spellings of one
    body ("City Council", "City Council Workshop", "Bangor City Council") are one; its plainest spelling,
    then its most listed, is the answer. None when no name is one, or more than one body is."""
    for t in range(len(GOVERNING_TERMS)):
        found: dict[str, list[str]] = {}
        for name in names:
            if tier(name, town) == t:
                found.setdefault(core(name, town), []).append(name)
        if len(found) > 1:
            return None
        if found:
            spellings = next(iter(found.values()))
            return min(spellings, key=lambda n: (words(n).strip() != core(n, town), -names[n], n))
    return None


def closest(name: str, boards: Counter, town: str = "", most: int = CLOSEST) -> list[dict]:
    """The boards most like a governing body called name: those GOVERNING_TERMS names first (the first tier
    first), then by spelling, most like name first. [{"board", "meetings"}]."""
    target = words(name).strip()

    def rank(board: str) -> tuple:
        t = tier(board, town)
        likeness = difflib.SequenceMatcher(None, target, words(board).strip()).ratio()
        return (t if t is not None else len(GOVERNING_TERMS), -likeness, -boards[board], board)

    return [{"board": b, "meetings": boards[b]} for b in sorted(boards, key=rank)[:most]]


def check(config: dict, meetings, today: date, days: int = WINDOW_DAYS) -> dict | None:
    """Whether the town's governing body is a board among its meetings listed since `days` before today:
    {"governing_body", "configured" (set in [meetings], or the default), "since", "boards" (how many boards
    have meetings then), "matched", "closest" (closest(), when it isn't matched)}. None without meetings then."""
    named = (config.get("meetings") or {}).get("governing_body")
    governing = named or DEFAULT
    since = (today - timedelta(days=days)).isoformat()
    boards = Counter(m["body"] for m in meetings
                     if m.get("date", "") >= since and m.get("listed", True) and m.get("body"))
    if not boards:
        return None
    matched = any(words(b) == words(governing) for b in boards)
    town = (config.get("town") or {}).get("name", "")
    return {"governing_body": governing, "configured": bool(named), "since": since, "boards": len(boards),
            "matched": matched, "closest": [] if matched else closest(governing, boards, town)}


def town_check(config: dict, data_dir: Path, today: date | None = None) -> dict | None:
    """check() for a town's meetings as saved (listings.read(): one listing a meeting), today in its time."""
    from pipeline import listings
    today = today or datetime.now(ZoneInfo(config["site"]["timezone"])).date()
    meetings, _ = listings.read(data_dir)
    return check(config, meetings.values(), today)


def main() -> int:
    from pipeline import alerts, network
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("."), help="the network repository")
    parser.add_argument("--towns", help="comma-separated town folders (default: every town)")
    parser.add_argument("--today", type=date.fromisoformat, help="look back from this day (default: today)")
    args = parser.parse_args()
    root = args.root.resolve()
    names = args.towns.split(",") if args.towns else network.town_dirs(root)
    unmatched = 0
    for name in names:
        result = town_check(network.town_config(root, name), root / network.TOWNS / name / "data", args.today)
        text = alerts.governing_text(result)
        unmatched += bool(text)
        print(f"{name}: " + (text or ("not checked: no meetings listed" if result is None else
                                      f"{result['governing_body']} matches")))
    print(f"{len(names) - unmatched} of {len(names)} towns match.")
    return 1 if unmatched else 0


if __name__ == "__main__":
    sys.exit(main())
