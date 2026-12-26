"""Two-node workbench graph. Persist task progress, never live authority or service instances."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from time import monotonic
from typing import TypedDict

from langchain_core.runnables.config import set_config_context
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from sqlalchemy import select, update

from .errors import KnowledgeError
from .workbench_agent_loop import ModelLoop, step_key
from .workbench_agent_plan import RequestPlan
from .workbench_chat_edit import Target, check_current_source
from .workbench_chat_store import ACTIVE, ChatStore, ExecutionEnded, turns
from .workbench_organization import get_plan


class AgentState(TypedDict, total=False):
    step: dict
    step_source: str
    observations: list[dict]
    last: dict
    related_notes: dict
    read_evidence: list[dict]
    bound: bool
    plan_id: str
    progress: dict
    pending: dict | None
    outcome: dict


@dataclass
class Context:
    # A live controller exists only while a user is allowed to execute model steps.
    controller: ModelLoop | None = None
    durable: bool = False


def _progress(c):
    r = c.rt
    meter = r.meter
    # Accumulate only attempts already recorded at completed graph boundaries.
    usage = dict(calls=meter["calls"].copy(), sends=meter["sends"],
                 previous=meter["previous"] + monotonic() - meter["start"])
    return dict(usage=usage, steps=r.steps, goals=dict(r.goals), admitted=[dict(key) for key in r.admitted],
                scope=r.scope, focus=c.focus, previous=r.previous, organization=r.organization, choices=c.choices,
                batch=asdict(c.batch) if c.batch else None, pending_edit=c.pending, note_refs=c.note_refs,
                decisions=r.decisions.copy(), tools=r.tools.copy(), control=r.control.copy(),
                task=r.task, edit=r.edit_target.model_dump() if r.edit_target else None,
                termination=r.termination, org_trace=r.org_trace)


def _restore(c, data):
    r = c.rt
    if not data:
        return
    r.meter.update(data.get("usage", {}))
    r.steps, r.goals = data["steps"], dict(data["goals"])
    scope = tuple(map(tuple, data["scope"]))
    if data.get("focus") and (r.scope != scope or len(scope) != 1):
        if c.bind_focus(data["focus"]) or r.scope != scope:
            raise KnowledgeError("CHAT_CONTINUE_SCOPE", "本轮资料范围已变化。", 409)
    elif data.get("focus"):
        # The previous attempt may already have persisted a single-source proposal.
        c.focus, c.project_turn, r.browse = tuple(data["focus"]), None, False
        if getattr(r, "reading_source", None) != scope[0]:
            r.reading_note = None
    r.scope = scope
    r.admitted = {step_key(item) for item in data["admitted"]}
    if previous := data["previous"]:
        r.previous = previous[0], tuple(map(tuple, previous[1]))
    r.organization, r.org_trace = data["organization"], data["org_trace"]
    r.task, r.termination = data["task"], data["termination"]
    r.edit_target = Target.model_validate(data["edit"]) if data["edit"] else None
    r.decisions[:], r.tools[:], r.control[:] = data["decisions"], data["tools"], data["control"]
    c.pending, c.choices = data.get("pending_edit", False), data["choices"]
    if data["batch"]:
        c.batch = RequestPlan(**data["batch"])
    if data["note_refs"] is not None:
        c.note_refs = list(map(tuple, data["note_refs"]))


def _inputs(state, c):
    if not state.get("plan_id"):
        return state
    # Current operations and revisions, never a stale executable plan.
    return {**state, "plan": get_plan(c.rt.service, c.rt.actor, state["plan_id"])}


def _gate(result, r):
    if result["status"] == "edit_preview":
        return dict(kind="edit", ref=result["proposal"]["digest"])
    if result.get("project_proposal"):
        return dict(kind="project_approval", ref=r.turn_id)
    if result.get("after_project") == "batch":
        return dict(kind="project", ref=result["project_run"]["id"])
    if result.get("prepare_sources"):
        return dict(kind="project", ref=r.turn_id)
    if result.get("batch_sources"):
        return dict(kind="batch", ref=r.turn_id)
    if result["status"] == "organization" and r.organization and r.organization.get("plan_id") == r.turn_id:
        plan = get_plan(r.service, r.actor, r.organization["plan_id"])
        from .workbench_organization import needs_classification
        if needs_classification(plan):
            return dict(kind="classification", ref=plan["plan_id"])


def _record(ctx, delta):
    c = ctx.controller
    r = c.rt
    if plan := delta.pop("plan", None):
        delta["plan_id"] = plan["plan_id"]
    if not ctx.durable:
        return delta
    delta["progress"] = _progress(c)
    if "outcome" in delta:
        # Keep the full terminal answer in the turn row until the HTTP projection
        # has committed. Only a small receipt crosses the graph boundary.
        result = delta.pop("outcome")
        pending = _gate(result, r)
        r.guard()
        with r.store.engine.begin() as db:
            changed = db.execute(update(turns).where(
                turns.c.turn_id == r.turn_id, turns.c.execution_id == r.execution_id,
                turns.c.status == ACTIVE,
            ).values(agent=turns.c.agent.concat({"output": result, "waiting": pending["kind"] if pending else None})))
            if not changed.rowcount:
                raise ExecutionEnded
        if pending:
            delta["pending"] = pending
        else:
            delta["outcome"] = {"status": result["status"]}
    return delta


def decide(state: AgentState, runtime: Runtime[Context]):
    if pending := state.get("pending"):
        # No IO before interrupt: LangGraph restarts this node on Command(resume).
        # Only authenticated handlers supply a verified business receipt.
        event = interrupt(pending)
        if event["kind"] != pending["kind"] or event["ref"] != pending["ref"]:
            raise KnowledgeError("CHAT_TASK_CONFLICT", "确认与原任务不符。", 409)
        if pending["kind"] == "project_approval" and event.get("project"):
            return {"pending": dict(kind="project", ref=event["project"])}
        if pending["kind"] == "project" and event.get("batch"):
            return {"pending": dict(kind="batch", ref=event["batch"])}
        if pending["kind"] == "batch" and event.get("jobs"):
            return {"pending": dict(kind="jobs", ref=event["ref"], jobs=event["jobs"])}
        return {"pending": None, "outcome": event}
    ctx = runtime.context
    return _record(ctx, ctx.controller.decide(_inputs(state, ctx.controller)))


def run(state: AgentState, runtime: Runtime[Context]):
    ctx = runtime.context
    # Tool workflows own their persistence. LangGraph 1.3 also propagates
    # sync durability to nested graphs with no saver; isolate their config.
    with set_config_context({}) as tools:
        delta = tools.run(ctx.controller.run, _inputs(state, ctx.controller))
    return _record(ctx, delta)


def _route(s):
    if "outcome" in s:
        return END
    return "decide" if s.get("pending") else "run"


def _build(saver):
    graph = StateGraph(AgentState, context_schema=Context)
    graph.add_node("decide", decide)
    graph.add_node("run", run)
    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", _route, [END, "decide", "run"])
    graph.add_conditional_edges("run", lambda s: END if "outcome" in s else "decide", [END, "decide"])
    return graph.compile(checkpointer=saver)


@contextmanager
def task_graph(engine, turn_id):
    # One owner turn, one graph thread across retry attempts. Never hold a
    # connection while awaiting approval or a background job.
    key = "workbench:" + turn_id
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        raw = db.connection.driver_connection
        with raw.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (key,))
            if not cur.fetchone()[0]:
                raise KnowledgeError("CHAT_THREAD_BUSY", "这项任务正在执行，请稍后核对。", 409)
            try:
                yield _build(PostgresSaver(raw)), {"configurable": {"thread_id": key}}
            finally:
                cur.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))


def _durable(c):
    r = c.rt
    if not isinstance(r.store, ChatStore):
        return False
    if r.recovering or r.project_turn or r.goals or c.binding or r.edit_target:
        return True
    # Use the same menu as the decision node, independent of prompt language.
    # Pin the first choice before running a potential write or a joint read.
    options = c.available({"observations": []})
    return bool({"plan_organization", "prepare_generation", "propose_note_edit"} & options.keys()
                or c.offers_compound_read(options))


def invoke_model(c):
    r = c.rt
    initial = {"observations": []}
    if r.binding.get("resume"):
        r.control.append({"action": "rebind_saved", "selected_by": "runtime"})
        initial["observations"].append({"action": "prepare_generation", "status": "saved"})
    config = {"recursion_limit": 2 * r.limit + 2}
    if not _durable(c):
        return _build(False).invoke(initial, config, context=Context(c))["outcome"]

    with task_graph(r.store.engine, r.turn_id) as (graph, thread):
        config.update(thread)
        r.guard()
        if r.recovering:
            saved = graph.get_state(config)
            if not saved.values:
                raise KnowledgeError("CHAT_CONTINUE_MISSING", "缺少本轮恢复记录。", 409)
            _restore(c, saved.values.get("progress"))
            r.guard()
            if r.scope:
                check_current_source(r.service, r.actor, r.scope)
            if c.note_refs and saved.next and not saved.interrupts:
                for note_id, revision in c.note_refs:
                    if r.notes.read_note(note_id, actor=r.actor)["revision_id"] != revision:
                        raise KnowledgeError("NOTE_VERSION_CONFLICT", "笔记已更新，请重新打开。", 409)
            initial = None
        else:
            # No credential or provider instance is serialised. Fresh grants
            # are required even when the very same request is recovered.
            spec = dict(followup=r.followup, browse=r.browse, preset=r.preset, folder=r.folder,
                        following=r.following, expected_plan=r.expected_plan,
                        reading_source=getattr(r, "reading_source", None),
                        reading_note=r.reading_note.model_dump() if r.reading_note else None,
                        binding=r.binding, edit=r.edit_target.model_dump() if r.edit_target else None,
                        project_intent=c.project_turn.intent if c.project_turn else None)
            if c.project_turn and c.project_turn.batch_refs is not None:
                spec["batch_refs"] = c.project_turn.batch_refs
                spec["prepare_refs"] = c.project_turn.prepare_refs
                spec["scope_notice"] = c.project_turn.scope_notice
            with r.store.engine.begin() as db:
                changed = db.execute(update(turns).where(
                    turns.c.turn_id == r.turn_id, turns.c.execution_id == r.execution_id,
                    turns.c.status == ACTIVE).values(agent={"spec": spec}))
                if not changed.rowcount:
                    raise ExecutionEnded
        if initial is not None or (saved.next and not saved.interrupts):
            graph.invoke(initial, config, context=Context(c, True), durability="sync")
        r.guard()
        with r.store.engine.connect() as db:
            staged = db.scalar(select(turns.c.agent).where(turns.c.turn_id == r.turn_id))
        result = staged["output"]
        if c.focus and result["status"] in {"edit_preview", "generation_ready", "index_ready"}:
            # Only a proposal needs a persistent single-source binding. Ordinary QA
            # keeps the project snapshot so the next turn can refer back to it.
            r.checkpoint(None, r.scope)
        return result


def complete_pending(engine, turn_id, kind, ref, **receipt):
    """Complete an actual interrupt from a trusted service, never raw client JSON."""
    with engine.connect() as db:
        tracked = db.scalar(select(turns.c.agent).where(turns.c.turn_id == turn_id))
    if not tracked or tracked.get("waiting") != ("batch" if kind == "jobs" else kind):
        return
    with task_graph(engine, turn_id) as (graph, config):
        state = graph.get_state(config)
        pending = state.values.get("pending")
        if not pending or pending["kind"] != kind:
            return  # already applied
        if pending["ref"] != ref:
            raise KnowledgeError("CHAT_TASK_CONFLICT", "确认与原任务不符。", 409)
        event = dict(kind=kind, ref=ref, **receipt)
        graph.invoke(Command(resume=event), config, context=Context(), durability="sync")
