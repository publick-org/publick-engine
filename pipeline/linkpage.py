"""Parser for a page that links each meeting's documents, one link a document.

Some school districts post their board's agendas and minutes as files (usually
Google Drive files) linked from one page of their website, with no post or
calendar entry a meeting. Three layouts are read:

- A table with a row a meeting. Methuen Public Schools' "Meetings, Documents
  and Recordings" page (Finalsite) has, under a tab for each school year, rows
  of a date ("2026-10-13"), the meeting's name ("Business Meeting", "Policy
  Subcommittee", "Finance Subcommittee - CANCELLED"), and links labelled
  "Posting", "Agenda", "Minutes" and "Video" (a YouTube recording, or a Drive
  file). A cell with nothing posted yet repeats its column's heading
  ("Packet", "Minutes") as plain text.
- A list of links, each naming its meeting. Waltham Public Schools' "Minutes
  and Documentation" page (ParentSquare SmartSites) has, under each month,
  links like "September 16, 2026 Agenda", "September 16, 2026 Agenda
  (Español)", "September 16, 2026 Minutes", "June 10, 2026 Special Meeting",
  "June 10 2026 Special Meeting Minutes", and a Drive folder of "Additional
  Resources".
- Lines of dates, each with its documents under it. Nashua School District's
  "BOE Meeting Agendas and Minutes" page (Finalsite) has, under each month, a
  line "August 24, 2026 - Public Hearing" or "July 13, 2026 (Special BOE)",
  then a list of links labelled "Agenda and Attachments", "Minutes",
  "Non-Public Minutes". Its committees each have a page of their own, the same
  shape ([page_meetings.pages] maps each to its board).
- A table whose links are labelled only with their meeting's date, with the
  column they're in saying what they are. Westbrook School Department's School
  Committee page (Apptegy) has, under "Meeting Information 2025-2026", rows of
  a date and two links both labelled "January 14, 2026", under the columns
  "AGENDA/BACK-UP INFORMATION" and "APPROVED MINUTES"; its committees' pages
  have "Agenda & Information" and "Finance Meeting Report". Above the table, a
  "Meeting Announcement" names the next meeting ("The Westbrook School
  Committee will meet on Wednesday, October 14, 2026 at 7:00 PM in Room 114 at
  Westbrook High School") and links its agenda ("AGENDA & Back Up
  Informaton"), as a line of a date with its documents under it.

- Columns, each a board's. Biddeford Schools' "Agendas and Minutes" page
  (Apptegy) has a row of four headings ("School Committee", "Standing
  Committee on Finance/Building & Grounds", "Advisory Committee on
  Curriculum", "Advisory Committee on Policy") and under it a row of four
  columns, each an accordion of school years with a link a meeting, its label
  the meeting's date and time ("October 28, 2026(7:00pm)"), to its packet, a
  Google Doc. [page_meetings] columns maps a heading to its board, and each
  column is read as a page of that board's meetings (apptegy.column_meetings).

- A folder of files, a board's year of agendas or minutes. Manchester School
  District's documents (Apptegy, /documents/.../<folder id>) list each file by
  the name it was given ("2026-10-13 BOSC Agenda", "2026-9-16 Finance and
  Facilities Minutes"), in the page's Nuxt payload, not as links
  (apptegy.folder()). Only the files that are an agenda or minutes are read,
  newest first, so a memo or handout filed with them isn't taken for a
  meeting; and a folder of years ("2024", "2025", "2026", or school years,
  "2026-2027") is read through the years from since on
  (apptegy.year_folders(); the caller reads them). Sutton Public Schools'
  files are named by their meeting's date alone ("November 9, 2026"), each in
  an "Agendas" or "Minutes" folder inside its school year: a file named by a
  date alone is the kind its folder's name says (apptegy.folder_kind()), and
  the caller reads a year's folders of one kind with it
  (apptegy.kind_folders()).

- A blog, a post a meeting. Montpelier Roxbury Public Schools' "2026 Agendas &
  Meeting Documents" page (Squarespace) lists posts titled by their meeting's
  date ("12-16-2026 Agenda and Meeting Docs", "12-2-26 Agenda and Meeting
  Docs"), each linking "Agenda" (a Google Doc) and "Meeting Docs" (a Drive
  folder), and its "2026 Minutes" page posts titled "11-18-2026 Minutes"
  linking "Minutes". Each post is an entry: its date and name from its title,
  its links from its body, never from its meta, which gives the day it was
  posted (blog_posts).

A link inside a table row belongs to that row's meeting; any other link with a
date in its label is an entry of its own; and a document link without one
belongs to the last short line of text with a date before it. An entry's date is the first date in its text, written out
("September 16, 2026", "Sept. 16 2026"), as "2026-09-16", or in figures, month first: with
slashes and a two- or four-digit year (Hamden Public Schools' "10/13/26"), with dots and a two- or
four-digit year ("10.07.26", "05.06.2026", as Bristol Public Schools titles its minutes), or with
dashes and a four-digit year ("10-14-2026", "9-9-2026": Winooski School District's "Agenda
10-14-2026 WSD Regular Board Meeting"). Its meeting's
name is the rest of the text: for a row, its cells without their links'
labels and without cells that only repeat their column's heading; for a link,
its label without the date and the words "agenda" and "minutes"; for a line,
the rest of the line. A board whose page names one meeting a day in more than
one way (Westbrook's announcement, and the row of the same date in the year's
table, with no name at all) sets one_meeting_a_day: its entries of a date are
then one meeting of their board, whatever else their text says. Entries of
the same date and name are one meeting, so "June 10, 2026 Special Meeting"
and "June 10 2026 Special Meeting Minutes" are documents of one meeting, and
"September 16, 2026 Agenda" and "September 16, 2026 Minutes" of another.
Words that name a meeting one way on its agenda and another on its minutes
(Winooski's agenda "WSD Regular Board Meeting", minutes "Regular Board
Meeting") are left out of that comparison by name_ignore_pattern.

A district can post its agendas on one page and its minutes on another
(Winooski's): other_pages are read with the page, as one list.

A city department's page posts one board's minutes among much else (boston.gov's
Zoning Board of Appeal page: its hearing dates, guides, events, and a "Last
updated" date). `sections`, a pattern of headings, reads only the parts of a
page under the headings it matches, each to the next heading of the same or a
higher level (the ZBA's "Meeting minutes" and "Full Board Meeting Videos").
Such pages leave out what the section says, and on a page read by its sections
(only there, where a line is a section's or a drawer's heading, not a page's
title or footer): a label with no year under a line
that names only one ("2026", a drawer of the Licensing Board's "Voting
Minutes": "Voting Minutes: Thursday, January 8") is dated in that year where
its weekday says which day it is; a label with only a month and a year ("BBAC
January 2026", the Back Bay Architectural Commission's) is dated by its
file's name, where that names a day of that month ("(1_14_26) Back Bay -
Approved Meeting Minutes.pdf"); and a dated document link whose label names
no kind of document is the kind a short line before it names, if it names
only one ("2026 meeting minutes").

An Apptegy short link (aptg.co/...), as South Burlington School District
labels some agendas and minutes, redirects to its file; the caller resolves
it (resolve), and the file it leads to is the document, as a link to it would
be.

What each link is comes from its label: minutes if it matches the town's
minutes_pattern (default "minutes"), an agenda if it matches agenda_pattern
(default "agenda"); a YouTube link is the meeting's recording. A link in a
table labelled only with a date is named by its column's heading instead, so
Westbrook's "January 14, 2026" under "APPROVED MINUTES" is the minutes, and
one under "Finance Meeting Report" is a link of that name. Waltham's
agenda_pattern also takes "Special Meeting", "Budget Workshop" and "Public
Hearing", the names it gives those meetings' agendas. Other links (postings,
packets, folders, videos on Drive) are kept with the meeting as links.
"""

from __future__ import annotations

import html
import re
from datetime import date
from urllib.parse import unquote, urljoin, urlsplit

from pipeline import agenda_minutes, apptegy, dates, finalsite, packets
from pipeline.meeting_names import find_board, parse_name, words

SOURCE = "page"
# What a page of [page_meetings.pages] may set of its own, over the table's (pipeline/fetch_page_meetings.py).
PAGE_SETTINGS = ("source_name", "one_meeting_a_day", "exclude_pattern", "name_ignore_pattern", "other_pages",
                 "sections", "child_pages")

ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
CELL = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.S | re.I)
LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
# The page outside its tables, a piece at a time: a link, a tag, or text.
TOKEN = re.compile(r'(?P<link><a\b[^>]*\bhref="(?P<href>[^"]+)"[^>]*>(?P<label>.*?)</a>)|(?P<tag><[^>]+>)|(?P<text>[^<]+)',
                   re.S | re.I)
# Tags that end a line of text.
BLOCK_TAG = re.compile(r"</?(?:p|div|li|ul|ol|h[1-6]|br|section|header|article|table|dt|dd)\b", re.I)
# A line longer than this is a paragraph, not a meeting's heading. Westbrook's committee
# announcements run to 125 characters ("The Policy Committee will meet on Wednesday, October 28, 2026
# at 5:00 PM in room 114 at Central Office (117 Stroudwater Street)").
HEADING_LENGTH = 160
# A Google Drive folder: a link to a meeting's files, never itself saved.
DRIVE_FOLDER = re.compile(r"^https://drive\.google\.com/drive/(?:u/\d+/)?folders/", re.I)
# Words in a link's label that say which document it is, not which meeting.
MOVED_FROM = re.compile(r"\b(?:rescheduled|moved|postponed)\s+from\b.*", re.I)
DOCUMENT_WORDS = re.compile(r"\b(?:amended|revised|original|draft|approved|agenda|minutes)\b", re.I)
STATUS_IN_NAME = re.compile(r"\b(?:cancell?ed|postponed|rescheduled)\b", re.I)
# Words that name a kind of public body, as meeting_names.words writes them ("Sub-Committee" as "sub committee").
BODY_KIND = re.compile(r" (?:sub ?committees?|committees?|boards?|commissions?|councils?|authority|trustees|task force"
                       r"|working group|teams?) ")


# A heading, its level and its content (sections()).
HEADING = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1\s*>", re.S | re.I)
# A line of text that names a year and no other figure ("2026", "2026 meeting minutes"): the year of the yearless
# labels after it (entries()).
YEAR_LINE = re.compile(r"^\D*\b(20\d\d)\b\D*$")
# A month and a year with no day ("BBAC January 2026"), dated by its link's file name (month_label_date()).
MONTH_YEAR = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(20\d\d)\b")
# A line longer than this names what's under it in more than a heading's words: it doesn't say what kind of
# document the links after it are.
KIND_LINE_LENGTH = 60
# The kinds of document a line can name ("2026 meeting minutes", "2026 agendas"), as a label that names it reads.
KIND_WORDS = {"Minutes": re.compile(r"\bminutes\b", re.I), "Agenda": re.compile(r"\bagendas?\b", re.I)}


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def find_date(value: str) -> dates.Found | None:
    """The first date in a text (pipeline/dates.py): "2026-9-16" (Manchester School District's file
    names), "10/13/26", "10-14-2026" (Winooski School District's labels), "05.06.2026" (Bristol Public
    Schools' minutes), "Sept. 2, 2026". A page's figures with dashes and a two-digit year could be a
    phone number's, so not "10-14-26"."""
    found = dates.find_dates(value, short_dashed_years=False)
    return found[0] if found else None


# Words of a link's label that say it's a meeting's document (label_date).
NAMES_A_DOCUMENT = re.compile(r"\b(?:minutes|agenda|posting)\b", re.I)


def label_date(label: str) -> dates.Found | None:
    """The first date in one link's own label: as find_date, and, in a label that names its document
    ("Minutes 10 21 26", Rockport Public Schools' School Committee minutes; "Agenda", "Posting"), also
    figures with spaces as the date reader takes them (pipeline/dates.py: month, day and two-digit year
    as the label's last words and not after a figure, or a year first). A label that names no document
    ("Policy 5 1 25", "Bus Route 3 4 26") could be a number's, and so could a page's other text, so
    neither is read so: an undated link under a dated line stays that line's meeting's."""
    found = find_date(label)
    if found or not NAMES_A_DOCUMENT.search(label):
        return found
    return next(iter(dates.find_dates(label, short_dashed_years=False, spaced=True)), None)


def month_label_date(label: str, url: str) -> dates.Found | None:
    """A label with a month and a year but no day ("BBAC January 2026"): the date its link's file name gives
    ("(1_14_26) Back Bay - Approved Meeting Minutes.pdf"), where that is a day of that month, at the label's month
    and year (so the rest of the label is the meeting's name). None for any other label, or a file name that
    doesn't date it so."""
    for found in MONTH_YEAR.finditer(label):
        month = dates.month_number(found.group(1), exact=True)
        if month is None:
            continue
        named = dates.find_date(unquote(urlsplit(url).path.rsplit("/", 1)[-1]))
        if named and (named.year, named.month) == (int(found.group(2)), month):
            return dates.Found(named, found.start(), found.end())
    return None


def sections(page: str, pattern: str | None) -> str:
    """The parts of a page under the headings whose text matches pattern ([page_meetings] sections), each from its
    heading to the next heading of the same or a higher level; the whole page without a pattern, nothing where no
    heading matches."""
    if not pattern:
        return page
    headings = list(HEADING.finditer(page))
    parts = []
    for i, heading in enumerate(headings):
        if not re.search(pattern, text(heading.group(2)), re.I):
            continue
        level = int(heading.group(1))
        end = next((h.start() for h in headings[i + 1:] if int(h.group(1)) <= level), len(page))
        if not parts or heading.start() >= parts[-1][1]:
            parts.append((heading.start(), end))
    return "".join(f"<div>{page[start:end]}</div>" for start, end in parts)


def time_of(value: str) -> str | None:
    """A meeting's time, where an entry gives one ("6:00 PM", "6 p.m.", "6:30pm"): '6:00 PM' -> '18:00'."""
    return dates.parse_clock(value)


def links_in(fragment: str, page_url: str) -> list[dict]:
    return [{"url": urljoin(page_url, html.unescape(url).strip()), "text": text(label)}
            for url, label in LINK.findall(fragment) if not url.startswith(("#", "mailto:", "tel:", "javascript:"))]


def only_a_date(label: str) -> bool:
    """Whether a link's label is a date and nothing else ("January 14, 2026", "2026-01-14")."""
    dated = label_date(label)
    return bool(dated) and not re.sub(r"[\W_]+", "", without(label, dated))


def row_links(row: str, headings: list[str], page_url: str) -> list[dict]:
    """A table row's links, in order. A link labelled only with a date (Westbrook's "January 14, 2026")
    says nothing of what it is: its column's heading does ("APPROVED MINUTES"), and is its label. So
    does a cell's one link whose cell, read as one word, is a date ("J" and a link "anuary 14, 2026").
    A row whose cells can't be matched to its links (a link outside any cell) keeps its links' own
    labels."""
    links = links_in(row, page_url)
    by_cell = []
    for i, cell in enumerate(CELL.findall(row)):
        in_cell = links_in(cell, page_url)
        whole = len(in_cell) == 1 and only_a_date(html.unescape(re.sub(r"<[^>]+>", "", cell)))
        by_cell += [(i, link, whole or only_a_date(link["text"])) for link in in_cell]
    if [link for _, link, _ in by_cell] != links:
        return links
    return [{**link, "text": headings[i]} if dated and i < len(headings) and headings[i] else link
            for i, link, dated in by_cell]


def without(value: str, found: dates.Found | None) -> str:
    return value if found is None else value[:found.start] + " " + value[found.end:]


def tidy(value: str) -> str:
    """A meeting's name: its words, without stray punctuation around them ("(Special BOE)" ->
    "Special BOE")."""
    value = re.sub(r"^[\s\-–:*,.]+|[\s\-–:*,.]+$", "", value)
    if re.fullmatch(r"\([^()]*\)", value):
        value = value[1:-1]
    return re.sub(r"\s{2,}", " ", value).strip()


def row_name(row: str, headings: list[str], columns: list[str] | None = None) -> str:
    """A table row's meeting name: its cells without the date, their links' labels, any cell
    that only repeats its column's heading (a cell with nothing posted yet), and a note marked with
    an asterisk next to a document ("Minutes *pending approval of BOE", Hamden's), which goes when
    the minutes are approved. With columns (headings,
    [page_meetings] name_columns), only those columns' cells: a page whose document cells have words
    of their own ("Agenda and Zoom Link (News Post, PDF) and Meeting Minutes", Medford's), which
    change as documents are posted."""
    parts = []
    wanted = {words(c) for c in columns or []}
    for i, cell in enumerate(CELL.findall(row)):
        heading = headings[i] if i < len(headings) else ""
        if wanted and words(heading) not in wanted:
            continue
        value = text(LINK.sub(" ", cell))
        value = text(without(value, find_date(value)))
        value = tidy(re.sub(r"\*.*", " ", value)) if value.startswith("*") else value
        if value and words(value) != words(heading):
            parts.append(value)
    return tidy(" ".join(parts))


# A link whose quotes are escaped (href=\\\"...\\\"): the page's content is HTML inside a JSON
# string in a script, as on Worcester Public Schools' Apptegy site.
ESCAPED_LINK = re.compile(r'<a\b[^>]*\bhref=\\+"')


def readable(page: str) -> str:
    """The page's HTML to read: without its scripts and styles, or, for a page whose content is HTML
    escaped inside a script's JSON, that HTML with its quotes and slashes read back (its scripts kept,
    since the content is in one)."""
    if not ESCAPED_LINK.search(page):
        return re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    page = re.sub(r"<style\b.*?</style>", " ", page, flags=re.S | re.I)
    return re.sub(r'\\+/', "/", re.sub(r'\\+"', '"', page))


def as_links(page: str, settings: dict) -> str:
    """The page to read: an Apptegy document folder as the list of links its files would be (a file named by
    its date alone, in a folder named for one kind of document, labelled with that kind); an Apptegy page with
    accordion panels as its content with each panel's title a heading above it (apptegy.content_html(): Andover
    Public Schools' "December 10, 2026", a meeting's documents in its panel); any other page as it is."""
    items = apptegy.folder(page)
    if items is None:
        return apptegy.content_html(page) or page
    return apptegy.folder_links(items, lambda name: kind_of(name, settings),
                                apptegy.folder_kind(apptegy.folder_name(page)))



# A Squarespace blog's list of posts: an <article class="BlogList-item ..."> a post, its title a link to the post
# (<a class="BlogList-item-title">), then its body, then its meta (Blog-meta: category, author, the date it was
# posted, tags).
BLOG_POST = re.compile(r'<article\b[^>]*\bclass="[^"]*\bBlogList-item\b[^"]*"[^>]*>', re.I)
# The title: a link, or a heading around one, of class BlogList-item-title.
BLOG_TITLE = re.compile(r'<(a|h[1-6])\b[^>]*\bclass="[^"]*\bBlogList-item-title\b[^"]*"[^>]*>(.*?)</\1>', re.S | re.I)
BLOG_META = re.compile(r'<div\b[^>]*\bclass="[^"]*\bBlog-meta\b', re.I)
ARTICLE_TAG = re.compile(r"<(/?)article\b", re.I)
# Words a post's title gives its documents, not its meeting, with the "and" joining them to the agenda or
# minutes: "Agenda and Meeting Docs", "Agenda & Meeting Documents", "Special Meeting Packet".
POST_DOCUMENTS = re.compile(r"(?:(?:\band|&)\s+(?:meeting\s+)?)?\b(?:docs|documents|packet)\b", re.I)
JOINER = re.compile(r"^(?:and|&)\s+|\s+(?:and|&)$", re.I)
TITLE_HREF = re.compile(r'\bhref="([^"]+)"', re.I)


def post_end(page: str, start: int, next_start: int | None) -> int | None:
    """Where the post starting at start ends: after its own </article>, counting the articles inside it, and
    never past the next post. None for a post whose end the page doesn't give."""
    depth = 0
    for tag in ARTICLE_TAG.finditer(page, start, next_start if next_start is not None else len(page)):
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            close = page.find(">", tag.end())
            return close + 1 if close >= 0 else None
    return next_start


def blog_posts(page: str, page_url: str) -> tuple[list[dict], list[tuple[int, int]]]:
    """A Squarespace blog's posts as entries, one a post (Montpelier Roxbury Public Schools' "2026 Agendas &
    Meeting Documents" and "2026 Minutes": a post a meeting, titled "12-16-2026 Agenda and Meeting Docs" or
    "12-2-26 Agenda and Meeting Docs", its body linking "Agenda" and "Meeting Docs"), and the span of each
    post read, for the caller to leave out. The date and name are the title's: a title is a meeting's own
    words, so its figures with dashes and a two-digit year are a date, where elsewhere on a page they could be
    a phone number's. The name leaves out the words that name the post's documents, so a day's agenda and
    minutes posts name one meeting. The links are the body's, not the title's or a "Read More" to the post's
    own page, nor the meta's (its tags, the date it was posted). A post without a title with a date in it, or
    whose end the page doesn't give, isn't read here: its links are read as any other's. Only the page's own
    posts are read, not its older pages ("Older Posts")."""
    found, spans = [], []
    starts = [m.start() for m in BLOG_POST.finditer(page)]
    for i, start in enumerate(starts):
        end = post_end(page, start, starts[i + 1] if i + 1 < len(starts) else None)
        if end is None:
            continue
        post = page[start:end]
        title = BLOG_TITLE.search(post)
        label = text(title.group(2)) if title else ""
        dated = next(iter(dates.find_dates(label)), None)
        if not dated:
            continue
        own = TITLE_HREF.search(title.group(0))
        own = urljoin(page_url, html.unescape(own.group(1)).strip()) if own else None
        body = post[title.end():]
        meta = BLOG_META.search(body)
        # A link labelled only with a date ("06-17-2026" in a post titled "06-17-2026 Minutes") is what the
        # title says the post holds.
        links = [{**link, "text": label} if post_date_only(link["text"]) else link
                 for link in links_in(body[:meta.start()] if meta else body, page_url) if link["url"] != own]
        rest = without(label, dated)
        name = tidy(JOINER.sub("", tidy(POST_DOCUMENTS.sub(" ", DOCUMENT_WORDS.sub(" ", rest)))))
        found.append({"start": start, "date": dated.day.isoformat(), "name": "" if words(name) == " meeting " else name,
                      "time": time_of(rest), "links": links, "raw": label})
        spans.append((start, end))
    return found, spans


def post_date_only(label: str) -> bool:
    """Whether a link's label is a date and nothing else, read as a post's title is ("12-2-26")."""
    dated = next(iter(dates.find_dates(label)), None)
    return bool(dated) and not re.sub(r"[\W_]+", "", without(label, dated))


def blank(page: str, spans: list[tuple[int, int]]) -> str:
    """The page with each span left out, as a block tag and spaces of the same length: the text before and
    after it stay lines of their own, and every other position stays where it was."""
    for start, end in spans:
        page = page[:start] + ("<p>" + " " * (end - start - 3))[:end - start] + page[end:]
    return page


def entries(page: str, page_url: str, name_columns: list[str] | None = None, settings: dict | None = None) -> list[dict]:
    """Each table row with a link, each Squarespace blog post (blog_posts), and each link outside them: its
    date (or None), the meeting's name, any time it gives, and its links, in the page's order."""
    page = readable(page)
    found, spans = blog_posts(page, page_url)
    page, headings, last, last_table = blank(page, spans), [], None, -1
    for row in ROW.finditer(page):
        links = row_links(row.group(1), headings, page_url)
        cells = [text(c) for c in CELL.findall(row.group(1))]
        if not links:
            # A row of headings, kept to tell an empty cell ("Minutes") from a meeting's name, and to
            # say what a link labelled only with a date is. A row with no text at all is a spacer.
            if any(cells) and not find_date(" ".join(cells)):
                headings = cells
            continue
        raw = text(row.group(1))
        # A row with no year whose weekday says it ("Monday, October 26"): in the year of the row before it in
        # its table (another table's could be another year's).
        table = page.rfind("<table", 0, row.start())
        last = last if table == last_table else None
        last_table = table
        by_weekday = None if find_date(raw) or not last else dates.weekday_date(raw, near=last)
        dated = by_weekday or find_date(raw)
        last = dated.day if dated else last
        name = row_name(row.group(1), headings, name_columns)
        if by_weekday:
            name = tidy(" ".join(name.replace(raw[by_weekday.start:by_weekday.end], " ").split()))
        found.append({"start": row.start(), "date": dated.day.isoformat() if dated else None,
                      "name": name, "time": time_of(without(raw, dated)),
                      "links": links, "raw": raw})
    outside = ROW.sub(lambda m: " " * len(m.group(0)), page)
    heading, buffer = None, []
    # The year a line names alone ("2026"), for a label with none after it; and the one kind of document a short
    # line names ("2026 meeting minutes"), for a dated label that names none.
    year, kind_line = None, None
    # Only a page read by its sections ([page_meetings] sections): there, a line is the section's own heading or
    # a drawer's, not a page's title, its navigation or its footer, which would say nothing of the links after it.
    in_sections = bool((settings or {}).get("sections"))

    def flush(at: int):
        # A short line of text with a date ("August 24, 2026 - Public Hearing") heads the
        # undated links after it, until the next such line.
        nonlocal heading, year, kind_line
        line = " ".join(" ".join(buffer).split())
        buffer.clear()
        dated = find_date(line) if len(line) <= HEADING_LENGTH else None
        if dated:
            rest = without(line, dated)
            heading = {"start": at, "date": dated.day.isoformat(), "name": tidy(rest), "time": time_of(rest), "links": [],
                       "raw": line}
            found.append(heading)
        elif in_sections and line and len(line) <= KIND_LINE_LENGTH:
            if named := YEAR_LINE.match(line):
                year = int(named.group(1))
            kinds = [k for k, said in KIND_WORDS.items() if said.search(line)]
            if len(kinds) == 1:
                kind_line = kinds[0]

    for token in TOKEN.finditer(outside):
        tag, words_ = token.group("tag"), token.group("text")
        if words_ is not None:
            buffer.append(html.unescape(words_))
        elif tag is not None:
            if BLOCK_TAG.match(tag):
                flush(token.start())
        else:
            flush(token.start())
            label, url = text(token.group("label")), html.unescape(token.group("href")).strip()
            if url.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            target = {"url": urljoin(page_url, url), "text": label}
            dated = label_date(label)
            if not dated and year:
                # "Voting Minutes: Thursday, January 8", in a year a line before it names, and only that year.
                dated = dates.weekday_date(label, near=date(year, 7, 2))
                dated = dated if dated and dated.day.year == year else None
            if not dated and in_sections and is_document(target["url"], settings or {}):
                dated = month_label_date(label, target["url"])
            if dated and kind_line and not kind_of(label, settings or {}) and is_document(target["url"], settings or {}):
                # "BBAC January 2026" under "2026 meeting minutes": "Minutes: BBAC January 2026".
                target["text"] = f"{kind_line}: {label}"
            if dated:
                rest = without(label, dated)
                found.append({"start": token.start(), "date": dated.day.isoformat(), "name": tidy(DOCUMENT_WORDS.sub(" ", rest)),
                              "time": time_of(rest), "links": [target], "raw": label})
            elif heading and (is_document(target["url"], settings or {}) or finalsite.recording(target["url"])
                              or (apptegy.SHORT_LINK.match(target["url"]) and kind_of(label, settings or {}))):
                # A short link labelled as an agenda or minutes ("Agenda and Meeting Materials", aptg.co/...) is
                # one, once meetings() has it followed; one labelled otherwise (a presentation) isn't followed.
                heading["links"].append(target)
    flush(len(outside))
    found = [e for e in found if e["links"]]
    return [{k: v for k, v in e.items() if k != "start"} for e in sorted(found, key=lambda e: e["start"])]


def slug(value: str) -> str:
    return "-".join(words(re.sub(r"[^A-Za-z0-9]+", " ", value)).split())


def meeting_key(name: str, ignore: str | None = None) -> str:
    """What tells a day's meetings apart, the same when the district later marks one cancelled or
    amended: 'Finance Subcommittee - CANCELLED' -> 'finance subcommittee'. Words matching ignore
    ([page_meetings] name_ignore_pattern) are left out too."""
    if ignore:
        name = re.sub(ignore, " ", name, flags=re.I)
    name = STATUS_IN_NAME.sub(" ", DOCUMENT_WORDS.sub(" ", MOVED_FROM.sub(" ", name)))
    return words(re.sub(r"[^A-Za-z]+", " ", name))


def is_page_document(url: str, settings: dict) -> bool:
    """Whether a link is a document posted as a web page, by [page_meetings] page_documents, a pattern of
    such pages' addresses (Cambridge Public Schools' agendas, "view_agenda.php?meetingID=592"): saved as a
    PDF of the page's text (pipeline/htmlfile.py), where any other link that isn't a file is kept as a link."""
    pattern = settings.get("page_documents")
    return bool(pattern and re.search(pattern, url, re.I))


def is_document(url: str, settings: dict) -> bool:
    """A link that is one of a meeting's documents: a file (finalsite.is_document) or a page of page_documents."""
    return finalsite.is_document(url) or is_page_document(url, settings)


def kind_of(label: str, settings: dict) -> str | None:
    """"minutes", "agenda" or None, by the town's patterns for a link's label (minutes first,
    so "Special Meeting Minutes" is minutes where "Special Meeting" is an agenda). An underscore parts a label's
    words, as a file's name has them ("10-1-2026 SC Minutes_")."""
    label = label.replace("_", " ")
    if re.search(settings.get("minutes_pattern", r"\bminutes\b"), label, re.I):
        return "minutes"
    if re.search(settings.get("agenda_pattern", r"\bagenda\b"), label, re.I) and not re.search(r"\baddend", label, re.I):
        return "agenda"
    return None


def meeting_fields(links: list[dict], settings: dict) -> dict:
    """What a meeting's links are: its agenda and minutes (agenda_url, minutes_url; documents_url
    is the agenda), its recording (video_id, and video_start in seconds), its packet where a file's
    label names one (packet_url, the first: pipeline/packets.py), and every other link, kept as
    `links` with the page's own label. The page lists the newest first, so the first
    listed of each wins ("Amended Agenda" above "Agenda", "Agenda - 2" above "Agenda - 1"), and
    the others are kept as links."""
    fields, others = {}, []
    for link in links:
        video = finalsite.recording(link["url"])
        kind = kind_of(link["text"], settings) if is_document(link["url"], settings) else None
        if video and "video_id" not in fields:
            fields.update(video)
        elif kind and f"{kind}_url" not in fields:
            fields[f"{kind}_url"] = link["url"]
        else:
            if (kind in (None, "agenda") and packets.FIELD not in fields and finalsite.is_document(link["url"])
                    and packets.is_packet(link["text"])):
                # A packet's file ("Agenda Packet" below the meeting's "Agenda" too), kept by the document archive
                # (pipeline/packets.py), and as a link as before.
                fields[packets.FIELD] = link["url"]
            if link not in others:
                others.append(link)
    if fields.get("agenda_url"):
        fields["documents_url"] = fields["agenda_url"]
    fields["links"] = others
    return packets.with_packet(fields, fields.pop(packets.FIELD, None))


def names_another_body(name: str, default: str | None) -> bool:
    """Whether an entry's name names a kind of body the default board's name hasn't ("Curriculum Subcommittee"
    or "Negotiation Team" for "School Committee", "Town Council/ School Board Joint Session" for "Derry School
    Board"). A name with only the board's own kind ("Emergency Board Meeting", "Finance Committee" for "School
    Committee") is the board's, as is its own name, whole or as its last words ("School Board" for "Derry
    School Board"), which is taken out first."""
    text = words(name)
    own = words(default or "").split()
    for start in range(max(len(own) - 1, 1)):
        text = text.replace(" " + " ".join(own[start:]) + " ", " ")
    # The whole board meeting as a committee is the board's.
    text = text.replace(" committee of the whole ", " ")
    own_kinds = {kind_word(m.group(0)) for m in BODY_KIND.finditer(words(default or ""))}
    return any(kind_word(m.group(0)) not in own_kinds for m in BODY_KIND.finditer(text))


def kind_word(match: str) -> str:
    """'sub committees' -> 'subcommittee': one spelling of a kind of body."""
    kind = match.strip().replace(" ", "")
    return kind[:-1] if kind.endswith("s") and kind != "trustees" else kind


def meetings(page: str, page_url: str, settings: dict, board: str | None = None,
             more: list[tuple[str, str]] = (), resolve=None, given: list[dict] = ()) -> tuple[list[dict], list[str]]:
    """The page's meetings, newest listed first as the page lists them, each with its date, board,
    name, status, whether it's special, its time if given, and its documents (as
    meeting_fields gives them); and the entries with a document but no date, or no
    board, reported rather than guessed at: an entry naming another kind of body than [page_meetings]
    body's (names_another_body) is a board's only where [page_meetings.bodies] maps it to one. Links whose label matches exclude_pattern (a
    translation, say) are left out. `board` is the board of a page of one board's meetings
    ([page_meetings.pages]): every meeting on it is that board's, and its key names it, so
    two boards' meetings on one day are kept apart. `more`, (page, address) pairs, are read
    with the page as one list ([page_meetings] other_pages); `given`, entries as entries() gives them, read
    elsewhere (a meeting's own page: sharpschool.meeting_entry()), are listed with them. resolve(url), if given, is where a
    short link (apptegy.SHORT_LINK) leads, or None; it's asked only for entries dated from `since` on. With
    [page_meetings] columns, an Apptegy page's columns are read instead, each as a page of its board's
    meetings (apptegy.column_meetings). With one_meeting_a_day, a date's entries are one meeting of
    their board, keyed by the date (and the page's board), whatever their names; the shortest name is
    the meeting's (a table row's, over an announcement's sentence)."""
    if board is None and settings.get("columns"):
        # An Apptegy page whose columns are each a board's (apptegy.column_meetings).
        return apptegy.column_meetings(page, settings["columns"],
                                       lambda column, column_board: meetings(column, page_url, settings, column_board,
                                                                             resolve=resolve))
    exclude, ignore = settings.get("exclude_pattern"), settings.get("name_ignore_pattern")
    one_a_day = settings.get("one_meeting_a_day", False)
    bodies, default = ({}, board) if board else (settings.get("bodies", {}), settings.get("body"))
    grouped, unrecognized = {}, []
    # Only the page's parts under headings that sections matches, where it's set.
    # Read after a page's escaped HTML is read back (readable()), so its headings are tags.
    part = lambda p: sections(readable(p), settings.get("sections")) if settings.get("sections") else p
    listed = entries(as_links(part(page), settings), page_url, settings.get("name_columns"), settings)
    for other, url in more:
        listed += entries(as_links(part(other), settings), url, settings.get("name_columns"), settings)
    listed += list(given)
    for entry in listed:
        links = [link for link in entry["links"] if not (exclude and re.search(exclude, link["text"], re.I))]
        if resolve and entry["date"] and entry["date"] >= str(settings.get("since", "")):
            links = [{**link, "url": resolve(link["url"]) or link["url"]} if apptegy.SHORT_LINK.match(link["url"]) else link
                     for link in links]
        documents = [link for link in links if is_document(link["url"], settings) or finalsite.recording(link["url"])]
        # A dated entry whose agenda or minutes is a Drive folder (Derry's of October 27, 2026: "agenda" and
        # "attachments" folders, and a video) is still a meeting: listed, its folders kept as links, never
        # downloaded.
        folders = [link for link in links if DRIVE_FOLDER.search(link["url"]) and kind_of(link["text"], settings)]
        if not documents and not (folders and entry["date"]):
            continue
        name = entry["name"]
        # Another body's entry [page_meetings.bodies] doesn't map is reported, not filed under the default board;
        # one from before since isn't kept either way, so isn't reported.
        another = (not board and names_another_body(name, default)
                   and not (entry["date"] and entry["date"] < str(settings.get("since", ""))))
        body = find_board(name, [], bodies) or (None if another else default)
        if not entry["date"] or not body:
            unrecognized.append(entry["raw"])
            continue
        key = (entry["date"], slug(body) if one_a_day and not board else "" if one_a_day else meeting_key(name, ignore))
        meeting = grouped.setdefault(key, {"date": entry["date"], "name": name, "body": body, "time": None, "links": [],
                                           "names": []})
        meeting["names"].append(name)
        if one_a_day and len(name) < len(meeting["name"]):
            meeting["name"] = name
        meeting["time"] = meeting["time"] or entry["time"]
        meeting["links"].extend(links)
    found = []
    for (day, key), m in grouped.items():
        # "Rescheduled from 8/10" says this is the meeting's new date: it takes place.
        info = parse_name(MOVED_FROM.sub(" ", m["name"]).strip() or m["body"], [], bodies)
        # Entries taken as one meeting (one_meeting_a_day): a status any of them gives ("CANCELLED" in an
        # announcement whose table row doesn't say it) is the meeting's, though the shortest name is shown.
        said = [parse_name(MOVED_FROM.sub(" ", n).strip() or m["body"], [], bodies)["status"] for n in m["names"]]
        status = next((s for s in said if s != "scheduled"), info["status"])
        special = bool(re.search(r"\bspecial\b", m["name"], re.I)) and "special" not in words(m["body"]).split()
        fields = meeting_fields(m["links"], settings)
        name_key = "-".join(key.split()) or ("" if board and one_a_day else "meeting")
        page_key = "-".join(p for p in (slug(board), name_key) if p) if board else name_key
        found.append({"key": f"{day}-{page_key}", "date": day, "body": m["body"],
                      "name": m["name"], "status": status, "special": special,
                      "start_time": m["time"], **fields})
    return found, unrecognized


# ---- The town's config ------------------------------------------------------------------

def check(config: dict) -> None:
    """A town's [page_meetings] table, checked when its config is loaded."""
    settings = config.get("page_meetings")
    if settings is None:
        return
    where = f"[page_meetings] in config/{config['slug']}.toml"
    missing = [key for key in ("page_url", "source_name", "since", "body") if not settings.get(key)]
    if missing:
        raise SystemExit(f"{where} needs {', '.join(missing)}: the page that links the documents, the district's "
                         "name, the first meeting date to collect, and the board its meetings are of.")
    if not re.match(r"https?://", str(settings["page_url"])):
        raise SystemExit(f'{where}: page_url must be the page\'s address, like "https://www.example.k12.ma.us/minutes".')
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(settings["since"])):
        raise SystemExit(f'{where}: since must be a date, like "2026-07-01".')
    bodies = settings.get("bodies", {})
    if not isinstance(bodies, dict) or not all(isinstance(v, str) and v for v in bodies.values()):
        raise SystemExit(f'{where}: bodies must map names on the page to board names, like '
                         '"Policy Subcommittee" = "School Committee Policy Subcommittee".')
    pages = settings.get("pages", {})
    page_example = ('like "https://www.example.k12.nh.us/board/policy" = "Board of Education Policy Committee", or to a '
                    'table of the board and the page\'s own settings, like { board = "School Committee", source_name = '
                    '"Example School District", one_meeting_a_day = false }')
    if not isinstance(pages, dict) or not all(re.match(r"https?://", str(url)) and (isinstance(b, str) and b or isinstance(b, dict))
                                              for url, b in pages.items()):
        raise SystemExit(f"{where}: pages must map the address of a page of one board's meetings to that board, {page_example}.")
    for url, page in pages.items():
        if not isinstance(page, dict):
            continue
        what = f"{where}: the page {url}"
        unknown = set(page) - {"board", *PAGE_SETTINGS}
        if unknown or not (isinstance(page.get("board"), str) and page["board"]):
            raise SystemExit(f"{what} needs a board, and may set only {', '.join(PAGE_SETTINGS)}"
                             + (f" (not {', '.join(sorted(unknown))})" if unknown else "") + f": {page_example}.")
        if "source_name" in page and not (isinstance(page["source_name"], str) and page["source_name"]):
            raise SystemExit(f"{what}: source_name must name who posts the page's documents.")
        for key in ("one_meeting_a_day", "child_pages"):
            if not isinstance(page.get(key, False), bool):
                raise SystemExit(f"{what}: {key} must be true or false.")
        if not isinstance(page.get("other_pages", []), list) or not all(re.match(r"https?://", str(u))
                                                                        for u in page.get("other_pages", [])):
            raise SystemExit(f"{what}: other_pages must list addresses of more pages of its board's documents.")
        for key in ("exclude_pattern", "name_ignore_pattern", "sections"):
            if key in page:
                try:
                    re.compile(page[key])
                except (re.error, TypeError) as e:
                    raise SystemExit(f"{what}: {key} isn't a regular expression ({e}).") from None
    others = settings.get("other_pages", [])
    if not isinstance(others, list) or not all(re.match(r"https?://", str(url)) for url in others):
        raise SystemExit(f'{where}: other_pages must list the addresses of more pages of the board\'s documents, like '
                         '["https://www.example.org/board/minutes/"].')
    for key in ("agenda_pattern", "minutes_pattern", "exclude_pattern", "name_ignore_pattern", "page_documents",
                "sections"):
        if key in settings:
            try:
                re.compile(settings[key])
            except (re.error, TypeError) as e:
                raise SystemExit(f"{where}: {key} isn't a regular expression ({e}).") from None
    for key in ("recheck_days", "max_documents_per_run", "max_child_pages_per_run"):
        if key in settings and not (isinstance(settings[key], int) and settings[key] > 0):
            raise SystemExit(f"{where}: {key} must be a whole number of at least 1.")
    for key in ("one_meeting_a_day", "child_pages"):
        if not isinstance(settings.get(key, False), bool):
            raise SystemExit(f"{where}: {key} must be true or false.")
    # The settings of one platform or one way of posting, read by its own module.
    apptegy.check_columns(settings, where)
    agenda_minutes.check(settings, where)
