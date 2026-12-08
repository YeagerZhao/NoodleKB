"""Fixed C1 resources under actor grants, without a real parsing/model call."""
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from noodlekb.generation_figure_delivery import crop_original
from noodlekb.workbench_reading import byte_range
from test_generation_api import source_pdf
from test_read_access import OWNER_KEY, app_for, create_client, grant
from test_workbench_session import ORIGIN, login


@pytest.mark.parametrize(("header","expected"), [
    ("bytes=0-12",(0,12)), ("bytes=3-",(3,19)), ("bytes=-3",(17,19)),
    ("bytes=3-400",(3,19)), ("bytes=20-",None), ("bytes=8-6",None),
    ("bytes=-0",None), ("bytes=0-5,8-10",None), ("items=0-5",None),
])
def test_single_byte_range(header,expected):
    assert byte_range(header,20) == expected


def test_fixed_pdf_and_managed_asset_permissions(database, roots):
    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        source = source_pdf(client, roots)
        service = client.app.state.service
        raw = (roots[0] / "lecture.pdf").read_bytes()
        pix = crop_original(raw, 1)
        digest = sha256(pix).hexdigest()
        link = f".noodle-assets/a-delivery/{digest}.png"
        image_path = roots[0] / "notes" / link
        image_path.parent.mkdir(parents=True)
        image_path.write_bytes(pix)
        file_id, rev, view = (source[k] for k in ("file_id","revision_id","view_id"))
        doc = client.app.state.notes.create_note(idempotency_key="fixed-assets", title="Saved fixture",
            relative_path="notes/checked.md", markdown=f"# Reading\n\n![Actual crop]({link})\n",
            source_file_id=file_id, source_revision_id=rev, source_view_id=view,
            source_scope={"page_start":1,"page_end":1})
        fenced = client.app.state.notes.create_note(idempotency_key="fenced", title="Not an image",
            relative_path="notes/literal.md", markdown=f"# Example\n\n```md\n![Not a real link]({link})\n```\n",
            source_file_id=file_id, source_revision_id=rev, source_view_id=view,
            source_scope={"page_start":1,"page_end":1})
        pdf = f"/v1/workbench/sources/{file_id}/pdf-bytes"
        inventory = f"/v1/workbench/sources/{file_id}/notes"
        image = "/v1/workbench/notes/{note_id}/revisions/{revision_id}/image"
        args = dict(revision_id=rev, view_id=view)
        assert client.get(pdf, params=args).status_code == 401
        assert client.get(image.format(**doc), params={"asset":link}).status_code == 401
        actor = create_client(client,"c1-reader")
        login(client, actor["Authorization"][7:])
        assert client.get(pdf, params=args).status_code == 404
        grant(client, "c1-reader", source)
        assert client.get(pdf, params=args | {"view_id":"foreign"}).status_code == 404
        first = client.get(pdf, params=args)
        assert first.status_code == 200 and first.content == raw
        assert first.headers["content-type"] == "application/vnd.noodlekb.pdf-bytes"
        assert "content-disposition" not in first.headers
        partial = client.get(pdf, params=args, headers={"Range":"bytes=5-39"})
        assert partial.status_code == 206 and partial.content == raw[5:40]
        assert partial.headers["content-range"] == f"bytes 5-39/{len(raw)}"
        assert partial.headers["cache-control"] == "private, no-store"
        assert client.get(pdf,params=args,headers={"Range":f"bytes={len(raw)}-"}).status_code == 416
        assert client.get(pdf,params=args,headers={"Range":"bytes=0-8","If-Range":'"mismatch"'}).content == raw
        assert client.get(image.format(**doc),params={"asset":link}).content == pix
        assert client.get(image.format(**fenced),params={"asset":link}).status_code == 404
        assert client.get(image.format(**doc),params={"asset":"../../lecture.pdf"}).status_code == 404
        assert {row["note_id"] for row in client.get(inventory,params=args).json()} == {doc["note_id"],fenced["note_id"]}
        (roots[0] / "lecture.pdf").write_bytes(raw + b"\n% second revision\n")
        newer = service.sync_pdf("lecture.pdf", allow_cloud=False)
        assert newer["revision_id"] != rev
        assert client.get(pdf,params=args,headers={"Range":"bytes=0-11"}).content == raw[:12]
        grant(client,"c1-reader",source,allowed=False)
        assert client.get(pdf,params=args,headers={"Range":"bytes=0-11"}).status_code == 404
        assert client.get(image.format(**doc),params={"asset":link}).status_code == 404
        login(client,OWNER_KEY)
        assert client.get(pdf,params=args).content == raw


def test_workbench_note_history_and_protected_browser_edit(database, roots):
    import os
    from test_note_api import create_note, markdown_source, note_body
    from test_workbench_session import OTHER, SAME

    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        source = markdown_source(client, roots)
        body = note_body(source)
        first = create_note(client, body)
        note = f'/v1/notes/{first["note_id"]}'
        history = f'/v1/workbench/notes/{first["note_id"]}/history'
        fixed = {"revision_id":source["revision_id"], "view_id":source["view_id"]}
        reader = create_client(client, "c2-history-reader")
        login(client, reader["Authorization"][7:])
        assert client.get(history, params=fixed).status_code == 404
        grant(client, "c2-history-reader", source)
        assert client.get(history, params=fixed).json()[0]["revision_id"] == first["revision_id"]
        assert client.get("/v1/workbench/capabilities").json() == {"edit_saved_note":False}

        edit = body | {"idempotency_key":"c2-edit", "base_revision_id":first["revision_id"],
                       "markdown":"# Revised\n\nNew paragraph.\n"}
        assert client.put(note, headers=SAME, json=edit).status_code == 403
        login(client, OWNER_KEY)
        assert client.put(note, headers=OTHER, json=edit).status_code == 403
        assert client.get(history, params=fixed | {"view_id":"other"}).status_code == 404
        assert client.get("/v1/workbench/capabilities").json() == {"edit_saved_note":os.name == "nt"}
        result = client.put(note, headers=SAME, json=edit)
        if os.name != "nt":
            assert result.status_code == 409 and result.json()["code"] == "NOTE_EDIT_UNSUPPORTED"
            assert client.get(note).json()["revision_id"] == first["revision_id"]
            return
        assert result.status_code == 200, result.text
        newest = result.json()["revision_id"]
        assert [entry["revision_id"] for entry in client.get(history, params=fixed).json()] == [newest, first["revision_id"]]
        assert client.get(note, params={"revision_id":first["revision_id"]}).json()["markdown"] == body["markdown"]
        assert client.get(note).json()["markdown"] == edit["markdown"]
        assert client.put(note, headers=SAME, json=edit | {"idempotency_key":"stale"}).status_code == 409
