"""Ambiguous instructions and immutable math constraints, no database or model."""
import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.workbench_agent_tasks import continuation
from noodlekb.workbench_chat_edit import replacement_text


def test_model_cannot_invent_an_instruction_or_override_a_pause():
    step = dict(section=2, instruction="保留 support vector 术语", after_save="auto")
    question = "出稿后先等我确认，第二节保留 support vector 术语"
    request = continuation(question, step, "origin")
    assert not request["auto"] and request["instruction"] == step["instruction"]
    with pytest.raises(KnowledgeError):
        continuation(question, dict(step, instruction="改写整篇"), "origin")


def test_preserved_formulas_protect_order_and_values_without_allowing_new_markup():
    before = r"条件 $x<y$ 成立。结论 \[a=b\]。"
    shorter = r"$x<y$ 时 \[a=b\]。"
    assert replacement_text(shorter, "\n", keep_math_from=before) == shorter
    for changed in (shorter.replace("x<y", "x>y"), "$x<y$", r"\[a=b\]。$x<y$。", shorter + "<img>"):
        with pytest.raises(KnowledgeError):
            replacement_text(changed, "\n", keep_math_from=before)


def test_explicit_sentence_request_ignores_math_and_decimals():
    text = "取 $a=1.2$。误差 0.05。结束！"
    assert replacement_text(text, "\n", sentences=3) == text
    with pytest.raises(KnowledgeError, match="句数"):
        replacement_text(text, "\n", sentences=2)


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
