"""Inventory numbered figures/tables from the pinned PDF, not its visual parser."""
from contextlib import closing
from hashlib import sha256
import re
from .errors import KnowledgeError
from .generation_figure_inventory import numbered_caption_candidates
from .generation_page_image import render_page_png

MAX_SOURCE_PAGES = 400
MAX_EXPORTED_PAGES = 48
MAX_TOTAL_BYTES = 48 * 1024 * 1024


def inventory_pdf(pdf):
    import pypdfium2

    no_text = []
    def page_texts(doc, count):
        for i in range(min(count, MAX_SOURCE_PAGES)):
            with closing(doc[i]) as page, closing(page.get_textpage()) as text:
                content = text.get_text_range()
            if not content.strip():
                no_text.append(i + 1)
            yield content

    with closing(pypdfium2.PdfDocument(pdf)) as doc:
        count = len(doc)
        rows = list(numbered_caption_candidates(page_texts(doc, count)))
    return rows, count, no_text


def append_pdf_figures(markdown, assets, pdf, expected_sha256, *, verified_placements=None):
    """Portable appendix for the pinned paper, preserving numbered visuals missed by MinerU.

    Full physical pages are the conservative fallback: keep adjacent panels, examples,
    captions and tables together. This is not an assertion of tight crop/artwork matching
    or exhaustive discovery of unnumbered objects. Existing inline placements are retained.
    """
    if sha256(pdf).hexdigest() != expected_sha256:
        raise ValueError("Paper PDF differs from the expected source revision")
    rows, count, no_text = inventory_pdf(pdf)
    contents = dict(assets)
    placed = verified_placements or {}
    link = re.compile(r"(?m)^ {0,3}!\[[^\]\n]*\]\(assets/([A-Za-z0-9_.-]+)\)[ \t]*$")
    body_assets = set(link.findall(markdown))
    placed = {key: name for key, name in placed.items() if name in body_assets and name in contents}
    pending = [row for row in rows if (row["id"], row["page"]) not in placed]
    pages = {}
    total = 0
    for page in sorted({row["page"] for row in pending}):
        if len(pages) >= MAX_EXPORTED_PAGES:
            break
        try:
            raw = render_page_png(pdf, page)
        except KnowledgeError:
            pages[page] = None
            continue
        if total + len(raw) > MAX_TOTAL_BYTES:
            pages[page] = None
            continue
        name = sha256(raw).hexdigest() + ".png"
        total += len(raw)
        contents[name] = raw
        pages[page] = name
    items = []
    for row in rows:
        body_asset = placed.get((row["id"], row["page"]))
        fallback = pages.get(row["page"])
        items.append(dict(row, status="verified_body_crop" if body_asset else
                          "original_page" if fallback else "unresolved",
                          asset=body_asset or fallback))
    report = {"source_sha256": expected_sha256, "page_count": count, "scanned_pages": min(count, MAX_SOURCE_PAGES),
              "no_text_pages": no_text,
              "scope": "numbered text captions only; unnumbered and image-only captions not certified",
              "items": items}
    if not pending:
        return markdown, contents, report
    lines = [markdown.rstrip(), "", "## 原 PDF 图表补充", ""]
    for page in sorted({row["page"] for row in pending}):
        labels = "、".join(row["id"].replace("figure:", "图 ").replace("table:", "表 ")
                       for row in pending if row["page"] == page)
        lines.extend([f"### {labels}（PDF 第 {page} 页）", ""])
        if asset := pages.get(page):
            lines.extend([f"![{labels}：原 PDF 页面](assets/{asset})", ""])
        else:
            lines.extend(["原图表未能导出，请查看随附的原 PDF。", ""])
    return "\n".join(lines), contents, report
