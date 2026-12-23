"""Exercise complete bounded draft dispatch without a service, database or model."""
import json
from types import SimpleNamespace

import httpx
import pytest

from noodlekb.answers import AnswerClient, AnswerConfig
from noodlekb.generation_atomic_parallel import POLICY, UNIFIED_WRITING, run_atomic_writing
from noodlekb.generation_diagnostics import RECOVERY_POLICY
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION


def block(key, text, *ids):
    return {"block_key": key, "markdown": text, "evidence_ids": list(ids)}


GOOD = block("definition", "Keep this definition unchanged.", "a")
BAD = block("case", "Discard this claim and all its citations.", "b", "external")
FIXED = block("case", "A correctly sourced example.", "b")


def dispatch(first, second=None, *, enabled=True):
    replies = iter([first, second])
    progress, calls, sends = {}, [], []

    def handle(request):
        wire = json.loads(json.loads(request.content)["messages"][-1]["content"])
        calls.append(wire["inputs"])
        data = next(replies)
        assert data is not None, "Unexpected new writing call"
        if data == "refusal":
            message = {"refusal": "declined"}
        elif data == "auth":
            return httpx.Response(401)
        elif data == "json":
            message = {"content": "{bad"}
        else:
            if isinstance(data, list):
                data = {"atom_key": "work", "title": "Example", "blocks": data}
            message = {"content": json.dumps(data)}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": message}]})

    task = {"atom_key": "work", "title": "Example", "primary_unit_ids": ["a", "b"],
            "shared_unit_ids": [], "block_keys": ["definition", "case"]}
    plan = {"version": SECTION_PLAN_VERSION, "sections": [{"section_key": "unit", "title": "Example",
            "question": "What is it?", "requires_sections": [], "tasks": [task]}]}
    source = {"file_id": "file", "revision_id": "rev", "view_id": "view", "material_hash": "hash",
              "title": "Book", "page_count": 2, "preserve_planned_blocks": enabled,
              "atomic_reader_outline": [], "atomic_reader_sections": {"work": {
                  k: {"title": k, "focus": k} for k in task["block_keys"]}},
              "units": [{"unit_id": k, "kind": "text", "text": f"Original text {k}.", "page": p}
                        for p, k in enumerate(["a", "b"], 1)]}
    inputs = {"writing_policy": POLICY, "writing_dispatch": UNIFIED_WRITING,
              "quality_version": BEST_EFFORT_QUALITY_VERSION, "recovery_policy": RECOVERY_POLICY,
              "model_profile_hash": "fixture"}
    jobs = SimpleNamespace(atom=lambda *args: None, change=lambda job, **kw: progress.update(kw["progress"]),
                           save_atom=lambda job, key, fp, body, usage, **kw: body,
                           reserve_generation_send=lambda *a, recovery: sends.append(recovery))
    config = AnswerConfig("fixture", "https://example.invalid", model="test",
                          input_token_limit=64000, max_output_tokens=4096)
    client = AnswerClient(config, transport=httpx.MockTransport(handle))
    try:
        model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, counter=len)
        gen = SimpleNamespace(model=model, jobs=jobs, _permit=lambda *a: True, _after_atom=lambda *a: None)
        bodies = run_atomic_writing(gen, {"job_id": "j", "input": inputs, "progress": {}}, "run", source, plan)
    finally:
        client.close()
    assert sends == [False] + [True] * (len(calls) - 1)
    return bodies, calls, progress["atomic_write_receipts"]["work"]


@pytest.mark.parametrize("broken", [BAD, block("case", "", "b"), block("case", "## Heading", "b"),
                                     block("case", "   ", "b"), {"block_key": "case"},
                                     block("other", "Unknown", "b"), block("case", "noodlekb:fake", "b")])
def test_one_bad_block_does_not_replace_its_sibling(broken):
    replacement = FIXED | {"evidence_ids": ["S2"]} if broken == BAD else FIXED
    bodies, calls, receipts = dispatch([GOOD, broken], [replacement])
    assert calls[1]["task"]["block_keys"] == ["case"]
    assert list(calls[1]["reader_sections"]) == ["case"]
    assert calls[1]["already_covered"] == [{"title": "definition", "focus": "definition"}]
    assert GOOD["markdown"] not in str(calls[1]) and BAD["markdown"] not in str(calls[1])
    assert bodies[0]["blocks"] == [GOOD, FIXED]
    assert receipts[-1]["retained_block_keys"] == ["definition"]
    assert "Discard this claim" not in str(receipts)


def test_retry_cannot_overwrite_a_retained_block_or_borrow_an_id():
    bodies, calls, receipts = dispatch([GOOD, BAD], [block("definition", "Overwrite", "S2"),
                                                     block("case", "Fake", "S1", "S999")])
    assert bodies[0]["blocks"][0] == GOOD
    assert len(calls) == 2 and receipts[-1]["fallback_block_keys"] == ["case"]
    replacement = bodies[0]["blocks"][1]
    assert bodies[0]["gaps"] == ["fallback_block:case"]
    assert "Fake" not in str(bodies) and "S999" not in str(bodies)
    assert set(replacement["evidence_ids"]) <= {"a", "b"}
    assert any(f"Original text {k}." in replacement["markdown"] for k in replacement["evidence_ids"])


@pytest.mark.parametrize("bad,issue", [
    ({"atom_key": "PRIVATE"}, "atom_key (task mismatch)"),
    ({"title": "PRIVATE"}, "title (task mismatch)"),
    ({"title": "PRIVATE\nExample"}, "title (task mismatch)"),
    ({"PRIVATE": "not allowed", "blocks": []}, "blocks (too_short)"),
    ({"blocks": [GOOD | {"block_key": "PRIVATE"}, FIXED | {"block_key": "other"}]},
     "blocks.block_key (missing, duplicate or out of order)"),
    ({"blocks": [GOOD | {"PRIVATE": "secret"}, FIXED | {"markdown": None}]},
     "blocks.0.? (extra_forbidden)"),
])
def test_invalid_whole_draft_gets_specific_feedback_without_echoing_bad_input(bad, issue):
    broken = {"atom_key": "work", "title": "Example", "blocks": [GOOD, FIXED]} | bad
    bodies, calls, receipts = dispatch(broken, [GOOD, FIXED])
    assert len(calls) == 2 and calls[0]["units"] == calls[1]["units"]
    assert receipts[0]["validation_issue"] == issue and issue in calls[1]["instructions"]
    assert "PRIVATE" not in str((calls[1], receipts))
    assert bodies[0]["blocks"] == [GOOD, FIXED]


def test_schema_error_feedback_targets_only_missing_sibling():
    bodies, calls, receipts = dispatch([GOOD, FIXED | {"evidence_ids": None}], [FIXED])
    assert "blocks.1.evidence_ids (list_type)" in calls[1]["instructions"]
    assert calls[1]["task"]["block_keys"] == ["case"]
    assert receipts[-1]["retained_block_keys"] == ["definition"]
    assert bodies[0]["blocks"] == [GOOD, FIXED]


def test_duplicate_block_keys_are_not_accepted_even_if_one_copy_is_valid():
    bodies, calls, _ = dispatch([GOOD, FIXED, block("case", "Duplicate", "b")], [FIXED])
    assert calls[1]["task"]["block_keys"] == ["case"]
    assert bodies[0]["blocks"] == [GOOD, FIXED]


def test_second_attempt_keeps_valid_local_labels_even_if_a_sibling_uses_unknown_labels():
    bodies, calls, receipts = dispatch([block("definition", "Wrong", "outside"), BAD],
                                     [GOOD | {"evidence_ids": ["S1"]}, block("case", "Wrong", "b")])
    assert len(calls) == 2 and bodies[0]["blocks"][0] == GOOD
    assert receipts[-1]["fallback_block_keys"] == ["case"]
    assert "Wrong" not in str(bodies)


def test_two_invalid_json_responses_get_only_frozen_source_excerpts():
    bodies, calls, receipts = dispatch("json", "json")
    assert len(calls) == 2
    assert receipts[-1]["fallback_block_keys"] == ["definition", "case"]
    assert bodies[0]["gaps"] == ["fallback_block:definition", "fallback_block:case"]
    assert "{bad" not in str(bodies)


def test_wrong_chapter_cannot_donate_a_block_and_old_contract_is_unchanged():
    wrong = {"atom_key": "other", "title": "Example", "blocks": [GOOD, BAD]}
    for first, enabled in [(wrong, True), ([GOOD, {"block_key": "case"}], False)]:
        bodies, calls, _ = dispatch(first, [GOOD, FIXED], enabled=enabled)
        assert calls[1]["task"]["block_keys"] == ["definition", "case"]
        assert bodies[0]["blocks"] == [GOOD, FIXED]


def test_out_of_order_valid_blocks_need_no_send():
    bodies, calls, _ = dispatch([FIXED, GOOD])
    assert len(calls) == 1 and bodies[0]["blocks"] == [GOOD, FIXED]


@pytest.mark.parametrize("failure", ["refusal", "auth"])
def test_retry_denial_never_becomes_a_successful_excerpt(failure):
    bodies, calls, receipts = dispatch([GOOD, BAD], failure)
    assert len(calls) == 2 and not bodies
    assert "fallback_block_keys" not in receipts[-1]
