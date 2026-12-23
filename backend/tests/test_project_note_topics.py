"""Project concepts come from published note lineages in the current project."""
import os

import pytest
from fastapi.testclient import TestClient

from noodlekb.folder_sync import sync_folder
from noodlekb.generation import GenerationService
from test_note_generation import FakeGenerationModel
from test_notes import note_request
from test_pdf_ingest import FIXTURES, FakeParser, complete
from test_read_access import OWNER, app_for, create_client, grant


PROJECTS = "/v1/workbench/projects"
TOPIC = ("rag", "检索增强生成（RAG）")


def _project(client, name):
    response = client.post(PROJECTS, headers=OWNER, json={"workspace": "课程", "name": name})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def workspace(database, roots, monkeypatch):
    # Exercise actual PDF registration, generation, publication and graph projection.
    # Only the topic vocabulary and the external providers are controlled.
    monkeypatch.setattr("noodlekb.note_topics.extract_topics",
                        lambda title, markdown, manifest=None: [TOPIC] if "RAG" in markdown else [])
    with TestClient(app_for(database, roots)) as client:
        yield client, _project(client, "A")


def _pdf(client, project, name, *, content=None):
    service = client.app.state.service
    path = f"{project['prefix']}/{name}.pdf"
    marker = content or name
    data = (FIXTURES / "source/reading-guide.pdf").read_bytes()
    (service.knowledge_root / path).write_bytes(data + f"\n% {marker}\n".encode("ascii"))
    job = service.sync_pdf(path, allow_cloud=True)
    return complete(service, FakeParser(marker), job["job_id"])


def _generate(client, document, key):
    generator = GenerationService(client.app.state.service, FakeGenerationModel())
    job = generator.submit_pdf(document["file_id"], f"notes/{key}.md", key)
    done = generator.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    return done["result"]


def _graph(client, project):
    response = client.get(f"{PROJECTS}/{project['id']}/graph", headers=OWNER)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def _assert_topic(graph, *notes):
    topics = [node for node in graph["nodes"] if node["kind"] == "topic"]
    edges = [edge for edge in graph["edges"] if edge["relation"] == "topic"]
    if not notes:
        assert not topics and not edges
        return
    topic, = topics
    assert topic["id"] == "concept:rag" and topic["title"] == TOPIC[1]
    assert set(topic) <= {"id", "kind", "title", "count"}
    assert len(edges) == len(notes)
    assert {edge["origin"] for edge in edges} == {"note:" + note["note_id"] for note in notes}
    assert all(edge["target"] == topic["id"] and set(edge) == {"origin", "target", "relation"}
               for edge in edges)


def test_shared_concept_needs_two_published_sources_in_one_project(workspace):
    client, project = workspace
    other = _project(client, "B")
    first = _pdf(client, project, "RAG-basics")
    second = _pdf(client, project, "RAG-tuning")
    manual = _pdf(client, project, "RAG-manual")
    left = _generate(client, first, "basics")
    _generate(client, _pdf(client, other, "RAG-private"), "private")
    client.app.state.notes.create_note(**note_request(
        manual, source_scope={"page_start": 1, "page_end": 1}, markdown="# RAG\nManual notes."))
    generator = GenerationService(client.app.state.service, FakeGenerationModel())
    job = generator.submit_pdf(second["file_id"], "notes/tuning.md", "tuning")
    # A submitted job, a handwritten note and a generated note in B cannot complete A's pair.
    pending = _graph(client, project)
    _assert_topic(pending)
    _assert_topic(_graph(client, other))
    assert {n["id"] for n in pending["nodes"] if n["kind"] == "source"} == {
        "source:" + doc["file_id"] for doc in (first, second, manual)}
    right = generator.run(job["job_id"])["result"]
    _assert_topic(_graph(client, project), left, right)
    reader = create_client(client, "topic-reader")
    for doc in (first, second):
        grant(client, "topic-reader", doc)
    assert client.get(f"{PROJECTS}/{project['id']}/graph", headers=reader).status_code == 403
    # A private project graph request does not opt either source into shared navigation.
    assert client.get("/v1/workbench/navigation", headers=reader).json() == {"nodes": [], "edges": []}


def test_same_source_and_byte_identical_copies_do_not_inflate_topic_support(workspace):
    client, project = workspace
    first = _pdf(client, project, "RAG-original")
    _generate(client, first, "intro")
    _generate(client, first, "summary")
    _assert_topic(_graph(client, project))
    copy = _pdf(client, project, "RAG-copy", content="RAG-original")
    assert copy["file_id"] != first["file_id"]
    _generate(client, copy, "copy")
    _assert_topic(_graph(client, project))


def test_source_revision_stays_pinned_and_withdrawal_removes_the_pair(workspace):
    client, project = workspace
    first = _pdf(client, project, "RAG-basics")
    second = _pdf(client, project, "RAG-tuning")
    left = _generate(client, first, "basics")
    right = _generate(client, second, "tuning")
    _assert_topic(_graph(client, project), left, right)

    updated = _pdf(client, project, "RAG-tuning", content="replacement")
    assert updated["file_id"] == second["file_id"]
    assert updated["revision_id"] != second["revision_id"]
    view = _graph(client, project)
    _assert_topic(view)
    nodes = {n["id"]: n for n in view["nodes"]}
    assert nodes["source:" + second["file_id"]]["evidence"]["revision_id"] == updated["revision_id"]
    bound = nodes["note:" + right["note_id"]]["evidence"]
    assert bound["source_stale"] and bound["revision_id"] == second["revision_id"]

    service = client.app.state.service
    path = service.knowledge_root / project["prefix"] / "RAG-tuning.pdf"
    path.rename(service.knowledge_root / "outside.pdf")
    assert sync_folder(service, prefix=project["prefix"])["withdrawn"]
    remaining = _graph(client, project)
    _assert_topic(remaining)
    assert {n["id"] for n in remaining["nodes"]} == {
        "source:" + first["file_id"], "note:" + left["note_id"]}


def test_unavailable_extraction_does_not_hide_originals_or_source_bindings(workspace, monkeypatch):
    client, project = workspace
    first = _pdf(client, project, "RAG-first")
    second = _pdf(client, project, "RAG-second")
    left = _generate(client, first, "first")
    right = _generate(client, second, "second")

    def unavailable(title, markdown, manifest=None):
        raise ValueError("private extraction error")

    monkeypatch.setattr("noodlekb.note_topics.extract_topics", unavailable)
    graph = _graph(client, project)
    _assert_topic(graph)
    assert "private extraction error" not in str(graph)
    assert {(e["origin"], e["target"]) for e in graph["edges"] if e["relation"] == "source"} == {
        ("note:" + left["note_id"], "source:" + first["file_id"]),
        ("note:" + right["note_id"], "source:" + second["file_id"]),
    }


@pytest.mark.skipif(os.name != "nt", reason="Saved note edits require Windows exclusive handles")
def test_generated_note_edits_use_current_body_and_keep_generated_lineage(workspace):
    client, project = workspace
    left = _generate(client, _pdf(client, project, "RAG-first"), "first")
    right = _generate(client, _pdf(client, project, "RAG-second"), "second")
    notes = client.app.state.notes
    original = notes.read_note(right["note_id"])
    fields = {key: original[key] for key in ("title", "relative_path", "source_file_id",
                                            "source_revision_id", "source_view_id", "source_scope")}
    _assert_topic(_graph(client, project), left, right)
    edited = notes.edit_note(right["note_id"], base_revision_id=right["revision_id"],
                             idempotency_key="revise", markdown="# Review\nUnrelated text.", **fields)
    _assert_topic(_graph(client, project))
    revised = notes.edit_note(right["note_id"], base_revision_id=edited["revision_id"],
                              idempotency_key="restore-topic", markdown="# Review\nRAG revisited.", **fields)
    graph = _graph(client, project)
    _assert_topic(graph, left, right)
    current = next(n for n in graph["nodes"] if n["id"] == "note:" + right["note_id"])
    assert current["evidence"]["note_revision_id"] == revised["revision_id"]
