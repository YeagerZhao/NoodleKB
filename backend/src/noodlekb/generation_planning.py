"""Versioned Section-first plans: one stored plan, derived execution tasks."""
from copy import deepcopy
from collections import defaultdict
import re
from typing import Annotated, Literal

from pydantic import Field

from .generation_contracts import (Contract, STRUCTURAL_KINDS, _parse, _unique,
                                   checked_model_text, rejected)

SECTION_PLAN_VERSION = "section-first-v2"
SECTION_MANIFEST_VERSION = "generation-v2"
SECTION_RENDER_POLICY = "section-first-render-v1"
Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
UnitId = Annotated[str, Field(min_length=1, max_length=256)]


class SectionTask(Contract):
    atom_key: Id
    title: str = Field(min_length=1, max_length=256)
    primary_unit_ids: list[UnitId] = Field(min_length=1, max_length=1000)
    shared_unit_ids: list[UnitId] = Field(default_factory=list, max_length=1000)
    block_keys: list[Id] = Field(min_length=1, max_length=100)


class LearningGoal(Contract):
    goal_id: Id
    must_cover: list[str] = Field(min_length=1, max_length=24)
    required_figure_ids: list[UnitId] = Field(default_factory=list, max_length=100)


class ReadingSection(Contract):
    section_key: Id
    title: str = Field(min_length=1, max_length=256)
    question: str = Field(min_length=1, max_length=2000)
    requires_sections: list[Id] = Field(default_factory=list, max_length=100)
    tasks: list[SectionTask] = Field(min_length=1, max_length=100)


class SectionLecturePlan(Contract):
    version: Literal["section-first-v2"]
    title: str = Field(min_length=1, max_length=256)
    sections: list[ReadingSection] = Field(min_length=1, max_length=100)
    omissions: dict[UnitId, str] = Field(default_factory=dict)


class GoalReadingSection(ReadingSection):
    goal: LearningGoal


class GoalSectionLecturePlan(SectionLecturePlan):
    sections: list[GoalReadingSection] = Field(min_length=1, max_length=100)


class SectionAtomBlock(Contract):
    block_key: Id
    markdown: str = Field(min_length=1, max_length=100000)
    evidence_ids: list[UnitId] = Field(min_length=1, max_length=1000)


class SectionAtom(Contract):
    atom_key: Id
    title: str = Field(min_length=1, max_length=256)
    blocks: list[SectionAtomBlock] = Field(min_length=1, max_length=100)
    gaps: list[str] = Field(default_factory=list, max_length=100)


def checked_section_text(value, *, title=False):
    checked_model_text(value)
    if "noodlekb-block:" in value.casefold():
        rejected("GENERATION_INVALID_OUTPUT", "模型文本不能伪造程序维护的小节定位标记。")
    if not value.strip() or (title and any(c in value for c in "\r\n")):
        rejected("GENERATION_INVALID_PLAN", "规划文本为空或标题含换行。")
    return value


def _check_dependencies(sections):
    positions = {section.section_key: index for index, section in enumerate(sections)}
    for index, section in enumerate(sections):
        _unique(section.requires_sections, "GENERATION_INVALID_PLAN")
        if any(key not in positions or positions[key] >= index for key in section.requires_sections):
            rejected("GENERATION_INVALID_PLAN", "阅读前提必须是已经列出的其他Section，不能自引、前向或循环。")


# These cues describe source material, not instructions to the assistant.
_OPTIONAL_PAGE = re.compile(
    r"(?im)^\s*(?:\[optional\]|optional(?:\s+slide|\s+page|\s+example)?|"
    r"(?:this\s+(?:slide|page|example)\s+)?can be skipped|选读|可跳过|本页可跳过)\s*[。.!：:]?\s*$")
_TEACHING_MARK = re.compile(r"[=$∑∀∫≤≥∂]|\\(?:frac|sum|begin)|\b(?:theorem|lemma|assumption|result)\b|定理|假设|结论|公式|命题", re.I)
_TEXT_KINDS = {"text", "heading", "title", "list", "page_footnote"}


_READING_GUIDE = re.compile(r"^(?:这篇(?:讲义|文章)怎样读|(?:本章|本节|本讲|本讲义)(?:如何|怎样)阅读|阅读指南|快速导航|目录|how to read(?: this (?:chapter|document|note))?|table of contents)$", re.I)


def _heading_label(text):
    return re.sub(r"[\W_]+", "", re.sub(r"<[^>]*>", "", text)).casefold()


def _navigation_units(material):
    units = material["units"]
    heading_ids = {h["block_id"] for h in material.get("headings", []) if "block_id" in h}
    heads = [(i, u) for i, u in enumerate(units) if u["unit_id"] in heading_ids]
    if not heads:
        return {}
    candidates = {}
    first_index, first = heads[0]
    later_titles = {_heading_label(u["text"]) for _, u in heads[1:]}
    toc = [u for u in units[:first_index] if u["page"] == first["page"] and u["kind"] == "text"
           and _heading_label(u["text"]) in later_titles]
    if len(toc) >= 3:
        candidates.update({u["unit_id"]: {"kind": "duplicate_navigation"} for u in toc})
    for h, (i, head) in enumerate(heads[:-1]):
        if not _READING_GUIDE.fullmatch(head["text"].strip()):
            continue
        end = heads[h+1][0]
        section = units[i:end]
        if len(section) > 30 or any(u["kind"] not in _TEXT_KINDS | STRUCTURAL_KINDS for u in section):
            continue
        if any(_TEACHING_MARK.search(u["text"]) for u in section[1:]):
            continue
        candidates.update({u["unit_id"]: {"kind": "navigation_section"} for u in section})
    return candidates


def reading_omission_candidates(material):
    """Return opt-in omissions and their retained source basis, not an automatic filter."""
    units = material["units"]
    out = _navigation_units(material) | {u["unit_id"]: {"kind": "structural"} for u in units if u["kind"] in STRUCTURAL_KINDS}
    by_page = defaultdict(list)
    for u in units:
        if u["kind"] not in STRUCTURAL_KINDS:
            by_page[u["page"]].append(u)
    visual_pages = {v["page"] for v in material.get("visuals", [])}
    primaries = {}
    for page, page_units in sorted(by_page.items()):
        if page in visual_pages or any(u["kind"] not in _TEXT_KINDS for u in page_units):
            continue
        signature = tuple((u["kind"], " ".join(u["text"].split())) for u in page_units)
        if signature in primaries:
            for u, retained in zip(page_units, primaries[signature], strict=True):
                out[u["unit_id"]] = {"kind": "duplicate", "keep_unit_id": retained["unit_id"], "keep_page": retained["page"]}
            continue
        combined = "\n".join(u["text"] for u in page_units)
        if _OPTIONAL_PAGE.search(combined) and not _TEACHING_MARK.search(combined):
            for u in page_units:
                out[u["unit_id"]] = {"kind": "explicit_optional", "page": page}
            continue
        primaries[signature] = page_units
    return out


def check_learning_goals(goals, visuals):
    """Apply the same contract during planner correction and final compilation."""
    _unique([goal.goal_id for goal in goals], "GENERATION_INVALID_PLAN")
    for number, goal in enumerate(goals, 1):
        for point in goal.must_cover:
            checked_section_text(point, title=True)
        _unique(goal.must_cover, "GENERATION_INVALID_PLAN")
        _unique(goal.required_figure_ids)
        invalid = [i for i, key in enumerate(goal.required_figure_ids, 1) if key not in visuals]
        if invalid:
            rejected("GENERATION_INVALID_EVIDENCE",
                     f"Chapter {number} required_figure_ids entries {invalid} (1-based) are outside the inventory. Copy exact IDs "
                     "from available_figure_ids for that example. Use [] if none exist.",
                     issue="unknown_figure")


def checked_section_plan(payload, material):
    rows = payload.get("sections", ()) if isinstance(payload, dict) else ()
    goals = isinstance(rows, list) and any(isinstance(row, dict) and "goal" in row for row in rows)
    plan = _parse(GoalSectionLecturePlan if goals else SectionLecturePlan, payload)
    if goals:
        check_learning_goals([s.goal for s in plan.sections],
                             {v["visual_id"] for v in material.get("visuals", ())})
    units = {unit["unit_id"]: unit for unit in material["units"]}
    checked_section_text(plan.title, title=True)
    _unique([section.section_key for section in plan.sections], "GENERATION_INVALID_PLAN")
    _check_dependencies(plan.sections)
    tasks = [task for section in plan.sections for task in section.tasks]
    if len(tasks) > 100:
        rejected("GENERATION_INVALID_PLAN", "同一计划最多100个生成任务。")
    _unique([task.atom_key for task in tasks], "GENERATION_INVALID_PLAN")
    for task in tasks:
        _unique(task.block_keys, "GENERATION_INVALID_PLAN")
    primary = [key for task in tasks for key in task.primary_unit_ids]
    _unique(primary, "GENERATION_INVALID_PLAN")
    included, omitted = set(primary), set(plan.omissions)
    if included & omitted or included | omitted != set(units):
        rejected("GENERATION_INCOMPLETE_COVERAGE", "每个原文块须有唯一主归属或合法排除，不能越界或遗漏。")
    eligible = reading_omission_candidates(material) if omitted else {}
    for key, reason in plan.omissions.items():
        checked_section_text(reason)
        allowed = eligible.get(key)
        if allowed is None or (allowed["kind"] == "duplicate" and allowed["keep_unit_id"] not in included):
            rejected("GENERATION_SUBSTANTIVE_OMISSION", "原文块不在可省略清单中，或其对应的同内容证据未保留。")
    for section in plan.sections:
        checked_section_text(section.title, title=True)
        checked_section_text(section.question)
        for task in section.tasks:
            checked_section_text(task.title, title=True)
            _unique(task.shared_unit_ids)
            if (set(task.primary_unit_ids) & set(task.shared_unit_ids)
                    or not set(task.shared_unit_ids) <= included):
                rejected("GENERATION_INVALID_EVIDENCE", "共享证据须来自其他主归属，不能重复自身或引用排除/未知块。")
    return plan.model_dump()


def compiled_atoms(plan):
    """Derive runner input; callers persist and hash the original checked plan."""
    if plan.get("version") != SECTION_PLAN_VERSION:
        return plan["atoms"]
    atoms = []
    for section in plan["sections"]:
        for task in section["tasks"]:
            evidence = list(dict.fromkeys([*task["primary_unit_ids"], *task["shared_unit_ids"]]))
            atoms.append({**deepcopy(task), "plan_version": SECTION_PLAN_VERSION,
                "section_key": section["section_key"], "section_title": section["title"],
                "question": section["question"], "requires_sections": list(section["requires_sections"]),
                **({"goal": deepcopy(section["goal"])} if "goal" in section else {}),
                "evidence_ids": evidence,
                "section_tasks": [{"atom_key": sibling["atom_key"], "title": sibling["title"],
                                   "block_keys": list(sibling["block_keys"])} for sibling in section["tasks"]]})
    return atoms


def checked_section_atom(payload, atom_plan, material):
    atom = _parse(SectionAtom, payload)
    checked_section_text(atom.title, title=True)
    if atom.atom_key != atom_plan["atom_key"] or atom.title != atom_plan["title"]:
        rejected("GENERATION_ATOM_MISMATCH", "Atom身份或标题与冻结任务不一致。")
    keys = [block.block_key for block in atom.blocks]
    if keys != atom_plan["block_keys"]:
        rejected("GENERATION_INVALID_OUTPUT", "Atom块标识和顺序必须与冻结任务完全一致。")
    allowed = set(atom_plan["evidence_ids"])
    primary = set(atom_plan["primary_unit_ids"])
    if (not primary or not primary <= allowed
            or not allowed <= {unit["unit_id"] for unit in material["units"]}):
        rejected("GENERATION_INVALID_EVIDENCE", "冻结任务证据范围无效。")
    used = set()
    for block in atom.blocks:
        _unique(block.evidence_ids)
        if not set(block.evidence_ids) <= allowed:
            rejected("GENERATION_INVALID_EVIDENCE", "Atom引用了任务外或虚构的原文。")
        checked_section_text(block.markdown)
        used.update(block.evidence_ids)
    if not primary <= used:
        rejected("GENERATION_INCOMPLETE_COVERAGE", "Atom必须处理全部主证据，共享上下文不必重复成文。")
    if atom.gaps:
        rejected("GENERATION_EVIDENCE_GAP", "Atom仍有未解决缺证，不能作为成功产物发布。")
    return atom.model_dump()
