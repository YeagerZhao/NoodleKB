"""Closeout delivery policy tests: local visual screen, graceful partial save, clean prose & recovery."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from noodlekb.generation import GenerationService
from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY, outcome_projection
from noodlekb.generation_figure_delivery import relative_image
from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from noodlekb.generation_reading_export import CLEAN_READER_POLICY, export_reading, strip_dangling_figure_refs
from noodlekb.generation_vision_material import local_screened_pages
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.service import FileService
from test_generation_visual_flow import VisualParser
from test_note_generation import count
from test_pdf_ingest import FIXTURES, complete


def test_clean_reader_policy_omits_notices_and_empty_sections():
    raw = (
        "# 笔记标题（部分覆盖）\n\n"
        "## 第一节\n\n"
        "> 审阅待解决：测试\n\n"
        "正常正文内容。\n\n"
        "## 空节\n\n"
        "### 待补\n\n"
        "跳过占位。\n\n"
        "## 第三节\n\n"
        "第三节正文。\n"
    )
    cleaned, _ = export_reading(raw, "", clean_status=True, review_sections={"第一节"}, omit_notices=True)
    assert "本节有关键表述尚待核对" not in cleaned
    assert "本节有内容未能生成" not in cleaned
    assert "尚未完整覆盖" not in cleaned
    assert "## 空节" not in cleaned
    assert "## 第一节" in cleaned and "## 第三节" in cleaned


def test_strip_dangling_figure_refs_preserves_placed_images():
    text = (
        "如下图所示：\n\n"
        "![图 1：正常配图](.noodle-assets/j1/a.png)\n\n"
        "另一段如下图所示，但后面没有图片。\n\n"
        "（见下图）这里也没有图片。\n"
    )
    out = strip_dangling_figure_refs(text)
    assert "如下图所示：\n\n![图 1：正常配图]" in out
    assert "另一段如下所示，但后面没有图片。" in out
    assert "见下图" not in out


def test_local_screened_pages_skips_only_complete_table_pages():
    base = {
        "page_count": 3,
        "verification_pages": [],
        "visuals": [
            {"visual_id": "p1-v1", "page": 1, "type": "table", "caption": "Table 1"},
            {"visual_id": "p2-v2", "page": 2, "type": "image", "caption": "Figure 1"},
            {"visual_id": "p3-v3", "page": 3, "type": "table", "caption": "Table 2"},
        ],
        "units": [
            {"unit_id": "p1-b1", "page": 1, "kind": "table", "text": "<table><tr><td>A</td></tr></table>"},
            {"unit_id": "p2-b1", "page": 2, "kind": "text", "text": "Some prose"},
            {"unit_id": "p3-b1", "page": 3, "kind": "text", "text": "Truncated text without html table"},
        ],
    }
    screened = local_screened_pages(base)
    assert list(screened) == ["1"]
    assert screened["1"]["visual_ids"] == ["p1-v1"]


from noodlekb.parsing.mineru import normalize_blocks


class _CloseoutParser(VisualParser):
    """Fixture PDF with 1 real diagram + 1 decorative false positive on page 1."""
    def download(self, url, page_count, policy):
        self._call("download", policy)
        rows = []
        for index in range(page_count):
            page = index + 1
            rows.extend([
                {"type": "text", "text_level": 1, "text": f"Section {page}", "page_idx": index},
                {"type": "text", "text": f"Source text on page {page}", "page_idx": index},
            ])
            if page == 1:
                rows.append({"type": "image", "image_caption": "Figure 1: Clustering Overview", "page_idx": index})
                rows.append({"type": "image", "image_caption": "", "page_idx": index})
            elif page == 2:
                rows.append({"type": "image", "image_caption": "Figure 2: Dendrogram", "page_idx": index})
        return normalize_blocks(rows, page_count)


class _PartialFailVision:
    parallel_safe = True
    supports_physical_send_budget = True
    profile_hash = "closeout-vision-v1"

    def __init__(self):
        self.calls = 0
        self.pages_called = []

    def describe(self, page, visuals, text, image_bytes, *, before_send):
        assert before_send()
        self.calls += 1
        self.pages_called.append(page)
        items = []
        for idx, v in enumerate(visuals):
            if idx == 0:
                items.append({"visual_id": v["visual_id"], "status": "interpreted",
                              "description": "Main clustering diagram showing two groups.", "reason": ""})
            else:
                items.append({"visual_id": v["visual_id"], "status": "failed",
                              "description": "", "reason": "Decorative page flourish, not a standalone figure."})
        self.last_call = {"usage": {"prompt_tokens": 100, "completion_tokens": 30}, "attempts": 1}
        return {"page": page, "items": items}


def test_closeout_partial_visual_failure_caption_alt_and_recovery(database, roots):
    root, data = roots
    service = FileService(database, root, data, allow_generation_cloud=True)
    service.start()
    try:
        (root / "slides.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        src = complete(service, _CloseoutParser(), service.sync_pdf("slides.pdf", allow_cloud=True)["job_id"])
        calls = []

        class _Client:
            parallel_safe = False
            supports_physical_send_budget = True
            config = SimpleNamespace(profile_hash="closeout-model-v1", max_output_tokens=4096, input_token_limit=65536)

            def generate(self, messages, before_send):
                assert before_send()
                item = json.loads(messages[-1]["content"])
                op, msg = item["operation"], item["inputs"]
                calls.append(op)
                if op == "plan":
                    fig = msg["available_figure_ids"][0]["id"]
                    payload = {
                        "version": "atomic-section-outline-v1",
                        "title": "聚类学习笔记",
                        "atomics": [{
                            "title": "聚类方法概览",
                            "question": "聚类如何分组？",
                            "start_anchor": msg["page_cards"][0]["anchor"],
                            "goal": {
                                "goal_id": "g1",
                                "must_cover": ["说明聚类核心思想"],
                                "required_figure_ids": [fig],
                            },
                        }],
                    }
                elif op == "draft":
                    task = msg["task"]
                    fig = task["goal"]["required_figure_ids"][0]
                    # The block cites the image even though its inline figure marker is missing.
                    payload = {
                        "atom_key": task["atom_key"],
                        "title": task["title"],
                        "gaps": [],
                        "blocks": [{
                            "block_key": task["block_keys"][0],
                            "markdown": "第一段介绍聚类概念。\n\n第二段总结聚类分组效果。",
                            "evidence_ids": list(dict.fromkeys([*task["primary_unit_ids"], fig])),
                        }],
                    }
                else:
                    assert op == "review_candidate"
                    payload = {"passed": True, "issues": [],
                               "checked_atom_keys": [msg["plan"]["sections"][0]["tasks"][0]["atom_key"]]}
                return SimpleNamespace(payload=payload, usage={"prompt_tokens": 50, "completion_tokens": 20},
                                       elapsed_seconds=0.01, model="fixture")

        model = GenerationModel(_Client(), plan_version=SECTION_PLAN_VERSION, output_language="zh-CN", workflow_v4=True)
        vision = _PartialFailVision()
        gen = GenerationService(service, model, vision_client=vision, allow_vision_cloud=True)
        job = gen.submit_pdf(src["file_id"], "notes/clustering.md", "closeout-s05-test",
                             allow_visual_cloud=True, delivery_policy=CLOSEOUT_DELIVERY_POLICY)
        done = gen.run(job["job_id"])
        assert done["state"] == "COMPLETED", done
        assert count(database, NoteOperation) == count(database, NoteRevision) == 1
        saved = (root / "notes/clustering.md").read_text(encoding="utf-8")
        assert "data:image/" not in saved
        assert "![Figure" in saved
        assert "原文图示（PDF 第" not in saved
        assert "本节有关键表述尚待核对" not in saved
        diag = outcome_projection(gen.get_job(job["job_id"]))
        assert diag["save"] == "saved"
        assert any("未能可靠读图" in line for line in diag["feedback"]), diag["feedback"]

        # Lost-save-response recovery: rerun with same job_id must not re-call model or create a 2nd revision.
        prior_calls = list(calls)
        prior_vision = vision.calls
        replayed = gen.run(job["job_id"])
        assert replayed["state"] == "COMPLETED"
        assert calls == prior_calls and vision.calls == prior_vision
        assert count(database, NoteOperation) == count(database, NoteRevision) == 1
    finally:
        service.close()


def test_closeout_mid_run_restart_reuses_steps_and_flags_unresolved_factual_error(database, roots):
    root, data = roots
    service = FileService(database, root, data, allow_generation_cloud=True)
    service.start()
    try:
        (root / "paper.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        src = complete(service, _CloseoutParser(), service.sync_pdf("paper.pdf", allow_cloud=True)["job_id"])
        calls = []

        class _FactualClient:
            parallel_safe = False
            supports_physical_send_budget = True
            config = SimpleNamespace(profile_hash="closeout-factual-v1", max_output_tokens=4096, input_token_limit=65536)

            def generate(self, messages, before_send):
                assert before_send()
                item = json.loads(messages[-1]["content"])
                op, msg = item["operation"], item["inputs"]
                calls.append(op)
                if op == "plan":
                    fig = msg["available_figure_ids"][0]["id"]
                    payload = {
                        "version": "atomic-section-outline-v1",
                        "title": "论文学习笔记",
                        "atomics": [{
                            "title": "实验结果",
                            "question": "实验结论是什么？",
                            "start_anchor": msg["page_cards"][0]["anchor"],
                            "goal": {"goal_id": "g1", "must_cover": ["说明实验结论"], "required_figure_ids": [fig]},
                        }],
                    }
                elif op == "draft":
                    task = msg["task"]
                    payload = {
                        "atom_key": task["atom_key"],
                        "title": task["title"],
                        "gaps": [],
                        "blocks": [{
                            "block_key": task["block_keys"][0],
                            "markdown": "模型在英法任务上超过所有集成模型（见下图）。",
                            "evidence_ids": list(task["primary_unit_ids"]),
                        }],
                    }
                elif op == "review_candidate":
                    atom_key = msg["plan"]["sections"][0]["tasks"][0]["atom_key"]
                    payload = {
                        "passed": False,
                        "checked_atom_keys": [atom_key],
                        "issues": [{
                            "rule_id": "factual_error", "severity": "blocker",
                            "atom_key": atom_key, "location": "body",
                            "evidence_ids": [],
                            "evidence": "41.0 BLEU 是单模型最优而非超过所有集成模型",
                            "suggestion": "改为单模型最优",
                        }],
                    }
                else:
                    # The writer has usable prose, but a factual warning remains.
                    payload = {"verdicts": [], "patches": []}
                return SimpleNamespace(payload=payload, usage={"prompt_tokens": 40, "completion_tokens": 20},
                                       elapsed_seconds=0.01, model="fixture")

        model = GenerationModel(_FactualClient(), plan_version=SECTION_PLAN_VERSION, output_language="zh-CN", workflow_v4=True)
        vision = _PartialFailVision()
        gen = GenerationService(service, model, vision_client=vision, allow_vision_cloud=True, vision_concurrency=1)
        job = gen.submit_pdf(src["file_id"], "notes/paper.md", "closeout-factual-block",
                             allow_visual_cloud=True, delivery_policy=CLOSEOUT_DELIVERY_POLICY)
        # First run stops right after visual checkpoint to test mid-run restart!
        stopped = [False]
        def stop_after_visual(job_id, page):
            stopped[0] = True
        gen._after_visual = stop_after_visual
        gen.stop_requested = lambda: stopped[0]
        paused = gen.run(job["job_id"])
        assert paused["error_code"] == "GENERATION_STOPPED"
        assert len(vision.pages_called) >= 1 and calls == []

        # The warning must survive publication and replay without a second page call.
        gen.stop_requested = lambda: False
        gen.resume(job["job_id"])
        completed = gen.run(job["job_id"])
        assert len(vision.pages_called) == len(set(vision.pages_called))  # zero duplicate visual page calls on resume!
        assert completed["state"] == "COMPLETED", completed["error_code"]
        saved = gen.notes.read_note(completed["result"]["note_id"])
        assert "本节有关键表述尚待核对" in saved["markdown"]
        assert "超过所有集成模型" in saved["markdown"]
        assert count(database, NoteOperation) == 1
    finally:
        service.close()


def test_settings_from_env_uses_switched_generation_defaults(monkeypatch, tmp_path):
    from noodlekb.settings import Settings

    for key in ("NOODLE_VISION_CONCURRENCY", "NOODLE_VISION_PAGE_FRAGMENT_GUIDANCE", "NOODLE_GENERATION_DELIVERY_POLICY"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "lib").mkdir()
    monkeypatch.setenv("NOODLE_DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:5432/noodlekb_dev")
    monkeypatch.setenv("NOODLE_KNOWLEDGE_ROOT", str(tmp_path / "lib"))
    monkeypatch.setenv("NOODLE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NOODLE_OWNER_KEY", "owner-test-key-" + "x" * 24)
    monkeypatch.delenv("NOTE_GENERATION_REVIEW_MAX_OUTPUT_TOKENS", raising=False)
    monkeypatch.delenv("NOTE_GENERATION_DRAFT_MAX_OUTPUT_TOKENS", raising=False)
    monkeypatch.setenv("NOTE_GENERATION_MAX_OUTPUT_TOKENS", "8000")
    monkeypatch.setenv("NOTE_GENERATION_INPUT_TOKEN_LIMIT", "262144")
    cfg = Settings.from_env()
    assert cfg.note_generation_max_output_tokens == 8000
    assert cfg.note_generation_draft_max_output_tokens is None
    assert cfg.note_generation_review_max_output_tokens == 16000
    monkeypatch.setenv("NOTE_GENERATION_DRAFT_MAX_OUTPUT_TOKENS", "16000")
    monkeypatch.setenv("NOTE_GENERATION_REVIEW_MAX_OUTPUT_TOKENS", "18000")
    overrides = Settings.from_env()
    assert overrides.note_generation_draft_max_output_tokens == 16000
    assert overrides.note_generation_review_max_output_tokens == 18000
    assert cfg.vision_concurrency == 2
    assert cfg.vision_page_fragment_guidance is True
    assert cfg.generation_delivery_policy == CLOSEOUT_DELIVERY_POLICY


def test_render_note_keeps_gaps_out_of_prose_and_in_manifest():
    from noodlekb.generation_render import render_note
    from noodlekb.generation_planning import SECTION_PLAN_VERSION

    material = {
        "file_id": "f1", "revision_id": "r1", "view_id": "v1", "material_hash": "m1",
        "page_count": 2, "title": "测试",
        "units": [
            {"unit_id": "p1-b1", "page": 1, "kind": "text", "text": "定义内容"},
            {"unit_id": "p2-b2", "page": 2, "kind": "text", "text": "推导内容"},
        ],
    }
    plan = {
        "version": SECTION_PLAN_VERSION, "title": "测试笔记", "omissions": {},
        "sections": [{
            "section_key": "sec-1", "title": "核心概念", "question": "核心是什么？", "requires_sections": [],
            "tasks": [{
                "atom_key": "sec-1", "title": "核心概念", "block_keys": ["body"],
                "primary_unit_ids": ["p1-b1", "p2-b2"], "shared_unit_ids": [],
            }],
        }],
    }
    from noodlekb.generation_contracts import canonical_hash
    atom_body = {
        "atom_key": "sec-1", "title": "核心概念",
        "blocks": [{"block_key": "body", "markdown": "这里讲解定义内容。", "evidence_ids": ["p1-b1"]}],
        "gaps": ["sec-1/sub-02-deadbeef1234: 缺少推导细节"],
    }
    atoms = [atom_body | {"result_id": "res1", "result_sha256": canonical_hash(atom_body)}]
    rendered = render_note(plan, atoms, material, advisory=True)
    assert "sub-02-deadbeef1234" not in rendered["markdown"]
    assert "待补：" not in rendered["markdown"]
    assert rendered["manifest"]["delivery"]["unresolved"][0]["reported_gap_count"] == 1


def test_conservative_lecture_table_dedup_counterexamples():
    from noodlekb.generation_managed_figures import _is_redundant_lecture_table

    html_table = "<table><tr><th>P</th><th>P1</th><th>P2</th></tr><tr><td>P1</td><td>0.00</td><td>0.23</td></tr><tr><td>P2</td><td>0.23</td><td>0.00</td></tr></table>"
    visual = {"visual_id": "p4-v10", "page": 4, "type": "table"}
    base_material = {
        "visuals": [visual],
        "units": [
            {"unit_id": "p4-b5", "page": 4, "kind": "table", "text": html_table},
            {"unit_id": "p4-v10", "page": 4, "kind": "visual_evidence", "text": "Distance matrix between P1 and P2."},
        ]
    }
    # 1. Exact same table with complete cells -> safely deduped
    exact_atoms = [{"atom_key": "a1", "blocks": [{"block_key": "body", "evidence_ids": ["p4-b5", "p4-v10"],
        "markdown": "| P | P1 | P2 |\n|---|---|---|\n| P1 | 0.00 | 0.23 |\n| P2 | 0.23 | 0.00 |"}]}]
    assert _is_redundant_lecture_table(visual, exact_atoms, base_material) is True

    # 2. Different table in prose (algorithm comparison, not distance matrix) -> MUST NOT delete!
    diff_atoms = [{"atom_key": "a1", "blocks": [{"block_key": "body", "evidence_ids": ["p4-b5", "p4-v10"],
        "markdown": "| Method | Complexity | Notes |\n|---|---|---|\n| K-means | O(nk) | Fast |\n| Single-link | O(n^2) | Chaining |"}]}]
    assert _is_redundant_lecture_table(visual, diff_atoms, base_material) is False

    # 3. Incomplete table (missing row) -> MUST NOT delete!
    incomplete_atoms = [{"atom_key": "a1", "blocks": [{"block_key": "body", "evidence_ids": ["p4-b5", "p4-v10"],
        "markdown": "| P | P1 | P2 |\n|---|---|---|\n| P1 | 0.00 | 0.23 |"}]}]
    assert _is_redundant_lecture_table(visual, incomplete_atoms, base_material) is False

    # 4. Screenshot has extra visual annotations (arrows/highlight) -> MUST NOT delete!
    annotated_material = {
        "visuals": [visual],
        "units": [
            {"unit_id": "p4-b5", "page": 4, "kind": "table", "text": html_table},
            {"unit_id": "p4-v10", "page": 4, "kind": "visual_evidence", "text": "Distance matrix with red arrow highlighting minimum cell 0.23."},
        ]
    }
    assert _is_redundant_lecture_table(visual, exact_atoms, annotated_material) is False

    # 5. Multi-table page (1-to-1 reading order): Table 1 reproduced -> deduped; Table 2 NOT reproduced -> kept!
    html_table2 = "<table><tr><th>C</th><th>C1</th><th>C2</th></tr><tr><td>C1</td><td>0.00</td><td>0.75</td></tr><tr><td>C2</td><td>0.75</td><td>0.00</td></tr></table>"
    visual2 = {"visual_id": "p4-v11", "page": 4, "type": "table"}
    multi_material = {
        "visuals": [visual, visual2],
        "units": [
            {"unit_id": "p4-b5", "page": 4, "kind": "table", "text": html_table},
            {"unit_id": "p4-b6", "page": 4, "kind": "table", "text": html_table2},
            {"unit_id": "p4-v10", "page": 4, "kind": "visual_evidence", "text": "Distance matrix P1-P2."},
            {"unit_id": "p4-v11", "page": 4, "kind": "visual_evidence", "text": "Updated cluster matrix C1-C2."},
        ],
    }
    assert _is_redundant_lecture_table(visual, exact_atoms, multi_material) is True
    assert _is_redundant_lecture_table(visual2, exact_atoms, multi_material) is False


def test_page_cards_surfaces_leading_continuation_after_floating_table():
    from noodlekb.generation_structure_cards import page_cards

    units = [
        {"unit_id": "p5-b1", "page": 5, "kind": "heading", "text": "3.5 Positional Encoding"},
        {"unit_id": "p5-b2", "page": 5, "kind": "text", "text": "Since our model contains no recurrence, we inject positional encoding."},
        {"unit_id": "p6-b1", "page": 6, "kind": "table", "text": "Table 1: Maximum path lengths and per-layer complexity for different layer types " + ("x" * 300)},
        {"unit_id": "p6-b2", "page": 6, "kind": "text", "text": "In this work, we use sine and cosine functions of different frequencies."},
        {"unit_id": "p6-b3", "page": 6, "kind": "equation", "text": "PE_(pos,2i) = sin(pos / 10000^(2i/d_model))"},
        {"unit_id": "p6-b4", "page": 6, "kind": "heading", "text": "4 Why Self-Attention"},
        {"unit_id": "p6-b5", "page": 6, "kind": "text", "text": "In this section we compare various aspects of self-attention layers " + ("y" * 200)},
    ]
    cards = page_cards({"headings": [], "visuals": []}, units)
    p6 = next(c for c in cards if c["page"] == 6)
    assert p6["continued_from"] == "3.5 Positional Encoding"
    hint_indices = {h["index"] for h in p6["hints"]}
    assert 3 in hint_indices  # p6-b2 leading continuation prose before heading 4!


def test_compact_outline_precise_invalid_index_feedback_without_widening_visible():
    from types import SimpleNamespace
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_atomic_outline import ATOMIC_OUTLINE_VERSION, checked_compact_outline
    from noodlekb.generation_model import GenerationModel
    from noodlekb.generation_planning import SECTION_PLAN_VERSION

    units = [
        {"unit_id": f"p{i // 4 + 1}-b{i}", "page": i // 4 + 1, "kind": "heading" if i % 4 == 0 else "text",
         "text": f"Section {i // 4 + 1} heading" if i % 4 == 0 else ("Body detail " * 25 + f"item {i}")}
        for i in range(20)
    ]
    material = {
        "file_id": "f1", "revision_id": "r1", "view_id": "v1", "material_hash": "m1",
        "title": "Test Deck", "page_count": 5, "headings": [], "visuals": [], "units": units,
    }
    visible = {0, 4, 8, 12, 16}
    bad_payload = {
        "version": ATOMIC_OUTLINE_VERSION,
        "title": "Test Deck",
        "atomics": [
            {"title": "Intro", "question": "Q1", "start_index": 0, "shared_indices": [], "sections": []},
            {"title": "Part 2", "question": "Q2", "start_index": 4, "shared_indices": [], "sections": []},
            # Middle section with BOTH invalid start_index=10 and invalid shared_indices=[14]
            {"title": "Part 3", "question": "Q3", "start_index": 10, "shared_indices": [14], "sections": []},
            {"title": "Part 4", "question": "Q4", "start_index": 12, "shared_indices": [], "sections": []},
            {"title": "Part 5", "question": "Q5", "start_index": 16, "shared_indices": [], "sections": []},
        ],
    }
    with pytest.raises(KnowledgeError) as exc_info:
        checked_compact_outline(bad_payload, material, {}, visible)
    msg = exc_info.value.message
    assert exc_info.value.code == "GENERATION_INVALID_EVIDENCE"
    assert "atomic #3 start_index=10" in msg and "[8, 12]" in msg
    assert "atomic #3 shared_indices=14" in msg and "[12, 16]" in msg

    # End-to-end bounded retry in GenerationModel:
    # 1) Repeating the invalid index on retry MUST STILL FAIL (visible is never widened by boundary_context).
    seen_prompts = []
    fake_cfg = SimpleNamespace(max_output_tokens=2000, input_token_limit=64000)

    class StubClient:
        def __init__(self, payloads):
            self.config = fake_cfg
            self._payloads = iter(payloads)

        def generate(self, messages, before_send=None):
            seen_prompts.append(messages[-1]["content"])
            return SimpleNamespace(payload=next(self._payloads), usage={"input_tokens": 10, "output_tokens": 10},
                                   elapsed_seconds=0.01, model="stub")

    model_fail = GenerationModel(StubClient([bad_payload, bad_payload]), plan_version=SECTION_PLAN_VERSION, output_language="zh-CN")
    with pytest.raises(KnowledgeError) as retry_exc:
        model_fail.plan_atomic_outline(material, lambda *a, **kw: None, compact=True)
    assert retry_exc.value.code == "GENERATION_INVALID_EVIDENCE"
    assert len(seen_prompts) == 2  # bounded to exactly 1 retry
    assert "atomic #3 start_index=10" in seen_prompts[1]
    assert "atomic #3 shared_indices=14" in seen_prompts[1]

    # 2) Switching to valid displayed indices (start_index=8, dropping non-essential shared_indices) succeeds!
    fixed_payload = {
        "version": ATOMIC_OUTLINE_VERSION,
        "title": "Test Deck",
        "atomics": [
            {"title": "Intro", "question": "Q1", "start_index": 0, "shared_indices": [], "sections": []},
            {"title": "Part 2", "question": "Q2", "start_index": 4, "shared_indices": [], "sections": []},
            {"title": "Part 3", "question": "Q3", "start_index": 8, "shared_indices": [], "sections": []},
            {"title": "Part 4", "question": "Q4", "start_index": 12, "shared_indices": [], "sections": []},
            {"title": "Part 5", "question": "Q5", "start_index": 16, "shared_indices": [], "sections": []},
        ],
    }
    model_ok = GenerationModel(StubClient([bad_payload, fixed_payload]), plan_version=SECTION_PLAN_VERSION, output_language="zh-CN")
    out = model_ok.plan_atomic_outline(material, lambda *a, **kw: None, compact=True)
    assert len(out["atomics"]) == 5
    assert out["atomics"][2]["start_index"] == 8


def test_feedback_distinguishes_writer_draft_gap_after_adopted_repair():
    from noodlekb.generation_diagnostics import outcome_projection

    job = {
        "state": "COMPLETED",
        "error_code": None,
        "result": {"saved": True, "unresolved": []},
        "progress": {
            "atomic_parallel": {"total": 2, "completed": 2, "missing": []},
            "advisory_review": {"status": "received", "report": {"issues": []}},
            "v4_repair": {
                "status": "complete",
                "ledger": [{"atom_key": "atomic-04", "block_key": "body", "status": "adopted"}],
            },
            "reported_gaps": [
                {"atom_key": "atomic-04", "section_title": "注意力的三种应用与位置编码",
                 "text": "正弦余弦位置编码的完整公式未在所给证据中给出"},
                {"atom_key": "atomic-06", "section_title": "训练设置",
                 "text": "第三种正则化具体内容未提供"},
            ],
        },
    }
    fb = outcome_projection(job)["feedback"]
    assert any("初稿阶段写手曾自报证据缺口（该节后续已局部返修，以成稿正文为准）" in line for line in fb)
    assert any("写作阶段写手自报材料缺口（请结合原件核对）" in line for line in fb)
    assert all("存在原文材料缺口" not in line for line in fb)
