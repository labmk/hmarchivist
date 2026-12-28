"""What a model is shown of a document (docs/architecture.md, "Reading and filing").

A PDF with a text layer goes to `text.extract` as its text: cheaper, exact digits, every page.
A PDF without one (a scan) and a picture go to `vision.extract` as page images. "A text layer"
means at least `MIN_CHARS` characters a page on average: a scanned PDF often carries a few stray
characters (a page number stamped by the scanner), and that is not text to read a table from.
"""
from __future__ import annotations

import io
import re
import threading

MIN_CHARS = 80
MAX_TEXT = 60_000      # characters sent to text.extract; a year of daily bookings fits
# Filing needs the sender, the date and the title, which are on the first pages. The test phase on
# real data (2026-11-25, CPU Ollama): eight 150 dpi PNG pages overflowed qwen2.5vl's context (a
# 7.8 MB page alone was 4408 tokens against 4096) and a reading took past the 600 s timeout.
MAX_PAGES = 2          # pages rendered for vision.extract
SCALE = 150 / 72       # 150 dpi before fitting: digits stay readable
MAX_SIDE = 1280        # px, the long side of a picture a model is shown (about 1500 vision tokens)
OCR_SIDE = 1754        # px, an A4 page at 150 dpi: OCR reads body text that 1280 px makes too small

_PDFIUM = threading.Lock()   # pdfium is not thread-safe


class Unreadable(Exception):
    """The file is not the PDF or picture it claims to be."""


def _digits(text: str) -> int:
    return sum(c.isdigit() for c in text)


def _pdfium_pages(data: bytes) -> list[str]:
    """Each page's text as pdfium reads it; none when it cannot."""
    import pypdfium2 as pdfium
    with _PDFIUM:
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError:
            return []
        try:
            return [pdf[i].get_textpage().get_text_bounded().replace("\r\n", "\n") for i in range(len(pdf))]
        except pdfium.PdfiumError:
            return []
        finally:
            pdf.close()


def _drop_glyph_maps(page) -> None:
    """Forget a font's ToUnicode map when it is keyed by glyph number instead of character code.

    Deutsche Bank's statements (XEP) are made so: the page prints right, every reader extracts a
    cipher ("PNK August OMOM" for "31. August 2020"), and a model spends its whole answer solving
    it. Such a map names codes the font does not have and moves plain letters and digits; the
    font's own WinAnsiEncoding then says the text exactly."""
    resources = page["/Resources"] if "/Resources" in page else {}
    for ref in (resources["/Font"] if "/Font" in resources else {}).values():
        font = ref.get_object()
        if font.get("/Encoding") != "/WinAnsiEncoding" or "/ToUnicode" not in font:
            continue
        stream = font["/ToUnicode"]
        if not hasattr(stream, "get_data"):   # a predefined map's name
            continue
        cmap = stream.get_data().decode("latin-1")
        moved = {int(a, 16): int(b, 16)
                 for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S)
                 for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]{4})>", block)}
        absent = any(not font.get("/FirstChar", 0) <= c <= font.get("/LastChar", 255) for c in moved)
        if absent and any(c < 127 and chr(c).isalnum() and u != c for c, u in moved.items()):
            del font["/ToUnicode"]


def pdf_text(data: bytes) -> str | None:
    """The text layer, or None when the PDF has none worth reading."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(io.BytesIO(data))
        for p in reader.pages:
            _drop_glyph_maps(p)
        pages = [p.extract_text() or "" for p in reader.pages]
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise Unreadable(f"not a readable PDF: {e}") from e
    if not pages:
        raise Unreadable("the PDF has no pages")
    text = "\n\f\n".join(pages)
    other = "\n\f\n".join(_pdfium_pages(data))
    if _digits(other) > 2 * _digits(text):   # pypdf misreads some embedded Type1 fonts, digits first
        text = other
    if len("".join(text.split())) < MIN_CHARS * len(pages):
        return None
    return text[:MAX_TEXT]


def _jpeg(img, side: int = MAX_SIDE) -> bytes:
    img = img.convert("RGB")
    img.thumbnail((side, side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def fit(data: bytes, side: int = MAX_SIDE) -> bytes:
    """A picture as a model is shown it: JPEG, the long side at most MAX_SIDE (a phone photo is
    twelve megapixels, far past a local model's context)."""
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as img:
            return _jpeg(img, side)
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise Unreadable(f"not a readable picture: {e}") from e


def pdf_pages(data: bytes, side: int = MAX_SIDE, pages: int = MAX_PAGES) -> list[bytes]:
    """The first `pages` pages, fitted as `fit` does. Rendered at the fitted size, not at 150 dpi and
    then shrunk: a phone's scan declares one point per camera pixel, and HMFin's reader was killed
    at 384 Mi rendering a 2720 x 3627 pt page at 150 dpi (5667 x 7556 px, 358 MB; 2026-11-28)."""
    import pypdfium2 as pdfium
    out = []
    with _PDFIUM:
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            raise Unreadable(f"not a readable PDF: {e}") from e
        try:
            for i in range(min(len(pdf), pages)):
                page = pdf[i]
                out.append(_jpeg(page.render(scale=min(SCALE, side / max(*page.get_size(), 1))).to_pil(), side))
        finally:
            pdf.close()
    return out


def sniff(data: bytes) -> str | None:
    """The type the bytes are, for a part sent as application/octet-stream (spec.md §11)."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None
