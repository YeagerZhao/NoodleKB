"""Evidence accounting and fixed readback safety; no database or model service."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import (apply_atom_patch, atom_input_hash, canonical_hash,
    checked_atom, checked_plan, checked_review)
from noodlekb.generation_material import material_from_read
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_render import render_note
from noodlekb.source_refs import parse_source_ref


@pytest.fixture
def material():
    return material_from_read({
        "file_id": "10000000-0000-0000-0000-000000000001",
        "revision_id": "10000000-0000-0000-0000-000000000002",
        "view_id": "10000000-0000-0000-0000-000000000003",
        "content_sha256": "a" * 64, "page_count": 2, "headings": [],
        "blocks": [{"block_id": "u1", "page": 1, "type": "text", "text": "For x > 0, log(x) is defined."},
                   {"block_id": "u2", "page": 2, "type": "equation", "text": "d log(x) / dx = 1/x, x > 0."}],
        "visuals": [], "visual_inventory_known": True}, title="Logarithm lecture", relative_path="lectures/log.pdf")


def plan_for(material):
    return {"title": "Logarithm", "atoms": [{"atom_key": "log", "title": "When is log differentiable?",
        "evidence_ids": ["u1", "u2"]}], "assignments": {"u1": "log", "u2": "log"}, "omissions": {}}


def atom_for(plan):
    return {"atom_key": "log", "title": plan["atoms"][0]["title"], "blocks": [
        {"markdown": "For $x>0$, $\\log x$ has derivative $1/x$.", "evidence_ids": ["u1", "u2"]}], "gaps": []}


def expect_code(code, function, *args):
    with pytest.raises(KnowledgeError) as caught:
        function(*args)
    assert caught.value.code == code


def test_whole_source_can_have_one_atom_and_preserves_formula_conditions(material):
    plan = checked_plan(plan_for(material), material)
    atom = checked_atom(atom_for(plan), plan["atoms"][0], material)
    assert len(plan["atoms"]) == 1 and len(plan["assignments"]) == 2
    assert "x>0" in atom["blocks"][0]["markdown"]
    assert atom_input_hash(material["material_hash"], "profile", plan, plan["atoms"][0]) != atom_input_hash(
        material["material_hash"], "other-profile", plan, plan["atoms"][0])


@pytest.mark.parametrize("change", ["missing", "extra", "overlap"])
def test_source_accounting_rejects_gaps_invented_units_and_double_decisions(material, change):
    plan = plan_for(material)
    if change == "missing":
        del plan["assignments"]["u2"]
    elif change == "extra":
        plan["assignments"]["invented"] = "log"
    else:
        plan["omissions"]["u1"] = "repeated"
    expect_code("GENERATION_INCOMPLETE_COVERAGE", checked_plan, plan, material)


def test_explicit_omission_cannot_hide_substantive_evidence(material):
    plan = plan_for(material)
    del plan["assignments"]["u2"]
    plan["omissions"]["u2"] = "not needed"
    expect_code("GENERATION_SUBSTANTIVE_OMISSION", checked_plan, plan, material)
    structural = deepcopy(material)
    structural["units"][1]["kind"] = "footer"
    assert checked_plan(plan, structural)["omissions"] == {"u2": "not needed"}


@pytest.mark.parametrize("change,code", [("invented", "GENERATION_INVALID_EVIDENCE"),
    ("missing", "GENERATION_INCOMPLETE_COVERAGE"), ("gap", "GENERATION_EVIDENCE_GAP"),
    ("uri", "GENERATION_INVALID_OUTPUT")])
def test_atom_never_promotes_missing_or_fabricated_evidence(material, change, code):
    plan = plan_for(material)
    atom = atom_for(plan)
    if change == "invented":
        atom["blocks"][0]["evidence_ids"] = ["u1", "other"]
    elif change == "missing":
        atom["blocks"][0]["evidence_ids"] = ["u1"]
    elif change == "gap":
        atom["gaps"] = ["Missing formula condition"]
    else:
        atom["blocks"][0]["markdown"] += " [fake](noodlekb://sources/fake)"
    expect_code(code, checked_atom, atom, plan["atoms"][0], material)


def test_review_must_cover_all_atoms_and_blocker_overrides_passed(material):
    atoms = [atom_for(plan_for(material))]
    review = {"passed": True, "checked_atom_keys": ["log"], "issues": []}
    assert checked_review(review, atoms, material)["passed"]
    review["issues"] = [{"rule_id": "FORMULA_CONDITIONS", "severity": "blocker", "atom_key": "log",
        "location": "blocks[0]", "evidence_ids": ["u1"], "evidence": "x > 0 required",
        "suggestion": "Keep the condition next to the formula"}]
    expect_code("GENERATION_REVIEW_BLOCKED", checked_review, review, atoms, material)
    review["issues"] = []
    review["checked_atom_keys"] = ["other"]
    expect_code("GENERATION_INVALID_REVIEW", checked_review, review, atoms, material)


def test_rendered_citations_resolve_fixed_revision_pages_and_hash_only_atom_body(material):
    plan = checked_plan(plan_for(material), material)
    atom = checked_atom(atom_for(plan), plan["atoms"][0], material)
    result = render_note(plan, [atom | {"result_id": "persisted", "result_sha256": canonical_hash(atom)}], material)
    assert result["manifest"]["atoms"][0]["result_id"] == "persisted"
    assert result["manifest"]["atoms"][0]["result_sha256"] == canonical_hash(atom)
    assert result["source_scope"] == {"page_start": 1, "page_end": 2}
    assert [parse_source_ref(ref)["page"] for ref in result["refs"]] == [1, 2]
    assert all(parse_source_ref(ref)["revision_id"] == material["revision_id"] for ref in result["refs"])
    assert render_note(plan, [atom], material)["markdown"] == result["markdown"]
    expect_code("GENERATION_ATOM_HASH_MISMATCH", render_note, plan, [atom | {"result_sha256": "wrong"}], material)


def test_local_patch_keeps_unaffected_atom_and_rejects_scope_expansion(material):
    plan = plan_for(material)
    plan["atoms"] = [{"atom_key": key, "title": key, "evidence_ids": [unit]} for key, unit in [("a", "u1"), ("b", "u2")]]
    plan["assignments"] = {"u1": "a", "u2": "b"}
    atoms = [{"atom_key": p["atom_key"], "title": p["title"], "blocks": [
        {"markdown": p["title"], "evidence_ids": p["evidence_ids"]}], "gaps": []} for p in plan["atoms"]]
    replacement = deepcopy(atoms[1])
    replacement["blocks"][0]["markdown"] = "For x > 0, derivative is 1/x."
    fixed = apply_atom_patch(atoms, [replacement], plan, material)
    assert fixed[0] is atoms[0] and fixed[1] == replacement and atoms[1] != replacement
    replacement["atom_key"] = "invented"
    expect_code("GENERATION_INVALID_PATCH", apply_atom_patch, atoms, [replacement], plan, material)


@pytest.mark.parametrize("change,code", [("page", "GENERATION_PAGE_GAP"),
    ("visual", "GENERATION_VISUAL_EVIDENCE_REQUIRED")])
def test_incomplete_pdf_cannot_be_presented_as_completely_read(material, change, code):
    read = {k: material[k] for k in ("file_id", "revision_id", "view_id", "content_sha256", "page_count")}
    read["blocks"] = [{"block_id": u["unit_id"], "page": u["page"], "type": u["kind"], "text": u["text"]}
                       for u in material["units"]]
    read["visuals"] = []
    read["visual_inventory_known"] = True
    if change == "page":
        read["blocks"].pop()
    else:
        read["visuals"] = [{"visual_id": "diagram", "page": 1, "type": "chart", "caption": "Log curve"}]
    with pytest.raises(KnowledgeError) as caught:
        material_from_read(read, title="Lecture", relative_path="lecture.pdf")
    assert caught.value.code == code


def test_model_checks_full_budget_before_network_and_again_on_actual_send(material):
    calls = []
    class Client:
        config = SimpleNamespace(profile_hash="test", input_token_limit=32, max_output_tokens=16)
        def generate(self, messages, *, before_send):
            calls.append(messages)
            assert before_send() is True
            return SimpleNamespace(payload=plan_for(material), usage="unknown", elapsed_seconds=0, model="test")
    model = GenerationModel(Client())
    expect_code("GENERATION_INPUT_TOO_LONG", model.plan, material, lambda: True)
    assert not calls
    model.client.config.input_token_limit = 100000
    permits = []
    assert model.plan(material, lambda: permits.append(True) or True) == plan_for(material)
    assert len(permits) == 2 and len(calls) == 1
    assert model.last_call["usage"] == "unknown"


def test_provider_failure_preserves_safe_error_code():
    from types import SimpleNamespace
    from noodlekb.answers import AnswerError
    from noodlekb.generation_contracts import LecturePlan
    from noodlekb.generation_model import GenerationModel
    class RejectedProvider:
        config = SimpleNamespace(input_token_limit=16000, max_output_tokens=1200)
        def generate(self, messages, before_send):
            before_send()
            raise AnswerError("answer_auth_failed")
    with pytest.raises(KnowledgeError) as error:
        GenerationModel(RejectedProvider())._call("plan", {}, LecturePlan, lambda: True)
    assert error.value.code == "GENERATION_ANSWER_AUTH_FAILED"


def test_one_table_text_does_not_certify_another_table_on_same_page():
    read = {"file_id": "f", "revision_id": "r", "view_id": "v", "content_sha256": "a" * 64,
        "page_count": 1, "visual_inventory_known": True, "blocks": [{"block_id": "t1", "page": 1, "text": "one parsed table", "type": "table"}],
        "visuals": [{"visual_id": "t1", "page": 1, "type": "table"},
                    {"visual_id": "t2", "page": 1, "type": "table"}]}
    from noodlekb.generation_material import material_from_read
    with pytest.raises(KnowledgeError) as error:
        material_from_read(read, title="two tables", relative_path="tables.pdf")
    assert error.value.code == "GENERATION_VISUAL_EVIDENCE_REQUIRED"


def structural_plan(material):
    """Identifiers intentionally disagree with source order, as JSONB may reorder keys."""
    full = deepcopy(material)
    full["units"] = [{"unit_id": "h2", "page": 1, "text": "First header", "kind": "header"},
        full["units"][0], {"unit_id": "h1", "page": 2, "text": "Second header", "kind": "header"},
        full["units"][1]]
    plan = plan_for(full)
    plan["omissions"] = {"h2": "Repeated header two", "h1": "Repeated header one"}
    return full, plan


def test_omission_order_uses_frozen_source_not_json_object_order(material):
    import json
    full, plan = structural_plan(material)
    atom = atom_for(plan)
    initial = render_note(plan, [atom], full)
    roundtripped = render_note(json.loads(json.dumps(plan, sort_keys=True)), [atom], full)
    assert initial == roundtripped
    assert initial["markdown"].index("`h2`") < initial["markdown"].index("`h1`")


@pytest.mark.parametrize("field", ["note_title", "atom_title", "omission_reason"])
@pytest.mark.parametrize("protocol", ["noodlekb:", "NoOdLeKb:"])
def test_every_plan_text_field_rejects_model_source_links(material, field, protocol):
    full, plan = structural_plan(material)
    malicious = "[invented](" + protocol + "//sources/not-provided)"
    if field == "note_title":
        plan["title"] = malicious
    elif field == "atom_title":
        plan["atoms"][0]["title"] = malicious
    else:
        plan["omissions"]["h2"] = malicious
    expect_code("GENERATION_INVALID_OUTPUT", checked_plan, plan, full)


def test_atom_title_and_body_share_source_link_protection(material):
    plan = plan_for(material)
    plan["atoms"][0]["title"] = "NoOdLeKb://forged"
    atom = atom_for(plan)
    expect_code("GENERATION_INVALID_OUTPUT", checked_atom, atom, plan["atoms"][0], material)
    clean = plan_for(material)
    body = atom_for(clean)
    body["blocks"][0]["markdown"] += " NoOdLeKb://forged"
    expect_code("GENERATION_INVALID_OUTPUT", checked_atom, body, clean["atoms"][0], material)


def test_normal_math_and_external_links_remain_valid(material):
    plan = plan_for(material)
    plan["title"] = "Log $x>0$ — https://example.org/lecture"
    plan = checked_plan(plan, material)
    atom = atom_for(plan)
    atom["blocks"][0]["markdown"] += " Background: https://example.org/lecture."
    checked = checked_atom(atom, plan["atoms"][0], material)
    result = render_note(plan, [checked], material)
    assert "https://example.org/lecture" in result["markdown"]
    assert "noodlekb://sources/" in result["markdown"]
