"""One persisted, owner-only snapshot per organization request. No chat text or file bodies."""
from hashlib import sha256
import json

from sqlalchemy import Column, DateTime, String, Table, func, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert

from .errors import KnowledgeError
from .models import Base

plans = Table(
    "organization_plans", Base.metadata,
    Column("plan_id", String(36), primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("data", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


def read_plan(service, plan_id, *, fingerprint=None):
    with service.engine.connect() as db:
        row = db.execute(select(plans).where(plans.c.plan_id == plan_id)).one_or_none()
    if not row:
        raise KnowledgeError("ORGANIZATION_NOT_FOUND", "未找到本库的整理计划，请重新预览。", 404)
    if fingerprint and fingerprint != row.fingerprint:
        raise KnowledgeError("IDEMPOTENCY_CONFLICT", "同一请求编号不能变更整理范围或动作。", 409)
    if row.state == "PLANNING":
        # Includes a lost response while the process was stopped. Never replay a model call.
        raise KnowledgeError("ORGANIZATION_PLANNING", "原计划仍在处理或已中断。可再查询，若已中断请新建预览。", 409)
    if row.state == "FAILED":
        raise KnowledgeError(**row.data)
    return {**row.data, "plan_id": row.plan_id, "rejected": row.state == "REJECTED"}


def _finish(service, key, state, data):
    with service.engine.begin() as db:
        if state == "READY" and (previous := data.get("previous_plan_id")):
            query = (plans.c.plan_id == previous) & (plans.c.state == "READY")
            batch = db.scalar(select(plans.c.data).where(query).with_for_update())
            remaining = {i["file_id"] for i in batch["items"] if i["code"] == "pending_classification"} if batch else set()
            if not remaining or batch.get("next_plan_id") or remaining != {i["file_id"] for i in data["items"]}:
                raise KnowledgeError("ORGANIZATION_BATCH_CHANGED", "原批次已更改，需重新查看。", 409)
            batch["next_plan_id"] = key
            for item in batch["items"]:
                if item["file_id"] in remaining:
                    item.update(status="keep", code="continued", reason="已转入下一批，请查看下一批结果。")
            db.execute(update(plans).where(query).values(data=batch))
        # A single-file correction and the removal of that item from its old
        # executable batch must be committed together.
        if state == "READY" and (parent := data.get("parent_plan_id")):
            query = plans.c.plan_id == parent
            original = db.scalar(select(plans.c.data).where(query).with_for_update())
            changed, = data["items"]
            item = next(i for i in original["items"] if i["file_id"] == changed["file_id"])
            if item["code"] == "continued":
                raise KnowledgeError("ORGANIZATION_BATCH_CHANGED", "该资料已转入下一批。", 409)
            item.update(status="keep", code="superseded", reason="已单独指定目标，请查看单项计划。",
                        child_plan_id=key, to_path=changed["to_path"], create_folder=changed.get("create_folder", False))
            db.execute(update(plans).where(query).values(data=original))
        db.execute(update(plans).where(plans.c.plan_id == key).values(state=state, data=data))


def reserve_plan(service, plan_id, identity, build):
    fingerprint = sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    with service.engine.begin() as db:
        reserved = db.scalar(insert(plans).values(
            plan_id=plan_id, fingerprint=fingerprint, state="PLANNING", data={}
        ).on_conflict_do_nothing().returning(plans.c.plan_id))
    if not reserved:
        return read_plan(service, plan_id, fingerprint=fingerprint)
    try:
        # Persist the reservation before an optional provider call; don't hold a
        # transaction or the filesystem writer lock across a network operation.
        result = build()
        _finish(service, plan_id, "READY", result)
    except Exception as exc:
        error = exc if isinstance(exc, KnowledgeError) else KnowledgeError(
            "ORGANIZATION_FAILED", "无法完成计划，请检查资料和目录后重新预览。", 500)
        _finish(service, plan_id, "FAILED", dict(code=error.code, message=error.message, status=error.status))
        raise
    return {**result, "plan_id": plan_id, "rejected": False}


def reject_plan(service, plan_id):
    with service.engine.begin() as db:
        db.execute(update(plans).where(
            plans.c.plan_id == plan_id, plans.c.state == "READY"
        ).values(state="REJECTED"))
