"""D2 edit path: durable proposal, exact confirmation and D1 isolation."""
import os

import pytest

from noodlekb.workbench_chat_edit import section_parts, replacement_text, _prose_slots, _rewrite
from noodlekb.errors import KnowledgeError
from test_generation_api import source_pdf
from test_note_api import note_body, create_note
from test_read_access import OWNER, create_client
from test_workbench_chat import BASE, ScriptedAgent, body, client_for, library, public

NOTE = "# Orchid\r\n\r\n## Result\r\n\r\nOld result.\r\n\r\n## Other\r\n\r\nUnchanged.\r\n"


class Model:
    def __init__(self, mode=None):
        self.mode = mode
        self.calls = []

    def invoke(self, task, data, *, guard):
        guard()
        self.calls.append(task)
        observations = data["observations"]
        if self.mode == "repeat" or len(observations) == 0:
            command = {"action": "search_sources", "query": "Orchid"}
        elif len(observations) == 1:
            command = {"action": "read_note_section", "section": 3}
        else:
            refs = observations[0]["evidence"]
            assert refs
            command = {"action": "propose_note_edit", "replacement": "Orchid alpha was 41.0.",
                       "evidence_ids": ["invented" if self.mode == "invented" else refs[0]["id"]]}
        return command, {"total_tokens": 10}


def fixture(client, roots):
    a, b = library(client, roots)
    original = note_body(a) | {"markdown": NOTE}
    saved = create_note(client, original)
    return a, b, saved, original


def make_proposal(client, a, saved, key):
    target = {k: saved[k] for k in ("note_id", "revision_id")}
    request = body(key, [a], "Make the Result section a single sentence.") | {"edit_target": target, "allow_generation_cloud": True}
    response = client.post(BASE + "/turns", json=request, headers=OWNER)
    assert response.status_code == 202, response.text
    return public(client, response.json())


def resolve(client, turn, decision, digest=None):
    return client.post(f'{BASE}/turns/{turn["turn_id"]}/edit-decision', headers=OWNER,
                       json={"decision": decision, "digest": digest or turn["result"]["proposal"]["digest"]})


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_edit_confirmation_exact_and_idempotent(database, roots):
    model = Model()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model)) as client:
        a, b, saved, original = fixture(client, roots)
        target = roots[0] / original["relative_path"]
        pending = make_proposal(client, a, saved, "edit")
        other = make_proposal(client, a, saved, "other-preview")
        assert pending["status"] == "edit_preview", pending
        assert client.get(f"{BASE}/receipts/edit", headers=OWNER).json() == pending
        assert target.read_bytes() == NOTE.encode()
        assert resolve(client, pending, "confirm", other["result"]["proposal"]["digest"]).status_code == 409
        reader = create_client(client, "edit-reader")
        assert client.post(f'{BASE}/turns/{pending["turn_id"]}/edit-decision', headers=reader,
                           json={"decision":"confirm","digest":pending["result"]["proposal"]["digest"]}).status_code == 403
        result = resolve(client, pending, "confirm")
        assert result.status_code == 200, result.text
        assert result.json()["result"]["proposal"]["receipt"]["version"] == 2
        assert resolve(client, pending, "confirm").json() == result.json()
        assert resolve(client, pending, "reject").status_code == 409
        stale = resolve(client, other, "confirm")
        assert stale.status_code == 409 and "NOTE_VERSION_CONFLICT" in stale.text
        assert target.read_bytes() == NOTE.replace("Old result.", "Orchid alpha was 41.0.").encode()
        assert model.calls == ["edit_step"] * 6


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_edit_denied_and_malformed_dont_write(database, roots):
    model = Model()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model)) as client:
        a, b, saved, original = fixture(client, roots)
        denied = make_proposal(client, b, saved, "different")
        assert denied["result"]["reason"] == "CHAT_EDIT_SOURCE"
        assert not model.calls
        pending = make_proposal(client, a, saved, "reject")
        assert resolve(client, pending, "reject").json()["result"]["proposal"]["state"] == "rejected"
        assert resolve(client, pending, "confirm").status_code == 409
        model.mode = "invented"
        invalid = make_proposal(client, a, saved, "invalid")
        assert invalid["result"]["reason"] == "CHAT_EDIT_PATCH"
        model.mode = "repeat"
        repeat = make_proposal(client, a, saved, "repeat")
        assert repeat["result"]["reason"] == "CHAT_EDIT_REPEAT"
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.encode()


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_edit_keeps_citations_from_distinct_searches(database, roots):
    class Compare:
        def invoke(self, task, data, *, guard):
            guard()
            observations = data["observations"]
            if len(observations) < 2:
                return {"action": "search_sources", "query": ("alpha", "beta")[len(observations)]}, {}
            if len(observations) == 2:
                return {"action": "read_note_section", "section": 3}, {}
            refs = [obs["evidence"][0]["id"] for obs in observations[:2]]
            return {"action": "propose_note_edit", "replacement": "Both results.",
                    "evidence_ids": [refs[i] for i in self.selected]}, {}

    model = Compare()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model)) as client:
        sections = ("# First\nalpha\n", "# Second\nbeta\n")
        (roots[0] / "results.md").write_text("".join(sections), encoding="utf-8", newline="")
        service = client.app.state.service
        source = service.sync_markdown("results.md")
        service.index_documents()
        saved = create_note(client, note_body(source, scope={"line_start": 1, "line_end": 4}) | {"markdown": NOTE})
        for index, selected in enumerate(((0,), (1,), (1, 0))):
            model.selected = selected
            turn = make_proposal(client, source, saved, f"compare-{index}")
            assert turn["status"] == "edit_preview", turn
            evidence = turn["result"]["evidence"]
            assert [(e["quote"], e["locator"]["line_start"]) for e in evidence] == [
                (sections[i], 1 + 2 * i) for i in selected]
            assert turn["result"]["proposal"]["evidence_ids"] == [e["evidence_id"] for e in evidence]


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_last_edit_step_can_only_correct_the_existing_draft_once(database, roots):
    image = "![图例](.noodle-assets/job-1/" + "d" * 64 + ".png)"
    markdown = f"# 复习\n## 归类\n图中以距离最近的样本作参照。\n{image}\n参照样本属于甲类。\n"

    class Correct:
        def invoke(self, task, data, *, guard):
            guard()
            self.calls += 1
            obs = data["observations"]
            assert ".noodle-assets" not in str(data)
            if len(obs) < 3:
                return {"action": "search_sources", "query": ("Orchid", "alpha")[len(obs)-1]}, {}
            assert "原图" in obs[0]["body"][0]["keep"]
            refs = [item["evidence"][0]["id"] for item in obs[1:3]]
            assert set(refs) <= set(data["allowed_evidence_ids"])
            if len(obs) == 3:
                assert set(data["available_actions"]) == {"propose_note_edit", "clarify"}
                self.refs = refs
                return {"action": "propose_note_edit", "replacement": {"1": "参照样本属于甲类。"},
                        "evidence_ids": refs}, {}
            assert self.refs == refs and "相邻块 2" in obs[-1]["rejected"]
            assert set(data["available_actions"]) == {"propose_note_edit", "clarify"}
            if self.mode == "search":
                return {"action": "search_sources", "query": "beta"}, {}
            return {"action": "propose_note_edit", "replacement": {"1": "选距离最近者。"},
                    "evidence_ids": refs if self.mode == "correct" else ["unbound"]}, {}

    model = Correct()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model, section=1, shorter=True)) as client:
        source, _ = library(client, roots)
        original = note_body(source) | {"markdown": markdown}
        saved = create_note(client, original)
        for mode, status in (("correct", "edit_preview"), ("search", "failed"), ("invent", "failed")):
            model.mode, model.calls = mode, 0
            target = {k: saved[k] for k in ("note_id", "revision_id")}
            request = body(mode, [source], "精简第一节，保留图里的例子。") | {
                "edit_target": target, "allow_generation_cloud": True}
            turn = public(client, client.post(BASE + "/turns", json=request, headers=OWNER).json())
            assert turn["status"] == status and model.calls == 4, turn
            tools = turn["result"]["trace"]["tools"]
            assert [t["action"] for t in tools] == [
                "read_note_section", "search_sources", "search_sources", "propose_note_edit"]
            if mode == "correct":
                assert turn["result"]["proposal"]["after"] == f"选距离最近者。\n{image}\n参照样本属于甲类。"
            assert (roots[0] / original["relative_path"]).read_bytes() == markdown.encode()


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
@pytest.mark.parametrize("first", [["First.", "Second.", "Third."], ["First. Second.", "Third. Fourth."]])
def test_rejected_slot_shape_uses_same_evidence_and_only_one_more_attempt(database, roots, first):
    class Reshape(Model):
        def invoke(self, task, data, *, guard):
            cmd, usage = super().invoke(task, data, guard=guard)
            obs = data["observations"]
            if len(obs) == 2:
                assert [b["text"] for b in obs[1]["body"]] == ["Old.", "Other."]
                assert obs[1]["total_sentences"] == 3
                assert [b["suggested_sentences"] for b in obs[1]["body"]] == [2, 1]
                cmd["replacement"] = first
            if len(obs) == 3:
                assert "rejected" in obs[-1]
                if len(first) == 2:
                    assert "合计 4 句" in obs[-1]["rejected"] and "合计 3 句" in obs[-1]["rejected"]
                assert set(data["available_actions"]) == {"propose_note_edit", "clarify"}
                cmd["replacement"] = ["First. Second.", "Third."]
            return cmd, usage

    model = Reshape()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model, sentences=3)) as client:
        a, _ = library(client, roots)
        markdown = "# Orchid\r\n\r\n## Result\r\n\r\nOld.\r\n\r\n$$x=1$$\r\n\r\nOther.\r\n"
        original = note_body(a) | {"markdown": markdown}
        saved = create_note(client, original)
        target = {k: saved[k] for k in ("note_id", "revision_id")}
        request = body("reshape", [a], "把 Result 改为三句话") | {"edit_target": target, "allow_generation_cloud": True}
        turn = public(client, client.post(BASE + "/turns", json=request, headers=OWNER).json())
        assert turn["status"] == "edit_preview" and len(model.calls) == 4
        after = turn["result"]["proposal"]["after"]
        assert after.index("Second.") < after.index("$$x=1$$") < after.index("Third.")
        assert (roots[0] / original["relative_path"]).read_bytes() == markdown.encode()


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
@pytest.mark.parametrize("first,second", [("Old result.", "Result."), ("Old result. (Source)", "Result."),
                                           ("Old result.", "Old result.")])
def test_shorter_edit_gets_one_correction_and_never_saves_a_noop(database, roots, first, second):
    class Shorten(Model):
        def invoke(self, task, data, *, guard):
            cmd, usage = super().invoke(task, data, guard=guard)
            obs = data["observations"]
            if len(obs) == 2:
                assert "edit_goal" in obs[1]
                cmd["replacement"] = first
            elif len(obs) == 3:
                assert "rejected" in obs[-1]
                cmd["replacement"] = second
            return cmd, usage

    model = Shorten()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model, shorter=True)) as client:
        source, _, saved, original = fixture(client, roots)
        target = {k: saved[k] for k in ("note_id", "revision_id")}
        request = body("shorten", [source], "把 Result 改短") | {"edit_target": target, "allow_generation_cloud": True}
        turn = public(client, client.post(BASE + "/turns", json=request, headers=OWNER).json())
        assert len(model.calls) == 4
        if first == second:
            assert turn["result"]["reason"] == "CHAT_EDIT_NO_CHANGE"
        else:
            assert turn["result"]["proposal"]["after"] == second
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.encode()


def test_prose_does_not_create_a_new_section():
    left, body_text, right, _ = section_parts(NOTE, 3)
    assert left + body_text + right == NOTE
    assert replacement_text("One.\n\nTwo.", "\r\n") == "One.\r\n\r\nTwo."
    for value in ("## New section", "line\n---", "<img>", "![alt](x)", "text\rnew", "line\n~~~"):
        with pytest.raises(KnowledgeError):
            replacement_text(value, "\n")


def test_nested_edit_preserves_section_boundaries_and_keeps_math_in_place():
    original = "# A\r\n## B\r\n\r\n### X\r\n\r\nLong $x$ here.\r\n\r\n### Y\r\nLong $y$ there.\r\n## C\r\nEnd.\r\n"
    left, before, right, _ = section_parts(original, 2)
    after = _rewrite(before, ["$x$.", "$y$."], "\r\n", 2, True)
    assert left + after + right == original.replace("Long $x$ here.", "$x$.").replace("Long $y$ there.", "$y$.")
    for bad in ("flat", ["$x$."], ["$x$.", " "], ["$y$.", "$x$."], ["$x$.", "### Z\n$y$."]):
        with pytest.raises(KnowledgeError):
            _rewrite(before, bad, "\r\n", None, False)


def test_parent_edit_does_not_replace_a_figure():
    with pytest.raises(KnowledgeError) as err:
        section_parts("## Parent\n### Data\n![x](x.png)\n### Result\nIntact.", 1)
    assert err.value.code == "CHAT_EDIT_STRUCTURE"


def test_condensing_prose_does_not_shift_the_next_example_or_list():
    image = "![示例](.noodle-assets/job-1/" + "a" * 64 + ".png)"
    intro = "第一条要求。\n\n第二条要求。"
    body = f"{intro}\n{image}\n### 另一例\n图中有两组数据。\n{image}\n- 结论一\n- 结论二"
    edited = _rewrite(body, {"1": "两条要求。", "2": "两组数据。", "4": "乙"}, "\n", None, True)
    assert edited == body.replace(intro, "两条要求。").replace("图中有", "").replace("结论二", "乙")


def test_partial_edit_around_managed_image_keeps_remaining_blocks_intact():
    image = "![实验对比](.noodle-assets/job-1/" + "d" * 64 + ".png)"
    link = image[1:].replace("实验对比", "查看同页原图")
    original = ("# 复习笔记\r\n## 实验\r\n### 方法\r\n保留。\r\n" + image + "\r\n" + link +
                "\r\n$$x=1$$\r\n|模型|准确率|\r\n|---|---|\r\n|A|1|\r\n"
                "### 结果\r\n- 这段说明过长。\r\n## 下一章\r\n无关内容。\r\n")
    left, before, right, _ = section_parts(original, 2)
    after = _rewrite(before, {"2": "精简。"}, "\r\n", None, True)
    assert left + after + right == original.replace("这段说明过长。", "精简。")
    for bad in ({"0": "错位"}, {"3": "越界"}, {"1": image}, {"1": link}, {"1": "新增 $x$"}):
        with pytest.raises(KnowledgeError):
            _rewrite(before, bad, "\r\n", None, True)


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_nested_section_preview_then_confirm_once_with_image(database, roots):
    class NestedModel(Model):
        def invoke(self, task, data, *, guard):
            assert ".noodle-assets" not in str(data)
            headings = data["headings"]
            section, = (h["section"] for h in headings if h["path"][-1] == "测量结果")
            if not data["observations"]:
                return {"action": "read_note_section", "section": section}, {}
            if len(data["observations"]) == 1:
                return {"action": "search_sources", "query": "Orchid"}, {}
            evidence = data["observations"][1]["evidence"][0]["id"]
            return {"action": "propose_note_edit", "replacement": {"1": "Orchid α 为 41.0。"},
                    "evidence_ids": [evidence]}, {}

    image = "![实验对比](.noodle-assets/job-1/" + "d" * 64 + ".png)"
    markdown = "# Orchid\n## 实验\n### 测量结果\n较长的描述。\n" + image + "\n### 讨论\n不变。\n"
    with client_for(database, roots, ScriptedAgent("propose_note_edit", NestedModel())) as client:
        a, _ = library(client, roots)
        original = note_body(a) | {"markdown": markdown}
        saved = create_note(client, original)
        request = body("nested", [a], "帮我把测量结果写得简洁一点。") | {
            "edit_target": {k: saved[k] for k in ("note_id", "revision_id")}, "allow_generation_cloud": True}
        pending = public(client, client.post(BASE + "/turns", json=request, headers=OWNER).json())
        path = roots[0] / original["relative_path"]
        assert pending["status"] == "edit_preview", pending
        assert path.read_bytes() == markdown.encode()
        receipt = resolve(client, pending, "confirm").json()
        assert receipt["result"]["proposal"]["receipt"]["version"] == 2
        assert resolve(client, pending, "confirm").json() == receipt
        assert path.read_bytes() == markdown.replace("较长的描述。", "Orchid α 为 41.0。").encode()


@pytest.mark.parametrize("table", ["| x | y |\n|---|---|\n| 1 | 2 |", "a | b\n---|---\n1 | 2"])
def test_only_plain_prose_is_editable_around_a_table(table):
    body = "### Data\n" + table + "\n### Result\n- A long explanation."
    assert _rewrite(body, ["Short."], "\n", None, False) == body.replace("A long explanation.", "Short.")
    with pytest.raises(KnowledgeError):
        _rewrite(body, "Flatten everything.", "\n", None, False)


def test_derivation_keeps_inline_and_display_math_without_asking_model_to_copy():
    text = "Intro.\r\n\r\n$$\r\nx < y\r\n$$\r\n\r\nGiven $x$ and $y$.\r\n- Conclude."
    assert [text[a:b] for a, b, _ in _prose_slots(text)] == ["Intro.", "Conclude."]
    out = _rewrite(text, ["I.", "C."], "\r\n", None, True)
    assert out == text.replace("Intro.", "I.").replace("Conclude.", "C.")
    with pytest.raises(KnowledgeError):
        _rewrite(text, ["I.", "Added $z$."], "\r\n", None, True)


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_reader_edit_uses_requested_page_even_without_a_followup_task(database, roots):
    class Reader:
        cite_other = False

        def invoke(self, task, data, *, guard):
            guard()
            observations = data["observations"]
            if not data["read_section"]:
                current, = (h["section"] for h in data["headings"] if h.get("current"))
                return {"action": "read_note_section", "section": current}, {}
            pages = [e for obs in observations for e in obs.get("evidence", [])]
            if not pages or (self.cite_other and len(observations) == 2):
                # A model left to choose the page could pick the wrong one.
                return {"action": "read_source_page", "page": 1}, {}
            self.seen = pages[-1]
            return {"action": "propose_note_edit", "replacement": {"1": "简述。"},
                    "evidence_ids": [self.seen["id"]]}, {}

    editor = Reader()
    agent = ScriptedAgent("propose_note_edit", editor, page=2)
    with client_for(database, roots, agent) as client:
        source = source_pdf(client, roots)
        image = "![图例](.noodle-assets/job-1/" + "a" * 64 + ".png)"
        markdown = f"# 复习\n## 分析\n较长的描述。\n{image}\n原图说明。\n"
        original = note_body(source, scope={"page_start": 1, "page_end": 2}) | {"markdown": markdown}
        saved = create_note(client, original)
        target = {k: saved[k] for k in ("note_id", "revision_id")} | {"section_line": 2}

        def preview(page):
            agent.step["page"] = page
            request = body(f"edit-page-{page}-{editor.cite_other}", [source], f"根据原文第{page}页改写本节开头。") | {
                "edit_target": target, "allow_generation_cloud": True}
            return public(client, client.post(BASE + "/turns", json=request, headers=OWNER).json())

        turn = preview(2)
        assert turn["status"] == "edit_preview", turn
        assert editor.seen["page"] == 2 and "evidence on page 2" in editor.seen["quote"]
        evidence, = turn["result"]["evidence"]
        assert evidence["locator"]["page"] == 2 and evidence["view_id"] == source["view_id"]
        assert turn["result"]["proposal"]["after"] == f"简述。\n{image}\n原图说明。"
        assert resolve(client, turn, "reject").status_code == 200
        assert preview(3)["result"]["reason"] == "CHAT_EDIT_SOURCE"
        # Even after reading the right page, citing only a different page is insufficient.
        editor.cite_other = True
        assert preview(2)["result"]["reason"] == "CHAT_EDIT_PATCH"
        assert (roots[0] / original["relative_path"]).read_bytes() == markdown.encode()


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_recover_conclusion_only_after_write_without_repeating_the_edit(database, roots, monkeypatch):
    agent = ScriptedAgent("propose_note_edit", Model(), conclusion=True)
    with client_for(database, roots, agent) as client:
        source, _ = library(client, roots)
        image = "![图例](.noodle-assets/job-1/" + "a" * 64 + ".png)"
        markdown = NOTE.replace("Old result.", f"**核心结论：** Old result.\r\n\r\n$$x=1$$\r\n{image}\r\n保留说明。")
        original = note_body(source) | {"markdown": markdown}
        saved = create_note(client, original)
        target = {k: saved[k] for k in ("note_id", "revision_id")}
        request = body("edit-lead", [source], "只改 Result 的核心结论。") | {
            "edit_target": target, "allow_generation_cloud": True}
        pending = public(client, client.post(BASE + "/turns", json=request, headers=OWNER).json())
        assert pending["result"]["proposal"]["before"] == "Old result."
        service = client.app.state.notes
        edit_note = service.edit_note
        writes = []

        def interrupted(*args, **kwargs):
            writes.append(edit_note(*args, **kwargs))
            raise KnowledgeError("TEST_LOST_RECEIPT", "simulated lost outer commit", 503)

        monkeypatch.setattr(service, "edit_note", interrupted)
        assert resolve(client, pending, "confirm").status_code == 503
        path = roots[0] / original["relative_path"]
        expected = markdown.replace("Old result.", "Orchid alpha was 41.0.").encode()
        assert path.read_bytes() == expected
        recovered = resolve(client, pending, "recover")
        assert recovered.status_code == 200, recovered.text
        receipt = recovered.json()["result"]["proposal"]["receipt"]
        assert receipt["version"] == 2 and receipt["operation_id"] == writes[0]["operation_id"]
        assert resolve(client, pending, "confirm").json() == recovered.json()
        assert len(writes) == 1 and path.read_bytes() == expected


@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_save_receipt_recovers_after_lost_outer_commit(database, roots, monkeypatch):
    model = Model()
    with client_for(database, roots, ScriptedAgent("propose_note_edit", model)) as client:
        a, _, saved, original = fixture(client, roots)
        pending = make_proposal(client, a, saved, "lost-after-file-save")
        service = client.app.state.notes
        edit_note = service.edit_note
        def interrupted(*args, **kwargs):
            edit_note(*args, **kwargs)
            raise KnowledgeError("TEST_LOST_RECEIPT", "simulated lost outer commit", 503)
        monkeypatch.setattr(service, "edit_note", interrupted)
        assert resolve(client, pending, "confirm").status_code == 503
        assert client.get(f"{BASE}/receipts/lost-after-file-save", headers=OWNER).json()["result"]["proposal"]["state"] == "pending"
        assert resolve(client, pending, "reject").status_code == 409
        monkeypatch.setattr(service, "edit_note", edit_note)
        recovered = resolve(client, pending, "confirm")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["result"]["proposal"]["receipt"]["version"] == 2
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.replace("Old result.", "Orchid alpha was 41.0.").encode()
        assert len(model.calls) == 3



@pytest.mark.skipif(os.name != "nt", reason="G3-A editor requires Windows")
def test_expired_preview_does_not_create_note_operation(database, roots, monkeypatch):
    from datetime import timedelta
    monkeypatch.setattr("noodlekb.workbench_chat_edit.PROPOSAL_TTL", timedelta(seconds=-1))
    with client_for(database, roots, ScriptedAgent("propose_note_edit", Model())) as client:
        a, _, saved, original = fixture(client, roots)
        pending = make_proposal(client, a, saved, "expired")
        response = resolve(client, pending, "confirm")
        assert response.status_code == 409 and "CHAT_EDIT_EXPIRED" in response.text
        key = "chat-edit:" + pending["result"]["proposal"]["digest"]
        assert client.get("/v1/note-operations", params={"idempotency_key":key},headers=OWNER).status_code == 404
        assert (roots[0] / original["relative_path"]).read_bytes() == NOTE.encode()
