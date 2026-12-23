"""One full-lecture vertical slice over G1 material and G3-A publication."""
import hashlib
import threading
from copy import copy
from uuid import uuid4

from sqlalchemy.orm import Session

from .access import OWNER, AccessService
from .errors import KnowledgeError
from .answers import AnswerError
from .provider_http import public_error_message
from .generation_visuals import prepare_visual_material, visual_profile, vision_for_profile
from .generation_quality import finalize_quality, BEST_EFFORT_QUALITY_VERSION
from .generation_delivery import checked_delivery_atom
from .generation_plan_stage import resolve_plan
from .generation_contracts import canonical_hash
from .generation_jobs import GenerationJobs
from .generation_topics import TOPIC_POLICY, topic_progress
from .generation_diagnostics import CLOSEOUT_DELIVERY_POLICY, RECOVERY_POLICY, outcome_projection, provider_diagnostic
from .generation_workflow_v4 import (COMPARISON_POLICY, FIGURE_BINDING_POLICY, LECTURE_FIGURE_POLICY,
                                     SHARED_FIGURE_POLICY)
from .generation_candidate import RENDER_POLICY, candidate_bytes
from .generation_policy import require_current_generation
from .generation_planning import SECTION_PLAN_VERSION, SECTION_RENDER_POLICY
from .generation_material import (damaged_formula_pages, damaged_text_pages, read_pdf_material,
                                  with_formula_checks, with_native_text_hints, with_text_checks)
from .generation_document_plan import document_output_preview, service_document_output_preview
from .generation_book_plan import chapter_material
from .generation_book_runner import BOOK_PARENT, blocked_chapters, run_book
from .generation_render import mark_factual_uncertainty
from .generation_illustrations import attach_illustrations, ILLUSTRATION_POLICY
from .generation_figure_assets import POLICY as FIGURE_POLICY, SUPPORTED_POLICIES, freeze_assets
from .generation_figure_delivery import POLICY as MANAGED_FIGURES, stage_managed_assets
from .generation_managed_figures import (prepare_managed_note, replay_managed, figure_result,
                                         public_inspection, inspection_bytes, reconcile_inventory, body_issues)
from .generation_reading_export import apply_reader_policy, CLEAN_READER_POLICY, READER_POLICY
from .models import SourceFile
from .generation_atomic_parallel import (POLICY as ATOMIC_POLICY, DEFAULT_CONCURRENCY, MAX_CONCURRENCY,
                                         UNIFIED_WRITING, resolve_atomic_plan, run_atomic_writing)
from .note_contracts import bounded_string, require_owner
from .note_files import normalize_note_path
from .notes import NoteService
import re

_INTERNAL_GAP_PREFIX = re.compile(r"^[a-z0-9_-]+/(?:body|sub-\d+-[a-f0-9]+)\s*[:：]\s*", re.I)


def _collect_reported_gaps(plan, atoms):
    titles = {task["atom_key"]: section.get("title") or task.get("title") or task["atom_key"]
              for section in plan.get("sections", ()) for task in section.get("tasks", ())}
    collected = []
    for atom in atoms:
        key = atom.get("atom_key", "")
        for raw in atom.get("gaps") or ():
            if not isinstance(raw, str) or not raw.strip() or raw.startswith("fallback_block:"):
                continue
            clean = _INTERNAL_GAP_PREFIX.sub("", raw.strip()).strip()
            if clean:
                collected.append({"atom_key": key, "section_title": titles.get(key, key), "text": clean})
    return collected


class GenerationService:
    def __init__(self, service, model=None, *, vision_client=None, allow_vision_cloud=False, pdf_parser=None,
                 vision_concurrency=2, default_delivery_policy=None):
        self.service, self.model = service, model
        if type(vision_concurrency) is not int or not 1 <= vision_concurrency <= 4:
            raise ValueError("vision_concurrency must be between 1 and 4")
        if default_delivery_policy not in (None, CLOSEOUT_DELIVERY_POLICY):
            raise ValueError("default_delivery_policy must be None or 'graceful-closeout-v1'")
        self.vision_concurrency = vision_concurrency
        self.default_delivery_policy = default_delivery_policy
        self.pdf_parser = pdf_parser
        self.vision_client, self.allow_vision_cloud = vision_client, allow_vision_cloud
        self.jobs, self.notes = GenerationJobs(service), NoteService(service)
        # All adapters in this single daemon share one bounded consumer.
        if not hasattr(service, "_generation_lock"):
            service._generation_lock = threading.Lock()
        self._run_lock = service._generation_lock
        if not hasattr(service, "_generation_book_lock"):
            service._generation_book_lock = threading.Lock()
        self._book_lock = service._generation_book_lock
        self.stop_requested = lambda: False
        self.service.generation_profile = self._current_profile
        self.service.generation_legacy_frozen_profile = self._legacy_frozen_profile
        self.service.generation_visual_profile = self._current_visual_profile

    def _model(self):
        if self.model is None:
            raise KnowledgeError("GENERATION_MODEL_UNAVAILABLE", "未配置笔记生成模型。", 503)
        if getattr(self.model, "requires_cloud", True) and not self.service.allow_generation_cloud:
            raise KnowledgeError("GENERATION_CLOUD_NOT_ALLOWED", "未允许笔记生成服务外发。", 403)
        return self.model

    @staticmethod
    def _uses_unified_writing(model):
        return (getattr(model, "workflow_v4", False) is True
                and model.plan_version == SECTION_PLAN_VERSION
                and model.quality_version == BEST_EFFORT_QUALITY_VERSION)

    def _current_profile(self):
        if self.stop_requested():
            raise KnowledgeError("GENERATION_STOPPED", "生成正在停止，不能继续发布。", 503)
        return self._model().profile_hash

    def _legacy_frozen_profile(self):
        model = self._model()
        if not self._uses_unified_writing(model):
            return None
        legacy = copy(model)
        legacy.workflow_v4 = False
        return legacy.profile_hash

    def _current_visual_profile(self, expected=None):
        if self.vision_client is None:
            raise KnowledgeError("GENERATION_VISION_UNAVAILABLE", "未配置图像理解模型。", 503)
        if not self.allow_vision_cloud:
            raise KnowledgeError("GENERATION_VISUAL_CLOUD_NOT_ALLOWED", "未允许图像理解外发。", 403)
        return visual_profile(vision_for_profile(self.vision_client, expected))

    def submit_pdf(self, file_id, relative_path, idempotency_key, *, actor=OWNER, allow_visual_cloud=False,
                   verification_pages=None, document_kind=None, preview_hash=None, atomic_concurrency=None,
                   delivery_policy=None, expected_source=None):
        require_owner(actor)
        bounded_string(file_id, "source_file_id", 36)
        bounded_string(idempotency_key, "idempotency_key", 128)
        relative_path = normalize_note_path(self.service, relative_path)
        if type(allow_visual_cloud) is not bool:
            raise KnowledgeError("INVALID_INPUT", "图像外发授权须为布尔值。", 422)
        if delivery_policy is None:
            delivery_policy = self.default_delivery_policy
        if delivery_policy not in (None, CLOSEOUT_DELIVERY_POLICY):
            raise KnowledgeError("GENERATION_PROFILE_INVALID", "未知笔记交付策略。", 422)
        request = {"file_id": file_id, "relative_path": relative_path, "kind": "lecture-v1"}
        if delivery_policy is not None:
            request["delivery_policy"] = delivery_policy
        if verification_pages is not None and (not isinstance(verification_pages, list)
                or any(type(page) is not int for page in verification_pages)
                or len(set(verification_pages)) != len(verification_pages) or len(verification_pages) > 32):
            raise KnowledgeError("GENERATION_VISUAL_PAGE_INVALID", "补充核对页必须是无重复的物理页列表，最多32页。", 422)
        if document_kind is not None or preview_hash is not None:
            if (document_kind not in {"auto", "lecture", "paper"} or not isinstance(preview_hash, str)
                    or len(preview_hash) != 64 or any(c not in "0123456789abcdef" for c in preview_hash)):
                raise KnowledgeError("GENERATION_PREVIEW_REQUIRED", "生成前须确认当前 PDF 的输出预览。", 422)
            request.update(document_kind=document_kind, preview_hash=preview_hash)
        if verification_pages:
            request["verification_pages"] = sorted(verification_pages)
        if allow_visual_cloud:
            request["allow_visual_cloud"] = True
        if atomic_concurrency is not None:
            if type(atomic_concurrency) is not int or not 1 <= atomic_concurrency <= MAX_CONCURRENCY:
                raise KnowledgeError("GENERATION_PROFILE_INVALID", "Atomic 并发数须为 1 到 16 的整数。", 422)
            request.update(writing_policy=ATOMIC_POLICY, atomic_concurrency=atomic_concurrency)
        digest = canonical_hash(request)
        try:
            existing = self.jobs.find(idempotency_key)
        except KnowledgeError as error:
            if error.code != "GENERATION_JOB_NOT_FOUND":
                raise
        else:
            if existing["request_digest"] != digest:
                raise KnowledgeError("IDEMPOTENCY_CONFLICT", "同一幂等键不能用于其他生成输入。", 409)
            return existing
        model = self._model()
        material = read_pdf_material(self.service, file_id, allow_pending_visuals=True, verification_pages=verification_pages)
        self._confirm_source(file_id)
        if expected_source is not None:
            if any(material[k] != expected_source[k] for k in ("file_id", "revision_id", "view_id")):
                raise KnowledgeError("GENERATION_PREVIEW_CHANGED", "对话选定的 PDF 已变化，请重新选择。", 409)
            self.notes.check_new_target(relative_path)
        selected_kind = None
        if preview_hash is not None:
            # Preview always binds the original parse; optional verification
            # pages are separate generation input and do not alter its hash.
            preview_material = (read_pdf_material(self.service, file_id, actor=actor, allow_pending_visuals=True)
                                if verification_pages else material)
            if any(preview_material[k] != material[k] for k in ("revision_id", "view_id")):
                raise KnowledgeError("GENERATION_PREVIEW_CHANGED", "预览与生成的 PDF 版本不一致。", 409)
            preview = document_output_preview(preview_material, document_kind)
            if preview["preview_hash"] != preview_hash:
                preview = service_document_output_preview(self.service, preview_material, document_kind)
            if preview["preview_hash"] != preview_hash:
                raise KnowledgeError("GENERATION_PREVIEW_CHANGED", "预览已失效，请重新读取并确认。", 409)
            selected_kind = preview["document_kind"]
            if preview["state"] != "PLANNED" or selected_kind not in {"lecture", "paper"}:
                raise KnowledgeError("GENERATION_PREVIEW_UNRESOLVED", "文档类型或输出范围尚未确认，或不支持单篇生成。", 409)
            if selected_kind == "paper" and getattr(model, "plan_version", None) != SECTION_PLAN_VERSION:
                raise KnowledgeError("GENERATION_MODEL_UNAVAILABLE", "论文生成需要 Section 模型配置。", 503)
        # The preview still binds the original parse. Only a new, authorized request may
        # add page checks. Resume and publication replay the frozen selection.
        checks = {}
        if self._uses_unified_writing(model) and delivery_policy == CLOSEOUT_DELIVERY_POLICY:
            risks = damaged_formula_pages(material)
            if risks:
                checks["formula_risk_pages"] = risks
                if (allow_visual_cloud and self.allow_vision_cloud and self.vision_client is not None
                        and verification_pages is None):
                    checks["formula_check_pages"] = risks[:32]
                    material = with_formula_checks(material, checks["formula_check_pages"])
            if (selected_kind == "lecture" and allow_visual_cloud and self.allow_vision_cloud
                    and self.vision_client is not None and not verification_pages):
                pages = damaged_text_pages(material)
                if pages:
                    checks["text_check_pages"] = pages[:16]
                    material = with_text_checks(material, checks["text_check_pages"])
        inputs = {k: material[k] for k in ("file_id", "revision_id", "view_id", "material_hash", "title")}
        inputs.update(checks)
        if selected_kind:
            inputs.update(document_kind=selected_kind, document_preview_hash=preview_hash)
        inputs.update(relative_path=relative_path, model_profile_hash=model.profile_hash)
        if verification_pages:
            inputs["verification_pages"] = sorted(verification_pages)
        if material.get("visuals"):
            if not allow_visual_cloud:
                raise KnowledgeError("GENERATION_VISUAL_CLOUD_NOT_ALLOWED", "本次任务尚未允许向视觉模型发送原文页图。", 403)
            inputs.update(visual_profile_hash=self._current_visual_profile(), allow_visual_cloud=True)
        if atomic_concurrency is not None:
            if (getattr(model, "quality_version", None) != BEST_EFFORT_QUALITY_VERSION
                    or getattr(model, "plan_version", None) != SECTION_PLAN_VERSION
                    or not callable(getattr(model, "plan_atomic_outline", None))):
                raise KnowledgeError("GENERATION_PROFILE_INVALID", "Atomic 并发需要兼容的 Section 生成模型。", 422)
            inputs.update(writing_policy=ATOMIC_POLICY, atomic_concurrency=atomic_concurrency)
        if self._uses_unified_writing(model):
            inputs["topic_policy"] = TOPIC_POLICY
            if getattr(model.client, "supports_physical_send_budget", False):
                inputs["recovery_policy"] = RECOVERY_POLICY
                inputs["grouped_figure_displays"] = True
                inputs["figure_binding_policy"] = FIGURE_BINDING_POLICY
                if selected_kind == "lecture" and material.get("visuals"):
                    inputs["lecture_figure_policy"] = LECTURE_FIGURE_POLICY
                    inputs["figure_crop_policy"] = "fixed-page-region-v1"
                    inputs["source_figure_descriptions"] = True
            inputs.update(writing_policy=ATOMIC_POLICY, writing_dispatch=UNIFIED_WRITING,
                          atomic_concurrency=atomic_concurrency if atomic_concurrency is not None
                          else DEFAULT_CONCURRENCY)
        if getattr(model, "quality_version", None):
            inputs["quality_version"] = model.quality_version
        if getattr(model, "output_language", None) == "zh-CN":
            inputs["illustration_policy"] = (FIGURE_POLICY if getattr(model, "plan_version", None) == SECTION_PLAN_VERSION
                                             else ILLUSTRATION_POLICY)
            inputs["reader_policy"] = READER_POLICY
        if self._uses_unified_writing(model) and (material.get("visuals") or selected_kind == "paper"):
            inputs["illustration_policy"] = MANAGED_FIGURES
        if delivery_policy == CLOSEOUT_DELIVERY_POLICY:
            inputs["delivery_policy"] = CLOSEOUT_DELIVERY_POLICY
            inputs["clean_reading_labels"] = True
            inputs["retain_readable_sections"] = True
            if self._uses_unified_writing(model):
                inputs["preserve_planned_blocks"] = True
                if inputs.get("figure_binding_policy") and material.get("visuals"):
                    inputs["figure_binding_policy"] = SHARED_FIGURE_POLICY
                    if selected_kind in ("lecture", "paper"):
                        inputs["plan_illustrations"] = True
                        inputs["reuse_figure_readings"] = True
            inputs["reader_policy"] = CLEAN_READER_POLICY
            inputs["grouped_figure_displays"] = True
            if material.get("visuals"):
                inputs["figure_crop_policy"] = "fixed-page-region-v1"
                inputs["source_figure_descriptions"] = True
                inputs["illustration_policy"] = MANAGED_FIGURES
            elif selected_kind == "paper":
                inputs["illustration_policy"] = MANAGED_FIGURES
        return self.jobs.create(idempotency_key, digest, inputs)

    def get_job(self, job_id, *, actor=OWNER):
        require_owner(actor)
        job = self.jobs.get(job_id)
        return job | {"diagnostics": outcome_projection(job)}

    def read_blocked_draft(self, job_id, *, actor=OWNER):
        require_owner(actor)
        job = self.jobs.get(job_id)
        draft = job["progress"].get("blocked_draft")
        if not draft:
            raise KnowledgeError("GENERATION_DRAFT_NOT_FOUND", "没有可预览的未完成草稿。", 404)
        self._material(job)
        return candidate_bytes(self.service, draft)

    def find_job(self, idempotency_key, *, actor=OWNER):
        require_owner(actor)
        job = self.jobs.find(idempotency_key)
        return job | {"diagnostics": outcome_projection(job)}

    def resume(self, job_id, *, actor=OWNER, restart_blocked=None):
        require_owner(actor)
        if not self._run_lock.acquire(blocking=False):
            raise KnowledgeError("GENERATION_BUSY", "生成任务正在执行。", 409)
        try:
            job = self.jobs.get(job_id)
            if str(job["input"].get("kind", "")).startswith("host-"):
                raise KnowledgeError("HOST_PROBE_ONLY", "宿主任务通过租约续接。", 409)
            if job["state"] == "COMPLETED":
                return job
            # A completed G3-A receipt remains authoritative even after source drift.
            if job["input"].get("kind") == BOOK_PARENT and self._book_lock.locked():
                raise KnowledgeError("GENERATION_BUSY", "书籍任务正在执行。", 409)
            if self._recover_receipt(job):
                return self.jobs.get(job_id)
            self._material(job)
            blocked = blocked_chapters(job)
            progress = None
            if blocked or restart_blocked is not None:
                if not blocked or restart_blocked != canonical_hash(blocked):
                    raise KnowledgeError("GENERATION_RESTART_REQUIRED",
                                         "请刷新任务，核对草稿受阻的章节后再重新生成。", 409)
                # Record the explicit new attempt before the worker runs. Restarts after
                # interruption reuse that child, including its send budget and receipt.
                progress = {"chapter_restarts": job["progress"].get("chapter_restarts", {}) | blocked}
            return self.jobs.change(job_id, state="QUEUED", error_code=None, progress=progress)
        finally:
            self._run_lock.release()

    def _confirm_source(self, file_id):
        with Session(self.service.engine) as session:
            source = session.get(SourceFile, file_id)
            if source is None:
                raise KnowledgeError("GENERATION_INPUT_CHANGED", "固定原文已变化。", 409)
            AccessService(self.service, "")._confirm_source(session, source)

    def _material(self, job):
        self._confirm_source(job["input"]["file_id"])
        material = read_pdf_material(self.service, job["input"]["file_id"],
                                     allow_pending_visuals=bool(job["input"].get("visual_profile_hash")
                                                                or job["input"].get("chapter_scope")
                                                                or job["input"].get("kind") == BOOK_PARENT),
                                     verification_pages=job["input"].get("verification_pages"))
        material = with_formula_checks(material, job["input"].get("formula_check_pages"))
        material = with_text_checks(material, job["input"].get("text_check_pages"))
        if job["input"].get("chapter_scope") is not None:
            material = chapter_material(material, job["input"]["chapter_scope"], chapter_title=job["input"]["title"])
        if any(material[k] != job["input"][k] for k in ("revision_id", "view_id", "material_hash")):
            raise KnowledgeError("GENERATION_INPUT_CHANGED", "原文或解析视图已变化，不能续用旧任务。", 409)
        require_current_generation(self.service, job["input"],
                                   frozen_candidate=job["progress"].get("candidate") is not None)
        return material

    def _permit(self, job_id, attempt_id):
        if self.stop_requested():
            raise KnowledgeError("GENERATION_STOPPED", "生成正在停止，已完成产物保留供续跑。", 503)
        job = self.jobs.get(job_id)
        if job["state"] != "RUNNING" or job["progress"].get("attempt_id") != attempt_id:
            raise KnowledgeError("GENERATION_STOPPED", "生成执行已停止。", 409)
        self._material(job)
        return True

    def _call(self, job_id, attempt_id, stage, function, *args):
        call = {"call_id": str(uuid4()), "attempt_id": attempt_id, "stage": stage,
                "outcome": "unknown", "usage": "unknown"}
        self.jobs.change(job_id, progress={"active_call": call, "last_call": None})
        owner = getattr(function, "__self__", self.model)
        previous_metadata = getattr(owner, "last_call", None)

        def permit():
            nonlocal previous_metadata, call
            self._permit(job_id, attempt_id)
            # Archive every rejected proposal before the next billable attempt.
            metadata = getattr(owner, "last_call", None)
            if (stage == "atomic-outline" and metadata is not previous_metadata
                    and isinstance(metadata, dict) and "planner_failure" in metadata):
                failure = metadata["planner_failure"]
                call.update(outcome="received_invalid", usage=metadata.get("usage", "unknown"),
                            error_code=failure["code"], validation_failure=failure["issue"])
                self.jobs.change(job_id, progress={"active_call": call, "last_call": metadata})
                previous_metadata = metadata
                call = dict(call_id=str(uuid4()), attempt_id=attempt_id, stage=stage,
                            outcome="unknown", usage="unknown", recovery=True)
                self.jobs.change(job_id, progress={"active_call": call, "last_call": None})
            return True

        try:
            result = function(*args, before_send=permit)
        except AnswerError as error:
            call.update(outcome="failed", error_code="GENERATION_" + error.code.upper(), diagnostic=provider_diagnostic(error))
            self._permit(job_id, attempt_id)
            self.jobs.change(job_id, progress={"active_call":call})
            raise KnowledgeError(call["error_code"], public_error_message(error, "图像理解"), 502) from None
        except KnowledgeError as error:
            # The provider may have returned a real, billable result that the
            # model adapter rejected locally. Keep safe counts, never raw body.
            metadata = getattr(owner, "last_call", None)
            if (metadata is not previous_metadata and isinstance(metadata, dict)
                    and ("planner_failure" in metadata or "provider_failure" in metadata)):
                self._permit(job_id, attempt_id)
                call.update(outcome="failed" if metadata.get("provider_failure") else "received_invalid",
                            diagnostic=metadata.get("provider_failure"), usage=metadata.get("usage", "unknown"),
                            error_code=error.code)
                if stage == "atomic-outline" and "planner_failure" in metadata:
                    call["validation_failure"] = metadata["planner_failure"]["issue"]
                self.jobs.change(job_id, progress={"active_call":call, "last_call":metadata})
            raise
        self._permit(job_id, attempt_id)
        metadata = getattr(owner, "last_call", None)
        if metadata is previous_metadata:
            metadata = None  # Unknown adapters must not reuse another call's usage.
        call.update(outcome="received", usage=(metadata or {}).get("usage", "unknown"))
        self.jobs.change(job_id, progress={"active_call": call, "last_call": metadata})
        return result

    def run(self, job_id):
        initial = self.jobs.get(job_id)
        if str(initial["input"].get("kind", "")).startswith("host-"):
            raise KnowledgeError("HOST_PROBE_ONLY", "宿主任务不允许内置 Worker 执行。", 409)
        if initial["input"].get("kind") == BOOK_PARENT:
            return run_book(self, initial)
        # No provider work is done while holding FileService's write lock/transaction.
        if not self._run_lock.acquire(blocking=False):
            raise KnowledgeError("GENERATION_BUSY", "生成执行器忙碌。", 409)
        try:
            job = self.jobs.get(job_id)
            if job["state"] == "COMPLETED" or self._recover_receipt(job):
                return self.jobs.get(job_id)
            attempt = str(uuid4())
            self.jobs.change(job_id, state="RUNNING", error_code=None, timed_stage="source",
                             progress={"attempt_id": attempt, "active_call": None, "last_call": None})
            try:
                return self._execute(self.jobs.get(job_id), attempt)
            except KnowledgeError as error:
                return self.jobs.change(job_id, state="FAILED", error_code=error.code)
            except Exception:
                # Retrying can repeat an unknown provider call, never a checked Atom.
                self.jobs.change(job_id, state="FAILED", error_code="GENERATION_EXECUTION_UNKNOWN")
                raise
        finally:
            self._run_lock.release()

    def _execute(self, job, attempt):
        job_id = job["job_id"]
        base = self._material(job)
        if base.get("visuals"):
            self.jobs.change(job_id, timed_stage="visual")
        material = prepare_visual_material(self, job, attempt, base)
        job = self.jobs.get(job_id)
        if job["progress"].get("candidate") is not None:
            return self._publish_candidate(job, attempt, material)
        if job["input"].get("recovery_policy") == RECOVERY_POLICY:
            material = material | {"comparison_policy": COMPARISON_POLICY}
        if job["input"].get("figure_binding_policy") in (FIGURE_BINDING_POLICY, SHARED_FIGURE_POLICY):
            material = material | {"figure_binding_policy": job["input"]["figure_binding_policy"]}
        if job["input"].get("lecture_figure_policy") == LECTURE_FIGURE_POLICY:
            material = material | {"lecture_figure_policy": LECTURE_FIGURE_POLICY}
            if job["input"].get("plan_illustrations"):
                from .generation_vision_material import prose_pages
                material["prose_pages"] = sorted(prose_pages(base))
        # Type-specific prompting is not a new PDF evidence identity.
        if job["input"].get("document_kind") == "paper":
            material = material | {"document_kind": "paper"}
        retain = bool(job["input"].get("retain_readable_sections") and not job["input"].get("chapter_scope"))
        if retain:
            material = material | {"retain_readable_sections": True}
            if job["input"].get("preserve_planned_blocks"):
                material = material | {"preserve_planned_blocks": True}
        if job["input"].get("illustration_policy") in (*SUPPORTED_POLICIES, MANAGED_FIGURES):
            material = material | {"paragraph_figures": bool(material.get("visuals"))}
        self.jobs.change(job_id, timed_stage="plan")
        if job["input"].get("writing_policy") == ATOMIC_POLICY:
            plan, material = resolve_atomic_plan(self, job, attempt, material)
            if job["input"].get("plan_illustrations") and not job["progress"].get("effective_material_hash"):
                self.jobs.change(job_id, timed_stage="visual")
                final = prepare_visual_material(self, self.jobs.get(job_id), attempt, base)
                # Placement hints can change, but never the evidence addresses
                # or their order after chapter boundaries have been compiled.
                if [u["unit_id"] for u in final["units"]] != [u["unit_id"] for u in material["units"]]:
                    raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "配图核对改变了已规划的证据范围。", 409)
                material = material | final
        else:
            plan = resolve_plan(self, job, attempt, material)
        self.jobs.change(job_id, timed_stage="writing")
        if material.get("preserve_planned_blocks"):
            material = with_native_text_hints(self.service, material)
        if job["input"].get("reuse_figure_readings"):
            from .generation_material import figure_readings
            material = material | {"figure_readings": figure_readings(material)}
        atoms = run_atomic_writing(self, self.jobs.get(job_id), attempt, material, plan)
        if job["input"].get("chapter_scope") and not atoms:
            # Partial delivery can preserve valid sections alongside a gap.
            # A chapter made entirely of placeholders is never a saved output.
            failures = self.jobs.get(job_id)["progress"].get("section_failures") or []
            code = failures[0]["error_code"] if failures else "GENERATION_DRAFT_NOT_READY"
            raise KnowledgeError(code, "本章没有通过校验的正文，未保存笔记。", 422)
        self.jobs.change(job_id, timed_stage="review")
        atoms, review, rendered = finalize_quality(self, job, attempt, material, plan, atoms)
        progress = self.jobs.get(job_id)["progress"]
        reported_gaps = _collect_reported_gaps(plan, atoms)
        if reported_gaps != (progress.get("reported_gaps") or []):
            progress = self.jobs.change(job_id, progress={"reported_gaps": reported_gaps})["progress"]
        closeout = job["input"].get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY
        unresolved_body = body_issues({"review": review.get("report") or {}, "repair": progress.get("v4_repair") or {}})
        if retain:
            rendered = mark_factual_uncertainty(rendered, unresolved_body)
        failures = progress.get("section_failures") or []
        # Never turn an authorization, transport or policy refusal into a
        # successful partial publication. An internal draft error can keep
        # its original source excerpt when other chapters are readable.
        recoverable = {"GENERATION_INVALID_EVIDENCE", "GENERATION_INVALID_OUTPUT",
                       "GENERATION_ATOM_MISMATCH", "GENERATION_INPUT_TOO_LONG",
                       "GENERATION_ANSWER_INVALID_RESPONSE"}
        refusals = {key for key, calls in (progress.get("atomic_write_receipts") or {}).items()
                    if any(((call.get("provider") or {}).get("provider_failure") or {}).get("response_issue")
                           == "refusal" for call in calls)}
        partial = retain and all(row["error_code"] in recoverable and not refusals.intersection(row["atom_keys"])
                                 for row in failures)
        hard_body_block = (not atoms or (failures and not partial and not job["input"].get("chapter_scope"))
                           or (not retain and any(item.get("reason") == "factual_error" for item in unresolved_body)))
        legacy_body_block = (not closeout and (progress.get("section_failures") or review.get("status") != "received"
                                               or not review.get("report") or unresolved_body))
        if (job["input"].get("recovery_policy") == RECOVERY_POLICY or closeout) and (
                (closeout and hard_body_block) or legacy_body_block):
            blocked_draft = None
            if atoms:
                text = apply_reader_policy(rendered, job["input"])["markdown"].encode("utf-8")
                digest = hashlib.sha256(text).hexdigest()
                self._permit(job_id, attempt)
                blocked_draft = {"sha256": digest, "snapshot_ref": self.service._save_snapshot(text, digest),
                                 "byte_size": len(text)}
            return self.jobs.change(job_id, state="FAILED", error_code="GENERATION_DRAFT_NOT_READY",
                progress={"blocked_draft": blocked_draft},
                result={"generation_state": "draft" if blocked_draft else "incomplete", "save_state": "blocked",
                        "stage": "review", "draft_available": blocked_draft is not None})
        self.jobs.change(job_id, timed_stage="figures")
        if job["input"].get("illustration_policy") in SUPPORTED_POLICIES and "illustration_assets" not in progress:
            self._permit(job_id, attempt)
            assets = freeze_assets(self.service, self.pdf_parser, progress, rendered, material, atoms,
                                   policy=job["input"]["illustration_policy"])
            self._permit(job_id, attempt)
            self.jobs.change(job_id, progress={"illustration_assets": assets})
            progress = self.jobs.get(job_id)["progress"]
        if job["input"].get("illustration_policy") == MANAGED_FIGURES:
            target = job["input"]["relative_path"]
            if not progress.get("managed_preparation"):
                self._permit(job_id, attempt)
                record = prepare_managed_note(self.service, self.pdf_parser, rendered, job["input"],
                                              plan, atoms, material, job_id=job_id, target=target)
                known = [item for item in unresolved_body if not closeout]
                if not closeout:
                    known += [{"id": key, "reason":"MISSING_DRAFT"} for row in progress.get("section_failures",[])
                              for key in row["atom_keys"]]
                record["blockers"] += [row|{"required":True,"kind":"text"} for row in known]
                self._permit(job_id, attempt)
                progress = self.jobs.change(job_id, progress={"managed_preparation":record})["progress"]
            if not progress.get("managed_delivery"):
                record = progress["managed_preparation"]
                if record["blockers"] or (not closeout and record["prepared"]["prepared"]["figures"]):
                    return self.jobs.change(job_id, state="FAILED",error_code="FIGURE_REVIEW_REQUIRED",
                      result={"generation_state":"draft","save_state":"blocked","stage":"figures",
                              "unresolved":record["blockers"]})
                prep = record["prepared"]
                verdicts = ([{"id": row["id"], "accepted": True} for row in prep["prepared"]["figures"]]
                            if closeout else [])
                value = figure_result(record, {"review_sha256":prep["review_sha256"],
                    "prepared_sha256":prep["prepared"]["prepared_sha256"], "verdicts":verdicts})
                progress = self.jobs.change(job_id, progress={"managed_delivery":value["delivery"]})["progress"]
            delivery = progress["managed_delivery"]
            self._permit(job_id,attempt)
            if not progress.get("managed_staged"):
                stage_managed_assets(self.service, delivery)
                self.jobs.change(job_id, progress={"managed_staged":True})
            rendered = replay_managed(self.service, rendered, job["input"],delivery,target=target,material=material)
        else:
            rendered = attach_illustrations(self.service, job["input"], progress, rendered, material, atoms)
            rendered = apply_reader_policy(rendered, job["input"])
        data = rendered["markdown"].encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        reference = self.service._save_snapshot(data, sha)
        proposals = progress.get("topic_proposals", review.get("topic_proposals"))
        topics = topic_progress(proposals, plan, atoms, rendered, progress.get("v4_repair"))
        job = self.jobs.change(job_id, progress=topics | {"candidate": {"sha256": sha, "snapshot_ref": reference,
            "manifest": rendered["manifest"], "source_scope": rendered["source_scope"],
            "byte_size": len(data), "render_policy": (SECTION_RENDER_POLICY
                if plan.get("version") == SECTION_PLAN_VERSION else RENDER_POLICY)}})
        return self._publish_candidate(job, attempt, material)

    def _figure_record(self, job_id, actor):
        require_owner(actor)
        job = self.jobs.get(job_id)
        if job["input"].get("illustration_policy") != MANAGED_FIGURES:
            raise KnowledgeError("FIGURE_REVIEW_REQUIRED", "该任务没有新版待审图文。", 409)
        self._material(job)
        record = job["progress"].get("managed_preparation")
        if not record:
            raise KnowledgeError("FIGURE_REVIEW_REQUIRED", "待审图文尚未准备好。", 409)
        return job, record

    def inspect_figures(self, job_id, actor, *, figure_id=None):
        _, record = self._figure_record(job_id, actor)
        return inspection_bytes(self.service, record, figure_id) if figure_id is not None else public_inspection(record)

    def reconcile_figures(self, job_id, request, actor):
        if not self._run_lock.acquire(blocking=False):
            raise KnowledgeError("GENERATION_BUSY", "进程正在处理任务。",409)
        try:
            job, record = self._figure_record(job_id, actor)
            if job["progress"].get("managed_review") or job["progress"].get("managed_delivery"):
                raise KnowledgeError("FIGURE_REVIEW_ALREADY_DONE","此版本已冻结。",409)
            # The prepared record already pins the effective source. Use base
            # units to locate visual IDs, but preserve its effective digest.
            material = self._material(job)
            updated = reconcile_inventory(self.service,self.pdf_parser,record,material,request)
            self._material(job)
            self.jobs.change(job_id,progress={"managed_preparation":updated})
            return public_inspection(updated)
        finally:
            self._run_lock.release()

    def review_figures(self, job_id, review, actor):
        if not self._run_lock.acquire(blocking=False):
            raise KnowledgeError("GENERATION_BUSY", "进程正在处理任务。",409)
        try:
            job, record = self._figure_record(job_id, actor)
            result = figure_result(record, review)
            delivery = result["delivery"]
            if job["progress"].get("managed_review"):
                if job["progress"]["managed_review"] != review:
                    raise KnowledgeError("FIGURE_REVIEW_ALREADY_DONE","本版已经完成一轮图审。",409)
                return {k:v for k,v in result.items() if k not in {"markdown","delivery"}}
            self.jobs.change(job_id, progress={"managed_delivery":delivery, "managed_review":review},
                state="QUEUED" if delivery else "FAILED",error_code=None if delivery else "FIGURE_REVIEW_UNRESOLVED",
                result={k:v for k,v in result.items() if k not in {"markdown","delivery"}})
            return {k:v for k,v in result.items() if k not in {"markdown","delivery"}}
        finally:
            self._run_lock.release()

    def _deliverable_draft(self, job_id, attempt, material, atom_plan, fingerprint):
        """One writing call; coverage/gaps are delivery notes, never a content retry loop."""
        key = atom_plan["atom_key"]
        drafts = self.jobs.get(job_id)["progress"].get("atom_drafts", {})
        entry = drafts.get(key)
        if entry is None:
            body = self._call(job_id, attempt, "atom:" + key, self.model.draft, atom_plan, material)
            call = self.jobs.get(job_id)["progress"].get("active_call") or {}
            entry = {"input_sha256": fingerprint, "body": body, "body_sha256": canonical_hash(body),
                     "usage": call.get("usage", "unknown")}
            self.jobs.change(job_id, progress={"atom_drafts": drafts | {key: entry}})
        elif (not isinstance(entry, dict) or entry.get("input_sha256") != fingerprint
              or entry.get("body_sha256") != canonical_hash(entry.get("body"))):
            raise KnowledgeError("GENERATION_ATOM_DRAFT_CHECKPOINT_MISMATCH", "原小节草稿的输入或正文已变化。", 409)
        return checked_delivery_atom(entry["body"], atom_plan, material), entry["usage"]

    def _publish_candidate(self, job, attempt, material):
        job_id = job["job_id"]
        self.jobs.change(job_id, timed_stage="save")
        candidate = job["progress"]["candidate"]
        try:
            markdown = candidate_bytes(self.service, candidate).decode("utf-8")
        except UnicodeError:
            raise KnowledgeError("GENERATION_PUBLICATION_INVALID", "原候选编码无效，不能重建后沿用发布键。", 409) from None
        self._permit(job_id, attempt)
        receipt = self.notes.create_generated_note(idempotency_key=job["progress"]["publication_key"],
            relative_path=job["input"]["relative_path"], title=job["input"]["title"], markdown=markdown,
            source_file_id=material["file_id"], source_revision_id=material["revision_id"],
            source_view_id=material["view_id"], source_scope=candidate["source_scope"],
            generation_job_id=job_id, assembly_manifest=candidate["manifest"])
        return self._record_published(job_id, receipt)

    def publication_operation(self, job, *, actor=OWNER):
        """Read and verify a possible G3-A write without changing the job or resuming it."""
        require_owner(actor)
        key = job["progress"].get("publication_key")
        if key:
            try:
                operation = self.notes.find_operation(key, actor=actor)
            except KnowledgeError as error:
                if error.code != "NOTE_OPERATION_NOT_FOUND":
                    raise
            else:
                if operation["state"] == "COMPLETED":
                    payload = self.notes.operations.load(operation["operation_id"])["payload"]
                    candidate, inputs = job["progress"].get("candidate", {}), job["input"]
                    expected = {"body_origin": "INTERNAL_GENERATED", "generation_job_id": job["job_id"],
                        "generation_publication_key": key, "assembly_manifest": candidate.get("manifest"),
                        "content_sha256": candidate.get("sha256"), "snapshot_ref": candidate.get("snapshot_ref"),
                        "relative_path": inputs["relative_path"], "title": inputs["title"],
                        "source_file_id": inputs["file_id"], "source_revision_id": inputs["revision_id"],
                        "source_view_id": inputs["view_id"], "source_scope": candidate.get("source_scope")}
                    if not candidate or any(payload.get(k) != v for k, v in expected.items()):
                        raise KnowledgeError("GENERATION_PUBLICATION_CONFLICT", "发布键被其他笔记操作占用，未认领该回执。", 409)
                return operation

    def _recover_receipt(self, job):
        try:
            operation = self.publication_operation(job)
        except KnowledgeError as error:
            if error.code == "GENERATION_PUBLICATION_CONFLICT":
                self.jobs.change(job["job_id"], state="FAILED", error_code=error.code)
            raise
        if operation and operation["state"] == "COMPLETED":
            self._record_published(job["job_id"], operation["result"])
            return True
        return False

    def _after_visual(self, job_id, page):
        """Post-checkpoint boundary for a completed visual page."""

    def _after_atom(self, job_id, atom_key):
        """Stable post-commit boundary used for interruption acceptance."""

    def _record_published(self, job_id, receipt):
        return self.jobs.change(job_id, state="COMPLETED", error_code=None, result=receipt,
            progress={"active_call": None})
