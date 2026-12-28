"""A page is rendered at the size a model or OCR is shown, never larger (2026-11-28): a phone's scan
declares one point per camera pixel, so 150 dpi made a 5667 x 7556 px bitmap of one page."""
import io

from fpdf import FPDF
from PIL import Image

from hmarchivist import reader


def _blank(width_pt: float, height_pt: float) -> bytes:
    pdf = FPDF(unit="pt", format=(width_pt, height_pt))
    pdf.add_page()
    return bytes(pdf.output())


def _long_side(jpeg: bytes) -> int:
    with Image.open(io.BytesIO(jpeg)) as img:
        return max(img.size)


def test_a_phone_scan_renders_at_the_ocr_side():
    (page,) = reader.pdf_pages(_blank(2720, 3627), reader.OCR_SIDE)
    assert _long_side(page) <= reader.OCR_SIDE


def test_an_a4_page_keeps_its_150_dpi_for_ocr():
    (page,) = reader.pdf_pages(_blank(595.28, 841.89), reader.OCR_SIDE)
    assert _long_side(page) == reader.OCR_SIDE
