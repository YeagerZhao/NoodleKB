"""Project generation is a preview. Checking one note is a distinct operation."""
from unittest.mock import Mock

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent_loop as loop
from test_model_loop import SOURCE, runtime


@pytest.mark.parametrize("intent", ["missing", "new", None])
def test_multiple_note_lookup_can_be_corrected_without_silently_starting_generation(monkeypatch, intent):
    invalid = dict(action="find_items", mode="notes", parameters=dict(focus=[2, 1]))
    corrected = (dict(action="prepare_generation", generation_intent=intent, focus=[2, 1])
                 if intent else dict(action="clarify"))
    r = runtime(monkeypatch, invalid, corrected)
    r.scope, r.browse, r.following = (SOURCE, ("second", "v2", "view2")), True, False
    r.project = {"allow_moves": False}
    r.project_turn = Mock(intent="root", project=r.project)
    r.project_turn.context.return_value = {}
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(loop, "answer_source_names", Mock(return_value={"1": "one.pdf", "2": "two.pdf"}))
    r.original = {"missing": "两份讲义中没有完整笔记的就帮我补上。", "new": "两篇都再做一份。",
                  None: "只问两篇各有几份笔记。"}[intent]
    agent = loop.ModelLoop(r, r.original)
    with tracing_context(enabled=False):
        result = agent.decide({"observations": []})
    first, retry = r.model.prompts
    assert not loop.admitted(loop.Step(action="find_items", mode="notes", focus=[2, 1]), first)
    assert "correction" in retry and first["allowed_outputs"] == retry["allowed_outputs"]
    r.project_turn.selected.assert_not_called()
    if intent:
        assert dict(action="prepare_generation", generation_intent=intent) in first["allowed_outputs"]
        agent._dispatch({}, result["step"])
        chosen = r.project_turn.selected.call_args.args[1]
        assert (chosen["generation_intent"], chosen["focus"]) == (intent, (2, 1))
    else:
        assert result["outcome"]["status"] == "needs_clarification"
