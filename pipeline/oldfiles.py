"""Two kinds of file a town posts as an agenda or minutes that the archive reads besides a PDF and a Word .docx: the
older binary Word file (.doc, Word 97 to 2003) and an email saved as a file (.eml). Each is kept, as a .docx is
(pipeline/wordfile.py), as a PDF of its text: as_pdf() gives that, and hands any other file to wordfile.as_pdf().

A .doc is a Compound File (an OLE2 file holding streams, as a small file system), read here with the standard library
alone: its WordDocument stream's File Information Block gives the piece table (the Clx, in the 0Table or 1Table
stream), which says where each run of the main document's text is and whether it's one byte a character (cp1252) or
two (UTF-16). Paragraph marks end paragraphs, a table's cells are joined by " | ", and a field's code is left out for
its result. Formatting, headers, footers, footnotes and images are left out. A file that's encrypted, from Word 95 or
before, or another Office file (an Excel .xls, an Outlook .msg) stays a file of a kind that isn't read
(wordfile.Unreadable), as does one whose structure doesn't hold together.

An .eml is a message's headers and body (RFC 5322). Its text is its subject, sender and date, then its first
text/plain part, or, without one, its first text/html part's paragraphs (html_paragraphs(), the standard library's parser: an
email's HTML is any HTML, and a parser reads it in linear time). Attachments aren't
read: a message whose only text is in an attachment has nothing kept, and is a file of a kind that isn't read.

Only the archive (pipeline/document_archive.py) reads these; the daily readers keep to wordfile.as_pdf().
"""

from __future__ import annotations

import email
import email.policy
import html.parser
import re
import struct

from pipeline import wordfile

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# Sector numbers with a meaning of their own in a Compound File's allocation table.
FREE, END_OF_CHAIN, FAT_SECTOR, DIFAT_SECTOR = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFC
# A .doc's File Information Block: a Word 97 or later file's nFib is at least this (Word 95's is 0x0065-0x0068).
WORD97_NFIB = 0x00C1
# The FIB's flags: the file is encrypted (fEncrypted), and its table stream is 1Table, not 0Table (fWhichTblStm).
F_ENCRYPTED, F_WHICH_TABLE = 0x0100, 0x0200
# Where the Clx's offset and size are among the FIB's pairs (FibRgFcLcb97's fcClx), and the main text's length among
# its longs (FibRgLw97's ccpText).
CLX_PAIR, CCP_TEXT_LONG = 33, 3
# Above this many sectors, a stream's chain is taken as broken (a loop), not followed: 1 GB of 512-byte sectors.
MAX_SECTORS = 2 * 1024 * 1024


class Broken(ValueError):
    """A Compound File, or a .doc in one, whose structure doesn't hold together."""


def compound_streams(content: bytes, wanted: tuple[str, ...]) -> dict[str, bytes]:
    """The streams of a Compound File named in wanted, by name (the first entry of each name), whatever their size.
    Raises Broken for a file whose header, tables or directory can't be followed."""
    if not content.startswith(OLE_MAGIC) or len(content) < 512:
        raise Broken("not a Compound File")
    sector_shift, mini_shift = struct.unpack_from("<HH", content, 0x1E)
    if sector_shift not in (9, 12) or mini_shift != 6:
        raise Broken("a Compound File's sector size isn't one it can have")
    size, mini_size = 1 << sector_shift, 1 << mini_shift
    fat_count, first_dir = struct.unpack_from("<II", content, 0x2C)
    cutoff, first_mini_fat, mini_fat_count, first_difat, difat_count = struct.unpack_from("<IIIII", content, 0x38)

    def sector(n: int) -> bytes:
        start = (n + 1) * size
        if n >= MAX_SECTORS or start >= len(content):
            raise Broken(f"sector {n} is past the file's end")
        return content[start:start + size]

    fat_sectors = [s for s in struct.unpack_from("<109I", content, 0x4C) if s not in (FREE, END_OF_CHAIN)]
    # The DIFAT's chain, at most as many sectors as the file has, and never one twice (a loop).
    next_difat, seen = first_difat, set()
    while next_difat not in (FREE, END_OF_CHAIN) and len(seen) < difat_count:
        if next_difat in seen or len(seen) > len(content) // size:
            raise Broken("the DIFAT's chain runs round in a loop")
        seen.add(next_difat)
        entries = struct.unpack(f"<{size // 4}I", sector(next_difat))
        fat_sectors += [s for s in entries[:-1] if s not in (FREE, END_OF_CHAIN)]
        next_difat = entries[-1]
    # A FAT sector listed twice, or more of them than the file has sectors, isn't a FAT that holds together: one
    # sector listed again and again would make a table far larger than the file.
    fat_sectors = fat_sectors[:fat_count]
    if len(set(fat_sectors)) != len(fat_sectors) or len(fat_sectors) > len(content) // size:
        raise Broken("the FAT lists a sector twice, or more sectors than the file has")
    fat = []
    for s in fat_sectors:
        fat += struct.unpack(f"<{size // 4}I", sector(s))

    def chain(start: int, table: list[int]) -> list[int]:
        found = []
        while start not in (END_OF_CHAIN, FREE):
            if start >= len(table) or len(found) > min(len(table), MAX_SECTORS):
                raise Broken("a stream's chain runs past its table, or round in a loop")
            found.append(start)
            start = table[start]
        return found

    directory = b"".join(sector(s) for s in chain(first_dir, fat))
    entries = []
    for at in range(0, len(directory) - 127, 128):
        name_bytes = struct.unpack_from("<H", directory, at + 0x40)[0]
        kind = directory[at + 0x42]
        start, length = struct.unpack_from("<IQ", directory, at + 0x74)
        if sector_shift == 9:
            length &= 0xFFFFFFFF  # a version 3 file's high half isn't used
        name = directory[at:at + max(name_bytes - 2, 0)].decode("utf-16-le", "replace")
        entries.append((name, kind, start, length))
    if not entries or entries[0][1] != 5:
        raise Broken("a Compound File without its root entry")
    root = entries[0]
    mini_stream = b"".join(sector(s) for s in chain(root[2], fat))[:root[3]]
    mini_fat = []
    for s in chain(first_mini_fat, fat)[:mini_fat_count]:
        mini_fat += struct.unpack(f"<{size // 4}I", sector(s))
    streams = {}
    for name, kind, start, length in entries[1:]:
        if kind != 2 or name in streams or name not in wanted:
            continue
        if length < cutoff:
            data = b"".join(mini_stream[s * mini_size:(s + 1) * mini_size] for s in chain(start, mini_fat))
        else:
            data = b"".join(sector(s) for s in chain(start, fat))
        if len(data) < length:
            raise Broken(f"the {name} stream is shorter than its entry says")
        streams[name] = data[:length]
    return streams


def doc_text(content: bytes) -> str:
    """The main document's text of a Word 97-2003 .doc, its characters as Word keeps them (paragraph marks "\\r",
    cell and row marks "\\x07", field marks "\\x13", "\\x14", "\\x15"). Raises Broken for any other file, or one that
    can't be read: encrypted, from Word 95 or before, or with a piece table that doesn't hold together."""
    streams = compound_streams(content, ("WordDocument", "0Table", "1Table"))
    word = streams.get("WordDocument")
    if word is None or len(word) < 0x22:
        raise Broken("a Compound File without a WordDocument stream (not a Word file)")
    ident, nfib = struct.unpack_from("<HH", word, 0)
    flags = struct.unpack_from("<H", word, 0x0A)[0]
    if ident != 0xA5EC or nfib < WORD97_NFIB:
        raise Broken("a Word file from before Word 97")
    if flags & F_ENCRYPTED:
        raise Broken("an encrypted Word file")
    table = streams.get("1Table" if flags & F_WHICH_TABLE else "0Table")
    if table is None:
        raise Broken("a Word file without its table stream")
    # FibBase (32 bytes), then csw and its shorts, cslw and its longs, cbRgFcLcb and its pairs.
    at = 32
    csw = struct.unpack_from("<H", word, at)[0]
    at += 2 + csw * 2
    cslw = struct.unpack_from("<H", word, at)[0]
    if cslw <= CCP_TEXT_LONG:
        raise Broken("a Word file's FIB without its text's length")
    ccp_text = struct.unpack_from("<i", word, at + 2 + CCP_TEXT_LONG * 4)[0]
    at += 2 + cslw * 4
    pairs = struct.unpack_from("<H", word, at)[0]
    if pairs <= CLX_PAIR:
        raise Broken("a Word file's FIB without its piece table")
    fc_clx, lcb_clx = struct.unpack_from("<II", word, at + 2 + CLX_PAIR * 8)
    clx = table[fc_clx:fc_clx + lcb_clx]
    # The Clx: any Prc (0x01, a 2-byte size, its bytes), then the Pcdt (0x02, a 4-byte size, the PlcPcd).
    i = 0
    while i < len(clx) and clx[i] == 0x01:
        grpprl = struct.unpack_from("<h", clx, i + 1)[0]
        if grpprl < 0:
            raise Broken("a Word file's piece table has a Prc of negative size")
        i += 3 + grpprl
    if i + 5 > len(clx) or clx[i] != 0x02:
        raise Broken("a Word file's piece table can't be found")
    plc = clx[i + 5:i + 5 + struct.unpack_from("<I", clx, i + 1)[0]]
    pieces = (len(plc) - 4) // 12
    if pieces < 1 or ccp_text < 0:
        raise Broken("a Word file's piece table is empty")
    cps = struct.unpack_from(f"<{pieces + 1}i", plc, 0)
    # The text is no longer than the stream it's kept in (one byte a character at least): a ccpText past that, with
    # pieces that read the same bytes again and again, would make a text far larger than the file.
    out, left = [], min(ccp_text, len(word))
    for n in range(pieces):
        if left <= 0:
            break
        count = min(cps[n + 1] - cps[n], left)
        if count < 0:
            raise Broken("a Word file's piece table goes backward")
        fc = struct.unpack_from("<I", plc, (pieces + 1) * 4 + n * 8 + 2)[0]
        if fc & 0x40000000:
            start = (fc & ~0x40000000) // 2
            out.append(word[start:start + count].decode("cp1252", "replace"))
        else:
            out.append(word[fc:fc + count * 2].decode("utf-16-le", "replace"))
        left -= count
    return "".join(out)


# Word's characters that aren't text: a picture or an object's anchor, an annotation's reference, a page or
# section break, and a hyphen that only shows at a line's end.
NOT_TEXT = str.maketrans({"\x01": None, "\x05": None, "\x08": None, "\x1f": None, "\x0c": "\r", "\x1e": "-",
                          "\x0b": "\n", "\xa0": " "})


def without_field_codes(text: str) -> str:
    """Word's fields as their results: a field's code (from its \\x13 to its \\x14, or to its \\x15 where it has no
    result) left out, nested fields too."""
    # Each open field, whether it's still in its code; and how many of them are.
    out, fields, in_code = [], [], 0
    for c in text:
        if c == "\x13":
            fields.append(True)
            in_code += 1
        elif c == "\x14" and fields:
            if fields[-1]:
                fields[-1] = False
                in_code -= 1
        elif c == "\x15" and fields:
            in_code -= fields.pop()
        elif not in_code:
            out.append(c)
    return "".join(out)


def doc_paragraphs(content: bytes) -> list[str]:
    """A .doc's paragraphs in order, a table row as one line, its cells separated by " | " (as wordfile.paragraphs()
    gives a .docx's)."""
    text = without_field_codes(doc_text(content)).translate(NOT_TEXT)
    # A cell ends with \x07; a row ends with one more (its own mark): the second ends the row's line.
    text = text.replace("\x07\x07", "\x07\r")
    found = []
    for line in text.split("\r"):
        if "\x07" in line:
            line = " | ".join(c.strip() for c in line.split("\x07") if c.strip())
        found.append(line)
    while found and not found[-1].strip():
        found.pop()
    return found


# The headers that begin a saved message: an .eml starts with one of them, and has a From and one of the others.
MESSAGE_HEADERS = ("received", "return-path", "from", "to", "date", "subject", "message-id", "mime-version",
                   "x-", "content-type", "thread-topic", "delivered-to", "reply-to", "sender", "cc")
HEADER_LINE = re.compile(rb"^([A-Za-z][A-Za-z0-9-]*):[ \t]")


def is_message(content: bytes) -> bool:
    """Whether a file is an email saved as a file (.eml): headers first (its first line one of MESSAGE_HEADERS'), with
    a From and a Date, Subject or MIME-Version."""
    head = content[:16384].lstrip(b"\xef\xbb\xbf")
    first = HEADER_LINE.match(head)
    if not first or not first.group(1).decode().lower().startswith(MESSAGE_HEADERS):
        return False
    block = re.split(rb"\r?\n\r?\n", head, maxsplit=1)[0]
    names = {m.group(1).decode().lower() for m in re.finditer(rb"(?m)^([A-Za-z][A-Za-z0-9-]*):", block)}
    return "from" in names and bool(names & {"date", "subject", "mime-version"})


def message_paragraphs(content: bytes) -> list[str]:
    """An .eml's subject, sender and date, then its body: its first text/plain part, else its first text/html part's
    paragraphs. No body text at all gives none."""
    message = email.message_from_bytes(content, policy=email.policy.default)
    body = None
    for preference in ("plain", "html"):
        try:
            part = message.get_body(preferencelist=(preference,))
        except (KeyError, LookupError):
            part = None
        if part is None:
            continue
        try:
            text = part.get_content()
        except (LookupError, ValueError, AssertionError):
            text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        if not isinstance(text, str):
            continue
        body = text.splitlines() if preference == "plain" else html_paragraphs(text)
        if any(line.strip() for line in body):
            break
        body = None
    if body is None:
        return []
    head = [f"{name}: {message[name]}" for name in ("Subject", "From", "Date") if message[name]]
    return [*head, "", *body]


# The tags that end a line of an HTML body's text, and those whose content isn't text.
BLOCK_TAGS = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "blockquote",
              "pre", "hr", "section", "article", "header", "footer"}
HIDDEN_TAGS = {"script", "style", "head", "title"}


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.line, self.hidden = [], [], 0

    def end_line(self):
        self.lines.append(" ".join("".join(self.line).split()))
        self.line = []

    def handle_starttag(self, tag, attrs):
        if tag in HIDDEN_TAGS:
            self.hidden += 1
        elif tag in BLOCK_TAGS:
            self.end_line()

    def handle_endtag(self, tag):
        if tag in HIDDEN_TAGS:
            self.hidden = max(self.hidden - 1, 0)
        elif tag in BLOCK_TAGS:
            self.end_line()

    def handle_data(self, data):
        if not self.hidden:
            self.line.append(data)


def html_paragraphs(text: str) -> list[str]:
    """An HTML body's lines of text, a block (a paragraph, a list item, a row) a line, empty ones left out."""
    parser = _Text()
    parser.feed(text)
    parser.close()
    parser.end_line()
    return [line for line in parser.lines if line]


def as_pdf(content: bytes, url: str) -> tuple[bytes, str | None]:
    """A downloaded file as a PDF and what it was converted from: a .doc's text ("doc"), an .eml's ("eml"), else as
    wordfile.as_pdf() gives it (a .docx's text, or a PDF as it is). A .doc or .eml with no text to keep, or that can't
    be read, is wordfile.Unreadable: a file of a kind that isn't read, not tried again."""
    if content.startswith(OLE_MAGIC):
        try:
            found = doc_paragraphs(content)
        except (Broken, struct.error, IndexError, ValueError) as e:
            raise wordfile.Unreadable(f"{url}: a file of a kind that isn't read ({e})") from None
        if not any(p.strip() for p in found):
            raise wordfile.Unreadable(f"{url}: a Word (.doc) file with no text")
        return wordfile.text_pdf(found, "Publick (from a Word document)"), "doc"
    if is_message(content):
        try:
            found = message_paragraphs(content)
        # A message nested too deep for the parser, or a character reference too long to be a number.
        except (RecursionError, ValueError, LookupError, TypeError) as e:
            raise wordfile.Unreadable(f"{url}: an email (.eml) that can't be read ({type(e).__name__})") from None
        if not any(p.strip() for p in found):
            raise wordfile.Unreadable(f"{url}: an email (.eml) with no text of its own")
        return wordfile.text_pdf(found, "Publick (from an email)"), "eml"
    return wordfile.as_pdf(content, url)
