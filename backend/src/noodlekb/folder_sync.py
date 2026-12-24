"""Discover local documents and delegate versioning to single-file ingestion."""

from os import scandir
from pathlib import Path

from .errors import KnowledgeError
from .file_lifecycle import file_identity, path_key, reconcile_paths
from .service import INTERNAL_PARTS, FileService, check_unlinked_path

_SUPPORTED = {".md", ".pdf"}


def _error(path: Path, code: str, message: str) -> dict:
    return {"relative_path": path.as_posix(), "code": code, "message": message}


def _discover(service: FileService, errors: list, prefix=None):
    from .notes import managed_note_inventory, require_unmanaged_note_path
    managed = managed_note_inventory(service)
    from .project_paths import source_parts
    if prefix is not None:
        from .project_scope import project_path
        project_path(service, prefix)
    pending = [Path(prefix or ".")]
    candidates = []
    visited = unsupported = 0
    while pending:
        directory = pending.pop()
        try:
            root, local = source_parts(service, directory)
            check_unlinked_path(root, local)
            with scandir(root / local) as entries:
                for entry in entries:
                    visited += 1
                    relative = directory / entry.name
                    path = root / local / entry.name
                    if not prefix and service._project_roots.get(relative.as_posix().casefold(), {}).get("root_path"):
                        errors.append(_error(relative, "PROJECT_OVERLAP", "同名目录与项目标识冲突，未扫描。"))
                        continue
                    if entry.name.casefold() in INTERNAL_PARTS or path == service.data_root:
                        continue
                    try:
                        if entry.is_symlink() or path.is_junction():
                            if prefix:
                                errors.append(_error(relative, "PATH_OUT_OF_SCOPE", "项目未跟随链接，保留原有记录。"))
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(relative)
                        elif entry.is_file(follow_symlinks=False):
                            # Exclude published/pending notes before identity reconciliation,
                            # not only before final ingestion. Other Markdown stays visible.
                            if path_key(relative.as_posix()) in managed[0]:
                                continue
                            if relative.suffix.lower() in _SUPPORTED:
                                # Windows DirEntry.stat may omit device/inode/link identity.
                                require_unmanaged_note_path(service, path_key(relative.as_posix()),
                                    file_identity(path.stat(follow_symlinks=False)), inventory=managed)
                                candidates.append(relative)
                            else:
                                unsupported += 1
                    except KnowledgeError as error:
                        errors.append(_error(relative, error.code, error.message))
                    except OSError:
                        errors.append(_error(relative, "FILE_UNREADABLE", "无法检查目录项。"))
        except KnowledgeError as error:
            errors.append(_error(directory, error.code, error.message))
        except OSError:
            errors.append(_error(directory, "DIRECTORY_UNREADABLE", "无法完整读取目录。"))
    return sorted(candidates, key=Path.as_posix), visited, unsupported


def sync_folder(service: FileService, *, prefix=None) -> dict:
    with service._inventory_lock:
        return _sync_inventory(service, prefix)


def _sync_inventory(service: FileService, prefix=None) -> dict:
    service._require_running()
    files, errors = [], []
    candidates, visited, unsupported = _discover(service, errors, prefix) if prefix else _discover(service, errors)
    moves, withdrawn, pending, deferred = reconcile_paths(service, candidates, complete=not errors, prefix=prefix)
    side_effects = {path_key(move["to_path"]) for move in moves}
    pending_paths = set(pending)
    to_ingest = [path for path in candidates if path not in pending_paths and path_key(path.as_posix()) not in side_effects]
    for relative in to_ingest:
        try:
            if relative.suffix.lower() == ".md":
                item = service.sync_markdown(relative.as_posix(), folder_scan=True)
                fields = ("file_id", "revision_id", "view_id", "outcome", "status")
            else:
                item = service.sync_pdf(relative.as_posix(), allow_cloud=False, folder_scan=True)
                fields = ("file_id", "revision_id", "view_id", "job_id", "outcome", "status")
        except KnowledgeError as error:
            if error.status >= 500:
                raise
            errors.append(_error(relative, error.code, error.message))
        except OSError:
            errors.append(_error(relative, "FILE_UNREADABLE", "无法完成该文件的同步。"))
        else:
            files.append({"relative_path": relative.as_posix(), **{name: item[name] for name in fields}})
    return {
        "status": "partial" if errors or deferred else "completed",
        "visited_entry_count": visited,
        "processed_count": len(to_ingest) + len(moves),
        "success_count": len(files) + len(moves),
        "failed_count": len(errors),
        "unsupported_file_count": unsupported,
        "files": files,
        "errors": sorted(errors, key=lambda entry: entry["relative_path"]),
        "moves": moves,
        "withdrawn": withdrawn,
        "pending_paths": [path.as_posix() for path in pending],
        "reconciliation": "deferred" if deferred else "completed",
    }
