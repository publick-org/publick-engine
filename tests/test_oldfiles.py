"""An older Word file (.doc) and an email saved as a file (.eml), read for their text (pipeline/oldfiles.py)."""

import struct

import pytest

from pipeline import oldfiles, pdftext, wordfile

END, FREE, FAT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
SECTOR, MINI, CUTOFF = 512, 64, 4096


def compound(streams: dict[str, bytes]) -> bytes:
    """A version 3 Compound File holding the streams: those under CUTOFF bytes in its mini stream, as Word writes
    a small table stream, the rest in sectors of their own."""
    sectors, fat = [b""], [FAT]  # sector 0 holds the FAT

    def add(data: bytes) -> int:
        count, start = max(1, -(-len(data) // SECTOR)), len(sectors)
        for i in range(count):
            sectors.append(data[i * SECTOR:(i + 1) * SECTOR].ljust(SECTOR, b"\0"))
        fat.extend([*range(start + 1, start + count), END])
        return start

    mini, mini_fat, starts = b"", [], {}
    for name, data in streams.items():
        if len(data) < CUTOFF:
            count = max(1, -(-len(data) // MINI))
            starts[name] = len(mini_fat)
            mini_fat.extend([*range(len(mini_fat) + 1, len(mini_fat) + count), END])
            mini += data.ljust(count * MINI, b"\0")
    for name, data in streams.items():
        if len(data) >= CUTOFF:
            starts[name] = add(data)
    mini_start = add(mini) if mini else END
    mini_fat_start = add(b"".join(struct.pack("<I", s) for s in mini_fat)) if mini_fat else END

    def entry(name: str, kind: int, start: int, size: int, child: int = FREE, right: int = FREE) -> bytes:
        encoded = name.encode("utf-16-le")
        return (encoded.ljust(64, b"\0") + struct.pack("<HBB", len(encoded) + 2, kind, 1)
                + struct.pack("<III", FREE, right, child) + b"\0" * 36 + struct.pack("<IQ", start, size))

    names = list(streams)
    directory = entry("Root Entry", 5, mini_start, len(mini), child=1)
    for i, name in enumerate(names):
        directory += entry(name, 2, starts[name], len(streams[name]), right=i + 2 if i + 1 < len(names) else FREE)
    first_dir = add(directory)
    fat_sector = b"".join(struct.pack("<I", s) for s in fat).ljust(SECTOR, b"\xff")
    header = (oldfiles.OLE_MAGIC + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
              + struct.pack("<IIIIIIIII", 0, 1, first_dir, 0, CUTOFF, mini_fat_start, 1 if mini_fat else 0, END, 0)
              + struct.pack("<I", 0) + b"\xff" * 4 * 108)
    return header + fat_sector + b"".join(sectors[1:])


def word97(pieces: list[tuple[str, bool]], flags: int = oldfiles.F_WHICH_TABLE, nfib: int = 0x00C1,
           repeat: int = 1) -> bytes:
    """A Word 97 .doc whose main text is the pieces, each kept one byte a character (cp1252) or two (UTF-16); with
    repeat, its piece table lists them that many times over, reading the same bytes again, and its ccpText is the
    largest there is."""
    fib = bytearray(struct.pack("<HH", 0xA5EC, nfib) + b"\0" * 6 + struct.pack("<H", flags) + b"\0" * 20)
    fib += struct.pack("<H", 14) + b"\0" * 28
    longs = [0] * 22
    longs[oldfiles.CCP_TEXT_LONG] = sum(len(t) for t, _ in pieces)
    fib += struct.pack("<H", 22) + struct.pack("<22i", *longs)
    pairs_at = len(fib) + 2
    fib += struct.pack("<H", 93) + b"\0" * 93 * 8
    body, cps, fcs = bytearray(fib.ljust(0x800, b"\0")), [0], []
    for text, compressed in pieces:
        if compressed:
            fcs.append((len(body) * 2) | 0x40000000)
            body += text.encode("cp1252")
        else:
            fcs.append(len(body))
            body += text.encode("utf-16-le")
        cps.append(cps[-1] + len(text))
    if repeat > 1:
        cps = [i * cps[-1] for i in range(len(fcs) * repeat + 1)] if len(fcs) == 1 else cps
        fcs = fcs * repeat
        longs[oldfiles.CCP_TEXT_LONG] = 0x7FFFFFFF
        struct.pack_into("<i", body, 32 + 2 + 28 + 2 + oldfiles.CCP_TEXT_LONG * 4, 0x7FFFFFFF)
    plc = struct.pack(f"<{len(cps)}i", *cps) + b"".join(struct.pack("<HIH", 0, fc, 0) for fc in fcs)
    clx = b"\x01" + struct.pack("<h", 2) + b"\0\0" + b"\x02" + struct.pack("<I", len(plc)) + plc
    table = b"\0" * 16 + clx
    struct.pack_into("<II", body, pairs_at + oldfiles.CLX_PAIR * 8, 16, len(clx))
    return compound({"WordDocument": bytes(body.ljust(CUTOFF, b"\0")),
                     ("1Table" if flags & oldfiles.F_WHICH_TABLE else "0Table"): table})


AGENDA_DOC = word97([
    ("BOARD OF SELECTMEN\rTuesday, January 27, 2026\r\rAGENDA\r", True),
    ("Café permit – vote 5–0 \x13 HYPERLINK \"https://x.example\" \x14the notice\x15\r", False),
    ("Item\x07Vote\x07\x07Budget\x07Yes\x07\x07\x0cAdjourn\r", True),
])


def test_a_word_97_files_paragraphs_and_tables_are_read():
    assert oldfiles.doc_paragraphs(AGENDA_DOC) == [
        "BOARD OF SELECTMEN", "Tuesday, January 27, 2026", "", "AGENDA",
        "Café permit – vote 5–0 the notice", "Item | Vote", "Budget | Yes", "", "Adjourn",
    ]


def test_a_doc_is_kept_as_a_pdf_of_its_text():
    pdf, converted = oldfiles.as_pdf(AGENDA_DOC, "https://town.example/a")
    assert converted == "doc" and pdf.startswith(b"%PDF")
    text = pdftext.plain_text(pdf)
    assert "BOARD OF SELECTMEN" in text and "Budget | Yes" in text and "HYPERLINK" not in text


def test_a_doc_with_its_table_in_0table_and_in_sectors_of_its_own():
    long = "The board voted to approve the minutes of the previous meeting.\r" * 80
    doc = word97([(long, True)], flags=0)
    assert oldfiles.doc_paragraphs(doc)[:2] == ["The board voted to approve the minutes of the previous meeting."] * 2


@pytest.mark.parametrize("content, why", [
    (word97([("Secret\r", True)], flags=oldfiles.F_WHICH_TABLE | oldfiles.F_ENCRYPTED), "encrypted"),
    (word97([("Old\r", True)], nfib=0x0065), "before Word 97"),
    (compound({"Workbook": b"\x09\x08" + b"\0" * 5000}), "not a Word file"),
    (oldfiles.OLE_MAGIC + b" cut short", "not a Compound File"),
    (word97([("\r\r", True)]), "no text"),
])
def test_another_ole2_file_or_one_that_cant_be_read_isnt_read(content, why):
    with pytest.raises(wordfile.Unreadable, match=why):
        oldfiles.as_pdf(content, "https://town.example/a")


def test_a_broken_chain_is_unreadable_not_a_crash():
    doc = bytearray(AGENDA_DOC)
    # The FAT's first entries point past its end.
    struct.pack_into("<II", doc, 512 + 4, 0x7FFFFFF0, 0x7FFFFFF0)
    with pytest.raises(wordfile.Unreadable):
        oldfiles.as_pdf(bytes(doc), "https://town.example/a")


EML = (b"Received: from mail.town.example\r\nFrom: Town Clerk <clerk@town.example>\r\n"
       b"Date: Mon, 2 Mar 2026 09:00:00 -0500\r\nSubject: Licensing Board agenda, March 4\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: multipart/alternative; boundary=b1\r\n\r\n"
       b"--b1\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n1. Call to order\r\n2. Caf\xc3\xa9 license\r\n"
       b"--b1\r\nContent-Type: text/html\r\n\r\n<p>ignored</p>\r\n--b1--\r\n")


def test_an_email_is_kept_as_its_subject_and_body():
    assert oldfiles.is_message(EML)
    assert oldfiles.message_paragraphs(EML) == [
        "Subject: Licensing Board agenda, March 4", "From: Town Clerk <clerk@town.example>",
        "Date: Mon, 02 Mar 2026 09:00:00 -0500", "", "1. Call to order", "2. Café license"]
    pdf, converted = oldfiles.as_pdf(EML, "https://town.example/a")
    assert converted == "eml" and "Call to order" in pdftext.plain_text(pdf)


def test_an_html_only_email_is_read_from_its_paragraphs():
    html = (b"From: clerk@town.example\nSubject: Agenda\nContent-Type: text/html; charset=utf-8\n\n"
            b"<html><body><p>Call to order</p><p>Public hearing</p></body></html>\n")
    assert oldfiles.message_paragraphs(html)[-2:] == ["Call to order", "Public hearing"]


def test_an_email_whose_only_text_is_an_attachment_isnt_read():
    only = (b"From: clerk@town.example\nSubject: Agenda\nMIME-Version: 1.0\n"
            b"Content-Type: multipart/mixed; boundary=b\n\n--b\nContent-Type: application/pdf\n"
            b"Content-Disposition: attachment; filename=a.pdf\nContent-Transfer-Encoding: base64\n\nJVBERi0=\n--b--\n")
    with pytest.raises(wordfile.Unreadable, match="no text"):
        oldfiles.as_pdf(only, "https://town.example/a")


@pytest.mark.parametrize("content", [b"%PDF-1.7 From: x", b"<html>From: x</html>", b"Hello: there\nFrom: x\n\nbody",
                                     b"From: someone\n\nno date or subject"])
def test_other_files_arent_taken_for_an_email(content):
    assert not oldfiles.is_message(content)


def test_a_pdf_or_a_docx_is_as_wordfile_gives_it():
    pdf = wordfile.text_pdf(["An agenda."], "Test")
    assert oldfiles.as_pdf(pdf, "https://town.example/a") == (pdf, None)
    with pytest.raises(wordfile.Unreadable):
        oldfiles.as_pdf(b"\x89PNG\r\n", "https://town.example/a")


def test_a_negative_prc_size_is_unreadable_not_a_hang():
    doc = word97([("Agenda\r", True)])
    at = doc.index(b"\x01\x02\x00\x00\x00\x02")
    broken = doc[:at] + b"\x01\xfd\xff" + doc[at + 3:]
    with pytest.raises(wordfile.Unreadable, match="negative"):
        oldfiles.as_pdf(broken, "https://town.example/a")


def test_a_difat_chain_that_loops_is_unreadable_not_a_hang():
    doc = bytearray(AGENDA_DOC)
    # A DIFAT whose one sector points to itself, and a header that says there are four billion of them.
    loop = len(doc) // SECTOR - 1
    doc += struct.pack(f"<{SECTOR // 4 - 1}I", *([FREE] * (SECTOR // 4 - 1))) + struct.pack("<I", loop)
    struct.pack_into("<II", doc, 0x44, loop, 0xFFFFFFFF)
    with pytest.raises(wordfile.Unreadable, match="loop"):
        oldfiles.as_pdf(bytes(doc), "https://town.example/a")


def test_field_codes_are_left_out_in_linear_time():
    assert oldfiles.without_field_codes("a\x13 PAGE \x14b\x15c\x13 X \x13 Y \x15\x14d\x15") == "abcd"
    many = "\x13\x14" * 200_000 + "x" * 200_000
    assert oldfiles.without_field_codes(many) == "x" * 200_000


def test_a_fat_that_lists_one_sector_again_and_again_is_unreadable_not_a_blowup():
    doc = bytearray(AGENDA_DOC)
    # Every DIFAT slot in the header names sector 0, and the header says there are four billion FAT sectors.
    struct.pack_into("<I", doc, 0x2C, 0xFFFFFFFF)
    struct.pack_into("<109I", doc, 0x4C, *([0] * 109))
    with pytest.raises(wordfile.Unreadable, match="twice"):
        oldfiles.as_pdf(bytes(doc), "https://town.example/a")


def test_pieces_that_read_the_stream_again_and_again_give_no_more_than_the_stream():
    # Many pieces, each the same bytes, and a ccpText far past them: the text is at most the stream's length.
    text = "Agenda item.\r" * 300
    doc = word97([(text, True)], repeat=2000)
    word = oldfiles.compound_streams(doc, ("WordDocument",))["WordDocument"]
    assert len(oldfiles.doc_text(doc)) <= len(word) < 2 * len(text) + 0x800


@pytest.mark.parametrize("body", [
    # A message nested too deep for the parser.
    b"".join(b"Content-Type: multipart/mixed; boundary=b%d\n\n--b%d\n" % (i, i) for i in range(1000)),
    # An HTML body with a character reference too long to be a number.
    b"Content-Type: text/html\n\n<p>&#" + b"9" * 5000 + b";</p>\n",
])
def test_an_email_that_cant_be_read_is_unreadable_not_a_crash(body):
    with pytest.raises(wordfile.Unreadable):
        oldfiles.as_pdf(b"From: clerk@town.example\nSubject: Agenda\nMIME-Version: 1.0\n" + body,
                        "https://town.example/a")


def test_an_html_bodys_text_is_read_in_linear_time():
    assert oldfiles.html_paragraphs("<html><head><title>x</title><style>p{}</style></head><body>"
                                    "<p>Call to  order</p><ul><li>Budget</li></ul>Adjourn<br>&amp; end</body>") == [
        "Call to order", "Budget", "Adjourn", "& end"]
    assert oldfiles.html_paragraphs("<script>" + "<" * 200_000) == []
