"""Review the actual Section candidate and checkpoint one round of local repairs."""
from hashlib import sha256

from .errors import KnowledgeError
from .generation_contracts import atom_input_hash, canonical_hash, checked_atom, checked_review, rejected
from .generation_delivery import checked_delivery_atom
from .generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
from .generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from .generation_render import render_advisory_notice, render_note
from .generation_topics import TOPIC_POLICY, split_topics

QUALITY_VERSION = "candidate-review-v1"
BEST_EFFORT_QUALITY_VERSION = "single-review-best-effort-v1"
REVIEW_BLOCKED = "GENERATION_REVIEW_BLOCKED"
INVALID_REPAIR = "GENERATION_INVALID_REPAIR"


def review_input_hash(material_hash, plan, atoms, markdown, quality_version=None, *, delivery=None):
    inputs = {"material_hash": material_hash, "plan": plan, "atoms": [
        {key: atom[key] for key in ("atom_key", "result_id", "result_sha256")} for atom in atoms]}
    if quality_version is not None:
        if quality_version not in {QUALITY_VERSION, BEST_EFFORT_QUALITY_VERSION} or plan.get("version") != SECTION_PLAN_VERSION:
            rejected("GENERATION_QUALITY_PROFILE_INVALID", "未知候选审阅版本或计划版本不匹配。")
        inputs.update(quality_version=quality_version,
                      candidate_sha256=sha256(markdown.encode("utf-8")).hexdigest())
    if delivery is not None:
        inputs["delivery"] = delivery
    return canonical_hash(inputs)


def _body(atom):
    return {key: value for key, value in atom.items() if key not in {"result_id", "result_sha256"}}


def _repair_hash(base_hash, original_sha, trigger_sha):
    return canonical_hash({"base_atom_input_hash": base_hash, "original_result_sha256": original_sha,
                           "trigger_review_sha256": trigger_sha, "round": 1})


def adopted_atom_input_hash(material_hash, profile, plan, atom_plan, progress):
    base = atom_input_hash(material_hash, profile, plan, atom_plan)
    v4 = progress.get("v4_repair") or {}
    if atom_plan["atom_key"] in v4.get("atoms", {}):
        return _v4_repair_fingerprint(material_hash, profile, plan, atom_plan, v4)
    prepared = progress.get("repair")
    if prepared is None:
        advisory = progress.get("advisory_repair")
        if (isinstance(advisory, dict) and advisory.get("status") == "adopted"
            and advisory.get("atom_key") == atom_plan["atom_key"]):
            review = progress.get("advisory_review") or {}
            fingerprint = _repair_hash(base, advisory.get("original_result_sha256"), canonical_hash(review.get("report")))
            if fingerprint != advisory.get("repair_input_sha256"):
                rejected(INVALID_REPAIR, "一次内容修订的输入指纹不一致。")
            return fingerprint
        return base
    if (not isinstance(prepared, dict) or type(prepared.get("round")) is not int
        or prepared["round"] != 1 or not isinstance(prepared.get("targets"), dict)
        or not isinstance(prepared.get("report"), dict)
        or prepared.get("trigger_review_sha256") != canonical_hash(prepared["report"])):
        rejected(INVALID_REPAIR, "局部返修记录未绑定初审报告和唯一轮次。")
    key = atom_plan["atom_key"]
    if key not in prepared["targets"]:
        return base
    target = prepared["targets"][key]
    if (not isinstance(target, dict)
        or not isinstance(target.get("original_result_id"), str)
        or not isinstance(target.get("original_result_sha256"), str)):
        rejected(INVALID_REPAIR, "局部返修记录未绑定原 Atom 结果。")
    fingerprint = _repair_hash(base, target["original_result_sha256"], prepared["trigger_review_sha256"])
    if target.get("repair_input_sha256") != fingerprint:
        rejected(INVALID_REPAIR, "局部返修输入指纹不匹配。")
    return fingerprint


def checked_repaired_atom(original, repaired, atom_plan, material, target_block_keys, *, advisory=False):
    check = checked_delivery_atom if advisory else checked_atom
    original = check(original, atom_plan, material)
    repaired = check(repaired, atom_plan, material)
    if (not isinstance(target_block_keys, list) or not target_block_keys
        or any(not isinstance(key, str) or key not in atom_plan["block_keys"] for key in target_block_keys)
        or len(set(target_block_keys)) != len(target_block_keys)):
        rejected(INVALID_REPAIR, "局部返修必须指向未重复的已冻结正文块。")
    targeted = set(target_block_keys)
    for old, new in zip(original["blocks"], repaired["blocks"], strict=True):
        if old["block_key"] not in targeted and old != new:
            rejected(INVALID_REPAIR, "局部返修改动了未指定的正文或引用。")
    return repaired


def _check_candidate_report(report, bodies, material):
    try:
        return checked_review(report, bodies, material), None
    except KnowledgeError as error:
        if error.code != REVIEW_BLOCKED:
            raise
        blocks = {atom["atom_key"]: {block["block_key"] for block in atom["blocks"]} for atom in bodies}
        for issue in report.get("issues", []):
            if issue["severity"] == "blocker" and issue["location"] not in blocks[issue["atom_key"]]:
                rejected("GENERATION_INVALID_REVIEW", "阻断项必须定位到对应 Atom 的固定正文块。")
        return report, error


def _repair_preparation(material, profile, plan, atoms, report, trigger_input_hash):
    by_key = {atom["atom_key"]: atom for atom in atoms}
    selected = {}
    for issue in report.get("issues", []):
        if issue["severity"] == "blocker":
            selected.setdefault(issue["atom_key"], set()).add(issue["location"])
    trigger_sha = canonical_hash(report)
    targets = {}
    for task in compiled_atoms(plan):
        key = task["atom_key"]
        if key not in selected:
            continue
        original = by_key[key]
        base = atom_input_hash(material["material_hash"], profile, plan, task)
        targets[key] = {"block_keys": [block for block in task["block_keys"] if block in selected[key]],
                        "original_result_id": original["result_id"],
                        "original_result_sha256": original["result_sha256"],
                        "repair_input_sha256": _repair_hash(base, original["result_sha256"], trigger_sha)}
    return {"round": 1, "trigger_review_sha256": trigger_sha,
            "trigger_review_input_sha256": trigger_input_hash, "report": report, "targets": targets}


def checked_repair_preparation(material, profile, plan, original_atoms, progress, *, failures=None):
    prepared = progress.get("repair")
    if not isinstance(prepared, dict) or type(prepared.get("round")) is not int:
        rejected(INVALID_REPAIR, "局部返修记录缺失或无效。")
    report, blocked = _check_candidate_report(prepared.get("report"), [_body(atom) for atom in original_atoms], material)
    if failures is None:
        failures = progress.get("section_failures")
    original = render_note(plan, original_atoms, material, failures=failures)
    trigger_input = review_input_hash(material["material_hash"], plan, original_atoms, original["markdown"],
                                      QUALITY_VERSION, delivery=original["manifest"].get("delivery"))
    expected = _repair_preparation(material, profile, plan, original_atoms, report, trigger_input)
    if blocked is None or not expected["targets"] or prepared != expected:
        rejected(INVALID_REPAIR, "已准备的局部返修与初审候选、问题或原 Atom 不一致。")
    return prepared


def _candidate_review(generator, job_id, attempt, material, plan, atoms, rendered, stage):
    bodies = [_body(atom) for atom in atoms]
    delivery = rendered["manifest"].get("delivery")
    fingerprint = review_input_hash(material["material_hash"], plan, atoms, rendered["markdown"],
                                    QUALITY_VERSION, delivery=delivery)
    progress = generator.jobs.get(job_id)["progress"]
    if progress.get("review_input_sha256") == fingerprint and "review" in progress:
        report = progress["review"]
    else:
        review_material = material if delivery is None else material | {"delivery": delivery}
        report = generator._call(job_id, attempt, stage, generator.model.review_candidate,
                                 review_material, plan, bodies, rendered["markdown"])
        # Keep a blocked or malformed response with its exact candidate binding
        # before interpreting it or spending the single repair round.
        generator.jobs.change(job_id, progress={"review": report, "review_input_sha256": fingerprint})
    report, blocked = _check_candidate_report(report, bodies, material)
    return report, blocked, fingerprint


def _repair_atoms(generator, job, attempt, material, plan, atoms, prepared):
    job_id, profile = job["job_id"], job["input"]["model_profile_hash"]
    progress = job["progress"]
    previous_failure = progress.get("repair_failure")
    if previous_failure is not None:
        raise KnowledgeError(previous_failure["error_code"], "一次局部返修的结果未通过校验，未发布。",
                             previous_failure.get("status", 422))
    adopted = []
    by_key = {atom["atom_key"]: atom for atom in atoms}
    for task in compiled_atoms(plan):
        key = task["atom_key"]
        if key not in by_key:
            continue
        original = by_key[key]
        if key not in prepared["targets"]:
            adopted.append(original)
            continue
        target = prepared["targets"][key]
        fingerprint = adopted_atom_input_hash(material["material_hash"], profile, plan, task, progress)
        repaired = generator.jobs.atom(job_id, key, fingerprint)
        if repaired is None:
            issues = [issue for issue in prepared["report"]["issues"]
                      if issue["severity"] == "blocker" and issue["atom_key"] == key]
            returned_payload = False
            try:
                result = generator._call(job_id, attempt, "repair:" + key, generator.model.repair_task,
                                         task, material, _body(original), issues, target["block_keys"])
                returned_payload = True
                result = checked_repaired_atom(_body(original), result, task, material, target["block_keys"])
            except KnowledgeError as error:
                # A known bad response or failed content check consumed this
                # repair. A timeout/connection error leaves the result unknown.
                if returned_payload or error.code == "GENERATION_ANSWER_INVALID_RESPONSE":
                    generator.jobs.change(job_id, progress={"repair_failure": {
                        "error_code": error.code, "status": error.status, "atom_key": key,
                        "repair_input_sha256": fingerprint}})
                raise
            active_call = generator.jobs.get(job_id)["progress"].get("active_call") or {}
            repaired = generator.jobs.save_atom(job_id, key, fingerprint, result, active_call.get("usage", "unknown"))
        else:
            checked_repaired_atom(_body(original), _body(repaired), task, material, target["block_keys"])
        adopted.append(repaired)
    return adopted


def _legacy_quality(generator, job_id, attempt, material, plan, atoms):
    fingerprint = review_input_hash(material["material_hash"], plan, atoms, None)
    progress = generator.jobs.get(job_id)["progress"]
    bodies = [_body(atom) for atom in atoms]
    if progress.get("review_input_sha256") == fingerprint and progress.get("review"):
        review = checked_review(progress["review"], bodies, material)
    else:
        review = generator._call(job_id, attempt, "review", generator.model.review, material, bodies)
        review = checked_review(review, bodies, material)
        generator.jobs.change(job_id, progress={"review": review, "review_input_sha256": fingerprint})
    return atoms, review, render_note(plan, atoms, material)


def finalize_quality(generator, job, attempt, material, plan, atoms, *, failures=None):
    """Return the immutable adopted results, a passing report and exact reviewed Markdown."""
    job_id, profile = job["job_id"], job["input"]["model_profile_hash"]
    current = generator.jobs.get(job_id)
    if failures is None:
        failures = current["progress"].get("section_failures")
    quality = job["input"].get("quality_version")
    if quality is None:
        if failures:
            rejected("GENERATION_QUALITY_PROFILE_INVALID", "小节部分交付需要候选审阅配置。")
        return _legacy_quality(generator, job_id, attempt, material, plan, atoms)
    if quality == BEST_EFFORT_QUALITY_VERSION and plan.get("version") == SECTION_PLAN_VERSION:
        return _best_effort_quality(generator, current, attempt, material, plan, atoms, failures)
    if quality != QUALITY_VERSION or plan.get("version") != SECTION_PLAN_VERSION:
        rejected("GENERATION_QUALITY_PROFILE_INVALID", "未知候选审阅版本或计划版本不匹配。")

    if current["progress"].get("repair") is None:
        rendered = render_note(plan, atoms, material, failures=failures)
        first, blocked, fingerprint = _candidate_review(
            generator, job_id, attempt, material, plan, atoms, rendered, "review")
        if blocked is None:
            return atoms, first, rendered
        prepared = _repair_preparation(material, profile, plan, atoms, first, fingerprint)
        if not prepared["targets"]:
            raise blocked
        current = generator.jobs.change(job_id, progress={"repair": prepared})
    else:
        prepared = checked_repair_preparation(material, profile, plan, atoms, current["progress"], failures=failures)

    adopted = _repair_atoms(generator, current, attempt, material, plan, atoms, prepared)
    rendered = render_note(plan, adopted, material, failures=failures)
    review, blocked, _ = _candidate_review(generator, job_id, attempt, material, plan, adopted, rendered, "review:repaired")
    if blocked is not None:
        raise blocked
    return adopted, review, rendered


def _advisory_provider_failure(code):
    return code in {"GENERATION_ANSWER_INVALID_RESPONSE", "GENERATION_ANSWER_PROVIDER_HTTP_ERROR",
                    "GENERATION_ANSWER_TRANSPORT_ERROR", "GENERATION_ANSWER_TIMEOUT", "GENERATION_INPUT_TOO_LONG"}


def _advisory_review_hash(material, plan, atoms, rendered):
    return review_input_hash(material["material_hash"], plan, atoms, rendered["markdown"],
                             BEST_EFFORT_QUALITY_VERSION, delivery=rendered["manifest"].get("delivery"))


def _record_advisory_review(generator, job_id, receipt):
    generator.jobs.change(job_id, progress={"advisory_review": receipt,
        "review": receipt.get("report"), "review_input_sha256": receipt["input_sha256"]})
    return receipt


def _reviewed_bodies(bodies, receipt):
    # Only local per-section receipts can account for an unchecked section.
    # A model omitting keys in an ordinary review must still fail validation.
    sections = receipt.get("sections")
    if sections is None:
        return bodies
    if [r["atom_key"] for r in sections] != [b["atom_key"] for b in bodies]:
        rejected(INVALID_REPAIR, "章节审核记录与初稿不匹配。")
    return [b for b, r in zip(bodies, sections) if not r.get("error_code")]


def _advisory_review(generator, job, attempt, material, plan, atoms, rendered):
    job_id = job["job_id"]
    fingerprint = _advisory_review_hash(material, plan, atoms, rendered)
    initial = {"input_sha256": fingerprint}
    previous = job["progress"].get("advisory_review")
    if previous is not None:
        if not isinstance(previous, dict) or previous.get("input_sha256") != fingerprint:
            rejected(INVALID_REPAIR, "建议审阅必须绑定初稿。")
        if previous.get("status") == "prepared":
            return _record_advisory_review(generator, job_id, initial | {"status": "failed",
                "error_code": "GENERATION_REVIEW_OUTCOME_UNKNOWN"})
        return previous
    if not atoms:
        return _record_advisory_review(generator, job_id, initial | {"status": "failed",
            "error_code": "GENERATION_REVIEW_NO_DRAFT"})

    _record_advisory_review(generator, job_id, initial | {"status": "prepared"})
    delivery = rendered["manifest"].get("delivery")
    review_material = material if delivery is None else material | {"delivery": delivery}
    review_material = review_material | {"review_concurrency": job["input"].get("atomic_concurrency", 1)}
    bodies = [_body(atom) for atom in atoms]
    try:
        payload = generator._call(job_id, attempt, "review", generator.model.review_candidate,
                                  review_material, plan, bodies, rendered["markdown"])
    except KnowledgeError as error:
        if not _advisory_provider_failure(error.code):
            raise
        return _record_advisory_review(generator, job_id, initial | {"status": "failed", "error_code": error.code})
    try:
        if material.get("workflow_plan"):
            from .generation_workflow_v4 import checked_first_review
            metadata = getattr(generator.model, "last_call", None) or {}
            if metadata.get("operation") == "review_candidate" and metadata.get("sections"):
                initial["sections"] = metadata["sections"]
                bodies = _reviewed_bodies(bodies, initial)
                if not bodies:
                    rejected("GENERATION_INVALID_REVIEW", "未取得有效章节审核。")
            if material.get("topic_policy") == TOPIC_POLICY:
                payload, topics = split_topics(payload)
                if topics is not None:
                    initial["topic_proposals"] = topics
            unlocated = [] if job["input"].get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY else None
            try:
                payload = checked_first_review(payload, bodies, unlocated_issues=unlocated)
            finally:
                if unlocated:
                    initial["unlocated_issues"] = unlocated
        else:
            _check_candidate_report(payload, bodies, material)
    except KnowledgeError as error:
        return _record_advisory_review(generator, job_id, initial | {"status": "failed", "error_code": error.code,
                                                                        "raw_report": payload})
    return _record_advisory_review(generator, job_id, initial | {"status": "received", "report": payload})


def _checked_advisory_report(receipt, material, plan, atoms, rendered):
    if not isinstance(receipt, dict) or receipt.get("input_sha256") != _advisory_review_hash(material, plan, atoms, rendered):
        rejected(INVALID_REPAIR, "建议审阅回执与原候选不一致。")
    if receipt.get("status") == "received":
        if material.get("workflow_plan"):
            from .generation_workflow_v4 import checked_first_review
            return checked_first_review(receipt.get("report"), _reviewed_bodies([_body(a) for a in atoms], receipt))
        report, _ = _check_candidate_report(receipt.get("report"), [_body(atom) for atom in atoms], material)
        return report
    code = receipt.get("error_code")
    if receipt.get("status") == "failed" and (_advisory_provider_failure(code) or code in {
        "GENERATION_REVIEW_OUTCOME_UNKNOWN", "GENERATION_INVALID_OUTPUT", "GENERATION_INVALID_REVIEW",
    } or (not atoms and code == "GENERATION_REVIEW_NO_DRAFT")):
        return None
    rejected(INVALID_REPAIR, "建议审阅没有可验证的结果或失败回执。")


def _advisory_target(material, profile, plan, atoms, report):
    by_key = {atom["atom_key"]: atom for atom in atoms}
    if not report:
        return None
    for task in compiled_atoms(plan):
        key = task["atom_key"]
        issues = [issue for issue in report.get("issues", []) if issue["severity"] == "blocker" and issue["atom_key"] == key]
        if not issues:
            continue
        original = by_key[key]
        locations = {issue["location"] for issue in issues}
        base = atom_input_hash(material["material_hash"], profile, plan, task)
        target = {"atom_key": key, "original_result_id": original["result_id"],
                  "original_result_sha256": original["result_sha256"],
                  "block_keys": [block for block in task["block_keys"] if block in locations],
                  "repair_input_sha256": _repair_hash(base, original["result_sha256"], canonical_hash(report))}
        return target, task, original, issues
    return None


def _advisory_repair(generator, job, attempt, material, selection):
    expected, task, original, issues = selection
    job_id, key, fingerprint = job["job_id"], expected["atom_key"], expected["repair_input_sha256"]
    record = job["progress"].get("advisory_repair")

    def keep(value):
        generator.jobs.change(job_id, progress={"advisory_repair": value})
        return value

    if record is None:
        record = keep(expected | {"status": "prepared"})
        try:
            payload = generator._call(job_id, attempt, "repair:" + key, generator.model.repair_task,
                                      task, material, _body(original), issues, expected["block_keys"])
        except KnowledgeError as error:
            if not _advisory_provider_failure(error.code):
                raise
            keep(record | {"status": "failed", "error_code": error.code})
            return original
        active = generator.jobs.get(job_id)["progress"].get("active_call") or {}
        record = keep(record | {"status": "received", "payload": payload, "usage": active.get("usage", "unknown")})
    elif not isinstance(record, dict) or any(record.get(key) != value for key, value in expected.items()):
        rejected(INVALID_REPAIR, "一次内容修订与初稿或建议审阅不一致。")

    if record.get("status") == "prepared":
        keep(record | {"status": "failed", "error_code": "GENERATION_REPAIR_OUTCOME_UNKNOWN"})
        return original
    if record.get("status") == "failed":
        return original
    if record.get("status") not in {"received", "adopted"}:
        rejected(INVALID_REPAIR, "一次内容修订缺少可验证的状态。")
    try:
        repair = checked_repaired_atom(_body(original), record.get("payload"), task, material,
                                       expected["block_keys"], advisory=True)
    except KnowledgeError as error:
        if record["status"] == "adopted":
            raise
        keep(record | {"status": "failed", "error_code": error.code})
        return original
    stored = generator.jobs.atom(job_id, key, fingerprint)
    if record["status"] == "adopted":
        if (stored is None or _body(stored) != repair or record.get("result_id") != stored["result_id"]
            or record.get("result_sha256") != stored["result_sha256"]):
            rejected(INVALID_REPAIR, "已采用的内容修订结果不存在或已变化。")
        return stored
    if stored is None:
        stored = generator.jobs.save_atom(job_id, key, fingerprint, repair, record["usage"])
    elif _body(stored) != repair:
        rejected(INVALID_REPAIR, "已保存的内容修订与收到的回包不匹配。")
    keep(record | {"status": "adopted", "result_id": stored["result_id"], "result_sha256": stored["result_sha256"]})
    return stored


def validate_best_effort_receipts(material, profile, plan, originals, atoms, progress, *, failures=None):
    original = render_note(plan, originals, material, failures=failures, advisory=True)
    review = progress.get("advisory_review")
    report = _checked_advisory_report(review, material, plan, originals, original)
    if progress.get("review_input_sha256") != review["input_sha256"]:
        rejected(INVALID_REPAIR, "建议审阅指纹与原稿不一致。")
    if material.get("workflow_plan"):
        from .generation_workflow_v4 import rebuild_frozen_blocks
        record = progress.get("v4_repair")
        bodies = [_body(a) for a in originals]
        if record is None or record.get("status") == "failed":
            if originals != atoms:
                rejected(INVALID_REPAIR, "V4 with no completed repairs must use the original drafts.")
            return
        if (record.get("status") != "complete" or record.get("original_sha256") != canonical_hash(bodies)
                or record.get("review_input_sha256") != review["input_sha256"]
                or record.get("ledger_sha256") != canonical_hash(record.get("ledger"))
                or rebuild_frozen_blocks(bodies, record["ledger"]) != [_body(a) for a in atoms]):
            rejected(INVALID_REPAIR, "Frozen adopted blocks do not reconstruct the stored draft.")
        return
    selection = _advisory_target(material, profile, plan, originals, report)
    repair = progress.get("advisory_repair")
    if selection is None:
        if repair is not None or originals != atoms:
            rejected(INVALID_REPAIR, "未确认修订目标时只能交付原稿。")
        return
    expected, task, original_atom, _ = selection
    if (not isinstance(repair, dict) or any(repair.get(key) != value for key, value in expected.items())
        or repair.get("status") not in {"adopted", "failed"}):
        rejected(INVALID_REPAIR, "发布缺少可核对的一次修订回执。")
    if repair["status"] == "failed":
        if originals != atoms or not isinstance(repair.get("error_code"), str):
            rejected(INVALID_REPAIR, "修订失败时只能交付原稿。")
        return
    revised = checked_repaired_atom(_body(original_atom), repair.get("payload"),
                                    task, material, expected["block_keys"], advisory=True)
    result = next(atom for atom in atoms if atom["atom_key"] == expected["atom_key"])
    if (_body(result) != revised or repair.get("result_id") != result["result_id"]
        or repair.get("result_sha256") != result["result_sha256"]):
        rejected(INVALID_REPAIR, "发布所采用的内容修订不是验证过的结果。")




def _v4_repair_fingerprint(material_hash, profile, plan, task, record):
    return canonical_hash({
        "base": atom_input_hash(material_hash, profile, plan, task),
        "repair_input": record["input_sha256"], "ledger_sha256": record["ledger_sha256"],
    })


def _v4_adopt(generator, job, attempt, material, plan, atoms, review, failures):
    """Commit at most one scoped batch; replay adopted bytes after interruption."""
    from .generation_workflow_v4 import (
        COMPARISON_POLICY, BlockPatchBatch, apply_patch_batch, checked_first_review, patch_request, rebuild_frozen_blocks,
        repair_targets, restrict_patch_evidence,
    )
    from .generation_contracts import _parse

    originals = [_body(a) for a in atoms]
    report = review.get("report")
    if report is not None:
        report = checked_first_review(report, _reviewed_bodies(originals, review))
    reviewed = (report["checked_atom_keys"] if report and review.get("sections") else ())
    targets = repair_targets(plan, originals, report, reviewed=reviewed)
    if not targets:
        return atoms
    job_id = job["job_id"]
    requests = patch_request(targets, originals, material)
    request = {"targets": requests}
    frozen = {"input_sha256": canonical_hash({"source": material["material_hash"], "request": request,
              "review": review["input_sha256"], "originals": originals}),
              "review_input_sha256": review["input_sha256"], "original_sha256": canonical_hash(originals)}
    record = generator.jobs.get(job_id)["progress"].get("v4_repair")

    def keep(value):
        generator.jobs.change(job_id, progress={"v4_repair": value})
        return value

    if record is None and material.get("comparison_policy") == COMPARISON_POLICY and len(requests) > 2:
        keep(frozen | {"status":"prepared"})
        scope, patches, calls = {}, [], []
        # One repair round: each target is assigned to exactly one bounded group.
        for offset in range(0,len(requests),2):
            group = requests[offset:offset+2]
            stage = "repair:blocks:" + str(offset//2+1)
            scope.update(restrict_patch_evidence(targets, group))
            try:
                response = generator._call(job_id,attempt,stage,generator.model.repair_blocks,{"targets":group})
                batch = _parse(BlockPatchBatch,response)
            except KnowledgeError as error:
                if not _advisory_provider_failure(error.code) and error.code != "GENERATION_INVALID_OUTPUT":
                    raise
                diagnostic = (generator.jobs.get(job_id)["progress"].get("active_call") or {}).get("diagnostic") or {}
                calls.append({"stage":stage,"state":"failed","code":error.code,
                              "classification":diagnostic.get("classification","unknown")})
                if diagnostic.get("classification") in {"balance","authentication","quota","invalid_request"}:
                    break
            else:
                allowed = {(r["atom_key"],r["block_key"]) for r in group}
                patches.extend(item for item in batch.patches if isinstance(item,dict)
                               and isinstance(item.get("atom_key"), str) and isinstance(item.get("block_key"), str)
                               and (item.get("atom_key"),item.get("block_key")) in allowed)
                calls.append({"stage":stage,"state":"received"})
        scope = restrict_patch_evidence(targets, requests)
        _, ledger = apply_patch_batch(plan,originals,material,scope,patches)
        record = keep(frozen | {"status":"decided","ledger":ledger,"ledger_sha256":canonical_hash(ledger),
                                "model_groups":calls})
    elif record is None:
        keep(frozen | {"status": "prepared"})
        try:
            response = generator._call(job_id, attempt, "repair:blocks", generator.model.repair_blocks, request)
            batch = _parse(BlockPatchBatch, response)
        except KnowledgeError as error:
            if not _advisory_provider_failure(error.code) and error.code != "GENERATION_INVALID_OUTPUT":
                raise
            keep(frozen | {"status": "failed", "error_code": error.code})
            return atoms
        scope = restrict_patch_evidence(targets, requests)
        _, ledger = apply_patch_batch(plan, originals, material, scope, batch.patches)
        record = keep(frozen | {"status": "decided", "ledger": ledger, "ledger_sha256": canonical_hash(ledger)})
    elif any(record.get(k) != value for k, value in frozen.items()):
        rejected(INVALID_REPAIR, "Frozen repair input no longer matches.")
    if record["status"] == "prepared":
        keep(frozen | {"status": "failed", "error_code": "GENERATION_REPAIR_OUTCOME_UNKNOWN"})
        return atoms
    if record["status"] == "failed":
        return atoms
    if record.get("ledger_sha256") != canonical_hash(record.get("ledger")):
        rejected(INVALID_REPAIR, "Frozen repair ledger does not match.")
    updated = rebuild_frozen_blocks(originals, record["ledger"])
    lookup = {t["atom_key"]: t for t in compiled_atoms(plan)}
    out, identities = [], {}
    for atom, body in zip(atoms, updated, strict=True):
        key = atom["atom_key"]
        if _body(atom) == body:
            out.append(atom)
            continue
        fingerprint = _v4_repair_fingerprint(material["material_hash"], job["input"]["model_profile_hash"],
                                              plan, lookup[key], record)
        generator._permit(job_id, attempt)
        stored = generator.jobs.atom(job_id, key, fingerprint)
        if stored is None:
            stored = generator.jobs.save_atom(job_id, key, fingerprint, body, "unknown")
        if _body(stored) != body:
            rejected(INVALID_REPAIR, "Stored repair does not match adopted block bytes.")
        identities[key] = {"original_result_id": atom["result_id"], "original_result_sha256": atom["result_sha256"],
                           "result_id": stored["result_id"], "result_sha256": stored["result_sha256"]}
        out.append(stored)
    if record["status"] == "complete" and record.get("atoms") != identities:
        rejected(INVALID_REPAIR, "Frozen adopted atom identities do not match.")
    keep(record | {"status": "complete", "atoms": identities})
    return out


def _best_effort_quality(generator, job, attempt, material, plan, atoms, failures):
    original = render_note(plan, atoms, material, failures=failures, advisory=True)
    review = _advisory_review(generator, job, attempt, material, plan, atoms, original)
    report = _checked_advisory_report(review, material, plan, atoms, original)
    if material.get("workflow_plan"):
        adopted = _v4_adopt(generator, job, attempt, material, plan, atoms, review, failures)
        final = original if adopted == atoms else render_note(plan, adopted, material, failures=failures, advisory=True)
        return adopted, review, final
    selection = _advisory_target(material, job["input"]["model_profile_hash"], plan, atoms, report)
    if selection is None:
        return atoms, review, render_advisory_notice(original, review, None)
    latest = generator.jobs.get(job["job_id"])
    result = _advisory_repair(generator, latest, attempt, material, selection)
    adopted = [result if atom["atom_key"] == result["atom_key"] else atom for atom in atoms]
    repaired = render_note(plan, adopted, material, failures=failures, advisory=True)
    repair = generator.jobs.get(job["job_id"])["progress"].get("advisory_repair")
    return adopted, review, render_advisory_notice(repaired, review, repair)
