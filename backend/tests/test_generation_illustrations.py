import base64
import hashlib
from io import BytesIO

from PIL import Image

from noodlekb import generation_illustrations as mod


def test_only_cited_verified_figures_are_embedded_and_hash_binds_image(monkeypatch):
    out = BytesIO()
    Image.new("RGB", (8, 8), "red").save(out, format="PNG")
    raw = out.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(mod, "_record_image", lambda service, record: raw)
    def block(key, text, page):
        return f"<!-- noodlekb-block:s/a/{key} -->\n{text}\n\n[原文 PDF 第 {page} 页](noodlekb://test)\n\n"

    starting = {"markdown": "# 标题\n\n" + block("a", "图中曲线。", 1)
                + block("b", "再次引用图。", 1) + block("c", "公式", 2)
                + block("d", "图表未校验。", 3), "manifest": {}}
    atoms = [{"atom_key": "a", "blocks": [
        {"block_key": "a", "markdown": "图中曲线。", "evidence_ids": ["v1"]},
        {"block_key": "b", "markdown": "再次引用图。", "evidence_ids": ["v1"]},
        {"block_key": "c", "markdown": "公式", "evidence_ids": ["v2"]},
        {"block_key": "d", "markdown": "图表未校验。", "evidence_ids": ["v3"]},
    ]}]
    material = {"visuals": [{"visual_id": f"v{i}", "page": i,
                            "type": "page_verification" if i == 2 else "image"} for i in (1, 2, 3)]}
    progress = {"visual_pages": {"1": {"image_sha256": sha}, "2": {"image_sha256": sha}}}
    inputs = {"illustration_policy": mod.ILLUSTRATION_POLICY}
    assert mod.attach_illustrations(None, {}, progress, starting, material, atoms) == starting
    got = mod.attach_illustrations(None, inputs, progress, starting, material, atoms)
    md = got["markdown"]
    assert md == mod.attach_illustrations(None, inputs, progress, starting, material, atoms)["markdown"]
    assert md.count("data:image/jpeg;base64,") == 1
    assert md.index("图中曲线") < md.index("data:image") < md.index("再次引用图")
    digest = got["manifest"]["illustrations"][0]
    image = base64.b64decode(md.split("data:image/jpeg;base64,", 1)[1].split(")", 1)[0], validate=True)
    assert (digest["page"], digest["block_key"], digest["image_sha256"]) == (1, "a", sha)
    assert digest["embedded_sha256"] == hashlib.sha256(image).hexdigest()
    assert got["manifest"]["markdown_sha256"] == hashlib.sha256(md.encode()).hexdigest()
