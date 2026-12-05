"""HTTP and MCP use one authorized hybrid-search contract and real SQL."""

from fastapi.testclient import TestClient

from test_hybrid_search import SyntheticEmbeddings
from test_read_access import OWNER, app_for, create_client, grant, rpc
from test_search_api import structured
from noodlekb.source_refs import make_source_ref, parse_source_ref


def semantic_result(value):
    """Provider timing is observed per request; evidence and scores must match."""
    if isinstance(value, dict):
        return {key: semantic_result(item) for key, item in value.items()
                if key != "embedding_seconds"}
    if isinstance(value, list):
        return [semantic_result(item) for item in value]
    return value


def test_http_mcp_modes_and_fixed_reads_have_the_same_semantics(database, roots):
    knowledge, _ = roots
    (knowledge / "courses").mkdir()
    (knowledge / "courses/guide.md").write_text(
        "# Margin\n\nA margin separates the synthetic classes.\n", encoding="utf-8",
    )
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        provider = SyntheticEmbeddings(service)
        provider.install()
        document = service.sync_markdown("courses/guide.md")
        reader = create_client(client, "hybrid-reader")
        grant(client, "hybrid-reader", document)
        assert client.post("/v1/index", headers=OWNER, json={}).status_code == 200
        built = client.post("/v1/index/embeddings", headers=OWNER,
                            json={"prefix": "courses", "allow_cloud": True})
        assert built.status_code == 200 and built.json()["indexed_count"] == 1
        assert built.json()["errors"] == []

        for mode in ("lexical", "vector", "hybrid"):
            arguments = {"query": "margin", "prefix": "courses", "kind": "MARKDOWN",
                         "top_k": 1, "mode": mode, "allow_cloud": True}
            before = len(provider.calls)
            http = client.get("/v1/search", headers=reader, params=arguments)
            assert http.status_code == 200 and http.headers["cache-control"] == "no-store"
            body = http.json()
            mcp_response = rpc(client, reader, "tools/call", {
                "name": "search", "arguments": arguments,
            })
            assert mcp_response.status_code == 200
            mcp = mcp_response.json()["result"]
            assert mcp.get("isError") is True  # Legacy controls are HTTP-only.
            assert body["requested_mode"] == mode and body["actual_mode"] == mode
            assert body["degraded_reason"] is None
            assert len(provider.calls) - before == (0 if mode == "lexical" else 1)
            hit, = body["matches"]
            for key in ("file_id", "revision_id", "view_id"):
                assert hit[key] == document[key]
                assert hit["read_args"][key] == document[key]

            read_arguments = hit["read_args"]
            via_http = client.get(f'/v1/files/{hit["file_id"]}/read', headers=reader,
                                  params={key: value for key, value in read_arguments.items()
                                          if key != "file_id"})
            assert via_http.status_code == 200
            via_mcp = rpc(client, reader, "tools/call", {
                "name": "read_source", "arguments": {"source_ref": make_source_ref(
                    hit["file_id"], hit["revision_id"], hit["view_id"],
                    {k: v for k, v in read_arguments.items() if k in {"page", "line_start", "line_end"}})},
            }).json()["result"]
            assert not via_mcp.get("isError")
            assert structured(via_mcp)["text"] == via_http.json()["text"]
            assert all(parse_source_ref(structured(via_mcp)["source_ref"])[k] == document[k]
                       for k in ("file_id", "revision_id", "view_id"))
            assert hit["text"] in via_http.json()["text"]
            assert via_http.json()["revision_id"] == document["revision_id"]
            assert via_http.json()["view_id"] == document["view_id"]

        for local_policy, request_permission in ((True, False), (False, True)):
            service.allow_query_cloud = local_policy
            for mode in ("vector", "hybrid"):
                before = len(provider.calls)
                arguments = {"query": "margin", "mode": mode,
                             "allow_cloud": request_permission}
                refused = client.get("/v1/search", headers=reader, params=arguments)
                assert refused.status_code == 403
                assert refused.json()["code"] == "EMBEDDING_NOT_AUTHORIZED"
                mcp = rpc(client, reader, "tools/call", {
                    "name": "search", "arguments": arguments,
                }).json()["result"]
                assert mcp.get("isError") is True
                assert "Unexpected keyword" in str(mcp) or "Extra inputs" in str(mcp)
                assert len(provider.calls) == before


def test_embedding_index_endpoint_requires_owner_and_explicit_permission(database, roots):
    knowledge, _ = roots
    (knowledge / "guide.md").write_text(
        "# Public fixture\n\nSynthetic margin evidence.\n", encoding="utf-8",
    )
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        provider = SyntheticEmbeddings(service)
        provider.install()
        document = service.sync_markdown("guide.md")
        reader = create_client(client, "index-reader")
        grant(client, "index-reader", document)
        assert client.post("/v1/index", headers=OWNER, json={}).status_code == 200

        anonymous = client.post("/v1/index/embeddings", json={"allow_cloud": True})
        assert anonymous.status_code == 401
        forbidden = client.post("/v1/index/embeddings", headers=reader,
                                json={"allow_cloud": True})
        assert forbidden.status_code == 403 and forbidden.json()["code"] == "OWNER_REQUIRED"
        no_permission = client.post("/v1/index/embeddings", headers=OWNER, json={})
        assert no_permission.status_code == 403
        assert no_permission.json()["code"] == "EMBEDDING_NOT_AUTHORIZED"
        assert provider.calls == []

        allowed = client.post("/v1/index/embeddings", headers=OWNER,
                              json={"allow_cloud": True})
        assert allowed.status_code == 200
        assert allowed.json()["indexed_count"] == 1 and allowed.json()["errors"] == []
        assert provider.calls
