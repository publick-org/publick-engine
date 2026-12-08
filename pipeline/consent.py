"""An agenda's consent agenda, as an upcoming meeting's page shows it: the items the agenda lists under its consent
agenda heading, among those up for a vote, in one line that opens to them (site/templates/agenda_list.html).

An item is on the consent agenda when the words its agenda summary gives for its action (summarize.ITEM_LABELS's
action_words, found in the agenda by the fact check) are its consent agenda's heading: "Consent Agenda", "Consent
Items", "*CONSENT AGENDA", "APPROVAL OF CONSENT ITEMS". The summary gives its section's words for an item with no
note of its own, so an agenda whose items each carry a note ("FCV", "Refer B&F") isn't folded: Publick doesn't
decide which items are routine, and doesn't guess an item's section from where its words might be in the text.
"""

from __future__ import annotations

import re

# A consent agenda's heading, by its shape: the word "consent" leading it, alone or before what it lists ("Consent
# Agenda", "Consent Calendar", "*CONSENT ITEMS", "Approval of the Consent Agenda", "Consent"). Not "Non-Consent
# Agenda", nor the word in an item's own note ("Consent Decree", "consent to the assignment", "unanimous consent").
CONSENT = re.compile(r"(?i)^\W*(?:(?:approval|adoption)\s+of\s+)?(?:the\s+)?consent"
                     r"(?:\s+(?:agenda|calendar|items?|matters)\b|\W*$)")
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
    in one row {"consent": [texts]}, where the first of them is. Every item a row of its own where the summary's
    action words don't line up with the items shown (one held back by the fact check), or fewer than FEWEST are
    consent items."""
    plain = [{"item": e} for e in entries]
    preview = preview or {}
    items, actions = preview.get("items") or [], preview.get("item_actions") or []
    words = preview.get("item_action_words") or []
    if group != "vote" or not (len(items) == len(actions) == len(words)):
        return plain
    voted = [i for i, a in enumerate(actions) if a == "vote"]
    if [items[i] for i in voted] != list(entries):
        return plain
    consent = [on_consent(words[i]) for i in voted]
    if sum(consent) < FEWEST:
        return plain
    out, folded = [], None
    for entry, is_consent in zip(entries, consent):
        if not is_consent:
            out.append({"item": entry})
        elif folded is None:
            folded = {"consent": [entry]}
            out.append(folded)
        else:
            folded["consent"].append(entry)
    return out
