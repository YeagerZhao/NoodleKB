import pytest
from sqlalchemy import text

from noodlekb.errors import KnowledgeError
from noodlekb.service import FileService


def test_library_database_rejects_different_root_and_snapshot_directory(database, roots, tmp_path):
    knowledge, data = roots
    other_knowledge = tmp_path / "other-knowledge"
    other_knowledge.mkdir()
    (knowledge / "guide.md").write_bytes(b"# Original")
    (other_knowledge / "guide.md").write_bytes(b"# Different")
    first = FileService(database, knowledge, data)
    first.start()
    try:
        original = first.sync_markdown("guide.md")
        second = FileService(database, other_knowledge, data)
        with pytest.raises(KnowledgeError) as error:
            second.start()
        assert error.value.code == "INSTANCE_ALREADY_RUNNING"
    finally:
        first.stop()
    for candidate in (second, FileService(database, knowledge, tmp_path / "other-data")):
        with pytest.raises(KnowledgeError) as error:
            candidate.start()
        assert error.value.code == "LIBRARY_ROOT_MISMATCH"
    first.start()
    try:
        assert first.read_revision(original["file_id"])["text"] == "# Original"
    finally:
        first.stop()


def test_revision_roundtrip_and_copy_identity(database, roots):
    engine = database
    knowledge, data = roots
    original = "# Guide\n\n## One\nFirst version.\n"
    path = knowledge / "guide.md"
    path.write_text(original, encoding="utf-8", newline="\n")
    service = FileService(engine, knowledge, data)
    service.start()
    try:
        first = service.sync_markdown("guide.md")
        repeat = service.sync_markdown("guide.md")
        assert not repeat["changed"] and repeat["revision_id"] == first["revision_id"]
        (knowledge / "copy.md").write_bytes(path.read_bytes())
        copy = service.sync_markdown("copy.md")
        assert copy["file_id"] != first["file_id"]
        assert copy["content_sha256"] == first["content_sha256"]
        updated = original + "\nSecond version.\n"
        path.write_text(updated, encoding="utf-8", newline="\n")
        second = service.sync_markdown("guide.md")
        assert second["file_id"] == first["file_id"]
        assert second["revision_id"] != first["revision_id"]
        assert service.read_revision(first["file_id"], first["revision_id"])["text"] == original
        assert service.read_revision(first["file_id"])["text"] == updated
        assert service.read_revision(first["file_id"], line_start=3, line_end=3)["text"] == "## One\n"
        assert all(row["visibility"] == "PRIVATE" for row in service.list_files())
    finally:
        service.stop()
    restarted = FileService(engine, knowledge, data)
    restarted.start()
    try:
        assert restarted.read_revision(first["file_id"], first["revision_id"])["text"] == original
    finally:
        restarted.stop()


def test_boundary_encoding_and_empty_input(database, roots):
    engine = database
    knowledge, data = roots
    (knowledge.parent / "outside.md").write_text("outside", encoding="utf-8")
    (knowledge / "wrong.pdf").write_bytes(b"not parsed in this step")
    (knowledge / "bad.md").write_bytes(b"\xff")
    (knowledge / "empty.md").write_bytes(b"")
    service = FileService(engine, knowledge, data)
    service.start()
    try:
        for name, code in [("../outside.md", "PATH_OUT_OF_SCOPE"),
                           ("wrong.pdf", "UNSUPPORTED_FORMAT"), ("bad.md", "INVALID_ENCODING")]:
            with pytest.raises(KnowledgeError) as error:
                service.sync_markdown(name)
            assert error.value.code == code
        assert service.list_files() == []  # Invalid UTF-8 must not leave a registered file.
        empty = service.sync_markdown("empty.md")
        assert empty["status"] == "EMPTY"
        assert service.read_revision(empty["file_id"])["text"] == ""
    finally:
        service.stop()


def test_second_instance_and_corrupt_snapshot_are_rejected(database, roots):
    engine = database
    knowledge, data = roots
    (knowledge / "guide.md").write_text("# Original\n", encoding="utf-8")
    first = FileService(engine, knowledge, data)
    first.start()
    try:
        second = FileService(engine, knowledge, data)
        with pytest.raises(KnowledgeError) as error:
            second.start()
        assert error.value.code == "INSTANCE_ALREADY_RUNNING"
        saved = first.sync_markdown("guide.md")
        with engine.connect() as connection:
            reference = connection.execute(
                text("SELECT snapshot_ref FROM file_revisions WHERE revision_id=:revision"),
                {"revision": saved["revision_id"]},
            ).scalar_one()
        (data / reference).write_bytes(b"corrupt")
        with pytest.raises(KnowledgeError) as error:
            first.read_revision(saved["file_id"])
        assert error.value.code == "SNAPSHOT_CORRUPTED"
        (data / reference).unlink()
        with pytest.raises(KnowledgeError) as error:
            first.read_revision(saved["file_id"])
        assert error.value.code == "SNAPSHOT_MISSING"
    finally:
        first.stop()
