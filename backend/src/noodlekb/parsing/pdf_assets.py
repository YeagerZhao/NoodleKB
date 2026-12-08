"""Save only explicitly requested image crops, bound to an immutable PDF view."""

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import KnowledgeError
from ..models import FileRevision, ParseJob, ParsedView, SourceFile
from .ingest import load_pdf_artifact
from .mineru import MAX_IMAGE_BYTES


def _missing_image():
    return KnowledgeError("PDF_IMAGE_UNAVAILABLE", "没有可下载的裁图。可以按原始 PDF 页码查看。", 404)


def _media_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise KnowledgeError("PDF_IMAGE_INVALID", "裁图格式无法识别。", 502)


def _saved_image(path):
    try:
        with path.open("rb") as stream:
            stored = stream.read(MAX_IMAGE_BYTES + 66)
    except FileNotFoundError:
        return None
    except OSError:
        raise KnowledgeError("PDF_IMAGE_READ_FAILED", "无法读取保存的裁图。", 409) from None
    fingerprint, separator, data = stored.partition(b"\n")
    if not separator or len(data) > MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest().encode() != fingerprint:
        raise KnowledgeError("PDF_IMAGE_CORRUPTED", "保存的裁图与原指纹不一致。", 409)
    return data, _media_type(data)


def save_image(service, parser, file_id, view_id, visual_id):
    service._require_running()
    with Session(service.engine) as session:
        file = session.get(SourceFile, file_id)
        view = session.get(ParsedView, view_id)
        revision = session.get(FileRevision, view.revision_id) if view else None
        if not file or file.kind != "PDF" or not revision or revision.file_id != file_id:
            raise _missing_image()
        job = session.scalar(select(ParseJob).where(
            ParseJob.view_id == view_id, ParseJob.status == "READY", ParseJob.revision_id == revision.revision_id,
        ).limit(1))
        if job is None or not view.internal_output_ref or not view.output_sha256:
            raise _missing_image()
        artifact = load_pdf_artifact(service, view, job)
        visual = next((item for item in artifact.get("visuals", []) if item["visual_id"] == visual_id), None)
        manifest = artifact.get("provider_manifest")
        if not visual or "archive_member" not in visual or not manifest or not job.remote_batch_id:
            raise _missing_image()
        job_id, batch_id = job.job_id, job.remote_batch_id

    binding = hashlib.sha256(f"{view_id}/{visual_id}".encode()).hexdigest()
    destination = service.data_root / "snapshots" / f"{binding}.pdf-image"
    if not destination.resolve().is_relative_to(service.data_root):
        raise KnowledgeError("PDF_IMAGE_CORRUPTED", "保存的裁图引用不合法。", 409)
    saved = _saved_image(destination)
    if saved is not None:
        return saved
    if parser is None:
        raise KnowledgeError("MINERU_NOT_CONFIGURED", "请先配置 MinerU 凭证。", 503)

    def permit():
        service.require_pdf_permission(job_id)

    # The batched internal adapter resolves member paths only from this fixed artifact.
    # Public readback and model inputs do not expose provider archive paths.
    if hasattr(parser, "select_members"):
        parser.select_members(artifact["visuals"])
    try:
        result = parser.poll(batch_id, job_id, permit)
        if result["state"] != "done":
            raise _missing_image()
        data = parser.download_image(result["result_url"], visual["archive_member"], manifest["sha256"], permit)
    except KnowledgeError as error:
        if error.code == "MINERU_REJECTED":
            raise _missing_image() from None
        raise
    media_type = _media_type(data)
    fingerprint = hashlib.sha256(data).hexdigest().encode()
    with service.job_transaction() as session:
        service.require_pdf_permission(job_id, session)
        saved = _saved_image(destination)
        if saved is not None:
            return saved
        try:
            service._write_internal_file(destination, fingerprint + b"\n" + data)
        except OSError:
            raise KnowledgeError("PDF_IMAGE_WRITE_FAILED", "无法保存所选裁图。", 409) from None
    return data, media_type
