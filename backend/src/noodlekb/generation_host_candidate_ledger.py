"""Opt-in MCP H2 draft-only ledger. Reuses H1 pixel receipts; never writes a note."""
from copy import deepcopy
import time
from uuid import uuid4

from .errors import KnowledgeError
from .generation_contracts import canonical_hash
from .generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
from .generation_host_candidate import (H2_VERSION, H2_VERSION_V4, adopt_candidate_step,
                                         freeze_host_delivery, next_candidate_step)
from .generation_host_probe import LEASE_SECONDS, _locked, _material, authorize
from .generation_models import GenerationJob
from .generation_page_image import RENDER_PROFILE
from .generation_reading_export import CLEAN_READER_POLICY
from .generation_vision_material import enrich_visual_material, visual_page_input_hash
from .generation_workflow_v4 import COMPARISON_POLICY, LECTURE_FIGURE_POLICY
from .note_contracts import bounded_string
from .note_operations import now


def _allow_candidate(app,actor):
    authorize(app,actor)
    if actor.client_id not in app.state.mcp_host_candidate_clients:
        raise KnowledgeError("HOST_GENERATION_NOT_ALLOWED","此客户端未单独获准接收候选证据。",403)


def _candidate_material(app,actor,session,host_job_id):
    probe, source = _locked(app,actor,session,host_job_id)
    if probe.state!="COMPLETED":
        raise KnowledgeError("HOST_PROBE_REQUIRED","完整候选需要先完成图证步骤。",409)
    accepted=probe.progress.get("accepted",{})
    screened=probe.input.get("screened_pages") or {}
    if set(accepted) & set(screened):
        raise KnowledgeError("HOST_PROBE_REQUIRED","已读图页与本地筛除表页不得重叠。",409)
    if {str(v["page"]) for v in source.get("visuals",[])} != (set(accepted) | set(screened)):
        raise KnowledgeError("HOST_PROBE_REQUIRED","现有图证回执与本地筛除记录未覆盖该文档所有已登记图页。",409)
    profile=canonical_hash(RENDER_PROFILE)
    records={}
    for key,entry in accepted.items():
        image=entry.get("image") or {}
        if not image.get("sha256") or visual_page_input_hash(source,int(key),image["sha256"],profile)!=entry["receipt"]["input_sha256"]:
            raise KnowledgeError("HOST_PROBE_REQUIRED","已存图证与固定像素不绑定。",409)
        records[key]={"image_sha256":image["sha256"],"image_byte_size":image["size"],
                      "image_ref":"host-sha:"+image["sha256"],"input_sha256":entry["receipt"]["input_sha256"],
                      "payload":entry["result"],"payload_sha256":entry["receipt"]["result_sha256"]}
    return enrich_visual_material(source,records,profile,local_screened=screened or None)


def start(app, actor, evidence_job_id, request_key, protocol_version=H2_VERSION, document_kind=None):
    _allow_candidate(app,actor)
    if protocol_version not in {H2_VERSION, H2_VERSION_V4}:
        raise KnowledgeError("HOST_INVALID_STAGE", "Unsupported host candidate protocol.", 422)
    bounded_string(request_key,"request_key",128)
    service=app.state.service
    with service.job_transaction() as session:
        material=_candidate_material(app,actor,session,evidence_job_id)
    inputs={k:material[k] for k in ("file_id","revision_id","view_id","material_hash","title")}
    inputs.update(kind=protocol_version,client_id=actor.client_id,evidence_job_id=evidence_job_id)
    if document_kind is not None:
        if protocol_version != H2_VERSION_V4 or document_kind not in {"lecture","paper"}:
            raise KnowledgeError("HOST_INVALID_STAGE","文档类型需要新版正文合同。",422)
        inputs["document_kind"] = document_kind
    key="host-candidate:"+canonical_hash([actor.client_id,request_key])
    digest = canonical_hash(inputs)
    if protocol_version == H2_VERSION_V4:
        inputs["comparison_policy"] = COMPARISON_POLICY
        inputs["scoped_output_contract"] = "scoped-output-v1"
        inputs["delivery_policy"] = CLOSEOUT_DELIVERY_POLICY
        inputs["reader_policy"] = CLEAN_READER_POLICY
        if document_kind == "lecture" and material.get("visuals"):
            inputs["lecture_figure_policy"] = LECTURE_FIGURE_POLICY
    job=app.state.generation.jobs.create(key,digest,inputs)
    return {"job_id":job["job_id"],"state":job["state"],"mode":protocol_version}


def _bound_job(app,actor,session,job_id):
    _allow_candidate(app,actor)
    row=session.get(GenerationJob,job_id,with_for_update=True)
    if row is None or row.input.get("kind") not in {H2_VERSION, H2_VERSION_V4} or row.input.get("client_id")!=actor.client_id:
        raise KnowledgeError("GENERATION_JOB_NOT_FOUND","没有该客户端的宿主候选任务。",404)
    material=_candidate_material(app,actor,session,row.input["evidence_job_id"])
    if any(row.input[k]!=material[k] for k in ("file_id","revision_id","view_id","material_hash")):
        raise KnowledgeError("GENERATION_INPUT_CHANGED","宿主候选来源已变化。",409)
    if row.input.get("comparison_policy") == COMPARISON_POLICY:
        material = material | {"comparison_policy": COMPARISON_POLICY}
    if row.input.get("scoped_output_contract") == "scoped-output-v1":
        material = material | {"scoped_output_contract": "scoped-output-v1"}
    if row.input.get("lecture_figure_policy") == LECTURE_FIGURE_POLICY:
        material = material | {"lecture_figure_policy": LECTURE_FIGURE_POLICY}
    return row,material


def claim(app,actor,job_id,claim_key):
    bounded_string(claim_key,"claim_key",128)
    with app.state.service.job_transaction() as session:
        row,material=_bound_job(app,actor,session,job_id)
        progress=deepcopy(row.progress)
        current=progress.get("candidate_progress",{})
        if row.input["kind"] == H2_VERSION_V4:
            current = current | {"protocol_version": H2_VERSION_V4}
        step=next_candidate_step(material,current)
        if step is None:
            return {"state":"candidate_ready","candidate_sha256":current["candidate_sha256"],
                    "review_has_blockers":current["review_has_blockers"],
                    **({"delivery_state": "text_ready"} if row.input["kind"] == H2_VERSION_V4 else {})}
        lease=progress.get("candidate_lease")
        stamp=time.time()
        if lease and lease["expires_at"]>stamp and lease["claim_key"]!=claim_key:
            return {"state":"leased","expires_at":lease["expires_at"]}
        if not lease or lease["expires_at"]<=stamp:
            lease={"lease_id":str(uuid4()),"claim_key":claim_key,"expires_at":stamp+LEASE_SECONDS,
                   "input_sha256":step["input_sha256"]}
            row.progress=progress | {"candidate_lease":lease}
            row.state="RUNNING"; row.updated_at=now()
        if lease["input_sha256"]!=step["input_sha256"]:
            raise KnowledgeError("GENERATION_INPUT_CHANGED","当前步骤的输入摘要已变化。",409)
        return step | {"state":"claimed","lease_id":lease["lease_id"],"expires_at":lease["expires_at"]}


def submit(app,actor,job_id,lease_id,input_sha256,submit_key,result):
    bounded_string(submit_key,"submit_key",128)
    if not isinstance(result,dict):
        raise KnowledgeError("HOST_INVALID_STAGE","宿主提交必须为 JSON 对象。",422)
    digest=canonical_hash({"lease":lease_id,"input":input_sha256,"result":result})
    with app.state.service.job_transaction() as session:
        row,material=_bound_job(app,actor,session,job_id)
        progress=deepcopy(row.progress)
        receipts=progress.get("candidate_receipts",{})
        if submit_key in receipts:
            old=receipts[submit_key]
            if old["digest"]!=digest:
                raise KnowledgeError("IDEMPOTENCY_CONFLICT","此提交键已经被其他宿主结果使用。",409)
            return old["receipt"]
        lease=progress.get("candidate_lease")
        if (not lease or lease["expires_at"]<=time.time() or lease["lease_id"]!=lease_id
                or lease["input_sha256"]!=input_sha256):
            raise KnowledgeError("HOST_PROBE_LEASE_INVALID","候选步骤领取已过期或不匹配。",409)
        v4 = row.input["kind"] == H2_VERSION_V4
        candidate = progress.get("candidate_progress", {})
        if v4:
            candidate = candidate | {"protocol_version": H2_VERSION_V4}
        current=adopt_candidate_step(material,candidate,input_sha256,result)
        complete=current["phase"]=="complete"
        receipt={"state":"candidate_ready" if complete else "accepted","input_sha256":input_sha256,
                 "result_sha256":canonical_hash(result)}
        if complete:
            if not v4:
                current = freeze_host_delivery(app.state.service, material, current)
            else:
                receipt["delivery_state"] = "text_ready"
            receipt.update(candidate_sha256=current["candidate_sha256"],
                           review_has_blockers=current["review_has_blockers"])
        row.progress=progress|{"candidate_lease":None,"candidate_progress":current,
                               "candidate_receipts":receipts|{submit_key:{"receipt":receipt,"digest":digest}}}
        row.state="COMPLETED" if complete else "RUNNING"
        row.updated_at=now()
        return receipt
