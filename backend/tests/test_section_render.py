"""Section layout and immutable adoption; no database or model service."""
from copy import deepcopy
import hashlib

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_material import material_from_read
from noodlekb.generation_render import render_note
from noodlekb.source_refs import make_source_ref, parse_source_ref


@pytest.fixture
def source():
    return material_from_read({
        "file_id": "10000000-0000-0000-0000-000000000001",
        "revision_id": "10000000-0000-0000-0000-000000000002",
        "view_id": "10000000-0000-0000-0000-000000000003",
        "content_sha256": "a" * 64, "page_count": 2, "headings": [],
        "visual_inventory_known": True, "visuals": [], "blocks": [
            {"block_id": "h2", "page": 1, "type": "header", "text": "First header"},
            {"block_id": "u1", "page": 1, "type": "text", "text": "For x > 0, log(x) is defined."},
            {"block_id": "u2", "page": 2, "type": "equation", "text": "d log(x) / dx = 1/x."},
            {"block_id": "u3", "page": 2, "type": "text", "text": "The derivative is positive on x > 0."},
            {"block_id": "h1", "page": 2, "type": "header", "text": "Last header"},
        ]}, title="Logarithm lecture", relative_path="lectures/log.pdf")


def plan_and_atoms():
    plan = {"version": "section-first-v2", "title": "Logarithm", "sections": [{
        "section_key": "reading", "title": "从定义到推论", "question": "对数函数怎样得到这些性质？",
        "requires_sections": [], "tasks": [
            {"atom_key": "domain", "title": "定义域", "primary_unit_ids": ["u1"],
             "shared_unit_ids": [], "block_keys": ["definition"]},
            {"atom_key": "argument", "title": "推导", "primary_unit_ids": ["u2", "u3"],
             "shared_unit_ids": ["u1"], "block_keys": ["derivative", "conclusion"]},
        ]}], "omissions": {"h1": "Last structural header", "h2": "First structural header"}}
    atoms = [
        {"atom_key": "domain", "title": "定义域", "blocks": [{"block_key": "definition",
            "markdown": "要求 $x>0$。", "evidence_ids": ["u1"]}], "gaps": []},
        {"atom_key": "argument", "title": "推导", "blocks": [
            {"block_key": "derivative", "markdown": "导数为 $1/x$。", "evidence_ids": ["u2"]},
            {"block_key": "conclusion", "markdown": "在该定义域上导数为正。", "evidence_ids": ["u3"]},
        ], "gaps": []},
    ]
    return plan, atoms


def test_section_owns_navigation_and_h2_while_multiple_tasks_use_h3(source):
    plan, atoms = plan_and_atoms()
    result = render_note(plan, atoms, source)
    text = result["markdown"]
    assert [line for line in text.splitlines() if line.startswith("## ")] == [
        "## 快速导航", "## 从定义到推论", "## 原文处理说明"]
    assert "- 从定义到推论\n" in text and "- 定义域\n" not in text
    assert "### 定义域\n" in text and "### 推导\n" in text
    assert plan["sections"][0]["question"] in text
    assert result["manifest"]["version"] == "generation-v2"
    assert result["manifest"]["sections"] == [{"section_key": "reading", "title": "从定义到推论",
        "question": "对数函数怎样得到这些性质？", "requires_sections": [], "atom_keys": ["domain", "argument"]}]


def test_only_exact_duplicate_opening_heading_is_removed_from_planned_body(source):
    plan, atoms = plan_and_atoms()
    source["atomic_reader_sections"] = {"domain": {"definition": {"title": "定义条件"}}, "argument": {}}
    block = atoms[0]["blocks"][0]
    block["markdown"] = "**定义条件**\n\n要求 $x>0$。\n\n**定义条件**\n\n用例。"
    text = render_note(plan, atoms, source)["markdown"]
    assert "### 定义条件" in text and text.count("**定义条件**") == 1
    assert "要求 $x>0$。\n\n**定义条件**\n\n用例。" in text
    block["markdown"] = "**定义条件**"
    assert "**定义条件**" in render_note(plan, atoms, source)["markdown"]


def test_single_task_retains_multiple_stable_blocks_without_duplicate_task_heading(source):
    plan, atoms = plan_and_atoms()
    task = {"atom_key": "argument", "title": "推导", "primary_unit_ids": ["u1", "u2", "u3"],
            "shared_unit_ids": [], "block_keys": ["definition", "derivative", "conclusion"]}
    plan["sections"][0]["tasks"] = [task]
    body = atoms[1] | {"blocks": [*atoms[0]["blocks"], *atoms[1]["blocks"]]}
    result = render_note(plan, [body], source)
    assert "### 推导" not in result["markdown"]
    for block in task["block_keys"]:
        marker = f"<!-- noodlekb-block:reading/argument/{block} -->"
        assert result["markdown"].count(marker) == 1
    assert result["manifest"]["sections"][0]["atom_keys"] == ["argument"]


def test_shared_evidence_is_available_without_forcing_duplicate_body_and_citations_stay_fixed(source):
    plan, atoms = plan_and_atoms()
    result = render_note(plan, atoms, source)
    argument = result["manifest"]["atoms"][1]
    assert argument["evidence_ids"] == ["u2", "u3", "u1"]
    assert result["markdown"].count("要求 $x>0$。") == 1
    assert [parse_source_ref(ref)["page"] for ref in result["refs"]] == [1, 2]
    for ref in result["refs"]:
        locator = parse_source_ref(ref)
        assert locator["file_id"] == source["file_id"]
        assert locator["revision_id"] == source["revision_id"]
        assert locator["view_id"] == source["view_id"]
    assert result["source_scope"] == {"page_start": 1, "page_end": 2}


def test_v2_hashes_atom_body_including_block_keys_and_ignores_program_adoption_metadata(source):
    plan, atoms = plan_and_atoms()
    enriched = [body | {"result_id": f"result-{i}", "result_sha256": canonical_hash(body)}
                for i, body in enumerate(atoms)]
    original = render_note(plan, atoms, source)
    result = render_note(plan, enriched, source)
    assert result["markdown"] == original["markdown"]
    for i, entry in enumerate(result["manifest"]["atoms"]):
        assert entry["result_id"] == f"result-{i}"
        assert entry["result_sha256"] == canonical_hash(atoms[i])
    enriched[0]["result_sha256"] = "invalid"
    with pytest.raises(KnowledgeError) as error:
        render_note(plan, enriched, source)
    assert error.value.code == "GENERATION_ATOM_HASH_MISMATCH"


def test_v2_omissions_follow_source_order_independently_of_json_object_order(source):
    plan, atoms = plan_and_atoms()
    reversed_plan = deepcopy(plan)
    reversed_plan["omissions"] = dict(reversed(list(plan["omissions"].items())))
    first = render_note(plan, atoms, source)
    assert first == render_note(reversed_plan, atoms, source)
    assert first["markdown"].index("`h2`") < first["markdown"].index("`h1`")
    assert first["manifest"]["markdown_sha256"] == hashlib.sha256(first["markdown"].encode()).hexdigest()


def test_v1_rendered_bytes_remain_the_same(source):
    plan = {"title": "Logarithm", "atoms": [{"atom_key": "log", "title": "旧知识点",
        "evidence_ids": ["u1", "u2", "u3"]}], "assignments": {key: "log" for key in ["u1", "u2", "u3"]},
        "omissions": {"h1": "Last structural header", "h2": "First structural header"}}
    body = {"atom_key": "log", "title": "旧知识点", "blocks": [
        {"markdown": "保留原正文。", "evidence_ids": ["u1", "u2", "u3"]}], "gaps": []}
    refs = [make_source_ref(source["file_id"], source["revision_id"], source["view_id"], {"page": p}) for p in [1, 2]]
    expected = ("# Logarithm\n\n本笔记按完整课件的概念组织；各段出处固定到原文修订与解析视图。\n\n"
        "## 快速导航\n\n- 旧知识点\n\n## 旧知识点\n\n保留原正文。\n\n"
        f"[原文 PDF 第 1 页]({refs[0]}) [原文 PDF 第 2 页]({refs[1]})\n\n"
        "## 原文处理说明\n\n- PDF 第 1 页 `h2`：First structural header\n"
        "- PDF 第 2 页 `h1`：Last structural header\n")
    result = render_note(plan, [body], source)
    assert result["markdown"] == expected
    assert result["manifest"]["version"] == "generation-v1"
    assert "sections" not in result["manifest"] and "noodlekb-block:" not in result["markdown"]
