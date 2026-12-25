"""Exercise the workbench entry with the shared G2 service and offline providers."""

from test_hybrid_search import SyntheticEmbeddings, indexed_documents
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_workbench_chat import BASE, ScriptedAgent, FakeModel, body, client_for, public
from test_workbench_session import SAME, login_with_models


def test_numeric_reasoning_only_on_supported_enhanced_comparisons():
    import json
    import httpx
    from noodlekb.answers import AnswerClient, AnswerConfig
    from noodlekb.workbench_chat_graph import AnswerClientModel

    calls = []
    def capture(request):
        body = json.loads(request.content)
        calls.append((body.get("thinking", {}).get("type"), body["max_tokens"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    def answer(question, evidence, mode, provider="deepseek", reasoning_limit=4096):
        config = AnswerConfig("test", "https://example.invalid", provider_id=provider,
                              model="deepseek-flash", review_max_output_tokens=reasoning_limit)
        client = AnswerClient(config, transport=httpx.MockTransport(capture))
        try:
            AnswerClientModel(client).invoke("answer", dict(question=question, evidence=[{"quote": evidence}],
                                                          retrieval_mode=mode), guard=lambda: None)
        finally:
            client.close()

    answer("哪一款更贵？", "甲 12 元，乙 8 元", "enhanced")
    answer("哪一款更贵？", "甲 12 元，乙 8 元", "fast")
    answer("教材标题是什么？", "第 2 章", "enhanced")
    answer("比较这两种材料", "纯棉和羊毛", "enhanced")
    answer("计算总价", "甲 12 元，乙 8 元", "enhanced", provider="openai-compatible")
    answer("计算总价", "甲 12 元，乙 8 元", "enhanced", reasoning_limit=None)
    assert calls == [("enabled", 4096), ("disabled", 1200), ("disabled", 1200),
                     ("disabled", 1200), (None, 1200), ("enabled", 1200)]


def test_enhanced_answers_read_the_rest_of_one_hit_page_and_follow_up_in_scope(database, roots, monkeypatch):
    from test_model_loop_pg import DecisionModel

    def choose(data):
        if data["observations"]:
            return {"action": "finish"}
        return next((s for s in data["allowed_outputs"] if "anchor" in s), {"action": "search_knowledge"})

    model = DecisionModel(choose)
    searches = []

    def search(service, actor, scope, query, preset, guard):
        guard()
        searches.append(query)
        hits = []
        if len(searches) == 1:
            ref = dict(zip(("file_id", "revision_id", "view_id"), scope[0]))
            hits = [dict(**ref, evidence_id="E1", quote="first evidence on page 2", locator={"page": 2})]
        return dict(evidence=hits, budget_limited=False,
                    retrieval=dict(mode=preset, status="matched" if hits else "no_results", complete=True))

    monkeypatch.setattr("noodlekb.workbench_chat_graph.search_preset_in_scope", search)
    with client_for(database, roots, model) as client:
        service = client.app.state.service
        login_with_models(client)
        docs = []
        for filename in ("book.pdf", "extra.pdf"):
            (roots[0] / filename).write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
            docs.append(complete(service, FakeParser(), service.sync_pdf(filename, allow_cloud=True)["job_id"]))

        def submit(key, q, thread=None, selected=docs[:1]):
            data = body(key, selected, q, thread) | dict(allow_query_cloud=True, allow_rerank_cloud=True,
                                                        allow_generation_cloud=True, preset="enhanced")
            response = client.post(f"{BASE}/turns", headers=SAME, json=data)
            assert response.status_code == 202
            return public(client, response.json())

        first = submit("first", "What is the evidence?")
        assert first["status"] == "answered"
        sent = model.reader.calls[-1][1]["evidence"]
        assert [r["quote"] for r in sent] == ["Chapter 2", "first evidence on page 2"]
        follow = submit("follow", "What about its title?", first["thread_id"])
        assert follow["status"] == "answered"
        assert {e["locator"]["page"] for e in follow["result"]["evidence"]} == {2}
        assert searches == ["What is the evidence?", "What about its title?"]
        assert submit("change", "What about its title?", first["thread_id"], docs)["status"] == "insufficient"
        assert submit("new", "What about its title?")["status"] == "insufficient"


def test_workbench_reuses_fast_only_with_query_consent(database, roots):
    model = FakeModel()
    agent = ScriptedAgent("search_knowledge", model)
    with client_for(database, roots, agent) as client:
        service = client.app.state.service
        provider = SyntheticEmbeddings(service)
        provider.install()
        provider.vectors = {"SEMANTIC": (1.0, 0.0), "LEXICAL": (0.0, 1.0)}
        docs = indexed_documents(service, {
            "orchid.md": "# Orchid\n\nOrchid LEXICAL.\n",
            "match.md": "# Botanical\n\nSEMANTIC treatment.\n",
            "outside.md": "# Hidden\n\nSEMANTIC restricted evidence.\n",
        })
        scope = [docs["orchid.md"], docs["match.md"]]
        login_with_models(client)
        provider.calls.clear()

        def submit(key, question, *, consent=False, thread=None, selected=scope):
            response = client.post(f"{BASE}/turns", headers=SAME,
                json=body(key, selected, question, thread) | {"allow_query_cloud": consent, "allow_generation_cloud": True})
            assert response.status_code == 202, response.text
            handle = response.json()
            return handle, public(client, handle)["result"]

        query = "Explain Orchid?"
        _, lexical = submit("lexical", query)
        assert {row["file_id"] for row in lexical["evidence"]} == {scope[0]["file_id"]}
        assert provider.calls == []

        handle, fast = submit("fast", query, consent=True)
        assert fast["status"] == "answered"
        assert fast["retrieval"] == {"mode": "fast", "status": "matched", "complete": True}
        assert {row["file_id"] for row in fast["evidence"]} == {scope[1]["file_id"]}
        assert {row["revision_id"] for row in fast["evidence"]} == {scope[1]["revision_id"]}
        assert all(row["locator"]["line_start"] >= 1 for row in fast["evidence"])
        assert [request["input"] for request in provider.calls] == [[query]]

        submit("fast", query, consent=True)
        assert len(provider.calls) == 1
        conflict = client.post(f"{BASE}/turns", headers=SAME, json=body("fast", scope, query) | {"allow_generation_cloud": True})
        assert conflict.status_code == 409

        query2 = "What about the other one?"
        _, followup = submit("followup", query2, consent=True, thread=handle["thread_id"])
        assert followup["retrieval"]["mode"] == "fast"
        assert provider.calls[-1]["input"] == [query2]

        before = len(model.calls)
        agent.step = dict(action="find_items", mode="lookup", keywords="Orchid")
        _, lookup = submit("lookup", "找 Orchid", consent=True)
        assert lookup["status"] == "found" and len(model.calls) == before
        assert len(provider.calls) == 2
        agent.step = dict(action="search_knowledge")

        # A failed explicit cloud request must never turn into a lexical answer.
        provider.fail = True
        _, failure = submit("failure", query, consent=True)
        assert failure["reason"] == "EMBEDDING_PROVIDER_HTTP_ERROR" and "evidence" not in failure
        sent = len(provider.calls)
        service.allow_query_cloud = False
        _, disabled = submit("disabled", query, consent=True)
        assert disabled["reason"] == "EMBEDDING_NOT_AUTHORIZED"
        assert len(provider.calls) == sent

        service.allow_query_cloud = True
        old = scope[0]
        (roots[0] / "orchid.md").write_text("# Orchid\n\nOrchid revised.\n", encoding="utf-8")
        revised = service.sync_markdown("orchid.md")
        service.index_documents()
        _, stale = submit("stale", query, consent=True, selected=[old])
        assert stale["reason"] == "WORKBENCH_SCOPE_CHANGED"
        _, unindexed = submit("unindexed", query, consent=True, selected=[revised])
        assert unindexed["reason"] == "VECTOR_INDEX_NOT_READY"
        assert len(provider.calls) == sent

        provider.fail = False
        _, partial = submit("partial", query, consent=True, selected=[revised, scope[1]])
        assert partial["retrieval"] == {"mode": "fast", "status": "matched", "complete": False}
        assert partial["status"] == "partial"
        assert {row["file_id"] for row in partial["evidence"]} == {scope[1]["file_id"]}
        assert provider.calls[-1]["input"] == [query]

        (roots[0] / "lecture.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        pdf = complete(service, FakeParser(), service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
        before = len(provider.calls), len(model.calls)
        agent.step = dict(action="read_content", mode="page", page=1)
        _, page = submit("direct-page", "Read page 1", consent=True, selected=[pdf])
        assert page["page_only"] and page["physical_page"] == 1
        assert all(row["revision_id"] == pdf["revision_id"] for row in page["evidence"])
        assert (len(provider.calls), len(model.calls)) == before


def test_enhanced_uses_selected_units_only_and_checks_turn_before_egress(database, roots):
    from test_part_evidence import Choices, choice
    from test_part_retrieval import Ranker
    from test_rag_search import FakePlanning

    model = FakeModel()
    with client_for(database, roots, ScriptedAgent("search_knowledge", model)) as client:
        service = client.app.state.service
        provider = SyntheticEmbeddings(service)
        provider.install()
        docs = indexed_documents(service, {
            "a.md": "needle alpha", "b.md": "needle beta", "c.md": "needle private",
        })
        provider.calls.clear()
        service.planning_client = FakePlanning()
        service.rerank_client = Ranker()
        service.answer_client = Choices({"needle": choice(["E2"], "partial")})
        service.allow_translation_cloud = service.allow_generation_cloud = service.allow_rerank_cloud = True
        login_with_models(client)
        data = body("multi", [docs["a.md"], docs["b.md"]], "What is a needle?") | dict(
            allow_query_cloud=True, allow_rerank_cloud=True, allow_generation_cloud=True, preset="enhanced")

        def submit(**overrides):
            return client.post(f"{BASE}/turns", headers=SAME, json=data | overrides)

        for field in ("allow_query_cloud", "allow_rerank_cloud", "allow_generation_cloud"):
            assert submit(**{field: False}).status_code == 403
        assert submit(preset="fast", allow_query_cloud=False).status_code == 403
        assert not service.planning_client.calls and not provider.calls
        result = public(client, submit().json())["result"]
        assert result["status"] == "partial"
        assert result["retrieval"]["mode"] == "enhanced"
        assert [row["evidence_id"] for row in result["evidence"]] == ["E2"]
        assert [row["id"] for row in model.calls[-1][1]["evidence"]] == ["E2"]
        assert all("private" not in doc for doc in service.rerank_client.calls[0][1])
        assert submit(preset="fast", allow_rerank_cloud=False).status_code == 409
        assert len(service.planning_client.calls) == len(provider.calls) == 1

        # Change a revision between query planning and embedding. Snapshot alone would leak stale text.
        def revise():
            (roots[0] / "a.md").write_text("new version", encoding="utf-8")
            service.sync_markdown("a.md")
        service.planning_client.change = revise
        changed = public(client, submit(client_turn_id="stale").json())["result"]
        assert changed["reason"] == "WORKBENCH_SCOPE_CHANGED"
        assert len(provider.calls) == len(service.rerank_client.calls) == 1


def test_auto_delegation_is_scoped_to_one_submission_and_rechecked(database, roots, monkeypatch):
    from test_model_loop_pg import DecisionModel
    from test_workbench_chat import library

    def choose(data):
        if data["observations"]:
            return {"action": "finish"}
        return {"action": "search_knowledge", "mode": "enhanced"}

    model = DecisionModel(choose)
    calls = []
    def capture(service, actor, scope, query, preset, guard):
        guard()
        calls.append((query, preset))
        return dict(evidence=[], budget_limited=False, retrieval=dict(mode=preset, status="no_results"))

    monkeypatch.setattr("noodlekb.workbench_chat_graph.search_preset_in_scope", capture)
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        doc, _ = library(client, roots)
        service.allow_query_cloud = service.allow_generation_cloud = True
        service.allow_translation_cloud = service.allow_rerank_cloud = True
        service.planning_client = service.rerank_client = service.answer_client = object()
        data = body("choice", [doc], "对比两种做法") | dict(
            preset="auto", allow_query_cloud=True, allow_generation_cloud=True, allow_rerank_cloud=True)
        def submit(**changes):
            return client.post(f"{BASE}/turns", headers=SAME, json=data | changes)

        assert submit(allow_query_cloud=False).status_code == 403
        assert public(client, submit().json())["result"]["retrieval"]["mode"] == "enhanced"
        assert public(client, submit().json())["status"] == "insufficient"
        for change in (dict(preset="fast"), dict(preset="enhanced"), dict(allow_rerank_cloud=False)):
            assert submit(**change).status_code == 409
        for key in ("no_grant", "provider_disabled"):
            service.allow_rerank_cloud = key == "no_grant"
            handle = submit(client_turn_id=key, allow_rerank_cloud=key != "no_grant").json()
            assert public(client, handle)["result"]["reason"] == "CHAT_MODEL_CONTRACT"
        assert calls == [(data["text"], "enhanced")]


def test_exact_history_before_window_and_original_markdown_after_a_long_detour(database, roots, monkeypatch):
    from noodlekb.access import OWNER
    from noodlekb.workbench_chat_store import ChatStore
    from test_model_loop_pg import DecisionModel
    from test_workbench_chat import KEYS, library

    def choose(data):
        if data["observations"]:
            return {"action": "finish"}
        return dict(action="search_knowledge", mode="enhanced", anchor=1)

    model = DecisionModel(choose)
    def search(service, actor, scope, query, preset, guard):
        guard()
        assert query == "先前那个例子的具体数值呢？"
        return dict(evidence=[], budget_limited=False,
                    retrieval=dict(mode=preset, status="no_results", complete=True))
    monkeypatch.setattr("noodlekb.workbench_chat_graph.search_preset_in_scope", search)
    with client_for(database, roots, model) as client:
        login_with_models(client)
        service = client.app.state.service
        a, b = library(client, roots)
        service.allow_generation_cloud = service.allow_translation_cloud = service.allow_rerank_cloud = True
        service.planning_client = service.rerank_client = service.answer_client = object()
        store = ChatStore(database)
        thread = None
        for i in range(11):
            doc = a if not i else b
            source = {k: doc[k] for k in KEYS}
            turn, token = store.submit(OWNER, thread, f"past{i}", "初始问题" if not i else "无关资料",
                                       (tuple(source.values()),))
            thread = turn["thread_id"]
            result = dict(paragraphs=[dict(text="有误的旧结论")],
                          evidence=[dict(source, locator=dict(line_start=3, line_end=3), quote="旧引文")])
            assert store.advance(OWNER, turn["turn_id"], token, "answered", result=result)
        data = body("recall", [a], "先前那个例子的具体数值呢？", thread) | dict(
            preset="auto", allow_query_cloud=True, allow_generation_cloud=True, allow_rerank_cloud=True)
        handle = client.post(f"{BASE}/turns", headers=SAME, json=data).json()
        result = public(client, handle)["result"]
        assert result["status"] == "answered", result
        assert result["trace"]["context"]["scanned"] == 1
        assert "无关资料" not in str(model.steps) and "旧引文" not in str(model.steps)
        assert result["evidence"][0]["quote"].strip() == "Orchid alpha 41.0."
        assert result["evidence"][0]["locator"] == {"line_start": 3, "line_end": 3}
        before = len(model.steps)
        (roots[0] / "a.md").write_text("# 更新", encoding="utf8")
        service.sync_markdown("a.md")
        stale = client.post(f"{BASE}/turns", headers=SAME, json=data | {"client_turn_id": "stale"}).json()
        assert public(client, stale)["result"]["reason"] == "WORKBENCH_SCOPE_CHANGED"
        assert len(model.steps) == before
