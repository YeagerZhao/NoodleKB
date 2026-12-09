"""D1a model-free evidence adapters for a server-authenticated workbench actor."""

from dataclasses import replace

from .context_service import assemble_context, context_counter
from .errors import KnowledgeError

MAX_SOURCES = 20
SOURCE_KEYS = ("file_id", "revision_id", "view_id")
DEFAULT_EVIDENCE_BUDGET = 12_000


def _selection(actor, selected_sources):
    # Only an authenticated, unscoped actor enters this adapter. Never replace
    # an existing restriction with a broader set.
    if (actor.fixed_retrieval is not None or actor.folder_retrieval is not None
            or actor.selected_retrieval is not None):
        raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "需要未经检索范围转换的登录身份。", 422)
    if (not isinstance(selected_sources, (list, tuple))
            or not 1 <= len(selected_sources) <= MAX_SOURCES):
        raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "请选择 1 至 20 份固定版本资料。", 422)
    for source in selected_sources:
        if (not isinstance(source, tuple) or len(source) != len(SOURCE_KEYS)
                or any(not isinstance(value, str) or not value.strip() or len(value) > 36
                       for value in source)):
            raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "资料必须指定文件、版本和解析视图。", 422)
    return tuple(sorted(set(selected_sources)))


def search_in_scope(service, actor, selected_sources, query, *, top_k=5,
                    budget=DEFAULT_EVIDENCE_BUDGET):
    """Search current indexed sources only, then assemble verified fragments."""
    scope = _selection(actor, selected_sources)
    scoped_actor = replace(actor, selected_retrieval=scope)
    if type(top_k) is not int or not 1 <= top_k <= 5:
        raise KnowledgeError("INVALID_RANGE", "检索证据数量必须为 1 至 5。", 422)
    if type(budget) is not int or budget <= 0:
        raise KnowledgeError("INVALID_CONTEXT_BUDGET", "证据预算必须为正整数。", 422)
    found = service.search(query, top_k=top_k, actor=scoped_actor, mode="lexical",
                           allow_cloud=False, allow_rerank_cloud=False)
    allowed = set(scope)
    if any(tuple(hit[key] for key in SOURCE_KEYS) not in allowed for hit in found["matches"]):
        raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "检索证据不属于选定范围。", 409)
    context = assemble_context(
        service, found, scoped_actor, None, None, context_counter(service), budget=budget,
    )
    evidence = []
    for unit in context["units"]:
        citation = unit["citation"]
        evidence.append({"evidence_id": citation["citation_id"], "quote": unit["text"],
                         "locator": citation["locator"],
                         **{key: citation[key] for key in SOURCE_KEYS}})
    return {"evidence": evidence, "ranked_hit_count": len(found["matches"]),
            "budget_limited": bool(context["audit"]["dropped_chunk_ids"])}


def read_source_page(service, actor, selected_sources, source, physical_page):
    """Read one authorized PDF page from its exact snapshot, not the live file."""
    scope = _selection(actor, selected_sources)
    if source not in scope:
        raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "原页不属于本轮选定资料。", 422)
    if type(physical_page) is not int or physical_page < 1:
        raise KnowledgeError("INVALID_RANGE", "PDF 物理页码必须为正整数。", 400)
    identity = dict(zip(SOURCE_KEYS, source, strict=True))
    document = service.read_revision(**identity, page=physical_page, actor=actor)
    if (any(document.get(key) != value for key, value in identity.items())
            or document.get("page") != physical_page):
        raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "回读未返回选定的原文版本及页码。", 409)
    return {**identity, "physical_page": physical_page, "page_count": document["page_count"],
            "blocks": [{"locator": {"page": physical_page, "block_id": block["block_id"]},
                        "quote": block["text"]} for block in document["blocks"]]}
