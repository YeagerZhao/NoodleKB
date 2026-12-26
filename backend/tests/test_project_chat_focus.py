"""Project reading remains a hint. Follow-ups must stay within the chosen documents."""
from noodlekb.workbench_agent_context import TurnContext
from noodlekb.workbench_chat_evidence import SOURCE_KEYS
from test_note_api import note_body
from test_project_preparation import AUTH, create, desk  # noqa: F401
from test_workbench_chat_edit import NOTE, Model


def test_open_note_does_not_restrict_project_questions_or_grant_access_to_other_projects(desk, monkeypatch):
    client, service, root = desk
    course, other = create(client, "课程"), create(client, "别的项目")

    def source(project, name):
        path = project["prefix"] + "/" + name
        (root / path).write_text("# 训练\n训练误差\n测试误差\n", encoding="utf8")
        row = service.sync_markdown(path)
        return {k: row[k] for k in SOURCE_KEYS}

    first, second = source(course, "线性回归.md"), source(course, "模型评估.md")
    outside = source(other, "模型评估.md")
    service.index_documents()
    saved = client.post("/v1/notes", headers=AUTH, json=note_body(first))
    assert saved.status_code == 201, saved.text
    note = {k: saved.json()[k] for k in ("note_id", "revision_id")}
    calls = []

    def choose(self, task, data, *, guard):
        guard()
        calls.append(data["context"])
        return {"action": "clarify"}, {}

    monkeypatch.setattr("noodlekb.workbench_chat_graph.AnswerClientModel.invoke", choose)
    url = "/v1/workbench/chat/turns"
    request = dict(project_id=course["id"], selected_sources=[], client_turn_id="open",
                   reading_source=first, reading_note=note, allow_generation_cloud=True,
                   text="模型评估那份课件还提到了哪些误差？")

    def send(**options):
        return client.post(url, headers=AUTH, json=request | options)

    turn = send()
    assert turn.status_code == 202 and turn.json()["source_count"] == 2, turn.text
    ctx, = calls
    assert ctx["directory_scope"] and not ctx["following"]
    assert ctx["reading"]["note"]
    assert "线性回归" in ctx["documents"][str(ctx["reading"]["document"])]
    assert send().json()["turn_id"] == turn.json()["turn_id"]
    assert send(reading_source=second, reading_note=None).status_code == 409
    assert send(client_turn_id="different", reading_source=second).status_code == 409
    assert send(client_turn_id="stale", reading_note=note | {"revision_id": "older"}).status_code == 409
    assert send(client_turn_id="outside", reading_source=outside, reading_note=None).status_code == 409
    assert send(client_turn_id="fixed", selected_sources=[second]).status_code == 422
    assert len(calls) == 1


def test_project_history_distinguishes_note_references_from_pdf_and_narrows_recalled_pages():
    first, second = ("f1", "r1", "v1"), ("f2", "r2", "v2")
    a, b = dict(zip(SOURCE_KEYS, first)), dict(zip(SOURCE_KEYS, second))
    rows = [
        dict(question="这两门课怎么解释误差？", answer="结合两份课件的回答", evidence=[
            dict(a, locator={"page": 28}), dict(b, locator={"page": 45})]),
        dict(question="评估笔记是怎么写的？", answer="评估笔记正文", evidence=[
            dict(b, locator={"note_line": 12})]),
        dict(question="线性回归里还有例子吗？", answer="没有查到", evidence=[], focus=[1]),
    ]
    context = TurnContext.build((first, second), rows, "把回归那份打开", project=True)
    assert [row["sources"] for row in context.recent] == [[1, 2], [2], [1]]
    assert "anchor" not in context.recent[1]
    narrowed = context.narrow((first,))
    assert narrowed.anchors == {1: [(first, 28, None)]}
    assert [row["question"] for row in narrowed.recent] == [rows[0]["question"], rows[2]["question"]]
    assert narrowed.recent[0]["answer"] == ""
    assert context.anchors[1][-1][0] == second


def test_edit_from_project_chat_binds_one_note_only_after_valid_focus(desk, monkeypatch):
    client, service, root = desk
    course, outside = create(client, "实验记录"), create(client, "其他实验")

    def add(project, name):
        path = project["prefix"] + "/" + name + ".md"
        (root / path).write_text(f"# {name}\n{name} alpha was 41.0.\nResults.\n", encoding="utf8")
        row = service.sync_markdown(path)
        return {key: row[key] for key in SOURCE_KEYS}

    source = add(course, "Orchid")
    add(course, "Lily")
    foreign = add(outside, "Daisy")
    service.index_documents()
    body = note_body(source, path="notes/orchid.md") | {"title": "Orchid", "markdown": NOTE}
    saved = client.post("/v1/notes", headers=AUTH, json=body)
    assert saved.status_code == 201, saved.text
    path = root / body["relative_path"]
    editor, focus = Model(), []
    valid = False

    def choose(self, task, data, *, guard):
        if task != "agent_step":
            return editor.invoke(task, data, guard=guard)
        guard()
        names = data["context"]["documents"]
        assert len(names) == 2 and "Daisy" not in str(names)
        focus[:] = [next(int(n) for n, name in names.items() if "Orchid" in name) if valid else 3]
        return {"action": "propose_note_edit", "focus": list(focus)}, {}

    monkeypatch.setattr("noodlekb.workbench_chat_graph.AnswerClientModel.invoke", choose)
    url = "/v1/workbench/chat/turns"
    request = dict(project_id=course["id"], selected_sources=[], allow_generation_cloud=True,
                   text="把 Orchid 的笔记里 Result 那节简化成一句话。")

    def send(key, **args):
        return client.post(url, headers=AUTH, json=request | dict(client_turn_id=key, **args))

    assert send("outside", selected_sources=[foreign]).status_code == 409
    assert not focus
    bad = send("unknown")
    invalid = client.get(url + "/" + bad.json()["turn_id"], headers=AUTH).json()
    assert invalid["result"]["reason"] == "CHAT_MODEL_CONTRACT"
    assert not editor.calls and path.read_bytes() == NOTE.encode()

    valid = True
    handle = send("edit", thread_id=bad.json()["thread_id"])
    assert handle.status_code == 202 and handle.json()["source_count"] == 2
    route = url + "/" + handle.json()["turn_id"]
    turn = client.get(route, headers=AUTH).json()
    assert turn["status"] == "edit_preview", turn
    proposal = turn["result"]["proposal"]
    assert proposal["note_id"] == saved.json()["note_id"] and proposal["state"] == "pending"
    assert path.read_bytes() == NOTE.encode()
    decision = {"decision": "confirm", "digest": proposal["digest"]}
    confirmed = client.post(route + "/edit-decision", headers=AUTH, json=decision)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["result"]["proposal"]["receipt"]["version"] == 2
    assert path.read_bytes() == NOTE.replace("Old result.", "Orchid alpha was 41.0.").encode()
    assert client.post(route + "/edit-decision", headers=AUTH, json=decision).json() == confirmed.json()


def test_heading_edit_limits_sentence_count_and_publication_to_the_opening(desk, monkeypatch):
    client, service, root = desk
    project = create(client, "实验")
    path = project["prefix"] + "/orchid.md"
    (root / path).write_text("# Orchid\nOrchid alpha was 41.0.\nResults.\n", encoding="utf8")
    source = {k: v for k, v in service.sync_markdown(path).items() if k in SOURCE_KEYS}
    service.index_documents()
    opening = "原本的介绍有些冗长。\r\n先说明兰花样本的观测值。"
    text = ("# 实验\r\n\r\n## 测量\r\n\r\n### 示例\r\n\r\n**样本背景**\r\n\r\n" + opening
            + "\r\n\r\n| 数据 | 值 |\r\n| --- | --- |\r\n| A | 41 |\r\n\r\n"
              "推导如下。保留这两句。\r\n\r\n$$x=41$$\r\n\r\n结论不变。\r\n")
    original = note_body(source) | {"markdown": text}
    saved = client.post("/v1/notes", headers=AUTH, json=original).json()
    target = {k: saved[k] for k in ("note_id", "revision_id")} | {"section_line": 5}
    message = dict(project_id=project["id"], selected_sources=[], reading_source=source, reading_note=target,
                   allow_generation_cloud=True, text="把本节第一段的介绍精简为一句，其余不动。")
    action = dict(action="propose_note_edit", focus=[1], heading="示例", sentences=1)
    edited = "兰花的观测值为 41。"

    def choose(self, task, data, *, guard):
        guard()
        if task == "agent_step":
            return action, {}
        assert task == "edit_step" and [h["section"] for h in data["headings"]] == [5]
        if not data["read_section"]:
            return dict(action="read_note_section", section=5, **({} if action.get("opening") else {"opening": True})), {}
        assert data["observations"][0]["body"] == opening
        if not data.get("allowed_evidence_ids"):
            return dict(action="search_sources", query="Orchid"), {}
        return dict(action="propose_note_edit", replacement=edited, evidence_ids=data["allowed_evidence_ids"][:1]), {}

    monkeypatch.setattr("noodlekb.workbench_chat_graph.AnswerClientModel.invoke", choose)
    url = "/v1/workbench/chat/turns"
    note_file = root / original["relative_path"]
    for decision in ("reject", "confirm"):
        handle = client.post(url, headers=AUTH, json=message | {"client_turn_id": decision})
        assert handle.status_code == 202, handle.text
        route = url + "/" + handle.json()["turn_id"]
        turn = client.get(route, headers=AUTH).json()
        assert turn["status"] == "edit_preview", turn
        proposal = turn["result"]["proposal"]
        assert proposal["section"] == 5 and proposal["before"] == opening and proposal["after"] == edited
        assert note_file.read_bytes() == text.encode()
        post = dict(headers=AUTH, json={"digest": proposal["digest"], "decision": decision})
        response = client.post(route + "/edit-decision", **post)
        assert response.status_code == 200, response.text
        if decision == "reject":
            assert note_file.read_bytes() == text.encode()
            action.update(opening=True, shorter=True)
    assert response.json()["result"]["proposal"]["receipt"]["version"] == 2
    assert client.post(route + "/edit-decision", **post).json() == response.json()
    assert note_file.read_bytes() == text.replace(opening, edited).encode()


def test_project_addition_retains_previous_answer_and_remaps_focus_only_for_default_scope(desk, monkeypatch):
    from noodlekb.access import OWNER
    from noodlekb.workbench_chat_store import ChatStore

    client, service, root = desk
    project = create(client, "复习")
    paths = {}
    for name in ("评估", "损失", "回归"):
        path = project["prefix"] + "/" + name + ".md"
        (root / path).write_text(f"# {name}\n训练误差和测试误差\n", encoding="utf8")
        row = service.sync_markdown(path)
        paths[tuple(row[k] for k in SOURCE_KEYS)] = path
    service.index_documents()
    # The new document sorts before both old ones, independently of random IDs.
    scope = tuple(sorted(paths))
    old = scope[1:]
    store = ChatStore(service.engine)
    origin, lease = store.submit(OWNER, None, "first", "这两份讲义有什么联系？", old,
                                 browse_scope={"browse": "folder", "folder": project["prefix"]},
                                 project_id=project["id"])
    thread = origin["thread_id"]
    evidence = dict(zip(SOURCE_KEYS, old[0]), locator={"line_start": 2, "line_end": 2})
    assert store.advance(OWNER, origin["turn_id"], lease, "answered", result={
        "paragraphs": [{"text": "两份材料都讨论了测试误差。"}], "evidence": [evidence],
        "trace": {"decisions": [{"focus": [2, 1]}]}})
    contexts = []

    def choose(self, task, data, *, guard):
        guard()
        contexts.append(data["context"])
        return {"action": "clarify"}, {}

    monkeypatch.setattr("noodlekb.workbench_chat_graph.AnswerClientModel.invoke", choose)
    for key, selected in (("project", []), ("manual", [dict(zip(SOURCE_KEYS, ref)) for ref in scope])):
        response = client.post("/v1/workbench/chat/turns", headers=AUTH, json=dict(
            project_id=project["id"], thread_id=thread, selected_sources=selected, client_turn_id=key,
            text="再讲讲刚才说的测试误差。", allow_generation_cloud=True))
        assert response.status_code == 202, response.text
    entry, = contexts[0]["history"]
    assert entry["answer"] == "两份材料都讨论了测试误差。"
    assert entry["focus"] == [3, 2] and entry["sources"] == [2]
    assert contexts[1]["history"] == []

    def recall(refs):
        return store.model_history(OWNER, thread, "other", refs, root_id=project["id"])

    context = TurnContext.build(scope, recall(scope), "刚才的图", project=True)
    assert context.anchors[entry["anchor"]] == [(old[0], 2, 2)]
    # Even uncited originals must still be present in the very same revision.
    assert not recall(scope[:-1])
    (root / paths[old[1]]).write_text("# 新版\n不同的内容\n", encoding="utf8")
    updated = service.sync_markdown(paths[old[1]])
    assert not recall((*scope[:-1], tuple(updated[k] for k in SOURCE_KEYS)))
