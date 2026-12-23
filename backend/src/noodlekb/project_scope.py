"""A logical project owns one nonoverlapping subtree of the bound local library."""
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Column, String, Table, Text, select

from .errors import KnowledgeError
from .models import Base
from .organization_operations import valid_category
from .service import check_unlinked_path


projects = Table("projects", Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("workspace", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("prefix", Text, unique=True, nullable=False),
)


def within(path, prefix):
    return path.casefold().startswith(prefix.casefold() + "/")


def project_path(service, prefix):
    # Reserve the final supported directory level for a project-local category.
    if not valid_category(prefix) or prefix.count("/") > 2:
        raise KnowledgeError("PROJECT_SCOPE", "请选择 sources 下的一层或两层普通项目目录。", 422)
    check_unlinked_path(service.knowledge_root, Path(prefix))
    path = service.knowledge_root / prefix
    if path.is_relative_to(service.data_root) or service.data_root.is_relative_to(path):
        raise KnowledgeError("PROJECT_SCOPE", "项目不能包含或使用内部快照目录。", 422)
    return path


def list_projects(service):
    with service.engine.connect() as db:
        return [dict(row) for row in db.execute(
            select(projects).order_by(projects.c.workspace, projects.c.name)).mappings()]


def project_for_prefix(service, path):
    for project in list_projects(service):
        prefix = project["prefix"]
        if prefix.casefold() == path.casefold() or within(path, prefix):
            return prefix
    return None


def get_project(service, project_id):
    with service.engine.connect() as db:
        row = db.execute(select(projects).where(projects.c.id == str(project_id))).mappings().first()
    if not row:
        raise KnowledgeError("PROJECT_NOT_FOUND", "未找到此项目。", 404)
    project_path(service, row["prefix"])
    return dict(row)


def create_project(service, workspace, name, prefix=None):
    workspace, name = workspace.strip(), name.strip()
    if not all(v and "/" not in v and valid_category("sources/" + v) for v in (workspace, name)):
        raise KnowledgeError("PROJECT_INVALID", "请填写有效的工作区和项目名称。", 422)
    prefix = prefix if prefix is not None else f"sources/{workspace}/{name}"
    project = dict(id=str(uuid4()), workspace=workspace, name=name, prefix=prefix)
    service._require_running()
    # One FileService owns the library guard. Serialize registry changes with scans and moves.
    with service._inventory_lock, service.engine.begin() as db:
        path = project_path(service, prefix)
        for existing in db.execute(select(projects)):
            same_name = (existing.workspace.casefold(), existing.name.casefold()) == (workspace.casefold(), name.casefold())
            if (same_name or existing.prefix.casefold() == prefix.casefold()
                    or within(prefix, existing.prefix) or within(existing.prefix, prefix)):
                raise KnowledgeError("PROJECT_OVERLAP", "项目名称重复或目录与已有项目重叠。", 409)
        try:
            path.mkdir(exist_ok=True, parents=True)
            project_path(service, prefix)
        except OSError as exc:
            raise KnowledgeError("PROJECT_DIRECTORY", "无法创建或打开项目目录。", 409) from exc
        db.execute(projects.insert().values(**project))
    return project
