"""Deterministic saved-source context; only actual source-position overlap merges."""
import hashlib
import json

from .errors import KnowledgeError
from .markdown import markdown_lines
from .retrieval import _fragment_matches, _read_args

CONTEXT_SCHEMA_VERSION = "fixed-source-context-v3"
MAX_HIT_REFERENCE_TOKENS = 1800
MAX_CONTEXT_REFERENCE_TOKENS = None  # No fixed global cap; callers may supply a model-derived budget.


def counter_identity_for(counter):
    if counter is reference_count:
        return "utf8-byte-upper-bound-v1"
    return (getattr(counter, "identity", None) or getattr(getattr(counter, "__self__", None), "identity", None)
            or getattr(counter, "__module__", "injected") + "." + getattr(counter, "__qualname__", "reference-counter"))


def context_profile_hash(expansion="none", counter_identity="unspecified-reference", *, include_page=False):
    validate_expansion(expansion)
    profile = {"schema": CONTEXT_SCHEMA_VERSION, "expansion": expansion, "max_hit_reference_tokens": MAX_HIT_REFERENCE_TOKENS,
               "max_context_reference_tokens": MAX_CONTEXT_REFERENCE_TOKENS, "neighbor_each_side": 1,
               "boundary": "saved-heading-occurrence;pdf-same-page", "budget": "originals-first;whole-units",
               "counter_identity": counter_identity, "counter_is_provider_exact": False}
    if include_page:
        profile["pdf_section"] = "repeated-label-same-page"
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


def validate_expansion(expansion):
    if expansion not in ("none", "adjacent", "passage"):
        raise KnowledgeError("INVALID_EXPANSION", "expansion 仅支持 none、adjacent 或 passage。", 422)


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


def _adjacent(first, second):
    if not set(first["origins"]) & set(second["origins"]) or first["roles"] == second["roles"] == {"match"}:
        return False
    for left, right in ((first, second), (second, first)):
        for key, a, b in left["spans"]:
            for other, c, d in right["spans"]:
                if key == other and b == c:
                    return True
                if (key != other and left["order"][key]+1 == right["order"][other]
                    and b == len(left["blocks"][key]) and c == 0):
                    return True
    return False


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
            "chunk_ids": list(dict.fromkeys(group["chunk_ids"])),
            "origin_chunk_ids": list(dict.fromkeys(group["origins"])), "source_roles": sorted(group["roles"])}


def assemble_units(service, matches, actor, cache=None):
    """Internal exact source assembly; callers must apply budget and live state checks."""
    groups, cache = [], {} if cache is None else cache
    for index, candidate in enumerate(matches):
        rank, role = candidate.get("_rank", index), candidate.get("_role", "match")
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
                 "rank": rank, "first": candidate, "chunk_ids": [candidate["chunk_id"]] if role == "match" else [],
                 "origins": [candidate["chunk_id"]], "roles": {role}}
        # A newly joined range can connect two formerly disjoint components.
        while True:
            overlap = next((old for old in groups if old["identity"] == identity
                            and (_overlaps(old["spans"], group["spans"]) or _adjacent(old, group))), None)
            if overlap is None:
                break
            groups.remove(overlap)
            group["spans"] = _merge_spans(group["spans"] + overlap["spans"])
            group["blocks"].update(overlap["blocks"])
            group["order"].update(overlap["order"])
            group["chunk_ids"].extend(overlap["chunk_ids"])
            group["origins"].extend(overlap["origins"])
            group["roles"].update(overlap["roles"])
            if overlap["rank"] < group["rank"]:
                group["rank"], group["first"] = overlap["rank"], overlap["first"]
        groups.append(group)
    def position(group):
        return min((group["order"][key], start) for key, start, _ in group["spans"])
    return [_unit(g, i+1) for i,g in enumerate(sorted(groups, key=lambda g: (g["rank"], position(g))))]


def _size(counter, units):
    return count_tokens(counter, "\n".join(u["rendered"] for u in units))


def assemble_context_before_budget(service, matches, actor, counter, *, expansion="none", include_page=False):
    """Internal trace surface; unbudgeted source text must never be returned by tools."""
    validate_expansion(expansion)
    from .neighbor_context import adjacent_candidates, passage_candidates
    cache = {}
    records = [dict(hit, _rank=rank) for rank,hit in enumerate(matches)]
    original = assemble_units(service, records, actor, cache)
    skipped = []
    if expansion in ("adjacent", "passage"):
        for rank,hit in enumerate(matches):
            own = assemble_units(service, [dict(hit, _rank=rank)], actor, cache)
            if _size(counter, own) > MAX_HIT_REFERENCE_TOKENS:
                skipped.append({"origin_chunk_id": hit["chunk_id"], "reason": "original_over_hit_budget"})
                continue
            if expansion == "passage":
                page = hit["locator"].get("page")
                repeated = include_page and page is not None and any(
                    other["locator"].get("page") != page and
                    all(other[k] == hit[k] for k in ("file_id", "revision_id", "view_id", "text"))
                    for other in matches)
                neighbors, reason = passage_candidates(service, hit, actor, cache, rank, include_page=repeated)
            else:
                neighbors, reason = adjacent_candidates(service, hit, actor, cache, rank)
            if reason:
                skipped.append({"origin_chunk_id": hit["chunk_id"], "reason": reason})
            for neighbor in neighbors:
                trial = assemble_units(service, [*records, neighbor], actor, cache)
                affected = {c for u in trial if any(role != "match" for role in u["source_roles"])
                            for c in u["origin_chunk_ids"]}
                exceeds = any(_size(counter, [u for u in trial if c in u["origin_chunk_ids"]]) > MAX_HIT_REFERENCE_TOKENS
                              for c in affected)
                if exceeds:
                    skipped.append({"origin_chunk_id": hit["chunk_id"], "side": neighbor["_role"], "reason": "hit_budget"})
                    if expansion == "passage" and repeated:
                        break
                else:
                    records.append(neighbor)
    return {"original_units": original, "expanded_units": assemble_units(service, records, actor, cache),
            "records": records, "skipped": skipped}


def build_context(service, matches, actor, counter, budget=None, *, expansion="none", counter_identity=None, trace=None,
                  include_page=False):
    if budget is not None and (type(budget) is not int or budget < 0):
        raise KnowledgeError("INVALID_CONTEXT_BUDGET", "上下文预算须为空或非负整数。", 422)
    stages = assemble_context_before_budget(service, matches, actor, counter, expansion=expansion, include_page=include_page)
    original, expanded = stages["original_units"], stages["expanded_units"]
    included, dropped, skipped = list(original), [], list(stages["skipped"])
    while budget is not None and included and _size(counter, included) > budget:
        removed = included.pop()
        dropped[0:0] = removed["chunk_ids"]
    kept = {c for u in included for c in u["chunk_ids"]}
    records = [r for r in stages["records"] if r.get("_role", "match") == "match" and r["chunk_id"] in kept]
    for neighbor in (r for r in stages["records"] if r.get("_role", "match") != "match"):
        reason = "original_dropped" if neighbor["chunk_id"] not in kept else None
        if reason is None:
            trial = assemble_units(service, [*records, neighbor], actor)
            reason = "total_budget" if budget is not None and _size(counter, trial) > budget else None
        if reason:
            skipped.append({"origin_chunk_id": neighbor["chunk_id"], "side": neighbor["_role"], "reason": reason})
        else:
            records.append(neighbor)
            included = trial
    identity = counter_identity or counter_identity_for(counter)
    if trace is not None:
        for name, units in (("original_before_budget", original), ("expanded_before_budget", expanded), ("after_budget", included)):
            trace(name, units)
    return {"units": included, "audit": {"budget_reference_tokens": budget,
            "context_schema_version": CONTEXT_SCHEMA_VERSION,
            "context_profile_hash": context_profile_hash(expansion, identity, include_page=include_page),
            "counter_identity": identity, "counter_is_provider_exact": False, "expansion": expansion,
            "max_hit_reference_tokens": MAX_HIT_REFERENCE_TOKENS, "reference_tokens_before_budget": _size(counter, original),
            "reference_tokens_original_before_budget": _size(counter, original),
            "reference_tokens_expanded_before_budget": _size(counter, expanded),
            "reference_tokens_after_budget": _size(counter, included), "reference_tokens": _size(counter, included),
            "retrieved_chunk_ids": [m["chunk_id"] for m in matches],
            "included_chunk_ids": list(dict.fromkeys(c for u in included for c in u["chunk_ids"])),
            "origin_chunk_ids": list(dict.fromkeys(c for u in included for c in u["origin_chunk_ids"])),
            "dropped_chunk_ids": dropped, "merged_units": len(matches) - len(original), "expansion_skipped": skipped,
            "retrieved_units": len(matches), "context_units": len(included)}}
