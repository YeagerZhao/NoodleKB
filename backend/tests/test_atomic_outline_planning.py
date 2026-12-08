import copy
import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_atomic_outline import ATOMIC_OUTLINE_VERSION, checked_atomic_outline
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from test_section_model import CapturingClient


def sample():
    material={"title":"Fixture","units":[
        {"unit_id":"pn","page":1,"text":"1","kind":"page_number"},
        {"unit_id":"a","page":1,"text":"Definition","kind":"text"},
        {"unit_id":"b","page":2,"text":"Case setup","kind":"text"},
        {"unit_id":"c","page":3,"text":"Outcome","kind":"text"}]}
    layout={"version":ATOMIC_OUTLINE_VERSION,"title":"Notes","atomics":[
        {"title":"Definition","question":"What is it?","start_index":0},
        {"title":"Worked case","question":"Why did it fail?","start_index":1,"shared_indices":[0],
         "sections":[{"title":"Setup","focus":"Conditions"},{"title":"Result","focus":"Observed outcome"}]}]}
    return material,layout


def test_lecture_plan_sees_visual_meaning_without_requiring_every_panel():
    from noodlekb.generation_workflow_v4 import LECTURE_FIGURE_POLICY
    from noodlekb.generation_atomic_parallel import compile_outline

    material, layout = sample()
    material.update(page_count=3, lecture_figure_policy=LECTURE_FIGURE_POLICY)
    material["visuals"] = []
    for vid, description in (("v1", "Compare the before and after distributions."),
                             ("v2", "Repeated drawing of the introductory example.")):
        material["units"].append({"unit_id": vid, "kind": "visual_evidence", "page": 3, "text": description})
        material["visuals"].append({"visual_id": vid, "page": 3, "type": "image"})
    for i, row in enumerate(layout["atomics"]):
        row["goal"] = {"goal_id": f"goal-{i}", "must_cover": [row["question"]],
                       "required_figure_ids": ["v1"] if i else []}
    client = CapturingClient(layout)
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    outline = model.plan_atomic_outline(material, lambda: True, compact=True)
    inputs = json.loads(client.messages[0][1]["content"])["inputs"]
    assert [v["source_hint"] for v in inputs["available_figure_ids"]] == [
        u["text"] for u in material["units"] if u["kind"] == "visual_evidence"]
    plan, _ = compile_outline(outline, material)
    assert [s["goal"]["required_figure_ids"] for s in plan["sections"]] == [[], ["v1"]]
    assert "v2" in plan["sections"][1]["tasks"][0]["primary_unit_ids"]


def test_atomic_outline_only_has_two_reader_levels_and_keeps_evidence():
    material,payload=sample()
    client=CapturingClient(payload)
    model=GenerationModel(client,plan_version=SECTION_PLAN_VERSION)
    outline=model.plan_atomic_outline(material,lambda:True)
    assert len(client.messages)==1
    wire=json.loads(client.messages[0][1]["content"])
    assert wire["operation"]=="plan"
    assert "block_keys" not in client.messages[0][1]["content"]
    a,b=outline["atomics"]
    assert a["sections"]==[]
    assert b["sections"]==payload["atomics"][1]["sections"]
    assert a["primary_unit_ids"]==["a"]
    assert b["primary_unit_ids"]==["b","c"] and b["shared_unit_ids"]==["a"]
    assert set(outline["omissions"])=={"pn"}


@pytest.mark.parametrize("fault",["bad_start","unknown_index","repeated_section","third_level"])
def test_atomic_outline_rejects_structure_or_evidence_outside_contract(fault):
    material,payload=sample()
    a=payload["atomics"][1]
    if fault=="bad_start": a["start_index"]=0
    if fault=="unknown_index": a["shared_indices"]=[100]
    if fault=="repeated_section": a["sections"][1]["title"]="Setup"
    if fault=="third_level": a["sections"][0]["sections"]=[{"title":"Unexpected","focus":"No"}]
    with pytest.raises(KnowledgeError):
        checked_atomic_outline(payload,material,omissions={"pn":"Layout"})

def test_atomic_outline_repairs_invalid_boundary_once_and_keeps_the_source():
    material,payload=sample()
    bad=copy.deepcopy(payload)
    bad["atomics"][0]["start_index"]=1

    class RespondTwice(CapturingClient):
        def generate(self, messages, before_send):
            self.payload=payload if self.messages else bad
            return super().generate(messages,before_send)

    client=RespondTwice(None)
    model=GenerationModel(client,plan_version=SECTION_PLAN_VERSION)
    outline=model.plan_atomic_outline(material,lambda:True)
    assert len(client.messages)==len(model.last_atomic_layout_calls)==2
    first,second=[json.loads(messages[1]["content"])["inputs"] for messages in client.messages]
    assert second["previous_outline"]==bad
    assert first["source_units"]==second["source_units"]
    assert outline["atomics"][0]["primary_unit_ids"]==["a"]

    failing=GenerationModel(CapturingClient(bad),plan_version=SECTION_PLAN_VERSION)
    with pytest.raises(KnowledgeError):
        failing.plan_atomic_outline(material,lambda:True)
    assert len(failing.last_atomic_layout_calls)==2


def test_carryover_prose_after_float_is_shared_not_reassigned():
    from noodlekb.generation_atomic_outline import checked_compact_outline
    from noodlekb.generation_atomic_parallel import compile_outline
    from noodlekb.generation_contracts import atom_input_hash
    units = [
        {"unit_id": "a", "page": 1, "kind": "text", "text": "First experiment."},
        {"unit_id": "b", "page": 2, "kind": "chart", "text": "Figure for the next experiment."},
        {"unit_id": "c", "page": 2, "kind": "text", "text": "Previous result needs this condition."},
        {"unit_id": "d", "page": 2, "kind": "heading", "text": "Next experiment"},
        {"unit_id": "e", "page": 2, "kind": "text", "text": "Next experiment evidence."},
    ]
    material = {"title": "Experiments", "units": units, "page_count": 2}
    proposal = {"version": "atomic-section-outline-v1", "title": "Experiments", "atomics": [
        {"title": "First", "question": "First?", "start_index": 0},
        {"title": "Next", "question": "Next?", "start_index": 1},
    ]}
    outline = checked_compact_outline(proposal, material, {}, {0, 1, 3})
    first, second = outline["atomics"]
    assert first["shared_unit_ids"] == ["c"]
    assert second["primary_unit_ids"] == ["b", "c", "d", "e"]
    plan, _ = compile_outline(outline, material)
    task = plan["sections"][0]["tasks"][0]
    assert task["shared_unit_ids"] == ["c"]
    assert atom_input_hash("source", "model", plan, task) != atom_input_hash(
        "source", "model", plan, task | {"shared_unit_ids": []})
    # Without a same-page heading, do not automatically borrow from this page.
    units[3] = units[3] | {"kind": "text"}
    out = checked_compact_outline(proposal, material, {}, {0, 1, 3})
    assert out["atomics"][0]["shared_unit_ids"] == []
