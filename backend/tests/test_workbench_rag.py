"""Exercise the workbench entry with the shared G2 service and offline providers."""

from test_hybrid_search import SyntheticEmbeddings, indexed_documents
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER_KEY
from test_workbench_chat import BASE, FakeModel, body, client_for, public
from test_workbench_session import SAME, login


def test_workbench_reuses_fast_with_query_only_consent(database, roots):
    model = FakeModel()
    with client_for(database, roots, model) as client:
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
        login(client, OWNER_KEY)
        provider.calls.clear()

        def submit(key, question, *, consent=False, thread=None, selected=scope):
            response = client.post(f"{BASE}/turns", headers=SAME,
                json=body(key, selected, question, thread) | {"allow_query_cloud": consent})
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
        conflict = client.post(f"{BASE}/turns", headers=SAME, json=body("fast", scope, query))
        assert conflict.status_code == 409

        _, followup = submit("rewritten", "What about the other one?", consent=True,
                             thread=handle["thread_id"])
        assert followup["retrieval"] == {"mode": "lexical", "reason": "rewritten_query_local"}
        assert len(provider.calls) == 1

        before = len(model.calls)
        _, lookup = submit("lookup", "找 Orchid", consent=True)
        assert lookup["status"] == "found" and len(model.calls) == before
        assert len(provider.calls) == 1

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
        _, page = submit("direct-page", "Read page 1", consent=True, selected=[pdf])
        assert page["page_only"] and page["physical_page"] == 1
        assert all(row["revision_id"] == pdf["revision_id"] for row in page["evidence"])
        assert (len(provider.calls), len(model.calls)) == before


def test_enhanced_uses_selected_units_only_and_checks_turn_before_egress(database, roots):
    from test_part_evidence import Choices, choice
    from test_part_retrieval import Ranker
    from test_rag_search import FakePlanning

    model = FakeModel()
    with client_for(database, roots, model) as client:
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
        login(client, OWNER_KEY)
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
