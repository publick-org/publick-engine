"""A meeting's line in a list's row: the home page's "What happened" and "Coming up", the meetings pages, the weekly
digest, and the feed. A row shows its line in at most two lines on a phone (site.css's .meeting-preview), and a
summary's headline (summarize.KINDS), at a median of 103 to 119 characters, ran past two lines in 96% of rows: it
ended mid-fact ("Recommended accepting a $759,000 conservation restriction and a…"). So each summary also gives a
short headline (its "short_headline"), the most important fact first, of at most ROW_CHARS characters, held to the
document by the fact check as a decision's title is (factcheck.check()). The meeting page keeps the headline.

A row's line (line()), the first of these that fits in ROW_CHARS:
- the summary's short headline, as the fact check leaves it;
- its headline (the meeting's preview_line);
- in English, the decision the headline leads with, as its outcome and title ("Approved $200,000 for soil cleanup at
  448 High Street", decision_line());
- the short headline shortened at a word;
and else the headline whole, as a summary made before short headlines (or one whose short headline the check held
back) is shown."""

from __future__ import annotations

from markupsafe import Markup

from pipeline import digest, factcheck, i18n

# The most characters a row's line has, so it fits in two lines of a Pixel 7's screen (412 pixels wide), where the
# row's text is 264 pixels wide (the page's side margins and the row's date column take the rest), in the site's
# Public Sans at 0.95rem (15.2 pixels). Measured with each of the network's 5,983 saved headlines (publick.org,
# 2026-12-08) laid out in a home page row at that width: every one of 62 characters or fewer took two lines at
# most; at 66, 3% took three, and at 70, 10%. Measured again if the row's layout or font changes.
ROW_CHARS = 62


def shortened(text: str, limit: int = ROW_CHARS) -> str:
    """Text cut at a word to at most limit characters, with "…" (counted)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:—– ") + "…"


# A decision's outcome (factcheck.OUTCOMES) as the verb before its title: the digest's (digest.OUTCOME_VERBS), and a
# committee's recommendation's.
OUTCOME_VERBS = {**digest.OUTCOME_VERBS, "recommended": "Recommended"}


def decision_line(meeting: dict, headline: str) -> str | None:
    """The decision the headline leads with, as a shorter headline: its outcome's verb and its title ("Approved
    $200,000 for soil cleanup at 448 High Street"), for a row in English. The decision is the one, of those the meeting
    decided or recommended, not marked routine, with a title shown and an outcome with a verb (OUTCOME_VERBS), that
    shares the most of the headline's first clause's words and numbers, then of the whole headline's
    (factcheck.subject_words()), at least two of the whole headline's: none where no decision does, rather than one
    the headline isn't about."""
    if i18n.language() != "en":
        return None
    decisions = meeting.get("decisions") or {}
    whole = factcheck.subject_words(headline)
    first = factcheck.subject_words(factcheck.CLAUSES.split(headline, 1)[0])
    best, score = None, (0, 0)
    for d in [*decisions.get("decided", []), *decisions.get("recommended", [])]:
        outcome, title = getattr(d, "outcome", None), getattr(d, "title", None)
        if outcome not in OUTCOME_VERBS or not title or getattr(d, "main", None) is False:
            continue
        words = factcheck.subject_words(f"{title} {d}")
        if (found := (len(first & words), len(whole & words))) > score and found[1] >= 2:
            best, score = d, found
    if best is None:
        return None
    title = best.title
    return f"{OUTCOME_VERBS[best.outcome]} {title[0].lower() + title[1:] if digest.lowercase_start(title) else title}"


def summary_of(meeting: dict, source: str | None) -> dict:
    """The summary a meeting's list line is from (build_site.line_and_source()'s source), as the page shows it."""
    return meeting.get({"minutes": "minutes_summary", "recording": "recording_summary", "agenda": "preview"}.get(source, ""),
                       None) or {}


def line(meeting: dict, limit: int = ROW_CHARS) -> tuple[str | None, bool, str | None]:
    """A meeting's line for a list's row (this module's docstring); whether it's in English on another language's page
    (its summary not translated yet), for the page to mark it so; and what it is: "short" (the short headline, whole or
    shortened), "headline", or "decision" (decision_line(), which a list that shows the decisions doesn't repeat). Its
    decisions' line only where the meeting's decisions are from the same document as its line
    (build_site.decisions_kind())."""
    headline, source = meeting.get("preview_line"), meeting.get("preview_from")
    if not headline:
        return None, False, None
    record = summary_of(meeting, source)
    english = bool(record.get("english"))
    short = " ".join((record.get("short_headline") or "").split())
    if short and len(short) <= limit:
        return short, english, "short"
    plain = headline.striptags() if isinstance(headline, Markup) else headline
    if len(plain) <= limit:
        # The headline as line_and_source() gave it (marked as English there, where it is).
        return headline, False, "headline"
    from_decisions = decision_line(meeting, plain) if source in ("minutes", "recording") and meeting.get("decisions_from") == source else None
    if from_decisions and len(from_decisions) <= limit:
        return from_decisions, False, "decision"
    if short:
        return shortened(short, limit), english, "short"
    return headline, False, "headline"
