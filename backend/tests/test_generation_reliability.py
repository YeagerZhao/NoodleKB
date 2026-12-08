"""Round02 recovery eligibility and unknown calls, with no provider requests."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.errors import KnowledgeError
from noodlekb.generation import GenerationService
from noodlekb.generation_models import AtomResult
from noodlekb.note_models import NoteRevision
from test_pdf_ingest import pdf_service
from test_generated_publication import generated_candidate
from test_note_generation import FakeGenerationModel, ProcessInterrupted, generation, submit


@pytest.mark.parametrize("stage", ["PREPARED", "FILE_APPLIED"])
@pytest.mark.parametrize("change,code", [("changed", "GENERATION_PROFILE_CHANGED"),
    ("missing", "GENERATION_MODEL_UNAVAILABLE"), ("revoked", "GENERATION_CLOUD_NOT_ALLOWED")])
def test_unfinished_note_and_job_recovery_share_current_eligibility(generated_candidate, monkeypatch, stage, change, code):
    notes, request = generated_candidate
    service = notes.service
    model = SimpleNamespace(profile_hash="controlled-test-profile", requires_cloud=True)
    service.allow_generation_cloud = True
    generator = GenerationService(service, model)
    name = "_apply_locked" if stage == "PREPARED" else "_finalize_locked"
    original = getattr(notes.operations, name)
    monkeypatch.setattr(notes.operations, name, lambda *_: (_ for _ in ()).throw(ProcessInterrupted()))
    with pytest.raises(ProcessInterrupted):
        notes.create_generated_note(**request)
    monkeypatch.setattr(notes.operations, name, original)
    operation = notes.find_operation(request["idempotency_key"])
    assert operation["state"] == stage
    if change == "changed":
        model.profile_hash = "different-current-profile"
    elif change == "missing":
        generator.model = None
    else:
        service.allow_generation_cloud = False
    with pytest.raises(KnowledgeError) as job_error:
        generator.resume(request["generation_job_id"])
    assert job_error.value.code == code
    with pytest.raises(KnowledgeError) as note_error:
        notes.recover_operation(operation["operation_id"])
    assert note_error.value.code == code
    with Session(service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 0
    model.profile_hash, generator.model, service.allow_generation_cloud = "controlled-test-profile", model, True
    saved = notes.recover_operation(operation["operation_id"])
    assert saved["version"] == 1


@pytest.mark.parametrize("change", ["changed", "missing", "revoked"])
def test_completed_receipt_is_history_even_when_runtime_changes(generated_candidate, change):
    notes, request = generated_candidate
    service = notes.service
    model = SimpleNamespace(profile_hash="controlled-test-profile", requires_cloud=True)
    service.allow_generation_cloud = True
    generator = GenerationService(service, model)
    saved = notes.create_generated_note(**request)
    if change == "changed":
        model.profile_hash = "new-profile"
    elif change == "missing":
        generator.model = None
    else:
        service.allow_generation_cloud = False
    assert notes.recover_operation(saved["operation_id"]) == saved
    assert generator.resume(request["generation_job_id"])["result"] == saved


def test_unknown_call_survives_resume_and_completion_without_rebilling_known_usage(generation):
    generator, service, _, model, _ = generation
    original = model.draft
    def interrupt_second(atom, material, before_send):
        if atom["atom_key"] == "a1":
            before_send()
            raise ProcessInterrupted()
        value = original(atom, material, before_send)
        model.last_call = {"operation": "draft", "usage": {"total_tokens": 17}}
        return value
    model.draft = interrupt_second
    job_id = submit(generation)["job_id"]
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    lost = deepcopy(generator.get_job(job_id)["progress"]["active_call"])
    with Session(service.engine) as session:
        first_id = session.scalar(select(AtomResult.result_id))
    service.stop(); service.start()
    restarted = GenerationService(service, FakeGenerationModel())
    restarted.resume(job_id)
    done = restarted.run(job_id)
    assert done["state"] == "COMPLETED", done
    history = done["progress"].get("call_history", [])
    unknown = [call for call in history if call["stage"] == "atom:a1" and call["outcome"] == "unknown"]
    assert len(unknown) == 1 and unknown[0].get("usage") == "unknown"
    assert unknown[0]["attempt_id"] != done["progress"]["attempt_id"]
    if "call_id" in lost:
        assert unknown[0]["call_id"] == lost["call_id"]
    known = [call for call in history if call.get("usage") == {"total_tokens": 17}]
    assert len(known) == 1 and known[0]["stage"] == "atom:a0"
    with Session(service.engine) as session:
        assert session.get(AtomResult, first_id) is not None
        assert session.scalar(select(func.count()).select_from(AtomResult)) == 2


def test_legacy_unknown_without_call_id_is_preserved(generation):
    generator, _, _, _, _ = generation
    job_id = submit(generation)["job_id"]
    generator.jobs.change(job_id, state="RUNNING", progress={"attempt_id": "old-attempt",
        "active_call": {"stage": "plan", "outcome": "unknown"}})
    generator.resume(job_id)
    done = generator.run(job_id)
    history = done["progress"].get("call_history", [])
    old = [call for call in history if call["attempt_id"] == "old-attempt"]
    assert len(old) == 1 and old[0]["outcome"] == "unknown" and old[0]["usage"] == "unknown"


def test_successful_adapter_with_stale_metadata_does_not_duplicate_atom_usage(generation):
    generator, service, _, model, _ = generation
    original = model.draft
    def stale_adapter(atom, material, before_send):
        body = original(atom, material, before_send)
        if atom["atom_key"] == "a0":
            model.last_call = {"operation": "draft", "usage": {"total_tokens": 17}}
        return body
    model.draft = stale_adapter
    done = generator.run(submit(generation)["job_id"])
    assert done["state"] == "COMPLETED", done
    calls = {c["stage"]: c for c in done["progress"]["call_history"]}
    assert calls["atom:a0"]["usage"] == {"total_tokens": 17}
    assert calls["atom:a1"]["usage"] == "unknown"
    with Session(service.engine) as session:
        records = {r.atom_key: r.usage for r in session.scalars(select(AtomResult))}
    assert records == {"a0": {"total_tokens": 17}, "a1": "unknown"}
