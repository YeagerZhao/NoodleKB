"""Reconcile observed paths without guessing the identity of moved files."""

import hashlib
import os
import stat
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from .errors import KnowledgeError
from .models import FileRevision, SourceFile


def path_key(path: str) -> str:
    return os.path.normcase(path).replace("\\", "/")


def file_identity(info) -> str | None:
    if info.st_ino > 0 and info.st_nlink == 1:
        return f"{info.st_dev}:{info.st_ino}"
    return None


def _absent(service, relative_path):
    root = service.knowledge_root
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise OSError("library root is unavailable")
    target = root
    parts = Path(relative_path).parts
    for index, part in enumerate(parts, start=1):
        target = target / part
        try:
            info = target.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return True
        # An ordinary managed file can be replaced by a link, directory or
        # other out-of-scope node. Treat the original as absent without following it.
        if getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT:
            return True
        expected = stat.S_ISREG if index == len(parts) else stat.S_ISDIR
        if not expected(info.st_mode):
            return True
    return False


def _move_matches(path, identity, revision):
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if file_identity(before) != identity:
            raise OSError("target identity changed")
        data = stream.read(revision.byte_size + 1)
        after = os.fstat(stream.fileno())
    current = path.stat(follow_symlinks=False)
    if any(
        (file_identity(info), info.st_size, info.st_mtime_ns)
        != (identity, before.st_size, before.st_mtime_ns)
        for info in (after, current)
    ):
        raise OSError("target changed while reading")
    return len(data) == revision.byte_size and hashlib.sha256(data).hexdigest() == revision.content_sha256


def reconcile_paths(service, candidates, complete):
    """Compare inventory before registering paths that may be move destinations."""
    observed = {path_key(path.as_posix()): path for path in candidates}
    moved, withdrawn = [], []
    with service.job_transaction() as session:
        by_path = {file.path_key: file for file in session.scalars(
            select(SourceFile).where(SourceFile.withdrawn_at.is_(None))
        )}
        new = observed.keys() - by_path.keys()
        if not complete:
            pending = [observed[key] for key in sorted(new)] if by_path.keys() - observed.keys() else []
            return moved, withdrawn, pending, True
        try:
            missing = [
                file for key, file in by_path.items()
                if key not in observed and _absent(service, file.relative_path)
            ]
            targets = defaultdict(list)
            if any(file.fs_identity for file in missing):
                for key in sorted(new):
                    relative = observed[key]
                    target, _, _ = service._source(relative.as_posix(), relative.suffix.lower(), folder_scan=True)
                    identity = file_identity(target.stat(follow_symlinks=False))
                    if identity:
                        targets[identity].append(relative)
        except (OSError, KnowledgeError) as error:
            if isinstance(error, KnowledgeError) and error.status >= 500:
                raise
            return moved, withdrawn, [observed[key] for key in sorted(new)], True

        counts = Counter(file.fs_identity for file in by_path.values())
        accepted = set()
        pending = []
        for file in sorted(missing, key=lambda item: item.path_key):
            possible = targets.get(file.fs_identity, [])
            match = possible[0] if len(possible) == 1 and counts[file.fs_identity] == 1 else None
            revision = session.get(FileRevision, file.observed_revision_id)
            try:
                if not _absent(service, file.relative_path):
                    if match is not None:
                        pending.append(match)
                    continue
                if match is not None and match.suffix.lower() == Path(file.relative_path).suffix.lower() and revision:
                    target, displayed, key = service._source(match.as_posix(), match.suffix.lower(), folder_scan=True)
                    if _move_matches(target, file.fs_identity, revision):
                        if not _absent(service, file.relative_path):
                            pending.append(match)
                            continue
                        moved.append({"from_path": file.relative_path, "to_path": displayed,
                                      "file_id": file.file_id, "revision_id": revision.revision_id})
                        file.relative_path, file.path_key = displayed, key
                        file.last_sync_at = datetime.now(timezone.utc)
                        file.observation_error = None
                        accepted.add(key)
                        continue
            except (OSError, KnowledgeError) as error:
                if isinstance(error, KnowledgeError) and error.status >= 500:
                    raise
                return moved, withdrawn, [observed[key] for key in sorted(new - accepted)], True
            file.withdrawn_at = datetime.now(timezone.utc)
            withdrawn.append({"relative_path": file.relative_path, "file_id": file.file_id})
        return moved, withdrawn, pending, bool(pending)
