"""Build the static site into _site/.

Each file under site/pages/ is a Jinja template that extends the shared
layout. A page at site/pages/<path>/index.html is served at /<path>/, so every
section and sub-page has a real, linkable URL on GitHub Pages. Pages for
individual records (one per meeting, one per board) are generated from the
JSON in data/.

Usage:
    python -m pipeline.build_site [--town gloucester] [--out _site]
"""

from __future__ import annotations

import argparse
import copy
import csv
import dataclasses
import functools
import hashlib
import json
import re
import shutil
from collections import defaultdict
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, urlencode, urlparse
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

import markdown
from jinja2 import BytecodeCache, Environment, FileSystemLoader, StrictUndefined, pass_context
from jinja2.defaults import DEFAULT_FILTERS
from markupsafe import Markup, escape

from pipeline.config import DATA_DIR, DEFAULT_TOWN, ENGINE_DIR, TOWN_DIR, TOWN_STATIC_DIR, colors, load_config
from pipeline.documents import open_documents
from pipeline import absences
from pipeline import change_feed
from pipeline import archive_decisions
from pipeline import document_archive
from pipeline import agenda_time
from pipeline import bucket_data
from pipeline import home_happened
from pipeline import freshness
from pipeline import browser_checks
from pipeline import changes
from pipeline import consent
from pipeline import continued
from pipeline import glossary
from pipeline import hearings
from pipeline import threads
from pipeline import next_step
from pipeline import common_strings
from pipeline import contrast
from pipeline import digest
from pipeline import digest_subject
from pipeline import dnn
from pipeline import legistar
from pipeline import meeting_sources
from pipeline import primegov
from pipeline import reporters
from pipeline import search_index as site_search
from pipeline import search_answers
from pipeline import factcheck
from pipeline import listings
from pipeline import meeting_calendar
from pipeline import meeting_names
from pipeline import meeting_status
from pipeline import recording_line
from pipeline import row_line
from pipeline import mentions as mentions_mod
from pipeline import moments
from pipeline.meeting_names import words
from pipeline import i18n
from pipeline import fetch_addresses, fetch_districts
from pipeline import officials as officials_mod
from pipeline import share_cards as share_cards_mod
from pipeline import source_311
from pipeline import states
from pipeline import streets as streets_mod
from pipeline import structured
from pipeline import summarize
from pipeline import translate
from pipeline import drupal_votes, votes
from pipeline import written_comment
from pipeline.meeting_store import slugify
from pipeline.i18n import N_, _, month_name, month_year, ngettext, pgettext, plain_date, weekday_name
from pipeline.seeclickfix import block_address, category_label, sensitive, short_address

SITE_DIR = ENGINE_DIR / "site"
PAGES_DIR = SITE_DIR / "pages"
# Each state's own pages and page parts: site/states/<state>/ (see pipeline/states/).
STATES_DIR = SITE_DIR / "states"
STATIC_DIR = SITE_DIR / "static"

# Where address alerts' follow form and emails lead (alert_pages); noindex.
ALERT_PAGES = ("thanks", "problem", "confirm", "manage", "wrong")
# Where the digest's signup form leads, and the pages its emails link (digest_answer_pages); noindex.
DIGEST_ANSWER_PAGES = ("thanks", "problem", "confirm", "unsubscribe")
# Built but kept out of the sitemap: pages search engines are told not to index.
UNLISTED_PAGES = {"/404.html", *(f"/digest/{page}/" for page in DIGEST_ANSWER_PAGES),
                  *(f"/alerts/{page}/" for page in ALERT_PAGES)}
# Page folders built for every town, whether or not they are in the navigation.
SHARED_FOLDERS = {"streets", "data", "search"}
# The site's search (site/pages/search/, pipeline/search_index.py), the last item in the menu, and the open data
# export, a tab under Data.
SEARCH_PAGE = "/search/"
DATA_PAGE = "/data/"
# Page folders built in English only, for now, on a site in more languages: they link no other version.
ENGLISH_ONLY_FOLDERS = {"digest", "alerts"}
# Their pages built in every language all the same: where the digest's signup form leads, as the form is on
# every language's pages (site/templates/digest_line.html), and the confirm and unsubscribe pages its emails link, in
# the language the reader signed up from.
EVERY_LANGUAGE_PAGES = {f"/digest/{page}/" for page in DIGEST_ANSWER_PAGES}


def content_version(path: Path) -> str:
    """The first characters of the hash of a file's content: the ?v= its URL carries, which the network's
    Worker checks against the file it serves before letting browsers keep it for good (worker/sites.js)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def version_static_urls(stylesheet: Path, out_static: Path) -> None:
    """Rewrites a stylesheet's url(/static/...) references with ?v=<the file's content version>, so the
    fonts it loads are cached as the pages' other assets are: for a year, by a URL that changes with the
    file. A file the stylesheet names that isn't there is left as written."""
    def versioned_url(m: re.Match) -> str:
        target = out_static / m.group(2)
        return m.group(0) if not target.is_file() else f"{m.group(1)}?v={content_version(target)}{m.group(3)}"
    css = stylesheet.read_text(encoding="utf-8")
    stylesheet.write_text(re.sub(r"(url\(/static/([^)?#\s\"']+))([)\"'])", versioned_url, css), encoding="utf-8")


def url_for(rel_path: Path) -> str:
    """Map a page file path to its public URL path, e.g. 311/index.html -> /311/."""
    parts = rel_path.parts
    if parts[-1] == "index.html":
        parts = parts[:-1]
        return "/" + "/".join(parts) + ("/" if parts else "")
    return "/" + "/".join(parts)


# ---- Links that leave the site ---------------------------------------------

LINK_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.S)


def opens_new_tab(href: str, own_hosts: set[str]) -> bool:
    """Links to other sites and to PDFs open in a new tab, so visitors keep their place here."""
    url = urlparse(href)
    if url.scheme in ("http", "https") and url.hostname not in own_hosts:
        return True
    return url.path.lower().endswith(".pdf")


def mark_new_tab_links(html: str, own_hosts: set[str]) -> str:
    """Add target=_blank, rel=noopener, an arrow icon, and screen-reader text to outbound links."""
    note = _("(opens in new tab)")
    def fix(match: re.Match) -> str:
        attrs, text = match.group(1), match.group(2)
        href = re.search(r'href="([^"]*)"', attrs)
        if not href or "target=" in attrs or not opens_new_tab(href.group(1), own_hosts):
            return match.group(0)
        if 'class="' in attrs:
            attrs = attrs.replace('class="', 'class="external ', 1)
        else:
            attrs += ' class="external"'
        return f'<a{attrs} target="_blank" rel="noopener">{text}<span class="visually-hidden"> {note}</span></a>'
    return LINK_RE.sub(fix, html)


# A tag's links to this site's own pages ("/meetings/", "/311/#open"), as opposed to
# files ("/static/...", "/311/data/monthly.csv", saved PDFs, "/feed.xml").
TAG_RE = re.compile(r"<(?:a|form)\b[^>]*>")
OWN_PAGE_RE = re.compile(r'\b(href|action)="(/(?!/|static/)(?:[^"#?]*/)?)([#?][^"]*)?"')


def localize_links(html: str, prefix: str) -> str:
    """Point a page's links to the site's own pages at the same language's pages
    (/meetings/ -> /es/meetings/). A link marked with hreflang, the language switch,
    goes where it says."""
    def fix(tag: re.Match) -> str:
        if "hreflang=" in tag.group(0):
            return tag.group(0)
        return OWN_PAGE_RE.sub(lambda m: f'{m.group(1)}="{prefix}{m.group(2)}{m.group(3) or ""}"', tag.group(0))
    return TAG_RE.sub(fix, html)


# ---- Template filters ------------------------------------------------------

def format_date(value: str | date, fmt: str = "long") -> str:
    d = date.fromisoformat(value) if isinstance(value, str) else value
    if fmt == "short":
        # Translators: a date in a list, such as "Thu, Oct 1".
        return _("{weekday}, {month} {day}").format(weekday=weekday_name(d, short=True), month=month_name(d.month, short=True), day=d.day)
    if fmt == "month":
        return month_year(d)
    if fmt == "plain":
        return plain_date(d)
    if fmt == "mon":
        return month_name(d.month, short=True)
    if fmt == "mon_day":
        # Translators: a short date without the year, such as "Oct 1".
        return pgettext("short date", "{month} {day}").format(month=month_name(d.month, short=True), day=d.day)
    if fmt == "mon_day_year":
        # Translators: a short date, such as "Oct 1, 2026".
        return pgettext("short date", "{month} {day}, {year}").format(month=month_name(d.month, short=True), day=d.day, year=d.year)
    if fmt == "day":
        return str(d.day)
    if fmt == "weekday":
        return weekday_name(d)
    if fmt == "weekday_month_day":
        # A day this year, such as "Thursday, October 1": the list's format with the full names.
        return _("{weekday}, {month} {day}").format(weekday=weekday_name(d), month=month_name(d.month), day=d.day)
    # Translators: a full date, such as "Thursday, October 1, 2026".
    return _("{weekday}, {month} {day}, {year}").format(weekday=weekday_name(d), month=month_name(d.month), day=d.day, year=d.year)


def format_time(value: str | None) -> str:
    if not value:
        return ""
    h, m = (int(x) for x in value.split(":"))
    time = f"{(h % 12) or 12}:{m:02d}"
    # Translators: a time of day, such as "7:00 PM".
    return _("{time} AM").format(time=time) if h < 12 else _("{time} PM").format(time=time)


def format_bytes(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def format_length(seconds: float) -> str:
    """How long a recording runs: "3 h 19 min", or "45 min"."""
    minutes = round(seconds / 60)
    if minutes < 60:
        # Translators: a recording's length, such as "45 min".
        return _("{m} min").format(m=minutes)
    # Translators: a recording's length, such as "3 h 19 min".
    return _("{h} h {m} min").format(h=minutes // 60, m=minutes % 60)


def format_duration(days: float | None) -> str:
    if days is None:
        return _("Not enough data")
    hours = days * 24
    if hours < 1:
        return _("Under 1 hour")
    if hours < 36:
        n = round(hours)
        return ngettext("{n} hour", "{n} hours", n).format(n=n)
    # Always 1.5 days or more here.
    return _("{days} days").format(days=f"{days:.1f}" if days < 10 else f"{days:.0f}")


def format_duration_cell(days: float | None) -> str:
    """Duration for a table cell: a dash when there are too few requests."""
    return "–" if days is None else format_duration(days)


def models_shown(configured: str | None, records: list[dict]) -> list[str]:
    """The models whose work the site shows, for the About page: the configured one first (it makes
    every new one), then any other that made a record still shown, since a record is made again when
    its prompt changes, not when the model does (summarize.cached())."""
    out = [configured] if configured else []
    for record in records:
        if record.get("model") and record["model"] not in out:
            out.append(record["model"])
    return out


def model_name(model_id: str) -> str:
    """'claude-sonnet-5' -> 'Claude Sonnet 5'; 'claude-haiku-4-5-20251001' -> 'Claude Haiku 4.5'."""
    parts = [p for p in model_id.split("-") if not re.fullmatch(r"\d{8}", p)]
    words = [p.capitalize() for p in parts if not p.isdigit()]
    version = ".".join(p for p in parts if p.isdigit())
    return " ".join(words + ([version] if version else []))


def school_year(year: int) -> str:
    """DESE labels a school year by the year it ends: 2026 -> '2025–26'."""
    return f"{year - 1}–{str(year)[2:]}"


def format_number(n: float | int | None) -> str:
    return "–" if n is None else f"{n:,}"


def format_money(n: float | int | None, style: str = "long") -> str:
    """140559783 -> '$140.6 million' (long) or '$140.6M' (short). Short rounds
    thousands too ('$139K'); long gives amounts under a million in full."""
    if n is None:
        return "–"
    if n < 0:
        return "−" + format_money(-n, style)
    if abs(n) >= 1_000_000:
        amount = f"{n / 1_000_000:,.1f}"
        return f"${amount}M" if style == "short" else _("${amount} million").format(amount=amount)
    if style == "short" and abs(n) >= 10_000:
        return f"${n / 1000:,.0f}K"
    return f"${n:,.0f}"


def format_month_long(value: str) -> str:
    """'2028-01' -> 'January 2028'."""
    return month_year(date.fromisoformat(value + "-01"))


def format_month(value: str) -> str:
    """'2028-01' -> 'Jan 2028'."""
    return month_year(date.fromisoformat(value + "-01"), short=True)


SAFE_HREF = re.compile(r"(https?://|mailto:)", re.I)


def render_markdown(text: str, links: bool = True) -> Markup:
    """Render model-written Markdown safely: escape any HTML first, keep only
    web and mail links (no javascript: and the like), marked as links the site
    doesn't vouch for (rel="nofollow ugc": a document's text can be anyone's),
    drop images (they would load from other sites), and demote headings below
    the page's own h2. links=False: a web or mail link is shown as its words and
    its address, as text, not a link: a document's full text (a transcription the
    model made of a scan, or a PDF's own text) can link any words anywhere, and
    the site shouldn't make a link of what anyone wrote in it."""
    html = markdown.markdown(escape(text), extensions=["sane_lists"])

    def link(m: re.Match) -> str:
        href, words = m.group(1), m.group(2)
        if not SAFE_HREF.match(href):
            return words
        if links:
            return f'<a href="{href}" rel="nofollow ugc">{words}</a>'
        return words if words == href else f"{words} ({href})"

    html = re.sub(r'<a href="([^"]*)"[^>]*>(.*?)</a>', link, html, flags=re.S)
    html = re.sub(r'<img [^>]*?alt="([^"]*)"[^>]*>|<img [^>]*>', lambda m: m.group(1) or "", html)
    for level in (3, 2, 1):
        html = html.replace(f"<h{level}>", f"<h{level + 2}>").replace(f"</h{level}>", f"</h{level + 2}>")
    return Markup(html)


def full_text_markdown(text: str) -> Markup:
    """A document's full text, as its page shows it (the markdown filter): its links as text (render_markdown()), in
    English."""
    return in_english_block(render_markdown(text, links=False))


def capitalize_first(text) -> Markup:
    """The text with its first letter capitalized, escaped unless it's already safe HTML (a macro's)."""
    return escape(text[:1].upper() + text[1:])


def in_english(value):
    """Text written in English (an AI summary not translated yet), marked as English on another
    language's page so screen readers pronounce it as English."""
    if i18n.language() == "en" or value in (None, ""):
        return value
    return Markup('<span lang="en">{}</span>').format(value)


def in_english_block(html: Markup) -> Markup:
    """A block of English (a document's full text), marked as English on another language's page."""
    return html if i18n.language() == "en" else Markup('<div lang="en">{}</div>').format(html)


def format_timestamp(value: str) -> str:
    return plain_date(datetime.fromisoformat(value).date())


# ---- Data ------------------------------------------------------------------

# Sorting recorded decisions for residents. Fixed rules, checked against the
# real minutes: a committee's recommendation is not a final decision, and
# procedural steps (approving minutes, continuing or closing a hearing,
# referring an item) are folded away.
RECOMMENDED = re.compile(r"\brecommend(?:s|ed|ing)?\b(?!\s+by\b)", re.I)
AS_RECOMMENDED = re.compile(r"\bas recommended\b", re.I)
PROCEDURAL = [re.compile(p, re.I) for p in (
    r"\b(?:approv|accept)\w*\b[^.;]*\bminutes\b",
    r"^\s*(?:the \w+(?: \w+){0,5} )?(?:voted (?:\d+[-–]\d+ |unanimously )?to )?(?:continu|table|postpon|defer)\w*\b",
    r"\bwithdr[ae]w\w*\b",
    r"\bno (?:committee )?recommendation\b",
    r"^\s*it was determined that a\b[^.;]*\bmeeting\b",
    r"\b(?:enter|go|went|convene)\w*\b[^.;]*\bexecutive session\b",
    r"\bclosed the public hearing\b",
    r"^\s*(?:the \w+(?: \w+){0,5} )?(?:voted (?:\d+[-–]\d+ )?to )?refer(?:red)?\b",
    r"\badjourn",
)]
PUBLIC_HEARING = hearings.PUBLIC_HEARING
MONEY = re.compile(r"\$(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s(?:million|billion|thousand))?")


# A committee's recommendation, without the wording its heading already says:
# "Voted 3 in favor, 0 opposed to recommend that the City Council approve X"
# becomes "Approve X. (3–0)", and the same for the town's own governing body
# ("... that the Board of Aldermen approve X"). Only standard wording is trimmed;
# anything else, including a vote not to recommend, is shown exactly as written.
VOTE = r"(?:(\d{1,2}) in favor, (\d{1,2}) opposed|\b(\d{1,2})[-–](\d{1,2})\b(?![\d/]))"


@functools.cache
def rec_lead(body: str = "City Council") -> re.Pattern:
    """The standard opening of a recommendation to the governing body named body ([meetings] governing_body)."""
    bodies = "|".join(re.escape(b) for b in dict.fromkeys(["city council", body.lower()]))
    return re.compile(
        r"^(?:the [\w&'.,\s]{3,60}? committee )?(?:voted (?:by roll call )?(?:" + VOTE + r"|unanimously)?,? ?to recommend"
        r"|recommend(?:ed|s)?)(?:,? (?:" + VOTE + r"),?)?(?: that)?(?: (?:to )?the (?:" + bodies + r"))?(?: to)?(?: the city)? ",
        re.I)


REC_TAIL = re.compile(r",?\s*(?:—\s*)?(?:voted )?(?:" + VOTE + r")(?:[^.;]{0,40})?\.?$", re.I)
REC_NEGATIVE = re.compile(r"\bnot to recommend|\bno (?:committee )?recommendation|\brecommend(?:ed|s)? against\b", re.I)
PLAIN_VERBS = {"approving": "approve", "accepting": "accept", "appointing": "appoint", "amending": "amend",
               "confirming": "confirm", "allowing": "allow", "adopting": "adopt", "granting": "grant",
               "authorizing": "authorize", "permitting": "permit", "denying": "deny", "transferring": "transfer"}


def _vote(match: re.Match) -> str | None:
    counts = [g for g in match.groups() if g is not None][:2]
    return f"{counts[0]}–{counts[1]}" if len(counts) == 2 else None


def names_town(name: str, town: str) -> bool:
    """Whether a board's name says the town's, as a whole word ("Gloucester Retirement Board"), so a page's
    title doesn't name the town twice. "Londonderry" doesn't name Derry."""
    return re.search(rf"(?<!\w){re.escape(town)}(?!\w)", str(name), re.I) is not None


def tidy_recommendation(text: str, body: str = "City Council") -> str:
    """The recommended action first, with the vote at the end, when the wording is standard. body is the
    town's governing body, in English, that the recommendation goes to."""
    lead = rec_lead(body).match(text)
    if not lead or REC_NEGATIVE.search(text):
        return text
    vote, rest = _vote(lead), text[lead.end():]
    tail = REC_TAIL.search(rest)
    if tail:
        vote, rest = vote or _vote(tail), rest[:tail.start()]
    rest = rest.strip().rstrip(".,;")
    if not rest:
        return text
    first, _, after = rest.partition(" ")
    first = PLAIN_VERBS.get(first.lower(), first)
    return f"{first[:1].upper()}{first[1:]}{' ' + after if after else ''}." + (f" ({vote})" if vote else "")


class Decision(str):
    """A decision's text as shown, with the page of the minutes its quote was found on and the quote
    (factcheck.shown()'s "decision_pages"), or None for each; its outcome (factcheck.OUTCOMES, or None
    where it isn't known); and its vote count where the text ends with one ("7–0"), with the text
    before it ("body"), for the pages to say the outcome and the count beside the decision."""

    def __new__(cls, text: str, page: int | None = None, quote: str | None = None, outcome: str | None = None,
                title: str | None = None, main: bool | None = None, topic: str | None = None,
                corrected: str | None = None, moment: dict | None = None):
        decision = super().__new__(cls, text)
        # A recording's decision's moment in it (pipeline/moments.py moment()), or None.
        decision.moment = moment
        # Where the correction that changed or added it is said (its meeting page's #corrections), or None.
        decision.corrected = corrected
        decision.page, decision.quote, decision.outcome = page, quote, outcome
        decision.body, decision.tally = split_tally(text)
        # Its short title, whether it's one residents look for (None: not known), and its topic, where the summary
        # gives them (summarize.DECISION_LABELS).
        decision.title, decision.main, decision.topic = title, main, topic
        return decision


# A vote count at the end of a decision: "…, 7-0." or "… (3–0)". Two counts of at most two digits that
# add up to no more than a board's seats, so a paper number ("26-142") or a date isn't taken for one.
TALLY_END = re.compile(r"(?:,\s*|\s+)\(?(\d{1,2})[-–](\d{1,2})\)?\.?$")
MAX_SEATS = 30


def split_tally(text: str) -> tuple[str, str | None]:
    """A decision's text without the vote count it ends with, and the count ("7–0"); or the text and None."""
    match = TALLY_END.search(text)
    if not match or int(match.group(1)) + int(match.group(2)) > MAX_SEATS:
        return text, None
    body = text[:match.start()].rstrip(" ,;")
    if not body:
        return text, None
    return (body if body[-1] in ".!?" else body + "."), f"{match.group(1)}–{match.group(2)}"


# The verb a decision in English starts with, for each outcome: said once, beside it, it's left off the text
# ("Approved | The Comcast grant of location …").
OUTCOME_VERBS = {"approved": "Approved", "denied": "Denied", "tabled": "Tabled", "continued": "Continued",
                 "referred": "Referred", "recommended": "Recommended", "withdrawn": "Withdrew"}


def without_outcome_verb(text: str, outcome: str | None, english: bool = False) -> str:
    """A decision in English without the verb its outcome, said beside it, already says; any other text as it is.
    english: the text is in English on another language's page."""
    verb = OUTCOME_VERBS.get(outcome or "")
    if not verb or not (english or i18n.language() == "en") or not text.startswith(verb + " "):
        return text
    rest = text[len(verb) + 1:]
    return rest[:1].upper() + rest[1:]


# A decision's outcome read from its first words, for one summarized before summaries gave each decision's
# outcome (decision_evidence): the English decision, which leads with its verb ("Approved …", "Tabled …").
OUTCOME_LEADS = [(re.compile(p, re.I), outcome) for p, outcome in (
    (r"^(?:voted (?:\d+[-–]\d+ |unanimously )?to )?(?:approv|adopt|passed|accept|grant|authoriz|award|appoint"
     r"|reappoint|confirm|elect|ratif|ordain|enact)", "approved"),
    (r"^(?:voted (?:\d+[-–]\d+ )?)?(?:not to approve|denied|rejected|failed|defeated)", "denied"),
    (r"^(?:voted (?:\d+[-–]\d+ )?to )?(?:tabled|table|postponed)", "tabled"),
    (r"^(?:voted (?:\d+[-–]\d+ )?to )?continu", "continued"),
    (r"^(?:voted (?:\d+[-–]\d+ )?to )?refer", "referred"),
    (r"^withdr[ae]w", "withdrawn"),
)]


def outcome_from_text(english: str) -> str | None:
    """A decision's outcome from its English text's first words, or None where they don't say one plainly."""
    if decision_kind(english) == "recommended":
        return "recommended"
    return next((outcome for pattern, outcome in OUTCOME_LEADS if pattern.search(english.strip())), None)


# A title's numbers and names, which must be in its decision for the title to be shown: a number ("448",
# "$200,000") or a word with a capital after the title's first.
TITLE_FACTS = re.compile(r"\$?\d[\d,.]*|(?<=\s)[A-Z][\w'’-]*")


def title_supported(title: str, decision: str) -> bool:
    """Whether every number and name in a decision's title is in the decision itself, which the fact check
    has checked against the document."""
    said = decision.lower().replace(",", "")
    for fact in TITLE_FACTS.findall(title.strip()):
        fact = re.sub(r"['’]s$", "", fact).rstrip(".,").lower().replace(",", "")
        if fact and fact not in said:
            return False
    return True


def decision_labels(shown: dict, raw: dict | None, n: int, english: bool) -> list[tuple]:
    """Each decision's (title, main, topic), where the summary gives them (summarize.DECISION_LISTS), as
    factcheck.shown() keeps them beside the decisions shown; a title in English, or in a translation's own words."""
    source = shown if "decision_main" in shown or not raw or raw.get("fact_check") else raw
    lists = []
    for field in ("decision_titles", "decision_main", "decision_topics"):
        values = source.get(field)
        if field == "decision_titles" and not english:
            # A translation's own titles (in_language()), as the fact check leaves them.
            values = shown.get(field) if shown.get("translated") else None
        lists.append(values if isinstance(values, list) and len(values) == n else [None] * n)
    return list(zip(*lists, strict=True))


# What was discussed, as a recording's summary gives each matter: its short name, a colon, then what was said
# ("Law Department funding: Members debated ...").
DISCUSSION_LABEL = re.compile(r"^([^:.;]{2,60}?):\s+(\S.*)$", re.S)


def discussion_parts(text: str) -> tuple[str | None, str]:
    """A matter discussed: its short name, where it starts with one of at most six words, and what was said."""
    m = DISCUSSION_LABEL.match(text or "")
    if not m or len(m.group(1).split()) > 6:
        return None, text
    return m.group(1).strip(), m.group(2)


# Outcomes that put a matter off rather than settle it: a reader looks first for what was decided.
PUT_OFF = ("referred", "tabled", "continued")
# Words a decision's detail can share with its title without saying more (adds_to()).
FILLER = frozenset("a an and the of to for in on at by with from its it this that as or be is was were "
                   "approved approve denied tabled referred continued request requested".split())


def final_and_put_off(items: list) -> tuple[list, list]:
    """A meeting's main decisions in two: those that settled a matter, then those that put it off (PUT_OFF),
    each in the order taken; all of them, and none, where they're all one or the other."""
    put_off = [d for d in items if getattr(d, "outcome", None) in PUT_OFF]
    if not put_off or len(put_off) == len(items):
        return list(items), []
    return [d for d in items if getattr(d, "outcome", None) not in PUT_OFF], put_off


def adds_to(title: str, detail: str, enough: int = 3) -> bool:
    """Whether a decision's text says more than its title: at least `enough` words the title doesn't have,
    besides FILLER, so a detail that only says the title again isn't shown under it."""
    words = lambda text: {w for w in re.findall(r"[\w$'’.,-]+", text.lower().replace("’", "'"))
                          if w.strip(".,") and w.strip(".,") not in FILLER}
    said = {w.strip(".,") for w in words(title)}
    return len({w.strip(".,") for w in words(detail)} - said) >= enough


def main_and_routine(items: list) -> tuple[list, list]:
    """A meeting's decisions in two: those residents look for, and the routine ones, where the summary says
    which are which (Decision.main) and there are some of each; otherwise all of them, and none."""
    routine = [d for d in items if getattr(d, "main", None) is False]
    if not routine or len(routine) == len(items):
        return list(items), []
    return [d for d in items if getattr(d, "main", None) is not False], routine


def labeled(m: dict) -> bool:
    """Whether a meeting's summary says which of its decisions are main (Decision.main True or False): one from
    before decisions were marked leaves it None on every one. A summary that marks every one routine says so too."""
    ds = m.get("decisions") or {}
    return any(getattr(d, "main", None) is not None for d in ds.get("decided", []) + ds.get("recommended", []))


def key_decisions(m: dict, kind: str = "decided") -> list:
    """A meeting's decisions of one kind ("decided" or "recommended") that a list of many meetings shows: its main ones
    where its summary says which are main (labeled), and none of its routine ones; otherwise every one, since a
    summary from before decisions were marked main can't tell them apart."""
    items = (m.get("decisions") or {}).get(kind, [])
    return [d for d in items if getattr(d, "main", None) is True] if labeled(m) else list(items)


def place_taken(items: list, decision) -> int:
    """A decision's place, from 1, in the order its meeting voted (items, as its summary lists them). Found by
    identity: two decisions with the same words are still two votes."""
    for n, d in enumerate(items, 1):
        if d is decision:
            return n
    raise ValueError(f"not one of the meeting's decisions: {decision!r}")


def decisions_shown(shown: dict, english: dict | None, raw: dict | None, recording: dict | None = None) -> list[Decision]:
    """A summary's decisions as shown (shown: factcheck.shown()'s), each a Decision with its page and quote;
    its outcome: the summary's own (decision_evidence), as the fact check leaves it, or read from the
    English decision where the summary doesn't give one; and its title, whether it's main, and its topic,
    where the summary gives them. A title with a number or name its decision doesn't have isn't used. A recording's
    decision has its moment in the recording (recording: the meeting's transcript_doc), where its time was kept."""
    texts = shown["decisions"]
    in_english = i18n.language() == "en" or bool(shown.get("english"))
    labels = decision_labels(shown, raw, len(texts), in_english)
    cited = shown.get("decision_pages") or [[None, None]] * len(texts)
    times = shown.get("decision_times") if recording and len(shown.get("decision_times") or []) == len(texts) else None
    at = [moments.moment(recording, t) for t in times] if times else [None] * len(texts)
    outcomes = shown.get("decision_outcomes")
    evidence = (raw or {}).get("decision_evidence") or []
    if outcomes is None and raw and not raw.get("fact_check") and len(evidence) == len(texts):
        outcomes = [(e or {}).get("outcome") for e in evidence]
    in_english = (english or {}).get("decisions") or []
    if len(in_english) != len(texts):
        in_english = [None] * len(texts)
    if not outcomes or len(outcomes) != len(texts):
        # None from the summary is one the fact check questioned, and stays unsaid; read from the text only
        # where the summary gives no outcomes.
        outcomes = [outcome_from_text(en) if en else None for en in in_english]
    # A title the fact check has held to the document (factcheck VERSION 9) is shown as it leaves it; one it hasn't,
    # only with nothing its decision doesn't say.
    checked_titles = ((raw or {}).get("fact_check") or {}).get("version", 0) >= 9
    return [Decision(text, page, quote, outcome if outcome in factcheck.OUTCOMES else None,
                     title if title and (checked_titles or title_supported(title, text)) else None,
                     main if isinstance(main, bool) else None, topic if topic in summarize.TOPICS else None,
                     moment=moment)
            for text, (page, quote), outcome, (title, main, topic), moment in zip(texts, cited, outcomes, labels, at, strict=False)]


# Hosts whose links open a viewer, not the PDF itself, so a link to a page (#page=3) does nothing there.
VIEWERS = {"drive.google.com", "docs.google.com"}
# How many of a quote's words a link to its page gives the PDF viewer to find (pdf.js's search).
QUOTE_WORDS = 8


def minutes_pdf(doc: dict, document_url) -> str:
    """The minutes' PDF, to link at a page: the one the city published, or the saved copy where the city's
    link opens a viewer (Google Drive, Google Docs) or a Word document (converted to PDF when saved)."""
    if doc.get("converted_from") or urlparse(doc["source_url"]).hostname in VIEWERS:
        return document_url("minutes", doc["file"])
    return doc["source_url"]


def page_link(doc: dict, decision: Decision, document_url, site_url: str = "") -> str:
    """A link to the page of the minutes a decision was found on (#page=3), with the first words of its quote
    for the viewer to find there ("search", with "phrase", which Firefox's viewer reads; others open the page).
    site_url, for a saved copy on the site itself, where the link is read elsewhere (the digest's email)."""
    url = minutes_pdf(doc, document_url)
    if url.startswith("/"):
        url = site_url + url
    words = re.split(r"\.\.\.|…", decision.quote or "")[0].split()[:QUOTE_WORDS]
    find = f"&search={quote(' '.join(words), safe='')}&phrase=true" if words else ""
    return f"{url}#page={decision.page}{find}"


def roll_call_link(doc: dict, vote: dict, document_url) -> str:
    """A link to the minutes a roll call was read from, at its page where it's known (#page=3). Only the page: the
    same words ("Yea: 11 - ...") are in many of its votes, so a search for them could find another."""
    url = minutes_pdf(doc, document_url)
    return f"{url}#page={vote['page']}" if vote.get("page") else url


def roll_call_coverage(meetings: list[dict]) -> None:
    """Each meeting showing roll calls gets "roll_call_coverage": which of its board's minutes on the site they're read
    from (their count, first and last dates) and which aren't (the minutes of a meeting not yet summarized, or read
    by older rules or against other members), for its page to say, so a reader doesn't take them as every vote."""
    boards = defaultdict(list)
    for m in meetings:
        if m["minutes_doc"] and m.get("roll_calls_read") is not None:
            boards[m["body_slug"]].append(m)
    for ms in boards.values():
        read = [m["date"] for m in ms if m["roll_calls_read"]]
        if not read:
            continue
        unread = [m["date"] for m in ms if not m["roll_calls_read"]]
        coverage = {"count": len(read), "first": min(read), "last": max(read),
                    "unread": len(unread), "unread_first": min(unread, default=None), "unread_last": max(unread, default=None)}
        for m in ms:
            if m["roll_calls_read"]:
                m["roll_call_coverage"] = coverage


# A note a page's template marks to be said at the end of the page, not where it's written (data-about): when its
# figures were checked, where they're from. What a reader needs to read a chart or table stays beside it. They go
# under "About this page" (site/templates/about_page.html), where it marks their place.
ABOUT_PLACE = "<!--about-page-->"
ABOUT_NOTE = re.compile(r"<p\b[^>]*\bdata-about\b[^>]*>.*?</p>\s*", re.S)


def gather_notes(html: str) -> str:
    """The page with its notes marked data-about moved, in order, to the end of its content, under "About this
    page", where its template marks their place (ABOUT_PLACE). A page without that place keeps them where they are."""
    notes = ABOUT_NOTE.findall(html)
    if not notes or ABOUT_PLACE not in html:
        return html.replace(ABOUT_PLACE + "\n", "").replace(ABOUT_PLACE, "")
    html = ABOUT_NOTE.sub("", html)
    return html.replace(ABOUT_PLACE, "".join(n.replace(" data-about", "") for n in notes), 1)


def decision_text(text: str) -> Markup:
    """A decision for reading: "TTE" (term to expire) spelled out, dollar amounts in bold."""
    return emphasize_money(re.sub(r"\bTTE\b", "term ends", text))


def decision_kind(text: str) -> str:
    """ "recommended", "procedural", or "decided"."""
    if RECOMMENDED.search(text) and not AS_RECOMMENDED.search(text):
        return "recommended"
    if any(p.search(text) for p in PROCEDURAL):
        return "procedural"
    return "decided"


def emphasize_money(text: str) -> Markup:
    """Dollar amounts in bold, so money stands out when scanning."""
    return Markup(MONEY.sub(lambda m: f"<strong>{m.group(0)}</strong>", str(escape(text))))


def glossary_for(meeting: dict, entries: list[dict], matched: dict | None = None) -> list[dict]:
    """Glossary entries whose term appears in a meeting's summaries or document text, in English
    (pipeline/glossary.py found()). An entry with "bodies" applies only to those boards, for terms
    that mean different things elsewhere.

    matched, if given, keeps which entries were found in each text (Shared.glossary_matches), for the
    town's other languages: their glossaries are the same entries in the same order (glossary.shown()), found
    by the same English."""
    texts = []
    for doc in (meeting.get("preview"), meeting.get("minutes_summary"), meeting.get("recording_summary")):
        if doc:
            texts += [doc.get("summary") or "", doc_text(doc), *doc.get("items", []), *doc.get("decisions", []),
                      *doc.get("discussion", [])]
    text = "\n".join(texts)
    key = (meeting["body"], hashlib.sha256(text.encode()).hexdigest(), tuple(glossary.english(e) for e in entries))
    found = matched.get(key) if matched is not None else None
    if found is None:
        found = [i for i, e in enumerate(entries)
                 if not (e.get("bodies") and meeting["body"] not in e["bodies"]) and glossary.found(e, text)]
        if matched is not None:
            matched[key] = found
    return [entries[i] for i in found]


# Where each source lists a meeting, for sentences like "Not listed on the city calendar".
LISTINGS = {"civicclerk": N_("city's meeting portal"), "legistar": N_("city's meeting portal"),
            "primegov": N_("city's meeting portal"), "agendacenter": N_("city's Agenda Center"),
            # A meeting known from its documents in the Archive Center (fetch_minutes.new_meeting_from_archive).
            "archive": N_("city's Archive Center"), **meeting_sources.LISTINGS}
CALENDAR = N_("city calendar")


def listings_for(config: dict) -> dict[str, str]:
    """Where each source lists a meeting, for the town: LISTINGS, with a city's own [page_meetings] or
    [drive_meetings] (school = false) named as the city's (meeting_sources.listings)."""
    return {**LISTINGS, **meeting_sources.listings(config)}


# Start times a listing can give that are most likely typos (3:30 AM for 3:30 PM).
LIKELY_TIMES = ("06:00", "23:00")


def check_listing(m: dict) -> None:
    """What a city calendar's listing says that isn't what it seems, set aside to be said openly:
    a start time in the middle of the night (m["listed_time"], shown as a note instead), and a
    link that isn't the meeting's own agenda (a board's page of documents, a file for the whole
    year) but was given as one (m["board_documents_url"])."""
    m["listed_time"] = None
    if m["start_time"] and not LIKELY_TIMES[0] <= m["start_time"] <= LIKELY_TIMES[1]:
        m["listed_time"], m["start_time"], m["end_time"] = m["start_time"], None, None
    m["board_documents_url"] = None
    if m["id"].startswith("dnn-") and m.get("documents_url") and not dnn.names_day(m["documents_url"], m["date"]):
        m["board_documents_url"], m["documents_url"] = m["documents_url"], None


# How a meeting is held online, where a listing or agenda gives it as the meeting's place: "Remote via
# Zoom", "Virtual Teams Meeting", "Zoom Meeting ID: 885 4930 5733 Passcode: 653109", or a link.
ONLINE = re.compile(r"https?://\S+|\bmeet\.google\.com\S*|\b(?:zoom|(?:microsoft\s+)?teams|google\s+meet|webex|youtube"
                    r"|webinar|remote(?:ly)?|virtual(?:ly)?|online)\b", re.I)
# The rest of such a place that names none: "Held via", "Remote Only", "Hybrid meeting: in person (no
# address listed)", and the town and state a calendar adds to it ("Zoom, Waltham, MA 02452").
NO_PLACE_WORDS = frozenset("""a also an and access address at available be business by call conference emergency
    for held hybrid id in is listed live meeting meetings no not on only or participation passcode person phone
    pin tbd the to tonight via video web will ct ma me nh ri vt""".split())
IN_PERSON = re.compile(r"\bin[- ]person\b|\bhybrid\b", re.I)


def names_place(text: str, town: str = "") -> bool:
    """Whether a meeting's given place names somewhere to go: "Room 24 (Ground Level of City Hall) and
    Zoom" does; "Remote via Zoom", "Zoom, Waltham, MA 02452" and "in person (no address listed)" don't."""
    rest = re.findall(r"[a-z]+", ONLINE.sub(" ", text).lower())
    return any(w not in NO_PLACE_WORDS and w not in town.lower().split() for w in rest)


def place_kind(m: dict, town: str = "") -> None:
    """Whether a meeting's place is one to attend in person (m["in_person"]), or says only that it's
    held online (m["online_only"]): a listing or agenda can give "Remote via Zoom" as its place."""
    place = m["location_name"] or m["address"] or m["location"]
    m["in_person"] = bool(place) and names_place(place, town)
    m["online_only"] = bool(place) and not m["in_person"] and bool(ONLINE.search(place)) and not IN_PERSON.search(place)


def has_public_hearing(preview: dict | None) -> bool:
    """Whether an agenda (its English summary, as the fact check leaves it) has a public hearing held at the meeting, for
    the line under an upcoming meeting's date (site/templates/speak_line.html), the digest, and which meetings lead. Where its items say what happens to them
    (factcheck.shown()'s "item_actions"), a hearing is an item given "hearing", or an item that names a public hearing and
    isn't put off to a later meeting (given "continued", or saying it's moved): a hearing the agenda continues to another
    meeting ("Cont. to 12/8/2026") isn't held at this one, and the summary's and the agenda's own words, which name it
    all the same, aren't read. They are where the items don't say (an older summary, or no action stated), and where the
    check held items back, whose actions aren't known, unless an item shown is put off."""
    if not preview:
        return False
    items, actions = preview.get("items") or [], preview.get("item_actions") or []
    named = bool(PUBLIC_HEARING.search(" ".join([preview.get("summary") or "", doc_text(preview), *items])))
    if not hearings.actions_known(preview):
        return named
    if hearings.held_items(preview):
        return True
    return bool(preview.get("not_shown")) and not any(hearings.put_off(i, a) for i, a in zip(items, actions, strict=True)) and named


def agenda_groups(preview: dict | None) -> list[tuple[str, list[str]]] | None:
    """An agenda's items as the meeting page groups them, by what the agenda says happens to each at the meeting
    (factcheck.shown()'s "item_actions", in summarize.ITEM_ACTIONS's order, the items unstated last), each group
    in the agenda's order. None, for a list of all the items, where fewer than half say what happens to them or
    they'd all be in one group: a heading over every item tells a reader nothing."""
    items, actions = (preview or {}).get("items") or [], (preview or {}).get("item_actions") or []
    if not items or len(actions) != len(items):
        return None
    actions = [a if a in summarize.ITEM_ACTIONS else "unstated" for a in actions]
    groups = [(group, [item for item, a in zip(items, actions, strict=True) if a == group]) for group in summarize.ITEM_ACTIONS]
    groups = [(group, entries) for group, entries in groups if entries]
    if 2 * sum(a != "unstated" for a in actions) < len(items) or len(groups) < 2:
        return None
    return groups


def from_agenda(m: dict) -> None:
    """Fill in a meeting's time and place from its agenda summary when its listing has neither,
    as an Agenda Center's doesn't. m["from_agenda"] says so, for the page to say where they're from."""
    preview = m.get("preview") or {}
    m["from_agenda"] = False
    if not m["start_time"] and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", preview.get("start_time") or ""):
        m["start_time"] = preview["start_time"]
        m["from_agenda"] = True
    if not (m["location_name"] or m["address"] or m["location"]) and (preview.get("location") or "").strip():
        m["location"] = preview["location"].strip()
        m["from_agenda"] = True


def agenda_start(m: dict) -> str | None:
    """The start time the meeting's agenda gives on its first page (pipeline/agenda_time.py), where it differs from
    the one its listing gives, for the page, the feed, the calendar and the export to give beside it; the listing's is
    kept. None where they agree, the agenda gives no clear time, its time is most likely a typo (3:00 AM, as
    check_listing() takes a listing's), or the meeting's time isn't the listing's (from_agenda()). Read from the
    agenda's saved text, which the summary already keeps: no model is asked. Where the summary has the start time
    its model read from the same agenda (from_agenda()'s), the two must agree."""
    if not m["start_time"] or m["from_agenda"] or not m["preview"]:
        return None
    found = agenda_time.differs(doc_text(m["preview"]), m["date"], m["start_time"])
    read = m["preview"].get("start_time") or ""
    if read and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", read) and read != found:
        return None
    return found if found and LIKELY_TIMES[0] <= found <= LIKELY_TIMES[1] else None


def in_language(data_dir: Path, record: dict | None, kind: str, doc: dict | None, terms: list[dict] = (),
                translation_how: str | None = None) -> dict | None:
    """A summary as the language being built shows it: its translation, when one passed the
    checks (pipeline/translate.py; terms: the town's glossary, whose terms it must write as given),
    or the English, marked "english" for the page to say so: True while it waits to be translated,
    "failed" for a translation that didn't pass the checks, or whose tries were spent (translation_how: how
    the town's translations are asked for, translate.asked_how())."""
    lang = i18n.language()
    if not record or lang == "en":
        return record
    translated = translate.shown(data_dir, lang, doc["sha256"], record, kind, terms)
    if translated:
        shown = {**record, **{f: translated[f] for f in translate.FIELDS[kind]}, "translated": True,
                 "translated_at": translated.get("generated_at")}
        # The decisions' titles, and the short headline (pipeline/row_line.py), in this language, or none: the English
        # ones aren't shown with a translation.
        for field in ("decision_titles", "short_headline"):
            shown.pop(field, None)
            if translated.get(field):
                shown[field] = translated[field]
        # A translation made before its English had a short headline (one still shown until its new one passes) has
        # none: its row's line is then made from its own headline (pipeline/row_line.py), not shown whole.
        if "short_headline" in record and "short_headline" not in shown:
            shown["short_headline"] = ""
        return shown
    failed = translate.failed(data_dir, lang, doc["sha256"], record, kind, terms, translation_how)
    return {**record, "english": "failed" if failed else True}


def english_attr(record: dict | None) -> Markup:
    """' lang="en"' for an element holding a summary shown in English on another language's page."""
    return Markup(' lang="en"') if record and record.get("english") else Markup("")


def apply_corrections(meetings: list[dict], corrections: list[dict]) -> list[str]:
    """Publick's corrections to the city's own listings ([[meetings.corrections]]), each
    shown on its meeting's page with the reason and the evidence: a meeting that most likely
    won't take place (doubtful), or the right start time (start_time). A meeting stays where
    it is, marked. A correction is checked against the listing as it was on its `checked`
    date: once the city changes the listing, or no longer lists the meeting, it isn't shown,
    and the problems found are returned for the build to report."""
    problems = []
    for c in corrections:
        if summary_correction(c):
            continue
        found = matching_meetings(meetings, c)
        what = f"{c.get('board', c.get('meeting'))} {c.get('date', '')}".strip()
        if len(found) != 1:
            problems.append(f"Correction for {what}: {len(found)} meetings match it, so it isn't shown.")
            continue
        m = found[0]
        changed = [h for h in m["history"] if h["at"][:10] > str(c["checked"])]
        if changed:
            problems.append(f"Correction for {what}: the city changed the listing ({changed[-1]['field']}) after it "
                            f"was checked on {c['checked']}, so it isn't shown. Check it again.")
            continue
        if not m["listed"]:
            continue
        m["correction"] = {"note": c["note"], "evidence": c.get("evidence"), "checked": str(c["checked"]),
                           "doubtful": bool(c.get("doubtful")), "start_time": c.get("start_time")}
        if c.get("start_time"):
            m["listed_time"] = m["listed_time"] or m["start_time"]
            m["start_time"] = c["start_time"]
            # The time is Publick's correction, said with its evidence, not the listing's.
            m["agenda_start_time"] = None
    return problems


def matching_meetings(meetings: list[dict], entry: dict) -> list[dict]:
    """The meetings a correction or a withheld summary names: by its record's `meeting` id (or one of its
    listings'), or by `board` and `date`."""
    return [m for m in meetings
            if entry.get("meeting") in [m["id"], *(x["id"] for x in m.get("listings", []))]
            or (m["date"] == str(entry.get("date")) and words(m["body"]) == words(entry.get("board", "")))]


# What a correction of a meeting's summary does ([[meetings.corrections]]), one each: `replaces` words in its
# summaries `with` others, takes a decision off its decisions (`remove_decision`, words of that decision), or adds one
# (`add_decision`). A correction of the city's listing gives `doubtful` or `start_time` instead.
SUMMARY_FIXES = ("replaces", "remove_decision", "add_decision")
LISTING_FIXES = ("doubtful", "start_time")
# A summary's text, and its lists of entries, where the words a correction replaces are looked for.
SUMMARY_TEXTS = ("headline", "short_headline", "summary")
SUMMARY_LISTS = ("decisions", "items", "discussion", "decision_titles")
# Lists kept beside a summary's decisions, one entry each, which follow them when one is taken off or added.
BESIDE_DECISIONS = ("decision_titles", "decision_main", "decision_topics", "decision_pages", "decision_outcomes",
                    "decision_times")


def summary_correction(c: dict) -> bool:
    """Whether a [[meetings.corrections]] entry corrects a meeting's summary rather than the city's listing."""
    return any(key in c for key in SUMMARY_FIXES)


def summary_corrections(meetings: list[dict], corrections: list[dict]) -> tuple[dict[str, list[dict]], list[str]]:
    """The corrections of meetings' summaries, by the id of the meeting each names, and the problems found: one that
    names no meeting, or more than one, isn't shown. An entry that doesn't say what it corrects, or says more than
    one thing, stops the build, so a pull request with a typo fails rather than showing half a correction."""
    by_meeting, problems = defaultdict(list), []
    for c in corrections:
        if not summary_correction(c):
            continue
        what = f"{c.get('board', c.get('meeting'))} {c.get('date', '')}".strip()
        fixes = [key for key in SUMMARY_FIXES + LISTING_FIXES if key in c]
        if len(fixes) != 1:
            raise SystemExit(f"[[meetings.corrections]] {what}: give one of replaces, remove_decision, or add_decision "
                             f"(one correction an entry), not {' and '.join(fixes)}.")
        fix = fixes[0]
        if not c.get(fix) or not isinstance(c[fix], str) or (fix == "replaces" and not (c.get("with") and isinstance(c["with"], str))):
            raise SystemExit(f"[[meetings.corrections]] {what}: {fix} needs words" + (", and `with` the words that "
                             "replace them." if fix == "replaces" else "."))
        if not c.get("note") or not c.get("checked"):
            raise SystemExit(f"[[meetings.corrections]] {what}: a correction needs its `note` and the date it was `checked`.")
        found = matching_meetings(meetings, c)
        if len(found) != 1:
            problems.append(f"Correction for {what}: {len(found)} meetings match it, so it isn't shown.")
            continue
        by_meeting[found[0]["id"]].append(c)
    return by_meeting, problems


def decisions_kind(m: dict, minutes_en: dict | None, recording_en: dict | None) -> str | None:
    """Where a meeting's decisions are read from: its minutes, or until they're summarized, its recording."""
    if minutes_en and minutes_en.get("is_minutes", True):
        return "minutes"
    if recording_en and m["status"] != "cancelled":
        return "recording"
    return None


def decision_document(m: dict) -> str:
    """The sha256 of the document a meeting's decisions were read from: its minutes (the export's minutes sha256), or
    its recording's transcript file (the export's recording transcript_sha256), by which a reader finds its full
    text; "" for a transcript in parts, which has no one document."""
    if m["decisions_from"] == "minutes":
        return m["minutes_doc"].get("sha256") or ""
    doc = m.get("transcript_doc") or {}
    if m["decisions_from"] == "recording":
        return doc.get("transcript_sha256") or ""
    return ""


def squeezed(text: str) -> str:
    return " ".join(str(text).split())


def corrected_decision(d, text: str, corrected: str, title: str | None = None):
    """A decision with its text corrected, marked so its pages link to the correction; its page, quote, outcome,
    and labels as they were, and its title too where it's given."""
    if not isinstance(d, Decision):
        return text
    return Decision(text, d.page, d.quote, d.outcome, d.title if title is None else title, d.main, d.topic,
                    corrected=corrected, moment=d.moment)


def replace_words(record: dict | None, old: str, new: str, corrected: str) -> tuple[dict | None, int]:
    """A summary with every `old` in its text and its lists' entries replaced by `new` (whitespace as one
    space), and how many entries had it. A decision changed is marked corrected, and its title is changed too."""
    if not record:
        return record, 0
    has = lambda t: isinstance(t, str) and old in squeezed(t)  # noqa: E731
    swap = lambda t: squeezed(t).replace(old, new)  # noqa: E731
    out, found = dict(record), 0
    for field in SUMMARY_TEXTS:
        if has(out.get(field)):
            out[field], found = swap(out[field]), found + 1
    for field in SUMMARY_LISTS:
        if not isinstance(out.get(field), list):
            continue
        entries = []
        for entry in out[field]:
            title = entry.title if isinstance(entry, Decision) else None
            if has(entry) or has(title):
                found += 1
                entry = corrected_decision(entry, swap(entry) if has(entry) else str(entry), corrected,
                                           swap(title) if has(title) else None)
            entries.append(entry)
        out[field] = entries
    return out, found


def shown_in_english(shown: dict, english: dict) -> dict:
    """A summary shown in English on another language's page, as in_language() shows one not translated: the English,
    with each decision's page, quote, outcome, labels, and correction as shown, where the decisions line up."""
    out = {**english, "english": True}
    texts, decisions = english.get("decisions") or [], (shown or {}).get("decisions") or []
    titles = english.get("decision_titles")
    titles = titles if isinstance(titles, list) and len(titles) == len(texts) else [None] * len(texts)
    if len(decisions) == len(texts):
        out["decisions"] = [Decision(text, d.page, d.quote, d.outcome, title if isinstance(title, str) else None, d.main,
                                     d.topic, d.corrected, d.moment) if isinstance(d, Decision) else text
                            for text, d, title in zip(texts, decisions, titles, strict=True)]
    return out


def decision_index(record: dict | None, text: str) -> list[int]:
    """The decisions of a summary that have these words."""
    return [i for i, d in enumerate((record or {}).get("decisions") or []) if squeezed(text) in squeezed(d)]


def without_decision(record: dict, i: int) -> dict:
    """A summary without its i-th decision, and without that decision's entry in the lists kept beside them."""
    n = len(record["decisions"])
    out = dict(record)
    for field in ("decisions", *BESIDE_DECISIONS):
        if isinstance(out.get(field), list) and len(out[field]) == n:
            out[field] = out[field][:i] + out[field][i + 1:]
    return out


def with_decision(record: dict | None, text) -> dict:
    """A summary with a decision added after its others, with an empty entry in each list kept beside them."""
    out = dict(record or {})
    n = len(out.get("decisions") or [])
    for field in BESIDE_DECISIONS:
        if isinstance(out.get(field), list) and len(out[field]) == n:
            out[field] = out[field] + [None]
    out["decisions"] = list(out.get("decisions") or []) + [text]
    return out


SUMMARY_KINDS = {"agenda": "preview", "minutes": "minutes_summary", "recording": "recording_summary"}


def summary_docs(m: dict) -> dict:
    """The document each kind of a meeting's summary is made from."""
    return {"agenda": m.get("agenda"), "minutes": m.get("minutes_doc"), "recording": m.get("transcript_doc")}


# The fact check's problems that are the words themselves (factcheck.check(): a number, date, or name the document
# doesn't have, or an amount or address the agenda gives otherwise), which a correction can fix; not what it says of
# an outcome, a quote, a mover, or a committee's vote.
WORD_PROBLEMS = ("number", "date", "name", "agenda")


def correction_holds(c: dict, record: dict | None, doc: dict | None) -> bool:
    """Whether a correction applies to a summary: made by the date it was `checked`, or, for words replaced, made
    again since from a document fetched by then (the one it was checked against: one made again from it with the
    same words has the same error, as a misheard name is in the transcript). A summary of a document fetched since,
    such as minutes that came later, wasn't checked, and a decision taken off or added was checked against the
    decisions as they were."""
    checked = str(c["checked"])
    if ((record or {}).get("generated_at") or "")[:10] <= checked:
        return True
    return "replaces" in c and bool(doc) and bool(doc.get("fetched_at")) and doc["fetched_at"][:10] <= checked


def clearing_corrections(corrections: list[dict], raws: dict, docs: dict) -> list[dict]:
    """The `replaces` corrections that may clear fact-check problems (cleared_by_corrections()): those
    correct_summaries() will apply, holding (correction_holds()) for every summary of the meeting that has their words.
    One that doesn't hold for one of them is taken down whole, so it must not bring back an entry it won't correct.
    raws and docs: each kind's saved summary and its document."""
    def has(c: dict, kind: str) -> bool:
        return bool(replace_words(raws.get(kind), squeezed(c["replaces"]), "", "")[1])

    return [c for c in corrections if "replaces" in c and any(has(c, k) for k in raws)
            and all(correction_holds(c, raws.get(k), docs.get(k)) for k in raws if has(c, k))]


def cleared_by_corrections(record: dict | None, corrections: list[dict], doc: dict | None = None) -> dict | None:
    """A summary's record without the fact check's problems that its corrections' `replaces` fix, so the entry
    they'd keep off the site (factcheck.shown()) is shown, with correct_summaries() correcting it. A problem is
    fixed when it's about the words themselves (WORD_PROBLEMS) and they're no longer in its entry once the
    corrections that apply to the summary (correction_holds(); doc: its document) replace their words: an amount
    one digit off the agenda's, corrected to the agenda's, is shown corrected rather than not at all. Its other
    problems stay, as does the rest of its check."""
    fc = (record or {}).get("fact_check")
    swaps = [(squeezed(c["replaces"]), squeezed(c["with"])) for c in corrections
             if "replaces" in c and correction_holds(c, record, doc)]
    if not fc or not fc.get("problems") or not swaps:
        return record

    def fixed(p: dict) -> bool:
        # A decision's title is shown without its own problems' words, not hidden (shown()'s "untitled").
        keeps_off = p["kind"] != "spelling" if p["field"] == "decision_titles" else factcheck.hides(fc, p)
        value = record.get(p["field"])
        if isinstance(value, list):
            i = (p.get("entry") or 0) - 1
            value = value[i] if 0 <= i < len(value) else None
        what = squeezed(p.get("what") or "")
        if not (keeps_off and p["kind"] in WORD_PROBLEMS and isinstance(value, str) and what):
            return False
        text = squeezed(value)
        if not any(old in text for old, _ in swaps):
            return False
        for old, new in swaps:
            text = text.replace(old, new)
        return what not in text

    kept = [p for p in fc["problems"] if not fixed(p)]
    return record if len(kept) == len(fc["problems"]) else {**record, "fact_check": {**fc, "problems": kept}}


def correct_summaries(m: dict, corrections: list[dict], raw: dict, english: dict) -> list[str]:
    """Apply a meeting's corrections of its summaries ([[meetings.corrections]]) to them as shown (m["preview"],
    m["minutes_summary"], m["recording_summary"]) and in English (english, by the same keys), each listed in
    m["summary_corrections"] for its page to say, with the reason, the evidence, and what changed. raw: each
    kind's saved record, for when it was made, and what's in it. Words replaced no longer in the summary, a summary
    the correction doesn't hold for (correction_holds(): made since its `checked` date, of a document fetched since, or
    for a decision taken off or added), or a meeting with no decisions to correct, and a correction isn't shown; the
    problems found are returned for the build to report."""
    m["summary_corrections"] = []
    problems = []
    corrected = f"{m['url']}#corrections"
    docs = summary_docs(m)
    for c in corrections:
        what = f"Correction for {m['body_en']} {m['date']}"
        checked = str(c["checked"])
        if "replaces" in c:
            old, new = squeezed(c["replaces"]), squeezed(c["with"])
            kinds = [k for k, key in SUMMARY_KINDS.items() if replace_words(english.get(key), old, new, corrected)[1]]
            if not kinds and any(replace_words(raw.get(k), old, new, corrected)[1] for k in SUMMARY_KINDS):
                problems.append(f"{what}: \"{old}\" is only in what the fact check keeps off the site for another "
                                "reason, so it isn't shown. Check it again.")
                continue
            if not kinds:
                problems.append(f"{what}: \"{old}\" isn't in its summaries any more, so it isn't shown. Remove it, or "
                                "check it again.")
                continue
        else:
            kind = decisions_kind(m, english.get("minutes_summary"), english.get("recording_summary"))
            if not kind:
                problems.append(f"{what}: the meeting has no decisions from its minutes or recording, so it isn't shown.")
                continue
            kinds = [kind]
        remade = [k for k in kinds if not correction_holds(c, raw.get(k), docs.get(k))]
        if remade:
            problems.append(f"{what}: its {remade[0]} summary was made again after the correction was checked on "
                            f"{checked}, so it isn't shown. Check it again.")
            continue
        shown = {"note": c["note"], "evidence": c.get("evidence"), "checked": checked}
        if "replaces" in c:
            for key in SUMMARY_KINDS.values():
                before = english.get(key)
                english[key], in_english = replace_words(before, old, new, corrected)
                fixed, in_language = replace_words(m.get(key), old, new, corrected)
                if in_language < in_english:
                    # A translation in its own words: the summary is shown corrected in English, as one not translated is.
                    fixed = replace_words(shown_in_english(m[key], before), old, new, corrected)[0]
                m[key] = fixed
            shown.update(replaced=old, replaced_with=new)
        elif "remove_decision" in c:
            key = SUMMARY_KINDS[kind]
            found = decision_index(english[key], c["remove_decision"])
            if len(found) != 1:
                problems.append(f"{what}: {len(found)} of its decisions have \"{squeezed(c['remove_decision'])}\", so "
                                "it isn't shown. Name one.")
                continue
            i = found[0]
            # The decision as shown, where the shown decisions line up with the English ones; else in English.
            lined_up = len((m[key] or {}).get("decisions") or []) == len(english[key]["decisions"])
            shown["removed"] = str((m[key] if lined_up else english[key])["decisions"][i])
            english[key] = without_decision(english[key], i)
            if lined_up:
                m[key] = without_decision(m[key], i)
        else:
            key = SUMMARY_KINDS[kind]
            text = squeezed(c["add_decision"])
            if any(squeezed(d) == text for d in english[key].get("decisions") or []):
                problems.append(f"{what}: its summary already has \"{text}\", so it isn't added again. Remove it.")
                continue
            in_language = squeezed(c.get("add_decision_shown") or text)
            english[key] = with_decision(english[key], text)
            m[key] = with_decision(m[key], Decision(in_language, outcome=outcome_from_text(text), corrected=corrected))
            shown["added"] = in_language
        m["summary_corrections"].append(shown)
    return problems


WITHHELD_KINDS = ("agenda", "minutes", "recording")


def page_meetings(template: str, context: dict) -> list[dict] | None:
    """The meetings a meeting's or a board's page is about, for the sources it says are behind; None for
    any other page, which names every source of its section."""
    if template == "meeting.html":
        return [context["meeting"]]
    if template == "board.html":
        return context["board"]["meetings"]
    return None


def withheld_summaries(meetings: list[dict], withheld: list[dict]) -> set[tuple[str, str]]:
    """The summaries taken down by hand ([[summaries.withheld]]): a reader reported an error, and
    the summary stays down until it's fixed and the entry removed. Each entry names its meeting as
    a correction does, by `board` and `date` or its record's `meeting` id, and `kind`, "agenda" or
    "minutes". Returns (meeting id, kind) pairs. An entry that names no meeting, or more than one,
    stops the build, so a typo can't leave a summary up that was meant to come down: a pull
    request's run fails before it merges. A recording's summary (its kind "recording") is taken down the same way."""
    found = set()
    for w in withheld:
        what = f"{w.get('board', w.get('meeting'))} {w.get('date', '')} {w.get('kind', '')}".strip()
        if w.get("kind") not in WITHHELD_KINDS:
            raise SystemExit(f"[[summaries.withheld]] {what}: kind must be \"agenda\", \"minutes\" or \"recording\".")
        matches = [m for m in meetings
                   if w.get("meeting") in [m["id"], *(x["id"] for x in m.get("listings", []))]
                   or (m["date"] == str(w.get("date")) and words(m["body"]) == words(w.get("board", "")))]
        if len(matches) != 1:
            raise SystemExit(f"[[summaries.withheld]] {what}: {len(matches)} meetings match it; name one, by board "
                             "and date or by its meeting id, so its summary is taken down.")
        found.add((matches[0]["id"], w["kind"]))
    return found


# How far ahead an upcoming meeting with no agenda or documents yet is listed (load_meetings()).
LISTED_AHEAD_DAYS = 30


def board_other_names(meetings: list[dict], boards) -> tuple[dict[str, set[str]], list[str]]:
    """The other names (as slugs) each board's listings gave it that are no board's own, each under one board only,
    so its /meetings/boards/<name>/ page sends readers to one board; and a line for each name two boards' listings gave.

    Two boards' meetings can each list one name: their listings both use it, or a join folded a board into a meeting
    of one board while another's listings already name it. The name goes to the board with the most meetings listing
    it, then the one that listed it most recently, then the board whose slug sorts first, so a build picks the same
    board from the same meetings whatever order they're read in."""
    uses: dict[str, dict[str, tuple[int, str]]] = defaultdict(dict)
    for m in meetings:
        # A name with no letters or digits in it slugs to "": it has no address of its own.
        for name in {slugify(n) for n in m.get("body_names", [])} - set(boards) - {""}:
            count, last = uses[name].get(m["body_slug"], (0, ""))
            uses[name][m["body_slug"]] = (count + 1, max(last, m["date"]))
    other_names: dict[str, set[str]] = defaultdict(set)
    shared = []
    for name, by_board in sorted(uses.items()):
        top = max(by_board.values())
        board = min(b for b, use in by_board.items() if use == top)
        other_names[board].add(name)
        if len(by_board) > 1:
            shared.append(f"meetings of {len(by_board)} boards ({', '.join(sorted(by_board))}) name a board \"{name}\": "
                          f"/meetings/boards/{name}/ sends readers to {board}'s page")
    return other_names, shared


def load_meetings(data_dir: Path, today: date, summary_model: str | None = None, terms: list[dict] | None = None,
                  corrections: list[dict] | None = None, withheld: list[dict] | None = None, town: str = "",
                  vote_members=None, translation_how: str | None = None, glossary_matches: dict | None = None,
                  records=None, listing_words: dict[str, str] | None = None) -> dict:
    """The town's meetings, for its pages. vote_members, for a town that shows roll call votes ([votes] show):
    the members of the body whose meetings these are, by its English name (votes.members_for), the roll calls
    read from its minutes are checked against. glossary_matches, if given, keeps the glossary terms found in
    each meeting for the town's other languages (glossary_for()). records: the summarize.Records the build's
    languages (Shared) or a summary run share, which reads each summary once; without it, each is read once for this
    call. Each meeting is given a summary of its own (saved_summary()), since the pages change what they're given.
    listing_words: where each source lists a meeting, for the town (listings_for()); LISTINGS without it."""
    records = records or summarize.Records(data_dir)

    def saved_summary(doc: dict, kind: str) -> dict | None:
        """The document's latest saved summary, even one from an older prompt (the next summarize run replaces
        those) or another model: a copy, as read from its file."""
        record = summarize.cached(data_dir, doc["sha256"], kind, current=False, records=records)
        return json.loads(json.dumps(record, ensure_ascii=False)) if record else record

    # What's too long and what's been given up on, read once for every meeting.
    long_pages, stopped = summarize.too_long_pages(data_dir), summarize.stopped_early(data_dir)
    # The roll calls placed at meetings from a city's roll call feed (pipeline/fetch_drupal_votes.py).
    city_votes = drupal_votes.placed_votes(data_dir)
    status_path = data_dir / "meetings" / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else None

    # A meeting the city lists in more than one place is shown as one (pipeline/listings.py), at its
    # own address (pipeline/identity.py).
    listing_words = listing_words or LISTINGS
    store, _moved = listings.read(data_dir, lambda m: _(listing_words.get(m.get("source", "calendar"), CALENDAR)), town,
                                  records)
    meetings = sorted(store.values(), key=lambda m: (m["date"], m.get("start_time") or "", m["body"], m["id"]))
    # A meeting recorded with another that day (recordings.recorded_with()) links that one's page
    # (site/templates/recorded_with.html).
    by_id = {m["id"]: m for m in meetings}
    for m in meetings:
        m["recorded_with_meeting"] = by_id.get(m.get("recorded_with") or "")
    taken_down = withheld_summaries(meetings, withheld or [])
    fixes, problems = summary_corrections(meetings, corrections or [])
    optional = dict(start_time=None, end_time=None, location="", location_name="", address="",
                    remote_url=None, agendas=[], history=[], status="scheduled", special=False, listed=True,
                    source="calendar", source_url=None, correction=None)
    for m in meetings:
        for key, default in optional.items():
            m.setdefault(key, default)
        m.setdefault("documents_url", None)
        m.setdefault("notice_url", None)
        # Where the meeting is listed, in sentences like "Removed from the city calendar".
        m["listing"] = _(listing_words.get(m["source"], CALENDAR))
        m["url"] = f"/meetings/{m['slug']}/"
        # Its other addresses, already published (its listings' own pages), send readers to it.
        m["also_urls"] = [f"/meetings/{a}/" for a in m.get("addresses", [])]
        for x in m.get("listings", []):
            x["listing"] = _(listing_words.get(x["source"], CALENDAR))
        # The board's name as the city writes it; m["body"] is the one shown, translated for another language.
        m["body_en"] = m["body"]
        m["body_slug"] = slugify(m["body"])
        m["body_url"] = f"/meetings/boards/{m['body_slug']}/"
        m["agenda"] = m["agendas"][-1] if m.get("agendas") else None
        # The latest saved summary is shown, even one from an older prompt (the next
        # summarize run replaces those) or another model.
        m["preview"] = saved_summary(m["agenda"], "agenda") if m["agenda"] and summary_model else None
        check_listing(m)
        from_agenda(m)
        place_kind(m, town)
        m.setdefault("minutes", [])
        m["minutes_doc"] = m["minutes"][-1] if m["minutes"] else None
        m["minutes_summary"] = (
            saved_summary(m["minutes_doc"], "minutes") if m["minutes_doc"] and summary_model else None
        )
        # The summary of the meeting's recording (pipeline/recordings.py), shown until the minutes' is.
        m.setdefault("recordings", [])
        m["transcript_doc"] = (m.get("transcripts") or [None])[-1]
        m["recording_summary"] = (
            saved_summary(m["transcript_doc"], "recording") if m["transcript_doc"] and summary_model else None
        )
        # A summary taken down by hand isn't shown anywhere: not on its page, in lists, the feed,
        # the digest, search, or the decisions; the page says it was taken down.
        m["withheld"] = {kind: (m["id"], kind) in taken_down for kind in WITHHELD_KINDS}
        if m["withheld"]["recording"]:
            m["recording_summary"] = None
        if m["withheld"]["agenda"]:
            m["preview"] = None
        if m["withheld"]["minutes"]:
            m["minutes_summary"] = None
        # The agenda's own start time, where it isn't the listing's.
        m["agenda_start_time"] = agenda_start(m)
        # The roll calls read from the minutes' own text (pipeline/votes.py), checked ones only, for a town that shows
        # them; none from a summary taken down, or a recording's. roll_calls_read: whether this meeting's minutes are
        # read for them (None: no minutes, or a document that isn't minutes), for the page to say which are.
        m["roll_calls"], m["roll_calls_held"], m["roll_calls_read"] = [], 0, None
        members = vote_members(m["body"]) if vote_members and m["minutes_doc"] else []
        if members and (m["minutes_summary"] or {}).get("is_minutes") is not False:
            found = votes.shown(m["minutes_summary"], members)
            m["roll_calls_read"] = found is not None
            if found:
                m["roll_calls"], m["roll_calls_held"] = found
        # A council's roll calls from the city's own record (pipeline/drupal_votes.py), placed at this meeting by its
        # agenda, checked ones only, for a town that shows them, whether or not its minutes are here.
        m["city_roll_calls"], m["city_roll_calls_held"] = [], 0
        members = vote_members(m["body"]) if vote_members else []
        if members:
            ids = dict.fromkeys([m["id"], *(x["id"] for x in m.get("listings", []))])
            found = {rc["id"]: rc for i in ids for rc in city_votes["meetings"].get(i, [])}
            m["city_roll_calls"], m["city_roll_calls_held"] = drupal_votes.shown(sorted(found.values(),
                                                                                         key=lambda rc: rc["id"]),
                                                                                  members)
            m["city_roll_calls_page"] = city_votes["page_url"]
        m["minutes_too_large"] = bool(m["minutes_doc"]) and summarize.too_long(data_dir, m["minutes_doc"], long_pages)
        m["agenda_too_large"] = bool(m["agenda"]) and summarize.too_long(data_dir, m["agenda"], long_pages)
        # A document whose summary stopped early too many times waits for none (summarize.MAX_TRIES).
        m["minutes_gave_up"] = bool(m["minutes_doc"] and summary_model) and summarize.summary_gave_up(
            data_dir, m["minutes_doc"], "minutes", summary_model, stopped)
        m["agenda_gave_up"] = bool(m["agenda"] and summary_model) and summarize.summary_gave_up(
            data_dir, m["agenda"], "agenda", summary_model, stopped)
        # Decisions are sorted, hearings found, and glossary terms matched in the English;
        # another language's pages show its translation where there is one. Both as the fact check
        # leaves them (pipeline/factcheck.py): without what isn't in the document, nor vote counts
        # it doesn't give.
        # A scan whose transcription stopped early too many times waits for none either.
        for record, doc in ((m["preview"], m["agenda"]), (m["minutes_summary"], m["minutes_doc"])):
            if record and record.get("needs_transcript") and summarize.gave_up(
                    data_dir, doc["sha256"], "transcript", summary_model, summarize.TRANSCRIBE["version"], stopped):
                record["transcript_gave_up"] = True
        # What a correction fixes isn't kept off the site by the fact check: it's shown corrected (correct_summaries()).
        docs = summary_docs(m)
        clearing = clearing_corrections(fixes.get(m["id"], []), {k: m[key] for k, key in SUMMARY_KINDS.items()}, docs)
        pv_raw, ms_raw, rs_raw = (cleared_by_corrections(m[key], clearing, docs[kind])
                                  for kind, key in SUMMARY_KINDS.items())
        english = {"preview": factcheck.shown(pv_raw, pv_raw, "agenda"),
                   "minutes_summary": factcheck.shown(ms_raw, ms_raw, "minutes"), "body": m["body"]}
        m["preview"] = factcheck.shown(in_language(data_dir, pv_raw, "agenda", m["agenda"], terms or (), translation_how), pv_raw, "agenda")
        m["minutes_summary"] = factcheck.shown(in_language(data_dir, ms_raw, "minutes", m["minutes_doc"], terms or (), translation_how),
                                               ms_raw, "minutes")
        # The recording's summary is shown whole until the minutes' is, then only what was discussed, without what the
        # minutes contradict (factcheck.beside_minutes()).
        rs_checked = factcheck.beside_minutes(rs_raw, ms_raw)
        m["recording_summary"] = factcheck.shown(in_language(data_dir, rs_raw, "recording", m["transcript_doc"], terms or (), translation_how),
                                                 rs_checked, "recording")
        english["recording_summary"] = factcheck.shown(rs_raw, rs_checked, "recording")
        ms_en, ms = english["minutes_summary"], m["minutes_summary"]
        # Each decision with the page of the minutes it was found on, where it's known, for the pages to cite,
        # and its outcome, for them to say beside it.
        for shown, en, raw, doc in ((ms, ms_en, ms_raw, None),
                                    (m["recording_summary"], english["recording_summary"], rs_raw, m["transcript_doc"])):
            if shown and shown.get("decisions"):
                shown["decisions"] = decisions_shown(shown, en, raw, doc)
        # Publick's corrections of its summaries, said on its page ([[meetings.corrections]]), before anything is
        # read from them.
        problems += correct_summaries(m, fixes.get(m["id"], []), {"agenda": pv_raw, "minutes": ms_raw, "recording": rs_raw},
                                      english)
        ms_en, ms = english["minutes_summary"], m["minutes_summary"]
        # The meeting's decisions, for the past meetings page and the digest: the minutes', or until they're summarized,
        # those heard in the recording ("decisions_from").
        m["decisions_from"] = decisions_kind(m, ms_en, english["recording_summary"])
        sorted_decisions = {"decided": [], "recommended": [], "procedural": []}
        if m["decisions_from"] == "minutes":
            for d, shown in zip(ms_en.get("decisions", []), ms.get("decisions", []), strict=False):
                sorted_decisions[decision_kind(d)].append(shown)
        elif m["decisions_from"] == "recording":
            rs_en, rs = english["recording_summary"], m["recording_summary"]
            for d, shown in zip(rs_en.get("decisions", []), rs.get("decisions", []), strict=False):
                sorted_decisions[decision_kind(d)].append(shown)
        m["decisions"] = sorted_decisions
        # Whether the decisions are shown in English on another language's page.
        source = ms if m["decisions_from"] == "minutes" else m["recording_summary"] if m["decisions_from"] else None
        m["decisions_english"] = bool(source and source.get("english"))
        pv_en = english["preview"]
        # The agenda's English, as the fact check leaves it, which the For reporters page picks items from.
        m["preview_en"] = pv_en
        # The minutes' English, as the fact check leaves it, that items are matched across meetings in (pipeline/threads.py).
        m["minutes_en"] = ms_en
        m["public_hearing"] = has_public_hearing(pv_en)
        # The hearings held, named on the line under an upcoming meeting's date (site/templates/speak_line.html).
        m["hearing_names"] = hearings.names(pv_en, m["preview"]) if m["public_hearing"] else []
        m["preview_line"], m["preview_from"] = line_and_source(m)
        # The line a list's row shows, in two lines on a phone (pipeline/row_line.py); the meeting page shows preview_line.
        row, row_english, m["row_from"] = row_line.line(m)
        m["row_line"] = in_english(row) if row_english else row
        # How the summary that line comes from was checked, said beside it (factcheck.how_checked).
        m["preview_checked"] = factcheck.how_checked(*preview_source(m)) if m["preview_line"] else None
        m["glossary"] = glossary_for(english, terms or [], glossary_matches)

    roll_call_coverage(meetings)

    problems += apply_corrections(meetings, corrections or [])
    for problem in problems:
        if i18n.language() == "en":
            print(f"::warning::{problem}")

    # A board that meets more than once in a day (a hearing, then its regular
    # meeting) needs each meeting told apart in page titles and lists: by start
    # time when each has its own, or else by order ("1 of 2"), as for a town
    # whose listings have no times.
    per_day = defaultdict(list)
    for m in meetings:
        per_day[(m["date"], m["body_slug"])].append(m)
    for group in per_day.values():
        times = [m.get("start_time") for m in group]
        by_time = all(times) and len(set(times)) == len(group)
        for i, m in enumerate(sorted(group, key=lambda m: (m.get("start_time") or "", len(m["id"]), m["id"])), 1):
            m["same_day"] = len(group) > 1
            # Translators: which of a board's meetings on one day, such as "1 of 2".
            m["day_part"] = _("{i} of {n}").format(i=i, n=len(group)) if m["same_day"] and not by_time else None

    today_s = today.isoformat()
    # An upcoming meeting with nothing posted yet is listed only within LISTED_AHEAD_DAYS: the calendars run
    # two or three months out, and a long list of dates with no agenda says little. One with an agenda or
    # documents is listed however far out. Each still has its own page, and a board's next meeting is named.
    listed_until = (today + timedelta(days=LISTED_AHEAD_DAYS)).isoformat()

    def listed(m: dict) -> bool:
        return m["date"] < listed_until or bool(m["agenda"] or m["preview"] or m.get("documents_url"))

    upcoming = [m for m in meetings if m["date"] >= today_s and listed(m)]
    past = [m for m in meetings if m["date"] < today_s][::-1]

    boards = defaultdict(list)
    for m in meetings:
        boards[m["body_slug"]].append(m)
    # A board its listings name another way ("South Kingstown 250th Committee" and "250th Committee") is
    # one board, under its name as first recorded (pipeline/identity.py); the page another of its names
    # had sends readers to the board's.
    other_names, shared = board_other_names(meetings, boards)
    # Said in the build's log, not as a warning: a name two boards share stays shared in every build after.
    if i18n.language() == "en":
        for line in shared:
            print(line)
    def board(s: str, ms: list[dict]) -> dict:
        # Its next meeting: the first from today on that's still on, never one cancelled, taken off the town's
        # listing, or doubted (pipeline/meeting_status.py).
        ahead = [m for m in ms if m["date"] >= today_s]
        coming = next((m for m in ahead if meeting_status.still_on(m)), None)
        return {"slug": s, "name": ms[-1]["body"], "name_en": ms[-1]["body"], "url": ms[0]["body_url"],
                # A board with only meetings beyond that keeps its next one listed.
                "meetings": ([m for m in ms if m["date"] < today_s or listed(m)] or [coming or ms[0]])[::-1],
                "next": coming,
                # Meetings from today on, none of them still on: its page says so, rather than that none are listed.
                "none_on": bool(ahead) and coming is None,
                "also_urls": [f"/meetings/boards/{a}/" for a in sorted(other_names[s])]}

    board_list = sorted((board(s, ms) for s, ms in boards.items()), key=lambda b: b["name"].lower())
    week_end = (today + timedelta(days=7)).isoformat()
    # Meetings whose minutes record decisions, newest first.
    decided = recorded_decisions(past)
    return {
        "all": meetings,
        # The corrections not shown (apply_corrections(), correct_summaries()), for the build to report.
        "correction_problems": problems,
        "upcoming": upcoming,
        "this_week": [m for m in upcoming if m["date"] < week_end],
        # On the meetings page, a meeting after this week with no agenda yet is one short line, under "Later";
        # the rest are listed by day.
        "later": [m for m in upcoming if m["date"] >= week_end and not m["agenda"] and not m["preview"]
                  and not m.get("documents_url")],
        "past": past,
        # The meetings page's "Recent": the last two weeks' meetings that were held, newest first, with what each decided.
        "recent": [m for m in past if m["date"] >= (today - timedelta(days=14)).isoformat()
                   and m["status"] not in ("cancelled", "postponed")][:8],
        "decided": decided,
        "boards": board_list,
        "status": status,
        "tracking_since": min((m["first_seen"] for m in meetings), default=None),
    }


def meeting_lastmod(m: dict, today: date) -> str:
    """The day a meeting's page last changed, for the sitemap: when the meeting was first listed,
    a document posted, the listing changed, a summary written or a correction checked, or the
    meeting day itself, when the page starts speaking of it as past. Never after today."""
    stamps = [m["first_seen"], *(d["fetched_at"] for d in m["agendas"] + m["minutes"]), *(h["at"] for h in m["history"]),
              *((s or {}).get(at) or "" for s in (m["preview"], m["minutes_summary"], m.get("recording_summary"))
                for at in ("generated_at", "translated_at")),
              (m["correction"] or {}).get("checked") or ""]
    if m["date"] <= today.isoformat():
        stamps.append(m["date"])
    return min(max(s[:10] for s in stamps), today.isoformat())


# School boards, by their usual names: a town's main boards with its governing body.
SCHOOL_BOARDS = ("School Committee", "Board of Education")


def main_boards(config: dict) -> list[str]:
    """The boards whose meetings the home page always shows in full: the governing body (the
    City Council), the school board, and any others in [meetings] main_boards."""
    m = config.get("meetings", {})
    return [m.get("governing_body", "City Council"), *SCHOOL_BOARDS, *m.get("main_boards", [])]


# Meetings the home page shows in full, at most: the same shape in a quiet week and a busy one.
HOME_FULL = 6


def home_meetings(this_week: list[dict], main: list[str]) -> dict:
    """This week's meetings for the home page. Up to HOME_FULL in full, chosen in this order:
    the main boards' (main_boards), then those with something to read now (an agenda summary,
    a public hearing), then the soonest of the rest; shown in date order. The rest are one line
    each, a tap away, with a cancelled meeting last (it never takes a place in full); one left
    over isn't worth a tap, so it's shown with the others."""
    live = [m for m in this_week if m["status"] != "cancelled"]
    chosen = {id(m) for m in sorted(live, key=lambda m: home_happened.lead_rank(m, main))[:HOME_FULL]}
    full = [m for m in this_week if id(m) in chosen]
    more = [m for m in live if id(m) not in chosen] + [m for m in this_week if m["status"] == "cancelled"]
    return {"count": len(this_week), "full": full, "more": more, "hidden": len(more) > 1}


# The [meetings] tables that read the city's own meeting listings (fetch_meetings.calendars).
CITY_MEETING_READERS = ("civicplus", "calendar_feed", "agenda_center", "civicclerk", "legistar", "primegov", "dnn", "file_list")


def meeting_links(config: dict) -> dict:
    """The city's own meeting pages, linked from this site's, and whether the
    town collects agendas and minutes ([meetings] documents, default true). The
    defaults are a CivicPlus site's addresses."""
    m = config.get("meetings", {})
    base = m.get("base_url", "").rstrip("/")
    opengov_only = "opengov_meetings" in config and not any(k in m for k in CITY_MEETING_READERS)
    website = meeting_sources.city_website(config)
    return {
        "calendar": m.get("calendar_url") or (f"{base}/calendar.aspx" if base else None),
        "portal": m.get("civicclerk", {}).get("portal_url") or (
            m["legistar"].get("site_url") or legistar.site_url(m["legistar"]["client"]) if "legistar" in m else None) or (
            primegov.portal_url(m["primegov"]["client"]) if "primegov" in m else None),
        "archive": m.get("archive_url") or (f"{base}/Archive.aspx" if base else None),
        "archive_name": m.get("archive_name", _("city's Archive Center")),
        "notify": m.get("notify_url") or (f"{base}/list.aspx" if base else None),
        "governing_body": m.get("governing_body", "City Council"),
        "documents": m.get("documents", True),
        # Where the meetings are listed, for "From the city calendar": a calendar of every meeting,
        # an Agenda Center (each meeting once its agenda is posted), and a school district's website.
        "has_calendar": any(k in m for k in ("calendar_feed", "civicplus", "dnn", "file_list")),
        "agenda_center": f"{m['agenda_center']['base_url'].rstrip('/')}/AgendaCenter" if "agenda_center" in m else None,
        "documents_page": m["file_list"]["documents_url"] if "file_list" in m else None,
        # A town whose every meeting comes from Rhode Island's Open Meetings portal: no reader of
        # the city's own in [meetings], so its pages name the portal as the source of them all.
        "opengov_only": opengov_only,
        # A city website that posts every board's meetings (meeting_sources.city_website), and whether it's the town's only
        # source of them: no reader of the city's own in [meetings].
        "website": website,
        "website_only": bool(website) and not any(k in m for k in CITY_MEETING_READERS),
        # The boards of a city's own [page_meetings] (school = false), for the About page.
        "city_page_boards": city_page_boards(config),
        "schools": meeting_sources.posted_by(config, leave_out=meeting_sources.city_sources(config)
                                             + (("opengov",) if opengov_only else ()))
                   + page_sources(config),
        # Where the minutes come from, each source's note from its own entry, for the past meetings page.
        "minutes_sources": meeting_sources.minutes_sources(config),
    }


def city_page_boards(config: dict) -> list[str]:
    """The boards of a city's own [page_meetings] (school = false): its body, then each page's board, once each;
    none for a school district's table."""
    table = config.get("page_meetings") or {}
    if not table or meeting_sources.BY_SOURCE["page"].is_school(table):
        return []
    boards = [table.get("body"), *(p if isinstance(p, str) else p.get("board") for p in table.get("pages", {}).values())]
    return list(dict.fromkeys(b for b in boards if b))


def page_sources(config: dict) -> list[dict]:
    """Who posts the pages of [page_meetings.pages] that name their own source_name, each once, with its first
    page (Manchester's school district folders, where the table's own source is a city department), unless
    another table names that source already. A city's own table (school = false) has none: its pages are all the
    city's, said as its website."""
    named = {config[t]["source_name"] for t in meeting_sources.TABLES if t in config and config[t].get("source_name")}
    found = []
    table = config.get("page_meetings") or {}
    if not meeting_sources.BY_SOURCE["page"].is_school(table):
        return found
    for url, page in table.get("pages", {}).items():
        name = page.get("source_name") if isinstance(page, dict) else None
        if name and name not in named:
            named.add(name)
            found.append({"name": name, "url": url})
    return found


# Pages that have moved, each to where it is now, with the name of the page it's now part of, and whether only a
# town that collects agendas and minutes had it: the meetings' search became the site's (SEARCH_PAGE).
MOVED_PAGES = {"/meetings/search/": ("/search/", N_("Search"), False)}
# The glossary's page, for a town whose glossary has terms (pipeline/glossary.py).
GLOSSARY_PAGE = "meetings/glossary/index.html"
# The repeat locations' page and map, for a 311 source with map points (pipeline/source_311.py).
REPEATS_PAGE = "311/repeat-locations/index.html"


def doc_text(doc: dict | None) -> str:
    """A document's text for the street lookup and the glossary: its readable
    text, or, before it has one, its PDF's plain text."""
    return (doc or {}).get("transcript") or (doc or {}).get("plain_text") or ""


def group_by(meetings: list[dict], period: str) -> list[tuple]:
    """Group meetings (already in order) by "date" (YYYY-MM-DD) or "month" (YYYY-MM-01)."""
    groups: dict = {}
    for m in meetings:
        key = m["date"] if period == "date" else m["date"][:7] + "-01"
        groups.setdefault(key, []).append(m)
    return list(groups.items())


def change_text(diff: float, unit: str, since: str, digits: int = 0) -> str:
    """'↑ 7 from last week' / 'No change from last week'. Neutral wording, no judgment.
    unit follows the amount ("%", " pts")."""
    if round(diff, digits) == 0:
        # Translators: {since} is a time, such as "last week" or "August 2025".
        return _("No change from {since}").format(since=since)
    arrow = "↑" if diff > 0 else "↓"
    amount = f"{abs(diff):,.{digits}f}"
    # Translators: such as "↑ 7 from last week", or "↓ 0.4 pts from August 2025".
    return _("{arrow} {amount}{unit} from {since}").format(arrow=arrow, amount=amount, unit=unit, since=since)


def list_text(items: list[str]) -> str:
    """['a', 'b', 'c'] -> 'a, b, and c'; ['a', 'b'] -> 'a and b'."""
    if len(items) < 2:
        return "".join(items)
    if len(items) == 2:
        # Translators: a list of two things, such as "agenda items and building permits".
        return _("{first} and {last}").format(first=items[0], last=items[1])
    # Translators: the end of a list of three or more, such as "agenda items, building permits, and 311 requests".
    return _("{others}, and {last}").format(others=", ".join(items[:-1]), last=items[-1])


def clip(text: str, limit: int = 140) -> str:
    """Shorten to a whole word within limit characters."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:—– ") + "…"


def preview_source(meeting: dict) -> tuple[dict | None, str | None]:
    """The summary line_and_source() takes its line from, and its kind: the minutes', or else the recording's,
    or else the agenda's."""
    minutes, agenda, recording = meeting.get("minutes_summary"), meeting.get("preview"), meeting.get("recording_summary")
    if minutes and minutes.get("is_minutes", True) and (minutes.get("headline") or minutes.get("decisions")):
        return minutes, "minutes"
    if recording and recording.get("headline"):
        return recording, "recording"
    if agenda and (agenda.get("headline") or agenda.get("items")):
        return agenda, "agenda"
    return None, None


def line_and_source(meeting: dict) -> tuple[str | None, str | None]:
    """A meeting's preview_line and the document it's from ("recording", "minutes" or "agenda").

    The line is for meeting lists: what the meeting is about, never the board, date, or time (those are already
    shown). It prefers the AI headline; older summaries without one fall back to their own items or decisions. The
    document lets a list of past meetings say a line from the agenda is what was planned, not what happened."""
    minutes, agenda, recording = meeting.get("minutes_summary"), meeting.get("preview"), meeting.get("recording_summary")
    if recording and recording.get("headline") and not (minutes and minutes.get("is_minutes", True)):
        return (in_english(recording["headline"]) if recording.get("english") else recording["headline"]), "recording"
    if minutes and minutes.get("is_minutes", True):
        if minutes.get("headline"):
            return (in_english(minutes["headline"]) if minutes.get("english") else minutes["headline"]), "minutes"
        if minutes.get("decisions"):
            final = meeting["decisions"]["decided"] if "decisions" in meeting else []
            line = clip((final or minutes["decisions"])[0])
            return (in_english(line) if minutes.get("english") else line), "minutes"
    if agenda:
        line = agenda.get("headline") or (clip("; ".join(i.rstrip(".") for i in agenda["items"][:4]) + ".")
                                          if agenda.get("items") else None)
        if line:
            return (in_english(line) if agenda.get("english") else line), "agenda"
    return None, None


def site_nav(page_url: str, sections: list[dict], street_sources: str, documents: bool = False) -> dict:
    """The menu and the tabs of the group a page is in. The menu is Home, three groups, each named for what a reader
    comes for: City Hall (meetings, past meetings, their decisions where the town collects agendas and minutes
    (documents), boards, officials), Neighborhood (the street lookup, 311), and Data
    (budget, schools, housing, and the downloads), with only the pages the town has, and Search. A group's menu item
    goes to its first page. The tabs show on each of a group's own pages; a page under one (a meeting, a board, a 311
    category) has a breadcrumb instead. Each entry is (href, label, current), current being an aria-current
    value: "page" on the page itself, "true" on its group's item from a page under it. The labels are one or two
    words, so the menu and its search icon fit on one line on a 320-pixel phone, in Spanish too."""
    slugs = {s["slug"] for s in sections}
    groups = [
        (_("City Hall"), [("/meetings/", _("Meetings"))] * ("meetings" in slugs)
         + [("/meetings/past/", _("Past meetings"))] * ("meetings" in slugs)
         + [(DECISIONS_URL, _("Decisions"))] * ("meetings" in slugs and documents)
         + [("/meetings/boards/", _("Boards"))] * ("meetings" in slugs)
         + [("/officials/", _("Officials"))] * ("officials" in slugs)),
        (pgettext("menu", "Neighborhood"), [("/streets/", _("Look up a street"))] * bool(street_sources)
         + [("/311/", pgettext("menu", "311 requests"))] * ("311" in slugs)),
        (pgettext("menu", "Data"), [("/budget/", _("Budget & taxes"))] * ("budget" in slugs)
         + [("/schools/", _("Schools"))] * ("schools" in slugs) + [("/housing/", _("Housing"))] * ("housing" in slugs)
         # The open data export (/data/), which every town with meetings has.
         + [(DATA_PAGE, pgettext("menu", "Downloads"))] * ("meetings" in slugs)),
    ]
    menu, tabs = [("/", pgettext("menu", "Home"), "page" if page_url == "/" else None)], []
    for label, items in groups:
        if not items:
            continue
        hrefs = [href for href, _name in items]
        current = "page" if page_url == hrefs[0] else "true" if any(page_url.startswith(h) for h in hrefs) else None
        menu.append((hrefs[0], label, current))
        if page_url in hrefs:
            tabs = [(href, name, "page" if page_url == href else None) for href, name in items]
    menu.append((SEARCH_PAGE, pgettext("menu", "Search"), "page" if page_url == SEARCH_PAGE else None))
    return {"menu": menu, "tabs": tabs}


def headline_numbers(config: dict, data_dir: Path, scorecard: dict | None) -> list[dict]:
    """The home page's headline row. Each number links to where it comes from."""
    numbers = []
    if scorecard:
        backlog = scorecard["backlog"]
        no_update = backlog.get("no_update", {}).get("count")
        numbers.append({
            "label": _("Open 311 requests"), "value": f"{backlog['open']:,}", "href": "/311/#open",
            "change": change_text(backlog["open"] - backlog.get("open_week_ago", backlog["open"]), "", _("last week")),
            "note": ngettext("{n} with no update in over a year", "{n} with no update in over a year",
                             no_update).format(n=f"{no_update:,}") if no_update else "",
        })
        overall = scorecard["overall"]
        # The median leaves out requests never acknowledged, so show how many were.
        change = _("Median, past 12 months")
        if not source_311.describe(config)["acknowledged"]:
            # A source without acknowledged times: how long requests took to close.
            numbers.append({
                "label": _("Time to close a 311 request"),
                "value": format_duration(overall["time_to_close"]["median"]), "href": "/311/#speed", "change": change,
            })
        else:
            if overall.get("checked"):
                change += " · " + _("{percent}% of requests were acknowledged").format(
                    percent=round(overall["acknowledged"] / overall["checked"] * 100))
            numbers.append({
                "label": _("Time to acknowledge a 311 request"),
                "value": format_duration(overall["time_to_acknowledge"]["median"]), "href": "/311/#speed", "change": change,
            })
    tax_path = data_dir / "finance" / "tax_bill.json"
    state = states.for_town(config)
    tax = json.loads(tax_path.read_text(encoding="utf-8")) if tax_path.exists() else {}
    # A calculated bill's file can have no years yet, when its first check of the parcel values failed.
    if state.source("tax_bill", config) and tax.get("years"):
        latest, prior = tax["years"][-1], (tax["years"][-2] if len(tax["years"]) > 1 else None)
        change = ""
        if prior:
            pct = (latest["average_bill"] - prior["average_bill"]) / prior["average_bill"] * 100
            change = change_text(pct, "%", _("last year"), 1)
        # New Hampshire's records are by tax year, Massachusetts's by fiscal year.
        period = (_("Tax year {year}").format(year=latest["tax_year"]) if "tax_year" in latest
                  else _("Fiscal year {year}").format(year=latest["fiscal_year"]))
        # A calculated figure links to the page that says how, where the town has it.
        explained = latest.get("calculated") and any(s["slug"] == "budget" for s in config["sections"])
        numbers.append({
            "label": _(state.tax_label) if state.tax_label else _("Average single-family tax bill"), "value": f"${latest['average_bill']:,}",
            "href": "/budget/#tax-bill" if explained else tax["source_url"], "change": change,
            "source": period + " · " + _(state.tax_source),
        })
    labor_path = data_dir / "labor" / "unemployment.json"
    if "labor" in config and labor_path.exists():
        labor = json.loads(labor_path.read_text(encoding="utf-8"))
        latest = labor["months"][-1]
        month = date(latest["year"], latest["month"], 1)
        year_ago = next((m for m in labor["months"] if m["year"] == latest["year"] - 1 and m["month"] == latest["month"]), None)
        numbers.append({
            "label": _("Unemployment rate"), "value": f"{latest['rate']:.1f}%", "href": labor["source_url"],
            # City rates are not seasonally adjusted: compare with the same month a year earlier.
            # Translators: " pts" follows a change in percentage points, such as "↓ 0.4 pts".
            "change": change_text(latest["rate"] - year_ago["rate"], _(" pts"), month_year(month.replace(year=month.year - 1)), 1) if year_ago else "",
            "source": (_("{month} (preliminary)").format(month=month_year(month)) if latest.get("preliminary") else month_year(month))
                      + " · " + _("U.S. Bureau of Labor Statistics"),
        })
    return numbers


def map_points(sc: dict | None) -> dict:
    """Points for the 311 maps. The pages list the same places as text."""
    if not sc:
        return {"recent": [], "repeats": []}
    recent = [{
        "lat": r["lat"], "lng": r["lng"], "title": r["category"], "url": r["url"],
        "text": _("{address}. Submitted {date}.").format(address=r["address"] or _("No street address"),
                                                        date=format_date(r["created_at"][:10], "plain")),
    } for r in sc.get("recent_open", {}).get("requests", []) if r.get("lat") is not None]
    repeats = [{
        "lat": p["lat"], "lng": p["lng"], "title": p["address"] or _("No street address"),
        # Translators: a place on the map of repeated problems, such as "Potholes. 3 requests, 2 after an earlier one was closed."
        "text": ngettext("{category}. {n} request, {again} after an earlier one was closed.",
                         "{category}. {n} requests, {again} after an earlier one was closed.", p["reports"]).format(
            category=p["category"], n=f"{p['reports']:,}", again=f"{p['again_after_close']:,}"),
        "url": p["requests"][-1]["url"], "link": _("Latest request on SeeClickFix"),
        "size": 5 + min(p["again_after_close"], 8),
    } for p in sc.get("repeats", {}).get("places", [])]
    return {"recent": recent, "repeats": repeats}


# ---- A town's own text in another language ------------------------------------

# Section names every town uses, translated with the engine's own wording, so a town's
# [strings.<language>] needn't repeat them.
SECTION_NAMES = (N_("Meetings"), N_("311 Requests"), N_("311"), N_("Schools"), N_("City budget"), N_("Budget"),
                 N_("Housing"), N_("Who represents you"), N_("Officials"), N_("About"))


class TownStrings:
    """A town's own text in the language being built, from the first of:
    - its config's [strings.<language>] table (each English text and its translation);
    - the engine's own translation of what many towns share: section names, common boards,
      roles, and seats (pipeline/common_strings.py), and numbered seats ("Ward 3");
    - a machine draft, made by a town's run and not yet reviewed (drafts: pipeline/translate.py).

    Text with none of these is shown in English and noted, for the next run to draft: the
    config's own text in missing, and names that come from the city's data, which change as
    the city adds boards and 311 categories, in missing_data. Texts shown from drafts are
    noted in drafted."""

    def __init__(self, config: dict, lang: str, drafts: dict | None = None):
        self.english = lang == "en"
        self.strings = config.get("strings", {}).get(lang, {})
        self.drafts = drafts or {}
        self.missing: set[str] = set()
        self.missing_data: set[str] = set()
        self.drafted: set[str] = set()

    def translate(self, text, missing: set):
        if self.english or not isinstance(text, str) or not text:
            return text
        if text in self.strings:
            return self.strings[text]
        if (text in SECTION_NAMES or text in common_strings.TEXTS) and i18n.translated(text):
            return _(text)
        for pattern, wording in common_strings.NUMBERED:
            numbered = pattern.fullmatch(text)
            if numbered and i18n.translated(wording):
                return _(wording).format(n=numbered.group(1))
        if text in self.drafts:
            self.drafted.add(text)
            return self.drafts[text]
        missing.add(text)
        return text

    def __call__(self, text):
        """Text from the town's config."""
        return self.translate(text, self.missing)

    def data(self, text):
        """A name from the city's data, such as a 311 category."""
        return self.translate(text, self.missing_data)

    def board(self, name: str) -> str:
        """A board's name, with its official English name after it so readers can match
        it to the city's notices: "Concejo Municipal (City Council)"."""
        translated = self.translate(name, self.missing_data)
        return name if translated == name else f"{translated} ({name})"


def town_kind(config: dict, data_dir: Path) -> str:
    """Whether the site is a city's or a town's, for its wording (pipeline/i18n.py): [town] kind,
    or the Census Bureau's word for the place (data/place.json), or a city."""
    if config.get("town", {}).get("kind"):
        return config["town"]["kind"]
    path = data_dir / "place.json"
    return json.loads(path.read_text(encoding="utf-8")).get("kind", "city") if path.exists() else "city"


def needed_texts(config: dict, data_dir: Path, lang: str, built_at: datetime, records=None) -> dict:
    """A town's texts that a build in this language would show in English, found without building:
    {"config": the config's own text, "data": names from the city's data}. The same steps as
    build_language() (a test keeps them so), for the run to draft them before the build. records: the summary run's
    summarize.Records (load_meetings())."""
    bucket_data.pull(config, data_dir)
    tr = TownStrings(config, lang, translate.drafts(data_dir, lang))
    with i18n.use(lang, town_kind(config, data_dir)):
        localize_config(config, tr)
        meetings = load_meetings(data_dir, built_at.date(), config.get("summaries", {}).get("model"),
                                 glossary.shown(config, lang, tr), config.get("meetings", {}).get("corrections", []),
                                 config.get("summaries", {}).get("withheld", []), config["town"]["name"],
                                 translation_how=translate.asked_how(config), records=records,
                                 listing_words=listings_for(config))
        for m in meetings["all"]:
            tr.board(m["body"])
        for b in meetings["boards"]:
            tr.board(b["name"])
        if "governing_body" not in config.get("meetings", {}):
            tr.board(meeting_links(config)["governing_body"])
        folders = {s["slug"] for s in config["sections"]} | SHARED_FOLDERS
        scorecard = data_dir / "311" / "scorecard.json"
        if "311" in folders and scorecard.exists():
            localize_categories(json.loads(scorecard.read_text(encoding="utf-8")), tr)
        requests = data_dir / "311" / "requests.json"
        if "seeclickfix" in config and requests.exists():
            localize_categories(list(json.loads(requests.read_text(encoding="utf-8")).values()), tr)
        if "officials" in folders:
            # The build's day, as build() gives it: on the day incoming members take office, the same members.
            localize_officials(officials_mod.load(config, data_dir, {b["name_en"]: b["url"] for b in meetings["boards"]},
                                                  built_at.date()), tr)
    return {"config": sorted(tr.missing), "data": sorted(tr.missing_data)}


def localize_config(config: dict, tr: TownStrings) -> dict:
    """The config with the text it shows on pages in the language being built. Names the
    build matches against data (boards, glossary terms, slugs) stay as they are."""
    config = copy.deepcopy(config)
    for key in ("tagline", "masthead"):
        if key in config["site"]:
            config["site"][key] = tr(config["site"][key])
    for section in config["sections"]:
        for key in ("title", "nav", "summary"):
            if key in section:
                section[key] = tr(section[key])
    for part in config.get("participation", {}).values():
        for key in ("comment", "written", "source_title", "video_title"):
            if key in part:
                part[key] = tr(part[key])
    for source in config.get("freshness", {}).get("sources", []):
        source["label"] = tr(source["label"])
    config["absences"] = {slug: tr(note) for slug, note in config.get("absences", {}).items()}
    meetings = config.get("meetings", {})
    if "archive_name" in meetings:
        meetings["archive_name"] = tr(meetings["archive_name"])
    if "governing_body" in meetings:
        meetings["governing_body"] = tr.board(meetings["governing_body"])
    for correction in meetings.get("corrections", []):
        correction["note"] = tr(correction["note"])
        # A decision added by a correction, in this language; it's sorted by its English.
        if correction.get("add_decision"):
            correction["add_decision_shown"] = tr(correction["add_decision"])
    return config


def localize_officials(officials: dict, tr: TownStrings) -> None:
    """The Officials page's bodies, seats, and roles in the language being built."""
    def member(m: dict) -> None:
        # The role in English too, for the page to find a council's member who is the mayor (officials/index.html).
        m["role_en"] = m.get("role")
        for key in ("seat", "role"):
            if m.get(key):
                m[key] = tr(m[key])
    for body in officials["bodies"]:
        body["name"] = tr.board(body["name"])
        if body.get("note"):
            body["note"] = tr(body["note"])
        for m in body["members"] + (body["incoming"]["members"] if body.get("incoming") else []):
            member(m)
    for m in ([m for ward in officials["wards"] for m in ward["members"]] + officials["citywide"]
              + [m for district in officials["districts"] for m in district["members"]]):
        m["body"] = tr.board(m["body"])
        member(m)


def localize_categories(value, tr: TownStrings) -> None:
    """Every 311 category name in the scorecard (or a list of requests), as shown: without the city's
    instructions to whoever files one, in the language being built."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "category" and isinstance(item, str):
                value[key] = tr.data(category_label(item))
            else:
                localize_categories(item, tr)
    elif isinstance(value, list):
        for item in value:
            localize_categories(item, tr)


# ---- Build -----------------------------------------------------------------

def language_prefix(lang: str) -> str:
    """Where a language's pages are: "" for English, "/es" for Spanish."""
    return "" if lang == "en" else f"/{lang}"


def languages(config: dict) -> list[str]:
    """The languages a town's site is built in ([site] languages): English, then any others."""
    langs = config["site"].get("languages", ["en"])
    unknown = [lang for lang in langs if lang not in i18n.LANGUAGES]
    if not langs or langs[0] != "en" or unknown or len(set(langs)) != len(langs):
        raise SystemExit(f"[site] languages in config/{config['slug']}.toml must start with \"en\", list each language once, "
                         f"and use only {', '.join(i18n.LANGUAGES)}" + (f" (not {', '.join(unknown)})" if unknown else "") + ".")
    return langs


PREVIEW_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def preview_config(config: dict, domain: str) -> dict:
    """The config for a preview of the town's site at another address (build()'s preview): its pages name that
    address as their own, ask search engines not to list them, and count no page views."""
    if not PREVIEW_HOST.fullmatch(domain):
        raise SystemExit(f"{domain!r} isn't a hostname to build a preview for (like preview-town-st.example.org).")
    own = config["site"]["domain"].lower()
    if domain in (own, "www." + own):
        raise SystemExit(f"{domain} is the town's own address: a preview is built for another one.")
    config = {**config, "site": {**config["site"], "domain": domain}, "preview": True}
    config.pop("analytics", None)
    return config


def rendered(f):
    """A filter that Jinja doesn't run as a template compiles: given only constants, Jinja runs a filter then and
    keeps what it gave in the compiled template (nodes.Filter.as_const), unless it's given the render's context."""
    @functools.wraps(f)
    def filter_(_context, *args, **kwargs):
        return f(*args, **kwargs)
    return pass_context(filter_)


class MemoryBytecodeCache(BytecodeCache):
    """Compiled templates, kept in memory for one build."""

    def __init__(self):
        self.compiled: dict[str, bytes] = {}

    def load_bytecode(self, bucket) -> None:
        if bucket.key in self.compiled:
            bucket.bytecode_from_string(self.compiled[bucket.key])

    def dump_bytecode(self, bucket) -> None:
        self.compiled[bucket.key] = bucket.bytecode_to_string()


@dataclasses.dataclass
class Shared:
    """What a town's languages share in one build, worked out from the English once rather than for each language:
    the glossary terms found in each meeting (glossary_for()), the templates compiled (page_environment()), the
    addresses in each document's text (mentions.find()), and the summaries, each read once (summarize.Records; None:
    each language's meetings read their own)."""
    glossary_matches: dict = dataclasses.field(default_factory=dict)
    templates: MemoryBytecodeCache = dataclasses.field(default_factory=MemoryBytecodeCache)
    addresses: dict = dataclasses.field(default_factory=dict)
    records: summarize.Records | None = None


def build(town: str, out_dir: Path, data_dir: Path = DATA_DIR, now: datetime | None = None,
          town_static: Path = TOWN_STATIC_DIR, missing: dict | None = None, share_cards: bool = False,
          problems: list | None = None, preview: str | None = None) -> dict[str, str | None]:
    """Render every page in each of the town's languages, and write supporting files. Returns the page URLs built,
    each with the day it last changed (for the sitemap) or None.

    English pages are at the site's root; another language's are under /<language>/
    (/es/meetings/), with the same data. Files that aren't pages (static files, downloads,
    saved PDFs, the feed) are written once, with the English. missing, if given, gets each
    other language's town texts that have no translation in the config's [strings.<language>]:
    {"config": the config's own text, "data": names from the city's data}. share_cards draws each recent
    meeting's card for social media (pipeline/share_cards.py), which needs Playwright. problems, if given, gets
    the town's [[meetings.corrections]] not shown, each a sentence (load_meetings()'s correction_problems).

    preview, if given, is a hostname other than the town's own to build the site for, to look at a change before
    it's released: every page is marked noindex, robots.txt turns crawlers away, and no page views are counted
    (preview_config())."""
    config = load_config(town)
    if preview:
        config = preview_config(config, preview)
    # The 311 files a town keeps in its bucket, not git (pipeline/bucket_data.py), when they're not here.
    bucket_data.pull(config, data_dir)
    built_at = now or datetime.now(ZoneInfo(config["site"]["timezone"]))
    langs = languages(config)
    urls, redirects, search_records = {}, {}, []
    shared = Shared(records=summarize.Records(data_dir))
    for lang in langs:
        tr = TownStrings(config, lang, translate.drafts(data_dir, lang))
        with i18n.use(lang, town_kind(config, data_dir)):
            urls.update(build_language(config, lang, langs, out_dir, data_dir, built_at, town_static, tr, share_cards, redirects,
                                       problems if lang == "en" else None, search_records, shared))
        if missing is not None and (tr.missing or tr.missing_data or tr.drafted):
            missing[lang] = {"config": sorted(tr.missing), "data": sorted(tr.missing_data), "drafted": sorted(tr.drafted)}
    write_support_files(out_dir, config["site"], f"https://{config['site']['domain']}", urls, redirects,
                        preview=bool(preview))
    if not preview:
        write_llms_txt(out_dir, config, langs)
    # The site's search, from every language's pages and decisions (pipeline/search_index.py).
    site_search.write(out_dir, search_records)
    return urls


def build_language(config: dict, lang: str, langs: list[str], out_dir: Path, data_dir: Path, built_at: datetime,
                   town_static: Path, tr: TownStrings, share_cards: bool = False,
                   redirects: dict[str, str] | None = None, problems: list | None = None,
                   search_records: list[dict] | None = None, shared: Shared | None = None) -> dict[str, str | None]:
    """One language's pages, and with English the files every language shares. redirects, if given,
    gets each moved page's address, to the address it sends readers to (write_support_files). problems, if
    given, gets the corrections not shown. search_records, if given, gets each decision, for the site's search
    (pipeline/search_index.py). shared: what the town's languages share in this build (Shared).

    What the pages share is gathered first (LanguagePages); then each page type is written by a function of
    its own (section_pages, meeting_pages, ...), and each kind of file the pages link (feed_files, ...)."""
    town = config["slug"]
    english = lang == "en"
    prefix = language_prefix(lang)
    english_config = config
    shared = shared or Shared()
    if not english:
        config = localize_config(config, tr)
    site = config["site"]
    state = states.for_town(config)
    require_state_sources(config, state)
    base_url = f"https://{site['domain']}"
    # The town's glossary in this language (pipeline/glossary.py): its page, and the terms on meeting pages.
    terms = glossary.shown(config, lang, tr)
    meetings = language_meetings(english_config, config, tr, terms, data_dir, built_at, shared)
    if problems is not None:
        problems.extend(meetings["correction_problems"])
    # A section folder is built only for a town that lists the section in its
    # config, and data for a section the town doesn't list is left out.
    built_folders = {s["slug"] for s in config["sections"]} | SHARED_FOLDERS
    links = meeting_links(config)
    if "governing_body" not in config.get("meetings", {}):
        # The default name, as the town's config would have been translated.
        links["governing_body"] = tr.board(links["governing_body"])
    # Agendas and minutes: saved and searchable, or (for a town with a calendar only) not yet.
    documents = "meetings" in config and links["documents"]
    # What the street lookup covers, as a phrase: "agenda items, building permits, and 311 requests".
    # A town with none of these sources has no street lookup.
    street_sources = list_text((([_("agenda items")] if documents else []) + ([_("building permits")] if "permits" in config else [])
                                + ([_("311 requests")] if "seeclickfix" in config else [])))
    if not street_sources:
        built_folders.discard("streets")
    figures = section_figures(config, state, data_dir, built_folders, tr)

    out_static = out_dir / "static"
    if english:
        copy_static(config, out_dir, town_static)
    env = page_environment(config, lang, state, out_static, data_dir, built_at,
                           english_config.get("meetings", {}).get("governing_body", "City Council"), shared.templates)
    # An agenda item's "continued from" date, linked to the board's meeting that day (pipeline/continued.py).
    env.globals["continued_from"] = continued.linker(meetings["all"])

    sections = config["sections"]
    permits_path = data_dir / "permits" / "permits.json"
    permits = json.loads(permits_path.read_text(encoding="utf-8")) if "permits" in config and permits_path.exists() else None
    streets = street_lookup(config, meetings["all"], permits, data_dir, built_at, prefix, tr,
                            feeds="streets" in built_folders and documents, addresses=shared.addresses)
    # Who represents you: the Officials page, and its ward map's shapes.
    officials = (officials_page(config, data_dir, meetings["boards"], built_at, tr) if "officials" in built_folders
                 else OfficialsPage())
    # The search's answers (pipeline/search_answers.py): the streets, boards and officials a search can name.
    answers_url = write_search_answers(out_dir, lang, built_at, streets=streets.index if "streets" in built_folders else None,
                                       boards=meetings["boards"] if "meetings" in config else None,
                                       officials=officials.officials)
    summary_models, translation_models = models_named(config, langs, meetings, data_dir, terms)
    common = dict(glossary=glossary.sorted_for_page(terms), config=config, summary_models=summary_models, translation_models=translation_models, site=site, town=config["town"], state=state, state_housing=figures["state_housing"], sections=sections, share_image=share_image(out_static, town, base_url), search_page=SEARCH_PAGE, wards=ward_source(config),
                  areas=officials_mod.areas(config),
                  # 311 requests placed in wards, precincts or districts; a town with none has no precincts_file.
                  has_areas=source_311.has_areas(config),
                  # Where the 311 requests come from, and what it records (acknowledged times, map points, links).
                  source_311=source_311.describe(config),
                  meeting_links=links, officials=officials.officials, wards_url=officials.wards_url,
                  # Council districts beside the wards ([officials.districts]): their map file, and their source.
                  districts_url=officials.districts_url, district_source=fetch_districts.settings(config),
                  # The address box's file, its ranges' year, and its page, which the street lookup links.
                  addresses=officials.addresses and {"year": officials.addresses["year"], "url": officials.addresses_url, "page": f"{prefix}/officials/"},
                  streets_url=streets.url, answers_url=answers_url, street_sources=street_sources, street_example=example_street(streets.index), permits=permits, data_status=freshness.check(config, data_dir, built_at, shared.records),
                  not_covered=absences.not_covered(config, state), digest_signup=digest.signup(config),
                  # The For reporters page, which the footer links where the town has it.
                  reporters_url=reporters.URL if "meetings" in config and documents and reporters.shown(config) else None,
                  # Address alerts' follow form, on the street lookup's English pages for now (worker/alerts.js).
                  alerts=documents and mentions_mod.alerts(config),
                  built_at=built_at, meetings=meetings, scorecard=figures["scorecard"], schools=figures["schools"], budget=figures["budget"], tax_bill=figures["tax_bill"], housing=figures["housing"],
                  headline=headline_numbers(config, data_dir, figures["scorecard"]), map_points=map_points(figures["scorecard"]),
                  site_nav=lambda url: site_nav(url, sections, street_sources, documents),
                  # This language's feed and calendar file, which localize_links leaves as they are (they're files).
                  feed_url=f"{prefix}/feed.xml", calendar_url=f"{prefix}/meetings/calendar.ics")
    pages = LanguagePages(config=config, lang=lang, langs=langs, out_dir=out_dir, data_dir=data_dir, built_at=built_at, env=env,
                          common=common, terms=terms, built_folders=built_folders, documents=documents, redirects=redirects)

    # The pages, in the order the sitemap lists them.
    section_pages(pages)
    if "meetings" in built_folders:
        past_year_pages(pages)
        if documents:
            decisions_year_pages(pages)
    if documents:
        moved_pages(pages)
    if english and share_cards and "meetings" in config:
        share_card_images(pages, town_static)
    if "meetings" in config:
        meeting_pages(pages, search_records)
        board_pages(pages)
        # Each item number's page: the meetings that took it up (pipeline/threads.py).
        if documents:
            threads.render(pages, pages.meetings["threads"])
        if documents and reporters.shown(config):
            reporters.page(pages)
    issues = digest_pages(pages) if english and "meetings" in config else []
    if "meetings" in config and common["digest_signup"]:
        digest_answer_pages(pages)
    if english and common["alerts"]:
        alert_pages(pages)
    if figures["scorecard"]:
        ward_pages(pages)
        category_pages(pages)

    # The files the pages link: each language's feed, calendar and street lookup's file; and with the
    # English, the downloads and maps every language's pages link. Written after the pages, which read
    # nothing from out_dir but its static files (copy_static).
    feed_files(pages)
    street_files(pages, streets)
    if english:
        if "meetings" in config:
            meeting_downloads(pages, issues)
        data_downloads(pages)
        officials_files(pages, officials)
    return pages.urls


def require_state_sources(config: dict, state) -> None:
    """Stops the build when a section the town lists needs its state's source and templates, and they aren't there."""
    for section in config["sections"]:
        kind = states.SECTIONS.get(section["slug"])
        if kind and not (state.source(kind, config) and (STATES_DIR / state.templates / f"{section['slug']}.html").exists()):
            raise SystemExit(f"The {section['slug']} section needs {state.name}'s {states.KINDS[kind].lower()}: "
                             f"a source in pipeline/states/{state.templates}/, its table in config/{config['slug']}.toml, "
                             f"and site/states/{state.templates}/{section['slug']}.html.")


def language_meetings(english_config: dict, config: dict, tr: TownStrings, terms: list[dict], data_dir: Path,
                      built_at: datetime, shared: Shared | None = None) -> dict:
    """The meetings (load_meetings()) as this language's pages show them: each with its page's name and its
    board's name in this language, the home page's, and why a meeting's minutes, agenda or summary isn't here.
    config is the town's config in this language; english_config, in English, names the main boards and the
    members roll calls are checked against."""
    # The town's main boards, in English, for the home page.
    main = main_boards(english_config)
    # The members roll calls are checked against, by their body's English name, where the town shows its votes.
    vote_members = (lambda body: votes.members_for(english_config, body)) if votes.show(english_config) else None
    meetings = load_meetings(data_dir, built_at.date(), config.get("summaries", {}).get("model"), terms,
                             config.get("meetings", {}).get("corrections", []),
                             config.get("summaries", {}).get("withheld", []), config["town"]["name"], vote_members,
                             translate.asked_how(english_config), (shared or Shared()).glossary_matches,
                             (shared or Shared()).records, listings_for(english_config))
    # A board's name alone in this language, for its pages' titles (the pages show its English name too),
    # unless another board's is the same: then with its English name after it, as elsewhere.
    alone = defaultdict(set)
    for m in meetings["all"]:
        alone[tr.data(m["body"])].add(m["body_slug"])
    board_name = lambda name: tr.data(name) if len(alone[tr.data(name)]) == 1 else tr.board(name)
    for m in meetings["all"]:
        # Its page's own name: the board's name (board_name), and the kind of meeting, where the listing's
        # name says (pipeline/meeting_names.py).
        m["board_name"] = board_name(m["body"])
        m["kind"] = meeting_names.kind(m["title"], m["body"], m["special"])
        m["title_says_more"] = meeting_names.says_more(m["title"], m["body"], config["town"]["name"])
        m["body"] = tr.board(m["body"])
        # How its agenda says to comment in writing or remotely, without a deadline already past (pipeline/written_comment.py).
        comment = (m["preview"] or {}).get("comment")
        m["written_comment"] = written_comment.for_page(comment, built_at, config["site"]["timezone"])
        m["comment_deadline_passed"] = written_comment.passed(comment, built_at, config["site"]["timezone"])
    for b in meetings["boards"]:
        b["board_name"] = board_name(b["name"])
        b["name"] = tr.board(b["name"])
    # Each decision's item at other meetings, and each item number's page (pipeline/threads.py).
    meetings["threads"] = threads.attach(meetings["all"], config["town"]["name"],
                                         english_config.get("meetings", {}).get("item_number"),
                                         pages_built=bool(meeting_links(config)["documents"]))
    # Where the row's decision sends its item next, as the minutes say it (pipeline/next_step.py).
    next_step.attach(meetings["all"])
    meetings["home"] = home_meetings(meetings["this_week"], main)
    # Why a meeting's minutes, agenda or summary isn't here, and whether the calendar is behind.
    absences.annotate(meetings, config, built_at.date())
    # "What happened": the meetings held lately with a summary from their minutes or recording, and the others
    # (after annotate: whether a meeting's minutes are still to come is its minutes_gap).
    meetings["happened"] = home_happened.what_happened(meetings["past"], built_at.date(), main,
                                                       minutes=bool(meeting_links(config)["documents"]))
    meetings["calendar_behind"] = absences.calendar_behind(config, meetings["status"], built_at, browser_checks.load_checks(data_dir))
    return meetings


def section_figures(config: dict, state, data_dir: Path, built_folders: set[str], tr: TownStrings) -> dict:
    """The figures the town's sections show, each None for a section the town doesn't list or a file it doesn't
    have: the 311 scorecard (its categories in this language), schools, the budget and tax bill, and housing;
    and state_housing, the parts of housing from the town's state's own sources (pipeline/states/)."""
    def section_data(slug: str, path: str) -> dict | None:
        file = data_dir / path
        return json.loads(file.read_text(encoding="utf-8")) if slug in built_folders and file.exists() else None

    scorecard = section_data("311", "311/scorecard.json")
    localize_categories(scorecard, tr)
    housing = section_data("housing", "housing/housing.json")
    # Housing figures from the town's state's own sources, shown only for a town that has them.
    state_housing = state.housing_parts(config)
    if housing and state.housing_module():
        for key in state.housing_module().keys:
            housing[key] = housing.get(key) if key in state_housing else None
    return {"scorecard": scorecard, "schools": section_data("schools", "schools/schools.json"),
            "budget": section_data("budget", "finance/budget.json"), "tax_bill": section_data("budget", "finance/tax_bill.json"),
            "housing": housing, "state_housing": state_housing}


def copy_static(config: dict, out_dir: Path, town_static: Path) -> None:
    """Starts the site afresh with the engine's static files, then the town's own on top (its share image, or
    its own icon), and the town's colors added to the stylesheet. Once, with the English pages."""
    out_static = out_dir / "static"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(STATIC_DIR, out_static)
    if town_static.is_dir():
        shutil.copytree(town_static, out_static, dirs_exist_ok=True)
    # Crawlers and old browsers ask for /favicon.ico whatever the page links.
    shutil.copy(out_static / "favicon.ico", out_dir / "favicon.ico")
    if config["site"].get("colors"):
        palette = "\n".join(f"  --{name.replace('_', '-')}: {value};" for name, value in colors(config).items())
        with (out_static / "css" / "site.css").open("a", encoding="utf-8") as f:
            f.write(f"\n/* {config['site']['name']} colors, from [site.colors] in config/{config['slug']}.toml. */\n:root {{\n{palette}\n}}\n")
    version_static_urls(out_static / "css" / "site.css", out_static)


def page_environment(config: dict, lang: str, state, out_static: Path, data_dir: Path, built_at: datetime,
                     governing_body: str = "City Council", bytecode_cache: BytecodeCache | None = None) -> Environment:
    """The templates, with the filters and helpers the pages use, for one language's pages. config is the
    town's config in that language. bytecode_cache, if given, keeps each template compiled for the other
    languages' environments (Shared.templates): they differ in their filters and globals, not in how a template
    compiles, since no filter of the engine's runs as a template compiles (rendered())."""
    site = config["site"]
    base_url = f"https://{site['domain']}"
    prefix = language_prefix(lang)
    env = Environment(
        loader=FileSystemLoader([SITE_DIR / "templates", PAGES_DIR, STATES_DIR]),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        # The site's wording, translated for a language other than English (pipeline/i18n.py).
        extensions=["jinja2.ext.i18n"],
        bytecode_cache=bytecode_cache,
    )
    env.install_gettext_callables(i18n.gettext, i18n.ngettext, newstyle=True,
                                  pgettext=i18n.pgettext, npgettext=i18n.npgettext)
    # A {% trans %} block's lines are joined with single spaces, as the browser shows them.
    env.policies["ext.i18n.trimmed"] = True
    env.filters.update(date=format_date, time=format_time, filesize=format_bytes, timestamp=format_timestamp,
                       duration=format_duration, runtime=format_length, number=format_number, money=format_money, month=format_month, month_long=format_month_long,
                       markdown=full_text_markdown, duration_cell=format_duration_cell,
                       street=lambda a: short_address(a, config["town"]["name"]),
                       model_name=model_name, capitalize_first=capitalize_first,
                       school_year=school_year, money_bold=emphasize_money, decision=decision_text,
                       recommendation=lambda t: decision_text(tidy_recommendation(t, governing_body)))
    env.globals["english_attr"] = english_attr
    # A decision's text and the vote count it ends with, for the count to be said beside it (macros.html decision_rows).
    env.globals["split_tally"] = split_tally
    env.globals["without_outcome_verb"] = without_outcome_verb
    env.globals["main_and_routine"] = main_and_routine
    env.globals["key_decisions"] = key_decisions
    # A list in a sentence ("a, b, and c") of items that may be markup, such as links (home_happened.html).
    env.globals["list_text"] = lambda items: home_happened.list_markup(items, list_text)
    env.globals["place_taken"] = place_taken
    env.globals["meeting_name"] = digest.meeting_name
    env.globals["short_place"] = digest.short_place
    env.globals["final_and_put_off"] = final_and_put_off
    env.globals["adds_to"] = adds_to
    env.globals["discussion_parts"] = discussion_parts
    env.globals["decision_topics"] = summarize.TOPICS
    env.globals["agenda_groups"] = agenda_groups
    env.globals["consent_rows"] = consent.rows
    env.globals["latest_change"] = changes.latest
    # A recommendation's text without its standard opening, which names the governing body in English.
    env.globals["tidy_recommendation"] = lambda text: tidy_recommendation(text, governing_body)
    env.globals["how_checked"] = factcheck.how_checked
    env.globals["names_town"] = lambda name: names_town(name, config["town"]["name"])
    # The page a meeting source's table links as who posts its meetings ("drive" -> its page_url, else its first
    # board's folder): MeetingSource.page(), so a table may leave out a page its source can do without.
    env.globals["source_page"] = lambda source: meeting_sources.BY_SOURCE[source].page(
        config[meeting_sources.table_of(source)])
    env.filters["english"] = in_english
    # Text for a search result's description: one line, plain, at most limit characters (clip).
    env.filters["fit"] = lambda text, limit: clip(structured.plain(text), limit)
    # A label saved in a state's data in English (a budget function, a type of parcel), as shown.
    env.globals["data_label"] = i18n.label
    # Versioned asset URLs, so a browser never pairs new pages with an old cached stylesheet.
    css_version = content_version(out_static / "css" / "site.css")
    def versioned(path: str) -> str:
        """'/static/js/map.js' -> '/static/js/map.js?v=<hash>'."""
        return f"{path}?v={content_version(out_static / path.removeprefix('/static/'))}"
    env.filters["versioned"] = versioned
    env.globals["report_link"] = lambda page_url, what: report_link(site, base_url + prefix, page_url, what)
    # A state's own template (site/states/<state>/<name>); a part a state doesn't have is included with "ignore missing".
    env.globals["state_template"] = lambda name: f"{state.templates}/{name}"
    # And the helpers its pages use.
    state_pages = state.pages_module()
    if state_pages:
        env.globals.update(state_pages.TEMPLATE_GLOBALS)
    # Saved agenda and minutes PDFs: in the site itself, or in the town's bucket (see pipeline/documents.py).
    env.globals["document_url"] = open_documents(config, data_dir).url
    # Whether a board gets the line saying no recording of its recent meetings was found (pipeline/recording_line.py).
    env.globals["no_recording_found"] = recording_line.checker(config, data_dir, built_at.date())
    # A decision's page in its minutes (macros.html cite), said in this language.
    env.globals["page_link"] = lambda doc, d, site_url="": page_link(doc, d, env.globals["document_url"], site_url)
    env.globals["roll_call_link"] = lambda doc, v: roll_call_link(doc, v, env.globals["document_url"])
    env.globals["page_lang"] = lang
    env.globals.update(group_by=group_by, today=built_at.date().isoformat(), css_version=css_version, export_version=EXPORT_VERSION,
                       changes_version=change_feed.CHANGES_VERSION, changes_days=change_feed.CHANGES_DAYS,
                       change=lambda diff, since: change_text(diff, "", since))
    # Structured data for search engines (pipeline/structured.py); site_url is this language's home, without its slash.
    site_url = base_url + prefix
    env.globals.update(
        structured=structured.script, breadcrumbs=structured.breadcrumbs, site_url=site_url,
        website=lambda: structured.website(site, site_url + "/", lang),
        event=lambda m, url, name, description: structured.event(m, url, name, description, config["town"], site["timezone"]),
        dataset=lambda name, description, url, files, **kw: structured.dataset(
            name, description, url, [base_url + f for f in files], site, config["town"], base_url + "/", **kw),
        seeclickfix_license=structured.SEECLICKFIX,
        # The 311 downloads' license: SeeClickFix's, or the portal's when its table names it.
        license_311=structured.SEECLICKFIX if "seeclickfix" in config else source_311.settings(config).get("license_url"))
    # Each filter of the engine's runs as a page is rendered, never as its template compiles: the compiled templates
    # are shared by the town's languages (Shared.templates), and a filter given a constant ("2026-09-27" | date) says it
    # in the language rendered.
    for name, f in list(env.filters.items()):
        if name not in DEFAULT_FILTERS:
            env.filters[name] = rendered(f)
    return env


class StreetLookup(NamedTuple):
    """The street lookup's data (street_index()): as written to streets.json and its address with the file's
    version; and the addresses on agendas and minutes (pipeline/mentions.py), with each street's and address's
    feed, if any."""
    index: dict
    json: str
    url: str
    found: list[dict]
    feeds: dict


def street_lookup(config: dict, meetings: list[dict], permits: dict | None, data_dir: Path, built_at: datetime,
                  prefix: str, tr: TownStrings, feeds: bool, addresses: dict | None = None) -> StreetLookup:
    """The street lookup, from the meetings, the building permits, and the 311 requests, for the pages of the
    language at prefix. feeds: whether the streets and addresses on agendas and minutes have feeds. addresses, if
    given, keeps the addresses found in each document's text for the town's other languages (mentions.find())."""
    requests_path = data_dir / "311" / "requests.json"
    requests_311 = list(json.loads(requests_path.read_text(encoding="utf-8")).values()) if "seeclickfix" in config and requests_path.exists() else []
    # Which requests are shown only to the block is decided on the city's English category names, before they're translated.
    sensitive_categories = config.get("seeclickfix", {}).get("sensitive_categories", [])
    for r in requests_311:
        r["sensitive"] = sensitive(r["category"], sensitive_categories)
    localize_categories(requests_311, tr)
    # The addresses on agendas and minutes (pipeline/mentions.py), for the street lookup and its feeds, which
    # are in English: their lines are the documents' own.
    found = mentions_mod.new(mentions_mod.find(meetings, config["town"], doc_text, addresses))
    streets = street_index(meetings, (permits or {}).get("permits", []), requests_311, built_at.date(), config["town"], prefix,
                           sensitive_categories=sensitive_categories, found=found)
    street_feeds = mentions_mod.write_feeds(None, found, config, f"https://{config['site']['domain']}") if feeds else {}
    for key, feed in street_feeds.items():
        streets["streets"][key].update(feed)
    streets_json = json.dumps(streets, ensure_ascii=False, separators=(",", ":"))
    streets_url = f"{prefix}/streets/streets.json?v={hashlib.sha256(streets_json.encode()).hexdigest()[:10]}"
    return StreetLookup(streets, streets_json, streets_url, found, street_feeds)


class OfficialsPage(NamedTuple):
    """The Officials page's data (officials_mod.load()); its ward map's shapes, as written to wards.json and
    its address with the file's version; the same for its council districts' shapes (districts.json), for a
    town with districts beside its wards; and for its address box's street ranges. Each None where the town
    has none."""
    officials: dict | None = None
    wards_json: str | None = None
    wards_url: str | None = None
    addresses: dict | None = None
    addresses_json: str | None = None
    addresses_url: str | None = None
    districts_json: str | None = None
    districts_url: str | None = None


def officials_page(config: dict, data_dir: Path, boards: list[dict], built_at: datetime, tr: TownStrings) -> OfficialsPage:
    """Who represents you: the Officials page in this language, each body linking its board's page, with its
    ward map's shapes and its address box's street ranges."""
    officials = officials_mod.load(config, data_dir, {b["name_en"]: b["url"] for b in boards}, built_at.date())
    localize_officials(officials, tr)
    wards_json = wards_url = addresses_json = addresses_url = None
    ward_shapes = officials_mod.map_data(data_dir, config)
    if ward_shapes:
        wards_json = json.dumps(ward_shapes, separators=(",", ":"))
        wards_url = f"/officials/wards.json?v={hashlib.sha256(wards_json.encode()).hexdigest()[:10]}"
    # The council districts' shapes, for the map to name a point's district with its ward: only with the ward map.
    district_shapes = officials_mod.district_map_data(data_dir, config) if ward_shapes else []
    districts_json = districts_url = None
    if district_shapes:
        districts_json = json.dumps(district_shapes, separators=(",", ":"))
        districts_url = f"/officials/districts.json?v={hashlib.sha256(districts_json.encode()).hexdigest()[:10]}"
    # The address box's street ranges, each with its ward (pipeline/fetch_addresses.py): only for a
    # town with ward seats, and only when they were made with the town's ward file (and district file).
    addresses = fetch_addresses.load(data_dir, config) if officials["wards"] and not officials["at_large"] else None
    if addresses:
        addresses_json = json.dumps(fetch_addresses.page_data(addresses), ensure_ascii=False, separators=(",", ":"))
        addresses_url = f"/officials/addresses.json?v={hashlib.sha256(addresses_json.encode()).hexdigest()[:10]}"
    return OfficialsPage(officials, wards_json, wards_url, addresses, addresses_json, addresses_url,
                         districts_json, districts_url)


def write_search_answers(out_dir: Path, lang: str, built_at: datetime, streets: dict | None, boards: list[dict] | None,
                         officials: dict | None) -> str:
    """Writes the search's answers for one language's pages (pipeline/search_answers.py): the streets, boards
    and officials a search can name, each None where the site has none. Returns the file's address, with its version."""
    prefix = language_prefix(lang)
    answers_json = json.dumps(search_answers.answers(lang, prefix, built_at.date().isoformat(), streets=streets,
                                                     boards=boards, officials=officials),
                              ensure_ascii=False, separators=(",", ":"))
    (out_dir / prefix.lstrip("/") / "search").mkdir(parents=True, exist_ok=True)
    (out_dir / prefix.lstrip("/") / "search" / "answers.json").write_text(answers_json, encoding="utf-8")
    return f"{prefix}/search/answers.json?v={hashlib.sha256(answers_json.encode()).hexdigest()[:10]}"


def models_named(config: dict, langs: list[str], meetings: dict, data_dir: Path, terms: list[dict]) -> tuple[list[str], list[str]]:
    """The models the About page names: those that wrote the summaries shown, and those that translated them."""
    shown = [(kind, m[doc_key], m[record_key]) for m in meetings["all"]
             for kind, doc_key, record_key in (("agenda", "agenda", "preview"), ("minutes", "minutes_doc", "minutes_summary"))
             if m[record_key]]
    summary_models = models_shown(config.get("summaries", {}).get("model"), [r for _, _, r in shown])
    translation_models = models_shown(translate.settings(config)["model"], [
        t for other in langs if other != "en" for kind, doc, record in shown
        for t in [translate.shown(data_dir, other, doc["sha256"], record, kind, terms)] if t])
    return summary_models, translation_models


def share_image(out_static: Path, town: str, base_url: str) -> str | None:
    """The address of the town's image for link previews, if it has one: versioned, so sites that cache link
    previews pick up a redrawn image."""
    path = out_static / "share" / f"{town}.png"
    return f"{base_url}/static/share/{town}.png?v={hashlib.sha256(path.read_bytes()).hexdigest()[:10]}" if path.exists() else None


def ward_source(config: dict) -> dict:
    """Where the ward boundaries come from, named on the 311 pages and the About page: from [seeclickfix]
    or, for a town with only the Officials page's ward map, [officials]. (A town whose areas are voting
    precincts or districts, [town] areas, calls them so on its pages.) The defaults are MassGIS's, which
    covers every Massachusetts municipality."""
    sc = config.get("seeclickfix") or config.get("officials", {})
    return {"publisher": sc.get("wards_publisher", "MassGIS"), "year": sc.get("wards_year", 2022),
            "url": sc.get("wards_url", "https://gis.data.mass.gov/maps/aec5130790814ace94438d3bcf23cf9a")}


@dataclasses.dataclass
class LanguagePages:
    """One language's pages: what they share, and where they go. render() writes a page; each page type is
    a function below that takes one (section_pages, meeting_pages, ...), as build_language calls them.
    config is the town's config in this language; common, what every page's template is given; urls gets
    each page's address, with the day it last changed (for the sitemap) or None; redirects, if given, each
    moved page's address, to the address it sends readers to."""
    config: dict
    lang: str
    langs: list[str]
    out_dir: Path
    data_dir: Path
    built_at: datetime
    env: Environment
    common: dict
    terms: list[dict]
    built_folders: set[str]
    documents: bool
    redirects: dict[str, str] | None = None
    urls: dict[str, str | None] = dataclasses.field(default_factory=dict)
    english: bool = dataclasses.field(init=False)
    prefix: str = dataclasses.field(init=False)
    base_url: str = dataclasses.field(init=False)
    today: date = dataclasses.field(init=False)
    meetings: dict = dataclasses.field(init=False)
    changed: dict[int, str] = dataclasses.field(init=False)

    def __post_init__(self) -> None:
        self.english = self.lang == "en"
        self.prefix = language_prefix(self.lang)
        self.base_url = f"https://{self.config['site']['domain']}"
        self.today = self.built_at.date()
        self.meetings = self.common["meetings"]
        # The day each meeting's page last changed (meeting_lastmod); a board's and a list's is their newest meeting's.
        self.changed = {id(m): meeting_lastmod(m, self.today) for m in self.meetings["all"]}

    def render(self, template: str, url: str, canonical: str | None = None, lastmod: str | None = None, **context) -> None:
        """Render a page. url is its English address (/meetings/); another language's is under its prefix.
        lastmod is the day it last changed, for the sitemap. A page that shows another's content
        (canonical, its address) is kept out of the sitemap."""
        prefix, base_url, langs, common = self.prefix, self.base_url, self.langs, self.common
        site = self.config["site"]
        section_slug = url.strip("/").split("/")[0] or None
        section = next((s for s in self.config["sections"] if s["slug"] == section_slug), None)
        # The same page in each of the site's languages, for hreflang links and the language switch.
        versions = [{"lang": code, "name": i18n.LANGUAGES[code], "path": language_prefix(code) + url}
                    for code in langs] if len(langs) > 1 and (section_slug not in ENGLISH_ONLY_FOLDERS or url in EVERY_LANGUAGE_PAGES) else []
        for v in versions:
            v["url"] = base_url + v["path"]
        # What the site's search gets from the page (pipeline/search_index.py): whether it's in the index, its kind,
        # and for a page other than a meeting's, where it sits in the menu ("Data › Budget & taxes"); for a meeting's,
        # when it is, to list meetings by, and whether it's upcoming, as the meetings page says.
        searchable = site_search.searchable(url, template, UNLISTED_PAGES)
        crumb = sort = when = None
        if searchable and template == "meeting.html":
            m = context["meeting"]
            sort = site_search.sort_key(m)
            when = "upcoming" if m["date"] >= self.today.isoformat() else "past"
        elif searchable:
            nav = common["site_nav"](url)
            crumb = " › ".join([label for _href, label, current in nav["menu"] if current][:1]
                               + [label for _href, label, current in nav["tabs"] if current])
        html = self.env.get_template(template).render(
            **common, **context, section=section, page_url=url, canonical_url=base_url + prefix + (canonical or url),
            searchable=searchable, search_kind="meeting" if template == "meeting.html" else "page", search_crumb=crumb,
            search_sort=sort, search_when=when,
            # Each term's first use on the page, linked to the glossary's page; a meeting's page links the terms it uses.
            gloss=glossary.Linker(context["meeting"]["glossary"] if "meeting" in context else self.terms, self.lang),
            behind=absences.section_behind(common["data_status"], section_slug, page_meetings(template, context),
                                           self.config.get("town", {}).get("name", "")),
            moved_to=prefix + canonical if canonical else None,
            lang=self.lang, versions=versions,
        )
        html = gather_notes(html)
        html = mark_new_tab_links(html, {site["domain"], "www." + site["domain"]})
        if prefix:
            html = localize_links(html, prefix)
        dest = self.out_dir / (prefix + url).lstrip("/")
        if url.endswith("/"):
            dest = dest / "index.html"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(html, encoding="utf-8")
        if url not in UNLISTED_PAGES and not canonical:
            self.urls[prefix + url] = lastmod
        if template == "moved.html" and self.redirects is not None:
            self.redirects[prefix + url] = prefix + canonical


# Pages of the site's own folders whose content changes every day: the week ahead, the 311 numbers.
# Each other page has no date in the sitemap: what's on it (an explanation, yearly figures) can't say when it
# changed, except the lists of meetings, which change with their newest meeting.
DAILY_PAGES = {"/", "/meetings/", "/311/", "/311/repeat-locations/"}
MEETING_LISTS = {"/meetings/past/", "/meetings/boards/", "/meetings/decisions/"}
# The past meetings page, which keeps the meetings of the last PAST_MONTHS months (this one and those before it);
# each earlier year's are on a page of their own (/meetings/past/2025/, past_year_pages), so the page stays about a
# year long however many years of meetings the town has, and a year's page stops changing once its meetings do.
PAST_PAGE = "meetings/past/index.html"
PAST_MONTHS = 12
# The decisions page: the decisions of the same months as the past meetings page, by month, and each earlier year's on
# a page of its own (/meetings/decisions/2025/, decisions_year_pages), for a town that collects agendas and minutes.
DECISIONS_PAGE = "meetings/decisions/index.html"
DECISIONS_URL = "/meetings/decisions/"


def recorded_decisions(meetings: list[dict]) -> list[dict]:
    """The meetings whose minutes record decisions or recommendations, in their order. Minutes that turned out to
    be another document (an agenda filed as minutes) record none."""
    return [m for m in meetings if m["decisions"]["decided"] or m["decisions"]["recommended"]]


def add_months(month: str, n: int) -> str:
    """The first day (YYYY-MM-01) of the month n months after the one a date (YYYY-MM-DD) is in."""
    months = int(month[:4]) * 12 + int(month[5:7]) - 1 + n
    return f"{months // 12:04d}-{months % 12 + 1:02d}-01"


def past_cutoff(today: date) -> str:
    """The first day (YYYY-MM-DD) of the earliest month the past meetings page keeps (PAST_MONTHS)."""
    return add_months(today.isoformat(), 1 - PAST_MONTHS)


def moved_off(month: str) -> str:
    """The day a month (YYYY-MM-DD, any day of it) moves from the past meetings page to its year's page."""
    return add_months(month, PAST_MONTHS)


def past_pages(meetings: dict, today: date) -> dict:
    """The past meetings, split between the main page and each earlier year's: {"recent": the main page's,
    "years": [(year, its meetings), ...]}, each newest first."""
    cutoff = past_cutoff(today)
    years: dict[str, list[dict]] = {}
    for m in meetings["past"]:
        if m["date"] < cutoff:
            years.setdefault(m["date"][:4], []).append(m)
    return {"recent": [m for m in meetings["past"] if m["date"] >= cutoff], "years": list(years.items())}


def past_context(split: dict, year: str | None) -> dict:
    """What the past meetings template shows on one of its pages: the main page (year None) or a year's.
    {"year", "meetings": the page's meetings, "decided": those that recorded decisions, "years": each earlier
    year with its months (YYYY-MM-01), newest first, for the links to their pages}."""
    shown = dict(split["years"]).get(year, []) if year else split["recent"]
    return {"year": year, "meetings": shown,
            "decided": recorded_decisions(shown),
            "years": [(y, [month for month, _items in group_by(items, "month")]) for y, items in split["years"]]}


def decision_entries(meetings: list[dict]) -> list[tuple[dict, object]]:
    """The decisions a list of meetings shows, as (meeting, decision), newest meeting first and each meeting's in
    its order: each meeting's final ones that matter (key_decisions). A committee's recommendations aren't final
    until the governing body votes, so they're left to the meeting's own page."""
    return [(m, d) for m in meetings for d in key_decisions(m)]


def decisions_context(split: dict, year: str | None) -> dict:
    """What the decisions template shows on one of its pages: the main page (year None) or an earlier year's, of
    the same months as the past meetings page's (past_pages). {"year", "months": [(month (YYYY-MM-01), its
    (meeting, decision) entries)] newest first, only those with any, "meetings": the page's meetings that recorded
    decisions, "years": each earlier year with decisions, newest first, for the links to their pages, "newest": the
    date of the newest meeting with decisions shown on the main page, and "waiting": how many meetings were held since
    it (on the main page; None on a year's)}."""
    shown = dict(split["years"]).get(year, []) if year else split["recent"]
    decided = recorded_decisions(shown)
    months = [(month, entries) for month, items in group_by(decided, "month")
              if (entries := decision_entries(items))]
    newest = months[0][1][0][0]["date"] if months and not year else None
    waiting = (sum(1 for m in shown if m["date"] > newest and m["status"] not in ("cancelled", "postponed")
                   and m.get("listed", True)) if newest else None)
    return {"year": year, "months": months, "meetings": decided, "newest": newest, "waiting": waiting,
            "years": [y for y, items in split["years"] if any(decision_entries(recorded_decisions(items)))]}


def section_pages(pages: LanguagePages) -> None:
    """Each page under site/pages/ the town has: a section's only where the town lists the section, the
    glossary where it has terms, and the 311 requests' repeat locations where their source records places."""
    today = pages.today.isoformat()
    newest = max(pages.changed.values(), default=None)
    for page_path in sorted(PAGES_DIR.rglob("*.html")):
        rel = page_path.relative_to(PAGES_DIR)
        if len(rel.parts) > 1 and rel.parts[0] not in pages.built_folders:
            continue
        if rel.as_posix() == GLOSSARY_PAGE and not pages.terms:
            continue
        if rel.as_posix() == REPEATS_PAGE and not (pages.common["source_311"] or {}).get("locations"):
            continue
        if rel.as_posix() == DECISIONS_PAGE and not pages.documents:
            continue
        url = url_for(rel)
        extra = ({"past": past_context(past_pages(pages.meetings, pages.today), None)} if rel.as_posix() == PAST_PAGE
                 else {"decisions": decisions_context(past_pages(pages.meetings, pages.today), None)}
                 if rel.as_posix() == DECISIONS_PAGE else {})
        pages.render(rel.as_posix(), url, lastmod=today if url in DAILY_PAGES else newest if url in MEETING_LISTS else None,
                     **extra)


def past_year_pages(pages: LanguagePages) -> None:
    """Each earlier year's past meetings, on a page of its own (PAST_PAGE, PAST_MONTHS), where the town has the
    past meetings page."""
    split = past_pages(pages.meetings, pages.today)
    if not split["years"]:
        return
    # The list of years, on every year's page, last changed when the newest year's first month moved.
    years_listed = moved_off(split["years"][0][1][-1]["date"])
    for year, items in split["years"]:
        # A year's page changes when one of its meetings does, when its newest month moves onto it, and when
        # the list of years does.
        lastmod = max(max(pages.changed[id(m)] for m in items), moved_off(items[0]["date"]), years_listed)
        pages.render(PAST_PAGE, f"/meetings/past/{year}/", lastmod=lastmod, past=past_context(split, year))


def decisions_year_pages(pages: LanguagePages) -> None:
    """Each earlier year's decisions, on a page of its own (DECISIONS_PAGE), for the years past_year_pages has a page
    for that have any, where the town collects agendas and minutes."""
    split = past_pages(pages.meetings, pages.today)
    years = dict(split["years"])
    with_decisions = decisions_context(split, None)["years"]
    if not with_decisions:
        return
    # The list of years, on every year's page, last changed when the newest year's first month with decisions moved.
    years_listed = moved_off(decision_entries(recorded_decisions(years[with_decisions[0]]))[-1][0]["date"])
    for year in with_decisions:
        items = years[year]
        lastmod = max(max(pages.changed[id(m)] for m in items), moved_off(items[0]["date"]), years_listed)
        pages.render(DECISIONS_PAGE, f"{DECISIONS_URL}{year}/", lastmod=lastmod, decisions=decisions_context(split, year))


def moved_pages(pages: LanguagePages) -> None:
    """A page at each address the site's pages moved from (MOVED_PAGES), sending readers to the new one, where the
    town had the old page."""
    for old, (new, name, documents_only) in MOVED_PAGES.items():
        if documents_only and not pages.documents:
            continue
        pages.render("moved.html", old, canonical=new, page_name=_(name), moved_page=new)


def share_card_images(pages: LanguagePages, town_static: Path) -> None:
    """Each recent and upcoming meeting's card for social media (pipeline/share_cards.py), drawn with the English
    pages (another language's keep the town's share image), and each meeting with one given its share_card."""
    site = pages.config["site"]
    html = share_cards_mod.page_html(pages.config, town_static)
    cards = {}
    for m in pages.meetings["all"]:
        when = format_date(m["date"]) + (f" · {format_time(m['start_time'])}" if m.get("start_time") else "")
        card = share_cards_mod.card(m, pages.today, site["domain"], when)
        if card:
            slug = m["url"].strip("/").split("/")[-1]
            cards[slug] = card
            m["share_card"] = {"url": f"{pages.base_url}/static/{share_cards_mod.FOLDER}/{slug}.png?v={share_cards_mod.version(card, html)}",
                               "alt": share_cards_mod.alt(card)}
    share_cards_mod.write(cards, pages.out_dir / "static", html)


def meeting_pages(pages: LanguagePages, search_records: list[dict] | None = None) -> None:
    """Each meeting's page, and a page at the address of each listing shown as part of it, sending readers
    there. search_records, if given, gets each of its decisions, each a result of the site's search, linking
    them on its page."""
    for m in pages.meetings["all"]:
        pages.render("meeting.html", m["url"], lastmod=threads.lastmod(m, pages.changed), meeting=m, share_card=m.get("share_card"))
        if search_records is not None:
            taken: set[str] = set()
            decisions = [d for kind in ("decided", "recommended") for d in m.get("decisions", {}).get(kind, [])]
            search_records.extend(
                site_search.decision_record(d, site_search.decision_url(pages.prefix + m["url"], d, taken), m["body"],
                                            format_date(m["date"]), pages.lang, site_search.sort_key(m, n))
                for n, d in enumerate(decisions))
        for n, also in enumerate(m["also_urls"], 1):
            pages.render("moved.html", also, canonical=m["url"], meeting=m, part=n if len(m["also_urls"]) > 1 else None)


def board_pages(pages: LanguagePages) -> None:
    """Each board's page, and a page at each other address it had, sending readers there."""
    for b in pages.meetings["boards"]:
        pages.render("board.html", b["url"], lastmod=max(pages.changed[id(m)] for m in b["meetings"]), board=b)
        for n, also in enumerate(b["also_urls"], 1):
            pages.render("moved.html", also, canonical=b["url"], board=b, part=n if len(b["also_urls"]) > 1 else None)


def digest_pages(pages: LanguagePages) -> list[dict]:
    """The weekly digest (pipeline/digest.py), in English for now: a page for each week, each with its email,
    and the list of them. Returns the issues, for the digest's feed (meeting_downloads)."""
    config, today = pages.config, pages.today
    issues = digest.issues(pages.meetings["all"], pages.meetings["tracking_since"], today, ZoneInfo(config["site"]["timezone"]))
    for issue in issues:
        # What was decided, the strongest first, and the week's lead (digest.decided()).
        issue["decided"] = digest.decided(issue, main_boards(config))
        # The week at a glance, for the top of the email (digest.glance()).
        issue["glance"] = digest.glance(issue)
        # The email's subject, preheader and top story: as the model wrote them where they pass its check, else the
        # week's lead decision (digest_subject.subject()). The top story links its meeting, so it's shown only while
        # the meeting is one of the issue's: an issue sent weeks ago keeps its subject, and loses a story whose
        # meeting has moved, rather than link a page the site no longer has.
        issue["subject"] = digest_subject.subject(issue, main_boards(config), digest_subject.stored(pages.data_dir, issue),
                                                  pages.built_at)
        pick = issue["subject"]["pick"]
        shown = issue["meetings"] + [e["meeting"] for e in issue["decided"]["entries"]]
        meeting = next((m for m in shown if pick and m["url"] == pick["url"]), None)
        issue["top"] = {"pick": pick, "meeting": meeting} if meeting else None
        issue["lastmod"] = min(max([issue["sunday"], *(pages.changed[id(m)] for m in issue["meetings"] + issue["minutes"]
                                                      + issue["minutes_posted"])]), today.isoformat())
        pages.render("digest.html", issue["url"], lastmod=issue["lastmod"], issue=issue)
        issue["email"] = pages.env.get_template("digest_email.html").render(**pages.common, issue=issue, ref=digest.EMAIL_REF,
                                                                            palette=contrast.email_palette(config), shown=digest.EMAIL_MEETINGS,
                                                                            shown_decisions=digest.EMAIL_DECISIONS,
                                                                            unsubscribe=digest.UNSUBSCRIBE_TAG)
    pages.render("digest_index.html", "/digest/", lastmod=issues[0]["lastmod"] if issues else None, issues=issues)
    return issues


def digest_answer_pages(pages: LanguagePages) -> None:
    """Where the digest's signup form leads ("thanks", "problem"), and the pages its emails link: confirming an
    address ("confirm") and leaving a town's digest ("unsubscribe"), whose buttons post the link's token
    (site/static/js/digest.js) to the forms' function (worker/edge/forms.mjs). In each language, as the form is
    on every language's pages; not for search engines."""
    for outcome in DIGEST_ANSWER_PAGES:
        pages.render("digest_answer.html", f"/digest/{outcome}/", outcome=outcome)


def alert_pages(pages: LanguagePages) -> None:
    """Where address alerts' follow form leads (worker/alerts.js), and the pages its emails link; not for
    search engines."""
    for page in ALERT_PAGES:
        pages.render("alerts.html", f"/alerts/{page}/", page=page,
                     report=report_link(pages.config["site"], pages.base_url, "/alerts/wrong/", _("An address alert")))


def ward_pages(pages: LanguagePages) -> None:
    """Each ward's 311 page (or precinct's, or district's), with its population."""
    scorecard = pages.common["scorecard"]
    populations = {w["ward"]: w for w in scorecard["by_ward"]}
    for w in scorecard.get("wards", []):
        if w["ward"] != "outside":
            pages.render("ward.html", f"/311/ward/{w['ward']}/", lastmod=pages.today.isoformat(), ward={**populations.get(w["ward"], {}), **w})


def category_pages(pages: LanguagePages) -> None:
    """Each 311 category's page."""
    for c in pages.common["scorecard"].get("categories", []):
        pages.render("category.html", f"/311/category/{c['slug']}/", lastmod=pages.today.isoformat(), category=c)


def feed_files(pages: LanguagePages) -> None:
    """This language's feed of agendas and minutes, where the town saves them, and its meetings' calendar file."""
    config, meetings, folder = pages.config, pages.meetings["all"], pages.out_dir / pages.prefix.lstrip("/")
    if pages.documents:
        (folder / "meetings").mkdir(parents=True, exist_ok=True)
        write_feed(folder / "feed.xml", meetings, config, pages.base_url, pages.built_at, pages.prefix)
    if "meetings" in config:
        meeting_calendar.write(folder / "meetings" / "calendar.ics", meetings, config, pages.base_url, pages.built_at, pages.prefix,
                               format_time)


def street_files(pages: LanguagePages, streets: StreetLookup) -> None:
    """This language's street lookup's file, where the town has a street lookup; and with the English, the
    feeds of the streets and addresses on agendas and minutes, and the newest of them (mentions.json)."""
    if "streets" not in pages.built_folders:
        return
    folder = pages.out_dir / pages.prefix.lstrip("/") / "streets"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "streets.json").write_text(streets.json, encoding="utf-8")
    if pages.english and streets.feeds:
        mentions_mod.write_feeds(pages.out_dir, streets.found, pages.config, pages.base_url)
        (folder / "mentions.json").write_text(
            json.dumps(mentions_mod.recent(streets.found, pages.built_at, site=pages.config["site"]["name"]), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def meeting_downloads(pages: LanguagePages, issues: list[dict]) -> None:
    """With the English pages, the meeting files every language's pages link: the decisions' table, the open data
    export described on the Data page (/data/), the saved agendas, minutes and transcripts, and the digest's feed."""
    config, meetings, out_dir, base_url = pages.config, pages.meetings, pages.out_dir, pages.base_url
    if pages.documents:
        # "source": where the decision was read, the minutes or, until they're summarized, the meeting's recording;
        # "document_sha256": that document's sha256, as the open data export gives it (decision_document()).
        write_csv(out_dir / "meetings" / "data" / "decisions.csv", ["meeting_date", "board", "kind", "decision", "meeting_url", "minutes_url",
                                                                     "source", "recording_url", "document_sha256"],
                  [[m["date"], m["body"], kind, d, base_url + m["url"], m["minutes_doc"]["source_url"] if m["decisions_from"] == "minutes" else "",
                    m["decisions_from"], m["recordings"][0]["url"] if m["recordings"] else "", decision_document(m)]
                   for m in meetings["decided"] for kind, ds in m["decisions"].items() for d in ds])
        if archive_decisions.enabled(config):
            # The decisions read from the archive's minutes, for the search tools alone: no page links them
            # (pipeline/archive_decisions.py). In decisions.csv's columns, with no meeting page or recording.
            write_csv(out_dir / "meetings" / "data" / "archive-decisions.csv", ["meeting_date", "board", "kind", "decision", "meeting_url",
                                                                                 "minutes_url", "source", "recording_url", "document_sha256"],
                      [[d["date"], d["board"], decision_kind(d["decision"]), d["decision"], "", d["source_url"], "archive", "",
                        d["sha256"]]
                       for d in archive_decisions.shown_decisions(pages.data_dir, document_archive.withheld_shas(config))])
    export = meetings_export(meetings["all"], config, base_url, pages.built_at, pages.env.globals["document_url"])
    (out_dir / "data").mkdir(parents=True, exist_ok=True)
    (out_dir / "data" / "meetings.json").write_text(json.dumps(export, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # What's new in the last weeks, from the same record (pipeline/change_feed.py).
    (out_dir / "data" / "changes.json").write_text(
        json.dumps(change_feed.changes_feed(
            meetings["all"], export, ZoneInfo(config["site"]["timezone"]),
            saved_copy=lambda folder, name: (lambda url: base_url + url if url.startswith("/") else url)(
                pages.env.globals["document_url"](folder, name))),
            ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if not config.get("preview"):
        (out_dir / DOCUMENT_PAGES_FILE).write_text(
            json.dumps(document_pages(export["meetings"], base_url), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if pages.documents:
        # A town with a bucket keeps them there (pipeline/documents.py), and recordings' transcripts always.
        for folder in ("agendas", "minutes", "transcripts"):
            src = pages.data_dir / "meetings" / folder
            if src.exists():
                shutil.copytree(src, out_dir / "meetings" / folder)
    write_digest_feed(out_dir / "digest" / "feed.xml", issues, config, base_url, pages.built_at)


def data_downloads(pages: LanguagePages) -> None:
    """With the English pages, the tables behind the data pages every language's pages link: the 311 requests',
    the state's own pages', and housing permits'."""
    common, out_dir = pages.common, pages.out_dir
    if common["scorecard"]:
        write_311_csvs(out_dir / "311" / "data", common["scorecard"], common["source_311"])
    state_pages = common["state"].pages_module()
    if state_pages:
        state_pages.write_files(out_dir, {"budget": common["budget"], "schools": common["schools"], "tax_bill": common["tax_bill"]})
    housing = common["housing"]
    if housing and housing.get("permits"):
        write_csv(out_dir / "housing" / "data" / "permits.csv",
                  ["year", "homes", "in_1_unit_buildings", "in_2_unit_buildings", "in_3_4_unit_buildings",
                   "in_5_plus_unit_buildings", "partly_estimated"],
                  [[y["year"], y["units"], *y["by_size"].values(), y["estimated"]] for y in housing["permits"]["years"]])


def officials_files(pages: LanguagePages, officials: OfficialsPage) -> None:
    """With the English pages, the Officials page's ward map's shapes and its address box's street ranges."""
    if officials.wards_json:
        (pages.out_dir / "officials" / "wards.json").write_text(officials.wards_json, encoding="utf-8")
    if officials.addresses_json:
        (pages.out_dir / "officials" / "addresses.json").write_text(officials.addresses_json, encoding="utf-8")
    if officials.districts_json:
        (pages.out_dir / "officials" / "districts.json").write_text(officials.districts_json, encoding="utf-8")


def street_index(meetings: list[dict], permits: list[dict], requests: list[dict], today: date, town: dict,
                 prefix: str = "", limit: int = 30, sensitive_categories: list[str] | tuple = (),
                 found: list[dict] | None = None) -> dict:
    """Everything the site knows about each street: agenda and minutes mentions,
    building and demolition permits, and 311 requests from the past year (a sensitive
    category's to the block: seeclickfix.sensitive). prefix is the language's (/es) for
    links to meetings. found: the meetings' address mentions (mentions.find), when already found."""
    streets: dict = defaultdict(lambda: {"meetings": [], "permits": [], "requests": []})

    def place(address: str) -> tuple[str, list[str]]:
        number = streets_mod.HOUSE_NUMBER.match(address.upper() + " ")
        return (number.group(0).strip() if number else ""), streets_mod.street_keys(address, town["name"])

    # Which lines are items, not headers or letterheads, is pipeline/mentions.py's.
    labels = {"agenda": _("Agenda"), "minutes": _("Minutes")}
    for x in (found if found is not None else mentions_mod.find(meetings, town, doc_text)):
        for key in x["streets"]:
            entries = streets[key]["meetings"]
            if not any(e["url"] == prefix + x["url"] and e["doc"] == labels[x["kind"]] for e in entries):
                entries.append({"url": prefix + x["url"], "date": x["date"], "board": x["body"], "doc": labels[x["kind"]],
                                "line": x["line"]})
    for p in permits:
        num, keys = place(p["address"])
        for key in keys:
            streets[key]["permits"].append({
                "date": p["submitted"], "address": (num + " " if num else "") + streets_mod.street_name(key),
                "type": p["type"].replace(" (2017-2023)", ""), "status": p["status"], "cost": p["cost"], "work": clip(p["work"], 160)})
    year_ago = (today - timedelta(days=365)).isoformat()
    for r in requests:
        if r.get("removed") or (r.get("created_at") or "") < year_ago:
            continue
        for key in streets_mod.street_keys(r.get("address", ""), town["name"]):
            streets[key]["requests"].append({
                "date": r["created_at"][:10], "category": r["category"], "status": r["status"],
                "address": (block_address(r["address"], town["name"]) if r.get("sensitive", sensitive(r["category"], sensitive_categories))
                            else short_address(r["address"], town["name"])),
                "url": f"https://seeclickfix.com/issues/{r['id']}"})
    out = {}
    for key, s in streets.items():
        entry = {"name": streets_mod.street_name(key)}
        for field, items in s.items():
            items.sort(key=lambda e: e["date"], reverse=True)
            entry[field] = items[:limit]
            entry[field + "_total"] = len(items)
        out[key] = entry
    return {"suffixes": streets_mod.SUFFIXES, "streets": dict(sorted(out.items()))}


def example_street(index: dict) -> str | None:
    """The town's own street with the most on it, for the street lookup's example: a
    street every town has can't be assumed, and this one is sure to show results."""
    totals = {s["name"]: sum(v for k, v in s.items() if k.endswith("_total")) for s in index["streets"].values()}
    return max(sorted(totals), key=lambda name: totals[name]) if totals else None


def report_link(site: dict, base_url: str, page_url: str, what: str) -> str:
    """A pre-filled correction message naming the page: email when the site has a
    contact address, otherwise a new issue on the public repository."""
    subject = _("Correction: {page}").format(page=what)
    body = (_("Page: {url}").format(url=base_url + page_url) + "\n\n" + _("What's wrong:") + "\n\n\n"
            + _("What it should say, and where you saw it (if you know):") + "\n")
    if site.get("contact_email"):
        return f"mailto:{site['contact_email']}?{urlencode({'subject': subject, 'body': body}, quote_via=quote)}"
    return f"{site['repo_url']}/issues/new?{urlencode({'title': subject, 'body': body, 'labels': 'correction'}, quote_via=quote)}"


def checked_short(how: str | None) -> str:
    """How a summary was checked (factcheck.how_checked), in a few words, as macros.html's checked_short says it."""
    return {"pdf": _("Checked against the city's PDF"), "partial": _("Partly checked against the city's PDF"),
            "ai": _("Checked against a transcription of the scan"),
            "recording": _("Checked against the recording's transcript")}.get(how, _("Not checked"))


def write_feed(path: Path, meetings: list[dict], config: dict, base_url: str, built_at: datetime, prefix: str = "",
               limit: int = 50) -> None:
    """RSS feed of City Hall updates: each agenda and set of minutes as it is posted. prefix is the
    language's ("" for English, "/es" for Spanish): its feed links that language's pages, and a summary
    not yet translated into it (in_language) is left out for the line saying the document was posted."""
    items = []

    def text(record: dict | None) -> str | None:
        record = record or {}
        return None if record.get("english") else record.get("short_headline") or record.get("headline") or record.get("summary")

    # A feed reader shows the description on its own, so a summary says it was written by AI.
    for m in meetings:
        when = format_date(m["date"])
        if m["agenda"]:
            summary = text(m["preview"])
            # How it was checked, after the credit (factcheck.how_checked).
            credit = _("(AI summary of the agenda.)") + " " + checked_short(factcheck.how_checked(m["preview"], "agenda")) + "."
            # The agenda's own start time, where it isn't the listing's (agenda_start()).
            differs = (" " + _("Listed for {listed}; the agenda gives {time}.").format(
                listed=format_time(m["start_time"]), time=format_time(m["agenda_start_time"])) if m.get("agenda_start_time") else "")
            items.append((m["agenda"]["fetched_at"], "agenda", _("{board}: agenda for {date}").format(board=m["body"], date=when), m,
                          (summary + " " + credit if summary else _("Agenda posted.")) + differs))
        rs = m["recording_summary"]
        if text(rs):
            summary = text(rs)
            credit = _("(AI summary of the meeting's recording. The minutes will follow.)") + " " + checked_short(
                factcheck.how_checked(rs, "recording")) + "."
            items.append((m["transcript_doc"]["fetched_at"], "recording",
                          _("{board}: what happened on {date}").format(board=m["body"], date=when), m, summary + " " + credit))
        if m["minutes_doc"]:
            ms = m["minutes_summary"] or {}
            summary = text(ms)
            credit = _("(AI summary of the minutes.)") + " " + checked_short(factcheck.how_checked(ms, "minutes")) + "."
            items.append((m["minutes_doc"]["fetched_at"], "minutes", _("{board}: minutes of {date}").format(board=m["body"], date=when), m,
                          summary + " " + credit if summary else _("Minutes posted.")))
    items.sort(key=lambda i: i[0], reverse=True)
    site = config["site"]
    # The feed's date is its newest item's, not the build's: a build with nothing new writes the same feed.
    last = format_datetime(datetime.fromisoformat(items[0][0])) if items else None
    entries = "".join(
        f"<item><title>{xml_escape(title)}</title><link>{base_url}{prefix}{m['url']}</link>"
        f"<guid isPermaLink=\"false\">{base_url}{prefix}{m['url']}#{kind}-{xml_escape(posted)}</guid>"
        f"<pubDate>{format_datetime(datetime.fromisoformat(posted))}</pubDate>"
        f"<description>{xml_escape(text)}</description></item>\n"
        for posted, kind, title, m, text in items[:limit]
    )
    # Wording to translate stays out of f-strings: only Python 3.12 and later find it there.
    feed_title = _("City Hall updates")
    feed_description = _("New agendas and minutes from {town} city boards and committees.").format(town=config["town"]["name"])
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>\n'
        f"<title>{xml_escape(site['name'])}: {xml_escape(feed_title)}</title><link>{base_url}{prefix}/</link>"
        f"<description>{xml_escape(feed_description)}</description><language>{prefix.strip('/') or 'en'}</language>"
        + (f"<lastBuildDate>{last}</lastBuildDate>" if last else "") + f"\n{entries}</channel></rss>\n",
        encoding="utf-8",
    )


def write_digest_feed(path: Path, issues: list[dict], config: dict, base_url: str, built_at: datetime) -> None:
    """RSS feed of the weekly digest (pipeline/digest.py), for an email provider to send: each issue
    whole, as HTML, dated when its email is due (digest.SEND_TIME on its Sunday). Each one's title, which the
    email's subject is made from, is its subject (digest_subject.subject()) where it has one."""
    site = config["site"]

    def title(issue: dict) -> str:
        monday = date.fromisoformat(issue["monday"])
        lead = (issue.get("subject") or {}).get("subject")
        # The week's subject (digest_subject.subject(): the model's, or the lead decision as a headline), or the week.
        return lead or _("Week of {when}").format(when=plain_date(monday))

    entries = "".join(
        f"<item><title>{xml_escape(title)}</title><link>{base_url}{i['url']}</link>"
        f"<guid isPermaLink=\"true\">{base_url}{i['url']}</guid>"
        f"<pubDate>{format_datetime(i['send_at'])}</pubDate>"
        f"<description>{xml_escape(i['email'])}</description></item>\n"
        for i, title in ((i, title(i)) for i in issues[:digest.FEED_ISSUES])
    )
    # Its newest issue's date, not the build's: a build with nothing new writes the same feed.
    shown = issues[:digest.FEED_ISSUES]
    last = format_datetime(max(i["send_at"] for i in shown)) if shown else None
    feed_title = _("Weekly digest")
    feed_description = _("Each week, {town}'s public meetings coming up, and what was decided at the meetings whose minutes were posted the week before.").format(town=config["town"]["name"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>\n'
        f"<title>{xml_escape(site['name'])}: {xml_escape(feed_title)}</title><link>{base_url}/digest/</link>"
        f"<description>{xml_escape(feed_description)}</description>"
        + (f"<lastBuildDate>{last}</lastBuildDate>" if last else "") + f"\n{entries}</channel></rss>\n",
        encoding="utf-8",
    )


# The open data export's format (/data/meetings.json), described on each site's /data/ page. A
# field added keeps the version; one renamed, removed, or changed in meaning moves it up.
EXPORT_FORMAT = "publick-meetings"
EXPORT_VERSION = 1


def export_summary(record: dict | None, kind: str, withheld: bool, recording: dict | None = None) -> dict | None:
    """A summary as the site shows it (after the fact check), for the export: nothing for one
    taken down by hand, or for minutes that turned out to be another document. Costs are left out. A recording's
    decisions each have their moment in it (recording: the meeting's transcript_doc), as its page links them, where
    the time was kept."""
    if withheld or not record or (kind == "minutes" and record.get("is_minutes") is False):
        return None
    fc = record.get("fact_check")
    out = {"headline": record.get("headline") or None, "summary": record.get("summary") or None}
    if kind == "agenda":
        out["items"] = list(record.get("items") or [])
    else:
        # Each with its kind, as decisions.csv gives it.
        texts = record.get("decisions") or []
        out["decisions"] = [{"kind": decision_kind(d), "text": d} for d in texts]
        times = record.get("decision_times") or []
        if kind == "recording" and recording and len(times) == len(texts):
            for decision, time in zip(out["decisions"], times, strict=True):
                at = moments.moment(recording, time)
                if at:
                    decision["moment"] = at
    out.update({"not_shown": record.get("not_shown", 0), "ai_generated": True, "model": record.get("model"),
                "generated_at": record.get("generated_at"), "fact_check": fc["result"] if fc else None,
                "checked": factcheck.how_checked(record, kind)})
    return out


def export_document(m: dict, kind: str, document_url) -> dict | None:
    """A meeting's agenda or minutes for the export: the city's copy, the one saved here, and its summary."""
    doc = m["agenda"] if kind == "agenda" else m["minutes_doc"]
    if not doc:
        return None
    record = m["preview"] if kind == "agenda" else m["minutes_summary"]
    out = {"url": doc["source_url"], "saved_copy_url": document_url("agendas" if kind == "agenda" else "minutes", doc["file"]),
           "saved_at": doc["fetched_at"], "posted_by": doc.get("posted_by"), "sha256": doc["sha256"],
           "summary": export_summary(record, kind, m["withheld"][kind]), "summary_withheld": m["withheld"][kind]}
    if kind == "minutes":
        out["is_minutes"] = not (record and record.get("is_minutes") is False)
    return out


def export_links(m: dict) -> dict:
    """A meeting's agenda_url and minutes_url for the export: the city's link to each, as its listing gives it, or else
    the saved document's own (its url), saved here or not. A records portal that won't let a copy be downloaded (a
    browser check) has its minutes here, and nowhere else in the file."""
    saved = {"agenda": m.get("agenda"), "minutes": m.get("minutes_doc")}
    return {f"{kind}_url": m.get(f"{kind}_url") or (saved[kind] or {}).get("source_url") for kind in ("agenda", "minutes")}


def export_recording(m: dict, document_url) -> dict | None:
    """A meeting's recording for the export, once it's transcribed: the recording, the machine transcript saved here
    (each part's, for one recorded in parts), and its summary, with the decisions heard in it, as the meeting's page
    shows them. A meeting whose minutes are summarized has its decisions from them; its recording's summary is then
    as the page shows it beside the minutes'."""
    doc = m.get("transcript_doc")
    if not doc or m["status"] == "cancelled":
        return None
    parts = doc.get("parts") or [doc]
    out = {"url": doc.get("source_url"), "transcript_url": document_url("transcripts", parts[0]["file"]),
           "seconds": recording_seconds(m, doc), "saved_at": doc["fetched_at"], "sha256": doc["sha256"],
           **({"transcript_sha256": doc["transcript_sha256"]} if doc.get("transcript_sha256") else {}),
           "summary": export_summary(m.get("recording_summary"), "recording", m["withheld"]["recording"], doc),
           "summary_withheld": m["withheld"]["recording"]}
    if len(parts) > 1:
        out["parts"] = [{"url": p.get("url"), "transcript_url": document_url("transcripts", p["file"])} for p in parts]
    return out


def recording_seconds(m: dict, doc: dict) -> int | None:
    """A transcribed recording's length in seconds, all its parts together; None where a part's length isn't known
    (a transcript read rather than made can have none), rather than a part's length given as the whole."""
    parts = doc.get("parts")
    if not parts:
        return doc.get("seconds") or None
    known = {r["url"]: r.get("seconds") for r in m.get("recordings") or [] if r.get("url")}
    lengths = [known.get(p.get("url")) for p in parts]
    return sum(lengths) if all(lengths) else None


# What the export gives of each recording matched to a meeting (pipeline/recordings.py's meeting["recordings"]).
EXPORT_RECORDING_FIELDS = ("url", "title", "platform", "seconds", "part")


def export_recordings(m: dict) -> list[dict]:
    """Every recording matched to a meeting, as its page lists them: its address, title, platform, length in seconds
    and, for a meeting recorded in parts, its part, each where known. The one transcribed is "recording". None for a
    cancelled meeting, whose page lists none."""
    if m["status"] == "cancelled":
        return []
    return [{k: r.get(k) for k in EXPORT_RECORDING_FIELDS} for r in m.get("recordings") or [] if r.get("url")]


def recording_url(m: dict) -> str | None:
    """A meeting's recording: the video its listing links, or else the first recording matched to it
    (pipeline/recordings.py). Its "recording" (export_recording()) is the one transcribed, which can be another."""
    if m.get("video_id"):
        return f"https://www.youtube.com/watch?v={m['video_id']}" + (f"&t={m['video_start']}s" if m.get("video_start") else "")
    return next((r["url"] for r in m.get("recordings") or [] if r.get("url")), None)


# The changes to a meeting's listing the export gives: those whose values say something read alone. A revised agenda's
# or minutes' are the documents' own ids, and the meeting's agenda and minutes are given; a listing taken off and put
# back can flip from one fetch to the next, and whether it's listed is given.
EXPORT_CHANGES = ("date", "start_time", "location_name", "address", "status")


def export_changes(m: dict) -> list[dict]:
    """A meeting's changes since its listing was first seen, oldest first: a new date, time, place or status
    (EXPORT_CHANGES), each with when it was seen and what it was before and after. A meeting moved to another day keeps
    its page's address, which has the date it was first listed for."""
    def when(h):
        try:
            return datetime.fromisoformat(h["at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            return 0.0
    return [{"at": h["at"], "field": h["field"], "old": h.get("old"), "new": h.get("new")}
            for h in sorted(m.get("history") or [], key=when) if h.get("field") in EXPORT_CHANGES and h.get("at")]


# Each saved agenda's and minutes' address in the town's bucket (files.publick.org), to the page of the meeting it
# belongs to: pipeline/deploy.py stores the list beside the site rather than publishing it, and the network's Worker
# names that page as the PDF's canonical address (worker/sites.js), so a search engine lists the meeting's page,
# with its summary, rather than the file. Not written for a preview, whose pages are another site's.
DOCUMENT_PAGES_FILE = "document-pages.json"


def document_pages(rows: list[dict], base_url: str) -> dict[str, str]:
    """From the meetings' export (meetings_export()'s rows): each saved PDF's address outside the site, to its
    meeting's page. A PDF saved for more than one meeting goes to the first listed."""
    pages = {}
    for row in rows:
        for kind in ("agenda", "minutes"):
            url = (row[kind] or {}).get("saved_copy_url") or ""
            # A PDF the site serves itself (a town without a bucket) is under base_url: not one for the list.
            if url.startswith("https://") and not url.startswith(base_url + "/"):
                pages.setdefault(url, row["url"])
    return pages


def data_time(meetings: list[dict], zone: ZoneInfo) -> datetime | None:
    """When the newest thing the meetings hold was seen: a listing first seen or changed, a document saved, a
    summary written or translated, a correction checked; in the town's time zone. None if none gives a time."""
    stamps = []
    for m in meetings:
        stamps += [m.get("first_seen"), *(h.get("at") for h in m.get("history") or []),
                   *(d.get("fetched_at") for d in (m.get("agendas") or []) + (m.get("minutes") or [])),
                   (m.get("transcript_doc") or {}).get("fetched_at"), (m.get("correction") or {}).get("checked"),
                   *((s or {}).get(at) for s in (m.get("preview"), m.get("minutes_summary"), m.get("recording_summary"))
                     for at in ("generated_at", "translated_at"))]
    found = []
    for s in stamps:
        try:
            at = datetime.fromisoformat(s)
        except (TypeError, ValueError):
            continue
        found.append((at if at.tzinfo else at.replace(tzinfo=zone)).astimezone(zone))
    return max(found) if found else None


def meetings_export(meetings: list[dict], config: dict, base_url: str, built_at: datetime, document_url) -> dict:
    """Every meeting the site lists, with its documents, summaries, and decisions joined to it,
    for /data/meetings.json: what the English pages show, in a fixed format (EXPORT_VERSION).
    document_url gives a saved PDF's address, in the site or the town's bucket."""
    town = config["town"]
    # A saved PDF's address in full: one in the site itself is under its own domain.
    saved_url = lambda folder, name: (lambda url: base_url + url if url.startswith("/") else url)(document_url(folder, name))
    rows = []
    for m in meetings:
        c = m["correction"]
        rows.append({
            "id": m["id"], "url": base_url + m["url"], "board": m["body_en"], "title": m["title"], "date": m["date"],
            "start_time": m["start_time"], "agenda_start_time": m.get("agenda_start_time"), "end_time": m["end_time"],
            "status": m["status"], "special": m["special"],
            "listed": m["listed"], "location": {"name": m["location_name"] or None, "address": m["address"] or None,
                                                "description": m["location"] or None},
            "remote_url": m["remote_url"], "recording_url": recording_url(m), "listing_url": m["source_url"],
            "changes": export_changes(m),
            "correction": {"note": c["note"], "evidence_url": c["evidence"], "checked": c["checked"],
                           "doubtful": c["doubtful"]} if c else None,
            # Our corrections of its summaries: the minutes' summary below is as corrected.
            "summary_corrections": [{"note": x["note"], "evidence_url": x["evidence"], "checked": x["checked"],
                                     "replaced": x.get("replaced"), "replaced_with": x.get("replaced_with"),
                                     "removed_decision": x.get("removed"), "added_decision": x.get("added")}
                                    for x in m.get("summary_corrections", [])],
            **export_links(m),
            "agenda": export_document(m, "agenda", saved_url),
            "minutes": export_document(m, "minutes", saved_url),
            "recording": export_recording(m, saved_url),
            "recordings": export_recordings(m),
        })
    return {
        "format": EXPORT_FORMAT, "version": EXPORT_VERSION, "documentation": f"{base_url}/data/",
        "town": {"name": town["name"], "state": town["state"], "state_abbr": town.get("state_abbr"), "site": base_url + "/"},
        # The newest data's time, not the clock's, so a build with nothing new writes the same file; in the town's
        # time zone, whose offset the meetings MCP server takes for the town's (meetings_query.today()).
        "built_at": (data_time(meetings, ZoneInfo(config["site"]["timezone"]))
                     or datetime.combine(built_at.date(), datetime.min.time(), ZoneInfo(config["site"]["timezone"])))
        .isoformat(timespec="seconds"),
        "license": {"name": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/", "terms": f"{base_url}/about/#reuse"},
        "meetings": rows,
    }


def write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def write_311_csvs(folder: Path, sc: dict, source: dict) -> None:
    """Downloadable tables behind the 311 charts. Durations are in days. What the source doesn't
    record (acknowledged times, locations, a page for each request) isn't a column."""
    def med(s):
        return s["median"]
    acknowledged = source["acknowledged"]
    summary = ["requests", "closed", "still_open", *["median_days_to_acknowledge"] * acknowledged, "median_days_to_close"]
    def row(x):
        return [x["received"], x["closed"], x["open"], *[med(x["time_to_acknowledge"])] * acknowledged, med(x["time_to_close"])]
    write_csv(folder / "monthly.csv", ["month", *summary], [[m["month"], *row(m)] for m in sc["monthly"]])
    if sc["by_ward"]:  # none in a town without wards or precincts
        write_csv(folder / "by-ward.csv", ["ward", "population_2020", "per_1000_residents", *summary],
                  [[w["ward"], w.get("population_2020"), w.get("per_1000_residents"), *row(w)] for w in sc["by_ward"]])
    write_csv(folder / "by-category.csv", ["category", *summary], [[c["category"], *row(c)] for c in sc["categories"]])
    if source["locations"]:
        write_csv(folder / "recent-open.csv", ["id", "submitted", "category", "location", "ward", "url"],
                  [[r["id"], r["created_at"][:10], r["category"], r["address"], r["ward"], r["url"]]
                   for r in sc.get("recent_open", {}).get("requests", [])])
    else:
        write_csv(folder / "recent-open.csv", ["id", "submitted", "category", "type", "ward"],
                  [[r["id"], r["created_at"][:10], r["category"], r.get("type"), r["ward"]]
                   for r in sc.get("recent_open", {}).get("requests", [])])
    if "repeats" in sc:
        write_csv(folder / "repeat-locations.csv",
                  ["location", "category", "ward", "requests", "after_a_close", "still_open", "first", "last", "request_urls"],
                  [[p["address"], p["category"], p["ward"], p["reports"], p["again_after_close"], p["open"], p["first"], p["last"],
                    " ".join(r["url"] for r in p["requests"])] for p in sc["repeats"]["places"]])
    write_csv(folder / "open-by-age.csv", ["open_for", "requests"], [[b["label"], b["count"]] for b in sc["backlog"]["buckets"]])
    for w in sc.get("wards", []):
        write_csv(folder / f"ward-{w['ward']}.csv", ["category", *summary], [[c["category"], *row(c)] for c in w["by_category"]])
    for c in sc.get("categories", []) if sc["by_ward"] else []:
        write_csv(folder / f"category-{c['slug']}.csv", ["ward", *summary], [[w["ward"], *row(w)] for w in c["by_ward"]])


# Each moved page's address, to the address it sends readers to: the network's Worker answers these with a
# permanent redirect (pipeline/deploy.py puts them in the site's manifest; worker/sites.js), where the page
# itself, for any other host (GitHub Pages), sends readers on with a refresh and a canonical link.
REDIRECTS_FILE = "redirects.json"


def write_support_files(out_dir: Path, site: dict, base_url: str, urls: dict[str, str | None],
                        redirects: dict[str, str] | None = None, preview: bool = False) -> None:
    # Custom domain for GitHub Pages. With Actions deploys the domain is also set
    # in the repo's Pages settings; the file keeps the build self-describing.
    (out_dir / "CNAME").write_text(site["domain"] + "\n", encoding="utf-8")
    # Serve files as-is; don't run Jekyll over the output.
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    # Each page with the day it last changed, when that's known (build_language): a date that changed
    # every day whatever the page said would teach search engines to ignore them all.
    entries = "\n".join(
        f"  <url><loc>{base_url}{u}</loc>" + (f"<lastmod>{urls[u]}</lastmod>" if urls[u] else "") + "</url>" for u in sorted(urls)
    )
    (out_dir / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n"
        "</urlset>\n",
        encoding="utf-8",
    )
    # A preview turns every crawler away, from its files that aren't pages too (its pages are noindex as well).
    (out_dir / "robots.txt").write_text(
        "User-agent: *\nDisallow: /\n" if preview else f"User-agent: *\nAllow: /\n\nSitemap: {base_url}/sitemap.xml\n",
        encoding="utf-8",
    )
    (out_dir / REDIRECTS_FILE).write_text(json.dumps(redirects or {}, indent=1, sort_keys=True) + "\n", encoding="utf-8")


# /llms.txt's links, each listed only where the build wrote it: (path, title, what it holds).
def llms_entries(config: dict) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """The pages and the data files /llms.txt may list, described as this town's config makes them: a town with
    no meetings, only a meeting calendar (no agendas or minutes), or no summaries is described as it is."""
    meetings = "meetings" in config
    documents = meetings and meeting_links(config)["documents"]
    summaries = documents and bool(config.get("summaries"))
    held = "agendas, minutes and summaries" if summaries else "agendas and minutes" if documents else ""
    pages = [
        ("/meetings/", "Meetings", "every board's meetings, upcoming and past" + (f", with their {held}" if held else "")),
        ("/about/", "About", "how the site works and its sources" + (", how its AI summaries are made" if summaries else "")
         + ", and how to ask for a correction"),
        (DATA_PAGE, "Data", "the site's downloads and what's in them"),
    ]
    files = [
        ("/data/meetings.json", "Meetings as JSON", "every meeting with its board and date"
         + (", its documents" if documents else "") + (", summary and decisions" if summaries else "")
         + " (format and fields on the Data page)"),
        ("/data/changes.json", "Changes as JSON", f"what's new in the last {change_feed.CHANGES_DAYS} days, newest "
         "first: meetings listed or changed" + (", documents saved" if documents else "")
         + (", summaries written" if summaries else "")),
        ("/meetings/calendar.ics", "Calendar", "the meetings, as iCalendar"),
    ]
    if documents:
        files.append(("/feed.xml", "Feed", "new agendas and minutes as they're posted, as RSS"))
    if summaries:
        files.insert(1, ("/meetings/data/decisions.csv", "Decisions as CSV",
                         "one row per decision, with its meeting and where it was read"))
    return pages, files


def llms_path(path: str) -> str:
    """The file a site path is served from: a folder's index.html."""
    return f"{path.strip('/')}/index.html".lstrip("/") if path.endswith("/") else path.lstrip("/")


def write_llms_txt(out_dir: Path, config: dict, langs: list[str]) -> None:
    """/llms.txt (llmstxt.org): the site in a few lines, for a language model or an agent reading it, with links to
    the pages and data files this build wrote. Nothing in it changes from day to day, so it's uploaded once."""
    site, town = config["site"], config["town"]
    base_url = f"https://{site['domain']}"
    pages, files = llms_entries(config)

    def lines(entries):
        return [f"- [{title}]({base_url}{path}): {note}" for path, title, note in entries
                if (out_dir / llms_path(path)).exists()]

    text = [f"# {site['name']}", "", f"> {site['tagline']}", ""]
    if "meetings" in config:
        documents = meeting_links(config)["documents"]
        text += [f"Public meetings of {town['name']}, {town['state']}"
                 + (": each meeting's agenda and minutes as they were posted" if documents else "")
                 + (", with a plain-language summary and the decisions taken. Summaries are written by a language "
                    "model and labeled as such, and each links what it summarizes, which is the record."
                    if documents and config.get("summaries") else "."), ""]
    text += ["## Pages", "", f"- [Home]({base_url}/): the site's front page", *lines(pages), ""]
    if data := lines(files):
        text += ["## Data", "", *data, ""]
    if others := [lang for lang in langs if lang != "en"]:
        text += ["## Other languages", "", *(f"- [{i18n.LANGUAGES[lang]}]({base_url}/{lang}/)" for lang in others), ""]
    (out_dir / "llms.txt").write_text("\n".join(text), encoding="utf-8")

# How many of the meetings whose agenda gives another start time than the listing agenda_time_report() names.
AGENDA_TIMES_LISTED = 10


def agenda_time_report(export: dict, today: str | None = None) -> dict:
    """For the town's run record (run.json, "agenda_times"): of the upcoming meetings in the open data export
    (meetings_export()) that are scheduled and listed, with a listed start time and an agenda whose text was read (one
    with a summary, whose record keeps it), how many have an agenda that gives another time (agenda_start()), and the
    first AGENDA_TIMES_LISTED of them, so a town whose listing is routinely wrong shows. today: the build's date,
    YYYY-MM-DD; without it, the export's built_at's (the newest data's, which can be days before the build)."""
    today = today or (export.get("built_at") or "")[:10]
    upcoming = [m for m in export.get("meetings", []) if m["date"] >= today and m.get("start_time")
                and m.get("status") == "scheduled" and m.get("listed") is not False
                and (m.get("agenda") or {}).get("summary")]
    differ = [m for m in upcoming if m.get("agenda_start_time")]
    return {"agendas": len(upcoming), "differ": len(differ),
            "meetings": [{"id": m["id"], "date": m["date"], "start_time": m["start_time"],
                          "agenda_start_time": m["agenda_start_time"]} for m in differ[:AGENDA_TIMES_LISTED]]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--town", default=DEFAULT_TOWN, help="config/<town>.toml to build")
    parser.add_argument("--out", type=Path, default=TOWN_DIR / "_site", help="output directory")
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="data directory")
    parser.add_argument("--no-share-cards", action="store_true", help="give meetings the town's share image, without Playwright")
    parser.add_argument("--report", type=Path, help="write the corrections not shown here, as JSON, for the network's daily alert")
    parser.add_argument("--preview", metavar="HOSTNAME", help="build a preview of the site for this address, not the "
                        "town's own: noindex on every page, crawlers turned away, no page views counted")
    args = parser.parse_args()
    # A preview says noindex and turns crawlers away: never built where the town's own site is, to be published as it.
    if args.preview and args.out.resolve() == (TOWN_DIR / "_site").resolve():
        parser.error("--preview needs --out, somewhere other than the town's _site")
    missing: dict = {}
    problems: list = []
    urls = build(args.town, args.out, args.data, missing=missing, share_cards=not args.no_share_cards, problems=problems,
                 preview=args.preview)
    print(f"Built {len(urls)} pages into {args.out}")
    # The town's [[meetings.joins]] that no longer apply (identity.join(), only checked here: they're applied when
    # its meetings are saved), reported with the corrections, for the daily alert.
    from pipeline import identity
    joins = load_config(args.town).get("meetings", {}).get("joins", [])
    for problem in identity.join(identity.load(args.data) or {"meetings": {}}, joins, apply=False):
        print(f"::warning::{problem}")
        problems.append(problem)
    if args.report:
        report = {"corrections": list(dict.fromkeys(problems))}
        # For the run record: the upcoming meetings whose agenda gives another start time than their listing.
        export = args.out / "data" / "meetings.json"
        if export.exists():
            town_today = datetime.now(ZoneInfo(load_config(args.town)["site"]["timezone"])).date().isoformat()
            report["agenda_times"] = agenda_time_report(json.loads(export.read_text(encoding="utf-8")), town_today)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for lang, texts in missing.items():
        if texts.get("drafted"):
            print(f"::notice::{i18n.LANGUAGES[lang]}: {len(texts.get('drafted', []))} texts are shown from machine drafts not yet "
                  f"reviewed; python -m pipeline.translate drafts lists them for [strings.{lang}].")
        # New boards and 311 categories appear in the city's data any day: shown in English until the
        # next run drafts them (or the config has them).
        for text in texts["data"]:
            print(f"::warning::{i18n.LANGUAGES[lang]}: {text!r} is shown in English until the next run drafts it, "
                  f"or [strings.{lang}] in config/{args.town}.toml has it.")
        # The config's own text too: shown in English rather than stop both languages publishing
        # (a run that couldn't draft it, with the month's budget spent, drafts it next time).
        for text in texts["config"]:
            print(f"::warning::{i18n.LANGUAGES[lang]}: {text!r}, from config/{args.town}.toml, is shown in English "
                  f"until the next run drafts it, or [strings.{lang}] has it.")


if __name__ == "__main__":
    main()
