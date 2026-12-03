"""Deterministic chunks whose locations resolve against one fixed parsed view.

This module chooses text boundaries, not knowledge points. It never calls a model
or treats a visual without text as searchable evidence.
"""

from dataclasses import dataclass
import re

from .markdown import markdown_lines, parse_markdown


CHUNK_PROFILE = "structured-blocks-v2;markdown-one-based-lines;char-offsets-half-open;isolated-fences;nonblank-pdf-segments"


@dataclass(frozen=True)
class ChunkSpec:
    text: str
    locator: dict
    section_path: list[str]


def _validate_limit(max_chars):
    if type(max_chars) is not int or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")


def _heading_rows(headings, line_count):
    return [row for row in headings if (
        type(row.get("line_start")) is int and type(row.get("line_end")) is int
        and 1 <= row["line_start"] <= row["line_end"] <= line_count
    )]


def _section_path(headings, line):
    containing = [row for row in headings if row["line_start"] <= line <= row["line_end"]]
    if not containing:
        return []
    row = max(containing, key=lambda entry: entry["line_start"])
    return list(row.get("section_path", [row.get("title", "")]))


def _units(lines, start, end):
    """Keep paragraphs and fenced code/display math together when within budget.

    Tables remain in their contiguous paragraph. Fences have their own unit
    even without surrounding blank lines, so preceding prose cannot force a
    fitting code block to split. Returned ranges are zero-based and half-open.
    """
    unit_start, fence, math_close = start, None, None
    for index in range(start, end):
        line = lines[index].rstrip("\r\n")
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not marker[2].strip():
                fence = None
                yield unit_start, index + 1
                unit_start = index + 1
            continue
        if math_close is not None:
            if line.strip() == math_close:
                math_close = None
            continue
        if marker and not (marker[1][0] == "`" and "`" in marker[2]):
            if unit_start < index:
                yield unit_start, index
            unit_start = index
            fence = (marker[1][0], len(marker[1]))
            continue
        if line.strip() in {"$$", r"\["}:
            math_close = "$$" if line.strip() == "$$" else r"\]"
            continue
        if not line.strip():
            yield unit_start, index + 1
            unit_start = index + 1
    if unit_start < end:
        yield unit_start, end


def _markdown_range(lines, start, end, path):
    return ChunkSpec("".join(lines[start:end]), {"line_start": start + 1, "line_end": end}, list(path))


def _split_long_markdown(lines, start, end, path, max_chars):
    """Prefer complete source lines, with explicit offsets for an oversized line."""
    group_start, group_size = start, 0
    for index in range(start, end):
        line = lines[index]
        if len(line) > max_chars:
            if group_size:
                yield _markdown_range(lines, group_start, index, path)
            for offset in range(0, len(line), max_chars):
                stop = min(offset + max_chars, len(line))
                yield ChunkSpec(line[offset:stop], {
                    "line_start": index + 1, "line_end": index + 1,
                    "char_start": offset, "char_end": stop,
                }, list(path))
            group_start, group_size = index + 1, 0
        elif group_size and group_size + len(line) > max_chars:
            yield _markdown_range(lines, group_start, index, path)
            group_start, group_size = index, len(line)
        else:
            group_size += len(line)
    if group_size:
        yield _markdown_range(lines, group_start, end, path)


def chunk_markdown(content: str, headings: list[dict] | None = None, max_chars: int = 1800) -> list[ChunkSpec]:
    """Chunk source text without duplicating overlapping parent/child headings.

    Pass the stored view's headings, including an explicit empty list. Only None
    asks the current heading parser to supply them for a new standalone input.
    char_start/end, when present, are Python character offsets relative to the
    text returned by read(line_start, line_end), with an exclusive end.
    """
    _validate_limit(max_chars)
    if not content.strip():
        return []
    lines = markdown_lines(content, keepends=True)
    if headings is None:
        _, headings, _ = parse_markdown(content, "")
    headings = _heading_rows(headings, len(lines))
    boundaries = sorted({0, len(lines), *(row["line_start"] - 1 for row in headings)})
    chunks = []
    for start, end in zip(boundaries, boundaries[1:]):
        path = _section_path(headings, start + 1)
        pending_start, pending_end, pending_size = start, start, 0
        for unit_start, unit_end in _units(lines, start, end):
            size = sum(len(line) for line in lines[unit_start:unit_end])
            if pending_size and pending_size + size > max_chars:
                chunks.append(_markdown_range(lines, pending_start, pending_end, path))
                pending_start, pending_size = unit_start, 0
            if size > max_chars:
                chunks.extend(_split_long_markdown(lines, unit_start, unit_end, path, max_chars))
                pending_start, pending_end, pending_size = unit_end, unit_end, 0
            else:
                if not pending_size:
                    pending_start = unit_start
                pending_end, pending_size = unit_end, pending_size + size
        if pending_size:
            chunks.append(_markdown_range(lines, pending_start, pending_end, path))
    # Whitespace remains attached to substantive chunks, but is not evidence by itself.
    return [chunk for chunk in chunks if chunk.text.strip()]


def chunk_pdf(artifact: dict, max_chars: int = 1800) -> list[ChunkSpec]:
    """Keep page/block identity. Character offsets are relative to block.text.

    The caller validates the saved artifact and its fingerprint before calling.
    No page/footer text is guessed from numbers or position. Empty visuals do
    not become artificial text; genuine captions already exist in blocks.
    """
    _validate_limit(max_chars)
    headings = {row["block_id"]: row for row in artifact["headings"]}
    stack, chunks = [], []
    for block in artifact["blocks"]:
        heading = headings.get(block["block_id"])
        if heading:
            while stack and stack[-1]["level"] >= heading["level"]:
                stack.pop()
            stack.append(heading)
        text = block["text"]
        if not text.strip():
            continue
        path = [row["title"] for row in stack]
        for offset in range(0, len(text), max_chars):
            stop = min(offset + max_chars, len(text))
            segment = text[offset:stop]
            if not segment.strip():
                continue
            locator = {"page": block["page"], "block_id": block["block_id"]}
            if len(text) > max_chars:
                locator |= {"char_start": offset, "char_end": stop}
            chunks.append(ChunkSpec(segment, locator, list(path)))
    return chunks
