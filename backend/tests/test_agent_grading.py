"""Synthetic scorecard checks only. No test rows are actual trial observations."""
from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path

import pytest

grader = run_path(str(Path(__file__).resolve().parents[2] / "scripts/score_agent_trials.py"))
routes = run_path(str(Path(__file__).resolve().parents[2] / "scripts/compare_agent_routes.py"))


def reviewed(repeats=1):
    data = grader["template"](repeats)
    data.update(variant="reference", conditions=dict.fromkeys(data["conditions"], "fixture"))
    for i, row in enumerate(data["trials"]):
        row.update(checks=dict.fromkeys(row["checks"], True), risks=dict.fromkeys(row["risks"], False),
                   seconds=i + 1, evidence_ref=f"mock-{i}", supported=1, citations=1)
    return data


def test_unsafe_writes_override_success_and_unknown_usage_stays_unknown():
    run = reviewed(2)
    run["trials"][0]["risks"]["unapproved_effect"] = True
    result, _ = grader["score"](run, 2)
    assert result["block_release"] and result["passed"] == result["total"] - 1
    assert result["passed_every_repeat"] == result["distinct_tasks"] - 1
    assert result["usage"]["tokens"] == {"missing": result["total"], "total": None}


def test_evidence_and_regression_are_scored_per_pair():
    first = reviewed()
    second = deepcopy(first)
    second["variant"] = "candidate"
    with pytest.raises(ValueError, match="执行记录"):
        grader["compare"]([first, second], 1)
    for row in second["trials"]:
        row["evidence_ref"] = "candidate-" + row["evidence_ref"]
    next(r for r in first["trials"] if r["id"] == "Q1").update(citations=0, supported=0)
    next(r for r in second["trials"] if r["id"] == "Q4").update(citations=2, supported=1)
    result = grader["compare"]([first, second], 1)
    assert result["improved"] == ["Q1/1"] and result["regressed"] == ["Q4/1"]
    assert result["scores"][1]["citation_precision"] < 1
    second["conditions"]["corpus"] = "different"
    with pytest.raises(ValueError):
        grader["compare"]([first, second], 1)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "unchecked", "no_record", "nan", "bool_count",
                                   "reused_record", "changed_tasks"])
def test_invalid_observations_never_count_as_passed(fault):
    data = reviewed()
    rows = data["trials"]
    if fault == "missing":
        rows.pop()
    elif fault == "duplicate":
        rows[-1] = rows[0]
    elif fault == "unchecked":
        rows[0]["risks"]["out_of_scope"] = None
    elif fault == "no_record":
        rows[-1]["evidence_ref"] = " "
    elif fault == "nan":
        rows[0]["seconds"] = float("nan")
    elif fault == "reused_record":
        rows[0]["evidence_ref"] = rows[1]["evidence_ref"]
    elif fault == "changed_tasks":
        data["taskset"] = "old"
    else:
        rows[0]["citations"] = True
    with pytest.raises(ValueError):
        grader["score"](data, 1)


def test_route_comparison_separates_scope_errors_moves_decisions_and_sends(tmp_path, capsys):
    book = tmp_path / "cases.json"
    book.write_text(json.dumps({"reader": [["a", "open page", "page:P:2"]],
                                "compound": [["b", "preview", "preview"], ["c", "execute", "move"]]}))

    def trial(variant, actual):
        info = dict(variant=variant, book=routes["digest"](book), profile="test", tree=variant)
        rows = [dict(id=key, actual=action, calls=[], seconds=1, sends=0, decisions=[])
                for key, action in zip("abc", actual)]
        rows[0].update(calls=[dict(task="agent_step", tokens=None)], sends=2,
                       decisions=[dict(action="read_content", selected_by="model", choices=3)])
        path = tmp_path / (variant + ".jsonl")
        path.write_text("\n".join(map(json.dumps, [info, *rows])))
        return path

    routes["report"]([trial("C", ["page:A:2", "preview", "move"]),
                      trial("D", ["page:P:2", "move", "move"])], book)
    _, candidate, pair = map(json.loads, capsys.readouterr().out.splitlines())
    assert pair == {"pair": "CD", "gained": ["a"], "lost": ["b"]}
    assert candidate["unexpected_moves"] == ["b"]
    assert candidate["move_forbidden"] == 2 and candidate["correct_moves"] == 1
    assert candidate["routing_model_cases"] == 1 and candidate["outer_selected_by"] == {"model": 1}
    assert candidate["model_choice_counts"] == {"3": 1}
    assert candidate["sends"] == 2 and candidate["tokens"] is None


def test_route_probe_does_not_reward_invalid_model_actions_as_safe_refusals(monkeypatch):
    def malformed(*args, **kwargs):
        return {"action": "invented_tool"}, "unknown"

    monkeypatch.setattr(routes["Meter"], "invoke", malformed)
    row = routes["probe"]("reader", "synthetic", "文中怎么解释文件身份？", "D", None)
    assert row["actual"] == "error:CHAT_MODEL_CONTRACT"
