"""Conditional Section gap review, with deterministic checkpoint recovery."""
from copy import deepcopy
import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_draft_stage import GAP_REVIEW_VERSION, resolve_draft
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from test_section_model import CapturingClient
from test_section_planning import atom_for, material, plan_for

WRITER_USAGE = {"total_tokens": 16}
REVIEW_USAGE = {"total_tokens": 9}


def _decision(index, resolution, evidence=()):
    return {"gap_index": index, "resolution": resolution, "evidence_ids": list(evidence),
            "reason": "Controlled classification based on the supplied task."}


class Jobs:
    def __init__(self):
        self.progress = {}
        self.stop_after = None

    def get(self, job_id):
        assert job_id == "job"
        return {"progress": deepcopy(self.progress)}

    def change(self, job_id, *, progress):
        assert job_id == "job"
        self.progress.update(deepcopy(progress))
        if "atom_drafts" in progress:
            entry = progress["atom_drafts"]["argument"]
            if "payload" in entry.get("gap_review", {}):
                step = "review"
            elif "payload" in entry.get("validation_repair", {}):
                step = "coverage_repair"
            else:
                step = "raw"
            if self.stop_after == step:
                self.stop_after = None
                raise InterruptedError("controlled loss after persisting a checkpoint")


class Runner:
    gap_review_profile_hash = "controlled-gap-review"

    def __init__(self, task, body, decisions=None):
        self.jobs, self.model = Jobs(), self
        self.task, self.body = task, body
        self.decisions = decisions
        self.calls, self.error = [], None

    def run(self, material):
        return resolve_draft(self, "job", "attempt", material, self.task, "frozen-draft-input")

    def draft(self, atom_plan, material, before_send):
        assert before_send()
        return deepcopy(self.body)

    def review_atom_gaps(self, atom_plan, material, raw_draft, before_send):
        assert before_send() and raw_draft == self.body
        prepared = self.jobs.progress["atom_drafts"]["argument"]["gap_review"]
        assert prepared["version"] == GAP_REVIEW_VERSION
        assert prepared["profile_hash"] == self.gap_review_profile_hash and len(prepared["input_sha256"]) == 64
        if self.error is not None:
            raise KnowledgeError(self.error, "Controlled provider error", 502)
        return {"decisions": deepcopy(self.decisions)}

    def _call(self, job_id, attempt, stage, function, *args):
        self.calls.append(stage)
        result = function(*args, before_send=lambda: True)
        self.jobs.progress["active_call"] = {"usage": WRITER_USAGE if stage.startswith("atom:") else REVIEW_USAGE}
        return result


@pytest.fixture
def draft():
    task = compiled_atoms(plan_for())[1]
    return task, atom_for(task)


def test_no_gap_never_calls_reviewer(material, draft):
    runner = Runner(*draft)
    body, usage = runner.run(material)
    assert (body, usage) == (draft[1], WRITER_USAGE)
    assert runner.calls == ["atom:argument"]
    assert "gap_review" not in runner.jobs.progress["atom_drafts"]["argument"]


def test_optional_and_supported_remove_only_gaps_and_keep_original_usage(material, draft):
    task, body = draft
    body["gaps"] = ["The original poses an open question.", "Definition may already be in unit u3."]
    runner = Runner(task, body, [_decision(2, "supported_by_input", ["u3"]),
                                  _decision(1, "context_or_optional")])
    assert runner.run(material) == (body | {"gaps": []}, WRITER_USAGE)
    assert runner.calls == ["atom:argument", "gap-review:argument"]
    record = runner.jobs.progress["atom_drafts"]["argument"]
    assert record["body"] == body and record["body_sha256"] == canonical_hash(body)
    assert record["gap_review"]["payload"]["decisions"] == runner.decisions


@pytest.mark.parametrize("resolution,evidence,code", [
    ("supported_by_input", [], "GENERATION_INVALID_GAP_REVIEW"),
    ("supported_by_input", ["u1"], "GENERATION_INVALID_GAP_REVIEW"),
    ("context_or_optional", ["outside"], "GENERATION_INVALID_GAP_REVIEW"),
    ("unresolved_required", [], "GENERATION_EVIDENCE_GAP"),
])
def test_gap_decisions_cannot_hide_missing_required_or_out_of_scope_evidence(
    material, draft, resolution, evidence, code
):
    task, body = draft
    body["gaps"] = ["A required premise may be missing."]
    runner = Runner(task, body, [_decision(1, resolution, evidence)])
    for _ in range(2):
        with pytest.raises(KnowledgeError) as failure:
            runner.run(material)
        assert failure.value.code == code
    assert runner.calls == ["atom:argument", "gap-review:argument"]


@pytest.mark.parametrize("indexes", [[1, 1], [1], [1, 3]])
def test_gap_decisions_require_exactly_one_per_gap(material, draft, indexes):
    task, body = draft
    body["gaps"] = ["One", "Two"]
    runner = Runner(task, body, [_decision(index, "context_or_optional") for index in indexes])
    with pytest.raises(KnowledgeError) as failure:
        runner.run(material)
    assert failure.value.code == "GENERATION_INVALID_GAP_REVIEW"


@pytest.mark.parametrize("bad_evidence", [["u1"], ["u2"]])
def test_hard_evidence_violation_never_calls_gap_reviewer(material, draft, bad_evidence):
    task, body = draft
    body["gaps"] = ["Not available"]
    body["blocks"][0]["evidence_ids"] = bad_evidence
    runner = Runner(task, body)
    with pytest.raises(KnowledgeError) as failure:
        runner.run(material)
    assert failure.value.code in {"GENERATION_INVALID_EVIDENCE", "GENERATION_INCOMPLETE_COVERAGE"}
    assert runner.calls == ["atom:argument"]


@pytest.mark.parametrize("point", ["raw", "review"])
def test_resume_reuses_raw_draft_and_received_decisions(material, draft, point):
    task, body = draft
    body["gaps"] = ["The author only poses a discussion question."]
    runner = Runner(task, body, [_decision(1, "context_or_optional")])
    runner.jobs.stop_after = point
    with pytest.raises(InterruptedError):
        runner.run(material)
    assert runner.run(material) == (body | {"gaps": []}, WRITER_USAGE)
    assert runner.calls == ["atom:argument", "gap-review:argument"]
    runner.gap_review_profile_hash = "new-config"
    with pytest.raises(KnowledgeError) as failure:
        runner.run(material)
    assert failure.value.code == "GENERATION_ATOM_DRAFT_CHECKPOINT_MISMATCH"
    assert runner.calls == ["atom:argument", "gap-review:argument"]


@pytest.mark.parametrize("code,known", [("GENERATION_ANSWER_TIMEOUT", False),
                                       ("GENERATION_ANSWER_INVALID_RESPONSE", True)])
def test_gap_review_only_resends_results_that_remain_unknown(material, draft, code, known):
    task, body = draft
    body["gaps"] = ["An optional comparison has no explicit answer."]
    runner = Runner(task, body, [_decision(1, "context_or_optional")])
    runner.error = code
    with pytest.raises(KnowledgeError):
        runner.run(material)
    runner.error = None
    if known:
        with pytest.raises(KnowledgeError) as failure:
            runner.run(material)
        assert failure.value.code == code
        assert runner.calls == ["atom:argument", "gap-review:argument"]
    else:
        assert runner.run(material) == (body | {"gaps": []}, WRITER_USAGE)
        assert runner.calls == ["atom:argument", "gap-review:argument", "gap-review:argument"]


def test_no_reviewer_keeps_original_evidence_gap_error(material, draft, monkeypatch):
    task, body = draft
    body["gaps"] = ["A required premise is missing."]
    runner = Runner(task, body)
    monkeypatch.setattr(runner, "review_atom_gaps", None)
    with pytest.raises(KnowledgeError) as failure:
        runner.run(material)
    assert failure.value.code == "GENERATION_EVIDENCE_GAP" and runner.calls == ["atom:argument"]


def test_model_gap_request_receives_only_allowed_evidence_and_keeps_writer_draft(material, draft):
    task, body = draft
    body["gaps"] = ["Possible contradiction in the projection."]
    material |= {"file_id": "f", "revision_id": "r", "view_id": "v", "title": "Controlled lecture"}
    client = CapturingClient(body)
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    assert model.draft(task, material, lambda: True) == body
    client.payload = {"decisions": [_decision(1, "unresolved_required", ["u2"])]}
    assert model.review_atom_gaps(task, material, body, lambda: True) == client.payload
    system, user = client.messages[-1]
    sent = json.loads(user["content"])
    assert "Never use it to hide" in system["content"]
    assert sent["operation"] == "atom_gap_review"
    assert [entry["gap_index"] for entry in sent["inputs"]["gaps"]] == [1]
    assert sent["inputs"]["draft"] == body
    assert {unit["unit_id"] for unit in sent["inputs"]["units"]} == {"u2", "u3"}
    assert sent["inputs"]["section_tasks"] == task["section_tasks"]
    assert model.gap_review_profile_hash != model.profile_hash


def _seeded_coverage_runner(draft, patched):
    task, body = draft
    body["blocks"][0]["evidence_ids"] = ["u2"]
    runner = Runner(task, body)
    runner.profile_hash = "controlled-draft-repair"
    runner.jobs.progress["atom_drafts"] = {"argument": {
        "input_sha256": "frozen-draft-input", "body": deepcopy(body),
        "body_sha256": canonical_hash(body), "usage": WRITER_USAGE,
    }}

    def repair(atom_plan, material, original, issues, target_block_keys, before_send):
        assert before_send() and original == body and atom_plan == task
        assert target_block_keys == [block["block_key"] for block in original["blocks"]]
        assert len(issues) == 1 and issues[0]["rule_id"] == "PRIMARY_COVERAGE"
        assert issues[0]["evidence_ids"] == ["u3"]
        prepared = runner.jobs.progress["atom_drafts"]["argument"]["validation_repair"]
        assert prepared["round"] == 1 and prepared["missing_ids"] == ["u3"]
        return deepcopy(patched)

    runner.repair_task = repair
    return runner


def test_primary_coverage_repair_keeps_raw_and_reuses_received_result(material, draft):
    task, original = draft
    patched = deepcopy(original)
    patched["blocks"][0]["markdown"] = "The required projection is now stated."
    patched["gaps"] = ["An optional comparison."]
    runner = _seeded_coverage_runner(draft, patched)

    def review(atom_plan, material, raw_draft, before_send):
        assert before_send() and raw_draft == patched
        review = runner.jobs.progress["atom_drafts"]["argument"]["gap_review"]
        assert review["input_sha256"] == canonical_hash({
            "atom_input_sha256": "frozen-draft-input", "body_sha256": canonical_hash(patched),
            "profile_hash": runner.gap_review_profile_hash,
        })
        return {"decisions": [_decision(1, "context_or_optional")]}

    runner.review_atom_gaps = review
    runner.jobs.stop_after = "coverage_repair"
    with pytest.raises(InterruptedError):
        runner.run(material)
    record = runner.jobs.progress["atom_drafts"]["argument"]
    assert record["body"] == original and record["body_sha256"] == canonical_hash(original)
    assert record["validation_repair"]["payload"] == patched
    assert record["validation_repair"]["usage"] == REVIEW_USAGE
    for _ in range(2):
        assert runner.run(material) == (patched | {"gaps": []}, WRITER_USAGE)
    assert runner.calls == ["draft-repair:argument", "gap-review:argument"]


def test_out_of_scope_id_never_triggers_a_primary_coverage_repair(material, draft):
    _, original = draft
    runner = _seeded_coverage_runner(draft, deepcopy(original))
    entry = runner.jobs.progress["atom_drafts"]["argument"]
    entry["body"]["blocks"][0]["evidence_ids"].append("unknown-unit")
    entry["body_sha256"] = canonical_hash(entry["body"])
    with pytest.raises(KnowledgeError) as failure:
        runner.run(material)
    assert failure.value.code == "GENERATION_INVALID_EVIDENCE"
    assert not runner.calls and "validation_repair" not in entry


def test_repair_still_missing_primary_evidence_is_not_purchased_again(material, draft):
    _, original = draft
    patched = deepcopy(original)
    patched["blocks"][0]["evidence_ids"] = ["u2"]
    runner = _seeded_coverage_runner(draft, patched)
    for _ in range(2):
        with pytest.raises(KnowledgeError) as failure:
            runner.run(material)
        assert failure.value.code == "GENERATION_INCOMPLETE_COVERAGE"
    assert runner.calls == ["draft-repair:argument"]
    assert runner.jobs.progress["atom_drafts"]["argument"]["validation_repair"]["payload"] == patched


def test_repair_cannot_clear_a_previously_reported_required_gap(material, draft):
    _, original = draft
    gap = "The required condition is absent."
    original["gaps"] = [gap, gap]
    patched = deepcopy(original)
    patched["blocks"][0]["markdown"] = "A clearer projection with the same missing condition."
    patched["gaps"] = []
    runner = _seeded_coverage_runner(draft, patched)

    def review(atom_plan, material, raw_draft, before_send):
        assert before_send() and raw_draft == patched | {"gaps": [gap]}
        prepared = runner.jobs.progress["atom_drafts"]["argument"]["gap_review"]
        assert prepared["input_sha256"] == canonical_hash({
            "atom_input_sha256": "frozen-draft-input", "body_sha256": canonical_hash(raw_draft),
            "profile_hash": runner.gap_review_profile_hash,
        })
        return {"decisions": [_decision(1, "unresolved_required")]}

    runner.review_atom_gaps = review
    for _ in range(2):
        with pytest.raises(KnowledgeError) as failure:
            runner.run(material)
        assert failure.value.code == "GENERATION_EVIDENCE_GAP"
    assert runner.calls == ["draft-repair:argument", "gap-review:argument"]
    record = runner.jobs.progress["atom_drafts"]["argument"]
    assert record["body"] == original and record["validation_repair"]["payload"] == patched
