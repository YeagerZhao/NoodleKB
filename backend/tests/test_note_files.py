"""Real file operations only: no database, providers or private source data."""

import hashlib
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb import note_files


@pytest.fixture
def service(roots):
    knowledge, data = roots
    return SimpleNamespace(knowledge_root=knowledge, data_root=data)


@pytest.mark.parametrize("path", [
    "other/note.md", "notes.md", "notes/../other.md", "notes/./note.md", "/notes/a.md",
    "C:/notes/a.md", "notes/a.md:stream", "notes/CON.md", "notes/com1/a.md", "notes/NUL.txt.md",
    "notes/dir./a.md", "notes/dir /a.md", "notes/a.md ", "notes/a.md.", "notes/.git/a.md",
    "notes/a.pdf", "notes/a?.md", "notes//a.md", "notes/a\x00.md",
])
def test_invalid_paths_are_rejected_without_creating_directories(service, path):
    with pytest.raises(KnowledgeError) as error:
        note_files.normalize_note_path(service, path)
    assert error.value.code == "PATH_OUT_OF_SCOPE"
    assert not (service.knowledge_root / "notes").exists()


def test_missing_inspection_does_not_create_parents_and_paths_are_canonical(service):
    assert note_files.normalize_note_path(service, "NOTES\\chapter\\note.MD") == "notes/chapter/note.MD"
    assert note_files.inspect_note_file(service, "notes/missing/a.md") is None
    assert not (service.knowledge_root / "notes").exists()


def test_new_file_has_stable_identity_and_cannot_overwrite_existing_target(service):
    path = "notes/chapter/a.md"
    with note_files.exclusive_note_file(service, path, create=True) as stream:
        identity = note_files.identity_of(stream)
        note_files.write_note_bytes(stream, b"# Long original\n")
        assert note_files.identity_of(stream) == identity
        note_files.write_note_bytes(stream, b"# Short\n")
        stream.seek(0)
        assert stream.read() == b"# Short\n"
    assert note_files.inspect_note_file(service, path) == {
        "identity": identity, "content_sha256": hashlib.sha256(b"# Short\n").hexdigest(), "byte_size": 8,
    }
    with pytest.raises(KnowledgeError) as error:
        with note_files.exclusive_note_file(service, path, create=True):
            pytest.fail("Existing target was opened for creation")
    assert error.value.code == "TARGET_EXISTS"
    assert (service.knowledge_root / path).read_bytes() == b"# Short\n"


def test_internal_data_directory_and_nonregular_target_are_rejected(service):
    service.data_root = service.knowledge_root / "notes" / "internal"
    with pytest.raises(KnowledgeError) as error:
        note_files.normalize_note_path(service, "notes/internal/a.md")
    assert error.value.code == "PATH_OUT_OF_SCOPE"
    (service.knowledge_root / "notes" / "directory.md").mkdir(parents=True)
    with pytest.raises(KnowledgeError) as error:
        note_files.inspect_note_file(service, "notes/directory.md")
    assert error.value.code == "NOTE_FILE_UNSAFE"


def test_hardlinked_target_is_not_claimed(service):
    notes = service.knowledge_root / "notes"
    notes.mkdir()
    (notes / "a.md").write_bytes(b"# Original\n")
    os.link(notes / "a.md", notes / "b.md")
    with pytest.raises(KnowledgeError) as error:
        note_files.inspect_note_file(service, "notes/b.md")
    assert error.value.code == "NOTE_FILE_UNSAFE"


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows CreateFileW sharing semantics")
def test_windows_exclusive_handle_blocks_other_opens_and_releases_after_exception(service):
    target = service.knowledge_root / "notes" / "a.md"
    with pytest.raises(RuntimeError, match="interrupt"):
        with note_files.exclusive_note_file(service, "notes/a.md", create=True) as stream:
            identity = note_files.identity_of(stream)
            note_files.write_note_bytes(stream, b"# Before\n")
            with pytest.raises(PermissionError):
                target.open("r+b")
            with pytest.raises(PermissionError):
                target.open("rb")
            with pytest.raises(KnowledgeError) as error:
                with note_files.exclusive_note_file(service, "notes/a.md"):
                    pytest.fail("Second exclusive handle unexpectedly succeeded")
            assert error.value.code == "NOTE_FILE_BUSY"
            raise RuntimeError("interrupt")
    with target.open("r+b") as outside:
        assert outside.read() == b"# Before\n"
    with note_files.exclusive_note_file(service, "notes/a.md") as stream:
        assert note_files.identity_of(stream) == identity
        note_files.write_note_bytes(stream, b"# After\n")
    assert target.read_bytes() == b"# After\n"
    assert note_files.inspect_note_file(service, "notes/a.md")["identity"] == identity


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows junction boundary")
def test_junction_parent_is_rejected_without_touching_its_target(service, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    notes = service.knowledge_root / "notes"
    notes.mkdir()
    link = notes / "linked"
    env = os.environ | {"NOODLE_TEST_LINK": str(link), "NOODLE_TEST_TARGET": str(outside)}
    subprocess.run([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:NOODLE_TEST_LINK "
        "-Target $env:NOODLE_TEST_TARGET | Out-Null",
    ], env=env, check=True, capture_output=True, timeout=15)
    try:
        for operation in (note_files.inspect_note_file, note_files.exclusive_note_file):
            with pytest.raises(KnowledgeError) as error:
                if operation is note_files.exclusive_note_file:
                    with operation(service, "notes/linked/a.md", create=True):
                        pytest.fail("Junction target opened")
                else:
                    operation(service, "notes/linked/a.md")
            assert error.value.code == "PATH_OUT_OF_SCOPE"
        assert list(outside.iterdir()) == []
    finally:
        link.rmdir()


def test_other_platform_keeps_edits_unsupported_but_allows_new_files(service, monkeypatch):
    monkeypatch.setattr(note_files, "_WINDOWS", False)
    with note_files.exclusive_note_file(service, "notes/a.md", create=True) as stream:
        note_files.write_note_bytes(stream, b"# Candidate\n")
    with pytest.raises(KnowledgeError) as error:
        with note_files.exclusive_note_file(service, "notes/a.md"):
            pytest.fail("Unsupported edit was opened")
    assert error.value.code == "NOTE_EDIT_UNSUPPORTED"
    assert (service.knowledge_root / "notes/a.md").read_bytes() == b"# Candidate\n"


def test_unexpected_os_error_does_not_expose_private_path(service, monkeypatch):
    def failed_open(*args, **kwargs):
        raise OSError("private-content-and-path")

    monkeypatch.setattr(note_files, "_WINDOWS", True)
    monkeypatch.setattr(note_files, "_windows_stream", failed_open)
    with pytest.raises(KnowledgeError) as error:
        note_files.inspect_note_file(service, "notes/a.md")
    assert error.value.code == "NOTE_FILE_IO_ERROR"
    assert "private" not in str(error.value)
