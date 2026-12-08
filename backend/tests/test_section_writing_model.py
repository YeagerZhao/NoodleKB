"""Section scheduling exercises the actual adapter request budget without providers."""
from copy import deepcopy

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from test_section_model import CapturingClient
from test_section_planning import material, plan_for


def split_plan():
    plan = plan_for()
    plan["sections"][0]["tasks"] = [
        {"atom_key": "definition", "title": "Definition", "primary_unit_ids": ["u1"],
         "shared_unit_ids": [], "block_keys": ["define"]},
        {"atom_key": "condition", "title": "Condition", "primary_unit_ids": ["u2"],
         "shared_unit_ids": ["u1"], "block_keys": ["condition"]}]
    return plan


def source(material):
    return material | {"file_id": "f", "revision_id": "r", "view_id": "v", "title": "Controlled source"}


def test_default_adapter_coalesces_section_with_auditable_budget_before_any_send(material):
    client = CapturingClient({})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    original = split_plan()
    expected = deepcopy(original)
    plan, record = model.prepare_plan(original, source(material))
    assert original == expected and not client.messages
    assert len(compiled_atoms(plan)) == 2
    task = compiled_atoms(plan)[0]
    assert task["primary_unit_ids"] == ["u1", "u2"] and task["shared_unit_ids"] == []
    assert task["block_keys"] == ["define", "condition"]
    assert record["original_plan_sha256"] == canonical_hash(original)
    assert all(group["budget"]["fits_input"] and group["budget"]["fits_output"]
               for section in record["sections"] for group in section["groups"])
    baseline = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, writing_granularity="task")
    assert baseline.prepare_plan(original, source(material)) == (original, None)
    assert baseline.profile_hash != model.profile_hash


def test_only_recorded_input_budget_splits_at_existing_boundaries(material):
    material = source(deepcopy(material))
    material["units"][0]["text"] = "A" * 3000
    material["units"][1]["text"] = "B" * 3000
    client = CapturingClient({})
    client.config = deepcopy(client.config)
    client.config.max_output_tokens = 14000
    model = GenerationModel(client, counter=len, plan_version=SECTION_PLAN_VERSION)
    original = split_plan()
    original["sections"][0]["tasks"][1]["shared_unit_ids"] = []
    whole, _ = model.prepare_plan(original, material)
    merged = model.assess_draft_budget(compiled_atoms(whole)[0], material)["input_reference_tokens"]
    singles = max(model.assess_draft_budget(task, material)["input_reference_tokens"]
                  for task in compiled_atoms(original)[:2])
    assert merged > singles
    client.config.input_token_limit = (merged + singles) // 2 + client.config.max_output_tokens
    plan, record = model.prepare_plan(original, material)
    assert len(plan["sections"][0]["tasks"]) == 2
    assert record["sections"][0]["split_reasons"] == ["input_budget"]
    assert record["sections"][0]["whole_section_budget"]["fits_input"] is False
    assert all(group["budget"]["fits_input"] for group in record["sections"][0]["groups"])
    assert not client.messages


def test_output_budget_failure_is_explicit_without_trimming_or_model_call(material):
    client = CapturingClient({})
    client.config = deepcopy(client.config)
    client.config.max_output_tokens = 10
    model = GenerationModel(client, counter=len, plan_version=SECTION_PLAN_VERSION)
    original = plan_for()
    with pytest.raises(KnowledgeError) as failure:
        model.prepare_plan(original, source(material))
    assert failure.value.code == "GENERATION_SECTION_TASK_BUDGET_EXCEEDED"
    assert original == plan_for() and not client.messages


def test_shared_source_length_does_not_force_output_budget_splitting(material):
    material = source(deepcopy(material))
    material["units"][1]["text"] = "A" * 20000
    client = CapturingClient({})
    client.config = deepcopy(client.config)
    client.config.max_output_tokens = 1000
    model = GenerationModel(client, counter=len, plan_version=SECTION_PLAN_VERSION)
    task = compiled_atoms(plan_for())[1]
    budget = model.assess_draft_budget(task, material)
    assert budget["source_reference_tokens"] > client.config.max_output_tokens
    assert budget["output_reference_tokens"] < client.config.max_output_tokens
    assert budget["fits_output"] is True
