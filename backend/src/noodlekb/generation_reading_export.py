"""Project assembled note to a prose-first reader copy and source appendix.

The frozen canonical note remains available and unmodified. We do not invent or
rewrite substantive claims at export; prose belongs to the writing step.
"""
import hashlib
import re

LEGACY_READER_POLICY = "standalone-reading-markdown-v1"
READER_POLICY = "standalone-reading-markdown-v2"
CLEAN_READER_POLICY = "standalone-reading-markdown-v3"

SOURCE = re.compile(r"\[(?:待补)?原文 PDF 第 (\d+) 页\]\((noodlekb://[^)\s]+)\)")
MARKER = re.compile(r"^\s*\\?<!--\s*noodlekb-block:.*?-->\s*$")
RAW_ID = r"`?p\d+-(?:[bv]\d+|page-verification)`?"
ID_GROUP = re.compile(r"(?:\[\s*(?:"+RAW_ID+r")(?:\s*[,，、;；]\s*"+RAW_ID+r")*\s*\]|[（(]\s*(?:"+RAW_ID+r")(?:\s*[,，、;；]\s*"+RAW_ID+r")*\s*[）)])")
MATH_MARKUP = re.compile(r"(?<!\\)\$\$|(?<!\\)\\\[|(?<!\\)\\\]")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
TRACKING = re.compile(r"原文块|审阅|初稿|复核|待补|视觉核对|OCR|提取|解析|p\d+-(?:[bv]\d+|page-verification)", re.I)
TRAILING_ENTITY = re.compile(r"(?:\s|&(?:#x20|#32|nbsp);)+$", re.I)


def has_reader_body(markdown):
    """Labels, image markers and source links alone cannot replace teaching text."""
    from .generation_figure_delivery import clean_image_markup

    for raw in clean_image_markup(markdown).splitlines():
        line = ID_GROUP.sub("", SOURCE.sub("", raw)).strip()
        if not line or line.startswith(("#", "<!--", "![")):
            continue
        if line.strip(" >*。.：:") in {"待补", "待补充", "暂无内容", "略", "TODO", "TBD"}:
            continue
        if re.search(r"\w", line):
            return True
    return False


def export_reading(markdown: str, pdf_link: str, *, clean_status=False, review_sections=(),
                   omit_notices=False, show_factual_warning=False, preserve_blocks=False,
                   clean_reading_labels=False) -> tuple[str, str]:
    groups: dict[str, dict[int, str]] = {}
    current = "导读"
    result: list[str] = []
    appendix = False
    gap = False
    missing_sections = []
    navigation = False
    fence = None
    math = False
    warned = set()
    raw_lines = markdown.splitlines()
    for i, line in enumerate(raw_lines):
        if i == 0 and clean_status and line.startswith("# "):
            line = line.removesuffix("（部分覆盖）")
        marker = FENCE.match(line)
        if marker and not math and not appendix and not gap:
            run = marker.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and line[len(run):].strip() == "":
                fence = None
            result.append(line)
            continue
        if fence is not None:
            result.append(line)
            continue
        if not appendix and not gap:
            delimiters = MATH_MARKUP.findall(line)
            if delimiters or math:
                if len(delimiters) % 2:
                    math = not math
                result.append(line)
                continue
        if re.match(r"^##\s+原文处理说明\s*$", line):
            appendix = True
        if appendix:
            continue
        match = re.match(r"^##\s+(.+)$", line)
        if match:
            current = match.group(1).strip()
            navigation = current in {"快速导航", "目录", "阅读导航"}
            gap = False
        if navigation:
            continue
        links = list(SOURCE.finditer(line))
        for link in links:
            groups.setdefault(current, {})[int(link.group(1))] = link.group(2)
        if links and not SOURCE.sub("", line).strip():
            continue
        if MARKER.match(line):
            gap = False
            # Only a planned subheading followed by its block marker can own a
            # repeated title. Keep the signed evidence and legacy exports intact.
            if (clean_reading_labels and i >= 2 and i + 1 < len(raw_lines)
                    and raw_lines[i-2].startswith("### ") and not raw_lines[i-1].strip()):
                from .generation_render import repeats_reader_title
                if repeats_reader_title(raw_lines[i+1], raw_lines[i-2][4:]):
                    following = next((raw_lines[j] for j in range(i+2, len(raw_lines))
                                      if raw_lines[j].strip()), "")
                    if has_reader_body(following):
                        raw_lines[i+1] = ""
            continue
        if re.match(r"^###\s+待补\s*$", line):
            if clean_status and not omit_notices:
                if current not in missing_sections:
                    result.extend(["", "> 本节有内容未能生成。", ""])
            missing_sections.append(current)
            gap = True
            continue
        if gap:
            continue
        if (line.startswith(("本笔记包含可用初稿。", "本笔记部分覆盖课件。",
                             "本笔记按完整课件的学习问题组织；"))
            or re.match(r"^>\s*(?:审阅待解决|待补)[：:]", line)):
            continue
        if not preserve_blocks and line.lstrip().startswith(">") and TRACKING.search(line):
            continue
        if not preserve_blocks and line.startswith("    ") and TRACKING.search(line):
            continue
        if re.fullmatch(r"\s*(?:&(?:#x20|#32|nbsp);\s*)+", line, flags=re.I):
            continue
        clean = ID_GROUP.sub("", line)
        clean = re.sub(r"^!\[原文图示：PDF 第 \d+ 页\]", "![配图]", clean)
        if clean.endswith(("#x20;", "#32;", "&nbsp;")):
            clean = TRAILING_ENTITY.sub("", clean)
        result.append(clean)
        if match and current in review_sections and current not in warned and (show_factual_warning or not omit_notices):
            result.extend(["", "> 本节有关键表述尚待核对。", ""])
            warned.add(current)
    if omit_notices:
        # Remove empty level-2 sections left without any body prose.
        pruned: list[str] = []
        idx = 0
        while idx < len(result):
            if re.match(r"^##\s+", result[idx]):
                nxt = idx + 1
                while nxt < len(result) and not result[nxt].strip():
                    nxt += 1
                if nxt >= len(result) or re.match(r"^##\s+", result[nxt]):
                    idx = nxt
                    continue
            pruned.append(result[idx])
            idx += 1
        result = pruned
    lines = []
    for line in result:
        if line or not lines or lines[-1]:
            lines.append(line)
    content = "\n".join(lines).strip() + "\n"
    if missing_sections and not clean_status and not omit_notices:
        unique = "、".join(dict.fromkeys(missing_sections))
        header, sep, rest = content.partition("\n")
        content = header + "\n\n> 尚未完整覆盖：" + unique + "。\n" + sep + rest.lstrip("\n")
    sources = ["# 出处索引", "", f"[打开课件 PDF]({pdf_link})", ""]
    for section, pages in groups.items():
        sources += [f"## {section}", "", "、".join(
            f"[{n}]({pdf_link}#page={n})" for n in sorted(pages)), ""]
    return content, "\n".join(sources)


def strip_dangling_figure_refs(markdown: str) -> str:
    """Soften dangling '如下图/见下图' references when no image follows."""
    lines = markdown.splitlines()
    fence = None
    out = []
    for i, line in enumerate(lines):
        marker = FENCE.match(line)
        if marker:
            run = marker.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and line[len(run):].strip() == "":
                fence = None
            out.append(line)
            continue
        if fence is None and re.search(r"如下图所示|见下图|如下图", line):
            nxt = next((lines[j].strip() for j in range(i + 1, len(lines)) if lines[j].strip()), "")
            if not nxt.startswith("!["):
                line = re.sub(r"[（(]\s*(?:详见|见)?下图\s*[）)]", "", line)
                line = line.replace("如下图所示", "如下所示").replace("见下图", "见相关说明").replace("如下图", "如下")
        out.append(line)
    return "\n".join(out).strip() + "\n"


def apply_reader_policy(rendered, inputs):
    """Freeze and publish the same reader bytes, retaining provenance in the manifest."""
    policy = inputs.get("reader_policy")
    if policy not in {LEGACY_READER_POLICY, READER_POLICY, CLEAN_READER_POLICY}:
        return rendered
    raw = rendered["markdown"]
    meta = rendered["manifest"]
    delivery = meta.get("delivery") or {}
    pending = set((delivery.get("advisory") or {}).get("atom_keys", []))
    review_sections = {section["title"] for section in meta.get("sections", [])
                       if pending.intersection(section["atom_keys"])}
    generated_suffix = bool(delivery.get("placeholders") or delivery.get("unresolved"))
    clean = policy in {READER_POLICY, CLEAN_READER_POLICY}
    omit = policy == CLEAN_READER_POLICY
    markdown, _ = export_reading(raw, "", clean_status=clean,
        review_sections=review_sections if clean else (), omit_notices=omit,
        show_factual_warning=bool(inputs.get("retain_readable_sections")),
        preserve_blocks=bool(inputs.get("preserve_planned_blocks")),
        clean_reading_labels=inputs.get("clean_reading_labels") is True)
    if clean and not generated_suffix:
        # Do not remove a literal suffix that belonged to the actual note title.
        first, _, _ = raw.partition("\n")
        if first.endswith("（部分覆盖）"):
            markdown = first + "\n" + markdown.partition("\n")[2]
    pages = sorted({int(match.group(1)) for match in SOURCE.finditer(raw)})
    manifest = rendered["manifest"] | {
        "reader_policy": policy,
        "source_pages": pages,
        "evidence_render_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "markdown_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
    }
    return rendered | {"markdown": markdown, "manifest": manifest}
