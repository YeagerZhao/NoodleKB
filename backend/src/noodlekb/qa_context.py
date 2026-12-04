"""Deterministic saved-source context; only actual source-position overlap merges."""
import json

from .errors import KnowledgeError
from .markdown import markdown_lines
from .retrieval import _fragment_matches, _read_args


def reference_count(text):
    """Conservative byte reference, deliberately not a provider-exact tokenizer."""
    return len(text.encode("utf-8"))


def count_tokens(counter, text):
    value = counter(text)
    if type(value) is not int or value < 0:
        raise KnowledgeError("ANSWER_INVALID_COUNTER", "上下文参考计数器返回无效值。", 500)
    return value


def _merge_spans(spans):
    result = []
    for key, start, end in sorted(spans, key=lambda x: (x[0], x[1], x[2])):
        if result and result[-1][0] == key and start <= result[-1][2]:
            result[-1] = (key, result[-1][1], max(end, result[-1][2]))
        else:
            result.append((key, start, end))
    return result


def _overlaps(first, second):
    return any(k == other and a < d and c < b for k, a, b in first for other, c, d in second)


def _source_parts(candidate, document):
    locator = candidate["locator"]
    if "page" in locator:
        blocks = {row["block_id"]: row["text"] for row in document["blocks"]}
        parts = locator.get("parts")
        if parts is None:
            block = locator["block_id"]
            parts = [{"block_id": block, "char_start": locator.get("char_start", 0),
                      "char_end": locator.get("char_end", len(blocks[block]))}]
        spans = [(p["block_id"], p["char_start"], p["char_end"]) for p in parts]
        return spans, blocks, {row["block_id"]: i for i, row in enumerate(document["blocks"])}
    lines = markdown_lines(document["text"], keepends=True)
    blocks = {locator["line_start"] + i: line for i, line in enumerate(lines)}
    start, end = locator.get("char_start", 0), locator.get("char_end", len(document["text"]))
    spans, offset = [], 0
    for number, line in blocks.items():
        low, high = max(0, start - offset), min(len(line), end - offset)
        if low < high:
            spans.append((number, low, high))
        offset += len(line)
    return spans, blocks, {number: number for number in blocks}


def _unit(group, number):
    spans, blocks = group["spans"], group["blocks"]
    spans = sorted(spans, key=lambda x: (group["order"][x[0]], x[1]))
    first = group["first"]
    identity = {key: first[key] for key in ("file_id", "revision_id", "view_id")}
    if "page" in first["locator"]:
        locator = {"page": first["locator"]["page"], "parts": [
            {"block_id": key, "char_start": start, "char_end": end} for key, start, end in spans], "joiner": "\n\n"}
        text = "\n\n".join(blocks[key][start:end] for key, start, end in spans)
    else:
        low, high = spans[0][0], spans[-1][0]
        locator = {"line_start": low, "line_end": high}
        start = spans[0][1]
        end = sum(len(blocks[n]) for n in range(low, high)) + spans[-1][2]
        if start or spans[-1][2] != len(blocks[high]):
            locator |= {"char_start": start, "char_end": end}
        text = "".join(blocks[key][start:end] for key, start, end in spans)
    citation = {"citation_id": f"E{number}", **identity, "locator": locator,
                "read_args": _read_args(**identity, locator=locator)}
    rendered = json.dumps({"citation": citation, "title": first.get("title", ""),
                           "section_path": first.get("section_path", []), "text": text}, ensure_ascii=False, sort_keys=True)
    return {"text": text, "citation": citation, "rendered": rendered, "rank": group["rank"],
            "chunk_ids": group["chunk_ids"]}


def build_context(service, matches, actor, counter, budget=6000):
    groups, cache = [], {}
    for rank, candidate in enumerate(matches):
        locator = candidate["locator"]
        args = _read_args(candidate["file_id"], candidate["revision_id"], candidate["view_id"], locator)
        key = tuple(sorted(args.items()))
        if key not in cache:
            cache[key] = service.read_revision(**args, actor=actor)
        document = cache[key]
        if (any(document.get(k) != candidate[k] for k in ("file_id", "revision_id", "view_id"))
            or not _fragment_matches(document, locator, candidate["text"])):
            raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "检索证据与固定原文不一致。", 409)
        spans, blocks, order = _source_parts(candidate, document)
        identity = (candidate["file_id"], candidate["revision_id"], candidate["view_id"], locator.get("page"))
        group = {"identity": identity, "spans": spans, "blocks": blocks, "order": order,
                 "rank": rank, "first": candidate, "chunk_ids": [candidate["chunk_id"]]}
        # A newly joined range can connect two formerly disjoint components.
        while True:
            overlap = next((old for old in groups if old["identity"] == identity
                            and _overlaps(old["spans"], group["spans"])), None)
            if overlap is None:
                break
            groups.remove(overlap)
            group["spans"] = _merge_spans(group["spans"] + overlap["spans"])
            group["blocks"].update(overlap["blocks"])
            group["order"].update(overlap["order"])
            group["chunk_ids"].extend(overlap["chunk_ids"])
            if overlap["rank"] < group["rank"]:
                group["rank"], group["first"] = overlap["rank"], overlap["first"]
        groups.append(group)
    units = [_unit(g, i + 1) for i, g in enumerate(sorted(groups, key=lambda g: g["rank"]))]
    included, dropped = list(units), []
    before = count_tokens(counter, "\n".join(u["rendered"] for u in units))
    while included and count_tokens(counter, "\n".join(u["rendered"] for u in included)) > budget:
        removed = included.pop()
        dropped[0:0] = removed["chunk_ids"]
    return {"units": included, "audit": {"budget_reference_tokens": budget,
            "counter_is_provider_exact": False, "reference_tokens_before_budget": before,
            "reference_tokens": count_tokens(counter, "\n".join(u["rendered"] for u in included)),
            "retrieved_chunk_ids": [m["chunk_id"] for m in matches],
            "included_chunk_ids": [c for u in included for c in u["chunk_ids"]],
            "dropped_chunk_ids": dropped, "merged_units": len(matches) - len(units),
            "retrieved_units": len(matches), "context_units": len(included)}}
