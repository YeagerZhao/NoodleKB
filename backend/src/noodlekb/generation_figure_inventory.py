"""Find numbered caption candidates in the fixed PDF, independently of MinerU assets.

The text layer is only a discovery input: these records do not assert that a
crop exists, that multiple panels are complete, or that unnumbered items and
scanned captions have been found. Verify crops against the original page.
"""
from contextlib import closing
import re

from .generation_pdfium import open_pdf_document

_CAPTION = re.compile(
    r"^[^\S\r\n]*(?P<kind>Figure|Fig\.?|Table|[\u56fe\u5716\u8868])[^\S\r\n]*"
    r"(?P<number>[A-Z]?[0-9]+(?:[.-][0-9]+)*(?:\([a-z]\))?)[^\S\r\n]*"
    r"(?:[:\uff1a][^\S\r\n]*|\.[^\S\r\n]+)(?P<caption>\S.*)$",
    re.IGNORECASE,
)


def numbered_caption_candidates(page_texts):
    """Yield unique numbered captions per physical page, retaining repeats across pages."""
    for page, text in enumerate(page_texts, 1):
        seen = set()
        for line in text.replace("\ufffe", "").splitlines():
            hit = _CAPTION.fullmatch(line)
            if not hit:
                continue
            kind = "table" if hit["kind"].casefold() in ("table", "\u8868") else "figure"
            number = hit["number"].upper()
            key = (kind, number)
            if key in seen:
                continue
            seen.add(key)
            yield {"id": f"{kind}:{number}", "kind": kind, "number": number,
                   "page": page, "caption_line": hit["caption"].strip()}


def numbered_pdf_inventory(pdf_bytes):
    """Return text-layer candidates plus pages that need OCR or manual inspection."""
    no_text_pages = []

    def read_pages(doc):
        for page_number in range(len(doc)):
            with closing(doc[page_number]) as page, closing(page.get_textpage()) as text_page:
                text = text_page.get_text_range()
                if not text.strip():
                    no_text_pages.append(page_number + 1)
                yield text

    with open_pdf_document(pdf_bytes) as doc:
        return {"page_count": len(doc),
                "numbered_caption_candidates": list(numbered_caption_candidates(read_pages(doc))),
                "no_text_pages": no_text_pages}
