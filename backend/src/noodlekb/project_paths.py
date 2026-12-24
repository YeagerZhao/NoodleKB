"""Resolve logical source names at the filesystem boundary only."""
from pathlib import Path, PureWindowsPath

from .errors import KnowledgeError


def folder_identity(path):
    from .service import check_unlinked_path
    try:
        check_unlinked_path(Path(path.anchor), Path(*path.parts[1:]))
        info = path.stat(follow_symlinks=False)
        if path.is_dir() and info.st_ino and path.resolve(strict=True) == path:
            return f"{info.st_dev}:{info.st_ino}"
    except (RuntimeError, OSError):
        pass
    raise KnowledgeError("PROJECT_DIRECTORY", "目录不可用或位置已变化，请检查原文件夹和磁盘连接。", 409)


def project_for_path(service, relative):
    parts = Path(relative).parts
    # Projects never nest. Existing libraries have one or two levels below sources.
    for n in (2, 3):
        if len(parts) >= n:
            project = service._project_roots.get("/".join(parts[:n]).casefold())
            if project:
                return project
    return None


def source_parts(service, relative):
    """Return an authorized physical root and a path relative to it, never a fallback."""
    local = Path(relative)
    win = PureWindowsPath(relative)
    if local.anchor or win.anchor or ".." in win.parts or any(":" in p for p in win.parts):
        raise KnowledgeError("PATH_OUT_OF_SCOPE", "只允许项目内的相对路径。", 403)
    project = project_for_path(service, local)
    if project:
        root = Path(project["root_path"]) if project["root_path"] else service.knowledge_root / project["prefix"]
        if project["root_identity"] and folder_identity(root) != project["root_identity"]:
            raise KnowledgeError("PROJECT_DIRECTORY_CHANGED", "此位置的文件夹已被替换，请恢复原目录。", 409)
        if project["root_path"]:
            return root, Path(*local.parts[len(Path(project["prefix"]).parts):])
    return service.knowledge_root, local


def require_move(service, old, new):
    origin = project_for_path(service, old)
    target = project_for_path(service, new)
    if origin != target:
        raise KnowledgeError("PROJECT_SCOPE", "不能跨项目移动文件。", 409)
    if origin and not origin["allow_moves"]:
        raise KnowledgeError("PROJECT_MOVES_DISABLED", "请先在项目内允许整理和移出原件。", 403)
