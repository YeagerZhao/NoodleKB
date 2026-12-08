import pytest
from noodlekb.errors import KnowledgeError
from noodlekb.generation_planning import reading_omission_candidates, checked_section_plan


def u(key, page, text, kind="text"):
    return {"unit_id": key, "text": text, "page": page, "kind": kind}


def test_only_structural_exact_duplicate_or_prose_explicitly_optional_can_be_skipped():
    material = {"units": [
        u("a", 1, "Loss on data"), u("p", 1, "1", "page_number"),
        u("b", 2, "Loss   on data"),
        u("optional", 3, "This slide can be skipped"), u("detail", 3, "Historical background"),
        u("guard", 4, "Optional"), u("eq", 4, "f(x)=2x"),
        u("figure", 5, "Optional"),
        u("unique", 6, "A subtle change to the data"),
    ], "visuals": [{"page": 5}]}
    got = reading_omission_candidates(material)
    assert set(got) == {"p", "b", "optional", "detail"}
    assert got["b"]["keep_unit_id"] == "a"
    plan = {"version":"section-first-v2","title":"Reading", "sections":[{"section_key":"s",
        "title":"Topic","question":"How?", "tasks":[{"atom_key":"a","title":"Explain",
        "primary_unit_ids":["a","guard","eq","figure","unique"],"block_keys":["one"]}]}],
        "omissions": {key:"not needed for the main argument" for key in got}}
    assert checked_section_plan(plan, material)
    plan["sections"][0]["tasks"][0]["primary_unit_ids"].remove("a")
    plan["omissions"]["a"] = "also omit the retained copy"
    with pytest.raises(KnowledgeError) as error:
        checked_section_plan(plan,material)
    assert error.value.code=="GENERATION_SUBSTANTIVE_OMISSION"


def test_navigation_subsection_and_repeated_toc_do_not_hide_teaching_units():
    doc = {"units": [
        u("toc1", 1, "阅读指南"), u("toc2", 1, "先决条件"), u("toc3", 1, "推导"),
        u("title", 1, "课程", "heading"), u("guide", 1, "阅读指南", "heading"),
        u("how", 1, "建议先学习，再动手。"),
        u("req", 2, "先决条件", "heading"), u("claim", 2, "条件不能省略。"),
        u("derive", 3, "推导", "heading"), u("proof", 3, "完整推导。"),
    ], "headings": [{"block_id": key} for key in ["title", "guide", "req", "derive"]]}
    assert set(reading_omission_candidates(doc)) == {"toc1","toc2","toc3","guide","how"}
    doc["units"][5]["text"] = "关键假设是条件独立。"
    assert set(reading_omission_candidates(doc)) == {"toc1","toc2","toc3"}
