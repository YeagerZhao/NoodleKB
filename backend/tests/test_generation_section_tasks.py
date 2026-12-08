"""Local verification of Section grouping, budgets and durable task mapping."""
from copy import deepcopy

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_planning import SECTION_PLAN_VERSION, checked_section_plan, compiled_atoms
from noodlekb.generation_section_tasks import SECTION_TASK_POLICY_VERSION, prepare_section_tasks

LONG_BLOCK = "X" * 64
RESERVED_LONG = LONG_BLOCK[:62] + "-2"


@pytest.fixture
def section_inputs():
    material = {"units": [{"unit_id": key, "kind": "text", "page": 1, "text": "Source " + key}
                          for key in ("u0", "u2", "u3", "u4", "u5", "u8")]
                + [{"unit_id": "header", "kind": "page_number", "page": 1, "text": "1"}]}
    plan = {"version": SECTION_PLAN_VERSION, "title": "One argument with a foundation",
            "sections": [
                {"section_key": "foundation", "title": "Foundations", "question": "What is assumed?",
                 "requires_sections": [], "tasks": [
                     {"atom_key": "setting", "title": "Setting", "primary_unit_ids": ["u8", "u0"],
                      "shared_unit_ids": [], "block_keys": ["setting"]}]},
                {"section_key": "proof", "title": "The complete argument", "question": "Why is it true?",
                 "requires_sections": ["foundation"], "tasks": [
                     {"atom_key": "start", "title": "First part", "primary_unit_ids": ["u3", "u2"],
                      "shared_unit_ids": ["u8", "u4", "u0"], "block_keys": ["claim", "premise", LONG_BLOCK]},
                     {"atom_key": "middle", "title": "Second part", "primary_unit_ids": ["u4"],
                      "shared_unit_ids": ["u0", "u2"], "block_keys": ["claim", LONG_BLOCK]},
                     {"atom_key": "end", "title": "Final part", "primary_unit_ids": ["u5"],
                      "shared_unit_ids": ["u2"], "block_keys": [RESERVED_LONG, "claim-2"]}]},
            ], "omissions": {"header": "Physical page number"}}
    return plan, material


def _count_budget(task, material, *, input_limit=100, output_limit=100):
    primary = len(task["primary_unit_ids"])
    blocks = len(task["block_keys"])
    return {"fits_input": primary <= input_limit, "fits_output": blocks <= output_limit,
            "input_reference_count": primary, "input_limit": input_limit,
            "output_reference_count": blocks, "output_limit": output_limit,
            "sibling_count": len(task["section_tasks"])}


def test_merges_section_preserving_order_exact_coverage_and_mapping(section_inputs):
    plan, material = section_inputs
    original = deepcopy(plan)
    final, record = prepare_section_tasks(plan, material, _count_budget)
    assert plan == original
    assert final == checked_section_plan(final, material)
    assert final["omissions"] == plan["omissions"]
    foundation, proof = final["sections"]
    assert foundation["tasks"][0]["primary_unit_ids"] == ["u0", "u8"]
    assert proof["requires_sections"] == ["foundation"] and proof["question"] == plan["sections"][1]["question"]
    assert len(proof["tasks"]) == 1
    task = proof["tasks"][0]
    assert task["atom_key"] == "start" and task["title"] == proof["title"]
    assert task["primary_unit_ids"] == ["u2", "u3", "u4", "u5"]
    assert task["shared_unit_ids"] == ["u0", "u8"]
    assert task["block_keys"] == [
        "claim", "premise", LONG_BLOCK, "claim-3", LONG_BLOCK[:62] + "-3", RESERVED_LONG, "claim-2"]
    assert all(len(key) <= 64 for key in task["block_keys"])
    section_record = record["sections"][1]
    assert section_record["split_reasons"] == []
    group = section_record["groups"][0]
    assert group["mapping"][1] == {"old_atom_key": "middle", "new_atom_key": "start", "blocks": [
        {"old_block_key": "claim", "new_block_key": "claim-3"},
        {"old_block_key": LONG_BLOCK, "new_block_key": LONG_BLOCK[:62] + "-3"},
    ]}
    assert record["policy_version"] == SECTION_TASK_POLICY_VERSION
    assert record["original_plan_sha256"] == canonical_hash(plan)
    assert record["final_plan_sha256"] == canonical_hash(final)


@pytest.mark.parametrize("dimension,limit", [("input", 3), ("output", 5)])
def test_only_explicit_budget_failure_splits_at_original_task_boundaries(section_inputs, dimension, limit):
    plan, material = section_inputs

    def limited(task, material):
        return _count_budget(task, material, **{dimension + "_limit": limit})

    final, record = prepare_section_tasks(plan, material, limited)
    groups = record["sections"][1]["groups"]
    assert [group["atom_key"] for group in groups] == ["start", "end"]
    assert record["sections"][1]["split_reasons"] == [dimension + "_budget"]
    assert [[entry["old_atom_key"] for entry in group["mapping"]] for group in groups] == [
        ["start", "middle"], ["end"]]
    assert [group["budget"] for group in groups] == [limited(task, material) for task in compiled_atoms(final)[1:]]
    assert all(group["budget"]["sibling_count"] == 2 for group in groups)
    assert final["sections"][1]["tasks"][0]["primary_unit_ids"] == ["u2", "u3", "u4"]
    assert final["sections"][1]["tasks"][1]["primary_unit_ids"] == ["u5"]


def test_single_original_task_over_budget_has_a_named_failure(section_inputs):
    plan, material = section_inputs

    def limited(task, material):
        return _count_budget(task, material, output_limit=2)

    with pytest.raises(KnowledgeError) as failure:
        prepare_section_tasks(plan, material, limited)
    assert failure.value.code == "GENERATION_SECTION_TASK_BUDGET_EXCEEDED"
    assert "proof" in failure.value.message and "start" in failure.value.message and "输出" in failure.value.message


def test_one_task_section_is_also_checked_and_requires_explicit_boolean_budget(section_inputs):
    plan, material = section_inputs

    def limited(task, material):
        assert task["section_key"] == "foundation"
        return _count_budget(task, material, input_limit=1)

    with pytest.raises(KnowledgeError) as failure:
        prepare_section_tasks(plan, material, limited)
    assert failure.value.code == "GENERATION_SECTION_TASK_BUDGET_EXCEEDED"
    assert "setting" in failure.value.message and "输入" in failure.value.message
    with pytest.raises(KnowledgeError) as failure:
        prepare_section_tasks(plan, material, lambda *_: {"fits_input": 1, "fits_output": True})
    assert failure.value.code == "GENERATION_INVALID_SECTION_BUDGET"


@pytest.mark.parametrize("section_count", [1, 4, 7])
def test_arbitrary_sections_fuse_independently_without_new_ids(section_count):
    material = {"units": [{"unit_id": f"p{i}-{j}", "kind": "text"}
                         for i in range(section_count) for j in range(2)]}
    plan = {"version": SECTION_PLAN_VERSION, "title": "Controlled Sections", "omissions": {}, "sections": [
        {"section_key": f"s{i}", "title": f"Topic {i}", "question": f"How does topic {i} work?",
         "requires_sections": [f"s{i - 1}"] if i else [],
         "tasks": [{"atom_key": f"task{i}-{j}", "title": f"Part {j}", "primary_unit_ids": [f"p{i}-{j}"],
                    "shared_unit_ids": [], "block_keys": [f"part{j}"]} for j in range(2)]}
        for i in range(section_count)]}
    final, record = prepare_section_tasks(plan, material, _count_budget)
    assert len(final["sections"]) == len(record["sections"]) == section_count
    assert [task["atom_key"] for task in compiled_atoms(final)] == [f"task{i}-0" for i in range(section_count)]
    assert all(len(task["block_keys"]) == 2 for task in compiled_atoms(final))


def _jsonb_order(value):
    if isinstance(value, dict):
        return {key: _jsonb_order(value[key]) for key in sorted(value, reverse=True)}
    if isinstance(value, list):
        return [_jsonb_order(item) for item in value]
    return value


def test_jsonb_field_order_changes_no_adopted_fingerprint(section_inputs):
    plan, material = section_inputs

    def limited(task, material):
        return _count_budget(task, material, output_limit=5)

    first = prepare_section_tasks(plan, material, limited)
    reordered = prepare_section_tasks(_jsonb_order(plan), _jsonb_order(material), limited)
    assert first == reordered and canonical_hash(list(first)) == canonical_hash(list(reordered))
