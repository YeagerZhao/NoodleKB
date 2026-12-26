"""Owner note saves, private records and source-grant-protected history reads."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import OWNER, require_read
from .errors import KnowledgeError
from .file_lifecycle import path_key
from .generated_publication import publication_metadata, validate_generated_publication
from .models import SourceFile
from .note_contracts import bounded_string, prepare_input, require_owner, validate_source
from .note_files import inspect_note_file, require_note_edit_supported
from .note_models import ACTIVE_OPERATION_STATES, Note, NoteOperation, NoteRevision
from .note_operations import NoteOperations, now, operation_record, public_operation, same_content


def managed_note_inventory(service):
    """Recognize paths and owned filesystem objects, including moved notes."""
    with Session(service.engine) as session:
        published = list(session.execute(select(Note.path_key, NoteRevision.file_identity).outerjoin(
            NoteRevision, Note.current_revision_id == NoteRevision.revision_id,
        )))
        pending = list(session.execute(select(NoteOperation.path_key, NoteOperation.target_identity,
                                              NoteOperation.payload).where(
            NoteOperation.state.in_(ACTIVE_OPERATION_STATES),
        )))
    paths = {key for key, _ in published} | {key for key, _, _ in pending}
    identities = {identity for _, identity in published if identity is not None}
    for _, target_identity, payload in pending:
        expected_identity = (payload.get("expected") or {}).get("identity")
        identities.update(identity for identity in (target_identity, expected_identity) if identity is not None)
    return paths, identities


def managed_note_paths(service):
    return managed_note_inventory(service)[0]


def require_unmanaged_note_path(service, key, identity=None, *, inventory=None):
    paths, identities = managed_note_inventory(service) if inventory is None else inventory
    if key in paths:
        raise KnowledgeError("NOTE_MANAGED_PATH", "该路径由笔记保存操作管理，不能作为原文同步。", 409)
    if identity is not None and identity in identities:
        raise KnowledgeError("NOTE_PATH_CHANGED", "该文件是已移动的受管笔记，不能登记为原文；请核对并恢复笔记路径。", 409)


def _require_note_read(session, actor, note, revision):
    binding = (note.source_file_id, revision.source_revision_id, revision.source_view_id, revision.source_scope)
    if any(field is None for field in binding):
        if actor.is_owner and all(field is None for field in binding):
            return
        raise KnowledgeError("NOTE_NOT_FOUND", "找不到可读取的笔记或修订。", 404)
    try:
        require_read(session, actor, note.source_file_id, revision.source_revision_id, revision.source_view_id)
    except KnowledgeError as error:
        if error.code != "FILE_NOT_FOUND":
            raise
        raise KnowledgeError("NOTE_NOT_FOUND", "找不到可读取的笔记或修订。", 404) from None


class NoteService:
    def __init__(self, service):
        self.service = service
        self.operations = NoteOperations(service)

    def check_new_target(self, relative_path):
        """Preflight only. Publication rechecks the target under its write lock."""
        with Session(self.service.engine) as session:
            self._check_new_target(session, relative_path)

    def _check_new_target(self, session, relative_path):
        if session.scalar(select(Note.note_id).where(Note.path_key == path_key(relative_path))):
            raise KnowledgeError("NOTE_TARGET_CONFLICT", "该路径已有笔记，请使用编辑接口。", 409)
        if inspect_note_file(self.service, relative_path) is not None:
            raise KnowledgeError("TARGET_EXISTS", "新建笔记不能覆盖已有文件。", 409)

    def create_note(self, *, idempotency_key, relative_path, title, markdown, source_file_id,
                    source_revision_id, source_view_id, source_scope, actor=OWNER):
        return self._save_note(None, None, idempotency_key=idempotency_key, relative_path=relative_path,
                               title=title, markdown=markdown, source_file_id=source_file_id,
                               source_revision_id=source_revision_id, source_view_id=source_view_id,
                               source_scope=source_scope, actor=actor)

    def edit_note(self, note_id, *, base_revision_id, idempotency_key, relative_path, title, markdown,
                  source_file_id, source_revision_id, source_view_id, source_scope, actor=OWNER, before_edit=None):
        return self._save_note(note_id, base_revision_id, idempotency_key=idempotency_key, relative_path=relative_path,
                               title=title, markdown=markdown, source_file_id=source_file_id,
                               source_revision_id=source_revision_id, source_view_id=source_view_id,
                               source_scope=source_scope, actor=actor, before_edit=before_edit)

    def save_standalone(self, *, idempotency_key, relative_path, title, markdown, note_id=None,
                        base_revision_id=None, actor=OWNER):
        """A private record shares the same write lock, receipts and history as a source-bound note."""
        require_owner(actor)
        if (note_id is None) != (base_revision_id is None):
            raise KnowledgeError("INVALID_NOTE_INPUT", "编辑独立笔记必须同时指定笔记和基础版本。", 422)
        return self._save_note(note_id, base_revision_id, idempotency_key=idempotency_key, relative_path=relative_path,
                               title=title, markdown=markdown, standalone=True, source_file_id=None,
                               source_revision_id=None, source_view_id=None, source_scope=None, actor=actor)

    def create_generated_note(self, *, idempotency_key, relative_path, title, markdown, source_file_id,
                              source_revision_id, source_view_id, source_scope, generation_job_id,
                              assembly_manifest, actor=OWNER):
        """Trusted service-only entry; HTTP create/edit never accepts this attribution."""
        return self._save_note(None, None, idempotency_key=idempotency_key, relative_path=relative_path,
                               title=title, markdown=markdown, source_file_id=source_file_id,
                               source_revision_id=source_revision_id, source_view_id=source_view_id,
                               source_scope=source_scope, actor=actor,
                               _generated=(generation_job_id, assembly_manifest))

    def _save_note(self, note_id, base_revision_id, *, actor, _generated=None, before_edit=None, **request):
        if not actor.is_owner and _generated is None:
            require_owner(actor)
        self.service._require_running()
        data, payload, digest = prepare_input(self.service, note_id=note_id, base_revision_id=base_revision_id, **request)
        if _generated is None:
            payload.update(body_origin="USER_AUTHORED" if note_id is None else "USER_EDITED", assembly_manifest=None)
        else:
            metadata, digest = publication_metadata(*_generated, digest)
            payload.update(metadata, generation_publication_key=request["idempotency_key"])
            if not actor.is_owner:
                from .generation_contracts import canonical_hash
                payload["publisher_client_id"] = actor.client_id
                digest = canonical_hash({"delivery":digest,"publisher_client_id":actor.client_id})
                # Check even on a completed-operation retry, before revealing the receipt.
                validate_generated_publication(self.service,payload)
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
            # Recheck the live source under the same lock as sync, only for new edits.
            if before_edit is not None:
                before_edit()
            if note_id is not None:
                # Deterministic capability failures must not reserve the path.
                require_note_edit_supported()
            validate_source(self.service, payload)
            validate_generated_publication(self.service, payload)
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
                    self._check_new_target(session, payload["relative_path"])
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

    def read_note(self, note_id, revision_id=None, *, actor=OWNER, include_outline=False):
        self.service._require_running()
        with Session(self.service.engine) as session:
            note = session.get(Note, note_id)
            target = revision_id if revision_id is not None else (note.current_revision_id if note else None)
            revision = session.get(NoteRevision, target) if target else None
            if note is None or revision is None or revision.note_id != note.note_id:
                raise KnowledgeError("NOTE_NOT_FOUND", "找不到可读取的笔记或修订。", 404)
            _require_note_read(session, actor, note, revision)
            if revision_id is None:
                pending = session.scalar(select(NoteOperation.operation_id).where(
                    NoteOperation.path_key == note.path_key, NoteOperation.state.in_(ACTIVE_OPERATION_STATES),
                ).limit(1))
                if pending:
                    raise KnowledgeError("NOTE_OPERATION_PENDING", "笔记存在尚未完成的保存操作，请读取指定历史修订。", 409)
                observed = inspect_note_file(self.service, note.relative_path)
                if observed is None or observed["identity"] != revision.file_identity or not same_content(observed, revision):
                    raise KnowledgeError("NOTE_EXTERNAL_CHANGE", "笔记文件存在外部修改，请读取指定历史修订。", 409)
            content = self.service._snapshot_bytes(revision).decode("utf-8")
            source = session.get(SourceFile, note.source_file_id) if note.source_file_id is not None else None
            source_stale = bool(source and source.observed_revision_id
                                and source.observed_revision_id != revision.source_revision_id)
            result = {"note_id": note.note_id, "relative_path": note.relative_path, "revision_id": revision.revision_id,
                      "source_stale": source_stale,
                      "version": revision.version, "title": revision.title, "markdown": content,
                      "source_file_id": note.source_file_id, "source_revision_id": revision.source_revision_id,
                      "source_view_id": revision.source_view_id, "source_scope": revision.source_scope,
                      "content_sha256": revision.content_sha256, "body_origin": revision.body_origin,
                      "assembly_manifest": revision.assembly_manifest}
            if note.source_file_id is None:
                result["note_kind"] = "STANDALONE"
            elif include_outline and "page_start" in revision.source_scope:
                from .note_outline import pdf_outline
                result["pdf_outline"] = pdf_outline(session, revision, content)
            _require_note_read(session, actor, note, revision)
            return result

    def get_operation(self, operation_id, *, actor=OWNER):
        require_owner(actor)
        self.service._require_running()
        return public_operation(self.operations.load(operation_id))

    def find_operation(self, idempotency_key, *, actor=OWNER):
        require_owner(actor)
        self.service._require_running()
        bounded_string(idempotency_key, "idempotency_key", 128)
        with Session(self.service.engine) as session:
            operation = session.scalar(select(NoteOperation).where(NoteOperation.idempotency_key == idempotency_key))
            if operation is None:
                raise KnowledgeError("NOTE_OPERATION_NOT_FOUND", "找不到该笔记操作。", 404)
            return public_operation(operation_record(operation))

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
