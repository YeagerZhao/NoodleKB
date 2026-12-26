"""Version-pinned evidence adapters for a server-authenticated workbench actor."""

from dataclasses import replace

from sqlalchemy import func, literal, select, tuple_
from sqlalchemy.orm import Session

from .access import require_read
from .indexing import SIMPLE_CONFIG
from .lexical import query_expression
from .models import KnowledgeChunk, ParsedView, SourceFile
from .rag_search import search_knowledge, selected_units
from .retrieval import _current_conditions, _joined_query, _scope_conditions, check_retrieval_scope
from .workbench_discovery import _note_titles

from .context_service import assemble_context, context_counter
from .errors import KnowledgeError

MAX_SOURCES = 20
MAX_SCOPE_SNAPSHOT = 200
SOURCE_KEYS = ("file_id", "revision_id", "view_id")
DEFAULT_EVIDENCE_BUDGET = 12_000


def answer_source_names(service, references):
    """Label only the owner's actual evidence, pinned to the same current file and parsed view."""
    identity = SourceFile.file_id, SourceFile.observed_revision_id, ParsedView.view_id
    query = select(*identity, SourceFile.relative_path).join(
        ParsedView, ParsedView.revision_id == SourceFile.observed_revision_id,
    ).where(tuple_(*identity).in_(list(references)), SourceFile.withdrawn_at.is_(None),
            SourceFile.observation_error.is_(None), ParsedView.status == "PARSED")
    names = {}
    with Session(service.engine) as session:
        for file_id, revision_id, view_id, path in session.execute(query):
            ref = file_id, revision_id, view_id
            leaf = path.replace("\\", "/").rsplit("/", 1)[-1].strip()
            if ref in references and leaf and not any(key in leaf for key in ref):
                names[str(references[ref])] = leaf[:96]
    return names


def _selection(actor, selected_sources):
    # Only an authenticated, unscoped actor enters this adapter. Never replace
    # an existing restriction with a broader set.
    if (actor.fixed_retrieval is not None or actor.folder_retrieval is not None
            or actor.selected_retrieval is not None):
        raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "需要未经检索范围转换的登录身份。", 422)
    if (not isinstance(selected_sources, (list, tuple))
            or not 1 <= len(selected_sources) <= MAX_SCOPE_SNAPSHOT):
        raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "请选择 1 至 20 份固定版本资料。", 422)
    for source in selected_sources:
        if (not isinstance(source, tuple) or len(source) != len(SOURCE_KEYS)
                or any(not isinstance(value, str) or not value.strip() or len(value) > 36
                       for value in source)):
            raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "资料必须指定文件、版本和解析视图。", 422)
    return tuple(sorted(set(selected_sources)))


def generation_source(service, actor, scope):
    scoped = replace(actor, selected_retrieval=_selection(actor, scope))
    check_retrieval_scope(service, scoped, need_index=False)
    with Session(service.engine) as session:
        source = session.get(SourceFile, scope[0][0])
        if source and source.kind == "PDF":
            return {"source": dict(zip(SOURCE_KEYS, scope[0])), "label": source.relative_path}


def snapshot_scope(service, actor, selection):
    """Resolve a folder or explicit library selection to fixed, readable views."""
    with Session(service.engine) as session:
        rows = session.execute(select(SourceFile.file_id, SourceFile.observed_revision_id,
                                      SourceFile.indexed_view_id).join(
            ParsedView, ParsedView.view_id == SourceFile.indexed_view_id,
        ).where(*_scope_conditions(selection), SourceFile.withdrawn_at.is_(None),
                SourceFile.observation_error.is_(None), SourceFile.status.in_(("PARSED", "READY")),
                ParsedView.revision_id == SourceFile.observed_revision_id,
                ParsedView.status == "PARSED",
                SourceFile.indexed_profile_hash == service.index_profile.hash)
            .order_by(SourceFile.file_id))
        result = []
        for row in rows:
            ref = tuple(row)
            try:
                require_read(session, actor, *ref)
            except KnowledgeError:
                continue
            result.append(ref)
            if len(result) > MAX_SCOPE_SNAPSHOT:
                raise KnowledgeError("CHAT_SCOPE_TOO_LARGE", "可检索资料超过 200 份，请选更小的文件夹。", 422)
        return tuple(result)


def matching_source_ids(service, actor, selected_sources, query):
    """Filter a bounded plan by file. Ranked excerpts can omit entire matching files."""
    service._require_running()
    scoped = replace(actor, selected_retrieval=_selection(actor, selected_sources))
    check_retrieval_scope(service, scoped)
    if not isinstance(query, str) or len(query) > 512 or not (expression := query_expression(query)):
        raise KnowledgeError("INVALID_QUERY", "请提供 1 至 512 字符的有效检索词。", 422)
    with Session(service.engine) as session:
        return set(session.scalars(_joined_query(SourceFile.file_id).where(
            *_current_conditions(scoped, None, None, service.index_profile.hash),
            KnowledgeChunk.lexical.op("@@")(func.to_tsquery(SIMPLE_CONFIG, literal(expression))),
        ).distinct()))


def lookup_in_scope(service, actor, selected_sources, query, target):
    scoped = replace(actor, selected_retrieval=_selection(actor, selected_sources))
    if target == "notes":
        return _note_titles(service, scoped, query)
    found = service.search(query, top_k=5, actor=scoped, mode="lexical",
                           allow_cloud=False, allow_rerank_cloud=False)
    keys = (*SOURCE_KEYS, "title", "relative_path", "kind", "text", "locator")
    return [{key: hit[key] for key in keys} for hit in found["matches"]]


def _evidence(units, scope):
    allowed = set(scope)
    evidence = []
    for unit in units:
        citation = unit["citation"]
        if tuple(citation[key] for key in SOURCE_KEYS) not in allowed:
            raise KnowledgeError("ANSWER_EVIDENCE_CHANGED", "检索证据不属于选定范围。", 409)
        evidence.append({"evidence_id": citation["citation_id"], "quote": unit["text"],
                         "locator": citation["locator"],
                         **{key: citation[key] for key in SOURCE_KEYS}})
    return evidence


def search_preset_in_scope(service, actor, selected_sources, query, preset, guard):
    """Only called with the preset authorized for this turn by the HTTP adapter."""
    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "只有本人可授权云检索。", 403)
    scope = _selection(actor, selected_sources)
    scoped = replace(actor, selected_retrieval=scope)

    def live():
        guard()
        check_retrieval_scope(service, scoped)

    live()
    result, audit = search_knowledge(service, query, actor=scoped, preset=preset,
                                     allow_evidence_cloud=preset == "enhanced", guard=live)
    live()
    found = {"evidence": _evidence(selected_units(audit), scope), "budget_limited": False,
             "retrieval": {"mode": preset, "status": result["status"],
                           "complete": audit["indexed_files"] == audit["eligible_files"]}}
    # Keep G2's own three-way judgement. A Fast hit has no semantic verdict.
    if preset == "enhanced" and audit["eligible_files"]:
        found["coverage"] = [
            dict(id=i, question=p["question"], status=p["status"])
            for i, p in enumerate(audit["selection"]["parts"], 1)
        ]
    return found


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
    return {"evidence": _evidence(context["units"], scope), "ranked_hit_count": len(found["matches"]),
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


def overview_evidence(service, actor, scope, guard):
    """One bounded opening excerpt per version for a cross-document overview."""
    _selection(actor, scope)
    with Session(service.engine) as session:
        kinds = dict(session.execute(select(SourceFile.file_id, SourceFile.kind).where(
            SourceFile.file_id.in_([ref[0] for ref in scope]))).all())
    result = []
    for index, ref in enumerate(scope, 1):
        guard()
        identity = dict(zip(SOURCE_KEYS, ref, strict=True))
        if kinds.get(ref[0]) == "PDF":
            blocks = read_source_page(service, actor, scope, ref, 1)["blocks"]
            quote = "\n".join(b["quote"] for b in blocks if b["quote"].strip())[:1200]
            if quote:
                result.append({**identity, "evidence_id": f"S{index}", "quote": quote,
                               "locator": {"page": 1}})
        else:
            doc = service.read_revision(**identity, actor=actor)
            quote = doc["text"][:1200].strip()
            if quote:
                result.append({**identity, "evidence_id": f"S{index}", "quote": quote,
                               "locator": {"line_start": 1, "line_end": len(doc["text"][:1200].splitlines())}})
    return result
