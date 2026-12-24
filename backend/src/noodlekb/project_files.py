"""Owner file intake and reversible project withdrawal. No arbitrary disk paths."""
import base64
import binascii
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Column, String, Table, Text, select
from sqlalchemy.dialects.postgresql import JSONB

from .errors import KnowledgeError
from .file_lifecycle import pending_move_paths, path_key
from .generation_contracts import canonical_hash
from .models import Base, ClientGrant, FileRevision, SourceFile
from .note_models import Note
from .organization_operations import _assert_file, _rename, _safe_part
from .parsing.pdf import inspect_pdf
from .project_paths import source_parts
from .project_scope import get_project, within
from .projects import start_run
from .service import check_unlinked_path, MAX_MARKDOWN_BYTES
from .workbench_session import require_model_permission

ops = Table("project_file_operations", Base.metadata,
    Column("request_id", String(128), primary_key=True),
    Column("project_id", String(36), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("state", Text, nullable=False),
    Column("data", JSONB, nullable=False))


class Change(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    request_id: str = Field(min_length=1, max_length=100)
    action: Literal["import", "remove", "restore"]
    filename: str | None = Field(None, max_length=200)
    content_base64: str | None = Field(None, max_length=44_739_244)
    file_id: str | None = Field(None, max_length=36)
    revision_id: str | None = Field(None, max_length=36)
    confirm: bool = False
    preview_digest: str | None = Field(None, max_length=64)
    allow_cloud: bool = False


def _fail(message, code="PROJECT_FILE_CONFLICT"):
    raise KnowledgeError(code, message, 409)


def _decode(body):
    name = body.filename or ""
    if (not _safe_part(name) or "/" in name or name.startswith(".") or name.strip() != name
            or Path(name).suffix.lower() not in (".md", ".pdf") or name.casefold() == "skill.md"):
        _fail("请选择名称合法的 Markdown 或 PDF 文件。")
    try:
        data = base64.b64decode(body.content_base64 or "", validate=True)
    except (ValueError, binascii.Error):
        _fail("文件编码无效。")
    if not 0 < len(data) <= 32 * 1024 * 1024:
        _fail("只接受非空文件，单份不超过 32 MiB。")
    if name.lower().endswith(".pdf"):
        inspect_pdf(data)
    elif len(data) > MAX_MARKDOWN_BYTES or b"\0" in data:
        _fail("Markdown 须为不超过 10 MiB 的 UTF-8 文本。")
    else:
        try:
            data.decode("utf-8-sig")
        except UnicodeError:
            _fail("Markdown 须为 UTF-8 文本。")
    return data


def _removed(pid):
    return select(ops).where(ops.c.project_id == pid, ops.c.state == "removed")


def _ledger(session, body, project, digest):
    prior = session.execute(select(ops).where(ops.c.request_id == body.request_id)).first()
    if prior and (prior.digest != digest or prior.project_id != project["id"]):
        _fail("该提交编号已用于其他输入。", "IDEMPOTENCY_CONFLICT")
    return prior


def _intake(service, project, body, digest):
    data = _decode(body)
    path = project["prefix"] + "/待整理/" + body.filename
    root, local = source_parts(service, path)
    target = root / local
    check_unlinked_path(root, local)
    with service.job_transaction() as db:
        prior = _ledger(db, body, project, digest)
        if prior and prior.state == "imported":
            return prior.data
        if not prior:
            if (target.exists() or path_key(path) in pending_move_paths(db)
                    or service._active_file(db, path_key(path))):
                _fail("资料目标已被占用，请先重命名。")
            db.execute(ops.insert().values(request_id=body.request_id, project_id=project["id"],
                digest=digest, state="importing", data={"path": path}))
    target.parent.mkdir(exist_ok=True)
    check_unlinked_path(root, local)
    if prior and target.exists():
        if target.stat().st_size != len(data) or target.read_bytes() != data:
            _fail("上次投递内容已变化，请核对磁盘文件。")
    else:
        with target.open("xb") as f:
            f.write(data)
    if path.lower().endswith(".pdf"):
        info = service.sync_pdf(path, allow_cloud=False, folder_scan=True)
    else:
        info = service.sync_markdown(path, folder_scan=True)
    result = dict(state="completed", path=path, file_id=info["file_id"], revision_id=info["revision_id"])
    with service.job_transaction() as db:
        db.execute(ops.update().where(ops.c.request_id == body.request_id).values(state="imported", data=result))
    return result


def _move(service, project, body, digest):
    pid = project["id"]
    restoring = body.action == "restore"
    with service.job_transaction() as db:
        prior = _ledger(db, body, project, digest)
        if prior and prior.state != "moving":
            return prior.data
        if not restoring and not project["allow_moves"]:
            _fail("该项目未允许移动原件，请先在项目中开启。", "PROJECT_MOVES_DISABLED")
        file = db.get(SourceFile, body.file_id) if body.file_id else None
        if (not file or not within(file.relative_path, project["prefix"])
                or file.observed_revision_id != body.revision_id or file.observation_error
                or file.path_key in pending_move_paths(db)):
            _fail("文件、版本或位置已变化，请刷新。")
        if not prior and bool(file.withdrawn_at) != restoring:
            _fail("原件状态已变化，请重新检查。")
        path = file.relative_path
        previous = db.execute(_removed(pid).where(ops.c.data["file_id"].astext == file.file_id)).first()
        if restoring and (not previous or previous.data["revision_id"] != body.revision_id):
            _fail("没有可恢复的原件。")
        notes = sorted(db.execute(select(Note.note_id, Note.current_revision_id)
                                  .where(Note.source_file_id == file.file_id)).tuples().all())
        grants = db.scalar(select(ClientGrant.client_id).where(ClientGrant.file_id == file.file_id).limit(1))
        if grants or file.visibility != "PRIVATE":
            _fail("该原件仍有关联授权或已加入共享导航，请先核对并解除共享。")
        impact = canonical_hash(dict(project=pid, file_id=file.file_id, revision_id=body.revision_id,
                                     path=path, notes=[list(row) for row in notes]))
        if not restoring:
            if not body.confirm:
                return dict(state="preview", path=path, notes=len(notes), digest=impact)
            if body.preview_digest != impact:
                _fail("移出影响已变化，请重新预览。")
        if not prior:
            db.execute(ops.insert().values(request_id=body.request_id, project_id=pid, digest=digest,
                state="moving", data=dict(path=path, identity=file.fs_identity)))
        elif prior.data["path"] != path or prior.data["identity"] != file.fs_identity:
            _fail("原件已更换，不能沿用上次的操作。")
    with service.job_transaction() as db:
        file = db.get(SourceFile, body.file_id, with_for_update=True)
        if (file.observed_revision_id != body.revision_id or file.relative_path != path
                or file.visibility != "PRIVATE" or db.scalar(select(ClientGrant.client_id)
                    .where(ClientGrant.file_id == file.file_id).limit(1))):
            _fail("原件状态已改变。")
        revision = db.get(FileRevision, body.revision_id)
        # Keep the recovery file on the source volume, outside the scan set.
        root, local = source_parts(service, path)
        trash = Path(".noodle") / "withdrawn" / (str(file.file_id) + ".bin")
        check_unlinked_path(root, trash)
        check_unlinked_path(root, local)
        source, dest = root / local, root / trash
        if restoring:
            source, dest = dest, source
            if service._active_file(db, file.path_key):
                _fail("原位置已有资料，不能覆盖。")
        else:
            for folder in (trash.parent.parent, trash.parent):
                (root / folder).mkdir(exist_ok=True)
                check_unlinked_path(root, folder)
        if prior and dest.exists() and not source.exists():
            _assert_file(dest, file.fs_identity, revision)
        else:
            if dest.exists():
                _fail("目的地已有资料，不能覆盖。")
            _assert_file(source, file.fs_identity, revision)
            _rename(source, dest, file.fs_identity, revision)
        file.withdrawn_at = None if restoring else datetime.now(timezone.utc)
        if restoring:
            db.execute(ops.update().where(ops.c.request_id == previous.request_id).values(state="restored"))
        result = dict(state="completed", path=path, file_id=file.file_id, revision_id=body.revision_id)
        db.execute(ops.update().where(ops.c.request_id == body.request_id).values(
            state="completed" if restoring else "removed", data=result))
    return result


def install_project_files(app, require_owner):
    router = APIRouter(prefix="/v1/workbench/projects/{project_id}/files", dependencies=[Depends(require_owner)])

    @router.get("")
    def list_removed(project_id: str):
        service = app.state.service
        get_project(service, project_id)
        with service.engine.connect() as db:
            return {"removed": [row.data for row in db.execute(_removed(project_id))]}

    @router.post("")
    def change(request: Request, project_id: str, body: Change):
        if body.allow_cloud and body.action == "import":
            require_model_permission(request)
        service = app.state.service
        digest = canonical_hash(body.model_dump() | {"project": project_id})
        try:
            with service._inventory_lock:
                project = get_project(service, project_id)
                if body.action != "import":
                    return _move(service, project, body, digest)
                result = _intake(service, project, body, digest)
        except OSError:
            _fail("文件被占用或目录不可访问。请核对原件位置，保留本次请求编号重试。")
        run = start_run(app, project_id, request_id="intake-" + body.request_id,
                        allow_cloud=body.allow_cloud, organize=False, only_file_id=result["file_id"],
                        only_revision_id=result["revision_id"])
        return result | {"run": run}
    app.include_router(router)
