"""Exercise the workbench entry with real G2 SQL/RRF and an offline provider."""

from test_hybrid_search import SyntheticEmbeddings, indexed_documents
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER_KEY
from test_workbench_chat import BASE, FakeModel, body, client_for, public
from test_workbench_session import SAME, login


def test_workbench_reuses_hybrid_with_query_only_consent(database, roots):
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

        handle, hybrid = submit("hybrid", query, consent=True)
        assert hybrid["status"] == "answered"
        assert hybrid["retrieval"] == {"mode": "hybrid", "complete": True}
        assert {row["file_id"] for row in hybrid["evidence"]} == {doc["file_id"] for doc in scope}
        assert {row["revision_id"] for row in hybrid["evidence"]} == {doc["revision_id"] for doc in scope}
        assert all(row["locator"]["line_start"] >= 1 for row in hybrid["evidence"])
        assert [request["input"] for request in provider.calls] == [[query]]

        submit("hybrid", query, consent=True)
        assert len(provider.calls) == 1
        conflict = client.post(f"{BASE}/turns", headers=SAME, json=body("hybrid", scope, query))
        assert conflict.status_code == 409

        _, followup = submit("rewritten", "What about the other one?", consent=True,
                             thread=handle["thread_id"])
        assert followup["retrieval"] == {"mode": "lexical", "reason": "rewritten_query_local"}
        assert len(provider.calls) == 1

        before = len(model.calls)
        _, lookup = submit("lookup", "找 Orchid", consent=True)
        assert lookup["status"] == "found" and len(model.calls) == before
        assert len(provider.calls) == 1

        # Provider failure is visible but still permits local, scoped evidence.
        provider.fail = True
        _, fallback = submit("fallback", query, consent=True)
        assert fallback["retrieval"] == {"mode": "lexical", "reason": "embedding_request_failed"}
        assert {row["file_id"] for row in fallback["evidence"]} == {scope[0]["file_id"]}
        sent = len(provider.calls)
        service.allow_query_cloud = False
        _, disabled = submit("disabled", query, consent=True)
        assert disabled["retrieval"] == {"mode": "lexical", "reason": "embedding_unavailable"}
        assert len(provider.calls) == sent

        service.allow_query_cloud = True
        old = scope[0]
        (roots[0] / "orchid.md").write_text("# Orchid\n\nOrchid revised.\n", encoding="utf-8")
        revised = service.sync_markdown("orchid.md")
        service.index_documents()
        _, stale = submit("stale", query, consent=True, selected=[old])
        assert stale["reason"] == "WORKBENCH_SCOPE_CHANGED"
        _, unindexed = submit("unindexed", query, consent=True, selected=[revised])
        assert unindexed["retrieval"] == {"mode": "lexical", "reason": "no_indexed_vectors"}
        assert len(provider.calls) == sent

        provider.fail = False
        _, partial = submit("partial", query, consent=True, selected=[revised, scope[1]])
        assert partial["retrieval"] == {"mode": "hybrid", "complete": False}
        assert {row["file_id"] for row in partial["evidence"]} == {revised["file_id"], scope[1]["file_id"]}
        assert provider.calls[-1]["input"] == [query]

        (roots[0] / "lecture.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        pdf = complete(service, FakeParser(), service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
        before = len(provider.calls), len(model.calls)
        _, page = submit("direct-page", "Read page 1", consent=True, selected=[pdf])
        assert page["page_only"] and page["physical_page"] == 1
        assert all(row["revision_id"] == pdf["revision_id"] for row in page["evidence"])
        assert (len(provider.calls), len(model.calls)) == before
