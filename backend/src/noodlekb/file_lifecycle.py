"""Reconcile observed paths without guessing the identity of moved files."""

import hashlib
import os
import stat
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from .errors import KnowledgeError
from .models import FileRevision, OrganizationOperation, SourceFile


def path_key(path: str) -> str:
    return os.path.normcase(path).replace("\\", "/")


def pending_move_paths(session):
    plans = session.scalars(select(OrganizationOperation.payload).where(
        OrganizationOperation.state.in_(("PREPARED", "NEEDS_REVIEW"))))
    return {path_key(plan[key]) for plan in plans for key in ("from_path", "to_path")}


def update_position(file, displayed, target_key, now):
    file.relative_path, file.path_key = displayed, target_key
    file.withdrawn_at, file.observation_error, file.last_sync_at = None, None, now


def file_identity(info) -> str | None:
    if info.st_ino > 0 and info.st_nlink == 1:
        return f"{info.st_dev}:{info.st_ino}"
    return None


def require_same_identity(file, identity):
    if file is not None and file.fs_identity is not None and file.fs_identity != identity:
        raise KnowledgeError("FILE_IDENTITY_CHANGED", "此路径上的文件已更换，请先同步资料目录。", 409)


def _path_info(service, relative_path):
    from .project_paths import source_parts
    root, relative_path = source_parts(service, relative_path)
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise OSError("library root is unavailable")
    target = root
    parts = Path(relative_path).parts
    for index, part in enumerate(parts, start=1):
        target = target / part
        try:
            info = target.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        # An ordinary managed file can be replaced by a link, directory or
        # other out-of-scope node. Treat the original as absent without following it.
        if getattr(info, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT:
            return None
        expected = stat.S_ISREG if index == len(parts) else stat.S_ISDIR
        if not expected(info.st_mode):
            return None
    return info


def _displaced(service, file, relative_path, revision=None):
    info = _path_info(service, relative_path)
    if info is None or (file.fs_identity is not None and file_identity(info) != file.fs_identity):
        return True
    if file.fs_identity is None and revision is not None:
        target, _, _ = service._source(
            relative_path, Path(relative_path).suffix.lower(), folder_scan=True,
        )
        return not _move_matches(target, file_identity(info), revision)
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


def reconcile_paths(service, candidates, complete, *, prefix=None):
    """Compare inventory before registering paths that may be move destinations."""
    observed = {path_key(path.as_posix()): path for path in candidates}
    moved, withdrawn = [], []
    with service.job_transaction() as session:
        # The durable operation is authoritative until its owner recovers it.
        # Neither path can be claimed or withdrawn by ordinary reconciliation.
        reserved = pending_move_paths(session)
        active = select(SourceFile).where(SourceFile.withdrawn_at.is_(None))
        if prefix:
            # A partial scan is authoritative only inside its own project.
            boundary = path_key(prefix) + "/"
            if any(not key.startswith(boundary) for key in observed):
                raise KnowledgeError("PROJECT_SCOPE", "同步清单超出项目范围。", 409)
            reserved = {key for key in reserved if key.startswith(boundary)}
            active = active.where(SourceFile.path_key.startswith(boundary, autoescape=True))
        else:
            # A main-library scan did not inspect any independently bound folders.
            for project in service._project_roots.values():
                if project["root_path"]:
                    active = active.where(~SourceFile.path_key.startswith(path_key(project["prefix"]) + "/", autoescape=True))
        held = [observed.pop(key) for key in sorted(reserved & observed.keys())]
        by_path = {file.path_key: file for file in session.scalars(active) if file.path_key not in reserved}
        new = observed.keys() - by_path.keys()
        available = set(new)
        try:
            displaced = {}
            for key, file in by_path.items():
                if key not in observed and not complete:
                    continue
                seen_path = observed[key].as_posix() if key in observed else file.relative_path
                revision = session.get(FileRevision, file.observed_revision_id) if file.fs_identity is None else None
                if _displaced(service, file, seen_path, revision):
                    displaced[key] = file
                    if key in observed:
                        available.add(key)

            if not complete:
                pending = available if displaced or by_path.keys() - observed.keys() else set()
                return moved, withdrawn, held + [observed[key] for key in sorted(pending)], True

            targets = defaultdict(list)
            if any(file.fs_identity for file in displaced.values()):
                for key in sorted(available):
                    relative = observed[key]
                    target, displayed, target_key = service._source(
                        relative.as_posix(), relative.suffix.lower(), folder_scan=True,
                    )
                    if target_key != key:
                        raise OSError("target path changed")
                    identity = file_identity(target.stat(follow_symlinks=False))
                    if identity:
                        targets[identity].append((target, displayed, target_key))

            counts = Counter(file.fs_identity for file in by_path.values())
            matches = {}
            for key, file in sorted(displaced.items()):
                possible = targets.get(file.fs_identity, [])
                if len(possible) != 1 or counts[file.fs_identity] != 1:
                    continue
                target, displayed, target_key = possible[0]
                if target.suffix.lower() != Path(file.relative_path).suffix.lower():
                    continue
                revision = session.get(FileRevision, file.observed_revision_id)
                if revision is not None and _move_matches(target, file.fs_identity, revision):
                    matches[key] = (displayed, target_key, revision.revision_id)

            for key, file in displaced.items():
                seen_path = observed[key].as_posix() if key in observed else file.relative_path
                revision = session.get(FileRevision, file.observed_revision_id) if file.fs_identity is None else None
                if not _displaced(service, file, seen_path, revision):
                    raise OSError("source identity changed during reconciliation")
        except (OSError, KnowledgeError) as error:
            if isinstance(error, KnowledgeError) and error.status >= 500:
                raise
            return moved, withdrawn, held + [observed[key] for key in sorted(available)], True

        now = datetime.now(timezone.utc)
        for file in displaced.values():
            file.withdrawn_at = now
        # Release every displaced path before activating any moves, including path swaps.
        session.flush()

        for key, file in sorted(displaced.items()):
            match = matches.get(key)
            if match is None:
                withdrawn.append({"relative_path": file.relative_path, "file_id": file.file_id})
                continue
            displayed, target_key, revision_id = match
            moved.append({"from_path": file.relative_path, "to_path": displayed,
                          "file_id": file.file_id, "revision_id": revision_id})
            update_position(file, displayed, target_key, now)
        return moved, withdrawn, held, bool(reserved)
