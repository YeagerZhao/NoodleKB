"""Opt-in reranking of the first 20 RRF candidates with live authorization/version checks."""
from copy import deepcopy
from dataclasses import dataclass
import math
from time import perf_counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .hybrid import rrf_merge
from .models import ChunkEmbedding, KnowledgeChunk, ParsedView, SourceFile
from .reranking import RerankError
from .retrieval import _current_conditions, _joined_query, _read_args, _fragment_matches


class SearchResult(dict):
    """Internal state is an attribute, never serialized as candidate-pool content."""
    def __init__(self, values, rerank_state, preset_state=None):
        super().__init__(values)
        self.rerank_state = rerank_state
        self.preset_state = preset_state


@dataclass(frozen=True)
class RerankState:
    client: object
    config: object
    index_profile: str
    counter_setting: object
    pool: list[dict]
    snapshot: list[dict]
    vector_info: dict | None
    embedding_client: object


def validate_request(service, requested_mode, requested):
    if type(requested) is not bool:
        raise KnowledgeError("INVALID_PERMISSION", "重排外发许可必须为布尔值。", 422)
    if not requested:
        return
    if requested_mode != "hybrid":
        raise KnowledgeError("INVALID_RERANK_MODE", "重排仅支持显式 hybrid 检索。", 422)
    if not service.allow_rerank_cloud:
        raise KnowledgeError("RERANK_NOT_AUTHORIZED", "本机尚未允许正文重排外发。", 403)
    if service.rerank_client is None:
        raise KnowledgeError("RERANK_NOT_CONFIGURED", "尚未配置重排服务。", 503)


def _snapshot(service, pool, actor, prefix, kind):
    ids = [candidate["chunk_id"] for candidate in pool]
    with Session(service.engine) as session:
        rows = session.execute(_joined_query(
            KnowledgeChunk.chunk_id, SourceFile.file_id, KnowledgeChunk.revision_id, KnowledgeChunk.view_id,
            KnowledgeChunk.text, KnowledgeChunk.locator, KnowledgeChunk.section_path, ParsedView.title,
        ).where(*_current_conditions(actor, prefix, kind, service.index_profile.hash),
                KnowledgeChunk.chunk_id.in_(ids)).order_by(KnowledgeChunk.chunk_id)).mappings()
        return [dict(row) for row in rows]


def _policy(service, state):
    service._require_running()
    if (not service.allow_rerank_cloud or service.rerank_client is not state.client
            or state.client.config != state.config or service.index_profile.hash != state.index_profile
            or service.rerank_token_counter is not state.counter_setting):
        raise KnowledgeError("RERANK_CONFIGURATION_CHANGED", "重排配置或外发许可已变化，请重新查询。", 409)


def _check(service, state, actor, prefix, kind):
    _policy(service, state)
    if _snapshot(service, state.pool, actor, prefix, kind) != state.snapshot:
        raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排候选的权限、正文或版本已变化，请重新查询。", 409)
    for candidate in state.pool:
        document = service.read_revision(**_read_args(candidate["file_id"], candidate["revision_id"],
            candidate["view_id"], candidate["locator"]), actor=actor)
        if (tuple(document.get(key) for key in ("file_id", "revision_id", "view_id")) !=
                tuple(candidate[key] for key in ("file_id", "revision_id", "view_id"))
                or not _fragment_matches(document, candidate["locator"], candidate["text"])):
            raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排候选与固定原文不一致。", 409)
    vector = state.vector_info
    if vector and vector.get("query_embedding_requested"):
        client = service.embedding_client
        profile = vector["profile_hash"]
        if (client is not state.embedding_client or client is None or client.config.profile_hash != profile
                or not service.allow_query_cloud):
            raise KnowledgeError("RERANK_CONFIGURATION_CHANGED", "向量配置或查询外发许可已变化。", 409)
        ids = {c["chunk_id"] for c in state.pool if c["route_ranks"]["vector"] is not None}
        if ids:
            with Session(service.engine) as session:
                valid = set(session.scalars(_joined_query(KnowledgeChunk.chunk_id).join(
                    ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id,
                ).where(*_current_conditions(actor, prefix, kind, state.index_profile), KnowledgeChunk.chunk_id.in_(ids),
                        ChunkEmbedding.embedding_profile_hash == profile, SourceFile.vector_view_id == KnowledgeChunk.view_id,
                        SourceFile.vector_profile_hash == profile)))
            if valid != ids:
                raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排候选的向量索引已变化。", 409)
    _policy(service, state)
    if _snapshot(service, state.pool, actor, prefix, kind) != state.snapshot:
        raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排候选的权限、正文或版本已变化。", 409)


def rerank_candidates(service, query, lexical, vectors, actor, prefix, kind, vector_info, *, weights=(1.0, 1.0), strict=False):
    validate_request(service, "hybrid", True)
    pool = rrf_merge(lexical, vectors, k=10, limit=20, weights=weights)
    snapshot = _snapshot(service, pool, actor, prefix, kind)
    by_id = {row["chunk_id"]: row for row in snapshot}
    if len(by_id) != len(pool):
        raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排候选的权限或版本已变化。", 409)
    for candidate in pool:
        row = by_id[candidate["chunk_id"]]
        if any(candidate[key] != row[key] for key in ("file_id", "revision_id", "view_id", "text", "locator", "section_path")):
            raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排输入已变化。", 409)
    client = service.rerank_client
    state = RerankState(client, client.config, service.index_profile.hash, service.rerank_token_counter,
                        deepcopy(pool), deepcopy(snapshot), deepcopy(vector_info), service.embedding_client)
    info = {"requested": True, "actual": False, "degraded_reason": None, "profile_hash": client.config.profile_hash,
            "model": client.config.model, "pool_count": len(pool), "usage": "unknown", "elapsed_seconds": None, "rrf_k": 10}
    _check(service, state, actor, prefix, kind)
    if not pool:
        return [], info | {"degraded_reason": "RERANK_EMPTY_POOL"}, state
    documents = [service.index_profile.embedding_input(by_id[c["chunk_id"]]["title"], c["section_path"], c["text"]) for c in pool]
    def permit():
        _check(service, state, actor, prefix, kind)
        if service.rerank_before_send is not None and service.rerank_before_send(query, documents) is False:
            return False
        _check(service, state, actor, prefix, kind)
        return True
    counter = service.rerank_token_counter
    if counter is None:
        tokenizer = service.index_profile.tokenizer
        counter = tokenizer.count if tokenizer is not None else None
    started = perf_counter()
    try:
        ranked = client.rank(query, documents, before_send=permit, token_counter=counter)
        _check(service, state, actor, prefix, kind)
        if (ranked.profile_hash != state.config.profile_hash or len(ranked.order) != len(pool)
                or any(type(i) is not int for i in ranked.order) or set(ranked.order) != set(range(len(pool)))
                or len(ranked.scores) != len(pool)
                or any(type(s) not in (int, float) or not math.isfinite(s) for s in ranked.scores)):
            raise RerankError("rerank_invalid_response")
        ranked_pool = [pool[i] | {"score": ranked.scores[i], "rerank_score": ranked.scores[i]} for i in
                       sorted(ranked.order, key=lambda i: (-ranked.scores[i], pool[i]["chunk_id"]))]
        info.update(actual=True, usage=ranked.usage, elapsed_seconds=ranked.elapsed_seconds)
    except RerankError as error:
        _check(service, state, actor, prefix, kind)
        if error.code == "rerank_not_authorized":
            raise KnowledgeError("RERANK_NOT_AUTHORIZED", "本次重排外发被拒绝。", 403) from None
        if strict:
            raise KnowledgeError(error.code.upper(), "所选增强档重排失败，请稍后重试。", 503) from None
        ranked_pool = [c | {"score": c["rrf_score"]} for c in pool]
        info.update(degraded_reason=error.code.upper(), elapsed_seconds=perf_counter()-started)
    return ranked_pool, info, state


def verify_rerank_current(service, search_result, actor, prefix, kind):
    state = getattr(search_result, "rerank_state", None)
    if state is None:
        if search_result.get("rerank", {}).get("requested"):
            raise KnowledgeError("RERANK_EVIDENCE_CHANGED", "重排候选快照不可用，请重新查询。", 409)
        return
    _check(service, state, actor, prefix, kind)
