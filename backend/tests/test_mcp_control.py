"""Owner UI, real HTTP+MCP routing and isolated PostgreSQL. No cloud calls."""
import os

import pytest
from fastapi.testclient import TestClient

from noodlekb.access import Actor
from noodlekb.errors import KnowledgeError
from noodlekb.project_scope import create_project
from test_mcp_files import manage
from test_notes import note_request
from test_read_access import OWNER, OWNER_KEY, app_for, rpc
from test_search_api import structured
from test_workbench_session import ORIGIN, SAME, login

ROOT = "/v1/workbench/mcp"
CLIENTS = ROOT + "/clients"


def bearer(response):
    assert response.is_success, response.status_code
    assert response.headers["cache-control"] == "no-store"
    return {"Authorization": "Bearer " + response.json()["token"]}


def tools(c, token):
    reply = rpc(c, token, "tools/list")
    assert reply.status_code == 200
    return {r["name"] for r in reply.json()["result"]["tools"]}


def call(c, token, tool, **args):
    return rpc(c, token, "tools/call", {"name": "NoodleKB_" + tool, "arguments": args}).json()["result"]


def test_search_discovery_matches_each_client_and_does_not_change_dispatch(project):
    c, _, docs, _ = project

    def issue(cid, caps):
        return bearer(c.post(CLIENTS, headers=SAME, json=dict(
            client_id=cid, capabilities=caps, grants=docs, project_ids=[])))

    def search(token):
        definitions = rpc(c, token, "tools/list").json()["result"]["tools"]
        return next(item for item in definitions if item["name"] == "NoodleKB_Search")

    full = issue("all-read", ["sources", "notes", "enhanced"])
    fast = issue("sources-only", ["sources"])
    notes = issue("notes-only", ["notes"])
    initial = search(full)
    props = initial["inputSchema"]["properties"]
    assert set(props["target"]["enum"]) == {"sources", "notes"}
    assert set(props["preset"]["anyOf"][0]["enum"]) == {"fast", "enhanced"}

    restricted = search(notes)["inputSchema"]
    assert "target" in restricted["required"]
    assert restricted["properties"]["target"]["enum"] == ["notes"]
    assert "preset" not in restricted["properties"]
    limited = search(fast)
    props = limited["inputSchema"]["properties"]
    assert props["target"]["enum"] == ["sources"]
    assert props["preset"]["anyOf"][0]["enum"] == ["fast"]
    assert "enhanced" not in limited["description"].lower()
    assert "notes" not in limited["description"].lower()
    # An SDK may cache the most recent discovery. The live caller's rights govern.
    assert structured(call(c, notes, "Search", query="phrase", target="notes"))["results"]
    assert search(full) == initial
    assert call(c, fast, "Search", query="phrase", target="notes")["isError"]


@pytest.fixture
def project(database, roots):
    with TestClient(app_for(database, roots), base_url=ORIGIN) as c:
        service = c.app.state.service
        project = create_project(service, "Course", "Data")
        docs, notes = [], []
        for i, suffix in enumerate(("A/one", "A/hidden/B/two", "AX/three", "B/four")):
            path = project["prefix"] + "/" + suffix + ".md"
            f = roots[0] / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("# Index\nLine two.\nLine three.\n", encoding="utf8")
            src = service.sync_markdown(path)
            docs.append({k: src[k] for k in ("file_id", "revision_id", "view_id")})
            notes.append(c.app.state.notes.create_note(**note_request(src, title="Courses", markdown="# Courses\nA phrase.",
                idempotency_key=f"note-{i}", relative_path=f"notes/{i}.md")))
        service.index_documents()
        assert login(c, OWNER_KEY).is_success
        yield c, project, docs, notes


def test_policy_boundaries_live_discovery_revocation_and_audit(project):
    c, p, docs, notes = project
    policy = dict(capabilities=["sources"], grants=docs, project_ids=[])
    new = dict(**policy, client_id="agent")
    assert c.post(CLIENTS, json=new).status_code == 403  # browser origin is required
    assert c.post(CLIENTS, headers=SAME, json=new | {"capabilities":["edit"]}).status_code == 422
    token = bearer(c.post(CLIENTS, headers=SAME, json=new))
    assert c.get(CLIENTS, headers=token).status_code == 401
    assert rpc(c, OWNER, "tools/list").status_code == 401
    initial = {"NoodleKB_Search", "NoodleKB_RequestAccess"}
    assert tools(c, token) == initial
    assert call(c, token, "EditNote", action="read", note_id=notes[0]["note_id"])["isError"]
    assert call(c, token, "Search", query="unlogged-query", target="notes")["isError"]
    # Stale permissive server settings cannot override the current Web grant.
    from noodlekb.mcp_policy import ClientProfile, PRESETS
    c.app.state.mcp_profiles = {"agent": ClientProfile(PRESETS, "fast", True)}
    denied = call(c, token, "Search", query="unlogged-query", preset="enhanced")
    assert denied["isError"] and "MCP_PRESET_NOT_ALLOWED" in denied["content"][0]["text"]
    req = dict(capability="notes", reason="unlogged-reason", request_key="ask")
    pending = structured(call(c, token, "RequestAccess", **req))
    assert tools(c, token) == initial
    assert c.post(ROOT+"/decisions/"+pending["id"], headers=SAME, json={"approved": True}).is_success
    assert len(structured(call(c, token, "Search", query="phrase", target="notes"))["results"]) == 4
    assert c.put(CLIENTS+"/agent", headers=SAME, json=dict(**policy,version=0)).status_code == 409
    limited = bearer(c.post(CLIENTS, headers=SAME, json=new | {"client_id":"other"}))
    pending = structured(call(c, token, "RequestAccess", capability="edit", reason="new", request_key="more"))
    assert c.post(ROOT+"/decisions/"+pending["id"], headers=SAME, json={"approved": True}).is_success
    assert tools(c, token) == initial | {"NoodleKB_EditNote"}
    from noodlekb.organization_operations import share_impact
    with pytest.raises(KnowledgeError) as error:
        share_impact(c.app.state.service, **docs[0], share_client_id="agent")
    assert error.value.code == "MCP_MANAGED"
    assert tools(c, limited) == initial
    assert call(c, limited, "Search", query="phrase", target="notes")["isError"]
    assert "markdown" in structured(call(c, token, "EditNote", action="read", note_id=notes[0]["note_id"]))
    pending = structured(call(c, token, "RequestAccess", capability="enhanced", reason="change", request_key="enh"))
    rotated = bearer(c.post(CLIENTS+"/agent/rotate", headers=SAME, json={"version":2}))
    assert rpc(c, token, "tools/list").status_code == 401
    assert c.post(ROOT+"/decisions/"+pending["id"], headers=SAME, json={"approved": True}).status_code == 409
    assert c.post(CLIENTS+"/agent/revoke", headers=SAME, json={"version":3}).is_success
    assert rpc(c, rotated, "tools/list").status_code == 401
    assert c.put("/v1/clients/agent/enabled", headers=OWNER, json={"enabled":True}).status_code == 409
    log = c.get(CLIENTS, headers=SAME).json()
    assert not log["pending"] and any(e["result"] == "denied" for e in log["events"])
    assert "unlogged-" not in str(log) and all(t["Authorization"][7:] not in str(log) for t in (token,rotated))


def test_folder_intersection_applies_to_reads_search_notes_and_moves(project):
    c, p, docs, notes = project
    prefix = p["prefix"]
    def grant(allow, deny):
        return dict(project_ids=[p["id"]], grants=docs, capabilities=["sources","notes","edit","files"],
                    allow_folders=allow, deny_folders=deny)
    for invalid in ["../data", "C:/data", "/data", "a//b", "a/*", ""]:
        assert c.post(CLIENTS, headers=SAME, json=dict(client_id="agent", **grant([invalid],[]))).status_code == 422
    token = bearer(c.post(CLIENTS, headers=SAME, json=dict(client_id="agent",
        **grant([prefix+"/A",prefix+"/B"],[prefix+"/A/hidden"]))))
    args = dict(project_id=p["id"])
    service = c.app.state.service
    original, _, _ = c.app.state.access.authenticate_mcp(token["Authorization"][7:])
    from noodlekb.request_scope import RequestScope
    snapshot = RequestScope.from_service(service, original, need_vectors=False)
    assert {item["file_id"] for item in snapshot.rows} == {docs[0]["file_id"], docs[3]["file_id"]}
    rows = manage(c, token, "inspect", **args)["items"]
    assert {r["file_id"] for r in rows} == {docs[0]["file_id"], docs[3]["file_id"]}
    results = structured(call(c, token, "Search", query="phrase", target="notes"))["results"]
    assert {r["note_id"] for r in results} == {notes[0]["note_id"], notes[3]["note_id"]}
    for i in [1,2]:
        assert call(c, token, "EditNote", action="read", note_id=notes[i]["note_id"])["isError"]
        with pytest.raises(KnowledgeError, match="资料"):
            c.app.state.service.read_revision(**docs[i], actor=Actor("agent"))
    manage(c, token, "plan", moves=[dict(**docs[0],category="C")], request_key="denied",
           denied="FILE_NOT_FOUND", **args)
    plan = manage(c, token, "plan", moves=[dict(**docs[0],category="B")], request_key="ok", **args)
    action = dict(**args,plan_id=plan["plan_id"],digest=plan["digest"])
    pending = manage(c, token, "apply", **action)
    assert pending["state"] == "pending" and pending == manage(c, token, "apply", **action)
    assert c.put(CLIENTS+"/agent",headers=SAME,json=dict(version=0, **grant([],[prefix+"/B"]))).is_success
    assert c.post(ROOT+"/decisions/"+pending["id"],headers=SAME,json={"approved":True}).status_code == 409
    assert {r["file_id"] for r in manage(c,token,"inspect",**args)["items"]} == {d["file_id"] for d in docs[:3]}
    assert (service.knowledge_root/prefix/"A/one.md").is_file()
    # A request authenticated at the previous epoch cannot acquire the new pool.
    assert not RequestScope.from_service(service, original, need_vectors=False).rows
    assert not service.list_files(actor=original)
    from noodlekb.note_search import find_notes
    assert not find_notes(service, original, "phrase")


def test_rejection_never_hides_a_committed_move(project, monkeypatch):
    from noodlekb import mcp_control as control
    c, p, docs, _ = project
    token = bearer(c.post(CLIENTS, headers=SAME, json=dict(client_id="writer", project_ids=[p["id"]],
        capabilities=["files"], grants=docs)))
    def submit(key):
        plan = manage(c, token, "plan", project_id=p["id"], moves=[dict(**docs[0],category="Cards")], request_key=key)
        pending = manage(c, token, "apply", project_id=p["id"], plan_id=plan["plan_id"], digest=plan["digest"])
        return ROOT+"/decisions/"+pending["id"]
    reject = submit("first")
    assert c.post(reject, headers=SAME, json={"approved":False}).json()["state"] == "rejected"
    assert c.post(reject, headers=SAME, json={"approved":True}).status_code == 409
    if os.name != "nt":
        return
    approve = submit("second")
    def interrupt(*args):
        raise RuntimeError("simulated receipt loss")
    with monkeypatch.context() as patch:
        patch.setattr(control, "_event", interrupt)
        with pytest.raises(RuntimeError, match="simulated receipt loss"):
            c.post(approve, headers=SAME, json={"approved":True})
    actual = c.app.state.service.knowledge_root / p["prefix"] / "Cards" / "one.md"
    assert actual.is_file()
    assert c.post(approve, headers=SAME, json={"approved":False}).status_code == 409
    assert c.post(approve, headers=SAME, json={"approved":True}).json()["result"]["moved"] == 1
