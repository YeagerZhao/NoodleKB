"""Real isolated PostgreSQL tests; providers remain synthetic and offline."""
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from noodlekb.models import SourceFile
from test_qa import FakeAnswers
from test_read_access import OWNER, app_for, create_client, grant, rpc
from test_search_api import structured


def setup(client, roots):
    knowledge, _ = roots
    (knowledge / "public.md").write_text("# Conditions\n\nThe fixture requires both conditions.\n", encoding="utf-8")
    service = client.app.state.service
    document = service.sync_markdown("public.md")
    service.index_documents()
    reader = create_client(client, "answer-reader")
    grant(client, "answer-reader", document)
    service.answer_client = FakeAnswers()
    service.allow_generation_cloud = True
    return service, document, reader


def test_http_mcp_and_progress_sse_share_fixed_answer_contract(database, roots):
    with TestClient(app_for(database, roots)) as client:
        service, doc, reader = setup(client, roots)
        args = {"query": "conditions", "allow_generation_cloud": True}
        http = client.post("/v1/ask-knowledge", headers=reader, json=args)
        assert http.status_code == 200 and http.headers["cache-control"] == "no-store"
        body = http.json()
        mcp = rpc(client, reader, "tools/call", {"name": "ask_knowledge", "arguments": args}).json()["result"]
        assert not mcp.get("isError")
        result = structured(mcp)
        assert result["claims"] == body["claims"] and result["citations"] == body["citations"]
        citation, = body["citations"]
        assert all(citation[key] == doc[key] for key in ("file_id", "revision_id", "view_id"))
        read_args = citation["read_args"]
        read = client.get(f'/v1/files/{doc["file_id"]}/read', headers=reader,
                          params={key: value for key, value in read_args.items() if key != "file_id"})
        assert read.status_code == 200 and "both conditions" in read.json()["text"]
        stream = client.post("/v1/ask-knowledge/stream", headers=reader, json=args)
        assert stream.status_code == 200 and stream.headers["cache-control"] == "no-store"
        events = [part for part in stream.text.split("\n\n") if part.strip()]
        assert events[-1].startswith("event: result\n")
        for event in events[:-1]:
            assert event.startswith("event: progress\n")
            assert set(json.loads(event.split("data: ", 1)[1])) == {"stage"}
        assert len(service.answer_client.calls) == 3
        denied = client.post("/v1/ask-knowledge", headers=reader, json={"query": "conditions"})
        assert denied.status_code == 403 and len(service.answer_client.calls) == 3


@pytest.mark.parametrize("change", ["revoke", "disable", "withdraw", "observation", "new_revision", "new_view"])
def test_generation_race_rejects_entire_delivery_and_sse_has_no_body(database, roots, change):
    with TestClient(app_for(database, roots)) as client:
        service, document, reader = setup(client, roots)
        def mutate():
            if change == "revoke":
                client.app.state.access.set_grant("answer-reader", document["file_id"], document["revision_id"], document["view_id"], False)
            elif change == "disable":
                client.app.state.access.set_enabled("answer-reader", False)
            elif change == "new_revision":
                (roots[0] / "public.md").write_text("# Changed\nDifferent conditions.\n", encoding="utf-8")
                service.sync_markdown("public.md")
            else:
                with service.job_transaction() as session:
                    file = session.get(SourceFile, document["file_id"])
                    if change == "withdraw":
                        file.withdrawn_at = datetime.now(timezone.utc)
                    elif change == "observation":
                        file.observation_error = "FILE_UNREADABLE"
                    else:
                        file.indexed_view_id = None
        service.answer_client.change = mutate
        stream = client.post("/v1/ask-knowledge/stream", headers=reader,
                             json={"query": "conditions", "allow_generation_cloud": True})
        assert stream.status_code == 200
        assert "event: error" in stream.text and "ANSWER_EVIDENCE_CHANGED" in stream.text
        assert "event: result" not in stream.text and '"claims"' not in stream.text
        assert "The fixture requires" not in stream.text
        assert len(service.answer_client.calls) == 1


def test_ask_request_rerank_permission_is_strict_and_independent():
    from pydantic import ValidationError
    from noodlekb.qa_api import AskRequest
    defaults = AskRequest(query="public")
    assert defaults.allow_rerank_cloud is False
    opted_in = AskRequest(query="public", allow_rerank_cloud=True)
    assert opted_in.allow_rerank_cloud is True
    assert opted_in.allow_query_cloud is False and opted_in.allow_generation_cloud is False
    with pytest.raises(ValidationError):
        AskRequest(query="public", allow_rerank_cloud="true")


def test_rerank_settings_default_and_separate_environment(monkeypatch, tmp_path):
    from noodlekb.settings import Settings
    monkeypatch.setenv("NOODLE_DATABASE_URL", "postgresql+psycopg://synthetic@localhost/test")
    monkeypatch.setenv("NOODLE_KNOWLEDGE_ROOT", str(tmp_path))
    monkeypatch.setenv("NOODLE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NOODLE_OWNER_KEY", "synthetic-owner-key-"*2)
    monkeypatch.setenv("NOODLE_EMBEDDING_ALLOW_QUERY_CLOUD", "false")
    monkeypatch.setenv("NOODLE_ANSWER_ALLOW_GENERATION_CLOUD", "false")
    for key in ("RERANK_API_KEY", "RERANK_ENDPOINT", "NOODLE_RERANK_ALLOW_CLOUD"):
        monkeypatch.delenv(key, raising=False)
    assert Settings.from_env().rerank_allow_cloud is False
    monkeypatch.setenv("NOODLE_RERANK_ALLOW_CLOUD", "true")
    configured = Settings.from_env()
    assert configured.rerank_allow_cloud is True
    assert configured.embedding_allow_query_cloud is False and configured.answer_allow_generation_cloud is False
    monkeypatch.setenv("RERANK_API_KEY", "synthetic-key")
    with pytest.raises(ValueError, match="together"):
        Settings.from_env()
