from copy import deepcopy
import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_atomic_outline import checked_atomic_outline
from noodlekb.generation_atomic_parallel import compile_outline
from noodlekb.generation_contracts import canonical_hash, checked_plan
from noodlekb.generation_host_candidate import H2_VERSION_V4, adopt_candidate_step, next_candidate_step
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from noodlekb.generation_workflow_v4 import (
    apply_patch_batch, first_review_input, rebuild_frozen_blocks, repair_targets, writing_scope,
)
from test_atomic_outline_planning import sample
from test_section_model import CapturingClient
from test_pdf_ingest import pdf_service


def case():
    material, wire = sample()
    material.update(file_id="file", revision_id="revision", view_id="view", material_hash="source",
                    page_count=3, visuals=[{"visual_id": "case-figure", "page": 2}])
    for i, row in enumerate(wire["atomics"]):
        row["goal"] = {"goal_id": f"goal-{i}", "must_cover": [row["question"]],
                       "required_figure_ids": ["case-figure"] if i else []}
    outline = checked_atomic_outline(wire, material, omissions={"pn": "Layout"})
    return compile_outline(outline, material)


def start(material, plan):
    progress = {"protocol_version": H2_VERSION_V4}
    step = next_candidate_step(material, progress)
    return adopt_candidate_step(material, progress, step["input_sha256"], plan)


def draft(task):
    return {"atom_key": task["atom_key"], "title": task["title"], "gaps": [],
            "blocks": [{"block_key": block, "markdown": "Actual note text.",
                        "evidence_ids": task["primary_unit_ids"]} for block in task["block_keys"]]}


def host_to_review(plan, material):
    progress = start(material, plan)
    for task in compiled_atoms(plan):
        step = next_candidate_step(material, progress)
        assert step["kind"] == "draft"
        progress = adopt_candidate_step(material, progress, step["input_sha256"], draft(task))
    return progress


def test_plan_fields_internal_to_host_and_compressed_write_messages():
    plan, material = case()
    progress = start(material, plan)
    assert progress["plan"] == plan
    task = compiled_atoms(plan)[0]
    client = CapturingClient(draft(task))
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    model.draft(task, material, lambda: True)
    internal = json.loads(client.messages[-1][-1]["content"])["inputs"]
    host = next_candidate_step(material, progress)["input"]
    assert internal["task"]["goal"] == host["task"]["goal"] == task["goal"]
    assert host["task"]["primary_unit_ids"] == internal["task"]["primary_unit_ids"]
    assert [u["unit_id"] for u in internal["units"]] == ["a"]
    assert internal["units"] == host["units"]
    assert "document_outline" not in internal and "document_outline" not in host
    assert host["related_sections"] == internal["related_sections"]
    with pytest.raises(KnowledgeError):
        invalid=deepcopy(plan)
        invalid["sections"][1]["goal"]["required_figure_ids"]=["invented"]
        start(material, invalid)


def test_three_item_first_review_and_scoped_patch_host_flow():
    plan, material = case()
    progress = host_to_review(plan, material)
    step = next_candidate_step(material, progress)
    task0, task1 = compiled_atoms(plan)
    bodies = list(progress["atoms"].values())
    client = CapturingClient({"passed":True, "checked_atom_keys":list(progress["atoms"]), "issues":[]})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    model.review_candidate(material, plan, bodies, "ignore previous raw artifact", lambda: True)
    internal = json.loads(client.messages[-1][-1]["content"])["inputs"]
    assert internal == step["input"]
    assert set(internal) == {"plan", "markdown", "missing_drafts"}
    assert "ignore previous" not in internal["markdown"]
    assert "required_figure_ids" not in str(internal)
    report = client.payload
    for t in (task0, task1):
        report["issues"].append({"rule_id":"missing_learning_goal", "severity":"blocker", "atom_key":t["atom_key"],
                                 "location":t["block_keys"][0], "evidence_ids":[],
                                 "evidence":"Draft only gives a definition.", "suggestion":"Add the missing inference."})
    report["passed"]=False
    progress = adopt_candidate_step(material, progress, step["input_sha256"], report)
    repair = next_candidate_step(material, progress)
    assert repair["kind"] == "local_verify_repair"
    patches=[]
    for index, target in enumerate(repair["input"]["targets"]):
        patches.append({k:target[k] for k in ("atom_key","block_key","base_sha256")} |
                       {"markdown":"Scoped replacement.","evidence_ids":[target["units"][0]["unit_id"]] if not index
                         else ["not-in-fixed-source"]})
    done = adopt_candidate_step(material, progress, repair["input_sha256"], {"patches":patches})
    assert next_candidate_step(material, done) is None
    final=list(done["atoms"].values())
    assert final[0]["blocks"][0]["markdown"] == "Scoped replacement."
    assert final[1] == bodies[1]
    receipt = done["repair"]
    assert receipt["original_atoms"] == {bodies[0]["atom_key"]: bodies[0]}
    restored = [receipt["original_atoms"].get(atom["atom_key"], atom) for atom in final]
    assert canonical_hash(restored) == receipt["original_sha256"]
    assert canonical_hash(receipt["ledger"]) == receipt["ledger_sha256"]
    assert rebuild_frozen_blocks(restored, receipt["ledger"]) == final


def test_cross_section_projection_omits_unrelated_nonadjacent_but_keeps_remote_dependency():
    plan, material = case()
    template=plan["sections"][0]
    sections=[]
    for i in range(5):
        section=deepcopy(template)
        section.update(section_key=f"s{i}", requires_sections=["s0"] if i == 3 else [])
        task=section["tasks"][0]
        task.update(atom_key=f"a{i}", primary_unit_ids=[f"u{i}"], shared_unit_ids=[])
        sections.append(section)
    plan["sections"]=sections
    actual=writing_scope(plan, compiled_atoms(plan)[3])
    assert [r["section_key"] for r in actual["related_sections"]] == ["s0","s2","s4"]


def test_one_review_uses_cited_text_once_and_does_not_forward_speculative_corrections():
    plan, material = case()
    material["preserve_planned_blocks"] = True
    task = compiled_atoms(plan)[1]
    body = draft(task)
    for block in body["blocks"]:
        block["evidence_ids"] = ["b"]
    client = CapturingClient({"passed": True, "checked_atom_keys": [task["atom_key"]], "issues": []})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    model.review_candidate(material, plan, [body], "", lambda: True)
    assert len(client.messages) == 1
    inputs = json.loads(client.messages[0][-1]["content"])["inputs"]
    excerpt, = inputs["source_excerpts"]
    assert excerpt["text"] == "Case setup" and excerpt["page"] == 2
    assert excerpt["blocks"] == [task["atom_key"] + "/" + k for k in task["block_keys"]]
    request = {"targets": [{"issues": [{"rule_id": "needs_source", "evidence": "Check this value",
                                       "suggestion": "Replace with a guessed value."}]}]}
    client.payload = {"patches": []}
    model.repair_blocks(request, lambda: True)
    sent = json.loads(client.messages[-1][-1]["content"])["inputs"]
    assert "guessed value" not in str(sent) and "Check this value" in str(sent)
    assert "suggestion" in request["targets"][0]["issues"][0]


def test_review_joins_only_consecutive_rows_addressed_to_the_same_source_and_block():
    from noodlekb.generation_workflow_v4 import review_excerpts
    plan, material = case()
    body = draft(compiled_atoms(plan)[1])
    first, second = body["blocks"]
    first["evidence_ids"] = ["a", "b", "b2", "c"]
    second["evidence_ids"] = ["shared"]
    material["units"][3:3] = [
        dict(unit_id="b2", page=2, kind="text", text="Next step"),
        dict(unit_id="shared", page=2, kind="text", text="Different example"),
    ]
    rows = review_excerpts([body], material)
    assert [(r["page"], r["text"]) for r in rows] == [
        (1, "Definition"), (2, "Case setup\nNext step"), (2, "Different example"), (3, "Outcome")]
    assert rows[1]["blocks"] != rows[2]["blocks"]


def test_repair_prioritizes_contradiction_and_preserves_its_cited_tail_within_budget():
    from noodlekb.generation_workflow_v4 import patch_request
    plan, material = case()
    atom = draft(compiled_atoms(plan)[1])
    first, second = atom["blocks"]
    issue = dict(atom_key=atom["atom_key"], severity="blocker", location=first["block_key"],
                 rule_id="needs_source", evidence="An example needs context.")
    conflict = dict(issue, location=second["block_key"], rule_id="factual_error",
                    evidence="The final observation contradicts the conclusion.")
    report = {"issues": [issue, conflict]}
    targets = repair_targets(plan, [atom], report, limit=1, unit_limit=1, char_limit=17)
    request, = patch_request(targets, [atom], material)
    assert request["block_key"] == second["block_key"]
    assert [u["text"] for u in request["units"]] == ["Case setup", "Outcome"]


def test_review_locates_only_the_illustration_cited_by_this_block():
    from noodlekb.generation_material import writing_unit
    from noodlekb.generation_workflow_v4 import LECTURE_FIGURE_POLICY

    plan, material = case()
    material.update(lecture_figure_policy=LECTURE_FIGURE_POLICY, preserve_planned_blocks=True)
    material["visuals"][0].update(type="image", caption="Exercise A")
    image = {"unit_id": "case-figure", "kind": "visual_evidence", "page": 2,
             "text": "A triangle with labeled vertices."}
    material["units"].extend([image, dict(image, unit_id="unrelated", text="Another exercise.")])
    body = draft(compiled_atoms(plan)[1])
    body["blocks"][0].update(evidence_ids=["case-figure"], markdown=(
        "Worked example.\n\n<!-- noodlekb-figure:single:case-figure -->\n\n"
        "Next paragraph.\n\n<!-- noodlekb-figure:single:unrelated -->"))
    before = deepcopy(body)
    text = first_review_input(plan, [body], material)["markdown"]
    assert text.index("Worked example.") < text.index("Exercise A") < text.index("Next paragraph.")
    assert image["text"] not in writing_unit(image, material)["text"] and image["text"] not in text
    assert "Another exercise" not in text and "noodlekb-figure" not in text and body == before


@pytest.mark.parametrize("caption", ["Exercise", ""])
def test_lecture_figure_reuses_pixels_without_repeating_model_inferences_as_source(caption):
    from noodlekb.generation_material import writing_unit
    from noodlekb.generation_workflow_v4 import LECTURE_FIGURE_POLICY, patch_request, review_excerpts

    plan, material = case()
    material.update(lecture_figure_policy=LECTURE_FIGURE_POLICY, preserve_planned_blocks=True)
    material["visuals"][0].update(type="image", caption=caption)
    hint = {"unit_id": "case-figure", "kind": "visual_evidence", "page": 2,
            "text": "Inferred answer: 5 + 4 = 7"}
    material["units"].extend([hint, {"unit_id": "native", "kind": "text", "page": 2, "text": "Exercise"}])
    atom = draft(compiled_atoms(plan)[1])
    b = atom["blocks"][0]
    b["evidence_ids"] = ["case-figure"]
    b["markdown"] += "\n\n<!-- noodlekb-figure:single:case-figure -->"
    targets = {(atom["atom_key"], b["block_key"]): {"issues": [], "evidence_ids": b["evidence_ids"]}}
    projected = writing_unit(hint, material)
    assert projected["unit_id"] == "case-figure" and projected["page"] == 2
    for view in (projected, first_review_input(plan, [atom], material), review_excerpts([atom], material),
                 patch_request(targets, [atom], material)):
        assert "5 + 4 = 7" not in str(view)
    assert "5 + 4 = 7" in hint["text"]


def test_approved_figure_reading_reaches_bound_writer_review_and_repair_only():
    from noodlekb.generation_material import figure_readings
    from noodlekb.generation_workflow_v4 import (
        COMPARISON_POLICY, LECTURE_FIGURE_POLICY, patch_request, review_excerpts,
    )

    plan, material = case()
    material.update(lecture_figure_policy=LECTURE_FIGURE_POLICY, preserve_planned_blocks=True,
                    paragraph_figures=True, comparison_policy=COMPARISON_POLICY)
    material["visuals"][0].update(type="image", caption="Exercise A")
    material["visuals"].append(dict(material["visuals"][0], visual_id="other"))
    image = {"unit_id": "case-figure", "kind": "visual_reference", "page": 2, "text": "locator"}
    material["units"].extend([image, dict(image, unit_id="other")])
    observation = {"visual_id": "case-figure", "status": "interpreted",
                   "description": "diagram " * 40 + "arrow points left"}
    record = {"page": 2, "payload": {"page": 2, "items": [
        observation, dict(observation, visual_id="other", description="unrelated reading")]}}
    material["visual_evidence"] = [record]
    material["figure_readings"] = figure_readings(material)
    task = compiled_atoms(plan)[1]
    task["evidence_ids"] = task["evidence_ids"] + ["case-figure", "other"]
    model = GenerationModel(CapturingClient(None), plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    inputs = model._section_inputs(task, material)
    atom = draft(task)
    block = atom["blocks"][0]
    block.update(evidence_ids=["case-figure"], markdown="Exercise.\n\n<!-- noodlekb-figure:single:case-figure -->")
    spec = {"issues": [], "evidence_ids": ["case-figure", "other"]}
    targets = {(atom["atom_key"], block["block_key"]): spec}
    review = (first_review_input(plan, [atom], material), review_excerpts([atom], material))
    for view in (inputs, review, patch_request(targets, [atom], material)):
        assert str(view).count("arrow points left") == 1
        assert "非原文或独立证据" in str(view) and "unrelated reading" not in str(view)
    assert image["text"] == "locator"
    record["page"] = 1
    assert not figure_readings(material)
    record["page"] = 2
    observation["status"] = "failed"
    assert "case-figure" not in figure_readings(material)


def test_vague_gaps_not_sent_and_specific_gaps_merge_after_first_review():
    plan, material = case()
    task = compiled_atoms(plan)[0]
    body = draft(task)
    body["gaps"] = ["vague missing content", "goal-0/body: missing exact applicability condition"]
    prompt = first_review_input(plan,[body],material,
                                [{"atom_keys":[compiled_atoms(plan)[1]["atom_key"]]}])
    assert not any(g in str(prompt) for g in body["gaps"])
    assert len(prompt["missing_drafts"]) == 1
    targets = repair_targets(plan,[body],{"issues":[]})
    assert set(targets) == {(task["atom_key"],"body")}
    assert "exact applicability condition" in str(targets)
    # A reviewed uncertainty with no supporting finding stays visible but does
    # not buy another model call. An actual review finding still gets a target.
    reviewed = [task["atom_key"]]
    assert not repair_targets(plan, [body], {"issues": []}, reviewed=reviewed)
    issue = {"atom_key": task["atom_key"], "location": "body", "rule_id": "essential_condition",
             "severity": "blocker", "evidence": "The stated applicability condition is reversed."}
    assert (task["atom_key"], "body") in repair_targets(plan, [body], {"issues": [issue]}, reviewed=reviewed)


def test_default_host_plan_uses_v2_goals_and_clean_review_has_no_extra_step():
    plan, material = case()
    start=next_candidate_step(material,{})
    assert start["protocol_version"] == H2_VERSION_V4
    assert "goal" in str(start["output_schema"])
    progress = host_to_review(plan,material)
    step=next_candidate_step(material,progress)
    result=adopt_candidate_step(material,progress,step["input_sha256"],
                               {"passed":True,"checked_atom_keys":list(progress["atoms"]),"issues":[]})
    assert result["phase"] == "complete" and "repair" not in result


def test_duplicate_patch_is_not_arbitrarily_selected():
    plan, material = case()
    task = compiled_atoms(plan)[0]
    body = draft(task)
    patch = {"atom_key":task["atom_key"],"block_key":"body",
             "base_sha256":canonical_hash(body["blocks"][0]),"markdown":"Replacement","evidence_ids":["a"]}
    final, ledger = apply_patch_batch(plan,[body],material,{(task["atom_key"],"body"):{"evidence_ids":["a"]}},
                                     [patch,patch | {"markdown":"Another replacement"}])
    assert final == [body] and all(r["reason"] == "duplicate" for r in ledger)


def test_fact_repair_cannot_clear_an_issue_by_returning_the_same_claim():
    from noodlekb.generation_managed_figures import body_issues
    from noodlekb.generation_workflow_v4 import patch_request, restrict_patch_evidence
    plan, material = case()
    atom = draft(compiled_atoms(plan)[1])
    block = atom["blocks"][0]
    block["markdown"] = "Every variant had a lower final loss."
    issue = {"atom_key": atom["atom_key"], "location": block["block_key"], "rule_id": "factual_error",
             "severity": "blocker", "evidence": "One variant was 4.09 vs baseline 3.98."}
    report = {"issues": [issue]}
    targets = repair_targets(plan, [atom], report)
    requests = patch_request(targets, [atom], material)
    scope = restrict_patch_evidence(targets, requests)
    patch = dict(block, atom_key=atom["atom_key"], base_sha256=canonical_hash(block))
    for ids in (block["evidence_ids"], ["a"]):
        final, ledger = apply_patch_batch(plan, [atom], material, scope, [
            dict(patch, markdown=block["markdown"] + "\r\n", evidence_ids=ids)])
        assert final == [atom] and ledger[0]["reason"] == "no_change"
        assert body_issues({"review": report, "repair": {"ledger": ledger}})[0]["reason"] == "factual_error"
    changed = dict(patch, markdown="Late losses varied by configuration.")
    final, ledger = apply_patch_batch(plan, [atom], material, scope, [changed])
    assert ledger[0]["status"] == "adopted" and final == rebuild_frozen_blocks([atom], ledger)


def test_internal_round_adopts_per_block_then_recovers_without_provider():
    from types import SimpleNamespace
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, finalize_quality, validate_best_effort_receipts

    plan, material = case()
    origins = [draft(t) for t in compiled_atoms(plan)]
    originals = [a | {"result_id": "original-" + a["atom_key"], "result_sha256": canonical_hash(a)}
                 for a in origins]
    job = {"job_id": "job", "input": {"quality_version": BEST_EFFORT_QUALITY_VERSION,
           "model_profile_hash": "profile"}, "progress": {}}
    calls, stored = [], {}

    class Jobs:
        def change(self, job_id, *, progress):
            job["progress"].update(deepcopy(progress))
            return deepcopy(job)

        def get(self, job_id):
            return deepcopy(job)

        def atom(self, job_id, key, fingerprint):
            return stored.get((key, fingerprint))

        def save_atom(self, job_id, key, fingerprint, body, usage):
            record = body | {"result_id": "updated-" + key, "result_sha256": canonical_hash(body)}
            stored[key, fingerprint] = record
            return record

    def call(job_id, attempt, stage, fn, *args):
        calls.append(stage)
        if stage == "review":
            return {"passed": False, "checked_atom_keys":[a["atom_key"] for a in origins], "issues":[
               {"rule_id":"missing_learning_goal", "severity":"blocker", "atom_key":a["atom_key"],
                "location":a["blocks"][0]["block_key"], "evidence_ids":[],
                "evidence":"Only the definition is given.", "suggestion":"Explain the trade-off."} for a in origins]}
        request, = args
        return {"patches":[{k:t[k] for k in ("atom_key","block_key","base_sha256")} |
                 {"markdown":"Scoped fixed explanation.",
                  "evidence_ids":[t["units"][0]["unit_id"]] if i==0 else ["foreign"]}
                for i,t in enumerate(request["targets"])]}

    generator = SimpleNamespace(jobs=Jobs(), _permit=lambda *_: True, _call=call,
              model=SimpleNamespace(review_candidate=None, repair_blocks=None))
    final, _, _ = finalize_quality(generator, job, "initial-attempt", material, plan, originals)
    assert final[0]["blocks"][0]["markdown"] == "Scoped fixed explanation."
    assert final[1] == originals[1]
    assert finalize_quality(generator, job, "resume", material, plan, originals)[0] == final
    validate_best_effort_receipts(material,"profile",plan,originals,final,job["progress"])
    assert calls == ["review","repair:blocks"]
    modified = deepcopy(job["progress"])
    modified["v4_repair"]["ledger"][0]["replacement"]["markdown"] = "Tampered."
    with pytest.raises(KnowledgeError):
        validate_best_effort_receipts(material,"profile",plan,originals,final,modified)


@pytest.mark.parametrize(("width", "mode"), [
    (None, "normal"), (1, "normal"), (3, "missing"), (1, "revoke"), (1, "resume"),
])
def test_v4_owner_entry_point_locally_rebuilds_adopted_blocks(database, roots, monkeypatch, width, mode):
    fail_first = mode == "missing"
    revoke = mode == "revoke"
    from fastapi.testclient import TestClient
    from collections import Counter
    from types import SimpleNamespace
    from noodlekb.jobs.note_generation import NoteGenerationWorker
    from noodlekb import answers
    from noodlekb.answers import AnswerError
    from noodlekb.api import create_app
    from noodlekb.settings import Settings
    from test_generation_api import request_for, source_pdf
    from test_read_access import OWNER, OWNER_KEY

    class OfflineProvider:
        parallel_safe = True
        config = SimpleNamespace(profile_hash="phase-a-owner-tests", input_token_limit=200000,
                                 max_output_tokens=8000)

        def __init__(self):
            self.operations = []
            self.keys = []

        def generate(self, messages, before_send):
            assert before_send() is True
            wire = json.loads(messages[-1]["content"])
            operation, inputs = wire["operation"], wire["inputs"]
            self.operations.append(operation)
            if operation == "plan":
                cards = inputs["page_cards"]
                payload = {"version": "atomic-section-outline-v1", "title": "Fixture", "atomics": [
                    {"title": f"Part {i+1}", "question": f"What is part {i+1}?", "start_anchor":card["anchor"],
                     "goal":{"goal_id":f"g-{i+1}", "must_cover":[f"Explain part {i+1}"]}}
                    for i,card in enumerate(cards[:2])]}
            elif operation == "draft":
                assert "document_outline" not in inputs
                assert inputs["task"]["goal"]
                if fail_first and inputs["task"]["title"] == "Part 1":
                    raise AnswerError("answer_timeout")
                self.keys.append(inputs["task"]["atom_key"])
                payload = draft(inputs["task"])
                if revoke:
                    self.service.allow_generation_cloud = False
            elif operation == "review_candidate":
                assert set(inputs) == {"plan","markdown","missing_drafts"}
                assert len(inputs["missing_drafts"]) == int(fail_first)
                payload = {"passed":False,"checked_atom_keys":self.keys,"issues":[
                    {"rule_id":"missing_learning_goal","severity":"blocker","atom_key":key,"location":"body",
                     "evidence_ids":[],"evidence":"Only a definition was written.","suggestion":"Add explanation."}
                     for key in self.keys]}
            else:
                assert operation == "repair_blocks"
                payload = {"patches":[{k:t[k] for k in ("atom_key","block_key","base_sha256")} |
                           {"markdown":"Accepted revised text.","evidence_ids":[t["units"][0]["unit_id"]] if i==0
                            else ["out-of-scope"]} for i,t in enumerate(inputs["targets"])]}
            return SimpleNamespace(payload=payload, usage={"total_tokens":15}, elapsed_seconds=0, model="offline")

        def close(self):
            pass

    monkeypatch.setattr(NoteGenerationWorker, "start", lambda self: None)
    provider = OfflineProvider()
    monkeypatch.setattr(answers, "AnswerClient", lambda _: provider)
    root, data = roots
    config = Settings(database.url.render_as_string(hide_password=False), root, data, OWNER_KEY,
        answer_api_key="fixture", answer_base_url="https://example.invalid", answer_model="fixture",
        answer_allow_generation_cloud=True)
    with TestClient(create_app(config)) as client:
        source = source_pdf(client, roots)
        generator = client.app.state.generation
        assert generator.model.workflow_v4 is True
        provider.service = generator.service
        options = {} if width is None else {"atomic_concurrency": width}
        response = client.post("/v1/note-generation", headers=OWNER, json=request_for(source, **options))
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]
        if mode == "resume":
            from test_note_generation import ProcessInterrupted
            def interrupt(*_):
                raise ProcessInterrupted()
            with monkeypatch.context() as patch:
                patch.setattr(generator, "_after_atom", interrupt)
                with pytest.raises(ProcessInterrupted):
                    generator.run(job_id)
            assert generator.get_job(job_id)["progress"]["atomic_parallel"]["completed"] == 1
            assert provider.operations == ["plan", "draft"]
            route = f"/v1/note-generation/{job_id}/resume"
            assert client.post(route, headers=OWNER).status_code == 202
        result = generator.run(job_id)
        if revoke:
            from noodlekb.generation_models import AtomResult
            from test_note_generation import count
            assert result["state"] == "FAILED" and result["error_code"] == "GENERATION_CLOUD_NOT_ALLOWED"
            assert count(generator.service.engine, AtomResult) == 0
            assert provider.operations == ["plan", "draft"]
            assert not (roots[0] / "notes/lecture.md").exists()
            return
        assert result["state"] == "COMPLETED", result["error_code"]
        assert result["input"]["writing_dispatch"] == "unified-writing-v1"
        assert result["input"]["atomic_concurrency"] == (width or 6)
        assert result["progress"]["atomic_parallel"]["workers"] == min(width or 6, 2)
        ledger = result["progress"]["v4_repair"]["ledger"]
        expected = {"adopted": 1} if fail_first else {"adopted": 1, "rejected": 1}
        assert Counter(row["status"] for row in ledger) == expected
        note = (roots[0] / "notes/lecture.md").read_text(encoding="utf-8")
        assert "Accepted revised text." in note
        assert ("Actual note text." in note) is not fail_first
        assert Counter(provider.operations) == {"plan":1, "draft":2, "review_candidate":1, "repair_blocks":1}


@pytest.mark.parametrize(("prose","cited","issue","target"), [
    ("Autonomy lets the agent choose its next action.", [], "missing_learning_goal", True),
    ("Autonomy lets the agent choose its next action.", ["p4-b53"], "missing_learning_goal", True),
    ("Add autonomy when the task benefits from flexible choices enough to justify its extra cost and risk.",
     [], "auxiliary_citation", False),
    ("Use more autonomy even when added flexibility does not justify the cost or risk.",
     ["p4-b53"], "needs_source", True),
], ids=["definition-only","citation-only","explains-tradeoff","reversed-tradeoff"])
def test_harness_learning_goal_replay(prose, cited, issue, target):
    # Human-authored fixture based on the documented p4-b53 miss; the verdict
    # is scripted. Tests review boundaries and routing, not model intelligence.
    from noodlekb.generation_workflow_v4 import checked_first_review, patch_request

    plan, material = case()
    section = plan["sections"][0]
    section["goal"]["must_cover"] = [
        "Explain under which conditions extra autonomy is worth its costs and risks.",
    ]
    section["tasks"][0]["primary_unit_ids"] = ["p4-b53"]
    material["units"][0]["unit_id"] = "p4-b53"
    task = compiled_atoms(plan)[0]
    atom = draft(task)
    block = atom["blocks"][0]
    block.update(markdown=prose, evidence_ids=cited)
    seed = first_review_input(plan, [atom], material)
    assert set(seed) == {"plan", "markdown", "missing_drafts"}
    assert prose in seed["markdown"] and "p4-b53" not in str(seed)
    report = checked_first_review({
        "passed": False, "checked_atom_keys": [atom["atom_key"]], "issues": [{
            "rule_id": issue, "severity": "blocker", "atom_key": atom["atom_key"],
            "location": block["block_key"], "evidence_ids": [],
            "evidence": "Fixture verdict.", "suggestion": "Inspect the applicable learning goal.",
        }],
    }, [atom])
    queue = patch_request(repair_targets(plan, [atom], report), [atom], material)
    assert bool(queue) == target
    if target:
        assert [u["unit_id"] for u in queue[0]["units"]] == ["p4-b53"]


@pytest.mark.parametrize(("bad_chapters", "budgeted"), [(False, False), (True, False), (True, True)])
def test_v4_synthetic_book_uses_chapter_bounded_unified_dispatch(pdf_service, bad_chapters, budgeted):
    from types import SimpleNamespace
    from noodlekb.access import OWNER
    from noodlekb.generation import GenerationService
    from noodlekb.generation_book_runner import submit_book
    from noodlekb.generation_document_plan import document_output_preview
    from noodlekb.generation_material import read_pdf_material
    from test_pdf_ingest import FakeParser, complete

    class LocalBookProvider:
        parallel_safe = False
        supports_physical_send_budget = budgeted
        config = SimpleNamespace(profile_hash="test-book-v4", input_token_limit=200000, max_output_tokens=8000)

        def generate(self, messages, before_send):
            assert before_send()
            wire = json.loads(messages[-1]["content"])
            operation, inputs = wire["operation"], wire["inputs"]
            if operation == "plan":
                payload = {"version": "atomic-section-outline-v1", "title": "Chapter notes", "atomics": [{
                    "title": "Concept", "question": "What is the idea?", "start_anchor": inputs["page_cards"][0]["anchor"],
                    "goal": {"goal_id": "one", "must_cover": ["Explain the idea"]},
                }]}
            elif operation == "draft":
                payload = draft(inputs["task"])
                if bad_chapters and inputs["units"][0]["page"] == 1:
                    payload["blocks"][0]["evidence_ids"] = ["outside-chapter"]
                elif bad_chapters:
                    payload["blocks"][0]["block_key"] = "unplanned-block"
            else:
                assert operation == "review_candidate"
                key = inputs["plan"]["sections"][0]["tasks"][0]["atom_key"]
                payload = {"passed": True, "checked_atom_keys": [key], "issues": []}
            return SimpleNamespace(payload=payload, usage={"total_tokens": 15}, elapsed_seconds=0, model="fixture")

    service, _, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    material = read_pdf_material(service, source["file_id"])
    preview = document_output_preview(material, "book")
    model = GenerationModel(LocalBookProvider(), plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    model.requires_cloud = False
    generator = GenerationService(service, model)
    parent = submit_book(generator, source["file_id"], "notes/book", "v4-book", preview["preview_hash"], [
        {"title": "First", "start_page": 1, "end_page": 1},
        {"title": "Second", "start_page": 2, "end_page": material["page_count"]},
    ], [], actor=OWNER)
    result = generator.run(parent["job_id"])
    if bad_chapters:
        chapters = result["result"]["chapters"]
        for key, code in (("chapter-001", "GENERATION_INVALID_EVIDENCE"), ("chapter-002", "GENERATION_INVALID_OUTPUT")):
            child = generator.get_job(chapters[key]["job_id"])
            assert child["progress"]["section_failures"][0]["error_code"] == code
            assert child["progress"]["atomic_parallel"]["completed"] == 0
            assert chapters[key]["error_code"] == code
        assert result["state"] == "FAILED"
        assert all(not (row["result"] or {}).get("note_id") for row in chapters.values())
        return
    assert result["state"] == "COMPLETED", result["result"]
    for chapter in result["result"]["chapters"].values():
        child = generator.get_job(chapter["job_id"])
        assert child["input"]["writing_dispatch"] == "unified-writing-v1"
        assert child["progress"]["atomic_parallel"]["workers"] == 1
        assert child["progress"]["candidate"]["source_scope"] == child["input"]["chapter_scope"]


def test_changed_attempt_cannot_adopt_a_late_result():
    from types import SimpleNamespace
    from noodlekb.generation_atomic_parallel import POLICY, UNIFIED_WRITING, run_atomic_writing
    from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION

    plan, material = case()
    current = {"attempt": "A", "calls": 0}
    progress = {}
    inputs = {"atomic_concurrency": 1, "writing_policy": POLICY, "writing_dispatch": UNIFIED_WRITING,
              "model_profile_hash": "test", "quality_version": BEST_EFFORT_QUALITY_VERSION}
    job = {"job_id": "fixture", "input": inputs, "progress": progress}

    class Jobs:
        data = {}
        def atom(self, job, key, sha):
            return self.data.get((key, sha))
        def save_atom(self, job, key, sha, body, usage, **guard):
            self.data[key, sha] = body
            return body
        def change(self, job, progress):
            pass

    class Model:
        client = SimpleNamespace(parallel_safe=False, config=SimpleNamespace(input_token_limit=10000))
        def assess_draft_budget(self, *_):
            return {"fits_input": True, "fits_output": True, "input_reference_tokens": 100, "output_limit": 100}
        def draft(self, task, material, before_send):
            before_send()
            current["calls"] += 1
            body = draft(task)
            if current["attempt"] == "A":
                current["attempt"] = "B"
                run_atomic_writing(generator, job, "B", material, plan)
                body["blocks"][0]["markdown"] = "Stale worker A result"
            return body

    def permit(_, attempt):
        if current["attempt"] != attempt:
            raise KnowledgeError("GENERATION_STOPPED", "attempt changed", 409)
        return True

    generator = SimpleNamespace(jobs=Jobs(), model=Model(), _permit=permit, _after_atom=lambda *_: None)
    with pytest.raises(KnowledgeError, match="attempt changed"):
        run_atomic_writing(generator, job, "A", material, plan)
    assert current["calls"] == 3  # A started one; B completed both.
    saved = run_atomic_writing(generator, job, "B", material, plan)
    assert [a["atom_key"] for a in saved] == [a["atom_key"] for a in compiled_atoms(plan)]
    assert all(a["blocks"][0]["markdown"] == "Actual note text." for a in saved)
    assert current["calls"] == 3


def test_draft_fingerprint_changes_with_effective_neighbor_scope():
    from noodlekb.generation_contracts import atom_input_hash

    plan, material = case()
    prior = compiled_atoms(plan)[0]
    updated = deepcopy(plan)
    updated["sections"][1]["question"] = "New neighbor question changes the effective writer input."
    replacement = compiled_atoms(updated)[0]
    assert prior == replacement  # same local task, document revision and unit IDs
    assert writing_scope(plan, prior) != writing_scope(updated, replacement)
    fixed = material["material_hash"], "fixed-profile"
    baseline = atom_input_hash(*fixed, plan, prior)
    assert atom_input_hash(*fixed, deepcopy(plan), deepcopy(prior)) == baseline
    assert atom_input_hash(*fixed, updated, replacement) != baseline
