"""HTTP contracts over isolated PostgreSQL and synthetic Markdown/PDF sources."""

import os

import pytest
from fastapi.testclient import TestClient

from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER, app_for, create_client, grant


def markdown_source(client, roots, name="svm.md"):
    (roots[0] / name).write_bytes(b"# SVM\nSoft margin evidence.\nKernel evidence.\n")
    return client.app.state.service.sync_markdown(name)


def note_body(document, *, key="soft-margin", path="notes/svm/soft-margin.md", scope=None):
    return {
        "idempotency_key": key,
        "relative_path": path,
        "title": "Soft margin",
        "markdown": "# Soft margin\n\nA source-bound note.\n",
        "source_file_id": document["file_id"],
        "source_revision_id": document["revision_id"],
        "source_view_id": document["view_id"],
        "source_scope": scope if scope is not None else {"line_start": 1, "line_end": 3},
    }


def create_note(client, body):
    response = client.post("/v1/notes", headers=OWNER, json=body)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


@pytest.mark.skipif(os.name != "nt", reason="The first note editor requires Windows exclusive file handles.")
def test_http_notes_create_edit_history_and_idempotency(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        body = note_body(document)
        first = create_note(client, body)
        second_body = note_body(document, key="kernel", path="notes/svm/kernel.md") | {
            "title": "Kernel trick", "markdown": "# Kernel trick\n\nAnother note from SVM.\n",
        }
        second = create_note(client, second_body)
        assert first["note_id"] != second["note_id"]
        assert first["version"] == second["version"] == 1
        assert first["state"] == second["state"] == "COMPLETED"
        assert create_note(client, body) == first
        reused = client.post("/v1/notes", headers=OWNER, json=body | {"markdown": "Different request."})
        assert reused.status_code == 409

        edited_body = body | {
            "idempotency_key": "edit-soft-margin", "base_revision_id": first["revision_id"],
            "markdown": "# Soft margin\n\nA revised note.\n", "source_scope": {"line_start": 2, "line_end": 2},
        }
        route = f'/v1/notes/{first["note_id"]}'
        response = client.put(route, headers=OWNER, json=edited_body)
        assert response.status_code == 200, response.text
        edited = response.json()
        assert edited["note_id"] == first["note_id"] and edited["revision_id"] != first["revision_id"]
        assert edited["version"] == 2
        assert client.put(route, headers=OWNER, json=edited_body).json() == edited
        stale = client.put(route, headers=OWNER, json=edited_body | {"idempotency_key": "stale-base"})
        assert stale.status_code == 409
        assert create_note(client, body) == first  # Replay keeps the original receipt after a later edit.

        current = client.get(route, headers=OWNER)
        historical = client.get(route, headers=OWNER, params={"revision_id": first["revision_id"]})
        assert current.status_code == historical.status_code == 200
        assert current.json()["markdown"] == edited_body["markdown"]
        assert current.json()["source_scope"] == edited_body["source_scope"]
        assert historical.json()["markdown"] == body["markdown"]
        assert historical.json()["source_scope"] == body["source_scope"]
        assert (roots[0] / body["relative_path"]).read_text(encoding="utf-8") == edited_body["markdown"]
        untouched = client.get(f'/v1/notes/{second["note_id"]}', headers=OWNER).json()
        assert untouched["revision_id"] == second["revision_id"] and untouched["markdown"] == second_body["markdown"]

        operation_route = f'/v1/note-operations/{first["operation_id"]}'
        operation = client.get(operation_route, headers=OWNER)
        assert operation.status_code == 200
        assert operation.json()["state"] == "COMPLETED" and operation.json()["result"] == first
        assert "A source-bound note." not in operation.text and "payload" not in operation.json()
        assert client.post(operation_route + "/recover", headers=OWNER).json() == first
        applied = client.post(operation_route + "/cancel", headers=OWNER)
        assert applied.status_code == 409 and applied.json()["code"] == "NOTE_OPERATION_APPLIED"


def test_http_notes_require_authentication_and_owner_for_writes_and_operations(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        body = note_body(document)
        saved = create_note(client, body)
        reader = create_client(client, "note-reader")
        grant(client, "note-reader", document)
        note_route = f'/v1/notes/{saved["note_id"]}'
        operation_route = f'/v1/note-operations/{saved["operation_id"]}'
        edit = body | {"base_revision_id": saved["revision_id"]}
        requests = [
            ("post", "/v1/notes", body),
            ("put", note_route, edit),
            ("get", operation_route, None),
            ("post", operation_route + "/recover", None),
            ("post", operation_route + "/cancel", None),
        ]
        for method, route, payload in requests:
            kwargs = {"json": payload} if payload is not None else {}
            missing = client.request(method, route, **kwargs)
            denied = client.request(method, route, headers=reader, **kwargs)
            assert missing.status_code == 401, (method, route, missing.text)
            assert denied.status_code == 403 and denied.json()["code"] == "OWNER_REQUIRED"
        assert client.get(note_route).status_code == 401
        allowed = client.get(note_route, headers=reader)
        assert allowed.status_code == 200 and allowed.headers["cache-control"] == "no-store"
        assert client.get(operation_route, headers=OWNER).json()["state"] == "COMPLETED"
        assert client.post(operation_route + "/recover", headers=OWNER).json() == saved
        assert client.post(operation_route + "/cancel", headers=OWNER).status_code == 409


def test_http_note_reads_inherit_exact_source_grant_and_revocation(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        saved = create_note(client, note_body(document))
        reader = create_client(client, "source-reader")
        other = create_client(client, "other-reader")
        route = f'/v1/notes/{saved["note_id"]}'
        history = {"revision_id": saved["revision_id"]}
        assert client.get(route, headers=reader).status_code == 404
        grant(client, "source-reader", document)
        assert client.get(route, headers=reader).status_code == 200
        assert client.get(route, headers=reader, params=history).status_code == 200
        assert client.get(route, headers=other, params=history).status_code == 404

        # Updating the source does not move the note to the new revision or its grants.
        (roots[0] / "svm.md").write_bytes(b"# SVM\nNew source edition.\n")
        newer = client.app.state.service.sync_markdown("svm.md")
        grant(client, "other-reader", newer)
        assert client.get(route, headers=other).status_code == 404
        assert client.get(route, headers=reader).json()["source_revision_id"] == document["revision_id"]
        grant(client, "source-reader", document, allowed=False)
        assert client.get(route, headers=reader).status_code == 404
        assert client.get(route, headers=reader, params=history).status_code == 404
        grant(client, "source-reader", document)
        disabled = client.put("/v1/clients/source-reader/enabled", headers=OWNER, json={"enabled": False})
        assert disabled.status_code == 200
        assert client.get(route, headers=reader).status_code == 401
        assert client.get(route, headers=reader, params=history).status_code == 401


def test_http_note_request_validation_and_source_binding(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        other = markdown_source(client, roots, "other.md")
        body = note_body(document)
        malformed = [
            body | {"approved": True},
            {key: value for key, value in body.items() if key != "source_scope"},
            body | {"source_scope": []},
            body | {"source_scope": {"line_start": True, "line_end": 3}},
            body | {"source_file_id": other["file_id"]},
        ]
        for payload in malformed:
            response = client.post("/v1/notes", headers=OWNER, json=payload)
            assert response.status_code == 422, response.text
        assert not (roots[0] / body["relative_path"]).exists()
        saved = create_note(client, body)
        route = f'/v1/notes/{saved["note_id"]}'
        for payload in (body, body | {"base_revision_id": ""}, body | {"base_revision_id": saved["revision_id"], "extra": 1}):
            response = client.put(route, headers=OWNER, json=payload)
            assert response.status_code == 422 and response.json()["code"] == "INVALID_REQUEST"
        assert client.get(route, headers=OWNER, params={"revision_id": ""}).status_code == 422


def test_http_pdf_note_pins_view_and_validates_page_scope(database, roots):
    (roots[0] / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        submission = service.sync_pdf("book.pdf", allow_cloud=True)
        ready = complete(service, FakeParser(), submission["job_id"])
        body = note_body(ready, key="pdf-note", path="notes/pdf/page-two.md", scope={"page_start": 2, "page_end": 2})
        saved = create_note(client, body)
        read = client.get(f'/v1/notes/{saved["note_id"]}', headers=OWNER)
        assert read.status_code == 200
        assert read.json()["source_view_id"] == ready["view_id"]
        assert read.json()["source_scope"] == {"page_start": 2, "page_end": 2}
        invalid = body | {
            "idempotency_key": "pdf-out-of-range", "relative_path": "notes/pdf/invalid.md",
            "source_scope": {"page_start": 99999, "page_end": 99999},
        }
        response = client.post("/v1/notes", headers=OWNER, json=invalid)
        assert response.status_code == 400 and response.json()["code"] == "INVALID_RANGE"
        assert not (roots[0] / invalid["relative_path"]).exists()