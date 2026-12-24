"""One browser confirmation admits independently idempotent project jobs."""
from uuid import uuid4

from sqlalchemy import select

from noodlekb.generation_models import GenerationJob
from test_generation_api import FIXTURES, FakeGenerationModel, FakeParser, complete
from test_model_loop_pg import DecisionModel
from test_workbench_chat import body, client_for
from test_workbench_chat_generation import GEN, ask
from test_workbench_session import COOKIE, ORIGIN, SAME, login_with_models


def project_pdfs(client, roots):
    login_with_models(client)
    project = client.post("/v1/workbench/projects", headers=SAME, json={"workspace": "课程", "name": "A"}).json()
    client.app.state.generation.model = FakeGenerationModel()
    service = client.app.state.service
    items = []
    for name in ("one", "two"):
        path = f"{project['prefix']}/{name}.pdf"
        (roots[0] / path).write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes() + name.encode())
        job = service.sync_pdf(path, allow_cloud=True)
        source = complete(service, FakeParser(name), job["job_id"])
        preview = client.post(GEN + "/preview", headers=SAME, json={
            "source_file_id": source["file_id"], "document_kind": "lecture"}).json()
        refs = {k: source[k] for k in ("file_id", "revision_id", "view_id")}
        items.append(dict(refs, document_kind="lecture", preview_hash=preview["preview_hash"],
                          relative_path=f"notes/{name}.md"))
    return project["id"], items


def test_confirm_chat_batch_replays_the_same_jobs_and_protects_the_selected_scope(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_generation"})
    with client_for(database, roots, model) as client:
        project, items = project_pdfs(client, roots)
        turn = ask(client, body("two-notes", items, "给这两份课件生成笔记") |
                   {"project_id": project, "allow_generation_cloud": True}, SAME)
        assert len(turn["result"]["batch_sources"]) == 2, turn
        payload = dict(turn=turn["turn_id"], items=items, allow_text_cloud=True)

        def submit(**overrides):
            return client.post(GEN + "/batch", headers=SAME, json=payload | overrides)

        assert submit(allow_text_cloud=False).status_code == 403
        assert submit(items=[items[0], items[1] | {"relative_path": "notes/ONE.md"}]).status_code == 409
        assert submit(turn=str(uuid4())).json()["items"][0]["code"] == "PROJECT_SCOPE"
        first = submit()
        assert first.status_code == 202, first.text
        keys = [f"batch:{turn['turn_id']}:{row['file_id']}" for row in items]
        ids = [client.get(GEN, headers=SAME, params={"idempotency_key": key}).json()["job_id"] for key in keys]
        assert len(set(ids)) == 2
        assert [r["job"]["job_id"] for r in submit().json()["items"]] == ids
        changed = submit(items=[items[0] | {"relative_path": "notes/another.md"}]).json()["items"][0]
        assert changed["code"] == "IDEMPOTENCY_CONFLICT"
        with database.connect() as connection:
            assert set(connection.scalars(select(GenerationJob.job_id))) == set(ids)


def test_batch_keeps_valid_jobs_and_rechecks_preview_before_enqueuing_the_rest(database, roots):
    with client_for(database, roots) as client:
        project, items = project_pdfs(client, roots)
        payload = dict(turn=f"manual:{project}:{uuid4()}", allow_text_cloud=True, items=items)
        invalid = [items[0] | {"preview_hash": "0" * 64}, items[1]]
        rejected, accepted = client.post(GEN + "/batch", headers=SAME, json=payload | {"items": invalid}).json()["items"]
        assert rejected["code"] == "GENERATION_PREVIEW_CHANGED"
        assert accepted["job"]["state"] == "QUEUED"
        jobs = client.post(GEN + "/batch", headers=SAME, json=payload).json()["items"]
        assert jobs[0]["job"]["state"] == "QUEUED"
        assert jobs[1]["job"]["job_id"] == accepted["job"]["job_id"]
        retry = payload | {"turn": f"manual:{project}:{uuid4()}"}
        result = client.post(GEN + "/batch", headers=SAME, json=retry).json()["items"]
        assert all(row["code"] == "BATCH_NOTE_EXISTS" for row in result)


def test_logout_mid_batch_stops_new_jobs_and_preserves_first_receipt(database, roots, monkeypatch):
    with client_for(database, roots) as client:
        project, items = project_pdfs(client, roots)
        payload = dict(turn=f"manual:{project}:{uuid4()}", allow_text_cloud=True, items=items)
        generation = client.app.state.generation
        submit = generation.submit_pdf

        def logout_after_acceptance(*args, **kwargs):
            receipt = submit(*args, **kwargs)
            client.app.state.browser_sessions.revoke(client.cookies[COOKIE], ORIGIN)
            return receipt

        with monkeypatch.context() as patch:
            patch.setattr(generation, "submit_pdf", logout_after_acceptance)
            assert client.post(GEN + "/batch", headers=SAME, json=payload).status_code == 401
        with database.connect() as connection:
            first = connection.scalars(select(GenerationJob.job_id)).one()
        login_with_models(client)
        result = client.post(GEN + "/batch", headers=SAME, json=payload).json()["items"]
        assert result[0]["job"]["job_id"] == first and result[1]["job"]["job_id"] != first
