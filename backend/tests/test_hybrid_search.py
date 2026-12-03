"""Real PostgreSQL ranking and delivery guards; provider traffic stays in memory."""

from dataclasses import replace
import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.access import Actor
from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig
from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.index_profiles import IndexProfile
from noodlekb.models import ChunkEmbedding, KnowledgeChunk, SourceFile

from test_chunk_candidates import CodePointTokenizer
from test_read_access import app_for, create_client, grant


class SyntheticEmbeddings:
    """Use the real adapter with explicit 1024-dimensional, reproducible vectors."""

    def __init__(self, service):
        self.service = service
        self.calls = []
        self.vectors = {}
        self.fail = False

    def install(self):
        def handler(request):
            payload = json.loads(request.content)
            self.calls.append(payload)
            if self.fail:
                return httpx.Response(503, text="synthetic provider private response")
            data = []
            for number, text in enumerate(payload["input"]):
                coordinates = next((value for marker, value in self.vectors.items()
                                    if marker in text), (1.0, 0.0))
                vector = [float(value) for value in coordinates] + [0.0] * (1024 - len(coordinates))
                data.append({"index": number, "embedding": vector})
            return httpx.Response(200, json={"model": payload["model"], "data": data,
                                             "usage": {"total_tokens": len(data)}})

        self.service.embedding_client = EmbeddingClient(EmbeddingConfig(
            api_key="synthetic-test-key", base_url="https://synthetic.invalid/v1",
            provider_id="synthetic", model="synthetic-1024",
            input_version="title-section-body-v1", chunk_profile=self.service.index_profile.hash,
        ), transport=httpx.MockTransport(handler))
        self.service.allow_query_cloud = True


def indexed_documents(service, documents):
    saved = {}
    for name, text in documents.items():
        path = service.knowledge_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        saved[name] = service.sync_markdown(name)
    lexical = service.index_documents()
    assert lexical["errors"] == [] and lexical["indexed_count"] == len(saved)
    vectors = service.index_embeddings(allow_cloud=True)
    assert vectors["errors"] == [] and vectors["indexed_count"] == len(saved)
    return saved


@pytest.fixture
def hybrid_service(database, roots):
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        provider = SyntheticEmbeddings(service)
        provider.install()
        yield client, service, provider


def test_exact_cosine_and_rrf_return_one_fixed_evidence_per_chunk(hybrid_service):
    _, service, provider = hybrid_service
    provider.vectors = {"VECTOR_A": (0.0, 1.0), "VECTOR_B": (0.8, 0.6),
                        "VECTOR_C": (1.0, 0.0)}
    docs = indexed_documents(service, {
        "a-lexical.md": "# Needle\n\nneedle needle needle VECTOR_A.\n",
        "b-both.md": "# Needle\n\nneedle VECTOR_B.\n",
        "c-vector.md": "# Other\n\nunrelated VECTOR_C.\n",
    })
    provider.calls.clear()
    lexical = service.search("needle", mode="lexical", top_k=3)
    assert [hit["file_id"] for hit in lexical["matches"]] == [
        docs["a-lexical.md"]["file_id"], docs["b-both.md"]["file_id"],
    ]
    assert provider.calls == []
    vector = service.search("needle", mode="vector", allow_cloud=True, top_k=3)
    assert [hit["file_id"] for hit in vector["matches"]] == [
        docs["c-vector.md"]["file_id"], docs["b-both.md"]["file_id"],
        docs["a-lexical.md"]["file_id"],
    ]
    assert [hit["score"] for hit in vector["matches"]] == pytest.approx([1.0, 0.8, 0.0], abs=1e-6)
    hybrid = service.search("needle", mode="hybrid", allow_cloud=True, top_k=3)
    assert [hit["file_id"] for hit in hybrid["matches"]] == [
        docs["a-lexical.md"]["file_id"], docs["b-both.md"]["file_id"],
        docs["c-vector.md"]["file_id"],
    ]
    assert len({hit["chunk_id"] for hit in hybrid["matches"]}) == 3
    first, second, third = hybrid["matches"]
    assert first["route_ranks"] == {"lexical": 1, "vector": 3}
    assert second["route_ranks"] == {"lexical": 2, "vector": 2}
    assert third["route_ranks"] == {"lexical": None, "vector": 1}
    assert [hit["rrf_score"] for hit in hybrid["matches"]] == pytest.approx([
        1 / 61 + 1 / 63, 2 / 62, 1 / 61,
    ])
    for hit in vector["matches"] + hybrid["matches"]:
        read = service.read_revision(**hit["read_args"])
        assert read["text"] == hit["text"]
        assert read["revision_id"] == hit["revision_id"]
        assert read["view_id"] == hit["view_id"]
    assert len(provider.calls) == 2


def test_permission_filter_precedes_top_k_and_revocation_stops_queries(hybrid_service):
    client, service, provider = hybrid_service
    provider.vectors = {"HIDDEN_VECTOR": (1.0, 0.0), "VISIBLE_VECTOR": (0.6, 0.8)}
    docs = indexed_documents(service, {
        "hidden.md": "# Needle\n\nneedle HIDDEN_VECTOR.\n",
        "visible.md": "# Needle\n\nneedle VISIBLE_VECTOR.\n",
    })
    create_client(client, "top-k-reader")
    grant(client, "top-k-reader", docs["visible.md"])
    actor = Actor("top-k-reader")
    best = service.search("needle", mode="vector", allow_cloud=True, top_k=1)
    assert best["matches"][0]["file_id"] == docs["hidden.md"]["file_id"]
    for mode in ("vector", "hybrid"):
        result = service.search("needle", actor=actor, mode=mode, allow_cloud=True, top_k=1)
        assert [hit["file_id"] for hit in result["matches"]] == [docs["visible.md"]["file_id"]]
        assert result["vector"]["eligible_files"] == result["vector"]["indexed_files"] == 1
    provider.calls.clear()
    for local_policy, request_permission in ((True, False), (False, True)):
        service.allow_query_cloud = local_policy
        with pytest.raises(KnowledgeError) as refused:
            service.search("needle", actor=actor, mode="vector", allow_cloud=request_permission)
        assert refused.value.code == "EMBEDDING_NOT_AUTHORIZED" and refused.value.status == 403
        assert provider.calls == []
    service.allow_query_cloud = True
    grant(client, "top-k-reader", docs["visible.md"], allowed=False)
    for mode in ("vector", "hybrid"):
        result = service.search("needle", actor=actor, mode=mode, allow_cloud=True, top_k=1)
        assert result["matches"] == [] and result["vector"]["eligible_files"] == 0
    assert provider.calls == []


def test_update_rechunk_and_withdrawal_never_serve_old_vectors(hybrid_service):
    _, service, provider = hybrid_service
    original = indexed_documents(service, {"guide.md": "# Needle\n\nneedle ORIGINAL_REVISION.\n"})["guide.md"]
    old_hit, = service.search("needle", mode="vector", allow_cloud=True)["matches"]
    path = service.knowledge_root / "guide.md"
    path.write_text("# Needle\n\nneedle NEW_REVISION.\n\n" + "new synthetic context. " * 12, encoding="utf-8")
    current = service.sync_markdown("guide.md")
    assert current["file_id"] == original["file_id"] and current["revision_id"] != original["revision_id"]
    provider.calls.clear()
    assert service.search("needle", mode="vector", allow_cloud=True)["matches"] == []
    assert provider.calls == []
    assert service.index_documents()["errors"] == []
    assert service.search("needle", mode="vector", allow_cloud=True)["matches"] == []
    assert provider.calls == []
    assert service.index_embeddings(allow_cloud=True)["indexed_count"] == 1
    latest = service.search("needle", mode="vector", allow_cloud=True)["matches"]
    assert latest and all(hit["revision_id"] == current["revision_id"] for hit in latest)
    previous_ids = {hit["chunk_id"] for hit in latest}

    tokenizer = CodePointTokenizer()
    tokenizer.identity = "synthetic-codepoint-v1"
    service.index_profile = IndexProfile("structured-token-v1", tokenizer, max_tokens=128, overlap_tokens=16)
    embedding = service.embedding_client
    embedding.config = replace(embedding.config, chunk_profile=service.index_profile.hash)
    rebuilt = service.index_documents()
    assert rebuilt["errors"] == [] and rebuilt["indexed_count"] == 1
    with Session(service.engine) as session:
        chunks = set(session.scalars(select(KnowledgeChunk.chunk_id).where(
            KnowledgeChunk.view_id == current["view_id"],
        )))
        assert chunks and chunks.isdisjoint(previous_ids)
        count = session.scalar(select(func.count()).select_from(ChunkEmbedding).join(
            KnowledgeChunk, KnowledgeChunk.chunk_id == ChunkEmbedding.chunk_id,
        ).where(KnowledgeChunk.view_id == current["view_id"]))
        assert count == 0
        file = session.get(SourceFile, current["file_id"])
        assert file.vector_view_id is None and file.vector_profile_hash is None
    provider.calls.clear()
    assert service.search("needle", mode="vector", allow_cloud=True)["matches"] == []
    assert provider.calls == []
    assert service.index_embeddings(allow_cloud=True)["indexed_count"] == 1
    assert service.search("needle", mode="vector", allow_cloud=True)["matches"]
    path.unlink()
    sync = sync_folder(service)
    assert sync["errors"] == [] and sync["withdrawn"]
    provider.calls.clear()
    assert service.search("needle", mode="vector", allow_cloud=True)["matches"] == []
    assert provider.calls == []
    history = service.read_revision(**old_hit["read_args"])
    assert history["text"] == old_hit["text"] and "ORIGINAL_REVISION" in history["text"]


def test_explicit_provider_failure_errors_but_default_reports_lexical_degradation(hybrid_service):
    _, service, provider = hybrid_service
    indexed_documents(service, {"guide.md": "# Needle\n\nneedle synthetic evidence.\n"})
    provider.calls.clear()
    provider.fail = True
    for mode in ("vector", "hybrid"):
        with pytest.raises(KnowledgeError) as caught:
            service.search("needle", mode=mode, allow_cloud=True)
        assert caught.value.code == "EMBEDDING_PROVIDER_HTTP_ERROR" and caught.value.status == 503
        assert "private response" not in str(caught.value)
    service.default_search_mode = "hybrid"
    result = service.search("needle", allow_cloud=True)
    assert result["requested_mode"] == "hybrid"
    assert result["actual_mode"] == result["mode"] == "lexical"
    assert result["degraded_reason"] == "EMBEDDING_PROVIDER_HTTP_ERROR" and result["matches"]
    assert len(provider.calls) == 3  # One attempt per query, never an automatic retry.


def test_provider_change_after_fixed_read_refuses_delivery(hybrid_service, monkeypatch):
    _, service, _ = hybrid_service
    indexed_documents(service, {"guide.md": "# Needle\n\nneedle synthetic evidence.\n"})
    original_read = service.read_revision

    def change_after_read(*args, **kwargs):
        document = original_read(*args, **kwargs)
        embedding = service.embedding_client
        embedding.config = replace(embedding.config, provider_id="changed-provider")
        return document

    monkeypatch.setattr(service, "read_revision", change_after_read)
    with pytest.raises(KnowledgeError) as caught:
        service.search("needle", mode="vector", allow_cloud=True, top_k=1)
    assert caught.value.code == "EMBEDDING_CONFIGURATION_CHANGED" and caught.value.status == 409


def test_vector_publication_change_after_fixed_read_refuses_delivery(hybrid_service, monkeypatch):
    _, service, _ = hybrid_service
    document = indexed_documents(service, {"guide.md": "# Needle\n\nneedle synthetic evidence.\n"})["guide.md"]
    original_read = service.read_revision

    def unpublish_after_read(*args, **kwargs):
        result = original_read(*args, **kwargs)
        with service.job_transaction() as session:
            session.get(SourceFile, document["file_id"]).vector_view_id = None
        return result

    monkeypatch.setattr(service, "read_revision", unpublish_after_read)
    with pytest.raises(KnowledgeError) as caught:
        service.search("needle", mode="hybrid", allow_cloud=True, top_k=1)
    assert caught.value.code == "EMBEDDING_CONFIGURATION_CHANGED" and caught.value.status == 409


def test_query_budget_hook_cannot_revoke_policy_then_allow_a_request(hybrid_service):
    _, service, provider = hybrid_service
    indexed_documents(service, {"guide.md": "# Needle\n\nneedle synthetic evidence.\n"})
    provider.calls.clear()
    budget_calls = []

    def revoke_query_policy(purpose, texts):
        budget_calls.append((purpose, list(texts)))
        service.allow_query_cloud = False
        return True

    service.embedding_before_send = revoke_query_policy
    with pytest.raises(KnowledgeError) as caught:
        service.search("needle", mode="vector", allow_cloud=True)
    assert caught.value.code == "EMBEDDING_NOT_AUTHORIZED" and caught.value.status == 403
    assert budget_calls == [("query", ["needle"])] and provider.calls == []


def test_revocation_after_fixed_read_removes_evidence_before_delivery(hybrid_service, monkeypatch):
    client, service, provider = hybrid_service
    doc = indexed_documents(service, {"guide.md": "# Needle\n\nneedle SYNTHETIC_SECRET_PHRASE.\n"})["guide.md"]
    create_client(client, "race-reader")
    grant(client, "race-reader", doc)
    original_read = service.read_revision

    def revoke_after_read(*args, **kwargs):
        result = original_read(*args, **kwargs)
        grant(client, "race-reader", doc, allowed=False)
        return result

    monkeypatch.setattr(service, "read_revision", revoke_after_read)
    provider.calls.clear()
    result = service.search("needle", actor=Actor("race-reader"), mode="hybrid", allow_cloud=True)
    assert result["matches"] == [] and "SYNTHETIC_SECRET_PHRASE" not in json.dumps(result)
    assert len(provider.calls) == 1  # Query was authorized before the later revocation.


def test_implicit_preferred_mode_keeps_existing_local_calls_local(hybrid_service):
    _, service, provider = hybrid_service
    indexed_documents(service, {"guide.md": "# Needle\nneedle source evidence.\n"})
    service.default_search_mode = "hybrid"
    provider.calls.clear()
    result = service.search("needle")
    assert result["actual_mode"] == "lexical" and result["matches"]
    assert provider.calls == []
    opted_in = service.search("needle", allow_cloud=True)
    assert opted_in["actual_mode"] == "hybrid" and provider.calls
