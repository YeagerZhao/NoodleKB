"""Single-search MCP policies and request-local grants; no real provider traffic."""
import json
from noodlekb.mcp_policy import parse_profiles
from noodlekb.source_refs import parse_source_ref
from test_hybrid_search import hybrid_service
from test_read_access import OWNER, create_client, grant, rpc
from test_search_api import structured
from test_search_presets import prepared
from test_rag_search import FakeSelection, FakePlanning


class PartSelection(FakeSelection):
    def generate(self, messages, *, before_send):
        evidence = json.loads(messages[-1]["content"])["evidence"]
        self.payload = {"status": "matched", "selected_ids": [evidence[0]["id"]]}
        return super().generate(messages, before_send=before_send)


def enhanced_providers(service):
    service.answer_client, service.planning_client = PartSelection(), FakePlanning()


def profile(client, name="reader", default="fast", evidence=True):
    client.app.state.mcp_profiles = parse_profiles({name: {
        "allowed_presets": ["fast", "enhanced"], "default_preset": default,
        "allow_evidence_cloud": evidence}})


def call(client, headers, **kwargs):
    return rpc(client, headers, "tools/call", {"name": "NoodleKB_Search", "arguments": {"query": "needle", **kwargs}}).json()["result"]


def test_mcp_profile_never_bypasses_global_policy_or_source_grants(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service)
    service.answer_client = FakeSelection()
    a, b = create_client(client, "reader"), create_client(client, "other")
    profile(client)
    doc = next(iter(docs.values()))
    grant(client, "reader", doc)
    for headers in (OWNER, b):
        result = call(client, headers, preset="enhanced")
        assert result.get("isError") and "MCP_PRESET_NOT_ALLOWED" in str(result)
    service.allow_query_cloud = False
    denied = call(client, a)
    assert denied.get("isError") and "EMBEDDING_NOT_AUTHORIZED" in str(denied)
    assert embeddings.calls == translations == reranks == service.answer_client.calls == []
    service.allow_query_cloud = True
    result = call(client, a)
    assert not result.get("isError")
    evidence, = structured(result)["results"]
    assert structured(result)["status"] == "matched"
    assert set(evidence) == {"text", "question_ids", "source_path", "source_ref"}
    assert evidence["question_ids"] == [1] and service.answer_client.calls == []
    assert parse_source_ref(evidence["source_ref"])["file_id"] == doc["file_id"]
    profile(client, name="other")  # Cloud consent does not grant any source documents.
    other = call(client, b)
    assert not other.get("isError") and structured(other) == {"preset": "fast", "status": "no_results", "questions": ["needle"], "results": []}
    identity = parse_source_ref(evidence["source_ref"])
    denied = client.get(f'/v1/files/{identity["file_id"]}/read', headers=b,
        params={k: v for k, v in identity.items() if k != "file_id"})
    assert denied.status_code == 404 and evidence["text"] not in denied.text


def test_profile_changes_apply_to_next_request_without_shared_hook_mutation(hybrid_service):
    client, service, embeddings, docs, _, _ = prepared(hybrid_service)
    enhanced_providers(service)
    a = create_client(client, "reader")
    for doc in docs.values():
        grant(client, "reader", doc)
    profile(client)
    def change_profile(*args):
        client.app.state.mcp_profiles = parse_profiles({})
    service.embedding_before_send = change_profile
    first = call(client, a, preset="enhanced")
    assert not first.get("isError") and structured(first)["status"] == "matched"
    count = len(embeddings.calls)
    second = call(client, a, preset="enhanced")
    assert second.get("isError") and "MCP_PRESET_NOT_ALLOWED" in str(second)
    assert len(embeddings.calls) == count and service.embedding_before_send is change_profile


def test_revocation_after_scope_capture_affects_next_request(hybrid_service):
    client, service, embeddings, docs, _, _ = prepared(hybrid_service)
    service.answer_client = FakeSelection()
    a = create_client(client, "reader")
    doc = next(iter(docs.values()))
    grant(client, "reader", doc)
    profile(client)
    def revoke(*args):
        grant(client, "reader", doc, allowed=False)
    service.embedding_before_send = revoke
    first = call(client, a)
    assert not first.get("isError") and structured(first)["results"]
    count = len(embeddings.calls)
    second = call(client, a)
    assert not second.get("isError") and structured(second) == {"preset": "fast", "status": "no_results", "questions": ["needle"], "results": []}
    assert len(embeddings.calls) == count and service.answer_client.calls == []


def test_evidence_body_egress_requires_explicit_client_and_global_permission(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service)
    enhanced_providers(service)
    a = create_client(client, "reader")
    grant(client, "reader", next(iter(docs.values())))
    for configured, globally in ((False, True), (True, False)):
        profile(client, evidence=configured)
        service.allow_generation_cloud = globally
        result = call(client, a, preset="enhanced")
        assert result.get("isError")
        assert embeddings.calls == translations == reranks == service.answer_client.calls == []
    profile(client)
    service.allow_generation_cloud = True
    service.answer_before_send = lambda *_: False
    result = call(client, a, preset="enhanced")
    assert result.get("isError") and service.answer_client.calls == []


def test_fixed_historical_reads_remain_http_only_and_respect_grants(hybrid_service):
    client, service, _, docs, _, _ = prepared(hybrid_service,
        documents={"old.md": "# Old\n\nold evidence.\n"})
    doc = docs["old.md"]
    a = create_client(client, "reader")
    grant(client, "reader", doc)
    (service.knowledge_root / "old.md").write_text("# New\n\nnew evidence.\n", encoding="utf-8")
    newer = service.sync_markdown("old.md")
    route = f'/v1/files/{doc["file_id"]}/read'
    args = {"revision_id": doc["revision_id"], "view_id": doc["view_id"], "line_start": 3, "line_end": 3}
    result = client.get(route, headers=a, params=args)
    assert result.status_code == 200 and result.json()["text"].strip() == "old evidence."
    denied = client.get(route, headers=a, params={"revision_id": newer["revision_id"], "view_id": newer["view_id"]})
    assert denied.status_code == 404
    grant(client, "reader", doc, allowed=False)
    assert client.get(route, headers=a, params=args).status_code == 404


def test_mcp_provider_failure_reports_stage_and_attempts_without_fallback(hybrid_service):
    client, service, embeddings, docs, translations, reranks = prepared(hybrid_service)
    service.answer_client = FakeSelection()
    actor = create_client(client, "reader")
    grant(client, "reader", next(iter(docs.values())))
    profile(client)
    embeddings.fail = True
    result = call(client, actor)
    assert result.get("isError") is True
    message = str(result)
    assert "EMBEDDING_PROVIDER_HTTP_ERROR" in message
    assert "查询向量失败" in message and "HTTP=503" in message and "尝试=2" in message
    assert "synthetic provider private response" not in message
    assert "no_match" not in message and "results" not in message
    assert len(embeddings.calls) == 2
    assert translations == reranks == service.answer_client.calls == []
