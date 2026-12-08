"""A meeting's line in a list's row: the home page's "What happened" and "Coming up", the meetings pages, the weekly
digest, and the feed. A row shows its line in at most two lines on a phone (site.css's .meeting-preview), and a
summary's headline (summarize.KINDS), at a median of 103 to 119 characters, ran past two lines in 96% of rows: it
ended mid-fact ("Recommended accepting a $759,000 conservation restriction and a…"). So each summary also gives a
short headline (its "short_headline"), the most important fact first, of at most limit() characters in its
language, held to the document by the fact check as a decision's title is (factcheck.check()), and translated with
the same limit for the language (translate.py). The meeting page keeps the headline.

A row's line (line()), for a summary with a short headline, is the first of these that fits in limit():
- the short headline, as the fact check leaves it;
- the headline;
- the decision the headline leads with, as its outcome and title ("Approved $200,000 for soil cleanup at 448 High
  Street", decision_line());
- the short headline (or, where the check held it back, the headline) shortened at a word.
A summary made before short headlines has its headline whole, as it was shown before them (the home page's "What
happened" shows it in full: line()'s "whole")."""

from __future__ import annotations

import re

from markupsafe import Markup

from pipeline import digest, factcheck, i18n

# The most characters a row's line has in each language, so it fits in two lines of a Pixel 7's screen (412 pixels
# wide). Every town's site has the engine's own stylesheet and fonts, so a row is laid out the same in every town:
# the line is in Public Sans at 0.95rem (15.2 pixels), beside a date column of 5.5rem, 6.5rem where it gives the
# weekday (the home page's "Coming up"), and 6.75rem on a Spanish page (site.css .meeting-item), which leaves the
# line 280, 264, and 260 pixels. Measured in the narrowest row of each language, with the network's saved texts
# (publick.org, 2026-12-08): its 5,983 headlines and 11,481 decision titles (after "Approved ") in English, at 264
# pixels, where the shortest that took three lines had 57 characters; and 17,293 Spanish headlines and decision
# titles of its translations, at 260 pixels, where the shortest that took three lines had 53. Measured again if the
# row's layout or font changes, or for a new language (a test fails without one).
ROW_CHARS = {"en": 56, "es": 52}


def limit(lang: str | None = None) -> int:
    """The most characters a row's line has in a language (ROW_CHARS), by default the one being built."""
    return ROW_CHARS[lang or i18n.language()]


def shortened(text: str, most: int | None = None) -> str:
    """Text cut at a word to at most most characters (limit() by default), with "…" (counted)."""
    most = most or limit()
    text = " ".join(text.split())
    if len(text) <= most:
        return text
    return text[:most - 1].rsplit(" ", 1)[0].rstrip(",;:—– ") + "…"


def outcome_verb(outcome: str | None) -> str | None:
    """A decision's outcome (factcheck.OUTCOMES) as the verb before its title, in the language being built, for a row's
    line made from the decision: the digest's (digest.OUTCOME_VERBS), and a committee's recommendation's."""
    verbs = {"approved": i18n.pgettext("before a decision's title", "Approved"),
             "denied": i18n.pgettext("before a decision's title", "Denied"),
             "tabled": i18n.pgettext("before a decision's title", "Tabled"),
             "referred": i18n.pgettext("before a decision's title", "Referred"),
             "continued": i18n.pgettext("before a decision's title", "Continued"),
             "recommended": i18n.pgettext("before a decision's title", "Recommended")}
    return verbs.get(outcome or "")


# A name: a word with a capital, not a text's first (which is capitalized whatever it is).
NAME = re.compile(r"(?<!^)\b[A-ZÁÉÍÓÚÑ][\wáéíóúñ'’-]{2,}")
# Where a Spanish headline's first clause ends, besides where an English one's does (factcheck.CLAUSES).
CLAUSES = {"es": re.compile(r"\s+(?:y|e|pero)\s+")}


def subject_words(text: str) -> set[str]:
    """What a text is about, to match a headline to its decision: in English, factcheck.subject_words(); in another
    language, whose common words that reads as words of substance ("para", "calle", "sobre"), only its names and its
    numbers."""
    if i18n.language() == "en":
        return factcheck.subject_words(text)
    return {w.lower() for w in NAME.findall(text.strip())} | {v for v, _, _ in factcheck.numbers(text) if len(v) > 1}


def first_clause(headline: str) -> str:
    first = factcheck.CLAUSES.split(headline, 1)[0]
    extra = CLAUSES.get(i18n.language())
    return extra.split(first, 1)[0] if extra else first


def decision_line(meeting: dict, headline: str) -> str | None:
    """The decision the headline leads with, as a shorter headline: its outcome's verb and its title ("Approved
    $200,000 for soil cleanup at 448 High Street"), both in the language being built. The decision is the one, of those
    the meeting decided or recommended, not marked routine, with a title shown and an outcome with a verb
    (outcome_verb()), that shares the most of the headline's first clause's words and numbers, then of the whole
    headline's (subject_words()), at least two of the whole headline's: none where no decision does, rather than one
    the headline isn't about."""
    decisions = meeting.get("decisions") or {}
    whole = subject_words(headline)
    first = subject_words(first_clause(headline))
    best, score = None, (0, 0)
    for d in [*decisions.get("decided", []), *decisions.get("recommended", [])]:
        title = getattr(d, "title", None)
        if not outcome_verb(getattr(d, "outcome", None)) or not title or getattr(d, "main", None) is False:
            continue
        words = subject_words(f"{title}. {d}")
        if (found := (len(first & words), len(whole & words))) > score and found[1] >= 2:
            best, score = d, found
    if best is None:
        return None
    title = best.title
    return f"{outcome_verb(best.outcome)} {title[0].lower() + title[1:] if digest.lowercase_start(title) else title}"


def summary_of(meeting: dict, source: str | None) -> dict:
    """The summary a meeting's list line is from (build_site.line_and_source()'s source), as the page shows it."""
    return meeting.get({"minutes": "minutes_summary", "recording": "recording_summary", "agenda": "preview"}.get(source, ""),
                       None) or {}


def line(meeting: dict) -> tuple[str | None, bool, str | None]:
    """A meeting's line for a list's row (this module's docstring); whether it's in English on another language's page
    (its summary not translated yet), for the page to mark it so; and what it is: "short" (the short headline, or
    one shortened), "headline" (the headline, within the limit), "decision" (decision_line(), which a list that shows
    the decisions doesn't repeat), or "whole" (the headline of a summary from before short headlines, whatever its
    length). Its decisions' line only where the meeting's decisions are from
    the same document as its line (build_site.decisions_kind()); a summary still in English on another language's
    page has none (its decisions aren't in the page's language either)."""
    headline, source = meeting.get("preview_line"), meeting.get("preview_from")
    if not headline:
        return None, False, None
    record = summary_of(meeting, source)
    if "short_headline" not in record:
        return headline, False, "whole"
    english = bool(record.get("english"))
    most = limit()
    short = " ".join((record.get("short_headline") or "").split())
    if short and len(short) <= most:
        return short, english, "short"
    plain = headline.striptags() if isinstance(headline, Markup) else headline
    if len(plain) <= most:
        # As line_and_source() gave it (marked as English there, where it is).
        return headline, False, "headline"
    if source in ("minutes", "recording") and meeting.get("decisions_from") == source and not english:
        from_decisions = decision_line(meeting, plain)
        if from_decisions and len(from_decisions) <= most:
            return from_decisions, False, "decision"
    return shortened(short or plain, most), english, "short"
