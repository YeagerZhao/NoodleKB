"""First G3-B slice: durable Atoms and G3-A publication recovery, no cloud."""
from copy import deepcopy

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.access import Actor
from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.generation import GenerationService
from noodlekb.generation_models import AtomResult, GenerationJob
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.notes import NoteService
from noodlekb.source_refs import parse_source_ref
from test_pdf_ingest import FakeParser, complete, pdf_service


class ProcessInterrupted(BaseException):
    """A process loss is not a normal provider/application error."""


class FakeGenerationModel:
    requires_cloud = False
    profile_hash = "controlled-lecture-model-v1"

    def __init__(self, bad=None):
        self.calls, self.bad = [], bad

    def plan(self, material, before_send):
        assert before_send() is not False
        self.calls.append(("plan", None))
        units = material["units"]
        half = max(1, len(units) // 2)
        groups = [units[:half], units[half:]]
        atoms = [{"atom_key": f"a{i}", "title": f"Learning question {i + 1}",
                  "evidence_ids": [u["unit_id"] for u in group]} for i, group in enumerate(groups) if group]
        return {"title": material["title"], "atoms": atoms,
                "assignments": {unit: a["atom_key"] for a in atoms for unit in a["evidence_ids"]}, "omissions": {}}

    def draft(self, atom_plan, material, before_send):
        assert before_send() is not False
        key = atom_plan["atom_key"]
        self.calls.append(("draft", key))
        evidence = list(atom_plan["evidence_ids"])
        text = "\n\n".join(u["text"] for u in material["units"] if u["unit_id"] in evidence)
        if self.bad == "evidence":
            evidence.append("invented-source-unit")
        return {"atom_key": key, "title": atom_plan["title"],
                "blocks": [{"markdown": text, "evidence_ids": evidence}],
                "gaps": ["Required formula condition absent"] if self.bad == "gap" else []}

    def review(self, material, bodies, before_send):
        assert before_send() is not False
        self.calls.append(("review", None))
        issues = []
        if self.bad == "review":
            issues = [{"rule_id": "SOURCE_SUPPORT", "severity": "blocker", "atom_key": bodies[0]["atom_key"],
                "location": "blocks[0]", "evidence_ids": [material["units"][0]["unit_id"]],
                "evidence": "Controlled review found unsupported statement", "suggestion": "Remove unsupported claim"}]
        return {"passed": not issues, "checked_atom_keys": [a["atom_key"] for a in bodies], "issues": issues}


@pytest.fixture
def generation(pdf_service):
    service, knowledge, data = pdf_service
    submitted = service.sync_pdf("book.pdf", allow_cloud=True)
    source = complete(service, FakeParser(), submitted["job_id"])
    model = FakeGenerationModel()
    return GenerationService(service, model), service, source, model, knowledge


def submit(generation, key="lecture", path="notes/lecture.md"):
    generator, _, source, _, _ = generation
    return generator.submit_pdf(source["file_id"], path, key)


def count(engine, model):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model))


def test_completed_atom_survives_service_restart_without_replanning(generation, monkeypatch):
    generator, service, source, model, knowledge = generation
    job = submit(generation)
    monkeypatch.setattr(generator, "_after_atom", lambda *_: (_ for _ in ()).throw(ProcessInterrupted()))
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    assert count(service.engine, AtomResult) == 1
    assert model.calls == [("plan", None), ("draft", "a0")]
    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job["job_id"])
    done = restarted.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    assert model.calls == [("plan", None), ("draft", "a0"), ("draft", "a1"), ("review", None)]
    assert count(service.engine, AtomResult) == 2
    assert count(service.engine, NoteRevision) == 1
    receipt = done["result"]
    saved = NoteService(service).read_note(receipt["note_id"])
    assert saved["source_revision_id"] == source["revision_id"]
    assert saved["source_view_id"] == source["view_id"]
    assert (knowledge / "notes/lecture.md").read_text(encoding="utf-8") == saved["markdown"]
    with Session(service.engine) as session:
        frozen = deepcopy(session.get(GenerationJob, job["job_id"]).input)
    assert frozen["revision_id"] == source["revision_id"] and frozen["view_id"] == source["view_id"]
    # Read a compiler-generated fixed citation through the established G1 path.
    ref = saved["markdown"].split("](noodlekb://", 1)[1].split(")", 1)[0]
    location = parse_source_ref("noodlekb://" + ref)
    page = service.read_revision(location.pop("file_id"), **location)
    assert page["revision_id"] == source["revision_id"] and page["blocks"]


def test_published_note_without_job_receipt_recovers_same_g3a_operation(generation, monkeypatch):
    generator, service, _, model, _ = generation
    job = submit(generation)
    monkeypatch.setattr(generator, "_record_published", lambda *_: (_ for _ in ()).throw(ProcessInterrupted()))
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1
    calls = list(model.calls)
    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job["job_id"])
    done = restarted.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    assert model.calls == calls
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1
    assert restarted.run(job["job_id"])["result"] == done["result"]


@pytest.mark.parametrize("bad,code", [("evidence", "GENERATION_INVALID_EVIDENCE"),
    ("gap", "GENERATION_EVIDENCE_GAP"), ("review", "GENERATION_REVIEW_BLOCKED")])
def test_illegal_evidence_and_missing_conditions_never_publish(generation, bad, code):
    generator, service, _, model, knowledge = generation
    model.bad = bad
    result = generator.run(submit(generation)["job_id"])
    assert result["state"] == "FAILED" and result["error_code"] == code, result
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 0
    assert not (knowledge / "notes/lecture.md").exists()


@pytest.mark.parametrize("change", ["revision", "withdrawn", "model"])
def test_frozen_source_and_model_changes_stop_before_new_calls(generation, change):
    generator, service, source, model, knowledge = generation
    job = submit(generation)
    if change == "revision":
        path = knowledge / "book.pdf"
        path.write_bytes(path.read_bytes() + b"\n% new controlled source revision\n")
        assert service.sync_pdf("book.pdf", allow_cloud=True)["revision_id"] != source["revision_id"]
    elif change == "withdrawn":
        (knowledge / "book.pdf").unlink()
        assert sync_folder(service)["withdrawn"]
    else:
        model.profile_hash = "changed-model-input"
    result = generator.run(job["job_id"])
    assert result["state"] == "FAILED" and result["error_code"], result
    assert model.calls == [] and count(service.engine, NoteRevision) == 0


def test_submit_replay_lookup_and_conflicting_idempotency_payload(generation):
    generator, service, source, model, _ = generation
    first = submit(generation)
    assert submit(generation)["job_id"] == first["job_id"]
    assert generator.get_job(first["job_id"])["job_id"] == first["job_id"]
    assert generator.find_job("lecture")["job_id"] == first["job_id"]
    with pytest.raises(KnowledgeError) as conflict:
        generator.submit_pdf(source["file_id"], "notes/other.md", "lecture")
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(KnowledgeError) as denied:
        generator.submit_pdf(source["file_id"], "notes/reader.md", "reader", actor=Actor("reader"))
    assert denied.value.code == "OWNER_REQUIRED"
    assert count(service.engine, GenerationJob) == 1 and model.calls == []



def test_stop_after_current_call_does_not_start_next_atom_or_publish(generation):
    generator, service, _, model, knowledge = generation
    original = model.draft
    def draft(*args, **kwargs):
        value = original(*args, **kwargs)
        generator.stop_requested = lambda: True
        return value
    model.draft = draft
    result = generator.run(submit(generation)["job_id"])
    assert result["state"] == "FAILED" and result["error_code"] == "GENERATION_STOPPED"
    assert model.calls == [("plan", None), ("draft", "a0")]
    assert count(service.engine, NoteRevision) == 0


def test_unrelated_note_operation_cannot_be_adopted_as_generated_receipt(generation):
    generator, service, source, model, _ = generation
    job = submit(generation)
    key = job["progress"]["publication_key"]
    NoteService(service).create_note(idempotency_key=key, relative_path="notes/unrelated.md",
        title="Human note", markdown="# This is not the generated candidate\n",
        source_file_id=source["file_id"], source_revision_id=source["revision_id"],
        source_view_id=source["view_id"], source_scope={"page_start": 1, "page_end": 1})
    with pytest.raises(KnowledgeError) as error:
        generator.run(job["job_id"])
    assert error.value.code == "GENERATION_PUBLICATION_CONFLICT"
    assert generator.get_job(job["job_id"])["state"] == "FAILED"
    assert model.calls == [] and count(service.engine, AtomResult) == 0
