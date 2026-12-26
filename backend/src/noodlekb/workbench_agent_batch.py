"""Tie a confirmed workbench selection to the existing generation job ledger."""
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .generation_models import GenerationJob
from .workbench_chat_store import authorize_turn, owner, turns


def confirm_batch(engine, actor, body):
    """Freeze the chosen subset before submission, including across a lost response.

    Manual project batches and pre-checkpoint receipts keep their existing checks.
    This is not permission to submit unattended. Each POST still needs its own
    session, cloud grant and current preview; each job owns its idempotency key.
    """
    if body.turn.startswith("manual:"):
        return False
    with Session(engine) as db, db.begin():
        where = (turns.c.turn_id == body.turn) & (turns.c.owner_id == owner(actor))
        row = db.execute(select(turns).where(where).with_for_update()).mappings().first()
        if not row or not row.agent or not (row.result or {}).get("batch_sources"):
            return False
        authorize_turn(db, actor, row)
        requested = {str(item.file_id): item.model_dump(mode="json") for item in body.items}
        offered = {s["file_id"]: s for s in row.result["batch_sources"]}
        if any(k not in offered or any(offered[k][field] != items[field] for field in ("revision_id","view_id"))
               for k, items in requested.items()):
            raise KnowledgeError("PROJECT_SCOPE", "本批原件或版本与清单不符。", 409)
        prior = row.agent.get("batch")
        if prior:
            if not requested.keys() <= prior.keys():
                raise KnowledgeError("PROJECT_SCOPE", "只能继续已确认的批次，请为新增资料另开任务。", 409)
        else:
            selected = [s for s in offered.values() if s["file_id"] in requested]
            db.execute(update(turns).where(where).values(agent=dict(row.agent, batch=requested),
                result=dict(row.result, batch_sources=selected), sequence=row.sequence + 1))
    return True


def batch_receipts(db, turn_id, refs):
    keys = {f"batch:{turn_id}:{ref['file_id']}": ref for ref in refs}
    if not keys:
        return {}, [], []
    jobs, saved = {}, []
    for key, job_id, inputs, status, result in db.execute(select(
            GenerationJob.idempotency_key, GenerationJob.job_id, GenerationJob.input,
            GenerationJob.state, GenerationJob.result).where(GenerationJob.idempotency_key.in_(keys))):
        ref = keys[key]
        if not all(ref[k] == inputs[k] for k in ("file_id", "revision_id", "view_id")):
            continue
        # The first confirmation may have hit a path conflict. Only the
        # accepted job can attest the actual destination after correction.
        ref = keys[key] = dict(ref, confirmed_path=inputs["relative_path"],
                               confirmed_kind=inputs.get("document_kind", "auto"))
        jobs[job_id] = status
        if status == "COMPLETED" and result and result.get("note_id") and result.get("revision_id"):
            saved.append(dict(ref, note_id=result["note_id"], note_revision_id=result["revision_id"],
                              title=inputs["title"]))
    return jobs, saved, list(keys.values())


def reconcile_batch(engine, turn_id):
    """Submitted and formally published are separate, idempotent graph events."""
    from .workbench_agent_execution import complete_pending

    with engine.connect() as db:
        row = db.execute(select(turns.c.agent, turns.c.result).where(turns.c.turn_id == turn_id)).first()
        if not row or not row.agent or not row.agent.get("batch"):
            return
        refs = row.result["batch_sources"]
        jobs, saved, _ = batch_receipts(db, turn_id, refs)
    if len(jobs) == len(refs):
        complete_pending(engine, turn_id, "batch", turn_id, jobs=sorted(jobs))
        if len(saved) == len(refs):
            complete_pending(engine, turn_id, "jobs", turn_id, status="saved", count=len(saved))
