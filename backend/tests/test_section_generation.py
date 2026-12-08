"""Section-first jobs reuse G1/G3-A with controlled providers only."""
from copy import deepcopy

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.generation import GenerationService
from noodlekb.generation_models import AtomResult, GenerationJob
from noodlekb.generation_planning import (SECTION_PLAN_VERSION, SECTION_RENDER_POLICY, compiled_atoms)
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.notes import NoteService
from noodlekb.source_refs import parse_source_ref
from test_note_generation import FakeGenerationModel, ProcessInterrupted
from test_pdf_ingest import FakeParser, complete, pdf_service


class SectionModel(FakeGenerationModel):
    profile_hash = "controlled-section-model-v2"
    plan_version = SECTION_PLAN_VERSION

    def plan(self, material, before_send):
        old = super().plan(material, before_send)
        tasks = []
        for index, atom in enumerate(old["atoms"]):
            tasks.append({"atom_key": atom["atom_key"], "title": atom["title"],
                "primary_unit_ids": atom["evidence_ids"],
                "shared_unit_ids": [] if index == 0 else [old["atoms"][0]["evidence_ids"][0]],
                "block_keys": ["definition"] if index == 0 else ["projection", "norm", "combine"]})
        return {"version": SECTION_PLAN_VERSION, "title": material["title"], "sections": [
            {"section_key": "setting", "title": "Setting", "question": "What is established?",
             "requires_sections": [], "tasks": [tasks[0]]},
            {"section_key": "argument", "title": "Complete argument", "question": "Why does it hold?",
             "requires_sections": ["setting"], "tasks": tasks[1:]}], "omissions": {}}

    def draft(self, atom_plan, material, before_send):
        before_send()
        self.calls.append(("draft", atom_plan["atom_key"]))
        text = "\n\n".join(u["text"] for u in material["units"] if u["unit_id"] in atom_plan["primary_unit_ids"])
        return {"atom_key": atom_plan["atom_key"], "title": atom_plan["title"], "blocks": [
            {"block_key": key, "markdown": text, "evidence_ids": list(atom_plan["primary_unit_ids"])}
            for key in atom_plan["block_keys"]], "gaps": []}


@pytest.fixture
def section_generation(pdf_service):
    service, _, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = SectionModel()
    generator = GenerationService(service, model)
    job = generator.submit_pdf(source["file_id"], "notes/sections.md", "section-job")
    return generator, service, model, source, job


def test_v2_jsonb_restart_reuses_plan_and_atom_and_publishes_fixed_refs(section_generation, monkeypatch):
    generator, service, model, source, job = section_generation
    monkeypatch.setattr(generator, "_after_atom", lambda *_: (_ for _ in ()).throw(ProcessInterrupted()))
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    frozen = generator.get_job(job["job_id"])["progress"]["plan"]
    assert frozen["version"] == SECTION_PLAN_VERSION and "atoms" not in frozen
    with Session(service.engine) as session:
        first_id = session.scalar(select(AtomResult.result_id))
    service.stop(); service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job["job_id"])
    done = restarted.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    assert model.calls == [("plan", None), ("draft", "a0"), ("draft", "a1"), ("review", None)]
    assert done["progress"]["plan"] == frozen
    assert done["progress"]["candidate"]["render_policy"] == SECTION_RENDER_POLICY
    saved = NoteService(service).read_note(done["result"]["note_id"])
    manifest = saved["assembly_manifest"]
    assert manifest["version"] == "generation-v2"
    assert [s["atom_keys"] for s in manifest["sections"]] == [["a0"], ["a1"]]
    assert "<!-- noodlekb-block:argument/a1/projection -->" in saved["markdown"]
    assert "<!-- noodlekb-block:argument/a1/norm -->" in saved["markdown"]
    assert "<!-- noodlekb-block:argument/a1/combine -->" in saved["markdown"]
    with Session(service.engine) as session:
        assert session.get(AtomResult, first_id) is not None
        assert session.scalar(select(func.count()).select_from(AtomResult)) == 2
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 1
    reference = saved["markdown"].split("](noodlekb://", 1)[1].split(")", 1)[0]
    location = parse_source_ref("noodlekb://" + reference)
    read = service.read_revision(location.pop("file_id"), **location)
    assert read["revision_id"] == source["revision_id"] and read["view_id"] == source["view_id"]


def test_v2_published_receipt_resume_does_not_run_model_or_duplicate_revision(section_generation, monkeypatch):
    generator, service, model, _, job = section_generation
    monkeypatch.setattr(generator, "_record_published", lambda *_: (_ for _ in ()).throw(ProcessInterrupted()))
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    calls = list(model.calls)
    service.stop(); service.start()
    restarted = GenerationService(service, model)
    result = restarted.resume(job["job_id"])
    assert result["state"] == "COMPLETED" and model.calls == calls
    with Session(service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 1
        assert session.scalar(select(func.count()).select_from(NoteOperation)) == 1


@pytest.mark.parametrize("change", ["manifest", "render_policy"])
def test_v2_cannot_publish_under_v1_manifest_or_legacy_render(section_generation, monkeypatch, change):
    generator, service, model, _, job = section_generation
    with monkeypatch.context() as patch:
        patch.setattr(generator.notes, "create_generated_note", lambda **_: (_ for _ in ()).throw(ProcessInterrupted()))
        with pytest.raises(ProcessInterrupted):
            generator.run(job["job_id"])
    with service.job_transaction() as session:
        row = session.get(GenerationJob, job["job_id"])
        progress = deepcopy(row.progress)
        if change == "manifest":
            progress["candidate"]["manifest"]["version"] = "generation-v1"
        else:
            progress["candidate"].pop("render_policy")
        row.progress = progress
    calls = list(model.calls)
    result = generator.run(job["job_id"])
    assert result["state"] == "FAILED" and result["error_code"] == "GENERATION_PUBLICATION_INVALID", result
    assert model.calls == calls
    with Session(service.engine) as session:
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 0
