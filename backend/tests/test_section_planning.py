"""Section-first structural contracts, independent of DB, provider and renderer."""
from copy import deepcopy

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import (apply_atom_patch, atom_input_hash, canonical_hash,
    checked_atom, checked_plan)
from noodlekb.generation_planning import (SECTION_PLAN_VERSION, checked_section_plan,
    checked_section_atom, compiled_atoms)


@pytest.fixture
def material():
    return {"units": [{"unit_id": key, "page": page, "text": text, "kind": kind}
        for key, page, text, kind in [("u1", 1, "Definition", "text"),
            ("u2", 1, "Condition x > 0", "text"), ("u3", 2, "Proof", "equation"),
            ("h1", 2, "Page 2", "page_number")]]}


def plan_for():
    return {"version": SECTION_PLAN_VERSION, "title": "One coherent argument",
        "sections": [{"section_key": "foundation", "title": "What is assumed?",
            "question": "What are the definition and condition?", "requires_sections": [],
            "tasks": [{"atom_key": "definition", "title": "Definition and assumptions",
                "primary_unit_ids": ["u1", "u2"], "shared_unit_ids": [], "block_keys": ["define"]}]},
            {"section_key": "proof", "title": "Why does it hold?", "question": "Why is the claim true?",
                "requires_sections": ["foundation"], "tasks": [{"atom_key": "argument",
                    "title": "A complete proof", "primary_unit_ids": ["u3"],
                    "shared_unit_ids": ["u2"], "block_keys": ["proof-body"]}]}],
        "omissions": {"h1": "Physical page number"}}


def atom_for(task, evidence=None):
    return {"atom_key": task["atom_key"], "title": task["title"], "blocks": [
        {"block_key": task["block_keys"][0], "markdown": "An evidence-grounded explanation.",
            "evidence_ids": task["primary_unit_ids"] if evidence is None else evidence}], "gaps": []}


def expect_code(code, function, *args):
    with pytest.raises(KnowledgeError) as error:
        function(*args)
    assert error.value.code == code


def test_one_canonical_plan_derives_tasks_without_storing_duplicate_flat_list(material):
    raw = plan_for()
    plan = checked_plan(raw, material)
    assert plan == raw and "atoms" not in plan and "assignments" not in plan
    atoms = compiled_atoms(plan)
    assert [a["atom_key"] for a in atoms] == ["definition", "argument"]
    assert atoms[1]["evidence_ids"] == ["u3", "u2"]
    assert atoms[1]["requires_sections"] == ["foundation"]
    assert atoms[1]["section_key"] == "proof" and atoms[1]["plan_version"] == SECTION_PLAN_VERSION
    atoms[1]["primary_unit_ids"].append("do-not-mutate-stored-plan")
    assert plan["sections"][1]["tasks"][0]["primary_unit_ids"] == ["u3"]


@pytest.mark.parametrize("change,code", [
    ("duplicate_section", "GENERATION_INVALID_PLAN"), ("duplicate_task", "GENERATION_INVALID_PLAN"),
    ("duplicate_block", "GENERATION_INVALID_PLAN"), ("duplicate_primary", "GENERATION_INVALID_PLAN"),
    ("missing", "GENERATION_INCOMPLETE_COVERAGE"), ("unknown_primary", "GENERATION_INCOMPLETE_COVERAGE"),
    ("unknown_shared", "GENERATION_INVALID_EVIDENCE"), ("omitted_shared", "GENERATION_INVALID_EVIDENCE"),
    ("own_shared", "GENERATION_INVALID_EVIDENCE"), ("unknown_dependency", "GENERATION_INVALID_PLAN"),
    ("self_dependency", "GENERATION_INVALID_PLAN"), ("cyclic_dependency", "GENERATION_INVALID_PLAN"),
    ("duplicate_dependency", "GENERATION_INVALID_PLAN"), ("substantive_omission", "GENERATION_SUBSTANTIVE_OMISSION")])
def test_invalid_plan_accounting_and_reading_dependencies_are_rejected(material, change, code):
    plan = plan_for()
    first, second = plan["sections"]
    task = second["tasks"][0]
    if change == "duplicate_section": second["section_key"] = first["section_key"]
    elif change == "duplicate_task": task["atom_key"] = first["tasks"][0]["atom_key"]
    elif change == "duplicate_block": task["block_keys"] = ["same", "same"]
    elif change == "duplicate_primary": task["primary_unit_ids"].append("u2")
    elif change == "missing": first["tasks"][0]["primary_unit_ids"].remove("u2")
    elif change == "unknown_primary": task["primary_unit_ids"].append("not-in-source")
    elif change == "unknown_shared": task["shared_unit_ids"] = ["not-in-source"]
    elif change == "omitted_shared": task["shared_unit_ids"] = ["h1"]
    elif change == "own_shared": task["shared_unit_ids"] = ["u3"]
    elif change == "unknown_dependency": second["requires_sections"] = ["not-a-section"]
    elif change == "self_dependency": second["requires_sections"] = ["proof"]
    elif change == "cyclic_dependency": first["requires_sections"] = ["proof"]
    elif change == "duplicate_dependency": second["requires_sections"] = ["foundation", "foundation"]
    else:
        plan["sections"].pop()
        plan["omissions"]["u3"] = "Not useful"
    expect_code(code, checked_section_plan, plan, material)


@pytest.mark.parametrize("location", ["plan_title", "section_title", "question", "task_title", "omission"])
@pytest.mark.parametrize("marker", ["NoOdLeKb://fake", "NoOdLeKb-BlOcK:fake"])
def test_all_new_plan_text_rejects_fake_source_and_block_protocols(material, location, marker):
    plan = plan_for()
    if location == "plan_title": plan["title"] = marker
    elif location == "section_title": plan["sections"][0]["title"] = marker
    elif location == "question": plan["sections"][0]["question"] = marker
    elif location == "task_title": plan["sections"][0]["tasks"][0]["title"] = marker
    else: plan["omissions"]["h1"] = marker
    expect_code("GENERATION_INVALID_OUTPUT", checked_plan, plan, material)


def test_shared_context_may_be_read_without_repeated_prose_but_primary_is_required(material):
    task = compiled_atoms(checked_plan(plan_for(), material))[1]
    body = atom_for(task)
    assert checked_atom(body, task, material) == body
    with_shared = atom_for(task, ["u3", "u2"])
    assert checked_atom(with_shared, task, material) == with_shared
    expect_code("GENERATION_INCOMPLETE_COVERAGE", checked_atom, atom_for(task, ["u2"]), task, material)
    expect_code("GENERATION_INVALID_EVIDENCE", checked_atom, atom_for(task, ["u3", "unknown"]), task, material)


@pytest.mark.parametrize("change,code", [("wrong_key", "GENERATION_INVALID_OUTPUT"),
    ("extra_block", "GENERATION_INVALID_OUTPUT"), ("gap", "GENERATION_EVIDENCE_GAP"),
    ("fake_anchor", "GENERATION_INVALID_OUTPUT"), ("fake_title", "GENERATION_INVALID_OUTPUT")])
def test_v2_atom_block_contract_and_scope_are_enforced(material, change, code):
    task = compiled_atoms(checked_plan(plan_for(), material))[1]
    atom = atom_for(task)
    if change == "wrong_key": atom["blocks"][0]["block_key"] = "unknown-block"
    elif change == "extra_block": atom["blocks"].append(deepcopy(atom["blocks"][0]))
    elif change == "gap": atom["gaps"] = ["Required evidence absent"]
    elif change == "fake_anchor": atom["blocks"][0]["markdown"] = "noodlekb-block:fake"
    else: atom["title"] = "noodlekb-block:fake"
    expect_code(code, checked_section_atom, atom, task, material)


def test_block_order_must_match_and_local_patch_keeps_untouched_result(material):
    plan = plan_for()
    plan["sections"][1]["tasks"][0]["block_keys"] = ["proof-step", "proof-end"]
    plan = checked_plan(plan, material)
    tasks = compiled_atoms(plan)
    first = atom_for(tasks[0])
    proof = atom_for(tasks[1])
    proof["blocks"].append({"block_key": "proof-end", "markdown": "Thus the claim follows.", "evidence_ids": ["u3"]})
    assert checked_atom(proof, tasks[1], material) == proof
    reverse = deepcopy(proof); reverse["blocks"].reverse()
    expect_code("GENERATION_INVALID_OUTPUT", checked_atom, reverse, tasks[1], material)
    fixed = deepcopy(proof); fixed["blocks"][1]["markdown"] = "The same supported conclusion, clearer."
    patched = apply_atom_patch([first, proof], [fixed], plan, material)
    assert patched[0] is first and patched[1] == fixed and proof["blocks"][1]["markdown"] != fixed["blocks"][1]["markdown"]


def test_v1_contract_and_hash_keep_original_behavior(material):
    plan = {"title": "Original note", "atoms": [{"atom_key": "whole", "title": "Original",
        "evidence_ids": ["u1", "u2", "u3"]}], "assignments": {key: "whole" for key in ["u1", "u2", "u3"]},
        "omissions": {"h1": "Page number"}}
    assert checked_plan(plan, material) == plan and compiled_atoms(plan) is plan["atoms"]
    task = plan["atoms"][0]
    expected = canonical_hash({"material_hash": "material", "model_profile_hash": "model", "plan": plan,
        "atom_plan": task, "template_version": "lecture-v1"})
    assert atom_input_hash("material", "model", plan, task) == expected
    v2 = checked_plan(plan_for(), material)
    assert atom_input_hash("material", "model", v2, compiled_atoms(v2)[0]) != expected


def test_block_names_are_local_to_task_but_reading_prerequisites_must_be_earlier(material):
    plan = plan_for()
    plan["sections"][1]["tasks"][0]["block_keys"] = ["define"]
    assert checked_plan(plan, material) == plan  # Both tasks may use a local block called define.
    plan["sections"][0]["requires_sections"] = ["proof"]
    expect_code("GENERATION_INVALID_PLAN", checked_plan, plan, material)

def test_ownership_map_expands_one_primary_and_does_not_drop_shared(material):
    from noodlekb.generation_ownership import expand_ownership_plan
    from noodlekb.generation_plan_stage import checked_plan
    raw=plan_for()
    ownership={}
    for sec in raw["sections"]:
        for t in sec["tasks"]:
            ownership.update({k:t["atom_key"] for k in t.pop("primary_unit_ids")})
    p=raw|{"version":"section-ownership-v1","ownership":ownership}
    expanded=expand_ownership_plan(p,material)
    assert checked_plan(expanded,material)==plan_for()
    assert "primary_unit_ids" not in p["sections"][0]["tasks"][0]


def test_ownership_map_never_assigns_unknown_source(material):
    from noodlekb.generation_ownership import expand_ownership_plan
    from noodlekb.errors import KnowledgeError
    import pytest
    raw=plan_for()
    ownership={}
    for t in (t for sec in raw["sections"] for t in sec["tasks"]):
        ownership.update({k:t["atom_key"] for k in t.pop("primary_unit_ids")})
    ownership["not-in-source"]=next(iter(ownership.values()))
    with pytest.raises(KnowledgeError):
        expand_ownership_plan(raw|{"version":"section-ownership-v1","ownership":ownership},material)



def test_single_layout_namespace_compiles_to_section_tasks(material):
    from noodlekb.generation_ownership import expand_section_layout
    from noodlekb.generation_contracts import checked_plan
    base=plan_for()
    sections=[]
    owners={}
    for s in base["sections"]:
        t=s["tasks"][0]
        sections.append({k:v for k,v in s.items() if k!="tasks"} | {
            "block_keys":t["block_keys"],"shared_unit_ids":t["shared_unit_ids"]})
        owners.update({u:s["section_key"] for u in t["primary_unit_ids"]})
    out=expand_section_layout({"version":"section-layout-v1","title":base["title"],
                              "sections":sections,"ownership":owners,"omissions":base["omissions"]},material)
    assert checked_plan(out,material)==out
    assert all(sec["section_key"]==sec["tasks"][0]["atom_key"] for sec in out["sections"])

def test_source_section_boundaries_partition_all_units_without_copying_ids(material):
    from noodlekb.generation_source_layout import expand_source_layout
    from noodlekb.generation_contracts import checked_plan
    layout={"version":"section-source-layout-v1","title":"Evidence notebook","sections":[
      {"section_key":"first","title":"First","question":"What?","start_index":0,"block_keys":["first"]},
      {"section_key":"second","title":"Second","question":"Why?","start_index":2,"block_keys":["second"]}]}
    draft=expand_source_layout(layout,material)
    assert checked_plan(draft,material)==draft
    assert [k for s in draft["sections"] for t in s["tasks"] for k in t["primary_unit_ids"]] == [
       u["unit_id"] for u in material["units"]]
    assert not draft["omissions"]


def test_bad_source_layout_leaves_nothing_accepted(material):
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_source_layout import expand_source_layout
    for a,b in ((1,2),(0,0),(0,99)):
        layout={"version":"section-source-layout-v1","title":"Evidence notebook","sections":[
          {"section_key":"first","title":"First","question":"What?","start_index":a,"block_keys":["first"]},
          {"section_key":"second","title":"Second","question":"Why?","start_index":b,"block_keys":["second"]}]}
        with pytest.raises(KnowledgeError):
            expand_source_layout(layout,material)
