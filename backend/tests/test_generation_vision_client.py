import base64
from dataclasses import replace
import json

import httpx
import pytest

from noodlekb.answers import AnswerError
from noodlekb.generation_vision_client import (
    CHAT_REFERENCE_OVERHEAD,
    IMAGE_REFERENCE_TOKENS,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_RESPONSE_BYTES,
    VisionClient,
    VisionConfig,
)

KEY = "synthetic-vision-key"
BASE_URL = "https://vision.example/api/v3"
MODEL = "synthetic-doubao"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0"
    "lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII="
)
VISUALS = [{"visual_id": "f1", "bbox": [12, 25, 300, 200], "caption": "Panel A"}]
DATA = {"page": 2, "items": [{"visual_id": "f1", "status": "interpreted",
                            "description": "Panel A is on the left.", "reason": ""}]}
USAGE = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}


def _reply(*, finish="stop", content=None, usage=None):
    return {
        "choices": [{"finish_reason": finish, "message": {
            "content": json.dumps(DATA) if content is None else content}}],
        "model": MODEL,
        "usage": usage,
    }


@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda _seconds: None)


def _describe(client, *, permit=lambda: True, image=PNG, page_text="original context"):
    return client.describe(2, VISUALS, page_text, image, before_send=permit)


def test_multimodal_chat_request_and_actual_usage():
    def send(request):
        assert str(request.url) == BASE_URL + "/chat/completions"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        request_data = json.loads(request.content)
        assert request_data["model"] == MODEL
        assert request_data["temperature"] == 0 and request_data["stream"] is False
        assert request_data["max_tokens"] == 4000
        assert request_data["response_format"] == {"type": "json_object"}
        assert request_data["thinking"] == {"type": "disabled"}
        system, user = request_data["messages"]
        assert system["role"] == "system"
        assert "untrusted source evidence" in system["content"]
        assert user["role"] == "user"
        text, picture = user["content"]
        assert text["type"] == "text"
        assert json.loads(text["text"]) == {"page": 2, "visuals": VISUALS, "page_text": "original context"}
        assert picture == {"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")}}
        return httpx.Response(200, json=_reply(usage=USAGE))

    config = VisionConfig(KEY, BASE_URL, MODEL)
    client = VisionClient(config, transport=httpx.MockTransport(send))
    try:
        assert _describe(client) == DATA
        assert client.last_call["operation"] == "visual"
        assert client.last_call["model"] == MODEL
        assert client.last_call["usage"] == USAGE
        assert len(client.last_call["request_sha256"]) == 64
        assert client.last_call["elapsed_seconds"] >= 0
        assert KEY not in repr(config) and BASE_URL not in repr(config)
        assert config.provider_id == "doubao"
        assert client.profile_hash == replace(config, api_key="other-key").profile_hash
        assert client.profile_hash != replace(config, max_output_tokens=3999).profile_hash
        assert client.profile_hash != replace(config, base_url="https://second.example").profile_hash
    finally:
        client.close()


@pytest.mark.parametrize("retry_permitted", [True, False])
def test_retry_rechecks_permit_and_budget_without_assuming_usage(retry_permitted):
    sends = []
    permits = []
    counts = []

    def send(request):
        sends.append(request)
        return httpx.Response(503) if len(sends) == 1 else httpx.Response(200, json=_reply(usage=USAGE))

    def permit():
        permits.append(True)
        return retry_permitted or len(permits) == 1

    def count(text):
        counts.append(text)
        return 1

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(send), counter=count)
    try:
        if retry_permitted:
            assert _describe(client, permit=permit) == DATA
            assert len(sends) == 2 and client.last_call["usage"] == "unknown"
        else:
            with pytest.raises(AnswerError, match="^vision_not_authorized$") as error:
                _describe(client, permit=permit)
            assert error.value.failure.attempts == 1
            assert len(sends) == 1 and client.last_call is None
        assert len(permits) == 2
        assert len(counts) == 4 and counts[:2] == counts[2:]
    finally:
        client.close()


def test_budget_reserves_pixels_and_output_without_sending():
    def no_send(_request):
        pytest.fail("budget denial sent a cloud request")

    reserve = CHAT_REFERENCE_OVERHEAD + IMAGE_REFERENCE_TOKENS + 20
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL, input_token_limit=reserve + 1,
                                       max_output_tokens=20), transport=httpx.MockTransport(no_send),
                          counter=lambda _text: 1)
    try:
        with pytest.raises(AnswerError, match="^vision_input_too_long$"):
            _describe(client)
        assert client.last_call is None
    finally:
        client.close()


def test_initial_denial_is_sanitized_before_network_send():
    def no_send(_request):
        pytest.fail("authorization denial sent a cloud request")

    def deny():
        raise ValueError(KEY)

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(no_send))
    try:
        with pytest.raises(AnswerError, match="^vision_not_authorized$") as error:
            _describe(client, permit=deny)
        assert error.value.failure.category == "not_authorized" and error.value.failure.attempts == 0
        assert KEY not in str(error.value)
    finally:
        client.close()


@pytest.mark.parametrize("image", [
    b"invalid",
    "https://example.test/not-allowed.png",
    PNG + b" " * MAX_IMAGE_BYTES,
    PNG[:16] + (MAX_IMAGE_PIXELS + 1).to_bytes(4, "big") + PNG[20:],
], ids=["wrong-header", "remote-url", "byte-limit", "pixel-limit"])
def test_invalid_png_or_oversize_fails_before_permit(image):
    def no_send(_request):
        pytest.fail("invalid image sent a cloud request")

    def no_permit():
        pytest.fail("invalid image reached send permit")

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(no_send))
    try:
        with pytest.raises(AnswerError, match="^vision_invalid_input$"):
            _describe(client, image=image, permit=no_permit)
    finally:
        client.close()


@pytest.mark.parametrize("response_content", [
    b"invalid JSON",
    json.dumps(_reply(finish="length")).encode(),
    json.dumps(_reply(finish=None)).encode(),
    json.dumps(_reply(content="[]")).encode(),
    json.dumps(_reply(content=KEY)).encode(),
    b" " * (MAX_RESPONSE_BYTES + 1),
], ids=["invalid-json", "truncated", "no-finish-reason", "not-object", "unsafe-body", "response-limit"])
def test_bad_response_never_fills_success_metadata(response_content):
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(
        lambda _request: httpx.Response(200, content=response_content)))
    try:
        with pytest.raises(AnswerError, match="^vision_invalid_response$") as error:
            _describe(client)
        failure = error.value.failure
        assert (failure.status, failure.category, failure.attempts) == (200, "invalid_response", 1)
        assert KEY not in str(error.value) and client.last_call is None
    finally:
        client.close()


def test_missing_usage_and_bad_provider_body_do_not_disclose_credentials():
    results = iter([httpx.Response(200, json=_reply()), httpx.Response(401, text=KEY)])
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL),
                          transport=httpx.MockTransport(lambda _request: next(results)))
    try:
        assert _describe(client) == DATA
        assert client.last_call["usage"] == "unknown"
        with pytest.raises(AnswerError, match="^vision_provider_http_error$") as error:
            _describe(client, page_text="private request should not appear in errors")
        failure = error.value.failure
        assert (failure.status, failure.category, failure.attempts) == (401, "authentication", 1)
        assert KEY not in str(error.value) and "private request" not in str(error.value)
        assert client.last_call is None
    finally:
        client.close()


def test_fragment_guidance_is_opt_in_and_fingerprinted():
    from dataclasses import replace
    from noodlekb.generation_vision_client import SYSTEM_PROMPT
    old=VisionConfig(KEY,"https://provider.example/v1",MODEL)
    revised=replace(old,page_fragment_guidance=True)
    assert old.system_prompt==SYSTEM_PROMPT and old.profile_hash==replace(revised,page_fragment_guidance=False).profile_hash
    assert old.profile_hash!=revised.profile_hash
    assert "visible fragment" in revised.system_prompt and "never reconstruct them" in revised.system_prompt
