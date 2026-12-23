"""Phase C internal integration: a reviewed candidate enters real G3-A."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from noodlekb import answers
from noodlekb.api import create_app
from noodlekb.generation_figure_delivery import relative_image
from noodlekb.jobs.note_generation import NoteGenerationWorker
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.settings import Settings
from test_generation_visual_flow import VisualParser
from test_note_generation import count
from test_pdf_ingest import FIXTURES, complete
from test_read_access import OWNER, OWNER_KEY
from test_section_best_effort_flow import LocalVision
from test_generation_figure_delivery import png


@pytest.mark.parametrize("mutate_image",[False,True])
def test_internal_figures_flow_uses_real_g3a_snapshot_and_hash(database,roots,monkeypatch,mutate_image):
    root,data=roots
    calls=[]
    class Provider:
        parallel_safe = False
        def __init__(self,config): self.config=config
        def close(self): pass
        def generate(self,messages,before_send):
            assert before_send()
            item=json.loads(messages[-1]["content"]); op=item["operation"]; msg=item["inputs"]
            calls.append(op)
            if op=="plan":
                figure=msg["available_figure_ids"][0]["id"]
                result={"version":"atomic-section-outline-v1","title":"Approved study note","atomics":[{
                    "title":"Read the figure","question":"What changes?","start_anchor":msg["page_cards"][0]["anchor"],
                    "goal":{"goal_id":"first","must_cover":["Explain the source figure"],"required_figure_ids":[figure]}}]}
            elif op=="draft":
                task=msg["task"]; figure=task["goal"]["required_figure_ids"][0]
                result={"atom_key":task["atom_key"],"title":task["title"],"gaps":[],"blocks":[{
                    "block_key":task["block_keys"][0],"markdown":"Compare the visible source examples.\n\n"
                        +f"<!-- noodlekb-figure:page:{figure} -->\n",
                    "evidence_ids":list(dict.fromkeys([*task["primary_unit_ids"],figure]))}]}
            else:
                assert op=="review_candidate"
                result={"passed":True,"issues":[],"checked_atom_keys":[
                    msg["plan"]["sections"][0]["tasks"][0]["atom_key"]]}
            return SimpleNamespace(payload=result,usage={"total_tokens":10},elapsed_seconds=0,model="local-fixture")
    monkeypatch.setattr(answers,"AnswerClient",Provider)
    monkeypatch.setattr("noodlekb.api.VisionClient",lambda config:LocalVision())
    monkeypatch.setattr(NoteGenerationWorker,"start",lambda worker:None)
    config=Settings(database.url.render_as_string(hide_password=False),root,data,OWNER_KEY,
        answer_api_key="fixture",answer_base_url="https://model.invalid",answer_model="local",
        answer_allow_generation_cloud=True,vision_api_key="fixture",vision_base_url="https://vision.invalid",
        vision_model="local-vision",vision_allow_cloud=True)
    with TestClient(create_app(config)) as client:
        g=client.app.state.generation
        (root/"fixture.pdf").write_bytes((FIXTURES/"source/reading-guide.pdf").read_bytes())
        src=complete(g.service,VisualParser(),g.service.sync_pdf("fixture.pdf",allow_cloud=True)["job_id"])
        queue=client.post("/v1/note-generation",headers=OWNER,json={
            "source_file_id":src["file_id"],"relative_path":"notes/verified.md","idempotency_key":"c-int",
            "allow_visual_cloud":True})
        assert queue.status_code==202,queue.text
        jid=queue.json()["job_id"]
        first=g.run(jid)
        assert first["error_code"]=="FIGURE_REVIEW_REQUIRED",first
        assert not (root/"notes/verified.md").exists()
        path=f"/v1/note-generation/{jid}/figures"
        inspect=client.get(path,headers=OWNER).json()
        assert len(inspect["figures"])==1,inspect
        row=inspect["figures"][0]
        image=client.get(path+"/"+row["id"],headers=OWNER)
        assert sha256(image.content).hexdigest()==row["sha256"]
        audit={k:inspect[k] for k in ("prepared_sha256","review_sha256")}
        audit["verdicts"]=[{"id":row["id"],"accepted":True}]
        if not mutate_image:
            updated=client.post(path+"/reconcile",headers=OWNER,json={
                "review_sha256":audit["review_sha256"],"figures":[{
                    "id":row["id"],"page":row["page"],"anchor_sha256":row["anchor_sha256"],
                    "alt":"Reviewed crop", "box":[0.1,0.1,0.9,0.9]}]})
            assert updated.status_code==200,updated.text
            assert client.post(path+"/review",headers=OWNER,json=audit).status_code==409
            audit.update({k:updated.json()[k] for k in ("prepared_sha256","review_sha256")})
        response=client.post(path+"/review",headers=OWNER,json=audit)
        assert response.status_code==200,response.text
        delivery=g.get_job(jid)["progress"]["managed_delivery"]
        asset=delivery["figures"][0]["asset"]
        if mutate_image:
            from noodlekb import generation
            original=generation.stage_managed_assets
            def corrupt(service,plan):
                original(service,plan)
                (root/"notes"/relative_image(asset,delivery_id=jid)).write_bytes(png("orange"))
            monkeypatch.setattr(generation,"stage_managed_assets",corrupt)
        snapshot=list(calls)
        done=g.run(jid)
        assert calls==snapshot
        if mutate_image:
            assert done["error_code"]=="FIGURE_ASSET_CHANGED"
            assert count(database,NoteOperation)==0
            assert not (root/"notes/verified.md").exists()
        else:
            assert done["state"]=="COMPLETED",done
            assert count(database,NoteOperation)==count(database,NoteRevision)==1
            note=(root/"notes/verified.md").read_text(encoding="utf-8")
            assert "data:image/" not in note and relative_image(asset,delivery_id=jid) in note
            assert sha256((root/"notes"/relative_image(asset,delivery_id=jid)).read_bytes()).hexdigest()==asset["sha256"]
            assert g.run(jid)["result"]==done["result"]
