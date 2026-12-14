"""Real PostgreSQL and real PDF bytes; every provider request stays in memory."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.api import create_app
from noodlekb.errors import KnowledgeError
from noodlekb.folder_sync import sync_folder
from noodlekb.jobs import PdfWorker
from noodlekb.models import EvidenceAnchor, ParseJob, ParsedView
from noodlekb.parsing.pdf import normalize_blocks
from noodlekb.service import FileService
from noodlekb.settings import Settings


FIXTURES = Path(__file__).resolve().parents[2] / "evals/fixtures/g0"


class FakeParser:
    """Exercise permission checks and normalization without a network transport."""

    def __init__(self, marker="first"):
        self.marker = marker
        self.calls = []

    def _call(self, name, policy):
        policy()
        self.calls.append(name)

    def reserve(self, filename, job_id, policy):
        self._call("reserve", policy)
        return "batch-" + job_id, "https://provider.invalid/upload"

    def upload(self, url, content, policy):
        self._call("upload", policy)
        assert content.startswith(b"%PDF-")

    def poll(self, batch_id, job_id, policy):
        self._call("poll", policy)
        return {"state": "done", "result_url": "https://provider.invalid/result.zip"}

    def download(self, url, page_count, policy):
        self._call("download", policy)
        rows = []
        for page in range(page_count):
            rows.extend([
                {"type": "text", "text_level": 1, "text": f"Chapter {page + 1}", "page_idx": page},
                {"type": "text", "text": f"{self.marker} evidence on page {page + 1}", "page_idx": page},
            ])
        return normalize_blocks(rows, page_count)


@pytest.fixture
def pdf_service(database, roots):
    knowledge, data = roots
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    service = FileService(database, knowledge, data)
    service.start()
    try:
        yield service, knowledge, data
    finally:
        service.stop()


def complete(service, parser, job_id):
    worker = PdfWorker(service, parser, poll_seconds=0)
    for _ in range(4):
        job = service.get_pdf_job(job_id)
        if job["status"] == "READY":
            return job
        worker.run_once()
    job = service.get_pdf_job(job_id)
    assert job["status"] == "READY", job
    return job


@pytest.mark.parametrize("code", ["MINERU_AUTH_FAILED", "MINERU_CONNECT_FAILED"])
def test_retry_after_reservation_failure_before_acceptance(pdf_service, code):
    service, _, _ = pdf_service
    job_id = service.sync_pdf("book.pdf", allow_cloud=True)["job_id"]

    class ExpiredCredential(FakeParser):
        def reserve(self, filename, job_id, policy):
            self._call("reserve", policy)
            raise KnowledgeError(code, "Test reservation failure.", 502)

    expired = ExpiredCredential()
    worker = PdfWorker(service, expired, poll_seconds=0)
    assert worker.run_once()
    failed = service.get_pdf_job(job_id)
    assert (failed["status"], failed["error_code"], expired.calls) == ("FAILED", code, ["reserve"])
    assert not worker.run_once()
    service.set_pdf_permission(job_id, False)
    with pytest.raises(KnowledgeError, match="外发授权"):
        service.retry_pdf_job(job_id)
    service.set_pdf_permission(job_id, True)
    assert service.retry_pdf_job(job_id)["status"] == "QUEUED"
    assert complete(service, FakeParser(), job_id)["status"] == "READY"
    with pytest.raises(KnowledgeError) as error:
        service.retry_pdf_job(job_id)
    assert error.value.code == "PDF_RETRY_UNAVAILABLE"


def test_revoked_after_reservation_resumes_confirmed_unsent_upload(database, pdf_service):
    service, _, _ = pdf_service
    job = service.sync_pdf("book.pdf", allow_cloud=True)

    class RevokeOnce(FakeParser):
        def reserve(self, filename, job_id, policy):
            self._call("reserve", policy)
            if self.calls == ["reserve"]:
                service.set_pdf_permission(job_id, False)
                return "unused-batch", "https://provider.invalid/unused"
            return "new-batch", "https://provider.invalid/new"

    parser = RevokeOnce()
    worker = PdfWorker(service, parser, poll_seconds=0)
    assert worker.run_once()
    paused = service.get_pdf_job(job["job_id"])
    assert paused["status"] == "QUEUED" and paused["error_code"] == "PDF_CLOUD_NOT_ALLOWED"
    assert parser.calls == ["reserve"] and not worker.run_once()
    with Session(database) as session:
        assert session.get(ParseJob, job["job_id"]).remote_batch_id is None
    service.set_pdf_permission(job["job_id"], True)
    assert complete(service, parser, job["job_id"])["status"] == "READY"
    assert parser.calls == ["reserve", "reserve", "upload", "poll", "download"]


def test_withdrawn_pdf_is_not_claimed_and_late_result_is_not_published(database, pdf_service):
    service, knowledge, _ = pdf_service
    path = knowledge / "book.pdf"
    job = service.sync_pdf("book.pdf", allow_cloud=True)

    class WithdrawDuringDownload(FakeParser):
        def download(self, url, page_count, policy):
            result = super().download(url, page_count, policy)
            path.unlink()
            assert sync_folder(service)["withdrawn"][0]["file_id"] == job["file_id"]
            return result

    parser = WithdrawDuringDownload()
    worker = PdfWorker(service, parser, poll_seconds=0)
    assert worker.run_once() and worker.run_once()
    assert not worker.run_once()
    saved = service.get_pdf_job(job["job_id"])
    assert saved["view_id"] is None and saved["error_code"] == "FILE_WITHDRAWN"
    with Session(database) as session:
        assert session.scalar(select(func.count()).select_from(ParsedView)) == 0
    with pytest.raises(KnowledgeError) as error:
        service.retry_pdf_job(job["job_id"])
    assert error.value.code == "FILE_WITHDRAWN"

    path.write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    queued = service.sync_pdf("book.pdf", allow_cloud=True)
    assert queued["job_id"] != job["job_id"]
    path.unlink()
    assert sync_folder(service)["withdrawn"][0]["file_id"] == queued["file_id"]
    assert not worker.run_once() and service.get_pdf_job(queued["job_id"])["status"] == "QUEUED"


@pytest.mark.parametrize("failure_code", ["MINERU_DOWNLOAD_RETRY", "MINERU_REJECTED", "MINERU_RESULT_LIMIT"])
def test_download_failure_resumes_same_batch_after_restart(pdf_service, failure_code):
    service, _, _ = pdf_service
    job_id = service.sync_pdf("book.pdf", allow_cloud=True)["job_id"]

    class UnavailableResult(FakeParser):
        def download(self, url, page_count, policy):
            self._call("download", policy)
            raise KnowledgeError("MINERU_NETWORK", "Test download interruption.", 502)

    offline = UnavailableResult()
    class UnavailableStatus(FakeParser):
        def poll(self, batch_id, job_id, policy):
            self._call("poll", policy)
            raise KnowledgeError("MINERU_NETWORK", "Test status interruption.", 502)

    worker = PdfWorker(service, offline, max_polls=2, poll_seconds=0)
    assert worker.run_once() and worker.run_once()
    task = service.get_pdf_job(job_id)
    assert (task["status"], task["error_code"]) == ("POLLING", "MINERU_DOWNLOAD_RETRY")
    restarted = PdfWorker(service, UnavailableStatus(), max_polls=2, poll_seconds=0)
    assert restarted.run_once() and restarted.run_once()
    assert service.get_pdf_job(job_id)["status"] == "FAILED"
    if failure_code != "MINERU_DOWNLOAD_RETRY":
        with service.job_transaction() as session:
            session.get(ParseJob, job_id).error_code = failure_code  # Old persisted task format.
    assert service.retry_pdf_job(job_id)["status"] == "POLLING"
    resumed = FakeParser()
    complete(service, resumed, job_id)
    assert resumed.calls == ["poll", "download"]
    with Session(service.engine) as session:
        assert session.get(ParseJob, job_id).remote_batch_id == "batch-" + job_id


def test_visual_anchors_and_explicit_image_save(database, roots):
    knowledge, data_root = roots
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    png = b"\x89PNG\r\n\x1a\n" + b"crop"

    class ImageParser(FakeParser):
        def download(self, url, page_count, policy):
            self._call("download", policy)
            result = normalize_blocks([
                {"type": "image", "page_idx": 2, "img_path": "images/crop.png"},
                {"type": "image", "page_idx": 3, "img_path": "images/other.png"},
            ], page_count, manifest_name="result_content_list.json", members={"images/crop.png", "images/other.png"})
            result["provider_manifest"] = {"sha256": "example"}
            return result

        def download_image(self, url, member, fingerprint, policy):
            self._call("image", policy)
            assert (member, fingerprint) == ("images/crop.png", "example")
            return png

    owner_key = "test-owner-" * 3
    settings = Settings(database.url.render_as_string(hide_password=False), knowledge, data_root, owner_key)
    parser = ImageParser()
    auth = {"Authorization": "Bearer " + owner_key}
    with TestClient(create_app(settings)) as client:
        client.app.state.pdf_parser = parser
        service = client.app.state.service
        submission = service.sync_pdf("book.pdf", allow_cloud=True)
        ready = complete(service, parser, submission["job_id"])
        base = f'/v1/files/{submission["file_id"]}'
        view_id = ready["view_id"]
        visual = client.get(base + "/read", params={"view_id": view_id, "page": 3}, headers=auth).json()
        assert visual["blocks"] == []
        assert visual["visuals"] == [{"visual_id": "p3-v1", "page": 3, "type": "image", "caption": "", "has_image": True}]
        with Session(service.engine) as session:
            anchor = session.scalar(select(EvidenceAnchor).where(
                EvidenceAnchor.view_id == view_id, EvidenceAnchor.locator["page"].as_integer() == 3,
            ))
            assert anchor.locator == {"visual_id": "p3-v1", "page": 3}
        request = {"view_id": view_id, "visual_id": "p3-v1"}
        assert not list((data_root / "snapshots").glob("*.pdf-image"))
        assert client.post(base + "/pdf-images", json=request).status_code == 401
        assert client.post("/v1/files/another/pdf-images", json=request, headers=auth).status_code == 404
        service.set_pdf_permission(ready["job_id"], False)
        assert client.post(base + "/pdf-images", json=request, headers=auth).status_code == 403
        assert parser.calls == ["reserve", "upload", "poll", "download"]
        service.set_pdf_permission(ready["job_id"], True)
        response = client.post(base + "/pdf-images", json=request, headers=auth)
        assert response.headers["content-type"] == "image/png" and response.content == png
        assert len(list((data_root / "snapshots").glob("*.pdf-image"))) == 1
        service.set_pdf_permission(ready["job_id"], False)
        assert client.post(base + "/pdf-images", json=request, headers=auth).content == png
        service.set_pdf_permission(ready["job_id"], True)
        (knowledge / "book.pdf").write_bytes(b"damaged")
        assert sync_folder(service)["errors"][0]["code"] == "PDF_INVALID"
        assert client.get(base + "/read", headers=auth).json()["code"] == "FILE_OBSERVATION_FAILED"
        assert client.get(base + "/read", params={"view_id": view_id, "page": 3}, headers=auth).json() == visual
        (knowledge / "book.pdf").unlink()
        assert sync_folder(service)["withdrawn"][0]["file_id"] == submission["file_id"]
        assert client.get(base + "/read", params={"view_id": view_id, "page": 3}, headers=auth).json() == visual
        assert client.post(base + "/pdf-images", json=request, headers=auth).content == png
        denied = client.post(base + "/pdf-images", json=request | {"visual_id": "p4-v2"}, headers=auth)
        assert denied.status_code == 409 and denied.json()["code"] == "FILE_WITHDRAWN"
        assert parser.calls == ["reserve", "upload", "poll", "download", "poll", "image"]


def test_pdf_permission_dedup_and_page_read(database, pdf_service):
    service, knowledge, _ = pdf_service
    first = service.sync_pdf("book.pdf")
    repeat = service.sync_pdf("book.pdf")
    assert first["job_id"] == repeat["job_id"]
    assert first["revision_id"] == repeat["revision_id"]
    assert first["allow_cloud"] is False
    parser = FakeParser()
    PdfWorker(service, parser, poll_seconds=0).run_once()
    assert parser.calls == []
    assert service.get_pdf_job(first["job_id"])["status"] == "QUEUED"
    with pytest.raises(KnowledgeError) as error:
        service.require_pdf_permission(first["job_id"])
    assert error.value.code == "PDF_CLOUD_NOT_ALLOWED"
    service.set_pdf_permission(first["job_id"], True)
    done = complete(service, parser, first["job_id"])
    assert parser.calls == ["reserve", "upload", "poll", "download"]
    result = service.read_revision(first["file_id"], view_id=done["view_id"], page=2)
    assert result["page_count"] == 4
    assert result["revision_id"] == first["revision_id"]
    assert "first evidence on page 2" in result["text"]
    assert result["blocks"] and all(block["page"] == 2 for block in result["blocks"])
    with Session(database) as session:
        assert session.scalar(select(func.count()).select_from(ParseJob)) == 1
    for selection in ({"page": 5}, {"line_start": 1}):
        with pytest.raises(KnowledgeError) as error:
            service.read_revision(first["file_id"], view_id=done["view_id"], **selection)
        assert error.value.code == "INVALID_RANGE"
    (knowledge / "copy.pdf").write_bytes((knowledge / "book.pdf").read_bytes())
    copy = service.sync_pdf("copy.pdf")
    assert copy["file_id"] != first["file_id"]
    assert copy["job_id"] != first["job_id"]


def test_pdf_polling_resumes_after_service_restart(database, pdf_service):
    service, knowledge, data = pdf_service
    job = service.sync_pdf("book.pdf", allow_cloud=True)
    parser = FakeParser()
    assert PdfWorker(service, parser, poll_seconds=0).run_once()
    pending = service.get_pdf_job(job["job_id"])
    assert pending["status"] == "POLLING"
    with Session(database) as session:
        assert session.get(ParseJob, job["job_id"]).remote_batch_id
    assert parser.calls == ["reserve", "upload"]
    service.stop()
    restarted = FileService(database, knowledge, data)
    restarted.start()
    try:
        done = complete(restarted, parser, job["job_id"])
        assert done["status"] == "READY"
        assert parser.calls.count("reserve") == 1 and parser.calls.count("upload") == 1
        assert "first evidence" in restarted.read_revision(job["file_id"], view_id=done["view_id"])["text"]
    finally:
        restarted.stop()


def test_pdf_permission_revoked_after_poll_prevents_download(pdf_service):
    service, _, _ = pdf_service
    job = service.sync_pdf("book.pdf", allow_cloud=True)

    class RevokeOnPoll(FakeParser):
        revoke = True

        def poll(self, batch_id, job_id, policy):
            result = super().poll(batch_id, job_id, policy)
            if self.revoke:
                service.set_pdf_permission(job_id, False)
            return result

    parser = RevokeOnPoll()
    worker = PdfWorker(service, parser, poll_seconds=0)
    worker.run_once()
    worker.run_once()
    paused = service.get_pdf_job(job["job_id"])
    assert paused["status"] == "POLLING" and paused["allow_cloud"] is False
    assert paused["error_code"] == "PDF_CLOUD_NOT_ALLOWED"
    assert parser.calls == ["reserve", "upload", "poll"]
    parser.revoke = False
    service.set_pdf_permission(job["job_id"], True)
    assert complete(service, parser, job["job_id"])["status"] == "READY"
    assert parser.calls == ["reserve", "upload", "poll", "poll", "download"]


@pytest.mark.parametrize("state,remote_id", [("RESERVING", None), ("UPLOADING", "known-batch")])
def test_pdf_uncertain_submission_is_not_reuploaded(database, pdf_service, state, remote_id):
    service, _, _ = pdf_service
    job = service.sync_pdf("book.pdf", allow_cloud=True)
    with Session(database) as session, session.begin():
        record = session.get(ParseJob, job["job_id"])
        record.status, record.remote_batch_id = state, remote_id
    parser = FakeParser()
    worker = PdfWorker(service, parser, poll_seconds=0)
    worker.run_once()
    recovered = service.get_pdf_job(job["job_id"])
    if remote_id is None:
        assert recovered["status"] == "NEEDS_REVIEW"
        assert parser.calls == []
    else:
        done = complete(service, parser, job["job_id"])
        assert done["status"] == "READY"
        assert "reserve" not in parser.calls and "upload" not in parser.calls


def test_pdf_new_revision_keeps_old_view_and_checks_artifact(database, pdf_service):
    service, knowledge, data = pdf_service
    first = service.sync_pdf("book.pdf", allow_cloud=True)
    old = complete(service, FakeParser("old"), first["job_id"])
    # A legal PDF comment after EOF changes source bytes without altering its page tree.
    path = knowledge / "book.pdf"
    path.write_bytes(path.read_bytes() + b"\n% new source revision\n")
    second = service.sync_pdf("book.pdf", allow_cloud=True)
    new = complete(service, FakeParser("new"), second["job_id"])
    assert second["file_id"] == first["file_id"]
    assert second["revision_id"] != first["revision_id"]
    assert "old evidence" in service.read_revision(first["file_id"], view_id=old["view_id"])["text"]
    assert "new evidence" in service.read_revision(first["file_id"], view_id=new["view_id"])["text"]
    with Session(database) as session:
        artifact_ref = session.get(ParsedView, old["view_id"]).internal_output_ref
    artifact = data / artifact_ref
    artifact.write_bytes(b"{}")
    with pytest.raises(KnowledgeError) as error:
        service.read_revision(first["file_id"], view_id=old["view_id"])
    assert error.value.code == "PARSE_OUTPUT_CORRUPTED"
    artifact.unlink()
    with pytest.raises(KnowledgeError) as error:
        service.read_revision(first["file_id"], view_id=old["view_id"])
    assert error.value.code == "PARSE_OUTPUT_MISSING"


def test_broken_pdf_is_rejected_before_creating_job(database, pdf_service):
    service, knowledge, _ = pdf_service
    (knowledge / "broken.pdf").write_bytes((FIXTURES / "edge/broken.pdf").read_bytes())
    with pytest.raises(KnowledgeError) as error:
        service.sync_pdf("broken.pdf", allow_cloud=True)
    assert error.value.code == "PDF_INVALID"
    with Session(database) as session:
        assert session.scalar(select(func.count()).select_from(ParseJob)) == 0
    assert service.list_files() == []


def test_pdf_http_routes_require_owner_and_return_page(database, roots):
    knowledge, data = roots
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    key = "pdf-test-owner-" + "x" * 32
    settings = Settings(database.url.render_as_string(hide_password=False), knowledge, data, key)
    headers = {"Authorization": f"Bearer {key}"}
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/sync-pdf", json={"relative_path": "book.pdf"}).status_code == 401
        response = client.post("/v1/sync-pdf", json={"relative_path": "book.pdf"}, headers=headers)
        assert response.status_code == 202, response.text
        job = response.json()
        route = f'/v1/pdf-jobs/{job["job_id"]}'
        assert client.get(route).status_code == 401
        assert client.get(route, headers=headers).json()["allow_cloud"] is False
        permission = route + "/permission"
        assert client.put(permission, json={"allow_cloud": True}).status_code == 401
        allowed = client.put(permission, json={"allow_cloud": True}, headers=headers)
        assert allowed.status_code == 200 and allowed.json()["allow_cloud"] is True
        service = client.app.state.service
        done = complete(service, FakeParser("http"), job["job_id"])
        result = client.get(f'/v1/files/{job["file_id"]}/read',
                            params={"view_id": done["view_id"], "page": 2}, headers=headers)
        assert result.status_code == 200
        assert "http evidence on page 2" in result.json()["text"]
        denied = client.put(permission, json={"allow_cloud": False}, headers=headers)
        assert denied.status_code == 200 and denied.json()["allow_cloud"] is False
