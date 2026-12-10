"""D2 edit path: durable proposal, exact confirmation and D1 isolation."""
import os

import pytest

from noodlekb.workbench_chat_edit import section_parts, replacement_text
from noodlekb.errors import KnowledgeError
from test_note_api import note_body, create_note
from test_read_access import OWNER, create_client
from test_workbench_chat import BASE, body, client_for, library, public

NOTE = "# Orchid\r\n\r\n## Result\r\n\r\nOld result.\r\n\r\n## Other\r\n\r\nUnchanged.\r\n"


class Model:
    def __init__(self, mode=None):
        self.mode = mode
        self.calls = []

    def invoke(self, task, data, *, guard):
        guard()
        self.calls.append(task)
        observations = data["observations"]
        if self.mode == "repeat" or len(observations) == 0:
            command = {"action": "search_sources", "query": "Orchid"}
        elif len(observations) == 1:
            command = {"action": "read_note_section", "section": 3}
        else:
            refs = observations[0]["evidence"]
            assert refs
            command = {"action": "propose_note_edit", "replacement": "Orchid alpha was 41.0.",
                       "evidence_ids": ["invented" if self.mode == "invented" else refs[0]["id"]]}
        return command, {"total_tokens": 10}


def fixture(client, roots):
    a, b = library(client, roots)
    original = note_body(a) | {"markdown": NOTE}
    saved = create_note(client, original)
    return a, b, saved, original


def make_proposal(client, a, saved, key):
    target = {k: saved[k] for k in ("note_id", "revision_id")}
    request = body(key, [a], "Make the Result section a single sentence.") | {"edit_target": target}
    response = client.post(BASE + "/turns", json=request, headers=OWNER)
    assert response.status_code == 202, response.text
    return public(client, response.json())


def resolve(client, turn, decision, digest=None):
    return client.post(f'{BASE}/turns/{turn["turn_id"]}/edit-decision', headers=OWNER,
                       json={"decision": decision, "digest": digest or turn["result"]["proposal"]["digest"]})


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_edit_confirmation_exact_and_idempotent(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        a, b, saved, original = fixture(client, roots)
        target = roots[0] / original["relative_path"]
        pending = make_proposal(client, a, saved, "edit")
        other = make_proposal(client, a, saved, "other-preview")
        assert pending["status"] == "edit_preview", pending
        assert client.get(f"{BASE}/receipts/edit", headers=OWNER).json() == pending
        assert target.read_bytes() == NOTE.encode()
        assert resolve(client, pending, "confirm", other["result"]["proposal"]["digest"]).status_code == 409
        reader = create_client(client, "edit-reader")
        assert client.post(f'{BASE}/turns/{pending["turn_id"]}/edit-decision', headers=reader,
                           json={"decision":"confirm","digest":pending["result"]["proposal"]["digest"]}).status_code == 403
        result = resolve(client, pending, "confirm")
        assert result.status_code == 200, result.text
        assert result.json()["result"]["proposal"]["receipt"]["version"] == 2
        assert resolve(client, pending, "confirm").json() == result.json()
        assert resolve(client, pending, "reject").status_code == 409
        stale = resolve(client, other, "confirm")
        assert stale.status_code == 409 and "NOTE_VERSION_CONFLICT" in stale.text
        assert target.read_bytes() == NOTE.replace("Old result.", "Orchid alpha was 41.0.").encode()
        assert model.calls == ["edit_step"] * 6


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_edit_denied_and_malformed_dont_write(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        a, b, saved, original = fixture(client, roots)
        denied = make_proposal(client, b, saved, "different")
        assert denied["result"]["reason"] == "CHAT_EDIT_SOURCE"
        assert not model.calls
        pending = make_proposal(client, a, saved, "reject")
        assert resolve(client, pending, "reject").json()["result"]["proposal"]["state"] == "rejected"
        assert resolve(client, pending, "confirm").status_code == 409
        model.mode = "invented"
        invalid = make_proposal(client, a, saved, "invalid")
        assert invalid["result"]["reason"] == "CHAT_EDIT_PATCH"
        model.mode = "repeat"
        repeat = make_proposal(client, a, saved, "repeat")
        assert repeat["result"]["reason"] == "CHAT_EDIT_REPEAT"
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.encode()


def test_prose_does_not_create_a_new_section():
    left, body_text, right, _ = section_parts(NOTE, 3)
    assert left + body_text + right == NOTE
    assert replacement_text("One.\n\nTwo.", "\r\n") == "One.\r\n\r\nTwo."
    for value in ("## New section", "line\n---", "<img>", "![alt](x)", "text\rnew", "line\n~~~"):
        with pytest.raises(KnowledgeError):
            replacement_text(value, "\n")


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_save_receipt_recovers_after_lost_outer_commit(database, roots, monkeypatch):
    model = Model()
    with client_for(database, roots, model) as client:
        a, _, saved, original = fixture(client, roots)
        pending = make_proposal(client, a, saved, "lost-after-file-save")
        service = client.app.state.notes
        edit_note = service.edit_note
        def interrupted(*args, **kwargs):
            edit_note(*args, **kwargs)
            raise KnowledgeError("TEST_LOST_RECEIPT", "simulated lost outer commit", 503)
        monkeypatch.setattr(service, "edit_note", interrupted)
        assert resolve(client, pending, "confirm").status_code == 503
        assert client.get(f"{BASE}/receipts/lost-after-file-save", headers=OWNER).json()["result"]["proposal"]["state"] == "pending"
        assert resolve(client, pending, "reject").status_code == 409
        monkeypatch.setattr(service, "edit_note", edit_note)
        recovered = resolve(client, pending, "confirm")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["result"]["proposal"]["receipt"]["version"] == 2
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.replace("Old result.", "Orchid alpha was 41.0.").encode()
        assert len(model.calls) == 3



@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_expired_preview_does_not_create_note_operation(database, roots, monkeypatch):
    from datetime import timedelta
    monkeypatch.setattr("noodlekb.workbench_chat_edit.PROPOSAL_TTL", timedelta(seconds=-1))
    with client_for(database, roots, Model()) as client:
        a, _, saved, original = fixture(client, roots)
        pending = make_proposal(client, a, saved, "expired")
        response = resolve(client, pending, "confirm")
        assert response.status_code == 409 and "CHAT_EDIT_EXPIRED" in response.text
        key = "chat-edit:" + pending["result"]["proposal"]["digest"]
        assert client.get("/v1/note-operations", params={"idempotency_key":key},headers=OWNER).status_code == 404
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.encode()
