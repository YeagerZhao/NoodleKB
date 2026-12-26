"""A follow-up read can narrow the project after a same-turn evidence review."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent_loop as loop
from noodlekb import workbench_chat_graph as qa
from noodlekb.errors import KnowledgeError
from test_model_loop import EVIDENCE, SOURCE, SOURCE_KEYS, runtime

OUTSIDE = ("other", "rev-2", "view-2")
OTHER = dict(zip(SOURCE_KEYS, OUTSIDE), quote="Previous document", locator={"page": 3}, evidence_id="S1")
THIRD = ("third", "rev-3", "view-3")


def test_project_menu_binds_numeric_names_to_explicit_refs_then_local_review_sources():
    sent = []
    choices = iter([dict(action="search_knowledge", mode="enhanced", focus=[11, 6]),
                    dict(action="read_content", mode="gap", source=2, question_id=1)])

    def send(messages, **options):
        sent.append(json.loads(messages[-1]["content"]))
        return SimpleNamespace(payload=next(choices), usage={})

    model = qa.AnswerClientModel(SimpleNamespace(config=SimpleNamespace(input_token_limit=16000), generate=send))
    names = {"11": "Chapter12.pdf", "2": "Chapter6.pdf", "6": "Chapter13.pdf"}
    search = dict(action="search_knowledge", mode="enhanced")
    menu = dict(context=dict(documents=names), allowed_outputs=[search],
                parameters={"search_knowledge": {"focus": "ref"}})
    picked, _ = model.invoke("agent_step", menu, guard=lambda: None)
    rows = sent[0]["context"]["documents"]
    assert [row["ref"] for row in rows] == [2, 6, 11]
    assert {row["ref"]: row["filename"] for row in rows} == {int(i): name for i, name in names.items()}
    assert loop.admitted(loop.Step.model_validate(picked), menu)
    assert not loop.admitted(loop.Step.model_validate(dict(search, focus=[12, 13])), menu)
    # Review only knows the narrowed, reordered scope. Its allowed integers
    # must map to those exact documents, never to original project positions.
    scoped = {str(i): names[str(n)] for i, n in enumerate(picked["focus"], 1)}
    gap, _ = model.invoke("agent_step", dict(context=dict(documents=scoped, review="check")),
                          guard=lambda: None)
    assert sent[1]["context"]["documents"] == [
        {"filename": "Chapter12.pdf", "source": 1}, {"filename": "Chapter13.pdf", "source": 2}]
    assert gap["source"] == 2


def project_runtime(monkeypatch, steps, *, unsupported=False):
    r = runtime(monkeypatch, *steps)
    r.scope, r.preset, r.browse, r.following = (OUTSIDE, SOURCE, THIRD), "auto", True, False
    r.project = {"allow_moves": False}
    r.project_turn = Mock(intent="root", project=r.project)
    r.project_turn.context.return_value = {}
    r.store.model_history.return_value = [dict(question="Old question", answer="Previous answer", evidence=[OTHER])]
    monkeypatch.setattr(loop, "check_current_source", Mock())
    monkeypatch.setattr(loop, "search_in_scope", Mock(return_value={"evidence": []}))
    names = {OUTSIDE: "previous.pdf", SOURCE: "target.pdf", THIRD: "third.pdf"}

    def labels(service, indices):
        return {str(n): names[ref] for ref, n in indices.items()}

    monkeypatch.setattr(loop, "answer_source_names", labels)
    monkeypatch.setattr(qa, "answer_source_names", labels)
    pages = {OUTSIDE: [OTHER], SOURCE: [EVIDENCE], THIRD: []}
    monkeypatch.setattr(qa, "read_source_page", lambda service, actor, scope, ref, page: dict(
        zip(SOURCE_KEYS, ref), blocks=pages[ref]))
    answers = []

    def decide(task, data, *, guard):
        guard()
        if task == "agent_step":
            return steps.pop(0), {}
        assert task == "answer"
        answers.append(data)
        if len(answers) == 2 and unsupported:
            return dict(status="insufficient", paragraphs=[]), {}
        return dict(status="partial" if len(answers) == 1 else "answered", paragraphs=[
            dict(text=row["quote"], evidence_ids=[row["id"]]) for row in data["evidence"]]), {}

    r.model.invoke.side_effect = decide
    return r, answers


@pytest.mark.parametrize("overlap, outcome", [(False, "hit"), (True, "hit"), (False, "miss"), (True, "unsupported")])
def test_focused_retry_rebinds_only_in_scope_excerpts(monkeypatch, overlap, outcome):
    steps = [
        dict(action="search_knowledge", mode="enhanced", anchor=1, then="review"),
        dict(action="read_content", mode="gap", question_id=1),
        dict(action="search_knowledge", mode="fast", focus=[2], then="review"),
        dict(action="finish"),
    ]
    r, answers = project_runtime(monkeypatch, steps, unsupported=outcome == "unsupported")
    hit = outcome != "miss"
    qa.search_preset_in_scope.side_effect = [
        dict(evidence=[EVIDENCE] if overlap else [], budget_limited=False,
             retrieval=dict(mode="enhanced", status="partial" if overlap else "no_results", complete=True),
             coverage=[dict(id=1, question="How do they differ?", status="no_match")]),
        dict(evidence=[dict(EVIDENCE, quote="New evidence", locator={"page": 5})] if hit else [],
             budget_limited=False, retrieval=dict(mode="fast", status="matched" if hit else "no_results", complete=True)),
    ]
    with tracing_context(enabled=False):
        result = r.invoke("How do the two examples differ?")
    assert [call.args[2] for call in qa.search_preset_in_scope.call_args_list] == [(OUTSIDE, SOURCE, THIRD), (SOURCE,)]
    assert r.decisions[1]["result"] == "no_matches"
    assert "Previous document" in str(answers[0])
    assert "Previous document" not in str(result)
    if outcome != "hit":
        assert result["status"] == "insufficient" and len(answers) == 1 + hit
        return
    assert result["status"] == "answered" and "opening_only" not in result.get("limitations", [])
    assert answers[1]["source_names"] == {"1": "target.pdf"}
    assert answers[1]["history"] == []
    assert {e["source"] for e in answers[1]["evidence"]} == {1}
    assert {e["quote"] for e in result["evidence"]} == ({"New evidence", EVIDENCE["quote"]} if overlap else {"New evidence"})
    assert {tuple(e[k] for k in SOURCE_KEYS) for e in result["evidence"]} == {SOURCE}
    assert [p["evidence_ids"][0] for p in result["paragraphs"]] == [e["evidence_id"] for e in result["evidence"]]


@pytest.mark.parametrize("retain_opening", [False, True])
def test_overview_then_focused_comparison_keeps_only_relevant_openings(monkeypatch, retain_opening):
    steps = [dict(action="read_content", mode="overview"),
             dict(action="search_knowledge", mode="enhanced", focus=[3, 2])]
    r, answers = project_runtime(monkeypatch, steps)
    qa.overview_evidence.return_value = [OTHER, EVIDENCE] if retain_opening else [OTHER]
    third = dict(zip(SOURCE_KEYS, THIRD), evidence_id="E1", quote="Third source", locator={"page": 2})
    found = [third] if retain_opening else [third, dict(EVIDENCE, evidence_id="E2")]
    qa.search_preset_in_scope.return_value = dict(
        evidence=found, budget_limited=False, retrieval=dict(mode="enhanced", status="matched", complete=True))
    with tracing_context(enabled=False):
        result = r.invoke("Compare the two relevant documents.")
    assert qa.search_preset_in_scope.call_args.args[2] == (THIRD, SOURCE)
    assert answers[1]["source_names"] == {"1": "third.pdf", "2": "target.pdf"}
    assert {(e["source"], e["quote"]) for e in answers[1]["evidence"]} == {
        (1, "Third source"), (2, EVIDENCE["quote"])}
    assert "Previous document" not in str(result)
    assert ("opening_only" in result.get("limitations", [])) is retain_opening


@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_answer_still_rejects_unbound_review_evidence(monkeypatch, key):
    r = runtime(monkeypatch)
    r.original = "Check the current document."
    with tracing_context(enabled=False), pytest.raises(KnowledgeError) as error:
        r.ask(dict(question=r.original, agent_action="search_knowledge", read_action="search",
                   read_evidence=[{**EVIDENCE, key: "unbound"}]))
    assert error.value.code == "ANSWER_EVIDENCE_CHANGED"
    r.model.invoke.assert_not_called()
