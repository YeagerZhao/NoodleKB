"""Validate page-scoped visual observations and derive the effective evidence ledger."""

import re
from copy import deepcopy
from typing import Literal

from pydantic import Field

from .generation_contracts import Contract, _parse, canonical_hash, checked_model_text, rejected

_SHA256 = re.compile(r"[0-9a-f]{64}")
_RECORD_FIELDS = {
    "input_sha256", "image_sha256", "image_ref", "image_byte_size", "payload_sha256", "payload",
}


class VisualObservation(Contract):
    visual_id: str = Field(min_length=1, max_length=64)
    status: Literal["interpreted", "reference_only", "failed"]
    description: str = Field(max_length=4000)
    reason: str = Field(max_length=4000)


class VisualPage(Contract):
    page: int = Field(ge=1)
    items: list[VisualObservation] = Field(min_length=1)


def checked_visual_page(payload, page, visuals):
    checked = _parse(VisualPage, payload)
    actual_ids = [item.visual_id for item in checked.items]
    expected_ids = {visual["visual_id"] for visual in visuals}
    if (checked.page != page or len(actual_ids) != len(visuals)
            or any(visual["page"] != page for visual in visuals)
            or len(actual_ids) != len(set(actual_ids)) or set(actual_ids) != expected_ids):
        rejected("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉结果必须逐一对应所请求物理页的固定图表。")
    for item in checked.items:
        for text in (item.description, item.reason):
            checked_model_text(text)
            if "noodlekb-block:" in text.casefold():
                rejected("GENERATION_INVALID_OUTPUT", "视觉说明不能包含程序生成的块标记。")
        if item.status == "interpreted" and not item.description.strip():
            rejected("GENERATION_INVALID_VISUAL_EVIDENCE", "已解读图表需要可核对的描述。")
        if item.status != "interpreted" and not item.reason.strip():
            rejected("GENERATION_INVALID_VISUAL_EVIDENCE", "仅供参考或无法解读的图表需要说明理由。")
    return checked.model_dump()


def visual_page_input_hash(base, page, image_sha256, profile_hash):
    """Bind a single request to its fixed page, inventory, pixels and configuration."""
    return canonical_hash({
        "source": {key: base[key] for key in ("file_id", "revision_id", "view_id", "content_sha256", "material_hash")},
        "page": page,
        "units": [unit for unit in base["units"] if unit["page"] == page],
        "visuals": [visual for visual in base["visuals"] if visual["page"] == page],
        "image_sha256": image_sha256,
        "profile_hash": profile_hash,
    })


def _invalid_record():
    rejected("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉证据记录及其固定输入或结果指纹不一致。")


def _checked_record(base, page, visuals, record, profile_hash):
    if (not isinstance(record, dict) or set(record) != _RECORD_FIELDS
            or not all(isinstance(record[key], str) and _SHA256.fullmatch(record[key])
                       for key in ("input_sha256", "image_sha256", "payload_sha256"))
            or not isinstance(record["image_ref"], str) or not record["image_ref"]
            or type(record["image_byte_size"]) is not int or record["image_byte_size"] < 1
            or record["input_sha256"] != visual_page_input_hash(base, page, record["image_sha256"], profile_hash)):
        _invalid_record()
    payload = checked_visual_page(record["payload"], page, visuals)
    if canonical_hash(payload) != record["payload_sha256"]:
        _invalid_record()
    return payload


LOCAL_TABLE_PROOF = "owner-verified-table-text-v1"


def local_table_proof(base, page, visual_id, unit_id):
    """Bind a previously reviewed, exact table transcription; never infer completeness."""
    visuals = [v for v in base.get("visuals", ()) if v["page"] == page]
    units = [u for u in base["units"] if u["page"] == page and u["unit_id"] == unit_id]
    if (len(visuals) != 1 or visuals[0]["visual_id"] != visual_id
            or visuals[0]["type"] != "table" or page in base.get("verification_pages", [])
            or len(units) != 1 or units[0]["kind"] != "table"
            or "<table" not in units[0]["text"] or "</table>" not in units[0]["text"]):
        rejected("GENERATION_LOCAL_VISUAL_PROOF_INVALID", "Only a reviewed, complete single-table page is eligible.")
    receipt = {"policy": LOCAL_TABLE_PROOF, "page": page, "visual_id": visual_id, "unit_id": unit_id,
               "revision_id": base["revision_id"], "view_id": base["view_id"],
               "material_hash": base["material_hash"], "pdf_sha256": base["content_sha256"],
               "table_sha256": canonical_hash(units[0]), "inventory_sha256": canonical_hash(visuals)}
    return receipt | {"proof_sha256": canonical_hash(receipt)}


LOCAL_NONFIGURE = "locally-reviewed-nonfigure-v1"


def local_nonfigure_proof(base, page, visual_id, record):
    """Attest a reviewed false detection without rewriting the model response."""
    visuals = [v for v in base.get("visuals", []) if v["page"] == page]
    box = next((v for v in visuals if v["visual_id"] == visual_id), None)
    outcomes = {o["visual_id"]:o["status"] for o in (record.get("payload") or {}).get("items",())}
    if (not box or box["type"] != "image" or box.get("caption") or not box.get("bbox_candidate")
            or page in base.get("verification_pages", ()) or outcomes.get(visual_id) != "failed"
            or not any(status=="interpreted" for status in outcomes.values())
            or not any(u["page"]==page for u in base["units"])):
        rejected("GENERATION_LOCAL_VISUAL_PROOF_INVALID", "False-detection proof requires a reviewed region and independently valid page evidence.")
    proof = {"policy":LOCAL_NONFIGURE, "page":page, "visual_id":visual_id, "revision_id":base["revision_id"],
             "view_id":base["view_id"], "pdf_sha256":base["content_sha256"], "detected_region":box["bbox_candidate"],
             "image_sha256":record["image_sha256"], "payload_sha256":record["payload_sha256"],
             "inventory_sha256":canonical_hash(visuals)}
    return proof | {"proof_sha256":canonical_hash(proof)}


def local_nonfigure_ids(base, page, record, proofs):
    checked = set()
    for key, proof in proofs.items():
        if proof.get("page") != page:
            continue
        if proof.get("visual_id") != key or proof != local_nonfigure_proof(base,page,key,record):
            _invalid_record()
        checked.add(key)
    return checked


def source_described_pages(base):
    """Accept a source-supplied textual alternative, never infer one from a short caption."""
    groups = {}
    for visual in base.get("visuals", []):
        groups.setdefault(visual["page"], []).append(visual)
    result = {}
    for page, visuals in groups.items():
        if len(visuals) != 1 or visuals[0]["type"] != "image":
            continue
        figure = visuals[0]
        caption = (figure.get("caption") or "").strip()
        match = re.fullmatch(r"(?:alt(?:ernative)? text|image description|替代文本|图像描述)\s*[:：]\s*(.+)", caption, re.I | re.S)
        if not match or not figure.get("bbox_candidate"):
            continue
        description = match[1].strip()
        # A locator or terse label cannot stand in for an actual source description.
        if (not re.search(r"[。.!?！？]", description) or re.search(
                r"\b(?:see (?:above|below|figure)|unclear|illegible)\b|见[上下]图|无法辨认", description, re.I)):
            continue
        units = [u for u in base["units"] if u["page"] == page and u["kind"] == "image"
                 and u["text"].strip() == caption]
        supporting = next((u for u in base["units"] if u["page"] == page and u["kind"] == "text"
                           and description in u["text"]), None)
        if len(units) == 1 and supporting:
            result[str(page)] = {"visual_id":figure["visual_id"], "unit_id":units[0]["unit_id"],
                                 "support_unit_id":supporting["unit_id"], "text":description}
    return result


LOCAL_SCREENED_TABLE = "deterministic-table-text-v1"


def local_screened_pages(base):
    """Deterministic pre-planning screen: skip vision only on complete table-only pages."""
    groups = {}
    for visual in base.get("visuals", []):
        groups.setdefault(visual["page"], []).append(visual)
    verify = set(base.get("verification_pages", ()))
    screened = {}
    for page, visuals in groups.items():
        if page in verify or not visuals:
            continue
        if any(v.get("type") != "table" for v in visuals):
            continue
        table_units = [u for u in base.get("units", [])
                       if u["page"] == page and u.get("kind") == "table"
                       and "<table" in u.get("text", "") and "</table>" in u.get("text", "")]
        if len(table_units) < len(visuals):
            continue
        screened[str(page)] = {
            "policy": LOCAL_SCREENED_TABLE,
            "page": page,
            "visual_ids": [v["visual_id"] for v in visuals],
            "unit_ids": [u["unit_id"] for u in table_units],
            "inventory_sha256": canonical_hash(visuals),
            "units_sha256": canonical_hash(table_units),
        }
    return screened


def page_has_usable_evidence(base, page, payload):
    """True when a non-verification page still has usable prose or interpreted visuals."""
    if page in set(base.get("verification_pages", ())):
        return False
    items = (payload or {}).get("items", ())
    if any(item.get("status") == "interpreted" for item in items):
        return True
    return any(u["page"] == page and u.get("kind") in ("text", "table") and u.get("text", "").strip()
               for u in base.get("units", ()))


def enrich_visual_material(base, records, profile_hash, *, local_proofs=None, nonfigure_proofs=None,
                           source_descriptions=None, local_screened=None, degraded_pages=None,
                           allow_partial_visual_failure=False):
    """Rebuild planner input from G1 material and content-checked page checkpoints.

    The caller verifies the actual bytes behind each image reference. G1 supplies
    the validated inventory and omits the visuals field for known-empty views.
    """
    local_proofs = local_proofs or {}
    nonfigure_proofs = nonfigure_proofs or {}
    source_descriptions = source_descriptions or {}
    local_screened = local_screened or {}
    degraded_pages = degraded_pages or {}
    visuals = base.get("visuals", [])
    if base.get("visual_inventory_known") is False or not isinstance(visuals, list):
        rejected("GENERATION_VISUAL_INVENTORY_UNKNOWN", "没有可用于完整生成的已检查图表清单。")
    if not visuals:
        if records or local_proofs or nonfigure_proofs or local_screened or degraded_pages:
            _invalid_record()
        return base
    if degraded_pages and not allow_partial_visual_failure:
        _invalid_record()
    visuals_by_page = {}
    unit_ids = {unit["unit_id"] for unit in base["units"]}
    seen = set()
    for visual in visuals:
        visual_id, page = visual["visual_id"], visual["page"]
        if visual_id in seen or visual_id in unit_ids or not 1 <= page <= base["page_count"]:
            rejected("GENERATION_INVALID_VISUAL_EVIDENCE", "固定图表身份重复、与正文块冲突或超出原文页范围。")
        seen.add(visual_id)
        visuals_by_page.setdefault(page, []).append(visual)
    covered = set(records) | set(local_proofs) | set(source_descriptions) | set(local_screened) | set(degraded_pages)
    if (not isinstance(records, dict) or not isinstance(local_proofs, dict) or not isinstance(local_screened, dict)
            or not isinstance(degraded_pages, dict)
            or set(records) & set(local_proofs)
            or set(source_descriptions) & (set(records) | set(local_proofs))
            or set(local_screened) & (set(records) | set(local_proofs) | set(source_descriptions))
            or set(degraded_pages) & (set(records) | set(local_proofs) | set(source_descriptions) | set(local_screened))
            or covered != {str(page) for page in visuals_by_page}):
        rejected("GENERATION_VISUAL_EVIDENCE_REQUIRED", "存在尚未核对的固定图表页，不能完成笔记生成。")

    if not isinstance(nonfigure_proofs,dict) or any(not isinstance(p,dict) or str(p.get("page")) not in records
            for p in nonfigure_proofs.values()):
        _invalid_record()
    expected_screened = local_screened_pages(base) if local_screened else {}
    visual_evidence, visual_units, degraded_visuals = [], [], set()
    for page, page_visuals in sorted(visuals_by_page.items()):
        if str(page) in source_descriptions:
            ref = source_descriptions[str(page)]
            visual_evidence.append({"page":page, "source_description":ref})
            visual_units.append({"unit_id":ref["visual_id"], "page":page, "kind":"source_figure_description",
                                 "text":"[原文替代文本] " + ref["text"]})
            continue
        if str(page) in local_proofs:
            proof = local_proofs[str(page)]
            if (not isinstance(proof, dict) or proof != local_table_proof(base, page, proof.get("visual_id"), proof.get("unit_id"))):
                _invalid_record()
            visual_evidence.append({"page": page, "local_proof": deepcopy(proof)})
            continue
        if str(page) in local_screened:
            entry = local_screened[str(page)]
            if not isinstance(entry, dict) or entry != expected_screened.get(str(page)):
                _invalid_record()
            visual_evidence.append({"page": page, "local_screened": deepcopy(entry)})
            continue
        if str(page) in degraded_pages:
            entry = degraded_pages[str(page)]
            if (not isinstance(entry, dict) or entry.get("page") != page
                    or not page_has_usable_evidence(base, page, None)):
                _invalid_record()
            degraded_visuals.update(v["visual_id"] for v in page_visuals)
            visual_evidence.append({"page": page, "degraded_page": deepcopy(entry)})
            continue
        record = records[str(page)]
        payload = _checked_record(base, page, page_visuals, record, profile_hash)
        exempt = local_nonfigure_ids(base,page,record,nonfigure_proofs)
        observations = {item["visual_id"]: item for item in payload["items"]}
        usable = allow_partial_visual_failure and page_has_usable_evidence(base, page, payload)
        for visual in page_visuals:
            item = observations[visual["visual_id"]]
            if visual["visual_id"] in exempt:
                continue
            if visual["type"] == "page_verification" and item["status"] != "interpreted":
                rejected("GENERATION_VISUAL_EVIDENCE_REQUIRED", f"原文第 {page} 页有无法核对的图表，不能完成笔记生成。")
            if item["status"] == "failed":
                if usable:
                    degraded_visuals.add(visual["visual_id"])
                    continue
                rejected("GENERATION_VISUAL_EVIDENCE_REQUIRED", f"原文第 {page} 页有无法核对的图表，不能完成笔记生成。")
            if item["status"] == "interpreted":
                visual_units.append({"unit_id": item["visual_id"], "page": page, "kind": "visual_evidence",
                    "text": "[视觉模型解释，需与原图核对] " + item["description"].strip()})
        visual_evidence.append({"page": page, "profile_hash": profile_hash, "payload": payload,
            **{key: record[key] for key in ("input_sha256", "image_sha256", "payload_sha256")},
            **({"local_dispositions":[deepcopy(nonfigure_proofs[key]) for key in sorted(exempt)]} if exempt else {})})

    material = deepcopy(base)
    material["source_material_hash"] = material.pop("material_hash")
    material["units"] = sorted([*material["units"], *visual_units], key=lambda unit: unit["page"])
    excluded = set(nonfigure_proofs) | degraded_visuals
    if excluded:
        material["visuals"] = [v for v in material["visuals"] if v["visual_id"] not in excluded]
    scope = material.get("source_scope") or {"page_start":1,"page_end":material["page_count"]}
    missing = set(range(scope["page_start"], scope["page_end"] + 1)) - {unit["page"] for unit in material["units"]}
    if missing:
        rejected("GENERATION_PAGE_GAP", "仍有纯图页没有成功核对的实质证据，不能宣称完整读取。")
    material["visual_evidence"] = visual_evidence
    material["material_hash"] = canonical_hash(material)
    return material
