"""Temporary vector snapshots preserve ranks and release their database lease."""
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from noodlekb.access import Actor
from noodlekb.errors import KnowledgeError
from noodlekb.models import ChunkEmbedding
from noodlekb.request_scope import RequestScope
from test_hybrid_search import hybrid_service, indexed_documents
from test_read_access import create_client, grant


def temporary_exists(engine, name):
    with engine.connect() as connection:
        return connection.scalar(text("SELECT count(*) FROM pg_class WHERE relname=:name"), {"name": name})


def test_pg_snapshot_exact_cosine_survives_revocation_and_vector_replacement(hybrid_service):
    client, service, provider = hybrid_service
    provider.vectors = {"VECTOR_A": (0.8, 0.6), "VECTOR_B": (1.0, 0.0), "VECTOR_C": (0.0, 1.0)}
    docs = indexed_documents(service, {
        "a.md": "# Needle\n\nneedle VECTOR_A.\n",
        "b.md": "# Needle\n\nneedle VECTOR_B.\n",
        "c.md": "# Needle\n\nneedle VECTOR_C.\n",
    })
    create_client(client, "captured")
    grant(client, "captured", docs["a.md"])
    grant(client, "captured", docs["b.md"])
    expected = service.search("needle", actor=Actor("captured"), mode="vector", top_k=5, allow_cloud=True)["matches"]
    scope = RequestScope.from_service(service, Actor("captured"))
    table_name = scope._vector_table.name
    try:
        assert scope.indexed_files == 2 and temporary_exists(service.engine, table_name) == 1
        assert scope._vector_connection.connection.driver_connection.info.transaction_status == 0
        first = scope.vector([1.0]+[0.0]*1023, limit=5)
        assert [(h["chunk_id"], h["score"]) for h in first] == [(h["chunk_id"], h["score"]) for h in expected]
        assert scope._vector_connection.connection.driver_connection.info.transaction_status == 0
        grant(client, "captured", docs["a.md"], allowed=False)
        grant(client, "captured", docs["b.md"], allowed=False)
        with service.job_transaction() as session:
            for row in session.scalars(select(ChunkEmbedding)):
                row.embedding = [0.0, 1.0]+[0.0]*1022
        assert scope.vector([1.0]+[0.0]*1023, limit=5) == first
        newer = RequestScope.from_service(service, Actor("captured"))
        try:
            assert newer.eligible_files == 0 and newer.vector([1.0]+[0.0]*1023) == []
        finally:
            newer.close()
    finally:
        scope.close()
    assert temporary_exists(service.engine, table_name) == 0


def test_pg_snapshot_capture_failure_rolls_back_and_releases_lease(hybrid_service, monkeypatch):
    _, service, _ = hybrid_service
    indexed_documents(service, {"a.md": "# Needle\n\nneedle fixed.\n"})
    checked_out = service.engine.pool.checkedout()
    with service.engine.connect() as conn:
        old = conn.scalar(text("SELECT count(*) FROM pg_class WHERE relname LIKE 'noodle_vector_%'"))
    def fail(self):
        raise KnowledgeError("FIXTURE_ABORT", "synthetic capture failure", 503)
    monkeypatch.setattr(RequestScope, "__post_init__", fail)
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "FIXTURE_ABORT"):
        RequestScope.from_service(service, Actor())
    assert service.engine.pool.checkedout() == checked_out
    with service.engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM pg_class WHERE relname LIKE 'noodle_vector_%'")) == old


def test_search_finally_releases_snapshot_on_success_denial_and_provider_failure(hybrid_service, monkeypatch):
    from noodlekb.rag_search import search_knowledge
    from test_rag_search import FakeSelection
    _, service, provider = hybrid_service
    indexed_documents(service, {"a.md": "# Needle\n\nneedle fixed condition.\n"})
    service.answer_client, service.allow_generation_cloud = FakeSelection(), True
    captured, original = [], RequestScope.from_service
    def capture(cls, *args, **kwargs):
        scope = original(*args, **kwargs)
        captured.append(scope)
        return scope
    monkeypatch.setattr(RequestScope, "from_service", classmethod(capture))
    checked_out = service.engine.pool.checkedout()
    for outcome, expected in (("success", None), ("denied", "EMBEDDING_NOT_AUTHORIZED"),
                              ("failed", "EMBEDDING_PROVIDER_HTTP_ERROR")):
        service.embedding_before_send = (lambda *args: False) if outcome == "denied" else None
        provider.fail = outcome == "failed"
        if expected is None:
            result, _ = search_knowledge(service, "needle", preset="fast", allow_evidence_cloud=True)
            assert result["status"] == "matched" and result["results"]
        else:
            with pytest.raises(KnowledgeError, check=lambda error: error.code == expected):
                search_knowledge(service, "needle", preset="fast", allow_evidence_cloud=True)
        scope = captured[-1]
        assert scope._vector_connection is None
        assert temporary_exists(service.engine, scope._vector_table.name) == 0
        assert service.engine.pool.checkedout() == checked_out
    assert len(captured) == 3
