"""A file list is not the top five evidence chunks."""
from test_workbench_chat import FakeModel, ScriptedAgent, authorized_turn as body, client_for
from test_workbench_chat_generation import ask
from test_workbench_organization import windows


@windows
def test_list_matches_every_completed_source_then_limits_overview(database, roots):
    root = roots[0]
    (root / "00_inbox").mkdir()
    (root / "sources/courses").mkdir(parents=True)
    model = FakeModel()
    agent = ScriptedAgent("plan_organization", model)
    with client_for(database, roots, agent) as client:
        service = client.app.state.service
        names = [f"课程-{i}.md" for i in range(6)]
        for name in names + ["课程-未命中.md", "未归位.md"]:
            path = "00_inbox/" + name
            topic = "Trees" if name == "课程-未命中.md" else "Orchid"
            (root / path).write_text(f"# Handout\n\n{topic}\n\n## Detail\n\n{topic}", encoding="utf8")
            service.sync_markdown(path)
        service.index_documents()
        first = ask(client, body("move", question="按规则整理收件箱"))
        thread = first["thread_id"]
        agent.step = dict(action="get_task_status")
        agent.follow = dict(action="find_items", mode="filter", keywords="Orchid")
        listing = ask(client, body("list", [], "找出刚才归档的 Orchid 资料", thread))
        assert listing["status"] == "organization" and listing["source_count"] == 6
        lines = listing["result"]["organization"]["message"].splitlines()[1:]
        assert [line.partition(". ")[2] for line in lines] == ["sources/courses/" + name for name in names]
        assert (root / "00_inbox/未归位.md").is_file()
        agent.follow = dict(action="read_content", mode="overview", then="finish")
        limited = ask(client, body("read", [], "分别介绍它们的主要内容", thread))
        assert limited["status"] == "needs_clarification"
        assert limited["result"]["reason"] == "CHAT_OVERVIEW_LIMIT"
        assert not model.calls
