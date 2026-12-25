"""Exercise the unified chat endpoint against isolated PostgreSQL and real local files."""
import pytest
from sqlalchemy import func, select, update

from noodlekb.access import OWNER as OWNER_ACTOR
from noodlekb.models import OrganizationOperation
from noodlekb.workbench_chat_store import ChatStore, turns
from test_autonomous_organization import place, planner
from test_read_access import OWNER, create_client, grant
from test_workbench_chat import BASE, ScriptedAgent, authorized_turn as body
from test_workbench_chat_generation import ask
from test_workbench_organization import PLANS, library, windows
from test_workbench_session import SAME, login_with_models


@pytest.fixture
def move_library(library, monkeypatch):
    from unittest.mock import Mock
    from noodlekb import workbench_chat_api
    client, _, _ = library
    service = client.app.state.service
    service.allow_generation_cloud = True
    model = ScriptedAgent("plan_organization")
    monkeypatch.setattr(service, "answer_client", Mock())
    monkeypatch.setattr(workbench_chat_api, "AnswerClientModel", lambda _: model)
    client.agent = model
    return library


def organization(turn):
    assert turn["status"] == "organization", turn
    receipt = turn["result"]["organization"]
    assert receipt["plan_id"] == receipt["plan"]["plan_id"]
    return receipt


@windows
def test_folder_command_without_selected_sources_recovers_a_lost_reply(move_library, database):
    client, root, write = move_library
    login_with_models(client)
    original = write("课程-1.md")
    payload = body("organize", question="按规则整理收件箱")
    assert client.post(BASE + "/turns", json=payload, headers=SAME).status_code == 202
    write("课程-2.md")
    recovered = client.get(BASE + "/receipts/organize", headers=SAME).json()
    retried = ask(client, payload, SAME)
    assert recovered["turn_id"] == retried["turn_id"]
    result = organization(retried)
    assert result["action"] == "execute"
    item, = result["plan"]["items"]
    assert item["file_id"] == original["file_id"] and item["operation"]["state"] == "COMPLETED"
    assert (root / "sources/courses/课程-1.md").exists() and (root / "00_inbox/课程-2.md").exists()
    with database.connect() as db:
        assert db.scalars(select(OrganizationOperation.operation_id)).all() == [item["operation"]["operation_id"]]
    changed = client.post(BASE + "/turns", headers=SAME, json=payload | {"text": "整理当前目录"})
    assert changed.status_code == 409


@windows
def test_ordinals_and_followup_use_the_original_plan_not_the_current_directory(move_library):
    client, root, write = move_library
    docs = [write(f"课程-{n}.md") for n in (1, 2, 3)]
    first = ask(client, body("preview", question="按规则预览整理收件箱"))
    preview = organization(first)
    assert preview["action"] == "preview"
    assert [i["file_id"] for i in preview["plan"]["items"]] == [d["file_id"] for d in docs]
    assert len(list((root / "00_inbox").iterdir())) == 3
    thread = first["thread_id"]
    client.agent.step = {"action": "get_task_status", "position": 3}
    before = ask(client, body("pending", question="第三份为什么没动？", thread=thread))
    pending = organization(before)
    assert pending["position"] == 3 and "尚未执行移动" in pending["message"]
    assert before["result"]["trace"]["model_sends"] == 0
    assert not (root / "sources/courses/课程-3.md").exists()
    # A newly discovered file would now sort first. It must not change ordinal bindings.
    write("课程-0.md")
    client.agent.step = {"action": "plan_organization"}
    execute = body("subset", question="只执行第 1、2 份符合条件的项目", thread=thread)
    moved = organization(ask(client, execute))
    assert moved["plan_id"] == preview["plan_id"] and moved["action"] == "execute"
    assert organization(ask(client, execute)) == moved
    assert sorted(p.name for p in (root / "sources/courses").iterdir()) == ["课程-1.md", "课程-2.md"]
    assert sorted(p.name for p in (root / "00_inbox").iterdir()) == ["课程-0.md", "课程-3.md"]
    client.agent.step = {"action": "get_task_status", "position": 3}
    why = organization(ask(client, body("why", question="第三项为什么没移动？", thread=thread)))
    assert why["plan_id"] == preview["plan_id"] and why["position"] == 3
    assert why["plan"] == client.get(PLANS + preview["plan_id"], headers=OWNER).json()
    assert "operation" not in why["plan"]["items"][2]
    history = client.get(f"{BASE}/threads/{thread}", headers=OWNER).json()["turns"]
    assert [organization(t)["plan_id"] for t in history] == [preview["plan_id"]] * 4
    assert (root / "00_inbox/课程-3.md").exists()


def test_no_implicit_plan_across_threads_or_reader_authority(move_library):
    client, root, write = move_library
    doc = write("课程-1.md")
    first = ask(client, body("preview", question="按规则预览整理收件箱"))
    plan_id = organization(first)["plan_id"]
    other = ask(client, body("missing", question="执行刚才的计划"))
    assert other["thread_id"] != first["thread_id"] and other["status"] == "needs_clarification"
    reader = create_client(client, "reader")
    grant(client, "reader", doc)
    denied = client.post(BASE + "/turns", json=body("reader", [doc], "按规则整理选中的资料"), headers=reader)
    assert denied.status_code == 403
    assert client.get(f"{BASE}/threads/{first['thread_id']}", headers=reader).status_code == 404
    assert client.get(PLANS + plan_id, headers=reader).status_code == 403
    assert (root / "00_inbox/课程-1.md").exists()


@windows
def test_selected_sources_never_expand_to_whole_inbox(move_library):
    client, root, write = move_library
    write("课程-1.md")
    selected = write("课程-2.md")
    request = "按规则整理选中的资料"
    empty = ask(client, body("empty", question=request))
    assert empty["status"] == "needs_clarification"
    assert len(list((root / "00_inbox").iterdir())) == 2
    turn = ask(client, body("chosen", [selected], request))
    item, = organization(turn)["plan"]["items"]
    assert item["file_id"] == selected["file_id"] and item["operation"]["state"] == "COMPLETED"
    assert (root / "sources/courses/课程-2.md").exists() and (root / "00_inbox/课程-1.md").exists()



@windows
def test_advice_and_mismatched_cardinality_never_move(move_library):
    client, root, write = move_library
    docs = [write(f"课程-{n}.md") for n in (1, 2, 3)]
    for k, text in enumerate(("按规则整理收件箱，给我看看会有哪些变化", "整理收件箱，给我建议就好",
                              "按规则整理收件箱，然后总结，但不要移动", "按规则整理选中的两份资料")):
        reply = ask(client, body(f"no-{k}", docs, text))
        assert reply["status"] == "needs_clarification"
        if k == 3:
            assert reply["result"]["reason"] == "CHAT_SELECTION_COUNT"
    assert len(list((root / "00_inbox").iterdir())) == 3


@windows
def test_stale_tab_cannot_execute_a_newer_plan(move_library):
    client, root, write = move_library
    write("课程-1.md")
    old = ask(client, body("tab1", question="按规则预览整理收件箱") | {"expected_plan_id": None})
    thread = old["thread_id"]
    old_id = organization(old)["plan_id"]
    write("课程-0.md")
    new = ask(client, body("tab2", [], "按规则预览整理收件箱", thread) | {"expected_plan_id": old_id})
    new_id = organization(new)["plan_id"]
    assert old_id != new_id
    payload = body("move", [], "执行第1项", thread)
    stale = ask(client, payload | {"expected_plan_id": old_id})
    assert stale["result"]["reason"] == "CHAT_PLAN_CHANGED"
    assert client.post(BASE + "/turns", headers=OWNER, json=payload | {"expected_plan_id": new_id}).status_code == 409
    invalid = ask(client, body("no-plan", [], "执行第1项", thread) | {"expected_plan_id": None})
    assert invalid["result"]["reason"] == "CHAT_PLAN_CHANGED"
    assert len(list((root / "00_inbox").iterdir())) == 2
    latest = ask(client, body("valid", [], "执行第1项", thread) | {"expected_plan_id": new_id})
    assert organization(latest)["plan"]["items"][0]["operation"]["state"] == "COMPLETED"
    assert (root / "00_inbox/课程-1.md").is_file()


@windows
def test_compound_turn_and_focused_readback_preserve_receipts(database, roots):
    from test_workbench_chat import FakeModel, client_for

    model = FakeModel()
    agent = ScriptedAgent("plan_organization", model)
    agent.follow = dict(action="read_content", mode="overview")
    root = roots[0]
    for folder in ("00_inbox", "sources/courses"):
        (root / folder).mkdir(parents=True)
    with client_for(database, roots, agent) as client:
        service = client.app.state.service
        docs = []
        for name, title in (("课程-01", "Orchid"), ("课程-02", "Juniper"), ("03", "Excluded")):
            path = "00_inbox/" + name + ".md"
            (root / path).write_text("# " + title + "\n\n" + title + " sample.", encoding="utf8")
            docs.append(service.sync_markdown(path))
        service.index_documents()
        first = body("compound", question="按规则整理收件箱，再分别总结刚才归位的资料")
        result = ask(client, first)
        thread = result["thread_id"]
        assert result["status"] == "partial", result
        saved = result["result"]
        assert {e["file_id"] for e in saved["evidence"]} == {docs[0]["file_id"], docs[1]["file_id"]}
        assert "Excluded" not in str(model.calls)
        assert saved["retrieval"]["mode"] == "overview"
        assert [x["action"] for x in saved["trace"]["decisions"]] == ["plan_organization", "read_content"]
        assert ask(client, first)["turn_id"] == result["turn_id"]
        assert len(model.calls) == 1
        plan_id = saved["organization"]["plan_id"]

        def follow(key, text, **extra):
            return ask(client, body(key, [], text, thread) | {"expected_plan_id": plan_id,
                       "allow_generation_cloud": True, **extra})

        agent.step = dict(action="get_task_status")
        empty = follow("empty", "分别总结刚才归档的资料", browse_scope={"kind": "folder", "folder": "missing"})
        assert empty["status"] == "needs_clarification"
        assert len(model.calls) == 1
        agent.follow = dict(action="find_items", mode="filter", keywords="Orchid")
        found = follow("find", "找出刚才归档的 Orchid 资料")
        assert organization(found)["selected"] and found["source_count"] == 1
        agent.follow = dict(action="read_content", mode="overview", then="finish")
        narrowed = follow("summary", "分别介绍它们的主要内容")
        assert narrowed["result"]["evidence"][0]["file_id"] == docs[0]["file_id"]
        assert "Juniper" not in str(model.calls[-1])
        broad = follow("route", "这批各自说了啥")
        assert broad["result"]["retrieval"]["mode"] == "overview"
        assert [x["action"] for x in broad["result"]["trace"]["decisions"]] == ["get_task_status", "read_content"]
        agent.follow = dict(action="execute")
        blocked = follow("bad", "这批各自说了啥")
        assert blocked["status"] == "needs_clarification"
        assert (root / "00_inbox/03.md").exists()


@windows
def test_downstream_failure_does_not_erase_completed_movement(move_library):
    client, root, write = move_library
    write("课程-1.md")
    from unittest.mock import Mock
    from noodlekb.answers import AnswerError
    client.agent.follow = dict(action="read_content", mode="overview")
    client.agent.delegate = Mock()
    client.agent.delegate.invoke.side_effect = AnswerError("answer_timeout")
    payload = body("fail-after-move", question="按规则整理收件箱，再总结已归位的资料")
    failed = ask(client, payload)
    assert failed["status"] == "failed"
    assert failed["result"]["reason"] == "CHAT_MODEL_TIMEOUT"
    item, = failed["result"]["organization"]["plan"]["items"]
    assert item["operation"]["state"] == "COMPLETED"
    assert (root / item["to_path"]).exists()
    assert ask(client, payload)["turn_id"] == failed["turn_id"]
    client.agent.follow = {"action": "finish"}
    client.agent.step = {"action": "get_task_status"}
    status = ask(client, body("check", [], "查询整理结果", failed["thread_id"]))
    assert organization(status)["plan"]["items"][0]["operation"] == item["operation"]


@windows
def test_failed_continuation_keeps_the_completed_plan_across_refresh(planner):
    import json
    from types import SimpleNamespace

    client, root, put, model = planner
    # The main loop and the classifier use the same provider, with separate contracts.
    def decide(messages, *, before_send):
        before_send()
        data = json.loads(messages[-1]["content"])
        action = "finish" if data["observations"] else decision
        return SimpleNamespace(payload={"action": action}, usage={"total_tokens": 12})

    decision = "plan_organization"
    model.config = SimpleNamespace(input_token_limit=16000)
    model.generate = decide
    put("1.md", "# 天文学课程")
    model.answers = iter([place(1, "天文学")])
    moved = ask(client, body("move", question="按主题整理收件箱") | {"allow_generation_cloud": True}, SAME)
    thread = moved["thread_id"]
    receipt = organization(moved)
    item, = receipt["plan"]["items"]
    assert item["operation"]["state"] == "COMPLETED"

    payload = body("empty", [], "继续整理剩余资料", thread) | {
        "allow_generation_cloud": True, "expected_plan_id": receipt["plan_id"]}
    failed = ask(client, payload, SAME)
    assert failed["result"]["reason"] == "ORGANIZATION_BATCH_CHANGED"
    assert "organization" not in failed["result"]
    assert ask(client, payload, SAME) == failed
    history = client.get(f"{BASE}/threads/{thread}", headers=SAME).json()["turns"]
    assert [row["turn_id"] for row in history] == [moved["turn_id"], failed["turn_id"]]
    assert "organization" not in history[-1]["result"]
    stale = ask(client, body("stale", [], "执行第1项", thread) | {"expected_plan_id": failed["turn_id"]}, SAME)
    assert stale["result"]["reason"] == "CHAT_PLAN_CHANGED"
    decision = "get_task_status"
    status = ask(client, body("check", [], "查看整理结果", thread) | {"expected_plan_id": receipt["plan_id"]}, SAME)
    assert organization(status)["plan"]["items"][0]["operation"] == item["operation"]
    assert len(model.calls) == 1 and (root / item["to_path"]).is_file()


def test_interrupted_reservation_does_not_revive_a_plan_before_cancellation(move_library, database):
    client, _, write = move_library
    write("课程-1.md")
    first = ask(client, body("first", question="按规则预览整理收件箱"))
    thread = first["thread_id"]
    latest = ask(client, body("latest", [], "按规则预览整理收件箱", thread))
    cancelled = organization(ask(client, body("cancel", [], "取消整理计划", thread)))
    assert cancelled["plan_id"] == organization(latest)["plan_id"] != organization(first)["plan_id"]
    assert cancelled["plan"]["rejected"]

    # Simulate a worker lost after the provisional checkpoint but before reservation.
    store = ChatStore(database)
    handle, execution = store.submit(OWNER_ACTOR, thread, "lost", "预览整理收件箱", ())
    key = handle["turn_id"]
    store.bind_context(OWNER_ACTOR, key, execution, {"plan_id": key, "action": "preview"}, ())
    with database.begin() as db:
        db.execute(update(turns).where(turns.c.turn_id == key).values(lease_expires_at=func.now()))
    lost = client.get(f"{BASE}/receipts/lost", headers=OWNER).json()
    assert lost["status"] == "interrupted" and not lost["result"]
    client.agent.step = {"action": "get_task_status"}
    current = ask(client, body("check", [], "查看整理结果", thread) | {"expected_plan_id": cancelled["plan_id"]})
    assert organization(current)["plan"]["rejected"]


def test_latest_plan_survives_the_50_turn_boundary_without_rebinding_a_stale_tab(move_library, database):
    client, root, write = move_library
    write("课程-1.md")
    old = ask(client, body("old", question="按规则预览整理收件箱"))
    thread = old["thread_id"]
    latest = ask(client, body("latest", [], "按规则预览整理收件箱", thread))
    plan_id = organization(latest)["plan_id"]
    store = ChatStore(database)

    def history():
        return client.get(f"{BASE}/threads/{thread}", headers=OWNER).json()["turns"]

    for n in range(49):
        handle, lease = store.submit(OWNER_ACTOR, thread, f"q-{n}", "问答", ())
        assert store.advance(OWNER_ACTOR, handle["turn_id"], lease, "needs_clarification")
    before = history()
    assert len(before) == 50 and organization(before[0])["plan_id"] == plan_id
    # The active row already occupies a history slot when Runtime.decide runs.
    handle, lease = store.submit(OWNER_ACTOR, thread, "running", "问答", ())
    active = history()
    assert len(active) == 51 and active[-1]["status"] == "running"
    assert organization(active[0])["plan_id"] == store.last_plan(OWNER_ACTOR, thread)[0] == plan_id
    assert store.advance(OWNER_ACTOR, handle["turn_id"], lease, "needs_clarification")
    stale = ask(client, body("stale", [], "执行第1项", thread) | {"expected_plan_id": organization(old)["plan_id"]})
    assert stale["result"]["reason"] == "CHAT_PLAN_CHANGED"
    restored = history()
    assert len(restored) == 51 and organization(restored[0])["plan_id"] == plan_id
    client.agent.step = {"action": "get_task_status"}
    check = ask(client, body("check", [], "查看整理结果", thread) | {"expected_plan_id": plan_id})
    assert organization(check)["plan_id"] == plan_id
    refreshed = history()
    assert len(refreshed) == 50 and refreshed[-1]["turn_id"] == check["turn_id"]
    assert (root / "00_inbox/课程-1.md").is_file()
