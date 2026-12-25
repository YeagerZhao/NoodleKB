"""Bind chat task references under the thread lock. Never resume a job while reading its status."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re

from sqlalchemy import select

from .errors import KnowledgeError
from .generation_api import public_job
from .generation_models import GenerationJob
from .note_contracts import prepare_input
from .workbench_chat_edit import section_parts
from .workbench_chat_evidence import SOURCE_KEYS
from .workbench_chat_followup import edit_request
from .workbench_chat_graph import GENERATE_NOTE
from .workbench_chat_store import CHAT_GENERATION_PREFIX, authorized, last_focus, owner, turns


@dataclass(frozen=True)
class TaskRequest:
    action: str
    kind: str = ""
    number: int = 0
    instruction: str = ""
    auto: bool = False


_AFTER = re.compile(r"[,，。；;!！]?(?:等)?(?:正式)?(?:保存|生成|完成)(?:完成|成功|好)?(?:以|之)?后[,，]?(?:请)?(?:再)?(?:自动)?")

def local_only(text):
    return bool(re.search(r"仅本地|只在本地|离线|(?:不要?|别|禁止|不允许|无需|勿)(?:再)?(?:联网|外发|上传|上云|调用|用模型|发给模型|发到云端)",
                          re.sub(r"\s+", "", text)))


def task_request(text):
    """Only bind explicit continuation controls. Ordinary turns go to the model."""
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
    if request.action == "generate_then_edit":
        if not selected:
            return stop("select_generation_pdf")
        return selected, {"action": "prepare", "number": request.number, "instruction": request.instruction,
                          "auto": request.auto and permitted}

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
