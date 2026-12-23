"""Frozen lecture plans and evidence-bound Atom contracts, independent of runners."""
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import KnowledgeError

CONTRACT_VERSION = "lecture-atoms-v1"
STRUCTURAL_KINDS = {"navigation", "copyright", "footer", "header", "page_number"}

# Shared evidence boundary; each independent model call needs the same rule.
VISUAL_EVIDENCE_RULES = """Use only supplied original evidence to establish visual meaning and relations.
Distinguish visible content from interpretation; unreadable labels and uncertain marker
meanings, counts or positions must remain uncertain. A model interpretation is not
verbatim source text and cannot override readable original text, captions or legends.
"""


def canonical_hash(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def atom_input_hash(material_hash, model_profile_hash, plan, atom_plan):
    return canonical_hash({'material_hash': material_hash, 'model_profile_hash': model_profile_hash,
        'plan': plan, 'atom_plan': atom_plan, 'template_version': (
            'section-first-v2' if plan.get('version') == 'section-first-v2' else 'lecture-v1')})


def rejected(code, message, *, issue=None):
    error = KnowledgeError(code, message, 422)
    error.validation_issue = issue
    raise error


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AtomPlan(Contract):
    atom_key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    title: str = Field(min_length=1, max_length=256)
    evidence_ids: list[str] = Field(min_length=1, max_length=1000)


class LecturePlan(Contract):
    title: str = Field(min_length=1, max_length=256)
    atoms: list[AtomPlan] = Field(min_length=1, max_length=100)
    assignments: dict[str, str]
    omissions: dict[str, str] = Field(default_factory=dict)


class AtomBlock(Contract):
    markdown: str = Field(min_length=1, max_length=100000)
    evidence_ids: list[str] = Field(min_length=1, max_length=1000)


class Atom(Contract):
    atom_key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    title: str = Field(min_length=1, max_length=256)
    blocks: list[AtomBlock] = Field(min_length=1, max_length=100)
    gaps: list[str] = Field(default_factory=list, max_length=100)


class ReviewIssue(Contract):
    rule_id: str = Field(min_length=1, max_length=64)
    severity: Literal["blocker", "warning"]
    atom_key: str = Field(min_length=1, max_length=64)
    location: str = Field(min_length=1, max_length=256)
    evidence_ids: list[str] = Field(default_factory=list, max_length=1000)
    evidence: str = Field(min_length=1, max_length=4000)
    suggestion: str = Field(min_length=1, max_length=4000)


class Review(Contract):
    passed: bool
    checked_atom_keys: list[str] = Field(min_length=1, max_length=100)
    issues: list[ReviewIssue] = Field(default_factory=list, max_length=100)


def _parse(contract, payload):
    try:
        return contract.model_validate(payload)
    except ValidationError:
        rejected("GENERATION_INVALID_OUTPUT", "生成结果不符合冻结的结构契约。")


def validation_issue(error):
    """A short diagnostic for model outputs, without values or arbitrary keys."""
    cause = error.__context__
    if not isinstance(cause, ValidationError):
        return getattr(error, "validation_issue", None) or error.code
    fields = {"version", "atomics", "title", "question", "start_index", "shared_indices",
              "start_anchor", "shared_anchors",
              "sections", "focus", "goal", "goal_id", "must_cover", "required_figure_ids",
              "atom_key", "blocks", "block_key", "markdown", "evidence_ids", "gaps",
              "page", "items", "visual_id", "status", "description", "reason",
              "passed", "checked_atom_keys", "issues", "rule_id", "severity", "location", "evidence", "suggestion"}
    issue = cause.errors(include_input=False, include_context=False, include_url=False)[0]
    path = ".".join(str(k) if type(k) is int or k in fields else "?" for k in issue["loc"])
    return f"{path or 'root'} ({issue['type']})"


def checked_model_text(value):
    """Only program-bound evidence may introduce the application's source protocol."""
    if "\0" in value or "noodlekb:" in value.casefold():
        rejected("GENERATION_INVALID_OUTPUT", "模型文本包含空字符或未经程序绑定的来源引用。")
    return value


def _unique(values, code="GENERATION_INVALID_EVIDENCE"):
    if len(values) != len(set(values)):
        rejected(code, "生成结果包含重复身份。", issue="duplicate_id")


def checked_plan(payload, material):
    """Adapted from old next.assembly_generation.checked_source_draft accounting.

    Keep exact assigned/omitted set accounting; reject invented metadata rather
    than cleaning it silently. New Atoms are knowledge points, not old ATOMIC notes.
    """
    if isinstance(payload, dict) and payload.get("version") == "section-first-v2":
        from .generation_planning import checked_section_plan
        return checked_section_plan(payload, material)
    plan = _parse(LecturePlan, payload)
    units = {u["unit_id"]: u for u in material["units"]}
    keys = [a.atom_key for a in plan.atoms]
    _unique(keys, "GENERATION_INVALID_PLAN")
    included, omitted = set(plan.assignments), set(plan.omissions)
    if included & omitted or included | omitted != set(units):
        rejected("GENERATION_INCOMPLETE_COVERAGE", "每个原文块必须明确归属或结构性排除，且不能越界或重叠。")
    if set(plan.assignments.values()) != set(keys):
        rejected("GENERATION_INVALID_PLAN", "每个 Atom 必须具有真实原文归属，不能指向未知 Atom。")
    checked_model_text(plan.title)
    for unit_id, reason in plan.omissions.items():
        checked_model_text(reason)
        if not reason.strip() or units[unit_id]["kind"] not in STRUCTURAL_KINDS:
            rejected("GENERATION_SUBSTANTIVE_OMISSION", "首轮不能排除实质原文块；结构性排除必须有理由。")
    for atom in plan.atoms:
        checked_model_text(atom.title)
        _unique(atom.evidence_ids)
        if not atom.title.strip() or any(c in atom.title for c in "\r\n\0"):
            rejected("GENERATION_INVALID_PLAN", "Atom 标题无效。")
        if not set(atom.evidence_ids) <= set(units):
            rejected("GENERATION_INVALID_EVIDENCE", "Atom 计划引用了冻结范围外的原文块。")
        assigned = {u for u, key in plan.assignments.items() if key == atom.atom_key}
        if not assigned <= set(atom.evidence_ids):
            rejected("GENERATION_INCOMPLETE_COVERAGE", "Atom 证据必须包含全部主归属原文块。")
    if not plan.title.strip() or any(c in plan.title for c in "\r\n\0"):
        rejected("GENERATION_INVALID_PLAN", "笔记标题无效。")
    return plan.model_dump()


def checked_atom(payload, atom_plan, material):
    if atom_plan.get("plan_version") == "section-first-v2":
        from .generation_planning import checked_section_atom
        return checked_section_atom(payload, atom_plan, material)
    atom = _parse(Atom, payload)
    checked_model_text(atom.title)
    if atom.atom_key != atom_plan["atom_key"] or atom.title != atom_plan["title"]:
        rejected("GENERATION_ATOM_MISMATCH", "Atom 身份或标题与冻结计划不一致。")
    allowed = set(atom_plan["evidence_ids"])
    if not allowed <= {u["unit_id"] for u in material["units"]}:
        rejected("GENERATION_INVALID_EVIDENCE", "冻结计划含有无效原文证据。")
    used = set()
    for block in atom.blocks:
        _unique(block.evidence_ids)
        if not set(block.evidence_ids) <= allowed:
            rejected("GENERATION_INVALID_EVIDENCE", "Atom 正文引用了计划外或虚构的原文块。")
        checked_model_text(block.markdown)
        if not block.markdown.strip():
            rejected("GENERATION_INVALID_OUTPUT", "正文为空或包含未经程序绑定的来源引用。")
        used.update(block.evidence_ids)
    if used != allowed:
        rejected("GENERATION_INCOMPLETE_COVERAGE", "Atom 未处理计划中的全部原文证据。")
    if atom.gaps:
        rejected("GENERATION_EVIDENCE_GAP", "Atom 仍有未解决缺证，不能作为成功产物发布。")
    return atom.model_dump()


def checked_review(payload, atoms, material):
    review = _parse(Review, payload)
    keys = {a["atom_key"] for a in atoms}
    _unique(review.checked_atom_keys, "GENERATION_INVALID_REVIEW")
    if set(review.checked_atom_keys) != keys:
        rejected("GENERATION_INVALID_REVIEW", "Review 必须逐项核对全部 Atom。")
    allowed = {u["unit_id"] for u in material["units"]}
    for issue in review.issues:
        if issue.atom_key not in keys or not set(issue.evidence_ids) <= allowed:
            rejected("GENERATION_INVALID_REVIEW", "Review 指向未知 Atom 或范围外证据。")
    if not review.passed or any(i.severity == "blocker" for i in review.issues):
        rejected("GENERATION_REVIEW_BLOCKED", "原文对照 Review 存在阻断项，未发布。")
    return review.model_dump()


def apply_atom_patch(old_atoms, replacements, plan, material):
    """Adapted from old apply_source_patch: replace only explicitly named units.

    Evidence assignments and scope stay frozen; adding/removing knowledge points
    needs a new plan, not a repair that rewrites already verified content.
    """
    old = {a["atom_key"]: a for a in old_atoms}
    from .generation_planning import compiled_atoms
    ordered = compiled_atoms(plan)
    by_key = {a["atom_key"]: a for a in ordered}
    keys = [a["atom_key"] for a in replacements]
    _unique(keys, "GENERATION_INVALID_PATCH")
    if set(old) != set(by_key) or not set(keys) <= set(old):
        rejected("GENERATION_INVALID_PATCH", "局部修复只能替换冻结计划内已有 Atom。")
    fixed = dict(old)
    for replacement in replacements:
        key = replacement["atom_key"]
        fixed[key] = checked_atom(replacement, by_key[key], material)
    return [fixed[a["atom_key"]] for a in ordered]

