"""How an upcoming meeting's agenda says to comment in writing or remotely (summarize.COMMENT_LABELS, as the fact check
leaves it: factcheck.comment_shown()), as its page says it: a short sentence in the line under its date
(site/templates/speak_line.html), and the same in "How to take part" (site/templates/written_comment.html)."""
from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from pipeline.factcheck import EMAIL


def deadline_passed(day: str, at: str | None, built_at: datetime, timezone: str) -> bool:
    """Whether a deadline (day: YYYY-MM-DD, at: HH:MM, or None for the end of the day) has passed at built_at, both read
    in the town's time zone."""
    zone = ZoneInfo(timezone)
    ends = datetime.combine(date.fromisoformat(day), time.fromisoformat(at) if at else time.max, zone)
    return ends <= (built_at if built_at.tzinfo else built_at.replace(tzinfo=zone))


def passed(comment: dict | None, built_at: datetime, timezone: str) -> bool:
    """Whether the agenda gave a deadline for written comment that's already past when the site is built: the page then
    gives no instructions for written comment at all, the board's standing ones included (they'd be past too)."""
    due = (comment or {}).get("deadline_date")
    return bool(due and deadline_passed(due, comment.get("deadline_time"), built_at, timezone))


def for_page(comment: dict | None, built_at: datetime, timezone: str) -> dict | None:
    """What the page says of how to comment: {"due": YYYY-MM-DD or None, "at": HH:MM or None, "send_to": an address or
    None, "email": whether send_to is an email address, "remote": whether the agenda takes remote comment}; None where
    there's nothing to say. A deadline already past when the site is built (it's built again each day) isn't given as an
    instruction, nor where to send what was due by it: a reader would take it for one still to meet."""
    if not comment:
        return None
    due, at, send_to = comment.get("deadline_date"), comment.get("deadline_time"), comment.get("send_to")
    if due and deadline_passed(due, at, built_at, timezone):
        due = at = send_to = None
    out = {"due": due, "at": at if due else None, "send_to": send_to or None,
           "email": bool(send_to and EMAIL.fullmatch(send_to)), "remote": bool(comment.get("remote"))}
    return out if out["due"] or out["send_to"] or out["remote"] else None
