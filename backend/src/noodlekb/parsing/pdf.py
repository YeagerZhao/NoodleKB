"""Validate PDF input and keep physical page numbers attached to parsed text."""

from io import BytesIO
from math import isfinite

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ..errors import KnowledgeError

MAX_PDF_PAGES = 600


def inspect_pdf(data: bytes) -> int:
    """Read the source page tree before reserving a cloud job."""
    if not data.startswith(b"%PDF-"):
        raise KnowledgeError("PDF_INVALID", "文件不是可识别的 PDF。", 422)
    try:
        with BytesIO(data) as source:
            pdf = PdfReader(source)
            if pdf.is_encrypted:
                raise KnowledgeError("PDF_ENCRYPTED", "当前不接入加密 PDF。", 422)
            page_count = len(pdf.pages)
    except (PyPdfError, OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise KnowledgeError("PDF_INVALID", "无法读取 PDF 页结构。", 422) from None
    if not page_count:
        raise KnowledgeError("PDF_EMPTY", "PDF 没有可读取的页面。", 422)
    if page_count > MAX_PDF_PAGES:
        raise KnowledgeError("PDF_TOO_MANY_PAGES", "PDF 超过本步支持的 600 页。", 422)
    return page_count


def _text(value) -> str:
    if isinstance(value, str):
        value = value.strip()
        if "\x00" in value:
            raise _invalid_output()
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise _invalid_output() from None
        return value
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return "\n".join(filter(None, (_text(part) for part in value)))
    return ""


def _invalid_output() -> KnowledgeError:
    return KnowledgeError("PDF_PARSE_OUTPUT_INVALID", "PDF 解析产物不符合本地格式。", 422)


def _physical_page(page, page_count: int) -> bool:
    return type(page) is int and 1 <= page <= page_count


def _block_text(row: dict, kind: str) -> str:
    text = _text(row.get("text")) or _text(row.get("content"))
    if kind == "table":
        return "\n".join(filter(None, (_text(row.get("table_caption")),
                                       _text(row.get("table_body")) or text,
                                       _text(row.get("table_footnote")))))
    if kind in {"image", "chart"}:
        return "\n".join(filter(None, (text, _text(row.get("image_caption")),
                                       _text(row.get("image_footnote")),
                                       _text(row.get("chart_caption")),
                                       _text(row.get("chart_footnote")))))
    if kind == "code":
        return "\n".join(filter(None, (_text(row.get("code_caption")),
                                       _text(row.get("code_body")) or text,
                                       _text(row.get("code_footnote")))))
    if kind == "list":
        return _text(row.get("list_items")) or text
    return text


def normalize_blocks(content_list, page_count: int) -> dict:
    """Convert MinerU content-list v1 rows without guessing page numbers."""
    if not isinstance(content_list, list):
        raise _invalid_output()
    blocks, headings = [], []
    for row in content_list:
        if not isinstance(row, dict):
            raise _invalid_output()
        kind = _text(row.get("type")) or "text"
        text = _block_text(row, kind)
        if not text:
            continue
        page_index = row.get("page_idx")
        if type(page_index) is not int or not _physical_page(page_index + 1, page_count):
            raise KnowledgeError("PDF_PAGE_LOCATION_MISSING", "解析文字缺少有效的物理页码。", 422)
        page = page_index + 1
        block_id = f"p{page}-b{len(blocks) + 1}"
        level = row.get("text_level")
        if kind in {"title", "heading"} or (kind == "text" and type(level) is int and level > 0):
            level = level if type(level) is int and level > 0 else 1
            kind = "heading"
            headings.append({"block_id": block_id, "page": page, "title": text, "level": level})
        # Cloud v4 coordinates are omitted until their basis is checked against the source page.
        blocks.append({"block_id": block_id, "page": page, "type": kind, "text": text})
    return validate_artifact({"page_count": page_count, "blocks": blocks, "headings": headings}, page_count)


def validate_artifact(result, page_count: int) -> dict:
    """Check the artifact on publication and again on historical reading."""
    if (
        not isinstance(result, dict)
        or type(result.get("page_count")) is not int
        or result["page_count"] != page_count
        or type(page_count) is not int
        or not 1 <= page_count <= MAX_PDF_PAGES
        or not isinstance(result.get("blocks"), list)
        or not isinstance(result.get("headings"), list)
    ):
        raise _invalid_output()
    if not result["blocks"]:
        raise KnowledgeError("PDF_NO_TEXT", "解析结果没有可定位的文字。", 422)
    by_id = {}
    for block in result["blocks"]:
        if (
            not isinstance(block, dict)
            or not isinstance(block.get("block_id"), str)
            or not _text(block["block_id"])
            or block["block_id"] in by_id
            or not _physical_page(block.get("page"), page_count)
            or not isinstance(block.get("type"), str)
            or not _text(block["type"])
            or not isinstance(block.get("text"), str)
            or not _text(block["text"])
        ):
            raise _invalid_output()
        bbox = block.get("bbox")
        if bbox is not None and (
            not isinstance(bbox, list) or len(bbox) != 4
            or any(type(point) is not int and (type(point) is not float or not isfinite(point)) for point in bbox)
            or not (bbox[0] < bbox[2] and bbox[1] < bbox[3])
        ):
            raise _invalid_output()
        by_id[block["block_id"]] = block
    heading_ids = set()
    for heading in result["headings"]:
        if not isinstance(heading, dict) or not isinstance(heading.get("block_id"), str):
            raise _invalid_output()
        block_id = heading["block_id"]
        block = by_id.get(block_id)
        if (
            block is None or block_id in heading_ids
            or not _physical_page(heading.get("page"), page_count)
            or heading["page"] != block["page"]
            or heading.get("title") != block["text"]
            or type(heading.get("level")) is not int
            or heading["level"] < 1
        ):
            raise _invalid_output()
        heading_ids.add(block_id)
    return result
