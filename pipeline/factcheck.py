"""Summaries checked against their documents, without AI.

A summary, its headline, and each of its decisions or agenda items are
written by a model from the city's PDF, and nothing else checks them. This
module checks what can be checked mechanically: every number, amount, date,
and name in them is in the document's own text.

- A number counts however the document writes it ("$55,000.00", "55,000",
  "#014" and "#14"); an amount of money only as money in the document (after
  "$", or with cents), and a reference number in parts ("DEP File #5-1458")
  only whole. A total the model added up ("two grants totaling
  $463,733") counts when two to four of the document's amounts sum to it, and
  a rounded amount ("about $5.8 million") when one of the document's amounts
  rounds to it. A total counts only where the summary says it's one. An
  amount written out ("$8,000") counts when the document gives it with a
  scale ("$8K", "$1.2 million"), and the other way round.
- A date written out ("June 4, 2026") counts when the document has that
  date, written out or in figures ("6/4/2026"); its year when the document
  gives one for that day.
- A vote count ("7-0", "8-1") counts when the document writes it, as a
  count or in words ("3 in favor, 0 opposed"), or, for a
  count with no one against, when the document says the vote was unanimous
  or all in favor. A count the model made by counting names in a roll call
  can't be checked this way, so it's noted ("tally"), not failed. Nor can a
  count that says no one voted against beside words that say someone did
  ("8 to 0, with 1 opposed", a chair's slip copied from a recording): which
  part is right can't be told, so it's noted too, and left out. A count left
  out of the English is left out of its translations too, found there by its
  numbers and that language's words for a count (COUNT_WORDS: "8 a 0, con 1
  en contra").
- A name is a capitalized word that isn't an ordinary English word, one with
  capitals inside ("McCallum", "O'Brien"), or any capitalized word after a
  title or "moved by" ("Councilor Hall") (pipeline/translate.py's names()),
  looked for with the document's spacing ignored, since some PDFs' text breaks
  words up ("T u renne").

Each decision in minutes summarized since the minutes prompt's version 3 comes
with its outcome (approved, denied, tabled, continued, referred, recommended,
withdrawn, or other) and a quote: the minutes' own words for it
("decision_evidence", beside "decisions", one entry each). More checks:
- The quote is in the document, word for word, with the document's spacing,
  line breaks, and punctuation ignored, and a page header or line number
  allowed inside it ("quote"). A recording's quote may slip from its
  transcript by a word or two (SLIPS): a word left out or heard another way,
  never a figure or a word that says how a vote went. Of the 1,092 decisions
  of 281 recordings' summaries (December 2026), 23 quotes weren't found word
  for word, and 9 aren't with the slips.
- The decision's numbers, dates, and names are near the quote: in the
  passage from a little before it, where the motion usually is, to a little
  after ("away"), so an amount or name can't move from one motion to another.
  Listed, not held back, like a vote count: an item's heading can be pages
  before its vote. Of the network's 2,863 decisions with a quote, 72 are
  listed, and the 22 of them read were all right.
- How the motion ended is read from the quote and the minutes after it (its
  "passage"): up to RESULT_AFTER characters, and no further than the next
  item's heading or the next motion. Its vote count is looked for there, not
  anywhere in the minutes, so a count, or "unanimous", from another item isn't
  taken for it ("tally"). Who moved or seconded it, where the decision says,
  is who the minutes there say ("mover").
- The outcome agrees with the decision's wording, the quote, and how the
  motion ended ("outcome"): a decision that says approved, where the minutes
  say the motion failed, had no second, or was denied, or a "not" dropped,
  fails. A count with fewer for than against can't be approved; one with more
  for can still have failed (a two-thirds vote), so that isn't held against a
  denial. An outcome of "other" has no words of its own, but a decision given
  it that doesn't say no, where the minutes say the motion failed, fails too.
  An approved decision whose passage doesn't say how the motion ended is
  listed ("unanchored"), not held back: of the network's 2,044 approved
  decisions with a quote, 28 are, and all were right, their minutes saying it
  in words the check doesn't read ("Vote unless doubted, no doubt"), or in a
  roll call's table. An outcome with words of its own (referred, continued,
  tabled, recommended, withdrawn: SAYS) whose words aren't in both the
  decision and its quote is listed too ("unsaid"), and the decision is shown
  without its outcome: such a quote most often ends before the result ("Motion
  by Jamie, seconded by Lauren, to move the proclamation forward"), or the
  result is in words SAYS doesn't read. Where the quote says the motion
  failed, or its count is against, the decision is still held back
  ("outcome").
- The headline, and each sentence of the summary, agree with the decisions
  they're about ("outcome", on the headline or the summary): one that says
  yes (approved, adopted, passed) where that decision was denied, or its
  motion didn't carry, or no where it was approved, fails. Each clause
  ("Declined nine applicants and reappointed Robert Soohoo") is matched to the
  decision sharing the most words and numbers with it; a clause that says
  both yes and no, or neither, or matches decisions that went both ways,
  isn't checked.

The evidence is the PDF's own text layer, never the model's. A document whose
every page has text is checked in full ("pdf"). One with pages that have no
text (scanned pages in a typed document) can only be checked on what has text
("partial"), and a scan only against the model's transcription ("ai"), which
is weaker, since both come from the model: in both, what isn't found is
listed, but the result is "weak", not "failed".

A recording's machine transcript can mishear a street's name ("38 Stanley
Street" for Standley Street). In a recording's summary, an address whose
street isn't one of the town's, but is one letter from exactly one of them
with the same street type, is noted ("spelling") with the town's spelling,
which the site shows instead (shown()), in a translation too, where the
street's name is kept beside its house number. The town's streets are the Census
Bureau's, from pipeline/fetch_addresses.py; a town without them has no such
check.

A transcript has what was said, and a chair can misread a figure the clerk then
reads right ("$7,881,647", where the order is for $7,861,647), so a figure or
address that is in the transcript can still be wrong. A recording's summary is
also held to its meeting's agenda, where the agenda has text of its own
(against_agenda()): each amount of money and street address in it that the
agenda gives another way fails ("agenda", with the agenda's own, which
python -m pipeline.factcheck lists): a figure one digit off, two digits
swapped, or other cents, for an amount with at least MISHEARD_DIGITS
significant digits; the same house number on a street of the same type whose
name is alike ("41 Third Street" for 41 Hurd Street), or the same street with
a house number one digit off. An amount or address in a decision the agenda
has nothing like is noted ("off_agenda"): of the 46 such decisions in the
network's recording summaries (2026-11-17), all but two or three were set at the
meeting (a fine, an amendment) or given only in a report the agenda names. Of
the 13 decisions that failed, all 13 had a wrong amount or address.

A recording's decision can also be a vote recounted, not taken: a chair
reporting what a committee did ("We did vote it and it failed at that point").
One whose quote recounts a vote, with none announced or put in it, and a
committee named in it or just before it, fails ("committee", recounted()). And
each vote the transcript announces ("the motion carries", "that item is
approved") that no decision's quote is near, and that isn't a procedural
motion, is noted ("unlisted", field "transcript", unlisted()), for the
summary to be made or read again: a summary can leave votes out, and nothing
on the page says so.

Once the minutes are summarized, the meeting's page shows the recording's
summary and what was discussed beside the minutes' decisions. A sentence of
it, or an entry of what was discussed, that says a decision of the minutes was
approved where they say it wasn't, or the other way round, isn't shown there
(beside_minutes(), when the site is built).

Each decision whose quote is found also gets the page it's on, for the site
to cite ("p. 3", linking the PDF at that page): the page the quote starts on,
where every place the quote is found is on the same page. Checked against a
transcription, the page is known only where one request transcribed that page
alone ("transcript_pages", from pipeline/summarize.py's transcribe_pdf());
otherwise, and for a quote that isn't found, there's none.

Each summary's record keeps the result under "fact_check" ({"version",
"source", "result", "problems"}, and for minutes with quotes, "pages", one
entry per decision, a page number or null), made when the run reads the
document's text (pipeline/summarize.py) and again when VERSION changes.
python -m pipeline.factcheck lists the problems it found.
"""

from __future__ import annotations

import argparse
import bisect
import difflib
import functools
import itertools
import re
import unicodedata
from pathlib import Path

from datetime import date, timedelta

from pipeline import consent, data_format, dates as written_dates, i18n, translate
from pipeline import streets as streets_mod
from pipeline.streets import HOUSE_NUMBER, SUFFIXES

# 4: an "other" outcome where the motion failed, and the headline's outcome. 5: how the motion ended, read
# after the quote; vote counts and who moved it, near the quote; the summary's outcome; names with capitals
# inside, or after a title (translate.names()). 6: the page each decision's quote is on. 7: roll calls with
# names before each count, and counts in words and figures; "held until the next meeting" as continued, and
# "forward to the full board" as referred; a "not" in a condition isn't a no; a decision's figures to the end
# of its passage; an ordinal run into the next word. 8: a count a chair says in a recording ("seven in the
# affirmative, none in the negative"). 9: each decision's title, against the document. 10: a PDF's ligatures,
# Legistar's labels after their values, glyph numbers as no text, a quote's sentences joined without "...", and
# more of the minutes' words for continued, referred and denied. 11: a count with no one against beside someone
# opposed; a recording's misheard street names. 12: a text font's characters in the Private Use Area, read as the letters
# they show; amounts with a space after each thousands comma ("$12, 931, 640"); a name broken at a line's end ("Go-\nNorth");
# the town's own name (town_words()). 13: Worcester's "Held Under Privilege" as continued. 14: an amount's cents with a
# space after the point ("$ 575, 578. 50"); Methuen's "HOLD" as continued; a veto overridden
# ("approved notwithstanding the disapproval of the Mayor") not as a no. 15: a decision whose own words say the motion
# to do what its outcome says didn't carry ("Motion to deny the sign failed 0-3", denied: against_itself()).
# 16: an outcome whose words aren't in the decision or its quote ("unsaid") is noted, and the decision shown without its
# outcome, not held back; more of the words for referred (sent, forwarded, advanced or submitted to a body), continued
# ("moved to next month", "remain on the agenda"), tabled and continued ("kept the ordinance in committee") and withdrawn
# ("removed", "pulled", "rescinded"). 17: a quote doesn't skip a "not" just before its next word (NOT_SKIPPED); a quote
# with "İ" found where it is (fold()); a yes to a committee's report or recommendation isn't the item approved
# (REPORT_YES); "table to" and "postpone to" a later meeting put an item off (PUT_OFF).
VERSION = 17
# What only a recording's summary is checked for, beside what every summary is (VERSION): a recording's summary is
# checked again when either changes, and every other summary only when VERSION does. 1: its amounts and addresses
# held to its meeting's agenda (against_agenda()); a committee's vote recounted (recounted()), and the votes it leaves
# out, listed (unlisted()). 2: each decision's time in the recording, kept
# where the transcript has it by the decision's quote (pipeline/moments.py). 3: an item put off to a date before the
# meeting's (put_off_before()). 4: an amount given with "$" found where a speaker says it without "dollars", with a
# money word near it (spoken_money()).
RECORDING_VERSION = 4
# What only an agenda's item actions are checked for (item_action_problems()): an agenda with item actions is checked
# again when it changes, and no other summary is. 1: an item put off to a later meeting ("Cont. to 12/8/2026") is
# "continued", not a public hearing, and a date in its words is read against the meeting's. 2: a form's label and the
# value filled in beside it ("Introduced for: Consent"), found on one page, and the text of a font with no map to
# characters (page_text()); a vote whose words propose to put off an item that's a public hearing (proposes_put_off()). 3: a
# consent item given no words of its own is checked by its consent agenda's heading (action_words()). 4: "Table to the
# next meeting", "postpone to 12/8" put an item off (PUT_OFF).
ITEM_ACTION_VERSION = 4
# What only an agenda's item sections (summarize.ITEM_SECTIONS) are checked for (item_section_problems()): an agenda
# with item sections is checked again when it changes, and no other summary is. 1: a consent section's heading words
# found in the agenda, and naming a consent agenda (pipeline/consent.py on_consent()).
ITEM_SECTION_VERSION = 1
# What only an agenda's comment (how to comment in writing or remotely, summarize.COMMENT_LABELS) is checked for
# (comment_problems()): an agenda with one is checked again when it changes. 1: its deadline, address and remote comment,
# against the agenda's text layer only.
COMMENT_VERSION = 1

# What's noted, not failed (see check() and shown()).
NOTED = ("tally", "away", "unanchored", "unsaid", "spelling", "off_agenda", "unlisted", "action", "section", "comment")

FIELDS = {"agenda": ("headline", "summary", "items"), "minutes": ("headline", "summary", "decisions"),
          "recording": ("headline", "summary", "decisions", "discussion")}
# The kinds whose decisions come with a quote of their document and an outcome (decision_evidence).
QUOTED = ("minutes", "recording")

# A Legistar report's labels, which its PDFs' text has after the line's value with no space between:
# "RESULT: ACCEPTED" on the page is "ACCEPTEDRESULT:" in the text, "FOLLOWUP: Traffic and Parking
# Committee" is "Traffic and Parking CommitteeFOLLOWUP:". Read back in the page's order, with the line's
# length kept, so each page's text keeps its place: "RESULT:ACCEPTED".
LABEL_AFTER = re.compile(r"^([^\S\n]*\S.*?)(RESULT|FOLLOWUP|MOVER|SECONDER|AYES?|NAYS?|ABSENT|ABSTAIN|RECUSED|EXCUSED):(?=[^\S\n]*$)",
                         re.M)

# A page with less text than this is taken to be an image (a scanned page).
PAGE_MIN_CHARS = 40
# A font's glyph numbers, where a PDF's text layer has no words: "/i255/1/2/3/4/i255" (Lowell's licensing
# commission's minutes). A page of them has no text to check against, as a scanned page has none.
GLYPHS = re.compile(r"/[a-z]?\d+")


def town_words(config: dict) -> frozenset[str]:
    """The words of the town's own name (its config's [town] name), lowercase: a summary names the town its document
    is from where the document says only "the Town" ("Department budget discussions for the Town of Londonderry"),
    which is no name to hold to the document."""
    return frozenset(w.lower() for w in re.findall(r"[^\W\d_]+", (config.get("town") or {}).get("name") or ""))


def readable(page: str) -> bool:
    """Whether a page's text layer has text to check a summary against: enough of it, and not glyph numbers."""
    return len(re.sub(r"\s+", "", GLYPHS.sub("", page))) >= PAGE_MIN_CHARS

# A vote count: "7-0", "4–1", "5-0-1".
TALLY = re.compile(r"(?<![\d$#.,/-])(\d{1,2})\s*[-–]\s*(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?(?![\d/-]|[.,]\d)")
UNANIMOUS = re.compile(r"unanim|all\s+(?:members\s+)?(?:present\s+)?(?:voted\s+)?in\s+favor|all\s+present\s+in\s+favor|"
                       r"all\s+voted\s+(?:yes|aye|in\s+favor)|without\s+objection|all\s+ayes", re.I)
# The words of a vote count, in each language a summary is shown in (pipeline.i18n.LANGUAGES), for a count the
# check finds in the English to be found in a translation too (written_count()): "to" between its numbers, "with"
# before those against, the words for those against, and the numbers one to nine written out.
COUNT_WORDS = {
    "en": {"to": r"to", "with": r"with|and", "against": r"opposed|against|nays?|noes|no(?![\w-])|voting\s+no|dissent\w*",
           "numbers": ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")},
    "es": {"to": r"(?:votos?\s+)?a", "with": r"con|y",
           "against": r"(?:(?:votos?|integrantes?|miembros?)\s+)?en\s+contra|opuest[oa]s?|votos?\s+negativos?|disidentes?|"
                      r"se\s+opus(?:o|ieron)|vot(?:ó|aron)\s+(?:en\s+contra|que\s+no|no)",
           "numbers": ("uno|una?", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve")},
}


def against_pattern(lang: str, first: str = r"\d{1,2}", third: str = r"(?:\s*[-–]\s*\d{1,2})?", count: str | None = None) -> str:
    """A count with no one against, and then someone against, as a language writes it: first, its count in favor;
    third, what may follow its 0 ("-1"); count, the number against, in figures or words."""
    words = COUNT_WORDS[lang]
    count = count or rf"[1-9]\d?|{'|'.join(words['numbers'])}"
    return (rf"(?<![\d$#.,/-]){first}\s*(?:[-–]|{words['to']})\s*0(?![\d/]|[.,]\d){third}[,;]?\s*"
            rf"(?:(?:{words['with']})\s+)?(?:{count})\s+(?:{words['against']})")


# A count with no one against, and then someone against: "8 to 0 with 1 opposed", "5-0, one opposed".
CONTRADICTED = re.compile(against_pattern("en", r"(?P<first>\d{1,2})", r"(?:\s*[-–]\s*(?P<third>\d{1,2}))?",
                                          rf"(?P<count>[1-9]\d?|{'|'.join(COUNT_WORDS['en']['numbers'])})"), re.I)
# Words that make an amount approximate, or a total.
APPROXIMATE = re.compile(r"\b(?:about|approximately|nearly|almost|over|more\s+than|less\s+than|under|roughly|around)\s*\$?$", re.I)
# A US state's name: places a summary may spell out where the document abbreviates ("MA", "Mass.").
STATES = {"Massachusetts", "Connecticut", "Hampshire", "Maine", "Vermont", "Rhode", "Island", "York", "Jersey"}


def value(n: str) -> str:
    """A number as a value, however it's written: "$55,000.00", "55,000" and "55000" are 55000;
    "#014" is 14; "5,8" is 5.8 (translate.canonical()); "7:00" is 7."""
    n = n.rstrip(".,:")
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", n):
        n = n.replace(",", "")
    else:
        n = translate.canonical(n)
    n = re.sub(r"(?<=\d)\.0+$", "", n)
    if re.fullmatch(r"\d+", n):
        n = n.lstrip("0") or "0"
    return n


def numbers(text: str) -> list[tuple[str, int, int]]:
    """Each number in a text: (value, start, end)."""
    return [(value(m.group(0)), m.start(), m.end()) for m in translate.NUMBER.finditer(text or "")]


def scaled_amounts(text: str) -> list[float]:
    """The amounts a text gives with a scale ("$8K" is 8000, "$1.2 million" 1200000)."""
    found = (scaled_value(text, s, e, v) for v, s, e in numbers(text))
    return sorted({x for x in found if x is not None})


def amounts(text: str) -> list[float]:
    """The document's amounts, for totals and rounding: every number with a value of 10 or more,
    with its scale word if it has one ("$14 million")."""
    found = []
    for v, s, e in numbers(text):
        try:
            x = float(v)
        except ValueError:
            continue
        big = scaled_value(text, s, e, v)
        if big is not None:
            found.append(big)
        if x >= 10:
            found.append(x)
    return sorted(set(found))


MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
# "June 4, 2026", "June 4th", "4 June 2026".
WRITTEN_DATE = re.compile(rf"\b{MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?", re.I)
FIGURE_DATE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b")
# A date as documents write it, typos and all: "August, 3 2026", "July 323\n14, 2026" in minutes
# that number their lines, and an ordinal run into the next word ("the March 17thmeeting minutes").
LOOSE_DATE = re.compile(rf"\b{MONTH}[\s,.]*(?:\d{{3}}\s+)?(\d{{1,2}})(?:st|nd|rd|th|\b)(?:[\s,.]*(?:\d{{3}}\s+)?(\d{{4}}))?", re.I)


def month_number(name: str) -> int:
    return next(i + 1 for i, m in enumerate(MONTHS) if m.startswith(name.lower().rstrip(".")[:3]))


def dates(text: str) -> list[tuple[int, int, int | None, int, int]]:
    """The dates written out in a text: (month, day, year or None, start, end)."""
    found = []
    for m in WRITTEN_DATE.finditer(text or ""):
        day = int(m.group(2))
        if 1 <= day <= 31:
            found.append((month_number(m.group(1)), day, int(m.group(3)) if m.group(3) else None, m.start(), m.end()))
    return found


def document_dates(text: str) -> set[tuple[int, int, int | None]]:
    """Every date in the document, written out or in figures, with and without its year."""
    found = set()
    for m in LOOSE_DATE.finditer(text or ""):
        month, day, year = month_number(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) else None
        if 1 <= day <= 31:
            found |= {(month, day, year), (month, day, None)}
    for m in FIGURE_DATE.finditer(text or ""):
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        year = year + 2000 if year < 100 else year
        if 1 <= month <= 12 and 1 <= day <= 31:
            found |= {(month, day, year), (month, day, None)}
    return found


def date_found(month: int, day: int, year: int | None, doc_dates: set) -> bool:
    """A date with a year is found if the document has it with that year, or without any year
    (minutes often write "June 4th"); one without a year, if the document has the month and day."""
    if year is None:
        return (month, day, None) in doc_dates
    return (month, day, year) in doc_dates or ((month, day, None) in doc_dates
                                                and not any(d[:2] == (month, day) and d[2] for d in doc_dates))


# A reference number in parts: "028-3125", "DEP File #5-1458", "Paper #208-26", "26-02.0726". Not a
# vote count (two numbers of one or two digits) or a date in figures.
REFERENCE = re.compile(r"(?<![\w.,/-])\d{1,5}(?:[-–]\d{1,6})+(?:\.\d+)?(?![\w/-]|[.,]\d)")


def is_reference(m: re.Match) -> bool:
    parts = re.split(r"[-–.]", m.group(0))
    return not (len(parts) in (2, 3) and all(len(p) <= 2 for p in parts))


def money(text: str) -> set[str]:
    """The document's amounts of money: numbers after "$", with cents, or before "dollars"."""
    found = set()
    for m in translate.NUMBER.finditer(text or ""):
        before, after = text[max(0, m.start() - 3):m.start()], text[m.end():m.end() + 9]
        if "$" in before or re.fullmatch(r"\d{1,3}(?:,\d{3})*\.\d\d", m.group(0)) or re.match(r"\s*dollars", after, re.I):
            found.add(value(m.group(0)))
    return found


# A word that says a number a speaker gives near it is money, said without "dollars" ("the sticker fee at 50 a year",
# "the lowest bid, at 225,000"), within SPOKEN_BEFORE characters before it or SPOKEN_AFTER after.
MONEY_WORD = re.compile(r"\b(?:bids?|cost(?:s|ing)?|pric(?:e|es|ed|ing)|fees?|fines?|budget(?:s|ed)?|grants?|salar(?:y|ies)|"
                        r"wages?|pa(?:y|ys|id|ying|yment|yments)|spen[dt]|spending|fund(?:s|ed|ing)?|appropriat\w*|tax(?:es)?|"
                        r"levy|stipends?|contracts?|invoices?|donations?|revenues?|charg(?:e|es|ed|ing)|purchas\w*|amount|"
                        r"sum|rebates?|refunds?|deposits?|dues|rent|loans?|bonds?|borrow\w*|money|cash|dollars?)\b", re.I)
SPOKEN_BEFORE, SPOKEN_AFTER = 60, 30
# A number that's a measure or a count, by the word after it ("3 percent", "a 20-year warranty", "340 households"):
# not money, whatever is near it.
MEASURE_AFTER = re.compile(r"\s*(?:-\s*)?(?:%|(?:per\s*cents?|percent(?:age)?|years?|yrs?|months?|weeks?|days?|hours?|"
                           r"minutes?|seconds?|feet|foot|ft|square|sq|acres?|miles?|inch(?:es)?|yards?|meters?|"
                           r"households?|homes?|houses?|people|persons?|residents?|members?|students?|units?|lots?|"
                           r"votes?|times|spaces?|beds?|cars?|vehicles?|trees?|signatures?|degrees?|points?|stories|"
                           r"floors?|o'clock|[ap]\.?m\b)\b)", re.I)


def spoken_money(text: str) -> set[str]:
    """A transcript's amounts of money: its money(), and each number a speaker gives without "dollars" with a money word
    near it (MONEY_WORD), that isn't a measure or a count (MEASURE_AFTER)."""
    found = money(text)
    for v, s, e in numbers(text):
        if v not in found and not MEASURE_AFTER.match(text, e) and (
                MONEY_WORD.search(text, max(0, s - SPOKEN_BEFORE), s) or MONEY_WORD.search(text, e, e + SPOKEN_AFTER)):
            found.add(v)
    return found


# Words that say an amount is a sum of others.
TOTAL = re.compile(r"\b(?:total(?:s|ing|ling|ed)?|combined|together|in\s+all|sum)\b", re.I)


def squashed(text: str) -> str:
    """Text without its spaces, lowercased, with one apostrophe ("O’Brien" is "o'brien")."""
    return re.sub(r"\s+", "", text or "").lower().replace("’", "'")


SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "k": 1e3, "m": 1e6, "b": 1e9}


def scaled_value(text: str, start: int, end: int, v: str) -> float | None:
    """The number at text[start:end] times its scale word, if it has one ("$5.8 million")."""
    m = re.match(r"\s*(thousand|million|billion|[KMB])\b", text[end:end + 12], re.I)
    if not m:
        return None
    try:
        return float(v) * SCALE[m.group(1).lower()]
    except ValueError:
        return None


def is_total(x: float, doc_amounts: list[float]) -> bool:
    """Whether two to four of the document's amounts add up to x (to the cent)."""
    parts = [a for a in doc_amounts if a < x]
    if len(parts) > 120:
        parts = parts[-120:]
    for k in (2, 3):
        for combo in itertools.combinations(parts, k):
            if abs(sum(combo) - x) < 0.005:
                return True
    if len(parts) <= 40:
        for combo in itertools.combinations(parts, 4):
            if abs(sum(combo) - x) < 0.005:
                return True
    return False


def rounds_to(x: float, doc_amounts: list[float]) -> bool:
    """Whether one of the document's amounts is within 5% of x: a rounded or approximate amount."""
    return any(abs(a - x) <= 0.05 * x for a in doc_amounts)


def tally_found(m: re.Match, doc: str) -> bool:
    """Whether a document (or a passage of one) gives a vote count (a TALLY match): as a count,
    in words, or, with no one against, as unanimous."""
    parts = [g for g in m.groups() if g is not None]
    # With its abstentions or without: "5-0-1" is in "passed 5-0-1" and "passed 5-0", not "passed 5-0-2"; "5-0"
    # is in "passed 5-0-1".
    third = rf"(?:\s*[-–]\s*{parts[2] if len(parts) > 2 else r'\d{1,2}'})?"
    if re.search(rf"(?<![\d-]){parts[0]}\s*(?:[-–]|to)\s*{parts[1]}{third}(?![\d-])", doc):
        return True
    # "voted 3 in favor, 0 opposed", "5 yeas, 2 nays", "4 ayes and 1 no".
    if re.search(rf"(?<![\d-]){parts[0]}\s+(?:(?:votes?|members?)\s+)?(?:in\s+favou?r|yeas?|ayes?|yes)\W+(?:and\s+|with\s+)?"
                 rf"{parts[1]}\s+(?:(?:votes?|members?)\s+)?(?:opposed|nays?|noes|no|against)", doc, re.I):
        return True
    if all(p == "0" for p in parts[1:]) and UNANIMOUS.search(doc):
        return True
    # "In Favor: 2 In Opposition: 3", "Yea: 10 ... Nay: 1", "2 yea (names) to 11 nay".
    return (int(parts[0]), int(parts[1])) in document_votes(doc)


def number_found(text: str, v: str, s: int, e: int, doc_numbers: set[str], doc_amounts: list[float],
                 doc_money: set[str], doc_scaled: list[float]) -> bool:
    """Whether the number at text[s:e] (its value v) is in the document, however the document writes it
    (check_text())."""
    # Money as money; but an amount of $1,000 or more is unlikely to be in the document by chance,
    # so it counts wherever it is (a table without dollar signs).
    dollars = "$" in text[max(0, s - 2):s] and not re.fullmatch(r"\d{4,}(?:\.\d+)?", v)
    if v in (doc_money if dollars else doc_numbers):
        return True
    try:
        x = float(v)
    except ValueError:
        x = None
    big = scaled_value(text, s, e, v)
    if big is not None and rounds_to(big, doc_amounts):
        return True
    # "$8,000" where the document says "$8K".
    if x is not None and any(abs(a - x) < 0.005 for a in doc_scaled):
        return True
    if x is not None and x >= 10:
        if TOTAL.search(text[max(0, s - 40):e + 40]) and is_total(x, doc_amounts):
            return True
        # A sum of other amounts the summary itself gives, each in the document:
        # "$10,000 in council funds ($7,500 for ward councillors and $2,500 at large)".
        given = [float(n) for n, _, _ in numbers(text) if n != v and n in doc_numbers and re.fullmatch(r"[\d.]+", n)]
        if is_total(x, sorted(set(given))):
            return True
        if APPROXIMATE.search(text[max(0, s - 20):s]) and rounds_to(x, doc_amounts):
            return True
    return False


def check_text(text: str, doc: str, doc_numbers: set[str], doc_amounts: list[float], doc_squashed: str,
               words: frozenset, doc_dates: set | None = None, doc_money: set | None = None,
               doc_scaled: list[float] | None = None) -> list[dict]:
    """What in one text of a summary isn't in the document."""
    problems = []
    doc_dates = document_dates(doc) if doc_dates is None else doc_dates
    doc_money = money(doc) if doc_money is None else doc_money
    doc_scaled = scaled_amounts(doc) if doc_scaled is None else doc_scaled
    contradicted = [(m.start(), m.end(), m) for m in CONTRADICTED.finditer(text)]
    spans = [(s, e) for s, e, _ in contradicted]
    problems += [{"kind": "tally", "what": m.group(0)} for _, _, m in contradicted]
    tallies = [(m.start(), m.end(), m) for m in TALLY.finditer(text) if not any(s <= m.start() < e for s, e, _ in contradicted)]
    spans += [(s, e) for s, e, _ in tallies]
    for s, e, m in tallies:
        if not tally_found(m, doc):
            problems.append({"kind": "tally", "what": m.group(0)})
    for month, day, year, s, e in dates(text):
        spans.append((s, e))
        if not date_found(month, day, year, doc_dates):
            problems.append({"kind": "date", "what": text[s:e]})
    for m in REFERENCE.finditer(text):
        if any(s <= m.start() < e for s, e in spans) or not is_reference(m):
            continue
        spans.append((m.start(), m.end()))
        if re.sub("–", "-", m.group(0)) in doc_squashed.replace("–", "-"):
            continue
        # A range ("Papers 317-320", "2027-2028"): its ends, each in the document.
        ends = re.split(r"[-–]", m.group(0))
        if len(ends) == 2 and len(ends[0]) == len(ends[1]) and ends[0] < ends[1] \
                and all(value(x) in doc_numbers for x in ends):
            continue
        problems.append({"kind": "number", "what": m.group(0)})
    taken = lambda pos: any(s <= pos < e for s, e in spans)
    for v, s, e in numbers(text):
        if not taken(s) and not number_found(text, v, s, e, doc_numbers, doc_amounts, doc_money, doc_scaled):
            problems.append({"kind": "number", "what": text[s:e]})
    for name in sorted(translate.names(text, words)):
        if name in STATES or squashed(name) in doc_squashed:
            continue
        # A hyphenated name the document writes without its hyphen, or with a space ("Colon Hayes").
        if "-" in name and squashed(name).replace("-", "") in doc_squashed.replace("-", ""):
            continue
        problems.append({"kind": "name", "what": name})
    return problems


def one_letter_apart(a: str, b: str) -> bool:
    """Whether two words differ by one letter added, dropped, or changed ("STANLEY", "STANDLEY")."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) == 1
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


# The shortest street name misheard names are matched to: shorter ones ("Elm", "Oak") are too near each other.
SPELLING_MIN = 5


def misheard_streets(text: str, streets: frozenset[str]) -> list[dict]:
    """The addresses in a text whose street isn't one of the town's (streets: street_key()s), but is one letter from
    exactly one of them of the same type: each with the town's spelling ("fix")."""
    from pipeline.streets import ADDRESS_IN_TEXT, HOUSE_NUMBER, street_key  # pipeline.streets imports seeclickfix
    names = {k.rsplit(" ", 1)[0] for k in streets}
    out = []
    for m in ADDRESS_IN_TEXT.finditer(text):
        key = street_key(m.group(0))
        if not key or key in streets:
            continue
        name, suffix = key.rsplit(" ", 1)
        if name in names or len(name.replace(" ", "")) < SPELLING_MIN:
            continue
        near = [k for k in streets if k.endswith(f" {suffix}") and one_letter_apart(k.rsplit(" ", 1)[0], name)]
        if len(near) != 1:
            continue
        number = HOUSE_NUMBER.match(m.group(0)).group(0)
        # The summary's own words for the street type ("Street", "St."), after the town's name for the street.
        written = m.group(0)[len(number):].split()
        fixed = " ".join(w.capitalize() for w in near[0].rsplit(" ", 1)[0].split())
        out.append({"kind": "spelling", "what": m.group(0), "fix": f"{number}{fixed} {written[-1]}"})
    return out


# ---- A recording's figures and addresses against its agenda --------------------------

# A street's type, as an address writes it: each of pipeline.streets.SUFFIXES' words, capitalized or in capitals
# ("Street", "ST", "Blvd"), with or without its period.
STREET_TYPES = sorted({w for s in SUFFIXES for w in (s, s.title())}, key=len, reverse=True)
# Words that end an address's street name rather than being part of it ("4 on Elm Street" isn't an address).
NOT_STREET = r"(?:on|at|in|of|the|and|to|for|from|by|with|a|an|or|per|between|near)"
# A street address, however the summary or the agenda writes it: its house numbers ("41", "14-18", "56 and 58",
# "342 (aka 344, 346, & 348)"), then one to three words of its street's name in any case (a transcript's
# "585 protected Boulevard"), then its type. Not an amount ("$1,200 Main") or a decimal.
ADDRESS = re.compile(rf"(?<![\w$.,/#-])#?(\d{{1,5}}[A-Za-z]?(?:\s*(?:[-–/&,]|and|to|through)\s*\d{{1,5}}[A-Za-z]?)*)"
                     rf"(?:\s*\([^)\n]{{0,40}}\))?\s+((?:(?!(?i:{NOT_STREET})\b)[A-Za-z][\w'’]*\.?\s+){{1,3}}?)"
                     rf"({'|'.join(STREET_TYPES)})\b\.?")
# A street's direction or title, however it's written, so "So. Colony Road" is South Colony Road.
STREET_WORDS = {"N": "NORTH", "NO": "NORTH", "S": "SOUTH", "SO": "SOUTH", "E": "EAST", "W": "WEST", "MT": "MOUNT"}
DIRECTIONS = ("NORTH", "SOUTH", "EAST", "WEST")
# How alike two street names must be (difflib's ratio, 0 to 1) for one to be taken for the other misheard:
# "Protected" and "Pawtucket" are 0.44, "Third" and "Hurd" 0.67; "Elm" and "Oak" are 0.
MISHEARD = 0.4


def address_parts(m: re.Match) -> tuple[set[str], str, str]:
    """An ADDRESS match as (its house numbers, its street's name without spaces in capitals, its street's type
    as pipeline.streets.street_key() gives it): "585 protected Boulevard" is ({"585"}, "PROTECTED", "BLVD")."""
    houses = {n.lstrip("0") or "0" for n in re.findall(r"\d+", m.group(1))}
    words = [STREET_WORDS.get(w, w) for w in re.findall(r"[A-Z0-9]+", m.group(2).upper().replace("’", "").replace("'", ""))]
    return houses, "".join(words), SUFFIXES[m.group(3).upper()]


def same_street(a: str, b: str) -> bool:
    """Whether two street names (address_parts()) are the same street: alike, or alike but for a direction
    one leaves out ("Colony" for "South Colony")."""
    strip = lambda n: next((n[len(d):] for d in DIRECTIONS if n.startswith(d) and len(n) > len(d)), n)  # noqa: E731
    return a == b or strip(a) == strip(b)


def one_figure_off(a: str, b: str) -> bool:
    """Whether two figures of the same length differ in one digit, or by two digits next to each other swapped."""
    if len(a) != len(b) or a == b:
        return False
    diff = [i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
    return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])


def cents(x: float) -> str:
    return str(round(x * 100))


# The fewest significant digits an amount has for one of the agenda's a figure off to be taken for it misheard
# ("$7,881,647" for "$7,861,647"): a round amount ("$30,000" for "$20,000") is more likely another item's.
MISHEARD_DIGITS = 4


class Agenda:
    """A meeting's agenda text, for its recording's summary (against_agenda()): its numbers and amounts, as
    facts() reads a document, and its street addresses."""

    def __init__(self, text: str):
        self.text = unicodedata.normalize("NFKC", text)
        self.facts = facts(self.text)
        self.money = sorted({float(v) for v in self.facts[4] if re.fullmatch(r"\d+(?:\.\d+)?", v)})
        # Each address: its parts (address_parts()) and how the agenda writes it.
        self.addresses = [(*address_parts(m), " ".join(m.group(0).rstrip(".").split())) for m in ADDRESS.finditer(self.text)]
        # The agenda in capitals without spaces or punctuation, for an address with no street type ("41 Hurd, LLC"),
        # or one ADDRESS doesn't read: "41HURD".
        self.squashed = re.sub(r"[^A-Z0-9]+", "", self.text.upper())

    def amount(self, text: str, v: str, s: int, e: int) -> tuple[bool, str | None]:
        """Whether the summary's amount at text[s:e] is the agenda's, and if it isn't, the agenda's amount it's
        likely a mishearing of: one figure off ("$40,316.80" for "$30,316.80"), two figures next to each other
        swapped, or the same dollars with other cents."""
        numbers_, amounts_, _, _, money_, scaled = self.facts
        if number_found(text, v, s, e, numbers_, amounts_, money_, scaled):
            return True, None
        if scaled_value(text, s, e, v) is not None or APPROXIMATE.search(text[max(0, s - 20):s]):
            return False, None
        try:
            x = float(v)
        except ValueError:
            return False, None
        # The cents left off, or given where the agenda leaves them off: the same amount.
        if any(int(a) == int(x) and (a == int(a) or x == int(x)) for a in self.money):
            return True, None
        if len(cents(x).rstrip("0")) < MISHEARD_DIGITS:
            return False, None
        near = [a for a in self.money if one_figure_off(cents(x), cents(a)) or (int(a) == int(x) and a != x)]
        return False, (f"${near[0]:,.2f}".removesuffix(".00") if len(near) == 1 else None)

    def address(self, m: re.Match) -> tuple[bool, str | None]:
        """Whether a summary's address (an ADDRESS match) is the agenda's, and if it isn't, the agenda's address
        it's likely a mishearing of: the same house number on a street of the same type with a name alike
        (MISHEARD), or the same street with a house number one figure off ("66 Jackson Street" for 67)."""
        houses, name, kind = address_parts(m)
        if any(houses & h and same_street(name, n) for h, n, _, _ in self.addresses) \
                or any(re.search(rf"(?<!\d){h}{name}", self.squashed) for h in houses):
            return True, None
        near = {written for h, n, k, written in self.addresses
                if (same_street(name, n) and any(one_figure_off(a, b) for a in houses for b in h))
                or (houses & h and k == kind and not same_street(name, n)
                    and difflib.SequenceMatcher(None, name, n).ratio() >= MISHEARD)}
        return False, (near.pop() if len(near) == 1 else None)


def against_agenda(text: str, agenda: Agenda, noted: bool) -> list[dict]:
    """The amounts of money and street addresses in a recording summary's text that its meeting's agenda doesn't
    give. One the agenda gives another way, a figure off or a street misheard, fails ("agenda", with the agenda's
    in "agenda"). One the agenda has nothing like is listed ("off_agenda"), where noted is true: an amount set or
    amended at the meeting, a fine, or a figure in a report the agenda only names, isn't on it either."""
    problems = []
    for v, s, e in numbers(text):
        if "$" not in text[max(0, s - 2):s]:
            continue
        found, near = agenda.amount(text, v, s, e)
        what = text[text.rindex("$", max(0, s - 2), s):e]
        if near:
            problems.append({"kind": "agenda", "what": what, "agenda": near})
        elif not found and noted:
            problems.append({"kind": "off_agenda", "what": what})
    for m in ADDRESS.finditer(text):
        found, near = agenda.address(m)
        what = m.group(0).rstrip(".")
        if near:
            problems.append({"kind": "agenda", "what": what, "agenda": near})
        elif not found and noted:
            problems.append({"kind": "off_agenda", "what": what})
    return problems


def check(record: dict, kind: str, pages: list[str] | None, words: frozenset = frozenset(),
          streets: frozenset[str] = frozenset(), agenda: str | None = None, body: str = "",
          meeting_date: str | None = None) -> dict:
    """The fact check of a summary against its document's text, page by page (None for a PDF
    with no text at all). A scan is checked against the model's transcription, if it has one. A
    recording's summary is checked against its machine transcript (pages: the transcript, whole), as
    strictly as a PDF's against its text: what isn't in the transcript isn't shown. streets are the town's
    (pipeline.streets.street_key()), for a recording's misheard street names (misheard_streets()). meeting_date, the
    meeting's (YYYY-MM-DD): for the dates in an agenda's items' actions (item_action_problems()), and the dates a
    recording's summary puts an item off to (put_off_before())."""
    # A PDF's ligatures ("ﬁ", "ﬂ") are one character in its text, where a summary has two: "certiﬁcation",
    # "Ofﬁcers" and "Grifﬁn" are read as "certification", "Officers" and "Griffin" (NFKC, which also reads
    # "…" as "...", and a non-breaking space as a space).
    pages = [LABEL_AFTER.sub(r"\2:\1", unicodedata.normalize("NFKC", p)) for p in pages] if pages else pages
    texted = [p for p in pages or [] if readable(p)]
    if kind == "recording":
        source, doc = "recording", "\n".join(pages or [])
        pages = None
        if not doc.strip():
            return {"version": VERSION, "recording_version": RECORDING_VERSION, "source": "none", "result": "unchecked",
                    "problems": []}
    elif pages and len(texted) == len(pages):
        source, doc = "pdf", "\n".join(pages)
    elif texted:
        source, doc = "partial", "\n".join(pages)
    elif record.get("transcript") and record.get("transcript_source") == "ai":
        source, doc = "ai", unicodedata.normalize("NFKC", record["transcript"])
        pages = None
    else:
        return {"version": VERSION, "source": "none", "result": "unchecked", "problems": []}
    found = facts(doc, spoken=kind == "recording")
    on_agenda = Agenda(agenda) if kind == "recording" and agenda and agenda.strip() else None
    problems = []
    for field in FIELDS[kind]:
        entries = record.get(field) or ([] if field in ("items", "decisions", "discussion") else "")
        for i, text in enumerate(entries if isinstance(entries, list) else [entries]):
            entry = {"entry": i + 1} if isinstance(entries, list) else {}
            for p in check_text(text, doc, *found[:3], words, *found[3:]):
                problems.append({"field": field, **entry, **p})
            problems += [{"field": field, **entry, **p}
                          for p in recording_checks(kind, text, streets, on_agenda, field == "decisions", meeting_date)]
    # Each decision's title (summarize.DECISION_LABELS), held to the document as the decisions are: a title with a
    # number or name the document doesn't have isn't shown, and the decision is shown without it (shown()).
    # It never fails the summary.
    for i, title in enumerate(record.get("decision_titles") or []):
        for p in check_text(title or "", doc, *found[:3], words, *found[3:]):
            if p["kind"] != "tally":
                problems.append({"field": "decision_titles", "entry": i + 1, **p})
        problems += [{"field": "decision_titles", "entry": i + 1, **p}
                     for p in recording_checks(kind, title or "", streets, on_agenda, False, meeting_date)]
    # The short headline, for a list's row (pipeline/row_line.py), held to the document as a decision's title is: one
    # with a number or name the document doesn't have, or that says yes where its decision didn't carry (below), isn't
    # shown, wherever the summary was checked, and the row has another line (shown()). It never fails the summary.
    if record.get("short_headline"):
        problems += [{"field": "short_headline", **p} for p in check_text(record["short_headline"], doc, *found[:3], words, *found[3:])]
        problems += [{"field": "short_headline", **p}
                     for p in recording_checks(kind, record["short_headline"], streets, on_agenda, False, meeting_date)]
    on_page = None
    if kind in QUOTED and "decision_evidence" in record:
        located = Located(doc, SLIPS if kind == "recording" else 0)
        at = page_at(pages, record.get("transcript_pages"))
        on_page = [decision_page(located, (evidence or {}).get("quote"), at)
                   for evidence in record["decision_evidence"][:len(record.get("decisions") or [])]]
        outcomes = []
        for i, (text, evidence) in enumerate(zip(record.get("decisions") or [], record["decision_evidence"], strict=False)):
            whole = {p["what"] for p in problems if p.get("entry") == i + 1 and p["field"] == "decisions"}
            found = anchored(text, evidence or {}, located, words, whole, spoken=kind == "recording")
            if kind == "recording":
                found += recounted((evidence or {}).get("quote") or "", located, body)
            problems += [{"field": "decisions", "entry": i + 1, **p} for p in found]
            # The headline and the summary are held to how the motion ended, where the minutes say it didn't
            # carry, not to the outcome the model gave it.
            # A decision shown without its outcome ("unsaid") holds the headline and the summary to none.
            outcomes.append("denied" if any(didnt_carry(p) for p in found) else
                            None if any(p["kind"] == "unsaid" for p in found) else labeled(text, (evidence or {}).get("outcome")))
        problems += [{"field": "headline", **p} for p in says_outcome(record, record.get("headline") or "", outcomes)]
        problems += [{"field": "short_headline", **p} for p in says_outcome(record, record.get("short_headline") or "", outcomes)]
        problems += [{"field": "summary", **p} for sentence in sentences(record.get("summary") or "")
                     for p in says_outcome(record, sentence, outcomes)]
        if kind == "recording":
            problems += [{"field": "transcript", **p} for p in unlisted(doc, located, [
                (evidence or {}).get("quote") or "" for evidence in record["decision_evidence"]])]
    if kind == "agenda":
        problems += item_action_problems(record, doc, meeting_date, pages)
        problems += item_section_problems(record, doc, pages)
        problems += comment_problems(record, doc, meeting_date)
    # Text that writes about the document the model was given, not about the meeting (input_problems()).
    # Not held against the summary's facts ("hard"): it's hidden by its kind (hides()), checked or not.
    problems += input_problems(record, kind)
    # A vote count the minutes don't give, a number or name far from its decision's quote, and a decision
    # whose result the minutes don't give near its quote, are noted.
    hard = [p for p in problems if p["kind"] not in (*NOTED, "input") and p["field"] not in ("decision_titles", "short_headline")]
    result = "ok" if not hard else ("failed" if source in ("pdf", "recording") else "weak")
    return {"version": VERSION, "source": source, "result": result, "problems": problems,
            **({"pages": on_page} if on_page is not None else {}),
            **({"recording_version": RECORDING_VERSION} if kind == "recording" else {}),
            **({"item_action_version": ITEM_ACTION_VERSION} if kind == "agenda" and record.get("item_actions") else {}),
            **({"item_section_version": ITEM_SECTION_VERSION} if kind == "agenda" and record.get("item_sections") else {}),
            **({"comment_version": COMMENT_VERSION} if kind == "agenda" and record.get("comment") else {})}


def recording_checks(kind: str, text: str, streets: frozenset[str], agenda: Agenda | None, noted: bool,
                     meeting_date: str | None = None) -> list[dict]:
    """A recording summary's text's misheard street names (misheard_streets()), its amounts and addresses held
    to the agenda (against_agenda()), as the site shows the text: with the town's spelling of its streets, and an
    item put off to a date before the meeting's (put_off_before())."""
    if kind != "recording":
        return []
    out = misheard_streets(text, streets) if streets else []
    if agenda:
        out += against_agenda(functools.reduce(lambda t, p: t.replace(p["what"], p["fix"]), out, text), agenda, noted)
    return out + put_off_before(text, meeting_date)


def page_at(pages: list[str] | None, transcribed: list | None):
    """A function from a place in the text the check reads to the page it's on, 1 for the first, or None
    where that isn't known. The PDF's own text is its pages joined by a line break each. A transcription
    is known by page only where a request transcribed one page alone (transcribed: [start in the text,
    first page, last page] for each request, pipeline/summarize.py's transcribe_pdf())."""
    if pages:
        starts = list(itertools.accumulate((len(p) + 1 for p in pages[:-1]), initial=0))
        return lambda at: bisect.bisect_right(starts, at)
    spans = sorted(transcribed or [])
    if not spans:
        return lambda at: None

    def transcribed_page(at: int) -> int | None:
        i = bisect.bisect_right([s[0] for s in spans], at) - 1
        return spans[i][1] if i >= 0 and spans[i][1] == spans[i][2] else None
    return transcribed_page


def decision_page(located: Located, quote: str | None, at) -> int | None:
    """The page a decision's quote starts on (a quote over two pages: the first), or None: where it isn't
    found, where its page isn't known, or where the same words are found on more than one page."""
    quote = (quote or "").strip()
    found = {at(s) for s, _ in located.find(quote)} if quote else set()
    return found.pop() if len(found) == 1 and None not in found else None


# A word broken at a line's end with a hyphen ("Go-\nNorth"), a soft one or a hyphen's own character, read whole too.
LINE_BREAK_HYPHEN = re.compile(r"(?<=[^\W\d_])[-\u00ad\u2010][^\S\n]*\n\s*(?=[^\W\d_])")
# An amount with a space after each thousands comma ("$12, 931, 640", "$28, 949.06"): after a dollar sign, or with two
# groups or more, so a list's numbers ("items 3, 456", "March 3, 100 residents") aren't read as one. And an amount's
# cents with a space after the point ("$ 575, 578. 50", "$ 6,032. 50"), two figures and no more, where the amount itself
# is spaced as these PDFs space it (after its dollar sign or its commas): a point and a space after an amount written
# plainly ("$6,032. 50 residents attended") or with no dollar sign are as likely a sentence's end and the next one's
# number. A spaced amount at a sentence's end before a number of two figures is still read with them as its cents.
SPACED_CENTS = r"(?:\.[^\S\n]*\d{2})?(?!\d)"
SPACED_THOUSANDS = re.compile(r"\$\s*\d{1,3}(?:,[^\S\n]+\d{3})+" + SPACED_CENTS +
                              r"|\$[^\S\n]+\d{1,3}(?:,\d{3})+\.[^\S\n]+\d{2}(?!\d)"
                              r"|(?<![\d,])\d{1,3}(?:,[^\S\n]+\d{3}){2,}(?!\d)")


def facts(doc: str, spoken: bool = False) -> tuple:
    """What check_text() looks for in a document (or a passage of one): its numbers, amounts,
    text without spaces, dates, money, and scaled amounts. spoken: a recording's transcript, whose money is also what a
    speaker gives without "dollars" (spoken_money()), which the summary gives with its currency ("the sticker fee at 50
    a year" is "$50"). An amount of $1,000 or more is found wherever it is (number_found()), "$" or not."""
    # Numbers some PDFs' text breaks up ("$14,000,0 00", "$12, 931, 640", a space after each thousands comma) are
    # read joined too.
    joined = re.sub(r"(\d,\d{1,2})\s+(\d)", r"\1\2", doc)
    joined = SPACED_THOUSANDS.sub(lambda m: re.sub(r"[^\S\n]+", "", m.group(0)), joined)
    # The text without spaces, and again with the words broken at a line's end whole, apart from it by a character no
    # summary's word has, so nothing is found across the two.
    unbroken, broken = LINE_BREAK_HYPHEN.subn("", doc)
    text = squashed(doc) + ("\0" + squashed(unbroken) if broken else "")
    return ({v for v, _, _ in numbers(doc)} | {v for v, _, _ in numbers(joined)},
            sorted(set(amounts(doc)) | set(amounts(joined))), text, document_dates(doc),
            (spoken_money if spoken else money)(doc) | money(joined), scaled_amounts(doc))


# ---- Decisions anchored to the minutes -----------------------------------------------

OUTCOMES = ("approved", "denied", "tabled", "continued", "referred", "recommended", "withdrawn", "other")
# Characters of the minutes before a quote, and after, that a decision's numbers and names may be in:
# the motion usually comes before the vote.
BEFORE, AFTER = 3000, 300
# What a quote may skip of the document's text in one place (a page header, a line number), and in all;
# and how far after a motion a quote cut with "..." may find how it ended (a few pages of discussion).
GAP, GAPS, LATER = 150, 300, 12000
# What a quote may not skip (GAP), nor pass over to find its last words in another order (IN_ORDER): a "not" just before
# its next word, which turns that word round ("did pass" isn't found in "did not pass", "can approve" in "cannot
# approve" or "can't approve", "did carry" in "didn't carry"). Only one right before the word, with nothing between but
# spaces and a line's number ("did not\n12\npass"): a roll call's "Councilor Ruiz, not present." or "Opposed? No."
# between two of a quote's names is the document's own aside.
NOT_SKIPPED = re.compile(r"(?:\b(?:not|never)|n['’]t|^n?['’]t|^nt)(?:\s+\d{1,4})*\s*$", re.I)
# A quote's last words may be in another order than the PDF's text has them (a roll call the model read
# as the page shows it, "Yea: 3 - Colon Hayes, Sica and Winslow", where the text has "Yea: Colon Hayes,
# Sica and Winslow3"), once at least this many of its words, and half of them, are found in order: each
# of the rest must be in the next stretch of the document.
IN_ORDER, REST = 12, 600
# A recording's transcript is a machine's hearing of the meeting, and its summary's quotes slip from it by a word
# ("Um, hearing no clear consensus" where the transcript has no "um"; "via voice voice" for "via voice vote"): a
# recording's quote is found with up to SLIPS of its words slipped, one in each SLIP_WORDS of its words. A slip is only
# a word the transcript leaves out that says nothing (FILLERS, or the word before it said again), or a name it hears
# another way, spelled nearly the same (near_spelling(): a capitalized word of the transcript, its first letter, and at
# most SLIP_EDITS letters apart, "Councillor" for "Councilor", "Sica" for "Seca"). Never a word that holds a figure, a
# date, or that the check reads for an outcome or a vote (slip_guarded()), in the quote or in the transcript.
SLIPS, SLIP_WORDS, SLIP_EDITS = 2, 6, 2
FILLERS = frozenset("um uh er ah oh so and well now then but alright right yeah just like".split())
# And how many places a recording's quote's next part (after "...") is tried at, in order, where its first words are heard.
LATER_TRIES = 10
SLIP_GUARDED = re.compile(r"\d|^(?:not?|n't|never|nays?|yeas?|yes|ayes?|opposed?|against|favou?r|abstain\w*|carr(?:y|i\w*)|"
                          r"fail\w*|pass\w*|okay|ok|second\w*|motion|zero|one|two|three|four|five|six|seven|eight|nine|ten|"
                          r"eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
                          r"million|billion|none|all|without|objection|kept|keep\w*|remain\w*|sen[dt]\w*|forward\w*|"
                          r"advanc\w*|submit\w*|return\w*|remov\w*|pull\w*|rescind\w*|recommend\w*|next|agenda|"
                          r"den\w*|defeat\w*|reject\w*|unanim\w*|veto\w*|"
                          r"jan\w*|feb\w*|mar\w*|apr\w*|may|june?|july?|aug\w*|sept?\w*|oct\w*|nov\w*|dec\w*|"
                          r"mon\w*|tue\w*|wed\w*|thu\w*|fri\w*|sat\w*|sun\w*|today|tonight|tomorrow|yesterday)$", re.I)
# Work a recording's quote may take to be found from each place it may start, and in all (Located.match() calls): past
# it, it isn't found there, or at all.
MATCH_CALLS, ALL_CALLS = 300, 3000
# What a "..." part of a recording's quote, tried past the first place its words are heard, isn't taken past: a
# motion's result and then another motion, or an item's heading (Located.ended()).
CARRIED = re.compile(r"\b(?:motion|it|that|order|item|vote)\s+(?:has\s+|is\s+)?(?:pass(?:es|ed)|carri(?:es|ed)|adopted|approved)\b",
                     re.I)
# A motion that didn't carry, in the minutes' words: "the motion failed", "Motion fails (2-3)", "MOTION TO
# RECONSIDER FAILS", "failed by a vote of 3-8", "was defeated", "did not carry", "voted not to". Failing
# about something else ("plants must be replaced if they fail") isn't.
FAILED = re.compile(r"\b(?:motion|vote|order|it|amendment|petition|resolution|request|proposal|recommendation)\b"
                    r"(?:\W+\w+){0,8}?\W+(?:fail(?:s|ed)|(?:was|were)\s+(?:defeated|rejected))\b|"
                    r"\bfail(?:s|ed)\s+(?:by|on|to\s+(?:carry|pass|receive|get)|for\s+lack|\d|\()|"
                    r"\b(?:defeated|rejected)\s+(?:by|on|\d|\()|"
                    r"\bnot\s+(?:carr|pass|adopt|approv|accept|grant|recommend|prevail)\w*|"
                    r"\bvoted\s+not\b|\bdid\s+not\s+(?:carr|pass)\w*", re.I)
# A decision or quote that says no: a failed motion, a denial, a decision's verb with "not". A "not"
# elsewhere is part of what was decided ("there is not an increase in the nonconformity", "not to exceed").
SAYS_NO = re.compile(FAILED.pattern + r"|\bden(?:y|ied|ies|ying)\b|\bdisapprov\w*|\bdeclin(?:e|ed|ing)\b|"
                     r"\b(?:not|never)\s+(?:to\s+)?(?:approv|adopt|accept|grant|pass|carr|recommend|support|allow|issu|deem|"
                     r"endors|award|appoint|confirm|move|proceed)\w*|n't\s+(?:approv|adopt|accept|grant|pass|carr|recommend)\w*", re.I)
# A clause that's a condition: "if that is not accepted by the borrower, proceed with the payment plan".
CONDITION = re.compile(r"\b(?:if|unless|should|in\s+case)\b[^.;:,]*$", re.I)


# A veto overridden: what passed over a mayor's disapproval. Waltham's council "approved notwithstanding the disapproval
# of the Mayor"; "over the Mayor's disapproval", "overrode the Mayor's disapproval", "despite the Mayor's objection",
# "the disapproval was overridden". The disapproval isn't the decision's no: it's left out of what's read for one
# (unvetoed()), but only where the text says the override carried: in its own words ("overrode", "overridden"), or with
# a yes beside it ("approved notwithstanding ..."). An override that didn't ("failed to override", "lacked the votes to
# override", "Voted 7-6 to override ..., short of two-thirds") keeps its no.
VETO = r"(?:(?:the|a|an|his|her|its|their)\s+)?(?:[\w.-]+(?:'s|’s|s’)\s+|mayoral\s+)?(?:disapproval|vetoe?s?|objections?)\b"
OVERRIDDEN = re.compile(rf"\b(?:notwithstanding|despite|over|over-?rid(?:e|es|ing)|over-?rode)\s+{VETO}"
                        rf"(?:\s+of\s+(?:the\s+)?[\w.'’-]+)?|\b{VETO}\s+(?:was|were|has\s+been|had\s+been|being)\s+over-?ridden\b",
                        re.I)
NOT_OVERRIDDEN = re.compile(r"\b(?:fail\w*|not|never|n't|refus\w*|declin\w*|unable|insufficient)\s+(?:\w+\s+)?(?:to\s+)?$", re.I)


def unvetoed(text: str) -> str:
    """A decision's or headline's text without a veto it says it overrode (OVERRIDDEN)."""
    found = [m for m in OVERRIDDEN.finditer(text) if not NOT_OVERRIDDEN.search(text[max(0, m.start() - 40):m.start()])]
    if not found:
        return text
    yes = bool(SAYS_YES.search(PROPOSED.sub(" ", OVERRIDDEN.sub(" ", text))))
    for m in reversed(found):
        if yes or re.search(r"\bover-?(?:rode|ridden)\b", m.group(0), re.I):
            text = text[:m.start()] + " " + text[m.end():]
    return text


def says_no(text: str) -> bool:
    """Whether a decision or quote says no (SAYS_NO), outside a condition: Nashua's "a three-part motion: accept
    a one-time payment if it satisfies 100% of the principal; ... if that is not accepted, proceed" was approved. A
    veto it overrode isn't its no (unvetoed())."""
    text = unvetoed(text)
    return any(not CONDITION.search(text[:m.start()]) for m in SAYS_NO.finditer(text))


# A decision that says no, in the model's own words, which are about how it ended: "Rejected a motion to
# pass ...", "Motion to approve the June 4 minutes failed", "voted down a motion to adopt".
DECISION_NO = re.compile(SAYS_NO.pattern + r"|\b(?:fail(?:s|ed)|reject(?:s|ed)|defeat(?:s|ed)|voted\s+down|turned\s+down)\b", re.I)
# A motion a decision names by what it would have done, to deny or to approve, that it says didn't carry: "Motion to
# deny the sign at 44 Broadway with conditions failed 0-3", "the motion to adopt the order was defeated", "Defeated a
# motion to deny the permit". Said of a decision whose outcome is the motion's own (denied, or approved), the decision
# tells a reader the opposite of its outcome (against_itself()). Its verb comes right after "to": a motion to
# reconsider, table or amend a motion to deny that failed isn't one. Between the motion and its end, no other motion or
# clause (a semicolon), and no more than a sentence's worth of words.
MOTION_VERBS = {"denied": r"den(?:y|ial\s+of)|reject|disapprove|decline",
                "approved": r"approv(?:e|al\s+of)|adopt|accept|grant|pass(?!\s+over\b)|authorize|award|issue|ratify|confirm|endorse"}
# "To formally deny the application"; not a motion to deny a motion ("to deny reconsideration").
MOTION_TO = r"\b(?:motion|vote)\s+to\s+(?:\w+ly\s+)?(?:{verbs})\b(?!\s+(?:reconsideration|(?:the|a)\s+motion)\b)"
# The motion's end: what follows its "failed" is the sentence's end, a count, or how it failed ("failed for lack of a
# second", "failed to carry", "failed due to a tie vote"), not what it's about ("the sign that failed inspection").
MOTION_FAILED = (r"(?:fail(?:s|ed)|(?:was|were)\s+(?:defeated|rejected|voted\s+down|unsuccessful)|"
                 r"did\s+not\s+(?:carry|pass|prevail|succeed)|didn't\s+(?:carry|pass|succeed)|"
                 r"(?:was|were)\s+not\s+(?:carried|adopted|approved|passed)|lost(?=\s*,?\s*\d))"
                 r"(?=\s*(?:$|[.,;:(\d]|by\b|on\b|for\s+lack\b|to\s+(?:carry|pass|receive|get|win|gain)\b|unanimous\w*|"
                 r"with\b|in\s+a\b|due\s+to\b|after\s+a\b))")
# How it failed, after "failed", that's no yes of its own: "failed to pass", "failed to receive approval".
FAILED_TAIL = re.compile(r"\s*to\s+(?:carry|pass|receive|get|win|gain)\b[^.,;:]*", re.I)
MOTION_DEFEATED = r"\b(?:defeat(?:s|ed)|reject(?:s|ed)|voted\s+down|turned\s+down)\s+(?:a|the)\s+"
# Between the motion's verb and its end, the words of what it's about: one more sentence ends there, a reason given
# ("because the septic system failed") may be where its "failed" is, and an abbreviation's period ("Mr. Smith", "St.
# Mary's") isn't a sentence's end.
MOTION_GAP = (r"(?:(?!\bmotions?\b|\b(?:because|since|which|that|when|whereas|due\s+to|given)\b)[^.;!?]|"
              r"(?:(?<=\b(?-i:[A-Z]))|(?<=\b(?-i:Mr|Ms|Dr|St|Mt|Ft|Jr|Sr|No|Rd))|(?<=\b(?-i:Mrs|Ave)))\.|\.(?=\s*[\da-z])){0,200}?")
# What says the decision ended another way than the motion did: another motion, a vote taken again, its own ending.
ANOTHER_ENDING = re.compile(r"\bmotions?\b|\bvot(?:e|es|ed|ing)\s+(?:again|then|instead)\b|\bthen\b|\blater\b|\binstead\b|"
                            r"\bcarri(?:ed|es)\b|\bprevail\w*|\bsuccessful\b", re.I)


def against_itself(text: str, outcome: str) -> str | None:
    """A decision that says its own motion didn't carry, where its outcome is what that motion would have done:
    "Motion to deny the Wing Stop sign at 44 Broadway with conditions failed 0-3", denied, tells a reader the sign was
    approved; "Defeated a motion to approve the minutes", approved. The motion's words, or None. Only a decision about
    the one motion is read: one with another motion or ending (ANOTHER_ENDING), or that says its outcome outside the
    motion's own words ("A motion to deny failed 1-2; the board denied it on a new motion, 3-0"), may be about how the
    decision ended after it. A yes beside a denial (or a no beside an approval) only says the same as the motion's end:
    "Motion to deny the sign failed 0-3, so the sign was approved"."""
    if outcome not in MOTION_VERBS:
        return None
    motion = MOTION_TO.format(verbs=MOTION_VERBS[outcome])
    m = re.search(rf"{motion}{MOTION_GAP}\b{MOTION_FAILED}|{MOTION_DEFEATED}{motion}", text, re.I)
    if not m:
        return None
    after = FAILED_TAIL.sub("", text[m.end():], count=1) if FAILED_TAIL.match(text[m.end():]) else text[m.end():]
    rest = text[:m.start()] + " " + after
    same = DECISION_NO if outcome == "denied" else SAYS_YES
    if ANOTHER_ENDING.search(rest) or same.search(rest):
        return None
    return " ".join(m.group(0).split())


# What the decision and the quote each say, for an outcome that has words of its own.
# A committee keeping an item, with words between: Somerville's "Kept the pay-to-play ordinance amendment in committee",
# Biddeford's "moved that the matter remain in committee", "keep the paper in Committee".
IN_COMMITTEE = r"\b(?:kept|keep(?:s|ing)?|remains?|remained|stays?|stayed|leave|left)\s+(?:\S+\s+){0,8}?in\s+committee\b"
# A body an item is sent on to, after "to": the full board, one known by its letters ("to TLSS", "to O&A"), or by the
# kind of body it is ("to Council as a whole", "to City Council", "to the Board of Finance", "to Planning and Legal", "to
# the Technology and Utilities SC", "to the manager"). Not any capitalized word: "return to Open Session".
BODY = (r"(?:the\s+|a\s+)?(?:full\s+|joint\s+)?(?:(?-i:[A-Z][A-Z&]+\b)|(?:[\w&]+\s+){0,4}?(?:city\s+|town\s+)?"
        r"(?:council|committee|subcommittee|sc|board|commission|legal|law\s+department|counsel|solicitor|manager|administrator|"
        r"administration|public\s+hearing|planning)\b)")
SAYS = {
    # "Held in the Finance and Property Committee", Somerville's "Kept in committee": a committee keeping an
    # item is tabling it, or continuing it to a later meeting.
    "tabled": re.compile(r"\b(?:tabl(?:e|ed|ing)|postpon\w*|h[eo]ld)\b|on\s+the\s+table|" + IN_COMMITTEE, re.I),
    # "Held until the next meeting, under the rules": Salem's council, an appointment carried to its next meeting.
    # Gloucester's "(cont. to October 7, 2026)", Lowell's "put over to next meeting", Methuen's policies on
    # "Hold for review", Waltham's hearings "recessed ... to date certain", "delayed ... until the October
    # meeting", "we will come back to this next time", "bring the Policy back with amendments". "This hearing was
    # moved to next month", "Motion to move Application #2577 to the October 26, 2026, regular meeting", "Leave on
    # agenda for another month", "This item will remain on the agenda for October", "added to the next agenda".
    "continued": re.compile(r"\b(?:continu\w*|postpon\w*|reschedul\w*|defer\w*|delay\w*|revisit\w*)|" + IN_COMMITTEE + "|"
                            r"\bcont\.?\s+(?:to|until)\b|\b(?:put|carr(?:y|ied))\s+over\b|\bon\s+hold\b|"
                            r"\b(?:hold|held)\s+(?:it\s+)?(?:for|until|pending|over)\b|\brecess\w*\b[^.;]{0,80}?\b(?:until|to)\b|"
                            r"\bnext\s+time\b|\bbr(?:ing|ought)\s+(?:\S+\s+){0,4}?back\b|"
                            r"\b(?:at|to|until)\s+(?:the|a|its)\s+(?:next|following|later|future)\s+(?:\S+\s+){0,2}?meeting|"
                            r"\bh[eo]ld\b[^.;]{0,150}?\b(?:until|till|to)\s+(?:the\s+|its\s+)?(?:next|following)\s+(?:\w+\s+)?meeting|"
                            rf"\bmov(?:e|ed|es|ing)\s+(?:\S+\s+){{0,8}}?to\s+(?:(?:the|a|its)\s+)?(?:(?:next|following|later|future)\s+"
                            rf"(?:(?!item|order|business|topic|matter)\S+\s+){{0,2}}?(?:meeting|month|agenda|date|session|week)\b|{MONTH}\s+\d)|"
                            r"\b(?:remain\w*|stays?|stayed|keep(?:s|ing)?|kept|leave|left)\s+(?:\S+\s+){0,6}?on\s+(?:the\s+)?agenda\b|"
                            r"\b(?:next|future|later)\s+agenda\b", re.I),
    # A committee's item sent on to the body it reports to: "will move forward to the full board for consent"
    # (Wallingford's Board of Education committees), "forwarded to the full council"; Somerville's council
    # "Placed on file and sent for discussion" to a committee.
    "referred": re.compile(r"\b(?:refer\w*|remand\w*|re-?commit\w*)|\bsen[dt]\s+(?:it\s+)?(?:back\s+)?to\b|"
                           r"\bsen[dt]\s+for\s+(?:discussion|recommendation)\b|"
                           # Nashua's ordinances "assigned to the PERSONNEL/ADMINISTRATIVE AFFAIRS COMMITTEE", "to send the
                           # Cafeteria Reports (4.2) to the full Board", "To return 30 Cross Street to the City Council".
                           r"\bassign\w*\s+to\b|\b(?:sen[dt]|return\w*)\s+(?:\S+\s+){1,6}?to\s+the\b|"
                           r"\bforward(?:ed|s|ing)?\s+(?:\w+\s+){0,3}?(?:to\s+the\s+full\b|for\s+(?:consent|approval|action)\b)|"
                           # Sent on to a body by name: "send this to TLSS", "advance this to City Council", "forward a
                           # request for a bid waiver to the Board of Finance", "submit the ordinance ... to the City
                           # Council", "move the union contract forward to the town", "move that topic along to the full
                           # board".
                           r"\b(?:sen[dt]|sending|forward\w*|advanc\w*|submit\w*|resubmit\w*|transmit\w*|return\w*)\s+"
                           r"(?:\S+\s+){0,10}?to\s+" + BODY + "|"
                           r"\bmov(?:e|ed|es|ing)\s+(?:\S+\s+){0,8}?(?:forward|along|on)\s+(?:\S+\s+){0,3}?(?:to|for)\s+" + BODY + "|"
                           r"\bmov(?:e|ed|es|ing)\s+(?:\S+\s+){0,8}?to\s+the\s+full\b", re.I),
    "recommended": re.compile(r"\b(?:recommend\w*|favou?rabl\w*)", re.I),
    # "Policy JIH was removed", "Policy BBBA is being pulled", "Item pulled", "rescinded his motion", "that's been
    # rescinded". Not an item pulled from the consent agenda to be voted on alone, nor a vote to rescind another.
    "withdrawn": re.compile(r"\bwithdr\w*|\b(?:was|were|is|are|been|being)\s+(?:\w+\s+)?(?:removed|pulled)"
                            r"(?=\s*(?:[.;,)]|$|from\s+(?:the\s+)?(?:agenda|warrant|list|consideration|calendar|docket)\b|"
                            r"by\s+the\s+(?:applicant|petitioner|sponsor|administration)\b))(?![^.;]{0,60}\bconsent\b)|"
                            r"\bremov\w*\s+(?:\S+\s+){0,8}?(?:from|off)\s+(?:the\s+)?(?:\S+\s+){0,3}?(?:agenda|warrant|list|"
                            r"consideration|calendar|docket)\b|\bremov\w*\s+article\b|:\s*remov(?:e|ed)\b|\bitem\s+pulled\b|"
                            r"\bpulled\s+(?:\S+\s+){0,4}?from\s+(?:the\s+)?agenda\b(?![^.;]{0,60}\bconsent\b)|"
                            r"\b(?:take|took|taken)\s+(?:\S+\s+){0,6}?off\s+the\s+agenda\b|"
                            r"\brescind\w*\s+(?:his|her|their|its|the|this|that)\s+(?:own\s+)?motion\b|"
                            r"\b(?:motion|it|that)(?:'s|\s+(?:is|was|has))?\s+(?:been\s+)?rescinded\b", re.I),
}


def in_its_words(outcome: str, text: str, quote: str) -> bool:
    """Whether a decision and its quote each say its outcome in the outcome's own words (SAYS)."""
    return bool(SAYS[outcome].search(text) and SAYS[outcome].search(quote))


# Outcomes whose words may stand for each other's: an item held is tabled or continued, a committee's
# recommendation is sent on to its body, and an item referred comes back at a later meeting.
AKIN = {"tabled": {"continued"}, "continued": {"tabled", "referred"}, "referred": {"recommended", "continued"},
        "recommended": {"referred"}}
# The item denied, in a quote: "that the permit be denied", "voted to deny".
DENIED = re.compile(r"\b(?:be|was|were|is|been)\s+(?:\w+\s+)?(?:denied|rejected|defeated)\b|"
                    r"\bvot(?:e|ed|es)\s+(?:unanimously\s+)?to\s+(?:deny|reject)\b|\bvoted\s+not\s+to\b|"
                    r"\b(?:denied|rejected|defeated|disapproved)\s+(?:the|a|an|this|that|his|her|its|their)\b", re.I)
# A yes that is the item's, not only the motion's: an item tabled, continued or withdrawn wasn't also approved. Not
# "passed" or "carried" (a motion to hold carries), nor "ok"; but an item's own mark, "JLB: Hold Harmless agreement
# PASSED", "RESULT: PASSED".
ITEM_YES = re.compile(r"\b(?:approv(?:e|ed|es|ing)|adopt(?:s|ed|ing)?|accept(?:s|ed|ing)?|authoriz(?:e|ed|es|ing)|"
                      r"ratif(?:y|ied|ies)|endors(?:e|ed|es)|confirm(?:s|ed|ing)?|enact(?:s|ed|ing)?|ordain(?:s|ed|ing)?)\b|"
                      # Not a name: "seconded by Councilor Grant".
                      r"(?-i:\b(?:grant(?:s|ed|ing)?|award(?:s|ed|ing)?|(?:Grant|Award)(?:ed|ing)|GRANT(?:S|ED|ING)?|"
                      r"AWARD(?:S|ED|ING)?)\b)|(?<!MOTION )(?-i:\bPASSED\b)", re.I)

# A yes to a committee's report or its recommendation, not to the item: "voted to accept the report and adopt the
# recommendation" (Salem's council, for an item its committee kept), "accepted the Finance Committee's report". It says
# whatever the report recommends, which may be to keep, table or refer the item. Not "approve the plan with the
# recommendations", where the item is what's approved.
REPORT_YES = re.compile(r"\b(?:approv|adopt|accept|endors|confirm|ratif)\w*\s+(?:(?!(?:with|and|as|subject|including|per|of)\b)"
                        r"[\w'’-]+\s+){0,3}?(?:report|recommendation)s?\b", re.I)


def item_yes(quote: str, pattern: re.Pattern = ITEM_YES, verb: int | str = 0) -> re.Match | None:
    """The first of a quote's words for a yes (pattern) whose verb (that group of it) isn't a yes to a report or a
    recommendation (REPORT_YES)."""
    reports = [(r.start(), r.end()) for r in REPORT_YES.finditer(quote)]
    return next((m for m in pattern.finditer(quote) if not any(a <= m.start(verb) < b for a, b in reports)), None)


def says_otherwise(outcome: str, text: str, quote: str) -> str | None:
    """Where a decision and its quote don't both say its outcome in its words (SAYS), what says another: the
    decision's own first word, a yes or a no, where its words lack the outcome's ("Approved ...", referred; not
    "Accepted the report and referred it"); in the quote, lacking the outcome's words, the item denied ("that the
    permit be denied", continued; not a word of no in its title, "Inspection of failed septic systems"), the item
    approved for an outcome that can't go with that (tabled, continued, withdrawn:
    "that the Order be approved. The motion carried", tabled), or another outcome's own words ("JLA: Removed",
    continued). Not a recommendation, which goes with any outcome, nor a motion named for what it would do
    (PROPOSED). Not the item approved, for an outcome referred or recommended: a committee approves what it sends
    on ("to approve the proposed revisions ... and forward this item to the full Board"). None where nothing does."""
    first = re.match(r"\W*(\w+)", text)
    if first and not SAYS[outcome].search(text) and (
            SAYS_YES.fullmatch(first.group(1)) or DECISION_NO.fullmatch(first.group(1))):
        return first.group(1)
    if SAYS[outcome].search(quote):
        return None
    # Not what a motion or a warrant article would do: "To see if the Town will vote to authorize".
    said = re.sub(r"\bvote\s+to\s+\w+", " ", PROPOSED.sub(" ", quote), flags=re.I)
    if no := DENIED.search(said):
        return no.group(0)
    if outcome in ("tabled", "continued", "withdrawn") and (yes := item_yes(said)):
        return yes.group(0)
    for other in SAYS:
        if other not in (outcome, "recommended", *AKIN.get(outcome, ())) and (found := SAYS[other].search(said)):
            return found.group(0)
    return None


# Worcester's council: an item a councilor holds is marked "Held Under Privilege – Rosen" (or "Held Under Privilege as
# Amended – King", "Held Under Privilege - Petty (See Item #8a CC)") on a line of its own, and taken up at the next
# regular meeting, under that heading. Only that line counts as continued (held_under_privilege()): not a motion to
# "Hold the Item Under Privilege", which can fail; not the heading ("11. HELD UNDER PRIVILEGE") of the items held at
# the last meeting; nor an item's note of its earlier holds, "(Held Under Privilege - King October 6, 2026 and ...)".
# A councilor's name: capitalized words, none of them a month's name (an earlier hold's date, "- Petty November") or
# "and" (a note of more holds, "- Petty And").
HELD_NAME = (r"(?!(?:and|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
             r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?(?![\w'’-]))(?-i:[A-Z])[\w'’.-]*")
HELD_LINE = re.compile(r"held\s+under\s+privilege(?:\s+as\s+amended)?\s*[-–—]\s*" + HELD_NAME + r"(?:\s+" + HELD_NAME + r")?"
                       r"(?:\s*\(\s*see\s+item\s+#?\s*\w+(?:\s+\w+)?\s*\))?", re.I)
# A decision's own words for it: "Held the rodeo draft ordinance under privilege".
HELD_TEXT = re.compile(r"\bheld\b[^;]{0,150}?\bunder\s+privilege\b", re.I)


def held_under_privilege(text: str, doc: str, places: list[tuple[int, int]]) -> bool:
    """Whether a decision says it was held under privilege (HELD_TEXT), and its quote is, at one of the places it's
    found in the minutes, from the start of a line that is a councilor's hold at this meeting and nothing else (HELD_LINE), after a
    line that doesn't leave a note of earlier holds open ("(", "and")."""
    if not HELD_TEXT.search(text):
        return False
    for s, _ in places:
        # The line the quote starts on, not another item's hold the quote runs on into; the quote can run on past it
        # (into a page's header).
        start, stop = doc.rfind("\n", 0, s) + 1, doc.find("\n", s)
        line = doc[start:len(doc) if stop < 0 else stop].strip()
        if HELD_LINE.fullmatch(line) and not re.search(r"(?:\(|\band)$", doc[:start].rstrip(), re.I):
            return True
    return False


# Methuen's School Committee policy subcommittee marks a policy it keeps for a later meeting "HOLD", after the policy's
# code or alone, with what it waits for or not ("JL: HOLD", "IKB- HOLD", "- HOLD", "JFABC: HOLD contingent on title",
# "JI: HOLD for questions about rights listed"), or "Hold for review by our nurses". Only a quote that's that mark and
# nothing more (HOLD_MARK): "HOLD" in capitals, alone or with what it waits for ("for", "pending", "until",
# "contingent"), as the minutes mark a policy PASSED or REMOVED; or "Hold for ... review". Not a "hold" in a sentence
# ("hold a hearing", "household", "TO HAVE AND TO HOLD", "HOLD-HARMLESS AGREEMENT", "HOLD PUBLIC HEARING"). A mark with
# a policy's code is that policy's: the decision names the code; a mark without one isn't a decision's that names a code.
HOLD_MARK = re.compile(r"(?:-\s*)?(?:(?P<code>[A-Z][\w.-]{0,19}?)\s*[:-]\s*)?"
                       r"(?:HOLD(?:\s+(?:for|pending|until|contingent)\b[^.;\n]*)?|[Hh]old\s+for\s+[^.;\n]*?\breview\b[^.;\n]*)\.?")
# A policy's code, as the subcommittee writes it: "JL", "JLCDC", "JJF-R", "J-1.2".
POLICY_CODE = re.compile(r"(?<![\w-])(?:[A-Z]{2,6}(?:-[A-Z\d]+(?:\.\d+)*)?|[A-Z]-\d+(?:\.\d+)*)(?![\w-])")
# The decision's words for it: "Held policy JL for further review", "held ... pending legal review" (HELD_FOR), or the
# words for continued (SAYS). Not just "held ... for": "Held a vote for policy JL".
HELD_FOR = re.compile(r"\bheld\b[^.;]{0,150}?\b(?:for\s+(?:\S+\s+){0,4}?(?:review|input|advisement|questions?|edits|"
                      r"language|consultation)\b|for\s+now\b|pending\b|until\b|contingent\b)", re.I)


def held_for_review(text: str, quote: str) -> bool:
    """Whether a decision is a policy held for a later meeting: its quote is the minutes' mark for it (HOLD_MARK), with
    the policy's code the decision names or none, and its words say it was held for review (HELD_FOR) or continued."""
    mark = HOLD_MARK.fullmatch(quote.strip())
    if not mark or not (HELD_FOR.search(text) or SAYS["continued"].search(text)):
        return False
    code = mark.group("code")
    named = {c.lower() for c in POLICY_CODE.findall(text)}
    return code.lower() in named if code else not named


# A vote's count in the minutes' words: "5-0", "3 in favor, 2 opposed", "Yea: 10 ... Nay: 1",
# "In Favor: 2 ... In Opposition: 3", "2 yea to 11 nay"; a roll call's names before each count, as
# Nashua's minutes give it ("Yea: Alderman Thibeault, ... Alderwoman Kelly 6 Nay: Alderman Johnson 1");
# and each count in words and figures, as Salem's boards give it ("four (4) in favor (Nina Vyedin, ...)
# and one (1) opposed (Ellen Simpson)", "none (0) in favor and five (5) opposed").
COUNTS = (
    re.compile(r"(\d{1,2})\s+(?:votes?\s+)?(?:yeas?|yeah|ayes?|yes|in\s+favou?r)(?:\s*\([^)]{0,300}\))?\W+(?:and\s+|to\s+|with\s+)?(\d{1,2})\s+"
               r"(?:votes?\s+)?(?:nays?|noes|no|opposed|against|in\s+opposition)\b", re.I),
    re.compile(r"\b(?:yeas?|ayes?|in\s+favou?r)\s*:\s*(\d{1,2})\b.{0,600}?\b(?:nays?|noes|opposed|(?:in\s+)?opposition)\s*:\s*(\d{1,2})\b",
               re.I | re.S),
    re.compile(r"\b(?:yeas?|ayes?)\s*:[^\d:]{0,400}?(?<![\d,.])(\d{1,2})\s+(?:nays?|noes)\s*:[^\d:]{0,200}?(?<![\d,.])(\d{1,2})(?![\d,.]\d)",
               re.I | re.S),
    re.compile(r"\(\s*(\d{1,2})\s*\)\s+(?:votes?\s+)?in\s+favou?r(?:\s*\([^)]{0,300}\))?\W+(?:and\s+|to\s+|with\s+)?[a-z]+\s*"
               r"\(\s*(\d{1,2})\s*\)\s+(?:votes?\s+)?(?:opposed|against|in\s+opposition)\b", re.I),
)


# A vote's words right before a bare count ("voted 5-0", "carried (4-1)", "failed 3-8", "by a vote of 3-8",
# "roll call 9-5", "Vote: 4-0"), or right after it ("a 5-0 vote").
BEFORE_COUNT = re.compile(r"\b(?:vot\w*|carri\w*|pass(?:ed|es)?|fail\w*|roll\s+call|tally|count)\b:?[^.;:\n\d]{0,15}$", re.I)
AFTER_COUNT = re.compile(r"^\s*\)?\s*(?:vote|roll\s+call)\b", re.I)


def votes_for_against(quote: str) -> tuple[int, int] | None:
    """The first count in a quote, for and against."""
    for pattern in COUNTS:
        m = pattern.search(quote)
        if m:
            return int(m.group(1)), int(m.group(2))
    # A bare count ("7-0") only beside a vote's words, since "3-4 bedroom units" and "ages 5-12" aren't votes.
    for m in TALLY.finditer(quote):
        if BEFORE_COUNT.search(quote[max(0, m.start() - 30):m.start()]) or AFTER_COUNT.search(quote[m.end():m.end() + 15]):
            return int(m.group(1)), int(m.group(2))
    return None


# A count as a chair says it, in a recording's transcript: "Seven in the affirmative, none in the negative",
# "six affirmative, one of the negative", "7, the affirmative, none, the negative". A word the transcript
# misheard ("Assembly affirmative") isn't a count, and that vote is left without one.
NUMBER_WORDS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve "
                                           "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
NUMBER_WORDS.update(none=0, no=0, nobody=0, nil=0)
SPOKEN_COUNT = re.compile(r"\b(\w+)\W+(?:(?:in|the|of)\W+){0,2}affirmative\W+(\w+)\W+(?:(?:in|the|of)\W+){0,2}negative\b",
                          re.I)


def spoken_number(word: str) -> int | None:
    word = word.lower()
    if word.isdigit() and len(word) <= 2:
        return int(word)
    return NUMBER_WORDS.get(word)


@functools.lru_cache(maxsize=4)
def document_votes(doc: str) -> set[tuple[int, int]]:
    """Every count, for and against, the document writes out in words, or a chair says (SPOKEN_COUNT)."""
    found = {(int(m.group(1)), int(m.group(2))) for pattern in COUNTS for m in pattern.finditer(doc)}
    for m in SPOKEN_COUNT.finditer(doc):
        yes, no = spoken_number(m.group(1)), spoken_number(m.group(2))
        if yes is not None and no is not None:
            found.add((yes, no))
    return found


# Where a quote's sentence ends and the next begins: a period, then a capital letter or a figure.
SENTENCE_END = re.compile(r"(?<=[a-z0-9)][.!?])\s+(?=[A-Z0-9(])")


def slip_guarded(word: str) -> bool:
    """Whether a word can't slip (SLIPS): a figure, a number's word, or a word the check reads for how a vote went or
    what its outcome was (SLIP_GUARDED, and the words of SAYS, SAYS_YES, ITEM_YES, DECISION_NO, RESULT_NO and
    RESULT_YES)."""
    return bool(SLIP_GUARDED.search(word) or any(p.search(word) for p in (
        SAYS_YES, ITEM_YES, DECISION_NO, RESULT_NO, RESULT_YES, *SAYS.values())))


def near_spelling(a: str, b: str) -> bool:
    """Whether a word of a quote and the transcript's word in its place (a name: capitalized, Located.match()) are one
    word heard another way (SLIPS): the same first letter, at least four letters each, at most SLIP_EDITS letters apart (added, left out or changed), and
    neither a word that can't slip. Not "increase" for "decrease", nor "upheld" for "overturned"."""
    if a == b or a[0] != b[0] or min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > SLIP_EDITS:
        return False
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1] <= SLIP_EDITS and not slip_guarded(a) and not slip_guarded(b)


def fold(text: str) -> str:
    """A text's letters and digits as Located finds a quote in them: each character in its compatible form (NFKC),
    lowercased, character by character, so each of the document's gives the same whatever is beside it. "İ" lowercased
    is "i" and a combining dot, which isn't kept; "ﬁ" is "fi"."""
    return "".join(f for c in text for f in unicodedata.normalize("NFKC", c).lower() if f.isalnum())


class Located:
    """A document's text without spaces or punctuation, lowercased, with where each of its
    characters came from, to find a quote however the PDF's text broke it up."""

    def __init__(self, doc: str, slips: int = 0):
        self.doc = doc
        # How many of a quote's words may slip (SLIPS): none in a PDF's text.
        self.slips = slips
        self.calls = self.all_calls = 0
        # Each character as fold() gives it, with where it came from: one may give two ("ﬁ") or none.
        kept = []
        for i, c in enumerate(doc):
            if c.isascii():
                if c.isalnum():
                    kept.append((c.lower(), i))
            else:
                kept.extend((f, i) for f in fold(c))
        self.text = "".join(c for c, _ in kept)
        self.at = [i for _, i in kept]
        # What find() found for each quote: the decisions' pages and their checks look for the same quotes.
        self.found: dict[str, list[tuple[int, int]]] = {}
        # Where motions' results, motions and items' headings are in the document (ended()), found once.
        self.ends: tuple[list[int], list[int], list[int]] | None = None

    def find(self, quote: str) -> list[tuple[int, int]]:
        """Where the quote is in the document, as (start, end) in its text: each of its words in
        order, with nothing between them but what the document adds (a page header, a line
        number), up to GAP characters at a time and GAPS in all. A quote cut with "..." is found
        part by part, in order; and so is one of sentences the minutes have apart, joined without
        the "..." (an item's title, and its result after the discussion: "... Code of Ordinances.
        RESULT: PLACED ON FILE"). A recording's quote may slip by a word or two (SLIPS)."""
        if quote not in self.found:
            self.found[quote] = self.places(quote)
            if not self.found[quote] and not re.search(r"\.\.\.|…", quote):
                cut = SENTENCE_END.split(quote)
                if len(cut) > 1:
                    self.found[quote] = self.places(" ... ".join(cut))
        return self.found[quote]

    def places(self, quote: str) -> list[tuple[int, int]]:
        # Words of any letters, as the document's text keeps them ("Ramón", not "Ram" and "n").
        parts = [[w for w in map(fold, re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", p))) if w]
                 for p in re.split(r"\.\.\.|…", quote)]
        parts = [p for p in parts if p]
        if not parts or not self.text:
            return []
        self.all_calls = 0
        found = self.starting(parts, 0)
        # A recording's quote whose first word the transcript doesn't have, one that says nothing (FILLERS: "Um,
        # hearing no clear consensus" for "All right. Hearing no clear consensus"), or hears another way
        # ("Councillor Sykes" for "Councilor Sykes"): from its second, the first a slip.
        if not found and self.slips and len(parts[0]) > 3 and min(self.slips, sum(map(len, parts)) // SLIP_WORDS):
            found = self.starting([parts[0][1:], *parts[1:]], 1, parts[0][0])
        return found

    def starting(self, parts: list[list[str]], slipped: int, before: str | None = None) -> list[tuple[int, int]]:
        """Where the quote is (as find() gives it), its words starting at each place its first three are. before: the
        quote's own first word, slipped, where the transcript has nothing (a word that says nothing, FILLERS) or the
        word just before those three heard another way (near_spelling()), where the quote then starts."""
        found = []
        first = "".join(parts[0][:3])
        slips = min(self.slips, (sum(map(len, parts)) + slipped) // SLIP_WORDS)
        start = self.text.find(first)
        while start != -1 and len(found) < 20:
            self.calls = 0
            begin = start
            if before and before not in FILLERS:
                heard = self.word_before(start)
                begin = heard[1] if heard and self.doc[self.at[heard[1]]].isupper() and near_spelling(before, heard[0]) else None
            end = self.match(parts, start, slipped, slips) if begin is not None else None
            if end is not None:
                found.append((self.at[begin], self.at[end - 1] + 1))
            start = self.text.find(first, start + 1)
        return found

    def match(self, parts: list[list[str]], start: int, slipped: int = 0, slips: int = 0, skipped: int = 0) -> int | None:
        """Where the quote's words, starting at start, end in the text (None if they don't match); slipped: how
        many of its words have slipped already, of the slips it may have (SLIPS); skipped: how much of the
        document's own text it has skipped (GAPS)."""
        if self.slips:
            self.calls, self.all_calls = self.calls + 1, self.all_calls + 1
            if self.calls > MATCH_CALLS or self.all_calls > ALL_CALLS:
                return None
        pos, part = start, parts[0]
        i = 0
        while i < len(part):
            if self.text.startswith(part[i], pos):
                pos += len(part[i])
                i += 1
                continue
            # Something of the document's own between two of the quote's words: the rest of the
            # quote's words must carry on within GAP characters.
            if i == 0:
                return None
            nxt = self.text.find("".join(part[i:i + 2]), pos, pos + GAP + 1)
            if nxt != -1 and skipped + (nxt - pos) <= GAPS and not NOT_SKIPPED.search(self.skipped(pos, nxt)):
                skipped += nxt - pos
                pos = nxt
                continue
            # Or the rest in another order, close by.
            rest = self.text[pos:pos + REST]
            if i >= IN_ORDER and 2 * i >= len(part) and all(w in rest for w in part[i:]) and not any(
                    NOT_SKIPPED.search(self.skipped(pos, pos + rest.find(w))) for w in part[i:] if rest.find(w) > 0):
                pos += max(rest.rfind(w) + len(w) for w in part[i:])
                break
            # Or, in a recording's quote, a word slipped (SLIPS): one that says nothing, or the word before it said
            # again, that the transcript leaves out ("via voice voice"); or a whole word the transcript hears another
            # way, spelled nearly the same (near_spelling()).
            if slipped < slips and i + 1 < len(part):
                if (part[i] in FILLERS or part[i] == part[i - 1]) and self.text.startswith(part[i + 1], pos) \
                        and self.word_starts(pos):
                    slipped, i = slipped + 1, i + 1
                    continue
                # Or the word before said again where the transcript has another ("The Board, via voice voice,
                # voted 8-0" for "via voice vote, voted 8-0").
                heard = self.word(pos)
                if heard and self.text.startswith(part[i + 1], pos + len(heard)) and (
                        (self.doc[self.at[pos]].isupper() and near_spelling(part[i], heard))
                        or (part[i] == part[i - 1] and not slip_guarded(heard))):
                    slipped, pos, i = slipped + 1, pos + len(heard), i + 1
                    continue
            return None
        return self.later(parts[1:], pos, slipped, slips, skipped) if len(parts) > 1 else pos

    def later(self, parts: list[list[str]], pos: int, slipped: int, slips: int, skipped: int) -> int | None:
        """Where a quote cut with "..." ends, its next part anywhere in the next stretch of the minutes (LATER). In
        a recording's (slips), the part where its words go on, not only where its first words are first heard
        ("Okay, so the motion was um ..." before "Okay, so the motion passes"), but not past another motion's result
        or an item's heading (ended()), and its first word one that says nothing (FILLERS); in a PDF's, where its first
        words are first found."""
        part = parts[0]
        tries = [(part, slipped)]
        if slipped < slips and len(part) > 3 and part[0] in FILLERS:
            tries.append((part[1:], slipped + 1))
        for words, slid in tries:
            first = "".join(words[:3])
            nxt, n = self.text.find(first, pos, pos + LATER), 0
            while nxt != -1 and n < (LATER_TRIES if slips else 1):
                if (n or slid > slipped) and self.ended(pos, nxt):
                    break
                end = self.match([words, *parts[1:]], nxt, slid, slips, skipped)
                if end is not None:
                    return end
                nxt, n = self.text.find(first, nxt + 1, pos + LATER), n + 1
        return None

    def skipped(self, start: int, end: int) -> str:
        """The document's own text between two places in its text: from just after the character before start to the
        character at end."""
        return self.doc[self.at[start - 1] + 1 if start else 0:self.at[end]]

    def word_starts(self, at: int) -> bool:
        """Whether a word of the document starts at at in its text."""
        return at < len(self.at) and (self.at[at] == 0 or not self.doc[self.at[at] - 1].isalnum())

    def word_before(self, at: int) -> tuple[str, int] | None:
        """The document's whole word just before at in its text, with nothing but spaces and punctuation between,
        lowercased, and where it starts in its text."""
        if not self.word_starts(at) or at == 0:
            return None
        m = re.search(r"([^\W_]+)[\W_]*$", self.doc[max(0, self.at[at] - 60):self.at[at]])
        if not m or not self.word_starts(at - len(m.group(1))):
            return None
        word = fold(m.group(1))
        return word, at - len(word)

    def word(self, at: int) -> str | None:
        """The document's whole word that starts at at in its text, lowercased (None where none does)."""
        if not self.word_starts(at):
            return None
        m = re.match(r"[^\W_]+", self.doc[self.at[at]:self.at[at] + 60])
        return fold(m.group(0)) or None if m else None

    def ended(self, start: int, end: int) -> bool:
        """Whether the document from start to end in its text holds a motion's result (RESULT_NO, CARRIED) and then
        another motion's start (MOTION), or an item's heading (HEADING): another item's. Not the motion's own result
        ("Motion passes. The item is postponed indefinitely")."""
        if self.ends is None:
            self.ends = tuple(sorted(m.start() for pattern in patterns for m in pattern.finditer(self.doc))
                              for patterns in ((RESULT_NO, CARRIED), (MOTION,), (HEADING,)))
        if not start < end <= len(self.at) - 1:
            return False
        a, b = self.at[start], self.at[end]
        results, motions, headings = self.ends
        h = bisect.bisect_left(headings, a)
        if h < len(headings) and headings[h] < b:
            return True
        r = bisect.bisect_left(results, a)
        if r < len(results) and results[r] < b:
            m = bisect.bisect_right(motions, results[r])
            return m < len(motions) and motions[m] < b
        return False


# ---- A decision's result, read after its quote ----------------------------------------

# How far past a decision's quote its result is read. Most minutes give it in the quote itself or on the
# next line ("Motion carried 5-0"); some after the rest of a long motion or a roll call: Waltham's School
# Committee an executive session's motion of a thousand characters, then "All in favor."
RESULT_AFTER = 1200
# How far before a quote who moved it is looked for: the motion's start, where the quote is its middle.
MOTION_BEFORE = 300
# A motion's start: "Motion by Councilor Jones", "A motion was made by", "On motion of Alderman Barry",
# "MOTION: Brydon", "Mr. Fitzgerald made a motion", "AS moves to approve", "Motion to accept". A passage
# holds one: a second is the next motion's (an amendment, a reconsideration, the next item).
MOTION = re.compile(r"\bmotion\s+(?:was\s+)?(?:made\s+)?(?:by|of|from)\b|\bmotion\s*:|\b(?:made|makes)\s+(?:a|the)\s+motion\b|"
                    r"\bmov(?:ed|es)\s+(?:by|to|that)\b|\bmoved\s*:|\bmotion\s+to\s+\w+", re.I)
# An item's heading at the start of a line: "15. Amending Resolution", "10.2. Misc.", "B.  Notice of
# Intent", "VII. CERTIFICATES", "Subject 4.4.", "(CA) C. UNANIMOUSLY VOTED", Malden's "94-26 Petition",
# Bangor's "26- 259 ORDER", Lewiston's "VOTE (266-2026)"; and a bullet, Lowell's "o MVE Abatements for
# denial – 7 were denied" after another week's abatements "Approved by signatures".
HEADING = re.compile(r"^[ \t]*(?:(?:\([A-Z]{1,3}\)\s*)?(?:(?:item|subject|article|vote)\s+)?"
                     r"(?:\d{1,3}(?:\.\d{1,2})*[.)]|[A-Z][.)]|[IVX]{1,5}[.)]|\(?\d{1,4}\s?[-–]\s?\d{2,4}\)?)|[•●▪◦·o-])[ \t]", re.M | re.I)
# A motion that didn't carry, as minutes say it after the motion: FAILED's words, kept within a sentence
# (in a passage, "it" and "failed" can be sentences apart: "it was noted the septic system failed"), and
# also "Action: Failed", "Did Not Pass - Vote 4-3", "the request was denied", "died for lack of a second".
NO_SECOND = (r"\bno\s+second\b(?!\s+(?:is\s+|was\s+)?(?:needed|required|necessary))|\b(?:died|dies|failed|fails)\s+(?:for\s+)?(?:lack|want)\s+of\s+a\s+second|"
             r"\b(?:did\s+not|didn't|failed\s+to)\s+(?:receive|get|have)\s+a\s+second|\bwithout\s+a\s+second|\bnot\s+seconded")
RESULT_NO = re.compile(r"\b(?:motion|vote|order|amendment|petition|resolution|request|proposal|recommendation|it)\b"
                       r"(?:[^\w.;]+\w+){0,8}?[^\w.;]+(?:fail(?:s|ed)|(?:was|were)\s+(?:defeated|rejected))\b|"
                       r"\bfail(?:s|ed)\s+(?:by|on|to\s+(?:carry|pass|receive|get)|for\s+lack|\d|\()|"
                       r"(?:^|[:\-–]\s*)fail(?:s|ed)\b|\b(?:defeated|rejected)\s+(?:by|on|\d|\()|"
                       r"\b(?:did|does)\s+not\s+(?:carr|pass|prevail)\w*|\bnot\s+(?:carried|passed|adopted|approved)\b|"
                       r"\bvoted\s+not\b|\b(?:was|is|were)\s+denied\b|" + NO_SECOND, re.I | re.M)
# A motion that carried: "Motion carried", "passed", "passing 3-0", "adopted", "So voted", "it was voted to",
# "UNANIMOUSLY VOTED", "All in favor", "Vote: Unanimous", "Passage: 9-0", "Approved: 12-0-0-2-1", "Ayes:
# Chiasson, Hurley", "8 yes, 1 present", Wallingford's roll call "MR. CARUSO – YES;", "was approved",
# "Approved by signatures", "approved as submitted", "All members present voted in favor", "There being no
# objection", "Approved" on a line of its own,
# "hereby approves", "has reappointed", and a count in parentheses after the motion and its mover and
# seconder (Lewiston's "Janet Beaudoin – Luke Jensen (7-0)"). Not a motion's own words ("that the Order
# be approved", "to pass").
RESULT_YES = re.compile(r"\b(?:carri(?:ed|es)|(?<!be\s)(?<!to\s)pass(?:ed|es|ing)|adopted|so\s+voted|voted\s+to|it\s+was\s+voted|"
                        r"unanimous(?:ly)?|all\s+(?:members\s+)?(?:present\s+)?(?:were\s+)?in\s+favou?r|all\s+ayes|"
                        r"(?:was|were|is)\s+(?:approved|granted|accepted|adopted)|approved\s+(?:unanimously|by|\d)|motion\s+approved|"
                        r"hereby\s+approve[sd]?|(?:was|were|has|have)\s+(?:been\s+)?(?:re)?appointed|(?:without|no)\s+objections?|"
                        r"voted\s+in\s+favou?r|(?:approved|accepted)\s+as\s+(?:submitted|written|presented|amended))\b|"
                        r"\b(?:vote[sd]?|passage|in\s+favou?r|action|result|approved|adopted|accepted|ayes|yeas)\s*:|"
                        r"\b\d{1,2}\s+(?:yeas?|yes|ayes?)\b|(?<!be\s)(?<!to\s)\bapproved\.?[ \t]*$|"
                        r"[-–]\s*(?:yes|aye|yea)\b|\(\s*\d{1,2}\s*[-–]\s*\d{1,2}(?:\s*[-–]\s*\d{1,2})*\s*\)", re.I | re.M)
# Counts larger than this aren't a board's vote: a line number inside one ("carries (4-\n42 0)", in Beverly's
# minutes, which number their lines).
MOST_VOTES = 30


def is_vote(m: re.Match, text: str) -> bool:
    """Whether a count in a decision (a TALLY match) is its vote, to look for near its quote: one beside a
    vote's words ("by a vote of 4-1", "a 5-0 vote"), or ending a clause ("Approved the plan, 5-0.",
    "(4-0)"), and no more than MOST_VOTES. Not an address or a paper's number ("at 3-13 Putnam Street",
    "Paper 84-26")."""
    parts = [int(g) for g in m.groups() if g is not None]
    if sum(parts) > MOST_VOTES:
        return False
    before, after = text[max(0, m.start() - 30):m.start()], text[m.end():m.end() + 15]
    return bool(BEFORE_COUNT.search(before) or AFTER_COUNT.search(after)
                or (re.search(r"(?:^|[,;(]|\bwith)\s*$", before) and re.match(r"\s*\)?\s*(?:[.,;)]|with\b|$)", after)))


def passage(doc: str, end: int, quote: str) -> str:
    """The minutes after a decision's quote (which ends at doc[end]), to RESULT_AFTER past it, up to the
    next item's heading, or the next motion's start: the second after the quote, if the quote has none (a
    quote that's the item's heading, "201-26 Order: That the sum of $175,000 be transferred", then its
    motion). A motion's start that's its result, as Nashua's minutes restate it ("MOTION TO DENY CARRIED
    4-1"), isn't another motion."""
    text = doc[end:end + RESULT_AFTER]
    cut = next((m.start() for m in HEADING.finditer(text)), len(text))
    later = [m.start() for m in MOTION.finditer(text)
             if not re.match(r"[^.;\n]{0,25}?\b(?:carri|pass|fail|adopt|approved)", text[m.end():])]
    if later and MOTION.search(quote):
        cut = min(cut, later[0])
    elif len(later) > 1:
        cut = min(cut, later[1])
    return text[:cut]


# How far past a decision's quote the minutes are read for how its motion ended, where the quote lacks its outcome's
# words, past the passage (to the next motion) if need be: up to the next item's heading.
BEYOND = 800
# A motion or item put aside, in a sentence about it: "the motion was withdrawn", "The item was tabled".
PUT_ASIDE = re.compile(r"\b(?:motion|it|item|matter|order|request|petition|resolution)\b[^.;\n]{0,40}?\b(?:was|is|were|has\s+been)\s+"
                       r"(?:withdrawn|tabled|postponed|rescinded|continued)\b", re.I)


# A motion to approve the item, named in a quote: "Motion to approve the budget transfer", "moved to adopt the zoning
# amendment".
TO_APPROVE = re.compile(r"\b(?:motion|moved?|moves|vote[sd]?)\s+(?:\w+\s+){0,3}?to\s+(?:\w+ly\s+)?"
                        r"(?P<verb>approve|adopt|accept|authorize|grant|award|ratify|enact|ordain|pass)\b", re.I)


def approval_carried(outcome: str, quote: str, ended: list) -> str | None:
    """Where a decision lacks its outcome's own words, and its quote is a motion to approve the item, how that motion
    ended, where it carried at every place the quote is: the item was approved, not tabled, continued or withdrawn
    ("Motion to approve the budget transfer", then "Motion carried 5-0", tabled). Not for referred or recommended: a
    committee's motion to approve is often its recommendation, or sends the item on."""
    yes = item_yes(quote, TO_APPROVE, "verb")
    if outcome not in ("tabled", "continued", "withdrawn") or not yes:
        return None
    if ended and all(r and r[0] for r in ended):
        return f"{yes.group(0)} ... {ended[0][1]}"
    return None


def went_on(outcome: str, doc: str, places: list[tuple[int, int]]) -> str | None:
    """Where a decision lacks its outcome's own words (an "unsaid" outcome, shown without it), what the minutes say
    of how the motion ended, past its passage, that goes against it, wherever the quote is: it failed (RESULT_NO), or
    it was withdrawn, tabled or put off, where that isn't the outcome or one akin to it (AKIN), in a sentence about it
    (PUT_ASIDE: not a section's heading, "TABLED IN COMMITTEE - None"). Worcester's council: "Councilor King then moved to Hold
    Item #10c CC Under Privilege.", then the roll call on it in a motion of its own, "Motion failed on a roll call
    vote of 3 Yeas and 8 Nays". None where one place doesn't."""
    said = []
    for _, e in places:
        text = doc[e:e + BEYOND]
        text = text[:next((m.start() for m in HEADING.finditer(text)), len(text))]
        found = RESULT_NO.search(text) or next((m for m in PUT_ASIDE.finditer(text) if not any(
            SAYS[o].search(m.group(0)) for o in (outcome, *AKIN.get(outcome, ())))), None)
        if not found:
            return None
        said.append(re.split(r"(?<=[.;])\s", text[found.start():found.start() + 150])[0])
    return " ".join(said[0].split()) if said else None


def result(text: str) -> tuple[bool, str] | None:
    """How the first motion to end in a passage ended, if it says: whether it carried, and the minutes'
    words for it, to the end of their sentence ("The motion carried, 9-2", "Did Not Pass - Vote 4-3").
    Carried with fewer for than against didn't; with more for, failed can still be (a two-thirds vote)."""
    found = [m.start() for pattern in (RESULT_NO, RESULT_YES, *COUNTS) for m in pattern.finditer(text)]
    found += [m.start() for m in TALLY.finditer(text)
              if BEFORE_COUNT.search(text[max(0, m.start() - 30):m.start()]) or AFTER_COUNT.search(text[m.end():m.end() + 15])]
    if not found:
        return None
    at = min(found)
    said = re.split(r"(?<=[.;])\s", text[at:at + 150])[0]
    counted = votes_for_against(text[max(0, at - 30):at] + said)
    against = counted and counted[0] < counted[1] and sum(counted) <= MOST_VOTES
    return not (RESULT_NO.search(said) or against), " ".join(said.split())


# Who made a motion, and who seconded it, as a decision or the minutes name them: "on a motion by
# Councilor Smith", "Motion by Councilor Jones, seconded by Councilor Smith", "Alderman Terrio, duly seconded
# by", "Bob made a motion, Maggie seconded", "Motion: Brydon Second: Surrette", "Made by: Dr. Rinebold",
# "MOTION BY ALDERMAN O’BRIEN". The words are any case; the name is capitalized.
TITLE = (r"(?i:councill?ors?|aldermen|alderman|alderwoman|alder|ald\.|mayor|(?:vice[\s-])?chair(?:man|woman|person)?|president|"
         r"commissioner|(?:board\s+)?member|selectm[ae]n|selectwoman|trustee|dr\.?|mrs?\.?|ms\.?|rep\.?|sen\.?)")
# Words a name doesn't run on into: "Motion: Brydon Second: Surrette".
NOT_NAME = r"(?i:and|to|that|for|with|the|second\w*|vote\w*|motion|mov\w+|made|all|unanimous\w*|carri\w+|pass\w*)\b"
WHO = rf"((?:{TITLE}\s+)*(?!{NOT_NAME})[A-Z][\w'’.-]*(?:\s+(?!{NOT_NAME})[A-Z][\w'’-]*){{0,2}})"
MOVER = (re.compile(rf"(?i:\bmotion\s+(?:was\s+)?(?:made\s+)?(?:by|of|from)|\bmoved\s+by|\bmotioned\s+by|\bmade\s+by\s*:?|\bmotion\s*:)\s*{WHO}"),
         re.compile(rf"{WHO}\s+(?i:made\s+(?:a|the)\s+motion|moved|moves|motioned)\b"))
SECONDER = (re.compile(rf"(?i:\bseconded\s+by|\bsecond(?:ed)?\s*(?:by)?\s*:|\b2nd\s*:?)\s*{WHO}"),
            re.compile(rf"{WHO}\s+(?i:seconded|seconds)\b"))
DECISION_MOVER = re.compile(rf"(?i:\bon\s+(?:a\s+|the\s+)?motion\s+(?:of|by|from)|\bmotion(?:ed)?\s+(?:made\s+)?by|\bmoved\s+by)\s+{WHO}")
DECISION_SECONDER = re.compile(rf"(?i:\bseconded\s+by)\s+{WHO}")


def surname(who: str) -> str:
    """A person's last name, to compare: "Councilor Colon Hayes" is "hayes", "Alderman O’Brien" "o'brien"."""
    words = re.sub(rf"^(?:{TITLE}\s+)*", "", who).replace("’", "'").split()
    return words[-1].strip(".").lower() if words else ""


def who_moved(text: str, region: str) -> list[dict]:
    """A decision that names who moved or seconded it, where the minutes near its quote name others for
    it, and not that one. Initials ("AS moves to approve", Burlington's committees) can't be compared."""
    problems = []
    for role, said, patterns in (("moved", DECISION_MOVER, MOVER), ("seconded", DECISION_SECONDER, SECONDER)):
        m = said.search(text)
        if not m or len(surname(m.group(1))) < 2:
            continue
        in_minutes = [" ".join(found.group(1).split()) for p in patterns for found in p.finditer(region)]
        in_minutes = [w for w in in_minutes if re.search(r"[A-Za-z]*[a-z][A-Za-z]*|[A-Z]{4,}", re.sub(rf"^(?:{TITLE}\s+)*", "", w))]
        if in_minutes and squashed(surname(m.group(1))) not in squashed(" ".join(in_minutes)):
            problems.append({"kind": "mover", "what": f"{role} by {m.group(1).rstrip('.,')}, but the minutes say {in_minutes[0]}"})
    return problems


def anchored(text: str, evidence: dict, located: Located, words: frozenset, whole: set, spoken: bool = False) -> list[dict]:
    """What's wrong with one decision's evidence: its quote isn't in the minutes, its numbers or
    names aren't near the quote (whole: what isn't in the minutes at all, already a problem), its
    vote count isn't in the passage that holds its result, who moved or seconded it isn't who the
    minutes say, or its outcome doesn't agree with its wording, the quote, or how the motion ended. spoken: the minutes
    are a recording's transcript (facts())."""
    quote, outcome = (evidence.get("quote") or "").strip(), evidence.get("outcome") or ""
    problems = []
    places = located.find(quote) if quote else []
    if not places:
        return [{"kind": "quote", "what": quote[:200] or "(no quote)"}]
    doc = located.doc
    away = None
    for s, e in places:
        # To AFTER past the quote, or to the end of its passage: the order a vote adopted, after the vote
        # (Salem's council: "adopted by a Roll Call Vote of 10-0-1. ... ORDERED ... TOTAL: $9117.71").
        near = doc[max(0, s - BEFORE):e + max(AFTER, len(passage(doc, e, quote)))]
        found = facts(near, spoken)
        missing = {p["what"] for p in check_text(text, near, *found[:3], words, *found[3:]) if p["kind"] != "tally"} - whole
        away = missing if away is None else away & missing
        if not away:
            break
    problems += [{"kind": "away", "what": w} for w in sorted(away or ())]
    # The passage after the quote, to the motion's result, at each place the quote is (the same words, so
    # what one place's passage gives is taken); the quote's own words come first.
    passages = [quote + "\n" + passage(doc, e, quote) for _, e in places]
    # A vote count only in the quote and its passage: one given anywhere else in the minutes is another
    # motion's (Item 5's "carried unanimously" isn't Item 4's 5-0). Left out of the text, as one the minutes
    # don't give.
    for m in TALLY.finditer(text):
        if is_vote(m, text) and m.group(0) not in whole and not any(tally_found(m, p) for p in passages):
            problems.append({"kind": "tally", "what": m.group(0)})
    # Who moved and seconded it: the passage, and the motion's start just before the quote.
    movers = [who_moved(text, doc[max(0, s - MOTION_BEFORE):s] + p) for (s, _), p in zip(places, passages, strict=True)]
    problems += min(movers, key=len)
    ended = [result(p) for p in passages]
    # How the motion ended, where the quote doesn't say it failed (FAILED, below): failed everywhere the
    # quote is.
    failed = None if FAILED.search(quote) or not all(r and not r[0] for r in ended) else ended[0][1]
    if outcome not in OUTCOMES:
        problems.append({"kind": "outcome", "what": f"{outcome or '(none)'}: not an outcome"})
    elif outcome in ("approved", *SAYS):
        counted = votes_for_against(quote)
        against = counted and counted[0] < counted[1]
        if FAILED.search(quote):
            problems.append({"kind": "outcome", "what": f"{outcome}, but the minutes say the motion didn't carry"})
        elif failed and not against:
            problems.append({"kind": "outcome", "what": f"{outcome}, but the minutes say the motion didn't carry: {failed[:120]}"})
        elif outcome == "approved" and (says_no(text) or re.search(r"\bden(?:y|ied|ies)\b", quote, re.I)):
            problems.append({"kind": "outcome", "what": "approved, but the decision or the minutes say no"})
        if against and not FAILED.search(quote):
            problems.append({"kind": "outcome", "what": f"{outcome}, but the vote was {counted[0]} for and {counted[1]} against"})
        # Words the outcome has of its own, missing from the decision or its quote: noted ("unsaid"), and the decision
        # shown without its outcome (shown()), where nothing above says the motion went the other way, and neither
        # says another outcome where it lacks its own ("JLB: Hold Harmless agreement PASSED", continued).
        if outcome in SAYS and not in_its_words(outcome, text, quote) and not (
                outcome == "continued" and (held_under_privilege(text, doc, places) or held_for_review(text, quote))):
            other = says_otherwise(outcome, text, quote) or went_on(outcome, doc, places) or (
                approval_carried(outcome, quote, ended))
            if other:
                problems.append({"kind": "outcome", "what": f"{outcome}, but the decision or the minutes say: {other[:120]}"})
            else:
                problems.append({"kind": "unsaid", "what": f"{outcome}, but the decision or the minutes don't say so"})
    elif outcome == "denied":
        counted = votes_for_against(quote)
        # The quote may say no as a decision does, or move to: "To formally reject the received bid".
        if not DECISION_NO.search(text) or not (DECISION_NO.search(quote) or re.search(r"\breject\w*", quote, re.I)
                                                or (counted and counted[0] < counted[1]) or failed):
            problems.append({"kind": "outcome", "what": "denied, but the decision or the minutes don't say no"})
    elif outcome == "other":
        # A failed motion given "other" (the evaluation's Lyceum minutes: "Motion fails.") is fine while the
        # decision says it failed; one that reads as passing is turned round.
        counted = votes_for_against(quote)
        if (FAILED.search(quote) or (counted and counted[0] < counted[1]) or failed) and not DECISION_NO.search(text):
            problems.append({"kind": "outcome", "what": "other, but the minutes say the motion didn't carry, "
                                                        "and the decision doesn't say no"})
    # A decision whose own sentence says the motion to do what its outcome says didn't carry ("Motion to deny the sign
    # failed 0-3", denied): its reader is told the opposite of its outcome, whatever the minutes say.
    if not any(p["kind"] == "outcome" for p in problems):
        contrary = against_itself(text, outcome)
        if contrary:
            problems.append({"kind": "outcome", "what": f"{outcome}, but the decision says: {contrary[:120]}"})
    # Approved, where neither the quote nor its passage says how the motion ended: listed, not held back.
    # (Another outcome is in the quote's own words, or needs none.)
    if outcome == "approved" and not any(ended):
        problems.append({"kind": "unanchored", "what": "the minutes don't say how the motion ended near the quote"})
    return problems


# A headline that says yes: what a decision that passed was. A headline's no is DECISION_NO.
SAYS_YES = re.compile(r"\b(?:approv\w*|adopt\w*|pass(?:es|ed)?|grant\w*|award\w*|accept\w*|authoriz\w*|ok(?:ay)?(?:s|ed)?|"
                      r"(?:re)?appoint\w*|elect(?:s|ed)?|hire[sd]?|confirm\w*|ratif\w*|endors\w*|renew\w*)\b", re.I)
# Where a headline about more than one decision splits: "Declined nine applicants and reappointed Robert
# Soohoo", "Approved the budget; tabled the tax override". Not a comma in a number ("$2,500").
CLAUSES = re.compile(r";|,\s|\s+and\s+|\s+but\s+|\s[-–—]\s")
# Words a headline and a decision share whatever they're about.
COMMON = frozenset(
    "about after also approve approved approves approving adopted adopts board city committee council councillors "
    "denied denies decided discussed failed from into meeting members minutes motion motions order orders plan "
    "proposal request that their them these this town vote voted votes were with".split())


def subject_words(text: str) -> set[str]:
    """What a text is about, to match a headline to its decision: its longer words, its shorter names
    ("Elm Street"), and its numbers."""
    return ({w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in COMMON}
            | {w.lower() for w in re.findall(r"\b[A-Z][a-z]{2}\b", text) if w not in ("The", "And", "For", "Its", "Was", "Has", "All")}
            | {v for v, _, _ in numbers(text) if len(v) > 1})


def didnt_carry(p: dict) -> bool:
    """Whether a decision's problem is that the minutes say its motion didn't carry, where its outcome
    says it did (anchored())."""
    return p["kind"] == "outcome" and bool(re.match(r"\w+, but the (?:minutes say the motion didn't carry|vote was)", p["what"]))


def labeled(text: str, outcome: str | None) -> str | None:
    """A decision's outcome as the model gave it, for its headline and summary, unless the decision's own
    words say otherwise ("Voted that the Commission does not object", approved; "Approved the joint
    stipulation of denial", denied): the decision's own check says so, and the clause can't be held to
    either."""
    if outcome == "approved" and (DECISION_NO.search(unvetoed(text)) or re.search(r"\bnot\b|n't\b", text, re.I)):
        return None
    if outcome == "denied" and not DECISION_NO.search(text) and SAYS_YES.search(text):
        return None
    return outcome


# A motion named for what it would have done: "voted down a motion to adopt", "a request to approve",
# "rejected motions to rescind the transfer and to adopt the Memorandum". Its verbs aren't the clause's yes.
PROPOSED = re.compile(r"\b(?:motion|request|proposal|petition|bid|effort|attempt|application)s?\s+to\s+\w+"
                      r"(?:[^.;]*?\b(?:and|or)\s+to\s+\w+)*", re.I)


def clauses_of(text: str) -> list[str]:
    """A headline's or sentence's clauses (CLAUSES), a clause that goes on with "to" kept with the one before's:
    "rejected motions to rescind the transfer and to adopt the Memorandum"."""
    clauses = []
    for clause in CLAUSES.split(text):
        if clauses and re.match(r"\s*to\s", clause):
            clauses[-1] += " and " + clause
        else:
            clauses.append(clause)
    return clauses


def says_outcome(record: dict, text: str, outcomes: list[str | None]) -> list[dict]:
    """Each clause of a minutes headline, or of a sentence of its summary, that says yes where the decision
    it's about was denied (or its motion didn't carry: outcomes, one for each decision), or no where it was
    approved: that decision being the one sharing the most of its words and numbers (at least two). A
    clause that says both, or neither, isn't checked."""
    scored_decisions = [(subject_words(decision), outcome) for decision, outcome in zip(record.get("decisions") or [], outcomes, strict=False)]
    problems = []
    # A veto overridden isn't a no (unvetoed()), read in the whole sentence: its yes may be in another clause.
    for clause in clauses_of(unvetoed(text)):
        says_no, says_yes = bool(DECISION_NO.search(clause)), bool(SAYS_YES.search(PROPOSED.sub(" ", clause)))
        if says_no == says_yes:
            continue
        about = subject_words(clause)
        scored = [(len(about & words), outcome) for words, outcome in scored_decisions]
        best = max((n for n, _ in scored), default=0)
        if best < 2:
            continue
        found = {outcome for n, outcome in scored if n == best}
        if found == {"denied"} and says_yes:
            problems.append({"kind": "outcome", "what": f"{clause.strip().rstrip('.')}: says yes, but the decision was denied"})
        elif found == {"approved"} and says_no:
            problems.append({"kind": "outcome", "what": f"{clause.strip().rstrip('.')}: says no, but the decision was approved"})
    return problems


# ---- A recording's summary beside the minutes' ------------------------------------------

# What a decision of the minutes was, where a recording's summary says it was approved: not approved.
NOT_APPROVED = {"denied", "referred", "tabled", "continued", "withdrawn"}


def against_minutes(recording: dict, minutes: dict) -> list[dict]:
    """The sentences of a recording's summary, and its discussion's entries, that the meeting's minutes contradict:
    a clause that says yes (approved, adopted ...) about a decision of the minutes that wasn't (NOT_APPROVED), or no
    about one that was, matched to it as says_outcome() matches a headline's clause (the decision sharing the most of
    its words and numbers, at least two). A clause whose no is about a request or motion named for what it would have
    done (PROPOSED: "a request to hold the decision ... was turned down") isn't held to a decision. Only the minutes'
    decisions their own check shows are read. Lowell's City Council, 2026-10-27: the recording's discussion said a
    letter opposing the ICC as a shelter "was approved", where the minutes say it was referred to the City Manager.
    Of the 32 meetings in the network with both summaries (2026-11-17), it finds that one."""
    mfc = minutes.get("fact_check") or {}
    gone = {p.get("entry") for p in mfc.get("problems", []) if p["field"] == "decisions" and hides(mfc, p)}
    # A decision shown without its outcome ("unsaid") has none to hold the recording to.
    unsaid = {p.get("entry") for p in mfc.get("problems", []) if p["field"] == "decisions" and p["kind"] == "unsaid"}
    evidence = minutes.get("decision_evidence") or []
    decided = [(subject_words(d), labeled(d, (evidence[i] or {}).get("outcome") if i < len(evidence) and i + 1 not in unsaid
                                          else None), d)
               for i, d in enumerate(minutes.get("decisions") or []) if i + 1 not in gone]
    texts = [("summary", None, s) for s in sentences(recording.get("summary") or "")] + \
            [("discussion", i + 1, d) for i, d in enumerate(recording.get("discussion") or [])]
    problems = []
    for field, entry, text in texts:
        for clause in clauses_of(unvetoed(text)):
            says_no, says_yes = bool(DECISION_NO.search(clause)), bool(SAYS_YES.search(PROPOSED.sub(" ", clause)))
            if says_no == says_yes or (says_no and PROPOSED.search(clause)):
                continue
            about = subject_words(clause)
            scored = [(len(about & words), outcome, d) for words, outcome, d in decided]
            best = max((n for n, _, _ in scored), default=0)
            if best < 2:
                continue
            found = {outcome for n, outcome, _ in scored if n == best}
            if (says_yes and found <= NOT_APPROVED) or (says_no and found == {"approved"}):
                problems.append({"field": field, **({"entry": entry} if entry else {}), "kind": "minutes", "what": text,
                                 "minutes": next(d for n, _, d in scored if n == best)})
                break
    return problems


def beside_minutes(recording: dict | None, minutes: dict | None) -> dict | None:
    """A recording's summary as it's shown beside its meeting's minutes' summary: with what the minutes contradict
    (against_minutes()) as problems of its fact check, which shown() hides."""
    if not recording or not minutes or minutes.get("is_minutes") is False or not minutes.get("decisions"):
        return recording
    found = against_minutes(recording, minutes)
    if not found:
        return recording
    fc = recording.get("fact_check") or {"version": VERSION, "source": "none", "problems": []}
    return {**recording, "fact_check": {**fc, "result": "failed", "problems": fc["problems"] + found}}


# A font embedded with no map from its glyphs to characters (a Type0 font, Identity-H, without /ToUnicode) has its
# text read as glyph numbers. A subset of a TrueType font in the standard Macintosh glyph order (Tahoma, Arial) numbers
# each character 29 below its code: "&,7<" for "CITY", ",QWURGXFHGIRU" for "Introducedfor", and the space as \x03.
# Bangor's City Council action forms print their labels ("Introduced for:", "Committee Action") so, beside the filled-in
# values ("Consent"), so an item's action words from the form weren't found in the text.
UNMAPPED_OFFSET = 29


def unmapped(font) -> bool:
    """Whether a font's text is read as glyph numbers: a Type0 font, Identity-H, with no /ToUnicode."""
    return bool(font) and font.get("/Subtype") == "/Type0" and "/ToUnicode" not in font \
        and font.get("/Encoding") == "/Identity-H"


# What text read in the standard glyph order is, to be taken as read so: mostly letters, a font in another order (Word's
# Calibri, whose letters are glyph numbers past "~") giving punctuation and digits instead.
UNMAPPED_LETTERS = 0.6


def unshifted(text: str) -> str:
    """Text read as glyph numbers in the standard glyph order, as characters. Line breaks, and the spaces pypdf puts
    between pieces, stay as they are. Text that can't be in that order is left as it is: a glyph number past "~" (a
    letter with an accent, or a font in another order), or what would read as mostly not letters."""
    out = []
    for c in text:
        if c in "\n\r ":
            out.append(c)
        elif 0 <= ord(c) + UNMAPPED_OFFSET - 32 <= 126 - 32:
            out.append(chr(ord(c) + UNMAPPED_OFFSET))
        else:
            return text
    read = "".join(out)
    shown = [c for c in read if not c.isspace()]
    return read if shown and sum(c.isalpha() for c in shown) >= UNMAPPED_LETTERS * len(shown) else text


# A font's text put in the Private Use Area, each character 0xF000 above the one it shows: a text font's characters a
# PDF maps there as a symbol font's ("\uf043\uf069\uf074\uf079" is "City": Somerville's committee agendas of December
# 2026). Only printable ASCII is read back so, and only from a font that isn't a symbol font itself, whose characters
# there are its own (Symbol's ≥ and ½, Wingdings' icons), never letters.
PRIVATE_ASCII = {c: c - 0xF000 for c in range(0xF020, 0xF07F)}
SYMBOL_FONTS = re.compile(r"symbol|dingbat|wingding|webding", re.I)


def symbol_letters(text: str, font=None) -> str:
    """A piece of text in a font that put its characters in the Private Use Area, as the characters it shows: where
    every one of its characters but spaces is there (PRIVATE_ASCII), its font isn't a symbol font, and it reads as
    mostly letters (UNMAPPED_LETTERS), as unshifted() takes text. Any other piece is left as it is."""
    if font is not None and SYMBOL_FONTS.search(str(font.get("/BaseFont") or "")):
        return text
    shown = [c for c in text if not c.isspace()]
    if not shown or any(ord(c) not in PRIVATE_ASCII for c in shown):
        return text
    read = text.translate(PRIVATE_ASCII)
    letters = [c for c in read if not c.isspace()]
    return read if sum(c.isalpha() for c in letters) >= UNMAPPED_LETTERS * len(letters) else text


# What each reading of a piece of text that changes it is named, where a PDF's record counts its pages (pages()).
UNMAPPED_FONT, PRIVATE_USE = "unmapped font", "private use area"


def page_text(page, decoded: set | None = None) -> str:
    """A page's text layer, as pypdf extracts it, with text in a font that has no map to characters read in the standard
    glyph order (unshifted()), and text a font put in the Private Use Area read as the characters it shows
    (symbol_letters()). pypdf's text is its pieces as the visitor gets them, joined. decoded: given, each of those two
    readings (UNMAPPED_FONT, PRIVATE_USE) that changed a piece of the page's text is added to it."""
    pieces = []

    def visit(text, cm, tm, font, size):
        read = unshifted(text) if unmapped(font) else symbol_letters(text, font)
        if decoded is not None and read != text:
            decoded.add(UNMAPPED_FONT if unmapped(font) else PRIVATE_USE)
        pieces.append(read)

    page.extract_text(visitor_text=visit)
    return "".join(pieces)


def pages(pdf) -> list[str] | None:
    """The text layer of each page of a PDF (its bytes, or a pdftext.Pdf, whose reader is shared) (None if it can't be
    read, or has no text at all), with text in a font with no map to characters read in the standard glyph order
    (page_text()). How many pages each of page_text()'s readings changed is kept in the Pdf's decoded, so a record can
    say how far a reading reaches (pipeline/summarize.py's with_failures())."""
    from pipeline import pdftext
    pdf = pdftext.read(pdf)
    texts, decoded = [], {}
    try:
        for page in pdf.reader().pages:
            found = set()
            texts.append(page_text(page, found))
            for reading in found:
                decoded[reading] = decoded.get(reading, 0) + 1
    except Exception as e:  # pdftext.Unreadable, or pypdf's error reading a page, of many types
        pdftext.failed(pdf, "fact check's text", e)
        return None
    pdf.decoded = dict(sorted(decoded.items()))
    pdftext.worked(pdf, "fact check's text")
    return texts if any(t.strip() for t in texts) else None


def current(record: dict, agendas: list[str] | None = None) -> bool:
    """Whether the record's fact check is up to date: made with this VERSION, and, for a scan
    checked before it had the model's transcription, not since given one. A recording's, also made
    with this RECORDING_VERSION, against the agendas its meeting has now (agendas: their sha256s, as
    pipeline/summarize.py's meeting_agendas() gives them), where they're given. An agenda's with item actions, also
    with this ITEM_ACTION_VERSION, one with item sections with this ITEM_SECTION_VERSION, and one with a comment (summarize.COMMENT_LABELS) with this COMMENT_VERSION."""
    fc = record.get("fact_check") or {}
    if record.get("kind") == "recording" and (fc.get("recording_version") != RECORDING_VERSION
                                              or (agendas is not None and fc.get("agendas", []) != agendas)):
        return False
    if record.get("item_actions") and fc.get("item_action_version") != ITEM_ACTION_VERSION:
        return False
    if record.get("item_sections") and fc.get("item_section_version") != ITEM_SECTION_VERSION:
        return False
    if record.get("comment") and fc.get("comment_version") != COMMENT_VERSION:
        return False
    return fc.get("version") == VERSION and not (fc.get("source") == "none" and record.get("transcript_source") == "ai")


# ---- An agenda item's action ---------------------------------------------------------------

# What the agenda's words for an item sent on, for a public hearing, or for an item put off to another meeting say
# (summarize.ITEM_ACTIONS): "refer B&F", "FIRST READING & REFERRAL", "to be referred to the Committee on Claims";
# "PUBLIC HEARING", "Cont. from 10/13/2026" (a hearing continued to this meeting); "Cont. to 12/8/2026", "Continued
# public hearing to December 8", "Cont'd to", "postponed until January", "tabled to the next meeting". Not a committee
# named ("STANDING COMMITTEE REPORTS", "the Committee on Claims returns"), "Referendum", a board that has hearing in its
# name ("Juvenile Hearing Board"), a hearing's "Continuation of Public Hearing", which is held at this meeting, or a
# bare "Postponed" or "Tabled", which can mean from another meeting to this one.
SAYS_ACTION = {"referred": re.compile(r"(?i)\brefer(?:s|red|ral|ring)?\b"),
               "hearing": re.compile(r"(?i)\bpublic\s+hearings?\b|\bcont(?:inued|['’]?d|\.)?\s*from\b")}
# What follows "to" where a plain "table", "postpone" or "defer" puts an item off: a later meeting or a date ("Table to the
# next meeting", "postpone to 12/8", "defer until January 12"), not "a picnic table to replace the old one".
LATER_WHEN = (r"(?:the\s+)?(?:(?:next|later|future|following)\b|a\s+(?:later|future)\b|date\s+certain\b|"
              r"(?:regular\s+)?(?:meeting|hearing|session)\s+(?:of|on)\b|(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|"
              r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d|\d{1,2}[/.-]\d)")
# Words that put an item off: what follows "to" or "until" says to when, and a date there is read against the meeting's.
PUT_OFF = re.compile(r"(?i)\b(?:(?:cont(?:inued?|inuance|['’]?d)?\.?|postponed|deferred|tabled|rescheduled|held\s+over)"
                     r"(?:\s+[^\s.;:()]+){0,4}?\s*|(?:table|postpone|defer|reschedule)(?:\s+(?:it|this|that|the\s+\w+))?\s+"
                     r"(?=(?:to|until|till)\s+" + LATER_WHEN + r"))\b(?:to|until|till)\b(?P<when>[^;()]{0,40})")
# Before words that put an item off, what makes them a motion the board is asked to vote on at this meeting: "That the
# public hearing ... be continued to the ______ (November 24 or December 1) City Council meeting" (Lewiston's City
# Council, 2026-11-17), "move to continue", "voted to table". Such an item is taken up at this meeting.
PUT_OFF_PROPOSED = re.compile(r"(?i)\b(?:be|to|shall|will|should|may)\s*$")
# A blank left for the date: the board fills it in at the meeting.
PUT_OFF_BLANK = re.compile(r"_{3,}")
# What can come between "to" and the date an item is put off to (put_off_before()): "to January 12", "to the meeting of
# Monday, January 12", "until the December 8 meeting".
PUT_OFF_TO = re.compile(r"(?i)\s*(?:the\s+)?(?:(?:(?:next\s+)?(?:regular\s+)?(?:meeting|hearing|session)\s+)?(?:of|on)\s+)?"
                        r"(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day,?\s+)?")
# What comes before words that put an item off at this meeting (put_off_before()): the start of a sentence or clause,
# or a vote to.
PUT_OFF_STARTS = re.compile(r"(?i)(?:^|[.;!?:]\s+)(?:(?:the\s+\w+\s+)?(?:voted|moved|agreed|decided)\s+to\s+)?$")
# Words that make a postponement an earlier meeting's.
EARLIER = re.compile(r"(?i)\b(?:previous(?:ly)?|prior|earlier|last\s+(?:meeting|month|week)|had\s+been)\b")
# A hearing continued from a date: from this meeting, or a later one, it's heard another time.
CONTINUED_FROM = re.compile(r"(?i)\bcont(?:inued|['’]?d|\.)?\s*from\b(?P<when>[^;()]{0,30})")


def said_date(text: str, meeting_date: str | None) -> date | None:
    """The first date in text, a date without its year read in the meeting's."""
    near = date.fromisoformat(meeting_date) if meeting_date else None
    return written_dates.find_date(text, near=near)


def puts_off(words: str, meeting_date: str | None) -> bool:
    """Whether an item's words put it off to another meeting: "Cont. to 12/8/2026", "tabled to the next meeting".
    Not a motion the board is asked to vote on ("that the hearing be continued to the ______"), nor "Continued to
    November 24, 2026" on the agenda of November 24: that's the hearing continued to this one. A
    date before the meeting (the year written wrong: "Cont. to 1/12/2026" on an agenda of November 2026) is another
    meeting all the same."""
    for match in PUT_OFF.finditer(words):
        if PUT_OFF_PROPOSED.search(words[:match.start()]) or PUT_OFF_BLANK.search(match.group("when")):
            continue
        when = said_date(match.group("when"), meeting_date)
        if not (when and meeting_date and when.isoformat() == meeting_date):
            return True
    return False


def put_off_before(text: str, meeting_date: str | None) -> list[dict]:
    """The dates, written with their year, that a recording summary's text puts an item off to ("Continued the hearing
    to January 12th, 2007") and that are before its meeting's date (YYYY-MM-DD): a chair's slip, said and then
    corrected ("January 12th, 2007. ... 2027"), is in the transcript, so it passes as a date, but no item is put off
    to a day already past. Each is a "date" problem. Only the date the words put it off to is read, right after "to"
    (PUT_OFF_TO): not a later one in the sentence ("continued to May 27, 2026, and the March 25, 2026 minutes approved",
    at a meeting of April 22, 2026), nor a section's number ("continued ... to Article 7, Section 7.4.23"). Only words
    that put the item off at this meeting are read: a sentence or clause that starts with them ("Continued the hearing
    to", "Voted to table it until"; PUT_OFF_STARTS), not a postponement told in passing ("The hearing, continued to
    November 10, 2026 at the last meeting, was closed", "Previously tabled until"), nor one said to be an earlier
    meeting's (EARLIER). A date without its year isn't read: it can't be wrong this way."""
    if not meeting_date:
        return []
    out = []
    for match in PUT_OFF.finditer(text):
        if not PUT_OFF_STARTS.search(text[:match.start()]):
            continue
        if EARLIER.search(re.split(r"[.;!?](?:\s|$)", text[match.start():], maxsplit=1)[0]):
            continue
        when = match.group("when")
        found = written_dates.find_dates(when)
        if found and PUT_OFF_TO.fullmatch(when[:found[0].start]) and found[0].day.isoformat() < meeting_date:
            out.append({"kind": "date", "what": when[found[0].start:found[0].end]})
    return out


def proposes_put_off(words: str, meeting_date: str | None) -> bool:
    """Whether an item's words have the board asked to put it off at this meeting, without putting it off: "That the public
    hearing ... be continued to the ______" (Lewiston's City Council, 2026-11-17)."""
    return bool(PUT_OFF.search(words)) and not puts_off(words, meeting_date)


def heard_later(words: str, meeting_date: str | None) -> bool:
    """Whether a hearing's words say it's continued from this meeting or a later one: "Cont. from 11/24/2026" in the
    list of upcoming hearings on the agenda of November 24 is heard another time."""
    if not meeting_date:
        return False
    for match in CONTINUED_FROM.finditer(words):
        when = said_date(match.group("when"), meeting_date)
        if when and when.isoformat() >= meeting_date:
            return True
    return False


# What a vote's words can't say: that the item is placed on file, or for information ("waive the reading and place
# the communication on file", "Info only", "for information only"). Not "receive": "receive final passage" is a vote.
NOT_A_VOTE = re.compile(r"(?i)\bon\s+file\b|\binfo(?:rmation)?\b")
# The fewest letters and digits an action's words have: "FCV" has three; "a" or "x" would be found in any agenda. Words
# shorter than ACTION_WORDS_PLAIN are an abbreviation, in capitals ("FCV", "B&F"), not a word any agenda has ("the").
ACTION_WORDS_LEAST = 3
ACTION_WORDS_PLAIN = 6


def letters_only(text: str) -> str:
    """Text's letters and digits only, lowercase: an agenda's words found whatever their spacing, line breaks,
    or punctuation ("(refer B&F)" in a scan's transcription as "refer B & F")."""
    return re.sub(r"[^0-9a-z]+", "", unicodedata.normalize("NFKC", text).casefold())


# Action words written as a form's label and the value filled in beside it: "Introduced for: Consent". The label is words
# (not a time's "7:00"), of at least ACTION_WORDS_PLAIN letters.
FORM_FIELD = re.compile(r"^\s*(?P<label>[A-Za-z][A-Za-z ]*[A-Za-z])\s*:\s*(?P<value>\S.*?)\s*$")


def in_agenda(words: str, text: str, pages: list[str] | None) -> bool:
    """Whether an item's action words are in the agenda (text: its letters_only()), or, for a form's label and the value
    filled in beside it ("Introduced for: Consent"), both on one of its pages (pages: the page's text): the label in its
    words, and the value as a line of its own, as a form's filled-in field is. A form's text layer can have its labels
    in one place and its values in another."""
    if letters_only(words) in text:
        return True
    field = FORM_FIELD.match(words)
    if not field or not pages:
        return False
    label, value = letters_only(field["label"]), letters_only(field["value"])
    if len(label) < ACTION_WORDS_PLAIN or len(value) < ACTION_WORDS_LEAST:
        return False
    return any(label in letters_only(page) and any(letters_only(line) == value for line in page.splitlines())
               for page in pages)


def action_words(record: dict, i: int) -> str:
    """The words an agenda's item i (from 0) is checked by (item_action_problems()): those its summary gives for its
    action, or, for an item it gives none and lists on a consent agenda, that agenda's heading as the summary gives it for
    its section (summarize.ITEM_SECTIONS's section_words), where the heading names a consent agenda (consent.on_consent()).
    The prompt asks for a section's words where the item has no note of its own, and a consent item's heading is the one
    the model most often leaves out ("*CONSENT AGENDA (*Denotes all items on the Consent Agenda)" over items each
    starred): it's the same heading, checked as an item's words are, so a referral or hearing still isn't borne out by
    it. Which items are on the consent agenda is the summary's reading, as the page folds them by (pipeline/consent.py),
    measured against agendas read by hand (evals/agendas.json)."""
    said = record.get("item_action_words") or []
    words = said[i] if i < len(said) else ""
    if words.strip():
        return words
    sections, headings = record.get("item_sections") or [], record.get("item_section_words") or []
    heading = headings[i] if i < len(headings) else ""
    return heading if i < len(sections) and sections[i] == "consent" and consent.on_consent(heading) else words


def item_action_problems(record: dict, doc: str, meeting_date: str | None = None,
                         pages: list[str] | None = None) -> list[dict]:
    """Each agenda item whose action (summarize.ITEM_ACTIONS) the agenda's text doesn't bear out: the words the
    summary gives for it are too short to mean anything, aren't in the agenda, or don't say what its action is (a
    referral's, a hearing's, or a continued item's), or say another action (a vote's or information's that say referral,
    hearing or continued, a hearing's that put it off to another meeting or say it's continued from this one, a vote's
    that say the item is placed on file, or for information, or that propose to put off an item that's a public hearing). Words are found as in_agenda() finds them, a form's label
    and value on one of pages (the agenda's text by page, where it has them). A date in a continued item's or a hearing's words is read
    against the meeting's (meeting_date): "Continued to November 24" on November 24's agenda is a hearing that night. Noted ("action"), never failed:
    the item is shown, without its action (shown()). A consent item given no words is checked by its consent agenda's
    heading (action_words())."""
    actions, said = record.get("item_actions") or [], record.get("item_action_words") or []
    items = record.get("items") or []
    text = letters_only(doc)
    out = []
    for i, action in enumerate(actions):
        if action == "unstated":
            continue
        words = action_words(record, i)
        # Words for a vote or for information that say the item is sent on or heard ("refer O&A" given for a vote)
        # say another action. Where the consent heading stands in for the item's words, which says neither, so does
        # the item's phrase ("Tax stabilization request, referred to the Finance Committee" given for a vote).
        lent = words != (said[i] if i < len(said) else "")
        says = {a for text in (words, items[i] if lent and i < len(items) else "") for a, p in SAYS_ACTION.items()
                if p.search(text)} | ({"continued"} if puts_off(words, meeting_date) else set())
        short = len(letters_only(words)) < ACTION_WORDS_PLAIN and words != words.upper()
        if (len(letters_only(words)) < ACTION_WORDS_LEAST or short or not in_agenda(words, text, pages)
                or (action in ("referred", "continued") and action not in says)
                # A hearing is said to be one, and not put off to another meeting or continued from this one.
                or (action == "hearing" and ("hearing" not in says and not PUT_OFF.search(words)
                                             or "continued" in says or heard_later(words, meeting_date)))
                # Words for a vote or information that say the item is sent on, heard, or put off say another action.
                or (action in ("vote", "information") and says)
                or (action == "vote" and NOT_A_VOTE.search(words))
                # A vote to put off a public hearing is the hearing, taken up at this meeting ("be continued to the
                # ______" given for a vote, of an item that's a public hearing).
                or (action == "vote" and proposes_put_off(words, meeting_date)
                    and SAYS_ACTION["hearing"].search(items[i] if i < len(items) else ""))):
            out.append({"field": "item_actions", "entry": i + 1, "kind": "action", "what": f"{action}: {words}"})
    return out


def item_section_problems(record: dict, doc: str, pages: list[str] | None = None) -> list[dict]:
    """Each agenda item whose consent section (summarize.ITEM_SECTIONS) the agenda's text doesn't bear out: the heading
    words the summary gives for it don't name a consent agenda (pipeline/consent.py on_consent(): not "Items Removed
    from Consent Agenda"), or aren't in the agenda (found as in_agenda() finds an item's action words). Only consent is
    checked: it's the one section the page shows. Noted ("section"), never failed: the item is shown, and isn't folded
    with the consent agenda's (shown())."""
    sections, said = record.get("item_sections") or [], record.get("item_section_words") or []
    text = letters_only(doc)
    out = []
    for i, section in enumerate(sections):
        if section != "consent":
            continue
        words = said[i] if i < len(said) else ""
        if not consent.on_consent(words) or not in_agenda(words, text, pages):
            out.append({"field": "item_sections", "entry": i + 1, "kind": "section", "what": f"{section}: {words}"})
    return out


# ---- How an agenda says to comment in writing or remotely --------------------------------

# A time of day in a deadline's words: "noon", "12:00 pm", "1 p.m.", "1pm", "4:30 PM", "17:00". A bare "4:30" is read
# only where it can't be the morning's or the afternoon's (0:00 to 0:59, 13:00 on); "midnight" isn't read, since it can
# be the start of the day it names or the end.
CLOCK = re.compile(r"(?i)\b(?P<word>noon|midday|midnight)\b|\b(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*(?P<half>[ap])\.?\s*m\b\.?|"
                   r"\b(?P<h24>[01]?\d|2[0-3]):(?P<m24>[0-5]\d)\b")
# A deadline's day named by the meeting's: its own ("1 p.m. the day of the meeting", "noon on meeting day"), or the day
# before ("12:00 pm the day before the Planning Board meeting", "the day prior to the meeting"). Not "2 business days" or
# "48 hours" before it, which take a calendar to read.
SAME_DAY = re.compile(r"(?i)\bday\s+of\s+the\s+(?:[\w&'’-]+\s+){0,5}?meeting\b|\bmeeting\s+day\b")
DAY_BEFORE = re.compile(r"(?i)\b(?:the|one|1)\s+day\s+(?:before|prior\s+to)\b")
# What a deadline's words must be about: written comment, not an interpreter's request or a filing.
ABOUT_COMMENT = re.compile(r"(?i)\b(?:comments?|written|writing|submissions?|testimony|correspondence|input|letters?)\b")
# An email address, whole: not part of a longer one ("clerk@town.gov" in "deputyclerk@town.gov").
EMAIL = re.compile(r"(?i)(?<![a-z0-9._%+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?![a-z0-9-]|\.[a-z0-9])")
# A postal address: a street number and a street's name and kind ("9 Dale Avenue", streets.ADDRESS_IN_TEXT), or a post
# office box. Not a phone number or a room.
PO_BOX = re.compile(r"(?i)\bP\.?\s*O\.?\s*Box\s+\d+")
# What remote comment's words say, in one sentence: a way to take part from afar, and that the public speaks or comments
# by it; not that the meeting can be watched or listened to.
REMOTE = re.compile(r"(?i)\b(?:zoom|remote(?:ly)?|virtual(?:ly)?|tele(?:phone|conference)|phone|call[\s-]*in|dial|webex|"
                    r"microsoft\s+teams|video\s*conferenc(?:e|ing))\b")
SPEAKS = re.compile(r"(?i)\b(?:comments?|commenting|speak(?:ing)?|testimony|testify|input|participat(?:e|ion)|be\s+heard|"
                    r"raise\s+(?:your|their)\s+hand)\b")
WATCH_ONLY = re.compile(r"(?i)\b(?:stream(?:ed|ing)?|broadcast|watch(?:ed|ing)?|view(?:ed|ing)?|listen(?:ing)?|televised)\b")


def clock_times(words: str) -> set[str]:
    """The times of day in a deadline's words, as HH:MM."""
    out = set()
    for m in CLOCK.finditer(words or ""):
        if m["word"]:
            if m["word"].lower() != "midnight":
                out.add("12:00")
        elif m["h"] and 1 <= int(m["h"]) <= 12:
            out.add(f"{int(m['h']) % 12 + (12 if m['half'].lower() == 'p' else 0):02d}:{m['m'] or '00'}")
        elif m["h24"] and (int(m["h24"]) == 0 or int(m["h24"]) >= 13):
            out.add(f"{int(m['h24']):02d}:{m['m24']}")
    return out


def named_days(words: str, meeting_date: str | None) -> set[str]:
    """The days a deadline's words name (YYYY-MM-DD): the dates they give, a date without its year read in the meeting's,
    and the meeting's day, or the day before it, where they name it by the meeting (SAME_DAY, DAY_BEFORE)."""
    near = date.fromisoformat(meeting_date) if meeting_date else None
    out = {d.day.isoformat() for d in written_dates.find_dates(words, near=near)}
    if near and SAME_DAY.search(words or ""):
        out.add(near.isoformat())
    if near and DAY_BEFORE.search(words or ""):
        out.add((near - timedelta(days=1)).isoformat())
    return out


def in_text(words: str, text: str) -> bool:
    """Whether an agenda's words, of at least ACTION_WORDS_PLAIN letters and digits, are in its text (letters_only())."""
    plain = letters_only(words or "")
    return len(plain) >= ACTION_WORDS_PLAIN and plain in text


def emails(doc: str) -> set[str]:
    """Every email address in a document's text, lowercase: as written, and as a PDF's text may break one at a line's
    end, where the line ends in "@", "." or "-", or the next starts with "@" or "." ("PublicInput@ham-\nden.org" is
    PublicInput@hamden.org or PublicInput@ham-den.org)."""
    kept = re.sub(r"(?<=[@.-])[ \t]*\n[ \t]*(?=\w)|(?<=\w)[ \t]*\n[ \t]*(?=[@.]\w)", "", doc)
    dropped = re.sub(r"(?<=\w)-[ \t]*\n[ \t]*(?=\w)", "", doc)
    return {m.group(0).casefold() for text in (doc, kept, dropped) for m in EMAIL.finditer(text)}


def postal(send_to: str) -> bool:
    """Whether send_to is a postal address: a street number and a street ("9 Dale Avenue"), or a post office box."""
    return bool(streets_mod.ADDRESS_IN_TEXT.search(send_to) or PO_BOX.search(send_to))


def remote_said(words: str) -> bool:
    """Whether remote comment's words say, in one sentence, that the public comments or speaks from afar, and not only
    that the meeting can be watched."""
    return any(REMOTE.search(s) and SPEAKS.search(s) and not WATCH_ONLY.search(s)
               for s in re.split(r"(?<=[.;!?])\s+", words))


def comment_problems(record: dict, doc: str, meeting_date: str | None = None) -> list[dict]:
    """Each part of an agenda's comment (summarize.COMMENT_LABELS) its text doesn't bear out, kind "comment", part naming
    it ("deadline", "send_to", "remote"):
    - a deadline whose words aren't in the agenda or aren't about written comment (ABOUT_COMMENT), whose words don't name
      exactly its day (a date, or the meeting's day or the day before: named_days()), or name another time than its own,
      or a time it leaves out (clock_times()), or that falls after the meeting;
    - an address that isn't an email address found whole in the agenda (emails()), or a postal address (postal()) found
      in it;
    - remote comment whose words aren't in the agenda, or don't say in one sentence that the public comments or speaks
      from afar (remote_said()).
    Noted, never failed: the meeting page leaves the part out (comment_shown()). A part that isn't a string is a problem."""
    comment = record.get("comment")
    if not isinstance(comment, dict):
        return [{"field": "comment", "kind": "comment", "part": part, "what": f"{part}: not read"}
                for part in ("deadline", "send_to", "remote")] if comment else []
    text = letters_only(doc)
    out = []

    def problem(part: str, what: str) -> None:
        out.append({"field": "comment", "kind": "comment", "part": part, "what": f"{part}: {what}"[:300]})

    def string(key: str) -> str | None:
        value = comment.get(key)
        return (value or "").strip() if value is None or isinstance(value, str) else None

    words, day, time = string("deadline_words"), string("deadline_date"), string("deadline_time")
    if day is None or time is None or words is None:
        problem("deadline", "not text")
    elif day or time:
        times = clock_times(words)
        if (not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or not in_text(words, text) or not ABOUT_COMMENT.search(words)
                or named_days(words, meeting_date) != {day} or times != ({time} if time else set())
                or (meeting_date and day > meeting_date)):
            problem("deadline", f"{day} {time} ({words})")
    send_to = string("send_to")
    if send_to is None:
        problem("send_to", "not text")
    elif send_to:
        found = (send_to.casefold() in emails(doc) if EMAIL.fullmatch(send_to)
                 else postal(send_to) and in_text(send_to, text))
        if not found:
            problem("send_to", send_to)
    remote = string("remote_words")
    if remote is None:
        problem("remote", "not text")
    elif remote and not (in_text(remote, text) and remote_said(remote)):
        problem("remote", remote)
    return out


def comment_shown(record: dict, fc: dict) -> dict | None:
    """An agenda's comment as the site shows it: its deadline (deadline_date, and deadline_time or None), send_to, and
    remote (True or absent), each only where the fact check found it in the agenda's own text layer (comment_problems());
    None for one with nothing left, or an agenda checked against a scan's transcription (a misread address would be a
    working link to the wrong inbox) or nothing at all."""
    comment = record.get("comment")
    if (not isinstance(comment, dict) or fc.get("source") not in ("pdf", "partial")
            or fc.get("comment_version") != COMMENT_VERSION):
        return None
    doubted = {p.get("part") for p in fc.get("problems", []) if p["field"] == "comment"}
    out = {}
    if comment.get("deadline_date") and "deadline" not in doubted:
        out.update(deadline_date=comment["deadline_date"], deadline_time=comment.get("deadline_time") or None)
    if comment.get("send_to") and "send_to" not in doubted:
        out["send_to"] = comment["send_to"].strip()
    if comment.get("remote_words") and "remote" not in doubted:
        out["remote"] = True
    return out or None


# ---- A recording's votes: a committee's, and those left out ------------------------------

# A vote announced as it's taken: "the motion passes", "Motion carries 7-0", "that paper has been enrolled", "the ayes have
# it", "Six in the affirmative, one absent" (SPOKEN_COUNT). Not "once it was approved": a vote talked about.
ANNOUNCED = re.compile(r"(?i)\b(?:motion|amendment|order|paper|item|petition|resolution)s?\s+(?:ha(?:s|ve)\s+been\s+|is\s+|was\s+)?"
                       r"(?:passe[sd]|carrie[sd]|fail(?:s|ed)|adopted|approved|defeated|enrolled|ordained|granted)\b|"
                       r"\b(?:ayes|nays|yeas|noes)\s+have\s+it\b|" + SPOKEN_COUNT.pattern)
# A vote recounted, not taken: "We did vote it and it failed at that point", "the committee needed to approve that
# transfer, and we did".
RECOUNTED = re.compile(r"(?i)\b(?:we|they|it|that|the\s+committee)\s+(?:did(?!\s*n[o'’]t)|voted|failed|passed|approved|"
                       r"recommended|was\s+(?:voted|defeated|approved))\b|\bat\s+that\s+point\b")
# A vote being taken: the roll called, or the question put. With RECOUNTED, a quote that has one is this meeting's vote.
TAKEN = re.compile(r"(?i)\bcall\s+the\s+roll\b|\ball\s+(?:those\s+)?in\s+favou?r\b|\bwe\s+will\s+(?:call|take)\b")
COMMITTEE = re.compile(r"(?i)\b(?:sub)?committee\b")
# How much of the transcript before a quote is read for who voted ("the Ordinance Committee ... we did vote it").
RECOUNTED_BEFORE = 1500


def recounted(quote: str, located: Located, body: str = "") -> list[dict]:
    """A recording's decision whose quote recounts a committee's vote rather than taking the board's: it says a vote
    was taken (RECOUNTED), announces none and puts no question (ANNOUNCED, TAKEN), and a committee other than the board
    (body: its name, "School Committee", which isn't taken for another) is named in it or in the transcript just
    before it. Malden's City Council, 2026-10-27: the chair recounted an amendment that
    "failed" in the Rules and Ordinance Committee, which the summary listed as the council's. Of the network's 575
    decisions from recordings with their transcripts (2026-11-17), it finds 2, both a committee's."""
    m = RECOUNTED.search(quote)
    if not m or ANNOUNCED.search(quote) or TAKEN.search(quote):
        return []
    places = located.find(quote)
    before = located.doc[max(0, places[0][0] - RECOUNTED_BEFORE):places[0][0]] if places else ""
    said = before + " " + quote
    if body.strip():
        said = re.sub(r"\s+".join(map(re.escape, body.split())), " ", said, flags=re.I)
    if not COMMITTEE.search(said):
        return []
    return [{"kind": "committee", "what": m.group(0)}]


# How far from a decision's quote a vote announced (ANNOUNCED) is taken for that decision's, and how much of the
# transcript before it says what the motion was, for a procedural one; and how close two announcements are taken for
# the same vote, said twice ("Motion carries. Motion carries.").
UNLISTED_NEAR, MOTION_BEFORE, SAME_VOTE = 1500, 600, 100
# A procedural motion, which a recording's summary leaves out (summarize.KINDS["recording"]): the minutes, adjourning,
# the agenda, a recess, more time for a speaker, opening or closing a public hearing, a closed session.
PROCEDURAL = re.compile(r"(?i)\bminutes\b|\badjourn|\brecess\b|\b(?:the|this|tonight's)\s+agenda\b|\bmore\s+time\b|"
                        r"\bextend\w*\s+(?:[\w'’]+\s+){0,3}time\b|\bsuspen\w+\s+(?:of\s+)?the\s+rules\b|"
                        r"\b(?:executive|non-?public)\s+session\b|\b(?:open|close)\w*\s+(?:the\s+)?public\s+hearings?\b|"
                        r"\bpass\s+time\b")


def unlisted(doc: str, located: Located, quotes: list[str]) -> list[dict]:
    """The votes a recording's transcript announces (ANNOUNCED) that none of its summary's decisions is about: none
    of their quotes is within UNLISTED_NEAR of it, and it isn't a procedural motion's (PROCEDURAL). Each is listed
    ("unlisted", noted: python -m pipeline.factcheck lists it, for the summary to be made or read again), with the
    transcript's words before it. Nothing is shown or hidden for it: of the 27 in 14 of the network's 125 recording
    summaries with their transcripts (2026-11-17), 21 were votes the summary left out (orders for a public hearing,
    licenses renewed, items approved, roll calls), and the rest procedural motions PROCEDURAL doesn't read, a vote
    talked about, or a decision's vote whose quote isn't found in the transcript."""
    spans = [place for quote in quotes if quote.strip() for place in located.find(quote)]
    out, last = [], None
    for m in ANNOUNCED.finditer(doc):
        # Said again right after: the same vote. Each is held to the one before it, so votes taken one after another
        # (a consent agenda's items) are each read.
        again = last is not None and m.start() - last < SAME_VOTE
        last = m.end()
        if again:
            continue
        if any(s - UNLISTED_NEAR <= m.start() <= e + UNLISTED_NEAR for s, e in spans) \
                or PROCEDURAL.search(doc[max(0, m.start() - MOTION_BEFORE):m.start()]):
            continue
        out.append({"kind": "unlisted", "what": " ".join(doc[max(0, m.start() - 200):m.end()].split())})
    return out


# ---- What's shown ------------------------------------------------------------------

def without_tally(text: str, tally: str) -> str:
    """The text without a vote count, and the words that only introduce it: "Approved the plan,
    5-0." is "Approved the plan."; "voted 2-0-1 to recommend" is "voted to recommend"; and the
    Spanish "con votación 5-0" goes as well."""
    # The count itself, not the end of a longer figure ("15-1" for "5-1") or the start of one ("vote 5-10").
    t = rf"(?<![\d$#.,/-]){re.escape(tally)}(?![\d/-]|[.,]\d)"
    for pattern in (
        rf"\s*\(\s*{t}\s*\)",                                                       # "(4-0)"
        rf",\s*(?:approved|passed|passing)\s+{t}(?=\s*(?:[.;]|$))",                     # ", approved 5-0." at the end
        rf"[,;]?\s*(?:by|on|with)\s+an?\s+{t}\s+vote\b",                                # "by a 5-0 vote"
        rf"[,;]?\s*(?:(?:con|por)\s+(?:una\s+)?)?votaci[oó]n\s+(?:de\s+)?{t}",           # "con votación 5-0"
        rf"[,;]?\s*(?:by\s+a\s+)?vote\s+(?:of\s+)?{t}",                                 # "vote 4-1", "by a vote of 4-1"
        rf"[,;]?\s*{t}\s+(?:vote|votos?)\b",                                           # ", 3-2 vote"
        rf"[,;]?\s*(?:por\s+)?{t}(?=\s*(?:[.;,:)—]|$))",                                # ", 5-0." at the end
        rf"\s+{t}(?=\s)",                                                              # "approved 5-0 with"
    ):
        new = re.sub(pattern, "", text, count=1, flags=re.I)
        if new != text:
            text = new
            break
    text = re.sub(r"\s+([,.;)])", r"\1", text)
    text = re.sub(r",\s*\(", " (", text)
    text = re.sub(r"([,;])\s*([.;])", r"\2", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def written_count(text: str, tally: str, lang: str) -> str | None:
    """A vote count the check found in an English text (tally, a TALLY or CONTRADICTED match) as another text in
    lang writes it: the same numbers, joined by that language's words (COUNT_WORDS), so "8 to 0 with 1 opposed" is
    "8 a 0, con 1 en contra" in Spanish. The first such count in the text, or None where it has none."""
    # As the English writes it (a count in figures, most often), else in the language's words.
    found = re.search(rf"(?<![\d$#.,/-]){re.escape(tally)}(?![\d/-]|[.,]\d)", text)
    if found:
        return found.group(0)
    words = COUNT_WORDS.get(lang)
    if m := TALLY.fullmatch(tally):
        first, second, third = m.groups()
        third = rf"\s*[-–]\s*{third}" if third else ""
        # With a dash of another kind ("4–1"), else the language's words ("4 a 1"): a range written that way
        # before it ("de 4 a 1 carriles") isn't taken for it.
        for to in (r"[-–]", *([words["to"]] if words else [])):
            found = re.search(rf"(?<![\d$#.,/-]){first}\s*(?:{to})\s*{second}{third}(?![\d/-]|[.,]\d)", text, re.I)
            if found:
                return found.group(0)
        return None
    elif (m := CONTRADICTED.fullmatch(tally)) and words:
        count = m.group("count")
        n = int(count) if count.isdigit() else COUNT_WORDS["en"]["numbers"].index(count.lower()) + 1
        count = rf"{n}(?!\d)" + (rf"|{words['numbers'][n - 1]}" if n <= len(words["numbers"]) else "")
        third = rf"\s*[-–]\s*{m.group('third')}" if m.group("third") else r"(?!\s*[-–]\s*\d)"
        pattern = against_pattern(lang, m.group("first"), third, rf"(?<!\w)(?:{count})(?!\w)")
    else:
        return None
    found = re.search(pattern, text, re.I)
    return found.group(0) if found else None


def respelled(text: str, what: str, fix: str) -> str:
    """A text with a misheard street address (a "spelling" problem's what) as the town spells it (its fix). A
    translation may write the address in its own way ("la calle Stanley 38" for "38 Stanley Street"), but keeps the
    street's name as it is: there, the name is respelled where its house number is right beside it ("la calle
    Stanley 38"), not where another number is near ("Stanley, 38 votos", "el 38% de Stanley Park")."""
    if what in text:
        return text.replace(what, fix)
    number = HOUSE_NUMBER.match(what)
    if not number or not fix.startswith(number.group(0)):
        return text
    *name, kind = what[number.end():].split()
    name, fixed = " ".join(name), " ".join(fix[number.end():].split()[:-1])
    if not name or name == fixed:
        return text
    # The number right before the name ("38 Stanley"), or right after it or the street's type as the English writes
    # it ("calle Stanley 38", "Stanley Street 38"), and then not a word of its own ("Stanley 38 votos").
    between = re.compile(rf"\s+(?:{re.escape(kind.rstrip('.'))}\.?\s+)?")
    house = re.escape(number.group(0).strip())
    before = [h.end() for h in re.finditer(rf"(?<![\w.,#]){house}(?=\s)", text)]
    after = [h.start() for h in re.finditer(rf"(?<![\w.,#]){house}(?!\w|[.,]\d|\s*%|\s+[^\W\d_])", text)]
    out, end = [], 0
    for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text):
        if any(re.fullmatch(r"\s+", text[e:m.start()]) for e in before if e <= m.start()) \
                or any(between.fullmatch(text[m.end():s]) for s in after if s >= m.end()):
            out += [text[end:m.start()], fixed]
            end = m.end()
    return "".join(out) + text[end:]


def sentences(text: str) -> list[str]:
    """A summary's sentences (a period, question, or exclamation mark, then a capital letter)."""
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡])", text or "") if s]


# A summary's text that writes about what the model was given, not about the meeting: "No agenda for this meeting
# appears in the document provided." (Boston's Retirement Board, 2026-12-22, whose agenda was the city's memo of
# its 2026 meeting dates), "The document is a memo listing ...", "this PDF", "unclear from the text", "the vote
# isn't in the document.". A reader sees no document "provided" to anyone, so the sentence reads as a broken page. It
# happens wherever a town posts something else as a meeting's only file (a schedule, a cancellation notice, a cover
# letter), so it's caught by its words, not by reading pages. Not words about a meeting's own papers: "documents
# provided by the developer", "the materials provided were incomplete", "the text of the ordinance", "The document
# outlines 300 new units" (a reporter's way of naming a plan), "errors in the transcript" (a hearing's), "the PDF of the
# budget is posted": a word that names a summary's input only where nothing else reads that way, since what's matched
# isn't shown.
ABOUT_INPUT = re.compile(
    # "the document provided.", "in the text given,", "the PDF provided here": what was given, at its clause's end, not
    # "the documents provided by the applicant" or "the text provided and voted to adopt it".
    r"(?i)\b(?:the|this)\s+(?:document|text|pdf|transcript|excerpt|input)s?\s+(?:you\s+)?(?:provided|given|supplied|"
    r"uploaded|shared)(?=\s*(?:[.,;:!?)]|$|\s+(?:here|above|below|to\s+me)\b))"
    # "the provided document", "based on the given text", "the provided agenda".
    r"|\b(?:the|this)\s+(?:provided|uploaded|supplied|given)\s+(?:document|text|pdf|file|transcript|excerpt|input|agenda|"
    r"minutes)\b"
    # "this PDF".
    r"|\bthis\s+pdf\b"
    # "The document is a memo ...", "The transcript doesn't say ...", "The document appears to be a cover letter": the
    # document itself as a sentence's subject, with what only a reader of it as a file would say of it.
    r"|(?:^|[.;:!?]\s+|,\s+(?:but|and|so)\s+)(?:the|this)\s+(?:document|pdf|transcript)\s+(?:doesn't|does\s+not|isn't|"
    r"is\s+not|appears|seems|lacks|has\s+no|only|ends|cuts\s+off)\b"
    r"|(?:^|[.;:!?]\s+)(?:the|this)\s+(?:document|pdf)\s+is\s+(?:a|an|only)\b"
    # "It is unclear from the text", "not clear from the document".
    r"|\b(?:unclear|not\s+clear)\s+from\s+(?:the|this)\s+(?:document|text|pdf|transcript|excerpt)\b"
    # "... isn't in the document.": the document as where something is or isn't, at its clause's end.
    r"|\b(?:in|within)\s+(?:the|this)\s+(?:document|pdf)(?=\s*(?:[.,;:!?]|$))")


def about_input(text: str) -> str | None:
    """The words in a summary's text that write about what the model was given (ABOUT_INPUT), or None."""
    m = ABOUT_INPUT.search(text or "")
    return m.group(0).strip(" .,;:!?") if m else None


def input_problems(record: dict, kind: str) -> list[dict]:
    """Each headline, short headline, sentence of the summary, item or decision of a summary that writes about the
    document the model was given rather than about the meeting (about_input()): kind "input", never only noted, and
    hidden wherever the summary was checked, and wherever it wasn't (shown()), as it needs no document to find. Each
    sentence of the summary is its own ("what": the sentence), so the others are shown."""
    problems = []
    for field in (*FIELDS.get(kind, ()), "short_headline", "decision_titles"):
        value = record.get(field)
        if not value:
            continue
        if isinstance(value, list):
            problems += [{"field": field, "entry": i + 1, "kind": "input", "what": words}
                         for i, text in enumerate(value) if isinstance(text, str) and (words := about_input(text))]
        elif not isinstance(value, str):
            continue
        elif field == "summary":
            problems += [{"field": field, "kind": "input", "what": s} for s in sentences(value) if about_input(s)]
        elif words := about_input(value):
            problems.append({"field": field, "kind": "input", "what": words})
    return problems


def hides(fc: dict, p: dict) -> bool:
    """Whether a problem keeps its entry, or its headline or summary, off the site (shown()): one found
    against the document's full text that isn't only noted. A decision's title is shown without its own. A short
    headline with one isn't shown wherever it was checked, as a title isn't (check()). Text that writes about the
    model's input ("input", input_problems()) isn't shown however the summary was checked: it needs no document."""
    if p["kind"] in NOTED or p["field"] == "decision_titles":
        return False
    return fc["result"] == "failed" or p["field"] == "short_headline" or p["kind"] == "input"


def shown(display: dict | None, record: dict | None, kind: str, lang: str | None = None) -> dict | None:
    """A summary as the site shows it (display: the record, or its translation, entry by entry, in lang,
    by default the language being built), after its fact check (record's "fact_check"):
    - checked against the document's full text, a decision or agenda item with something not
      in the document isn't shown, nor is such a headline, or such a sentence of the summary
      (the whole summary, in another language, where its sentences can't be matched);
      "not_shown" counts the entries left out, for the page to say so;
    - what's only noted (NOTED: a number or name far from its decision's quote, a decision whose
      result the minutes don't give near its quote, one whose outcome's own words aren't in it or its
      quote, shown without its outcome) is shown, as it is in a summary that passed,
      even where another entry of the summary failed: a decision is held back for its own
      problems, never for another decision's;
    - wherever it was checked, a vote count the document doesn't give (near its decision's quote,
      for a decision with one), or one that says no one was against beside someone who was, is left
      out of the text, in a translation as it writes the count (written_count());
    - a recording's misheard street name ("spelling") is shown as the town spells it, in a
      translation too (respelled());
    - each decision shown has its page and the quote found there under "decision_pages" ([page,
      quote], or [None, None] where the page isn't known), where the check gave them;
    - a recording's decision shown has its time in the recording under "decision_times" ([seconds, part],
      or None where it wasn't kept), where the check gave them (pipeline/moments.py);
    - an agenda's comment (how to comment in writing or remotely) keeps only the parts the check found in the agenda
      (comment_shown()).
    Weaker checks (scanned pages, a transcription) hide nothing else: what they can't find may be
    on a page they can't read. Nor does no check at all, but for text that writes about the model's input
    (input_problems()), which is found here, in a summary checked before it was looked for too, and never shown."""
    about = input_problems(record, kind) if display and record else []
    if not display or not record or (not record.get("fact_check") and not about):
        # An item's action, and how to comment, are shown only where the agenda's words for them were found.
        unchecked = ("item_actions", "item_sections", "comment")
        return ({k: v for k, v in display.items() if k not in unchecked} if display and any(k in display for k in unchecked)
                else display)
    fc = record.get("fact_check") or {"source": "none", "result": "unchecked", "problems": []}
    had = {(p["field"], p.get("entry"), p["what"]) for p in fc["problems"] if p["kind"] == "input"}
    if new := [p for p in about if (p["field"], p.get("entry"), p["what"]) not in had]:
        fc = {**fc, "problems": fc["problems"] + new}
    out = dict(display)
    english = (lang == "en") if lang else (display is record or display.get("headline") == record.get("headline"))
    lang = "en" if english else lang or i18n.language()

    def untallied(text: str, tally: str) -> str:
        if english:
            return without_tally(text, tally)
        written = written_count(text, tally, lang)
        return without_tally(text, written) if written else text

    hidden: dict[str, set] = {}
    for p in fc["problems"]:
        field = p["field"]
        if field not in out or not out[field] or field == "decision_titles":
            continue
        if p["kind"] == "spelling":
            fix = lambda t: respelled(t, p["what"], p["fix"])  # noqa: E731
            if isinstance(out[field], list):
                i = p["entry"] - 1
                out[field] = [fix(t) if j == i and t else t for j, t in enumerate(out[field])]
            else:
                out[field] = fix(out[field])
        elif p["kind"] == "tally":
            if isinstance(out[field], list):
                i = p["entry"] - 1
                if i < len(out[field]):
                    out[field] = [untallied(t, p["what"]) if j == i else t for j, t in enumerate(out[field])]
            else:
                out[field] = untallied(out[field], p["what"])
        elif hides(fc, p):
            hidden.setdefault(field, set()).add(p.get("entry"))
    gone = hidden.get("decisions", set())
    # Each decision's outcome (decision_evidence), kept beside the decisions shown, for the site to say it beside
    # each one; none for a decision whose outcome the check questioned.
    evidence = record.get("decision_evidence") or []
    if evidence and len(evidence) == len(record.get("decisions") or []) == len(out.get("decisions") or []):
        doubted = {p.get("entry") for p in fc["problems"] if p["field"] == "decisions" and p["kind"] in ("outcome", "unsaid")}
        out["decision_outcomes"] = [None if j + 1 in doubted else (e or {}).get("outcome")
                                    for j, e in enumerate(evidence) if j + 1 not in gone]
    # And each one's title, whether it's main, and its topic (summarize.split_decisions), beside the decisions
    # shown; a translation's titles are its own, or none.
    untitled = {p.get("entry") for p in fc["problems"] if p["field"] == "decision_titles" and p["kind"] != "spelling"}
    respellings = [p for p in fc["problems"] if p["field"] == "decision_titles" and p["kind"] == "spelling"]
    for field in ("decision_titles", "decision_main", "decision_topics"):
        values = (record if english or field != "decision_titles" else display).get(field) or []
        if values and len(values) == len(record.get("decisions") or []) == len(out.get("decisions") or []):
            if field == "decision_titles":
                values = [functools.reduce(lambda t, q: respelled(t, q["what"], q["fix"]) if t else t,
                                           [q for q in respellings if q["entry"] == j + 1], v) for j, v in enumerate(values)]
            out[field] = [None if field == "decision_titles" and j + 1 in untitled else v
                          for j, v in enumerate(values) if j + 1 not in gone]
        else:
            out.pop(field, None)
    # Each agenda item's action (summarize.split_items), beside the items shown: "unstated" where the agenda's
    # words for it weren't found (item_action_problems()); none at all for an agenda with no text to look in.
    actions = record.get("item_actions") or []
    if actions and fc["source"] != "none" and len(actions) == len(record.get("items") or []) == len(out.get("items") or []):
        doubted = {p.get("entry") for p in fc["problems"] if p["field"] == "item_actions"}
        out["item_actions"] = ["unstated" if j + 1 in doubted else a for j, a in enumerate(actions)
                               if j + 1 not in hidden.get("items", set())]
    else:
        out.pop("item_actions", None)
    # And each one's section (summarize.split_items), beside the items shown: "none" where the check didn't find a
    # consent section's heading (item_section_problems()); none at all for an agenda with no text to look in.
    sections = record.get("item_sections") or []
    if sections and fc["source"] != "none" and len(sections) == len(record.get("items") or []) == len(out.get("items") or []):
        doubted = {p.get("entry") for p in fc["problems"] if p["field"] == "item_sections"}
        out["item_sections"] = ["none" if j + 1 in doubted else s for j, s in enumerate(sections)
                                if j + 1 not in hidden.get("items", set())]
    else:
        out.pop("item_sections", None)
    # How the agenda says to comment in writing or remotely, each part only where the check found it (comment_shown()).
    out.pop("comment", None)
    if kind == "agenda" and (comment := comment_shown(record, fc)):
        out["comment"] = comment
    # Each decision's page and quote (check()), for the site to cite it, kept beside the decisions shown.
    on_page = fc.get("pages")
    if on_page and len(on_page) == len(record.get("decisions") or []) == len(out.get("decisions") or []):
        quotes = [(e or {}).get("quote") for e in record.get("decision_evidence") or []]
        out["decision_pages"] = [[page, quotes[j] if page and j < len(quotes) else None]
                                 for j, page in enumerate(on_page) if j + 1 not in gone]
    # A recording's decision's time in it, [seconds, part] or None where it wasn't kept (pipeline/moments.py), for the
    # site to link its moment, kept beside the decisions shown.
    times = fc.get("times")
    if times and len(times) == len(record.get("decisions") or []) == len(out.get("decisions") or []):
        out["decision_times"] = [t for j, t in enumerate(times) if j + 1 not in gone]
    for field, entries in hidden.items():
        if isinstance(out[field], list):
            out[field] = [t for j, t in enumerate(out[field]) if j + 1 not in entries]
            out["not_shown"] = out.get("not_shown", 0) + len(entries)
        elif field == "summary" and english:
            # What isn't in the document, or the clause that says the opposite of its decision (without the
            # vote counts taken out of the text above).
            tallies = [p["what"] for p in fc["problems"] if p["field"] == "summary" and p["kind"] == "tally"]
            whats = [functools.reduce(without_tally, tallies, p["what"].rsplit(": says ", 1)[0]) if p["kind"] == "outcome"
                     else p["what"] for p in fc["problems"] if p["field"] == "summary" and p["kind"] != "tally"]
            out[field] = " ".join(s for s in sentences(out[field]) if not any(w in s for w in whats))
        else:
            out[field] = ""
    return out


# How a summary was checked, as its page says (how_checked()): against the PDF's own text, against
# it where its pages have text, against the model's transcription of a scan, or not at all.
HOW_CHECKED = ("pdf", "partial", "ai", "recording", "none")
# Minutes summarized before this version of the prompt have no quote or outcome for their decisions,
# so none of them is anchored in the minutes (the decision_evidence checks in check()).
ANCHORED_SINCE = 3


def how_checked(record: dict | None, kind: str | None = None) -> str | None:
    """How a summary was checked against its document, from what its record already holds, for the
    line each summary carries: "pdf", "partial", "ai", "recording" (its recording's transcript), or "none" (no check saved, a scan with no text
    or transcription to check against, or minutes from before ANCHORED_SINCE). None for no summary, and for
    a document filed as minutes that isn't any, whose summary isn't shown."""
    if not record or record.get("is_minutes") is False:
        return None
    kind = kind or kind_of(record)
    fc = record.get("fact_check") or {}
    if kind == "minutes" and (record.get("prompt_version") or 0) < ANCHORED_SINCE:
        return "none"
    source = fc.get("source")
    return source if source in HOW_CHECKED else "none"


def kind_of(record: dict) -> str:
    return record.get("kind") or ("minutes" if "decisions" in record else "agenda")


def report(data_dir: Path) -> str:
    """Every summary whose check found something."""
    lines, counts = [], {}
    for file in sorted((data_dir / "summaries").glob("*.json")):
        record = data_format.load("summary", file)
        fc = record.get("fact_check")
        result = fc["result"] if fc else "not checked yet"
        counts[result] = counts.get(result, 0) + 1
        if not fc or not fc["problems"]:
            continue
        lines.append(f"{file.stem[:12]} ({kind_of(record)}, {fc['source']}, {result}): {record.get('source_url', '')}")
        for p in fc["problems"]:
            where = p["field"] + (f" {p['entry']}" if "entry" in p else "")
            lines.append(f"  {where}: {p['kind']} {p['what']!r}" + (f" (the agenda: {p['agenda']!r})" if p.get("agenda") else ""))
    head = ", ".join(f"{n} {r}" for r, n in sorted(counts.items()))
    return f"Summaries: {head}\n" + "\n".join(lines) + ("\n" if lines else "")


def main() -> None:
    from pipeline.config import DATA_DIR
    parser = argparse.ArgumentParser(description="Summaries whose facts weren't found in their documents")
    parser.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    print(report(args.data), end="")


if __name__ == "__main__":
    main()
