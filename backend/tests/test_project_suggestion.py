"""A project suggestion has to survive a new turn and a real approval."""
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
from sqlalchemy import select, update

from noodlekb.models import OrganizationOperation
from noodlekb.organization_store import plans
from noodlekb.projects import get_run
from noodlekb.workbench_chat_store import turns
from test_model_loop_pg import DecisionModel
from test_pdf_ingest import FIXTURES
from test_project_preparation import URL, add_vectors
from test_workbench_chat import BASE, body, client_for
from test_workbench_chat_generation import ask
from test_workbench_session import SAME, login_with_models


@pytest.fixture
def course(database, roots, monkeypatch):
    decisions = []

    def classify(self, task, data, *, guard):
        guard()
        if task == "review":
            return {"changes": []}, {}
        decisions.append(data["filename"])
        if data["filename"] == "draft.md":
            return {"action": "clarify"}, {}
        topic = "光谱" if decisions.count(data["filename"]) == 1 else "改选"
        return dict(action="place", folder_id=0, new_folder=topic, signal="星云"), {}

    monkeypatch.setattr("noodlekb.organization_graph.OrganizationModel.invoke", classify)
    model = DecisionModel(lambda _: dict(action="prepare_project", mode="suggest"))
    with client_for(database, roots, model) as client:
        login_with_models(client)
        project = client.post(URL, headers=SAME, json={"workspace": "课程", "name": "天文"}).json()
        service = client.app.state.service
        service.allow_generation_cloud = True
        service.answer_client = Mock()
        add_vectors(service, [])
        folder = roots[0] / project["prefix"]
        for name in ["lesson.md", "draft.md"]:
            (folder / name).write_text("# 星云" + name, encoding="utf8")
            service.sync_markdown(project["prefix"] + "/" + name)
        service.index_documents()
        args = dict(project_id=project["id"], allow_generation_cloud=True)
        preview = ask(client, body("suggest", question="按主题看看怎么分，先不要动。") | args, SAME)
        assert "lesson.md → 光谱" in preview["result"]["project_message"], preview
        assert "project_suggestion" not in preview["result"]
        assert (folder / "lesson.md").exists() and not (folder / "光谱").exists()
        with database.connect() as db:
            assert db.scalar(select(plans.c.plan_id)) is None
        model.choose = lambda _: dict(action="prepare_project", mode="organize")

        def adopt(key="adopt", question="按刚才的建议整理并建索引"):
            return ask(client, body(key, [], question, preview["thread_id"]) | args, SAME)

        yield client, project, folder, preview, adopt, decisions


def wait_for_run(client, project, run_id):
    end = monotonic() + 20
    while (run := get_run(client.app.state.service, project["id"], run_id))["state"] == "running":
        assert monotonic() < end, run
        sleep(.05)
    return run


def test_confirmation_never_replans_or_enrolls_later_files(course, database):
    client, project, folder, _, adopt, decisions = course
    proposal = adopt()
    assert proposal["result"]["project_proposal"]["organize"], proposal
    assert "lesson.md → 光谱/lesson.md" in proposal["result"]["project_message"]
    plan_id = proposal["result"]["project_proposal"]["plan_id"]
    assert (folder / "lesson.md").is_file()
    (folder / "late.md").write_text("# 星云", encoding="utf8")
    url = f"{BASE}/turns/{proposal['turn_id']}/confirm-project"
    response = client.post(url, headers=SAME)
    assert response.status_code == 200, response.text
    run_id = response.json()["result"]["project_run"]["id"]
    run = wait_for_run(client, project, run_id)
    assert sorted(decisions) == ["draft.md", "lesson.md"], run
    assert run["summary"]["moved"] == 1 and run["summary"]["ready"] == 2
    assert {item["plan_id"] for item in run["items"]} == {plan_id}
    assert (folder / "光谱/lesson.md").is_file()
    assert (folder / "draft.md").is_file() and (folder / "late.md").is_file()
    assert client.post(url, headers=SAME).json()["result"]["project_run"]["id"] == run_id
    resume = client.post(f"{URL}/{project['id']}/runs", headers=SAME, json={
        "request_id": "retry", "action": "resume", "run_id": run_id, "allow_cloud": True})
    assert resume.status_code == 202, resume.text
    retried = wait_for_run(client, project, run_id)
    assert retried["state"] == "partial" and retried["summary"]["pending"] == 1
    assert sorted(decisions) == ["draft.md", "lesson.md"]
    with database.connect() as db:
        assert len(db.scalars(select(OrganizationOperation)).all()) == 1
    new = adopt("new", "请重新整理整个项目，包括新增的资料。")["result"]
    assert new["project_proposal"]["plan_id"] is None
    assert "包含新增资料" in new["project_message"] and "上次建议已提交" in new["project_message"]
    assert len(decisions) == 2 and (folder / "late.md").is_file()
    assert client.post(url, headers=SAME).json()["result"]["project_run"]["id"] == run_id


def test_first_suggestion_explains_unprepared_pdf_without_enrolling_it(database, roots):
    model = DecisionModel(lambda _: dict(action="prepare_project", mode="suggest"))
    with client_for(database, roots, model) as client:
        login_with_models(client)
        project = client.post(URL, headers=SAME, json={"workspace": "课程", "name": "物理"}).json()
        path = roots[0] / project["prefix"] / "lecture.pdf"
        path.write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        args = dict(project_id=project["id"], allow_generation_cloud=True)
        preview = ask(client, body("suggest", question="这些文件按内容怎么分？") | args, SAME)
        text = preview["result"]["project_message"]
        assert "1 份未纳入正文分类" in text and "完成解析和索引" in text
        model.choose = lambda _: dict(action="prepare_project", mode="organize")
        adopted = ask(client, body("adopt", [], "就这么整理", preview["thread_id"]) | args, SAME)
        assert "project_proposal" not in adopted["result"] and path.exists()
        assert not client.app.state.service.list_files(prefix=project["prefix"])


def test_conflict_is_shown_before_approval_and_does_not_trigger_new_destination(course):
    client, project, folder, _, adopt, decisions = course
    (folder / "光谱").mkdir()
    target = folder / "光谱/lesson.md"
    target.write_text("原有稿", encoding="utf8")
    proposal = adopt()
    assert "lesson.md → 保留原位。目标已占用" in proposal["result"]["project_message"], proposal
    response = client.post(f"{BASE}/turns/{proposal['turn_id']}/confirm-project", headers=SAME)
    assert response.status_code == 200, response.text
    run = wait_for_run(client, project, response.json()["result"]["project_run"]["id"])
    assert run["summary"]["moved"] == 0 and len(decisions) == 2
    assert target.read_text(encoding="utf8") == "原有稿" and (folder / "lesson.md").exists()


@pytest.mark.parametrize("change", ["disabled", "revised", "occupied"])
def test_frozen_plan_cannot_bypass_owner_confirmation_or_late_conflicts(course, change):
    client, project, folder, _, adopt, decisions = course
    proposal = adopt()
    plan_id = proposal["result"]["project_proposal"]["plan_id"]
    url = f"/v1/workbench/organization/plans/{plan_id}"
    plan = client.get(url, headers=SAME).json()
    ready = next(item for item in plan["items"] if item["status"] == "ready")
    assert client.post(url + "/execute", headers=SAME, json={"file_ids": [ready["file_id"]]}).status_code == 409
    path = folder / "lesson.md"
    if change == "disabled":
        client.put(f"{URL}/{project['id']}/permissions", headers=SAME, json={"allow_moves": False}).raise_for_status()
    elif change == "revised":
        path.write_text("新版", encoding="utf8")
        client.app.state.service.sync_markdown(ready["from_path"])
    else:
        (folder / "光谱").mkdir()
        (folder / "光谱/lesson.md").write_text("已占用", encoding="utf8")
    response = client.post(f"{BASE}/turns/{proposal['turn_id']}/confirm-project", headers=SAME)
    if change == "disabled":
        assert response.status_code == 403
    else:
        assert response.status_code == 200, response.text
        run = wait_for_run(client, project, response.json()["result"]["project_run"]["id"])
        assert run["state"] == "partial" and run["summary"]["moved"] == 0
        row = next(i for i in run["items"] if i["file_id"] == ready["file_id"])
        assert row["organization"] == "unresolved"
        if change == "occupied":
            assert row["decision"] == "ORGANIZATION_TARGET_EXISTS"
            assert (folder / "光谱/lesson.md").read_text(encoding="utf8") == "已占用"
        else:
            assert row["code"] == "PROJECT_SOURCE_CHANGED"
    assert path.exists() and len(decisions) == 2


def test_legacy_suggestion_never_falls_back_to_autonomous_planning(course, database):
    _, _, folder, preview, adopt, decisions = course
    with database.begin() as db:
        # The public projection contains the historic text and trace but no private snapshot.
        db.execute(update(turns).where(turns.c.turn_id == preview["turn_id"]).values(result=preview["result"]))
    result = adopt()["result"]
    assert "project_proposal" not in result and "重新查看分类建议" in result["project_message"]
    assert (folder / "lesson.md").exists() and len(decisions) == 2
