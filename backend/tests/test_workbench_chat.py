"""D1b: authenticated entry point, evidence boundary, replay and durable lease."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier, Event

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from noodlekb.access import Actor, OWNER as OWNER_ACTOR
from noodlekb.answers import AnswerError
from noodlekb.api import create_app
from noodlekb.settings import Settings
from noodlekb.workbench_chat_store import ChatStore, threads, turns
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER, OWNER_KEY, create_client, grant
from test_workbench_session import ORIGIN, OTHER, SAME, login_with_models

BASE = "/v1/workbench/chat"
KEYS = ("file_id", "revision_id", "view_id")


class FakeModel:
    def __init__(self):
        self.calls = []
        self.mode = "normal"
        self.on_answer = None

    def invoke(self, task, data, *, guard):
        guard()
        self.calls.append((task, data))
        if self.on_answer:
            self.on_answer()
        if self.mode == "error":
            raise AnswerError("answer_timeout")
        if self.mode == "malformed":
            return {"status": "invented"}, "unknown"
        if self.mode == "unknown":
            return {"status": "answered", "paragraphs": [
                {"text": "hallucination", "evidence_ids": ["invented"]},
            ]}, "unknown"
        return {"status": "answered", "paragraphs": [
            {"text": " / ".join(row["quote"] for row in data["evidence"]),
             "evidence_ids": [row["id"] for row in data["evidence"]]},
        ]}, {"input_tokens": 30, "output_tokens": 14}


class ScriptedAgent:
    """Drive the real loop with explicit test decisions, never parse a question in the fixture."""
    supports_agent_step = True

    def __init__(self, action, delegate=None, **fields):
        self.step = dict(action=action, **fields)
        self.delegate = delegate
        self.calls = []

    def invoke(self, task, data, *, guard):
        if task != "agent_step":
            return self.delegate.invoke(task, data, guard=guard)
        guard()
        self.calls.append(data)
        return (getattr(self, "follow", {"action": "finish"}) if len(data["observations"]) == 1
                else {"action": "finish"} if data["observations"] else self.step), {"input_tokens": 12}


def client_for(database, roots, model=None):
    settings = Settings(database.url.render_as_string(hide_password=False), *roots, OWNER_KEY)
    return TestClient(create_app(settings, workbench_chat_model=model), base_url=ORIGIN)


def library(client, roots):
    service = client.app.state.service
    docs = []
    for name, words in (("a", "Orchid alpha 41.0."), ("b", "Orchid beta 41.8.")):
        (roots[0] / f"{name}.md").write_text(f"# Orchid\n\n{words}\n", encoding="utf-8")
        docs.append(service.sync_markdown(f"{name}.md"))
    service.index_documents()
    return docs


def body(key, docs=(), question="Orchid", thread=None):
    return {"client_turn_id": key, "text": question, "thread_id": thread,
            "selected_sources": [{k: doc[k] for k in KEYS} for doc in docs]}


def public(client, handle, headers=OWNER):
    result = client.get(f"{BASE}/turns/{handle['turn_id']}", headers=headers)
    assert result.status_code == 200, result.text
    return result.json()


def authorized_turn(*args, **kwargs):
    return body(*args, **kwargs) | {"allow_generation_cloud": True}



def test_lost_replies_retry_and_sse_are_read_only(database, roots):
    model = FakeModel()
    agent = ScriptedAgent("search_knowledge", model)
    with client_for(database, roots, agent) as client:
        docs = library(client, roots)
        login_with_models(client)
        first = authorized_turn("first", docs)
        assert client.post(f"{BASE}/turns", headers=OTHER, json=first).status_code == 403
        first_response = client.post(f"{BASE}/turns", headers=SAME, json=first)
        assert first_response.status_code == 202, first_response.text
        one = first_response.json()
        lost = client.post(f"{BASE}/turns", headers=SAME,
                           json=authorized_turn("first", docs[::-1], "  Orchid ")).json()
        assert (one["thread_id"], one["turn_id"]) == (lost["thread_id"], lost["turn_id"])
        assert [t for t, _ in model.calls] == ["answer"]
        assert client.get(f"{BASE}/receipts/first").json()["turn_id"] == one["turn_id"]
        assert client.get(f"{BASE}/receipts/missing").status_code == 404
        assert client.post(f"{BASE}/turns", headers=SAME, json=first | {"text": "changed"}).status_code == 409
        follow = authorized_turn("next", docs, "Orchid again?", one["thread_id"])
        two = client.post(f"{BASE}/turns", headers=SAME, json=follow).json()
        assert client.post(f"{BASE}/turns", headers=SAME, json=follow).json()["turn_id"] == two["turn_id"]
        assert [t for t, _ in model.calls] == ["answer", "answer"]
        result = public(client, two)
        assert result["status"] == "answered", result
        assert result["result"]["timing"]["model_calls"][0]["usage"] == {"input_tokens": 12}
        event_url = f"{BASE}/turns/{two['turn_id']}/events"
        stream = client.get(event_url, headers={"Last-Event-ID": "2"})
        assert stream.status_code == 200
        assert "id: 2\n" not in stream.text and "id: 3\n" in stream.text
        assert '"stage": "answered"' in stream.text and '"stage": "searching"' in stream.text
        assert "41.0" not in stream.text
        assert len(model.calls) == len(agent.calls) == 2
        other = create_client(client, "other-chat")
        assert client.get(event_url, headers=other).status_code == 404
        assert client.get(f"{BASE}/receipts/first", headers=other).status_code == 404
        assert client.get(f"{BASE}/threads/{one['thread_id']}", headers=other).status_code == 404
        response = client.get(f"{BASE}/threads/{one['thread_id']}")
        assert [t["turn_id"] for t in response.json()["turns"]] == [one["turn_id"], two["turn_id"]]


def test_concurrent_first_submit_no_orphan_and_expired_writer_cannot_win(database):
    store = ChatStore(database)
    barrier = Barrier(2)

    def submit_once():
        barrier.wait(timeout=5)
        return store.submit(OWNER_ACTOR, None, "raced", "question", ())

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.submit(submit_once), pool.submit(submit_once)
        (a, a_token), (b, b_token) = left.result(timeout=10), right.result(timeout=10)
    assert a == b
    assert bool(a_token) != bool(b_token)
    with database.begin() as connection:
        assert connection.scalar(select(func.count()).select_from(threads)) == 1
        assert connection.scalar(select(func.count()).select_from(turns)) == 1

    from noodlekb.errors import KnowledgeError
    import pytest
    with pytest.raises(KnowledgeError, match="正在处理") as busy:
        store.submit(OWNER_ACTOR, a["thread_id"], "next", "question", ())
    assert busy.value.code == "CHAT_THREAD_BUSY"
    with database.begin() as connection:
        connection.execute(update(turns).where(turns.c.turn_id == a["turn_id"]).values(
            lease_expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc)))
    later, token = store.submit(OWNER_ACTOR, a["thread_id"], "next", "question", ())
    assert token and later["thread_id"] == a["thread_id"]
    assert not store.advance(OWNER_ACTOR, a["turn_id"], a_token or b_token, "answered", result={"wrong": True})
    assert not store.advance(OWNER_ACTOR, later["turn_id"], a_token or b_token, "answered")
    assert store.read(OWNER_ACTOR, a["turn_id"])["status"] == "interrupted"
    assert store.advance(OWNER_ACTOR, later["turn_id"], token, "needs_clarification")
    assert store.read(OWNER_ACTOR, later["turn_id"])["status"] == "needs_clarification"


def test_scope_narrowing_and_revocation_suppress_mixed_history(database, roots):
    model = FakeModel()
    with client_for(database, roots, ScriptedAgent("search_knowledge", model)) as client:
        a, b = library(client, roots)
        first = client.post(f"{BASE}/turns", headers=OWNER, json=authorized_turn("first", [a, b])).json()
        assert "41.8" in str(public(client, first)["result"])
        follow = authorized_turn("next", [a], "Orchid value?", first["thread_id"])
        next_turn = client.post(f"{BASE}/turns", headers=OWNER, json=follow).json()
        assert public(client, next_turn)["status"] == "answered"
        assert "41.8" not in str(model.calls[-1])
        assert model.calls[-1][1]["history"] == []

        # Old read-only sessions may still own receipts. They cannot start new agent turns.
        auth = create_client(client, "chat-reader")
        for source in (a, b):
            grant(client, "chat-reader", source)
        assert client.post(f"{BASE}/turns", headers=auth, json=follow).status_code == 403
        reader = Actor("chat-reader")
        store = ChatStore(database)
        scope = tuple(tuple(d[k] for k in KEYS) for d in (a, b))
        past, lease = store.submit(reader, None, "past", "Orchid", scope)
        assert store.advance(reader, past["turn_id"], lease, "answered", result=public(client, first)["result"])
        assert public(client, past, auth)["status"] == "answered"
        grant(client, "chat-reader", b, allowed=False)
        final = public(client, past, auth)
        assert final["status"] == "forbidden" and final["result"] is None and final["question"] is None
        history = client.get(f"{BASE}/threads/{past['thread_id']}", headers=auth).json()["turns"]
        assert history == [final]


def test_scope_revoked_before_commit_hides_receipt(database, roots):
    import pytest
    from noodlekb.errors import KnowledgeError

    with client_for(database, roots) as client:
        a, _ = library(client, roots)
        auth = create_client(client, "chat-reader")
        grant(client, "chat-reader", a)
        reader, store = Actor("chat-reader"), ChatStore(database)
        handle, lease = store.submit(reader, None, "pending", "Orchid", (tuple(a[k] for k in KEYS),))
        grant(client, "chat-reader", a, allowed=False)
        with pytest.raises(KnowledgeError):
            store.advance(reader, handle["turn_id"], lease, "answered", result={"paragraphs": ["secret"]})
        assert public(client, handle, auth)["result"] is None
        with database.connect() as conn:
            assert "secret" not in str(conn.scalar(select(turns.c.result)))


def test_missing_invalid_citations_and_model_errors_have_distinct_status(database, roots):
    model = FakeModel()
    agent = ScriptedAgent("search_knowledge", model)
    with client_for(database, roots, agent) as client:
        a, b = library(client, roots)
        for label, request, mode, status, reason in (
            ("empty", authorized_turn("empty"), "normal", "needs_clarification", "ambiguous_request"),
            ("page", authorized_turn("page", [a, b], "打开第8页"), "normal", "needs_clarification", "select_page_source"),
            ("unsupported", authorized_turn("unsupported", [a], "删除笔记"), "normal", "needs_clarification", "CHAT_MODEL_CONTRACT"),
            ("missing", authorized_turn("missing", [a], "不存在的xyz"), "normal", "insufficient", "no_evidence"),
            ("unknown", authorized_turn("unknown", [a]), "unknown", "insufficient", "invalid_or_missing_citations"),
            ("malformed", authorized_turn("malformed", [a]), "malformed", "failed", "CHAT_MODEL_CONTRACT"),
            ("error", authorized_turn("error", [a]), "error", "failed", "CHAT_MODEL_TIMEOUT"),
        ):
            model.mode = mode
            agent.step = {"empty": dict(action="clarify"), "unsupported": dict(action="delete_note"),
                          "page": dict(action="read_content", mode="page", page=8)}.get(label, dict(action="search_knowledge"))
            handle = client.post(f"{BASE}/turns", headers=OWNER, json=request).json()
            result = public(client, handle)
            assert result["status"] == status, (label, result)
            assert result["result"]["reason"] == reason
            assert "hallucination" not in str(result)
        assert len(model.calls) == 3


def test_page_uses_decision_without_answer_and_unavailable_model_never_falls_back(database, roots):
    agent = ScriptedAgent("read_content", mode="page", page=1)
    with client_for(database, roots, agent) as client:
        service = client.app.state.service
        (roots[0] / "lecture.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        source = complete(service, FakeParser(), service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
        handle = client.post(f"{BASE}/turns", headers=OWNER,
                             json=authorized_turn("page", [source], "打开第1页")).json()
        result = public(client, handle)["result"]
        assert result["status"] == "answered" and result["page_only"] and result["physical_page"] == 1
        assert result["evidence"] and all(e["revision_id"] == source["revision_id"] for e in result["evidence"])
        assert [call["task"] for call in result["timing"]["model_calls"]] == ["agent_step", "agent_step"]
        assert agent.calls[-1]["observations"][0]["mode"] == "page"
        agent.supports_agent_step = False
        response = client.post(f"{BASE}/turns", headers=OWNER, json=authorized_turn("again", [source], "打开第1页"))
        assert response.status_code == 409 and response.json()["code"] == "CHAT_MODEL_UNAVAILABLE"
        assert len(agent.calls) == 2


def test_existing_turn_can_be_observed_while_first_request_is_still_running(database, roots):
    model = FakeModel()
    entered, release = Event(), Event()

    def wait_for_release():
        entered.set()
        assert release.wait(10)

    model.on_answer = wait_for_release
    with client_for(database, roots, ScriptedAgent("search_knowledge", model)) as client, ThreadPoolExecutor(max_workers=1) as pool:
        a, _ = library(client, roots)
        path, request = f"{BASE}/turns", authorized_turn("first", [a])
        pending = pool.submit(client.post, path, headers=OWNER, json=request)
        try:
            assert entered.wait(10)
            handle = client.post(path, headers=OWNER, json=request).json()
            assert handle["status"] == "running" and handle["stage"] == "answering"
            assert client.post(path, headers=OWNER, json=authorized_turn(
                "other", [a], thread=handle["thread_id"])).status_code == 409
        finally:
            release.set()
        assert pending.result(timeout=10).json()["turn_id"] == handle["turn_id"]
        assert public(client, handle)["status"] == "answered"
        assert len(model.calls) == 1


def test_budget_drop_not_reported_as_retrieval_miss_and_partial_keeps_valid_paragraph(database, roots, monkeypatch):
    from noodlekb.workbench_chat_graph import search_in_scope

    class PartialModel(FakeModel):
        def invoke(self, task, data, *, guard):
            answer, usage = super().invoke(task, data, guard=guard)
            answer["paragraphs"].append({"text": "Unverified table claim", "evidence_ids": ["fake"]})
            answer["paragraphs"].append({"text": "Uncited assertion", "evidence_ids": []})
            return answer, usage

    with client_for(database, roots, ScriptedAgent("search_knowledge", PartialModel())) as client:
        a, _ = library(client, roots)
        handle = client.post(f"{BASE}/turns", headers=OWNER, json=authorized_turn("partial", [a])).json()
        result = public(client, handle)["result"]
        assert result["status"] == "partial" and len(result["paragraphs"]) == 1
        assert "paragraph_filtered" in result["limitations"]
        assert "Unverified table claim" not in str(result)
        assert "Uncited assertion" not in str(result)
        monkeypatch.setattr("noodlekb.workbench_chat_graph.search_in_scope",
                            lambda *args, **kwargs: search_in_scope(*args, **kwargs, budget=1))
        handle = client.post(f"{BASE}/turns", headers=OWNER, json=authorized_turn("budget", [a])).json()
        result = public(client, handle)["result"]
        assert result["status"] == "insufficient" and result["reason"] == "evidence_budget"

def test_folder_lookup_retry_replays_snapshot(database, roots):
    from test_note_api import create_note, note_body

    model = FakeModel()
    agent = ScriptedAgent("find_items", model, mode="lookup", keywords="Orchid", target="notes")
    with client_for(database, roots, agent) as client:
        service = client.app.state.service
        docs = {}
        for folder, value in (("A", "inside"), ("A-extra", "outside"), ("B", "other")):
            target = roots[0] / folder
            target.mkdir()
            (target / "source.md").write_text(f"# Orchid\n\nOrchid {value}.\n", encoding="utf-8")
            docs[folder] = service.sync_markdown(f"{folder}/source.md")
            create_note(client, note_body(docs[folder], key="orchid-"+folder, path=f"notes/{folder}/orchid.md") | {"title": f"Orchid {value}"})
        service.index_documents()
        req = authorized_turn("locate", question="找 Orchid 的笔记") | {
            "browse_scope": {"kind": "folder", "folder": "A"},
        }
        response = client.post(BASE + "/turns", headers=OWNER, json=req)
        assert response.status_code == 202, response.text
        first = response.json()
        result = public(client, first)
        assert result["status"] == "found", result
        assert [x["file_id"] for x in result["result"]["matches"]] == [docs["A"]["file_id"]]
        assert not model.calls
        (roots[0] / "A/new.md").write_text("# Orchid\n\nLater.\n", encoding="utf-8")
        service.sync_markdown("A/new.md")
        service.index_documents()
        retry = client.post(BASE + "/turns", headers=OWNER, json=req)
        assert retry.json() == result
        changed = req | {"browse_scope": {"kind": "folder", "folder": "B"}}
        assert client.post(BASE + "/turns", headers=OWNER, json=changed).status_code == 409
        follow = authorized_turn("explain", question="找 Orchid 并解释", thread=first["thread_id"]) | {
            "browse_scope": req["browse_scope"],
        }
        agent.step = dict(action="search_knowledge")
        asked = client.post(BASE + "/turns", headers=OWNER, json=follow)
        assert asked.status_code == 202, asked.text
        assert public(client, asked.json())["status"] == "answered"
        assert "outside" not in str(model.calls) and "other" not in str(model.calls)


def test_folder_lookup_never_admits_ungranted_cards(database, roots):
    model = FakeModel()
    with client_for(database, roots, model) as client:
        a, b = library(client, roots)
        actor = create_client(client, "lookup-reader")
        grant(client, "lookup-reader", a)
        req = authorized_turn("locate", question="找 Orchid") | {"browse_scope": {"kind": "all"}}
        response = client.post(BASE + "/turns", headers=actor, json=req)
        assert response.status_code == 403
        assert not model.calls
        with database.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(turns)) == 0
