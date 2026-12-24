"""Read-only organization of registered originals. No scan, parser, index or model."""
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .file_lifecycle import _path_info, file_identity, path_key
from .models import SourceFile
from .note_files import _DEVICE_NAMES
from .note_models import Note
from .notes import managed_note_inventory
from .organization_operations import TARGET_FOLDERS, category_identity, check_move, valid_category
from .project_paths import source_parts
from .service import INTERNAL_PARTS, check_unlinked_path


class Rule(BaseModel):
    """Backend-owned declarations. A file in the library is never a rule."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    version: int = Field(default=1, ge=1, strict=True)
    name_prefix: str = Field(min_length=1, max_length=80)
    destination: str
    extensions: tuple[Literal[".md", ".pdf"], ...] = (".md", ".pdf")

    def matches(self, name):
        prefix = self.name_prefix.casefold()
        if not name.casefold().startswith(prefix) or Path(name).suffix.lower() not in self.extensions:
            return False
        # "Paper 3" and "Lecture02" are labels; "Paperwork" and "Lecturer" are not.
        following = name[len(prefix):len(prefix) + 1]
        return not (prefix.isascii() and prefix.isalpha() and following.isascii() and following.isalpha())


DEFAULT_RULES = (
    Rule(id="course", name_prefix="课程-", destination="sources/courses"),
    Rule(id="slides", name_prefix="课件-", destination="sources/courses"),
    Rule(id="lecture", name_prefix="Lecture", destination="sources/courses"),
    Rule(id="paper", name_prefix="论文-", destination="sources/papers"),
    Rule(id="paper-en", name_prefix="Paper", destination="sources/papers"),
    Rule(id="book", name_prefix="书籍-", destination="sources/books"),
    Rule(id="book-en", name_prefix="Book", destination="sources/books"),
    Rule(id="project", name_prefix="项目-", destination="sources/projects"),
    Rule(id="project-en", name_prefix="Project", destination="sources/projects"),
)


class OrganizationSkill(BaseModel):
    """One trusted declaration outside the source tree. No executable hooks."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: int = Field(ge=1, strict=True)
    rules: tuple[Rule, ...] = Field(max_length=64)
    classification_goal: str = Field(default="", max_length=512)


def _read_skill(service):
    relative = Path("skills/organization.json")
    path = service.data_root / relative
    try:
        check_unlinked_path(service.data_root, relative)
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not path.is_file() or info.st_nlink != 1 or info.st_size > 65536:
            raise ValueError
        with path.open("rb") as stream:
            body = stream.read(65537)
        if len(body) > 65536:
            raise ValueError
        return OrganizationSkill.model_validate_json(body)
    except (KnowledgeError, OSError, ValueError):
        raise KnowledgeError("ORGANIZATION_RULE_INVALID", "请核对受信目录下的 skills/organization.json。", 422) from None


def organization_policy(service, rules=None):
    if rules is None:
        rules = getattr(service, "organization_rules", None)
    skill = _read_skill(service) if rules is None else None
    if rules is None:
        rules = skill.rules if skill else DEFAULT_RULES
    try:
        result = tuple(sorted((Rule.model_validate(r) for r in rules), key=lambda r: r.id))
        if len({r.id for r in result}) != len(result) or any(
            r.destination not in TARGET_FOLDERS or not r.name_prefix.strip() for r in result
        ):
            raise ValueError
    except (TypeError, ValueError):
        raise KnowledgeError("ORGANIZATION_RULE_INVALID", "整理规则无效，请核对规则编号和允许目录。", 422) from None
    return result, skill, _digest(result, skill)


def _digest(rules, skill=None):
    data = [r.model_dump() for r in rules]
    if skill:
        data = dict(version=skill.version, classification_goal=skill.classification_goal, rules=data)
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def current_rule_digest(service):
    return organization_policy(service)[2]


def require_organizer(actor):
    if not actor.is_owner or any(scope is not None for scope in (
        actor.fixed_retrieval, actor.selected_retrieval, actor.folder_retrieval,
    )):
        raise KnowledgeError("OWNER_REQUIRED", "仅本人可整理原件。", 403)


def _allowed(path):
    parts = path.split("/")
    return (parts[0].casefold() in {"00_inbox", "sources"}
            and all(name and name.casefold() not in INTERNAL_PARTS | {"notes"}
                    and not name.endswith((".", " ")) and name.split(".", 1)[0].rstrip(" ").casefold() not in _DEVICE_NAMES
                    and not any(ord(c) < 32 or ord(c) == 127 or c in '<>:"|?*' for c in name) for name in parts))


def _prefix(service, prefix):
    if not isinstance(prefix, str):
        raise KnowledgeError("ORGANIZATION_SCOPE", "请选择收件箱或资料目录。", 422)
    prefix = prefix.replace("\\", "/").removesuffix("/")
    if not _allowed(prefix):
        raise KnowledgeError("ORGANIZATION_SCOPE", "请限定在收件箱或资料目录内。", 422)
    root, local = source_parts(service, prefix)
    try:
        check_unlinked_path(root, local)
        folder = (root / local).resolve()
        if not folder.is_relative_to(root) or folder.is_relative_to(service.data_root):
            raise OSError
        if folder.exists() and not folder.is_dir():
            raise OSError
    except (RuntimeError, OSError, KnowledgeError):
        raise KnowledgeError("ORGANIZATION_PATH_UNSAFE", "请选择库内的普通目录。", 422) from None
    return prefix


def _candidates(service, actor, prefix, file_ids):
    selected = None if file_ids is None else set(file_ids)
    if selected is not None and not selected:
        raise KnowledgeError("ORGANIZATION_SCOPE", "请选择至少一份原件。", 422)
    entries = {}
    offset = 0
    while True:
        page = service.list_files(actor=actor, prefix=prefix, limit=50, offset=offset)
        for row in page:
            if (selected is None or row["file_id"] in selected) and _allowed(row["relative_path"]):
                entries[row["file_id"]] = row
        offset += len(page)
        if len(page) < 50:
            break
    if selected is not None and entries.keys() != selected:
        raise KnowledgeError("ORGANIZATION_SCOPE", "所选原件不在本次目录中，请刷新后再试。", 422)
    return sorted(entries.values(), key=lambda row: path_key(row["relative_path"]))


def _decision(item, status, code, reason, target=None):
    return {**item, "status": status, "code": code, "reason": reason, "to_path": target}


def check_destination(service, item, folder, *, suggested=False, dynamic=False, create_folder=False, filename=None):
    """Only a manual assignment can explicitly request a different basename."""
    source = item["from_path"]
    item = {k: v for k, v in item.items() if k not in {"create_folder", "target_identity"}}
    if not (valid_category(folder) if dynamic else folder in TARGET_FOLDERS):
        return _decision(item, "keep", "invalid_target", "目标不在允许目录中。")
    if filename is not None and filename != Path(source).name:
        item["requested_name"] = filename
    target = folder + "/" + (filename or Path(source).name)
    if path_key(source) == path_key(target):
        return _decision(item, "keep", "already_placed", "已在目标目录。")
    try:
        if dynamic:
            item["target_identity"] = category_identity(service, folder, create_folder=create_folder)
            item["create_folder"] = create_folder
        identity = check_move(service, item["file_id"], item["revision_id"], source, target, basic=True,
                              create_folder=create_folder, target_identity=item.get("target_identity"),
                              requested_name=item.get("requested_name"))
        if identity != item["fs_identity"]:
            return _decision(item, "keep", "source_changed", "原件身份已变化，请重新同步。")
    except KnowledgeError as error:
        if error.code == "ORGANIZATION_TARGET_EXISTS":
            return _decision(item, "conflict", "target_exists", "目标已占用，不覆盖或改名。", target)
        return _decision(item, "keep", error.code, error.message)
    if suggested:
        return _decision(item, "suggested", "model_suggestion", "根据固定版本内容建议，需本人采纳。", target)
    return _decision(item, "ready", "matched", item["reason"], target)


def _classify(service, item, rules, managed, project_prefix=None):
    path = item["from_path"]
    name = Path(path).name
    if not item["revision_id"] or not item["fs_identity"] or item["observation_error"]:
        return _decision(item, "keep", "unverified", "无法核实原件，请重新同步。")
    try:
        info = _path_info(service, path)
    except OSError:
        info = None
    if not info or file_identity(info) != item["fs_identity"]:
        return _decision(item, "keep", "source_changed", "原件不可读、存在链接或身份已变化。")
    if path_key(path) in managed[0] or item["fs_identity"] in managed[1]:
        return _decision(item, "keep", "managed_note", "受管笔记不参与整理。")
    if name.casefold() == "skill.md":
        return _decision(item, "keep", "not_rule", "资料中的 SKILL.md 不作为整理规则。")
    if rules is None:
        return _decision(item, "clarify", "pending_classification", "尚未完成内容判断，原件保留在原处。")
    matches = [rule for rule in rules if rule.matches(name)]
    if not matches:
        if not item["view_id"]:
            return _decision(item, "clarify", "not_prepared", "文件名未命中规则，尚无可用视图，请先准备资料。")
        return _decision(item, "clarify", "no_rule", "文件名未命中规则，请指定归属。")
    if len({r.destination for r in matches}) > 1:
        return _decision(item, "clarify", "rule_conflict", "命中多条规则且目标不同，请指定归属。")
    rule = matches[0]
    folder = rule.destination
    if project_prefix:
        folder = project_prefix + "/" + folder.split("/")[-1]
    return check_destination(service, {**item, "rule_id": rule.id,
                             "reason": f"文件名匹配“{rule.name_prefix}”前缀，保留原名和权限。"}, folder,
                             dynamic=bool(project_prefix), create_folder=bool(project_prefix))


def _snapshot(service, rows):
    with Session(service.engine) as session:
        ids = [r["file_id"] for r in rows]
        counts = dict(session.execute(select(Note.source_file_id, func.count()).where(
            Note.source_file_id.in_(ids)).group_by(Note.source_file_id)).all())
        current = {f.file_id: f for f in session.scalars(select(SourceFile).where(
            SourceFile.file_id.in_(ids), SourceFile.withdrawn_at.is_(None)))}
        result = []
        for row in rows:
            file = current.get(row["file_id"])
            if (not file or file.observed_revision_id != row["observed_revision_id"]
                    or file.relative_path != row["relative_path"]):
                raise KnowledgeError("ORGANIZATION_SOURCE_CHANGED", "目录已变化，请重新预览。", 409)
            view_id = None
            if file.observed_revision_id and not file.observation_error:
                try:
                    view_id = service._default_parsed_view(session, file.observed_revision_id, file.kind).view_id
                except KnowledgeError as error:
                    if error.code not in {"PDF_NOT_READY", "VIEW_AMBIGUOUS"}:
                        raise
            result.append({
                "file_id": file.file_id, "revision_id": file.observed_revision_id, "view_id": view_id,
                "fs_identity": file.fs_identity, "from_path": file.relative_path,
                "observation_error": file.observation_error, "note_count": counts.get(file.file_id, 0),
                "rule_id": None, "sharing_changed": False,
            })
        return result


def build_plan(service, actor, *, prefix="00_inbox", file_ids=None, rules=None, autonomous=False):
    from .project_scope import project_for_prefix, list_projects, within

    require_organizer(actor)
    prefix = _prefix(service, prefix)
    rules, skill, digest = organization_policy(service, rules)
    metadata = {"rule_digest": digest}
    if skill:
        metadata["skill_version"] = skill.version
    rows = _candidates(service, actor, prefix, file_ids)
    project_prefix = project_for_prefix(service, prefix) if prefix.startswith("sources/") else None
    if project_prefix:
        metadata["project_prefix"] = project_prefix
    elif prefix.casefold().startswith("sources"):
        roots = [p["prefix"] for p in list_projects(service)]
        if any(within(row["relative_path"], root) for row in rows for root in roots):
            raise KnowledgeError("ORGANIZATION_SCOPE", "此目录包含独立项目，请先选择具体项目。", 409)
    snapshot = _snapshot(service, rows)
    managed = managed_note_inventory(service)
    items = [_classify(service, row, None if autonomous else rules, managed, project_prefix) for row in snapshot]
    if autonomous:
        return {"prefix": prefix, **metadata, "items": items, "autonomous": True}
    by_target = {}
    for item in items:
        if item["status"] == "ready":
            by_target.setdefault(item["to_path"].casefold(), []).append(item)
    for group in by_target.values():
        if len(group) > 1:
            for item in group:
                item.update(status="conflict", code="duplicate_target", reason="多份原件目标同名，请先解决冲突。")
    return {"prefix": prefix, **metadata, "items": items}
