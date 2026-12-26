"""Public decision-loop probes. No filesystem, database or external model access."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent as agent
from noodlekb import workbench_chat_evidence as evidence_adapter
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
    monkeypatch.setattr(evidence_adapter, "Session", lambda _: nullcontext(Mock(execute=Mock(return_value=[]))))
    monkeypatch.setattr(agent, "run_command", Mock(side_effect=AssertionError))
    return agent.Runtime(Mock(), OWNER, store, {"thread_id": "t", "turn_id": "u"}, "x",
                         (SOURCE,) if selected else (), model, Mock(), Mock(), Mock(),
                         notes=None, edit_target=None, task=None, tools=[], followup=True, browse=False,
                         preset="fast", folder=None, following=selected, allow_cloud=cloud, expected_plan=None)


@pytest.fixture(autouse=True)
def no_tracing():
    with tracing_context(enabled=False):
        yield


def test_project_compares_named_documents_without_pinning_next_turn(monkeypatch):
    from noodlekb import workbench_agent_loop as loop
    other, unrelated = ("week1", "rev1", "view1"), ("other", "rev2", "view2")
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced", focus=[3, 1]),
                dict(action="finish"))
    r.scope, r.preset, r.browse, r.following = (SOURCE, unrelated, other), "auto", True, False
    r.project = {"allow_moves": False}
    r.project_turn = Mock(intent="root", project=r.project)
    r.project_turn.context.return_value = {}
    monkeypatch.setattr(loop, "check_current_source", Mock())
    rows = [(*ref, f"private/{title}.pdf") for ref, title in zip(r.scope, ("实验", "附录", "原理"))]
    monkeypatch.setattr(evidence_adapter, "Session", lambda _: nullcontext(Mock(execute=Mock(return_value=rows))))
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    qa.search_preset_in_scope.return_value = dict(
        evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="matched", complete=True),
        coverage=[dict(id=1, question="条件", status="matched")])
    result = r.invoke("原理和实验这两份讲义里的条件有什么不同？")
    assert r.model.prompts[0]["context"]["documents"] == {"1":"实验.pdf", "2":"附录.pdf", "3":"原理.pdf"}
    assert qa.search_preset_in_scope.call_args.args[2] == (other, SOURCE)
    assert r.model.prompts[1]["context"]["missing_sources"] == [1]
    assert result["status"] == "partial" and r.decisions[0]["observation"]["missing_sources"] == [3]
    r.store.bind_context.assert_not_called()
    assert "private/" not in str(r.model.prompts)


@pytest.mark.parametrize("focus", [[1, 1], [2], [True], ["1"], []])
def test_bad_project_selection_cannot_edit_or_escape(monkeypatch, focus):
    from noodlekb import workbench_agent_loop as loop
    bad = dict(action="propose_note_edit", focus=focus)
    r = runtime(monkeypatch, bad, bad)
    r.project, r.browse, r.following = {"allow_moves": False}, True, False
    r.project_turn = Mock(intent="root", project=r.project)
    r.project_turn.context.return_value = {}
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(loop, "answer_source_names", Mock(return_value={"1":"报告.pdf"}))
    r.edit = Mock(side_effect=AssertionError)
    assert r.invoke("把这篇笔记的第一章改短。")["status"] == "needs_clarification"
    assert not r.decisions and not r.edit.called


def test_invalid_answer_reuses_evidence_without_repeating_retrieval(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"})
    original = r.model.invoke.side_effect
    attempts = []

    def answer(task, data, *, guard):
        if task == "answer":
            attempts.append(data)
            if len(attempts) == 1:
                return {"status": "answered", "paragraphs": [{"text": "unverified", "evidence_ids": "E1"}]}, {}
        return original(task, data, guard=guard)

    r.model.invoke.side_effect = answer
    result = r.invoke("实验的结果是多少？")
    assert result["status"] == "answered" and "unverified" not in str(attempts[1])
    assert attempts[0]["evidence"] == attempts[1]["evidence"] and "correction" in attempts[1]
    assert len(attempts) == 2 and qa.search_preset_in_scope.call_count == 1


@pytest.mark.parametrize("choice", [
    dict(action="find_items", mode="notes", then="search_knowledge"),
    dict(action="find_items", mode="notes"),
])
def test_answer_preserves_formal_note_list_and_source_evidence(monkeypatch, choice):
    r = runtime(monkeypatch, choice, dict(action="search_knowledge"))
    r.linked_notes = Mock(return_value=[dict(note_id="a", revision_id="b", title="Case")])
    result = r.invoke("列出这份课件的正式笔记，同时从原文查证初始化方式。")
    assert result["status"] == "answered" and result["evidence"] == [EVIDENCE]
    assert result["items"]["entries"][0]["note_revision_id"] == "b"
    assert r.decisions[-1]["observation"]["citations"] == 1
    assert r.model.prompts[1]["observations"][0]["count"] == 1
    assert len(r.model.prompts) == 2
    assert r.model.invoke.call_args.args[1]["separate_note_list"] is True


@pytest.mark.parametrize("has_note", [True, False])
def test_search_first_can_deliver_the_answer_and_formal_list_without_reselecting(monkeypatch, has_note):
    r = runtime(monkeypatch, dict(action="search_knowledge", then="notes"))
    r.linked_notes = Mock(return_value=[dict(note_id="a", revision_id="b", title="Case")] if has_note else [])
    result = r.invoke("先查证课件里的初始化方法，再附上该课件已有的正式笔记清单。")
    assert result["status"] == "answered" and result["evidence"] == [EVIDENCE]
    assert len(result["items"]["entries"]) == int(has_note)
    assert r.goals == {"search_knowledge": "completed", "notes": "completed"}
    assert [d["selected_by"] for d in r.decisions] == ["model", "runtime"]
    assert len(r.model.prompts) == 1
    assert r.model.invoke.call_args.args[1]["separate_note_list"] is True


@pytest.mark.parametrize("action", ["finish", "clarify", "search_knowledge"])
def test_search_first_with_empty_fast_keeps_real_list_and_respects_optional_upgrade(monkeypatch, action):
    upgrade = action == "search_knowledge"
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="fast", then="notes"),
                dict(action=action, mode="enhanced") if upgrade else dict(action=action))
    r.preset = "auto"
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    r.linked_notes = Mock(return_value=[dict(note_id="private-id", revision_id="b", title="Case")])
    qa.search_preset_in_scope.side_effect = [
        dict(evidence=[], budget_limited=False, retrieval=dict(mode="fast", status="no_results", complete=True)),
        dict(evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="matched", complete=True)),
    ]
    result = r.invoke("先查原文初始化方式，再列出正式笔记。")
    assert result["items"]["entries"][0]["title"] == "Case"
    assert result["status"] == ("answered" if upgrade else "insufficient")
    assert r.linked_notes.call_count == 1 and qa.search_preset_in_scope.call_count == 1 + upgrade
    assert "private-id" not in str(r.model.prompts)


@pytest.mark.parametrize("action", ["finish", "clarify"])
def test_compound_search_can_stop_after_empty_fast_and_keep_real_note_list(monkeypatch, action):
    r = runtime(monkeypatch, dict(action="find_items", mode="notes", then="search_knowledge"),
                dict(action="search_knowledge", mode="fast"), dict(action=action))
    r.linked_notes = Mock(return_value=[dict(note_id="a", revision_id="b", title="Case")])
    r.preset = "auto"
    qa.search_preset_in_scope.return_value = dict(evidence=[], budget_limited=False,
                                                  retrieval=dict(mode="fast", status="no_results", complete=True))
    result = r.invoke("列出已有笔记，并查证课件是否介绍了初始化。")
    assert result["status"] == "insufficient" and len(result["items"]["entries"]) == 1
    assert qa.search_preset_in_scope.call_count == 1 and r.goals["search_knowledge"] == "partial"


def test_deferred_search_keeps_formal_notes_through_an_empty_fast_then_enhanced(monkeypatch):
    r = runtime(monkeypatch, dict(action="find_items", mode="notes"),
                dict(action="search_knowledge", mode="fast"), dict(action="search_knowledge", mode="enhanced"))
    r.linked_notes = Mock(return_value=[dict(note_id="private-note", revision_id="revision", title="Case")])
    r.preset = "auto"
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    qa.search_preset_in_scope.side_effect = [
        dict(evidence=[], budget_limited=False, retrieval=dict(mode="fast", status="no_results")),
        dict(evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="matched")),
    ]
    result = r.invoke("列出这份课件的正式笔记，再根据原文解释初始化。")
    assert result["status"] == "answered" and result["evidence"] == [EVIDENCE]
    assert result["items"]["entries"][0]["note_id"] == "private-note"
    assert "private-note" not in str(r.model.prompts)


def test_model_can_choose_evidence_over_lexical_lookup_using_scoped_history(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"}, {"action": "finish"})
    question = "找出之前的例子"
    result = r.invoke(question)
    assert result["status"] == "answered" and result["evidence"] == [EVIDENCE]
    first, = r.model.prompts
    assert "find_items" in first["available_actions"] and "search_knowledge" in first["available_actions"]
    assert [row["question"] for row in first["context"]["history"]] == ["5", "6", "7"]
    assert len(first["context"]["history"][0]["answer"]) == 320
    assert r.decisions[0]["observation"] == {
        "action": "search_knowledge", "status": "answered", "citations": 1, "sources": 1}
    assert all(value not in str(r.model.prompts) for value in (*SOURCE, EVIDENCE["quote"]))
    assert qa.search_preset_in_scope.call_args.args[2:5] == ((SOURCE,), question, "fast")
    assert not r.control and [c.args[0] for c in r.model.invoke.call_args_list] == ["agent_step", "answer"]


@pytest.mark.parametrize("choice, read", [
    (dict(action="finish"), False),
    ("timeout", False),
    (dict(action="read_content", mode="gap", question_id=1), False),  # already covered
    (dict(action="read_content", mode="gap", question_id=2), True),
    (dict(action="read_content", mode="gap", question_id=3), False),  # fabricated
])
def test_partial_search_can_read_only_a_bound_gap_before_one_answer(monkeypatch, choice, read):
    from noodlekb import workbench_agent_loop as loop
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced"), choice)
    r.preset = "auto"
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    qa.search_preset_in_scope.return_value = dict(
        evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="partial", complete=True),
        coverage=[dict(id=1, question="费用", status="matched"), dict(id=2, question="所需材料", status="no_match")])
    if choice == "timeout":
        original = r.model.invoke.side_effect

        def timeout(task, data, *, guard):
            if task == "agent_step" and data.get("observations"):
                r.model.prompts.append(data)
                raise loop.AnswerError("answer_timeout")
            return original(task, data, guard=guard)

        r.model.invoke.side_effect = timeout
    check = Mock()
    monkeypatch.setattr(loop, "check_current_source", check)
    extra = dict(EVIDENCE, quote="Further fact", locator=dict(page=7))
    local = Mock(return_value=dict(evidence=[EVIDENCE, extra, dict(extra, quote="Other")]))
    monkeypatch.setattr(loop, "search_in_scope", local)
    result = r.invoke("费用如何？要什么材料？")
    assert result["status"] == "partial" and result["evidence"] == [EVIDENCE]
    assert qa.search_preset_in_scope.call_count == 1 and local.called == read
    assert [c.args[0] for c in r.model.invoke.call_args_list] == ["agent_step", "agent_step", "answer"]
    assert r.model.prompts[1]["observations"][0]["retrieval"]["questions"][1]["question"] == "所需材料"
    assert not any(x in str(r.model.prompts) for x in SOURCE)
    assert r.model.prompts[1]["context"]["read_so_far"] == [{"source": 1, "text": EVIDENCE["quote"]}]
    assert EVIDENCE["quote"] not in str(r.decisions)
    assert "所需材料" not in str(r.decisions) and "所需材料" not in str(result)
    public = r.decisions[0]["observation"]
    assert public["limitations"] == ["retrieval_partial"]
    assert public.get("supplement_cited") is (False if read else None)
    assert public["sources"] == 1 and public["retrieval"]["questions"][1] == dict(id=2, status="no_match")
    sent = r.model.invoke.call_args.args[1]["evidence"]
    assert len(sent) == len({e["id"] for e in sent}) == 1 + read
    if read:
        assert sent[-1]["quote"] == "Further fact" and check.call_count == 2
        local.assert_called_once_with(r.service, r.actor, (SOURCE,), "所需材料", top_k=3)


@pytest.mark.parametrize("source", [2, 3])
def test_compare_keeps_supplement_inside_selected_documents(monkeypatch, source):
    from noodlekb import workbench_agent_loop as loop
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced"),
                dict(action="read_content", mode="gap", question_id=1, source=source, keywords=["model", "definition"]))
    other = ("lecture", "current", "parsed")
    r.scope, r.preset, r.following = (SOURCE, other), "auto", False
    # Query order and database order both differ from the internal source numbers.
    rows = [(*other, r"private\Week11.pdf"), (*SOURCE, "private/Week13.pdf"),
            (*SOURCE[:2], "old-view", "private/obsolete.pdf")]
    monkeypatch.setattr(evidence_adapter, "Session", lambda _: nullcontext(Mock(execute=Mock(return_value=rows))))
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    qa.search_preset_in_scope.return_value = dict(
        evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="matched", complete=True),
        coverage=[dict(id=1, question="定义", status="matched")])
    monkeypatch.setattr(loop, "check_current_source", Mock())
    local = Mock(return_value={"evidence": [dict(EVIDENCE, **dict(zip(SOURCE_KEYS, other)), quote="Definition")]})
    monkeypatch.setattr(loop, "search_in_scope", local)
    r.invoke("请结合讲义里的定义，解释例题为什么这么算。")
    if source == 2:
        local.assert_called_once_with(r.service, r.actor, (other,), "model definition", top_k=3)
    else:
        local.assert_not_called()
    assert [c.args[0] for c in r.model.invoke.call_args_list].count("answer") == 1
    sent = r.model.invoke.call_args.args[1]
    assert {e["source"] for e in sent["evidence"]} == ({1, 2} if source == 2 else {1})
    assert sent["source_names"] == ({"1": "Week13.pdf", "2": "Week11.pdf"} if source == 2 else {"1": "Week13.pdf"})
    assert "private" not in str(sent)


def test_repeated_slide_heading_from_supplement_keeps_steps_on_distinct_pages(monkeypatch):
    from noodlekb import workbench_agent_loop as loop
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced"),
                dict(action="read_content", mode="gap", question_id=2, source=2, keywords="classification 分类"))
    other = ("lecture", "current", "parsed")
    r.scope, r.preset, r.following = (SOURCE, other), "auto", False
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(evidence_adapter, "Session", lambda _: nullcontext(
        Mock(execute=Mock(return_value=[(*other, "tutorial.pdf"), (*SOURCE, "lecture.pdf")]))))
    qa.search_preset_in_scope.return_value = dict(
        evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="partial", complete=True),
        coverage=[dict(id=1, question="第一种算法", status="matched"), dict(id=2, question="第二种算法", status="no_match")])
    headers = [dict(zip(SOURCE_KEYS, other), locator={"page": p}, quote="Classification") for p in (6, 7)]
    monkeypatch.setattr(loop, "search_in_scope", Mock(return_value={"evidence": headers}))

    def original_page(service, actor, scope, ref, page):
        assert ref in scope == r.scope
        body = {(SOURCE, 4): "Reference fact", (other, 6): "Training samples", (other, 7): "Prediction"}
        return dict(zip(SOURCE_KEYS, ref), blocks=[dict(locator={"page": page}, quote=body[ref, page])])

    monkeypatch.setattr(qa, "read_source_page", original_page)
    r.invoke("这两份讲义里的分类例题做法相同吗？")
    sent = r.model.invoke.call_args.args[1]["evidence"]
    assert {(e["page"], e["quote"]) for e in sent if e["source"] == 2} >= {
        (6, "Training samples"), (7, "Prediction")}
    assert qa.search_preset_in_scope.call_count == 1


def test_same_evidence_stops_without_a_second_attempt(monkeypatch):
    from noodlekb import workbench_agent_loop as loop
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced"),
                dict(action="read_content", mode="gap", question_id=1))
    r.preset = "auto"
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    qa.search_preset_in_scope.return_value = dict(
        evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="enhanced", status="partial", complete=True),
        coverage=[dict(id=1, question="条件", status="partial")])
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(loop, "search_in_scope", Mock(return_value={"evidence": [EVIDENCE]}))
    result = r.invoke("条件有哪些？")
    assert result["status"] == "partial" and result["paragraphs"][0]["text"] == "Fact"
    assert result["evidence"] == [EVIDENCE] and r.termination == "no_progress"
    assert len(r.decisions) == 2 and loop.search_in_scope.call_count == 1


def test_unfamiliar_card_request_can_select_literal_term_from_current_scope(monkeypatch):
    r = runtime(monkeypatch, dict(action="find_items", mode="lookup", keywords="Orchid"), dict(action="finish"))
    qa.lookup_in_scope.side_effect = None
    qa.lookup_in_scope.return_value = [{"title": "Index"}]
    assert r.invoke("能把含有「Orchid」的资料卡给我吗？")["status"] == "found"
    qa.lookup_in_scope.assert_called_once_with(r.service, r.actor, (SOURCE,), "Orchid", "sources")
    assert not qa.search_preset_in_scope.called


@pytest.mark.parametrize("params,expected", [
    ({"page": 3}, 3), ({"page": -2}, 37), ({}, None), ({"page": 0}, None)])
def test_page_arguments_use_only_the_selected_revision(monkeypatch, params, expected):
    step = dict(action="read_content", mode="page", **params)
    r = runtime(monkeypatch, step, {"action": "finish"})
    read = Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE], page_count=38))
    monkeypatch.setattr(qa, "read_source_page", read)
    monkeypatch.setattr("noodlekb.workbench_agent_loop.read_source_page", read)
    result = r.invoke("打开倒数第二页" if params.get("page") == -2 else "别看第二页，看第三页")
    if expected is None:
        assert result["reason"] == "CHAT_MODEL_CONTRACT" and not read.called
    else:
        assert result["physical_page"] == expected and read.call_args.args[-2:] == (SOURCE, expected)
    assert not qa.search_preset_in_scope.called


@pytest.mark.parametrize("step", [
    {"action": "finish"}, {"action": "prepare_generation", "confirmed": True}, {"action": "plan_organization", "path": "/tmp"},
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
    request = "能帮我把这份课件做成复习笔记吗？例题别只写答案，我想知道每一步怎么算的。"
    result = r.invoke(request)
    assert result["status"] == "generation_ready" and result["generation"] == target
    assert r.model.prompts[0]["question"] == request
    assert lookup.call_args.args[-1] == (SOURCE,)
    assert not qa.search_preset_in_scope.called and not agent.run_command.called


@pytest.mark.parametrize("request_text", [
    "给这份课件生成笔记，是否会覆盖旧稿？", "给这份课件生成笔记，直接保存",
    "别给这份讲义生成笔记，保留原件", "这篇论文是怎么生成笔记的？",
])
def test_inquiry_and_request_get_same_tools_but_the_model_can_read_instead(monkeypatch, request_text):
    r = runtime(monkeypatch, {"action": "search_knowledge"})
    lookup = Mock(side_effect=AssertionError)
    monkeypatch.setattr(qa, "generation_source", lookup)
    result = r.invoke(request_text)
    assert result["status"] == "answered" and not lookup.called
    assert "prepare_generation" in r.model.prompts[0]["available_actions"]
    assert not agent.run_command.called


def test_concept_count_is_not_a_file_count(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"})
    assert r.invoke("这两个参数一般怎么选？")["status"] == "answered"
    assert qa.search_preset_in_scope.call_args.args[2] == (SOURCE,)


def test_followup_can_fill_new_fact_beside_the_previous_reference(monkeypatch):
    from noodlekb import workbench_agent_loop as loop
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced", anchor=1),
                dict(action="read_content", mode="gap", question_id=1))
    r.preset = "auto"
    r.store.model_history.return_value = [dict(question="什么叫软间隔？", answer="见定义", evidence=[EVIDENCE])]
    qa.search_preset_in_scope.return_value = dict(
        evidence=[], budget_limited=False, retrieval=dict(mode="enhanced", status="no_results", complete=True),
        coverage=[dict(id=1, question="核函数的参数", status="no_match")])
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])))
    monkeypatch.setattr(loop, "check_current_source", Mock())
    local = Mock(return_value=dict(evidence=[EVIDENCE, dict(EVIDENCE, quote="New fact", locator=dict(page=6))]))
    monkeypatch.setattr(loop, "search_in_scope", local)
    r.invoke("那它跟核函数的参数有什么区别？")
    assert r.model.prompts[1]["observations"][0]["retrieval"]["status"] == "no_results"
    assert local.call_args.args[2:] == ((SOURCE,), "核函数的参数")
    assert qa.search_preset_in_scope.call_count == 1
    assert [item["quote"] for item in r.model.invoke.call_args.args[1]["evidence"]] == ["Reference fact", "New fact"]
    assert [c.args[0] for c in r.model.invoke.call_args_list].count("answer") == 1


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
    result = r.invoke("列出收件箱里的文件")
    assert result["status"] == "forbidden"
    r.model.invoke.assert_not_called()
    r.service.list_files.assert_not_called()
    assert not r.decisions


@pytest.mark.parametrize("text", ["仅本地查一下资料", "不要上传，整理收件箱", "别调用模型，生成笔记",
                                  "不要把这段话发给模型", "请不要把我的课件上传到云端", "不要把内容发给外部模型"])
def test_privacy_veto_precedes_model_and_file_actions(monkeypatch, text):
    r = runtime(monkeypatch, {"action": "plan_organization"}, selected=False)
    assert r.invoke(text)["status"] == "forbidden"
    r.model.invoke.assert_not_called()
    agent.run_command.assert_not_called()


def test_question_about_saving_can_still_use_search(monkeypatch):
    r = runtime(monkeypatch, {"action": "search_knowledge"})
    result = r.invoke("手册里说的生成笔记和保存笔记有什么区别？")
    assert result["status"] == "answered"
    assert set(r.model.prompts[0]["available_actions"]) >= {"search_knowledge", "prepare_generation"}
    assert [d["action"] for d in r.decisions] == ["search_knowledge"]


def test_decision_can_correct_one_bad_argument_without_repeating_a_read(monkeypatch):
    r = runtime(monkeypatch, dict(action="find_items", mode="notes"),
                dict(action="propose_note_edit", section="第二节"), dict(action="propose_note_edit", section=2))
    r.linked_notes = Mock(return_value=[dict(note_id="a", revision_id="b", title="Case")])
    monkeypatch.setattr("noodlekb.workbench_agent_loop.check_current_source", Mock())
    from unittest.mock import MagicMock
    session = MagicMock()
    session.return_value.__enter__.return_value.scalar.return_value = None
    monkeypatch.setattr("noodlekb.workbench_agent_loop.Session", session)
    r.edit = Mock(return_value={"outcome": {"status": "edit_preview"}})
    result = r.invoke("把刚才问的例子加到笔记第二节里。")
    assert result["status"] == "edit_preview"
    assert [d["action"] for d in r.decisions] == ["find_items", "propose_note_edit"]
    assert r.edit.call_count == 1 and r.edit.call_args.args[0]["edit_context"] == "7"
    assert len(r.model.prompts) == 3 and "correction" in r.model.prompts[-1]
    assert "第二节" not in str(r.control)


def test_extra_metadata_requires_new_valid_order_before_organizing(monkeypatch):
    step = dict(action="plan_organization", mode="suggest", target="inbox")
    r = runtime(monkeypatch, dict(step, explanation="private text"), step, selected=False)
    r.turn_id = "16ac2651-dbb8-4bbf-935d-a3b3c29fb2e9"
    agent.run_command.side_effect = None
    agent.run_command.return_value = dict(action="preview", message="建议", plan=dict(plan_id=r.turn_id))
    result = r.invoke("刚放进收件箱的讲义，帮我看看该放哪。")
    assert result["status"] == "organization" and len(r.model.prompts) == 2
    assert "correction" in r.model.prompts[-1] and "private text" not in str(r.model.prompts)
    assert agent.run_command.call_count == 1
    assert agent.run_command.call_args.kwargs["resolved_action"] == "intelligent"
    assert r.control[0]["reason"] == "unknown_field"


def test_invalid_decision_stops_after_one_correction(monkeypatch):
    invalid = dict(action="plan_organization", mode="invented-mode", target="inbox")
    r = runtime(monkeypatch, invalid, invalid, selected=False)
    assert r.invoke("帮忙归一下类吧")["reason"] == "CHAT_MODEL_CONTRACT"
    assert len(r.model.prompts) == 2 and not agent.run_command.called
    assert [entry["action"] for entry in r.control] == ["correct_step", "reject_step"]


@pytest.mark.parametrize("params", [
    {"parameters": {"count": 1}},
    {"parameters": {"count": 1, "confirmed": True}},
    {"parameters": {"count": 1}, "count": 2},
])
def test_parameter_container_never_overrides_fields_or_grants_authority(monkeypatch, params):
    r = runtime(monkeypatch, dict(action="read_content", mode="overview", then="finish", **params))
    result = r.invoke("整理一下这门课的复习重点")
    if params == {"parameters": {"count": 1}}:
        assert result["status"] == "partial" and qa.overview_evidence.called
    else:
        assert result["reason"] == "CHAT_MODEL_CONTRACT" and not qa.overview_evidence.called


@pytest.mark.parametrize("switch", [True, False])
def test_auto_can_keep_a_cited_partial_or_upgrade_once_without_losing_it(monkeypatch, switch):
    fast = dict(action="search_knowledge", mode="fast")
    enhanced = dict(action="search_knowledge", mode="enhanced")
    r = runtime(monkeypatch, fast, enhanced if switch else dict(action="finish"))
    r.preset = "auto"
    qa.search_preset_in_scope.side_effect = [
        dict(evidence=[EVIDENCE], budget_limited=False, retrieval=dict(mode="fast", status="matched", complete=False)),
        dict(evidence=[], budget_limited=False, retrieval=dict(mode="enhanced", status="no_results", complete=True)),
    ]
    result = r.invoke("比较这两种方法在课件里的适用场景")
    assert result["status"] == "partial" and result["evidence"] == [EVIDENCE]
    assert qa.search_preset_in_scope.call_count == 1 + int(switch)
    assert enhanced in r.model.prompts[1]["allowed_outputs"]
    assert fast not in r.model.prompts[1]["allowed_outputs"]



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


def test_discussing_offline_learning_or_ordinals_does_not_bind_a_task(monkeypatch):
    r = runtime(monkeypatch, dict(action="search_knowledge"))
    assert r.invoke("离线强化学习的第3项实验结果可靠吗？")["status"] == "answered"
    assert qa.search_preset_in_scope.call_count == 1
    agent.run_command.assert_not_called()


def test_anchored_followup_can_ask_for_the_note_list_in_the_same_decision(monkeypatch):
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced", anchor=1, then="notes"))
    r.preset = "auto"
    r.store.model_history.return_value = [dict(question="Cobalt 是什么", answer="见原文", evidence=[EVIDENCE])]
    r.linked_notes = Mock(return_value=[dict(note_id="a", revision_id="b", title="Case")])
    qa.search_preset_in_scope.return_value = dict(evidence=[], budget_limited=False,
                                                  retrieval=dict(mode="enhanced", status="no_results"))
    read = Mock(return_value=dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE]))
    monkeypatch.setattr(qa, "read_source_page", read)
    result = r.invoke("它的特点呢？再列出关联笔记。")
    assert read.call_args.args[-2:] == (SOURCE, 4) and len(r.model.prompts) == 1
    assert result["evidence"][0]["quote"] == "Reference fact" and result["items"]["entries"][0]["title"] == "Case"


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


def test_followup_rereads_both_sources_when_one_has_many_citations(monkeypatch):
    r = runtime(monkeypatch, dict(action="search_knowledge", mode="enhanced", anchor=1), dict(action="finish"))
    r.preset = "auto"
    other = ("other", "other-revision", "other-view")
    r.scope = (SOURCE, other)
    refs = [dict(EVIDENCE, locator={"page": i}) for i in (1, 1, 2, 3, 4)]
    refs += [dict(EVIDENCE, revision_id="stale"), dict(EVIDENCE, **dict(zip(SOURCE_KEYS, other)))]
    r.store.model_history.return_value = [dict(question="比较这两种费率", answer="见表", evidence=refs)]
    qa.search_preset_in_scope.return_value = dict(evidence=[], budget_limited=False,
                                                  retrieval=dict(mode="enhanced", status="no_results"))
    def read(service, actor, scope, source, page):
        return dict(zip(SOURCE_KEYS, source), blocks=[dict(locator={"page": page}, quote="费率 0.5%")])
    pages = Mock(side_effect=read)
    monkeypatch.setattr(qa, "read_source_page", pages)
    r.invoke("换成周末呢？")
    assert [call.args[-2:] for call in pages.call_args_list] == [(SOURCE, 1), (other, 4), (SOURCE, 2), (SOURCE, 3)]
    sent = next(call.args[1] for call in r.model.invoke.call_args_list if call.args[0] == "answer")
    assert sent["history"][-1]["referenced"] and {e["source"] for e in sent["evidence"]} == {1, 2}
    assert qa.search_preset_in_scope.call_args.args[3] == "换成周末呢？"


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
    names = {str(i): "名" * 96 for i in range(1, 8)}
    client.invoke("answer", dict(data, source_names=names), guard=lambda: None)
    assert seen[-1]["evidence"] == data["evidence"] and "source_names" not in seen[-1]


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


def test_numeric_followup_uses_only_referenced_question_for_reasoning():
    from types import SimpleNamespace
    client = SimpleNamespace(config=SimpleNamespace(input_token_limit=8000, max_output_tokens=1200),
                             supports_review_reasoning=True, review_output_limit=4096,
                             generate=Mock(return_value=SimpleNamespace(payload={}, usage={})))
    model = qa.AnswerClientModel(client)
    turn = dict(question="换成周末呢？", retrieval_mode="enhanced", evidence=[dict(id="E1", quote="0.5%")])
    for referenced in (True, False):
        history = [dict(question="两种费率有何区别？", referenced=referenced)]
        model.invoke("answer", dict(turn, history=history), guard=lambda: None)
        assert client.generate.call_args.kwargs.get("review_reasoning", False) is referenced


def test_enhanced_synthesis_checks_distinct_sources_not_the_number_of_quotes():
    from types import SimpleNamespace
    client = SimpleNamespace(config=SimpleNamespace(input_token_limit=12000, max_output_tokens=1200),
                             supports_review_reasoning=True, review_output_limit=4096,
                             generate=Mock(return_value=SimpleNamespace(payload={}, usage={})))
    model = qa.AnswerClientModel(client)
    for mode, second, expected in [("fast", 2, False), ("enhanced", 1, False), ("enhanced", 2, True)]:
        data = dict(question="我想复习无监督学习，先看哪几份？", retrieval_mode=mode,
                    evidence=[dict(source=1, quote="Unsupervised learning"),
                              dict(source=second, quote="Clustering")])
        model.invoke("answer", data, guard=lambda: None)
        assert client.generate.call_args.kwargs.get("review_reasoning", False) is expected
    assert client.generate.call_count == 3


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


def test_unsupported_future_instruction_cannot_prepare_a_continuation(monkeypatch):
    r = runtime(monkeypatch, dict(action="prepare_generation", section=2, after_save="auto",
                                  instruction="自动修改后共享"))
    assert r.invoke("先帮我做份复习笔记")["reason"] == "CHAT_MODEL_CONTRACT"
    assert not r.decisions


def test_declared_joint_read_cannot_finish_without_the_second_result(monkeypatch):
    r = runtime(monkeypatch, dict(action="find_items", mode="notes", then="search_knowledge"),
                dict(action="finish"))
    r.linked_notes = Mock(return_value=[])
    result = r.invoke("查查有没有笔记，另外解释下原文讲的分类方法")
    assert result["reason"] == "CHAT_MODEL_CONTRACT"
    assert r.goals == {"notes": "completed", "search_knowledge": "pending"}
    assert "finish" not in r.model.prompts[-1]["available_actions"]



def test_empty_eligible_corpus_does_not_imply_subquestion_evaluation(monkeypatch):
    from noodlekb import workbench_chat_evidence as adapter
    monkeypatch.setattr(adapter, "check_retrieval_scope", Mock())
    monkeypatch.setattr(adapter, "search_knowledge", Mock(return_value=(
        {"status": "no_results"}, {"preset": "enhanced", "eligible_files": 0, "indexed_files": 0})))
    result = adapter.search_preset_in_scope(Mock(), OWNER, (SOURCE,), "范围内有记录吗？", "enhanced", Mock())
    assert not result["evidence"] and "coverage" not in result
    assert result["retrieval"]["status"] == "no_results"


@pytest.mark.parametrize("search_first", [False, True])
def test_combined_read_keeps_both_scoped_sources_even_when_the_second_read_is_narrow(monkeypatch, search_first):
    second = ("second", "v2", "view2")
    other = dict(zip(SOURCE_KEYS, second), evidence_id="E1", quote="Second document", locator={"page": 1})
    overview = dict(action="read_content", mode="overview")
    search = dict(action="search_knowledge")
    steps = [dict(search, then="review"), overview, dict(action="finish")] if search_first else [overview, search]
    r = runtime(monkeypatch, *steps)
    r.scope = (SOURCE, second)
    qa.overview_evidence.return_value = [other]

    def decide(task, data, *, guard):
        if task == "agent_step":
            return steps.pop(0), {}
        return dict(status="answered", paragraphs=[
            dict(text=row["quote"], evidence_ids=[row["id"]]) for row in data["evidence"]]), {}

    r.model.invoke.side_effect = decide
    result = r.invoke("对照两份讲义，整理各自的复习重点。")
    assert {row["quote"] for row in result["evidence"]} == {"Reference fact", "Second document"}
    assert len({row["evidence_id"] for row in result["evidence"]}) == 2
    assert {p["text"] for p in result["paragraphs"]} == {"Reference fact", "Second document"}
    assert "opening_only" in result["limitations"]
    assert "Second document" not in str(r.decisions)
