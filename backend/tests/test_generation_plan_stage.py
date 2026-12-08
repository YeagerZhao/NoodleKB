"""Section coverage repair checkpoints with a controlled model and in-memory jobs."""
from copy import deepcopy
import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import checked_plan
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_plan_stage import PLAN_COVERAGE_PATCH_VERSION, resolve_plan
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from test_section_model import CapturingClient
from test_section_planning import material, plan_for

MISSING = "p2-b7"
TARGET = "argument"


class Jobs:
    def __init__(self):
        self.job = {"job_id": "job", "input": {"model_profile_hash": "controlled-v6"}, "progress": {}}
        self.stop_after = None

    def change(self, job_id, *, progress):
        assert job_id == self.job["job_id"]
        self.job["progress"].update(deepcopy(progress))
        step = next(iter(progress))
        if step == "plan_repair" and "payload" in progress[step]:
            step = "patch_payload"
        if self.stop_after == step:
            self.stop_after = None
            raise InterruptedError("controlled loss after a job checkpoint")
        return deepcopy(self.job)


class Runner:
    def __init__(self, draft, patch=None, error=None):
        self.jobs, self.model = Jobs(), self
        self.draft = draft
        self.patch = {"assignments": {MISSING: TARGET}} if patch is None else patch
        self.error = error
        self.calls = []

    def run(self, material):
        return resolve_plan(self, deepcopy(self.jobs.job), "attempt", material)

    def plan(self, material, before_send):
        assert before_send()
        return deepcopy(self.draft)

    def repair_plan_coverage(self, material, draft, missing_ids, before_send):
        assert before_send()
        assert draft == self.draft and missing_ids == [MISSING]
        prepared = self.jobs.job["progress"]["plan_repair"]
        assert prepared["round"] == 1 and prepared["missing_ids"] == missing_ids
        assert prepared["version"] == PLAN_COVERAGE_PATCH_VERSION
        assert len(prepared["input_sha256"]) == 64
        if self.error is not None:
            raise KnowledgeError(self.error, "Controlled provider error", 502)
        return deepcopy(self.patch)

    def _call(self, job_id, attempt, stage, function, *args):
        self.calls.append(stage)
        return function(*args, before_send=lambda: True)


@pytest.fixture
def with_missing(material):
    units = deepcopy(material["units"])
    units.insert(2, {"unit_id": MISSING, "page": 2, "text": "class label -1", "kind": "image"})
    return {"material_hash": "frozen-material", "units": units}


def test_one_patch_adds_a_missing_unit_and_leaves_other_structure_alone(with_missing):
    original = plan_for()
    runner = Runner(original)
    fixed = runner.run(with_missing)
    expected = deepcopy(original)
    expected["sections"][1]["tasks"][0]["primary_unit_ids"] = [MISSING, "u3"]
    assert fixed == checked_plan(expected, with_missing)
    assert runner.calls == ["plan", "plan:coverage-repair"]
    assert runner.jobs.job["progress"]["plan_draft"] == original
    assert runner.jobs.job["progress"]["plan_repair"]["payload"] == {"assignments": {MISSING: TARGET}}
    assert runner.run(with_missing) == fixed
    assert runner.calls == ["plan", "plan:coverage-repair"]


def test_complete_plan_passes_without_coverage_patch(material):
    runner = Runner(plan_for())
    assert runner.run(material) == runner.draft
    assert runner.calls == ["plan"]
    assert "plan_repair" not in runner.jobs.job["progress"]


@pytest.mark.parametrize("patch", [
    {"assignments": {"u3": TARGET}},
    {"assignments": {MISSING: "invented-task"}},
    {"assignments": {MISSING: TARGET}, "sections": []},
])
def test_received_bad_patch_never_sends_again(with_missing, patch):
    runner = Runner(plan_for(), patch=patch)
    for _ in range(2):
        with pytest.raises(KnowledgeError) as error:
            runner.run(with_missing)
        assert error.value.code in {"GENERATION_INVALID_PLAN_COVERAGE_PATCH", "GENERATION_INVALID_OUTPUT"}
    assert runner.calls == ["plan", "plan:coverage-repair"]
    progress = runner.jobs.job["progress"]
    assert progress["plan_repair"]["payload"] == patch and "plan" not in progress


@pytest.mark.parametrize("point", ["plan_draft", "patch_payload"])
def test_restart_reuses_draft_or_received_patch(with_missing, point):
    runner = Runner(plan_for())
    runner.jobs.stop_after = point
    with pytest.raises(InterruptedError):
        runner.run(with_missing)
    assert runner.run(with_missing)["sections"][1]["tasks"][0]["primary_unit_ids"] == [MISSING, "u3"]
    assert runner.calls == ["plan", "plan:coverage-repair"]


@pytest.mark.parametrize("kind", ["unknown", "duplicate", "overlap", "shared", "too_many"])
def test_plan_with_other_errors_cannot_spend_a_repair(with_missing, kind):
    draft = plan_for()
    task = draft["sections"][1]["tasks"][0]
    if kind == "unknown":
        task["primary_unit_ids"].append("outside-source")
    elif kind == "duplicate":
        task["primary_unit_ids"].append("u1")
    elif kind == "overlap":
        draft["omissions"]["u3"] = "incorrect overlap"
    elif kind == "shared":
        task["shared_unit_ids"].append("outside-source")
    else:
        with_missing["units"].extend({"unit_id": "missing-" + str(i), "page": 2, "kind": "text"}
                                     for i in range(16))
    runner = Runner(draft)
    with pytest.raises(KnowledgeError) as failure:
        runner.run(with_missing)
    if kind == "too_many":
        assert "17" in failure.value.message and "16" in failure.value.message
    assert runner.calls == ["plan"] and "plan_repair" not in runner.jobs.job["progress"]


@pytest.mark.parametrize("code,known", [("GENERATION_ANSWER_TIMEOUT", False),
                                       ("GENERATION_ANSWER_INVALID_RESPONSE", True)])
def test_only_unknown_plan_patch_response_can_resume(with_missing, code, known):
    runner = Runner(plan_for(), error=code)
    with pytest.raises(KnowledgeError) as failure:
        runner.run(with_missing)
    assert failure.value.code == code
    runner.error = None
    if known:
        with pytest.raises(KnowledgeError) as replay:
            runner.run(with_missing)
        assert replay.value.code == code
        assert runner.calls == ["plan", "plan:coverage-repair"]
    else:
        fingerprint = runner.jobs.job["progress"]["plan_repair"]["input_sha256"]
        runner.run(with_missing)
        assert runner.jobs.job["progress"]["plan_repair"]["input_sha256"] == fingerprint
        assert runner.calls == ["plan", "plan:coverage-repair", "plan:coverage-repair"]


def test_model_sends_only_missing_units_and_same_page_context_for_patch(with_missing):
    draft = plan_for()
    client = CapturingClient(draft)
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    # V2 planning validates shape and leaves semantic coverage to resolve_plan.
    assert model.plan(with_missing, lambda: True) == draft
    patch = {"assignments": {MISSING: TARGET}}
    client.payload = patch
    assert model.repair_plan_coverage(with_missing, draft, [MISSING], lambda: True) == patch
    request = json.loads(client.messages[-1][1]["content"])
    assert request["operation"] == "plan_coverage_repair"
    assert set(request["output_schema"]["properties"]) == {"assignments"}
    assert request["inputs"]["draft"] == draft
    assert [unit["unit_id"] for unit in request["inputs"]["missing_units"]] == [MISSING]
    assert [unit["unit_id"] for unit in request["inputs"]["same_page_context"]] == ["u3", "h1"]


def test_known_shared_unit_can_get_its_missing_primary_owner(with_missing):
    draft = plan_for()
    first = draft["sections"][0]["tasks"][0]
    owner = draft["sections"][1]["tasks"][0]
    first["shared_unit_ids"].append(MISSING)
    owner["shared_unit_ids"].append(MISSING)
    runner = Runner(draft)
    result = runner.run(with_missing)
    assert result["sections"][0]["tasks"][0]["shared_unit_ids"][-1] == MISSING
    assert MISSING in result["sections"][1]["tasks"][0]["primary_unit_ids"]
    assert MISSING not in result["sections"][1]["tasks"][0]["shared_unit_ids"]
    assert runner.calls == ["plan", "plan:coverage-repair"]
    assert runner.jobs.job["progress"]["plan_draft"] == draft
