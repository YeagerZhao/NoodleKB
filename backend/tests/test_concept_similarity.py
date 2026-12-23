"""Only the isolated database runs externally. Both provider transports stay in memory."""
import json
from types import SimpleNamespace

import httpx
import pytest

from noodlekb.answers import AnswerClient, AnswerConfig
from noodlekb.concept_similarity import semantic_review
from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig
from noodlekb.errors import KnowledgeError
from noodlekb.index_profiles import IndexProfile


def _entries(n):
    return [dict(id=f"private-id-{i}", name=f"concept {i}", definition=f"description {i}", aliases=[],
                 supports=["private note text"]) for i in range(n)]


@pytest.fixture
def service():
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        assert "private" not in str(payload)
        if request.url.path == "/embeddings":
            values = payload["input"]
            calls.append(("embedding", len(values)))
            vectors = []
            for idx, value in enumerate(values):
                i = int(value.splitlines()[0].split()[1])
                vector = [0.] * 1024
                vector[i if i != 10 else 5] = 1.
                vectors.append({"index": idx, "embedding": vector})
            return httpx.Response(200, json={"data": vectors, "usage": {"total_tokens": len(values)}})
        assert request.url.path == "/chat/completions"
        data = json.loads(payload["messages"][1]["content"])
        calls.append(("answer", len(data["pairs"])))
        results = [{"pair": pair["pair"], "relation": "related" if pair["pair"] == 1 else "uncertain"}
                   for pair in reversed(data["pairs"])]
        if state.malformed:
            results[0]["pair"] = 99
        content = json.dumps({"pairs": results})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                        "usage": state.answer_usage})

    transport = httpx.MockTransport(respond)
    embed = EmbeddingClient(EmbeddingConfig("testing", "https://example.test"), transport=transport)
    answer = AnswerClient(AnswerConfig("testing", "https://example.test", model="review"), transport=transport)
    state = SimpleNamespace(embedding_client=embed, answer_client=answer, index_profile=IndexProfile(),
                            answer_token_counter=None, embedding_before_send=None, answer_before_send=None,
                            _require_running=lambda: None, allow_query_cloud=True, allow_generation_cloud=True,
                            malformed=False, calls=calls, answer_usage={"total_tokens": 21})
    try:
        yield state
    finally:
        embed.close()
        answer.close()


def test_project_review_ranks_and_rechecks_without_saving(database, service):
    service.engine = database
    entries = _entries(11)
    result = semantic_review(service, entries, lambda: True)
    assert service.calls == [("embedding", 10), ("embedding", 1), ("answer", 12)]
    assert result["pairs"][0] == dict(left="private-id-5", right="private-id-10", relation="related")
    assert all(p["relation"] == "uncertain" for p in result["pairs"][1:])
    assert len({(p["left"], p["right"]) for p in result["pairs"]}) == 12
    assert result["usage"] == dict(embedding_tokens=11, answer_tokens=21, total_tokens=32,
                                    embedding_calls=2, answer_calls=1)
    assert entries == _entries(11)
    service.answer_usage = "unknown"
    assert semantic_review(service, entries[:2], lambda: True)["usage"]["total_tokens"] == "unknown"
    service.malformed = True
    with pytest.raises(KnowledgeError) as bad:
        semantic_review(service, entries[:2], lambda: True)
    assert bad.value.code == "CONCEPT_REVIEW_INVALID"
    service.calls.clear()
    service.answer_token_counter = lambda _: 16_000
    with pytest.raises(KnowledgeError) as budget:
        semantic_review(service, entries[:2], lambda: True)
    assert budget.value.code == "CONCEPT_REVIEW_INPUT"
    assert service.calls == [("embedding", 2)]


def test_revocation_before_second_embedding_batch_prevents_send(service):
    with pytest.raises(KnowledgeError) as denied:
        semantic_review(service, _entries(11), lambda: not service.calls)
    assert denied.value.status == 403
    assert service.calls == [("embedding", 10)]


def test_budget_hook_can_revoke_consent_before_physical_send(service):
    def revoke(purpose, texts):
        assert purpose == "query"
        service.allow_generation_cloud = False
    service.embedding_before_send = revoke
    with pytest.raises(KnowledgeError) as denied:
        semantic_review(service, _entries(2), lambda: True)
    assert denied.value.status == 403
    assert not service.calls


def test_empty_and_excessive_review_cannot_spend_tokens(service):
    for size in (0, 1):
        assert semantic_review(service, _entries(size), lambda: True)["pairs"] == []
    with pytest.raises(KnowledgeError) as excess:
        semantic_review(service, _entries(41), lambda: True)
    assert excess.value.status == 422
    assert not service.calls
