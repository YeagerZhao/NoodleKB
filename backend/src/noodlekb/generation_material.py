"""Read an existing READY PDF view once; never parse, crop, or silently trim it."""
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
import re

from sqlalchemy.orm import Session

from .access import OWNER
from .errors import KnowledgeError
from .generation_contracts import canonical_hash, rejected
from .generation_pdfium import open_pdf_document
from .models import FileRevision, ParsedView, SourceFile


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


_EMPTY_FRACTION = re.compile(r"\\[dt]?frac\s*\{(?:\s*\}|(?:[^{}]|\{[^{}]*\})*\}\s*\{\s*\})")


def damaged_fraction(unit):
    return unit.get("kind") == "equation" and bool(_EMPTY_FRACTION.search(unit["text"]))


def damaged_formula_pages(base):
    return sorted({u["page"] for u in base["units"] if damaged_fraction(u)})


def damaged_text_pages(base):
    return sorted({u["page"] for u in base["units"]
                   if u["kind"] in ("text", "equation") and "\ufffd\ufffd" in u["text"]})


def with_text_checks(base, pages):
    """Freeze only damaged lines. Keep their existing block IDs for writing and replay."""
    if not pages:
        return base
    if pages != damaged_text_pages(base)[:16] or base.get("verification_pages"):
        rejected("GENERATION_INVALID_MATERIAL", "乱码核对页与固定解析材料不一致。")
    from .generation_vision_material import local_screened_pages
    material = deepcopy(base)
    tables = set(local_screened_pages(base))
    material.setdefault("original_visuals", base.get("visuals", []))
    visuals = [v for v in base.get("visuals", [])
               if not (v["page"] in pages and str(v["page"]) in tables)]
    for page in pages:
        visuals.append({"visual_id": f"p{page}-text-check", "page": page, "type": "text_check",
                        "caption": "只按原图转录本页含连续�乱码的行，保留完整标签、公式和对应数值。不能辨认则返回 failed，禁止推算。"})
    material["visuals"] = visuals
    material.pop("material_hash", None)
    material["material_hash"] = canonical_hash(material)
    return material


def sparse_table_hint(unit):
    """Keep the original HTML for replay. A sparse layout grid is not a reliable data table."""
    if unit.get("kind") != "table":
        return None
    html = unit["text"]
    # A diagram flattened into a merged grid can contain thousands of empty
    # cells and repeated OCR fragments. Check the pixels before using its layout.
    empty = html.count("<td></td>")
    if empty < 100 or empty * 10 < 9 * html.count("<td") or "colspan=" not in html:
        return None
    values = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", html, re.I | re.S)
    hints = dict.fromkeys(value.strip() for value in values if value.strip())
    return ("[Sparse layout. Read the original diagram and labels. OCR hints only, "
            "not verified rows or relationships.] " + " | ".join(hints))


# A scalar and a numeric literal on one line. Never bridge separate table cells
# or guess the operator from a neighbouring row, another page or a caption.
_RELATION = re.compile(
    r"(?<![\w.])([A-Za-zΑ-Ωα-ω])([ \t]*(?:<=|>=|[=<>≤≥≠])[ \t]*|[ \t]+)"
    r"([+-]?(?:\d+(?:\.\d+)?|\.\d+))(?!\w|[.,]\d)")


def with_native_text_hints(service, material):
    """Add only unambiguous missing relations to the writing projection of a fixed PDF."""
    import pypdfium2

    parsed = defaultdict(lambda: defaultdict(list))
    for unit in material["units"]:
        if unit["kind"] in ("text", "equation", "table"):
            for left, op, right in _RELATION.findall(unit["text"]):
                parsed[unit["page"]][left, right].append(unit["unit_id"] if op.isspace() else None)
    gaps = {page: {pair: ids[0] for pair, ids in pairs.items() if len(ids) == 1 and ids[0]}
            for page, pairs in parsed.items()}
    if not any(gaps.values()):
        return material
    with Session(service.engine) as session:
        revision = session.get(FileRevision, material["revision_id"])
        if (revision is None or revision.file_id != material["file_id"]
                or revision.content_sha256 != material["content_sha256"]):
            return material
        data = service._snapshot_bytes(revision)

    hints = defaultdict(list)
    try:
        with open_pdf_document(data) as pdf:
            for page, pairs in gaps.items():
                if not pairs or not 1 <= page <= len(pdf):
                    continue
                with closing(pdf[page - 1]) as sheet, closing(sheet.get_textpage()) as text:
                    native = defaultdict(list)
                    for left, op, right in _RELATION.findall(text.get_text_bounded()):
                        native[left, right].append(op.strip())
                for (left, right), uid in pairs.items():
                    ops = native[left, right]
                    if len(ops) == 1 and ops[0]:
                        hints[uid].append(f"{left} {ops[0]} {right}")
    except (pypdfium2.PdfiumError, RuntimeError, ValueError):
        return material
    return material | {"native_text_hints": dict(hints)} if hints else material


ILLUSTRATION_LOCATOR = "[原图可嵌入，按同页原文定位，不据此推断数值或图中关系]"


def figure_readings(material):
    """Index the current view's validated observations after the plan is frozen."""
    inventory = {(v["page"], v["visual_id"]): (v.get("caption") or "").strip()
                 for v in material.get("visuals", ()) if v.get("type") in {"image", "chart", "table"}}
    readings = {}
    for record in material.get("visual_evidence", ()):
        payload = record.get("payload")
        if not payload or payload["page"] != record["page"]:
            continue
        for item in payload["items"]:
            key = (record["page"], item["visual_id"])
            if item["status"] == "interpreted" and key in inventory:
                caption = inventory[key]
                label = f"[原件图注] {caption}\n" if caption else ""
                readings[item["visual_id"]] = (record["page"], label +
                    "[视觉模型解读，仅用于核对图示，非原文或独立证据] " + item["description"].strip())
    return readings


def figure_reading(unit, material):
    if unit["kind"] in {"visual_reference", "visual_evidence"}:
        reading = material.get("figure_readings", {}).get(unit["unit_id"])
        if reading and reading[0] == unit["page"]:
            return reading[1]
    return None


def writing_unit(unit, material, *, include_figure=False):
    """Project only the supplementary readings bound to this evidence unit."""
    if include_figure and (reading := figure_reading(unit, material)):
        return unit | {"text": reading}
    if (material.get("preserve_planned_blocks") and (hint := sparse_table_hint(unit))
            and any(u["kind"] == "visual_evidence" and u["page"] == unit["page"]
                    for u in material["units"])):
        return unit | {"text": hint}
    if unit.get("kind") == "visual_evidence" and material.get("preserve_planned_blocks"):
        visual = next((v for v in material.get("visuals", ())
                       if v["visual_id"] == unit["unit_id"] and v["type"] in ("chart", "image")), None)
        caption = visual and visual.get("caption")
        # A placement model's paraphrase is not an independent transcription.
        # Keep the original ID for attaching the crop, without leaking inferred
        # values into the writer, reviewer and repairer as corroboration.
        if visual and material.get("lecture_figure_policy"):
            if "prose_pages" in material and str(unit["page"]) not in material["prose_pages"]:
                # On an image-led page the title alone is not a substitute for
                # the observation. Do not treat model interpretation as OCR.
                label = ("[原件图注] " + caption.strip() + "\n") if caption and caption.strip() else ""
                return unit | {"text": label + unit["text"]}
            if caption and caption.strip():
                return unit | {"text": "[原件图注] " + caption.strip()}
            if any(other["page"] == unit["page"] and other["kind"] in {"text", "equation", "image", "table"}
                   and other["text"].strip() for other in material["units"]):
                return unit | {"text": ILLUSTRATION_LOCATOR}
            # An image-only page has no native text to fall back on.
            return unit | {"text": "[仅供辨认主题，细节以附图为准] " + unit["text"]}
        # In papers the printed caption and data remain primary for plot comparisons.
        if caption and caption.strip():
            return unit | {"text": "[原件图注，供配图定位。数值和趋势只按原文或数据表陈述] " + caption.strip()}
    if hints := material.get("native_text_hints", {}).get(unit.get("unit_id")):
        unit = unit | {"text": unit["text"] + "\n[原页文字层，核对缺失的关系符] " + "，".join(hints)}
    text = material.get("text_transcriptions", {}).get(str(unit.get("page")))
    if text and "\ufffd\ufffd" in unit["text"] and unit["kind"] in ("text", "equation"):
        unit = unit | {"text": unit["text"] + "\n[原页乱码行视觉转录，仅用于核对对应片段] " + text}
    check = material.get("formula_transcriptions", {}).get(str(unit.get("page")))
    if not damaged_fraction(unit):
        return unit
    if not check:
        return unit
    # The parser can split a single display into an unnumbered fragment and
    # a numbered empty fraction. Preserve the raw units for provenance only.
    page = unit["page"]
    damaged = [u for u in material["units"] if u["page"] == page and damaged_fraction(u)]
    tags = re.findall(r"\\tag\s*\{([^{}]+)\}", unit["text"])
    matched = not tags or (len(tags) == 1 and re.search(
        r"(?:\\tag\s*\{\s*|\(\s*)" + re.escape(tags[0].strip()) + r"\s*[})]", check))
    if (len(damaged) == 1 and matched and not _EMPTY_FRACTION.search(check)
            and re.search(r"\\[dt]?frac\b|/|÷", check)):
        return unit | {"text": "[同版原页分式转录，优先于相邻的同式解析残片。保留编号和上下标，"
                               "如原式有疑点，区分印刷记号与推导解释] " + check}
    return unit | {"text": "[残缺解析，不可当作原文引用] " + unit["text"]
                   + "\n[原页转录，按编号核对后使用] " + check}


def with_formula_checks(base, pages):
    """Freeze optional formula checks separately from mandatory user-selected page checks."""
    if not pages:
        return base
    if pages != damaged_formula_pages(base)[:32] or base.get("verification_pages"):
        rejected("GENERATION_INVALID_MATERIAL", "公式核对页与固定解析材料不一致。")
    # Only the damaged math needs vision when the ordinary table screen already
    # proved complete HTML. Keep every original table unit for writing and replay.
    from .generation_vision_material import local_screened_pages
    material = deepcopy(base)
    screened = {k: v for k, v in local_screened_pages(base).items() if int(k) in pages}
    if screened:
        material["formula_screened_tables"] = screened
        material["original_visuals"] = material["visuals"]
        material["visuals"] = [v for v in material["visuals"] if str(v["page"]) not in screened]
    for page in pages:
        material.setdefault("visuals", []).append({
            "visual_id": f"p{page}-formula-check", "page": page, "type": "formula_check",
            "caption": "对照原页逐字转录本页提取文本中分式残缺的公式，保留编号、上下标、求和范围和分子分母。"
                       "相邻残片可能属于同一公式。按图中实际内容转录，不猜测或修正作者记号。看不清时返回 failed。",
        })
    material.pop("material_hash", None)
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

