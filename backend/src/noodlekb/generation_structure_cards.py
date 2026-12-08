"""Plan with readable structure cards while keeping the full evidence ledger local."""
from collections import Counter, defaultdict
import re
import unicodedata

from .generation_atomic_outline import ATOMIC_OUTLINE_VERSION

_OTHER = {"page_verification", "page_number", "page_header", "page_footer"}
_NONCONTENT = re.compile(r"^(contents|table of contents|reading guide|references|bibliography|目录|目次|阅读指南|参考文献)$",re.I)
_NUM = re.compile(r"^\s*(?:\d+(?:\.\d+)*[.)、]?|[A-Z])\s+")
_MARKUP = re.compile(r"</?(?:sub|sup|b|i|span)(?:\s[^>]*)?>",re.I)
def _norm(s):
    s=unicodedata.normalize("NFKC",_MARKUP.sub("",s))
    return re.sub(r"[\W_]+","",_NUM.sub("",s)).casefold()

def _excerpt(s,n):
    return " ".join(s.split())[:n]

def _headings(material,units):
    by_id={h["block_id"]:h for h in material.get("headings",[]) if h.get("block_id")}
    return [(i,u,by_id.get(u["unit_id"],{}).get("level"))
            for i,u in enumerate(units) if u["unit_id"] in by_id or u["kind"] in {"heading","title"}]

def aligned_outline(material,units,source_outline=None,omissions=None):
    """Reuse only a source outline whose physical destinations align unambiguously."""
    hd=_headings(material,units)
    if not source_outline:
        # Duplicated printed TOC labels have already been excluded from prose but
        # remain available as structural evidence here.
        labels=[_norm(u["text"]) for u in material["units"]
                if (omissions or {}).get(u["unit_id"])=="Repeated navigation"]
        order=set(labels)
        if len(order)<3 or len(labels)!=len(order):
            return None
        matched=[(i,u,l) for i,u,l in hd if _norm(u["text"]) in order]
        if [_norm(u["text"]) for _,u,_ in matched]!=labels:
            return None
        source_outline=[{"title":u["text"],"page":u["page"],"level":l if type(l) is int else 1}
                        for _,u,l in matched]
        source="printed_toc"
    else:
        source="verified_outline"
    rows=[]
    for entry in source_outline:
        if not isinstance(entry,dict):
            return None
        title,page,level=entry.get("title"),entry.get("page"),entry.get("level",1)
        if not isinstance(title,str) or not title.strip() or type(page) is not int or type(level) is not int:
            return None
        if _NONCONTENT.fullmatch(title.strip()):
            continue
        matches=[i for i,u,_ in hd if u["page"]==page and _norm(u["text"])==_norm(title)]
        if len(matches)!=1 or (rows and matches[0]<=rows[-1][0]):
            return None
        rows.append((matches[0],level,_excerpt(title,180)))
    if not rows:
        return None
    root=min(l for _,l,_ in rows)
    anchor_counts=Counter(l for _,l,_ in rows)
    if rows[0][1]!=root or anchor_counts[root]<2:
        return None
    # A partial outline must not absorb a separate leading article into the first
    # chapter. Only the document title may be attached before its first anchor.
    if any(u["kind"] not in {"heading","title"} or _norm(u["text"])!=_norm(material["title"])
           for u in units[:rows[0][0]]):
        return None
    atomics=[]
    for i,level,title in rows:
        if level==root:
            atomics.append({"title":title,"question":title,"start_index":i if atomics else 0,"sections":[]})
        elif level==root+1:
            atomics[-1]["sections"].append({"title":title,"focus":title})
        # Deeper source headings remain covered by their Atomic evidence range;
        # the output notebook intentionally has just two reader-facing levels.
    return {"version":ATOMIC_OUTLINE_VERSION,"title":material["title"],"atomics":atomics},source

def outline_hints(material,units,source_outline):
    """Only anchors also found on the stated physical page are allowed into the hint."""
    by_heading=defaultdict(list)
    for i,u,_ in _headings(material,units):
        by_heading[u["page"],_norm(u["text"])].append(i)
    hints=[]
    for e in source_outline or []:
        if not isinstance(e,dict):
            continue
        title,page,level=e.get("title"),e.get("page"),e.get("level",1)
        if (not isinstance(title,str) or type(page) is not int or type(level) is not int
                or level<0 or _NONCONTENT.fullmatch(title.strip())):
            continue
        indices=by_heading[page,_norm(title)]
        if len(indices)==1 and (not hints or indices[0]>hints[-1]["index"]):
            hints.append({"index":indices[0],"page":page,"level":level,"title":_excerpt(title,150)})
    return hints


def page_cards(material,units):
    """Compact structural projection, not a new source of factual claims."""
    by_page=defaultdict(list)
    for i,u in enumerate(units):
        by_page[u["page"]].append((i,u))
    hd={i:l for i,_,l in _headings(material,units)}
    visual=defaultdict(list)
    for v in material.get("visuals",[]):
        if v.get("type") not in _OTHER and v.get("page") in by_page:
            visual[v["page"]].append(_excerpt(v.get("caption") or "",100))
    cards,previous=[],""
    for page,rows in by_page.items():
        first=rows[0][0]
        heads=[{"index":i,"title":_excerpt(u["text"],180),"level":hd[i]} for i,u in rows if i in hd]
        text=[(i,u["text"]) for i,u in rows if i not in hd and u["kind"] not in _OTHER]
        raw=sum(len(u["text"]) for _,u in rows)
        sampled=text if raw<=480 else text[:1]+(text[-1:] if len(text)>1 else [])
        # Dense slides/pages may contain multiple ideas without heading markup.
        # Include short neighborhood hints at parsed heading boundaries, and
        # surface leading continuation prose before a page's first heading even
        # when a floating table/figure occupies rows[0].
        has_leading_continuation = bool(previous and (not heads or heads[0]["index"] > first))
        if heads and heads[0]["index"] > first:
            lead = next(((i, u["text"]) for i, u in rows
                         if i < heads[0]["index"] and i not in hd and u["kind"] not in _OTHER | {"table", "image", "chart"}), None)
            if lead and lead[0] not in {i for i, _ in sampled}:
                sampled.append(lead)
        for h in heads:
            nearby=next(((i,t) for i,t in text if h["index"]<i<=h["index"]+2),None)
            if nearby and nearby[0] not in {i for i,_ in sampled}:
                sampled.append(nearby)
        cards.append({"page":page,"first_index":first,"headings":heads,"continued_from":previous if has_leading_continuation else "",
                      "hints":[{"index":i,"text":_excerpt(t,160 if raw<=480 else 125)} for i,t in sorted(sampled)],
                      "visuals":len(visual[page]),"caption_hints":[s for s in visual[page] if s][:3]})
        if heads:
            previous=heads[-1]["title"]
    return cards

def boundary_context(units,payload):
    """Bounded original excerpts for a rejected proposal; never send the whole PDF on retry."""
    starts=[a.get("start_index") for a in payload.get("atomics",[]) if isinstance(a,dict)]
    indices={0}
    invalid=[i for i in starts if type(i) is not int or not 0<=i<len(units)]
    repeated={i for i,n in Counter(i for i in starts if type(i) is int).items() if n>1}
    anchors=[i for i in starts if type(i) is int and 0<=i<len(units)]
    for i in sorted(repeated)[:4]+anchors[:2]+anchors[-2:]:
        if 0<=i<len(units):
            indices.update(j for j in (i-1,i,i+1) if 0<=j<len(units))
    return {"eligible_count":len(units),"out_of_range_count":len(invalid),
            "excerpts":[{"index":i,"page":units[i]["page"],"text":_excerpt(units[i]["text"],220)}
                        for i in sorted(indices)]}
