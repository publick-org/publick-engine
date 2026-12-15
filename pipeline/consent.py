"""An agenda's consent agenda, as an upcoming meeting's page shows it: the items the agenda lists under its consent
agenda heading, among those up for a vote, in one line that opens to them (site/templates/agenda_list.html).

An item is on the consent agenda when its agenda summary gives it the consent section (summarize.ITEM_SECTIONS),
read from the agenda's headings or markings. The fact check keeps it only where the heading's words the summary gives
for it are in the agenda and name a consent agenda (factcheck.item_section_problems()): an agenda with no consent
agenda has none to fold. Which items sit under that heading is the summary's reading, measured against agendas read by
hand (evals/agendas.json, pipeline/evaluate_agendas.py). That works the same whatever a town calls its
consent agenda or puts under it: subheadings, or items that each carry a note ("FCV", "be approved").

An agenda summarized before items had a section (summarize.KINDS's agenda version 13) is folded by the words its
summary gives for each item's action (summarize.ITEM_LABELS's action_words, found in the agenda by the fact check),
where they are its consent agenda's heading: "Consent Agenda", "Consent Items", "*CONSENT AGENDA", "APPROVAL OF
CONSENT ITEMS". The summary gave its section's words only for an item with no note of its own, so such an agenda whose
items each carry a note isn't folded. Publick doesn't decide which items are routine, and doesn't guess an item's
section from where its words might be in the text.
"""

from __future__ import annotations

import re

# A consent agenda's heading, by the one word every town's has: "consent" leading it, after the heading's number or
# letter in the agenda's outline ("8. CONSENT AGENDA", "D. Consent Agenda", "VII) Consent Calendar"), or after a word
# or two and "of" or "on" ("Approval of the Consent Agenda", "Items on the Consent Agenda"); or anywhere, as the name
# of one ("* Denotes Consent Agenda item", where an agenda marks its consent items one by one). Not "Non-Consent
# Agenda", nor "by unanimous consent", where the word is part of something else.
CONSENT = re.compile(r"(?i)^\W*(?:(?:\d{1,3}|[a-z]|[ivxlc]{1,6})(?:\.\d{1,3})*[.):]\s*)?"
                     r"(?:(?:\w+\s+){1,2}(?:of|on)\s+)?(?:the\s+)?consent\b"
                     r"|(?<![\w-])(?<!non\s)consent\s+(?:agenda|calendar|items?)\b")
# A heading for the items taken off the consent agenda, to be voted on one by one: "Consent Items Removed",
# "Consent Agenda Items Held for Discussion".
TAKEN_OFF = re.compile(r"(?i)\b(?:removed|pulled|withdrawn|separated|held|excluded)\b")
# The fewest consent items folded into one line: a line for one item says no less than the item.
FEWEST = 2


def on_consent(words: str | None) -> bool:
    """Whether an item's action words are its consent agenda's heading, and not that of items taken off it."""
    return bool(words and CONSENT.search(words) and not TAKEN_OFF.search(words))


def rows(preview: dict | None, group: str, entries: list[str]) -> list[dict]:
    """The rows of one group of an agenda's items (build_site.agenda_groups(): group, and its entries in the agenda's
    order): {"item": text} for each, but for the group up for a vote, the items its agenda lists on its consent agenda
    in one row {"consent": [texts]}, where the first of them is. Each item's section (factcheck.shown()'s
    "item_sections") says which those are, or for an agenda summarized without sections, its action words. Every item a
    row of its own where neither lines up with the items shown (one held back by the fact check), or fewer than FEWEST
    are consent items."""
    plain = [{"item": e} for e in entries]
    preview = preview or {}
    items, actions = preview.get("items") or [], preview.get("item_actions") or []
    sections, words = preview.get("item_sections") or [], preview.get("item_action_words") or []
    if group != "vote" or len(items) != len(actions):
        return plain
    if len(sections) == len(items):
        listed = [s == "consent" for s in sections]
    elif len(words) == len(items):
        listed = [on_consent(w) for w in words]
    else:
        return plain
    voted = [i for i, a in enumerate(actions) if a == "vote"]
    if [items[i] for i in voted] != list(entries):
        return plain
    consent = [listed[i] for i in voted]
    if sum(consent) < FEWEST:
        return plain
    out, folded = [], None
    for entry, is_consent in zip(entries, consent, strict=True):
        if not is_consent:
            out.append({"item": entry})
        elif folded is None:
            folded = {"consent": [entry]}
            out.append(folded)
        else:
            folded["consent"].append(entry)
    return out
