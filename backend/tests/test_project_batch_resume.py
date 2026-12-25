"""A project receipt scopes the subsequent batch preview, never a generation grant."""
from time import monotonic, sleep

import pytest
from sqlalchemy import select

from noodlekb.access import Actor, OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.generation_models import GenerationJob
from noodlekb.project_chat import batch_after_project
from noodlekb.project_scope import get_project
from noodlekb.projects import get_run
from noodlekb.workbench_agent_execution import task_graph
from test_generation_batch import project_pdfs
from test_model_loop_pg import DecisionModel
from test_note_api import create_note, note_body
from test_pdf_ingest import FakeParser, complete
from test_project_preparation import add_vectors
from test_workbench_chat import BASE, body, client_for, public
from test_workbench_chat_generation import ask
from test_workbench_session import SAME


def test_batch_selection_is_not_a_grant_for_all_checked_pdfs(database, roots):
    class SelectModel(DecisionModel):
        def invoke(self, task, data, *, guard):
            if task != "project_select":
                return super().invoke(task, data, guard=guard)
            guard()
            if data["previous_selection"]:
                selected = data["previous_selection"]
            else:
                selected = [row["number"] for row in data["documents"] if row["name"] != "two.pdf"]
            return dict(selected=selected), {"total_tokens": 15}

    with client_for(database, roots, SelectModel(lambda _: {"action": "prepare_generation"})) as client:
        pid, items = project_pdfs(client, roots)
        args = dict(project_id=pid, allow_generation_cloud=True)
        first = ask(client, body("list", items, "two.pdf 先不做，剩下哪些还没生成笔记？") | args, SAME)
        second = ask(client, body("follow", items, "就按刚才那批来。", first["thread_id"]) | args, SAME)
        for result in (first["result"], second["result"]):
            assert [r["file_id"] for r in result["batch_sources"]] == [items[0]["file_id"]]
            assert "one.pdf" in result["project_message"] and "two.pdf" not in result["project_message"]
        with database.connect() as db:
            assert db.scalar(select(GenerationJob.job_id)) is None


def test_prepare_then_batch_rechecks_original_scope_and_skips_saved_notes(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_project", "mode": "index", "then": "batch"})
    with client_for(database, roots, model) as client:
        pid, items = project_pdfs(client, roots)
        service = client.app.state.service
        prefix = get_project(service, pid)["prefix"]
        add_vectors(service, [])
        turn = ask(client, body("follow", question="建立索引，给缺笔记的课件生成笔记，等我确认。") |
                   {"project_id": pid, "allow_generation_cloud": True}, SAME)
        assert turn["result"]["project_proposal"]["then_batch"], turn
        assert "project_run" not in turn["result"]
        confirm = f"{BASE}/turns/{turn['turn_id']}/confirm-project"
        response = client.post(confirm, headers=SAME)
        assert response.status_code == 200, response.text
        turn = response.json()
        assert turn["result"]["after_project"] == "batch", turn
        run_id = turn["result"]["project_run"]["id"]
        assert client.post(confirm, headers=SAME).json()["result"]["project_run"]["id"] == run_id
        turn_id = turn["turn_id"]
        url = f"{BASE}/turns/{turn_id}/continue-project"

        def gate(kind, ref):
            with task_graph(service.engine, turn_id) as (graph, config):
                state = graph.get_state(config)
                assert [i.value for i in state.interrupts] == [{"kind": kind, "ref": ref}]
                return state.config["configurable"]["checkpoint_id"]

        project_wait = gate("project", run_id)
        deadline = monotonic() + 20
        while (run := get_run(service, pid, run_id))["state"] == "running":
            assert monotonic() < deadline, run
            sleep(.05)
        assert run["state"] == "completed", run

        # A late arrival is eligible in the folder but was never part of this run.
        path = f"{prefix}/later.pdf"
        data = (roots[0] / prefix / "one.pdf").read_bytes()
        (roots[0] / path).write_bytes(data + b"late")
        complete(service, FakeParser("late"), service.sync_pdf(path, allow_cloud=True)["job_id"])
        create_note(client, note_body(items[0], scope={"page_start": 1, "page_end": 1}))
        assert public(client, turn, SAME)["result"]["project_run"]["state"] == "completed"
        assert gate("project", run_id) == project_wait
        response = client.post(url, headers=SAME)
        assert response.status_code == 200, response.text
        outcome = response.json()["result"]
        assert "after_project" not in outcome and outcome["trace"]["termination"] == "waiting"
        assert [row["file_id"] for row in outcome["batch_sources"]] == [items[1]["file_id"]]
        batch_wait = gate("batch", turn_id)
        assert batch_wait != project_wait
        assert public(client, turn, SAME) == response.json()
        assert client.post(url, headers=SAME).json() == response.json()
        assert gate("batch", turn_id) == batch_wait
        with database.connect() as db:
            assert db.scalar(select(GenerationJob.job_id)) is None
        with pytest.raises(KnowledgeError, match="本人"):
            batch_after_project(service, Actor("reader"), turn["turn_id"], pid, run_id)
        with pytest.raises(KnowledgeError, match="原对话"):
            batch_after_project(service, OWNER, "other-turn", pid, run_id)
        (roots[0] / prefix / "two.pdf").write_bytes(data + b"changed")
        service.sync_pdf(f"{prefix}/two.pdf", allow_cloud=False)
        with pytest.raises(KnowledgeError, match="版本"):
            batch_after_project(service, OWNER, turn["turn_id"], pid, run_id)
