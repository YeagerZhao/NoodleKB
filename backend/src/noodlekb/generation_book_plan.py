"""Validate an explicitly confirmed book output plan without changing its PDF."""
from .generation_contracts import canonical_hash, rejected


def freeze_book_output_plan(preview, confirmed_hash, outputs, exclusions):
    """Bind approved physical ranges to the current preview and check full page accounting.

    A reviewed outline can add an unnumbered chapter, but callers must fetch the
    current preview from the server rather than passing trusted identity fields.
    """
    if (preview.get("document_kind") != "book" or preview.get("preview_hash") != confirmed_hash
            or canonical_hash({k:v for k,v in preview.items() if k!="preview_hash"}) != confirmed_hash):
        rejected("GENERATION_PREVIEW_CHANGED", "书籍预览已失效，须重新读取与确认。")
    page_count = preview.get("page_count")
    if type(page_count) is not int or page_count<1 or not isinstance(outputs,list) or not 2<=len(outputs)<=128:
        rejected("GENERATION_BOOK_SCOPE_INVALID", "书籍需要至少两条有界的笔记范围。")
    if not isinstance(exclusions,list) or len(exclusions)>128:
        rejected("GENERATION_BOOK_SCOPE_INVALID", "应明确登记前后材料的排除范围和理由。")
    rows=[]
    for i, value in enumerate(outputs,1):
        if not isinstance(value,dict) or set(value)!={"title","start_page","end_page"}:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "每份笔记须声明标题与物理页范围。")
        title=value["title"]
        if not isinstance(title,str) or not 1<=len(title.strip())<=200:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "笔记标题不可为空或过长。")
        rows.append({"output_id":f"chapter-{i:03d}","title":title.strip(),
                     "start_page":value["start_page"],"end_page":value["end_page"]})
    omitted=[]
    for value in exclusions:
        if not isinstance(value,dict) or set(value)!={"reason","start_page","end_page"}:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "排除范围必须注明理由。")
        reason=value["reason"]
        if not isinstance(reason,str) or not 1<=len(reason.strip())<=300:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "排除理由不可为空或过长。")
        omitted.append(dict(value,reason=reason.strip()))
    ranges=[]
    for row in (*rows,*omitted):
        a,b=row["start_page"],row["end_page"]
        if type(a) is not int or type(b) is not int or not 1<=a<=b<=page_count:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "范围超出固定 PDF 的物理页。")
        ranges.append((a,b))
    if [r["start_page"] for r in rows]!=sorted(r["start_page"] for r in rows):
        rejected("GENERATION_BOOK_SCOPE_INVALID", "笔记必须按物理页递增。")
    prior=0
    for start,end in sorted(ranges):
        if start!=prior+1:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "所有物理页须归属一份笔记或明确排除；不能重叠或遗漏。")
        prior=end
    if prior!=page_count:
        rejected("GENERATION_BOOK_SCOPE_INVALID", "仍有书籍页面未被计划覆盖。")
    plan={"version":"book-output-plan-v1","source":dict(preview["source"]),"preview_hash":confirmed_hash,
          "outputs":rows,"exclusions":omitted,"page_count":page_count}
    return plan | {"plan_hash":canonical_hash(plan)}


def chapter_material(material, scope, *, chapter_title=None):
    """Select authorized physical pages without copying/rebasing the source PDF."""
    from .generation_contracts import canonical_hash
    if not isinstance(scope, dict) or set(scope)!={"page_start","page_end"}:
        rejected("GENERATION_BOOK_SCOPE_INVALID", "书籍子任务须使用已冻结的物理页范围。")
    start,end=scope["page_start"],scope["page_end"]
    if type(start) is not int or type(end) is not int or not 1<=start<=end<=material["page_count"]:
        rejected("GENERATION_BOOK_SCOPE_INVALID", "书籍子任务不能超出固定 PDF。")
    subset=dict(material)
    subset.pop("material_hash",None)
    subset["source_scope"]=dict(scope)
    if chapter_title is not None:
        if not isinstance(chapter_title,str) or not 1<=len(chapter_title.strip())<=200:
            rejected("GENERATION_BOOK_SCOPE_INVALID", "章节标题不可为空或过长。")
        subset["title"]=chapter_title.strip()
    for k in ("units","headings","visuals"):
        if k in material:
            subset[k]=[dict(row) for row in material[k] if start<=row["page"]<=end]
    if "verification_pages" in material:
        subset["verification_pages"]=[p for p in material["verification_pages"] if start<=p<=end]
    if not subset.get("visuals"):
        subset.pop("visuals",None)
    if not subset.get("units") and not subset.get("visuals"):
        rejected("GENERATION_BOOK_SCOPE_INVALID", "章节范围内没有可读正文或图证。")
    subset["material_hash"]=canonical_hash(subset)
    return subset
