"""Reader-facing two-level outline and its separate primary evidence ledger."""
from collections import defaultdict
from typing import Literal

from pydantic import Field, StrictInt

from .generation_contracts import Contract, _parse, checked_model_text, checked_plan, rejected
from .generation_source_layout import expand_source_layout
from .generation_planning import LearningGoal

ATOMIC_OUTLINE_VERSION = "atomic-section-outline-v1"


class OutlineSection(Contract):
    title: str = Field(min_length=1, max_length=180)
    focus: str = Field(min_length=1, max_length=200)


class OutlineAtomic(Contract):
    title: str = Field(min_length=1, max_length=180)
    question: str = Field(min_length=1, max_length=240)
    start_index: StrictInt = Field(ge=0)
    shared_indices: list[StrictInt] = Field(default_factory=list, max_length=1000)
    sections: list[OutlineSection] = Field(default_factory=list, max_length=100)


class AtomicOutline(Contract):
    version: Literal["atomic-section-outline-v1"]
    title: str = Field(min_length=1, max_length=180)
    atomics: list[OutlineAtomic] = Field(min_length=1, max_length=100)


class GoalOutlineAtomic(OutlineAtomic):
    goal: LearningGoal


class GoalAtomicOutline(AtomicOutline):
    atomics: list[GoalOutlineAtomic] = Field(min_length=1, max_length=100)


def _read_outline(payload):
    rows = payload.get("atomics", ()) if isinstance(payload, dict) else ()
    has_goals = isinstance(rows, list) and any(isinstance(row, dict) and "goal" in row for row in rows)
    return _parse(GoalAtomicOutline if has_goals else AtomicOutline, payload).model_dump()


def _title_key(title):
    checked_model_text(title)
    if len(title.splitlines()) != 1 or not title.strip() or title.lstrip().startswith("#"):
        rejected("GENERATION_INVALID_PLAN", "Outline headings must be nonempty unformatted lines.")
    return " ".join(title.split()).casefold()


def checked_atomic_outline(payload, material, *, omissions=None):
    """Freeze an exact partition without making reader Sections into writer jobs."""
    outline=_read_outline(payload)
    _title_key(outline["title"])
    units=[u for u in material["units"] if u["unit_id"] not in (omissions or {})]
    ranges=[]
    atomic_keys=set()
    for num, atomic in enumerate(outline["atomics"], 1):
        title_key=_title_key(atomic["title"])
        if title_key in atomic_keys:
            rejected("GENERATION_INVALID_PLAN", "Atomic headings must be distinct.")
        atomic_keys.add(title_key)
        section_keys={title_key}
        for section in atomic["sections"]:
            section_key=_title_key(section["title"])
            if section_key in section_keys:
                rejected("GENERATION_INVALID_PLAN", "Section headings cannot repeat in their Atomic.")
            section_keys.add(section_key)
            checked_model_text(section["focus"])
        shared=atomic["shared_indices"]
        if any(i<0 or i>=len(units) for i in shared):
            rejected("GENERATION_INVALID_EVIDENCE", "Shared evidence index is outside available source.")
        ranges.append({"section_key":f"atomic-{num:02}","title":atomic["title"],
                       "question":atomic["question"],"start_index":atomic["start_index"],
                       "shared_unit_ids":[units[i]["unit_id"] for i in shared],
                       "block_keys":["body"]})  # compatibility only; not exposed to the planner
    ledger=checked_plan(expand_source_layout(
        {"version":"section-source-layout-v1","title":outline["title"],"sections":ranges},
        material,omissions=omissions),material)
    for atomic, row in zip(outline["atomics"],ledger["sections"],strict=True):
        task=row["tasks"][0]
        atomic["atomic_key"]=task["atom_key"]
        atomic["primary_unit_ids"]=task["primary_unit_ids"]
        atomic["shared_unit_ids"]=task["shared_unit_ids"]
    return outline | {"omissions":ledger["omissions"],
                      "page_allocation":physical_page_allocation(outline["atomics"],material,ledger["omissions"])}


def share_carryover_prose(rows, material, omissions):
    """Keep a preceding section's final prose when floats start the new page.

    Only bridge a page break when a non-prose boundary precedes a real
    heading on that same page. Keep primary ownership and do not copy
    the float; any prose already on the previous side needs no sharing.
    """
    units = [unit for unit in material["units"] if unit["unit_id"] not in (omissions or {})]
    headings = {h["block_id"] for h in material.get("headings", []) if h.get("block_id")}
    floats = {"chart", "table", "image", "figure", "code"}
    for previous, row in zip(rows, rows[1:]):
        start = row["start_index"]
        if not 0 < start < len(units):
            continue
        first = units[start]
        if (first["kind"] not in floats or first["page"] == units[start-1]["page"]
                or first["unit_id"] in headings):
            continue
        prose = []
        for idx in range(start+1, min(start+5, len(units))):
            unit = units[idx]
            if unit["page"] != first["page"]:
                break
            if unit["kind"] == "heading" or unit["unit_id"] in headings:
                if sum(len(units[j]["text"]) for j in prose) <= 1800:
                    previous["shared_indices"] = list(dict.fromkeys(
                        previous["shared_indices"] + prose))
                break
            if unit["kind"] in {"text", "paragraph"}:
                prose.append(idx)
    return rows


def _nearest_visible(sorted_visible, bad_index):
    below = [i for i in sorted_visible if i < bad_index]
    above = [i for i in sorted_visible if i > bad_index]
    nearby = []
    if below:
        nearby.append(below[-1])
    if above:
        nearby.append(above[0])
    return nearby


def checked_compact_outline(payload, material, omissions, visible):
    """Assign the retained preface to the first learning goal, never discard it."""
    proposal = _read_outline(payload)
    rows = proposal["atomics"]
    sorted_visible = sorted(visible)
    violations = []
    for num, atomic in enumerate(rows, 1):
        start = atomic["start_index"]
        if start not in visible:
            violations.append(
                f"atomic #{num} start_index={start} (nearby valid: {_nearest_visible(sorted_visible, start)})"
            )
        for shared in atomic["shared_indices"]:
            if shared not in visible:
                violations.append(
                    f"atomic #{num} shared_indices={shared} (nearby valid: {_nearest_visible(sorted_visible, shared)})"
                )
    if violations:
        shown = "; ".join(violations[:8])
        more = f" (+{len(violations) - 8} more)" if len(violations) > 8 else ""
        rejected(
            "GENERATION_INVALID_EVIDENCE",
            "Index was not shown in the planning cards: "
            f"{shown}{more}. Re-select start_index from displayed page_cards indices; "
            "remove non-essential shared_indices.",
        )
    starts = [a["start_index"] for a in rows]
    if starts != sorted(set(starts)):
        rejected("GENERATION_INVALID_PLAN", "Atomic 锚点必须唯一并按原文递增。")
    if starts[0] > 0:
        # The first semantic heading can follow the introduction. The leading
        # units have no competing owner and remain part of the first request.
        rows[0]["start_index"] = 0
        rows[0]["shared_indices"] = [index for index in rows[0]["shared_indices"] if index >= starts[0]]
    share_carryover_prose(rows, material, omissions)
    return checked_atomic_outline(proposal, material, omissions=omissions)


def physical_page_allocation(atomics, material, omissions):
    """Project validated block ownership onto physical pages without conflating partial and full skips."""
    units=material["units"]
    by_id={u["unit_id"]:u["page"] for u in units}
    primary,shared,skipped=defaultdict(list),defaultdict(list),defaultdict(list)
    for atomic in atomics:
        for kind,table in (("primary",primary),("shared",shared)):
            pages=sorted({by_id[i] for i in atomic[f"{kind}_unit_ids"]})
            atomic[f"{kind}_pages"]=pages
            for page in pages:
                table[page].append(atomic["atomic_key"])
    for unit,reason in omissions.items():
        skipped[by_id[unit]].append({"unit_id":unit,"reason":reason})
    scope=material.get("source_scope") or {"page_start":1,"page_end":material.get("page_count",max(by_id.values()))}
    rows=[]
    for n in range(scope["page_start"],scope["page_end"]+1):
        status=("partially_omitted" if skipped[n] else "included") if primary[n] else (
            "omitted" if skipped[n] else "no_evidence")
        rows.append({"page":n,"status":status,"primary_atomic_keys":primary[n],
                     "shared_atomic_keys":shared[n],"omissions":skipped[n]})
    return rows
