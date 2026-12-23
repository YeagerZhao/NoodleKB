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


def test_project_conversation_cannot_change_folders(desk):
    client, service, root = desk
    a, b = create(client, "A"), create(client, "B")
    url = "/v1/workbench/chat/turns"
    msg = dict(project_id=a["id"], selected_sources=[], client_turn_id="local-one", text="先盘点项目，不要移动，不要上传。")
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


def test_project_resume_cannot_expand_user_authority():
    from noodlekb.project_chat import allowed_project_action

    for text in ("继续上次未完成的整理，但不要移动", "如何继续上次未完成的整理？", "继续上次整理，不要上传"):
        assert allowed_project_action(text, 0) == "status"
    for text in ("请整理勾选的文件", "只整理选中的两份文件", "请整理这份笔记", "请整理成笔记"):
        assert allowed_project_action(text, 0) not in ("prepare", "resume")
    assert allowed_project_action("请整理这些文件", 2) is None
    assert allowed_project_action("请继续上次没完成的整理和建索引任务。", 0) == "resume"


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
