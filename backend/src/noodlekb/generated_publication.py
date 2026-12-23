"""Validate server-owned generation attribution at preparation and publication."""

from sqlalchemy.orm import Session

from .access import AccessService
from .errors import KnowledgeError
from .generation_models import AtomResult, GenerationJob
from .generation_delivery import (PARTIAL_STATUS, actual_evidence_ids, checked_delivery_atom,
                                  checked_section_failures, failed_atom_keys)
from .generation_policy import require_current_generation
from .generation_candidate import validate_candidate
from .generation_visuals import hydrate_visual_material
from .generation_quality import (BEST_EFFORT_QUALITY_VERSION, QUALITY_VERSION, adopted_atom_input_hash,
                                 checked_repair_preparation, checked_repaired_atom, review_input_hash,
                                 validate_best_effort_receipts)
from .generation_planning import SECTION_PLAN_VERSION, SECTION_MANIFEST_VERSION, compiled_atoms
from .models import FileRevision, ParsedView, SourceFile


def invalid(message="生成候选、任务或 Atom 清单不匹配，不能发布。"):
    return KnowledgeError("GENERATION_PUBLICATION_INVALID", message, 409)


def publication_metadata(generation_job_id, assembly_manifest, request_digest):
    from .generation_contracts import canonical_hash

    if not isinstance(generation_job_id, str) or not 1 <= len(generation_job_id) <= 36:
        raise invalid()
    if not isinstance(assembly_manifest, dict):
        raise invalid()
    metadata = {"body_origin": "INTERNAL_GENERATED", "generation_job_id": generation_job_id,
                "assembly_manifest": assembly_manifest}
    try:
        digest = canonical_hash({"request_digest": request_digest, "generation": metadata})
    except (TypeError, ValueError):
        raise invalid() from None
    return metadata, digest


def validate_generated_publication(service, payload, session=None):
    """Completed NoteOperations bypass this check and replay their original receipt."""
    if payload.get("body_origin") != "INTERNAL_GENERATED":
        return
    if session is None:
        with Session(service.engine) as reader:
            return validate_generated_publication(service, payload, reader)
    from .generation_contracts import canonical_hash

    job = session.get(GenerationJob, payload.get("generation_job_id"))
    if job is not None and job.input.get("kind") == "host-note-candidate-v2":
        from .generation_host_managed import validate_host_managed
        return validate_host_managed(service,session,job,payload)
    if job is not None and str(job.input.get("kind", "")).startswith("host-"):
        raise invalid("Unsupported host generation job.")
    if payload.get("publisher_client_id") is not None:
        raise invalid("当前宿主无权保存这种候选。")
    if job is None or job.state != "RUNNING" or job.error_code is not None:
        raise invalid("生成任务已失效或未在执行中，不能发布新修订。")
    require_current_generation(service, job.input, frozen_candidate=bool(job.progress.get("candidate")))
    candidate = job.progress.get("candidate", {})
    manifest = payload.get("assembly_manifest")
    expected_version = (SECTION_MANIFEST_VERSION
        if job.progress.get("plan", {}).get("version") == SECTION_PLAN_VERSION else "generation-v1")
    if (not isinstance(manifest, dict) or manifest.get("version") != expected_version
            or candidate.get("manifest") != manifest
            or candidate.get("sha256") != payload["content_sha256"]
            or candidate.get("source_scope") != payload["source_scope"]
            or job.progress.get("publication_key") != payload.get("generation_publication_key")
            or job.input.get("relative_path") != payload["relative_path"]
            or job.input.get("title") != payload["title"]):
        raise invalid()
    if payload.get("snapshot_ref") is not None and candidate.get("snapshot_ref") != payload["snapshot_ref"]:
        raise invalid()
    source_ref = manifest.get("source", {})
    for name, field in (("file_id", "source_file_id"), ("revision_id", "source_revision_id"),
                        ("view_id", "source_view_id")):
        if job.input.get(name) != payload[field] or source_ref.get(name) != payload[field]:
            raise invalid()
    material_hash = job.input.get("material_hash")
    if (not material_hash or job.progress.get("material_hash") != material_hash):
        raise invalid()
    source, view = _validate_source_current(service, session, payload)
    from .generation_contracts import checked_plan, checked_review
    from .generation_material import material_from_read, with_formula_checks, with_page_verifications, with_text_checks
    from .generation_book_plan import chapter_material
    from .generation_render import render_advisory_notice, render_note

    read = service.read_revision(source.file_id, revision_id=view.revision_id, view_id=view.view_id)
    base = material_from_read(read, title=view.title, relative_path=source.relative_path,
                              allow_pending_visuals=bool(job.input.get("visual_profile_hash")
                                                         or job.input.get("chapter_scope")))
    base = with_page_verifications(base, job.input.get("verification_pages"))
    base = with_formula_checks(base, job.input.get("formula_check_pages"))
    base = with_text_checks(base, job.input.get("text_check_pages"))
    if job.input.get("chapter_scope") is not None:
        base = chapter_material(base, job.input["chapter_scope"], chapter_title=job.input["title"])
    if base["material_hash"] != material_hash:
        raise invalid()
    material = hydrate_visual_material(service, base, job.input, job.progress)
    if source_ref.get("material_hash") != material["material_hash"]:
        raise invalid()
    plan = checked_plan(job.progress.get("plan"), material)
    from .generation_atomic_parallel import POLICY as ATOMIC_POLICY, compile_outline
    if job.input.get("writing_policy") == ATOMIC_POLICY:
        from .generation_workflow_v4 import FIGURE_BINDING_POLICY, SHARED_FIGURE_POLICY
        if job.input.get("figure_binding_policy") in (FIGURE_BINDING_POLICY, SHARED_FIGURE_POLICY):
            material = material | {"figure_binding_policy": job.input["figure_binding_policy"]}
        if job.input.get("document_kind") == "paper":
            material = material | {"document_kind": "paper"}
        expected, material = compile_outline(job.progress.get("atomic_outline"), material)
        if expected != plan:
            raise invalid("发布时 Atomic 目录和冻结写作任务不一致。")
    retain = job.input.get("retain_readable_sections") and not job.input.get("chapter_scope")
    if retain:
        material = material | {"retain_readable_sections": True}
        if job.input.get("preserve_planned_blocks"):
            material = material | {"preserve_planned_blocks": True}
    failures = _validate_delivery(job, manifest, material, plan)
    atoms = _validate_atoms(session, job, manifest, material, plan, failures=failures)
    bodies = [{k: v for k, v in atom.items() if k not in {"result_id", "result_sha256"}} for atom in atoms]
    advisory = job.input.get("quality_version") == BEST_EFFORT_QUALITY_VERSION
    rendered = render_note(plan, atoms, material, failures=failures, advisory=advisory)
    if advisory:
        if not material.get("workflow_plan"):
            rendered = render_advisory_notice(rendered, job.progress["advisory_review"], job.progress.get("advisory_repair"))
    else:
        expected_review = review_input_hash(material["material_hash"], plan, atoms, rendered["markdown"],
                                           job.input.get("quality_version"), delivery=rendered["manifest"].get("delivery"))
        if job.progress.get("review_input_sha256") != expected_review:
            raise invalid()
        checked_review(job.progress.get("review"), bodies, material)
    if retain:
        from .generation_managed_figures import body_issues
        from .generation_render import mark_factual_uncertainty
        rendered = mark_factual_uncertainty(rendered, body_issues({
            "review": (job.progress.get("advisory_review") or {}).get("report") or {},
            "repair": job.progress.get("v4_repair") or {}}))
    from .generation_illustrations import attach_illustrations

    from .generation_figure_delivery import POLICY as MANAGED_FIGURES
    if job.input.get("illustration_policy") == MANAGED_FIGURES:
        from .generation_managed_figures import replay_managed
        delivery = job.progress.get("managed_delivery")
        if not delivery:
            raise invalid()
        rendered = replay_managed(service, rendered, job.input, delivery, target=payload["relative_path"],
                                   material=material)
    else:
        rendered = attach_illustrations(service, job.input, job.progress, rendered, material, atoms)
        from .generation_reading_export import apply_reader_policy
        rendered = apply_reader_policy(rendered, job.input)
    validate_candidate(service, candidate, rendered, material, plan)


def _validate_delivery(job, manifest, material, plan):
    entries = manifest.get("atoms")
    if (not isinstance(entries, list)
        or any(not isinstance(entry, dict) or not isinstance(entry.get("atom_key"), str) for entry in entries)):
        raise invalid()
    try:
        failures = checked_section_failures(plan, material, job.progress.get("section_failures"),
                                            [entry["atom_key"] for entry in entries])
    except KnowledgeError:
        raise invalid("发布占位与已冻结的小节失败记录不一致。") from None
    quality = job.input.get("quality_version")
    expected = {"status": PARTIAL_STATUS, "placeholders": failures} if failures else None
    delivery = manifest.get("delivery")
    if quality == BEST_EFFORT_QUALITY_VERSION and isinstance(delivery, dict):
        # Re-rendering below verifies unresolved items from the adopted Atom
        # bodies. Here only reconcile the server-owned absent-task partition.
        if delivery.get("status") != PARTIAL_STATUS or delivery.get("placeholders") != failures:
            raise invalid("发布占位与已冻结的小节失败记录不一致。")
    elif delivery != expected or (failures and quality != QUALITY_VERSION):
        raise invalid("发布占位与已冻结的小节失败记录不一致。")
    return failures


def _validate_atoms(session, job, manifest, material, plan, *, failures=None):
    from .generation_contracts import atom_input_hash, canonical_hash, checked_atom

    entries = manifest.get("atoms")
    failed = failed_atom_keys(failures or [])
    atom_plans = [task for task in compiled_atoms(plan) if task["atom_key"] not in failed]
    expected = [atom["atom_key"] for atom in atom_plans]
    if (not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries)
            or [entry.get("atom_key") for entry in entries] != expected):
        raise invalid()
    atoms, originals = [], []
    advisory = job.input.get("quality_version") == BEST_EFFORT_QUALITY_VERSION
    if advisory and job.progress.get("repair") is not None:
        raise invalid()
    targets = (job.progress.get("repair") or {}).get("targets", {})
    repair = job.progress.get("advisory_repair")
    v4 = job.progress.get("v4_repair") or {}
    if material.get("workflow_plan"):
        targets = v4.get("atoms", {})
    if advisory and isinstance(repair, dict) and repair.get("status") == "adopted":
        key = repair.get("atom_key")
        if not isinstance(key, str) or key not in expected:
            raise invalid()
        targets = {key: repair}
    check = checked_delivery_atom if advisory else checked_atom
    for entry, atom_plan in zip(entries, atom_plans):
        result = session.get(AtomResult, entry.get("result_id"))
        if (result is None or result.job_id != job.job_id or result.atom_key != atom_plan["atom_key"]
                or result.content_sha256 != entry.get("result_sha256")
                or canonical_hash(result.body) != result.content_sha256
                or result.input_sha256 != adopted_atom_input_hash(material["material_hash"],
                    job.input["model_profile_hash"], plan, atom_plan, job.progress)):
            raise invalid()
        body = check(result.body, atom_plan, material)
        expected_evidence = actual_evidence_ids(body, atom_plan) if advisory else atom_plan["evidence_ids"]
        if entry.get("evidence_ids") != expected_evidence:
            raise invalid()
        adopted = body | {"result_id": result.result_id, "result_sha256": result.content_sha256}
        atoms.append(adopted)
        target = targets.get(atom_plan["atom_key"])
        if target is not None:
            original = session.get(AtomResult, target.get("original_result_id"))
            if (original is None or original.job_id != job.job_id or original.atom_key != atom_plan["atom_key"]
                    or original.input_sha256 != atom_input_hash(material["material_hash"], job.input["model_profile_hash"], plan, atom_plan)
                    or original.content_sha256 != target.get("original_result_sha256")
                    or canonical_hash(original.body) != original.content_sha256):
                raise invalid()
            old_body = check(original.body, atom_plan, material)
            if material.get("workflow_plan"):
                if target.get("result_id") != result.result_id or target.get("result_sha256") != result.content_sha256:
                    raise invalid()
            else:
                checked_repaired_atom(old_body, body, atom_plan, material, target["block_keys"], advisory=advisory)
            originals.append(old_body | {"result_id": original.result_id, "result_sha256": original.content_sha256})
        else:
            originals.append(adopted)
    if advisory:
        validate_best_effort_receipts(material, job.input["model_profile_hash"], plan,
                                      originals, atoms, job.progress, failures=failures)
    elif job.progress.get("repair") is not None:
        checked_repair_preparation(material, job.input["model_profile_hash"], plan, originals, job.progress,
                                   failures=failures)
    return atoms


def _validate_source_current(service, session, payload):
    source = session.get(SourceFile, payload["source_file_id"])
    revision = session.get(FileRevision, payload["source_revision_id"])
    view = session.get(ParsedView, payload["source_view_id"])
    if (source is None or source.kind != "PDF" or source.withdrawn_at is not None or source.observation_error
            or source.observed_revision_id != payload["source_revision_id"]
            or source.status not in {"PARSED", "READY"} or revision is None
            or revision.file_id != source.file_id or view is None or view.revision_id != revision.revision_id
            or view.status != "PARSED"):
        raise KnowledgeError("GENERATION_INPUT_CHANGED", "固定原文已变化，不能发布旧生成候选。", 409)
    try:
        current = service._default_parsed_view(session, revision.revision_id, source.kind)
        if current.view_id != view.view_id:
            raise invalid()
        AccessService(service, "")._confirm_source(session, source)
    except KnowledgeError:
        raise KnowledgeError("GENERATION_INPUT_CHANGED", "固定原文或解析视图已变化，不能发布旧生成候选。", 409) from None
    return source, view
