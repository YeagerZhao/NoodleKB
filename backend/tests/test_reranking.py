"""Strict bounded native reranking; all requests use in-memory transports."""
import json
from dataclasses import replace

import httpx
import pytest

from noodlekb.reranking import RerankClient, RerankConfig, RerankError

@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda seconds: None)



def configured(**changes):
    return replace(RerankConfig("synthetic-secret", "https://rerank.example/private/native", "qwen3-rerank"), **changes)


def client_for(payload=None, *, status=200):
    calls = []
    def handle(request):
        calls.append(request)
        if payload is None:
            count = len(json.loads(request.content)["input"]["documents"])
            body = {"output": {"results": [{"index": i, "relevance_score": i/count} for i in reversed(range(count))]},
                    "usage": {"total_tokens": 10}}
        else:
            body = payload
        return httpx.Response(status, content=json.dumps(body))
    return RerankClient(configured(), transport=httpx.MockTransport(handle)), calls


def test_all_forty_documents_sent_once_without_truncation():
    client, calls = client_for()
    inputs = ["public original " + str(i) for i in range(40)]
    events = []
    result = client.rank("public query", inputs, before_send=lambda: events.append("allowed"), token_counter=len)
    assert events == ["allowed"] and len(calls) == 1
    body = json.loads(calls[0].content)
    assert body["input"]["documents"] == inputs and body["parameters"]["top_n"] == 40
    assert result.order == list(reversed(range(40)))
    assert result.scores == [i/40 for i in range(40)]
    assert result.profile_hash == client.config.profile_hash
    assert 0 < calls[0].extensions["timeout"]["read"] <= 30


def test_denied_and_oversize_requests_send_nothing():
    client, calls = client_for()
    with pytest.raises(RerankError, match="not_authorized"):
        client.rank("query", ["public"], before_send=lambda: False)
    with pytest.raises(RerankError, match="input_too_long"):
        client.rank("query", ["x"*4001], before_send=lambda: True, token_counter=len)
    assert calls == []


@pytest.mark.parametrize("results", [
    [{"index": 0, "relevance_score": .9}, {"index": 0, "relevance_score": .8}],
    [{"index": 0, "relevance_score": .9}],
    [{"index": 0, "relevance_score": .9}, {"index": 2, "relevance_score": .8}],
    [{"index": True, "relevance_score": .9}, {"index": 0, "relevance_score": .8}],
    [{"index": 0, "relevance_score": True}, {"index": 1, "relevance_score": .8}],
    [{"index": 0, "relevance_score": float("nan")}, {"index": 1, "relevance_score": .8}],
])
def test_invalid_provider_ranking_never_becomes_valid(results):
    client, calls = client_for({"output": {"results": results}})
    with pytest.raises(RerankError, match="invalid_response"):
        client.rank("query", ["one", "two"], before_send=lambda: True)
    assert len(calls) == 1


def test_failures_retry_once_and_profile_excludes_secret():
    client, calls = client_for(status=503)
    with pytest.raises(RerankError, match="http_error"):
        client.rank("query", ["public"], before_send=lambda: True)
    assert len(calls) == 2
    assert "synthetic-secret" not in repr(client.config) and "rerank.example" not in repr(client.config)
    assert client.config.profile_hash == configured(api_key="rotated").profile_hash
    assert client.config.profile_hash != configured(endpoint="https://rerank.example/other").profile_hash
