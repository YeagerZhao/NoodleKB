"""PDF submission and reading. The worker publishes the actual parse result."""

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import KnowledgeError
from ..jobs import profile_hash
from ..models import FileRevision, ParseJob, ParsedView, SourceFile
from .mineru import KNOWN_BATCH_RETRY_CODES, MINERU_PROFILE, UNSENT_RETRY_CODES
from .pdf import inspect_pdf, validate_artifact

MAX_PDF_BYTES = 50 * 1024 * 1024


def _job_details(job, file_id):
    return {
        "job_id": job.job_id, "file_id": file_id, "revision_id": job.revision_id,
        "view_id": job.view_id, "status": job.status, "page_count": job.page_count,
        "allow_cloud": job.allow_cloud, "error_code": job.error_code, "poll_count": job.poll_count,
    }


def _get_job(session, job_id):
    job = session.get(ParseJob, job_id)
    if job is None:
        raise KnowledgeError("PDF_JOB_NOT_FOUND", "找不到这项 PDF 解析任务。", 404)
    return job


def sync_pdf(service, relative_path: str, allow_cloud: bool, *, folder_scan: bool = False):
    with service._observe_input(relative_path, ".pdf", MAX_PDF_BYTES, folder_scan=folder_scan) as observed:
        data, identity, _, displayed, key = observed
        page_count = inspect_pdf(data)
    fingerprint = hashlib.sha256(data).hexdigest()
    profile_id = profile_hash(MINERU_PROFILE)
    now = datetime.now(timezone.utc)
    with service._write_transaction() as session:
        file = service._active_file(session, key)
        service._check_input_identity(session, file, identity, key, fingerprint)
        created = file is None
        if file is None:
            file = SourceFile(file_id=str(uuid4()), relative_path=displayed, path_key=key,
                              kind="PDF", status="QUEUED", last_sync_at=now)
            session.add(file)
            session.flush()
        revision = session.get(FileRevision, file.observed_revision_id) if file.observed_revision_id else None
        changed = revision is None or revision.content_sha256 != fingerprint
        if changed:
            reference = service._save_snapshot(data, fingerprint, ".pdf")
            revision = FileRevision(revision_id=str(uuid4()), file_id=file.file_id, content_sha256=fingerprint,
                                    snapshot_ref=reference, byte_size=len(data), created_at=now)
            session.add(revision)
            session.flush()
        else:
            service._snapshot_bytes(revision)
        job = session.scalar(select(ParseJob).where(
            ParseJob.revision_id == revision.revision_id, ParseJob.parse_profile_hash == profile_id,
        ))
        if job is None:
            job = ParseJob(job_id=str(uuid4()), revision_id=revision.revision_id, parse_profile_hash=profile_id,
                           profile=MINERU_PROFILE, page_count=page_count, allow_cloud=allow_cloud,
                           status="QUEUED", poll_count=0, created_at=now, updated_at=now)
            session.add(job)
        # Repeated sync reuses the job and its consent. Permission has its own endpoint.
        file.relative_path = displayed
        file.fs_identity, file.observation_error = identity, None
        file.observed_revision_id, file.status, file.last_sync_at = revision.revision_id, job.status, now
        result = _job_details(job, file.file_id)
        if folder_scan:
            result["outcome"] = "created" if created else ("updated" if changed else "unchanged")
        return result


def get_pdf_job(service, job_id):
    service._require_running()
    with Session(service.engine) as session:
        job = _get_job(session, job_id)
        revision = session.get(FileRevision, job.revision_id)
        return _job_details(job, revision.file_id)


def _check_current(session, job, source):
    if source is None:
        return
    file = session.get(SourceFile, source[0])
    if (not file or file.withdrawn_at or file.observation_error or
            file.observed_revision_id != source[1] or job.revision_id != source[1]):
        raise KnowledgeError("INDEX_INPUT_CHANGED", "资料版本已变化，请重新同步。", 409)


def set_pdf_permission(service, job_id, allowed, *, source=None):
    with service.job_transaction() as session:
        job = _get_job(session, job_id)
        _check_current(session, job, source)
        job.allow_cloud = allowed
        revision = session.get(FileRevision, job.revision_id)
        return _job_details(job, revision.file_id)


def retry_pdf_job(service, job_id, *, source=None):
    with service.job_transaction() as session:
        job = _get_job(session, job_id)
        _check_current(session, job, source)
        require_pdf_permission(service, job_id, session)
        if job.status == "FAILED" and job.error_code in KNOWN_BATCH_RETRY_CODES and job.remote_batch_id:
            job.status, job.poll_count = "POLLING", 0
        elif job.status == "FAILED" and job.error_code in UNSENT_RETRY_CODES and job.remote_batch_id is None:
            job.status = "QUEUED"
        else:
            raise KnowledgeError("PDF_RETRY_UNAVAILABLE", "这项任务当前不符合重试条件。", 409)
        job.error_code = None
        job.updated_at = datetime.now(timezone.utc)
        revision = session.get(FileRevision, job.revision_id)
        source = session.get(SourceFile, revision.file_id)
        if source.observed_revision_id == job.revision_id and job.parse_profile_hash == profile_hash(MINERU_PROFILE):
            source.status = job.status
        return _job_details(job, revision.file_id)


def require_pdf_permission(service, job_id, session=None):
    if session is None:
        with Session(service.engine) as read_session:
            require_pdf_permission(service, job_id, read_session)
        return
    job = _get_job(session, job_id)
    revision = session.get(FileRevision, job.revision_id)
    source = session.get(SourceFile, revision.file_id)
    if source.withdrawn_at is not None:
        raise KnowledgeError("FILE_WITHDRAWN", "资料已撤回，已停止后续外发。", 409)
    if source.observation_error:
        raise KnowledgeError("FILE_OBSERVATION_FAILED", "资料读取失败，暂停外发直至成功同步。", 409)
    if not job.allow_cloud:
        raise KnowledgeError("PDF_CLOUD_NOT_ALLOWED", "这项任务目前未获外发授权。", 403)


def save_pdf_artifact(service, artifact: dict) -> tuple[str, str]:
    data = json.dumps(artifact, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    fingerprint = hashlib.sha256(data).hexdigest()
    return service._save_snapshot(data, fingerprint, ".pdf-view.json"), fingerprint


def load_pdf_artifact(service, view, job):
    path = (service.data_root / view.internal_output_ref).resolve()
    if not path.is_relative_to(service.data_root):
        raise KnowledgeError("PARSE_OUTPUT_CORRUPTED", "解析产物引用不合法。", 409)
    try:
        data = path.read_bytes()
    except OSError:
        raise KnowledgeError("PARSE_OUTPUT_MISSING", "找不到该视图的解析产物。", 409) from None
    if hashlib.sha256(data).hexdigest() != view.output_sha256:
        raise KnowledgeError("PARSE_OUTPUT_CORRUPTED", "解析产物与保存时的指纹不一致。", 409)
    try:
        return validate_artifact(json.loads(data), job.page_count)
    except (ValueError, KnowledgeError):
        raise KnowledgeError("PARSE_OUTPUT_CORRUPTED", "当前无法验证解析产物。", 409) from None


def read_pdf(service, session, file, revision, view, page):
    if view is None:
        views = list(session.scalars(select(ParsedView).where(ParsedView.revision_id == revision.revision_id)))
        view = next((row for row in views if row.parse_profile_hash == profile_hash(MINERU_PROFILE)), None)
        if view is None and len(views) == 1:
            view = views[0]
        if view is None and views:
            raise KnowledgeError("VIEW_AMBIGUOUS", "没有唯一适用的 PDF 视图，请明确指定。", 409)
    if view is None or not view.internal_output_ref or not view.output_sha256:
        raise KnowledgeError("PDF_NOT_READY", "PDF 还没有可读取的解析结果。", 409)
    job = session.scalar(select(ParseJob).where(ParseJob.view_id == view.view_id).limit(1))
    if job is None or job.revision_id != revision.revision_id:
        raise KnowledgeError("PARSE_OUTPUT_CORRUPTED", "缺少对应的 PDF 发布记录。", 409)
    artifact = load_pdf_artifact(service, view, job)
    if page is not None and (type(page) is not int or not 1 <= page <= artifact["page_count"]):
        raise KnowledgeError("INVALID_RANGE", "物理页码超出原 PDF 范围。", 400)
    blocks = [block for block in artifact["blocks"] if page is None or block["page"] == page]
    visuals = [
        {key: value for key, value in visual.items() if key != "archive_member"}
        | {"has_image": "archive_member" in visual}
        for visual in artifact.get("visuals", []) if page is None or visual["page"] == page
    ]
    return {
        "file_id": file.file_id, "revision_id": revision.revision_id, "view_id": view.view_id,
        "content_sha256": revision.content_sha256, "text": "\n\n".join(block["text"] for block in blocks),
        "headings": artifact["headings"], "page_count": artifact["page_count"], "page": page, "blocks": blocks,
        "visuals": visuals,
        # Legacy views omit the inventory entirely. Preserve that distinction
        # before projecting their backward-compatible empty list or page filter.
        "visual_inventory_known": "visuals" in artifact,
    }
