"""Durable quality behavior with a local job ledger substitute."""
from copy import deepcopy
from uuid import uuid4

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import atom_input_hash, canonical_hash
from noodlekb.generation_planning import compiled_atoms
from noodlekb.generation_quality import (
    QUALITY_VERSION,
    adopted_atom_input_hash,
    checked_repair_preparation,
    finalize_quality,
    review_input_hash,
)
from test_section_planning import atom_for, plan_for

PROFILE = "synthetic-model"


@pytest.fixture
def frozen():
    material = {"file_id": str(uuid4()), "revision_id": str(uuid4()), "view_id": str(uuid4()),
                "material_hash": "fixed-input", "page_count": 2, "units": [
                    {"unit_id": key, "page": page, "text": text, "kind": kind}
                    for key, page, text, kind in [
                        ("u1", 1, "Definition", "text"), ("u2", 1, "Condition x > 0", "text"),
                        ("u3", 2, "Proof", "equation"), ("h1", 2, "Page 2", "page_number")]]}
    plan = plan_for()
    plan["sections"][1]["tasks"][0]["block_keys"].append("proof-tail")
    atoms = []
    for task in compiled_atoms(plan):
        body = atom_for(task)
        if task["atom_key"] == "argument":
            body["blocks"].append({"block_key": "proof-tail", "markdown": "An unchanged conclusion.",
                                   "evidence_ids": ["u3"]})
        atoms.append(body | {"result_id": "base-" + body["atom_key"],
                             "result_sha256": canonical_hash(body)})
    return material, plan, atoms


def _issue(atom, block):
    return {"rule_id": "condition", "severity": "blocker", "atom_key": atom, "location": block,
            "evidence_ids": ["u2"], "evidence": "The condition is x > 0.",
            "suggestion": "Include the condition where used."}


def _report(*issues, passed=None):
    return {"passed": not issues if passed is None else passed,
            "checked_atom_keys": ["definition", "argument"], "issues": list(issues)}


class Jobs:
    def __init__(self, quality):
        self.job = {"job_id": "1", "input": {"model_profile_hash": PROFILE}, "progress": {}}
        if quality is not None:
            self.job["input"]["quality_version"] = quality
        self.results = {}
        self.stop_after = None

    def get(self, job_id):
        assert job_id == self.job["job_id"]
        return deepcopy(self.job)

    def change(self, job_id, *, progress):
        assert job_id == self.job["job_id"]
        self.job["progress"].update(deepcopy(progress))
        return self.get(job_id)

    def atom(self, job_id, key, fingerprint):
        return deepcopy(self.results.get((job_id, key, fingerprint)))

    def save_atom(self, job_id, key, fingerprint, body, usage):
        assert usage == "unknown"
        assert (job_id, key, fingerprint) not in self.results
        result = body | {"result_id": "repaired-" + key, "result_sha256": canonical_hash(body)}
        self.results[job_id, key, fingerprint] = deepcopy(result)
        if self.stop_after == key:
            self.stop_after = None
            raise InterruptedError("simulated crash after immutable repair write")
        return result


class Runner:
    def __init__(self, reports, quality=QUALITY_VERSION):
        self.jobs, self.model = Jobs(quality), self
        self.reports = iter(reports)
        self.calls, self.markdowns = [], []
        self.invalid_repair = False

    def run(self, frozen):
        return finalize_quality(self, self.jobs.get("1"), "attempt", *frozen)

    def _call(self, job_id, attempt, stage, function, *args):
        self.calls.append(stage)
        return function(*args, before_send=lambda: True)

    def review(self, material, bodies, before_send):
        assert before_send()
        return next(self.reports)

    def review_candidate(self, material, plan, bodies, markdown, before_send):
        assert before_send()
        assert "## What is assumed?" in markdown and "noodlekb-block:proof/argument/proof-body" in markdown
        self.markdowns.append(markdown)
        return next(self.reports)

    def repair_task(self, atom_plan, material, original, issues, target_block_keys, before_send):
        assert before_send()
        prepared = self.jobs.job["progress"]["repair"]
        assert prepared["round"] == 1 and prepared["report"] == self.jobs.job["progress"]["review"]
        assert target_block_keys == prepared["targets"][atom_plan["atom_key"]]["block_keys"]
        assert all(issue["location"] in target_block_keys for issue in issues)
        repaired = deepcopy(original)
        for block in repaired["blocks"]:
            if self.invalid_repair or block["block_key"] in target_block_keys:
                block["markdown"] = "A repaired block includes x > 0."
        return repaired


def test_review_is_bound_to_rendered_candidate_and_legacy_hash_is_stable(frozen):
    material, plan, atoms = frozen
    runner = Runner([_report()])
    adopted, report, rendered = runner.run(frozen)
    progress = runner.jobs.get("1")["progress"]
    assert adopted == atoms and report == _report()
    assert runner.markdowns == [rendered["markdown"]]
    current_hash = review_input_hash(material["material_hash"], plan, atoms, rendered["markdown"], QUALITY_VERSION)
    assert progress["review_input_sha256"] == current_hash
    assert current_hash != review_input_hash(
        material["material_hash"], plan, atoms, rendered["markdown"] + "changed", QUALITY_VERSION)
    old = Runner([_report()], quality=None)
    assert old.run(frozen)[2] == rendered and old.markdowns == []
    assert old.jobs.job["progress"]["review_input_sha256"] == canonical_hash({
        "material_hash": material["material_hash"], "plan": plan, "atoms": [
            {key: atom[key] for key in ("atom_key", "result_id", "result_sha256")} for atom in atoms]})


def test_restart_reuses_successful_local_repair_and_only_reviews_new_candidate(frozen):
    material, plan, original = frozen
    initial_report = _report(_issue("definition", "define"), _issue("argument", "proof-body"))
    runner = Runner([initial_report, _report()])
    runner.jobs.stop_after = "definition"
    with pytest.raises(InterruptedError):
        runner.run(frozen)
    progress = runner.jobs.get("1")["progress"]
    prepared = progress["repair"]
    assert progress["review"] == initial_report and prepared["trigger_review_sha256"] == canonical_hash(initial_report)
    assert prepared["trigger_review_input_sha256"] == progress["review_input_sha256"]
    assert checked_repair_preparation(material, PROFILE, plan, original, progress) == prepared
    first = compiled_atoms(plan)[0]
    original_hash = atom_input_hash(material["material_hash"], PROFILE, plan, first)
    repair_hash = adopted_atom_input_hash(material["material_hash"], PROFILE, plan, first, progress)
    assert repair_hash == canonical_hash({
        "base_atom_input_hash": original_hash, "original_result_sha256": original[0]["result_sha256"],
        "trigger_review_sha256": canonical_hash(initial_report), "round": 1})

    adopted, report, rendered = runner.run(frozen)
    assert runner.calls == ["review", "repair:definition", "repair:argument", "review:repaired"]
    assert len(runner.jobs.results) == 2 and "includes x > 0" in rendered["markdown"]
    assert adopted[1]["blocks"][1] == original[1]["blocks"][1]
    assert runner.markdowns[-1] == rendered["markdown"] and runner.markdowns[0] != runner.markdowns[1]
    assert report == _report()
    assert runner.run(frozen) == (adopted, report, rendered) and len(runner.calls) == 4

    wrong = deepcopy(progress)
    wrong["repair"]["targets"]["argument"]["original_result_id"] = "other-job-result"
    with pytest.raises(KnowledgeError) as failure:
        checked_repair_preparation(material, PROFILE, plan, original, wrong)
    assert failure.value.code == "GENERATION_INVALID_REPAIR"


@pytest.mark.parametrize("has_target", [True, False])
def test_invalid_or_unlocatable_report_is_persisted_before_stopping(frozen, has_target):
    initial = _report(_issue("argument", "wrong-key")) if has_target else _report(passed=False)
    runner = Runner([initial])
    for _ in range(2):
        with pytest.raises(KnowledgeError) as error:
            runner.run(frozen)
        assert error.value.code == ("GENERATION_INVALID_REVIEW" if has_target else "GENERATION_REVIEW_BLOCKED")
    assert runner.calls == ["review"] and runner.jobs.job["progress"]["review"] == initial
    assert "repair" not in runner.jobs.job["progress"]


def test_second_blocking_review_cannot_start_a_second_repair_round(frozen):
    runner = Runner([_report(_issue("argument", "proof-body")),
                     _report(_issue("definition", "define"))])
    for _ in range(2):
        with pytest.raises(KnowledgeError) as error:
            runner.run(frozen)
        assert error.value.code == "GENERATION_REVIEW_BLOCKED"
    assert runner.calls == ["review", "repair:argument", "review:repaired"]
    progress = runner.jobs.job["progress"]
    assert progress["repair"]["round"] == 1 and progress["review"] == _report(_issue("definition", "define"))
    assert progress["review_input_sha256"] != progress["repair"]["trigger_review_input_sha256"]


def test_repair_that_rewrites_an_unselected_block_has_a_durable_failure(frozen):
    runner = Runner([_report(_issue("argument", "proof-body"))])
    runner.invalid_repair = True
    for _ in range(2):
        with pytest.raises(KnowledgeError) as error:
            runner.run(frozen)
        assert error.value.code == "GENERATION_INVALID_REPAIR"
    assert runner.calls == ["review", "repair:argument"] and not runner.jobs.results
    failure = runner.jobs.job["progress"]["repair_failure"]
    assert failure["atom_key"] == "argument" and failure["error_code"] == "GENERATION_INVALID_REPAIR"


@pytest.mark.parametrize("code,known_invalid", [
    ("GENERATION_ANSWER_INVALID_RESPONSE", True),
    ("GENERATION_ANSWER_TIMEOUT", False),
])
def test_repair_resume_only_resends_an_unknown_provider_result(frozen, monkeypatch, code, known_invalid):
    runner = Runner([_report(_issue("argument", "proof-body")), _report()])
    repair = runner.repair_task

    def fail(*args, before_send):
        assert before_send()
        raise KnowledgeError(code, "Controlled provider failure", 502)

    monkeypatch.setattr(runner, "repair_task", fail)
    with pytest.raises(KnowledgeError) as first:
        runner.run(frozen)
    assert first.value.code == code

    monkeypatch.setattr(runner, "repair_task", repair)
    if known_invalid:
        with pytest.raises(KnowledgeError) as resumed:
            runner.run(frozen)
        assert (resumed.value.code, resumed.value.status) == (code, 502)
        assert runner.calls == ["review", "repair:argument"]
        assert runner.jobs.job["progress"]["repair_failure"]["error_code"] == code
        assert not runner.jobs.results
    else:
        assert "repair_failure" not in runner.jobs.job["progress"]
        assert runner.run(frozen)[1] == _report()
        assert runner.calls == ["review", "repair:argument", "repair:argument", "review:repaired"]
