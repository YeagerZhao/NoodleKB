"""Exercise navigation across directories and old plan references on isolated files."""
from sqlalchemy import select

from noodlekb.models import OrganizationOperation
from test_generation_api import source_pdf
from test_workbench_chat import FakeModel, ScriptedAgent, authorized_turn as body, client_for
from test_workbench_chat_generation import ask
from test_workbench_organization import windows


@windows
def test_reader_navigation_cannot_retarget_a_folder_or_resurrect_old_sources(database, roots):
    root = roots[0]
    (root / "00_inbox").mkdir()
    (root / "sources/courses").mkdir(parents=True)
    model = FakeModel()
    agent = ScriptedAgent("plan_organization", model)
    agent.follow = dict(action="read_content", mode="overview")
    with client_for(database, roots, agent) as client:
        service = client.app.state.service
        path = "00_inbox/课程-A.md"
        (root / path).write_text("# OnlyInOldReceipt", encoding="utf-8")
        old = service.sync_markdown(path)
        pdf = source_pdf(client, roots)
        start = ask(client, body("move", question="按规则整理收件箱，再总结已归位的资料"))
        assert start["status"] == "partial", start
        thread = start["thread_id"]
        moved, = start["result"]["organization"]["plan"]["items"]
        waiting = "00_inbox/课程-B.md"
        (root / waiting).write_text("# KeepInInbox", encoding="utf-8")
        service.sync_markdown(waiting)

        def reader(key, text):
            return ask(client, body(key, [pdf], text, thread) | {"following_source": True,
                                                               "current_folder": "00_inbox"})

        before = set(root.rglob("*"))
        assert reader("ambiguous", "按规则整理当前目录")["result"]["reason"] == "CHAT_FOLDER_AMBIGUOUS"
        assert set(root.rglob("*")) == before and (root / waiting).read_text(encoding="utf-8") == "# KeepInInbox"
        with database.connect() as db:
            assert db.scalars(select(OrganizationOperation.operation_id)).all() == [moved["operation"]["operation_id"]]
        agent.step = agent.follow = dict(action="read_content", mode="overview", then="finish")
        summary = reader("opened", "总结我刚才打开的这份课件")
        assert [e["file_id"] for e in summary["result"]["evidence"]] == [pdf["file_id"]]
        assert "OnlyInOldReceipt" not in str(model.calls[-1])
        agent.step = dict(action="prepare_generation")
        intent = reader("note", "给我刚才打开的这份 PDF 生成笔记")
        assert intent["result"]["generation"]["source"]["file_id"] == pdf["file_id"]
        assert intent["result"]["generation"]["job_id"] is None
        calls = len(model.calls)
        agent.step = dict(action="get_task_status")
        weak = ask(client, body("reset", [], "分别介绍它们的主要内容", thread))
        assert weak["status"] == "needs_clarification"
        assert "get_task_status" not in agent.calls[-1]["available_actions"]
        agent.step = dict(action="find_items", mode="files", target="sources")
        agent.follow = dict(action="finish")
        listing = ask(client, body("sources", [], "只列出sources里的文件", thread))
        items = listing["result"]["items"]
        assert items["prefix"] == "sources"
        assert [item["relative_path"] for item in items["entries"]] == [moved["to_path"]]
        assert len(model.calls) == calls
        agent.step = dict(action="read_content", mode="overview", then="finish")
        both = ask(client, body("multi", [old, pdf], "请分别总结这两份资料", thread))
        assert {e["file_id"] for e in both["result"]["evidence"]} == {old["file_id"], pdf["file_id"]}
