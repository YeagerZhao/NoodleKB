"""Select complete source neighbors within one saved heading occurrence."""
from .chunking import _units
from .errors import KnowledgeError
from .markdown import markdown_lines


def _document(service, hit, actor, cache):
    args = {k: hit[k] for k in ("file_id", "revision_id", "view_id")}
    if "page" in hit["locator"]:
        args["page"] = hit["locator"]["page"]
    key = tuple(sorted(args.items()))
    if key not in cache:
        cache[key] = service.read_revision(**args, actor=actor)
    document = cache[key]
    if any(document.get(k) != hit[k] for k in ("file_id", "revision_id", "view_id")):
        raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "相邻回读未固定到同一原文视图。", 409)
    return document


def _markdown_anchor(hit, document):
    lines = markdown_lines(document["text"], keepends=True)
    loc = hit["locator"]
    rows = [h for h in document["headings"] if type(h.get("line_start")) is int
            and type(h.get("line_end")) is int and 1 <= h["line_start"] <= h["line_end"] <= len(lines)]
    headings = sorted({h["line_start"] for h in rows})
    current = max((h for h in rows if h["line_start"] <= loc["line_start"] <= h["line_end"]),
                  key=lambda h: h["line_start"], default=None)
    start = current["line_start"] if current else max((h["line_end"]+1 for h in rows if h["line_end"] < loc["line_start"]), default=1)
    end = min(next((n-1 for n in headings if n > loc["line_start"]), len(lines)),
              current["line_end"] if current else len(lines))
    if loc["line_end"] > end:
        return lines, [], [], "cross_heading"
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    low = offsets[loc["line_start"]-1] + loc.get("char_start", 0)
    high = offsets[loc["line_start"]-1] + loc.get("char_end", offsets[loc["line_end"]]-offsets[loc["line_start"]-1])
    units = [(a,b) for a,b in _units(lines, start-1, end)
             if any(lines[i].strip() and i+1 not in headings for i in range(a,b))]
    touched = [i for i,(a,b) in enumerate(units) if offsets[a] < high and low < offsets[b]]
    if not touched:
        return lines, units, [], "no_complete_anchor_unit"
    return lines, units, touched, None


def _markdown_neighbors(hit, document):
    lines, units, touched, reason = _markdown_anchor(hit, document)
    if reason:
        return [], reason
    neighbors = []
    for side, index in (("before", touched[0]-1), ("after", touched[-1]+1)):
        if 0 <= index < len(units):
            a,b = units[index]
            if side == "before":
                while b < units[touched[0]][0] and not lines[b].strip():
                    b += 1
            else:
                while a > units[touched[-1]][1] and not lines[a-1].strip():
                    a -= 1
            neighbors.append((side, {"line_start": a+1, "line_end": b}, "".join(lines[a:b])))
    return neighbors, None


def _pdf_anchor(hit, document):
    blocks, loc = document["blocks"], hit["locator"]
    headings = {h["block_id"] for h in document["headings"]}
    source_ids = [p["block_id"] for p in loc["parts"]] if "parts" in loc else [loc["block_id"]]
    indices = [i for i,b in enumerate(blocks) if b["block_id"] in source_ids]
    if len(indices) != len(set(source_ids)):
        raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "相邻页块与固定引用不一致。", 409)
    boundaries = [i for i,b in enumerate(blocks) if b["block_id"] in headings]
    start = max((i for i in boundaries if i <= min(indices)), default=0)
    end = next((i for i in boundaries if i > min(indices)), len(blocks))
    if max(indices) >= end:
        return blocks, headings, indices, start, end, "cross_heading"
    return blocks, headings, indices, start, end, None


def _pdf_neighbors(hit, document):
    loc = hit["locator"]
    blocks, headings, indices, start, end, reason = _pdf_anchor(hit, document)
    if reason:
        return [], reason
    neighbors = []
    for side, index in (("before", min(indices)-1), ("after", max(indices)+1)):
        if start <= index < end:
            block = blocks[index]
            if block["block_id"] not in headings and block["text"].strip():
                neighbors.append((side, {"page": loc["page"], "block_id": block["block_id"]}, block["text"]))
    return neighbors, None


def adjacent_candidates(service, hit, actor, cache, rank):
    document = _document(service, hit, actor, cache)
    selected, reason = (_pdf_neighbors(hit, document) if "page" in hit["locator"]
                        else _markdown_neighbors(hit, document))
    records = [dict(hit, locator=locator, text=text, _role=side, _rank=rank)
               for side, locator, text in selected]
    return records, reason


def passage_candidates(service, hit, actor, cache, rank, *, include_page=False):
    """Recover touched complete units only; budgets are applied by the caller.

    Optional slide context stops at the next heading on the same saved page.
    """
    document = _document(service, hit, actor, cache)
    loc = hit["locator"]
    if "page" in loc:
        blocks, headings, indices, _, end, reason = _pdf_anchor(hit, document)
        if reason:
            return [], reason
        selected = [({"page": loc["page"], "block_id": blocks[i]["block_id"]}, blocks[i]["text"])
                    for i in indices if blocks[i]["block_id"] not in headings and blocks[i]["text"].strip()]
        # A repeated slide label alone cannot distinguish the worked steps.
        # Offer complete blocks in reading order until the existing budget fills.
        if include_page:
            selected.extend(({"page": loc["page"], "block_id": b["block_id"]}, b["text"])
                            for b in blocks[max(indices)+1:end] if b["text"].strip())
    else:
        lines, units, touched, reason = _markdown_anchor(hit, document)
        if reason:
            return [], reason
        start, end = units[touched[0]][0], units[touched[-1]][1]
        selected = [({"line_start": start+1, "line_end": end}, "".join(lines[start:end]))]
    records = [dict(hit, locator=locator, text=text, _role="passage", _rank=rank)
               for locator, text in selected if locator != loc or text != hit["text"]]
    return records, None
