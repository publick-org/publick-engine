"""A meeting's changes since it was first posted (its "history", pipeline/fetch_meetings.py), as the pages say them in
a few words: the newest under an upcoming meeting's date, and a revised agenda on its row in a list of meetings
(site/templates/latest_change.html)."""

# The changes said in a few words under the date. A change of status or listing isn't: the page's flag already says
# it ("Cancelled", "Removed from the city calendar"), in the same place and color. A change of title isn't news.
SHORT = ("agenda", "minutes", "date", "start_time", "location_name", "address")


def newest_first(history: list[dict] | None) -> list[dict]:
    """A meeting's changes, the newest first. Each "at" is an ISO time in the town's time zone, as it was recorded."""
    return sorted(history or [], key=lambda h: h.get("at") or "", reverse=True)


def latest(history: list[dict] | None) -> dict | None:
    """The meeting's newest change, where it's one said in a few words (SHORT) and says what it changed to; none where
    the newest is another kind (a cancellation, say), so an older change never reads as the latest."""
    changes = newest_first(history)
    if not changes:
        return None
    h = changes[0]
    if h.get("field") not in SHORT or (h["field"] in ("date", "start_time") and not h.get("new")):
        return None
    return {**h, "day": (h.get("at") or "")[:10]}


def agenda_revised(history: list[dict] | None) -> str | None:
    """The day (YYYY-MM-DD) its newest revised agenda was found, if it has one."""
    return next(((h.get("at") or "")[:10] or None for h in newest_first(history) if h.get("field") == "agenda"), None)
