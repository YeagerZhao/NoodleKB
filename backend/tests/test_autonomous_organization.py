"""Autonomous content decisions use the same owner locks and receipts as explicit moves."""
from uuid import uuid4

import pytest

from noodlekb import organization_graph
from noodlekb.access import OWNER, Actor
from noodlekb.answers import AnswerError
from noodlekb.errors import KnowledgeError
from noodlekb.workbench_organization import Command, get_plan, run_command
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


def test_chat_tool_pins_versions_before_classification_and_shares_http_receipts(planner):
    client, root, put, model = planner
    service = client.app.state.service
    doc = put("1.md", "# 天文学课程")
    put("2.md", "# 未选择")
    selected = ((doc["file_id"], doc["revision_id"], doc["view_id"]),)
    model.answers = iter([place(1, "天文学")])

    def preview(refs, *, cloud=True, actor=OWNER, request_id=None):
        return run_command(service, actor, Command(request_id=request_id or uuid4(), prefix="00_inbox",
                           text="把收件箱里的文件按课程归类"), allow_cloud=cloud, guard=lambda: None,
                           model=model, selected=refs)

    with pytest.raises(KnowledgeError) as denied:
        preview(selected, actor=Actor(client_id="reader"))
    assert denied.value.status == 403
    for invalid in [(), ((doc["file_id"], doc["revision_id"], str(uuid4())),)]:
        with pytest.raises(KnowledgeError):
            preview(invalid)
    assert not model.calls
    local = preview(selected, cloud=False)
    assert local["action"] == "preview" and not model.calls
    plan = preview(selected)["plan"]
    assert len(plan["items"]) == len(model.calls) == 1
    assert plan["items"][0]["file_id"] == doc["file_id"]
    assert client.get(PLANS + plan["plan_id"], headers=SAME).json() == plan
    with pytest.raises(KnowledgeError):
        get_plan(service, Actor(client_id="reader"), plan["plan_id"])
    assert (root / "00_inbox/1.md").exists()
    put("1.md", "# 已改变")
    with pytest.raises(KnowledgeError) as changed:
        preview(selected)
    assert changed.value.code == "ORGANIZATION_SOURCE_CHANGED"
    assert len(model.calls) == 1


@windows
def test_chat_tool_selects_original_ordinals_without_broadening_or_duplicate_moves(planner):
    client, root, put, model = planner
    service = client.app.state.service
    for name in ("1.md", "课程-2.md", "课程-3.md"):
        put(name, "# 测试")
    plan = invoke(client, "按规则预览整理收件箱")["plan"]
    assert [i["status"] for i in plan["items"]] == ["clarify", "ready", "ready"]
    command = Command(request_id=uuid4(), text="执行刚才的计划", plan_id=plan["plan_id"])

    def execute(positions):
        return run_command(service, OWNER, command, allow_cloud=False, guard=lambda: None, positions=positions)

    for positions in ([], [0], [4], [2, 1], [2, 2], [True]):
        with pytest.raises(KnowledgeError):
            execute(positions)
    assert len(list((root / "00_inbox").iterdir())) == 3
    result = execute([2])
    assert execute([2]) == result
    assert result["plan"] == get_plan(service, OWNER, plan["plan_id"])
    assert result["plan"]["items"][1]["operation"]["state"] == "COMPLETED"
    assert (root / "00_inbox/课程-3.md").exists() and not model.calls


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


@windows
@pytest.mark.parametrize("failure", ["classify", "review"])
def test_interrupted_batch_never_auto_moves_unreviewed_candidates(planner, monkeypatch, failure):
    client, root, put, model = planner
    for name in ("1.md", "2.md", "3.md"):
        put(name, "# 地理学课程")
    model.answers = iter([place(1, "地理学", "地理学")] * 3)
    original = model.invoke

    def interrupted(task, data, *, guard):
        if task == failure and len(model.calls) >= 2:
            raise AnswerError("UNAVAILABLE")
        return original(task, data, guard=guard)

    monkeypatch.setattr(model, "invoke", interrupted)
    request = str(uuid4())
    result = invoke(client, "按主题整理收件箱", request_id=request)
    plan = result["plan"]
    assert plan["trace"]["stop"] and result["action"] == "preview"
    assert plan["items"][0]["code"] == "review_pending"
    assert all(i["status"] != "ready" and "operation" not in i for i in plan["items"])
    assert not (root / "sources/courses/地理学").exists()
    assert len(list((root / "00_inbox").iterdir())) == 3
    assert invoke(client, "按主题整理收件箱", request_id=request) == result
    url = PLANS + plan["plan_id"]
    forced = client.post(url + "/execute", headers=SAME, json={"file_ids": [plan["items"][0]["file_id"]]})
    assert forced.status_code == 409


def test_classification_diagnostics_and_empty_optional_directory(planner):
    client, root, put, model = planner
    for number in range(8):
        put(f"{number}.md", "# 科学课程")
    model.answers = iter([
        place(1, "科学课程", ""), place(0, "科学课程", ""), place(1, "科学课程", " "),
        place(111, "科学课程"), place(1, "没有出现的原文"), place(1, "引" * 97),
        {"action": "place", "folder_id": 1}, {"action": "overwrite", "file": "private"},
    ])
    plan = invoke(client, "智能分类收件箱")["plan"]
    first, *rest = plan["items"]
    assert first["status"] == "ready" and first["to_path"] == "sources/courses/0.md"
    assert not first["create_folder"] and not list((root / "sources/courses").iterdir())
    assert [i["code"] for i in rest] == [
        "invalid_target", "invalid_target", "invalid_target", "unverified_evidence",
        "invalid_evidence_length", "missing_evidence", "invalid_response",
    ]
    assert all(i["status"] == "clarify" for i in rest)
    assert "没有出现的原文" not in str(plan) and "private" not in str(plan)


@windows
def test_large_batch_reviewed_once_then_explicit_scoped_preview(planner):
    client, root, put, model = planner
    for n in range(25):
        put(f"{n:02}.md", "# 大气科学讲义")
    model.answers = iter([place(1, "大气科学")] * 25)
    first = invoke(client, "按主题整理收件箱")["plan"]
    assert first["remaining_count"] == 2
    assert first["trace"]["model_calls"] == 24 and len(model.reviewed) == 23
    assert sum(i.get("operation", {}).get("state") == "COMPLETED" for i in first["items"]) == 23
    url = PLANS + first["plan_id"]
    assert client.get(url, headers=SAME).json() == first and len(model.calls) == 23
    put("新收件.md", "# 不属于上一批")
    request = dict(plan_id=first["plan_id"], request_id=str(uuid4()))
    other = dict(request, prefix="sources", text="继续整理剩余资料")
    assert client.post(AGENT, headers=SAME, json=other).status_code == 409
    reply = invoke(client, "继续整理剩余资料", **request)
    second = reply["plan"]
    assert reply["action"] == "preview" and second["previous_plan_id"] == first["plan_id"]
    assert second["remaining_count"] == 0 and len(model.reviewed) == 2
    assert [c["filename"] for c in model.calls] == [f"{n:02}.md" for n in range(25)]
    assert len(list((root / "00_inbox").iterdir())) == 3
    assert invoke(client, "继续整理剩余资料", **request) == reply
    original = client.get(url, headers=SAME).json()
    assert original["next_plan_id"] == second["plan_id"] and original["remaining_count"] == 0
    again = dict(request, text="继续整理", request_id=str(uuid4()))
    assert client.post(AGENT, headers=SAME, json=again).status_code == 409
    assert len(model.calls) == 25
    invoke(client, "执行刚才可直接归位的", plan_id=second["plan_id"])
    assert [p.name for p in (root / "00_inbox").iterdir()] == ["新收件.md"]


def test_interrupted_remainder_rejects_changed_version_and_cancelled_plan(planner, monkeypatch):
    client, root, put, model = planner
    put("1.md", "# 课程一")
    put("2.md", "# 课程二")
    model.answers = iter([place(1, "课程一")])
    original = model.invoke

    def interrupted(task, data, *, guard):
        if model.calls:
            raise AnswerError("UNAVAILABLE")
        return original(task, data, guard=guard)

    monkeypatch.setattr(model, "invoke", interrupted)
    plan = invoke(client, "按主题整理收件箱")["plan"]
    assert plan["remaining_count"] == 1
    put("2.md", "# 后续替换的资料")
    retry = dict(text="继续整理", plan_id=plan["plan_id"], request_id=str(uuid4()))
    res = client.post(AGENT, headers=SAME, json=retry)
    assert res.status_code == 409 and res.json()["code"] == "ORGANIZATION_SOURCE_CHANGED"
    invoke(client, "取消整理", plan_id=plan["plan_id"])
    retry["request_id"] = str(uuid4())
    assert client.post(AGENT, headers=SAME, json=retry).status_code == 409
    assert len(model.calls) == 1 and not list((root / "sources/courses").iterdir())


def test_followup_uses_last_call_and_does_not_skip_review(planner, monkeypatch):
    client, root, put, model = planner
    put("1.md", "# 水文课程")
    put("2.md", "# 水文课程")
    put("3.md", "# 第三讲\n" + "甲" * 950 + "水文课程")
    model.answers = iter([place(1, "水文"), place(1, "水文"), {"action": "read_more"}, place(1, "水文")])
    enrich = organization_graph.enrich_plan

    def small_budget(*args, **kwargs):
        return enrich(*args, **{**kwargs, "max_calls": 4})

    monkeypatch.setattr(organization_graph, "enrich_plan", small_budget)
    result = invoke(client, "按主题整理收件箱")
    batch = result["plan"]
    assert batch["trace"]["model_calls"] == 4 and batch["trace"]["stop"]
    assert result["action"] == "preview" and all(i["code"] == "review_pending" for i in batch["items"])
    assert len(list((root / "00_inbox").iterdir())) == 3


def test_stored_interrupted_ready_item_cannot_be_executed(planner, monkeypatch):
    client, root, put, model = planner
    put("1.md", "# 水文课程")
    model.answers = iter([place(1, "水文")])
    enrich = organization_graph.enrich_plan

    def old_snapshot(*args, **kwargs):
        data = enrich(*args, **kwargs)
        data["trace"]["stop"] = "模型未完成分类"
        return data

    monkeypatch.setattr(organization_graph, "enrich_plan", old_snapshot)
    plan = invoke(client, "智能分类收件箱")["plan"]
    assert plan["items"][0]["status"] == "suggested"
    assert invoke(client, "确认执行", plan_id=plan["plan_id"])["action"] == "preview"
    res = client.post(PLANS + plan["plan_id"] + "/execute", headers=SAME,
                      json={"file_ids": [plan["items"][0]["file_id"]]})
    assert res.status_code == 409 and (root / "00_inbox/1.md").exists()
