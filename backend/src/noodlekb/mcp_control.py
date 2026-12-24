"""Owner-managed MCP delegations. Reuse the same document grants and write services."""
from hashlib import sha256
from pathlib import PurePosixPath
import secrets
from threading import RLock
from uuid import uuid4

from fastapi import APIRouter, Depends, Response
from mcp.server.fastmcp import Context
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import (BigInteger, Column, DateTime, Integer, String, Table, Text,
                        delete, func, select, update)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from .access import Actor
from .errors import KnowledgeError
from .models import Base, ClientGrant, ParsedView, ReadClient, SourceFile
from .project_scope import list_projects

approvals = Table("mcp_approvals", Base.metadata,
    Column("id", String(36), primary_key=True), Column("client_id", String(64)),
    Column("version", Integer), Column("kind", String(16)), Column("request_key", String(128)),
    Column("summary", Text), Column("details", Text), Column("payload", JSONB),
    Column("state", String(16)), Column("result", JSONB), Column("created_at", DateTime(timezone=True)))
events = Table("mcp_events", Base.metadata,
    Column("id", BigInteger, primary_key=True), Column("at", DateTime(timezone=True)),
    Column("client_id", String(64)), Column("tool", String(64)), Column("action", String(32)),
    Column("result", String(64)), Column("duration_ms", Integer))

CAPS = {"sources": "搜索原文", "notes": "搜索来源笔记", "enhanced": "增强检索（正文外发）",
        "files": "管理项目文件", "files_auto": "自动执行文件操作", "generate": "看图与写作",
        "publish": "发布新笔记", "edit": "提交改稿"}
REQUIRES = {"enhanced": "sources", "files_auto": "files", "generate": "sources",
            "publish": "generate", "edit": "notes"}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ref(StrictModel):
    file_id: str = Field(min_length=1, max_length=36)
    revision_id: str = Field(min_length=1, max_length=36)
    view_id: str = Field(min_length=1, max_length=36)


class Policy(StrictModel):
    capabilities: list[str]
    project_ids: list[str]
    grants: list[Ref]
    allow_folders: list[str] = Field(default_factory=list, max_length=128)
    deny_folders: list[str] = Field(default_factory=list, max_length=128)


class Create(Policy):
    client_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class Version(StrictModel):
    version: StrictInt


class Change(Policy, Version):
    pass


class Decision(StrictModel):
    approved: StrictBool


def _check(caps, projects):
    if (not caps or not caps <= CAPS.keys() or any(c in caps and parent not in caps for c, parent in REQUIRES.items())
            or ("files" in caps) != bool(projects)):
        raise KnowledgeError("INVALID_MCP_POLICY", "请核对权限依赖及委托项目。", 422)


def load_policies(app, settings):
    # The single library instance owns the write guard. Refresh its existing
    # service allow-lists on startup and after each owner decision.
    app.state.mcp_control_lock = RLock()
    app.state.mcp_defaults = settings
    _refresh(app)


def _refresh(app):
    s = app.state
    cfg = s.mcp_defaults
    projects = dict(cfg.mcp_file_projects)
    vision, candidate, publish = map(set, (cfg.mcp_host_vision_clients,
                                            cfg.mcp_host_candidate_clients, cfg.mcp_host_publish_clients))
    with Session(s.service.engine) as db:
        for client in db.scalars(select(ReadClient).where(ReadClient.mcp_policy.is_not(None))):
            policy = client.mcp_policy
            if policy.get("static"):
                continue
            cid = client.client_id
            caps = set(policy["capabilities"]) if client.enabled else set()
            for group, cap in ((vision, "generate"), (candidate, "generate"), (publish, "publish")):
                (group.add if cap in caps else group.discard)(cid)
            projects[cid] = frozenset(policy["project_ids"]) if "files" in caps else frozenset()
    s.mcp_file_projects = projects
    s.mcp_host_vision_clients, s.mcp_host_candidate_clients, s.mcp_host_publish_clients = vision, candidate, publish


def capabilities(app, actor, policy):
    if not policy.get("static"):
        return frozenset(policy["capabilities"]) | {"request"}
    s, cid = app.state, actor.client_id
    caps = {"sources"}
    if policy.get("notes"):
        caps.add("notes")
    if cid in s.mcp_host_vision_clients:
        caps.add("vision")
    if cid in s.mcp_host_candidate_clients:
        caps.add("generate")
    if cid in s.mcp_host_publish_clients:
        caps.add("publish")
    if s.mcp_file_projects.get(cid):
        caps.update({"files", "files_auto"})
    return caps


def _event(db, client_id, tool, action, result, duration_ms=0):
    db.execute(events.insert().values(client_id=client_id, tool=tool, action=action,
                                       result=result, duration_ms=duration_ms))


def verify_version(app, actor, version):
    with Session(app.state.service.engine) as db:
        row = db.get(ReadClient, actor.client_id)
        if not row or not row.enabled or row.revocation_version != version:
            raise KnowledgeError("MCP_GRANT_CHANGED", "授权已发生变化，请重新请求。", 403)


def record_call(app, client_id, tool, action, result, duration_ms):
    # Only known identifiers/statuses are passed here. Never store arguments or responses.
    with app.state.service.engine.begin() as db:
        _event(db, client_id, tool, action, result, duration_ms)


def _client(db, cid, version=None):
    row = db.get(ReadClient, cid)
    if not row or not row.mcp_policy or row.mcp_policy.get("static"):
        raise KnowledgeError("CLIENT_NOT_FOUND", "找不到此工作台客户端。", 404)
    if version is not None and version != row.revocation_version:
        raise KnowledgeError("MCP_GRANT_CHANGED", "授权已发生变化，请刷新后重新操作。", 409)
    return row


def _advance(db, row):
    row.revocation_version += 1
    db.execute(update(approvals).where(approvals.c.client_id == row.client_id,
        approvals.c.state == "pending").values(state="expired"))


def _folders(values):
    from .file_lifecycle import path_key
    out = set()
    for path in values:
        if (not path or len(path) > 1024 or any(ord(ch) < 32 or ch in '\\:*?<>"|' for ch in path)
                or any(not p or p in {".", ".."} or p.strip() != p or p.endswith(".") for p in path.split("/"))):
            raise KnowledgeError("MCP_FOLDER_INVALID", "请使用资料库相对目录，不能包含通配符或上级路径。", 422)
        out.add(path_key(path))
    return sorted(out)


def _scope(app, db, row, body):
    pids, caps = set(body.project_ids), set(body.capabilities)
    _check(caps, pids)
    if not pids <= {p["id"] for p in list_projects(app.state.service)}:
        raise KnowledgeError("PROJECT_NOT_FOUND", "委托项目不存在。", 404)
    grants = {}
    for ref in body.grants:
        file = db.get(SourceFile, ref.file_id)
        view = db.get(ParsedView, ref.view_id)
        if (not file or file.withdrawn_at or file.observation_error or file.observed_revision_id != ref.revision_id
                or not view or view.revision_id != ref.revision_id or view.status != "PARSED"):
            raise KnowledgeError("GRANT_INPUT_CHANGED", "资料或版本已变化，请刷新后重新选择。", 409)
        app.state.access._confirm_source(db, file)
        grants[(ref.file_id, ref.revision_id, ref.view_id)] = ref
    row.mcp_policy = {"capabilities": sorted(caps), "project_ids": sorted(pids),
                      "allow_folders": _folders(body.allow_folders), "deny_folders": _folders(body.deny_folders)}
    db.flush()
    db.execute(delete(ClientGrant).where(ClientGrant.client_id == row.client_id))
    db.add_all([ClientGrant(client_id=row.client_id, **ref.model_dump()) for ref in grants.values()])


def _secret(row):
    token = secrets.token_urlsafe(32)
    row.mcp_token_sha256 = sha256(token.encode()).hexdigest()
    row.enabled = True
    return {"client_id": row.client_id, "token": token}


def _manage(app, cid, action, body):
    with app.state.mcp_control_lock:
        with app.state.service.job_transaction() as db:
            result = {"client_id": cid}
            if action == "create":
                if db.scalar(select(ReadClient.client_id).where(func.lower(ReadClient.client_id) == cid.lower())):
                    raise KnowledgeError("CLIENT_EXISTS", "客户端编号已被使用。", 409)
                # No HTTP secret is ever issued for a workbench MCP client.
                row = ReadClient(client_id=cid, token_sha256=secrets.token_hex(32), revocation_version=0)
                db.add(row)
                result = _secret(row)
                _scope(app, db, row, body)
            else:
                row = _client(db, cid, body.version)
                _advance(db, row)
                if action == "change":
                    _scope(app, db, row, body)
                elif action == "rotate":
                    result = _secret(row)
                elif action == "revoke":
                    row.enabled, row.mcp_token_sha256 = False, None
            _event(db, cid, "owner", action, "ok")
        _refresh(app)
        return result


def _overview(app):
    service = app.state.service
    with app.state.mcp_control_lock, Session(service.engine) as db:
        clients, sources = [], []
        for row in db.scalars(select(ReadClient).where(ReadClient.mcp_policy.is_not(None))
                              .order_by(ReadClient.client_id)):
            if row.mcp_policy.get("static"):
                continue
            grants = db.execute(select(ClientGrant.file_id, ClientGrant.revision_id, ClientGrant.view_id)
                                .where(ClientGrant.client_id == row.client_id)).mappings()
            clients.append(dict(client_id=row.client_id, enabled=row.enabled, version=row.revocation_version,
                                grants=list(map(dict, grants)), **row.mcp_policy))
        for file, view in db.execute(select(SourceFile, ParsedView).join(ParsedView,
                ParsedView.revision_id == SourceFile.observed_revision_id).where(SourceFile.withdrawn_at.is_(None),
                SourceFile.observation_error.is_(None), ParsedView.status == "PARSED").order_by(SourceFile.path_key)):
            sources.append(dict(file_id=file.file_id, revision_id=view.revision_id,
                                view_id=view.view_id, path=file.relative_path))
        a = approvals.c
        pending = db.execute(select(a.id, a.client_id, a.kind, a.summary, a.details)
                             .where(a.state == "pending").order_by(a.created_at)).mappings()
        history = db.execute(select(events).order_by(events.c.id.desc()).limit(100)).mappings()
        projects = [dict(id=p["id"], title=p["name"], prefix=p["prefix"]) for p in list_projects(service)]
        folders = {str(p) for source in sources for p in PurePosixPath(source["path"]).parents if str(p) != "."}
        folders.update(p["prefix"] for p in projects)
        return dict(clients=clients, sources=sources, projects=projects, folders=sorted(folders), pending=list(map(dict, pending)),
                    events=[dict(r) for r in history])


def _receipt(record):
    return {k: record[k] for k in ("id", "state", "result")}


def request_approval(app, actor, kind, key, summary, details, payload):
    with app.state.service.job_transaction() as db:
        row = _client(db, actor.client_id)
        if not row.enabled or not key.strip() or len(key) > 128 or "\0" in key:
            raise KnowledgeError("INVALID_APPROVAL", "请求无效或已撤权。", 403)
        identity = dict(client_id=row.client_id, version=row.revocation_version, kind=kind, request_key=key)
        prev = db.execute(select(approvals).filter_by(**identity)).mappings().first()
        if prev:
            if prev["payload"] != payload:
                raise KnowledgeError("IDEMPOTENCY_CONFLICT", "此请求键已用于另一份申请。", 409)
            return _receipt(prev)
        record = dict(**identity, id=str(uuid4()), summary=summary, details=details,
                      payload=payload, state="pending", result=None)
        db.execute(approvals.insert().values(**record))
        return _receipt(record)


def approval_status(app, actor, kind, approval_id):
    with Session(app.state.service.engine) as db:
        row = _client(db, actor.client_id)
        record = db.execute(select(approvals).filter_by(id=approval_id, kind=kind, client_id=row.client_id,
                                                        version=row.revocation_version)).mappings().first()
        if not record or not row.enabled:
            raise KnowledgeError("APPROVAL_NOT_FOUND", "找不到该申请。", 404)
        return _receipt(record)


def access_tool(app, call_service):
    async def request(ctx: Context, capability: str, reason: str, request_key: str) -> dict:
        """Request one capability from the owner only when instructed. Does not grant access.
        Options: sources, notes, enhanced, generate, publish, edit. No new files or projects.
        The owner reviews this in the workbench. Stop at pending; refresh tools after approval.
        """
        def submit(*, actor):
            with Session(app.state.service.engine) as db:
                policy = _client(db, actor.client_id).mcp_policy
            caps = set(policy["capabilities"])
            if (capability not in CAPS or capability in caps or capability.startswith("files")
                    or not reason.strip() or len(reason) > 400 or "\0" in reason):
                raise KnowledgeError("INVALID_ACCESS_REQUEST", "请申请一个尚未拥有的可选权限并说明用途。", 422)
            _check(caps | {capability}, policy["project_ids"])
            return request_approval(app, actor, "access", request_key, "申请权限 · " + CAPS[capability],
                "仅适用于已授权材料。以下为客户端自述：\n" + reason, {"capability": capability, "reason": reason})
        return await call_service(ctx, submit)
    return request


def _check_rejection(app, actor, item):
    """A lost approval receipt must not turn a committed write into a rejection."""
    if item["kind"] == "edit":
        try:
            receipt = app.state.notes.find_operation("mcp-edit:" + item["id"])
        except KnowledgeError as exc:
            if exc.code == "NOTE_OPERATION_NOT_FOUND":
                return
            raise
        started = receipt["state"] not in ("CANCELLED", "CONFLICT")
    elif item["kind"] == "files":
        from .mcp_files import manage_files
        args = item["payload"]
        receipt = manage_files(app, actor, "status", project_id=args["project_id"], plan_id=args["plan_id"])
        started = receipt["state"] != "planned"
    else:
        return
    if started:
        raise KnowledgeError("APPROVAL_STARTED", "实际操作已经开始，请核对回执后重试原批准操作。", 409)


def _decide(app, approval_id, approved):
    service = app.state.service
    with app.state.mcp_control_lock:
        with Session(service.engine) as db:
            item = db.execute(select(approvals).filter_by(id=approval_id)).mappings().first()
            if not item:
                raise KnowledgeError("APPROVAL_NOT_FOUND", "找不到申请。", 404)
            cid, kind, payload = item["client_id"], item["kind"], item["payload"]
            row = _client(db, cid, item["version"])
            if not row.enabled or item["state"] != "pending":
                raise KnowledgeError("APPROVAL_CLOSED", "本申请已处理或授权已失效。", 409)
            caps = set(row.mcp_policy["capabilities"])
        actor, result = Actor(cid), None
        if not approved:
            _check_rejection(app, actor, item)
        if approved and kind == "edit" and {"edit", "notes"} <= caps:
            from .mcp_edit import apply_edit
            with service._inventory_lock:
                result = apply_edit(app, actor, payload, approval_id)
        elif approved and kind == "files" and "files" in caps:
            from .mcp_files import manage_files
            result = manage_files(app, actor, "apply", **payload)
        elif approved and kind != "access":
            raise KnowledgeError("MCP_GRANT_CHANGED", "原授权已失效。", 409)
        state = "approved" if approved else "rejected"
        with service.job_transaction() as db:
            row = _client(db, cid, item["version"])
            db.execute(update(approvals).where(approvals.c.id == approval_id).values(state=state, result=result))
            if approved and kind == "access":
                caps.add(payload["capability"])
                _check(caps, row.mcp_policy["project_ids"])
                row.mcp_policy = row.mcp_policy | {"capabilities": sorted(caps)}
                _advance(db, row)
            _event(db, cid, "owner", kind, state)
        if approved and kind == "access":
            _refresh(app)
        return dict(id=approval_id, state=state, result=result)


def install_mcp_control(app, require_owner):
    def no_store(response: Response):
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(prefix="/v1/workbench/mcp", dependencies=[Depends(require_owner), Depends(no_store)])

    @router.get("/clients")
    def overview():
        return _overview(app)

    @router.post("/clients", status_code=201)
    def create(body: Create):
        return _manage(app, body.client_id, "create", body)

    @router.put("/clients/{client_id}")
    def change(client_id: str, body: Change):
        return _manage(app, client_id, "change", body)

    @router.post("/clients/{client_id}/rotate")
    def rotate(client_id: str, body: Version):
        return _manage(app, client_id, "rotate", body)

    @router.post("/clients/{client_id}/revoke")
    def revoke(client_id: str, body: Version):
        return _manage(app, client_id, "revoke", body)

    @router.post("/decisions/{approval_id}")
    def decide(approval_id: str, body: Decision):
        return _decide(app, approval_id, body.approved)

    app.include_router(router)
