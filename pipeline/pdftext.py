"""A posted PDF's own text, for reading and for search.

Agendas and minutes are shown on each meeting page as readable text. Where
the PDF has a text layer, its own words are used, never an AI copy: for a
document from a supported style (STYLES, the software that made it), the text
is laid out as Markdown from the PDF's fonts and positions (headings, lists,
agenda items, and a letterhead), and checked word for word against the text
before it's used. Anything else (another style, a scan with no text, a check
that fails) gets no readable text here; pipeline.summarize then has the AI
transcribe it, within the summary budget, or the page links the original.

plain_text() is every word of the text layer, for search and the street
lookup, whatever the style.

Each function here takes a PDF's bytes, or a Pdf: a PDF read once, whose
readings (pypdf's and pdfplumber's) are made on first use and kept, so a
document's text, roll calls (pipeline/votes.py) and fact check
(pipeline/factcheck.py) read the file once between them.

A style is added once per document software, not per town: every city whose
clerk uses Legistar posts minutes that look the same.
"""

from __future__ import annotations

import io
import re
from collections import Counter, defaultdict

# Bump when the layout rules change, so documents are laid out again.
# 2: Foxit; a word split where its font's subset prefix changes is one word again.
VERSION = 2

# Supported styles: the PDF's Producer (or Creator), as a pattern, and a name.
STYLES = [
    # Granicus Legistar's agendas and minutes ("Meeting Minutes - Final"), made with Crystal Reports.
    (re.compile(r"Crystal", re.I), "legistar"),
    # Foxit PDF Creator, which Manchester's clerk uses for its minutes (posted on CivicClerk).
    (re.compile(r"Foxit", re.I), "foxit"),
]

# A word-for-word check: the laid-out text must hold every word kept from the
# PDF, in order, and hold this share of the letters and digits a second,
# independent reading of the PDF (pypdf's) finds, so neither library's mistake
# can drop text unnoticed. (Letters, not words: the two readings split some
# words differently.)
SECOND_READING_MIN = 0.99
WORD = re.compile(r"[A-Za-z0-9]+")


# Scanners and copiers that recognize the text of what they scan: their text is
# often wrong, so their PDFs are treated as scans and read by the model.
SCANNERS = re.compile(r"\b(RICOH|KONICA|MINOLTA|bizhub|Canon|Xerox|SHARP|Kyocera|EPSON|Brother|Lexmark|"
                      r"Hewlett-Packard|HP|Fujitsu|ScanSnap|Paperport|scan)\b", re.I)


class Pdf:
    """A PDF read once: pypdf's reader and pdfplumber's lines of it (lines()) are made when first asked for and
    kept, with what reading it raised, so each is made once however many of this module's functions, and
    pipeline/votes.py's and pipeline/factcheck.py's, are given it."""

    def __init__(self, data: bytes):
        self.data = data
        self._reader = None
        self._lines = None
        # Each page's share covered by images, and whether it's a drawing, read with its lines (image_shares(),
        # drawings()).
        self._image_shares = None
        self._drawings = None
        self._plain_text = None

    def reader(self):
        """pypdf's reader of the PDF; raises what making it raised, each time it's asked for."""
        if self._reader is None:
            from pypdf import PdfReader
            try:
                self._reader = PdfReader(io.BytesIO(self.data))
            except Exception as e:
                self._reader = e
        if isinstance(self._reader, Exception):
            raise self._reader
        return self._reader


def read(pdf: bytes | Pdf) -> Pdf:
    """The PDF as a Pdf: the one given, or its bytes read anew."""
    return pdf if isinstance(pdf, Pdf) else Pdf(pdf)


def made_by(pdf: bytes | Pdf) -> str:
    try:
        meta = read(pdf).reader().metadata or {}
    except Exception:
        return ""
    return f"{meta.get('/Producer') or ''} {meta.get('/Creator') or ''}".strip()


def page_texts(pdf: bytes | Pdf) -> list[str] | None:
    """The text of each page, running headers and footers left out, for a PDF made
    with text (not a scan, nor a scanner's own recognized text); None otherwise."""
    pdf = read(pdf)
    if SCANNERS.search(made_by(pdf)):
        return None
    try:
        rows = lines(pdf)
    except Exception:
        return None
    if sum(len(r["text"]) for r in rows) < 200:
        return None
    kept, _ = _drop_running(rows)
    pages = max(r["page"] for r in rows) + 1
    return ["\n".join(r["text"] for r in kept if r["page"] == p) for p in range(pages)]


def style(pdf: bytes | Pdf) -> str | None:
    """The supported style the PDF was made with, or None."""
    software = made_by(pdf)
    return next((name for pattern, name in STYLES if pattern.search(software)), None)


def plain_text(pdf: bytes | Pdf) -> str:
    """Every word of the PDF's text layer, page by page ("" for a scan)."""
    pdf = read(pdf)
    if pdf._plain_text is None:
        try:
            pdf._plain_text = "\n".join((page.extract_text() or "").strip() for page in pdf.reader().pages).strip()
        except Exception:
            pdf._plain_text = ""
    return pdf._plain_text


def font_name(word: dict) -> str:
    """A word's font without its subset prefix: 'ABCDEF+ArialMT' -> 'ArialMT'."""
    return word["fontname"].split("+")[-1]


def joined(words: list[dict]) -> list[dict]:
    """Words of one line, left to right, with any word split where its font changes only in name
    made one again: Foxit embeds a font twice, as 'ArialMT' and as the subset 'ABCDEF+ArialMT', and
    a word can start in one and end in the other ("Progra" "m"). The two pieces touch; words
    apart by a space never do."""
    out = []
    for w in words:
        prev = out[-1] if out else None
        if (prev and font_name(prev) == font_name(w) and round(prev["size"], 1) == round(w["size"], 1)
                and prev["fontname"] != w["fontname"] and -0.5 < w["x0"] - prev["x1"] < 0.1 * w["size"]):
            out[-1] = {**prev, "text": prev["text"] + w["text"], "x1": w["x1"]}
        else:
            out.append(w)
    return out


def lines(pdf: bytes | Pdf) -> list[dict]:
    """Each line of text, top to bottom, with its main font and size, where it starts,
    where its main text starts (after a label in another font), and where each word starts. A line with two pieces far
    apart (a letterhead's left and right columns) is two lines. Each call gives lines of its own, which the caller
    may change; a Pdf's are read from the file once (raising, each time, what reading them raised)."""
    pdf = read(pdf)
    if pdf._lines is None:
        try:
            pdf._lines, pdf._image_shares, pdf._drawings = _lines(pdf.data)
        except Exception as e:
            pdf._lines = e
    if isinstance(pdf._lines, Exception):
        raise pdf._lines
    return [dict(row) for row in pdf._lines]


def image_shares(pdf: bytes | Pdf) -> list[float]:
    """Each page's share of its area that images cover (0 to 1), read with its lines (lines()); raises as lines()
    does."""
    pdf = read(pdf)
    lines(pdf)
    return list(pdf._image_shares)


def image_share(page) -> float:
    """The share of a pdfplumber page's area its images cover, each clipped to the page (overlaps counted twice,
    up to the whole page)."""
    width, height = float(page.width), float(page.height)
    if width <= 0 or height <= 0:
        return 0.0
    covered = 0.0
    for image in page.images:
        x0, x1 = max(float(image["x0"]), 0.0), min(float(image["x1"]), width)
        top, bottom = max(float(image["top"]), 0.0), min(float(image["bottom"]), height)
        covered += max(x1 - x0, 0.0) * max(bottom - top, 0.0)
    return min(covered / (width * height), 1.0)


def _lines(pdf: bytes) -> tuple[list[dict], list[float], list[bool]]:
    import pdfplumber
    out, shares, drawn = [], [], []
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        for p, page in enumerate(doc.pages):
            shares.append(image_share(page))
            drawn.append(len(page.curves) + len(page.lines) + len(page.rects) > DRAWN_SHAPES)
            rows = defaultdict(list)
            for w in page.extract_words(extra_attrs=["fontname", "size"]):
                key = next((k for k in rows if abs(k - w["top"]) < 2.0), w["top"])
                rows[key].append(w)
            for top in sorted(rows):
                words = joined(sorted(rows[top], key=lambda w: w["x0"]))
                pieces, piece = [], [words[0]]
                for w in words[1:]:
                    if w["x0"] - piece[-1]["x1"] > 3 * w["size"]:
                        pieces.append(piece)
                        piece = [w]
                    else:
                        piece.append(w)
                pieces.append(piece)
                for ws in pieces:
                    fonts = Counter((w["fontname"].split("+")[-1], round(w["size"], 1)) for w in ws)
                    main = max(fonts, key=lambda f: sum(len(w["text"]) for w in ws
                                                        if (w["fontname"].split("+")[-1], round(w["size"], 1)) == f))
                    tx = next(w["x0"] for w in ws if (w["fontname"].split("+")[-1], round(w["size"], 1)) == main)
                    out.append({"page": p, "y": -top, "x": ws[0]["x0"], "tx": tx, "font": main[0], "size": main[1],
                                "bold": "Bold" in main[0], "text": " ".join(w["text"] for w in ws),
                                "xs": [w["x0"] for w in ws]})
    return out, shares, drawn


# A page's text layer is taken as its words when a second, independent reading of the page (pypdf's) agrees with it, each
# finding at least this share of the other's letters and digits; when most of its characters are letters, digits and
# spaces (MOSTLY_WORDS: not symbols or a font's private characters); and when it holds no glyph pdfplumber couldn't map
# to a character ("(cid:12)").
PAGE_READING_MIN = 0.9
MOSTLY_WORDS = 0.6
UNMAPPED = re.compile(r"\(cid:\d+\)")


def pages(pdf: bytes | Pdf) -> list[dict] | None:
    """Each page of a PDF made with text (not a scanner's: page_texts()), for sending as text: {"text": its every line,
    top to bottom, running headers and footers kept; "image_share": what images cover (image_shares()); "read": whether
    its text is its words (read_alike()); "drawn": whether it has what its text doesn't hold: a drawing of many vector
    shapes (DRAWN_SHAPES: a plan, a chart, text turned to outlines), or annotations other than links (a stamp, a form's
    fields, a note, a redaction)}. None for a scanner's PDF, or one that can't be read."""
    pdf = read(pdf)
    if SCANNERS.search(made_by(pdf)):
        return None
    try:
        rows, shares, second, drawn = lines(pdf), image_shares(pdf), pdf.reader().pages, drawings(pdf)
        if len(second) != len(shares):
            return None
        out = []
        for p, share in enumerate(shares):
            text = "\n".join(r["text"] for r in rows if r["page"] == p)
            out.append({"text": text, "image_share": share, "read": read_alike(text, second[p].extract_text() or ""),
                        "drawn": drawn[p] or annotated(second[p])})
    except Exception:
        return None
    return out


def read_alike(text: str, second: str) -> bool:
    """Whether a page's text holds its words: no unmapped glyphs, mostly letters, digits and spaces (MOSTLY_WORDS), and
    the two readings' letters and digits each found in the other (PAGE_READING_MIN). A page with no text in either
    reading has none to get wrong (and is sent as its image: pipeline/summarize.py's image_page())."""
    if UNMAPPED.search(text):
        return False
    visible = [c for c in text if not c.isspace()]
    if visible and sum(c.isalnum() or c in ".,;:'\"()-$%&/" for c in visible) / len(visible) < MOSTLY_WORDS:
        return False
    theirs = Counter(c for c in second.lower() if c.isalnum())
    ours = Counter(c for c in text.lower() if c.isalnum())
    if not theirs or not ours:
        return not theirs and not ours
    found = lambda a, b: sum(min(n, b[c]) for c, n in a.items()) / sum(a.values())
    return found(theirs, ours) >= PAGE_READING_MIN and found(ours, theirs) >= PAGE_READING_MIN


# A page with more vector shapes than this (curves, and lines and rectangles) is a drawing: a plan, a chart, a map, or
# text turned to outlines, which its text layer doesn't hold. A table's rules, a form's boxes and a letterhead's lines
# come to far fewer.
DRAWN_SHAPES = 300


def drawings(pdf: bytes | Pdf) -> list[bool]:
    """Whether each page is a drawing (DRAWN_SHAPES), read with its lines (lines()); raises as lines() does."""
    pdf = read(pdf)
    lines(pdf)
    return list(pdf._drawings)


def annotated(page) -> bool:
    """Whether a pypdf page has annotations other than links (a stamp, a form's fields, a note, a redaction): what's
    drawn there isn't in its text layer."""
    try:
        annots = page.get("/Annots")
        annots = annots.get_object() if annots is not None else []
        return any(a.get_object().get("/Subtype") not in ("/Link", "/Popup") for a in annots)
    except Exception:
        return True


def words(text: str) -> list[str]:
    return [w.lower() for w in WORD.findall(text)]


def _drop_running(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Running headers and footers (the same text, numbers aside, in the same place among
    the first or last three lines of most pages) and page numbers: (kept, dropped)."""
    pages = max((r["page"] for r in rows), default=0) + 1
    by_page = defaultdict(list)
    for i, r in enumerate(rows):
        by_page[r["page"]].append(i)
    edge = {i for idx in by_page.values() for i in idx[:3] + idx[-3:]}
    # The same words in the same place: a title at the top of page 1 isn't the
    # footer that repeats its words at the bottom of every page.
    shape = lambda r: (re.sub(r"\d+", "#", r["text"]), round(r["y"] / 12))
    seen = Counter(shape(rows[i]) for i in edge)
    repeated = {t for t, n in seen.items() if pages > 1 and n >= max(2, pages // 2)}
    kept, dropped = [], []
    for i, r in enumerate(rows):
        running = i in edge and (shape(r) in repeated or re.fullmatch(r"(Page )?\d+( of \d+)?", r["text"], re.I) is not None)
        (dropped if running else kept).append(r)
    return kept, dropped


def layout(rows: list[dict]) -> str:
    """Lines (running headers and footers already removed) as Markdown. Every line's text is
    used, once, in order; only how lines are joined and marked differs."""
    if not rows:
        return ""
    body = Counter(r["size"] for r in rows if not r["bold"]).most_common(1)
    body = body[0][0] if body else rows[0]["size"]
    numbered = re.compile(r"^\d{1,2}\.\s")
    heading_size = max((r["size"] for r in rows if r["bold"] and numbered.match(r["text"])), default=None)
    first = next((i for i, r in enumerate(rows) if heading_size and r["size"] == heading_size
                  and r["bold"] and numbered.match(r["text"])), 0)
    widest = defaultdict(int)
    for r in rows:
        widest[(r["font"], r["size"])] = max(widest[(r["font"], r["size"])], len(r["text"]))

    md = []
    # The letterhead, in order: lines in large type as a title, the rest as short runs.
    run, run_font = [], None
    for r in rows[:first]:
        font = "title" if r["size"] >= body + 3 else r["font"]
        if run and font != run_font:
            md.append(("# " if run_font == "title" else "") + " · ".join(run))
            run = []
        run.append(r["text"])
        run_font = font
    if run:
        md.append(("# " if run_font == "title" else "") + " · ".join(run))

    block, kind = [], None

    def flush():
        nonlocal block, kind
        if block:
            if kind == "list":
                md.append("\n".join("- " + t for t in block))
            elif kind == "heading":
                md.append("## " + " ".join(block))
            elif kind == "subheading":
                md.append("### " + " ".join(block))
            elif kind == "item":
                number, *rest = block
                md.append(f"**{number}** " + " ".join(rest))
            else:
                md.append(" ".join(block))
        block, kind = [], None

    prev = None
    for r in rows[first:]:
        text = r["text"]
        short = len(text) < 0.75 * widest[(r["font"], r["size"])]
        is_heading = r["bold"] and r["size"] >= (heading_size or body + 1)
        sub = is_heading and heading_size is not None and r["size"] != heading_size
        is_item = re.match(r"^\d{2,4}-\d{2}\b", text) is not None
        gap = prev is not None and (r["page"] != prev["page"] or abs(prev["y"] - r["y"]) > 1.8 * r["size"])
        same_style = prev is not None and prev["font"] == r["font"] and abs(prev["tx"] - r["tx"]) < 6
        # A line that only continues the one before: a list of names, a label's value.
        continues = (prev is not None and prev["font"] == r["font"] and not gap and block
                     and block[-1].rstrip().endswith((",", "-", " to", " of", " the", " and")))
        if is_heading:
            want = "subheading" if sub else "heading"
            if kind == want and not gap:
                block.append(text)
            else:
                flush()
                block, kind = [text], want
        elif is_item:
            flush()
            block, kind = re.split(r"\s+", text, maxsplit=1), "item"
        elif continues and kind in ("para", "item"):
            block.append(text)
        elif kind == "item" and same_style:
            block.append(text)
        elif kind == "list" and same_style and text[:1].islower():
            # The last "item" wraps onto this line: it began a paragraph.
            last = block.pop()
            flush()
            block, kind = [last, text], "para"
        elif kind in ("para", "list") and same_style and not (gap and r["page"] == prev["page"]):
            ends = block[-1].rstrip()[-1:] in ".:;?!\""
            if prev["short"] and not ends:
                # A short line that doesn't end a sentence: one line of a list.
                if kind == "para" and len(block) == 1:
                    kind = "list"
                if kind == "list":
                    block.append(text)
                else:
                    flush()
                    block, kind = [text], "list"
            elif kind == "list" and not short:
                flush()
                block, kind = [text], "para"
            elif kind == "list":
                flush()
                block, kind = [text], "para"
            elif ends and prev["short"]:
                flush()
                block, kind = [text], "para"
            else:
                block.append(text)
        else:
            flush()
            block, kind = [text], "para"
        prev = {**r, "short": short}
    flush()
    return "\n\n".join(md)


def readable(pdf: bytes | Pdf) -> tuple[str | None, str]:
    """(Markdown, why) for a PDF of a supported style whose layout passes the check;
    (None, why not) otherwise."""
    pdf = read(pdf)
    made_with = style(pdf)
    if not made_with:
        return None, "not a supported style"
    try:
        rows = lines(pdf)
    except Exception as e:
        return None, f"couldn't be read: {e}"
    if sum(len(r["text"]) for r in rows) < 200:
        return None, "little or no text layer"
    kept, dropped = _drop_running(rows)
    text = layout(kept)
    # Every kept word, once, in order.
    if words(text.replace("·", " ")) != words(" ".join(r["text"] for r in kept)):
        return None, "the laid-out text doesn't match the PDF's words"
    # And a second, independent reading of the PDF agrees.
    second = Counter(c for c in plain_text(pdf).lower() if c.isalnum())
    # The running headers and footers are left out on purpose; they count as kept here.
    ours = Counter(c for c in (text + " ".join(r["text"] for r in dropped)).lower() if c.isalnum())
    ratio = sum(min(n, ours[c]) for c, n in second.items()) / sum(second.values()) if second else 0.0
    if ratio < SECOND_READING_MIN:
        return None, f"a second reading of the PDF differs ({ratio:.0%} the same)"
    return text, made_with
