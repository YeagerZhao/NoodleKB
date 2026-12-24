"""A delegated editor can request an owner decision, never publish a patch."""

from hashlib import sha256
import json
import os

import pytest
from fastapi.testclient import TestClient

from noodlekb.errors import KnowledgeError
from noodlekb.generation_figure_delivery import crop_original
from noodlekb.mcp_edit import _replace
from test_generation_api import source_pdf
from test_read_access import OWNER, app_for, rpc


def test_patch_protects_structure_even_when_matching_only_part_of_a_line():
    body = ("# Heading\r\n\r\nTeach $k=2$ here.\r\n![Figure](asset.png)\r\n"
            "[Page 1](noodlekb://source)\r\nRepeated Repeated\r\n")
    assert _replace(body, "Teach", "Explain") == body.replace("Teach", "Explain")
    for before, after in (("Heading", "New"), ("asset.png", "other.png"), ("Page 1", "Page 2"),
                          ("source", "other"), ("k=2", "k=3"), ("Teach", "![x](other.png)"),
                          ("Teach", "### New heading"), ("Teach", "Insert\ntext"),
                          ("Repeated", "Which one?"), ("Absent", "Add")):
        with pytest.raises(KnowledgeError):
            _replace(body, before, after)


def _tool(client, actor, *, name="NoodleKB_EditNote", denied=None, **args):
    result = rpc(client, actor, "tools/call", {"name": name, "arguments": args}).json()["result"]
    if denied:
        assert result.get("isError") and denied in result["content"][0]["text"], result
        return
    assert not result.get("isError"), result
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


@pytest.fixture
def editor(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        grant = {k: source[k] for k in ("file_id", "revision_id", "view_id")}
        issued = client.post("/v1/workbench/mcp/clients", headers=OWNER, json={
            "client_id": "proofreader", "capabilities": ["notes", "edit"], "project_ids": [], "grants": [grant]})
        assert issued.is_success, issued.text
        actor = {"Authorization": "Bearer " + issued.json()["token"]}
        image = crop_original((roots[0] / "lecture.pdf").read_bytes(), 1)
        asset = f".noodle-assets/lecture/{sha256(image).hexdigest()}.png"
        path = roots[0] / "notes" / asset
        path.parent.mkdir(parents=True)
        path.write_bytes(image)
        saved = client.app.state.notes.create_note(
            relative_path="notes/lecture.md", title="Lecture", idempotency_key="original",
            markdown=f"# Lecture\n\nRead the example.\n\n![Original]({asset})\n",
            source_file_id=grant["file_id"], source_revision_id=grant["revision_id"],
            source_view_id=grant["view_id"], source_scope={"page_start": 1, "page_end": 1})
        yield client, actor, saved, asset, image


@pytest.mark.skipif(os.name != "nt", reason="Editing requires Windows exclusive handles.")
def test_mcp_preview_owner_decision_search_and_original_figure(editor):
    client, actor, saved, asset, image = editor
    standalone = client.app.state.notes.save_standalone(
        relative_path="notes/private.md", title="Private", markdown="Private", idempotency_key="standalone")
    _tool(client, actor, action="read", note_id=standalone["note_id"], denied="NOTE_NOT_FOUND")
    read = dict(action="read", note_id=saved["note_id"])
    original = _tool(client, actor, **read)
    assert original["revision_id"] == saved["revision_id"]
    patch = dict(action="propose", note_id=saved["note_id"], base_revision_id=original["revision_id"],
                 before="Read the example.", after="Check the counterexample.", request_key="first")
    pending = _tool(client, actor, **patch)
    assert pending["state"] == "pending" and _tool(client, actor, **patch)["id"] == pending["id"]
    _tool(client, actor, **(patch | {"after": "Other change."}), denied="IDEMPOTENCY_CONFLICT")
    second = _tool(client, actor, **(patch | {"request_key": "second", "after": "Conflicting change."}))
    decision = "/v1/workbench/mcp/decisions/"
    target = decision + pending["id"]
    assert client.post(target, headers=actor, json={"approved": True}).status_code in (401, 403)
    assert _tool(client, actor, **read) == original
    search = dict(name="NoodleKB_Search", query="counterexample", target="notes")
    assert not _tool(client, actor, **search)["results"]
    approved = client.post(target, headers=OWNER, json={"approved": True})
    assert approved.is_success, approved.text
    receipt = _tool(client, actor, action="status", approval_id=pending["id"])
    assert receipt["state"] == "approved" and receipt["result"] == approved.json()["result"]
    new = _tool(client, actor, **read)
    assert new["version"] == 2 and new["revision_id"] == receipt["result"]["revision_id"]
    assert new["markdown"] == original["markdown"].replace(patch["before"], patch["after"])
    assert new["source_scope"] == original["source_scope"]
    assert _tool(client, actor, **search)["results"][0]["note_revision_id"] == new["revision_id"]
    link = "/v1/workbench/notes/{note_id}/revisions/{revision_id}/image".format(**new)
    assert client.get(link, headers=OWNER, params={"asset": asset}).content == image
    assert client.app.state.notes.read_note(saved["note_id"], saved["revision_id"])["markdown"] == original["markdown"]
    stale = client.post(decision + second["id"], headers=OWNER, json={"approved": True})
    assert stale.status_code == 409 and stale.json()["code"] == "NOTE_VERSION_CONFLICT"
    assert _tool(client, actor, **read) == new


@pytest.mark.skipif(os.name != "nt", reason="Editing requires Windows exclusive handles.")
def test_changed_original_refuses_approval_even_before_sync(editor, roots):
    client, actor, saved, _, _ = editor
    draft = _tool(client, actor, action="propose", note_id=saved["note_id"], base_revision_id=saved["revision_id"],
                  before="Read", after="Study", request_key="stale")
    (roots[0] / "lecture.pdf").write_bytes(b"changed outside the library")
    rejected = client.post("/v1/workbench/mcp/decisions/" + draft["id"], headers=OWNER, json={"approved": True})
    assert rejected.status_code == 409 and rejected.json()["code"] == "GRANT_INPUT_CHANGED"
    assert client.app.state.notes.read_note(saved["note_id"])["revision_id"] == saved["revision_id"]
