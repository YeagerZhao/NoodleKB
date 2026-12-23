"""Managed note paths never become source documents during ingestion/reconciliation."""
import os
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb import folder_sync
from noodlekb.errors import KnowledgeError
from noodlekb.note_models import NoteOperation
from noodlekb.note_operations import NoteOperations
from noodlekb.notes import NoteService
from noodlekb.service import FileService


@pytest.fixture
def note_library(database, roots):
    knowledge, data = roots
    (knowledge / "source.md").write_text("# Source\n\nSource fact.\n", encoding="utf-8")
    service = FileService(database, knowledge, data)
    service.start()
    source = service.sync_markdown("source.md")
    try:
        yield service, NoteService(service), source, knowledge
    finally:
        service.close()


def create(notes, source, path, key):
    return notes.create_note(idempotency_key=key, relative_path=path,
        title="A source note", markdown="# Note\n\nA saved learning note.\n",
        source_file_id=source["file_id"], source_revision_id=source["revision_id"],
        source_view_id=source["view_id"], source_scope={"line_start": 1, "line_end": 3})


def before_reconciliation(monkeypatch, excluded):
    original = folder_sync.reconcile_paths
    def reconcile(service, candidates, *, complete, prefix=None):
        assert not ({Path(p).as_posix() for p in candidates} & excluded)
        return original(service, candidates, complete=complete, prefix=prefix)
    monkeypatch.setattr(folder_sync, "reconcile_paths", reconcile)


def test_published_notes_excluded_but_unmanaged_markdown_in_notes_is_ingested(note_library, monkeypatch):
    service, notes, source, root = note_library
    create(notes, source, "notes/first.md", "first")
    create(notes, source, "notes/second.md", "second")
    (root / "notes/unmanaged.md").write_text("# Ordinary source\n", encoding="utf-8")
    before_reconciliation(monkeypatch, {"notes/first.md", "notes/second.md"})
    scanned = folder_sync.sync_folder(service)
    assert scanned["failed_count"] == 0
    assert {row["relative_path"] for row in scanned["files"]} == {"source.md", "notes/unmanaged.md"}
    assert {row["relative_path"] for row in service.list_files()} == {"source.md", "notes/unmanaged.md"}
    assert service.read_revision(source["file_id"], source["revision_id"], view_id=source["view_id"])["text"] == (root / "source.md").read_bytes().decode("utf-8")


def test_direct_sync_rejects_published_note_without_changing_sources(note_library):
    service, notes, source, _ = note_library
    saved = create(notes, source, "notes/first.md", "first")
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "NOTE_MANAGED_PATH"):
        service.sync_markdown("notes/first.md")
    assert [row["file_id"] for row in service.list_files()] == [source["file_id"]]
    assert notes.read_note(saved["note_id"])["revision_id"] == saved["revision_id"]


@pytest.mark.skipif(os.name != "nt", reason="G3-A existing-file recovery requires Windows exclusive handles.")
def test_pending_file_cannot_be_ingested_before_recovery(note_library, monkeypatch):
    service, notes, source, _ = note_library
    original = NoteOperations._finalize_locked
    def interrupted(self, operation_id):
        raise RuntimeError("Synthetic crash before database publication")
    monkeypatch.setattr(NoteOperations, "_finalize_locked", interrupted)
    with pytest.raises(RuntimeError, match="Synthetic crash"):
        create(notes, source, "notes/pending.md", "pending")
    with Session(service.engine) as session:
        operation = session.scalar(select(NoteOperation).where(NoteOperation.path_key == "notes/pending.md"))
        assert operation is not None and operation.state == "FILE_APPLIED"
        operation_id = operation.operation_id
    before_reconciliation(monkeypatch, {"notes/pending.md"})
    assert folder_sync.sync_folder(service)["failed_count"] == 0
    with pytest.raises(KnowledgeError, check=lambda e:e.code == "NOTE_MANAGED_PATH"):
        service.sync_markdown("notes/pending.md")
    monkeypatch.setattr(NoteOperations, "_finalize_locked", original)
    recovered = notes.recover_operation(operation_id)
    assert recovered["state"] == "COMPLETED"
    assert notes.read_note(recovered["note_id"])["revision_id"] == recovered["revision_id"]
    assert [row["file_id"] for row in service.list_files()] == [source["file_id"]]


def test_direct_alias_cannot_register_a_published_note_as_source(note_library):
    import os
    service, notes, source, root = note_library
    create(notes, source, "notes/first.md", "alias-guard")
    alias = root / "note-alias"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(root / "notes"), str(alias))
    else:
        alias.symlink_to(root / "notes", target_is_directory=True)
    try:
        with pytest.raises(KnowledgeError, check=lambda e:e.code == "NOTE_MANAGED_PATH"):
            service.sync_markdown("note-alias/first.md")
        assert [row["file_id"] for row in service.list_files()] == [source["file_id"]]
    finally:
        if os.name == "nt":
            alias.rmdir()
        else:
            alias.unlink()

@pytest.mark.parametrize("moved_path", ["notes/moved.md", "reference/moved.md"])
def test_scan_excludes_renamed_published_note_before_reconciliation(note_library, monkeypatch, moved_path):
    service, notes, source, root = note_library
    saved = create(notes, source, "notes/first.md", "rename-scan")
    moved = root / moved_path
    moved.parent.mkdir(exist_ok=True)
    (root / "notes/first.md").rename(moved)
    (root / "notes/unmanaged.md").write_text("# Ordinary source\n", encoding="utf-8")
    discovered = []
    reconcile = folder_sync.reconcile_paths

    def record_candidates(service, candidates, *, complete, prefix=None):
        discovered.extend(Path(path).as_posix() for path in candidates)
        return reconcile(service, candidates, complete=complete, prefix=prefix)

    monkeypatch.setattr(folder_sync, "reconcile_paths", record_candidates)
    result = folder_sync.sync_folder(service)
    assert moved_path not in discovered
    assert result["status"] == "partial" and result["failed_count"] == 1
    assert [(item["relative_path"], item["code"]) for item in result["errors"]] == [(moved_path, "NOTE_PATH_CHANGED")]
    assert {item["relative_path"] for item in result["files"]} == {"source.md", "notes/unmanaged.md"}
    assert {item["relative_path"] for item in service.list_files()} == {"source.md", "notes/unmanaged.md"}
    assert notes.read_note(saved["note_id"], revision_id=saved["revision_id"])["markdown"] == moved.read_bytes().decode("utf-8")
    assert moved.exists() and not (root / "notes/first.md").exists()


@pytest.mark.parametrize("moved_path", ["notes/moved.md", "reference/moved.md"])
def test_direct_sync_rejects_renamed_published_note(note_library, moved_path):
    service, notes, source, root = note_library
    saved = create(notes, source, "notes/first.md", "rename-direct")
    moved = root / moved_path
    moved.parent.mkdir(exist_ok=True)
    (root / "notes/first.md").rename(moved)
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "NOTE_PATH_CHANGED"):
        service.sync_markdown(moved_path)
    assert [item["file_id"] for item in service.list_files()] == [source["file_id"]]
    assert notes.read_note(saved["note_id"], revision_id=saved["revision_id"])["markdown"] == moved.read_bytes().decode("utf-8")


def test_renamed_pending_note_excluded_and_not_directly_ingested(note_library, monkeypatch):
    service, notes, source, root = note_library

    def interrupted(self, operation_id):
        raise RuntimeError("Synthetic crash before database publication")

    monkeypatch.setattr(NoteOperations, "_finalize_locked", interrupted)
    with pytest.raises(RuntimeError, match="Synthetic crash"):
        create(notes, source, "notes/pending.md", "pending-rename")
    with Session(service.engine) as session:
        operation = session.scalar(select(NoteOperation).where(NoteOperation.idempotency_key == "pending-rename"))
        assert operation is not None and operation.state == "FILE_APPLIED" and operation.target_identity
    moved = root / "notes/moved-pending.md"
    (root / "notes/pending.md").rename(moved)
    before_reconciliation(monkeypatch, {"notes/moved-pending.md"})
    result = folder_sync.sync_folder(service)
    assert [(item["relative_path"], item["code"]) for item in result["errors"]] == [("notes/moved-pending.md", "NOTE_PATH_CHANGED")]
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "NOTE_PATH_CHANGED"):
        service.sync_markdown("notes/moved-pending.md")
    assert [item["file_id"] for item in service.list_files()] == [source["file_id"]]
    assert moved.exists()
