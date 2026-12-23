"""Prepare durable visual pages and rebuild the same evidence at publication."""
import hashlib
from contextlib import closing
from copy import copy, deepcopy
from threading import Event
from time import monotonic
from uuid import uuid4
from types import SimpleNamespace

from sqlalchemy.orm import Session

from .answers import AnswerError
from .errors import KnowledgeError
from .generation_diagnostics import CLOSEOUT_DELIVERY_POLICY, RECOVERY_POLICY, budgeted_permit, provider_diagnostic, retryable
from .generation_atomic_parallel import run_pool
from .provider_http import public_error_message
from .generation_contracts import canonical_hash, validation_issue
from .generation_material import sparse_table_hint
from .generation_page_image import RENDER_PROFILE, MAX_PAGE_IMAGE_BYTES, render_page_png
from .generation_vision_material import (checked_visual_page, enrich_visual_material, local_nonfigure_ids,
                                         local_screened_pages, local_table_proof, page_can_continue,
                                         source_described_pages, visual_page_input_hash, illustration_pages)
from .models import FileRevision


_DEGRADABLE_VISUAL_CODES = {
    "GENERATION_VISION_INVALID_RESPONSE", "GENERATION_INVALID_VISUAL_EVIDENCE",
    "GENERATION_INVALID_OUTPUT", "GENERATION_SEND_BUDGET_EXHAUSTED",
    "GENERATION_VISION_TIMEOUT", "GENERATION_VISION_PROVIDER_HTTP_ERROR",
    "GENERATION_VISION_TRANSPORT_ERROR",
}


def visual_profile(client):
    return canonical_hash({"vision": client.profile_hash, "renderer": RENDER_PROFILE,
                           "context": "physical-page-units-and-visuals-v1"})


def vision_for_profile(client, expected):
    """Resume the prior item format only when the entire frozen profile matches."""
    from dataclasses import replace
    from .generation_vision_client import VisionClient
    if expected and isinstance(client, VisionClient) and visual_profile(client) != expected:
        previous = copy(client)
        previous.config = replace(client.config, legacy_items=True)
        if visual_profile(previous) == expected:
            return previous
    return client


def _record_image(service, record):
    if (not isinstance(record, dict) or type(record.get("image_byte_size")) is not int
            or not 0 < record["image_byte_size"] <= MAX_PAGE_IMAGE_BYTES
            or not isinstance(record.get("image_sha256"), str)
            or record.get("image_ref") != f"snapshots/{record['image_sha256']}.generation-page.png"):
        raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉页图记录无效。", 409)
    return service._snapshot_bytes(SimpleNamespace(snapshot_ref=record["image_ref"],
        byte_size=record["image_byte_size"], content_sha256=record["image_sha256"]))


def _bound_local_proofs(base, inputs, progress):
    proofs = progress.get("local_visual_proofs", {})
    expected = inputs.get("local_visual_proof_sha256")
    if not isinstance(proofs, dict) or (expected is None and proofs) or (
            expected is not None and (not proofs or expected != canonical_hash(proofs))):
        raise KnowledgeError("GENERATION_LOCAL_VISUAL_PROOF_INVALID", "本地视觉凭据与冻结的任务配置不符。", 409)
    for key, proof in proofs.items():
        if (not isinstance(proof, dict) or type(proof.get("page")) is not int or key != str(proof["page"])
                or proof != local_table_proof(base, proof["page"], proof.get("visual_id"), proof.get("unit_id"))):
            raise KnowledgeError("GENERATION_LOCAL_VISUAL_PROOF_INVALID", "本地视觉凭据无效。", 409)
    return proofs


def _bound_nonfigures(inputs, progress):
    proofs = progress.get("nonfigure_proofs", {})
    expected = inputs.get("nonfigure_proof_sha256")
    if not isinstance(proofs,dict) or (expected is None and proofs) or (
            expected is not None and (not proofs or canonical_hash(proofs)!=expected)):
        raise KnowledgeError("GENERATION_LOCAL_VISUAL_PROOF_INVALID", "已核对的非图候选凭据与任务不符。",409)
    return proofs


def _illustrations(base, inputs, proofs, descriptions, screened):
    if not inputs.get("plan_illustrations"):
        return {}
    return {k: v for k, v in illustration_pages(base).items()
            if k not in proofs and k not in descriptions and k not in screened}


def _selected_pages(illustrations, plan):
    requested = {vid for section in (plan or {}).get("sections", ())
                 for vid in section.get("goal", {}).get("required_figure_ids", ())}
    # Captioned panels can be placed directly. Disambiguate uncaptioned
    # originals only if the plan uses them.
    return {key for key, figures in illustrations.items()
            if any(v["visual_id"] in requested for v in figures)
            and any(not (v.get("caption") or "").strip() for v in figures)}


def hydrate_visual_material(service, base, inputs, progress):
    """Validate pixels as well as JSON; no provider calls or rendering here."""
    records = progress.get("visual_pages", {})
    proofs = _bound_local_proofs(base, inputs, progress)
    nonfigures = _bound_nonfigures(inputs, progress)
    if not base.get("visuals"):
        if records or proofs or nonfigures or inputs.get("visual_profile_hash"):
            raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "无图材料不能认领视觉记录。", 409)
        return base
    profile = inputs.get("visual_profile_hash")
    if not profile or inputs.get("allow_visual_cloud") is not True:
        raise KnowledgeError("GENERATION_VISUAL_CLOUD_NOT_ALLOWED", "此任务没有图像外发授权。", 403)
    if not isinstance(records, dict):
        raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉页检查点无效。", 409)
    for record in records.values():
        _record_image(service, record)
    descriptions = source_described_pages(base) if inputs.get("source_figure_descriptions") is True else {}
    descriptions = {k:v for k,v in descriptions.items() if k not in records and k not in proofs}
    closeout = inputs.get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY
    title_icons = inputs.get("document_kind") == "lecture"
    screened = local_screened_pages(base, title_icons=title_icons) if closeout else {}
    degraded_pages = (progress.get("visual_degraded_pages") or {}) if closeout else {}
    screened = {k: v for k, v in screened.items()
                if k not in records and k not in proofs and k not in descriptions and k not in degraded_pages}
    illustrations = _illustrations(base, inputs, proofs, descriptions, screened)
    if _selected_pages(illustrations, progress.get("plan")) - records.keys() - degraded_pages.keys():
        raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "缺少规划后所选原图的核对记录。", 409)
    material = enrich_visual_material(base, records, profile, local_proofs=proofs, nonfigure_proofs=nonfigures,
                                      illustrations=illustrations,
                                      source_descriptions=descriptions, local_screened=screened,
                                      degraded_pages=degraded_pages, allow_partial_visual_failure=closeout,
                                      preserve_references=closeout and inputs.get("preserve_planned_blocks") is True,
                                      title_icons=title_icons)
    if progress.get("effective_material_hash") != material["material_hash"]:
        raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉材料指纹与固定结果不一致。", 409)
    return material


def prepare_visual_material(generator, job, attempt, base):
    if not base.get("visuals"):
        return hydrate_visual_material(generator.service, base, job["input"], job["progress"])
    plan = job["progress"].get("plan")
    if (job["progress"].get("effective_material_hash") or job["progress"].get("candidate") is not None
            or (plan is not None and not job["input"].get("plan_illustrations"))):
        # Once planning may have consumed the visuals, never buy new meanings to
        # repair a missing checkpoint or silently rewrite the frozen material.
        return hydrate_visual_material(generator.service, base, job["input"], job["progress"])
    job_id = job["job_id"]
    profile = job["input"]["visual_profile_hash"]
    records = deepcopy(job["progress"].get("visual_pages", {}))
    proofs = _bound_local_proofs(base, job["input"], job["progress"])
    descriptions = source_described_pages(base) if job["input"].get("source_figure_descriptions") is True else {}
    descriptions = {k:v for k,v in descriptions.items() if k not in records and k not in proofs}
    closeout = job["input"].get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY
    preserve = closeout and job["input"].get("preserve_planned_blocks") is True
    title_icons = job["input"].get("document_kind") == "lecture"
    screened = local_screened_pages(base, title_icons=title_icons) if closeout else {}
    screened = {k: v for k, v in screened.items() if k not in records and k not in proofs and k not in descriptions}
    illustrations = _illustrations(base, job["input"], proofs, descriptions, screened)
    selected = _selected_pages(illustrations, plan)
    nonfigures = _bound_nonfigures(job["input"], job["progress"])
    expected_pages = {str(visual["page"]) for visual in base["visuals"]}
    if (not isinstance(records, dict) or not (set(records) | set(proofs)) <= expected_pages
            or set(records) & set(proofs)):
        raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉检查点包含未知页。", 409)
    pending = []
    degraded = deepcopy(job["progress"].get("visual_degraded", {}))
    degraded_pages = deepcopy(job["progress"].get("visual_degraded_pages", {})) if closeout else {}
    for page in sorted(map(int, expected_pages)):
        key = str(page)
        visuals = [visual for visual in base["visuals"] if visual["page"] == page]
        units = [unit for unit in base["units"] if unit["page"] == page]
        if preserve:
            # Never skip a diagram just because OCR wrapped it in table tags.
            # Reuse any existing page checkpoint and keep the source itself intact.
            for i, unit in enumerate(units):
                if hint := sparse_table_hint(unit):
                    screened.pop(key, None)
                    units[i] = unit | {"text": hint}
        if key in base.get("formula_screened_tables", {}):
            units = [u for u in units if u["kind"] == "equation" or "\ufffd\ufffd" in u["text"]]
        if key in proofs or key in descriptions or key in screened or key in degraded_pages:
            continue
        if key not in records:
            if key in illustrations and key not in selected:
                continue
            pending.append((page, visuals, units))
            continue
        record = records[key]
        _record_image(generator.service, record)
        if record["input_sha256"] != visual_page_input_hash(base, page, record["image_sha256"], profile):
            raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉页输入已变化。", 409)
        payload = checked_visual_page(record["payload"], page, visuals)
        if canonical_hash(payload) != record["payload_sha256"]:
            raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "视觉页结果损坏。", 409)
        exempt = local_nonfigure_ids(base,page,record,nonfigures)
        failed_items = [item for item in payload["items"] if item["status"] == "failed" and item["visual_id"] not in exempt]
        if failed_items:
            if closeout and page_can_continue(base, page, payload, preserve_references=preserve):
                degraded[key] = [{"visual_id": i["visual_id"], "reason": i["reason"]} for i in failed_items]
            else:
                raise KnowledgeError("GENERATION_INVALID_VISUAL_EVIDENCE", "失败页不应登记为成功检查点。", 409)

    client = vision_for_profile(generator.vision_client, profile)
    width = generator.vision_concurrency if getattr(client, "parallel_safe", False) is True else 1
    failures = deepcopy(job["progress"].get("visual_failures", {}))
    receipts = deepcopy(job["progress"].get("visual_calls", {}))
    if pending:
        generator._permit(job_id, attempt)
        with Session(generator.service.engine) as session:
            revision = session.get(FileRevision, base["revision_id"])
            pdf_bytes = generator.service._snapshot_bytes(revision)

    bounded = (job["input"].get("recovery_policy") == RECOVERY_POLICY
               and getattr(client, "supports_physical_send_budget", False))

    def describe_once(item, *, recovery=False):
        page, visuals, units, image, record, receipt = item
        worker = copy(client) if width > 1 else client
        previous = getattr(worker, "last_call", None)
        started = monotonic()
        error = None
        try:
            def guard():
                return generator._permit(job_id, attempt)
            permit = budgeted_permit(guard, generator.jobs, job_id, attempt,
                                     "visual:" + record["input_sha256"], recovery=recovery) if bounded else guard
            compact = recovery and getattr(worker, "supports_compact_recovery", False)
            context = "\n".join(u["text"] for u in units)
            if str(page) in selected:
                context = "Placement only: identify the distinct panels briefly. " + context[:360]
            payload = worker.describe(page, visuals, context, image,
                                      before_send=permit, **({"recovery": True} if compact else {}))
            try:
                payload = checked_visual_page(payload, page, visuals)
            except KnowledgeError as exc:
                if exc.code in {"GENERATION_INVALID_VISUAL_EVIDENCE", "GENERATION_INVALID_OUTPUT"}:
                    receipt["validation_failure"] = "page_contract"
                    receipt["validation_issue"] = validation_issue(exc)
                raise
            record.update(payload=payload, payload_sha256=canonical_hash(payload))
            required = {v["visual_id"] for v in visuals if v["type"] == "page_verification"}
            if any(i["visual_id"] in required and i["status"] != "interpreted" for i in payload["items"]):
                raise KnowledgeError("GENERATION_VISUAL_EVIDENCE_REQUIRED", f"第 {page} 页图表或指定原文核对仍未完成。", 422)
            failed_items = [i for i in payload["items"] if i["status"] == "failed"]
            if failed_items and not (closeout and page_can_continue(base, page, payload, preserve_references=preserve)):
                raise KnowledgeError("GENERATION_VISUAL_EVIDENCE_REQUIRED", f"第 {page} 页图表或指定原文核对仍未完成。", 422)
            if not units and not (preserve and failed_items) and not any(i["status"] == "interpreted" for i in payload["items"]):
                raise KnowledgeError("GENERATION_PAGE_GAP", f"第 {page} 页没有可支持全文阅读的正文或图证。", 422)
        except AnswerError as exc:
            error = KnowledgeError("GENERATION_" + exc.code.upper(), public_error_message(exc, "图像理解"), 502)
            if type(getattr(exc, "output_limit", None)) is int:
                receipt["output_limit"] = exc.output_limit
            failure = getattr(exc, "failure", None)
            if failure is not None:
                receipt["attempts"] = failure.attempts
                receipt["http_status"] = failure.status
            diagnostic = provider_diagnostic(exc)
            if diagnostic is not None:
                receipt["diagnostic"] = diagnostic
                receipt["usage"] = diagnostic["usage"]
                if "finish_reason" in diagnostic:
                    receipt["finish_reason"] = diagnostic["finish_reason"]
        except KnowledgeError as exc:
            error = exc
        meta = getattr(worker, "last_call", None)
        if isinstance(meta, dict) and meta is not previous:
            receipt.update(usage=meta.get("usage", "unknown"), attempts=meta.get("attempts"))
            if type(meta.get("output_limit")) is int:
                receipt["output_limit"] = meta["output_limit"]
            if "finish_reason" in meta:
                receipt["finish_reason"] = meta["finish_reason"]
        receipt.update(outcome="failed" if error else "received",
                       elapsed_seconds=round(monotonic() - started, 4))
        return page, record, receipt, error

    def describe(item):
        first = describe_once(item)
        retry = (first[2].get("validation_failure") == "page_contract"
                 or retryable(first[2].get("diagnostic"), visual=True))
        if not bounded or not first[-1] or not retry:
            return (*first, None)
        page, visuals, units, image, record, receipt = item
        retry_receipt = {k: receipt[k] for k in ("attempt_id", "stage", "image_sha256")}
        retry_receipt.update(call_id=str(uuid4()), outcome="unknown", usage="unknown", recovery=True)
        return (*describe_once((page, visuals, units, image, dict(record), retry_receipt), recovery=True), first[2])

    def prepare(item):
        # PDFium and snapshot writes stay on the coordinator, bounded by the free slots.
        page, visuals, units = item
        generator._permit(job_id, attempt)
        image = render_page_png(pdf_bytes, page)
        image_sha = hashlib.sha256(image).hexdigest()
        record = {"image_sha256": image_sha, "image_byte_size": len(image),
                  "image_ref": generator.service._save_snapshot(image, image_sha, ".generation-page.png"),
                  "input_sha256": visual_page_input_hash(base, page, image_sha, profile)}
        receipt = {"call_id": str(uuid4()), "attempt_id": attempt, "stage": "visual:" + str(page),
                   "outcome": "unknown", "usage": "unknown", "image_sha256": image_sha}
        receipts[str(page)] = [*receipts.get(str(page), []), receipt][-8:]
        generator.jobs.change(job_id, progress={"visual_calls": receipts})
        return page, visuals, units, image, record, dict(receipt)

    errors = {}
    stopped = Event()
    work = ((item, 1) for item in pending)
    with closing(run_pool(work, describe, workers=width, capacity=width,
                          stopped=stopped, prepare=prepare)) as results:
        for page, record, receipt, error, first in results:
            key = str(page)
            receipts[key][-1] = first or receipt
            if first is not None:
                receipts[key] = [*receipts[key], receipt][-8:]
            degradable = (closeout and error is not None and error.code in _DEGRADABLE_VISUAL_CODES
                          and receipt.get("http_status") not in {401, 402, 403}
                          and page_can_continue(base, page, None, preserve_references=preserve))
            if error is None or degradable:
                try:
                    generator._permit(job_id, attempt)
                    _record_image(generator.service, record)
                except KnowledgeError as exc:
                    error = exc
                    degradable = False
                    receipt.update(outcome="discarded", error_code=exc.code)
            if error is None:
                records[key] = record
                failures.pop(key, None)
                degraded_pages.pop(key, None)
                failed_items = [i for i in (record.get("payload") or {}).get("items", ()) if i.get("status") == "failed"]
                if closeout and failed_items:
                    degraded[key] = [{"visual_id": i["visual_id"], "reason": i["reason"]} for i in failed_items]
                else:
                    degraded.pop(key, None)
            elif degradable:
                page_visuals = [v for v in base["visuals"] if v["page"] == page]
                degraded_pages[key] = {"page": page, "code": error.code,
                                       "visual_ids": [v["visual_id"] for v in page_visuals]}
                degraded[key] = [{"visual_id": v["visual_id"], "reason": f"page_visual_unavailable:{error.code}"}
                                 for v in page_visuals]
                failures.pop(key, None)
            else:
                failures[key] = {"code": error.code, "payload": record.get("payload")}
                errors[page] = error
                if not bounded or error.code != "GENERATION_VISUAL_EVIDENCE_REQUIRED":
                    stopped.set()
            progress_update = {"visual_pages": records, "visual_failures": failures, "visual_calls": receipts}
            if closeout:
                progress_update["visual_degraded"] = degraded
                progress_update["visual_degraded_pages"] = degraded_pages
            generator.jobs.change(job_id, progress=progress_update)
            if error is None:
                generator._after_visual(job_id, page)
    if errors:
        hard = {page: error for page, error in errors.items() if error.code != "GENERATION_VISUAL_EVIDENCE_REQUIRED"}
        stopping = hard or errors
        raise stopping[min(stopping)]
    material = enrich_visual_material(base, records, profile, local_proofs=proofs, nonfigure_proofs=nonfigures,
                                      illustrations=illustrations,
                                      source_descriptions=descriptions, local_screened=screened,
                                      degraded_pages=degraded_pages, allow_partial_visual_failure=closeout,
                                      preserve_references=preserve, title_icons=title_icons)
    if illustrations and plan is None:
        # Wait for the existing outline call to select the pages. No writing
        # or publication may use this provisional projection.
        return material
    final_progress = {"effective_material_hash": material["material_hash"]}
    if illustrations:
        final_progress["local_figure_pages"] = sorted(int(k) for k in illustrations if k not in selected)
        final_progress["selected_figure_pages"] = sorted(map(int, selected))
    if closeout:
        final_progress["visual_screened"] = screened
        if degraded:
            final_progress["visual_degraded"] = degraded
        if degraded_pages:
            final_progress["visual_degraded_pages"] = degraded_pages
    generator.jobs.change(job_id, progress=final_progress)
    return material
