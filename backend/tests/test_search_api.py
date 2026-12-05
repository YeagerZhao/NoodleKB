"""One shared search contract through HTTP and a real MCP protocol exchange."""
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.errors import KnowledgeError
from noodlekb.models import FileRevision, KnowledgeChunk
from noodlekb.source_refs import parse_source_ref

from fastapi.testclient import TestClient

from test_read_access import OWNER, app_for, create_client, grant, rpc


def structured(result):
    if "structuredContent" in result:
        return result["structuredContent"]
    return json.loads(next(item["text"] for item in result["content"] if item["type"] == "text"))


def test_http_mcp_search_and_fixed_read_share_authorization(database, roots):
    knowledge, _ = roots
    (knowledge / "courses").mkdir()
    (knowledge / "courses/svm.md").write_text("# SVM\n\n软间隔使用松弛变量，参数 C 控制误分类惩罚。\n", encoding="utf-8")
    with TestClient(app_for(database, roots)) as client:
        doc = client.app.state.service.sync_markdown("courses/svm.md")
        a = create_client(client, "codex")
        b = create_client(client, "other")
        grant(client, "codex", doc)
        assert client.get("/v1/search", params={"query": "软间隔"}).status_code == 401
        assert client.post("/v1/index", headers=a, json={}).status_code == 403
        assert client.get("/v1/search", headers=a, params={"query": "软间隔"}).json()["matches"] == []
        built = client.post("/v1/index", headers=OWNER, json={})
        assert built.status_code == 200 and built.json()["indexed_count"] == 1
        http = client.get("/v1/search", headers=a, params={"query": "软间隔", "prefix": "courses"})
        assert http.status_code == 200 and http.headers["cache-control"] == "no-store"
        body = http.json()
        assert body["matches"] and body["matches"][0]["file_id"] == doc["file_id"]
        via_mcp = rpc(client, a, "tools/call", {"name": "search", "arguments": {"query": "软间隔", "prefix": "courses"}}).json()["result"]
        assert not via_mcp.get("isError")
        evidence, = structured(via_mcp)["evidence"]
        assert set(evidence) == {"text", "source_name", "source_ref"}
        identity = parse_source_ref(evidence["source_ref"])
        assert all(identity[key] == doc[key] for key in ("file_id", "revision_id", "view_id"))
        fixed = rpc(client, a, "tools/call", {"name": "read_source", "arguments": {"source_ref": evidence["source_ref"]}}).json()["result"]
        assert not fixed.get("isError") and evidence["text"] in structured(fixed)["text"]
        hit = body["matches"][0]
        read_args = {key: value for key, value in hit["read_args"].items() if key != "file_id"}
        read = client.get(f'/v1/files/{hit["file_id"]}/read', headers=a, params=read_args).json()
        assert hit["text"] in read["text"] and read["view_id"] == hit["view_id"]
        assert client.get("/v1/search", headers=b, params={"query": "软间隔"}).json()["matches"] == []
        grant(client, "codex", doc, allowed=False)
        assert structured(rpc(client, a, "tools/call", {"name": "search", "arguments": {"query": "软间隔"}}).json()["result"])["evidence"] == []


def test_search_request_limits_are_consistent(database, roots):
    with TestClient(app_for(database, roots)) as client:
        for params in ({"query": " "}, {"query": "x" * 513}, {"query": "SVM", "top_k": 21}, {"query": "SVM", "prefix": "../"}):
            assert client.get("/v1/search", headers=OWNER, params=params).status_code in (403, 422)
            result = rpc(client, OWNER, "tools/call", {"name": "search", "arguments": params}).json()["result"]
            assert result["isError"] is True


@pytest.mark.parametrize("failure, code, status", [
    ("missing", "EVIDENCE_UNAVAILABLE", 503),
    ("corrupt", "EVIDENCE_UNAVAILABLE", 503),
    ("mismatch", "INDEX_EVIDENCE_MISMATCH", 409),
    ("unavailable", "SERVICE_NOT_READY", 503),
])
def test_http_mcp_evidence_errors_are_explicit_and_do_not_leak(database, roots, monkeypatch, failure, code, status):
    knowledge, data = roots
    private_body = "SVM synthetic private sentence"
    (knowledge / "private-guide.md").write_text("# SVM\n" + private_body, encoding="utf-8")
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        saved = service.sync_markdown("private-guide.md")
        authorized = create_client(client, "allowed")
        denied = create_client(client, "denied")
        grant(client, "allowed", saved)
        assert client.post("/v1/index", headers=OWNER, json={}).status_code == 200
        with Session(service.engine) as session:
            reference = session.get(FileRevision, saved["revision_id"]).snapshot_ref
        if failure == "missing":
            (data / reference).unlink()
        elif failure == "corrupt":
            (data / reference).write_bytes(b"corrupt private bytes")
        elif failure == "mismatch":
            with service.job_transaction() as session:
                session.scalar(select(KnowledgeChunk)).text = "wrong fragment"
        else:
            def unavailable(*args, **kwargs):
                raise KnowledgeError("SERVICE_NOT_READY", str(data / reference) + private_body, 503)
            monkeypatch.setattr(service, "read_revision", unavailable)
        http = client.get("/v1/search", headers=authorized, params={"query": "SVM", "top_k": 1})
        assert http.status_code == status and http.json()["code"] == code
        mcp = rpc(client, authorized, "tools/call", {"name": "search", "arguments": {"query": "SVM"}}).json()["result"]
        assert mcp.get("isError") is True and code in json.dumps(mcp)
        for response in (http.text, json.dumps(mcp)):
            assert private_body not in response and reference not in response
            assert saved["file_id"] not in response and "private-guide.md" not in response
        assert client.get("/v1/search", headers=denied, params={"query": "SVM"}).json()["matches"] == []
