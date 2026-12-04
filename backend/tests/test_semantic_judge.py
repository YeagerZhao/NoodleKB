"""Fixed semantic-review protocol tests with synthetic data and a fake client only."""
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("rag_semantic_judge"), importlib.import_module("rag_answer_evaluation")


def question(answerable=True):
    return {"id": "synthetic-q", "question": "Explain alpha and beta under the stated conditions", "answerable": answerable,
            "necessary_fact_groups": [
                {"id": "G1", "alternatives": [{"source_id": "synthetic-a", "quote": "alpha"}]},
                {"id": "G2", "alternatives": [{"source_id": "synthetic-hidden", "quote": "beta", "projection_status": "PARSE_GAP"}]}]}


def row(q):
    citation = {"citation_id": "E1", "file_id": "synthetic-file", "revision_id": "synthetic-revision",
                "view_id": "synthetic-view", "locator": {"line_start": 1, "line_end": 1}, "read_args": {"file_id": "synthetic-file"}}
    result = {"claims": [{"text": "alpha holds", "citation_ids": ["E1"]}], "citations": [citation],
              "evidence_gaps": ["beta is not visible"],
              "generation": {"requested_model": "synthetic-flash", "actual_model": "synthetic-flash"},
              "_evaluation": {"readback_ok": True, "context_units": [{"text": "alpha holds", "citation": citation}]}}
    evidence = {"original_recall": .5, "all_groups_found": False}
    return {"id": q["id"], "answerable": q["answerable"], "category": "synthetic", "scope_id": "synthetic-scope",
            "question_sha256": hashlib.sha256(json.dumps(q, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "readback_ok": True, "inaccessible_groups": 1 if not q["answerable"] else 0,
            "top5": evidence, "context": evidence, "result": result,
            "semantic": {"status": "pending", "review_kind": None, "complete_correct": None,
                         "claims_supported": None, "insufficient_handling_correct": None}}


def verdict(answerable=True):
    return {"complete_correct": False if answerable else None, "claims_supported": True,
            "insufficient_handling_correct": None if answerable else True,
            "supported_claims": 1, "total_claims": 1, "missing_groups": ["G2"],
            "short_reason": "The visible alpha evidence does not contain beta."}


class FakeClient:
    def __init__(self, payload, *, limit=50000, model="synthetic-flash"):
        self.config = SimpleNamespace(model="synthetic-flash", profile_hash="synthetic-profile",
                                      input_token_limit=limit, max_output_tokens=1000)
        self.payload, self.model, self.calls = payload, model, []

    def generate(self, messages, *, before_send):
        self.calls.append(messages)
        if before_send() is False:
            raise PermissionError("denied")
        return SimpleNamespace(payload=self.payload, usage={"prompt_tokens": 11, "completion_tokens": 7},
                               elapsed_seconds=.01, model=self.model)


def test_pair_uses_one_request_deduplicates_visible_text_and_namespaces_citations(modules):
    judge, _ = modules
    q = question()
    rows = {"A": row(q), "B": row(q)}
    client = FakeClient({"arms": {"A": verdict(), "B": verdict()}})
    permits = []
    reviewed = judge.judge_pair(q, rows, client, before_send=lambda: permits.append(True))
    assert len(client.calls) == 1 and len(permits) == 1
    payload = json.loads(client.calls[0][1]["content"])
    assert len(payload["text_bank"]) == 1
    assert payload["arms"]["A"]["contexts"][0]["citation_id"] == "A:E1"
    assert payload["arms"]["B"]["claims"][0]["citation_ids"] == ["B:E1"]
    assert payload["gold_for_completeness_only"]["necessary_fact_groups"] == q["necessary_fact_groups"]
    assert payload["gold_for_completeness_only"]["necessary_fact_groups"][1]["alternatives"][0]["projection_status"] == "PARSE_GAP"
    assert "another arm" in judge.SYSTEM_PROMPT and "completeness checklist ONLY" in judge.SYSTEM_PROMPT
    assert reviewed["human_review"] == "pending" and reviewed["judge_uses_same_model_as_generation"]
    assert reviewed["request_count"] == 1 and reviewed["usage"]["prompt_tokens"] == 11
    assert rows["A"]["semantic"]["status"] == "pending"  # attachment is explicit


def test_ai_application_is_model_assisted_only_and_retains_original_denominator(modules):
    judge, metrics = modules
    q = question()
    rows = {"A": row(q), "B": row(q)}
    client = FakeClient({"arms": {"A": verdict(), "B": verdict()}})
    review = judge.judge_pair(q, rows, client, before_send=lambda: True)
    judge.apply_judgment(rows, review)
    assert rows["A"]["semantic"]["review_kind"] == "independent_ai"
    assert rows["A"]["semantic"]["judge_uses_same_model_as_generation"] is True
    assert rows["A"]["semantic"]["human_review"] == "pending"
    assert rows["A"]["semantic"]["missing_groups"] == ["G2"]
    report = metrics.aggregate(list(rows.values())[:1])
    assert report["quality_status"] == "model_assisted_only"
    assert report["complete_correct"]["successes"] == 0


def test_overlong_input_is_unreviewed_zero_call_without_truncation(modules):
    judge, _ = modules
    q = question()
    rows = {"A": row(q)}
    original = deepcopy(rows)
    client = FakeClient({}, limit=1001)
    review = judge.judge_pair(q, rows, client, before_send=lambda: pytest.fail("budget must not be reserved"))
    assert review["status"] == "not_evaluated" and review["arms"] == {}
    assert review["usage"] == "not_requested" and review["request_count"] == 0
    assert client.calls == []
    assert rows == original
    judge.apply_judgment(rows, review)
    assert rows["A"]["semantic"]["status"] == "pending"
    assert rows["A"]["semantic"]["complete_correct"] is None
    assert rows["A"]["semantic"]["judge_reason"] == "input_budget_exceeded"


@pytest.mark.parametrize("override", [
    {"supported_claims": 2}, {"supported_claims": True}, {"total_claims": 2},
    {"claims_supported": False}, {"complete_correct": "yes"},
    {"insufficient_handling_correct": True}, {"missing_groups": ["unknown"]},
    {"missing_groups": ["G2", "G2"]}, {"short_reason": ""}, {"complete_correct": True},
])
def test_invalid_judge_verdict_is_rejected_with_actual_usage_not_a_pass(modules, override):
    judge, _ = modules
    q = question()
    value = verdict() | override
    client = FakeClient({"arms": {"A": value}})
    rows = {"A": row(q)}
    with pytest.raises(judge.JudgeValidationError) as caught:
        judge.judge_pair(q, rows, client, before_send=lambda: True)
    assert caught.value.usage == {"prompt_tokens": 11, "completion_tokens": 7}
    assert len(client.calls) == 1 and rows["A"]["semantic"]["status"] == "pending"


def test_missing_or_extra_arm_verdicts_are_rejected(modules):
    judge, _ = modules
    q = question()
    client = FakeClient({"arms": {"B": verdict()}})
    with pytest.raises(judge.JudgeValidationError, match="arms"):
        judge.judge_pair(q, {"A": row(q)}, client, before_send=lambda: True)


def test_no_context_audit_or_cross_arm_citation_fails_before_request(modules):
    judge, _ = modules
    q = question()
    client = FakeClient({})
    value = row(q)
    value["result"].pop("_evaluation")
    with pytest.raises(ValueError, match="actual context"):
        judge.judge_pair(q, {"A": value}, client, before_send=lambda: True)
    value = row(q)
    value["result"]["claims"][0]["citation_ids"] = ["B:E1"]
    with pytest.raises(ValueError, match="outside that arm"):
        judge.judge_pair(q, {"A": value}, client, before_send=lambda: True)
    assert client.calls == []


def test_original_inaccessible_groups_are_kept_and_insufficient_applicability_is_separate(modules):
    judge, metrics = modules
    q = question(False)
    rows = {"A": row(q)}
    client = FakeClient({"arms": {"A": verdict(False)}})
    review = judge.judge_pair(q, rows, client, before_send=lambda: True)
    payload = json.loads(client.calls[0][1]["content"])
    assert len(payload["gold_for_completeness_only"]["necessary_fact_groups"]) == 2
    assert payload["arms"]["A"]["inaccessible_groups"] == 1
    judge.apply_judgment(rows, review)
    report = metrics.aggregate(list(rows.values()))
    assert report["complete_correct"]["reviewed"] == 0
    assert report["insufficient_handling"]["successes"] == 1
    assert report["quality_status"] == "model_assisted_only"


def test_null_applicable_verdict_stays_pending_and_human_review_cannot_be_overwritten(modules):
    judge, metrics = modules
    q = question()
    rows = {"A": row(q)}
    client = FakeClient({"arms": {"A": verdict() | {"complete_correct": None}}})
    review = judge.judge_pair(q, rows, client, before_send=lambda: True)
    judge.apply_judgment(rows, review)
    assert metrics.aggregate(list(rows.values()))["quality_status"] == "pending_semantic_review"
    assert rows["A"]["semantic"]["complete_correct"] is None
    rows["A"]["semantic"]["review_kind"] = "human"
    with pytest.raises(ValueError, match="human verdict"):
        judge.apply_judgment(rows, review)


def test_same_model_is_explicit_and_no_retry_after_denial_or_model_mismatch(modules):
    judge, _ = modules
    q = question()
    rows = {"A": row(q)}
    client = FakeClient({"arms": {"A": verdict()}}, model="different-model")
    with pytest.raises(judge.JudgeValidationError, match="model"):
        judge.judge_pair(q, rows, client, before_send=lambda: True)
    assert len(client.calls) == 1
    client = FakeClient({"arms": {"A": verdict()}})
    with pytest.raises(PermissionError):
        judge.judge_pair(q, rows, client, before_send=lambda: False)
    assert len(client.calls) == 1


def test_reference_counter_is_explicit_and_invalid_counts_fail_before_request(modules):
    judge, _ = modules
    q = question()
    client = FakeClient({"arms": {"A": verdict()}})
    with pytest.raises(ValueError, match="identity"):
        judge.judge_pair(q, {"A": row(q)}, client, before_send=lambda: True, reference_counter=len)
    with pytest.raises(ValueError, match="counter"):
        judge.judge_pair(q, {"A": row(q)}, client, before_send=lambda: True,
                         reference_counter=lambda text: True, counter_identity="synthetic")
    assert client.calls == []


def test_json_mode_prompt_explicitly_requests_json(modules):
    judge, _ = modules
    assert "JSON" in judge.SYSTEM_PROMPT
