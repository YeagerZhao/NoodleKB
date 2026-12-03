import hashlib
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.service import PARSE_PROFILE_HASH, FileService
from test_pdf_ingest import FakeParser, complete, FIXTURES


def migrate(database, operation, revision):
    """Run each historical migration on this test's existing schema connection."""
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with database.connect() as connection:
        config.attributes["connection"] = connection
        operation(config, revision)


def test_upgrade_existing_library_without_rewriting_snapshots(database, roots):
    knowledge, data = roots
    migrate(database, command.downgrade, "0002_pdf_parse_jobs")
    content = b"# Legacy"
    fingerprint = hashlib.sha256(content).hexdigest()
    reference = f"snapshots/{fingerprint}.md"
    path = knowledge / "legacy.md"
    path.write_bytes(content)
    (data / "snapshots").mkdir(parents=True)
    (data / reference).write_bytes(content)
    with database.begin() as db:
        db.execute(text("""
            INSERT INTO files(file_id, relative_path, path_key, status, last_sync_at)
            VALUES ('legacy', 'legacy.md', 'legacy.md', 'PARSED', now())
        """))
        db.execute(text("""
            INSERT INTO file_revisions(revision_id, file_id, content_sha256, snapshot_ref, byte_size, created_at)
            VALUES ('old-revision', 'legacy', :sha, :reference, :size, now())
        """), {"sha": fingerprint, "reference": reference, "size": len(content)})
        db.execute(text("""
            INSERT INTO parsed_views(view_id, revision_id, parse_profile_hash, title, headings, status)
            VALUES ('old-view', 'old-revision', :profile, 'Legacy', '[]', 'PARSED')
        """), {"profile": PARSE_PROFILE_HASH})
        db.execute(text("UPDATE files SET observed_revision_id = 'old-revision' WHERE file_id = 'legacy'"))

    migrate(database, command.upgrade, "head")
    incorrect = data.parent / "bad-snapshots"
    (incorrect / "snapshots").mkdir(parents=True)
    (incorrect / reference).write_bytes(b"?" * len(content))
    with pytest.raises(KnowledgeError) as error:
        FileService(database, knowledge, incorrect).start()
    assert error.value.code == "LIBRARY_ROOT_MISMATCH"
    service = FileService(database, knowledge, data)
    service.start()
    try:
        assert service.read_revision("legacy", view_id="old-view")["text"] == "# Legacy"
        current, = sync_folder(service)["files"]
        assert (current["outcome"], current["revision_id"]) == ("unchanged", "old-revision")
        path.rename(knowledge / "renamed.md")
        assert sync_folder(service)["moves"][0]["file_id"] == "legacy"
        (knowledge / "renamed.md").unlink()
        sync_folder(service)
        assert service.read_revision("legacy", revision_id="old-revision")["text"] == "# Legacy"
    finally:
        service.stop()
    with pytest.raises(RuntimeError, match="Withdrawn history exists"):
        migrate(database, command.downgrade, "0002_pdf_parse_jobs")


def test_old_pdf_view_survives_access_upgrade(database, roots):
    knowledge, data = roots
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    service = FileService(database, knowledge, data)
    service.start()
    try:
        job = service.sync_pdf("book.pdf", allow_cloud=True)
        ready = complete(service, FakeParser(), job["job_id"])
        before = service.read_revision(ready["file_id"], view_id=ready["view_id"], page=2)
    finally:
        service.stop()
    migrate(database, command.downgrade, "0002_pdf_parse_jobs")
    migrate(database, command.upgrade, "head")
    service.start()
    try:
        assert service.read_revision(ready["file_id"], view_id=ready["view_id"], page=2) == before
    finally:
        service.stop()
