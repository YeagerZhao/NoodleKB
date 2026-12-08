"""C0 browser auth through real local HTTP routes and isolated PostgreSQL."""
from fastapi.testclient import TestClient

from noodlekb.workbench_session import COOKIE
from test_generation_api import request_for, source_pdf
from test_note_generation import FakeGenerationModel
from test_read_access import OWNER, OWNER_KEY, app_for, create_client, grant

ORIGIN = "http://127.0.0.1:5173"
SESSION = "/v1/workbench/session"
SAME = {"Origin": ORIGIN}
OTHER = {"Origin": "http://127.0.0.1:5174"}


def login(client, credential, headers=SAME):
    return client.post(SESSION, headers=headers, json={"credential": credential})


def test_workbench_real_pdf_access_and_revocation(database, roots):
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        source = source_pdf(client, roots)
        reader = create_client(client, "workbench-reader")
        grant(client, "workbench-reader", source)
        file_id = source["file_id"]
        path = f"/v1/files/{file_id}/read"
        fixed = {k: source[k] for k in ("revision_id", "view_id")} | {"page": 1}
        preview = {"source_file_id": file_id, "document_kind": "lecture"}
        assert client.get(path, params=fixed).status_code == 401
        assert client.get("/v1/files").status_code == 401
        assert login(client, reader["Authorization"][7:], OTHER).status_code == 403
        assert login(client, reader["Authorization"][7:], {}).status_code == 403
        assert login(client, "not-valid").status_code == 401

        signed_in = login(client, reader["Authorization"][7:])
        assert signed_in.status_code == 200 and signed_in.json() == {"role": "reader"}
        cookie = signed_in.headers["set-cookie"]
        assert all(s in cookie for s in ("HttpOnly", "SameSite=strict", "Path=/v1"))
        assert reader["Authorization"][7:] not in signed_in.text + cookie
        assert client.get(SESSION).json() == {"role": "reader"}
        files = client.get("/v1/files")
        assert files.headers["cache-control"] == "no-store"
        assert [item["file_id"] for item in files.json()] == [file_id]
        assert client.get(path, params=fixed).status_code == 200
        assert client.post("/v1/note-generation/preview", headers=SAME, json=preview).status_code == 403
        assert client.post("/v1/note-generation", headers=SAME, json=request_for(source)).status_code == 403
        assert client.get(path, params=fixed, headers={"Authorization": "Bearer invalid"}).status_code == 401
        grant(client, "workbench-reader", source, allowed=False)
        assert client.get(path, params=fixed).status_code == 404
        assert client.get("/v1/files").json() == []
        grant(client, "workbench-reader", source)
        assert client.put("/v1/clients/workbench-reader/enabled", headers=OWNER, json={"enabled": False}).status_code == 200
        assert client.get(path, params=fixed).status_code == 401
        assert client.get(SESSION).status_code == 401


def test_owner_browser_preview_csrf_cookie_scope_and_logout(database, roots):
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()
        preview = {"source_file_id": source["file_id"], "document_kind": "lecture"}
        assert login(client, OWNER_KEY).json() == {"role": "owner"}
        issued = client.cookies.get(COOKIE)
        assert issued and issued != OWNER_KEY
        assert login(client, OWNER_KEY).status_code == 200
        assert client.cookies.get(COOKIE) != issued
        headers = {"Cookie": f"{COOKIE}={issued}"}
        assert client.get(SESSION, headers=headers).status_code == 401
        for origin in (OTHER, {}):
            assert client.post("/v1/note-generation/preview", headers=origin, json=preview).status_code == 403
        accepted = client.post("/v1/note-generation/preview", headers=SAME, json=preview)
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["source"]["revision_id"] == source["revision_id"]
        assert client.post("/v1/clients", headers=SAME, json={"client_id": "not-allowed"}).status_code == 401
        assert client.post("/v1/note-generation", headers=SAME, json=request_for(source)).status_code == 422
        assert client.post("/v1/note-generation", headers=OTHER, json=request_for(source)).status_code == 403
        assert client.post("/v1/note-generation", headers={}, json=request_for(source)).status_code == 403
        submission = request_for(source, document_kind="lecture", preview_hash=accepted.json()["preview_hash"])
        first = client.post("/v1/note-generation", headers=SAME, json=submission)
        assert first.status_code == 202, first.text
        second = client.post("/v1/note-generation", headers=OWNER, json=submission)
        assert second.status_code == 202 and second.json()["job_id"] == first.json()["job_id"]
        restored = client.get("/v1/note-generation", params={"idempotency_key": submission["idempotency_key"]})
        assert restored.json()["job_id"] == first.json()["job_id"]
        task = "/v1/note-generation/" + first.json()["job_id"]
        assert client.app.state.generation.run(first.json()["job_id"])["state"] == "COMPLETED"
        timing = client.get(task).json()["timing"]
        assert timing["active"] is None
        assert [stage["key"] for stage in timing["stages"]] == ["source", "plan", "writing", "review", "figures", "save"]
        assert all(stage["seconds"] >= 0 for stage in timing["stages"])
        assert client.get(task).json()["timing"] == timing
        assert client.delete(SESSION, headers=OTHER).status_code == 403
        assert client.get(SESSION).status_code == 200
        assert client.get(SESSION, headers={"Host": "public.invalid"}).status_code == 403
        assert client.get(SESSION, headers={"Host": "127.0.0.1:5174"}).status_code == 401
        current = client.cookies.get(COOKIE)
        assert client.delete(SESSION, headers=SAME).status_code == 204
        assert client.get("/v1/files").status_code == 401
        assert client.get(SESSION, headers={"Cookie": f"{COOKIE}={current}"}).status_code == 401
