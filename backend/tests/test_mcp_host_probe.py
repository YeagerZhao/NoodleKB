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
from test_read_access import OWNER, OWNER_KEY, create_client, grant, rpc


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
        guy=create_client(client,"vision-host")
        other=create_client(client,"other-host")
        reader=create_client(client,"generic-read")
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
    ("host-note-candidate-v1",False), ("host-note-candidate-v2",False), ("host-note-candidate-v2",True),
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
        h=create_client(c,"host-h2")
        limited=create_client(c,"h1-only")
        source=source_pdf(c,roots)
        for n in ("host-h2","h1-only"): grant(c,n,source)
        ref=make_source_ref(*(source[k] for k in ("file_id","revision_id","view_id")),{"page":1})
        start=contents(call(c,h,"Start",{"source_ref":ref,"pages":[1,2] if batch else [1],"request_key":"h2"}))
        q={"evidence_job_id":start["job_id"],"request_key":"candidate-1",
           **({"protocol_version": protocol} if protocol.endswith("v2") else {})}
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
        job=contents(candidate(c,h,"Start",q))["job_id"]
        model=SectionModel()
        material=None
        draft_bodies=[]
        for n,phase in enumerate(["plan","draft","draft","review"]):
            step=contents(candidate(c,h,"Claim",{"job_id":job,"claim_key":f"claim-{n}"}))
            assert step["kind"]==phase
            if phase=="plan":
                material=step["input"]["material"]
                payload=model.plan(material,lambda:True)
                if protocol.endswith("v2"):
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
                if protocol.endswith("v2"):
                    assert set(step["input"]) == {"plan","markdown","missing_drafts"}
                else:
                    assert step["input"]["candidate_sha256"]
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
        assert c.get(path+"/candidate",headers=h).status_code==403
        if protocol.endswith("v2"):
            assert final["delivery_state"] == receipt["delivery_state"] == "text_ready"
            target="notes/mcp/host-h2/delivery.md"
            args={"job_id":job,"relative_path":target}
            if not publish_granted:
                assert candidate(c,h,"Prepare",args)["isError"]
            else:
                assert candidate(c,h,"Prepare",args|{"relative_path":"notes/unscoped.md"})["isError"]
                assert contents(candidate(c,h,"Prepare",args))["save_state"] == "blocked"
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
                assert contents(candidate(c,h,"Prepare",args))["save_state"]=="saved"
                from noodlekb.note_models import NoteOperation
                from test_note_generation import count
                assert count(database,NoteOperation)==1
                text=(root/target).read_text(encoding="utf-8")
                assert ".noodle-assets/" in text and "data:image/" not in text
                assert (root/target).exists()
            grant(c,"host-h2",source,allowed=False)
            assert candidate(c,h,"Claim",{"job_id":job,"claim_key":"later"})["isError"]
            if publish_granted:
                assert candidate(c,h,"Publish",request)["isError"]
            return
        owner_preview=c.get(path+"/candidate",headers=OWNER)
        assert owner_preview.status_code==200,owner_preview.text
        markdown = owner_preview.json()["markdown"]
        assert "noodlekb-block" not in markdown
        assert hashlib.sha256(markdown.encode("utf8")).hexdigest() == final["candidate_sha256"]
        raw_digest = c.app.state.generation.jobs.get(job)["progress"]["candidate_progress"]["reviewed_markdown_sha256"]
        assert raw_digest != final["candidate_sha256"]
        payload={"candidate_sha256":final["candidate_sha256"],"relative_path":"notes/host-h2.md",
                 "idempotency_key":"testing-host-owner-approval"}
        assert c.post(path+"/confirm",headers=h,json=payload).status_code==403
        assert c.post(path+"/confirm",headers=OWNER,json=payload|{"candidate_sha256":raw_digest}).status_code==409
        approved=c.post(path+"/confirm",headers=OWNER,json=payload)
        assert approved.status_code==200,approved.text
        assert c.post(path+"/confirm",headers=OWNER,json=payload).json()==approved.json()
        assert c.post(path+"/confirm",headers=OWNER,json=payload|{"relative_path":"notes/other.md"}).status_code==409
        assert (root/"notes/host-h2.md").read_text(encoding="utf8")==owner_preview.json()["markdown"]
        grant(c,"host-h2",source,allowed=False)
        assert c.post(path+"/confirm",headers=OWNER,json=payload).status_code==404
        assert candidate(c,h,"Claim",{"job_id":job,"claim_key":"later"})["isError"]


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
        h=create_client(c,"host-batch")
        other=create_client(c,"other-host")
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
