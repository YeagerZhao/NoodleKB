from pathlib import Path

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.service import FileService
from noodlekb.models import SourceFile


PDF = Path(__file__).resolve().parents[2] / "evals/fixtures/g0/source/reading-guide.pdf"


@pytest.mark.parametrize("suffix", [".md", ".pdf"])
def test_move_and_old_path_reuse_in_same_scan(database, roots, suffix):
    knowledge, data = roots
    original = knowledge / f"original{suffix}"
    moved = knowledge / f"moved{suffix}"
    content = PDF.read_bytes() if suffix == ".pdf" else b"# Original"
    original.write_bytes(content)
    service = FileService(database, knowledge, data)
    sync_one = service.sync_pdf if suffix == ".pdf" else service.sync_markdown
    service.start()
    try:
        first = sync_one(original.name)
        original.rename(moved)
        with pytest.raises(KnowledgeError) as error:
            sync_one(moved.name)
        assert error.value.code == "FILE_IDENTITY_CHANGED"
        original.write_bytes(content)

        with pytest.raises(KnowledgeError) as error:
            sync_one(original.name)
        assert (error.value.code, error.value.status) == ("FILE_IDENTITY_CHANGED", 409)
        assert [row["file_id"] for row in service.list_files()] == [first["file_id"]]

        result = sync_folder(service)
        assert result["status"] == "completed" and result["withdrawn"] == []
        assert result["moves"] == [{
            "from_path": original.name, "to_path": moved.name,
            "file_id": first["file_id"], "revision_id": first["revision_id"],
        }]
        replacement, = result["files"]
        assert replacement["relative_path"] == original.name and replacement["outcome"] == "created"
        assert replacement["file_id"] != first["file_id"]
        assert replacement["revision_id"] != first["revision_id"]
        assert {row["relative_path"]: row["file_id"] for row in service.list_files()} == {
            moved.name: first["file_id"], original.name: replacement["file_id"],
        }
        if suffix == ".md":
            read = service.read_revision(first["file_id"], first["revision_id"], view_id=first["view_id"])
            assert read["text"] == "# Original"
    finally:
        service.stop()


def test_paths_can_swap_without_swapping_file_ids(database, roots):
    knowledge, data = roots
    left = knowledge / "left.md"
    right = knowledge / "right.md"
    temporary = knowledge / "moving.md"
    left.write_bytes(b"# Left")
    right.write_bytes(b"# Right")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        first_left = service.sync_markdown(left.name)
        first_right = service.sync_markdown(right.name)
        left.rename(temporary)
        right.rename(left)
        temporary.rename(right)

        result = sync_folder(service)
        assert result["status"] == "completed" and result["withdrawn"] == [] and result["files"] == []
        assert {row["to_path"]: (row["file_id"], row["revision_id"]) for row in result["moves"]} == {
            left.name: (first_right["file_id"], first_right["revision_id"]),
            right.name: (first_left["file_id"], first_left["revision_id"]),
        }
        assert {row["relative_path"]: row["file_id"] for row in service.list_files()} == {
            left.name: first_right["file_id"], right.name: first_left["file_id"],
        }
    finally:
        service.stop()


def test_changed_legacy_identity_is_isolated_by_folder_sync(database, roots):
    knowledge, data = roots
    path = knowledge / "legacy.md"
    path.write_bytes(b"# Legacy")
    service = FileService(database, knowledge, data)
    service.start()
    try:
        old = service.sync_markdown("legacy.md")
        with service.job_transaction() as session:
            session.get(SourceFile, old["file_id"]).fs_identity = None
        path.write_bytes(b"# Different content without a legacy baseline")
        with pytest.raises(KnowledgeError) as error:
            service.sync_markdown("legacy.md")
        assert error.value.code == "FILE_IDENTITY_UNCONFIRMED"
        result = sync_folder(service)
        assert result["status"] == "completed"
        assert result["withdrawn"] == [{"relative_path": "legacy.md", "file_id": old["file_id"]}]
        new, = result["files"]
        assert new["file_id"] != old["file_id"]
        assert service.read_revision(old["file_id"], revision_id=old["revision_id"])["text"] == "# Legacy"
    finally:
        service.stop()
