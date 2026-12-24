"""Formal preset contracts on isolated PostgreSQL; all provider traffic is in memory."""
from dataclasses import replace
import json

import httpx
import pytest

from noodlekb.access import Actor
from noodlekb.errors import KnowledgeError
from noodlekb.hybrid import rrf_merge
from noodlekb.models import SourceFile
from noodlekb.mcp_policy import parse_profiles
from noodlekb.source_refs import parse_source_ref
from noodlekb.query_translation import TranslationClient, TranslationConfig
from noodlekb.vector_retrieval import merged_query_vector
from test_hybrid_search import hybrid_service
from test_qa import FakeAnswers
from test_read_access import OWNER, create_client, create_mcp_client, grant, rpc
from test_rerank_search import prepare
from test_search_api import structured


def prepared(hybrid_service, *, translation_status=200, rerank_status=200, documents=None):
    client, service, embeddings, docs, reranks = prepare(
        hybrid_service, status=rerank_status, documents=documents)
    translations = []
    def respond(request):
        payload = json.loads(request.content)
        translations.append(payload)
        return httpx.Response(translation_status, json={"model": "synthetic-translation",
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant",
                "content": json.dumps({"translated_query": "针头"})}}],
            "usage": {"total_tokens": 12}})
    service.translation_client = TranslationClient(TranslationConfig(
        "synthetic-key", "https://synthetic.invalid/v1", model="synthetic-translation"),
        transport=httpx.MockTransport(respond))
    service.allow_translation_cloud = True
    service.answer_client, service.allow_generation_cloud = FakeAnswers(), True
    service.answer_token_counter = len
    embeddings.calls.clear()
    return client, service, embeddings, docs, translations, reranks


def enhanced(service, **kwargs):
    return service.search("needle", preset="enhanced", allow_cloud=True,
                          allow_rerank_cloud=True, **kwargs)


def test_fast_only_embeds_raw_query_even_with_rerank_permission(hybrid_service, monkeypatch):
    _, service, embeddings, _, translations, reranks = prepared(hybrid_service)
    def forbidden(*args, **kwargs):
        pytest.fail("fast must not translate, retrieve BM25, merge RRF or rerank")
    # Import before patching: module-level imports must not retain a patched function.
    from noodlekb import rerank_retrieval
    for target in ("noodlekb.bm25_retrieval.bm25_candidates", "noodlekb.rerank_retrieval.rrf_merge",
                   "noodlekb.rerank_retrieval.rerank_candidates",
                   "noodlekb.query_translation.TranslationClient.translate"):
        monkeypatch.setattr(target, forbidden)
    for permission in (False, True):
        result = service.search("needle", preset="fast", allow_cloud=True, allow_rerank_cloud=permission)
        assert result["actual_preset"] == "fast" and result["preset_completed"] is True
        assert result["actual_mode"] == "vector" and len(result["matches"]) == 5
        assert "translation" not in result and "rerank" not in result
    assert [call["input"] for call in embeddings.calls] == [["needle"], ["needle"]]
    assert translations == reranks == []


def test_enhanced_batches_languages_and_reranks_full_weighted_v20_pool(hybrid_service, monkeypatch):
    documents = {f"public-{i}.md": f"# Needle\n\nneedle public condition MARKER_{i}.\n" for i in range(24)}
    _, service, embeddings, _, translations, reranks = prepared(hybrid_service, documents=documents)
    from noodlekb import vector_retrieval
    original, depths = vector_retrieval.vector_candidates, []
    def capture(*args, **kwargs):
        depths.append(args[4])
        return original(*args, **kwargs)
    monkeypatch.setattr(vector_retrieval, "vector_candidates", capture)
    result = enhanced(service, top_k=1)
    assert depths == [20] and len(embeddings.calls) == len(translations) == len(reranks) == 1
    assert embeddings.calls[0]["input"] == ["needle", "针头"]
    assert translations[0]["messages"][-1] == {"role": "user", "content": "needle"}
    assert result["vector"]["query_variant"] == "unit-mean-bilingual"
    assert result["rerank"]["rrf_k"] == 10 and result["rerank"]["pool_count"] == 20
    assert len(reranks[0]["input"]["documents"]) == len(result.rerank_state.pool) == 20
    for hit in result.rerank_state.pool:
        assert hit["rrf_score"] == pytest.approx(sum(
            weight / (10 + hit["route_ranks"][route]) for route, weight in
            (("lexical", 2), ("vector", 3)) if hit["route_ranks"][route] is not None))
    assert [hit["chunk_id"] for hit in result["matches"]] == [result.rerank_state.pool[-1]["chunk_id"]]


def test_empty_authorized_scope_is_success_without_any_model_calls(hybrid_service):
    client, service, embeddings, _, translations, reranks = prepared(hybrid_service)
    create_client(client, "empty-preset-reader")
    actor = Actor("empty-preset-reader")
    for preset in ("fast", "enhanced"):
        result = service.search("needle", actor=actor, preset=preset, allow_cloud=True, allow_rerank_cloud=True)
        assert result["matches"] == [] and result["vector"]["eligible_files"] == 0
        assert result["preset_completed"] is True
    assert embeddings.calls == translations == reranks == []


def test_partial_vector_coverage_is_visible_and_missing_index_is_not_silent(hybrid_service):
    _, service, embeddings, docs, _, _ = prepared(hybrid_service)
    with service.job_transaction() as session:
        session.get(SourceFile, next(iter(docs.values()))["file_id"]).vector_view_id = None
    result = service.search("needle", preset="fast", allow_cloud=True)
    assert result["vector"]["status"] == "partial" and result["vector"]["complete"] is False
    assert result["vector"]["eligible_files"] == 8 and result["vector"]["indexed_files"] == 7
    with service.job_transaction() as session:
        for doc in docs.values():
            session.get(SourceFile, doc["file_id"]).vector_view_id = None
    embeddings.calls.clear()
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "VECTOR_INDEX_NOT_READY"):
        service.search("needle", preset="fast", allow_cloud=True)
    assert embeddings.calls == []


@pytest.mark.parametrize("stage,code", [
    ("translation", "TRANSLATION_PROVIDER_HTTP_ERROR"),
    ("embedding", "EMBEDDING_PROVIDER_HTTP_ERROR"),
    ("rerank", "RERANK_PROVIDER_HTTP_ERROR"),
])
def test_mandatory_stage_failure_reaches_context_and_ask_without_generation(hybrid_service, stage, code):
    _, service, embeddings, _, translations, reranks = prepared(hybrid_service,
        translation_status=503 if stage == "translation" else 200,
        rerank_status=503 if stage == "rerank" else 200)
    embeddings.fail = stage == "embedding"
    for method in (service.retrieve_context, service.ask_knowledge):
        kwargs = {"allow_generation_cloud": True} if method == service.ask_knowledge else {}
        with pytest.raises(KnowledgeError, check=lambda e: e.code == code and e.status == 503):
            method("needle", preset="enhanced", allow_query_cloud=True, allow_rerank_cloud=True, **kwargs)
    assert len(translations) == (4 if stage == "translation" else 2) and service.answer_client.calls == []
    assert len(embeddings.calls) == (0 if stage == "translation" else 4 if stage == "embedding" else 2)
    assert len(reranks) == (4 if stage == "rerank" else 0)


def test_fast_embedding_failure_never_degrades_to_lexical(hybrid_service, monkeypatch):
    _, service, embeddings, _, translations, reranks = prepared(hybrid_service)
    service.default_search_mode = "hybrid"
    embeddings.fail = True
    def forbidden(*args, **kwargs):
        pytest.fail("failed explicit fast preset must not fall back to lexical")
    monkeypatch.setattr("noodlekb.retrieval.lexical_candidates", forbidden)
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "EMBEDDING_PROVIDER_HTTP_ERROR"):
        service.search("needle", preset="fast", allow_cloud=True)
    assert len(embeddings.calls) == 2 and translations == reranks == []


def test_each_local_permission_is_required_before_any_outbound_call(hybrid_service):
    _, service, embeddings, _, translations, reranks = prepared(hybrid_service)
    for attribute, code in (("allow_translation_cloud", "TRANSLATION_NOT_AUTHORIZED"),
                            ("allow_query_cloud", "EMBEDDING_NOT_AUTHORIZED"),
                            ("allow_rerank_cloud", "RERANK_NOT_AUTHORIZED")):
        setattr(service, attribute, False)
        with pytest.raises(KnowledgeError, check=lambda e: e.code == code):
            enhanced(service)
        setattr(service, attribute, True)
    for permission in ("allow_cloud", "allow_rerank_cloud"):
        args = {"allow_cloud": True, "allow_rerank_cloud": True}
        args[permission] = False
        with pytest.raises(KnowledgeError, check=lambda e: e.status == 403):
            service.search("needle", preset="enhanced", **args)
    assert embeddings.calls == translations == reranks == service.answer_client.calls == []


def test_revocation_during_translation_blocks_subsequent_embedding(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service,
        documents={"public.md": "# Needle\n\nneedle public condition.\n"})
    create_client(client, "translation-race")
    doc = docs["public.md"]
    grant(client, "translation-race", doc)
    transport = service.translation_client._transport
    def revoke(request):
        grant(client, "translation-race", doc, allowed=False)
        return transport.handle_request(request)
    original = service.translation_client
    service.translation_client = TranslationClient(original.config, transport=httpx.MockTransport(revoke))
    try:
        with pytest.raises(KnowledgeError, check=lambda e: e.code == "EMBEDDING_NOT_AUTHORIZED"):
            enhanced(service, actor=Actor("translation-race"))
    finally:
        original.close()
    assert len(translations) == 1 and embeddings.calls == reranks == []


def test_translation_configuration_change_after_generation_refuses_delivery(hybrid_service):
    _, service, _, _, _, _ = prepared(hybrid_service)
    def change():
        translator = service.translation_client
        translator.config = replace(translator.config, model="changed-translation-model")
    service.answer_client.change = change
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "TRANSLATION_CONFIGURATION_CHANGED"):
        service.ask_knowledge("needle", preset="enhanced", allow_query_cloud=True,
                              allow_rerank_cloud=True, allow_generation_cloud=True)
    assert len(service.answer_client.calls) == 1


def test_legacy_search_top6_remains_valid_but_preset_context_and_ask_reject_it(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service)
    reader = create_mcp_client(client, "legacy-reader", docs.values())
    legacy = {"query": "needle", "mode": "lexical", "top_k": 6}
    assert len(client.get("/v1/search", headers=OWNER, params=legacy).json()["matches"]) == 6
    result = rpc(client, reader, "tools/call", {"name": "NoodleKB_Search", "arguments": legacy}).json()["result"]
    assert result.get("isError") is True  # MCP no longer accepts legacy mode/top_k.
    for args in ({"query": "needle", "preset": "fast", "top_k": 6},
                 {"query": "needle", "preset": "fast", "mode": "vector"}):
        assert client.get("/v1/search", headers=OWNER, params=args).status_code == 422
        assert rpc(client, reader, "tools/call", {"name": "NoodleKB_Search", "arguments": args}).json()["result"]["isError"]
    for name in ("retrieve_context", "ask_knowledge"):
        args = {"query": "needle", "top_k": 6}
        assert client.post("/v1/" + name.replace("_", "-"), headers=OWNER, json=args).status_code == 422
        assert rpc(client, reader, "tools/call", {"name": name, "arguments": args}).json()["result"]["isError"]
    assert embeddings.calls == translations == reranks == service.answer_client.calls == []


def test_http_mcp_sse_and_service_wrappers_preserve_preset_and_fixed_evidence(hybrid_service):
    client, service, _, docs, _, _ = prepared(hybrid_service,
        documents={"public.md": "# Needle\n\nneedle public condition.\n"})
    search_args = {"query": "needle", "preset": "enhanced", "top_k": 1,
                   "allow_cloud": True, "allow_rerank_cloud": True}
    http = client.get("/v1/search", headers=OWNER, params=search_args)
    assert http.status_code == 200
    hit, = http.json()["matches"]
    args = {k: v for k, v in search_args.items() if k != "allow_cloud"} | {"allow_query_cloud": True}
    from test_rag_search import FakeSelection, FakePlanning
    class PartSelection(FakeSelection):
        def generate(self, messages, *, before_send):
            evidence = json.loads(messages[-1]["content"])["evidence"]
            self.payload = {"status": "matched", "selected_ids": [evidence[0]["id"]]}
            return super().generate(messages, before_send=before_send)
    original_answers, original_planning = service.answer_client, getattr(service, "planning_client", None)
    service.answer_client, service.planning_client = PartSelection(), FakePlanning()
    reader = create_mcp_client(client, "preset-reader", docs.values())
    client.app.state.mcp_profiles = parse_profiles({"preset-reader": {
        "allowed_presets": ["fast", "enhanced"], "default_preset": "fast", "allow_evidence_cloud": True}})
    result = rpc(client, reader, "tools/call", {"name": "NoodleKB_Search", "arguments": {
        "query": "needle", "preset": "enhanced"}}).json()["result"]
    assert not result.get("isError")
    evidence = structured(result)
    assert evidence["preset"] == "enhanced" and evidence["status"] == "matched" and evidence["questions"] == ["needle"]
    item, = evidence["results"]
    assert set(item) == {"text", "question_ids", "source_path", "source_ref"}
    assert item["question_ids"] == [1] and type(item["question_ids"][0]) is int
    identity = parse_source_ref(item["source_ref"])
    assert all(identity[k] == hit[k] for k in ("file_id", "revision_id", "view_id"))
    assert item["text"] in service.read_revision(**identity)["text"]
    assert len(service.answer_client.calls) == len(service.planning_client.calls) == 1
    service.answer_client, service.planning_client = original_answers, original_planning
    for name in ("retrieve_context", "ask_knowledge"):
        call_args = args | ({"allow_generation_cloud": True} if name == "ask_knowledge" else {})
        response = client.post("/v1/" + name.replace("_", "-"), headers=OWNER, json=call_args)
        assert response.status_code == 200
        direct = getattr(service, name)(**call_args)
        for value in (response.json(), direct):
            assert value["retrieval"]["actual_preset"] == "enhanced"
            assert value["retrieval"]["matches"][0]["read_args"] == hit["read_args"]
            citation = value["citations"][0] if name == "ask_knowledge" else value["context"]["units"][0]["citation"]
            assert citation["read_args"] == hit["read_args"]
    stream = client.post("/v1/ask-knowledge/stream", headers=OWNER,
                         json=args | {"allow_generation_cloud": True})
    events = [part for part in stream.text.split("\n\n") if part.strip()]
    assert stream.status_code == 200 and events[-1].startswith("event: result\n")
    final = json.loads(events[-1].split("data: ", 1)[1])
    assert final["retrieval"]["actual_preset"] == "enhanced"
    assert final["citations"][0]["read_args"] == hit["read_args"]
    assert len(service.answer_client.calls) == 3


def test_weighted_rrf_and_unit_mean_have_independent_numeric_expectations():
    lexical = [{"chunk_id": "a"}, {"chunk_id": "b"}]
    vector = [{"chunk_id": "b"}, {"chunk_id": "a"}]
    merged = rrf_merge(lexical, vector, k=10, weights=(2, 3))
    assert [hit["chunk_id"] for hit in merged] == ["b", "a"]
    assert merged[0]["rrf_score"] == pytest.approx(2 / 12 + 3 / 11)
    assert merged[1]["rrf_score"] == pytest.approx(2 / 11 + 3 / 12)
    assert merged_query_vector([[10.0, 0.0], [0.0, 2.0]]) == pytest.approx([2 ** -0.5] * 2)
    for vectors in ([[0.0, 0.0]], [[1.0, 0.0], [-1.0, 0.0]], [[1.0], [0.0, 1.0]]):
        with pytest.raises(KnowledgeError, check=lambda e: e.code == "EMBEDDING_INVALID_VECTOR"):
            merged_query_vector(vectors)
