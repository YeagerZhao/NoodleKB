from copy import deepcopy
import pytest
from noodlekb.errors import KnowledgeError
from noodlekb.generation_host_candidate import next_candidate_step, adopt_candidate_step
from test_section_planning import material, plan_for


def test_only_current_stage_and_real_evidence(material):
    m=material|{"file_id":"file","revision_id":"revision","view_id":"view","material_hash":"mtl","page_count":2}
    stage=next_candidate_step(m,{})
    assert stage["kind"]=="plan"
    with pytest.raises(KnowledgeError):
        adopt_candidate_step(m,{},"stale",plan_for())
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "GENERATION_INVALID_OUTPUT"):
        adopt_candidate_step(m,{},stage["input_sha256"],plan_for())
    plan = plan_for()
    for index, section in enumerate(plan["sections"]):
        section["goal"] = {"goal_id": f"goal-{index}", "must_cover": [section["question"]],
                           "required_figure_ids": []}
    p=adopt_candidate_step(m,{},stage["input_sha256"],plan)
    stage=next_candidate_step(m,p)
    assert stage["kind"]=="draft"
    task=stage["input"]["task"]
    data={"atom_key":task["atom_key"],"title":task["title"],"blocks":[
        {"block_key":key,"evidence_ids":[task["evidence_ids"][0]],"markdown":"Evidence summary."}
        for key in task["block_keys"]],"gaps":[]}
    bad=deepcopy(data);bad["blocks"][0]["evidence_ids"]=["not-in-source"]
    with pytest.raises(KnowledgeError):
        adopt_candidate_step(m,p,stage["input_sha256"],bad)
    out=adopt_candidate_step(m,p,stage["input_sha256"],data)
    assert task["atom_key"] in out["atoms"]
    assert next_candidate_step(m,out)["input_sha256"]!=stage["input_sha256"]
