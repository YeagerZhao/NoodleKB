import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb import folder_sync
from noodlekb.api import create_app
from noodlekb.errors import KnowledgeError
from noodlekb.jobs import PdfWorker
from noodlekb.models import FileRevision, ParseJob, SourceFile
from noodlekb.settings import Settings

FIXTURES = Path(__file__).resolve().parents[2] / "evals/fixtures/g0"
PDF = FIXTURES / "source/reading-guide.pdf"
OWNER = "folder-sync-test-owner-" * 2
AUTH = {"Authorization": f"Bearer {OWNER}"}
SYNC = "/v1/folder-sync"


def _client(database, knowledge, data):
    settings = Settings(database.url.render_as_string(hide_password=False), knowledge, data, OWNER)
    return TestClient(create_app(settings))


def _sync(client):
    response = client.post(SYNC, headers=AUTH)
    assert response.status_code == 200, response.json()
    return response.json()


def _counts(database):
    with Session(database) as session:
        return tuple(session.scalar(select(func.count()).select_from(model))
                     for model in (SourceFile, FileRevision, ParseJob))


def test_three_syncs_keep_ids_and_old_markdown(database, roots):
    knowledge, data = roots
    course = knowledge / "课程"
    course.mkdir()
    guide = course / "review.md"
    guide.write_bytes(b"# First\n\nOld details.")
    (course / "Slides.PDF").write_bytes(PDF.read_bytes())

    with _client(database, knowledge, data) as client:
        assert client.post(SYNC).status_code == 401
        assert _counts(database) == (0, 0, 0)
        first = _sync(client)
        assert (first["status"], first["success_count"], first["failed_count"]) == ("completed", 2, 0)
        assert [item["relative_path"] for item in first["files"]] == ["课程/Slides.PDF", "课程/review.md"]
        pdf, markdown = first["files"]
        assert [item["outcome"] for item in first["files"]] == ["created", "created"]
        assert _counts(database) == (2, 2, 1)
        assert {file["visibility"] for file in client.get("/v1/files", headers=AUTH).json()} == {"PRIVATE"}
        job = client.get(f'/v1/pdf-jobs/{pdf["job_id"]}', headers=AUTH).json()
        assert job["status"] == "QUEUED" and job["allow_cloud"] is False
        assert not PdfWorker(client.app.state.service, object()).run_once()
        unavailable = client.get(f'/v1/files/{pdf["file_id"]}/read', headers=AUTH)
        assert unavailable.status_code == 409 and unavailable.json()["code"] == "PDF_NOT_READY"

        second = _sync(client)
        assert second["files"] == [dict(item, outcome="unchanged") for item in first["files"]]
        assert _counts(database) == (2, 2, 1)

        guide.write_bytes(b"# Second\n\nNew details.")
        current_pdf, current_md = _sync(client)["files"]
        assert current_pdf == dict(pdf, outcome="unchanged")
        assert current_md["outcome"] == "updated" and current_md["file_id"] == markdown["file_id"]
        assert current_md["revision_id"] != markdown["revision_id"]
        assert _counts(database) == (2, 3, 1)
        path = f'/v1/files/{markdown["file_id"]}/read'
        assert client.get(path, headers=AUTH).json()["text"] == "# Second\n\nNew details."
        old = client.get(path, params={"revision_id": markdown["revision_id"]}, headers=AUTH)
        assert old.json()["text"] == "# First\n\nOld details."

        for route, relative in (("sync-markdown", "课程/review.md"), ("sync-pdf", "课程/Slides.PDF")):
            single = client.post(f"/v1/{route}", json={"relative_path": relative}, headers=AUTH)
            assert single.status_code in (200, 202) and "outcome" not in single.json()


def test_unsupported_excluded_and_partial_scan(database, roots, monkeypatch):
    knowledge, _ = roots
    data = knowledge / "custom-data"
    with _client(database, knowledge, data) as client:
        # The configured data directory exists at startup but an empty scan stays empty.
        empty = _sync(client)
        assert empty["status"] == "completed"
        assert [empty[key] for key in ("processed_count", "failed_count", "unsupported_file_count")] == [0, 0, 0]
        (knowledge / "readme.md").write_text("# Good", encoding="utf-8")
        (knowledge / "bad-heading.md").write_bytes(b"# Bad\0heading")
        (knowledge / "broken.pdf").write_bytes(b"not a PDF")
        (knowledge / "readme.txt").touch()
        (knowledge / "doc.docx").touch()
        (knowledge / ".git").mkdir()
        (knowledge / ".git" / "internal.txt").touch()
        (data / "internal.md").write_text("# Internal", encoding="utf-8")
        blocked = knowledge / "blocked"
        blocked.mkdir()
        scan = folder_sync.scandir

        def deny_subdirectory(path):
            if path == blocked:
                raise PermissionError
            return scan(path)

        monkeypatch.setattr(folder_sync, "scandir", deny_subdirectory)
        result = _sync(client)
        assert result["status"] == "partial"
        assert (result["processed_count"], result["success_count"], result["failed_count"]) == (3, 1, 3)
        assert result["unsupported_file_count"] == 2
        assert [item["relative_path"] for item in result["files"]] == ["readme.md"]
        assert [(item["relative_path"], item["code"]) for item in result["errors"]] == [
            ("bad-heading.md", "INVALID_MARKDOWN_CONTENT"),
            ("blocked", "DIRECTORY_UNREADABLE"), ("broken.pdf", "PDF_INVALID"),
        ]
        assert _counts(database) == (1, 1, 0)


def test_service_unavailable_stops_processing(database, roots, monkeypatch):
    knowledge, data = roots
    for name in ("a.md", "b.md"):
        (knowledge / name).write_text("# File", encoding="utf-8")
    with _client(database, knowledge, data) as client:
        attempted = []

        def unavailable(relative_path, **kwargs):
            attempted.append(relative_path)
            raise KnowledgeError("SERVICE_NOT_READY", "Test service is unavailable.", 503)

        monkeypatch.setattr(client.app.state.service, "sync_markdown", unavailable)
        response = client.post(SYNC, headers=AUTH)
        assert response.status_code == 503 and response.json()["code"] == "SERVICE_NOT_READY"
        assert attempted == ["a.md"] and _counts(database) == (0, 0, 0)


def test_scan_preserves_old_pdf_permission_but_new_revision_needs_consent(database, roots):
    knowledge, data = roots
    pdf = knowledge / "reading.pdf"
    pdf.write_bytes(PDF.read_bytes())
    with _client(database, knowledge, data) as client:
        initial, = _sync(client)["files"]
        service = client.app.state.service
        service.set_pdf_permission(initial["job_id"], True)
        assert service.get_pdf_job(_sync(client)["files"][0]["job_id"])["allow_cloud"] is True
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(pdf)
        current, = _sync(client)["files"]
        assert current["outcome"] == "updated" and current["file_id"] == initial["file_id"]
        assert current["job_id"] != initial["job_id"] and current["revision_id"] != initial["revision_id"]
        assert service.get_pdf_job(current["job_id"])["allow_cloud"] is False
        assert service.get_pdf_job(initial["job_id"])["allow_cloud"] is True


def _junction(path, target):
    env = os.environ | {"NOODLE_TEST_LINK": str(path), "NOODLE_TEST_TARGET": str(target)}
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:NOODLE_TEST_LINK "
         "-Target $env:NOODLE_TEST_TARGET | Out-Null"],
        env=env, capture_output=True, check=True, timeout=15,
    )
    assert path.is_junction()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction coverage")
@pytest.mark.parametrize("target_inside", [False, True])
def test_windows_junction_is_ignored_and_rechecked(database, roots, tmp_path, monkeypatch, target_inside):
    knowledge, data = roots
    destination = (knowledge if target_inside else tmp_path) / "target"
    destination.mkdir()
    (destination / "reading.md").write_text("# Target", encoding="utf-8")
    static = knowledge / "static"
    candidate = knowledge / "candidate"
    candidate.mkdir()
    (candidate / "reading.md").write_text("# Before", encoding="utf-8")
    _junction(static, destination)
    discover = folder_sync._discover

    def replace_after_discovery(service, errors):
        result = discover(service, errors)
        (candidate / "reading.md").unlink()
        candidate.rmdir()
        _junction(candidate, destination)
        return result

    try:
        monkeypatch.setattr(folder_sync, "_discover", replace_after_discovery)
        with _client(database, knowledge, data) as client:
            result = _sync(client)
            assert result["status"] == "partial" and result["unsupported_file_count"] == 0
            assert [(item["relative_path"], item["code"]) for item in result["errors"]] == [
                ("candidate/reading.md", "PATH_OUT_OF_SCOPE"),
            ]
            expected = ["target/reading.md"] if target_inside else []
            assert [item["relative_path"] for item in result["files"]] == expected
    finally:
        if candidate.is_junction():
            candidate.rmdir()
        static.rmdir()
