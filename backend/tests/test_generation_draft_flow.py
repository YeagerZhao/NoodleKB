"""PostgreSQL recovery for received Section gap decisions."""
from copy import deepcopy

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.generation import GenerationService
from noodlekb.generation_models import AtomResult
from noodlekb.note_models import NoteOperation, NoteRevision
from test_note_generation import ProcessInterrupted, count
from test_pdf_ingest import FakeParser, complete, pdf_service
from test_section_generation import SectionModel

GAP = "The example asks a discussion question without supplying an answer."
CALLS_THROUGH_GAP = [("plan", None), ("draft", "a0"), ("draft", "a1"), ("gap_review", "a1")]


class GapSectionModel(SectionModel):
    profile_hash = "controlled-section-draft-gap"

    @property
    def gap_review_profile_hash(self):
        return "controlled-section-gap-review"

    def draft(self, atom_plan, material, before_send):
        body = super().draft(atom_plan, material, before_send)
        if atom_plan["atom_key"] == "a1":
            body["gaps"] = [GAP]
        return body

    def review_atom_gaps(self, atom_plan, material, raw_draft, before_send):
        assert before_send() is True and raw_draft["gaps"] == [GAP]
        self.calls.append(("gap_review", atom_plan["atom_key"]))
        blocked = self.bad == "required"
        return {"decisions": [{"gap_index": 1,
            "resolution": "unresolved_required" if blocked else "context_or_optional",
            "evidence_ids": [],
            "reason": "Required evidence is missing." if blocked else "This open question has no required answer."}]}


@pytest.fixture
def draft_generation(pdf_service):
    service, knowledge, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = GapSectionModel()
    generator = GenerationService(service, model)
    job = generator.submit_pdf(source["file_id"], "notes/draft-flow.md", "draft-flow")
    return generator, service, knowledge, model, job["job_id"]


def _results(service, job_id):
    with Session(service.engine) as session:
        return {row.atom_key: (row.result_id, row.input_sha256, row.content_sha256, row.body)
                for row in session.scalars(select(AtomResult).where(AtomResult.job_id == job_id))}


def test_received_gap_verdict_resumes_without_rewriting_draft(draft_generation, monkeypatch):
    generator, service, _, model, job_id = draft_generation
    change = generator.jobs.change
    interrupted = False

    def save_then_interrupt(job_id, **changes):
        nonlocal interrupted
        job = change(job_id, **changes)
        drafts = (changes.get("progress") or {}).get("atom_drafts", {})
        if not interrupted and "payload" in drafts.get("a1", {}).get("gap_review", {}):
            interrupted = True
            raise ProcessInterrupted()
        return job

    monkeypatch.setattr(generator.jobs, "change", save_then_interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    assert model.calls == CALLS_THROUGH_GAP
    before = _results(service, job_id)
    assert set(before) == {"a0"}
    assert count(service.engine, NoteRevision) == 0
    frozen = deepcopy(generator.get_job(job_id)["progress"]["atom_drafts"]["a1"])
    assert frozen["body"]["gaps"] == [GAP]
    assert frozen["gap_review"]["payload"]["decisions"][0]["resolution"] == "context_or_optional"

    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job_id)
    done = restarted.run(job_id)
    assert done["state"] == "COMPLETED", done
    assert model.calls == CALLS_THROUGH_GAP + [("review", None)]
    assert done["progress"]["atom_drafts"]["a1"] == frozen
    after = _results(service, job_id)
    assert set(after) == {"a0", "a1"} and after["a0"] == before["a0"]
    assert after["a1"][3] == frozen["body"] | {"gaps": []}
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1


def test_required_gap_stays_blocked_and_reuses_previous_atom(draft_generation):
    generator, service, knowledge, model, job_id = draft_generation
    model.bad = "required"
    failed = generator.run(job_id)
    assert (failed["state"], failed["error_code"]) == ("FAILED", "GENERATION_EVIDENCE_GAP"), failed
    before = _results(service, job_id)
    assert set(before) == {"a0"} and model.calls == CALLS_THROUGH_GAP
    frozen = deepcopy(failed["progress"]["atom_drafts"]["a1"])
    assert frozen["gap_review"]["payload"]["decisions"][0]["resolution"] == "unresolved_required"

    generator.resume(job_id)
    replay = generator.run(job_id)
    assert (replay["state"], replay["error_code"]) == ("FAILED", "GENERATION_EVIDENCE_GAP"), replay
    assert replay["progress"]["atom_drafts"]["a1"] == frozen
    assert model.calls == CALLS_THROUGH_GAP and _results(service, job_id) == before
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 0
    assert not (knowledge / "notes/draft-flow.md").exists()
