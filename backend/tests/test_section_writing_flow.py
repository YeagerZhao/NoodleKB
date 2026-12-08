"""PostgreSQL recovery for the finalized Section writing task shape."""
from copy import deepcopy

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.generation import GenerationService
from noodlekb.generation_models import AtomResult
from noodlekb.generation_section_tasks import SECTION_TASK_POLICY_VERSION, prepare_section_tasks
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.source_refs import parse_source_ref
from test_note_generation import ProcessInterrupted, count
from test_pdf_ingest import FakeParser, complete, pdf_service
from test_section_generation import SectionModel

DONE_CALLS = [("plan", None), ("draft", "a0"), ("draft", "a1"), ("review", None)]


class SectionWritingModel(SectionModel):
    profile_hash = "controlled-section-writing"
    writing_granularity = "section"

    def __init__(self):
        super().__init__()
        self.preparations = 0

    def plan(self, material, before_send):
        plan = super().plan(material, before_send)
        section = plan["sections"][0]
        original = section["tasks"][0]
        first, *remaining = original["primary_unit_ids"]
        assert remaining
        section["tasks"] = [original | {"primary_unit_ids": [first]}, original | {
            "atom_key": "a0-tail", "title": "Continue the setting", "primary_unit_ids": remaining,
        }]
        return plan

    def prepare_plan(self, plan, material):
        self.preparations += 1
        return prepare_section_tasks(plan, material, self.assess_draft_budget)

    def assess_draft_budget(self, task, material):
        return {"fits_input": True, "fits_output": True,
                "input_reference_count": len(task["primary_unit_ids"]), "input_limit": 100,
                "output_reference_count": len(task["block_keys"]), "output_limit": 100}


@pytest.fixture
def section_writing(pdf_service):
    service, _, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = SectionWritingModel()
    generator = GenerationService(service, model)
    job = generator.submit_pdf(source["file_id"], "notes/section-writing.md", "section-writing-flow")
    return generator, service, model, source, job["job_id"]


def test_section_write_survives_restart_with_original_draft_and_mapping(section_writing, monkeypatch):
    generator, service, model, source, job_id = section_writing

    def interrupt_after_first(_job_id, key):
        assert key == "a0"
        raise ProcessInterrupted()

    monkeypatch.setattr(generator, "_after_atom", interrupt_after_first)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    assert model.calls == DONE_CALLS[:2] and model.preparations == 1
    frozen = deepcopy(generator.get_job(job_id)["progress"])
    original_tasks = frozen["plan_draft"]["sections"][0]["tasks"]
    assert [task["atom_key"] for task in original_tasks] == ["a0", "a0-tail"]
    assert [task["atom_key"] for task in frozen["plan"]["sections"][0]["tasks"]] == ["a0"]
    assert frozen["section_writing"]["policy_version"] == SECTION_TASK_POLICY_VERSION
    group = frozen["section_writing"]["sections"][0]["groups"][0]
    assert group["mapping"][1] == {"old_atom_key": "a0-tail", "new_atom_key": "a0",
        "blocks": [{"old_block_key": "definition", "new_block_key": "definition-2"}]}
    with Session(service.engine) as session:
        first_id = session.scalar(select(AtomResult.result_id).where(AtomResult.job_id == job_id))
    assert first_id is not None and count(service.engine, AtomResult) == 1

    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job_id)
    done = restarted.run(job_id)
    assert done["state"] == "COMPLETED", done
    assert model.calls == DONE_CALLS and model.preparations == 1
    for field in ("plan_draft", "plan", "section_writing"):
        assert done["progress"][field] == frozen[field]

    saved = restarted.notes.read_note(done["result"]["note_id"])
    manifest = saved["assembly_manifest"]
    assert [section["atom_keys"] for section in manifest["sections"]] == [["a0"], ["a1"]]
    assert manifest["atoms"][0]["result_id"] == first_id
    marker = "<!-- noodlekb-block:setting/a0/definition-2 -->"
    tail = saved["markdown"].split(marker, 1)[1]
    block = tail.split("<!-- noodlekb-block:", 1)[0].split("\n## ", 1)[0]
    reference = block.split("](noodlekb://", 1)[1].split(")", 1)[0]
    location = parse_source_ref("noodlekb://" + reference)
    material = service.read_revision(location.pop("file_id"), **location)
    assert material["revision_id"] == source["revision_id"] and material["view_id"] == source["view_id"]
    assert count(service.engine, AtomResult) == 2
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1


def test_section_write_recovers_completed_publication_without_new_operation(section_writing, monkeypatch):
    generator, service, model, _, job_id = section_writing

    def interrupt_before_receipt(*_args):
        raise ProcessInterrupted()

    monkeypatch.setattr(generator, "_record_published", interrupt_before_receipt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    assert model.calls == DONE_CALLS and model.preparations == 1
    interrupted = generator.get_job(job_id)
    publication_key = interrupted["progress"]["publication_key"]
    assert interrupted["result"] is None
    receipt = generator.notes.find_operation(publication_key)
    assert receipt["state"] == "COMPLETED"
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1

    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    recovered = restarted.resume(job_id)
    assert recovered["state"] == "COMPLETED" and recovered["result"] == receipt["result"]
    assert recovered["progress"]["publication_key"] == publication_key
    assert restarted.run(job_id)["result"] == receipt["result"]
    assert model.calls == DONE_CALLS and model.preparations == 1
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1
