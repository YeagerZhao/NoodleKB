"""Owner-only logical projects and durable preparation receipts."""
import logging
from time import monotonic
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Column, DateTime, String, Table, Text, func, select, update
from sqlalchemy.dialects.postgresql import JSONB

from .errors import KnowledgeError
from .models import Base, SourceFile
from .project_scope import create_project, for_workbench, get_project, list_projects, set_moves, within
from .workbench_session import require_model_permission


runs = Table("project_runs", Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("project_id", String(36), nullable=False),
    Column("state", Text, nullable=False),
    Column("report", JSONB, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
requests = Table("project_requests", Base.metadata,
    Column("request_id", String(128), primary_key=True),
    Column("run_id", String(36), nullable=False),
    Column("body", JSONB, nullable=False),
)


class OpenFolder(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    directory: str = Field(min_length=1, max_length=4096)


class NewProject(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    prefix: str | None = Field(default=None, max_length=4096)
    mode: Literal["create", "bind"] | None = None
    directory: str | None = Field(default=None, min_length=1, max_length=4096)
    allow_moves: bool | None = None


class MovePermission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    allow_moves: bool


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=128)
    action: Literal["preview", "prepare", "resume"]
    run_id: str | None = Field(default=None, min_length=1, max_length=36)
    allow_cloud: bool = False
    organize: bool = True


class _Runner:
    """Single API instance per database. Crash recovery is explicit, never automatic cloud replay."""
    def __init__(self):
        self.lock = Lock()
        self.stop = Event()
        self.work = ThreadPoolExecutor(max_workers=1, thread_name_prefix="project")
        self.generation = str(uuid4())


def stop_project_runs(app):
    runner = getattr(app.state, "project_runner", None)
    if runner:
        runner.stop.set()
        runner.work.shutdown(wait=True)


def _public(service, row):
    if row is None:
        raise KnowledgeError("PROJECT_RUN_NOT_FOUND", "没有找到该项目的准备记录。", 404)
    report = row.report.copy()
    generation = report.pop("generation", None)
    state = row.state
    if state == "running" and generation != getattr(service, "_project_generation", None):
        state = "interrupted"
    return dict(id=row.id, project_id=row.project_id, state=state, started_at=row.started_at.isoformat(), **report)


def get_run(service, project_id, run_id):
    with service.engine.connect() as db:
        row = db.execute(select(runs).where(
            runs.c.project_id == str(project_id), runs.c.id == str(run_id))).first()
    return _public(service, row)


def list_runs(service, project_id):
    get_project(service, project_id)
    with service.engine.connect() as db:
        return [_public(service, row) for row in db.execute(select(runs).where(
            runs.c.project_id == str(project_id)).order_by(runs.c.started_at.desc()).limit(12))]


def _summary(report):
    items = report["items"]
    return dict(total=len(items),
                parsed=sum(i["parse"] == "parsed" for i in items),
                indexed=sum(i["indexed"] and i["chunks"] > 0 for i in items),
                ready=sum(i["vectors"] == i["chunks"] > 0 for i in items),
                moved=sum(i["organization"] == "moved" for i in items),
                pending=sum(bool(i.get("code")) or i["organization"] in {"pending", "unresolved"}
                            or not i["vectors"] == i["chunks"] > 0 for i in items))


def _work(app, project, run_id, report):
    service = app.state.service
    stop = app.state.project_runner.stop

    # Monotonic intervals only within a worker lifetime. Do not bill downtime to the stage.
    since, active = monotonic(), "scan"
    seconds = report.setdefault("stage_seconds", {})

    def save(stage, state="running"):
        nonlocal since, active
        now = monotonic()
        seconds[active] = round(seconds.get(active, 0) + now - since, 5)
        since, active = now, stage
        report.update(stage=stage, summary=_summary(report))
        with service.engine.begin() as db:
            db.execute(update(runs).where(runs.c.id == run_id).values(state=state, report=report))

    try:
        from .project_preparation import prepare
        prepare(app, project, report, save, stop)
        partial = report["errors"] or (report["action"] != "preview" and _summary(report)["pending"])
        save("finished", "partial" if partial else "completed")
    except KnowledgeError as error:
        report["errors"].append(dict(code=error.code, message=error.message))
        save(report["stage"], "interrupted")
    except Exception:
        logging.getLogger(__name__).exception("Project preparation interrupted: %s", run_id)
        report["errors"].append(dict(code="PROJECT_INTERRUPTED", message="准备异常中断，请检查回执并继续。"))
        save(report["stage"], "interrupted")


def start_run(app, project_id, *, request_id, action="prepare", run_id=None, allow_cloud=False,
              organize=True, only_file_id=None, only_revision_id=None, plan_id=None):
    """Called only after checking owner and this request's external-service consent."""
    service, runner = app.state.service, app.state.project_runner
    project = get_project(service, project_id)
    project_id = project["id"]
    if (action == "resume") != bool(run_id):
        raise KnowledgeError("PROJECT_RUN_INVALID", "仅继续操作需要指定原任务。", 422)
    if only_file_id is not None:
        if action != "prepare":
            raise KnowledgeError("PROJECT_RUN_INVALID", "单份原件仅支持准备操作。", 422)
        only_file_id = str(only_file_id)
        organize = False
    request_id = str(request_id)
    body = dict(project_id=project_id, action=action, run_id=run_id, allow_cloud=allow_cloud, organize=organize)
    if plan_id is not None:
        if action != "prepare" or not organize or request_id != "chat-" + plan_id:
            raise KnowledgeError("PROJECT_RUN_INVALID", "请从原对话确认项目整理方案。", 409)
        body["plan_id"] = plan_id
    if only_file_id is not None:
        body["only_file_id"] = only_file_id
        if only_revision_id:
            body["only_revision_id"] = only_revision_id
    with runner.lock:
        if runner.stop.is_set():
            raise KnowledgeError("PROJECT_STOPPING", "服务即将关闭，请稍后重试。", 409)
        service._project_generation = runner.generation
        with service.engine.begin() as db:
            receipt = db.execute(select(requests).where(requests.c.request_id == request_id)).first()
            if receipt:
                if receipt.body != body:
                    raise KnowledgeError("IDEMPOTENCY_CONFLICT", "同一请求编号不能变更项目、授权或动作。", 409)
                return _public(service, db.execute(select(runs).where(runs.c.id == receipt.run_id)).one())
            existing = db.execute(select(runs).where(
                runs.c.project_id == project_id, runs.c.state == "running")).all()
            if any(_public(service, row)["state"] == "running" for row in existing):
                raise KnowledgeError("PROJECT_BUSY", "当前项目已有任务，请先查看进度。", 409)
            if action == "prepare" and organize and not project["allow_moves"]:
                raise KnowledgeError("PROJECT_MOVES_DISABLED", "请先在项目中允许整理和移出原件，或取消按内容分类。", 403)
            report = dict(action=action, allow_cloud=allow_cloud, organize=organize, items=[], errors=[],
                          generation=runner.generation, stage="queued")
            if action == "resume":
                previous = db.execute(select(runs).where(
                    runs.c.id == run_id, runs.c.project_id == project_id)).first()
                if _public(service, previous)["state"] not in {"partial", "interrupted"}:
                    raise KnowledgeError("PROJECT_NOT_RESUMABLE", "只可继续未完成的项目准备。", 409)
                if previous.report["action"] == "preview":
                    raise KnowledgeError("PROJECT_NOT_RESUMABLE", "盘点不会写入，请重新盘点或明确发起准备。", 409)
                if previous.report.get("organize") and not project["allow_moves"]:
                    raise KnowledgeError("PROJECT_MOVES_DISABLED", "原任务包含整理，继续前请重新允许移动。", 403)
                report.update(previous.report, generation=runner.generation, errors=[], action="resume",
                              allow_cloud=allow_cloud, stage="queued")
                report["summary"] = _summary(report)
                db.execute(update(runs).where(runs.c.id == run_id).values(state="running", report=report))
            else:
                run_id = str(uuid4())
                if plan_id is not None:
                    from .project_preparation import bind_plan
                    bind_plan(service, project, plan_id, report)
                if only_file_id is not None:
                    from .project_preparation import _item
                    file = db.execute(select(SourceFile.relative_path, SourceFile.observed_revision_id).where(
                        SourceFile.file_id == only_file_id, SourceFile.withdrawn_at.is_(None),
                        SourceFile.observation_error.is_(None))).first()
                    if (not file or not file.observed_revision_id or not within(file.relative_path, project["prefix"])
                            or (only_revision_id and file.observed_revision_id != only_revision_id)):
                        raise KnowledgeError("PROJECT_SCOPE", "无法准备项目外或未登记的资料。", 409)
                    # Freeze before scheduling. A resume must never expand one upload to a scan.
                    report.update(scanned=True, scan_pending=False, only_file_id=only_file_id,
                                  items=[_item(file.relative_path) | {"file_id": only_file_id,
                                           "revision_id": file.observed_revision_id, "organization": "skipped"}])
                report["summary"] = _summary(report)
                db.execute(runs.insert().values(id=run_id, project_id=project_id, state="running", report=report))
            db.execute(requests.insert().values(request_id=request_id, run_id=run_id, body=body))
        runner.work.submit(_work, app, project, run_id, report)
    return get_run(service, project_id, run_id)


def install_projects(app, require_owner):
    router = APIRouter(prefix="/v1/workbench/projects", dependencies=[Depends(require_owner)])
    app.state.project_runner = _Runner()

    @router.get("")
    def listing():
        service = app.state.service
        return {"projects": [for_workbench(service, p) for p in list_projects(service)],
                "library_path": str(service.knowledge_root)}

    @router.post("/pick-folder")
    def choose_folder():
        from .project_picker import pick_folder
        return {"path": pick_folder()}

    @router.put("/{project_id}/permissions")
    def permissions(project_id: str, body: MovePermission):
        service = app.state.service
        return for_workbench(service, set_moves(service, project_id, body.allow_moves))

    @router.post("")
    def create(body: OpenFolder | NewProject):
        service = app.state.service
        return for_workbench(service, create_project(service, **body.model_dump()))

    @router.post("/{project_id}/runs", status_code=202)
    def submit(request: Request, project_id: str, body: RunRequest):
        if body.allow_cloud and body.action != "preview":
            require_model_permission(request)
        return start_run(app, project_id, **body.model_dump())

    @router.get("/{project_id}/runs")
    def history(project_id: str):
        return {"runs": list_runs(app.state.service, project_id)}

    @router.get("/{project_id}/runs/{run_id}")
    def status(project_id: str, run_id: str):
        return get_run(app.state.service, project_id, run_id)

    app.include_router(router)
