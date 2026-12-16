"""Render one immutable PDF physical page to a bounded in-memory PNG."""

import math
from contextlib import ExitStack, closing
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO

from .errors import KnowledgeError
from .generation_pdfium import open_pdf_document

MAX_PAGE_IMAGE_SIDE = 2000
MAX_PAGE_IMAGE_PIXELS = MAX_PAGE_IMAGE_SIDE**2
MAX_PAGE_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PAGE_IMAGE_SCALE = 2.0


def _package_version(distribution):
    try:
        return version(distribution)
    except PackageNotFoundError:
        return "unavailable"


RENDER_PROFILE = {
    "version": "pdfium-full-physical-page-png-v1",
    "pdfium": _package_version("pypdfium2"),
    "pillow": _package_version("Pillow"),
    "max_side": MAX_PAGE_IMAGE_SIDE,
    "max_pixels": MAX_PAGE_IMAGE_PIXELS,
    "max_bytes": MAX_PAGE_IMAGE_BYTES,
    "max_scale": MAX_PAGE_IMAGE_SCALE,
}


def render_page_png(pdf_bytes: bytes, page: int) -> bytes:
    if type(page) is not int or page < 1:
        raise KnowledgeError("GENERATION_VISUAL_PAGE_INVALID", "须指定有效的 PDF 物理页。", 422)
    try:
        import pypdfium2
        from PIL import Image
    except ImportError:
        raise KnowledgeError("GENERATION_VISUAL_RENDERER_UNAVAILABLE", "没有可用的本地 PDF 整页渲染器。", 503) from None

    try:
        with open_pdf_document(pdf_bytes) as document, ExitStack() as stack:
            if page > len(document):
                raise KnowledgeError("GENERATION_VISUAL_PAGE_INVALID", "指定页不在固定 PDF 的物理页范围内。", 422)
            pdf_page = document[page - 1]
            stack.callback(pdf_page.close)
            width, height = pdf_page.get_size()
            if not all(math.isfinite(size) and size > 0 for size in (width, height)):
                raise ValueError("invalid page dimensions")
            scale = min(MAX_PAGE_IMAGE_SCALE, math.nextafter(MAX_PAGE_IMAGE_SIDE / max(width, height), 0))
            bitmap = pdf_page.render(scale=scale)
            stack.callback(bitmap.close)
            raster: Image.Image = bitmap.to_pil()
            stack.callback(raster.close)
            if max(raster.size) > MAX_PAGE_IMAGE_SIDE or raster.width * raster.height > MAX_PAGE_IMAGE_PIXELS:
                raise KnowledgeError("GENERATION_VISUAL_IMAGE_TOO_LARGE", "PDF 页图超过视觉输入像素上限。", 422)
            image = raster.copy()  # Detach from the native bitmap before encoding.
        with closing(image), BytesIO() as output:
            image.save(output, format="PNG")
            if output.tell() > MAX_PAGE_IMAGE_BYTES:
                raise KnowledgeError("GENERATION_VISUAL_IMAGE_TOO_LARGE", "PDF 页图超过视觉输入字节上限。", 422)
            return output.getvalue()
    except (OSError, RuntimeError, TypeError, ValueError, pypdfium2.PdfiumError):
        raise KnowledgeError("GENERATION_VISUAL_RENDER_FAILED", "无法渲染固定 PDF 的指定物理页。", 422) from None
