"""Owner note saves and source-grant-protected immutable history reads."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import OWNER, require_read
from .errors import KnowledgeError
from .file_lifecycle import path_key
from .models import SourceFile
from .note_contracts import prepare_input, require_owner, validate_source
from .note_files import inspect_note_file
from .note_models import ACTIVE_OPERATION_STATES, Note, NoteOperation, NoteRevision
from .note_operations import NoteOperations, now, operation_record, public_operation, same_content


def managed_note_paths(service):
    with Session(service.engine) as session:
        published = set(session.scalars(select(Note.path_key)))
        pending = set(session.scalars(select(NoteOperation.path_key).where(NoteOperation.state.in_(ACTIVE_OPERATION_STATES))))
        return published | pending


def require_unmanaged_note_path(service, key):
    if key in managed_note_paths(service):
        raise KnowledgeError("NOTE_MANAGED_PATH", "该路径由笔记保存操作管理，不能作为原文同步。", 409)


class NoteService:
    def __init__(self, service):
        self.service = service
        self.operations = NoteOperations(service)

    def create_note(self, *, idempotency_key, relative_path, title, markdown, source_file_id,
                    source_revision_id, source_view_id, source_scope, actor=OWNER):
        return self._save_note(None, None, idempotency_key=idempotency_key, relative_path=relative_path,
                               title=title, markdown=markdown, source_file_id=source_file_id,
                               source_revision_id=source_revision_id, source_view_id=source_view_id,
                               source_scope=source_scope, actor=actor)

    def edit_note(self, note_id, *, base_revision_id, idempotency_key, relative_path, title, markdown,
                  source_file_id, source_revision_id, source_view_id, source_scope, actor=OWNER):
        return self._save_note(note_id, base_revision_id, idempotency_key=idempotency_key, relative_path=relative_path,
                               title=title, markdown=markdown, source_file_id=source_file_id,
                               source_revision_id=source_revision_id, source_view_id=source_view_id,
                               source_scope=source_scope, actor=actor)

    def _save_note(self, note_id, base_revision_id, *, actor, **request):
        require_owner(actor)
        self.service._require_running()
        data, payload, digest = prepare_input(self.service, note_id=note_id, base_revision_id=base_revision_id, **request)
        with self.service._write_lock:
            self.service._require_running()
            with Session(self.service.engine) as session:
                existing = session.scalar(select(NoteOperation).where(NoteOperation.idempotency_key == request["idempotency_key"]))
                if existing is not None:
                    if existing.request_digest != digest:
                        raise KnowledgeError("IDEMPOTENCY_CONFLICT", "同一幂等键已用于不同的笔记请求。", 409)
                    operation_id = existing.operation_id
                else:
                    operation_id = None
            if operation_id is not None:
                return self.operations._apply_locked(operation_id)
            validate_source(self.service, payload)
            key = path_key(payload["relative_path"])
            with Session(self.service.engine) as session:
                note = session.get(Note, note_id) if note_id is not None else None
                pending = session.scalar(select(NoteOperation.operation_id).where(
                    NoteOperation.path_key == key, NoteOperation.state.in_(ACTIVE_OPERATION_STATES),
                ).limit(1))
                if pending:
                    raise KnowledgeError("NOTE_OPERATION_PENDING", "该目标有尚未解决的笔记保存操作。", 409)
                if session.scalar(select(SourceFile.file_id).where(
                    SourceFile.path_key == key, SourceFile.withdrawn_at.is_(None),
                ).limit(1)):
                    raise KnowledgeError("NOTE_MANAGED_PATH", "该目标已登记为原文，不能覆盖为笔记。", 409)
                if note_id is None:
                    if session.scalar(select(Note.note_id).where(Note.path_key == key)):
                        raise KnowledgeError("NOTE_TARGET_CONFLICT", "该路径已有笔记，请使用编辑接口。", 409)
                    if inspect_note_file(self.service, payload["relative_path"]) is not None:
                        raise KnowledgeError("TARGET_EXISTS", "新建笔记不能覆盖已有文件。", 409)
                    payload.update(is_create=True, expected=None, version=1)
                else:
                    if note is None:
                        raise KnowledgeError("NOTE_NOT_FOUND", "找不到可读取的笔记或修订。", 404)
                    if note.path_key != key or note.source_file_id != payload["source_file_id"]:
                        raise KnowledgeError("NOTE_IDENTITY_IMMUTABLE", "编辑不能更改笔记路径或原文身份。", 409)
                    if note.current_revision_id != base_revision_id:
                        raise KnowledgeError("NOTE_VERSION_CONFLICT", "笔记基础版本已变化，请重新读取后保存。", 409)
                    current = session.get(NoteRevision, base_revision_id)
                    expected = {"identity": current.file_identity, "content_sha256": current.content_sha256, "byte_size": current.byte_size}
                    observed = inspect_note_file(self.service, payload["relative_path"])
                    if observed is None or observed["identity"] != expected["identity"] or not same_content(observed, expected):
                        raise KnowledgeError("NOTE_EXTERNAL_CHANGE", "笔记文件存在外部修改，请先保留并处理。", 409)
                    payload.update(is_create=False, expected=expected, version=current.version + 1)
            payload.update(revision_id=str(uuid4()), snapshot_ref=self.service._save_snapshot(data, payload["content_sha256"]))
            operation_id = str(uuid4())
            with self.service._write_transaction() as session:
                session.add(NoteOperation(operation_id=operation_id, idempotency_key=request["idempotency_key"],
                    request_digest=digest, note_id=note_id or str(uuid4()), path_key=key, payload=payload,
                    base_revision_id=base_revision_id, target_identity=None, state="PREPARED", result=None,
                    error_code=None, created_at=now(), updated_at=now()))
            return self.operations._apply_locked(operation_id)

    def read_note(self, note_id, revision_id=None, *, actor=OWNER):
        self.service._require_running()
        with Session(self.service.engine) as session:
            note = session.get(Note, note_id)
            target = revision_id if revision_id is not None else (note.current_revision_id if note else None)
            revision = session.get(NoteRevision, target) if target else None
            if note is None or revision is None or revision.note_id != note.note_id:
                raise KnowledgeError("NOTE_NOT_FOUND", "找不到可读取的笔记或修订。", 404)
            require_read(session, actor, note.source_file_id, revision.source_revision_id, revision.source_view_id)
            if revision_id is None:
                pending = session.scalar(select(NoteOperation.operation_id).where(
                    NoteOperation.path_key == note.path_key, NoteOperation.state.in_(ACTIVE_OPERATION_STATES),
                ).limit(1))
                if pending:
                    raise KnowledgeError("NOTE_OPERATION_PENDING", "笔记存在尚未完成的保存操作，请读取指定历史修订。", 409)
                observed = inspect_note_file(self.service, note.relative_path)
                if observed is None or observed["identity"] != revision.file_identity or not same_content(observed, revision):
                    raise KnowledgeError("NOTE_EXTERNAL_CHANGE", "笔记文件存在外部修改，请读取指定历史修订。", 409)
            content = self.service._decode(self.service._snapshot_bytes(revision))
            result = {"note_id": note.note_id, "relative_path": note.relative_path, "revision_id": revision.revision_id,
                      "version": revision.version, "title": revision.title, "markdown": content,
                      "source_file_id": note.source_file_id, "source_revision_id": revision.source_revision_id,
                      "source_view_id": revision.source_view_id, "source_scope": revision.source_scope,
                      "content_sha256": revision.content_sha256}
            require_read(session, actor, note.source_file_id, revision.source_revision_id, revision.source_view_id)
            return result

    def get_operation(self, operation_id, *, actor=OWNER):
        require_owner(actor)
        self.service._require_running()
        return public_operation(self.operations.load(operation_id))

    def recover_operation(self, operation_id, *, actor=OWNER):
        require_owner(actor)
        with self.service._write_lock:
            self.service._require_running()
            return self.operations._apply_locked(operation_id)

    def cancel_operation(self, operation_id, *, actor=OWNER):
        require_owner(actor)
        with self.service._write_lock:
            self.service._require_running()
            return self.operations._cancel_locked(operation_id)
