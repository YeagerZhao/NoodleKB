"""One configured folder pair per PostgreSQL library."""

import hashlib
import os

from sqlalchemy import text

from .errors import KnowledgeError


def bind_library(connection, knowledge_root, data_root):
    # Advisory locks are database scoped. The table OID distinguishes test schemas
    # and identifies the real catalog even with more than one schema on search_path.
    key = connection.execute(text("SELECT 'library_binding'::regclass::oid::bigint")).scalar_one()
    if not connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar_one():
        raise KnowledgeError("INSTANCE_ALREADY_RUNNING", "这个数据库中的资料库已有服务运行。", 409)

    requested = (os.path.normcase(str(knowledge_root)), os.path.normcase(str(data_root)))
    existing = connection.execute(text("SELECT knowledge_root, data_root FROM library_binding WHERE slot = 1")).one_or_none()
    if existing is not None:
        if tuple(existing) != requested:
            raise KnowledgeError("LIBRARY_ROOT_MISMATCH", "资料根目录或快照目录与数据库绑定不一致。", 409)
        return key

    # In older databases the original knowledge root was never stored. At least
    # verify the configured snapshot directory before adopting the original pair.
    revisions = connection.execute(text("SELECT DISTINCT snapshot_ref, byte_size, content_sha256 FROM file_revisions"))
    for reference, size, fingerprint in revisions:
        try:
            path = (data_root / reference).resolve(strict=True)
            valid = False
            if path.is_relative_to(data_root) and path.is_file():
                with path.open("rb") as stream:
                    valid = (os.fstat(stream.fileno()).st_size == size
                             and hashlib.file_digest(stream, "sha256").hexdigest() == fingerprint)
        except (OSError, RuntimeError):
            valid = False
        if not valid:
            raise KnowledgeError("LIBRARY_ROOT_MISMATCH", "无法在配置的目录核对旧快照，请使用原资料库配置。", 409)
    connection.execute(
        text("INSERT INTO library_binding (slot, knowledge_root, data_root) VALUES (1, :root, :data)"),
        {"root": requested[0], "data": requested[1]},
    )
    return key
