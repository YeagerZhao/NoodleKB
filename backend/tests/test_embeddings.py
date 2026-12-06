from dataclasses import FrozenInstanceError, replace
import json

import httpx
import pytest

from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig, EmbeddingError

@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda seconds: None)



SECRET = "synthetic-api-secret"
BASE_URL = "https://provider.example/private-endpoint/v1"


def config(**changes):
    return replace(EmbeddingConfig(api_key=SECRET, base_url=BASE_URL), **changes)


def vector(value=1.0):
    return [value] + [0.0] * 1023


def response(*vectors, **changes):
    return {
        "model": "text-embedding-v4",
        "data": [{"index": index, "embedding": item} for index, item in enumerate(vectors)],
        "usage": {"prompt_tokens": 7, "total_tokens": 7},
        **changes,
    }


def make_client(payload=None, *, status=200, handler=None, **config_changes):
    calls = []

    def send(request):
        calls.append(request)
        if handler is not None:
            return handler(request)
        # Raw bodies also exercise a provider incorrectly sending NaN/Infinity;
        # httpx's json= encoder itself rejects these before a response exists.
        return httpx.Response(status, content=json.dumps(payload), headers={"Content-Type": "application/json"})

    return EmbeddingClient(config(**config_changes), transport=httpx.MockTransport(send)), calls


def test_request_response_order_and_actual_usage():
    payload = response(vector(1), vector(2))
    payload["data"].reverse()
    client, calls = make_client(payload)
    events = []
    result = client.embed(["public example one", "public example two"], before_send=lambda: events.append("allowed"))
    assert events == ["allowed"]
    assert len(calls) == 1
    request = calls[0]
    assert str(request.url) == BASE_URL + "/embeddings"
    assert request.headers["Authorization"] == "Bearer " + SECRET
    assert json.loads(request.content) == {
        "model": "text-embedding-v4", "input": ["public example one", "public example two"],
        "dimensions": 1024, "encoding_format": "float",
    }
    assert all(0 < value <= 30.0 for value in request.extensions["timeout"].values())
    assert result.vectors == [vector(1), vector(2)]
    assert result.usage == {"prompt_tokens": 7, "total_tokens": 7}
    assert result.elapsed_seconds >= 0
    assert result.model == "text-embedding-v4"


def test_missing_usage_is_unknown_and_missing_model_is_permitted():
    payload = response(vector())
    del payload["usage"], payload["model"]
    client, _ = make_client(payload)
    result = client.embed(["public query"], before_send=lambda: None, purpose="query")
    assert result.usage == "unknown"


def test_profile_excludes_secrets_and_is_frozen():
    original = config()
    assert SECRET not in repr(original)
    assert BASE_URL not in repr(original)
    assert original.profile_hash == config(api_key="rotated").profile_hash
    assert original.profile_hash == config(base_url=BASE_URL + "/").profile_hash
    assert len(original.profile_hash) == 64
    with pytest.raises(FrozenInstanceError):
        original.model = "other"


@pytest.mark.parametrize("change", [
    {"provider_id": "other-provider"}, {"model": "other-model"},
    {"input_version": "title-section-v1"}, {"chunk_profile": "chunks-v3"},
    {"base_url": "https://other.example/v1"}, {"base_url": "https://provider.example/other/v1"},
])
def test_profile_changes_when_input_or_model_identity_changes(change):
    assert config().profile_hash != config(**change).profile_hash


@pytest.mark.parametrize("changes", [
    {"base_url": "http://provider.example/v1"},
    {"base_url": "https://user:password@provider.example/v1"},
    {"base_url": "https://provider.example/v1?key=" + SECRET},
    {"base_url": "https://provider.example/v1#fragment"},
    {"base_url": "https://provider.example:invalid/v1"},
    {"base_url": "https://provider.example/with space"},
    {"base_url": "https://provider.example\\@other.example/v1"},
    {"api_key": ""}, {"api_key": "header\r\ninjection"},
    {"dimensions": 512}, {"dimensions": True}, {"max_input_chars": 0},
])
def test_invalid_configuration_is_fixed_error(changes):
    with pytest.raises(EmbeddingError, match="^embedding_invalid_configuration$"):
        config(**changes)


@pytest.mark.parametrize("denial", [False, PermissionError(SECRET), RuntimeError(BASE_URL)])
def test_permission_denial_makes_zero_requests_and_hides_details(denial):
    client, calls = make_client(response(vector()))

    def deny():
        if isinstance(denial, Exception):
            raise denial
        return denial

    with pytest.raises(EmbeddingError, match="^embedding_not_authorized$") as caught:
        client.embed(["private synthetic text"], before_send=deny)
    assert calls == []
    assert SECRET not in repr(caught.value)
    assert BASE_URL not in repr(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("texts", [[], ["one"] * 11, "one", [""], ["   "], [1]])
def test_invalid_input_never_reaches_callback_or_network(texts):
    client, calls = make_client(response(vector()))
    with pytest.raises(EmbeddingError, match="^embedding_invalid_input$"):
        client.embed(texts, before_send=lambda: pytest.fail("must validate before authorization"))
    assert calls == []


def test_too_long_input_is_rejected_without_truncation():
    client, calls = make_client(response(vector()), max_input_chars=3)
    with pytest.raises(EmbeddingError, match="^embedding_input_too_long$"):
        client.embed(["four"], before_send=lambda: pytest.fail("must reject first"))
    assert calls == []


@pytest.mark.parametrize("status", [301, 400, 401, 429, 500])
def test_http_error_retries_only_temporary_status_and_hides_body(status):
    def send(request):
        return httpx.Response(status, headers={"Location": "https://other.example/secret"}, text=SECRET + BASE_URL)

    client, calls = make_client(handler=send)
    with pytest.raises(EmbeddingError, match="^embedding_provider_http_error$"):
        client.embed(["public"], before_send=lambda: True)
    assert len(calls) == (2 if status == 429 else 1)


@pytest.mark.parametrize("exception,code", [
    (httpx.ReadTimeout(SECRET + BASE_URL), "embedding_timeout"),
    (httpx.ConnectError(SECRET + BASE_URL), "embedding_transport_error"),
    (RuntimeError(SECRET + BASE_URL), "embedding_transport_error"),
])
def test_transport_failure_is_sanitized_with_bounded_retry(exception, code):
    def fail(request):
        raise exception

    client, calls = make_client(handler=fail)
    with pytest.raises(EmbeddingError, match="^" + code + "$") as caught:
        client.embed(["public"], before_send=lambda: None)
    assert len(calls) == (2 if isinstance(exception, (httpx.TimeoutException, httpx.NetworkError)) else 1)
    assert SECRET not in repr(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("data", [
    [{"embedding": vector()}],
    [{"index": 1, "embedding": vector()}],
    [{"index": -1, "embedding": vector()}],
    [{"index": True, "embedding": vector()}],
    [], None, ["invalid"],
])
def test_bad_response_index_or_count_is_rejected(data):
    client, _ = make_client(response(vector(), data=data))
    with pytest.raises(EmbeddingError, match="^embedding_invalid_response$"):
        client.embed(["public"], before_send=lambda: True)


def test_duplicate_index_cannot_hide_missing_index():
    client, _ = make_client(response(vector(), vector(), data=[
        {"index": 0, "embedding": vector()}, {"index": 0, "embedding": vector(2)},
    ]))
    with pytest.raises(EmbeddingError, match="^embedding_invalid_response$"):
        client.embed(["one", "two"], before_send=lambda: True)


@pytest.mark.parametrize("bad_vector,code", [
    ([1.0], "embedding_dimension_mismatch"), (None, "embedding_dimension_mismatch"),
    (vector(float("nan")), "embedding_invalid_vector"),
    (vector(float("inf")), "embedding_invalid_vector"),
    (vector(float("-inf")), "embedding_invalid_vector"),
    (vector(True), "embedding_invalid_vector"),
    (vector("1"), "embedding_invalid_vector"),
    (vector(10 ** 400), "embedding_invalid_vector"),
    (vector(0.0), "embedding_invalid_vector"),
])
def test_invalid_vector_never_returns_a_result(bad_vector, code):
    client, _ = make_client(response(bad_vector))
    with pytest.raises(EmbeddingError, match="^" + code + "$"):
        client.embed(["public"], before_send=lambda: True)


@pytest.mark.parametrize("payload,code", [
    (response(vector(), model="wrong"), "embedding_model_mismatch"),
    (response(vector(), usage=None), "embedding_invalid_response"),
    (["not-an-object"], "embedding_invalid_response"),
])
def test_model_and_response_shape_are_checked(payload, code):
    client, _ = make_client(payload)
    with pytest.raises(EmbeddingError, match="^" + code + "$"):
        client.embed(["public"], before_send=lambda: True)


def test_invalid_json_is_sanitized():
    client, _ = make_client(handler=lambda request: httpx.Response(200, text=SECRET))
    with pytest.raises(EmbeddingError, match="^embedding_invalid_response$"):
        client.embed(["public"], before_send=lambda: True)
