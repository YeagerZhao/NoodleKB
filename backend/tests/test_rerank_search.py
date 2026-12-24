"""Real isolated PG tests for reranking and races with in-memory providers."""
import json

import httpx
import pytest

from noodlekb.access import Actor
from noodlekb.errors import KnowledgeError
from noodlekb.hybrid import rrf_merge
from noodlekb.reranking import RerankClient, RerankConfig, RerankError
from test_hybrid_search import hybrid_service, indexed_documents
from test_qa import FakeAnswers
from test_read_access import OWNER, create_client, create_mcp_client, grant, rpc
from test_search_api import structured


def prepare(hybrid_service, *, status=200, mutate=None, documents=None):
    client, service, embeddings = hybrid_service
    if documents is None:
        documents = {f"public-{i}.md": f"# Needle\n\nneedle public condition MARKER_{i}.\n" for i in range(8)}
    sources = indexed_documents(service, documents)
    calls = []
    def respond(request):
        payload = json.loads(request.content)
        calls.append(payload)
        if mutate is not None:
            mutate(payload)
        count = len(payload["input"]["documents"])
        return httpx.Response(status, json={"output": {"results": [
            {"index": i, "relevance_score": i/count} for i in range(count)]}})
    service.rerank_client = RerankClient(RerankConfig("synthetic", "https://synthetic.invalid/native", "qwen3-rerank"),
        transport=httpx.MockTransport(respond))
    service.rerank_token_counter = len
    service.allow_rerank_cloud = True
    return client, service, embeddings, sources, calls


def test_default_k60_and_optin_k10(hybrid_service):
    _, service, _, _, calls = prepare(hybrid_service)
    plain = service.search("needle", mode="hybrid", allow_cloud=True)
    assert "rerank" not in plain and calls == []
    for match in plain["matches"]:
        assert match["score"] == pytest.approx(sum(1/(60+r) for r in match["route_ranks"].values() if r is not None))
    result = service.search("needle", mode="hybrid", allow_cloud=True, allow_rerank_cloud=True)
    assert result["rerank"]["actual"] is True and result["rerank"]["rrf_k"] == 10
    assert len(calls) == 1 and len(calls[0]["input"]["documents"]) == 8 > 5
    by_id = {row["chunk_id"]: row for row in result.rerank_state.snapshot}
    expected = [service.index_profile.embedding_input(by_id[c["chunk_id"]]["title"], c["section_path"], c["text"])
                for c in result.rerank_state.pool]
    assert calls[0]["input"]["documents"] == expected
    assert all(text.startswith("Needle\n") for text in expected)
    assert result["matches"][0]["chunk_id"] == result.rerank_state.pool[-1]["chunk_id"]
    assert len(result["matches"]) == 5 and "rerank_state" not in json.dumps(result)


def test_rerank_sends_only_rrf_top20_and_returns_reranked_top5(hybrid_service):
    _, _, embeddings = hybrid_service
    embeddings.vectors = {"LEXICAL_MARKER": (0.0, 1.0)}
    documents = {
        f"lexical-{i:02}.md": f"# Needle\n\nneedle LEXICAL_MARKER_{i:02}.\n" for i in range(20)
    }
    documents.update({
        f"vector-{i}.md": f"# Vector\n\nsemantic evidence VECTOR_MARKER_{i}.\n" for i in range(4)
    })
    _, service, _, _, calls = prepare(hybrid_service, documents=documents)

    query = "needle"
    lexical = service.search(query, mode="lexical", top_k=20)["matches"]
    vector = service.search(query, mode="vector", allow_cloud=True, top_k=20)["matches"]
    assert len(lexical) == len(vector) == 20
    full_pool = rrf_merge(lexical, vector, k=10, limit=40)
    assert len(full_pool) == 24
    expected_pool = full_pool[:20]
    expected_documents = [
        service.index_profile.embedding_input(hit["title"], hit["section_path"], hit["text"])
        for hit in expected_pool
    ]

    result = service.search(query, mode="hybrid", allow_cloud=True, allow_rerank_cloud=True)

    assert result["rerank"]["actual"] is True and result["rerank"]["pool_count"] == 20
    assert len(calls) == 1 and calls[0]["input"]["documents"] == expected_documents
    assert [hit["chunk_id"] for hit in result["matches"]] == [
        hit["chunk_id"] for hit in reversed(expected_pool[-5:])
    ]


def test_independent_policy_and_bad_mode_reject_before_query_or_rerank(hybrid_service):
    _, service, embeddings, _, calls = prepare(hybrid_service)
    before = len(embeddings.calls)
    service.allow_rerank_cloud = False
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "RERANK_NOT_AUTHORIZED"):
        service.search("needle", mode="hybrid", allow_cloud=True, allow_rerank_cloud=True)
    service.allow_rerank_cloud = True
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_RERANK_MODE"):
        service.search("needle", mode="vector", allow_cloud=True, allow_rerank_cloud=True)
    assert len(embeddings.calls) == before and calls == []


def test_http_mcp_and_qa_pass_explicit_rerank_permission(hybrid_service):
    client, service, _, docs, calls = prepare(hybrid_service)
    reader = create_mcp_client(client, "rerank-http-reader", docs.values())
    args = {"query": "needle", "mode": "hybrid", "allow_cloud": True, "allow_rerank_cloud": True}
    http = client.get("/v1/search", headers=OWNER, params=args)
    assert http.status_code == 200 and http.json()["rerank"]["actual"]
    mcp = rpc(client, reader, "tools/call", {"name": "NoodleKB_Search", "arguments": args}).json()["result"]
    assert mcp.get("isError") is True  # Fine-grained controls remain on HTTP only.
    service.answer_client, service.allow_generation_cloud = FakeAnswers(), True
    body = client.post("/v1/ask-knowledge", headers=OWNER, json={"query": "needle", "mode": "hybrid",
        "allow_query_cloud": True, "allow_generation_cloud": True, "allow_rerank_cloud": True})
    assert body.status_code == 200 and body.json()["retrieval"]["rerank"]["actual"]
    assert len(calls) == 2 and len(service.answer_client.calls) == 1


@pytest.mark.parametrize("failure", ["provider", "budget"])
def test_rerank_failure_never_delivers_unreranked_pool(hybrid_service, failure):
    _, service, _, _, calls = prepare(hybrid_service, status=503 if failure == "provider" else 200)
    if failure == "budget":
        def refuse(*args):
            raise RerankError("rerank_budget_exhausted")
        service.rerank_before_send = refuse
    code = "RERANK_PROVIDER_HTTP_ERROR" if failure == "provider" else "RERANK_BUDGET_EXHAUSTED"
    with pytest.raises(KnowledgeError, check=lambda e: e.code == code):
        service.search("needle", mode="hybrid", allow_cloud=True, allow_rerank_cloud=True)
    assert len(calls) == (2 if failure == "provider" else 0)


@pytest.mark.parametrize("change", ["rerank_policy", "query_policy", "revoke_pool"])
def test_policy_or_nonselected_pool_revocation_during_provider_is_fatal(hybrid_service, change):
    client, service, _, docs, calls = prepare(hybrid_service)
    create_client(client, "rerank-reader")
    for doc in docs.values():
        grant(client, "rerank-reader", doc)
    original = service.rerank_client._transport
    def changed(request):
        payload = json.loads(request.content)
        if change == "rerank_policy":
            service.allow_rerank_cloud = False
        elif change == "query_policy":
            service.allow_query_cloud = False
        else:
            first = payload["input"]["documents"][0]
            name = next(name for name in docs if ("MARKER_"+name.removeprefix("public-").removesuffix(".md")) in first)
            grant(client, "rerank-reader", docs[name], allowed=False)
        return original.handle_request(request)
    original_client = service.rerank_client
    service.rerank_client = RerankClient(original_client.config, transport=httpx.MockTransport(changed))
    try:
        with pytest.raises(KnowledgeError, check=lambda e: e.code in {"RERANK_CONFIGURATION_CHANGED", "RERANK_EVIDENCE_CHANGED"}):
            service.search("needle", actor=Actor("rerank-reader"), mode="hybrid", allow_cloud=True, allow_rerank_cloud=True)
    finally:
        original_client.close()
    assert len(calls) == 1


def test_pre_send_policy_change_is_zero_rerank_calls(hybrid_service):
    _, service, _, _, calls = prepare(hybrid_service)
    def revoke(*args):
        service.allow_rerank_cloud = False
        return True
    service.rerank_before_send = revoke
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "RERANK_CONFIGURATION_CHANGED"):
        service.search("needle", mode="hybrid", allow_cloud=True, allow_rerank_cloud=True)
    assert calls == []


def test_qa_rechecks_non_top5_rerank_pool_after_generation(hybrid_service, monkeypatch):
    client, service, _, docs, calls = prepare(hybrid_service)
    create_client(client, "rerank-answer-reader")
    for doc in docs.values():
        grant(client, "rerank-answer-reader", doc)
    captured = []
    original_search = service.search
    def capture(*args, **kwargs):
        result = original_search(*args, **kwargs)
        captured.append(result)
        return result
    monkeypatch.setattr(service, "search", capture)
    def revoke_nonselected():
        result = captured[0]
        unselected = next(c for c in result.rerank_state.pool if c["chunk_id"] not in {h["chunk_id"] for h in result["matches"]})
        doc = next(d for d in docs.values() if d["file_id"] == unselected["file_id"])
        grant(client, "rerank-answer-reader", doc, allowed=False)
    service.answer_client, service.allow_generation_cloud = FakeAnswers(change=revoke_nonselected), True
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "RERANK_EVIDENCE_CHANGED"):
        service.ask_knowledge("needle", actor=Actor("rerank-answer-reader"), mode="hybrid",
            allow_query_cloud=True, allow_generation_cloud=True, allow_rerank_cloud=True)
    assert len(calls) == len(service.answer_client.calls) == len(captured) == 1
