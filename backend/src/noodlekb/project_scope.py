"""A logical project owns one nonoverlapping subtree of the bound local library."""
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Boolean, Column, String, Table, Text, select

from .errors import KnowledgeError
from .models import Base
from .organization_operations import valid_category
from .service import INTERNAL_PARTS, check_unlinked_path
from .project_paths import folder_identity, source_parts


projects = Table("projects", Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("workspace", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("prefix", Text, unique=True, nullable=False),
    Column("root_path", Text),
    Column("root_identity", Text),
    Column("allow_moves", Boolean, nullable=False, server_default="false"),
)


def within(path, prefix):
    return path.casefold().startswith(prefix.casefold() + "/")


def project_path(service, prefix):
    if not valid_category(prefix) or prefix.count("/") > 2:
        raise KnowledgeError("PROJECT_SCOPE", "资料库内请选 sources 下的一层或两层普通目录。", 422)
    root, relative = source_parts(service, prefix)
    check_unlinked_path(root, relative)
    path = root / relative
    if path.is_relative_to(service.data_root) or service.data_root.is_relative_to(path):
        raise KnowledgeError("PROJECT_SCOPE", "项目不能包含或使用内部快照目录。", 422)
    return path


def load_roots(service, connection):
    service._project_roots = {p["prefix"].casefold(): dict(p)
                              for p in connection.execute(select(projects)).mappings()}


def _public(row):
    return {key: row[key] for key in ("id", "workspace", "name", "prefix", "allow_moves")}


def for_workbench(service, project):
    # Absolute paths are private to the owner UI. Never pass them to MCP or a planner.
    row = service._project_roots[project["prefix"].casefold()]
    return project | {"path": row["root_path"] or str(service.knowledge_root / row["prefix"])}


def list_projects(service):
    return [_public(row) for row in sorted(service._project_roots.values(),
                                           key=lambda p: (p["workspace"], p["name"]))]


def project_for_prefix(service, path):
    for project in list_projects(service):
        prefix = project["prefix"]
        if prefix.casefold() == path.casefold() or within(path, prefix):
            return prefix
    return None


def get_project(service, project_id):
    for row in service._project_roots.values():
        if row["id"] == str(project_id):
            project_path(service, row["prefix"])
            return _public(row)
    raise KnowledgeError("PROJECT_NOT_FOUND", "未找到此项目。", 404)


def set_moves(service, project_id, allow_moves):
    service._require_running()
    with service._inventory_lock:
        with service.engine.begin() as db:
            row = db.execute(projects.update().where(projects.c.id == str(project_id))
                             .values(allow_moves=allow_moves).returning(projects)).mappings().one_or_none()
            if row is None:
                raise KnowledgeError("PROJECT_NOT_FOUND", "未找到此项目。", 404)
        service._project_roots = {**service._project_roots, row["prefix"].casefold(): dict(row)}
        return _public(row)


def _directory(service, directory, *, may_create=False):
    path = Path(directory.strip())
    if not path.anchor and path.parts[:1] == ("sources",):
        path = service.knowledge_root / path
    if (not path.is_absolute() or ".." in path.parts or path.drive.startswith(chr(92))
            or any(part.casefold() in INTERNAL_PARTS or ":" in part or part.endswith((" ", "."))
                   for part in path.parts[1:])):
        raise KnowledgeError("PROJECT_DIRECTORY", "请选择本机磁盘上的普通文件夹。", 422)
    # The Windows picker and Explorer can return an 8.3 spelling. Reject links
    # before normalizing it, then bind the full path and its directory identity.
    check_unlinked_path(Path(path.anchor), Path(*path.parts[1:]))
    path = path.resolve(strict=not may_create)
    if not may_create:
        folder_identity(path)
    return path


def _overlap(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def _folder_name(service, path, workspace):
    # Two independent folders may have the same leaf name. Only the label needs
    # disambiguation. Never rename a physical folder to satisfy a display constraint.
    names = {p["name"].casefold() for p in service._project_roots.values()
             if p["workspace"].casefold() == workspace.casefold()}
    label = path.name
    serial = 1
    while label.casefold() in names:
        serial += 1
        label = f"{path.name} ({serial})"
    return label


def create_project(service, workspace=None, name=None, prefix=None, *, mode=None, directory=None, allow_moves=None):
    # Path-only requests open or create. Keep the explicit legacy operations strict.
    opening = workspace is None and name is None and directory is not None
    if opening:
        workspace, allow_moves = "个人", False
    else:
        workspace, name = (workspace or "").strip(), (name or "").strip()
        if not all(v and "/" not in v and valid_category("sources/" + v) for v in (workspace, name)):
            raise KnowledgeError("PROJECT_INVALID", "请填写有效的工作区和项目名称。", 422)
        if (mode == "bind" and not directory) or (mode and prefix is not None) or (directory is not None and not mode):
            raise KnowledgeError("PROJECT_DIRECTORY", "请选择已有文件夹，或指定新项目的父目录。", 422)
    service._require_running()
    uid = str(uuid4())
    with service._inventory_lock:
        try:
            if directory is not None:
                path = _directory(service, directory, may_create=opening)
                if mode == "create":
                    path = path / name
            else:
                path = project_path(service, prefix or f"sources/{workspace}/{name}")
            if (path == Path(path.anchor) or service.knowledge_root.is_relative_to(path)
                    or _overlap(path, service.data_root)):
                raise KnowledgeError("PROJECT_SCOPE", "不能绑定整个磁盘、资料库根目录或内部数据目录。", 422)
            if opening:
                for existing in service._project_roots.values():
                    if path == Path(existing["root_path"] or service.knowledge_root / existing["prefix"]):
                        # Never recreate a disappeared registered folder or adopt its replacement.
                        folder_identity(path)
                        return get_project(service, existing["id"])
                if path.exists() and not path.is_dir():
                    raise KnowledgeError("PROJECT_DIRECTORY", "这个地址指向文件，请选择文件夹。", 422)
                name = _folder_name(service, path, workspace)
            external = not path.is_relative_to(service.knowledge_root)
            if external:
                # Keep OS paths out of citations, indexes, model inputs and delegated tools.
                label = name[:80] if not name.startswith(".") else "项目"
                prefix = f"sources/{label}-{uid[:8]}"
                if not valid_category(prefix):
                    raise KnowledgeError("PROJECT_DIRECTORY", "请输入有效的本地文件夹路径。", 422)
                if (service.knowledge_root / prefix).exists():
                    raise KnowledgeError("PROJECT_OVERLAP", "项目标识与资料库目录冲突，请重试。", 409)
            else:
                prefix = path.relative_to(service.knowledge_root).as_posix()
                project_path(service, prefix)
            for existing in service._project_roots.values():
                other = Path(existing["root_path"]) if existing["root_path"] else service.knowledge_root / existing["prefix"]
                if ((existing["workspace"].casefold(), existing["name"].casefold()) == (workspace.casefold(), name.casefold())
                        or _overlap(path, other) or _overlap(Path(prefix.casefold()), Path(existing["prefix"].casefold()))):
                    raise KnowledgeError("PROJECT_OVERLAP", "项目名称重复或目录与已有项目重叠。", 409)
            if mode != "bind" and not (opening and path.exists()):
                path.mkdir(exist_ok=mode is None and not opening, parents=opening or not directory)
            identity = folder_identity(path)
            if any(row["root_identity"] == identity for row in service._project_roots.values()):
                raise KnowledgeError("PROJECT_OVERLAP", "该文件夹已在其他位置绑定，请检查原项目路径。", 409)
        except FileExistsError:
            raise KnowledgeError("PROJECT_EXISTS", "此位置已被占用，请重新选择文件夹。", 409) from None
        except (ValueError, OSError, RuntimeError):
            raise KnowledgeError("PROJECT_DIRECTORY", "无法创建或打开项目目录，请检查路径与权限。", 409) from None
        row = dict(id=uid, workspace=workspace, name=name, prefix=prefix,
                   root_path=str(path) if external else None, root_identity=identity,
                   allow_moves=mode is None if allow_moves is None else allow_moves)
        with service.engine.begin() as db:
            db.execute(projects.insert().values(**row))
        service._project_roots = {**service._project_roots, prefix.casefold(): row}
        return _public(row)
