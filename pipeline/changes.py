"""A meeting's changes since it was first posted (its "history", pipeline/fetch_meetings.py), as the pages say them in
a few words under an upcoming meeting's date (site/templates/latest_change.html)."""

# The changes said in a few words under the date. A change of status or listing isn't: the page's flag already says
# it ("Cancelled", "Removed from the city calendar"), in the same place and color. A change of title isn't news.
SHORT = ("agenda", "minutes", "date", "start_time", "location_name", "address")


# Of the changes one fetch finds, which share their time, the one said first: its status or listing (the page's flag
# says it), then a move, a new start time or place, then a revised agenda or minutes, which a move often brings.
FIRST = ("status", "listed", "date", "start_time", "location_name", "address", "agenda", "minutes")


def newest_first(history: list[dict] | None) -> list[dict]:
    """A meeting's changes, the newest first. Each "at" is an ISO time in the town's time zone, as it was recorded;
    the changes one fetch found share it, and are put in FIRST's order, then the last recorded first."""
    rank = {field: len(FIRST) - i for i, field in enumerate(FIRST)}
    order = sorted(enumerate(history or []), reverse=True,
                   key=lambda ih: (ih[1].get("at") or "", rank.get(ih[1].get("field"), 0), ih[0]))
    return [h for _, h in order]


def latest(history: list[dict] | None) -> dict | None:
    """The meeting's newest change, where it's one said in a few words (SHORT) and says what it changed to; none where
    the newest is another kind (a cancellation, say), so an older change never reads as the latest."""
    changes = newest_first(history)
    if not changes:
        return None
    h = changes[0]
    if h.get("field") not in SHORT or (h["field"] not in ("agenda", "minutes") and not h.get("new")):
        return None
    return {**h, "day": (h.get("at") or "")[:10]}
