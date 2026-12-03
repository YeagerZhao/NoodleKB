from copy import deepcopy

import pytest

from noodlekb.hybrid import rrf_merge


def hit(chunk_id, **metadata):
    return {"chunk_id": chunk_id, **metadata}


def test_rrf_matches_hand_calculation_and_preserves_metadata_and_ranks():
    lexical = [hit("a", score=1000, text="first"), hit("b", score=0.5)]
    vector = [hit("b", score=0.9), hit("c", score=0.8)]
    original = deepcopy((lexical, vector))
    result = rrf_merge(lexical, vector)
    assert [entry["chunk_id"] for entry in result] == ["b", "a", "c"]
    assert result[0]["rrf_score"] == pytest.approx(1 / 62 + 1 / 61)
    assert result[0]["route_ranks"] == {"lexical": 2, "vector": 1}
    assert result[0]["score"] == 0.5
    assert result[1]["text"] == "first"
    assert (lexical, vector) == original


def test_duplicate_route_hits_contribute_once_with_compact_ranks():
    result = rrf_merge([hit("a"), hit("a"), hit("b")], [hit("b"), hit("b")])
    assert result[0]["chunk_id"] == "b"
    assert result[0]["route_ranks"] == {"lexical": 2, "vector": 1}
    assert result[0]["rrf_score"] == pytest.approx(1 / 62 + 1 / 61)
    assert result[1]["rrf_score"] == pytest.approx(1 / 61)


def test_ties_are_stable_by_chunk_identity():
    assert [entry["chunk_id"] for entry in rrf_merge([hit("z")], [hit("a")])] == ["a", "z"]


@pytest.mark.parametrize("left,right,expected", [
    ([], [], []), ([hit("a")], [], ["a"]), ([], [hit("b")], ["b"]),
])
def test_empty_routes(left, right, expected):
    assert [entry["chunk_id"] for entry in rrf_merge(left, right)] == expected


def test_limit_and_custom_k_are_explicit():
    result = rrf_merge([hit("a"), hit("b")], [], k=1, limit=1)
    assert result == [{"chunk_id": "a", "rrf_score": 0.5, "route_ranks": {"lexical": 1, "vector": None}}]
    assert rrf_merge([hit("a")], [], limit=0) == []


@pytest.mark.parametrize("k", [0, -1, True, 1.5, "60"])
def test_invalid_k_is_rejected(k):
    with pytest.raises(ValueError, match="^rrf_invalid_k$"):
        rrf_merge([], [], k=k)


@pytest.mark.parametrize("limit", [-1, True, 1.5])
def test_invalid_limit_is_rejected(limit):
    with pytest.raises(ValueError, match="^rrf_invalid_limit$"):
        rrf_merge([], [], limit=limit)


@pytest.mark.parametrize("candidate", [{}, {"chunk_id": ""}, {"chunk_id": 1}, None])
def test_invalid_candidate_identity_is_rejected(candidate):
    with pytest.raises(ValueError, match="^rrf_invalid_candidate$"):
        rrf_merge([candidate], [])
