"""Permission-filtered PostgreSQL lexical search over published view chunks."""

from sqlalchemy import and_, func, literal, select
from sqlalchemy.orm import Session

from .access import OWNER
from .errors import KnowledgeError
from .indexing import INDEX_PROFILE_HASH, SIMPLE_CONFIG, index_documents, normalize_prefix, prefix_filter
from .lexical import query_expression
from .models import ClientGrant, FileRevision, KnowledgeChunk, ParsedView, ReadClient, SourceFile


def _current_conditions(actor, prefix, kind):
    conditions = [
        SourceFile.withdrawn_at.is_(None), SourceFile.observation_error.is_(None),
        SourceFile.status.in_(("PARSED", "READY")), ParsedView.status == "PARSED",
        SourceFile.indexed_view_id == ParsedView.view_id,
        SourceFile.indexed_profile_hash == INDEX_PROFILE_HASH,
        KnowledgeChunk.index_profile_hash == INDEX_PROFILE_HASH,
        KnowledgeChunk.revision_id == ParsedView.revision_id,
        ParsedView.revision_id == FileRevision.revision_id,
        FileRevision.file_id == SourceFile.file_id,
        SourceFile.observed_revision_id == FileRevision.revision_id,
    ]
    if prefix:
        conditions.append(prefix_filter(prefix))
    if kind:
        conditions.append(SourceFile.kind == kind)
    if not actor.is_owner:
        conditions.append(select(ClientGrant.client_id).join(
            ReadClient, ReadClient.client_id == ClientGrant.client_id,
        ).where(
            ClientGrant.client_id == actor.client_id, ReadClient.enabled.is_(True),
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
            *_current_conditions(actor, prefix, kind),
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
    if "page" in locator:
        block = next((item for item in document["blocks"] if item["block_id"] == locator["block_id"]), None)
        if block is None:
            return False
        original = block["text"]
    else:
        original = document["text"]
    if "char_start" in locator:
        original = original[locator["char_start"]:locator["char_end"]]
    return original == text


def search(service, query, prefix=None, kind=None, top_k=5, actor=OWNER):
    """No hidden indexing, query expansion, model calls or autonomous retries."""
    service._require_running()
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise KnowledgeError("INVALID_QUERY", "查询须为1至512个字符的非空文本。", 422)
    if type(top_k) is not int or not 1 <= top_k <= 20:
        raise KnowledgeError("INVALID_RANGE", "top_k 须为1至20。", 422)
    prefix = normalize_prefix(prefix)
    if kind is not None and kind not in {"MARKDOWN", "PDF"}:
        raise KnowledgeError("INVALID_FILTER", "kind 仅支持 MARKDOWN 或 PDF。", 422)
    expression = query_expression(query)
    if not expression:
        raise KnowledgeError("INVALID_QUERY", "查询未包含可检索的词。", 422)
    tsquery = func.to_tsquery(SIMPLE_CONFIG, literal(expression))
    score = func.ts_rank_cd(KnowledgeChunk.lexical, tsquery).label("score")
    with Session(service.engine) as session:
        rows = session.execute(_joined_query(KnowledgeChunk, SourceFile, ParsedView, score).where(
            *_current_conditions(actor, prefix, kind), KnowledgeChunk.lexical.op("@@")(tsquery),
        ).order_by(score.desc(), SourceFile.path_key, KnowledgeChunk.ordinal, KnowledgeChunk.chunk_id).limit(top_k)).all()
        candidates = [{
            "chunk_id": chunk.chunk_id, "file_id": file.file_id,
            "revision_id": chunk.revision_id, "view_id": chunk.view_id,
            "text": chunk.text, "locator": chunk.locator, "section_path": chunk.section_path,
            "score": float(rank),
        } for chunk, file, view, rank in rows]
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
            ).where(*_current_conditions(actor, prefix, kind),
                    KnowledgeChunk.chunk_id.in_([item["chunk_id"] for item in verified]))).all()
        metadata = {row.chunk_id: row for row in current}
        matches = [candidate | {
            "relative_path": metadata[candidate["chunk_id"]].relative_path,
            "kind": metadata[candidate["chunk_id"]].kind,
            "last_sync_at": metadata[candidate["chunk_id"]].last_sync_at.isoformat(),
            "title": metadata[candidate["chunk_id"]].title,
            "index_profile_hash": INDEX_PROFILE_HASH,
        } for candidate in verified if candidate["chunk_id"] in metadata]
    else:
        matches = []
    return {"query": query, "mode": "lexical", "index_profile_hash": INDEX_PROFILE_HASH, "matches": matches}
