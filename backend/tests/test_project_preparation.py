"""Project A must stay isolated from B, including scans, model inputs and recovery."""
import json
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from noodlekb.access import OWNER
from noodlekb.api import create_app
from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig
from noodlekb.errors import KnowledgeError
from noodlekb.organization_plan import build_plan
from noodlekb.settings import Settings
from test_pdf_ingest import FIXTURES, FakeParser, complete

URL = "/v1/workbench/projects"
KEY = "only-for-isolated-project-test-12345"
AUTH = {"Authorization": "Bearer " + KEY}


def create(client, name):
    result = client.post(URL, headers=AUTH, json={"workspace": "课程", "name": name})
    assert result.status_code == 200, result.text
    return result.json()


def submit(client, project, body):
    path = URL + "/" + project["id"] + "/runs"
    response = client.post(path, headers=AUTH, json=body)
    assert response.status_code == 202, response.text
    run = response.json()
    end = monotonic() + 24
    while run["state"] == "running":
        assert monotonic() < end, run
        sleep(.05)
        run = client.get(path + "/" + run["id"], headers=AUTH).json()
    assert run["state"] != "interrupted", run
    return run


@pytest.fixture
def desk(database, roots):
    settings = Settings(database.url.render_as_string(hide_password=False), *roots, KEY,
                        answer_allow_generation_cloud=True, answer_api_key="local",
                        answer_base_url="https://fake.invalid/v1", answer_model="test")
    with TestClient(create_app(settings)) as client:
        yield client, client.app.state.service, roots[0]


def add_vectors(service, calls):
    def handler(req):
        data = json.loads(req.content)["input"]
        calls.extend(data)
        return httpx.Response(200, json={"usage": {"total_tokens": 1}, "data": [
            {"index": i, "embedding": [1.0] * 1024} for i in range(len(data))]})
    service.embedding_client = EmbeddingClient(EmbeddingConfig(
        "test", "https://fake.invalid/v1", chunk_profile=service.index_profile.hash),
        transport=httpx.MockTransport(handler))


def test_project_range_and_incomplete_discovery(desk, monkeypatch):
    client, service, root = desk
    assert client.get(URL).status_code == 401
    a, b = create(client, "A_1"), create(client, "A21")
    for prefix in ("sources/课程", a["prefix"] + "/other", "sources/../outside", "notes/dir"):
        response = client.post(URL, headers=AUTH, json={"workspace": "test", "name": "C", "prefix": prefix})
        assert response.status_code in {409, 422}
    for proj in (a, b):
        (root / proj["prefix"] / "same.md").write_text("# " + proj["name"], encoding="utf8")
    b_row = service.sync_markdown(b["prefix"] + "/same.md")
    initial = submit(client, a, dict(action="preview", request_id="pre"))
    assert len(initial["items"]) == 1 and initial["items"][0]["path"].startswith(a["prefix"])
    assert [row["file_id"] for row in service.list_files()] == [b_row["file_id"]]
    local = submit(client, a, dict(action="prepare", request_id="index", organize=False))
    assert local["summary"]["indexed"] == 1
    snapshot = submit(client, a, dict(action="preview", request_id="check-index"))
    assert snapshot["summary"]["indexed"] == 1 and snapshot["summary"]["ready"] == 0
    assert "本地可搜，向量未就绪" in snapshot["items"][0]["reason"]
    (root / a["prefix"] / "same.md").unlink()
    with monkeypatch.context() as m:
        def deny(_):
            raise PermissionError()
        m.setattr("noodlekb.folder_sync.scandir", deny)
        run = submit(client, a, dict(action="prepare", request_id="deny", organize=False))
    assert run["state"] == "partial" and run["withdrawn"] == []
    assert len(service.list_files()) == 2
    retry = submit(client, a, dict(action="resume", run_id=run["id"], request_id="retry"))
    assert retry["id"] == run["id"] and len(retry["withdrawn"]) == 1
    assert [row["file_id"] for row in service.list_files()] == [b_row["file_id"]]
    foreign_path = URL + "/" + b["id"] + "/runs/" + retry["id"]
    assert client.get(foreign_path, headers=AUTH).status_code == 404


def test_content_suggestions_use_only_frozen_project_sources_without_preparing_or_moving(desk, monkeypatch):
    from types import SimpleNamespace
    from noodlekb.project_chat import ProjectTurn

    client, service, root = desk
    project = create(client, "Course")
    client.put(f"{URL}/{project['id']}/permissions", headers=AUTH, json={"allow_moves": False}).raise_for_status()
    project["allow_moves"] = False
    folder = root / project["prefix"]
    (folder / "01.md").write_text("# 第一讲\n\n光谱和星云。", encoding="utf8")
    doc = service.sync_markdown(project["prefix"] + "/01.md")
    (folder / "02.md").write_text("# 不应外发的新增资料", encoding="utf8")
    seen, calls = [], []

    def classify(self, task, data, *, guard):
        guard()
        seen.append(data)
        return dict(action="place", folder_id=0, new_folder="天文", signal="星云"), {"total_tokens": 32}

    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
    runtime = SimpleNamespace(service=service, actor=OWNER, guard=lambda: None, allow_cloud=True,
                              scope=[tuple(doc[k] for k in ("file_id", "revision_id", "view_id"))],
                              observe=lambda *args: calls.append(args), meter={"sends": 0})
    turn = ProjectTurn(client.app, project, "root", "这门课的资料怎么分好？先不要操作。")
    result = turn.selected(runtime, {"action": "prepare_project", "mode": "suggest"})["outcome"]
    assert "01.md → 天文" in result["project_message"] and "星云" in result["project_message"]
    assert "02.md → 保留原位" in result["project_message"]
    assert len(seen) == 1 and "不应外发" not in json.dumps(seen, ensure_ascii=False)
    assert calls[0][-1]["total_tokens"] == 32
    assert sorted(p.name for p in folder.iterdir()) == ["01.md", "02.md"]
    assert len(service.list_files(prefix=project["prefix"])) == 1
    assert not client.get(f"{URL}/{project['id']}/runs", headers=AUTH).json()["runs"]

    # A common course cover is not a useful topic. Reconsider the two
    # grounded recommendations together without ever making a move plan.
    (folder / "恒星光谱.md").write_text("# 第二讲\n\n星云与恒星光谱。", encoding="utf8")
    other = service.sync_markdown(project["prefix"] + "/恒星光谱.md")
    runtime.scope.append(tuple(other[k] for k in ("file_id", "revision_id", "view_id")))

    def review(self, task, data, *, guard):
        if task != "review":
            return classify(self, task, data, guard=guard)
        guard()
        docs = data["documents"]
        assert {d["filename"] for d in docs} == {"01.md", "恒星光谱.md"}
        return {"changes": [{"ids": [d["id"] for d in docs], "topic": "光谱分析"}]}, {}

    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", review)
    result = turn.selected(runtime, {"action": "prepare_project", "mode": "suggest"})["outcome"]
    assert result["project_message"].count("→ 光谱分析") == 2
    assert sorted(p.name for p in folder.iterdir()) == ["01.md", "02.md", "恒星光谱.md"]
    assert not client.get(f"{URL}/{project['id']}/runs", headers=AUTH).json()["runs"]


def test_content_move_replay_and_index_recovery(desk, monkeypatch):
    client, service, root = desk
    a, b = create(client, "A"), create(client, "SECRET-B")
    source = root / a["prefix"] / "Lesson.md"
    source.write_text("# 星云课堂\n\n星云的形成过程。", encoding="utf8")
    (root / b["prefix"] / "Lesson.md").write_text("# SECRET-B", encoding="utf8")
    b_ref = service.sync_markdown(b["prefix"] + "/Lesson.md")
    decisions = []

    def classify(self, task, data, *, guard):
        guard()
        decisions.append(data)
        return dict(action="place", folder_id=0, new_folder="天文", signal="星云"), {"total_tokens": 32}

    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
    req = dict(action="prepare", request_id="organize", allow_cloud=True)
    first = submit(client, a, req)
    assert first["state"] == "partial" and first["summary"]["moved"] == 1, first
    assert first["items"][0]["code"] == "EMBEDDING_NOT_CONFIGURED"
    assert len(decisions) == 1 and "SECRET-B" not in json.dumps(decisions)
    assert (root / a["prefix"] / "天文/Lesson.md").is_file() and not source.exists()
    assert submit(client, a, req) == first
    conflict = client.post(URL + "/" + a["id"] + "/runs", headers=AUTH, json=req | {"organize": False})
    assert conflict.status_code == 409
    embeddings = []
    add_vectors(service, embeddings)
    retry = submit(client, a, dict(action="resume", run_id=first["id"], request_id="retry", allow_cloud=True))
    assert retry["state"] == "completed" and retry["summary"]["ready"] == 1, retry
    assert retry["items"][0]["operation_id"] == first["items"][0]["operation_id"]
    assert len(embeddings) == 1 and "SECRET-B" not in embeddings[0]
    snapshot = submit(client, a, dict(action="preview", request_id="check-vectors"))
    assert snapshot["summary"]["ready"] == 1 and "本地可搜，向量就绪" in snapshot["items"][0]["reason"]
    rescan = submit(client, a, req | {"request_id": "rescan"})
    assert rescan["id"] != first["id"] and rescan["summary"]["moved"] == 0
    assert rescan["summary"]["ready"] == 1
    assert len(decisions) == len(embeddings) == 1
    assert service.list_files(prefix=b["prefix"])[0]["file_id"] == b_ref["file_id"]
    with pytest.raises(KnowledgeError, match="独立项目"):
        build_plan(service, OWNER, prefix="sources")


def test_project_suggestion_grounds_a_topic_beyond_the_cover_and_recap(desk, monkeypatch):
    from types import SimpleNamespace
    from noodlekb.project_preparation import suggest_project

    client, service, root = desk
    project = create(client, "研讨课")
    prefix = project["prefix"]
    path = prefix + "/lecture.pdf"
    (root / path).write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    doc = service.sync_pdf(path, allow_cloud=True)
    doc["view_id"] = complete(service, FakeParser(), doc["job_id"])["view_id"]

    def read(*, page, actor, **identity):
        return dict(identity, page=page, page_count=12,
                    text={1: "课程总览", 2: "上周回顾", 5: "恒星演化", 9: "光谱分析"}[page] * 200)

    def classify(self, task, data, *, guard):
        guard()
        assert len(data["excerpt"]) <= 900
        assert "光谱分析" in data["excerpt"]
        return dict(action="place", folder_id=0, new_folder="天体物理", signal="光谱分析"), {}

    monkeypatch.setattr(service, "read_revision", read)
    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
    runtime = SimpleNamespace(service=service, actor=OWNER, guard=lambda: None, allow_cloud=True,
                              scope=[tuple(doc[k] for k in ("file_id", "revision_id", "view_id"))],
                              observe=lambda *args: None, meter={"sends": 0})
    result = suggest_project(runtime, prefix, "这门课按内容怎么整理比较好？")
    assert "lecture.pdf → 天体物理" in result and "第 9 页" in result
    assert (root / path).is_file() and not (root / prefix / "天体物理").exists()


@pytest.mark.parametrize("category", ["历史", None, "../外部"])
def test_project_cover_cannot_authorize_a_bare_root_move(desk, monkeypatch, category):
    client, service, root = desk
    project = create(client, "讲义")
    source = root / project["prefix"] / "guide.pdf"
    source.write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    ref = service.sync_pdf(project["prefix"] + "/guide.pdf", allow_cloud=True)
    complete(service, FakeParser(), ref["job_id"])
    calls = []

    def classify(self, task, data, *, guard):
        guard()
        calls.append(data)
        if len(calls) == 1:
            return dict(action="place", folder_id=0, signal="Chapter 1"), {}
        return dict(action="place", folder_id=0, new_folder=category, signal="Chapter 2"), {}

    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
    add_vectors(service, [])
    run = submit(client, project, dict(action="prepare", request_id="cover", allow_cloud=True))
    assert len(calls) == 2 and calls[0]["can_read_more"] and not calls[1]["can_read_more"]
    assert "Chapter 2" in calls[1]["excerpt"] and "Chapter 3" not in json.dumps(calls)
    if category == "历史":
        assert run["summary"]["moved"] == 1 and (source.parent / category / source.name).is_file()
    else:
        assert run["summary"]["moved"] == 0 and source.is_file()
        assert run["items"][0]["decision"] == "invalid_target"
        assert not (source.parent.parent / "外部").exists()


def test_project_review_splits_overbroad_category_without_escaping_root(desk, monkeypatch):
    """Replay the broad first-pass destination seen with a mixed course collection."""
    client, service, root = desk
    project = create(client, "课件")
    folder = root / project["prefix"]
    titles = ["线性分类与间隔", "支持向量机", "卷积网络", "图像空间滤波"]
    for i, title in enumerate(titles):
        (folder / f"{i}.md").write_text("# " + title, encoding="utf8")
    requests = []

    def replay(messages, *, before_send):
        before_send()
        data = json.loads(messages[1]["content"])
        requests.append(data)
        assert data["project_root"] == project["prefix"]
        if "documents" in data:
            assert "JSON" in messages[0]["content"]
            ids = {row["title"].strip("# "): row["id"] for row in data["documents"]}
            payload = {"changes": [
                {"ids": [ids[title] for title in titles[:2]], "topic": "机器学习"},
                {"ids": [ids[title] for title in titles[2:]], "topic": "计算机视觉"},
            ]}
        else:
            assert "以宽泛学科或领域为名" not in messages[0]["content"]
            payload = dict(action="place", folder_id=0, new_folder="人工智能", signal=data["title"].strip("# "))
        return SimpleNamespace(payload=payload, usage={})

    monkeypatch.setattr(service.answer_client, "generate", replay)
    add_vectors(service, [])
    run = submit(client, project, dict(action="prepare", request_id="split", allow_cloud=True))
    assert run["summary"]["moved"] == 4 and len(requests) == 5, run
    assert {p.relative_to(folder).as_posix() for p in folder.rglob("*.md")} == {
        "机器学习/0.md", "机器学习/1.md", "计算机视觉/2.md", "计算机视觉/3.md"}


def test_bad_file_does_not_block_neighbours_or_expand_on_resume(desk):
    client, service, root = desk
    project = create(client, "补齐")
    folder = root / project["prefix"]
    (folder / "ready.md").write_text("# 已知内容", encoding="utf8")
    (folder / "broken.md").write_bytes(b"\x00\xff")
    embeddings = []
    add_vectors(service, embeddings)
    first = submit(client, project, dict(action="prepare", request_id="mixed", organize=False, allow_cloud=True))
    assert first["state"] == "partial" and first["summary"]["ready"] == 1
    assert len(embeddings) == 1
    (folder / "broken.md").write_text("# 已修复", encoding="utf8")
    (folder / "new.md").write_text("# 未批准的新增文件", encoding="utf8")
    retry = submit(client, project, dict(action="resume", request_id="fixed", run_id=first["id"], allow_cloud=True))
    assert retry["state"] == "completed" and retry["summary"]["ready"] == 2, retry
    assert len(embeddings) == 2 and "已修复" in embeddings[-1]
    assert len(service.list_files()) == 2


def test_project_prepares_pdf_after_explicit_consent(database, roots, monkeypatch):
    parser = FakeParser()
    monkeypatch.setattr("noodlekb.api.MinerUParser", lambda *_: parser)
    settings = Settings(database.url.render_as_string(hide_password=False), *roots, KEY, mineru_api_token="test")
    with TestClient(create_app(settings)) as client:
        project = create(client, "PDF")
        path = roots[0] / project["prefix"] / "guide.pdf"
        path.write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        vectors = []
        add_vectors(client.app.state.service, vectors)
        local = submit(client, project, dict(action="prepare", request_id="pdf", organize=False))
        assert local["items"][0]["code"] == "PDF_CLOUD_NOT_ALLOWED"
        assert not parser.calls and not vectors
        resumed = submit(client, project, dict(action="resume", request_id="continue", run_id=local["id"],
                                                allow_cloud=True))
        assert resumed["summary"]["ready"] == 1 and resumed["state"] == "completed", resumed
        assert parser.calls.count("upload") == 1 and vectors
        assert resumed["items"][0]["parse_job_id"] == local["items"][0]["parse_job_id"]


def test_single_upload_does_not_discover_or_prepare_other_documents(desk):
    from noodlekb.projects import start_run

    client, service, root = desk
    a, b = create(client, "A"), create(client, "B")
    for proj in (a, b):
        (root / proj["prefix"] / "other.md").write_text("# Other document", encoding="utf8")
    (root / a["prefix"] / "only.md").write_text("# Chosen", encoding="utf8")
    ref = service.sync_markdown(a["prefix"] + "/only.md")
    with pytest.raises(KnowledgeError, match="项目外"):
        start_run(client.app, b["id"], request_id="forbidden", only_file_id=ref["file_id"])
    calls = []
    add_vectors(service, calls)
    run = start_run(client.app, a["id"], request_id="one", only_file_id=ref["file_id"])
    end = monotonic() + 10
    while run["state"] == "running":
        assert monotonic() < end
        sleep(.05)
        run = client.get(URL + "/" + a["id"] + "/runs/" + run["id"], headers=AUTH).json()
    completed = submit(client, a, dict(action="resume", request_id="retry", allow_cloud=True, run_id=run["id"]))
    assert completed["state"] == "completed"
    assert [x["file_id"] for x in service.list_files()] == [ref["file_id"]]
    assert len(calls) == 1 and "Chosen" in calls[0]


def test_project_recovers_interrupted_move_without_reclassification(database, roots, monkeypatch):
    from noodlekb import project_preparation

    settings = Settings(database.url.render_as_string(hide_password=False), *roots, KEY,
                        answer_allow_generation_cloud=True, answer_api_key="local",
                        answer_base_url="https://fake.invalid/v1", answer_model="test")
    decisions = []
    original = project_preparation._execute

    def classify(self, task, data, *, guard):
        guard()
        decisions.append(data)
        return dict(action="place", folder_id=0, new_folder="植物", signal="红杉"), {}

    def lose_response(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated lost receipt")

    with TestClient(create_app(settings)) as client:
        project = create(client, "恢复")
        path = roots[0] / project["prefix"] / "tree.md"
        path.write_text("# 红杉", encoding="utf8")
        monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
        monkeypatch.setattr(project_preparation, "_execute", lose_response)
        url = URL + "/" + project["id"] + "/runs"
        run = client.post(url, headers=AUTH, json=dict(action="prepare", request_id="lost", allow_cloud=True)).json()
        end = monotonic() + 10
        while run["state"] == "running":
            assert monotonic() < end
            sleep(.05)
            run = client.get(url + "/" + run["id"], headers=AUTH).json()
        assert run["state"] == "interrupted" and not path.exists()
    monkeypatch.setattr(project_preparation, "_execute", original)
    with TestClient(create_app(settings)) as client:
        add_vectors(client.app.state.service, [])
        resumed = submit(client, project, dict(action="resume", request_id="recover", run_id=run["id"], allow_cloud=True))
        assert resumed["summary"]["moved"] == resumed["summary"]["ready"] == 1
        assert len(decisions) == 1 and (path.parent / "植物/tree.md").is_file()
