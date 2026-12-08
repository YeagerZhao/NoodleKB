"""Exact planner/draft messages and profile versions; no HTTP transport."""
import json
from types import SimpleNamespace

import pytest

from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_quality import QUALITY_VERSION
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from test_section_planning import material, plan_for


@pytest.fixture
def plan():
    return plan_for()


class CapturingClient:
    config = SimpleNamespace(profile_hash="test-provider", input_token_limit=100000, max_output_tokens=6000)
    def __init__(self, payload):
        self.payload, self.messages = payload, []
    def generate(self, messages, before_send):
        assert before_send() is True
        self.messages.append(messages)
        return SimpleNamespace(payload=self.payload, usage="unknown", elapsed_seconds=0, model="test")


def test_legacy_profile_is_unchanged_and_v2_explicitly_changes_fingerprint():
    client = CapturingClient({})
    legacy = GenerationModel(client)
    expected = {"model": "test-provider", "template": "lecture-reading-v5", "checklist": "lecture-review-v1",
                "contract": "lecture-atoms-v1", "strategy": "single-atom"}
    assert legacy.profile_hash == canonical_hash(expected)
    v2 = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, quality_policy=QUALITY_VERSION)
    assert v2.profile_hash != legacy.profile_hash
    assert v2.quality_version == "candidate-review-v1" and legacy.quality_version is None



def test_v2_planner_receives_full_material_and_section_schema(material, plan):
    client = CapturingClient(plan)
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    assert model.plan(material, lambda: True) == plan
    sent = json.loads(client.messages[0][1]["content"])
    assert sent["inputs"]["material"] == material
    assert "sections" in sent["output_schema"]["properties"] and "atoms" not in sent["output_schema"]["properties"]
    assert sent["inputs"]["omission_eligible_unit_ids"] == ["h1"]
    assert "footnotes" in sent["inputs"]["instructions"]
    assert "reading" in sent["inputs"] and "Do not target a count" in sent["inputs"]["instructions"]


def test_v2_draft_passes_shared_context_without_requiring_its_repetition(material, plan):
    material = material | {"file_id": "f", "revision_id": "r", "view_id": "v", "title": "Controlled lecture"}
    atom_plan = compiled_atoms(plan)[-1]
    client = CapturingClient({"atom_key": atom_plan["atom_key"], "title": atom_plan["title"], "blocks": [
        {"block_key": key, "markdown": "Only the primary evidence is stated.",
         "evidence_ids": atom_plan["primary_unit_ids"]} for key in atom_plan["block_keys"]], "gaps": []})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    result = model.draft(atom_plan, material, lambda: True)
    sent = json.loads(client.messages[0][1]["content"])["inputs"]
    assert {u["unit_id"] for u in sent["units"]} == set(atom_plan["evidence_ids"])
    assert "Shared units may clarify prerequisites" in sent["instructions"]
    assert "question" not in sent["task"]
    assert sent["section_context"]["question"] == atom_plan["question"]
    assert sent["section_context"]["tasks"] == atom_plan["section_tasks"]
    assert "not this task alone" in sent["instructions"]
    assert [b["block_key"] for b in result["blocks"]] == atom_plan["block_keys"]


@pytest.mark.parametrize("adapter", ["lecture-atoms-v1", SECTION_PLAN_VERSION])
def test_planner_rejects_response_from_other_contract(adapter, material, plan):
    from noodlekb.errors import KnowledgeError
    legacy = {"title": "Legacy", "atoms": [{"atom_key": "all", "title": "All",
              "evidence_ids": [u["unit_id"] for u in material["units"]]}],
              "assignments": {u["unit_id"]: "all" for u in material["units"]}, "omissions": {}}
    payload = legacy if adapter == SECTION_PLAN_VERSION else plan
    model = GenerationModel(CapturingClient(payload), plan_version=adapter)
    with pytest.raises(KnowledgeError) as error:
        model.plan(material, lambda: True)
    assert error.value.code == "GENERATION_INVALID_OUTPUT"


def test_v2_review_reads_actual_candidate_and_preserves_blockers(material, plan):
    material = material | {"visual_evidence": {"u3": {"description": "A source-bound model interpretation."}}}
    tasks = compiled_atoms(plan)
    bodies = [{"atom_key": task["atom_key"], "blocks": [
        {"block_key": task["block_keys"][0], "evidence_ids": task["primary_unit_ids"]}]} for task in tasks]
    report = {"passed": False, "checked_atom_keys": [task["atom_key"] for task in tasks], "issues": [
        {"rule_id": "condition", "severity": "blocker", "atom_key": "argument", "location": "proof-body",
         "evidence_ids": ["u2"], "evidence": "Condition x > 0", "suggestion": "Keep the premise nearby."}]}
    client = CapturingClient(report)
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, quality_policy=QUALITY_VERSION)
    markdown = "## Why does it hold?\n\n<!-- noodlekb-block:proof/argument/proof-body -->\nProof text."
    assert model.review_candidate(material, plan, bodies, markdown, lambda: True) == report
    sent = json.loads(client.messages[0][1]["content"])
    assert sent["operation"] == "review_candidate"
    assert sent["inputs"]["markdown"] == markdown and sent["inputs"]["plan"] == plan
    assert sent["inputs"]["material"]["visual_evidence"] == material["visual_evidence"]
    assert "never as original OCR" in sent["inputs"]["checklist"]
    assert "the exact block_key" in sent["inputs"]["checklist"]
    assert sent["output_schema"]["properties"]["passed"]["type"] == "boolean"


def test_v2_repair_prompt_keeps_frozen_identity_and_limits_evidence(material, plan):
    task = compiled_atoms(plan)[1]
    original = {"atom_key": task["atom_key"], "title": task["title"], "blocks": [
        {"block_key": "proof-body", "markdown": "P", "evidence_ids": ["u3"]}], "gaps": []}
    issue = {"rule_id": "premise", "severity": "blocker", "atom_key": "argument",
             "location": "proof-body", "evidence_ids": ["u2"], "evidence": "x > 0", "suggestion": "Add condition."}
    client = CapturingClient(original)
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    assert model.repair_task(task, material, original, [issue], ["proof-body"], lambda: True) == original
    sent = json.loads(client.messages[0][1]["content"])
    assert sent["operation"] == "repair_task"
    assert sent["inputs"]["target_block_keys"] == ["proof-body"]
    assert sent["inputs"]["original"] == original and sent["inputs"]["issues"] == [issue]
    assert {unit["unit_id"] for unit in sent["inputs"]["units"]} == {"u2", "u3"}
    assert "Copy all other blocks byte-for-byte" in sent["inputs"]["instructions"]
    assert "gaps" in sent["output_schema"]["properties"]


@pytest.mark.parametrize("gap_size", [30, 20000])
def test_advisory_review_budgets_writer_gaps_even_when_reading_copy_is_short(material, plan, gap_size):
    from copy import deepcopy
    from noodlekb.errors import KnowledgeError
    tasks = compiled_atoms(plan)
    bodies = [{"atom_key": task["atom_key"], "blocks": [
        {"block_key": task["block_keys"][0], "evidence_ids": task["primary_unit_ids"]}],
        "gaps": ["Original extraction uncertainty " + "X" * gap_size] if index == 0 else []}
        for index, task in enumerate(tasks)]
    report = {"passed": True, "checked_atom_keys": [task["atom_key"] for task in tasks], "issues": []}
    client = CapturingClient(report)
    client.config = deepcopy(client.config)
    client.config.input_token_limit = 14000
    client.config.max_output_tokens = 1000
    model = GenerationModel(client, counter=len, plan_version=SECTION_PLAN_VERSION)
    if gap_size == 20000:
        with pytest.raises(KnowledgeError) as failure:
            model.review_candidate(material, plan, bodies, "A short reading copy with bounded footnotes.", lambda: True)
        assert failure.value.code == "GENERATION_INPUT_TOO_LONG"
        assert not client.messages
    else:
        reading_copy = "A short reading copy with bounded footnotes."
        assert model.review_candidate(material, plan, bodies, reading_copy, lambda: True) == report
        sent = json.loads(client.messages[0][1]["content"])["inputs"]
        assert sent["markdown"] == reading_copy and sent["plan"] == plan
        assert [(entry["atom_key"], entry["reported_gaps"]) for entry in sent["blocks"]] == [
            (body["atom_key"], body["gaps"]) for body in bodies]


def test_section_default_is_chinese_but_legacy_profile_stays_compatible():
    client = CapturingClient({})
    assert GenerationModel(client).output_language == "source"
    current = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    assert current.output_language == "zh-CN"
    assert current._section_profile()["output_language"] == "zh-CN"
    assert current.profile_hash != GenerationModel(client, plan_version=SECTION_PLAN_VERSION, output_language="source").profile_hash
