# H1 MCP transport, persisted leases, allow-list and document grants.
import base64
import hashlib
import json
from dataclasses import replace

from fastapi.testclient import TestClient

from noodlekb.api import create_app
from noodlekb import generation_host_probe
from noodlekb.settings import Settings
from noodlekb.source_refs import make_source_ref
from test_generation_api import source_pdf
from test_read_access import OWNER, OWNER_KEY, create_client, create_mcp_client, grant, rpc


def call(client, actor, tool, args):
    response=rpc(client,actor,"tools/call",{"name":"NoodleKB_HostVision"+tool,"arguments":args})
    assert response.status_code==200,response.text
    result=response.json()["result"]
    if not result.get("isError") and len(result.get("content",[]))==1:
        result.setdefault("structuredContent",json.loads(result["content"][0]["text"]))
    return result


def test_host_png_leases_idempotence_scope_and_revocation(database,roots,monkeypatch):
    root,data=roots
    settings=Settings(database.url.render_as_string(hide_password=False),root,data,OWNER_KEY)
    tick=[100.0]
    monkeypatch.setattr(generation_host_probe,"time",type("Clock",(),{"time":lambda:tick[0]}))
    with TestClient(create_app(replace(settings,mcp_host_vision_clients=frozenset({"vision-host","other-host"})))) as client:
        source=source_pdf(client,roots)
        guy=create_mcp_client(client,"vision-host")
        other=create_mcp_client(client,"other-host")
        reader=create_mcp_client(client,"generic-read")
        for label in ("vision-host","other-host","generic-read"):
            grant(client,label,source)
        ref=make_source_ref(*(source[k] for k in ("file_id","revision_id","view_id")),{"page":1})
        args={"source_ref":ref,"pages":[1,2],"request_key":"fixed-run"}
        assert call(client,reader,"Start",args)["isError"]
        answer=call(client,guy,"Start",args)
        assert not answer.get("isError"), answer
        started=answer["structuredContent"]
        assert client.app.state.generation.jobs.next_job() is None
        assert call(client,guy,"Start",args)["structuredContent"]==started
        job=started["job_id"]
        assert call(client,other,"Claim",{"job_id":job,"claim_key":"first"})["isError"]
        result=call(client,guy,"Claim",{"job_id":job,"claim_key":"first"})
        info=json.loads(result["content"][0]["text"])
        assert result["content"][1]["type"]=="image"
        raw=base64.b64decode(result["content"][1]["data"],validate=True)
        assert raw[:8]==b"\x89PNG\r\n\x1a\n" and hashlib.sha256(raw).hexdigest()==info["image_sha256"]
        locked=call(client,guy,"Claim",{"job_id":job,"claim_key":"next"})
        assert json.loads(locked["content"][0]["text"])["state"]=="leased"
        tick[0]+=181
        new=call(client,guy,"Claim",{"job_id":job,"claim_key":"next"})
        next_info=json.loads(new["content"][0]["text"])
        assert next_info["lease_id"]!=info["lease_id"] and next_info["input_sha256"]==info["input_sha256"]
        visual_id=next_info["visuals"][0]["visual_id"]
        args={"job_id":job,"lease_id":info["lease_id"],"input_sha256":info["input_sha256"],
              "submit_key":"same","result":{"page":1,"items":[{"visual_id":visual_id,"status":"interpreted",
                                                                "description":"Controlled pixel observation","reason":""}]}}
        assert call(client,guy,"Submit",args)["isError"]
        args["lease_id"]=next_info["lease_id"]
        accepted=call(client,guy,"Submit",args)["structuredContent"]
        assert accepted["page"]==1 and not accepted["complete"]
        assert call(client,guy,"Submit",args)["structuredContent"]==accepted
        second=call(client,guy,"Claim",{"job_id":job,"claim_key":"second"})
        assert json.loads(second["content"][0]["text"])["page"]==2
        grant(client,"vision-host",source,allowed=False)
        assert call(client,guy,"Submit",args)["isError"]
        assert call(client,guy,"Claim",{"job_id":job,"claim_key":"second"})["isError"]


import pytest

@pytest.mark.parametrize(("protocol","publish_granted"), [
    (None,False), ("host-note-candidate-v2",True), (None,True),
])
@pytest.mark.parametrize("batch",[False,True])
def test_host_candidate_full_local_mcp(database,roots,protocol,publish_granted,batch):
    root,data=roots
    from noodlekb.notes import NoteService
    from noodlekb.access import OWNER as OWNER_ACTOR
    from test_section_generation import SectionModel
    def contents(result):
        assert not result.get("isError"),result
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])
    def candidate(c,h,operation,args):
        return rpc(c,h,"tools/call",{"name":"NoodleKB_HostCandidate"+operation,"arguments":args}).json()["result"]
    settings=Settings(database.url.render_as_string(hide_password=False),root,data,OWNER_KEY,
         mcp_host_vision_clients=frozenset({"host-h2","h1-only"}),mcp_host_candidate_clients=frozenset({"host-h2"}),
         mcp_host_publish_clients=frozenset({"host-h2"} if publish_granted else ()))
    with TestClient(create_app(settings)) as c:
        h=create_mcp_client(c,"host-h2")
        limited=create_mcp_client(c,"h1-only")
        source=source_pdf(c,roots)
        for n in ("host-h2","h1-only"): grant(c,n,source)
        ref=make_source_ref(*(source[k] for k in ("file_id","revision_id","view_id")),{"page":1})
        start=contents(call(c,h,"Start",{"source_ref":ref,"pages":[1,2] if batch else [1],"request_key":"h2"}))
        q={"evidence_job_id":start["job_id"],"request_key":"candidate-1",
           **({"protocol_version": protocol} if protocol is not None else {})}
        assert candidate(c,h,"Start",q)["isError"]
        seen=call(c,h,"ClaimBatch" if batch else "Claim",{"job_id":start["job_id"],"claim_key":"pixels"})
        payload=json.loads(seen["content"][0]["text"])
        steps=payload["pages"] if batch else [payload]
        i=None
        for step in reversed(steps):
            items=[{"visual_id":v["visual_id"],"status":"interpreted",
                   "description":"Controlled actual-page observation in local mechanism test.","reason":""}
                    for v in step["visuals"]]
            if step["page"]==1:
                i=items[0]
            contents(call(c,h,"Submit",{"job_id":start["job_id"],"lease_id":step["lease_id"],
                 "input_sha256":step["input_sha256"],"submit_key":f"visual-{step['page']}",
                 "result":{"page":step["page"],"items":items}}))
        assert i is not None
        assert candidate(c,limited,"Start",q)["isError"]
        assert candidate(c,h,"Start",q | {"protocol_version":"host-note-candidate-v1"})["isError"]
        started=contents(candidate(c,h,"Start",q))
        assert started["mode"] == "host-note-candidate-v2"
        job=started["job_id"]
        model=SectionModel()
        material=None
        draft_bodies=[]
        for n,phase in enumerate(["plan","draft","draft","review"]):
            step=contents(candidate(c,h,"Claim",{"job_id":job,"claim_key":f"claim-{n}"}))
            assert step["kind"]==phase
            if phase=="plan":
                material=step["input"]["material"]
                payload=model.plan(material,lambda:True)
                for index, section in enumerate(payload["sections"]):
                    section["goal"] = {"goal_id":f"goal-{index}","must_cover":[section["question"]],
                                       "required_figure_ids":[]}
            elif phase=="draft":
                payload=model.draft(step["input"]["task"],material,lambda:True)
                if publish_granted and n == 1:
                    vid = i["visual_id"]
                    assert vid in step["input"]["task"]["evidence_ids"]
                    payload["blocks"][0]["evidence_ids"] = list(dict.fromkeys(
                        [*payload["blocks"][0]["evidence_ids"],vid]))
                    payload["blocks"][0]["markdown"] += f"\n\n<!-- noodlekb-figure:page:{vid} -->\n"
                draft_bodies.append(payload)
            else:
                assert set(step["input"]) == {"plan","markdown","missing_drafts"}
                payload=model.review(material,draft_bodies,lambda:True)
            args={"job_id":job,"lease_id":step["lease_id"],"input_sha256":step["input_sha256"],
                  "submit_key":f"submit-{n}","result":payload}
            receipt=contents(candidate(c,h,"Submit",args))
            # Model the caller losing a committed response and reconnecting.
            # The recovered receipt is read through a fresh HTTP client.
            reconnect = TestClient(c.app)
            try:
                assert contents(candidate(reconnect,h,"Submit",args))==receipt
            finally:
                reconnect.close()
            stored = c.app.state.generation.jobs.get(job)["progress"]
            assert len(stored["candidate_receipts"]) == n + 1
        final=contents(candidate(c,h,"Claim",{"job_id":job,"claim_key":"finish"}))
        assert final["state"]=="candidate_ready" and not final["review_has_blockers"]
        assert final["candidate_sha256"]==receipt["candidate_sha256"]
        assert c.app.state.generation.jobs.next_job() is None
        assert not list(root.glob("notes/**/*.md"))
        path=f"/v1/note-generation/host/{job}"
        assert c.get(path+"/candidate",headers=OWNER).status_code == 404
        assert c.post(path+"/confirm",headers=OWNER,json={}).status_code == 404
        assert final["delivery_state"] == receipt["delivery_state"] == "text_ready"
        def owner_entry():
            response = c.get("/v1/workbench/host-activity", headers=OWNER)
            assert response.status_code == 200
            entries = {item["id"]: item for item in response.json()["items"]}
            assert any(item["kind"] == "vision" for item in entries.values())
            assert entries[job]["source"]["file_id"] == source["file_id"]
            return entries[job]
        assert owner_entry()["state"] == "candidate_ready"
        target="notes/mcp/host-h2/delivery.md"
        args={"job_id":job,"relative_path":target}
        if not publish_granted:
            assert candidate(c,h,"Prepare",args)["isError"]
        else:
            assert candidate(c,h,"Prepare",args|{"relative_path":"notes/unscoped.md"})["isError"]
            awaiting = contents(candidate(c,h,"Prepare",args))
            assert awaiting["save_state"] == "blocked" and awaiting["review_required"]
            assert awaiting["figure_count"] == 1 and "delivery_sha256" not in awaiting
            entry = owner_entry()
            assert (entry["state"], entry["target"], entry["figures"]) == ("review", target, 1)
            assert not (root/target).exists()
            review=c.get(path+"/figures",headers=OWNER).json()
            assert len(review["figures"]) == 1
            fig=review["figures"][0]["id"]
            pixels=c.get(path+"/figures/"+fig,headers=OWNER)
            assert hashlib.sha256(pixels.content).hexdigest()==review["figures"][0]["sha256"]
            assert c.get(path+"/figures/"+fig,headers=h).status_code==403
            audit={k:review[k] for k in ("prepared_sha256","review_sha256")}
            audit["verdicts"]=[{"id":fig,"accepted":True}]
            approved=c.post(path+"/figures/review",headers=OWNER,json=audit)
            assert approved.status_code==200,approved.text
            ready=approved.json()
            assert ready["save_state"]=="ready"
            assert "review_required" not in ready
            assert owner_entry()["state"] == "ready"
            request=args|{"delivery_sha256":ready["delivery_sha256"]}
            assert candidate(c,h,"Publish",request|{"delivery_sha256":"0"*64})["isError"]
            assert candidate(c,h,"Publish",request|{"relative_path":"notes/mcp/host-h2/other.md"})["isError"]
            c.app.state.mcp_host_publish_clients=frozenset()
            assert candidate(c,h,"Publish",request)["isError"]
            assert not (root/target).exists()
            c.app.state.mcp_host_publish_clients=frozenset({"host-h2"})
            saved=contents(candidate(c,h,"Publish",request))
            assert contents(candidate(c,h,"Publish",request))==saved
            assert saved["save_state"]=="saved"
            entry = owner_entry()
            assert entry["state"] == "saved"
            assert entry["saved_ref"] == {key: saved[key] for key in ("note_id", "revision_id")}
            assert contents(candidate(c,h,"Prepare",args))["save_state"]=="saved"
            from noodlekb.note_models import NoteOperation
            from test_note_generation import count
            assert count(database,NoteOperation)==1
            text=(root/target).read_text(encoding="utf-8")
            assert ".noodle-assets/" in text and "data:image/" not in text
            assert (root/target).exists()
            # The generating host's private receipt is not a read grant.
            # A fresh search-only client sees exactly the committed revision.
            observer = create_mcp_client(c, "fresh-search-client", allow_mcp_notes=True)
            reader = create_client(c, "fixed-reader")
            def find_note():
                response = rpc(c, observer, "tools/call", {"name": "NoodleKB_Search",
                               "arguments": {"query": "Setting", "target": "notes"}})
                return contents(response.json()["result"])["results"]
            assert find_note() == []
            assert candidate(c, observer, "Prepare", args)["isError"]
            grant(c, "fresh-search-client", source)
            [hit] = find_note()
            ref = contents(candidate(c, h, "Prepare", args))["saved_ref"]
            assert (hit["note_id"], hit["note_revision_id"]) == (ref["note_id"], ref["revision_id"])
            assert all(hit["source"][key] == source[key] for key in ("file_id", "revision_id", "view_id"))
            fixed_url = f'/v1/notes/{hit["note_id"]}?revision_id={hit["note_revision_id"]}'
            assert c.get(fixed_url, headers=reader).status_code == 404
            grant(c, "fixed-reader", source)
            assert c.get(fixed_url, headers=reader).json()["markdown"] == text
            grant(c, "fresh-search-client", source, allowed=False)
            assert find_note() == []
        grant(c,"host-h2",source,allowed=False)
        assert candidate(c,h,"Claim",{"job_id":job,"claim_key":"later"})["isError"]
        if publish_granted:
            assert candidate(c,h,"Publish",request)["isError"]


def test_host_candidate_can_pin_bounded_page_set(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from noodlekb.access import Actor
    from noodlekb.errors import KnowledgeError

    hits = []
    def fixed_material(app, actor, fixed):
        hits.append((actor.client_id, fixed["pages"]))
        return {"material_hash": "fixed"}

    def create(key, digest, inputs):
        assert inputs["material_hash"] == "fixed"
        return {"job_id": "job", "state": "QUEUED"}

    monkeypatch.setattr(generation_host_probe, "_material", fixed_material)
    monkeypatch.setattr(generation_host_probe, "parse_source_ref",
                        lambda ref: {"file_id": "f", "revision_id": "r", "view_id": "v", "page": 1})
    state = SimpleNamespace(mcp_host_vision_clients={"probe", "candidate"},
                            mcp_host_candidate_clients={"candidate"},
                            generation=SimpleNamespace(jobs=SimpleNamespace(create=create)))
    app = SimpleNamespace(state=state)
    def try_start(actor, pages):
        return generation_host_probe.start(app, Actor(client_id=actor), "fixed-ref", pages, "key")

    with pytest.raises(KnowledgeError) as probe_range:
        try_start("probe", [1, 2, 3])
    assert probe_range.value.code == "HOST_PROBE_RANGE_INVALID"
    with pytest.raises(KnowledgeError) as candidate_range:
        try_start("candidate", list(range(1, 26)))
    assert candidate_range.value.code == "HOST_PROBE_RANGE_INVALID"
    with pytest.raises(KnowledgeError) as duplicate:
        try_start("candidate", [1, 2, 2])
    assert duplicate.value.code == "HOST_PROBE_RANGE_INVALID"
    with pytest.raises(KnowledgeError) as not_allowed:
        try_start("generic", [1])
    assert not_allowed.value.code == "HOST_GENERATION_NOT_ALLOWED"
    assert hits == []
    assert try_start("probe", [2, 1])["job_id"] == "job"
    assert try_start("candidate", list(range(24, 0, -1)))["job_id"] == "job"
    assert hits == [("probe", [1, 2]), ("candidate", list(range(1, 25)))]


def test_host_batch_partial_replay_expiry_permission_and_hash(database,roots,monkeypatch):
    root,data=roots
    settings=Settings(database.url.render_as_string(hide_password=False),root,data,OWNER_KEY,
                      mcp_host_vision_clients=frozenset({"host-batch","other-host"}))
    tick=[100.0]
    monkeypatch.setattr(generation_host_probe,"time",type("Clock",(),{"time":lambda:tick[0]}))
    def result(reply):
        assert not reply.get("isError"),reply
        return json.loads(reply["content"][0]["text"])
    with TestClient(create_app(settings)) as c:
        source=source_pdf(c,roots)
        h=create_mcp_client(c,"host-batch")
        other=create_mcp_client(c,"other-host")
        for name in ("host-batch","other-host"): grant(c,name,source)
        ref=make_source_ref(*(source[k] for k in ("file_id","revision_id","view_id")),{"page":1})
        jid=result(call(c,h,"Start",{"source_ref":ref,"pages":[1,2],"request_key":"batch"}))["job_id"]
        req={"job_id":jid,"claim_key":"first","max_pages":2}
        assert call(c,other,"ClaimBatch",req)["isError"]
        assert call(c,h,"ClaimBatch",req|{"max_pages":5})["isError"]
        full=call(c,h,"ClaimBatch",req)
        items=result(full)["pages"]
        assert [v["page"] for v in items]==[1,2]
        for item in items:
            block=full["content"][item["content_index"]]
            assert block["type"]=="image"
            assert hashlib.sha256(base64.b64decode(block["data"],validate=True)).hexdigest()==item["image_sha256"]
        assert result(call(c,h,"ClaimBatch",req|{"claim_key":"different"}))["state"]=="leased"
        assert result(call(c,h,"Claim",{"job_id":jid,"claim_key":"old"}))["state"]=="leased"
        assert call(c,h,"ClaimBatch",req|{"max_pages":3})["isError"]
        assert result(call(c,h,"ClaimBatch",req))["pages"]==items

        def submitted(item,key):
            return {"job_id":jid,"lease_id":item["lease_id"],"input_sha256":item["input_sha256"],
               "submit_key":key,"result":{"page":item["page"],"items":[
                  {"visual_id":v["visual_id"],"status":"interpreted","description":"Local checked observation","reason":""}
                  for v in item["visuals"]]}}
        second=submitted(items[1],"submit2")
        assert call(c,h,"Submit",second|{"input_sha256":items[0]["input_sha256"]})["isError"]
        receipt=result(call(c,h,"Submit",second))
        assert receipt["page"]==2 and not receipt["complete"]
        reconnect=TestClient(c.app)
        try:
            assert result(call(reconnect,h,"Submit",second))==receipt
            resent=result(call(reconnect,h,"ClaimBatch",req))["pages"]
            assert len(resent)==1 and resent[0]["lease_id"]==items[0]["lease_id"]
            tick[0]+=generation_host_probe.LEASE_SECONDS+1
            new=result(call(reconnect,h,"ClaimBatch",req|{"claim_key":"renew"}))["pages"]
            assert len(new)==1 and new[0]["page"]==1
            assert new[0]["lease_id"]!=items[0]["lease_id"]
            assert new[0]["input_sha256"]==items[0]["input_sha256"]
            assert call(reconnect,h,"Submit",submitted(items[0],"old-expired"))["isError"]
            first=submitted(new[0],"submit1")
            grant(c,"host-batch",source,allowed=False)
            assert call(reconnect,h,"ClaimBatch",req)["isError"]
            assert call(reconnect,h,"Submit",first)["isError"]
            grant(c,"host-batch",source)
            assert result(call(reconnect,h,"Submit",first))["complete"]
            assert result(call(reconnect,h,"ClaimBatch",req))=={"state":"complete","receipt_count":2}
        finally:
            reconnect.close()


def test_host_p0_table_screening_and_closeout_delivery_parity(database, roots):
    from PIL import Image
    from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
    from noodlekb.generation_models import GenerationJob
    from noodlekb.generation_reading_export import CLEAN_READER_POLICY
    from sqlalchemy.orm import Session as SqlSession
    from test_pdf_ingest import FakeParser, complete

    root, data = roots
    Image.new("RGB", (200, 200), "white").save(
        root / "p0_tables.pdf", save_all=True, append_images=[Image.new("RGB", (200, 200), "white")]
    )

    class TableAndImageParser(FakeParser):
        def download(self, url, page_count, policy):
            assert page_count == 2
            return {
                "page_count": 2,
                "title": "Table Screening Sample",
                "headings": [],
                "blocks": [
                    {"block_id": "p1-b1", "page": 1, "type": "text", "text": "Page 1 prose describing the figure."},
                    {"block_id": "p2-b1", "page": 2, "type": "text", "text": "Page 2 prose introducing Table 1."},
                    {"block_id": "p2-b2", "page": 2, "type": "table",
                     "text": "<table><tr><th>Model</th><th>BLEU</th></tr><tr><td>Base</td><td>27.3</td></tr></table>"},
                ],
                "visuals": [
                    {"visual_id": "p1-v1", "page": 1, "type": "image", "caption": "Figure 1: Model overview", "bbox_candidate": [100, 100, 500, 500]},
                    {"visual_id": "p2-v1", "page": 2, "type": "table", "caption": "Table 1: BLEU scores", "bbox_candidate": [100, 100, 500, 500]},
                ],
            }

    settings = Settings(
        database.url.render_as_string(hide_password=False),
        root,
        data,
        OWNER_KEY,
        mcp_host_vision_clients=frozenset({"host-p0"}),
        mcp_host_candidate_clients=frozenset({"host-p0"}),
        mcp_host_publish_clients=frozenset({"host-p0"}),
    )

    def unwrap(res):
        assert not res.get("isError"), res
        return res.get("structuredContent") or json.loads(res["content"][0]["text"])

    with TestClient(create_app(settings)) as c:
        h = create_mcp_client(c, "host-p0")
        source = complete(c.app.state.service, TableAndImageParser(), c.app.state.service.sync_pdf("p0_tables.pdf", allow_cloud=True)["job_id"])
        grant(c, "host-p0", source)
        ref = make_source_ref(*(source[k] for k in ("file_id", "revision_id", "view_id")), {"page": 1})

        # P0-2: Page 2 (complete single-table HTML) is screened locally; host only reads Page 1 PNG!
        started = unwrap(call(c, h, "Start", {"source_ref": ref, "pages": [1, 2], "request_key": "p0-vis"}))
        assert started["screened_pages"] == [2]
        assert started["active_pages"] == [1]

        claimed = call(c, h, "Claim", {"job_id": started["job_id"], "claim_key": "claim-p1"})
        payload = json.loads(claimed["content"][0]["text"])
        assert payload["page"] == 1
        items = [{"visual_id": v["visual_id"], "status": "interpreted", "description": "Figure 1 architecture.", "reason": ""}
                 for v in payload["visuals"]]
        receipt = unwrap(call(c, h, "Submit", {
            "job_id": started["job_id"], "lease_id": payload["lease_id"],
            "input_sha256": payload["input_sha256"], "submit_key": "sub-p1",
            "result": {"page": 1, "items": items},
        }))
        assert receipt["complete"] is True

        # Candidate start accepts accepted={1} ∪ screened={2} and STILL keeps Table 1 visual in material!
        cand_start = unwrap(rpc(c, h, "tools/call", {"name": "NoodleKB_HostCandidateStart", "arguments": {
            "evidence_job_id": started["job_id"], "request_key": "p0-cand",
            "protocol_version": "host-note-candidate-v2", "document_kind": "paper",
        }}).json()["result"])
        plan_step = unwrap(rpc(c, h, "tools/call", {"name": "NoodleKB_HostCandidateClaim", "arguments": {
            "job_id": cand_start["job_id"], "claim_key": "c-plan",
        }}).json()["result"])
        assert plan_step["kind"] == "plan"
        visual_ids = {v["visual_id"] for v in plan_step["input"]["material"]["visuals"]}
        assert "p2-v1" in visual_ids  # Screened table visual is preserved for final note placement!

        # P0-1: Frozen delivery_policy and reader_policy stored on the H2 v4 job.
        with SqlSession(c.app.state.service.engine) as se:
            row = se.get(GenerationJob, cand_start["job_id"])
            assert row.input["delivery_policy"] == CLOSEOUT_DELIVERY_POLICY
            assert row.input["reader_policy"] == CLEAN_READER_POLICY


def test_host_vision_auto_select_four_branches(database, roots, monkeypatch):
    from types import SimpleNamespace
    from PIL import Image
    import pytest
    from noodlekb.access import Actor
    from noodlekb.errors import KnowledgeError
    from test_pdf_ingest import FakeParser, complete

    root, data = roots
    Image.new("RGB", (200, 200), "white").save(root / "text_only.pdf")
    Image.new("RGB", (200, 200), "white").save(root / "table_only.pdf")

    class TextOnlyParser(FakeParser):
        def download(self, url, page_count, policy):
            return {
                "page_count": 1, "title": "Pure Text Lecture", "headings": [],
                "blocks": [{"block_id": "p1-b1", "page": 1, "type": "text", "text": "Pure text content without figures."}],
                "visuals": [],
            }

    class TableOnlyParser(FakeParser):
        def download(self, url, page_count, policy):
            return {
                "page_count": 1, "title": "Pure Table Lecture", "headings": [],
                "blocks": [
                    {"block_id": "p1-b1", "page": 1, "type": "text", "text": "Table summary."},
                    {"block_id": "p1-b2", "page": 1, "type": "table",
                     "text": "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"},
                ],
                "visuals": [{"visual_id": "p1-v1", "page": 1, "type": "table", "caption": "Table 1", "bbox_candidate": [10, 10, 500, 500]}],
            }

    settings = Settings(
        database.url.render_as_string(hide_password=False), root, data, OWNER_KEY,
        mcp_host_vision_clients=frozenset({"host-auto", "probe-only"}),
        mcp_host_candidate_clients=frozenset({"host-auto"}),
    )

    def unwrap(res):
        assert not res.get("isError"), res
        return res.get("structuredContent") or json.loads(res["content"][0]["text"])

    with TestClient(create_app(settings)) as c:
        h = create_mcp_client(c, "host-auto")
        probe = create_mcp_client(c, "probe-only")

        # Branch 1: Confirmed 0-figure text-only PDF -> 0 image reads, immediate COMPLETED, enters v2 candidate!
        s_txt = complete(c.app.state.service, TextOnlyParser(), c.app.state.service.sync_pdf("text_only.pdf", allow_cloud=True)["job_id"])
        grant(c, "host-auto", s_txt)
        grant(c, "probe-only", s_txt)
        ref_txt = make_source_ref(*(s_txt[k] for k in ("file_id", "revision_id", "view_id")), {"page": 1})
        # H1 probe-only client cannot omit pages
        assert call(c, probe, "Start", {"source_ref": ref_txt, "request_key": "probe-no-pages"})["isError"]
        v_txt = unwrap(call(c, h, "Start", {"source_ref": ref_txt, "request_key": "auto-txt"}))
        assert v_txt["state"] == "COMPLETED" and v_txt["active_pages"] == []
        c_txt = unwrap(rpc(c, h, "tools/call", {"name": "NoodleKB_HostCandidateStart", "arguments": {
            "evidence_job_id": v_txt["job_id"], "request_key": "cand-txt",
            "protocol_version": "host-note-candidate-v2", "document_kind": "lecture",
        }}).json()["result"])
        assert c_txt["state"] == "QUEUED"

        # Branch 2: All-pure-table PDF -> 0 image reads, screened_pages=[1], table visual preserved!
        s_tbl = complete(c.app.state.service, TableOnlyParser(), c.app.state.service.sync_pdf("table_only.pdf", allow_cloud=True)["job_id"])
        grant(c, "host-auto", s_tbl)
        ref_tbl = make_source_ref(*(s_tbl[k] for k in ("file_id", "revision_id", "view_id")), {"page": 1})
        v_tbl = unwrap(call(c, h, "Start", {"source_ref": ref_tbl, "request_key": "auto-tbl"}))
        assert v_tbl["state"] == "COMPLETED" and v_tbl["active_pages"] == [] and v_tbl["screened_pages"] == [1]
        c_tbl = unwrap(rpc(c, h, "tools/call", {"name": "NoodleKB_HostCandidateStart", "arguments": {
            "evidence_job_id": v_tbl["job_id"], "request_key": "cand-tbl",
            "protocol_version": "host-note-candidate-v2", "document_kind": "paper",
        }}).json()["result"])
        plan_tbl = unwrap(rpc(c, h, "tools/call", {"name": "NoodleKB_HostCandidateClaim", "arguments": {
            "job_id": c_tbl["job_id"], "claim_key": "claim-tbl",
        }}).json()["result"])
        assert any(v["visual_id"] == "p1-v1" for v in plan_tbl["input"]["material"]["visuals"])

        # Branch 3: Unknown visual inventory -> explicitly rejected with GENERATION_VISUAL_INVENTORY_UNKNOWN!
        Image.new("RGB", (200, 200), "white").save(root / "unknown_inv.pdf")
        class UnknownInventoryParser(FakeParser):
            def download(self, url, page_count, policy):
                return {
                    "page_count": 1, "title": "Legacy Unknown Inventory", "headings": [],
                    "blocks": [{"block_id": "p1-b1", "page": 1, "type": "text", "text": "Legacy parse without visual inventory."}],
                }
        s_unk = complete(c.app.state.service, UnknownInventoryParser(), c.app.state.service.sync_pdf("unknown_inv.pdf", allow_cloud=True)["job_id"])
        grant(c, "host-auto", s_unk)
        ref_unk = make_source_ref(*(s_unk[k] for k in ("file_id", "revision_id", "view_id")), {"page": 1})
        err_unk = call(c, h, "Start", {"source_ref": ref_unk, "request_key": "auto-unk"})
        assert err_unk["isError"] and "GENERATION_VISUAL_INVENTORY_UNKNOWN" in err_unk["content"][0]["text"]

    # Branch 4: >24 registered visual pages -> rejected with exact count (never silently truncated!)
    monkeypatch.setattr(generation_host_probe, "parse_source_ref",
                        lambda r: {"file_id": "f", "revision_id": "r", "view_id": "v", "page": 1})
    monkeypatch.setattr(generation_host_probe, "_material", lambda a, act, fx: {
        "material_hash": "m",
        "visuals": [{"visual_id": f"p{i}-v1", "page": i, "type": "image"} for i in range(1, 26)],
        "units": [],
    })
    fake_app = SimpleNamespace(state=SimpleNamespace(
        mcp_host_vision_clients={"host-auto"}, mcp_host_candidate_clients={"host-auto"},
    ))
    with pytest.raises(KnowledgeError) as exc:
        generation_host_probe.start(fake_app, Actor(client_id="host-auto"), "ref", None, "over-24")
    assert exc.value.code == "HOST_PROBE_RANGE_INVALID" and "25" in exc.value.message
