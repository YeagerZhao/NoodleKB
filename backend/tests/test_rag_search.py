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
    assert result == {"preset": "fast", "status": "no_results", "questions": ["absent?"], "results": []}
    assert audit["total_seconds"] == audit["timing"]["cleanup_seconds"] == 2.0


def test_removed_local_preset_is_rejected_before_scope_or_cloud_work():
    from types import SimpleNamespace
    from noodlekb.rag_search import search_knowledge
    service = SimpleNamespace(_require_running=lambda: None)
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_SEARCH_PRESET"):
        search_knowledge(service, "synthetic", preset="local_bm25")



def fast_fixture(scores):
    """Fixed source reader and vector results; no network or database."""
    from types import SimpleNamespace
    from test_neighbor_context import SourceService
    identity = {k: str(UUID(int=i)) for i,k in enumerate(("file_id", "revision_id", "view_id"), 1)}
    scope = SourceService("".join(f"# Section {i}\n\nEvidence {i}.\n\n" for i in range(len(scores))))
    hits = [scope.hit(f"c{i}", 3+4*i, 3+4*i) | identity | {"score": score, "section_path": [f"Section {i}"]}
            for i,score in enumerate(scores)]
    original_read = scope.read_revision
    scope.read_revision = lambda **args: original_read(**args) | identity
    scope.eligible_files = scope.indexed_files = 1
    scope.index_profile_hash, scope.embedding_profile_hash, scope.timing = "fixed", "vectors-fixed", {}
    scope.source_metadata = {tuple(identity.values()): {"relative_path": "source.md"}}
    scope.vector = lambda vector, limit: hits[:limit]
    calls = []
    def embed(texts, *, purpose, before_send):
        assert before_send() is not False
        calls.append((texts, purpose))
        return SimpleNamespace(vectors=[[1.0]], usage={})
    service = SimpleNamespace(_require_running=lambda: None,
        embedding_client=SimpleNamespace(embed=embed), answer_client=None, rerank_client=None,
        planning_client=None, allow_query_cloud=True, allow_generation_cloud=False,
        answer_token_counter=len, index_profile=SimpleNamespace(tokenizer=None),
        embedding_before_send=None, fast_min_score=None)
    return service, scope, calls


@pytest.mark.parametrize("scores, expected", [
    ([.9,.8,.61,.60,.59],3), ([.6,.59],0), ([.7],1), ([.99,.98,.97,.96,.95,.94],5),
])
def test_fast_strict_score_top5_without_generation_or_body_permission(scores, expected):
    from noodlekb.rag_search import search_knowledge
    service, scope, calls = fast_fixture(scores)
    result, audit = search_knowledge(service, "original question", scope=scope)
    assert result["preset"] == "fast" and result["questions"] == ["original question"]
    assert result["status"] == ("matched" if expected else "no_results")
    assert len(result["results"]) == expected and calls == [(["original question"],"query")]
    assert audit["score_filter"]["threshold"] == .60 and audit["score_filter"]["comparison"] == ">"
    assert audit["selection"]["usage"] == "not_requested"
    for row in result["results"]:
        assert set(row) == {"text","question_ids","source_path","source_ref"}
        assert row["question_ids"] == [1] and row["source_path"] == "source.md"
        assert parse_source_ref(row["source_ref"])["file_id"] == str(UUID(int=1))


def test_fast_explicit_threshold_overrides_mcp_default_only():
    from noodlekb.rag_search import search_knowledge
    service, scope, _ = fast_fixture([.9,.8,.7])
    service.fast_min_score = .8
    result, audit = search_knowledge(service,"q",scope=scope)
    assert len(result["results"]) == 1 and audit["score_filter"]["threshold"] == .8


def test_fast_low_score_cannot_hide_corrupt_fixed_source():
    from noodlekb.rag_search import search_knowledge
    service, scope, _ = fast_fixture([.1])
    def broken(**kwargs): raise KnowledgeError("EVIDENCE_UNAVAILABLE", "Synthetic missing source",503)
    scope.read_revision = broken
    with pytest.raises(KnowledgeError, check=lambda e:e.code == "EVIDENCE_UNAVAILABLE"):
        search_knowledge(service,"q",scope=scope)


@pytest.mark.parametrize("statuses, expected_ids, expected_status", [
    (("matched","matched"),[1,2],"matched"),
    (("partial","matched"),[1,2],"partial"),
    (("matched","no_match"),[1],"partial"),
    (("partial","no_match"),[1],"partial"),
    (("no_match","matched"),[2],"partial"),
    (("no_match","no_match"),[],"no_results"),
])
def test_enhanced_wire_keeps_questions_and_shared_source_but_internal_partial(monkeypatch,statuses,expected_ids,expected_status):
    from noodlekb import rag_search
    from test_part_evidence import Choices, choice
    service, scope, _ = fast_fixture([.9])
    hit = scope.vector([1.0],5)[0]
    parts = [{"question":q,"zh":q,"en":q} for q in ("Q1","Q2")]
    routes = [{"part":p,"matches":[hit]} for p in parts]
    service.allow_generation_cloud = service.allow_translation_cloud = service.allow_rerank_cloud = True
    service.planning_client = service.rerank_client = object()
    service.translation_before_send = service.answer_before_send = None
    service.answer_client = Choices({p["question"]:choice([] if status=="no_match" else ["E1"], status)
                                    for p,status in zip(parts,statuses)})
    monkeypatch.setattr(rag_search,"plan_query",lambda *args,**kwargs:(parts,{}))
    monkeypatch.setattr(rag_search,"retrieve_parts",lambda *args,guard:([hit],routes,{"retrieval_wall_seconds":0.0}))
    result,audit = rag_search.search_knowledge(service,"Q1 and Q2",preset="enhanced",scope=scope,allow_evidence_cloud=True)
    assert result["preset"] == "enhanced" and result["questions"] == ["Q1","Q2"]
    assert result["status"] == expected_status
    assert len(result["results"]) == bool(expected_ids)
    if expected_ids:
        assert result["results"][0]["question_ids"] == expected_ids
        assert "supports" not in result["results"][0]
    assert [p["status"] for p in audit["selection"]["parts"]] == list(statuses)
