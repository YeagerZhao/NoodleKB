from fastapi.testclient import TestClient

from noodlekb.api import create_app
from noodlekb.settings import Settings


def test_owner_authentication_and_versioned_read(database, roots):
    url = database.url.render_as_string(hide_password=False)
    knowledge, data = roots
    (knowledge / "guide.md").write_text("# Demo\n\nOriginal content.\n", encoding="utf-8", newline="\n")
    key = "test-owner-key-" + "x" * 32
    app = create_app(Settings(url, knowledge, data, key))
    headers = {"Authorization": f"Bearer {key}"}
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/v1/files").status_code == 401
        assert client.get("/v1/files", headers={"Authorization": "Bearer wrong"}).status_code == 401
        response = client.post("/v1/sync-markdown", json={"relative_path": "guide.md"}, headers=headers)
        assert response.status_code == 200, response.text
        saved = response.json()
        response = client.get(f'/v1/files/{saved["file_id"]}/read',
                              params={"revision_id": saved["revision_id"]}, headers=headers)
        assert response.status_code == 200
        assert response.json()["text"] == "# Demo\n\nOriginal content.\n"
        assert client.get("/v1/files", headers=headers).json()[0]["file_id"] == saved["file_id"]
        denied = client.post("/v1/sync-markdown", json={"relative_path": "../outside.md"}, headers=headers)
        assert denied.status_code == 403


def test_api_view_pins_old_revision_and_rejects_empty_selectors(database, roots):
    knowledge, data = roots
    path = knowledge / "guide.md"
    path.write_text("# Before\n", encoding="utf-8", newline="\n")
    key = "test-owner-key-" + "x" * 32
    app = create_app(Settings(database.url.render_as_string(hide_password=False), knowledge, data, key))
    headers = {"Authorization": f"Bearer {key}"}
    with TestClient(app) as client:
        old = client.post("/v1/sync-markdown", json={"relative_path": "guide.md"}, headers=headers).json()
        path.write_text("# After\n", encoding="utf-8", newline="\n")
        current = client.post("/v1/sync-markdown", json={"relative_path": "guide.md"}, headers=headers).json()
        route = f'/v1/files/{old["file_id"]}/read'
        response = client.get(route, params={"view_id": old["view_id"]}, headers=headers)
        assert response.status_code == 200
        assert response.json()["revision_id"] == old["revision_id"]
        assert response.json()["text"] == "# Before\n"
        assert client.get(route, headers=headers).json()["revision_id"] == current["revision_id"]
        for selector in ("revision_id", "view_id"):
            response = client.get(route, params={selector: ""}, headers=headers)
            assert response.status_code == 422 and response.json()["code"] == "INVALID_REQUEST"
        mismatch = client.get(route, params={"revision_id": current["revision_id"],
                                             "view_id": old["view_id"]}, headers=headers)
        assert mismatch.status_code == 404 and mismatch.json()["code"] == "VIEW_NOT_FOUND"
