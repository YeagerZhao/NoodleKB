"""Query-only planning and one joint semantic choice over real candidate IDs."""
import json
from uuid import UUID

import pytest

from noodlekb.answers import AnswerConfig, AnswerError, AnswerResult
from noodlekb.errors import KnowledgeError
from noodlekb.query_planning import plan_query
from noodlekb.semantic_evidence import select_evidence
from noodlekb.source_refs import parse_source_ref


class FakeSelection:
    config = AnswerConfig("synthetic", "https://synthetic.invalid/v1", model="selection-fixture")
    def __init__(self, payload=None, change=None):
        self.payload = payload if payload is not None else {"status": "matched", "selections": [
            {"id": "E1", "supports": ["needle condition"]}]}
        self.calls, self.change = [], change
    def generate(self, messages, *, before_send):
        if before_send() is False:
            raise AnswerError("answer_not_authorized")
        self.calls.append(messages)
        if self.change:
            self.change()
        return AnswerResult(self.payload, {"total_tokens": 70}, 0.01, self.config.model)


class FakePlanning(FakeSelection):
    def __init__(self, parts=None):
        super().__init__({"parts": parts or [{"question": "needle", "zh": "针头", "en": "needle"}]})


def unit(key="E1", text="Actual source qualification."):
    identity = {k: str(UUID(int=i)) for i,k in enumerate(("file_id", "revision_id", "view_id"), 1)}
    return {"text": text, "source_path": "course/guide.md", "section_path": ["Conditions"],
        "citation": {"citation_id": key, "read_args": identity | {"line_start": 3, "line_end": 4}}}


def test_partial_selection_maps_real_text_and_fixed_source_without_model_rewriting():
    provider = FakeSelection({"status": "partial", "selections": [
        {"id": "E2", "supports": ["the stated condition"]}]})
    source = unit("E2", "Real condition, with an important limit.")
    result, audit = select_evidence(provider, "What condition and exact date?", {"units": [unit(), source]}, before_send=lambda: True, counter=len)
    assert set(result) == {"status", "results"} and result["status"] == "partial"
    item, = result["results"]
    assert set(item) == {"text", "supports", "source_path", "source_ref"}
    assert item["text"] == source["text"] and item["source_path"] == source["source_path"]
    assert parse_source_ref(item["source_ref"]) == source["citation"]["read_args"]
    assert len(provider.calls) == 1 and audit["usage"]["total_tokens"] == 70
    sent = json.loads(provider.calls[0][-1]["content"])
    assert sent["question"] == "What condition and exact date?" and len(sent["evidence"]) == 2


def test_joint_selection_keeps_complementary_passages_in_one_call():
    provider = FakeSelection({"status": "matched", "selections": [
        {"id": "E1", "supports": ["joint condition"]}, {"id": "E2", "supports": ["joint condition"]}]})
    result, _ = select_evidence(provider, "joint condition?", {"units": [unit(), unit("E2", "Second needed clause.")]}, before_send=lambda: True, counter=len)
    assert len(provider.calls) == 1 and len(result["results"]) == 2
    assert all(item["supports"] == ["joint condition"] for item in result["results"])


def test_empty_candidates_skip_model_and_semantic_rejection_is_compact():
    provider = FakeSelection({"status": "no_match", "selections": []})
    empty = {"status": "no_match", "results": []}
    result, _ = select_evidence(provider, "exact experiment C?", {"units": []}, before_send=lambda: True)
    assert result == empty and provider.calls == []
    result, _ = select_evidence(provider, "exact experiment C?", {"units": [unit(text="C is a penalty parameter.")]}, before_send=lambda: True, counter=len)
    assert result == empty and len(provider.calls) == 1


@pytest.mark.parametrize("payload", [
    {"status": "matched", "selections": [{"id": "invented", "supports": ["fact"]}]},
    {"status": "no_match", "selections": [{"id": "E1", "supports": ["fact"]}]},
    {"status": "matched", "selections": []},
    {"status": "matched", "selections": [{"id": "E1", "supports": []}]},
    {"status": "matched", "selections": [{"id": "E1", "supports": ["fact"], "text": "fabricated"}]},
    {"status": "matched", "selections": [{"id": "E1", "supports": ["fact"]}]*2},
])
def test_unmappable_or_inconsistent_model_output_is_error_not_no_match(payload):
    provider = FakeSelection(payload)
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "EVIDENCE_INVALID_RESPONSE"):
        select_evidence(provider, "condition?", {"units": [unit()]}, before_send=lambda: True, counter=len)
    assert len(provider.calls) == 1


def test_planner_receives_query_only_and_preserves_part_sequence():
    parts = [{"question": "C setting?", "zh": "C设置？", "en": "C setting?"},
             {"question": "kernel?", "zh": "核函数？", "en": "kernel?"}]
    provider = FakePlanning(parts)
    result, audit = plan_query(provider, "C setting and kernel?", before_send=lambda: True, counter=len)
    assert result == parts and len(provider.calls) == 1
    assert provider.calls[0][-1] == {"role": "user", "content": "C setting and kernel?"}
    assert audit["usage"]["total_tokens"] == 70


@pytest.mark.parametrize("parts", [[], [{"question": "q", "zh": "问题", "en": "q"}]*2,
    [{"question": str(i), "zh": "问题", "en": "q"} for i in range(4)],
    [{"question": "q", "zh": "", "en": "q"}], [{"question": "q", "zh": "问题", "en": "q", "answer": "invented"}]])
def test_planner_rejects_invalid_bounded_plan(parts):
    provider = FakeSelection({"parts": parts})
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "PLAN_INVALID_RESPONSE"):
        plan_query(provider, "question?", before_send=lambda: True, counter=len)


def test_round_robin_keeps_subquestion_origins_and_bounds_joint_candidates():
    from noodlekb.rag_search import _round_robin
    routes = [[{"chunk_id": f"{route}-{rank}"} for rank in range(5)] for route in range(3)]
    combined = _round_robin(routes)
    assert len(combined) == 15
    assert [hit["chunk_id"] for hit in combined[:3]] == ["0-0", "1-0", "2-0"]
    routes[1][0] = {"chunk_id": "0-0"}
    combined = _round_robin(routes)
    assert len(combined) == 14 and combined[0]["query_parts"] == [0, 1]
    assert all(len(hit["query_parts"]) >= 1 for hit in combined)


def test_evidence_provider_failure_is_error_without_no_match_or_search_loop_retry():
    class BrokenSelection(FakeSelection):
        def generate(self, messages, *, before_send):
            self.calls.append(messages)
            raise AnswerError("answer_provider_http_error")
    provider = BrokenSelection()
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "EVIDENCE_ANSWER_PROVIDER_HTTP_ERROR"):
        select_evidence(provider, "condition?", {"units": [unit()]}, before_send=lambda: True, counter=len)
    assert len(provider.calls) == 1


@pytest.mark.parametrize("status", [[], {}, None, True, 1])
def test_non_string_status_is_a_domain_error(status):
    provider = FakeSelection({"status": status, "selections": []})
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "EVIDENCE_INVALID_RESPONSE"):
        select_evidence(provider, "condition?", {"units": [unit()]}, before_send=lambda: True, counter=len)


def test_default_planner_uses_query_only_provider_and_bounded_plan_output():
    from types import SimpleNamespace
    from noodlekb.query_translation import TranslationConfig, TranslationClient
    from noodlekb.rag_search import planner_client
    cfg = TranslationConfig("query-key", "https://query.invalid/v1", "query-model")
    translation = TranslationClient(cfg)
    client = planner_client(SimpleNamespace(translation_client=translation))
    assert client.config.api_key == cfg.api_key and client.config.base_url == cfg.base_url
    assert client.config.model == cfg.model
    assert client.config.max_output_tokens == 1200 and client.config.input_token_limit == 16000
    assert client._http_client is translation.borrow_http_client()
    client.close()  # A temporary planner must not close its owning translation pool.
    translation.close()


def test_empty_scope_total_includes_cleanup_without_cloud_calls(monkeypatch):
    from types import SimpleNamespace
    from noodlekb import rag_search
    now = [0.0]
    def close():
        now[0] += 2.0
    scope = SimpleNamespace(eligible_files=0, indexed_files=0, index_profile_hash="fixed",
                            timing={}, close=close)
    service = SimpleNamespace(_require_running=lambda: None, embedding_client=None,
                              answer_client=None, rerank_client=None, answer_token_counter=None,
                              index_profile=SimpleNamespace(tokenizer=None))
    monkeypatch.setattr(rag_search, "perf_counter", lambda: now[0])
    monkeypatch.setattr(rag_search.RequestScope, "from_service", lambda *args, **kwargs: scope)
    service.embedding_client = service.answer_client = object()
    service.allow_query_cloud = service.allow_generation_cloud = True
    result, audit = rag_search.search_knowledge(service, "absent?", preset="fast", allow_evidence_cloud=True)
    assert result == {"status": "no_match", "results": []}
    assert audit["total_seconds"] == audit["timing"]["cleanup_seconds"] == 2.0


def test_removed_local_preset_is_rejected_before_scope_or_cloud_work():
    from types import SimpleNamespace
    from noodlekb.rag_search import search_knowledge
    service = SimpleNamespace(_require_running=lambda: None)
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_SEARCH_PRESET"):
        search_knowledge(service, "synthetic", preset="local_bm25")
