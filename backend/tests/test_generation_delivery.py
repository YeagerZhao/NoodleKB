"""Partial delivery uses known Section gaps and real immutable findings only."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generated_publication import _validate_delivery
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_delivery import section_failure
from noodlekb.generation_quality import QUALITY_VERSION, finalize_quality, review_input_hash
from noodlekb.generation_render import render_note
from noodlekb.source_refs import parse_source_ref
from test_section_render import plan_and_atoms, source


@pytest.fixture
def partial(source):
    plan, atoms = plan_and_atoms()
    material = deepcopy(source)
    material["page_count"] = 3
    next(unit for unit in material["units"] if unit["unit_id"] == "u3")["page"] = 3
    material.pop("material_hash")
    material["material_hash"] = canonical_hash(material)
    domain, argument = plan["sections"][0]["tasks"]
    last = argument | {"atom_key": "conclusion", "title": "结论", "primary_unit_ids": ["u3"],
                       "block_keys": ["conclusion"]}
    plan["sections"] = [
        plan["sections"][0] | {"section_key": "setting", "tasks": [domain]},
        {"section_key": "proof", "title": "推导", "question": "怎样推导？", "requires_sections": ["setting"],
         "tasks": [argument | {"primary_unit_ids": ["u2"], "block_keys": ["derivative"]}]},
        {"section_key": "application", "title": "总结", "question": "推论怎样使用？", "requires_sections": ["proof"],
         "tasks": [last]},
    ]
    complete = [atoms[0], atoms[1] | {"blocks": atoms[1]["blocks"][:1]},
                atoms[1] | {"atom_key": "conclusion", "title": "结论", "blocks": atoms[1]["blocks"][1:]}]
    complete = [body | {"result_id": "result-" + body["atom_key"], "result_sha256": canonical_hash(body)}
                for body in complete]
    failure = section_failure(plan, material, "proof", ["argument"], "GENERATION_EVIDENCE_GAP")
    return plan, material, complete, [failure]


def test_partial_placeholder_cites_its_fixed_page_and_later_section_is_adopted(partial):
    plan, material, atoms, failures = partial
    rendered = render_note(plan, [atoms[0], atoms[2]], material, failures=failures)
    markdown, manifest = rendered["markdown"], rendered["manifest"]
    assert "部分覆盖" in markdown and "待补" in markdown and "在该定义域上导数为正。" in markdown
    assert markdown.index("待补原文 PDF 第 2 页") < markdown.index("## 总结")
    assert "导数为 $1/x$。" not in markdown and "noodlekb-block:proof/argument/" not in markdown
    assert manifest["delivery"] == {"status": "partial", "placeholders": failures}
    assert [item["atom_key"] for item in manifest["atoms"]] == ["domain", "conclusion"]
    assert [item["atom_keys"] for item in manifest["sections"]] == [["domain"], [], ["conclusion"]]
    assert [parse_source_ref(ref)["page"] for ref in rendered["refs"]] == [1, 2, 3]
    assert all(parse_source_ref(ref)["view_id"] == material["view_id"] for ref in rendered["refs"])
    complete = render_note(plan, atoms, material)
    assert complete == render_note(plan, atoms, material, failures=[])
    assert "delivery" not in complete["manifest"] and "部分覆盖" not in complete["markdown"]


@pytest.mark.parametrize("change", ["wrong_page", "overlap", "permission", "zero_success"])
def test_partial_fails_closed_for_wrong_placeholders_or_source_permissions(partial, change):
    plan, material, atoms, failures = partial
    success = [atoms[0], atoms[2]]
    if change == "wrong_page":
        failures[0]["pages"] = [3]
    elif change == "overlap":
        success.append(atoms[1])
    elif change == "permission":
        failures[0]["error_code"] = "GENERATION_CLOUD_NOT_ALLOWED"
    else:
        success.clear()
    with pytest.raises(KnowledgeError) as error:
        render_note(plan, success, material, failures=failures)
    assert error.value.code == "GENERATION_INVALID_SECTION_FAILURE"


def test_publication_compares_exact_placeholder_manifest_with_server_record(partial):
    plan, material, atoms, failures = partial
    manifest = render_note(plan, [atoms[0], atoms[2]], material, failures=failures)["manifest"]
    job = SimpleNamespace(progress={"section_failures": failures}, input={"quality_version": QUALITY_VERSION})
    assert _validate_delivery(job, manifest, material, plan) == failures
    tampered = deepcopy(manifest)
    tampered["delivery"]["placeholders"][0]["pages"] = [3]
    for candidate in (tampered, manifest | {"delivery": None}):
        with pytest.raises(KnowledgeError) as error:
            _validate_delivery(job, candidate, material, plan)
        assert error.value.code == "GENERATION_PUBLICATION_INVALID"


def test_partial_quality_passes_real_content_and_exact_delivery_to_review(partial):
    plan, material, all_atoms, failures = partial
    atoms = [all_atoms[0], all_atoms[2]]
    job = {"job_id": "partial", "input": {"model_profile_hash": "controlled", "quality_version": QUALITY_VERSION},
           "progress": {"section_failures": failures}}
    report = {"passed": True, "checked_atom_keys": ["domain", "conclusion"], "issues": []}
    calls = []

    def change(_job_id, *, progress):
        job["progress"].update(progress)
        return job

    def call(_job_id, _attempt, stage, _review, reviewed, frozen_plan, bodies, markdown):
        assert reviewed["material_hash"] == material["material_hash"] and frozen_plan == plan
        assert reviewed["delivery"] == {"status": "partial", "placeholders": failures}
        assert [body["atom_key"] for body in bodies] == ["domain", "conclusion"]
        assert "待补原文 PDF 第 2 页" in markdown
        calls.append(stage)
        return report

    runner = SimpleNamespace(jobs=SimpleNamespace(get=lambda _: job, change=change),
                             model=SimpleNamespace(review_candidate=object()), _call=call)
    adopted, checked, rendered = finalize_quality(runner, job, "attempt", material, plan, atoms)
    assert adopted == atoms and checked == report and calls == ["review"]
    fingerprint = review_input_hash(material["material_hash"], plan, atoms, rendered["markdown"],
                                    QUALITY_VERSION, delivery=rendered["manifest"]["delivery"])
    assert job["progress"]["review_input_sha256"] == fingerprint
    assert finalize_quality(runner, job, "attempt", material, plan, atoms)[1] == report
    assert calls == ["review"]


def test_partial_semantic_repair_only_adopts_a_successful_section(partial):
    from test_generation_quality import Runner

    plan, material, all_atoms, failures = partial
    atoms = [all_atoms[0], all_atoms[2]]
    issue = {"rule_id": "PREMISE", "severity": "blocker", "atom_key": "conclusion", "location": "conclusion",
             "evidence_ids": ["u3"], "evidence": "Give the premise with the conclusion.",
             "suggestion": "Clarify the domain condition in the saved argument."}
    first = {"passed": False, "checked_atom_keys": ["domain", "conclusion"], "issues": [issue]}
    final = first | {"passed": True, "issues": []}

    class PartialRunner(Runner):
        def review_candidate(self, material, plan, bodies, markdown, before_send):
            assert before_send() and material["delivery"]["placeholders"] == failures
            assert [body["atom_key"] for body in bodies] == ["domain", "conclusion"]
            return final if "特定定义域" in markdown else first

        def repair_task(self, atom_plan, material, original, issues, target_block_keys, before_send):
            assert before_send() and atom_plan["atom_key"] == "conclusion"
            assert issues == [issue] and target_block_keys == ["conclusion"]
            repaired = deepcopy(original)
            repaired["blocks"][0]["markdown"] = "在特定定义域 $x>0$ 上导数为正。"
            return repaired

    runner = PartialRunner([])
    runner.jobs.job["progress"]["section_failures"] = failures
    adopted, report, rendered = runner.run((material, plan, atoms))
    assert adopted[0] == atoms[0] and adopted[1]["result_id"] != atoms[1]["result_id"]
    assert report == final and rendered["manifest"]["delivery"]["placeholders"] == failures
    assert runner.calls == ["review", "repair:conclusion", "review:repaired"]
    assert runner.run((material, plan, atoms)) == (adopted, report, rendered)
    assert runner.calls == ["review", "repair:conclusion", "review:repaired"]


@pytest.mark.parametrize("outcome", ["adopted", "provider_failed", "invalid_body"])
def test_best_effort_calls_review_once_and_returns_usable_content(partial, outcome):
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, validate_best_effort_receipts
    from test_generation_quality import Runner

    plan, material, all_atoms, failures = partial
    atoms = [all_atoms[0], all_atoms[2]]
    issue = {"rule_id": "PREMISE", "severity": "blocker", "atom_key": "conclusion", "location": "conclusion",
             "evidence_ids": ["u3"], "evidence": "The premise should be explicit.", "suggestion": "State the domain."}
    report = {"passed": False, "checked_atom_keys": ["domain", "conclusion"], "issues": [issue]}

    class AdvisoryRunner(Runner):
        def review_candidate(self, material, plan, bodies, markdown, before_send):
            assert before_send() and material["delivery"]["placeholders"] == failures
            assert "改进版" not in markdown
            return report

        def repair_task(self, atom_plan, material, original, issues, target_block_keys, before_send):
            assert before_send() and atom_plan["atom_key"] == "conclusion"
            assert issues == [issue] and target_block_keys == ["conclusion"]
            if outcome == "provider_failed":
                raise KnowledgeError("GENERATION_ANSWER_TIMEOUT", "Controlled provider timeout", 502)
            repaired = deepcopy(original)
            repaired["blocks"][0]["markdown"] = "改进版：在 $x>0$ 时成立。"
            if outcome == "invalid_body":
                repaired["blocks"][0]["evidence_ids"] = ["outside-source"]
            return repaired

    runner = AdvisoryRunner([], quality=BEST_EFFORT_QUALITY_VERSION)
    runner.jobs.job["progress"]["section_failures"] = failures
    adopted, review, rendered = runner.run((material, plan, atoms))
    assert review["report"] == report and review["status"] == "received"
    assert ("改进版" in rendered["markdown"]) == (outcome == "adopted")
    progress = runner.jobs.job["progress"]
    assert progress["advisory_repair"]["status"] == ("adopted" if outcome == "adopted" else "failed")
    if outcome != "adopted":
        assert adopted == atoms and not runner.jobs.results
    validate_best_effort_receipts(material, runner.jobs.job["input"]["model_profile_hash"], plan,
                                  atoms, adopted, progress, failures=failures)
    assert runner.run((material, plan, atoms)) == (adopted, review, rendered)
    assert runner.calls == ["review", "repair:conclusion"]


def test_best_effort_review_failure_is_bound_to_unmodified_candidate(partial):
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, validate_best_effort_receipts
    from test_generation_quality import Runner

    plan, material, all_atoms, failures = partial
    atoms = [all_atoms[0], all_atoms[2]]

    class FailingReviewRunner(Runner):
        def review_candidate(self, material, plan, bodies, markdown, before_send):
            assert before_send()
            raise KnowledgeError("GENERATION_ANSWER_INVALID_RESPONSE", "Controlled bad response", 502)

    runner = FailingReviewRunner([], quality=BEST_EFFORT_QUALITY_VERSION)
    runner.jobs.job["progress"]["section_failures"] = failures
    adopted, review, rendered = runner.run((material, plan, atoms))
    assert adopted == atoms and review["status"] == "failed"
    assert rendered["markdown"] == render_note(plan, atoms, material, failures=failures)["markdown"]
    assert runner.run((material, plan, atoms)) == (adopted, review, rendered) and runner.calls == ["review"]
    tampered = deepcopy(runner.jobs.job["progress"])
    tampered["advisory_review"]["input_sha256"] = "wrong"
    with pytest.raises(KnowledgeError):
        validate_best_effort_receipts(material, runner.jobs.job["input"]["model_profile_hash"], plan,
                                      atoms, adopted, tampered, failures=failures)


def test_all_sections_can_preserve_fixed_source_excerpts_without_fake_atoms(partial):
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, validate_best_effort_receipts
    from test_generation_quality import Runner

    plan, material, _, failures = partial
    failures.extend([
        section_failure(plan, material, "setting", ["domain"], "GENERATION_EVIDENCE_GAP"),
        section_failure(plan, material, "application", ["conclusion"], "GENERATION_EVIDENCE_GAP"),
    ])
    runner = Runner([], quality=BEST_EFFORT_QUALITY_VERSION)
    runner.jobs.job["progress"]["section_failures"] = failures
    adopted, review, rendered = runner.run((material, plan, []))
    assert adopted == rendered["manifest"]["atoms"] == runner.calls == []
    assert review["error_code"] == "GENERATION_REVIEW_NO_DRAFT"
    assert "PDF 第 2 页原文摘录\n\n    d log(x) / dx = 1/x." in rendered["markdown"]
    assert [parse_source_ref(ref)["page"] for ref in rendered["refs"]] == [1, 2, 3]
    progress = runner.jobs.job["progress"]
    validate_best_effort_receipts(material, runner.jobs.job["input"]["model_profile_hash"], plan,
                                  [], [], progress, failures=failures)
    job = SimpleNamespace(progress=progress, input={"quality_version": BEST_EFFORT_QUALITY_VERSION})
    assert _validate_delivery(job, rendered["manifest"], material, plan) == rendered["manifest"]["delivery"]["placeholders"]


def test_advisory_initial_draft_keeps_real_body_with_missing_evidence(source):
    from noodlekb.generation_delivery import checked_delivery_atom
    from noodlekb.generation_planning import compiled_atoms

    plan, atoms = plan_and_atoms()
    task = compiled_atoms(plan)[1]
    raw = atoms[1]
    raw["blocks"][1]["evidence_ids"] = ["u1"]
    raw["gaps"] = ["原文没有说明这个结论的用途。"]
    frozen = deepcopy(raw)
    assert checked_delivery_atom(raw, task, source) is raw
    with pytest.raises(KnowledgeError) as legacy:
        render_note(plan, atoms, source)
    assert legacy.value.code == "GENERATION_INCOMPLETE_COVERAGE"

    rendered = render_note(plan, atoms, source, advisory=True)
    assert raw == frozen
    assert raw["blocks"][1]["markdown"] in rendered["markdown"]
    assert "部分覆盖" in rendered["markdown"]
    assert "待补原文 PDF 第 2 页" not in rendered["markdown"]
    assert raw["gaps"][0] not in rendered["markdown"]
    assert rendered["manifest"]["atoms"][1]["evidence_ids"] == ["u2", "u1"]
    assert rendered["manifest"]["delivery"] == {"status": "partial", "placeholders": [], "unresolved": [
        {"section_key": "reading", "atom_key": "argument", "missing_unit_ids": ["u3"], "reported_gap_count": 1}]}

    bad = deepcopy(raw)
    bad["blocks"][1]["evidence_ids"] = ["outside-source"]
    with pytest.raises(KnowledgeError) as error:
        checked_delivery_atom(bad, task, source)
    assert error.value.code == "GENERATION_INVALID_EVIDENCE"


def test_advisory_repair_can_keep_unresolved_gaps_and_publish_with_original_review(source):
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, validate_best_effort_receipts
    from test_generation_quality import Runner

    plan, bodies = plan_and_atoms()
    original = bodies[1]
    original["blocks"][1]["evidence_ids"] = ["u1"]
    original["gaps"] = ["A contextual question remains unresolved."]
    atoms = [body | {"result_id": "result-" + body["atom_key"], "result_sha256": canonical_hash(body)}
             for body in bodies]
    issue = {"rule_id": "PREMISE", "severity": "blocker", "atom_key": "argument", "location": "derivative",
             "evidence_ids": ["u2"], "evidence": "The premise should be explicit.", "suggestion": "Clarify the domain."}
    report = {"passed": False, "checked_atom_keys": ["domain", "argument"], "issues": [issue]}

    class AdvisoryRunner(Runner):
        def review_candidate(self, material, plan, bodies, markdown, before_send):
            assert before_send() and material["delivery"]["unresolved"][0]["missing_unit_ids"] == ["u3"]
            return report

        def repair_task(self, atom_plan, material, body, issues, target_block_keys, before_send):
            assert before_send() and body == original and target_block_keys == ["derivative"]
            revised = deepcopy(body)
            revised["blocks"][0]["markdown"] = "改写后导数仍为 $1/x$。"
            return revised

    runner = AdvisoryRunner([], quality=BEST_EFFORT_QUALITY_VERSION)
    adopted, receipt, rendered = runner.run((source, plan, atoms))
    assert adopted[1]["result_id"] != atoms[1]["result_id"] and receipt["report"] == report
    assert "改写后导数" in rendered["markdown"] and "部分覆盖" in rendered["markdown"]
    assert original["blocks"][1] == adopted[1]["blocks"][1]
    assert runner.calls == ["review", "repair:argument"]
    progress = runner.jobs.job["progress"]
    validate_best_effort_receipts(source, runner.jobs.job["input"]["model_profile_hash"], plan, atoms, adopted, progress)
    job = SimpleNamespace(progress=progress, input={"quality_version": BEST_EFFORT_QUALITY_VERSION})
    assert _validate_delivery(job, rendered["manifest"], source, plan) == []


def test_failed_advisory_repair_marks_otherwise_complete_initial_draft(source):
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, validate_best_effort_receipts
    from noodlekb.generation_render import render_advisory_notice
    from test_generation_quality import Runner

    plan, bodies = plan_and_atoms()
    atoms = [body | {"result_id": "result-" + body["atom_key"], "result_sha256": canonical_hash(body)}
             for body in bodies]
    raw = render_note(plan, atoms, source, advisory=True)
    assert "delivery" not in raw["manifest"]
    issue = {"rule_id": "PREMISE", "severity": "blocker", "atom_key": "argument", "location": "derivative",
             "evidence_ids": ["u2"], "evidence": "Clarify the premise.", "suggestion": "Include the condition."}
    report = {"passed": False, "checked_atom_keys": ["domain", "argument"], "issues": [issue]}

    class AdvisoryRunner(Runner):
        def review_candidate(self, material, plan, bodies, markdown, before_send):
            assert before_send() and markdown == raw["markdown"]
            return report

        def repair_task(self, atom_plan, material, body, issues, target_block_keys, before_send):
            assert before_send() and target_block_keys == ["derivative"]
            raise KnowledgeError("GENERATION_ANSWER_TIMEOUT", "Controlled repair timeout", 502)

    runner = AdvisoryRunner([], quality=BEST_EFFORT_QUALITY_VERSION)
    adopted, receipt, rendered = runner.run((source, plan, atoms))
    assert adopted == atoms and runner.calls == ["review", "repair:argument"]
    assert "审阅待解决：`argument`。修订未成功，保留初稿。" in rendered["markdown"]
    assert rendered["manifest"]["delivery"] == {"status": "partial", "placeholders": [],
        "advisory": {"status": "repair_failed", "atom_keys": ["argument"]}}
    progress = runner.jobs.job["progress"]
    validate_best_effort_receipts(source, runner.jobs.job["input"]["model_profile_hash"], plan, atoms, adopted, progress)
    assert rendered == render_advisory_notice(raw, receipt, progress["advisory_repair"])
    assert receipt["input_sha256"] == review_input_hash(
        source["material_hash"], plan, atoms, raw["markdown"], BEST_EFFORT_QUALITY_VERSION)
    assert runner.run((source, plan, atoms)) == (adopted, receipt, rendered)
    assert runner.calls == ["review", "repair:argument"]
