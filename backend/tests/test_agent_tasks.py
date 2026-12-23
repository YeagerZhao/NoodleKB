"""Ambiguous instructions and immutable math constraints, no database or model."""
import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.workbench_agent_tasks import task_request
from noodlekb.workbench_chat_edit import replacement_text
from noodlekb.workbench_chat_followup import edit_request


def test_future_edit_preserves_word_spacing_and_does_not_capture_an_existing_note():
    text = "生成笔记，保存后，把第二节改成三句话，保留 support vector 术语，公式别动。"
    task = task_request(text)
    assert task.auto and task.number == 2 and "support vector" in task.instruction
    assert edit_request(text) is None
    assert task_request("生成笔记，保存后等我确认再把第二节改短").auto is False
    assert task_request("生成笔记，完成后把第一节改短，再共享文件").action == "clarify"
    assert task_request("生成笔记，完成后把第1节和第2节改短").action == "clarify"
    assert task_request("把刚生成的笔记第二节改短，保留出处") is None
    assert edit_request("把刚生成的笔记第二节改短，保留出处") == 2


def test_task_status_does_not_replace_document_questions_or_search():
    for text in ("手册中的修改如何保存？", "原文提到的笔记能自动保存吗？", "查找含保存的笔记",
                 "笔记里提到了哪些概念？", "文中的数据是如何生成的？", "第三项为什么没有归位？"):
        assert task_request(text) is None
    for text in ("刚才那篇笔记生成到哪一步了？", "刚生成的笔记保存了吗？", "我刚才生成的笔记存了吗？"):
        assert task_request(text).kind == "generation"
    assert task_request("如果有笔记就仅本地修改第二节，否则生成笔记").action == "clarify"
    assert task_request("刚才改的保存了吗").kind == "edit"
    assert task_request("刚才那篇笔记的第二节改短了吗？").number == 2


def test_preserved_formulas_protect_order_and_values_without_allowing_new_markup():
    before = r"条件 $x<y$ 成立。结论 \[a=b\]。"
    shorter = r"$x<y$ 时 \[a=b\]。"
    assert replacement_text(shorter, "\n", keep_math_from=before) == shorter
    for changed in (shorter.replace("x<y", "x>y"), "$x<y$", r"\[a=b\]。$x<y$。", shorter + "<img>"):
        with pytest.raises(KnowledgeError):
            replacement_text(changed, "\n", keep_math_from=before)


def test_explicit_sentence_request_ignores_math_and_decimals():
    text = "取 $a=1.2$。误差 0.05。结束！"
    assert replacement_text(text, "\n", question="压缩成三句话") == text
    with pytest.raises(KnowledgeError, match="句数"):
        replacement_text(text, "\n", question="改为两句话")


def test_edited_note_reuses_page_mapping_only_for_an_unchanged_section(monkeypatch):
    from unittest.mock import MagicMock
    from noodlekb import workbench_chat_edit as edit

    notes, db = MagicMock(), MagicMock()
    db.return_value.__enter__.return_value.scalar.return_value = "v1"
    monkeypatch.setattr(edit, "Session", db)
    markdown = "# Notes\n\n## Identity\n\nOriginal.\n\n## Other\n\nText."
    notes.read_note.return_value = {"markdown": markdown, "assembly_manifest": {
        "sections": [{"title": "Identity", "atom_keys": ["a"]}],
        "atoms": [{"atom_key": "a", "evidence_ids": ["p3-b11"]}]}}
    note = dict(version=2, note_id="n", source_revision_id="r", source_view_id="v",
                source_scope={"page_start": 1, "page_end": 4})
    task = {"previous_line": None}
    _, text, _, head = edit.section_parts(markdown.replace("Text.", "Edited."), 3)
    assert edit._page_hints(notes, None, task, note, head, text) == (3,)
    assert edit._page_hints(notes, None, task, note, head, "New claim.") == ()
    assert edit._page_hints(notes, None, task, note, head | {"section_path": ["New", "Identity"]}, text) == ()
