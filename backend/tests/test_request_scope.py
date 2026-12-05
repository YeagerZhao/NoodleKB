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
                         {"c1": [1.0]+[0.0]*1023}, metadata, "index", "embedding")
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
    source = [{"chunk_id": "c1", "file_id": "f", "revision_id": "r", "view_id": "v"}]
    captured = RequestScope(scope.service, OWNER, None, source, {}, {}, {}, "index", None)
    source[0]["file_id"] = "replaced"
    assert captured.rows[0]["file_id"] == "f"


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


def test_vector_uses_pg_exact_cosine_on_frozen_vectors(monkeypatch):
    scope, _ = make_scope()
    session = FakeSession()
    monkeypatch.setattr("noodlekb.request_scope.Session", lambda engine: session)
    result = scope.vector([1.0]+[0.0]*1023, limit=5)
    assert result[0]["chunk_id"] == "c1" and result[0]["score"] == 0.75
    statement, params = session.statements[-1]
    assert "OPERATOR(public.<=>)" in statement and "ORDER BY distance, doc.chunk_id" in statement
    assert params["limit"] == 5 and [r["chunk_id"] for r in params["documents"]] == ["c1"]
    assert "client_grants" not in statement and "chunk_embeddings" not in statement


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
