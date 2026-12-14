"""Run PDF tasks under the file service's existing single writer."""

import hashlib
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from uuid import uuid4

from sqlalchemy import or_, select

from ..errors import KnowledgeError
from ..models import EvidenceAnchor, FileRevision, ParseJob, ParsedView, SourceFile
from ..parsing.mineru import DOWNLOAD_RETRY, MINERU_PROFILE, UNSENT_RETRY_CODES
from ..parsing.pdf import validate_artifact


_LOG = logging.getLogger(__name__)
_PAUSE_CODES = {"PDF_CLOUD_NOT_ALLOWED", "WORKER_STOPPED", "FILE_WITHDRAWN", "FILE_OBSERVATION_FAILED"}
_ACTIVE = ("QUEUED", "RESERVING", "UPLOADING", "POLLING")


def profile_hash(profile: dict) -> str:
    """Fingerprint the effective parsing rules, with no credentials."""
    payload = json.dumps(profile, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _Work:
    job_id: str
    revision_id: str
    state: str
    batch_id: str | None
    page_count: int


class PdfWorker:
    def __init__(self, service, parser, *, max_polls: int = 120, poll_seconds: float = 2):
        if max_polls < 1 or poll_seconds < 0:
            raise ValueError("Invalid PDF polling limits.")
        self.service = service
        self.parser = parser
        self.profile = dict(getattr(parser, "profile", MINERU_PROFILE))
        self.profile_hash = profile_hash(self.profile)
        self.max_polls = max_polls
        self.poll_seconds = poll_seconds
        self._shutdown = threading.Event()
        self._consumer_lock = threading.Lock()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._shutdown.clear()
        self._thread = threading.Thread(target=self._loop, name="noodlekb-pdf", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30) -> bool:
        self._shutdown.set()
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _loop(self):
        while not self._shutdown.is_set():
            try:
                if self.run_once():
                    continue
            except KnowledgeError as error:
                if error.code == "SERVICE_NOT_READY":
                    return
                _LOG.warning("PDF worker stopped after a service error (%s)", error.code)
                return
            except Exception as error:
                # Exception text may include sensitive URLs or connection details.
                _LOG.warning("PDF worker stopped after an internal error (%s)", type(error).__name__)
                return
            self._shutdown.wait(0.25)

    def run_once(self) -> bool:
        """Advance one eligible task. Network operations never hold the write lock."""
        with self._consumer_lock:
            if self._shutdown.is_set():
                return False
            changed, work = self._claim()
            if work is None:
                return changed
            if work.state == "QUEUED":
                self._submit(work)
            else:
                self._poll(work)
            return True

    def _claim(self) -> tuple[bool, _Work | None]:
        now = datetime.now(timezone.utc)
        due = now - timedelta(seconds=self.poll_seconds)
        with self.service.job_transaction() as session:
            job = session.scalar(select(ParseJob).join(
                FileRevision, ParseJob.revision_id == FileRevision.revision_id,
            ).join(SourceFile, FileRevision.file_id == SourceFile.file_id).where(
                ParseJob.allow_cloud.is_(True),
                SourceFile.withdrawn_at.is_(None),
                SourceFile.observation_error.is_(None),
                ParseJob.status.in_(_ACTIVE),
                or_(ParseJob.status.in_(("QUEUED", "RESERVING")), ParseJob.updated_at <= due),
            ).order_by(ParseJob.updated_at, ParseJob.job_id).limit(1))
            if job is None:
                return False, None
            if job.profile != self.profile or job.parse_profile_hash != self.profile_hash:
                self._update(session, job, "NEEDS_REVIEW", "PDF_PROFILE_CHANGED")
                return True, None
            if job.status == "RESERVING":
                # A crash could have happened after the remote POST succeeded.
                self._update(session, job, "NEEDS_REVIEW", "MINERU_SUBMISSION_UNKNOWN")
                return True, None
            if job.status != "QUEUED" and not job.remote_batch_id:
                self._update(session, job, "NEEDS_REVIEW", "MINERU_BATCH_UNKNOWN")
                return True, None
            if job.status != "QUEUED" and job.poll_count >= self.max_polls:
                state = "NEEDS_REVIEW" if job.status == "UPLOADING" else "FAILED"
                error = DOWNLOAD_RETRY if job.error_code == DOWNLOAD_RETRY else "MINERU_POLL_LIMIT"
                self._update(session, job, state, error)
                return True, None

            work = _Work(job.job_id, job.revision_id, job.status, job.remote_batch_id, job.page_count)
            job.updated_at = now
            if job.status == "QUEUED":
                job.status = "RESERVING"
                job.error_code = None
            else:
                job.poll_count += 1  # Persist attempts so restarting does not reset the limit.
            return True, work

    def _permit(self, job_id: str, session=None):
        if self._shutdown.is_set():
            raise KnowledgeError("WORKER_STOPPED", "PDF 处理已暂停。", 503)
        self.service.require_pdf_permission(job_id, session=session)

    def _source_bytes(self, work: _Work) -> bytes:
        with self.service.job_transaction() as session:
            revision = session.get(FileRevision, work.revision_id)
            if revision is None:
                raise KnowledgeError("REVISION_NOT_FOUND", "找不到任务绑定的源版本。", 404)
            session.expunge(revision)
        return self.service._snapshot_bytes(revision)

    def _submit(self, work: _Work):
        permit = lambda: self._permit(work.job_id)
        try:
            source = self._source_bytes(work)
        except KnowledgeError as error:
            if error.code == "SERVICE_NOT_READY":
                raise
            self._mark(work, "FAILED", error.code)
            return
        try:
            batch_id, upload_url = self.parser.reserve(work.job_id + ".pdf", work.job_id, permit)
        except KnowledgeError as error:
            if error.code in _PAUSE_CODES:
                self._mark(work, "QUEUED", error.code)
            elif error.code == "MINERU_REJECTED" or error.code in UNSENT_RETRY_CODES:
                self._mark(work, "FAILED", error.code)
            else:
                self._mark(work, "NEEDS_REVIEW", "MINERU_SUBMISSION_UNKNOWN")
            return
        except Exception:
            self._mark(work, "NEEDS_REVIEW", "MINERU_SUBMISSION_UNKNOWN")
            return

        self._mark(work, "UPLOADING", batch_id=batch_id)
        try:
            self.parser.upload(upload_url, source, permit)
        except KnowledgeError as error:
            if error.code in _PAUSE_CODES:
                # These local policy errors happen before the adapter sends the PUT.
                self._mark(work, "QUEUED", error.code, clear_batch=True)
            else:
                self._mark(work, "UPLOADING", error.code)
            return
        except Exception:
            self._mark(work, "UPLOADING", "MINERU_UPLOAD_UNKNOWN")
            return
        self._mark(work, "POLLING")

    def _poll(self, work: _Work):
        permit = lambda: self._permit(work.job_id)
        state = work.state
        try:
            response = self.parser.poll(work.batch_id, work.job_id, permit)
            remote = response["state"]
            if remote == "failed":
                self._mark(work, "FAILED", "MINERU_PARSE_FAILED")
                return
            if remote == "pending":
                # waiting-file does not establish whether the upload reached MinerU.
                if response.get("remote_state") in {"pending", "running", "converting"}:
                    state = "POLLING"
                self._mark(work, state)
                return
            if remote != "done":
                raise KnowledgeError("MINERU_PROTOCOL", "无法识别解析服务状态。", 502)
            state = "POLLING"
            try:
                parsed = self.parser.download(response["result_url"], work.page_count, permit)
            except KnowledgeError as error:
                if error.code in {"MINERU_NETWORK", "MINERU_REJECTED"}:
                    self._mark(work, "POLLING" if error.code == "MINERU_NETWORK" else "FAILED", DOWNLOAD_RETRY)
                    return
                raise
            artifact = validate_artifact(parsed, work.page_count)
        except KnowledgeError as error:
            if error.code == "SERVICE_NOT_READY":
                raise
            if error.code in _PAUSE_CODES or error.code == "MINERU_NETWORK":
                self._mark(work, state, error.code)
            else:
                self._mark(work, "FAILED", error.code)
            return
        except (KeyError, TypeError):
            self._mark(work, "FAILED", "MINERU_PROTOCOL")
            return

        try:
            self._publish(work, artifact)
        except KnowledgeError as error:
            if error.code == "SERVICE_NOT_READY":
                raise
            self._mark(work, state if error.code in _PAUSE_CODES else "FAILED", error.code)
        except OSError:
            self._mark(work, "FAILED", "PDF_ARTIFACT_WRITE_FAILED")

    def _mark(self, work: _Work, state: str, error: str | None = None, *,
              batch_id: str | None = None, clear_batch: bool = False):
        with self.service.job_transaction() as session:
            job = session.get(ParseJob, work.job_id)
            if batch_id is not None or clear_batch:
                job.remote_batch_id = batch_id
            if clear_batch:
                job.poll_count = 0
            if state == "POLLING" and job.error_code == DOWNLOAD_RETRY and error in {
                None, "MINERU_NETWORK", *_PAUSE_CODES,
            }:
                # A later status check failure cannot undo the completed-batch checkpoint.
                error = DOWNLOAD_RETRY
            self._update(session, job, state, error)

    def _update(self, session, job: ParseJob, state: str, error: str | None = None):
        job.status, job.error_code = state, error
        job.updated_at = datetime.now(timezone.utc)
        if state not in ("READY", "FAILED", "NEEDS_REVIEW") or job.parse_profile_hash != self.profile_hash:
            return
        revision = session.get(FileRevision, job.revision_id)
        if revision is not None:
            source = session.get(SourceFile, revision.file_id)
            if source is not None and source.withdrawn_at is None and source.observed_revision_id == job.revision_id:
                source.status = state  # Historical tasks never change the new revision pointer or status.

    def _publish(self, work: _Work, artifact: dict):
        # Check immutable input and authorization again before storing a parse result.
        self._source_bytes(work)
        with self.service.job_transaction() as session:
            job = session.get(ParseJob, work.job_id)
            self._permit(work.job_id, session=session)
            if (
                job.revision_id != work.revision_id
                or job.page_count != work.page_count
                or job.profile != self.profile
                or job.parse_profile_hash != self.profile_hash
            ):
                self._update(session, job, "NEEDS_REVIEW", "PDF_INPUT_CHANGED")
                return
            revision = session.get(FileRevision, job.revision_id)
            source = session.get(SourceFile, revision.file_id)
            view = session.scalar(select(ParsedView).where(
                ParsedView.revision_id == job.revision_id,
                ParsedView.parse_profile_hash == job.parse_profile_hash,
            ))
            if view is None:
                reference, sha256 = self.service.save_pdf_artifact(artifact)
                headings = artifact["headings"]
                title = PurePosixPath(source.relative_path).stem
                if headings:
                    title = headings[0].get("title") or title
                view = ParsedView(
                    view_id=str(uuid4()), revision_id=job.revision_id,
                    parse_profile_hash=job.parse_profile_hash, title=title,
                    headings=headings, status="PARSED", internal_output_ref=reference, output_sha256=sha256,
                )
                session.add(view)
                session.flush()
                for block in artifact["blocks"]:
                    location = {field: block[field] for field in ("block_id", "page", "bbox") if field in block}
                    session.add(EvidenceAnchor(
                        anchor_id=str(uuid4()), view_id=view.view_id, revision_id=job.revision_id, locator=location,
                    ))
                for visual in artifact.get("visuals", []):
                    session.add(EvidenceAnchor(
                        anchor_id=str(uuid4()), view_id=view.view_id, revision_id=job.revision_id,
                        locator={"visual_id": visual["visual_id"], "page": visual["page"]},
                    ))
            if (source.withdrawn_at is None and source.observed_revision_id == job.revision_id
                    and source.indexed_view_id != view.view_id):
                # Do not serve the previous view's index after re-parsing the same bytes.
                # A historical task must not invalidate another revision's current index.
                source.indexed_view_id = source.indexed_profile_hash = None
            job.view_id = view.view_id
            self._update(session, job, "READY")
