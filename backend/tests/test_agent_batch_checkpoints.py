"""Batch confirmation, job admission and publication have separate durable receipts."""
import pytest
from sqlalchemy import select

from noodlekb.generation_models import GenerationJob
from noodlekb.jobs.note_generation import NoteGenerationWorker
from noodlekb.workbench_agent_execution import task_graph
from test_generation_batch import project_pdfs
from test_model_loop_pg import DecisionModel
from test_workbench_chat import body, client_for, public
from test_workbench_chat_generation import GEN, ask
from test_workbench_session import SAME


@pytest.fixture
def batch(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_generation"})
    with client_for(database, roots, model) as client:
        project, items = project_pdfs(client, roots)
        turn = ask(client, body("batch", items, "给这两份课件生成笔记") |
                   {"project_id": project, "allow_generation_cloud": True}, SAME)
        assert len(turn["result"]["batch_sources"]) == 2, turn
        yield client, turn, items


def submit(client, turn, items, status=202):
    payload = dict(turn=turn["turn_id"], items=items, allow_text_cloud=True)
    response = client.post(GEN + "/batch", headers=SAME, json=payload)
    assert response.status_code == status, response.text
    return response.json()


def snapshot(client, turn):
    with task_graph(client.app.state.service.engine, turn["turn_id"]) as (graph, config):
        return graph.get_state(config)


def test_confirmed_subset_cannot_expand_on_replay(batch, database):
    client, turn, items = batch
    before = snapshot(client, turn)
    assert [i.value for i in before.interrupts] == [dict(kind="batch", ref=turn["turn_id"])]
    wrong_view = items[0] | {"view_id": items[1]["view_id"]}
    assert submit(client, turn, [wrong_view], 409)["code"] == "PROJECT_SCOPE"
    assert snapshot(client, turn).config == before.config

    selected = items[1:]
    job_id = submit(client, turn, selected)["items"][0]["job"]["job_id"]
    pending = snapshot(client, turn)
    assert [i.value for i in pending.interrupts] == [dict(kind="jobs", ref=turn["turn_id"], jobs=[job_id])]
    result = public(client, turn, SAME)["result"]
    assert [s["file_id"] for s in result["batch_sources"]] == [items[1]["file_id"]]
    assert result["trace"]["termination"] == "waiting" and not result["saved_notes"]
    assert submit(client, turn, items, 409)["code"] == "PROJECT_SCOPE"
    assert submit(client, turn, selected)["items"][0]["job"]["job_id"] == job_id
    assert snapshot(client, turn).config == pending.config
    with database.connect() as db:
        assert db.scalars(select(GenerationJob.job_id)).one() == job_id


def test_partial_admission_then_worker_publication_closes_only_after_both_saves(batch, roots):
    client, turn, items = batch
    state = client.app.state
    worker = NoteGenerationWorker(state.generation, on_published=state.on_note_published)
    approval = snapshot(client, turn)
    first, stale = submit(client, turn, [items[0], items[1] | {"preview_hash": "0" * 64}])["items"]
    assert stale["code"] == "GENERATION_PREVIEW_CHANGED"
    assert snapshot(client, turn).config == approval.config
    assert worker.run_once()
    result = public(client, turn, SAME)["result"]
    assert [r["file_id"] for r in result["saved_notes"]] == [items[0]["file_id"]]
    assert result["trace"]["termination"] == "waiting"
    assert snapshot(client, turn).config == approval.config

    second = submit(client, turn, items[1:])["items"][0]
    ids = sorted([first["job"]["job_id"], second["job"]["job_id"]])
    pending = snapshot(client, turn)
    assert [i.value for i in pending.interrupts] == [dict(kind="jobs", ref=turn["turn_id"], jobs=ids)]
    assert worker.run_once()
    finished = snapshot(client, turn)
    assert not finished.next and not finished.interrupts
    assert finished.values["outcome"] == dict(kind="jobs", ref=turn["turn_id"], status="saved", count=2)
    result = public(client, turn, SAME)["result"]
    assert result["trace"]["termination"] == "completed"
    assert len({s["note_revision_id"] for s in result["saved_notes"]}) == 2
    assert all((roots[0] / item["relative_path"]).is_file() for item in items)

    state.on_note_published(state.generation.jobs.get(second["job"]["job_id"]))
    replay = submit(client, turn, items)["items"]
    assert sorted(row["job"]["job_id"] for row in replay) == ids
    assert snapshot(client, turn).config == finished.config
    assert not worker.run_once()


@pytest.mark.parametrize("save_first", [False, True])
def test_failed_batch_reports_the_actual_saves_without_claiming_it_is_still_running(batch, save_first):
    client, turn, items = batch
    state = client.app.state
    if save_first:
        submit(client, turn, items)
        worker = NoteGenerationWorker(state.generation, on_published=state.on_note_published)
        assert worker.run_once()
    else:
        submit(client, turn, items[:1])
    with state.service.engine.connect() as db:
        queued = db.scalars(select(GenerationJob.job_id).where(
            GenerationJob.state == "QUEUED", GenerationJob.idempotency_key.like(f"batch:{turn['turn_id']}:%")
        )).one()
    state.generation.jobs.change(queued, state="FAILED", error_code="TARGET_EXISTS")
    before = snapshot(client, turn)
    result = public(client, turn, SAME)["result"]
    assert result["trace"]["termination"] == ("partial" if save_first else "blocked")
    assert "生成失败 1 份" in result["project_message"]
    assert len(result["saved_notes"]) == int(save_first)
    assert snapshot(client, turn).config == before.config
