"""Owner's overview of delegated file operations and host note jobs."""
from fastapi import Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .generation_host_candidate import H2_VERSION_V4
from .generation_host_managed import status
from .generation_host_probe import HOST_PROBE
from .generation_models import GenerationJob
from .mcp_files import plans, public_plan
from .models import SourceFile
from .project_scope import get_project


def _note(row, path):
    source = {key: row.input[key] for key in ("file_id", "revision_id", "view_id")}
    result = dict(id=row.job_id, client_id=row.input["client_id"], source=source, path=path,
                  updated_at=row.updated_at.isoformat(), state=row.state, error_code=row.error_code)
    if row.input["kind"] == HOST_PROBE:
        return result | {"kind": "vision"}
    result["kind"] = "note"
    if row.state != "COMPLETED":
        return result
    progress = row.progress
    prepared = progress.get("managed_preparation")
    if progress.get("managed_saved"):
        return result | {"state": "saved", "saved_ref": progress["managed_saved"]}
    if not prepared:
        return result | {"state": "candidate_ready"}
    state = status(row)
    figures = prepared["prepared"]["prepared"]["figures"]
    return result | {"state": "review" if state.get("review_required") else state["save_state"],
                     "target": prepared["prepared"]["target"], "figures": len(figures),
                     "issues": [x.get("reason", "待核查") for x in state.get("unresolved", []) if isinstance(x, dict)]}


def activity(service, project_id, offset):
    service._require_running()
    jobs = (select(GenerationJob, SourceFile.relative_path)
            .join(SourceFile, SourceFile.file_id == GenerationJob.input["file_id"].astext)
            .where(GenerationJob.input["kind"].astext.in_((HOST_PROBE, H2_VERSION_V4))))
    delegated = select(plans)
    if project_id:
        from .indexing import normalize_prefix, prefix_filter
        project = get_project(service, project_id)
        jobs = jobs.where(prefix_filter(normalize_prefix(project["prefix"])))
        delegated = delegated.where(plans.c.payload["project_id"].astext == project_id)
    with Session(service.engine) as db:
        rows = [_note(job, path) for job, path in db.execute(jobs.order_by(
            GenerationJob.updated_at.desc(), GenerationJob.job_id).offset(offset).limit(21))]
        files = [{"kind": "files", "id": p.plan_id, "client_id": p.client_id,
                  "updated_at": p.created_at.isoformat(), **public_plan(db, p.plan_id, p.payload)}
                 for p in db.execute(delegated.order_by(plans.c.created_at.desc(), plans.c.plan_id)
                                     .offset(offset).limit(21))]
    result = sorted(rows[:20] + files[:20], key=lambda row: row["updated_at"], reverse=True)
    return {"items": result, "has_more": max(len(rows), len(files)) > 20}


def install_host_activity(app, require_owner):
    @app.get("/v1/workbench/host-activity", dependencies=[Depends(require_owner)])
    def host_activity(project_id: str | None = Query(None, min_length=1, max_length=36),
                      offset: int = Query(0, ge=0, le=2_147_483_647)):
        return JSONResponse(activity(app.state.service, project_id, offset),
                            headers={"Cache-Control": "no-store"})
