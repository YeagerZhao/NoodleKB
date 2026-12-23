import json

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_atomic_outline import ATOMIC_OUTLINE_VERSION
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from test_section_model import CapturingClient


def test_dense_cards_keep_derivation_context_and_final_rule_over_visual_placeholders():
    from noodlekb.generation_structure_cards import page_cards

    rows = [("table", "<table>" + "floating rows " * 30),
            ("text", "The construction starts with " + "a component " * 14 + "and a projection."),
            ("equation", "y = P(x)"),
            ("text", "Projection maps the representation into the next space."),
            ("heading", "Validation"), ("text", "Check the example. " * 18),
            ("text", "Reject an input outside the domain."),
            ("visual_reference", "location only")]
    units = [dict(unit_id=str(i), page=1, kind=kind, text=text) for i, (kind, text) in enumerate(rows)]
    card, = page_cards({}, units)
    hints = {h["index"]: h["text"] for h in card["hints"]}
    assert hints[1].endswith("and a projection.") and hints[3].startswith("Projection")
    assert hints[5].startswith("Check") and hints[6].startswith("Reject")
    assert 0 not in hints and 7 not in hints


def test_algorithm_keeps_its_condition_on_a_page_with_prose():
    from noodlekb.generation_structure_cards import page_cards

    units = [dict(unit_id="a", page=1, kind="text", text="Sort the input first."),
             dict(unit_id="b", page=1, kind="code",
                  text='<div class="mineru-algorithm">if a < b and c > d: emit(a)</div>')]
    card, = page_cards({}, units)
    assert card["hints"][-1] == {"index": 1, "text": "if a < b and c > d: emit(a)"}


def test_dense_card_preserves_split_premise_without_swallowing_its_source_anchor():
    from noodlekb.generation_structure_cards import page_cards

    parts = ["The measurements were taken at a constant pressure of",
             "2 bar. Only the temperature varied.", "Repeated details. " * 30,
             "Other observations.", "End of the experiment."]
    units = [dict(unit_id=str(i), page=1, kind="text", text=part) for i, part in enumerate(parts)]
    card, = page_cards({}, units)
    assert card["hints"][:2] == [{"index": i, "text": parts[i]} for i in (0, 1)]


def test_agenda_only_carries_source_list_under_the_outline_heading():
    from noodlekb.generation_structure_cards import agenda_hints

    data = mat()
    data["units"][2]["text"] = "• Concepts\n• Process"
    assert not agenda_hints(data)
    data["units"][1]["text"] = "Outline"
    data["units"][4]["text"] = "• An ordinary content bullet"
    assert agenda_hints(data) == ["Concepts", "Process"]
    data["units"][2]["text"] = "• Concepts\nüFirst method\n✓ Second method\n• Process"
    assert agenda_hints(data) == ["Concepts", "  - First method", "  - Second method", "Process"]


def test_numbered_paper_titles_recover_flattened_hierarchy_only_in_order():
    from noodlekb.generation_structure_cards import numbered_heading_hints

    units = [dict(unit_id=str(i), page=i//2 + 1, kind="heading", text=t)
             for i, t in enumerate(("Title", "1 Background", "2 Model", "2.1 Setup", "2.2 Fitting", "3 Evaluation"))]
    found = numbered_heading_hints({}, units)
    assert [(h["index"], h["level"]) for h in found] == [(1, 1), (2, 1), (3, 2), (4, 2), (5, 1)]
    units[4]["text"] = "3.2 Fitting"
    assert not numbered_heading_hints({}, units)


def mat():
    us=[
      ("toc","page_number",1,"Contents"),
      ("a","heading",2,"Mechanism"),("b","text",2,"The definition and evidence."),
      ("c","heading",3,"Examples"),("d","text",3,"Example conditions."),
      ("e","heading",3,"Tradeoffs"),("f","text",3,"Important result."),
      ("g","page_number",3,"3"),("h","page_number",4,"4")]
    return {"title":"Source","page_count":4,
            "units":[dict(unit_id=i,kind=k,page=p,text=t) for i,k,p,t in us],
            "headings":[{"block_id":"a","level":1},{"block_id":"c","level":2},{"block_id":"e","level":1}]}


def toc():
    return [{"title":"Mechanism","page":2,"level":1},{"title":"Examples","page":3,"level":2},
            {"title":"Tradeoffs","page":3,"level":1}]


def test_aligned_outline_skips_model_and_retains_pages_and_child():
    c=CapturingClient({})
    g=GenerationModel(c,plan_version=SECTION_PLAN_VERSION)
    got=g.plan_atomic_outline(mat(),lambda:False,compact=True,source_outline=toc())
    assert c.messages==[] and g.last_call is None
    assert g.last_atomic_layout_mode=="verified_outline"
    a,b=got["atomics"]
    assert [a["title"],b["title"]]==["Mechanism","Tradeoffs"]
    assert a["sections"][0]["title"]=="Examples" and b["sections"]==[]
    assert a["primary_pages"]==[2,3] and b["primary_pages"]==[3]
    assert [p["status"] for p in got["page_allocation"]]==["omitted","included","partially_omitted","omitted"]
    assert got["page_allocation"][2]["primary_atomic_keys"]==[a["atomic_key"],b["atomic_key"]]
    assert got["page_allocation"][2]["omissions"]==[{"unit_id":"g","reason":"Layout"}]


def test_unaligned_outline_goes_through_cards_not_full_payload():
    m=mat()
    m["units"][2]["text"] += " filler"*110+" TAIL_SENTINEL_MUST_STAY_LOCAL"
    bad=toc();bad[1]["page"]=4
    plan={"version":ATOMIC_OUTLINE_VERSION,"title":"Source","atomics":[
        {"title":"Mechanism","question":"What and how?","start_index":0},
        {"title":"Tradeoffs","question":"What limits it?","start_index":4}]}
    c=CapturingClient(plan)
    g=GenerationModel(c,plan_version=SECTION_PLAN_VERSION)
    got=g.plan_atomic_outline(m,lambda:True,compact=True,source_outline=bad)
    wire=json.loads(c.messages[0][1]["content"])["inputs"]
    assert "page_cards" in wire and "source_units" not in wire
    assert "TAIL_SENTINEL" not in str(wire)
    assert g.last_atomic_layout_mode=="structure_cards_with_toc"
    assert [h["title"] for h in wire["verified_toc_anchors"]]==["Mechanism","Tradeoffs"]
    assert got["atomics"][0]["primary_unit_ids"]==["a","b","c","d"]


def test_printed_toc_reused_before_navigation_is_skipped():
    m=mat()
    # A front-page list explicitly duplicates three ordered body headings.
    m["units"]=[dict(unit_id=f"toc-{i}",kind="text",page=1,text=title)
                for i,title in enumerate(["Mechanism","Examples","Tradeoffs"])]+[
                    dict(unit_id="root",kind="title",page=1,text="Source")]+m["units"][1:]
    m["headings"].insert(0,{"block_id":"root","level":0})
    c=CapturingClient({})
    got=GenerationModel(c,plan_version=SECTION_PLAN_VERSION)
    out=got.plan_atomic_outline(m,lambda:False,compact=True)
    assert got.last_atomic_layout_mode=="printed_toc" and not c.messages
    assert out["page_allocation"][0]["status"]=="partially_omitted"
    assert len(out["page_allocation"][0]["omissions"])==3

def test_outline_hints_bind_numbered_or_markup_heading_to_exact_page_only():
    from noodlekb.generation_structure_cards import outline_hints
    m=mat()
    m["units"][1]["text"]="1 Intro<sub>duction</sub>"
    out=outline_hints(m,m["units"],[
        {"title":"Introduction","page":2,"level":0},
        {"title":"Examples","page":4,"level":1},
        {"title":"Tradeoffs","page":3,"level":0}])
    assert [(h["title"],h["index"]) for h in out]==[("Introduction",1),("Tradeoffs",5)]


def test_compact_model_anchors_cover_the_right_pages_and_split_inside_a_page():
    from noodlekb.generation_atomic_parallel import compile_outline
    from noodlekb.generation_workflow_v4 import LECTURE_FIGURE_POLICY

    material = mat() | {"lecture_figure_policy": LECTURE_FIGURE_POLICY}
    chapters = [{"title": name, "question": name, "start_anchor": anchor,
                 "goal": {"goal_id": name, "must_cover": [name]}}
                for name, anchor in [("Mechanism", "p2"), ("Examples", "p3"), ("Tradeoffs", "p3.3")]]
    chapters[-1]["shared_anchors"] = ["p2.2"]
    client = CapturingClient({"version": ATOMIC_OUTLINE_VERSION, "title": "Source", "atomics": chapters})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    outline = model.plan_atomic_outline(material, lambda: True, compact=True, source_outline=toc())
    request = json.loads(client.messages[0][1]["content"])
    assert [h["anchor"] for h in request["inputs"]["verified_toc_anchors"]] == ["p2", "p3", "p3.3"]
    assert "start_index" not in str(request)
    # Page 3 starts at offset 2; raw offset 3 is the continuation of Examples.
    plan, _ = compile_outline(outline, material)
    tasks = [section["tasks"][0] for section in plan["sections"]]
    assert [t["primary_unit_ids"] for t in tasks] == [["a", "b"], ["c", "d"], ["e", "f"]]
    assert tasks[-1]["shared_unit_ids"] == ["b"]


@pytest.mark.parametrize("boundary", [{"start_index": 3}, {"start_anchor": "p3.5"},
                                       {"start_anchor": "p3", "shared_anchors": ["p4"]}])
def test_compact_planner_cannot_turn_page_numbers_or_invented_anchors_into_legal_offsets(boundary):
    chapters = [{"title": "Mechanism", "question": "How?", "start_anchor": "p2",
                 "goal": {"goal_id": "one", "must_cover": ["Explanation"]}},
                {"title": "Examples", "question": "Which?", **boundary,
                 "goal": {"goal_id": "two", "must_cover": ["Cases"]}}]
    client = CapturingClient({"version": ATOMIC_OUTLINE_VERSION, "title": "Source", "atomics": chapters})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
    with pytest.raises(KnowledgeError) as exc:
        model.plan_atomic_outline(mat(), lambda: True, compact=True)
    assert exc.value.code in {"GENERATION_INVALID_OUTPUT", "GENERATION_INVALID_EVIDENCE"}
    assert len(client.messages) == 2
