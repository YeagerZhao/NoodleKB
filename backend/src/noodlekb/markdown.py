"""Shared Markdown line boundaries and the existing immutable-view heading parser."""

import re


def markdown_lines(content: str, keepends: bool = False) -> list[str]:
    """Use the same line boundaries for parsing, chunk locations and historical reads.

    Lines are addressed by a one-based inclusive range. A final newline terminates
    its line; it does not invent an extra empty line. keepends preserves original
    LF/CRLF characters when a read or chunk must reproduce the source text.
    """
    return content.splitlines(keepends=keepends)


def parse_markdown(content: str, fallback_title: str) -> tuple[str, list, str]:
    """只识别 # 标题；围栏代码中的 # 不是标题，位置始终指原文行。"""
    lines, headings, stack = markdown_lines(content), [], []
    fence = None
    for number, line in enumerate(lines, 1):
        marker = re.match(r"^ {0,3}(" + chr(96) + r"{3,}|~{3,})(.*)$", line)
        if marker:
            run, tail = marker.groups()
            if fence is None:
                # 反引号围栏的说明中不能再有反引号；否则可能只是行内代码。
                if run[0] == "`" and "`" in tail:
                    continue
                fence = (run[0], len(run))
            elif run[0] == fence[0] and len(run) >= fence[1] and not tail.strip():
                fence = None
            continue
        if fence:
            continue
        match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$", line)
        if not match:
            continue
        level, title = len(match[1]), match[2].strip()
        while stack and stack[-1]["level"] >= level:
            stack.pop()["line_end"] = number - 1
        heading = {
            "level": level, "title": title, "line_start": number, "line_end": len(lines),
            "section_path": [entry["title"] for entry in stack] + [title],
        }
        headings.append(heading)
        stack.append(heading)
    title = next((entry["title"] for entry in headings if entry["title"]), fallback_title)
    return title, headings, "PARSED" if content.strip() else "EMPTY"
