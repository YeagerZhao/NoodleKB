"""Common Phase C preparation and deterministic G3-A replay."""
from hashlib import sha256
import re

from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
from .generation_figure_assets import _anchors
from .generation_figure_delivery import (DISPLAY_POLICY, assemble_figure_layout, clean_image_markup,
    prepare_delivery, finish_delivery, frozen_asset_bytes, verify_managed_delivery)
from .generation_figure_inventory import numbered_pdf_inventory
from .generation_reading_export import apply_reader_policy, strip_dangling_figure_refs
from .models import FileRevision


def read_pdf_snapshot(service, material):
    with Session(service.engine) as session:
        item = session.get(FileRevision, material["revision_id"])
        if item is None or item.file_id != material["file_id"]:
            raise KnowledgeError("GENERATION_INPUT_CHANGED", "固定原件不可用。", 409)
        return service._snapshot_bytes(item)


def reader_text(rendered, inputs):
    read = apply_reader_policy(rendered, inputs)
    # Apply one common projection for choosing targets and for publication replay.
    return read | {"markdown": clean_image_markup(read["markdown"]).strip()+"\n"}


_EXTRA_VISUAL_HINTS = re.compile(r"\b(?:highlight\w*|arrow\w*|circle\w*|shaded|color\w*|boxed|annotated)\b|高亮|箭头|圈出|标红|阴影|标注", re.I)


def _html_table_cells(html: str) -> tuple[int, list[str]]:
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.I | re.S)
    cells = []
    for row in rows:
        for cell in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.I | re.S):
            plain = re.sub(r"<[^>]+>", "", cell)
            plain = re.sub(r"\s+", " ", plain).strip()
            if plain:
                cells.append(plain)
    return len(rows), cells


def _markdown_tables(markdown: str) -> list[tuple[int, str]]:
    """Return (data_and_header_row_count, raw_table_text) for each Markdown table."""
    lines = markdown.splitlines()
    tables, i = [], 0
    while i < len(lines):
        if "|" in lines[i] and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$", lines[i + 1]):
            start = i
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                j += 1
            block = "\n".join(lines[start:j])
            row_count = (j - start) - 1  # exclude separator row
            tables.append((row_count, block))
            i = j
        else:
            i += 1
    return tables


def _is_redundant_lecture_table(visual, atoms, material) -> bool:
    """Conservative same-source table dedup for lectures: keep the image whenever uncertain."""
    if not visual or visual.get("type") != "table":
        return False
    vid, page = visual["visual_id"], visual["page"]
    # Check visual description for any extra visual annotations (arrows, highlights, etc.).
    vis_desc = next((u.get("text", "") for u in material.get("units", ()) if u.get("unit_id") == vid), "")
    if vis_desc and _EXTRA_VISUAL_HINTS.search(vis_desc):
        return False
    page_table_visuals = [v for v in material.get("visuals", ())
                          if v.get("page") == page and v.get("type") == "table"]
    table_units = [u for u in material.get("units", ())
                   if u.get("page") == page and u.get("kind") == "table" and "<table" in u.get("text", "")]
    if not table_units or len(page_table_visuals) != len(table_units):
        return False
    vis_idx = next((i for i, v in enumerate(page_table_visuals) if v.get("visual_id") == vid), None)
    if vis_idx is None:
        return False
    source_unit = table_units[vis_idx]
    html_rows, html_cells = _html_table_cells(source_unit["text"])
    if html_rows < 2 or len(html_cells) < 4:
        return False
    # Target block must cite the SAME source table (visual_id or table unit_id) and reproduce its cells.
    candidate_blocks = [block for atom in atoms for block in atom.get("blocks", ())
                        if vid in block.get("evidence_ids", ()) or source_unit["unit_id"] in block.get("evidence_ids", ())]
    for block in candidate_blocks:
        for md_rows, md_text in _markdown_tables(block.get("markdown", "")):
            if md_rows < html_rows:
                continue
            compact_md = re.sub(r"\s+", "", md_text).casefold()
            matched = sum(1 for c in html_cells if re.sub(r"\s+", "", c).casefold() in compact_md)
            if matched / len(html_cells) >= 0.9:
                return True
    return False


def _figure_alt(visual, inputs, *, unverified=False):
    if unverified:
        return f"原图供核对（PDF 第 {visual['page']} 页，图意未核实）"
    if inputs.get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY:
        caption = " ".join((visual.get("caption") or "").split()).strip()
        damaged = inputs.get("clean_reading_labels") and "\ufffd" in caption
        if caption and not damaged and not re.fullmatch(r"p\d+-v\d+", caption, re.I):
            return caption[:120]
    return f"原文图示（PDF 第 {visual['page']} 页）"


def _section_tail_binding(visual_id, plan, atoms, paragraphs):
    """When uniquely one section owns visual_id, place it after that section's last body paragraph."""
    from .generation_render import _atomic_body

    owners = []
    for section in plan.get("sections", []):
        goal_ids = set((section.get("goal") or {}).get("required_figure_ids", ()))
        task_ids = {uid for t in section.get("tasks", [])
                    for uid in (*t.get("primary_unit_ids", ()), *t.get("shared_unit_ids", ()), *t.get("evidence_ids", ()))}
        if visual_id in goal_ids or visual_id in task_ids:
            owners.append(section)
    if len(owners) != 1:
        return None
    atom_keys = [t["atom_key"] for t in owners[0].get("tasks", [])]
    by_key = {a["atom_key"]: a for a in atoms}
    for key in reversed(atom_keys):
        atom = by_key.get(key)
        if not atom:
            continue
        for block in reversed(atom.get("blocks", [])):
            parts = [p.strip() for p in clean_image_markup(_atomic_body(block["markdown"])).split("\n\n")]
            for i in range(len(parts) - 1, -1, -1):
                p = parts[i]
                if p and not p.startswith(("#", "<!--")) and paragraphs.count(p) == 1:
                    return {
                        "anchor_sha256": sha256(p.encode("utf-8")).hexdigest(),
                        "anchor_index": paragraphs.index(p),
                        "binding": {"atom_key": key, "block_key": block["block_key"],
                                    "paragraph_index": i, "basis": "section_tail_fallback"},
                    }
    return None


def _explicit_block_binding(visual_id, visual, atoms, paragraphs):
    """Recover a missing marker only from an explicit citation and unique prose."""
    from .generation_render import _atomic_body

    matched = [(a["atom_key"], block) for a in atoms for block in a["blocks"]
               if visual_id in block["evidence_ids"]]
    if len(matched) != 1:
        return None
    atom, block = matched[0]
    parts = [p.strip() for p in clean_image_markup(_atomic_body(block["markdown"])).split("\n\n")]
    choices = [(i,p) for i,p in enumerate(parts) if p and not p.startswith(("#","<!--"))
               and paragraphs.count(p) == 1]
    title = (visual.get("caption") or "").strip()
    caption = re.search(r"(Figure|Table|图|表)\s*(\d+)", title, re.I)
    if caption and len(choices) > 1:
        label = r"(?:Table|表)" if caption[1].lower() in ("table", "表") else r"(?:Figure|Fig\.?|图)"
        pattern = re.compile(label + r"\s*" + caption[2] + r"(?!\d)", re.I)
        named = [(i, p) for i, p in choices if pattern.search(p)]
        panel = re.match(r"[\(（]([a-z])[\)）]", title, re.I)
        if named and panel:
            sub = re.compile(pattern.pattern + r"\s*[\(（]" + panel[1] + r"[\)）]", re.I)
            named = [(i, p) for i, p in named if sub.search(p)] or named
        choices = named or choices
    if not choices:
        return None
    # A single block explicitly cites this figure. Use its last paragraph
    # when there is no uniquely named caption, never a different block.
    i, paragraph = choices[-1]
    return {"anchor_sha256":sha256(paragraph.encode("utf-8")).hexdigest(),
            "binding":{"atom_key":atom,"block_key":block["block_key"],"paragraph_index":i,
                       "basis":"explicit_visual_citation"}}


def _source_page_binding(visual, material, atoms, paragraphs):
    """Use only the block that actually cites this page. Never guess across examples."""
    from .generation_render import _atomic_body

    units = {u["unit_id"] for u in material["units"] if u["page"] == visual["page"]
             and u["kind"] not in {"page_number", "header", "footer", "metadata"}}
    matches = [(a["atom_key"], b) for a in atoms for b in a["blocks"]
               if units.intersection(b["evidence_ids"])]
    if len(matches) != 1:
        return None
    atom, block = matches[0]
    parts = clean_image_markup(_atomic_body(block["markdown"])).split("\n\n")
    for i, part in reversed(list(enumerate(parts))):
        p = part.strip()
        if p and not p.startswith(("#", "<!--", ">", "$$")) and paragraphs.count(p) == 1:
            return {"anchor_sha256": sha256(p.encode("utf-8")).hexdigest(),
                    "anchor_index": paragraphs.index(p),
                    "binding": {"atom_key": atom, "block_key": block["block_key"],
                                "paragraph_index": i, "basis": "unique_source_page"}}
    return None


def _review_plan(rendered, inputs, plan, atoms, material, raw):
    lines = rendered["markdown"].split("\n")
    prefix = "phase-c-place"
    while f"<!-- {prefix}:" in rendered["markdown"]:
        prefix += "-"
    picks, blockers = {}, []
    required = {vid for row in plan["sections"] for vid in row.get("goal", {}).get("required_figure_ids", [])}
    for index, pick in _anchors(rendered["markdown"], material, atoms, grouped=True, accept_literal_ids=True,
                                allow_table_anchor=bool(inputs.get("grouped_figure_displays"))):
        if not pick:
            continue
        mode, visual, address = pick
        vid = visual["visual_id"]
        if vid in picks:
            continue
        token = f"<!-- {prefix}:{vid} -->"
        lines[index] = token
        picks[vid] = (token, mode, visual, address)
    hints = reader_text(rendered | {"markdown":"\n".join(lines)}, inputs)["markdown"]
    tokens = {pick[0] for pick in picks.values()}
    # The same projected lines supply the text and its positions. Preserve all
    # whitespace around a removed anchor, including consecutive blank lines.
    body = "\n".join(line for line in hints.split("\n") if line not in tokens).strip()+"\n"
    body_paragraphs = [part.strip() for part in body.split("\n\n")]
    anchors, previous, previous_index = {}, None, None
    sentinels = re.compile(rf"<!-- {prefix}:[A-Za-z0-9_-]+ -->")
    index_at = [i for i,p in enumerate(body_paragraphs) if p]
    hinted = [p.strip() for p in hints.split("\n\n") if p.strip() and not sentinels.fullmatch(p.strip())]
    aligned = hinted == [body_paragraphs[i] for i in index_at]
    ordinal = 0
    for part in hints.split("\n\n"):
        value = part.strip()
        if sentinels.fullmatch(value):
            if previous and not previous.startswith(("#", "<!--")) and previous in body_paragraphs:
                anchors[value] = (sha256(previous.encode("utf-8")).hexdigest(), previous_index)
        elif value:
            previous = value
            previous_index = index_at[ordinal] if aligned else None
            ordinal += 1
    closeout = inputs.get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY
    is_lecture = inputs.get("document_kind") == "lecture"
    # An explicit placement marker can survive a failed reading. Match only
    # that panel, never downgrade another panel on a partially readable page.
    unverified = set()
    if closeout and inputs.get("clean_reading_labels"):
        for record in material.get("visual_evidence", ()):
            page = record["page"]
            unverified.update((page, vid) for vid in record.get("degraded_page", {}).get("visual_ids", ()))
            unverified.update((page, item["visual_id"]) for item in record.get("payload", {}).get("items", ())
                              if item["status"] == "failed")
    result, omitted, coverage_limits, deduped_tables = [], [], [], []
    for vid, (token, mode, visual, address) in picks.items():
        if is_lecture and closeout and _is_redundant_lecture_table(visual, atoms, material):
            deduped_tables.append({"id": vid, "page": visual["page"], "reason": "LECTURE_TABLE_EQUIVALENT_IN_PROSE"})
            continue
        if token in anchors:
            digest, index = anchors[token]
            binding = {"anchor_index":index,"binding":{"atom_key":address[0],"block_key":address[1],
                       "basis":"verified_marker_and_paragraph"}} if index is not None and inputs.get("grouped_figure_displays") else {}
            if inputs.get("grouped_figure_displays") and not binding:
                matches=[p for p in body_paragraphs if sha256(p.encode("utf-8")).hexdigest()==digest]
                if len(matches)!=1:
                    continue
            result.append({"id":vid, "page":visual["page"], "required":vid in required,
                    "anchor_sha256":digest, **binding,
                    "alt":_figure_alt(visual, inputs, unverified=(visual["page"], vid) in unverified),
                    **({"visual_id":vid} if mode == "single" else {})})
    references = {v["visual_id"]: v for v in material.get("reference_visuals", ())}
    catalog = references | {v["visual_id"]: v for v in material.get("visuals", ())}
    required.update(references)
    from .generation_workflow_v4 import SHARED_FIGURE_POLICY
    if inputs.get("figure_binding_policy") == SHARED_FIGURE_POLICY and inputs.get("document_kind") == "paper":
        # A writer can cite a second panel that the outline did not anticipate.
        # Place a uniquely cited plot alongside its paragraph, never every table.
        cited = [uid for atom in atoms for block in atom["blocks"] for uid in block["evidence_ids"]]
        required.update(k for k, v in catalog.items() if v["type"] in {"image", "chart"} and cited.count(k) == 1)
    deduped_ids = {row["id"] for row in deduped_tables}
    for vid in sorted(required-{row["id"] for row in result}-deduped_ids):
        visual = catalog.get(vid)
        if is_lecture and closeout and _is_redundant_lecture_table(visual, atoms, material):
            deduped_tables.append({"id": vid, "page": visual["page"], "reason": "LECTURE_TABLE_EQUIVALENT_IN_PROSE"})
            continue
        if inputs.get("grouped_figure_displays") and visual:
            binding = _explicit_block_binding(vid, visual, atoms, body_paragraphs)
            if binding is None and closeout and vid in references and inputs.get("preserve_planned_blocks"):
                binding = _source_page_binding(visual, material, atoms, body_paragraphs)
            # A section can contain several unrelated worked examples. Its last
            # paragraph is not evidence for a missing illustration marker.
            if binding is None and closeout and not inputs.get("retain_readable_sections"):
                binding = _section_tail_binding(vid, plan, atoms, body_paragraphs)
            if binding is not None:
                alt = _figure_alt(visual, inputs, unverified=vid in references or (visual["page"], vid) in unverified)
                result.append({"id":vid, "page":visual["page"], "required":True,
                               "visual_id":vid, "alt":alt, **binding})
                continue
        if closeout:
            omitted.append({"id": vid, "page": visual["page"] if visual else None, "reason": "FIGURE_PLACEMENT_OMITTED"})
        else:
            blockers.append({"id":vid, "required":True, "reason":"FIGURE_PLACEMENT_MISSING"})
    if inputs.get("document_kind") == "paper":
        # Do not infer completeness from MinerU IDs, even when captions have
        # been found. A reviewed figure-to-caption mapping is still needed.
        scan = numbered_pdf_inventory(raw)
        if closeout:
            coverage_limits.append({"id": "paper-inventory", "reason": "PAPER_FIGURE_COVERAGE_UNVERIFIED",
                                    "detected_count": len(scan["numbered_caption_candidates"]),
                                    "placed_count": len(result)})
        else:
            blockers.append({"id":"paper-inventory","required":True,"reason":"PAPER_FIGURE_INVENTORY_REVIEW_REQUIRED"})
        return body, result, blockers, scan["numbered_caption_candidates"], omitted, coverage_limits, deduped_tables
    return body, result, blockers, [], omitted, coverage_limits, deduped_tables


def prepare_managed_note(service, parser, rendered, inputs, plan, atoms, material, *, job_id, target):
    from .parsing.pdf_assets import save_image

    raw = read_pdf_snapshot(service, material)
    source = {key:material[key] for key in ("file_id","revision_id","view_id","material_hash")}
    source["pdf_sha256"] = sha256(raw).hexdigest()
    if source["pdf_sha256"] != material["content_sha256"]:
        raise KnowledgeError("FIGURE_SOURCE_INVALID","固定 PDF 指纹与解析材料不符。",409)
    text, items, blockers, inventory, omitted, coverage_limits, deduped_tables = _review_plan(
        rendered, inputs, plan, atoms, material, raw)
    if inputs.get("figure_crop_policy") == "fixed-page-region-v1":
        catalog = {v["visual_id"]: v for v in (*material.get("reference_visuals", ()), *material.get("visuals", ()))}
        if inputs.get("document_kind") == "lecture" and inputs.get("grouped_figure_displays"):
            _group_lecture_figures(items, catalog, material.get("visual_evidence", ()))
        for item in items:
            visual = catalog.get(item.get("visual_id"))
            if visual and visual["page"] == item["page"]:
                if inputs.get("document_kind") == "lecture" and _diagram_above_tables(visual, catalog.values()):
                    # Use the existing full-page path. A successful archive lookup
                    # would still cut off the diagram's destinations.
                    item.pop("visual_id")
                    continue
                box = _local_figure_box(visual, catalog.values())
                if box is not None:
                    item["fallback_box"] = box
    def load_crop(row):
        # save_image checks the fixed view's local crop before needing a live parser.
        return save_image(service, parser, material["file_id"], material["view_id"], row["visual_id"])[0]
    closeout = inputs.get("delivery_policy") == CLOSEOUT_DELIVERY_POLICY
    prepared = prepare_delivery(service, raw, source, target, job_id, text, items, mineru_crop=load_crop,
                                display_policy=DISPLAY_POLICY if inputs.get("grouped_figure_displays") else None,
                                strip_dangling=bool(closeout and omitted))
    out = {"prepared": prepared, "blockers": blockers, "paper_inventory": inventory}
    if omitted:
        out["omitted_figures"] = omitted
    if coverage_limits:
        out["coverage_limits"] = coverage_limits
    if deduped_tables:
        out["deduped_tables"] = deduped_tables
    return out


def _known_box(row):
    b = row.get("bbox_candidate")
    if (row.get("type") != "page_verification" and isinstance(b, list) and len(b) == 4
            and all(type(v) in (int, float) for v in b)
            and 0 <= b[0] < b[2] <= 1000 and 0 <= b[1] < b[3] <= 1000
            and max(b) > 1):
        return b
    return None


def _same_block(a, b):
    left, right = a.get("binding") or {}, b.get("binding") or {}
    return all(left.get(k) and left[k] == right.get(k) for k in ("atom_key", "block_key"))


def _group_lecture_figures(items, catalog, evidence):
    """Preserve evidence IDs and paragraph bindings while sharing a printed figure."""
    selected = {i["visual_id"]: i for i in items if i.get("visual_id")}
    for record in evidence:
        # A single slide can be split into panels, labels and a legend. With one
        # shared reading location, show the original slide once. Independent
        # anchors still need their own crops. Never invent a panel citation.
        observed = (record.get("payload") or {}).get("items", ())
        ids = record.get("source_locations") or [v["visual_id"] for v in observed]
        if len(ids) > 1:
            picks = [selected[k] for k in ids if k in selected]
            # Small fragments separated by labels need their common context.
            # The delivery layer displays identical original pages once while
            # retaining every binding and the corresponding source addresses.
            boxes = [_known_box(catalog.get(k, {})) for k in ids]
            fragments = all(b and (b[2]-b[0]) * (b[3]-b[1]) < 40000 for b in boxes)
            if (picks and all(catalog.get(k, {}).get("type") in ("image", "chart")
                              and catalog[k]["page"] == record["page"] for k in ids)
                    and (fragments or all(_same_block(picks[0], x) and x.get("anchor_sha256")
                            and x["anchor_sha256"] == picks[0].get("anchor_sha256") for x in picks))):
                for item in picks:
                    item.pop("visual_id")
                continue
        panels = (record.get("source_description") or {}).get("panels", ())
        if len(panels) != 2:
            continue
        # A single selection may still refer to one half of the same captioned
        # comparison. Expand its crop, never invent a second citation.
        ids = [p["visual_id"] for p in panels]
        picked = [selected[key] for key in ids if key in selected]
        if (not picked or ids[0] == ids[1]
                or any(catalog.get(k, {}).get("page") != record["page"] for k in ids)
                or any(i["page"] != record["page"] for i in picked)):
            continue
        if len(picked) == 2 and (not _same_block(*picked)
                or any(type(i.get("anchor_index")) is not int for i in picked)
                or abs(picked[0]["anchor_index"] - picked[1]["anchor_index"]) > 1):
            continue
        left, right = (_known_box(catalog[k]) for k in ids)
        if not left or not right:
            continue
        # Retain labels at the outer edges of a source-described left/right pair.
        box = [max(0, min(left[j], right[j]) - 10) / 1000 for j in (0, 1)]
        box += [min(1000, max(left[j], right[j]) + 10) / 1000 for j in (2, 3)]
        for item in picked:
            item.pop("visual_id")
            item.update(box=box, paired_panel=True)

    for vid, item in selected.items():
        visual = catalog[vid]
        if not item.get("visual_id") or not _diagram_above_tables(visual, catalog.values()):
            continue
        # The full slide will already display adjacent tables cited in this block.
        x0, y0, x1, y1 = _known_box(visual)
        for tid, table in selected.items():
            if (catalog[tid]["type"] != "table" or table["page"] != item["page"]
                    or not _same_block(item, table)):
                continue
            box = _known_box(catalog[tid])
            if (box and max(x0, box[0]) - min(x1, box[2]) <= 10
                    and max(y0, box[1]) - min(y1, box[3]) <= 10):
                table.pop("visual_id", None)


def _diagram_above_tables(visual, page_visuals):
    """Keep the slide when a diagram ends at multiple side-by-side tables."""
    box = _known_box(visual)
    if not box or visual.get("type") not in {"image", "chart"}:
        return False
    left, _, right, bottom = box
    spans = []
    for other in page_visuals:
        if other["page"] != visual["page"] or other.get("type") != "table":
            continue
        table = _known_box(other)
        # Allow 1% of page height for whitespace or bounding-box rounding.
        if table and abs(table[1] - bottom) <= 10 and max(left, table[0]) < min(right, table[2]):
            spans.append((table[0], table[2]))
    # Two disjoint spans rule out duplicate/nested detections of one table.
    return len(spans) >= 2 and min(r for _, r in spans) <= max(l for l, _ in spans)


def _local_figure_box(visual, page_visuals):
    """MinerU's normalized candidate locates a reviewable crop on the pinned page."""
    b = _known_box(visual)
    if b is None:
        return None
    x0, y0, x1, y1 = b
    # Retain adjacent axis labels and panel letters without including the neighboring panel.
    dx, dy = (x1-x0)/8, (y1-y0)/8
    left, top, right, bottom = max(0,x0-dx), max(0,y0-dy), min(1000,x1+dx), min(1000,y1+dy)
    for other in page_visuals:
        if other["page"] != visual["page"]:
            continue
        ob = _known_box(other)
        if ob is None:
            continue
        l,t,r,bottom_edge = ob
        if max(y0,t) < min(y1,bottom_edge):
            if r <= x0: left = max(left,(x0+r)/2)
            if l >= x1: right = min(right,(x1+l)/2)
        if max(x0,l) < min(x1,r):
            if bottom_edge <= y0: top = max(top,(y0+bottom_edge)/2)
            if t >= y1: bottom = min(bottom,(y1+t)/2)
    return [n/1000 for n in (left,top,right,bottom)]


def figure_result(record, review):
    result = finish_delivery(record["prepared"], review)
    if record["blockers"]:
        return result | {"generation_state":"draft","save_state":"blocked","delivery":None,
                         "unresolved":result.get("unresolved", [])+record["blockers"]}
    return result


def public_inspection(record):
    prep = record["prepared"]
    return {"review_sha256": prep["review_sha256"], "prepared_sha256": prep["prepared"]["prepared_sha256"],
            "paragraphs": [{"sha256":sha256(part.strip().encode("utf-8")).hexdigest(),"preview":part.strip()[:180],
                            "index":i} for i,part in enumerate(prep["text"].split("\n\n")) if part.strip()],
            "markdown":prep["preview"], "unresolved":record["blockers"], "paper_inventory":record["paper_inventory"],
            "figures":[{k:v for k,v in row.items() if k != "asset"} |
                {"sha256":row["asset"]["sha256"]} for row in prep["prepared"]["figures"]]}


def inspection_bytes(service, record, figure_id):
    row = next((row for row in record["prepared"]["prepared"]["figures"] if row["id"] == figure_id),None)
    if row is None:
        raise KnowledgeError("FIGURE_ASSET_MISSING","找不到这张待审图片。",404)
    mime = {"jpg":"image/jpeg","png":"image/png","webp":"image/webp"}
    return frozen_asset_bytes(service, row["asset"]), mime[row["asset"]["ext"]]


def replay_managed(service, rendered, inputs, delivery, *, target, material):
    base=reader_text(rendered, inputs)
    source=delivery["source"]
    if target != delivery["target"] or source["pdf_sha256"] != material["content_sha256"] or any(source[k]!=material[k] for k in (
            "file_id","revision_id","view_id","material_hash")):
        raise KnowledgeError("FIGURE_DELIVERY_CHANGED","图文成稿与目标或来源不符。",409)
    final=assemble_figure_layout(base["markdown"], delivery["figures"],delivery_id=delivery["delivery_id"],
                                 display_policy=delivery.get("display_policy"))
    if delivery.get("strip_dangling"):
        final = strip_dangling_figure_refs(final)
    verify_managed_delivery(service,delivery,final)
    return base | {"markdown":final,"manifest":base["manifest"] | {
        "markdown_sha256":sha256(final.encode("utf-8")).hexdigest(),"figure_delivery":delivery}}


def reconcile_inventory(service, parser, current, material, request):
    """Local verified inventory/placement corrections before the single visual audit."""
    old=current["prepared"]
    if old["review_sha256"] != request["review_sha256"]:
        raise KnowledgeError("FIGURE_REVIEW_STALE","图表计划基于过期候选。",409)
    raw=read_pdf_snapshot(service,material)
    catalog={row["visual_id"]:row for row in material.get("visuals",[]) if row["type"]!="page_verification"}
    known={key: row["page"] for key,row in catalog.items()}
    scope=material.get("source_scope") or {"page_start":1,"page_end":material["page_count"]}
    expected={row["id"]:row["page"] for row in current["paper_inventory"]}
    wanted={row["id"]:dict(row) for row in request["figures"]}
    if len(wanted)!=len(request["figures"]):
        raise KnowledgeError("FIGURE_SOURCE_INVALID","图表标识重复。",422)
    for key,row in wanted.items():
        if row.get("logical_table_id") is None:
            row.pop("logical_table_id", None)
        elif (not old.get("display_policy") or key not in catalog or catalog[key]["type"]!="table"):
            raise KnowledgeError("FIGURE_SOURCE_INVALID","只有已登记、逐片核对的同一跨页表可以成组。",422)
        if not scope["page_start"] <= row["page"] <= scope["page_end"]:
            raise KnowledgeError("FIGURE_SOURCE_INVALID","图表超出已冻结的原文页范围。",422)
        if row.get("visual_id") and (known.get(row["visual_id"])!=row["page"] or row.get("box") is not None):
            raise KnowledgeError("FIGURE_SOURCE_INVALID","原裁 ID 或截图方式与原页不符。",422)
        if key in known and row["page"] != known[key]:
            raise KnowledgeError("FIGURE_SOURCE_INVALID","必留图的来源页不能更换。",422)
        if key in expected and row["page"] != expected[key]:
            raise KnowledgeError("FIGURE_SOURCE_INVALID","论文图表编号的对应页不一致。",422)
    if (expected and not request["inventory_complete"]) or not set(expected) <= wanted.keys():
        raise KnowledgeError("PAPER_FIGURE_INVENTORY_REVIEW_REQUIRED","论文图表必须对照原文清单保齐。",409)
    if any(row["id"]=="paper-inventory" for row in current["blockers"]) and not request["inventory_complete"]:
        raise KnowledgeError("PAPER_FIGURE_INVENTORY_REVIEW_REQUIRED","需核对含无编号实质图表的原文清单。",409)
    original_required={row["id"] for row in old["prepared"]["figures"] if row.get("required")}
    missing_required={row["id"] for row in current["blockers"] if row["reason"]=="FIGURE_PLACEMENT_MISSING"}
    required=set(expected)|original_required|missing_required
    if not required<=wanted.keys():
        raise KnowledgeError("FIGURE_PLACEMENT_MISSING","不能把已有必留图从计划里删除。",409)
    for key in required:
        wanted[key]["required"]=True
    def load_crop(row):
        from .parsing.pdf_assets import save_image
        return save_image(service,parser,material["file_id"],material["view_id"],row["visual_id"])[0]
    new=prepare_delivery(service,raw,old["prepared"]["source"],old["target"],old["delivery_id"],old["text"],
                         list(wanted.values()),mineru_crop=load_crop,display_policy=old.get("display_policy"))
    residual=[row for row in current["blockers"] if row.get("kind")=="text"]
    return {"prepared":new,"blockers":residual,"paper_inventory":current["paper_inventory"]}


def body_issues(state):
    repaired={(row["atom_key"],row["block_key"]) for row in state.get("repair",{}).get("ledger",[])
              if row.get("status") == "adopted"}
    return [{"id": issue["atom_key"]+"/"+issue["location"],"reason":issue["rule_id"]} for issue in
            state.get("review",{}).get("issues",[]) if issue["rule_id"] not in {"style","auxiliary_citation"}
            and (issue["severity"]=="blocker" or issue["rule_id"] in {
                "needs_source","missing_learning_goal","factual_error","essential_condition"})
            and (issue["atom_key"],issue["location"]) not in repaired]


