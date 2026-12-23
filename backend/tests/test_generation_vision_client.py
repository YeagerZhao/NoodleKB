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
        assert request_data["max_tokens"] == config.max_output_tokens
        assert "response_format" not in request_data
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


def test_compact_visual_input_keeps_ids_and_boxes_and_output_requires_actual_evidence():
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_vision_material import checked_visual_page

    regions = [{"visual_id": "v", "page": 2, "type": "image", "caption": "", "has_image": True,
                "bbox_candidate": [20, 30, 800, 700]}]
    replies = iter([{"description": "A points to B."}, {}])

    def send(request):
        msg = json.loads(request.content)["messages"][1]["content"][0]
        assert json.loads(msg["text"])["visuals"] == [
            {"visual_id": "v", "type": "image", "bbox_candidate": [20, 30, 800, 700]}]
        item = {"visual_id": "v", "status": "interpreted", **next(replies)}
        return httpx.Response(200, json=_reply(content=json.dumps({"page": 2, "items": [item]})))

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(send))
    try:
        def read():
            return checked_visual_page(client.describe(2, regions, "A B", PNG, before_send=lambda: True), 2, regions)
        assert read()["items"][0]["reason"] == ""
        with pytest.raises(KnowledgeError):
            read()
    finally:
        client.close()


@pytest.mark.parametrize("returned", [["v2", "v1"], ["v2"], ["v2", "v2"], ["v1", "v9"]])
def test_page_labels_round_trip_by_identity_only(returned):
    original = [{"visual_id": "p34-v364"}, {"visual_id": "p34-v367"}]

    def send(request):
        message = json.loads(request.content)["messages"][1]["content"][0]
        assert json.loads(message["text"])["visuals"] == [{"visual_id": "v1"}, {"visual_id": "v2"}]
        items = [{"visual_id": key, "status": "interpreted", "description": key} for key in returned]
        return httpx.Response(200, json=_reply(content=json.dumps({"page": 34, "items": items})))

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(send))
    try:
        if returned == ["v2", "v1"]:
            data = client.describe(34, original, "", PNG, before_send=lambda: True)
            assert [(i["visual_id"], i["description"]) for i in data["items"]] == [
                ("p34-v367", "v2"), ("p34-v364", "v1")]
        else:
            with pytest.raises(AnswerError, match="vision_invalid_response"):
                client.describe(34, original, "", PNG, before_send=lambda: True)
        assert original[0]["visual_id"] == "p34-v364"
    finally:
        client.close()


@pytest.mark.parametrize("page,status,description,reason,valid", [
    ("2", "interpreted", "Panel A.", None, True),
    ("2", "reference_only", None, "Repeated logo.", True),
    ("3", "interpreted", "Panel A.", None, False),
    (None, "interpreted", "Panel A.", None, False),
    ("2", "interpreted", None, None, False),
    ("2", "reference_only", None, None, False),
])
def test_wire_equivalence_never_guesses_location_or_observation(page, status, description, reason, valid):
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_vision_material import checked_visual_page
    item = dict(visual_id="f1", status=status, description=description, reason=reason)
    response = _reply(content=json.dumps({"page": page, "items": [item]}))
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL),
                          transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response)))
    try:
        result = _describe(client)
        visuals = [VISUALS[0] | {"page": 2}]
        if valid:
            checked = checked_visual_page(result, 2, visuals)
            assert checked["items"][0] == item | {"reason": reason or "", "description": description or ""}
        else:
            with pytest.raises(KnowledgeError):
                checked_visual_page(result, 2, visuals)
    finally:
        client.close()


def test_deepseek_keeps_structured_output():
    def send(request):
        assert json.loads(request.content)["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json=_reply(usage=USAGE))

    config = VisionConfig(KEY, "https://api.deepseek.com", "deepseek-flash", provider_id="deepseek")
    client = VisionClient(config, transport=httpx.MockTransport(send))
    try:
        assert _describe(client) == DATA
    finally:
        client.close()


@pytest.mark.parametrize("cap,expected", [(6000, 6000), (4000, 4000), (900, 900)])
def test_recovery_keeps_strict_json_and_budget(cap, expected):
    replies = iter([_reply(content="{} " * 3), _reply(usage=USAGE)])

    def send(request):
        body = json.loads(request.content)
        assert "response_format" not in body
        assert body["max_tokens"] == expected
        return httpx.Response(200, json=next(replies))

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL, max_output_tokens=cap),
                          transport=httpx.MockTransport(send))
    try:
        args = (2, [dict(VISUALS[0], type="text_check")], "context", PNG)
        with pytest.raises(AnswerError, match="vision_invalid_response"):
            client.describe(*args, before_send=lambda: True, recovery=True)
        assert client.describe(*args, before_send=lambda: True, recovery=True) == DATA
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
        assert len(counts) == 6 and counts[:2] == counts[2:4] == counts[4:]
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


def test_json_escape_damage_is_not_interpreted_formula_evidence():
    broken = DATA | {"items": [DATA["items"][0] | {"description": "\beta = \frac{a}{b}"}]}
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=_reply(content=json.dumps(broken), usage=USAGE))))
    try:
        with pytest.raises(AnswerError) as error:
            _describe(client)
        assert error.value.response_issue == "content_json" and error.value.usage == USAGE
        assert client.last_call is None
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


def test_field_response_preserves_out_of_order_ids_and_distinct_unreadable_regions():
    from noodlekb.generation_vision_material import checked_visual_page
    regions = [{"visual_id": key, "page": 2} for key in ("plot", "logo", "small")]
    payload = {"page": 2, "items": [{"visual_id": "v2", "reference_only": "Repeated logo."},
                                     {"visual_id": "v3", "failed": "Unreadable scale."},
                                     {"visual_id": "v1", "description": "A increases."}]}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=_reply(content=json.dumps(payload))))
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=transport)
    try:
        result = client.describe(2, regions, "", PNG, before_send=lambda: True)
        items = checked_visual_page(result, 2, regions)["items"]
        assert {i["visual_id"]: i["status"] for i in items} == {
            "plot": "interpreted", "logo": "reference_only", "small": "failed"}
        assert items[1]["reason"] == "Unreadable scale." and items[1]["description"] == ""
    finally:
        client.close()


@pytest.mark.parametrize("fields", [{"description": "text", "failed": "no"},
                                    {"description": "text", "other": "unbound"},
                                    {"description": "text", "status": "guessed"},
                                    {"description": "  "}, {"failed": ""}, {"reference_only": ""}])
def test_ambiguous_or_empty_visual_fields_never_become_evidence(fields):
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_vision_material import checked_visual_page
    payload = {"page": 2, "items": [{"visual_id": "f1", **fields}]}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=_reply(content=json.dumps(payload))))
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=transport)
    try:
        with pytest.raises(KnowledgeError):
            checked_visual_page(_describe(client), 2, [dict(VISUALS[0], page=2)])
    finally:
        client.close()


def test_resume_honors_exact_previous_vision_profile_without_mutating_new_requests():
    from noodlekb.generation_visuals import vision_for_profile, visual_profile
    frozen = "e553f135f977ff4e0179b7777a24fab896ef9e5ef1c1b0f08a5f5fcb60530d0b"
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL))
    try:
        old = vision_for_profile(client, frozen)
        assert visual_profile(old) == frozen and old.config.legacy_items
        assert visual_profile(client) != frozen and not client.config.legacy_items
        client.config = replace(client.config, model="different")
        assert visual_profile(vision_for_profile(client, frozen)) != frozen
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
