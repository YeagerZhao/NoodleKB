"""Page recovery uses real send reservations and an offline multimodal transport."""
import json

import httpx
import pytest

from noodlekb.answers import AnswerError
from noodlekb.errors import KnowledgeError
from noodlekb.generation_diagnostics import RECOVERY_POLICY, provider_diagnostic, retryable
from noodlekb.generation_vision_client import VisionClient, VisionConfig
from noodlekb.generation_visuals import prepare_visual_material
from test_generation_vision_client import BASE_URL, KEY, MODEL, PNG, USAGE, VISUALS
from test_generation_visual_flow import pdf_service, submit, visual_generation


def _reply(content, finish="stop", **message):
    return httpx.Response(200, json={
        "choices": [{"finish_reason": finish, "message": {"content": content, **message}}],
        "usage": USAGE | {"private": KEY, "completion_tokens_details": {"trace": KEY}},
    })


@pytest.mark.parametrize("finish,extra,reason,can_retry", [
    ("length", {}, "length", True),
    ("stop", {}, "content_json", True),
    ("length", {"refusal": KEY}, "refusal", False),
    ("content_filter", {}, "refusal", False),
    ("stop", {"tool_calls": [KEY]}, "tool_calls", False),
    (KEY, {}, "stop_reason", False),
])
def test_failed_vision_preserves_only_safe_billable_metadata(finish, extra, reason, can_retry):
    transport = httpx.MockTransport(lambda _: _reply(KEY, finish, **extra))
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=transport)
    try:
        with pytest.raises(AnswerError) as caught:
            client.describe(2, VISUALS, KEY, PNG, before_send=lambda: True)
        diagnosis = provider_diagnostic(caught.value)
        assert diagnosis["finish_reason"] == ("other" if finish == KEY else finish)
        assert diagnosis["response_issue"] == reason and diagnosis["usage"] == USAGE
        assert retryable(diagnosis, visual=True) is can_retry
        assert not retryable(diagnosis)
        assert KEY not in repr(diagnosis) and client.last_call is None
    finally:
        client.close()


def test_invalid_output_after_transport_retry_does_not_underreport_usage(monkeypatch):
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda _: None)
    responses = iter([httpx.Response(503), _reply(" ", "length")])
    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(lambda _: next(responses)))
    try:
        with pytest.raises(AnswerError) as caught:
            client.describe(2, VISUALS, KEY, PNG, before_send=lambda: True)
        diagnosis = provider_diagnostic(caught.value)
        assert diagnosis["physical_sends"] == 2 and diagnosis["usage"] == "unknown"
    finally:
        client.close()


@pytest.mark.parametrize("unreadable", [False, True])
def test_plan_selects_only_ambiguous_images_and_resume_keeps_figure_addresses(visual_generation, unreadable):
    from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
    from noodlekb.generation_visuals import hydrate_visual_material

    service, source, _, vision, generator = visual_generation
    job_id = submit(generator, source)["job_id"]
    job = generator.jobs.change(job_id, state="RUNNING", progress={"attempt_id": "vision-test"})
    base = generator._material(job)
    for v in base["visuals"]:
        v["bbox_candidate"] = [100, 100, 850, 700]
    for unit in base["units"]:
        if unit["kind"] == "text":
            unit["text"] *= 5
    first, second = base["visuals"]
    second["caption"] = ""
    job["input"].update(delivery_policy=CLOSEOUT_DELIVERY_POLICY, preserve_planned_blocks=True,
                        plan_illustrations=True)
    provisional = prepare_visual_material(generator, job, "vision-test", base)
    assert not vision.calls
    assert not generator.jobs.get(job_id)["progress"].get("effective_material_hash")
    plan = {"sections": [{"goal": {"required_figure_ids": [first["visual_id"], second["visual_id"]]}}]}
    job["progress"] = generator.jobs.change(job_id, progress={"plan": plan})["progress"]
    vision.fail_page = 2 if unreadable else None
    final = prepare_visual_material(generator, job, "vision-test", base)
    assert [u["unit_id"] for u in final["units"]] == [u["unit_id"] for u in provisional["units"]]
    assert final["visuals"] == base["visuals"]
    job["progress"] = generator.jobs.get(job_id)["progress"]
    assert prepare_visual_material(generator, job, "vision-test", base) == final
    assert vision.calls == [2]
    assert bool(job["progress"].get("visual_degraded")) is unreadable
    job["progress"]["visual_pages"].clear()
    with pytest.raises(KnowledgeError, match="核对记录"):
        hydrate_visual_material(service, base, job["input"], job["progress"])


def test_image_only_and_verification_pages_cannot_be_deferred_by_a_caption():
    from noodlekb.generation_vision_material import illustration_pages
    m = {"visuals": [{"page": page, "type": "image", "bbox_candidate": [10, 10, 500, 500],
                      "caption": "Original caption"} for page in range(1, 6)],
         "units": [{"page": p, "kind": "text", "text": "Independent text. " * 6} for p in (2, 3, 4, 5)],
         "verification_pages": [3]}
    m["visuals"].extend([{"page": 4, "type": "formula_check"}, {"page": 5, "type": "text_check"}])
    assert set(illustration_pages(m)) == {"2"}
    m["units"][0]["text"] = "Final panel"
    assert not illustration_pages(m)


@pytest.mark.parametrize("mode", ["recover", "repeated", "refused"])
def test_only_malformed_page_gets_one_compact_retry(visual_generation, mode):
    _, source, _, _, generator = visual_generation
    requests = {1: [], 2: []}

    def send(request):
        messages = json.loads(request.content)["messages"]
        data = json.loads(messages[1]["content"][0]["text"])
        page = data["page"]
        requests[page].append(messages)
        if page == 2:
            if mode == "refused":
                return _reply("", refusal=KEY)
            if mode == "repeated" or len(requests[page]) == 1:
                return _reply('{"page":2', "length")
        return _reply(json.dumps({"page": page, "items": [{
            "visual_id": data["visuals"][0]["visual_id"], "status": "interpreted",
            "description": f"Visible evidence on page {page}.", "reason": "",
        }]}))

    client = VisionClient(VisionConfig(KEY, BASE_URL, MODEL), transport=httpx.MockTransport(send))
    generator.vision_client = client
    try:
        job_id = submit(generator, source)["job_id"]
        job = generator.jobs.change(job_id, state="RUNNING", progress={"attempt_id": "vision-test"})
        base = generator._material(job)
        # The fixture has a legacy writing adapter. Exercise just the bounded visual stage.
        job["input"]["recovery_policy"] = RECOVERY_POLICY
        if mode == "recover":
            material = prepare_visual_material(generator, job, "vision-test", base)
        else:
            with pytest.raises(KnowledgeError) as caught:
                prepare_visual_material(generator, job, "vision-test", base)
            assert caught.value.code == "GENERATION_VISION_INVALID_RESPONSE"
    finally:
        client.close()
    progress = generator.get_job(job_id)["progress"]
    assert len(requests[1]) == 1
    assert len(requests[2]) == (1 if mode == "refused" else 2)
    assert sum(v["reserved"] for v in progress["physical_send_budget"].values()) == 1 + len(requests[2])
    calls = progress["visual_calls"]["2"]
    assert all(c["output_limit"] == client.config.max_output_tokens for c in calls)
    assert len(calls) == len(requests[2]) and all(r["usage"] == USAGE for r in calls)
    assert calls[0]["outcome"] == "failed" and KEY not in repr(calls)
    if mode != "refused":
        first, second = requests[2]
        assert second[1] == first[1]  # Same page, identifiers, local text and PNG.
        assert second[0]["content"].startswith(first[0]["content"]) and second[0] != first[0]
        assert calls[0]["finish_reason"] == "length" and calls[1]["recovery"] is True
    if mode == "recover":
        assert progress["effective_material_hash"] == material["material_hash"] and not progress["visual_failures"]
        assert set(progress["visual_pages"]) == {"1", "2"}
        assert calls[1]["outcome"] == "received" and calls[1]["finish_reason"] == "stop"
    else:
        assert set(progress["visual_pages"]) == {"1"} and set(progress["visual_failures"]) == {"2"}
