"""Exact cosine candidates from the same current, authorized chunk projection."""
import math

from sqlalchemy import Float, func, literal, select
from sqlalchemy.orm import Session

from .embeddings import EmbeddingError
from .errors import KnowledgeError
from .provider_http import public_error_message
from .models import ChunkEmbedding, KnowledgeChunk, SourceFile
from .retrieval import _current_conditions, _joined_query
from .vector_types import PublicVector


def merged_query_vector(vectors):
    """One query vector, or the normalized sum of separately normalized languages."""
    units = []
    for vector in vectors:
        norm = math.hypot(*vector)
        if not math.isfinite(norm) or norm <= 0:
            raise KnowledgeError("EMBEDDING_INVALID_VECTOR", "查询向量无法安全归一化。", 503)
        units.append([v / norm for v in vector])
    if len(units) == 1:
        return vectors[0]
    if len(units) != 2 or len(units[0]) != len(units[1]):
        raise KnowledgeError("EMBEDDING_INVALID_VECTOR", "查询向量数量或维度无效。", 503)
    combined = [a + b for a, b in zip(*units)]
    norm = math.hypot(*combined)
    if not math.isfinite(norm) or norm < 1e-12:
        raise KnowledgeError("EMBEDDING_INVALID_VECTOR", "两语查询向量无法安全合并。", 503)
    return [v / norm for v in combined]


def vector_candidates(service, query, prefix, kind, limit, actor, allow_cloud, *, translate_query=None):
    client = service.embedding_client
    if client is None:
        raise KnowledgeError("EMBEDDING_NOT_CONFIGURED", "尚未配置向量服务。", 503)
    cfg, index_hash = client.config, service.index_profile.hash
    if cfg.chunk_profile != index_hash:
        raise KnowledgeError("EMBEDDING_CONFIGURATION_CHANGED", "向量与切片配置不一致。", 409)
    if not allow_cloud or not service.allow_query_cloud:
        raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "本次查询尚未允许向量外发。", 403)
    conditions = _current_conditions(actor, prefix, kind, index_hash)
    complete = [SourceFile.vector_view_id == KnowledgeChunk.view_id,
                SourceFile.vector_profile_hash == cfg.profile_hash,
                ChunkEmbedding.embedding_profile_hash == cfg.profile_hash]
    base = _joined_query(SourceFile.file_id)
    vector_base = base.join(ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id)
    with Session(service.engine) as session:
        eligible = session.scalar(select(func.count()).select_from(base.where(*conditions).distinct().subquery()))
        covered = session.scalar(select(func.count()).select_from(vector_base.where(*conditions, *complete).distinct().subquery()))
    info = {"profile_hash": cfg.profile_hash, "coverage_scope": "current_authorized_lexical_index",
            "eligible_files": eligible, "indexed_files": covered, "complete": bool(eligible) and covered == eligible,
            "status": "no_current_lexical_sources" if not eligible else ("complete" if covered == eligible else "partial"),
            "usage": "unknown", "embedding_seconds": None}
    if not covered:
        info["query_embedding_requested"] = False
        return [], info

    def still_permitted():
        service._require_running()
        if not service.allow_query_cloud or service.embedding_client is not client or client.config.profile_hash != cfg.profile_hash:
            return False
        with Session(service.engine) as session:
            return session.scalar(vector_base.where(*conditions, *complete).limit(1)) is not None

    texts = [query]
    if translate_query is not None:
        texts.append(translate_query(still_permitted))

    def permit():
        if not still_permitted():
            return False
        if service.embedding_before_send is not None and service.embedding_before_send("query", texts) is False:
            return False
        # A budget hook may run user code; the final outbound boundary rechecks
        # current policy and client grants after the hook, like document indexing.
        return still_permitted()

    try:
        embedded = client.embed(texts, before_send=permit, purpose="query")
    except EmbeddingError as error:
        status = 403 if error.code == "embedding_not_authorized" else 503
        raise KnowledgeError(error.code.upper(), public_error_message(error, "查询向量"), status) from None
    if service.embedding_client is not client or client.config.profile_hash != cfg.profile_hash:
        raise KnowledgeError("EMBEDDING_CONFIGURATION_CHANGED", "向量配置已变化，请重新查询。", 409)
    # The extension lives in public; test schemas intentionally do not add public
    # to search_path. Explicit type/operator qualification preserves that boundary.
    distance = ChunkEmbedding.embedding.op("OPERATOR(public.<=>)", return_type=Float)(
        literal(merged_query_vector(embedded.vectors), type_=PublicVector(1024))).label("distance")
    with Session(service.engine) as session:
        rows = session.execute(_joined_query(KnowledgeChunk, SourceFile, distance).join(
            ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id,
        ).where(*conditions, *complete).order_by(distance, KnowledgeChunk.chunk_id).limit(limit)).all()
        candidates = [{"chunk_id": chunk.chunk_id, "file_id": file.file_id,
                       "revision_id": chunk.revision_id, "view_id": chunk.view_id,
                       "text": chunk.text, "locator": chunk.locator, "section_path": chunk.section_path,
                       "score": 1.0 - float(value)} for chunk, file, value in rows]
    info.update({"usage": embedded.usage, "embedding_seconds": embedded.elapsed_seconds,
                 "query_embedding_requested": True})
    if translate_query is not None:
        info["query_variant"] = "unit-mean-bilingual"
        info["query_input_count"] = 2
    return candidates, info
