"""Authenticated HTTP turn API; SSE replays public stage labels only."""
import asyncio
import json
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, field_validator
from starlette.concurrency import run_in_threadpool

from .access import Actor
from .answers import AnswerError
from .errors import KnowledgeError
from .workbench_agent import MAX_ACTIONS, Runtime
from .workbench_chat_edit import MAX_TOOLS, Target, check_current_source, decide_proposal
from .workbench_chat_followup import bind_edit, edit_request
from .workbench_chat_evidence import MAX_SOURCES, snapshot_scope
from .workbench_discovery import Scope
from .workbench_chat_graph import AnswerClientModel, Contract
from .workbench_organization import get_plan
from .workbench_chat_store import ACTIVE, ChatStore, ExecutionEnded
from .workbench_session import require_model_permission


class Source(Contract):
    file_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")
    revision_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")
    view_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")


class Submit(Contract):
    thread_id: str | None = Field(default=None, min_length=36, max_length=36)
    client_turn_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    text: str = Field(min_length=1, max_length=512)
    selected_sources: list[Source] = Field(max_length=MAX_SOURCES)
    allow_generation_cloud: bool = False
    allow_query_cloud: bool = False
    preset: Literal["fast", "enhanced"] | None = None
    allow_rerank_cloud: bool = False
    browse_scope: Scope | None = None
    edit_target: Target | None = None
    current_folder: str | None = Field(default=None, min_length=1, max_length=4096)
    following_source: bool = False
    expected_plan_id: str | None = Field(default=None, min_length=36, max_length=36)

    @field_validator("thread_id", "expected_plan_id")
    @classmethod
    def thread_uuid(cls, value):
        return str(UUID(value)) if value is not None else None

    @field_validator("text")
    @classmethod
    def question(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("empty question")
        return value


class EditDecision(Contract):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: Literal["confirm", "reject"]


def _usage(value):
    if isinstance(value, dict):
        out = {}
        for key in ("input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens"):
            if type(value.get(key)) is int and value[key] >= 0:
                out[key] = value[key]
        if out:
            return out
    return "unknown"


def execute_turn(store, service, actor, handle, execution_id, question, model, followup, browse_scope=False,
                 notes=None, edit_target=None, authorized_preset=None, *, folder=None, following=False,
                 allow_cloud=False, session_guard=None, expected_plan=None):
    from langsmith import tracing_context

    turn_id = handle["turn_id"]
    start = monotonic()
    stages, calls = [], []
    task = (handle.get("result") or {}).get("task")
    tools = []
    sends = 0
    runtime = None

    def update(stage, **fields):
        if not store.advance(actor, turn_id, execution_id, stage, **fields):
            raise ExecutionEnded

    def guard():
        if session_guard:
            session_guard()
        store.guard(actor, turn_id, execution_id)
        if task and edit_target:
            check_current_source(service, actor, scope)
            if notes.read_note(edit_target.note_id, actor=actor)["revision_id"] != edit_target.revision_id:
                raise KnowledgeError("NOTE_VERSION_CONFLICT", "笔记已更新，请重新打开。", 409)

    def count_send():
        nonlocal sends
        sends += 1

    # The provider adapter calls this once per physical POST, including retries.
    guard.reserve_physical_send = count_send

    def stage(label):
        stages.append((label, monotonic()))
        update(label)

    def observe(task, elapsed, usage):
        calls.append({"task": task, "seconds": round(elapsed, 4), "usage": _usage(usage)})

    try:
        guard()
        scope = store.execution_scope(actor, turn_id)
        if task and not task.get("reason"):
            edit_target = Target(note_id=task["note_id"], revision_id=task["revision_id"])
            guard()
        with tracing_context(enabled=False):
            runtime = Runtime(service, actor, store, handle, execution_id, scope, model, stage, guard, observe,
                              notes=notes, edit_target=edit_target, task=task, tools=tools, followup=followup,
                              browse=browse_scope, preset=authorized_preset, folder=folder,
                              following=following, allow_cloud=allow_cloud, expected_plan=expected_plan)
            outcome = runtime.invoke(question)
        status = outcome["status"]
    except ExecutionEnded:
        return
    except KnowledgeError as error:
        status = "forbidden" if error.status in {401, 403, 404} else "failed"
        outcome = {"status": status, "reason": error.code}
    except AnswerError as error:
        status = "failed"
        category = getattr(error.failure, "category", None)
        reason = {"timeout": "CHAT_MODEL_TIMEOUT", "rate_limited": "CHAT_MODEL_RATE_LIMITED"}.get(category)
        if reason is None and error.code == "answer_timeout":
            reason = "CHAT_MODEL_TIMEOUT"
        outcome = {"status": status, "reason": reason or "CHAT_MODEL_FAILED"}
    except Exception:
        # Never write upstream exception bodies or raw prompt data to turn history.
        status = "failed"
        outcome = {"status": status, "reason": "CHAT_EXECUTION_FAILED"}
    end = monotonic()
    if task:
        outcome["task"] = task
    outcome["trace"] = {"tools": tools, "tool_limit": MAX_TOOLS if task or edit_target else MAX_ACTIONS,
                        "outer_steps": runtime.steps if runtime else 0, "outer_limit": MAX_ACTIONS,
                        "edit_limit": MAX_TOOLS if edit_target else None,
                        "scope": "chat", "model_steps": len(calls), "model_sends": sends,
                        "stop": outcome.get("reason", status)}
    if runtime and runtime.organization and status != "forbidden":
        outcome["organization"] = runtime.organization
        if runtime.org_trace:
            outcome["trace"]["organization"] = runtime.org_trace
    timing = {"total_seconds": round(end - start, 4), "model_calls": calls, "stages": [
        {"stage": label, "seconds": round((stages[i + 1][1] if i + 1 < len(stages) else end) - tick, 4)}
        for i, (label, tick) in enumerate(stages)
    ]}
    try:
        update(status, result={**outcome, "timing": timing}, timing=timing)
    except ExecutionEnded:
        pass
    except KnowledgeError:
        try:
            update("forbidden", result={"status": "forbidden", "reason": "CHAT_SCOPE_REVOKED"})
        except ExecutionEnded:
            pass


def install_workbench_chat(app, require_actor, model):
    router = APIRouter(prefix="/v1/workbench/chat")

    def db():
        return ChatStore(app.state.service.engine)

    def present(actor, turn, cache=None):
        # Resolve a live plan on GET only. Persist a reference, never a stale executable copy.
        info = (turn.get("result") or {}).get("organization")
        if actor.is_owner and info and info.get("plan_id") and turn["status"] != ACTIVE:
            plans = {} if cache is None else cache
            key = info["plan_id"]
            try:
                if key not in plans:
                    plans[key] = get_plan(app.state.service, actor, key)
                info["plan"] = plans[key]
            except KnowledgeError:
                info["message"] = "暂时无法核对该计划，请检查原操作回执。"
        return turn

    @router.post("/turns", status_code=202)
    def submit(request: Request, body: Submit, background: BackgroundTasks, actor: Annotated[Actor, Depends(require_actor)]):
        if body.allow_query_cloud or body.allow_generation_cloud or body.allow_rerank_cloud:
            require_model_permission(request)
        scope = tuple(sorted({(s.file_id, s.revision_id, s.view_id) for s in body.selected_sources}))
        store = db()
        service = app.state.service
        selected_model = model
        if selected_model is None and actor.is_owner and body.allow_generation_cloud:
            if service.allow_generation_cloud and service.answer_client is not None:
                selected_model = AnswerClientModel(service.answer_client)
        if body.edit_target is not None:
            if not actor.is_owner:
                raise KnowledgeError("OWNER_REQUIRED", "只有本人可提议编辑笔记。", 403)
            if body.browse_scope is not None or len(scope) != 1:
                raise KnowledgeError("CHAT_EDIT_SOURCE", "编辑时请选择该笔记的同版原文。", 422)
        allow_query_cloud = actor.is_owner and body.allow_query_cloud and body.edit_target is None
        if body.preset == "enhanced" and not (
            allow_query_cloud and body.allow_rerank_cloud and body.allow_generation_cloud
        ):
            raise KnowledgeError("ENHANCED_NOT_AUTHORIZED", "增强检索需要本人授权问题规划、向量、正文重排和证据判断。", 403)
        if body.preset == "fast" and not allow_query_cloud:
            raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "快速检索需要本人授权本次查询向量外发。", 403)
        authorized_preset = (body.preset or "fast") if allow_query_cloud else None
        selector = None
        if body.browse_scope is not None:
            if scope or body.browse_scope.kind == "source" or (
                actor.fixed_retrieval is not None or actor.folder_retrieval is not None
                or actor.selected_retrieval is not None
            ):
                raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "请选择固定资料或目录范围，不要混选。", 422)
            selector = body.browse_scope.checked_actor(actor)
        browse_key = None if selector is None else {"browse": body.browse_scope.kind,
                                                    "folder": selector.folder_retrieval}
        number = edit_request(body.text) if body.edit_target is None and body.thread_id else None

        def followup(session, thread_id, selected):
            return bind_edit(session, actor, thread_id, selected, number, browse=selector is not None,
                             permitted=body.allow_generation_cloud)

        context_key = {}
        if "expected_plan_id" in body.model_fields_set:
            context_key["expected_plan"] = str(body.expected_plan_id) if body.expected_plan_id else ""
        if body.current_folder:
            context_key["folder"] = body.current_folder
        if body.following_source:
            if len(scope) != 1:
                raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "跟随阅读只接受一份已打开的原件。", 422)
            context_key["following"] = True
        handle, execution_id = store.submit(actor, body.thread_id, body.client_turn_id, body.text, scope,
            body.allow_generation_cloud, browse_scope=browse_key, authorized_preset=authorized_preset,
            context_key=context_key,
            resolve_scope=None if selector is None or number is not None else lambda: snapshot_scope(service, actor, selector),
            resolve_task=followup if number is not None else None,
            edit_target=body.edit_target.model_dump() if body.edit_target else None)
        if execution_id is not None:
            def session_guard():
                if "authorization" not in request.headers:
                    current = app.state.browser_sessions.authenticate(request, app.state.access)
                    if current != actor:
                        raise KnowledgeError("AUTH_REQUIRED", "需要重新登录。", 403)
                    if body.allow_generation_cloud:
                        require_model_permission(request)

            background.add_task(execute_turn, store, app.state.service, actor, handle, execution_id,
                                body.text, selected_model, body.thread_id is not None, selector is not None,
                                app.state.notes, body.edit_target, authorized_preset, folder=body.current_folder,
                                following=body.following_source, allow_cloud=body.allow_generation_cloud,
                                session_guard=session_guard, expected_plan=context_key.get("expected_plan"))
        return JSONResponse(present(actor, handle), status_code=202, headers={"Cache-Control": "no-store"})

    @router.post("/turns/{turn_id}/edit-decision")
    def edit_decision(turn_id: UUID, body: EditDecision, actor: Annotated[Actor, Depends(require_actor)]):
        result = decide_proposal(db(), app.state.notes, actor, str(turn_id), body.digest, body.decision)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.get("/threads/{thread_id}")
    def history(thread_id: UUID, actor: Annotated[Actor, Depends(require_actor)]):
        plans = {}
        items = [present(actor, row, plans) for row in db().history(actor, str(thread_id))]
        return JSONResponse({"thread_id": str(thread_id), "turns": items},
                            headers={"Cache-Control": "no-store"})

    @router.get("/receipts/{client_turn_id}")
    def receipt(client_turn_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return JSONResponse(present(actor, db().read_receipt(actor, client_turn_id)), headers={"Cache-Control": "no-store"})

    @router.get("/turns/{turn_id}")
    def status(turn_id: UUID, actor: Annotated[Actor, Depends(require_actor)]):
        return JSONResponse(present(actor, db().read(actor, str(turn_id))), headers={"Cache-Control": "no-store"})

    @router.get("/turns/{turn_id}/events")
    async def events(turn_id: UUID, request: Request, actor: Annotated[Actor, Depends(require_actor)],
                     after: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
                     last_event_id: Annotated[int | None, Header(ge=0, le=1_000_000)] = None):
        store, turn = db(), str(turn_id)
        cursor = max(after, last_event_id or 0)
        first = await run_in_threadpool(store.read, actor, turn, cursor)

        async def replay():
            nonlocal cursor
            snapshot = first
            until = monotonic() + 25
            while not await request.is_disconnected():
                public, updates = snapshot
                for event in updates:
                    cursor = event["sequence"]
                    yield f"id: {cursor}\nevent: stage\ndata: " + json.dumps({**event, "turn_id": turn}) + "\n\n"
                if public["status"] != ACTIVE or monotonic() >= until:
                    return
                await asyncio.sleep(0.30)
                snapshot = await run_in_threadpool(store.read, actor, turn, cursor)

        return StreamingResponse(replay(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    app.include_router(router)
