"""Delegated operations use real FastMCP calls and isolated PostgreSQL grants."""
import json
import os
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.api import create_app
from noodlekb.mcp_policy import parse_file_projects
from noodlekb.models import OrganizationOperation, SourceFile
from noodlekb.project_scope import create_project
from noodlekb.settings import Settings
from test_read_access import OWNER, OWNER_KEY, create_mcp_client, grant, rpc
from test_workbench_session import SAME, login


def manage(c, actor, action, *, denied=None, **kwargs):
    result = rpc(c, actor, "tools/call", {
        "name": "NoodleKB_ManageFiles", "arguments": {"action": action, **kwargs},
    }).json()["result"]
    if denied:
        assert result.get("isError") and denied in result["content"][0]["text"], result
        return
    assert not result.get("isError"), result
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


@pytest.fixture
def delegated(database, roots):
    root, data = roots
    settings = Settings(database.url.render_as_string(hide_password=False), root, data, OWNER_KEY)
    conf = replace(settings, mcp_file_projects={"editor":["pending"]})
    with TestClient(create_app(conf), base_url="http://127.0.0.1:5173") as c:
        service = c.app.state.service
        a = create_project(service, "lab", "A")
        b = create_project(service, "lab", "B")
        c.app.state.mcp_file_projects = {"editor": {a["id"]}, "second": {a["id"]}}
        editor = create_mcp_client(c, "editor")
        other = create_mcp_client(c, "second")
        viewer = create_mcp_client(c, "viewer")
        docs = []
        for pref, name, text in [(a, "one", "Light curves"), (a, "two", "Moon"),
                                  (b, "one", "SECRET B"), (a, "three", "Not granted")]:
            path = pref["prefix"] + "/" + name + ".md"
            (root / path).write_text("# " + text + "\n\nDetails.", encoding="utf8")
            doc = service.sync_markdown(path)
            if name != "three":
                for actor in ("editor", "second", "viewer"):
                    grant(c, actor, doc)
            docs.append({k:doc[k] for k in ("file_id","revision_id","view_id")})
        service.index_documents()
        yield c, a, b, docs, editor, other, viewer


def test_config_and_default_closed():
    assert parse_file_projects('{}') == {}
    for invalid in ('{"x":["*"]}', '{"$owner":["A"]}', '{"a":["B"],"a":["C"]}', '{"a":"B"}'):
        with pytest.raises(ValueError):
            parse_file_projects(invalid)


def test_authorization_preview_digest_and_revocation(delegated):
    c, a, b, docs, editor, other, viewer = delegated
    ctx = {"project_id":a["id"]}
    assert manage(c, editor, "inspect")["projects"] == [a]
    manage(c, viewer, "inspect", denied="FILE_MANAGEMENT_NOT_ALLOWED", **ctx)
    manage(c, editor, "inspect", project_id=b["id"], denied="FILE_MANAGEMENT_NOT_ALLOWED")
    rows = manage(c, editor, "inspect", **ctx)
    assert len(rows["items"]) == 2 and "Light curves" in rows["items"][0]["excerpt"]
    assert "SECRET B" not in str(rows) and "Not granted" not in str(rows)
    one = docs[0] | {"category":"Astronomy"}
    for bad, code in [(one | {"category":"../B"}, "INVALID_FILE_REQUEST"),
                      (docs[2] | {"category":"test"}, "FILE_NOT_FOUND"),
                      (docs[3] | {"category":"test"}, "FILE_NOT_FOUND")]:
        manage(c, editor, "plan", moves=[bad], request_key="bad", denied=code, **ctx)
    draft = manage(c, editor, "plan", moves=[one], request_key="same", **ctx)
    assert draft["state"] == "planned"
    assert draft == manage(c, editor, "plan", moves=[one], request_key="same", **ctx)
    manage(c, editor, "plan", moves=[one | {"category":"X"}], request_key="same",
           denied="IDEMPOTENCY_CONFLICT", **ctx)
    apply = dict(**ctx, plan_id=draft["plan_id"], digest=draft["digest"])
    manage(c, other, "apply", denied="FILE_PLAN_NOT_FOUND", **apply)
    manage(c, editor, "apply", denied="FILE_PLAN_CHANGED", **(apply | {"digest":"wrong"}))
    manage(c, editor, "apply", denied="INVALID_FILE_REQUEST", moves=[one], **apply)
    grant(c, "editor", docs[0], allowed=False)
    manage(c, editor, "apply", denied="FILE_MANAGEMENT_NOT_ALLOWED", **apply)
    grant(c, "editor", docs[0])
    manage(c, editor, "apply", denied="FILE_MANAGEMENT_NOT_ALLOWED", **apply)
    assert not (c.app.state.service.knowledge_root / a["prefix"] / "Astronomy").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows handle rename")
def test_scoped_move_replay_current_index_and_owner_receipts(delegated):
    c, a, b, docs, editor, other, viewer = delegated
    ctx = {"project_id":a["id"]}
    moves = [d | {"category":"Astronomy"} for d in docs[:2]]
    plan = manage(c, editor, "plan", moves=moves, request_key="apply", **ctx)
    service = c.app.state.service
    dest = service.knowledge_root / a["prefix"] / "Astronomy"
    assert not dest.exists()
    args = dict(**ctx, plan_id=plan["plan_id"], digest=plan["digest"])
    done = manage(c, editor, "apply", **args)
    assert done["moved"] == 2
    assert manage(c, editor, "apply", **args) == done
    assert manage(c, editor, "status", plan_id=plan["plan_id"], **ctx) == done
    assert sorted(p.name for p in dest.iterdir()) == ["one.md","two.md"]
    assert (service.knowledge_root / b["prefix"] / "one.md").is_file()
    with Session(service.engine) as db:
        ops = list(db.scalars(select(OrganizationOperation)))
        assert len(ops)==2 and all(op.payload["mcp_client"] == "editor" for op in ops)
        for doc in docs[:2]:
            current = db.get(SourceFile, doc["file_id"])
            assert current.observed_revision_id == doc["revision_id"] and current.indexed_view_id == doc["view_id"]
            assert current.visibility == "PRIVATE"
    path = "/v1/workbench/host-activity"
    assert c.get(path, headers=editor).status_code == 403
    assert c.get(path, headers=OWNER, params={"project_id":b["id"]}).json()["items"] == []
    assert login(c, OWNER_KEY).status_code == 200
    activity = c.get(path, headers=SAME, params=ctx).json()["items"]
    assert len(activity) == 1 and activity[0]["client_id"] == "editor" and activity[0]["moved"] == 2
    assert "fs_identity" not in str(activity)


@pytest.mark.skipif(os.name != "nt", reason="Windows handle rename")
def test_mcp_recovers_after_rename_before_commit_without_a_second_move(delegated, monkeypatch):
    from noodlekb import organization_operations as operations
    c, project, _, docs, editor, _, _ = delegated
    query = {"project_id": project["id"]}
    preview = manage(c, editor, "plan", **query, request_key="interrupted",
                     moves=[docs[0] | {"category": "Physics"}])
    query["plan_id"] = preview["plan_id"]
    rename = operations._rename
    targets = []

    def interrupted(source, destination, identity, revision):
        targets.append(destination)
        rename(source, destination, identity, revision)
        raise RuntimeError("simulated interruption before the database commit")

    monkeypatch.setattr(operations, "_rename", interrupted)
    manage(c, editor, "apply", denied="INTERNAL_ERROR", digest=preview["digest"], **query)
    pending = manage(c, editor, "status", **query)
    assert pending["moved"] == 0 and pending["items"][0]["state"] == "PREPARED"
    completed = manage(c, editor, "apply", digest=preview["digest"], **query)
    assert completed["moved"] == 1 and len(targets) == 1 and targets[0].is_file()
    assert completed["items"][0]["operation_id"] == pending["items"][0]["operation_id"]
    assert manage(c, editor, "status", **query) == completed
