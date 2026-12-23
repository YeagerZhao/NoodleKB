"""Exercise the section reviewer through the real JSON transport, without a provider."""
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from threading import Barrier
from types import SimpleNamespace

import httpx
import pytest

from noodlekb.answers import AnswerClient, AnswerConfig
from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY, outcome_projection
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, finalize_quality, validate_best_effort_receipts
from noodlekb.generation_workflow_v4 import COMPARISON_POLICY
from test_generation_workflow_v4 import case, draft


@contextmanager
def reviewer(handler):
    transport = httpx.MockTransport(handler)
    transport.parallel_safe = True
    config = AnswerConfig("fixture", "https://example.invalid", provider_id="deepseek", model="deepseek-flash",
                          input_token_limit=64000, max_output_tokens=4096, review_max_output_tokens=18000)
    with closing(AnswerClient(config, transport=transport)) as client:
        yield GenerationModel(client, counter=len, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)


def sections():
    plan, material = case()
    material.update(preserve_planned_blocks=True, review_concurrency=2, comparison_policy=COMPARISON_POLICY)
    bodies = [draft(task) for task in compiled_atoms(plan)]
    for body in bodies:
        body["blocks"][0]["markdown"] = "Private draft for " + body["atom_key"]
    return plan, material, bodies


def response(payload, *, usage=True):
    data = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}]}
    if usage:
        data["usage"] = {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}
    return httpx.Response(200, json=data)


def audit_key(wire):
    props = wire["output_schema"]["$defs"]["ReviewIssue"]["properties"]
    key, = props["atom_key"]["enum"]
    return key


def test_line_repair_cannot_move_figures_or_partly_apply_a_rejected_derivation():
    from noodlekb.generation_workflow_v4 import expand_line_patches, correction_lines

    block = {"markdown": "Setup\r\n\r\n<!-- noodlekb-figure:single:fig -->\r\nResult\r\n",
             "evidence_ids": ["unit"]}
    target = {"atom_key": "a", "block_key": "b", "original": block, "base_sha256": canonical_hash(block)}
    assert correction_lines(block) == {"1": "Setup", "4": "Result"}

    def expand(edits):
        item = {"atom_key": "a", "block_key": "b", "lines": edits}
        return expand_line_patches([target], {"patches": [item]})["patches"][0]

    result = expand({"4": "Recomputed result"})
    assert result["markdown"] == block["markdown"].replace("Result", "Recomputed result")
    assert result["evidence_ids"] == ["unit"] and result["base_sha256"] == canonical_hash(block)
    for invalid in ({"3": "New caption"}, {"6": "Outside"}, {"4": ""}, {"4": "Two\nlines"},
                    {"4": "<!-- noodlekb-figure:single:other -->"}):
        assert "markdown" not in expand({"1": "Changed", **invalid})


def test_repair_keeps_equation_in_one_math_mode_and_does_not_touch_unedited_lines():
    from noodlekb.generation_workflow_v4 import expand_line_patches
    block = {"markdown": "Price \\$2\n$$x$$", "evidence_ids": ["eq"]}
    target = {"atom_key": "a", "block_key": "b", "original": block, "base_sha256": canonical_hash(block)}
    item = {"atom_key": "a", "block_key": "b", "lines": {"2": r"$$x = $u+v$ \quad $x\ge 0$ $$"}}
    final, = expand_line_patches([target], {"patches": [item]})["patches"]
    assert final["markdown"] == "Price \\$2\n" + r"$$x = u+v \quad x\ge 0 $$"


def test_draft_budget_uses_the_complete_wire_schema_and_preserves_long_inputs():
    plan, material, bodies = sections()
    task = compiled_atoms(plan)[0]
    material["draft_issue"] = "invalid_block"
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return response(bodies[0])

    base = AnswerConfig("fixture", "https://example.invalid", model="fixture", input_token_limit=64000,
                        max_output_tokens=8000, draft_max_output_tokens=16000)
    assert base.profile_hash != replace(base, draft_max_output_tokens=None).profile_hash
    counter = lambda s: len(s) + 5000
    for remaining, expected in [(None, 16000), (10000, 10000), (7999, None)]:
        config = base if remaining is None else replace(base, input_token_limit=measured + remaining)
        with closing(AnswerClient(config, transport=httpx.MockTransport(handle))) as client:
            model = GenerationModel(client, counter=counter, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
            cost = model.assess_draft_budget(task, material)
            if expected is None:
                assert not cost["fits_input"]
                with pytest.raises(KnowledgeError) as exc:
                    model.draft(task, material, lambda: True)
                assert exc.value.code == "GENERATION_INPUT_TOO_LONG" and len(sent) == 2
                continue
            model.draft(task, material, lambda: True)
            measured = sum(counter(m["content"]) for m in sent[-1]["messages"]) + 128
            assert sent[-1]["messages"] == sent[0]["messages"]
            assert cost["fits_input"] and cost["input_reference_tokens"] == measured
            assert sent[-1]["max_tokens"] == cost["output_limit"] == model.last_call["output_limit"] == expected


def test_section_audits_overlap_and_only_the_derivation_enables_reasoning():
    plan, material, bodies = sections()
    bodies[1]["blocks"][0]["markdown"] += "\n$$x = 1 + 2 = 3$$"
    both_started = Barrier(2, timeout=5)
    seen = []

    def handle(request):
        body = json.loads(request.content)
        wire = json.loads(body["messages"][-1]["content"])
        if wire["operation"] == "draft":
            assert body["thinking"] == {"type": "disabled"} and "reasoning_effort" not in body
            assert body["max_tokens"] == 4096
            return response(bodies[0])
        key = audit_key(wire)
        if key == bodies[1]["atom_key"]:
            assert body["thinking"] == {"type": "enabled"} and body["reasoning_effort"] == "low"
            assert body["max_tokens"] == 18000 and "temperature" not in body
        else:
            assert body["thinking"] == {"type": "disabled"} and body["max_tokens"] == 4096
        seen.append(key)
        inputs = wire["inputs"]
        assert all((b["blocks"][0]["markdown"] in inputs["markdown"]) == (key == b["atom_key"]) for b in bodies)
        assert [t["atom_key"] for s in inputs["plan"]["sections"] for t in s["tasks"]] == [key]
        excerpts = inputs["source_excerpts"]
        assert {row["page"] for row in excerpts} == ({1} if key == bodies[0]["atom_key"] else {2, 3})
        both_started.wait()
        return response({"passed": True, "checked_atom_keys": [key], "issues": []})

    with reviewer(handle) as model:
        model.draft(compiled_atoms(plan)[0], material, lambda: True)
        report = model.review_candidate(material, plan, bodies, "", lambda: True)
        assert sorted(seen) == report["checked_atom_keys"] == [b["atom_key"] for b in bodies]
        assert report["passed"]
        assert [s["reasoning"] for s in model.last_call["sections"]] == [False, True]
        assert model.last_call["usage"] == {"prompt_tokens": 24, "completion_tokens": 12, "total_tokens": 36}


@pytest.mark.parametrize("markdown,mode", [
    ("The input is $x=1$. The index is $y=2$.", "disabled"),
    ("| Variant | Before | After |\n|---|---|---|\n| A | 8.2 | 9.1 |", "enabled"),
    (r"Given $a \le b \le c$, check the claimed bound.", "enabled"),
    ("Open = [A, B] and closed = [C].", "enabled"),
    ("Illustrations:\n<!-- noodlekb-figure:single:x -->\n<!-- noodlekb-figure:page:y -->", "disabled"),
    ("A -> B -> C\n<!-- noodlekb-figure:single:x -->", "enabled"),
])
def test_section_risk_preserves_verification_of_tables_bounds_and_state_changes(markdown, mode):
    plan, material, bodies = sections()
    bodies[0]["blocks"][0]["markdown"] = markdown
    modes = []

    def handle(request):
        body = json.loads(request.content)
        modes.append(body["thinking"]["type"])
        return response({"passed": True, "checked_atom_keys": [bodies[0]["atom_key"]], "issues": []})

    with reviewer(handle) as model:
        assert model.review_candidate(material, plan, bodies[:1], "", lambda: True)["passed"]
        assert modes == [mode]


@pytest.mark.parametrize("goal", ["说明数据来源\n计算投影方差", "比较指标排名", "Compute distances"])
def test_numerical_goals_keep_reasoning_without_figure_markers(goal):
    from noodlekb.generation_workflow_v4 import needs_reasoning
    assert needs_reasoning("Compare these results.", goal)


def test_review_contract_failure_keeps_safe_path_and_recovers_once():
    plan, material, bodies = sections()
    key = bodies[0]["atom_key"]
    block = bodies[0]["blocks"][0]["block_key"]
    calls = []

    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            return response({"passed": False, "checked_atom_keys": [key], "issues": [
                dict(atom_key=key, location=block, severity="private-value", evidence="conflict",
                     suggestion="Verify", rule_id="factual_error")]})
        return response({block: "A premise differs."})

    with reviewer(handle) as model:
        report = model.review_candidate(material, plan, bodies[:1], "", lambda: True)
        assert not report["passed"] and report["issues"][0]["location"] == block
        assert len(calls) == 2
        first = model.last_call["sections"][0]["first_attempt"]
        assert first["validation_issue"] == "issues.0.severity (literal_error)"
        assert "private-value" not in str(model.last_call)


@pytest.mark.parametrize("recover,usage_known", [(True, False), (True, True), (False, False)])
def test_only_the_truncated_section_retries_once_without_reasoning(recover, usage_known):
    plan, material, bodies = sections()
    plan["sections"][1]["goal"]["must_cover"] = ["Prove the result."]
    first, second = [b["atom_key"] for b in bodies]
    seen = {first: [], second: []}

    def handle(request):
        body = json.loads(request.content)
        wire = json.loads(body["messages"][-1]["content"])
        mode = body["thinking"]["type"]
        key = audit_key(wire) if "$defs" in wire["output_schema"] else second
        seen[key].append((mode, wire["inputs"]))
        if key == second and (mode == "enabled" or not recover):
            data = {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}
            if usage_known:
                data["usage"] = {"prompt_tokens": 20, "completion_tokens": 16000, "total_tokens": 16020,
                                 "private": "never record", "completion_tokens_details": {"reasoning_tokens": 16000}}
            return httpx.Response(200, json=data)
        return response({} if "$defs" not in wire["output_schema"] else
                        {"passed": True, "checked_atom_keys": [key], "issues": []})

    with reviewer(handle) as model:
        report = model.review_candidate(material, plan, bodies, "", lambda: True)
        assert report["passed"] is recover
        assert report["checked_atom_keys"] == ([first, second] if recover else [first])
        assert len(seen[first]) == 1
        assert [mode for mode, _ in seen[second]] == ["enabled", "disabled"]
        for field in ("markdown", "source_excerpts"):
            assert seen[second][0][1][field] == seen[second][1][1][field]
        receipt = model.last_call["sections"][1]
        assert receipt["first_attempt"]["reasoning"] and not receipt["reasoning"]
        assert receipt["first_attempt"]["provider_failure"]["response_issue"] == "length"
        if usage_known:
            assert receipt["first_attempt"]["usage"]["completion_tokens_details"]["reasoning_tokens"] == 16000
            assert model.last_call["usage"]["total_tokens"] == 16020 + 18 + 18
            assert "never record" not in str(model.last_call)
        else:
            assert model.last_call["usage"] == "unknown"
        if recover:
            assert receipt["usage"]["total_tokens"] == 18 and "error_code" not in receipt
        else:
            assert receipt["error_code"] == "GENERATION_ANSWER_INVALID_RESPONSE"


def test_truncated_review_rechecks_permission_before_fallback():
    plan, material, bodies = sections()
    sent = []

    def handle(request):
        sent.append(request)
        return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": "{"}}]})

    with reviewer(handle) as model:
        with pytest.raises(KnowledgeError) as caught:
            model.review_candidate(material, plan, bodies[:1], "", lambda: not sent)
        assert caught.value.code == "GENERATION_SEND_DENIED"
        assert len(sent) == 1


def test_invalid_verdict_recovers_conflict_in_the_original_section_only():
    plan, material, bodies = sections()
    first, second = bodies
    where = first["blocks"][0]["block_key"]
    calls = []

    def handle(request):
        wire = json.loads(json.loads(request.content)["messages"][-1]["content"])
        calls.append(wire)
        if "$defs" not in wire["output_schema"]:
            assert set(wire["output_schema"]["properties"]) == {b["block_key"] for b in first["blocks"]}
            assert second["blocks"][0]["markdown"] not in wire["inputs"]["markdown"]
            return response({where: "Numerator and denominator imply a different rate."})
        if audit_key(wire) == first["atom_key"]:
            return response({"issues": []})
        return response({"passed": True, "checked_atom_keys": [second["atom_key"]], "issues": []})

    with reviewer(handle) as model:
        report = model.review_candidate(material, plan, bodies, "", lambda: True)
        assert len(calls) == 3 and report["passed"] is False
        assert report["checked_atom_keys"] == [b["atom_key"] for b in bodies]
        issue, = report["issues"]
        assert issue["atom_key"] == first["atom_key"] and issue["location"] == where
        assert model.last_call["usage"]["total_tokens"] == 54


def test_descriptive_repair_keeps_the_conflict_but_skips_reasoning_and_unrelated_evidence():
    original = {"markdown": "The signal is red.", "evidence_ids": ["signal"]}
    target = {"atom_key": "a", "block_key": "b", "base_sha256": canonical_hash(original),
              "original": original, "units": [{"unit_id": "signal", "text": "The signal is green."},
                                             {"unit_id": "other", "text": "Unrelated."}],
              "issues": [{"rule_id": "factual_error", "evidence": "Red conflicts with green."}]}

    def handle(request):
        body = json.loads(request.content)
        assert body["thinking"]["type"] == "disabled" and body["max_tokens"] == 4096
        row, = json.loads(body["messages"][-1]["content"])["inputs"]["targets"]
        assert row["issues"] == target["issues"] and row["units"] == target["units"][:1]
        return response({"patches": [{"atom_key": "a", "block_key": "b", "lines": {"1": "The signal is green."}}]})

    with reviewer(handle) as model:
        row, = model.repair_blocks({"targets": [target]}, lambda: True)["patches"]
        assert row["markdown"] == "The signal is green."


def test_repair_receives_conflict_and_source_but_does_not_trust_a_guessed_solution():
    original = {"markdown": "The fraction is 2/5.\nThe result is 20%.", "evidence_ids": ["data"]}
    target = {"atom_key": "a", "block_key": "b", "base_sha256": canonical_hash(original),
              "original": original, "units": [{"unit_id": "data", "text": "2 of 5."}],
              "issues": [{"rule_id": "factual_error", "evidence": "20% conflicts with numerator 2 and total 5.",
                          "suggestion": "Copy 50% instead."}]}

    def handle(request):
        body = json.loads(request.content)
        assert body["max_tokens"] == 18000 and body["thinking"]["type"] == "enabled"
        row, = json.loads(body["messages"][-1]["content"])["inputs"]["targets"]
        assert "50%" not in str(row) and row["issues"][0]["evidence"] == target["issues"][0]["evidence"]
        assert row["lines"]["2"] == "The result is 20%." and row["units"] == target["units"]
        return response({"patches": [{"atom_key": "a", "block_key": "b", "lines": {"2": "The result is 40%."}}]})

    with reviewer(handle) as model:
        row, = model.repair_blocks({"targets": [target]}, lambda: True)["patches"]
        assert row["markdown"] == "The fraction is 2/5.\nThe result is 40%."
        assert row["base_sha256"] == canonical_hash(original)


@pytest.mark.parametrize("fault", ["foreign_target", "foreign_evidence", "invalid_json"])
def test_bad_review_cannot_target_a_sibling_or_erase_its_finding(fault):
    plan, material, bodies = sections()
    first, second = [b["atom_key"] for b in bodies]
    issue = {"atom_key": first, "location": bodies[0]["blocks"][0]["block_key"], "rule_id": "factual_error",
             "severity": "blocker", "evidence_ids": [], "evidence": "Two values conflict.", "suggestion": "Verify."}

    def handle(request):
        wire = json.loads(json.loads(request.content)["messages"][-1]["content"])
        if "$defs" not in wire["output_schema"]:
            assert fault == "invalid_json"
            return httpx.Response(200, json={"choices": [{"message": {"content": "{"}}]})
        key = audit_key(wire)
        if key == first:
            return response({"passed": False, "checked_atom_keys": [first], "issues": [issue]})
        if fault == "invalid_json":
            return httpx.Response(200, json={"choices": [{"message": {"content": "{"}}]})
        bad = issue | {"evidence": "Other chapter's claim"}
        if fault == "foreign_evidence":
            bad.update(atom_key=second, location=bodies[1]["blocks"][0]["block_key"], evidence_ids=["a"])
        return response({"passed": False, "checked_atom_keys": [second], "issues": [bad]}, usage=False)

    with reviewer(handle) as model:
        report = model.review_candidate(material, plan, bodies, "", lambda: True)
        assert report == {"passed": False, "checked_atom_keys": [first], "issues": [issue]}
        assert model.last_call["usage"] == "unknown"
        ok, failed = model.last_call["sections"]
        assert ok["usage"]["total_tokens"] == 18 and failed["atom_key"] == second
        assert failed["error_code"] == ("GENERATION_ANSWER_INVALID_RESPONSE" if fault == "invalid_json"
                                        else "GENERATION_INVALID_REVIEW")


def test_partial_review_survives_resume_but_cannot_be_rebound_to_another_draft():
    plan, material, bodies = sections()
    atoms = [b | {"result_id": b["atom_key"], "result_sha256": canonical_hash(b)} for b in bodies]
    calls = []

    def handle(request):
        key = audit_key(json.loads(json.loads(request.content)["messages"][-1]["content"]))
        calls.append(key)
        checked = [key] if key == bodies[0]["atom_key"] else []
        return response({"passed": True, "checked_atom_keys": checked, "issues": []})

    with reviewer(handle) as model:
        job = {"job_id": "job", "input": {"model_profile_hash": model.profile_hash, "atomic_concurrency": 2,
               "delivery_policy": CLOSEOUT_DELIVERY_POLICY, "quality_version": BEST_EFFORT_QUALITY_VERSION},
               "progress": {}}
        jobs = SimpleNamespace(get=lambda key: deepcopy(job),
                               change=lambda key, progress: job["progress"].update(deepcopy(progress)))
        generator = SimpleNamespace(jobs=jobs, model=model,
            _call=lambda key, attempt, stage, func, *args: func(*args, before_send=lambda: True))
        for attempt in ("initial", "resume"):
            final, review, _ = finalize_quality(generator, job, attempt, material, plan, atoms)
            assert final == atoms and review["status"] == "received"
            assert review["report"] == {"passed": False, "checked_atom_keys": [bodies[0]["atom_key"]], "issues": []}
            validate_best_effort_receipts(material, model.profile_hash, plan, atoms, final, job["progress"])
        assert sorted(calls) == [b["atom_key"] for b in bodies]
        assert outcome_projection(job)["reasons"][0]["kind"] == "review_incomplete"
        job["progress"]["advisory_review"]["sections"].reverse()
        with pytest.raises(KnowledgeError):
            validate_best_effort_receipts(material, model.profile_hash, plan, atoms, final, job["progress"])
