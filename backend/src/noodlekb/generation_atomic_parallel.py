"""Shared bounded writing scheduler and frozen Atomic outline compiler."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from copy import copy
from functools import partial
from threading import Event
from time import monotonic
from uuid import uuid4

from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .generation_diagnostics import RECOVERY_POLICY, budgeted_permit, retryable
from .generation_atomic_outline import checked_atomic_outline
from .generation_contracts import atom_input_hash, canonical_hash, checked_atom, checked_plan, rejected
from .generation_delivery import (PARTIAL_SECTION_ERROR_CODES, checked_delivery_atom, section_failure)
from .generation_pdfium import open_pdf_document
from .generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from .models import FileRevision

POLICY = "atomic-parallel-v1"
MAX_CONCURRENCY = 16
DEFAULT_CONCURRENCY = 6
UNIFIED_WRITING = "unified-writing-v1"
STOP_CODES = {"GENERATION_STOPPED", "GENERATION_INPUT_CHANGED", "GENERATION_SEND_DENIED",
              "GENERATION_CLOUD_NOT_ALLOWED", "GENERATION_PROFILE_CHANGED",
              "GENERATION_VISUAL_PROFILE_CHANGED", "GENERATION_VISUAL_CLOUD_NOT_ALLOWED",
              "SNAPSHOT_CORRUPTED"}


def read_outline(service, revision_id):
    """Read bookmark hints only from the frozen local PDF, never the live path."""
    import pypdfium2

    with Session(service.engine) as session:
        revision = session.get(FileRevision, revision_id)
        if revision is None:
            raise KnowledgeError("GENERATION_INPUT_CHANGED", "固定 PDF 修订不存在。", 409)
        data = service._snapshot_bytes(revision)
    rows = []
    try:
        with open_pdf_document(data) as pdf:
            for item in pdf.get_toc():
                dest = item.get_dest()
                if dest is not None:
                    rows.append({"title": item.get_title(), "level": item.level, "page": dest.get_index() + 1})
                if len(rows) > 1000:
                    return []
    except (pypdfium2.PdfiumError, RuntimeError, ValueError, TypeError):
        return []
    return rows


def compile_outline(outline, material):
    """Derive one compatible execution task per Atomic and reader block labels."""
    if not isinstance(outline, dict):
        rejected("GENERATION_INVALID_PLAN", "缺少冻结 Atomic 目录。")
    draft = {k: outline[k] for k in ("version", "title")}
    draft["atomics"] = [{k: a[k] for k in ("title", "question", "start_index", "shared_indices", "sections", "goal") if k in a}
                        for a in outline["atomics"]]
    checked = checked_atomic_outline(draft, material, omissions=outline["omissions"])
    if checked != outline:
        raise KnowledgeError("GENERATION_INVALID_PLAN", "冻结 Atomic 规划和来源归属不一致。", 409)
    rows, labels = [], {}
    for a in checked["atomics"]:
        key = a["atomic_key"]
        children = {f"sub-{i:02}-{canonical_hash(v)[:12]}": v for i, v in enumerate(a["sections"], 1)}
        labels[key] = children
        task = {"atom_key": key, "title": a["title"], "block_keys": list(children) or ["body"],
                "primary_unit_ids": a["primary_unit_ids"], "shared_unit_ids": a["shared_unit_ids"]}
        rows.append({"section_key": key, "title": a["title"], "question": a["question"],
                     "requires_sections": [], "tasks": [task],
                     **({"goal": a["goal"]} if "goal" in a else {})})
    if material.get("figure_binding_policy"):
        _bind_required_figures(rows)
    plan = checked_plan({"version": SECTION_PLAN_VERSION, "title": checked["title"],
                         "omissions": checked["omissions"], "sections": rows}, material)
    return plan, material | {"atomic_reader_sections": labels,
                             **({"workflow_plan": plan} if any("goal" in s for s in rows) else {}),
                             "atomic_reader_outline": [{"title": a["title"], "question": a["question"],
                                                       "sections": [s["title"] for s in a["sections"]]}
                                                      for a in checked["atomics"]]}


def _bind_required_figures(rows):
    """Follow primary evidence ownership when a planned figure got assigned elsewhere."""
    goals = {row["section_key"]:row["goal"] for row in rows if row.get("goal")}
    by_primary = {uid:row["section_key"] for row in rows for task in row["tasks"]
                  for uid in task["primary_unit_ids"]}
    by_shared = {}
    for row in rows:
        for task in row["tasks"]:
            for uid in task["shared_unit_ids"]:
                by_shared.setdefault(uid,set()).add(row["section_key"])
    assignments = {}
    for key,goal in goals.items():
        for vid in goal["required_figure_ids"]:
            owner = by_primary.get(vid)
            shared = by_shared.get(vid,set())
            if key == owner or key in shared:
                owner = key
            elif owner not in goals:
                owner = next(iter(shared)) if len(shared)==1 and shared <= goals.keys() else key
            assignments.setdefault(vid,owner)
    for row in rows:
        key = row["section_key"]
        if key in goals:
            row["goal"] = dict(goals[key],required_figure_ids=[vid for vid,owner in assignments.items() if owner==key])


def resolve_atomic_plan(generator, job, attempt, material):
    progress = job["progress"]
    outline = progress.get("atomic_outline")
    if outline is None:
        bookmarks = read_outline(generator.service, material["revision_id"])
        if material.get("source_scope"):
            scope = material["source_scope"]
            bookmarks = [row for row in bookmarks if scope["page_start"] <= row["page"] <= scope["page_end"]]
        planner = partial(generator.model.plan_atomic_outline, compact=True, source_outline=bookmarks)
        outline = generator._call(job["job_id"], attempt, "atomic-outline", planner, material)
        plan, enriched = compile_outline(outline, material)
        generator.jobs.change(job["job_id"], progress={"atomic_outline": outline, "plan": plan,
            "atomic_planner_calls": list(getattr(generator.model, "last_atomic_layout_calls", []))})
        return plan, enriched
    plan, enriched = compile_outline(outline, material)
    if progress.get("plan") != plan:
        raise KnowledgeError("GENERATION_INVALID_PLAN", "冻结 Atomic 执行任务和目录不一致。", 409)
    return plan, enriched


def run_pool(work, produce, *, workers, capacity, stopped=None, fail_fast=None):
    """Yield completed results on the coordinator thread; only it persists state."""
    pending = list(work)
    if any(weight <= 0 or weight > capacity for _, weight in pending):
        raise ValueError('Out-of-budget task in the writing queue')
    running = {}
    reserved = 0
    if workers == 1:
        try:
            for task, _ in pending:
                if stopped is not None and stopped.is_set():
                    break
                result = produce(task)
                if fail_fast and fail_fast(result) and stopped is not None:
                    stopped.set()
                yield result
        finally:
            if stopped is not None:
                stopped.set()
        return
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="noodle-atomic") as pool:
        try:
            while pending or running:
                while pending and len(running) < workers and not (stopped and stopped.is_set()):
                    available = next((i for i, (_, weight) in enumerate(pending)
                                      if reserved + weight <= capacity), None)
                    if available is None:
                        break
                    task, weight = pending.pop(available)
                    running[pool.submit(produce, task)] = weight
                    reserved += weight
                if not running:
                    break
                ready, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in ready:
                    reserved -= running.pop(future)
                    result = future.result()
                    if fail_fast and fail_fast(result) and stopped is not None:
                        stopped.set()
                    yield result
        finally:
            if stopped is not None:
                stopped.set()
            for future in running:
                future.cancel()


def write_one(model, task, material, permit):
    """Never use the shared model instance's last_call as a worker receipt."""
    worker = copy(model)
    worker.last_call = None
    receipt = {"call_id": str(uuid4()), "outcome": "unknown", "usage": "unknown"}
    started = monotonic()
    try:
        body = worker.draft(task, material, before_send=permit)
        if material.get("comparison_policy"):
            # Repeated exact IDs carry no extra claim. Keep source order; never remove an out-of-scope ID.
            blocks = body.get("blocks", [])
            allowed = set(task["evidence_ids"])
            bad = sum(len(set(b["evidence_ids"])-allowed) for b in blocks)
            repeated = sum(len(b["evidence_ids"])-len(set(b["evidence_ids"])) for b in blocks)
            if repeated and not bad:
                body = body | {"blocks":[b | {"evidence_ids":list(dict.fromkeys(b["evidence_ids"]))} for b in blocks]}
                receipt["duplicate_evidence_ids_removed"] = repeated
            if bad:
                receipt["out_of_scope_evidence_count"] = bad
        result = checked_delivery_atom(body, task, material)
    except KnowledgeError as error:
        receipt.update(error_code=error.code)
        result = None
    receipt["elapsed_seconds"] = round(monotonic() - started, 4)
    if worker.last_call is not None:
        receipt["provider"] = worker.last_call
        receipt["usage"] = worker.last_call.get("usage", "unknown")
        if worker.last_call.get("provider_failure"):
            receipt["outcome"] = "failed"
        else:
            receipt["outcome"] = "received" if result is not None else "received_invalid"
    return result, receipt


def atom_cost(model, task, material):
    estimate = model.assess_draft_budget(task, material)
    if not estimate["fits_input"] or not estimate["fits_output"]:
        rejected("GENERATION_ATOMIC_BUDGET_EXCEEDED", "某个 Atomic 超出写作预算，不自动改动阅读目录。")
    return estimate["input_reference_tokens"] + estimate["output_limit"]


def run_atomic_writing(generator, job, attempt, material, plan):
    """Schedule every job once; compatibility changes contracts, not the queue."""
    from .generation_draft_stage import resolve_draft
    from .generation_quality import BEST_EFFORT_QUALITY_VERSION

    job_id, inputs, progress = job["job_id"], job["input"], job["progress"]
    model = generator.model
    atomic = inputs.get("writing_policy") == POLICY
    unified = inputs.get("writing_dispatch") == UNIFIED_WRITING
    advisory = inputs.get("quality_version") == BEST_EFFORT_QUALITY_VERSION
    bounded = inputs.get("recovery_policy") == RECOVERY_POLICY
    partial_delivery = advisory and (unified or not atomic)
    requested = inputs.get("atomic_concurrency", 1) if atomic else 1
    workers = requested if atomic and getattr(model.client, "parallel_safe", False) is True else 1
    capacity = model.client.config.input_token_limit if atomic else 1
    contract = checked_delivery_atom if advisory else checked_atom
    saved, tasks, errors = {}, [], {}
    failures = list(progress.get("section_failures", []))
    missing = {key for row in failures for key in row["atom_keys"]}
    receipts = dict(progress.get("atomic_write_receipts", {}))
    stopped = Event()
    recover = []
    ordered = compiled_atoms(plan)

    def check_send():
        if stopped.is_set():
            raise KnowledgeError("GENERATION_STOPPED", "Writing dispatch has stopped.", 409)
        return generator._permit(job_id, attempt)

    def checkpoint():
        status = {"atomic_parallel": {"workers": workers, "capacity": capacity,
            "total": len(ordered), "completed": len(saved)}}
        if atomic:
            status["atomic_write_receipts"] = receipts
        generator.jobs.change(job_id, progress=status)

    def fail(task, code):
        key = task["atom_key"]
        if partial_delivery and code in PARTIAL_SECTION_ERROR_CODES:
            generator._permit(job_id, attempt)
            failures.append(section_failure(plan, material, task["section_key"], [key], code))
            missing.add(key)
            generator.jobs.change(job_id, progress={"section_failures": failures})
        else:
            errors[key] = code

    for task in ordered:
        key = task["atom_key"]
        if key in missing:
            continue
        fingerprint = atom_input_hash(material["material_hash"], inputs["model_profile_hash"], plan, task)
        stored = generator.jobs.atom(job_id, key, fingerprint)
        if stored is not None:
            contract({k: v for k, v in stored.items() if k not in {"result_id", "result_sha256"}},
                     task, material)
            saved[key] = stored
            continue
        if progress.get("repair") is not None or progress.get("v4_repair") is not None:
            raise KnowledgeError("GENERATION_INCOMPLETE_ATOMS",
                                 "Cannot replace original drafts referenced by a stored repair.", 409)
        try:
            weight = atom_cost(model, task, material) if atomic else 1
            if weight > capacity:
                rejected("GENERATION_ATOMIC_BUDGET_EXCEEDED", "Writing task exceeds the dispatch budget.")
        except KnowledgeError as error:
            fail(task, "GENERATION_INPUT_TOO_LONG" if unified and error.code ==
                 "GENERATION_ATOMIC_BUDGET_EXCEEDED" else error.code)
        else:
            tasks.append(((task, fingerprint), weight))

    def produce(work):
        task, fingerprint = work
        if atomic:
            permit = budgeted_permit(check_send, generator.jobs, job_id, attempt, "atom:" + fingerprint) if bounded else check_send
            body, receipt = write_one(model, task, material, permit)
            # The second workflow round runs on the coordinator below, before first review freezes.
        else:
            try:
                legacy = generator._deliverable_draft if advisory else partial(resolve_draft, generator)
                body, usage = legacy(job_id, attempt, material, task, fingerprint)
            except KnowledgeError as error:
                body, receipt = None, {"error_code": error.code, "usage": "unknown"}
            else:
                receipt = {"usage": usage}
        return task, fingerprint, body, receipt

    def must_stop(result):
        code = result[3].get("error_code")
        return code is not None and (code in STOP_CODES or (not atomic and not partial_delivery)
                                    or ((unified or not atomic) and code not in PARTIAL_SECTION_ERROR_CODES))

    workers = min(workers, max(1, len(tasks)))
    checkpoint()
    with closing(run_pool(tasks, produce, workers=workers, capacity=capacity, stopped=stopped,
                          fail_fast=must_stop)) as finished:
        for task, fingerprint, body, receipt in finished:
            key = task["atom_key"]
            if atomic:
                receipts[key] = [*receipts.get(key, []), receipt | {"attempt_id": attempt}]
            if body is None:
                if (bounded and not progress.get("advisory_review")
                        and (retryable((receipt.get("provider") or {}).get("provider_failure"))
                             or receipt.get("outcome") == "received_invalid" and
                                receipt.get("error_code") == "GENERATION_INVALID_EVIDENCE")):
                    recover.append((task, fingerprint))
                else:
                    fail(task, receipt.get("error_code", "GENERATION_INVALID_OUTPUT"))
            else:
                generator._permit(job_id, attempt)
                guard = {"attempt_id": attempt} if unified else {}
                saved[key] = generator.jobs.save_atom(job_id, key, fingerprint, body, receipt["usage"], **guard)
            checkpoint()
            if body is not None:
                generator._after_atom(job_id, key)
            if errors and must_stop((task, fingerprint, body, receipt)):
                break
    if errors:
        code = next((v for v in errors.values() if v in STOP_CODES), next(iter(errors.values())))
        raise KnowledgeError(code, "Writing stopped; matching checkpoints remain available.", 409)
    for task, fingerprint in recover:
        key = task["atom_key"]
        def permit_recovery():
            return generator._permit(job_id, attempt)
        permit = budgeted_permit(permit_recovery, generator.jobs, job_id, attempt, "atom:" + fingerprint, recovery=True)
        body, receipt = write_one(model, task, material, permit)
        receipts[key].append(receipt | {"attempt_id": attempt, "recovery": True})
        if body is None:
            fail(task, receipt.get("error_code", "GENERATION_INVALID_OUTPUT"))
            if errors:
                checkpoint()
                raise KnowledgeError(errors[key], "Local recovery stopped.", 409)
        else:
            generator._permit(job_id, attempt)
            saved[key] = generator.jobs.save_atom(job_id, key, fingerprint, body, receipt["usage"], attempt_id=attempt)
        checkpoint()
    return [saved[t["atom_key"]] for t in ordered if t["atom_key"] not in missing]
