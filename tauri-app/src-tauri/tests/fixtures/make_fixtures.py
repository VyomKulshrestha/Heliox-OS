"""Writes the documents that the tests of `extract_text_from_path` (src/commands.rs) read.

    python tauri-app/src-tauri/tests/fixtures/make_fixtures.py

Python's standard library only. No clock and no random number, so a second run on the same Python
changes nothing (another version of zlib may compress to other bytes with the same content).
"""

import hashlib
import io
import struct
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DOCUMENT = "word/document.xml"


def document_xml(*paragraphs: str) -> bytes:
    return document_of("".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs))


def document_of(body: str) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>'
    ).encode()


# What Word writes around text: properties, a tab stop, a tab, a line break, a field's code, a
# deleted word, a picture's position, a character written as a number.
FORMATTED = (
    '<w:p><w:pPr><w:pStyle w:val="Title"/><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs>'
    "<w:rPr><w:b/></w:rPr></w:pPr>"
    '<w:proofErr w:type="spellStart"/><w:r><w:rPr><w:b/></w:rPr>'
    "<w:t>R&amp;D: 3 &lt; 5 &gt; 2</w:t></w:r></w:p>\n"
    '<w:p><w:r><w:t xml:space="preserve">Caf&#233; </w:t></w:r>'
    "<w:r><w:t>&quot;Köln&quot;</w:t><w:tab/>"
    "<w:t>it&apos;s &#x1F44B;</w:t><w:br/><w:t>東京</w:t></w:r></w:p>\n"
    "<w:p/>"
    "<w:p><w:r><w:instrText>PAGE</w:instrText><w:delText>gone</w:delText></w:r>"
    "<w:r><w:drawing><wp:posOffset>914400</wp:posOffset></w:drawing>"
    "<w:t>&amp;lt; stays</w:t></w:r></w:p>"
)


def archive(entries: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = method
            info.create_system = 3  # the same bytes on every system
            target.writestr(info, data)
    return out.getvalue()


def in_both_headers(data: bytes, local_offset: int, central_offset: int, value: bytes) -> bytes:
    """`data`, an archive of one entry, with `value` at these offsets of its two headers."""
    out = bytearray(data)
    local, central = data.index(b"PK\x03\x04"), data.index(b"PK\x01\x02")
    for start in (local + local_offset, central + central_offset):
        out[start : start + len(value)] = value
    return bytes(out)


def pdf(objects: list[bytes], trailer: bytes = b"") -> bytes:
    """The objects, numbered from 1 (the first is the catalog), and their cross-reference table."""
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R %s>>\n" % (len(objects) + 1, trailer)
    out += b"startxref\n%d\n%%%%EOF\n" % start
    return bytes(out)


def stream(data: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Length %d %s>>\nstream\n%s\nendstream" % (len(data), extra, data)


def lines(*texts: bytes) -> bytes:
    """Page content: each text on a line of its own, in the page's font /F1."""
    shown = b" 0 -20 Td ".join(b"(%s) Tj" % text for text in texts)
    return b"BT /F1 12 Tf 72 720 Td " + shown + b" ET"


CATALOG = b"<< /Type /Catalog /Pages 2 0 R >>"
HELVETICA = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"


def page(content: int, font: int) -> bytes:
    return (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R"
        b" /Resources << /Font << /F1 %d 0 R >> >> >>" % (content, font)
    )


def without_page_size() -> bytes:
    """A well-formed file whose only page leaves out /MediaBox, which every page needs."""
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>",
            stream(b""),
        ]
    )


def too_much_text() -> bytes:
    """One page that shows 510,000 letters, compressed."""
    content = zlib.compress(lines(*[b"a" * 10_000] * 51), 9)
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            page(4, 5),
            stream(content, b"/Filter /FlateDecode "),
            HELVETICA,
        ]
    )


def scan() -> bytes:
    """One page that is a picture and nothing else, as a scanner makes it."""
    picture = zlib.compress(bytes(range(256)) * 4, 9)
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
            b" /Resources << /XObject << /Im1 5 0 R >> >> >>",
            stream(b"q 612 0 0 792 0 0 cm /Im1 Do Q"),
            stream(
                picture,
                b"/Type /XObject /Subtype /Image /Width 32 /Height 32 /ColorSpace /DeviceGray"
                b" /BitsPerComponent 8 /Filter /FlateDecode ",
            ),
        ]
    )


def draws_itself() -> bytes:
    """A page that draws a form, and the form's own content draws the form again."""
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
            b" /Resources << /XObject << /Fm1 5 0 R >> >> >>",
            stream(b"/Fm1 Do"),
            stream(b"/Fm1 Do", b"/Type /XObject /Subtype /Form /BBox [0 0 612 792] "),
        ]
    )


def its_own_parent() -> bytes:
    """A page without a size, under a page list that names itself as the list above it."""
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 /Parent 2 0 R >>",
            b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>",
            stream(b""),
        ]
    )


def two_pages() -> bytes:
    """The two pages each call their font /F1, and it is not the same font: on the second page "#"
    is the letter e with an acute accent. The second page's content is compressed."""
    renamed = (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman"
        b" /Encoding << /Type /Encoding /BaseEncoding /WinAnsiEncoding"
        b" /Differences [35 /eacute] >> >>"
    )
    second = zlib.compress(lines(b"The caf# is on the second page."), 9)
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
            page(4, 5),
            stream(lines(b"Heliox reads this sentence.", b"The caf\\351 opens at nine, room #4.")),
            HELVETICA,
            page(7, 8),
            stream(second, b"/Filter /FlateDecode "),
            renamed,
        ]
    )


PAD = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


def rc4(key: bytes, data: bytes) -> bytes:
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    out = bytearray()
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + state[i]) % 256
        state[i], state[j] = state[j], state[i]
        out.append(byte ^ state[(state[i] + state[j]) % 256])
    return bytes(out)


def md5(data: bytes) -> bytes:
    return hashlib.md5(data, usedforsecurity=False).digest()


def encrypted(opening_password: bytes, sentence: bytes) -> bytes:
    """The standard security handler, revision 2 (PDF 1.4, 3.5.2). An empty opening password is a
    document that anyone may open and that only limits printing or copying."""
    identifier = b"heliox-fixture-1"
    permissions = -4
    padded = (opening_password + PAD)[:32]
    owner = rc4(md5((b"owner" + PAD)[:32])[:5], padded)
    key = md5(padded + owner + struct.pack("<i", permissions) + identifier)[:5]
    content = rc4(md5(key + struct.pack("<I", 4)[:3] + b"\0\0")[:10], lines(sentence))
    handler = b"<< /Filter /Standard /V 1 /R 2 /Length 40 /P %d /O <%s> /U <%s> >>" % (
        permissions,
        owner.hex().encode(),
        rc4(key, PAD).hex().encode(),
    )
    name = identifier.hex().encode()
    return pdf(
        [
            CATALOG,
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            page(4, 5),
            stream(content),
            HELVETICA,
            handler,
        ],
        b"/Encrypt 6 0 R /ID [<%s> <%s>] " % (name, name),
    )


def fixtures() -> dict[str, bytes]:
    sentences = document_xml("Heliox reads this sentence.", "The second paragraph.")
    plain = archive({DOCUMENT: sentences})
    pages = two_pages()
    long = archive({DOCUMENT: document_xml("a" * 200_000)})
    return {
        "plain.docx": plain,
        "non_ascii.docx": archive(
            {DOCUMENT: document_xml("Grüße aus Köln, 東京 и Київ.", "مرحبا 👋")}
        ),
        "formatted.docx": archive({DOCUMENT: document_of(FORMATTED)}),
        "truncated.docx": plain[: len(plain) // 2],
        # The only entries climb out of the folder; one of them ends in the name the app looks for.
        "climbs_out.docx": archive(
            {f"../{DOCUMENT}": document_xml("Outside."), "../../heliox_escaped.txt": b"Outside."}
        ),
        "no_document.docx": archive({"word/styles.xml": b"<w:styles/>"}),
        "not_a_zip.docx": b"Plain text under a Word document's name.\n",
        # Bit 0 of the flags: the entry needs a password.
        "locked.docx": in_both_headers(plain, 6, 8, b"\x01\x00"),
        # What Word itself writes for a document with a password: not a zip but an OLE file.
        "locked_by_word.docx": bytes.fromhex("d0cf11e0a1b11ae1") + bytes(504),
        # Both headers say 64 bytes; the entry inflates to over 200,000.
        "larger_than_it_says.docx": in_both_headers(long, 22, 24, struct.pack("<I", 64)),
        "too_much_text.docx": archive({DOCUMENT: document_xml("a" * 510_000)}),
        # Over 50 MB of blanks between the tags. Bzip2 keeps the file small.
        "expands.docx": archive(
            {DOCUMENT: document_xml("Small.") + b" " * (50 * 1024 * 1024)}, zipfile.ZIP_BZIP2
        ),
        "only_a_picture.docx": archive(
            {DOCUMENT: document_xml("").replace(b"<w:t></w:t>", b"<w:drawing/>")}
        ),
        "scan.pdf": scan(),
        "too_much_text.pdf": too_much_text(),
        "two_pages.pdf": pages,
        "truncated.pdf": pages[: len(pages) // 2],
        "no_page_size.pdf": without_page_size(),
        "draws_itself.pdf": draws_itself(),
        "its_own_parent.pdf": its_own_parent(),
        "no_password_needed.pdf": encrypted(b"", b"Anyone may open this."),
        "locked.pdf": encrypted(b"a password", b"This stays closed."),
    }


if __name__ == "__main__":
    for name, data in fixtures().items():
        (HERE / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")
