"""PostgreSQL acceptance for reviewed Section candidates and local Atom repair."""
from copy import deepcopy

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.generation import GenerationService
from noodlekb.generation_models import AtomResult
from noodlekb.generation_quality import QUALITY_VERSION
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.source_refs import parse_source_ref
from test_note_generation import ProcessInterrupted, count
from test_pdf_ingest import FakeParser, complete, pdf_service
from test_section_generation import SectionModel

NOTE_PATH = "notes/quality-flow.md"
REPAIRED_TEXT = "The original evidence supports this revised projection."
INITIAL_CALLS = [("plan", None), ("draft", "a0"), ("draft", "a1"), ("candidate_review", 1)]
ALL_CALLS = INITIAL_CALLS + [("repair", "a1"), ("candidate_review", 2)]


class FakeSectionModel(SectionModel):
    quality_version = QUALITY_VERSION
    profile_hash = "controlled-section-review-and-repair"

    def review_candidate(self, material, plan, bodies, markdown, before_send):
        assert before_send() is True
        assert "<!-- noodlekb-block:argument/a1/projection -->" in markdown
        reviewing_patch = REPAIRED_TEXT in markdown
        self.calls.append(("candidate_review", 2 if reviewing_patch else 1))
        issues = []
        if not reviewing_patch or self.bad == "second_review":
            body = next(atom for atom in bodies if atom["atom_key"] == "a1")
            issues.append({"rule_id": "SOURCE_SUPPORT", "severity": "blocker", "atom_key": "a1",
                "location": "projection", "evidence_ids": body["blocks"][0]["evidence_ids"],
                "evidence": "Controlled issue in the projection block.", "suggestion": "Clarify the projection."})
        return {"passed": not issues, "checked_atom_keys": [body["atom_key"] for body in bodies], "issues": issues}

    def repair_task(self, atom_plan, material, original, issues, target_block_keys, before_send):
        assert before_send() is True
        assert target_block_keys == ["projection"] and issues[0]["location"] == "projection"
        self.calls.append(("repair", atom_plan["atom_key"]))
        patched = deepcopy(original)
        patched["blocks"][0]["markdown"] = REPAIRED_TEXT
        return patched


@pytest.fixture
def quality_generation(pdf_service):
    service, knowledge, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = FakeSectionModel()
    generator = GenerationService(service, model)
    job = generator.submit_pdf(source["file_id"], NOTE_PATH, "quality-flow")
    assert job["input"]["quality_version"] == QUALITY_VERSION
    return generator, service, knowledge, model, source, job["job_id"]


def test_repair_adopts_one_new_immutable_result_and_publishes_fixed_source(quality_generation):
    generator, service, _, model, source, job_id = quality_generation
    done = generator.run(job_id)
    assert done["state"] == "COMPLETED" and model.calls == ALL_CALLS, done
    note = generator.notes.read_note(done["result"]["note_id"])
    adopted = {atom["atom_key"]: atom["result_id"] for atom in note["assembly_manifest"]["atoms"]}
    target = done["progress"]["repair"]["targets"]["a1"]
    assert target["original_result_id"] != adopted["a1"]
    with Session(service.engine) as session:
        results = {row.result_id: row for row in session.scalars(
            select(AtomResult).where(AtomResult.job_id == job_id))}
        original, repaired = results[target["original_result_id"]], results[adopted["a1"]]
        assert len(results) == 3 and results[adopted["a0"]].atom_key == "a0"
        assert original.input_sha256 != repaired.input_sha256 == target["repair_input_sha256"]
        assert original.body["blocks"][1:] == repaired.body["blocks"][1:]
        assert original.body["blocks"][0]["markdown"] != repaired.body["blocks"][0]["markdown"] == REPAIRED_TEXT
    reference = note["markdown"].split("](noodlekb://", 1)[1].split(")", 1)[0]
    location = parse_source_ref("noodlekb://" + reference)
    read = service.read_revision(location.pop("file_id"), **location)
    assert read["revision_id"] == source["revision_id"] and read["view_id"] == source["view_id"]
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1


def test_repair_saved_then_restart_reuses_result_and_does_not_repeat_calls(quality_generation, monkeypatch):
    generator, service, _, model, _, job_id = quality_generation
    save_atom = generator.jobs.save_atom

    def save_and_interrupt(job, key, fingerprint, body, usage):
        atom = save_atom(job, key, fingerprint, body, usage)
        repair = generator.get_job(job)["progress"].get("repair")
        if repair is not None and repair["targets"]["a1"]["repair_input_sha256"] == fingerprint:
            raise ProcessInterrupted()
        return atom

    monkeypatch.setattr(generator.jobs, "save_atom", save_and_interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    assert model.calls == ALL_CALLS[:-1]
    assert count(service.engine, AtomResult) == 3 and count(service.engine, NoteRevision) == 0
    prepared = generator.get_job(job_id)["progress"]["repair"]
    with Session(service.engine) as session:
        repaired_id = session.scalar(select(AtomResult.result_id).where(
            AtomResult.input_sha256 == prepared["targets"]["a1"]["repair_input_sha256"]))

    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job_id)
    done = restarted.run(job_id)
    assert done["state"] == "COMPLETED" and model.calls == ALL_CALLS, done
    assert done["progress"]["repair"] == prepared
    assert done["progress"]["candidate"]["manifest"]["atoms"][1]["result_id"] == repaired_id
    assert count(service.engine, AtomResult) == 3
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1


def test_tampered_repair_record_cannot_publish(quality_generation, monkeypatch):
    generator, service, knowledge, model, _, job_id = quality_generation
    original_pdf = (knowledge / "book.pdf").read_bytes()

    def interrupt_before_publish(**_request):
        raise ProcessInterrupted()

    with monkeypatch.context() as patch:
        patch.setattr(generator.notes, "create_generated_note", interrupt_before_publish)
        with pytest.raises(ProcessInterrupted):
            generator.run(job_id)
    frozen = generator.get_job(job_id)["progress"]
    for field in ("original_result_id", "round", "trigger_review_sha256"):
        changed = deepcopy(frozen["repair"])
        if field == "original_result_id":
            changed["targets"]["a1"][field] = frozen["candidate"]["manifest"]["atoms"][0]["result_id"]
        elif field == "round":
            changed[field] = 2
        else:
            changed[field] = "0" * 64
        generator.jobs.change(job_id, progress={"repair": changed})
        failed = generator.run(job_id)
        assert failed["state"] == "FAILED", (field, failed)
        assert failed["error_code"] in {"GENERATION_PUBLICATION_INVALID", "GENERATION_INVALID_REPAIR"}, (field, failed)
        assert failed["progress"]["candidate"] == frozen["candidate"]
        assert count(service.engine, NoteRevision) == 0
    assert model.calls == ALL_CALLS
    assert (knowledge / "book.pdf").read_bytes() == original_pdf
    assert not (knowledge / NOTE_PATH).exists()


def test_second_blocker_is_durable_and_resume_spends_no_new_repair(quality_generation):
    generator, service, knowledge, model, _, job_id = quality_generation
    model.bad = "second_review"
    failed = generator.run(job_id)
    assert (failed["state"], failed["error_code"]) == ("FAILED", "GENERATION_REVIEW_BLOCKED"), failed
    progress = failed["progress"]
    assert progress["repair"]["round"] == 1 and progress["review"]["passed"] is False
    assert progress["review_input_sha256"] != progress["repair"]["trigger_review_input_sha256"]
    assert "candidate" not in progress

    generator.resume(job_id)
    replay = generator.run(job_id)
    assert (replay["state"], replay["error_code"]) == ("FAILED", "GENERATION_REVIEW_BLOCKED"), replay
    assert model.calls == ALL_CALLS and replay["progress"]["review"] == progress["review"]
    assert replay["progress"]["repair"] == progress["repair"]
    assert count(service.engine, AtomResult) == 3
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 0
    assert not (knowledge / NOTE_PATH).exists()


def test_repaired_note_receipt_recovery_does_not_call_model_or_republish(quality_generation, monkeypatch):
    generator, service, _, model, _, job_id = quality_generation

    def interrupt_after_commit(*_args):
        raise ProcessInterrupted()

    monkeypatch.setattr(generator, "_record_published", interrupt_after_commit)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    assert model.calls == ALL_CALLS
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1
    receipt = generator.notes.find_operation(generator.get_job(job_id)["progress"]["publication_key"])
    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    recovered = restarted.resume(job_id)
    assert recovered["state"] == "COMPLETED" and recovered["result"] == receipt["result"]
    assert model.calls == ALL_CALLS
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1
