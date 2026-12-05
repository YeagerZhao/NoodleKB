"""Two preset selection paths on isolated PostgreSQL with in-memory providers."""
import pytest

from noodlekb.mcp_policy import parse_profiles
from test_hybrid_search import hybrid_service
from test_read_access import OWNER, rpc
from test_search_api import structured
from test_search_presets import prepared


@pytest.mark.parametrize("preset", ["fast", "enhanced"])
def test_context_and_mcp_apply_selection_but_raw_search_top5_stays_unchanged(hybrid_service, preset):
    client, service, _, _, _, _ = prepared(hybrid_service)
    args = {"query": "needle", "preset": preset, "allow_cloud": True, "allow_rerank_cloud": True}
    baseline = client.get("/v1/search", headers=OWNER, params=args).json()
    assert len(baseline["matches"]) == 5
    ids = [m["chunk_id"] for m in baseline["matches"]]
    setattr(service, preset + "_min_score", 1.1)
    same = client.get("/v1/search", headers=OWNER, params=args).json()
    assert [m["chunk_id"] for m in same["matches"]] == ids
    response = client.post("/v1/retrieve-context", headers=OWNER,
        json={k: v for k, v in args.items() if k != "allow_cloud"} | {"allow_query_cloud": True})
    assert response.status_code == 200
    body = response.json()
    assert [m["chunk_id"] for m in body["retrieval"]["matches"]] == ids
    assert body["context"]["units"] == []
    assert body["context"]["audit"]["selection"]["dropped_chunk_ids"] == ids
    client.app.state.mcp_profiles = parse_profiles({"$owner": {
        "allowed_presets": [preset], "default_preset": preset}})
    result = rpc(client, OWNER, "tools/call", {"name": "search", "arguments": {"query": "needle"}}).json()["result"]
    assert not result.get("isError")
    payload = structured(result)
    assert payload["evidence"] == [] and payload["warnings"]
    assert set(payload) == {"evidence", "warnings"}
    assert service.answer_client.calls == []
