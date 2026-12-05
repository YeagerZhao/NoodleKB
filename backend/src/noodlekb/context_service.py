"""Trusted single-search context retrieval, independent of answer generation."""
from time import perf_counter

from .access import OWNER
from .errors import KnowledgeError
from .indexing import normalize_prefix
from .qa_context import build_context, reference_count, validate_expansion
from .qa_state import verify_current


def context_counter(service):
    tokenizer = getattr(service.index_profile, "tokenizer", None)
    return service.answer_token_counter or (tokenizer.count if tokenizer is not None else reference_count)


def assemble_context(service, search_result, actor, prefix, kind, counter, *, budget=6000, expansion="none", counter_identity=None):
    """Only an in-process trusted search result belongs here, never client JSON."""
    verify_current(service, search_result["matches"], actor, prefix, kind, search_result)
    try:
        context = build_context(service, search_result["matches"], actor, counter, budget, expansion=expansion,
                                counter_identity=counter_identity)
    except KnowledgeError:
        # A revoked fixed read must not bypass the same current-state diagnosis.
        verify_current(service, search_result["matches"], actor, prefix, kind, search_result)
        raise
    verify_current(service, search_result["matches"], actor, prefix, kind, search_result)
    return context


def retrieve_context(service, query, prefix=None, kind=None, top_k=5, *, actor=OWNER,
                     mode=None, allow_query_cloud=False, allow_rerank_cloud=False, expansion="none", preset=None):
    service._require_running()
    validate_expansion(expansion)
    if any(type(value) is not bool for value in (allow_query_cloud, allow_rerank_cloud)):
        raise KnowledgeError("INVALID_PERMISSION", "外发许可必须为布尔值。", 422)
    if type(top_k) is not int or not 1 <= top_k <= 5:
        raise KnowledgeError("INVALID_RANGE", "上下文 top_k 须为1至5。", 422)
    prefix = normalize_prefix(prefix)
    started = perf_counter()
    found = service.search(query, prefix=prefix, kind=kind, top_k=top_k, actor=actor, mode=mode,
                           allow_cloud=allow_query_cloud, allow_rerank_cloud=allow_rerank_cloud, preset=preset)
    search_seconds = perf_counter()-started
    context = assemble_context(service, found, actor, prefix, kind, context_counter(service), expansion=expansion)
    return {"query": query, "retrieval": found, "context": context,
            "timing": {"search_seconds": search_seconds, "total_seconds": perf_counter()-started}}
