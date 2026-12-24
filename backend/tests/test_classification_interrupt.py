"""Classification resolves an ambiguous destination. Moving the source needs a separate decision."""
from uuid import uuid4

import pytest

from noodlekb import workbench_chat_api
from noodlekb.workbench_agent_execution import task_graph
from test_autonomous_organization import planner
from test_model_loop_pg import DecisionModel
from test_organization_graph import suggest
from test_workbench_agent import organization
from test_workbench_chat import body, public
from test_workbench_chat_generation import ask
from test_workbench_organization import PLANS, library, windows
from test_workbench_session import SAME


@windows
@pytest.mark.parametrize("decision", ["assigned", "rejected"])
def test_only_last_destination_or_rejection_resumes_classification(planner, monkeypatch, decision):
    client, root, put, classifier = planner
    model = DecisionModel(lambda _: {"action": "plan_organization"})
    monkeypatch.setattr(workbench_chat_api, "AnswerClientModel", lambda _: model)
    docs = [put("1.md", "# 天文学课程"), put("2.md", "# 内容待确认")]
    classifier.answers = iter([suggest(1, "天文学"), {"action": "clarify"}])
    request = body("sort", question="按主题整理收件箱") | {"allow_generation_cloud": True}
    turn = ask(client, request, SAME)
    plan = organization(turn)["plan"]
    assert [row["status"] for row in plan["items"]] == ["suggested", "clarify"]
    assert not any(row.get("operation") for row in plan["items"])
    plan_id = plan["plan_id"]
    path = PLANS + plan_id

    def snapshot():
        with task_graph(client.app.state.service.engine, turn["turn_id"]) as (graph, config):
            return graph.get_state(config)

    def post_twice(url, payload=None):
        first = client.post(url, headers=SAME, json=payload)
        assert first.status_code == 200, first.text
        saved = snapshot().config
        assert client.post(url, headers=SAME, json=payload).json() == first.json()
        assert snapshot().config == saved
        return first.json()

    def assign(doc):
        return post_twice(path + "/assign", dict(request_id=str(uuid4()), file_id=doc["file_id"],
                                                  destination="sources/courses"))

    pending = snapshot()
    assert [i.value for i in pending.interrupts] == [dict(kind="classification", ref=plan_id)]
    child = assign(docs[0])
    assert child["parent_plan_id"] == plan_id and not child["items"][0].get("operation")
    assert snapshot().config == pending.config
    if decision == "assigned":
        assign(docs[1])
    else:
        assert post_twice(path + "/reject")["rejected"]
    finished = snapshot()
    assert not finished.next and not finished.interrupts
    assert finished.values["outcome"] == dict(kind="classification", ref=plan_id, status=decision)
    assert organization(public(client, turn, SAME))["plan"]["rejected"] == (decision == "rejected")
    assert all((root / f"00_inbox/{i}.md").is_file() for i in (1, 2))
    assert len(model.steps) == 1 and len(classifier.calls) == 2
    if decision == "assigned":
        moved = post_twice(PLANS + child["plan_id"] + "/execute", {"file_ids": [docs[0]["file_id"]]})
        assert moved["items"][0]["operation"]["state"] == "COMPLETED"
        assert (root / "sources/courses/1.md").is_file() and (root / "00_inbox/2.md").is_file()
