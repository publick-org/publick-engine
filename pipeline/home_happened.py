"""The home page's "What happened": the meetings held lately that have a summary from their minutes or their
recording, by meeting date, newest first, and one line naming the others held since, which have neither yet.

A meeting with a recording is summarized from it the next day (pipeline/recordings.py), and from its minutes when
they're posted, a few weeks later: its row says which (the meeting's preview_from), and the same row changes when
the minutes come. Every list here is built from the town's own meetings."""

from datetime import date, timedelta

from markupsafe import Markup, escape

from pipeline.absences import NOT_HELD
from pipeline.meeting_names import words

# The rows cover this many days back, and at least MIN_ROWS meetings within OLDEST days; at most MAX_ROWS, the rest
# counted, for a town with many recorded boards, whose lines are shown in full.
DAYS = 14
MIN_ROWS = 3
OLDEST = 60
MAX_ROWS = 10
# The meetings with neither summary that the "Also met" line names; the rest it counts.
NAMED = 3


def lead_rank(m: dict, main: list[str]) -> tuple[int, int]:
    """Which meetings lead the home page's lists: the main boards' (build_site.main_boards(), the governing body
    first, in that order), then those with something to read (an agenda summary, a public hearing), then the rest.
    The main boards are matched by name ([meetings] governing_body, "City Council" by default, and the school
    boards' usual names): a town whose governing body has another name and isn't set in its config has no lead."""
    main_words = [words(b) for b in main]
    body = words(m["body_en"])
    if body in main_words:
        return 0, main_words.index(body)
    return (1 if m.get("preview") or m.get("public_hearing") else 2), 0


def held(m: dict) -> bool:
    """A meeting that took place: still on the city's listing, not cancelled, postponed or moved to another day
    (absences.NOT_HELD), and not one Publick has found most likely wrong."""
    return (m["status"] not in NOT_HELD and m.get("listed", True)
            and not (m.get("correction") or {}).get("doubtful"))


def minutes_to_come(m: dict) -> bool:
    """Whether a meeting's minutes are still to come: the site reads its board's minutes, and none are posted or
    linked yet (absences.minutes_gap())."""
    return (m.get("minutes_gap") or {}).get("reason") == "not_posted"


def list_markup(items: list, list_text) -> Markup:
    """A list in a sentence ("a, b, and c", build_site.list_text()) of items that may be markup, such as links: the
    rest are escaped."""
    return Markup(list_text([escape(i) for i in items]))


def summarized(m: dict) -> bool:
    """A meeting whose list line is from its minutes or its recording (build_site.line_and_source())."""
    return bool(m.get("preview_line")) and m.get("preview_from") in ("minutes", "recording")


def what_happened(past: list[dict], today: date, main: list[str], minutes: bool = True) -> dict:
    """The rows and the "Also met" line, from the meetings before today (newest first, as build_site lists them).
    {"rows": the summarized meetings of the last DAYS days, at least MIN_ROWS of them (within OLDEST days) and at
    most MAX_ROWS; "cut": how many more of them there were; "since": the date the line
    counts from, the oldest row's, or the oldest of those it names when that's more than DAYS ago; "named": up to NAMED of the meetings held since then
    with no recording found and, for a town whose minutes are collected (minutes), none to come yet
    (minutes_to_come), the ones that lead (lead_rank), then the newest; "more": how many others}."""
    meetings = [m for m in past if held(m)]
    with_summary = [m for m in meetings if summarized(m)]
    start = (today - timedelta(days=DAYS)).isoformat()
    rows = [m for m in with_summary if m["date"] >= start]
    if len(rows) < MIN_ROWS:
        oldest = (today - timedelta(days=OLDEST)).isoformat()
        rows = [m for m in with_summary if m["date"] >= oldest][:MIN_ROWS]
    cut = len(rows[MAX_ROWS:])
    rows = rows[:MAX_ROWS]
    # Neither summary, and nothing to make one from yet: no recording found, and the minutes still to come (or not
    # collected at all, for a town that reads none).
    others = [m for m in meetings if m["date"] >= start and not summarized(m) and not m.get("minutes_doc")
              and not m.get("recordings") and not m.get("transcript_doc") and (minutes_to_come(m) or not minutes)]
    # Since the oldest row; for a town whose rows reach further back (its minutes come weeks late), since the oldest
    # of these, which stays on the last DAYS. A meeting's own date either way, so the page changes only when a
    # meeting enters or leaves the window.
    oldest = min((m["date"] for m in rows), default=None)
    since = oldest if oldest and oldest >= start else min((m["date"] for m in others), default=start)
    others = [m for m in others if m["date"] >= since]
    others.sort(key=lambda m: m["date"], reverse=True)
    others.sort(key=lambda m: lead_rank(m, main))
    return {"rows": rows, "cut": cut, "since": since, "named": others[:NAMED], "more": len(others[NAMED:])}
