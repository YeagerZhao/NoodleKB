"""Real chat and generation endpoints, local model doubles, per-test PostgreSQL schema."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from noodlekb.access import OWNER as OWNER_ACTOR
from noodlekb.errors import KnowledgeError
from noodlekb.generation_models import GenerationJob
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.workbench_chat_store import ChatStore
from test_generation_api import FakeGenerationModel, source_pdf
from test_workbench_chat import BASE, authorized_turn as body, client_for, public
from test_workbench_chat_edit import resolve
from test_workbench_chat_followup import Model, follow, generate, start, windows
from test_workbench_chat_generation import GEN, ask, settings
from test_workbench_session import SAME, login_with_models


COMPOSITE = "把这份课件生成笔记。保存后，把第二节压缩成三句话，公式别动，先给我看差异。"
CHAIN = dict(action="prepare_generation", section=2, after_save="auto",
             instruction="把第二节压缩成三句话，公式别动，先给我看差异。")
CONDITIONAL = "如果这份课件有正式笔记，就把第二节改短，否则准备生成笔记。"


def counts(database):
    with database.connect() as db:
        return tuple(db.scalar(select(func.count()).select_from(model))
                     for model in (GenerationJob, NoteOperation, NoteRevision))


def resume(turn, source):
    return body("resume-" + turn["turn_id"], [source], "继续", turn["thread_id"]) | {
        "resume_turn_id": turn["turn_id"], "allow_generation_cloud": True}


def status(client, model, source, turn, key, question="刚才生成的笔记保存成功了吗？", kind="generation"):
    model.decision = dict(action="get_task_status", mode=kind)
    result = ask(client, body(key, [source], question, turn["thread_id"]), SAME)
    assert result["status"] == "task_status", result
    payload = result["result"]
    assert payload["trace"]["model_steps"] == 1 and payload["trace"]["model_sends"] == 0
    assert payload["trace"]["decisions"][0]["action"] == "get_task_status"
    assert not payload.get("generation")
    return payload["task_status"]


def test_status_is_read_only_even_if_save_finished_before_job_receipt(database, roots, monkeypatch):
    class Interrupted(BaseException):
        pass

    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        generator = client.app.state.generation
        assert status(client, model, source, first, "prepared")["state"] == "prepared"
        assert counts(database) == (0, 0, 0)
        request = settings(client, source, first)
        assert client.post(GEN, headers=SAME, json=request).status_code == 202  # lose response body
        job_id = public(client, first, SAME)["result"]["generation"]["job_id"]
        queued = status(client, model, source, first, "queued", "刚才那篇笔记生成到哪一步了？")
        assert queued["state"] == "queued" and queued["job_id"] == job_id
        assert counts(database) == (1, 0, 0)
        with monkeypatch.context() as patch:
            patch.setattr(generator, "_record_published", lambda *_: (_ for _ in ()).throw(Interrupted()))
            with pytest.raises(Interrupted):
                generator.run(job_id)
        before = generator.get_job(job_id)
        calls = list(generator.model.calls)
        lost = status(client, model, source, first, "lost")
        assert lost["state"] == "receipt_pending" and lost["version"] == 1
        assert generator.get_job(job_id) == before
        assert counts(database) == (1, 1, 1) and not model.calls
        generator.resume(job_id)
        generator.run(job_id)
        saved = status(client, model, source, first, "saved", "刚才那份笔记保存了吗？")
        assert saved["state"] == "saved" and saved["revision_id"] == lost["revision_id"]
        assert generator.model.calls == calls and counts(database) == (1, 1, 1)
        unrelated = ask(client, body("new-thread", [source], "刚才那份笔记保存了吗？"), SAME)
        assert unrelated["status"] == "needs_clarification" and not model.calls


def test_save_conflict_does_not_claim_a_formal_note(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        request = settings(client, source, first) | {"relative_path": "notes/occupied.md"}
        job = client.post(GEN, headers=SAME, json=request).json()
        target = roots[0] / "notes/occupied.md"
        target.parent.mkdir(exist_ok=True)
        target.write_text("keep", encoding="utf8")
        client.app.state.generation.run(job["job_id"])
        failed = status(client, model, source, first, "failed")
        assert failed["state"] == "save_failed" and not failed.get("note_id")
        assert target.read_text(encoding="utf8") == "keep"
        assert counts(database) == (1, 0, 0)


@windows
def test_generate_then_edit_binds_new_note_once_and_recovers_edit_receipt(database, roots, monkeypatch):
    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        previous = generate(client, source, first)
        thread = first["thread_id"]
        model.decision = CHAIN
        second = ask(client, body("next", [source], COMPOSITE, thread) | {"allow_generation_cloud": True}, SAME)
        assert second["status"] == "generation_ready" and not model.calls, second
        assert second["result"]["continuation"]["auto"]
        payload = resume(second, source)
        for invalid in (payload, resume(first, source), payload | {"client_turn_id": "forged"}):
            assert client.post(BASE + "/turns", json=invalid, headers=SAME).status_code == 409
        assert counts(database) == (1, 1, 1) and not model.calls
        current = generate(client, source, second, "notes/new.md")
        model.decision = dict(action="get_task_status", mode="generation")
        ambiguous = ask(client, body("which", [source], "刚才生成的笔记保存了吗？", thread), SAME)
        assert ambiguous["result"]["reason"] == "CHAT_CONTINUE_AMBIGUOUS" and not model.calls
        model.decision = dict(action="propose_note_edit")
        preview = ask(client, payload, SAME)
        assert preview["status"] == "edit_preview", preview
        assert "公式别动" in model.calls[0]["question"] and "三句话" in model.calls[0]["question"]
        assert preview["result"]["proposal"]["note_id"] == current["result"]["note_id"]
        assert current["result"]["note_id"] != previous["result"]["note_id"]
        assert public(client, second, SAME)["result"]["continuation"]["state"] == "preview"
        assert ask(client, payload, SAME) == preview
        # Recovery cannot mean "confirm", even if the browser clock is fast.
        assert resolve(client, preview, "recover").status_code == 409
        assert len(model.calls) == 2 and counts(database) == (2, 2, 2)
        assert status(client, model, source, second, "pending", "刚才那篇笔记的第二节改短了吗？", kind="edit")["state"] == "pending"
        model.decision = dict(action="get_task_status", mode="edit", section=1)
        wrong = ask(client, body("wrong", [source], "刚才那篇笔记的第一节改短了吗？", thread), SAME)
        assert wrong["result"]["reason"] == "CHAT_EDIT_SECTION" and len(model.calls) == 2
        service = client.app.state.notes
        edit = service.edit_note

        def interrupted(*args, **kwargs):
            edit(*args, **kwargs)
            raise KnowledgeError("TEST_LOST_RECEIPT", "lost", 503)

        with monkeypatch.context() as patch:
            patch.setattr(service, "edit_note", interrupted)
            assert resolve(client, preview, "confirm").status_code == 503
        recovered = status(client, model, source, second, "lost", "刚才改的保存了吗？", kind="edit")
        assert recovered["state"] == "receipt_pending" and recovered["version"] == 2

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(days=1)

        with monkeypatch.context() as patch:
            patch.setattr("noodlekb.workbench_chat_edit.datetime", Later)
            patch.setattr("noodlekb.workbench_agent_tasks.datetime", Later)
            patch.setattr(service, "edit_note", lambda *a, **kw: pytest.fail("recovery must not call the writer"))
            result = resolve(client, preview, "recover")
            assert result.status_code == 200, result.text
            assert result.json()["result"]["proposal"]["receipt"]["revision_id"] == recovered["revision_id"]
            assert resolve(client, preview, "recover").json() == result.json()
            assert resolve(client, preview, "confirm").json() == result.json()
        saved = status(client, model, source, second, "saved", "刚才的修改保存了吗？", kind="edit")
        assert saved["state"] == "saved" and saved["revision_id"] == recovered["revision_id"]
        assert counts(database) == (2, 3, 3)


@windows
def test_unresolved_controls_survive_history_window_until_rejected_or_cancelled(database, roots, monkeypatch):
    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        thread = first["thread_id"]
        generate(client, source, first)
        monkeypatch.setattr("noodlekb.workbench_chat_edit.PROPOSAL_TTL", timedelta(seconds=-1))
        model.decision = dict(action="propose_note_edit", section=2)
        preview = ask(client, follow(first), SAME)
        model.decision = CHAIN
        pending = ask(client, body("prepare", [source], COMPOSITE, thread) | {"allow_generation_cloud": True}, SAME)
        assert preview["status"] == "edit_preview" and pending["result"]["continuation"]["state"] == "waiting"
        store = ChatStore(database)
        for i in range(50):
            turn, lease = store.submit(OWNER_ACTOR, thread, f"later-{i}", "问答", ())
            assert store.advance(OWNER_ACTOR, turn["turn_id"], lease, "needs_clarification")

        def history():
            return client.get(f"{BASE}/threads/{thread}", headers=SAME).json()["turns"]

        rows = history()
        assert len(rows) == 52
        assert [row["turn_id"] for row in rows[:2]] == [preview["turn_id"], pending["turn_id"]]
        assert resolve(client, preview, "recover").status_code == 409
        assert resolve(client, preview, "reject").status_code == 200
        cancel = body("stop", [source], "取消后续修改", thread) | {"continuation_turn_id": pending["turn_id"]}
        assert ask(client, cancel, SAME)["result"]["continuation"]["state"] == "cancelled"
        assert len(history()) == 50 and counts(database) == (1, 1, 1)


@windows
def test_conditional_zero_one_or_several_and_cancel_pending_goal(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        login_with_models(client)
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()

        def conditional(key):
            from test_model_loop_pg import choose_from_observation
            model.decision = choose_from_observation
            return ask(client, body(key, [source], CONDITIONAL) | {"allow_generation_cloud": True}, SAME)

        none = conditional("none")
        assert none["status"] == "generation_ready" and "continuation" not in none["result"]
        saved = generate(client, source, none)
        one = conditional("one")
        assert one["status"] == "edit_preview", one
        assert one["result"]["proposal"]["base_revision"] == saved["result"]["revision_id"]
        model.decision = CHAIN
        pending = ask(client, body("next", [source], COMPOSITE) | {"allow_generation_cloud": True}, SAME)
        thread = pending["thread_id"]
        cancel = body("stop", [source], "取消后续修改", thread) | {"continuation_turn_id": pending["turn_id"]}
        assert ask(client, cancel, SAME)["result"]["continuation"]["state"] == "cancelled"
        generate(client, source, pending, "notes/other.md")
        assert client.post(BASE + "/turns", json=resume(pending, source), headers=SAME).status_code == 409
        model.decision = dict(action="propose_note_edit", resume=True)
        assert ask(client, body("later", [source], "继续", thread), SAME)["status"] == "needs_clarification"
        assert conditional("many")["result"]["reason"] == "CHAT_CONTINUE_AMBIGUOUS"
        assert len(model.calls) == 2 and counts(database) == (2, 2, 2)


@windows
def test_manual_continue_after_refresh_rechecks_permission_and_target(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        login_with_models(client)
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()
        request = body("generate", [source], "生成笔记，完成后把第一节改短，保留出处")
        model.decision = dict(action="prepare_generation", section=1, after_save="wait", instruction="把第一节改短，保留出处")
        origin = ask(client, request | {"allow_generation_cloud": True}, SAME)
        thread = origin["thread_id"]
        model.decision = dict(action="propose_note_edit", resume=True)
        assert ask(client, body("too-early", [source], "继续", thread) | {"allow_generation_cloud": True},
                   SAME)["result"]["reason"] == "CHAT_CONTINUE_UNSAVED"
        generate(client, source, origin)
        status(client, model, source, origin, "only-status")
        assert public(client, origin, SAME)["result"]["continuation"]["state"] == "waiting"
        denied = body("denied", [source], "继续", thread) | {"allow_generation_cloud": False}
        assert client.post(BASE + "/turns", headers=SAME, json=denied).status_code == 403
        model.decision = dict(action="propose_note_edit", resume=True)
        manual = body("manual", [source], "继续", thread) | {"allow_generation_cloud": True}
        preview = ask(client, manual, SAME)
        assert preview["status"] == "edit_preview", preview
        assert preview["result"]["proposal"]["heading"] == "Learning question 1"
        assert client.post(BASE + "/turns", json=resume(origin, source), headers=SAME).status_code == 409
        assert counts(database) == (1, 1, 1)


def test_automatic_resume_cannot_cross_thread_scope_or_reuse_authority(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        login_with_models(client)
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()
        model.decision = CHAIN
        origin = ask(client, body("active", [source], COMPOSITE) | {"allow_generation_cloud": True}, SAME)
        generate(client, source, origin)
        model.decision = dict(action="prepare_generation")
        elsewhere = ask(client, body("elsewhere", [source], "生成笔记"), SAME)
        payload = resume(origin, source)
        for reject in ({"thread_id": elsewhere["thread_id"]}, {"allow_generation_cloud": False},
                       {"selected_sources": []}, {"text": "把第二节替换成其他内容"}):
            expected = 403 if "allow_generation_cloud" in reject else 409
            assert client.post(BASE + "/turns", json=payload | reject, headers=SAME).status_code == expected
        file = roots[0] / "other.md"
        file.write_text("# Other", encoding="utf8")
        other = client.app.state.service.sync_markdown(file.name)
        ask(client, body("switch", [other], "生成笔记", origin["thread_id"]), SAME)
        assert client.post(BASE + "/turns", json=payload, headers=SAME).status_code == 409
        model.decision = dict(action="propose_note_edit", resume=True)
        implicit = ask(client, body("focus", [], "继续", origin["thread_id"]) | {"allow_generation_cloud": True}, SAME)
        assert implicit["status"] == "needs_clarification" and not implicit["result"].get("proposal")
        assert counts(database) == (1, 1, 1) and not model.calls
