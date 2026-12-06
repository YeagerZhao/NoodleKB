import json

import httpx
import pytest

from noodlekb.answers import AnswerClient, AnswerConfig, AnswerError

@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda seconds: None)



SECRET = "synthetic-secret"
BASE = "https://answer.example/v1"


def client_for(handler):
    calls = []
    def send(request):
        calls.append(request)
        return handler(request)
    cfg = AnswerConfig(SECRET, BASE, model="synthetic-answer")
    return AnswerClient(cfg, transport=httpx.MockTransport(send)), calls


def test_one_bounded_json_request_and_actual_usage():
    client, calls = client_for(lambda request: httpx.Response(200, json={
        "model": "synthetic-answer", "choices": [{"message": {"content": '{"claims":[],"citations":[],"evidence_gaps":["missing"]}'}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 42, "completion_tokens": 9},
    }))
    result = client.generate([{"role": "user", "content": "public fixture"}], before_send=lambda: True)
    assert len(calls) == 1
    assert str(calls[0].url) == BASE + "/chat/completions"
    request = json.loads(calls[0].content)
    assert request["temperature"] == 0 and request["stream"] is False
    assert request["response_format"] == {"type": "json_object"}
    assert result.usage == {"prompt_tokens": 42, "completion_tokens": 9}
    assert result.payload["evidence_gaps"] == ["missing"]
    assert SECRET not in repr(client.config) and BASE not in repr(client.config)


@pytest.mark.parametrize("permission", [False, RuntimeError(SECRET)])
def test_denied_generation_makes_zero_calls(permission):
    client, calls = client_for(lambda request: pytest.fail("no network"))
    def permit():
        if isinstance(permission, Exception):
            raise permission
        return permission
    with pytest.raises(AnswerError, match="^answer_not_authorized$"):
        client.generate([{"role": "user", "content": "private"}], before_send=permit)
    assert calls == []


@pytest.mark.parametrize("status", [301, 401, 429, 500])
def test_error_body_and_redirect_are_hidden_with_bounded_retry(status):
    client, calls = client_for(lambda request: httpx.Response(status, text=SECRET,
        headers={"Location": "https://other.example/leak"}))
    with pytest.raises(AnswerError, match="^answer_provider_http_error$"):
        client.generate([{"role": "user", "content": "public"}], before_send=lambda: True)
    assert len(calls) == (2 if status == 429 else 1)


def test_timeout_is_sanitized_and_retried_once():
    def fail(request):
        raise httpx.ReadTimeout(SECRET)
    client, calls = client_for(fail)
    with pytest.raises(AnswerError, match="^answer_timeout$"):
        client.generate([{"role": "user", "content": "public"}], before_send=lambda: True)
    assert len(calls) == 2


@pytest.mark.parametrize("payload", [
    {"choices": []}, {"choices": [{"message": {"content": "not-json"}}]},
    {"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]},
])
def test_invalid_or_truncated_payload_never_becomes_answer(payload):
    client, _ = client_for(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(AnswerError):
        client.generate([{"role": "user", "content": "public"}], before_send=lambda: True)


@pytest.mark.parametrize("url", ["http://answer.example", "https://u:p@answer.example", "https://answer.example?secret=x"])
def test_tls_endpoint_configuration(url):
    with pytest.raises(AnswerError, match="^answer_invalid_configuration$"):
        AnswerConfig(SECRET, url, model="test")


def test_deepseek_explicitly_disables_thinking_and_records_actual_alias():
    from dataclasses import replace
    client, calls = client_for(lambda request: httpx.Response(200, json={
        "model": "actual-provider-model", "choices": [{"message": {"content": "{}"}}],
    }))
    client.config = replace(client.config, provider_id="deepseek")
    result = client.generate([{"role": "user", "content": "Return JSON"}], before_send=lambda: True)
    assert json.loads(calls[0].content)["thinking"] == {"type": "disabled"}
    assert result.model == "actual-provider-model" and result.usage == "unknown"


@pytest.mark.parametrize("usage", [None, "missing"])
def test_unknown_usage_does_not_discard_valid_json(usage):
    response = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
    if usage != "missing":
        response["usage"] = usage
    client, calls = client_for(lambda request: httpx.Response(200, json=response))
    result = client.generate([{"role": "user", "content": "Return JSON"}], before_send=lambda: True)
    assert result.usage == "unknown" and len(calls) == 1
