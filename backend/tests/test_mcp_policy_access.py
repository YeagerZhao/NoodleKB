"""MCP authorization uses trusted profiles; providers are local substitutes."""
from noodlekb.mcp_policy import parse_profiles
from noodlekb.source_refs import make_source_ref, parse_source_ref
from test_hybrid_search import hybrid_service
from test_read_access import OWNER, create_client, grant, rpc
from test_search_api import structured
from test_search_presets import prepared


def profile(client, name="reader", default="fast"):
    client.app.state.mcp_profiles = parse_profiles({name: {
        "allowed_presets": ["local_bm25", "fast", "enhanced"], "default_preset": default}})


def test_mcp_cloud_profile_never_bypasses_global_policy_or_source_grants(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service)
    a, b = create_client(client, "reader"), create_client(client, "other")
    profile(client)
    doc = next(iter(docs.values()))
    grant(client, "reader", doc)
    for actor_headers in (OWNER, b):
        result = rpc(client, actor_headers, "tools/call", {"name": "search", "arguments": {
            "query": "needle", "preset": "fast"}}).json()["result"]
        assert result.get("isError") and "MCP_PRESET_NOT_ALLOWED" in str(result)
    service.allow_query_cloud = False
    denied = rpc(client, a, "tools/call", {"name": "search", "arguments": {"query": "needle"}}).json()["result"]
    assert denied.get("isError") and "EMBEDDING_NOT_AUTHORIZED" in str(denied)
    assert embeddings.calls == translations == reranks == []
    service.allow_query_cloud = True
    result = rpc(client, a, "tools/call", {"name": "search", "arguments": {"query": "needle"}}).json()["result"]
    assert not result.get("isError")
    evidence, = structured(result)["evidence"]
    assert set(evidence) == {"text", "source_name", "source_ref"}
    assert parse_source_ref(evidence["source_ref"])["file_id"] == doc["file_id"]
    # The same locator conveys no grant to another client.
    denied = rpc(client, b, "tools/call", {"name": "read_source", "arguments": {
        "source_ref": evidence["source_ref"]}}).json()["result"]
    assert denied.get("isError") and evidence["text"] not in str(denied)
    assert service.answer_client.calls == []


def test_profile_revoked_before_send_makes_zero_embedding_calls(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service)
    a = create_client(client, "reader")
    for doc in docs.values():
        grant(client, "reader", doc)
    profile(client)
    original_hook = service.embedding_before_send
    def revoke(*args):
        client.app.state.mcp_profiles = parse_profiles({})
    service.embedding_before_send = revoke
    result = rpc(client, a, "tools/call", {"name": "search", "arguments": {
        "query": "needle", "preset": "fast"}}).json()["result"]
    assert result.get("isError") and "EMBEDDING_NOT_AUTHORIZED" in str(result)
    assert embeddings.calls == translations == reranks == []
    assert service.embedding_before_send is revoke
    service.embedding_before_send = original_hook


def test_mcp_fixed_old_source_and_explicit_location_remain_authorized(hybrid_service):
    client, service, _, docs, _, _ = prepared(hybrid_service,
        documents={"old.md": "# Old\n\nold evidence.\n"})
    doc = docs["old.md"]
    a = create_client(client, "reader")
    grant(client, "reader", doc)
    ref = make_source_ref(doc["file_id"], doc["revision_id"], doc["view_id"], {"line_start": 1, "line_end": 3})
    (service.knowledge_root / "old.md").write_text("# New\n\nnew evidence.\n", encoding="utf-8")
    newer = service.sync_markdown("old.md")
    result = rpc(client, a, "tools/call", {"name": "read_source", "arguments": {
        "source_ref": ref, "location": {"line_start": 3, "line_end": 3}}}).json()["result"]
    assert not result.get("isError")
    body = structured(result)
    assert body["text"].strip() == "old evidence."
    assert parse_source_ref(body["source_ref"]) == {k: doc[k] for k in ("file_id", "revision_id", "view_id")} | {"line_start": 3, "line_end": 3}
    new_ref = make_source_ref(newer["file_id"], newer["revision_id"], newer["view_id"], {"line_start": 1, "line_end": 3})
    denied = rpc(client, a, "tools/call", {"name": "read_source", "arguments": {"source_ref": new_ref}}).json()["result"]
    assert denied.get("isError")
    grant(client, "reader", doc, allowed=False)
    assert rpc(client, a, "tools/call", {"name": "read_source", "arguments": {"source_ref": ref}}).json()["result"].get("isError")
