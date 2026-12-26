"""Scoped evidence shared by MCP and the in-process workbench agent."""
from time import perf_counter

from .access import OWNER
from .answers import AnswerClient, AnswerConfig
from .context_service import context_counter
from .embeddings import EmbeddingError
from .errors import KnowledgeError
from .evidence_selection import select_matches
from .provider_http import public_error_message
from .qa_context import assemble_units, build_context
from .query_planning import plan_query
from .part_retrieval import _round_robin, guarded_hook, retrieve_parts
from .retrieval import _distinct_page_hits
from .part_evidence import select_part_evidence
from .request_scope import RequestScope
from .semantic_evidence import evidence_result

MCP_FAST_MIN_SCORE = 0.60


def planner_client(service):
    client = getattr(service, "planning_client", None)
    if client is not None:
        return client
    translation = service.translation_client
    if translation is None:
        raise KnowledgeError("PLAN_NOT_CONFIGURED", "增强档尚未配置查询规划服务。", 503)
    cfg = translation.config
    borrow = getattr(translation, "borrow_http_client", None)
    if borrow is None:
        raise KnowledgeError("PLAN_NOT_CONFIGURED", "规划服务需要共享连接，或显式配置规划客户端。", 503)
    return AnswerClient(AnswerConfig(cfg.api_key, cfg.base_url, model=cfg.model,
        provider_id=cfg.provider_id), http_client=borrow())


def _permission(hook, *args):
    return lambda: hook(*args) if hook is not None else True


def _wire_result(preset, questions, selected, *, status=None):
    """Question IDs denote result routes, never a guarantee of complete answers."""
    results = [{"text": item["text"], "question_ids": list(item["supports"]),
                "source_path": item["source_path"], "source_ref": item["source_ref"]}
               for item in selected]
    state = status if status is not None else ("matched" if results else "no_match")
    return {"preset": preset, "status": "no_results" if state == "no_match" else state,
            "questions": list(questions), "results": results}


def selected_units(audit):
    """Recover only delivered evidence, with internal block/line locators for citations."""
    units = audit.get("context", {}).get("units", [])
    if not units or audit["preset"] == "fast":
        return units
    by_id = {u["citation"]["citation_id"]: u for u in units}
    return [by_id[key] for key in audit["selection"]["selected_ids"]]


def search_knowledge(service, query, prefix=None, *, preset="fast", actor=OWNER,
                     allow_evidence_cloud=False, scope=None, planning=True, expansion="passage", guard=None):
    """Return (minimal wire result, private diagnostic trace). Provider retries are bounded; no search-loop retry.

    MCP uses entry-time authorization. A workbench guard also checks the live
    turn and source versions before every outbound send, including retries.
    """
    started = perf_counter()
    timing = {key: 0.0 for key in ("scope_seconds", "planning_seconds", "embedding_seconds", "vector_seconds",
              "lexical_seconds", "fusion_seconds", "rerank_seconds", "retrieval_seconds", "context_seconds", "selection_seconds")}
    service._require_running()
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise KnowledgeError("INVALID_QUERY", "查询须为1至512个字符的非空文本。", 422)
    if preset not in {"fast", "enhanced"}:
        raise KnowledgeError("INVALID_SEARCH_PRESET", "未知检索档位。", 422)
    embedding, answer, reranker = service.embedding_client, service.answer_client, service.rerank_client
    if not service.allow_query_cloud:
        raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "尚未允许查询向量外发。", 403)
    if preset == "enhanced" and (not allow_evidence_cloud or not service.allow_generation_cloud):
        raise KnowledgeError("EVIDENCE_NOT_AUTHORIZED", "尚未允许本客户端发送正文进行证据判断。", 403)
    if embedding is None:
        raise KnowledgeError("EMBEDDING_NOT_CONFIGURED", "尚未配置查询向量服务。", 503)
    if preset == "enhanced":
        if answer is None:
            raise KnowledgeError("EVIDENCE_NOT_CONFIGURED", "尚未配置证据判断服务。", 503)
        if not service.allow_translation_cloud or not service.allow_rerank_cloud:
            raise KnowledgeError("ENHANCED_NOT_AUTHORIZED", "尚未允许查询规划及正文重排外发。", 403)
        if reranker is None:
            raise KnowledgeError("RERANK_NOT_CONFIGURED", "尚未配置重排服务。", 503)
        planner = planner_client(service) if planning else None
    compare = (preset == "enhanced" and expansion == "passage" and actor.is_owner
               and 1 < len(actor.selected_retrieval or ()) <= 5)
    owns_scope = scope is None
    stage_started = perf_counter()
    scope = scope or RequestScope.from_service(service, actor, prefix, need_vectors=True,
                                               need_lexical=preset != "fast")
    timing["scope_seconds"] = perf_counter() - stage_started
    try:
        counter = context_counter(service)
        audit = {"preset": preset, "query": query, "index_profile_hash": scope.index_profile_hash,
                 "eligible_files": scope.eligible_files, "indexed_files": scope.indexed_files,
                 "scope_timing": dict(getattr(scope, "timing", {})), "timing": timing}
        if scope.eligible_files and not scope.indexed_files:
            raise KnowledgeError("VECTOR_INDEX_NOT_READY", "获准资料尚无可用向量索引。", 409)
        if not scope.eligible_files:
            timing["other_seconds"] = max(0.0, perf_counter()-started-sum(timing.values()))
            audit["total_seconds"] = perf_counter() - started
            return _wire_result(preset, [query], []), audit
        if preset == "fast":
            stage_started = perf_counter()
            texts = [query]
            try:
                embedded = embedding.embed(texts, purpose="query", before_send=
                    _permission(guarded_hook(service.embedding_before_send, guard), "query", texts))
            except EmbeddingError as error:
                raise KnowledgeError(error.code.upper(), public_error_message(error, "查询向量"), 503) from None
            timing["embedding_seconds"] = perf_counter() - stage_started
            stage_started = perf_counter()
            matches = scope.vector(embedded.vectors[0], limit=5)
            timing["vector_seconds"] = perf_counter() - stage_started
            audit["embedding_usage"] = embedded.usage
        else:
            stage_started = perf_counter()
            translation_hook = guarded_hook(service.translation_before_send, guard)
            if planning:
                parts, plan = plan_query(planner, query, before_send=
                    _permission(translation_hook, query), counter=counter, compare=compare)
                audit["planning"] = plan
            else:
                # Controlled original-query baseline: same bilingual route, no split
                # or rewrite. Its translated text must be actually obtained/cached
                # for this exact query, never substituted from a different question.
                from .query_translation import TranslationError
                try:
                    translated = service.translation_client.translate(query, before_send=
                        _permission(translation_hook, query))
                except TranslationError as error:
                    raise KnowledgeError(error.code.upper(), public_error_message(error, "查询翻译"), 503) from None
                import re
                zh, en = ((query, translated.text) if re.search(r"[\u4e00-\u9fff]", query) else (translated.text, query))
                parts = [{"question": query, "zh": zh, "en": en}]
                audit["translation"] = {"usage": translated.usage, "seconds": translated.elapsed_seconds}
            timing["planning_seconds"] = perf_counter() - stage_started
            matches, routes, retrieval_stats = retrieve_parts(scope, parts, embedding, reranker, service, counter,
                                                              guard=guard)
            audit["routes"] = routes
            audit["retrieval_detail"] = retrieval_stats
            # Enhanced work overlaps: only the group wall belongs in the serial
            # top-level total. Per-operation work remains in retrieval_detail.
            timing["retrieval_seconds"] = retrieval_stats["retrieval_wall_seconds"]
        audit["matches"] = matches
        stage_started = perf_counter()
        if preset == "fast":
            configured = getattr(service, "fast_min_score", None)
            threshold = MCP_FAST_MIN_SCORE if configured is None else configured
            # Reuse score validation, retaining the historical HTTP >= rule.
            admitted, selection = select_matches(matches, preset="fast", threshold=threshold)
            assemble_units(scope, matches, actor)  # A low score cannot hide broken evidence.
            matches = [hit for hit in admitted if hit["score"] > threshold]
            kept = {hit["chunk_id"] for hit in matches}
            audit["score_filter"] = selection | {"comparison": ">",
                "kept_chunk_ids": [hit["chunk_id"] for hit in matches],
                "dropped_chunk_ids": [hit["chunk_id"] for hit in audit["matches"] if hit["chunk_id"] not in kept],
                "threshold_source": "mcp_default" if configured is None else "configured",
                "embedding_profile_hash": getattr(scope, "embedding_profile_hash", None)}
            matches = _distinct_page_hits(matches, 5)
        # For a cross-document workbench question the selector needs the work
        # below a matched heading, before it can judge which source supports it.
        context = build_context(scope, matches, actor, counter, budget=None, expansion=expansion, include_page=compare)
        for unit in context["units"]:
            citation = unit["citation"]
            metadata = scope.source_metadata[tuple(citation[k] for k in ("file_id", "revision_id", "view_id"))]
            unit["source_path"] = metadata["relative_path"]
            unit["section_path"] = next((h["section_path"] for h in matches if h["chunk_id"] in unit["origin_chunk_ids"]), [])
        audit["context"] = context
        timing["context_seconds"] = perf_counter() - stage_started
        if matches and not context["units"]:
            raise KnowledgeError("EVIDENCE_BUDGET_TOO_SMALL", "候选超过本次上下文预算，未作无匹配判断。", 422)
        stage_started = perf_counter()
        if preset == "fast":
            result = _wire_result(preset, [query], [evidence_result(unit, [1]) for unit in context["units"]])
            selection = {"usage": "not_requested", "method": "vector_threshold"}
        else:
            selected, selection = select_part_evidence(answer, query, context, routes, counter=counter,
                                                      before_send=guarded_hook(service.answer_before_send, guard))
            result = _wire_result(preset, [part["question"] for part in parts], selected["results"],
                                  status=selected["status"])
        audit["selection"] = selection
        timing["selection_seconds"] = perf_counter() - stage_started
        audit["total_seconds"] = perf_counter()-started
        timing["other_seconds"] = max(0.0, audit["total_seconds"]-sum(timing.values()))
        return result, audit
    finally:
        cleanup_started = perf_counter()
        if owns_scope:
            scope.close()
        timing["cleanup_seconds"] = perf_counter() - cleanup_started
        if "audit" in locals():
            # The returned dictionary is updated before the finally exits: full
            # service latency includes temporary table cleanup/lease release.
            audit["total_seconds"] = perf_counter() - started
            timing["other_seconds"] = max(0.0, audit["total_seconds"] - sum(
                value for key, value in timing.items() if key != "other_seconds"))
            audit["scope_timing"] = scope.timing
