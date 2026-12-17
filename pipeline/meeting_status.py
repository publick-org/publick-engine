"""Whether a meeting is still on, for everything that names a meeting as one to come to.

A meeting is still on unless its listing calls it off (cancelled or postponed), the town took it off its own
listing (listed false), or Publick's correction of the listing says it most likely won't take place (doubtful;
[[meetings.corrections]]). Its page says which, in its flags (site/templates/macros.html,
meeting_flags), and flags() gives the same words. A board's next meeting, the meetings calendar file's events, a
meeting's share card, and the search's answer to when a board meets next all go by still_on(), so none of them names
a meeting as coming up that its own page says is off.
"""

from __future__ import annotations

from pipeline.i18n import _, pgettext

# A meeting's status (fetch_meetings.py) that means it won't take place on its date. Not "rescheduled": a listing
# can say it of the meeting moved away or of the day it moved to (pipeline/civicplus.py), so its page's flag says it.
CALLED_OFF = ("cancelled", "postponed")
# Who keeps a schedule a meeting is listed on, rather than a city listing (meeting_flags's "Removed from the ... schedule").
SCHEDULES = ("drive", "schedule")


def called_off(m: dict) -> bool:
    """Whether the meeting's listing says it won't take place on its date."""
    return m.get("status", "scheduled") in CALLED_OFF


def removed(m: dict) -> bool:
    """Whether the town took the meeting off its own listing."""
    return not m.get("listed", True)


def doubtful(m: dict) -> bool:
    """Whether Publick's correction of the town's listing says the meeting most likely won't take place."""
    return bool((m.get("correction") or {}).get("doubtful"))


def still_on(m: dict) -> bool:
    """Whether the meeting is still on: not called off, still on the town's listing, and not doubtful."""
    return not (called_off(m) or removed(m) or doubtful(m))


def flags(m: dict) -> list[str]:
    """What the meeting's page says of its state, in the site's language, as its flags do (meeting_flags): its status
    other than scheduled ("Cancelled"), "May not take place" for a doubtful one, and where it was removed from."""
    out = []
    status = m.get("status", "scheduled")
    if status != "scheduled":
        words = {"cancelled": pgettext("meeting", "Cancelled"), "postponed": pgettext("meeting", "Postponed"),
                 "rescheduled": pgettext("meeting", "Rescheduled")}
        out.append(words.get(status, status.capitalize()))
    if doubtful(m) and not removed(m) and status == "scheduled":
        out.append(pgettext("meeting", "May not take place"))
    if removed(m):
        if m.get("source") in SCHEDULES:
            # Translators: %(source)s is who keeps the schedule, such as a school district's name.
            out.append(_("Removed from the %(source)s schedule") % {"source": m.get("source_name") or ""})
        else:
            # Translators: %(listing)s is where the city lists meetings, such as "city's meeting portal".
            out.append(_("Removed from %(listing)s") % {"listing": m.get("listing") or _("city calendar")})
    return out
