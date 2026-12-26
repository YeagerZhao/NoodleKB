"""Contracts sent to the decision model and checked before any effect."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from noodlekb import workbench_agent_loop as loop
from test_model_loop import SOURCE, runtime


def reader(monkeypatch):
    r = runtime(monkeypatch, dict(action="clarify"))
    r.project, r.browse, r.following = {"allow_moves": False}, True, False
    r.project_turn = Mock(intent="root", project=r.project)
    r.project_turn.context.return_value = {}
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(loop, "answer_source_names", Mock(return_value={"1": "讲义.pdf"}))
    r.notes, r.reading_source, r.reading_note = Mock(), SOURCE, Mock()
    r.reading_outline = Mock(return_value={"current_heading": "小结"})
    r.invoke("参考讲义第 3 页，把这篇笔记的小结里的核心结论说得直白一点。")
    return r.model.prompts[0]


def test_reader_location_does_not_hide_edit_constraints(monkeypatch):
    menu = reader(monkeypatch)
    edit = dict(action="propose_note_edit", page=3, focus=[1], conclusion=True)
    assert loop.admitted(loop.Step.model_validate(edit), menu)
    for field in ("page", "conclusion", "focus"):
        assert field in menu["parameters"]["propose_note_edit"]
    assert not loop.admitted(loop.Step(action="prepare_project", mode="suggest", page=3), menu)
    assert not loop.admitted(loop.Step(action="read_content", mode="page", page=0, focus=[1]), menu)


def test_new_generation_is_explicit_and_project_only(monkeypatch):
    menu = reader(monkeypatch)
    again = loop.Step(action="prepare_generation", generation_intent="new", focus=[1])
    assert loop.admitted(again, menu)
    assert not loop.admitted(loop.Step(action="search_knowledge", generation_intent="new"), menu)
    with pytest.raises(ValidationError):
        loop.Step(action="prepare_generation", generation_intent="new", path="user.md")
    r = runtime(monkeypatch, dict(action="clarify"))
    r.invoke("再做一份不同的笔记")
    assert not loop.admitted(loop.Step(action="prepare_generation", generation_intent="new"), r.model.prompts[0])


def test_note_check_keeps_the_same_pdf_for_generation(monkeypatch):
    r = runtime(monkeypatch)
    r.scope, r.browse = (("other", "rev", "view"), SOURCE), True
    r.project = {"allow_moves": False}
    r.project_turn = Mock(intent="root", project=r.project)
    r.project_turn.context.return_value = {}
    monkeypatch.setattr(loop, "check_current_source", Mock())
    r.original = "第二份要是还没笔记就做一份"
    agent = loop.ModelLoop(r, r.original)
    assert agent.bind_focus((2,)) is None
    assert r.scope == (SOURCE,)
    menu = agent._decision_payload({"observations": []}, {"prepare_generation": [], "clarify": []})
    assert not loop.admitted(loop.Step(action="prepare_generation", focus=[2]), menu)
    step = loop.Step(action="prepare_generation", generation_intent="missing")
    assert loop.admitted(step, menu)
    agent._dispatch({}, step.model_dump(exclude_none=True))
    chosen = r.project_turn.selected.call_args.args[1]
    assert tuple(r.scope[i-1] for i in chosen["focus"]) == (SOURCE,)
    assert chosen["generation_intent"] == "missing"


@pytest.mark.parametrize("selection,reason", [
    (dict(focus=[2], recent_note=True), None),
    (dict(focus=[1], recent_note=True), "CHAT_MODEL_CONTRACT"),
    (dict(focus=[2]), "CHAT_CONTINUE_AMBIGUOUS"),
])
def test_only_explicit_recent_note_on_matching_source_disambiguates_edit(monkeypatch, selection, reason):
    step = dict(action="propose_note_edit", section=1, **selection)
    r = runtime(monkeypatch, step, step)
    r.scope, r.browse, r.following = (("other", "rev", "view"), SOURCE), True, False
    r.project, r.notes = {"allow_moves": False}, Mock()
    recent = loop.Target(note_id="new", revision_id="new-rev")
    r.project_turn = Mock(intent="root", project=r.project, recent_note=(SOURCE, recent))
    r.project_turn.context.return_value = {"recent_note": {"document": 2}}
    r.linked_notes = Mock(return_value=[dict(note_id="old", revision_id="old-rev"), recent.model_dump()])
    r.edit = Mock(return_value={"outcome": {"status": "edit_preview"}})
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(loop, "answer_source_names", Mock(return_value={"1": "其他.pdf", "2": "讲义.pdf"}))
    monkeypatch.setattr(loop, "Session", lambda _: nullcontext(Mock(scalar=Mock(return_value=None))))

    result = r.invoke("把刚生成的笔记第一节改短。" if selection.get("recent_note") else "把讲义的笔记第一节改短。")
    if reason:
        assert result["reason"] == reason and r.edit_target is None
        r.edit.assert_not_called()
    else:
        assert r.scope == (SOURCE,) and r.edit_target == recent
        r.edit.assert_called_once()
