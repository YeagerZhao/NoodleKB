"""Whole request constraints must hold before the chat agent dispatches a move."""
from unittest.mock import Mock
from uuid import uuid4

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent
from noodlekb.access import OWNER
from noodlekb.workbench_agent_plan import parse_request, read_action


@pytest.mark.parametrize("question", [
    "按规则整理收件箱，给我看看分类方案，等我确认后再动手",
    "按主题整理收件箱，给我看看方案，等我确认",
    "按规则整理收件箱，给我看看分类效果再决定",
    "整理收件箱，再总结每篇的主要内容，得到批准后才可以操作",
    "按规则整理收件箱，然后总结，但不要移动",
    "按规则整理收件箱，然后概述一下刚归位的材料，但要先等我确认再动",
    "按主题整理收件箱，然后总结每篇的主要内容，最后给第一份 PDF 生成笔记",
    "按规则整理收件箱，列出资料并共享",
    "按规则整理收件箱，列出关于RAG的资料并总结剩余的文件",
    "按规则整理收件箱，列出关于卷积的资料再移动其中的文档",
    "按规则整理收件箱，再给第一份 PDF 生成笔记等我点头",
    "按规则整理收件箱，再打开第一页并移动其余文件",
])
def test_ambiguous_compound_cannot_start_organization(monkeypatch, question):
    command = Mock(return_value={"action": "clarify", "message": ""})
    monkeypatch.setattr(workbench_agent, "run_command", command)
    runtime = workbench_agent.Runtime(
        service=None, actor=OWNER, store=Mock(), handle={"turn_id": str(uuid4()), "thread_id": str(uuid4())},
        execution_id="offline", scope=(), model=None, stage=lambda *a: None, guard=lambda: None,
        observe=None, notes=None, edit_target=None, task=None, tools=[], followup=False, browse=False,
        preset=None, folder=None, following=False, allow_cloud=True, expected_plan=None)
    with tracing_context(enabled=False):
        outcome = runtime.invoke(question)
    command.assert_not_called()
    assert outcome["status"] == "needs_clarification"


@pytest.mark.parametrize(("question", "action"), [
    ("按规则整理收件箱，再分别总结刚才归位的资料", "summarize"),
    ("按主题整理收件箱，再分别总结刚才归位的资料", "summarize"),
    ("按规则整理收件箱，再总结已归位的资料", "summarize"),
    ("按规则把收件箱里的文件归位，然后概述一下刚刚归位的资料。", "summarize"),
    ("按规则整理收件箱，再归纳刚才归位的文件", "summarize"),
    ("先按规则整理收件箱，然后总结每篇的主要内容", "summarize"),
    ("按规则整理收件箱，再给第一份 PDF 生成笔记", "generate"),
    ("按规则整理收件箱，找出刚才归档的 RAG 资料", "find"),
    ("按主题整理收件箱，列出关于卷积的资料", "find"),
    ("按主题整理收件箱，再打开第一份 PDF 的第 2 页", "read"),
])
def test_one_supported_followup_preserves_both_actions(question, action):
    plan = parse_request(question)
    assert plan.action == "organize"
    assert read_action(plan.after) == action


def test_mentioning_generation_is_not_an_order_to_open_generation_settings():
    for text in ("刚才归位的课件怎么生成笔记", "找出刚才归位的课件里写笔记的段落"):
        assert read_action(text) != "generate"
