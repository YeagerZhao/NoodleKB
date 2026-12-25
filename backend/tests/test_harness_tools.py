"""Read-only agent decisions must not start a write or change the active scope."""
from test_workbench_chat import BASE, FakeModel, ScriptedAgent, body as message, client_for
from test_workbench_chat_generation import ask
from test_read_access import OWNER as AUTH
from noodlekb.access import OWNER
from noodlekb.workbench_chat_store import ChatStore


def body(*args, **kwargs):
    return message(*args, **kwargs) | {"allow_generation_cloud": True}


def test_inventory_never_replaces_a_pending_plan(database, roots):
    model = ScriptedAgent("plan_organization")
    with client_for(database, roots, model) as client:
        root = roots[0] / "00_inbox"
        root.mkdir()
        path = root / "课程-A.md"
        path.write_text("# Original", encoding="utf8")
        client.app.state.service.sync_markdown("00_inbox/课程-A.md")
        first = ask(client, body("preview", question="按规则预览整理收件箱"))
        thread = first["thread_id"]
        assert first["status"] == "organization", first
        plan_id = first["result"]["organization"]["plan_id"]
        model.step = dict(action="find_items", mode="files")
        for index, text in enumerate(("列出收件箱里的文件", "看看收件箱", "收件箱里有哪些文件？",
                                      "待整理区有哪些东西？给份目录清单")):
            listed = ask(client, body("list-" + str(index), [], text, thread))
            assert listed["status"] == "found", listed
            assert [item["relative_path"] for item in listed["result"]["items"]["entries"]] == ["00_inbox/课程-A.md"]
            assert "organization" not in listed["result"]
            assert ChatStore(database).last_plan(OWNER, thread)[0] == plan_id
        assert path.read_text(encoding="utf8") == "# Original"
        assert model.calls


def test_read_note_uses_exact_source_and_never_creates_proposal(database, roots):
    from test_workbench_chat_edit import fixture
    from test_note_api import note_body, create_note

    model = ScriptedAgent("find_items", mode="notes")
    with client_for(database, roots, model) as client:
        a, b, saved, _ = fixture(client, roots)
        listed = ask(client, body("notes", [a], "这份课件有哪些正式笔记？"))
        item, = listed["result"]["items"]["entries"]
        assert item["note_id"] == saved["note_id"]
        reverse = ask(client, body("reverse", [a], "当前文档的关联笔记有哪些？"))
        assert reverse["result"]["items"]["entries"] == [item]
        model.step = dict(action="read_content", mode="note")
        section = ask(client, body("read", [a], "阅读笔记第二节", listed["thread_id"]))
        content = section["result"]["note_content"]
        assert "Unchanged." in content["text"] and "Old result." not in content["text"]
        assert content["note_revision_id"] == saved["revision_id"]
        assert "proposal" not in section["result"]
        assert ask(client, body("other", [b], "查看笔记正文"))["status"] == "needs_clarification"
        create_note(client, note_body(a, key="another", path="notes/other.md"))
        ambiguous = ask(client, body("multi", [a], "读笔记第二节"))
        assert ambiguous["result"]["reason"] == "CHAT_CONTINUE_AMBIGUOUS"
        assert model.calls


def test_local_only_turn_narrows_existing_cloud_grants(database, roots, monkeypatch):
    from test_workbench_chat_edit import fixture
    from noodlekb import workbench_chat_graph

    def no_cloud(*args, **kwargs):
        raise AssertionError("explicit local turn entered an external retrieval mode")

    monkeypatch.setattr(workbench_chat_graph, "search_preset_in_scope", no_cloud)
    model = ScriptedAgent("read_content", mode="note")
    with client_for(database, roots, model) as client:
        a, _, _, _ = fixture(client, roots)
        thread = ask(client, body("bound", [a], "查看笔记正文"))["thread_id"]
        before = len(model.calls)
        grant = dict(allow_query_cloud=True, allow_generation_cloud=True, allow_rerank_cloud=True, preset="enhanced")
        for i, text in enumerate(("仅本地查这份资料的重点，不要上传", "如果有笔记就仅本地修改第二节，否则生成笔记")):
            response = client.post(BASE + "/turns", headers=AUTH, json=body(f"local-{i}", [a], text, thread) | grant)
            assert response.status_code == 403 and response.json()["code"] == "CHAT_LOCAL_ONLY"
            assert len(model.calls) == before
        assert len(client.get(BASE + "/threads/" + thread, headers=AUTH).json()["turns"]) == 1


def test_a_document_question_about_moving_files_does_not_create_a_plan(database, roots):
    from test_workbench_chat import library

    model = ScriptedAgent("search_knowledge", FakeModel())
    with client_for(database, roots, model) as client:
        a, _ = library(client, roots)
        turn = ask(client, body("policy", [a], "移动一个私有文件会被自动分享吗？"))
        assert "organization" not in turn["result"]
        assert "search_knowledge" in [entry["action"] for entry in turn["result"]["trace"]["tools"]]
        assert ChatStore(database).last_plan(OWNER, turn["thread_id"]) is None
