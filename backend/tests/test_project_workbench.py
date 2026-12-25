"""Exercise real project boundaries via the HTTP app, without external providers."""
import base64
from time import monotonic, sleep

from test_project_preparation import AUTH, URL, create, desk  # noqa: F401


def test_file_intake_preview_restore_and_graph(desk):
    client, service, root = desk
    a, b = create(client, "A"), create(client, "B")
    url = f"{URL}/{a['id']}/files"
    graph = f"{URL}/{a['id']}/graph"
    payload = dict(request_id="add", action="import", filename="a.md",
                   content_base64=base64.b64encode(b"# Title\nA private observation.").decode())
    assert client.post(url, json=payload).status_code == 401
    assert client.post(url, headers=AUTH, json=payload | {"filename": "../../B/a.md"}).status_code == 409
    response = client.post(url, headers=AUTH, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    run = result["run"]
    end = monotonic() + 20
    while run["state"] == "running":
        assert monotonic() < end
        sleep(.05)
        run = client.get(f"{URL}/{a['id']}/runs/{run['id']}", headers=AUTH).json()
    assert run["summary"]["indexed"] == 1
    assert client.post(url, headers=AUTH, json=payload).json()["run"]["id"] == run["id"]
    assert client.post(url, headers=AUTH, json=payload | {"request_id": "again"}).status_code == 409
    path = root / result["path"]
    assert path.is_file()
    source = {k: result[k] for k in ("file_id", "revision_id")}
    assert result["file_id"] in client.get(graph, headers=AUTH).text
    assert result["file_id"] not in client.get(f"{URL}/{b['id']}/graph", headers=AUTH).text
    remove = dict(request_id="remove", action="remove", **source)
    assert client.post(f"{URL}/{b['id']}/files", headers=AUTH, json=remove).status_code == 409
    preview = client.post(url, headers=AUTH, json=remove).json()
    assert preview["state"] == "preview" and path.is_file()
    assert client.post(url, headers=AUTH, json=remove | {"confirm": True}).status_code == 409
    confirm = remove | {"confirm": True, "preview_digest": preview["digest"]}
    for _ in range(2):
        assert client.post(url, headers=AUTH, json=confirm).json()["state"] == "completed"
    assert not path.exists()
    assert result["file_id"] not in client.get(graph, headers=AUTH).text
    restore = dict(request_id="undo", action="restore", **source)
    path.write_bytes(b"# Different")
    assert client.post(url, headers=AUTH, json=restore).status_code == 409
    assert path.read_bytes() == b"# Different"
    path.rename(path.with_suffix(".other"))
    assert client.post(url, headers=AUTH, json=restore).json()["file_id"] == source["file_id"]
    assert path.read_bytes() == base64.b64decode(payload["content_base64"])
    assert result["file_id"] in client.get(graph, headers=AUTH).text
    assert not client.get(url, headers=AUTH).json()["removed"]


def test_project_conversation_cannot_change_folders(desk, monkeypatch):
    client, service, root = desk
    a, b = create(client, "A"), create(client, "B")
    url = "/v1/workbench/chat/turns"
    def choose(self, task, data, *, guard):
        guard()
        assert task == "agent_step"
        return {"action": "prepare_project", "mode": "preview"}, {}
    monkeypatch.setattr("noodlekb.workbench_chat_graph.AnswerClientModel.invoke", choose)
    msg = dict(project_id=a["id"], selected_sources=[], client_turn_id="preview-one",
               text="先盘点项目，不要移动。", allow_generation_cloud=True)
    response = client.post(url, headers=AUTH, json=msg)
    assert response.status_code == 202, response.text
    handle = response.json()
    turn = client.get(url + "/" + handle["turn_id"], headers=AUTH).json()
    assert turn["result"]["project_run"]["project_id"] == a["id"]
    assert client.post(url, headers=AUTH, json=msg).json()["turn_id"] == handle["turn_id"]
    another = msg | dict(client_turn_id="local-two", thread_id=handle["thread_id"])
    assert client.post(url, headers=AUTH, json=another | dict(project_id=b["id"])).is_error
    assert client.post(url, headers=AUTH, json=another | dict(current_folder=b["prefix"])).is_error
    assert client.post(url, headers=AUTH, json=another | dict(browse_scope={
        "kind": "folder", "folder": a["prefix"] + "/../B"})).is_error
    threads = "/v1/workbench/chat/threads?project_id="
    assert handle["thread_id"] in client.get(threads + a["id"], headers=AUTH).text
    assert handle["thread_id"] not in client.get(threads + b["id"], headers=AUTH).text


def test_conclusion_change_preserves_figures_and_math():
    from noodlekb.workbench_chat_edit import section_parts
    from noodlekb.errors import KnowledgeError
    import pytest

    text = "# Title\n\n## Section\n\n**核心结论：** 由 $w$ 判定。\n\n随后说明推导。\n\n![figure](assets/a.png)\n"
    with pytest.raises(KnowledgeError):
        section_parts(text, 3)
    left, content, right, head = section_parts(text, 3, conclusion=True)
    assert content == "由 $w$ 判定。"
    assert left + content + right == text
    assert "核心结论" in head["title"]
    with pytest.raises(KnowledgeError):
        section_parts(text.replace("核心结论", "其他段落"), 3, conclusion=True)


def test_no_consent_or_privacy_veto_cannot_dispatch_project_commands(desk, monkeypatch):
    from unittest.mock import Mock
    client, _, _ = desk
    project = create(client, "Local")
    invoke, start = Mock(side_effect=AssertionError), Mock(side_effect=AssertionError)
    monkeypatch.setattr("noodlekb.workbench_chat_graph.AnswerClientModel.invoke", invoke)
    monkeypatch.setattr("noodlekb.projects.start_run", start)
    url = "/v1/workbench/chat"
    for i, (cloud, text) in enumerate([(False, "盘点整个项目"), (False, "继续上次的整理"),
                                       (True, "先盘点项目，不要移动，不要上传。")]):
        msg = dict(project_id=project["id"], selected_sources=[], client_turn_id=f"local-{i}",
                   text=text, allow_generation_cloud=cloud)
        assert client.post(url + "/turns", headers=AUTH, json=msg).status_code == 403
    invoke.assert_not_called()
    start.assert_not_called()
    assert client.get(url + "/threads?project_id=" + project["id"], headers=AUTH).json()["threads"] == []


def test_model_can_propose_indexing_or_moves_but_cannot_authorize_them(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from noodlekb.access import OWNER, Actor
    from noodlekb.errors import KnowledgeError
    from noodlekb.project_chat import ProjectTurn, confirm_project

    calls = []

    def start(app, project_id, **kwargs):
        calls.append((kwargs["action"], kwargs["organize"]))
        return {"id": "run"}

    monkeypatch.setattr("noodlekb.projects.start_run", start)
    runtime = SimpleNamespace(guard=lambda: None, allow_cloud=True, turn_id="turn")
    project = dict(id="course", allow_moves=True)
    app = SimpleNamespace(state=SimpleNamespace(service=object()))
    monkeypatch.setattr("noodlekb.project_chat.get_project", lambda *_: project)

    def request(text, mode):
        turn = ProjectTurn(app, project, "root", text)
        return turn.selected(runtime, dict(action="prepare_project", mode=mode))["outcome"]

    # Old checkpoints and mistaken model choices cannot bypass confirmation.
    old = ProjectTurn(None, project, "prepare", "帮我整理一下这门课的复习重点。")
    assert "project_run" not in old.invoke(runtime)["outcome"]
    assert "project_run" not in request("帮我整理一下这门课的复习重点。", "organize")
    index = request("把这个文件夹弄到能搜的状态。", "index")["project_proposal"]
    move = request("把这些资料各放到合适的地方吧，做笔记的事以后再说。", "organize")["project_proposal"]
    assert not calls and not index["organize"] and move["organize"] and not move["then_batch"]
    with pytest.raises(KnowledgeError, match="本人"):
        confirm_project(app, Actor("reader"), "turn", move)
    project["allow_moves"] = False
    with pytest.raises(KnowledgeError, match="移动"):
        confirm_project(app, OWNER, "turn", move)
    assert not calls
    confirm_project(app, OWNER, "turn", index)
    assert calls == [("prepare", False)]


def test_resume_indexing_does_not_inherit_previous_moves(monkeypatch):
    from unittest.mock import MagicMock
    from noodlekb.project_chat import ProjectTurn

    runtime = MagicMock(allow_cloud=True, thread_id="thread", turn_id="turn")
    runtime.service.engine.connect.return_value.__enter__.return_value.scalar.return_value = "run"
    monkeypatch.setattr("noodlekb.projects.get_run", lambda *_: {"id": "run", "organize": True})
    start = MagicMock(return_value={"id": "run"})
    monkeypatch.setattr("noodlekb.projects.start_run", start)
    project = dict(id="course", allow_moves=True)
    text = "继续上次没完成的建索引任务。"
    result = ProjectTurn(None, project, "root", text).selected(runtime, {"action": "prepare_project", "mode": "resume"})["outcome"]
    assert result["project_proposal"]["run_id"] == "run"
    assert result["project_proposal"]["organize"] and "移动" in result["project_message"]
    start.assert_not_called()


def test_stale_intake_receipt_and_batch_are_not_permission_to_use_new_revision(desk):
    import pytest
    from uuid import uuid4
    from sqlalchemy.orm import Session
    from noodlekb.errors import KnowledgeError
    from noodlekb.projects import start_run
    from noodlekb.generation_jobs import _check_batch

    client, service, root = desk
    a, b = create(client, "first"), create(client, "second")
    path = a["prefix"] + "/intake.md"
    (root / path).write_text("v1")
    initial = service.sync_markdown(path)
    (root / path).write_text("v2")
    current = service.sync_markdown(path)
    assert initial["file_id"] == current["file_id"]
    with pytest.raises(KnowledgeError):
        start_run(client.app, a["id"], request_id="stale", only_file_id=initial["file_id"],
                  only_revision_id=initial["revision_id"], allow_cloud=True)
    assert not client.get(f"{URL}/{a['id']}/runs", headers=AUTH).json()["runs"]
    with Session(service.engine) as db:
        key = f"batch:manual:{a['id']}:{uuid4()}:{initial['file_id']}"
        with pytest.raises(KnowledgeError):
            _check_batch(db, key, initial)
        with pytest.raises(KnowledgeError):
            _check_batch(db, key.replace(a["id"], b["id"]), current)
        _check_batch(db, key, current)
        with pytest.raises(KnowledgeError):
            _check_batch(db, f"batch:unknown:{initial['file_id']}", current)
