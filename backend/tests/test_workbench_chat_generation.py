"""D3 through the real browser routes and database, with local model doubles."""
from test_generation_api import FakeGenerationModel, request_for, source_pdf
from test_read_access import OWNER, create_client, grant
from test_workbench_chat import BASE, ScriptedAgent, body as message, client_for, library, public
from test_workbench_session import SAME, login_with_models

GEN = "/v1/note-generation"

def body(*args, **kwargs):
    return message(*args, **kwargs) | {"allow_generation_cloud": True}



def ask(client, payload, headers=OWNER):
    response = client.post(f"{BASE}/turns", headers=headers, json=payload)
    assert response.status_code == 202, response.text
    return public(client, response.json(), headers)


def settings(client, source, turn):
    preview = client.post(GEN + "/preview", headers=SAME, json={
        "source_file_id": source["file_id"], "document_kind": "lecture"}).json()
    return request_for(source, document_kind="lecture", preview_hash=preview["preview_hash"],
                       idempotency_key=turn["result"]["generation"]["key"],
                       chat_turn_id=turn["turn_id"], allow_text_cloud=True)


def test_recover_lost_acceptance_and_run_again_without_overwrite(database, roots):
    chat = ScriptedAgent("prepare_generation")
    with client_for(database, roots, chat) as client:
        source = source_pdf(client, roots)
        generation = client.app.state.generation
        generation.model = FakeGenerationModel()
        login_with_models(client)
        payload = body("first", [source], "帮我把这份 PDF 整理成一篇中文复习笔记。")
        turn = ask(client, payload, SAME)
        assert turn["status"] == "generation_ready", turn
        assert turn["result"]["generation"]["job_id"] is None
        post = settings(client, source, turn)
        assert client.post(GEN, headers=SAME, json=post).status_code == 202  # lose the response body
        recovered = client.get(GEN, headers=SAME, params={"idempotency_key": post["idempotency_key"]}).json()
        job_id = recovered["job_id"]
        assert recovered["state"] == "QUEUED" and not generation.model.calls
        assert ask(client, payload, SAME)["result"]["generation"]["job_id"] == job_id
        assert client.post(GEN, headers=SAME, json=post).json()["job_id"] == job_id
        assert client.post(GEN, headers=SAME, json=post | {"relative_path": "notes/other.md"}).status_code == 409
        # Another turn can finish before the first PDF has even started.
        again = ask(client, body("again", [source], "再生成一份笔记", turn["thread_id"]), SAME)
        new = settings(client, source, again)
        assert new["idempotency_key"] != post["idempotency_key"] and len(chat.calls) == 2
        done = generation.run(job_id)
        assert done["state"] == "COMPLETED" and done["result"]["revision_id"], done
        history = client.get(f"{BASE}/threads/{turn['thread_id']}", headers=SAME).json()["turns"]
        assert [t["result"]["generation"]["job_id"] for t in history] == [job_id, None]
        assert client.post(GEN, headers=SAME, json=post).json()["job_id"] == job_id
        assert client.post(GEN, headers=SAME, json=new).json()["code"] == "NOTE_TARGET_CONFLICT"
        other = client.post(GEN, headers=SAME, json=new | {"relative_path": "notes/next.md"}).json()
        assert other["job_id"] != job_id
        target = roots[0] / "notes/next.md"
        target.write_text("keep", encoding="utf-8")  # collision after acceptance
        generation.run(other["job_id"])
        failed = client.get(GEN + "/" + other["job_id"], headers=SAME).json()
        assert failed["state"] == "FAILED" and failed["error_code"] == "TARGET_EXISTS", failed
        assert failed["generation_state"] == "complete" and failed["save_state"] == "failed"
        assert target.read_text(encoding="utf-8") == "keep"


def test_intent_scope_permissions_preview_and_version(database, roots, monkeypatch):
    from noodlekb import generation
    agent = ScriptedAgent("prepare_generation")
    with client_for(database, roots, agent) as client:
        md = library(client, roots)[0]
        pdf = source_pdf(client, roots)
        model = client.app.state.generation.model = FakeGenerationModel()
        reader = create_client(client, "reader")
        grant(client, "reader", pdf)
        assert client.post(BASE + "/turns", json=body("reader", [pdf], "生成笔记"), headers=reader).status_code == 403
        for key, docs in (("empty", []), ("md", [md]), ("many", [md, pdf])):
            turn = ask(client, body(key, docs, "生成笔记"))
            assert turn["status"] == "needs_clarification" and "generation" not in turn["result"]
        browse = body("browse", [], "生成笔记") | {"browse_scope": {"kind": "all"}}
        assert ask(client, browse)["status"] == "needs_clarification"
        agent.step = {"action": "clarify"}
        for key, question in (("how", "如何生成笔记？"), ("no", "不要生成笔记")):
            assert ask(client, body(key, [md], question))["status"] != "generation_ready"
        agent.step = {"action": "prepare_generation"}
        login_with_models(client)
        turn = ask(client, body("ok", [pdf], "生成笔记"), SAME)
        post = settings(client, pdf, turn)
        for change, status in (({"allow_text_cloud": False}, 403), ({"preview_hash": None}, 422),
                               ({"preview_hash": "0"*64}, 409), ({"chat_turn_id": None}, 422),
                               ({"idempotency_key": "forged"}, 409), ({"source_file_id": md["file_id"]}, 409)):
            assert client.post(GEN, headers=SAME, json=post | change).status_code == status
        read = generation.read_pdf_material
        changed = read(client.app.state.service, pdf["file_id"], allow_pending_visuals=True) | {"view_id": "new"}
        # Even a matching preview of a newer view cannot change an older turn's selection.
        post["preview_hash"] = generation.document_output_preview(changed, "lecture")["preview_hash"]
        monkeypatch.setattr(generation, "read_pdf_material", lambda *a, **kw: changed)
        rejected = client.post(GEN, headers=SAME, json=post)
        assert rejected.status_code == 409 and rejected.json()["code"] == "GENERATION_PREVIEW_CHANGED"
        assert not model.calls and public(client, turn)["result"]["generation"]["job_id"] is None


def test_chat_text_consent_does_not_authorize_page_images(database, roots):
    from noodlekb.generation import GenerationService
    from test_generation_visual_flow import FakeVision, SectionModel, VisualParser
    from test_pdf_ingest import FIXTURES, complete

    with client_for(database, roots, ScriptedAgent("prepare_generation")) as client:
        (roots[0] / "lecture.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        service = client.app.state.service
        source = complete(service, VisualParser(), service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
        vision = FakeVision()
        client.app.state.generation = GenerationService(service, SectionModel(), vision_client=vision,
                                                         allow_vision_cloud=True)
        login_with_models(client)
        turn = ask(client, body("images", [source], "请帮我生成这份 PDF 的笔记"), SAME)
        post = settings(client, source, turn)
        refusal = client.post(GEN, headers=SAME, json=post)
        assert refusal.status_code == 403 and refusal.json()["code"] == "GENERATION_VISUAL_CLOUD_NOT_ALLOWED"
        assert not vision.calls and public(client, turn)["result"]["generation"]["job_id"] is None
        accepted = client.post(GEN, headers=SAME, json=post | {"allow_visual_cloud": True})
        assert accepted.status_code == 202 and accepted.json()["state"] == "QUEUED"
