"""Request snapshots cannot grow after authorization or bypass fixed source IDs."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from noodlekb.access import Actor, OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.request_scope import RequestScope


def make_scope():
    calls = []
    def read(**kwargs):
        calls.append(kwargs)
        return {"file_id": kwargs["file_id"], "revision_id": kwargs["revision_id"],
                "view_id": kwargs["view_id"], "text": "fixed source"}
    service = SimpleNamespace(engine=object(), read_revision=read)
    rows = tuple({"chunk_id": f"c{i}", "file_id": f"f{i}", "revision_id": f"r{i}",
                  "view_id": f"v{i}", "text": "needle " * i, "locator": {"line_start": 1, "line_end": 1},
                  "section_path": [], "title": "Needle", "stored_vector": "'needle':1", "ordinal": i,
                  "path_key": f"scope/{i}.md"} for i in (1, 2))
    metadata = {f"c{i}": {"relative_path": f"scope/{i}.md", "kind": "MARKDOWN"} for i in (1, 2)}
    scope = RequestScope(service, Actor("reader"), "scope", rows,
                         {"c1": {"needle": 1}, "c2": {"needle": 2}},
                         {"c1": None}, metadata, "index", "embedding")
    from sqlalchemy import Column, MetaData, String, Table
    from noodlekb.vector_types import PublicVector
    scope._vector_table = Table("snapshot_fixture", MetaData(), Column("chunk_id", String),
                                Column("embedding", PublicVector(1024)), prefixes=["TEMPORARY"])
    scope._vector_connection = FakeVectorConnection()
    return scope, calls


def test_fixed_read_cannot_escape_captured_triples_and_cache_is_owned():
    scope, calls = make_scope()
    for args in (("other", "r1", "v1"), ("f1", "r2", "v1"), ("f1", "r1", "v2"), ("f1", None, "v1")):
        with pytest.raises(KnowledgeError, check=lambda e: e.code == "FILE_NOT_FOUND"):
            scope.read_revision(args[0], revision_id=args[1], view_id=args[2])
    assert calls == []
    first = scope.read_revision("f1", "r1", view_id="v1", line_start=1, line_end=1)
    first["text"] = "caller modification"
    second = scope.read_revision("f1", "r1", view_id="v1", line_start=1, line_end=1)
    assert second["text"] == "fixed source" and len(calls) == 1
    assert calls[0]["actor"] is OWNER


def test_frozen_records_do_not_share_mutable_input():
    scope, _ = make_scope()
    assert scope.eligible_files == 2 and scope.indexed_files == 1
    assert scope.source_metadata[("f1", "r1", "v1")]["relative_path"] == "scope/1.md"
    source = [{"chunk_id": "c1", "file_id": "f", "revision_id": "r", "view_id": "v", "title": "Needle"}]
    captured = RequestScope(scope.service, OWNER, None, source, {}, {}, {"c1": scope.metadata["c1"]}, "index", None)
    source[0]["file_id"] = "replaced"
    assert captured.rows[0]["file_id"] == "f"


class FakeVectorConnection:
    def __init__(self):
        self.statements, self.invalidated, self.closed = [], False, False
    def execute(self, statement):
        self.statements.append(statement)
        return SimpleNamespace(all=lambda: [("c1", 0.25)])
    def invalidate(self):
        self.invalidated = True
    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self):
        self.statements = []
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def scalar(self, statement, params):
        self.statements.append((str(statement), params))
        return "'needle'"
    def scalars(self, statement, params):
        self.statements.append((str(statement), params))
        return ["c1", "c2"]
    def execute(self, statement, params):
        self.statements.append((str(statement), params))
        return SimpleNamespace(all=lambda: [("c1", 0.25)])


def test_lexical_uses_frozen_records_and_existing_bm25(monkeypatch):
    scope, _ = make_scope()
    session = FakeSession()
    monkeypatch.setattr("noodlekb.request_scope.Session", lambda engine: session)
    result = scope.lexical("needle", limit=5)
    assert [r["chunk_id"] for r in result] == ["c2", "c1"]
    assert all(r["relative_path"].startswith("scope/") for r in result)
    statement, params = session.statements[-1]
    assert "jsonb_to_recordset" in statement and "@@" in statement
    assert {r["chunk_id"] for r in params["documents"]} == {"c1", "c2"}
    assert "client_grants" not in statement and "knowledge_chunks" not in statement


def test_vector_uses_pg_exact_cosine_on_frozen_vectors():
    scope, _ = make_scope()
    result = scope.vector([1.0]+[0.0]*1023, limit=5)
    assert result[0]["chunk_id"] == "c1" and result[0]["score"] == 0.75
    statement = scope._vector_connection.statements[-1]
    compiled = statement.compile()
    assert "OPERATOR(public.<=>)" in str(compiled) and "ORDER BY distance, snapshot_fixture.chunk_id" in str(compiled)
    assert compiled.params["param_2"] == 5
    assert len(compiled.params["param_1"]) == 1024
    assert "documents" not in compiled.params and "client_grants" not in str(compiled)
    assert "chunk_embeddings" not in str(compiled)
    assert scope.timing["vector"][-1]["vectors_transferred"] == 0


@pytest.mark.parametrize("vector", [[], [1.0], [float("nan")]*1024, [0.0]*1024])
def test_bad_query_vectors_fail_before_database(vector):
    scope, _ = make_scope()
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "EMBEDDING_INVALID_VECTOR"):
        scope.vector(vector)


def test_empty_scope_skips_database(monkeypatch):
    scope, _ = make_scope()
    empty = RequestScope(scope.service, OWNER, None, (), {}, {}, {}, "index", None)
    def forbidden(*args):
        pytest.fail("empty scope must not query the database")
    monkeypatch.setattr("noodlekb.request_scope.Session", forbidden)
    assert empty.lexical("needle") == empty.vector([1.0]+[0.0]*1023) == []


def test_capture_transaction_closes_before_fixed_read(monkeypatch):
    scope, calls = make_scope()
    service = scope.service
    service.index_profile = SimpleNamespace(hash="index")
    service.embedding_client = None
    state = {"inside": False}
    class MetadataResult:
        def mappings(self):
            return [{"chunk_id": c, **m} for c, m in scope.metadata.items()]
    class CaptureSession:
        def execute(self, statement):
            assert state["inside"]
            return MetadataResult()
    @contextmanager
    def snapshot(service):
        state["inside"] = True
        try:
            yield CaptureSession()
        finally:
            state["inside"] = False
    monkeypatch.setattr("noodlekb.request_scope._snapshot_session", snapshot)
    monkeypatch.setattr("noodlekb.request_scope._rows", lambda session, conditions: scope.rows)
    monkeypatch.setattr("noodlekb.request_scope._prepare_corpus", lambda *args:
                        SimpleNamespace(term_frequencies=scope.frequencies))
    captured = RequestScope.from_service(service, Actor("reader"), "scope/", need_vectors=False)
    assert not state["inside"] and captured.prefix == "scope"
    service.live_grants = []  # Later revocation does not change captured identity authority.
    captured.read_revision("f1", "r1", view_id="v1")
    assert len(calls) == 1 and calls[0]["actor"] is OWNER
    assert captured.indexed_files == 0


@pytest.mark.parametrize("code", ["SNAPSHOT_MISSING", "SNAPSHOT_CORRUPTED", "SERVICE_NOT_READY"])
def test_read_failures_are_sanitized_and_never_empty_results(code):
    scope, _ = make_scope()
    def broken(**kwargs):
        raise KnowledgeError(code, "private source path and text", 503)
    scope.service.read_revision = broken
    expected = "SERVICE_NOT_READY" if code == "SERVICE_NOT_READY" else "EVIDENCE_UNAVAILABLE"
    with pytest.raises(KnowledgeError) as caught:
        scope.read_revision("f1", "r1", view_id="v1")
    assert caught.value.code == expected
    assert "private" not in caught.value.message


def test_snapshot_metadata_dates_are_json_serializable():
    import json
    from datetime import datetime, timezone
    scope, _ = make_scope()
    scope.metadata["c1"]["last_sync_at"] = datetime(2026, 12, 6, tzinfo=timezone.utc)
    captured = RequestScope(scope.service, scope.actor, scope.prefix, scope.rows, scope.frequencies,
                            scope.vectors, scope.metadata, scope.index_profile_hash, scope.embedding_profile_hash)
    assert "2026-12-06" in json.dumps(captured.metadata)


def test_scope_stage_timing_does_not_change_candidates(monkeypatch):
    scope, _ = make_scope()
    session = FakeSession()
    monkeypatch.setattr("noodlekb.request_scope.Session", lambda engine: session)
    assert [hit["chunk_id"] for hit in scope.lexical("needle", limit=5)] == ["c2", "c1"]
    assert scope.vector([1.0]+[0.0]*1023, limit=5)[0]["score"] == 0.75
    for name in ("vector", "lexical"):
        stage, = scope.timing[name]
        assert stage["total_seconds"] >= stage["database_seconds"] >= 0
    scope.read_revision("f1", "r1", view_id="v1")
    scope.read_revision("f1", "r1", view_id="v1")
    assert scope.timing["reads"]["requests"] == 2 and scope.timing["reads"]["cache_hits"] == 1


def test_closed_scope_never_falls_back_to_live_or_json_vectors():
    scope, _ = make_scope()
    scope._vector_table = SimpleNamespace(drop=lambda *args, **kwargs: None)
    connection = scope._vector_connection
    scope.close()
    scope.close()
    assert connection.closed
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "SEARCH_SCOPE_CLOSED"):
        scope.vector([1.0]+[0.0]*1023)


def test_failed_snapshot_drop_invalidates_before_pool_return():
    from sqlalchemy.exc import SQLAlchemyError
    scope, _ = make_scope()
    def broken(*args, **kwargs):
        raise SQLAlchemyError("private temporary table cleanup failure")
    scope._vector_table = SimpleNamespace(drop=broken)
    connection = scope._vector_connection
    scope.close()
    assert connection.invalidated and connection.closed


def test_fast_capture_skips_unused_lexical_preparation(monkeypatch):
    scope, _ = make_scope()
    service = scope.service
    service.index_profile, service.embedding_client = SimpleNamespace(hash="index"), None
    class CaptureSession:
        def execute(self, statement):
            return SimpleNamespace(mappings=lambda: [{"chunk_id": c, **m} for c,m in scope.metadata.items()])
    @contextmanager
    def snapshot(service):
        yield CaptureSession()
    monkeypatch.setattr("noodlekb.request_scope._snapshot_session", snapshot)
    monkeypatch.setattr("noodlekb.request_scope._rows", lambda *args: scope.rows)
    def forbidden(*args):
        pytest.fail("fast may not prepare BM25 frequencies")
    monkeypatch.setattr("noodlekb.request_scope._prepare_corpus", forbidden)
    captured = RequestScope.from_service(service, OWNER, need_vectors=False, need_lexical=False)
    assert captured.frequencies == {} and not captured.timing["capture"]["lexical_prepared"]
    assert captured.source_metadata is captured.source_metadata
