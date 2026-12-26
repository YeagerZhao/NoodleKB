"""Read and explain a published note without substituting its source PDF."""
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langsmith import tracing_context

from noodlekb import workbench_agent as agent, workbench_chat_graph as qa
from noodlekb.workbench_chat_edit import Target
from test_model_loop import EVIDENCE, SOURCE, runtime


@pytest.fixture(autouse=True)
def no_tracing():
    with tracing_context(enabled=False):
        yield


def with_note(monkeypatch, *, mode="note_answer", **params):
    r = runtime(monkeypatch, dict(action="read_content", mode=mode, **params))
    row = dict(note_id="private-note", revision_id="private-version", title="期末复习")
    note = dict(row, version=2, source_file_id=SOURCE[0], source_revision_id=SOURCE[1], source_view_id=SOURCE[2],
                markdown=("# 期末复习\n## 绪论\n" + "开头" * 6500 + "\n## 选型\n### 误差曲线\n"
                          "训练误差下降，测试误差先降后升。\n![两条曲线](.noodle-assets/private/image.png)\n"
                          "### 其他\n下一节。\n"))
    r.notes = Mock()
    r.notes.read_note.return_value = note
    r.linked_notes = Mock(return_value=[row])
    return r


def test_ask_about_named_note_section_past_first_excerpt(monkeypatch):
    r = with_note(monkeypatch, heading="误差曲线")
    result = r.invoke("复习笔记里「误差曲线」这节是怎么讲的？")
    assert result["status"] == "answered"
    ref, = result["evidence"]
    assert ref["locator"] == {"note_line": 5} and ref["heading"] == "误差曲线"
    assert ref["note_revision_id"] == "private-version" and ref["note_id"] == "private-note"
    assert ref["quote"].startswith("### 误差曲线") and "下一节" not in ref["quote"]
    qa.search_preset_in_scope.assert_not_called()
    task, data = r.model.invoke.call_args.args
    assert task == "answer" and data["answer_note"]["version"] == 2
    assert "测试误差先降后升" in str(data) and "两条曲线" in str(data)
    assert "private" not in str(data) and ".noodle-assets" not in str(data)
    assert "note_content" not in result and "proposal" not in result


def test_open_note_on_selected_subheading_stays_a_plain_read(monkeypatch):
    r = with_note(monkeypatch)
    r.reading_note = Target(note_id="private-note", revision_id="private-version", section_line=5)
    result = r.read_content(dict(request=SimpleNamespace(position=None)))
    content = result["outcome"]["note_content"]
    assert content["heading"] == "误差曲线" and "开头" not in content["text"]
    assert content["locator"] == {"note_line": 5} and not content["truncated"]
    r.model.invoke.assert_not_called()


def test_comparison_cites_the_original_source(monkeypatch):
    r = with_note(monkeypatch, mode="compare", heading="误差曲线")
    result = r.invoke("笔记的误差曲线这部分和原文一致吗？")
    assert result["evidence"] == [EVIDENCE]
    data = r.model.invoke.call_args.args[1]
    assert "测试误差先降后升" in data["compare_note"]["text"]
    assert "answer_note" not in data and ".noodle-assets" not in str(data)


def test_ambiguous_heading_cannot_be_guessed(monkeypatch):
    r = with_note(monkeypatch, heading="误差曲线")
    r.notes.read_note.return_value["markdown"] += "### 误差曲线\n同名但另一项任务。\n"
    result = r.invoke("解释笔记里的误差曲线。")
    assert result["reason"] == "CHAT_EDIT_SECTION" and "evidence" not in result
    assert r.model.invoke.call_count == 1


def test_revision_changes_while_answering_do_not_publish_a_stale_citation(monkeypatch):
    r = with_note(monkeypatch, heading="误差曲线")
    old = r.notes.read_note.return_value
    r.notes.read_note.side_effect = [old, dict(old, revision_id="changed")]
    result = r.invoke("解释笔记里的误差曲线。")
    assert result["reason"] == "NOTE_VERSION_CONFLICT" and "evidence" not in result


def test_long_section_keeps_usable_paragraphs_inside_model_budget(monkeypatch):
    r = with_note(monkeypatch)
    note = r.notes.read_note.return_value
    note["markdown"] = "# 期末复习\n## 误差曲线\n" + "训练误差与测试误差的变化方向可以不同。\n" * 280
    client = Mock(config=SimpleNamespace(input_token_limit=6000, max_output_tokens=1000))
    client.generate.return_value = SimpleNamespace(
        payload=dict(status="answered", paragraphs=[dict(text="可以不同。", evidence_ids=["note-1"])]), usage={})
    r.model = qa.AnswerClientModel(client)
    r.original = "误差曲线能反向变化吗？"
    result = r.read_content(dict(agent_action="read_content", question=r.original,
                                 request=SimpleNamespace(position=1), answer_note=True))["outcome"]
    assert result["status"] == "partial" and "evidence_budget" in result["limitations"]
    ref, = result["evidence"]
    prompt, body = client.generate.call_args.args[0]
    assert len(prompt["content"].encode()) + len(body["content"].encode()) + 128 <= 5000
    assert json.loads(body["content"])["evidence"][0]["quote"] == ref["quote"]
    assert "可以不同" in ref["quote"] and ref["quote"].endswith("\n")


@pytest.mark.parametrize("exact", [True, False])
def test_retrieved_page_only_gets_the_matching_figure_paragraph(monkeypatch, exact):
    from noodlekb.workbench_chat_evidence import SOURCE_KEYS

    r = runtime(monkeypatch, dict(action="search_knowledge", include_note=True, **({"page": 4} if exact else {})))
    page = dict(zip(SOURCE_KEYS, SOURCE), blocks=[EVIDENCE])
    monkeypatch.setattr(qa, "read_source_page", Mock(return_value=page))
    r.notes = Mock()
    r.project = {"id": "project"}
    delivery = dict(source=dict(zip(SOURCE_KEYS, SOURCE)), delivery_id="run", figures=[
        dict(asset=dict(sha256=token * 64, ext="png"), page=page) for token, page in [("a", 4), ("b", 5)]])
    revision = SimpleNamespace(assembly_manifest=None, version=2, note_id="n", source_revision_id=SOURCE[1],
                               source_view_id=SOURCE[2], source_scope={"page_start": 1, "page_end": 8})
    db = Mock()
    db.get.return_value = revision
    db.scalar.return_value = {"figure_delivery": delivery}
    monkeypatch.setattr(agent, "Session", lambda _: nullcontext(db))
    monkeypatch.setattr(agent, "associated_notes", Mock(return_value=[dict(note_id="n", revision_id="rev")]))
    monkeypatch.setattr(qa, "answer_source_names", Mock(return_value={"1": "lecture.pdf"}))
    r.notes.read_note.return_value = dict(
        note_id="n", revision_id="rev", title="概念", source_stale=False, source_file_id=SOURCE[0],
        source_revision_id=SOURCE[1], source_view_id=SOURCE[2],
        markdown=("# 课堂笔记\n### 训练与测试\n\n误差先降后升。\n\n"
                  f"![误差](.noodle-assets/run/{'a' * 64}.png)\n\n下一页的精确数据。\n\n"
                  f"![误导性图注第 4 页](.noodle-assets/run/{'b' * 64}.png)\n"))
    default = r.model.invoke.side_effect

    def reply(task, data, *, guard):
        if task != "answer":
            return default(task, data, guard=guard)
        assert data["source_names"] == {"1": "lecture.pdf"}
        source, note = data["evidence"]
        assert source["page"] == note["figure_page"] == 4 and note["page"] is None
        assert note["quote"] == "误差先降后升。" and note["kind"] == "note"
        return dict(status="answered", paragraphs=[dict(text="可参考图解。",
                    evidence_ids=[source["id"], note["id"]])]), {}

    r.model.invoke.side_effect = reply
    result = r.invoke("第4页的图里，误差随复杂度增加怎么变化？" if exact else "误差随复杂度增加怎么变化？")
    source, note = result["evidence"]
    assert qa.search_preset_in_scope.called != exact and qa.read_source_page.called == exact
    assert source["quote"] == EVIDENCE["quote"] and note["note_revision_id"] == "rev" and note["locator"] == {"note_line": 2}
    assert r.model.invoke.call_count == 2
    assert not r.figure_note([EVIDENCE, dict(EVIDENCE, locator=dict(page=5))])
    delivery["source"]["revision_id"] = "another"
    assert not r.figure_note([EVIDENCE])
