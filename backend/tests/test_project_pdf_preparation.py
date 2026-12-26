"""A generation request may identify an unparsed PDF, never use it as evidence."""
from sqlalchemy import select

from noodlekb.generation_models import GenerationJob
from test_generation_api import FakeGenerationModel
from test_model_loop_pg import DecisionModel
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_project_eligibility import ref, submit
from test_workbench_chat import BASE, client_for, public
from test_workbench_chat_generation import GEN, ask, body
from test_workbench_preparation import endpoint, run
from test_workbench_session import SAME, login_with_models


def register(client, roots, course, name):
    path = course["prefix"] + "/" + name
    (roots[0] / path).write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes() + name.encode())
    return client.app.state.service.sync_pdf(path, allow_cloud=False)


def course(client, name="课程"):
    response = client.post("/v1/workbench/projects", headers=SAME, json={"workspace": "复习", "name": name})
    assert response.is_success, response.text
    return response.json()


def test_unparsed_pdf_has_a_separate_confirmation_then_reuses_the_same_turn_for_batch(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_generation", "generation_intent": "new"})
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        client.app.state.generation.model = FakeGenerationModel()
        client.app.state.pdf_parser = parser = FakeParser()
        project = course(client)
        pdf = register(client, roots, project, "线性模型.pdf")
        outside = register(client, roots, course(client, "项目外"), "隔壁.pdf")
        request = body("write", question="给刚加进来的线性模型做一份复习笔记") | dict(project_id=project["id"])
        turn = ask(client, request, SAME)
        assert turn["status"] == "task_status" and turn["source_count"] == 0, turn
        assert model.steps[0]["context"]["unparsed_pdfs"] == ["线性模型.pdf"]
        assert "search_knowledge" not in model.steps[0]["available_actions"]
        assert "batch_sources" not in turn["result"]
        assert "线性模型.pdf" in turn["result"]["project_message"] and "隔壁" not in turn["result"]["project_message"]
        assert turn["result"]["trace"]["termination"] == "waiting"
        source, = turn["result"]["prepare_sources"]
        assert source == dict(file_id=pdf["file_id"], revision_id=pdf["revision_id"],
                              relative_path=project["prefix"] + "/线性模型.pdf", kind="PDF")
        route = f"{BASE}/turns/{turn['turn_id']}/continue-project"
        assert client.post(route, headers=SAME).status_code == 409
        assert not service.get_pdf_job(pdf["job_id"])["allow_cloud"] and not parser.calls
        state = client.get(endpoint(pdf)).json()
        assert run(client, endpoint(pdf), state, "parse").json()["parse"]["allowed"]
        prepared = complete(service, parser, pdf["job_id"])
        # A late arrival and a different project are never added to the selection.
        later = register(client, roots, project, "later.pdf")
        ready = client.post(route, headers=SAME)
        assert ready.is_success, ready.text
        result = ready.json()["result"]
        assert "prepare_sources" not in result
        candidate, = result["batch_sources"]
        assert ref(candidate) == ref(prepared) and candidate["generation_intent"] == "new"
        assert client.post(route, headers=SAME).json() == ready.json()
        assert ask(client, request, SAME) == ready.json()
        assert not any(service.get_pdf_job(item["job_id"])["allow_cloud"] for item in (later, outside))
        with database.connect() as db:
            assert db.scalar(select(GenerationJob.job_id)) is None
        preview = client.post(GEN + "/preview", headers=SAME, json={
            "source_file_id": pdf["file_id"], "document_kind": "lecture"}).json()
        output = ref(candidate) | dict(relative_path="notes/linear.md", document_kind="lecture",
                                       preview_hash=preview["preview_hash"])
        accepted = submit(client, turn, output)[0]["job"]
        assert submit(client, turn, output)[0]["job"]["job_id"] == accepted["job_id"]


def test_mixed_selection_cannot_prepare_changed_original_or_silently_drop_it(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_generation"})
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        client.app.state.pdf_parser = parser = FakeParser()
        project = course(client)
        ready = register(client, roots, project, "first.pdf")
        service.set_pdf_permission(ready["job_id"], True)
        parsed = complete(service, parser, ready["job_id"])
        pending = register(client, roots, project, "second.pdf")
        request = body("mixed", question="两份课件都准备一份笔记") | dict(project_id=project["id"])
        turn = ask(client, request, SAME)
        assert "batch_sources" not in turn["result"]
        sources = {s["file_id"]: s for s in turn["result"]["prepare_sources"]}
        assert sources[ready["file_id"]]["view_id"] == parsed["view_id"]
        assert "view_id" not in sources[pending["file_id"]]
        state = client.get(endpoint(pending)).json()
        name = sources[pending["file_id"]]["relative_path"]
        path = roots[0] / name
        path.write_bytes(path.read_bytes() + b"changed")
        assert run(client, endpoint(pending), state, "parse").status_code == 409
        assert not service.get_pdf_job(pending["job_id"])["allow_cloud"]
        service.sync_pdf(name, allow_cloud=False)
        result = public(client, turn, SAME)
        assert result["status"] == "forbidden" and result["result"] is None
        response = client.post(f"{BASE}/turns/{turn['turn_id']}/continue-project", headers=SAME)
        assert response.status_code in {403, 409}
