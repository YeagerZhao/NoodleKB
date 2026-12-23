"""A missing draft cannot invalidate independent review comments on written sections."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
from noodlekb.generation_planning import compiled_atoms
from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, finalize_quality, validate_best_effort_receipts
from noodlekb.generation_workflow_v4 import checked_first_review
from test_generation_workflow_v4 import case, draft


def review_with_missing_section():
    plan, material = case()
    missing, present = compiled_atoms(plan)
    body = draft(present)
    atom = body | {"result_id": "initial", "result_sha256": canonical_hash(body)}
    issue = {"atom_key": present["atom_key"], "location": body["blocks"][0]["block_key"],
             "severity": "warning", "rule_id": "needs_source", "evidence_ids": [],
             "evidence": "Exact conditions unclear.", "suggestion": "Verify the original conditions."}
    invalid = issue | {"atom_key": missing["atom_key"], "severity": "blocker",
                       "rule_id": "missing_learning_goal", "suggestion": "Write the missing section."}
    report = {"checked_atom_keys": [present["atom_key"]], "passed": True, "issues": [invalid, issue]}
    failure = {"atom_keys": [missing["atom_key"]], "section_key": missing["section_key"],
               "pages": [1], "error_code": "GENERATION_ANSWER_INVALID_RESPONSE"}
    return plan, material, atom, report, failure


def test_partial_review_repairs_only_existing_target_and_preserves_unlocated_receipt_on_resume():
    plan, material, atom, report, failure = review_with_missing_section()
    dropped, usable = report["issues"]
    job = {"job_id": "job", "input": {"quality_version": BEST_EFFORT_QUALITY_VERSION,
            "model_profile_hash": "fixed", "delivery_policy": CLOSEOUT_DELIVERY_POLICY},
           "progress": {"section_failures": [failure]}}
    calls = []

    def change(job_id, *, progress):
        job["progress"].update(deepcopy(progress))

    def respond(job_id, attempt, stage, function, *args):
        calls.append(stage)
        if stage == "review":
            return report
        target, = args[0]["targets"]
        assert target["issues"] == [usable]
        assert target["atom_key"] == atom["atom_key"]
        # Even when repair returns no change, the remaining review must be preserved.
        return {"patches": []}

    generator = SimpleNamespace(jobs=SimpleNamespace(get=lambda key: deepcopy(job), change=change),
                                _call=respond, model=SimpleNamespace(review_candidate=None, repair_blocks=None))
    for attempt in ("initial", "resume"):
        final, review, _ = finalize_quality(generator, job, attempt, material, plan, [atom])
        assert final == [atom]
        assert review["status"] == "received"
        assert review["report"] == report | {"issues": [usable], "passed": False}
        assert review["unlocated_issues"] == [dropped]
        validate_best_effort_receipts(material, "fixed", plan, [atom], final, job["progress"], failures=[failure])
    assert calls == ["review", "repair:blocks"]
    assert job["progress"]["v4_repair"]["ledger"][0]["reason"] == "missing"
    assert len(report["issues"]) == 2
    with pytest.raises(KnowledgeError):  # Frozen reports and external review contracts stay strict.
        checked_first_review(report, [atom])


@pytest.mark.parametrize("invalid", ["no_target", "outside_evidence", "missing_coverage", "malformed"])
def test_tolerance_never_promotes_an_unusable_report(invalid):
    _, _, atom, report, _ = review_with_missing_section()
    if invalid == "no_target":
        report["issues"].pop()
    elif invalid == "outside_evidence":
        report["issues"][0]["evidence_ids"] = ["outside"]
    elif invalid == "missing_coverage":
        report["checked_atom_keys"] = ["nonexistent"]
    else:
        del report["issues"][0]["location"]
    with pytest.raises(KnowledgeError):
        checked_first_review(report, [atom], unlocated_issues=[])
