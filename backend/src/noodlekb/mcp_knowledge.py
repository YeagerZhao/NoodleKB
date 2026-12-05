"""Thin two-tool adapters over the existing authorized evidence services."""
from sqlalchemy.orm import Session

from .access import require_read
from .context_service import retrieve_context
from .errors import KnowledgeError
from .mcp_policy import profile_for, select_preset
from .models import ParsedView, SourceFile
from .source_refs import make_source_ref, parse_source_ref

class PolicyBoundService:
    """A request-local view: existing outbound guards also recheck client policy.

    No shared hooks are overwritten. Immutable config can only be replaced by
    trusted application code; a replacement is noticed before send/delivery.
    """
    def __init__(self, app, actor, profile):
        self._app, self._actor, self._profile = app, actor, profile
        self._service = app.state.service

    def __getattr__(self, name):
        return getattr(self._service, name)

    def _require_running(self):
        self._service._require_running()
        if profile_for(self._app, self._actor) != self._profile:
            raise KnowledgeError("MCP_POLICY_CHANGED", "客户端检索许可已变化，请重新查询。", 409)

    def search(self, *args, **kwargs):
        from .retrieval import search
        return search(self, *args, **kwargs)

    def read_revision(self, *args, **kwargs):
        self._require_running()
        result = self._service.read_revision(*args, **kwargs)
        self._require_running()
        return result


def source_name(service, actor, identity):
    with Session(service.engine) as session:
        require_read(session, actor, identity["file_id"], identity["revision_id"], identity["view_id"])
        view = session.get(ParsedView, identity["view_id"])
        file = session.get(SourceFile, identity["file_id"])
        return view.title or file.relative_path


def search_evidence(app, actor, query, prefix=None, preset=None):
    profile = profile_for(app, actor)
    selected = select_preset(profile, preset)
    service = PolicyBoundService(app, actor, profile)
    kwargs = {"mode": "lexical"} if selected == "local_bm25" else {"preset": selected}
    result = retrieve_context(service, query, prefix=prefix, top_k=5, actor=actor,
        allow_query_cloud=selected != "local_bm25", allow_rerank_cloud=selected == "enhanced",
        expansion="none", **kwargs)
    hits = {h["chunk_id"]: h for h in result["retrieval"]["matches"]}
    evidence = []
    for unit in result["context"]["units"]:
        citation = unit["citation"]
        args = citation["read_args"]
        location = {k: args[k] for k in ("page", "line_start", "line_end") if k in args}
        hit = next((hits[c] for c in unit["origin_chunk_ids"] if c in hits), None)
        name = (hit.get("title") or hit["relative_path"]) if hit else source_name(service, actor, args)
        evidence.append({"text": unit["text"], "source_name": name,
            "source_ref": make_source_ref(args["file_id"], args["revision_id"], args["view_id"], location)})
    warnings = []
    if result["retrieval"].get("vector", {}).get("status") == "partial":
        warnings.append("当前授权范围内部分资料的向量索引尚未就绪，结果可能不完整。")
    if result["context"]["audit"].get("dropped_chunk_ids"):
        warnings.append("部分候选因上下文预算未提供，当前证据可能不完整。")
    if not evidence:
        warnings.append("本次检索未取得可用证据，不能据此断言整个知识库没有答案。")
    service._require_running()
    return {"evidence": evidence} | ({"warnings": warnings} if warnings else {})


def read_source(app, actor, source_ref, location=None):
    service = app.state.service
    args = parse_source_ref(source_ref, location)
    document = service.read_revision(**args, actor=actor)
    name = source_name(service, actor, args)
    service._require_running()
    position = {k: args[k] for k in ("page", "line_start", "line_end") if k in args}
    return {"text": document["text"], "source_name": name,
        "source_ref": make_source_ref(args["file_id"], args["revision_id"], args["view_id"], position)}
