"""Embed bounded original-source page images beside their cited explanations.

Do this after semantic review, but before freezing the final note. Publication
repeats the same transformation from verified image snapshots and adopted atoms.
"""
import base64
import hashlib
import re
from io import BytesIO

from .generation_visuals import _record_image
from .note_contracts import MAX_NOTE_BYTES

ILLUSTRATION_POLICY = "cited-page-jpeg-v1"
MAX_ILLUSTRATIONS = 8
MAX_IMAGE_BYTES = 150_000
FIGURE_MENTION = re.compile(r"(?:图表|示意图|图中|图示|曲线|散点|柱状|图\s*\d|\b(?:fig(?:ure)?\.?|diagram|chart|plot)\b)", re.I)


def _jpeg(raw):
    from PIL import Image

    with Image.open(BytesIO(raw)) as source:
        with source.convert("RGB") as image:
            image.thumbnail((1100, 1100), Image.Resampling.LANCZOS)
            for quality in (83, 70, 56):
                with BytesIO() as out:
                    image.save(out, format="JPEG", quality=quality, optimize=False)
                    data = out.getvalue()
                if len(data) <= MAX_IMAGE_BYTES:
                    return data
    return None


def attach_illustrations(service, inputs, progress, rendered, material, atoms):
    from .generation_figure_assets import SUPPORTED_POLICIES, render_anchored

    policy = inputs.get("illustration_policy")
    if policy in SUPPORTED_POLICIES:
        return render_anchored(service, progress, rendered, material, atoms, MAX_ILLUSTRATIONS, policy=policy)
    if inputs.get("illustration_policy") != ILLUSTRATION_POLICY:
        return rendered
    verified_pages = progress.get("visual_pages", {})
    if not verified_pages:
        return rendered
    visuals = {item["visual_id"]: item for item in material.get("visuals", [])}
    atoms_by_key = {atom["atom_key"]: atom for atom in atoms}
    md = rendered["markdown"]
    pattern = re.compile(r"(?m)^(<!-- noodlekb-block:[^/\n]+/([^/\n]+)/([^>\n]+) -->)$")
    matches = list(pattern.finditer(md))
    chunks, entries, seen = [], [], set()
    length = len(md.encode("utf-8"))
    cursor = 0
    for i, match in enumerate(matches):
        if len(entries) >= MAX_ILLUSTRATIONS:
            break
        atom = atoms_by_key.get(match[2], {})
        block = next((value for value in atom.get("blocks", []) if value["block_key"] == match[3]), None)
        if not block:
            continue
        # Only cite original images already available for this exact frozen view.
        # Verification-only pages are illustrations only when the nearby prose discusses a figure.
        candidates = [visuals[key] for key in block["evidence_ids"] if key in visuals]
        candidates.sort(key=lambda v: (v["type"] == "page_verification", v["page"], v["visual_id"]))
        for visual in candidates:
            page = visual["page"]
            record = verified_pages.get(str(page))
            if not record or page in seen or visual["type"] == "page_verification" and not FIGURE_MENTION.search(block["markdown"]):
                continue
            picture = _jpeg(_record_image(service, record))
            if not picture:
                continue
            target = base64.b64encode(picture).decode("ascii")
            extra = f"\n![原文图示：PDF 第 {page} 页](data:image/jpeg;base64,{target})\n\n"
            if length + len(extra.encode("utf-8")) > MAX_NOTE_BYTES:
                continue
            # Insert after the claim and its exact source links, not into the navigation.
            pos = md.find("\n\n", match.end() + 1)
            if pos < 0:
                continue
            end = matches[i+1].start() if i+1 < len(matches) else len(md)
            refs = re.search(r"(?m)^\[原文 PDF 第 [0-9]+ 页\].*$", md[pos:end])
            if not refs:
                continue
            pos += refs.end()
            chunks.extend((md[cursor:pos], extra))
            cursor = pos
            length += len(extra.encode("utf-8"))
            seen.add(page)
            entries.append({"page": page, "visual_id": visual["visual_id"], "atom_key": match[2],
                            "block_key": match[3], "image_sha256": record["image_sha256"],
                            "embedded_sha256": hashlib.sha256(picture).hexdigest()})
            break
    if not entries:
        return rendered
    chunks.append(md[cursor:])
    markdown = "".join(chunks)
    manifest = rendered["manifest"] | {"illustrations": entries,
        "markdown_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest()}
    return rendered | {"markdown": markdown, "manifest": manifest}
