"""A document posted as a web page's text, saved as a PDF of its text.

Everything after a download reads PDFs: the summary, the fact check, the roll calls, the page's text. Some
cities post an agenda or minutes as the text of a web page, with no file: an agenda typed into a ProudCity
meeting's page (pipeline/proudcity.py), a document library's "Online/Text" post (pipeline/wpdocs.py), or an
agenda Granicus publishes as a web page (pipeline/granicus.py).
Such a page is saved as a plain PDF of its paragraphs, list items, headings and table rows, with a text
layer, as a Word file is (pipeline/wordfile.py). Formatting and images are left out; the meeting page
still links the city's own page. A page fetched again with the same text isn't saved again as a new
version (wordfile.unchanged).
"""

from __future__ import annotations

import re

from pipeline import wordfile, wordpress

# Where a block of text ends: a paragraph, a list item, a heading, a table row.
BLOCK_END = re.compile(r"</(?:p|li|h[1-6]|tr|div|blockquote)>", re.I)


def paragraphs(fragment: str) -> list[str]:
    """A fragment's text, a paragraph (or list item, heading, table row) at a time, its line breaks kept,
    with tags, entities and invisible spaces taken out."""
    fragment = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment, flags=re.S | re.I)
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    found = []
    for block in BLOCK_END.split(fragment):
        lines = [" ".join(wordpress.rendered(line).split()) for line in re.sub(r"<[^>]+>", " ", block).split("\n")]
        joined = "\n".join(line for line in lines if line)
        if joined:
            found.append(joined)
    return found


def to_pdf(fragment: str, creator: str = "Publick (from a city web page)") -> bytes:
    """A letter-size PDF of a fragment's paragraphs (paragraphs())."""
    return wordfile.text_pdf(paragraphs(fragment), creator)


# What a downloaded page holds besides its text: its <head> (its title, styles, metadata), which ends at </head>
# or, its end tag left out, at <body>, and comments (Word's conditional ones carry its settings). One left open
# runs to the page's end, so a page is read once whatever it holds.
NOT_TEXT = re.compile(r"<head\b.*?(?:</head\s*>|(?=<body\b)|\Z)|<!--.*?(?:-->|\Z)", re.S | re.I)
CHARSET = re.compile(rb"""<meta\b[^>]*?charset\s*=\s*["']?([\w.:-]+)""", re.I)


def page_pdf(content: bytes, content_type: str = "") -> bytes | None:
    """A PDF of a downloaded web page's body text (to_pdf()), or None for a page whose body has none (an empty page
    with only a title). Its bytes are read in the charset its Content-Type names, else the one its <meta> tag
    names, else UTF-8 (also for a charset Python doesn't know); a byte that isn't is replaced."""
    named = re.search(r"charset=[\"']?([\w.:-]+)", content_type or "", re.I)
    meta = CHARSET.search(content[:4096])
    charset = named.group(1) if named else meta.group(1).decode("ascii") if meta else "utf-8"
    try:
        page = content.decode(charset, errors="replace")
    except LookupError:
        page = content.decode("utf-8", errors="replace")
    page = NOT_TEXT.sub(" ", page)
    return to_pdf(page) if paragraphs(page) else None
