"""C3 adapter grants, fixed version filters and result contracts on isolated PG."""

from fastapi.testclient import TestClient

from test_note_api import create_note, note_body
from test_read_access import OWNER_KEY, app_for, create_client, grant
from test_workbench_session import ORIGIN, OTHER, SAME, login


def test_workbench_discovery_scope_is_fixed_and_cannot_fall_back(database, roots):
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        service = client.app.state.service
        docs = {}
        for folder in ("A", "B", "A-extra"):
            directory = roots[0] / folder
            directory.mkdir()
            (directory / "lecture.md").write_text(f"# Orchid\n\nOrchid {folder} evidence.\n", encoding="utf-8")
            docs[folder] = service.sync_markdown(f"{folder}/lecture.md")
        service.index_documents()
        first = docs["A"]
        fixed = {key: first[key] for key in ("file_id", "revision_id", "view_id")}
        scoped = {"kind": "source", **fixed}
        search_url = "/v1/workbench/search"
        source_request = {"query": "Orchid", "scope": scoped}
        saved = create_note(client, note_body(first) | {"title": "Orchid note"})
        reader = create_client(client, "workbench-search-reader")
        grant(client, "workbench-search-reader", first)
        login(client, reader["Authorization"][7:])
        found = client.post(search_url, headers=SAME, json=source_request)
        assert found.status_code == 200, found.text
        hits = found.json()["results"]
        assert hits and {row["file_id"] for row in hits} == {first["file_id"]}
        note_results = client.post(search_url, headers=SAME, json=source_request | {"target":"notes"}).json()["results"]
        assert [row["note_id"] for row in note_results] == [saved["note_id"]]
        assert not note_results[0].get("locator")  # A note hit is not original-source evidence.
        assert client.post("/v1/workbench/ask",headers=SAME,json=source_request).status_code==403
        assert client.post(search_url,headers=SAME,json=source_request | {"tier":"fast"}).status_code==403
        assert client.post(search_url,headers=OTHER,json=source_request).status_code==403
        grant(client,"workbench-search-reader",first,allowed=False)
        result = client.post(search_url,headers=SAME,json=source_request)
        assert result.status_code==409 and result.json()["code"]=="WORKBENCH_SCOPE_CHANGED"

        login(client,OWNER_KEY)
        result = client.post(search_url,headers=SAME,json=source_request | {"scope":{"kind":"folder","folder":"A"}})
        assert result.status_code==200, result.text
        assert result.json()["results"] and all(row["relative_path"].startswith("A/") for row in result.json()["results"])
        assert client.post(search_url,headers=SAME,json=source_request | {"scope":{"kind":"folder","folder":"."}}).status_code==422
        (roots[0] / "A/lecture.md").write_text("# Orchid\n\nNew revision.\n", encoding="utf-8")
        service.sync_markdown("A/lecture.md")
        service.index_documents()
        changed = client.post(search_url,headers=SAME,json=source_request)
        assert changed.status_code==409 and changed.json()["code"]=="WORKBENCH_SCOPE_CHANGED"
