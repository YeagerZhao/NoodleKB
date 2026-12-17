"""One workbench turn. Routing never takes a path, plan identifier or write decision from a model."""
from time import monotonic
import re
from typing import TypedDict

from pydantic import ValidationError
from sqlalchemy import select

from .models import SourceFile
from .workbench_agent_plan import RequestPlan, ReadChoice, parse_request, read_action, _POSITION, _number
from .workbench_chat_edit import build_edit_graph, check_current_source
from .workbench_chat_evidence import SOURCE_KEYS, lookup_in_scope
from .workbench_chat_graph import build_graph
from .workbench_organization import Command, get_plan, run_command

MAX_ACTIONS = 3  # plan/receipt, scope selection, a single child workflow


class State(TypedDict, total=False):
    request: RequestPlan
    plan: dict
    question: str
    next_tool: str
    outcome: dict
    read_action: str


def stop(reason):
    return {"outcome": {"status": "needs_clarification", "reason": reason}}


def _status_text(item):
    op = item.get("operation") or {}
    if op.get("state") == "COMPLETED":
        return "已归位至 " + item["to_path"]
    if op:
        return {"CONFLICT": "移动时发生冲突，未完成。", "NEEDS_REVIEW": "操作中断，请先核对原件。",
                "PREPARED": "已受理，尚未确认完成。"}.get(op["state"], "请核对操作回执。")
    if item["status"] == "ready":
        return "已核对目标，但尚未执行移动。"
    return item["reason"]


def _summary(plan, position):
    items = plan["items"]
    if position is not None:
        if not 1 <= position <= len(items):
            return None
        item = items[position - 1]
        return f"第 {position} 项 {item['from_path']} · {_status_text(item)}"
    done = sum(i.get("operation", {}).get("state") == "COMPLETED" for i in items)
    return f"本批共 {len(items)} 份，已归位 {done} 份，未完成 {len(items) - done} 份。" + (
        "这份计划已取消。" if plan["rejected"] else "")


def _term(text):
    term = re.sub(r"^(?:请|帮我|给我|请帮我|再|找出|找到|找一下|查找|搜索|列出|筛选|看看|介绍|总结|概括|分别|一下|"
                  r"刚才|刚刚|其中|里面|本次|这批|那批|已|归档|整理|移动|归位|的|有关|关于|包含|提到|这[几些两]份?)+", "", text)
    return re.sub(r"(?:相关|的|论文|课件|资料|文档|文件|讲义|主要内容|有哪些|[。？?])+$", "", term).strip()


def _selected_prefix(service, scope):
    with service.engine.connect() as db:
        roots = {p.split("/")[0] for p in db.scalars(select(SourceFile.relative_path).where(
            SourceFile.file_id.in_([s[0] for s in scope])))}
    return roots.pop() if len(roots) == 1 and roots <= {"00_inbox", "sources"} else None


class Runtime:
    """Per-invocation resources stay outside model input and graph checkpoints."""

    def __init__(self, service, actor, store, handle, execution_id, scope, model, stage, guard, observe,
                 *, notes, edit_target, task, tools, followup, browse, preset, folder, following, allow_cloud,
                 expected_plan):
        self.service, self.actor, self.store = service, actor, store
        self.turn_id, self.thread_id = handle["turn_id"], handle["thread_id"]
        self.execution_id, self.scope = execution_id, scope
        self.model, self.stage, self.guard, self.observe = model, stage, guard, observe
        self.notes, self.edit_target, self.task, self.tools = notes, edit_target, task, tools
        self.followup, self.browse, self.preset = followup, browse, preset
        self.folder, self.following, self.allow_cloud = folder, following, allow_cloud
        self.organization = self.org_trace = None
        self.previous = None
        self.expected_plan = expected_plan
        self.steps = 0

    def checkpoint(self, info, scope=()):
        self.store.bind_context(self.actor, self.turn_id, self.execution_id, info, scope)
        self.organization = info

    def decide(self, state):
        if self.task and self.task.get("reason"):
            return stop(self.task["reason"])
        if self.edit_target:
            return {"next_tool": "edit_note"}
        request = parse_request(state["question"])
        action = request.action
        implicit = (action == "chat" and self.followup and not self.scope and not self.browse
                    and re.search(r"它|这份|这篇|这几份|刚才|其中|该文", state["question"]))
        if action == "chat" and not implicit:
            return {"next_tool": "ask"}
        if action == "uncertain":
            return stop("CHAT_PLAN_UNCERTAIN")
        if action == "clarify":
            return stop("CHAT_PLAN_SCOPE")
        if self.followup:
            self.previous = self.store.last_plan(self.actor, self.thread_id)
        if implicit:
            if not self.previous or not self.previous[1]:
                return {"next_tool": "ask"}
            request = RequestPlan("refer", after=state["question"])
            action = request.action
        if action in ("status", "choose", "refer", "continue", "reject", "execute", "assign"):
            if self.expected_plan is not None and self.expected_plan != (self.previous[0] if self.previous else ""):
                return stop("CHAT_PLAN_CHANGED")
        if action in ("refer", "choose", "status") and not self.previous:
            if self.scope and action != "status":
                return {"next_tool": "ask"}
            return stop("CHAT_PLAN_MISSING")
        if not self.actor.is_owner:
            return {"outcome": {"status": "forbidden", "reason": "OWNER_REQUIRED"}}
        if action in ("execute", "continue", "assign", "reject") and not self.previous:
            return stop("CHAT_PLAN_MISSING")
        read = read_action(request.after)
        if action == "choose":
            if not self.allow_cloud or not self.model:
                return stop("CHAT_PLAN_SCOPE")
            self.stage("resolving")
            start = monotonic()
            data, usage = self.model.invoke("plan_route", {"question": state["question"]}, guard=self.guard)
            self.observe("plan_route", monotonic() - start, usage)
            try:
                choice = ReadChoice.model_validate(data)
            except ValidationError:
                return stop("CHAT_PLAN_SCOPE")
            if choice.action == "clarify" or choice.position != request.position:
                return stop("CHAT_PLAN_SCOPE")
            request = RequestPlan("status" if choice.action == "status" else "refer",
                                  after=request.after, position=request.position)
            self.tools.append(dict(action="route", selected_by="model", result=choice.action,
                                   seconds=round(monotonic() - start, 4)))
            action = request.action
            read = choice.action
        if action in ("status", "refer"):
            tool = "get_organization_plan"
        elif action == "execute":
            tool = "execute_organization"
        else:
            tool = "organize_files"
        return {"request": request, "next_tool": tool, "read_action": read}

    def status(self, state):
        self.stage("checking_plan")
        request = state["request"]
        plan = get_plan(self.service, self.actor, self.previous[0])
        message = _summary(plan, request.position)
        if message is None:
            return stop("CHAT_PLAN_POSITION")
        info = dict(action="status", plan_id=plan["plan_id"], message=message)
        if request.position:
            info["position"] = request.position
        # A status question must not discard the previous narrowed result set.
        if self.previous[1]:
            info["selected"] = True
        self.checkpoint(info, self.previous[1])
        if request.action == "status":
            return {"outcome": {"status": "organization"}}
        return {"plan": plan, "next_tool": "select_sources"}

    def organize(self, state):
        request = state["request"]
        existing = request.action in ("execute", "assign", "reject", "continue")
        prior_id = self.previous[0] if existing else None
        selected = None
        prefix = None
        if request.selected:
            if not self.scope or self.browse or self.following:
                return stop("CHAT_PLAN_SCOPE")
            if request.count is not None and request.count != len(self.scope):
                return stop("CHAT_SELECTION_COUNT")
            selected = self.scope
            prefix = _selected_prefix(self.service, selected)
            if not prefix:
                return stop("CHAT_PLAN_SCOPE")
        elif re.search("当前目录|这个目录|当前文件夹|这个文件夹", request.command):
            prefix = self.folder
            if not prefix:
                return stop("CHAT_PLAN_SCOPE")
        self.stage("organizing")
        command = Command(request_id=self.turn_id, text=request.command, prefix=prefix, plan_id=prior_id)
        # A refresh during a long plan can only look up its original durable reservation.
        plan_id = prior_id if request.action in ("execute", "reject") else self.turn_id
        self.checkpoint(dict(plan_id=plan_id, action="preview", message="正在核对整理回执。"))
        reply = run_command(self.service, self.actor, command, allow_cloud=self.allow_cloud, guard=self.guard,
                            selected=selected, positions=list(request.positions) or None)
        plan = reply.get("plan")
        info = dict(action=reply["action"], message=reply["message"])
        if plan:
            info["plan_id"] = plan["plan_id"]
            trace = plan.get("trace")
            if trace and plan["plan_id"] == self.turn_id:
                self.org_trace = dict(model_steps=trace["model_calls"], model_sends=trace["model_sends"],
                                      usage=trace["usage"], seconds=trace["elapsed_seconds"])
        self.checkpoint(info)
        if not plan or not request.after:
            return {"outcome": {"status": "organization" if plan else "needs_clarification",
                                **({} if plan else {"reason": "CHAT_PLAN_SCOPE"})}}
        if reply["action"] != "execute":
            return stop("CHAT_PLAN_NO_MATCH")
        return {"plan": plan, "next_tool": "select_sources"}

    def select_sources(self, state):
        """Restrict the next tool to successful operations from this exact plan."""
        self.stage("selecting_sources")
        request = state["request"]
        text = request.after
        action = state["read_action"]
        plan = state["plan"]
        rows = plan["items"]
        previous = self.previous[1] if request.action == "refer" else ()
        # Positions in an explicit plan always address original slots, not the
        # shorter list of successful or readable items.
        match = _POSITION.search(text)
        index = _number(match[1]) if match else None
        if previous and not re.search("第.+项|原计划|这批|归档|归位|已整理", text):
            by_file = {i["file_id"]: i for i in rows}
            rows = [by_file[s[0]] for s in previous if s[0] in by_file]
        if re.search("PDF", text, re.I) and "项" not in text:
            rows = [i for i in rows if i["from_path"].lower().endswith(".pdf")]
        if index is not None:
            if not 1 <= index <= len(rows):
                return stop("CHAT_PLAN_POSITION")
            rows = [rows[index - 1]]
        rows = [item for item in rows if item.get("operation", {}).get("state") == "COMPLETED"
                and item["view_id"] and item["revision_id"]]
        if "论文" in text:
            rows = [i for i in rows if re.search(r"/papers/|论文", i["to_path"], re.I)]
        if request.action == "refer" and (self.browse or self.scope) and not self.following:
            rows = [i for i in rows if tuple(i[k] for k in SOURCE_KEYS) in self.scope]
        if not rows:
            return stop("CHAT_PLAN_NO_MATCH")
        refs = tuple(tuple(i[k] for k in SOURCE_KEYS) for i in rows)
        check_current_source(self.service, self.actor, refs)
        term = _term(text) if action in ("find", "summarize") else ""
        if term and (action == "find" or re.search("关于|有关|相关", text)):
            matches = lookup_in_scope(self.service, self.actor, refs, term, "sources")
            found = {hit["file_id"] for hit in matches}
            rows = [i for i in rows if i["file_id"] in found or term.casefold() in i["to_path"].casefold()]
            refs = tuple(tuple(i[k] for k in SOURCE_KEYS) for i in rows)
            if not refs:
                return stop("CHAT_PLAN_NO_MATCH")
        info = dict(self.organization, selected=True)
        if request.action == "refer":
            names = [i["to_path"].split("/")[-1] for i in rows]
            info["message"] = "本轮依据 · " + (names[0] if len(names) == 1 else f"已归位的 {len(rows)} 份资料")
        self.scope = refs
        self.checkpoint(info, refs)
        if action == "find":
            info["message"] = f"本次匹配 {len(rows)} 份已归位资料。\n" + "\n".join(
                f"{n}. {item['to_path']}" for n, item in enumerate(rows, 1))
            self.organization = info
            return {"outcome": {"status": "organization"}}
        if action == "generate":
            if len(refs) != 1:
                return stop("select_generation_pdf")
            text = "生成笔记"
        if action == "read":
            text = "打开第" + re.search(r"(\d+)页", text)[1] + "页"
        return {"question": text, "next_tool": "ask"}

    def ask(self, state):
        history = self.store.model_history(self.actor, self.thread_id, self.turn_id, self.scope)
        ref = state.get("plan") is not None
        question = state["question"]
        # Consent to embed a literal user query does not extend to a derived subtask.
        literal = not ref or (state["request"].action == "refer" and state["read_action"] == "search")
        if ref and literal:
            question = self.original
        graph = build_graph(self.service, self.actor, self.model, self.stage, self.guard, self.observe,
                            authorized_preset=self.preset if literal else None)
        initial = dict(question=question, scope=self.scope, history=history,
                       followup=self.followup and not ref, browse_scope=self.browse and not ref,
                       overview=ref and state["read_action"] == "summarize")
        final = {}
        start = monotonic()
        names = {"resolve": "route", "search": "search_knowledge", "read": "read_source_page"}
        for updates in graph.stream(initial, config={"recursion_limit": 12}, stream_mode="updates"):
            for node, update in updates.items():
                final.update(update)
                outcome = update.get("outcome", {})
                label = names.get(node, node)
                if outcome.get("status") == "generation_ready":
                    label = "generate_note"
                elif initial["overview"] and node == "search":
                    label = "read_sources"
                self.tools.append(dict(action=label, selected_by="runtime",
                                       result=outcome.get("status", "ok"), seconds=round(monotonic() - start, 4)))
                start = monotonic()
        answer = final["outcome"]
        if "retrieval" in final:
            answer["retrieval"] = final["retrieval"]
        return {"outcome": answer}

    def edit(self, state):
        return {"outcome": build_edit_graph(
            self.service, self.notes, self.actor, self.model, self.stage, self.guard, self.observe,
            state["question"], self.scope, self.edit_target, self.turn_id, task=self.task, tools=self.tools)}

    def invoke(self, question):
        from langgraph.graph import END, START, StateGraph

        self.original = question
        tools = {"organize_files": self.organize, "execute_organization": self.organize,
                 "get_organization_plan": self.status, "select_sources": self.select_sources,
                 "ask": self.ask, "edit_note": self.edit}

        def run(state):
            self.guard()
            if self.steps >= MAX_ACTIONS:
                return stop("CHAT_RUNTIME_LIMIT")
            self.steps += 1
            name = state["next_tool"]
            if name in ("ask", "edit_note"):
                return tools[name](state)  # Child workflows record their own steps.
            start = monotonic()
            entry = dict(action=name, selected_by="runtime", result="failed")
            self.tools.append(entry)
            try:
                delta = tools[name](state)
                entry["result"] = delta.get("outcome", {}).get("status", "ok")
                if name == "organize_files" and self.organization and self.organization["action"] == "execute":
                    entry["result"] = "execute"
                return delta
            finally:
                entry["seconds"] = round(monotonic() - start, 4)

        graph = StateGraph(State)
        graph.add_node("decide", self.decide)
        graph.add_node("run", run)
        graph.add_edge(START, "decide")
        for node in ("decide", "run"):
            graph.add_conditional_edges(node, lambda s: END if "outcome" in s else "run")
        return graph.compile().invoke({"question": question}, config={"recursion_limit": 7})["outcome"]
