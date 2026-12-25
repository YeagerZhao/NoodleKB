"""Model-led turns through the real HTTP, PostgreSQL, file and note boundaries."""
from copy import deepcopy

import pytest
from sqlalchemy import select

from noodlekb.models import OrganizationOperation
from noodlekb.workbench_session import COOKIE
from test_agent_tasks_pg import CHAIN, COMPOSITE, CONDITIONAL, counts, resume
from test_generation_api import FakeGenerationModel, request_for, source_pdf
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER, OWNER_KEY
from test_workbench_chat import BASE, FakeModel, body, client_for, public
from test_workbench_chat_edit import resolve
from test_workbench_chat_followup import Model as Editor, generate, windows
from test_workbench_chat_generation import GEN, ask, settings
from test_workbench_session import ORIGIN, SAME, SESSION, login, login_with_models


WEB_REQUEST = ("先查一下这份课件有没有正式笔记。如果没有，请准备生成笔记。"
               "如果已经有一篇，把第二节改短，保留原文依据，只给我看差异。")


def choose_from_observation(data):
    if not data["observations"]:
        return {"action": "find_items", "mode": "notes"}
    count = data["observations"][-1]["count"]
    return {"action": "prepare_generation"} if count == 0 else {"action": "propose_note_edit", "section": 2}


class DecisionModel:
    supports_agent_step = True

    def __init__(self, choose=choose_from_observation):
        self.choose = choose
        self.steps = []
        self.editor = Editor()
        self.reader = FakeModel()

    def invoke(self, task, data, *, guard):
        if task == "project_select":
            guard()
            return {"selected": [row["number"] for row in data["documents"]]}, {"total_tokens": 20}
        if task == "agent_step":
            guard()
            self.steps.append(deepcopy(data))
            return self.choose(data), {"total_tokens": 20}
        model = self.editor if task == "edit_step" else self.reader
        return model.invoke(task, data, guard=guard)


@pytest.fixture
def course(database, roots):
    model = DecisionModel()
    with client_for(database, roots, model) as client:
        login_with_models(client)
        source = source_pdf(client, roots)
        client.app.state.generation.model = FakeGenerationModel()
        yield client, source, model


def cloud_request(key, source, text=WEB_REQUEST):
    return body(key, [source], text) | {"allow_generation_cloud": True}


def actions(turn):
    return [(entry["action"], entry["selected_by"]) for entry in turn["result"]["trace"]["decisions"]]


@windows
def test_worker_and_browser_share_one_preview_for_the_saved_revision(course, database):
    client, source, model = course
    model.choose = lambda _: CHAIN
    turn = ask(client, cloud_request("chain", source, COMPOSITE), SAME)

    assert turn["result"]["continuation"]["state"] == "waiting"
    job = generate(client, source, turn)
    model.choose = lambda _: {"action": "propose_note_edit"}
    client.app.state.on_note_published(job)
    assert public(client, turn, SAME)["result"]["continuation"]["state"] == "preview"
    assert len(model.steps) == 2
    listing = client.get(BASE + "/threads", headers=SAME).json()["threads"]
    assert listing[0]["thread_id"] == turn["thread_id"] and listing[0]["title"] == COMPOSITE
    client.app.state.on_note_published(job)
    preview = ask(client, resume(turn, source), SAME)
    assert preview["status"] == "edit_preview"
    assert preview["result"]["proposal"]["base_revision"] == job["result"]["revision_id"]
    assert preview["result"]["trace"]["control"][0]["action"] == "rebind_saved"
    assert preview["result"]["trace"]["outer_steps"] == 1
    assert model.steps[-1]["observations"] == [{"action": "prepare_generation", "status": "saved"}]
    assert len(model.steps) == 2 and counts(database) == (1, 1, 1)
    for _ in range(2):
        assert resolve(client, preview, "confirm").json()["result"]["proposal"]["receipt"]["version"] == 2
    assert counts(database) == (1, 2, 2)


def test_expired_preparation_cannot_be_used_to_start_an_edit(course, database, monkeypatch):
    from sqlalchemy import text
    from noodlekb.workbench_chat_store import ChatStore

    client, source, model = course
    model.choose = lambda _: CHAIN
    advance = ChatStore.advance

    def expire(store, actor, turn_id, execution, stage, **kw):
        if stage == "generation_ready":
            with database.begin() as db:
                db.execute(text("UPDATE workbench_chat_turns SET lease_expires_at=now() WHERE turn_id=:id"),
                           dict(id=turn_id))
        return advance(store, actor, turn_id, execution, stage, **kw)

    monkeypatch.setattr(ChatStore, "advance", expire)
    turn = ask(client, cloud_request("expired", source, COMPOSITE), SAME)
    assert turn["status"] == "interrupted" and counts(database) == (0, 0, 0)
    denied = client.post(BASE + "/turns", headers=SAME, json=resume(turn, source))
    assert denied.status_code == 409 and not model.editor.calls


def test_status_uses_the_committed_job_and_cannot_start_another_task(course, database):
    client, source, model = course
    model.choose = lambda _: {"action": "prepare_generation"}
    first = ask(client, cloud_request("start", source, "生成笔记"), SAME)
    job = client.post(GEN, headers=SAME, json=settings(client, source, first)).json()

    def status(key):
        query = body(key, [source], "刚才生成的笔记保存成功了吗？", first["thread_id"])
        return ask(client, query | {"allow_generation_cloud": True}, SAME)

    # Ordinary conversation chooses the status tool. Only the real receipt proves completion.
    model.choose = lambda _: {"action": "get_task_status"}
    pending = status("progress")
    assert actions(pending) == [("get_task_status", "model")]
    assert pending["result"]["task_status"]["job_id"] == job["job_id"]
    assert pending["result"]["task_status"]["state"] == "queued"
    assert counts(database) == (1, 0, 0)
    completed = client.app.state.generation.run(job["job_id"])
    final = status("result")
    receipt = final["result"]["task_status"]
    assert actions(final) == [("get_task_status", "model")]
    for turn in (pending, final):
        trace = turn["result"]["trace"]
        assert trace["model_steps"] == 1
        assert "generation" not in turn["result"]
    assert receipt["state"] == "saved" and receipt["job_id"] == job["job_id"]
    assert receipt["revision_id"] == completed["result"]["revision_id"]
    assert job["job_id"] not in str(model.steps)
    assert status("result") == final
    assert len(model.steps) == 3 and counts(database) == (1, 1, 1)


def test_model_can_open_settings_but_cannot_start_a_job_or_repeat_it(course, database):
    client, source, model = course
    model.choose = lambda _: {"action": "prepare_generation"}
    # Force the wrong choice. Only the user can submit the actual job.
    request = cloud_request("no-submit", source, "做成笔记会覆盖原稿吗？")
    turn = ask(client, request, SAME)
    assert turn["status"] == "generation_ready"
    assert ask(client, request, SAME) == turn
    assert counts(database) == (0, 0, 0)
    model.choose = lambda _: {"action": "get_task_status"}
    check = body("follow-status", [source], "当前进度如何？", turn["thread_id"])
    reply = ask(client, check | {"allow_generation_cloud": True}, SAME)
    assert reply["result"]["task_status"]["state"] == "prepared"
    assert actions(reply) == [("get_task_status", "model")] and counts(database) == (0, 0, 0)


def test_project_status_reads_this_threads_receipts_after_model_choice(course, database):
    client, _, model = course
    project = client.post("/v1/workbench/projects", headers=SAME,
                          json={"workspace": "课程", "name": "A"}).json()
    scope = {"project_id": project["id"]}
    model.choose = lambda _: {"action": "prepare_project", "mode": "preview"}
    initial = ask(client, body("preview", [], "先盘点项目，不要移动。") | scope | {"allow_generation_cloud": True}, SAME)
    run = initial["result"]["project_run"]
    def check(key, question):
        model.choose = lambda _: {"action": "get_task_status", "mode": key}
        query = body(key, [], question, initial["thread_id"]) | scope | {"allow_generation_cloud": True}
        turn = ask(client, query, SAME)
        assert actions(turn) == [("get_task_status", "model")]
        result = turn["result"]
        assert result["trace"]["model_steps"] == 1
        return result

    result = check("project", "这个项目进度怎么样？")
    assert result["project_run"]["id"] == run["id"]
    assert result["trace"]["termination"] == {"running": "waiting", "completed": "completed"}[
        result["project_run"]["state"]]
    assert "没有批量笔记记录" in check("batch", "笔记保存了吗？")["project_message"]
    assert model.steps[-2]["allowed_outputs"] == model.steps[-1]["allowed_outputs"]
    assert counts(database) == (0, 0, 0)


@windows
def test_auto_resume_requires_both_grants_and_saved_job_before_editing(course, database):
    client, source, model = course
    model.choose = lambda _: CHAIN
    turn = ask(client, cloud_request("generate", source, COMPOSITE), SAME)
    assert actions(turn) == [("prepare_generation", "model")]
    assert turn["result"]["continuation"]["state"] == "waiting"
    payload = resume(turn, source)
    assert client.post(BASE + "/turns", headers=SAME, json=payload).status_code == 409
    job = generate(client, source, turn)
    model.choose = lambda _: {"action": "propose_note_edit"}
    # A chat request cannot restore the user's previous session grant.
    login(client, OWNER_KEY)
    assert client.put(SESSION + "/models", headers=SAME, json={"cloud": False}).status_code == 200
    assert client.post(BASE + "/turns", headers=SAME, json=payload).status_code == 403
    login_with_models(client)
    for bad, code in (({"allow_generation_cloud": False}, 403), ({"client_turn_id": "forged"}, 409)):
        assert client.post(BASE + "/turns", headers=SAME, json=payload | bad).status_code == code
    assert len(model.steps) == 1 and not model.editor.calls
    preview = ask(client, payload, SAME)
    assert actions(preview) == [("propose_note_edit", "model")]
    assert preview["result"]["task"]["job_id"] == job["job_id"]
    assert preview["result"]["proposal"]["base_revision"] == job["result"]["revision_id"]
    assert "三句话" in model.steps[-1]["question"] and "公式别动" in model.steps[-1]["question"]
    assert public(client, turn, SAME)["result"]["continuation"]["state"] == "preview"
    assert ask(client, payload, SAME) == preview
    assert len(model.steps) == 2 and counts(database) == (1, 1, 1)


def test_a_saved_note_and_model_permission_cannot_override_a_user_pause(course, database):
    client, source, model = course
    model.choose = lambda _: dict(CHAIN, instruction="等我确认再把第二节改短")
    turn = ask(client, cloud_request("pause", source, "生成笔记，保存后等我确认再把第二节改短"), SAME)
    assert turn["result"]["continuation"]["auto"] is False
    generate(client, source, turn)
    model.choose = lambda _: {"action": "propose_note_edit"}
    denied = client.post(BASE + "/turns", headers=SAME, json=resume(turn, source))
    assert denied.status_code == 409 and denied.json()["code"] == "CHAT_CONTINUE_PERMISSION"
    assert public(client, turn, SAME)["result"]["continuation"]["state"] == "waiting"
    assert len(model.steps) == 1 and not model.editor.calls and counts(database) == (1, 1, 1)

    manual = body("manual-preview", [source], "继续", turn["thread_id"]) | {"allow_generation_cloud": True}
    # A stale browser must not use the old button to bypass the conversational turn.
    stale = client.post(BASE + "/turns", headers=SAME, json=manual | {"continuation_turn_id": turn["turn_id"]})
    assert stale.status_code == 409 and stale.json()["code"] == "CHAT_TASK_CONFLICT"
    assert public(client, turn, SAME)["result"]["continuation"]["state"] == "waiting"
    assert len(model.steps) == 1 and not model.editor.calls and counts(database) == (1, 1, 1)

    model.choose = lambda _: dict(action="propose_note_edit", resume=True)
    preview = ask(client, manual, SAME)
    assert preview["status"] == "edit_preview"
    assert preview["result"]["task"]["instruction"] == "等我确认再把第二节改短"
    assert "已确认继续准备修改预览" in model.editor.calls[-1]["question"]
    assert actions(preview) == [("propose_note_edit", "model")]
    assert ask(client, manual, SAME) == preview and len(model.steps) == 2
    assert counts(database) == (1, 1, 1)


@windows
@pytest.mark.parametrize("question", [CONDITIONAL, WEB_REQUEST])
def test_same_request_branches_on_formal_notes_and_replays_without_replanning(course, database, roots, question):
    client, source, model = course
    first = cloud_request("before", source, question)
    ready = ask(client, first, SAME)
    assert ready["status"] == "generation_ready", ready
    assert actions(ready) == [("find_items", "model"), ("prepare_generation", "model")]
    assert model.steps[1]["observations"][-1]["count"] == 0
    assert ready["result"]["generation"]["job_id"] is None
    assert counts(database) == (0, 0, 0)
    saved = generate(client, source, ready)
    assert ask(client, first, SAME)["result"]["generation"]["job_id"] == saved["job_id"]
    assert len(model.steps) == 2

    request = cloud_request("after", source, question)
    original = (roots[0] / "notes/lecture.md").read_bytes()
    preview = ask(client, request, SAME)
    assert preview["status"] == "edit_preview", preview
    assert actions(preview) == [("find_items", "model"), ("propose_note_edit", "model")]
    assert model.steps[3]["observations"][-1]["count"] == 1
    proposal = preview["result"]["proposal"]
    assert proposal["heading"] == "Learning question 2"
    assert proposal["base_revision"] == saved["result"]["revision_id"]
    for private in (source["file_id"], source["revision_id"], source["view_id"], proposal["note_id"],
                    proposal["base_revision"], proposal["before"]):
        assert private not in str(model.steps)
    assert ask(client, request, SAME) == preview
    assert len(model.steps) == 4 and counts(database) == (1, 1, 1)
    assert (roots[0] / "notes/lecture.md").read_bytes() == original
    receipt = resolve(client, preview, "confirm").json()["result"]["proposal"]["receipt"]
    assert receipt["version"] == 2 and counts(database) == (1, 2, 2)


@windows
@pytest.mark.parametrize("page", [1, 999])
def test_conditional_edit_reads_only_the_explicit_in_scope_page(course, database, page):
    client, source, model = course
    turn = ask(client, cloud_request("generate", source), SAME)
    generate(client, source, turn)
    text = f"如有一篇正式笔记，请对照原文第{page}页把第二节改短；如果没有就准备生成笔记。"
    model.choose = lambda data: (dict(action="propose_note_edit", page=page, section=2) if data["observations"]
                                 else choose_from_observation(data))
    preview = ask(client, cloud_request("inspect", source, text), SAME)
    result = preview["result"]
    assert counts(database) == (1, 1, 1)
    if page == 999:
        assert result["reason"] == "CHAT_EDIT_SOURCE" and not model.editor.calls
        return
    assert preview["status"] == "edit_preview"
    assert result["proposal"]["heading"] == "Learning question 2"
    assert {item["locator"]["page"] for item in result["evidence"]} == {page}
    assert len(model.editor.calls) == 1


@pytest.mark.parametrize("command", [
    {"action": "prepare_generation", "confirmed": True},
    {"action": "find_items", "mode": "notes", "path": "unselected.pdf"},
    {"action": "find_items", "mode": "notes", "allow_cloud": True},
    {"action": "plan_organization", "confirmed": True},
])
def test_model_cannot_specify_paths_or_authority(course, database, command):
    client, source, model = course
    model.choose = lambda _: command
    turn = ask(client, cloud_request("bad", source), SAME)
    assert len(model.steps) == 1
    assert turn["result"]["reason"] == "CHAT_MODEL_CONTRACT", turn
    assert not {"generation", "proposal", "organization"} & turn["result"].keys()
    assert not model.editor.calls and not model.reader.calls and counts(database) == (0, 0, 0)


@pytest.mark.parametrize("change", ["logout", "revision"])
def test_recheck_authority_and_source_after_model_saw_the_lookup(course, database, roots, change):
    client, source, model = course

    def decide(data):
        if data["observations"]:
            if change == "logout":
                client.app.state.browser_sessions.revoke(client.cookies.get(COOKIE), ORIGIN)
            else:
                pdf = roots[0] / "lecture.pdf"
                pdf.write_bytes(pdf.read_bytes() + b"\n")
                client.app.state.service.sync_pdf("lecture.pdf", allow_cloud=True)
        return choose_from_observation(data)

    model.choose = decide
    submitted = client.post(BASE + "/turns", headers=SAME, json=cloud_request("changed", source))
    assert submitted.status_code == 202
    # Independently authenticated owner can inspect the result after the browser signed out.
    turn = public(client, submitted.json())
    assert len(model.steps) == 2 and model.steps[-1]["observations"][-1]["count"] == 0
    expected = "AUTH_REQUIRED" if change == "logout" else "WORKBENCH_SCOPE_CHANGED"
    assert turn["result"]["reason"] == expected, turn
    assert "generation" not in turn["result"] and counts(database) == (0, 0, 0)


def test_another_writer_publishes_after_empty_lookup(course, database):
    client, source, model = course
    queued = client.post(GEN, headers=OWNER, json=request_for(source)).json()

    def decide(data):
        if data["observations"]:
            # A separate job completes while the planner still sees a count of zero.
            client.app.state.generation.run(queued["job_id"])
        return choose_from_observation(data)

    model.choose = decide
    turn = ask(client, cloud_request("new-note", source), SAME)
    assert len(model.steps) == 2 and model.steps[-1]["observations"][-1]["count"] == 0
    assert turn["result"]["reason"] == "NOTE_VERSION_CONFLICT", turn
    assert not {"generation", "proposal"} & turn["result"].keys()
    assert counts(database) == (1, 1, 1)


@pytest.mark.parametrize("published,revise,action,reason", [
    (0, False, "propose_note_edit", "CHAT_TASK_CONFLICT"),
    (1, False, "prepare_generation", "CHAT_TASK_CONFLICT"),
    (1, True, "prepare_generation", "CHAT_CONTINUE_SCOPE"),
    (2, False, "propose_note_edit", "CHAT_CONTINUE_AMBIGUOUS"),
])
def test_model_cannot_contradict_note_receipts(course, database, roots, published, revise, action, reason):
    client, source, model = course
    for index in range(published):
        request = request_for(source, relative_path=f"notes/note-{index}.md", idempotency_key=f"note-{index}")
        queued = client.post(GEN, headers=OWNER, json=request).json()
        assert client.app.state.generation.run(queued["job_id"])["state"] == "COMPLETED"
    if revise:
        # This PDF has no notes for its new revision, but a historical note still exists.
        pdf = roots[0] / "lecture.pdf"
        pdf.write_bytes(pdf.read_bytes() + b"\n")
        service = client.app.state.service
        job = service.sync_pdf("lecture.pdf", allow_cloud=True)
        source = complete(service, FakeParser("new"), job["job_id"])

    def decide(data):
        return {"action": action} if data["observations"] else choose_from_observation(data)

    model.choose = decide
    turn = ask(client, cloud_request("wrong-branch", source), SAME)
    assert model.steps[-1]["observations"][-1]["count"] == (0 if revise else published)
    assert turn["result"]["reason"] == reason, turn
    assert not {"generation", "proposal"} & turn["result"].keys()
    assert not model.editor.calls and counts(database) == (published,) * 3


@windows
def test_organize_then_read_only_completed_moves_and_finish(database, roots):
    def choose(data):
        if not data["observations"]:
            return {"action": "plan_organization"}
        if len(data["observations"]) == 1:
            return {"action": "read_content", "mode": "overview"}
        return {"action": "finish"}

    model = DecisionModel(choose)
    root = roots[0]
    for folder in ("00_inbox", "sources/courses"):
        (root / folder).mkdir(parents=True)
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        docs = []
        for name, title in (("课程-01", "Orchid"), ("03", "Excluded")):
            path = f"00_inbox/{name}.md"
            (root / path).write_text(f"# {title}\n\n{title} sample.", encoding="utf8")
            docs.append(service.sync_markdown(path))
        service.index_documents()
        request = body("compound", question="按规则整理收件箱，再分别总结刚才归位的资料") | {
            "allow_generation_cloud": True}
        turn = ask(client, request, SAME)
        assert turn["status"] == "partial", turn
        assert actions(turn) == [("plan_organization", "model"), ("read_content", "model")]
        assert [len(step["observations"]) for step in model.steps] == [0, 1]
        trace = turn["result"]["trace"]
        assert trace["goals"] == [dict(action="plan_organization", status="partial"),
                                  dict(action="overview", status="partial")]
        assert trace["termination"] == "partial"
        assert {e["file_id"] for e in turn["result"]["evidence"]} == {docs[0]["file_id"]}
        assert "Excluded" not in str(model.reader.calls)
        assert (root / "sources/courses/课程-01.md").is_file()
        assert (root / "00_inbox/03.md").is_file()
        assert ask(client, request, SAME)["turn_id"] == turn["turn_id"]
        assert len(model.steps) == 2 and len(model.reader.calls) == 1

        # An already bound batch can be summarized and closed in one decision.
        follow = body("follow", question="概述一下刚刚归位的资料") | {
            "allow_generation_cloud": True, "thread_id": turn["thread_id"]}
        model.choose = lambda data: ({"action": "get_task_status"} if not data["observations"]
                                     else {"action": "read_content", "mode": "overview", "then": "finish"})
        summary = ask(client, follow, SAME)
        assert summary["status"] == "partial"
        assert summary["result"]["limitations"] == ["opening_only"]
        assert {e["file_id"] for e in summary["result"]["evidence"]} == {docs[0]["file_id"]}
        assert len(model.steps) == 4 and len(model.reader.calls) == 2


BATCH = "按规则整理收件箱，再找出其中涉及 Orchid 的课件，如果还没有正式笔记，就准备生成一篇笔记"


@windows
@pytest.mark.parametrize("second_topic", ["Orchid", "Juniper"])
def test_condition_uses_only_a_unique_full_text_match_after_the_move(database, roots, second_topic):
    def choose(data):
        observations = data["observations"]
        if not observations:
            return {"action": "plan_organization"}
        last = observations[-1]
        if last["action"] == "plan_organization":
            return {"action": "find_items", "mode": "filter", "keywords": "Orchid"}
        if last["mode"] == "filter":
            return {"action": "find_items", "mode": "notes"}
        return choose_from_observation(data)

    model = DecisionModel(choose)
    root = roots[0]
    for folder in ("00_inbox", "sources/courses"):
        (root / folder).mkdir(parents=True)
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        client.app.state.generation.model = FakeGenerationModel()
        docs = []
        pdf = (FIXTURES / "source/reading-guide.pdf").read_bytes()
        for i, topic in enumerate(("Orchid", second_topic)):
            path = f"00_inbox/课程-{i}.pdf"
            (root / path).write_bytes(pdf + b"\n" * i)
            job = service.sync_pdf(path, allow_cloud=True)
            docs.append(complete(service, FakeParser(topic), job["job_id"]))
        service.index_documents()
        request = body("batch", question=BATCH) | {"allow_generation_cloud": True}
        turn = ask(client, request, SAME)
        for i in range(2):
            assert (root / f"sources/courses/课程-{i}.pdf").read_bytes() == pdf + b"\n" * i
        assert counts(database) == (0, 0, 0)
        if second_topic == "Orchid":
            assert turn["status"] == "needs_clarification", turn
            assert "generation" not in turn["result"] and len(model.steps) == 2
            return

        assert turn["status"] == "generation_ready", turn
        assert turn["result"]["generation"]["source"]["file_id"] == docs[0]["file_id"]
        assert [(item["action"], item.get("mode")) for item in model.steps[-1]["observations"]] == [
            ("plan_organization", None), ("find_items", "filter"), ("find_items", "notes")]
        assert [item["count"] for item in model.steps[-1]["observations"]] == [2, 1, 0]
        assert actions(turn)[-1] == ("prepare_generation", "model")
        assert len(model.steps) == 4
        # The bottom bar must accept this exact version even after the file moved.
        post = settings(client, docs[0], turn)
        queued = client.post(GEN, headers=SAME, json=post)
        assert queued.status_code == 202, queued.text
        assert ask(client, request, SAME)["result"]["generation"]["job_id"] == queued.json()["job_id"]
        assert len(model.steps) == 4 and counts(database) == (1, 0, 0)


def test_trailing_restriction_prevents_moves_even_when_model_insists(database, roots):
    model = DecisionModel(lambda _: {"action": "plan_organization"})
    root = roots[0]
    for folder in ("00_inbox", "sources/courses"):
        (root / folder).mkdir(parents=True)
    with client_for(database, roots, model) as client:
        login_with_models(client)
        path = "00_inbox/课程-待确认.md"
        (root / path).write_text("# Orchid", encoding="utf8")
        client.app.state.service.sync_markdown(path)
        for i, suffix in enumerate(("先不动", "等我确认再执行", "不执行")):
            request = body(f"wait-{i}", question=BATCH + "，" + suffix)
            turn = ask(client, request | {"allow_generation_cloud": True}, SAME)
            assert turn["status"] == "needs_clarification", turn
            assert "generation" not in turn["result"]
            assert (root / path).read_text(encoding="utf8") == "# Orchid"
        with database.connect() as db:
            assert db.scalar(select(OrganizationOperation.operation_id)) is None
