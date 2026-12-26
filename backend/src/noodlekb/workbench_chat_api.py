"""Authenticated HTTP turn API; SSE replays public stage labels only."""
import asyncio
import json
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, field_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .access import Actor, OWNER
from .answers import AnswerError
from .errors import KnowledgeError
from .workbench_agent import Runtime, stop
from .workbench_agent_tasks import TaskRequest, bind_task, edit_status, generation_status, local_only
from .workbench_agent_loop import ACTION_LIMIT, enabled
from .workbench_chat_edit import MAX_TOOLS, Target, check_current_source, decide_proposal
from .workbench_chat_evidence import MAX_SOURCES, SOURCE_KEYS, generation_source, snapshot_scope
from .workbench_discovery import Scope
from .project_chat import ProjectTurn, generation_scopes, check_project_scope, project_scope, project_threads
from .workbench_chat_graph import AnswerClientModel, Contract
from .workbench_organization import get_plan
from .workbench_reading import associated_notes
from .workbench_chat_store import ACTIVE, CHAT_GENERATION_PREFIX, ChatStore, ExecutionEnded
from .workbench_session import require_model_permission


class Source(Contract):
    file_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")
    revision_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")
    view_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")


class Submit(Contract):
    project_id: str | None = Field(default=None, min_length=36, max_length=36)
    thread_id: str | None = Field(default=None, min_length=36, max_length=36)
    client_turn_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    text: str = Field(min_length=1, max_length=512)
    selected_sources: list[Source] = Field(max_length=MAX_SOURCES)
    allow_generation_cloud: bool = False
    allow_query_cloud: bool = False
    preset: Literal["auto", "fast", "enhanced"] | None = None
    allow_rerank_cloud: bool = False
    browse_scope: Scope | None = None
    edit_target: Target | None = None
    reading_source: Source | None = None
    reading_note: Target | None = None
    current_folder: str | None = Field(default=None, min_length=1, max_length=4096)
    following_source: bool = False
    expected_plan_id: str | None = Field(default=None, min_length=36, max_length=36)
    resume_turn_id: str | None = Field(default=None, min_length=36, max_length=36)
    continuation_turn_id: str | None = Field(default=None, min_length=36, max_length=36)

    @field_validator("thread_id", "expected_plan_id", "resume_turn_id", "continuation_turn_id")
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
    decision: Literal["confirm", "reject", "recover"]


class ParsedSource(Contract):
    view_id: str = Field(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")


class Classification(Source):
    plan_id: str
    request_id: str

    @field_validator("plan_id", "request_id")
    @classmethod
    def canonical(cls, value):
        return str(UUID(value))


def _usage(value):
    if isinstance(value, dict):
        out = {}
        for key in ("input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens"):
            if type(value.get(key)) is int and value[key] >= 0:
                out[key] = value[key]
        if out:
            return out
    return "unknown"


def _read_task(store, generation, notes, actor, binding, scope):
    origin = binding["from_turn_id"]
    if binding["action"] == "cancel":
        return dict(kind="continuation", state="cancelled", origin_turn_id=origin,
                    message="已取消后续修改。原来的生成任务和已保存的笔记不受影响。")
    source = dict(zip(SOURCE_KEYS, scope[0]))
    if binding["kind"] == "generation":
        info = generation_status(generation, actor, origin, source)
    else:
        turn = store.read(actor, origin)
        if turn["status"] != "edit_preview":
            raise KnowledgeError("CHAT_SCOPE_REVOKED", "无法核对这次修改。", 403)
        info = edit_status(notes, actor, turn["result"]["proposal"])
    return dict(kind=binding["kind"], origin_turn_id=origin, source=source, **info)


def _termination(outcome, runtime):
    """Describe the verified stopping point separately from the retrieval verdict."""
    reason, status = outcome.get("reason", ""), outcome["status"]
    if reason in {"CHAT_RUNTIME_LIMIT", "CHAT_MODEL_INPUT_BUDGET", "evidence_budget"}:
        return "budget_exhausted"
    if status in {"failed", "forbidden", "unsupported"} or reason == "CHAT_MODEL_CONTRACT":
        return "blocked"
    if runtime and runtime.termination:
        return runtime.termination
    if status == "needs_clarification":
        return "clarification"
    if status == "task_status":
        # A project turn returns a live report reference, a file picker or a
        # batch preview. It does not carry a single-note job's task_status.
        if any(outcome.get(key) for key in ("project_proposal", "project_run", "prepare_sources",
                                            "batch_sources", "manage_project_files")):
            return "waiting"
        state = outcome.get("task_status", {}).get("state")
        if state in {"prepared", "queued", "running", "pending", "candidate", "receipt_pending"}:
            return "waiting"
        if state in {"failed", "expired", "draft", "unknown", "save_failed"}:
            return "blocked"
    if status in {"generation_ready", "index_ready", "preparation_ready", "edit_preview"}:
        return "waiting"
    if status == "partial" or (runtime and any(s in {"partial", "pending"} for s in runtime.goals.values())):
        return "partial"
    return "no_progress" if status == "insufficient" else "completed"


def _check_reader(service, actor, folder, source, note):
    """The reader needs a current, authorized view in this folder, not a search index."""
    check_current_source(service, actor, (source,))
    with Session(service.engine) as session:
        check_project_scope(session, folder, (source,))
        if note and not any(n["note_id"] == note.note_id and n["revision_id"] == note.revision_id
                            for n in associated_notes(session, actor, *source)):
            raise KnowledgeError("NOTE_VERSION_CONFLICT", "笔记与当前原件不匹配或已更新，请重新打开。", 409)


def execute_turn(store, service, actor, handle, execution_id, question, model, followup, browse_scope=False,
                 notes=None, edit_target=None, authorized_preset=None, *, folder=None, following=False,
                 allow_cloud=False, session_guard=None, expected_plan=None, generation=None, project=None,
                 project_turn=None, reading_source=None, reading_note=None, watch=None):
    from langsmith import tracing_context

    turn_id = handle["turn_id"]
    start = monotonic()
    stages = []
    binding = (handle.get("result") or {}).get("task") or {}
    action = binding.get("action")
    task = binding if not action and binding else None
    tools = []
    decisions = []
    meter = dict(start=start, previous=0, calls=[], sends=0)
    runtime = None

    def update(stage, **fields):
        if not store.advance(actor, turn_id, execution_id, stage, **fields):
            raise ExecutionEnded

    def guard():
        if session_guard:
            session_guard()
        store.guard(actor, turn_id, execution_id)
        if runtime and runtime.context and runtime.context.scanned:
            # The right to read a historical version does not grant use as current memory.
            check_current_source(service, actor, runtime.context.scope)
        target = runtime.edit_target if runtime else edit_target
        if target and (task or (runtime and runtime.task)):
            check_current_source(service, actor, runtime.scope if runtime else scope)
            if notes.read_note(target.note_id, actor=actor)["revision_id"] != target.revision_id:
                raise KnowledgeError("NOTE_VERSION_CONFLICT", "笔记已更新，请重新打开。", 409)

    def count_send():
        meter["sends"] += 1

    # The provider adapter calls this once per physical POST, including retries.
    guard.reserve_physical_send = count_send

    def stage(label):
        stages.append((label, monotonic()))
        update(label)

    def observe(task, elapsed, usage):
        meter["calls"].append({"task": task, "seconds": round(elapsed, 4), "usage": _usage(usage)})

    try:
        guard()
        scope = store.execution_scope(actor, turn_id)
        if handle.get("recovering") and project_turn and reading_source:
            _check_reader(service, actor, folder, reading_source, reading_note)
        if task and not task.get("reason"):
            edit_target = Target(note_id=task["note_id"], revision_id=task["revision_id"])
            guard()
        # Bound receipts have a single authoritative read. A model cannot
        # improve that answer or turn a status check into a new operation.
        if action in {"cancel", "task_status"}:
            entry = dict(action="get_task_status" if action == "task_status" else "cancel_continuation",
                         selected_by="runtime", result="failed")
            tools.append(entry)
            decisions.append(entry)
            detail = _read_task(store, generation, notes, actor, binding, scope)
            entry["result"] = detail["state"]
            entry["seconds"] = round(monotonic() - start, 4)
            outcome = {"status": "task_status", "task_status": detail}
        else:
            with tracing_context(enabled=False):
                runtime = Runtime(service, actor, store, handle, execution_id, scope, model, stage, guard, observe,
                                  notes=notes, edit_target=edit_target, task=task, tools=tools, followup=followup,
                                  browse=browse_scope, preset=authorized_preset, folder=folder,
                                  following=following, allow_cloud=allow_cloud, expected_plan=expected_plan)
                runtime.meter = meter
                runtime.reading_source = reading_source
                runtime.reading_note = reading_note
                runtime.recovering = handle.get("recovering", False)
                runtime.project = project
                runtime.project_turn = project_turn
                if followup and len(scope) == 1 and not browse_scope:
                    def note_status(kind, number):
                        request = TaskRequest("cancel") if kind == "cancel" else TaskRequest("task_status", kind, number or 0)
                        with Session(store.engine) as session:
                            _, target = bind_task(session, actor, handle["thread_id"], scope, request,
                                                  permitted=allow_cloud, browse=False)
                        if target.get("reason"):
                            return stop(target["reason"])
                        detail = _read_task(store, generation, notes, actor, target, scope)
                        receipt = {"status": "task_status", "task_status": detail}
                        if kind == "cancel":
                            receipt["continuation"] = dict(state="cancelled", origin_turn_id=target["from_turn_id"],
                                                           number=target["number"], auto=False)
                        return {"outcome": receipt}
                    runtime.note_status = note_status
                goal = question if action else binding.get("instruction", question)
                if binding.get("manual_continue"):
                    # Keep the original request intact, including its pause instruction.
                    # Both decision and editing must see that the user has since continued.
                    goal += "\n本轮用户已确认继续准备修改预览，等待条件已满足。保存修改仍需另行确认。"
                outcome = runtime.invoke(goal)
                if project_turn and project_turn.scope_notice:
                    outcome["project_message"] = (outcome.get("project_message", "") + "\n"
                                                  + project_turn.scope_notice).strip()
                if runtime.task:
                    task, edit_target = runtime.task, runtime.edit_target
                    guard()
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
    if status == "generation_ready" and outcome.get("continuation", {}).get("auto") and watch:
        watch()
    if status != "forbidden" and (binding.get("resume") or (action == "cancel" and status == "task_status")):
        state = "cancelled" if action == "cancel" else "preview" if status == "edit_preview" else "blocked"
        outcome["continuation"] = dict(state=state, origin_turn_id=binding["from_turn_id"],
                                       number=binding["number"], auto=False)
    if task:
        outcome["task"] = task
    limit = runtime.limit if runtime else ACTION_LIMIT
    outcome["trace"] = {"tools": tools, "tool_limit": MAX_TOOLS if task or edit_target else limit,
                        "outer_steps": (runtime.steps if runtime else 0) + len(decisions), "outer_limit": limit,
                        "control": runtime.control if runtime else [],
                        "decisions": decisions + getattr(runtime, "decisions", []),
                        "edit_limit": MAX_TOOLS if edit_target else None,
                        "scope": "chat", "model_steps": len(meter["calls"]), "model_sends": meter["sends"],
                        "stop": outcome.get("reason", status), "termination": _termination(outcome, runtime)}
    if runtime and runtime.goals and status != "forbidden":
        outcome["trace"]["goals"] = [dict(action=key, status=value) for key, value in runtime.goals.items()]
    if runtime and runtime.context and status != "forbidden":
        context = runtime.context
        outcome["trace"]["context"] = dict(scanned=context.scanned, recent=len(context.recent),
                                           excerpts=len(context.older), anchors=len(context.anchors))
    if runtime and runtime.organization and status != "forbidden":
        outcome["organization"] = runtime.organization
        if runtime.org_trace:
            outcome["trace"]["organization"] = runtime.org_trace
    timing = {"total_seconds": round(meter["previous"] + end - start, 4), "model_calls": meter["calls"], "stages": [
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

    def on_note_published(job):
        """Worker and browser compete for the very same validated preview, never for a write."""
        key = job["idempotency_key"]
        if key.startswith("batch:") and key.count(":") == 2:
            from .workbench_agent_batch import reconcile_batch
            reconcile_batch(app.state.service.engine, key.split(":")[1])
            return
        if not key.startswith(CHAT_GENERATION_PREFIX):
            return
        origin = key.removeprefix(CHAT_GENERATION_PREFIX)
        sessions = app.state.browser_sessions
        if not sessions.permits_followup(origin):
            return
        store, service = db(), app.state.service
        target = store.followup_target(OWNER, origin)
        if not target:
            return
        thread, scope, project_id = target
        project = None
        context = {"resume": origin}
        if project_id:
            from .projects import get_project
            project = get_project(service, project_id)
            context["folder"] = project["prefix"]
        continuation_model = model
        if not continuation_model:
            if not service.allow_generation_cloud or not service.answer_client:
                return
            continuation_model = AnswerClientModel(service.answer_client)

        def guard():
            if not sessions.permits_followup(origin):
                raise KnowledgeError("AUTH_REQUIRED", "接续修改需要本人授权。", 403)

        def resolve(session, thread_id, selected):
            guard()
            return bind_task(session, OWNER, thread_id, selected, TaskRequest("resume"),
                             permitted=True, browse=False, origin_id=origin, automatic=True)

        handle, execution = store.submit(OWNER, thread, "resume-" + origin, "继续", scope, True,
                                         resolve_task=resolve, context_key=context, project_id=project_id)
        if execution:
            execute_turn(store, service, OWNER, handle, execution, "继续", continuation_model, True,
                         notes=app.state.notes, allow_cloud=True, session_guard=guard, project=project,
                         folder=context.get("folder"), generation=app.state.generation)

    app.state.on_note_published = on_note_published

    def present(actor, turn, cache=None):
        result = turn.get("result") or {}
        if result.get("proposal", {}).get("state") in ("saved", "rejected") and result.get("trace"):
            result["trace"]["termination"] = "completed" if result["proposal"]["state"] == "saved" else "blocked"
        run = result.get("project_run")
        if actor.is_owner and run:
            from .projects import get_run
            report = get_run(app.state.service, run["project_id"], run["id"])
            turn["result"]["project_run"] = report
            if trace := turn["result"].get("trace"):
                trace["termination"] = {"running": "waiting", "completed": "completed",
                                        "interrupted": "blocked", "partial": "partial"}.get(report["state"], "blocked")
                if turn["result"].get("after_project") or turn["result"].get("batch_sources"):
                    trace["termination"] = "waiting"
        sources = (turn.get("result") or {}).get("batch_sources")
        if actor.is_owner and sources:
            from .workbench_agent_batch import batch_receipts
            with app.state.service.engine.connect() as conn:
                jobs, saved, confirmed = batch_receipts(conn, turn["turn_id"], sources)
            if jobs:
                result = turn["result"]
                result["batch_sources"] = confirmed
                result["batch_accepted"] = len(jobs)
                result["batch_active"] = any(state in {"RUNNING", "QUEUED"} for state in jobs.values())
                if len(sources) == 1:
                    state = next(iter(jobs.values()))
                    name = sources[0]["relative_path"].split("/")[-1]
                    label = "笔记已保存" if saved else {"QUEUED": "排队中", "RUNNING": "正在生成笔记",
                        "FAILED": "未完成", "CANCELLED": "已取消"}.get(state, "保存待核实")
                    result["project_message"] = f"{name} · {label}"
                else:
                    result["project_message"] = f"共 {len(sources)} 份，已受理 {len(jobs)} 份，已保存 {len(saved)} 份。"
                result["saved_notes"] = saved
                failed = sum(state == "FAILED" for state in jobs.values())
                unverified = sum(state == "COMPLETED" for state in jobs.values()) - len(saved)
                if failed and len(sources) > 1:
                    result["project_message"] += f"生成失败 {failed} 份，请查看生成记录。"
                if unverified and len(sources) > 1:
                    result["project_message"] += f"另有 {unverified} 份未核实正式保存回执。"
                if trace := result.get("trace"):
                    # A read of the live ledger must not consume a pending publication
                    # checkpoint. A later successful retry can still reconcile it.
                    if len(saved) == len(sources):
                        trace["termination"] = "completed"
                    elif (failed or unverified or "CANCELLED" in jobs.values()) and not result["batch_active"]:
                        trace["termination"] = "partial" if saved else "blocked"
                    else:
                        trace["termination"] = "waiting"
        # Resolve a live plan on GET only. Persist a reference, never a stale executable copy.
        info = (turn.get("result") or {}).get("organization")
        if actor.is_owner and info and info.get("plan_id") and turn["status"] != ACTIVE:
            plans = {} if cache is None else cache
            key = info["plan_id"]
            try:
                if key not in plans:
                    plans[key] = get_plan(app.state.service, actor, key)
                info["plan"] = plans[key]
                if turn["status"] == "organization" and key == turn["turn_id"] and result.get("trace"):
                    from .workbench_organization import needs_classification
                    if needs_classification(plans[key]):
                        result["trace"]["termination"] = "waiting"
            except KnowledgeError:
                info["message"] = "暂时无法核对该计划，请检查原操作回执。"
        return turn

    @router.get("/threads")
    def thread_list(actor: Annotated[Actor, Depends(require_actor)], project_id: str | None = None):
        return JSONResponse({"threads": project_threads(app.state.service, actor, project_id)},
                            headers={"Cache-Control": "no-store"})

    @router.post("/turns", status_code=202)
    def submit(request: Request, body: Submit, background: BackgroundTasks, actor: Annotated[Actor, Depends(require_actor)]):
        # Refuse before storing a prompt or starting any provider. A cancellation
        # tied to an existing turn remains possible after model consent is withdrawn.
        if local_only(body.text):
            raise KnowledgeError("CHAT_LOCAL_ONLY", "本次要求不外发，未发送给模型。请使用资料库的本地查找或阅读。", 403)
        if body.allow_query_cloud or body.allow_generation_cloud or body.allow_rerank_cloud:
            require_model_permission(request)
        if not body.continuation_turn_id and not (actor.is_owner and body.allow_generation_cloud):
            raise KnowledgeError("CHAT_MODEL_REQUIRED", "对话需要本人授权模型。仍可使用资料库的本地查找和阅读。", 403)
        scope = tuple(sorted({(s.file_id, s.revision_id, s.view_id) for s in body.selected_sources}))
        store = db()
        service = app.state.service
        project = project_scope(service, actor, body, scope) if body.project_id else None
        selected_model = model
        if selected_model is None and actor.is_owner and body.allow_generation_cloud:
            if service.allow_generation_cloud and service.answer_client is not None:
                selected_model = AnswerClientModel(service.answer_client)
        if not body.continuation_turn_id and not enabled(selected_model, actor, body.allow_generation_cloud):
            raise KnowledgeError("CHAT_MODEL_UNAVAILABLE", "对话模型不可用，请检查服务配置。", 409)
        project_turn = None
        if project:
            body.current_folder = body.current_folder or project["prefix"]
            if not scope and (body.browse_scope is None or body.browse_scope.kind == "all"):
                body.browse_scope = Scope(kind="folder", folder=project["prefix"])
            if not (body.edit_target or body.resume_turn_id or body.continuation_turn_id):
                root = not scope and all(not part or part.casefold() == project["prefix"].casefold()
                                         for part in (body.current_folder, body.browse_scope and body.browse_scope.folder))
                # A single selected document uses the ordinary document tools.
                # Project menus depend only on the actual UI scope.
                if len(scope) != 1:
                    project_turn = ProjectTurn(app, project, "root" if root else "subset", body.text)
                    if scope:
                        project_turn.batch_refs = tuple(dict.fromkeys(
                            (item.file_id, item.revision_id, item.view_id) for item in body.selected_sources))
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
        if body.preset in {"auto", "fast"} and not allow_query_cloud:
            raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "快速检索需要本人授权本次查询向量外发。", 403)
        authorized_preset = (body.preset or "fast") if allow_query_cloud else None
        # Auto is a per-turn delegation, never a third G2 preset or a grant.
        # A fast-only client cannot opt into reranking by sending "auto".
        if authorized_preset == "auto" and not (
            body.allow_rerank_cloud and enabled(selected_model, actor, body.allow_generation_cloud)
        ):
            authorized_preset = "fast"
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
        origin = body.resume_turn_id or body.continuation_turn_id
        request_task = None
        if origin:
            # Explicit UI commands are bound to a receipt. Free text always goes to Decide.
            resume = bool(body.resume_turn_id)
            if (not body.thread_id or len(scope) != 1 or body.edit_target or selector is not None
                    or (resume and (body.continuation_turn_id or body.text != "继续"
                                    or body.client_turn_id != "resume-" + origin))
                    or (not resume and body.text != "取消后续修改")):
                raise KnowledgeError("CHAT_TASK_CONFLICT", "接续请求未绑定原始任务。", 409)
            request_task = TaskRequest("resume" if resume else "cancel")

        def followup(session, thread_id, selected):
            return bind_task(session, actor, thread_id, selected, request_task,
                             permitted=body.allow_generation_cloud, browse=selector is not None,
                             origin_id=origin, automatic=bool(body.resume_turn_id))

        context_key = {}
        if body.preset == "auto" and authorized_preset != "auto":
            context_key["auto"] = "fast_only"
        if origin:
            context_key["resume" if body.resume_turn_id else "continuation"] = origin
        if "expected_plan_id" in body.model_fields_set:
            context_key["expected_plan"] = str(body.expected_plan_id) if body.expected_plan_id else ""
        if body.current_folder:
            context_key["folder"] = body.current_folder
        if body.following_source:
            if len(scope) != 1:
                raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "跟随阅读只接受一份已打开的原件。", 422)
            context_key["following"] = True
        reading_source = None
        if body.reading_source:
            if not project_turn or selector is None or scope:
                raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "阅读提示仅适用于未固定资料的项目对话。", 422)
            reading_source = tuple(getattr(body.reading_source, key) for key in SOURCE_KEYS)
            context_key["reading_source"] = reading_source
        if body.reading_note:
            if not (body.following_source or reading_source) or body.edit_target:
                raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "仅跟随阅读时可以定位笔记。", 422)
            context_key["reading_note"] = body.reading_note.model_dump(exclude_none=True)

        def resolve_read_scope():
            # Validate the reader after idempotent replay, independently of both
            # snapshots. An unindexed reader is never added to the evidence set.
            if reading_source:
                _check_reader(service, actor, selector.folder_retrieval, reading_source, body.reading_note)
            if project_turn:
                # Parsed PDFs can be eligible before embeddings exist. Never use
                # the generation snapshot as the search scope, or the converse.
                try:
                    project_turn.batch_refs, project_turn.prepare_refs = generation_scopes(service, selector)
                except KnowledgeError as exc:
                    if exc.code != "CHAT_SCOPE_TOO_LARGE":
                        raise
                    project_turn.batch_refs = ()
                    project_turn.scope_notice = exc.message
            try:
                snapshot = snapshot_scope(service, actor, selector)
            except KnowledgeError as exc:
                if exc.code != "CHAT_SCOPE_TOO_LARGE" or not project_turn:
                    raise
                # Never substitute a partial or wider scope. Inventory and status
                # remain available even when a read requires a smaller selection.
                snapshot = ()
                project_turn.scope_notice = exc.message
            else:
                if reading_source and reading_source not in snapshot:
                    project_turn.scope_notice += "当前阅读资料的索引未就绪，不能据此回答。可先查项目状态或准备索引。"
            return snapshot

        handle, execution_id = store.submit(actor, body.thread_id, body.client_turn_id, body.text, scope,
            body.allow_generation_cloud, browse_scope=browse_key, authorized_preset=authorized_preset,
            context_key=context_key, project_id=body.project_id,
            resolve_scope=resolve_read_scope if selector is not None and not request_task else None,
            resolve_task=followup if request_task else None,
            edit_target=body.edit_target.model_dump(exclude_none=True) if body.edit_target else None)
        if execution_id is not None:
            if body.allow_generation_cloud and "authorization" not in request.headers:
                def watch():
                    app.state.browser_sessions.watch_publication(request, handle["turn_id"])
            else:
                watch = None

            def session_guard():
                if "authorization" not in request.headers:
                    current = app.state.browser_sessions.authenticate(request, app.state.access)
                    if current != actor:
                        raise KnowledgeError("AUTH_REQUIRED", "需要重新登录。", 403)
                    if body.allow_generation_cloud:
                        require_model_permission(request)

            background.add_task(execute_turn, store, app.state.service, actor, handle, execution_id,
                                body.text, selected_model, body.thread_id is not None, selector is not None,
                                app.state.notes, body.edit_target, authorized_preset,
                                folder=selector.folder_retrieval if reading_source else body.current_folder,
                                following=body.following_source, allow_cloud=body.allow_generation_cloud,
                                session_guard=session_guard, expected_plan=context_key.get("expected_plan"),
                                generation=app.state.generation, project=project, project_turn=project_turn,
                                reading_source=reading_source, reading_note=body.reading_note, watch=watch)
        return JSONResponse(present(actor, handle), status_code=202, headers={"Cache-Control": "no-store"})


    @router.post("/turns/{turn_id}/resume", status_code=202)
    def recover(turn_id: UUID, request: Request, background: BackgroundTasks, actor: Annotated[Actor, Depends(require_actor)]):
        # Resume is a new authorized attempt at the old task. Never accept a
        # replacement prompt, file list, tool choice or checkpoint ID here.
        if not actor.is_owner:
            raise KnowledgeError("OWNER_REQUIRED", "只有本人可以恢复任务。", 403)
        require_model_permission(request)
        service, store = app.state.service, db()
        current = model
        if current is None and service.allow_generation_cloud and service.answer_client:
            current = AnswerClientModel(service.answer_client)
        if not enabled(current, actor, True):
            raise KnowledgeError("CHAT_MODEL_UNAVAILABLE", "请先启用已授权的模型。", 409)
        handle, execution_id, spec = store.claim(actor, str(turn_id))
        if execution_id:
            def session_guard():
                if "authorization" not in request.headers:
                    if app.state.browser_sessions.authenticate(request, app.state.access) != actor:
                        raise KnowledgeError("AUTH_REQUIRED", "请重新登录。", 403)
                    require_model_permission(request)

            from .projects import get_project
            project = get_project(service, spec["project_id"]) if spec["project_id"] else None
            intent = spec.get("project_intent")
            bound = ProjectTurn(app, project, intent, handle["question"]) if intent else None
            if bound and "batch_refs" in spec:
                bound.batch_refs = tuple(map(tuple, spec["batch_refs"]))
                bound.prepare_refs = tuple(spec.get("prepare_refs", ()))
                bound.scope_notice = spec.get("scope_notice", "")
            target = Target.model_validate(spec["edit"]) if spec["edit"] else None
            private = dict(handle, result={"task": spec["binding"]}, recovering=True)
            background.add_task(execute_turn, store, service, actor, private, execution_id, handle["question"],
                current, spec["followup"], spec["browse"], app.state.notes, target, spec["preset"],
                folder=spec["folder"], following=spec["following"], allow_cloud=True,
                session_guard=session_guard, expected_plan=spec["expected_plan"], generation=app.state.generation,
                project=project, project_turn=bound,
                reading_source=tuple(spec["reading_source"]) if spec.get("reading_source") else None,
                reading_note=Target.model_validate(spec["reading_note"]) if spec.get("reading_note") else None)
        return JSONResponse(present(actor, handle), status_code=202, headers={"Cache-Control": "no-store"})

    @router.post("/turns/{turn_id}/confirm-project")
    def confirm_project_turn(request: Request, turn_id: UUID, actor: Annotated[Actor, Depends(require_actor)]):
        from sqlalchemy import select, update
        from .project_chat import confirm_project
        from .workbench_chat_store import authorize_turn, missing, owner, threads, turns, _superseded
        from .workbench_agent_execution import complete_pending

        if not actor.is_owner:
            raise missing()
        key, engine = str(turn_id), app.state.service.engine
        with Session(engine) as session, session.begin():
            row = session.execute(select(turns).where(turns.c.turn_id == key,
                turns.c.owner_id == owner(actor)).with_for_update()).mappings().first()
            if not row or row.status != "task_status":
                raise missing()
            authorize_turn(session, actor, row)
            if proposal := row.result.get("project_proposal"):
                if proposal["allow_cloud"]:
                    require_model_permission(request)
                project_id = session.scalar(select(threads.c.project_id).where(
                    threads.c.thread_id == row.thread_id, threads.c.owner_id == owner(actor)).with_for_update())
                if project_id != proposal["project_id"] or _superseded(session, row):
                    raise KnowledgeError("CHAT_TASK_CONFLICT", "对话已更新，请重新核对当前项目操作。", 409)
                result = confirm_project(app, actor, key, proposal)
                follow = result["project_run"]["id"] if result.get("after_project") == "batch" else None
                complete_pending(engine, key, "project_approval", key, project=follow)
                session.execute(update(turns).where(turns.c.turn_id == key).values(
                    result=dict(result, trace=row.result["trace"]), sequence=row.sequence + 1,
                    agent={"waiting": "project" if follow else None}))
            elif not row.result.get("project_run"):
                raise missing()
        return JSONResponse(present(actor, db().read(actor, key)), headers={"Cache-Control": "no-store"})

    @router.post("/turns/{turn_id}/continue-project")
    def continue_project(turn_id: UUID, actor: Annotated[Actor, Depends(require_actor)]):
        from sqlalchemy import select, update
        from sqlalchemy.orm import Session
        from .project_chat import batch_after_preparation, batch_after_project
        from .workbench_chat_store import authorize_turn, missing, owner, threads, turns
        from .workbench_agent_execution import complete_pending

        if not actor.is_owner:
            raise missing()
        service = app.state.service
        key = str(turn_id)
        with Session(service.engine) as session, session.begin():
            row = session.execute(select(turns).where(turns.c.turn_id == key,
                turns.c.owner_id == owner(actor)).with_for_update()).mappings().first()
            if not row or row.status != "task_status":
                raise missing()
            authorize_turn(session, actor, row)
            if row.result.get("prepare_sources") or row.result.get("after_project") == "batch":
                if row.result.get("prepare_sources"):
                    project_id = session.scalar(select(threads.c.project_id).where(threads.c.thread_id == row.thread_id))
                    result, scope = batch_after_preparation(service, actor, project_id, row.result)
                    original = key
                else:
                    run = row.result["project_run"]
                    original = run["id"]
                    result, scope = batch_after_project(service, actor, key, run["project_id"], original)
                batch = bool(result["batch_sources"])
                complete_pending(service.engine, key, "project", original, batch=key if batch else None)
                trace = dict(row.result["trace"], termination="waiting" if batch else "completed")
                session.execute(update(turns).where(turns.c.turn_id == key).values(
                    scope=scope, result=dict(result, trace=trace), sequence=row.sequence + 1,
                    agent={"waiting": "batch" if batch else None}))
            elif "batch_sources" not in row.result:
                raise missing()
        return JSONResponse(present(actor, db().read(actor, key)), headers={"Cache-Control": "no-store"})

    @router.post("/turns/{turn_id}/classification")
    def classify_source(request: Request, turn_id: UUID, body: Classification,
                        actor: Annotated[Actor, Depends(require_actor)]):
        """Preview the one previously unread PDF in place. No synthetic user turn, no move."""
        from sqlalchemy import update
        from .workbench_chat_store import missing, owner, turns
        from .workbench_organization import Preview, _model_access, _preview

        if not actor.is_owner:
            raise missing()
        _model_access(request)
        service, key = app.state.service, str(turn_id)
        turn = db().read(actor, key)
        result = turn.get("result") or {}
        info = result.get("organization", {})
        conflict = KnowledgeError("CHAT_PLAN_CHANGED", "整理计划或原件已变化，请重新预览。", 409)
        if turn["status"] != "organization" or not info.get("plan_id"):
            raise missing()
        source = (body.file_id, body.revision_id, body.view_id)
        if info["plan_id"] == body.request_id:
            plan = get_plan(service, actor, body.request_id)
            if (info.get("replaces_plan_id") != body.plan_id or len(plan["items"]) != 1
                    or tuple(plan["items"][0].get(k) for k in SOURCE_KEYS) != source):
                raise conflict
            return JSONResponse(present(actor, turn), headers={"Cache-Control": "no-store"})
        if info["plan_id"] != body.plan_id:
            raise conflict
        previous = get_plan(service, actor, body.plan_id)
        if len(previous["items"]) != 1 or previous["rejected"] or previous.get("project_prefix"):
            raise conflict
        item = previous["items"][0]
        if (item.get("operation") or item.get("child_plan_id") or item.get("share_client_id") or item["view_id"]
                or not item["from_path"].lower().endswith(".pdf")
                or (item["file_id"], item["revision_id"]) != (body.file_id, body.revision_id)):
            raise conflict
        check_current_source(service, actor, (source,))
        proposal = Preview(request_id=body.request_id, prefix=previous["prefix"], intelligent=True)
        plan = _preview(service, proposal, lambda: _model_access(request), selected=(source,), goal="按内容归类")
        _model_access(request)
        updated = dict(action="preview", plan_id=plan["plan_id"], replaces_plan_id=body.plan_id,
                       message="已根据正文重新分类，请核对归属。")
        with service.engine.begin() as conn:
            conn.execute(update(turns).where(turns.c.turn_id == key, turns.c.owner_id == owner(actor),
                turns.c.sequence == turn["sequence"], turns.c.status == "organization").values(
                    result=dict(result, organization=updated), sequence=turn["sequence"] + 1))
        current = db().read(actor, key)
        if ((current.get("result") or {}).get("organization") or {}).get("plan_id") != body.request_id:
            raise conflict
        return JSONResponse(present(actor, current), headers={"Cache-Control": "no-store"})

    @router.post("/turns/{turn_id}/generation-source")
    def prepare_source(turn_id: UUID, body: ParsedSource, actor: Annotated[Actor, Depends(require_actor)]):
        """Attach the newly parsed view to the original receipt. Never submit a generation job here."""
        from sqlalchemy import select, update
        from .workbench_chat_store import authorize_turn, missing, owner, turns

        if not actor.is_owner:
            raise missing()
        service, key = app.state.service, str(turn_id)
        with Session(service.engine) as session, session.begin():
            row = session.execute(select(turns).where(
                turns.c.turn_id == key, turns.c.owner_id == owner(actor)).with_for_update()).mappings().first()
            if not row or row.status not in {"preparation_ready", "generation_ready"}:
                raise missing()
            authorize_turn(session, actor, row)
            if row.status == "preparation_ready":
                prep = row.result["preparation"]
                if prep["action"] != "generate":
                    raise missing()
                ref = (prep["source"]["file_id"], prep["source"]["revision_id"], body.view_id)
                intent = generation_source(service, actor, (ref,))
                if not intent:
                    raise KnowledgeError("CHAT_GENERATION_MISMATCH", "请核对这份 PDF 的版本。", 409)
                result = dict(row.result, status="generation_ready", generation=intent)
                del result["preparation"]
                session.execute(update(turns).where(turns.c.turn_id == key).values(
                    scope=[list(ref)], status="generation_ready", stage="generation_ready",
                    result=result, sequence=row.sequence + 1))
            elif row.result["generation"]["source"]["view_id"] != body.view_id:
                raise KnowledgeError("CHAT_GENERATION_MISMATCH", "资料的解析版本已变化，请重新选择。", 409)
        return JSONResponse(present(actor, db().read(actor, key)), headers={"Cache-Control": "no-store"})

    @router.post("/turns/{turn_id}/edit-decision")
    def edit_decision(turn_id: UUID, body: EditDecision, actor: Annotated[Actor, Depends(require_actor)]):
        from .workbench_agent_execution import complete_pending
        result = decide_proposal(db(), app.state.notes, actor, str(turn_id), body.digest, body.decision)
        if result["status"] == "edit_preview":
            proposal = result["result"]["proposal"]
            if proposal["state"] in ("saved", "rejected"):
                complete_pending(app.state.service.engine, str(turn_id), "edit", body.digest,
                                 status=proposal["state"], revision=(proposal.get("receipt") or {}).get("revision_id"))
        return JSONResponse(present(actor, result), headers={"Cache-Control": "no-store"})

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
