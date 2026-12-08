import copy
import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import checked_plan
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from noodlekb.generation_source_layout import LEARNING_LAYOUT_VERSION, expand_learning_layout
from test_section_model import CapturingClient


def fixture():
    mat={"title":"Evidence fixture","units":[
        {"unit_id":"p1","page":1,"text":"1","kind":"page_number"},
        {"unit_id":"a","page":1,"text":"Mechanism","kind":"text"},
        {"unit_id":"b","page":2,"text":"Useful limits","kind":"text"}]}
    data={"version":LEARNING_LAYOUT_VERSION,"title":"Notes","sections":[
        {"section_key":"mechanism","title":"Mechanism","question":"What happens?","start_index":0,
         "block_keys":["workings"],"split_reason":"Separate the mechanism from limitations.",
         "scope":"The mechanism, not its limits."},
        {"section_key":"limits","title":"Limits","question":"When does it fail?","start_index":1,
         "block_keys":["limits"],"shared_indices":[0],"requires_sections":["mechanism"],
         "split_reason":"Limits answer a distinct question.","scope":"The conditions and exceptions."}]}
    return mat,data


def test_learning_mode_preserves_coverage_and_separates_editorial_metadata():
    mat,payload=fixture()
    client=CapturingClient(payload)
    options=dict(plan_version=SECTION_PLAN_VERSION,ownership_map=True,section_layout=True,source_layout=True)
    baseline=GenerationModel(CapturingClient({}),**options)
    hybrid=GenerationModel(client,learning_layout=True,**options)
    final=checked_plan(hybrid.plan(mat,lambda:True),mat)
    assert len(client.messages)==1
    sent=json.loads(client.messages[0][1]["content"])
    assert sent["operation"]=="plan"
    assert final["sections"][1]["tasks"][0]["primary_unit_ids"]==["b"]
    assert final["sections"][1]["tasks"][0]["shared_unit_ids"]==["a"]
    assert set(final["omissions"])=={"p1"}
    assert "split_reason" not in final["sections"][0]
    assert hybrid.last_learning_outline["sections"][0]["scope"] == payload["sections"][0]["scope"]
    assert baseline.profile_hash != hybrid.profile_hash


def test_learning_mode_rejects_invalid_scope_and_boundaries():
    mat,payload=fixture()
    omissions={"p1":"page number"}
    for field,value in [("scope",""),("start_index",3),("shared_indices",[2]),("shared_indices",[-1])]:
        bad=copy.deepcopy(payload);bad["sections"][1][field]=value
        with pytest.raises(KnowledgeError):
            expand_learning_layout(bad,mat,omissions=omissions)
    with pytest.raises(KnowledgeError):
        GenerationModel(CapturingClient({}), learning_layout=True)
