"""Offline scoring and isolated PostgreSQL parity for the BM25 experiment."""

import importlib
import math
from pathlib import Path

import pytest


@pytest.fixture
def comparison(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("rag_lexical")


def test_bm25_hand_calculation_keeps_nonmatching_chunks_in_statistics(comparison):
    documents = {"A": {"search": 2, "filler": 2}, "B": {"search": 1}, "C": {"other": 7}}
    scores, stats = comparison.score_bm25(documents, ["search", "search", "absent"])

    idf = math.log(1 + (3 - 2 + 0.5) / (2 + 0.5))
    assert scores == pytest.approx({
        "A": idf * (2 * 2.2) / (2 + 1.2),
        "B": idf * 2.2 / (1 + 1.2 * (0.25 + 0.75 * 1 / 4)),
    })
    assert stats["document_count"] == 3
    assert stats["average_length"] == 4
    assert stats["document_frequency"] == {"search": 2, "absent": 0}
    assert comparison.score_bm25({}, ["search"])[0] == {}
    assert comparison.score_bm25({"A": {}}, ["search"])[0] == {}


def test_effective_frequencies_preserve_repetitions_after_pg_position_caps(comparison):
    identifier = "ident" + "sync_markdown".encode().hex()
    counts, audit = comparison.inspect_terms(
        {"search": 300, identifier: 2, "dropped": 1},
        {"search": list(range(1, 256)), identifier: [16383]},
    )

    assert counts == {"search": 300, identifier: 2}
    assert audit["stream_occurrences"] == 303
    assert audit["effective_occurrences"] == 302
    assert audit["stored_positions"] == 256
    assert audit["terms_dropped"] == 1
    assert audit["positions_lost"] == 46
    assert audit["position_count_cap_terms"] == 1
    assert audit["position_value_cap_terms"] == 1
    with pytest.raises(ValueError, match="does not match"):
        comparison.inspect_terms({"search": 1}, {"different": [1]})


def test_pg_simple_parity_and_scope_with_grants(comparison, database, roots):
    from noodlekb.access import AccessService, Actor
    from noodlekb.retrieval import lexical_candidates
    from noodlekb.service import FileService

    knowledge, data = roots
    service = FileService(database, knowledge, data)
    service.start()
    try:
        (knowledge / "course").mkdir()
        sources = {}
        for path, body in {
            "course/allowed.md": "# Search\n\n" + "cat " * 300 + " search sync_markdown",
            "course/hidden.md": "# Search\n\nsearch hidden",
            "other.md": "# Unrelated\n\nweather only",
        }.items():
            (knowledge / path).write_text(body, encoding="utf-8")
            sources[path] = service.sync_markdown(path)
        indexed = service.index_documents()
        assert indexed["indexed_count"] == 3 and not indexed["errors"]
        allowed = sources["course/allowed.md"]
        access = AccessService(service, "test-only-owner-key-" * 2)
        access.create_client("reader")
        access.set_grant("reader", allowed["file_id"], allowed["revision_id"], allowed["view_id"], True)
        actor = Actor("reader")

        corpus = comparison.load_corpus(service, actor=actor, prefix="course")
        result = comparison.compare_lexical(service, "search sync_markdown search", actor=actor,
                                            prefix="course", corpus=corpus)
        assert result["bm25"] == lexical_candidates(service, "search sync_markdown search", "course", None, 20, actor)
        assert {x["file_id"] for x in result["bm25"]} == {allowed["file_id"]}
        assert set(result["matching_chunk_ids"]) == {x["chunk_id"] for x in result["pg"]}
        assert result["corpus"]["document_count"] == 1
        identifier = "ident" + "sync_markdown".encode().hex()
        assert result["corpus"]["document_frequency"][identifier] == 1
        assert result["corpus"]["position_audit"]["position_count_cap_terms"] >= 1
        assert comparison.compare_lexical(service, "nonexistent", actor=actor, prefix="course")["bm25"] == []
        owner_stats = comparison.compare_lexical(service, "search")["corpus"]
        assert owner_stats["document_count"] == 3 and owner_stats["document_frequency"]["search"] == 2

        access.set_grant("reader", allowed["file_id"], allowed["revision_id"], allowed["view_id"], False)
        with pytest.raises(ValueError, match="Corpus snapshot changed"):
            comparison.compare_lexical(service, "search", actor=actor, prefix="course", corpus=corpus)
        assert comparison.compare_lexical(service, "search", actor=actor, prefix="course")["matching_chunk_ids"] == []
    finally:
        service.stop()
