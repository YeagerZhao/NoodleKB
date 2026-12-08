"""Normal OWNER generation entry point, real model adapter, controlled providers."""

import json
import re
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from noodlekb import answers
from noodlekb.api import create_app
from noodlekb.answers import AnswerError
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION
from noodlekb.jobs.note_generation import NoteGenerationWorker
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.settings import Settings
from test_generation_visual_flow import FakeVision, VisualParser
from test_note_generation import count
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER, OWNER_KEY


def task(key, title, units):
    return {"atom_key": key, "title": title, "primary_unit_ids": [unit["unit_id"] for unit in units],
            "shared_unit_ids": [], "block_keys": [key + "-body"]}


def plan_for(material):
    units = material["units"]
    first = [unit for unit in units if unit["page"] == 1]
    middle = [unit for unit in units if unit["page"] == 2]
    last = [unit for unit in units if unit["page"] >= 3]
    return {"version": SECTION_PLAN_VERSION, "title": material["title"], "omissions": {}, "sections": [
        {"section_key": "introduction", "title": "Introduction", "question": "What is introduced?",
         "requires_sections": [], "tasks": [
             task("first", "First part", first[:1]), task("second", "Second part", first[1:]),
         ]},
        {"section_key": "middle", "title": "Middle", "question": "What follows?",
         "requires_sections": ["introduction"], "tasks": [task("middle-task", "Middle part", middle)]},
        {"section_key": "conclusion", "title": "Conclusion", "question": "How does this end?",
         "requires_sections": ["middle"], "tasks": [task("last", "Last part", last)]},
    ]}


class ScriptedResponses:
    def __init__(self, config, mode, calls):
        self.config, self.mode, self.calls = config, mode, calls

    def close(self):
        pass

    def generate(self, messages, *, before_send):
        assert before_send() is True
        request = json.loads(messages[-1]["content"])
        operation, inputs = request["operation"], request["inputs"]
        key = inputs.get("task", {}).get("atom_key")
        self.calls.append((operation, key))
        if operation == "plan":
            payload = plan_for(inputs["material"])
        elif operation == "draft":
            payload = self._draft(inputs["task"])
        elif operation == "review_candidate":
            payload = self._review(inputs)
        elif operation == "repair_task":
            assert self.mode == "repair-timeout" and key == "middle-task"
            assert inputs["target_block_keys"] == ["middle-task-body"]
            raise AnswerError("answer_timeout")
        else:
            pytest.fail(f"Unexpected provider operation: {operation}")
        return SimpleNamespace(payload=payload, usage={"total_tokens": 15}, elapsed_seconds=0, model="test-writer")

    def _draft(self, plan):
        key = plan["atom_key"]
        evidence = plan["primary_unit_ids"]
        gaps = []
        if key == "middle-task":
            if self.mode in {"draft-timeout", "draft-transport", "draft-http"}:
                code = {"draft-timeout": "answer_timeout", "draft-transport": "answer_transport_error",
                        "draft-http": "answer_provider_http_error"}[self.mode]
                raise AnswerError(code)
            if self.mode == "repair-timeout":
                evidence = evidence[:-1]
                gaps = ["A retained draft still needs a source explanation."]
        blocks = [
            {"block_key": block_key, "markdown": f"Initial draft for {block_key}.",
             "evidence_ids": evidence[index::len(plan["block_keys"])]}
            for index, block_key in enumerate(plan["block_keys"])
        ]
        return {"atom_key": key, "title": plan["title"], "blocks": blocks, "gaps": gaps}

    def _review(self, inputs):
        assert "Initial draft for last-body." in inputs["markdown"]
        keys = [entry["atom_key"] for entry in inputs["blocks"]]
        issues = []
        if self.mode == "repair-timeout":
            assert "Initial draft for middle-task-body." in inputs["markdown"]
            middle = next(entry for entry in inputs["blocks"] if entry["atom_key"] == "middle-task")
            issues = [{"rule_id": "source-explanation", "severity": "blocker", "atom_key": "middle-task",
                       "location": "middle-task-body", "evidence_ids": middle["blocks"][0]["evidence_ids"],
                       "evidence": "The current explanation is incomplete.", "suggestion": "Explain the missing context."}]
        return {"passed": not issues, "checked_atom_keys": keys, "issues": issues}


class LocalVision(FakeVision):
    def close(self):
        pass


@pytest.fixture
def endpoint(database, roots, monkeypatch):
    @contextmanager
    def open_endpoint(mode="normal", *, with_vision=False):
        root, data = roots
        calls = []
        monkeypatch.setattr(answers, "AnswerClient", lambda config: ScriptedResponses(config, mode, calls))
        def historic_model(client, **config):
            return GenerationModel(client, **(config | {"workflow_v4": False}))
        monkeypatch.setattr("noodlekb.api.GenerationModel", historic_model)
        monkeypatch.setattr(NoteGenerationWorker, "start", lambda worker: None)
        vision, vision_settings = None, {}
        if with_vision:
            vision = LocalVision()
            monkeypatch.setattr("noodlekb.api.VisionClient", lambda config: vision)
            vision_settings = {"vision_api_key": "fixture-vision-key", "vision_base_url": "https://vision.invalid/v1",
                               "vision_model": "fixture-vision", "vision_allow_cloud": True}
        app = create_app(Settings(
            database.url.render_as_string(hide_password=False), root, data, OWNER_KEY,
            answer_api_key="fixture-answer-key", answer_base_url="https://writer.invalid/v1",
            answer_model="test-writer", answer_allow_generation_cloud=True, **vision_settings))
        with TestClient(app) as client:
            original = root / "lecture.pdf"
            original.write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
            service = client.app.state.service
            parser = VisualParser() if with_vision else FakeParser()
            source = complete(service, parser, service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
            generator = client.app.state.generation
            assert isinstance(generator.model, GenerationModel)
            assert generator.model.writing_granularity == "section"
            assert generator.model.quality_version == BEST_EFFORT_QUALITY_VERSION
            yield SimpleNamespace(client=client, service=service, source=source, generator=generator,
                                  calls=calls, vision=vision, original=original)
    return open_endpoint


def submit(flow):
    response = flow.client.post("/v1/note-generation", headers=OWNER, json={
        "source_file_id": flow.source["file_id"], "relative_path": "notes/lecture.md",
        "idempotency_key": "single-review-section", "allow_visual_cloud": flow.vision is not None,
    })
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


def saved_note(flow, done):
    assert done["state"] == "COMPLETED", done.get("error_code")
    response = flow.client.get(f'/v1/notes/{done["result"]["note_id"]}', headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


def assert_fixed_pages(flow, note):
    assert "noodlekb://" not in note["markdown"]
    manifest = note["assembly_manifest"]
    source = manifest["source"]
    assert all(source[key] == flow.source[key] for key in ("file_id", "revision_id", "view_id"))
    assert manifest["source_pages"] == list(range(1, flow.source["page_count"] + 1))
    for page in manifest["source_pages"]:
        readback = flow.service.read_revision(source["file_id"], revision_id=source["revision_id"],
                                             view_id=source["view_id"], page=page)
        assert readback["page"] == page and (readback["blocks"] or readback["visuals"])


EXPECTED_WRITES = [("plan", None), ("draft", "first"), ("draft", "middle-task"), ("draft", "last")]
EXPECTED_REVIEW = [*EXPECTED_WRITES, ("review_candidate", None)]


def test_normal_entry_merges_tasks_reads_fixed_visuals_and_publishes_once(endpoint):
    with endpoint(with_vision=True) as flow:
        job_id = submit(flow)
        done = flow.generator.run(job_id)
        note = saved_note(flow, done)
        assert flow.vision.calls == [1, 2]
        assert flow.calls == EXPECTED_REVIEW
        plan = done["progress"]["plan"]
        assert len(done["progress"]["plan_draft"]["sections"][0]["tasks"]) == 2
        assert [len(section["tasks"]) for section in plan["sections"]] == [1, 1, 1]
        assert "Initial draft for first-body." in note["markdown"]
        assert "Initial draft for second-body." in note["markdown"]
        assert_fixed_pages(flow, note)
        assert submit(flow) == job_id and flow.generator.run(job_id)["result"] == done["result"]
        assert flow.calls == EXPECTED_REVIEW
        assert count(flow.service.engine, NoteRevision) == count(flow.service.engine, NoteOperation) == 1


def test_one_failed_content_repair_keeps_initial_draft_and_later_sections(endpoint):
    with endpoint("repair-timeout") as flow:
        done = flow.generator.run(submit(flow))
        note = saved_note(flow, done)
        assert flow.calls == [*EXPECTED_REVIEW, ("repair_task", "middle-task")]
        assert done["progress"]["advisory_review"]["report"]["passed"] is False
        assert done["progress"]["advisory_repair"]["status"] == "failed"
        assert done["progress"]["advisory_repair"]["error_code"] == "GENERATION_ANSWER_TIMEOUT"
        assert "Initial draft for middle-task-body." in note["markdown"]
        assert "A retained draft still needs a source explanation." not in note["markdown"]
        assert any("A retained draft still needs a source explanation." in item["text"]
                   for item in done["progress"].get("reported_gaps", []))
        assert note["assembly_manifest"]["delivery"]["advisory"]["atom_keys"] == ["middle-task"]
        assert note["assembly_manifest"]["delivery"]["advisory"]["status"] == "repair_failed"
        assert note["assembly_manifest"]["delivery"]["status"] == "partial"
        assert "Initial draft for last-body." in note["markdown"]


@pytest.mark.parametrize("mode,error_code", [
    ("draft-timeout", "GENERATION_ANSWER_TIMEOUT"),
    ("draft-transport", "GENERATION_ANSWER_TRANSPORT_ERROR"),
    ("draft-http", "GENERATION_ANSWER_PROVIDER_HTTP_ERROR"),
])
def test_missing_middle_draft_keeps_fixed_recovery_location_and_continues(endpoint, mode, error_code):
    with endpoint(mode) as flow:
        done = flow.generator.run(submit(flow))
        note = saved_note(flow, done)
        assert flow.calls == EXPECTED_REVIEW
        assert "Initial draft for middle-task-body." not in note["markdown"]
        assert "本节有内容未能生成" in note["markdown"]
        assert "待补原文 PDF 第 2 页" not in note["markdown"]
        assert note["assembly_manifest"]["delivery"]["placeholders"][0]["pages"] == [2]
        assert "Initial draft for last-body." in note["markdown"]
        assert done["progress"]["section_failures"] == [{
            "section_key": "middle", "atom_keys": ["middle-task"], "pages": [2],
            "error_code": error_code,
        }]
        assert note["assembly_manifest"]["delivery"]["status"] == "partial"
        assert_fixed_pages(flow, note)


def test_source_revision_change_stops_before_writing_or_publishing(endpoint):
    with endpoint() as flow:
        job_id = submit(flow)
        flow.original.write_bytes(flow.original.read_bytes() + b"\n% separate physical revision\n")
        new = flow.service.sync_pdf("lecture.pdf", allow_cloud=True)
        assert new["revision_id"] != flow.source["revision_id"]
        done = flow.generator.run(job_id)
        assert done["state"] == "FAILED" and done["error_code"]
        assert flow.calls == []
        assert count(flow.service.engine, NoteRevision) == count(flow.service.engine, NoteOperation) == 0


@pytest.mark.parametrize("frozen", [True, False], ids=["frozen-candidate","unfinished-draft"])
def test_phase_b_upgrade_recovers_frozen_bytes_without_rewriting_old_checkpoints(endpoint, monkeypatch, frozen):
    from copy import copy
    from test_note_generation import ProcessInterrupted
    from noodlekb.errors import KnowledgeError

    with endpoint() as flow:
        generator = flow.generator
        job_id = submit(flow)
        def interrupt(*_):
            raise ProcessInterrupted()
        target = "_publish_candidate" if frozen else "_after_atom"
        with monkeypatch.context() as patch:
            patch.setattr(generator, target, interrupt)
            with pytest.raises(ProcessInterrupted):
                generator.run(job_id)
        old = generator.get_job(job_id)
        calls = list(flow.calls)
        assert ("candidate" in old["progress"]) is frozen
        upgraded = copy(generator.model)
        upgraded.workflow_v4 = True
        assert upgraded.profile_hash != old["input"]["model_profile_hash"]
        generator.model = upgraded
        if frozen:
            generator.resume(job_id)
            result = generator.run(job_id)
            note = saved_note(flow, result)
            assert note["content_sha256"] == old["progress"]["candidate"]["sha256"]
            assert generator.run(job_id)["result"] == result["result"]
            assert count(flow.service.engine, NoteRevision) == 1
        else:
            with pytest.raises(KnowledgeError) as stopped:
                generator.resume(job_id)
            assert stopped.value.code == "GENERATION_PROFILE_CHANGED"
            kept = generator.get_job(job_id)
            assert kept["progress"]["atom_drafts"] == old["progress"]["atom_drafts"]
            assert count(flow.service.engine, NoteRevision) == 0
        assert flow.calls == calls


def test_generation_ledger_rejects_noncurrent_attempt_under_transaction(endpoint):
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_contracts import canonical_hash
    from noodlekb.generation_models import AtomResult

    with endpoint() as flow:
        job_id = submit(flow)
        jobs = flow.generator.jobs
        jobs.change(job_id, state="RUNNING", progress={"attempt_id": "B"})
        sha = canonical_hash("same frozen task")
        latest = jobs.save_atom(job_id, "atom", sha, {"result": "B"}, "unknown", attempt_id="B")
        with pytest.raises(KnowledgeError) as expired:
            jobs.save_atom(job_id, "atom", sha, {"result": "late A"}, "unknown", attempt_id="A")
        assert expired.value.code == "GENERATION_STOPPED"
        assert jobs.atom(job_id, "atom", sha) == latest
        assert jobs.save_atom(job_id, "atom", sha, {"result": "duplicate B"}, "unknown", attempt_id="B") == latest
        assert count(flow.service.engine, AtomResult) == 1
