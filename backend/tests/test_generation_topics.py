"""Topic annotations stay outside the exact generation and publication contracts."""
import json
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from noodlekb.concept_store import bind_paragraphs
from noodlekb.errors import KnowledgeError
from noodlekb.generation_atomic_parallel import compile_outline, resolve_atomic_plan
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_host_candidate import adopt_candidate_step, next_candidate_step
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from noodlekb.generation_quality import BEST_EFFORT_QUALITY_VERSION, finalize_quality
from noodlekb.generation_render import render_note
from noodlekb.generation_topics import TOPIC_POLICY, replay_topic_progress, split_topics, topic_progress
from test_atomic_outline_planning import sample
from test_generation_workflow_v4 import case, draft
from test_section_model import CapturingClient
from test_structure_card_planning import mat, toc


PROPOSAL = {"name": "低秩适配", "aliases": ["LoRA", "Low-Rank Adaptation"],
            "definition": "以两个低秩矩阵学习冻结权重的增量。", "role": "main", "goal_ids": ["goal-0"]}
BODY = "LoRA 冻结原模型的权重并使用两个低秩矩阵近似训练增量，降低大模型微调的显存占用。"


def outline():
    material, plan = sample(anchored=True)
    material.update(page_count=3, topic_policy=TOPIC_POLICY)
    for index, a in enumerate(plan["atomics"]):
        a["goal"] = {"goal_id": f"goal-{index}", "must_cover": ["Explain LoRA" if index == 0 else "Case"]}
    return material, plan


class Jobs:
    def __init__(self):
        self.job = {"job_id": "job", "progress": {}, "input": {"topic_policy": TOPIC_POLICY,
                    "quality_version": BEST_EFFORT_QUALITY_VERSION, "model_profile_hash": "frozen"}}

    def change(self, _job_id, *, progress):
        self.job["progress"].update(deepcopy(progress))
        return deepcopy(self.job)

    def get(self, _job_id):
        return deepcopy(self.job)


def runner(payload):
    model = GenerationModel(CapturingClient(payload), plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    return SimpleNamespace(model=model, service=None, jobs=Jobs(),
                           _call=lambda job, attempt, stage, fn, *args: fn(*args, before_send=lambda: True))


def test_proposals_share_the_plan_call_without_changing_the_frozen_outline(monkeypatch):
    material, wire = outline()
    material["revision_id"] = "revision"
    monkeypatch.setattr("noodlekb.generation_atomic_parallel.read_outline", lambda *_: [])
    service = runner(wire | {"topic_candidates": [PROPOSAL, {"name": "broken"}]})
    plan, _ = resolve_atomic_plan(service, service.jobs.get("job"), "first", material)
    progress = service.jobs.job["progress"]
    assert progress["topic_proposals"] == [PROPOSAL]
    assert compile_outline(progress["atomic_outline"], material)[0] == plan
    assert "topic_candidates" not in str(plan)
    assert resolve_atomic_plan(service, service.jobs.get("job"), "replay", material)[0] == plan
    messages, = service.model.client.messages
    call = json.loads(messages[1]["content"])
    assert call["operation"] == "plan" and "topic_candidates" in call["output_schema"]["properties"]
    assert "page_cards" in call["inputs"]


def test_annotation_budget_falls_back_before_sending():
    material, wire = outline()
    model = runner(wire).model
    model.counter = lambda text: 5000 if "topic_candidates" in text else 1
    model.client.config = SimpleNamespace(input_token_limit=4000, max_output_tokens=2000)
    model.plan_atomic_outline(material, lambda: True, compact=True)
    messages, = model.client.messages
    assert "topic_candidates" not in str(messages)
    assert model.last_topic_proposals is None


def test_verified_toc_reuses_first_review_without_changing_review_contract(monkeypatch):
    material = mat() | {"revision_id": "revision", "file_id": "file", "view_id": "view", "material_hash": "m"}
    monkeypatch.setattr("noodlekb.generation_atomic_parallel.read_outline", lambda *_: toc())
    service = runner({})
    plan, material = resolve_atomic_plan(service, service.jobs.get("job"), "first", material)
    assert not service.model.client.messages
    atoms = [draft(task) for task in compiled_atoms(plan)]
    atoms = [a | {"result_id": a["atom_key"], "result_sha256": canonical_hash(a)} for a in atoms]
    review = {"passed": True, "issues": [], "checked_atom_keys": [a["atom_key"] for a in atoms]}
    proposal = PROPOSAL | {"goal_ids": ["goal-01"]}
    service.model.client.payload = review | {"topic_candidates": [proposal]}
    _, receipt, _ = finalize_quality(service, service.jobs.get("job"), "first", material, plan, atoms)
    assert receipt["report"] == review and receipt["topic_proposals"] == [proposal]
    messages, = service.model.client.messages
    assert "topic_candidates" in json.loads(messages[1]["content"])["output_schema"]["properties"]


def test_host_plan_uses_versioned_step_and_binds_only_adopted_evidence():
    plan, material = case()
    plan["sections"][0]["goal"]["must_cover"] = ["Explain LoRA"]
    legacy = next_candidate_step(material, {})
    material["topic_policy"] = TOPIC_POLICY
    step = next_candidate_step(material, {})
    assert step["input_sha256"] != legacy["input_sha256"]
    assert "topic_candidates" not in legacy["output_schema"]["properties"]
    assert "topic_candidates" in step["output_schema"]["properties"]
    with pytest.raises(KnowledgeError):
        adopt_candidate_step(material, {}, step["input_sha256"], plan | {"unknown": []})
    state = adopt_candidate_step(material, {}, step["input_sha256"], plan | {"topic_candidates": [PROPOSAL]})
    assert state["plan"] == plan
    for task in compiled_atoms(plan):
        step = next_candidate_step(material, state)
        atom = draft(task)
        atom["blocks"][0]["markdown"] = BODY
        state = adopt_candidate_step(material, state, step["input_sha256"], atom)
    review = {"passed": True, "issues": [], "checked_atom_keys": list(state["atoms"])}
    state = adopt_candidate_step(material, state, next_candidate_step(material, state)["input_sha256"], review)
    assert state["phase"] == "complete"
    atoms = list(state["atoms"].values())
    rendered = render_note(plan, atoms, material, advisory=True)
    candidate, = topic_progress(state["topic_proposals"], plan, atoms, rendered)["topic_candidates"]
    support, = candidate["supports"]
    assert support["anchor"] in rendered["markdown"]
    assert support["atom_key"] == atoms[0]["atom_key"] and support["evidence_ids"] == ["a"]
    changed = {"ledger": [dict(support, status="adopted", original_sha256="old", result_sha256="new")]}
    assert topic_progress([PROPOSAL], plan, atoms, rendered, changed)["topic_candidates"] == []
    assert topic_progress([PROPOSAL], plan, atoms, rendered | {"markdown": ""})["topic_candidates"] == []
    assert topic_progress([PROPOSAL], plan, atoms, rendered | {"manifest": {"atoms": []}})["topic_candidates"] == []
    assert topic_progress([PROPOSAL | {"goal_ids": ["fake"]}], plan, atoms, rendered)["topic_candidates"] == []


@pytest.mark.parametrize("text", [
    "QLoRA 是量化后模型低成本微调的具体方法，本文将详细讨论 QLoRA 的实现。",
    "本文仅提及 LoRA 作为基线，不讨论 LoRA 本身的工作原理或适用范围。",
    "实验基线是 LoRA，训练批次保持一致。LoRA 基线为 33.46，我们的方法为 34.31。",
    "- “Vanilla”指原始 LoRA；“Ours”指所提方法。图例中的 LoRA 为蓝线。",
    "| LoRA 方法 | LoRA 吞吐 | LoRA 成本 |",
    "普通学习笔记的段落，只把该方法放在最后一行单独列出。\nLoRA",
])
def test_topic_requires_real_explanation_in_its_own_section(text):
    plan, _ = case()
    atoms = [draft(t) for t in compiled_atoms(plan)]
    atoms[0]["blocks"][0]["markdown"] = text
    atoms[1]["blocks"][0]["markdown"] = BODY
    manifest = {"atoms": [{"atom_key": a["atom_key"], "evidence_ids": ["a", "b", "c"]} for a in atoms]}
    rendered = {"manifest": manifest, "markdown": text + BODY}
    assert topic_progress([PROPOSAL], plan, atoms, rendered)["topic_candidates"] == []


def test_no_observation_and_explicit_empty_are_different():
    assert split_topics({"x": 1}) == ({"x": 1}, None)
    assert split_topics({"x": 1, "topic_candidates": []}) == ({"x": 1}, [])
    assert split_topics({"x": 1, "topic_candidates": [PROPOSAL | {"name": "bad\0"}]}) == ({"x": 1}, None)


def test_replay_recovers_verified_replacement_and_discards_unsupported_aliases():
    plan, material = case()
    plan["sections"][0]["goal"]["must_cover"] = ["低秩适配"]
    atoms = [draft(task) for task in compiled_atoms(plan)]
    block = atoms[0]["blocks"][0]
    old = canonical_hash(block)
    block["markdown"] = ("低秩适配（Low-Rank Adaptation）冻结基础模型，再训练秩为 r 的矩阵。"
                         "量化（Quantization）可以与该技术一起使用。")
    rendered = render_note(plan, atoms, material, advisory=True)
    for a, m in zip(atoms, rendered["manifest"]["atoms"], strict=True):
        m["result_sha256"] = canonical_hash(a)
    text = rendered["markdown"]
    progress = {"plan": plan, "topic_proposals": [PROPOSAL | {
        "aliases": ["Low-Rank Adaptation", "Quantization", "r"]}],
        "candidate": {"sha256": sha256(text.encode()).hexdigest(), "manifest": rendered["manifest"]},
        "v4_repair": {"ledger": [{"status": "adopted", "atom_key": atoms[0]["atom_key"],
                                  "block_key": block["block_key"], "original_sha256": old,
                                  "result_sha256": canonical_hash(block), "replacement": block}]}}
    recovered, = replay_topic_progress(progress, atoms, text)["topic_candidates"]
    assert recovered["aliases"] == ["Low-Rank Adaptation"]
    assert recovered["supports"][0]["anchor"] in text
    assert replay_topic_progress(progress, atoms, text + "changed") == {}
    assert replay_topic_progress(progress, atoms[1:], text) == {}
    unverified = deepcopy(atoms)
    unverified[0]["blocks"][0]["evidence_ids"] = []
    assert replay_topic_progress(progress, unverified, text) == {}
    progress["v4_repair"]["ledger"][0]["result_sha256"] = old
    assert replay_topic_progress(progress, atoms, text)["topic_candidates"] == []


def test_bilingual_introduction_is_one_mention_and_parent_name_is_not_a_translation():
    plan, material = case()
    atoms = [draft(task) for task in compiled_atoms(plan)]
    atoms[0]["blocks"][0]["markdown"] = "这里只引用低秩适配（LoRA）的训练结果，具体技术细节请阅读后续章节。"
    rendered = render_note(plan, atoms, material, advisory=True)
    assert topic_progress([PROPOSAL], plan, atoms, rendered)["topic_candidates"] == []
    plan["sections"][0]["goal"]["must_cover"] = ["LoRA"]
    proposal = PROPOSAL | {"name": "LoRA 微调变体", "aliases": ["LoRA"]}
    assert topic_progress([proposal], plan, atoms, rendered)["topic_candidates"] == []


@pytest.mark.parametrize("proposed, written", [("Gini指数", "Gini 指数"), ("Gini 指数", "Gini指数")])
def test_mixed_script_spacing_keeps_the_actual_explanation_as_evidence(proposed, written):
    plan, material = case()
    plan["sections"][0]["goal"]["must_cover"] = [proposed]
    proposal = PROPOSAL | {"name": proposed, "aliases": ["Gini Index", "CART"]}
    atoms = [draft(task) for task in compiled_atoms(plan)]
    title = f"**{written}：另一种衡量数据集不纯度的重要指标**"
    explanation = f"CART 使用 {written}（Gini Index）度量数据集的不纯度。"
    block = atoms[0]["blocks"][0]
    block["markdown"] = title
    rendered = render_note(plan, atoms, material, advisory=True)
    assert topic_progress([proposal], plan, atoms, rendered)["topic_candidates"] == []
    block["markdown"] += "\n\n" + explanation
    rendered = render_note(plan, atoms, material, advisory=True)
    item, = topic_progress([proposal], plan, atoms, rendered)["topic_candidates"]
    assert item["aliases"] == ["Gini Index"]
    assert item["supports"][0]["anchor"] == explanation


def test_combined_title_does_not_turn_a_component_into_an_equivalent_name():
    plan, material = case()
    plan["sections"][0]["goal"]["must_cover"] = ["ROC曲线与AUC"]
    proposal = PROPOSAL | {"name": "ROC曲线与AUC", "aliases": ["ROC Curve", "AUC", "Area Under the Curve"]}
    atoms = [draft(task) for task in compiled_atoms(plan)]
    atoms[0]["blocks"][0]["markdown"] = (
        "**评估不同阈值下的分类表现：ROC 曲线与 AUC**\n\n"
        "ROC 曲线下面积称为 AUC（Area Under the Curve），可衡量整体分类表现。")
    rendered = render_note(plan, atoms, material, advisory=True)
    assert topic_progress([proposal], plan, atoms, rendered)["topic_candidates"] == []


def test_publication_drops_only_support_that_disappeared_after_rendering():
    removed = {"anchor": "The draft paragraph is no longer present."}
    retained = {"anchor": BODY}
    original = [{"name": "removed", "supports": [removed]},
                {"name": "retained", "supports": [removed, retained]}]
    item, = bind_paragraphs(original, "# Title\n\n" + BODY)
    assert item["name"] == "retained"
    assert item["supports"] == [{"anchor": BODY, "paragraph_digest": sha256(BODY.encode()).hexdigest()}]
    assert "paragraph_digest" not in retained


@pytest.mark.parametrize("name,proposed,explanation,confirmed", [
    ("混淆矩阵", ["Confusion Matrix", "CM"],
     "用**混淆矩阵**（confusion matrix）统计实际类别与预测类别形成的交叉计数。", ["Confusion Matrix"]),
    ("主成分分析", ["Principal Component Analysis", "PCA", "SVD"],
     "主成分分析（Principal Component Analysis, PCA）把数据投影到低维子空间。", ["Principal Component Analysis", "PCA"]),
    ("主成分分析", ["Principal Component Analysis", "SVD"],
     "主成分分析（Principal Component Analysis, SVD）把数据投影到低维子空间。", ["Principal Component Analysis"]),
    ("主成分分析", ["Principal Component Analysis", "PCA"],
     "主成分分析（Principal Component Analysis）降低数据维度。另一行提到了 PCA。", ["Principal Component Analysis"]),
])
def test_confirm_only_bilingual_labels_together_in_the_published_definition(name, proposed, explanation, confirmed):
    plan, material = case()
    plan["sections"][0]["goal"]["must_cover"] = [name]
    proposal = PROPOSAL | {"name": name, "aliases": proposed}
    atoms = [draft(task) for task in compiled_atoms(plan)]
    atoms[0]["blocks"][0]["markdown"] = explanation
    rendered = render_note(plan, atoms, material, advisory=True)
    item, = topic_progress([proposal], plan, atoms, rendered)["topic_candidates"]
    assert item["aliases"] == confirmed
    assert item["supports"][0]["anchor"] in explanation


def test_bilingual_variant_is_not_evidence_for_a_different_topic():
    plan, material = case()
    plan["sections"][0]["goal"]["must_cover"] = ["贝叶斯推断"]
    proposal = PROPOSAL | {"name": "贝叶斯推断", "aliases": ["Bayesian Inference"]}
    atoms = [draft(task) for task in compiled_atoms(plan)]
    atoms[0]["blocks"][0]["markdown"] = (
        "**朴素贝叶斯**（Naïve Bayes）利用条件独立假设将联合概率分解为乘积，贝叶斯定理可用于计算后验。")
    rendered = render_note(plan, atoms, material, advisory=True)
    assert topic_progress([proposal], plan, atoms, rendered)["topic_candidates"] == []
