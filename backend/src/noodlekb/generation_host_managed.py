"""Versioned Phase C host delivery: candidate, local review, delegated create."""
from types import SimpleNamespace

from .access import Actor
from .errors import KnowledgeError
from .generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
from .generation_figure_delivery import stage_managed_assets
from .generation_host_candidate import H2_VERSION_V4, _bodies
from .generation_host_candidate_ledger import _bound_job
from .generation_managed_figures import (figure_result, public_inspection, inspection_bytes,
    prepare_managed_note, replay_managed, reconcile_inventory, body_issues)
from .generation_models import GenerationJob
from .generation_reading_export import CLEAN_READER_POLICY, READER_POLICY
from .generation_render import render_note
from .generation_topics import topic_progress
from .note_contracts import require_owner
from .note_files import normalize_note_path
from .note_operations import now
from .notes import NoteService


def _app(service):
    allowed=getattr(service,"mcp_host_approval_policy",None)
    if not callable(allowed):
        raise KnowledgeError("HOST_GENERATION_NOT_ALLOWED","当前服务未授权宿主候选。",403)
    vision,candidate=allowed()
    return SimpleNamespace(state=SimpleNamespace(service=service,mcp_host_vision_clients=vision,
        mcp_host_candidate_clients=candidate))


def _allowed(service, actor, target):
    policy = getattr(service, "mcp_host_publish_policy", None)
    # Separate trusted opt-in, never grant by a field in host's JSON.
    if actor.is_owner or not callable(policy) or actor.client_id not in policy():
        raise KnowledgeError("HOST_PUBLISH_NOT_ALLOWED","此宿主没有独立发布授权。",403)
    path = normalize_note_path(service, target)
    if not path.casefold().startswith(f"notes/mcp/{actor.client_id.casefold()}/"):
        raise KnowledgeError("HOST_PUBLISH_SCOPE","此宿主只能交付到自己的受管笔记目录。",403)
    return path


def _checked(app, actor, session, job_id):
    row, material = _bound_job(app, actor, session, job_id)
    state = row.progress.get("candidate_progress",{})
    if row.input.get("kind") != H2_VERSION_V4 or row.state != "COMPLETED" or state.get("phase") != "complete":
        raise KnowledgeError("HOST_CANDIDATE_NOT_READY","需要新版、已完成的正文候选。",409)
    return row, material, state




def _delivery_inputs(row):
    policy = (row.input or {}).get("delivery_policy")
    reader = (row.input or {}).get("reader_policy") or (
        CLEAN_READER_POLICY if policy == CLOSEOUT_DELIVERY_POLICY else READER_POLICY
    )
    out = {"reader_policy": reader}
    if policy:
        out["delivery_policy"] = policy
    return out


def prepare(app,actor,job_id,target):
    service = app.state.service
    path = _allowed(service,actor,target)
    with service.job_transaction() as session:
        row, material, state = _checked(app,actor,session,job_id)
        existing = row.progress.get("managed_preparation")
        if existing:
            if existing["prepared"]["target"] != path:
                raise KnowledgeError("FIGURE_DELIVERY_CHANGED","该候选已绑定其它目标。",409)
            return status(row)
        token=state["candidate_sha256"]
        inputs=_delivery_inputs(row)|{"document_kind":row.input.get("document_kind"),"grouped_figure_displays":True}
    atoms = _bodies(state,state["plan"])
    rendered = render_note(state["plan"],atoms,material,advisory=True)
    topics = topic_progress(state.get("topic_proposals"), state["plan"], atoms, rendered, state.get("repair"))
    # This is a distinct explicit step, never invoked in H2 submit or in G3-A.
    record = prepare_managed_note(service, app.state.generation.pdf_parser, rendered, inputs,
                        state["plan"], atoms,material,job_id=job_id,target=path)
    _allowed(service,actor,path)
    with service.job_transaction() as session:
        row, _, state = _checked(app,actor,session,job_id)
        if state["candidate_sha256"] != token:
            raise KnowledgeError("FIGURE_DELIVERY_CHANGED","正文候选已变化。",409)
        existing = row.progress.get("managed_preparation")
        if existing and existing["prepared"]["target"] != path:
            raise KnowledgeError("FIGURE_DELIVERY_CHANGED","该候选已绑定其它目标。",409)
        if not existing:
            extra = {"managed_preparation":record} | topics
            if not record["blockers"] and not record["prepared"]["prepared"]["figures"]:
                prep=record["prepared"]
                ready=figure_result(record, {"prepared_sha256":prep["prepared"]["prepared_sha256"],
                            "review_sha256":prep["review_sha256"],"verdicts":[]})
                extra["managed_delivery"] = ready["delivery"]
            row.progress = row.progress | extra
            row.updated_at = now()
        return status(row)


def status(row):
    delivery=row.progress.get("managed_delivery")
    issues=(row.progress.get("managed_review_result", {}).get("unresolved") or
            row.progress.get("managed_preparation",{}).get("blockers",[]))
    issues=issues+body_issues(row.progress.get("candidate_progress", {}))
    if issues: delivery=None
    saved=row.progress.get("managed_saved")
    if saved:
        return {"generation_state":"complete","save_state":"saved","saved_ref":saved}
    prepared = row.progress.get("managed_preparation")
    if prepared and not delivery and not issues and not row.progress.get("managed_review"):
        figures = prepared["prepared"]["prepared"]["figures"]
        if figures:
            return {"generation_state": "draft", "save_state": "blocked",
                    "review_required": True, "figure_count": len(figures)}
    return {"generation_state":"complete" if delivery else "draft",
            "save_state":"ready" if delivery else "blocked",
            **({"delivery_sha256":delivery["delivery_sha256"],"target":delivery["target"]} if delivery else {}),
            **({"unresolved":issues} if issues else {})}


def _owner_row(service,actor,session,job_id):
    require_owner(actor)
    raw=session.get(GenerationJob,job_id)
    if raw is None or raw.input.get("kind") != H2_VERSION_V4:
        raise KnowledgeError("HOST_CANDIDATE_NOT_READY","找不到新版宿主候选。",404)
    row, material, state = _checked(_app(service),Actor(client_id=raw.input["client_id"]),session,job_id)
    record=row.progress.get("managed_preparation")
    if not record:
        raise KnowledgeError("FIGURE_REVIEW_REQUIRED","尚未备图。",409)
    return row,record


def inspect(service,actor,job_id,figure_id=None):
    with service.job_transaction() as session:
        _,record=_owner_row(service,actor,session,job_id)
        if figure_id is None:
            return public_inspection(record)
        return inspection_bytes(service,record,figure_id)


def reconcile_local(app,actor,job_id,request):
    service=app.state.service
    with service.job_transaction() as session:
        row,record=_owner_row(service,actor,session,job_id)
        if row.progress.get("managed_review") or row.progress.get("managed_delivery"):
            raise KnowledgeError("FIGURE_REVIEW_ALREADY_DONE","此版本已冻结。",409)
        host=Actor(client_id=row.input["client_id"])
        _,material,_=_checked(app,host,session,job_id)
    updated=reconcile_inventory(service,app.state.generation.pdf_parser,record,material,request)
    with service.job_transaction() as session:
        row,current=_owner_row(service,actor,session,job_id)
        if current!=record or row.progress.get("managed_review"):
            raise KnowledgeError("FIGURE_REVIEW_STALE","图表候选已变化。",409)
        row.progress=row.progress|{"managed_preparation":updated}
        row.updated_at=now()
    return public_inspection(updated)


def review_local(service,actor,job_id,review):
    with service.job_transaction() as session:
        row,record=_owner_row(service,actor,session,job_id)
        old=row.progress.get("managed_review")
        if old is not None:
            if old!=review:
                raise KnowledgeError("FIGURE_REVIEW_ALREADY_DONE","本版已经完成一轮图审。",409)
            return status(row)
        checked=figure_result(record,review)
        row.progress=row.progress|{"managed_review":review,"managed_delivery":checked["delivery"],
             "managed_review_result":{"unresolved":checked.get("unresolved",[])}}
        row.updated_at=now()
        return status(row)


def _ready(service,actor,row,state,token,target):
    path=_allowed(service,actor,target)
    final=row.progress.get("managed_delivery")
    if body_issues(state):
        raise KnowledgeError("HOST_CANDIDATE_NOT_READY","正文存在未解决的实质问题。",409)
    if not final:
        raise KnowledgeError("FIGURE_REVIEW_REQUIRED","图文尚不可保存。",409)
    if token!=final["delivery_sha256"] or path!=final["target"]:
        raise KnowledgeError("FIGURE_DELIVERY_CHANGED","目标或图文摘要不符。",409)
    return final


def publish(app,actor,job_id,token,target):
    service=app.state.service
    _allowed(service,actor,target)
    with service.job_transaction() as session:
        row,material,state=_checked(app,actor,session,job_id)
        final=_ready(service,actor,row,state,token,target)
        delivery_inputs=_delivery_inputs(row)
    stage_managed_assets(service,final)
    base=render_note(state["plan"],_bodies(state,state["plan"]),material,advisory=True)
    result=replay_managed(service,base,delivery_inputs,final,target=final["target"],material=material)
    saved = NoteService(service).create_generated_note(idempotency_key="host-v4:"+job_id,
        relative_path=final["target"],title=state["plan"]["title"],markdown=result["markdown"],
        source_file_id=material["file_id"],source_revision_id=material["revision_id"],
        source_view_id=material["view_id"],source_scope=result["source_scope"],generation_job_id=job_id,
        assembly_manifest=result["manifest"]|{"executor":H2_VERSION_V4},actor=actor)
    with service.job_transaction() as session:
        row=session.get(GenerationJob,job_id,with_for_update=True)
        # G3-A already committed under the delegate's live authorization.
        # Revocation after that commit must not relabel a saved note as failed.
        row.progress=row.progress|{"managed_saved":{key:saved[key] for key in ("note_id","revision_id")}}
        row.updated_at=now()
    return saved|{"generation_state":"complete","save_state":"saved"}


def validate_host_managed(service,session,job,payload):
    client=job.input.get("client_id")
    if not client or payload.get("publisher_client_id") != client:
        raise KnowledgeError("HOST_PUBLISH_NOT_ALLOWED","发布主体不匹配。",403)
    actor=Actor(client_id=client)
    row,material,state=_checked(_app(service),actor,session,job.job_id)
    manifest=payload["assembly_manifest"]
    token=(manifest.get("figure_delivery") or {}).get("delivery_sha256")
    final=_ready(service,actor,row,state,token,payload["relative_path"])
    base=render_note(state["plan"],_bodies(state,state["plan"]),material,advisory=True)
    result=replay_managed(service,base,_delivery_inputs(row),final,target=final["target"],material=material)
    if (manifest!=result["manifest"]|{"executor":H2_VERSION_V4}
            or payload["content_sha256"]!=final["markdown_sha256"] or payload["title"]!=state["plan"]["title"]
            or payload.get("generation_publication_key")!="host-v4:"+job.job_id
            or payload["source_scope"]!=result["source_scope"]
            or any(payload["source_"+k]!=material[k] for k in ("file_id","revision_id","view_id"))):
        raise KnowledgeError("FIGURE_DELIVERY_CHANGED","发布内容与已审图文不符。",409)
