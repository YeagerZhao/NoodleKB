"""Opt-in token-budget candidate; the v2 chunker remains the product default.

Counts are only as exact as the injected tokenizer. A reference tokenizer must
be identified as such in experiment metadata, never as the provider tokenizer.
PDF parts resolve against one saved page; their explicit joiner is not source.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
import re
from typing import Protocol

from .chunking import ChunkSpec, _heading_rows, _section_path, _units
from .markdown import markdown_lines, parse_markdown


CANDIDATE_PROFILE = "structured-tokens-candidate-v1;900-target;135-overlap;explicit-pdf-parts"
PDF_JOINER = "\n\n"


class CandidateTokenizer(Protocol):
    """No special tokens; spans use ordered Python-character half-open offsets.

    Overlapping offsets for tokens sharing a Unicode character are allowed.
    Whitespace gaps are allowed; substantive source characters cannot be lost.
    count(text) must equal len(spans(text)) for the same unprefixed input.
    """

    def count(self, text: str) -> int: ...

    def spans(self, text: str) -> Sequence[tuple[int, int]]: ...


def _validate(max_tokens, overlap_tokens):
    if type(max_tokens) is not int or max_tokens < 1:
        raise ValueError("max_tokens must be a positive integer")
    if type(overlap_tokens) is not int or not 0 <= overlap_tokens < max_tokens:
        raise ValueError("overlap_tokens must be an integer in [0, max_tokens)")


def _offsets(text, tokenizer):
    spans = list(tokenizer.spans(text))
    covered, previous = 0, (0, 0)
    for start, end in spans:
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(text)
                or start < previous[0] or end < previous[1]
                or text[covered:start].strip()):
            raise ValueError("tokenizer spans must be ordered source-character offsets")
        covered, previous = max(covered, end), (start, end)
    if text[covered:].strip() or tokenizer.count(text) != len(spans):
        raise ValueError("tokenizer spans/count do not cover the source")
    return spans


def _layout(text):
    lines = markdown_lines(text, keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    units, protected = [], []
    for start, end in _units(lines, 0, len(lines)):
        begin, stop = offsets[start], offsets[end]
        units.append(stop)
        body = text[begin:stop].lstrip()
        if body.startswith(("```", "~~~", "$$", r"\[")) or re.search(r"(?m)^\s*\|", body):
            protected.append((begin, stop))
    return units, offsets[1:], protected


def _ranges(text, tokenizer, max_tokens, overlap_tokens, prefix, extra_protected=(), render=None):
    """Prefer whole units, then sentences; oversized code/tables prefer lines.

    An oversized single line falls back to verified token-character boundaries.
    Fitting protected units are never cut, including at an overlap start. This
    can reduce overlap below its target. Every emitted range adds new source.
    """
    render = render or (lambda start, end: text[start:end])
    spans = _offsets(text, tokenizer)
    units, lines, protected = _layout(text)
    protected.extend(extra_protected)
    sentences = [match.end() for match in re.finditer(r"[。！？.!?](?:[\"'”’）)]*)[ \t]*", text)]
    ends = sorted({len(text), *units, *lines, *sentences, *(end for _, end in spans)})
    starts = sorted({0, *(start for start, _ in spans)})
    prefix_size = tokenizer.count(prefix)
    if prefix_size >= max_tokens:
        raise ValueError("input prefix leaves no token budget for source text")

    def fits(start, end):
        return tokenizer.count(prefix + render(start, end)) <= max_tokens

    start, covered = 0, 0
    while start < len(text):
        low, high = bisect_right(ends, start), len(ends)
        first = low
        while low < high:
            middle = (low + high) // 2
            if fits(start, ends[middle]):
                low = middle + 1
            else:
                high = middle
        if low == first:
            raise ValueError("one source token exceeds the remaining input budget")
        cap = ends[low - 1]
        for begin, stop in protected:
            if start < cap < stop and begin <= cap and fits(begin, stop):
                if begin > start:
                    cap = begin
        # Retokenizing a shorter prefix can add a token at its new boundary.
        while not fits(start, cap):
            index = bisect_left(ends, cap) - 1
            if index < first:
                raise ValueError("one source token exceeds the remaining input budget")
            cap = ends[index]
        oversized = any(begin <= start < stop and not fits(begin, stop) for begin, stop in protected)
        preferences = [lines] if oversized else [units, sentences, lines]
        end = cap
        if cap < len(text):
            for candidates in preferences:
                choices = [point for point in candidates if start < point <= cap
                           and fits(start, point)
                           and tokenizer.count(render(start, point)) >= (max_tokens - prefix_size) // 2
                           and not any(begin < point < stop and fits(begin, stop) for begin, stop in protected)]
                if choices:
                    end = max(choices)
                    break
        if end <= covered:
            start = covered  # A large overlap must not emit duplicate-only windows.
            continue
        yield start, end
        covered = end
        if end == len(text):
            break
        low, high = bisect_right(starts, start), bisect_left(starts, end)
        while low < high:
            middle = (low + high) // 2
            if tokenizer.count(render(starts[middle], end)) <= overlap_tokens:
                high = middle
            else:
                low = middle + 1
        next_start = starts[low] if low < len(starts) and starts[low] < end else end
        for begin, stop in protected:
            if begin < next_start < stop and fits(begin, stop):
                next_start = stop  # Do not split a fitting code/table for overlap.
        start = min(next_start, end)


def chunk_markdown_candidate(content: str, tokenizer: CandidateTokenizer,
                             headings: list[dict] | None = None, *, max_tokens: int = 900,
                             overlap_tokens: int = 135, input_prefix: str = "",
                             prefix_for: Callable[[list[str]], str] | None = None) -> list[ChunkSpec]:
    """Keep stored heading semantics and original LF/CRLF line ranges.

    prefix_for(path), when supplied, returns the complete embedding prefix for
    that section and replaces input_prefix. Prefix text never enters locators.
    """
    _validate(max_tokens, overlap_tokens)
    if not content.strip():
        return []
    lines = markdown_lines(content, keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    if headings is None:
        _, headings, _ = parse_markdown(content, "")
    headings = _heading_rows(headings, len(lines))
    boundaries = sorted({0, len(lines), *(row["line_start"] - 1 for row in headings)})
    chunks = []
    for first, last in zip(boundaries, boundaries[1:]):
        path = _section_path(headings, first + 1)
        prefix = prefix_for(path) if prefix_for else input_prefix
        section = content[offsets[first]:offsets[last]]
        if not section.strip():
            continue
        for start, end in _ranges(section, tokenizer, max_tokens, overlap_tokens, prefix):
            begin, stop = offsets[first] + start, offsets[first] + end
            line_start = bisect_right(offsets, begin) - 1
            line_end = bisect_left(offsets, stop)
            locator = {"line_start": line_start + 1, "line_end": line_end}
            if begin != offsets[line_start] or stop != offsets[line_end]:
                locator |= {"char_start": begin - offsets[line_start], "char_end": stop - offsets[line_start]}
            text = content[begin:stop]
            if text.strip():
                chunks.append(ChunkSpec(text, locator, list(path)))
    return chunks


def chunk_pdf_candidate(artifact: dict, tokenizer: CandidateTokenizer, *, max_tokens: int = 900,
                        overlap_tokens: int = 135, input_prefix: str = "",
                        prefix_for: Callable[[list[str]], str] | None = None) -> list[ChunkSpec]:
    """Combine short blocks only within one page and one heading occurrence.

    Each locator part has block-relative character offsets, including whole
    blocks. Rebuild text with locator['joiner'].join(saved block slices).
    """
    _validate(max_tokens, overlap_tokens)
    headings = {row["block_id"]: row for row in artifact["headings"]}
    stack, groups, pending, key = [], [], [], None
    for block in artifact["blocks"]:
        heading = headings.get(block["block_id"])
        if heading:
            while stack and stack[-1]["level"] >= heading["level"]:
                stack.pop()
            stack.append(heading)
        current = (block["page"], tuple(row["block_id"] for row in stack))
        if pending and current != key:
            groups.append(([row["title"] for row in old_stack], pending))
            pending = []
        key, old_stack = current, list(stack)
        if block["text"].strip():
            pending.append(block)
    if pending:
        groups.append(([row["title"] for row in old_stack], pending))
    chunks = []
    for path, blocks in groups:
        text, mapping, protected = "", [], []
        for block in blocks:
            if mapping:
                text += PDF_JOINER
            begin = len(text)
            text += block["text"]
            mapping.append((begin, len(text), block))
            if block.get("type") in {"code", "table", "equation", "formula"}:
                protected.append((begin, len(text)))

        def parts_for(start, end):
            return [{"block_id": block["block_id"], "char_start": max(start, begin) - begin,
                     "char_end": min(end, stop) - begin}
                    for begin, stop, block in mapping if max(start, begin) < min(end, stop)]

        by_id = {block["block_id"]: block["text"] for block in blocks}

        def render(start, end):
            return PDF_JOINER.join(by_id[part["block_id"]][part["char_start"]:part["char_end"]]
                                   for part in parts_for(start, end))

        prefix = prefix_for(path) if prefix_for else input_prefix
        for start, end in _ranges(text, tokenizer, max_tokens, overlap_tokens, prefix, protected, render):
            body = render(start, end)
            if body.strip():
                chunks.append(ChunkSpec(body, {"page": blocks[0]["page"], "parts": parts_for(start, end),
                                               "joiner": PDF_JOINER}, list(path)))
    return chunks
