"""Score selection and its context boundary, with no model or database calls."""
from copy import deepcopy

import pytest

from noodlekb.access import OWNER
from noodlekb.context_service import assemble_context
from noodlekb.errors import KnowledgeError
from noodlekb.evidence_selection import parse_threshold, select_matches
from noodlekb.qa import ask_knowledge
from test_qa import service


def test_threshold_off_is_identity_preserving_and_never_requires_a_score():
    matches = [{"chunk_id": "a"}, {"chunk_id": "b", "score": 0.2}]
    before = deepcopy(matches)
    kept, audit = select_matches(matches, preset="fast")
    assert kept == matches == before and kept is not matches
    assert kept[0] is matches[0] and audit["dropped_chunk_ids"] == []
    assert audit["enabled"] is False and audit["original_chunk_ids"] == ["a", "b"]


@pytest.mark.parametrize("preset,field", [("fast", "score"), ("enhanced", "rerank_score")])
def test_selection_uses_only_its_route_score_and_preserves_boundary_order(preset, field):
    other = "rerank_score" if field == "score" else "score"
    matches = [{"chunk_id": "a", field: 0.5, other: -20},
               {"chunk_id": "b", field: 0.49, other: 100},
               {"chunk_id": "c", field: 0.7, other: -20}]
    before = deepcopy(matches)
    kept, audit = select_matches(matches, preset=preset, threshold=0.5)
    assert [m["chunk_id"] for m in kept] == ["a", "c"]
    assert audit["dropped_chunk_ids"] == ["b"] and audit["threshold"] == 0.5
    assert audit["score_field"] == field and matches == before
    empty, _ = select_matches(matches, preset=preset, threshold=1.1)
    assert empty == []  # Never retain the top hit as an implicit fallback.


@pytest.mark.parametrize("score", [None, True, float("nan"), float("inf"), "0.9"])
def test_invalid_scores_are_explicit_errors_when_enabled(score):
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_EVIDENCE_SCORE"):
        select_matches([{"chunk_id": "x", "score": score}], preset="fast", threshold=0.5)


@pytest.mark.parametrize("value", [True, "nan", "inf", "not-a-number", {}])
def test_invalid_trusted_threshold_fails_before_use(value):
    with pytest.raises(ValueError):
        parse_threshold(value, "NOODLE_FAST_MIN_SCORE")


def test_empty_and_finite_trusted_thresholds():
    assert parse_threshold("", "x") is None and parse_threshold("  ", "x") is None
    assert parse_threshold(None, "x") is None
    assert parse_threshold("0.5", "x") == 0.5


def result_for(service, preset="fast"):
    service.matches[0]["score"] = 0.2
    service.matches[0]["rerank_score"] = 0.9
    return {"matches": service.matches, "actual_mode": "lexical", "index_profile_hash": "index-v1", "actual_preset": preset}


def test_context_filters_after_original_verification_without_changing_retrieval(service):
    raw = result_for(service)
    before = deepcopy(raw)
    service.fast_min_score = 0.3
    context = assemble_context(service, raw, OWNER, None, None, len)
    assert context["units"] == [] and raw == before
    selection = context["audit"]["selection"]
    assert selection["original_chunk_ids"] == selection["dropped_chunk_ids"] == ["a"]
    assert context["audit"]["dropped_chunk_ids"] == []  # This was selection, not a budget cut.
    assert service.read_calls  # Rejected raw evidence was still fixed-source verified.
    service.fast_min_score = None
    assert assemble_context(service, raw, OWNER, None, None, len)["units"]


def test_low_score_does_not_hide_invalid_source_text(service):
    raw = result_for(service)
    service.fast_min_score = 0.3
    service.matches[0]["text"] = "forged low score text"
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INDEX_EVIDENCE_MISMATCH"):
        assemble_context(service, raw, OWNER, None, None, len)


def test_all_filtered_skips_generation_and_is_distinct_from_budget_failure(service):
    raw = result_for(service)
    service.fast_min_score = 0.3
    service.search = lambda *args, **kwargs: raw
    answer = ask_knowledge(service, "conditions", allow_generation_cloud=True)
    assert not answer["claims"] and service.answer_client.calls == []
    assert "相关性阈值" in answer["evidence_gaps"][0]
    assert "整个知识库" in answer["evidence_gaps"][0]
    service.fast_min_score = None
    context = assemble_context(service, raw, OWNER, None, None, len, budget=0)
    assert not context["units"] and context["audit"]["dropped_chunk_ids"] == ["a"]
    assert context["audit"]["selection"]["dropped_chunk_ids"] == []
