"""Build outside write transactions; publish one complete current file at a time."""

import hashlib
import math
from datetime import datetime, timezone
from time import perf_counter

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .access import OWNER
from .embeddings import EmbeddingError
from .errors import KnowledgeError
from .indexing import normalize_prefix, prefix_filter
from .markdown import markdown_lines
from .models import ChunkEmbedding, FileRevision, KnowledgeChunk, ParsedView, SourceFile
from .retrieval import _fragment_matches


def _configured(service, client, config):
    service._require_running()
    if (service.embedding_client is not client or client.config != config
            or service.index_profile.hash != config.chunk_profile):
        raise KnowledgeError("INDEX_INPUT_CHANGED", "向量配置已变化，未发布本次索引。", 409)


def _load(service, session, file_id, prefix, client, config):
    _configured(service, client, config)
    file = session.get(SourceFile, file_id)
    if (file is None or file.withdrawn_at is not None or file.observation_error
            or file.status not in {"PARSED", "READY"}
            or file.indexed_profile_hash != service.index_profile.hash):
        raise KnowledgeError("INDEX_INPUT_CHANGED", "资料输入已变化，未发布本次索引。", 409)
    if prefix and file.path_key != prefix and not file.path_key.startswith(prefix + "/"):
        raise KnowledgeError("INDEX_SCOPE_CHANGED", "资料已移出指定目录。", 409)
    revision = session.get(FileRevision, file.observed_revision_id) if file.observed_revision_id else None
    view = session.get(ParsedView, file.indexed_view_id) if file.indexed_view_id else None
    if (revision is None or revision.file_id != file_id or view is None
            or view.revision_id != revision.revision_id or view.status != "PARSED"
            or service._default_parsed_view(session, revision.revision_id, file.kind).view_id != view.view_id):
        raise KnowledgeError("INDEX_INPUT_CHANGED", "资料输入已变化，未发布本次索引。", 409)
    service._snapshot_bytes(revision)
    chunks = list(session.scalars(select(KnowledgeChunk).where(
        KnowledgeChunk.view_id == view.view_id,
    ).order_by(KnowledgeChunk.ordinal, KnowledgeChunk.chunk_id)))
    if any(chunk.index_profile_hash != config.chunk_profile
           or chunk.revision_id != revision.revision_id for chunk in chunks):
        raise KnowledgeError("INDEX_INPUT_CHANGED", "切片配置已变化。", 409)
    inputs = []
    for chunk in chunks:
        text = service.index_profile.embedding_input(view.title, chunk.section_path, chunk.text)
        inputs.append({"chunk_id": chunk.chunk_id, "text": chunk.text, "locator": chunk.locator,
                       "input": text, "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    return {"file_id": file_id, "revision_id": revision.revision_id, "view_id": view.view_id,
            "content_sha256": revision.content_sha256, "chunks": inputs}, file


def _verify(service, state):
    """Reopen the pinned source once per check, then verify every local page/line anchor."""
    if not state["chunks"]:
        return
    source = service.read_revision(file_id=state["file_id"], revision_id=state["revision_id"],
                                   view_id=state["view_id"], actor=OWNER)
    pages = {}
    if "blocks" in source:
        for block in source["blocks"]:
            pages.setdefault(block["page"], []).append(block)
    else:
        lines = markdown_lines(source["text"], keepends=True)
    for chunk in state["chunks"]:
        try:
            locator = chunk["locator"]
            if "blocks" in source:
                page = locator["page"]
                if type(page) is not int or not 1 <= page <= source["page_count"]:
                    raise ValueError
                document = {"blocks": pages[page]}
            else:
                start, end = locator["line_start"], locator["line_end"]
                if ("page" in locator or type(start) is not int or type(end) is not int
                        or not 1 <= start <= end <= len(lines)):
                    raise ValueError
                document = {"text": "".join(lines[start - 1:end])}
            matches = _fragment_matches(document, locator, chunk["text"])
        except (KeyError, TypeError, ValueError):
            matches = False
        if not matches:
            raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "切片与固定原文不一致。", 409)


def _recheck(service, state, prefix, client, config, *, published=False):
    with Session(service.engine) as session:
        current, file = _load(service, session, state["file_id"], prefix, client, config)
        reusable = not published or _published(session, state, file, config.profile_hash)
    if current != state or not reusable:
        raise KnowledgeError("INDEX_INPUT_CHANGED", "完整切片输入已变化。", 409)
    _verify(service, state)


def _published(session, state, file, profile_hash):
    if file.vector_view_id != state["view_id"] or file.vector_profile_hash != profile_hash:
        return False
    expected = {chunk["chunk_id"]: (profile_hash, chunk["input_sha256"]) for chunk in state["chunks"]}
    rows = session.execute(select(ChunkEmbedding.chunk_id, ChunkEmbedding.embedding_profile_hash,
                                  ChunkEmbedding.input_sha256).where(ChunkEmbedding.chunk_id.in_(expected)))
    return {chunk_id: (profile, digest) for chunk_id, profile, digest in rows} == expected


def _publish(service, state, vectors, prefix, client, config):
    _recheck(service, state, prefix, client, config)
    with service.job_transaction() as session:
        current, file = _load(service, session, state["file_id"], prefix, client, config)
        if current != state:
            raise KnowledgeError("INDEX_INPUT_CHANGED", "完整切片输入已变化。", 409)
        if _published(session, state, file, config.profile_hash):
            return "unchanged"
        session.execute(delete(ChunkEmbedding).where(ChunkEmbedding.chunk_id.in_(
            [chunk["chunk_id"] for chunk in state["chunks"]],
        )))
        for chunk, vector in zip(state["chunks"], vectors, strict=True):
            session.add(ChunkEmbedding(chunk_id=chunk["chunk_id"], embedding_profile_hash=config.profile_hash,
                                       input_sha256=chunk["input_sha256"], embedding=vector,
                                       created_at=datetime.now(timezone.utc)))
        session.flush()
        file.vector_view_id, file.vector_profile_hash = state["view_id"], config.profile_hash
    return "indexed"


def _numeric_usage(usage):
    return {key: value for key, value in usage.items()
            if type(value) is int or (type(value) is float and math.isfinite(value))} if isinstance(usage, dict) else {}


def _embed(service, state, prefix, client, config, calls):
    vectors = []
    for start in range(0, len(state["chunks"]), 10):
        texts = [chunk["input"] for chunk in state["chunks"][start:start + 10]]
        guard_error, started, response = None, None, None

        def before_send():
            nonlocal guard_error, started
            try:
                _recheck(service, state, prefix, client, config)
                budget = getattr(service, "embedding_before_send", None)
                if budget is not None and budget("document", texts) is False:
                    return False
                # A budget hook can change settings; check again before the actual send.
                if budget is not None:
                    _recheck(service, state, prefix, client, config)
                started = perf_counter()
            except KnowledgeError as error:
                guard_error = error
                raise

        try:
            response = client.embed(texts, before_send=before_send, purpose="document")
        except EmbeddingError:
            if guard_error is not None:
                raise guard_error from None
            raise
        finally:
            if started is not None:
                calls.append({"file_id": state["file_id"], "input_count": len(texts),
                              "usage": (_numeric_usage(response.usage) or "unknown") if response else "unknown",
                              "elapsed_seconds": response.elapsed_seconds if response else perf_counter() - started})
        vectors.extend(response.vectors)
    return vectors


def index_embeddings(service, prefix=None, allow_cloud=False, actor=OWNER, *, source=None):
    """Owner explicitly authorizes this fixed provider and each file's current input."""
    service._require_running()
    if not actor.is_owner or allow_cloud is not True:
        raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "建立向量索引需要本人明确允许本次外发。", 403)
    client = service.embedding_client
    if client is None:
        raise KnowledgeError("EMBEDDING_NOT_CONFIGURED", "尚未配置向量服务。", 503)
    config = client.config
    if config.chunk_profile != service.index_profile.hash:
        raise KnowledgeError("EMBEDDING_PROFILE_MISMATCH", "向量与切片配置不一致。", 409)
    prefix = normalize_prefix(prefix)
    with Session(service.engine) as session:
        query = select(SourceFile.file_id, SourceFile.observed_revision_id, SourceFile.indexed_view_id,
                       SourceFile.indexed_profile_hash, SourceFile.status, SourceFile.observation_error).where(
                           SourceFile.withdrawn_at.is_(None))
        if source:
            query = query.where(SourceFile.file_id == source[0], SourceFile.observed_revision_id == source[1],
                                SourceFile.indexed_view_id == source[2])
        if prefix:
            query = query.where(prefix_filter(prefix))
        candidates = list(session.execute(query.order_by(SourceFile.path_key)))
    result = {"embedding_profile_hash": config.profile_hash, "index_profile_hash": config.chunk_profile,
              "indexed_count": 0, "unchanged_count": 0, "skipped_count": 0, "errors": [], "calls": []}
    for file_id, revision_id, view_id, profile, status, error in candidates:
        if (not revision_id or not view_id or profile != config.chunk_profile
                or status not in {"PARSED", "READY"} or error):
            result["skipped_count"] += 1
            continue
        try:
            with Session(service.engine) as session:
                state, file = _load(service, session, file_id, prefix, client, config)
                if (state["revision_id"], state["view_id"], file.indexed_profile_hash) != (revision_id, view_id, profile):
                    raise KnowledgeError("INDEX_INPUT_CHANGED", "资料已偏离本次许可的修订或索引视图。", 409)
                reusable = _published(session, state, file, config.profile_hash)
            _verify(service, state)
            if not state["chunks"]:
                result["skipped_count"] += 1
                continue
            if reusable:
                _recheck(service, state, prefix, client, config, published=True)
                outcome = "unchanged"
            else:
                vectors = _embed(service, state, prefix, client, config, result["calls"])
                outcome = _publish(service, state, vectors, prefix, client, config)
            result[outcome + "_count"] += 1
        except (KnowledgeError, EmbeddingError) as error:
            if error.code == "SERVICE_NOT_READY":
                raise
            result["errors"].append({"file_id": file_id, "code": error.code})
    result["known_usage"] = {}
    result["usage_complete"] = all(call["usage"] != "unknown" for call in result["calls"])
    for call in result["calls"]:
        for key, value in _numeric_usage(call["usage"]).items():
            result["known_usage"][key] = result["known_usage"].get(key, 0) + value
    return result
