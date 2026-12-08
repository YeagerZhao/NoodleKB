"""Read an existing READY PDF view once; never parse, crop, or silently trim it."""
from sqlalchemy.orm import Session

from .access import OWNER
from .errors import KnowledgeError
from .generation_contracts import canonical_hash, rejected
from .models import ParsedView, SourceFile


def material_from_read(read, *, title, relative_path, allow_pending_visuals=False):
    """Pure conversion of G1's fixed read result into an ordered evidence ledger."""
    pages = read.get("page_count")
    blocks = read.get("blocks")
    if (type(pages) is not int or pages < 1 or not isinstance(blocks, list)
            or (not blocks and not (allow_pending_visuals and read.get("visuals")))):
        rejected("GENERATION_PDF_NOT_READY", "生成需要一份已有完整解析块的 PDF 视图。")
    units = []
    for block in blocks:
        if (not isinstance(block, dict) or not isinstance(block.get("block_id"), str)
                or not block["block_id"] or type(block.get("page")) is not int
                or not 1 <= block["page"] <= pages or not isinstance(block.get("text"), str)
                or not block["text"].strip() or not isinstance(block.get("type"), str)):
            rejected("GENERATION_INVALID_MATERIAL", "PDF 原文块的身份、物理页或正文无效。")
        units.append({"unit_id": block["block_id"], "page": block["page"],
                      "text": block["text"], "kind": block["type"]})
    if len({u["unit_id"] for u in units}) != len(units):
        rejected("GENERATION_INVALID_MATERIAL", "PDF 解析块身份重复。")
    covered = {u["page"] for u in units}
    if allow_pending_visuals:
        covered |= {visual["page"] for visual in read.get("visuals", [])}
    missing = set(range(1, pages + 1)) - covered
    if missing:
        rejected("GENERATION_PAGE_GAP", "部分物理页没有可核对正文，不能宣称完整读取：" + ",".join(map(str, sorted(missing))))
    if read.get("visual_inventory_known") is not True:
        rejected("GENERATION_VISUAL_INVENTORY_UNKNOWN", "该解析视图尚无已检查的图表清单，仍可历史回读，但不能用于完整课件生成。")
    if read.get("visuals") and not allow_pending_visuals:
        # Same-page table text cannot prove that every separate visual/table was
        # represented. First slice blocks unknown visual mapping, not the G1 parser.
        rejected("GENERATION_VISUAL_EVIDENCE_REQUIRED", "解析视图仍含未逐项核对的图式或表格，首轮文本生成不能假报读完。")
    material = {key: read[key] for key in ("file_id", "revision_id", "view_id", "content_sha256")}
    material.update({"title": title, "relative_path": relative_path, "page_count": pages,
                     "units": units, "headings": read.get("headings", []), "limitations": []})
    if read.get("visuals"):
        material["visuals"] = read["visuals"]
    material["material_hash"] = canonical_hash(material)
    return material


def with_page_verifications(base, pages):
    """Generation-only physical-page checks; never mutate the G1 parse inventory."""
    if pages is None or pages == []:
        return base
    if (not isinstance(pages, list) or len(pages) > 32
            or any(type(page) is not int or not 1 <= page <= base["page_count"] for page in pages)
            or len(set(pages)) != len(pages)):
        rejected("GENERATION_VISUAL_PAGE_INVALID", "补充核对页必须是固定PDF范围内不重复的物理页，最多32页。")
    from copy import deepcopy
    material = deepcopy(base)
    material["verification_pages"] = sorted(pages)
    material["visuals"] = list(material.get("visuals", []))
    for page in sorted(pages):
        material["visuals"].append({"visual_id": f"p{page}-page-verification", "page": page,
            "type": "page_verification", "caption": "核对本页原图中的公式、符号和标签，补清解析文本缺失；非MinerU图块。"})
    material.pop("material_hash", None)
    material["material_hash"] = canonical_hash(material)
    return material


def read_pdf_material(service, source_file_id, *, actor=OWNER, allow_pending_visuals=False, verification_pages=None):
    # Use the same authorized read path as existing exact-source readback.
    read = service.read_revision(source_file_id, actor=actor)
    with Session(service.engine) as session:
        source = session.get(SourceFile, source_file_id)
        view = session.get(ParsedView, read["view_id"])
        if (source is None or source.kind != "PDF" or source.status not in {"PARSED", "READY"}
                or source.withdrawn_at is not None or source.observation_error
                or source.observed_revision_id != read["revision_id"]
                or view is None or view.status != "PARSED" or view.revision_id != read["revision_id"]):
            raise KnowledgeError("GENERATION_PDF_NOT_READY", "生成只接受当前有效的 READY PDF 固定视图。", 409)
        base = material_from_read(read, title=view.title, relative_path=source.relative_path,
                                  allow_pending_visuals=allow_pending_visuals)
        return with_page_verifications(base, verification_pages)

