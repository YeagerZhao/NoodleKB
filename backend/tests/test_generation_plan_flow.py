"""PostgreSQL checkpoint acceptance for a received plan coverage patch."""
from copy import deepcopy

import pytest

from noodlekb.generation import GenerationService
from noodlekb.generation_planning import compiled_atoms
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.source_refs import parse_source_ref
from test_note_generation import ProcessInterrupted, count
from test_pdf_ingest import FakeParser, complete, pdf_service
from test_section_generation import SectionModel


class PlanRepairModel(SectionModel):
    profile_hash = "controlled-plan-coverage-patch"

    def plan(self, material, before_send):
        draft = super().plan(material, before_send)
        task = draft["sections"][-1]["tasks"][0]
        text = {unit["unit_id"] for unit in material["units"] if unit["kind"] == "text"}
        self.missing = next(key for key in task["primary_unit_ids"] if key in text)
        self.target = task["atom_key"]
        task["primary_unit_ids"].remove(self.missing)
        return draft

    def repair_plan_coverage(self, material, draft, missing_ids, before_send):
        assert before_send() is True
        assert missing_ids == [self.missing]
        self.calls.append(("plan_coverage", self.target))
        return {"assignments": {self.missing: self.target}}


def test_received_plan_patch_survives_restart_and_publishes_fixed_source(pdf_service, monkeypatch):
    service, _, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = PlanRepairModel()
    generator = GenerationService(service, model)
    job = generator.submit_pdf(source["file_id"], "notes/plan-coverage.md", "plan-coverage-flow")
    original_change = generator.jobs.change

    def save_then_interrupt(job_id, **changes):
        stored = original_change(job_id, **changes)
        if "payload" in (changes.get("progress") or {}).get("plan_repair", {}):
            raise ProcessInterrupted()
        return stored

    monkeypatch.setattr(generator.jobs, "change", save_then_interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    assert model.calls == [("plan", None), ("plan_coverage", model.target)]
    frozen = deepcopy(generator.get_job(job["job_id"])["progress"])
    assert "plan" not in frozen
    assert frozen["plan_repair"]["payload"] == {"assignments": {model.missing: model.target}}
    assert all(model.missing not in task["primary_unit_ids"] for task in compiled_atoms(frozen["plan_draft"]))

    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job["job_id"])
    result = restarted.run(job["job_id"])
    assert result["state"] == "COMPLETED", result
    assert model.calls == [("plan", None), ("plan_coverage", model.target),
                           ("draft", "a0"), ("draft", "a1"), ("review", None)]
    progress = result["progress"]
    assert progress["plan_draft"] == frozen["plan_draft"]
    assert progress["plan_repair"] == frozen["plan_repair"]
    target = next(task for task in compiled_atoms(progress["plan"]) if task["atom_key"] == model.target)
    assert model.missing in target["primary_unit_ids"]
    assert sum(model.missing in task["primary_unit_ids"] for task in compiled_atoms(progress["plan"])) == 1

    saved = restarted.notes.read_note(result["result"]["note_id"])
    reference = saved["markdown"].split("](noodlekb://", 1)[1].split(")", 1)[0]
    location = parse_source_ref("noodlekb://" + reference)
    fixed = service.read_revision(location.pop("file_id"), **location)
    assert fixed["revision_id"] == source["revision_id"] and fixed["view_id"] == source["view_id"]
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1
