"""Crash boundaries across the graph, the operation ledger and the browser's turn."""
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select, update

from noodlekb import organization_operations as moves, workbench_agent_execution as execution
from noodlekb.models import OrganizationOperation
from noodlekb.workbench_chat_store import ChatStore, ExecutionEnded, turns
from test_model_loop_pg import DecisionModel
from test_workbench_agent import organization
from test_workbench_chat import BASE, body, client_for, public
from test_workbench_chat_edit import fixture
from test_workbench_chat_generation import ask
from test_workbench_organization import windows
from test_workbench_session import SAME, SESSION, login, login_with_models
from test_read_access import OWNER_KEY


def expire(client, turn):
    """Discover a lost worker through the regular read path, without waiting two minutes."""
    assert turn["status"] == "running", turn
    with client.app.state.service.engine.begin() as db:
        db.execute(update(turns).where(turns.c.turn_id == turn["turn_id"]).values(
            lease_expires_at=func.clock_timestamp()))
    interrupted = public(client, turn, SAME)
    assert interrupted["status"] == "interrupted" and interrupted["resumable"]
    return interrupted


def resume(client, turn):
    response = client.post(f"{BASE}/turns/{turn['turn_id']}/resume", headers=SAME)
    assert response.status_code == 202, response.text
    return public(client, turn, SAME)


def checkpoint(client, turn):
    with execution.task_graph(client.app.state.service.engine, turn["turn_id"]) as (graph, config):
        return graph.get_state(config)


@windows
@pytest.mark.parametrize("lost_at", ["after_move", "after_graph"])
def test_move_receipt_survives_worker_loss_and_resume_replay(database, roots, monkeypatch, lost_at):
    model = DecisionModel(lambda _: {"action": "plan_organization"})
    inbox = roots[0] / "00_inbox"
    inbox.mkdir()
    destination = roots[0] / "sources/courses"
    destination.mkdir(parents=True)
    rename = Mock(wraps=moves._rename)
    monkeypatch.setattr(moves, "_rename", rename)
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        name = "课程-1.md"
        (inbox / name).write_text("# 课程一", encoding="utf8")
        doc = service.sync_markdown("00_inbox/" + name)
        request = body("sort", question="按规则整理收件箱") | {"allow_generation_cloud": True}
        record, advance = execution._record, ChatStore.advance

        def stop_after_move(ctx, delta):
            if delta.get("outcome", {}).get("status") == "organization":
                raise ExecutionEnded
            return record(ctx, delta)

        def stop_before_publish(store, actor, key, execution_id, stage, **fields):
            if stage == "organization":
                raise ExecutionEnded
            return advance(store, actor, key, execution_id, stage, **fields)

        with monkeypatch.context() as patch:
            if lost_at == "after_move":
                patch.setattr(execution, "_record", stop_after_move)
            else:
                patch.setattr(ChatStore, "advance", stop_before_publish)
            turn = ask(client, request, SAME)
        interrupted = expire(client, turn)
        before = checkpoint(client, turn)
        assert before.next == (("run",) if lost_at == "after_move" else ())
        receipt = interrupted["result"]["organization"]["plan"]["items"][0]["operation"]
        assert receipt["state"] == "COMPLETED" and (destination / name).is_file()
        assert ask(client, request, SAME) == interrupted
        assert len(model.steps) == rename.call_count == 1

        # A retry of the original plan must not collect later arrivals.
        (inbox / "课程-2.md").write_text("# 课程二", encoding="utf8")
        service.sync_markdown("00_inbox/课程-2.md")
        completed = resume(client, turn)
        item, = organization(completed)["plan"]["items"]
        assert item["file_id"] == doc["file_id"] and item["operation"] == receipt
        call, = completed["result"]["timing"]["model_calls"]
        assert call["task"] == "agent_step" and call["usage"] == {"total_tokens": 20}
        assert completed["result"]["trace"]["model_steps"] == 1
        after = checkpoint(client, turn)
        assert not after.next and after.values["outcome"]["status"] == "organization"
        if lost_at == "after_graph":
            assert before.config == after.config
        assert resume(client, turn) == completed
        assert checkpoint(client, turn).config == after.config
        assert len(model.steps) == rename.call_count == 1
        assert (inbox / "课程-2.md").is_file() and not (inbox / name).exists()
        with database.connect() as db:
            assert db.scalars(select(OrganizationOperation.operation_id)).all() == [receipt["operation_id"]]


@windows
def test_recovered_edit_decision_cannot_modify_a_newer_revision(database, roots, monkeypatch):
    model = DecisionModel(lambda _: {"action": "propose_note_edit"})
    with client_for(database, roots, model) as client:
        login_with_models(client)
        doc, _, saved, original = fixture(client, roots)
        request = body("edit", [doc], "请将笔记的 Result 小节改成一句话。") | {
            "allow_generation_cloud": True,
            "edit_target": {key: saved[key] for key in ("note_id", "revision_id")}}
        with monkeypatch.context() as patch:
            patch.setattr(execution.ModelLoop, "run", Mock(side_effect=ExecutionEnded))
            turn = ask(client, request, SAME)
        expire(client, turn)
        pending = checkpoint(client, turn)
        assert pending.next == ("run",) and pending.values["step"]["action"] == "propose_note_edit"
        route = "/v1/notes/" + saved["note_id"]
        replacement = original | {"idempotency_key": "manual", "base_revision_id": saved["revision_id"],
                                  "markdown": original["markdown"].replace("Old result.", "Manual update.")}
        changed = client.put(route, headers=SAME, json=replacement)
        assert changed.status_code == 200, changed.text
        restored = resume(client, turn)
        assert restored["result"]["reason"] == "NOTE_VERSION_CONFLICT", restored
        assert len(model.steps) == 1 and not model.editor.calls
        current = client.get(route, headers=SAME).json()
        assert current["revision_id"] == changed.json()["revision_id"]
        assert current["markdown"] == replacement["markdown"]


@windows
def test_resume_does_not_restore_grants_or_override_a_newer_instruction(database, roots, monkeypatch):
    model = DecisionModel(lambda _: {"action": "find_items", "mode": "notes", "then": "search_knowledge"})
    with client_for(database, roots, model) as client:
        login_with_models(client)
        doc, _, _, _ = fixture(client, roots)
        request = body("both", [doc], "List my notes and find Orchid in this document.") | {
            "allow_generation_cloud": True}
        with monkeypatch.context() as patch:
            patch.setattr(execution.ModelLoop, "run", Mock(side_effect=ExecutionEnded))
            turn = ask(client, request, SAME)
        expire(client, turn)
        pending = checkpoint(client, turn)
        assert pending.next == ("run",)
        url = f"{BASE}/turns/{turn['turn_id']}/resume"
        assert client.delete(SESSION, headers=SAME).is_success
        assert login(client, OWNER_KEY).status_code == 200
        assert client.put(SESSION + "/models", headers=SAME, json={"cloud": False}).status_code == 200
        denied = client.post(url, headers=SAME)
        assert denied.status_code == 403 and denied.json()["code"] == "WEB_CLOUD_DISABLED"
        assert client.delete(SESSION, headers=SAME).is_success
        login_with_models(client)
        model.choose = lambda _: {"action": "clarify"}
        newer = body("new", [doc], "Orchid?", turn["thread_id"]) | {"allow_generation_cloud": True}
        assert ask(client, newer, SAME)["turn_id"] != turn["turn_id"]
        assert not public(client, turn, SAME)["resumable"]
        conflict = client.post(url, headers=SAME)
        assert conflict.status_code == 409 and conflict.json()["code"] == "CHAT_RETRY_CONFLICT"
        assert checkpoint(client, turn).config == pending.config
        assert len(model.steps) == 2
