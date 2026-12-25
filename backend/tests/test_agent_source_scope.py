"""Version-pinned sources through the model loop with scripted tool choices."""
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent as agent, workbench_chat_graph as qa
from noodlekb.access import OWNER
from noodlekb.workbench_chat_evidence import SOURCE_KEYS


A = ("a", "r1", "v1")
B = ("b", "r2", "v2")


@pytest.fixture
def chat(monkeypatch):
    """The last successful plan only contains A. The reader now shows B."""
    plan_id = str(uuid4())
    item = dict(zip(SOURCE_KEYS, A), operation={"state": "COMPLETED"},
                from_path="00_inbox/A.pdf", to_path="sources/courses/A.pdf")
    store, model, service = Mock(), Mock(), MagicMock()
    store.last_plan.return_value = (plan_id, (A,))
    store.last_focus.return_value = (A,)
    store.model_history.return_value = []
    plan = {"plan_id": plan_id, "items": [item], "rejected": False}
    monkeypatch.setattr(agent, "get_plan", lambda *args: plan)
    monkeypatch.setattr("noodlekb.workbench_agent_execution.get_plan", lambda *args: plan)
    monkeypatch.setattr(agent, "check_current_source", Mock())
    monkeypatch.setattr(agent, "run_command", Mock(return_value={"action": "preview", "message": "preview", "plan": plan}))

    def excerpts(service, actor, scope, *args):
        return [dict(zip(SOURCE_KEYS, ref), evidence_id=f"S{i}", quote=ref[0], locator={"page": 1})
                for i, ref in enumerate(scope, 1)]

    model.supports_agent_step = True
    def answer(task, data, *, guard):
        if task == "agent_step":
            return next(model.choices), {}
        assert task == "answer"
        return {"status": "answered", "paragraphs": [
            {"text": "overview", "evidence_ids": [e["id"] for e in data["evidence"]]}]}, {}

    model.invoke.side_effect = answer
    monkeypatch.setattr(qa, "overview_evidence", excerpts)
    monkeypatch.setattr(qa, "search_in_scope", lambda s, a, refs, q: {
        "evidence": excerpts(s, a, refs), "budget_limited": False})
    monkeypatch.setattr(qa, "generation_source", lambda s, a, refs: {"source": dict(zip(SOURCE_KEYS, refs[0]))})

    def run(text, scope=(B,), *, following=False, folder=None, steps=None):
        model.choices = iter(steps if steps is not None else [overview])
        runtime = agent.Runtime(service, OWNER, store, {"turn_id": str(uuid4()), "thread_id": "t"}, "e",
                                scope, model, Mock(), Mock(), Mock(), notes=None, edit_target=None, task=None,
                                tools=[], followup=True, browse=False, preset=None, folder=folder,
                                following=following, allow_cloud=True, expected_plan=plan_id)
        with tracing_context(enabled=False):
            return runtime.invoke(text)

    return SimpleNamespace(run=run, model=model, store=store, service=service)


overview = dict(action="read_content", mode="overview", then="finish")
prior = dict(action="get_task_status")
move = [dict(action="plan_organization")]


def test_opened_and_selected_sources_take_precedence_over_old_receipts(chat):
    result = chat.run("总结我刚才打开的这份课件", following=True)
    assert [e["file_id"] for e in result["evidence"]] == ["b"]
    assert [e["quote"] for e in chat.model.invoke.call_args.args[1]["evidence"]] == ["b"]
    result = chat.run("请分别总结这两份资料", (A, B))
    assert [e["file_id"] for e in result["evidence"]] == ["a", "b"]
    assert [e["quote"] for e in chat.model.invoke.call_args.args[1]["evidence"]] == ["a", "b"]
    related = chat.run("请分别总结这两份资料的移动学习计划", (A, B))
    assert [e["file_id"] for e in related["evidence"]] == ["a", "b"]
    chat.store.last_plan.assert_not_called()


@pytest.mark.parametrize("text", ["给我刚才打开的这份 PDF 生成笔记", "给我刚才打开的这份 PDF 整理成笔记"])
def test_generation_preview_binds_reader_not_prior_plan(chat, text):
    steps = [dict(action="prepare_generation")]
    result = chat.run(text, following=True, steps=steps)
    assert result["generation"]["source"] == dict(zip(SOURCE_KEYS, B))
    assert chat.run(text, (), steps=steps)["status"] == "needs_clarification"
    agent.run_command.assert_not_called()


def test_explicit_plan_and_implicit_followup_survive(chat):
    for query in ("分别总结刚才归位的资料", "它里面有什么？"):
        result = chat.run(query, (), steps=[prior, overview])
        assert [e["file_id"] for e in result["evidence"]] == ["a"]
    # A prior receipt cannot replace an explicit selection, even on a confident model decision.
    assert chat.run("分别总结刚才归位的资料", (B,), steps=[prior])["status"] == "needs_clarification"


def test_overview_size_and_count_mismatch_stop_before_sending(chat):
    assert chat.run("请分别总结这两份资料", (B,), steps=[dict(overview, count=2)])["reason"] == "CHAT_SELECTION_COUNT"
    six = tuple((str(i), "r", "v") for i in range(6))
    assert chat.run("请分别总结这些资料", six)["reason"] == "CHAT_OVERVIEW_LIMIT"
    assert all(c.args[0] == "agent_step" for c in chat.model.invoke.call_args_list)


def test_reader_and_list_disagree_before_organization(chat):
    db = chat.service.engine.connect.return_value.__enter__.return_value
    db.scalars.return_value = ["sources/courses/B.pdf"]
    result = chat.run("按规则整理当前目录", following=True, folder="00_inbox", steps=move)
    assert result["reason"] == "CHAT_FOLDER_AMBIGUOUS"
    agent.run_command.assert_not_called()
    chat.store.bind_context.assert_not_called()
    chat.run("按规则整理当前目录", following=True, folder="sources/courses", steps=move)
    assert agent.run_command.call_args.args[2].prefix == "sources/courses"
    chat.run("按规则整理收件箱", following=True, folder="sources/courses", steps=move)
    assert agent.run_command.call_args.args[2].prefix is None
    chat.run("按规则整理当前目录", (), folder="00_inbox", steps=move)
    assert agent.run_command.call_args.args[2].prefix == "00_inbox"


def test_weak_reference_cannot_revert_to_old_plan_after_reading_elsewhere(chat):
    chat.store.last_focus.return_value = (B,)
    for query in ("它里面有什么？", "分别介绍它们的主要内容", "这批各自说了啥"):
        assert chat.run(query, (), steps=[prior])["status"] == "needs_clarification"
    chat.store.last_plan.return_value = (chat.store.last_plan.return_value[0], (A, B))
    assert chat.run("分别介绍它们的主要内容", (), steps=[prior])["status"] == "needs_clarification"
    assert all("get_task_status" not in call.args[1]["available_actions"] for call in chat.model.invoke.call_args_list)
    chat.store.bind_context.assert_not_called()


def test_scope_mismatch_cannot_be_overridden_by_a_model(chat):
    assert chat.run("请分别简述这三份资料", steps=[dict(overview, count=3)])["reason"] == "CHAT_SELECTION_COUNT"
    result = chat.run("按规则整理收件箱里的这三份文件，再总结已归位的资料", steps=move)
    assert result["reason"] == "CHAT_PLAN_SCOPE"
    agent.run_command.assert_not_called()


@pytest.mark.parametrize("unexpected", [{"action": "execute"}, {"action": "preview"},
                                        {"action": "search", "file_id": "a"}])
def test_model_cannot_expand_read_tools_or_supply_targets(chat, unexpected):
    chat.model.invoke.side_effect = lambda *args, **kwargs: (unexpected, {})
    assert chat.run("这篇的大意呢？")["status"] == "needs_clarification"
    assert chat.model.invoke.call_count == 1
    task, data = chat.model.invoke.call_args.args
    assert task == "agent_step"
    assert "search_knowledge" in data["available_actions"]
    assert "plan_organization" in data["available_actions"]  # Model may propose, never grant authority.
    agent.run_command.assert_not_called()
    chat.store.bind_context.assert_not_called()


def test_recover_summary_or_check_content_never_moves_again(chat):
    for query in ("只补总结", "刚刚处理的文件里，讲义提到的内容会变吗？", "刚才放好的那些有 Orchid 吗？请引用正文"):
        result = chat.run(query, (), steps=[prior, overview])
        assert [e["file_id"] for e in result["evidence"]] == ["a"]
    assert sum(c.args[0] == "answer" for c in chat.model.invoke.call_args_list) == 3
    agent.run_command.assert_not_called()


def test_explicit_first_page_overview_has_one_decision_and_one_answer(chat):
    result = chat.run("从首页判断，这篇大致在聊什么？")
    assert [item["file_id"] for item in result["evidence"]] == ["b"]
    assert [call.args[0] for call in chat.model.invoke.call_args_list] == ["agent_step", "answer"]
