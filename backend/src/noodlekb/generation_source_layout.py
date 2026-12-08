"""Evidence ownership from a reading plan over the ordered source, not repeated ID lists."""
from typing import Literal
from pydantic import Field, StrictInt

from .generation_contracts import Contract, _parse, rejected
from .generation_ownership import expand_section_layout
from .generation_planning import Id, UnitId


class SectionBoundaries(Contract):
    section_key: Id
    title: str = Field(min_length=1,max_length=256)
    question: str = Field(min_length=1,max_length=2000)
    start_index: StrictInt = Field(ge=0)
    block_keys: list[Id] = Field(min_length=1,max_length=100)
    requires_sections: list[Id] = Field(default_factory=list,max_length=100)


class BoundedSection(SectionBoundaries):
    shared_unit_ids: list[UnitId] = Field(default_factory=list,max_length=1000)


class BoundedLayout(Contract):
    version: Literal["section-source-layout-v1"]
    title: str = Field(min_length=1,max_length=256)
    sections: list[BoundedSection] = Field(min_length=1,max_length=100)


LEARNING_LAYOUT_VERSION = "section-learning-layout-v2"


class LearningSection(SectionBoundaries):
    split_reason: str = Field(min_length=1, max_length=300)
    scope: str = Field(min_length=1, max_length=450)
    shared_indices: list[StrictInt] = Field(default_factory=list,max_length=1000)


class LearningLayout(BoundedLayout):
    version: Literal["section-learning-layout-v2"]
    sections: list[LearningSection] = Field(min_length=1,max_length=100)


def expand_learning_layout(payload, material, *, omissions=None):
    """Keep editorial intent separate from the frozen evidence ledger."""
    outline=_parse(LearningLayout,payload).model_dump()
    units=[u for u in material["units"] if u["unit_id"] not in (omissions or {})]
    ranges=[]
    for entry in outline["sections"]:
        shared=entry["shared_indices"]
        if any(i<0 or i>=len(units) for i in shared):
            rejected("GENERATION_INVALID_EVIDENCE","Shared evidence index is outside the available source.")
        row={k:v for k,v in entry.items() if k not in {"split_reason","scope","shared_indices"}}
        row["shared_unit_ids"]=[units[i]["unit_id"] for i in shared]
        ranges.append(row)
    expanded=expand_source_layout(
        {"version":"section-source-layout-v1","title":outline["title"],"sections":ranges},
        material,omissions=omissions)
    return expanded,outline


def expand_source_layout(payload, material, *, omissions=None):
    """One ordered partition, lossless coverage. No guesses about unknown evidence."""
    out=_parse(BoundedLayout,payload).model_dump()
    sections=out["sections"]
    omissions = omissions or {}
    units=[unit for unit in material["units"] if unit["unit_id"] not in omissions]
    starts=[s.pop("start_index") for s in sections]
    if not units or starts[0]!=0 or starts!=sorted(set(starts)) or starts[-1]>=len(units):
        rejected("GENERATION_INVALID_PLAN","分节起点须按固定证据顺序递增、从首块开始、不得越界。")
    ownership={}
    for section,first,last in zip(sections,starts,starts[1:]+[len(units)],strict=True):
        for unit in units[first:last]:
            ownership[unit["unit_id"]]=section["section_key"]
    if len(ownership)!=len(units):
        rejected("GENERATION_INVALID_EVIDENCE","固定证据的单元身份不唯一。")
    return expand_section_layout(out|{"version":"section-layout-v1","ownership":ownership,"omissions":omissions},material)
