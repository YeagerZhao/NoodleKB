from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfWriter

from noodlekb import generation_page_image
from noodlekb.errors import KnowledgeError
from noodlekb.generation_page_image import RENDER_PROFILE, render_page_png


@pytest.fixture
def pdf_bytes():
    writer = PdfWriter()
    writer.add_blank_page(width=90, height=160)
    writer.add_blank_page(width=6000, height=2600)
    with BytesIO() as output:
        writer.write(output)
        return output.getvalue()


def test_render_uses_physical_page_and_caps_size(pdf_bytes):
    with Image.open(BytesIO(render_page_png(pdf_bytes, 1))) as first:
        assert first.format == "PNG"
        assert first.size == (180, 320)
    with Image.open(BytesIO(render_page_png(pdf_bytes, 2))) as second:
        assert second.format == "PNG"
        assert second.size == (RENDER_PROFILE["max_side"], 867)
    assert RENDER_PROFILE["pdfium"] != "unavailable"
    assert RENDER_PROFILE["pillow"] != "unavailable"


@pytest.mark.parametrize("page", [0, True, 3])
def test_render_rejects_invalid_physical_page(pdf_bytes, page):
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_VISUAL_PAGE_INVALID"):
        render_page_png(pdf_bytes, page)


def test_render_rejects_corrupt_pdf_and_excessive_png(pdf_bytes, monkeypatch):
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_VISUAL_RENDER_FAILED"):
        render_page_png(b"not a PDF", 1)
    monkeypatch.setattr(generation_page_image, "MAX_PAGE_IMAGE_BYTES", 10)
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_VISUAL_IMAGE_TOO_LARGE"):
        render_page_png(pdf_bytes, 1)
