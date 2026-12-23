"""Plan with readable structure cards while keeping the full evidence ledger local."""
from collections import Counter, defaultdict
import re
import unicodedata

from pydantic import Field

from .generation_atomic_outline import ATOMIC_OUTLINE_VERSION, AtomicOutline, OutlineSection
from .generation_contracts import Contract, _parse, rejected
from .generation_planning import LearningGoal, check_learning_goals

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


def numbered_heading_hints(material, units):
    """Recover hierarchy when the parser flattened numbered paper headings."""
    hints = []
    major = 0
    minor = 0
    for index, unit, _ in _headings(material, units):
        title = unit["text"].strip()
        match = re.fullmatch(r"(\d{1,2})(?:\.(\d{1,2}))?[.)、]?\s+\S.{0,145}", title)
        if not match:
            continue
        parent, child = match.groups()
        if child is None:
            if int(parent) != major + 1:
                return []
            major, minor = int(parent), 0
        else:
            if not major or int(parent) != major or int(child) != minor + 1:
                return []
            minor = int(child)
        hints.append({"index": index, "title": title, "page": unit["page"],
                      "level": 2 if child else 1})
    return hints if major >= 2 else []


def agenda_hints(material):
    """Preserve early agenda bullets even if a long keyword list crowds them out of page cards."""
    labels = []
    start = None
    for unit in material["units"]:
        text = unit["text"].strip()
        if start is None:
            if unit["page"] > 10:
                break
            if unit["kind"] in {"heading", "title"} and re.fullmatch(
                    r"(?:outline|agenda|contents|table of contents|目录|提纲|课程大纲)[:：]?", text, re.I):
                start = unit["page"]
        elif unit["page"] != start or unit["kind"] in {"heading", "title"}:
            break
        elif unit["kind"] == "text":
            for line in text.splitlines():
                item = re.fullmatch(r"\s*([•●▪–-]|\d{1,2}[.)、]|[ü✓✔◦])\s*(.{2,120})", line)
                if item:
                    indent = "  - " if item[1] in "ü✓✔◦" else ""
                    labels.append(indent + item[2].strip())
    return labels if len(labels) >= 2 else []


def _page_hints(rows, heads):
    """Keep source prose around headings and derivations, even on a table-heavy page."""
    headings = {h["index"] for h in heads}
    content = [(i, u) for i, u in rows if i not in headings and
               u["kind"] not in _OTHER | {"page_footnote", "visual_reference"}]
    # Captions and figure IDs have their own inventory. Keep a visual hint
    # when it is the only description, but do not let it displace the lesson.
    prose = [(i, re.sub(r"</?div\b[^>]*>", "", u["text"]) if u["kind"] == "code" else u["text"])
             for i, u in content if u["kind"] in {"text", "paragraph", "code", "list"}
             and not re.match(r"\s*https?://", u["text"])]
    if not prose:
        prose = [(i, re.sub(r"<[^>]+>", " ", u["text"]) if u["kind"] == "table" else u["text"])
                 for i, u in content]
    if not prose:
        return []
    equations = {i for i, u in content if u["kind"] == "equation"}
    dense = sum(len(t) for _, t in prose) > 480

    # Select across the page rather than spending both ends on boilerplate.
    selected = {prose[0][0], prose[-1][0]}
    middle, snippet = prose[len(prose) // 2]
    if dense and _excerpt(snippet, 160) not in {_excerpt(prose[j][1], 160) for j in (0, -1)}:
        selected.add(middle)
    # A short label introducing a definition or step is usually more useful
    # than a page midpoint. Keep its own source anchor.
    labelled = [i for i, t in prose if re.match(r"^[^:：\n]{2,36}[:：]\s*\S", t)]
    selected.update(labelled[:2])
    last = rows[0][0] - 1
    for i, _ in prose:
        if any(last < h < i for h in headings):
            selected.add(i)
        last = i
    # Keep both sides of a displayed derivation as an anchor for its meaning.
    near_formula = {i for i, _ in prose if i - 1 in equations or i + 1 in equations}
    if near_formula:
        selected.update((min(near_formula), max(near_formula)))
    # A parser can split a sentence across two adjacent text blocks. Keep
    # one continuation under its own anchor, without reaching past a heading.
    if dense:
        follow = {j for (i, left), (j, right) in zip(prose, prose[1:])
                  if i in selected and j == i + 1 and len(left) <= 160
                  and re.search(r"[\w,，]$", left.strip())
                  and re.match(r"[a-z0-9\u4e00-\u9fff]", right.lstrip())}
        selected.update(follow)
    return [{"index": i, "text": _excerpt(t, 260 if i in near_formula else 160)}
            for i, t in prose if not dense or i in selected]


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
        has_leading_continuation = bool(previous and (not heads or heads[0]["index"] > first))
        cards.append({"page":page,"first_index":first,"headings":heads,"continued_from":previous if has_leading_continuation else "",
                      "hints":_page_hints(rows, heads),
                      "visuals":len(visual[page]),"caption_hints":[s for s in visual[page] if s][:3]})
        if heads:
            previous=heads[-1]["title"]
    return cards


class CardChapter(Contract):
    title: str = Field(min_length=1, max_length=180)
    question: str = Field(min_length=1, max_length=240)
    start_anchor: str
    shared_anchors: list[str] = Field(default_factory=list, max_length=1000)
    sections: list[OutlineSection] = Field(default_factory=list, max_length=100)
    goal: LearningGoal


class CardOutline(AtomicOutline):
    atomics: list[CardChapter] = Field(min_length=1, max_length=100)


def label_card_anchors(cards, toc):
    """Replace bare unit offsets in the outgoing cards with page-local labels."""
    anchors = {}
    for card in cards:
        first = card.pop("first_index")
        page = card["page"]
        card["anchor"] = f"p{page}"
        anchors[card["anchor"]] = first
        for entry in card["headings"] + card["hints"]:
            offset = entry.pop("index") - first
            entry["anchor"] = f"p{page}.{offset + 1}" if offset else card["anchor"]
            anchors[entry["anchor"]] = first + offset
    by_index = {index: label for label, index in anchors.items()}
    for entry in toc:
        entry["anchor"] = by_index[entry.pop("index")]
    return anchors


def label_figures(inventory, cards):
    """Expose selectable handles beside their source text, including empty pages."""
    by_page = defaultdict(list)
    mapping = {}
    for i, row in enumerate(inventory, 1):
        label = f"img{i}"
        mapping[label] = row["id"]
        row["id"] = label
        by_page[row["page"]].append(label)
    for card in cards:
        # Some parsed tables have text but no selectable original. A count
        # of detected regions would incorrectly advertise them as pictures.
        card["visuals"] = by_page[card["page"]]
    return mapping


def resolve_card_anchors(payload, anchors, figure_ids):
    """Only displayed destinations may enter the immutable source partition."""
    outline = _parse(CardOutline, payload)
    check_learning_goals([chapter.goal for chapter in outline.atomics], figure_ids.keys())
    plan = outline.model_dump()
    for number, chapter in enumerate(plan["atomics"], 1):
        goal = chapter["goal"]
        goal["required_figure_ids"] = [figure_ids[key] for key in goal["required_figure_ids"]]
        start = chapter.pop("start_anchor")
        shared = chapter.pop("shared_anchors")
        if start not in anchors or any(key not in anchors for key in shared):
            rejected("GENERATION_INVALID_EVIDENCE",
                     f"Chapter {number} references an unknown anchor. Copy start_anchor from the "
                     "relevant page card or heading and omit unnecessary shared_anchors.")
        chapter["start_index"] = anchors[start]
        chapter["shared_indices"] = [anchors[key] for key in shared]
    return plan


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
