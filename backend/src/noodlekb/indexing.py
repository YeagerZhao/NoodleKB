"""Build a lexical projection, then publish each whole view in one transaction."""

import hashlib
import json
from pathlib import Path, PureWindowsPath
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, func, literal, literal_column, select
from sqlalchemy.orm import Session

from .chunking import CHUNK_PROFILE, chunk_markdown, chunk_pdf
from .errors import KnowledgeError
from .file_lifecycle import path_key
from .lexical import TOKEN_PROFILE, lexical_tokens
from .models import FileRevision, KnowledgeChunk, ParsedView, SourceFile

INDEX_PROFILE = {
    "version": "lexical-v1", "chunking": CHUNK_PROFILE,
    "tokenizer": TOKEN_PROFILE, "max_chunk_chars": 1800,
    "document_input": "title-section-body", "pg_config": "simple",
}
INDEX_PROFILE_HASH = hashlib.sha256(
    json.dumps(INDEX_PROFILE, ensure_ascii=False, sort_keys=True).encode("utf-8")
).hexdigest()
SIMPLE_CONFIG = literal_column("'simple'::regconfig")


def normalize_prefix(prefix):
    if prefix is None or prefix == "":
        return None
    if not isinstance(prefix, str):
        raise KnowledgeError("INVALID_RANGE", "目录范围必须是字符串。", 400)
    candidate = PureWindowsPath(prefix)
    if candidate.anchor or ".." in candidate.parts:
        raise KnowledgeError("PATH_OUT_OF_SCOPE", "只允许资料目录内的相对范围。", 403)
    key = path_key(Path(prefix.replace("\\", "/")).as_posix()).rstrip("/")
    return None if key == "." else key


def prefix_filter(prefix):
    return (SourceFile.path_key == prefix) | SourceFile.path_key.startswith(prefix + "/", autoescape=True)


def _chunk_identity(view_id, ordinal, spec):
    digest = hashlib.sha256(json.dumps(
        {"text": spec.text, "locator": spec.locator, "section_path": spec.section_path},
        ensure_ascii=False, sort_keys=True,
    ).encode("utf-8")).hexdigest()
    return str(uuid5(NAMESPACE_URL, f"noodlekb:{view_id}:{INDEX_PROFILE_HASH}:{ordinal}:{digest}"))


def _publish(service, file_id, document, specs, prefix=None):
    revision_id, view_id = document["revision_id"], document["view_id"]
    ids = [_chunk_identity(view_id, number, spec) for number, spec in enumerate(specs)]
    with service.job_transaction() as session:
        file = session.get(SourceFile, file_id)
        revision = session.get(FileRevision, revision_id)
        view = session.get(ParsedView, view_id)
        if (file is None or file.withdrawn_at is not None or file.observation_error
                or file.observed_revision_id != revision_id or file.status not in {"PARSED", "READY"}
                or revision is None or revision.file_id != file_id
                or revision.content_sha256 != document["content_sha256"]
                or view is None or view.revision_id != revision_id or view.status != "PARSED"):
            raise KnowledgeError("INDEX_INPUT_CHANGED", "资料输入已变化，未发布本次索引。", 409)
        if prefix and file.path_key != prefix and not file.path_key.startswith(prefix + "/"):
            raise KnowledgeError("INDEX_SCOPE_CHANGED", "资料已移出指定目录，未发布本次索引。", 409)
        try:
            current_view = service._default_parsed_view(session, revision_id, file.kind)
        except KnowledgeError:
            raise KnowledgeError("INDEX_INPUT_CHANGED", "当前解析视图已变化，未发布本次索引。", 409) from None
        if current_view.view_id != view_id:
            raise KnowledgeError("INDEX_INPUT_CHANGED", "当前解析视图已变化，未发布本次索引。", 409)
        # Recheck the immutable byte snapshot, not the user's editable original.
        service._snapshot_bytes(revision)
        previous_ids = list(session.scalars(select(KnowledgeChunk.chunk_id).where(
            KnowledgeChunk.view_id == view_id, KnowledgeChunk.index_profile_hash == INDEX_PROFILE_HASH,
        ).order_by(KnowledgeChunk.ordinal)))
        if (file.indexed_view_id == view_id and file.indexed_profile_hash == INDEX_PROFILE_HASH
                and previous_ids == ids):
            return "unchanged"
        session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.view_id == view_id))
        for ordinal, (chunk_id, spec) in enumerate(zip(ids, specs)):
            lexical_text = " ".join(lexical_tokens("\n".join(
                [view.title, *spec.section_path, spec.text],
            )))
            session.add(KnowledgeChunk(
                chunk_id=chunk_id, view_id=view_id, revision_id=revision_id, ordinal=ordinal,
                text=spec.text, locator=spec.locator, section_path=spec.section_path,
                index_profile_hash=INDEX_PROFILE_HASH,
                lexical=func.to_tsvector(SIMPLE_CONFIG, literal(lexical_text)),
            ))
        # Flush before pointer publication; any error rolls back deletions and inserts too.
        session.flush()
        file.indexed_view_id, file.indexed_profile_hash = view_id, INDEX_PROFILE_HASH
    return "indexed"


def index_documents(service, prefix=None):
    """Explicit owner operation; parsing and cloud upload are never started here."""
    service._require_running()
    prefix = normalize_prefix(prefix)
    with Session(service.engine) as session:
        query = select(SourceFile.file_id, SourceFile.observed_revision_id, SourceFile.kind,
                       SourceFile.status, SourceFile.observation_error).where(SourceFile.withdrawn_at.is_(None))
        if prefix:
            query = query.where(prefix_filter(prefix))
        candidates = list(session.execute(query.order_by(SourceFile.path_key)))
    result = {"index_profile_hash": INDEX_PROFILE_HASH, "indexed_count": 0,
              "unchanged_count": 0, "skipped_count": 0, "files": [], "errors": []}
    for file_id, revision_id, kind, status, observation_error in candidates:
        if observation_error or status not in {"PARSED", "READY"} or not revision_id:
            result["skipped_count"] += 1
            continue
        try:
            document = service.read_revision(file_id, revision_id=revision_id)
            if kind == "MARKDOWN":
                specs = chunk_markdown(document["text"], headings=document["headings"], max_chars=1800)
            elif kind == "PDF":
                specs = chunk_pdf(document, max_chars=1800)
            else:
                result["skipped_count"] += 1
                continue
            outcome = _publish(service, file_id, document, specs, prefix=prefix)
            result[outcome + "_count"] += 1
            result["files"].append({"file_id": file_id, "revision_id": revision_id,
                                    "view_id": document["view_id"], "outcome": outcome,
                                    "chunk_count": len(specs)})
        except KnowledgeError as error:
            if error.code == "SERVICE_NOT_READY":
                raise
            result["errors"].append({"file_id": file_id, "code": error.code, "message": error.message})
    return result
