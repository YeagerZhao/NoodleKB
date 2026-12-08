import base64
from io import BytesIO
import json

from PIL import Image

from noodlekb.generation_model import GenerationModel
from noodlekb.generation_planning import SECTION_PLAN_VERSION
from noodlekb.generation_portable import portable_markdown
from noodlekb.generation_reading_export import LEGACY_READER_POLICY, READER_POLICY, apply_reader_policy
from test_section_model import CapturingClient


def test_uncited_ids_are_explicit_review_hints_excluding_plan_omissions():
    client = CapturingClient({})
    model = GenerationModel(client, plan_version=SECTION_PLAN_VERSION)
    material = {"delivery": {"placeholders": [], "unresolved": [
        {"atom_key": "a", "missing_unit_ids": ["u2", "u3"]},
        {"atom_key": "b", "missing_unit_ids": ["u3"]},
    ]}}
    model.review_candidate(material, {"omissions": {"u3": "Navigation"}},
                           [{"atom_key": "a", "blocks": [{"block_key": "x", "evidence_ids": ["u1"]}]}],
                           "draft", lambda: True)
    wire = json.loads(client.messages[0][-1]["content"])["inputs"]
    assert wire["coverage_hints"] == [{"atom_key": "a", "uncited_primary_ids": ["u2"]}]
    assert "not a citation quota" in wire["checklist"]
    assert "No second review" in wire["checklist"]


def test_reader_v2_keeps_meaningful_status_in_section_without_title_noise():
    note = {"markdown": "# 标题（部分覆盖）\n\n## 一章\n\n内容。\n\n## 二章\n\n### 待补\n\n摘录\n",
            "manifest": {"sections": [{"title": "一章", "atom_keys": ["a"]}],
                         "delivery": {"placeholders": [{"atom_keys": ["b"]}], "unresolved": [],
                                      "advisory": {"atom_keys": ["a"]}}}}
    before = apply_reader_policy(note, {"reader_policy": LEGACY_READER_POLICY})
    assert before["markdown"].startswith("# 标题（部分覆盖）\n")
    after = apply_reader_policy(note, {"reader_policy": READER_POLICY})
    assert after["markdown"].startswith("# 标题\n")
    assert "## 一章\n\n> 本节有关键表述尚待核对。" in after["markdown"]
    assert "## 二章\n\n> 本节有内容未能生成。" in after["markdown"]
    assert "摘录" not in after["markdown"]
    assert after["manifest"]["delivery"] == note["manifest"]["delivery"]


def test_portable_export_only_externalizes_real_inline_jpeg_not_fenced_example():
    with BytesIO() as out:
        Image.new("RGB", (8, 9), "white").save(out, format="JPEG")
        original = out.getvalue()
    tag = "![配图](data:image/jpeg;base64," + base64.b64encode(original).decode() + ")"
    md, assets = portable_markdown(tag + "\n\n```md\n" + tag + "\n```\n")
    path, data = next(iter(assets.items()))
    assert md.startswith("![配图](assets/" + path + ")")
    assert md.count(tag) == 1 and data == original
