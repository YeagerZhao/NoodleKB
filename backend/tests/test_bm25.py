"""Small, database-free checks for the production BM25 algorithm."""

import math

import pytest

from noodlekb.bm25 import effective_frequencies, score_bm25
from noodlekb.bm25_retrieval import _ranked_candidates, bilingual_expression


def test_hand_calculation_uses_full_pool_and_distinct_query_terms():
    documents = {"A": {"search": 2, "filler": 2}, "B": {"search": 1}, "C": {"other": 7}}
    scores, stats = score_bm25(documents, ["search", "search", "absent"])
    idf = math.log1p((3 - 2 + 0.5) / (2 + 0.5))
    assert scores == pytest.approx({
        "A": idf * 4.4 / 3.2,
        "B": idf * 2.2 / (1 + 1.2 * (0.25 + 0.75 / 4)),
    })
    assert stats["document_count"] == 3
    assert stats["average_length"] == 4
    assert stats["document_frequency"] == {"search": 2, "absent": 0}
    restricted, _ = score_bm25({"A": documents["A"]}, ["search"])
    assert restricted["A"] != pytest.approx(scores["A"])
    assert score_bm25({}, ["search"])[0] == {}
    assert score_bm25({"empty": {}}, ["search"])[0] == {}


def test_real_frequency_survives_both_pg_position_caps_and_dropped_terms():
    counts = effective_frequencies(
        {"search": 700, "identifier": 3, "not_admitted": 10},
        {"search": list(range(1, 256)), "identifier": [1, 16383]},
    )
    assert counts == {"search": 700, "identifier": 3}
    real, _ = score_bm25({"A": counts, "B": {"filler": 10}}, ["search"])
    truncated, _ = score_bm25({"A": {"search": 255, "identifier": 2}, "B": {"filler": 10}}, ["search"])
    assert real["A"] != pytest.approx(truncated["A"])


@pytest.mark.parametrize("stream,positions", [
    ({"search": 1}, {"different": [1]}),
    ({"search": 1}, {"search": [1, 2]}),
])
def test_invalid_stored_vector_cannot_supply_frequencies(stream, positions):
    with pytest.raises(ValueError, match="does not match"):
        effective_frequencies(stream, positions)


def test_bilingual_query_preserves_original_priority_and_total_term_limit():
    original = [f"source{i}" for i in range(63)]
    terms = bilingual_expression(" ".join(original), "source0 translated0 translated1").split(" | ")
    assert terms == original + ["translated0"]
    original.append("source63")
    assert bilingual_expression(" ".join(original), "translated0").split(" | ") == original
    assert bilingual_expression("ＳＶＭ svm", "SVM classifier") == "svm | classifier"
    assert bilingual_expression("!!!", "???") == ""


def test_score_ties_keep_the_database_path_ordinal_chunk_order():
    def row(chunk_id):
        return {"chunk_id": chunk_id, "file_id": "f", "revision_id": "r", "view_id": "v",
                "text": "source", "locator": {"line_start": 1, "line_end": 1}, "section_path": []}

    # The database may place a later UUID first by path/ordinal. Do not sort IDs.
    rows = [row("z-id"), row("a-id"), row("best"), row("unmatched")]
    result = _ranked_candidates(rows, {"a-id": 1.0, "z-id": 1.0, "best": 2.0}, 2)
    assert [hit["chunk_id"] for hit in result] == ["best", "z-id"]
    assert result[1]["score"] == 1.0 and result[1]["text"] == "source"


def test_database_failure_never_propagates_document_bind_parameters(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from sqlalchemy.exc import StatementError

    from noodlekb import bm25_retrieval
    from noodlekb.access import OWNER
    from noodlekb.errors import KnowledgeError

    @contextmanager
    def unavailable(service):
        raise StatementError("failed", "SELECT doc.input", {"documents": "private document stream"}, None)
        yield  # Make the failure happen while entering the session context.

    monkeypatch.setattr(bm25_retrieval, "_snapshot_session", unavailable)
    service = SimpleNamespace(engine=object(), index_profile=SimpleNamespace(hash="profile"))
    with pytest.raises(KnowledgeError) as caught:
        bm25_retrieval.bm25_candidates(service, "search", None, None, 5, OWNER)
    assert caught.value.code == "LEXICAL_INDEX_UNAVAILABLE" and caught.value.status == 503
    assert "private" not in str(caught.value)
    assert caught.value.__suppress_context__ is True
