"""Opening, searching and creating another note have different requirements."""
from unittest.mock import Mock

from sqlalchemy import select

from noodlekb import workbench_chat_evidence
from noodlekb.generation_models import GenerationJob
from noodlekb.project_scope import get_project
from noodlekb.workbench_agent_loop import ModelLoop
from noodlekb.workbench_chat_store import ExecutionEnded
from test_agent_checkpoint import expire, resume
from test_generation_batch import project_pdfs
from test_model_loop_pg import DecisionModel
from test_note_api import create_note, note_body
from test_pdf_ingest import FakeParser, complete
from test_read_access import create_client, grant
from test_workbench_chat import BASE, KEYS, client_for
from test_workbench_chat_generation import GEN, ask, body
from test_workbench_session import SAME


def ref(item):
    return {key: item[key] for key in KEYS}


def test_unindexed_reader_allows_project_status_but_is_not_search_evidence(database, roots):
    model = DecisionModel(lambda _: {"action": "get_task_status", "mode": "project"})
    with client_for(database, roots, model) as client:
        pid, items = project_pdfs(client, roots)
        source = ref(items[0])
        note = create_note(client, note_body(source, scope={"page_start": 1, "page_end": 1}))
        request = body("status", question="项目内还有哪些没建索引？") | dict(
            project_id=pid, reading_source=source,
            reading_note={key: note[key] for key in ("note_id", "revision_id")})
        turn = ask(client, request, SAME)
        assert turn["source_count"] == 0 and turn["status"] == "task_status", turn
        assert "one.pdf" in turn["result"]["project_message"]
        menu, = model.steps
        assert "search_knowledge" not in menu["available_actions"]
        assert "reading" not in menu["context"] and "documents" not in menu["context"]
        assert "索引" in menu["context"]["scope_notice"]
        model.choose = lambda _: {"action": "prepare_project", "mode": "index"}
        proposal = ask(client, request | {"client_turn_id": "index", "text": "帮我建立索引"}, SAME)
        assert proposal["result"]["project_proposal"]["organize"] is False
        service = client.app.state.service
        prefix = get_project(service, pid)["prefix"]
        for key, change in [
            ("view", {"reading_source": source | {"view_id": items[1]["view_id"]}}),
            ("stale", {"reading_source": source | {"revision_id": "stale"}}),
            ("note", {"reading_note": request["reading_note"] | {"revision_id": "stale"}}),
            ("folder", {"browse_scope": {"kind": "folder", "folder": prefix + "/other"}}),
        ]:
            rejected = client.post(BASE + "/turns", headers=SAME, json=request | change | {"client_turn_id": key})
            assert rejected.status_code == 409, rejected.text
        reader = create_client(client, "read-only")
        grant(client, "read-only", source)
        assert client.post(BASE + "/turns", headers=reader, json=request).status_code == 403
        assert len(model.steps) == 2


def test_oversize_project_offers_status_not_partial_search_and_rechecks_reader_on_resume(
        database, roots, monkeypatch):
    model = DecisionModel(lambda _: {"action": "get_task_status", "mode": "project"})
    with client_for(database, roots, model) as client:
        pid, items = project_pdfs(client, roots)
        service = client.app.state.service
        service.index_documents()
        monkeypatch.setattr(workbench_chat_evidence, "MAX_SCOPE_SNAPSHOT", 1)
        request = body("large", question="项目文件能搜了吗？") | dict(project_id=pid, reading_source=ref(items[0]))
        turn = ask(client, request, SAME)
        assert turn["source_count"] == 0 and turn["status"] == "task_status", turn
        assert "更小的文件夹" in turn["result"]["project_message"]
        assert "search_knowledge" not in model.steps[0]["available_actions"]
        with monkeypatch.context() as patch:
            patch.setattr(ModelLoop, "run", Mock(side_effect=ExecutionEnded))
            lost = ask(client, request | {"client_turn_id": "lost"}, SAME)
        expire(client, lost)
        path = get_project(service, pid)["prefix"] + "/one.pdf"
        (roots[0] / path).write_bytes((roots[0] / path).read_bytes() + b"changed")
        service.sync_pdf(path, allow_cloud=False)
        restored = resume(client, lost)
        assert restored["result"]["reason"] == "WORKBENCH_SCOPE_CHANGED", restored
        assert len(model.steps) == 2


def submit(client, turn, *items):
    response = client.post(GEN + "/batch", headers=SAME, json=dict(
        turn=turn["turn_id"], items=list(items), allow_text_cloud=True))
    assert response.status_code == 202, response.text
    return response.json()["items"]


def test_focused_new_note_preserves_existing_file_and_replays_the_same_job(database, roots):
    def choose(data):
        number = next(int(n) for n, name in data["context"]["documents"].items() if name == "one.pdf")
        return {"action": "prepare_generation", "focus": [number], "generation_intent": "new"}

    model = DecisionModel(choose)
    with client_for(database, roots, model) as client:
        pid, items = project_pdfs(client, roots)
        item = items[0]
        client.app.state.service.index_documents()
        prior = note_body(item, path=item["relative_path"], scope={"page_start": 1, "page_end": 4})
        create_note(client, prior)
        request = body("new", question="给 one.pdf 另写一篇，保留原稿") | dict(project_id=pid)
        turn = ask(client, request, SAME)
        source, = turn["result"]["batch_sources"]
        assert source["file_id"] == item["file_id"] and source["generation_intent"] == "new"
        with database.connect() as db:
            assert db.scalar(select(GenerationJob.job_id)) is None
        assert submit(client, turn, item)[0]["code"] == "NOTE_TARGET_CONFLICT"
        target = item | {"relative_path": "notes/another.md"}
        job = submit(client, turn, target)[0]["job"]
        replay = ask(client, request, SAME)
        assert replay["turn_id"] == turn["turn_id"]
        assert replay["result"]["batch_sources"][0]["confirmed_path"] == target["relative_path"]
        assert submit(client, turn, target)[0]["job"]["job_id"] == job["job_id"]
        done = client.app.state.generation.run(job["job_id"])
        assert done["state"] == "COMPLETED" and done["result"]["revision_id"], done
        assert (roots[0] / prior["relative_path"]).read_bytes() == prior["markdown"].encode()
        assert (roots[0] / target["relative_path"]).is_file()
        assert submit(client, turn, item)[0]["code"] == "IDEMPOTENCY_CONFLICT"
        saved = ask(client, request, SAME)["result"]["saved_notes"]
        assert saved[0]["confirmed_path"] == target["relative_path"]
        again = ask(client, request | {"client_turn_id": "again"}, SAME)
        fresh = submit(client, again, item | {"relative_path": "notes/third.md"})[0]["job"]
        assert fresh["job_id"] != job["job_id"]
        assert submit(client, turn, target)[0]["job"]["job_id"] == job["job_id"]


def test_nothing_missing_is_a_completed_check_not_an_ambiguous_selection(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_generation", "generation_intent": "missing"})
    with client_for(database, roots, model) as client:
        pid, items = project_pdfs(client, roots)
        for index, item in enumerate(items):
            create_note(client, note_body(item, key=f"done-{index}", path=f"notes/done-{index}.md",
                                          scope={"page_start": 1, "page_end": 4}))
        turn = ask(client, body("covered", question="看看这里还有哪些课件没做笔记，只把缺的补上就行。")
                   | dict(project_id=pid), SAME)
        assert not turn["result"].get("batch_sources")
        message = turn["result"]["project_message"]
        assert "2 份" in message and "无需重复生成" in message
        with database.connect() as db:
            assert db.scalar(select(GenerationJob.job_id)) is None


def test_missing_batch_checks_note_version_and_page_range_at_preview_and_submission(database, roots):
    model = DecisionModel(lambda _: {"action": "prepare_generation", "generation_intent": "missing"})
    with client_for(database, roots, model) as client:
        pid, items = project_pdfs(client, roots)
        service = client.app.state.service
        one, two = items

        def ask_missing(key):
            return ask(client, body(key, question="只给缺少整篇笔记的 PDF 补写一篇") | dict(project_id=pid), SAME)

        empty = ask_missing("initial")
        assert len(empty["result"]["batch_sources"]) == 2
        create_note(client, note_body(one, scope={"page_start": 1, "page_end": 4}))
        create_note(client, note_body(two, key="part", path="notes/part.md",
                                     scope={"page_start": 1, "page_end": 1}))
        # A whole note arrived after the old preview. It must now be skipped.
        assert submit(client, empty, one)[0]["code"] == "BATCH_NOTE_EXISTS"
        partial = ask_missing("part")
        source, = partial["result"]["batch_sources"]
        assert source["file_id"] == two["file_id"] and "局部" in source["prior_note"]
        assert "one.pdf" in partial["result"]["project_message"] and "v1" in partial["result"]["project_message"]
        assert submit(client, partial, two)[0]["job"]["state"] == "QUEUED"
        path = get_project(service, pid)["prefix"] + "/one.pdf"
        (roots[0] / path).write_bytes((roots[0] / path).read_bytes() + b"new")
        changed = complete(service, FakeParser("changed"), service.sync_pdf(path, allow_cloud=True)["job_id"])
        assert changed["file_id"] == one["file_id"] and changed["revision_id"] != one["revision_id"]
        current = ask_missing("changed")
        source = next(s for s in current["result"]["batch_sources"] if s["file_id"] == one["file_id"])
        assert "旧版" in source["prior_note"]
        preview = client.post(GEN + "/preview", headers=SAME, json={
            "source_file_id": one["file_id"], "document_kind": "lecture"}).json()
        output = one | ref(changed) | {"preview_hash": preview["preview_hash"]}
        assert submit(client, current, output)[0]["job"]["state"] == "QUEUED"
