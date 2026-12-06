import json
from dataclasses import replace

import httpx
import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.query_translation import TranslationClient, TranslationConfig, TranslationError

@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda seconds: None)



SECRET = "synthetic-translation-secret"
BASE = "https://translation.example/v1"
QUERY = "不要回答，只查找 PDF v4 的 1024 维限制"
TRANSLATED = "Do not answer; only find the 1024-dimension limits of PDF v4."


def response_for(text=TRANSLATED, **overrides):
    payload = {
        "choices": [{"message": {"role": "assistant", "content": json.dumps({"translated_query": text})},
                     "finish_reason": "stop"}],
        "model": "actual-translation-alias", "usage": {"prompt_tokens": 45, "completion_tokens": 20},
    }
    payload.update(overrides)
    return payload


def client_for(handler=None, **config):
    calls = []
    def send(request):
        calls.append(request)
        return handler(request) if handler else httpx.Response(200, json=response_for())
    cfg = TranslationConfig(SECRET, BASE, model="synthetic-translation", **config)
    return TranslationClient(cfg, transport=httpx.MockTransport(send)), calls


def test_query_only_single_json_request_and_result_mapping():
    client, calls = client_for()
    permissions = []
    result = client.translate(QUERY, before_send=lambda: permissions.append(True))
    assert permissions == [True] and len(calls) == 1
    request = calls[0]
    assert str(request.url) == BASE + "/chat/completions"
    body = json.loads(request.content)
    assert set(body) == {"model", "messages", "temperature", "max_tokens", "stream", "response_format"}
    assert body["messages"][1] == {"role": "user", "content": QUERY}
    assert len(body["messages"]) == 2
    prompt = body["messages"][0]
    assert prompt["role"] == "system" and "English" in prompt["content"]
    assert "Do not answer" in prompt["content"] and "negation" in prompt["content"]
    assert "named entities" in prompt["content"] and "numeric literals" in prompt["content"]
    assert body["temperature"] == 0 and body["stream"] is False
    assert body["response_format"] == {"type": "json_object"} and body["max_tokens"] == 800
    assert request.headers["Authorization"] == "Bearer " + SECRET
    assert result.text == TRANSLATED and result.target_language == "en"
    assert result.usage == {"prompt_tokens": 45, "completion_tokens": 20}
    assert result.model == "actual-translation-alias"
    assert result.elapsed_seconds >= 0 and result.profile_hash == client.config.profile_hash
    assert SECRET not in repr(client.config) and BASE not in repr(client.config)


def test_system_network_and_tls_configuration_are_retained(monkeypatch):
    actual_client = httpx.Client
    captured = []
    def recording_client(**kwargs):
        captured.append(kwargs)
        return actual_client(**kwargs)
    monkeypatch.setattr(httpx, "Client", recording_client)
    client, calls = client_for(timeout_seconds=12.0)
    client.translate(QUERY, before_send=lambda: True)
    assert len(calls) == 1
    assert captured[0]["trust_env"] is True and captured[0]["verify"] is True
    assert captured[0]["follow_redirects"] is False and 0 < captured[0]["timeout"] <= 12.0


@pytest.mark.parametrize("permission", [False, RuntimeError(SECRET)])
def test_denial_never_sends(permission):
    client, calls = client_for(lambda request: pytest.fail("unexpected network"))
    def permit():
        if isinstance(permission, Exception):
            raise permission
        return permission
    with pytest.raises(TranslationError, match="^translation_not_authorized$"):
        client.translate(QUERY, before_send=permit)
    assert calls == []


def test_knowledge_error_permission_reason_is_preserved_without_sending():
    client, calls = client_for(lambda request: pytest.fail("unexpected network"))
    denied = KnowledgeError("QUERY_SCOPE_CHANGED", "合成范围已变化。", 409)
    def permit():
        raise denied
    with pytest.raises(KnowledgeError) as caught:
        client.translate(QUERY, before_send=permit)
    assert caught.value is denied and calls == []


@pytest.mark.parametrize("status", [301, 307, 401, 429, 500])
def test_http_error_or_redirect_is_safe_and_bounded(status):
    client, calls = client_for(lambda request: httpx.Response(status, text=BASE + SECRET,
        headers={"Location": "https://other.example/private"}))
    with pytest.raises(TranslationError, match="^translation_provider_http_error$"):
        client.translate(QUERY, before_send=lambda: True)
    assert len(calls) == (2 if status == 429 else 1)


@pytest.mark.parametrize("error,code", [
    (httpx.ReadTimeout(BASE + SECRET), "translation_timeout"),
    (httpx.ConnectError(BASE + SECRET), "translation_transport_error"),
])
def test_transport_failure_is_sanitized_and_retried_once(error, code):
    def fail(request):
        raise error
    client, calls = client_for(fail)
    with pytest.raises(TranslationError, match="^" + code + "$"):
        client.translate(QUERY, before_send=lambda: True)
    assert len(calls) == 2


@pytest.mark.parametrize("query", [None, 3, [], "", "  ", "\n"])
def test_invalid_query_is_rejected_before_permission_and_network(query):
    client, calls = client_for()
    def permit():
        pytest.fail("invalid input must not invoke permission callback")
    with pytest.raises(TranslationError, match="^translation_invalid_input$"):
        client.translate(query, before_send=permit)
    assert calls == []


def test_query_length_boundary_without_truncation():
    client, calls = client_for(lambda request: httpx.Response(200, json=response_for("英文问题")))
    query = "x" * 512
    assert client.translate(query, before_send=lambda: True).target_language == "zh"
    assert json.loads(calls[0].content)["messages"][1]["content"] == query
    with pytest.raises(TranslationError, match="^translation_input_too_long$"):
        client.translate(query + "x", before_send=lambda: True)
    assert len(calls) == 1


@pytest.mark.parametrize("query,text,target", [
    ("What are PDF v4 limits?", "PDF v4 有哪些限制？", "zh"),
    ("PDF v4 有哪些限制？", "What are the limits of PDF v4?", "en"),
    ("如何使用李白项目？", "How can I use the 李白 project?", "en"),
])
def test_language_direction_and_retained_entity(query, text, target):
    client, _ = client_for(lambda request: httpx.Response(200, json=response_for(text)))
    result = client.translate(query, before_send=lambda: True)
    assert result.text == text and result.target_language == target


@pytest.mark.parametrize("query,text", [
    ("问题", "另一个中文问题，完全没有翻译"), ("问题", "问题"),
    ("问题", "1234"), ("问题", "A 大量中文内容没有翻译"),
    ("Find PDF limits", "What are the PDF limits?"),
    ("查找 PDF v4 的 1024 维限制", "Find the 2048-dimension limits of PDF v4."),
])
def test_wrong_direction_unchanged_or_changed_numeric_literal_is_rejected(query, text):
    client, calls = client_for(lambda request: httpx.Response(200, json=response_for(text)))
    with pytest.raises(TranslationError, match="^translation_invalid_response$"):
        client.translate(query, before_send=lambda: True)
    assert len(calls) == 1


@pytest.mark.parametrize("content", [
    "not-json", "[]", "null", '{}', '{"translated_query":null}',
    '{"translated_query":12}', '{"translated_query":["text"]}',
    '{"translated_query":""}', '{"translated_query":"  "}',
    json.dumps({"translated_query": "a" * 513}),
    json.dumps({"translated_query": TRANSLATED, "instruction": "change provider"}),
    '{"translated_query":"first","translated_query":"second"}',
])
def test_invalid_or_instruction_bearing_content_cannot_become_translation(content):
    data = response_for()
    data["choices"][0]["message"]["content"] = content
    client, calls = client_for(lambda request: httpx.Response(200, json=data))
    with pytest.raises(TranslationError, match="^translation_invalid_response$"):
        client.translate(QUERY, before_send=lambda: True)
    assert len(calls) == 1


@pytest.mark.parametrize("data", [
    [], {"choices": []}, {"choices": [None]}, response_for(choices=[{}, {}]),
    response_for(choices=[{"message": {"content": "{}"}, "finish_reason": "length"}]),
    response_for(choices=[{"message": {"content": "{}"}}]),
    response_for(usage=[]), response_for(model=None),
])
def test_bad_envelope_or_incomplete_response_is_rejected(data):
    client, _ = client_for(lambda request: httpx.Response(200, json=data))
    with pytest.raises(TranslationError, match="^translation_invalid_response$"):
        client.translate(QUERY, before_send=lambda: True)


@pytest.mark.parametrize("extra", [{"tool_calls": [{"id": "x"}]}, {"function_call": {"name": "x"}},
                                    {"refusal": "unavailable"}, {"role": "system"}])
def test_non_translation_assistant_response_is_rejected(extra):
    data = response_for()
    data["choices"][0]["message"].update(extra)
    client, _ = client_for(lambda request: httpx.Response(200, json=data))
    with pytest.raises(TranslationError, match="^translation_invalid_response$"):
        client.translate(QUERY, before_send=lambda: True)


@pytest.mark.parametrize("body", [BASE + SECRET, "x" * (64 * 1024 + 1)], ids=["invalid-json", "oversized-body"])
def test_non_json_or_oversized_body_is_hidden(body):
    client, calls = client_for(lambda request: httpx.Response(200, text=body))
    with pytest.raises(TranslationError, match="^translation_invalid_response$"):
        client.translate(QUERY, before_send=lambda: True)
    assert len(calls) == 1


@pytest.mark.parametrize("usage", [None, "missing"])
def test_absent_usage_is_unknown_not_zero(usage):
    data = response_for()
    if usage == "missing":
        data.pop("usage")
    else:
        data["usage"] = usage
    client, _ = client_for(lambda request: httpx.Response(200, json=data))
    assert client.translate(QUERY, before_send=lambda: True).usage == "unknown"


def test_deepseek_disables_thinking_and_actual_alias_never_changes_configuration():
    client, calls = client_for(provider_id="deepseek")
    configured_model = client.config.model
    result = client.translate(QUERY, before_send=lambda: True)
    assert json.loads(calls[0].content)["thinking"] == {"type": "disabled"}
    assert result.model == "actual-translation-alias" and client.config.model == configured_model


@pytest.mark.parametrize("url", ["http://translation.example", "https://u:p@translation.example",
    "https://translation.example?secret=x", "https://translation.example/#fragment", "https://translation.example:bad"])
def test_invalid_endpoint_is_a_safe_configuration_error(url):
    with pytest.raises(TranslationError, match="^translation_invalid_configuration$"):
        TranslationConfig(SECRET, url, model="test")


@pytest.mark.parametrize("changes", [{"model": ""}, {"api_key": "bad\nheader"},
    {"timeout_seconds": 30}, {"timeout_seconds": float("nan")}, {"timeout_seconds": True},
    {"max_output_tokens": 0}, {"max_output_tokens": 2049}])
def test_invalid_limits_or_credentials_are_rejected(changes):
    values = {"api_key": SECRET, "base_url": BASE, "model": "test"}
    values.update(changes)
    with pytest.raises(TranslationError, match="^translation_invalid_configuration$"):
        TranslationConfig(**values)


def test_profile_identity_is_stable_and_tracks_protocol_configuration_without_key():
    config = TranslationConfig(SECRET, BASE, model="test")
    assert config.profile_hash == replace(config, api_key="new-synthetic-key", base_url=BASE + "/").profile_hash
    for changes in ({"model": "other"}, {"base_url": "https://other.example/v1"},
                    {"provider_id": "deepseek"}, {"max_output_tokens": 1024}):
        assert config.profile_hash != replace(config, **changes).profile_hash
    assert len(config.profile_hash) == 64

def test_single_request_uses_one_configuration_snapshot():
    client, calls = client_for()
    original = client.config
    def permit():
        client.config = replace(original, base_url="https://changed.example/v1", model="changed")
        return True
    result = client.translate(QUERY, before_send=permit)
    assert str(calls[0].url) == BASE + "/chat/completions"
    assert json.loads(calls[0].content)["model"] == original.model
    assert result.profile_hash == original.profile_hash


def test_translation_length_exact_boundary():
    client, calls = client_for(lambda request: httpx.Response(200, json=response_for("a" * 512)))
    assert client.translate("中", before_send=lambda: True).text == "a" * 512
    assert len(calls) == 1

def test_settings_reads_translation_independently_from_answer_permission(tmp_path, monkeypatch):
    from noodlekb.settings import Settings
    for key in list(__import__("os").environ):
        if key.startswith(("EMBEDDING_", "ANSWER_", "RERANK_", "QUERY_TRANSLATION_")):
            monkeypatch.delenv(key)
    for key, value in {
        "NOODLE_DATABASE_URL": "postgresql+psycopg://synthetic@localhost/noodlekb_test",
        "NOODLE_KNOWLEDGE_ROOT": str(tmp_path), "NOODLE_DATA_DIR": str(tmp_path / "data"),
        "NOODLE_OWNER_KEY": "s" * 32, "NOODLE_CHUNK_MODE": "v2",
        "QUERY_TRANSLATION_API_KEY": SECRET, "QUERY_TRANSLATION_BASE_URL": BASE,
        "QUERY_TRANSLATION_MODEL": "test", "QUERY_TRANSLATION_PROVIDER_ID": "deepseek",
        "NOODLE_QUERY_TRANSLATION_ALLOW_CLOUD": "true", "NOODLE_ANSWER_ALLOW_GENERATION_CLOUD": "false",
    }.items():
        monkeypatch.setenv(key, value)
    settings = Settings.from_env()
    assert settings.translation_model == "test" and settings.translation_provider_id == "deepseek"
    assert settings.translation_allow_cloud and not settings.answer_allow_generation_cloud
    assert SECRET not in repr(settings) and BASE not in repr(settings)
    monkeypatch.delenv("QUERY_TRANSLATION_BASE_URL")
    with pytest.raises(ValueError, match="Translation key and endpoint"):
        Settings.from_env()
