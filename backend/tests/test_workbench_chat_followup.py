"""D4 follows only saved, authorized receipts in the current thread."""
import os

import pytest

from noodlekb.access import OWNER as OWNER_ACTOR
from noodlekb.workbench_chat_followup import edit_request, source_pages
from noodlekb.workbench_chat_store import ChatStore
from test_generation_api import FakeGenerationModel, source_pdf
from test_workbench_chat import BASE, KEYS, authorized_turn as body, client_for
from test_workbench_chat_edit import resolve
from test_workbench_chat_generation import GEN, ask, settings
from test_workbench_session import SAME, login_with_models

windows = pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")


def test_direct_section_request_only():
    assert edit_request("请把刚才那篇的第 2 节改短") == 2
    assert edit_request("精简第十二节") == 12
    assert edit_request("继续精简这一节") == -1
    assert edit_request("修改第一节和第二节") == 0
    assert edit_request("改短另一篇的第二节") == 0
    for text in ("如何修改第二节？", "不要改写第一节", "生成笔记", "第二节讲了什么"):
        assert edit_request(text) is None


def test_prefetch_requires_unambiguous_manifest_and_room_to_propose():
    task = {"previous_line": None}
    head = {"title": "Identity", "line_start": 12}
    ids = ["p5-b11", "p5-b12"]
    note = {"assembly_manifest": {"sections": [{"title": "Identity", "atom_keys": ["a"]}],
                                  "atoms": [{"atom_key": "a", "evidence_ids": ids}]}}
    assert source_pages(task, note, head) == (5,)
    ids.append("p6-b13")
    assert source_pages(task, note, head) == (5, 6)
    ids.append("p7-b11")
    assert source_pages(task, note, head) == ()


class Model:
    mode = "ok"
    supports_agent_step = True

    def __init__(self):
        self.calls = []
        self.decision = {"action": "prepare_generation"}


    def invoke(self, task, data, *, guard):
        guard()
        if task == "agent_step":
            if callable(self.decision):
                return self.decision(data), {}
            return self.decision, {}
        self.calls.append(data)
        obs = data["observations"]
        if not obs:
            return {"action": "read_note_section", "section": data["headings"][-1]["section"]}, {}
        if self.mode == "unknown":
            return {"action": "write_file"}, {}
        if self.mode == "budget":
            return {"action": "read_source_page", "page": len(obs)}, {}
        if self.mode == "invent":
            return {"action": "propose_note_edit", "replacement": "oops", "evidence_ids": ["fake"]}, {}
        if self.mode == "repeat" or len(obs) == 1:
            return {"action": "read_source_page", "page": 2}, {}
        replacement = "一句。二句。三句。" if "三句话" in data["question"] else f"Short {len(self.calls)}."
        if any(block.get("body") == "Short 2." for block in obs):
            replacement = f"S{len(self.calls)}."
        return {"action": "propose_note_edit", "replacement": replacement,
                "evidence_ids": [obs[-1]["evidence"][0]["id"]]}, {}


def start(client, roots):
    login_with_models(client)
    source = source_pdf(client, roots)
    client.app.state.generation.model = FakeGenerationModel()
    first = ask(client, body("gen", [source], "生成笔记"), SAME)
    return source, first


def generate(client, source, turn, path="notes/lecture.md"):
    request = settings(client, source, turn) | {"relative_path": path}
    job_id = client.post(GEN, headers=SAME, json=request).json()["job_id"]
    return client.app.state.generation.run(job_id)


def follow(turn, key="follow", text="把刚才那篇的第二节改短", docs=None):
    if docs is None:
        docs = [turn["result"]["generation"]["source"]]
    return body(key, docs, text, turn["thread_id"])


@windows
def test_edit_receipts_outlive_51_answers_without_crossing_focus_or_skipping_blockers(database, roots):
    model = Model()
    store = ChatStore(database)
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        model.decision = dict(action="propose_note_edit")
        job = generate(client, source, first)
        thread = first["thread_id"]

        def answer(doc, key):
            refs = (tuple(doc[k] for k in KEYS),)
            turn, lease = store.submit(OWNER_ACTOR, thread, key, "复习问题", refs)
            assert store.advance(OWNER_ACTOR, turn["turn_id"], lease, "answered",
                                 result={"paragraphs": [{"text": "复习回答"}]})

        for i in range(51):
            answer(source, f"qa-{i}")
        assert first["turn_id"] not in {t["turn_id"] for t in store.history(OWNER_ACTOR, thread)}
        other = roots[0] / "other.md"
        other.write_text("# Other", encoding="utf8")
        answer(client.app.state.service.sync_markdown(other.name), "switch")
        assert ask(client, follow(first, "implicit", docs=[]), SAME)["status"] == "needs_clarification"
        assert not model.calls
        preview = ask(client, follow(first, "explicit", docs=[source]), SAME)
        assert preview["status"] == "edit_preview", preview
        assert preview["result"]["task"]["revision_id"] == job["result"]["revision_id"]
        for i in range(51):
            answer(source, f"pending-{i}")
        assert ask(client, follow(first, "waiting"), SAME)["result"]["reason"] == "CHAT_CONTINUE_PENDING"
        assert resolve(client, preview, "reject").status_code == 200
        model.decision = dict(action="prepare_generation")
        second = ask(client, body("again", [source], "再生成一份笔记", thread), SAME)
        model.decision = dict(action="propose_note_edit")
        assert ask(client, follow(first, "early"), SAME)["result"]["reason"] == "CHAT_CONTINUE_UNSAVED"
        generate(client, source, second, "notes/second.md")
        assert ask(client, follow(first, "two"), SAME)["result"]["reason"] == "CHAT_CONTINUE_AMBIGUOUS"
        assert len(model.calls) == 2


@windows
def test_confirm_recover_repeat_and_stale(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        model.decision = dict(action="propose_note_edit")
        assert ask(client, follow(first, "early"), SAME)["result"]["reason"] == "CHAT_CONTINUE_UNSAVED"
        job = generate(client, source, first)
        path = roots[0] / "notes/lecture.md"
        original = path.read_bytes()
        pending = ask(client, follow(first), SAME)
        assert pending["status"] == "edit_preview", pending
        result = pending["result"]
        assert result["task"]["from_turn_id"] == first["turn_id"]
        assert result["task"]["job_id"] == job["job_id"]
        assert result["task"]["revision_id"] == job["result"]["revision_id"]
        assert result["proposal"]["heading"] == "Learning question 2"
        assert len(model.calls[0]["headings"]) == 1
        assert result["trace"]["model_steps"] == 3 and result["trace"]["model_sends"] == 0
        assert [e["remaining_before"] for e in result["trace"]["tools"]] == [4, 3, 2]
        assert ask(client, follow(first, "waiting"), SAME)["result"]["reason"] == "CHAT_CONTINUE_PENDING"
        assert path.read_bytes() == original
        saved = resolve(client, pending, "confirm").json()
        receipt = saved["result"]["proposal"]["receipt"]
        assert receipt["operation_id"] and receipt["version"] == 2
        assert path.read_bytes() == original.replace(result["proposal"]["before"].encode(), b"Short 2.")
        assert ask(client, follow(first), SAME) == saved
        assert resolve(client, pending, "confirm").json() == saved
        assert len(model.calls) == 2
        next_turn = ask(client, follow(first, "next", "继续精简这一节"), SAME)
        assert next_turn["result"]["proposal"]["before"] == "Short 2."
        assert next_turn["result"]["task"]["revision_id"] == receipt["revision_id"]
        assert next_turn["result"]["task"]["job_id"] == job["job_id"]
        assert [s["selected_by"] for s in next_turn["result"]["trace"]["tools"]] == ["runtime", "runtime", "model"]
        # The second client changes the note outside the thread.
        target = {k: receipt[k] for k in ("note_id", "revision_id")}
        other = body("other", [source], "精简第二节") | {"edit_target": target}
        assert resolve(client, next_turn, "reject").status_code == 200
        outside = ask(client, other, SAME)
        assert resolve(client, outside, "confirm").status_code == 200
        stale = ask(client, follow(first, "late"), SAME)
        assert stale["result"]["reason"] == "NOTE_VERSION_CONFLICT"
        assert stale["result"]["trace"]["model_steps"] == 1


@windows
def test_ambiguity_and_tool_limits(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        model.decision = dict(action="propose_note_edit")
        generate(client, source, first)
        path = roots[0] / "notes/lecture.md"
        original = path.read_bytes()
        denied = follow(first, "denied") | {"allow_generation_cloud": False}
        assert client.post(BASE + "/turns", json=denied, headers=SAME).status_code == 403
        all_docs = follow(first, "all", docs=[]) | {"browse_scope": {"kind": "all"}}
        assert ask(client, all_docs, SAME)["status"] == "needs_clarification"
        missing = follow(first, "missing", "精简第九节")
        assert ask(client, missing, SAME)["result"]["reason"] == "CHAT_EDIT_SECTION"
        assert not model.calls
        # A proposal before reading any evidence is outside the available tool set.
        for mode, reason, count in [("unknown", "CHAT_MODEL_CONTRACT", 1), ("invent", "CHAT_MODEL_CONTRACT", 1),
                                    ("repeat", "CHAT_EDIT_REPEAT", 2), ("budget", "CHAT_EDIT_BUDGET", 3)]:
            model.mode = mode
            result = ask(client, follow(first, mode), SAME)["result"]
            assert result["trace"]["stop"] == reason, result
            assert result["trace"]["model_steps"] == count + 1
            assert "write_file" not in str(result["trace"])
        assert path.read_bytes() == original
        model.decision = dict(action="prepare_generation")
        again = ask(client, body("again", [source], "再生成一份笔记", first["thread_id"]), SAME)
        model.decision = dict(action="propose_note_edit")
        generate(client, source, again, "notes/second.md")
        result = ask(client, follow(first, "two", docs=[source]), SAME)["result"]
        assert result["reason"] == "CHAT_CONTINUE_AMBIGUOUS"
        assert result["trace"]["model_steps"] == 1
        assert [call["task"] for call in result["timing"]["model_calls"]] == ["agent_step"]


@windows
def test_changed_pdf_blocks_confirm_and_resume(database, roots):
    model = Model()
    with client_for(database, roots, model) as client:
        source, first = start(client, roots)
        model.decision = dict(action="propose_note_edit")
        generate(client, source, first)
        path = roots[0] / "notes/lecture.md"
        original = path.read_bytes()
        pending = ask(client, follow(first), SAME)
        pdf = roots[0] / "lecture.pdf"
        pdf.write_bytes(pdf.read_bytes() + b"\n")
        client.app.state.service.sync_pdf("lecture.pdf", allow_cloud=True)
        stale = resolve(client, pending, "confirm")
        assert stale.status_code == 409 and stale.json()["code"] == "WORKBENCH_SCOPE_CHANGED"
        assert resolve(client, pending, "reject").status_code == 200
        late = ask(client, follow(first, "later"), SAME)["result"]
        assert late["reason"] == "WORKBENCH_SCOPE_CHANGED" and late["trace"]["model_steps"] == 1
        assert [call["task"] for call in late["timing"]["model_calls"]] == ["agent_step"]
        assert path.read_bytes() == original
