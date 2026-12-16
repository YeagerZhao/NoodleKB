import json
import os

from test_read_access import OWNER
from test_autonomous_organization import invoke, planner
from test_workbench_organization import PLANS, PREVIEW, identifier, library, windows


def preview(client):
    return client.post(PREVIEW, headers=OWNER, json={"request_id": identifier()})


def test_skill_is_trusted_bounded_and_pinned(library):
    client, root, write = library
    source = write("讲义-数分.md")
    skill = client.app.state.service.data_root / "skills" / "organization.json"
    skill.parent.mkdir()
    rules = dict(version=3, rules=[dict(id="math", name_prefix="讲义-", destination="sources/courses")])
    (root / "00_inbox/organization.json").write_text(json.dumps(rules))
    assert preview(client).json()["items"][0]["status"] == "clarify"
    skill.write_text(json.dumps(rules))
    plan = preview(client).json()
    assert plan["skill_version"] == 3 and plan["items"][0]["rule_id"] == "math"
    skill.write_text(json.dumps(rules | {"classification_goal": "new"}))
    resp = client.post(PLANS + plan["plan_id"] + "/execute", headers=OWNER, json={"file_ids":[source["file_id"]]})
    assert resp.status_code == 409 and (root / "00_inbox/讲义-数分.md").exists()
    for invalid in (rules | {"script": "forbidden"}, dict(version=1, rules=[dict(
                    id="outside", name_prefix="a", destination="../data")])):
        skill.write_text(json.dumps(invalid))
        assert preview(client).status_code == 422
    os.link(skill, root / "00_inbox/other.json")
    skill.write_text(json.dumps(rules))
    assert preview(client).status_code == 422


@windows
def test_manual_rename_pinned_in_plan_no_overwrite_and_same_identity(library):
    client, root, write = library
    source = write("Lecture 1.md")
    old = root / "00_inbox/Lecture 1.md"
    before = old.read_bytes()
    plan = preview(client).json()
    url = PLANS + plan["plan_id"] + "/assign"
    def propose(name):
        return client.post(url, headers=OWNER, json=dict(request_id=identifier(), file_id=source["file_id"],
                                                          destination="sources/courses", filename=name))
    (root / "sources/courses/busy.md").write_bytes(b"keep")
    for unsafe in ("../new.md", "other/child.md", "con.md", ".hidden.md", "a.pdf", "busy.md", "SKILL.md"):
        assert propose(unsafe).status_code == 409
    child = propose("数分第一讲.md").json()
    assert child["manual"] and child["items"][0]["to_path"] == "sources/courses/数分第一讲.md"
    assert old.read_bytes() == before
    action = PLANS + child["plan_id"] + "/execute"
    payload = {"file_ids": [source["file_id"]]}
    assert client.post(PLANS + plan["plan_id"] + "/execute", headers=OWNER, json=payload).status_code == 409
    assert old.read_bytes() == before
    assert client.post(action, headers=OWNER, json=payload | {"filename": "other.md"}).status_code == 422
    first = client.post(action, headers=OWNER, json=payload).json()["items"][0]["operation"]
    assert first["state"] == "COMPLETED" and not old.exists()
    assert client.post(action, headers=OWNER, json=payload).json()["items"][0]["operation"] == first
    assert (root / "sources/courses/数分第一讲.md").read_bytes() == before
    assert (root / "sources/courses/busy.md").read_bytes() == b"keep"
    [row] = client.app.state.service.list_files()
    assert row["file_id"] == source["file_id"] and row["observed_revision_id"] == source["revision_id"]
    skill = client.app.state.service.data_root / "skills" / "organization.json"
    skill.parent.mkdir()
    skill.write_text("{broken")
    assert client.post(action, headers=OWNER, json=payload).json()["items"][0]["operation"] == first


def test_skill_guides_autonomous_classification_without_forcing_prefix(planner):
    client, root, put, model = planner
    put("Lecture 1.md", "# First lecture\n")
    skill = client.app.state.service.data_root / "skills" / "organization.json"
    skill.parent.mkdir()
    skill.write_text(json.dumps(dict(version=4, classification_goal="Prefer audio topics",
        rules=[dict(id="prefix", name_prefix="Lecture", destination="sources/courses")])))
    model.answers = iter([{"action":"clarify"}])
    result = invoke(client, "整理收件箱")
    assert "Prefer audio topics" in model.calls[0]["goal"]
    assert result["plan"]["items"][0]["status"] == "clarify"
    assert (root / "00_inbox/Lecture 1.md").exists()
