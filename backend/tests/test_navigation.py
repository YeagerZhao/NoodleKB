"""Graph acceptance with real publication, authorization and disposable PG data."""
import os

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from noodlekb.navigation import parse_topics
from noodlekb.navigation_store import edges, nodes
from test_notes import note_request
from test_read_access import OWNER, OWNER_KEY, app_for, create_client, grant
from test_workbench_session import ORIGIN, OTHER, SAME, login

URL = "/v1/workbench/navigation"


def source(client, roots, name):
    path = f"{name}.md"
    (roots[0] / path).write_text(f"# {name}\nLine two\nLine three\n", encoding="utf-8")
    return client.app.state.service.sync_markdown(path)


def publish(client, document, path, title, text):
    return client.app.state.notes.create_note(**note_request(
        document, idempotency_key=path, relative_path=f"notes/{path}.md", title=title, markdown=text))


def share(client, document, shared=True, headers=OWNER):
    return client.post(URL + "/visibility", headers=headers, json={
        "file_id": document["file_id"], "revision_id": document["revision_id"], "shared": shared,
    })


def graph(client, headers=OWNER):
    response = client.get(URL, headers=headers)
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    assert set(response.json()) == {"nodes", "edges"}
    return response.json()


def test_only_explicit_frontmatter_tags():
    assert parse_topics("---\r\ntopics:\r\n  - ＡＩ\r\n  - ai\r\n  - '机器   学习'\r\n---\r\n") == ("AI", "机器 学习")
    assert parse_topics("---\ntopics: [RAG, 'one, two', {text: ignored}]\n---") == ("RAG", "one, two")
    assert parse_topics("---\ntopics: [unclosed\n---") == ()
    assert parse_topics("# topics: [outside]\n") == ()


def test_private_grant_is_not_shared_and_routes_honor_web_session(database, roots):
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        first = source(client, roots, "source")
        second = source(client, roots, "hidden-source")
        publish(client, first, "one", "First", "---\ntopics: [RAG]\n---\n[[Hidden note]]")
        publish(client, second, "two", "Hidden note", "---\ntopics: [rag, private-tag]\n---\n[[First]]")
        client.app.state.notes.save_standalone(
            idempotency_key="unbound", relative_path="notes/own.md", title="Owner only",
            markdown="---\ntopics: [private-standalone]\n---\n[[First]]")
        reader = create_client(client, "reader")
        grant(client, "reader", first)
        private_graph = "/v1/workbench/library/graph"
        assert client.get(private_graph, headers=reader).status_code == 403
        assert graph(client, reader) == graph(client) == {"nodes": [], "edges": []}
        assert share(client, first, headers=reader).status_code == 403
        assert client.post(URL + "/rebuild", headers=reader).status_code == 403
        assert client.get(URL + "?manage=true", headers=reader).status_code == 403
        assert login(client, OWNER_KEY).status_code == 200
        library = client.get(private_graph, headers=SAME).json()
        assert {item["title"] for item in library["nodes"] if item["kind"] == "note"} == {"First", "Hidden note"}
        assert len([edge for edge in library["edges"] if edge["relation"] == "source"]) == 2
        assert graph(client, reader) == {"nodes": [], "edges": []}
        assert share(client, first, headers=OTHER).status_code == 403
        choices = client.get(URL + "?manage=true", headers=SAME).json()["choices"]
        assert {row["path"]: row["notes"] for row in choices} == {
            "source.md": ["First"], "hidden-source.md": ["Hidden note"]}
        assert share(client, first, headers=SAME).status_code == 200
        view = graph(client, reader)
        assert graph(client, SAME) == view
        assert {node["title"] for node in view["nodes"]} == {"First", "source.md", "RAG"}
        assert [node["unresolved"] for node in view["nodes"] if node["kind"] == "note"] == [1]
        assert "Hidden" not in str(view)
        assert share(client, second).status_code == 200
        assert graph(client, reader) == view  # no hidden names, edges, counts or tag spelling
        both = graph(client)
        assert len([edge for edge in both["edges"] if edge["relation"] == "link"]) == 2
        assert sorted(node["count"] for node in both["nodes"] if node["kind"] == "topic") == [1, 2]
        grant(client, "reader", second)
        assert graph(client, reader) == both
        grant(client, "reader", second, allowed=False)
        assert graph(client, reader) == view
        assert share(client, second, False).status_code == 200
        assert graph(client) == view
        assert share(client, first, False).status_code == 200
        assert graph(client, reader) == {"nodes": [], "edges": []}
        # Removing from navigation never revokes the independent source read grant.
        assert client.get(f'/v1/files/{first["file_id"]}/read', headers=reader).status_code == 200


def test_missing_ambiguous_and_explicit_links_rebuild_without_guessing(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = source(client, roots, "document")
        publish(client, document, "main", "Start",
                "---\ntopics: [AI]\nother: '[[unrelated]]'\n---\n"
                "[[Duplicate]] [[unknown]] [[notes/two.md#Heading|Alias]]\n"
                "`[[one]]`\n```md\n[[one]]\n```\n\\[[one]]\n![[one]]")
        publish(client, document, "one", "Duplicate", "# One")
        second = publish(client, document, "two", "Duplicate", "# Two")
        assert share(client, document).status_code == 200
        view = graph(client)
        assert next(node for node in view["nodes"] if node["title"] == "Start")["unresolved"] == 2
        link, = [edge for edge in view["edges"] if edge["relation"] == "link"]
        assert link["target"] == "note:" + second["note_id"]
        with database.begin() as connection:
            connection.execute(nodes.delete())
            assert not connection.execute(select(edges)).first()
        assert client.post(URL + "/rebuild", headers=OWNER).json() == view


def test_current_source_and_bound_history_remain_distinct(database, roots):
    with TestClient(app_for(database, roots)) as client:
        initial = source(client, roots, "book")
        saved = publish(client, initial, "summary", "Summary", "# Summary")
        reader = create_client(client, "reader")
        grant(client, "reader", initial)
        assert share(client, initial).status_code == 200
        (roots[0] / "book.md").write_text("# New edition\nUpdated\n", encoding="utf-8")
        updated = client.app.state.service.sync_markdown("book.md")
        assert share(client, initial).status_code == 409
        view = graph(client)
        original, note = view["nodes"]
        assert original["evidence"]["revision_id"] == updated["revision_id"]
        assert note["evidence"]["revision_id"] == initial["revision_id"]
        assert note["evidence"]["source_stale"] is True
        edge, = view["edges"]
        assert edge["note_revision_id"] == saved["revision_id"]
        assert edge["source_revision_id"] == initial["revision_id"]
        assert edge["source_view_id"] == initial["view_id"]
        assert edge["source_scope"] == {"line_start": 1, "line_end": 3}
        assert graph(client, reader) == {"nodes": [note], "edges": []}
        grant(client, "reader", updated)
        assert graph(client, reader) == view
        grant(client, "reader", initial, allowed=False)
        assert graph(client, reader) == {"nodes": [original], "edges": []}


@pytest.mark.skipif(os.name != "nt", reason="Saved note edits require Windows exclusive handles")
def test_published_revision_replaces_old_topics_and_links(database, roots):
    with TestClient(app_for(database, roots)) as client:
        document = source(client, roots, "document")
        saved = publish(client, document, "draft", "Intro", "---\ntopics: [Before]\n---\n[[End]]")
        publish(client, document, "end", "End", "# End")
        assert share(client, document).status_code == 200
        assert any(edge["relation"] == "link" for edge in graph(client)["edges"])
        client.app.state.notes.edit_note(saved["note_id"], base_revision_id=saved["revision_id"],
            **note_request(document, idempotency_key="edit", relative_path="notes/draft.md",
                           markdown="---\ntopics: [After]\n---\nNew text"))
        result = graph(client)
        assert not any(edge["relation"] == "link" for edge in result["edges"])
        assert [node["title"] for node in result["nodes"] if node["kind"] == "topic"] == ["After"]
