"""One workbench turn. Routing never takes a path, plan identifier or write decision from a model."""
from time import monotonic
import re
from typing import TypedDict

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import SourceFile
from .workbench_agent_context import TurnContext
from .workbench_agent_plan import (
    RequestPlan, ReadChoice, ReadDecision, parse_request, read_action, _NEXT, _NUMBER, _POSITION, _number,
)
from .workbench_chat_edit import build_edit_graph, check_current_source, _headings, note_source
from .workbench_reading import associated_notes
from .workbench_chat_evidence import SOURCE_KEYS, matching_source_ids
from .workbench_chat_graph import GENERATE_NOTE, PAGE_REQUEST, LOOKUP, SYNTHESIS, build_graph
from .workbench_organization import Command, get_plan, run_command

MAX_ACTIONS = 3  # Business actions only. Binding a scope is not an extra model decision.
# Match a reference to a plan or completed move, not words in a topic such
# as “移动学习计划” or the unrelated note command “整理成笔记”.
_PLAN_REF = re.compile(
    rf"整理计划|原计划|第{_NUMBER}项|(?:归位|归档|移动|整理)(?:好|过|成功)?的"
    r"|(?:刚才|刚刚|刚|上次|本次|已)(?:归位|归档|移动|整理(?!成))"
)


class RoutingState(TypedDict, total=False):
    """Local/limited routing uses no model-loop action or observation list."""
    prepare_generation: bool
    request: RequestPlan
    plan: dict
    question: str
    next_tool: str
    outcome: dict
    read_action: str
    selected_page: int
    selected_by: str
    observation: str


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


def _source_paths(service, scope):
    with service.engine.connect() as db:
        return tuple(db.scalars(select(SourceFile.relative_path).where(
            SourceFile.file_id.in_([s[0] for s in scope]), SourceFile.withdrawn_at.is_(None))))


class Runtime:
    """Keep service objects and credentials outside graph state and model input."""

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
        self.recovering = False
        self.project_turn = None
        self.steps = 0
        self.decisions = []
        self.semantic = True
        self.admitted = set()
        self.binding = (handle.get("result") or {}).get("task") or {}
        self.limit = MAX_ACTIONS
        self.control = []
        self.goals = {}
        self.termination = None
        self.context = None

    def turn_context(self):
        """Take one scoped snapshot for both the decision and the answering model."""
        if self.context is None or self.context.scope != self.scope:
            rows = (self.store.model_history(self.actor, self.thread_id, self.turn_id, self.scope)
                    if self.followup and self.scope else [])
            self.context = TurnContext.build(self.scope, rows, self.original)
        return self.context

    def checkpoint(self, info, scope=()):
        self.store.bind_context(self.actor, self.turn_id, self.execution_id, info, scope)
        self.organization = info

    def choose_read(self, question, actions):
        """One bounded interpretation. No source bodies or identifiers leave the runtime."""
        self.guard()
        self.stage("resolving")
        start = monotonic()
        usage = "unknown"
        try:
            data, usage = self.model.invoke("choose_read", {
                "question": question, "available_actions": [*actions, "clarify"],
            }, guard=self.guard)
            choice = ReadDecision.model_validate(data).action
            return choice if choice in actions else "clarify"
        except ValidationError:
            return "clarify"
        finally:
            self.observe("choose_read", monotonic() - start, usage)

    def interpret(self, request, question):
        """Only ambiguous reads reach a model. A model can never upgrade preview to move."""
        text = "".join(question.split())
        if (not self.semantic or not self.allow_cloud or not self.model or request.action != "chat"
                or GENERATE_NOTE.fullmatch(text) or PAGE_REQUEST.fullmatch(text)
                or re.search(r"仅本地|不联网|离线|不外发|不要上传|不上传|不用模型|不调用|执行|共享|生成|修改|删除|保存|移动", text)
                or request.position is not None):
            return None
        if (not self.scope and not self.browse and self.actor.is_owner and
                re.search(r"收件箱|待整理区|00_inbox", text, re.I)):
            choice = self.choose_read(question, ["inventory", "preview"])
            if choice == "inventory":
                return dict(next_tool="find_items", request=RequestPlan("inventory"), selected_by="model")
            if choice == "preview":
                # Allow a local preview only. The model's output cannot authorize egress or writes.
                return dict(next_tool="organize_files", request=RequestPlan("preview", "仅本地预览整理收件箱"),
                            selected_by="model")
            return stop("CHAT_PLAN_SCOPE")
        if self.scope and not self.browse:
            page = re.search(r"第?(\d{1,7})页", text)
            if LOOKUP.fullmatch(text.rstrip("。！!")) and not SYNTHESIS.search(text):
                return None
            if not (page or re.search(r"大意|简述|概览|概况|梗概|讲了|讲啥|说了|大概|各自|分别|重点|主要|要点|总结|笔记", text)):
                return None
            actions = ["search", "summarize"]
            if len(self.scope) == 1 and page:
                actions.append("read")
            if len(self.scope) == 1 and "笔记" in text:
                actions.append("notes")
            choice = self.choose_read(question, actions)
            if choice == "clarify":
                return stop("CHAT_PLAN_SCOPE")
            if choice == "notes":
                return dict(next_tool="find_items", request=RequestPlan("notes"), selected_by="model")
            return dict(next_tool="ask", read_action=choice, selected_by="model",
                        **({"selected_page": int(page[1])} if choice == "read" else {}))
        if self.followup and self.actor.is_owner and not self.browse and re.search(
                r"它们|这批|那批|每一份|各自|这几|刚才|刚刚|上一批|上批|那些|刚归|刚放|刚搬|剩下", text):
            self.previous = self.store.last_plan(self.actor, self.thread_id)
            if not self.previous:
                return None
            if self.expected_plan is not None and self.expected_plan != self.previous[0]:
                return stop("CHAT_PLAN_CHANGED")
            if self.focus_changed():
                return stop("CHAT_PLAN_SCOPE")
            actions = ["search", "summarize"]
            if not re.search("原文|引文|引用|文中|内容|资料里|课件里|书中", text):
                actions.append("status")
            choice = self.choose_read(question, actions)
            if choice == "clarify":
                return stop("CHAT_PLAN_SCOPE")
            action = "status" if choice == "status" else "refer"
            return dict(next_tool="get_organization_plan", request=RequestPlan(action, after=question),
                        read_action=choice, selected_by="model")
        return None

    def focus_changed(self):
        last = self.store.last_focus(self.actor, self.thread_id, self.turn_id)
        # Even a narrower focus must not silently expand back to the prior batch.
        return bool(last and set(last) != set(self.previous[1]))

    def decide(self, state):
        if "outcome" in state:
            return {"next_tool": ""}
        if state.get("observation") == "plan":
            self.guard()
            start = monotonic()
            bound = self.select_sources(state)
            result = bound.get("outcome", {}).get("status", "ok")
            self.tools.append(dict(action="select_sources", selected_by="runtime", result=result,
                                   seconds=round(monotonic() - start, 4)))
            if state["read_action"] == "find":
                self.decisions.append(dict(action="find_items", selected_by="runtime", result=result))
            if "outcome" in bound:
                return bound
            return {"next_tool": "ask", **bound}
        if self.task and self.task.get("reason"):
            return stop(self.task["reason"])
        if self.edit_target:
            return {"next_tool": "edit_note"}
        if state.get("prepare_generation"):
            return {"next_tool": "ask", "read_action": "generate"}
        request = parse_request(state["question"])
        action = request.action
        if action == "note_body":
            return {"next_tool": "read_content", "request": request}
        if action in ("inventory", "notes"):
            return {"next_tool": "find_items", "request": request}
        # "刚才打开" identifies the reader, not a receipt. A fixed selection
        # outranks a previous plan unless the question names that plan or its moves.
        text = "".join(state["question"].split())
        if action == "organize" and not request.selected and self.scope and not self.browse:
            # The demonstrative must refer to the move, not "then summarize this batch".
            head = _NEXT.split(text, maxsplit=1)[0] if request.after else text
            if re.search(rf"这(?:批|些|{_NUMBER}[份个篇])", head):
                return stop("CHAT_PLAN_SCOPE")
        explicit_plan = _PLAN_REF.search(text)
        if action in ("chat", "refer", "choose") and not explicit_plan:
            opened = re.search(r"刚(?:刚|才)?打开的?|正在阅读的?", text)
            if opened and not self.following:
                return stop("CHAT_PLAN_SCOPE")
            if self.scope or self.browse:
                count = re.search(rf"(?:这|所选|选中|勾选)(?:的)?({_NUMBER})[份篇个]", text)
                if count and _number(count[1]) != len(self.scope):
                    return stop("CHAT_SELECTION_COUNT")
                if request.position is not None:
                    return stop("CHAT_PLAN_SCOPE")  # the HTTP set has no stable UI order
                if opened and GENERATE_NOTE.fullmatch(text[:opened.start()] + text[opened.end():]):
                    return {"next_tool": "ask", "read_action": "generate"}
                if (not self.browse and re.search(r"首页|第[一1]页|开头", text)
                        and re.search(r"大意|大致|概述|概括|主要内容|讲了什么|聊什么", text)
                        and not re.search(r"第[二三四五六七八九十2-9]|第\d{2}|全文|对比|比较|不要|不是", text)):
                    return {"next_tool": "ask", "read_action": "summarize"}
                if (action == "refer" or count or "分别" in text) and read_action(text) == "summarize":
                    return {"next_tool": "ask", "read_action": "summarize"}
                return self.interpret(request, state["question"]) or {"next_tool": "ask"}
            suggestion = self.interpret(request, state["question"])
            if suggestion:
                return suggestion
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
        if action in ("refer", "choose") and not explicit_plan and self.focus_changed():
            return stop("CHAT_PLAN_SCOPE")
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
        return {"request": request, "next_tool": tool, "read_action": read,
                "selected_by": "model" if self.tools and self.tools[-1]["action"] == "route" else "runtime"}

    def linked_notes(self):
        with Session(self.service.engine) as session:
            return associated_notes(session, self.actor, *self.scope[0])

    def read_content(self, state):
        if self.browse or len(self.scope) != 1:
            return stop("CHAT_CONTINUE_SCOPE")
        rows = self.linked_notes()
        if len(rows) != 1:
            return stop("CHAT_CONTINUE_AMBIGUOUS" if rows else "CHAT_CONTINUE_MISSING")
        note = self.notes.read_note(rows[0]["note_id"], actor=self.actor)
        if note["revision_id"] != rows[0]["revision_id"] or note_source(note) != self.scope[0]:
            return stop("NOTE_VERSION_CONFLICT")
        text = note["markdown"]
        pos = state["request"].position
        if pos is not None:
            sections = [h for h in _headings(text) if h["level"] == 2
                        and h["title"] not in {"快速导航", "原文处理说明"}]
            if not 1 <= pos <= len(sections):
                return stop("CHAT_EDIT_SECTION")
            section = sections[pos-1]
            text = "".join(text.splitlines(keepends=True)[section["line_start"] - 1:section["line_end"]])
        return {"outcome": {"status": "found", "note_content": {
            **dict(zip(SOURCE_KEYS, self.scope[0])), "note_id": note["note_id"],
            "note_revision_id": note["revision_id"], "title": note["title"], "version": note["version"],
            "text": text[:10000], "truncated": len(text) > 10000}}}

    def find_items(self, state):
        if state["request"].action == "notes":
            if self.browse or len(self.scope) != 1:
                return stop("CHAT_CONTINUE_SCOPE")
            rows = self.linked_notes()
            entries = [{**dict(zip(SOURCE_KEYS, self.scope[0])), "title": row["title"],
                        "note_id": row["note_id"], "note_revision_id": row["revision_id"],
                        "kind": "MARKDOWN", "relative_path": row["title"]} for row in rows]
            return {"outcome": {"status": "found" if entries else "no_matches",
                                "items": {"entries": entries, "has_more": len(rows) == 100}}}
        # The inbox includes unparsed files. Listing them grants no read or move capability.
        if not self.actor.is_owner:
            return {"outcome": {"status": "forbidden", "reason": "OWNER_REQUIRED"}}
        if self.browse or (self.scope and not self.following):
            return stop("CHAT_PLAN_SCOPE")
        location = state["request"].command
        current = bool(getattr(self, "project", None)) or re.search("当前|这个", location)
        prefix = self.folder if current else ("sources" if location.casefold() == "sources" else "00_inbox")
        if not prefix:
            return stop("CHAT_FOLDER_AMBIGUOUS")
        if current and self.following:
            paths = _source_paths(self.service, self.scope)
            if len(paths) != 1 or paths[0].rpartition("/")[0] != prefix:
                return stop("CHAT_FOLDER_AMBIGUOUS")
        rows = self.service.list_files(actor=self.actor, prefix=prefix, limit=101)
        entries = [{"file_id": row["file_id"], "relative_path": row["relative_path"],
                    "kind": "PDF" if row["relative_path"].lower().endswith(".pdf") else "MARKDOWN"}
                   for row in rows[:100]]
        return {"outcome": {"status": "found" if entries else "no_matches",
                            "items": {"entries": entries, "prefix": prefix, "has_more": len(rows) > 100}}}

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
        return {"plan": plan, "observation": "plan"}

    def organize(self, state):
        if getattr(self, "project", None):
            # Project moves are admitted only by the scoped project workflow.
            return stop("CHAT_PLAN_SCOPE")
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
            roots = {p.split("/")[0] for p in _source_paths(self.service, selected)}
            if len(roots) != 1 or not roots <= {"00_inbox", "sources"}:
                return stop("CHAT_PLAN_SCOPE")
            prefix = roots.pop()
        elif re.search("当前目录|这个目录|当前文件夹|这个文件夹", request.command):
            prefix = self.folder
            if self.following:
                paths = _source_paths(self.service, self.scope)
                if len(paths) != 1 or paths[0].rpartition("/")[0] != prefix:
                    return stop("CHAT_FOLDER_AMBIGUOUS")
            if not prefix:
                return stop("CHAT_PLAN_SCOPE")
        self.stage("organizing")
        command = Command(request_id=self.turn_id, text=request.command, prefix=prefix, plan_id=prior_id)
        # A refresh during a long plan can only look up its original durable reservation.
        plan_id = prior_id if request.action in ("execute", "reject") else self.turn_id
        self.checkpoint(dict(plan_id=plan_id, action="preview", message="正在核对整理回执。"))
        reply = run_command(self.service, self.actor, command, allow_cloud=self.allow_cloud, guard=self.guard,
                            selected=selected, positions=list(request.positions) or None,
                            expected_count=request.count, resolved_action=request.action)
        plan = reply.get("plan")
        info = dict(action=reply["action"], message=reply["message"])
        if plan:
            info["plan_id"] = plan["plan_id"]
            trace = plan.get("trace")
            if trace and plan["plan_id"] == self.turn_id:
                self.org_trace = dict(model_steps=trace["model_calls"], model_sends=trace["model_sends"],
                                      usage=trace["usage"], seconds=trace["elapsed_seconds"])
        self.checkpoint(info)
        if plan and state.get("agent_action") and reply["action"] == "execute":
            return {"plan": plan, "observation": "plan"}
        if not plan or not request.after:
            return {"outcome": {"status": "organization" if plan else "needs_clarification",
                                **({} if plan else {"reason": "CHAT_PLAN_SCOPE"})}}
        if reply["action"] != "execute":
            return stop("CHAT_PLAN_NO_MATCH")
        return {"plan": plan, "observation": "plan"}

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
        term = state.get("term") or (_term(text) if action in ("find", "summarize") else "")
        if term and (action == "find" or re.search("关于|有关|相关", text)):
            found = matching_source_ids(self.service, self.actor, refs, term)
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
        if action == "read":
            page = re.search(r"(\d+)页", text)
            if not page:
                return stop("invalid_page")
            return {"question": text, "selected_page": int(page[1])}
        return {"question": text}

    def ask(self, state):
        ref = state.get("plan") is not None
        question = state["question"]
        # Consent to embed a literal user query does not extend to a derived subtask.
        literal = not ref or (state["request"].action == "refer" and state["read_action"] == "search")
        if ref and literal:
            question = self.original
        preset = self.preset if literal else None
        if preset == "auto":
            # The model can only choose from modes admitted by the outer loop.
            preset = state.get("search_mode", "fast")
        graph = build_graph(self.service, self.actor, self.model, self.stage, self.guard, self.observe,
                            authorized_preset=preset, review_search=state.get("review_search"))
        overview = state.get("read_action") == "summarize"
        explicit = "selected_page" in state or PAGE_REQUEST.fullmatch(question)
        agent_action = state.get("agent_action")
        prepare = state.get("read_action") == "generate" or (
            not agent_action and bool(GENERATE_NOTE.fullmatch("".join(question.split()))))
        lookup = (agent_action == "find_items" if agent_action else
                  LOOKUP.fullmatch(question.rstrip("。！!")) and not SYNTHESIS.search(question))
        context = (self.turn_context() if self.followup and not (
            explicit or prepare or lookup or overview or ref) else None)
        anchor = state.get("anchor")
        history = context.answer_history(anchor) if context else []
        initial = dict(question=question, scope=self.scope, history=history,
                       followup=self.followup and not ref and not overview and state.get("selected_by") != "model",
                       browse_scope=self.browse and not ref, overview=overview, prepare_generation=prepare)
        if (history and agent_action == "search_knowledge" and preset == "enhanced"
                and self.allow_cloud and self.actor.is_owner):
            if anchor is not None:
                initial["anchors"] = context.anchors[anchor]
            elif self.preset == "enhanced" and re.search(
                    r"^\s*(?:那|那么|刚才|上述|上面|其中|它|what about\b|how about\b)|呢[？?。]?(?:$|\s)", question, re.I):
                initial["anchors"] = context.previous
        if "selected_page" in state:
            initial["selected_page"] = state["selected_page"]
        if agent_action:
            initial["agent_action"] = agent_action
        if state.get("separate_note_list"):
            initial["separate_note_list"] = True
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
        return {"outcome": answer, "coverage": final.get("coverage", [])}

    def edit(self, state):
        return {"outcome": build_edit_graph(
            self.service, self.notes, self.actor, self.model, self.stage, self.guard, self.observe,
            state["question"], self.scope, self.edit_target, self.turn_id, task=self.task, tools=self.tools,
            selected_page=state.get("selected_page"))}

    def business_action(self, state):
        """Map trusted dispatch to the public tool vocabulary; adapters share the QA graph."""
        name = state["next_tool"]
        if name == "ask":
            text = state["question"]
            if state.get("read_action") == "generate" or GENERATE_NOTE.fullmatch("".join(text.split())):
                return "prepare_generation"
            if state.get("read_action") in ("summarize", "read") or PAGE_REQUEST.fullmatch(text):
                return "read_content"
            if LOOKUP.fullmatch(text.rstrip("。！!")) and not SYNTHESIS.search(text):
                return "find_items"
            return "search_knowledge"
        if name in ("organize_files", "execute_organization"):
            return "plan_organization"
        return {"get_organization_plan": "get_task_status", "edit_note": "propose_note_edit"}.get(name, name)

    def invoke(self, question, *, prepare_generation=False):
        from langgraph.graph import END, START, StateGraph
        from .workbench_agent_loop import ModelLoop, enabled
        from .workbench_agent_execution import invoke_model

        self.original = question
        if enabled(self.model, self.actor, self.allow_cloud):
            return invoke_model(ModelLoop(self, question))

        tools = {"plan_organization": self.organize, "get_task_status": self.status,
                 "propose_note_edit": self.edit,
                 "find_items": lambda s: self.ask(s) if s["next_tool"] == "ask" else self.find_items(s),
                 "read_content": lambda s: self.ask(s) if s["next_tool"] == "ask" else self.read_content(s),
                 "search_knowledge": self.ask,
                 "prepare_generation": self.ask}

        def run(state):
            self.guard()
            if self.steps >= MAX_ACTIONS:
                return stop("CHAT_RUNTIME_LIMIT")
            name = state["next_tool"]
            action = self.business_action(state)
            signature = (action, tuple(self.scope), state.get("question"), state.get("selected_page"))
            if signature in self.admitted or action not in tools:
                return stop("CHAT_RUNTIME_LIMIT")
            self.admitted.add(signature)
            if state.get("selected_by") == "model" and action in ("prepare_generation", "propose_note_edit",
                                                                  "plan_organization"):
                if action != "plan_organization" or state["request"].action != "preview":
                    return stop("CHAT_PLAN_UNCERTAIN")
            self.steps += 1
            start = monotonic()
            decision = dict(action=action, selected_by=state.get("selected_by", "runtime"), result="failed")
            self.decisions.append(decision)
            entry = dict(decision, action=name)
            if name not in ("ask", "edit_note"):
                self.tools.append(entry)  # Child workflows record their own steps.
            try:
                delta = tools[action](state)
                entry["result"] = delta.get("outcome", {}).get("status", "ok")
                if name == "organize_files" and self.organization and self.organization["action"] == "execute":
                    entry["result"] = "execute"
                if name == "ask" and any(t["action"] == "read_source_page" for t in self.tools):
                    decision["action"] = "read_content"
                return delta
            finally:
                entry["seconds"] = round(monotonic() - start, 4)
                decision.update(result=entry["result"], seconds=entry["seconds"])

        graph = StateGraph(RoutingState)
        graph.add_node("decide", self.decide)
        graph.add_node("run", run)
        graph.add_edge(START, "decide")
        for node, following in (("decide", "run"), ("run", "decide")):
            graph.add_conditional_edges(node, lambda s, dest=following: END if "outcome" in s else dest)
        return graph.compile().invoke(
            {"question": question, "prepare_generation": prepare_generation},
            config={"recursion_limit": 2 * self.limit + 2},
        )["outcome"]
