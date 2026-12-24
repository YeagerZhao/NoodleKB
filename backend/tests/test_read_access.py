import json

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.api import create_app
from noodlekb.folder_sync import sync_folder
from noodlekb.models import ClientGrant, ReadClient, SourceFile
from noodlekb.settings import Settings
from noodlekb.source_refs import make_source_ref, parse_source_ref
from test_pdf_ingest import FakeParser, complete, FIXTURES


OWNER_KEY = "test-read-access-owner-" * 2
OWNER = {"Authorization": f"Bearer {OWNER_KEY}"}


def app_for(database, roots):
    root, data = roots
    return create_app(Settings(database.url.render_as_string(hide_password=False), root, data, OWNER_KEY))


def create_client(client, name):
    result = client.post("/v1/clients", headers=OWNER, json={"client_id": name})
    assert result.status_code == 201
    assert "mcp_token" not in result.json()
    return {"Authorization": "Bearer " + result.json()["token"]}


class DualHeaders(dict):
    """HTTP uses the mapping. Only rpc() selects the separately issued MCP credential."""

    def __init__(self, issued):
        super().__init__(Authorization="Bearer " + issued["token"])
        self.mcp = {"Authorization": "Bearer " + issued["mcp_token"]}


def create_mcp_client(client, name, documents=(), *, allow_mcp_notes=False):
    response = client.post("/v1/clients", headers=OWNER, json={
        "client_id": name, "issue_mcp": True, "allow_mcp_notes": allow_mcp_notes})
    assert response.status_code == 201, response.text
    for document in documents:
        grant(client, name, document)
    return DualHeaders(response.json())


def grant(client, name, document, allowed=True):
    body = {key: document[key] for key in ("file_id", "revision_id", "view_id")}
    response = client.put(f"/v1/clients/{name}/grants", headers=OWNER, json=body | {"allowed": allowed})
    assert response.status_code == 200


def rpc(client, headers, method, params=None):
    if isinstance(headers, DualHeaders):
        headers = headers.mcp
    response = client.post("/mcp/", headers=headers | {
        "Host": "127.0.0.1:8765",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    return response


def test_exact_grants_http_mcp_and_revocation(database, roots):
    knowledge, _ = roots
    (knowledge / "course").mkdir()
    path = knowledge / "course/guide.md"
    path.write_bytes(b"# Private\n\nFirst edition.\n")
    (knowledge / "other.md").write_bytes(b"# Other private")
    with TestClient(app_for(database, roots)) as client:
        access = client.app.state.access
        service = client.app.state.service
        document = service.sync_markdown("course/guide.md")
        hidden = service.sync_markdown("other.md")
        a, b = create_mcp_client(client, "codex"), create_mcp_client(client, "other")
        assert rpc(client, OWNER, "tools/list").status_code == 401
        assert rpc(client, dict(a), "tools/list").status_code == 401
        assert client.get("/v1/files", headers=a.mcp).status_code == 401
        assert client.get("/v1/files", headers=a).json() == []
        grant(client, "codex", document)
        visible = client.get("/v1/files", headers=a, params={"prefix": "course", "limit": 1}).json()
        assert [item["file_id"] for item in visible] == [document["file_id"]]
        assert client.get("/v1/files", headers=a, params={"prefix": "cour"}).json() == []
        assert client.get("/v1/files", headers=a, params={"offset": 1}).json() == []
        assert client.get("/v1/files", headers=b).json() == []
        assert client.get("/v1/files", headers=a, params={"prefix": "../"}).status_code == 403
        base = f'/v1/files/{document["file_id"]}/read'
        expected = client.get(base, headers=a, params={"view_id": document["view_id"]}).json()
        assert expected["text"] == "# Private\n\nFirst edition.\n"
        assert client.get(base, headers=b).status_code == 404
        known_denied = client.get(f'/v1/files/{hidden["file_id"]}/read', headers=a)
        missing_denied = client.get('/v1/files/unknown-id/read', headers=a)
        assert known_denied.status_code == 404 and known_denied.json() == missing_denied.json()
        assert client.post("/v1/sync-markdown", headers=a, json={"relative_path": "other.md"}).status_code == 403
        assert client.post("/v1/clients", headers=a, json={"client_id": "escalated"}).status_code == 403
        assert rpc(client, {}, "tools/list").status_code == 401
        assert rpc(client, a, "tools/list").status_code == 200
        tools = rpc(client, a, "tools/list").json()["result"]["tools"]
        assert {tool["name"] for tool in tools} == {"NoodleKB_Search"}
        schemas = {tool["name"]: tool["inputSchema"] for tool in tools}
        assert set(schemas["NoodleKB_Search"]["properties"]) == {"query", "prefix", "preset", "target"}
        ref = make_source_ref(document["file_id"], document["revision_id"], document["view_id"],
                              {"line_start": 1, "line_end": 3})
        mcp_read = rpc(client, a, "tools/call", {"name": "read_source", "arguments": {"source_ref": ref}}).json()["result"]
        assert mcp_read.get("isError")  # Fixed reads are internal/HTTP, not MCP.
        denied = rpc(client, b, "tools/call", {"name": "read_source", "arguments": {"source_ref": ref}})
        assert denied.json()["result"]["isError"] is True

        grant(client, "codex", document, allowed=False)
        assert client.get("/v1/files", headers=a).json() == []
        assert client.get(base, headers=a, params={"view_id": document["view_id"]}).status_code == 404
        assert rpc(client, a, "tools/call", {"name": "read_source", "arguments": {"source_ref": ref}}).json()["result"]["isError"] is True
        grant(client, "codex", document)
        client.put("/v1/clients/codex/enabled", headers=OWNER, json={"enabled": False})
        assert client.get(base, headers=a).status_code == 401
        assert rpc(client, a, "tools/list").status_code == 401
        with Session(database) as db:
            record = db.get(ReadClient, "codex")
            assert len(record.token_sha256) == 64 and record.token_sha256 not in a["Authorization"]
            assert len(record.mcp_token_sha256) == 64 and record.mcp_token_sha256 not in a.mcp["Authorization"]
            assert record.token_sha256 != record.mcp_token_sha256


def test_moving_and_reusing_path_does_not_transfer_grant(database, roots):
    knowledge, _ = roots
    original = knowledge / "guide.md"
    original.write_bytes(b"# Exactly the same")
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        old = service.sync_markdown("guide.md")
        a = create_client(client, "reader")
        grant(client, "reader", old)
        original.rename(knowledge / "moved.md")
        original.write_bytes(b"# Exactly the same")
        result = sync_folder(service)
        new, = result["files"]
        assert result["moves"][0]["file_id"] == old["file_id"] and new["file_id"] != old["file_id"]
        visible = client.get("/v1/files", headers=a).json()
        assert [(row["file_id"], row["relative_path"]) for row in visible] == [(old["file_id"], "moved.md")]
        assert client.get(f'/v1/files/{new["file_id"]}/read', headers=a).status_code == 404
        assert client.get(f'/v1/files/{old["file_id"]}/read', headers=a,
                          params={"view_id": old["view_id"]}).json()["text"] == "# Exactly the same"


def test_only_granted_revision_view_and_current_revocation_check(database, roots, monkeypatch):
    knowledge, _ = roots
    path = knowledge / "guide.md"
    path.write_bytes(b"# Old")
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        old = service.sync_markdown("guide.md")
        a = create_client(client, "reader")
        grant(client, "reader", old)
        path.write_bytes(b"# New")
        new = service.sync_markdown("guide.md")
        route = f'/v1/files/{old["file_id"]}/read'
        assert client.get(route, headers=a).status_code == 404
        assert client.get(route, headers=a, params={"revision_id": new["revision_id"]}).status_code == 404
        assert client.get(route, headers=a, params={"view_id": new["view_id"]}).status_code == 404
        assert client.get(route, headers=a, params={"revision_id": old["revision_id"]}).json()["text"] == "# Old"
        assert client.get("/v1/files", headers=a).json() == []
        original_read = service._snapshot_bytes

        def revoke_during_read(revision):
            result = original_read(revision)
            grant(client, "reader", old, allowed=False)
            return result

        monkeypatch.setattr(service, "_snapshot_bytes", revoke_during_read)
        assert client.get(route, headers=a, params={"view_id": old["view_id"]}).status_code == 404


def test_client_pdf_page_reads_fixed_view_and_cannot_mix_documents(database, roots):
    knowledge, _ = roots
    (knowledge / "book.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
    (knowledge / "other.md").write_bytes(b"# Other")
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        submission = service.sync_pdf("book.pdf", allow_cloud=True)
        ready = complete(service, FakeParser(), submission["job_id"])
        doc = {"file_id": ready["file_id"], "revision_id": ready["revision_id"], "view_id": ready["view_id"]}
        other = service.sync_markdown("other.md")
        a = create_mcp_client(client, "reader")
        grant(client, "reader", doc)
        base = f'/v1/files/{doc["file_id"]}/read'
        direct = client.get(base, headers=a, params={"view_id": doc["view_id"], "page": 2})
        assert direct.status_code == 200
        assert all(block["page"] == 2 for block in direct.json()["blocks"])
        ref = make_source_ref(**doc, location={"page": 2})
        mcp = rpc(client, a, "tools/call", {"name": "read_source", "arguments": {"source_ref": ref}}).json()["result"]
        assert mcp.get("isError")  # Removed MCP read never returns source text.
        assert "evidence on page 2" not in json.dumps(mcp)
        assert client.get(f'/v1/files/{other["file_id"]}/read', headers=a,
                          params={"view_id": doc["view_id"]}).status_code == 404
        grant(client, "reader", doc, allowed=False)
        assert client.get(base, headers=a, params={"view_id": doc["view_id"], "page": 2}).status_code == 404


def test_unconfirmed_or_replaced_identity_cannot_be_granted(database, roots):
    knowledge, _ = roots
    path = knowledge / "guide.md"
    path.write_bytes(b"# Original")
    with TestClient(app_for(database, roots)) as client:
        service = client.app.state.service
        doc = service.sync_markdown("guide.md")
        create_client(client, "reader")
        with service.job_transaction() as session:
            session.get(SourceFile, doc["file_id"]).fs_identity = None
        body = {key: doc[key] for key in ("file_id", "revision_id", "view_id")} | {"allowed": True}
        refused = client.put("/v1/clients/reader/grants", headers=OWNER, json=body)
        assert refused.status_code == 409 and refused.json()["code"] == "GRANT_IDENTITY_UNCONFIRMED"
        path.write_bytes(b"# Changed before first baseline")
        response = client.post("/v1/sync-markdown", headers=OWNER, json={"relative_path": "guide.md"})
        assert response.status_code == 409 and response.json()["code"] == "FILE_IDENTITY_UNCONFIRMED"
        path.write_bytes(b"# Original")
        service.sync_markdown("guide.md")
        path.rename(knowledge / "moved.md")
        path.write_bytes(b"# Original")
        changed = client.put("/v1/clients/reader/grants", headers=OWNER, json=body)
        assert changed.status_code == 409 and changed.json()["code"] == "GRANT_INPUT_CHANGED"
        assert client.get("/v1/files", headers=create_client(client, "empty")).json() == []
