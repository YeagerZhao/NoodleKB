"""Local OWNER review and G3-A saving for a validated host candidate."""
from hashlib import sha256
from types import SimpleNamespace

from sqlalchemy.orm import Session

from .access import Actor
from .errors import KnowledgeError
from .generation_host_candidate import H2_VERSION, _review_input, render_host_delivery
from .generation_host_candidate_ledger import _allow_candidate, _candidate_material
from .generation_models import GenerationJob
from .note_contracts import require_owner, bounded_string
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


def _render(service,session,job):
    if job is None or job.input.get("kind")!=H2_VERSION or job.state!="COMPLETED":
        raise KnowledgeError("HOST_CANDIDATE_NOT_READY","该宿主候选还没完成。",409)
    current=job.progress.get("candidate_progress",{})
    if current.get("phase")!="complete":
        raise KnowledgeError("HOST_CANDIDATE_NOT_READY","该候选尚未完成整稿审阅。",409)
    app=_app(service)
    actor=Actor(client_id=job.input["client_id"])
    _allow_candidate(app,actor)
    material=_candidate_material(app,actor,session,job.input["evidence_job_id"])
    if any(material[k]!=job.input[k] for k in ("file_id","revision_id","view_id","material_hash")):
        raise KnowledgeError("GENERATION_INPUT_CHANGED","宿主候选来源已有变化。",409)
    note=_review_input(material,current["plan"],current)
    if current.get("reviewed_markdown_sha256", current["candidate_sha256"]) != note["candidate_sha256"]:
        raise KnowledgeError("HOST_CANDIDATE_CHANGED","保存内容不是审阅所见候选。",409)
    rendered = render_host_delivery(service, material, current)
    digest = sha256(rendered["markdown"].encode("utf8")).hexdigest()
    if digest != current["candidate_sha256"]:
        raise KnowledgeError("HOST_CANDIDATE_CHANGED", "Final preview bytes changed.", 409)
    note = note | {"markdown": rendered["markdown"], "candidate_sha256": digest}
    return material,current,note,rendered


def preview_host_candidate(service,job_id,*,actor):
    require_owner(actor)
    with Session(service.engine) as session:
        row=session.get(GenerationJob,job_id)
        material,state,note,rendered=_render(service,session,row)
        return {"candidate_sha256":note["candidate_sha256"],"markdown":note["markdown"],"review":state["review"],
                "source":rendered["manifest"]["source"],"source_scope":rendered["source_scope"],
                "eligible_to_confirm":state["review"].get("passed") is True and not state["review_has_blockers"]}


def publish_host_candidate(service,job_id,candidate_sha256,relative_path,idempotency_key,*,actor):
    require_owner(actor)
    bounded_string(idempotency_key,"idempotency_key",128)
    path=normalize_note_path(service,relative_path)
    with service.job_transaction() as session:
        row=session.get(GenerationJob,job_id,with_for_update=True)
        material,state,note,rendered=_render(service,session,row)
        if state["review"].get("passed") is not True or state["review_has_blockers"]:
            raise KnowledgeError("HOST_CANDIDATE_NOT_READY","审阅未通过，不能正式保存该候选。",409)
        if candidate_sha256!=note["candidate_sha256"]:
            raise KnowledgeError("HOST_CANDIDATE_CHANGED","请先打开并确认本次候选内容。",409)
        proof={"candidate_sha256":candidate_sha256,"relative_path":path,"idempotency_key":idempotency_key}
        old=row.progress.get("owner_confirmation")
        if old is not None and old!=proof:
            raise KnowledgeError("IDEMPOTENCY_CONFLICT","该候选已绑定另一保存请求。",409)
        row.progress=row.progress | {"owner_confirmation":proof}
        row.updated_at=now()
        manifest=rendered["manifest"]|{"executor":H2_VERSION}
        args=dict(idempotency_key=idempotency_key,relative_path=path,title=state["plan"]["title"],
                  markdown=note["markdown"],source_file_id=material["file_id"],source_revision_id=material["revision_id"],
                  source_view_id=material["view_id"],source_scope=rendered["source_scope"],
                  generation_job_id=job_id,assembly_manifest=manifest,actor=actor)
    return NoteService(service).create_generated_note(**args)


def validate_host_publication(service,session,job,payload):
    """Rebuild and recheck stable candidate inside G3-A, including save commit."""
    material,state,note,rendered=_render(service,session,job)
    confirmation=job.progress.get("owner_confirmation")
    expected={"candidate_sha256":note["candidate_sha256"],"relative_path":payload["relative_path"],
              "idempotency_key":payload.get("generation_publication_key")}
    if (confirmation!=expected or state["review"].get("passed") is not True or state["review_has_blockers"]
            or payload["content_sha256"]!=note["candidate_sha256"]
            or payload["title"]!=state["plan"]["title"]
            or payload["assembly_manifest"]!=rendered["manifest"]|{"executor":H2_VERSION}
            or payload["source_scope"]!=rendered["source_scope"]
            or any(payload["source_"+k]!=material[k] for k in ("file_id","revision_id","view_id"))):
        raise KnowledgeError("HOST_CANDIDATE_CHANGED","发布输入与本地确认的固定候选不符。",409)
