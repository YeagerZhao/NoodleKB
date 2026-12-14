"""Browser preparation with real snapshots, SQL and isolated provider doubles."""
from fastapi.testclient import TestClient

from test_hybrid_search import SyntheticEmbeddings
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER_KEY, app_for, create_client
from test_workbench_session import ORIGIN, OTHER, SAME, SESSION, login, login_with_models

SYNC = "/v1/workbench/sync"


def endpoint(file):
    return "/v1/workbench/sources/" + file["file_id"] + "/preparation"


def run(client, path, state, action):
    return client.post(path, headers=SAME, json=dict(action=action, revision_id=state["revision_id"],
                                                   view_id=state["view_id"]))


def test_preparation_scope_permissions_and_revision_change(database, roots):
    root, _ = roots
    for name in ("first", "second"):
        (root / (name + ".md")).write_text("# Title\n\n" + name, encoding="utf8")
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        service = client.app.state.service
        embeddings = SyntheticEmbeddings(service)
        embeddings.install()
        assert client.post(SYNC, headers=SAME).status_code == 401
        reader = create_client(client, "limited-reader")["Authorization"][7:]
        login(client, reader)
        assert client.post(SYNC, headers=SAME).status_code == 403
        login(client, OWNER_KEY)
        assert client.post(SYNC, headers=OTHER).status_code == 403
        assert client.put(SESSION + "/models", headers=SAME, json={"cloud": False}).is_success
        assert client.post(SYNC, headers=SAME).json()["success"] == 2
        first, second = [endpoint(file) for file in client.get("/v1/files").json()]
        state = client.get(first).json()
        assert not state["indexed"] and state["view_id"]
        indexed = run(client, first, state, "index").json()
        assert indexed["chunks"] and indexed["vectors"] == 0
        assert run(client, first, state, "embed").status_code == 403
        assert not client.get(second).json()["indexed"] and not embeddings.calls
        login_with_models(client)
        for _ in range(2):
            assert run(client, first, state, "embed").json()["vectors"] == indexed["chunks"]
        assert len(embeddings.calls) == 1
        (root / "first.md").write_text("# Changed\n\nupdated", encoding="utf8")
        client.post(SYNC, headers=SAME).raise_for_status()
        assert run(client, first, state, "embed").status_code == 409
        assert run(client, first, state, "index").status_code == 409
        new = client.get(first).json()
        assert new["revision_id"] != state["revision_id"] and not new["indexed"] and not new["vectors"]
        assert len(embeddings.calls) == 1
        login(client, reader)
        assert client.get(first).status_code == 403
        assert run(client, first, new, "index").status_code == 403


def test_pdf_sync_never_uploads_and_reuses_parse_job(database, roots):
    root, _ = roots
    (root / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        service = client.app.state.service
        client.app.state.pdf_parser = parser = FakeParser()
        login(client, OWNER_KEY)
        client.post(SYNC, headers=SAME).raise_for_status()
        path = endpoint(client.get("/v1/files").json()[0])
        state = client.get(path).json()
        job = state["parse"]
        assert not state["view_id"] and not job["allowed"]
        assert run(client, path, state, "parse").status_code == 403
        assert run(client, path, state, "index").status_code == 409
        login_with_models(client)
        for _ in range(2):
            accepted = run(client, path, state, "parse").json()["parse"]
            assert accepted["job_id"] == job["job_id"] and accepted["allowed"]
        complete(service, parser, job["job_id"])
        assert run(client, path, state, "parse").status_code == 409
        ready = client.get(path).json()
        assert ready["status"] == "READY" and not ready["indexed"]
        assert run(client, path, ready, "index").json()["chunks"] > 0
