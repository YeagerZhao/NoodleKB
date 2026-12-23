"""Validate server-owned coverage gaps for partial Section delivery."""
from .errors import KnowledgeError
from .generation_contracts import _parse, checked_atom, rejected
from .generation_planning import SECTION_PLAN_VERSION, SectionAtom

PARTIAL_SECTION_ERROR_CODES = frozenset({
    "GENERATION_INCOMPLETE_COVERAGE", "GENERATION_EVIDENCE_GAP", "GENERATION_INVALID_EVIDENCE",
    "GENERATION_INVALID_OUTPUT", "GENERATION_ATOM_MISMATCH", "GENERATION_INVALID_GAP_REVIEW",
    "GENERATION_INVALID_REPAIR", "GENERATION_ANSWER_INVALID_RESPONSE",
    "GENERATION_ANSWER_TIMEOUT", "GENERATION_ANSWER_TRANSPORT_ERROR",
    "GENERATION_ANSWER_PROVIDER_HTTP_ERROR", "GENERATION_INPUT_TOO_LONG",
})
PARTIAL_STATUS = "partial"


def _invalid():
    rejected("GENERATION_INVALID_SECTION_FAILURE", "部分交付的占位记录与冻结小节、任务或原文页不一致。")


def section_failure(plan, material, section_key, atom_keys, error_code):
    """Bind a known Section content failure to its planned primary source pages."""
    if (plan.get("version") != SECTION_PLAN_VERSION or not isinstance(error_code, str)
        or error_code not in PARTIAL_SECTION_ERROR_CODES or not isinstance(atom_keys, list)
        or not atom_keys or any(not isinstance(key, str) for key in atom_keys)
        or len(atom_keys) != len(set(atom_keys))):
        _invalid()
    section = next((value for value in plan["sections"] if value["section_key"] == section_key), None)
    if section is None:
        _invalid()
    selected = set(atom_keys)
    tasks = [task for task in section["tasks"] if task["atom_key"] in selected]
    if len(tasks) != len(selected):
        _invalid()
    units = {unit["unit_id"]: unit["page"] for unit in material["units"]}
    pages = sorted({units[unit_id] for task in tasks for unit_id in task["primary_unit_ids"]})
    if not pages or any(type(page) is not int or not 1 <= page <= material["page_count"] for page in pages):
        _invalid()
    return {"section_key": section_key, "atom_keys": [task["atom_key"] for task in tasks],
            "error_code": error_code, "pages": pages}


def failed_atom_keys(failures):
    return {key for failure in failures for key in failure["atom_keys"]}


def checked_section_failures(plan, material, failures, successful_atom_keys):
    """Accept the exact failure/success partition and return it in plan order."""
    if failures is None or failures == []:
        return []
    if not isinstance(failures, list):
        _invalid()
    order = {task["atom_key"]: index for index, task in enumerate(
        task for section in plan.get("sections", []) for task in section["tasks"])}
    seen, checked = set(), []
    for failure in failures:
        if not isinstance(failure, dict):
            _invalid()
        expected = section_failure(plan, material, failure.get("section_key"),
                                   failure.get("atom_keys"), failure.get("error_code"))
        if (failure != expected or not isinstance(failure.get("pages"), list)
            or any(type(page) is not int for page in failure["pages"]) or seen.intersection(expected["atom_keys"])):
            _invalid()
        seen.update(expected["atom_keys"])
        checked.append(expected)
    successful = set(successful_atom_keys)
    if seen & successful or seen | successful != set(order) or len(successful) != len(successful_atom_keys):
        _invalid()
    return sorted(checked, key=lambda failure: order[failure["atom_keys"][0]])


def checked_delivery_atom(payload, atom_plan, material):
    """Validate identity, blocks and fixed source IDs, preserving the writer's draft."""
    if atom_plan.get("plan_version") != SECTION_PLAN_VERSION:
        _invalid()
    if not isinstance(payload, dict):
        rejected("GENERATION_INVALID_OUTPUT", "Section 草稿必须是原结构化对象。")
    body = _parse(SectionAtom, payload).model_dump()
    if material.get("preserve_planned_blocks"):
        from .generation_reading_export import has_reader_body
        if any(not has_reader_body(b["markdown"]) for b in body["blocks"]):
            rejected("GENERATION_INVALID_OUTPUT", "正文只包含标题或配图标记。")
    probe = body | {"gaps": []}
    try:
        checked_atom(probe, atom_plan, material)
    except KnowledgeError as error:
        if error.code != "GENERATION_INCOMPLETE_COVERAGE":
            raise
        # The original probe passed all identity, order and source-ID checks
        # before coverage failed. This replacement is only a validation probe.
        first, *rest = probe["blocks"]
        checked_atom(probe | {"blocks": [first | {"evidence_ids": atom_plan["primary_unit_ids"]}, *rest]},
                     atom_plan, material)
    return payload


def actual_evidence_ids(atom, atom_plan):
    used = {unit_id for block in atom["blocks"] for unit_id in block["evidence_ids"]}
    return [unit_id for unit_id in atom_plan["evidence_ids"] if unit_id in used]


def delivery_gaps(atom, atom_plan):
    used = set(actual_evidence_ids(atom, atom_plan))
    missing = [unit_id for unit_id in atom_plan["primary_unit_ids"] if unit_id not in used]
    gaps = atom.get("gaps", [])
    if not missing and not gaps:
        return None
    return {"section_key": atom_plan["section_key"], "atom_key": atom_plan["atom_key"],
            "missing_unit_ids": missing, "reported_gap_count": len(gaps)}
