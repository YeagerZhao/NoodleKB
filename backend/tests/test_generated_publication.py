"""Trusted generated publication over G3-A; no real model or network requests."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from noodlekb.generation import GenerationService
from noodlekb.generation_contracts import atom_input_hash, canonical_hash, checked_atom, checked_plan
from noodlekb.generation_material import read_pdf_material
from noodlekb.generation_models import AtomResult, GenerationJob
from noodlekb.generation_render import render_note
from noodlekb.note_api import CreateNoteRequest, EditNoteRequest
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.note_operations import now
from noodlekb.notes import NoteService
from test_notes import assert_error, note_request, note_service
from test_pdf_ingest import FakeParser, complete, pdf_service


@pytest.fixture
def generated_candidate(pdf_service):
    service, _, _ = pdf_service
    GenerationService(service, SimpleNamespace(profile_hash="controlled-test-profile", requires_cloud=False))
    ready = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    material = read_pdf_material(service, ready["file_id"])
    evidence = [unit["unit_id"] for unit in material["units"]]
    plan = checked_plan({"title": "Lecture concepts", "atoms": [{"atom_key": "overview",
        "title": "What does the lecture establish?", "evidence_ids": evidence}],
        "assignments": {key: "overview" for key in evidence}, "omissions": {}}, material)
    body = checked_atom({"atom_key": "overview", "title": plan["atoms"][0]["title"],
        "blocks": [{"markdown": "A controlled summary of the public test fixture.", "evidence_ids": evidence}],
        "gaps": []}, plan["atoms"][0], material)
    job_id, result_id = str(uuid4()), str(uuid4())
    digest = canonical_hash(body)
    rendered = render_note(plan, [body | {"result_id": result_id, "result_sha256": digest}], material)
    manifest = rendered["manifest"]
    snapshot = service._save_snapshot(rendered["markdown"].encode(), manifest["markdown_sha256"])
    progress = {"plan": plan, "material_hash": material["material_hash"], "publication_key": "publish-lecture",
        "review": {"passed": True, "checked_atom_keys": ["overview"], "issues": []},
        "review_input_sha256": canonical_hash({"material_hash": material["material_hash"], "plan": plan,
            "atoms": [{"atom_key": "overview", "result_id": result_id, "result_sha256": digest}]}),
        "candidate": {"sha256": manifest["markdown_sha256"], "snapshot_ref": snapshot,
            "manifest": manifest, "source_scope": rendered["source_scope"]}}
    with service.job_transaction() as session:
        session.add(GenerationJob(job_id=job_id, idempotency_key="generate-lecture", request_digest="a" * 64,
            state="RUNNING", input={"file_id": material["file_id"], "revision_id": material["revision_id"],
                "view_id": material["view_id"], "material_hash": material["material_hash"],
                "model_profile_hash": "controlled-test-profile", "relative_path": "notes/generated.md",
                "title": material["title"]}, progress=progress, result=None, error_code=None,
            created_at=now(), updated_at=now()))
        session.flush()
        session.add(AtomResult(result_id=result_id, job_id=job_id, atom_key="overview", body=body,
            content_sha256=digest, input_sha256=atom_input_hash(material["material_hash"],
                "controlled-test-profile", plan, plan["atoms"][0]), usage={"status": "unknown"}, created_at=now()))
    request = {"idempotency_key": "publish-lecture", "relative_path": "notes/generated.md", "title": material["title"],
        "markdown": rendered["markdown"], "source_file_id": material["file_id"],
        "source_revision_id": material["revision_id"], "source_view_id": material["view_id"],
        "source_scope": rendered["source_scope"], "generation_job_id": job_id, "assembly_manifest": manifest}
    return NoteService(service), request


def test_generated_manifest_saved_and_public_edit_clears_attribution(generated_candidate):
    notes, request = generated_candidate
    saved = notes.create_generated_note(**request)
    assert notes.create_generated_note(**request) == saved
    read = notes.read_note(saved["note_id"])
    assert read["body_origin"] == "INTERNAL_GENERATED"
    assert read["assembly_manifest"] == request["assembly_manifest"]
    public = {k: v for k, v in request.items() if k not in {"generation_job_id", "assembly_manifest"}}
    edited = notes.edit_note(saved["note_id"], base_revision_id=saved["revision_id"],
        **(public | {"idempotency_key": "human-edit", "markdown": "# Human revision\n"}))
    changed = notes.read_note(edited["note_id"])
    assert changed["body_origin"] == "USER_EDITED" and changed["assembly_manifest"] is None
    assert notes.read_note(saved["note_id"], saved["revision_id"])["assembly_manifest"] == request["assembly_manifest"]


def test_completed_receipt_replays_after_job_becomes_invalid(generated_candidate):
    notes, request = generated_candidate
    saved = notes.create_generated_note(**request)
    with notes.service.job_transaction() as session:
        job = session.get(GenerationJob, request["generation_job_id"])
        job.state, job.error_code = "FAILED", "SYNTHETIC_STALE_INPUT"
    assert notes.create_generated_note(**request) == saved
    assert notes.recover_operation(saved["operation_id"]) == saved
    with Session(notes.service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 1


def test_candidate_and_manifest_cannot_be_swapped(generated_candidate):
    notes, request = generated_candidate
    assert_error("GENERATION_PUBLICATION_INVALID", lambda: notes.create_generated_note(
        **(request | {"markdown": request["markdown"] + "Unbound assertion.\n"})))
    forged = deepcopy(request["assembly_manifest"])
    forged["atoms"][0]["result_id"] = str(uuid4())
    with notes.service.job_transaction() as session:
        job = session.get(GenerationJob, request["generation_job_id"])
        changed = deepcopy(job.progress)
        changed["candidate"]["manifest"] = forged
        job.progress = changed
    assert_error("GENERATION_PUBLICATION_INVALID", lambda: notes.create_generated_note(
        **(request | {"assembly_manifest": forged})))
    with Session(notes.service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteOperation)) == 0


def test_file_applied_recovery_revalidates_job_before_publish(generated_candidate, monkeypatch):
    notes, request = generated_candidate
    original = notes.operations._finalize_locked
    monkeypatch.setattr(notes.operations, "_finalize_locked", lambda _: (_ for _ in ()).throw(RuntimeError("interrupted")))
    with pytest.raises(RuntimeError, match="interrupted"):
        notes.create_generated_note(**request)
    operation = notes.find_operation(request["idempotency_key"])
    assert operation["state"] == "FILE_APPLIED"
    monkeypatch.setattr(notes.operations, "_finalize_locked", original)
    with notes.service.job_transaction() as session:
        session.get(GenerationJob, request["generation_job_id"]).state = "FAILED"
    assert_error("GENERATION_PUBLICATION_INVALID", lambda: notes.recover_operation(operation["operation_id"]))
    with Session(notes.service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 0
    with notes.service.job_transaction() as session:
        session.get(GenerationJob, request["generation_job_id"]).state = "RUNNING"
    saved = notes.recover_operation(operation["operation_id"])
    assert saved["version"] == 1 and notes.create_generated_note(**request) == saved


def test_atom_success_ledger_rejects_updates(generated_candidate):
    notes, request = generated_candidate
    with Session(notes.service.engine) as session:
        result = session.scalar(select(AtomResult).where(AtomResult.job_id == request["generation_job_id"]))
        result_id = result.result_id
    with pytest.raises(DBAPIError, match="immutable"):
        with notes.service.engine.begin() as connection:
            connection.execute(update(AtomResult).where(AtomResult.result_id == result_id).values(content_sha256="0" * 64))


def test_public_new_notes_are_authored_and_old_metadata_can_remain_null(note_service):
    notes, source = note_service
    saved = notes.create_note(**note_request(source))
    assert notes.read_note(saved["note_id"])["body_origin"] == "USER_AUTHORED"
    with notes.service.job_transaction() as session:
        session.get(NoteRevision, saved["revision_id"]).body_origin = None
    assert notes.read_note(saved["note_id"])["assembly_manifest"] is None


def test_public_requests_reject_generated_provenance_without_database():
    request = note_request({"file_id": "f", "revision_id": "r", "view_id": "v"})
    for contract in (CreateNoteRequest, EditNoteRequest):
        base = request | ({"base_revision_id": "r"} if contract is EditNoteRequest else {})
        for field in ("body_origin", "assembly_manifest", "generation_job_id"):
            with pytest.raises(ValidationError):
                contract.model_validate(base | {field: "forged"})
