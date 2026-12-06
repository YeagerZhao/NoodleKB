"""Interrupt real note file writes; recovery must preserve identity and history."""

import os

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.note_models import Note, NoteOperation, NoteRevision
from noodlekb.notes import NoteService, managed_note_paths
from noodlekb.service import FileService
from test_notes import assert_error, note_request, note_service


pytestmark = pytest.mark.skipif(os.name != "nt", reason="G3-A existing-file recovery requires Windows exclusive handles.")


def interrupted_operation(notes, request, monkeypatch, *, before_apply=False, note=None):
    method = "_apply_locked" if before_apply else "_finalize_locked"
    original = getattr(notes.operations, method)

    def interrupted(_operation_id):
        raise RuntimeError("synthetic interruption before publication")

    monkeypatch.setattr(notes.operations, method, interrupted)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        if note is None:
            notes.create_note(**request)
        else:
            notes.edit_note(note["note_id"], base_revision_id=note["revision_id"], **request)
    monkeypatch.setattr(notes.operations, method, original)
    with Session(notes.service.engine) as session:
        return session.scalar(select(NoteOperation.operation_id).where(NoteOperation.idempotency_key == request["idempotency_key"]))


def test_file_applied_restart_recovery_publishes_exactly_once(note_service, monkeypatch):
    notes, source = note_service
    request = note_request(source)
    operation_id = interrupted_operation(notes, request, monkeypatch)
    operation = notes.get_operation(operation_id)
    assert operation["state"] == "FILE_APPLIED" and operation["result"] is None
    assert "markdown" not in str(operation)
    assert (notes.service.knowledge_root / request["relative_path"]).read_text(encoding="utf-8") == request["markdown"]
    with Session(notes.service.engine) as session:
        assert session.scalar(select(func.count()).select_from(Note)) == 0
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 0
    notes.service.stop()
    restarted_service = FileService(notes.service.engine, notes.service.knowledge_root, notes.service.data_root)
    restarted_service.start()
    restarted = NoteService(restarted_service)
    try:
        first = restarted.recover_operation(operation_id)
        assert restarted.recover_operation(operation_id) == first
        assert restarted.create_note(**request) == first
        assert restarted.read_note(first["note_id"])["markdown"] == request["markdown"]
        with Session(notes.service.engine) as session:
            assert session.scalar(select(func.count()).select_from(NoteRevision)) == 1
    finally:
        restarted_service.stop()


def test_same_hash_different_identity_is_not_claimed(note_service, monkeypatch):
    notes, source = note_service
    request = note_request(source)
    operation_id = interrupted_operation(notes, request, monkeypatch)
    target = notes.service.knowledge_root / request["relative_path"]
    replacement = target.with_suffix(".replacement")
    replacement.write_bytes(target.read_bytes())
    os.replace(replacement, target)
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.recover_operation(operation_id))
    assert notes.get_operation(operation_id)["state"] == "CONFLICT"
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.cancel_operation(operation_id))
    assert "notes/soft.md" in managed_note_paths(notes.service)


def test_pending_current_read_blocks_but_explicit_history_survives(note_service, monkeypatch):
    notes, source = note_service
    first = notes.create_note(**note_request(source))
    edit = note_request(source, idempotency_key="interrupted-edit", markdown="# Candidate\n")
    operation_id = interrupted_operation(notes, edit, monkeypatch, note=first)
    assert_error("NOTE_OPERATION_PENDING", lambda: notes.read_note(first["note_id"]))
    assert notes.read_note(first["note_id"], first["revision_id"])["version"] == 1
    assert_error("NOTE_OPERATION_PENDING", lambda: notes.edit_note(
        first["note_id"], base_revision_id=first["revision_id"], **(edit | {"idempotency_key": "concurrent"})))
    assert_error("NOTE_OPERATION_APPLIED", lambda: notes.cancel_operation(operation_id))
    second = notes.recover_operation(operation_id)
    assert second["version"] == 2


def test_safe_cancel_before_creation_and_before_edit(note_service, monkeypatch):
    notes, source = note_service
    create = note_request(source)
    operation_id = interrupted_operation(notes, create, monkeypatch, before_apply=True)
    assert notes.cancel_operation(operation_id)["state"] == "CANCELLED"
    assert notes.cancel_operation(operation_id)["state"] == "CANCELLED"
    assert "notes/soft.md" not in managed_note_paths(notes.service)
    assert_error("NOTE_OPERATION_CANCELLED", lambda: notes.create_note(**create))
    first = notes.create_note(**(create | {"idempotency_key": "fresh-create"}))
    edit = create | {"idempotency_key": "edit", "markdown": "# Candidate\n"}
    operation_id = interrupted_operation(notes, edit, monkeypatch, before_apply=True, note=first)
    assert notes.cancel_operation(operation_id)["state"] == "CANCELLED"
    assert notes.read_note(first["note_id"])["version"] == 1
    assert_error("NOTE_OPERATION_APPLIED", lambda: notes.cancel_operation(first["operation_id"]))


def test_unclaimed_existing_target_and_partial_write_remain_conflict(note_service, monkeypatch):
    import noodlekb.note_operations as operations_module

    notes, source = note_service
    request = note_request(source)
    operation_id = interrupted_operation(notes, request, monkeypatch, before_apply=True)
    target = notes.service.knowledge_root / request["relative_path"]
    target.parent.mkdir(parents=True)
    target.write_text(request["markdown"], encoding="utf-8")
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.recover_operation(operation_id))
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.cancel_operation(operation_id))
    assert target.read_text(encoding="utf-8") == request["markdown"]
    target.unlink()  # Simulated OWNER preservation/restoration of an unclaimed file.
    assert notes.cancel_operation(operation_id)["state"] == "CANCELLED"
    original_write = operations_module.write_note_bytes

    def interrupted_write(stream, data):
        original_write(stream, data[:5])
        raise RuntimeError("synthetic partial write")

    monkeypatch.setattr(operations_module, "write_note_bytes", interrupted_write)
    with pytest.raises(RuntimeError, match="synthetic partial"):
        notes.create_note(**(request | {"idempotency_key": "partial"}))
    monkeypatch.setattr(operations_module, "write_note_bytes", original_write)
    with Session(notes.service.engine) as session:
        partial_id = session.scalar(select(NoteOperation.operation_id).where(NoteOperation.idempotency_key == "partial"))
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.recover_operation(partial_id))
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.cancel_operation(partial_id))
    assert notes.get_operation(partial_id)["state"] == "CONFLICT"
    assert target.read_bytes() == request["markdown"].encode()[:5]


def test_missing_owned_edit_or_applied_create_cannot_be_cancelled(note_service, monkeypatch):
    notes, source = note_service
    request = note_request(source)
    first = notes.create_note(**request)
    edit = request | {"idempotency_key": "missing-edit", "markdown": "# Candidate edit\n"}
    edit_id = interrupted_operation(notes, edit, monkeypatch, before_apply=True, note=first)
    target = notes.service.knowledge_root / request["relative_path"]
    target.rename(target.with_suffix(".preserved"))
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.cancel_operation(edit_id))
    assert notes.get_operation(edit_id)["state"] == "CONFLICT"
    assert "notes/soft.md" in managed_note_paths(notes.service)
    new_request = request | {"idempotency_key": "missing-create", "relative_path": "notes/missing.md"}
    create_id = interrupted_operation(notes, new_request, monkeypatch)
    (notes.service.knowledge_root / new_request["relative_path"]).unlink()
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.cancel_operation(create_id))
    assert_error("NOTE_FILE_CONFLICT", lambda: notes.recover_operation(create_id))
    assert notes.get_operation(create_id)["state"] == "CONFLICT"
    assert "notes/missing.md" in managed_note_paths(notes.service)
