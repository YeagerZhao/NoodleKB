"""Public decision-loop probes. No filesystem, database or external model access."""
from unittest.mock import Mock

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent as agent
from noodlekb import workbench_chat_graph as qa
from noodlekb.access import OWNER
from noodlekb.workbench_chat_evidence import SOURCE_KEYS

SOURCE = ("source-private", "revision-private", "view-private")
EVIDENCE = dict(zip(SOURCE_KEYS, SOURCE), evidence_id="E1", quote="Reference fact", locator={"page": 4})


def runtime(monkeypatch, *actions, selected=True, cloud=True):
    store, model = Mock(), Mock()
    model.supports_agent_step = True
    store.model_history.return_value = [{"question": str(i), "answer": "a" * 900} for i in range(8)]
    store.last_plan.return_value = None
    model.prompts = []
    choices = iter(actions)

    def invoke(task, data, *, guard):
        guard()
        if task == "agent_step":
            model.prompts.append(data)
            return next(choices), {}
        assert task == "answer"
        return {"status": "answered", "paragraphs": [
            {"text": "Fact", "evidence_ids": [data["evidence"][0]["id"]]}]}, {}

    model.invoke.side_effect = invoke
    monkeypatch.setattr(qa, "search_preset_in_scope", Mock(return_value={
        "evidence": [EVIDENCE], "budget_limited": False, "retrieval": {"mode": "fast"}}))
    monkeypatch.setattr(qa, "overview_evidence", Mock(return_value=[EVIDENCE]))
    monkeypatch.setattr(qa, "lookup_in_scope", Mock(side_effect=AssertionError))
    monkeypatch.setattr(agent, "run_command", Mock(side_effect=AssertionError))
    return agent.Runtime(Mock(), OWNER, store, {"thread_id": "t", "turn_id": "u"}, "x",
                         (SOURCE,) if selected else (), model, Mock(), Mock(), Mock(),
                         notes=None, edit_target=None, task=None, tools=[], followup=True, browse=False,
                         preset="fast", folder=None, following=selected, allow_cloud=cloud, expected_plan=None)


@pytest.fixture(autouse=True)
def no_tracing():
    with tracing_context(enabled=False):
        yield


def test_model_can_choose_evidence_over_lexical_lookup_using_scoped_history(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"}, {"action": "finish"})
    question = "找出之前的例子"
    result = r.invoke(question)
    assert result["status"] == "answered" and result["evidence"] == [EVIDENCE]
    first, last = r.model.prompts
    assert "find_items" in first["available_actions"] and "search_knowledge" in first["available_actions"]
    assert [row["question"] for row in first["context"]["history"]] == ["5", "6", "7"]
    assert len(first["context"]["history"][0]["answer"]) == 320
    assert last["observations"] == [{"action": "search_knowledge", "status": "answered", "citations": 1}]
    assert "search_knowledge" not in last["available_actions"]
    assert all(value not in str(r.model.prompts) for value in (*SOURCE, EVIDENCE["quote"]))
    assert qa.search_preset_in_scope.call_args.args[2:5] == ((SOURCE,), question, "fast")
    assert r.control == [{"action": "finish", "selected_by": "model"}]


def test_repeated_lookup_preserves_cited_answer_without_second_search(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"}, {"action": "search_knowledge"})
    result = r.invoke("这份材料中说了什么规定？")
    assert result["status"] == "answered" and result["evidence"] == [EVIDENCE]
    assert r.control == [{"action": "retain", "selected_by": "runtime"}]
    assert len(r.decisions) == qa.search_preset_in_scope.call_count == 1


def test_clarification_after_validation_keeps_supported_paragraphs_and_stops(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"}, {"action": "clarify"})
    result = r.invoke("这份材料如何规定期限？")
    assert result["status"] == "partial" and result["paragraphs"][0]["text"] == "Fact"
    assert result["evidence"] == [EVIDENCE]
    assert [step["action"] for step in r.control] == ["clarify", "retain"]
    assert len(r.decisions) == 1


@pytest.mark.parametrize("page", [None, 4, 5])
def test_page_binding_cannot_be_changed_by_model(monkeypatch, page):
    step = {"action": "read_content", "mode": "page"}
    if page is not None:
        step["page"] = page
    r = runtime(monkeypatch, step, {"action": "finish"})
    read = Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE]))
    monkeypatch.setattr(qa, "read_source_page", read)
    result = r.invoke("能把这篇的第 4 页单独显示给我吗？不用概括。")
    if page == 5:
        assert result["reason"] == "CHAT_MODEL_CONTRACT" and not read.called
    else:
        assert result["physical_page"] == 4 and read.call_args.args[-2:] == (SOURCE, 4)
    assert not qa.search_preset_in_scope.called


@pytest.mark.parametrize("step", [
    {"action": "finish"}, {"action": "prepare_generation"}, {"action": "plan_organization"},
    {"action": "search_knowledge", "query": "rewritten"}, {"action": "read_content", "mode": "files"},
    {"action": "propose_note_edit", "confirmed": True},
])
def test_model_cannot_replace_user_authority_or_finish_without_a_result(monkeypatch, step):
    r = runtime(monkeypatch, step)
    assert r.invoke("这份课件介绍了哪些知识？")["reason"] == "CHAT_MODEL_CONTRACT"
    assert not r.decisions and not agent.run_command.called and not qa.search_preset_in_scope.called


def test_generation_with_preferences_is_only_a_proposal_for_the_selected_source(monkeypatch):
    r = runtime(monkeypatch, {"action": "prepare_generation"})
    target = {"label": "选择生成设置"}
    lookup = Mock(return_value=target)
    monkeypatch.setattr(qa, "generation_source", lookup)
    request = "给这份实验讲义生成笔记，突出图表和思路。"
    result = r.invoke(request)
    assert result["status"] == "generation_ready" and result["generation"] == target
    assert r.model.prompts[0]["question"] == request
    assert lookup.call_args.args[-1] == (SOURCE,)
    assert not qa.search_preset_in_scope.called and not agent.run_command.called


@pytest.mark.parametrize("request_text", [
    "给这份课件生成笔记，是否会覆盖旧稿？", "给这份课件生成笔记，直接保存",
    "别给这份讲义生成笔记，保留原件", "这篇论文是怎么生成笔记的？",
])
def test_model_cannot_treat_a_question_or_extra_effect_as_a_generation_request(monkeypatch, request_text):
    r = runtime(monkeypatch, {"action": "prepare_generation"})
    assert r.invoke(request_text)["status"] != "generation_ready"
    assert not agent.run_command.called


def test_no_evidence_stops_without_new_query_or_answer(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"})
    qa.search_preset_in_scope.return_value = {"evidence": [], "budget_limited": False}
    assert r.invoke("这份资料提到新主题了吗？")["status"] == "insufficient"
    assert r.model.invoke.call_count == qa.search_preset_in_scope.call_count == 1


def test_budget_gives_only_control_actions_and_cannot_be_overridden(monkeypatch):
    monkeypatch.setattr("noodlekb.workbench_agent_loop.ACTION_LIMIT", 1)
    r = runtime(monkeypatch, {"action": "read_content", "mode": "overview"}, {"action": "search_knowledge"})
    assert r.invoke("请读开头概述，再查一条原文")["reason"] == "CHAT_RUNTIME_LIMIT"
    assert set(r.model.prompts[-1]["available_actions"]) == {"finish", "clarify"}
    assert not qa.search_preset_in_scope.called


def test_model_capability_does_not_override_local_mode(monkeypatch):
    r = runtime(monkeypatch, selected=False, cloud=False)
    r.service.list_files.return_value = []
    result = r.invoke("列出收件箱里的文件")
    assert result["status"] == "no_matches" and not r.model.invoke.called
    assert r.decisions[0]["selected_by"] == "runtime"


@pytest.mark.parametrize("switch", [True, False])
def test_auto_fast_miss_is_an_observation_not_a_forced_retry(monkeypatch, switch):
    fast = {"action": "search_knowledge", "mode": "fast"}
    enhanced = dict(fast, mode="enhanced")
    r = runtime(monkeypatch, fast, *([enhanced] if switch else []), {"action": "finish"})
    r.preset = "auto"
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    qa.search_preset_in_scope.side_effect = [
        dict(evidence=[], budget_limited=False, retrieval=dict(mode="fast", status="no_results")),
        dict(evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="matched")),
    ]
    result = r.invoke("Where is the reference?")
    last = r.model.prompts[1]
    assert last["observations"][0]["reason"] == "no_results"
    assert last["available_actions"].keys() == {"finish", "clarify", "search_knowledge"}
    assert fast not in last["allowed_outputs"] and enhanced in last["allowed_outputs"]
    assert [call.args[4] for call in qa.search_preset_in_scope.call_args_list] == (
        ["fast", "enhanced"] if switch else ["fast"])
    assert result["status"] == ("answered" if switch else "insufficient")
    assert r.store.model_history.call_count == 1


def test_enhanced_cross_document_preamble_has_separate_anchors_and_no_other_sections(monkeypatch):
    from noodlekb.markdown import parse_markdown
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced"), {"action": "finish"})
    r.preset = "auto"
    r.scope = (SOURCE, ("other", "revision2", "view2"))
    text = "# 办理说明\n\n本规定仅适用于节假日。\n\n## 退票\n提交申请。\n## 其他\n隐藏的内容。"
    r.service.read_revision.return_value = dict(zip(SOURCE_KEYS, SOURCE), text=text,
                                               headings=parse_markdown(text, "办理说明")[1])
    match = dict(EVIDENCE, locator=dict(line_start=5, line_end=6), quote="## 退票\n提交申请。")
    qa.search_preset_in_scope.return_value = dict(evidence=[match], budget_limited=False,
                                                  retrieval=dict(mode="enhanced", status="matched"))
    r.invoke("对比两份说明分别什么时间能退票？")
    sent = next(call.args[1] for call in r.model.invoke.call_args_list if call.args[0] == "answer")
    texts = [e["quote"] for e in sent["evidence"]]
    assert len(texts) == 2 and "节假日" in "".join(texts) and "隐藏" not in "".join(texts)
    assert r.service.read_revision.call_count == 1
    assert r.service.read_revision.call_args.kwargs["view_id"] == SOURCE[2]


@pytest.mark.parametrize("preset, decision", [
    ("fast", dict(mode="enhanced")), ("enhanced", dict(mode="fast")),
    ("auto", dict(mode="enhanced", anchor=999)), ("auto", dict(mode="fast", anchor=1)),
])
def test_fixed_modes_and_unoffered_history_cannot_be_overridden(monkeypatch, preset, decision):
    r = runtime(monkeypatch, dict(action="search_knowledge", **decision))
    r.preset = preset
    assert r.invoke("请找原文")["reason"] == "CHAT_MODEL_CONTRACT"
    assert not qa.search_preset_in_scope.called


def test_provider_failure_does_not_grant_a_second_search(monkeypatch):
    from noodlekb.errors import KnowledgeError
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="fast"))
    r.preset = "auto"
    qa.search_preset_in_scope.side_effect = KnowledgeError("PROVIDER_DOWN", "unavailable", 503)
    with pytest.raises(KnowledgeError) as caught:
        r.invoke("请查资料")
    assert caught.value.code == "PROVIDER_DOWN"
    assert len(r.decisions) == qa.search_preset_in_scope.call_count == 1


def test_context_compacts_old_dialogue_without_exposing_ids_or_losing_named_anchor(monkeypatch):
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced", anchor=2),
                dict(action="finish"))
    r.preset = "auto"
    rows = [dict(question=f"Topic {i}", answer="材料" * 1200 + "除外", evidence=[EVIDENCE]) for i in range(32)]
    rows[5]["question"] = "Cobalt 原型"
    r.store.model_history.return_value = rows
    qa.search_preset_in_scope.return_value = dict(evidence=[], budget_limited=False,
                                                  retrieval=dict(mode="enhanced", status="no_results"))
    read = Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE]))
    monkeypatch.setattr(qa, "read_source_page", read)
    result = r.invoke("Cobalt 呢？")
    context = r.model.prompts[0]["context"]
    assert len(context["history"]) == len(context["older_excerpts"]) == 3
    assert context["older_excerpts"][1]["question"] == "Cobalt 原型"
    assert len(context["history"][0]["answer"]) <= 320 and context["history"][0]["answer"].endswith("除外")
    assert all(part not in str(r.model.prompts) for part in (*SOURCE, EVIDENCE["quote"]))
    assert r.store.model_history.call_count == 1 and read.call_args.args[-2:] == (SOURCE, 4)
    assert qa.search_preset_in_scope.call_args.args[3] == "Cobalt 呢？"
    assert result["evidence"][0]["quote"] == "Reference fact"


def test_old_history_yields_to_current_question_and_evidence_before_model_send():
    import json
    from types import SimpleNamespace
    from noodlekb.errors import KnowledgeError
    seen = []
    def send(messages, **kwargs):
        seen.append(json.loads(messages[-1]["content"]))
        return SimpleNamespace(payload={}, usage={})
    config = SimpleNamespace(input_token_limit=3200)
    client = qa.AnswerClientModel(SimpleNamespace(config=config, generate=send))
    data = dict(question="现在的金额？", history=[dict(answer="旧" * 1500), dict(answer="最近的条件")],
                evidence=[dict(id="A", quote="本月为42元")])
    client.invoke("answer", data, guard=lambda: None)
    assert seen == [dict(data, history=data["history"][1:])]
    with pytest.raises(KnowledgeError) as error:
        client.invoke("answer", dict(data, evidence=[dict(quote="证据" * 2000)]), guard=lambda: None)
    assert error.value.code == "CHAT_MODEL_INPUT_BUDGET" and len(seen) == 1


def test_reasoning_and_final_answer_share_the_configured_comparison_budget():
    import json
    from types import SimpleNamespace
    from noodlekb.errors import KnowledgeError
    seen = []
    def send(messages, **options):
        seen.append((json.loads(messages[-1]["content"]), options))
        return SimpleNamespace(payload={}, usage={})
    client = qa.AnswerClientModel(SimpleNamespace(
        config=SimpleNamespace(input_token_limit=8000, max_output_tokens=1200),
        supports_review_reasoning=True, review_output_limit=4096, generate=send))
    data = dict(question="哪个更远？", retrieval_mode="enhanced",
                history=[dict(answer="旧" * 1250)], evidence=[dict(id="E1", quote="4 和 5")])
    client.invoke("answer", data, guard=lambda: None)
    client.invoke("answer", dict(data, retrieval_mode="fast"), guard=lambda: None)
    assert seen[0][0] == dict(data, history=[])
    assert seen[0][1]["review_reasoning"] and "output_limit" not in seen[0][1]
    assert seen[1][0]["history"] == data["history"] and "review_reasoning" not in seen[1][1]
    with pytest.raises(KnowledgeError) as error:
        client.invoke("answer", dict(data, evidence=[dict(quote="5" * 4100)]), guard=lambda: None)
    assert error.value.code == "CHAT_MODEL_INPUT_BUDGET" and len(seen) == 2


def test_compressed_out_anchor_cannot_be_guessed():
    import json
    from types import SimpleNamespace
    from noodlekb.errors import KnowledgeError
    old = dict(action="search_knowledge", mode="enhanced", anchor=1)
    latest = dict(old, anchor=2)
    def send(messages, **kwargs):
        wire = json.loads(messages[-1]["content"])
        assert wire["allowed_outputs"] == [latest]
        assert wire["context"]["history"] == [{"anchor": 2}]
        return SimpleNamespace(payload=old, usage={})
    client = qa.AnswerClientModel(SimpleNamespace(config=SimpleNamespace(input_token_limit=3800), generate=send))
    with pytest.raises(KnowledgeError) as error:
        client.invoke("agent_step", dict(context=dict(older_excerpts=[dict(answer="旧" * 1600, anchor=1)],
                                                      history=[dict(anchor=2)]),
                                         allowed_outputs=[old, latest]), guard=lambda: None)
    assert error.value.code == "CHAT_MODEL_CONTRACT"
