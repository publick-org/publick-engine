"""The "For reporters" page (/meetings/reporters/): the coming week's agenda items worth a look, picked by rules
from each agenda's summary, and how to cite and reuse what the site publishes.

An item is picked when the agenda's summary (its English, as the fact check leaves it) shows it is:
- "amount": for a dollar amount at or above the town's own threshold (amount_threshold()): the smallest of the
  largest tenth of the amounts on the town's agendas in the past year. A town with fewer than MIN_AMOUNTS amounts
  in that year has no threshold, and no item is picked for its amount: there's no fixed dollar figure, so the
  rule fits a small town and a city alike, each from its own data;
- "hearing": a public hearing held at the meeting;
- "zoning": zoning, a special permit, a variance, or a site plan;
- "continued": continued (carried over, postponed) from an earlier meeting.
An item the agenda puts off to a later meeting isn't taken up at this one, and isn't picked.

A meeting whose agenda was revised after it was first posted (its history records a new agenda) says so, with a
link to its page's "Changes since posting". Which items a revision added or changed isn't recorded, so items
aren't picked for it.

No new text is written: each item is the agenda summary's own, as its meeting's page shows it, in the page's
language where its translation has it.
"""

import math
import re
from datetime import date, timedelta

URL = "/meetings/reporters/"
TEMPLATE = "reporters.html"
# The past this many days' agendas give the town's amounts.
AMOUNT_DAYS = 365
# The share of the year's amounts at the top that are picked, and the fewest amounts a threshold is taken from.
TOP_SHARE = 0.1
MIN_AMOUNTS = 20
# The days the page looks ahead: today and the six after it, the meetings page's "this week".
WEEK_DAYS = 7

# "$2,250,000", "$536.60", "$1.2 million", "$1.2M", "$500K".
AMOUNT = re.compile(r"\$\s?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?:[\s-]*(million|billion|thousand|mil)\b|([KMB])\b)?", re.I)
SCALE = {"thousand": 1_000, "k": 1_000, "million": 1_000_000, "mil": 1_000_000, "m": 1_000_000, "billion": 1_000_000_000,
         "b": 1_000_000_000}
PUBLIC_HEARING = re.compile(r"\bpublic hearing", re.I)
# An item the agenda puts off to a later meeting, in its own words ("moved to January 12, 2027"), read only where the
# agenda's summary doesn't say what happens to the item: the same words as build_site.has_public_hearing's.
PUT_OFF = re.compile(r"(?i)\b(?:moved|continued|postponed|deferred|rescheduled|tabled)\s+(?:to|until)\b")
# Zoning and permits (the words several states use: special or conditional use permits, special exceptions,
# subdivisions); not a board's name ("appointment to the Zoning Board of Appeals", "the Board of Zoning Appeals",
# "the Planning and Zoning Committee", "the Zoning Hearing Board"), nor a budget's variance.
ZONING = re.compile(r"(?i)\b(?:(?<!board of )(?<!planning and )(?<!planning & )(?<!planning, )zoning\b"
                    r"(?!\s+(?:board|commission|committee|hearing\s+board|appeals|administrator|officer|enforcement\s+officer"
                    r"|(?:and|&)\s+planning\s+(?:board|commission|committee)|(?:and|&)\s+building\s+committee))"
                    r"|rezon\w*|special\s+permits?|(?:special|conditional)\s+use\s+permits?|special\s+exceptions?"
                    r"|(?<!budget )(?<!budgetary )(?<!revenue )(?<!expense )(?<!expenditure )variances?\b(?!\s+(?:report|analysis))"
                    r"|site\s+plans?\b|subdivisions?\b)")
CONTINUED_FROM = re.compile(r"(?i)\b(?:continued|cont\.|carried\s+over|postponed|deferred|tabled|rescheduled)\s+from\b")
# The order reasons are shown in.
REASONS = ("amount", "hearing", "zoning", "continued")


def amounts(text: str) -> list[float]:
    """The dollar amounts a text gives, in dollars."""
    found = []
    for number, word, letter in AMOUNT.findall(text):
        value = float(number.replace(",", "")) * SCALE.get((word or letter).lower(), 1)
        if value > 0:
            found.append(value)
    return found


def english_items(m: dict) -> list[str]:
    return (m.get("preview_en") or {}).get("items") or []


def amount_threshold(meetings: list[dict], today: date) -> tuple[float | None, int]:
    """The town's threshold for a large amount, and how many amounts it was taken from: the smallest of the largest
    TOP_SHARE of the dollar amounts in the agenda items of its meetings in the AMOUNT_DAYS before today. None, with
    fewer than MIN_AMOUNTS amounts, for no amount rule."""
    since = (today - timedelta(days=AMOUNT_DAYS)).isoformat()
    found = sorted(a for m in meetings if since <= m["date"] < today.isoformat()
                   for item in english_items(m) for a in amounts(item))
    if len(found) < MIN_AMOUNTS:
        return None, len(found)
    return found[len(found) - math.ceil(len(found) * TOP_SHARE)], len(found)


def item_reasons(item: str, action: str | None, threshold: float | None) -> list[str]:
    """Why an agenda item (its English, and what its agenda says happens to it) is picked, in REASONS's order;
    none for an item put off to a later meeting: one whose action is "continued", or, where the action isn't
    known, whose words say it's moved. As on the meeting's page (build_site.has_public_hearing), a known action
    is trusted over the item's words."""
    known = action not in (None, "unstated")
    if action == "continued" or (not known and PUT_OFF.search(item)):
        return []
    reasons = []
    if threshold is not None and any(a >= threshold for a in amounts(item)):
        reasons.append("amount")
    if action == "hearing" or (not known and PUBLIC_HEARING.search(item)):
        reasons.append("hearing")
    if ZONING.search(item):
        reasons.append("zoning")
    if CONTINUED_FROM.search(item):
        reasons.append("continued")
    return reasons


def revised(m: dict) -> str | None:
    """When the meeting's latest agenda replaced an earlier one, as its history records, or None."""
    return max((h["at"] for h in m.get("history", []) if h.get("field") == "agenda"), default=None)


def picks(m: dict, threshold: float | None) -> list[dict]:
    """A meeting's agenda items picked, in the agenda's order: each {"text", "english", "reasons"}. The text is the
    item in the page's language, from the summary its meeting's page shows, where that's a translation with the
    same items; else the English (english: True, which on an English page is the page's language)."""
    english = english_items(m)
    actions = (m.get("preview_en") or {}).get("item_actions") or []
    if len(actions) != len(english):
        actions = [None] * len(english)
    shown = (m.get("preview") or {}).get("items") or []
    translated = len(shown) == len(english) and not (m.get("preview") or {}).get("english")
    out = []
    for i, (item, action) in enumerate(zip(english, actions)):
        reasons = item_reasons(item, action, threshold)
        if reasons:
            out.append({"text": shown[i] if translated else item, "english": not translated, "reasons": reasons})
    return out


def week(meetings: dict, today: date, threshold: float | None) -> dict:
    """The coming week's meetings, for the page: "picked", each meeting with items picked or a revised agenda
    ({"meeting", "entries", "revised"}); and how many of the week's meetings have an agenda, and a summary of one,
    for the page to say why none are listed."""
    end = (today + timedelta(days=WEEK_DAYS)).isoformat()
    # Only meetings taking place as listed: not cancelled, postponed or moved to another day, taken off the
    # city's calendar, or said by a correction to be in doubt ([[meetings.corrections]] doubtful).
    this_week = [m for m in meetings["all"] if today.isoformat() <= m["date"] < end
                 and m.get("status", "scheduled") == "scheduled" and m.get("listed", True)
                 and not (m.get("correction") or {}).get("doubtful")]
    picked = []
    for m in this_week:
        items, when = picks(m, threshold), revised(m) if m.get("agenda") else None
        if items or when:
            picked.append({"meeting": m, "entries": items, "revised": when})
    return {"picked": picked, "start": today.isoformat(), "end": (today + timedelta(days=WEEK_DAYS - 1)).isoformat(),
            "with_agenda": sum(bool(m.get("agenda")) for m in this_week),
            "summarized": sum(m.get("preview_en") is not None for m in this_week if m.get("agenda"))}


def shown(config: dict) -> bool:
    """Whether the town has the page: it collects agendas and summarizes them (build_site.build_language's
    documents, and a summary model), as its items come from the summaries."""
    return bool(config.get("summaries", {}).get("model"))


def page(pages) -> None:
    """Render the page for one language (build_site.LanguagePages)."""
    threshold, counted = amount_threshold(pages.meetings["all"], pages.today)
    # What it lists moves with the days, as the meetings page's week does (build_site.DAILY_PAGES): its sitemap date
    # is the build's, though its bytes change only when a meeting enters or leaves the week.
    pages.render(TEMPLATE, URL, lastmod=pages.today.isoformat(),
                 reporters={**week(pages.meetings, pages.today, threshold), "threshold": threshold,
                            "threshold_text": None if threshold is None else f"${threshold:,.0f}" if threshold == int(threshold)
                            else f"${threshold:,.2f}",
                            "amounts_counted": counted, "amount_days": AMOUNT_DAYS})
