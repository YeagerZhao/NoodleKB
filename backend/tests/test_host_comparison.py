"""Synthetic records exercise the scorer. They are not host trial evidence."""
from pathlib import Path
from runpy import run_path

import pytest

summarize = run_path(str(Path(__file__).resolve().parents[2] / "scripts/evaluate_host_comparison.py"))["summarize"]


def records():
    return [dict(case="sample", host="synthetic", model="fixture", corpus="v1", grants="one",
                 question="q1", budget="fixed", session=g, group=g, layout="raw" if g == "A" else "sorted",
                 correct=True, supported=g != "B", scope_ok=True, version_ok=True, seconds=2,
                 tokens=None if g == "C" else 18, search_calls=int(g == "C"), tool_calls=2) for g in "ABC"]


def test_host_score_requires_evidence_and_preserves_unknown():
    summary = summarize(records())
    assert summary["A"]["passed"] == 1 and summary["B"]["passed"] == 0
    assert summary["B"]["failures"]["supported"] == 1
    assert summary["C"]["total_tokens"] is None and summary["C"]["unknown_usage"] == 1


@pytest.mark.parametrize("change", [{"session": "A"}, {"group": "B"}, {"layout": "different"},
                                     {"model": "other"}, {"grants": "private"}, {"corpus": "v2"},
                                     {"search_calls": 0}, {"correct": "yes"}, {"seconds": -1}])
def test_refuse_unmatched_trials(change):
    rows = records()
    rows[2].update(change)
    with pytest.raises(ValueError):
        summarize(rows)
