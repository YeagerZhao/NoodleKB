"""One scoped evidence service shared by MCP and future in-process agents."""
from time import perf_counter

from .access import OWNER
from .answers import AnswerClient, AnswerConfig
from .context_service import context_counter
from .embeddings import EmbeddingError
from .errors import KnowledgeError
from .hybrid import rrf_merge
from .qa_context import build_context, count_tokens
from .query_planning import plan_query
from .request_scope import RequestScope
from .reranking import RerankError
from .semantic_evidence import SYSTEM_PROMPT, evidence_result, messages_for, select_evidence
from .vector_retrieval import merged_query_vector


def planner_client(service):
    client = getattr(service, "planning_client", None)
    if client is not None:
        return client
    translation = service.translation_client
    if translation is None:
        raise KnowledgeError("PLAN_NOT_CONFIGURED", "增强档尚未配置查询规划服务。", 503)
    cfg = translation.config
    return AnswerClient(AnswerConfig(cfg.api_key, cfg.base_url, model=cfg.model,
        provider_id=cfg.provider_id))


def _permission(hook, *args):
    return lambda: hook(*args) if hook is not None else True


def _round_robin(routes):
    results, seen = [], {}
    for rank in range(5):
        for part, route in enumerate(routes):
            if rank >= len(route):
                continue
            hit = route[rank]
            cid = hit["chunk_id"]
            if cid in seen:
                seen[cid]["query_parts"].append(part)
            else:
                value = dict(hit, query_parts=[part])
                seen[cid] = value
                results.append(value)
    return results


def retrieve_parts(scope, parts, embedding, reranker, service, counter):
    """Bounded L20/V20 -> RRF20 -> rerank5 for every actual subquestion."""
    routes, audit = [], []
    for part in parts:
        texts = list(dict.fromkeys([part["zh"], part["en"]]))
        try:
            embedded = embedding.embed(texts, purpose="query", before_send=
                _permission(service.embedding_before_send, "query", texts))
        except EmbeddingError as error:
            raise KnowledgeError(error.code.upper(), "查询向量暂不可用。", 503) from None
        vectors = scope.vector(merged_query_vector(embedded.vectors), limit=20)
        lexical = scope.lexical(part["zh"], translation=part["en"], limit=20)
        pool = rrf_merge(lexical, vectors, k=10, limit=20, weights=(2.0, 3.0))
        if pool:
            docs = [service.index_profile.embedding_input(scope.source_metadata[(h["file_id"], h["revision_id"], h["view_id"])]["title"],
                    h["section_path"], h["text"]) for h in pool]
            try:
                ranked = reranker.rank(part["question"], docs, token_counter=counter,
                    before_send=_permission(service.rerank_before_send, part["question"], docs))
            except RerankError as error:
                raise KnowledgeError(error.code.upper(), "增强档重排暂不可用。", 503) from None
            # The provider adapter owns response parsing; retain the established
            # deterministic score/chunk-ID ordering used by the product preset.
            indices = sorted(ranked.order, key=lambda i: (-ranked.scores[i], pool[i]["chunk_id"]))
            hits = [pool[i] | {"score": ranked.scores[i]} for i in indices[:5]]
            rerank = {"usage": ranked.usage, "seconds": ranked.elapsed_seconds}
        else:
            hits, rerank = [], {"usage": "not_requested", "seconds": 0}
        routes.append(hits)
        audit.append({"part": part, "lexical": lexical, "vector": vectors, "pool": pool,
                      "matches": hits, "embedding_usage": embedded.usage, "rerank": rerank})
    return _round_robin(routes), audit


def search_knowledge(service, query, prefix=None, *, preset="fast", actor=OWNER,
                     allow_evidence_cloud=False, scope=None, planning=True, expansion="passage"):
    """Return (minimal wire result, private diagnostic trace). No autonomous retries.

    Permissions/configurations are captured at entry, not re-authorized after
    each model. Hooks can still refuse outbound calls, e.g. for a cost budget.
    """
    started = perf_counter()
    service._require_running()
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise KnowledgeError("INVALID_QUERY", "查询须为1至512个字符的非空文本。", 422)
    if preset not in {"fast", "enhanced", "local_bm25"}:
        raise KnowledgeError("INVALID_SEARCH_PRESET", "未知检索档位。", 422)
    cloud = preset != "local_bm25"
    embedding, answer, reranker = service.embedding_client, service.answer_client, service.rerank_client
    if cloud:
        if not service.allow_query_cloud:
            raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "尚未允许查询向量外发。", 403)
        if not allow_evidence_cloud or not service.allow_generation_cloud:
            raise KnowledgeError("EVIDENCE_NOT_AUTHORIZED", "尚未允许本客户端发送正文进行证据判断。", 403)
        if embedding is None or answer is None:
            raise KnowledgeError("EVIDENCE_NOT_CONFIGURED", "尚未配置向量或证据判断服务。", 503)
    if preset == "enhanced":
        if not service.allow_translation_cloud or not service.allow_rerank_cloud:
            raise KnowledgeError("ENHANCED_NOT_AUTHORIZED", "尚未允许查询规划及正文重排外发。", 403)
        if reranker is None:
            raise KnowledgeError("RERANK_NOT_CONFIGURED", "尚未配置重排服务。", 503)
        planner = planner_client(service) if planning else None
    scope = scope or RequestScope.from_service(service, actor, prefix, need_vectors=cloud)
    counter = context_counter(service)
    audit = {"preset": preset, "query": query, "index_profile_hash": scope.index_profile_hash,
             "eligible_files": scope.eligible_files, "indexed_files": scope.indexed_files}
    if cloud and scope.eligible_files and not scope.indexed_files:
        raise KnowledgeError("VECTOR_INDEX_NOT_READY", "获准资料尚无可用向量索引。", 409)
    if not scope.eligible_files:
        return {"status": "no_match", "results": []}, audit | {"total_seconds": perf_counter()-started}
    if preset == "local_bm25":
        matches = scope.lexical(query, limit=5)
    elif preset == "fast":
        texts = [query]
        try:
            embedded = embedding.embed(texts, purpose="query", before_send=
                _permission(service.embedding_before_send, "query", texts))
        except EmbeddingError as error:
            raise KnowledgeError(error.code.upper(), "查询向量暂不可用。", 503) from None
        matches = scope.vector(embedded.vectors[0], limit=5)
        audit["embedding_usage"] = embedded.usage
    else:
        if planning:
            parts, plan = plan_query(planner, query, before_send=
                _permission(service.translation_before_send, query), counter=counter)
            audit["planning"] = plan
        else:
            # Controlled original-query baseline: same bilingual route, no split
            # or rewrite. Its translated text must be actually obtained/cached
            # for this exact query, never substituted from a different question.
            from .query_translation import TranslationError
            try:
                translated = service.translation_client.translate(query, before_send=
                    _permission(service.translation_before_send, query))
            except TranslationError as error:
                raise KnowledgeError(error.code.upper(), "查询翻译暂不可用。", 503) from None
            import re
            zh, en = ((query, translated.text) if re.search(r"[\u4e00-\u9fff]", query) else (translated.text, query))
            parts = [{"question": query, "zh": zh, "en": en}]
            audit["translation"] = {"usage": translated.usage, "seconds": translated.elapsed_seconds}
        matches, routes = retrieve_parts(scope, parts, embedding, reranker, service, counter)
        audit["routes"] = routes
    audit["matches"] = matches
    budget = 6000
    if cloud:
        reserved = count_tokens(counter, SYSTEM_PROMPT) + count_tokens(counter, query) + answer.config.max_output_tokens + 1024
        budget = min(6000, answer.config.input_token_limit - reserved)
        if budget < 0:
            raise KnowledgeError("EVIDENCE_INPUT_TOO_LONG", "问题及输出预留超过模型输入预算。", 422)
    context = build_context(scope, matches, actor, counter, budget=budget, expansion=expansion)
    for unit in context["units"]:
        citation = unit["citation"]
        metadata = scope.source_metadata[tuple(citation[k] for k in ("file_id", "revision_id", "view_id"))]
        unit["source_path"] = metadata["relative_path"]
        unit["section_path"] = next((h["section_path"] for h in matches if h["chunk_id"] in unit["origin_chunk_ids"]), [])
    audit["context"] = context
    if matches and not context["units"]:
        raise KnowledgeError("EVIDENCE_BUDGET_TOO_SMALL", "候选超过本次上下文预算，未作无匹配判断。", 422)
    if cloud:
        result, selection = select_evidence(answer, query, context, counter=counter,
            before_send=_permission(service.answer_before_send, messages_for(query, context["units"])))
        audit["selection"] = selection
    else:
        # No implicit cloud enablement and no fake semantic completeness claim.
        result = {"status": "retrieved" if context["units"] else "no_match",
                  "results": [evidence_result(unit, []) for unit in context["units"][:5]]}
    audit["total_seconds"] = perf_counter()-started
    return result, audit
