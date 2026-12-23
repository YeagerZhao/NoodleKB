"""Exercise the real JSON decoder and per-section recovery with an in-memory transport."""
import json

import httpx
import pytest

from noodlekb.answers import AnswerClient, AnswerConfig
from noodlekb.generation import GenerationService
from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY, outcome_projection
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from test_generation_workflow_v4 import draft
from test_pdf_ingest import FakeParser, complete, pdf_service


def test_unlocated_review_reports_count_without_leaking_review_text():
    feedback = outcome_projection({"progress": {"advisory_review": {
        "status": "received", "unlocated_issues": [{"evidence": "private example"}],
    }}})["feedback"]
    assert any("1 条意见无法定位" in note for note in feedback)
    assert "private" not in str(feedback)


@pytest.mark.parametrize("failure,expected_sends,complete_note", [
    ("json", 2, True), ("schema", 2, True), ("repeat", 2, False),
    ("references", 2, True), ("unknown-id", 2, False),
    ("refusal", 1, False), ("length", 2, True), ("authentication", 1, False),
])
def test_only_recoverable_draft_is_retried_before_review(pdf_service, failure, expected_sends, complete_note):
    service, _, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    service.allow_generation_cloud = True
    calls = []
    good = []

    def handle(request):
        body = json.loads(request.content)
        wire = json.loads(body["messages"][-1]["content"])
        op, inputs = wire["operation"], wire["inputs"]
        assert body["max_tokens"] == (16000 if op == "draft" else 4096)
        choice = {"finish_reason": "stop"}
        if op == "plan":
            calls.append(op)
            payload = {"version": "atomic-section-outline-v1", "title": "Fixture", "atomics": [
                {"title": f"Part {i}", "question": f"What is part {i}?", "start_anchor": card["anchor"],
                 "goal": {"goal_id": f"g-{i}", "must_cover": [f"Explain part {i}"]}}
                for i, card in enumerate(inputs["page_cards"][:2], 1)]}
        elif op == "draft":
            task = inputs["task"]
            key = task["atom_key"]
            calls.append(key)
            if failure == "length" and key == "atomic-02" and calls.count(key) == 2:
                assert "prior response reached" in inputs["instructions"]
            if failure in {"json", "repeat"} and key == "atomic-02" and calls.count(key) == 2:
                assert "not a valid JSON object" in inputs["instructions"]
            if failure in ("references", "unknown-id") and key == "atomic-02":
                payload = draft(task)
                if calls.count(key) == 1:
                    citation = "p300-b222"
                else:
                    first = inputs["units"][0]
                    assert first["unit_id"] in task["evidence_ids"]
                    citation = first["cite_as"] if failure == "references" else "S9999"
                    if failure == "references":
                        good.append(key)
                payload["blocks"][0]["evidence_ids"] = [citation]
                return httpx.Response(200, json={"choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(payload)}}]})
            if key == "atomic-02" and (calls.count(key) == 1 or failure == "repeat"):
                if failure == "authentication":
                    return httpx.Response(401)
                if failure == "refusal":
                    choice["message"] = {"refusal": "private example"}
                elif failure == "schema":
                    choice["message"] = {"content": "{}"}
                else:
                    if failure == "length":
                        choice["finish_reason"] = "length"
                    choice["message"] = {"content": '{"markdown": "private example'}
                return httpx.Response(200, json={"choices": [choice]})
            good.append(key)
            payload = draft(task)
        else:
            calls.append(op)
            payload = {"passed": True, "checked_atom_keys": list(good), "issues": []}
        choice["message"] = {"content": json.dumps(payload)}
        return httpx.Response(200, json={"choices": [choice]})

    config = AnswerConfig("fixture", "https://example.invalid", model="fixture",
                          input_token_limit=64000, max_output_tokens=4096, draft_max_output_tokens=16000)
    client = AnswerClient(config, transport=httpx.MockTransport(handle))
    try:
        model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
        gen = GenerationService(service, model, default_delivery_policy=CLOSEOUT_DELIVERY_POLICY)
        job = gen.submit_pdf(source["file_id"], "notes/recovery.md", "writing-recovery")
        done = gen.run(job["job_id"])
        if complete_note:
            assert done["state"] == "COMPLETED", done["error_code"]
            if failure == "references":
                used = done["progress"]["candidate"]["manifest"]["atoms"][1]["evidence_ids"]
                assert used == done["progress"]["plan"]["sections"][1]["tasks"][0]["primary_unit_ids"][:1]
        elif failure in {"repeat", "unknown-id"}:
            assert done["state"] == "COMPLETED", done["error_code"]
            assert done["result"]["note_id"]
            assert outcome_projection(done)["body"] == "partial"
            saved = gen.notes.read_note(done["result"]["note_id"])["markdown"]
            assert "本节写作未完成" in saved and "原文摘录" in saved
            assert "S9999" not in saved and "private example" not in saved
        else:
            assert done["state"] == "FAILED" and done["error_code"] == "GENERATION_DRAFT_NOT_READY"
            assert done["result"]["save_state"] == "blocked"
            assert done["result"]["draft_available"] and not done["result"].get("note_id")
        assert calls == ["plan", "atomic-01"] + ["atomic-02"] * expected_sends + ["review_candidate"]
        progress = done["progress"]
        receipts = progress["atomic_write_receipts"]["atomic-02"]
        assert len(receipts) == expected_sends
        assert "private example" not in str(receipts)
        excerpted = failure in {"repeat", "unknown-id"}
        assert bool(receipts[-1].get("fallback_block_keys")) == excerpted
        assert progress["atomic_parallel"]["completed"] == (2 if complete_note or excerpted else 1)
        assert bool(progress.get("section_failures")) != (complete_note or excerpted)
        if expected_sends == 2:
            assert receipts[-1]["recovery"] is True
            assert receipts[0]["provider"]["request_sha256"] != receipts[1]["provider"]["request_sha256"]
        if failure in {"json", "repeat", "refusal", "length"}:
            expected = failure if failure in {"refusal", "length"} else "content_json"
            assert receipts[0]["provider"]["provider_failure"]["response_issue"] == expected
    finally:
        client.close()
