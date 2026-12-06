"""Regressions for interrupted-save discovery and exact, non-leaking note reads."""

import hashlib
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb import note_files
from noodlekb.note_models import ACTIVE_OPERATION_STATES, NoteOperation
from noodlekb.note_operations import NoteOperations
from test_note_api import create_note, markdown_source, note_body
from test_read_access import OWNER, app_for, create_client, grant


@pytest.mark.skipif(os.name != "nt", reason="Existing-file recovery requires Windows exclusive handles.")
@pytest.mark.parametrize("interruption,action,state", [
    ("_finalize_locked", "recover", "FILE_APPLIED"),
    ("_apply_locked", "cancel", "PREPARED"),
])
def test_http_find_interrupted_save_by_key_after_restart_without_database_lookup(
    database, roots, monkeypatch, interruption, action, state,
):
    # The caller retains only its own key after the failed request. No SQL is used
    # to discover the server-generated operation_id at any point in this flow.
    with TestClient(app_for(database, roots), raise_server_exceptions=False) as client:
        document = markdown_source(client, roots)
        body = note_body(document, key="lost-first-response")
        original = getattr(NoteOperations, interruption)

        def interrupted(self, operation_id):
            raise RuntimeError("synthetic interrupted first HTTP save")

        monkeypatch.setattr(NoteOperations, interruption, interrupted)
        failed = client.post("/v1/notes", headers=OWNER, json=body)
        assert failed.status_code == 500
        monkeypatch.setattr(NoteOperations, interruption, original)

    with TestClient(app_for(database, roots)) as restarted:
        found = restarted.get("/v1/note-operations", headers=OWNER,
                              params={"idempotency_key": body["idempotency_key"]})
        assert found.status_code == 200, found.text
        operation = found.json()
        assert operation["state"] == state and operation["result"] is None
        assert found.headers["cache-control"] == "no-store"
        assert "payload" not in operation and body["markdown"] not in found.text
        operation_route = f'/v1/note-operations/{operation["operation_id"]}'
        assert restarted.get(operation_route, headers=OWNER).json() == operation
        result = restarted.post(operation_route + "/" + action, headers=OWNER)
        assert result.status_code == 200, result.text
        if action == "recover":
            receipt = result.json()
            assert receipt["operation_id"] == operation["operation_id"]
            assert restarted.post(operation_route + "/recover", headers=OWNER).json() == receipt
            read = restarted.get(f'/v1/notes/{receipt["note_id"]}', headers=OWNER)
            assert read.status_code == 200 and read.json()["markdown"] == body["markdown"]
            assert restarted.post("/v1/notes", headers=OWNER, json=body).json() == receipt
        else:
            assert result.json()["state"] == "CANCELLED"
            assert not (roots[0] / body["relative_path"]).exists()


def test_http_operation_lookup_by_key_is_owner_only_and_bounded(database, roots):
    with TestClient(app_for(database, roots)) as client:
        reader = create_client(client, "operation-lookup-reader")
        route = "/v1/note-operations"
        query = {"idempotency_key": "not-known"}
        assert client.get(route, params=query).status_code == 401
        denied = client.get(route, headers=reader, params=query)
        assert denied.status_code == 403 and denied.json()["code"] == "OWNER_REQUIRED"
        assert client.get(route, headers=OWNER, params=query).status_code == 404
        for params in ({}, {"idempotency_key": ""}, {"idempotency_key": "x" * 129}):
            assert client.get(route, headers=OWNER, params=params).status_code == 422


def test_unsupported_edit_does_not_block_current_note_or_leave_active_operation(database, roots, monkeypatch):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        body = note_body(document)
        receipt = create_note(client, body)
        route = f'/v1/notes/{receipt["note_id"]}'
        before = (roots[0] / body["relative_path"]).read_bytes()
        # Only the file backend branch is changed, never process-wide os.name.
        monkeypatch.setattr(note_files, "_WINDOWS", False)
        edit = body | {"idempotency_key": "unsupported-edit", "base_revision_id": receipt["revision_id"],
                       "markdown": "# Replacement that must not be applied\n"}
        response = client.put(route, headers=OWNER, json=edit)
        assert response.status_code == 409 and response.json()["code"] == "NOTE_EDIT_UNSUPPORTED"
        current = client.get(route, headers=OWNER)
        assert current.status_code == 200 and current.json()["revision_id"] == receipt["revision_id"]
        assert current.json()["markdown"] == body["markdown"]
        assert (roots[0] / body["relative_path"]).read_bytes() == before
        with Session(database) as session:
            assert session.scalar(select(func.count()).select_from(NoteOperation).where(
                NoteOperation.state.in_(ACTIVE_OPERATION_STATES))) == 0
            assert session.scalar(select(NoteOperation.operation_id).where(
                NoteOperation.idempotency_key == "unsupported-edit")) is None


def test_http_note_not_found_and_unauthorized_errors_are_identical(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        receipt = create_note(client, note_body(document))
        reader = create_client(client, "non-disclosing-reader")
        route = f'/v1/notes/{receipt["note_id"]}'
        missing = client.get("/v1/notes/nonexistent-note", headers=reader)
        assert missing.status_code == 404
        for params in ({}, {"revision_id": receipt["revision_id"]}, {"revision_id": "unknown-revision"}):
            denied = client.get(route, headers=reader, params=params)
            assert denied.status_code == missing.status_code
            assert denied.json() == missing.json()  # Includes both code and message.
        grant(client, "non-disclosing-reader", document)
        assert client.get(route, headers=reader).status_code == 200
        unknown_revision = client.get(route, headers=reader, params={"revision_id": "unknown-revision"})
        assert unknown_revision.status_code == 404 and unknown_revision.json() == missing.json()


@pytest.mark.parametrize("historical", [False, True])
def test_utf8_bom_note_readback_preserves_submitted_text_and_response_hash(database, roots, historical):
    with TestClient(app_for(database, roots)) as client:
        document = markdown_source(client, roots)
        body = note_body(document) | {"markdown": "\ufeff# BOM note\nThe leading character belongs to the submitted text.\n"}
        receipt = create_note(client, body)
        params = {"revision_id": receipt["revision_id"]} if historical else {}
        response = client.get(f'/v1/notes/{receipt["note_id"]}', headers=OWNER, params=params)
        assert response.status_code == 200
        actual = response.json()
        assert actual["markdown"] == body["markdown"]
        digest = hashlib.sha256(body["markdown"].encode("utf-8")).hexdigest()
        assert hashlib.sha256(actual["markdown"].encode("utf-8")).hexdigest() == actual["content_sha256"] == digest
        assert (roots[0] / body["relative_path"]).read_bytes() == body["markdown"].encode("utf-8")
