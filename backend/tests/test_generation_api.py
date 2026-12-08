"""Owner-only async generation API over an isolated PostgreSQL schema."""
from fastapi.testclient import TestClient

from test_note_generation import FakeGenerationModel
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER, app_for, create_client


def source_pdf(client, roots):
    (roots[0] / "lecture.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    service = client.app.state.service
    submitted = service.sync_pdf("lecture.pdf", allow_cloud=True)
    return complete(service, FakeParser(), submitted["job_id"])


def request_for(source, **changes):
    return {"source_file_id": source["file_id"], "relative_path": "notes/lecture.md",
            "idempotency_key": "api-lecture"} | changes


def test_generation_http_submit_lookup_state_and_replay(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        generation = client.app.state.generation
        model = FakeGenerationModel()
        generation.model = model
        body = request_for(source)
        queued = client.post("/v1/note-generation", headers=OWNER, json=body)
        assert queued.status_code == 202, queued.text
        assert queued.headers["cache-control"] == "no-store"
        job = queued.json()
        assert job["state"] == "QUEUED" and model.calls == []
        route = f'/v1/note-generation/{job["job_id"]}'
        assert client.get(route, headers=OWNER).json()["job_id"] == job["job_id"]
        by_key = client.get("/v1/note-generation", headers=OWNER, params={"idempotency_key": body["idempotency_key"]})
        assert by_key.status_code == 200 and by_key.json()["job_id"] == job["job_id"]
        assert client.post("/v1/note-generation", headers=OWNER, json=body).json()["job_id"] == job["job_id"]
        conflict = client.post("/v1/note-generation", headers=OWNER, json=body | {"relative_path": "notes/other.md"})
        assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
        done = generation.run(job["job_id"])
        assert done["state"] == "COMPLETED", done
        current = client.get(route, headers=OWNER)
        assert current.status_code == 200 and current.headers["cache-control"] == "no-store"
        assert current.json()["result"] == done["result"]
        assert "first evidence on page" not in current.text
        assert "material" not in current.json() and "input" not in current.json()
        note = client.get(f'/v1/notes/{done["result"]["note_id"]}', headers=OWNER)
        assert note.status_code == 200 and note.json()["source_view_id"] == source["view_id"]


def test_generation_api_owner_gate_for_submit_lookup_status_and_resume(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()
        body = request_for(source)
        created = client.post("/v1/note-generation", headers=OWNER, json=body)
        assert created.status_code == 202, created.text
        job_id = created.json()["job_id"]
        reader = create_client(client, "generation-reader")
        requests = [("POST", "/v1/note-generation", {"json": body}),
                    ("GET", "/v1/note-generation", {"params": {"idempotency_key": "api-lecture"}}),
                    ("GET", f"/v1/note-generation/{job_id}", {}),
                    ("POST", f"/v1/note-generation/{job_id}/resume", {})]
        for method, route, kwargs in requests:
            missing = client.request(method, route, **kwargs)
            denied = client.request(method, route, headers=reader, **kwargs)
            assert missing.status_code == 401, (method, route, missing.text)
            assert denied.status_code == 403 and denied.json()["code"] == "OWNER_REQUIRED", denied.text


def test_generation_api_without_model_is_explicitly_unavailable(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        assert client.app.state.generation.model is None
        response = client.post("/v1/note-generation", headers=OWNER, json=request_for(source))
        assert response.status_code == 503, response.text
        assert response.json()["code"] == "GENERATION_MODEL_UNAVAILABLE"
        assert not (roots[0] / "notes/lecture.md").exists()


def test_generation_api_rejects_client_generated_provenance_and_missing_fields(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()
        body = request_for(source)
        for payload in (body | {"approved": True}, body | {"manifest": {}}, body | {"model_profile_hash": "fake"},
                        {key: value for key, value in body.items() if key != "source_file_id"}):
            result = client.post("/v1/note-generation", headers=OWNER, json=payload)
            assert result.status_code == 422 and result.json()["code"] == "INVALID_REQUEST"
        assert not (roots[0] / "notes/lecture.md").exists()

def test_pdf_output_preview_is_owner_only_and_does_not_require_model(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        assert client.app.state.generation.model is None
        route = "/v1/note-generation/preview"
        body = {"source_file_id": source["file_id"], "document_kind": "paper"}
        reader = create_client(client, "preview-reader")
        assert client.post(route, headers=reader, json=body).status_code == 403
        result = client.post(route, headers=OWNER, json=body)
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        preview = result.json()
        assert preview["document_kind"] == "paper" and preview["state"] == "PLANNED"
        assert len(preview["outputs"]) == 1
        assert preview["source"]["view_id"] == source["view_id"]
        assert client.post(route, headers=OWNER, json=body).json() == preview
        assert client.post(route, headers=OWNER, json=body | {"document_kind": "other"}).status_code == 422

