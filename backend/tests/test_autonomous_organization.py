"""Autonomous content decisions use the same owner locks and receipts as explicit moves."""
from uuid import uuid4

import pytest

from noodlekb import organization_graph
from test_organization_graph import Classifier
from test_workbench_organization import AGENT, PLANS, library, windows
from test_workbench_session import SAME, login_with_models


def place(folder, signal, name=None):
    return dict(action="place", folder_id=folder, signal=signal, new_folder=name)


def invoke(client, text, **kwargs):
    body = {"text": text, "request_id": str(uuid4()), **kwargs}
    response = client.post(AGENT, headers=SAME, json=body)
    assert response.status_code == 200, response.text
    return response.json()


class BatchClassifier(Classifier):
    topics = None

    def invoke(self, task, data, *, guard):
        if task == "review":
            guard()
            self.reviewed = data["documents"]
            return {"changes": self.topics or []}, {"total_tokens": 25}
        return super().invoke(task, data, guard=guard)


@pytest.fixture
def planner(library, monkeypatch):
    client, root, _ = library
    login_with_models(client)
    service = client.app.state.service
    service.allow_generation_cloud = True
    model = BatchClassifier()
    monkeypatch.setattr(service, "answer_client", model)
    monkeypatch.setattr(organization_graph, "OrganizationModel", lambda _: model)

    def put(name, contents):
        path = "00_inbox/" + name
        (root / path).write_text(contents, encoding="utf8")
        return service.sync_markdown(path)

    return client, root, put, model


@windows
def test_autonomous_override_prefix_create_reuse_and_replay(planner):
    client, root, put, model = planner
    put("项目-1.md", "# 单元一\n\n天文学课程：星轨")
    put("项目-2.md", "# 单元二\n\n天文学课程：行星")
    put("项目-3.md", "# 第三周")
    (root / "sources/.secret").mkdir()
    decisions = [place(1, "天文学课程", "天文学"), place(5, "天文学课程"), {"action": "clarify"}]
    model.answers = iter(decisions)
    req = str(uuid4())
    result = invoke(client, "整理收件箱", request_id=req)
    items = result["plan"]["items"]
    assert result["action"] == "execute" and result["plan"]["autonomous"]
    assert "sources/.secret" not in model.calls[0]["folders"].values()
    assert model.calls[1]["folders"][5] == "sources/courses/天文学"
    assert [i["operation"]["state"] for i in items[:2]] == ["COMPLETED", "COMPLETED"]
    assert all("target_identity" not in i for i in items)
    assert (root / "sources/courses/天文学/项目-1.md").exists()
    assert (root / "sources/courses/天文学/项目-2.md").exists()
    assert items[2]["status"] == "clarify" and (root / "00_inbox/项目-3.md").exists()
    assert invoke(client, "整理收件箱", request_id=req) == result
    assert len(model.calls) == 3


@windows
def test_preview_and_manual_override_preserve_other_decisions(planner):
    client, root, put, model = planner
    doc = put("1.md", "# 数据库课程")
    put("2.md", "# 数据库课程")
    (root / "sources/技术参考").mkdir()
    model.answers = iter([place(1, "数据库", "数据技术"), place(1, "数据库", "数据技术")])
    plan = invoke(client, "先看看收件箱里哪些资料能整理")["plan"]
    assert all(i["status"] == "ready" for i in plan["items"])
    assert not (root / "sources/courses/数据技术").exists()
    url = PLANS + plan["plan_id"]
    request = {"file_id": doc["file_id"], "destination": "sources/未经规划", "request_id": str(uuid4())}
    assert client.post(url + "/assign", json=request, headers=SAME).status_code == 409
    request.update(destination="sources/技术参考", request_id=str(uuid4()))
    manual = client.post(url + "/assign", json=request, headers=SAME).json()
    assert manual["parent_plan_id"] == plan["plan_id"]
    assert client.get(url, headers=SAME).json()["items"][0]["child_plan_id"] == manual["plan_id"]
    batch = invoke(client, "执行刚才可直接归位的", plan_id=plan["plan_id"])
    assert batch["plan"]["items"][1]["operation"]["state"] == "COMPLETED"
    assert (root / "00_inbox/1.md").exists()
    invoke(client, "确认执行", plan_id=manual["plan_id"])
    assert (root / "sources/技术参考/1.md").exists()
    assert (root / "sources/courses/数据技术/2.md").exists()
    assert client.get(url, headers=SAME).json()["items"][0]["operation"]["state"] == "COMPLETED"


def test_untrusted_targets_never_become_executable(planner):
    client, root, put, model = planner
    for n in range(5):
        put(f"{n}.md", "# 学习资料\n\n课程介绍")
    model.answers = iter([place(1, "课程介绍", "../notes"), place(0, "课程介绍", "notes"),
                          place(1, "编造内容"), place(666, "课程介绍"),
                          {"action": "suggest", "folder_id": 1, "signal": "课程介绍"}])
    result = invoke(client, "自主整理收件箱")
    assert result["action"] == "preview"
    assert all(i["status"] != "ready" for i in result["plan"]["items"])
    assert result["plan"]["items"][-1]["status"] == "suggested"
    assert len(list((root / "00_inbox").iterdir())) == 5
    assert not list((root / "sources/courses").iterdir())


def test_no_implicit_cloud_for_negative_and_local_commands(planner):
    client, root, put, model = planner
    put("1.md", "# 保持本地")
    for text in ["不要自动整理收件箱", "仅本地预览收件箱的文件分类", "按规则整理收件箱"]:
        assert invoke(client, text)["action"] == "preview"
    assert (root / "00_inbox/1.md").exists() and not model.calls


def test_fixed_followup_evidence_and_existing_directory(planner):
    client, root, put, model = planner
    (root / "sources/专题").mkdir()
    put("1.md", "# 第一章\n" + "甲" * 980 + "植物学实验")
    model.answers = iter([{"action": "read_more"}, place(8, "植物学实验")])
    result = invoke(client, "智能分类收件箱")
    assert result["action"] == "preview"
    assert "植物学实验" not in model.calls[0]["excerpt"]
    assert not model.calls[1]["can_read_more"] and model.calls[1]["folders"][8] == "sources/专题"
    assert result["plan"]["items"][0]["to_path"] == "sources/专题/1.md"
    assert not list((root / "sources/专题").iterdir())

def test_review_splits_a_misleading_shared_subject_and_preserves_uncertainty(planner):
    client, root, put, model = planner
    put("1.md", "# 恒星物理课程")
    put("2.md", "# 双星物理课程")
    put("3.md", "# 物理实验课")
    put("4.md", "# 未知")
    model.answers = iter([place(1, "恒星物理", "实验"), place(5, "双星物理"),
                          place(5, "物理实验"), {"action": "clarify"}])
    model.topics = [{"ids": [1, 2], "topic": "天文学"}]
    plan = invoke(client, "智能分类收件箱")["plan"]
    assert len(model.reviewed) == 3 and plan["trace"]["model_calls"] == 5
    assert [i["to_path"] for i in plan["items"]] == [
        "sources/courses/天文学/1.md", "sources/courses/天文学/2.md", "sources/courses/实验/3.md", None]
    assert not list((root / "sources/courses").iterdir())


def test_title_only_pdf_cannot_be_moved_by_a_model(planner):
    from test_pdf_ingest import FIXTURES

    client, root, put, model = planner
    path = "00_inbox/Week 3.pdf"
    (root / path).write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    client.app.state.service.sync_pdf(path, allow_cloud=False)
    model.answers = iter([place(1, "Week 3")])
    data = invoke(client, "自主整理收件箱")
    assert data["action"] == "preview" and data["plan"]["items"][0]["status"] != "ready"
    assert (root / path).exists() and model.calls[0]["filename_only"]


def test_local_directive_or_typed_subpath_never_expands_into_cloud_request(planner):
    client, root, put, model = planner
    put("a.md", "# 本地资料")
    for text in ("只在本机整理收件箱", "只用本地规则预览整理收件箱", "智能分类 sources/courses",
                 "先看看收件箱/课程的资料", "整理收件箱，不要上传", "智能分类收件箱和 sources"):
        response = invoke(client, text)
        assert response["action"] in ("preview", "clarify")
        if "/" in text:
            assert not response.get("plan")
    assert not model.calls
