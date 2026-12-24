"""Private, source-free notes use the existing publication and history machinery."""
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from noodlekb.access import OWNER as OWNER_ACTOR
from noodlekb.note_search import find_standalone_notes
from test_notes import assert_error, note_request, note_service
from test_read_access import OWNER, OWNER_KEY, app_for, create_mcp_client, grant, rpc
from test_search_api import structured
from test_workbench_session import ORIGIN, OTHER, SAME, login


URL = "/v1/workbench/standalone-notes"
RECORD = {"idempotency_key": "personal-log", "relative_path": "notes/records/log.md",
          "title": "学习复盘", "markdown": "# Decision\n\nUnpublishedDetail\n"}


def test_upgrade_preserves_bound_notes_and_refuses_lossy_downgrade(note_service, database):
    notes, source = note_service
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with database.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0012_organization_plans")
        receipt = notes.create_note(**note_request(source))
        original = notes.read_note(receipt["note_id"])
        command.upgrade(config, "head")
        assert notes.read_note(receipt["note_id"]) == original
        assert notes.create_note(**note_request(source)) == receipt
        private = notes.save_standalone(**RECORD)
        with pytest.raises(RuntimeError, match="standalone notes"):
            command.downgrade(config, "0012_organization_plans")
        assert notes.read_note(private["note_id"])["markdown"] == RECORD["markdown"]


def test_recovery_and_private_discovery(note_service, monkeypatch):
    notes, _ = note_service

    def interrupt(_):
        raise RuntimeError("before publication")

    with monkeypatch.context() as patch:
        patch.setattr(notes.operations, "_finalize_locked", interrupt)
        with pytest.raises(RuntimeError, match="before publication"):
            notes.save_standalone(**RECORD)
    pending = notes.find_operation(RECORD["idempotency_key"])
    assert pending["state"] == "FILE_APPLIED"
    assert not find_standalone_notes(notes.service, OWNER_ACTOR)["results"]
    result = notes.save_standalone(**RECORD)
    assert result["operation_id"] == pending["operation_id"]
    assert result["state"] == "COMPLETED" and result["version"] == 1
    assert result == notes.save_standalone(**RECORD) == notes.recover_operation(result["operation_id"])
    assert_error("IDEMPOTENCY_CONFLICT", lambda: notes.save_standalone(**(RECORD | {"markdown": "different"})))
    assert_error("NOTE_MANAGED_PATH", lambda: notes.service.sync_markdown(RECORD["relative_path"]))
    note = notes.read_note(result["note_id"])
    assert note["note_kind"] == "STANDALONE" and note["body_origin"] == "USER_AUTHORED"
    assert all(note[field] is None for field in (
        "source_file_id", "source_revision_id", "source_view_id", "source_scope", "assembly_manifest"))
    assert note["markdown"] == RECORD["markdown"]
    for q in ("复盘", "UnpublishedDetail"):
        row, = find_standalone_notes(notes.service, OWNER_ACTOR, q)["results"]
        assert row["note_id"] == result["note_id"]


def test_reader_cannot_discover_or_claim_private_record_even_with_source_grant(database, roots):
    (roots[0] / "source.md").write_text("# Source\nLine two.\nLine three.\n", encoding="utf-8")
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        reader = create_mcp_client(client, "shared", allow_mcp_notes=True)
        source = client.app.state.service.sync_markdown("source.md")
        bound = client.app.state.notes.create_note(**note_request(source))
        grant(client, "shared", source)
        assert client.get(URL).status_code == 401
        login(client, OWNER_KEY)
        assert client.post(URL, headers=OTHER, json=RECORD).status_code == 403
        for spoofed in ({"source_file_id": source["file_id"]}, {"body_origin": "INTERNAL_GENERATED"},
                        {"assembly_manifest": {}}, {"base_revision_id": bound["revision_id"]}):
            assert client.post(URL, headers=SAME, json=RECORD | spoofed).status_code == 422
        assert client.post("/v1/notes", headers=OWNER, json=RECORD).status_code == 422
        created = client.post(URL, headers=SAME, json=RECORD)
        assert created.status_code == 201 and created.headers["cache-control"] == "no-store"
        receipt = created.json()
        note_id, revision_id = receipt["note_id"], receipt["revision_id"]
        assert client.get(URL, params={"q": "UnpublishedDetail"}).json()["results"][0]["note_id"] == note_id
        assert client.get(URL, params={"history_of": bound["note_id"]}).json()["results"] == []
        assert client.get("/v1/notes/" + note_id).json()["markdown"] == RECORD["markdown"]
        login(client, reader["Authorization"][7:])
        assert client.get("/v1/notes/" + bound["note_id"]).status_code == 200
        for params in ({}, {"q": "复盘"}, {"history_of": note_id}):
            assert client.get(URL, params=params).status_code == 403
        assert client.post(URL, headers=SAME, json=RECORD).status_code == 403
        assert client.put(URL + "/" + note_id, headers=SAME,
                          json=RECORD | {"base_revision_id": revision_id}).status_code == 403
        for params in ({}, {"revision_id": revision_id}):
            assert client.get("/v1/notes/" + note_id, params=params).status_code == 404
        search = {"query": "UnpublishedDetail", "target": "notes"}
        web = client.post("/v1/workbench/search", headers=SAME, json=search | {"scope": {"kind": "all"}})
        assert web.json()["results"] == []
        request = {"name": "NoodleKB_Search", "arguments": search}
        assert rpc(client, OWNER, "tools/call", request).status_code == 401
        reply = rpc(client, reader, "tools/call", request).json()["result"]
        assert not reply.get("isError") and structured(reply)["results"] == []


@pytest.mark.skipif(os.name != "nt", reason="In-place edits require Windows exclusive handles.")
def test_edit_must_be_based_on_current_revision_and_preserve_kind(database, roots):
    (roots[0] / "source.md").write_text("# Source\nLine two.\nLine three.\n", encoding="utf-8")
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        login(client, OWNER_KEY)
        source = client.app.state.service.sync_markdown("source.md")
        bound = client.app.state.notes.create_note(**note_request(source))
        first = client.post(URL, headers=SAME, json=RECORD).json()
        edit_url = URL + "/" + first["note_id"]
        edit = RECORD | {"base_revision_id": first["revision_id"], "markdown": "# Decision\n\nNewMemo",
                         "idempotency_key": "edit"}
        wrong_kind = client.put(URL + "/" + bound["note_id"], headers=SAME, json=edit | {
            "relative_path": bound["relative_path"], "base_revision_id": bound["revision_id"]})
        assert wrong_kind.json()["code"] == "NOTE_IDENTITY_IMMUTABLE"
        old_api = client.put("/v1/notes/" + first["note_id"], headers=OWNER, json=note_request(source, **edit))
        assert old_api.json()["code"] == "NOTE_IDENTITY_IMMUTABLE"
        saved = client.put(edit_url, headers=SAME, json=edit)
        assert saved.status_code == 200 and saved.json()["version"] == 2
        assert client.put(edit_url, headers=SAME, json=edit).json() == saved.json()
        stale = client.put(edit_url, headers=SAME, json=edit | {"idempotency_key": "stale"})
        assert stale.json()["code"] == "NOTE_VERSION_CONFLICT"
        assert client.get(URL, params={"q": "UnpublishedDetail"}).json()["results"] == []
        assert client.get(URL, params={"q": "NewMemo"}).json()["results"][0]["version"] == 2
        history = client.get(URL, params={"history_of": first["note_id"]}).json()["results"]
        assert [r["version"] for r in history] == [2, 1]
        read_url = "/v1/notes/" + first["note_id"]
        assert client.get(read_url).json()["body_origin"] == "USER_EDITED"
        old = client.get(read_url, params={"revision_id": first["revision_id"]})
        assert old.json()["markdown"] == RECORD["markdown"]
