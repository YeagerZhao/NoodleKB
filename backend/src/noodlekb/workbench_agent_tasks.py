"""Bind chat task references under the thread lock. Never resume a job while reading its status."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re

from sqlalchemy import select

from .errors import KnowledgeError
from .generation_api import public_job
from .generation_models import GenerationJob
from .note_contracts import prepare_input
from .note_models import Note
from .workbench_chat_edit import section_parts
from .workbench_chat_evidence import SOURCE_KEYS
from .workbench_chat_followup import EDIT, ORDINAL, _number, edit_request
from .workbench_chat_graph import GENERATE_NOTE
from .workbench_chat_store import CHAT_GENERATION_PREFIX, authorized, last_focus, owner, turns
from .workbench_reading import associated_notes


@dataclass(frozen=True)
class TaskRequest:
    action: str
    kind: str = ""
    number: int = 0
    instruction: str = ""
    auto: bool = False


_AFTER = re.compile(r"[,，。；;!！]?(?:等)?(?:正式)?(?:保存|生成|完成)(?:完成|成功|好)?(?:以|之)?后[,，]?(?:请)?(?:再)?(?:自动)?")
_IF = re.compile(
    r"(?:如果|若)?(?:这份|当前|选中的?)?(?:课件|文件|资料|文档|PDF)?(?:已经|已)?有(?:关联的?)?(?:正式)?笔记"
    r"[,，]?(?:那)?就(.+?)[,，]?(?:否则|没有(?:的话)?(?:就)?)(?:准备)?(?:再)?生成(?:一份|一篇)?笔记", re.I)
_STATUS = re.compile(
    r"(?:保存|写入|存好|存下|存盘|存了|存上|生成|修改|改好|改短|改写|编辑|任务|进度|完成|做好|成功|失败|跑完|结束)"
    r"(?:成功|完成|失败|好|完|了|到|的|还|正在|没|有|吗|未|哪一步|哪里|状态|进度|如何|怎么样|怎样|结果|"
    r"多少|是什么|现在|中|呢|在哪|啦|情况|大概|几成|第几步|哪一阶段|哪个阶段|哪儿|哪个环节|开始|需要多久|啊)*[?？]?$")


def local_only(text):
    return bool(re.search(r"仅本地|只在本地|离线|(?:不要?|别|禁止|不允许|无需|勿)(?:再)?(?:联网|外发|上传|上云|调用|用模型|发给模型|发到云端)",
                          re.sub(r"\s+", "", text)))


def inspection_request(text, request):
    """Keep the user's condition intact until the agent has read the exact note relation."""
    if request and request.action == "edit_or_generate":
        return TaskRequest("inspect_notes", number=request.number, instruction=request.instruction)
    if request and request.action != "clarify":
        return request
    command = re.sub(r"\s+", "", text)
    if not ("笔记" in command and re.search("如果|若|否则|没有.+就|有无|有没有", command)
            and re.search(r"(?:没有|无|否则|没(?:有)?找到)[^。；;]*(?:生成|制作|写)", command)):
        return request
    if re.search(r"共享|删除|覆盖|移动|取消|直接保存|自动保存|并保存|不要生成|别生成|换一份", command):
        return TaskRequest("clarify")
    numbers = ORDINAL.findall(command)
    # With no section number a conditional proposal can only check for
    # existing notes or offer generation settings. It cannot authorize edits.
    if not EDIT.search(command) or (not numbers and "准备" in command and not request):
        return TaskRequest("inspect_notes")
    if len(numbers) != 1 or not 1 <= _number(numbers[0]) <= 200 or re.search(r"不要改|别改|别动笔记|整篇|全部小节", command):
        return TaskRequest("clarify")
    return TaskRequest("inspect_notes", number=_number(numbers[0]), instruction=text)


def task_request(text):
    """Only complete, explicit instructions can introduce a future edit or cancel one."""
    command = re.sub(r"\s+", "", text).rstrip("。.!！")
    def original(start, length):
        # Preserve spaces in quoted text, English terminology and formulas.
        offsets = [i for i, c in enumerate(text) if not c.isspace()]
        return text[offsets[start]:offsets[start + length - 1] + 1]

    if re.fullmatch(r"(?:请)?(?:帮我)?(?:取消|停止|放弃)(?:这次|刚才的?)?(?:接续|后续|后面的?|接下来的?)"
                    r"(?:的)?(?:修改|改写|编辑|修改预览|任务)?", command):
        return TaskRequest("cancel")
    if re.fullmatch(r"(?:请)?(?:帮我)?继续(?:刚才的?|上次的?)?(?:任务|修改|编辑|后续修改|后续编辑|准备修改预览)?", command):
        return TaskRequest("resume")
    if match := _IF.fullmatch(command):
        instruction = match[1].rstrip(",，")
        number = edit_request(instruction)
        if (number and number > 0 and not local_only(command)
                and not re.search("共享|删除|移动|覆盖|自动保存|直接保存|并保存|取消", instruction)):
            return TaskRequest("edit_or_generate", number=number, instruction=original(match.start(1), len(instruction)))
        return TaskRequest("clarify")
    # Never truncate an unsupported command before handing it to the edit workflow.
    parts = _AFTER.split(command, maxsplit=1)
    if len(parts) == 2 and GENERATE_NOTE.fullmatch(parts[0]):
        instruction = parts[1]
        number = edit_request(instruction)
        if (not number or number <= 0 or re.search("共享|删除|移动|覆盖|自动保存|直接保存|并保存|再生成|取消", instruction)):
            return TaskRequest("clarify")
        if local_only(command):
            return TaskRequest("clarify")
        auto = not re.search("等我|先问我|暂停|手动|不要自动|别自动|确认后", instruction)
        return TaskRequest("generate_then_edit", number=number,
                           instruction=original(len(command) - len(instruction), len(instruction)), auto=auto)
    if "笔记" in command and "生成" in command and EDIT.search(command) and (
            "否则" in command or re.search(r"生成(?:一份|一篇)?笔记", command)):
        return TaskRequest("clarify")
    # Distinguish "找出含保存的笔记" and "文中如何保存" from a receipt question.
    if (re.search("笔记|刚才|刚刚|这篇|那篇|那份|这份|生成|编辑|修改|改好|任务|存好|保存", command)
            and not re.search("原文|资料里|文中|文档中|查找|找出|搜索|谁|建议|应该|为什么|能否|可以|整理|归位|共享|取消|执行"
                              r"|(?:怎么|如何)(?:生成|修改|编辑|保存|写入)", command)
            and (re.search(r"[?？吗没呢]$|哪里|哪一步|哪儿|到哪|状态|进度|结果|如何|怎么样|情况|第几步|哪个阶段", command)
                 or command.startswith(("查看", "查询")))
            and _STATUS.search(command)):
        kind = "edit" if re.search("编辑|修改|改写|改的|改好|改短", command) else (
            "generation" if "生成" in command else "latest")
        numbers = ORDINAL.findall(command)
        if len(numbers) > 1:
            return TaskRequest("clarify")
        return TaskRequest("task_status", kind=kind, number=_number(numbers[0]) if numbers else 0)


def bind_task(session, actor, thread_id, selected, request, *, permitted, browse, origin_id=None, automatic=False):
    """Called only for a new turn. Resolve a unique target using server-owned rows."""
    def stop(reason):
        if automatic:
            raise KnowledgeError(reason, "无法按原任务接续修改，请刷新对话核对状态。", 409)
        return selected, {"reason": reason}

    if not actor.is_owner:
        return stop("CHAT_CONTINUE_PERMISSION")
    if request.action == "clarify":
        return stop("CHAT_TASK_CONFLICT")
    if browse or len(selected) > 1:
        return stop("CHAT_CONTINUE_SCOPE")
    if request.action == "inspect_notes":
        if not selected:
            return stop("select_generation_pdf")
        return selected, {"action": "inspect_notes", "number": request.number, "instruction": request.instruction}
    if request.action in ("generate_then_edit", "edit_or_generate"):
        if not selected:
            return stop("select_generation_pdf")
        if request.action == "generate_then_edit":
            return selected, {"action": "prepare", "number": request.number, "instruction": request.instruction,
                              "auto": request.auto and permitted}
        notes = associated_notes(session, actor, *selected[0])
        if not notes:
            # Zero exact matches need not mean the source has never had a note.
            if session.scalar(select(Note.note_id).where(Note.source_file_id == selected[0][0]).limit(1)):
                return stop("CHAT_CONTINUE_SCOPE")
            return selected, {"action": "prepare", "conditional": True}
        if len(notes) != 1:
            return stop("CHAT_CONTINUE_AMBIGUOUS")
        if not permitted:
            return stop("CHAT_CONTINUE_PERMISSION")
        return selected, {"conditional": True, "note_id": notes[0]["note_id"],
                          "revision_id": notes[0]["revision_id"], "number": request.number,
                          "instruction": request.instruction, "previous_line": None}

    in_thread = (turns.c.owner_id == owner(actor)) & (turns.c.thread_id == thread_id)
    stmt = select(turns.c.turn_id, turns.c.scope, turns.c.status, turns.c.result).where(in_thread)
    if selected:
        stmt = stmt.where(turns.c.scope == [list(selected[0])])
    if origin_id:
        stmt = stmt.where(turns.c.turn_id == origin_id)
    if request.action == "task_status":
        kinds = {"generation": ("generation_ready",), "edit": ("edit_preview",),
                 "latest": ("generation_ready", "edit_preview")}
        stmt = stmt.where(turns.c.status.in_(kinds[request.kind]))
    else:
        stmt = stmt.where(turns.c.status == "generation_ready",
                          turns.c.result["continuation"]["state"].astext == "waiting")
    rows = session.execute(stmt.order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(2)).mappings().all()
    if not rows:
        return stop("CHAT_CONTINUE_MISSING")
    if len(rows) != 1:
        return stop("CHAT_CONTINUE_AMBIGUOUS")
    row = rows[0]
    refs = tuple(map(tuple, row.scope))
    if len(refs) != 1:
        return stop("CHAT_CONTINUE_SCOPE")
    if (not selected or automatic) and last_focus(session, actor, thread_id) != refs:
        return stop("CHAT_CONTINUE_SCOPE")
    authorized(session, actor, refs)
    origin = row.turn_id
    if request.action == "task_status":
        kind = "generation" if row.status == "generation_ready" else "edit"
        if request.number and request.number != (row.result.get("task") or {}).get("number"):
            return stop("CHAT_EDIT_SECTION")
        return refs, {"action": "task_status", "kind": kind, "from_turn_id": origin}

    target = row.result["continuation"]
    if request.action == "cancel":
        return refs, {"action": "cancel", "from_turn_id": origin, "number": target["number"]}
    if not permitted or (automatic and not target["auto"]):
        return stop("CHAT_CONTINUE_PERMISSION")
    job = session.scalar(select(GenerationJob).where(
        GenerationJob.idempotency_key == CHAT_GENERATION_PREFIX + origin))
    if not job or job.state != "COMPLETED" or not job.result or tuple(job.input.get(k) for k in SOURCE_KEYS) != refs[0]:
        return stop("CHAT_CONTINUE_UNSAVED")
    if not job.result.get("note_id") or not job.result.get("revision_id"):
        return stop("CHAT_CONTINUE_UNSAVED")
    if session.scalar(select(turns.c.turn_id).where(
            in_thread, turns.c.status == "edit_preview",
            turns.c.result["proposal"]["note_id"].astext == job.result["note_id"],
            turns.c.result["proposal"]["state"].astext == "pending").limit(1)):
        return stop("CHAT_CONTINUE_PENDING")
    return refs, {"from_turn_id": origin, "job_id": job.job_id, "number": target["number"],
                  "instruction": target["instruction"], "resume": True, "manual_continue": not automatic,
                  "previous_line": None,
                  "note_id": job.result["note_id"], "revision_id": job.result["revision_id"]}


def _receipt(receipt):
    return {key: receipt[key] for key in ("note_id", "revision_id", "version", "operation_id") if key in receipt}


def generation_status(generation, actor, origin, source):
    try:
        job = generation.find_job(CHAT_GENERATION_PREFIX + origin, actor=actor)
    except KnowledgeError as error:
        if error.code != "GENERATION_JOB_NOT_FOUND":
            raise
        return dict(state="prepared", message="正在等待确认生成设置，尚未受理任务。")
    visible = public_job(job)
    if visible["source"] != source:
        return dict(state="unknown", message="生成任务与原资料版本不一致，不能确认保存结果。")
    info = {k: visible[k] for k in ("job_id", "stage", "generation_state", "save_state", "error_code")
            if visible.get(k)}
    result = job.get("result") or {}
    if job["state"] == "COMPLETED" and result.get("note_id") and result.get("revision_id"):
        message = ("笔记已保存，部分正文未完成，请查看任务详情。" if info.get("generation_state") == "incomplete"
                   else "笔记已正式保存。")
        return info | _receipt(result) | dict(state="saved", message=message)
    try:
        operation = generation.publication_operation(job, actor=actor)
    except KnowledgeError as error:
        if error.code != "GENERATION_PUBLICATION_CONFLICT":
            raise
        return info | dict(state="unknown", save_state="unknown", message="保存凭据不匹配，需核对原操作。")
    if operation and operation["state"] == "COMPLETED":
        return info | _receipt(operation["result"]) | dict(
            state="receipt_pending", save_state="saved", message="已核实笔记保存凭据，生成任务状态待同步。")
    if operation or job["state"] == "COMPLETED":
        return info | dict(state="unknown", save_state="unknown", message="保存回执待核对，未重新执行。")
    if info.get("save_state") == "failed":
        return info | dict(state="save_failed", message="正文已生成，正式保存失败。请查看任务详情。")
    if info.get("save_state") == "blocked" or result.get("save_state") == "blocked":
        return info | dict(state="draft", message="生成尚未通过审阅，未正式保存。")
    if job["state"] == "FAILED":
        return info | dict(state="failed", message="生成任务未完成，请查看任务详情。")
    if job["progress"].get("candidate") or info.get("save_state") == "ready":
        return info | dict(state="candidate", message="候选稿已就绪，尚未核实正式保存。")
    if job["state"] == "QUEUED":
        return info | dict(state="queued", message="任务已受理，正在排队。")
    return info | dict(state="running", message="笔记正在生成，尚未正式保存。")


def edit_status(notes, actor, proposal):
    if proposal["state"] == "saved":
        return _receipt(proposal["receipt"]) | dict(state="saved", message="修改已正式保存。")
    if proposal["state"] == "rejected":
        return dict(state="rejected", message="修改提案已拒绝，没有写入。")
    try:
        operation = notes.find_operation("chat-edit:" + proposal["digest"], actor=actor)
    except KnowledgeError as error:
        if error.code != "NOTE_OPERATION_NOT_FOUND":
            raise
        if datetime.now(timezone.utc) >= datetime.fromisoformat(proposal["expires_at"]):
            return dict(state="expired", message="修改预览已过期，没有保存。")
        return dict(state="pending", message="修改仍在等待确认，尚未保存。")
    if operation["state"] == "COMPLETED" and operation["note_id"] == proposal["note_id"]:
        # The public note API accepts client keys too. Match the original write,
        # not just the key, before attributing an operation to this preview.
        note = notes.read_note(proposal["note_id"], proposal["base_revision"], actor=actor)
        left, before, right, _ = section_parts(note["markdown"], proposal["section"])
        _, _, expected = prepare_input(notes.service, note_id=proposal["note_id"],
            idempotency_key="chat-edit:" + proposal["digest"], base_revision_id=proposal["base_revision"],
            markdown=left + proposal["after"] + right,
            **{k: note[k] for k in ("relative_path", "title", "source_file_id", "source_revision_id",
                                    "source_view_id", "source_scope")})
        if before == proposal["before"] and notes.operations.load(operation["operation_id"])["request_digest"] == expected:
            return _receipt(operation["result"]) | dict(state="receipt_pending", message="修改已保存，对话回执待同步。")
    return dict(state="unknown", message="修改操作已受理，保存结果待核对。")
