"""Persist a book parent and run its confirmed child-note plans independently."""
import hashlib

from .errors import KnowledgeError
from .generation_diagnostics import RECOVERY_POLICY
from .generation_workflow_v4 import FIGURE_BINDING_POLICY
from .generation_atomic_parallel import DEFAULT_CONCURRENCY, POLICY as ATOMIC_POLICY, UNIFIED_WRITING
from .generation_book_plan import chapter_material, freeze_book_output_plan
from .generation_contracts import canonical_hash
from .generation_document_plan import document_output_preview, service_document_output_preview
from .generation_material import read_pdf_material
from .generation_planning import SECTION_PLAN_VERSION
from .note_contracts import bounded_string, require_owner
from .note_files import normalize_note_path


BOOK_PARENT = "book-parent-v1"


def blocked_chapters(job):
    """Frozen drafts cannot be filled in by replaying their existing review."""
    if job["state"] != "FAILED" or job["input"].get("kind") != BOOK_PARENT:
        return {}
    return {key: row["job_id"] for key, row in job["progress"].get("chapters", {}).items()
            if row.get("state") == "FAILED" and row.get("error_code") == "GENERATION_DRAFT_NOT_READY"
            and row.get("job_id")}


def book_progress(job):
    """Match chapter receipts to the frozen plan, including while a retry is underway."""
    plan = job["input"]["book_plan"]
    progress = job["progress"]
    results = progress.get("chapters") or (job.get("result") or {}).get("chapters", {})
    active = (progress.get("active_chapter") or {}) if job["state"] == "RUNNING" else {}
    rows = []
    for output in plan["outputs"]:
        key = output["output_id"]
        previous = results.get(key, {})
        row = {**output, "state": previous.get("state", "PENDING")}
        if active.get("output_id") == key:
            row.update(state="RUNNING")
        elif row["state"] == "COMPLETED":
            receipt = previous.get("result") or {}
            if receipt.get("note_id") and receipt.get("revision_id"):
                row.update(note_id=receipt["note_id"], revision_id=receipt["revision_id"])
        elif previous.get("error_code"):
            row["error_code"] = previous["error_code"]
        rows.append(row)
    result = {"chapters": rows, "total": len(rows), "saved": sum("note_id" in row for row in rows),
              "output_dir": job["input"]["output_dir"], "exclusions": plan["exclusions"]}
    if blocked := blocked_chapters(job):
        result["restart_blocked"] = canonical_hash(blocked)
    return result


def _get_by_key_or_none(generator, key):
    try:
        return generator.jobs.find(key)
    except KnowledgeError as exc:
        if exc.code != "GENERATION_JOB_NOT_FOUND":
            raise
        return None


def submit_book(generator, file_id, output_dir, key, preview_hash, outputs, exclusions, *,
                actor, allow_visual_cloud=False):
    require_owner(actor)
    bounded_string(file_id, "source_file_id", 36)
    bounded_string(key, "idempotency_key", 128)
    if type(allow_visual_cloud) is not bool:
        raise KnowledgeError("INVALID_INPUT", "图像外发授权须为布尔值。", 422)
    # Normalize the eventual note path through the same validation as single-note saving.
    sample = normalize_note_path(generator.service, output_dir.rstrip("/") + "/chapter-001.md")
    folder = sample.rsplit("/", 1)[0]
    if folder.rstrip("/") in {"", "."} or "/" not in sample:
        raise KnowledgeError("INVALID_INPUT", "请指定一个笔记输出文件夹。", 422)
    digest = canonical_hash({"kind": BOOK_PARENT, "file_id": file_id, "folder": folder,
                             "preview": preview_hash, "outputs": outputs, "exclusions": exclusions,
                             "allow_visual_cloud": allow_visual_cloud})
    existing = _get_by_key_or_none(generator, key)
    if existing is not None:
        if existing["request_digest"] != digest:
            raise KnowledgeError("IDEMPOTENCY_CONFLICT", "同一幂等键不能用于其他生成输入。", 409)
        return existing
    material = read_pdf_material(generator.service, file_id, actor=actor, allow_pending_visuals=True)
    generator._confirm_source(file_id)
    preview = document_output_preview(material, "book")
    if preview["preview_hash"] != preview_hash:
        preview = service_document_output_preview(generator.service, material, "book")
    plan = freeze_book_output_plan(preview, preview_hash, outputs, exclusions)
    model = generator._model()
    if getattr(model, "plan_version", None) != SECTION_PLAN_VERSION:
        raise KnowledgeError("GENERATION_MODEL_UNAVAILABLE", "书籍生成需要 Section 模型配置。", 503)
    inputs = {k: material[k] for k in ("file_id", "revision_id", "view_id", "material_hash", "title")}
    inputs.update(kind=BOOK_PARENT, document_kind="book", model_profile_hash=model.profile_hash,
                  relative_path=sample, output_dir=folder, book_plan=plan)
    if generator._uses_unified_writing(model):
        from .generation_topics import TOPIC_POLICY
        inputs["topic_policy"] = TOPIC_POLICY
        if getattr(model.client, "supports_physical_send_budget", False):
            inputs["recovery_policy"] = RECOVERY_POLICY
            inputs["grouped_figure_displays"] = True
            inputs["figure_binding_policy"] = FIGURE_BINDING_POLICY
        inputs.update(writing_policy=ATOMIC_POLICY, writing_dispatch=UNIFIED_WRITING,
                      atomic_concurrency=DEFAULT_CONCURRENCY)
    if getattr(model, "quality_version", None):
        inputs["quality_version"] = model.quality_version
    if material.get("visuals"):
        chapter_pages = [(x["start_page"], x["end_page"]) for x in plan["outputs"]]
        relevant = any(any(a <= image["page"] <= b for a, b in chapter_pages) for image in material["visuals"])
        if relevant and not allow_visual_cloud:
            raise KnowledgeError("GENERATION_VISUAL_CLOUD_NOT_ALLOWED", "书籍任务尚未授权图片外发。", 403)
        if relevant:
            inputs.update(visual_profile_hash=generator._current_visual_profile(), allow_visual_cloud=True)
    if getattr(model, "output_language", None) == "zh-CN":
        from .generation_figure_assets import POLICY
        inputs["illustration_policy"] = POLICY
        from .generation_reading_export import READER_POLICY
        inputs["reader_policy"] = READER_POLICY
    return generator.jobs.create(key, digest, inputs)


def _ensure_chapter(generator, parent_id, inputs, chapter, material, *, restart_of=None):
    output_id = chapter["output_id"]
    key = parent_id + ":" + output_id
    if restart_of:
        key += ":" + restart_of
    parent_key = hashlib.sha256(key.encode("ascii")).hexdigest()
    child_key = "book-chapter:" + parent_key
    scope = {"page_start": chapter["start_page"], "page_end": chapter["end_page"]}
    scoped = chapter_material(material, scope, chapter_title=chapter["title"])
    child = {k: scoped[k] for k in ("file_id", "revision_id", "view_id", "material_hash", "title")}
    child.update(chapter_scope=scope, document_kind="book", parent_job_id=parent_id,
                 book_plan_hash=inputs["book_plan"]["plan_hash"],
                 relative_path=normalize_note_path(generator.service, inputs["output_dir"]+"/"+output_id+".md"),
                 model_profile_hash=inputs["model_profile_hash"])
    if inputs.get("writing_dispatch") == UNIFIED_WRITING:
        child.update({k: inputs[k] for k in ("writing_policy", "writing_dispatch", "atomic_concurrency")})
        if inputs.get("topic_policy"):
            child["topic_policy"] = inputs["topic_policy"]
    if inputs.get("recovery_policy") == RECOVERY_POLICY:
        child["recovery_policy"] = RECOVERY_POLICY
        if inputs.get("grouped_figure_displays"):
            child["grouped_figure_displays"] = True
        if inputs.get("figure_binding_policy") == FIGURE_BINDING_POLICY:
            child["figure_binding_policy"] = FIGURE_BINDING_POLICY
    if inputs.get("quality_version"):
        child["quality_version"]=inputs["quality_version"]
    if scoped.get("visuals"):
        child.update(visual_profile_hash=inputs["visual_profile_hash"], allow_visual_cloud=True)
    if inputs.get("illustration_policy"):
        child["illustration_policy"] = inputs["illustration_policy"]
    if scoped.get("visuals") and child.get("writing_dispatch") == UNIFIED_WRITING:
        from .generation_figure_delivery import POLICY as MANAGED_FIGURES
        child["illustration_policy"] = MANAGED_FIGURES
    if inputs.get("reader_policy"):
        child["reader_policy"] = inputs["reader_policy"]
    return generator.jobs.create(child_key,canonical_hash(child),child)


def run_book(generator, parent):
    """Single-running parent; children use the ordinary generation lock individually."""
    job_id=parent["job_id"]
    if not generator._book_lock.acquire(blocking=False):
        raise KnowledgeError("GENERATION_BUSY", "书籍任务正在执行。", 409)
    try:
        parent=generator.jobs.get(job_id)
        if parent["state"]=="COMPLETED":
            return parent
        material=generator._material(parent)
        inputs=parent["input"]
        plan=inputs["book_plan"]
        if canonical_hash({k:v for k,v in plan.items() if k!="plan_hash"})!=plan["plan_hash"]:
            raise KnowledgeError("GENERATION_INPUT_CHANGED", "书籍计划已变化。", 409)
        generator.jobs.change(job_id,state="RUNNING",error_code=None,progress={"active_chapter": None})
        results=dict(parent["progress"].get("chapters", {}))
        for chapter in plan["outputs"]:
            if generator.stop_requested():
                break
            output_id=chapter["output_id"]
            if results.get(output_id, {}).get("state") == "COMPLETED":
                continue
            try:
                restart = parent["progress"].get("chapter_restarts", {}).get(output_id)
                child=_ensure_chapter(generator,job_id,inputs,chapter,material,restart_of=restart)
                generator.jobs.change(job_id, progress={"active_chapter": {
                    "output_id": output_id, "job_id": child["job_id"]}})
                item=generator.run(child["job_id"])
                results[output_id]={"job_id":child["job_id"],"state":item["state"],
                                    "result":item["result"],"error_code":item["error_code"]}
            except KnowledgeError as exc:
                if exc.code=="GENERATION_BUSY":
                    break
                results[output_id]={"state":"FAILED","error_code":exc.code}
            generator.jobs.change(job_id,progress={"chapters":results, "active_chapter":None})
        complete=len(results)==len(plan["outputs"]) and all(x["state"]=="COMPLETED" for x in results.values())
        return generator.jobs.change(job_id,state="COMPLETED" if complete else "FAILED",
                    error_code=None if complete else "GENERATION_BOOK_PARTIAL",
                    result={"status":"complete" if complete else "partial","chapters":results})
    except KnowledgeError as exc:
        return generator.jobs.change(job_id,state="FAILED",error_code=exc.code)
    finally:
        generator._book_lock.release()
