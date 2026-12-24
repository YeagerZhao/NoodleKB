"""Real filesystem and isolated DB, with no external model traffic."""
from pathlib import Path
import json

from noodlekb.folder_sync import sync_folder
from test_project_preparation import AUTH, URL, add_vectors, desk, submit  # noqa: F401


def test_external_binding_and_move_permission(desk, monkeypatch):
    client, service, library = desk
    external = library.parent / "My courses" / "lecture"
    external.mkdir(parents=True)
    original = external / "Lesson.md"
    original.write_text("# 星云课堂\n\n星云的形成过程。", encoding="utf8")
    create = dict(name="天文课", workspace="学习", mode="bind", directory=str(external))
    reply = client.post(URL, headers=AUTH, json=create)
    assert reply.status_code == 200, reply.text
    project = reply.json()
    assert Path(project["path"]) == external and not project["allow_moves"]
    assert not service.list_files() and not (library / project["prefix"]).exists()
    uri = f"{URL}/{project['id']}"
    preview = submit(client, project, dict(action="preview", request_id="preview"))
    assert len(preview["items"]) == 1 and not service.list_files()
    prepare = dict(action="prepare", organize=True, request_id="move", allow_cloud=True)
    assert client.post(uri+"/runs", headers=AUTH, json=prepare).status_code == 403
    first = submit(client, project, dict(action="prepare", organize=False, request_id="local"))
    assert first["summary"]["indexed"] == 1 and original.is_file()
    fixed = first["items"][0]
    assert not sync_folder(service)["withdrawn"]
    assert fixed["file_id"] in client.get(uri+"/graph", headers=AUTH).text
    service.stop()
    service.start()
    assert service._source(fixed["path"])[0] == original

    def classify(self, task, data, *, guard):
        guard()
        assert "My courses" not in json.dumps(data)
        return dict(action="place", folder_id=0, new_folder="天文", signal="星云"), {}

    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
    add_vectors(service, [])
    assert client.put(uri+"/permissions", headers=AUTH, json={"allow_moves": True}).is_success
    result = submit(client, project, prepare)
    assert result["summary"]["moved"] == result["summary"]["ready"] == 1, result
    placed = external / "天文" / original.name
    assert placed.is_file() and not original.exists()
    assert "My courses" not in json.dumps(result)
    source = {k:fixed[k] for k in ("file_id","revision_id")}
    remove = dict(request_id="withdraw", action="remove", **source)
    preview = client.post(uri+"/files", headers=AUTH, json=remove).json()
    assert client.post(uri+"/files", headers=AUTH, json=remove | dict(
        confirm=True, preview_digest=preview["digest"])).is_success
    assert not placed.exists()
    assert client.put(uri+"/permissions", headers=AUTH, json={"allow_moves": False}).is_success
    assert client.post(uri+"/files", headers=AUTH, json=dict(request_id="undo", action="restore", **source)).is_success
    assert placed.exists() and not (library / project["prefix"]).exists()


def test_blank_root_and_replaced_folder_are_not_interchangeable(desk, monkeypatch):
    client, service, library = desk
    parent = library.parent / "outside"
    parent.mkdir()
    monkeypatch.setattr("noodlekb.project_picker.pick_folder", lambda: str(parent))
    assert client.post(URL + "/pick-folder").status_code == 401
    assert client.post(URL + "/pick-folder", headers=AUTH).json()["path"] == str(parent)
    body = dict(workspace="Independent", name="甲", directory=str(parent), mode="create")
    result = client.post(URL, headers=AUTH, json=body)
    assert result.is_success, result.text
    project = result.json()
    target = parent / "甲"
    assert Path(project["path"]) == target and not list(target.iterdir())
    assert not (library / project["prefix"]).exists()
    nested = target / "nested"
    nested.mkdir()
    for excluded in (target, nested, parent, service.data_root, library, library / "not-here"):
        deny = client.post(URL, headers=AUTH, json=dict(body, name="不同名字", mode="bind", directory=str(excluded)))
        assert deny.status_code in (409, 422), deny.text
    assert not (library / "not-here").exists()
    target.rename(parent / "renamed")
    target.mkdir()
    (target / "wrong.md").write_text("must not index", encoding="utf-8")
    run = client.post(URL + "/" + project["id"] + "/runs", headers=AUTH, json={
        "action":"prepare", "organize": False, "request_id":"check"})
    assert run.status_code == 409 and not service.list_files()
    assert client.get(URL, headers=AUTH).is_success


def test_one_folder_request_creates_or_reopens_by_path(desk):
    client, service, library = desk

    def open_folder(path):
        return client.post(URL, headers=AUTH, json={"directory": str(path)})

    first = library.parent / "Learning" / "课程"
    reply = open_folder(first)
    assert reply.is_success, reply.text
    new = reply.json()
    assert first.is_dir() and not any(first.iterdir())
    assert new["name"] == "课程" and not new["allow_moves"]
    assert client.put(f"{URL}/{new['id']}/permissions", headers=AUTH, json={"allow_moves": True}).is_success
    reopened = open_folder(first.as_posix() + "/").json()
    assert reopened["id"] == new["id"] and reopened["allow_moves"]
    second = library.parent / "Research" / "课程"
    second.mkdir(parents=True)
    source = second / "existing.md"
    source.write_text("original", encoding="utf8")
    separate = open_folder(second).json()
    assert separate["id"] != new["id"] and separate["name"] != new["name"]
    assert source.read_text(encoding="utf8") == "original" and not service.list_files()
    assert open_folder(source).is_error
    assert open_folder(second / "subfolder").is_error and not (second / "subfolder").exists()
    assert open_folder(service.data_root / "new").is_error and not (service.data_root / "new").exists()
    first.rename(first.with_name("moved"))
    assert open_folder(first).status_code == 409 and not first.exists()
    first.mkdir()
    assert open_folder(first).status_code == 409
    assert len(client.get(URL, headers=AUTH).json()["projects"]) == 2


def test_one_folder_request_preserves_legacy_binding(desk):
    client, _, library = desk
    old = client.post(URL, headers=AUTH, json=dict(name="原项目", workspace="原工作区")).json()
    same = client.post(URL, headers=AUTH, json={"directory":str(library / old["prefix"])})
    assert same.json() == old
