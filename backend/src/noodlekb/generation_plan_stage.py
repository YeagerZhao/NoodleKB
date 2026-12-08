"""Freeze a Section plan and permit one assignment-only fix for missing units."""
from copy import deepcopy

from pydantic import Field

from .errors import KnowledgeError
from .generation_contracts import Contract, _parse, canonical_hash, checked_plan, rejected
from .generation_planning import Id, SECTION_PLAN_VERSION, UnitId, checked_section_plan

PLAN_COVERAGE_PATCH_VERSION = "plan-coverage-patch-v1"
MAX_MISSING_UNITS = 16
INCOMPLETE_COVERAGE = "GENERATION_INCOMPLETE_COVERAGE"
INVALID_PATCH = "GENERATION_INVALID_PLAN_COVERAGE_PATCH"


class PlanCoveragePatch(Contract):
    assignments: dict[UnitId, Id] = Field(min_length=1, max_length=MAX_MISSING_UNITS)


def _tasks(plan):
    return [task for section in plan["sections"] for task in section["tasks"]]


def _repairable_missing(draft, material, original_error):
    unit_ids = [unit["unit_id"] for unit in material["units"]]
    known = set(unit_ids)
    primary = [unit_id for task in _tasks(draft) for unit_id in task["primary_unit_ids"]]
    assigned, omitted = set(primary), set(draft.get("omissions", {}))
    covered = assigned | omitted
    if len(assigned) != len(primary) or assigned & omitted or not covered <= known:
        raise original_error
    missing = [unit_id for unit_id in unit_ids if unit_id not in covered]
    if not missing:
        raise original_error
    # A real unit may already be shared but still lack a primary owner.
    # Hide only those pending links in this projected check; unknown links,
    # duplicate lists and all other errors must still reject, without a call.
    projected = deepcopy(draft)
    missing_set = set(missing)
    for task in _tasks(projected):
        shared = task["shared_unit_ids"]
        if len(shared) != len(set(shared)):
            rejected("GENERATION_INVALID_EVIDENCE", "共享证据列表不能含重复标识。")
        task["shared_unit_ids"] = [key for key in shared if key not in missing_set]
    checked_section_plan(projected, material | {
        "units": [unit for unit in material["units"] if unit["unit_id"] in covered]})
    if len(missing) > MAX_MISSING_UNITS:
        rejected(INCOMPLETE_COVERAGE, f"规划漏掉 {len(missing)} 个原文块；单轮定点补分配最多允许 {MAX_MISSING_UNITS} 个。")
    return missing


def _apply_patch(draft, material, missing, payload):
    patch = _parse(PlanCoveragePatch, payload)
    updated = deepcopy(draft)
    tasks = {task["atom_key"]: task for task in _tasks(updated)}
    if set(patch.assignments) != set(missing) or not set(patch.assignments.values()) <= set(tasks):
        rejected(INVALID_PATCH, "规划补丁必须只将全部缺失原文块分配到已有任务。")
    unit_order = {unit["unit_id"]: index for index, unit in enumerate(material["units"])}
    for unit_id in missing:
        task = tasks[patch.assignments[unit_id]]
        task["primary_unit_ids"].append(unit_id)
        # A newly assigned primary owner does not also share its own unit.
        task["shared_unit_ids"] = [key for key in task["shared_unit_ids"] if key != unit_id]
    for task_key in set(patch.assignments.values()):
        tasks[task_key]["primary_unit_ids"].sort(key=unit_order.__getitem__)
    return checked_plan(updated, material)


def _repair_coverage(generator, job, attempt, material, draft, missing, repair):
    job_id = job["job_id"]
    expected = {
        "round": 1,
        "version": PLAN_COVERAGE_PATCH_VERSION,
        "missing_ids": missing,
        "input_sha256": canonical_hash({"material_hash": material["material_hash"],
            "model_profile_hash": job["input"]["model_profile_hash"], "draft": draft,
            "missing_ids": missing, "version": PLAN_COVERAGE_PATCH_VERSION}),
    }
    prepared = job["progress"].get("plan_repair")
    if prepared is None:
        prepared = expected
        generator.jobs.change(job_id, progress={"plan_repair": prepared})
    elif (not isinstance(prepared, dict) or type(prepared.get("round")) is not int
          or any(prepared.get(key) != value for key, value in expected.items())):
        rejected(INVALID_PATCH, "已准备的规划补丁与冻结草稿或缺失原文块不一致。")

    if "failure" in prepared:
        failure = prepared["failure"]
        raise KnowledgeError(failure["code"], "本轮规划补丁响应无法解码，未形成合法计划。", failure["status"])
    if "payload" not in prepared:
        try:
            payload = generator._call(job_id, attempt, "plan:coverage-repair", repair, material, draft, missing)
        except KnowledgeError as error:
            if error.code == "GENERATION_ANSWER_INVALID_RESPONSE":
                generator.jobs.change(job_id, progress={"plan_repair": prepared | {
                    "failure": {"code": error.code, "status": error.status}}})
            raise
        prepared = prepared | {"payload": payload}
        generator.jobs.change(job_id, progress={"plan_repair": prepared})
    return _apply_patch(draft, material, missing, prepared["payload"])


def resolve_plan(generator, job, attempt, material):
    """Reuse a frozen plan; a draft with only omitted assignments can be repaired once."""
    job_id, progress = job["job_id"], job["progress"]
    if progress.get("plan") is not None:
        return checked_plan(progress["plan"], material)
    if "plan_draft" in progress:
        draft = progress["plan_draft"]
    else:
        draft = generator._call(job_id, attempt, "plan", generator.model.plan, material)
        job = generator.jobs.change(job_id, progress={"plan_draft": draft})
    try:
        plan = checked_plan(draft, material)
    except KnowledgeError as error:
        repair = getattr(generator.model, "repair_plan_coverage", None)
        if (error.code != INCOMPLETE_COVERAGE or not isinstance(draft, dict)
            or draft.get("version") != SECTION_PLAN_VERSION or not callable(repair)):
            raise
        missing = _repairable_missing(draft, material, error)
        plan = _repair_coverage(generator, job, attempt, material, draft, missing, repair)
    progress = {"plan": plan}
    prepare = getattr(generator.model, "prepare_plan", None)
    if callable(prepare):
        plan, record = prepare(plan, material)
        progress["plan"] = checked_plan(plan, material)
        if record is not None:
            progress["section_writing"] = record
    generator.jobs.change(job_id, progress=progress)
    return progress["plan"]
