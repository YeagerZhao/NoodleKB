import json
import os
from collections import Counter
from contextlib import closing
from threading import Event
from time import sleep
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from noodlekb.answers import AnswerError
from noodlekb.generation_atomic_parallel import compile_outline, run_pool
from noodlekb.generation_atomic_outline import checked_atomic_outline, checked_compact_outline
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_render import _atomic_body
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from noodlekb.jobs.note_generation import NoteGenerationWorker
from test_atomic_outline_planning import sample
from test_generation_api import request_for, source_pdf
from test_read_access import OWNER, app_for, create_client


def test_outline_only_fans_out_at_atomic_boundaries():
    material, wire = sample()
    outline = checked_atomic_outline(wire, material, omissions={"pn": "Layout"})
    plan, payload = compile_outline(outline, material)
    a, b = compiled_atoms(plan)
    assert a["block_keys"] == ["body"]
    assert len(b["block_keys"]) == 2
    assert b["primary_unit_ids"] == ["b", "c"] and b["shared_unit_ids"] == ["a"]
    assert [s["title"] for s in payload["atomic_reader_sections"][b["atom_key"]].values()] == ["Setup", "Result"]


def test_later_page_illustrating_an_earlier_goal_is_available_to_its_writer():
    from noodlekb.generation_workflow_v4 import SHARED_FIGURE_POLICY

    material, wire = sample()
    material.update(figure_binding_policy=SHARED_FIGURE_POLICY, page_count=3,
                    visuals=[{"visual_id": "v", "page": 3, "type": "image"}])
    material["units"].append({"unit_id": "v", "kind": "visual_evidence", "page": 3,
                              "text": "Example of the definition."})
    for i, row in enumerate(wire["atomics"]):
        row["goal"] = {"goal_id": f"goal-{i}", "must_cover": [row["title"]],
                       "required_figure_ids": ["v"] if i == 0 else []}
    outline = checked_atomic_outline(wire, material, omissions={"pn": "Layout"})
    plan, _ = compile_outline(outline, material)
    first, second = compiled_atoms(plan)
    assert first["goal"]["required_figure_ids"] == ["v"]
    assert set(first["shared_unit_ids"]) == {"v", "c"}
    assert second["goal"]["required_figure_ids"] == [] and "v" in second["primary_unit_ids"]
    assert outline["atomics"][0]["shared_unit_ids"] == []
    assert compile_outline(outline, material)[0] == plan


def test_compact_heading_after_preface_preserves_prefix_and_real_boundaries():
    material, wire = sample()
    a, b = wire["atomics"]
    a.update(start_index=1, shared_indices=[0])
    b.update(start_index=2, shared_indices=[0])
    frozen = checked_compact_outline(wire, material, {"pn": "Layout"}, {0, 1, 2})
    assert frozen["atomics"][0]["primary_unit_ids"] == ["a", "b"]
    assert frozen["atomics"][0]["shared_unit_ids"] == []
    assert frozen["atomics"][1]["primary_unit_ids"] == ["c"]
    assert frozen["atomics"][1]["shared_unit_ids"] == ["a"]


def test_model_headings_do_not_change_outline_or_code():
    body = "## 模型额外标题\n\n\x60\x60\x60py\n# Keep code comment\n\x60\x60\x60"
    assert _atomic_body(body) == "**模型额外标题**\n\n\x60\x60\x60py\n# Keep code comment\n\x60\x60\x60"


def test_pool_drains_out_of_order_and_respects_reference_budget():
    first_started, let_first_finish = Event(), Event()

    def write(task):
        if task == "first":
            first_started.set()
            assert let_first_finish.wait(3)
        elif task == "second":
            assert first_started.wait(3)
        return task

    with closing(run_pool([("first", 6), ("second", 4), ("third", 7)],
                                                   write, workers=3, capacity=10)) as results:
        observed = next(results)
        let_first_finish.set()
        assert observed == "second"
        assert list(results) == ["first", "third"]


class Provider:
    parallel_safe = True
    config = SimpleNamespace(profile_hash="atomic-integration", input_token_limit=200000, max_output_tokens=8000)

    def __init__(self):
        self.calls = []
        self.first_failed = False
        self.second_called = Event()

    def generate(self, messages, before_send):
        assert before_send() is True
        wire = json.loads(messages[-1]["content"])
        operation, inputs = wire["operation"], wire["inputs"]
        task = inputs.get("task", {})
        self.calls.append((operation, task.get("title")))
        if operation == "plan":
            starts = [c["first_index"] for c in inputs["page_cards"]]
            payload = {"version": "atomic-section-outline-v1", "title": "学习笔记", "atomics": [
                {"title": "第一条主线", "question": "学什么？", "start_index": starts[0]},
                {"title": "第二条主线", "question": "怎么学？", "start_index": starts[1],
                 "sections": [{"title": "要点", "focus": "解释机制"}]},
            ]}
            tokens = 11
        elif operation == "draft":
            if task["title"] == "第一条主线" and not self.first_failed:
                assert self.second_called.wait(5), "Tasks ran serially"
                sleep(.10)
                self.first_failed = True
                raise AnswerError("answer_timeout")
            if task["title"] == "第二条主线":
                self.second_called.set()
                assert next(iter(inputs["reader_sections"].values()))["focus"] == "解释机制"
            payload = {"atom_key": task["atom_key"], "title": task["title"], "gaps": [], "blocks": [
                {"block_key": task["block_keys"][0], "markdown": "## 模型附加标题\n\n这一段解释基本机制。",
                 "evidence_ids": task["primary_unit_ids"]},
            ]}
            tokens = 21 if task["title"] == "第一条主线" else 22
        else:
            assert operation == "review_candidate"
            assert inputs["markdown"].index("## 第一条主线") < inputs["markdown"].index("## 第二条主线")
            assert "### 要点" in inputs["markdown"]
            payload = {"passed": True, "checked_atom_keys": [a["atom_key"] for a in inputs["blocks"]], "issues": []}
            tokens = 31
        return SimpleNamespace(payload=payload, usage={"total_tokens": tokens}, elapsed_seconds=0, model="fake")


def test_owner_route_persists_parallel_success_then_only_retries_missing_atom(database, roots, monkeypatch):
    monkeypatch.setattr(NoteGenerationWorker, "start", lambda self: None)
    with TestClient(app_for(database, roots)) as client:
        source = source_pdf(client, roots)
        generation = client.app.state.generation
        provider = Provider()
        model = GenerationModel(provider, plan_version=SECTION_PLAN_VERSION)
        model.requires_cloud = False
        generation.model = model
        payload = request_for(source, atomic_concurrency=3)
        queued = client.post("/v1/note-generation", headers=OWNER, json=payload)
        assert queued.status_code == 202, queued.text
        job_id = queued.json()["job_id"]
        assert client.post("/v1/note-generation", headers=OWNER,
                           json=payload | {"atomic_concurrency": 6}).status_code == 409
        first = generation.run(job_id)
        assert first["state"] == "FAILED", first["error_code"]
        assert first["error_code"] == "GENERATION_ANSWER_TIMEOUT"
        assert first["progress"]["atomic_parallel"]["completed"] == 1
        assert not (roots[0] / "notes/lecture.md").exists()
        route = f"/v1/note-generation/{job_id}"
        assert client.post(route + "/resume", headers=OWNER).status_code == 202
        done = generation.run(job_id)
        assert done["state"] == "COMPLETED", done["error_code"]
        assert Counter(provider.calls) == {("plan", None): 1, ("draft", "第一条主线"): 2,
                                            ("draft", "第二条主线"): 1, ("review_candidate", None): 1}
        receipt_lists = done["progress"]["atomic_write_receipts"].values()
        assert sorted(len(x) for x in receipt_lists) == [1, 2]
        assert sorted(r["usage"]["total_tokens"] for rs in receipt_lists for r in rs
                      if r["usage"] != "unknown") == [21, 22]
        note = (roots[0] / "notes/lecture.md").read_text(encoding="utf8")
        assert [line for line in note.splitlines() if line.startswith("#")] == [
            "# 学习笔记", "## 第一条主线", "## 第二条主线", "### 要点"]
        assert "**模型附加标题**" in note
        assert "快速导航" not in note and "noodlekb-block" not in note
        url = '/v1/notes/' + done["result"]["note_id"] + '?include_outline=true'
        assert client.get(url, headers=create_client(client, "no-pdf")).status_code == 404
        published = client.get(url, headers=OWNER).json()

        def page_map(result):
            headings = result["markdown"].splitlines()
            return {headings[int(line) - 1]: pages for line, pages in result["pdf_outline"].items()}

        mapping = page_map(published)
        assert mapping["## 第一条主线"] == [1]
        assert mapping["### 要点"] == mapping["## 第二条主线"] == [2, 3, 4]
        if os.name == "nt":
            # An edit alters the line offsets, but the same note + source + unique
            # title path still provides a reading anchor (not proof of new prose).
            fields = {k: published[k] for k in ("relative_path", "title", "source_file_id",
                                                 "source_revision_id", "source_view_id", "source_scope")}
            edit = dict(fields, markdown=note.replace("### 要点", "补充。\n\n### 要点"),
                        base_revision_id=published["revision_id"], idempotency_key="reflow")
            assert client.put(url, headers=OWNER, json=edit).status_code == 200
            assert page_map(client.get(url, headers=OWNER).json()) == mapping
