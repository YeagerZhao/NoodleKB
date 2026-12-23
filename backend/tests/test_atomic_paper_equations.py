"""Continuation equations in a paper can follow floating tables at a page break."""
import json

import pytest

from noodlekb.generation_atomic_outline import ATOMIC_OUTLINE_VERSION, checked_compact_outline
from noodlekb.generation_atomic_parallel import compile_outline
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION, compiled_atoms
from noodlekb.generation_structure_cards import page_cards


def paper():
    rows = [
        ("body", "text", "The method first computes a score."),
        ("table", "table", "Results from the study."),
        ("intro", "text", "The next step normalizes the score."),
        ("score", "equation", r"s=x+y \tag{7}"),
        ("normal", "equation", r"z=\frac{}{n}\tag{8}"),
        ("explanation", "text", "The denominator is the number of samples."),
        ("params", "table", "Parameter counts."),
        ("heading", "heading", "Evaluation"),
        ("result", "text", "Measured outcomes."),
    ]
    units = [{"unit_id": uid, "page": 2 if i else 1, "kind": kind, "text": text}
             for i, (uid, kind, text) in enumerate(rows)]
    material = {"file_id": "f", "revision_id": "r", "view_id": "v", "title": "Study",
                "document_kind": "paper", "units": units, "page_count": 2,
                "formula_transcriptions": {"2": r"z=\frac{s}{n}\tag{8}"}}
    proposal = {"version": ATOMIC_OUTLINE_VERSION, "title": "Study", "atomics": [
        {"title": "Method", "question": "How?", "start_index": 0},
        {"title": "Results", "question": "How well?", "start_index": 1},
    ]}
    return material, proposal


def outline_for(material, proposal):
    cards = page_cards(material, material["units"])
    visible = {c["first_index"] for c in cards}
    visible.update(e["index"] for c in cards for k in ("headings", "hints") for e in c[k])
    return checked_compact_outline(proposal, material, {}, visible)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_paper_citation_reuses_only_a_unique_table_from_another_chapter(ambiguous):
    material, proposal = paper()
    units = material["units"]
    units[1]["text"] = "<table>raw data</table>"
    units[2]["text"] = "Table 12: Test results"
    if ambiguous:
        units[6]["text"] = "Table 12: Parameter counts"
    units[-1].update(page=3, text="Tables 12 and 13 provide the measurements.")
    material["page_count"] = 3
    proposal["atomics"][1]["start_index"] = len(units) - 1
    outline = outline_for(material, proposal)
    plan, _ = compile_outline(outline, material)
    first, second = compiled_atoms(plan)
    assert "table" in first["primary_unit_ids"]
    assert second["shared_unit_ids"] == ([] if ambiguous else ["table", "intro"])
    assert compile_outline(json.loads(json.dumps(outline)), material)[0] == plan


def test_neighboring_floats_with_merged_captions_travel_together_without_reassignment():
    material, proposal = paper()
    units = material["units"]
    units[2].update(kind="table", text="Table 6: Run time\nTable 7: Error rates\n<table>data</table>")
    units[-1].update(page=3, text="See Table 7 for errors.")
    material["page_count"] = 3
    proposal["atomics"][1]["start_index"] = len(units) - 1
    chapters = outline_for(material, proposal)["atomics"]
    assert chapters[1]["shared_unit_ids"] == ["table", "intro"]
    assert chapters[1]["primary_unit_ids"] == ["result"]
    assert {"table", "intro"} <= set(chapters[0]["primary_unit_ids"])


@pytest.mark.parametrize("boundary", [1, 2])
def test_paper_equations_reach_method_writer_without_moving_results_or_changing_replay(boundary):
    material, proposal = paper()
    proposal["atomics"][1]["start_index"] = boundary
    proposal["atomics"][0]["shared_indices"] = [2]
    outline = outline_for(material, proposal)
    plan, enriched = compile_outline(outline, material)
    method, results = compiled_atoms(plan)
    assert method["shared_unit_ids"] == ["intro", "score", "normal", "explanation"]
    assert results["primary_unit_ids"] == [u["unit_id"] for u in material["units"][boundary:]]
    assert method["primary_unit_ids"] == [u["unit_id"] for u in material["units"][:boundary]]
    model = GenerationModel(None, plan_version=SECTION_PLAN_VERSION)
    request = model._section_inputs(method, enriched)
    assigned = {u["unit_id"]: u["text"] for u in request["units"]}
    assert material["formula_transcriptions"]["2"] in assigned["normal"]
    assert not {"params", "heading", "result"} & assigned.keys()
    assert compile_outline(json.loads(json.dumps(outline, sort_keys=True)), material)[0] == plan


@pytest.mark.parametrize("case", ["lecture", "missing_heading", "single", "next_task", "long", "other_page"])
def test_ambiguous_or_unbounded_derivations_stay_in_original_scope(case):
    material, proposal = paper()
    units = material["units"]
    if case == "lecture":
        material["document_kind"] = "lecture"
    if case == "missing_heading":
        units[7]["kind"] = "text"
    if case == "single":
        units[3]["kind"] = "text"
    if case == "next_task":
        proposal["atomics"].append({"title": "Other", "question": "When?", "start_index": 5})
    if case == "long":
        units[5]["text"] *= 90
    if case == "other_page":
        units[7]["page"] = units[8]["page"] = material["page_count"] = 3
    assert outline_for(material, proposal)["atomics"][0]["shared_unit_ids"] == []
