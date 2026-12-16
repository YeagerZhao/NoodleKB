"""Small note input contract and fixed-source boundary checks."""

import hashlib
import json

from sqlalchemy.orm import Session

from .access import OWNER
from .errors import KnowledgeError
from .models import FileRevision, ParsedView, SourceFile
from .note_files import normalize_note_path


MAX_NOTE_BYTES = 5 * 1024 * 1024


def require_owner(actor):
    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "保存和管理笔记需要本人凭证。", 403)


def bounded_string(value, field, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise KnowledgeError("INVALID_NOTE_INPUT", f"{field} 格式或长度无效。", 422)
    return value


def _validate_binding(source_file_id, source_revision_id, source_view_id, source_scope):
    for field, value in (("source_file_id", source_file_id), ("source_revision_id", source_revision_id),
                         ("source_view_id", source_view_id)):
        bounded_string(value, field, 36)
    if not isinstance(source_scope, dict):
        raise KnowledgeError("INVALID_SOURCE_SCOPE", "必须指定原文行段或物理页段。", 422)
    valid_keys = ({"line_start", "line_end"}, {"page_start", "page_end"})
    if set(source_scope) not in valid_keys or any(type(value) is not int or value < 1 for value in source_scope.values()):
        raise KnowledgeError("INVALID_SOURCE_SCOPE", "原文范围必须是从 1 开始的完整闭区间。", 422)
    first, last = ((source_scope["line_start"], source_scope["line_end"]) if "line_start" in source_scope
                   else (source_scope["page_start"], source_scope["page_end"]))
    if first > last:
        raise KnowledgeError("INVALID_SOURCE_SCOPE", "原文范围起点不能大于终点。", 422)


def prepare_input(service, *, idempotency_key, relative_path, title, markdown,
                  source_file_id, source_revision_id, source_view_id, source_scope,
                  note_id=None, base_revision_id=None, standalone=False):
    bounded_string(idempotency_key, "idempotency_key", 128)
    bounded_string(relative_path, "relative_path", 4096)
    bounded_string(title, "title", 256)
    if standalone:
        if any(value is not None for value in (source_file_id, source_revision_id, source_view_id, source_scope)):
            raise KnowledgeError("INVALID_NOTE_SOURCE", "独立笔记不能绑定来源。", 422)
    else:
        _validate_binding(source_file_id, source_revision_id, source_view_id, source_scope)
    if note_id is not None:
        bounded_string(note_id, "note_id", 36)
        bounded_string(base_revision_id, "base_revision_id", 36)
    if not isinstance(markdown, str) or "\0" in markdown:
        raise KnowledgeError("INVALID_NOTE_INPUT", "笔记正文必须是不含空字符的 Markdown 文本。", 422)
    try:
        data = markdown.encode("utf-8")
    except UnicodeEncodeError:
        raise KnowledgeError("INVALID_NOTE_INPUT", "笔记正文必须是有效 UTF-8 文本。", 422) from None
    if len(data) > MAX_NOTE_BYTES:
        raise KnowledgeError("NOTE_TOO_LARGE", "笔记正文上限为 5 MiB。", 413)
    payload = {
        "relative_path": normalize_note_path(service, relative_path), "title": title,
        "source_file_id": source_file_id, "source_revision_id": source_revision_id,
        "source_view_id": source_view_id, "source_scope": None if standalone else dict(source_scope),
        "content_sha256": hashlib.sha256(data).hexdigest(), "byte_size": len(data),
    }
    if standalone:
        payload["kind"] = "STANDALONE"
    digest_input = payload | {"note_id": note_id, "base_revision_id": base_revision_id}
    digest = hashlib.sha256(json.dumps(digest_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return data, payload, digest


def validate_source(service, payload):
    """Check attribution identity/range, without claiming semantic faithfulness."""
    if payload.get("kind") == "STANDALONE":
        if (payload.get("body_origin") not in ("USER_AUTHORED", "USER_EDITED")
                or any(payload[key] is not None for key in (
                    "source_file_id", "source_revision_id", "source_view_id", "source_scope", "assembly_manifest"))):
            raise KnowledgeError("INVALID_NOTE_SOURCE", "独立笔记不能声明来源或内部生成记录。", 422)
        return
    with Session(service.engine) as session:
        source = session.get(SourceFile, payload["source_file_id"])
        revision = session.get(FileRevision, payload["source_revision_id"])
        view = session.get(ParsedView, payload["source_view_id"])
        if (source is None or revision is None or revision.file_id != source.file_id
                or view is None or view.revision_id != revision.revision_id):
            raise KnowledgeError("INVALID_NOTE_SOURCE", "原文资料、修订和解析视图必须属于同一来源。", 422)
        is_pdf = source.kind == "PDF"
    scope = payload["source_scope"]
    if is_pdf != ("page_start" in scope):
        raise KnowledgeError("INVALID_SOURCE_SCOPE", "Markdown 使用行段，PDF 使用物理页段。", 422)
    args = {"revision_id": payload["source_revision_id"], "view_id": payload["source_view_id"], "actor": OWNER}
    if is_pdf:
        service.read_revision(payload["source_file_id"], page=scope["page_start"], **args)
        if scope["page_end"] != scope["page_start"]:
            service.read_revision(payload["source_file_id"], page=scope["page_end"], **args)
    else:
        service.read_revision(payload["source_file_id"], line_start=scope["line_start"], line_end=scope["line_end"], **args)
