from noodlekb.generation_diagnostics import outcome_projection, provider_diagnostic
from noodlekb.provider_http import ProviderFailure


def test_diagnostics_does_not_guess_status_or_expose_payload():
    error = RuntimeError("raw text with credential")
    assert provider_diagnostic(error) is None
    error.failure = ProviderFailure("rate_limited", provider_id="deepseek", model="flash", status=429, attempts=2)
    got = provider_diagnostic(error)
    assert (got["http_status"], got["physical_sends"], got["usage"]) == (429, 2, "unknown")
    assert "credential" not in repr(got)


def test_incomplete_paper_surfaces_missing_draft_first_without_changing_save():
    job = {"state": "FAILED", "error_code": "FIGURE_REVIEW_REQUIRED", "result": {
        "save_state": "blocked", "unresolved": [{"kind": "figure", "id": "p6-v70", "reason": "FIGURE_PLACEMENT_MISSING"}]},
        "progress": {"atomic_parallel": {"completed": 5, "total": 9},
                     "section_failures": [{"atom_keys": ["atomic-06"]}],
                     "advisory_review": {"status": "failed", "error_code": "GENERATION_ANSWER_PROVIDER_HTTP_ERROR"},
                     "v4_repair": {"status": "failed"}}}
    got = outcome_projection(job)
    assert (got["body"], got["save"], got["written"], got["planned"]) == ("partial", "blocked", 5, 9)
    assert [r["kind"] for r in got["reasons"]] == ["missing_draft", "review_incomplete", "repair_failed", "figure_issue"]
    assert job["error_code"] == "FIGURE_REVIEW_REQUIRED"


def test_published_and_visual_stop_distinguished():
    assert outcome_projection({"state": "COMPLETED"})["save"] == "saved"
    failed = outcome_projection({"state": "FAILED", "progress": {"visual_failures": {"2": {"code": "x"}}}})
    assert failed["body"] == "no_draft"
    assert failed["reasons"] == [{"kind": "visual_failed", "pages": [2]}]


def test_waiting_for_figure_review_has_no_inferred_body_error():
    job = {"state": "FAILED", "error_code": "FIGURE_REVIEW_REQUIRED", "result": {"save_state": "blocked"},
           "progress": {"managed_preparation": {"prepared": {}}, "atomic_parallel": {"completed": 8, "total": 8},
                        "advisory_review": {"status": "received"}}}
    got = outcome_projection(job)
    assert got["body"] == "complete"
    assert got["reasons"] == [{"kind": "figure_review_pending"}]


def test_send_budget_survives_resume_and_bounds_both_retry_layers():
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_diagnostics import next_send_budget, retryable
    first = next_send_budget({}, "old")
    second = next_send_budget(first, "old")
    with pytest.raises(KnowledgeError):
        next_send_budget(first, "other")
    with pytest.raises(KnowledgeError):
        next_send_budget(second, "old")
    third = next_send_budget(second, "other", recovery=True)
    assert third["reserved"] == 3
    with pytest.raises(KnowledgeError):
        next_send_budget(third, "other", recovery=True)
    assert retryable({"classification":"timeout"})
    assert retryable({"classification":"invalid_response", "http_status":200}, visual=True)
    assert not retryable({"classification":"invalid_response", "http_status":200})
    assert not retryable({"classification":"quota", "http_status":429})
    assert not retryable(None)


def test_actual_http_send_cannot_exceed_shared_budget():
    import httpx
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_diagnostics import budgeted_permit, next_send_budget
    from noodlekb.provider_http import post_json, ProviderFailure

    class Ledger:
        row = {}
        def reserve_generation_send(self, job_id, attempt, key, *, recovery):
            self.row = next_send_budget(self.row, attempt, recovery=recovery)

    ledger, calls = Ledger(), []
    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(503, headers={"retry-after":"0", "x-request-id":"r-test"})

    with httpx.MockTransport(handle) as transport:
        def run(recovery):
            permit = budgeted_permit(lambda: True, ledger, "job", "attempt", "p14", recovery=recovery)
            return post_json("https://example.invalid/chat", headers={}, json={},
                             timeout_seconds=10, before_send=permit, provider_id="deepseek",
                             model="flash", transport=transport)

        with pytest.raises(ProviderFailure) as original:
            run(False)
        assert len(calls) == 2 and original.value.request_id == "r-test"
        with pytest.raises(KnowledgeError):
            run(True)
        assert len(calls) == ledger.row["reserved"] == 3


def test_comparison_repair_reads_only_approved_same_source_table_first():
    from noodlekb.generation_workflow_v4 import COMPARISON_POLICY, patch_request
    bodies = [{"atom_key":"atom-01","blocks":[{
        "block_key":"claim","markdown":"英法排名第一。","evidence_ids":["result"]}]}]
    targets = {("atom-01","claim"): {"evidence_ids":["result","table-2"],
              "issues":[{"rule_id":"needs_source","evidence":"检查单模型和集成"}]}}
    material = {"comparison_policy":COMPARISON_POLICY,
        "units":[{"unit_id":"result","kind":"text","text":"Transformer 取得 41.0。"},
                 {"unit_id":"table-2","kind":"table","text":"Table 2: single 41.0; ensemble 41.29"},
                 {"unit_id":"outside","kind":"table","text":"Not authorized."}]}
    rows = patch_request(targets,bodies,material)[0]["units"]
    assert [x["unit_id"] for x in rows] == ["table-2","result"]
    assert "outside" not in repr(rows)


def test_local_proof_preserves_real_table_and_rejects_mixed_page():
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_contracts import canonical_hash
    from noodlekb.generation_vision_material import local_table_proof, enrich_visual_material
    base={"file_id":"f","revision_id":"r","view_id":"v","material_hash":"h","content_sha256":"a"*64,
          "page_count":1,"visuals":[{"page":1,"visual_id":"vis","type":"table"}],
          "units":[{"page":1,"unit_id":"table","kind":"table","text":"<table>verified></table>"}]}
    proof=local_table_proof(base,1,"vis","table")
    rebuilt=enrich_visual_material(base,{},"profile",local_proofs={"1":proof})
    assert rebuilt["units"]==base["units"] and rebuilt["visuals"]==base["visuals"]
    with pytest.raises(KnowledgeError):
        enrich_visual_material(base,{},"profile",local_proofs={"1":proof|{"revision_id":"new"}})
    with pytest.raises(KnowledgeError):
        local_table_proof(base|{"visuals":[*base["visuals"],{"page":1,"visual_id":"image","type":"image"}]},1,"vis","table")


def test_there_is_no_automatic_nonfigure_shortcut():
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_vision_material import local_nonfigure_proof
    b={"visuals":[{"page":1,"visual_id":"image","type":"image","caption":"A meaningful diagram",
                   "bbox_candidate":[1,2,3,4]}],"units":[{"page":1}], "revision_id":"r", "view_id":"v",
       "content_sha256":"a"*64}
    data={"payload":{"items":[{"visual_id":"image","status":"failed"},{"visual_id":"other","status":"interpreted"}]},
          "image_sha256":"b"*64,"payload_sha256":"c"*64}
    with pytest.raises(KnowledgeError):
        local_nonfigure_proof(b,1,"image",data)


def test_cross_page_table_records_all_fragments_and_rejects_gap():
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_figure_delivery import logical_objects
    rows=[{"page":n,"id":"p"+str(n),"logical_table_id":"verified-table"} for n in (7,8)]
    assert logical_objects(rows)==[{"kind":"table","id":"verified-table","source_fragments":[
        {"id":"p7","page":7},{"id":"p8","page":8}]}]
    with pytest.raises(KnowledgeError):
        logical_objects([rows[0],rows[1]|{"page":9}])


def test_required_figure_follows_evidence_without_deleting_objects():
    from noodlekb.generation_atomic_parallel import _bind_required_figures
    rows=[
        {"section_key":"intro","goal":{"goal_id":"g1","required_figure_ids":["broken-route","readable-here","unverified"]},
         "tasks":[{"primary_unit_ids":["a"],"shared_unit_ids":["readable-here"]}]},
        {"section_key":"details","goal":{"goal_id":"g2","required_figure_ids":[]},
         "tasks":[{"primary_unit_ids":["broken-route","readable-here"],"shared_unit_ids":[]}]}
    ]
    _bind_required_figures(rows)
    assert rows[0]["goal"]["required_figure_ids"] == ["readable-here","unverified"]
    assert rows[1]["goal"]["required_figure_ids"] == ["broken-route"]


def test_anchoring_after_a_real_table_is_opt_in_and_requires_valid_structure():
    from noodlekb.generation_figure_assets import _anchors
    material={"visuals":[{"visual_id":"v1","type":"table"}]}
    atoms=[{"atom_key":"a","blocks":[{"block_key":"b","evidence_ids":["v1"]}]}]
    text=("<!-- noodlekb-block:s/a/b -->\n| x | y |\n| --- | :---: |\n| 1 | 2 |\n\n"
          "<!-- noodlekb-figure:single:v1 -->\n")
    assert list(_anchors(text,material,atoms))[0][1] is None
    assert list(_anchors(text,material,atoms,allow_table_anchor=True))[0][1][1]["visual_id"]=="v1"
    assert list(_anchors(text.replace("| --- | :---: |","| broken | cells |"),
                         material,atoms,allow_table_anchor=True))[0][1] is None
