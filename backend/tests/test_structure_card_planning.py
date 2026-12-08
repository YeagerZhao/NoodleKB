import json

from noodlekb.generation_atomic_outline import ATOMIC_OUTLINE_VERSION
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from test_section_model import CapturingClient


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
