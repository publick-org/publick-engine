"""The public hearings an agenda holds at its meeting, for the line under an upcoming meeting's date that says a
resident can speak there (site/templates/speak_line.html), and for build_site.has_public_hearing()."""
import re

PUBLIC_HEARING = re.compile(r"\bpublic hearing", re.I)
# A meeting or a date as "moved to" names it: "December 8, 2026", "the Dec. 15 meeting", "12/15", "2026-12-15",
# "Monday's meeting", "the next meeting", "a later date". Not "the stabilization fund": money is moved to a fund too.
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d"
WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
MOVED_TO = (rf"moved\s+to\s+(?:the\s+|a\s+|an\s+)?(?:{MONTH}|\d{{1,2}}/\d{{1,2}}\b|\d{{4}}-\d{{2}}-\d{{2}}\b|{WEEKDAY}"
            r"|(?:next|later|following|future|another|subsequent)\b|(?:regular\s+|special\s+)?meeting\b)")
# An item that says it's put off to another meeting: "moved to December 8, 2026" (the agenda prompt's words,
# summarize.ITEM_LABELS), "continued to", "postponed until".
PUT_OFF = re.compile(rf"(?i)\b(?:{MOVED_TO}|(?:continued|postponed|deferred|rescheduled|tabled)\s+(?:to|until)\b)")
# The words an item's phrase starts with that the line already says ("Public hearings on ..."), in each language
# a page is written in: the English the model writes, and its Spanish translation.
LEAD_IN = re.compile(r"(?i)^\s*(?:(?:continued\s+)?public\s+hearings?\s*(?:on|for|regarding|about|to\s+consider|:|-|–)?"
                     r"|(?:continuaci[oó]n\s+de\s+la\s+)?audiencias?\s+p[uú]blicas?\s*"
                     r"(?:sobre|acerca\s+de|para\s+considerar|para|de\s+la|del|de|:|-|–)?)\s*")
# The longest a hearing's name is shown: the line stays a few words on a phone.
NAME_CHARS = 60


def actions_known(preview: dict) -> bool:
    """Whether an agenda's items say what happens to each at the meeting (factcheck.shown()'s "item_actions")."""
    items, actions = preview.get("items") or [], preview.get("item_actions") or []
    return bool(items) and len(actions) == len(items) and any(a != "unstated" for a in actions)


def put_off(item: str, action: str) -> bool:
    """Whether an item is put off to a later meeting: given "continued", or saying it's moved."""
    return action == "continued" or bool(PUT_OFF.search(item))


def held(item: str, action: str) -> bool:
    """Whether an item is a public hearing held at the meeting: given "hearing", or naming a public hearing and not
    put off to a later meeting ("Public hearing on shopping cart regulations, moved to December 8, 2026" isn't)."""
    return action == "hearing" or (not put_off(item, action) and bool(PUBLIC_HEARING.search(item)))


def held_items(preview: dict | None) -> list[int]:
    """The places in an agenda's items (its English summary, as the fact check leaves it) of the public hearings held
    at the meeting, in the agenda's order. Where the items don't say what happens to them, those that name a public
    hearing and don't say they're moved."""
    if not preview:
        return []
    items, actions = preview.get("items") or [], preview.get("item_actions") or []
    if not actions_known(preview):
        actions = ["unstated"] * len(items)
    return [i for i, (item, a) in enumerate(zip(items, actions, strict=True)) if held(item, a)]


def short_name(item: str) -> str:
    """An item's phrase as the line names it: without the words the line already says, and cut at a word to
    NAME_CHARS. "Public hearing on Wheeler Street parking" is "Wheeler Street parking"."""
    name = LEAD_IN.sub("", item, count=1).strip().rstrip(".;:") or item.strip()
    if len(name) > NAME_CHARS:
        name = name[:NAME_CHARS + 1].rsplit(" ", 1)[0].rstrip(",;:–- ") + "…"
    return name


def nameable(item: str, action: str) -> bool:
    """Whether a hearing held is named on the line: an item given "hearing", or one whose phrase starts with the
    words, as "Public hearing on Wheeler Street parking" does. Not one that only mentions a hearing, as "Vote to set
    a public hearing for December 15" does: the line would read as if that hearing were held that night."""
    return action == "hearing" or bool(LEAD_IN.match(item) and LEAD_IN.match(item).group().strip())


def names(english: dict | None, shown: dict | None) -> list[str]:
    """The names of the hearings held at a meeting, as the page shows its agenda (shown: in the page's language, or
    English where it isn't translated), picked by the English summary (english), which the rule reads (nameable()).
    None named where the two don't list the same items."""
    english = english or {}
    items_en = english.get("items") or []
    actions = english.get("item_actions") if actions_known(english) else None
    actions = actions or ["unstated"] * len(items_en)
    places = [i for i in held_items(english) if nameable(items_en[i], actions[i])]
    items = (shown or {}).get("items") or []
    if len(items) != len(items_en):
        return []
    return [short_name(items[i]) for i in places]
