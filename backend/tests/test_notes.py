"""Real isolated PostgreSQL notes; no model or external parsing requests."""

import os

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.access import AccessService, Actor
from noodlekb.errors import KnowledgeError
from noodlekb.note_contracts import MAX_NOTE_BYTES, prepare_input
from noodlekb.note_models import Note, NoteOperation, NoteRevision
from noodlekb.notes import NoteService
from noodlekb.service import FileService
from test_pdf_ingest import FIXTURES, FakeParser, complete


@pytest.fixture
def note_service(database, roots):
    knowledge, data = roots
    (knowledge / "source.md").write_text("# Source\nLine two.\nLine three.\n", encoding="utf-8")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        yield NoteService(service), service.sync_markdown("source.md")
    finally:
        service.stop()


def note_request(document, **changes):
    return {
        "idempotency_key": "create-soft", "relative_path": "notes/soft.md", "title": "Soft margin",
        "markdown": "# Soft margin\nA human-prepared explanation.\n",
        "source_file_id": document["file_id"], "source_revision_id": document["revision_id"],
        "source_view_id": document["view_id"], "source_scope": {"line_start": 1, "line_end": 3},
    } | changes


def assert_error(code, callback):
    with pytest.raises(KnowledgeError) as raised:
        callback()
    assert raised.value.code == code


@pytest.mark.skipif(os.name != "nt", reason="G3-A existing-note edits require Windows exclusive handles.")
def test_two_notes_same_source_edit_history_and_idempotency(note_service):
    notes, source = note_service
    first_request = note_request(source)
    first = notes.create_note(**first_request)
    second = notes.create_note(**note_request(source, idempotency_key="kernel", relative_path="notes/kernel.md"))
    assert first["note_id"] != second["note_id"]
    assert notes.create_note(**first_request) == first
    edit = note_request(source, idempotency_key="edit-soft", markdown="# Revised\nHuman revision.\n")
    updated = notes.edit_note(first["note_id"], base_revision_id=first["revision_id"], **edit)
    assert updated["version"] == 2 and updated["note_id"] == first["note_id"]
    assert notes.edit_note(first["note_id"], base_revision_id=first["revision_id"], **edit) == updated
    assert notes.read_note(first["note_id"])["markdown"] == edit["markdown"]
    assert notes.read_note(first["note_id"], first["revision_id"])["markdown"] == first_request["markdown"]
    assert notes.read_note(second["note_id"])["version"] == 1
    assert (notes.service.knowledge_root / first["relative_path"]).read_text(encoding="utf-8") == edit["markdown"]
    assert_error("IDEMPOTENCY_CONFLICT", lambda: notes.create_note(**(first_request | {"markdown": "Different"})))
    with Session(notes.service.engine) as session:
        assert session.scalar(select(func.count()).select_from(Note)) == 2
        assert session.scalar(select(func.count()).select_from(NoteRevision)) == 3
        assert session.scalar(select(func.count()).select_from(NoteOperation)) == 3


@pytest.mark.skipif(os.name != "nt", reason="G3-A existing-note edits require Windows exclusive handles.")
def test_old_base_external_human_edit_and_immutable_note_identity(note_service):
    notes, source = note_service
    first = notes.create_note(**note_request(source))
    edit = note_request(source, idempotency_key="edit", markdown="# New\n")
    second = notes.edit_note(first["note_id"], base_revision_id=first["revision_id"], **edit)
    assert_error("NOTE_VERSION_CONFLICT", lambda: notes.edit_note(
        first["note_id"], base_revision_id=first["revision_id"], **(edit | {"idempotency_key": "stale"})))
    assert_error("NOTE_IDENTITY_IMMUTABLE", lambda: notes.edit_note(
        first["note_id"], base_revision_id=second["revision_id"], **(edit | {"idempotency_key": "move", "relative_path": "notes/moved.md"})))
    target = notes.service.knowledge_root / first["relative_path"]
    target.write_text("# Manually edited outside the service\n", encoding="utf-8")
    assert_error("NOTE_EXTERNAL_CHANGE", lambda: notes.read_note(first["note_id"]))
    assert notes.read_note(first["note_id"], second["revision_id"])["markdown"] == edit["markdown"]
    assert_error("NOTE_EXTERNAL_CHANGE", lambda: notes.edit_note(
        first["note_id"], base_revision_id=second["revision_id"], **(edit | {"idempotency_key": "external"})))
    assert target.read_text(encoding="utf-8").startswith("# Manually edited")


@pytest.mark.skipif(os.name != "nt", reason="G3-A existing-note edits require Windows exclusive handles.")
def test_fixed_source_revisions_and_scope_validation(note_service):
    notes, source = note_service
    service = notes.service
    (service.knowledge_root / "other.md").write_text("# Other\n", encoding="utf-8")
    other = service.sync_markdown("other.md")
    assert_error("INVALID_NOTE_SOURCE", lambda: notes.create_note(**note_request(source, source_view_id=other["view_id"])))
    assert_error("INVALID_NOTE_SOURCE", lambda: notes.create_note(**note_request(source, source_revision_id=other["revision_id"])))
    assert_error("INVALID_NOTE_SOURCE", lambda: notes.create_note(**note_request(source, source_file_id=other["file_id"])))
    for scope in ({"line_start": True, "line_end": 2}, {"line_start": 3, "line_end": 2},
                  {"line_start": 1}, {"line_start": 1, "line_end": 2, "extra": 3},
                  {"page_start": 1, "page_end": 1}):
        assert_error("INVALID_SOURCE_SCOPE", lambda: notes.create_note(**note_request(source, source_scope=scope)))
    assert_error("INVALID_RANGE", lambda: notes.create_note(**note_request(source, source_scope={"line_start": 1, "line_end": 4})))
    first = notes.create_note(**note_request(source))
    (service.knowledge_root / "source.md").write_text("# Replacement text\n", encoding="utf-8")
    new_source = service.sync_markdown("source.md")
    assert notes.read_note(first["note_id"])["source_revision_id"] == source["revision_id"]
    second = notes.edit_note(first["note_id"], base_revision_id=first["revision_id"], **note_request(
        new_source, idempotency_key="explicit-source-update", source_scope={"line_start": 1, "line_end": 1}))
    assert notes.read_note(first["note_id"])["source_revision_id"] == new_source["revision_id"]
    assert notes.read_note(first["note_id"], first["revision_id"])["source_revision_id"] == source["revision_id"]
    assert second["version"] == 2


def test_source_grants_revocation_disabled_and_owner_only_write(note_service, monkeypatch):
    notes, source = note_service
    first = notes.create_note(**note_request(source))
    access = AccessService(notes.service, "owner-test-key")
    access.create_client("reader")
    access.create_client("other")
    reader, other = Actor("reader"), Actor("other")
    access.set_grant("reader", source["file_id"], source["revision_id"], source["view_id"], True)
    assert notes.read_note(first["note_id"], actor=reader)["version"] == 1
    with pytest.raises(KnowledgeError) as denied:
        notes.read_note(first["note_id"], actor=other)
    assert denied.value.status == 404
    assert_error("OWNER_REQUIRED", lambda: notes.create_note(**note_request(source), actor=reader))
    assert_error("OWNER_REQUIRED", lambda: notes.recover_operation(first["operation_id"], actor=reader))
    original_snapshot = notes.service._snapshot_bytes

    def revoke_during_read(revision):
        content = original_snapshot(revision)
        if revision.revision_id == first["revision_id"]:
            access.set_grant("reader", source["file_id"], source["revision_id"], source["view_id"], False)
        return content

    monkeypatch.setattr(notes.service, "_snapshot_bytes", revoke_during_read)
    with pytest.raises(KnowledgeError) as revoked:
        notes.read_note(first["note_id"], first["revision_id"], actor=reader)
    assert revoked.value.status == 404
    monkeypatch.setattr(notes.service, "_snapshot_bytes", original_snapshot)
    access.set_grant("reader", source["file_id"], source["revision_id"], source["view_id"], True)
    access.set_enabled("reader", False)
    for revision_id in (None, first["revision_id"]):
        with pytest.raises(KnowledgeError) as disabled:
            notes.read_note(first["note_id"], revision_id, actor=reader)
        assert disabled.value.status == 404


def test_pdf_scope_uses_fixed_physical_pages(note_service):
    notes, _ = note_service
    service = notes.service
    (service.knowledge_root / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    submitted = service.sync_pdf("book.pdf", allow_cloud=True)
    ready = complete(service, FakeParser(), submitted["job_id"])
    source = {"file_id": ready["file_id"], "revision_id": ready["revision_id"], "view_id": ready["view_id"]}
    request = note_request(source, source_scope={"page_start": 1, "page_end": 2})
    first = notes.create_note(**request)
    assert notes.read_note(first["note_id"])["source_scope"] == request["source_scope"]
    assert_error("INVALID_RANGE", lambda: notes.create_note(**(request | {
        "idempotency_key": "out-of-page", "relative_path": "notes/invalid.md", "source_scope": {"page_start": 1, "page_end": 999}})))


def test_note_plaintext_byte_limit_without_database(tmp_path):
    from types import SimpleNamespace
    root, data = tmp_path / "knowledge", tmp_path / "data"
    root.mkdir()
    service = SimpleNamespace(knowledge_root=root, data_root=data)
    source = {"file_id": "f", "revision_id": "r", "view_id": "v"}
    for markdown, code in (("bad\0text", "INVALID_NOTE_INPUT"), ("中" * (MAX_NOTE_BYTES // 3 + 1), "NOTE_TOO_LARGE")):
        assert_error(code, lambda: prepare_input(service, **note_request(source, markdown=markdown)))
