"""Non-generating context retrieval uses the same live permission checks."""
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from noodlekb.retrieval import _fragment_matches
from noodlekb.source_refs import parse_source_ref
from test_read_access import app_for, create_client, grant, rpc
from test_search_api import structured
from test_qa_api import setup


def test_http_mcp_context_is_generation_independent_and_preserves_search(database, roots):
    with TestClient(app_for(database, roots)) as client:
        service, document, reader = setup(client, roots)
        provider = service.answer_client
        service.answer_client = None
        service.allow_generation_cloud = False
        for expansion in ("none", "adjacent"):
            arguments = {"query": "conditions", "expansion": expansion}
            expected = deepcopy(service.search("conditions", actor=client.app.state.access.authenticate(reader["Authorization"][7:])))
            http = client.post("/v1/retrieve-context", headers=reader, json=arguments)
            assert http.status_code == 200 and http.headers["cache-control"] == "no-store"
            result = http.json()
            assert result["retrieval"] == expected
            if expansion == "none":
                mcp = rpc(client, reader, "tools/call", {"name": "search", "arguments": {"query": "conditions"}}).json()["result"]
                assert not mcp.get("isError")
                evidence = structured(mcp)["results"]
                assert structured(mcp)["status"] == "retrieved"
                assert [e["text"] for e in evidence] == [u["text"] for u in result["context"]["units"]]
                for item in evidence:
                    identity = parse_source_ref(item["source_ref"])
                    assert identity["revision_id"] == document["revision_id"] and identity["view_id"] == document["view_id"]
            assert set(result["context"]) == {"units", "audit"}
            assert result["context"]["audit"]["expansion"] == expansion
            for unit in result["context"]["units"]:
                citation = unit["citation"]
                doc = service.read_revision(**citation["read_args"], actor=client.app.state.access.authenticate(reader["Authorization"][7:]))
                assert _fragment_matches(doc, citation["locator"], unit["text"])
                assert citation["revision_id"] == document["revision_id"] and citation["view_id"] == document["view_id"]
        assert provider.calls == []
        assert client.post("/v1/retrieve-context", json={"query": "conditions"}).status_code == 401
        ungranted = create_client(client, "no-context-grant")
        denied = client.post("/v1/retrieve-context", headers=ungranted, json={"query": "conditions", "expansion": "adjacent"})
        assert denied.status_code == 200 and denied.json()["context"]["units"] == []
        for body in ({"query": "conditions", "expansion": "all"},
                     {"query": "conditions", "search_result": result["retrieval"]},
                     {"query": "conditions", "allow_generation_cloud": True}):
            assert client.post("/v1/retrieve-context", headers=reader, json=body).status_code == 422


@pytest.mark.parametrize("change", ["revoke", "withdraw", "observation", "new_revision", "new_view"])
def test_context_delivery_rechecks_current_state_after_fixed_read(database, roots, change):
    from datetime import datetime, timezone
    from noodlekb.models import SourceFile
    with TestClient(app_for(database, roots)) as client:
        service, document, reader = setup(client, roots)
        original_read, changed = service.read_revision, False
        def read_then_change(*args, **kwargs):
            nonlocal changed
            data = original_read(*args, **kwargs)
            if not changed:
                changed = True
                if change == "revoke":
                    client.app.state.access.set_grant("answer-reader", document["file_id"], document["revision_id"], document["view_id"], False)
                elif change == "new_revision":
                    (roots[0] / "public.md").write_text("# New revision\nNo old evidence.\n", encoding="utf-8")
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
            return data
        # Keep the trusted search result, then trigger the race in shared assembly.
        trusted = service.search("conditions", actor=client.app.state.access.authenticate(reader["Authorization"][7:]))
        service.search = lambda *args, **kwargs: trusted
        service.read_revision = read_then_change
        response = client.post("/v1/retrieve-context", headers=reader, json={"query": "conditions", "expansion": "adjacent"})
        assert response.status_code == 409 and response.json()["code"] == "ANSWER_EVIDENCE_CHANGED"
        assert "The fixture requires" not in response.text and service.answer_client.calls == []
