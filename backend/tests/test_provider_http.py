"""No network, database or real waiting: the send boundary is tested directly."""
from concurrent.futures import CancelledError
from datetime import datetime, timezone
from email.utils import format_datetime
import ssl

import httpx
import pytest

from noodlekb import provider_http
from noodlekb.answers import AnswerClient, AnswerConfig, AnswerError
from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig, EmbeddingError
from noodlekb.errors import KnowledgeError
from noodlekb.query_translation import TranslationClient, TranslationConfig, TranslationError
from noodlekb.reranking import RerankClient, RerankConfig, RerankError


SECRET = "synthetic-private-value"
URL = "https://provider.example/private/v1"


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 0.0
        waits = []
        def sleep(self, seconds):
            self.waits.append(seconds)
            self.now += seconds
    clock = Clock()
    monkeypatch.setattr(provider_http, "monotonic", lambda: clock.now)
    monkeypatch.setattr(provider_http, "sleep", clock.sleep)
    monkeypatch.setattr(provider_http, "time", lambda: 1000.0)
    return clock


def send(handler, *, before_send=lambda: True, timeout=5.0):
    return provider_http.post_json(URL, headers={"Authorization": "Bearer " + SECRET},
        json={"query": SECRET}, timeout_seconds=timeout, before_send=before_send,
        provider_id="dashscope", model="fixture-model", transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("failure", [429, 502, 503, 504, httpx.ReadTimeout(SECRET), httpx.ConnectError(SECRET)])
def test_one_retry_shares_deadline_and_requires_permission(clock, failure):
    calls, permissions = [], []
    def handle(request):
        calls.append(request)
        clock.now += 1.0
        if len(calls) == 1:
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure, text=SECRET)
        return httpx.Response(200, json={"ok": True})
    sent = send(handle, before_send=lambda: permissions.append(clock.now))
    assert len(calls) == 2 and permissions == [0.0, 1.2]
    assert calls[0].extensions["timeout"]["read"] == 5.0
    assert calls[1].extensions["timeout"]["read"] == 3.8
    assert calls[0].content == calls[1].content
    assert sent.attempts == 2 and sent.elapsed_seconds == 2.2
    assert sent.usage({"total_tokens": 7}) == "unknown"


def test_retry_exhaustion_has_safe_metadata_and_two_send_limit(clock):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(503, json={"error": {"message": SECRET}}, headers={"private": SECRET})
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle)
    error = EmbeddingError("embedding_provider_http_error", caught.value)
    public = provider_http.public_error_message(error, "查询向量")
    assert caught.value.attempts == 2 and caught.value.status == 503
    assert caught.value.category == "unavailable" and len(calls) == 2
    assert all(value in public for value in ("查询向量", "dashscope", "fixture-model", "503", "2"))
    assert SECRET not in public and URL not in public
    assert SECRET not in repr(caught.value) and SECRET not in repr(vars(caught.value))


@pytest.mark.parametrize("status,code,category", [
    (400, None, "invalid_request"), (401, None, "authentication"),
    (403, None, "authentication"), (404, None, "not_found"), (402, None, "balance"),
    (403, "Arrearage", "balance"), (403, "isv.OUT_OF_SERVICE", "balance"),
    (429, "Throttling.AllocationQuota", "quota"), (429, "insufficient_quota", "quota"),
    (301, None, "http_error"), (500, None, "http_error"),
])
def test_permanent_failures_are_never_retried(clock, status, code, category):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(status, json={"error": {"code": code, "message": SECRET}},
                              headers={"Location": URL + "/redirect"})
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle)
    assert len(calls) == caught.value.attempts == 1
    assert caught.value.category == category and clock.waits == []


def test_body_mentions_of_balance_do_not_become_billing_errors(clock):
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(lambda request: httpx.Response(503, text="insufficient balance " + SECRET))
    assert caught.value.category == "unavailable" and caught.value.attempts == 2


@pytest.mark.parametrize("raw,expected", [("0.5", .5), ("1", 1.0), ("garbage", .2), ("-1", .2), ("NaN", .2)])
def test_retry_after_short_valid_wait_is_honored(clock, raw, expected):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(429 if len(calls) == 1 else 200, headers={"Retry-After": raw})
    assert send(handle).attempts == 2 and clock.waits == [expected]


def test_retry_after_http_date_is_honored(clock):
    date = format_datetime(datetime.fromtimestamp(1001, tz=timezone.utc), usegmt=True)
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(503 if len(calls) == 1 else 200, headers={"Retry-After": date})
    assert send(handle).attempts == 2 and clock.waits == [1.0]


@pytest.mark.parametrize("raw,timeout", [("2", 5.0), ("1", 1.0)])
def test_retry_after_too_long_or_no_budget_does_not_send_early(clock, raw, timeout):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": raw})
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle, timeout=timeout)
    assert len(calls) == caught.value.attempts == 1 and clock.waits == []


def test_first_send_using_full_deadline_cannot_get_second_timeout_budget(clock):
    calls = []
    def handle(request):
        calls.append(request)
        clock.now += 5
        raise httpx.ReadTimeout(SECRET)
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle)
    assert len(calls) == caught.value.attempts == 1 and clock.waits == []


@pytest.mark.parametrize("deny_at", [1, 2])
@pytest.mark.parametrize("denial", [False, RuntimeError(SECRET), CancelledError(), KnowledgeError("BUDGET_STOP", "预算停止", 403)])
def test_each_send_checks_permission_and_stops_on_denial(clock, deny_at, denial):
    calls, permits = [], []
    def permit():
        permits.append(True)
        if len(permits) != deny_at:
            return True
        if isinstance(denial, Exception):
            raise denial
        return denial
    def handle(request):
        calls.append(request)
        return httpx.Response(503)
    expected = type(denial) if isinstance(denial, (KnowledgeError, CancelledError)) else provider_http.ProviderFailure
    with pytest.raises(expected) as caught:
        send(handle, before_send=permit)
    assert len(calls) == deny_at - 1 and len(permits) == deny_at
    if isinstance(caught.value, provider_http.ProviderFailure):
        assert caught.value.category == "not_authorized" and caught.value.attempts == deny_at - 1


def test_callback_time_and_wait_belong_to_shared_deadline(clock):
    calls, permits = [], []
    def permit():
        permits.append(True)
        clock.now += 3
    def handle(request):
        calls.append(request)
        return httpx.Response(503)
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle, before_send=permit)
    assert len(calls) == caught.value.attempts == 1 and len(permits) == 2
    assert calls[0].extensions["timeout"]["read"] == 2.0


def test_sleep_overrun_cannot_start_second_send(clock, monkeypatch):
    calls, permits = [], []
    monkeypatch.setattr(provider_http, "sleep", lambda seconds: setattr(clock, "now", 10))
    def handle(request):
        calls.append(request)
        return httpx.Response(503)
    with pytest.raises(provider_http.ProviderFailure):
        send(handle, before_send=lambda: permits.append(True))
    assert len(calls) == len(permits) == 1


@pytest.mark.parametrize("cause", [ssl.SSLCertVerificationError(SECRET), httpx.RemoteProtocolError(SECRET), ValueError(SECRET)])
def test_tls_bad_protocol_and_client_configuration_do_not_retry(clock, cause):
    calls = []
    def handle(request):
        calls.append(request)
        if isinstance(cause, ssl.SSLError):
            raise httpx.ConnectError(SECRET) from cause
        raise cause
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle)
    assert len(calls) == 1 and clock.waits == []
    assert caught.value.category == ("tls" if isinstance(cause, ssl.SSLError) else
                                     "invalid_response" if isinstance(cause, httpx.RemoteProtocolError) else "transport")


def clients():
    vector = [1.] + [0.] * 1023
    yield EmbeddingClient, EmbeddingConfig(SECRET, URL), lambda c, hook: c.embed(["public"], before_send=hook), {
        "data": [{"index": 0, "embedding": vector}], "usage": {"total_tokens": 9}}
    yield AnswerClient, AnswerConfig(SECRET, URL, model="fixture"), lambda c, hook: c.generate(
        [{"role": "user", "content": "public"}], before_send=hook), {
        "choices": [{"message": {"content": "{}"}}], "usage": {"total_tokens": 9}}
    yield RerankClient, RerankConfig(SECRET, URL), lambda c, hook: c.rank("public", ["public"], before_send=hook), {
        "output": {"results": [{"index": 0, "relevance_score": .9}]}, "usage": {"total_tokens": 9}}
    yield TranslationClient, TranslationConfig(SECRET, URL, model="fixture"), lambda c, hook: c.translate("public", before_send=hook), {
        "choices": [{"message": {"content": '{"translated_query":"公开"}'}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 9}}


@pytest.mark.parametrize("client_type,config,invoke,payload", list(clients()))
def test_all_four_providers_retry_success_keeps_valid_result_with_unknown_total_usage(clock, client_type, config, invoke, payload):
    calls, permissions = [], []
    def handle(request):
        calls.append(request)
        return httpx.Response(503 if len(calls) == 1 else 200, json=payload)
    result = invoke(client_type(config, transport=httpx.MockTransport(handle)), lambda: permissions.append(True))
    assert len(calls) == len(permissions) == 2 and result.usage == "unknown"


@pytest.mark.parametrize("client_type,config,invoke,payload", list(clients()))
def test_all_four_providers_bad_success_response_is_not_retried(clock, client_type, config, invoke, payload):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, text=SECRET)
    with pytest.raises((EmbeddingError, AnswerError, RerankError, TranslationError)) as caught:
        invoke(client_type(config, transport=httpx.MockTransport(handle)), lambda: True)
    assert caught.value.failure.category == "invalid_response"
    assert caught.value.failure.attempts == len(calls) == 1
    assert SECRET not in provider_http.public_error_message(caught.value, "证据判断")


def test_fake_client_errors_remain_single_argument_compatible():
    for error in (EmbeddingError("embedding_timeout"), AnswerError("answer_timeout"),
                  RerankError("rerank_timeout"), TranslationError("translation_timeout")):
        assert error.failure is None and "请求超时" in provider_http.public_error_message(error, "合成阶段")


@pytest.mark.parametrize("expected_attempts", [1, 2])
def test_late_success_response_is_timeout_without_another_send(clock, expected_attempts):
    calls = []
    def handle(request):
        calls.append(request)
        if len(calls) < expected_attempts:
            return httpx.Response(503)
        clock.now = 6.0
        return httpx.Response(200, json={"ok": True})
    with pytest.raises(provider_http.ProviderFailure) as caught:
        send(handle, timeout=5.0)
    assert caught.value.category == "timeout" and caught.value.status == 200
    assert caught.value.attempts == len(calls) == expected_attempts
    assert len(clock.waits) == expected_attempts - 1


@pytest.mark.parametrize("provider_id", ["openai", "openai-compatible"])
def test_openai_explicit_insufficient_quota_is_not_retried_or_called_billing(clock, provider_id):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(429, json={"error": {"code": "insufficient_quota", "message": SECRET}})
    with pytest.raises(provider_http.ProviderFailure) as caught:
        provider_http.post_json(URL, headers={}, json={"query": SECRET}, timeout_seconds=5.0,
            before_send=lambda: True, provider_id=provider_id, model="fixture-model",
            transport=httpx.MockTransport(handle))
    assert caught.value.category == "quota" and caught.value.status == 429
    assert caught.value.attempts == len(calls) == 1 and clock.waits == []
    public = provider_http.public_error_message(AnswerError("answer_provider_http_error", caught.value), "证据判断")
    assert "额度限制" in public and "余额" not in public and SECRET not in public
