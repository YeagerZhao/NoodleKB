"""Permission-filtered PostgreSQL lexical search over published view chunks."""

from sqlalchemy import and_, func, literal, select, tuple_
from sqlalchemy.orm import Session

from .access import grant_conditions, OWNER
from .errors import KnowledgeError
from .indexing import INDEX_PROFILE_HASH, SIMPLE_CONFIG, index_documents, normalize_prefix, prefix_filter
from .lexical import query_expression
from .models import ClientGrant, FileRevision, KnowledgeChunk, ParsedView, ReadClient, SourceFile


def _scope_conditions(actor):
    if actor.selected_retrieval is not None:
        return [tuple_(SourceFile.file_id, FileRevision.revision_id, ParsedView.view_id).in_(actor.selected_retrieval)]
    if actor.fixed_retrieval:
        file_id, revision_id, view_id = actor.fixed_retrieval
        return [SourceFile.file_id == file_id, FileRevision.revision_id == revision_id, ParsedView.view_id == view_id]
    if actor.folder_retrieval:
        return [SourceFile.path_key.startswith(actor.folder_retrieval + "/", autoescape=True)]
    return []


def check_retrieval_scope(service, actor, *, need_index=True):
    # Detect an obsolete selection even if it finds no hits. Never broaden it.
    selected = actor.selected_retrieval
    if selected is None and not actor.fixed_retrieval and not actor.folder_retrieval:
        return
    from .access import require_read
    stale = KnowledgeError("WORKBENCH_SCOPE_CHANGED", "资料范围已经变化或不可访问，请重新选择。", 409)
    with Session(service.engine) as session:
        if selected == ():
            raise stale
        fixed = selected if selected is not None else ((actor.fixed_retrieval,) if actor.fixed_retrieval else ())
        for file_id, revision_id, view_id in fixed:
            row = session.get(SourceFile, file_id)
            if (row is None or row.withdrawn_at or row.observation_error
                    or row.observed_revision_id != revision_id or row.status not in {"PARSED", "READY"}):
                raise stale
            try:
                require_read(session, actor, file_id, revision_id, view_id)
                view = service._default_parsed_view(session, revision_id, row.kind)
            except KnowledgeError:
                raise stale from None
            if view.view_id != view_id or view.status != "PARSED":
                raise stale
            if need_index and (row.indexed_view_id != view_id or row.indexed_profile_hash != service.index_profile.hash):
                raise KnowledgeError("WORKBENCH_INDEX_NOT_READY", "选定版本未建立检索索引，请先完成索引。", 409)
        if fixed:
            return
        # Folder scope must still contain an authorized current source; a deleted
        # directory replaced by a same-name file does not become that file.
        files = select(SourceFile.file_id).where(*_scope_conditions(actor),
            SourceFile.withdrawn_at.is_(None), SourceFile.observation_error.is_(None))
        if not actor.is_owner:
            files = files.where(select(ClientGrant.file_id).join(ReadClient).where(
                ClientGrant.client_id == actor.client_id, ReadClient.enabled.is_(True), *grant_conditions(actor),
                ClientGrant.file_id == SourceFile.file_id,
                ClientGrant.revision_id == SourceFile.observed_revision_id,
            ).exists())
        if session.scalar(files.limit(1)) is None:
            raise stale


def _current_conditions(actor, prefix, kind, profile_hash=INDEX_PROFILE_HASH):
    conditions = [
        SourceFile.withdrawn_at.is_(None), SourceFile.observation_error.is_(None),
        SourceFile.status.in_(("PARSED", "READY")), ParsedView.status == "PARSED",
        SourceFile.indexed_view_id == ParsedView.view_id,
        SourceFile.indexed_profile_hash == profile_hash,
        KnowledgeChunk.index_profile_hash == profile_hash,
        KnowledgeChunk.revision_id == ParsedView.revision_id,
        ParsedView.revision_id == FileRevision.revision_id,
        FileRevision.file_id == SourceFile.file_id,
        SourceFile.observed_revision_id == FileRevision.revision_id,
    ]
    conditions.extend(_scope_conditions(actor))
    if prefix:
        conditions.append(prefix_filter(prefix))
    if kind:
        conditions.append(SourceFile.kind == kind)
    if not actor.is_owner:
        conditions.append(select(ClientGrant.client_id).join(
            ReadClient, ReadClient.client_id == ClientGrant.client_id,
        ).where(
            ClientGrant.client_id == actor.client_id, ReadClient.enabled.is_(True), *grant_conditions(actor),
            ClientGrant.file_id == SourceFile.file_id,
            ClientGrant.revision_id == FileRevision.revision_id,
            ClientGrant.view_id == ParsedView.view_id,
        ).correlate(SourceFile, FileRevision, ParsedView).exists())
    return conditions


def _joined_query(*columns):
    return select(*columns).select_from(KnowledgeChunk).join(
        ParsedView, ParsedView.view_id == KnowledgeChunk.view_id,
    ).join(FileRevision, FileRevision.revision_id == ParsedView.revision_id).join(
        SourceFile, SourceFile.file_id == FileRevision.file_id,
    )


def _candidate_is_current(service, candidate, actor, prefix, kind):
    # A failed historical read can race with revocation or a new source revision.
    # Check visibility again before disclosing even the existence of a fault.
    service._require_running()
    with Session(service.engine) as session:
        return session.scalar(_joined_query(KnowledgeChunk.chunk_id).where(
            *_current_conditions(actor, prefix, kind, service.index_profile.hash),
            KnowledgeChunk.chunk_id == candidate["chunk_id"],
        ).limit(1)) is not None


def _read_args(file_id, revision_id, view_id, locator):
    args = {"file_id": file_id, "revision_id": revision_id, "view_id": view_id}
    if "page" in locator:
        args["page"] = locator["page"]
    else:
        args["line_start"], args["line_end"] = locator["line_start"], locator["line_end"]
    return args


def _fragment_matches(document, locator, text):
    try:
        if "page" in locator:
            blocks = {item["block_id"]: item["text"] for item in document["blocks"]}
            if "parts" in locator:
                if locator.get("joiner") != "\n\n" or not locator["parts"]:
                    return False
                pieces = []
                for part in locator["parts"]:
                    original = blocks[part["block_id"]]
                    start, end = part["char_start"], part["char_end"]
                    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(original):
                        return False
                    pieces.append(original[start:end])
                return locator["joiner"].join(pieces) == text
            original = blocks[locator["block_id"]]
        else:
            original = document["text"]
        if "char_start" in locator:
            original = original[locator["char_start"]:locator["char_end"]]
        return original == text
    except (KeyError, TypeError, IndexError):
        return False


def lexical_candidates(service, query, prefix, kind, top_k, actor):
    from .bm25_retrieval import bm25_candidates
    return bm25_candidates(service, query, prefix, kind, top_k, actor)


def _distinct_page_hits(candidates, limit):
    """Keep the first exact PDF repeat per pinned page, preserving rank and other pages."""
    seen, hits = set(), []
    for item in candidates:
        page = item["locator"].get("page")
        if page is not None:
            key = (item["file_id"], item["revision_id"], item["view_id"], page, item["text"])
            if key in seen:
                continue
            seen.add(key)
        hits.append(item)
        if len(hits) == limit:
            break
    return hits


def search(service, query, prefix=None, kind=None, top_k=5, actor=OWNER, mode=None, allow_cloud=False, allow_rerank_cloud=False, preset=None):
    """No hidden indexing, query expansion, fallback algorithms or search-loop retries."""
    service._require_running()
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise KnowledgeError("INVALID_QUERY", "查询须为1至512个字符的非空文本。", 422)
    if type(top_k) is not int or not 1 <= top_k <= 20:
        raise KnowledgeError("INVALID_RANGE", "top_k 须为1至20。", 422)
    prefix = normalize_prefix(prefix)
    check_retrieval_scope(service, actor)
    if kind is not None and kind not in {"MARKDOWN", "PDF"}:
        raise KnowledgeError("INVALID_FILTER", "kind 仅支持 MARKDOWN 或 PDF。", 422)
    if type(allow_cloud) is not bool:
        raise KnowledgeError("INVALID_PERMISSION", "外发许可必须为布尔值。", 422)
    preset_state, preset_metadata = None, {}
    if preset is not None:
        from .search_presets import validate_preset, preset_candidates
        validate_preset(preset, mode, top_k)
        requested_mode = actual_mode = "vector" if preset == "fast" else "hybrid"
        degraded_reason = None
        candidates, vector_info, rerank_info, rerank_state, preset_state, preset_metadata = preset_candidates(
            service, query, prefix, kind, top_k, actor, allow_cloud, allow_rerank_cloud, preset)
    else:
        # Preserve the pre-vector contract: an omitted mode without query egress
        # permission stays local, even after the owner chooses a semantic preference.
        requested_mode = mode if mode is not None else (service.default_search_mode if allow_cloud else "lexical")
        if requested_mode not in {"lexical", "vector", "hybrid"}:
            raise KnowledgeError("INVALID_SEARCH_MODE", "mode仅支持lexical、vector或hybrid。", 422)
        if type(allow_cloud) is not bool:
            raise KnowledgeError("INVALID_PERMISSION", "外发许可必须为布尔值。", 422)
        from .rerank_retrieval import validate_request, rerank_candidates, SearchResult, verify_rerank_current
        validate_request(service, requested_mode, allow_rerank_cloud)
        actual_mode, degraded_reason, vector_info = requested_mode, None, None
        rerank_info, rerank_state = None, None
        # Only fixed workbench selections. Reuse one ranked pool, before source reads.
        chat = actor.selected_retrieval is not None and requested_mode in {"lexical", "hybrid"} and not allow_rerank_cloud
        pool_size = 20 if chat else top_k
        if requested_mode == "lexical":
            if not query_expression(query):
                raise KnowledgeError("INVALID_QUERY", "查询未包含可检索的词。", 422)
            candidates = lexical_candidates(service, query, prefix, kind, pool_size, actor)
        else:
            from .vector_retrieval import vector_candidates
            vectors, vector_info = vector_candidates(service, query, prefix, kind,
                                                     top_k if requested_mode == "vector" else 20,
                                                     actor, allow_cloud)
            if requested_mode == "vector":
                candidates = vectors
            else:
                from .hybrid import rrf_merge
                lexical = lexical_candidates(service, query, prefix, kind, 20, actor)
                if allow_rerank_cloud:
                    pool, rerank_info, rerank_state = rerank_candidates(service, query, lexical, vectors, actor, prefix, kind, vector_info)
                    candidates = pool[:top_k]
                else:
                    candidates = [item | {"score": item["rrf_score"]} for item in rrf_merge(lexical, vectors, limit=pool_size)]
        if chat:
            candidates = _distinct_page_hits(candidates, top_k)
    verified = []
    for candidate in candidates:
        args = _read_args(candidate["file_id"], candidate["revision_id"], candidate["view_id"], candidate["locator"])
        try:
            document = service.read_revision(**args, actor=actor)
        except KnowledgeError as error:
            if error.code == "SERVICE_NOT_READY":
                raise KnowledgeError("SERVICE_NOT_READY", "资料服务暂不可用。", 503) from None
            if not _candidate_is_current(service, candidate, actor, prefix, kind):
                continue
            raise KnowledgeError("EVIDENCE_UNAVAILABLE", "检索证据暂不可读取。", 503) from None
        if not _fragment_matches(document, candidate["locator"], candidate["text"]):
            if not _candidate_is_current(service, candidate, actor, prefix, kind):
                continue
            raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "检索证据与固定原文不一致。", 409)
        verified.append(candidate | {"read_args": args})
    if verified:
        # A new session/query avoids ORM identity-map caching and sees current
        # grants, disabled clients, moves, withdrawal and observed-revision changes.
        with Session(service.engine) as session:
            current = session.execute(_joined_query(
                KnowledgeChunk.chunk_id, SourceFile.relative_path, SourceFile.kind,
                SourceFile.last_sync_at, ParsedView.title,
            ).where(*_current_conditions(actor, prefix, kind, service.index_profile.hash),
                    KnowledgeChunk.chunk_id.in_([item["chunk_id"] for item in verified]))).all()
        metadata = {row.chunk_id: row for row in current}
        if vector_info is not None and vector_info.get("query_embedding_requested"):
            from .models import ChunkEmbedding
            client = service.embedding_client
            if client is None or client.config.profile_hash != vector_info["profile_hash"] or not service.allow_query_cloud:
                raise KnowledgeError("EMBEDDING_CONFIGURATION_CHANGED", "向量配置已变化，请重新查询。", 409)
            contributing = [item["chunk_id"] for item in verified if item["chunk_id"] in metadata and
                            (requested_mode == "vector" or item.get("route_ranks", {}).get("vector") is not None)]
            if contributing:
                with Session(service.engine) as session:
                    valid_vector_ids = set(session.scalars(_joined_query(KnowledgeChunk.chunk_id).join(
                        ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id,
                    ).where(*_current_conditions(actor, prefix, kind, service.index_profile.hash),
                            KnowledgeChunk.chunk_id.in_(contributing),
                            ChunkEmbedding.embedding_profile_hash == vector_info["profile_hash"],
                            SourceFile.vector_view_id == KnowledgeChunk.view_id,
                            SourceFile.vector_profile_hash == vector_info["profile_hash"])))
                if valid_vector_ids != set(contributing):
                    raise KnowledgeError("EMBEDDING_CONFIGURATION_CHANGED", "向量索引已变化，请重新查询。", 409)
        matches = [candidate | {
            "relative_path": metadata[candidate["chunk_id"]].relative_path,
            "kind": metadata[candidate["chunk_id"]].kind,
            "last_sync_at": metadata[candidate["chunk_id"]].last_sync_at.isoformat(),
            "title": metadata[candidate["chunk_id"]].title,
            "index_profile_hash": service.index_profile.hash,
        } for candidate in verified if candidate["chunk_id"] in metadata]
    else:
        matches = []
    result = {"query": query, "mode": actual_mode, "index_profile_hash": service.index_profile.hash,
              "requested_mode": requested_mode, "actual_mode": actual_mode,
              "degraded_reason": degraded_reason, "matches": matches, **preset_metadata}
    if vector_info is not None:
        result["vector"] = vector_info
    if rerank_info is not None:
        result["rerank"] = rerank_info
        from .rerank_retrieval import SearchResult, verify_rerank_current
        result = SearchResult(result, rerank_state, preset_state)
        verify_rerank_current(service, result, actor, prefix, kind)
    from .search_presets import verify_preset_current
    verify_preset_current(service, result)
    check_retrieval_scope(service, actor)
    return result
