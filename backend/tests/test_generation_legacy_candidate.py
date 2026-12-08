"""Historical frozen candidate bytes survive new canonical omission ordering."""
from copy import deepcopy
import hashlib

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.errors import KnowledgeError
from noodlekb.generation import GenerationService
from noodlekb.generation_models import GenerationJob
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.notes import NoteService
from test_generation_determinism import StructuralModel, StructuralParser
from test_note_generation import ProcessInterrupted
from test_pdf_ingest import complete, pdf_service


@pytest.fixture
def paused_candidate(pdf_service, monkeypatch):
    service, knowledge, _ = pdf_service
    source = complete(service, StructuralParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = StructuralModel()
    generator = GenerationService(service, model)
    job_id = generator.submit_pdf(source["file_id"], "notes/legacy.md", "legacy-order")["job_id"]
    request = {}
    def before_save(**kwargs):
        request.update(deepcopy(kwargs))
        raise ProcessInterrupted()
    with monkeypatch.context() as patch:
        patch.setattr(generator.notes, "create_generated_note", before_save)
        with pytest.raises(ProcessInterrupted):
            generator.run(job_id)
    job = generator.get_job(job_id)
    assert job["progress"]["candidate"]["render_policy"] == "source-unit-order-v2"
    assert request and model.calls[-1] == ("review", None)
    return generator, model, job, request, knowledge


def replace_candidate(generator, job, request, *, legacy, tamper_body=False):
    """Emulate a valid old frozen candidate, never rewrite an existing operation."""
    service = generator.service
    candidate = deepcopy(job["progress"]["candidate"])
    original = (service.data_root / candidate["snapshot_ref"]).read_bytes()
    assert hashlib.sha256(original).hexdigest() == candidate["sha256"]
    lines = original.decode("utf-8").splitlines(keepends=True)
    indices = [i for i, line in enumerate(lines) if line.startswith("- PDF ") and ("`h2`" in line or "`h1`" in line)]
    assert len(indices) == 2
    a, b = indices
    lines[a], lines[b] = lines[b], lines[a]
    markdown = "".join(lines)
    if tamper_body:
        markdown = markdown.replace("## 快速导航", "Unbound extra assertion.\n\n## 快速导航", 1)
    data = markdown.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    candidate["sha256"] = digest
    candidate["snapshot_ref"] = service._save_snapshot(data, digest)
    candidate["manifest"]["markdown_sha256"] = digest
    if legacy:
        candidate.pop("render_policy", None)
        candidate.pop("byte_size", None)  # R1 stored neither of these fields.
    else:
        candidate["byte_size"] = len(data)
    with service.job_transaction() as session:
        row = session.get(GenerationJob, job["job_id"])
        progress = deepcopy(row.progress)
        progress["candidate"] = candidate
        row.progress = progress
    request = deepcopy(request) | {"markdown": markdown, "assembly_manifest": candidate["manifest"]}
    return candidate, request


@pytest.mark.parametrize("stage", ["NONE", "PREPARED", "FILE_APPLIED"])
def test_legacy_order_candidate_reuses_original_bytes_hash_key_and_operation(paused_candidate, monkeypatch, stage):
    generator, model, job, request, knowledge = paused_candidate
    candidate, request = replace_candidate(generator, job, request, legacy=True)
    service = generator.service
    operation_id = None
    if stage != "NONE":
        def interrupted(*_):
            raise ProcessInterrupted()
        method = "_apply_locked" if stage == "PREPARED" else "_finalize_locked"
        with monkeypatch.context() as patch:
            patch.setattr(generator.notes.operations, method, interrupted)
            with pytest.raises(ProcessInterrupted):
                generator.notes.create_generated_note(**request)
        operation = generator.notes.find_operation(request["idempotency_key"])
        assert operation["state"] == stage
        operation_id = operation["operation_id"]
    calls = list(model.calls)
    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job["job_id"])
    done = restarted.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    assert model.calls == calls
    assert done["progress"]["publication_key"] == request["idempotency_key"]
    assert done["progress"]["candidate"] == candidate
    saved = NoteService(service).read_note(done["result"]["note_id"])
    assert saved["markdown"] == request["markdown"]
    assert saved["content_sha256"] == candidate["sha256"]
    assert saved["assembly_manifest"] == candidate["manifest"]
    assert (knowledge / request["relative_path"]).read_bytes() == request["markdown"].encode("utf-8")
    if operation_id is not None:
        assert done["result"]["operation_id"] == operation_id
    with Session(service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 1
        assert session.scalar(select(func.count()).select_from(NoteOperation)) == 1


@pytest.mark.parametrize("change", ["legacy_body_tamper", "new_policy_wrong_order"])
def test_rehashed_body_tamper_and_noncanonical_new_candidate_do_not_publish(paused_candidate, change):
    generator, model, job, request, knowledge = paused_candidate
    candidate, request = replace_candidate(generator, job, request,
        legacy=change == "legacy_body_tamper", tamper_body=change == "legacy_body_tamper")
    service = generator.service
    calls = list(model.calls)
    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job["job_id"])
    done = restarted.run(job["job_id"])
    assert done["state"] == "FAILED" and done["error_code"] == "GENERATION_PUBLICATION_INVALID", done
    assert model.calls == calls
    assert restarted.get_job(job["job_id"])["progress"]["candidate"] == candidate
    assert not (knowledge / request["relative_path"]).exists()
    with Session(service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 0
        assert session.scalar(select(func.count()).select_from(NoteOperation)) == 0
