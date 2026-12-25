"""One workbench turn. Routing never takes a path, plan identifier or write decision from a model."""
from time import monotonic
import re
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import SourceFile
from .workbench_agent_context import TurnContext
from .workbench_agent_plan import _NUMBER, _POSITION, _number
from .workbench_chat_edit import build_edit_graph, check_current_source, _headings, note_source
from .workbench_reading import associated_notes
from .workbench_chat_evidence import SOURCE_KEYS, matching_source_ids
from .workbench_chat_graph import build_graph
from .workbench_organization import Command, get_plan, run_command

# Match a reference to a plan or completed move, not words in a topic such
# as “移动学习计划” or the unrelated note command “整理成笔记”.
_PLAN_REF = re.compile(
    rf"整理计划|原计划|第{_NUMBER}项|(?:归位|归档|移动|整理)(?:好|过|成功)?的"
    r"|(?:刚才|刚刚|刚|上次|本次|已)(?:归位|归档|移动|整理(?!成))"
)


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
        self.reading_note = None
        self.followup, self.browse, self.preset = followup, browse, preset
        self.folder, self.following, self.allow_cloud = folder, following, allow_cloud
        self.organization = self.org_trace = None
        self.previous = None
        self.expected_plan = expected_plan
        self.recovering = False
        self.project = None
        self.project_turn = None
        self.note_status = None
        self.steps = 0
        self.decisions = []
        self.admitted = set()
        self.binding = (handle.get("result") or {}).get("task") or {}
        self.limit = 0  # ModelLoop supplies the tool budget before dispatch.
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

    def focus_changed(self):
        last = self.store.last_focus(self.actor, self.thread_id, self.turn_id)
        # Even a narrower focus must not silently expand back to the prior batch.
        return bool(last and set(last) != set(self.previous[1]))

    def linked_notes(self):
        with Session(self.service.engine) as session:
            return associated_notes(session, self.actor, *self.scope[0])

    def read_content(self, state):
        if self.browse or len(self.scope) != 1:
            return stop("CHAT_CONTINUE_SCOPE")
        rows = self.linked_notes()
        target = self.edit_target or self.reading_note
        if target:
            rows = [row for row in rows if row["note_id"] == target.note_id]
            if not rows or rows[0]["revision_id"] != target.revision_id:
                return stop("NOTE_VERSION_CONFLICT")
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
        elif target and target.section_line and state.get("compare"):
            section = next((h for h in _headings(text) if h["line_start"] == target.section_line), None)
            if not section:
                return stop("CHAT_EDIT_SECTION")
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
        explicit = "selected_page" in state
        agent_action = state["agent_action"]
        prepare = agent_action == "prepare_generation"
        lookup = agent_action == "find_items"
        context = (self.turn_context() if self.followup and not (
            explicit or prepare or lookup or overview or ref) else None)
        anchor = state.get("anchor")
        history = context.answer_history(anchor) if context else []
        initial = dict(question=question, scope=self.scope, history=history,
                       agent_action=agent_action,
                       browse_scope=self.browse and not ref, overview=overview)
        if (history and agent_action == "search_knowledge" and preset == "enhanced"
                and self.allow_cloud and self.actor.is_owner):
            if anchor is not None:
                initial["anchors"] = context.anchors[anchor]
            elif self.preset == "enhanced" and re.search(
                    r"^\s*(?:那|那么|刚才|上述|上面|其中|它|what about\b|how about\b)|呢[？?。]?(?:$|\s)", question, re.I):
                initial["anchors"] = context.previous
        if "selected_page" in state:
            initial["selected_page"] = state["selected_page"]
        if state.get("separate_note_list"):
            initial["separate_note_list"] = True
        if state.get("read_evidence"):
            initial["read_evidence"] = state["read_evidence"]
        if state.get("review_sources"):
            initial["review_sources"] = True
        if state.get("compare_note"):
            initial["compare_note"] = state["compare_note"]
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
        if note := initial.get("compare_note"):
            if self.notes.read_note(note["note_id"], actor=self.actor)["revision_id"] != note["note_revision_id"]:
                return stop("NOTE_VERSION_CONFLICT")
            answer["note_content"] = note
        if "retrieval" in final:
            answer["retrieval"] = final["retrieval"]
        return {"outcome": answer, "coverage": final.get("coverage", [])}

    def edit(self, state):
        return {"outcome": build_edit_graph(
            self.service, self.notes, self.actor, self.model, self.stage, self.guard, self.observe,
            state["question"], self.scope, self.edit_target, self.turn_id, task=self.task, tools=self.tools,
            selected_page=state.get("selected_page"))}

    def invoke(self, question):
        from .workbench_agent_loop import ModelLoop, enabled
        from .workbench_agent_execution import invoke_model
        from .workbench_agent_tasks import local_only

        if not enabled(self.model, self.actor, self.allow_cloud) or local_only(question):
            return {"status": "forbidden", "reason": "CHAT_MODEL_REQUIRED"}
        self.original = question
        return invoke_model(ModelLoop(self, question))
