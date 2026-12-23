"""Durable note write ledger; caller holds FileService's non-reentrant lock."""

import hashlib
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .generated_publication import validate_generated_publication
from .models import SourceFile
from .note_contracts import MAX_NOTE_BYTES, validate_source
from .note_files import exclusive_note_file, identity_of, inspect_note_file, write_note_bytes
from .note_models import Note, NoteOperation, NoteRevision


def now():
    return datetime.now(timezone.utc)


def operation_record(operation):
    return {key: getattr(operation, key) for key in (
        "operation_id", "note_id", "path_key", "payload", "base_revision_id",
        "target_identity", "state", "result", "error_code", "request_digest",
    )}


def public_operation(operation):
    return {"operation_id": operation["operation_id"], "note_id": operation["note_id"],
            "relative_path": operation["payload"]["relative_path"], "state": operation["state"],
            "error_code": operation["error_code"], "result": operation["result"]}


def stream_info(stream):
    stream.seek(0)
    data = stream.read(MAX_NOTE_BYTES + 1)
    return {"identity": identity_of(stream), "content_sha256": hashlib.sha256(data).hexdigest(), "byte_size": len(data)}


def same_content(info, expected):
    if expected is None:
        return False
    expected_hash = expected["content_sha256"] if isinstance(expected, dict) else expected.content_sha256
    expected_size = expected["byte_size"] if isinstance(expected, dict) else expected.byte_size
    return info["content_sha256"] == expected_hash and info["byte_size"] == expected_size


class NoteOperations:
    def __init__(self, service):
        self.service = service

    def load(self, operation_id):
        with Session(self.service.engine) as session:
            operation = session.get(NoteOperation, operation_id)
            if operation is None:
                raise KnowledgeError("NOTE_OPERATION_NOT_FOUND", "找不到该笔记操作。", 404)
            return operation_record(operation)

    def _change_locked(self, operation_id, **changes):
        with self.service._write_transaction() as session:
            operation = session.get(NoteOperation, operation_id)
            for key, value in changes.items():
                setattr(operation, key, value)
            operation.updated_at = now()

    @staticmethod
    def _assert_base(session, operation):
        payload = operation["payload"]
        if session.scalar(select(SourceFile.file_id).where(
            SourceFile.path_key == operation["path_key"], SourceFile.withdrawn_at.is_(None),
        ).limit(1)):
            raise KnowledgeError("NOTE_MANAGED_PATH", "该目标已登记为原文，不能覆盖为笔记。", 409)
        note = session.get(Note, operation["note_id"])
        if payload["is_create"]:
            occupied = session.scalar(select(Note.note_id).where(Note.path_key == operation["path_key"]))
            if note is not None or occupied is not None:
                raise KnowledgeError("NOTE_TARGET_CONFLICT", "笔记目标已发布，不能重复创建。", 409)
        elif (note is None or note.current_revision_id != operation["base_revision_id"]
              or note.path_key != operation["path_key"] or note.source_file_id != payload["source_file_id"]):
            raise KnowledgeError("NOTE_VERSION_CONFLICT", "笔记基础版本已变化，请重新读取后保存。", 409)

    def _verify_base_locked(self, operation):
        with Session(self.service.engine) as session:
            self._assert_base(session, operation)

    def _conflict_locked(self, operation_id, error):
        # A busy editor or an unsupported platform can be retried without reclassifying ownership.
        if error.code not in {"NOTE_FILE_BUSY", "NOTE_EDIT_UNSUPPORTED"}:
            self._change_locked(operation_id, state="CONFLICT", error_code=error.code)

    def _apply_locked(self, operation_id):
        operation = self.load(operation_id)
        if operation["state"] == "COMPLETED":
            return operation["result"]
        if operation["state"] == "CANCELLED":
            raise KnowledgeError("NOTE_OPERATION_CANCELLED", "该笔记操作已取消。", 409)
        try:
            return self._apply_owned_locked(operation)
        except KnowledgeError as error:
            self._conflict_locked(operation_id, error)
            raise

    def _apply_owned_locked(self, operation):
        payload, operation_id = operation["payload"], operation["operation_id"]
        self._verify_base_locked(operation)
        validate_source(self.service, payload)
        validate_generated_publication(self.service, payload)
        data = self.service._snapshot_bytes(SimpleNamespace(**payload))
        observed = inspect_note_file(self.service, payload["relative_path"])
        if observed is None and (not payload["is_create"] or operation["target_identity"] is not None):
            raise KnowledgeError("NOTE_FILE_CONFLICT", "已确认归属的目标文件缺失，请保留并核对现场。", 409)
        create = payload["is_create"] and observed is None
        if payload["is_create"] and observed is not None and operation["target_identity"] is None:
            raise KnowledgeError("NOTE_FILE_CONFLICT", "目标文件归属不明，不能认领或覆盖。", 409)
        with exclusive_note_file(self.service, payload["relative_path"], create=create) as stream:
            info = stream_info(stream)
            expected = payload["expected"]
            owned_identity = operation["target_identity"] or (expected["identity"] if expected else None)
            if not create and (owned_identity is None or info["identity"] != owned_identity):
                raise KnowledgeError("NOTE_FILE_CONFLICT", "目标文件身份已变化，不能认领或覆盖。", 409)
            candidate = same_content(info, payload)
            old_content = same_content(info, expected) and info["identity"] == expected["identity"] if expected else info["byte_size"] == 0
            if not candidate and not old_content:
                raise KnowledgeError("NOTE_FILE_CONFLICT", "目标存在外部修改或未完成内容，请保留现场。", 409)
            # For CREATE_NEW this is the first durable claim of the actual filesystem object.
            self._change_locked(operation_id, target_identity=info["identity"], state="PREPARED", error_code=None)
            if not candidate:
                write_note_bytes(stream, data)
                if not same_content(stream_info(stream), payload):
                    raise KnowledgeError("NOTE_FILE_CONFLICT", "笔记写入结果不完整，请保留现场。", 409)
            self._change_locked(operation_id, state="FILE_APPLIED")
            # Keep this exact exclusive handle until the publication transaction commits.
            return self._finalize_locked(operation_id)

    def _finalize_locked(self, operation_id):
        with self.service._write_transaction() as session:
            row = session.get(NoteOperation, operation_id)
            operation = operation_record(row)
            if row.state == "COMPLETED":
                return row.result
            if row.state != "FILE_APPLIED" or not row.target_identity:
                raise KnowledgeError("NOTE_OPERATION_PENDING", "笔记文件尚未完成，不能发布。", 409)
            self._assert_base(session, operation)
            payload = row.payload
            validate_generated_publication(self.service, payload, session)
            note = session.get(Note, row.note_id)
            if note is None:
                note = Note(note_id=row.note_id, relative_path=payload["relative_path"], path_key=row.path_key,
                            source_file_id=payload["source_file_id"], current_revision_id=None,
                            created_at=now(), updated_at=now())
                session.add(note)
                session.flush()
            revision = NoteRevision(
                revision_id=payload["revision_id"], note_id=row.note_id, version=payload["version"],
                title=payload["title"], source_revision_id=payload["source_revision_id"],
                source_view_id=payload["source_view_id"], source_scope=payload["source_scope"],
                snapshot_ref=payload["snapshot_ref"], content_sha256=payload["content_sha256"],
                byte_size=payload["byte_size"], file_identity=row.target_identity, created_at=now(),
                body_origin=payload.get("body_origin"), assembly_manifest=payload.get("assembly_manifest"),
            )
            session.add(revision)
            session.flush()
            from .note_search import publish_note_chunks
            markdown = self.service._snapshot_bytes(revision).decode("utf-8")
            publish_note_chunks(session, revision, markdown, note.current_revision_id)
            note.current_revision_id, note.updated_at = revision.revision_id, now()
            result = {"operation_id": row.operation_id, "note_id": note.note_id,
                      "revision_id": revision.revision_id, "version": revision.version,
                      "relative_path": note.relative_path, "state": "COMPLETED"}
            row.state, row.result, row.error_code, row.updated_at = "COMPLETED", result, None, now()
        # Topics are optional, and must never roll back a published revision.
        from .concept_store import published
        published(self.service, payload, result, operation["base_revision_id"], markdown)
        return result

    def _cancel_locked(self, operation_id):
        operation = self.load(operation_id)
        if operation["state"] == "CANCELLED":
            return public_operation(operation)
        if operation["state"] == "COMPLETED":
            raise KnowledgeError("NOTE_OPERATION_APPLIED", "已发布的笔记操作不能取消。", 409)
        payload = operation["payload"]
        try:
            observed = inspect_note_file(self.service, payload["relative_path"])
            if observed is None:
                if not payload["is_create"] or operation["target_identity"] is not None:
                    raise KnowledgeError("NOTE_FILE_CONFLICT", "已确认归属的目标文件缺失，不能取消并放行。", 409)
                self._change_locked(operation_id, state="CANCELLED", error_code=None)
            else:
                with exclusive_note_file(self.service, payload["relative_path"]) as stream:
                    info = stream_info(stream)
                    if info["identity"] == operation["target_identity"] and same_content(info, payload):
                        raise KnowledgeError("NOTE_OPERATION_APPLIED", "候选文件已经写入，请恢复发布，不能取消。", 409)
                    expected = payload["expected"]
                    if expected is None or info["identity"] != expected["identity"] or not same_content(info, expected):
                        raise KnowledgeError("NOTE_FILE_CONFLICT", "无法确认目标仍为原版本，不能取消。", 409)
                    self._change_locked(operation_id, state="CANCELLED", error_code=None)
        except KnowledgeError as error:
            if error.code != "NOTE_OPERATION_APPLIED":
                self._conflict_locked(operation_id, error)
            raise
        return public_operation(self.load(operation_id))
