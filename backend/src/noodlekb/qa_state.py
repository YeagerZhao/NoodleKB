"""Reuse current search visibility when checking an entire answer delivery."""
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .models import ChunkEmbedding, KnowledgeChunk, SourceFile
from .retrieval import _candidate_is_current, _current_conditions, _joined_query, check_retrieval_scope


def verify_current(service, matches, actor, prefix, kind, search_result):
    check_retrieval_scope(service, actor)
    from .search_presets import verify_preset_current
    verify_preset_current(service, search_result)
    from .rerank_retrieval import verify_rerank_current
    verify_rerank_current(service, search_result, actor, prefix, kind)
    if service.index_profile.hash != search_result["index_profile_hash"]:
        raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "证据索引已变化，请重新提问。", 409)
    for candidate in matches:
        if not _candidate_is_current(service, candidate, actor, prefix, kind):
            raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "证据权限或当前版本已变化，请重新提问。", 409)
    vector = search_result.get("vector")
    if not vector or not vector.get("query_embedding_requested"):
        return
    client = service.embedding_client
    profile = vector["profile_hash"]
    if client is None or client.config.profile_hash != profile or not service.allow_query_cloud:
        raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "向量配置已变化，请重新提问。", 409)
    contributing = {m["chunk_id"] for m in matches if search_result["actual_mode"] == "vector"
                    or m.get("route_ranks", {}).get("vector") is not None}
    if contributing:
        with Session(service.engine) as session:
            valid = set(session.scalars(_joined_query(KnowledgeChunk.chunk_id).join(
                ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id,
            ).where(*_current_conditions(actor, prefix, kind, service.index_profile.hash),
                    KnowledgeChunk.chunk_id.in_(contributing),
                    ChunkEmbedding.embedding_profile_hash == profile,
                    SourceFile.vector_view_id == KnowledgeChunk.view_id,
                    SourceFile.vector_profile_hash == profile)))
        if valid != contributing:
            raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "向量索引已变化，请重新提问。", 409)
