"""Offline providers with actual PostgreSQL publication, editing and project APIs."""
import json
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from noodlekb import concept_store
from noodlekb.concept_api import _extract
from noodlekb.errors import KnowledgeError
from noodlekb.generation import GenerationService
from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from test_project_note_topics import PROJECTS, _generate, _graph, _pdf, _project
from test_read_access import OWNER, app_for, create_client, grant


DEFINITION = "对训练集重复采样，训练多棵决策树，再通过投票得到分类结果。"


@pytest.fixture
def workspace(database, roots):
    with TestClient(app_for(database, roots)) as client:
        client.app.state.service.allow_generation_cloud = True
        yield client, _project(client, "A")


class StudyWriter:
    """Supply just the model's replies. Keep all real plan and evidence validation."""
    parallel_safe = False
    config = SimpleNamespace(profile_hash="study-writer-v1", max_output_tokens=4096, input_token_limit=65536)

    def __init__(self, name):
        self.name = name
        self.calls = []

    def generate(self, messages, before_send):
        assert before_send()
        request = json.loads(messages[-1]["content"])
        op, inputs = request["operation"], request["inputs"]
        self.calls.append(op)
        if op == "plan":
            aliases = ["Random Forest"] if self.name == "随机森林" else ["随机森林"]
            payload = {
                "version": "atomic-section-outline-v1", "title": self.name,
                "atomics": [{"title": self.name, "question": "如何提高分类稳定性？", "start_anchor": inputs["page_cards"][0]["anchor"],
                             "goal": {"goal_id": "g1", "must_cover": ["说明投票分类"], "required_figure_ids": []}}],
                "topic_candidates": [{"name": self.name, "aliases": aliases, "role": "main",
                                      "definition": DEFINITION, "goal_ids": ["g1"]}],
            }
        elif op == "draft":
            task = inputs["task"]
            # Only the first note explicitly introduces the English alias.
            subject = "随机森林（Random Forest）" if self.name == "随机森林" else self.name
            payload = {"atom_key": task["atom_key"], "title": task["title"], "gaps": [],
                       "blocks": [{"block_key": task["block_keys"][0], "markdown": subject + DEFINITION,
                                   "evidence_ids": task["primary_unit_ids"]}]}
        else:
            assert op == "review_candidate"
            atom = inputs["plan"]["sections"][0]["tasks"][0]
            payload = {"passed": True, "issues": [], "checked_atom_keys": [atom["atom_key"]]}
        return SimpleNamespace(payload=payload, usage={"prompt_tokens": 50, "completion_tokens": 20},
                               elapsed_seconds=0.01, model="fixture")


def _publish(client, project, key, name="随机森林"):
    source = _pdf(client, project, key)
    writer = StudyWriter(name)
    model = GenerationModel(writer, plan_version=SECTION_PLAN_VERSION, output_language="zh-CN", workflow_v4=True)
    generator = GenerationService(client.app.state.service, model)
    job = generator.submit_pdf(source["file_id"], f"notes/{key}.md", key, delivery_policy=CLOSEOUT_DELIVERY_POLICY)
    done = generator.run(job["job_id"])
    assert done["state"] == "COMPLETED", done.get("error_code")
    assert writer.calls == ["plan", "draft", "review_candidate"]
    return done["result"]


def _row(client, project, note):
    with client.app.state.service.job_transaction() as session:
        return concept_store.saved(session, project["id"], note["revision_id"])


def _topics(client, project):
    graph = _graph(client, project)
    return {n["id"]: {e["origin"] for e in graph["edges"] if e["target"] == n["id"]}
            for n in graph["nodes"] if n["kind"] == "topic"}


def _endpoint(project, note, action="topics"):
    return f"{PROJECTS}/{project['id']}/notes/{note['note_id']}/{action}"


@pytest.mark.skipif(os.name != "nt", reason="Saved note edits require Windows exclusive handles")
def test_published_bilingual_topic_is_supported_by_current_paragraphs(workspace):
    client, project = workspace
    left = _publish(client, project, "forest-one")
    item, = _row(client, project, left)["items"]
    assert item["aliases"] == ["Random Forest"]
    assert item["supports"][0]["evidence_ids"] and item["supports"][0]["paragraph_digest"]
    assert not _topics(client, project)
    right = _publish(client, project, "forest-two", "Random Forest")
    expected = {"concept:" + item["id"]: {"note:" + n["note_id"] for n in [left, right]}}
    assert _topics(client, project) == expected

    notes = client.app.state.notes
    note = notes.read_note(right["note_id"])
    fields = {k: note[k] for k in ("title", "relative_path", "source_file_id", "source_revision_id",
                                   "source_view_id", "source_scope")}
    edited = notes.edit_note(right["note_id"], base_revision_id=right["revision_id"], idempotency_key="add",
                             markdown=note["markdown"] + "\n\n补充说明。", **fields)
    assert _topics(client, project) == expected
    removed = notes.edit_note(right["note_id"], base_revision_id=edited["revision_id"], idempotency_key="remove",
                              markdown="# 复习\n\n已经删除原先讨论分类算法的段落。", **fields)
    assert _row(client, project, removed)["items"] == []
    assert not _topics(client, project)


def test_projection_failure_keeps_note_and_recovers_from_job_without_model(workspace, monkeypatch):
    client, project = workspace

    def unavailable(*args, **kwargs):
        raise RuntimeError("simulated projection outage")

    with monkeypatch.context() as patch:
        patch.setattr(concept_store, "store", unavailable)
        note = _publish(client, project, "forest-recovery")
    assert client.app.state.notes.read_note(note["note_id"])["revision_id"] == note["revision_id"]
    assert _row(client, project, note) is None
    client.app.state.service.answer_client = SimpleNamespace(generate=lambda *a, **kw: pytest.fail("unexpected send"))
    body = {"note_revision_id": note["revision_id"], "allow_cloud": True}
    for _ in range(2):
        response = client.post(_endpoint(project, note), headers=OWNER, json=body)
        assert response.status_code == 200, response.text
        assert response.json() == {"state": "ready", "reused": True, "count": 1}
    assert _row(client, project, note)["items"][0]["name"] == "随机森林"


@pytest.mark.parametrize("gaps", [
    {"atomic_write_receipts": {"atomic-01": [{"fallback_block_keys": ["case"]}]}},
    {"section_failures": [{"atom_keys": ["atomic-01"]}]},
])
def test_incomplete_revision_keeps_source_but_cannot_support_a_topic(workspace, gaps):
    from sqlalchemy import select
    from noodlekb.generation_models import GenerationJob

    client, project = workspace
    service = client.app.state.service
    left = _publish(client, project, "forest-first")
    right = _publish(client, project, "forest-second")
    assert _topics(client, project)
    # Reproduce a historical projection created before missing drafts were excluded.
    with service.job_transaction() as session:
        job = session.scalar(select(GenerationJob).where(GenerationJob.idempotency_key == "forest-second"))
        job.progress = job.progress | gaps
        session.flush()
        assert concept_store.job_candidates(session, job.job_id) is None
    assert _row(client, project, right)["items"]  # original receipt stays immutable
    history = client.get("/v1/workbench/generation-history", headers=OWNER).json()
    partial = next(entry for entry in history if entry["revision_id"] == right["revision_id"])
    assert partial["generation_state"] == "incomplete"
    graph = _graph(client, project)
    node = next(n for n in graph["nodes"] if n["id"] == "note:" + right["note_id"])
    assert not node.get("can_extract_topics")
    assert any(e["origin"] == node["id"] and e["relation"] == "source" for e in graph["edges"])
    assert not _topics(client, project)
    inventory = client.get(f"{PROJECTS}/{project['id']}/concepts", headers=OWNER).json()
    assert list(inventory["assignments"]) == [left["revision_id"]]
    service.answer_client = SimpleNamespace(generate=lambda *a, **kw: pytest.fail("unexpected send"))
    response = client.post(_endpoint(project, right), headers=OWNER,
                           json={"allow_cloud": True, "note_revision_id": right["revision_id"]})
    assert response.status_code == 409 and response.json()["code"] == "CONCEPT_INCOMPLETE_NOTE"
    third = _publish(client, project, "forest-corrected")
    assert list(_topics(client, project).values()) == [
        {"note:" + n["note_id"] for n in (left, third)}]


def test_old_note_backfill_authorization_evidence_and_explicit_empty(workspace, monkeypatch):
    client, project = workspace
    source = _pdf(client, project, "Random Forest")
    note = _generate(client, source, "legacy")
    other = _project(client, "B")
    reader = create_client(client, "reader")
    grant(client, "reader", source)
    calls = []

    def extract(messages, before_send):
        assert before_send()
        paragraphs = json.loads(messages[-1]["content"])["paragraphs"]
        assert any("Random Forest" in p for p in paragraphs.values())
        calls.append(1)
        invalid = dict(name="随机森林", aliases=["Random Forest"], definition=DEFINITION,
                       role="main", paragraphs=[99999])
        return SimpleNamespace(payload={"topics": [invalid] if len(calls) == 1 else []}, usage={"total_tokens": 30})

    client.app.state.service.answer_client = SimpleNamespace(config=StudyWriter.config, generate=extract)
    url = _endpoint(project, note)
    body = {"note_revision_id": note["revision_id"], "allow_cloud": True}
    assert client.post(url, headers=reader, json=body).status_code == 403
    assert client.post(url, headers=OWNER, json=body | {"allow_cloud": False}).status_code == 403
    assert client.post(_endpoint(other, note), headers=OWNER, json=body).status_code == 409
    assert not calls
    assert client.post(url, headers=OWNER, json=body).status_code == 422
    assert _row(client, project, note) is None
    assert client.post(url, headers=OWNER, json=body).json()["count"] == 0
    assert client.post(url, headers=OWNER, json=body).json()["reused"] is True
    assert len(calls) == 2
    monkeypatch.setattr("noodlekb.note_topics.extract_topics", lambda *a: pytest.fail("explicit empty lost"))
    assert not _topics(client, project)


def test_owner_can_split_and_rejoin_only_visible_project_identities(workspace):
    client, project = workspace
    other = _project(client, "B")
    left = _publish(client, project, "left")
    right = _publish(client, project, "right")
    foreign = _publish(client, other, "foreign")
    local_id = _row(client, project, left)["items"][0]["id"]
    other_id = _row(client, other, foreign)["items"][0]["id"]
    assert local_id != other_id and not _topics(client, other)
    url = _endpoint(project, right, "concept-identity")
    body = {"note_revision_id": right["revision_id"], "concept_id": local_id, "target_id": None}
    assert client.post(url, headers=create_client(client, "reader"), json=body).status_code == 403
    split = client.post(url, headers=OWNER, json=body)
    assert split.status_code == 200, split.text
    assert not _topics(client, project)
    body["concept_id"] = split.json()["concept_id"]
    assert client.post(url, headers=OWNER, json=body | {"target_id": other_id}).status_code == 409
    assert client.post(url, headers=OWNER, json=body | {"target_id": local_id}).status_code == 200
    assert _topics(client, project) == {"concept:" + local_id: {"note:" + n["note_id"] for n in [left, right]}}


def test_backfill_uses_authorized_counter_and_whole_sections_with_original_numbers():
    config = SimpleNamespace(input_token_limit=3600, max_output_tokens=300)
    intro = "随机森林（Random Forest）" + DEFINITION
    text = ["# 课程", "## 分类", intro, "超长段落" * 1000, "## 袋外估计", "袋外估计" + DEFINITION,
            "## 其他方法", "投票方法" + DEFINITION]
    sends = []

    def generate(messages, before_send):
        assert before_send()
        assert 128 + sum(len(m["content"]) for m in messages) + config.max_output_tokens <= config.input_token_limit
        body = json.loads(messages[-1]["content"])
        sends.append(body)
        # The discarded long paragraph exists in the note but is not valid support for this call.
        proposals = [
            dict(name="随机森林", aliases=["Random Forest", "决策树"], definition=DEFINITION,
                 role="main", paragraphs=[3, 6]),
            dict(name="超长段落", aliases=[], definition=DEFINITION, role="core_section", paragraphs=[4]),
            dict(name="深度学习", aliases=["决策树"], definition=DEFINITION, role="core_section", paragraphs=[8]),
        ]
        return SimpleNamespace(payload={"topics": proposals}, usage={"total_tokens": 500})

    service = SimpleNamespace(answer_token_counter=len, index_profile=None, answer_before_send=None,
                              answer_client=SimpleNamespace(config=config, generate=generate))
    rows, _ = _extract(service, "课程", "\n\n".join(text), lambda: None)
    assert len(sends) == 1 and sends[0]["scope"]
    assert sends[0]["paragraphs"] == {str(i): text[i-1] for i in (3, 6, 8)}
    item, = rows
    assert item["name"] == "随机森林" and item["aliases"] == ["Random Forest"]
    assert [s["paragraph"] for s in item["supports"]] == [3]

    # With the configured counter the full prompt fits, whereas UTF-8 byte counting would drop the paragraph.
    text[3] = "超长段落" * 300
    _extract(service, "课程", "\n\n".join(text), lambda: None)
    assert sends[-1]["paragraphs"]["4"] == text[3] and "scope" not in sends[-1]


def test_backfill_declines_without_room_or_outbound_permission():
    client = SimpleNamespace(config=SimpleNamespace(input_token_limit=4096, max_output_tokens=512),
                             generate=lambda *a, **kw: pytest.fail("unauthorized send"))
    service = SimpleNamespace(answer_token_counter=len, index_profile=None, answer_client=client,
                              answer_before_send=lambda _: False)
    with pytest.raises(KnowledgeError) as denied:
        _extract(service, "课程", DEFINITION, lambda: None)
    assert denied.value.code == "TOPICS_DISABLED"
    service.answer_before_send = None
    with pytest.raises(KnowledgeError) as no_room:
        _extract(service, "课程", "## 标题\n\n" + DEFINITION * 500, lambda: None)
    assert no_room.value.code == "TOPIC_BUDGET"
