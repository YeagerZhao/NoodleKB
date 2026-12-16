"""D2 confirmation publishes a searchable note revision shared by Web and MCP."""
import os

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noodlekb.note_models import NoteSearchChunk
from test_read_access import OWNER, create_client, grant, rpc
from test_search_api import structured
from test_workbench_chat import client_for
from test_workbench_chat_edit import Model, fixture, make_proposal, resolve
from test_workbench_session import SAME, login


def test_exact_body_phrase_precedes_frequent_partial_terms(database, roots):
    from test_notes import note_request

    with client_for(database, roots, Model()) as client:
        source, *_ = fixture(client, roots)
        notes = client.app.state.notes
        notes.create_note(**note_request(source, idempotency_key="partial", relative_path="notes/partial.md",
                                         title="A", markdown="# Example\n" + "alpha " * 12))
        exact = notes.create_note(**note_request(
            source, idempotency_key="phrase", relative_path="notes/phrase.md", title="B",
            markdown="# Intro\n" + "alpha " * 8 + "\n\n## Alpha Beta\nDetails."))
        result = client.post("/v1/workbench/search", headers=OWNER, json={
            "query": "alpha beta", "target": "notes", "scope": {"kind": "all"}})
        assert result.status_code == 200
        hits = result.json()["results"]
        assert len(hits) >= 2 and hits[0]["note_id"] == exact["note_id"]
        assert "Alpha Beta" in hits[0]["text"]


@pytest.mark.skipif(os.name != "nt", reason="D2 confirmation uses the Windows note editor")
def test_published_body_changes_in_both_entries_and_respects_revocation(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        source, other, saved, _ = fixture(client, roots)
        reader = create_client(client, "shared-note-reader")
        grant(client, "shared-note-reader", source)
        login(client, reader["Authorization"][7:])

        def web(query):
            response = client.post("/v1/workbench/search", headers=SAME,
                                   json={"query": query, "target": "notes", "scope": {"kind": "all"}})
            assert response.status_code == 200, response.text
            return response.json()["results"]

        def mcp(query, *, prefix=None):
            arguments = {"query": query, "target": "notes"}
            if prefix is not None:
                arguments["prefix"] = prefix
            reply = rpc(client, reader, "tools/call", {
                "name": "NoodleKB_Search", "arguments": arguments,
            }).json()["result"]
            assert not reply.get("isError"), reply
            return structured(reply)["results"]

        before, = web("Old")
        assert before["note_revision_id"] == saved["revision_id"]
        assert "Old result." in before["text"] and before["note_locator"]["line_start"] >= 1
        assert [item["note_revision_id"] for item in mcp("Old")] == [saved["revision_id"]]
        assert web("41.0") == mcp("41.0") == []

        proposal = make_proposal(client, source, saved, "note-body-edit")
        assert proposal["status"] == "edit_preview", proposal
        assert web("41.0") == mcp("41.0") == []  # Preview is not indexed.
        confirmed = resolve(client, proposal, "confirm")
        assert confirmed.status_code == 200, confirmed.text
        revision = confirmed.json()["result"]["proposal"]["receipt"]["revision_id"]
        assert web("Old") == mcp("Old") == []
        result, = mcp("41.0", prefix="a.md")
        assert result["note_revision_id"] == revision
        assert result["source"]["file_id"] == source["file_id"]
        assert result["source"]["revision_id"] == source["revision_id"]
        assert "41.0" in result["text"] and "source_ref" not in result
        assert web("41.0")[0]["note_revision_id"] == revision
        assert mcp("41.0", prefix=other["relative_path"]) == []
        assert len(model.calls) == 3

        with Session(database) as session:
            assert not session.scalar(select(func.count()).select_from(NoteSearchChunk).where(
                NoteSearchChunk.note_revision_id == saved["revision_id"]))

        # A newer source revision does not rewrite the note or reveal the new source.
        original_path = roots[0] / source["relative_path"]
        original_path.write_text("# Orchid\n\nUpdated source.\n", encoding="utf-8")
        updated = client.app.state.service.sync_markdown(source["relative_path"])
        assert updated["revision_id"] != source["revision_id"]
        assert web("41.0")[0]["source_stale"] is True
        outdated, = mcp("41.0")
        assert outdated["source_stale"] is True and outdated["source"]["revision_id"] == source["revision_id"]
        note = client.get(f'/v1/notes/{saved["note_id"]}', headers=OWNER,
                          params={"revision_id": revision}).json()
        assert note["source_stale"] and note["source_revision_id"] == source["revision_id"]
        assert "41.0" in note["markdown"] and "Updated source" not in note["markdown"]
        grant(client, "shared-note-reader", source, allowed=False)
        assert web("41.0") == mcp("41.0") == []
