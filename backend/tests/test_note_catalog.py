import os

import pytest
from fastapi.testclient import TestClient

from noodlekb.note_catalog import catalog
from test_generation_quality_flow import quality_generation
from test_note_api import create_note, markdown_source, note_body
from test_pdf_ingest import pdf_service
from test_read_access import OWNER, app_for, create_client, grant

PATH = "/v1/workbench/note-catalog"


def test_catalog_boundaries_and_fixed_topics(database, roots):
    with TestClient(app_for(database, roots)) as client:
        source = markdown_source(client, roots)
        reader = create_client(client, "catalog-reader")
        grant(client, "catalog-reader", source)
        first = create_note(client, note_body(source) | {
            "markdown": "---\ntopics: [SVM, 规范]\n---\n# Soft margin\n"})
        create_note(client, note_body(source, key="kernel", path="notes/kernel.md") | {"title": "Kernel"})
        assert client.get(PATH, headers=reader).status_code == 403
        assert client.get(PATH, headers=OWNER, params={"title": "%"}).json()["items"] == []
        assert client.get(PATH, headers=OWNER, params={"limit": 1}).json()["next_offset"] == 1
        (roots[0] / "svm.md").write_bytes(b"# new version\n")
        client.app.state.service.sync_markdown("svm.md")
        response = client.get(PATH, headers=OWNER, params={"file_id": source["file_id"],
                              "stale": "true", "topic": "ｓｖｍ", "visibility": "PRIVATE"})
        [row] = response.json()["items"]
        assert row["note_revision_id"] == first["revision_id"] and row["revision_id"] == source["revision_id"]
        assert row["topics"] == ["SVM", "规范"] and row["generation"] is None
        assert "markdown" not in row and response.headers["cache-control"] == "no-store"


@pytest.mark.skipif(os.name != "nt", reason="Manual edits require Windows handles.")
def test_generated_directory_is_historical_after_edit(quality_generation):
    generator, service, _, _, source, job = quality_generation
    saved = generator.run(job)["result"]
    note = generator.notes.read_note(saved["note_id"])
    [item] = catalog(service)["items"]
    generated = item["generation"]
    assert generated["note_revision_id"] == note["revision_id"]
    assert [a["atom_key"] for a in generated["atoms"]] == ["a0", "a1"]
    assert all(a["title"] and a["job_id"] == job and a["evidence_ids"] for a in generated["atoms"])
    generator.notes.edit_note(note["note_id"], base_revision_id=note["revision_id"],
                              idempotency_key="manual", markdown="# Revised\nNew chapter.\n",
                              **{k: note[k] for k in ("title", "relative_path", "source_file_id",
                                 "source_revision_id", "source_view_id", "source_scope")})
    [updated] = catalog(service, source_revision_id=source["revision_id"])["items"]
    assert updated["generation"] == generated and updated["version"] == 2
    assert updated["note_revision_id"] != generated["note_revision_id"]
    assert updated["title"] == "Revised"
    assert catalog(service, title="Revised")["items"] == [updated]
