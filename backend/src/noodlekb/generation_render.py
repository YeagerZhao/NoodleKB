"""Deterministically assemble verified Atoms, binding citations in program code."""
import hashlib
import re

from .generation_contracts import Atom, canonical_hash, checked_atom, checked_plan, rejected
from .generation_delivery import (PARTIAL_STATUS, actual_evidence_ids, checked_delivery_atom,
                                  checked_section_failures, delivery_gaps, failed_atom_keys)
from .source_refs import make_source_ref


def render_note(plan, atoms, material, *, failures=None, advisory=False):
    plan = checked_plan(plan, material)
    if plan.get("version") == "section-first-v2":
        return _render_sections(plan, atoms, material, failures, advisory)
    if failures is not None and failures != []:
        rejected("GENERATION_INVALID_SECTION_FAILURE", "历史逐 Atom 模式不提供小节部分交付。")
    by_key = {a["atom_key"]: a for a in atoms}
    if len(by_key) != len(atoms) or set(by_key) != {a["atom_key"] for a in plan["atoms"]}:
        rejected("GENERATION_INCOMPLETE_ATOMS", "组装必须具有全部计划 Atom，且不能重复或新增。")
    units = {u["unit_id"]: u for u in material["units"]}
    lines = ["# " + plan["title"], "", "本笔记按完整课件的概念组织；各段出处固定到原文修订与解析视图。", "", "## 快速导航", ""]
    lines.extend("- " + item["title"] for item in plan["atoms"])
    lines.append("")
    adopted, refs = [], []
    for atom_plan in plan["atoms"]:
        supplied = by_key[atom_plan["atom_key"]]
        body = {key: supplied[key] for key in Atom.model_fields if key in supplied}
        atom = checked_atom(body, atom_plan, material)
        digest = canonical_hash(atom)
        if supplied.get("result_sha256", digest) != digest:
            rejected("GENERATION_ATOM_HASH_MISMATCH", "持久 Atom 与成功产物指纹不一致。")
        adopted_atom = {"atom_key": atom["atom_key"], "result_sha256": digest,
                        "evidence_ids": list(atom_plan["evidence_ids"])}
        if "result_id" in supplied:
            adopted_atom["result_id"] = supplied["result_id"]
        adopted.append(adopted_atom)
        lines.extend(["## " + atom["title"], ""])
        for block in atom["blocks"]:
            citations = []
            pages = sorted({units[key]["page"] for key in block["evidence_ids"]})
            for page in pages:
                ref = make_source_ref(material["file_id"], material["revision_id"], material["view_id"], {"page": page})
                if ref not in refs:
                    refs.append(ref)
                citations.append(f"[原文 PDF 第 {page} 页]({ref})")
            lines.extend([block["markdown"].strip(), "", " ".join(citations), ""])
    if plan["omissions"]:
        lines.extend(["## 原文处理说明", ""])
        # JSONB objects do not preserve insertion order. Source units are a
        # frozen ordered list, so all entry paths render the same bytes.
        for key in units:
            if key not in plan["omissions"]:
                continue
            reason = plan["omissions"][key]
            page = units[key]["page"]
            lines.append(f"- PDF 第 {page} 页 `{key}`：{reason}")
        lines.append("")
    markdown = "\n".join(lines).rstrip() + "\n"
    source = {key: material[key] for key in ("file_id", "revision_id", "view_id", "material_hash")}
    manifest = {"version": "generation-v1", "source": source, "atoms": adopted,
                "markdown_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest()}
    return {"markdown": markdown, "manifest": manifest, "refs": refs,
            "source_scope": material.get("source_scope") or {"page_start": 1, "page_end": material["page_count"]}}


def mark_factual_uncertainty(rendered, issues):
    """Preserve readable prose and flag only unresolved factual findings."""
    keys = sorted({row["id"].split("/", 1)[0] for row in issues if row["reason"] == "factual_error"})
    if not keys:
        return rendered
    manifest = rendered["manifest"]
    delivery = manifest.get("delivery", {"status": PARTIAL_STATUS, "placeholders": []})
    delivery = delivery | {"advisory": {"status": "unresolved", "atom_keys": keys}}
    return rendered | {"manifest": manifest | {"delivery": delivery}}


def render_advisory_notice(rendered, review, repair):
    """Mark unresolved blockers in the final copy without changing the reviewed draft."""
    report = review.get("report") or {}
    blocked = {issue["atom_key"] for issue in report.get("issues", []) if issue["severity"] == "blocker"}
    repair = repair or {}
    if repair.get("status") == "adopted":
        blocked.discard(repair["atom_key"])
    keys = [atom["atom_key"] for atom in rendered["manifest"]["atoms"] if atom["atom_key"] in blocked]
    if not keys:
        return rendered
    labels = "、".join(f"`{key}`" for key in keys)
    failed = repair.get("status") == "failed"
    text = "修订未成功，保留初稿。" if failed else "本轮保留初稿，待进一步核对。"
    header, separator, body = rendered["markdown"].partition("\n\n")
    markdown = header + separator + f"> 审阅待解决：{labels}。{text}\n\n" + body
    manifest = rendered["manifest"]
    delivery = manifest.get("delivery", {"status": PARTIAL_STATUS, "placeholders": []})
    delivery = delivery | {"advisory": {"status": "repair_failed" if failed else "unresolved", "atom_keys": keys}}
    manifest = manifest | {"delivery": delivery, "markdown_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest()}
    return rendered | {"markdown": markdown, "manifest": manifest}


_TITLE_SPACING = re.compile(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])[ \t]+(?=[\u4e00-\u9fff])")


def repeats_reader_title(line, title):
    """Match a standalone bold title, allowing only spacing at Chinese/Latin boundaries."""
    if not line.startswith("**") or not line.endswith("**") or re.search(r"[$`\\]", title):
        return False
    return _TITLE_SPACING.sub("", line[2:-2]) == _TITLE_SPACING.sub("", title)


def _atomic_body(markdown):
    """Make the frozen outline the only source of reader ATX headings."""
    from .generation_reading_export import FENCE, MATH_MARKUP

    fence = None
    math = False
    lines = []
    for line in markdown.splitlines():
        match = FENCE.match(line) if not math else None
        if match:
            run = match.group(1)
            if fence is None:
                fence = run
            elif fence[0] == run[0] and len(run) >= len(fence) and not line[match.end():].strip():
                fence = None
            lines.append(line)
            continue
        if fence is None:
            delimiters = MATH_MARKUP.findall(line)
            if len(delimiters) % 2:
                math = not math
            if not math and not delimiters:
                heading = re.match(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$", line)
                if heading:
                    text = re.sub(r"[ \t]+#+$", "", heading[1])
                    line = "**" + text.strip() + "**"
        lines.append(line)
    return "\n".join(lines)


_NON_LITERAL = {"visual_evidence", "source_figure_description", "visual_reference",
                "page_number", "header", "footer", "metadata"}


def fallback_block(task, block_key, material):
    """Keep a literal, attributed excerpt, never a claim with repaired-by-guess citations."""
    heading = material.get("atomic_reader_sections", {}).get(task["atom_key"], {}).get(block_key, {})
    terms = set(re.findall(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}",
                           (heading.get("title", "") + " " + heading.get("focus", "")).lower()))
    primary = set(task["primary_unit_ids"])
    choices = [u for u in material["units"] if u["unit_id"] in primary and u["kind"] not in _NON_LITERAL
               and re.search(r"\w", u["text"]) and not re.search(r"noodlekb:|noodlekb-block:|\x00", u["text"], re.I)]
    if not choices:
        # A visual-only section has no quotable source text. Keep the verified
        # page pointer so one bad response cannot erase neighbouring prose.
        for unit in material["units"]:
            if unit["unit_id"] in primary and unit["kind"] in {
                    "visual_reference", "visual_evidence", "source_figure_description"}:
                return {"block_key": block_key, "evidence_ids": [unit["unit_id"]],
                        "markdown": f"> 本节写作未完成，请核对 PDF 第 {unit['page']} 页原图。"}
        return None
    keys = task["block_keys"]
    start = keys.index(block_key) * len(choices) // len(keys)
    unit = max(choices[start:] + choices[:start],
               key=lambda u: sum(term in u["text"][:1200].lower() for term in terms))
    text = unit["text"].strip()
    excerpt = text[:1200] + ("…" if len(text) > 1200 else "")
    body = f"> 本节写作未完成，以下为本章 PDF 第 {unit['page']} 页的原文摘录。\n\n"
    body += "\n".join("    " + line for line in excerpt.splitlines())
    return {"block_key": block_key, "markdown": body, "evidence_ids": [unit["unit_id"]]}


def _render_sections(plan, atoms, material, failures, advisory):
    """Read layout from sections, but adopt the actual immutable Atom bodies."""
    from .generation_planning import SectionAtom, SECTION_MANIFEST_VERSION, compiled_atoms

    atom_plans = compiled_atoms(plan)
    by_key = {atom["atom_key"]: atom for atom in atoms}
    failures = checked_section_failures(plan, material, failures, [atom["atom_key"] for atom in atoms])
    failed = failed_atom_keys(failures)
    if len(by_key) != len(atoms) or set(by_key) != {a["atom_key"] for a in atom_plans} - failed:
        rejected("GENERATION_INCOMPLETE_ATOMS", "组装必须具有全部成功计划 Atom，且不能重复或新增。")
    placeholders = {failure["atom_keys"][0]: failure for failure in failures}
    units = {unit["unit_id"]: unit for unit in material["units"]}
    plans = {atom["atom_key"]: atom for atom in atom_plans}
    lines = ["# " + plan["title"], "", "本笔记按完整课件的学习问题组织；各段出处固定到原文修订与解析视图。",
             "", "## 快速导航", ""]
    lines.extend("- " + section["title"] for section in plan["sections"])
    lines.append("")
    adopted, refs, sections, unresolved = [], [], [], []
    for section in plan["sections"]:
        reader_sections = material.get("atomic_reader_sections")
        lines.extend(["## " + section["title"], ""])
        if reader_sections is None:
            lines.extend([section["question"], ""])
        keys = [task["atom_key"] for task in section["tasks"]]
        sections.append({key: section[key] for key in ("section_key", "title", "question", "requires_sections")}
                        | {"atom_keys": [key for key in keys if key not in failed]})
        for key in keys:
            if key in placeholders:
                failure = placeholders[key]
                retain = material.get("retain_readable_sections")
                if retain:
                    pages = "、".join(map(str, failure["pages"]))
                    lines.extend([f"> 本节写作未完成，以下保留可用原文片段。请参照 PDF 第 {pages} 页。", ""])
                else:
                    lines.extend(["### 待补", "", "未能可靠完成：" +
                                  "、".join(plans[missing]["title"] for missing in failure["atom_keys"]) + "。", ""])
                citations = []
                for page in failure["pages"]:
                    ref = make_source_ref(material["file_id"], material["revision_id"], material["view_id"], {"page": page})
                    if ref not in refs:
                        refs.append(ref)
                    citations.append(f"[待补原文 PDF 第 {page} 页]({ref})")
                lines.extend([" ".join(citations), ""])
                if material.get("preserve_planned_blocks") and reader_sections is not None:
                    for missing in failure["atom_keys"]:
                        for name in plans[missing]["block_keys"]:
                            heading = reader_sections[missing].get(name)
                            if heading:
                                lines.extend(["### " + heading["title"], ""])
                            excerpt = fallback_block(plans[missing], name, material)
                            lines.extend([excerpt["markdown"] if excerpt else
                                          "> 无法提取可靠正文，请查阅上方标注的原文页。", ""])
                else:
                    _append_primary_excerpts(lines, failure, plans, units, literal_only=retain)
            if key in failed:
                continue
            supplied, atom_plan = by_key[key], plans[key]
            body = {field: supplied[field] for field in SectionAtom.model_fields if field in supplied}
            check = checked_delivery_atom if advisory else checked_atom
            atom = check(body, atom_plan, material)
            digest = canonical_hash(atom)
            if supplied.get("result_sha256", digest) != digest:
                rejected("GENERATION_ATOM_HASH_MISMATCH", "持久 Atom 与成功产物指纹不一致。")
            entry = {"atom_key": key, "result_sha256": digest,
                     "evidence_ids": actual_evidence_ids(atom, atom_plan) if advisory else list(atom_plan["evidence_ids"])}
            if "result_id" in supplied:
                entry["result_id"] = supplied["result_id"]
            adopted.append(entry)
            if len(keys) > 1:
                lines.extend(["### " + atom["title"], ""])
            for block in atom["blocks"]:
                marker = f"<!-- noodlekb-block:{section['section_key']}/{key}/{block['block_key']} -->"
                citations = []
                for page in sorted({units[unit_id]["page"] for unit_id in block["evidence_ids"]}):
                    ref = make_source_ref(material["file_id"], material["revision_id"], material["view_id"], {"page": page})
                    if ref not in refs:
                        refs.append(ref)
                    citations.append(f"[原文 PDF 第 {page} 页]({ref})")
                heading = (reader_sections[key].get(block["block_key"]) if reader_sections is not None else None)
                if heading is not None:
                    lines.extend(["### " + heading["title"], ""])
                body = block["markdown"].strip()
                if reader_sections is not None:
                    body = _atomic_body(body)
                    if heading:
                        first, _, rest = body.partition("\n")
                        if first.strip() == "**" + heading["title"] + "**" and rest.strip():
                            body = rest.lstrip("\n")
                lines.extend([marker, body, "", " ".join(citations), ""])
            if advisory:
                gap = delivery_gaps(atom, atom_plan)
                if gap is not None:
                    unresolved.append(gap)
    if failures or unresolved:
        lines[0] += "（部分覆盖）"
        lines[2] = ("本笔记包含可用初稿。待补位置标明缺项，并附固定原页供回读。"
                    if unresolved else "本笔记部分覆盖课件。待补小节保留原文摘录和固定原页供回读。")
    if plan["omissions"]:
        lines.extend(["## 原文处理说明", ""])
        for key in units:
            if key in plan["omissions"]:
                lines.append(f"- PDF 第 {units[key]['page']} 页 `{key}`：{plan['omissions'][key]}")
        lines.append("")
    markdown = "\n".join(lines).rstrip() + "\n"
    source = {key: material[key] for key in ("file_id", "revision_id", "view_id", "material_hash")}
    manifest = {"version": SECTION_MANIFEST_VERSION, "source": source, "atoms": adopted,
                "sections": sections, "markdown_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest()}
    if failures or unresolved:
        manifest["delivery"] = {"status": PARTIAL_STATUS, "placeholders": failures}
        if unresolved:
            manifest["delivery"]["unresolved"] = unresolved
    return {"markdown": markdown, "manifest": manifest, "refs": refs,
            "source_scope": material.get("source_scope") or {"page_start": 1, "page_end": material["page_count"]}}

def _append_primary_excerpts(lines, failure, tasks, units, *, literal_only=False):
    primary = {unit_id for key in failure["atom_keys"] for unit_id in tasks[key]["primary_unit_ids"]}
    # Keep a useful, bounded slice of literal original text and link all
    # planned pages above. Indentation prevents source text from making links.
    remaining = 1200
    for unit_id, unit in units.items():
        if unit_id not in primary or (literal_only and unit["kind"] in _NON_LITERAL):
            continue
        content = unit["text"]
        excerpt = content[:remaining]
        if len(excerpt) < len(content):
            excerpt += "…"
        lines.extend([f"PDF 第 {unit['page']} 页原文摘录", ""])
        lines.extend("    " + line for line in excerpt.splitlines())
        lines.append("")
        remaining -= len(content)
        if remaining <= 0:
            break
