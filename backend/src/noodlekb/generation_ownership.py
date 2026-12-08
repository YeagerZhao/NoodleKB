"""One explicit primary owner per source unit, separate from shared links."""
from typing import Literal

from pydantic import Field

from .generation_contracts import Contract, _parse, rejected
from .generation_planning import Id, UnitId, SECTION_PLAN_VERSION


class OwnedTask(Contract):
    atom_key: Id
    title: str = Field(min_length=1,max_length=256)
    shared_unit_ids: list[UnitId] = Field(default_factory=list,max_length=1000)
    block_keys: list[Id] = Field(min_length=1,max_length=100)


class OwnedSection(Contract):
    section_key: Id
    title: str = Field(min_length=1,max_length=256)
    question: str = Field(min_length=1,max_length=2000)
    requires_sections: list[Id] = Field(default_factory=list,max_length=100)
    tasks: list[OwnedTask] = Field(min_length=1,max_length=100)


class OwnershipPlan(Contract):
    version: Literal["section-ownership-v1"]
    title: str = Field(min_length=1,max_length=256)
    sections: list[OwnedSection] = Field(min_length=1,max_length=100)
    ownership: dict[UnitId,Id] = Field(min_length=1)
    omissions: dict[UnitId,str] = Field(default_factory=dict)


def expand_ownership_plan(payload, material):
    """Invert the ownership map; never pick an owner or fabricate source."""
    p=_parse(OwnershipPlan,payload).model_dump()
    tasks={}
    for section in p["sections"]:
        for task in section["tasks"]:
            atom=task["atom_key"]
            if atom in tasks:
                rejected("GENERATION_INVALID_PLAN","规划包含重复的任务身份。")
            task["primary_unit_ids"]=[]
            tasks[atom]=task
    owned=p.pop("ownership")
    known=[unit["unit_id"] for unit in material["units"]]
    if not set(owned)<=set(known) or not set(owned.values())<=set(tasks) or set(owned)&set(p["omissions"]):
        rejected("GENERATION_INVALID_EVIDENCE","主归属必须来自固定来源并指向实际任务。")
    for unit in known:
        if unit in owned:
            tasks[owned[unit]]["primary_unit_ids"].append(unit)
    for task in tasks.values():
        # The explicit single owner is authoritative; an identical shared link
        # in that owner would just repeat the same material, not add evidence.
        main=set(task["primary_unit_ids"])
        task["shared_unit_ids"]=[u for u in task["shared_unit_ids"] if u not in main]
    return p | {"version":SECTION_PLAN_VERSION}



def ownership_failure_counts(payload, material):
    """Count structural defects without returning source text, IDs or output text."""
    from pydantic import ValidationError
    try:
        p=OwnershipPlan.model_validate(payload)
    except ValidationError as err:
        errors=err.errors(include_url=False,include_context=False,include_input=False)
        return {"schema_errors":len(errors), "schema_error_types":sorted({x["type"] for x in errors})}
    known={u["unit_id"] for u in material["units"]}
    tasks=[t for section in p.sections for t in section.tasks]
    keys={t.atom_key for t in tasks}
    owned=set(p.ownership)
    omitted=set(p.omissions)
    return {"duplicate_task_keys":len(tasks)-len(keys),
            "unknown_owned_units":len(owned-known),
            "ownership_to_unknown_tasks":sum(x not in keys for x in p.ownership.values()),
            "owned_and_omitted_units":len(owned&omitted),
            "unowned_known_units":len(known-owned-omitted),
            "unknown_shared_units":len({x for t in tasks for x in t.shared_unit_ids}-known)}



class LayoutSection(Contract):
    section_key: Id
    title: str = Field(min_length=1,max_length=256)
    question: str = Field(min_length=1,max_length=2000)
    requires_sections: list[Id] = Field(default_factory=list,max_length=100)
    shared_unit_ids: list[UnitId] = Field(default_factory=list,max_length=1000)
    block_keys: list[Id] = Field(min_length=1,max_length=100)


class SectionOwnershipLayout(Contract):
    version: Literal["section-layout-v1"]
    title: str = Field(min_length=1,max_length=256)
    sections: list[LayoutSection] = Field(min_length=1,max_length=100)
    ownership: dict[UnitId,Id] = Field(min_length=1)
    omissions: dict[UnitId,str] = Field(default_factory=dict)


def expand_section_layout(payload, material):
    """A Section is the writing unit; there is no second identifier to invent."""
    layout=_parse(SectionOwnershipLayout,payload).model_dump()
    for section in layout["sections"]:
        section["tasks"]=[{"atom_key":section["section_key"],"title":section["title"],
                           "shared_unit_ids":section.pop("shared_unit_ids"),
                           "block_keys":section.pop("block_keys")}]
    return expand_ownership_plan(layout|{"version":"section-ownership-v1"},material)
