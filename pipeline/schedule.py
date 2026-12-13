"""Parser for a page that lists a board's meeting dates for the year.

Some boards publish their schedule as a plain list: Malden Public Schools' School
Committee Meetings page lists "Monday, October 5, 2026", "Monday, November 9,
2026" and so on, every year's dates under each other, with a meeting's agenda
posted elsewhere (Malden's Agenda Center) when it's ready. A date may be
written "November 9, 2026", "11/9/26" or "11-9-2026", and followed by the board's name
where the page lists more than one board.

An Apptegy page (South Portland School Department's School Board Meeting Agenda page) holds its
content in a script's JSON (pipeline/apptegy.py), which reading the page without its scripts leaves
out. A page whose own text has no dates is read as that content instead: each content node's HTML,
not the rest of the JSON, which has dates of its own (when the page was published and last edited).
A page whose own text has dates is read as it is, so a page that shows its content in its HTML too
isn't read twice.
"""

from __future__ import annotations

import html
import re

from pipeline import apptegy, dates
from pipeline.meeting_names import find_board

SOURCE = "schedule"


def apptegy_content(page: str) -> str:
    """An Apptegy page's content (apptegy.structure): each content node's HTML, in order, one line each;
    '' for any other page."""
    tree = apptegy.structure(page)
    parts, stack = [], [tree] if tree is not None else []
    while stack:
        node = stack.pop()
        content = node.get("content")
        if isinstance(content, dict) and isinstance(content.get("html"), str):
            parts.append(content["html"])
        children = node.get("nodes")
        if isinstance(children, list):
            stack.extend(child for child in reversed(children) if isinstance(child, dict))
    return "\n".join(parts)


def page_text(page: str) -> str:
    """The page's words, without its scripts and styles."""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S | re.I)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def text_dates(text: str) -> list[tuple[str, str]]:
    """(date, the words after it up to the next date) for every date in the text (pipeline/dates.py).
    Not "11-11-26": on a page, figures with dashes and a two-digit year are as often something else."""
    found = dates.find_dates(text, short_dashed_years=False)
    out = []
    for i, dated in enumerate(found):
        end = found[i + 1].start if i + 1 < len(found) else min(len(text), dated.end + 80)
        out.append((dated.day.isoformat(), text[dated.end:end].strip(" -–—,")))
    return out


def parse_dates(page: str) -> list[tuple[str, str]]:
    """(date, the words after it up to the next date) for every date on the page; a page whose own text
    has none, its Apptegy content's (apptegy_content)."""
    return text_dates(page_text(page)) or text_dates(page_text(apptegy_content(page)))


def board_dates(page: str, settings: dict) -> list[tuple[str, str]]:
    """(date, board) for every date on the page that is a board's meeting, past and upcoming: the one board in
    `body`, or the board `names` finds in the words after the date."""
    found = []
    for day, words in parse_dates(page):
        body = settings.get("body") or find_board(words, [], settings.get("names", {}))
        if body:
            found.append((day, body))
    return found


def meetings(page: str, settings: dict, today: str, ahead: str) -> list[dict]:
    """The page's upcoming meetings, from today to `ahead`, as records for pipeline.fetch_meetings."""
    found = {}
    for day, body in board_dates(page, settings):
        if max(today, settings.get("since", today)) <= day <= ahead:
            key = f"{SOURCE}-{re.sub(r'[^a-z0-9]+', '-', body.lower()).strip('-')}-{day}"
            found[key] = {
                "id": key, "source": SOURCE, "source_url": settings["url"], "source_name": settings["source_name"],
                "date": day, "start_time": None, "end_time": None, "body": body, "title": f"{body} Meeting",
                "status": "scheduled", "special": False,
            }
    return list(found.values())


def check(config: dict) -> None:
    """A town's [schedule_meetings] table, checked when its config is loaded."""
    settings = config.get("schedule_meetings")
    if settings is None:
        return
    where = f"[schedule_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("url", "source_name") if not settings.get(key)]
    if missing or not (settings.get("body") or isinstance(settings.get("names"), dict)):
        raise SystemExit(f"{where} needs url, source_name, and the board: body, or names mapping the names after "
                         "each date to boards.")
